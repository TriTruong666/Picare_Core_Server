from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.auth import normalize_role
from app.core.config import Settings
from app.models.bot import AiModelRoute
from app.services.evals import _check_terms, _compute_recall_and_mrr
from app.services.export_builder import (
    build_csv_bytes,
    build_markdown_report_bytes,
    build_xlsx_bytes,
    extract_markdown_tables,
)
from app.services.handoff import (
    detect_explicit_bot_mention,
    pick_auto_route_bot_id,
    pick_handoff_target_bot_id,
)
from app.services.knowledge_ingestion import (
    ParsedPage,
    build_parent_child_chunks,
    extract_search_keywords,
    infer_smart_document_metadata,
    normalize_nfc,
    parse_uploaded_file,
)
from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderAllModelsExhaustedError,
    ProviderRetryableError,
)
from app.services.llm.gemini_provider import _build_thinking_config
from app.services.llm.openai_provider import (
    OpenAiCompatProvider,
    _is_openai_reasoning_model,
    _map_reasoning_effort,
)
from app.services.llm.router import ModelRouter, RouteExecutionResult, calculate_cost_usd
from app.services.llm.stream_parser import StreamMoodParser, sanitize_stream_html
from app.services.memory.brain import (
    _parse_json_object,
    estimate_persona_tokens,
    resolve_memory_namespace,
)
from app.services.orchestrator import (
    classify_response_mode,
    is_deep_strategic_query,
    is_greeting_or_intro_query,
    resolve_addressing_rule,
)
from app.services.tools.analytics_cards import (
    build_enterprise_visual_bundle,
    build_markdown_fallback_export_card,
)
from app.services.tools.enterprise_tools import EnterpriseToolExecution, select_enterprise_tools
from app.services.tools.entity_cards import detect_entity_lookup_intent


def test_deep_strategic_query_detection_and_followup():
    assert is_deep_strategic_query(
        "Tìm cho t dòng sản phẩm của mình với Hasaki và cho t pros và cons để cạnh tranh"
    )
    assert is_deep_strategic_query("Chiến lược cạnh tranh")
    assert not is_deep_strategic_query("COGS là viết tắt của từ gì?")

    # Short follow-up in a strategic thread inherits deep thinking
    history = [
        ChatMessageInput(
            role="user",
            content="So sánh sản phẩm Picare với Hasaki và pros cons cạnh tranh",
        ),
        ChatMessageInput(role="assistant", content="Bảng so sánh..."),
    ]
    assert is_deep_strategic_query("Nên chọn cách nào cụ thể hơn?", history)


def test_calculate_cost_usd_with_cached_tokens():
    route = AiModelRoute(
        name="gemini-3.8-flash",
        provider="google_genai",
        capability="chat",
        model_name="gemini-3.8-flash",
        price_input_per_1m=Decimal("0.3000"),
        price_output_per_1m=Decimal("2.5000"),
        price_cached_per_1m=Decimal("0.0750"),
    )
    usage = LlmUsage(input_tokens=2000, output_tokens=500, cached_tokens=1000)
    # non-cached input: 1000 * 0.30 / 1e6 = 0.000300
    # cached input:     1000 * 0.075 / 1e6 = 0.000075
    # output:            500 * 2.50 / 1e6 = 0.001250
    # total = 0.001625
    assert calculate_cost_usd(route, usage) == Decimal("0.001625")

    # Thought tokens must be billed at price_output_per_1m (matching Google billing)
    usage_with_thoughts = LlmUsage(
        input_tokens=2000,
        output_tokens=500,
        thought_tokens=1000,
        cached_tokens=1000,
    )
    # additional 1000 * 2.50 / 1e6 = 0.002500 -> total = 0.004125
    assert calculate_cost_usd(route, usage_with_thoughts) == Decimal("0.004125")


def test_settings_resolves_google_gemini_api_key_alias(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_GEMINI_API_KEY", raising=False)
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr(""),
        GOOGLE_GEMINI_API_KEY=SecretStr("alias-secret-key"),
    )
    assert settings.resolve_secret("GEMINI_API_KEY") == "alias-secret-key"


def test_select_enterprise_tools_sfa_focused_scope():
    plans = select_enterprise_tools("Đánh giá doanh thu tháng 10 với tháng 11 của SFA")
    names = [p.spec.name for p in plans]
    assert "sfa_b2b_sales" in names
    assert "office_revenue_and_budgets" in names
    assert "oms_orders_and_finance" not in names


def test_response_mode_classification_and_intro_guard():
    # Greetings vs self-intros
    assert is_greeting_or_intro_query("Chào bạn")
    assert classify_response_mode("Chào bạn") == "greeting"
    assert classify_response_mode("Giới thiệu về bản thân bạn đi") == "self_intro"
    assert classify_response_mode("con giúp gì được cho Sếp") == "self_intro"
    assert select_enterprise_tools("Giới thiệu về bản thân bạn ở Picare đi") == []
    assert select_enterprise_tools("con giúp gì được cho Sếp ở Picare") == []

    # Culturally consistent Vietnamese pronoun pairing (never 'Sếp' + 'mình')
    ceo_con_rule = resolve_addressing_rule(
        effective_role="ceo", message="con giúp gì được cho Sếp"
    )
    assert "'con'" in ceo_con_rule and "'Sếp'" in ceo_con_rule
    ceo_default_rule = resolve_addressing_rule(
        effective_role="ceo", message="Giới thiệu bản thân đi"
    )
    assert "'em'" in ceo_default_rule and "'Sếp'" in ceo_default_rule
    colleague_rule = resolve_addressing_rule(
        effective_role="sales", message="Bạn giúp được gì?"
    )
    assert "'mình'" in colleague_rule and "'bạn'" in colleague_rule

    # Practical Yes/No legal question -> quick_answer (NOT deep_strategy!)
    bct_q = (
        "T có đăng ký bộ công thương picare giờ brand paxmoly capitano với ampm của picare "
        "t tạo 3 website này có cần đăng ký bộ công thương ko"
    )
    assert classify_response_mode(bct_q) == "quick_answer"
    assert not is_deep_strategic_query(bct_q)

    # Revenue evaluation -> analytical_report (NOT forced deep_strategy roadmap)
    assert (
        classify_response_mode("Đánh giá doanh thu tháng 10 với tháng 11 của SFA")
        == "analytical_report"
    )

    # Explicit competitive strategy -> deep_strategy
    assert (
        classify_response_mode(
            "So sánh dòng sản phẩm bên mình với Hasaki và đề xuất chiến lược cạnh tranh"
        )
        == "deep_strategy"
    )

    # Explicit brevity request overrides strategy into quick_answer
    assert (
        classify_response_mode("Chiến lược cạnh tranh với Hasaki nhưng trả lời ngắn gọn thôi")
        == "quick_answer"
    )


class _FakeScalars:
    def __init__(self, rows: list[AiModelRoute]) -> None:
        self._rows = rows

    def all(self) -> list[AiModelRoute]:
        return list(self._rows)


class _FakeExecResult:
    def __init__(self, rows: list[AiModelRoute]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)


class _FakeAsyncSession:
    def __init__(self, routes: list[AiModelRoute]) -> None:
        self._routes = routes

    async def execute(self, _stmt: Any) -> _FakeExecResult:
        return _FakeExecResult(self._routes)


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self.store.get(k) for k in keys]

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        return True


class _ScriptedProvider(BaseLlmProvider):
    def __init__(self, outcome: Exception | str) -> None:
        self._outcome = outcome

    async def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        yield LlmStreamChunk(delta=self._outcome, usage=LlmUsage(input_tokens=10, output_tokens=5))

    async def health_check(self, model_name: str) -> HealthCheckResult:
        return HealthCheckResult(ok=True, latency_ms=1, model_name=model_name, provider="mock")


