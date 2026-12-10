from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import select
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
    MessageFeedbackRequest,
)
from app.services.chat_cancel import ChatCancelService
from app.services.chat_uploads import stage_chat_upload
from app.services.export_builder import (
    build_csv_bytes,
    build_docx_bytes,
    build_markdown_report_bytes,
    build_pdf_bytes,
    build_xlsx_bytes,
)
from app.services.memory.working import WorkingMemoryService
from app.services.orchestrator import ChatOrchestrator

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
    bot_id: str | None = Query(default=None),
    source_channel: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(ChatConversation).where(
        ChatConversation.user_id == principal.user_id,
        ChatConversation.archived_at.is_(None),
    )
    if bot_id:
        stmt = stmt.where(ChatConversation.bot_id == bot_id)
    if source_channel:
        stmt = stmt.where(ChatConversation.source_channel == source_channel)

    stmt = stmt.order_by(
        ChatConversation.last_message_at.desc().nullslast(),
        ChatConversation.created_at.desc(),
    ).limit(limit)

    rows = (await db.execute(stmt)).scalars().all()
    items = [ConversationSummaryResponse.model_validate(r) for r in rows]
    return success_response(data={"items": items})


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
