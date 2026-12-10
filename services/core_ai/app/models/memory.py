from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDv7PKMixin


class UserMemoryPersona(TimestampMixin, Base):
    __tablename__ = "user_memory_personas"
    __table_args__ = (
        CheckConstraint("namespace IN ('standard', 'ceo_private')", name="persona_namespace"),
    )

    user_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    namespace: Mapped[str] = mapped_column(
        String(30), primary_key=True, default="standard", server_default="standard"
    )
    persona_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    token_estimate: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    last_extracted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class UserMemoryFact(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "user_memory_facts"
    __table_args__ = (
        CheckConstraint("namespace IN ('standard', 'ceo_private')", name="fact_namespace"),
        CheckConstraint(
            "category IN ('preference', 'habit', 'project_context', 'goal', 'constraint')",
            name="fact_category",
        ),
        CheckConstraint(
            "access_scope IN ('shared_squad', 'bot_only', 'ceo_only')",
            name="fact_scope",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="fact_confidence"),
        Index(
            "ix_memory_facts_user_ns_active",
            "user_id",
            "namespace",
            postgresql_where=text("is_active IS TRUE"),
        ),
        Index(
            "ix_memory_facts_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "halfvec_cosine_ops"},
            postgresql_where=text("is_active IS TRUE AND embedding IS NOT NULL"),
        ),
    )

    user_id: Mapped[str] = mapped_column(String(100), nullable=False)
    namespace: Mapped[str] = mapped_column(
        String(30), nullable=False, default="standard", server_default="standard"
    )
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    fact_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any | None] = mapped_column(HALFVEC(1536), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    access_scope: Mapped[str] = mapped_column(
        String(30), nullable=False, default="shared_squad", server_default="shared_squad"
    )
    source_bot_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("ai_bots.id", ondelete="SET NULL"), nullable=True
    )
    source_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.8, server_default="0.8"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
