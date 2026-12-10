from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    Principal,
    get_current_principal,
    resolve_effective_role,
)
from app.core.config import Settings
from app.core.database import get_db
from app.core.response import ApiError, success_response
from app.models.memory import UserMemoryFact, UserMemoryPersona
from app.services.memory.brain import (
    PERSONA_MAX_TOKENS,
    MemoryNamespace,
    clear_working_memory_namespace,
    create_fact_with_dedup,
    extract_memories_from_recent_chats,
    get_persona,
    inspect_working_memory,
    list_facts,
    update_fact,
    upsert_persona,
)

router = APIRouter(tags=["Shared Member Memory"])


def _assert_namespace_access(
    principal: Principal,
    *,
    namespace: MemoryNamespace,
    effective_role: str,
) -> None:
    if namespace == "ceo_private" and not (
        effective_role == "ceo" or principal.canonical_role in {"ceo", "admin"}
    ):
        raise ApiError(
            "Không gian bộ nhớ `ceo_private` chỉ dành riêng cho Ban Giám đốc (CEO / Admin).",
            status_code=403,
            code="ERR_AI_FORBIDDEN_MEMORY",
        )


def _serialize_persona(
    persona: UserMemoryPersona | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> dict[str, Any]:
    if persona is None:
        return {
            "user_id": user_id,
            "namespace": namespace,
            "persona_json": {},
            "token_estimate": 0,
            "max_tokens": PERSONA_MAX_TOKENS,
            "version": 0,
            "last_extracted_at": None,
            "updated_at": None,
        }
    return {
        "user_id": persona.user_id,
        "namespace": persona.namespace,
        "persona_json": dict(persona.persona_json or {}),
        "token_estimate": int(persona.token_estimate or 0),
        "max_tokens": PERSONA_MAX_TOKENS,
        "version": int(persona.version or 1),
        "last_extracted_at": (
            persona.last_extracted_at.isoformat() if persona.last_extracted_at else None
        ),
        "updated_at": persona.updated_at.isoformat() if persona.updated_at else None,
    }


def _serialize_fact(fact: UserMemoryFact) -> dict[str, Any]:
    return {
        "id": str(fact.id),
        "user_id": fact.user_id,
        "namespace": fact.namespace,
        "category": fact.category,
        "fact_text": fact.fact_text,
        "access_scope": fact.access_scope,
        "source_bot_id": fact.source_bot_id,
        "source_conversation_id": (
            str(fact.source_conversation_id) if fact.source_conversation_id else None
        ),
        "confidence": round(float(fact.confidence), 2),
        "is_active": bool(fact.is_active),
        "has_embedding": fact.embedding is not None,
        "embedding_model": fact.embedding_model,
        "created_at": fact.created_at.isoformat(),
        "updated_at": fact.updated_at.isoformat(),
    }


class PersonaUpsertRequest(BaseModel):
    namespace: MemoryNamespace = "standard"
    persona_json: dict[str, Any] = Field(default_factory=dict)
    simulate_role: str | None = None


class MemoryFactCreateRequest(BaseModel):
    namespace: MemoryNamespace = "standard"
    category: Literal["preference", "habit", "project_context", "goal", "constraint"] = (
        "preference"
    )
    fact_text: str = Field(min_length=4, max_length=600)
    access_scope: Literal["shared_squad", "bot_only", "ceo_only"] = "shared_squad"
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)
    source_bot_id: str | None = None
    simulate_role: str | None = None


class MemoryFactPatchRequest(BaseModel):
    category: (
        Literal["preference", "habit", "project_context", "goal", "constraint"] | None
    ) = None
    fact_text: str | None = Field(default=None, min_length=4, max_length=600)
    access_scope: Literal["shared_squad", "bot_only", "ceo_only"] | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    is_active: bool | None = None


class MemoryExtractRequest(BaseModel):
    namespace: MemoryNamespace = "standard"
    simulate_role: str | None = None


class MemoryWorkingClearRequest(BaseModel):
    namespace: MemoryNamespace = "standard"
    simulate_role: str | None = None


@router.get("/memory/overview", summary="Tổng quan 3 tầng Bộ nhớ dùng chung (Shared Memory Brain)")
async def get_memory_overview(
    request: Request,
    namespace: MemoryNamespace = Query(default="standard"),
    simulate_role: str | None = Query(default=None),
    source_channel: str = Query(default="hub_playground"),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=simulate_role,
        source_channel=source_channel,
    )
    _assert_namespace_access(principal, namespace=namespace, effective_role=effective_role)

    redis: Redis | None = getattr(request.app.state, "redis", None)
    tier1 = await inspect_working_memory(
        db, redis, user_id=principal.user_id, namespace=namespace
    )
    persona = await get_persona(db, user_id=principal.user_id, namespace=namespace)
    facts = await list_facts(
        db, user_id=principal.user_id, namespace=namespace, include_inactive=True
    )

    active_count = sum(1 for f in facts if f.is_active)
    embedded_count = sum(1 for f in facts if f.embedding is not None)
    return success_response(
        data={
            "user_id": principal.user_id,
            "user_name": principal.name,
            "effective_role": effective_role,
            "namespace": namespace,
            "can_access_ceo_private": (
                effective_role == "ceo" or principal.canonical_role in {"ceo", "admin"}
            ),
            "tier1_working": tier1,
            "tier2_persona": _serialize_persona(
                persona, user_id=principal.user_id, namespace=namespace
            ),
            "tier3_facts": [_serialize_fact(f) for f in facts],
            "stats": {
                "total_facts": len(facts),
                "active_facts": active_count,
                "embedded_facts": embedded_count,
            },
        }
    )


