from __future__ import annotations

from app.services.eval_suite_e_supply_chain import SUITE_E_CASES, SUITE_E_NAME
from app.services.tools.analytics_cards import build_enterprise_visual_bundle
from app.services.tools.enterprise_tools import (
    TOOL_SPECS,
    EnterpriseToolExecution,
    select_enterprise_tools,
)
from app.services.tools.entity_cards import detect_entity_lookup_intent
from app.services.tools.sfa_wms_shipping import (
    build_stuck_shipping_audit,
    extract_sfa_shipping_query,
    format_carrier_label,
    format_shipping_status,
    merge_order_and_wms_shipments,
    resolve_sfa_shipping_focus_bucket,
)


def test_extract_sfa_shipping_query_parses_codes_tracking_carriers_and_customers():
    q1 = extract_sfa_shipping_query(
        "Kiểm tra đơn SF-PIC-091226-000006 và đơn LC-PIC-011026-000003 đi đơn vị vận chuyển nào?"
    )
    assert q1.order_codes == ("SF-PIC-091226-000006", "LC-PIC-011026-000003")
    assert q1.is_targeted_lookup is True
    assert q1.carrier_filter is None

    q2 = extract_sfa_shipping_query("Mã vận đơn 159465804198 của Viettel Post đang tới đâu?")
    assert q2.tracking_codes == ("159465804198",)
    assert q2.carrier_filter == "VIETTEL_POST"
    assert q2.is_targeted_lookup is True

    q3 = extract_sfa_shipping_query("Kiểm tra cụm đơn SF-PIC-CL0051 và đơn DELI-PIC-051126-001")
    assert q3.cluster_codes == ("SF-PIC-CL0051",)
    assert q3.deli_codes == ("DELI-PIC-051126-001",)
    assert q3.is_targeted_lookup is True

    q4 = extract_sfa_shipping_query(
        "Đơn SFA của Nhà Thuốc Nhân Tâm gần đây giao qua đơn vị nào?"
    )
    assert q4.customer_search is not None
    assert "Nhân Tâm" in q4.customer_search
    assert q4.is_targeted_lookup is True

    q5 = extract_sfa_shipping_query(
        "Thống kê các đơn SFA tháng 12 giao thất bại qua 247 Express của công ty TH"
    )
    assert q5.carrier_filter == "247_EXPRESS"
    assert q5.status_filter == "PROBLEM"
    assert q5.month_filter == "2026-12"
    assert q5.company_filter == "TH"
    assert q5.is_targeted_lookup is False

    # Comparing 2 carriers must NOT narrow to a single carrier filter
    q6 = extract_sfa_shipping_query("So sánh Viettel Post và 247 Express cho đơn SFA")
    assert q6.carrier_filter is None

    q7 = extract_sfa_shipping_query("Các đơn tài xế Đào Văn Nam giao gần đây")
    assert q7.driver_filter == "Đào Văn Nam"


