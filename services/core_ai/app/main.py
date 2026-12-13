from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.v1 import health
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.database import build_async_engine, build_session_factory
from app.core.external_dbs import ExternalDbRegistry
from app.core.grpc_clients import CoreGrpcClientsManager
from app.core.redis import build_redis_client
from app.core.response import ApiError, error_response
from app.core.telemetry import RequestContextMiddleware, configure_logging, get_logger
from app.services.active_stream_registry import ActiveStreamRegistry

logger = get_logger("core_ai.main")


def create_app(
    *,
    settings: Settings | None = None,
    manage_infra: bool = True,
) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.LOG_LEVEL)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = app_settings
        if getattr(app.state, "active_streams", None) is None:
            app.state.active_streams = ActiveStreamRegistry()
        if manage_infra:
            engine = build_async_engine(app_settings)
            app.state.db_engine = engine
            app.state.db_session_factory = build_session_factory(engine)
            app.state.redis = build_redis_client(app_settings)
            app.state.active_streams.attach_redis(app.state.redis)
            grpc_manager = CoreGrpcClientsManager(app_settings)
            app.state.grpc_manager = grpc_manager
            app.state.auth_verifier = grpc_manager.auth_client
            app.state.storage_client = grpc_manager.storage_client
            app.state.external_dbs = ExternalDbRegistry(app_settings)
            logger.info(
                "core_ai_started",
                environment=app_settings.ENVIRONMENT,
                auth_provider=app_settings.AUTH_PROVIDER,
                storage_provider=app_settings.STORAGE_PROVIDER,
            )
        try:
            yield
        finally:
            if getattr(app.state, "active_streams", None) is not None:
                await app.state.active_streams.shutdown()
            if manage_infra:
                if getattr(app.state, "external_dbs", None) is not None:
                    await app.state.external_dbs.close()
                if getattr(app.state, "grpc_manager", None) is not None:
                    await app.state.grpc_manager.close()
                if getattr(app.state, "redis", None) is not None:
                    await app.state.redis.aclose()
                if getattr(app.state, "db_engine", None) is not None:
                    await app.state.db_engine.dispose()
                logger.info("core_ai_stopped")

    docs_url = None if app_settings.is_production else "/docs"
    redoc_url = None if app_settings.is_production else "/redoc"
    openapi_url = None if app_settings.is_production else "/openapi.json"

    app = FastAPI(
        title=app_settings.APP_NAME,
        version=app_settings.APP_VERSION,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.active_streams = ActiveStreamRegistry()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError):
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def handle_validation_error(_request: Request, exc: Exception):
        message = (
            "Dữ liệu yêu cầu không hợp lệ."
            if app_settings.is_production
            else f"Dữ liệu yêu cầu không hợp lệ: {exc}"
        )
        return error_response(
            ApiError(message=message, status_code=422, code="ERR_AI_VALIDATION")
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_request: Request, exc: StarletteHTTPException):
        code = "ERR_AI_NOT_FOUND" if exc.status_code == 404 else "ERR_AI_HTTP_ERROR"
        message = str(exc.detail) if not app_settings.is_production else "Yêu cầu không hợp lệ."
        return error_response(ApiError(message=message, status_code=exc.status_code, code=code))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception):
        logger.exception("unhandled_exception", error=str(exc))
        message = (
            "Hệ thống AI đang gặp sự cố tạm thời. Vui lòng thử lại sau."
            if app_settings.is_production
            else f"Internal error: {exc}"
        )
        return error_response(
            ApiError(message=message, status_code=500, code="ERR_AI_INTERNAL")
        )

    return app


app = create_app()
