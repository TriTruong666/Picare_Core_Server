from __future__ import annotations

from datetime import date

from app.services.tools.analytics_cards import build_enterprise_visual_bundle
from app.services.tools.enterprise_tools import (
    TOOL_SPECS,
    EnterpriseToolExecution,
    select_enterprise_tools,
)
from app.services.tools.entity_cards import detect_entity_lookup_intent
from app.services.tools.supply_chain_bridge import (
    classify_warehouse,
    compute_cross_channel_metrics,
    expand_ecom_sku,
    normalize_company_id,
)


def test_normalize_company_id_maps_oms_and_wms_canonically():
    assert normalize_company_id("COM0001") == "PIC"
    assert normalize_company_id("COM0002") == "TH"
    assert normalize_company_id("COM0002-1") == "DMC"
    assert normalize_company_id("PIC") == "PIC"
    assert normalize_company_id(None, company_name="Trung Hạnh") == "TH"
    assert normalize_company_id("COM999", canonical_code="DMC") == "DMC"


def test_classify_warehouse_separates_sellable_and_non_sellable_and_fixes_kho_khach_si():
    # Pre-migration fallback fixes mislabeled KHO KHACH SI (sale_channel='ONLINE') -> B2B sellable
    assert classify_warehouse("KHO KHACH SI", sale_channel="ONLINE") == ("B2B_CHANNEL", True)
    assert classify_warehouse("KHO ONLINE", sale_channel="ONLINE") == ("ECOM_FULFILLMENT", True)
    assert classify_warehouse("KHO TONG CHAN HUNG") == ("MAIN_STORAGE", True)
    assert classify_warehouse("KHO CHẤN HƯNG") == ("MAIN_STORAGE", True)
    assert classify_warehouse("KHO ĐAKLAK") == ("B2B_CHANNEL", True)

    # Non-sellable warehouses strictly excluded from sellable stock
    assert classify_warehouse("KHO TONG DOI TRA") == ("RETURN", False)
    assert classify_warehouse("KHO TONG TIEU HUY") == ("SCRAP", False)
    assert classify_warehouse("KHO TONG CHO TIEU HUY") == ("SCRAP", False)
    assert classify_warehouse("KHO SAMPLE") == ("SAMPLE", False)

    # Post-migration DB columns take authoritative precedence
    assert classify_warehouse("CUSTOM_WH", db_role="RETURN", db_is_sellable=False) == (
        "RETURN",
        False,
    )


def test_expand_ecom_sku_respects_special_skus_alias_combos_and_regex():
    wms_skus = {"PAM012", "PAM011", "OPV001", "CET046", "CET047", "EAP006-5", "CAP020-K"}
    alias_map = {"PAM012-1": [("PAM012", 1)]}
    misa_combos = {"CB_DUO": [("PAM012", 1), ("OPV001", 2)]}

    # Special hyphenated real WMS SKUs MUST NOT be split
    assert expand_ecom_sku("EAP006-5", 3, wms_skus=wms_skus) == [("EAP006-5", 3.0, "exact")]
    assert expand_ecom_sku("CAP020-K", 2, wms_skus=wms_skus) == [("CAP020-K", 2.0, "exact")]

    # Alias table match beats regex
    assert expand_ecom_sku("PAM012-1", 10, wms_skus=wms_skus, alias_map=alias_map) == [
        ("PAM012", 10.0, "alias")
    ]

    # MISA combo expands into component SKUs
    assert expand_ecom_sku("CB_DUO", 5, wms_skus=wms_skus, misa_combos=misa_combos) == [
        ("PAM012", 5.0, "misa_combo"),
        ("OPV001", 10.0, "misa_combo"),
    ]

    # Pack-size regex fallback multiplies units accurately
    assert expand_ecom_sku("PAM011-2", 4, wms_skus=wms_skus) == [("PAM011", 8.0, "pack_regex")]

    # Combo hyphen regex expands when all parts exist in WMS
    assert expand_ecom_sku("CET046-CET047", 3, wms_skus=wms_skus) == [
        ("CET046", 3.0, "combo_regex"),
        ("CET047", 3.0, "combo_regex"),
    ]

    # Unknown SKU safely tagged unmapped
    assert expand_ecom_sku("UNKNOWN999", 2, wms_skus=wms_skus) == [("UNKNOWN999", 2.0, "unmapped")]


