from __future__ import annotations

import asyncio
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger
from app.services.llm.base import ChatMessageInput
from app.services.tools.enterprise_tools import CREATIVE_WRITING_CUES

logger = get_logger("core_ai.tools.executive_suite")

_OFFICE_APR_RE = re.compile(r"\b(APR-[A-Z0-9]{2,6}-\d{6}-\d{4,6})\b", re.IGNORECASE)

_EXPENSE_ACTION_CUES: tuple[str, ...] = (
    "duyệt phiếu",
    "duyet phieu",
    "duyệt chi",
    "duyet chi",
    "phê duyệt chi",
    "phe duyet chi",
    "phiếu chờ duyệt",
    "phieu cho duyet",
    "phiếu chi chờ duyệt",
    "phieu chi cho duyet",
    "phiếu đang chờ duyệt",
    "phieu dang cho duyet",
    "phiếu chi đang chờ duyệt",
    "phieu chi dang cho duyet",
    "phiếu cần duyệt",
    "phieu can duyet",
    "phiếu chi cần duyệt",
    "phieu chi can duyet",
    "đề xuất chi chờ duyệt",
    "de xuat chi cho duyet",
    "đề xuất chi đang chờ duyệt",
    "de xuat chi dang cho duyet",
    "khoản chi chờ duyệt",
    "khoản chi đang chờ duyệt",
    "đơn chi chờ duyệt",
    "don chi cho duyet",
    "nên duyệt phiếu",
    "nen duyet phieu",
    "có nên duyệt",
    "co nen duyet",
    "từ chối phiếu",
    "tu choi phieu",
    "duyệt nhanh phiếu",
    "duyet nhanh phieu",
    "phiếu vượt ngân sách",
    "phieu vuot ngan sach",
    "rà soát phiếu chi",
    "ra soat phieu chi",
    "xem và tư vấn giúp sếp các phiếu chi",
    "xem các phiếu chi đang chờ",
)

_DELEGATION_CUES: tuple[str, ...] = (
    "giao việc",
    "giao viec",
    "giao team",
    "giao phòng",
    "giao phong",
    "giao bộ phận",
    "giao bo phan",
    "giao cho",
    "nhắc team",
    "nhac team",
    "nhắc phòng",
    "nhac phong",
    "nhắc bộ phận",
    "nhac bo phan",
    "nhắc chị",
    "nhac chi",
    "nhắc anh",
    "nhac anh",
    "chỉ đạo",
    "chi dao",
    "gửi chỉ đạo",
    "gui chi dao",
    "soạn chỉ đạo",
    "soan chi dao",
    "soạn sẵn chỉ đạo",
    "gửi tin nhắn nhắc",
    "gui tin nhan nhac",
    "nhắn phòng",
    "nhan phong",
    "nhắn team",
    "nhan team",
    "yêu cầu phòng",
    "yeu cau phong",
    "yêu cầu team",
    "yeu cau team",
    "tạo giao việc",
    "tao giao viec",
    "tạo việc cho",
    "tao viec cho",
)

_CHAT_CHANNEL_CUES: tuple[str, ...] = (
    "tin nhắn",
    "tin nhan",
    "nhắn phòng",
    "nhan phong",
    "nhắn team",
    "nhan team",
    "nhắn chị",
    "nhan chi",
    "nhắn anh",
    "nhan anh",
    "gửi tin",
    "gui tin",
    "nhắc nhẹ",
    "nhac nhe",
)

_DECISION_MATRIX_CUES: tuple[str, ...] = (
    "kịch bản",
    "kich ban",
    "what-if",
    "what if",
    "mô phỏng",
    "mo phong",
    "stress-test",
    "stress test",
    "phản biện",
    "phan bien",
    "ma trận quyết định",
    "ma tran quyet dinh",
    "decision matrix",
    "đánh đổi",
    "danh doi",
    "trade-off",
    "tradeoff",
    "so sánh phương án",
    "so sanh phuong an",
    "so sánh 2 phương án",
    "so sanh 2 phuong an",
    "so sánh các phương án",
    "nên chọn phương án",
    "nen chon phuong an",
    "có nên giảm giá",
    "co nen giam gia",
    "có nên tăng ngân sách",
    "co nen tang ngan sach",
    "có nên mở",
    "co nen mo",
    "có nên đầu tư",
    "co nen dau tu",
    "có nên thuê",
    "co nen thue",
    "nếu picare",
    "neu picare",
    "nếu giảm giá",
    "neu giam gia",
    "nếu tăng ngân sách",
    "neu tang ngan sach",
    "nếu siết",
    "neu siet",
    "cân nhắc tăng",
    "can nhac tang",
    "cân nhắc mở",
    "can nhac mo",
    "cân nhắc giảm",
    "can nhac giam",
    "bẫy dòng tiền",
    "bay dong tien",
    "rủi ro nếu",
    "rui ro neu",
    "đối đầu watsons",
    "đối đầu hasaki",
    "đấu với watsons",
    "đấu với hasaki",
    "nên xả",
    "nen xa",
    "có nên xả",
    "co nen xa",
    "xả cận date",
    "xa can date",
    "tăng tồn",
    "tang ton",
    "giữ tồn",
    "giu ton",
    "phân bổ tồn",
    "phan bo ton",
    "nên ưu tiên b2b hay",
    "nen uu tien b2b hay",
    "nên chọn xả qua",
    "nen chon xa qua",
)