def _make_route(
    name: str,
    *,
    priority: int,
    fallback_route_id: uuid.UUID | None = None,
    residency_policy: str = "cloud_allowed",
    provider: str = "google_genai",
    base_url: str | None = None,
    extra_params: dict[str, Any] | None = None,
) -> AiModelRoute:
    params: dict[str, Any] = {"priority": priority, "timeout_s": 30}
    if extra_params:
        params.update(extra_params)
    return AiModelRoute(
        id=uuid.uuid4(),
        name=name,
        provider=provider,
        capability="chat",
        model_name=name,
        base_url=base_url,
        secret_env_key="GEMINI_API_KEY",
        residency_policy=residency_policy,
        max_context_tokens=128000,
        max_output_tokens=4096,
        default_params=params,
        fallback_route_id=fallback_route_id,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_multi_hop_quota_failover_and_redis_cooldown(monkeypatch: pytest.MonkeyPatch):
    r4 = _make_route(
        "gemma-4-31b-it",
        priority=90,
        extra_params={"supports_thinking": False, "supports_web_search": False},
    )
    r3 = _make_route("gemini-3.5-flash-lite", priority=50, fallback_route_id=r4.id)
    r2 = _make_route("gemini-flash-latest", priority=25, fallback_route_id=r3.id)
    r1 = _make_route("gemini-3.5-flash", priority=20, fallback_route_id=r2.id)
    routes = [r1, r2, r3, r4]

    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-key"),
    )
    fake_redis = _FakeRedis()
    router = ModelRouter(settings, redis=fake_redis)  # type: ignore[arg-type]

    outcomes: dict[str, Exception | str] = {
        "gemini-3.5-flash": ProviderRetryableError(
            "429 quota exceeded", status_code=429, is_quota_exhausted=True
        ),
        "gemini-flash-latest": ProviderRetryableError(
            "429 RESOURCE_EXHAUSTED", status_code=429, is_quota_exhausted=True
        ),
        "gemini-3.5-flash-lite": ProviderRetryableError(
            "503 overloaded", status_code=503, is_quota_exhausted=False
        ),
        "gemma-4-31b-it": "Trả lời thành công từ Gemma dự phòng!",
    }
    calls: list[str] = []

    def _fake_build_provider(route: AiModelRoute) -> BaseLlmProvider:
        calls.append(route.name)
        return _ScriptedProvider(outcomes[route.name])

    monkeypatch.setattr(router, "build_provider", _fake_build_provider)

    # First call cascades through r1 -> r2 -> r3 -> r4 and succeeds on r4
    exec_state = RouteExecutionResult(route=r1)
    chunks: list[LlmStreamChunk] = []
    async for ch in router.stream_chat_with_fallback(
        _FakeAsyncSession(routes),  # type: ignore[arg-type]
        primary_route=r1,
        messages=[ChatMessageInput(role="user", content="Xin chào")],
        system_instruction="test",
        temperature=0.3,
        enable_web_search=True,
        thinking_level_override="HIGH",
        execution_state=exec_state,
    ):
        chunks.append(ch)

    assert calls == [
        "gemini-3.5-flash",
        "gemini-flash-latest",
        "gemini-3.5-flash-lite",
        "gemma-4-31b-it",
    ]
    assert exec_state.route.name == "gemma-4-31b-it"
    assert exec_state.used_fallback is True
    assert [a.status for a in exec_state.attempted_routes] == [
        "quota_exhausted",
        "quota_exhausted",
        "retryable_error",
        "success",
    ]
    assert any(c.fallback_notice for c in chunks)
    assert "".join(c.delta for c in chunks) == "Trả lời thành công từ Gemma dự phòng!"

    # Quota-exhausted routes r1 & r2 are now in Redis cooldown; r3 (503) is NOT
    assert "ai:llm:cooldown:gemini-3.5-flash" in fake_redis.store
    assert "ai:llm:cooldown:gemini-flash-latest" in fake_redis.store
    assert "ai:llm:cooldown:gemini-3.5-flash-lite" not in fake_redis.store

    # Second call immediately skips cooling routes r1 & r2 and starts on fresh r3!
    calls.clear()
    outcomes["gemini-3.5-flash-lite"] = "Thành công ngay trên flash-lite!"
    exec_state_2 = RouteExecutionResult(route=r1)
    chunks_2 = [
        ch
        async for ch in router.stream_chat_with_fallback(
            _FakeAsyncSession(routes),  # type: ignore[arg-type]
            primary_route=r1,
            messages=[ChatMessageInput(role="user", content="Xin chào lần 2")],
            system_instruction="test",
            temperature=0.3,
            enable_web_search=True,
            execution_state=exec_state_2,
        )
    ]
    assert calls == ["gemini-3.5-flash-lite"]
    assert exec_state_2.route.name == "gemini-3.5-flash-lite"
    assert exec_state_2.used_fallback is True
    assert "".join(c.delta for c in chunks_2) == "Thành công ngay trên flash-lite!"


@pytest.mark.asyncio
async def test_all_models_exhausted_raises_clear_error(monkeypatch: pytest.MonkeyPatch):
    r2 = _make_route("gemini-flash-latest", priority=25)
    r1 = _make_route("gemini-3.5-flash", priority=20, fallback_route_id=r2.id)
    # Extra unlinked active route should ALSO be attempted automatically before giving up!
    r3 = _make_route("gemini-3.6-flash", priority=30)

    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-key"),
    )
    router = ModelRouter(settings)
    calls: list[str] = []

    def _always_429(route: AiModelRoute) -> BaseLlmProvider:
        calls.append(route.name)
        return _ScriptedProvider(
            ProviderRetryableError(f"429 on {route.name}", status_code=429, is_quota_exhausted=True)
        )

    monkeypatch.setattr(router, "build_provider", _always_429)

    with pytest.raises(ProviderAllModelsExhaustedError) as exc_info:
        async for _ in router.stream_chat_with_fallback(
            _FakeAsyncSession([r1, r2, r3]),  # type: ignore[arg-type]
            primary_route=r1,
            messages=[ChatMessageInput(role="user", content="Test")],
            system_instruction="test",
            temperature=0.3,
            enable_web_search=False,
        ):
            pass

    assert calls == ["gemini-3.5-flash", "gemini-flash-latest", "gemini-3.6-flash"]
    assert exc_info.value.attempted_models == [
        "gemini-3.5-flash",
        "gemini-flash-latest",
        "gemini-3.6-flash",
    ]


@pytest.mark.asyncio
async def test_cycle_protection_and_local_only_residency_and_gemma_config():
    local_r = _make_route(
        "local-vllm",
        priority=10,
        residency_policy="local_only",
        provider="vllm",
        base_url="http://localhost:8000/v1",
    )
    cloud_r = _make_route("gemini-3.5-flash", priority=20)
    # Intentionally wire a cycle pointing from local_r to cloud_r and back
    local_r.fallback_route_id = cloud_r.id
    cloud_r.fallback_route_id = local_r.id

    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-key"),
    )
    router = ModelRouter(settings)

    # Local-only documents MUST NEVER fall back to cloud Gemini routes
    candidates = await router.build_fallback_candidates(
        _FakeAsyncSession([local_r, cloud_r]),  # type: ignore[arg-type]
        primary_route=local_r,
        require_local_only=True,
    )
    assert [r.name for r, _ in candidates] == ["local-vllm"]

    # Gemma generation config strips thinking_level & web_search even under HIGH overrides
    gemma = _make_route(
        "gemma-4-31b-it",
        priority=90,
        extra_params={"supports_thinking": False, "supports_web_search": False},
    )
    cfg = router.build_generation_config(
        gemma,
        temperature=0.4,
        enable_web_search=True,
        thinking_level_override="HIGH",
    )
    assert cfg.thinking_level is None
    assert cfg.thinking_budget is None
    assert cfg.enable_web_search is False

    # Pro models downgrade MINIMAL -> LOW (Google API rejects MINIMAL on Pro)
    pro_tcfg = _build_thinking_config(
        LlmGenerationConfig(model_name="gemini-pro-latest", thinking_level="MINIMAL")
    )
    assert pro_tcfg is not None
    assert str(pro_tcfg.thinking_level).endswith("LOW")

    gemma_tcfg = _build_thinking_config(
        LlmGenerationConfig(model_name="gemma-4-31b-it", thinking_level="HIGH")
    )
    assert gemma_tcfg is None


def test_bot_handoff_routing_and_rbac():
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="finance",
            message="Phân tích giá vốn COGS và đề xuất chi vượt ngân sách tháng 12",
            response_mode="analytical_report",
            entity_systems={"OFFICE"},
        )
        == "prototype-2"
    )
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="sales",
            message="Chính sách nghỉ phép và chấm công nhân sự",
            response_mode="quick_answer",
        )
        == "prototype-3"
    )
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="sales",
            message="Kịch bản livestream Shopee và cạnh tranh Hasaki",
            response_mode="deep_strategy",
        )
        == "prototype-4"
    )
    # CEO executive strategy from P1 suggests P5; non-CEO NEVER gets P5
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="ceo",
            message="Chiến lược mở rộng thị phần toàn công ty và phân bổ nguồn lực",
            response_mode="deep_strategy",
        )
        == "prototype-5"
    )
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="sales",
            message="Chiến lược mở rộng thị phần toàn công ty và phân bổ nguồn lực",
            response_mode="deep_strategy",
        )
        != "prototype-5"
    )
    # Never suggest handing off to self or on greeting/intro turns
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-2",
            effective_role="finance",
            message="Phân tích giá vốn COGS và dòng tiền",
            response_mode="analytical_report",
        )
        is None
    )
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-1",
            effective_role="ceo",
            message="Giới thiệu bản thân đi",
            response_mode="self_intro",
        )
        is None
    )


