from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from redis.asyncio import Redis
from sqlalchemy import Text, cast, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.auth import (
    Principal,
    assert_bot_access,
    get_current_principal,
    require_playground_admin,
    resolve_effective_role,
)
from app.core.database import get_db
from app.core.response import ApiError, success_response
from app.models.bot import DEFAULT_RAG_CONFIG, AiBot, AiPromptVersion
from app.schemas.bot import (
    ActivePromptSummary,
    BotDetailResponse,
    BotSummaryResponse,
    PrincipalResponse,
)
from app.schemas.chat import (
    BotPatchRequest,
    PromptCreateRequest,
    PromptPatchRequest,
    PromptVersionResponse,
)

router = APIRouter(tags=["Bots & Prompts"])


@router.get("/auth/me", summary="Thông tin định danh và phân quyền đã chuẩn hoá")
async def get_auth_me(principal: Principal = Depends(get_current_principal)):
    payload = PrincipalResponse(
        user_id=principal.user_id,
        name=principal.name,
        raw_role=principal.raw_role,
        canonical_role=principal.canonical_role,
        dept_groups=list(principal.dept_groups),
        auth_method=principal.auth_method,
        is_playground_admin=principal.is_playground_admin,
    )
    return success_response(data=payload)


@router.get("/bots", summary="Danh sách trợ lý 3D được phép truy cập theo vai trò")
async def list_bots(
    simulate_role: str | None = Query(default=None),
    source_channel: str = Query(default="mobile"),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=simulate_role,
        source_channel=source_channel,
    )

    stmt = (
        select(AiBot)
        .options(selectinload(AiBot.default_route))
        .where(
            AiBot.is_active.is_(True),
            AiBot.allowed_roles.op("@>")(cast([effective_role], ARRAY(Text))),
        )
        .order_by(AiBot.sort_order.asc(), AiBot.id.asc())
    )
    bots = (await db.execute(stmt)).scalars().all()
    items = [
        BotSummaryResponse(
            id=bot.id,
            code=bot.code,
            display_name=bot.display_name,
            specialty=bot.specialty,
            description=bot.description,
            supported_moods=list(bot.supported_moods),
            avatar_pack_meta=dict(bot.avatar_pack_meta),
            enable_rag=bot.enable_rag,
            enable_web_search=bot.enable_web_search,
            enable_memory=bot.enable_memory,
            sort_order=bot.sort_order,
            active_prompt_version_id=bot.active_prompt_version_id,
            allowed_roles=list(bot.allowed_roles),
            default_route_name=bot.default_route.name if bot.default_route else None,
        )
        for bot in bots
    ]
    return success_response(
        data={
            "effective_role": effective_role,
            "items": items,
        }
    )


@router.get("/bots/{bot_id}", summary="Chi tiết 1 trợ lý (kiểm tra RBAC chặt)")
async def get_bot_detail(
    bot_id: str,
    simulate_role: str | None = Query(default=None),
    source_channel: str = Query(default="mobile"),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(AiBot)
        .options(
            selectinload(AiBot.default_route),
            selectinload(AiBot.escalation_route),
            selectinload(AiBot.active_prompt_version),
        )
        .where(AiBot.id == bot_id)
    )
    bot = (await db.execute(stmt)).scalar_one_or_none()
    if bot is None:
        raise ApiError(
            "Không tìm thấy trợ lý AI.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    assert_bot_access(
        principal,
        bot,
        simulated_role=simulate_role,
        source_channel=source_channel,
    )

    detail = BotDetailResponse(
        id=bot.id,
        code=bot.code,
        display_name=bot.display_name,
        specialty=bot.specialty,
        description=bot.description,
        supported_moods=list(bot.supported_moods),
        avatar_pack_meta=dict(bot.avatar_pack_meta),
        enable_rag=bot.enable_rag,
        enable_web_search=bot.enable_web_search,
        enable_memory=bot.enable_memory,
        sort_order=bot.sort_order,
        active_prompt_version_id=bot.active_prompt_version_id,
        allowed_roles=list(bot.allowed_roles),
        enabled_tools=list(bot.enabled_tools),
        default_collection_slugs=list(bot.default_collection_slugs),
        default_route_id=bot.default_route_id,
        default_route_name=bot.default_route.name if bot.default_route else None,
        escalation_route_id=bot.escalation_route_id,
        escalation_route_name=bot.escalation_route.name if bot.escalation_route else None,
        active_prompt=(
            ActivePromptSummary.model_validate(bot.active_prompt_version)
            if bot.active_prompt_version
            else None
        ),
    )
    return success_response(data=detail)


