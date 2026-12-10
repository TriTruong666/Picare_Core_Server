from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.auth import normalize_role
from app.schemas.chat import ExecutiveActionExecuteRequest
from app.services.eval_suite_d_executive import SUITE_D_CASES
from app.services.tools.executive_suite import (
    ExecutiveBlockStreamFilter,
    ExecutiveContextData,
    ExecutiveIntent,
    _compute_expense_recommendation,
    build_executive_directive,
    detect_executive_intent,
    finalize_executive_turn_output,
    is_executive_p5_turn,
)


def test_rbac_strict_prototype5_ceo_only() -> None:
    bots = ("prototype-1", "prototype-2", "prototype-3", "prototype-4", "prototype-5")
    roles = ("ceo", "admin", "finance", "sales", "marketing_ecom", "operations", "hr_admin")
    for b in bots:
        for r in roles:
            expected = b == "prototype-5" and r == "ceo"
            assert is_executive_p5_turn(b, r) is expected
            intent = detect_executive_intent(
                "Mô phỏng 3 kịch bản giảm giá và duyệt phiếu chi APR-TH-091226-000002, giao Phòng Tài Chính",
                bot_id=b,
                effective_role=r,  # type: ignore[arg-type]
            )
            assert intent.eligible is expected
            if not expected:
                assert intent.has_any is False


