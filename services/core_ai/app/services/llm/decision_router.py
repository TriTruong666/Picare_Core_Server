from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CanonicalRole
from app.core.config import Settings
from app.core.telemetry import get_logger
from app.models.bot import AiModelRoute
from app.services.llm.base import ChatMessageInput, HealthCheckResult

logger = get_logger("core_ai.llm.decision")

DECISIONS_API_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_DECISION_MODEL = "gemini-decision-1"


@dataclass(frozen=True)
class TurnDecisionResult:
    """Structured single-pass routing & tool decision from Gemini Decision 1 (0 output tokens)."""

    used_decision_api: bool = False
    model_name: str = DEFAULT_DECISION_MODEL
    latency_ms: int = 0
    input_tokens: int = 0
    turn_intent: str = "general_qa"
    turn_intent_confidence: float = 0.0
    target_bot: str = "keep_current"
    target_bot_confidence: float = 0.0
    needs_oms_db: float = 0.0
    needs_sfa_db: float = 0.0
    needs_wms_db: float = 0.0
    needs_office_finance_db: float = 0.0
    needs_office_org_db: float = 0.0
    needs_visual_charts: float = 0.0
    needs_web_search: float = 0.0
    needs_deep_thinking: float = 0.0
    needs_document_export: float = 0.0
    raw_probabilities: dict[str, Any] = field(default_factory=dict)

    @property
    def is_creative_writing(self) -> bool:
        return self.used_decision_api and (
            self.turn_intent == "creative_writing" and self.turn_intent_confidence >= 0.65
        )

    @property
    def is_greeting_or_intro(self) -> bool:
        return self.used_decision_api and (
            self.turn_intent == "greeting_or_intro" and self.turn_intent_confidence >= 0.72
        )

    def to_trace_meta(self) -> dict[str, Any]:
        return {
            "enabled": self.used_decision_api,
            "model": self.model_name,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "turn_intent": self.turn_intent,
            "turn_intent_confidence": round(self.turn_intent_confidence, 3),
            "target_bot": self.target_bot,
            "target_bot_confidence": round(self.target_bot_confidence, 3),
            "needs_oms_db": round(self.needs_oms_db, 3),
            "needs_sfa_db": round(self.needs_sfa_db, 3),
            "needs_wms_db": round(self.needs_wms_db, 3),
            "needs_office_finance_db": round(self.needs_office_finance_db, 3),
            "needs_office_org_db": round(self.needs_office_org_db, 3),
            "needs_visual_charts": round(self.needs_visual_charts, 3),
            "needs_web_search": round(self.needs_web_search, 3),
            "needs_deep_thinking": round(self.needs_deep_thinking, 3),
            "needs_document_export": round(self.needs_document_export, 3),
        }