@router.patch("/bots/{bot_id}", summary="Cập nhật cấu hình trợ lý (Admin)")
async def patch_bot(
    bot_id: str,
    payload: BotPatchRequest,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    bot = await db.get(AiBot, bot_id)
    if bot is None:
        raise ApiError("Không tìm thấy trợ lý AI.", status_code=404, code="ERR_AI_NOT_FOUND")
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        setattr(bot, field_name, value)
    await db.commit()
    refreshed = (
        await db.execute(
            select(AiBot)
            .options(
                selectinload(AiBot.default_route),
                selectinload(AiBot.escalation_route),
                selectinload(AiBot.active_prompt_version),
            )
            .where(AiBot.id == bot_id)
        )
    ).scalar_one()
    detail = BotDetailResponse(
        id=refreshed.id,
        code=refreshed.code,
        display_name=refreshed.display_name,
        specialty=refreshed.specialty,
        description=refreshed.description,
        supported_moods=list(refreshed.supported_moods),
        avatar_pack_meta=dict(refreshed.avatar_pack_meta),
        enable_rag=refreshed.enable_rag,
        enable_web_search=refreshed.enable_web_search,
        enable_memory=refreshed.enable_memory,
        sort_order=refreshed.sort_order,
        active_prompt_version_id=refreshed.active_prompt_version_id,
        allowed_roles=list(refreshed.allowed_roles),
        enabled_tools=list(refreshed.enabled_tools),
        default_collection_slugs=list(refreshed.default_collection_slugs),
        default_route_id=refreshed.default_route_id,
        default_route_name=refreshed.default_route.name if refreshed.default_route else None,
        escalation_route_id=refreshed.escalation_route_id,
        escalation_route_name=(
            refreshed.escalation_route.name if refreshed.escalation_route else None
        ),
        active_prompt=(
            ActivePromptSummary.model_validate(refreshed.active_prompt_version)
            if refreshed.active_prompt_version
            else None
        ),
    )
    return success_response(data=detail)


@router.get("/bots/{bot_id}/prompts", summary="Danh sách các phiên bản prompt của trợ lý")
async def list_bot_prompts(
    bot_id: str,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    bot = await db.get(AiBot, bot_id)
    if bot is None:
        raise ApiError("Không tìm thấy trợ lý AI.", status_code=404, code="ERR_AI_NOT_FOUND")
    rows = (
        await db.execute(
            select(AiPromptVersion)
            .where(AiPromptVersion.bot_id == bot_id)
            .order_by(AiPromptVersion.version_number.desc())
        )
    ).scalars().all()
    return success_response(
        data={
            "active_prompt_version_id": str(bot.active_prompt_version_id)
            if bot.active_prompt_version_id
            else None,
            "items": [PromptVersionResponse.model_validate(r) for r in rows],
        }
    )


@router.post("/bots/{bot_id}/prompts", summary="Tạo phiên bản Prompt Draft mới")
async def create_bot_prompt_draft(
    bot_id: str,
    payload: PromptCreateRequest,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    bot = (
        await db.execute(
            select(AiBot)
            .options(selectinload(AiBot.active_prompt_version))
            .where(AiBot.id == bot_id)
        )
    ).scalar_one_or_none()
    if bot is None:
        raise ApiError("Không tìm thấy trợ lý AI.", status_code=404, code="ERR_AI_NOT_FOUND")

    base_prompt = bot.active_prompt_version
    max_ver = (
        await db.execute(
            select(func.coalesce(func.max(AiPromptVersion.version_number), 0)).where(
                AiPromptVersion.bot_id == bot_id
            )
        )
    ).scalar_one()

    draft = AiPromptVersion(
        bot_id=bot_id,
        version_number=int(max_ver) + 1,
        status="draft",
        change_note=payload.change_note or f"Draft v{int(max_ver) + 1}",
        system_prompt=(
            payload.system_prompt
            if payload.system_prompt is not None
            else (base_prompt.system_prompt if base_prompt else "")
        ),
        formatting_contract=(
            payload.formatting_contract
            if payload.formatting_contract is not None
            else (base_prompt.formatting_contract if base_prompt else "")
        ),
        rag_config=(
            payload.rag_config
            if payload.rag_config is not None
            else (dict(base_prompt.rag_config) if base_prompt else dict(DEFAULT_RAG_CONFIG))
        ),
        created_by=admin.user_id,
    )
    db.add(draft)
    await db.commit()
    await db.refresh(draft)
    return success_response(data=PromptVersionResponse.model_validate(draft))


@router.patch(
    "/bots/{bot_id}/prompts/{version_id}",
    summary="Sửa bản Draft (chặn bản đã Publish)",
)
async def patch_bot_prompt_draft(
    bot_id: str,
    version_id: uuid.UUID,
    payload: PromptPatchRequest,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    pv = await db.get(AiPromptVersion, version_id)
    if pv is None or pv.bot_id != bot_id:
        raise ApiError("Không tìm thấy phiên bản prompt.", status_code=404, code="ERR_AI_NOT_FOUND")
    if pv.status != "draft":
        raise ApiError(
            "Không thể sửa phiên bản prompt đã publish/archived. Hãy tạo bản Draft mới.",
            status_code=409,
            code="ERR_AI_PROMPT_IMMUTABLE",
        )
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        setattr(pv, field_name, value)
    await db.commit()
    await db.refresh(pv)
    return success_response(data=PromptVersionResponse.model_validate(pv))


@router.post(
    "/bots/{bot_id}/prompts/{version_id}/publish",
    summary="Publish hoặc Rollback Prompt",
)
async def publish_bot_prompt(
    bot_id: str,
    version_id: uuid.UUID,
    request: Request,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    bot = await db.get(AiBot, bot_id)
    if bot is None:
        raise ApiError("Không tìm thấy trợ lý AI.", status_code=404, code="ERR_AI_NOT_FOUND")

    target = await db.get(AiPromptVersion, version_id)
    if target is None or target.bot_id != bot_id:
        raise ApiError("Không tìm thấy phiên bản prompt.", status_code=404, code="ERR_AI_NOT_FOUND")

    # Archive any currently published version of this bot
    current_published = (
        await db.execute(
            select(AiPromptVersion).where(
                AiPromptVersion.bot_id == bot_id,
                AiPromptVersion.status == "published",
                AiPromptVersion.id != target.id,
            )
        )
    ).scalars().all()
    for old_pv in current_published:
        old_pv.status = "archived"

    target.status = "published"
    target.published_by = admin.user_id
    target.published_at = datetime.now(UTC)
    bot.active_prompt_version_id = target.id
    await db.commit()
    await db.refresh(target)

    # Notify all workers via Redis Pub/Sub
    redis: Redis | None = getattr(request.app.state, "redis", None)
    if redis is not None:
        with contextlib.suppress(Exception):
            await redis.publish(
                "ai:cache:invalidate",
                json.dumps({"scope": "prompt", "bot_id": bot_id, "version_id": str(target.id)}),
            )

    return success_response(data=PromptVersionResponse.model_validate(target))
