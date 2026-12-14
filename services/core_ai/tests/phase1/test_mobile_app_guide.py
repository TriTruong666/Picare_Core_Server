"""Unit tests for Picare Office Mobile App Guide, Route Registry, RBAC & Guardrails."""

from __future__ import annotations

from pathlib import Path

from app.services.handoff import pick_auto_route_bot_id
from app.services.tools.finance_audit_suite import detect_finance_audit_intent
from app.services.tools.meeting_suite import detect_meeting_schedule_intent
from app.services.tools.mobile_app_guide import (
    MOBILE_APP_SCREENS,
    detect_mobile_app_guide_intent,
    resolve_mobile_app_guide,
)
from app.services.tools.pinote_suite import detect_pinote_intent


def test_mobile_guide_positive_intents():
    positives = [
        "Pinote ở đâu trên app vậy?",
        "Cách tạo đơn nghỉ phép như thế nào?",
        "Hướng dẫn bật Face ID khóa app",
        "Mất điện thoại thì vào đâu đăng xuất thiết bị khác?",
        "Tạo bình chọn poll trên Pisocial ở đâu?",
        "Picare Office Mobile có những chức năng nào?",
        "Cho mình danh sách route của màn hình Cài đặt bảo mật 2FA",
        "Mở màn hình Tổng quan Tài chính Saleforce OMS ở đâu?",
        "Bỏ chặn tài khoản và xóa tài khoản ở đâu trong cài đặt?",
        "Gửi ticket báo lỗi IT ở đâu?",
    ]
    for q in positives:
        assert detect_mobile_app_guide_intent(q), f"Expected mobile guide intent for: {q!r}"


def test_mobile_guide_anti_false_positives():
    negatives = [
        "Doanh thu SFA tháng 11 là bao nhiêu?",
        "Kiểm tra tồn kho cận date dưới 90 ngày ở Kho Online",
        "Đánh giá chuyên sâu sức khỏe tài chính kỳ hiện tại",
        "So sánh chiến lược phân phối với Hasaki và Watsons",
        "Duyệt phiếu chi đang chờ duyệt giúp sếp",
        "Note lại giúp mình 3 đầu việc chiều nay: gọi đối tác, gửi báo giá, họp 4h",
        "Lên lịch cho sếp 10h sáng mai họp với phòng Tài chính",
        "Hôm nay áp lực quá, cảm thấy đuối thật sự",
        "Quy định số ngày phép năm của công ty Picare là bao nhiêu?",
    ]
    for q in negatives:
        assert not detect_mobile_app_guide_intent(q), f"Unexpected mobile guide trigger for: {q!r}"


def test_pinote_and_meeting_howto_guards_do_not_auto_create():
    pinote_howto = detect_pinote_intent("Pinote nằm ở đâu và cách tạo Pinote như thế nào?")
    assert not pinote_howto.wants_create

    pinote_create = detect_pinote_intent("Note lại giúp mình mai 9h gửi báo giá cho khách")
    assert pinote_create.wants_create

    meeting_howto = detect_meeting_schedule_intent(
        "Cách tạo cuộc họp trực tuyến trên app Picare Office như thế nào?",
    )
    assert not meeting_howto.wants_schedule

    meeting_create = detect_meeting_schedule_intent(
        "Lên lịch cho sếp 10h sáng mai họp với phòng Tài chính",
    )
    assert meeting_create.wants_schedule


def test_finance_audit_does_not_hijack_mobile_overview_location_question():
    fa = detect_finance_audit_intent(
        "Sếp muốn xem màn hình Tổng quan Tài chính, Saleforce, OMS và nút Đánh giá AI ở đâu?",
        bot_id="prototype-5",
        effective_role="ceo",
    )
    assert not fa.active

    real_fa = detect_finance_audit_intent(
        "Đánh giá chuyên sâu sức khỏe tài chính và kế toán kỳ hiện tại",
        bot_id="prototype-5",
        effective_role="ceo",
    )
    assert real_fa.active and real_fa.wants_audit_card


