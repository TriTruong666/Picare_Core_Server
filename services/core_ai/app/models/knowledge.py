from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, TimestampMixin, UUIDv7PKMixin


class KbCollection(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "kb_collections"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('public', 'department', 'role_restricted', 'ceo_only')",
            name="kb_collections_visibility",
        ),
        CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="kb_collections_residency",
        ),
        Index("ix_kb_collections_roles", "allowed_roles", postgresql_using="gin"),
    )

    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    department: Mapped[str] = mapped_column(String(50), nullable=False)
    visibility: Mapped[str] = mapped_column(
        String(30), nullable=False, default="department", server_default="department"
    )
    allowed_roles: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    residency_policy: Mapped[str] = mapped_column(
        String(30), nullable=False, default="cloud_allowed", server_default="cloud_allowed"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class KbDocument(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "kb_documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploaded', 'queued', 'parsing', 'chunking', "
            "'contextualizing', 'embedding', 'indexed', 'failed')",
            name="kb_documents_status",
        ),
        CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="kb_documents_residency",
        ),
        Index(
            "uq_kb_documents_collection_checksum_latest",
            "collection_id",
            "checksum_sha256",
            unique=True,
            postgresql_where=text("is_latest IS TRUE"),
        ),
        Index("ix_kb_documents_collection_status", "collection_id", "status", "is_latest"),
        Index(
            "ix_kb_documents_doc_code",
            "doc_code",
            postgresql_where=text("doc_code IS NOT NULL"),
        ),
        Index("ix_kb_documents_tags", "tags", postgresql_using="gin"),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_collections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    doc_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    file_name: Mapped[str] = mapped_column(String(300), nullable=False)
    s3_key: Mapped[str] = mapped_column(String(500), nullable=False)
    parsed_markdown_s3_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(150), nullable=False)
    file_ext: Mapped[str] = mapped_column(String(20), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="uploaded", server_default="uploaded"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    is_latest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    department: Mapped[str] = mapped_column(String(50), nullable=False)
    allowed_roles: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    residency_policy: Mapped[str] = mapped_column(
        String(30), nullable=False, default="cloud_allowed", server_default="cloud_allowed"
    )
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    parse_engine: Mapped[str | None] = mapped_column(String(40), nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    parent_chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    child_chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    uploaded_by: Mapped[str] = mapped_column(String(100), nullable=False)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class KbParentChunk(UUIDv7PKMixin, CreatedAtMixin, Base):
    __tablename__ = "kb_parent_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "parent_index", name="uq_parent_doc_index"),
        Index("ix_kb_parent_chunks_doc", "document_id"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section_path: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    heading: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    has_table: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class KbChunk(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "kb_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_chunk_doc_index"),
        CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="kb_chunks_residency",
        ),
        Index(
            "ix_kb_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 128},
            postgresql_ops={"embedding": "halfvec_cosine_ops"},
            postgresql_where=text(
                "is_latest IS TRUE AND is_active IS TRUE AND embedding IS NOT NULL"
            ),
        ),
        Index("ix_kb_chunks_fts_vi_gin", "fts_vi", postgresql_using="gin"),
        Index("ix_kb_chunks_fts_unaccent_gin", "fts_unaccent", postgresql_using="gin"),
        Index(
            "ix_kb_chunks_trgm",
            "enriched_content",
            postgresql_using="gin",
            postgresql_ops={"enriched_content": "gin_trgm_ops"},
        ),
        Index("ix_kb_chunks_allowed_roles_gin", "allowed_roles", postgresql_using="gin"),
        Index("ix_kb_chunks_doc_parent", "document_id", "parent_chunk_id"),
        Index(
            "ix_kb_chunks_active_dept",
            "collection_id",
            "department",
            postgresql_where=text("is_latest IS TRUE AND is_active IS TRUE"),
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_chunk_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_parent_chunks.id", ondelete="CASCADE"),
        nullable=False,
    )
    collection_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_collections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_content: Mapped[str] = mapped_column(Text, nullable=False)
    contextual_header: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    enriched_content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any | None] = mapped_column(HALFVEC(1536), nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1536, server_default="1536"
    )
    fts_vi: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('simple', coalesce(enriched_content, ''))", persisted=True),
        nullable=True,
    )
    fts_unaccent: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', "
            "public.immutable_unaccent(lower(coalesce(enriched_content, ''))))",
            persisted=True,
        ),
        nullable=True,
    )
    allowed_roles: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    department: Mapped[str] = mapped_column(String(50), nullable=False)
    residency_policy: Mapped[str] = mapped_column(
        String(30), nullable=False, default="cloud_allowed", server_default="cloud_allowed"
    )
    is_latest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_path: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    is_manually_edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class KbGlossaryTerm(UUIDv7PKMixin, TimestampMixin, Base):
    __tablename__ = "kb_glossary_terms"

    term: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    expansion: Mapped[str] = mapped_column(Text, nullable=False)
    synonyms: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default=text("'{}'::text[]")
    )
    department: Mapped[str] = mapped_column(
        String(50), nullable=False, default="general", server_default="general"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class KbIngestionJob(UUIDv7PKMixin, CreatedAtMixin, Base):
    __tablename__ = "kb_ingestion_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ingestion_jobs_status",
        ),
        CheckConstraint("progress BETWEEN 0 AND 100", name="ingestion_jobs_progress"),
        Index("ix_ingestion_jobs_doc_created", "document_id", text("created_at DESC")),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("kb_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    arq_job_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="queued", server_default="queued"
    )
    stage: Mapped[str] = mapped_column(
        String(40), nullable=False, default="queued", server_default="queued"
    )
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    stage_timings_ms: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    ocr_pages_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_tokens_embedded: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, default=Decimal("0"), server_default="0"
    )
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(100), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
