from __future__ import annotations

from app.services.llm.base import ChatMessageInput
from app.services.tools.enterprise_tools import (
    TOOL_SPECS,
    EnterpriseToolExecution,
    format_enterprise_snapshot,
    select_enterprise_tools,
)


def test_general_global_question_triggers_no_internal_db_tools():
    plans = select_enterprise_tools("So sánh Niacinamide và Vitamin C trong chăm sóc da")
    assert plans == []


def test_picare_vs_hasaki_triggers_oms_and_sfa_tools():
    plans = select_enterprise_tools(
        "Tìm cho t dòng sản phẩm của mình với Hasaki và cho t pros và cons để cạnh tranh"
    )
    names = [p.spec.name for p in plans]
    assert "oms_catalog_and_stock" in names
    assert "oms_orders_and_finance" in names
    assert "sfa_b2b_sales" in names


def test_followup_in_picare_thread_keeps_internal_tools():
    history = [
        ChatMessageInput(
            role="user",
            content="Tìm cho t dòng sản phẩm của mình với Hasaki",
        ),
        ChatMessageInput(role="assistant", content="Danh mục sản phẩm Picare..."),
    ]
    plans = select_enterprise_tools("Chiến lược cạnh tranh", history)
    names = [p.spec.name for p in plans]
    assert "oms_catalog_and_stock" in names


def test_wms_and_stock_query_selects_wms_and_extracts_brand_keyword():
    plans = select_enterprise_tools("Kiểm tra tồn kho WMS sản phẩm SVR của Picare")
    names = [p.spec.name for p in plans]
    assert "wms_warehouse_stock" in names
    assert plans[0].keyword == "svr"


def test_office_budget_and_hr_queries_route_correctly():
    budget_plans = select_enterprise_tools(
        "Tình hình ngân sách và doanh thu trên Office của công ty"
    )
    assert any(p.spec.name == "office_revenue_and_budgets" for p in budget_plans)

    hr_plans = select_enterprise_tools("Danh sách phòng ban và nhân sự công ty trên Office")
    assert any(p.spec.name == "office_org_and_approvals" for p in hr_plans)


def test_rbac_role_matrix_blocks_intern_from_finance_and_oms():
    assert "intern" not in TOOL_SPECS["office_revenue_and_budgets"].allowed_roles
    assert "intern" not in TOOL_SPECS["oms_orders_and_finance"].allowed_roles
    assert "intern" not in TOOL_SPECS["sfa_b2b_sales"].allowed_roles
    assert "intern" in TOOL_SPECS["office_org_and_approvals"].allowed_roles
    assert "ceo" in TOOL_SPECS["office_revenue_and_budgets"].allowed_roles


def test_format_enterprise_snapshot_wraps_success_and_denied_cleanly():
    block = format_enterprise_snapshot(
        [
            EnterpriseToolExecution(
                tool_name="oms_catalog_and_stock",
                source_db="oms",
                label="OMS · Sản phẩm & Tồn kho",
                status="success",
                latency_ms=18,
                data={"top_brands": ["SVR CICA", "EUCERIN"]},
                summary="2 nhóm",
            ),
            EnterpriseToolExecution(
                tool_name="office_revenue_and_budgets",
                source_db="office",
                label="Office · Ngân sách",
                status="denied",
                latency_ms=1,
                error_message="Không có quyền",
            ),
        ]
    )
    assert "<picare_live_database_snapshot>" in block
    assert "SVR CICA" in block
    assert "RBAC_DENIED" in block
