from __future__ import annotations

import asyncio
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger
from app.services.tools.mobile_app_guide import detect_mobile_app_guide_intent

logger = get_logger("core_ai.tools.finance_audit")
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

FINANCE_AUDIT_ALLOWED_ROLES: frozenset[str] = frozenset({"ceo", "admin", "finance"})


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", raw).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def _num(val: Any) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_vnd_compact(amount: float) -> str:
    sign = "-" if amount < 0 else ""
    abs_val = abs(amount)
    if abs_val >= 1e9:
        return f"{sign}{abs_val / 1e9:,.2f} tỷ ₫".replace(",", "X").replace(".", ",").replace("X", ".")
    if abs_val >= 1e6:
        return f"{sign}{abs_val / 1e6:,.1f} tr ₫".replace(",", "X").replace(".", ",").replace("X", ".")
    if abs_val >= 1e3:
        return f"{sign}{abs_val / 1e3:,.0f}k ₫".replace(",", ".")
    return f"{sign}{abs_val:,.0f} ₫".replace(",", ".")


_FINANCE_AUDIT_STRONG_CUES: tuple[str, ...] = (
    "danh gia tai chinh",
    "suc khoe tai chinh",
    "tong quan tai chinh",
    "bao cao tai chinh",
    "kiem toan noi bo",
    "cham diem tai chinh",
    "bao cao cfo",
    "phan tich tai chinh",
    "danh gia chuyen sau suc khoe tai chinh",
    "danh gia hieu qua tai chinh",
    "ton quy tien mat",
    "ton quy 3 phap nhan",
    "so du tien mat",
    "runway",
    "von luu dong",
    "working capital",
    "sai lech ngan sach",
    "ky luat ngan sach",
    "tuoi no phai tra",
    "ap aging",
    "doi soat doanh thu va dong tien",
    "doi soat dong tien",
    "phi san tiktok",
    "take-rate",
    "ty le thuc ve",
)

_FINANCE_COMPONENT_CUES: tuple[str, ...] = (
    "ngan sach",
    "dong tien",
    "ton quy",
    "cong no",
    "phai thu",
    "phai tra",
    "phi san",
    "vuot tran",
    "vuot ngan sach",
    "vietcombank",
    "acb",
    "thuc thu",
    "ebiz",
    "misa",
    "ke toan",
    "chi phi",
    "phieu chi",
    "bien loi nhuan",
)


@dataclass(frozen=True)
class FinanceAuditIntent:
    eligible: bool = False
    wants_audit_card: bool = False
    wants_deep_snapshot: bool = False

    @property
    def active(self) -> bool:
        return self.eligible and (self.wants_audit_card or self.wants_deep_snapshot)


def detect_finance_audit_intent(
    message: str,
    *,
    bot_id: str,
    effective_role: CanonicalRole,
) -> FinanceAuditIntent:
    """
    Strictly RBAC-gated Finance/Accounting Deep Audit detector for Prototype-2 & Prototype-5.
    - Non-finance roles NEVER pass `eligible=True`.
    - `wants_audit_card=True` triggers the structured CFO `finance_audit_card` UI scorecard.
    - `wants_deep_snapshot=True` injects the full multi-DB accounting snapshot into LLM context.
    """
    if effective_role not in FINANCE_AUDIT_ALLOWED_ROLES:
        return FinanceAuditIntent(eligible=False)
    if bot_id not in {"prototype-2", "prototype-5"}:
        return FinanceAuditIntent(eligible=False)

    folded = _fold_vn(message)
    if not folded:
        return FinanceAuditIntent(eligible=True)

    # Do not hijack Mobile App screen-navigation / how-to questions (e.g. "Màn hình Tổng quan Tài chính ở đâu?")
    if detect_mobile_app_guide_intent(message):
        return FinanceAuditIntent(eligible=False)

    strong_hit = any(cue in folded for cue in _FINANCE_AUDIT_STRONG_CUES)
    comp_hits = sum(1 for cue in _FINANCE_COMPONENT_CUES if cue in folded)

    # Emit the rich CFO Finance Audit Scorecard card when user explicitly asks for
    # financial evaluation / health audit / treasury / working capital / budget variance review
    wants_card = bool(
        strong_hit
        or (
            comp_hits >= 2
            and any(
                v in folded
                for v in (
                    "danh gia",
                    "phan tich",
                    "ra soat",
                    "kiem tra",
                    "tong hop",
                    "bao cao",
                    "tinh hinh",
                    "suc khoe",
                    "canh bao",
                )
            )
        )
    )
    wants_deep = bool(wants_card or comp_hits >= 1)
    return FinanceAuditIntent(
        eligible=True,
        wants_audit_card=wants_card,
        wants_deep_snapshot=wants_deep,
    )


