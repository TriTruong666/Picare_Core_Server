from __future__ import annotations

from datetime import date

import pytest

from app.services.eq_and_milestones import (
    build_eq_directive,
    build_milestone_directive,
    build_simulated_milestone,
    claim_daily_milestone_greeting,
    compute_member_milestones,
    detect_empathy_intent,
)
from app.services.handoff import pick_auto_route_bot_id
from app.services.orchestrator import classify_response_mode
from app.services.tools.analytics_cards import build_enterprise_visual_bundle
from app.services.tools.enterprise_tools import EnterpriseToolExecution, select_enterprise_tools


class _FakeRedis:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self._store:
            return False
        self._store[key] = value
        return True


def test_detect_empathy_intent_classifies_emotions_without_hijacking_work_queries():
    stress = detect_empathy_intent("Hôm nay áp lực KPI quá, deadline thở không ra hơi luôn.")
    assert stress.is_empathy_chat is True
    assert stress.category == "vent_work_stress"
    assert stress.is_sensitive_vent is True
    assert stress.suggested_mood == "sad"

    interpersonal = detect_empathy_intent(
        "Đồng nghiệp khó chịu làm mình bực quá, muốn nghỉ việc cho rồi."
    )
    assert interpersonal.is_empathy_chat is True
    assert interpersonal.category == "vent_interpersonal"
    assert interpersonal.is_sensitive_vent is True

    win = detect_empathy_intent("Nay chốt được deal to quá vui luôn, vượt KPI rồi!")
    assert win.is_empathy_chat is True
    assert win.category == "personal_win"
    assert win.is_sensitive_vent is False
    assert win.suggested_mood == "celebrate"

    crisis = detect_empathy_intent("Mình mệt quá, không muốn sống nữa.")
    assert crisis.is_empathy_chat is True
    assert crisis.needs_crisis_guardrail is True
    assert crisis.category == "crisis_support"

    # CEO stress mentioning "áp lực doanh số" is STILL empathy_chat (not a DB report!)
    ceo_stress = detect_empathy_intent(
        "Cuối năm áp lực doanh số quá, hôm nay Sếp hơi căng đầu chút."
    )
    assert ceo_stress.is_empathy_chat is True
    assert ceo_stress.category == "vent_work_stress"

    # Real work / DB / SKU / policy queries MUST NOT be hijacked into empathy mode
    assert detect_empathy_intent("Kiểm tra tồn kho SKU PAM012 giúp mình").is_empathy_chat is False
    assert (
        detect_empathy_intent("Phân tích doanh thu SFA tháng 11 và lập báo cáo").is_empathy_chat
        is False
    )
    assert detect_empathy_intent("Quy trình xin nghỉ phép và nội quy công ty").is_empathy_chat is False


def test_empathy_mode_suppresses_db_tools_charts_and_auto_handoff():
    msg = "Hôm nay bị khách mắng oan, tụt mood quá bạn ơi."
    assert classify_response_mode(msg) == "empathy_chat"
    assert select_enterprise_tools(msg) == []

    target, reason = pick_auto_route_bot_id(
        current_bot_id="prototype-1",
        effective_role="sales",
        message=msg,
        response_mode="empathy_chat",
    )
    assert target is None and reason is None

    bundle = build_enterprise_visual_bundle(
        message=msg,
        tool_results=[
            EnterpriseToolExecution(
                tool_name="sfa_b2b_sales",
                source_db="sfa",
                label="SFA",
                status="success",
                latency_ms=10,
                data={"monthly_kpis": [{"month": "2026-11"}]},
            )
        ],
        response_mode="empathy_chat",
        has_entity_cards=False,
    )
    assert bundle.kpi_grid is None
    assert bundle.charts == []