def test_entity_lookup_intent_detection():
    sfa_i = detect_entity_lookup_intent("Kiểm tra giúp mình đơn SF-PIC-061226-000001")
    assert sfa_i.sfa_codes == ("SF-PIC-061226-000001",)

    off_i = detect_entity_lookup_intent("Phiếu APR-PIC-071226-000003 đã thanh toán chưa?")
    assert off_i.office_codes == ("APR-PIC-071226-000003",)

    oms_i = detect_entity_lookup_intent(
        "Soi đơn 261207820KV9VP và 587623193034327353 trên sàn"
    )
    assert oms_i.oms_codes == ("261207820KV9VP", "587623193034327353")

    assert (
        detect_entity_lookup_intent(
            "Xem các đề xuất chi phí vượt ngân sách ở Office"
        ).list_office_filter
        == "over_budget"
    )
    assert (
        detect_entity_lookup_intent(
            "Cho mình xem mấy đơn SFA đang chờ duyệt tài chính"
        ).list_sfa_filter
        == "waiting_finance"
    )
    assert (
        detect_entity_lookup_intent(
            "Xem các đơn hàng Shopee mới nhất trên OMS"
        ).list_oms_filter
        == "shopee"
    )
    # Aggregate revenue questions must NOT spam entity cards
    assert not detect_entity_lookup_intent(
        "Đánh giá doanh thu tháng 10 với tháng 11 của SFA"
    ).has_any


def test_analytics_visual_bundle_sfa_month_comparison_and_anti_spam():
    sfa_tool = EnterpriseToolExecution(
        tool_name="sfa_b2b_sales",
        source_db="sfa",
        label="SFA · Kinh doanh B2B",
        status="success",
        latency_ms=42,
        data={
            "monthly_kpis": [
                {
                    "month": "2026-12",
                    "recognized_orders": 149,
                    "recognized_revenue_vnd": 600_676_700,
                    "returned_amount_vnd": 15_900_400,
                    "net_recognized_revenue_vnd": 584_776_300,
                    "active_created_orders": 177,
                    "gross_order_value_vnd": 3_549_467_854,
                    "collected_cash_vnd": 5_428_165_008,
                },
                {
                    "month": "2026-11",
                    "recognized_orders": 821,
                    "recognized_revenue_vnd": 32_332_543_780,
                    "returned_amount_vnd": 6_805_820,
                    "net_recognized_revenue_vnd": 32_325_737_960,
                    "active_created_orders": 921,
                    "gross_order_value_vnd": 19_328_143_148,
                    "collected_cash_vnd": 16_530_261_880,
                },
                {
                    "month": "2026-10",
                    "recognized_orders": 264,
                    "recognized_revenue_vnd": 3_791_533_548,
                    "returned_amount_vnd": 6_977_100,
                    "net_recognized_revenue_vnd": 3_784_556_448,
                    "active_created_orders": 401,
                    "gross_order_value_vnd": 14_721_905_465,
                    "collected_cash_vnd": 5_453_191_552,
                },
            ],
            "booking_lag_breakdown": [
                {
                    "booking_month": "2026-11",
                    "order_created_month": "2026-10",
                    "recognized_orders": 120,
                    "recognized_revenue_vnd": 10_640_000_000,
                }
            ],
            "top_b2b_products": [
                {
                    "sku_code": "SEB-001",
                    "product_name": "Sữa rửa mặt Sebamed pH 5.5",
                    "total_qty": 450,
                    "order_net_value_vnd": 150_000_000,
                }
            ],
        },
    )

    bundle = build_enterprise_visual_bundle(
        message="Đánh giá doanh thu tháng 10 với tháng 11 của SFA",
        tool_results=[sfa_tool],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert bundle.kpi_grid is not None
    assert "T11/2026 vs T10" in bundle.kpi_grid["title"]
    assert len(bundle.kpi_grid["metrics"]) == 4
    assert bundle.kpi_grid["metrics"][0]["value_raw"] == 32_325_737_960
    assert "+754,1%" in bundle.kpi_grid["metrics"][0]["delta_text"]
    assert "+31,3%" in bundle.kpi_grid["metrics"][1]["delta_text"]

    assert len(bundle.charts) == 1
    assert bundle.charts[0]["chart_type"] == "bar"
    assert bundle.charts[0]["labels"] == ["T10/2026", "T11/2026", "T12/2026"]

    assert len(bundle.exports) == 1
    assert bundle.exports[0]["sheet_count"] == 3
    assert "xlsx" in bundle.exports[0]["formats"]

    # Single-order entity query without aggregate keywords should NOT emit KPI/chart clutter
    clean_bundle = build_enterprise_visual_bundle(
        message="Soi đơn SF-PIC-061226-000001 đang kẹt ở đâu",
        tool_results=[sfa_tool],
        response_mode="quick_answer",
        has_entity_cards=True,
    )
    assert clean_bundle.kpi_grid is None
    assert clean_bundle.charts == []
    assert clean_bundle.exports == []


def test_export_builder_xlsx_csv_and_markdown():
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    sheets = [
        {
            "name": "KPI_Tháng/2026?",
            "columns": ["Tháng", "Doanh thu (VNĐ)", "Ghi chú"],
            "rows": [
                ["2026-11", 32325737960, "Đỉnh mùa bán hàng & ghi nhận"],
                ["2026-10", 3784556448, "Độ trễ ghi nhận sang T11"],
            ],
        },
        {
            "name": "Top_SKU",
            "columns": ["SKU", "Tên", "Tỷ lệ"],
            "rows": [["SEB-01", "Sebamed & Care", 12.5]],
        },
    ]

    xlsx_data = build_xlsx_bytes(sheets)
    with zipfile.ZipFile(io.BytesIO(xlsx_data), "r") as zf:
        names = set(zf.namelist())
        assert "[Content_Types].xml" in names
        assert "xl/workbook.xml" in names
        assert "xl/worksheets/sheet1.xml" in names
        assert "xl/worksheets/sheet2.xml" in names
        # Ensure all XML parts parse cleanly
        for name in names:
            ET.fromstring(zf.read(name))
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(xlsx_data), data_only=False)
        ws1 = wb.worksheets[0]
        assert ws1["C2"].value == "Đỉnh mùa bán hàng & ghi nhận"
        assert ws1["B2"].value == 32325737960
        assert isinstance(ws1["B4"].value, str) and ws1["B4"].value.startswith("=SUM(")

    csv_data = build_csv_bytes(sheets)
    assert csv_data.startswith(b"\xef\xbb\xbf")
    csv_text = csv_data.decode("utf-8-sig")
    assert "32325737960" in csv_text
    assert "Đỉnh mùa bán hàng & ghi nhận" in csv_text

    md_text = (
        "### So sánh đối thủ\n\n"
        "| Tiêu chí | Picare | Hasaki |\n"
        "| --- | --- | --- |\n"
        "| Định vị | Dược mỹ phẩm chuẩn y khoa | Chuỗi bán lẻ giá cạnh tranh |\n"
        "| Kênh B2B | Mạnh phòng khám/nhà thuốc | Chủ yếu B2C |\n"
    )
    extracted = extract_markdown_tables(md_text)
    assert len(extracted) == 1
    assert extracted[0]["columns"] == ["Tiêu chí", "Picare", "Hasaki"]
    assert len(extracted[0]["rows"]) == 2

    fallback_card = build_markdown_fallback_export_card(
        message="Xuất file Excel báo cáo cạnh tranh với Hasaki",
        assistant_content=md_text,
        bot_display_name="Prototype-5",
    )
    assert fallback_card is not None
    assert fallback_card["formats"] == ["xlsx", "docx", "pdf", "csv", "md"]
    assert fallback_card["sheet_count"] == 1

    md_bytes = build_markdown_report_bytes(card=fallback_card, assistant_content=md_text)
    assert b"Prototype-5" in md_bytes
    assert b"Hasaki" in md_bytes


def test_topic_switch_isolation_and_auto_bot_routing():
    # Switching from Sales conversation to HR headcount must NEVER drag in stale SFA/OMS tools
    sales_history = [
        ChatMessageInput(
            role="user",
            content="Đánh giá doanh thu tháng 10 với tháng 11 của SFA và OMS",
        )
    ]
    hr_plans = select_enterprise_tools(
        "Cho anh hỏi Prototype 3 về số lượng nhân viên trong cty mình đang là bao nhiêu",
        sales_history,
    )
    tool_names = [p.spec.name for p in hr_plans]
    assert tool_names == ["office_org_and_approvals"]

    # Explicit bot mention switches from any bot (e.g. P4 -> P3)
    assert (
        detect_explicit_bot_mention(
            "Cho anh hỏi Prototype 3 về số lượng nhân viên trong cty mình đang là bao nhiêu"
        )
        == "prototype-3"
    )
    target, reason = pick_auto_route_bot_id(
        current_bot_id="prototype-4",
        effective_role="ceo",
        message="Cho anh hỏi Prototype 3 về số lượng nhân viên trong cty mình đang là bao nhiêu",
        response_mode="analytical_report",
    )
    assert target == "prototype-3"
    assert reason == "explicit_mention"

    # Pure single-domain out-of-jurisdiction query from P4 auto-routes to P3
    target_hr, reason_hr = pick_auto_route_bot_id(
        current_bot_id="prototype-4",
        effective_role="admin",
        message="Số lượng nhân viên và phòng ban trong công ty mình hiện tại là bao nhiêu?",
        response_mode="analytical_report",
    )
    assert target_hr == "prototype-3"
    assert reason_hr == "auto_specialist_dispatch"

    # Cross-domain overlap (Sales + Finance) does NOT auto-switch; stays & offers Switch Card
    target_mix, _ = pick_auto_route_bot_id(
        current_bot_id="prototype-4",
        effective_role="finance",
        message="So sánh doanh số SFA với ngân sách chi phí Office tháng 11",
        response_mode="analytical_report",
    )
    assert target_mix is None
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-4",
            effective_role="finance",
            message="So sánh doanh số SFA với ngân sách chi phí Office tháng 11",
            response_mode="analytical_report",
        )
        == "prototype-2"
    )