@router.put("/memory/persona", summary="Cập nhật hồ sơ phong cách (Tầng 2 · Member Persona)")
async def put_memory_persona(
    payload: PersonaUpsertRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=payload.simulate_role,
        source_channel="hub_playground",
    )
    _assert_namespace_access(
        principal, namespace=payload.namespace, effective_role=effective_role
    )
    persona = await upsert_persona(
        db,
        user_id=principal.user_id,
        namespace=payload.namespace,
        persona_json=payload.persona_json,
    )
    await db.commit()
    await db.refresh(persona)
    return success_response(
        data=_serialize_persona(
            persona, user_id=principal.user_id, namespace=payload.namespace
        )
    )


@router.post("/memory/facts", summary="Thêm mới Semantic Fact (Tầng 3 + Auto Embedding 1536d)")
async def post_memory_fact(
    payload: MemoryFactCreateRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=payload.simulate_role,
        source_channel="hub_playground",
    )
    _assert_namespace_access(
        principal, namespace=payload.namespace, effective_role=effective_role
    )
    settings: Settings = request.app.state.settings
    fact, was_dup = await create_fact_with_dedup(
        db,
        user_id=principal.user_id,
        namespace=payload.namespace,
        category=payload.category,
        fact_text=payload.fact_text,
        access_scope=payload.access_scope,
        confidence=payload.confidence,
        source_bot_id=payload.source_bot_id,
        settings=settings,
    )
    await db.commit()
    await db.refresh(fact)
    return success_response(
        data={
            "fact": _serialize_fact(fact),
            "was_duplicate": was_dup,
        }
    )


@router.patch("/memory/facts/{fact_id}", summary="Chỉnh sửa hoặc bật/tắt Semantic Fact")
async def patch_memory_fact(
    fact_id: uuid.UUID,
    payload: MemoryFactPatchRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    fact = await db.get(UserMemoryFact, fact_id)
    if fact is None:
        raise ApiError("Không tìm thấy ghi nhớ này.", status_code=404, code="ERR_AI_NOT_FOUND")
    if fact.user_id != principal.user_id and not principal.is_playground_admin:
        raise ApiError(
            "Bạn không có quyền chỉnh sửa ghi nhớ của thành viên khác.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_MEMORY",
        )
    settings: Settings = request.app.state.settings
    updated = await update_fact(
        db,
        fact=fact,
        category=payload.category,
        fact_text=payload.fact_text,
        access_scope=payload.access_scope,
        confidence=payload.confidence,
        is_active=payload.is_active,
        settings=settings,
    )
    await db.commit()
    await db.refresh(updated)
    return success_response(data=_serialize_fact(updated))


@router.delete("/memory/facts/{fact_id}", summary="Xóa Semantic Fact khỏi Bộ nhớ dùng chung")
async def delete_memory_fact(
    fact_id: uuid.UUID,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    fact = await db.get(UserMemoryFact, fact_id)
    if fact is None:
        raise ApiError("Không tìm thấy ghi nhớ này.", status_code=404, code="ERR_AI_NOT_FOUND")
    if fact.user_id != principal.user_id and not principal.is_playground_admin:
        raise ApiError(
            "Bạn không có quyền xóa ghi nhớ của thành viên khác.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_MEMORY",
        )
    await db.delete(fact)
    await db.commit()
    return success_response(data={"deleted": True, "id": str(fact_id)})


@router.post(
    "/memory/extract",
    summary="Chạy LLM Memory Extractor trích xuất ngay từ lịch sử chat thật",
)
async def trigger_memory_extract(
    payload: MemoryExtractRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=payload.simulate_role,
        source_channel="hub_playground",
    )
    _assert_namespace_access(
        principal, namespace=payload.namespace, effective_role=effective_role
    )
    settings: Settings = request.app.state.settings
    redis: Redis | None = getattr(request.app.state, "redis", None)
    try:
        result = await extract_memories_from_recent_chats(
            db,
            user_id=principal.user_id,
            namespace=payload.namespace,
            settings=settings,
            redis=redis,
        )
    except Exception as exc:  # noqa: BLE001
        raise ApiError(
            f"Trích xuất bộ nhớ thất bại: {exc}",
            status_code=503,
            code="ERR_AI_MEMORY_EXTRACT_FAILED",
        ) from exc
    return success_response(data=result)


@router.post("/memory/working/clear", summary="Xóa cache Tầng 1 (Redis Working Memory)")
async def clear_working_memory(
    payload: MemoryWorkingClearRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role = resolve_effective_role(
        principal,
        simulated_role=payload.simulate_role,
        source_channel="hub_playground",
    )
    _assert_namespace_access(
        principal, namespace=payload.namespace, effective_role=effective_role
    )
    redis: Redis | None = getattr(request.app.state, "redis", None)
    cleared = await clear_working_memory_namespace(
        db, redis, user_id=principal.user_id, namespace=payload.namespace
    )
    return success_response(data={"cleared_conversations": cleared})
