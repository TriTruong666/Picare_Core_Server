from __future__ import annotations

import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    CanonicalRole,
    Principal,
    get_current_principal,
    normalize_role,
    require_playground_admin,
)
from app.core.database import get_db
from app.core.response import ApiError, success_response
from app.models.chat import ChatMessage
from app.models.knowledge import (
    KbChunk,
    KbCollection,
    KbDocument,
    KbGlossaryTerm,
    KbParentChunk,
)
from app.services.chat_uploads import load_staged_upload, load_staged_upload_bytes
from app.services.knowledge_ingestion import (
    EMBEDDING_MODEL_NAME,
    ParsedDocumentResult,
    ParsedPage,
    embed_texts_gemini,
    estimate_tokens,
    format_kb_document_dict,
    hybrid_search_kb,
    infer_smart_document_metadata,
    normalize_nfc,
    parse_uploaded_file,
    parse_vn_date,
    persist_document_chunks,
    store_binary_object,
)

router = APIRouter(prefix="/kb", tags=["Knowledge Studio"])

_ALLOWED_EXTS = {"pdf", "docx", "xlsx", "md", "txt", "csv", "tsv", "json"}


class KbDocumentPatchRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    doc_code: str | None = Field(default=None, max_length=120)
    effective_from: str | None = Field(default=None, max_length=30)
    collection_slug: str | None = Field(default=None, max_length=100)
    allowed_roles: list[str] | None = None


class KbChunkPatchRequest(BaseModel):
    contextual_header: str = Field(min_length=1, max_length=1000)
    raw_content: str = Field(min_length=1, max_length=12000)


class KbReindexRequest(BaseModel):
    force_ocr: bool = False


class KbPromoteUploadRequest(BaseModel):
    upload_id: str = Field(min_length=8, max_length=100)
    title: str | None = Field(default=None, max_length=300)
    collection_slug: str = Field(default="company-general", max_length=100)
    doc_code: str | None = Field(default=None, max_length=120)
    effective_from: str | None = Field(default=None, max_length=30)
    message_id: uuid.UUID | None = None


class KbRetrievalTestRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    simulate_role: str | None = Field(default=None, max_length=40)
    collection_slug: str | None = Field(default=None, max_length=100)
    vector_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    min_score: float = Field(default=0.14, ge=0.0, le=1.0)
    limit: int = Field(default=12, ge=1, le=30)


async def _load_document_full(
    db: AsyncSession,
    doc: KbDocument,
    collection_slug: str,
) -> dict[str, Any]:
    parents = (
        await db.execute(
            select(KbParentChunk)
            .where(KbParentChunk.document_id == doc.id)
            .order_by(KbParentChunk.parent_index.asc())
        )
    ).scalars().all()
    chunks = (
        await db.execute(
            select(KbChunk)
            .where(KbChunk.document_id == doc.id)
            .order_by(KbChunk.chunk_index.asc())
        )
    ).scalars().all()
    chunks_by_parent: dict[uuid.UUID, list[KbChunk]] = {}
    for c in chunks:
        chunks_by_parent.setdefault(c.parent_chunk_id, []).append(c)
    return format_kb_document_dict(
        doc,
        collection_slug,
        parents=list(parents),
        chunks_by_parent=chunks_by_parent,
    )


