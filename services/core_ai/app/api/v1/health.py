from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from app.core.config import Settings
from app.core.database import check_database_ready
from app.core.external_dbs import ExternalDbRegistry
from app.core.grpc_clients import AuthVerifier
from app.core.redis import check_redis_ready
from app.core.response import ApiError, success_response

router = APIRouter(tags=["Health"])


@router.get("/health/live", summary="Liveness probe")
async def health_live(request: Request):
    settings: Settings = request.app.state.settings
    return success_response(
        data={
            "status": "alive",
            "service": settings.APP_NAME,
            "version": settings.APP_VERSION,
            "environment": settings.ENVIRONMENT,
        }
    )


@router.get("/health/ready", summary="Readiness probe")
async def health_ready(request: Request):
    settings: Settings = request.app.state.settings
    engine = getattr(request.app.state, "db_engine", None)
    redis_client = getattr(request.app.state, "redis", None)
    auth_verifier: AuthVerifier | None = getattr(request.app.state, "auth_verifier", None)

    db_task = (
        check_database_ready(engine)
        if engine is not None
        else asyncio.sleep(0, result=(False, "DB engine not initialized"))
    )
    redis_task = (
        check_redis_ready(redis_client)
        if redis_client is not None
        else asyncio.sleep(0, result=(False, "Redis client not initialized"))
    )

    external_dbs: ExternalDbRegistry | None = getattr(request.app.state, "external_dbs", None)
    ext_task = (
        external_dbs.health_snapshot()
        if external_dbs is not None
        else asyncio.sleep(0, result={})
    )

    (db_ok, db_err), (redis_ok, redis_err), ext_health = await asyncio.gather(
        db_task, redis_task, ext_task
    )

    grpc_state = (
        "MOCK"
        if settings.AUTH_PROVIDER == "mock"
        else (auth_verifier.channel_state() if auth_verifier is not None else "UNINITIALIZED")
    )

    checks = {
        "database": {"ok": db_ok, "error": None if settings.is_production else db_err},
        "redis": {"ok": redis_ok, "error": None if settings.is_production else redis_err},
        "auth_grpc": {"provider": settings.AUTH_PROVIDER, "channel_state": grpc_state},
        "storage": {"provider": settings.STORAGE_PROVIDER},
        "external_dbs": ext_health,
    }

    if not db_ok or not redis_ok:
        raise ApiError(
            "Một hoặc nhiều thành phần phụ thuộc chưa sẵn sàng.",
            status_code=503,
            code="ERR_AI_PROVIDER_UNAVAILABLE",
        )

    return success_response(data={"ready": True, "checks": checks})
