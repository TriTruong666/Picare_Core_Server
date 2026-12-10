from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    RateLimitError,
)

from app.services.llm.base import (
    BaseLlmProvider,
    ChatMessageInput,
    HealthCheckResult,
    LlmGenerationConfig,
    LlmStreamChunk,
    LlmUsage,
    ProviderFatalError,
    ProviderRetryableError,
)

_RETRYABLE_STATUS_CODES = {404, 408, 429, 500, 502, 503, 504}


def _is_openai_reasoning_model(model_name: str) -> bool:
    """OpenAI models requiring `max_completion_tokens`, default temperature & `reasoning_effort`."""
    lowered = model_name.strip().lower()
    return any(
        lowered.startswith(prefix)
        for prefix in ("gpt-6", "gpt-5", "o1", "o3", "o4")
    )


def _map_reasoning_effort(raw_level: str | None) -> str | None:
    if not raw_level:
        return None
    lvl = raw_level.strip().upper()
    if lvl in {"", "AUTO"}:
        return None
    if lvl in {"NONE", "OFF"}:
        return "none"
    if lvl in {"MINIMAL", "LOW"}:
        # Newer OpenAI models (e.g. gpt-6-luna) reject 'minimal'; map to 'low'
        return "low"
    if lvl == "MEDIUM":
        return "medium"
    if lvl == "HIGH":
        return "high"
    return None


def _build_openai_messages(
    messages: list[ChatMessageInput],
    system_instruction: str,
) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    if system_instruction:
        payload.append({"role": "system", "content": system_instruction})
    for msg in messages:
        if msg.images:
            parts: list[dict[str, Any]] = [{"type": "text", "text": msg.content}]
            for img in msg.images:
                if not img.data:
                    continue
                b64 = base64.b64encode(img.data).decode("ascii")
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{b64}"},
                    }
                )
            payload.append({"role": msg.role, "content": parts})
        else:
            payload.append({"role": msg.role, "content": msg.content})
    return payload


