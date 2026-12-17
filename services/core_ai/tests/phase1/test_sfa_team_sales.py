"""Unit tests for SFA Sale Team & Member-by-Member Sales Analytics."""

from __future__ import annotations

from app.services.llm.base import ChatMessageInput
from app.services.tools.analytics_cards import build_enterprise_visual_bundle
from app.services.tools.enterprise_tools import (
    EnterpriseToolExecution,
    select_enterprise_tools,
)
from app.services.tools.sfa_team_sales import (
    match_focused_teams_and_members,
    resolve_sfa_focus_bucket,
)


def test_select_sfa_tool_for_team_and_member_queries_with_or_without_sfa_keyword():
    queries = [
        "số bán team chị cúc SFA",
        "số bán team chị cúc",
        "chi tiết doanh số từng thành viên team chị Diễm tháng 11",
        "so sánh số bán team chị Cúc và team chị Thúy",
        "doanh số Trường An và Lê Thị Thu tháng 11 bao nhiêu?",
        "bảng xếp hạng các team SFA hiện tại",
    ]
    for q in queries:
        plans = select_enterprise_tools(q)
        names = [p.spec.name for p in plans]
        assert "sfa_b2b_sales" in names, f"Expected sfa_b2b_sales for {q!r}, got {names}"
        # Pure SFA team question should NOT drag in unrelated OMS Ecom data
        assert "oms_orders_and_finance" not in names, f"Unexpected OMS for pure SFA team query {q!r}"


def test_select_sfa_preserves_team_focus_on_short_followup():
    history = [
        ChatMessageInput(role="user", content="Số bán team chị Cúc SFA thế nào?"),
        ChatMessageInput(role="assistant", content="Team Chị Cúc gồm Thu Cúc, Trường An, Lê Thị Thu..."),
    ]
    plans = select_enterprise_tools("Tháng 11 thì từng người bán bao nhiêu?", prior_history=history)
    sfa_plan = next((p for p in plans if p.spec.name == "sfa_b2b_sales"), None)
    assert sfa_plan is not None
    assert "cúc" in (sfa_plan.focus_query or "").lower()
    assert "tháng 11" in (sfa_plan.focus_query or "").lower()


def test_match_focused_teams_and_members_handles_vietnamese_accents_and_avoids_thu_false_match():
    teams = [
        {"sale_team_id": "t-cuc", "sale_team_name": "Team Chị Cúc", "leader_name": "Thu Cúc"},
        {"sale_team_id": "t-diem", "sale_team_name": "Team Chị Diễm", "leader_name": "Lê Diễm"},
    ]
    members_by_team = {
        "t-cuc": [
            {"user_id": "u-cuc", "member_name": "Thu Cúc"},
            {"user_id": "u-an", "member_name": "Trường An"},
            {"user_id": "u-thu", "member_name": "Lê Thị Thu"},
        ],
        "t-diem": [
            {"user_id": "u-diem", "member_name": "Lê Diễm"},
            {"user_id": "u-tam", "member_name": "Võ Văn Tâm"},
        ],
    }

    # Team match (no accents)
    tids, mids, wants_all = match_focused_teams_and_members(
        "so ban team chi cuc sfa", teams=teams, members_by_team=members_by_team
    )
    assert tids == ["t-cuc"]
    assert not wants_all

    # Member match resolves parent team
    tids2, mids2, _ = match_focused_teams_and_members(
        "doanh so Truong An thang 11", teams=teams, members_by_team=members_by_team
    )
    assert tids2 == ["t-cuc"]
    assert mids2 == ["u-an"]

    # Word "doanh thu" / "thuc thu" / "khách hàng" MUST NOT falsely match "Lê Thị Thu" or "Team Chị Hằng"!
    teams_with_hang = [
        *teams,
        {"sale_team_id": "t-hang", "sale_team_name": "Team Chị Hằng", "leader_name": "Trịnh Hằng"},
    ]
    tids3, mids3, _ = match_focused_teams_and_members(
        "doanh thu va thuc thu khach hang don hang SFA thang 11",
        teams=teams_with_hang,
        members_by_team={**members_by_team, "t-hang": []},
    )
    assert tids3 == []
    assert mids3 == []

    # Explicit "team hằng" DOES match Team Chị Hằng!
    tids_hang, _, _ = match_focused_teams_and_members(
        "số bán team hằng tháng 11",
        teams=teams_with_hang,
        members_by_team={**members_by_team, "t-hang": []},
    )
    assert tids_hang == ["t-hang"]

    # Full name "Lê Thị Thu" DOES match!
    tids4, mids4, _ = match_focused_teams_and_members(
        "so ban Le Thi Thu thang 11", teams=teams, members_by_team=members_by_team
    )
    assert tids4 == ["t-cuc"]
    assert mids4 == ["u-thu"]


