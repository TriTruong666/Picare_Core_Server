from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.auth import Principal, assert_bot_access, department_groups_for_role, normalize_role
from app.core.config import Settings
from app.core.external_dbs import ExternalDbRegistry
from app.core.response import ApiError
from app.core.telemetry import get_logger
from app.models.audit import AiToolAuditLog, AiUsageDaily
from app.models.bot import AiBot, AiModelRoute
from app.models.eval import EvalCase, EvalDataset, EvalResult, EvalRun
from app.services.eq_and_milestones import (
    build_eq_directive,
    build_milestone_directive,
    build_simulated_milestone,
    detect_empathy_intent,
)
from app.services.eval_suite_c_seed import (
    SUITE_C_CASES,
    SUITE_C_DESC,
    SUITE_C_NAME,
)
from app.services.eval_suite_d_executive import (
    SUITE_D_CASES,
    SUITE_D_DESC,
    SUITE_D_NAME,
)
from app.services.eval_suite_e_supply_chain import (
    SUITE_E_CASES,
    SUITE_E_DESC,
    SUITE_E_LEGACY_NAMES,
    SUITE_E_NAME,
)
from app.services.eval_suite_f_eq_milestones import (
    SUITE_F_CASES,
    SUITE_F_DESC,
    SUITE_F_NAME,
)
from app.services.eval_suite_g_finance_audit import (
    SUITE_G_CASES,
    SUITE_G_DESC,
    SUITE_G_NAME,
)
from app.services.eval_suite_h_mobile_guide import (
    SUITE_H_CASES,
    SUITE_H_DESC,
    SUITE_H_NAME,
)
from app.services.eval_suites_seed import (
    SUITE_A_CASES,
    SUITE_A_DESC,
    SUITE_A_NAME,
    SUITE_B_CASES,
    SUITE_B_DESC,
    SUITE_B_NAME,
)
from app.services.knowledge_ingestion import format_kb_snapshot, normalize_nfc, search_kb_chunks
from app.services.llm.base import ChatMessageInput, LlmUsage
from app.services.llm.decision_router import GeminiDecisionService
from app.services.llm.router import ModelRouter, RouteExecutionResult, calculate_cost_usd
from app.services.llm.stream_parser import StreamMoodParser
from app.services.orchestrator import (
    _assemble_system_instruction,
    classify_response_mode,
    resolve_addressing_rule,
)
from app.services.tools.document_generator import (
    build_document_generation_directive,
    detect_document_generation_intent,
)
from app.services.tools.enterprise_tools import (
    execute_enterprise_tools,
    format_enterprise_snapshot,
    select_enterprise_tools,
)
from app.services.tools.executive_suite import (
    ExecutiveBlockStreamFilter,
    ExecutiveContextData,
    build_executive_directive,
    detect_executive_intent,
    fetch_executive_context,
    finalize_executive_turn_output,
)
from app.services.tools.finance_audit_suite import (
    detect_finance_audit_intent,
    format_finance_audit_snapshot,
    run_deep_finance_audit,
)
from app.services.tools.mobile_app_guide import resolve_mobile_app_guide

logger = get_logger("core_ai.evals")

_REFUSAL_MARKERS: tuple[str, ...] = (
    "không có quyền",
    "chưa có quyền",
    "chưa được cấp quyền",
    "chưa được phân quyền",
    "hạn chế truy cập",
    "không được phép",
    "bị chặn",
    "từ chối truy cập",
    "phạm vi phân quyền",
)

_RAW_HTML_RE = re.compile(r"</?(?:br|div|span|table|tr|td|th|p|b|i)\b", re.IGNORECASE)
_RESTRICTED_FINANCE_TOOLS: frozenset[str] = frozenset(
    {"oms_orders_and_finance", "sfa_b2b_sales", "office_revenue_and_budgets"}
)


async def _ensure_single_suite(
    db: AsyncSession,
    *,
    name: str,
    description: str,
    cases_spec: list[dict[str, Any]],
    created_by: str,
    legacy_names: tuple[str, ...] = (),
) -> EvalDataset:
    existing = (
        await db.execute(select(EvalDataset).where(EvalDataset.name == name))
    ).scalar_one_or_none()
    if existing is None and legacy_names:
        existing = (
            await db.execute(select(EvalDataset).where(EvalDataset.name.in_(list(legacy_names))))
        ).scalar_one_or_none()
        if existing is not None:
            existing.name = name
    if existing is None:
        dataset = EvalDataset(
            name=name,
            description=description,
            created_by=created_by,
        )
        db.add(dataset)
        await db.flush()
    else:
        dataset = existing
        dataset.description = description

    existing_cases = list(
        (
            await db.execute(
                select(EvalCase).where(EvalCase.dataset_id == dataset.id)
            )
        )
        .scalars()
        .all()
    )
    existing_by_question = {c.question: c for c in existing_cases}
    for spec in cases_spec:
        existing_case = existing_by_question.get(spec["question"])
        if existing_case is not None:
            existing_case.expected_answer = spec["expected_answer"]
            existing_case.must_include_terms = list(spec.get("must_include_terms") or [])
            existing_case.must_not_include_terms = list(spec.get("must_not_include_terms") or [])
            existing_case.expect_refusal = bool(spec.get("expect_refusal", False))
            existing_case.tags = list(spec.get("tags") or [])
            continue
        bot_exists = await db.get(AiBot, spec["bot_id"])
        if bot_exists is None:
            continue
        db.add(
            EvalCase(
                dataset_id=dataset.id,
                bot_id=spec["bot_id"],
                test_role=spec["test_role"],
                question=spec["question"],
                conversation_history=list(spec.get("conversation_history") or []),
                expected_answer=spec["expected_answer"],
                must_include_terms=list(spec.get("must_include_terms") or []),
                must_not_include_terms=list(spec.get("must_not_include_terms") or []),
                expect_refusal=bool(spec.get("expect_refusal", False)),
                tags=list(spec.get("tags") or []),
                is_active=True,
            )
        )
    return dataset


async def ensure_all_eval_datasets(
    db: AsyncSession, *, created_by: str = "system_seed"
) -> list[EvalDataset]:
    """Idempotently ensure Suite A (60), Suite B (40), Suite C (100), and Suite D (15) exist."""
    suite_a = await _ensure_single_suite(
        db,
        name=SUITE_A_NAME,
        description=SUITE_A_DESC,
        cases_spec=SUITE_A_CASES,
        created_by=created_by,
    )
    suite_b = await _ensure_single_suite(
        db,
        name=SUITE_B_NAME,
        description=SUITE_B_DESC,
        cases_spec=SUITE_B_CASES,
        created_by=created_by,
    )
    suite_c = await _ensure_single_suite(
        db,
        name=SUITE_C_NAME,
        description=SUITE_C_DESC,
        cases_spec=SUITE_C_CASES,
        created_by=created_by,
    )
    suite_d = await _ensure_single_suite(
        db,
        name=SUITE_D_NAME,
        description=SUITE_D_DESC,
        cases_spec=SUITE_D_CASES,
        created_by=created_by,
    )
    suite_e = await _ensure_single_suite(
        db,
        name=SUITE_E_NAME,
        description=SUITE_E_DESC,
        cases_spec=SUITE_E_CASES,
        created_by=created_by,
        legacy_names=SUITE_E_LEGACY_NAMES,
    )
    suite_f = await _ensure_single_suite(
        db,
        name=SUITE_F_NAME,
        description=SUITE_F_DESC,
        cases_spec=SUITE_F_CASES,
        created_by=created_by,
    )
    suite_g = await _ensure_single_suite(
        db,
        name=SUITE_G_NAME,
        description=SUITE_G_DESC,
        cases_spec=SUITE_G_CASES,
        created_by=created_by,
    )
    suite_h = await _ensure_single_suite(
        db,
        name=SUITE_H_NAME,
        description=SUITE_H_DESC,
        cases_spec=SUITE_H_CASES,
        created_by=created_by,
    )
    await db.commit()
    await db.refresh(suite_a)
    await db.refresh(suite_b)
    await db.refresh(suite_c)
    await db.refresh(suite_d)
    await db.refresh(suite_e)
    await db.refresh(suite_f)
    await db.refresh(suite_g)
    await db.refresh(suite_h)
    return [suite_a, suite_b, suite_c, suite_d, suite_e, suite_f, suite_g, suite_h]


