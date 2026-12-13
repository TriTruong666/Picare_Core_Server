from __future__ import annotations

import pytest

from app.services.tools.analytics_cards import (
    build_enterprise_visual_bundle,
    should_emit_visual_charts,
)
from app.services.tools.enterprise_tools import EnterpriseToolExecution


def _sample_all_tools() -> list[EnterpriseToolExecution]:
    return [
        EnterpriseToolExecution(
            tool_name="sfa_b2b_sales",
            source_db="sfa",
            label="SFA",
            status="success",
            latency_ms=15,
            data={
                "monthly_kpis": [
                    {
                        "month": "2026-11",
                        "net_recognized_revenue_vnd": 32_000_000_000,
                        "gross_order_value_vnd": 35_000_000_000,
                        "collected_cash_vnd": 28_000_000_000,
                        "recognized_orders": 320,
                        "active_created_orders": 340,
                        "returned_amount_vnd": 200_000_000,
                    },
                    {
                        "month": "2026-10",
                        "net_recognized_revenue_vnd": 25_000_000_000,
                        "gross_order_value_vnd": 27_000_000_000,
                        "collected_cash_vnd": 24_000_000_000,
                        "recognized_orders": 280,
                        "active_created_orders": 290,
                        "returned_amount_vnd": 150_000_000,
                    },
                ],
                "top_b2b_products": [
                    {
                        "sku_code": "SEB001",
                        "product_name": "Sebamed pH 5.5",
                        "total_qty": 400,
                        "order_net_value_vnd": 180_000_000,
                    }
                ],
            },
        ),
        EnterpriseToolExecution(
            tool_name="oms_orders_and_finance",
            source_db="oms",
            label="OMS",
            status="success",
            latency_ms=18,
            data={
                "company_overview": [
                    {
                        "company_code": "PIC",
                        "total_orders": 1200,
                        "total_return_orders": 36,
                        "total_revenue": 2_400_000_000,
                        "total_seller_receive_amount": 2_120_000_000,
                        "total_platform_fee": 180_000_000,
                    }
                ],
                "shops_finance": [
                    {
                        "shop_name": "Picare Shopee Mall",
                        "platform": "SHOPEE",
                        "total_orders": 800,
                        "total_revenue": 1_600_000_000,
                    },
                    {
                        "shop_name": "Picare TikTok Official",
                        "platform": "TIKTOK",
                        "total_orders": 400,
                        "total_revenue": 800_000_000,
                    },
                ],
                "recent_monthly_by_platform": [
                    {
                        "month": "2026-11",
                        "platform": "SHOPEE",
                        "total_revenue": 1_600_000_000,
                    },
                    {
                        "month": "2026-11",
                        "platform": "TIKTOK",
                        "total_revenue": 800_000_000,
                    },
                ],
            },
        ),
        EnterpriseToolExecution(
            tool_name="wms_warehouse_stock",
            source_db="wms",
            label="WMS",
            status="success",
            latency_ms=14,
            data={
                "company_inventory_summary": [
                    {
                        "company_id": "PIC",
                        "sellable_available_qty": 1_000_000,
                        "kho_online_available_qty": 25_000,
                        "non_sellable_qty": 15_000,
                    }
                ],
                "sellable_warehouses": [
                    {
                        "company_id": "PIC",
                        "warehouse_code": "KHO TONG",
                        "warehouse_role": "MAIN_STORAGE",
                        "is_sellable": True,
                        "sku_count": 350,
                        "on_hand_qty": 975_000,
                        "reserved_qty": 100,
                        "available_qty": 974_900,
                    },
                    {
                        "company_id": "PIC",
                        "warehouse_code": "KHO ONLINE",
                        "warehouse_role": "ONLINE",
                        "is_sellable": True,
                        "sku_count": 180,
                        "on_hand_qty": 25_100,
                        "reserved_qty": 100,
                        "available_qty": 25_000,
                    },
                ],
                "fefo_4_tier_summary": [
                    {"tier": "URGENT_90D", "lot_count": 8, "total_qty": 450},
                    {"tier": "WARNING_180D", "lot_count": 15, "total_qty": 1900},
                ],
            },
        ),
        EnterpriseToolExecution(
            tool_name="office_revenue_and_budgets",
            source_db="office",
            label="Office Finance",
            status="success",
            latency_ms=12,
            data={
                "budget_plans": [
                    {
                        "title": "Ngân sách Marketing Q4",
                        "status": "APPROVED",
                        "approved_cap_vnd": 500_000_000,
                        "actual_vnd": 310_000_000,
                        "committed_vnd": 40_000_000,
                    },
                    {
                        "title": "Ngân sách Kinh doanh Q4",
                        "status": "APPROVED",
                        "approved_cap_vnd": 400_000_000,
                        "actual_vnd": 260_000_000,
                        "committed_vnd": 30_000_000,
                    },
                ],
                "expense_requests_by_status": [
                    {"status": "PENDING", "request_count": 4, "total_amount_vnd": 45_000_000},
                    {"status": "PAID", "request_count": 18, "total_amount_vnd": 290_000_000},
                ],
            },
        ),
        EnterpriseToolExecution(
            tool_name="office_org_and_approvals",
            source_db="office",
            label="Office Org",
            status="success",
            latency_ms=10,
            data={
                "total_members": 64,
                "active_members": 60,
                "departments": [
                    {"department_name": "Kinh doanh", "member_count": 24},
                    {"department_name": "Marketing", "member_count": 14},
                    {"department_name": "Kho vận", "member_count": 12},
                ],
            },
        ),
    ]


