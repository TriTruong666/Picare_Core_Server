from __future__ import annotations

import asyncio
import time
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.core.telemetry import get_logger

logger = get_logger("core_ai.external_dbs")

ExternalDbName = Literal["oms", "sfa", "wms", "office", "core"]


class ExternalDbUnavailableError(Exception):
    """Raised when a configured external read-only database is offline or unconfigured."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return value


class ExternalDbRegistry:
    """Strictly read-only async connection registry for Picare OMS, SFA, WMS, Office & Core DBs.

    Every connection enforces PostgreSQL `default_transaction_read_only = on` and a bounded
    `statement_timeout` so AI queries can never mutate or overload operational databases.
    """

    def __init__(self, settings: Settings) -> None:
        self._timeout_ms = settings.EXTERNAL_DB_STATEMENT_TIMEOUT_MS
        self._engines: dict[ExternalDbName, AsyncEngine] = {}

        url_map: dict[ExternalDbName, str] = {
            "oms": settings.OMS_DATABASE_URL.strip(),
            "sfa": settings.SFA_DATABASE_URL.strip(),
            "wms": settings.WMS_DATABASE_URL.strip(),
            "office": settings.OFFICE_DATABASE_URL.strip(),
            "core": settings.CORE_DATABASE_URL.strip(),
        }

        for name, url in url_map.items():
            if not url:
                continue
            if not url.startswith("postgresql+asyncpg://"):
                logger.warning("external_db_invalid_scheme_skipped", source=name)
                continue
            self._engines[name] = create_async_engine(
                url,
                pool_size=settings.EXTERNAL_DB_POOL_SIZE,
                max_overflow=settings.EXTERNAL_DB_MAX_OVERFLOW,
                pool_timeout=settings.EXTERNAL_DB_POOL_TIMEOUT_SECONDS,
                pool_pre_ping=True,
                pool_recycle=1800,
                connect_args={
                    "timeout": 3.0,
                    "server_settings": {
                        "default_transaction_read_only": "on",
                        "statement_timeout": str(self._timeout_ms),
                    },
                },
            )

    def pool_stats(self) -> dict[str, dict[str, int]]:
        """Expose live connection-pool metrics per configured external DB."""
        stats: dict[str, dict[str, int]] = {}
        for name, engine in self._engines.items():
            pool = engine.pool
            stats[name] = {
                "size": int(getattr(pool, "size", lambda: 0)()),
                "checked_in": int(getattr(pool, "checkedin", lambda: 0)()),
                "checked_out": int(getattr(pool, "checkedout", lambda: 0)()),
                "overflow": int(getattr(pool, "overflow", lambda: 0)()),
            }
        return stats

    def is_configured(self, source: ExternalDbName) -> bool:
        return source in self._engines

    async def query_rows(
        self,
        source: ExternalDbName,
        sql: str,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        engine = self._engines.get(source)
        if engine is None:
            raise ExternalDbUnavailableError(f"Nguồn dữ liệu {source.upper()} chưa được cấu hình.")

        try:
            async with engine.connect() as conn:
                result = await asyncio.wait_for(
                    conn.execute(text(sql), params or {}),
                    timeout=max(2.0, self._timeout_ms / 1000.0 + 1.0),
                )
                rows = result.mappings().all()
                return [{str(k): _json_safe(v) for k, v in dict(row).items()} for row in rows]
        except Exception as exc:  # noqa: BLE001
            raise ExternalDbUnavailableError(
                f"Không thể truy vấn {source.upper()} DB: {exc}"
            ) from exc

    async def _ping_one(self, source: ExternalDbName) -> tuple[ExternalDbName, dict[str, Any]]:
        engine = self._engines.get(source)
        if engine is None:
            return source, {"configured": False, "ok": False, "latency_ms": None}

        t0 = time.perf_counter()
        try:
            async with engine.connect() as conn:
                await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=2.0)
            ms = int((time.perf_counter() - t0) * 1000)
            return source, {"configured": True, "ok": True, "latency_ms": ms}
        except Exception as exc:  # noqa: BLE001
            ms = int((time.perf_counter() - t0) * 1000)
            return source, {
                "configured": True,
                "ok": False,
                "latency_ms": ms,
                "error": str(exc)[:140],
            }

    async def health_snapshot(self) -> dict[str, dict[str, Any]]:
        sources: tuple[ExternalDbName, ...] = ("oms", "sfa", "wms", "office", "core")
        results = await asyncio.gather(*(self._ping_one(src) for src in sources))
        return dict(results)

    async def close(self) -> None:
        for name, engine in self._engines.items():
            try:
                await engine.dispose()
            except Exception as exc:  # noqa: BLE001
                logger.warning("external_db_dispose_failed", source=name, error=str(exc))