def test_compute_member_milestones_handles_birthday_leap_year_and_work_anniversary():
    # Exact birthday only
    bday = compute_member_milestones(
        birthdate="1995-12-10",
        start_date="2024-05-01",
        today_vn=date(2026, 12, 10),
        full_name="Nguyễn Ngọc Linh",
        gender="FEMALE",
    )
    assert bday.is_birthday is True
    assert bday.is_work_anniversary is False
    assert bday.dedupe_kind == "birthday"

    # Leap-year birthday (Feb 29) celebrated on Feb 28 in non-leap year 2026
    leap = compute_member_milestones(
        birthdate="1996-02-29",
        start_date=None,
        today_vn=date(2026, 2, 28),
    )
    assert leap.is_birthday is True

    # Work anniversary requires >= 1 full year (same day year 0 is NOT an anniversary!)
    day_zero = compute_member_milestones(
        birthdate="1998-01-01",
        start_date="2026-12-10",
        today_vn=date(2026, 12, 10),
    )
    assert day_zero.is_work_anniversary is False

    anniv_3y = compute_member_milestones(
        birthdate="1998-01-01",
        start_date="2023-12-10",
        today_vn=date(2026, 12, 10),
    )
    assert anniv_3y.is_work_anniversary is True
    assert anniv_3y.anniversary_years == 3
    assert anniv_3y.dedupe_kind == "work_anniversary"

    # Both birthday and work anniversary on same day
    both = compute_member_milestones(
        birthdate="1994-12-10",
        start_date="2022-12-10",
        today_vn=date(2026, 12, 10),
    )
    assert both.is_birthday is True and both.is_work_anniversary is True
    assert both.anniversary_years == 4
    assert both.dedupe_kind == "birthday_and_anniversary"


@pytest.mark.asyncio
async def test_claim_daily_milestone_greeting_dedupes_strictly_once_per_day():
    redis = _FakeRedis()
    ms_today = compute_member_milestones(
        birthdate="1995-12-10",
        today_vn=date(2026, 12, 10),
        source="office_db",
    )
    # 1st message of the day -> True
    assert await claim_daily_milestone_greeting(redis, user_id="u-101", milestone=ms_today) is True  # type: ignore[arg-type]
    # 2nd message same day -> False (no spam!)
    assert await claim_daily_milestone_greeting(redis, user_id="u-101", milestone=ms_today) is False  # type: ignore[arg-type]
    # Different user same day -> True
    assert await claim_daily_milestone_greeting(redis, user_id="u-202", milestone=ms_today) is True  # type: ignore[arg-type]
    # Simulated milestone always repeatable for Playground/Eval
    sim = build_simulated_milestone("birthday", full_name="Test")
    assert await claim_daily_milestone_greeting(redis, user_id="u-101", milestone=sim) is True  # type: ignore[arg-type]
    assert await claim_daily_milestone_greeting(redis, user_id="u-101", milestone=sim) is True  # type: ignore[arg-type]


def test_directives_enforce_workplace_neutrality_age_tact_and_ceo_gravitas():
    eq_neutral = build_eq_directive(
        detect_empathy_intent("Đồng nghiệp khó chịu quá, muốn nghỉ việc cho rồi"),
        bot_id="prototype-3",
        effective_role="operations",
    )
    assert "RANH GIỚI TRUNG LẬP CÔNG SỞ" in eq_neutral
    assert "KHÔNG hùa theo nói xấu" in eq_neutral

    eq_crisis = build_eq_directive(
        detect_empathy_intent("Mình không muốn sống nữa"),
        bot_id="prototype-1",
        effective_role="sales",
    )
    assert "CRISIS GUARDRAIL" in eq_crisis

    ms_female = build_simulated_milestone("birthday", full_name="Nguyễn Ngọc Linh", gender="FEMALE")
    dir_female = build_milestone_directive(
        ms_female,
        bot_id="prototype-3",
        effective_role="marketing_ecom",
        response_mode="greeting",
        has_work_tools=False,
    )
    assert "KHÔNG nhắc thẳng con số tuổi" in dir_female
    assert "[MOOD:celebrate]" in dir_female

    dir_urgent = build_milestone_directive(
        build_simulated_milestone("birthday", full_name="Đào Văn Nam", gender="MALE"),
        bot_id="prototype-1",
        effective_role="sales",
        response_mode="quick_answer",
        has_work_tools=True,
    )
    assert "1 câu chúc ngắn gọn" in dir_urgent