def test_suite_d_has_15_scenarios_and_accurate_intent_routing() -> None:
    assert len(SUITE_D_CASES) == 15

    for idx, case in enumerate(SUITE_D_CASES, start=1):
        role = normalize_role(case["test_role"])
        tags = set(case["tags"])
        intent = detect_executive_intent(
            case["question"],
            bot_id=case["bot_id"],
            effective_role=role,
        )

        if "expect_expense_action" in tags:
            assert intent.eligible is True, f"Case {idx} should be eligible"
            assert intent.wants_expense_action is True, f"Case {idx} should trigger expense_action"
            assert intent.wants_decision_matrix is False, f"Case {idx} should not trigger matrix"
            assert intent.wants_delegation is False, f"Case {idx} should not trigger delegation"

        if "expect_delegation_action" in tags:
            assert intent.eligible is True, f"Case {idx} should be eligible"
            assert intent.wants_delegation is True, f"Case {idx} should trigger delegation"
            if "expect_delegation_chat" in tags:
                assert intent.delegation_channel == "chat_message", f"Case {idx} should be chat_message"
            else:
                assert intent.delegation_channel == "task", f"Case {idx} should be task"

        if "expect_decision_matrix" in tags:
            assert intent.eligible is True, f"Case {idx} should be eligible"
            assert intent.wants_decision_matrix is True, f"Case {idx} should trigger decision_matrix"

        if "forbid_executive_cards" in tags:
            assert intent.has_any is False, f"Case {idx} MUST NOT activate executive features: {intent}"


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 7, 19])
def test_stream_filter_zero_leak_across_arbitrary_splits(chunk_size: int) -> None:
    prose = (
        "Dạ thưa Sếp, em đã mô phỏng 3 kịch bản chiến lược và chuẩn bị sẵn chỉ đạo:\n\n"
        "- Kịch bản Cơ sở giữ biên lợi nhuận ổn định.\n"
        "- Đã chuẩn bị thẻ chỉ đạo cho Phòng Tài Chính."
    )
    hidden = (
        "\n\n```picare_decision_matrix\n"
        '{"title":"Siết công nợ B2B 45 -> 30 ngày","executive_verdict":"Nên áp dụng phân nhóm đại lý.",'
        '"scenarios":['
        '{"id":"conservative","label":"Thận trọng","probability_pct":25,"revenue_impact":"-8%","margin_impact":"+0.5%","cashflow_impact":"+1.2 tỷ","summary":"Một số đại lý giảm nhập.","key_trigger":"Đại lý top 10 chuyển sang đối thủ"},'
        '{"id":"base","label":"Cơ sở","probability_pct":55,"revenue_impact":"-2%","margin_impact":"+0.8%","cashflow_impact":"+2.8 tỷ","summary":"Cân bằng dòng tiền tốt.","key_trigger":"Áp dụng bậc chiết khấu trả sớm"},'
        '{"id":"optimistic","label":"Tích cực","probability_pct":20,"revenue_impact":"+3%","margin_impact":"+1.1%","cashflow_impact":"+4.0 tỷ","summary":"Vòng quay vốn tăng mạnh.","key_trigger":"Tỷ lệ thanh toán đúng hạn > 92%"}],'
        '"options":[{"id":"opt_1","name":"Siết phân tầng theo hạng đại lý","recommended":true,"impact_score":"Cao","risk_level":"Trung bình","payback_horizon":"1 tháng","pros":["Giữ chân nhóm A"],"cons":["Cần rà soát tay"]}],'
        '"devils_advocate":['
        '{"title":"Rủi ro mất đại lý lớn","risk_point":"Đại lý hạng A có thể cắt đơn nếu bị siết đột ngột.","severity":"critical","guardrail":"Miễn áp dụng 60 ngày đầu cho Top 10 đại lý thanh toán tốt."},'
        '{"title":"Tồn kho tăng cục bộ","risk_point":"Hàng cận date chậm luân chuyển nếu giảm lực đẩy B2B.","severity":"high","guardrail":"Gắn ưu đãi riêng cho nhóm SKU còn < 9 tháng hạn."}'
        "]}\n```\n\n"
        "```picare_executive_delegation\n"
        '{"items":[{"channel":"task","department":"Phòng Tài Chính","assignee_name":"Trần Thị Thu Dung",'
        '"title":"Rà soát phân nhóm công nợ B2B","directive_body":"Họp cùng Kinh doanh chốt danh sách đại lý quá hạn trước thứ Sáu.",'
        '"due_label":"Trước 17:00 Thứ Sáu","priority":"high",}]}\n```'
    )
    full = prose + hidden

    flt = ExecutiveBlockStreamFilter()
    emitted: list[str] = []
    for i in range(0, len(full), chunk_size):
        vis, _kind = flt.feed(full[i : i + chunk_size])
        if vis:
            emitted.append(vis)
    emitted.append(flt.flush())
    visible_stream = "".join(emitted)

    assert "picare_decision_matrix" not in visible_stream
    assert "picare_executive_delegation" not in visible_stream
    assert '"executive_verdict"' not in visible_stream
    assert "Siết công nợ B2B" not in visible_stream
    assert "Dạ thưa Sếp" in visible_stream

    ctx = ExecutiveContextData(
        directory_members=[
            {
                "member_id": "mem-fin-001",
                "full_name": "Trần Thị Thu Dung",
                "position": "Kế toán Trưởng",
                "department_name": "Phòng Tài Chính",
            }
        ]
    )
    intent = ExecutiveIntent(
        eligible=True,
        wants_decision_matrix=True,
        wants_delegation=True,
        delegation_channel="task",
    )
    out = finalize_executive_turn_output(
        visible_text=visible_stream,
        captured_hidden_raw=flt.captured_raw,
        intent=intent,
        ctx=ctx,
    )
    assert out.decision_matrix is not None
    assert len(out.decision_matrix["scenarios"]) == 3
    assert len(out.decision_matrix["devils_advocate"]) == 2
    assert len(out.executive_actions) == 1
    deleg = out.executive_actions[0]
    assert deleg["action_type"] == "delegation"
    assert deleg["assignee_member_id"] == "mem-fin-001"
    assert deleg["assignee_name"] == "Trần Thị Thu Dung"
    assert deleg["verified_directory"] is True


def test_stream_filter_preserves_normal_code_blocks() -> None:
    text = "Ví dụ công thức:\n```python\nmargin = (rev - cogs) / rev\n```\nXong ạ."
    flt = ExecutiveBlockStreamFilter()
    out = []
    for ch in text:
        v, _ = flt.feed(ch)
        out.append(v)
    out.append(flt.flush())
    assert "".join(out) == text


