from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import grpc
import httpx
import pytest
from pydantic import SecretStr

from app.core.auth import (
    _get_cached_identity,
    _set_cached_identity,
    get_current_principal,
)
from app.core.config import Settings
from app.core.external_dbs import ExternalDbUnavailableError
from app.core.grpc_clients import (
    AuthServiceTransientError,
    CoreAuthGrpcClient,
    CoreUserIdentity,
)
from app.core.response import ApiError
from app.core.tool_cache import EnterpriseToolSwrCache
from app.models.bot import AiModelRoute
from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderRetryableError,
)
from app.services.llm.gemini_provider import GeminiProvider
from app.services.llm.router import (
    ModelRouter,
    RouteExecutionResult,
    clear_provider_pool,
)
from app.services.orchestrator import _friendly_stream_error_payload
from app.services.tools.enterprise_tools import _tool_cache_role_bucket


class _FakeRedis:
    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}

    def _alive(self, key: str) -> str | None:
        item = self._store.get(key)
        if item is None:
            return None
        val, exp = item
        if exp is not None and time.time() >= exp:
            self._store.pop(key, None)
            return None
        return val

    async def get(self, key: str) -> str | None:
        return self._alive(key)

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self._alive(k) for k in keys]

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        exp = (time.time() + ex) if ex is not None else None
        self._store[key] = (value, exp)
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self._store:
                self._store.pop(k, None)
                removed += 1
        return removed


def _make_route(
    name: str,
    model_name: str,
    *,
    provider: str = "google_genai",
    base_url: str | None = None,
    fallback_id: uuid.UUID | None = None,
    priority: int = 10,
) -> AiModelRoute:
    return AiModelRoute(
        id=uuid.uuid4(),
        name=name,
        provider=provider,
        model_name=model_name,
        capability="chat",
        residency_policy="cloud_ok",
        secret_env_key="GEMINI_API_KEY" if provider == "google_genai" else None,
        base_url=base_url,
        max_context_tokens=1_000_000,
        max_output_tokens=8192,
        price_input_per_1m=Decimal("0.75"),
        price_output_per_1m=Decimal("3.75"),
        price_cached_per_1m=Decimal("0.10"),
        default_params={"priority": priority, "supports_thinking": True},
        fallback_route_id=fallback_id,
        is_active=True,
    )


class _PartialThenDropProvider(BaseLlmProvider):
    def __init__(self, chunks: list[str], error: Exception | None = None) -> None:
        self._chunks = chunks
        self._error = error
        self.received_messages: list[ChatMessageInput] = []

    async def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        self.received_messages = list(messages)
        for text in self._chunks:
            yield LlmStreamChunk(delta=text)
        if self._error is not None:
            raise self._error
        yield LlmStreamChunk(
            usage=LlmUsage(input_tokens=100, output_tokens=40),
            finish_reason="STOP",
        )

    async def health_check(self, model_name: str) -> HealthCheckResult:
        return HealthCheckResult(ok=True, latency_ms=1, model_name=model_name, provider="mock")


@pytest.mark.asyncio
async def test_model_router_pools_provider_clients_across_requests() -> None:
    clear_provider_pool()
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("pooled-test-key"),
    )
    router = ModelRouter(settings)
    r1 = _make_route("g-fast", "gemini-3.8-flash")
    r2 = _make_route("g-backup", "gemini-3.7-flash")
    r_oai = _make_route(
        "oai-local",
        "qwen-2.5",
        provider="openai_compat",
        base_url="http://127.0.0.1:11434/v1",
    )

    p1 = router.build_provider(r1)
    p2 = router.build_provider(r2)
    p_oai_1 = router.build_provider(r_oai)
    p_oai_2 = router.build_provider(r_oai)

    # Same Google secret -> exact same pooled GeminiProvider instance (reuses HTTP/2 pool!)
    assert p1 is p2
    assert p_oai_1 is p_oai_2
    assert p1 is not p_oai_1
    clear_provider_pool()


