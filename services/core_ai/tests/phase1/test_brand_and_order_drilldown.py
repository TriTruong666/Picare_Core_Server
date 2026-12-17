from __future__ import annotations

from datetime import date

from app.services.eval_suite_e_supply_chain import SUITE_E_CASES, SUITE_E_NAME
from app.services.llm.base import ChatMessageInput
from app.services.llm.decision_router import TurnDecisionResult
from app.services.tools.analytics_cards import (
    build_enterprise_visual_bundle,
    should_emit_visual_charts,
)
from app.services.tools.brand_and_order_drilldown import (
    compute_brand_po_plan,
    detect_brands_in_text,
    extract_brand_order_query,
    has_brand_or_sfa_order_drilldown_intent,
    resolve_brand_drilldown_focus_bucket,
)
from app.services.tools.enterprise_tools import (
    TOOL_SPECS,
    EnterpriseToolExecution,
    format_enterprise_snapshot,
    select_enterprise_tools,
)


def test_detect_brands_in_text_handles_punctuation_aliases_and_vietnamese_accents():
    assert detect_brands_in_text("vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi") == ["AM+PM"]
    assert detect_brands_in_text("Lập kế hoạch nhập hàng ampm 60 ngày") == ["AM+PM"]
    assert detect_brands_in_text("Doanh số am pm tháng 11") == ["AM+PM"]
    assert detect_brands_in_text("Liệt kê đơn hàng la roche-posay và a-derma") == [
        "LA ROCHE POSAY",
        "A-DERMA",
    ]
    assert detect_brands_in_text("Top đơn hàng Tâm Đức trên SFA") == ["TÂM ĐỨC"]
    assert "SVR" in detect_brands_in_text("Doanh số SVR trên SFA")
    assert detect_brands_in_text("Đơn hàng Dr.Ciccarelli tháng 12") == ["DR CICCARELLI"]
    # Ambiguous generic words must NOT match without explicit brand/product prefix
    assert detect_brands_in_text("Trình bày transparent và unique giúp mình") == []
    assert detect_brands_in_text("Thương hiệu Transparent trên SFA bán sao?") == ["TRANSPARENT"]


def test_brand_intent_and_query_extraction():
    assert has_brand_or_sfa_order_drilldown_intent(
        "vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi"
    )
    assert has_brand_or_sfa_order_drilldown_intent("Lập kế hoạch nhập hàng am+pm")
    assert has_brand_or_sfa_order_drilldown_intent("Top nhãn hàng bán chạy nhất trên SFA tháng 11")
    # Pure skincare Q&A without business cue must NOT trigger internal DB drill-down
    assert not has_brand_or_sfa_order_drilldown_intent(
        "So sánh La Roche-Posay và Eucerin cho da nhạy cảm"
    )
    assert not has_brand_or_sfa_order_drilldown_intent(
        "Đơn giản thôi, Sebamed có dùng được cho trẻ sơ sinh không?"
    )

    q1 = extract_brand_order_query(
        "vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi"
    )
    assert q1.brand_codes == ("AM+PM",)
    assert q1.primary_brand_label == "AM+PM"
    assert q1.wants_order_list is True
    assert q1.wants_po_plan is False

    q2 = extract_brand_order_query("Lập kế hoạch nhập hàng am+pm tháng 11 công ty PIC")
    assert q2.brand_codes == ("AM+PM",)
    assert q2.wants_po_plan is True
    assert q2.month_filter == "2026-11"
    assert q2.company_filter == "PIC"

    q3 = extract_brand_order_query("Top nhãn hàng bán chạy nhất trên SFA cho Long Châu")
    assert q3.brand_codes == ()
    assert q3.wants_brand_leaderboard is True
    assert q3.is_long_chau_only is True


