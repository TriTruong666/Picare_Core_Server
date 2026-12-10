from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

from app.core.telemetry import get_logger

logger = get_logger("core_ai.tool_cache")

_REDIS_PREFIX = "ai:tool_swr:"
_MAX_MEMORY_ENTRIES = 256


@dataclass(frozen=True)
class SwrCacheResult:
    data: dict[str, Any]
    summary: str
    cache_status: str  # "miss" | "hit_fresh" | "hit_singleflight" | "hit_stale_fallback"
    stale_age_seconds: int = 0


class EnterpriseToolSwrCache:
    """Singleflight + Redis Stale-While-Revalidate cache for read-only enterprise DB tools.

    Design goals:
      1. Stampede protection (Singleflight): 50 concurrent users asking for the same
         WMS/OMS/SFA snapshot coalesce into ONE Postgres query while the other 49 await
         the exact same in-flight task.
      2. Fast fresh cache (default 45s): repeated queries return in ~1ms from Redis/memory.
      3. Graceful degradation (Stale-While-Revalidate up to 10 min): if an external DB
         briefly times out, restarts, or hits pool exhaustion, transparently return the
         most recent verified snapshot with an age note instead of surfacing a DB error!
    """

    def __init__(self) -> None:
        self._inflight: dict[str, asyncio.Future[tuple[dict[str, Any], str]]] = {}
        self._mem_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def clear_memory(self) -> None:
        self._mem_cache.clear()
        self._inflight.clear()

    @staticmethod
    def build_key(tool_name: str, *, role_bucket: str, scope_parts: dict[str, Any]) -> str:
        raw = json.dumps(
            {"t": tool_name, "r": role_bucket, "s": scope_parts},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return f"{_REDIS_PREFIX}{tool_name}:{role_bucket}:{digest}"

    def _mem_get(self, key: str) -> dict[str, Any] | None:
        entry = self._mem_cache.get(key)
        if entry is None:
            return None
        self._mem_cache.move_to_end(key)
        return entry

    def _mem_set(self, key: str, entry: dict[str, Any]) -> None:
        self._mem_cache[key] = entry
        self._mem_cache.move_to_end(key)
        while len(self._mem_cache) > _MAX_MEMORY_ENTRIES:
            self._mem_cache.popitem(last=False)

    async def _read_cached(self, redis: Redis | None, key: str) -> dict[str, Any] | None:
        if redis is not None:
            try:
                raw = await redis.get(key)
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and "data" in parsed and "cached_at" in parsed:
                        self._mem_set(key, parsed)
                        return parsed
            except Exception as exc:  # noqa: BLE001
                logger.debug("tool_swr_redis_get_failed", key=key, error=str(exc)[:120])
        return self._mem_get(key)

    async def _write_cached(
        self,
        redis: Redis | None,
        key: str,
        *,
        data: dict[str, Any],
        summary: str,
        stale_ttl_seconds: int,
    ) -> None:
        entry = {
            "cached_at": time.time(),
            "data": data,
            "summary": summary,
        }
        self._mem_set(key, entry)
        if redis is not None and stale_ttl_seconds > 0:
            try:
                serialized = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                await redis.set(key, serialized, ex=stale_ttl_seconds)
            except Exception as exc:  # noqa: BLE001
                logger.debug("tool_swr_redis_set_failed", key=key, error=str(exc)[:120])

    async def get_or_fetch(
        self,
        key: str,
        fetcher: Callable[[], Awaitable[tuple[dict[str, Any], str]]],
        *,
        redis: Redis | None = None,
        fresh_ttl_seconds: int = 45,
        stale_ttl_seconds: int = 600,
    ) -> SwrCacheResult:
        if fresh_ttl_seconds <= 0 and stale_ttl_seconds <= 0:
            data, summary = await fetcher()
            return SwrCacheResult(data=data, summary=summary, cache_status="miss")

        now = time.time()
        cached = await self._read_cached(redis, key)
        if cached is not None:
            age = max(0.0, now - float(cached.get("cached_at", 0.0)))
            if fresh_ttl_seconds > 0 and age <= fresh_ttl_seconds:
                return SwrCacheResult(
                    data=dict(cached["data"]),
                    summary=str(cached.get("summary") or ""),
                    cache_status="hit_fresh",
                    stale_age_seconds=int(age),
                )

        # Singleflight coalescing: if another coroutine is already fetching this exact key,
        # join its result instead of running duplicate heavy SQL queries.
        existing = self._inflight.get(key)
        if existing is not None:
            try:
                data, summary = await asyncio.shield(existing)
                return SwrCacheResult(
                    data=dict(data),
                    summary=summary,
                    cache_status="hit_singleflight",
                )
            except Exception:  # noqa: BLE001
                if cached is not None:
                    age = max(0.0, time.time() - float(cached.get("cached_at", 0.0)))
                    if stale_ttl_seconds > 0 and age <= stale_ttl_seconds:
                        return self._build_stale_result(cached, int(age))
                raise

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[dict[str, Any], str]] = loop.create_future()
        self._inflight[key] = fut

        try:
            data, summary = await fetcher()
            await self._write_cached(
                redis,
                key,
                data=data,
                summary=summary,
                stale_ttl_seconds=max(fresh_ttl_seconds, stale_ttl_seconds),
            )
            if not fut.done():
                fut.set_result((data, summary))
            return SwrCacheResult(data=data, summary=summary, cache_status="miss")
        except Exception as exc:
            if not fut.done():
                fut.set_exception(exc)
                # Prevent "Future exception was never retrieved" when no other waiter joined
                fut.exception()
            if cached is not None and stale_ttl_seconds > 0:
                age = max(0.0, time.time() - float(cached.get("cached_at", 0.0)))
                if age <= stale_ttl_seconds:
                    logger.warning(
                        "tool_swr_serving_stale_fallback",
                        key=key,
                        stale_age_s=int(age),
                        error=str(exc)[:140],
                    )
                    return self._build_stale_result(cached, int(age))
            raise
        finally:
            if self._inflight.get(key) is fut:
                self._inflight.pop(key, None)

    @staticmethod
    def _build_stale_result(cached: dict[str, Any], age_seconds: int) -> SwrCacheResult:
        mins = max(1, round(age_seconds / 60))
        data = dict(cached["data"])
        data["_cache_fallback_notice"] = (
            f"Dữ liệu lấy từ bản lưu gần nhất ({mins} phút trước) do kết nối DB tạm thời gián đoạn."
        )
        base_summary = str(cached.get("summary") or "").strip()
        summary = (
            f"{base_summary} (bản lưu {mins} phút trước)"
            if base_summary
            else f"Dữ liệu bản lưu {mins} phút trước"
        )
        return SwrCacheResult(
            data=data,
            summary=summary,
            cache_status="hit_stale_fallback",
            stale_age_seconds=age_seconds,
        )


_GLOBAL_TOOL_SWR_CACHE = EnterpriseToolSwrCache()


def get_tool_swr_cache() -> EnterpriseToolSwrCache:
    return _GLOBAL_TOOL_SWR_CACHE