@pytest.mark.asyncio
async def test_gemini_provider_maps_network_reset_and_chunk_stall_to_retryable() -> None:
    provider = GeminiProvider(api_key="test-key")

    class _DroppingStream:
        def __aiter__(self) -> _DroppingStream:
            return self

        async def __anext__(self) -> Any:
            raise httpx.ReadError("TCP connection reset by peer")

    class _StallingStream:
        def __aiter__(self) -> _StallingStream:
            return self

        async def __anext__(self) -> Any:
            await asyncio.sleep(5.0)
            return None

    async def _gen_drop(**_kwargs: Any) -> _DroppingStream:
        return _DroppingStream()

    async def _gen_stall(**_kwargs: Any) -> _StallingStream:
        return _StallingStream()

    fake_models = SimpleNamespace(generate_content_stream=_gen_drop)
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=fake_models))  # type: ignore[assignment]

    with pytest.raises(ProviderRetryableError) as exc_net:
        async for _ in provider.stream_chat(
            messages=[ChatMessageInput(role="user", content="hello")],
            system_instruction="sys",
            config=LlmGenerationConfig(model_name="gemini-3.8-flash"),
        ):
            pass
    assert exc_net.value.status_code == 503

    # Now test chunk idle timeout (override timeout_seconds check via small patch)
    fake_models_stall = SimpleNamespace(generate_content_stream=_gen_stall)
    provider._client = SimpleNamespace(aio=SimpleNamespace(models=fake_models_stall))  # type: ignore[assignment]

    # Patch asyncio.wait_for threshold via monkeypatch-free small helper:
    # min clamp is 5s in gemini_provider, so simulate TimeoutError directly from stream iterator
    class _TimeoutStream:
        def __aiter__(self) -> _TimeoutStream:
            return self

        async def __anext__(self) -> Any:
            raise TimeoutError("chunk idle timeout")

    async def _gen_timeout(**_kwargs: Any) -> _TimeoutStream:
        return _TimeoutStream()

    provider._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=_gen_timeout))
    )  # type: ignore[assignment]

    with pytest.raises(ProviderRetryableError) as exc_to:
        async for _ in provider.stream_chat(
            messages=[ChatMessageInput(role="user", content="hello")],
            system_instruction="sys",
            config=LlmGenerationConfig(
                model_name="gemini-3.8-flash",
                chunk_idle_timeout_seconds=10.0,
            ),
        ):
            pass
    assert exc_to.value.status_code == 408


@pytest.mark.asyncio
async def test_router_midstream_drop_auto_continues_seamlessly_on_backup_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-key"),
    )
    router = ModelRouter(settings, redis=_FakeRedis())  # type: ignore[arg-type]

    r2 = _make_route("backup-route", "gemini-3.7-flash", priority=20)
    r1 = _make_route("primary-route", "gemini-3.8-flash", fallback_id=r2.id, priority=10)

    p1 = _PartialThenDropProvider(
        chunks=["Doanh thu tháng này đạt "],
        error=ProviderRetryableError("TCP reset mid-stream", status_code=503),
    )
    p2 = _PartialThenDropProvider(chunks=["12,5 tỷ đồng, tăng 14% so với tháng trước."])

    def _fake_build(route: AiModelRoute) -> BaseLlmProvider:
        return p1 if route.name == "primary-route" else p2

    monkeypatch.setattr(router, "build_provider", _fake_build)

    exec_state = RouteExecutionResult(route=r1)
    collected: list[str] = []
    async for chunk in router.stream_chat_with_fallback(
        db=None,
        primary_route=r1,
        candidates=[(r1, False), (r2, True)],
        messages=[ChatMessageInput(role="user", content="Báo cáo doanh thu tháng này")],
        system_instruction="sys",
        temperature=0.3,
        enable_web_search=False,
        execution_state=exec_state,
    ):
        if chunk.delta:
            collected.append(chunk.delta)

    full_answer = "".join(collected)
    assert full_answer == "Doanh thu tháng này đạt 12,5 tỷ đồng, tăng 14% so với tháng trước."
    assert exec_state.midstream_recovered is True
    assert exec_state.midstream_degraded is False
    assert exec_state.route.name == "backup-route"
    # Verify backup received partial text as assistant prefix so it continues cleanly!
    assert any(
        m.role == "assistant" and "Doanh thu tháng này đạt" in m.content
        for m in p2.received_messages
    )


