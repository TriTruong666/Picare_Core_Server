from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ChatConversation,
    KbChunk,
    KbCollection,
    KbDocument,
    KbParentChunk,
)
from app.scripts.seed_defaults import seed_all

EXPECTED_TABLES = {
    "ai_model_routes",
    "ai_bots",
    "ai_prompt_versions",
    "kb_collections",
    "kb_documents",
    "kb_parent_chunks",
    "kb_chunks",
    "kb_glossary_terms",
    "kb_ingestion_jobs",
    "chat_conversations",
    "chat_messages",
    "chat_traces",
    "user_memory_personas",
    "user_memory_facts",
    "ai_tool_audit_logs",
    "ai_usage_daily",
    "eval_datasets",
    "eval_cases",
    "eval_runs",
    "eval_results",
}

EXPECTED_INDEXES = {
    "ix_ai_bots_allowed_roles",
    "ix_kb_chunks_embedding_hnsw",
    "ix_kb_chunks_fts_vi_gin",
    "ix_kb_chunks_fts_unaccent_gin",
    "ix_kb_chunks_trgm",
    "ix_kb_chunks_allowed_roles_gin",
    "ix_memory_facts_embedding_hnsw",
    "uq_kb_documents_collection_checksum_latest",
}


async def test_all_tables_and_indexes_exist(db_session: AsyncSession):
    rows = (
        await db_session.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
            )
        )
    ).scalars().all()
    assert EXPECTED_TABLES.issubset(set(rows))

    idx_rows = (
        await db_session.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        )
    ).scalars().all()
    assert EXPECTED_INDEXES.issubset(set(idx_rows))


async def test_immutable_unaccent_vietnamese(db_session: AsyncSession):
    result = await db_session.scalar(
        text("SELECT public.immutable_unaccent('Phụ lục cam kết trách nhiệm Livestream')")
    )
    assert result == "Phu luc cam ket trach nhiem Livestream"


async def test_halfvec_embedding_and_dual_fts_generated_columns(db_session: AsyncSession):
    collection = (
        await db_session.execute(
            select(KbCollection).where(KbCollection.slug == "sales-ecom-playbook")
        )
    ).scalar_one()

    checksum = hashlib.sha256(f"test-doc-{uuid.uuid4()}".encode()).hexdigest()
    doc = KbDocument(
        collection_id=collection.id,
        title="Phụ lục Cam kết Livestream Test",
        doc_code="004/07/2026/PLCKTNLIVESTREAM/PIC",
        file_name="livestream_test.pdf",
        s3_key=f"picare-intelligent/test/{uuid.uuid4()}.pdf",
        mime_type="application/pdf",
        file_ext="pdf",
        file_size_bytes=1024,
        checksum_sha256=checksum,
        status="indexed",
        department="sales",
        allowed_roles=["ceo", "admin", "sales", "marketing_ecom"],
        uploaded_by="test-runner",
    )
    db_session.add(doc)
    await db_session.flush()

    parent = KbParentChunk(
        document_id=doc.id,
        parent_index=0,
        section_path="IV. Nhóm từ cấm về công dụng mỹ phẩm",
        heading="IV. Nhóm từ cấm về công dụng mỹ phẩm",
        content_md="Không được phát biểu: Trị mụn, Trị nám, Thay thế thuốc.",
        page_start=2,
        page_end=2,
        token_count=20,
    )
    db_session.add(parent)
    await db_session.flush()

    vec = [0.0] * 1536
    vec[0] = 1.0
    chunk = KbChunk(
        document_id=doc.id,
        parent_chunk_id=parent.id,
        collection_id=collection.id,
        chunk_index=0,
        raw_content="Không được phát biểu: Trị mụn, Trị nám, Thay thế thuốc.",
        contextual_header="[Phụ lục Livestream | Mục IV: Từ cấm về công dụng mỹ phẩm]",
        enriched_content=(
            "[Phụ lục Livestream | Mục IV: Từ cấm về công dụng mỹ phẩm]\n\n"
            "Không được phát biểu: Trị mụn, Trị nám, Thay thế thuốc."
        ),
        embedding=vec,
        embedding_model="gemini-embedding-001",
        embedding_dim=1536,
        allowed_roles=["ceo", "admin", "sales", "marketing_ecom"],
        department="sales",
        page_number=2,
        section_path="IV. Nhóm từ cấm về công dụng mỹ phẩm",
        token_count=35,
    )
    db_session.add(chunk)
    await db_session.flush()

    # Query accented FTS, unaccented FTS, and HALFVEC cosine similarity
    hit = (
        await db_session.execute(
            text(
                """
                SELECT
                    id,
                    1.0 - (embedding <=> CAST(:qvec AS halfvec(1536))) AS sim
                FROM kb_chunks
                WHERE id = :cid
                  AND fts_vi @@ to_tsquery('simple', 'livestream & mụn')
                  AND fts_unaccent @@ to_tsquery('simple', 'tri & mun & nam')
                  AND allowed_roles && ARRAY['sales']::text[]
                """
            ),
            {"qvec": str(vec), "cid": chunk.id},
        )
    ).first()
    assert hit is not None
    assert float(hit.sim) > 0.99

    await db_session.rollback()


