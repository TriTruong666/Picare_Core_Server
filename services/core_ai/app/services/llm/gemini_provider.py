from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.core.telemetry import get_logger
from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    GroundingSource,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderFatalError,
    ProviderRetryableError,
)

logger = get_logger("core_ai.llm.gemini")

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_QUOTA_ERROR_MARKERS = (
    "resource_exhausted",
    "quota",
    "rate limit",
    "rate_limit",
    "too many requests",
    "exceeded your current quota",
)
_FEATURE_UNSUPPORTED_MARKERS = (
    "google_search",
    "search grounding",
    "thinking",
    "tools are not supported",
    "tool use is not supported",
)
_TRANSIENT_NETWORK_MARKERS = (
    "connection reset",
    "broken pipe",
    "eof occurred",
    "remoteprotocol",
    "server disconnected",
    "temporarily unavailable",
    "timed out",
    "deadline exceeded",
    "read error",
    "connect error",
    "network is unreachable",
    "incomplete chunked read",
    "stream closed",
    "502",
    "503",
    "504",
)


def _is_gemma_model(model_name: str) -> bool:
    return model_name.strip().lower().startswith("gemma")


def _is_pro_model(model_name: str) -> bool:
    return "pro" in model_name.strip().lower()


def _is_minimal_thinking_unsupported(model_name: str) -> bool:
    """Models where Google GenAI API rejects ThinkingLevel.MINIMAL (require LOW/MEDIUM/HIGH)."""
    lowered = model_name.strip().lower()
    if _is_pro_model(lowered):
        return True
    return any(
        marker in lowered
        for marker in (
            "gemini-3.7",
            "gemini-3.8",
            "gemini-3.9",
            "gemini-4",
            "gemini-flash-latest",
        )
    )


def _to_genai_contents(messages: list[ChatMessageInput]) -> list[types.Content]:
    contents: list[types.Content] = []
    for msg in messages:
        role = "model" if msg.role == "assistant" else "user"
        parts: list[types.Part] = []
        for img in msg.images:
            if img.data:
                parts.append(types.Part.from_bytes(data=img.data, mime_type=img.mime_type))
        parts.append(types.Part.from_text(text=msg.content))
        contents.append(types.Content(role=role, parts=parts))
    return contents


def _build_thinking_config(config: LlmGenerationConfig) -> types.ThinkingConfig | None:
    if _is_gemma_model(config.model_name):
        return None
    want_thoughts = bool(config.include_thoughts)
    if config.thinking_level:
        level_str = config.thinking_level.strip().upper()
        if level_str in {"NONE", "OFF"}:
            return None
        if level_str == "AUTO":
            return types.ThinkingConfig(include_thoughts=True) if want_thoughts else None
        # Pro & newer Gemini 3.7+/3.8+/flash-latest reject MINIMAL (require at least LOW)
        if level_str == "MINIMAL" and _is_minimal_thinking_unsupported(config.model_name):
            level_str = "LOW"
        try:
            level_enum = types.ThinkingLevel(level_str)
            return types.ThinkingConfig(
                thinking_level=level_enum,
                include_thoughts=True if want_thoughts else None,
            )
        except ValueError:
            logger.warning("invalid_thinking_level_ignored", level=config.thinking_level)
    if config.thinking_budget is not None:
        return types.ThinkingConfig(
            thinking_budget=int(config.thinking_budget),
            include_thoughts=True if want_thoughts else None,
        )
    if want_thoughts:
        return types.ThinkingConfig(include_thoughts=True)
    return None


def _extract_grounding(candidate: Any) -> tuple[list[GroundingSource], list[str]]:
    sources: list[GroundingSource] = []
    queries: list[str] = []
    gm = getattr(candidate, "grounding_metadata", None)
    if gm is None:
        return sources, queries

    raw_queries = getattr(gm, "web_search_queries", None) or []
    for q in raw_queries:
        cleaned = str(q).strip()
        if cleaned and cleaned not in queries:
            queries.append(cleaned)

    raw_chunks = getattr(gm, "grounding_chunks", None) or []
    for chunk in raw_chunks:
        web = getattr(chunk, "web", None)
        if web is None:
            continue
        uri = (getattr(web, "uri", None) or "").strip()
        title = (getattr(web, "title", None) or "").strip() or uri
        if uri:
            sources.append(GroundingSource(title=title, url=uri))

    return sources, queries