def test_select_enterprise_tools_routes_brand_drilldown_and_preserves_guards():
    # Exact user query -> focused single tool for full 22K snapshot budget!
    p1 = select_enterprise_tools("vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi")
    assert [p.spec.name for p in p1] == ["brand_and_sfa_orders"]

    # PO replenishment plan for am+pm -> focused single tool EVEN when Decision 1 also flags WMS + SFA
    po_decision = TurnDecisionResult(
        used_decision_api=True,
        needs_wms_db=0.95,
        needs_sfa_db=0.88,
        needs_oms_db=0.65,
        needs_visual_charts=0.25,
    )
    p2 = select_enterprise_tools(
        "Lập kế hoạch nhập hàng am+pm cho 60 ngày tới giúp Sếp",
        decision=po_decision,
    )
    assert [p.spec.name for p in p2] == ["brand_and_sfa_orders"]

    # Multi-turn follow-up inheriting AM+PM brand from Turn 1
    history = [
        ChatMessageInput(role="user", content="Lập kế hoạch nhập hàng am+pm"),
        ChatMessageInput(role="assistant", content="Kế hoạch nhập hàng AM+PM..."),
    ]
    p3 = select_enterprise_tools("vậy liệt kê các đơn và tính doanh số đi", history)
    assert [p.spec.name for p in p3] == ["brand_and_sfa_orders"]
    assert "AM+PM" in (p3[0].focus_query or "")

    # General SFA brand leaderboard
    p4 = select_enterprise_tools("Top nhãn hàng bán chạy nhất trên SFA hiện tại")
    assert [p.spec.name for p in p4] == ["brand_and_sfa_orders"]

    # Pure skincare Q&A must STILL trigger zero DB tools
    assert select_enterprise_tools("So sánh La Roche-Posay và Eucerin cho da nhạy cảm") == []

    # Backward compat: WMS stock check on SVR keeps wms_warehouse_stock & keyword="svr"
    p_svr = select_enterprise_tools("Kiểm tra tồn kho WMS sản phẩm SVR của Picare")
    assert "wms_warehouse_stock" in [p.spec.name for p in p_svr]
    assert p_svr[0].keyword == "svr"

    # Backward compat: Hasaki competitor pros/cons keeps oms + sfa
    p_hasaki = select_enterprise_tools(
        "Tìm cho t dòng sản phẩm của mình với Hasaki và cho t pros và cons để cạnh tranh"
    )
    hasaki_names = [p.spec.name for p in p_hasaki]
    assert "oms_catalog_and_stock" in hasaki_names
    assert "sfa_b2b_sales" in hasaki_names


def test_rbac_cache_bucket_and_private_export_key_stripping():
    allowed = TOOL_SPECS["brand_and_sfa_orders"].allowed_roles
    assert {"ceo", "admin", "finance", "sales", "marketing_ecom"} == allowed
    assert "intern" not in allowed
    assert "hr" not in allowed

    b_ampm = resolve_brand_drilldown_focus_bucket("liệt kê các đơn có hàng am+pm")
    b_seb = resolve_brand_drilldown_focus_bucket("liệt kê các đơn có hàng Sebamed")
    b_po = resolve_brand_drilldown_focus_bucket("Lập kế hoạch nhập hàng am+pm")
    assert b_ampm != b_seb
    assert b_ampm != b_po

    # Private '_export_all_sfa_orders' must NEVER leak into LLM prompt snapshot!
    snap = format_enterprise_snapshot(
        [
            EnterpriseToolExecution(
                tool_name="brand_and_sfa_orders",
                source_db="sfa",
                label="Nhãn hàng × Đơn hàng SFA",
                status="success",
                latency_ms=35,
                data={
                    "brand": "AM+PM",
                    "sfa_orders_list": [{"id": "SF-PIC-1"}],
                    "_export_all_sfa_orders": [{"id": "SECRET_EXPORT_ROW"}],
                },
                summary="AM+PM",
            )
        ]
    )
    assert "SF-PIC-1" in snap
    assert "SECRET_EXPORT_ROW" not in snap
    assert "_export_all_sfa_orders" not in snap


