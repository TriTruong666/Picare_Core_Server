from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, get_current_principal, require_playground_admin
from app.core.database import get_db
from app.core.rate_limit import enforce_chat_rate_limit
from app.core.response import ApiError, success_response
from app.models.audit import AiToolAuditLog
from app.models.chat import ChatConversation, ChatMessage, ChatTrace
from app.schemas.chat import (
    ChatMessageResponse,
    ChatStreamRequest,
    ChatTraceResponse,
    ConversationPatchRequest,
    ConversationSummaryResponse,
    ExecutiveActionExecuteRequest,
    LibraryItemResponse,
    MeetingActionStatusPatchRequest,
    MessageFeedbackRequest,
    PinoteActionStatusPatchRequest,
    PinoteAssistRequest,
)
from app.services.active_stream_registry import ActiveStreamRegistry
from app.services.chat_cancel import ChatCancelService
from app.services.chat_uploads import (
    load_staged_upload,
    load_staged_upload_bytes,
    stage_chat_upload,
)
from app.services.export_builder import (
    build_csv_bytes,
    build_docx_bytes,
    build_markdown_report_bytes,
    build_pdf_bytes,
    build_xlsx_bytes,
)
from app.services.knowledge_ingestion import load_binary_object
from app.services.llm.speech_transcriber import SpeechTranscriberService
from app.services.memory.working import WorkingMemoryService
from app.services.orchestrator import ChatOrchestrator
from app.services.tools.pinote_suite import (
    normalize_pinote_schedule,
    run_pinote_editor_assist,
    stream_pinote_editor_assist,
)

router = APIRouter(tags=["Chat & Conversations"])

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


async def _get_owned_conversation(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    principal: Principal,
) -> ChatConversation:
    conv = await db.get(ChatConversation, conversation_id)
    if conv is None or conv.archived_at is not None:
        raise ApiError("Không tìm thấy hội thoại.", status_code=404, code="ERR_AI_NOT_FOUND")
    if conv.user_id != principal.user_id and not principal.is_playground_admin:
        raise ApiError(
            "Bạn không có quyền truy cập hội thoại này.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_BOT",
        )
    return conv


@router.post(
    "/chat/stream",
    summary="Chat Streaming SSE thời gian thực (Gemini 3.5 + Google Search Grounding)",
    dependencies=[Depends(enforce_chat_rate_limit)],
)
async def stream_chat(
    payload: ChatStreamRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
):
    orchestrator = ChatOrchestrator(
        settings=request.app.state.settings,
        session_factory=request.app.state.db_session_factory,
        redis=getattr(request.app.state, "redis", None),
        external_dbs=getattr(request.app.state, "external_dbs", None),
        storage_client=getattr(request.app.state, "storage_client", None),
        active_streams=getattr(request.app.state, "active_streams", None),
    )
    event_stream = await orchestrator.prepare_and_stream(
        request=request,
        payload=payload,
        principal=principal,
    )
    return StreamingResponse(
        event_stream,
        media_type="text/event-stream; charset=utf-8",
        headers=SSE_HEADERS,
    )


@router.post(
    "/chat/attachments/upload",
    summary="Tải ảnh (PNG/JPG/WEBP) hoặc tài liệu (PDF/DOCX/XLSX/CSV/MD) vào phiên chat",
)
async def upload_chat_attachment(
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(get_current_principal),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise ApiError("Tệp đính kèm trống.", status_code=400, code="ERR_AI_BAD_REQUEST")

    mime_type = (file.content_type or "application/octet-stream").lower()
    is_image = mime_type.startswith("image/") or (file.filename or "").lower().endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif")
    )
    max_bytes = 8 * 1024 * 1024 if is_image else 20 * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        limit_mb = 8 if is_image else 20
        raise ApiError(
            f"Tệp vượt quá giới hạn {limit_mb} MB.",
            status_code=413,
            code="ERR_AI_PAYLOAD_TOO_LARGE",
        )

    staged = await stage_chat_upload(
        raw_bytes=raw_bytes,
        file_name=file.filename or "upload.bin",
        mime_type=mime_type,
        user_id=principal.user_id,
        settings=request.app.state.settings,
        storage_client=getattr(request.app.state, "storage_client", None),
        redis=getattr(request.app.state, "redis", None),
    )
    return success_response(data=staged)