def _build_turn_questions(
    *,
    current_bot_id: str,
    effective_role: CanonicalRole,
    allowed_bot_ids: set[str] | None = None,
) -> dict[str, Any]:
    if effective_role == "ceo":
        raw_bot_criteria = {
            "prototype-5": (
                "CEO Omnipotent All-in-One Executive Advisor. Choose prototype-5 for ALL "
                "substantive CEO requests: competitor analysis (Watsons/Hasaki/Guardian), market "
                "intelligence, multi-channel strategy, finance, sales, HR, executive speeches, "
                "documents, OR explicit Prototype 5 / prototyp 5 / P5 / Quân sư mentions."
            ),
            "prototype-1": (
                "Choose ONLY if the CEO explicitly asks for Prototype 1 / P1 by name."
            ),
            "prototype-2": (
                "Choose ONLY if the CEO explicitly asks for Prototype 2 / P2 by name."
            ),
            "prototype-3": (
                "Choose ONLY if the CEO explicitly asks for Prototype 3 / P3 by name."
            ),
            "prototype-4": (
                "Choose ONLY if the CEO explicitly asks for Prototype 4 / P4 by name."
            ),
            "keep_current": (
                f"Keep current bot ({current_bot_id}) ONLY if it is already prototype-5, OR it is "
                "a pure greeting, OR it is a narrow follow-up strictly inside current bot's domain."
            ),
        }
    else:
        raw_bot_criteria = {
            "keep_current": (
                f"DEFAULT CHOICE: Keep current bot ({current_bot_id}) for greetings, creative "
                "writing (speeches, MC scripts, letters, captions, slogans), proofreading/spelling "
                "correction, general formulas/industry Q&A, cross-domain overlap, OR whenever the "
                "question is already handled by the current bot or requires an unauthorized bot."
            ),
            "prototype-1": (
                "Generalist coordinator: choose ONLY if user explicitly mentions Prototype 1 / P1."
            ),
            "prototype-2": (
                "Finance Specialist: choose ONLY if user explicitly mentions Prototype 2 / P2 OR "
                "asks specifically to inspect Picare internal accounting, COGS, budgets, cashflow, "
                "or Office Finance expense approvals."
            ),
            "prototype-3": (
                "HR & People Partner: choose ONLY if user explicitly mentions Prototype 3 / P3 OR "
                "asks specifically about Picare HR policies (leave/nghỉ phép, attendance/chấm "
                "công, probation/thử việc, labor contracts, employee headcount/org chart, HR "
                "onboarding). NEVER choose prototype-3 for speeches, event scripts, proofreading/"
                "spelling edits, department budgets, or casual mentions of 'nhân viên'/'phòng ban'."
            ),
            "prototype-4": (
                "Sales, E-commerce & Product Specialist: choose ONLY if user explicitly mentions "
                "Prototype 4 / P4 OR asks specifically about Picare Shopee/TikTok/OMS/SFA B2B "
                "sales, warehouse stock/SKU, livestream scripts, or dermocosmetic product sales."
            ),
        }

    # Strictly filter target_bot options to bots this user's RBAC role is allowed to access
    if allowed_bot_ids is not None:
        bot_criteria = {
            k: v
            for k, v in raw_bot_criteria.items()
            if k == "keep_current" or k in allowed_bot_ids
        }
    else:
        bot_criteria = raw_bot_criteria

    return {
        "turn_intent": {
            "type": "choice",
            "instructions": "Classify the primary intent of the latest user message.",
            "criteria": {
                "greeting_or_intro": (
                    "Pure greeting (hi, chào) or asking who the assistant is / what it helps with."
                ),
                "creative_writing": (
                    "Drafting a speech (diễn văn), Year End Party / event script, thank-you "
                    "letter, greeting card, slogan, social caption, or motivational message "
                    "without requesting live database statistics."
                ),
                "document_drafting": (
                    "Explicitly asking to generate/export a formal Word (.docx), PDF, or Excel "
                    "(.xlsx) file such as a proposal (tờ trình), meeting minutes (biên bản), "
                    "decision, contract, or KPI spreadsheet."
                ),
                "internal_data_analytics": (
                    "Asking for actual internal company numbers, metrics, orders, revenue, stock, "
                    "budgets, expenses, or employee headcount/org statistics from Picare databases."
                ),
                "market_strategy": (
                    "Analyzing external competitors (Watsons, Hasaki, Guardian, etc.), market "
                    "trends, strategic growth plans, or executive trade-offs."
                ),
                "hr_policy_qa": (
                    "Asking about HR policies, leave rules, attendance, probation, or internal "
                    "guidelines."
                ),
                "general_qa": (
                    "General knowledge, legal Yes/No question, formula definition, product advice, "
                    "or casual follow-up conversation."
                ),
            },
        },
        "target_bot": {
            "type": "choice",
            "instructions": (
                f"Pick the single best Picare assistant for this turn. Current: {current_bot_id}. "
                f"User role: {effective_role}."
            ),
            "criteria": bot_criteria,
        },
        "needs_oms_db": {
            "type": "noul",
            "instructions": (
                "Does answering accurately require querying live Picare OMS E-commerce orders, "
                "Shopee/TikTok revenue, or product catalog/stock database?"
            ),
        },
        "needs_sfa_db": {
            "type": "noul",
            "instructions": (
                "Does answering accurately require querying live Picare SFA B2B orders, brand-level "
                "order listings or brand sales calculations (e.g. AM+PM, Sebamed, OPV, Easydew), "
                "shipping carrier/delivery status of SFA orders, revenue, booking lag, sales team, "
                "or B2B pharmacy/clinic customer database?"
            ),
        },
        "needs_wms_db": {
            "type": "noul",
            "instructions": (
                "Does answering accurately require querying live Picare WMS warehouse inventory, "
                "stock quantities, brand/SKU purchase order (PO) replenishment planning, batch "
                "expiry dates, warehouse transfers, OR B2B/SFA shipping orders, shipping carriers "
                "(Viettel Post, 247 Express, Self Delivery, Coach Delivery), tracking codes, or "
                "delivery sessions?"
            ),
        },
        "needs_office_finance_db": {
            "type": "noul",
            "instructions": (
                "Does answering accurately require querying live Picare Office finance, "
                "department budgets, or expense approval requests?"
            ),
        },
        "needs_office_org_db": {
            "type": "noul",
            "instructions": (
                "Does answering accurately require querying live Picare employee headcount, "
                "department org chart, or HR approval records? Answer NO if the user is just "
                "writing a speech, Year End Party script, or mentioning 'các thành viên' casually."
            ),
        },
        "needs_visual_charts": {
            "type": "noul",
            "instructions": (
                "Answer YES ONLY if the user explicitly requests a chart/dashboard/visual OR "
                "asks for an analytical report, multi-period trend, or multi-group comparison "
                "of live internal Picare metrics (revenue, stock, budget, headcount breakdown). "
                "Answer NO for simple fact lookups, single SKU/order/employee checks, Yes/No "
                "questions, how-to/advice/strategy, competitor news, HR policy Q&A, approval/"
                "delegation actions, drafting emails/documents/speeches, or casual follow-ups."
            ),
        },
        "needs_web_search": {
            "type": "noul",
            "instructions": (
                "Does this question require up-to-date Internet information (competitors like "
                "Watsons/Hasaki/Guardian, current news, market trends, or external regulations)?"
            ),
        },
        "needs_deep_thinking": {
            "type": "noul",
            "instructions": (
                "Does this require deep multi-angle strategic reasoning, competitor trade-off "
                "analysis, or complex executive decision-making?"
            ),
        },
        "needs_document_export": {
            "type": "noul",
            "instructions": (
                "Did the user ask to create, draft, or export a downloadable Word (.docx), "
                "PDF (.pdf), or Excel (.xlsx) document or report?"
            ),
        },
    }


