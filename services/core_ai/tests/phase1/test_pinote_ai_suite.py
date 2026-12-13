from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import app
from app.models.chat import ChatConversation, ChatMessage
from app.services.handoff import pick_auto_route_bot_id, pick_handoff_target_bot_id
from app.services.orchestrator import _resolve_user_attachments
from app.services.tools.meeting_suite import (
    auto_create_pinote_via_office,
    detect_meeting_schedule_intent,
    execute_ceo_meeting_schedule,
)
from app.services.tools.pinote_suite import (
    VN_TZ,
    detect_pinote_intent,
    fetch_user_pinotes_snapshot,
    parse_vn_schedule_hint,
)


def test_detect_pinote_intent_read_and_create() -> None:
    i_create = detect_pinote_intent("Note lại giúp anh 9h sáng mai họp với Hasaki về bảng giá SVR")
    assert i_create.wants_create is True

    i_write_note = detect_pinote_intent("Viết giúp anh một cái note chuẩn bị họp quý 1 với Hasaki")
    assert i_write_note.wants_create is True

    i_note_dum = detect_pinote_intent("Note dùm anh sáng mai mang hợp đồng đi ký")
    assert i_note_dum.wants_create is True

    i_note_giup = detect_pinote_intent("Note giúp sếp ngân sách marketing quý 2")
    assert i_note_giup.wants_create is True

    # Meeting scheduling MUST NOT be mistaken for personal Pinote
    m_sched = detect_meeting_schedule_intent("Lên lịch cho sếp 10h họp với phòng tài chính")
    assert m_sched.wants_schedule is True
    assert detect_pinote_intent("Lên lịch cho sếp 10h họp với phòng tài chính").wants_create is False

    # Personal note mentioning a meeting stays Pinote, NOT a company meeting room
    assert detect_meeting_schedule_intent("Note lại giúp anh 9h sáng mai họp với Hasaki").wants_schedule is False

    i_remind = detect_pinote_intent("Nhắc anh 14h30 thứ 6 họp tổng kết doanh thu")
    assert i_remind.wants_create is True

    i_read = detect_pinote_intent("Tuần này anh có Pinote lịch nhắc gì quan trọng không?")
    assert i_read.wants_read is True
    assert i_read.wants_create is False

    i_read_topic = detect_pinote_intent("Hôm trước anh ghi chú ý tưởng gì về Paxmoly ấy nhỉ?")
    assert i_read_topic.wants_read is True
    assert i_read_topic.wants_create is False

    i_both = detect_pinote_intent("Rà lại các Pinote đầu tuần rồi tạo Pinote tổng hợp cho sáng mai")
    assert i_both.wants_read is True
    assert i_both.wants_create is True

    # Normal non-Pinote query must not trigger Pinote
    i_normal = detect_pinote_intent("Báo cáo doanh thu SFA tháng 11")
    assert i_normal.has_any is False