class GeminiProvider(BaseLlmProvider):
    """Official Google GenAI async provider supporting Gemini 3.5+ & Google Search Grounding."""

    def __init__(self, *, api_key: str, use_vertexai: bool = False) -> None:
        if not api_key.strip():
            raise ProviderFatalError("Thiếu GEMINI_API_KEY / GOOGLE_GEMINI_API_KEY.")
        http_opts = types.HttpOptions(
            async_client_args={
                "limits": httpx.Limits(
                    max_connections=200,
                    max_keepalive_connections=60,
                    keepalive_expiry=45.0,
                ),
            }
        )
        self._client = genai.Client(
            api_key=api_key.strip(),
            vertexai=use_vertexai,
            http_options=http_opts,
        )

    async def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        is_gemma = _is_gemma_model(config.model_name)
        tools: list[types.Tool] | None = None
        if config.enable_web_search and not is_gemma:
            tools = [types.Tool(google_search=types.GoogleSearch())]

        thinking_cfg = None if is_gemma else _build_thinking_config(config)

        gen_config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
            thinking_config=thinking_cfg,
            tools=tools,
        )

        contents: Any = _to_genai_contents(messages)

        try:
            try:
                stream = await asyncio.wait_for(
                    self._client.aio.models.generate_content_stream(
                        model=config.model_name,
                        contents=contents,
                        config=gen_config,
                    ),
                    timeout=config.timeout_seconds,
                )
            except genai_errors.APIError as exc:
                status_code = getattr(exc, "code", None)
                lowered_err = str(exc).lower()
                if (
                    status_code == 400
                    and (tools is not None or thinking_cfg is not None)
                    and any(marker in lowered_err for marker in _FEATURE_UNSUPPORTED_MARKERS)
                ):
                    if "thinking level minimal" in lowered_err:
                        logger.warning(
                            "gemini_retrying_with_low_thinking",
                            model=config.model_name,
                            error=str(exc)[:180],
                        )
                        retry_cfg = types.GenerateContentConfig(
                            system_instruction=system_instruction or None,
                            temperature=config.temperature,
                            max_output_tokens=config.max_output_tokens,
                            thinking_config=types.ThinkingConfig(
                                thinking_level=types.ThinkingLevel.LOW,
                                include_thoughts=True if config.include_thoughts else None,
                            ),
                            tools=tools,
                        )
                    else:
                        logger.warning(
                            "gemini_retrying_without_optional_features",
                            model=config.model_name,
                            error=str(exc)[:180],
                        )
                        retry_cfg = types.GenerateContentConfig(
                            system_instruction=system_instruction or None,
                            temperature=config.temperature,
                            max_output_tokens=config.max_output_tokens,
                        )
                    stream = await asyncio.wait_for(
                        self._client.aio.models.generate_content_stream(
                            model=config.model_name,
                            contents=contents,
                            config=retry_cfg,
                        ),
                        timeout=config.timeout_seconds,
                    )
                else:
                    raise

            chunk_idle_timeout = max(5.0, float(config.chunk_idle_timeout_seconds or 25.0))
            stream_iter = stream.__aiter__()
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        stream_iter.__anext__(),
                        timeout=chunk_idle_timeout,
                    )
                except StopAsyncIteration:
                    break

                delta_parts: list[str] = []
                thought_parts: list[str] = []
                is_thinking_chunk = False
                finish_reason: str | None = None
                grounding_sources: list[GroundingSource] = []
                search_queries: list[str] = []

                candidates = getattr(chunk, "candidates", None) or []
                if candidates:
                    cand = candidates[0]
                    content = getattr(cand, "content", None)
                    parts = getattr(content, "parts", None) if content else None
                    if parts:
                        for part in parts:
                            text = getattr(part, "text", None)
                            if getattr(part, "thought", False):
                                is_thinking_chunk = True
                                if text:
                                    thought_parts.append(text)
                            elif text:
                                delta_parts.append(text)
                    raw_finish = getattr(cand, "finish_reason", None)
                    if raw_finish is not None:
                        finish_reason = str(raw_finish)
                    grounding_sources, search_queries = _extract_grounding(cand)

                usage: LlmUsage | None = None
                usage_meta = getattr(chunk, "usage_metadata", None)
                if usage_meta is not None:
                    usage = LlmUsage(
                        input_tokens=int(getattr(usage_meta, "prompt_token_count", 0) or 0),
                        output_tokens=int(getattr(usage_meta, "candidates_token_count", 0) or 0),
                        cached_tokens=int(
                            getattr(usage_meta, "cached_content_token_count", 0) or 0
                        ),
                        thought_tokens=int(getattr(usage_meta, "thoughts_token_count", 0) or 0),
                    )

                if (
                    delta_parts
                    or thought_parts
                    or is_thinking_chunk
                    or usage
                    or finish_reason
                    or grounding_sources
                    or search_queries
                ):
                    yield LlmStreamChunk(
                        delta="".join(delta_parts),
                        thought_delta="".join(thought_parts),
                        is_thinking=is_thinking_chunk,
                        usage=usage,
                        finish_reason=finish_reason,
                        grounding_sources=grounding_sources,
                        search_queries=search_queries,
                    )
        except TimeoutError as exc:
            raise ProviderRetryableError(
                f"Gemini stream quá thời gian chờ ({config.chunk_idle_timeout_seconds}s).",
                status_code=408,
                is_quota_exhausted=False,
            ) from exc
        except (httpx.HTTPError, ConnectionError, OSError) as exc:
            raise ProviderRetryableError(
                f"Kết nối tới Gemini tạm gián đoạn: {exc}",
                status_code=503,
                is_quota_exhausted=False,
            ) from exc
        except genai_errors.APIError as exc:
            status_code = getattr(exc, "code", None)
            msg = f"Gemini API error ({status_code}): {exc}"
            lowered_msg = msg.lower()
            is_quota = status_code == 429 or any(
                marker in lowered_msg for marker in _QUOTA_ERROR_MARKERS
            )
            is_overloaded = (
                status_code in _RETRYABLE_STATUS_CODES
                or "overloaded" in lowered_msg
                or "unavailable" in lowered_msg
            )
            is_model_unavailable = status_code == 404
            if is_quota or is_overloaded or is_model_unavailable:
                raise ProviderRetryableError(
                    msg,
                    status_code=status_code,
                    is_quota_exhausted=is_quota or is_model_unavailable,
                ) from exc
            raise ProviderFatalError(msg) from exc
        except Exception as exc:  # noqa: BLE001
            lowered_err = str(exc).lower()
            if any(marker in lowered_err for marker in _TRANSIENT_NETWORK_MARKERS):
                raise ProviderRetryableError(
                    f"Lỗi truyền tải tạm thời từ Gemini: {exc}",
                    status_code=503,
                    is_quota_exhausted=False,
                ) from exc
            raise ProviderFatalError(f"Lỗi không xác định khi gọi Gemini: {exc}") from exc

    async def health_check(
        self,
        model_name: str,
        *,
        default_params: dict[str, Any] | None = None,
        capability: str = "chat",
    ) -> HealthCheckResult:
        t0 = time.perf_counter()
        params = dict(default_params or {})
        try:
            # Embedding models must be pinged with embed_content (NOT generate_content!)
            if capability == "embedding":
                dim = int(params.get("output_dimensionality", 1536) or 1536)
                emb_resp = await asyncio.wait_for(
                    self._client.aio.models.embed_content(
                        model=model_name,
                        contents="Picare health check",
                        config=types.EmbedContentConfig(output_dimensionality=dim),
                    ),
                    timeout=15.0,
                )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                embeddings = getattr(emb_resp, "embeddings", None) or []
                vec_len = len(getattr(embeddings[0], "values", []) or []) if embeddings else dim
                return HealthCheckResult(
                    ok=True,
                    latency_ms=latency_ms,
                    model_name=model_name,
                    provider="google_genai",
                    detail=f"OK · Embedding {vec_len} dims",
                )

            supports_thinking = bool(params.get("supports_thinking", True))
            configured_level = str(params.get("thinking_level") or "").strip().upper()
            thinking_cfg: types.ThinkingConfig | None = None

            if not supports_thinking or _is_gemma_model(model_name) or configured_level in {
                "NONE",
                "OFF",
            }:
                thinking_cfg = None
            elif configured_level in {"MINIMAL", "LOW", "MEDIUM", "HIGH"}:
                thinking_cfg = types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel(configured_level)
                )
            elif params.get("thinking_budget") is not None:
                thinking_cfg = types.ThinkingConfig(
                    thinking_budget=int(params["thinking_budget"])
                )
            elif _is_minimal_thinking_unsupported(model_name):
                thinking_cfg = types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
            else:
                thinking_cfg = types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)

            max_out = (
                256
                if configured_level == "HIGH"
                or _is_pro_model(model_name)
                or model_name.strip().lower().startswith("gemini-4")
                else 64
            )
            cfg = types.GenerateContentConfig(
                max_output_tokens=max_out,
                thinking_config=thinking_cfg,
            )
            resp = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=model_name,
                    contents="Reply OK",
                    config=cfg,
                ),
                timeout=25.0,
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            preview = (getattr(resp, "text", None) or "").strip()[:40]
            level_tag = configured_level or (
                "NONE" if thinking_cfg is None else "LOW"
            )
            return HealthCheckResult(
                ok=True,
                latency_ms=latency_ms,
                model_name=model_name,
                provider="google_genai",
                detail=(
                    f"OK · thinking={level_tag} ({preview})"
                    if preview
                    else f"OK · thinking={level_tag}"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return HealthCheckResult(
                ok=False,
                latency_ms=latency_ms,
                model_name=model_name,
                provider="google_genai",
                detail=str(exc)[:240],
            )