def test_defense_in_depth_non_eligible_drops_all_cards() -> None:
    raw = (
        "Phân tích bình thường.\n"
        "```picare_decision_matrix\n"
        '{"title":"Leak","executive_verdict":"Bad","scenarios":[{"id":"base"}],"devils_advocate":[{"title":"A","risk_point":"B"}]}\n'
        "```"
    )
    out = finalize_executive_turn_output(
        visible_text=raw,
        captured_hidden_raw="",
        intent=ExecutiveIntent(eligible=False),
        ctx=ExecutiveContextData(),
    )
    assert out.decision_matrix is None
    assert out.executive_actions == []
    assert "picare_decision_matrix" not in out.clean_text
    assert "Phân tích bình thường." in out.clean_text


def test_expense_recommendation_rules_and_directive_generation() -> None:
    assert _compute_expense_recommendation(
        raw_status="PENDING", budget_status="OVER_BUDGET", amount_vnd=2_000_000, dept_util_pct=112.0
    )[0] == "RECOMMEND_REJECT"
    assert _compute_expense_recommendation(
        raw_status="PENDING", budget_status="NEAR_LIMIT", amount_vnd=6_000_000, dept_util_pct=86.0
    )[0] == "NEED_REVIEW"
    assert _compute_expense_recommendation(
        raw_status="PENDING", budget_status="WITHIN_BUDGET", amount_vnd=5_000_000, dept_util_pct=42.0
    )[0] == "RECOMMEND_APPROVE"
    assert _compute_expense_recommendation(
        raw_status="PAID", budget_status="WITHIN_BUDGET", amount_vnd=1_500_000, dept_util_pct=30.0
    )[0] == "ALREADY_SETTLED"

    directive = build_executive_directive(
        ExecutiveIntent(eligible=True, wants_decision_matrix=True, wants_delegation=True),
        ExecutiveContextData(),
    )
    assert "picare_decision_matrix" in directive
    assert "picare_executive_delegation" in directive


def test_execute_action_request_validation() -> None:
    req = ExecutiveActionExecuteRequest(decision="approve", note="Đồng ý chi")
    assert req.decision == "approve"
    with pytest.raises(ValidationError):
        ExecutiveActionExecuteRequest(decision="force_delete")  # type: ignore[arg-type]

    for phrase in (
        "Xem phiếu chi đang chờ duyệt giúp Sếp",
        "Có những phiếu chi cần duyệt nào không?",
        "Đề xuất chi đang chờ duyệt của phòng Logistics",
    ):
        it = detect_executive_intent(phrase, bot_id="prototype-5", effective_role="ceo")
        assert it.wants_expense_action is True, f"Failed phrase: {phrase}"


def test_prototype5_ceo_addressing_vip_vs_other_ceo() -> None:
    from app.services.orchestrator import resolve_addressing_rule

    trung = resolve_addressing_rule(
        effective_role="ceo",
        message="Xem doanh thu tháng này",
        bot_id="prototype-5",
        user_full_name="Nguyễn Thành Trung",
        user_gender="MALE",
        source_channel="mobile",
    )
    assert "Sếp Trung" in trung

    hanh = resolve_addressing_rule(
        effective_role="ceo",
        message="Xem doanh thu tháng này",
        bot_id="prototype-5",
        user_full_name="Lê Thị Bích Hạnh",
        user_gender="FEMALE",
        source_channel="mobile",
    )
    assert "Sếp Hạnh" in hanh

    other_male_ceo = resolve_addressing_rule(
        effective_role="ceo",
        message="Xem doanh thu tháng này",
        bot_id="prototype-5",
        user_full_name="Trần Minh Tuấn",
        user_gender="MALE",
        source_channel="mobile",
    )
    assert "anh Tuấn" in other_male_ceo
    assert "TUYỆT ĐỐI KHÔNG gọi người dùng này là 'Sếp'" in other_male_ceo

    other_female_ceo = resolve_addressing_rule(
        effective_role="ceo",
        message="Xem doanh thu tháng này",
        bot_id="prototype-5",
        user_full_name="Nguyễn Thu Thảo",
        user_gender="FEMALE",
        source_channel="mobile",
    )
    assert "chị Thảo" in other_female_ceo
    assert "TUYỆT ĐỐI KHÔNG gọi người dùng này là 'Sếp'" in other_female_ceo