def test_compute_brand_po_plan_counts_gift_outflow_and_filters_inactive():
    rows = compute_brand_po_plan(
        wms_products=[
            {"company_id": "PIC", "sku": "AMM001", "product_name": "AM+PM Mask 1", "price": 500000, "imported_price": 210000},
            {"company_id": "PIC", "sku": "AMM003", "product_name": "AM+PM Mask 3", "price": 500000, "imported_price": 210000},
            {"company_id": "PIC", "sku": "AMDEAD", "product_name": "Discontinued SKU", "price": 100000, "imported_price": 0},
        ],
        wms_stock_rows=[
            {
                "company_id": "PIC",
                "warehouse_code": "KHO TONG CHAN HUNG",
                "sale_channel": "OFFLINE",
                "sku_code": "AMM001",
                "on_hand": 5,
                "reserved": 0,
                "available": 5,
                "earliest_exp": "2028-07-15",
            },
            {
                "company_id": "PIC",
                "warehouse_code": "KHO TONG CHAN HUNG",
                "sale_channel": "OFFLINE",
                "sku_code": "AMM003",
                "on_hand": 363,
                "reserved": 0,
                "available": 363,
                "earliest_exp": "2029-01-01",
            },
            # Non-sellable scrap warehouse MUST NOT inflate sellable available!
            {
                "company_id": "PIC",
                "warehouse_code": "KHO TONG TIEU HUY",
                "sale_channel": "OFFLINE",
                "sku_code": "AMM001",
                "on_hand": 99,
                "reserved": 0,
                "available": 99,
                "earliest_exp": "2026-01-01",
            },
        ],
        sfa_sku_rows=[
            {
                "sku_code": "AMM001",
                "product_name": "AM+PM Mask 1",
                "paid_qty": 59,
                "gift_qty": 32,
                "total_outflow_qty": 91,
                "recent_outflow_qty": 91,
                "active_net_vnd": 25_000_000,
                "recognized_net_vnd": 18_000_000,
            },
            {
                "sku_code": "AMM003",
                "product_name": "AM+PM Mask 3",
                "paid_qty": 10,
                "gift_qty": 5,
                "total_outflow_qty": 15,
                "recent_outflow_qty": 15,
                "active_net_vnd": 5_000_000,
                "recognized_net_vnd": 5_000_000,
            },
        ],
        oms_sku_rows=[],
        include_valuation=True,
        today=date(2026, 12, 17),
    )

    by_sku = {r["sku_code"]: r for r in rows}
    assert by_sku["AMM001"]["sellable_available_qty"] == 5.0
    assert by_sku["AMM001"]["non_sellable_qty"] == 99.0
    assert by_sku["AMM001"]["sfa_gift_qty"] == 32
    assert by_sku["AMM001"]["po_priority"] == "URGENT_REORDER"
    assert by_sku["AMM001"]["dos_days"] == 1.6
    assert by_sku["AMM001"]["suggested_po_qty_60d"] == 177
    assert by_sku["AMM001"]["imported_price_vnd"] == 210000

    assert by_sku["AMM003"]["po_priority"] == "OVERSTOCK_HOLD"
    assert by_sku["AMM003"]["suggested_po_qty_60d"] == 0

    assert by_sku["AMDEAD"]["po_priority"] == "INACTIVE_NO_STOCK"
    # Priority sorting puts URGENT_REORDER first and INACTIVE_NO_STOCK last
    assert rows[0]["sku_code"] == "AMM001"
    assert rows[-1]["sku_code"] == "AMDEAD"