async def run_deep_finance_audit(
    dbs: ExternalDbRegistry | None,
    *,
    effective_role: CanonicalRole,
) -> dict[str, Any]:
    """
    Execute a comprehensive, read-only, multi-DB CFO financial & accounting audit across:
    - Office DB: Treasury cash snapshots (PIC/TH/DMC), Budget Plans & Envelopes, Variance Logs,
      Expense Requests + AP Aging, Daily Revenue vs Cash Collection facts.
    - OMS DB: TikTok Finance settlement, effective fee/tax take-rate & Ebiz/MISA sync status.
    - SFA DB: B2B collection & return ratio.
    """
    if effective_role not in FINANCE_AUDIT_ALLOWED_ROLES or dbs is None:
        return {}

    today_vn = datetime.now(VN_TZ).date()

    async def _safe(source: str, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if not dbs.is_configured(source):  # type: ignore[arg-type]
            return []
        try:
            return await dbs.query_rows(source, sql, params)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001
            logger.debug("finance_audit_query_skipped", source=source, error=str(exc)[:140])
            return []

    cash_task = _safe(
        "office",
        """
        WITH latest AS (
            SELECT MAX(snapshot_date) AS max_date FROM analytics_cash_snapshots
        )
        SELECT c.snapshot_date, c.company_id, c.account_label,
               ROUND(COALESCE(c.cash_balance, 0)::numeric, 0) AS cash_balance_vnd,
               COALESCE(c.note, '') AS note
        FROM analytics_cash_snapshots c
        JOIN latest l ON c.snapshot_date = l.max_date
        ORDER BY c.cash_balance DESC
        """,
    )
    rev_monthly_task = _safe(
        "office",
        """
        SELECT TO_CHAR(fact_date, 'YYYY-MM') AS month,
               source_system,
               ROUND(SUM(COALESCE(revenue_amount, 0))::numeric, 0) AS revenue_vnd,
               ROUND(SUM(COALESCE(collected_cash_amount, 0))::numeric, 0) AS collected_cash_vnd,
               SUM(COALESCE(order_count, 0)) AS orders
        FROM analytics_daily_revenue_facts
        GROUP BY 1, 2
        ORDER BY 1 DESC, 2 ASC
        LIMIT 12
        """,
    )
    budgets_task = _safe(
        "office",
        """
        SELECT plan_code, title, department_name_snapshot AS department,
               fiscal_year, fiscal_month, status,
               ROUND(COALESCE(approved_cap, 0)::numeric, 0) AS approved_cap_vnd,
               ROUND(COALESCE(committed_amount, 0)::numeric, 0) AS committed_vnd,
               ROUND(COALESCE(actual_amount, 0)::numeric, 0) AS actual_vnd
        FROM budget_plans
        WHERE deleted_at IS NULL
        ORDER BY status ASC, approved_cap DESC
        LIMIT 20
        """,
    )
    envelopes_task = _safe(
        "office",
        """
        SELECT e.envelope_code, e.title, e.company_id, e.status,
               COALESCE(d.department_name, '') AS department_name,
               ROUND(COALESCE(e.approved_cap, 0)::numeric, 0) AS approved_cap_vnd,
               ROUND(COALESCE(e.committed_amount, 0)::numeric, 0) AS committed_vnd,
               ROUND(COALESCE(e.actual_amount, 0)::numeric, 0) AS actual_vnd
        FROM budget_envelopes e
        LEFT JOIN departments d ON d.department_id = e.department_id
        WHERE e.deleted_at IS NULL
        ORDER BY (COALESCE(e.actual_amount, 0) + COALESCE(e.committed_amount, 0)) DESC, e.approved_cap DESC
        LIMIT 20
        """,
    )
    variances_task = _safe(
        "office",
        """
        SELECT variance_type, severity, department_name_snapshot AS department,
               ref_code, resolution_status,
               ROUND(COALESCE(approved_cap_at_event, 0)::numeric, 0) AS cap_at_event_vnd,
               ROUND(COALESCE(requested_amount, 0)::numeric, 0) AS requested_vnd,
               ROUND(COALESCE(variance_amount, 0)::numeric, 0) AS variance_vnd,
               ROUND(COALESCE(variance_percent, 0)::numeric, 1) AS variance_pct,
               COALESCE(reason, '') AS reason,
               created_at
        FROM budget_forecast_variance_logs
        ORDER BY created_at DESC
        LIMIT 15
        """,
    )
    expenses_detail_task = _safe(
        "office",
        """
        SELECT COALESCE(a.approval_code, '') AS approval_code,
               e.company_id,
               COALESCE(d.department_name, '') AS department_name,
               COALESCE(c.name, '') AS cost_category,
               e.purpose,
               ROUND(COALESCE(e.total_amount, 0)::numeric, 0) AS total_amount_vnd,
               e.status,
               COALESCE(e.is_unplanned, false) AS is_unplanned,
               COALESCE(e.budget_status, '') AS budget_status,
               ROUND(COALESCE(e.over_budget_amount, 0)::numeric, 0) AS over_budget_vnd,
               COALESCE(e.vendor_name, '') AS vendor_name,
               e.payment_due_date,
               e.paid_at
        FROM expense_requests e
        LEFT JOIN approvals a ON a.approval_id = e.approval_id
        LEFT JOIN departments d ON d.department_id = e.department_id
        LEFT JOIN finance_cost_categories c ON c.category_id = e.cost_category_id
        ORDER BY e.created_at DESC
        LIMIT 30
        """,
    )
    tiktok_fin_task = _safe(
        "oms",
        """
        SELECT COUNT(*) AS total_rows,
               ROUND(SUM(COALESCE(total_revenue, 0))::numeric, 0) AS gross_revenue_vnd,
               ROUND(SUM(COALESCE(settlement_amount, 0))::numeric, 0) AS settlement_vnd,
               ROUND(SUM(COALESCE(fee_tax_amount, 0))::numeric, 0) AS fee_tax_vnd,
               ROUND(SUM(COALESCE(shipping_cost, 0))::numeric, 0) AS shipping_cost_vnd,
               ROUND(SUM(COALESCE(adjust_amount, 0))::numeric, 0) AS adjust_vnd,
               COUNT(*) FILTER (WHERE LOWER(COALESCE(ebiz_status, '')) = 'success') AS ebiz_synced_rows,
               COUNT(*) FILTER (WHERE LOWER(COALESCE(ebiz_status, '')) != 'success') AS ebiz_unsynced_rows
        FROM tiktok_finance
        """,
    )
    sfa_return_task = _safe(
        "sfa",
        """
        SELECT COUNT(*) FILTER (WHERE UPPER(COALESCE(status, '')) != 'CANCELLED') AS return_count,
               ROUND(
                   SUM(
                       CASE
                           WHEN UPPER(COALESCE(status, '')) != 'CANCELLED'
                           THEN COALESCE(estimated_amount, 0)
                           ELSE 0
                       END
                   )::numeric,
                   0
               ) AS total_return_vnd
        FROM order_return
        WHERE "createdAt" >= NOW() - INTERVAL '90 days'
        """,
    )

    (
        cash_rows,
        rev_monthly,
        budgets,
        envelopes,
        variances,
        expenses_detail,
        tiktok_fin_rows,
        sfa_return_rows,
    ) = await asyncio.gather(
        cash_task,
        rev_monthly_task,
        budgets_task,
        envelopes_task,
        variances_task,
        expenses_detail_task,
        tiktok_fin_task,
        sfa_return_task,
    )

    # 1. Treasury & Multi-Entity Cash Reserve
    cash_by_entity_map: dict[str, dict[str, Any]] = {}
    total_cash = 0.0
    snapshot_date = ""
    for row in cash_rows:
        comp = str(row.get("company_id") or "PIC").upper()
        bal = _num(row.get("cash_balance_vnd"))
        total_cash += bal
        if not snapshot_date and row.get("snapshot_date"):
            snapshot_date = str(row["snapshot_date"])[:10]
        entry = cash_by_entity_map.setdefault(
            comp, {"company_id": comp, "balance_vnd": 0.0, "accounts": []}
        )
        entry["balance_vnd"] += bal
        entry["accounts"].append(
            {
                "account_label": str(row.get("account_label") or "Tài khoản"),
                "balance_vnd": round(bal),
            }
        )

    entity_label_map = {
        "PIC": "Picare (PIC)",
        "TH": "Trung Hạnh (TH)",
        "DMC": "Dermacoon (DMC)",
    }
    cash_by_entity = sorted(
        [
            {
                "company_id": comp,
                "label": entity_label_map.get(comp, comp),
                "balance_vnd": round(info["balance_vnd"]),
                "balance_formatted": _fmt_vnd_compact(info["balance_vnd"]),
                "share_pct": round((info["balance_vnd"] / total_cash * 100.0), 1)
                if total_cash > 0
                else 0.0,
                "accounts": info["accounts"],
            }
            for comp, info in cash_by_entity_map.items()
        ],
        key=lambda x: x["balance_vnd"],
        reverse=True,
    )

    # 2. Budget Governance & Variance Analysis
    approved_plans = [b for b in budgets if str(b.get("status", "")).upper() == "APPROVED"]
    draft_plans = [b for b in budgets if str(b.get("status", "")).upper() == "DRAFT"]
    approved_cap_total = sum(_num(b.get("approved_cap_vnd")) for b in approved_plans)
    approved_actual_total = sum(_num(b.get("actual_vnd")) for b in approved_plans)
    approved_committed_total = sum(_num(b.get("committed_vnd")) for b in approved_plans)
    draft_cap_total = sum(_num(b.get("approved_cap_vnd")) for b in draft_plans)
    budget_utilized_total = approved_actual_total + approved_committed_total
    budget_util_pct = (
        round(budget_utilized_total / approved_cap_total * 100.0, 1)
        if approved_cap_total > 0
        else 0.0
    )
    open_variances = [
        v for v in variances if str(v.get("resolution_status", "")).upper() == "OPEN"
    ]

    # 3. AP Aging & Expense Control
    pending_expenses = [
        e for e in expenses_detail if str(e.get("status", "")).upper() in {"PENDING", "APPROVED", "SUBMITTED"}
    ]
    paid_expenses = [e for e in expenses_detail if str(e.get("status", "")).upper() == "PAID"]
    over_budget_expenses = [
        e
        for e in expenses_detail
        if str(e.get("budget_status", "")).upper() == "OVER_BUDGET" or _num(e.get("over_budget_vnd")) > 0
    ]
    near_limit_expenses = [
        e for e in expenses_detail if str(e.get("budget_status", "")).upper() == "NEAR_LIMIT"
    ]
    unplanned_expenses = [e for e in expenses_detail if bool(e.get("is_unplanned"))]

    ap_overdue_vnd = 0.0
    ap_due_7d_vnd = 0.0
    ap_due_30d_vnd = 0.0
    ap_later_vnd = 0.0
    ap_overdue_count = 0
    ap_due_7d_count = 0
    for e in pending_expenses:
        amt = _num(e.get("total_amount_vnd"))
        raw_due = str(e.get("payment_due_date") or "")[:10]
        if raw_due:
            try:
                due_d = date.fromisoformat(raw_due)
                delta = (due_d - today_vn).days
                if delta < 0:
                    ap_overdue_vnd += amt
                    ap_overdue_count += 1
                elif delta <= 7:
                    ap_due_7d_vnd += amt
                    ap_due_7d_count += 1
                elif delta <= 30:
                    ap_due_30d_vnd += amt
                else:
                    ap_later_vnd += amt
                continue
            except ValueError:
                pass
        ap_due_30d_vnd += amt

    pending_ap_total = sum(_num(e.get("total_amount_vnd")) for e in pending_expenses)
    paid_total = sum(_num(e.get("total_amount_vnd")) for e in paid_expenses)

    # 4. Revenue vs Cash Conversion (Last Completed Full Month vs Current Month)
    months_order: list[str] = []
    by_month: dict[str, dict[str, dict[str, float]]] = {}
    for r in rev_monthly:
        m = str(r.get("month") or "")
        src = str(r.get("source_system") or "").upper()
        if not m:
            continue
        if m not in months_order:
            months_order.append(m)
        by_month.setdefault(m, {})[src] = {
            "revenue_vnd": _num(r.get("revenue_vnd")),
            "collected_cash_vnd": _num(r.get("collected_cash_vnd")),
            "orders": _num(r.get("orders")),
        }

    # Find latest complete/high-volume month (usually months_order[1] when months_order[0] is partial current month)
    cur_ym = today_vn.strftime("%Y-%m")
    latest_closed_ym = next((m for m in months_order if m < cur_ym), months_order[0] if months_order else "")
    closed_sfa = by_month.get(latest_closed_ym, {}).get("SFA", {})
    closed_oms = by_month.get(latest_closed_ym, {}).get("OMS", {})
    cur_sfa = by_month.get(cur_ym, {}).get("SFA", {})
    cur_oms = by_month.get(cur_ym, {}).get("OMS", {})

    closed_sfa_rev = closed_sfa.get("revenue_vnd", 0.0)
    closed_sfa_cash = closed_sfa.get("collected_cash_vnd", 0.0)
    sfa_cash_ratio_pct = (
        round(closed_sfa_cash / closed_sfa_rev * 100.0, 1) if closed_sfa_rev > 0 else 0.0
    )
    sfa_ar_gap_vnd = closed_sfa_rev - closed_sfa_cash

    closed_oms_rev = closed_oms.get("revenue_vnd", 0.0)
    closed_oms_cash = closed_oms.get("collected_cash_vnd", 0.0)
    oms_cash_ratio_pct = (
        round(closed_oms_cash / closed_oms_rev * 100.0, 1) if closed_oms_rev > 0 else 0.0
    )

    # 5. TikTok Platform Economics
    tf = tiktok_fin_rows[0] if tiktok_fin_rows else {}
    tf_rev = _num(tf.get("gross_revenue_vnd"))
    tf_settle = _num(tf.get("settlement_vnd"))
    tf_fee_abs = abs(_num(tf.get("fee_tax_vnd")))
    tf_take_rate_pct = round(tf_fee_abs / tf_rev * 100.0, 1) if tf_rev > 0 else 0.0
    tf_settle_ratio_pct = round(tf_settle / tf_rev * 100.0, 1) if tf_rev > 0 else 0.0
    tf_synced = int(_num(tf.get("ebiz_synced_rows")))
    tf_unsynced = int(_num(tf.get("ebiz_unsynced_rows")))
    tf_total_rows = int(_num(tf.get("total_rows")))
    tf_sync_rate_pct = round(tf_synced / tf_total_rows * 100.0, 1) if tf_total_rows > 0 else 100.0

    # 6. SFA Returns (90d)
    sfa_ret = sfa_return_rows[0] if sfa_return_rows else {}
    sfa_return_count = int(_num(sfa_ret.get("return_count")))
    sfa_return_vnd = _num(sfa_ret.get("total_return_vnd"))

    # 7. Deterministic CFO Financial Health Scoring (Auditable 0-100 across 4 Pillars)
    # Pillar 1: Liquidity & Treasury (max 100, weight 30%)
    liq_score = 88 if total_cash >= 3e9 else (76 if total_cash >= 1e9 else (60 if total_cash > 0 else 40))
    if cash_by_entity and total_cash > 0 and cash_by_entity[-1]["balance_vnd"] < 5e8:
        liq_score -= 4  # Small buffer on DMC legal entity -> watch closely
    if snapshot_date:
        try:
            snap_age = (today_vn - date.fromisoformat(snapshot_date)).days
            if snap_age > 14:
                liq_score -= 8
        except ValueError:
            pass
    liq_score = max(35, min(98, liq_score))

    # Pillar 2: Cash Conversion & Channel Economics (max 100, weight 30%)
    conv_score = 85
    if closed_sfa_rev > 0:
        if sfa_cash_ratio_pct < 55:
            conv_score -= 18  # Heavy B2B AR collection lag
        elif sfa_cash_ratio_pct < 75:
            conv_score -= 9
    if tf_take_rate_pct >= 25.0:
        conv_score -= 8  # High TikTok platform fee/tax drag
    elif tf_take_rate_pct >= 20.0:
        conv_score -= 4
    conv_score = max(35, min(98, conv_score))

    # Pillar 3: Budget Governance & Variance Discipline (max 100, weight 25%)
    bgt_score = 92
    bgt_score -= min(24, len(open_variances) * 10)
    bgt_score -= min(18, len(over_budget_expenses) * 8)
    bgt_score -= min(10, len(near_limit_expenses) * 4)
    bgt_score -= min(15, len(unplanned_expenses) * 7)
    if draft_cap_total > approved_cap_total:
        bgt_score -= 4  # Large draft budget (Marketing 300M) still unapproved
    bgt_score = max(35, min(98, bgt_score))

    # Pillar 4: AP Aging & Accounting Controls (max 100, weight 15%)
    ctrl_score = 92
    if ap_overdue_count > 0:
        ctrl_score -= min(25, ap_overdue_count * 12)
    if ap_due_7d_count > 0:
        ctrl_score -= 5
    if tf_unsynced > 0 and tf_sync_rate_pct < 90.0:
        ctrl_score -= 8  # Skipped/unsynced TikTok Ebiz rows
    ctrl_score = max(35, min(98, ctrl_score))

    overall_score = round(
        liq_score * 0.30 + conv_score * 0.30 + bgt_score * 0.25 + ctrl_score * 0.15
    )
    if overall_score >= 85:
        grade, status_label, status_tone = "A", "Khỏe mạnh", "positive"
    elif overall_score >= 78:
        grade, status_label, status_tone = "B+", "Ổn định · Cần theo dõi AR & Ngân sách", "positive"
    elif overall_score >= 70:
        grade, status_label, status_tone = "B", "Ổn định có điểm nghẽn", "warning"
    elif overall_score >= 60:
        grade, status_label, status_tone = "C+", "Cần siết kiểm soát", "warning"
    else:
        grade, status_label, status_tone = "C", "Cảnh báo rủi ro cao", "danger"

    # Build deterministic CFO Red-Flag Alerts
    alerts: list[dict[str, Any]] = []
    if open_variances:
        v0 = open_variances[0]
        alerts.append(
            {
                "severity": "critical" if str(v0.get("severity", "")).upper() == "CRITICAL" else "warning",
                "title": f"Vượt ngân sách · {v0.get('department') or 'Phòng ban'}",
                "metric": f"+{_fmt_vnd_compact(_num(v0.get('variance_vnd')))} vượt trần",
                "detail": f"Chứng từ {v0.get('ref_code') or 'N/A'} đề xuất {_fmt_vnd_compact(_num(v0.get('requested_vnd')))} trên hạn mức {_fmt_vnd_compact(_num(v0.get('cap_at_event_vnd')))} (trạng thái OPEN).",
                "ref_code": str(v0.get("ref_code") or ""),
            }
        )
    if closed_sfa_rev > 0 and sfa_cash_ratio_pct < 65.0:
        alerts.append(
            {
                "severity": "warning",
                "title": f"Độ trễ thu hồi công nợ B2B ({latest_closed_ym})",
                "metric": f"Thực thu {sfa_cash_ratio_pct:.1f}%",
                "detail": (
                    f"Doanh thu thuần SFA {_fmt_vnd_compact(closed_sfa_rev)} vs thực thu {_fmt_vnd_compact(closed_sfa_cash)} "
                    f"(chênh lệch AR {_fmt_vnd_compact(sfa_ar_gap_vnd)}; đầu {cur_ym} đã thu hồi thêm {_fmt_vnd_compact(cur_sfa.get('collected_cash_vnd', 0.0))})."
                ),
            }
        )
    if tf_rev > 0 and (tf_take_rate_pct >= 22.0 or tf_unsynced > 0):
        alerts.append(
            {
                "severity": "warning",
                "title": "Biên phí sàn TikTok & đối soát Ebiz/MISA",
                "metric": f"Phí & thuế {tf_take_rate_pct:.1f}%",
                "detail": (
                    f"Tiền về ví {_fmt_vnd_compact(tf_settle)} / doanh thu {_fmt_vnd_compact(tf_rev)} "
                    f"(thực về {tf_settle_ratio_pct:.1f}%); {tf_unsynced:,} dòng ở trạng thái skipped cần rà soát hạch toán."
                ).replace(",", "."),
            }
        )
    if ap_overdue_count > 0 or ap_due_7d_count > 0:
        alerts.append(
            {
                "severity": "critical" if ap_overdue_count > 0 else "info",
                "title": "Công nợ phải trả (AP) sắp đến hạn",
                "metric": _fmt_vnd_compact(ap_overdue_vnd + ap_due_7d_vnd),
                "detail": (
                    f"{ap_overdue_count} phiếu quá hạn · {ap_due_7d_count} phiếu đến hạn trong 7 ngày "
                    f"(tổng AP chờ duyệt/thanh toán {_fmt_vnd_compact(pending_ap_total)})."
                ),
            }
        )

    recommendations = [
        (
            f"Xử lý ngay {len(open_variances)} cảnh báo vượt ngân sách đang OPEN "
            f"(ưu tiên phiếu {open_variances[0].get('ref_code')}) và rà soát {len(draft_plans)} kế hoạch DRAFT ({_fmt_vnd_compact(draft_cap_total)})."
            if open_variances
            else f"Duyệt dứt điểm {len(draft_plans)} kế hoạch ngân sách DRAFT ({_fmt_vnd_compact(draft_cap_total)}) để kiểm soát chi tiêu theo trần ngay từ đầu kỳ."
        ),
        (
            f"Đẩy nhanh thu hồi công nợ phải thu B2B (SFA {latest_closed_ym} chênh AR {_fmt_vnd_compact(sfa_ar_gap_vnd)}) "
            f"và đối chiếu tiền về thực tế trong {cur_ym} theo từng đại lý trọng điểm."
            if closed_sfa_rev > 0
            else "Thiết lập lịch đối soát công nợ phải thu B2B hàng tuần giữa SFA và sổ quỹ."
        ),
        (
            f"Tối ưu cơ cấu phí sàn TikTok (đang chiếm {tf_take_rate_pct:.1f}% doanh thu) và rà soát "
            f"{tf_unsynced:,} dòng skipped để đảm bảo hạch toán Ebiz/MISA khớp 100%.".replace(",", ".")
            if tf_rev > 0
            else "Duy trì lịch chốt sổ tồn quỹ 3 pháp nhân (PIC, TH, DMC) định kỳ hàng tuần."
        ),
    ]

    audit_card = {
        "kind": "finance_audit_card",
        "title": "Đánh giá Sức khỏe Tài chính & Kế toán",
        "as_of_date": snapshot_date or today_vn.isoformat(),
        "overall_score": overall_score,
        "grade": grade,
        "status_label": status_label,
        "status_tone": status_tone,
        "total_cash_vnd": round(total_cash),
        "total_cash_formatted": _fmt_vnd_compact(total_cash),
        "approved_budget_cap_formatted": _fmt_vnd_compact(approved_cap_total),
        "budget_utilization_pct": budget_util_pct,
        "pending_ap_formatted": _fmt_vnd_compact(pending_ap_total),
        "open_variance_count": len(open_variances),
        "pillars": [
            {
                "id": "liquidity",
                "label": "Thanh khoản & Tồn quỹ",
                "score": liq_score,
                "metric": _fmt_vnd_compact(total_cash),
                "summary": f"{len(cash_by_entity)} pháp nhân · Chốt sổ {snapshot_date or today_vn.isoformat()}",
            },
            {
                "id": "cash_conversion",
                "label": "Thu hồi dòng tiền & Sàn",
                "score": conv_score,
                "metric": f"SFA {sfa_cash_ratio_pct:.0f}% · TikTok {tf_settle_ratio_pct:.0f}%",
                "summary": f"SFA {latest_closed_ym}: {_fmt_vnd_compact(closed_sfa_cash)} / {_fmt_vnd_compact(closed_sfa_rev)}",
            },
            {
                "id": "budget_control",
                "label": "Kỷ luật Ngân sách",
                "score": bgt_score,
                "metric": f"{budget_util_pct:.1f}% trần duyệt",
                "summary": f"{len(open_variances)} sai lệch OPEN · {len(draft_plans)} kế hoạch DRAFT ({_fmt_vnd_compact(draft_cap_total)})",
            },
            {
                "id": "accounting_controls",
                "label": "Công nợ AP & Hạch toán",
                "score": ctrl_score,
                "metric": f"AP {_fmt_vnd_compact(pending_ap_total)}",
                "summary": f"Ebiz khớp {tf_sync_rate_pct:.1f}% · {ap_due_7d_count} phiếu đến hạn ≤ 7 ngày",
            },
        ],
        "cash_by_entity": cash_by_entity,
        "alerts": alerts[:4],
        "recommendations": recommendations,
    }

    return {
        "audit_card": audit_card,
        "treasury": {
            "snapshot_date": snapshot_date,
            "total_cash_vnd": round(total_cash),
            "by_entity": cash_by_entity,
        },
        "revenue_vs_cash": {
            "latest_closed_month": latest_closed_ym,
            "current_month": cur_ym,
            "closed_sfa_recognized_vnd": round(closed_sfa_rev),
            "closed_sfa_collected_vnd": round(closed_sfa_cash),
            "closed_sfa_cash_ratio_pct": sfa_cash_ratio_pct,
            "closed_sfa_ar_gap_vnd": round(sfa_ar_gap_vnd),
            "current_month_sfa_recognized_vnd": round(cur_sfa.get("revenue_vnd", 0.0)),
            "current_month_sfa_collected_vnd": round(cur_sfa.get("collected_cash_vnd", 0.0)),
            "closed_oms_revenue_vnd": round(closed_oms_rev),
            "closed_oms_cash_vnd": round(closed_oms_cash),
            "closed_oms_cash_ratio_pct": oms_cash_ratio_pct,
            "current_month_oms_revenue_vnd": round(cur_oms.get("revenue_vnd", 0.0)),
            "current_month_oms_cash_vnd": round(cur_oms.get("collected_cash_vnd", 0.0)),
        },
        "budget_governance": {
            "approved_plans_count": len(approved_plans),
            "approved_cap_total_vnd": round(approved_cap_total),
            "approved_actual_total_vnd": round(approved_actual_total),
            "approved_committed_total_vnd": round(approved_committed_total),
            "budget_utilization_pct": budget_util_pct,
            "draft_plans_count": len(draft_plans),
            "draft_cap_total_vnd": round(draft_cap_total),
            "plans": budgets,
            "envelopes": envelopes,
            "open_variances": open_variances,
        },
        "ap_and_expenses": {
            "pending_ap_total_vnd": round(pending_ap_total),
            "paid_total_vnd": round(paid_total),
            "overdue_count": ap_overdue_count,
            "overdue_vnd": round(ap_overdue_vnd),
            "due_within_7d_count": ap_due_7d_count,
            "due_within_7d_vnd": round(ap_due_7d_vnd),
            "due_8_30d_vnd": round(ap_due_30d_vnd),
            "over_budget_count": len(over_budget_expenses),
            "near_limit_count": len(near_limit_expenses),
            "unplanned_count": len(unplanned_expenses),
            "items": expenses_detail[:15],
        },
        "tiktok_platform_economics": {
            "total_rows": tf_total_rows,
            "gross_revenue_vnd": round(tf_rev),
            "settlement_vnd": round(tf_settle),
            "fee_tax_deducted_vnd": round(tf_fee_abs),
            "effective_take_rate_pct": tf_take_rate_pct,
            "net_settlement_ratio_pct": tf_settle_ratio_pct,
            "ebiz_synced_rows": tf_synced,
            "ebiz_skipped_rows": tf_unsynced,
            "ebiz_sync_rate_pct": tf_sync_rate_pct,
        },
        "sfa_returns_90d": {
            "return_count": sfa_return_count,
            "total_return_vnd": round(sfa_return_vnd),
        },
    }


def format_finance_audit_snapshot(audit: dict[str, Any]) -> str:
    """Format crisp, auditable CFO financial numbers for injection into Prototype-2 / Prototype-5 context."""
    if not audit or not audit.get("audit_card"):
        return ""

    card = audit["audit_card"]
    treasury = audit.get("treasury") or {}
    rev_cash = audit.get("revenue_vs_cash") or {}
    bgt = audit.get("budget_governance") or {}
    ap = audit.get("ap_and_expenses") or {}
    tk = audit.get("tiktok_platform_economics") or {}

    lines = [
        "=== BỘ DỮ LIỆU KIỂM TOÁN & ĐÁNH GIÁ TÀI CHÍNH KẾ TOÁN CHUYÊN SÂU (LIVE 4 DB) ===",
        f"- Điểm sức khỏe tài chính tổng hợp (hệ thống tự tính từ dữ liệu thật): {card['overall_score']}/100 (Hạng {card['grade']} — {card['status_label']}).",
        f"- Tổng tồn quỹ tiền mặt chốt sổ ({treasury.get('snapshot_date') or 'mới nhất'}): {_fmt_vnd_compact(_num(treasury.get('total_cash_vnd')))}:",
    ]
    for ent in treasury.get("by_entity") or []:
        acct_str = ", ".join(
            f"{a['account_label']}: {_fmt_vnd_compact(_num(a['balance_vnd']))}"
            for a in (ent.get("accounts") or [])
        )
        lines.append(
            f"  * {ent['label']}: {ent['balance_formatted']} ({ent['share_pct']}%) [{acct_str}]"
        )

    lines.extend(
        [
            f"- Đối soát Doanh thu ghi nhận (Accrual) vs Tiền thực thu (Cash) — Tháng hoàn tất {rev_cash.get('latest_closed_month')}:",
            f"  * SFA (B2B): Doanh thu thuần {_fmt_vnd_compact(_num(rev_cash.get('closed_sfa_recognized_vnd')))} | Thực thu {_fmt_vnd_compact(_num(rev_cash.get('closed_sfa_collected_vnd')))} ({rev_cash.get('closed_sfa_cash_ratio_pct')}%) | Chênh lệch AR {_fmt_vnd_compact(_num(rev_cash.get('closed_sfa_ar_gap_vnd')))}.",
            f"  * OMS (TMĐT): Doanh thu {_fmt_vnd_compact(_num(rev_cash.get('closed_oms_revenue_vnd')))} | Tiền về {_fmt_vnd_compact(_num(rev_cash.get('closed_oms_cash_vnd')))} ({rev_cash.get('closed_oms_cash_ratio_pct')}%).",
            f"  * Tháng hiện tại ({rev_cash.get('current_month')} đang chạy): SFA doanh thu ghi nhận {_fmt_vnd_compact(_num(rev_cash.get('current_month_sfa_recognized_vnd')))} vs tiền thực thu {_fmt_vnd_compact(_num(rev_cash.get('current_month_sfa_collected_vnd')))} (tiền thu hồi công nợ AR các kỳ trước đổ về — TUYỆT ĐỐI không nhầm là doanh thu tháng {rev_cash.get('current_month')}); OMS doanh thu {_fmt_vnd_compact(_num(rev_cash.get('current_month_oms_revenue_vnd')))} vs tiền về {_fmt_vnd_compact(_num(rev_cash.get('current_month_oms_cash_vnd')))}.",
            "- Ngân sách & Kiểm soát chi phí (Office Budget):",
            f"  * Kế hoạch APPROVED ({bgt.get('approved_plans_count')}): Tổng trần {_fmt_vnd_compact(_num(bgt.get('approved_cap_total_vnd')))} | Thực chi {_fmt_vnd_compact(_num(bgt.get('approved_actual_total_vnd')))} | Cam kết {_fmt_vnd_compact(_num(bgt.get('approved_committed_total_vnd')))} (dùng {bgt.get('budget_utilization_pct')}%).",
            f"  * Kế hoạch DRAFT chờ duyệt ({bgt.get('draft_plans_count')}): Tổng trần {_fmt_vnd_compact(_num(bgt.get('draft_cap_total_vnd')))}.",
        ]
    )
    for p in (bgt.get("plans") or [])[:6]:
        lines.append(
            f"    - {p.get('plan_code')} ({p.get('department')}, {p.get('status')}): trần {_fmt_vnd_compact(_num(p.get('approved_cap_vnd')))}, thực chi {_fmt_vnd_compact(_num(p.get('actual_vnd')))}, cam kết {_fmt_vnd_compact(_num(p.get('committed_vnd')))}."
        )
    for env in (bgt.get("envelopes") or [])[:6]:
        if _num(env.get("actual_vnd")) + _num(env.get("committed_vnd")) > 0 or str(env.get("status", "")).upper() == "ACTIVE":
            lines.append(
                f"    - Phong bì {env.get('envelope_code')} ({env.get('title')}, {env.get('company_id')}): trần {_fmt_vnd_compact(_num(env.get('approved_cap_vnd')))}, thực chi {_fmt_vnd_compact(_num(env.get('actual_vnd')))}, cam kết {_fmt_vnd_compact(_num(env.get('committed_vnd')))}."
            )

    open_vars = bgt.get("open_variances") or []
    lines.append(f"- Cảnh báo sai lệch ngân sách đang OPEN ({len(open_vars)}):")
    for v in open_vars[:5]:
        lines.append(
            f"  * {v.get('ref_code')} ({v.get('department')}, {v.get('severity')}): {v.get('variance_type')} · đề xuất {_fmt_vnd_compact(_num(v.get('requested_vnd')))} trên hạn mức {_fmt_vnd_compact(_num(v.get('cap_at_event_vnd')))} → vượt {_fmt_vnd_compact(_num(v.get('variance_vnd')))}."
        )

    lines.extend(
        [
            f"- Công nợ Phải trả (AP) & Chứng từ chi phí: Tổng AP chờ duyệt/thanh toán {_fmt_vnd_compact(_num(ap.get('pending_ap_total_vnd')))} (Quá hạn: {ap.get('overdue_count')} phiếu; Đến hạn ≤ 7 ngày: {ap.get('due_within_7d_count')} phiếu = {_fmt_vnd_compact(_num(ap.get('due_within_7d_vnd')))}); Đã thanh toán {_fmt_vnd_compact(_num(ap.get('paid_total_vnd')))}; Phiếu OVER_BUDGET: {ap.get('over_budget_count')}, NEAR_LIMIT: {ap.get('near_limit_count')}, ngoài kế hoạch (unplanned): {ap.get('unplanned_count')}.",
        ]
    )
    for ex in (ap.get("items") or [])[:6]:
        lines.append(
            f"  * {ex.get('approval_code') or 'N/A'} | {ex.get('purpose')} ({ex.get('department_name')}, {ex.get('company_id')}): {_fmt_vnd_compact(_num(ex.get('total_amount_vnd')))} | {ex.get('status')} | {ex.get('budget_status')} | hạn TT {ex.get('payment_due_date') or 'N/A'}."
        )

    if _num(tk.get("gross_revenue_vnd")) > 0:
        lines.append(
            f"- Kinh tế đơn vị TikTok Shop (`tiktok_finance`, {tk.get('total_rows')} giao dịch): "
            f"Doanh thu gộp {_fmt_vnd_compact(_num(tk.get('gross_revenue_vnd')))} | "
            f"Tiền về ví {_fmt_vnd_compact(_num(tk.get('settlement_vnd')))} ({tk.get('net_settlement_ratio_pct')}%) | "
            f"Phí sàn & thuế khấu trừ {_fmt_vnd_compact(_num(tk.get('fee_tax_deducted_vnd')))} (take-rate {tk.get('effective_take_rate_pct')}%) | "
            f"Đồng bộ Ebiz/MISA: {tk.get('ebiz_synced_rows')} success ({tk.get('ebiz_sync_rate_pct')}%) vs {tk.get('ebiz_skipped_rows')} skipped."
        )
    lines.append(
        "- LƯU Ý CHỐNG BỊA SỐ: Chỉ ghi nhận đúng các tài khoản ngân hàng & kế hoạch hiện có trong dữ liệu trên "
        "(Vietcombank PIC/TH, ACB PIC, Quỹ hợp nhất DMC). Nếu người dùng hỏi ngân hàng, sắc thuế hoặc chỉ tiêu chưa có trên hệ thống, phải báo thẳng là chưa có dữ liệu hạch toán trên hệ thống."
    )
    return "\n".join(lines)