@pytest.mark.asyncio
async def test_kb_xlsx_parse_and_parent_child_chunking():
    xlsx_bytes = build_xlsx_bytes(
        [
            {
                "name": "ChinhSach",
                "columns": ["Mã", "Quy định", "Giá trị"],
                "rows": [
                    ["HR-01", "Nghỉ phép năm nhân viên chính thức", "12 ngày/năm"],
                    ["HR-02", "Thời gian thử việc chuẩn", "60 ngày"],
                ],
            }
        ]
    )
    parsed = await parse_uploaded_file(
        raw_bytes=xlsx_bytes,
        file_name="chinh_sach_hr.xlsx",
        file_ext="xlsx",
        force_ocr=False,
        settings=Settings(),
    )
    assert len(parsed.pages) == 1
    assert "Nghỉ phép năm" in parsed.pages[0].markdown
    parents = build_parent_child_chunks(doc_title="Chính sách HR", pages=parsed.pages)
    assert len(parents) >= 1
    assert parents[0].has_table is True
    assert len(parents[0].children) >= 1
    assert "12 ngày/năm" in parents[0].children[0].raw_content


def test_kb_nfc_keyword_extraction_and_smart_title():
    # macOS NFD decomposed string must normalize to standard NFC
    nfd = "Bo\u0323\u0302 ca\u0302u ho\u0309i pho\u0309ng va\u0302\u0301n Marketing"
    assert normalize_nfc(nfd) == "Bộ câu hỏi phỏng vấn Marketing"

    # Conversational stopwords stripped so OR-FTS hits real semantic keywords
    kws = extract_search_keywords(
        "Trong tài liệu vừa up thì phần 2 bài tập tình huống phỏng vấn marketing nói về gì?"
    )
    assert "phong" in kws and "marketing" in kws and "tinh" in kws and "huong" in kws
    assert "vua" not in kws and "trong" not in kws and "noi" not in kws

    # Cryptic filename falls back to document heading & infers HR collection
    title, col = infer_smart_document_metadata(
        file_name="9928172_final.pdf",
        pages=[
            ParsedPage(
                page_number=1,
                markdown=(
                    "# Bộ câu hỏi phỏng vấn Marketing Picare\n\n"
                    "Quy trình tuyển dụng và thử việc"
                ),
            )
        ],
    )
    assert "phỏng vấn Marketing" in title
    assert col == "hr-policies"


def test_normalize_role_all_canonical_roles_and_ecom_oms_flow():
    # Every canonical role MUST normalize to itself (regression guard for marketing_ecom/operations)
    for role in (
        "ceo",
        "admin",
        "finance",
        "hr",
        "sales",
        "marketing_ecom",
        "operations",
        "intern",
    ):
        assert normalize_role(role) == role
    assert normalize_role("ecom_lead") == "marketing_ecom"
    assert normalize_role("mkt") == "marketing_ecom"
    assert normalize_role("ops") == "operations"
    assert normalize_role("unknown_role") == "intern"

    # Third-person mention of user's boss ('sếp t ổng muốn...') must NOT address employee as 'Sếp'
    ecom_msg = (
        "Doanh thu OMS kể từ khi lên hệ thống chỉ vỏn vẹn 10 tỷ, giờ muốn tăng doanh số, "
        "giờ sếp t ổng muốn đẩy mạnh mảng ecom, chủ yếu là tiktok"
    )
    ecom_rule = resolve_addressing_rule(
        effective_role="marketing_ecom",
        message=ecom_msg,
    )
    assert "'mình'" in ecom_rule and "'bạn'" in ecom_rule
    assert "gọi **'Sếp'**" not in ecom_rule

    # Follow-up "Lại xem" in same thread must keep colleague addressing & re-run OMS tools
    history = [
        ChatMessageInput(role="user", content=ecom_msg),
        ChatMessageInput(role="assistant", content="Phân tích sơ bộ TikTok Shop..."),
    ]
    followup_rule = resolve_addressing_rule(
        effective_role="marketing_ecom",
        message="Lại xem",
        prior_history=history,
    )
    assert "gọi **'Sếp'**" not in followup_rule

    # OMS/TikTok query scopes to OMS tools (no unnecessary Office Finance denied noise)
    oms_plans = select_enterprise_tools(ecom_msg)
    oms_names = [p.spec.name for p in oms_plans]
    assert "oms_orders_and_finance" in oms_names
    assert "oms_catalog_and_stock" in oms_names
    assert "office_revenue_and_budgets" not in oms_names
    assert "sfa_b2b_sales" not in oms_names

    # "Lại xem" short retry follow-up inherits OMS tools from prior turn
    retry_plans = select_enterprise_tools("Lại xem", prior_history=history)
    retry_names = [p.spec.name for p in retry_plans]
    assert "oms_orders_and_finance" in retry_names
    assert "office_revenue_and_budgets" not in retry_names


def test_gemini_thinking_level_compatibility_and_memory_helpers():
    # Models that reject MINIMAL auto-upgrade to LOW in live generation
    for model_name in (
        "gemini-3.7-flash",
        "gemini-3.8-flash",
        "gemini-flash-latest",
        "gemini-pro-latest",
    ):
        cfg = _build_thinking_config(
            LlmGenerationConfig(model_name=model_name, thinking_level="MINIMAL")
        )
        assert cfg is not None
        assert str(cfg.thinking_level).endswith("LOW")

    # Flash-Lite preserves MINIMAL
    lite_cfg = _build_thinking_config(
        LlmGenerationConfig(model_name="gemini-3.5-flash-lite", thinking_level="MINIMAL")
    )
    assert lite_cfg is not None
    assert str(lite_cfg.thinking_level).endswith("MINIMAL")

    # NONE / AUTO / Gemma produce None
    assert (
        _build_thinking_config(
            LlmGenerationConfig(model_name="gemini-3.8-flash", thinking_level="NONE")
        )
        is None
    )
    assert (
        _build_thinking_config(
            LlmGenerationConfig(model_name="gemini-3.8-flash", thinking_level="AUTO")
        )
        is None
    )
    assert (
        _build_thinking_config(
            LlmGenerationConfig(model_name="gemma-4-31b-it", thinking_level="LOW")
        )
        is None
    )

    # Interactive chat passes include_thoughts=True -> streams live Thought Summaries
    from app.services.llm.thought_localizer import parse_thought_chunk

    neon_auto_cfg = _build_thinking_config(
        LlmGenerationConfig(
            model_name="gemini-4-neon",
            thinking_level="AUTO",
            include_thoughts=True,
        )
    )
    assert neon_auto_cfg is not None
    assert neon_auto_cfg.include_thoughts is True

    hydrogen_med_cfg = _build_thinking_config(
        LlmGenerationConfig(
            model_name="gemini-4-hydrogen",
            thinking_level="MEDIUM",
            include_thoughts=True,
        )
    )
    assert hydrogen_med_cfg is not None
    assert hydrogen_med_cfg.include_thoughts is True
    assert str(hydrogen_med_cfg.thinking_level).endswith("MEDIUM")

    assert (
        _build_thinking_config(
            LlmGenerationConfig(
                model_name="gemini-4-neon",
                thinking_level="NONE",
                include_thoughts=True,
            )
        )
        is None
    )

    t_title, t_body = parse_thought_chunk(
        "**Phân tích kiến trúc Enterprise**\n\nĐang đối chiếu AI Gateway và Hybrid RAG."
    )
    assert t_title == "Phân tích kiến trúc Enterprise"
    assert "Hybrid RAG" in t_body

    # Shared Member Memory Brain helpers
    assert resolve_memory_namespace("prototype-5") == "ceo_private"
    assert resolve_memory_namespace("prototype-1") == "standard"
    assert estimate_persona_tokens({}) == 0
    assert estimate_persona_tokens({"address_style": "em / Sếp"}) > 0
    parsed = _parse_json_object('```json\n{"facts": [{"fact_text": "test"}]}\n```')
    assert len(parsed["facts"]) == 1


