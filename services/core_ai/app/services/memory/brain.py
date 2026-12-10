from __future__ import annotations

import json
import math
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CanonicalRole
from app.core.config import Settings
from app.core.telemetry import get_logger
from app.models.bot import AiModelRoute
from app.models.chat import ChatConversation, ChatMessage
from app.models.memory import UserMemoryFact, UserMemoryPersona
from app.services.knowledge_ingestion import embed_texts_gemini, normalize_nfc
from app.services.llm.base import ChatMessageInput
from app.services.llm.router import ModelRouter, RouteExecutionResult
from app.services.memory.working import WorkingMemoryService

logger = get_logger("core_ai.memory.brain")

MemoryNamespace = Literal["standard", "ceo_private"]
MemoryCategory = Literal["preference", "habit", "project_context", "goal", "constraint"]
MemoryAccessScope = Literal["shared_squad", "bot_only", "ceo_only"]

VALID_CATEGORIES: frozenset[str] = frozenset(
    {"preference", "habit", "project_context", "goal", "constraint"}
)
VALID_SCOPES: frozenset[str] = frozenset({"shared_squad", "bot_only", "ceo_only"})

MEMORY_DEBOUNCE_MAX_TURNS = 5
MEMORY_DEBOUNCE_TTL_SECONDS = 180
PERSONA_MAX_TOKENS = 300
EMBEDDING_MODEL_NAME = "gemini-embedding-001"
_DEDUP_COSINE_THRESHOLD = 0.88


def resolve_memory_namespace(bot_id: str) -> MemoryNamespace:
    return "ceo_private" if bot_id == "prototype-5" else "standard"


def estimate_persona_tokens(persona_json: dict[str, Any]) -> int:
    if not persona_json:
        return 0
    raw = json.dumps(persona_json, ensure_ascii=False)
    return max(1, int(math.ceil(len(raw) / 3.8)))


