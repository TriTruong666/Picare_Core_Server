"""Unit tests for Pinote context extraction, placeholder guard, and post-stream sync."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import get_settings
from app.services.llm.base import ChatMessageInput
from app.services.tools.pinote_suite import (
    build_pinote_action_card,
    is_placeholder_pinote_text,
    pinote_needs_ai_generation_first,
)


def test_placeholder_guard_catches_garbage_and_allows_real_notes():
    assert is_placeholder_pinote_text("Ghi chú mới", "Chưa được xác định")
    assert is_placeholder_pinote_text("Ghi chú mới", "Nội dung ghi chú chưa được xác định.")
    assert is_placeholder_pinote_text("Ghi chú mới", "note dùm")
    assert is_placeholder_pinote_text("", "")
    assert not is_placeholder_pinote_text("Họp BUD", "- Họp BUD lúc 10:00 sáng mai")
    assert not is_placeholder_pinote_text(
        "Số bán Team Chị Cúc tháng 11",
        "Trường An: 265,58 triệu đ; Lê Thị Thu: 228,66 triệu đ; Thu Cúc: 153,90 triệu đ.",
    )


def test_pinote_needs_ai_generation_first_distinguishes_direct_vs_compound_vs_followup():
    # Direct personal notes -> pre-stream fast path
    assert not pinote_needs_ai_generation_first("Note lại 10h sáng mai họp BUD")
    assert not pinote_needs_ai_generation_first("Note dùm anh 9h sáng mai gọi Hasaki chốt giá SVR")

    # Follow-up "note dùm" after rich assistant answer -> extract directly from prior_history
    rich_history = [
        ChatMessageInput(role="user", content="Số bán team chị Cúc tháng 11 thế nào?"),
        ChatMessageInput(
            role="assistant",
            content="### Số bán Team Chị Cúc (Tháng 11/2026)\n- Trường An: 265,58 tr\n- Lê Thị Thu: 228,66 tr\n- Thu Cúc: 153,90 tr",
        ),
    ]
    assert not pinote_needs_ai_generation_first("note dùm", prior_history=rich_history)
    assert not pinote_needs_ai_generation_first("lưu phần trên vào pinote đi", prior_history=rich_history)

    # Single-turn compound generate/query + note -> defer to post-stream!
    assert pinote_needs_ai_generation_first("Số bán team chị Cúc SFA tháng 11 rồi note dùm anh")
    assert pinote_needs_ai_generation_first("Viết giúp anh checklist chuẩn bị Year End Party rồi note dùm")
    assert pinote_needs_ai_generation_first("Note dùm kế hoạch marketing tháng 12 cho kênh Shopee")


@pytest.mark.asyncio
async def test_bare_note_dum_in_empty_chat_returns_none_instead_of_garbage():
    settings = get_settings()
    with patch(
        "app.services.tools.pinote_suite._call_pinote_json_llm",
        new=AsyncMock(return_value={"title": "Ghi chú mới", "content": "Chưa được xác định"}),
    ):
        card = await build_pinote_action_card(
            message="note dùm",
            settings=settings,
            prior_history=[],
        )
    assert card is None


@pytest.mark.asyncio
async def test_followup_note_dum_recovers_full_content_even_if_json_llm_returns_placeholder():
    settings = get_settings()
    prior_history = [
        ChatMessageInput(role="user", content="Tổng hợp số bán team chị Cúc tháng 11"),
        ChatMessageInput(
            role="assistant",
            content=(
                "Dạ Sếp, em gửi Sếp số bán Team Chị Cúc tháng 11:\n\n"
                "### Báo cáo Số bán Team Chị Cúc · Tháng 11/2026\n"
                "- **Trường An**: 265.579.600 đ (41 đơn)\n"
                "- **Lê Thị Thu**: 228.659.900 đ (44 đơn)\n"
                "- **Thu Cúc**: 153.897.496 đ (12 đơn)\n"
                "- **Tổng toàn team**: 648.136.996 đ\n\n"
                "Sếp cần em hỗ trợ thêm báo cáo nào cứ báo em nhé!"
            ),
        ),
    ]
    # Simulate a broken Flash-Lite response returning "Ghi chú mới" / "Chưa được xác định"
    with patch(
        "app.services.tools.pinote_suite._call_pinote_json_llm",
        new=AsyncMock(return_value={"title": "Ghi chú mới", "content": "Chưa được xác định"}),
    ):
        card = await build_pinote_action_card(
            message="note dùm",
            settings=settings,
            prior_history=prior_history,
        )
    assert card is not None
    assert card["title"] != "Ghi chú mới"
    assert "Team Chị Cúc" in card["title"]
    assert "Chưa được xác định" not in card["content"]
    assert "Trường An" in card["content"]
    assert "Lê Thị Thu" in card["content"]
    assert "648.136.996" in card["content"]


@pytest.mark.asyncio
async def test_post_stream_compound_note_extracts_from_assistant_reply():
    settings = get_settings()
    generated_reply = (
        "Dạ em đã lập checklist tổ chức Year End Party cho Picare:\n\n"
        "### Checklist Chuẩn bị Year End Party Picare\n"
        "- Chốt danh sách nhân sự tham dự và khách mời\n"
        "- Đặt địa điểm nhà hàng & thực đơn tiệc tối\n"
        "- Chuẩn bị kịch bản vinh danh và quà tặng\n"
        "- Tổng duyệt âm thanh, ánh sáng trước 1 ngày"
    )
    with patch(
        "app.services.tools.pinote_suite._call_pinote_json_llm",
        new=AsyncMock(return_value=None),
    ):
        card = await build_pinote_action_card(
            message="Viết checklist Year End Party rồi note dùm anh",
            settings=settings,
            assistant_reply=generated_reply,
        )
    assert card is not None
    assert "Year End Party" in card["title"]
    assert "Chốt danh sách nhân sự" in card["content"]
    assert "Tổng duyệt âm thanh" in card["content"]