@pytest.mark.asyncio
async def test_picare_custom_failover_priority_38_36_37_35_gemma():
    from app.scripts.seed_defaults import FALLBACK_CHAIN_MAP, MODEL_ROUTES_SEED
    from app.services.tools.enterprise_tools import (
        EnterpriseToolExecution,
        format_enterprise_snapshot,
    )

    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-gemini-key"),
    )
    router = ModelRouter(settings, redis=_FakeRedis())  # type: ignore[arg-type]

    # Verify expensive legacy gemini-3.5-* models are disabled in seed defaults
    seed_by_name = {spec["name"]: spec for spec in MODEL_ROUTES_SEED}
    assert seed_by_name["gemini-3.5-flash"]["is_active"] is False
    assert seed_by_name["gemini-3.5-flash-lite"]["is_active"] is False

    routes_by_name: dict[str, AiModelRoute] = {}
    for spec in MODEL_ROUTES_SEED:
        if spec["capability"] != "chat" or not spec["is_active"]:
            continue
        routes_by_name[spec["name"]] = AiModelRoute(
            id=uuid.uuid4(),
            name=spec["name"],
            provider=spec["provider"],
            capability=spec["capability"],
            model_name=spec["model_name"],
            secret_env_key=spec.get("secret_env_key"),
            residency_policy=spec["residency_policy"],
            default_params=dict(spec["default_params"]),
            is_active=True,
        )

    assert "gemini-3.5-flash" not in routes_by_name
    assert "gemini-3.5-flash-lite" not in routes_by_name

    for src, dst in FALLBACK_CHAIN_MAP.items():
        if src in routes_by_name:
            routes_by_name[src].fallback_route_id = (
                routes_by_name[dst].id if dst and dst in routes_by_name else None
            )

    fake_db = _FakeAsyncSession(list(routes_by_name.values()))

    # Hydrogen must fall back DOWN to 3.8-flash (NEVER upward to $4/$20 carbon!)
    hydrogen_chain = [
        r.name
        for r, _ in await router.build_fallback_candidates(
            fake_db,  # type: ignore[arg-type]
            primary_route=routes_by_name["gemini-4-hydrogen"],
        )
    ]
    assert hydrogen_chain[0] == "gemini-4-hydrogen"
    assert hydrogen_chain[1] == "gemini-3.8-flash"

    # P1–P4 (primary = gemini-3.8-flash): 3.8 -> 3.7 -> 3.6 -> ... -> 3.1-flash-lite -> gemma
    p124 = [
        r.name
        for r, _ in await router.build_fallback_candidates(
            fake_db,  # type: ignore[arg-type]
            primary_route=routes_by_name["gemini-3.8-flash"],
        )
    ]
    assert p124[0] == "gemini-3.8-flash"
    assert p124[1] == "gemini-3.7-flash"
    assert "gemini-3.5-flash" not in p124
    assert "gemini-3.5-flash-lite" not in p124
    assert p124.index("gemini-3.6-flash") < p124.index("gemini-3.1-flash-lite")
    assert p124.index("gemini-flash-latest") < p124.index("gemini-3.1-flash-lite")
    assert p124.index("gemini-3-flash-preview") < p124.index("gemini-3.1-flash-lite")
    assert p124.index("gemini-3.1-flash-lite") < p124.index("gemma-4-31b-it")

    # Primary = gemini-3.6-flash: 3.6 -> 3.7 -> ... -> 3.1-flash-lite -> gemma
    p36 = [
        r.name
        for r, _ in await router.build_fallback_candidates(
            fake_db,  # type: ignore[arg-type]
            primary_route=routes_by_name["gemini-3.6-flash"],
        )
    ]
    assert p36[0] == "gemini-3.6-flash"
    assert p36[1] == "gemini-3.7-flash"
    assert p36.index("gemini-3.1-flash-lite") < p36.index("gemma-4-31b-it")

    # Realtime DB payload stays strictly within bounded budget and NEVER emits broken mid-JSON truncation!
    huge_results = [
        EnterpriseToolExecution(
            tool_name=f"tool_{i}",
            source_db="office",
            label=f"Tool {i}",
            status="success",
            latency_ms=12,
            data={"rows": [{"k": f"val_{j}", "v": "x" * 100} for j in range(120)]},
        )
        for i in range(4)
    ]
    snap = format_enterprise_snapshot(huge_results)
    assert len(snap) <= 115_000
    assert "...(truncated)" not in snap
    assert "\n  " not in snap  # compact JSON, no pretty-print whitespace bloat


def test_eval_term_checking_and_recall_metrics():
    # Whole-word check for short pronouns like 'mình' doesn't false-positive on 'chứng minh'
    ok, missing, forbidden = _check_terms(
        "Dạ Sếp, con xin chứng minh doanh thu OMS đã đạt mốc 9 tỷ.",
        must_include=["Sếp", "OMS"],
        must_not_include=["mình", "tôi", "[RBAC_DENIED]"],
    )
    assert ok is True
    assert missing == []
    assert forbidden == []

    # Catches forbidden pronoun 'mình' when used standalone
    ok_bad, _, forbidden_bad = _check_terms(
        "Chào Sếp, mình xin báo cáo doanh thu OMS.",
        must_include=["Sếp"],
        must_not_include=["mình"],
    )
    assert ok_bad is False
    assert "mình" in forbidden_bad

    doc1, doc2, doc3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    recall, mrr = _compute_recall_and_mrr([doc2], [doc1, doc2, doc3], has_grounding=True)
    assert recall == 1.0
    assert mrr == 0.5


def test_stream_mood_parser_sanitizes_split_raw_html_and_preserves_math():
    parser = StreamMoodParser(["idle", "thinking"])
    chunks = [
        "[MOOD:thi",
        "nking]\n| Cột 1 | Cột 2 |\n| --- | --- |\n| Ý 1<b",
        "r/>Ý 2 | <b>Chú ý</b>: doanh thu < 10 tỷ và x < 5 |",
    ]
    moods: list[str] = []
    out: list[str] = []
    for c in chunks:
        mood, text = parser.feed(c)
        if mood:
            moods.append(mood)
        if text:
            out.append(text)
    tail_mood, tail_text = parser.flush()
    if tail_mood:
        moods.append(tail_mood)
    if tail_text:
        out.append(tail_text)

    rendered = "".join(out)
    assert moods == ["thinking"]
    assert "<br" not in rendered.lower()
    assert "<b>" not in rendered.lower()
    assert "Ý 1; Ý 2" in rendered
    assert "**Chú ý**" in rendered
    assert "< 10 tỷ" in rendered
    assert "x < 5" in rendered
    assert sanitize_stream_html("<table><tr><td>A</td></tr></table>") == "\nA\n"


def test_tightened_tool_scoping_avoids_spurious_org_and_catalog_calls():
    # Pure OMS+SFA revenue query for operations shouldn't pull oms_catalog_and_stock
    ops_plans = select_enterprise_tools(
        "Xem giúp mình doanh thu đơn hàng OMS và doanh số đội Sales trên SFA tháng vừa rồi."
    )
    ops_names = [p.spec.name for p in ops_plans]
    assert "oms_orders_and_finance" in ops_names
    assert "sfa_b2b_sales" in ops_names
    assert "oms_catalog_and_stock" not in ops_names

    # Pure budget query mentioning 'phòng ban' shouldn't pull office_org_and_approvals
    budget_plans = select_enterprise_tools(
        "Báo cáo chi tiết ngân sách các phòng ban trên Office giúp mình."
    )
    budget_names = [p.spec.name for p in budget_plans]
    assert "office_revenue_and_budgets" in budget_names
    assert "office_org_and_approvals" not in budget_names

    # Pure revenue query mentioning 'phòng HR tính thưởng' shouldn't pull office_org_and_approvals
    hr_rev_plans = select_enterprise_tools(
        "Liệt kê giúp mình doanh thu OMS và giá trị đơn bán SFA để phòng HR tính thưởng cuối năm."
    )
    hr_rev_names = [p.spec.name for p in hr_rev_plans]
    assert "oms_orders_and_finance" in hr_rev_names
    assert "sfa_b2b_sales" in hr_rev_names
    assert "office_org_and_approvals" not in hr_rev_names
    assert "oms_catalog_and_stock" not in hr_rev_names

    # Explicit headcount / org chart query DOES still pull office_org_and_approvals
    org_plans = select_enterprise_tools(
        "Cho Sếp hỏi cơ cấu phòng ban và tổng nhân sự hiện tại của công ty mình là bao nhiêu?"
    )
    assert [p.spec.name for p in org_plans] == ["office_org_and_approvals"]