class OpenAiCompatProvider(BaseLlmProvider):
    """Async OpenAI & OpenAI-compatible provider (OpenAI GPT-6/5/4, vLLM, Ollama)."""

    def __init__(self, *, base_url: str, api_key: str = "not-needed") -> None:
        if not base_url.strip():
            raise ProviderFatalError("Thiếu base_url cho OpenAI / OpenAI-compatible route.")
        self._base_url = base_url.strip()
        self._is_official_openai = "api.openai.com" in self._base_url.lower()
        self._client = AsyncOpenAI(
            base_url=self._base_url,
            api_key=api_key or "not-needed",
            http_client=httpx.AsyncClient(
                limits=httpx.Limits(
                    max_connections=120,
                    max_keepalive_connections=40,
                    keepalive_expiry=45.0,
                )
            ),
        )

    def _build_completion_kwargs(
        self,
        *,
        model_name: str,
        messages: list[dict[str, Any]],
        max_output_tokens: int,
        temperature: float | None,
        thinking_level: str | None,
        stream: bool,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": stream,
            "timeout": timeout_seconds,
        }
        if stream:
            kwargs["stream_options"] = {"include_usage": True}

        if _is_openai_reasoning_model(model_name):
            kwargs["max_completion_tokens"] = max_output_tokens
            effort = _map_reasoning_effort(thinking_level)
            if effort is not None:
                kwargs["reasoning_effort"] = effort
        else:
            kwargs["max_tokens"] = max_output_tokens
            if temperature is not None:
                kwargs["temperature"] = temperature
        return kwargs

    async def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        payload_messages = _build_openai_messages(messages, system_instruction)
        kwargs = self._build_completion_kwargs(
            model_name=config.model_name,
            messages=payload_messages,
            max_output_tokens=config.max_output_tokens,
            temperature=config.temperature,
            thinking_level=config.thinking_level,
            stream=True,
            timeout_seconds=config.timeout_seconds,
        )

        try:
            try:
                stream: Any = await self._client.chat.completions.create(**kwargs)
            except BadRequestError as exc:
                lowered = str(exc).lower()
                # Graceful parameter auto-adaptation for evolving OpenAI / compat APIs
                if (
                    "max_tokens" in lowered
                    or "temperature" in lowered
                    or "reasoning_effort" in lowered
                ):
                    fallback_kwargs: dict[str, Any] = {
                        "model": config.model_name,
                        "messages": payload_messages,
                        "max_completion_tokens": config.max_output_tokens,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                        "timeout": config.timeout_seconds,
                    }
                    stream = await self._client.chat.completions.create(**fallback_kwargs)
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
                delta_text = ""
                finish_reason: str | None = None
                if chunk.choices:
                    choice = chunk.choices[0]
                    if choice.delta and choice.delta.content:
                        delta_text = choice.delta.content
                    if choice.finish_reason:
                        finish_reason = str(choice.finish_reason)

                usage: LlmUsage | None = None
                if getattr(chunk, "usage", None) is not None:
                    u = chunk.usage
                    prompt_details = getattr(u, "prompt_tokens_details", None)
                    comp_details = getattr(u, "completion_tokens_details", None)
                    usage = LlmUsage(
                        input_tokens=int(getattr(u, "prompt_tokens", 0) or 0),
                        output_tokens=int(getattr(u, "completion_tokens", 0) or 0),
                        cached_tokens=int(getattr(prompt_details, "cached_tokens", 0) or 0),
                        thought_tokens=int(getattr(comp_details, "reasoning_tokens", 0) or 0),
                    )

                if delta_text or usage or finish_reason:
                    yield LlmStreamChunk(
                        delta=delta_text,
                        usage=usage,
                        finish_reason=finish_reason,
                    )
        except TimeoutError as exc:
            raise ProviderRetryableError(
                f"OpenAI stream quá thời gian chờ ({config.chunk_idle_timeout_seconds}s).",
                status_code=408,
                is_quota_exhausted=False,
            ) from exc
        except RateLimitError as exc:
            raise ProviderRetryableError(
                f"OpenAI rate limit / quota error: {exc}",
                status_code=429,
                is_quota_exhausted=True,
            ) from exc
        except (APITimeoutError, APIConnectionError, httpx.HTTPError, ConnectionError, OSError) as exc:
            raise ProviderRetryableError(
                f"OpenAI transient error: {exc}",
                status_code=503,
                is_quota_exhausted=False,
            ) from exc
        except APIStatusError as exc:
            status = getattr(exc, "status_code", None)
            if status in _RETRYABLE_STATUS_CODES:
                raise ProviderRetryableError(
                    f"OpenAI HTTP {status}: {exc}",
                    status_code=status,
                    is_quota_exhausted=status in {404, 429},
                ) from exc
            raise ProviderFatalError(f"OpenAI error: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise ProviderFatalError(f"OpenAI error: {exc}") from exc

    async def health_check(
        self,
        model_name: str,
        *,
        default_params: dict[str, Any] | None = None,
        capability: str = "chat",
    ) -> HealthCheckResult:
        t0 = time.perf_counter()
        params = dict(default_params or {})
        provider_label = "openai" if self._is_official_openai else "openai_compat"
        try:
            if capability == "chat" and self._is_official_openai:
                configured_level = str(params.get("thinking_level") or "").strip().upper() or None
                kwargs = self._build_completion_kwargs(
                    model_name=model_name,
                    messages=[{"role": "user", "content": "Reply OK"}],
                    max_output_tokens=64,
                    temperature=0.2,
                    thinking_level=configured_level,
                    stream=False,
                    timeout_seconds=20.0,
                )
                resp: Any = await self._client.chat.completions.create(**kwargs)
                latency_ms = int((time.perf_counter() - t0) * 1000)
                preview = ""
                if getattr(resp, "choices", None):
                    preview = (resp.choices[0].message.content or "").strip()[:40]
                effort = (
                    _map_reasoning_effort(configured_level)
                    if _is_openai_reasoning_model(model_name)
                    else None
                )
                tag = f"reasoning={effort}" if effort else "default"
                detail = f"OK · OpenAI {tag} ({preview})" if preview else f"OK · OpenAI {tag}"
                return HealthCheckResult(
                    ok=True,
                    latency_ms=latency_ms,
                    model_name=model_name,
                    provider=provider_label,
                    detail=detail,
                )

            await self._client.models.list(timeout=8.0)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return HealthCheckResult(
                ok=True,
                latency_ms=latency_ms,
                model_name=model_name,
                provider=provider_label,
                detail="OK",
            )
        except Exception as exc:  # noqa: BLE001
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return HealthCheckResult(
                ok=False,
                latency_ms=latency_ms,
                model_name=model_name,
                provider=provider_label,
                detail=str(exc)[:240],
            )