def _extract_noul(answers: dict[str, Any], key: str) -> float:
    item = answers.get(key)
    if isinstance(item, dict):
        return float(item.get("noul", 0.0) or 0.0)
    return 0.0


def _extract_choice(answers: dict[str, Any], key: str, default: str) -> tuple[str, float]:
    item = answers.get(key)
    if isinstance(item, dict):
        choice = str(item.get("choice") or default)
        conf = float(item.get("confidence", 0.0) or 0.0)
        return choice, conf
    return default, 0.0


_DECISION_HTTP_POOL: dict[int, httpx.AsyncClient] = {}


def _get_decision_http_client() -> httpx.AsyncClient:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    client = _DECISION_HTTP_POOL.get(loop_id)
    if client is None or client.is_closed:
        if len(_DECISION_HTTP_POOL) > 8:
            _DECISION_HTTP_POOL.clear()
        client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=30,
                keepalive_expiry=45.0,
            )
        )
        _DECISION_HTTP_POOL[loop_id] = client
    return client


class GeminiDecisionService:
    """Fast (~180ms, 0-output-token) single-pass orchestrator router via Gemini Decision 1."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def _resolve_active_decision_route(
        self, db: AsyncSession | None
    ) -> AiModelRoute | None:
        if db is None:
            return None
        stmt = (
            select(AiModelRoute)
            .where(
                AiModelRoute.capability == "decision",
                AiModelRoute.is_active.is_(True),
            )
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def decide_turn(
        self,
        *,
        message: str,
        current_bot_id: str,
        effective_role: CanonicalRole,
        prior_history: list[ChatMessageInput] | None = None,
        db: AsyncSession | None = None,
        preloaded_route: AiModelRoute | None = None,
        route_checked: bool = False,
        allowed_bot_ids: set[str] | None = None,
    ) -> TurnDecisionResult:
        """Evaluate routing, DB tool needs, and visual guardrails in one ~180ms pass."""
        if route_checked:
            route = preloaded_route
            if route is None:
                return TurnDecisionResult(used_decision_api=False)
        else:
            route = preloaded_route or await self._resolve_active_decision_route(db)
            if db is not None and route is None:
                # Admin explicitly turned off decision route (or none seeded)
                return TurnDecisionResult(used_decision_api=False)

        secret_key = route.secret_env_key if route is not None else "GEMINI_API_KEY"
        api_key = self._settings.resolve_secret(secret_key or "GEMINI_API_KEY")
        if not api_key:
            return TurnDecisionResult(used_decision_api=False)

        model_name = route.model_name if route is not None else DEFAULT_DECISION_MODEL
        timeout_s = float((route.default_params or {}).get("timeout_s", 4.0)) if route else 4.0

        recent_lines = []
        for m in (prior_history or [])[-4:]:
            who = "USER" if m.role == "user" else "ASSISTANT"
            recent_lines.append(f"[{who}]: {m.content[:260]}")
        context_block = (
            "RECENT CONVERSATION:\n" + "\n".join(recent_lines) + "\n\n"
            if recent_lines
            else ""
        )
        input_text = (
            f"USER ROLE: {effective_role}\n"
            f"CURRENT ASSISTANT: {current_bot_id}\n\n"
            f"{context_block}"
            f"LATEST USER MESSAGE:\n{message.strip()[:1800]}"
        )

        payload = {
            "model": model_name,
            "input": input_text,
            "questions": _build_turn_questions(
                current_bot_id=current_bot_id,
                effective_role=effective_role,
                allowed_bot_ids=allowed_bot_ids,
            ),
        }

        t0 = time.perf_counter()
        try:
            client = _get_decision_http_client()
            resp = await client.post(
                DECISIONS_API_URL,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout_s,
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                logger.warning(
                    "gemini_decision_http_error",
                    status=resp.status_code,
                    detail=resp.text[:200],
                    latency_ms=latency_ms,
                )
                return TurnDecisionResult(used_decision_api=False, latency_ms=latency_ms)

            data = resp.json()
            answers = data.get("answers") or {}
            usage = data.get("usage") or {}
            intent_choice, intent_conf = _extract_choice(answers, "turn_intent", "general_qa")
            bot_choice, bot_conf = _extract_choice(answers, "target_bot", "keep_current")

            return TurnDecisionResult(
                used_decision_api=True,
                model_name=model_name,
                latency_ms=latency_ms,
                input_tokens=int(usage.get("total_input_tokens", 0) or 0),
                turn_intent=intent_choice,
                turn_intent_confidence=intent_conf,
                target_bot=bot_choice,
                target_bot_confidence=bot_conf,
                needs_oms_db=_extract_noul(answers, "needs_oms_db"),
                needs_sfa_db=_extract_noul(answers, "needs_sfa_db"),
                needs_wms_db=_extract_noul(answers, "needs_wms_db"),
                needs_office_finance_db=_extract_noul(answers, "needs_office_finance_db"),
                needs_office_org_db=_extract_noul(answers, "needs_office_org_db"),
                needs_visual_charts=_extract_noul(answers, "needs_visual_charts"),
                needs_web_search=_extract_noul(answers, "needs_web_search"),
                needs_deep_thinking=_extract_noul(answers, "needs_deep_thinking"),
                needs_document_export=_extract_noul(answers, "needs_document_export"),
                raw_probabilities={
                    "turn_intent": (answers.get("turn_intent") or {}).get("probabilities", {}),
                    "target_bot": (answers.get("target_bot") or {}).get("probabilities", {}),
                },
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.perf_counter() - t0) * 1000)
            logger.warning(
                "gemini_decision_call_failed",
                error=str(exc)[:180],
                latency_ms=latency_ms,
            )
            return TurnDecisionResult(used_decision_api=False, latency_ms=latency_ms)

    async def health_check(self, model_name: str = DEFAULT_DECISION_MODEL) -> HealthCheckResult:
        api_key = self._settings.resolve_secret("GEMINI_API_KEY")
        if not api_key:
            return HealthCheckResult(
                ok=False,
                latency_ms=0,
                model_name=model_name,
                provider="google_genai",
                detail="Thiếu biến môi trường GEMINI_API_KEY cho Gemini Decision 1.",
            )
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    DECISIONS_API_URL,
                    headers={
                        "x-goog-api-key": api_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model_name,
                        "input": "Xin chào Picare, kiểm tra kết nối Decision Router.",
                        "questions": {
                            "is_greeting": {
                                "type": "noul",
                                "instructions": "Is this a greeting or health check?",
                            }
                        },
                    },
                )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code == 200:
                body = resp.json()
                ans = (body.get("answers") or {}).get("is_greeting") or {}
                prob = float(ans.get("noul", 0.0) or 0.0)
                return HealthCheckResult(
                    ok=True,
                    latency_ms=latency_ms,
                    model_name=model_name,
                    provider="google_genai",
                    detail=f"OK · Decisions API (0 output tokens · p={prob:.2f})",
                )
            return HealthCheckResult(
                ok=False,
                latency_ms=latency_ms,
                model_name=model_name,
                provider="google_genai",
                detail=f"HTTP {resp.status_code}: {resp.text[:180]}",
            )
        except Exception as exc:  # noqa: BLE001
            return HealthCheckResult(
                ok=False,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                model_name=model_name,
                provider="google_genai",
                detail=str(exc)[:200],
            )