_DEPARTMENT_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Phòng Tài Chính", ("tài chính", "tai chinh", "kế toán", "ke toan", "finance")),
    ("Phòng kinh doanh", ("kinh doanh", "sales", "b2b", "công nợ đại lý", "team bán hàng")),
    ("Phòng Supply Chain", ("supply chain", "chuỗi cung ứng", "chuoi cung ung", "đặt hàng po", "thu mua")),
    ("Phòng Logistics", ("logistics", "logistic", "vận chuyển", "van chuyen", "giao nhận")),
    ("Phòng Kho", ("phòng kho", "phong kho", "team kho", "bộ phận kho", "bo phan kho", "thủ kho", "chuyển kho", "điều chuyển kho", "reservation", "wms")),
    ("Phòng IT", ("phòng it", "phong it", "team it", "kỹ thuật it", "hệ thống it")),
    ("Phòng Marketing", ("marketing", "mkt", "livestream", "quảng cáo", "ads", "ecom", "tiktok")),
    ("Phòng Nhân Sự", ("nhân sự", "nhan su", "hr", "tuyển dụng", "phúc lợi")),
    ("Phòng Admin", ("admin", "hành chính", "hanh chinh")),
)

_HIDDEN_BLOCK_PREFIXES: tuple[str, ...] = (
    "```picare_decision_matrix",
    "```picare_executive_delegation",
)

