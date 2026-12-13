from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PlaygroundStreamOptions(BaseModel):
    include_trace: bool = False
    simulate_role: str | None = None
    prompt_version_id: uuid.UUID | None = None
    model_route_override: str | None = None
    enable_rag: bool | None = None
    enable_memory: bool | None = None
    enable_web_search: bool | None = None
    deep_thinking: Literal["auto", "on", "off"] = "auto"
    simulate_milestone: Literal["birthday", "work_anniversary", "both"] | None = None


class UserPersonalizationContext(BaseModel):
    full_name: str | None = Field(default=None, max_length=160)
    gender: Literal["MALE", "FEMALE", "UNKNOWN"] | None = None
    department: str | None = Field(default=None, max_length=120)
    position: str | None = Field(default=None, max_length=120)


class ChatStreamRequest(BaseModel):
    bot_id: str = Field(min_length=1, max_length=50)
    conversation_id: uuid.UUID | None = None
    message: str = Field(min_length=1, max_length=16000)
    source_channel: Literal["mobile", "hub_playground", "office_web", "onboarding_demo"] = (
        "hub_playground"
    )
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    playground_options: PlaygroundStreamOptions | None = None
    user_context: UserPersonalizationContext | None = None


class ConversationSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bot_id: str
    title: str
    source_channel: str
    simulated_role: str | None = None
    message_count: int
    last_message_at: datetime | None = None
    is_pinned: bool = False
    pinned_at: datetime | None = None
    is_streaming: bool = False
    active_run_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ConversationPatchRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    pinned: bool | None = None
    archived: bool | None = None


class LibraryItemResponse(BaseModel):
    id: str
    kind: Literal["image", "video", "file"]
    origin: Literal["ai_export", "user_upload"]
    name: str
    subtitle: str = ""
    extension: str = ""
    mime_type: str = ""
    size_bytes: int | None = None
    conversation_id: uuid.UUID
    conversation_title: str = ""
    message_id: uuid.UUID
    export_id: str | None = None
    upload_id: str | None = None
    filename_base: str | None = None
    formats: list[str] = Field(default_factory=list)
    created_at: datetime


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    turn_index: int
    role: str
    content: str
    mood: str | None = None
    citations: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    attachments: list[dict[str, Any]]
    model_used: str | None = None
    provider: str | None = None
    prompt_version_id: uuid.UUID | None = None
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    ttft_ms: int | None = None
    total_ms: int | None = None
    cost_usd: float
    feedback_score: int
    feedback_note: str | None = None
    created_at: datetime


class MessageFeedbackRequest(BaseModel):
    score: Literal[-1, 0, 1]
    note: str | None = Field(default=None, max_length=1000)


class ExecutiveActionExecuteRequest(BaseModel):
    decision: Literal["approve", "reject", "dispatch_task", "dispatch_chat", "cancel"]
    note: str | None = Field(default=None, max_length=600)
    directive_body: str | None = Field(default=None, max_length=1000)
    due_label: str | None = Field(default=None, max_length=80)


class PinoteAssistRequest(BaseModel):
    mode: Literal["organize", "extract_schedule", "suggest_meta"] = "organize"
    title: str = Field(default="", max_length=250)
    content: str = Field(default="", max_length=16000)
    existing_tags: list[str] = Field(default_factory=list)


class PinoteActionStatusPatchRequest(BaseModel):
    status: Literal["saved", "dismissed"] = "saved"
    saved_note_id: str | None = Field(default=None, max_length=80)
    title: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=8000)
    schedule: dict[str, Any] | None = None


class MeetingActionStatusPatchRequest(BaseModel):
    status: Literal["created", "dismissed"] = "created"
    meeting_id: str | None = Field(default=None, max_length=80)
    meeting_code: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=255)
    time_label: str | None = Field(default=None, max_length=120)
    invited_count: int | None = Field(default=None, ge=0, le=5000)
    meeting_status: str | None = Field(default=None, max_length=32)


class ChatTraceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    run_id: str
    raw_query: str
    rewritten_query: str | None = None
    detected_intent: str | None = None
    extracted_keywords: list[str]
    glossary_expansions: list[dict[str, Any]]
    vector_hits: list[dict[str, Any]]
    fts_hits: list[dict[str, Any]]
    rrf_candidates: list[dict[str, Any]]
    rerank_results: list[dict[str, Any]]
    memory_snapshot: dict[str, Any]
    web_grounding_meta: dict[str, Any]
    assembled_prompt_preview: str | None = None
    stage_latencies_ms: dict[str, Any]
    created_at: datetime


class PromptVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bot_id: str
    version_number: int
    status: str
    change_note: str
    system_prompt: str
    formatting_contract: str
    rag_config: dict[str, Any]
    created_by: str
    published_by: str | None = None
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PromptCreateRequest(BaseModel):
    change_note: str = Field(default="", max_length=300)
    system_prompt: str | None = None
    formatting_contract: str | None = None
    rag_config: dict[str, Any] | None = None


class PromptPatchRequest(BaseModel):
    change_note: str | None = Field(default=None, max_length=300)
    system_prompt: str | None = None
    formatting_contract: str | None = None
    rag_config: dict[str, Any] | None = None


class BotPatchRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    specialty: str | None = Field(default=None, max_length=200)
    description: str | None = None
    default_route_id: uuid.UUID | None = None
    escalation_route_id: uuid.UUID | None = None
    enable_rag: bool | None = None
    enable_web_search: bool | None = None
    enable_memory: bool | None = None
    enabled_tools: list[str] | None = None
    default_collection_slugs: list[str] | None = None


class ModelRouteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    provider: str
    capability: str
    model_name: str
    base_url: str | None = None
    secret_env_key: str | None = None
    has_secret_configured: bool = False
    residency_policy: str
    fallback_route_id: uuid.UUID | None = None
    max_context_tokens: int
    max_output_tokens: int
    default_params: dict[str, Any]
    price_input_per_1m: float
    price_output_per_1m: float
    price_cached_per_1m: float
    is_active: bool


class ModelRouteCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    provider: Literal[
        "google_genai",
        "openai_compat",
        "vllm",
        "ollama",
        "jina",
        "cohere",
        "local_reranker",
    ]
    capability: Literal["chat", "embedding", "rerank", "vision_ocr", "decision"] = "chat"
    model_name: str = Field(min_length=1, max_length=150)
    base_url: str | None = Field(default=None, max_length=255)
    secret_env_key: str | None = Field(default=None, max_length=100)
    residency_policy: Literal["cloud_allowed", "local_only"] = "cloud_allowed"
    fallback_route_id: uuid.UUID | None = None
    max_context_tokens: int = Field(default=128000, ge=1024)
    max_output_tokens: int = Field(default=8192, ge=0)
    default_params: dict[str, Any] = Field(default_factory=dict)
    price_input_per_1m: Decimal = Decimal("0")
    price_output_per_1m: Decimal = Decimal("0")
    price_cached_per_1m: Decimal = Decimal("0")
    is_active: bool = True


class ModelRoutePatchRequest(BaseModel):
    model_name: str | None = Field(default=None, max_length=150)
    base_url: str | None = Field(default=None, max_length=255)
    secret_env_key: str | None = Field(default=None, max_length=100)
    residency_policy: Literal["cloud_allowed", "local_only"] | None = None
    fallback_route_id: uuid.UUID | None = None
    max_context_tokens: int | None = Field(default=None, ge=1024)
    max_output_tokens: int | None = Field(default=None, ge=0)
    default_params: dict[str, Any] | None = None
    price_input_per_1m: Decimal | None = None
    price_output_per_1m: Decimal | None = None
    price_cached_per_1m: Decimal | None = None
    is_active: bool | None = None
