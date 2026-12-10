from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, require_playground_admin
from app.core.config import Settings
from app.core.database import get_db
from app.core.response import ApiError, success_response
from app.models.bot import AiModelRoute
from app.schemas.chat import (
    ModelRouteCreateRequest,
    ModelRoutePatchRequest,
    ModelRouteResponse,
)
from app.services.llm.router import ModelRouter

router = APIRouter(tags=["Model Routes"])


def _serialize_route(route: AiModelRoute, settings: Settings) -> ModelRouteResponse:
    return ModelRouteResponse(
        id=route.id,
        name=route.name,
        provider=route.provider,
        capability=route.capability,
        model_name=route.model_name,
        base_url=route.base_url,
        secret_env_key=route.secret_env_key,
        has_secret_configured=bool(settings.resolve_secret(route.secret_env_key)),
        residency_policy=route.residency_policy,
        fallback_route_id=route.fallback_route_id,
        max_context_tokens=route.max_context_tokens,
        max_output_tokens=route.max_output_tokens,
        default_params=dict(route.default_params or {}),
        price_input_per_1m=float(route.price_input_per_1m),
        price_output_per_1m=float(route.price_output_per_1m),
        price_cached_per_1m=float(route.price_cached_per_1m),
        is_active=route.is_active,
    )


@router.get("/models/routes", summary="Danh sách Model Routes Cloud/Local")
async def list_model_routes(
    request: Request,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    rows = (
        await db.execute(
            select(AiModelRoute).order_by(
                AiModelRoute.is_active.desc(),
                AiModelRoute.capability.asc(),
                AiModelRoute.name.asc(),
            )
        )
    ).scalars().all()
    items = [_serialize_route(r, settings) for r in rows]
    return success_response(data={"items": items})


@router.post("/models/routes", summary="Tạo mới Model Route")
async def create_model_route(
    payload: ModelRouteCreateRequest,
    request: Request,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    existing = (
        await db.execute(select(AiModelRoute).where(AiModelRoute.name == payload.name))
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(
            f"Model route `{payload.name}` đã tồn tại.",
            status_code=409,
            code="ERR_AI_CONFLICT",
        )
    route = AiModelRoute(**payload.model_dump())
    db.add(route)
    await db.commit()
    await db.refresh(route)
    return success_response(data=_serialize_route(route, request.app.state.settings))


@router.patch("/models/routes/{route_id}", summary="Cập nhật Model Route")
async def patch_model_route(
    route_id: uuid.UUID,
    payload: ModelRoutePatchRequest,
    request: Request,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    route = await db.get(AiModelRoute, route_id)
    if route is None:
        raise ApiError("Không tìm thấy Model Route.", status_code=404, code="ERR_AI_NOT_FOUND")
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        setattr(route, field_name, value)
    await db.commit()
    await db.refresh(route)
    return success_response(data=_serialize_route(route, request.app.state.settings))


@router.post("/models/routes/{route_id}/health", summary="Kiểm tra kết nối & độ trễ Model Route")
async def check_model_route_health(
    route_id: uuid.UUID,
    request: Request,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    route = await db.get(AiModelRoute, route_id)
    if route is None:
        raise ApiError("Không tìm thấy Model Route.", status_code=404, code="ERR_AI_NOT_FOUND")
    router_svc = ModelRouter(request.app.state.settings)
    result = await router_svc.health_check_route(route)
    return success_response(
        data={
            "route_id": str(route.id),
            "name": route.name,
            "ok": result.ok,
            "latency_ms": result.latency_ms,
            "model_name": result.model_name,
            "provider": result.provider,
            "detail": result.detail,
        }
    )