_BLOCK_RE = re.compile(
    r"```(picare_decision_matrix|picare_executive_delegation)\s*\n?(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


@dataclass(frozen=True)
class ExecutiveIntent:
    eligible: bool = False
    wants_expense_action: bool = False
    wants_delegation: bool = False
    wants_decision_matrix: bool = False
    expense_codes: tuple[str, ...] = ()
    delegation_channel: Literal["task", "chat_message"] = "task"
    department_hint: str | None = None

    @property
    def has_any(self) -> bool:
        return self.eligible and (
            self.wants_expense_action or self.wants_delegation or self.wants_decision_matrix
        )


@dataclass
class ExecutiveContextData:
    expense_action_cards: list[dict[str, Any]] = field(default_factory=list)
    directory_members: list[dict[str, Any]] = field(default_factory=list)
    departments: list[str] = field(default_factory=list)
    snapshot_text: str = ""


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", raw).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def _fmt_vnd(amount: Any) -> str:
    try:
        val = round(float(amount or 0))
    except (TypeError, ValueError):
        val = 0
    return f"{val:,}".replace(",", ".") + " ₫"


def is_executive_p5_turn(bot_id: str, effective_role: CanonicalRole) -> bool:
    """Strictly gate exclusive executive features (#2 & #3) to Prototype-5 + CEO role ONLY."""
    return bot_id == "prototype-5" and effective_role == "ceo"


def detect_executive_intent(
    message: str,
    prior_history: list[ChatMessageInput] | None = None,
    *,
    bot_id: str,
    effective_role: CanonicalRole,
) -> ExecutiveIntent:
    """Detect whether this Prototype-5 CEO turn should activate Executive Actions or Decision Matrix."""
    if not is_executive_p5_turn(bot_id, effective_role):
        return ExecutiveIntent(eligible=False)

    raw_text = (message or "").strip()
    lowered = " ".join(raw_text.lower().split())
    if not lowered:
        return ExecutiveIntent(eligible=True)

    # Pure greetings, self-intro, or creative writing (speeches/YEP) NEVER fire executive cards
    if any(
        intro in lowered
        for intro in (
            "bạn là ai",
            "em là ai",
            "giới thiệu bản thân",
            "làm được gì",
            "giúp được gì",
        )
    ):
        return ExecutiveIntent(eligible=True)

    has_creative_cue = any(c in lowered for c in CREATIVE_WRITING_CUES)
    if has_creative_cue and not any(
        k in lowered for k in ("kịch bản kinh doanh", "phản biện", "chỉ đạo", "giao phòng", "giao team")
    ):
        return ExecutiveIntent(eligible=True)

    # 1. Feature #2A: 1-Tap Expense Approval Review
    expense_codes = tuple(dict.fromkeys(m.upper() for m in _OFFICE_APR_RE.findall(raw_text)))
    wants_expense_action = bool(
        any(cue in lowered for cue in _EXPENSE_ACTION_CUES)
        or (
            expense_codes
            and any(
                k in lowered
                for k in (
                    "duyệt",
                    "duyet",
                    "từ chối",
                    "tu choi",
                    "xem",
                    "kiểm tra",
                    "kiem tra",
                    "tư vấn",
                    "tu van",
                    "xử lý",
                    "xu ly",
                    "nên",
                )
            )
        )
    )

    # 2. Feature #2B: 1-Tap Executive Delegation
    # Avoid false triggers on meta/passive questions like "quy trình giao việc" or "bảng biểu"
    wants_delegation = any(cue in lowered for cue in _DELEGATION_CUES) and not any(
        passive in lowered for passive in ("quy trình giao việc", "mẫu giao việc")
    )
    delegation_channel: Literal["task", "chat_message"] = (
        "chat_message" if any(c in lowered for c in _CHAT_CHANNEL_CUES) else "task"
    )

    dept_hint: str | None = None
    for dept_label, cues in _DEPARTMENT_HINTS:
        if any(c in lowered for c in cues):
            dept_hint = dept_label
            break

    # 3. Feature #3: Decision Matrix / What-If 3-Scenario Simulation / Devil's Advocate
    wants_decision_matrix = any(cue in lowered for cue in _DECISION_MATRIX_CUES)
    # Also detect "có nên ... không" paired with a business decision noun (never simple HR/policy Qs)
    if (
        not wants_decision_matrix
        and not wants_expense_action
        and ("có nên" in lowered or "co nen" in lowered)
        and any(
            biz in lowered
            for biz in (
                "giảm giá",
                "khuyến mãi",
                "ngân sách",
                "quảng cáo",
                "mở kho",
                "thuê kho",
                "3pl",
                "công nợ",
                "hạn mức",
                "tuyển thêm",
                "đầu tư",
                "chiết khấu",
                "mở rộng",
                "cắt giảm",
                "đối thủ",
                "watsons",
                "hasaki",
                "shopee",
                "tiktok",
            )
        )
    ):
        wants_decision_matrix = True

    # Follow-up in a strategic thread explicitly asking for counter-arguments / scenarios
    if not wants_decision_matrix and prior_history:
        recent_user = " ".join(m.content.lower() for m in prior_history[-3:] if m.role == "user")
        if any(k in lowered for k in ("phản biện thêm", "mô phỏng 3 kịch bản", "stress-test")) and recent_user:
            wants_decision_matrix = True

    return ExecutiveIntent(
        eligible=True,
        wants_expense_action=wants_expense_action,
        wants_delegation=wants_delegation,
        wants_decision_matrix=wants_decision_matrix,
        expense_codes=expense_codes,
        delegation_channel=delegation_channel,
        department_hint=dept_hint,
    )


def _compute_expense_recommendation(
    *,
    raw_status: str,
    budget_status: str,
    amount_vnd: float,
    dept_util_pct: float | None,
) -> tuple[str, str, str]:
    status_u = raw_status.upper()
    b_status = budget_status.upper()
    if status_u in {"APPROVED", "PAID", "REJECTED", "CANCELLED"}:
        return (
            "ALREADY_SETTLED",
            "Đã hoàn tất xử lý",
            f"Phiếu hiện ở trạng thái {status_u}, không cần thao tác phê duyệt thêm.",
        )
    if b_status == "OVER_BUDGET":
        return (
            "RECOMMEND_REJECT",
            "Cảnh báo vượt ngân sách",
            "Khoản chi vượt hạn mức ngân sách đã duyệt; nên yêu cầu giải trình bổ sung hoặc từ chối.",
        )
    if b_status == "NEAR_LIMIT" or (dept_util_pct is not None and dept_util_pct >= 80.0):
        util_note = (
            f" (đã dùng ~{dept_util_pct:.0f}% hạn mức)" if dept_util_pct is not None else ""
        )
        return (
            "NEED_REVIEW",
            "Cần cân nhắc · Sát trần ngân sách",
            f"Ngân sách bộ phận đã sát trần{util_note}; chỉ nên duyệt nếu cấp thiết cho vận hành.",
        )
    if amount_vnd >= 20_000_000:
        return (
            "NEED_REVIEW",
            "Cần rà soát giá trị lớn",
            "Giá trị chi trên 20 triệu VNĐ; nên đối chiếu báo giá/chứng từ đính kèm trước khi duyệt.",
        )
    return (
        "RECOMMEND_APPROVE",
        "Khuyến nghị duyệt",
        "Nằm trong hạn mức ngân sách được duyệt và có thông tin đề xuất rõ ràng.",
    )


async def fetch_executive_context(
    intent: ExecutiveIntent,
    *,
    dbs: ExternalDbRegistry | None,
) -> ExecutiveContextData:
    """Fetch read-only Picare Office expenses, budgets, and HR directory for Prototype-5 CEO turns."""
    ctx = ExecutiveContextData()
    if not intent.has_any or dbs is None or not dbs.is_configured("office"):
        return ctx

    tasks: dict[str, Any] = {}
    if intent.wants_expense_action:
        if intent.expense_codes:
            tasks["expenses"] = dbs.query_rows(
                "office",
                """
                SELECT e.expense_id, e.approval_id, a.approval_code, a.form_type,
                       e.purpose, e.total_amount, e.currency, e.status, e.budget_status,
                       e.over_budget_amount, e.over_budget_reason,
                       e.vendor_name, e.brand_code, e.payment_due_date, e.created_at,
                       d.department_name, m.full_name AS requester_name,
                       bp.plan_code AS linked_plan_code,
                       ROUND(COALESCE(bp.approved_cap, 0)::numeric, 0) AS linked_cap_vnd,
                       ROUND(COALESCE(bp.committed_amount, 0)::numeric, 0) AS linked_committed_vnd,
                       ROUND(COALESCE(bp.actual_amount, 0)::numeric, 0) AS linked_actual_vnd
                FROM expense_requests e
                LEFT JOIN approvals a ON a.approval_id = e.approval_id
                LEFT JOIN departments d ON d.department_id = e.department_id
                LEFT JOIN members m ON m.member_id = e.requester_member_id
                LEFT JOIN budget_plans bp ON bp.plan_id = e.budget_plan_id
                WHERE UPPER(COALESCE(a.approval_code, '')) = ANY(:codes)
                ORDER BY e.id DESC
                LIMIT 4
                """,
                {"codes": list(intent.expense_codes)},
            )
        else:
            tasks["expenses"] = dbs.query_rows(
                "office",
                """
                SELECT e.expense_id, e.approval_id, a.approval_code, a.form_type,
                       e.purpose, e.total_amount, e.currency, e.status, e.budget_status,
                       e.over_budget_amount, e.over_budget_reason,
                       e.vendor_name, e.brand_code, e.payment_due_date, e.created_at,
                       d.department_name, m.full_name AS requester_name,
                       bp.plan_code AS linked_plan_code,
                       ROUND(COALESCE(bp.approved_cap, 0)::numeric, 0) AS linked_cap_vnd,
                       ROUND(COALESCE(bp.committed_amount, 0)::numeric, 0) AS linked_committed_vnd,
                       ROUND(COALESCE(bp.actual_amount, 0)::numeric, 0) AS linked_actual_vnd
                FROM expense_requests e
                LEFT JOIN approvals a ON a.approval_id = e.approval_id
                LEFT JOIN departments d ON d.department_id = e.department_id
                LEFT JOIN members m ON m.member_id = e.requester_member_id
                LEFT JOIN budget_plans bp ON bp.plan_id = e.budget_plan_id
                WHERE e.status = 'PENDING'
                ORDER BY
                    CASE e.budget_status
                        WHEN 'OVER_BUDGET' THEN 1
                        WHEN 'NEAR_LIMIT' THEN 2
                        ELSE 3
                    END,
                    e.total_amount DESC NULLS LAST,
                    e.id DESC
                LIMIT 4
                """,
            )
        tasks["budgets"] = dbs.query_rows(
            "office",
            """
            SELECT plan_code, department_name_snapshot AS department,
                   ROUND(COALESCE(approved_cap, 0)::numeric, 0) AS approved_cap_vnd,
                   ROUND(COALESCE(committed_amount, 0)::numeric, 0) AS committed_vnd,
                   ROUND(COALESCE(actual_amount, 0)::numeric, 0) AS actual_vnd
            FROM budget_plans
            WHERE deleted_at IS NULL
            ORDER BY fiscal_year DESC, COALESCE(fiscal_month, 0) DESC, id DESC
            LIMIT 12
            """,
        )

    if intent.wants_delegation:
        tasks["members"] = dbs.query_rows(
            "office",
            """
            SELECT m.member_id, m.full_name, m.position, d.department_name
            FROM members m
            LEFT JOIN departments d ON d.department_id = m.department_id
            WHERE COALESCE(m.status::text, 'ACTIVE') NOT IN ('INACTIVE', 'RESIGNED', 'TERMINATED')
            ORDER BY
                CASE
                    WHEN LOWER(COALESCE(m.position, '')) ~ '(trưởng|giám đốc|lead|manager|quản lý)'
                    THEN 0
                    ELSE 1
                END,
                d.department_name ASC NULLS LAST,
                m.full_name ASC
            LIMIT 35
            """,
        )
        tasks["departments"] = dbs.query_rows(
            "office",
            """
            SELECT department_name, COALESCE(count, 0) AS member_count
            FROM departments
            ORDER BY member_count DESC, department_name ASC
            LIMIT 20
            """,
        )

    if not tasks:
        return ctx

    keys = list(tasks.keys())
    raw_results = await asyncio.gather(*(tasks[k] for k in keys), return_exceptions=True)
    res_map: dict[str, list[dict[str, Any]]] = {}
    for k, val in zip(keys, raw_results, strict=True):
        if isinstance(val, BaseException):
            logger.warning("executive_context_query_failed", key=k, error=str(val))
            res_map[k] = []
        else:
            res_map[k] = list(val)

    snapshot_parts: list[str] = []

    # Build deterministic DB-grounded Expense Approval Action Cards
    if intent.wants_expense_action:
        budgets_by_dept: dict[str, dict[str, Any]] = {}
        for b in res_map.get("budgets", []):
            dept_key = _fold_vn(str(b.get("department") or ""))
            if dept_key and dept_key not in budgets_by_dept:
                budgets_by_dept[dept_key] = b

        expense_rows = res_map.get("expenses", [])
        exp_lines: list[str] = []
        for row in expense_rows:
            approval_id = str(row.get("approval_id") or row.get("expense_id") or "")
            expense_id = str(row.get("expense_id") or approval_id)
            code = str(row.get("approval_code") or f"EXP-{approval_id[:8]}")
            dept_name = str(row.get("department_name") or "Picare Office")
            req_name = str(row.get("requester_name") or "Nhân sự nội bộ")
            purpose = str(row.get("purpose") or "Đề xuất chi phí")
            raw_status = str(row.get("status") or "PENDING").upper()
            budget_status = str(row.get("budget_status") or "WITHIN_BUDGET").upper()
            amount_vnd = float(row.get("total_amount") or 0)

            over_amt = float(row.get("over_budget_amount") or 0)
            over_reason = str(row.get("over_budget_reason") or "").strip()
            linked_code = str(row.get("linked_plan_code") or "").strip()
            linked_cap = float(row.get("linked_cap_vnd") or 0)
            linked_used = float(row.get("linked_committed_vnd") or 0) + float(
                row.get("linked_actual_vnd") or 0
            )
            b_plan = budgets_by_dept.get(_fold_vn(dept_name))
            util_pct: float | None = None
            budget_note = (
                "Vượt hạn mức ngân sách phòng ban"
                if budget_status == "OVER_BUDGET"
                else "Sát ngưỡng trần ngân sách phòng ban"
                if budget_status == "NEAR_LIMIT"
                else "Trong hạn mức ngân sách được duyệt"
            )
            if over_amt > 0:
                budget_note = f"{budget_note} (vượt {_fmt_vnd(over_amt)})"
            if over_reason:
                budget_note = f"{budget_note} · Lý do: {over_reason[:120]}"
            if linked_code and linked_cap > 0 and linked_used > 0:
                util_pct = round((linked_used / linked_cap) * 100.0, 1)
                budget_note = (
                    f"{budget_note} · Kế hoạch {linked_code} "
                    f"(đã dùng {util_pct:.1f}% / {_fmt_vnd(linked_cap)})"
                )
            elif b_plan and budget_status == "WITHIN_BUDGET":
                cap = float(b_plan.get("approved_cap_vnd") or 0)
                used = float(b_plan.get("committed_vnd") or 0) + float(b_plan.get("actual_vnd") or 0)
                if cap > 0 and used > 0:
                    util_pct = round((used / cap) * 100.0, 1)
                    budget_note = (
                        f"{budget_note} · Kế hoạch {b_plan.get('plan_code', '')} "
                        f"(đã dùng {util_pct:.1f}% / {_fmt_vnd(cap)})"
                    )

            rec_code, rec_label, rec_reason = _compute_expense_recommendation(
                raw_status=raw_status,
                budget_status=budget_status,
                amount_vnd=amount_vnd,
                dept_util_pct=util_pct,
            )

            action_status = (
                "pending"
                if raw_status == "PENDING"
                else "approved"
                if raw_status in {"APPROVED", "PAID"}
                else "rejected"
            )

            ctx.expense_action_cards.append(
                {
                    "kind": "executive_action",
                    "action_id": f"exec_exp_{code.lower().replace('-', '_')}",
                    "action_type": "expense_approval",
                    "status": action_status,
                    "approval_id": approval_id,
                    "expense_id": expense_id,
                    "approval_code": code,
                    "title": purpose,
                    "department_name": dept_name,
                    "requester_name": req_name,
                    "vendor_name": str(row.get("vendor_name") or "") or None,
                    "amount_vnd": round(amount_vnd),
                    "amount_formatted": _fmt_vnd(amount_vnd),
                    "expense_status": raw_status,
                    "budget_status": budget_status,
                    "budget_note": budget_note,
                    "recommendation": rec_code,
                    "recommendation_label": rec_label,
                    "recommendation_reason": rec_reason,
                }
            )
            exp_lines.append(
                f"- #{code} | {purpose} | {dept_name} ({req_name}) | {_fmt_vnd(amount_vnd)} | "
                f"Trạng thái: {raw_status} | Ngân sách: {budget_status} ({budget_note}) | "
                f"Khuyến nghị hệ thống: {rec_label}"
            )

        if exp_lines:
            snapshot_parts.append(
                "<picare_executive_pending_expenses>\n"
                "DANH SÁCH PHIẾU ĐỀ XUẤT CHI PHÍ THẬT TRÊN OFFICE (HỆ THỐNG SẼ TỰ GẮN THẺ "
                "DUYỆT 1 CHẠM CHO SẾP NGAY DƯỚI CÂU TRẢ LỜI):\n"
                + "\n".join(exp_lines)
                + "\n</picare_executive_pending_expenses>"
            )
        else:
            snapshot_parts.append(
                "<picare_executive_pending_expenses>\n"
                "Hiện không tìm thấy phiếu đề xuất chi phí chờ duyệt khớp yêu cầu trên Picare Office.\n"
                "</picare_executive_pending_expenses>"
            )

    if intent.wants_delegation:
        members = res_map.get("members", [])
        depts = [str(d.get("department_name") or "") for d in res_map.get("departments", []) if d.get("department_name")]
        ctx.directory_members = members
        ctx.departments = depts

        # Keep concise directory list prioritized by department hint if present
        hint_folded = _fold_vn(intent.department_hint)
        prioritized = sorted(
            members,
            key=lambda m: (
                0 if hint_folded and hint_folded in _fold_vn(str(m.get("department_name") or "")) else 1,
                str(m.get("department_name") or ""),
            ),
        )[:18]
        dir_lines = [
            f"- {m.get('full_name')} | {m.get('position') or 'Thành viên'} | {m.get('department_name') or 'Picare Office'}"
            for m in prioritized
        ]
        dept_csv = ", ".join(depts) if depts else "Ban Giám Đốc, Phòng Tài Chính, Phòng kinh doanh, Phòng Logistics, Phòng Marketing, Phòng Kho"
        snapshot_parts.append(
            "<picare_executive_directory>\n"
            f"CÁC PHÒNG BAN THẬT TRÊN OFFICE: {dept_csv}\n"
            "NHÂN SỰ ĐẦU MỐI THẬT (CHỈ CHỌN ĐÚNG TÊN TRONG DANH SÁCH NÀY HOẶC TÊN PHÒNG BAN, "
            "TUYỆT ĐỐI KHÔNG BỊA TÊN NHÂN VIÊN):\n"
            + ("\n".join(dir_lines) if dir_lines else "- (Chưa tải được danh sách chi tiết)")
            + "\n</picare_executive_directory>"
        )

    ctx.snapshot_text = "\n\n".join(snapshot_parts)
    return ctx


def build_executive_directive(intent: ExecutiveIntent, ctx: ExecutiveContextData) -> str:
    """Build Prototype-5 exclusive directive instructing concise executive prose + hidden structured blocks."""
    if not intent.has_any:
        return ""

    blocks: list[str] = [
        "CHẾ ĐỘ ĐỘC QUYỀN PROTOTYPE-5 (TRỢ LÝ RIÊNG BAN GIÁM ĐỐC — CHỈ SẾP MỚI CÓ):"
    ]

    if intent.wants_expense_action:
        blocks.append(
            "1) DUYỆT CHI 1 CHẠM (`expense_approval`):\n"
            "- Phân tích dứt khoát từng phiếu chi thật trong `<picare_executive_pending_expenses>` "
            "(mã phiếu `#APR-...`, số tiền, phòng ban, trạng thái ngân sách `OVER_BUDGET`/`NEAR_LIMIT`/`WITHIN_BUDGET`).\n"
            "- Chốt rõ khuyến nghị của em: **Nên duyệt**, **Cần kiểm tra bổ sung**, hoặc **Nên từ chối / yêu cầu giải trình**.\n"
            "- Cuối phần này nhắc gọn 1 câu: Sếp có thể bấm **Duyệt phiếu** hoặc **Từ chối** trực tiếp trên thẻ hành động 1 chạm ngay bên dưới."
        )

    if intent.wants_delegation:
        default_ch = intent.delegation_channel
        blocks.append(
            "2) CHỈ ĐẠO & GIAO VIỆC 1 CHẠM (`delegation`):\n"
            "- Tóm tắt ngắn gọn nội dung chỉ đạo cho Sếp trong phần chữ — BẮT BUỘC nêu rõ "
            "phòng ban/đầu mối nhận, đầu việc chính VÀ thời hạn cụ thể đúng như Sếp dặn "
            "(ví dụ: trước trưa mai, trước 17h thứ Sáu) — rồi báo rõ em đã chuẩn bị sẵn "
            "**Thẻ Chỉ Đạo 1 chạm** bên dưới để Sếp rà soát và bấm gửi (không tự gửi khi Sếp chưa xác nhận).\n"
            "- Ở CUỐI CÙNG câu trả lời, BẮT BUỘC kèm đúng 1 khối JSON ẩn theo khuôn mẫu (hệ thống tự tách thành thẻ giao diện, tuyệt đối không giải thích về khối này):\n"
            "```picare_executive_delegation\n"
            '{"items":[{"channel":"'
            + default_ch
            + '","department":"<Tên phòng ban thật trên Office>","assignee_name":"<Tên nhân sự thật trong danh bạ hoặc Trưởng phòng ban>","title":"<Tiêu đề đầu việc ngắn gọn ≤ 70 ký tự>","directive_body":"<Lời chỉ đạo trực tiếp chuẩn phong thái Sếp, 1-3 câu rõ ràng>","due_label":"<VD: Trước 17:00 Thứ Sáu>","priority":"high"}]}\n'
            "```\n"
            "- `channel` chỉ nhận `\"task\"` hoặc `\"chat_message\"`; `priority` chỉ nhận `\"urgent\"`, `\"high\"`, hoặc `\"normal\"`."
        )

    if intent.wants_decision_matrix:
        blocks.append(
            "3) PHẢN BIỆN & MÔ PHỎNG KỊCH BẢN (`decision_matrix` — Stress-Test độc quyền cho Sếp):\n"
            "- Trong phần nội dung chính: phân tích thẳng thắn, sắc sảo dựa trên số liệu thật (nếu có trong snapshot) và bối cảnh ngành dược mỹ phẩm; nêu rõ **3 kịch bản (Thận trọng · Cơ sở · Tích cực)**, so sánh **2–3 phương án**, và phần **Phản biện thẳng thắn (Devil's Advocate)** chỉ ra 2–3 điểm dễ vỡ trận nhất kèm **ngưỡng an toàn cần khóa**.\n"
            "- Ở CUỐI CÙNG câu trả lời, BẮT BUỘC kèm đúng 1 khối JSON ẩn hợp lệ (chỉ dùng dấu nháy kép chuẩn JSON, không viết comment) để hệ thống dựng **Thẻ Ma Trận Quyết Định** tương tác cho Sếp:\n"
            "```picare_decision_matrix\n"
            '{"title":"<Tiêu đề ngắn gọn>","decision_question":"<Câu hỏi quyết định cốt lõi>","executive_verdict":"<Kết luận chốt dứt khoát 1-2 câu>","recommended_option_id":"opt_1","confidence_label":"Cao","scenarios":['
            '{"id":"conservative","label":"Thận trọng","probability_pct":25,"revenue_impact":"<ngắn gọn>","margin_impact":"<ngắn gọn>","cashflow_impact":"<ngắn gọn>","summary":"<1 câu>","key_trigger":"<điều kiện xảy ra>"},'
            '{"id":"base","label":"Cơ sở","probability_pct":55,"revenue_impact":"<ngắn gọn>","margin_impact":"<ngắn gọn>","cashflow_impact":"<ngắn gọn>","summary":"<1 câu>","key_trigger":"<điều kiện xảy ra>"},'
            '{"id":"optimistic","label":"Tích cực","probability_pct":20,"revenue_impact":"<ngắn gọn>","margin_impact":"<ngắn gọn>","cashflow_impact":"<ngắn gọn>","summary":"<1 câu>","key_trigger":"<điều kiện xảy ra>"}],'
            '"options":['
            '{"id":"opt_1","name":"<Phương án 1>","recommended":true,"impact_score":"Cao","risk_level":"Trung bình","payback_horizon":"<VD: 1-2 tháng>","pros":["<ưu điểm 1>","<ưu điểm 2>"],"cons":["<đánh đổi 1>"]},'
            '{"id":"opt_2","name":"<Phương án 2>","recommended":false,"impact_score":"Trung bình","risk_level":"Thấp","payback_horizon":"<VD: 2-4 tuần>","pros":["<ưu điểm 1>"],"cons":["<đánh đổi 1>"]}],'
            '"devils_advocate":['
            '{"title":"<Điểm mù 1>","risk_point":"<Phản biện thẳng thắn vì sao có thể thất bại>","severity":"critical","guardrail":"<Ngưỡng an toàn/điều kiện dừng cần khóa>"},'
            '{"title":"<Điểm mù 2>","risk_point":"<Phản biện thẳng thắn thứ 2>","severity":"high","guardrail":"<Ngưỡng an toàn cần khóa>"}]}\n'
            "```"
        )

    if ctx.snapshot_text:
        blocks.append(ctx.snapshot_text)

    return "\n\n".join(blocks)


class ExecutiveBlockStreamFilter:
    """Streaming state machine that suppresses hidden ` ```picare_* ` JSON blocks
    from visible chat prose while capturing them intact for structured card parsing.

    Guarantees ZERO raw JSON or fence syntax leaks to mobile/web clients during SSE streaming.
    """

    _MAX_PREFIX_HOLD = len("```picare_executive_delegation") + 2

    def __init__(self) -> None:
        self._pending: str = ""
        self._in_hidden_block: bool = False
        self._captured_hidden: list[str] = []
        self._detected_block_kinds: list[str] = []

    @property
    def captured_raw(self) -> str:
        return "".join(self._captured_hidden)

    @property
    def detected_block_kinds(self) -> list[str]:
        return list(self._detected_block_kinds)

    def feed(self, text: str) -> tuple[str, str | None]:
        """Feed incoming visible text delta.

        Returns `(emit_visible_text, newly_started_block_kind)`.
        """
        if not text:
            return "", None

        if self._in_hidden_block:
            self._captured_hidden.append(text)
            # Detect if another hidden block starts later or current closes;
            # keep capturing tail safely since hidden blocks are always at the end.
            return "", None

        buf = self._pending + text
        self._pending = ""

        # Check for complete opening marker
        lower_buf = buf.lower()
        found_idx = -1
        found_kind: str | None = None
        for marker in _HIDDEN_BLOCK_PREFIXES:
            idx = lower_buf.find(marker)
            if idx != -1 and (found_idx == -1 or idx < found_idx):
                found_idx = idx
                found_kind = marker.removeprefix("```")

        if found_idx != -1:
            visible = buf[:found_idx].rstrip()
            hidden_part = buf[found_idx:]
            self._in_hidden_block = True
            self._captured_hidden.append(hidden_part)
            if found_kind and found_kind not in self._detected_block_kinds:
                self._detected_block_kinds.append(found_kind)
            return visible, found_kind

        # Hold back any trailing partial match of "```picare_..." so split tokens never leak
        last_tick = buf.rfind("`")
        if last_tick != -1:
            # Find the start of the contiguous backtick run ending at or containing last_tick
            run_start = last_tick
            while run_start > 0 and buf[run_start - 1] == "`":
                run_start -= 1
            tail = buf[run_start:]
            tail_lower = tail.lower()
            if len(tail) <= self._MAX_PREFIX_HOLD and any(
                marker.startswith(tail_lower) for marker in _HIDDEN_BLOCK_PREFIXES
            ):
                self._pending = tail
                return buf[:run_start], None

        return buf, None

    def flush(self) -> str:
        """Flush remaining safe non-hidden pending text at end-of-stream."""
        if self._in_hidden_block:
            return ""
        rem = self._pending
        self._pending = ""
        return rem


def strip_hidden_executive_blocks(text: str) -> tuple[str, dict[str, list[str]]]:
    """Extract and remove all ` ```picare_* ` fenced JSON blocks from complete text."""
    extracted: dict[str, list[str]] = {
        "picare_decision_matrix": [],
        "picare_executive_delegation": [],
    }
    if not text:
        return "", extracted

    def _collect(match: re.Match[str]) -> str:
        kind = match.group(1).lower()
        body = (match.group(2) or "").strip()
        if kind in extracted and body:
            extracted[kind].append(body)
        return ""

    cleaned = _BLOCK_RE.sub(_collect, text)

    # Handle an unclosed trailing hidden block if stream ended right before final ```
    for marker in _HIDDEN_BLOCK_PREFIXES:
        idx = cleaned.lower().find(marker)
        if idx != -1:
            kind = marker.removeprefix("```")
            body = cleaned[idx + len(marker) :].strip().rstrip("`").strip()
            if body:
                extracted[kind].append(body)
            cleaned = cleaned[:idx]

    return cleaned.strip(), extracted


def _safe_parse_json_obj(raw: str) -> dict[str, Any] | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    # Remove trailing commas before } or ] (common minor LLM JSON quirk)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _normalize_decision_matrix(raw_obj: dict[str, Any]) -> dict[str, Any] | None:
    title = str(raw_obj.get("title") or "").strip()[:140]
    verdict = str(raw_obj.get("executive_verdict") or "").strip()[:480]
    if not title or not verdict:
        return None

    raw_scenarios = raw_obj.get("scenarios")
    scenarios: list[dict[str, Any]] = []
    if isinstance(raw_scenarios, list):
        default_labels = {
            "conservative": "Thận trọng",
            "base": "Cơ sở",
            "optimistic": "Tích cực",
        }
        for idx, item in enumerate(raw_scenarios[:3]):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or ["conservative", "base", "optimistic"][min(idx, 2)]).lower()
            if sid not in {"conservative", "base", "optimistic"}:
                sid = ["conservative", "base", "optimistic"][min(idx, 2)]
            try:
                prob = max(0, min(100, int(round(float(item.get("probability_pct") or 0)))))
            except (TypeError, ValueError):
                prob = [25, 55, 20][min(idx, 2)]
            scenarios.append(
                {
                    "id": sid,
                    "label": str(item.get("label") or default_labels[sid])[:40],
                    "probability_pct": prob,
                    "revenue_impact": str(item.get("revenue_impact") or "Đang theo dõi")[:100],
                    "margin_impact": str(item.get("margin_impact") or "Ổn định")[:100],
                    "cashflow_impact": str(item.get("cashflow_impact") or "Cân bằng")[:100],
                    "summary": str(item.get("summary") or "")[:240],
                    "key_trigger": str(item.get("key_trigger") or "")[:180],
                }
            )

    raw_options = raw_obj.get("options")
    options: list[dict[str, Any]] = []
    if isinstance(raw_options, list):
        for idx, item in enumerate(raw_options[:4]):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or f"Phương án {idx + 1}").strip()[:100]
            pros = [str(p).strip()[:160] for p in (item.get("pros") or []) if str(p).strip()][:4]
            cons = [str(c).strip()[:160] for c in (item.get("cons") or []) if str(c).strip()][:4]
            options.append(
                {
                    "id": str(item.get("id") or f"opt_{idx + 1}")[:32],
                    "name": name,
                    "recommended": bool(item.get("recommended", idx == 0)),
                    "impact_score": str(item.get("impact_score") or "Trung bình")[:32],
                    "risk_level": str(item.get("risk_level") or "Trung bình")[:32],
                    "payback_horizon": str(item.get("payback_horizon") or "1–3 tháng")[:48],
                    "pros": pros,
                    "cons": cons,
                }
            )

    raw_da = raw_obj.get("devils_advocate")
    devils_advocate: list[dict[str, Any]] = []
    if isinstance(raw_da, list):
        for item in raw_da[:4]:
            if not isinstance(item, dict):
                continue
            r_title = str(item.get("title") or "").strip()[:100]
            r_point = str(item.get("risk_point") or "").strip()[:280]
            guard = str(item.get("guardrail") or "").strip()[:240]
            if not r_title and not r_point:
                continue
            sev = str(item.get("severity") or "high").lower()
            if sev not in {"critical", "high", "medium"}:
                sev = "high"
            devils_advocate.append(
                {
                    "title": r_title or "Điểm rủi ro cần lưu ý",
                    "risk_point": r_point,
                    "severity": sev,
                    "guardrail": guard or "Thiết lập ngưỡng dừng lỗ & rà soát sau 14 ngày.",
                }
            )

    if len(scenarios) < 2 and len(devils_advocate) < 1:
        return None

    return {
        "kind": "decision_matrix",
        "matrix_id": f"dm_{uuid.uuid4().hex[:10]}",
        "title": title,
        "decision_question": str(raw_obj.get("decision_question") or title)[:220],
        "executive_verdict": verdict,
        "recommended_option_id": str(
            raw_obj.get("recommended_option_id")
            or (options[0]["id"] if options else "opt_1")
        )[:32],
        "confidence_label": str(raw_obj.get("confidence_label") or "Trung bình - Cao")[:40],
        "scenarios": scenarios,
        "options": options,
        "devils_advocate": devils_advocate,
    }


