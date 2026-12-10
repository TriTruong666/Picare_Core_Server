from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDv7PKMixin

DEFAULT_RAG_CONFIG: dict[str, Any] = {
    "top_k_vector": 30,
    "top_k_fts": 30,
    "rrf_k": 60,
    "rrf_weight_vector": 0.65,
    "rrf_weight_fts": 0.35,
    "rrf_top_n": 20,
    "rerank_top_n": 5,
    "min_rerank_score": 0.30,
    "max_context_tokens": 5000,
    "temperature": 0.2,
    "thinking_budget": 0,
}


class AiModelRoute(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "ai_model_routes"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('google_genai', 'openai_compat', 'vllm', 'ollama', "
            "'jina', 'cohere', 'local_reranker')",
            name="model_routes_provider",
        ),
        CheckConstraint(
            "capability IN ('chat', 'embedding', 'rerank', 'vision_ocr', 'decision')",
            name="model_routes_capability",
        ),
        CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="model_routes_residency",
        ),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    capability: Mapped[str] = mapped_column(String(30), nullable=False)
    model_name: Mapped[str] = mapped_column(String(150), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    secret_env_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    residency_policy: Mapped[str] = mapped_column(
        String(30), nullable=False, default="cloud_allowed", server_default="cloud_allowed"
    )
    fallback_route_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_model_routes.id", ondelete="SET NULL"),
        nullable=True,
    )
    max_context_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=128000, server_default="128000"
    )
    max_output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=8192, server_default="8192"
    )
    default_params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    price_input_per_1m: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    price_output_per_1m: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    price_cached_per_1m: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )


class AiBot(TimestampMixin, Base):
    __tablename__ = "ai_bots"
    __table_args__ = (
        Index("ix_ai_bots_allowed_roles", "allowed_roles", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    specialty: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    allowed_roles: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    supported_moods: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        nullable=False,
        default=lambda: ["idle", "wave", "thinking", "celebrate", "sad", "angry"],
        server_default=text("ARRAY['idle','wave','thinking','celebrate','sad','angry']"),
    )
    avatar_pack_meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    default_route_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_model_routes.id", ondelete="RESTRICT"),
        nullable=True,
    )
    escalation_route_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_model_routes.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_prompt_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "ai_prompt_versions.id",
            name="fk_ai_bots_active_prompt_version",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    enable_rag: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enable_web_search: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    enable_memory: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enabled_tools: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    default_collection_slugs: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    default_route: Mapped[AiModelRoute | None] = relationship(
        "AiModelRoute", foreign_keys=[default_route_id]
    )
    escalation_route: Mapped[AiModelRoute | None] = relationship(
        "AiModelRoute", foreign_keys=[escalation_route_id]
    )
    active_prompt_version: Mapped[AiPromptVersion | None] = relationship(
        "AiPromptVersion",
        foreign_keys=[active_prompt_version_id],
        post_update=True,
    )


class AiPromptVersion(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "ai_prompt_versions"
    __table_args__ = (
        UniqueConstraint("bot_id", "version_number", name="uq_prompt_bot_version"),
        CheckConstraint("status IN ('draft', 'published', 'archived')", name="prompt_status"),
        Index("ix_prompt_versions_bot_status", "bot_id", "status"),
    )

    bot_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("ai_bots.id", ondelete="CASCADE"), nullable=False
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="draft", server_default="draft"
    )
    change_note: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    formatting_contract: Mapped[str] = mapped_column(Text, nullable=False)
    rag_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: dict(DEFAULT_RAG_CONFIG),
        server_default=text("'{}'::jsonb"),
    )
    context_cache_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    context_cache_exp_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    published_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
