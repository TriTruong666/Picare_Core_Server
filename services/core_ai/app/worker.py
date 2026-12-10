from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.core.database import build_async_engine, build_session_factory, check_database_ready
from app.core.grpc_clients import CoreGrpcClientsManager
from app.core.redis import build_redis_client, check_redis_ready, parse_arq_redis_settings
from app.core.telemetry import configure_logging, get_logger

logger = get_logger("core_ai.worker")


async def ping_worker(ctx: dict[str, Any]) -> dict[str, Any]:
    """Phase 0 worker readiness task verifying DB and Redis connectivity."""
    db_ok, db_err = await check_database_ready(ctx["db_engine"])
    redis_ok, redis_err = await check_redis_ready(ctx["redis"])
    return {
        "worker": "ready" if (db_ok and redis_ok) else "degraded",
        "database_ok": db_ok,
        "database_error": db_err,
        "redis_ok": redis_ok,
        "redis_error": redis_err,
    }


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    engine = build_async_engine(settings)
    ctx["settings"] = settings
    ctx["db_engine"] = engine
    ctx["db_session_factory"] = build_session_factory(engine)
    ctx["redis"] = build_redis_client(settings)
    ctx["grpc_manager"] = CoreGrpcClientsManager(settings)
    logger.info("core_ai_worker_started", environment=settings.ENVIRONMENT)


async def shutdown(ctx: dict[str, Any]) -> None:
    grpc_manager = ctx.get("grpc_manager")
    if grpc_manager is not None:
        await grpc_manager.close()
    redis_client = ctx.get("redis")
    if redis_client is not None:
        await redis_client.aclose()
    db_engine = ctx.get("db_engine")
    if db_engine is not None:
        await db_engine.dispose()
    logger.info("core_ai_worker_stopped")


class WorkerSettings:
    functions = [ping_worker]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = parse_arq_redis_settings(get_settings().REDIS_URL)
    max_jobs = 8
    job_timeout = 600
    max_tries = 3