def test_rbac_intern_blocked_from_leave_expense_overview_but_allowed_tasks_pinote():
    res_leave = resolve_mobile_app_guide(
        "Mở màn hình tạo Đơn nghỉ phép ở đâu?",
        effective_role="intern",
    )
    assert res_leave.active
    assert len(res_leave.nav_cards) == 0
    assert len(res_leave.blocked_screens) >= 1
    assert "GIỚI HẠN PHÂN QUYỀN" in res_leave.snapshot_text

    res_expense = resolve_mobile_app_guide(
        "Cách tạo Đơn chi phí thanh toán ở đâu?",
        effective_role="intern",
    )
    assert res_expense.active
    assert len(res_expense.nav_cards) == 0
    assert len(res_expense.blocked_screens) >= 1

    res_tasks_pinote = resolve_mobile_app_guide(
        "Màn hình Tasks và Pinote nằm ở đâu?",
        effective_role="intern",
    )
    assert res_tasks_pinote.active
    assert len(res_tasks_pinote.nav_cards) >= 1
    card_ids = {c["screen_id"] for c in res_tasks_pinote.nav_cards}
    assert "pinote_board" in card_ids or "tasks_home" in card_ids


def test_rbac_sales_blocked_from_finance_overview_while_ceo_and_finance_allowed():
    res_sales = resolve_mobile_app_guide(
        "Cho mình mở màn hình Tổng quan Tài chính Saleforce OMS ở đâu?",
        effective_role="sales",
    )
    assert res_sales.active
    assert len(res_sales.nav_cards) == 0
    assert any(s.screen_id == "finance_overview" for s in res_sales.blocked_screens)

    for role in ("ceo", "finance", "admin"):
        res_ok = resolve_mobile_app_guide(
            "Mở màn hình Tổng quan Tài chính Saleforce OMS và nút Đánh giá AI ở đâu?",
            effective_role=role,
        )
        assert res_ok.active
        assert any(c["screen_id"] == "finance_overview" for c in res_ok.nav_cards)


def test_handoff_stays_on_current_bot_for_mobile_guide_questions():
    # Even when sales asks prototype-4 about Leave/Finance UI location, stay on current bot!
    target_bot, reason = pick_auto_route_bot_id(
        current_bot_id="prototype-4",
        effective_role="sales",
        message="Cách tạo đơn nghỉ phép và bật Face ID trên app ở đâu?",
        response_mode="concise_direct",
        allowed_bot_ids={"prototype-1", "prototype-2", "prototype-3", "prototype-4"},
    )
    assert target_bot is None and reason is None


def test_canonical_registry_spelling_and_routes():
    # Also verify overview query emits valid nav cards
    ov = resolve_mobile_app_guide(
        "Picare Office Mobile có những chức năng chính và màn hình nào? "
        "Giới thiệu giúp mình cấu trúc thanh điều hướng trên app.",
        effective_role="sales",
    )
    assert ov.active and ov.is_overview and len(ov.nav_cards) >= 1

    seen_ids: set[str] = set()
    valid_prefixes = ("/(app)", "/legal", "/intern/", "/member/", "/interview/")
    for spec in MOBILE_APP_SCREENS:
        assert spec.screen_id not in seen_ids, f"Duplicate screen_id: {spec.screen_id}"
        seen_ids.add(spec.screen_id)
        assert spec.route_path.startswith(valid_prefixes), f"Unexpected route: {spec.route_path}"
        # Strict Pinote branding check (never PiNote)
        combined = " ".join([spec.title, spec.summary, spec.nav_breadcrumb, *spec.steps])
        assert "PiNote" not in combined, f"Found forbidden PiNote spelling in {spec.screen_id}"

    # Verify bundled handbook exists and has zero PiNote typo
    handbook_path = (
        Path(__file__).resolve().parents[2] / "app" / "data" / "picare_office_mobile_guide.md"
    )
    assert handbook_path.exists()
    content = handbook_path.read_text(encoding="utf-8")
    assert "PiNote" not in content
    assert "/(app)/settings/biometric" in content
    assert "/(app)?section=pinote" in content
