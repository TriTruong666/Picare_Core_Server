from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class ProviderError(Exception):
    """Base error raised by LLM providers."""


class ProviderRetryableError(ProviderError):
    """Transient provider failure eligible for fallback routing (429, 503, timeout, quota)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        is_quota_exhausted: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_quota_exhausted = is_quota_exhausted


class ProviderAllModelsExhaustedError(ProviderRetryableError):
    """Raised when every active model route in the fallback chain failed or exhausted quota."""

    def __init__(
        self,
        message: str,
        *,
        attempted_models: list[str] | None = None,
    ) -> None:
        super().__init__(message, status_code=429, is_quota_exhausted=True)
        self.attempted_models = attempted_models or []


class ProviderFatalError(ProviderError):
    """Non-retryable provider failure (invalid key, bad request, missing config)."""


@dataclass(frozen=True)
class InlineImagePart:
    mime_type: str
    data: bytes
    name: str = ""


@dataclass(frozen=True)
class ChatMessageInput:
    role: Literal["user", "assistant"]
    content: str
    images: tuple[InlineImagePart, ...] = ()


@dataclass(frozen=True)
class GroundingSource:
    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True)
class LlmUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    thought_tokens: int = 0


@dataclass(frozen=True)
class LlmGenerationConfig:
    model_name: str
    temperature: float = 0.4
    max_output_tokens: int = 4096
    thinking_level: str | None = None
    thinking_budget: int | None = None
    include_thoughts: bool = False
    enable_web_search: bool = False
    timeout_seconds: float = 60.0
    chunk_idle_timeout_seconds: float = 25.0
    function_declarations: tuple[dict[str, Any], ...] = ()
    tool_executor: ToolExecutor | None = None
    max_tool_rounds: int = 4


@dataclass
class LlmStreamChunk:
    delta: str = ""
    thought_delta: str = ""
    is_thinking: bool = False
    usage: LlmUsage | None = None
    finish_reason: str | None = None
    grounding_sources: list[GroundingSource] = field(default_factory=list)
    search_queries: list[str] = field(default_factory=list)
    fallback_notice: str | None = None
    tool_event: dict[str, Any] | None = None


@dataclass(frozen=True)
class HealthCheckResult:
    ok: bool
    latency_ms: int
    model_name: str
    provider: str
    detail: str = ""


class BaseLlmProvider(ABC):
    """Unified async interface for Cloud (Gemini) and Local (OpenAI-compat / vLLM / Ollama)."""

    @abstractmethod
    def stream_chat(
        self,
        *,
        messages: list[ChatMessageInput],
        system_instruction: str,
        config: LlmGenerationConfig,
    ) -> AsyncIterator[LlmStreamChunk]:
        """Stream chat completion deltas and metadata."""

    @abstractmethod
    async def health_check(self, model_name: str) -> HealthCheckResult:
        """Verify live provider connectivity and measure latency."""