def test_brand_drilldown_visuals_and_eval_suite_e_coverage():
    q_orders = "vậy liệt kê các đơn có hàng am+pm và tính doanh số của am+pm đi"
    q_po = "Lập kế hoạch nhập hàng am+pm"
    assert should_emit_visual_charts(
        message=q_orders, response_mode="conversational", has_entity_cards=False
    )
    assert should_emit_visual_charts(
        message=q_po, response_mode="conversational", has_entity_cards=False
    )

    tool_exec = EnterpriseToolExecution(
        tool_name="brand_and_sfa_orders",
        source_db="sfa",
        label="Nhãn hàng × Đơn hàng SFA",
        status="success",
        latency_ms=40,
        data={
            "mode": "brand_360_and_orders",
            "brand": "AM+PM",
            "brand_kpi_summary": {
                "sfa_active_orders": 80,
                "sfa_recognized_orders": 56,
                "sfa_cancelled_orders": 6,
                "sfa_recognized_net_revenue_vnd": 147_847_100,
                "sfa_active_brand_line_net_vnd": 224_581_100,
                "sfa_pipeline_unrecognized_vnd": 76_734_000,
                "sfa_brand_returned_vnd": 0,
                "sfa_paid_qty": 627,
                "sfa_gift_qty": 336,
                "sfa_total_outflow_qty": 963,
                "oms_total_qty": 7,
                "oms_gross_revenue_vnd": 3_151_991,
                "wms_sku_count": 10,
                "wms_sellable_available_qty": 2554.0,
                "wms_reserved_qty": 50.0,
                "urgent_po_skus": ["AMM001", "AMM002", "AMK002"],
            },
            "_export_all_skus": [
                {
                    "sku_code": "AMM001",
                    "product_name": "AM+PM Mask 1",
                    "sellable_available_qty": 5.0,
                    "kho_tong_avail": 5.0,
                    "kho_online_avail": 0.0,
                    "kho_b2b_avail": 0.0,
                    "reserved_qty": 0.0,
                    "earliest_expiry": "2028-07-15",
                    "sfa_paid_qty": 59,
                    "sfa_gift_qty": 32,
                    "sfa_recent_30d_outflow_qty": 91,
                    "sfa_active_net_vnd": 25_000_000,
                    "sfa_recognized_net_vnd": 18_000_000,
                    "oms_total_qty": 0,
                    "oms_gross_vnd": 0,
                    "dos_days": 1.6,
                    "po_priority": "URGENT_REORDER",
                    "suggested_po_qty_60d": 177,
                }
            ],
            "_export_all_sfa_orders": [
                {
                    "id": "SF-PIC-041226-000010",
                    "date": "04/12/2026",
                    "st": "Hoàn thành",
                    "recog": True,
                    "cust": "Phòng Khám Da Liễu A",
                    "team": "Team Chị Cúc",
                    "paid_qty": 10,
                    "gift_qty": 5,
                    "brand_vnd": 4_200_000,
                    "order_vnd": 6_000_000,
                    "skus": "AMM001 x10, AMM001 x5(tặng)",
                }
            ],
            "oms_orders_sample": [
                {
                    "order_id": "2612052YTGHHGB",
                    "platform": "SHOPEE",
                    "shop": "Picare Mall",
                    "date": "05/12/2026",
                    "status": "COMPLETED",
                    "sku": "AMK002",
                    "qty": 2,
                    "gross_vnd": 803_000,
                }
            ],
        },
        summary="AM+PM",
    )

    bundle_orders = build_enterprise_visual_bundle(
        message=q_orders,
        tool_results=[tool_exec],
        response_mode="conversational",
        has_entity_cards=False,
    )
    assert bundle_orders.kpi_grid is not None
    assert len(bundle_orders.kpi_grid["metrics"]) == 4
    assert len(bundle_orders.charts) == 1
    assert bundle_orders.charts[0]["chart_id"] == "brand_sfa_revenue_by_sku_am_pm"
    assert len(bundle_orders.exports) == 1
    assert len(bundle_orders.exports[0]["sheets"]) == 3

    bundle_po = build_enterprise_visual_bundle(
        message=q_po,
        tool_results=[tool_exec],
        response_mode="conversational",
        has_entity_cards=True,
        decision_needs_charts=0.2,
    )
    assert bundle_po.kpi_grid is not None
    assert len(bundle_po.charts) == 1
    assert bundle_po.charts[0]["chart_id"] == "brand_po_stock_vs_outflow_am_pm"
    assert len(bundle_po.exports) == 1

    # Eval Suite E now has 17 cases including both AM+PM brand drill-down cases
    assert "(17)" in SUITE_E_NAME
    assert len(SUITE_E_CASES) == 17
    brand_cases = [c for c in SUITE_E_CASES if "brand_drilldown" in c.get("tags", [])]
    assert len(brand_cases) == 2