def test_resolve_sfa_focus_bucket_isolates_different_teams():
    b_cuc = resolve_sfa_focus_bucket("số bán team chị Cúc SFA")
    b_diem = resolve_sfa_focus_bucket("số bán team chị Diễm SFA")
    b_gen = resolve_sfa_focus_bucket("tình hình kinh doanh SFA")
    assert b_cuc != b_diem
    assert b_cuc != b_gen


def test_analytics_cards_builds_focused_team_member_chart_and_kpi():
    fake_sfa_exec = EnterpriseToolExecution(
        tool_name="sfa_b2b_sales",
        source_db="sfa",
        label="SFA · Kinh doanh B2B & Đội Sales",
        status="success",
        latency_ms=42,
        data={
            "focused_teams_detail": [
                {
                    "sale_team_name": "Team Chị Cúc",
                    "leader_name": "Thu Cúc",
                    "requested_month": None,
                    "all_time_totals": {
                        "recognized_orders": 211,
                        "recognized_revenue_vnd": 1_412_670_696,
                        "returned_amount_vnd": 21_870_000,
                        "net_recognized_revenue_vnd": 1_390_800_696,
                        "active_created_orders": 273,
                        "gross_order_value_vnd": 1_748_485_827,
                        "collected_cash_vnd": 705_238_400,
                        "collection_rate_pct": 49.9,
                        "commission_vnd": 43_000_000,
                        "units_sold": 3500,
                    },
                    "monthly_totals": [],
                    "members_detail": [
                        {
                            "member_name": "Trường An",
                            "role_in_team": "Thành viên",
                            "share_of_team_net_rev_pct": 33.8,
                            "all_time": {
                                "recognized_orders": 82,
                                "net_recognized_revenue_vnd": 470_763_000,
                                "gross_order_value_vnd": 546_907_423,
                                "collected_cash_vnd": 223_678_200,
                                "commission_vnd": 16_599_938,
                            },
                            "monthly_breakdown": [],
                        },
                        {
                            "member_name": "Lê Thị Thu",
                            "role_in_team": "Thành viên",
                            "share_of_team_net_rev_pct": 33.3,
                            "all_time": {
                                "recognized_orders": 98,
                                "net_recognized_revenue_vnd": 463_216_200,
                                "gross_order_value_vnd": 702_854_912,
                                "collected_cash_vnd": 416_259_700,
                                "commission_vnd": 15_412_932,
                            },
                            "monthly_breakdown": [],
                        },
                        {
                            "member_name": "Thu Cúc",
                            "role_in_team": "Leader",
                            "share_of_team_net_rev_pct": 32.9,
                            "all_time": {
                                "recognized_orders": 31,
                                "net_recognized_revenue_vnd": 456_821_496,
                                "gross_order_value_vnd": 498_723_492,
                                "collected_cash_vnd": 99_623_500,
                                "commission_vnd": 13_342_990,
                            },
                            "monthly_breakdown": [],
                        },
                    ],
                    "top_customers": [],
                }
            ],
            "monthly_kpis": [],
        },
    )

    bundle = build_enterprise_visual_bundle(
        message="So sánh số bán team chị Cúc SFA chi tiết từng thành viên",
        tool_results=[fake_sfa_exec],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert bundle.kpi_grid is not None
    assert "Team Chị Cúc" in bundle.kpi_grid["title"]
    assert len(bundle.charts) == 1
    assert bundle.charts[0]["labels"] == ["Trường An", "Lê Thị Thu", "Thu Cúc"]


def test_multi_team_discount_promo_query_prunes_oms_matches_all_three_and_builds_chart():
    q = "so sánh tỷ lệ sử dụng chiết khấu sản phẩm hoặc chương trình khuyến mãi của 3 team cúc; diễm; thúy"
    # Even without the word "chị" or "SFA", must route ONLY to sfa_b2b_sales (no OMS truncation!)
    plans = select_enterprise_tools(q)
    assert [p.spec.name for p in plans] == ["sfa_b2b_sales"]

    teams = [
        {"sale_team_id": "t-cuc", "sale_team_name": "Team Chị Cúc", "leader_name": "Thu Cúc"},
        {"sale_team_id": "t-diem", "sale_team_name": "Team Chị Diễm", "leader_name": "Lê Diễm"},
        {"sale_team_id": "t-thuy", "sale_team_name": "Team Chị Thúy", "leader_name": "Thanh Thuý"},
    ]
    tids, _, _ = match_focused_teams_and_members(
        q,
        teams=teams,
        members_by_team={"t-cuc": [], "t-diem": [], "t-thuy": []},
    )
    assert tids == ["t-cuc", "t-diem", "t-thuy"]

    fake_multi = EnterpriseToolExecution(
        tool_name="sfa_b2b_sales",
        source_db="sfa",
        label="SFA · Kinh doanh B2B & Đội Sales",
        status="success",
        latency_ms=48,
        data={
            "focused_teams_detail": [
                {
                    "sale_team_name": "Team Chị Cúc",
                    "leader_name": "Thu Cúc",
                    "discount_and_promo_summary": {
                        "active_orders": 315,
                        "orders_with_product_discount": 211,
                        "product_discount_order_rate_pct": 67.0,
                        "orders_with_gift_promo": 98,
                        "gift_promo_order_rate_pct": 31.1,
                        "any_promo_order_rate_pct": 84.8,
                        "product_discount_vnd": 910_503_000,
                        "product_discount_value_rate_pct": 28.2,
                        "gift_list_value_vnd": 507_126_000,
                        "total_promo_benefit_vnd": 1_417_629_000,
                        "effective_total_promo_rate_pct": 38.0,
                    },
                },
                {
                    "sale_team_name": "Team Chị Diễm",
                    "leader_name": "Lê Diễm",
                    "discount_and_promo_summary": {
                        "active_orders": 411,
                        "orders_with_product_discount": 208,
                        "product_discount_order_rate_pct": 50.6,
                        "orders_with_gift_promo": 195,
                        "gift_promo_order_rate_pct": 47.4,
                        "any_promo_order_rate_pct": 73.0,
                        "product_discount_vnd": 475_261_115,
                        "product_discount_value_rate_pct": 23.4,
                        "gift_list_value_vnd": 436_868_000,
                        "total_promo_benefit_vnd": 912_129_115,
                        "effective_total_promo_rate_pct": 37.0,
                    },
                },
                {
                    "sale_team_name": "Team Chị Thúy",
                    "leader_name": "Thanh Thuý",
                    "discount_and_promo_summary": {
                        "active_orders": 266,
                        "orders_with_product_discount": 142,
                        "product_discount_order_rate_pct": 53.4,
                        "orders_with_gift_promo": 194,
                        "gift_promo_order_rate_pct": 72.9,
                        "any_promo_order_rate_pct": 97.7,
                        "product_discount_vnd": 175_432_600,
                        "product_discount_value_rate_pct": 25.5,
                        "gift_list_value_vnd": 231_444_600,
                        "total_promo_benefit_vnd": 406_877_200,
                        "effective_total_promo_rate_pct": 44.2,
                    },
                },
            ],
            "monthly_kpis": [],
        },
    )
    bundle = build_enterprise_visual_bundle(
        message=q,
        tool_results=[fake_multi],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert len(bundle.charts) == 1
    assert bundle.charts[0]["chart_id"] == "sfa_focused_teams_discount_promo"
    assert bundle.charts[0]["labels"] == ["Team Chị Cúc", "Team Chị Diễm", "Team Chị Thúy"]
    assert len(bundle.exports) == 1
    assert bundle.exports[0]["sheets"][0]["name"] == "So_Sanh_CK_KM_Team"
    leader_col = [row[1] for row in bundle.exports[0]["sheets"][0]["rows"]]
    assert leader_col == ["Thu Cúc", "Lê Diễm", "Thanh Thuý"]