def _match_directory_member(
    assignee_name: str,
    department: str,
    directory_members: list[dict[str, Any]],
) -> tuple[str | None, str, str, bool]:
    """Bind LLM-drafted delegation card to a real Picare Office member/department when possible."""
    folded_name = _fold_vn(assignee_name)
    folded_dept = _fold_vn(department)

    # 1. Exact or substring match by full_name
    if folded_name:
        for m in directory_members:
            m_name = str(m.get("full_name") or "")
            if folded_name and folded_name in _fold_vn(m_name):
                return (
                    str(m.get("member_id") or "") or None,
                    m_name,
                    str(m.get("department_name") or department or "Picare Office"),
                    True,
                )

    # 2. Match top lead in the target department
    if folded_dept:
        for m in directory_members:
            m_dept = str(m.get("department_name") or "")
            if folded_dept in _fold_vn(m_dept) or _fold_vn(m_dept) in folded_dept:
                return (
                    str(m.get("member_id") or "") or None,
                    str(m.get("full_name") or assignee_name or f"Trưởng {m_dept}"),
                    m_dept,
                    True,
                )

    return None, (assignee_name or f"Đầu mối {department}").strip(), (department or "Picare Office"), False


def _normalize_delegation_cards(
    raw_obj: dict[str, Any],
    *,
    default_channel: Literal["task", "chat_message"],
    directory_members: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    raw_items = raw_obj.get("items") if isinstance(raw_obj.get("items"), list) else [raw_obj]
    cards: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items[:3]):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        directive = str(item.get("directive_body") or "").strip()[:500]
        if not title and not directive:
            continue
        raw_ch = str(item.get("channel") or default_channel).lower()
        channel: Literal["task", "chat_message"] = (
            "chat_message" if raw_ch == "chat_message" else "task"
        )
        raw_prio = str(item.get("priority") or "high").lower()
        priority = raw_prio if raw_prio in {"urgent", "high", "normal"} else "high"
        raw_dept = str(item.get("department") or "Picare Office").strip()[:80]
        raw_assignee = str(item.get("assignee_name") or "").strip()[:100]

        member_id, resolved_name, resolved_dept, verified = _match_directory_member(
            raw_assignee, raw_dept, directory_members
        )
        cards.append(
            {
                "kind": "executive_action",
                "action_id": f"exec_del_{uuid.uuid4().hex[:8]}_{idx}",
                "action_type": "delegation",
                "status": "pending",
                "channel": channel,
                "department_name": resolved_dept,
                "assignee_name": resolved_name,
                "assignee_member_id": member_id,
                "verified_directory": verified,
                "title": title or f"Chỉ đạo · {resolved_dept}",
                "directive_body": directive or title,
                "due_label": str(item.get("due_label") or "Trong tuần này")[:64],
                "priority": priority,
            }
        )
    return cards