@router.get("/collections", summary="Danh sách bộ sưu tập Kho tri thức kèm số lượng tài liệu")
async def list_kb_collections(
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    cols = (
        await db.execute(
            select(KbCollection)
            .where(KbCollection.is_active.is_(True))
            .order_by(KbCollection.name.asc())
        )
    ).scalars().all()

    stats_rows = (
        await db.execute(
            select(
                KbDocument.collection_id,
                func.count(KbDocument.id).label("doc_count"),
                func.coalesce(func.sum(KbDocument.child_chunk_count), 0).label("chunk_count"),
            )
            .where(KbDocument.is_latest.is_(True))
            .group_by(KbDocument.collection_id)
        )
    ).all()
    stats_map = {r.collection_id: (int(r.doc_count), int(r.chunk_count)) for r in stats_rows}

    items = []
    for col in cols:
        if (
            not principal.is_playground_admin
            and principal.canonical_role not in (col.allowed_roles or [])
        ):
            continue
        doc_count, chunk_count = stats_map.get(col.id, (0, 0))
        items.append(
            {
                "id": str(col.id),
                "slug": col.slug,
                "name": col.name,
                "description": col.description,
                "department": col.department,
                "visibility": col.visibility,
                "allowedRoles": list(col.allowed_roles or []),
                "residency": col.residency_policy,
                "docCount": doc_count,
                "chunkCount": chunk_count,
            }
        )
    return success_response(data={"items": items})


@router.get("/documents", summary="Danh sách tài liệu thật trong Kho tri thức")
async def list_kb_documents(
    collection_slug: str | None = Query(default=None),
    include_chunks: bool = Query(default=False),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    cols = (await db.execute(select(KbCollection))).scalars().all()
    col_by_id = {c.id: c for c in cols}
    col_by_slug = {c.slug: c for c in cols}

    stmt = (
        select(KbDocument)
        .where(KbDocument.is_latest.is_(True))
        .order_by(KbDocument.updated_at.desc(), KbDocument.created_at.desc())
    )
    if collection_slug and collection_slug != "all":
        target_col = col_by_slug.get(collection_slug)
        if target_col is None:
            return success_response(data={"items": []})
        stmt = stmt.where(KbDocument.collection_id == target_col.id)

    docs = (await db.execute(stmt)).scalars().all()
    items: list[dict[str, Any]] = []
    for doc in docs:
        if (
            not principal.is_playground_admin
            and principal.canonical_role not in (doc.allowed_roles or [])
        ):
            continue
        col = col_by_id.get(doc.collection_id)
        slug = col.slug if col else "company-general"
        if include_chunks:
            items.append(await _load_document_full(db, doc, slug))
        else:
            items.append(format_kb_document_dict(doc, slug))

    return success_response(data={"items": items})


@router.get(
    "/documents/{document_id}",
    summary="Chi tiết 1 tài liệu kèm toàn bộ Parent-Child Chunks",
)
async def get_kb_document(
    document_id: uuid.UUID,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    doc = await db.get(KbDocument, document_id)
    if doc is None:
        raise ApiError("Không tìm thấy tài liệu.", status_code=404, code="ERR_AI_NOT_FOUND")
    if (
        not principal.is_playground_admin
        and principal.canonical_role not in (doc.allowed_roles or [])
    ):
        raise ApiError(
            "Bạn không có quyền xem tài liệu này.",
            status_code=403,
            code="ERR_AI_FORBIDDEN",
        )
    col = await db.get(KbCollection, doc.collection_id)
    slug = col.slug if col else "company-general"
    return success_response(data=await _load_document_full(db, doc, slug))


@router.post(
    "/documents/upload",
    summary="Tải lên S3 Private, bóc tách & lập chỉ mục vector vào Postgres",
)
async def upload_kb_document(
    request: Request,
    collection_slug: str = Form(default="company-general"),
    title: str = Form(default=""),
    doc_code: str = Form(default=""),
    effective_from: str = Form(default=""),
    force_ocr: bool = Form(default=False),
    file_name_override: str = Form(default=""),
    sample_markdown: str = Form(default=""),
    file: UploadFile | None = File(default=None),
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    col = (
        await db.execute(select(KbCollection).where(KbCollection.slug == collection_slug))
    ).scalar_one_or_none()
    if col is None:
        col = (
            await db.execute(select(KbCollection).order_by(KbCollection.slug.asc()).limit(1))
        ).scalar_one_or_none()
    if col is None:
        raise ApiError(
            "Chưa có bộ sưu tập Kho tri thức.",
            status_code=400,
            code="ERR_AI_BAD_REQUEST",
        )

    if file is not None:
        raw_bytes = await file.read()
        if len(raw_bytes) > 20 * 1024 * 1024:
            raise ApiError(
                "Tệp vượt quá giới hạn 20 MB.",
                status_code=413,
                code="ERR_AI_PAYLOAD_TOO_LARGE",
            )
        resolved_file_name = normalize_nfc(
            (file.filename or file_name_override or "tai_lieu.md").strip()
        )
        mime_type = file.content_type or "application/octet-stream"
    elif sample_markdown.strip():
        raw_bytes = normalize_nfc(sample_markdown.strip()).encode("utf-8")
        resolved_file_name = normalize_nfc((file_name_override or "tai_lieu_mau.md").strip())
        mime_type = "text/markdown"
    else:
        raise ApiError(
            "Vui lòng chọn tệp tải lên hoặc tài liệu mẫu hợp lệ.",
            status_code=400,
            code="ERR_AI_BAD_REQUEST",
        )

    raw_ext = resolved_file_name.rsplit(".", 1)[-1].lower() if "." in resolved_file_name else "md"
    if raw_ext not in _ALLOWED_EXTS:
        raw_ext = "md"

    checksum = hashlib.sha256(raw_bytes).hexdigest()
    settings = request.app.state.settings
    storage_client = getattr(request.app.state, "storage_client", None)

    if file is not None:
        parsed = await parse_uploaded_file(
            raw_bytes=raw_bytes,
            file_name=resolved_file_name,
            file_ext=raw_ext,
            force_ocr=force_ocr,
            settings=settings,
        )
    else:
        parsed = ParsedDocumentResult(
            pages=[ParsedPage(page_number=1, markdown=normalize_nfc(sample_markdown.strip()))],
            parse_engine="picare-sample-md",
        )

    inferred_title, _ = infer_smart_document_metadata(
        file_name=resolved_file_name,
        pages=parsed.pages,
    )
    clean_title = normalize_nfc(title.strip()) or inferred_title

    # Upload raw binary to Private S3 via CoreS3GrpcClient (with local fallback in dev)
    s3_folder = f"{settings.STORAGE_DOCUMENT_FOLDER.rstrip('/')}/{col.slug}"
    s3_key, storage_backend = await store_binary_object(
        storage_client=storage_client,
        settings=settings,
        data=raw_bytes,
        original_name=f"{checksum[:12]}_{resolved_file_name[:120]}",
        mime_type=mime_type,
        folder=s3_folder,
        uploaded_by=admin.user_id,
        description=f"KB Document: {clean_title[:160]}",
    )

    existing_same = (
        await db.execute(
            select(KbDocument).where(
                KbDocument.collection_id == col.id,
                KbDocument.checksum_sha256 == checksum,
                KbDocument.is_latest.is_(True),
            )
        )
    ).scalar_one_or_none()

    next_version = 1
    if existing_same is not None:
        next_version = int(existing_same.version) + 1
        existing_same.is_latest = False
        await db.execute(
            update(KbChunk)
            .where(KbChunk.document_id == existing_same.id)
            .values(is_latest=False, is_active=False)
        )
        await db.flush()

    doc = KbDocument(
        collection_id=col.id,
        title=clean_title[:300],
        doc_code=doc_code.strip()[:120] or None,
        file_name=resolved_file_name[:300],
        s3_key=s3_key[:500],
        mime_type=mime_type[:150],
        file_ext=raw_ext,
        file_size_bytes=len(raw_bytes),
        checksum_sha256=checksum,
        status="parsing",
        version=next_version,
        is_latest=True,
        effective_from=parse_vn_date(effective_from),
        department=col.department,
        allowed_roles=list(col.allowed_roles or ["ceo", "admin"]),
        residency_policy=col.residency_policy,
        uploaded_by=admin.user_id,
        meta={"storage_backend": storage_backend},
    )
    db.add(doc)
    await db.flush()

    if existing_same is not None:
        existing_same.superseded_by_id = doc.id

    await persist_document_chunks(
        db,
        doc=doc,
        collection=col,
        parsed=parsed,
        triggered_by=admin.user_id,
        settings=settings,
    )
    await db.commit()
    await db.refresh(doc)

    return success_response(data=await _load_document_full(db, doc, col.slug))


@router.post(
    "/documents/promote-upload",
    summary="Nạp tài liệu đã tải lên từ khung chat vào Bộ não Công ty (S3 + Chunk + Vector)",
)
async def promote_chat_upload_to_kb(
    payload: KbPromoteUploadRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    settings = request.app.state.settings
    redis = getattr(request.app.state, "redis", None)
    storage_client = getattr(request.app.state, "storage_client", None)

    staged = await load_staged_upload(
        upload_id=payload.upload_id,
        user_id=principal.user_id,
        is_admin=principal.is_playground_admin,
        settings=settings,
        redis=redis,
    )
    if staged is None:
        raise ApiError(
            "Không tìm thấy tệp tạm trong phiên chat (hoặc đã hết hạn 24h).",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    col = (
        await db.execute(select(KbCollection).where(KbCollection.slug == payload.collection_slug))
    ).scalar_one_or_none()
    if col is None:
        col = (
            await db.execute(select(KbCollection).where(KbCollection.slug == "company-general"))
        ).scalar_one_or_none()
    if col is None:
        raise ApiError(
            "Chưa có bộ sưu tập Kho tri thức hợp lệ.",
            status_code=400,
            code="ERR_AI_BAD_REQUEST",
        )

    raw_bytes = await load_staged_upload_bytes(
        meta=staged,
        settings=settings,
        storage_client=storage_client,
    )
    if raw_bytes is None:
        fallback_text = str(staged.get("full_markdown") or staged.get("preview") or "").strip()
        raw_bytes = fallback_text.encode("utf-8")

    file_name = normalize_nfc(str(staged.get("name") or "tai_lieu_chat.md"))
    raw_ext = str(staged.get("extension") or "md").lower()
    if raw_ext not in _ALLOWED_EXTS:
        raw_ext = "md"
    mime_type = str(staged.get("mime_type") or "application/octet-stream")
    checksum = hashlib.sha256(raw_bytes).hexdigest()

    stored_pages = staged.get("pages") or []
    if stored_pages:
        parsed = ParsedDocumentResult(
            pages=[
                ParsedPage(
                    page_number=int(p.get("pageNumber") or idx),
                    markdown=normalize_nfc(str(p.get("markdown") or "")),
                    used_ocr=bool(p.get("usedOcr")),
                    ocr_engine=p.get("ocrEngine"),
                )
                for idx, p in enumerate(stored_pages, start=1)
            ],
            parse_engine=str(staged.get("parse_engine") or "chat-promoted"),
            ocr_pages_count=int(staged.get("ocr_pages_count") or 0),
        )
    else:
        parsed = await parse_uploaded_file(
            raw_bytes=raw_bytes,
            file_name=file_name,
            file_ext=raw_ext,
            force_ocr=False,
            settings=settings,
        )

    inferred_title, _ = infer_smart_document_metadata(file_name=file_name, pages=parsed.pages)
    clean_title = normalize_nfc(
        (payload.title or "").strip()
        or str(staged.get("suggested_title") or "").strip()
        or inferred_title
    )

    s3_folder = f"{settings.STORAGE_DOCUMENT_FOLDER.rstrip('/')}/{col.slug}"
    s3_key, storage_backend = await store_binary_object(
        storage_client=storage_client,
        settings=settings,
        data=raw_bytes,
        original_name=f"{checksum[:12]}_{file_name[:120]}",
        mime_type=mime_type,
        folder=s3_folder,
        uploaded_by=principal.user_id,
        description=f"Promoted from chat: {clean_title[:160]}",
    )

    existing_same = (
        await db.execute(
            select(KbDocument).where(
                KbDocument.collection_id == col.id,
                KbDocument.checksum_sha256 == checksum,
                KbDocument.is_latest.is_(True),
            )
        )
    ).scalar_one_or_none()

    next_version = 1
    if existing_same is not None:
        next_version = int(existing_same.version) + 1
        existing_same.is_latest = False
        await db.execute(
            update(KbChunk)
            .where(KbChunk.document_id == existing_same.id)
            .values(is_latest=False, is_active=False)
        )
        await db.flush()

    doc = KbDocument(
        collection_id=col.id,
        title=clean_title[:300],
        doc_code=(payload.doc_code or "").strip()[:120] or None,
        file_name=file_name[:300],
        s3_key=s3_key[:500],
        mime_type=mime_type[:150],
        file_ext=raw_ext,
        file_size_bytes=len(raw_bytes),
        checksum_sha256=checksum,
        status="parsing",
        version=next_version,
        is_latest=True,
        effective_from=parse_vn_date(payload.effective_from),
        department=col.department,
        allowed_roles=list(col.allowed_roles or ["ceo", "admin"]),
        residency_policy=col.residency_policy,
        uploaded_by=principal.user_id,
        meta={"storage_backend": storage_backend, "promoted_from_chat": True},
    )
    db.add(doc)
    await db.flush()

    if existing_same is not None:
        existing_same.superseded_by_id = doc.id

    await persist_document_chunks(
        db,
        doc=doc,
        collection=col,
        parsed=parsed,
        triggered_by=principal.user_id,
        settings=settings,
    )

    # Mark the originating chat message's kb_save_prompt card as saved!
    if payload.message_id is not None:
        msg = await db.get(ChatMessage, payload.message_id)
        if msg is not None and isinstance(msg.attachments, list):
            updated_atts = []
            for att in msg.attachments:
                if (
                    isinstance(att, dict)
                    and att.get("kind") == "kb_save_prompt"
                    and str(att.get("upload_id", "")) == payload.upload_id
                ):
                    updated_atts.append(
                        {
                            **att,
                            "saved": True,
                            "saved_document_id": str(doc.id),
                            "saved_title": doc.title,
                            "saved_collection_slug": col.slug,
                            "saved_chunk_count": doc.child_chunk_count,
                        }
                    )
                else:
                    updated_atts.append(att)
            msg.attachments = updated_atts

    await db.commit()
    await db.refresh(doc)
    return success_response(data=await _load_document_full(db, doc, col.slug))


@router.post(
    "/retrieval/test",
    summary="Retrieval Lab — Kiểm thử truy xuất Hybrid Vector + FTS + RRF không tốn tiền LLM",
)
async def test_kb_retrieval(
    payload: KbRetrievalTestRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    effective_role: CanonicalRole = (
        normalize_role(payload.simulate_role)
        if payload.simulate_role and principal.is_playground_admin
        else principal.canonical_role
    )
    settings = request.app.state.settings
    diag = await hybrid_search_kb(
        db,
        query=payload.query,
        effective_role=effective_role,
        settings=settings,
        collection_slug=payload.collection_slug,
        vector_weight=payload.vector_weight,
        min_score=payload.min_score,
        limit=payload.limit,
    )

    def serialize_hit(h) -> dict[str, Any]:
        return {
            "chunk_id": h.chunk_id,
            "document_id": h.document_id,
            "doc_title": h.document_title,
            "doc_code": h.doc_code or "",
            "collection_slug": h.collection_slug,
            "department": h.department,
            "page_number": h.page_number or 1,
            "section_path": h.section_path,
            "contextual_header": h.contextual_header,
            "raw_content": h.raw_content,
            "snippet": h.raw_content[:260],
            "vector_score": h.vector_score,
            "fts_score": h.fts_score,
            "trgm_score": h.trgm_score,
            "rrf_score": h.rrf_score,
            "final_score": h.score,
            "passed_cutoff": h.score >= payload.min_score,
            "allowed_roles": h.allowed_roles,
        }

    return success_response(
        data={
            "effective_role": effective_role,
            "normalized_query": diag.normalized_query,
            "keywords_extracted": diag.keywords_extracted,
            "has_vector_embedding": diag.has_vector_embedding,
            "llm_cost_usd": 0.0,
            "latency_ms": {
                "embed": diag.embed_ms,
                "sql": diag.sql_ms,
                "total": diag.total_ms,
            },
            "stats": {
                "total_chunks_in_kb": diag.total_chunks_in_kb,
                "authorized_chunks": diag.authorized_chunks_count,
                "blocked_by_rbac": diag.blocked_by_rbac_count,
                "passed_cutoff": len(diag.final_hits),
            },
            "vector_hits": [serialize_hit(h) for h in diag.vector_hits],
            "fts_hits": [serialize_hit(h) for h in diag.fts_hits],
            "rrf_hits": [serialize_hit(h) for h in diag.rrf_hits],
            "final_hits": [serialize_hit(h) for h in diag.final_hits],
        }
    )


@router.patch("/documents/{document_id}", summary="Cập nhật metadata & phân quyền RBAC tài liệu")
async def patch_kb_document(
    document_id: uuid.UUID,
    payload: KbDocumentPatchRequest,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    doc = await db.get(KbDocument, document_id)
    if doc is None:
        raise ApiError("Không tìm thấy tài liệu.", status_code=404, code="ERR_AI_NOT_FOUND")

    col = await db.get(KbCollection, doc.collection_id)
    if payload.collection_slug:
        next_col = (
            await db.execute(
                select(KbCollection).where(KbCollection.slug == payload.collection_slug)
            )
        ).scalar_one_or_none()
        if next_col is not None:
            col = next_col
            doc.collection_id = next_col.id
            doc.department = next_col.department
            doc.residency_policy = next_col.residency_policy

    if payload.title is not None and payload.title.strip():
        doc.title = normalize_nfc(payload.title.strip())[:300]
    if payload.doc_code is not None:
        doc.doc_code = payload.doc_code.strip()[:120] or None
    if payload.effective_from is not None:
        doc.effective_from = parse_vn_date(payload.effective_from)
    if payload.allowed_roles is not None and len(payload.allowed_roles) > 0:
        doc.allowed_roles = list(dict.fromkeys(payload.allowed_roles))

    await db.execute(
        update(KbChunk)
        .where(KbChunk.document_id == doc.id)
        .values(
            collection_id=doc.collection_id,
            department=doc.department,
            residency_policy=doc.residency_policy,
            allowed_roles=list(doc.allowed_roles),
        )
    )
    await db.commit()
    await db.refresh(doc)
    slug = col.slug if col else "company-general"
    return success_response(data=await _load_document_full(db, doc, slug))


@router.post("/documents/{document_id}/reindex", summary="Lập chỉ mục & nhúng vector lại tài liệu")
async def reindex_kb_document(
    document_id: uuid.UUID,
    payload: KbReindexRequest,
    request: Request,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    doc = await db.get(KbDocument, document_id)
    if doc is None:
        raise ApiError("Không tìm thấy tài liệu.", status_code=404, code="ERR_AI_NOT_FOUND")
    col = await db.get(KbCollection, doc.collection_id)
    if col is None:
        raise ApiError("Không tìm thấy bộ sưu tập.", status_code=404, code="ERR_AI_NOT_FOUND")

    settings = request.app.state.settings
    stored_pages = (doc.meta or {}).get("pages") or []
    parsed_pages = [
        ParsedPage(
            page_number=int(p.get("pageNumber") or idx),
            markdown=normalize_nfc(str(p.get("markdown") or "")),
            used_ocr=bool(p.get("usedOcr") or payload.force_ocr),
            ocr_engine=p.get("ocrEngine"),
        )
        for idx, p in enumerate(stored_pages, start=1)
    ] or [ParsedPage(page_number=1, markdown=normalize_nfc(doc.title))]

    parsed = ParsedDocumentResult(
        pages=parsed_pages,
        parse_engine=doc.parse_engine or "markdown-native",
        ocr_pages_count=sum(1 for pg in parsed_pages if pg.used_ocr),
    )
    await persist_document_chunks(
        db,
        doc=doc,
        collection=col,
        parsed=parsed,
        triggered_by=admin.user_id,
        settings=settings,
    )
    await db.commit()
    await db.refresh(doc)
    return success_response(data=await _load_document_full(db, doc, col.slug))


@router.patch(
    "/documents/{document_id}/chunks/{chunk_id}",
    summary="Chỉnh sửa trực tiếp nội dung 1 Chunk và nhúng lại vector tìm kiếm",
)
async def patch_kb_chunk(
    document_id: uuid.UUID,
    chunk_id: uuid.UUID,
    payload: KbChunkPatchRequest,
    request: Request,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    chunk = await db.get(KbChunk, chunk_id)
    if chunk is None or chunk.document_id != document_id:
        raise ApiError("Không tìm thấy phân đoạn.", status_code=404, code="ERR_AI_NOT_FOUND")

    chunk.contextual_header = normalize_nfc(payload.contextual_header.strip())
    chunk.raw_content = normalize_nfc(payload.raw_content.strip())
    chunk.enriched_content = f"{chunk.contextual_header}\n{chunk.raw_content}"
    chunk.token_count = estimate_tokens(chunk.raw_content)
    chunk.is_manually_edited = True

    settings = request.app.state.settings
    embs = await embed_texts_gemini(
        [chunk.enriched_content],
        settings=settings,
        task_type="RETRIEVAL_DOCUMENT",
    )
    if embs and embs[0] is not None:
        chunk.embedding = embs[0]
        chunk.embedding_model = EMBEDDING_MODEL_NAME

    await db.commit()
    await db.refresh(chunk)

    return success_response(
        data={
            "id": str(chunk.id),
            "chunkIndex": chunk.chunk_index,
            "pageNumber": chunk.page_number or 1,
            "tokenCount": chunk.token_count,
            "contextualHeader": chunk.contextual_header,
            "rawContent": chunk.raw_content,
            "isManuallyEdited": chunk.is_manually_edited,
        }
    )


@router.delete("/documents/{document_id}", summary="Xóa vĩnh viễn tài liệu & toàn bộ chunks")
async def delete_kb_document(
    document_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    doc = await db.get(KbDocument, document_id)
    if doc is None:
        raise ApiError("Không tìm thấy tài liệu.", status_code=404, code="ERR_AI_NOT_FOUND")
    await db.delete(doc)
    await db.commit()
    return success_response(data={"deleted": True, "id": str(document_id)})


# ============================================================================
# Real Glossary Terms (Từ điển thuật ngữ & Viết tắt nội bộ Picare)
# ============================================================================


class KbGlossaryCreateRequest(BaseModel):
    term: str = Field(min_length=1, max_length=100)
    expansion: str = Field(min_length=2, max_length=600)
    synonyms: list[str] = Field(default_factory=list)
    department: str = Field(default="general", max_length=50)


class KbGlossaryPatchRequest(BaseModel):
    term: str | None = Field(default=None, min_length=1, max_length=100)
    expansion: str | None = Field(default=None, min_length=2, max_length=600)
    synonyms: list[str] | None = None
    department: str | None = Field(default=None, max_length=50)
    is_active: bool | None = None


def _serialize_glossary(row: KbGlossaryTerm) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "term": row.term,
        "expansion": row.expansion,
        "synonyms": list(row.synonyms or []),
        "department": row.department,
        "is_active": bool(row.is_active),
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@router.get("/glossary", summary="Danh sách thuật ngữ & từ viết tắt nội bộ")
async def list_kb_glossary(
    _principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.execute(
                select(KbGlossaryTerm).order_by(
                    KbGlossaryTerm.is_active.desc(),
                    KbGlossaryTerm.department.asc(),
                    KbGlossaryTerm.term.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    return success_response(data={"items": [_serialize_glossary(r) for r in rows]})


@router.post("/glossary", summary="Thêm thuật ngữ mới vào Từ điển nội bộ")
async def create_kb_glossary_term(
    payload: KbGlossaryCreateRequest,
    admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    cleaned_term = normalize_nfc(payload.term).strip().upper()
    existing = (
        await db.execute(select(KbGlossaryTerm).where(KbGlossaryTerm.term == cleaned_term))
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(
            f"Thuật ngữ `{cleaned_term}` đã tồn tại trong từ điển.",
            status_code=409,
            code="ERR_AI_CONFLICT",
        )
    row = KbGlossaryTerm(
        term=cleaned_term,
        expansion=normalize_nfc(payload.expansion).strip(),
        synonyms=[normalize_nfc(s).strip() for s in payload.synonyms if s.strip()],
        department=payload.department.strip().lower() or "general",
        is_active=True,
        created_by=admin.user_id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return success_response(data=_serialize_glossary(row))


@router.patch("/glossary/{term_id}", summary="Cập nhật hoặc bật/tắt thuật ngữ")
async def patch_kb_glossary_term(
    term_id: uuid.UUID,
    payload: KbGlossaryPatchRequest,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(KbGlossaryTerm, term_id)
    if row is None:
        raise ApiError("Không tìm thấy thuật ngữ.", status_code=404, code="ERR_AI_NOT_FOUND")
    data = payload.model_dump(exclude_unset=True)
    if "term" in data and data["term"] is not None:
        row.term = normalize_nfc(str(data["term"])).strip().upper()
    if "expansion" in data and data["expansion"] is not None:
        row.expansion = normalize_nfc(str(data["expansion"])).strip()
    if "synonyms" in data and data["synonyms"] is not None:
        row.synonyms = [normalize_nfc(str(s)).strip() for s in data["synonyms"] if str(s).strip()]
    if "department" in data and data["department"] is not None:
        row.department = str(data["department"]).strip().lower() or "general"
    if "is_active" in data and data["is_active"] is not None:
        row.is_active = bool(data["is_active"])
    await db.commit()
    await db.refresh(row)
    return success_response(data=_serialize_glossary(row))


@router.delete("/glossary/{term_id}", summary="Xóa thuật ngữ khỏi Từ điển nội bộ")
async def delete_kb_glossary_term(
    term_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(KbGlossaryTerm, term_id)
    if row is None:
        raise ApiError("Không tìm thấy thuật ngữ.", status_code=404, code="ERR_AI_NOT_FOUND")
    await db.delete(row)
    await db.commit()
    return success_response(data={"deleted": True, "id": str(term_id)})