@pytest.mark.parametrize(
    ("message", "response_mode", "has_entity_cards"),
    [
        # Simple fact / single-number / single-person lookups
        ("Bên mình hiện có bao nhiêu nhân viên?", "conversational", False),
        ("Ai là trưởng phòng Marketing vậy?", "conversational", False),
        ("Anh Trí thuộc phòng ban nào?", "conversational", False),
        ("Cho em hỏi doanh thu tháng 11 bên mình là bao nhiêu?", "conversational", False),
        ("Bên mình có bán kem chống nắng Eucerin không?", "conversational", False),
        ("Kiểm tra SKU SVR001 còn tồn bao nhiêu ở Kho Online?", "conversational", False),
        ("Tình hình đơn hàng SF-PIC-061226-000001 đang tới đâu rồi?", "conversational", True),
        # Policies, definitions, processes & how-to
        ("SFA khác OMS ở điểm nào?", "quick_answer", False),
        ("FEFO là gì vậy?", "quick_answer", False),
        ("Quy trình xin nghỉ phép của công ty như thế nào?", "conversational", False),
        ("Quy trình chuyển kho từ Kho Tổng sang Kho Online ra sao?", "conversational", False),
        # Advice, brainstorming, competitor news & follow-ups
        ("Làm sao để đẩy mạnh doanh thu Shopee tháng tới?", "deep_strategy", False),
        ("Gợi ý cách xả hàng cận date hiệu quả ở kho", "conversational", False),
        ("Đối thủ Hasaki dạo này có chiến dịch gì mới không?", "deep_strategy", False),
        ("Xem coi Watsons có gì mới không", "deep_strategy", False),
        ("Vậy bước tiếp theo mình nên làm gì?", "conversational", False),
        ("Sản phẩm SVR có phù hợp cho da dầu mụn không?", "conversational", False),
        ("So sánh sản phẩm SVR với La Roche-Posay giúp mình", "conversational", False),
        # Drafting emails / documents / creative text
        ("Viết email gửi team sales nhắc chạy KPI cuối tháng", "conversational", False),
        ("Soạn tờ trình đề xuất tăng ngân sách Marketing Q4", "conversational", False),
        # Executive approvals & delegations (have their own action cards)
        ("Có đề xuất chi nào đang chờ Sếp duyệt không?", "conversational", False),
        ("Giao việc cho phòng Kho kiểm tra hàng cận date gấp", "conversational", False),
    ],
)
def test_unsolicited_charts_suppressed_on_normal_questions(
    message: str,
    response_mode: str,
    has_entity_cards: bool,
) -> None:
    bundle = build_enterprise_visual_bundle(
        message=message,
        tool_results=_sample_all_tools(),
        response_mode=response_mode,
        has_entity_cards=has_entity_cards,
        allow_visuals=True,
    )
    assert bundle.charts == [], f"Unexpected chart emitted for: {message!r}"
    assert bundle.kpi_grid is None, f"Unexpected KPI grid emitted for: {message!r}"


@pytest.mark.parametrize(
    ("message", "expected_source"),
    [
        ("Vẽ biểu đồ doanh thu SFA 6 tháng gần nhất", "SFA"),
        ("Đánh giá doanh thu tháng 10 với tháng 11 của SFA", "SFA"),
        ("Tổng quan tình hình kinh doanh đa kênh OMS và SFA", "MULTI"),
        ("Báo cáo tồn kho WMS và cảnh báo bổ sung KHO ONLINE", "WMS"),
        ("Phân tích tồn kho cận date FEFO toàn công ty", "WMS"),
        ("Báo cáo ngân sách và chi phí các phòng ban", "OFFICE"),
        ("Thống kê cơ cấu nhân sự theo từng phòng ban", "OFFICE"),
        ("Phân tích doanh thu và tỷ trọng gian hàng Shopee TikTok trên OMS", "OMS"),
    ],
)
def test_genuine_analytical_and_chart_queries_emit_charts(
    message: str,
    expected_source: str,
) -> None:
    bundle = build_enterprise_visual_bundle(
        message=message,
        tool_results=_sample_all_tools(),
        response_mode="analytical_report",
        has_entity_cards=False,
        allow_visuals=True,
    )
    assert len(bundle.charts) >= 1, f"Expected chart for: {message!r}"
    assert bundle.kpi_grid is not None
    assert bundle.kpi_grid["source_system"] == expected_source


def test_pure_export_without_chart_intent_emits_export_only() -> None:
    bundle = build_enterprise_visual_bundle(
        message="Xuất file Excel danh sách phòng ban giúp mình",
        tool_results=_sample_all_tools(),
        response_mode="conversational",
        has_entity_cards=False,
        allow_visuals=True,
    )
    assert bundle.charts == []
    assert bundle.kpi_grid is None
    assert len(bundle.exports) == 1


def test_explicit_chart_followup_uses_tool_fallback() -> None:
    bundle = build_enterprise_visual_bundle(
        message="Vẽ biểu đồ giúp mình nhé",
        tool_results=[_sample_all_tools()[0]],
        response_mode="conversational",
        has_entity_cards=False,
        allow_visuals=True,
    )
    assert len(bundle.charts) == 1
    assert bundle.kpi_grid is not None


def test_decision_api_low_score_suppresses_borderline_chart() -> None:
    assert (
        should_emit_visual_charts(
            message="Tình hình kinh doanh hôm nay thế nào?",
            response_mode="conversational",
            has_entity_cards=False,
            allow_visuals=True,
            decision_needs_charts=0.25,
        )
        is False
    )
    # Explicit chart request still overrides even if Decision 1 under-scored
    assert (
        should_emit_visual_charts(
            message="Vẽ biểu đồ tình hình kinh doanh giúp mình",
            response_mode="conversational",
            has_entity_cards=False,
            allow_visuals=True,
            decision_needs_charts=0.25,
        )
        is True
    )