@dataclass
class ExecutiveTurnOutput:
    clean_text: str
    decision_matrix: dict[str, Any] | None = None
    executive_actions: list[dict[str, Any]] = field(default_factory=list)


def finalize_executive_turn_output(
    *,
    visible_text: str,
    captured_hidden_raw: str,
    intent: ExecutiveIntent,
    ctx: ExecutiveContextData,
) -> ExecutiveTurnOutput:
    """Parse captured hidden executive blocks, merge DB-grounded expense actions, and return clean text."""
    # Always strip any stray blocks from visible_text as a defense-in-depth guarantee
    clean_visible, from_visible = strip_hidden_executive_blocks(visible_text)
    _, from_hidden = strip_hidden_executive_blocks(captured_hidden_raw)

    if not intent.eligible:
        return ExecutiveTurnOutput(clean_text=clean_visible)

    dm_raws = from_hidden["picare_decision_matrix"] + from_visible["picare_decision_matrix"]
    del_raws = (
        from_hidden["picare_executive_delegation"] + from_visible["picare_executive_delegation"]
    )

    decision_matrix: dict[str, Any] | None = None
    if intent.wants_decision_matrix and dm_raws:
        parsed_dm = _safe_parse_json_obj(dm_raws[0])
        if parsed_dm is not None:
            decision_matrix = _normalize_decision_matrix(parsed_dm)

    executive_actions: list[dict[str, Any]] = []
    if intent.wants_expense_action and ctx.expense_action_cards:
        executive_actions.extend(ctx.expense_action_cards[:4])

    if intent.wants_delegation and del_raws:
        parsed_del = _safe_parse_json_obj(del_raws[0])
        if parsed_del is not None:
            executive_actions.extend(
                _normalize_delegation_cards(
                    parsed_del,
                    default_channel=intent.delegation_channel,
                    directory_members=ctx.directory_members,
                )
            )

    return ExecutiveTurnOutput(
        clean_text=clean_visible,
        decision_matrix=decision_matrix,
        executive_actions=executive_actions,
    )