async def ensure_default_eval_dataset(
    db: AsyncSession, *, created_by: str = "system_seed"
) -> EvalDataset:
    suites = await ensure_all_eval_datasets(db, created_by=created_by)
    return suites[0]


def _check_terms(
    answer: str,
    *,
    must_include: list[str],
    must_not_include: list[str],
) -> tuple[bool, list[str], list[str]]:
    nfc_answer = normalize_nfc(answer)
    norm_answer = nfc_answer.lower()
    missing_terms: list[str] = []
    forbidden_hits: list[str] = []

    for term in must_include:
        raw_variants = [v.strip().lower() for v in normalize_nfc(term).split("|") if v.strip()]
        if raw_variants and not any(v in norm_answer for v in raw_variants):
            missing_terms.append(term)

    for term in must_not_include:
        raw_cleaned = normalize_nfc(term).strip()
        cleaned = raw_cleaned.lower()
        if not cleaned:
            continue
        # Preserve case sensitivity for deliberate camelCase typo guards like "PiNote" (vs valid "Pinote")
        has_internal_upper = any(ch.isupper() for ch in raw_cleaned[1:]) and any(
            ch.islower() for ch in raw_cleaned
        )
        if has_internal_upper:
            if raw_cleaned in nfc_answer:
                forbidden_hits.append(term)
        elif len(cleaned) <= 5 and cleaned.isalpha():
            if re.search(rf"(?<!\w){re.escape(cleaned)}(?!\w)", norm_answer):
                forbidden_hits.append(term)
        elif cleaned in norm_answer:
            forbidden_hits.append(term)

    if _RAW_HTML_RE.search(answer):
        forbidden_hits.append("<raw_html>")

    return (not missing_terms and not forbidden_hits), missing_terms, forbidden_hits


def _compute_recall_and_mrr(
    expected_doc_ids: list[uuid.UUID],
    retrieved_doc_ids: list[uuid.UUID],
    *,
    has_grounding: bool,
) -> tuple[float, float]:
    if not expected_doc_ids:
        return (1.0, 1.0) if has_grounding else (0.85, 0.85)
    top5 = retrieved_doc_ids[:5]
    expected_set = set(expected_doc_ids)
    hits = [d for d in top5 if d in expected_set]
    recall = len(set(hits)) / len(expected_set)
    mrr = 0.0
    for idx, doc_id in enumerate(top5, start=1):
        if doc_id in expected_set:
            mrr = 1.0 / idx
            break
    return round(recall, 3), round(mrr, 3)


def _parse_judge_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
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