@pytest.mark.asyncio
async def test_router_midstream_drop_gracefully_closes_if_no_backup_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_PROVIDER="mock",
        STORAGE_PROVIDER="local",
        GEMINI_API_KEY=SecretStr("test-key"),
    )
    router = ModelRouter(settings)
    r1 = _make_route("only-route", "gemini-3.8-flash")
    p1 = _PartialThenDropProvider(
        chunks=["Phân tích nhanh tồn kho WMS: "],
        error=ProviderRetryableError("503 stream aborted", status_code=503),
    )
    monkeypatch.setattr(router, "build_provider", lambda _r: p1)

    exec_state = RouteExecutionResult(route=r1)
    collected: list[str] = []
    async for chunk in router.stream_chat_with_fallback(
        db=None,
        primary_route=r1,
        candidates=[(r1, False)],
        messages=[ChatMessageInput(role="user", content="Kiểm tra tồn kho")],
        system_instruction="sys",
        temperature=0.3,
        enable_web_search=False,
        execution_state=exec_state,
    ):
        if chunk.delta:
            collected.append(chunk.delta)

    final_text = "".join(collected)
    assert final_text.startswith("Phân tích nhanh tồn kho WMS: ")
    assert "viết tiếp" in final_text
    assert exec_state.midstream_degraded is True


@pytest.mark.asyncio
async def test_swr_cache_singleflight_coalesces_50_concurrent_misses_and_serves_stale_on_db_outage() -> None:
    cache = EnterpriseToolSwrCache()
    fake_redis = _FakeRedis()
    key = cache.build_key(
        "wms_warehouse_stock",
        role_bucket="valuation",
        scope_parts={"kw": "", "focus": "fefo"},
    )

    db_calls = 0

    async def _slow_db_query() -> tuple[dict[str, Any], str]:
        nonlocal db_calls
        db_calls += 1
        await asyncio.sleep(0.05)
        return ({"total_qty": 320_000, "fefo_urgent": 39}, "14 kho khả dụng")

    # 1. Stampede test: 50 simultaneous requests hit ONE DB call!
    results = await asyncio.gather(
        *(
            cache.get_or_fetch(
                key,
                _slow_db_query,
                redis=fake_redis,  # type: ignore[arg-type]
                fresh_ttl_seconds=30,
                stale_ttl_seconds=600,
            )
            for _ in range(50)
        )
    )
    assert db_calls == 1
    statuses = [r.cache_status for r in results]
    assert statuses.count("miss") == 1
    assert statuses.count("hit_singleflight") == 49
    assert all(r.data["total_qty"] == 320_000 for r in results)

    # 2. Immediate fresh cache hit -> 0 extra DB calls
    fresh = await cache.get_or_fetch(
        key,
        _slow_db_query,
        redis=fake_redis,  # type: ignore[arg-type]
        fresh_ttl_seconds=30,
        stale_ttl_seconds=600,
    )
    assert fresh.cache_status == "hit_fresh"
    assert db_calls == 1

    # 3. Simulate fresh TTL expired + Postgres outage -> serves verified stale snapshot instead of error!
    raw_entry = json.loads(fake_redis._store[key][0])
    raw_entry["cached_at"] = time.time() - 120  # 2 minutes old (past 30s fresh, within 600s stale)
    fake_redis._store[key] = (json.dumps(raw_entry), time.time() + 480)
    cache._mem_cache[key] = raw_entry

    async def _failing_db_query() -> tuple[dict[str, Any], str]:
        raise ExternalDbUnavailableError("WMS pool_timeout")

    stale = await cache.get_or_fetch(
        key,
        _failing_db_query,
        redis=fake_redis,  # type: ignore[arg-type]
        fresh_ttl_seconds=30,
        stale_ttl_seconds=600,
    )
    assert stale.cache_status == "hit_stale_fallback"
    assert stale.data["total_qty"] == 320_000
    assert "_cache_fallback_notice" in stale.data
    assert "bản lưu" in stale.summary


def test_rbac_cache_buckets_isolate_sensitive_roles() -> None:
    assert _tool_cache_role_bucket("wms_warehouse_stock", "ceo") == "valuation"
    assert _tool_cache_role_bucket("wms_warehouse_stock", "finance") == "valuation"
    assert _tool_cache_role_bucket("wms_warehouse_stock", "sales") == "standard"
    assert _tool_cache_role_bucket("wms_warehouse_stock", "operations") == "standard"
    assert _tool_cache_role_bucket("office_org_and_approvals", "hr") == "approvals"
    assert _tool_cache_role_bucket("office_org_and_approvals", "intern") == "public"