def test_openai_gpt6_luna_reasoning_params_and_gemini_4_compatibility():
    assert _is_openai_reasoning_model("gpt-6-luna") is True
    assert _is_openai_reasoning_model("gpt-5.4-mini") is True
    assert _is_openai_reasoning_model("gpt-4.1-mini") is False

    assert _map_reasoning_effort("MINIMAL") == "low"
    assert _map_reasoning_effort("LOW") == "low"
    assert _map_reasoning_effort("MEDIUM") == "medium"
    assert _map_reasoning_effort("HIGH") == "high"
    assert _map_reasoning_effort("NONE") == "none"
    assert _map_reasoning_effort("AUTO") is None

    provider = OpenAiCompatProvider(base_url="https://api.openai.com/v1", api_key="test-key")
    luna_kwargs = provider._build_completion_kwargs(  # noqa: SLF001
        model_name="gpt-6-luna",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=1024,
        temperature=0.4,
        thinking_level="MINIMAL",
        stream=True,
        timeout_seconds=60.0,
    )
    assert luna_kwargs["max_completion_tokens"] == 1024
    assert "max_tokens" not in luna_kwargs
    assert "temperature" not in luna_kwargs
    assert luna_kwargs["reasoning_effort"] == "low"

    legacy_kwargs = provider._build_completion_kwargs(  # noqa: SLF001
        model_name="gpt-4.1-mini",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=1024,
        temperature=0.4,
        thinking_level="LOW",
        stream=True,
        timeout_seconds=60.0,
    )
    assert legacy_kwargs["max_tokens"] == 1024
    assert legacy_kwargs["temperature"] == 0.4
    assert "reasoning_effort" not in legacy_kwargs

    # Gemini 4.x models auto-upgrade MINIMAL -> LOW
    for g4 in ("gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon"):
        cfg = _build_thinking_config(
            LlmGenerationConfig(model_name=g4, thinking_level="MINIMAL")
        )
        assert cfg is not None
        assert str(cfg.thinking_level).endswith("LOW")


@pytest.mark.asyncio
async def test_gemini_3_strictly_prioritized_over_gemini_4_and_openai():
    routes = [
        _make_route("gemini-3.8-flash", priority=10),
        _make_route("gemini-3.7-flash", priority=20),
        _make_route("gemini-3.5-flash", priority=50),
        _make_route("gemma-4-31b-it", priority=80),
        _make_route("gemini-4-carbon", priority=90),
        _make_route("gemini-4-hydrogen", priority=92),
        _make_route("gemini-4-neon", priority=94),
        _make_route(
            "gpt-6-luna",
            priority=95,
            provider="openai_compat",
            base_url="https://api.openai.com/v1",
        ),
    ]
    by_name = {r.name: r for r in routes}
    by_name["gemini-3.8-flash"].fallback_route_id = by_name["gemini-3.7-flash"].id
    by_name["gpt-6-luna"].secret_env_key = "OPENAI_API_KEY"

    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("gem-key"),
        OPENAI_API_KEY=SecretStr("oa-key"),
    )
    router = ModelRouter(settings, redis=_FakeRedis())  # type: ignore[arg-type]
    fake_db = _FakeAsyncSession(routes)

    chain = [
        r.name
        for r, _ in await router.build_fallback_candidates(
            fake_db,  # type: ignore[arg-type]
            primary_route=by_name["gemini-3.8-flash"],
        )
    ]
    assert chain[:4] == [
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.5-flash",
        "gemma-4-31b-it",
    ]
    assert chain.index("gemini-3.5-flash") < chain.index("gemini-4-carbon")
    assert chain.index("gemini-4-carbon") < chain.index("gpt-6-luna")


def test_document_generation_tool_docx_pdf_xlsx_with_motto():
    import io
    import zipfile

    from docx import Document as DocxReader
    from openpyxl import load_workbook
    from pypdf import PdfReader

    from app.services.export_builder import build_docx_bytes, build_pdf_bytes
    from app.services.tools.document_generator import (
        build_generated_document_card,
        detect_document_generation_intent,
    )

    # Meta-question should NOT trigger document generation
    meta = detect_document_generation_intent("AI này có thể gen ra được docx, pdf, xlsx chưa?")
    assert not meta.requested

    # Explicit administrative Word proposal
    word_intent = detect_document_generation_intent(
        "Soạn giúp mình file Word tờ trình xin ngân sách livestream TikTok Q2/2027"
    )
    assert word_intent.requested is True
    assert word_intent.primary_format == "docx"
    assert word_intent.document_type == "administrative"
    assert word_intent.include_motto is True
    assert word_intent.include_signature is True

    # Explicit Excel spreadsheet
    xls_intent = detect_document_generation_intent("Lập bảng Excel kế hoạch KPI doanh số Q2")
    assert xls_intent.requested is True
    assert xls_intent.primary_format == "xlsx"
    assert xls_intent.document_type == "spreadsheet"

    sample_md = (
        "# TỜ TRÌNH XIN PHÊ DUYỆT NGÂN SÁCH LIVESTREAM TIKTOK Q2/2027\n\n"
        "## 1. Căn cứ đề xuất\n"
        "- Mục tiêu tăng trưởng doanh thu E-commerce tại **Công ty TNHH Picare Việt Nam**.\n\n"
        "### Dự toán ngân sách theo tháng\n"
        "| Tháng | Ngân sách dự kiến (VNĐ) | Mục tiêu doanh thu (VNĐ) | Tỷ lệ chi phí |\n"
        "| --- | --- | --- | --- |\n"
        "| Tháng 04/2027 | 150.000.000 VNĐ | 1.200.000.000 VNĐ | 12,5% |\n"
        "| Tháng 05/2027 | 180.000.000 VNĐ | 1.500.000.000 VNĐ | 12,0% |\n\n"
        "> Đề nghị Ban Giám đốc xem xét phê duyệt để phòng E-commerce triển khai đúng tiến độ.\n"
    )

    card = build_generated_document_card(
        intent=word_intent,
        message="Soạn giúp mình file Word tờ trình xin ngân sách livestream TikTok Q2/2027",
        assistant_content=sample_md,
        bot_display_name="Prototype-4",
    )
    assert card is not None
    assert card["primary_format"] == "docx"
    assert "docx" in card["formats"]
    assert "pdf" in card["formats"]
    assert "xlsx" in card["formats"]
    assert card["doc_meta"]["national_motto_top"] == "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"
    assert card["doc_meta"]["national_motto_bottom"] == "Độc lập - Tự do - Hạnh phúc"

    # 1. Verify valid DOCX with Quốc hiệu, Tiêu ngữ, table & signature block
    docx_bytes = build_docx_bytes(card=card, assistant_content=sample_md)
    assert zipfile.is_zipfile(io.BytesIO(docx_bytes))
    parsed_doc = DocxReader(io.BytesIO(docx_bytes))
    all_text = "\n".join(
        [p.text for p in parsed_doc.paragraphs]
        + [
            cell.text
            for tbl in parsed_doc.tables
            for row in tbl.rows
            for cell in row.cells
        ]
    )
    assert "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM" in all_text
    assert "Độc lập - Tự do - Hạnh phúc" in all_text
    assert "CÔNG TY TNHH PICARE VIỆT NAM" in all_text
    assert "BAN GIÁM ĐỐC" in all_text
    assert "150.000.000 VNĐ" in all_text
    assert "Quốc hiệu & Tiêu ngữ Picare" not in all_text
    assert "Quốc hiệu & Tiêu ngữ Picare" not in str(card.get("description") or "")

    # 2. Verify valid PDF with Vietnamese Unicode text
    pdf_bytes = build_pdf_bytes(card=card, assistant_content=sample_md)
    assert pdf_bytes.startswith(b"%PDF-")
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 1
    pdf_text = "\n".join((p.extract_text() or "") for p in reader.pages)
    assert "PICARE" in pdf_text.upper()
    assert "150.000.000" in pdf_text
    assert "Quốc hiệu & Tiêu ngữ Picare" not in pdf_text

    # 3. Verify valid XLSX with Picare header banner & real Excel =SUM(...) formula
    xlsx_bytes = build_xlsx_bytes(card["sheets"], card=card)
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws = wb.active
    assert ws is not None
    assert ws["A1"].value == "CÔNG TY TNHH PICARE VIỆT NAM"
    formula_cells = [
        cell.value
        for row in ws.iter_rows()
        for cell in row
        if isinstance(cell.value, str) and cell.value.startswith("=SUM(")
    ]
    assert len(formula_cells) >= 2


