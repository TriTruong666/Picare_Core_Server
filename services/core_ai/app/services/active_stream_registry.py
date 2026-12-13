"""Multi-worker detached background SSE stream execution & replay registry for Core AI.

Ensures that once a chat turn starts:
1. The orchestrator executes inside a detached `asyncio.Task` decoupled from the
   originating HTTP connection — client screen navigation, app backgrounding, or
   transient mobile socket drops NEVER cancel the LLM generation or lose DB commits.
2. Only explicit user cancellation (`POST /api/v1/chat/runs/{run_id}/cancel`) stops
   the generation early (still persisting partial output cleanly).
3. Every emitted SSE frame and run status is replicated to Redis (when configured),
   so ANY Uvicorn worker can serve `GET /api/v1/conversations` live running badges,
   `GET /api/v1/conversations/{id}/active-stream`, and
   `GET /api/v1/conversations/{id}/stream-resume` with full replay from index 0.
4. Falls back seamlessly to in-memory storage when Redis is unavailable (unit tests).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

from redis.asyncio import Redis

from app.core.telemetry import get_logger

logger = get_logger("core_ai.active_streams")

StreamRunStatus = Literal["running", "completed", "cancelled", "failed"]

_COMPLETED_RETENTION_SECONDS = 90.0
_REDIS_STREAM_TTL_SECONDS = 180
_REDIS_USER_ACTIVE_TTL_SECONDS = 360
_MAX_BUFFERED_EVENTS_PER_RUN = 12_000
_MAX_CONCURRENT_RUNS_PER_USER = 6
_SUBSCRIBER_HEARTBEAT_SECONDS = 15.0


def _conv_meta_key(conv_id: str) -> str:
    return f"ai:stream:conv:{conv_id}"


def _run_events_key(run_id: str) -> str:
    return f"ai:stream:events:{run_id}"


def _run_meta_key(run_id: str) -> str:
    return f"ai:stream:run:{run_id}"


def _run_pubsub_channel(run_id: str) -> str:
    return f"ai:stream:ch:{run_id}"


def _user_active_key(user_id: str) -> str:
    return f"ai:stream:user:{user_id}:active"


@dataclass
class ActiveStreamSession:
    run_id: str
    conversation_id: str
    user_id: str
    bot_id: str
    assistant_message_id: str
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    status: StreamRunStatus = "running"
    events: list[str] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task[None] | None = None
    is_remote: bool = False
    remote_events_count: int = 0

    def is_done(self) -> bool:
        return self.status != "running"

    def to_meta_dict(self) -> dict[str, str]:
        return {
            "run_id": self.run_id,
            "conversation_id": self.conversation_id,
            "user_id": self.user_id,
            "bot_id": self.bot_id,
            "assistant_message_id": self.assistant_message_id,
            "status": self.status,
        }


class ActiveStreamRegistry:
    """Multi-worker registry coordinating detached SSE producer tasks & re-attachable consumers."""

    def __init__(self, redis: Redis | None = None) -> None:
        self._redis: Redis | None = redis
        self._by_run: dict[str, ActiveStreamSession] = {}
        self._latest_by_conv: dict[str, str] = {}
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    def attach_redis(self, redis: Redis | None) -> None:
        self._redis = redis

    async def count_running_for_user(self, user_id: str) -> int:
        active_map = await self.get_active_run_map_for_user(user_id)
        return len(active_map)

    async def get_for_conversation(
        self,
        conversation_id: str | uuid.UUID,
        *,
        only_running: bool = False,
    ) -> ActiveStreamSession | None:
        conv_key = str(conversation_id)

        # 1. Fast path: local worker owns this detached stream
        local_run_id = self._latest_by_conv.get(conv_key)
        if local_run_id:
            local_sess = self._by_run.get(local_run_id)
            if local_sess is not None and (not only_running or local_sess.status == "running"):
                return local_sess

        # 2. Cross-worker path: read live metadata from shared Redis
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get(_conv_meta_key(conv_key))
            if not raw:
                return None
            meta = json.loads(raw)
            if not isinstance(meta, dict):
                return None
            status = str(meta.get("status") or "completed")
            if only_running and status != "running":
                return None
            run_id = str(meta.get("run_id") or "")
            if not run_id:
                return None
            ev_count = int(await self._redis.llen(_run_events_key(run_id)) or 0)
            return ActiveStreamSession(
                run_id=run_id,
                conversation_id=conv_key,
                user_id=str(meta.get("user_id") or ""),
                bot_id=str(meta.get("bot_id") or ""),
                assistant_message_id=str(meta.get("assistant_message_id") or ""),
                status=status if status in {"running", "completed", "cancelled", "failed"} else "completed",  # type: ignore[arg-type]
                is_remote=True,
                remote_events_count=ev_count,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("active_stream_redis_lookup_failed", error=str(exc)[:140])
            return None

    async def get_active_run_map_for_user(self, user_id: str) -> dict[str, dict[str, str]]:
        """Return `{conversation_id: {run_id, bot_id, status}}` across ALL workers."""
        result: dict[str, dict[str, str]] = {}
        for sess in self._by_run.values():
            if sess.user_id == user_id and sess.status == "running":
                result[sess.conversation_id] = {
                    "run_id": sess.run_id,
                    "bot_id": sess.bot_id,
                    "status": sess.status,
                }

        if self._redis is not None:
            try:
                raw_map = await self._redis.hgetall(_user_active_key(user_id))
                stale_fields: list[str] = []
                for conv_id, raw_val in raw_map.items():
                    try:
                        parsed = json.loads(raw_val)
                    except Exception:  # noqa: BLE001
                        stale_fields.append(str(conv_id))
                        continue
                    if not isinstance(parsed, dict) or parsed.get("status") != "running":
                        stale_fields.append(str(conv_id))
                        continue
                    # Confirm run metadata still alive in Redis (guards against crashed worker)
                    run_id = str(parsed.get("run_id") or "")
                    if run_id and await self._redis.exists(_run_meta_key(run_id)):
                        result[str(conv_id)] = {
                            "run_id": run_id,
                            "bot_id": str(parsed.get("bot_id") or ""),
                            "status": "running",
                        }
                    else:
                        stale_fields.append(str(conv_id))
                if stale_fields:
                    with contextlib.suppress(Exception):
                        await self._redis.hdel(_user_active_key(user_id), *stale_fields)
            except Exception as exc:  # noqa: BLE001
                logger.debug("active_stream_user_map_redis_failed", error=str(exc)[:140])

        return result

    async def _redis_register_start(self, sess: ActiveStreamSession) -> None:
        if self._redis is None:
            return
        try:
            meta_json = json.dumps(sess.to_meta_dict(), ensure_ascii=False)
            pipe = self._redis.pipeline()
            pipe.set(_conv_meta_key(sess.conversation_id), meta_json, ex=_REDIS_STREAM_TTL_SECONDS)
            pipe.set(_run_meta_key(sess.run_id), meta_json, ex=_REDIS_STREAM_TTL_SECONDS)
            pipe.delete(_run_events_key(sess.run_id))
            pipe.hset(
                _user_active_key(sess.user_id),
                sess.conversation_id,
                json.dumps(
                    {"run_id": sess.run_id, "bot_id": sess.bot_id, "status": "running"},
                    ensure_ascii=False,
                ),
            )
            pipe.expire(_user_active_key(sess.user_id), _REDIS_USER_ACTIVE_TTL_SECONDS)
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            logger.debug("active_stream_redis_start_failed", error=str(exc)[:140])

    async def _redis_append_event(self, sess: ActiveStreamSession, sse_frame: str) -> None:
        if self._redis is None:
            return
        try:
            pipe = self._redis.pipeline()
            pipe.rpush(_run_events_key(sess.run_id), sse_frame)
            pipe.expire(_run_events_key(sess.run_id), _REDIS_STREAM_TTL_SECONDS)
            pipe.expire(_conv_meta_key(sess.conversation_id), _REDIS_STREAM_TTL_SECONDS)
            pipe.expire(_run_meta_key(sess.run_id), _REDIS_STREAM_TTL_SECONDS)
            pipe.publish(_run_pubsub_channel(sess.run_id), "e")
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            logger.debug("active_stream_redis_append_failed", error=str(exc)[:140])

    async def _redis_mark_finished(self, sess: ActiveStreamSession) -> None:
        if self._redis is None:
            return
        try:
            meta_json = json.dumps(sess.to_meta_dict(), ensure_ascii=False)
            pipe = self._redis.pipeline()
            pipe.set(
                _conv_meta_key(sess.conversation_id),
                meta_json,
                ex=int(_COMPLETED_RETENTION_SECONDS),
            )
            pipe.set(
                _run_meta_key(sess.run_id),
                meta_json,
                ex=int(_COMPLETED_RETENTION_SECONDS),
            )
            pipe.expire(_run_events_key(sess.run_id), int(_COMPLETED_RETENTION_SECONDS))
            pipe.hdel(_user_active_key(sess.user_id), sess.conversation_id)
            pipe.publish(_run_pubsub_channel(sess.run_id), "done")
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            logger.debug("active_stream_redis_finish_failed", error=str(exc)[:140])

    def start_detached(
        self,
        *,
        run_id: str,
        conversation_id: str | uuid.UUID,
        user_id: str,
        bot_id: str,
        assistant_message_id: str | uuid.UUID,
        source_stream: AsyncIterator[str],
    ) -> ActiveStreamSession:
        conv_key = str(conversation_id)
        sess = ActiveStreamSession(
            run_id=run_id,
            conversation_id=conv_key,
            user_id=user_id,
            bot_id=bot_id,
            assistant_message_id=str(assistant_message_id),
        )
        self._by_run[run_id] = sess
        self._latest_by_conv[conv_key] = run_id

        async def _pump() -> None:
            await self._redis_register_start(sess)
            try:
                async for sse_frame in source_stream:
                    if not sse_frame:
                        continue
                    if sse_frame.startswith(":"):
                        continue
                    async with sess.condition:
                        if len(sess.events) < _MAX_BUFFERED_EVENTS_PER_RUN:
                            sess.events.append(sse_frame)
                        sess.condition.notify_all()
                    await self._redis_append_event(sess, sse_frame)
                async with sess.condition:
                    if sess.status == "running":
                        sess.status = "completed"
                    sess.finished_at = time.monotonic()
                    sess.condition.notify_all()
            except asyncio.CancelledError:
                async with sess.condition:
                    sess.status = "cancelled"
                    sess.finished_at = time.monotonic()
                    sess.condition.notify_all()
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "detached_stream_producer_failed",
                    run_id=run_id,
                    conversation_id=conv_key,
                    error=str(exc)[:200],
                )
                async with sess.condition:
                    sess.status = "failed"
                    sess.finished_at = time.monotonic()
                    sess.condition.notify_all()
            finally:
                await self._redis_mark_finished(sess)
                self._schedule_cleanup(run_id, conv_key)

        sess.task = asyncio.create_task(_pump(), name=f"ai-stream-{run_id[:8]}")
        return sess

    def _schedule_cleanup(self, run_id: str, conv_key: str) -> None:
        async def _evict() -> None:
            try:
                await asyncio.sleep(_COMPLETED_RETENTION_SECONDS)
            except asyncio.CancelledError:
                return
            self._by_run.pop(run_id, None)
            if self._latest_by_conv.get(conv_key) == run_id:
                self._latest_by_conv.pop(conv_key, None)

        task = asyncio.create_task(_evict(), name=f"ai-stream-gc-{run_id[:8]}")
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    async def subscribe(
        self,
        sess: ActiveStreamSession,
        *,
        start_index: int = 0,
        is_disconnected=None,
    ) -> AsyncIterator[str]:
        """Yield buffered SSE frames starting from `start_index`, then stream live updates.

        Works seamlessly both in-process (originating worker) and cross-worker via Redis!
        Subscriber disconnect NEVER cancels the detached producer task.
        """
        if not sess.is_remote:
            async for frame in self._subscribe_local(
                sess,
                start_index=start_index,
                is_disconnected=is_disconnected,
            ):
                yield frame
            return

        async for frame in self._subscribe_remote_redis(
            sess,
            start_index=start_index,
            is_disconnected=is_disconnected,
        ):
            yield frame

    async def _subscribe_local(
        self,
        sess: ActiveStreamSession,
        *,
        start_index: int = 0,
        is_disconnected=None,
    ) -> AsyncIterator[str]:
        idx = max(0, int(start_index))
        while True:
            if is_disconnected is not None:
                try:
                    if await is_disconnected():
                        return
                except Exception:  # noqa: BLE001
                    return

            async with sess.condition:
                while idx >= len(sess.events) and not sess.is_done():
                    try:
                        await asyncio.wait_for(
                            sess.condition.wait(),
                            timeout=_SUBSCRIBER_HEARTBEAT_SECONDS,
                        )
                    except TimeoutError:
                        break
                batch = sess.events[idx:]
                idx += len(batch)
                done_now = sess.is_done() and idx >= len(sess.events)

            if batch:
                for frame in batch:
                    yield frame
            elif not done_now:
                yield ": keepalive\n\n"

            if done_now:
                return

    async def _subscribe_remote_redis(
        self,
        sess: ActiveStreamSession,
        *,
        start_index: int = 0,
        is_disconnected=None,
    ) -> AsyncIterator[str]:
        if self._redis is None:
            return
        idx = max(0, int(start_index))
        events_key = _run_events_key(sess.run_id)
        meta_key = _run_meta_key(sess.run_id)
        channel = _run_pubsub_channel(sess.run_id)

        pubsub = self._redis.pubsub()
        try:
            await pubsub.subscribe(channel)
            last_keepalive = time.monotonic()
            while True:
                if is_disconnected is not None:
                    try:
                        if await is_disconnected():
                            return
                    except Exception:  # noqa: BLE001
                        return

                batch = await self._redis.lrange(events_key, idx, -1)
                if batch:
                    for raw_frame in batch:
                        frame = (
                            raw_frame.decode("utf-8", errors="ignore")
                            if isinstance(raw_frame, (bytes, bytearray))
                            else str(raw_frame)
                        )
                        yield frame
                    idx += len(batch)
                    last_keepalive = time.monotonic()

                raw_meta = await self._redis.get(meta_key)
                if not raw_meta:
                    # Final drain before exiting
                    tail = await self._redis.lrange(events_key, idx, -1)
                    for raw_frame in tail:
                        yield (
                            raw_frame.decode("utf-8", errors="ignore")
                            if isinstance(raw_frame, (bytes, bytearray))
                            else str(raw_frame)
                        )
                    return

                try:
                    meta_obj = json.loads(raw_meta)
                    status_now = str(meta_obj.get("status") or "completed")
                except Exception:  # noqa: BLE001
                    status_now = "completed"

                if status_now != "running":
                    # Drain any trailing frames written right before status flip
                    tail = await self._redis.lrange(events_key, idx, -1)
                    for raw_frame in tail:
                        yield (
                            raw_frame.decode("utf-8", errors="ignore")
                            if isinstance(raw_frame, (bytes, bytearray))
                            else str(raw_frame)
                        )
                    return

                # Wait briefly for pubsub wake signal (0ms wake latency on new chunk!)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5),
                        timeout=0.75,
                    )

                if time.monotonic() - last_keepalive >= _SUBSCRIBER_HEARTBEAT_SECONDS:
                    yield ": keepalive\n\n"
                    last_keepalive = time.monotonic()
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(channel)
            with contextlib.suppress(Exception):
                await pubsub.aclose()

    async def shutdown(self) -> None:
        for task in list(self._cleanup_tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._cleanup_tasks.clear()


MAX_CONCURRENT_RUNS_PER_USER = _MAX_CONCURRENT_RUNS_PER_USER
