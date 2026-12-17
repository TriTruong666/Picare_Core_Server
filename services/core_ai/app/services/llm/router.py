from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.telemetry import get_logger
from app.models.bot import AiModelRoute
from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderAllModelsExhaustedError,
    ProviderFatalError,
    ProviderRetryableError,
    ToolExecutor,
)
from app.services.llm.decision_router import GeminiDecisionService
from app.services.llm.gemini_provider import GeminiProvider
from app.services.llm.openai_provider import OpenAiCompatProvider

logger = get_logger("core_ai.llm.router")

_ONE_MILLION = Decimal("1000000")
_QUOTA_COOLDOWN_SECONDS = 60
_COOLDOWN_KEY_PREFIX = "ai:llm:cooldown:"

# Process-wide, event-loop-scoped LLM provider pool so GeminiProvider / OpenAiCompatProvider
# reuse persistent HTTP/2 TLS connection pools across all concurrent requests.
_PROVIDER_POOL: dict[tuple[int, str, str, bool, str], BaseLlmProvider] = {}
_MAX_PROVIDER_POOL_SIZE = 32


def clear_provider_pool() -> None:
    """Reset pooled LLM providers (primarily for isolated tests)."""
    _PROVIDER_POOL.clear()


def _current_loop_id() -> int:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return 0


def calculate_cost_usd(route: AiModelRoute, usage: LlmUsage) -> Decimal:
    """Compute exact USD cost from token usage and route pricing (including thought tokens)."""
    non_cached_input = max(0, usage.input_tokens - usage.cached_tokens)
    input_cost = (Decimal(non_cached_input) / _ONE_MILLION) * route.price_input_per_1m
    cached_cost = (Decimal(usage.cached_tokens) / _ONE_MILLION) * route.price_cached_per_1m
    billable_output = usage.output_tokens + max(0, usage.thought_tokens)
    output_cost = (Decimal(billable_output) / _ONE_MILLION) * route.price_output_per_1m
    return (input_cost + cached_cost + output_cost).quantize(Decimal("0.000001"))


@dataclass
class RouteAttemptRecord:
    route_name: str
    model_name: str
    provider: str
    status: str  # "success" | "quota_exhausted" | "retryable_error" | "fatal_error"
    error: str | None = None


@dataclass
class RouteExecutionResult:
    route: AiModelRoute
    used_fallback: bool = False
    attempted_routes: list[RouteAttemptRecord] = field(default_factory=list)
    midstream_recovered: bool = False
    midstream_degraded: bool = False


