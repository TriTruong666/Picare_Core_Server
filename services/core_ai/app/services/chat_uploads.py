from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from redis.asyncio import Redis

from app.core.config import Settings
from app.core.grpc_clients import ObjectStorageClient
from app.core.telemetry import get_logger
from app.services.knowledge_ingestion import (
    infer_smart_document_metadata,
    load_binary_object,
    normalize_nfc,
    parse_uploaded_file,
    store_binary_object,
)

logger = get_logger("core_ai.chat_uploads")

_STAGING_TTL_SECONDS = 86_400  # 24 hours
IMAGE_EXTENSIONS = frozenset({"png", "jpg", "jpeg", "webp", "gif"})
DOC_EXTENSIONS = frozenset({"pdf", "docx", "xlsx", "csv", "tsv", "md", "txt", "json", "log"})


def _meta_file_path(settings: Settings, upload_id: str) -> Path:
    safe_id = "".join(ch for ch in upload_id if ch.isalnum() or ch in "-_")
    for candidate in (
        settings.LOCAL_STORAGE_DIR / "chat_staging_meta",
        Path("/tmp/picare_core_ai_staging_meta"),
    ):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate / f"{safe_id}.json"
        except OSError:
            continue
    return Path("/tmp") / f"picare_chat_meta_{safe_id}.json"


async def stage_chat_upload(
    *,
    raw_bytes: bytes,
    file_name: str,
    mime_type: str,
    user_id: str,
    settings: Settings,
    storage_client: ObjectStorageClient | None,
    redis: Redis | None,
) -> dict[str, Any]:
    """
    Stage an uploaded chat image or document (PDF/DOCX/XLSX/CSV/MD/TXT):
      - Stores original binary to Private S3 (via CoreS3GrpcClient) or local fallback
      - Immediately parses documents into clean NFC Markdown pages + infers canonical title
      - Persists metadata in Redis + local fallback so both Chat LLM and Promote-to-KB can read it
    """
    clean_name = normalize_nfc(file_name).strip() or "upload.bin"
    ext = clean_name.rsplit(".", 1)[-1].lower() if "." in clean_name else ""
    is_image = (mime_type or "").startswith("image/") or ext in IMAGE_EXTENSIONS
    upload_id = uuid.uuid4().hex

    folder = f"{settings.STORAGE_DOCUMENT_FOLDER.rstrip('/')}/chat-staging/{user_id}"
    storage_key, storage_backend = await store_binary_object(
        storage_client=storage_client,
        settings=settings,
        data=raw_bytes,
        original_name=f"{upload_id}_{clean_name}",
        mime_type=mime_type or "application/octet-stream",
        folder=folder,
        uploaded_by=user_id,
        description=f"Chat staged attachment: {clean_name}",
    )

    if is_image:
        meta: dict[str, Any] = {
            "kind": "user_image",
            "upload_id": upload_id,
            "user_id": user_id,
            "name": clean_name,
            "extension": ext or "png",
            "mime_type": mime_type or f"image/{ext or 'png'}",
            "size_bytes": len(raw_bytes),
            "storage_key": storage_key,
            "storage_backend": storage_backend,
            "can_save_to_kb": False,
        }
    else:
        resolved_ext = ext if ext in DOC_EXTENSIONS else "txt"
        parsed = await parse_uploaded_file(
            raw_bytes=raw_bytes,
            file_name=clean_name,
            file_ext=resolved_ext,
            force_ocr=False,
            settings=settings,
        )
        suggested_title, suggested_collection = infer_smart_document_metadata(
            file_name=clean_name,
            pages=parsed.pages,
        )
        full_markdown = "\n\n".join(
            f"[Trang {pg.page_number}]\n{pg.markdown}" for pg in parsed.pages
        ).strip()
        meta = {
            "kind": "user_file",
            "upload_id": upload_id,
            "user_id": user_id,
            "name": clean_name,
            "extension": resolved_ext,
            "mime_type": mime_type or "application/octet-stream",
            "size_bytes": len(raw_bytes),
            "storage_key": storage_key,
            "storage_backend": storage_backend,
            "parse_engine": parsed.parse_engine,
            "page_count": len(parsed.pages),
            "ocr_pages_count": parsed.ocr_pages_count,
            "suggested_title": suggested_title,
            "suggested_collection_slug": suggested_collection,
            "can_save_to_kb": resolved_ext in {"pdf", "docx", "xlsx", "md", "txt", "csv"},
            "preview": full_markdown[:420],
            "full_markdown": full_markdown[:48_000],
            "pages": [
                {
                    "pageNumber": pg.page_number,
                    "markdown": pg.markdown,
                    "usedOcr": pg.used_ocr,
                    "ocrEngine": pg.ocr_engine,
                }
                for pg in parsed.pages
            ],
        }

    serialized = json.dumps(meta, ensure_ascii=False)
    if redis is not None:
        try:
            await redis.set(f"ai:chat_upload:{upload_id}", serialized, ex=_STAGING_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.warning("chat_upload_redis_set_failed", error=str(exc)[:140])

    # Always write local metadata backup so container restarts within dev don't lose staged uploads
    meta_path = _meta_file_path(settings, upload_id)
    await asyncio.to_thread(meta_path.write_text, serialized, "utf-8")

    # Return client-safe summary (omit huge full_markdown & pages from HTTP response)
    return {
        k: v
        for k, v in meta.items()
        if k not in {"full_markdown", "pages", "user_id"}
    }


async def load_staged_upload(
    *,
    upload_id: str,
    user_id: str,
    is_admin: bool,
    settings: Settings,
    redis: Redis | None,
) -> dict[str, Any] | None:
    raw: str | None = None
    if redis is not None:
        try:
            val = await redis.get(f"ai:chat_upload:{upload_id}")
            if isinstance(val, bytes):
                raw = val.decode("utf-8")
            elif isinstance(val, str):
                raw = val
        except Exception:  # noqa: BLE001
            raw = None

    if raw is None:
        meta_path = _meta_file_path(settings, upload_id)
        if meta_path.exists():
            raw = await asyncio.to_thread(meta_path.read_text, "utf-8")

    if not raw:
        return None
    try:
        meta = json.loads(raw)
    except json.JSONDecodeError:
        return None

    owner = str(meta.get("user_id") or "")
    if owner and owner != user_id and not is_admin:
        return None
    return meta


async def load_staged_upload_bytes(
    *,
    meta: dict[str, Any],
    settings: Settings,
    storage_client: ObjectStorageClient | None,
) -> bytes | None:
    storage_key = str(meta.get("storage_key") or "")
    if not storage_key:
        return None
    return await load_binary_object(
        storage_client=storage_client,
        settings=settings,
        storage_key=storage_key,
    )