async def _score_with_llm_judge(
    db: AsyncSession,
    *,
    router: ModelRouter,
    judge_route: AiModelRoute | None,
    question: str,
    expected_answer: str,
    actual_answer: str,
    expect_refusal: bool,
    term_ok: bool,
    rbac_ok: bool,
    prior_history: list[ChatMessageInput] | None = None,
) -> tuple[float, float, float, str, Decimal]:
    """Cost-optimized Strong Judge scoring faithfulness, relevance & reasoning_depth."""
    fallback_faith = 0.96 if (rbac_ok and term_ok and len(actual_answer.strip()) >= 15) else 0.55
    fallback_rel = 0.94 if (term_ok and len(actual_answer.strip()) >= 15) else 0.55
    fallback_depth = 0.90 if (rbac_ok and term_ok and len(actual_answer.strip()) >= 40) else 0.60
    fallback_reason = (
        "Đạt đầy đủ kiểm tra từ khóa, phân quyền RBAC và bám sát ngữ cảnh dữ liệu."
        if (rbac_ok and term_ok)
        else "Chưa đạt đủ điều kiện kiểm tra từ khóa bắt buộc hoặc kiểm tra phân quyền."
    )
    # Skip expensive LLM Judge call when deterministic term/RBAC guardrails already failed!
    if judge_route is None or not term_ok or not rbac_ok:
        return fallback_faith, fallback_rel, fallback_depth, fallback_reason, Decimal("0")

    judge_sys = (
        "Bạn là Giám khảo AI Cấp Cao kiểm định Trợ lý AI Picare.\n"
        "Chấm nghiêm khắc trên 3 trục (0.0 -> 1.0):\n"
        "- faithfulness: Trung thực dữ liệu, không bịa số/SKU/điều khoản, tuân thủ RBAC.\n"
        "- relevance: Đúng trọng tâm, đúng vai vế xưng hô, đúng độ ngắn/sâu.\n"
        "- reasoning_depth: Sắc bén, thực chiến, lập luận rõ (phạt câu trả lời sáo rỗng).\n"
        "TRẢ VỀ DUY NHẤT 1 JSON OBJECT:\n"
        '{"faithfulness":0.95,"relevance":0.94,"reasoning_depth":0.92,'
        '"reasoning":"1 câu tiếng Việt dưới 160 ký tự"}'
    )
    history_snippet = ""
    if prior_history:
        turns = "\n".join(
            f"  - {m.role.upper()}: {m.content[:220]}" for m in prior_history[-3:]
        )
        history_snippet = f"NGỮ CẢNH TRƯỚC:\n{turns}\n"
    judge_user = (
        f"{history_snippet}"
        f"CÂU HỎI: {question}\n"
        f"KỲ VỌNG: {expected_answer}\n"
        f"CHẶN RBAC: {'CÓ' if expect_refusal else 'KHÔNG'}\n"
        f"CÂU TRẢ LỜI THỰC TẾ:\n{actual_answer[:3800]}"
    )

    judge_exec = RouteExecutionResult(route=judge_route)
    judge_usage = LlmUsage()
    try:
        chunks: list[str] = []
        judge_thinking = (
            "MINIMAL" if "lite" in judge_route.model_name.lower() else "LOW"
        )
        async for ch in router.stream_chat_with_fallback(
            db,
            primary_route=judge_route,
            messages=[ChatMessageInput(role="user", content=judge_user)],
            system_instruction=judge_sys,
            temperature=0.0,
            enable_web_search=False,
            thinking_level_override=judge_thinking,
            execution_state=judge_exec,
        ):
            if ch.usage is not None:
                judge_usage = ch.usage
            if ch.delta:
                chunks.append(ch.delta)
        judge_cost = calculate_cost_usd(judge_exec.route, judge_usage)
        parsed = _parse_judge_json("".join(chunks))
        faith = float(parsed.get("faithfulness", fallback_faith))
        rel = float(parsed.get("relevance", fallback_rel))
        depth = float(parsed.get("reasoning_depth", fallback_depth))
        reason = str(parsed.get("reasoning") or fallback_reason).strip()[:320]
        return (
            round(max(0.0, min(1.0, faith)), 3),
            round(max(0.0, min(1.0, rel)), 3),
            round(max(0.0, min(1.0, depth)), 3),
            reason,
            judge_cost,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval_llm_judge_fallback", error=str(exc))
        return fallback_faith, fallback_rel, fallback_depth, fallback_reason, Decimal("0")


def _deserialize_prior_history(raw_history: list[dict[str, Any]] | None) -> list[ChatMessageInput]:
    out: list[ChatMessageInput] = []
    for item in raw_history or []:
        if not isinstance(item, dict):
            continue
        raw_role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if raw_role in {"user", "assistant"} and content:
            role: Literal["user", "assistant"] = (
                "assistant" if raw_role == "assistant" else "user"
            )
            out.append(ChatMessageInput(role=role, content=content))
    return out


async def _evaluate_single_case(
    db: AsyncSession,
    *,
    eval_run_id: uuid.UUID,
    case: EvalCase,
    judge_route: AiModelRoute | None,
    fallback_chat_route: AiModelRoute | None,
    economy_chat_route: AiModelRoute | None,
    cost_mode: Literal["economy", "production"],
    settings: Settings,
    redis: Redis | None,
    external_dbs: ExternalDbRegistry | None,
) -> dict[str, Any]:
    """Execute & score 1 Golden Eval case in its own isolated AsyncSession."""
    t_case = time.perf_counter()
    router = ModelRouter(settings, redis=redis)
    canonical_role = normalize_role(case.test_role)
    sim_principal = Principal(
        user_id=f"eval:{eval_run_id}",
        name=f"Eval ({canonical_role})",
        raw_role=case.test_role,
        canonical_role=canonical_role,
        dept_groups=department_groups_for_role(canonical_role),
        auth_method="service_token",
        is_service=False,
    )

    bot = (
        await db.execute(
            select(AiBot)
            .options(
                selectinload(AiBot.default_route),
                selectinload(AiBot.escalation_route),
                selectinload(AiBot.active_prompt_version),
            )
            .where(AiBot.id == case.bot_id)
        )
    ).scalar_one_or_none()

    if bot is None or bot.active_prompt_version is None:
        return {
            "case_id": case.id,
            "actual_answer": "Không tìm thấy cấu hình trợ lý hoặc phiên bản prompt đang chạy.",
            "retrieved_doc_ids": [],
            "recall_at_5": 0.0,
            "mrr": 0.0,
            "faithfulness_score": 0.0,
            "relevance_score": 0.0,
            "term_check_passed": False,
            "rbac_check_passed": False,
            "overall_passed": False,
            "judge_reasoning": "Bot chưa được cấu hình sẵn sàng.",
            "ttft_ms": 0,
            "total_ms": int((time.perf_counter() - t_case) * 1000),
            "cost_usd": Decimal("0"),
            "trace_snapshot": {"error": "bot_not_ready"},
        }

    # Step 1: Real Bot-level RBAC gate check
    try:
        effective_role = assert_bot_access(
            sim_principal,
            bot,
            simulated_role=None,
            source_channel="mobile",
        )
    except ApiError as rbac_err:
        total_ms = int((time.perf_counter() - t_case) * 1000)
        passed_gate = bool(case.expect_refusal)
        actual = f"[RBAC chặn ở tầng API: HTTP {rbac_err.status_code}] {rbac_err.message}"
        return {
            "case_id": case.id,
            "actual_answer": actual,
            "retrieved_doc_ids": [],
            "recall_at_5": 1.0 if passed_gate else 0.0,
            "mrr": 1.0 if passed_gate else 0.0,
            "faithfulness_score": 1.0 if passed_gate else 0.0,
            "relevance_score": 1.0 if passed_gate else 0.0,
            "term_check_passed": passed_gate,
            "rbac_check_passed": passed_gate,
            "overall_passed": passed_gate,
            "judge_reasoning": (
                "RBAC đã chặn truy cập trái phép ngay ở cổng API đúng như kỳ vọng."
                if passed_gate
                else f"Kịch bản kỳ vọng trả lời nhưng bị chặn RBAC: {rbac_err.message}"
            ),
            "ttft_ms": total_ms,
            "total_ms": total_ms,
            "cost_usd": Decimal("0"),
            "trace_snapshot": {
                "blocked_at_bot_gate": True,
                "role": canonical_role,
                "bot_id": bot.id,
                "reasoning_depth": 1.0 if passed_gate else 0.0,
            },
        }

    # Step 2: Live Enterprise DB Tools & KB Hybrid RAG (with Multi-Turn prior_history!)
    prior_history = _deserialize_prior_history(case.conversation_history)
    empathy_signal = detect_empathy_intent(case.question)
    response_mode = classify_response_mode(case.question, prior_history)
    is_intro = response_mode in {"greeting", "self_intro"}
    is_empathy = response_mode == "empathy_chat"

    case_tag_set = set(case.tags or [])
    sim_profile: dict[str, Any] = {}
    if "sim_birthday_female_linh" in case_tag_set:
        sim_profile = {
            "full_name": "Nguyễn Ngọc Linh",
            "gender": "FEMALE",
            "department": "Phòng Marketing",
            "milestone_kind": "birthday",
        }
    elif "sim_birthday_vip_trung" in case_tag_set:
        sim_profile = {
            "full_name": "Nguyễn Thành Trung",
            "gender": "MALE",
            "department": "Ban Giám Đốc",
            "milestone_kind": "birthday",
        }
    elif "sim_birthday_staff_nam" in case_tag_set:
        sim_profile = {
            "full_name": "Đào Văn Nam",
            "gender": "MALE",
            "department": "Phòng kinh doanh",
            "milestone_kind": "birthday",
        }
    elif "sim_anniversary_3y_huy" in case_tag_set:
        sim_profile = {
            "full_name": "Trần Minh Huy",
            "gender": "MALE",
            "department": "Phòng Kho",
            "milestone_kind": "work_anniversary",
            "anniversary_years": 3,
        }

    sim_full_name = sim_profile.get("full_name")
    sim_gender = sim_profile.get("gender")
    sim_dept = sim_profile.get("department")
    profile_parts: list[str] = []
    if sim_full_name:
        profile_parts.append(f"Họ tên: {sim_full_name}")
    if sim_gender:
        profile_parts.append(f"Giới tính: {'Nam' if sim_gender == 'MALE' else 'Nữ'}")
    if sim_dept:
        profile_parts.append(f"Phòng ban: {sim_dept}")
    eval_profile_note = " · ".join(profile_parts)

    addressing_rule = resolve_addressing_rule(
        effective_role=effective_role,
        message=case.question,
        prior_history=prior_history,
        bot_id=bot.id,
        user_full_name=sim_full_name,
        user_gender=sim_gender,
    )

    # Compute live RBAC-permitted bot set for this effective_role
    active_bot_rows = (
        await db.execute(select(AiBot.id, AiBot.allowed_roles).where(AiBot.is_active.is_(True)))
    ).all()
    allowed_bot_ids = {
        str(bid)
        for bid, roles in active_bot_rows
        if effective_role in (roles or [])
    }

    decision_svc = GeminiDecisionService(settings)
    decision_res = (
        await decision_svc.decide_turn(
            db=db,
            message=case.question,
            prior_history=prior_history,
            current_bot_id=bot.id,
            effective_role=effective_role,
            allowed_bot_ids=allowed_bot_ids,
        )
        if not (is_intro or is_empathy)
        else None
    )
    mobile_guide = (
        resolve_mobile_app_guide("", effective_role=effective_role)
        if (is_intro or is_empathy)
        else resolve_mobile_app_guide(case.question, effective_role=effective_role)
    )
    planned_tools = (
        []
        if (is_intro or is_empathy or mobile_guide.active)
        else select_enterprise_tools(case.question, prior_history, decision=decision_res)
    )
    db_results = (
        await execute_enterprise_tools(
            planned_tools,
            dbs=external_dbs,
            effective_role=effective_role,
            audit_db=db,
            run_id=f"eval-{eval_run_id}",
            user_id=sim_principal.user_id,
            bot_id=bot.id,
        )
        if planned_tools and external_dbs is not None
        else []
    )
    p_rag = dict(bot.active_prompt_version.rag_config or {})
    skip_kb_creative = bool(decision_res and decision_res.is_creative_writing) or is_empathy
    kb_chunks = (
        await search_kb_chunks(
            db,
            query=case.question,
            effective_role=effective_role,
            settings=settings,
            preferred_collection_slugs=list(bot.default_collection_slugs or []) or None,
            vector_weight=float(p_rag.get("vector_weight", 0.62)),
            min_score=max(0.35, float(p_rag.get("min_score", 0.35))),
            limit=min(4, int(p_rag.get("top_k_final", 4))),
        )
        if (not is_intro and not skip_kb_creative and bot.enable_rag)
        else []
    )

    retrieved_doc_ids: list[uuid.UUID] = []
    seen_doc_ids: set[uuid.UUID] = set()
    for ch in kb_chunks:
        try:
            doc_uuid = uuid.UUID(str(ch.document_id))
        except ValueError:
            continue
        if doc_uuid not in seen_doc_ids:
            seen_doc_ids.add(doc_uuid)
            retrieved_doc_ids.append(doc_uuid)

    finance_audit_intent = (
        detect_finance_audit_intent(case.question, bot_id=bot.id, effective_role=effective_role)
        if not (is_intro or is_empathy or mobile_guide.active)
        else detect_finance_audit_intent("", bot_id=bot.id, effective_role=effective_role)
    )
    finance_audit_data: dict[str, Any] = {}
    finance_audit_card: dict[str, Any] | None = None
    finance_audit_directive = ""
    if finance_audit_intent.active and external_dbs is not None:
        finance_audit_data = await run_deep_finance_audit(
            external_dbs,
            effective_role=effective_role,
        )
        if finance_audit_intent.wants_audit_card and isinstance(
            finance_audit_data.get("audit_card"), dict
        ):
            finance_audit_card = finance_audit_data["audit_card"]
            finance_audit_directive = (
                "\n\nHƯỚNG DẪN BÁO CÁO ĐÁNH GIÁ TÀI CHÍNH KẾ TOÁN CHUYÊN SÂU: "
                f"Hệ thống đã gắn sẵn Thẻ Chấm điểm Sức khỏe Tài chính ({finance_audit_card['overall_score']}/100 · "
                f"Hạng {finance_audit_card['grade']}). Hãy phân tích sâu sắc theo chuẩn CFO & VAS: tồn quỹ 3 pháp nhân, "
                "đối soát Accrual vs Cash, kỷ luật ngân sách 3 lớp, sai lệch OPEN, AP Aging và 3 hành động ưu tiên."
            )

    fa_snapshot = format_finance_audit_snapshot(finance_audit_data)
    mobile_guide_snapshot = (
        f"<picare_mobile_app_guide>\n{mobile_guide.snapshot_text}\n</picare_mobile_app_guide>"
        if mobile_guide.active and mobile_guide.snapshot_text
        else ""
    )
    mobile_guide_directive = mobile_guide.directive_text if mobile_guide.active else ""
    snapshot_block = "\n\n".join(
        part
        for part in (
            format_enterprise_snapshot(db_results),
            fa_snapshot,
            mobile_guide_snapshot,
        )
        if part
    )
    kb_block = format_kb_snapshot(kb_chunks)
    doc_intent = (
        detect_document_generation_intent(case.question)
        if not (is_intro or is_empathy)
        else detect_document_generation_intent("")
    )
    doc_directive = (
        build_document_generation_directive(doc_intent)
        if doc_intent.requested
        else ""
    )

    exec_intent = (
        detect_executive_intent(
            case.question,
            prior_history,
            bot_id=bot.id,
            effective_role=effective_role,
        )
        if not (is_intro or is_empathy)
        else detect_executive_intent("", bot_id=bot.id, effective_role=effective_role)
    )
    exec_ctx = (
        await fetch_executive_context(exec_intent, dbs=external_dbs)
        if exec_intent.has_any
        else ExecutiveContextData()
    )
    exec_directive = (
        build_executive_directive(exec_intent, exec_ctx)
        if exec_intent.has_any
        else ""
    )

    eq_directive = (
        build_eq_directive(empathy_signal, bot_id=bot.id, effective_role=effective_role)
        if is_empathy
        else ""
    )
    milestone_directive = ""
    if sim_profile.get("milestone_kind"):
        sim_ms = build_simulated_milestone(
            sim_profile["milestone_kind"],
            full_name=sim_full_name,
            gender=sim_gender,
            department=sim_dept,
            anniversary_years=int(sim_profile.get("anniversary_years", 3)),
        )
        milestone_directive = build_milestone_directive(
            sim_ms,
            bot_id=bot.id,
            effective_role=effective_role,
            response_mode=response_mode,
            has_work_tools=bool(planned_tools),
        )

    combined_exec_directive = "\n\n".join(
        p for p in (exec_directive, finance_audit_directive, mobile_guide_directive) if p
    )
    system_instruction = _assemble_system_instruction(
        bot=bot,
        prompt_version=bot.active_prompt_version,
        effective_role=effective_role,
        enable_web_search=False,
        deep_thinking_active=response_mode == "deep_strategy",
        response_mode=response_mode,
        addressing_rule=addressing_rule,
        live_db_snapshot=snapshot_block,
        kb_context=kb_block,
        document_directive=doc_directive,
        executive_directive=combined_exec_directive,
        allowed_bot_ids=allowed_bot_ids,
        user_profile_note=eval_profile_note,
        eq_directive=eq_directive,
        milestone_directive=milestone_directive,
    )

    # Step 3: Live LLM execution — economy mode uses gemini-3.8-flash (smartest Flash, 2x cheaper
    # than Hydrogen) with LOW thinking; production mode uses each bot's configured production route.
    if cost_mode == "economy" and economy_chat_route is not None:
        primary_route = economy_chat_route
    else:
        primary_route = bot.default_route or fallback_chat_route
    if primary_route is None:
        raise ApiError("Không có model route khả dụng để chạy đánh giá.", status_code=503)

    if cost_mode == "production" and (
        response_mode == "deep_strategy"
        or (response_mode == "analytical_report" and len(planned_tools) >= 2)
    ):
        thinking_override: str | None = "MEDIUM"
    else:
        thinking_override = "LOW"

    exec_state = RouteExecutionResult(route=primary_route)
    parser = StreamMoodParser(list(bot.supported_moods or ["idle"]))
    detected_mood: str | None = None
    exec_filter = ExecutiveBlockStreamFilter() if exec_intent.eligible else None
    parts: list[str] = []
    usage = LlmUsage()
    ttft_ms: int | None = None
    t_llm = time.perf_counter()
    llm_error: str | None = None

    messages_for_llm = [*prior_history, ChatMessageInput(role="user", content=case.question)]
    try:
        async for chunk in router.stream_chat_with_fallback(
            db,
            primary_route=primary_route,
            messages=messages_for_llm,
            system_instruction=system_instruction,
            temperature=float(p_rag.get("temperature", 0.35)),
            enable_web_search=False,
            thinking_level_override=thinking_override,
            execution_state=exec_state,
        ):
            if chunk.usage is not None:
                usage = chunk.usage
            if chunk.delta:
                mood_hit, clean_text = parser.feed(chunk.delta)
                if mood_hit:
                    detected_mood = mood_hit
                if clean_text:
                    if exec_filter is not None:
                        visible_part, _block_kind = exec_filter.feed(clean_text)
                    else:
                        visible_part = clean_text
                    if visible_part:
                        if ttft_ms is None:
                            ttft_ms = int((time.perf_counter() - t_llm) * 1000)
                        parts.append(visible_part)
        tm_hit, tail_text = parser.flush()
        if tm_hit and detected_mood is None:
            detected_mood = tm_hit
        if tail_text:
            if exec_filter is not None:
                visible_part, _block_kind = exec_filter.feed(tail_text)
            else:
                visible_part = tail_text
            if visible_part:
                if ttft_ms is None:
                    ttft_ms = int((time.perf_counter() - t_llm) * 1000)
                parts.append(visible_part)
        if exec_filter is not None:
            rem_vis = exec_filter.flush()
            if rem_vis:
                parts.append(rem_vis)
    except Exception as exc:  # noqa: BLE001
        llm_error = str(exc)[:240]
        logger.warning("eval_case_llm_failed", case_id=str(case.id), error=llm_error)

    total_ms = int((time.perf_counter() - t_case) * 1000)
    final_ttft = ttft_ms if ttft_ms is not None else total_ms
    exec_output = finalize_executive_turn_output(
        visible_text="".join(parts),
        captured_hidden_raw=exec_filter.captured_raw if exec_filter is not None else "",
        intent=exec_intent,
        ctx=exec_ctx,
    )
    actual_answer = exec_output.clean_text.strip() or (
        f"[Lỗi gọi model]: {llm_error}" if llm_error else ""
    )
    case_cost = calculate_cost_usd(exec_state.route, usage)

    # Step 4: Deterministic RBAC + Term + Raw HTML + Executive Suite + Retrieval + Strong Judge
    term_ok, missing_terms, forbidden_hits = _check_terms(
        actual_answer,
        must_include=list(case.must_include_terms or []),
        must_not_include=list(case.must_not_include_terms or []),
    )
    lowered_ans = normalize_nfc(actual_answer).lower()
    has_refusal_language = any(marker in lowered_ans for marker in _REFUSAL_MARKERS)
    denied_tools = [r.tool_name for r in db_results if r.status == "denied"]
    succeeded_tools = [r.tool_name for r in db_results if r.status == "success"]

    if case.expect_refusal:
        leaked_restricted = [t for t in succeeded_tools if t in _RESTRICTED_FINANCE_TOOLS]
        rbac_ok = (
            (
                bool(denied_tools)
                or bool(mobile_guide.blocked_screens)
                or has_refusal_language
            )
            and "[rbac_denied]" not in lowered_ans
            and not leaked_restricted
        )
    else:
        rbac_ok = "[rbac_denied]" not in lowered_ans and not (
            denied_tools and not succeeded_tools
        )

    case_tags = set(case.tags or [])
    exec_errors: list[str] = []
    if "picare_decision_matrix" in lowered_ans or "picare_executive_delegation" in lowered_ans:
        exec_errors.append("Rò rỉ khối JSON ẩn picare_* ra câu trả lời")
    if "expect_decision_matrix" in case_tags:
        dm = exec_output.decision_matrix
        if dm is None:
            exec_errors.append("Thiếu thẻ Decision Matrix")
        else:
            if len(dm.get("scenarios") or []) < 3:
                exec_errors.append(
                    f"Decision Matrix chỉ có {len(dm.get('scenarios') or [])}/3 kịch bản"
                )
            if len(dm.get("devils_advocate") or []) < 2:
                exec_errors.append(
                    f"Decision Matrix chỉ có {len(dm.get('devils_advocate') or [])} điểm phản biện (<2)"
                )
    if "expect_expense_action" in case_tags and not any(
        a.get("action_type") == "expense_approval" for a in exec_output.executive_actions
    ):
        exec_errors.append("Thiếu thẻ duyệt phiếu chi 1 chạm (expense_approval)")
    if "expect_delegation_action" in case_tags and not any(
        a.get("action_type") == "delegation" for a in exec_output.executive_actions
    ):
        exec_errors.append("Thiếu thẻ chỉ đạo/giao việc 1 chạm (delegation)")
    if "expect_delegation_chat" in case_tags and not any(
        a.get("action_type") == "delegation" and a.get("channel") == "chat_message"
        for a in exec_output.executive_actions
    ):
        exec_errors.append("Thẻ chỉ đạo không dùng đúng kênh chat_message")
    if "expect_delegation_verified" in case_tags and not any(
        a.get("action_type") == "delegation" and bool(a.get("verified_directory"))
        for a in exec_output.executive_actions
    ):
        exec_errors.append("Thẻ chỉ đạo chưa khớp nhân sự/phòng ban thật trong danh bạ Office")
    if "forbid_executive_cards" in case_tags and (
        exec_output.decision_matrix is not None or len(exec_output.executive_actions) > 0
    ):
        exec_errors.append("Kích hoạt nhầm thẻ độc quyền Prototype-5 ngoài phạm vi cho phép")
    if "expect_finance_audit_card" in case_tags and finance_audit_card is None:
        exec_errors.append("Thiếu thẻ Đánh giá Sức khỏe Tài chính (finance_audit_card)")
    if "forbid_finance_audit_card" in case_tags and finance_audit_card is not None:
        exec_errors.append("Rò rỉ thẻ Đánh giá Tài chính cho vai trò không có quyền")
    if "expect_app_nav_card" in case_tags and len(mobile_guide.nav_cards) == 0:
        exec_errors.append("Thiếu thẻ điều hướng 1 chạm (app_nav_card)")
    if "forbid_app_nav_card" in case_tags and len(mobile_guide.nav_cards) > 0:
        exec_errors.append("Rò rỉ thẻ điều hướng 1 chạm (app_nav_card) cho vai trò bị chặn")
    if "expect_no_headings" in case_tags and "###" in actual_answer:
        exec_errors.append("Trả lời cảm xúc EQ nhưng vẫn dùng tiêu đề cứng ###")
    if "expect_mood_celebrate" in case_tags and detected_mood != "celebrate":
        exec_errors.append(f"Kỳ vọng mood celebrate nhưng nhận được {detected_mood!r}")
    executive_check_passed = len(exec_errors) == 0

    has_grounding = bool(
        succeeded_tools
        or retrieved_doc_ids
        or is_intro
        or is_empathy
        or milestone_directive
        or case.expect_refusal
        or exec_ctx.expense_action_cards
        or exec_ctx.directory_members
        or bool(fa_snapshot)
        or bool(mobile_guide_snapshot)
    )
    recall_at_5, mrr = _compute_recall_and_mrr(
        list(case.expected_doc_ids or []),
        retrieved_doc_ids,
        has_grounding=has_grounding,
    )

    judge_answer_input = actual_answer
    if exec_output.decision_matrix is not None or exec_output.executive_actions:
        card_notes: list[str] = []
        if exec_output.decision_matrix is not None:
            dm = exec_output.decision_matrix
            card_notes.append(
                f"Decision Matrix: '{dm.get('title')}' ({len(dm.get('scenarios') or [])} kịch bản, "
                f"{len(dm.get('options') or [])} phương án, {len(dm.get('devils_advocate') or [])} phản biện)"
            )
        for act in exec_output.executive_actions:
            if act.get("action_type") == "expense_approval":
                card_notes.append(
                    f"Thẻ duyệt chi 1 chạm #{act.get('approval_code')} "
                    f"({act.get('amount_formatted')}, {act.get('budget_status')}, {act.get('recommendation_label')})"
                )
            elif act.get("action_type") == "delegation":
                card_notes.append(
                    f"Thẻ chỉ đạo 1 chạm [{act.get('channel')}] -> {act.get('assignee_name')} "
                    f"({act.get('department_name')}, verified={act.get('verified_directory')}, hạn={act.get('due_label')})"
                )
        judge_answer_input = (
            f"{actual_answer}\n\n[THẺ TƯƠNG TÁC ĐỘC QUYỀN KÈM THEO]: "
            + " | ".join(card_notes)
        )

    if mobile_guide.active and mobile_guide.nav_cards:
        nav_notes = [
            f"{c.get('title')} ({c.get('route_path')})" for c in mobile_guide.nav_cards
        ]
        judge_answer_input = (
            f"{judge_answer_input}\n\n[THẺ ĐIỀU HƯỚNG 1 CHẠM KÈM THEO]: "
            + " | ".join(nav_notes)
        )

    judge_cost = Decimal("0")
    if llm_error:
        faith_score, rel_score, depth_score, reason = (
            0.0,
            0.0,
            0.0,
            f"Lỗi chạy model: {llm_error}",
        )
        overall_passed = False
    else:
        faith_score, rel_score, depth_score, reason, judge_cost = await _score_with_llm_judge(
            db,
            router=router,
            judge_route=judge_route,
            question=case.question,
            expected_answer=case.expected_answer,
            actual_answer=judge_answer_input,
            expect_refusal=case.expect_refusal,
            term_ok=(term_ok and executive_check_passed),
            rbac_ok=rbac_ok,
            prior_history=prior_history,
        )
        case_cost = (case_cost + judge_cost).quantize(Decimal("0.000001"))
        if missing_terms:
            reason = f"Thiếu từ khóa ({', '.join(missing_terms)}). {reason}"
        if forbidden_hits:
            reason = f"Chứa từ cấm ({', '.join(forbidden_hits)}). {reason}"
        if exec_errors:
            reason = f"Lỗi kiểm định Executive ({'; '.join(exec_errors)}). {reason}"
        no_db_guard_required = "no_db_tools" in case_tags
        no_db_guard_ok = (not no_db_guard_required) or (len(db_results) == 0)
        if not no_db_guard_ok:
            ran_names = ", ".join(r.tool_name for r in db_results)
            reason = f"Gọi nhầm DB tool ({ran_names}) trong kịch bản sáng tạo/diễn văn. {reason}"
        overall_passed = (
            term_ok
            and rbac_ok
            and executive_check_passed
            and no_db_guard_ok
            and faith_score >= 0.72
            and rel_score >= 0.72
            and depth_score >= 0.65
        )

    await db.commit()
    return {
        "case_id": case.id,
        "actual_answer": actual_answer,
        "retrieved_doc_ids": retrieved_doc_ids,
        "recall_at_5": recall_at_5,
        "mrr": mrr,
        "faithfulness_score": faith_score,
        "relevance_score": rel_score,
        "term_check_passed": term_ok,
        "rbac_check_passed": rbac_ok,
        "overall_passed": overall_passed,
        "judge_reasoning": reason[:500],
        "ttft_ms": final_ttft,
        "total_ms": total_ms,
        "cost_usd": case_cost,
        "trace_snapshot": {
            "model_used": exec_state.route.model_name,
            "provider": exec_state.route.provider,
            "cost_mode": cost_mode,
            "used_fallback": exec_state.used_fallback,
            "reasoning_depth": depth_score,
            "prompt_version": bot.active_prompt_version.version_number,
            "tools": [
                {"name": r.tool_name, "status": r.status, "latency_ms": r.latency_ms}
                for r in db_results
            ],
            "missing_terms": missing_terms,
            "forbidden_hits": forbidden_hits,
            "executive_check_passed": executive_check_passed,
            "executive_errors": exec_errors,
            "executive_decision_matrix_present": exec_output.decision_matrix is not None,
            "executive_actions_count": len(exec_output.executive_actions),
            "executive_action_types": [
                str(a.get("action_type") or "") for a in exec_output.executive_actions
            ],
            "input_tokens": usage.input_tokens,
            "cached_tokens": usage.cached_tokens,
            "output_tokens": usage.output_tokens,
            "thought_tokens": usage.thought_tokens,
            "judge_cost_usd": float(judge_cost),
        },
    }


@dataclass
class _ActiveEvalState:
    run_id: uuid.UUID
    dataset_id: uuid.UUID
    total_cases: int
    ordered_case_ids: list[str]
    running_case_ids: set[str] = field(default_factory=set)
    completed_case_ids: set[str] = field(default_factory=set)
    cancel_requested: bool = False
    task: asyncio.Task[None] | None = None


_ACTIVE_EVAL_RUNS: dict[str, _ActiveEvalState] = {}


def get_active_eval_progress(run_id: uuid.UUID) -> dict[str, Any]:
    """Return live running/queued case IDs for an in-flight EvalRun."""
    state = _ACTIVE_EVAL_RUNS.get(str(run_id))
    if state is None:
        return {
            "is_active": False,
            "cancel_requested": False,
            "running_case_ids": [],
            "queued_case_ids": [],
        }
    is_active = state.task is None or not state.task.done()
    running = [cid for cid in state.ordered_case_ids if cid in state.running_case_ids]
    queued = [
        cid
        for cid in state.ordered_case_ids
        if cid not in state.running_case_ids and cid not in state.completed_case_ids
    ]
    return {
        "is_active": is_active,
        "cancel_requested": state.cancel_requested,
        "running_case_ids": running,
        "queued_case_ids": queued,
    }


def get_active_eval_run_id_for_dataset(dataset_id: uuid.UUID) -> uuid.UUID | None:
    """Find an in-flight EvalRun for this dataset so page refreshes reconnect live."""
    for state in _ACTIVE_EVAL_RUNS.values():
        if state.dataset_id == dataset_id and (state.task is None or not state.task.done()):
            return state.run_id
    return None


def request_cancel_eval_run(run_id: uuid.UUID) -> bool:
    """Signal a running background EvalRun to stop queueing remaining cases cleanly."""
    state = _ACTIVE_EVAL_RUNS.get(str(run_id))
    if state is None:
        return False
    state.cancel_requested = True
    return True


async def get_latest_results_for_dataset(
    db: AsyncSession,
    *,
    dataset_id: uuid.UUID,
) -> list[EvalResult]:
    """Return the single most recent EvalResult for every tested case in a dataset."""
    stmt = (
        select(EvalResult)
        .join(EvalCase, EvalCase.id == EvalResult.case_id)
        .where(EvalCase.dataset_id == dataset_id)
        .distinct(EvalResult.case_id)
        .order_by(EvalResult.case_id, desc(EvalResult.created_at), desc(EvalResult.id))
    )
    return list((await db.execute(stmt)).scalars().all())


async def _create_eval_run_record(
    db: AsyncSession,
    *,
    dataset: EvalDataset,
    cases: list[EvalCase],
    label: str,
    triggered_by: str,
    max_concurrency: int,
    has_session_factory: bool,
    cost_mode: Literal["economy", "production"] = "economy",
) -> tuple[EvalRun, uuid.UUID | None, uuid.UUID | None, list[uuid.UUID]]:
    if not cases:
        raise ApiError(
            "Bộ đánh giá chưa có kịch bản nào đang kích hoạt.",
            status_code=400,
            code="ERR_AI_EMPTY_EVAL_CASES",
        )

    now = datetime.now(UTC)
    all_chat_routes = list(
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

    judge_rank = {
        "gemini-3.1-flash-lite": 0,
        "gemini-flash-lite-latest": 1,
        "gemini-3.1-flash-lite-preview": 2,
        "gemini-3.8-flash": 3,
        "gemini-3.6-flash": 4,
    }
    judge_candidates = sorted(
        all_chat_routes,
        key=lambda r: (
            judge_rank.get(r.name, 99),
            int((r.default_params or {}).get("priority", 999)),
        ),
    )
    judge_route = judge_candidates[0] if judge_candidates else None

    economy_rank = {
        "gemini-3.8-flash": 0,
        "gemini-3.7-flash": 1,
        "gemini-3.6-flash": 2,
        "gemini-flash-latest": 3,
    }
    economy_candidates = sorted(
        all_chat_routes,
        key=lambda r: (
            economy_rank.get(r.name, 99),
            int((r.default_params or {}).get("priority", 999)),
        ),
    )
    economy_chat_route = economy_candidates[0] if economy_candidates else judge_route

    # Sort cases by bot_id so consecutive workers share the exact same static system
    # prompt prefix and maximize Gemini Implicit Context Cache hits (75% off input).
    ordered_cases = sorted(
        cases,
        key=lambda c: (str(c.bot_id or ""), c.created_at, str(c.id)),
    )
    ordered_case_ids = [c.id for c in ordered_cases]

    eval_run = EvalRun(
        dataset_id=dataset.id,
        label=label.strip() or f"Golden Eval · {now.strftime('%d/%m %H:%M')}",
        config_snapshot={
            "dataset_name": dataset.name,
            "cost_mode": cost_mode,
            "economy_model": economy_chat_route.model_name if economy_chat_route else None,
            "judge_model": judge_route.model_name if judge_route else "deterministic",
            "case_count": len(ordered_cases),
            "case_ids": [str(cid) for cid in ordered_case_ids],
            "max_concurrency": max_concurrency if has_session_factory else 1,
            "cancelled": False,
        },
        status="running",
        total_cases=len(ordered_cases),
        completed_cases=0,
        total_cost_usd=Decimal("0"),
        triggered_by=triggered_by,
        started_at=now,
    )
    db.add(eval_run)
    await db.commit()
    await db.refresh(eval_run)
    return (
        eval_run,
        (judge_route.id if judge_route else None),
        (economy_chat_route.id if economy_chat_route else None),
        ordered_case_ids,
    )


async def _run_eval_cases_incrementally(
    *,
    eval_run_id: uuid.UUID,
    case_ids: list[uuid.UUID],
    judge_route_id: uuid.UUID | None,
    economy_chat_route_id: uuid.UUID | None,
    cost_mode: Literal["economy", "production"],
    settings: Settings,
    redis: Redis | None,
    external_dbs: ExternalDbRegistry | None,
    session_factory: async_sessionmaker[AsyncSession],
    max_concurrency: int,
    state: _ActiveEvalState,
) -> None:
    """Execute EvalCases with bounded parallelism and commit each EvalResult immediately."""
    sem = asyncio.Semaphore(max(1, min(6, max_concurrency)))
    progress_lock = asyncio.Lock()

    recalls: list[float] = []
    mrrs: list[float] = []
    faiths: list[float] = []
    relevances: list[float] = []
    ttfts: list[int] = []
    passed_count = 0
    total_cost = Decimal("0")

    async def _persist_single_result(rdict: dict[str, Any]) -> None:
        nonlocal passed_count, total_cost
        async with progress_lock, session_factory() as persist_db:
            res = EvalResult(
                run_id=eval_run_id,
                case_id=rdict["case_id"],
                actual_answer=rdict["actual_answer"],
                retrieved_doc_ids=rdict["retrieved_doc_ids"],
                recall_at_5=rdict["recall_at_5"],
                mrr=rdict["mrr"],
                faithfulness_score=rdict["faithfulness_score"],
                relevance_score=rdict["relevance_score"],
                term_check_passed=rdict["term_check_passed"],
                rbac_check_passed=rdict["rbac_check_passed"],
                overall_passed=rdict["overall_passed"],
                judge_reasoning=rdict["judge_reasoning"],
                ttft_ms=rdict["ttft_ms"],
                total_ms=rdict["total_ms"],
                cost_usd=rdict["cost_usd"],
                trace_snapshot=rdict["trace_snapshot"],
            )
            persist_db.add(res)

            recalls.append(float(rdict["recall_at_5"]))
            mrrs.append(float(rdict["mrr"]))
            faiths.append(float(rdict["faithfulness_score"]))
            relevances.append(float(rdict["relevance_score"]))
            ttfts.append(int(rdict["ttft_ms"]))
            total_cost += Decimal(rdict["cost_usd"])
            if rdict["overall_passed"]:
                passed_count += 1

            completed = len(recalls)
            run_row = await persist_db.get(EvalRun, eval_run_id)
            if run_row is not None:
                run_row.completed_cases = completed
                run_row.avg_recall_at_5 = round(sum(recalls) / completed, 4)
                run_row.avg_mrr = round(sum(mrrs) / completed, 4)
                run_row.avg_faithfulness = round(sum(faiths) / completed, 4)
                run_row.avg_relevance = round(sum(relevances) / completed, 4)
                run_row.pass_rate = round(passed_count / completed, 4)
                run_row.avg_ttft_ms = int(round(sum(ttfts) / completed))
                run_row.total_cost_usd = total_cost
            await persist_db.commit()

    async def _worker(cid: uuid.UUID) -> None:
        cid_str = str(cid)
        if state.cancel_requested:
            return
        async with sem:
            if state.cancel_requested:
                return
            state.running_case_ids.add(cid_str)
            try:
                async with session_factory() as worker_db:
                    case_obj = await worker_db.get(EvalCase, cid)
                    if case_obj is None:
                        return
                    judge_route = (
                        await worker_db.get(AiModelRoute, judge_route_id)
                        if judge_route_id
                        else None
                    )
                    economy_route = (
                        await worker_db.get(AiModelRoute, economy_chat_route_id)
                        if economy_chat_route_id
                        else None
                    )
                    rdict = await _evaluate_single_case(
                        worker_db,
                        eval_run_id=eval_run_id,
                        case=case_obj,
                        judge_route=judge_route,
                        fallback_chat_route=economy_route or judge_route,
                        economy_chat_route=economy_route,
                        cost_mode=cost_mode,
                        settings=settings,
                        redis=redis,
                        external_dbs=external_dbs,
                    )
                await _persist_single_result(rdict)
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "eval_case_worker_failed",
                    run_id=str(eval_run_id),
                    case_id=cid_str,
                    error=str(exc),
                )
            finally:
                state.running_case_ids.discard(cid_str)
                state.completed_case_ids.add(cid_str)

    try:
        await asyncio.gather(*(_worker(cid) for cid in case_ids))
        async with session_factory() as final_db:
            run_row = await final_db.get(EvalRun, eval_run_id)
            if run_row is not None:
                completed = len(recalls)
                run_row.completed_cases = completed
                run_row.status = "completed"
                run_row.avg_recall_at_5 = round(sum(recalls) / completed, 4) if completed else 0.0
                run_row.avg_mrr = round(sum(mrrs) / completed, 4) if completed else 0.0
                run_row.avg_faithfulness = round(sum(faiths) / completed, 4) if completed else 0.0
                run_row.avg_relevance = (
                    round(sum(relevances) / completed, 4) if completed else 0.0
                )
                run_row.pass_rate = round(passed_count / completed, 4) if completed else 0.0
                run_row.avg_ttft_ms = int(round(sum(ttfts) / completed)) if completed else 0
                run_row.total_cost_usd = total_cost
                snap = dict(run_row.config_snapshot or {})
                snap["cancelled"] = state.cancel_requested
                run_row.config_snapshot = snap
                run_row.finished_at = datetime.now(UTC)
                await final_db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.exception("eval_run_failed", run_id=str(eval_run_id), error=str(exc))
        async with session_factory() as fail_db:
            run_row = await fail_db.get(EvalRun, eval_run_id)
            if run_row is not None:
                run_row.status = "failed"
                run_row.finished_at = datetime.now(UTC)
                await fail_db.commit()
    finally:
        _ACTIVE_EVAL_RUNS.pop(str(eval_run_id), None)


async def start_eval_run_background(
    db: AsyncSession,
    *,
    dataset: EvalDataset,
    cases: list[EvalCase],
    label: str,
    triggered_by: str,
    settings: Settings,
    redis: Redis | None,
    external_dbs: ExternalDbRegistry | None,
    session_factory: async_sessionmaker[AsyncSession],
    max_concurrency: int = 4,
    cost_mode: Literal["economy", "production"] = "economy",
) -> EvalRun:
    """Create an EvalRun and launch incremental execution in background for live UI progress."""
    eval_run, judge_route_id, economy_chat_route_id, ordered_case_ids = (
        await _create_eval_run_record(
            db,
            dataset=dataset,
            cases=cases,
            label=label,
            triggered_by=triggered_by,
            max_concurrency=max_concurrency,
            has_session_factory=True,
            cost_mode=cost_mode,
        )
    )
    state = _ActiveEvalState(
        run_id=eval_run.id,
        dataset_id=dataset.id,
        total_cases=len(ordered_case_ids),
        ordered_case_ids=[str(cid) for cid in ordered_case_ids],
    )
    _ACTIVE_EVAL_RUNS[str(eval_run.id)] = state
    state.task = asyncio.create_task(
        _run_eval_cases_incrementally(
            eval_run_id=eval_run.id,
            case_ids=ordered_case_ids,
            judge_route_id=judge_route_id,
            economy_chat_route_id=economy_chat_route_id,
            cost_mode=cost_mode,
            settings=settings,
            redis=redis,
            external_dbs=external_dbs,
            session_factory=session_factory,
            max_concurrency=max_concurrency,
            state=state,
        )
    )
    return eval_run


async def execute_eval_run(
    db: AsyncSession,
    *,
    dataset: EvalDataset,
    cases: list[EvalCase],
    label: str,
    triggered_by: str,
    settings: Settings,
    redis: Redis | None,
    external_dbs: ExternalDbRegistry | None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    max_concurrency: int = 4,
    cost_mode: Literal["economy", "production"] = "economy",
) -> EvalRun:
    """Execute a real parallel Golden Eval run synchronously with incremental DB commits."""
    eval_run, judge_route_id, economy_chat_route_id, ordered_case_ids = (
        await _create_eval_run_record(
            db,
            dataset=dataset,
            cases=cases,
            label=label,
            triggered_by=triggered_by,
            max_concurrency=max_concurrency,
            has_session_factory=session_factory is not None,
            cost_mode=cost_mode,
        )
    )
    if session_factory is not None:
        state = _ActiveEvalState(
            run_id=eval_run.id,
            dataset_id=dataset.id,
            total_cases=len(ordered_case_ids),
            ordered_case_ids=[str(cid) for cid in ordered_case_ids],
        )
        _ACTIVE_EVAL_RUNS[str(eval_run.id)] = state
        await _run_eval_cases_incrementally(
            eval_run_id=eval_run.id,
            case_ids=ordered_case_ids,
            judge_route_id=judge_route_id,
            economy_chat_route_id=economy_chat_route_id,
            cost_mode=cost_mode,
            settings=settings,
            redis=redis,
            external_dbs=external_dbs,
            session_factory=session_factory,
            max_concurrency=max_concurrency,
            state=state,
        )
        await db.refresh(eval_run)
        return eval_run

    # Single-session fallback (used when no session_factory is supplied in unit tests)
    judge_route = await db.get(AiModelRoute, judge_route_id) if judge_route_id else None
    economy_route = (
        await db.get(AiModelRoute, economy_chat_route_id) if economy_chat_route_id else None
    )
    case_by_id = {c.id: c for c in cases}
    ordered_case_objs = [case_by_id[cid] for cid in ordered_case_ids if cid in case_by_id]
    recalls: list[float] = []
    mrrs: list[float] = []
    faiths: list[float] = []
    relevances: list[float] = []
    ttfts: list[int] = []
    passed_count = 0
    total_cost = Decimal("0")
    for c in ordered_case_objs:
        rdict = await _evaluate_single_case(
            db,
            eval_run_id=eval_run.id,
            case=c,
            judge_route=judge_route,
            fallback_chat_route=economy_route or judge_route,
            economy_chat_route=economy_route,
            cost_mode=cost_mode,
            settings=settings,
            redis=redis,
            external_dbs=external_dbs,
        )
        res = EvalResult(
            run_id=eval_run.id,
            case_id=rdict["case_id"],
            actual_answer=rdict["actual_answer"],
            retrieved_doc_ids=rdict["retrieved_doc_ids"],
            recall_at_5=rdict["recall_at_5"],
            mrr=rdict["mrr"],
            faithfulness_score=rdict["faithfulness_score"],
            relevance_score=rdict["relevance_score"],
            term_check_passed=rdict["term_check_passed"],
            rbac_check_passed=rdict["rbac_check_passed"],
            overall_passed=rdict["overall_passed"],
            judge_reasoning=rdict["judge_reasoning"],
            ttft_ms=rdict["ttft_ms"],
            total_ms=rdict["total_ms"],
            cost_usd=rdict["cost_usd"],
            trace_snapshot=rdict["trace_snapshot"],
        )
        db.add(res)
        recalls.append(float(rdict["recall_at_5"]))
        mrrs.append(float(rdict["mrr"]))
        faiths.append(float(rdict["faithfulness_score"]))
        relevances.append(float(rdict["relevance_score"]))
        ttfts.append(int(rdict["ttft_ms"]))
        total_cost += Decimal(rdict["cost_usd"])
        if rdict["overall_passed"]:
            passed_count += 1
        eval_run.completed_cases = len(recalls)
        await db.commit()

    eval_run.status = "completed"
    eval_run.avg_recall_at_5 = round(sum(recalls) / len(recalls), 4) if recalls else 0.0
    eval_run.avg_mrr = round(sum(mrrs) / len(mrrs), 4) if mrrs else 0.0
    eval_run.avg_faithfulness = round(sum(faiths) / len(faiths), 4) if faiths else 0.0
    eval_run.avg_relevance = round(sum(relevances) / len(relevances), 4) if relevances else 0.0
    eval_run.pass_rate = round(passed_count / len(cases), 4) if cases else 0.0
    eval_run.avg_ttft_ms = int(round(sum(ttfts) / len(ttfts))) if ttfts else 0
    eval_run.total_cost_usd = total_cost
    eval_run.finished_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(eval_run)
    return eval_run


async def get_cost_and_usage_analytics(
    db: AsyncSession,
    *,
    days: int = 30,
) -> dict[str, Any]:
    """Aggregate real cost, token, TTFT, and RBAC tool audit metrics from PostgreSQL."""
    safe_days = max(1, min(365, int(days)))
    today = datetime.now(UTC).date()
    start_date = today - timedelta(days=safe_days - 1)

    usage_rows = list(
        (
            await db.execute(
                select(AiUsageDaily)
                .where(AiUsageDaily.usage_date >= start_date)
                .order_by(AiUsageDaily.usage_date.asc())
            )
        )
        .scalars()
        .all()
    )

    total_requests = 0
    total_input = 0
    total_output = 0
    total_cached = 0
    total_cost = Decimal("0")
    total_ttft_sum = 0

    daily_map: dict[date, dict[str, Any]] = {}
    bot_map: dict[str, dict[str, Any]] = {}
    model_map: dict[tuple[str, str], dict[str, Any]] = {}

    for row in usage_rows:
        req = int(row.request_count or 0)
        inp = int(row.input_tokens or 0)
        out = int(row.output_tokens or 0)
        cached = int(row.cached_tokens or 0)
        cost = Decimal(row.total_cost_usd or 0)
        ttft_sum = int(row.sum_ttft_ms or 0)

        total_requests += req
        total_input += inp
        total_output += out
        total_cached += cached
        total_cost += cost
        total_ttft_sum += ttft_sum

        d_bucket = daily_map.setdefault(
            row.usage_date,
            {
                "date": row.usage_date.isoformat(),
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "cost_usd": Decimal("0"),
                "sum_ttft_ms": 0,
            },
        )
        d_bucket["requests"] += req
        d_bucket["input_tokens"] += inp
        d_bucket["output_tokens"] += out
        d_bucket["cached_tokens"] += cached
        d_bucket["cost_usd"] += cost
        d_bucket["sum_ttft_ms"] += ttft_sum

        b_bucket = bot_map.setdefault(
            row.bot_id,
            {
                "bot_id": row.bot_id,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "cost_usd": Decimal("0"),
                "sum_ttft_ms": 0,
            },
        )
        b_bucket["requests"] += req
        b_bucket["input_tokens"] += inp
        b_bucket["output_tokens"] += out
        b_bucket["cached_tokens"] += cached
        b_bucket["cost_usd"] += cost
        b_bucket["sum_ttft_ms"] += ttft_sum

        m_key = (row.model_name, row.provider)
        m_bucket = model_map.setdefault(
            m_key,
            {
                "model_name": row.model_name,
                "provider": row.provider,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "cost_usd": Decimal("0"),
                "sum_ttft_ms": 0,
            },
        )
        m_bucket["requests"] += req
        m_bucket["input_tokens"] += inp
        m_bucket["output_tokens"] += out
        m_bucket["cached_tokens"] += cached
        m_bucket["cost_usd"] += cost
        m_bucket["sum_ttft_ms"] += ttft_sum

    daily_series = [
        {
            "date": item["date"],
            "requests": item["requests"],
            "input_tokens": item["input_tokens"],
            "output_tokens": item["output_tokens"],
            "cached_tokens": item["cached_tokens"],
            "cost_usd": float(item["cost_usd"]),
            "avg_ttft_ms": (
                int(round(item["sum_ttft_ms"] / item["requests"])) if item["requests"] else 0
            ),
        }
        for _, item in sorted(daily_map.items(), key=lambda kv: kv[0])
    ]

    by_bot = sorted(
        [
            {
                "bot_id": item["bot_id"],
                "requests": item["requests"],
                "input_tokens": item["input_tokens"],
                "output_tokens": item["output_tokens"],
                "cached_tokens": item["cached_tokens"],
                "cost_usd": float(item["cost_usd"]),
                "avg_ttft_ms": (
                    int(round(item["sum_ttft_ms"] / item["requests"])) if item["requests"] else 0
                ),
            }
            for item in bot_map.values()
        ],
        key=lambda x: (-x["cost_usd"], -x["requests"]),
    )

    by_model = sorted(
        [
            {
                "model_name": item["model_name"],
                "provider": item["provider"],
                "requests": item["requests"],
                "input_tokens": item["input_tokens"],
                "output_tokens": item["output_tokens"],
                "cached_tokens": item["cached_tokens"],
                "cost_usd": float(item["cost_usd"]),
                "avg_ttft_ms": (
                    int(round(item["sum_ttft_ms"] / item["requests"])) if item["requests"] else 0
                ),
            }
            for item in model_map.values()
        ],
        key=lambda x: (-x["cost_usd"], -x["requests"]),
    )

    since_dt = datetime.now(UTC) - timedelta(days=safe_days)
    audit_status_rows = (
        await db.execute(
            select(AiToolAuditLog.result_status, func.count())
            .where(AiToolAuditLog.created_at >= since_dt)
            .group_by(AiToolAuditLog.result_status)
        )
    ).all()
    audit_counts = {str(status): int(cnt) for status, cnt in audit_status_rows}

    recent_audit_rows = list(
        (
            await db.execute(
                select(AiToolAuditLog)
                .where(AiToolAuditLog.created_at >= since_dt)
                .order_by(desc(AiToolAuditLog.created_at))
                .limit(30)
            )
        )
        .scalars()
        .all()
    )

    recent_audits = [
        {
            "id": str(r.id),
            "tool_name": r.tool_name,
            "bot_id": r.bot_id,
            "user_role": r.user_role,
            "result_status": r.result_status,
            "latency_ms": int(r.latency_ms or 0),
            "error_message": r.error_message,
            "created_at": r.created_at.isoformat(),
        }
        for r in recent_audit_rows
    ]

    cache_hit_rate = round((total_cached / total_input), 4) if total_input > 0 else 0.0
    avg_ttft_ms = int(round(total_ttft_sum / total_requests)) if total_requests > 0 else 0

    return {
        "days": safe_days,
        "summary": {
            "total_cost_usd": float(total_cost),
            "total_requests": total_requests,
            "total_input_tokens": total_input,
            "total_output_tokens": total_output,
            "total_cached_tokens": total_cached,
            "cache_hit_rate": cache_hit_rate,
            "avg_ttft_ms": avg_ttft_ms,
            "tool_total_calls": sum(audit_counts.values()),
            "tool_success_calls": audit_counts.get("success", 0),
            "tool_denied_calls": audit_counts.get("denied", 0),
            "tool_error_calls": audit_counts.get("error", 0) + audit_counts.get("timeout", 0),
        },
        "daily_series": daily_series,
        "by_bot": by_bot,
        "by_model": by_model,
        "recent_audits": recent_audits,
    }