def test_pinote_all_5_bots_and_p5_exclusive_meeting_routing() -> None:
    # 1. ALL 5 bots have permission for personal Pinote -> stay on current bot, zero handoff cards
    for bot_id, role in (
        ("prototype-1", "sales"),
        ("prototype-2", "finance"),
        ("prototype-3", "hr"),
        ("prototype-4", "sales"),
        ("prototype-5", "ceo"),
    ):
        t_pin, _ = pick_auto_route_bot_id(
            current_bot_id=bot_id,
            effective_role=role,  # type: ignore[arg-type]
            message="Note dùm anh 9h sáng mai họp Hasaki chốt ngân sách 50 triệu",
            response_mode="normal",
        )
        assert t_pin is None
        h_pin = pick_handoff_target_bot_id(
            current_bot_id=bot_id,
            effective_role=role,  # type: ignore[arg-type]
            message="Note dùm anh 9h sáng mai họp Hasaki chốt ngân sách 50 triệu",
            response_mode="normal",
        )
        assert h_pin is None

    # 2. Company meeting scheduling is exclusive to CEO on Prototype-5
    t_ceo_meet, r_ceo_meet = pick_auto_route_bot_id(
        current_bot_id="prototype-1",
        effective_role="ceo",
        message="Lên lịch cho sếp 10h họp với phòng tài chính",
        response_mode="normal",
    )
    assert t_ceo_meet == "prototype-5"
    assert r_ceo_meet == "ceo_meeting_scheduler_p5"

    # CEO already on Prototype-5 stays on Prototype-5 with no handoff card
    t_ceo5_meet, _ = pick_auto_route_bot_id(
        current_bot_id="prototype-5",
        effective_role="ceo",
        message="Lên lịch cho sếp 10h họp với phòng tài chính",
        response_mode="normal",
    )
    assert t_ceo5_meet is None
    assert (
        pick_handoff_target_bot_id(
            current_bot_id="prototype-5",
            effective_role="ceo",
            message="Lên lịch cho sếp 10h họp với phòng tài chính",
            response_mode="normal",
        )
        is None
    )

    # Non-CEO asking to schedule a company meeting does NOT get routed to Prototype-5
    t_sales_meet, _ = pick_auto_route_bot_id(
        current_bot_id="prototype-4",
        effective_role="sales",
        message="Lên lịch 10h họp với phòng tài chính",
        response_mode="normal",
    )
    assert t_sales_meet is None


@pytest.mark.asyncio
async def test_auto_create_pinote_and_ceo_meeting_via_office_api() -> None:
    settings = get_settings()

    class FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    class FakeAsyncClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def get(self, url: str, **_kwargs: Any) -> FakeResp:
            calls.append(("GET", url, None))
            if url.endswith("/api/v1/pinotes/tags"):
                return FakeResp(
                    200,
                    {"data": [{"id": "tag-uuid-1", "name": "Họp"}]},
                )
            if url.endswith("/api/v1/meetings/bootstrap"):
                return FakeResp(
                    200,
                    {
                        "data": {
                            "departments": [
                                {
                                    "id": "dept-fin-1",
                                    "name": "Phòng Tài Chính",
                                    "memberCount": 4,
                                }
                            ],
                            "members": [
                                {
                                    "id": "mem-1",
                                    "fullName": "Nguyễn Kế Toán",
                                    "departmentId": "dept-fin-1",
                                    "departmentName": "Phòng Tài Chính",
                                }
                            ],
                            "companyTotalMembers": 30,
                        }
                    },
                )
            return FakeResp(404, {})

        async def post(self, url: str, json: dict[str, Any] | None = None, **_kwargs: Any) -> FakeResp:
            calls.append(("POST", url, json))
            if url.endswith("/api/v1/pinotes"):
                return FakeResp(201, {"data": {"id": "note-created-99"}})
            if url.endswith("/api/v1/meetings"):
                # Simulate 403 on MY_DEPARTMENTS -> automatic retry with SPECIFIC_MEMBERS!
                if json and json.get("audienceScope") == "MY_DEPARTMENTS":
                    return FakeResp(403, {"message": "Không đủ quyền chọn phòng ban"})
                return FakeResp(
                    201,
                    {
                        "data": {
                            "id": "meet-uuid-88",
                            "code": "OMT-111226-001",
                            "title": (json or {}).get("title", "Họp với Phòng Tài Chính"),
                            "scheduleType": "SCHEDULED",
                            "status": "UPCOMING",
                            "dateIso": "2026-12-11",
                            "startTime": "10:00",
                            "durationMinutes": 60,
                            "timeLabel": "10:00 – 11:00 · Hôm nay",
                            "audienceScope": "SPECIFIC_MEMBERS",
                            "invitedCount": 4,
                        }
                    },
                )
            return FakeResp(404, {})

    with (
        patch("app.services.tools.meeting_suite.httpx.AsyncClient", FakeAsyncClient),
        patch("app.services.tools.meeting_suite._call_pinote_json_llm", new=AsyncMock(return_value=None)),
    ):
        # 1. Auto-save personal Pinote via Office API
        card, auto_saved, err = await auto_create_pinote_via_office(
            pinote_card={
                "kind": "pinote_action",
                "action_id": "pinote-auto1",
                "title": "Họp Hasaki",
                "content": "- Mang bảng giá SVR",
                "suggested_tags": ["Họp"],
                "schedule": None,
                "status": "pending",
            },
            settings=settings,
            auth_header="Bearer real-jwt-token-xyz",
        )
        assert err is None
        assert auto_saved is True
        assert card["status"] == "saved"
        assert card["saved_note_id"] == "note-created-99"

        # 2. Exclusive Prototype-5 CEO auto-scheduling meeting with Phòng Tài Chính
        now_vn = datetime(2026, 12, 11, 8, 0, tzinfo=VN_TZ)
        meet_card, directive = await execute_ceo_meeting_schedule(
            message="Lên lịch cho sếp 10h họp với phòng tài chính",
            settings=settings,
            auth_header="Bearer real-jwt-token-xyz",
            dbs=None,
            now_vn=now_vn,
        )
        assert meet_card is not None
        assert meet_card["status"] == "created"
        assert meet_card["meeting_id"] == "meet-uuid-88"
        assert meet_card["meeting_code"] == "OMT-111226-001"
        assert meet_card["audience_label"] == "Phòng Tài Chính"
        assert "OMT-111226-001" in directive