def test_select_enterprise_tools_routes_sfa_shipping_queries_cleanly():
    # Single SFA order carrier query -> focused sfa_wms_shipping only (full snapshot budget)
    p1 = select_enterprise_tools("Đơn SFA SF-PIC-091226-000006 đi đơn vị vận chuyển nào?")
    assert [p.spec.name for p in p1] == ["sfa_wms_shipping"]

    # Long Châu SFA order carrier query -> sfa_wms_shipping
    p2 = select_enterprise_tools("Đơn LC-PIC-011026-000003 giao bằng hãng vận chuyển nào?")
    assert [p.spec.name for p in p2] == ["sfa_wms_shipping"]

    # Aggregate SFA carrier query -> sfa_wms_shipping
    p3 = select_enterprise_tools(
        "Thống kê tỷ trọng các đơn vị vận chuyển của đơn SFA trên WMS tháng 12"
    )
    assert [p.spec.name for p in p3] == ["sfa_wms_shipping"]

    # Combined WMS transfer + B2B shipping ops (Suite E Case 3) -> keeps BOTH tools!
    p4 = select_enterprise_tools(
        "Kiểm tra nhanh tình hình phiếu chuyển kho nội bộ (warehouse transfer) "
        "và hiệu suất các đơn vị giao vận B2B trên WMS gần đây."
    )
    names4 = [p.spec.name for p in p4]
    assert "wms_warehouse_stock" in names4
    assert "sfa_wms_shipping" in names4

    # Creative apology letter mentioning "đơn vị vận chuyển" MUST NOT trigger internal DB!
    p5 = select_enterprise_tools(
        "Viết giúp mình mẫu thư xin lỗi khách hàng lịch sự khi đơn hàng giao trễ 2 ngày "
        "do quá tải đơn vị vận chuyển mùa lễ."
    )
    assert p5 == []

    # Pure OMS Shopee query without SFA/WMS cues must NOT force sfa_wms_shipping
    p6 = select_enterprise_tools("Đơn hàng Shopee trên OMS tháng này giao thế nào?")
    assert "sfa_wms_shipping" not in [p.spec.name for p in p6]