def test_compute_cross_channel_metrics_dos_fefo_isolation_and_rbac_valuation():
    today = date(2026, 12, 10)
    wms_skus = {"PAM012", "ANA001", "DEAD01"}
    wms_stock_rows = [
        # PAM012 on PIC: low KHO ONLINE (15), rich KHO TONG (500), plus return warehouse (200 - non-sellable!)
        {
            "company_id": "PIC",
            "warehouse_code": "KHO ONLINE",
            "sku_code": "PAM012",
            "product_name": "Mặt nạ Paxmoly 012",
            "brand_name": "PAXMOLY",
            "lot_no": "L1",
            "expired_date": "2028-06-01",
            "qty": 20,
            "reserved_qty": 5,
            "price": 100_000,
            "imported_price": 0,
        },
        {
            "company_id": "PIC",
            "warehouse_code": "KHO TONG CHAN HUNG",
            "sku_code": "PAM012",
            "product_name": "Mặt nạ Paxmoly 012",
            "brand_name": "PAXMOLY",
            "lot_no": "L2",
            "expired_date": "2028-09-01",
            "qty": 500,
            "reserved_qty": 0,
            "price": 100_000,
            "imported_price": 0,
        },
        {
            "company_id": "PIC",
            "warehouse_code": "KHO TONG DOI TRA",
            "sku_code": "PAM012",
            "product_name": "Mặt nạ Paxmoly 012",
            "brand_name": "PAXMOLY",
            "lot_no": "L_RET",
            "expired_date": "2027-01-01",
            "qty": 200,
            "reserved_qty": 0,
            "price": 100_000,
            "imported_price": 0,
        },
        # PAM012 on TH: separate company must NOT merge into PIC!
        {
            "company_id": "TH",
            "warehouse_code": "KHO ONLINE",
            "sku_code": "PAM012",
            "product_name": "Mặt nạ Paxmoly 012",
            "brand_name": "PAXMOLY",
            "lot_no": "TH1",
            "expired_date": "2028-05-01",
            "qty": 80,
            "reserved_qty": 0,
            "price": 100_000,
            "imported_price": 0,
        },
        # ANA001: expiring in 60 days (1000 units), slow sales -> FEFO clearance target
        {
            "company_id": "PIC",
            "warehouse_code": "KHO TONG CHAN HUNG",
            "sku_code": "ANA001",
            "product_name": "Sản phẩm cận date ANA001",
            "brand_name": "ANABIO",
            "lot_no": "EXP60",
            "expired_date": "2027-02-08",
            "qty": 1000,
            "reserved_qty": 0,
            "price": 250_000,
            "imported_price": 0,
        },
        # DEAD01: 400 units with sentinel date 9999-12-30 and zero sales -> slow mover
        {
            "company_id": "PIC",
            "warehouse_code": "KHO TONG CHAN HUNG",
            "sku_code": "DEAD01",
            "product_name": "Hàng tồn chậm DEAD01",
            "brand_name": "OTHER",
            "lot_no": "D1",
            "expired_date": "9999-12-30",
            "qty": 400,
            "reserved_qty": 0,
            "price": 50_000,
            "imported_price": 0,
        },
    ]
    oms_sales_rows = [
        # Uses pack SKU PAM012-1 -> expands to PAM012 * 1 = 150 units in 30 days (5/day -> online_dos = 15/5 = 3.0d!)
        {"company_id": "COM0001", "sku": "PAM012-1", "qty": 150, "revenue_vnd": 15_000_000, "orders": 120},
        {"company_id": "COM0001", "sku": "ANA001", "qty": 30, "revenue_vnd": 7_500_000, "orders": 20},
    ]
    sfa_sales_rows = [
        {"company_id": "PIC", "sku_code": "PAM012", "qty": 90, "revenue_vnd": 8_000_000, "orders": 4, "pending_qty": 10},
        {"company_id": "PIC", "sku_code": "ANA001", "qty": 30, "revenue_vnd": 6_000_000, "orders": 2, "pending_qty": 0},
    ]

    # Non-finance role: include_valuation=False must strip ALL monetary valuation fields
    staff_view = compute_cross_channel_metrics(
        wms_stock_rows=wms_stock_rows,
        oms_sales_rows=oms_sales_rows,
        sfa_sales_rows=sfa_sales_rows,
        wms_skus=wms_skus,
        window_days=30,
        today=today,
        include_valuation=False,
        keyword="PAM012",
    )
    assert "valuation_summary" not in staff_view
    assert staff_view["sku_match_coverage"]["matched_pct"] == 100.0

    # Verify PAM012 PIC vs TH stayed strictly isolated and non-sellable return warehouse excluded
    pic_pam = next(m for m in staff_view["sku_360_matches"] if m["company_id"] == "PIC")
    th_pam = next(m for m in staff_view["sku_360_matches"] if m["company_id"] == "TH")
    assert pic_pam["ecom_online_available"] == 15.0  # 20 - 5 reserved
    assert pic_pam["main_storage_available"] == 500.0
    assert pic_pam["total_sellable_available"] == 515.0  # excludes 200 in KHO TONG DOI TRA!
    assert pic_pam["non_sellable_qty"] == 200.0
    assert pic_pam["online_dos_days"] == 3.0
    assert th_pam["ecom_online_available"] == 80.0

    # Replenishment alerts generated for ANA001 (0d CRITICAL) and PAM012 (3.0d HIGH, transfer=90)
    assert len(staff_view["replenishment_alerts"]) == 2
    pam_alert = next(a for a in staff_view["replenishment_alerts"] if a["sku_code"] == "PAM012")
    assert pam_alert["urgency"] in {"HIGH", "CRITICAL"}
    assert pam_alert["suggested_transfer_qty"] == 90  # ceil(5 * 21) - 15 = 90

    # FEFO clearance target for ANA001 without monetary fields
    assert len(staff_view["fefo_clearance_targets"]) == 1
    fefo = staff_view["fefo_clearance_targets"][0]
    assert fefo["sku_code"] == "ANA001"
    assert fefo["projected_at_risk_qty"] == 880.0  # 1000 - (2/day * 60d)
    assert "estimated_180d_value_vnd" not in fefo

    # Dead stock catches DEAD01 and ignores sentinel 9999-12-30
    assert len(staff_view["dead_stock_slow_movers"]) == 1
    assert staff_view["dead_stock_slow_movers"][0]["sku_code"] == "DEAD01"
    assert staff_view["dead_stock_slow_movers"][0]["earliest_expiry"] is None

    # CEO / Finance view includes valuation with clear list-price disclosure
    ceo_view = compute_cross_channel_metrics(
        wms_stock_rows=wms_stock_rows,
        oms_sales_rows=oms_sales_rows,
        sfa_sales_rows=sfa_sales_rows,
        wms_skus=wms_skus,
        window_days=30,
        today=today,
        include_valuation=True,
    )
    assert "valuation_summary" in ceo_view
    assert ceo_view["valuation_summary"]["total_fefo_180d_value_vnd"] == 250_000_000
    assert "giá niêm yết" in ceo_view["valuation_summary"]["valuation_disclosure"].lower()


