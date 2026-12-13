from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import Settings
from app.services.active_stream_registry import ActiveStreamRegistry
from app.services.llm.base import ChatMessageInput
from app.services.tools.meeting_suite import (
    VN_TZ,
    detect_meeting_schedule_intent,
    execute_ceo_meeting_schedule,
)
from app.services.tools.pinote_suite import parse_vn_schedule_hint


@pytest.mark.asyncio
async def test_detached_stream_continues_after_subscriber_disconnect_and_replays() -> None:
    """When the original HTTP subscriber disconnects mid-stream, the detached producer MUST finish
    and a re-attaching subscriber MUST replay 100% of buffered SSE events from index 0."""
    registry = ActiveStreamRegistry()
    produced_done = asyncio.Event()

    async def fake_stream():
        yield 'event: meta\ndata: {"run_id":"r1"}\n\n'
        await asyncio.sleep(0.02)
        yield 'event: chunk\ndata: {"delta":"Xin chào "}\n\n'
        await asyncio.sleep(0.05)
        yield 'event: chunk\ndata: {"delta":"Sếp Trí!"}\n\n'
        yield 'event: done\ndata: {"run_id":"r1"}\n\n'
        produced_done.set()

    sess = registry.start_detached(
        run_id="r1",
        conversation_id="conv-1",
        user_id="user-ceo",
        bot_id="prototype-5",
        assistant_message_id="msg-1",
        source_stream=fake_stream(),
    )

    # First subscriber disconnects right after receiving first 2 events
    disconnect_flag = False

    async def is_disc() -> bool:
        return disconnect_flag

    received_first: list[str] = []
    async for frame in registry.subscribe(sess, start_index=0, is_disconnected=is_disc):
        received_first.append(frame)
        if len(received_first) >= 2:
            disconnect_flag = True

    assert len(received_first) == 2

    # Wait for detached producer to complete WITHOUT any connected client
    await asyncio.wait_for(produced_done.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    assert sess.status == "completed"
    assert len(sess.events) == 4

    # Re-attaching subscriber replays all 4 events cleanly
    replayed = [f async for f in registry.subscribe(sess, start_index=0)]
    assert len(replayed) == 4
    assert "Sếp Trí!" in replayed[2]
    assert "event: done" in replayed[3]

    await registry.shutdown()


@pytest.mark.asyncio
async def test_parallel_multi_conversation_streams_isolated_per_user() -> None:
    """User can run multiple conversations simultaneously; active map tracks all running threads."""
    registry = ActiveStreamRegistry()
    gate_a = asyncio.Event()
    gate_b = asyncio.Event()

    async def stream_a():
        yield 'event: chunk\ndata: {"delta":"A1"}\n\n'
        await gate_a.wait()
        yield 'event: done\ndata: {"run_id":"run-a"}\n\n'

    async def stream_b():
        yield 'event: chunk\ndata: {"delta":"B1"}\n\n'
        await gate_b.wait()
        yield 'event: done\ndata: {"run_id":"run-b"}\n\n'

    sess_a = registry.start_detached(
        run_id="run-a",
        conversation_id="conv-a",
        user_id="user-ceo",
        bot_id="prototype-5",
        assistant_message_id="msg-a",
        source_stream=stream_a(),
    )
    sess_b = registry.start_detached(
        run_id="run-b",
        conversation_id="conv-b",
        user_id="user-ceo",
        bot_id="prototype-2",
        assistant_message_id="msg-b",
        source_stream=stream_b(),
    )

    await asyncio.sleep(0.02)
    assert await registry.count_running_for_user("user-ceo") == 2
    active_map = await registry.get_active_run_map_for_user("user-ceo")
    assert set(active_map.keys()) == {"conv-a", "conv-b"}

    gate_a.set()
    await asyncio.sleep(0.03)
    assert sess_a.status == "completed"
    assert sess_b.status == "running"
    assert await registry.count_running_for_user("user-ceo") == 1

    gate_b.set()
    await asyncio.sleep(0.03)
    assert sess_b.status == "completed"
    assert await registry.count_running_for_user("user-ceo") == 0

    await registry.shutdown()


def test_parse_vn_schedule_hint_handles_10h_nay() -> None:
    now = datetime(2026, 12, 11, 2, 40, tzinfo=VN_TZ)
    parsed = parse_vn_schedule_hint("Lên lịch 10h nay sếp có cuộc họp toàn công ty", now_vn=now)
    assert parsed is not None
    assert parsed["startDate"] == "2026-12-11"
    assert parsed["time"] == "10:00"


def test_meeting_intent_detects_single_and_multiturn_followups() -> None:
    # Single-turn direct
    assert detect_meeting_schedule_intent("Lên lịch 10h nay sếp có cuộc họp toàn công ty").wants_schedule
    assert detect_meeting_schedule_intent("Lên lịch cho sếp 10h họp với phòng tài chính").wants_schedule

    # Explicit Pinote must NOT trigger meeting scheduler
    history = [
        ChatMessageInput(role="user", content="Lên lịch 10h nay sếp có cuộc họp toàn công ty"),
        ChatMessageInput(
            role="assistant",
            content="Dạ, anh Trí muốn dời cuộc họp toàn công ty sang ngày nào và lúc mấy giờ ạ?",
        ),
    ]
    assert not detect_meeting_schedule_intent("Note lại đi 10h sáng họp BUD", prior_history=history).wants_schedule

    # Multi-turn follow-up #1: "Lên lịch lại cho sêps" (typo + refers to prior meeting)
    assert detect_meeting_schedule_intent("Lên lịch lại cho sêps", prior_history=history).wants_schedule

    # Multi-turn follow-up #2: "10h sáng hôm nay, cuộc họp BUD" (direct answer to assistant's time prompt)
    assert detect_meeting_schedule_intent("10h sáng hôm nay, cuộc họp BUD", prior_history=history).wants_schedule

    # Topic switch inside same thread must NOT falsely trigger meeting scheduler
    assert not detect_meeting_schedule_intent(
        "Đánh giá sức khỏe tài chính và tồn quỹ 3 pháp nhân kỳ này giúp anh",
        prior_history=history,
    ).wants_schedule


@pytest.mark.asyncio
async def test_execute_ceo_meeting_schedule_inherits_audience_across_multiturn() -> None:
    """When Turn 1 mentioned 'toàn công ty' and Turn 3 answers '10h sáng hôm nay, cuộc họp BUD',
    execute_ceo_meeting_schedule MUST inherit ALL_COMPANY and emit a meeting_action card."""
    settings = Settings(OFFICE_API_URL="")  # skip real HTTP -> emits ready pending card cleanly
    now = datetime(2026, 12, 11, 2, 45, tzinfo=VN_TZ)
    history = [
        ChatMessageInput(role="user", content="Lên lịch 10h nay sếp có cuộc họp toàn công ty"),
        ChatMessageInput(
            role="assistant",
            content="Dạ, anh Trí muốn dời cuộc họp toàn công ty sang ngày nào và lúc mấy giờ ạ?",
        ),
        ChatMessageInput(role="user", content="Lên lịch lại cho sêps"),
        ChatMessageInput(
            role="assistant",
            content="Dạ Sếp muốn lên lịch lúc mấy giờ và nội dung gì ạ?",
        ),
    ]

    with (
        patch(
            "app.services.tools.meeting_suite._load_meeting_directory",
            new=AsyncMock(
                return_value=(
                    [{"id": "dept-fin", "name": "Phòng Tài Chính", "memberCount": 5}],
                    [],
                    42,
                )
            ),
        ),
        patch(
            "app.services.tools.meeting_suite._call_pinote_json_llm",
            new=AsyncMock(
                return_value={
                    "title": "Cuộc họp BUD",
                    "description": "",
                    "scheduleType": "SCHEDULED",
                    "dateIso": "2026-12-11",
                    "startTime": "10:00",
                    "durationMinutes": 60,
                    "allCompany": True,
                    "departmentNames": [],
                    "memberNames": [],
                }
            ),
        ),
    ):
        card, directive = await execute_ceo_meeting_schedule(
            message="10h sáng hôm nay, cuộc họp BUD",
            settings=settings,
            auth_header=None,
            dbs=None,
            prior_history=history,
            now_vn=now,
        )

    assert card is not None
    assert card["kind"] == "meeting_action"
    assert card["title"] == "Cuộc họp BUD"
    assert card["audience_scope"] == "ALL_COMPANY"
    assert card["date_iso"] == "2026-12-11"
    assert card["start_time"] == "10:00"
    assert card["invited_count"] == 42
    assert "Cuộc họp BUD" in directive