@router.post(
    "/chat/transcribe",
    summary="Chuyển giọng nói thành văn bản tiếng Việt (in-memory, không lưu file ghi âm)",
    dependencies=[Depends(enforce_chat_rate_limit)],
)
async def transcribe_chat_audio(
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(get_current_principal),
):
    _ = principal  # authenticated principal enforced by dependency
    raw_bytes = await file.read()
    service = SpeechTranscriberService(request.app.state.settings)
    result = await service.transcribe(
        audio_bytes=raw_bytes,
        content_type=file.content_type,
        filename=file.filename,
    )
    return success_response(
        data={
            "text": result.text,
            "model": result.model,
            "latency_ms": result.latency_ms,
        }
    )


@router.post(
    "/chat/pinote-assist",
    summary="Trợ lý AI biên tập nhanh trong Pinote (tóm tắt, trích đầu việc & lịch nhắc)",
    dependencies=[Depends(enforce_chat_rate_limit)],
)
async def pinote_editor_assist(
    payload: PinoteAssistRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
):
    _ = principal
    data = await run_pinote_editor_assist(
        mode=payload.mode,
        title=payload.title,
        content=payload.content,
        existing_tags=payload.existing_tags,
        settings=request.app.state.settings,
    )
    return success_response(data=data)


@router.post(
    "/chat/pinote-assist/stream",
    summary="Trợ lý AI biên tập Pinote dạng SSE streaming (hiển thị tiến trình & suy nghĩ trực tiếp)",
    dependencies=[Depends(enforce_chat_rate_limit)],
)
async def pinote_editor_assist_stream(
    payload: PinoteAssistRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
):
    _ = principal
    if not payload.title.strip() and not payload.content.strip():
        raise ApiError(
            "Vui lòng nhập nội dung ghi chú trước khi dùng trợ lý AI.",
            status_code=400,
            code="ERR_AI_BAD_REQUEST",
        )

    async def event_stream():
        async for event_name, data in stream_pinote_editor_assist(
            mode=payload.mode,
            title=payload.title,
            content=payload.content,
            existing_tags=payload.existing_tags,
            settings=request.app.state.settings,
        ):
            if await request.is_disconnected():
                break
            yield f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.patch(
    "/messages/{message_id}/pinote-actions/{action_id}",
    summary="Đồng bộ trạng thái đã lưu của Thẻ Pinote 1 chạm trên tin nhắn AI",
)
async def mark_pinote_action_status(
    message_id: uuid.UUID,
    action_id: str,
    payload: PinoteActionStatusPatchRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(ChatMessage, message_id)
    if msg is None:
        raise ApiError("Không tìm thấy tin nhắn.", status_code=404, code="ERR_AI_NOT_FOUND")
    await _get_owned_conversation(db, msg.conversation_id, principal)

    attachments = list(msg.attachments or [])
    target_idx: int | None = None
    target_card: dict[str, object] | None = None
    for idx, item in enumerate(attachments):
        if (
            isinstance(item, dict)
            and item.get("kind") == "pinote_action"
            and str(item.get("action_id") or "") == action_id
        ):
            target_idx = idx
            target_card = dict(item)
            break

    if target_idx is None or target_card is None:
        raise ApiError("Không tìm thấy thẻ Pinote tương ứng.", status_code=404, code="ERR_AI_NOT_FOUND")

    target_card["status"] = payload.status
    if payload.saved_note_id:
        target_card["saved_note_id"] = payload.saved_note_id.strip()
    if payload.title is not None:
        target_card["title"] = payload.title.strip()
    if payload.content is not None:
        target_card["content"] = payload.content.strip()
    if payload.schedule is not None:
        target_card["schedule"] = normalize_pinote_schedule(payload.schedule)
    target_card["updated_at"] = datetime.now(UTC).isoformat()

    attachments[target_idx] = target_card
    msg.attachments = attachments
    await db.commit()
    return success_response(data={"action": target_card})


@router.patch(
    "/messages/{message_id}/meeting-actions/{action_id}",
    summary="Đồng bộ trạng thái đã tạo của Thẻ Lên lịch Cuộc họp trên tin nhắn AI",
)
async def mark_meeting_action_status(
    message_id: uuid.UUID,
    action_id: str,
    payload: MeetingActionStatusPatchRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(ChatMessage, message_id)
    if msg is None:
        raise ApiError("Không tìm thấy tin nhắn.", status_code=404, code="ERR_AI_NOT_FOUND")
    await _get_owned_conversation(db, msg.conversation_id, principal)

    attachments = list(msg.attachments or [])
    target_idx: int | None = None
    target_card: dict[str, object] | None = None
    for idx, item in enumerate(attachments):
        if (
            isinstance(item, dict)
            and item.get("kind") == "meeting_action"
            and str(item.get("action_id") or "") == action_id
        ):
            target_idx = idx
            target_card = dict(item)
            break

    if target_idx is None or target_card is None:
        raise ApiError(
            "Không tìm thấy thẻ cuộc họp tương ứng.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    target_card["status"] = payload.status
    if payload.meeting_id:
        target_card["meeting_id"] = payload.meeting_id.strip()
    if payload.meeting_code is not None:
        target_card["meeting_code"] = payload.meeting_code.strip()
    if payload.title is not None:
        target_card["title"] = payload.title.strip()
    if payload.time_label is not None:
        target_card["time_label"] = payload.time_label.strip()
    if payload.invited_count is not None:
        target_card["invited_count"] = int(payload.invited_count)
    if payload.meeting_status is not None:
        target_card["meeting_status"] = payload.meeting_status.strip()
    target_card["updated_at"] = datetime.now(UTC).isoformat()

    attachments[target_idx] = target_card
    msg.attachments = attachments
    await db.commit()
    return success_response(data={"action": target_card})


@router.get(
    "/chat/attachments/{upload_id}",
    summary="Tải hoặc xem lại ảnh / tệp người dùng đã đính kèm trong hội thoại",
)
async def download_chat_attachment(
    upload_id: str,
    request: Request,
    inline: bool = Query(default=True),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    clean_id = upload_id.strip()
    if not clean_id:
        raise ApiError("Mã tệp đính kèm không hợp lệ.", status_code=400, code="ERR_AI_BAD_REQUEST")

    settings = request.app.state.settings
    redis: Redis | None = getattr(request.app.state, "redis", None)
    storage_client = getattr(request.app.state, "storage_client", None)

    staged = await load_staged_upload(
        upload_id=clean_id,
        user_id=principal.user_id,
        is_admin=principal.is_playground_admin,
        settings=settings,
        redis=redis,
    )

    file_name = "attachment.bin"
    mime_type = "application/octet-stream"
    raw_bytes: bytes | None = None

    if staged is not None:
        file_name = str(staged.get("name") or file_name)
        mime_type = str(staged.get("mime_type") or mime_type)
        raw_bytes = await load_staged_upload_bytes(
            meta=staged,
            settings=settings,
            storage_client=storage_client,
        )
    else:
        # Fallback for older conversations after 24h staging TTL: verify ownership via ChatMessage
        stmt = (
            select(ChatMessage.attachments)
            .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
            .where(
                ChatConversation.archived_at.is_(None),
                func.jsonb_array_length(ChatMessage.attachments) > 0,
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(200)
        )
        if not principal.is_playground_admin:
            stmt = stmt.where(ChatConversation.user_id == principal.user_id)
        rows = (await db.execute(stmt)).scalars().all()
        matched_meta: dict[str, object] | None = None
        for att_list in rows:
            for item in att_list or []:
                if isinstance(item, dict) and str(item.get("upload_id") or "") == clean_id:
                    matched_meta = item
                    break
            if matched_meta is not None:
                break

        if matched_meta is None:
            raise ApiError(
                "Không tìm thấy tệp đính kèm hoặc bạn không có quyền truy cập.",
                status_code=404,
                code="ERR_AI_NOT_FOUND",
            )
        file_name = str(matched_meta.get("name") or file_name)
        mime_type = str(matched_meta.get("mime_type") or mime_type)
        storage_key = str(matched_meta.get("storage_key") or "")
        if storage_key:
            raw_bytes = await load_binary_object(
                storage_client=storage_client,
                settings=settings,
                storage_key=storage_key,
            )

    if not raw_bytes:
        raise ApiError(
            "Nội dung tệp đính kèm không còn khả dụng.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    safe_name = re.sub(r'["\\\r\n]+', "_", file_name).strip() or "attachment.bin"
    disposition = "inline" if inline else "attachment"
    return Response(
        content=raw_bytes,
        media_type=mime_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe_name}"',
            "Cache-Control": "private, max-age=300",
        },
    )


@router.post("/chat/runs/{run_id}/cancel", summary="Hủy luồng sinh token đang chạy (đa worker)")
async def cancel_chat_run(
    run_id: str,
    request: Request,
    principal: Principal = Depends(get_current_principal),
):
    redis: Redis | None = getattr(request.app.state, "redis", None)
    cancel_service = ChatCancelService(redis)
    cancelled = await cancel_service.request_cancel(
        run_id,
        principal.user_id,
        is_admin=principal.is_playground_admin,
    )
    return success_response(data={"run_id": run_id, "cancelled": cancelled})


@router.get("/conversations", summary="Danh sách hội thoại của người dùng")
async def list_conversations(
    request: Request,
    bot_id: str | None = Query(default=None),
    source_channel: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    if source_channel == "hub_playground" and principal.raw_role.strip().lower() == "demo":
        raise ApiError(
            "Tài khoản demo không có quyền truy cập AI Playground.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_PLAYGROUND",
        )
    stmt = select(ChatConversation).where(
        ChatConversation.user_id == principal.user_id,
        ChatConversation.archived_at.is_(None),
    )
    if bot_id:
        stmt = stmt.where(ChatConversation.bot_id == bot_id)
    if source_channel:
        stmt = stmt.where(ChatConversation.source_channel == source_channel)

    stmt = stmt.order_by(
        ChatConversation.is_pinned.desc(),
        ChatConversation.pinned_at.desc().nullslast(),
        ChatConversation.last_message_at.desc().nullslast(),
        ChatConversation.created_at.desc(),
    ).limit(limit)

    rows = (await db.execute(stmt)).scalars().all()
    active_streams: ActiveStreamRegistry | None = getattr(
        request.app.state, "active_streams", None
    )
    active_map = (
        await active_streams.get_active_run_map_for_user(principal.user_id)
        if active_streams is not None
        else {}
    )
    items = []
    for r in rows:
        item = ConversationSummaryResponse.model_validate(r)
        live = active_map.get(str(r.id))
        if live is not None:
            item.is_streaming = True
            item.active_run_id = live["run_id"]
        items.append(item)
    return success_response(data={"items": items})


@router.get(
    "/conversations/{conversation_id}/active-stream",
    summary="Kiểm tra hội thoại có luồng AI đang chạy nền hay không",
)
async def get_conversation_active_stream(
    conversation_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    await _get_owned_conversation(db, conversation_id, principal)
    active_streams: ActiveStreamRegistry | None = getattr(
        request.app.state, "active_streams", None
    )
    sess = (
        await active_streams.get_for_conversation(conversation_id, only_running=True)
        if active_streams is not None
        else None
    )
    if sess is None:
        return success_response(
            data={
                "active": False,
                "run_id": None,
                "bot_id": None,
                "status": "idle",
                "events_count": 0,
            }
        )
    return success_response(
        data={
            "active": True,
            "run_id": sess.run_id,
            "bot_id": sess.bot_id,
            "assistant_message_id": sess.assistant_message_id,
            "status": sess.status,
            "events_count": (
                sess.remote_events_count if sess.is_remote else len(sess.events)
            ),
        }
    )


@router.get(
    "/conversations/{conversation_id}/stream-resume",
    summary="Nối lại luồng SSE đang chạy nền của hội thoại (replay đầy đủ từ đầu)",
)
async def resume_conversation_stream(
    conversation_id: uuid.UUID,
    request: Request,
    from_index: int = Query(default=0, ge=0),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    await _get_owned_conversation(db, conversation_id, principal)
    active_streams: ActiveStreamRegistry | None = getattr(
        request.app.state, "active_streams", None
    )
    sess = (
        await active_streams.get_for_conversation(conversation_id, only_running=False)
        if active_streams is not None
        else None
    )
    if sess is None:
        raise ApiError(
            "Không có luồng phản hồi đang chạy cho hội thoại này.",
            status_code=404,
            code="ERR_AI_NO_ACTIVE_STREAM",
        )
    assert active_streams is not None
    return StreamingResponse(
        active_streams.subscribe(
            sess,
            start_index=from_index,
            is_disconnected=request.is_disconnected,
        ),
        media_type="text/event-stream; charset=utf-8",
        headers=SSE_HEADERS,
    )


def _format_size_label(size_bytes: int | None) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    if size_bytes >= 1024:
        return f"{max(1, round(size_bytes / 1024))} KB"
    return f"{size_bytes} B"


@router.get(
    "/library",
    summary="Thư viện tệp tài liệu, ảnh và tệp AI tạo ra của người dùng",
)
async def list_user_library(
    category: Literal["all", "image", "video", "file"] = Query(default="all"),
    source_channel: str | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(
            ChatMessage.id,
            ChatMessage.conversation_id,
            ChatMessage.attachments,
            ChatMessage.created_at,
            ChatConversation.title,
        )
        .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
        .where(
            ChatConversation.user_id == principal.user_id,
            ChatConversation.archived_at.is_(None),
            func.jsonb_array_length(ChatMessage.attachments) > 0,
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(250)
    )
    if source_channel:
        stmt = stmt.where(ChatConversation.source_channel == source_channel)

    rows = (await db.execute(stmt)).all()
    all_items: list[LibraryItemResponse] = []
    seen_keys: set[tuple[str, str]] = set()

    for msg_id, conv_id, attachments, created_at, conv_title in rows:
        for idx, raw in enumerate(attachments or []):
            if not isinstance(raw, dict):
                continue
            raw_kind = str(raw.get("kind") or "")
            if raw_kind == "export_card":
                export_id = str(raw.get("export_id") or "").strip()
                dedupe_key = ("export", f"{msg_id}:{export_id or idx}")
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                formats = [str(f).lower() for f in (raw.get("formats") or []) if f]
                primary_ext = formats[0] if formats else "docx"
                title = str(raw.get("title") or raw.get("filename_base") or "Tài liệu Picare AI")
                fmts_text = " · ".join(f.upper() for f in formats[:3]) or "DOCX"
                all_items.append(
                    LibraryItemResponse(
                        id=f"exp:{msg_id}:{export_id or idx}",
                        kind="file",
                        origin="ai_export",
                        name=title,
                        subtitle=f"Tài liệu AI · {fmts_text}",
                        extension=primary_ext,
                        mime_type="",
                        size_bytes=None,
                        conversation_id=conv_id,
                        conversation_title=str(conv_title or ""),
                        message_id=msg_id,
                        export_id=export_id or None,
                        filename_base=str(raw.get("filename_base") or "picare_report"),
                        formats=formats or ["docx", "pdf"],
                        created_at=created_at,
                    )
                )
            elif raw_kind in {"user_image", "user_file"}:
                upload_id = str(raw.get("upload_id") or "").strip()
                name = str(raw.get("name") or "Tệp đính kèm")
                dedupe_key = ("upload", upload_id or f"{msg_id}:{name}:{idx}")
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                ext = str(raw.get("extension") or "").lower()
                mime = str(raw.get("mime_type") or "")
                size_bytes = (
                    int(raw["size_bytes"])
                    if isinstance(raw.get("size_bytes"), (int, float))
                    else None
                )
                is_img = raw_kind == "user_image" or mime.startswith("image/")
                is_vid = mime.startswith("video/") or ext in {"mp4", "mov", "webm"}
                lib_kind: Literal["image", "video", "file"] = (
                    "image" if is_img else "video" if is_vid else "file"
                )
                size_txt = _format_size_label(size_bytes)
                prefix = "Ảnh đã gửi" if is_img else "Video đã gửi" if is_vid else "Tệp đã gửi"
                ext_txt = ext.upper() if ext else ""
                subtitle_parts = [p for p in (prefix, ext_txt, size_txt) if p]
                all_items.append(
                    LibraryItemResponse(
                        id=f"upl:{upload_id or f'{msg_id}:{idx}'}",
                        kind=lib_kind,
                        origin="user_upload",
                        name=name,
                        subtitle=" · ".join(subtitle_parts),
                        extension=ext,
                        mime_type=mime,
                        size_bytes=size_bytes,
                        conversation_id=conv_id,
                        conversation_title=str(conv_title or ""),
                        message_id=msg_id,
                        upload_id=upload_id or None,
                        created_at=created_at,
                    )
                )

    counts = {
        "all": len(all_items),
        "image": sum(1 for it in all_items if it.kind == "image"),
        "video": sum(1 for it in all_items if it.kind == "video"),
        "file": sum(1 for it in all_items if it.kind == "file"),
    }
    filtered = (
        all_items if category == "all" else [it for it in all_items if it.kind == category]
    )[:limit]

    return success_response(
        data={
            "items": [it.model_dump(mode="json") for it in filtered],
            "counts": counts,
        }
    )


@router.get("/conversations/{conversation_id}", summary="Chi tiết 1 hội thoại")
async def get_conversation(
    conversation_id: uuid.UUID,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    conv = await _get_owned_conversation(db, conversation_id, principal)
    return success_response(data=ConversationSummaryResponse.model_validate(conv))


@router.patch("/conversations/{conversation_id}", summary="Đổi tiêu đề hoặc lưu trữ hội thoại")
async def patch_conversation(
    conversation_id: uuid.UUID,
    payload: ConversationPatchRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    conv = await _get_owned_conversation(db, conversation_id, principal)
    if payload.title is not None:
        conv.title = payload.title.strip()
    if payload.pinned is True:
        conv.is_pinned = True
        conv.pinned_at = datetime.now(UTC)
    elif payload.pinned is False:
        conv.is_pinned = False
        conv.pinned_at = None
    if payload.archived is True:
        conv.archived_at = datetime.now(UTC)
    elif payload.archived is False:
        conv.archived_at = None
    await db.commit()
    await db.refresh(conv)
    return success_response(data=ConversationSummaryResponse.model_validate(conv))


@router.delete("/conversations/{conversation_id}", summary="Xóa hội thoại và Working Memory")
async def delete_conversation(
    conversation_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    conv = await _get_owned_conversation(db, conversation_id, principal)
    sim_role = conv.simulated_role
    await db.delete(conv)
    await db.commit()

    redis: Redis | None = getattr(request.app.state, "redis", None)
    await WorkingMemoryService(redis).clear(
        conversation_id=conversation_id,
        simulated_role=sim_role,
    )
    return success_response(data={"deleted": True, "id": str(conversation_id)})


@router.get("/conversations/{conversation_id}/messages", summary="Lịch sử tin nhắn trong hội thoại")
async def list_conversation_messages(
    conversation_id: uuid.UUID,
    limit: int = Query(default=100, ge=1, le=200),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    await _get_owned_conversation(db, conversation_id, principal)
    stmt = (
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.turn_index.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    items = [
        ChatMessageResponse(
            id=r.id,
            conversation_id=r.conversation_id,
            turn_index=r.turn_index,
            role=r.role,
            content=r.content,
            mood=r.mood,
            citations=list(r.citations or []),
            tool_calls=list(r.tool_calls or []),
            attachments=list(r.attachments or []),
            model_used=r.model_used,
            provider=r.provider,
            prompt_version_id=r.prompt_version_id,
            input_tokens=r.input_tokens,
            output_tokens=r.output_tokens,
            cached_tokens=r.cached_tokens,
            ttft_ms=r.ttft_ms,
            total_ms=r.total_ms,
            cost_usd=float(r.cost_usd),
            feedback_score=r.feedback_score,
            feedback_note=r.feedback_note,
            created_at=r.created_at,
        )
        for r in rows
    ]
    return success_response(data={"items": items})


@router.post("/messages/{message_id}/feedback", summary="Đánh giá chất lượng câu trả lời")
async def submit_message_feedback(
    message_id: uuid.UUID,
    payload: MessageFeedbackRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(ChatMessage, message_id)
    if msg is None:
        raise ApiError("Không tìm thấy tin nhắn.", status_code=404, code="ERR_AI_NOT_FOUND")
    await _get_owned_conversation(db, msg.conversation_id, principal)

    msg.feedback_score = payload.score
    msg.feedback_note = payload.note
    await db.commit()
    return success_response(
        data={
            "message_id": str(msg.id),
            "feedback_score": msg.feedback_score,
            "feedback_note": msg.feedback_note,
        }
    )


@router.post(
    "/messages/{message_id}/executive-actions/{action_id}/execute",
    summary="Xác nhận & thực thi Thẻ Hành Động 1 chạm độc quyền của Sếp (Prototype-5 · CEO Only)",
)
async def execute_executive_action(
    message_id: uuid.UUID,
    action_id: str,
    payload: ExecutiveActionExecuteRequest,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(ChatMessage, message_id)
    if msg is None:
        raise ApiError("Không tìm thấy tin nhắn.", status_code=404, code="ERR_AI_NOT_FOUND")
    conv = await _get_owned_conversation(db, msg.conversation_id, principal)

    effective_role = (
        conv.simulated_role
        if (conv.source_channel == "hub_playground" and conv.simulated_role and principal.is_playground_admin)
        else principal.canonical_role
    )
    if effective_role != "ceo":
        raise ApiError(
            "Chỉ Ban Giám Đốc (CEO) mới có quyền thực thi thẻ hành động điều hành trên Prototype-5.",
            status_code=403,
            code="ERR_AI_FORBIDDEN_EXECUTIVE_ACTION",
        )

    attachments = list(msg.attachments or [])
    target_idx: int | None = None
    target_card: dict[str, object] | None = None
    for idx, item in enumerate(attachments):
        if (
            isinstance(item, dict)
            and item.get("kind") == "executive_action"
            and str(item.get("action_id") or "") == action_id
        ):
            target_idx = idx
            target_card = dict(item)
            break

    if target_idx is None or target_card is None:
        raise ApiError(
            "Không tìm thấy thẻ hành động tương ứng trong tin nhắn này.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    current_status = str(target_card.get("status") or "pending")
    if current_status != "pending":
        raise ApiError(
            "Thẻ hành động này đã được xử lý trước đó.",
            status_code=409,
            code="ERR_AI_ACTION_ALREADY_EXECUTED",
        )

    action_type = str(target_card.get("action_type") or "")
    now_iso = datetime.now(UTC).isoformat()

    if action_type == "expense_approval":
        if payload.decision not in {"approve", "reject"}:
            raise ApiError(
                "Hành động duyệt phiếu chi chỉ hỗ trợ `approve` hoặc `reject`.",
                status_code=400,
                code="ERR_AI_BAD_REQUEST",
            )
        new_status = "approved" if payload.decision == "approve" else "rejected"
        code = str(target_card.get("approval_code") or action_id)
        summary = (
            f"Đã ghi nhận lệnh duyệt phiếu #{code}"
            if new_status == "approved"
            else f"Đã ghi nhận lệnh từ chối phiếu #{code}"
        )
    elif action_type == "delegation":
        if payload.decision not in {"dispatch_task", "dispatch_chat", "cancel"}:
            raise ApiError(
                "Thẻ chỉ đạo chỉ hỗ trợ `dispatch_task`, `dispatch_chat`, hoặc `cancel`.",
                status_code=400,
                code="ERR_AI_BAD_REQUEST",
            )
        if payload.directive_body and payload.directive_body.strip():
            target_card["directive_body"] = payload.directive_body.strip()
        if payload.due_label and payload.due_label.strip():
            target_card["due_label"] = payload.due_label.strip()
        if payload.decision == "cancel":
            new_status = "cancelled"
            summary = "Đã hủy thẻ chỉ đạo."
        else:
            new_status = "dispatched"
            target_card["channel"] = (
                "chat_message" if payload.decision == "dispatch_chat" else "task"
            )
            target_name = str(
                target_card.get("assignee_name")
                or target_card.get("department_name")
                or "bộ phận phụ trách"
            )
            channel_label = (
                "tin nhắn chỉ đạo" if payload.decision == "dispatch_chat" else "đầu việc giao nhiệm vụ"
            )
            summary = f"Đã gửi {channel_label} đến {target_name}."
    else:
        raise ApiError("Loại thẻ hành động không được hỗ trợ.", status_code=400)

    target_card["status"] = new_status
    target_card["executed_at"] = now_iso
    target_card["executed_by"] = principal.name or principal.user_id
    if payload.note and payload.note.strip():
        target_card["execution_note"] = payload.note.strip()
    target_card["execution_summary"] = summary

    updated_attachments = list(attachments)
    updated_attachments[target_idx] = target_card
    msg.attachments = updated_attachments

    db.add(
        AiToolAuditLog(
            run_id=f"exec_{uuid.uuid4().hex[:12]}",
            message_id=msg.id,
            user_id=principal.user_id,
            user_role=effective_role,
            bot_id=conv.bot_id,
            tool_name=f"executive_{action_type}_{payload.decision}",
            arguments_redacted={
                "action_id": action_id,
                "action_type": action_type,
                "decision": payload.decision,
                "target_code": target_card.get("approval_code") or target_card.get("title"),
                "department": target_card.get("department_name"),
                "assignee": target_card.get("assignee_name"),
                "note": (payload.note or "")[:200],
            },
            result_status="success",
            latency_ms=0,
            approved_by=principal.user_id,
        )
    )
    await db.commit()

    return success_response(
        data={
            "message_id": str(msg.id),
            "action_id": action_id,
            "action": target_card,
            "summary": summary,
        }
    )


@router.get("/messages/{message_id}/trace", summary="Chi tiết RAG/Grounding X-Ray (Admin)")
async def get_message_trace(
    message_id: uuid.UUID,
    _admin: Principal = Depends(require_playground_admin),
    db: AsyncSession = Depends(get_db),
):
    trace = (
        await db.execute(select(ChatTrace).where(ChatTrace.message_id == message_id))
    ).scalar_one_or_none()
    if trace is None:
        raise ApiError(
            "Không tìm thấy dữ liệu trace cho tin nhắn này.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )
    return success_response(data=ChatTraceResponse.model_validate(trace))


@router.get(
    "/messages/{message_id}/exports/{export_id}",
    summary="Tải hoặc xem trước tài liệu đính kèm (.docx, .pdf, .xlsx, .csv, .md) sinh từ AI",
)
async def download_message_export(
    message_id: uuid.UUID,
    export_id: str,
    format: Literal["docx", "pdf", "xlsx", "csv", "md"] = Query(default="docx"),
    sheet: int = Query(default=0, ge=0, le=20),
    inline: bool = Query(default=False),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(ChatMessage, message_id)
    if msg is None:
        raise ApiError("Không tìm thấy tin nhắn.", status_code=404, code="ERR_AI_NOT_FOUND")
    await _get_owned_conversation(db, msg.conversation_id, principal)

    target_card = None
    for item in msg.attachments or []:
        if (
            isinstance(item, dict)
            and item.get("kind") == "export_card"
            and str(item.get("export_id", "")) == export_id
        ):
            target_card = item
            break

    if target_card is None:
        raise ApiError(
            "Không tìm thấy tệp báo cáo tương ứng trong tin nhắn này.",
            status_code=404,
            code="ERR_AI_NOT_FOUND",
        )

    raw_base = str(target_card.get("filename_base") or "picare_report")
    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_base).strip("._") or "picare_report"
    sheets = list(target_card.get("sheets") or [])

    if format == "docx":
        payload_bytes = await asyncio.to_thread(
            build_docx_bytes,
            card=target_card,
            assistant_content=msg.content or "",
        )
        media_type = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        filename = f"{safe_base}.docx"
    elif format == "pdf":
        payload_bytes = await asyncio.to_thread(
            build_pdf_bytes,
            card=target_card,
            assistant_content=msg.content or "",
        )
        media_type = "application/pdf"
        filename = f"{safe_base}.pdf"
    elif format == "xlsx":
        payload_bytes = await asyncio.to_thread(
            build_xlsx_bytes,
            sheets,
            card=target_card,
        )
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"{safe_base}.xlsx"
    elif format == "csv":
        payload_bytes = await asyncio.to_thread(
            build_csv_bytes,
            sheets,
            sheet_index=sheet,
        )
        media_type = "text/csv; charset=utf-8"
        filename = f"{safe_base}.csv"
    else:
        payload_bytes = await asyncio.to_thread(
            build_markdown_report_bytes,
            card=target_card,
            assistant_content=msg.content or "",
        )
        media_type = "text/markdown; charset=utf-8"
        filename = f"{safe_base}.md"

    disposition = "inline" if (inline and format == "pdf") else "attachment"
    return Response(
        content=payload_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            "Cache-Control": "private, max-age=300",
        },
    )