async def test_simulated_role_constraint_blocks_mobile_channel(db_session: AsyncSession):
    bad_conv = ChatConversation(
        user_id="u-1",
        user_role="admin",
        bot_id="prototype-1",
        source_channel="mobile",
        simulated_role="ceo",
    )
    db_session.add(bad_conv)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    good_conv = ChatConversation(
        user_id="u-1",
        user_role="admin",
        bot_id="prototype-1",
        source_channel="hub_playground",
        simulated_role="ceo",
    )
    db_session.add(good_conv)
    await db_session.flush()
    await db_session.rollback()


async def test_document_checksum_partial_unique_allows_versioning(db_session: AsyncSession):
    collection = (
        await db_session.execute(
            select(KbCollection).where(KbCollection.slug == "company-general")
        )
    ).scalar_one()
    same_checksum = hashlib.sha256(f"versioned-{uuid.uuid4()}".encode()).hexdigest()

    v1 = KbDocument(
        collection_id=collection.id,
        title="Policy v1",
        file_name="policy_v1.pdf",
        s3_key=f"picare-intelligent/test/{uuid.uuid4()}.pdf",
        mime_type="application/pdf",
        file_ext="pdf",
        file_size_bytes=512,
        checksum_sha256=same_checksum,
        version=1,
        is_latest=False,
        department="general",
        allowed_roles=["ceo", "admin", "intern"],
        uploaded_by="test",
    )
    v2 = KbDocument(
        collection_id=collection.id,
        title="Policy v2",
        file_name="policy_v2.pdf",
        s3_key=f"picare-intelligent/test/{uuid.uuid4()}.pdf",
        mime_type="application/pdf",
        file_ext="pdf",
        file_size_bytes=512,
        checksum_sha256=same_checksum,
        version=2,
        is_latest=True,
        department="general",
        allowed_roles=["ceo", "admin", "intern"],
        uploaded_by="test",
    )
    db_session.add_all([v1, v2])
    await db_session.flush()

    dup_latest = KbDocument(
        collection_id=collection.id,
        title="Policy v2 dup",
        file_name="policy_v2_dup.pdf",
        s3_key=f"picare-intelligent/test/{uuid.uuid4()}.pdf",
        mime_type="application/pdf",
        file_ext="pdf",
        file_size_bytes=512,
        checksum_sha256=same_checksum,
        version=3,
        is_latest=True,
        department="general",
        allowed_roles=["ceo", "admin", "intern"],
        uploaded_by="test",
    )
    db_session.add(dup_latest)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_seed_defaults_is_strictly_idempotent(db_session: AsyncSession):
    counts_second_run = await seed_all(db_session)
    assert counts_second_run == {
        "routes": 0,
        "bots": 0,
        "prompts": 0,
        "collections": 0,
        "glossary": 0,
    }


async def test_arq_ping_worker_task(db_engine, fake_redis):
    from app.worker import ping_worker

    result = await ping_worker({"db_engine": db_engine, "redis": fake_redis})
    assert result["worker"] == "ready"
    assert result["database_ok"] is True
    assert result["redis_ok"] is True
