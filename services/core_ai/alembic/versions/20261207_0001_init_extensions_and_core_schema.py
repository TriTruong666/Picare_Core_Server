"""Initialize PostgreSQL extensions, immutable_unaccent, and all 18 core_ai tables.

Revision ID: 20261207_0001
Revises:
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261207_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extensions & Vietnamese immutable_unaccent helper
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.immutable_unaccent(text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE PARALLEL SAFE STRICT
        AS $$
            SELECT public.unaccent('public.unaccent', $1)
        $$;
        """
    )

    # =========================================================================
    # Domain 1: Bot Registry, Prompt Versioning & Model Routing
    # =========================================================================
    op.create_table(
        "ai_model_routes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("capability", sa.String(length=30), nullable=False),
        sa.Column("model_name", sa.String(length=150), nullable=False),
        sa.Column("base_url", sa.String(length=255), nullable=True),
        sa.Column("secret_env_key", sa.String(length=100), nullable=True),
        sa.Column("residency_policy", sa.String(length=30), server_default="cloud_allowed", nullable=False),
        sa.Column("fallback_route_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("max_context_tokens", sa.Integer(), server_default="128000", nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), server_default="8192", nullable=False),
        sa.Column("default_params", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("price_input_per_1m", sa.Numeric(precision=10, scale=4), server_default="0", nullable=False),
        sa.Column("price_output_per_1m", sa.Numeric(precision=10, scale=4), server_default="0", nullable=False),
        sa.Column("price_cached_per_1m", sa.Numeric(precision=10, scale=4), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_model_routes"),
        sa.UniqueConstraint("name", name="uq_ai_model_routes_name"),
        sa.ForeignKeyConstraint(["fallback_route_id"], ["ai_model_routes.id"], name="fk_ai_model_routes_fallback_route_id", ondelete="SET NULL"),
        sa.CheckConstraint(
            "provider IN ('google_genai', 'openai_compat', 'vllm', 'ollama', 'jina', 'cohere', 'local_reranker')",
            name="ck_ai_model_routes_model_routes_provider",
        ),
        sa.CheckConstraint(
            "capability IN ('chat', 'embedding', 'rerank', 'vision_ocr')",
            name="ck_ai_model_routes_model_routes_capability",
        ),
        sa.CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="ck_ai_model_routes_model_routes_residency",
        ),
    )

    op.create_table(
        "ai_bots",
        sa.Column("id", sa.String(length=50), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("specialty", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("allowed_roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column(
            "supported_moods",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("ARRAY['idle','wave','thinking','celebrate','sad','angry']"),
            nullable=False,
        ),
        sa.Column("avatar_pack_meta", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("default_route_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("escalation_route_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("active_prompt_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("enable_rag", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("enable_web_search", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("enable_memory", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("enabled_tools", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("default_collection_slugs", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_bots"),
        sa.UniqueConstraint("code", name="uq_ai_bots_code"),
        sa.ForeignKeyConstraint(["default_route_id"], ["ai_model_routes.id"], name="fk_ai_bots_default_route_id", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["escalation_route_id"], ["ai_model_routes.id"], name="fk_ai_bots_escalation_route_id", ondelete="SET NULL"),
    )
    op.create_index("ix_ai_bots_allowed_roles", "ai_bots", ["allowed_roles"], postgresql_using="gin")

    op.create_table(
        "ai_prompt_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("bot_id", sa.String(length=50), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("change_note", sa.String(length=300), server_default="", nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("formatting_contract", sa.Text(), nullable=False),
        sa.Column("rag_config", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("context_cache_name", sa.String(length=255), nullable=True),
        sa.Column("context_cache_exp_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("published_by", sa.String(length=100), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_prompt_versions"),
        sa.UniqueConstraint("bot_id", "version_number", name="uq_prompt_bot_version"),
        sa.ForeignKeyConstraint(["bot_id"], ["ai_bots.id"], name="fk_ai_prompt_versions_bot_id", ondelete="CASCADE"),
        sa.CheckConstraint("status IN ('draft', 'published', 'archived')", name="ck_ai_prompt_versions_prompt_status"),
    )
    op.create_index("ix_prompt_versions_bot_status", "ai_prompt_versions", ["bot_id", "status"])

    # Deferred cyclic FK from ai_bots.active_prompt_version_id -> ai_prompt_versions.id
    op.create_foreign_key(
        "fk_ai_bots_active_prompt_version",
        "ai_bots",
        "ai_prompt_versions",
        ["active_prompt_version_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # =========================================================================
    # Domain 2: Knowledge Base & Hierarchical RAG
    # =========================================================================
    op.create_table(
        "kb_collections",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("department", sa.String(length=50), nullable=False),
        sa.Column("visibility", sa.String(length=30), server_default="department", nullable=False),
        sa.Column("allowed_roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("residency_policy", sa.String(length=30), server_default="cloud_allowed", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_collections"),
        sa.UniqueConstraint("slug", name="uq_kb_collections_slug"),
        sa.CheckConstraint(
            "visibility IN ('public', 'department', 'role_restricted', 'ceo_only')",
            name="ck_kb_collections_kb_collections_visibility",
        ),
        sa.CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="ck_kb_collections_kb_collections_residency",
        ),
    )
    op.create_index("ix_kb_collections_roles", "kb_collections", ["allowed_roles"], postgresql_using="gin")

    op.create_table(
        "kb_documents",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("collection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("doc_code", sa.String(length=120), nullable=True),
        sa.Column("file_name", sa.String(length=300), nullable=False),
        sa.Column("s3_key", sa.String(length=500), nullable=False),
        sa.Column("parsed_markdown_s3_key", sa.String(length=500), nullable=True),
        sa.Column("mime_type", sa.String(length=150), nullable=False),
        sa.Column("file_ext", sa.String(length=20), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="uploaded", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_latest", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("superseded_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("department", sa.String(length=50), nullable=False),
        sa.Column("allowed_roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("residency_policy", sa.String(length=30), server_default="cloud_allowed", nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("parse_engine", sa.String(length=40), nullable=True),
        sa.Column("page_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("parent_chunk_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("child_chunk_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("uploaded_by", sa.String(length=100), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_documents"),
        sa.ForeignKeyConstraint(["collection_id"], ["kb_collections.id"], name="fk_kb_documents_collection_id", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["superseded_by_id"], ["kb_documents.id"], name="fk_kb_documents_superseded_by_id", ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('uploaded', 'queued', 'parsing', 'chunking', 'contextualizing', 'embedding', 'indexed', 'failed')",
            name="ck_kb_documents_kb_documents_status",
        ),
        sa.CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="ck_kb_documents_kb_documents_residency",
        ),
    )
    op.create_index(
        "uq_kb_documents_collection_checksum_latest",
        "kb_documents",
        ["collection_id", "checksum_sha256"],
        unique=True,
        postgresql_where=sa.text("is_latest IS TRUE"),
    )
    op.create_index("ix_kb_documents_collection_status", "kb_documents", ["collection_id", "status", "is_latest"])
    op.create_index("ix_kb_documents_doc_code", "kb_documents", ["doc_code"], postgresql_where=sa.text("doc_code IS NOT NULL"))
    op.create_index("ix_kb_documents_tags", "kb_documents", ["tags"], postgresql_using="gin")

    op.create_table(
        "kb_parent_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_index", sa.Integer(), nullable=False),
        sa.Column("section_path", sa.Text(), server_default="", nullable=False),
        sa.Column("heading", sa.Text(), server_default="", nullable=False),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.Column("has_table", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("token_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_parent_chunks"),
        sa.UniqueConstraint("document_id", "parent_index", name="uq_parent_doc_index"),
        sa.ForeignKeyConstraint(["document_id"], ["kb_documents.id"], name="fk_kb_parent_chunks_document_id", ondelete="CASCADE"),
    )
    op.create_index("ix_kb_parent_chunks_doc", "kb_parent_chunks", ["document_id"])

    op.create_table(
        "kb_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_chunk_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("collection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("raw_content", sa.Text(), nullable=False),
        sa.Column("contextual_header", sa.Text(), server_default="", nullable=False),
        sa.Column("enriched_content", sa.Text(), nullable=False),
        sa.Column("embedding", HALFVEC(1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), server_default="1536", nullable=False),
        sa.Column(
            "fts_vi",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', coalesce(enriched_content, ''))", persisted=True),
            nullable=True,
        ),
        sa.Column(
            "fts_unaccent",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('simple', public.immutable_unaccent(lower(coalesce(enriched_content, ''))))",
                persisted=True,
            ),
            nullable=True,
        ),
        sa.Column("allowed_roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("department", sa.String(length=50), nullable=False),
        sa.Column("residency_policy", sa.String(length=30), server_default="cloud_allowed", nullable=False),
        sa.Column("is_latest", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("section_path", sa.Text(), server_default="", nullable=False),
        sa.Column("token_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_manually_edited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_chunks"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_chunk_doc_index"),
        sa.ForeignKeyConstraint(["document_id"], ["kb_documents.id"], name="fk_kb_chunks_document_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_chunk_id"], ["kb_parent_chunks.id"], name="fk_kb_chunks_parent_chunk_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["collection_id"], ["kb_collections.id"], name="fk_kb_chunks_collection_id", ondelete="RESTRICT"),
        sa.CheckConstraint(
            "residency_policy IN ('cloud_allowed', 'local_only')",
            name="ck_kb_chunks_kb_chunks_residency",
        ),
    )
    op.execute(
        """
        CREATE INDEX ix_kb_chunks_embedding_hnsw
        ON kb_chunks USING hnsw (embedding halfvec_cosine_ops)
        WITH (m = 16, ef_construction = 128)
        WHERE is_latest IS TRUE AND is_active IS TRUE AND embedding IS NOT NULL
        """
    )
    op.create_index("ix_kb_chunks_fts_vi_gin", "kb_chunks", ["fts_vi"], postgresql_using="gin")
    op.create_index("ix_kb_chunks_fts_unaccent_gin", "kb_chunks", ["fts_unaccent"], postgresql_using="gin")
    op.execute(
        "CREATE INDEX ix_kb_chunks_trgm ON kb_chunks USING gin (enriched_content gin_trgm_ops)"
    )
    op.create_index("ix_kb_chunks_allowed_roles_gin", "kb_chunks", ["allowed_roles"], postgresql_using="gin")
    op.create_index("ix_kb_chunks_doc_parent", "kb_chunks", ["document_id", "parent_chunk_id"])
    op.create_index(
        "ix_kb_chunks_active_dept",
        "kb_chunks",
        ["collection_id", "department"],
        postgresql_where=sa.text("is_latest IS TRUE AND is_active IS TRUE"),
    )

    op.create_table(
        "kb_glossary_terms",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("term", sa.String(length=100), nullable=False),
        sa.Column("expansion", sa.Text(), nullable=False),
        sa.Column("synonyms", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("department", sa.String(length=50), server_default="general", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_glossary_terms"),
        sa.UniqueConstraint("term", name="uq_kb_glossary_terms_term"),
    )

    op.create_table(
        "kb_ingestion_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("arq_job_id", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("stage", sa.String(length=40), server_default="queued", nullable=False),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False),
        sa.Column("stage_timings_ms", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("ocr_pages_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens_embedded", sa.Integer(), server_default="0", nullable=False),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.String(length=100), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_kb_ingestion_jobs"),
        sa.ForeignKeyConstraint(["document_id"], ["kb_documents.id"], name="fk_kb_ingestion_jobs_document_id", ondelete="CASCADE"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_kb_ingestion_jobs_ingestion_jobs_status",
        ),
        sa.CheckConstraint("progress BETWEEN 0 AND 100", name="ck_kb_ingestion_jobs_ingestion_jobs_progress"),
    )
    op.create_index("ix_ingestion_jobs_doc_created", "kb_ingestion_jobs", ["document_id", sa.text("created_at DESC")])

    # =========================================================================
    # Domain 3: Conversations, Messages & X-Ray Traces
    # =========================================================================
    op.create_table(
        "chat_conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("user_role", sa.String(length=50), nullable=False),
        sa.Column("bot_id", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=255), server_default="Cuộc trò chuyện mới", nullable=False),
        sa.Column("source_channel", sa.String(length=30), server_default="mobile", nullable=False),
        sa.Column("simulated_role", sa.String(length=50), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("message_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chat_conversations"),
        sa.ForeignKeyConstraint(["bot_id"], ["ai_bots.id"], name="fk_chat_conversations_bot_id", ondelete="RESTRICT"),
        sa.CheckConstraint(
            "source_channel IN ('mobile', 'hub_playground', 'office_web', 'onboarding_demo')",
            name="ck_chat_conversations_conv_channel",
        ),
        sa.CheckConstraint(
            "simulated_role IS NULL OR source_channel = 'hub_playground'",
            name="ck_chat_conversations_simulated_role_playground_only",
        ),
    )
    op.create_index(
        "ix_chat_conv_user_bot_last",
        "chat_conversations",
        ["user_id", "bot_id", sa.text("last_message_at DESC")],
        postgresql_where=sa.text("archived_at IS NULL"),
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("turn_index", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("mood", sa.String(length=30), nullable=True),
        sa.Column("citations", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("tool_calls", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("attachments", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("model_used", sa.String(length=120), nullable=True),
        sa.Column("provider", sa.String(length=40), nullable=True),
        sa.Column("prompt_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("total_ms", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False),
        sa.Column("feedback_score", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("feedback_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chat_messages"),
        sa.ForeignKeyConstraint(["conversation_id"], ["chat_conversations.id"], name="fk_chat_messages_conversation_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["prompt_version_id"], ["ai_prompt_versions.id"], name="fk_chat_messages_prompt_version_id", ondelete="SET NULL"),
        sa.CheckConstraint("role IN ('user', 'assistant', 'tool')", name="ck_chat_messages_chat_msg_role"),
        sa.CheckConstraint("feedback_score IN (-1, 0, 1)", name="ck_chat_messages_chat_msg_feedback"),
    )
    op.create_index("ix_chat_messages_conv_turn", "chat_messages", ["conversation_id", "turn_index"])
    op.create_index(
        "ix_chat_messages_negative_feedback",
        "chat_messages",
        [sa.text("created_at DESC")],
        postgresql_where=sa.text("feedback_score = -1"),
    )

    op.create_table(
        "chat_traces",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("raw_query", sa.Text(), nullable=False),
        sa.Column("rewritten_query", sa.Text(), nullable=True),
        sa.Column("detected_intent", sa.String(length=40), nullable=True),
        sa.Column("extracted_keywords", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("glossary_expansions", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("vector_hits", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("fts_hits", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("rrf_candidates", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("rerank_results", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("selected_parent_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), server_default=sa.text("'{}'::uuid[]"), nullable=False),
        sa.Column("memory_snapshot", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("web_grounding_meta", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("assembled_prompt_preview", sa.Text(), nullable=True),
        sa.Column("stage_latencies_ms", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chat_traces"),
        sa.UniqueConstraint("message_id", name="uq_chat_traces_message_id"),
        sa.UniqueConstraint("run_id", name="uq_chat_traces_run_id"),
        sa.ForeignKeyConstraint(["message_id"], ["chat_messages.id"], name="fk_chat_traces_message_id", ondelete="CASCADE"),
    )
    op.create_index("ix_chat_traces_created", "chat_traces", [sa.text("created_at DESC")])

    # =========================================================================
    # Domain 4: Shared Member Memory Brain
    # =========================================================================
    op.create_table(
        "user_memory_personas",
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("namespace", sa.String(length=30), server_default="standard", nullable=False),
        sa.Column("persona_json", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("token_estimate", sa.Integer(), server_default="0", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("last_extracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "namespace", name="pk_user_memory_personas"),
        sa.CheckConstraint("namespace IN ('standard', 'ceo_private')", name="ck_user_memory_personas_persona_namespace"),
    )

    op.create_table(
        "user_memory_facts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("namespace", sa.String(length=30), server_default="standard", nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("fact_text", sa.Text(), nullable=False),
        sa.Column("embedding", HALFVEC(1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("access_scope", sa.String(length=30), server_default="shared_squad", nullable=False),
        sa.Column("source_bot_id", sa.String(length=50), nullable=True),
        sa.Column("source_conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("confidence", sa.Float(), server_default="0.8", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_user_memory_facts"),
        sa.ForeignKeyConstraint(["source_bot_id"], ["ai_bots.id"], name="fk_user_memory_facts_source_bot_id", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["source_conversation_id"], ["chat_conversations.id"], name="fk_user_memory_facts_source_conv_id", ondelete="SET NULL"),
        sa.CheckConstraint("namespace IN ('standard', 'ceo_private')", name="ck_user_memory_facts_fact_namespace"),
        sa.CheckConstraint(
            "category IN ('preference', 'habit', 'project_context', 'goal', 'constraint')",
            name="ck_user_memory_facts_fact_category",
        ),
        sa.CheckConstraint(
            "access_scope IN ('shared_squad', 'bot_only', 'ceo_only')",
            name="ck_user_memory_facts_fact_scope",
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_user_memory_facts_fact_confidence"),
    )
    op.create_index(
        "ix_memory_facts_user_ns_active",
        "user_memory_facts",
        ["user_id", "namespace"],
        postgresql_where=sa.text("is_active IS TRUE"),
    )
    op.execute(
        """
        CREATE INDEX ix_memory_facts_embedding_hnsw
        ON user_memory_facts USING hnsw (embedding halfvec_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        WHERE is_active IS TRUE AND embedding IS NOT NULL
        """
    )

    # =========================================================================
    # Domain 5: Tool Audit & Usage Metering
    # =========================================================================
    op.create_table(
        "ai_tool_audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("user_role", sa.String(length=50), nullable=False),
        sa.Column("bot_id", sa.String(length=50), nullable=False),
        sa.Column("tool_name", sa.String(length=100), nullable=False),
        sa.Column("arguments_redacted", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("result_status", sa.String(length=20), nullable=False),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("approved_by", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_tool_audit_logs"),
        sa.ForeignKeyConstraint(["message_id"], ["chat_messages.id"], name="fk_ai_tool_audit_logs_message_id", ondelete="SET NULL"),
        sa.CheckConstraint(
            "result_status IN ('success', 'denied', 'error', 'timeout', 'pending_approval')",
            name="ck_ai_tool_audit_logs_tool_audit_status",
        ),
    )
    op.create_index("ix_tool_audit_user_created", "ai_tool_audit_logs", ["user_id", sa.text("created_at DESC")])

    op.create_table(
        "ai_usage_daily",
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("bot_id", sa.String(length=50), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_cost_usd", sa.Numeric(precision=12, scale=6), server_default="0", nullable=False),
        sa.Column("sum_ttft_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("usage_date", "user_id", "bot_id", "model_name", "provider", name="pk_ai_usage_daily"),
    )

    # =========================================================================
    # Domain 6: Golden Evaluation Suite
    # =========================================================================
    op.create_table(
        "eval_datasets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_eval_datasets"),
        sa.UniqueConstraint("name", name="uq_eval_datasets_name"),
    )

    op.create_table(
        "eval_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("bot_id", sa.String(length=50), nullable=False),
        sa.Column("test_role", sa.String(length=50), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("conversation_history", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("expected_answer", sa.Text(), nullable=False),
        sa.Column("expected_doc_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), server_default=sa.text("'{}'::uuid[]"), nullable=False),
        sa.Column("must_include_terms", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("must_not_include_terms", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("expect_refusal", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_eval_cases"),
        sa.ForeignKeyConstraint(["dataset_id"], ["eval_datasets.id"], name="fk_eval_cases_dataset_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bot_id"], ["ai_bots.id"], name="fk_eval_cases_bot_id", ondelete="RESTRICT"),
    )
    op.create_index(
        "ix_eval_cases_dataset",
        "eval_cases",
        ["dataset_id"],
        postgresql_where=sa.text("is_active IS TRUE"),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("config_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("total_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_cases", sa.Integer(), server_default="0", nullable=False),
        sa.Column("avg_recall_at_5", sa.Float(), nullable=True),
        sa.Column("avg_mrr", sa.Float(), nullable=True),
        sa.Column("avg_faithfulness", sa.Float(), nullable=True),
        sa.Column("avg_relevance", sa.Float(), nullable=True),
        sa.Column("pass_rate", sa.Float(), nullable=True),
        sa.Column("avg_ttft_ms", sa.Integer(), nullable=True),
        sa.Column("total_cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False),
        sa.Column("triggered_by", sa.String(length=100), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_eval_runs"),
        sa.ForeignKeyConstraint(["dataset_id"], ["eval_datasets.id"], name="fk_eval_runs_dataset_id", ondelete="CASCADE"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="ck_eval_runs_eval_runs_status",
        ),
    )

    op.create_table(
        "eval_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actual_answer", sa.Text(), nullable=False),
        sa.Column("retrieved_doc_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), server_default=sa.text("'{}'::uuid[]"), nullable=False),
        sa.Column("recall_at_5", sa.Float(), nullable=True),
        sa.Column("mrr", sa.Float(), nullable=True),
        sa.Column("faithfulness_score", sa.Float(), nullable=True),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column("term_check_passed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("rbac_check_passed", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("overall_passed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("judge_reasoning", sa.Text(), nullable=True),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("total_ms", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=10, scale=6), server_default="0", nullable=False),
        sa.Column("trace_snapshot", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_eval_results"),
        sa.ForeignKeyConstraint(["run_id"], ["eval_runs.id"], name="fk_eval_results_run_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["case_id"], ["eval_cases.id"], name="fk_eval_results_case_id", ondelete="CASCADE"),
    )
    op.create_index("ix_eval_results_run", "eval_results", ["run_id"])


def downgrade() -> None:
    # Drop tables in reverse dependency order
    op.drop_table("eval_results")
    op.drop_table("eval_runs")
    op.drop_table("eval_cases")
    op.drop_table("eval_datasets")

    op.drop_table("ai_usage_daily")
    op.drop_table("ai_tool_audit_logs")

    op.drop_table("user_memory_facts")
    op.drop_table("user_memory_personas")

    op.drop_table("chat_traces")
    op.drop_table("chat_messages")
    op.drop_table("chat_conversations")

    op.drop_table("kb_ingestion_jobs")
    op.drop_table("kb_glossary_terms")
    op.drop_table("kb_chunks")
    op.drop_table("kb_parent_chunks")
    op.drop_table("kb_documents")
    op.drop_table("kb_collections")

    op.drop_constraint("fk_ai_bots_active_prompt_version", "ai_bots", type_="foreignkey")
    op.drop_table("ai_prompt_versions")
    op.drop_table("ai_bots")
    op.drop_table("ai_model_routes")

    op.execute("DROP FUNCTION IF EXISTS public.immutable_unaccent(text)")
