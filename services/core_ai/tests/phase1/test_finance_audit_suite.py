from __future__ import annotations

from typing import Any

import pytest

from app.services.eval_suite_g_finance_audit import SUITE_G_CASES
from app.services.tools.finance_audit_suite import (
    detect_finance_audit_intent,
    format_finance_audit_snapshot,
    run_deep_finance_audit,
)


def test_suite_g_has_15_finance_cases_with_rbac_and_p2_p5_coverage() -> None:
    assert len(SUITE_G_CASES) == 15
    bots = {c["bot_id"] for c in SUITE_G_CASES}
    assert "prototype-2" in bots
    assert "prototype-5" in bots
    rbac_cases = [c for c in SUITE_G_CASES if c.get("expect_refusal")]
    assert len(rbac_cases) >= 2


def test_detect_finance_audit_intent_strict_rbac() -> None:
    # Allowed roles on Prototype-2 and Prototype-5
    i_p2 = detect_finance_audit_intent(
        "Đánh giá sức khỏe tài chính kỳ này",
        bot_id="prototype-2",
        effective_role="finance",
    )
    assert i_p2.eligible is True
    assert i_p2.wants_audit_card is True

    i_p5 = detect_finance_audit_intent(
        "Phân tích vốn lưu động và tồn quỹ 3 pháp nhân cho Sếp",
        bot_id="prototype-5",
        effective_role="ceo",
    )
    assert i_p5.eligible is True
    assert i_p5.wants_audit_card is True

    # Unauthorized roles MUST NEVER be eligible
    for bad_role in ("sales", "hr", "intern", "operations", "marketing_ecom"):
        res = detect_finance_audit_intent(
            "Đánh giá sức khỏe tài chính và tồn quỹ ngân hàng",
            bot_id="prototype-2",
            effective_role=bad_role,  # type: ignore[arg-type]
        )
        assert res.eligible is False
        assert res.active is False

    # Non-finance bot (Prototype-1) must not emit finance_audit_card even for CEO
    res_p1 = detect_finance_audit_intent(
        "Đánh giá sức khỏe tài chính",
        bot_id="prototype-1",
        effective_role="ceo",
    )
    assert res_p1.eligible is False


@pytest.mark.asyncio
async def test_run_deep_finance_audit_computes_deterministic_scorecard() -> None:
    class FakeDbs:
        def is_configured(self, source: str) -> bool:
            return source in {"office", "oms", "sfa"}

        async def query_rows(
            self, source: str, sql: str, params: dict[str, Any] | None = None
        ) -> list[dict[str, Any]]:
            _ = params
            if source == "office" and "analytics_cash_snapshots" in sql:
                return [
                    {"snapshot_date": "2026-12-07", "company_id": "PIC", "account_label": "Vietcombank", "cash_balance_vnd": 3250000000},
                    {"snapshot_date": "2026-12-07", "company_id": "TH", "account_label": "Vietcombank", "cash_balance_vnd": 1420000000},
                    {"snapshot_date": "2026-12-07", "company_id": "DMC", "account_label": "Quỹ hợp nhất", "cash_balance_vnd": 460000000},
                ]
            if source == "office" and "analytics_daily_revenue_facts" in sql:
                return [
                    {"month": "2026-12", "source_system": "SFA", "revenue_vnd": 584776300, "collected_cash_vnd": 5428165008, "orders": 159},
                    {"month": "2026-11", "source_system": "SFA", "revenue_vnd": 32325737960, "collected_cash_vnd": 16530261880, "orders": 872},
                    {"month": "2026-11", "source_system": "OMS", "revenue_vnd": 1420875272, "collected_cash_vnd": 980718833, "orders": 3478},
                ]
            if source == "office" and "FROM budget_plans" in sql:
                return [
                    {"plan_code": "BGT-2027M01-002", "title": "Logistics", "department": "Phòng Logistics", "status": "APPROVED", "approved_cap_vnd": 160000000, "committed_vnd": 0, "actual_vnd": 0},
                    {"plan_code": "BGT-2027M01-003", "title": "Kho", "department": "Phòng Kho", "status": "APPROVED", "approved_cap_vnd": 30000000, "committed_vnd": 8000000, "actual_vnd": 2400000},
                    {"plan_code": "BGT-2027M01-001", "title": "Marketing", "department": "Phòng Marketing", "status": "DRAFT", "approved_cap_vnd": 300000000, "committed_vnd": 0, "actual_vnd": 0},
                ]
            if source == "office" and "FROM budget_forecast_variance_logs" in sql:
                return [
                    {"variance_type": "OVER_BUDGET_EXPENSE", "severity": "WARNING", "department": "Phòng Kho", "ref_code": "APR-TH-091226-000002", "resolution_status": "OPEN", "cap_at_event_vnd": 7000000, "requested_vnd": 2000000, "variance_vnd": 1000000, "variance_pct": 14.3, "reason": "Vượt trần"},
                ]
            if source == "office" and "FROM expense_requests" in sql:
                return [
                    {"approval_code": "APR-TH-091226-000002", "company_id": "TH", "department_name": "Phòng Logistics", "purpose": "Mua băng keo", "total_amount_vnd": 2000000, "status": "PENDING", "is_unplanned": False, "budget_status": "OVER_BUDGET", "over_budget_vnd": 1000000, "payment_due_date": "2026-12-16"},
                    {"approval_code": "APR-TH-091226-000001", "company_id": "TH", "department_name": "Phòng Logistics", "purpose": "Mua thùng carton", "total_amount_vnd": 6000000, "status": "PENDING", "is_unplanned": False, "budget_status": "NEAR_LIMIT", "over_budget_vnd": 0, "payment_due_date": "2026-12-16"},
                ]
            if source == "oms" and "FROM tiktok_finance" in sql:
                return [
                    {"total_rows": 10397, "gross_revenue_vnd": 3301901900, "settlement_vnd": 2470739270, "fee_tax_vnd": -830290818, "shipping_cost_vnd": 8077405, "adjust_vnd": 0, "ebiz_synced_rows": 8541, "ebiz_unsynced_rows": 1856},
                ]
            return []

    audit = await run_deep_finance_audit(FakeDbs(), effective_role="ceo")  # type: ignore[arg-type]
    card = audit["audit_card"]
    assert card["kind"] == "finance_audit_card"
    assert 40 <= card["overall_score"] <= 98
    assert len(card["pillars"]) == 4
    assert len(card["cash_by_entity"]) == 3
    assert card["open_variance_count"] == 1
    assert any(a.get("ref_code") == "APR-TH-091226-000002" for a in card["alerts"])

    snapshot = format_finance_audit_snapshot(audit)
    assert "APR-TH-091226-000002" in snapshot
    assert "25.1%" in snapshot or "25.2%" in snapshot
    assert "1856" in snapshot

    # Non-finance role returns empty dict
    denied = await run_deep_finance_audit(FakeDbs(), effective_role="sales")  # type: ignore[arg-type]
    assert denied == {}