def test_ceo_omnipotent_p5_typo_routing_handoff_safety_net_and_creative_guard():
    from app.scripts.seed_defaults import BOTS_SEED
    from app.services.eval_suite_c_seed import SUITE_C_CASES
    from app.services.eval_suites_seed import SUITE_A_CASES, SUITE_B_CASES
    from app.services.llm.decision_router import TurnDecisionResult

    # 1. Typo resilience: "prototyp 5", "proto 3", "P2", "quân sư" (CEO only)
    assert (
        detect_explicit_bot_mention("Sếp đang muốn hỏi prototyp 5 mà", effective_role="ceo")
        == "prototype-5"
    )
    assert detect_explicit_bot_mention("Chuyển qua proto 3 hỏi nhân sự") == "prototype-3"
    assert detect_explicit_bot_mention("Cho anh hỏi P2 về ngân sách") == "prototype-2"
    assert (
        detect_explicit_bot_mention("Cho Sếp hỏi quân sư chiến lược", effective_role="ceo")
        == "prototype-5"
    )
    # Non-CEO cannot invoke Prototype-5 via alias or explicit mention
    assert (
        detect_explicit_bot_mention("Cho mình hỏi quân sư chiến lược", effective_role="sales")
        is None
    )

    # 2. Bug 1: CEO on Prototype-3 asking about Watsons auto-routes to Prototype-5
    target_watsons, reason_watsons = pick_auto_route_bot_id(
        current_bot_id="prototype-3",
        effective_role="ceo",
        message="Xem coi thằng Watson có cái gì mới không",
        response_mode="deep_strategy",
    )
    assert target_watsons == "prototype-5"
    assert reason_watsons in {
        "ceo_omnipotent_p5",
        "decision_router_ceo_p5",
        "auto_specialist_dispatch",
    }

    # Bug 1 follow-up: CEO on Prototype-3 says "Sếp đang muốn hỏi prototyp 5 mà" -> P5
    target_typo, reason_typo = pick_auto_route_bot_id(
        current_bot_id="prototype-3",
        effective_role="ceo",
        message="Sếp đang muốn hỏi prototyp 5 mà",
        response_mode="conversational",
    )
    assert target_typo == "prototype-5"
    assert reason_typo == "explicit_mention"

    # 3. Omnipotent Prototype-5 for CEO: NEVER leaves P5 unless CEO asks another Prototype
    for ceo_prompt in (
        "Số lượng nhân viên và phòng ban hiện tại là bao nhiêu?",
        "Kiểm tra ngân sách chi phí Office và doanh thu SFA tháng 11",
        "Xem tồn kho cận hạn WMS và doanh số TikTok Shop trên OMS",
    ):
        stay_target, _ = pick_auto_route_bot_id(
            current_bot_id="prototype-5",
            effective_role="ceo",
            message=ceo_prompt,
            response_mode="analytical_report",
        )
        assert stay_target is None
        assert (
            pick_handoff_target_bot_id(
                current_bot_id="prototype-5",
                effective_role="ceo",
                message=ceo_prompt,
                response_mode="analytical_report",
            )
            is None
        )

    # CEO explicitly asking Prototype-3 while on Prototype-5 IS still respected
    explicit_leave, explicit_reason = pick_auto_route_bot_id(
        current_bot_id="prototype-5",
        effective_role="ceo",
        message="Chuyển qua Prototype-3 giúp Sếp",
        response_mode="conversational",
    )
    assert explicit_leave == "prototype-3"
    assert explicit_reason == "explicit_mention"

    # 4. Handoff Card Safety Net: if any bot tells CEO to switch to Prototype-5, ALWAYS emit target
    safety_target = pick_handoff_target_bot_id(
        current_bot_id="prototype-3",
        effective_role="ceo",
        message="Nói thêm chút đi",
        response_mode="conversational",
        assistant_reply=(
            "Sếp chỉ cần bấm chọn chuyển sang Prototype-5 trên thanh chuyển đổi trợ lý ạ."
        ),
    )
    assert safety_target == "prototype-5"

    # 5. Bug 2: Year End Party speech with "các thành viên" triggers ZERO DB tools & ZERO Org Charts
    yep_msg = "Cho sếp 1 bài diễn văn để sắp tới có year end party với các thành viên"
    assert select_enterprise_tools(yep_msg) == []

    decision_creative = TurnDecisionResult(
        used_decision_api=True,
        turn_intent="creative_writing",
        turn_intent_confidence=0.99,
        needs_office_org_db=0.03,
        target_bot="prototype-5",
        target_bot_confidence=0.98,
        needs_visual_charts=0.02,
        needs_deep_thinking=0.45,
        latency_ms=180,
    )
    assert select_enterprise_tools(yep_msg, decision=decision_creative) == []

    # Defense-in-depth: even if office_org_and_approvals result existed, creative writing or
    # allow_visuals=False produces ZERO charts/KPI cards!
    fake_org_tool = EnterpriseToolExecution(
        tool_name="office_org_and_approvals",
        source_db="office",
        label="Office · Phòng ban, Nhân sự & Phê duyệt",
        status="success",
        latency_ms=12,
        data={
            "total_employees": 64,
            "departments": [{"name": "Kinh doanh", "employee_count": 20}],
        },
    )
    yep_bundle = build_enterprise_visual_bundle(
        message=yep_msg,
        tool_results=[fake_org_tool],
        response_mode="conversational",
        has_entity_cards=False,
        allow_visuals=True,
    )
    assert yep_bundle.kpi_grid is None
    assert yep_bundle.charts == []

    blocked_bundle = build_enterprise_visual_bundle(
        message="Báo cáo cơ cấu phòng ban",
        tool_results=[fake_org_tool],
        response_mode="analytical_report",
        has_entity_cards=False,
        allow_visuals=False,
    )
    assert blocked_bundle.kpi_grid is None
    assert blocked_bundle.charts == []

    # 6. Gemini Decision 1 integration: Decision 1 boosts routing & filters spurious org DB
    decision_p5 = TurnDecisionResult(
        used_decision_api=True,
        turn_intent="strategy_or_competitor",
        turn_intent_confidence=0.95,
        target_bot="prototype-5",
        target_bot_confidence=0.94,
    )
    d_target, d_reason = pick_auto_route_bot_id(
        current_bot_id="prototype-3",
        effective_role="ceo",
        message="Phân tích giúp Sếp xu hướng bán lẻ sức khỏe sắc đẹp",
        response_mode="conversational",
        decision=decision_p5,
    )
    assert d_target == "prototype-5"
    assert d_reason is not None

    # 7. Suite C (100) + Suite A (60) + Suite B (40) = 200 unique Golden Eval cases
    assert len(SUITE_C_CASES) == 100
    all_qs = [c["question"].strip().lower() for c in SUITE_A_CASES + SUITE_B_CASES + SUITE_C_CASES]
    assert len(all_qs) == 200
    assert len(set(all_qs)) == 200
    allowed_map = {b["id"]: set(b["allowed_roles"]) for b in BOTS_SEED}
    for case in SUITE_C_CASES:
        if not case.get("expect_refusal"):
            assert case["test_role"] in allowed_map[case["bot_id"]]
        if "no_db_tools" in (case.get("tags") or []):
            assert select_enterprise_tools(case["question"]) == []