def _normalize_fact_key(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", normalize_nfc(text).strip().lower())
    return re.sub(r"[^\w\s]", "", cleaned)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _extract_vec(raw_vec: Any) -> list[float] | None:
    if raw_vec is None:
        return None
    try:
        if hasattr(raw_vec, "to_list"):
            return [float(x) for x in raw_vec.to_list()]
        if isinstance(raw_vec, (list, tuple)):
            return [float(x) for x in raw_vec]
        if isinstance(raw_vec, str):
            stripped = raw_vec.strip().lstrip("[").rstrip("]")
            if not stripped:
                return None
            return [float(p) for p in stripped.split(",")]
    except Exception:  # noqa: BLE001
        return None
    return None


def _debounce_key(user_id: str, namespace: MemoryNamespace) -> str:
    return f"ai:mem:debounce:{user_id}:{namespace}"


async def increment_memory_debounce(
    redis: Redis | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> tuple[int, int]:
    """Increment Redis turn counter for memory debounce (5 turns / 180s window)."""
    if redis is None:
        return 0, 0
    key = _debounce_key(user_id, namespace)
    try:
        count = int(await redis.incr(key))
        await redis.expire(key, MEMORY_DEBOUNCE_TTL_SECONDS)
        ttl = int(await redis.ttl(key))
        return count, max(0, ttl)
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_debounce_incr_failed", error=str(exc))
        return 0, 0


async def get_memory_debounce_state(
    redis: Redis | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> dict[str, int]:
    if redis is None:
        return {
            "turns": 0,
            "max_turns": MEMORY_DEBOUNCE_MAX_TURNS,
            "ttl_seconds": 0,
        }
    key = _debounce_key(user_id, namespace)
    try:
        raw_val = await redis.get(key)
        ttl = int(await redis.ttl(key)) if raw_val is not None else 0
        return {
            "turns": int(raw_val) if raw_val is not None else 0,
            "max_turns": MEMORY_DEBOUNCE_MAX_TURNS,
            "ttl_seconds": max(0, ttl),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_debounce_read_failed", error=str(exc))
        return {
            "turns": 0,
            "max_turns": MEMORY_DEBOUNCE_MAX_TURNS,
            "ttl_seconds": 0,
        }


async def reset_memory_debounce(
    redis: Redis | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> None:
    if redis is None:
        return
    try:
        await redis.delete(_debounce_key(user_id, namespace))
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory_debounce_reset_failed", error=str(exc))


async def inspect_working_memory(
    db: AsyncSession,
    redis: Redis | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
    limit: int = 8,
) -> dict[str, Any]:
    """Inspect Tier 1 Redis Working Memory & recent messages for this user+namespace."""
    conv_stmt = (
        select(ChatConversation)
        .where(
            ChatConversation.user_id == user_id,
            ChatConversation.archived_at.is_(None),
            (
                ChatConversation.bot_id == "prototype-5"
                if namespace == "ceo_private"
                else ChatConversation.bot_id != "prototype-5"
            ),
        )
        .order_by(desc(ChatConversation.last_message_at), desc(ChatConversation.updated_at))
        .limit(5)
    )
    convs = list((await db.execute(conv_stmt)).scalars().all())
    conv_ids = [c.id for c in convs]
    conv_bot_map = {c.id: c.bot_id for c in convs}
    conv_title_map = {c.id: c.title for c in convs}

    redis_ttl_seconds = 0
    cached_conversations = 0
    if redis is not None and convs:
        for conv in convs:
            for prefix in ("ai:wm", "ai:wm:sim"):
                try:
                    ttl = int(await redis.ttl(f"{prefix}:{conv.id}"))
                    if ttl > 0:
                        cached_conversations += 1
                        redis_ttl_seconds = max(redis_ttl_seconds, ttl)
                        break
                except Exception:  # noqa: BLE001
                    break

    recent_items: list[dict[str, Any]] = []
    if conv_ids:
        msg_stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id.in_(conv_ids),
                ChatMessage.role.in_(("user", "assistant")),
            )
            .order_by(desc(ChatMessage.created_at))
            .limit(limit)
        )
        msgs = list((await db.execute(msg_stmt)).scalars().all())
        msgs.reverse()
        for m in msgs:
            recent_items.append(
                {
                    "id": str(m.id),
                    "conversation_id": str(m.conversation_id),
                    "conversation_title": conv_title_map.get(m.conversation_id, ""),
                    "bot_id": conv_bot_map.get(m.conversation_id, "prototype-1"),
                    "role": m.role,
                    "content": (m.content or "")[:360],
                    "created_at": m.created_at.isoformat(),
                }
            )

    debounce = await get_memory_debounce_state(redis, user_id=user_id, namespace=namespace)
    return {
        "redis_ttl_seconds": redis_ttl_seconds,
        "cached_conversations": cached_conversations,
        "active_conversations": len(convs),
        "debounce": debounce,
        "recent_messages": recent_items,
    }


async def clear_working_memory_namespace(
    db: AsyncSession,
    redis: Redis | None,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> int:
    conv_stmt = (
        select(ChatConversation)
        .where(
            ChatConversation.user_id == user_id,
            ChatConversation.archived_at.is_(None),
            (
                ChatConversation.bot_id == "prototype-5"
                if namespace == "ceo_private"
                else ChatConversation.bot_id != "prototype-5"
            ),
        )
        .order_by(desc(ChatConversation.updated_at))
        .limit(20)
    )
    convs = list((await db.execute(conv_stmt)).scalars().all())
    wm = WorkingMemoryService(redis)
    cleared = 0
    for conv in convs:
        await wm.clear(conversation_id=conv.id, simulated_role=conv.simulated_role)
        cleared += 1
    await reset_memory_debounce(redis, user_id=user_id, namespace=namespace)
    return cleared


async def get_persona(
    db: AsyncSession,
    *,
    user_id: str,
    namespace: MemoryNamespace,
) -> UserMemoryPersona | None:
    stmt = select(UserMemoryPersona).where(
        UserMemoryPersona.user_id == user_id,
        UserMemoryPersona.namespace == namespace,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def upsert_persona(
    db: AsyncSession,
    *,
    user_id: str,
    namespace: MemoryNamespace,
    persona_json: dict[str, Any],
    mark_extracted: bool = False,
) -> UserMemoryPersona:
    cleaned = {
        str(k).strip()[:64]: (
            normalize_nfc(str(v)).strip()[:320] if isinstance(v, str) else v
        )
        for k, v in persona_json.items()
        if str(k).strip() and v is not None and str(v).strip() != ""
    }
    token_est = estimate_persona_tokens(cleaned)
    now = datetime.now(UTC)

    existing = await get_persona(db, user_id=user_id, namespace=namespace)
    if existing is None:
        persona = UserMemoryPersona(
            user_id=user_id,
            namespace=namespace,
            persona_json=cleaned,
            token_estimate=token_est,
            version=1,
            last_extracted_at=now if mark_extracted else None,
        )
        db.add(persona)
        await db.flush()
        return persona

    existing.persona_json = cleaned
    existing.token_estimate = token_est
    existing.version = int(existing.version) + 1
    if mark_extracted:
        existing.last_extracted_at = now
    await db.flush()
    return existing


async def list_facts(
    db: AsyncSession,
    *,
    user_id: str,
    namespace: MemoryNamespace,
    include_inactive: bool = True,
) -> list[UserMemoryFact]:
    stmt = select(UserMemoryFact).where(
        UserMemoryFact.user_id == user_id,
        UserMemoryFact.namespace == namespace,
    )
    if not include_inactive:
        stmt = stmt.where(UserMemoryFact.is_active.is_(True))
    stmt = stmt.order_by(
        UserMemoryFact.is_active.desc(),
        UserMemoryFact.confidence.desc(),
        desc(UserMemoryFact.updated_at),
    )
    return list((await db.execute(stmt)).scalars().all())


async def create_fact_with_dedup(
    db: AsyncSession,
    *,
    user_id: str,
    namespace: MemoryNamespace,
    category: str,
    fact_text: str,
    access_scope: str | None = None,
    confidence: float = 0.85,
    source_bot_id: str | None = None,
    source_conversation_id: uuid.UUID | None = None,
    settings: Settings,
) -> tuple[UserMemoryFact, bool]:
    """Create a semantic fact with 1536-dim embedding & duplicate detection."""
    cleaned_text = normalize_nfc(fact_text).strip()[:600]
    safe_category = category if category in VALID_CATEGORIES else "preference"
    if namespace == "ceo_private":
        safe_scope = "ceo_only"
    else:
        safe_scope = (
            access_scope
            if access_scope in {"shared_squad", "bot_only"}
            else "shared_squad"
        )
    safe_conf = max(0.0, min(1.0, float(confidence)))

    existing_facts = await list_facts(
        db, user_id=user_id, namespace=namespace, include_inactive=False
    )
    norm_new = _normalize_fact_key(cleaned_text)
    for ex in existing_facts:
        if _normalize_fact_key(ex.fact_text) == norm_new:
            return ex, True

    vec_list = await embed_texts_gemini([cleaned_text], settings=settings)
    new_vec = vec_list[0] if vec_list else None

    if new_vec is not None:
        for ex in existing_facts:
            ex_vec = _extract_vec(ex.embedding)
            if ex_vec and _cosine_similarity(new_vec, ex_vec) >= _DEDUP_COSINE_THRESHOLD:
                return ex, True

    fact = UserMemoryFact(
        user_id=user_id,
        namespace=namespace,
        category=safe_category,
        fact_text=cleaned_text,
        embedding=new_vec,
        embedding_model=EMBEDDING_MODEL_NAME,
        access_scope=safe_scope,
        source_bot_id=source_bot_id,
        source_conversation_id=source_conversation_id,
        confidence=safe_conf,
        is_active=True,
    )
    db.add(fact)
    await db.flush()
    return fact, False


async def update_fact(
    db: AsyncSession,
    *,
    fact: UserMemoryFact,
    category: str | None = None,
    fact_text: str | None = None,
    access_scope: str | None = None,
    confidence: float | None = None,
    is_active: bool | None = None,
    settings: Settings,
) -> UserMemoryFact:
    if category is not None and category in VALID_CATEGORIES:
        fact.category = category
    if access_scope is not None and access_scope in VALID_SCOPES:
        fact.access_scope = "ceo_only" if fact.namespace == "ceo_private" else (
            access_scope if access_scope != "ceo_only" else "shared_squad"
        )
    if confidence is not None:
        fact.confidence = max(0.0, min(1.0, float(confidence)))
    if is_active is not None:
        fact.is_active = is_active
    if fact_text is not None:
        cleaned = normalize_nfc(fact_text).strip()[:600]
        if cleaned and cleaned != fact.fact_text:
            fact.fact_text = cleaned
            vec_list = await embed_texts_gemini([cleaned], settings=settings)
            if vec_list and vec_list[0] is not None:
                fact.embedding = vec_list[0]
                fact.embedding_model = EMBEDDING_MODEL_NAME
    await db.flush()
    return fact


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


async def extract_memories_from_recent_chats(
    db: AsyncSession,
    *,
    user_id: str,
    namespace: MemoryNamespace,
    settings: Settings,
    redis: Redis | None,
) -> dict[str, Any]:
    """Run real LLM Memory Extractor on the user's recent chats in this namespace."""
    t0 = time.perf_counter()

    conv_stmt = (
        select(ChatConversation)
        .where(
            ChatConversation.user_id == user_id,
            ChatConversation.archived_at.is_(None),
            (
                ChatConversation.bot_id == "prototype-5"
                if namespace == "ceo_private"
                else ChatConversation.bot_id != "prototype-5"
            ),
        )
        .order_by(desc(ChatConversation.last_message_at), desc(ChatConversation.updated_at))
        .limit(8)
    )
    convs = list((await db.execute(conv_stmt)).scalars().all())
    if not convs:
        await reset_memory_debounce(redis, user_id=user_id, namespace=namespace)
        return {
            "analyzed_messages": 0,
            "extracted_facts": 0,
            "skipped_duplicates": 0,
            "persona_updated": False,
            "model_used": None,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "detail": "Chưa có hội thoại nào trong namespace này để trích xuất.",
        }

    conv_ids = [c.id for c in convs]
    conv_bot_map = {c.id: c.bot_id for c in convs}
    msg_stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.conversation_id.in_(conv_ids),
            ChatMessage.role.in_(("user", "assistant")),
        )
        .order_by(desc(ChatMessage.created_at))
        .limit(36)
    )
    msgs = list((await db.execute(msg_stmt)).scalars().all())
    msgs.reverse()

    user_msgs = [m for m in msgs if m.role == "user" and (m.content or "").strip()]
    if not user_msgs:
        await reset_memory_debounce(redis, user_id=user_id, namespace=namespace)
        return {
            "analyzed_messages": 0,
            "extracted_facts": 0,
            "skipped_duplicates": 0,
            "persona_updated": False,
            "model_used": None,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "detail": "Chưa có tin nhắn người dùng đủ nội dung để trích xuất.",
        }

    # Pick an active fast chat route (prefer Flash / Flash-Lite)
    route_rows = list(
        (
            await db.execute(
                select(AiModelRoute).where(
                    AiModelRoute.capability == "chat",
                    AiModelRoute.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    if not route_rows:
        raise RuntimeError("Không tìm thấy model chat đang hoạt động để chạy Memory Extractor.")
    route_rows.sort(
        key=lambda r: (
            0 if "flash" in r.name and "pro" not in r.name else 1,
            int((r.default_params or {}).get("priority", 999)),
        )
    )
    primary_route = route_rows[0]

    existing_persona = await get_persona(db, user_id=user_id, namespace=namespace)
    existing_facts = await list_facts(
        db, user_id=user_id, namespace=namespace, include_inactive=False
    )

    transcript_lines: list[str] = []
    for m in msgs[-24:]:
        bot_label = conv_bot_map.get(m.conversation_id, "prototype-1")
        speaker = "USER" if m.role == "user" else f"BOT({bot_label})"
        snippet = normalize_nfc(m.content or "").strip().replace("\n", " ")[:420]
        if snippet:
            transcript_lines.append(f"[{speaker}]: {snippet}")

    system_prompt = (
        "Bạn là bộ trích xuất Trí nhớ Dài hạn (Shared Member Memory Extractor) của Picare Office.\n"
        "NHIỆM VỤ: Đọc lịch sử hội thoại và CHỈ trích xuất thông tin bền vững, có ích cho các "
        "lượt chat tương lai của thành viên này (gu trình bày, cách xưng hô, dự án/kênh đang phụ "
        "trách, mục tiêu kinh doanh, quy tắc/ràng buộc làm việc).\n"
        "TUYỆT ĐỐI KHÔNG lưu câu chào hỏi xã giao, số liệu nhất thời, hoặc suy đoán không có "
        "trong lời người dùng.\n"
        "TRẢ VỀ DUY NHẤT 1 JSON OBJECT hợp lệ (không giải thích ngoài JSON) đúng cấu trúc:\n"
        "{\n"
        '  "persona_updates": {\n'
        '    "address_style": "chuỗi ngắn hoặc bỏ trống nếu chưa rõ",\n'
        '    "preferred_tone": "chuỗi ngắn hoặc bỏ trống",\n'
        '    "format_preference": "chuỗi ngắn hoặc bỏ trống",\n'
        '    "role_focus": "chuỗi ngắn hoặc bỏ trống"\n'
        "  },\n"
        '  "facts": [\n'
        "    {\n"
        '      "category": "preference | habit | project_context | goal | constraint",\n'
        '      "fact_text": "1 câu tiếng Việt ngắn gọn, rõ nghĩa, dưới 220 ký tự",\n'
        '      "confidence": 0.85\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "Tối đa 5 facts mới chất lượng nhất; nếu không có thông tin mới đáng nhớ thì để "
        '`"facts": []`.'
    )

    persona_snapshot_str = json.dumps(
        existing_persona.persona_json if existing_persona else {},
        ensure_ascii=False,
    )
    user_prompt = (
        f"NAMESPACE: {namespace}\n"
        f"PERSONA HIỆN TẠI: {persona_snapshot_str}\n"
        f"FACTS HIỆN CÓ ({len(existing_facts)}):\n"
        + "\n".join(f"- [{f.category}] {f.fact_text}" for f in existing_facts[:15])
        + "\n\nLỊCH SỬ HỘI THOẠI GẦN NHẤT:\n"
        + "\n".join(transcript_lines)
    )

    router = ModelRouter(settings, redis=redis)
    exec_state = RouteExecutionResult(route=primary_route)
    raw_chunks: list[str] = []
    async for chunk in router.stream_chat_with_fallback(
        db,
        primary_route=primary_route,
        messages=[ChatMessageInput(role="user", content=user_prompt)],
        system_instruction=system_prompt,
        temperature=0.1,
        enable_web_search=False,
        thinking_level_override="LOW",
        execution_state=exec_state,
    ):
        if chunk.delta:
            raw_chunks.append(chunk.delta)

    parsed = _parse_json_object("".join(raw_chunks))
    persona_updates_raw = parsed.get("persona_updates")
    persona_updated = False
    if isinstance(persona_updates_raw, dict):
        merged_persona = dict(existing_persona.persona_json if existing_persona else {})
        changed = False
        for key in ("address_style", "preferred_tone", "format_preference", "role_focus"):
            val = persona_updates_raw.get(key)
            if isinstance(val, str) and val.strip():
                cleaned_val = normalize_nfc(val).strip()[:220]
                if merged_persona.get(key) != cleaned_val:
                    merged_persona[key] = cleaned_val
                    changed = True
        if changed or existing_persona is None:
            await upsert_persona(
                db,
                user_id=user_id,
                namespace=namespace,
                persona_json=merged_persona,
                mark_extracted=True,
            )
            persona_updated = changed
        else:
            existing_persona.last_extracted_at = datetime.now(UTC)

    extracted_count = 0
    skipped_dups = 0
    latest_conv = convs[0]
    raw_facts = parsed.get("facts")
    if isinstance(raw_facts, list):
        for item in raw_facts[:6]:
            if not isinstance(item, dict):
                continue
            ft = str(item.get("fact_text") or "").strip()
            if len(ft) < 12:
                continue
            cat = str(item.get("category") or "preference").strip().lower()
            conf = float(item.get("confidence") or 0.82)
            _fact, was_dup = await create_fact_with_dedup(
                db,
                user_id=user_id,
                namespace=namespace,
                category=cat,
                fact_text=ft,
                access_scope="ceo_only" if namespace == "ceo_private" else "shared_squad",
                confidence=conf,
                source_bot_id=latest_conv.bot_id,
                source_conversation_id=latest_conv.id,
                settings=settings,
            )
            if was_dup:
                skipped_dups += 1
            else:
                extracted_count += 1

    await db.commit()
    await reset_memory_debounce(redis, user_id=user_id, namespace=namespace)
    latency_ms = int((time.perf_counter() - t0) * 1000)

    detail = (
        f"Đã phân tích {len(msgs)} tin nhắn bằng {exec_state.route.model_name}: "
        f"thêm {extracted_count} fact mới, bỏ qua {skipped_dups} mục trùng lặp"
        + (" và cập nhật Persona." if persona_updated else ".")
    )
    return {
        "analyzed_messages": len(msgs),
        "extracted_facts": extracted_count,
        "skipped_duplicates": skipped_dups,
        "persona_updated": persona_updated,
        "model_used": exec_state.route.model_name,
        "latency_ms": latency_ms,
        "detail": detail,
    }


async def retrieve_member_memory_context(
    db: AsyncSession,
    *,
    user_id: str,
    bot_id: str,
    effective_role: CanonicalRole,
    query: str,
    settings: Settings,
    max_facts: int = 6,
    precomputed_embedding: list[float] | None = None,
) -> str:
    """Build bounded <picare_member_memory_brain> context for live LLM turns."""
    namespace = resolve_memory_namespace(bot_id)
    if namespace == "ceo_private" and effective_role not in {"ceo", "admin"}:
        return ""

    persona = await get_persona(db, user_id=user_id, namespace=namespace)
    facts = await list_facts(
        db, user_id=user_id, namespace=namespace, include_inactive=False
    )

    # Filter facts by access_scope strictly
    eligible_facts: list[UserMemoryFact] = []
    for f in facts:
        if f.access_scope == "ceo_only" and namespace != "ceo_private":
            continue
        if f.access_scope == "bot_only" and f.source_bot_id and f.source_bot_id != bot_id:
            continue
        eligible_facts.append(f)

    if (persona is None or not persona.persona_json) and not eligible_facts:
        return ""

    selected_facts = eligible_facts
    if len(eligible_facts) > max_facts and query.strip():
        q_vec = precomputed_embedding
        if q_vec is None:
            q_vecs = await embed_texts_gemini(
                [query.strip()],
                settings=settings,
                task_type="RETRIEVAL_QUERY",
            )
            q_vec = q_vecs[0] if q_vecs else None
        if q_vec is not None:
            scored = []
            for f in eligible_facts:
                f_vec = _extract_vec(f.embedding)
                sim = _cosine_similarity(q_vec, f_vec) if f_vec else 0.0
                rank_score = 0.65 * sim + 0.35 * float(f.confidence)
                scored.append((rank_score, f))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            selected_facts = [f for _, f in scored[:max_facts]]
        else:
            selected_facts = eligible_facts[:max_facts]
    else:
        selected_facts = eligible_facts[:max_facts]

    sections: list[str] = []
    if persona is not None and persona.persona_json:
        p_lines = [
            f"- {k}: {v}"
            for k, v in persona.persona_json.items()
            if str(v).strip()
        ]
        if p_lines:
            sections.append("Hồ sơ phong cách làm việc (Member Persona):\n" + "\n".join(p_lines))

    if selected_facts:
        f_lines = [
            f"- [{f.category}] {f.fact_text}"
            for f in selected_facts
        ]
        sections.append("Ghi nhớ dài hạn đã xác nhận (Semantic Facts):\n" + "\n".join(f_lines))

    if not sections:
        return ""

    return (
        "<picare_member_memory_brain>\n"
        f"NAMESPACE BỘ NHỚ: {namespace} (chỉ dùng cho thành viên hiện tại; áp dụng tự nhiên "
        "gu trình bày & bối cảnh công việc, không cần nhắc cứng nhắc 'theo bộ nhớ của bạn').\n\n"
        + "\n\n".join(sections)
        + "\n</picare_member_memory_brain>"
    )
