"""Idempotent seeder for Picare Office Mobile App Guide KB, Glossary, and Bot Prompts.

Run inside core_ai environment:
    uv run python -m app.scripts.seed_mobile_app_guide_kb [--force]

Actions:
1. Ensures the `mobile-app-guide` KB collection exists (`visibility='public'`, all roles).
2. Upserts the 4 Mobile Glossary terms (`Pinote`, `Pisocial`, `Pimory`, `Picare Intelligence`).
3. Appends `"mobile-app-guide"` to `default_collection_slugs` on all 5 active bots
   (`prototype-1`..`prototype-5`) and refreshes `formatting_contract` on their active
   published prompt versions to include Rule 9 (Mobile App Guide & 1-Tap Navigation).
4. Ingests & embeds `app/data/picare_office_mobile_guide.md` (`doc_code='PICARE-MOBILE-GUIDE-V1'`)
   with real `gemini-embedding-001` 1536-dim vectors into `kb_documents` / `kb_chunks`.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import build_async_engine, build_session_factory
from app.models import (
    AiBot,
    AiPromptVersion,
    KbCollection,
    KbDocument,
    KbGlossaryTerm,
)
from app.scripts.seed_defaults import (
    ALL_CANONICAL_ROLES,
    GLOSSARY_SEED,
    SHARED_FORMATTING_CONTRACT,
)
from app.services.knowledge_ingestion import (
    parse_uploaded_file,
    persist_document_chunks,
)

COLLECTION_SLUG = "mobile-app-guide"
DOC_CODE = "PICARE-MOBILE-GUIDE-V1"
DOC_TITLE = "Sổ tay Hướng dẫn Sử dụng & Bản đồ Màn hình Picare Office Mobile"
DOC_FILE_NAME = "PICARE_OFFICE_MOBILE_AI_KNOWLEDGE_BASE.md"
DOC_S3_KEY = "seed/mobile-app-guide/PICARE_OFFICE_MOBILE_AI_KNOWLEDGE_BASE.md"

_GUIDE_PATH = Path(__file__).resolve().parent.parent / "data" / "picare_office_mobile_guide.md"


async def _ensure_collection(db: AsyncSession) -> KbCollection:
    existing = (
        await db.execute(select(KbCollection).where(KbCollection.slug == COLLECTION_SLUG))
    ).scalar_one_or_none()
    if existing is not None:
        existing.is_active = True
        existing.visibility = "public"
        existing.allowed_roles = list(ALL_CANONICAL_ROLES)
        await db.flush()
        return existing

    col = KbCollection(
        slug=COLLECTION_SLUG,
        name="Hướng dẫn Picare Office Mobile",
        description=(
            "Sổ tay màn hình, đường dẫn Expo Router, quy trình thao tác từng bước và phân quyền "
            "RBAC của ứng dụng Picare Office Mobile."
        ),
        department="general",
        visibility="public",
        allowed_roles=list(ALL_CANONICAL_ROLES),
        residency_policy="cloud_allowed",
        is_active=True,
        created_by="seed:mobile_app_guide",
    )
    db.add(col)
    await db.flush()
    return col


async def _sync_mobile_glossary(db: AsyncSession) -> int:
    target_terms = {"Pinote", "Pisocial", "Pimory", "Picare Intelligence"}
    inserted = 0
    for item in GLOSSARY_SEED:
        if item["term"] not in target_terms:
            continue
        existing = (
            await db.execute(
                select(KbGlossaryTerm).where(KbGlossaryTerm.term == item["term"])
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                KbGlossaryTerm(
                    term=item["term"],
                    synonyms=list(item.get("synonyms") or []),
                    expansion=item["expansion"],
                    department=item.get("department") or "general",
                    is_active=True,
                    created_by="seed:mobile_app_guide",
                )
            )
            inserted += 1
        else:
            existing.synonyms = list(item.get("synonyms") or [])
            existing.expansion = item["expansion"]
            existing.department = item.get("department") or existing.department
            existing.is_active = True
    await db.flush()
    return inserted


async def _sync_bots_and_prompts(db: AsyncSession) -> tuple[int, int]:
    bots = list((await db.execute(select(AiBot).where(AiBot.is_active.is_(True)))).scalars().all())
    bots_updated = 0
    prompts_updated = 0

    for bot in bots:
        slugs = list(bot.default_collection_slugs or [])
        if COLLECTION_SLUG not in slugs:
            slugs.append(COLLECTION_SLUG)
            bot.default_collection_slugs = slugs
            bots_updated += 1

        if bot.active_prompt_version_id is not None:
            pv = (
                await db.execute(
                    select(AiPromptVersion).where(
                        AiPromptVersion.id == bot.active_prompt_version_id
                    )
                )
            ).scalar_one_or_none()
            if pv is not None and pv.formatting_contract != SHARED_FORMATTING_CONTRACT:
                pv.formatting_contract = SHARED_FORMATTING_CONTRACT
                prompts_updated += 1

    await db.flush()
    return bots_updated, prompts_updated


async def _upsert_and_embed_guide_document(
    db: AsyncSession,
    *,
    collection: KbCollection,
    force: bool = False,
) -> dict[str, object]:
    if not _GUIDE_PATH.exists():
        raise FileNotFoundError(f"Mobile guide markdown not found at {_GUIDE_PATH}")

    raw_bytes = _GUIDE_PATH.read_bytes()
    checksum = hashlib.sha256(raw_bytes).hexdigest()

    existing_doc = (
        await db.execute(
            select(KbDocument).where(
                KbDocument.collection_id == collection.id,
                KbDocument.doc_code == DOC_CODE,
                KbDocument.is_latest.is_(True),
            )
        )
    ).scalar_one_or_none()

    if (
        existing_doc is not None
        and not force
        and existing_doc.checksum_sha256 == checksum
        and existing_doc.status == "indexed"
        and existing_doc.child_chunk_count > 0
        and (existing_doc.meta or {}).get("has_vectors") is True
    ):
        return {
            "action": "skipped_up_to_date",
            "document_id": str(existing_doc.id),
            "parent_chunks": existing_doc.parent_chunk_count,
            "child_chunks": existing_doc.child_chunk_count,
            "has_vectors": True,
        }

    settings = get_settings()
    parsed = await parse_uploaded_file(
        raw_bytes=raw_bytes,
        file_name=DOC_FILE_NAME,
        file_ext="md",
        force_ocr=False,
        settings=settings,
    )

    if existing_doc is None:
        doc = KbDocument(
            collection_id=collection.id,
            title=DOC_TITLE,
            doc_code=DOC_CODE,
            file_name=DOC_FILE_NAME,
            s3_key=DOC_S3_KEY,
            mime_type="text/markdown",
            file_ext="md",
            file_size_bytes=len(raw_bytes),
            checksum_sha256=checksum,
            status="uploaded",
            version=1,
            is_latest=True,
            department="general",
            allowed_roles=list(ALL_CANONICAL_ROLES),
            residency_policy="cloud_allowed",
            tags=["mobile-app", "guide", "routes", "screens", "rbac", "pinote"],
            uploaded_by="seed:mobile_app_guide",
        )
        db.add(doc)
        await db.flush()
        action = "created_and_indexed"
    else:
        existing_doc.title = DOC_TITLE
        existing_doc.file_name = DOC_FILE_NAME
        existing_doc.file_size_bytes = len(raw_bytes)
        existing_doc.checksum_sha256 = checksum
        existing_doc.version = (existing_doc.version or 1) + 1
        existing_doc.allowed_roles = list(ALL_CANONICAL_ROLES)
        existing_doc.tags = ["mobile-app", "guide", "routes", "screens", "rbac", "pinote"]
        doc = existing_doc
        await db.flush()
        action = "updated_and_reindexed"

    job = await persist_document_chunks(
        db,
        doc=doc,
        collection=collection,
        parsed=parsed,
        triggered_by="seed:mobile_app_guide",
        settings=settings,
    )
    return {
        "action": action,
        "document_id": str(doc.id),
        "pages": doc.page_count,
        "parent_chunks": doc.parent_chunk_count,
        "child_chunks": doc.child_chunk_count,
        "tokens_embedded": job.total_tokens_embedded,
        "has_vectors": bool((doc.meta or {}).get("has_vectors")),
    }


async def run_seed(*, force: bool = False) -> dict[str, object]:
    settings = get_settings()
    engine = build_async_engine(settings)
    session_factory = build_session_factory(engine)
    try:
        async with session_factory() as db:
            collection = await _ensure_collection(db)
            glossary_inserted = await _sync_mobile_glossary(db)
            bots_updated, prompts_updated = await _sync_bots_and_prompts(db)
            doc_result = await _upsert_and_embed_guide_document(
                db, collection=collection, force=force
            )
            await db.commit()
            return {
                "collection_slug": collection.slug,
                "glossary_inserted": glossary_inserted,
                "bots_updated": bots_updated,
                "prompts_updated": prompts_updated,
                "document": doc_result,
            }
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Picare Office Mobile Guide KB & bot prompts")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-chunking and re-embedding even if checksum matches",
    )
    args = parser.parse_args()
    summary = asyncio.run(run_seed(force=args.force))
    print(f"[seed_mobile_app_guide_kb] DONE: {summary}")


if __name__ == "__main__":
    main()