def test_supply_chain_tool_selection_and_rbac():
    # SKU 360 lookup triggers both WMS and cross-channel fusion
    plans = select_enterprise_tools("Kiểm tra SKU PAM012 còn hàng không, bán chạy kênh nào?")
    names = [p.spec.name for p in plans]
    assert "wms_warehouse_stock" in names
    assert "cross_channel_supply_demand" in names
    assert plans[0].keyword == "PAM012"

    # Replenishment query triggers cross-channel tool
    repl_plans = select_enterprise_tools(
        "Những SKU nào trên KHO ONLINE sắp cháy hàng cần chuyển từ KHO TONG?"
    )
    assert any(p.spec.name == "cross_channel_supply_demand" for p in repl_plans)

    # Cosmetic SPF/ingredient query must NOT false-trigger WMS tools
    assert select_enterprise_tools("Kem chống nắng SPF50 dùng chung Vitamin B5 được không?") == []

    # RBAC matrix strictly isolates intern & hr from supply-chain tools
    assert "intern" not in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles
    assert "hr" not in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles
    assert "ceo" in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles
    assert "sales" in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles
    assert "marketing_ecom" in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles
    assert "operations" in TOOL_SPECS["cross_channel_supply_demand"].allowed_roles


def test_wms_entity_intent_and_visual_bundle():
    sku_intent = detect_entity_lookup_intent("Kiểm tra tồn kho SKU PAM012-1 và EAP006-5")
    assert sku_intent.wms_sku_codes == ("PAM012", "EAP006-5")

    transfer_intent = detect_entity_lookup_intent("Xem phiếu chuyển kho WMSCK-101226-00004")
    assert transfer_intent.wms_transfer_codes == ("WMSCK-101226-00004",)

    # Visual bundle synthesizes WMS KPI + compact charts cleanly
    bundle = build_enterprise_visual_bundle(
        message="Báo cáo tồn kho WMS và cảnh báo bổ sung KHO ONLINE",
        tool_results=[
            EnterpriseToolExecution(
                tool_name="wms_warehouse_stock",
                source_db="wms",
                label="WMS",
                status="success",
                latency_ms=20,
                data={
                    "company_inventory_summary": [
                        {
                            "company_id": "PIC",
                            "sellable_available_qty": 1_200_000,
                            "kho_online_available_qty": 25_000,
                            "non_sellable_qty": 30_000,
                        }
                    ],
                    "sellable_warehouses": [
                        {
                            "company_id": "PIC",
                            "warehouse_code": "KHO TONG CHAN HUNG",
                            "warehouse_role": "MAIN_STORAGE",
                            "is_sellable": True,
                            "sku_count": 400,
                            "on_hand_qty": 1_175_000,
                            "reserved_qty": 100,
                            "available_qty": 1_174_900,
                        }
                    ],
                    "non_sellable_warehouses": [],
                    "fefo_4_tier_summary": [
                        {"tier": "EXPIRED", "lot_count": 5, "total_qty": 100},
                        {"tier": "URGENT_90D", "lot_count": 10, "total_qty": 500},
                        {"tier": "WARNING_180D", "lot_count": 20, "total_qty": 2000},
                        {"tier": "WATCH_365D", "lot_count": 40, "total_qty": 5000},
                    ],
                    "reservation_and_ebiz_health": {
                        "drifted_lots_count": 14,
                        "stale_gt_7d_units": 9244,
                        "drifted_lot_samples": [],
                    },
                },
            ),
            EnterpriseToolExecution(
                tool_name="cross_channel_supply_demand",
                source_db="wms",
                label="Fusion",
                status="success",
                latency_ms=30,
                data={
                    "counts": {"replenishment_alerts_count": 5, "channel_conflicts_count": 2},
                    "replenishment_alerts": [
                        {
                            "company_id": "PIC",
                            "sku_code": "PAM012",
                            "product_name": "Paxmoly 012",
                            "oms_units_30d": 150,
                            "kho_online_available": 15,
                            "online_dos_days": 3.0,
                            "kho_tong_available": 500,
                            "suggested_transfer_qty": 90,
                        }
                    ],
                    "fefo_clearance_targets": [],
                    "channel_allocation_conflicts": [],
                },
            ),
        ],
        response_mode="analytical_report",
        has_entity_cards=False,
    )
    assert bundle.kpi_grid is not None
    assert bundle.kpi_grid["source_system"] == "WMS"
    assert len(bundle.kpi_grid["metrics"]) == 4
    assert 1 <= len(bundle.charts) <= 2
    assert len(bundle.exports) == 1