def test_parse_vn_schedule_hint_vietnamese_dates_and_times() -> None:
    # Thursday 2026-12-10 10:00 VN
    now_vn = datetime(2026, 12, 10, 10, 0, tzinfo=VN_TZ)

    s1 = parse_vn_schedule_hint("Nhắc anh 9h sáng ngày mai họp Hasaki", now_vn=now_vn)
    assert s1 == {
        "mode": "reminder",
        "startDate": "2026-12-11",
        "endDate": "2026-12-11",
        "time": "09:00",
        "allDay": False,
    }

    s2 = parse_vn_schedule_hint("Thứ 6 lúc 2 giờ chiều review tồn kho WMS", now_vn=now_vn)
    assert s2 is not None
    assert s2["startDate"] == "2026-12-11"
    assert s2["time"] == "14:00"
    assert s2["allDay"] is False

    s3 = parse_vn_schedule_hint("Ngày 20/12 8h tối tiệc cuối năm", now_vn=now_vn)
    assert s3 is not None
    assert s3["startDate"] == "2026-12-20"
    assert s3["time"] == "20:00"

    s4 = parse_vn_schedule_hint("Ngày mốt gửi hợp đồng cho đối tác", now_vn=now_vn)
    assert s4 is not None
    assert s4["startDate"] == "2026-12-12"
    assert s4["allDay"] is True
    assert "time" not in s4


@pytest.mark.asyncio
async def test_fetch_user_pinotes_snapshot_enforces_strict_user_isolation() -> None:
    captured_params: list[dict[str, Any]] = []
    owner_uid = str(uuid.uuid4())

    class FakeDbs:
        def is_configured(self, source: str) -> bool:
            return source == "office"

        async def query_rows(
            self, source: str, sql: str, params: dict[str, Any] | None = None
        ) -> list[dict[str, Any]]:
            assert source == "office"
            assert "user_id = CAST(:uid AS uuid)" in sql
            captured_params.append(dict(params or {}))
            if "FROM pinotes" in sql:
                return [
                    {
                        "note_id": str(uuid.uuid4()),
                        "title": "Họp Hasaki Q1",
                        "content": "Chuẩn bị bảng giá SVR & Paxmoly",
                        "schedule_mode": "reminder",
                        "schedule_start_date": "2099-01-15",
                        "schedule_end_date": "2099-01-15",
                        "schedule_time": "09:00",
                        "schedule_all_day": False,
                        "created_at": "2026-12-10T01:00:00+07:00",
                        "updated_at": "2026-12-10T02:00:00+07:00",
                        "tag_names": ["Họp", "Quan trọng"],
                    }
                ]
            return [{"tag_id": str(uuid.uuid4()), "name": "Họp"}]

    data, summary = await fetch_user_pinotes_snapshot(
        FakeDbs(),  # type: ignore[arg-type]
        user_id=owner_uid,
        query="Hôm trước anh ghi chú gì về Hasaki?",
    )
    assert data["total_notes"] == 1
    assert len(data["upcoming_scheduled"]) == 1
    assert len(data["matched_notes"]) == 1
    assert data["matched_notes"][0]["title"] == "Họp Hasaki Q1"
    assert all(p.get("uid") == owner_uid for p in captured_params)
    assert "1 ghi chú Pinote" in summary

    # Non-UUID dev preview user ID returns clean empty without raising
    empty_data, _ = await fetch_user_pinotes_snapshot(
        FakeDbs(),  # type: ignore[arg-type]
        user_id="mobile-dev-ceo",
        query="pinote",
    )
    assert empty_data["total_notes"] == 0