def test_sfa_wms_shipping_rbac_and_cache_buckets():
    allowed = TOOL_SPECS["sfa_wms_shipping"].allowed_roles
    assert {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"} == allowed
    assert "intern" not in allowed
    assert "hr" not in allowed

    b1 = resolve_sfa_shipping_focus_bucket("Đơn SF-PIC-091226-000006 đi vận chuyển nào?")
    b2 = resolve_sfa_shipping_focus_bucket("Đơn SF-PIC-021226-000003 đi vận chuyển nào?")
    b3 = resolve_sfa_shipping_focus_bucket("Mã vận đơn 159465804198")
    b4 = resolve_sfa_shipping_focus_bucket("Thống kê đơn vị vận chuyển SFA")
    assert b1 != b2
    assert b1 != b3
    assert b4 == "ship:overview"


def test_merge_order_and_wms_shipments_handles_cluster_multi_shipment_and_unshipped():
    sfa_orders = [
        # Member #2 of cluster SF-PIC-CL0051 (WMS shipment source_order_id is member #1!)
        {
            "order_id": "SF-PIC-021226-000003",
            "cluster_id": "SF-PIC-CL0051",
            "company_id": "PIC",
            "status": "COMPLETED",
            "is_long_chau": False,
            "total_amount": 0,
            "shipping_amount": 0,
            "warehouse_code": "KHO TONG CHAN HUNG",
            "created_by": "u-sale-1",
            "sale_team_name": "Team Chị Cúc",
            "customer_snapshot": {"customerName": "BS Nguyễn Thị Trầm"},
            "shipping_snapshot": {
                "carrierCode": "SELF_DELIVERY",
                "paymentCollectionMode": "DO_NOT_COLLECT",
                "wmsShipments": [
                    {
                        "shippingOrderId": "ship-cluster-1",
                        "carrierCode": "SELF_DELIVERY",
                        "trackingCode": "SF-PIC-021226-000002",
                        "status": "DELIVERED",
                    }
                ],
            },
        },
        # Multi-shipment order (1 cancelled + 1 active Viettel Post)
        {
            "order_id": "SF-TH-200826-000003",
            "cluster_id": None,
            "company_id": "TH",
            "status": "SHIPPING",
            "is_long_chau": False,
            "total_amount": 2_500_000,
            "shipping_amount": 35_000,
            "warehouse_code": "KHO TONG CHAN HUNG",
            "created_by": "u-sale-1",
            "customer_snapshot": {"customerName": "Nhà Thuốc An Bình"},
            "shipping_snapshot": {"carrierCode": "VIETTEL_POST"},
        },
        # Unshipped WAITING_FINANCE order
        {
            "order_id": "SF-PIC-061226-000099",
            "cluster_id": None,
            "company_id": "PIC",
            "status": "WAITING_FINANCE",
            "is_long_chau": False,
            "total_amount": 1_200_000,
            "shipping_amount": 0,
            "warehouse_code": "KHO TONG CHAN HUNG",
            "created_by": "u-sale-1",
            "customer_snapshot": {"customerName": "Phòng Khám Da Liễu X"},
            "shipping_snapshot": {
                "carrierCode": "247_EXPRESS",
                "recipientName": "Chị Lan",
                "fullAddress": "123 Lê Lợi",
                "provinceName": "TP.HCM",
            },
        },
    ]

    wms_shipments = [
        {
            "id": 10,
            "shipping_order_id": "ship-cluster-1",
            "company_id": "PIC",
            "source_order_id": "SF-PIC-021226-000002",
            "shipment_no": 1,
            "delivery_method": "SELF_DELIVERY",
            "carrier_code": "SELF_DELIVERY",
            "tracking_code": "SF-PIC-021226-000002",
            "status": "DELIVERED",
            "total_fee": 0,
            "cod_amount": 0,
            "recipient_name": "BS Nguyễn Thị Trầm",
            "created_at": "2026-12-02T03:00:00+00:00",
        },
        {
            "id": 11,
            "shipping_order_id": "ship-vtp-cancelled",
            "company_id": "TH",
            "source_order_id": "SF-TH-200826-000003",
            "shipment_no": 1,
            "delivery_method": "THIRD_PARTY",
            "carrier_code": "247_EXPRESS",
            "tracking_code": "OLD-247",
            "status": "CANCELLED",
            "cancel_reason": "Đổi sang Viettel Post",
            "total_fee": 40_000,
            "created_at": "2026-08-20T03:00:00+00:00",
        },
        {
            "id": 12,
            "shipping_order_id": "ship-vtp-active",
            "company_id": "TH",
            "source_order_id": "SF-TH-200826-000003",
            "shipment_no": 2,
            "delivery_method": "THIRD_PARTY",
            "carrier_code": "VIETTEL_POST",
            "carrier_service_name": "TMĐT Tiết Kiệm thỏa thuận",
            "tracking_code": "159471947824",
            "status": "IN_TRANSIT",
            "shipping_fee": 30_000,
            "total_fee": 35_000,
            "cod_amount": 2_500_000,
            "recipient_name": "Nhà Thuốc An Bình",
            "created_at": "2026-08-21T03:00:00+00:00",
        },
    ]

    fused = merge_order_and_wms_shipments(
        sfa_orders=sfa_orders,
        wms_shipments=wms_shipments,
        sessions_by_ship_id={
            "ship-cluster-1": {
                "driver_id": "u-drv-1",
                "driver_name": "Đào Văn Nam",
                "status": "COMPLETED",
                "received_by": "BS Nguyễn Thị Trầm",
            }
        },
        events_by_ship_id={
            "ship-vtp-active": [
                {
                    "status": "IN_TRANSIT",
                    "provider_status": "500",
                    "event_at": "2026-08-22T02:00:00+00:00",
                    "location": "Bưu cục Quận 8",
                    "description": "Giao bưu tá đi phát",
                }
            ]
        },
        packages_by_ship_id={"ship-vtp-active": {"package_count": 2, "total_weight": 1500}},
        users_by_id={"u-sale-1": "Trường An", "u-drv-1": "Đào Văn Nam"},
        cluster_members_by_cluster={
            "SF-PIC-CL0051": ["SF-PIC-021226-000002", "SF-PIC-021226-000003"]
        },
    )

    by_oid = {r["order_id"]: r for r in fused}

    # 1. Cluster member #2 correctly fused with leader's SELF_DELIVERY shipment & driver
    c_rec = by_oid["SF-PIC-021226-000003"]
    assert c_rec["has_wms_shipment"] is True
    assert c_rec["cluster_id"] == "SF-PIC-CL0051"
    assert c_rec["wms_shipment"]["carrier_code"] == "SELF_DELIVERY"
    assert c_rec["wms_shipment"]["self_delivery_session"]["driver_name"] == "Đào Văn Nam"
    assert c_rec["sales_rep_name"] == "Trường An"

    # 2. Multi-shipment prefers active VIETTEL_POST over cancelled 247_EXPRESS & keeps history
    m_rec = by_oid["SF-TH-200826-000003"]
    assert m_rec["wms_shipment"]["carrier_code"] == "VIETTEL_POST"
    assert m_rec["wms_shipment"]["tracking_code"] == "159471947824"
    assert m_rec["wms_shipment"]["total_weight_grams"] == 1500.0
    assert m_rec["wms_shipment"]["recent_tracking_events"][0]["location"] == "Bưu cục Quận 8"
    assert len(m_rec["previous_shipments"]) == 1
    assert m_rec["previous_shipments"][0]["carrier_name"] == "247 Express"

    # 3. Unshipped order clearly explains why no WMS shipment exists yet
    u_rec = by_oid["SF-PIC-061226-000099"]
    assert u_rec["has_wms_shipment"] is False
    assert u_rec["planned_carrier_name"] == "247 Express"
    assert "chưa duyệt xuất kho" in u_rec["shipping_note"]


def test_entity_cards_detects_all_sfa_cluster_deli_and_tracking_codes():
    i1 = detect_entity_lookup_intent(
        "Kiểm tra đơn LC-PIC-011026-000003, LCO-PIC-280926-000010 và cụm SF-PIC-CL0051"
    )
    assert i1.sfa_codes == ("LC-PIC-011026-000003", "LCO-PIC-280926-000010")
    assert i1.sfa_cluster_codes == ("SF-PIC-CL0051",)
    assert i1.wms_sku_codes == ()

    i2 = detect_entity_lookup_intent(
        "Tra cứu mã vận đơn 159471947824 và đơn giao DELI-PIC-051126-001"
    )
    assert i2.wms_tracking_codes == ("159471947824",)
    assert i2.wms_deli_codes == ("DELI-PIC-051126-001",)
    assert i2.wms_sku_codes == ()


def test_analytics_cards_suppresses_single_order_chart_but_builds_aggregate_carrier_chart():
    sample_payload = {
        "total_sfa_wms_shipments": 1538,
        "sfa_carrier_breakdown": [
            {
                "carrier_code": "SELF_DELIVERY",
                "carrier_name": "Tự giao (Xe nội bộ Picare)",
                "delivery_method_vi": "Tự giao nội bộ",
                "total_shipments": 977,
                "share_pct": 63.5,
                "active_shipments": 972,
                "delivered": 748,
                "in_transit": 1,
                "created": 223,
                "delivery_failed": 0,
                "returned": 0,
                "cancelled": 5,
                "delivered_rate_pct": 77.0,
                "active_fee_vnd": 0,
            },
            {
                "carrier_code": "VIETTEL_POST",
                "carrier_name": "Viettel Post",
                "delivery_method_vi": "Đơn vị vận chuyển bên thứ 3",
                "total_shipments": 274,
                "share_pct": 17.8,
                "active_shipments": 247,
                "delivered": 228,
                "in_transit": 10,
                "created": 0,
                "delivery_failed": 2,
                "returned": 4,
                "cancelled": 27,
                "delivered_rate_pct": 92.3,
                "active_fee_vnd": 10_088_956,
            },
        ],
    }
    tool_exec = EnterpriseToolExecution(
        tool_name="sfa_wms_shipping",
        source_db="wms",
        label="SFA × WMS · Đơn vị Vận chuyển & Giao vận B2B",
        status="success",
        latency_ms=30,
        data=sample_payload,
        summary="1.538 vận đơn",
    )

    # Single-order lookup MUST NOT emit charts!
    single_bundle = build_enterprise_visual_bundle(
        message="Đơn SF-PIC-091226-000006 đi đơn vị vận chuyển nào?",
        tool_results=[tool_exec],
        response_mode="analytical_report",
        has_entity_cards=True,
    )
    assert single_bundle.charts == []
    assert single_bundle.kpi_grid is None

    # Aggregate statistics question SHOULD emit crisp KPI grid + horizontal bar chart!
    agg_bundle = build_enterprise_visual_bundle(
        message="Thống kê tỷ trọng các đơn vị vận chuyển đơn SFA trên WMS",
        tool_results=[tool_exec],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert agg_bundle.kpi_grid is not None
    assert len(agg_bundle.charts) == 1
    assert agg_bundle.charts[0]["chart_id"] == "sfa_wms_shipping_carriers"
    assert len(agg_bundle.exports) == 1


def test_stuck_shipping_cutoff_query_parsing_reconciliation_and_visuals():
    prompt = (
        "Liệt kê danh sách các mã đơn SFA đang treo trạng thái giao hàng "
        "(SHIPPING / IN TRANSIT) lũy kế từ trước tới ngày 01/12/2026"
    )
    q = extract_sfa_shipping_query(prompt)
    assert q.status_filter == "IN_TRANSIT"
    assert q.cutoff_until_date == "2026-12-01"
    assert q.cutoff_inclusive is True
    assert q.month_filter is None
    assert q.is_stuck_audit is True
    assert "until:2026-12-01" in resolve_sfa_shipping_focus_bucket(prompt)
    assert "stuck:1" in resolve_sfa_shipping_focus_bucket(prompt)

    # Pure "trước ngày 01/12/2026" without "tới/đến/lũy kế" -> strict exclusive cutoff
    q_strict = extract_sfa_shipping_query("Đơn SFA treo SHIPPING trước ngày 01/12/2026")
    assert q_strict.cutoff_until_date == "2026-12-01"
    assert q_strict.cutoff_inclusive is False
    assert q_strict.is_stuck_audit is True

    # Real user phrasing: "lọc cho t danh sách các đơn đang ở trạng thái shipping trong sfa từ đầu năm đến 10/12/2026"
    ytd_prompt = "lọc cho t danh sách các đơn đang ở trạng thái shipping trong sfa từ đầu năm đến 10/12/2026"
    q_ytd = extract_sfa_shipping_query(ytd_prompt)
    assert q_ytd.status_filter == "IN_TRANSIT"
    assert q_ytd.from_date == "2026-01-01"
    assert q_ytd.cutoff_until_date == "2026-12-10"
    assert q_ytd.cutoff_inclusive is True
    assert q_ytd.is_stuck_audit is True
    assert [p.spec.name for p in select_enterprise_tools(ytd_prompt)] == ["sfa_wms_shipping"]
    assert "from:2026-01-01" in resolve_sfa_shipping_focus_bucket(ytd_prompt)
    assert "until:2026-12-10" in resolve_sfa_shipping_focus_bucket(ytd_prompt)

    # Generic SFA shipping status filter without explicit date -> still triggers sfa_wms_shipping!
    assert [p.spec.name for p in select_enterprise_tools("cho t xem các đơn shipping trên sfa")] == [
        "sfa_wms_shipping"
    ]
    # Pure OMS Shopee shipping query must NOT trigger sfa_wms_shipping
    assert "sfa_wms_shipping" not in [
        p.spec.name for p in select_enterprise_tools("đơn Shopee trạng thái shipping trên OMS")
    ]

    # Tool router selects sfa_wms_shipping cleanly for stuck shipping queries
    plans = select_enterprise_tools(prompt)
    assert [p.spec.name for p in plans] == ["sfa_wms_shipping"]

    audit = build_stuck_shipping_audit(
        query=q,
        sfa_shipping_rows=[
            {
                "order_id": "SF-TH-160926-000004",
                "cluster_id": None,
                "company_id": "TH",
                "status": "SHIPPING",
                "total_amount": 3_200_000,
                "customer_name": "Nhà Thuốc An Tâm",
                "shipping_snapshot": {"carrierCode": "VIETTEL_POST"},
                "created_at": "2026-09-16T04:00:00+00:00",
            },
            {
                "order_id": "SF-PIC-280926-000003",
                "cluster_id": None,
                "company_id": "PIC",
                "status": "SHIPPING",
                "total_amount": 1_850_000,
                "customer_name": "Phạm Thị Nga",
                "shipping_snapshot": {"carrierCode": "247_EXPRESS"},
                "created_at": "2026-09-28T04:00:00+00:00",
            },
        ],
        sfa_total_count=2,
        sfa_total_value_vnd=5_050_000,
        wms_by_sfa_rows=[
            {
                "id": 1,
                "shipping_order_id": "sid-1",
                "source_order_id": "SF-TH-160926-000004",
                "shipment_no": 1,
                "carrier_code": "VIETTEL_POST",
                "tracking_code": "152296687449",
                "status": "DELIVERED",
                "total_fee": 42_000,
                "created_at": "2026-09-16T05:00:00+00:00",
            },
            {
                "id": 2,
                "shipping_order_id": "sid-2",
                "source_order_id": "SF-PIC-280926-000003",
                "shipment_no": 1,
                "carrier_code": "247_EXPRESS",
                "tracking_code": "SF-PIC-280926-000003",
                "status": "IN_TRANSIT",
                "total_fee": 35_000,
                "created_at": "2026-09-28T05:00:00+00:00",
            },
        ],
        wms_in_transit_rows=[
            {
                "source_order_id": "SF-PIC-280926-000003",
                "company_id": "PIC",
                "carrier_code": "247_EXPRESS",
                "tracking_code": "SF-PIC-280926-000003",
                "recipient_name": "Phạm Thị Nga",
                "status": "IN_TRANSIT",
                "total_fee": 35_000,
                "created_at": "2026-09-28T05:00:00+00:00",
            }
        ],
        wms_status_window_counts={"IN_TRANSIT": 1, "CREATED": 4, "PICKING_UP": 1},
        sfa_status_by_order_id={"SF-PIC-280926-000003": "SHIPPING"},
    )
    assert audit["sfa_shipping_total_count"] == 2
    assert audit["sfa_wms_sync_mismatch_count"] == 1
    assert audit["sfa_shipping_by_wms_status"] == {"DELIVERED": 1, "IN_TRANSIT": 1}
    assert audit["wms_in_transit_total_count"] == 1
    assert audit["sfa_shipping_orders"][0]["order_id"] == "SF-TH-160926-000004"
    assert audit["sfa_shipping_orders"][0]["trk"] == "152296687449"

    tool_exec = EnterpriseToolExecution(
        tool_name="sfa_wms_shipping",
        source_db="wms",
        label="SFA × WMS · Đơn vị Vận chuyển & Giao vận B2B",
        status="success",
        latency_ms=42,
        data={"stuck_shipping_audit": audit, "sfa_carrier_breakdown": []},
        summary="Đối chiếu 2 đơn SFA treo SHIPPING",
    )
    bundle = build_enterprise_visual_bundle(
        message=prompt,
        tool_results=[tool_exec],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert bundle.kpi_grid is not None
    assert len(bundle.charts) == 1
    assert bundle.charts[0]["chart_id"] == "sfa_stuck_by_wms_status"
    assert len(bundle.exports) == 1
    sheet_names = [s["name"] for s in bundle.exports[0]["sheets"]]
    assert "Don_SFA_Treo_SHIPPING" in sheet_names
    assert "Van_Don_WMS_IN_TRANSIT" in sheet_names


def test_suite_e_includes_sfa_wms_shipping_eval_cases():
    assert "(17)" in SUITE_E_NAME
    assert len(SUITE_E_CASES) == 17
    shipping_cases = [
        c for c in SUITE_E_CASES if any("sfa_wms_shipping" in t for t in c.get("tags", []))
    ]
    assert len(shipping_cases) == 3
    assert format_carrier_label("247_EXPRESS") == "247 Express"
    assert format_shipping_status("DELIVERY_FAILED") == "Giao hàng thất bại"