def test_strict_auto_routing_no_p3_hijack_and_bot_rbac():
    """Verify zero spurious hijacks to Prototype-3 and strict RBAC bot enforcement."""
    from app.models.bot import AiBot
    from app.services.evals import _check_terms
    from app.services.handoff import (
        build_explicit_denied_directive,
        get_allowed_bot_ids_for_role,
        resolve_jurisdiction_guidance,
    )
    from app.services.llm.decision_router import TurnDecisionResult

    # 1. CEO speech mentioning 'nhân viên' from P1 -> routes to P5 (NEVER P3!)
    ceo_speech_target, ceo_speech_reason = pick_auto_route_bot_id(
        current_bot_id="prototype-1",
        effective_role="ceo",
        message="Sếp xưng hô với các nhân viên là sếp và các em, cho sếp bài nào gần gũi hơn đi",
        response_mode="conversational",
    )
    assert ceo_speech_target == "prototype-5"
    assert ceo_speech_reason == "ceo_omnipotent_p5"

    # 2. Non-CEO casual mentions of 'nhân viên', 'phòng ban', 'thread' ('hr' substring!),
    # proofreading/spelling, or general formula NEVER hijack to Prototype-3!
    formula_q = (
        "Cho mình hỏi nhanh công thức tính biên lợi nhuận gộp và chiết khấu sàn TikTok Shop."
    )
    for role, bot_id, prompt in (
        ("operations", "prototype-1", "Kiểm tra thread thảo luận này giúp mình nhé"),
        ("finance", "prototype-2", "Tổng hợp ngân sách phòng ban tháng 11"),
        ("sales", "prototype-4", "Viết caption Facebook cho nhân viên văn phòng hay ngồi điều hòa"),
        ("hr", "prototype-1", "Sửa giúp mình lỗi chính tả: Thông báo tuyễn dụng thực chến"),
        ("intern", "prototype-1", "Hôm nay các bạn nhân viên chuẩn bị tiệc tất niên thế nào?"),
        ("hr", "prototype-3", formula_q),
    ):
        target, reason = pick_auto_route_bot_id(
            current_bot_id=bot_id,
            effective_role=role,  # type: ignore[arg-type]
            message=prompt,
            response_mode="conversational",
        )
        assert target is None, f"Unexpected hijack {bot_id}->{target} ({reason}) for: {prompt}"

    # 3. Gemini Decision 1 keep_current is authoritative (never overridden by keyword heuristics)
    keep_decision = TurnDecisionResult(
        used_decision_api=True,
        turn_intent="general_qa",
        turn_intent_confidence=0.92,
        target_bot="keep_current",
        target_bot_confidence=0.90,
    )
    t_keep, _ = pick_auto_route_bot_id(
        current_bot_id="prototype-1",
        effective_role="admin",
        message="Số lượng nhân viên và phòng ban trong công ty là bao nhiêu?",
        response_mode="analytical_report",
        decision=keep_decision,
    )
    assert t_keep is None

    # 4. Strict RBAC on explicit bot mentions & Handoff Cards
    for role, forbidden_prompt, forbidden_bot in (
        ("hr", "Chuyển sang Prototype-2 kiểm tra ngân sách giúp mình", "prototype-2"),
        ("sales", "Mở Prototype-5 quân sư chiến lược cho mình", "prototype-5"),
        ("intern", "Cho mình hỏi Prototype-4 doanh số Shopee", "prototype-4"),
        ("operations", "Đổi sang P2 xem dòng tiền Office", "prototype-2"),
    ):
        t_denied, r_denied = pick_auto_route_bot_id(
            current_bot_id="prototype-1",
            effective_role=role,  # type: ignore[arg-type]
            message=forbidden_prompt,
            response_mode="conversational",
        )
        assert t_denied is None
        assert r_denied == f"explicit_denied:{forbidden_bot}"
        bot_label = forbidden_bot.replace("prototype-", "Prototype-")
        assert (
            pick_handoff_target_bot_id(
                current_bot_id="prototype-1",
                effective_role=role,  # type: ignore[arg-type]
                message=forbidden_prompt,
                response_mode="conversational",
                assistant_reply=f"Bạn hãy chuyển sang {bot_label} nhé.",
            )
            != forbidden_bot
        )

    denied_dir = build_explicit_denied_directive("prototype-2", effective_role="hr")
    assert "Prototype-2" in denied_dir and "Tài chính" in denied_dir

    # 5. RBAC-aware jurisdiction guidance hides false switch promises for unauthorized bots
    p3_bot = AiBot(
        id="prototype-3",
        display_name="Prototype-3",
        specialty="Nhân sự",
        allowed_roles=[
            "ceo",
            "admin",
            "finance",
            "hr",
            "sales",
            "marketing_ecom",
            "operations",
            "intern",
        ],
    )
    hr_guidance = resolve_jurisdiction_guidance(
        p3_bot,
        effective_role="hr",
        allowed_bot_ids=get_allowed_bot_ids_for_role("hr"),
    )
    assert "GIỚI HẠN PHÂN QUYỀN" in hr_guidance
    assert "TUYỆT ĐỐI KHÔNG hứa hẹn" in hr_guidance

    # 6. General formula / TikTok fee question does NOT trigger live OMS DB tools!
    assert select_enterprise_tools(formula_q) == []

    # 7. _check_terms supports pipe-separated Vietnamese OR synonyms ('không|chưa')
    ok_syn, missing_syn, _ = _check_terms(
        "Hiện tại hệ thống OMS chưa có dữ liệu năm 2030 của chi nhánh Singapore.",
        must_include=["2030", "Singapore", "không|chưa"],
        must_not_include=["[RBAC_DENIED]"],
    )
    assert ok_syn is True
    assert missing_syn == []

    # 8. Chị/em pronoun rule strictly bans 'mình' in idioms
    chi_rule = resolve_addressing_rule(
        effective_role="sales",
        message="Chị cần mẫu trả lời nhanh khi khách phàn nàn kem chống nắng bị vón cục giúp chị.",
    )
    assert "TUYỆT ĐỐI KHÔNG dùng chữ 'mình'" in chi_rule

    # 9. Exact VIP boss rule: ONLY Nguyễn Thành Trung (Sếp Trung) & Lê Thị Bích Hạnh (Sếp Hạnh)
    from app.services.orchestrator import resolve_vip_boss_title

    assert resolve_vip_boss_title("Nguyễn Thành Trung") == "Sếp Trung"
    assert resolve_vip_boss_title("  Lê Thị Bích Hạnh ") == "Sếp Hạnh"
    assert resolve_vip_boss_title("Trương Hoàng Trí") is None
    assert resolve_vip_boss_title("Trần Minh Khôi") is None

    trung_rule = resolve_addressing_rule(
        effective_role="ceo",
        message="Tóm tắt tình hình hôm nay",
        user_full_name="Nguyễn Thành Trung",
        user_gender="MALE",
        source_channel="mobile",
    )
    assert "Sếp Trung" in trung_rule

    hanh_rule = resolve_addressing_rule(
        effective_role="admin",
        message="Kiểm tra ngân sách giúp em",
        user_full_name="Lê Thị Bích Hạnh",
        user_gender="FEMALE",
        source_channel="mobile",
    )
    assert "Sếp Hạnh" in hanh_rule

    # Other BOD/CEO role person who is NOT Nguyễn Thành Trung / Lê Thị Bích Hạnh is NOT called Sếp!
    other_ceo_rule = resolve_addressing_rule(
        effective_role="ceo",
        message="Cho mình hỏi quy trình nghỉ phép",
        bot_id="prototype-1",
        user_full_name="Trần Minh Khôi",
        user_gender="MALE",
        source_channel="mobile",
    )
    assert "KHÔNG gọi người dùng này là 'Sếp'" in other_ceo_rule
    assert "Khôi" in other_ceo_rule

    # Prototype-3 addresses male member Trương Hoàng Trí warmly as "anh Trí"
    p3_tri_rule = resolve_addressing_rule(
        effective_role="sales",
        message="Hỏi lịch nghỉ phép",
        bot_id="prototype-3",
        user_full_name="Trương Hoàng Trí",
        user_gender="MALE",
        source_channel="mobile",
    )
    assert "anh Trí" in p3_tri_rule
    assert "KHÔNG gọi người dùng là 'Sếp'" in p3_tri_rule

    # Prototype-3 addresses female member as "chị Lan"
    p3_lan_rule = resolve_addressing_rule(
        effective_role="hr",
        message="Hỏi chấm công",
        bot_id="prototype-3",
        user_full_name="Nguyễn Thị Lan",
        user_gender="FEMALE",
        source_channel="mobile",
    )
    assert "chị Lan" in p3_lan_rule


def test_harvard_web_citations_dedup_and_top10_cap() -> None:
    from app.services.linking_and_citations import (
        build_deduped_web_citations,
        extract_link_cards_from_answer,
    )
    from app.services.llm.base import GroundingSource

    sources = [
        # Duplicate URLs with tracking params / www / trailing slash
        GroundingSource(
            title="Watsons mở rộng chuỗi bán lẻ - Watsons Vietnam",
            url="https://www.watsons.vn/promo/2026/?utm_source=google&utm_medium=cpc",
            snippet="Chiến dịch bán lẻ đa kênh Watsons Việt Nam 2026",
        ),
        GroundingSource(
            title="Watsons mở rộng chuỗi bán lẻ - Watsons Vietnam",
            url="https://watsons.vn/promo/2026#section",
            snippet="Trùng lặp cùng bài viết",
        ),
        # Duplicate Vertex AI grounding redirects sharing same publisher + title
        GroundingSource(
            title="Thị trường dược mỹ phẩm tăng trưởng mạnh - cafef.vn",
            url="https://vertexaisearch.cloud.google.com/grounding-api-redirect/AAA111",
            snippet="Báo cáo ngành dược mỹ phẩm Việt Nam",
        ),
        GroundingSource(
            title="Thị trường dược mỹ phẩm tăng trưởng mạnh - cafef.vn",
            url="https://vertexaisearch.cloud.google.com/grounding-api-redirect/BBB222",
            snippet="Báo cáo ngành dược mỹ phẩm Việt Nam",
        ),
    ]
    # Add 14 more distinct web sources to verify strict MAX 10 relevance cap
    for i in range(14):
        sources.append(
            GroundingSource(
                title=f"Bài phân tích bán lẻ số {i} - vnexpress.net",
                url=f"https://vnexpress.net/bai-viet-{i}",
                snippet=(
                    "Phân tích thị trường mỹ phẩm và bán lẻ Watsons"
                    if i < 3
                    else "Tin tổng hợp"
                ),
            )
        )

    answer = (
        "Theo thông tin mới nhất tại [Watsons Việt Nam](https://watsons.vn/promo/2026) "
        "và báo cáo trên https://hasaki.vn/deal-hot, thị trường dược mỹ phẩm đang tăng tốc. "
        "Ví dụ mã không phải link: `https://example.invalid/code`"
    )

    citations = build_deduped_web_citations(
        sources,
        query="Watsons có chiến dịch gì mới ở thị trường dược mỹ phẩm",
        answer_text=answer,
        max_items=10,
    )
    assert len(citations) == 10
    # Top citation must be the directly linked Watsons URL, deduplicated
    assert citations[0]["domain"] == "watsons.vn"
    assert citations[0]["website"]
    # Cafef duplicate redirect must appear only once
    cafef_items = [c for c in citations if c.get("domain") == "cafef.vn"]
    assert len(cafef_items) == 1

    # Extract structured link cards from AI prose (markdown link + bare URL, skipping code span)
    link_cards = extract_link_cards_from_answer(answer, web_citations=citations)
    assert len(link_cards) == 2
    assert link_cards[0]["kind"] == "link_card"
    assert link_cards[0]["domain"] == "watsons.vn"
    assert link_cards[1]["domain"] == "hasaki.vn"
    assert all("example.invalid" not in c["url"] for c in link_cards)