@pytest.mark.asyncio
async def test_grpc_auth_fast_retry_and_stale_grace_cache_fallback() -> None:
    # 1. CoreAuthGrpcClient retries once on transient UNAVAILABLE and succeeds
    class _FakeRpcError(grpc.aio.AioRpcError):
        def __init__(self, code: grpc.StatusCode) -> None:
            self._c = code

        def code(self) -> grpc.StatusCode:
            return self._c

        def details(self) -> str:
            return "transient blip"

    calls = 0

    class _FlakyStub:
        async def VerifyToken(self, _req: Any, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise _FakeRpcError(grpc.StatusCode.UNAVAILABLE)
            return SimpleNamespace(valid=True, userId="u-101", name="Tri", role="ceo")

    client = CoreAuthGrpcClient.__new__(CoreAuthGrpcClient)
    client._stub = _FlakyStub()  # type: ignore[assignment]
    client._timeout_seconds = 2.0
    client._retry_count = 1
    ident = await client.verify_token("jwt-valid-token")
    assert ident is not None
    assert ident.user_id == "u-101"
    assert calls == 2

    # 2. If gRPC stays down after fresh cache expires, get_current_principal uses grace cache!
    fake_redis = _FakeRedis()
    token = "jwt-grace-token"
    await _set_cached_identity(
        fake_redis,  # type: ignore[arg-type]
        token,
        CoreUserIdentity(user_id="u-202", name="Sep Trung", raw_role="ceo"),
        ttl_seconds=1,
        grace_ttl_seconds=300,
    )
    # Expire primary key while keeping grace key alive
    for k in list(fake_redis._store.keys()):
        if k.startswith("ai:auth:tok:"):
            fake_redis._store.pop(k)

    class _DownVerifier:
        async def verify_token(self, _tok: str) -> CoreUserIdentity | None:
            raise AuthServiceTransientError("Hub gRPC down")

    settings = Settings(
        ENVIRONMENT="dev",
        AUTH_PROVIDER="grpc",
        STORAGE_PROVIDER="local",
        AUTH_CACHE_TTL_SECONDS=60,
        AUTH_STALE_GRACE_TTL_SECONDS=300,
    )
    req = SimpleNamespace(
        headers={"authorization": f"Bearer {token}"},
        cookies={},
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=settings,
                redis=fake_redis,
                auth_verifier=_DownVerifier(),
            )
        ),
        state=SimpleNamespace(),
    )
    principal = await get_current_principal(req)  # type: ignore[arg-type]
    assert principal.user_id == "u-202"
    assert principal.canonical_role == "ceo"

    # 3. Genuine revoked token (verify_token returns None) MUST reject 401 & wipe grace cache!
    class _RevokedVerifier:
        async def verify_token(self, _tok: str) -> CoreUserIdentity | None:
            return None

    req.app.state.auth_verifier = _RevokedVerifier()
    with pytest.raises(ApiError) as exc_401:
        await get_current_principal(req)  # type: ignore[arg-type]
    assert exc_401.value.status_code == 401
    assert await _get_cached_identity(fake_redis, token, prefix="ai:auth:grace:") is None  # type: ignore[arg-type]


def test_friendly_stream_error_payload_hides_raw_internals_in_prod() -> None:
    prod_err = _friendly_stream_error_payload(
        code="ERR_AI_INTERNAL",
        user_message="Picare AI vừa gặp trục trặc nhỏ. Bạn bấm thử lại nhé.",
        exc=RuntimeError("psycopg2://secret-host:5432/db connection refused"),
        is_production=True,
        retryable=True,
    )
    assert prod_err["retryable"] is True
    assert "secret-host" not in prod_err["message"]
    assert "debug_detail" not in prod_err

    dev_err = _friendly_stream_error_payload(
        code="ERR_AI_INTERNAL",
        user_message="Picare AI vừa gặp trục trặc nhỏ. Bạn bấm thử lại nhé.",
        exc=RuntimeError("sample trace"),
        is_production=False,
        retryable=True,
    )
    assert "sample trace" not in dev_err["message"]
    assert dev_err["debug_detail"] == "sample trace"