@pytest.mark.asyncio
async def test_resolve_user_pinote_attachment_injects_llm_context() -> None:
    stored, ctx, images, kb_prompts = await _resolve_user_attachments(
        [
            {
                "kind": "user_pinote",
                "pinote_id": "note-abc",
                "title": "Ý tưởng đẩy doanh số Q1",
                "content": "- Tập trung combo SVR\n- Đẩy livestream TikTok 20h",
                "tags": ["Ý tưởng", "Công việc"],
                "schedule": {
                    "mode": "reminder",
                    "startDate": "2026-12-15",
                    "time": "09:30",
                    "allDay": False,
                },
            }
        ],
        user_id="user-1",
        is_admin=False,
        settings=get_settings(),
        redis=None,
        storage_client=None,
    )
    assert len(stored) == 1
    assert stored[0]["kind"] == "user_pinote"
    assert stored[0]["pinote_id"] == "note-abc"
    assert "Ý tưởng đẩy doanh số Q1" in ctx
    assert "Tập trung combo SVR" in ctx
    assert "2026-12-15 09:30" in ctx
    assert images == []
    assert kb_prompts == []


@pytest.mark.asyncio
async def test_pinote_assist_and_action_status_endpoints() -> None:
    owner_uid = f"pinote-owner-{uuid.uuid4().hex[:8]}"
    other_uid = f"pinote-other-{uuid.uuid4().hex[:8]}"
    owner_headers = {"Authorization": f"Bearer dev-preview:ceo:{owner_uid}"}
    other_headers = {"Authorization": f"Bearer dev-preview:sales:{other_uid}"}

    async with app.router.lifespan_context(app):
        # Seed a real conversation & message containing a pending pinote_action card
        conv_id = uuid.uuid4()
        msg_id = uuid.uuid4()
        async with app.state.db_session_factory() as db:
            conv = ChatConversation(
                id=conv_id,
                user_id=owner_uid,
                user_role="ceo",
                bot_id="prototype-5",
                title="Test Pinote Action",
                source_channel="mobile",
                message_count=1,
            )
            msg = ChatMessage(
                id=msg_id,
                conversation_id=conv_id,
                turn_index=1,
                role="assistant",
                content="Em đã chuẩn bị sẵn thẻ Pinote cho Sếp.",
                attachments=[
                    {
                        "kind": "pinote_action",
                        "action_id": "pinote-test01",
                        "title": "Họp Hasaki Q1",
                        "content": "Mang bảng giá SVR",
                        "suggested_tags": ["Họp"],
                        "schedule": {
                            "mode": "reminder",
                            "startDate": "2026-12-11",
                            "endDate": "2026-12-11",
                            "time": "09:00",
                            "allDay": False,
                        },
                        "status": "pending",
                    }
                ],
            )
            db.add(conv)
            db.add(msg)
            await db.commit()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Empty pinote-assist returns 400
            r_empty = await client.post(
                "/api/v1/chat/pinote-assist",
                headers=owner_headers,
                json={"mode": "organize", "title": "", "content": "   "},
            )
            assert r_empty.status_code == 400

            # 2. Valid pinote-assist returns structured JSON
            fake_assist = {
                "title": "Kế hoạch họp Hasaki Q1",
                "content": "- Chuẩn bị bảng giá SVR\n- Chốt ngân sách trưng bày",
                "suggested_tags": ["Họp", "Công việc"],
                "schedule": {
                    "mode": "reminder",
                    "startDate": "2026-12-11",
                    "endDate": "2026-12-11",
                    "time": "09:00",
                    "allDay": False,
                },
                "summary": "Đã chuẩn hóa thành 2 đầu việc kèm lịch nhắc 09:00 ngày 11/12.",
                "latency_ms": 310,
            }
            with patch(
                "app.api.v1.chat.run_pinote_editor_assist",
                new=AsyncMock(return_value=fake_assist),
            ):
                r_ok = await client.post(
                    "/api/v1/chat/pinote-assist",
                    headers=owner_headers,
                    json={
                        "mode": "organize",
                        "title": "Họp Hasaki",
                        "content": "sáng mai 9h họp hasaki nhớ mang bảng giá svr và chốt ngân sách trưng bày",
                        "existing_tags": ["Họp", "Công việc"],
                    },
                )
                assert r_ok.status_code == 200
                assert r_ok.json()["data"]["title"] == "Kế hoạch họp Hasaki Q1"

            # 3. Non-owner cannot patch someone else's pinote_action
            r_forbid = await client.patch(
                f"/api/v1/messages/{msg_id}/pinote-actions/pinote-test01",
                headers=other_headers,
                json={"status": "saved", "saved_note_id": "note-999"},
            )
            assert r_forbid.status_code == 403

            # 4. Owner marks pinote_action saved -> persisted on ChatMessage
            r_patch = await client.patch(
                f"/api/v1/messages/{msg_id}/pinote-actions/pinote-test01",
                headers=owner_headers,
                json={"status": "saved", "saved_note_id": "note-999"},
            )
            assert r_patch.status_code == 200
            assert r_patch.json()["data"]["action"]["status"] == "saved"
            assert r_patch.json()["data"]["action"]["saved_note_id"] == "note-999"

            # 5. Streaming pinote-assist SSE emits status, thought, and done events
            async def fake_stream(**_kwargs: Any):
                yield (
                    "status",
                    {
                        "stage": "reading",
                        "label": "Đang đọc toàn bộ nội dung ghi chú...",
                        "detail": "Giữ nguyên số liệu gốc",
                    },
                )
                yield (
                    "thought",
                    {
                        "title": "Phân nhóm mục tiêu & đầu việc họp Hasaki",
                        "body": "Tách rõ nội dung bảng giá SVR và ngân sách trưng bày.",
                    },
                )
                yield ("done", fake_assist)

            with patch(
                "app.api.v1.chat.stream_pinote_editor_assist",
                side_effect=fake_stream,
            ):
                r_stream = await client.post(
                    "/api/v1/chat/pinote-assist/stream",
                    headers=owner_headers,
                    json={
                        "mode": "organize",
                        "title": "Họp Hasaki",
                        "content": "sáng mai 9h họp hasaki",
                        "existing_tags": ["Họp"],
                    },
                )
                assert r_stream.status_code == 200
                assert "text/event-stream" in r_stream.headers.get("content-type", "")
                body_text = r_stream.text
                assert "event: status" in body_text
                assert "event: thought" in body_text
                assert "event: done" in body_text
                assert "Kế hoạch họp Hasaki Q1" in body_text

        # Clean up seeded test conversation
        async with app.state.db_session_factory() as db:
            conv_del = await db.get(ChatConversation, conv_id)
            if conv_del is not None:
                await db.delete(conv_del)
                await db.commit()