class ModelRouter:
    """Unified LLM router with residency guard, pooled clients, multi-hop fallback & mid-stream recovery."""

    def __init__(self, settings: Settings, redis: Redis | None = None) -> None:
        self._settings = settings
        self._redis = redis

    def build_provider(self, route: AiModelRoute) -> BaseLlmProvider:
        secret = self._settings.resolve_secret(route.secret_env_key)
        secret_digest = hashlib.sha256((secret or "").encode("utf-8")).hexdigest()[:16]
        loop_id = _current_loop_id()

        if route.provider == "google_genai":
            if not secret:
                raise ProviderFatalError(
                    f"Thiếu biến môi trường `{route.secret_env_key}` cho route `{route.name}`."
                )
            pool_key = (
                loop_id,
                "google_genai",
                "",
                bool(self._settings.GEMINI_USE_VERTEXAI),
                secret_digest,
            )
            cached = _PROVIDER_POOL.get(pool_key)
            if cached is not None:
                return cached
            if len(_PROVIDER_POOL) >= _MAX_PROVIDER_POOL_SIZE:
                _PROVIDER_POOL.clear()
            provider: BaseLlmProvider = GeminiProvider(
                api_key=secret,
                use_vertexai=self._settings.GEMINI_USE_VERTEXAI,
            )
            _PROVIDER_POOL[pool_key] = provider
            return provider

        if route.provider in {"openai_compat", "vllm", "ollama"}:
            if not route.base_url:
                raise ProviderFatalError(f"Route `{route.name}` chưa cấu hình `base_url`.")
            base_url = route.base_url.strip()
            pool_key = (loop_id, route.provider, base_url, False, secret_digest)
            cached = _PROVIDER_POOL.get(pool_key)
            if cached is not None:
                return cached
            if len(_PROVIDER_POOL) >= _MAX_PROVIDER_POOL_SIZE:
                _PROVIDER_POOL.clear()
            provider = OpenAiCompatProvider(
                base_url=base_url,
                api_key=secret or "not-needed",
            )
            _PROVIDER_POOL[pool_key] = provider
            return provider

        raise ProviderFatalError(f"Provider `{route.provider}` không hỗ trợ chat streaming.")

    async def resolve_route(
        self,
        db: AsyncSession,
        *,
        route_id: uuid.UUID | None = None,
        route_name: str | None = None,
    ) -> AiModelRoute:
        route: AiModelRoute | None = None
        if route_name:
            route = (
                await db.execute(
                    select(AiModelRoute).where(
                        AiModelRoute.name == route_name,
                        AiModelRoute.capability == "chat",
                    )
                )
            ).scalar_one_or_none()
        elif route_id:
            route = await db.get(AiModelRoute, route_id)

        if route is None or not route.is_active:
            raise ProviderFatalError("Không tìm thấy model route đang hoạt động cho trợ lý này.")
        return route

    def _route_is_usable(self, route: AiModelRoute, *, require_local_only: bool) -> bool:
        if not route.is_active or route.capability != "chat":
            return False
        if require_local_only and route.residency_policy != "local_only":
            return False
        if route.provider == "google_genai":
            return bool(self._settings.resolve_secret(route.secret_env_key))
        if route.provider in {"openai_compat", "vllm", "ollama"}:
            if not route.base_url:
                return False
            if route.secret_env_key and route.residency_policy != "local_only":
                return bool(self._settings.resolve_secret(route.secret_env_key))
            return True
        return False

    async def _get_cooling_route_names(self, routes: list[AiModelRoute]) -> set[str]:
        if self._redis is None or not routes:
            return set()
        keys = [f"{_COOLDOWN_KEY_PREFIX}{r.name}" for r in routes]
        try:
            values = await self._redis.mget(keys)
            return {
                route.name
                for route, val in zip(routes, values, strict=True)
                if val is not None
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("llm_cooldown_read_failed", error=str(exc))
            return set()

    async def _mark_route_cooldown(self, route: AiModelRoute, reason: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(
                f"{_COOLDOWN_KEY_PREFIX}{route.name}",
                reason[:160],
                ex=_QUOTA_COOLDOWN_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("llm_cooldown_write_failed", route=route.name, error=str(exc))

    async def build_fallback_candidates(
        self,
        db: AsyncSession,
        *,
        primary_route: AiModelRoute,
        require_local_only: bool = False,
    ) -> list[tuple[AiModelRoute, bool]]:
        """Build exhaustive, cycle-safe candidate chain across all active chat routes."""
        rows = (
            await db.execute(
                select(AiModelRoute).where(
                    AiModelRoute.capability == "chat",
                    AiModelRoute.is_active.is_(True),
                )
            )
        ).scalars().all()

        routes_by_id: dict[uuid.UUID, AiModelRoute] = {r.id: r for r in rows}
        if primary_route.id not in routes_by_id:
            routes_by_id[primary_route.id] = primary_route

        ordered: list[AiModelRoute] = []
        visited: set[uuid.UUID] = set()

        # 1. Walk explicit fallback_route_id chain starting from primary_route (cycle-safe)
        curr: AiModelRoute | None = primary_route
        while curr is not None and curr.id not in visited:
            visited.add(curr.id)
            if curr.id == primary_route.id or self._route_is_usable(
                curr, require_local_only=require_local_only
            ):
                ordered.append(curr)
            next_id = curr.fallback_route_id
            curr = routes_by_id.get(next_id) if next_id is not None else None

        # 2. Append any remaining active usable chat routes ordered by configured priority
        remaining = [
            r
            for r in rows
            if r.id not in visited
            and self._route_is_usable(r, require_local_only=require_local_only)
        ]
        remaining.sort(
            key=lambda r: (
                int((r.default_params or {}).get("priority", 999)),
                r.name,
            )
        )
        ordered.extend(remaining)

        # 3. Deprioritize routes currently cooling down from 429 quota exhaustion
        #    (keep them at the tail as last-resort attempts in case every route is cooling down)
        cooling_names = await self._get_cooling_route_names(ordered)
        if cooling_names:
            fresh = [r for r in ordered if r.name not in cooling_names]
            cooling = [r for r in ordered if r.name in cooling_names]
            ordered = fresh + cooling

        return [(r, r.id != primary_route.id) for r in ordered]

    def build_generation_config(
        self,
        route: AiModelRoute,
        *,
        temperature: float,
        enable_web_search: bool,
        thinking_level_override: str | None = None,
        thinking_budget_override: int | None = None,
        include_thoughts: bool = False,
        function_declarations: tuple[dict[str, Any], ...] = (),
        tool_executor: ToolExecutor | None = None,
        max_tool_rounds: int = 4,
    ) -> LlmGenerationConfig:
        params = dict(route.default_params or {})
        supports_thinking = bool(params.get("supports_thinking", True))
        supports_web_search = bool(params.get("supports_web_search", True))

        if supports_thinking:
            raw_level = thinking_level_override or params.get("thinking_level")
            cleaned_level = str(raw_level).strip().upper() if raw_level else ""
            thinking_level = (
                None if cleaned_level in {"", "AUTO", "NONE", "OFF"} else cleaned_level
            )
            thinking_budget = (
                thinking_budget_override
                if thinking_budget_override is not None
                else params.get("thinking_budget")
            )
            effective_include_thoughts = (
                include_thoughts
                and cleaned_level not in {"NONE", "OFF"}
                and route.provider == "google_genai"
            )
        else:
            thinking_level = None
            thinking_budget = None
            effective_include_thoughts = False

        timeout_s = float(params.get("timeout_s", 60.0))
        chunk_idle_s = float(
            params.get("chunk_idle_timeout_s", self._settings.LLM_CHUNK_IDLE_TIMEOUT_SECONDS)
        )

        return LlmGenerationConfig(
            model_name=route.model_name,
            temperature=temperature,
            max_output_tokens=min(route.max_output_tokens, 8192),
            thinking_level=str(thinking_level) if thinking_level else None,
            thinking_budget=int(thinking_budget) if thinking_budget is not None else None,
            include_thoughts=effective_include_thoughts,
            enable_web_search=(
                enable_web_search
                and supports_web_search
                and route.provider == "google_genai"
            ),
            timeout_seconds=timeout_s,
            chunk_idle_timeout_seconds=chunk_idle_s,
            function_declarations=(
                function_declarations if route.provider == "google_genai" else ()
            ),
            tool_executor=tool_executor if route.provider == "google_genai" else None,
            max_tool_rounds=max_tool_rounds,
        )

    async def stream_chat_with_fallback(
        self,
        db: AsyncSession | None = None,
        *,
        primary_route: AiModelRoute,
        messages: list[ChatMessageInput],
        system_instruction: str,
        temperature: float,
        enable_web_search: bool,
        require_local_only: bool = False,
        thinking_level_override: str | None = None,
        thinking_budget_override: int | None = None,
        include_thoughts: bool = False,
        execution_state: RouteExecutionResult | None = None,
        candidates: list[tuple[AiModelRoute, bool]] | None = None,
        function_declarations: tuple[dict[str, Any], ...] = (),
        tool_executor: ToolExecutor | None = None,
        max_tool_rounds: int = 4,
    ) -> AsyncIterator[LlmStreamChunk]:
        if require_local_only and primary_route.residency_policy != "local_only":
            raise ProviderFatalError(
                "Tài liệu local_only không được phép chuyển ra model Cloud."
            )

        if candidates is None:
            if db is None:
                candidates = [(primary_route, False)]
            else:
                candidates = await self.build_fallback_candidates(
                    db,
                    primary_route=primary_route,
                    require_local_only=require_local_only,
                )

        last_error: Exception | None = None
        last_failed_route: AiModelRoute | None = None
        last_failed_quota = False
        attempted_model_names: list[str] = []
        emitted_parts: list[str] = []
        active_messages: list[ChatMessageInput] = list(messages)
        midstream_continuation_attempted = False

        for idx, (route, is_fallback) in enumerate(candidates):
            try:
                provider = self.build_provider(route)
            except ProviderFatalError as exc:
                last_error = exc
                if execution_state is not None:
                    execution_state.attempted_routes.append(
                        RouteAttemptRecord(
                            route_name=route.name,
                            model_name=route.model_name,
                            provider=route.provider,
                            status="fatal_error",
                            error=str(exc)[:180],
                        )
                    )
                if idx + 1 < len(candidates):
                    logger.warning(
                        "llm_route_unusable_skipping",
                        route=route.name,
                        next_route=candidates[idx + 1][0].name,
                        error=str(exc),
                    )
                    continue
                raise

            gen_config = self.build_generation_config(
                route,
                temperature=temperature,
                enable_web_search=enable_web_search,
                thinking_level_override=thinking_level_override,
                thinking_budget_override=thinking_budget_override,
                include_thoughts=include_thoughts and not midstream_continuation_attempted,
                function_declarations=(
                    () if midstream_continuation_attempted else function_declarations
                ),
                tool_executor=None if midstream_continuation_attempted else tool_executor,
                max_tool_rounds=max_tool_rounds,
            )
            if execution_state is not None:
                execution_state.route = route
                execution_state.used_fallback = is_fallback or idx > 0

            attempted_model_names.append(route.model_name)

            # Notify caller calmly when switching to a backup model after a failure or cooldown skip
            if idx > 0 and last_failed_route is not None and not midstream_continuation_attempted:
                reason_vi = (
                    "tạm hết lượt gọi (quota)"
                    if last_failed_quota
                    else "tạm quá tải hoặc gián đoạn"
                )
                yield LlmStreamChunk(
                    fallback_notice=(
                        f"Model {last_failed_route.model_name} {reason_vi} · "
                        f"Đang tự động chuyển sang model dự phòng {route.model_name} "
                        f"({idx + 1}/{len(candidates)})..."
                    )
                )
            elif idx == 0 and is_fallback:
                yield LlmStreamChunk(
                    fallback_notice=(
                        f"Model chính {primary_route.model_name} đang trong thời gian chờ hồi "
                        f"hạn mức · Đang dùng model dự phòng {route.model_name}..."
                    )
                )

            try:
                async for chunk in provider.stream_chat(
                    messages=active_messages,
                    system_instruction=system_instruction,
                    config=gen_config,
                ):
                    if chunk.delta:
                        emitted_parts.append(chunk.delta)
                    yield chunk

                if execution_state is not None:
                    execution_state.attempted_routes.append(
                        RouteAttemptRecord(
                            route_name=route.name,
                            model_name=route.model_name,
                            provider=route.provider,
                            status="success",
                        )
                    )
                    if midstream_continuation_attempted:
                        execution_state.midstream_recovered = True
                return
            except ProviderRetryableError as exc:
                last_error = exc
                last_failed_route = route
                last_failed_quota = exc.is_quota_exhausted

                if execution_state is not None:
                    execution_state.attempted_routes.append(
                        RouteAttemptRecord(
                            route_name=route.name,
                            model_name=route.model_name,
                            provider=route.provider,
                            status="quota_exhausted"
                            if exc.is_quota_exhausted
                            else "retryable_error",
                            error=str(exc)[:180],
                        )
                    )

                if exc.is_quota_exhausted:
                    await self._mark_route_cooldown(route, str(exc))

                has_next = idx + 1 < len(candidates)
                partial_text = "".join(emitted_parts)

                # If partial text was ALREADY streamed to the user, NEVER blow up with an error!
                # Either seamlessly continue on the next backup model, or close gracefully.
                if partial_text:
                    if has_next and not midstream_continuation_attempted:
                        midstream_continuation_attempted = True
                        active_messages = [
                            *messages,
                            ChatMessageInput(role="assistant", content=partial_text),
                            ChatMessageInput(
                                role="user",
                                content=(
                                    "Kết nối vừa bị ngắt giữa chừng. Hãy viết nối tiếp tự nhiên "
                                    "ngay sau ký tự cuối cùng của đoạn trả lời trên để hoàn thiện "
                                    "nội dung. KHÔNG lặp lại phần đã viết và KHÔNG mở đầu bằng "
                                    "lời xin lỗi."
                                ),
                            ),
                        ]
                        logger.warning(
                            "llm_midstream_drop_attempting_continuation",
                            failed_route=route.name,
                            next_route=candidates[idx + 1][0].name,
                            partial_chars=len(partial_text),
                            error=str(exc)[:180],
                        )
                        continue

                    logger.warning(
                        "llm_midstream_drop_graceful_close",
                        failed_route=route.name,
                        partial_chars=len(partial_text),
                        error=str(exc)[:180],
                    )
                    if execution_state is not None:
                        execution_state.midstream_degraded = True
                    yield LlmStreamChunk(
                        delta=(
                            "\n\n*(Kết nối AI tạm gián đoạn nhẹ ở đoạn cuối — bạn có thể nhắn "
                            "«viết tiếp» để mình bổ sung nốt phần còn lại nhé.)*"
                        )
                    )
                    return

                if not has_next:
                    raise ProviderAllModelsExhaustedError(
                        (
                            f"Tất cả {len(attempted_model_names)} model AI khả dụng đều đang tạm "
                            "bận hoặc gián đoạn. Bạn vui lòng thử lại sau ít giây nhé."
                        ),
                        attempted_models=attempted_model_names,
                    ) from exc

                logger.warning(
                    "llm_route_failed_switching_backup",
                    failed_route=route.name,
                    next_route=candidates[idx + 1][0].name,
                    attempt=idx + 1,
                    total_candidates=len(candidates),
                    is_quota_exhausted=exc.is_quota_exhausted,
                    status_code=exc.status_code,
                    error=str(exc)[:200],
                )

        if last_error is not None:
            raise last_error

    async def health_check_route(self, route: AiModelRoute) -> HealthCheckResult:
        params = dict(route.default_params or {})

        if route.capability == "decision":
            return await GeminiDecisionService(self._settings).health_check(route.model_name)

        if route.provider == "google_genai":
            secret = self._settings.resolve_secret(route.secret_env_key)
            if not secret:
                return HealthCheckResult(
                    ok=False,
                    latency_ms=0,
                    model_name=route.model_name,
                    provider=route.provider,
                    detail=(
                        f"Thiếu biến môi trường `{route.secret_env_key}` "
                        f"cho route `{route.name}`."
                    ),
                )
            gemini = GeminiProvider(
                api_key=secret,
                use_vertexai=self._settings.GEMINI_USE_VERTEXAI,
            )
            return await gemini.health_check(
                route.model_name,
                default_params=params,
                capability=route.capability,
            )

        if route.capability == "rerank" or route.provider in {"jina", "cohere", "local_reranker"}:
            secret = self._settings.resolve_secret(route.secret_env_key)
            if route.provider in {"jina", "cohere"} and not secret:
                return HealthCheckResult(
                    ok=False,
                    latency_ms=0,
                    model_name=route.model_name,
                    provider=route.provider,
                    detail=(
                        f"Chưa cấu hình biến môi trường `{route.secret_env_key}` "
                        "(hệ thống đang dùng RRF hybrid mặc định không cần Reranker cloud)."
                    ),
                )
            if route.provider == "jina" and secret:
                t0 = time.perf_counter()
                url = route.base_url or "https://api.jina.ai/v1/rerank"
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        resp = await client.post(
                            url,
                            headers={"Authorization": f"Bearer {secret}"},
                            json={
                                "model": route.model_name,
                                "query": "picare health check",
                                "documents": ["picare vietnam"],
                                "top_n": 1,
                            },
                        )
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        if resp.status_code == 200:
                            return HealthCheckResult(
                                ok=True,
                                latency_ms=latency_ms,
                                model_name=route.model_name,
                                provider=route.provider,
                                detail="OK · Jina Rerank API sẵn sàng",
                            )
                        return HealthCheckResult(
                            ok=False,
                            latency_ms=latency_ms,
                            model_name=route.model_name,
                            provider=route.provider,
                            detail=f"HTTP {resp.status_code}: {resp.text[:160]}",
                        )
                except Exception as exc:  # noqa: BLE001
                    return HealthCheckResult(
                        ok=False,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                        model_name=route.model_name,
                        provider=route.provider,
                        detail=str(exc)[:200],
                    )
            return HealthCheckResult(
                ok=False,
                latency_ms=0,
                model_name=route.model_name,
                provider=route.provider,
                detail="Chưa cấu hình endpoint kiểm tra cho reranker này.",
            )

        try:
            provider = self.build_provider(route)
        except ProviderFatalError as exc:
            return HealthCheckResult(
                ok=False,
                latency_ms=0,
                model_name=route.model_name,
                provider=route.provider,
                detail=str(exc),
            )
        if isinstance(provider, OpenAiCompatProvider):
            return await provider.health_check(
                route.model_name,
                default_params=params,
                capability=route.capability,
            )
        return await provider.health_check(route.model_name)
