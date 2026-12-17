from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.services.export_builder import build_default_doc_meta, extract_markdown_tables
from app.services.tools.enterprise_tools import (
    CREATIVE_WRITING_CUES,
    EnterpriseToolExecution,
    _extract_sku_code,
)
from app.services.tools.sfa_wms_shipping import has_sfa_shipping_code, has_shipping_carrier_cue

_MONTH_MENTION_RE = re.compile(
    r"(?:tháng|thang|\bt)\s*(\d{1,2})(?:\s*[/.-]\s*(20\d{2}))?",
    re.IGNORECASE,
)

_EXPORT_INTENT_CUES: tuple[str, ...] = (
    "xuất file",
    "xuat file",
    "xuất excel",
    "xuat excel",
    "xuất báo cáo",
    "xuat bao cao",
    "xuất csv",
    "xuat csv",
    "tải về",
    "tai ve",
    "tải file",
    "tai file",
    "file báo cáo",
    "file bao cao",
    "file đính kèm",
    "file dinh kem",
    "export",
    ".xlsx",
    ".csv",
)

_EXPLICIT_CHART_CUES: tuple[str, ...] = (
    "biểu đồ",
    "bieu do",
    "vẽ biểu đồ",
    "ve bieu do",
    "chart",
    "graph",
    "dashboard",
    "trực quan",
    "truc quan",
)

_ANALYTICAL_VISUAL_VERBS: tuple[str, ...] = (
    "báo cáo",
    "bao cao",
    "tổng quan",
    "tong quan",
    "tổng hợp",
    "tong hop",
    "bức tranh",
    "buc tranh",
    "so sánh",
    "so sanh",
    "đánh giá",
    "danh gia",
    "phân tích",
    "phan tich",
    "thống kê",
    "thong ke",
    "biến động",
    "bien dong",
    "xu hướng",
    "xu huong",
    "tăng trưởng",
    "tang truong",
    "tỷ trọng",
    "ty trong",
    "tỉ trọng",
    "ti trong",
    "cơ cấu",
    "co cau",
    "phân bổ",
    "phan bo",
    "xếp hạng",
    "xep hang",
    "top ",
    "tình hình",
    "tinh hinh",
    "hiệu suất",
    "hieu suat",
    "hiệu quả",
    "hieu qua",
    "đối chiếu",
    "doi chieu",
    "cảnh báo bổ sung",
    "canh bao bo sung",
    "cảnh báo tồn",
    "canh bao ton",
    "lập kế hoạch nhập",
    "lap ke hoach nhap",
    "kế hoạch nhập hàng",
    "ke hoach nhap hang",
    "liệt kê các đơn",
    "liet ke cac don",
    "liệt kê đơn",
    "liet ke don",
    "tính doanh số",
    "tinh doanh so",
    "tính doanh thu",
    "tinh doanh thu",
)

_QUANTITATIVE_METRIC_CUES: tuple[str, ...] = (
    "doanh thu",
    "doanh số",
    "doanh so",
    "giá trị đơn bán",
    "thực thu",
    "thuc thu",
    "đơn hàng",
    "don hang",
    "kinh doanh",
    "kpi",
    "chỉ số",
    "chi so",
    "tồn kho",
    "ton kho",
    "tồn khả dụng",
    "ton kha dung",
    "cận date",
    "can date",
    "cận hạn",
    "can han",
    "fefo",
    "chuyển kho",
    "chuyen kho",
    "điều chuyển",
    "dieu chuyen",
    "cháy hàng",
    "chay hang",
    "xả tồn",
    "xa ton",
    "xả hàng",
    "xa hang",
    "chuỗi cung ứng",
    "chuoi cung ung",
    "kho online",
    "kho tổng",
    "kho tong",
    "đơn vị vận chuyển",
    "don vi van chuyen",
    "nhà vận chuyển",
    "nha van chuyen",
    "vận chuyển",
    "van chuyen",
    "vận đơn",
    "van don",
    "giao vận",
    "giao van",
    "wms",
    "oms",
    "sfa",
    "shopee",
    "tiktok",
    "gian hàng",
    "gian hang",
    "bán chạy",
    "ban chay",
    "ngân sách",
    "ngan sach",
    "budget",
    "chi phí",
    "chi phi",
    "giải ngân",
    "giai ngan",
    "nhân sự",
    "nhan su",
    "phòng ban",
    "phong ban",
    "headcount",
    "nhập hàng",
    "nhap hang",
    "nhãn hàng",
    "nhan hang",
    "thương hiệu",
    "thuong hieu",
    "chiết khấu",
    "chiet khau",
    "khuyến mãi",
    "khuyen mai",
    "ctkm",
)

_NON_VISUAL_SUPPRESSION_CUES: tuple[str, ...] = (
    *CREATIVE_WRITING_CUES,
    # Drafting / communications / formal documents
    "viết email",
    "viet email",
    "soạn email",
    "soan email",
    "soạn tin nhắn",
    "soan tin nhan",
    "gửi tin nhắn",
    "gui tin nhan",
    "soạn thông báo",
    "soan thong bao",
    "soạn tờ trình",
    "soan to trinh",
    "soạn biên bản",
    "soan bien ban",
    "lập biên bản",
    "lap bien ban",
    "mẫu hợp đồng",
    "mau hop dong",
    "kịch bản",
    "kich ban",
    # Definitions, procedures, policies & HR rules
    "là gì",
    "la gi",
    "viết tắt",
    "viet tat",
    "khác gì",
    "khac gi",
    "khác nhau",
    "khac nhau",
    "quy trình",
    "quy trinh",
    "quy định",
    "quy dinh",
    "chính sách",
    "chinh sach",
    "thủ tục",
    "thu tuc",
    "hướng dẫn",
    "huong dan",
    "cách làm",
    "cach lam",
    "công thức",
    "cong thuc",
    "nghỉ phép",
    "nghi phep",
    "chấm công",
    "cham cong",
    "thử việc",
    "thu viec",
    # Advice / brainstorming / external competitor news / follow-ups
    "làm sao",
    "lam sao",
    "làm thế nào",
    "lam the nao",
    "nên làm gì",
    "nen lam gi",
    "bước tiếp theo",
    "buoc tiep theo",
    "gợi ý cách",
    "goi y cach",
    "gợi ý chiến lược",
    "goi y chien luoc",
    "tư vấn cách",
    "tu van cach",
    "tư vấn sản phẩm",
    "tu van san pham",
    "phù hợp cho da",
    "phu hop cho da",
    "đối thủ",
    "doi thu",
    "hasaki",
    "watsons",
    "guardian",
    "cạnh tranh",
    "canh tranh",
    "có gì mới",
    "co gi moi",
    "chiến dịch mới",
    "chien dich moi",
    # Pinote note creation & Meeting Room scheduling (have dedicated action cards)
    "pinote",
    "note lại",
    "note lai",
    "note giúp",
    "note giup",
    "note dùm",
    "note dum",
    "viết note",
    "viet note",
    "ghi chú",
    "ghi chu",
    "nhắc lịch",
    "lên lịch họp",
    "len lich hop",
    "tạo cuộc họp",
    "tao cuoc hop",
    "đặt lịch họp",
    "dat lich hop",
    "mở phòng họp",
    "mo phong hop",
    "nhac lich",
    # Executive actions / approvals / delegations (already have dedicated action cards)
    "duyệt phiếu",
    "duyet phieu",
    "duyệt chi",
    "duyet chi",
    "phê duyệt chi",
    "phe duyet chi",
    "chờ duyệt",
    "cho duyet",
    "cần duyệt",
    "can duyet",
    "giao việc",
    "giao viec",
    "chỉ đạo",
    "chi dao",
    "nhắc team",
    "nhac team",
    "nhắc phòng",
    "nhac phong",
    "nhắc bộ phận",
    "nhac bo phan",
    # Quick single-fact / single-person / single-item lookups
    "ai là",
    "ai la",
    "trưởng phòng",
    "truong phong",
    "thuộc phòng ban",
    "thuoc phong ban",
    "có bán không",
    "co ban khong",
    "còn hàng không",
    "con hang khong",
    "còn không",
    "con khong",
    "còn tồn không",
    "con ton khong",
    "giá bao nhiêu",
    "gia bao nhieu",
    "mất bao lâu",
    "mat bao lau",
    "có được không",
    "co duoc khong",
    "có cần",
    "co can",
    "có nên",
    "co nen",
)

_AGGREGATE_VISUAL_CUES: tuple[str, ...] = (
    *_EXPLICIT_CHART_CUES,
    *_ANALYTICAL_VISUAL_VERBS,
    *_EXPORT_INTENT_CUES,
)

_EXPENSE_STATUS_LABELS: dict[str, str] = {
    "PENDING": "Chờ duyệt",
    "APPROVED": "Đã duyệt",
    "PAID": "Đã thanh toán",
    "REJECTED": "Từ chối",
    "DRAFT": "Bản nháp",
    "CANCELLED": "Đã hủy",
}

_CHART_PALETTE = [
    "#2563EB",  # Blue
    "#10B981",  # Emerald
    "#F59E0B",  # Amber
    "#8B5CF6",  # Violet
    "#EC4899",  # Pink
    "#06B6D4",  # Cyan
]


@dataclass
class AnalyticsVisualBundle:
    kpi_grid: dict[str, Any] | None = None
    charts: list[dict[str, Any]] = field(default_factory=list)
    exports: list[dict[str, Any]] = field(default_factory=list)


def wants_explicit_chart(message: str) -> bool:
    lowered = " ".join(message.strip().lower().split())
    return any(cue in lowered for cue in _EXPLICIT_CHART_CUES)


def wants_export_intent(message: str) -> bool:
    lowered = " ".join(message.strip().lower().split())
    return any(cue in lowered for cue in _EXPORT_INTENT_CUES)


def _has_aggregate_visual_cue(message: str) -> bool:
    lowered = " ".join(message.strip().lower().split())
    return any(cue in lowered for cue in _AGGREGATE_VISUAL_CUES)


def should_emit_visual_charts(
    *,
    message: str,
    response_mode: str,
    has_entity_cards: bool,
    allow_visuals: bool = True,
    decision_needs_charts: float | None = None,
) -> bool:
    """
    Strict opt-in gate deciding whether inline charts & KPI summary cards genuinely
    add value to this turn. Prevents dumping irrelevant charts onto quick Q&A,
    single-fact/SKU/employee lookups, advice, policy text, or follow-up turns.
    """
    lowered = " ".join(message.strip().lower().split())
    if not lowered:
        return False

    explicit_chart = wants_explicit_chart(lowered)
    if not allow_visuals:
        return False

    if response_mode in {"greeting", "self_intro", "empathy_chat"}:
        return False

    # User explicitly requested a chart/dashboard -> honor immediately
    if explicit_chart:
        return True

    # Brevity / quick factual answers never need visual dashboard clutter
    if response_mode == "quick_answer":
        return False

    # Hard-suppress for creative writing, emails, policies, advice, competitor news,
    # approval/delegation actions, and single-fact lookups
    if any(cue in lowered for cue in _NON_VISUAL_SUPPRESSION_CUES):
        return False

    # Single-record Entity Card lookups stay clean unless user explicitly asked for
    # a broad report/overview/comparison alongside the single record
    has_analytical_verb = any(cue in lowered for cue in _ANALYTICAL_VISUAL_VERBS)
    has_strong_aggregate_verb = any(
        cue in lowered
        for cue in ("báo cáo", "bao cao", "tổng quan", "tong quan", "so sánh", "so sanh", "thống kê", "thong ke")
    )
    if has_entity_cards and not has_strong_aggregate_verb:
        return False

    # Single specific SKU or SFA order/shipment lookup should NOT emit a company-wide
    # bar chart unless the user explicitly asked for an aggregate report/comparison
    if (_extract_sku_code(lowered) is not None or has_sfa_shipping_code(message)) and not has_strong_aggregate_verb:
        return False

    # If Gemini Decision 1 ran and gave low visual confidence, respect its suppression
    if decision_needs_charts is not None and decision_needs_charts < 0.55:
        return False

    has_metric = any(cue in lowered for cue in _QUANTITATIVE_METRIC_CUES)
    if not has_metric:
        return False

    # Multi-period comparison (e.g. "doanh thu tháng 10 với tháng 11") warrants visual chart
    month_mentions = _MONTH_MENTION_RE.findall(lowered)
    if len(month_mentions) >= 2:
        return True

    # Genuine analytical report / overview / trend / breakdown / comparison
    if has_analytical_verb:
        return True

    # High-confidence Gemini Decision 1 confirmation on a quantitative metric query
    return bool(decision_needs_charts is not None and decision_needs_charts >= 0.78)


def _num(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _fmt_vn_number(value: float, decimals: int = 0) -> str:
    if decimals <= 0:
        return f"{round(value):,}".replace(",", ".")
    raw = f"{value:,.{decimals}f}"
    return raw.replace(",", "_").replace(".", ",").replace("_", ".")


def _fmt_vnd_compact(amount: float) -> str:
    abs_val = abs(amount)
    sign = "-" if amount < 0 else ""
    if abs_val >= 1_000_000_000:
        return f"{sign}{_fmt_vn_number(abs_val / 1_000_000_000, 2)} tỷ ₫"
    if abs_val >= 1_000_000:
        return f"{sign}{_fmt_vn_number(abs_val / 1_000_000, 1)} tr ₫"
    return f"{sign}{_fmt_vn_number(abs_val, 0)} ₫"


def _fmt_month_label(ym: str) -> str:
    parts = ym.split("-")
    if len(parts) == 2:
        return f"T{int(parts[1])}/{parts[0]}"
    return ym


def _fmt_month_short(ym: str) -> str:
    parts = ym.split("-")
    if len(parts) == 2:
        return f"T{int(parts[1])}"
    return ym


def _calc_delta(
    current: float,
    previous: float | None,
    *,
    prev_label: str = "",
    invert_tone: bool = False,
) -> tuple[str | None, str, str]:
    if previous is None:
        return None, "flat", "neutral"
    if previous == 0:
        if current == 0:
            return f"0% vs {prev_label}" if prev_label else "0%", "flat", "neutral"
        direction = "up" if current > 0 else "down"
        tone = ("negative" if invert_tone else "positive") if current > 0 else "negative"
        return (f"Mới vs {prev_label}" if prev_label else "Mới"), direction, tone

    pct = ((current - previous) / abs(previous)) * 100.0
    sign = "+" if pct > 0 else ""
    suffix = f" vs {prev_label}" if prev_label else ""
    delta_text = f"{sign}{_fmt_vn_number(pct, 1)}%{suffix}"
    if abs(pct) < 0.05:
        return delta_text, "flat", "neutral"
    direction = "up" if pct > 0 else "down"
    if invert_tone:
        tone = "negative" if pct > 0 else "positive"
    else:
        tone = "positive" if pct > 0 else "negative"
    return delta_text, direction, tone


def _pick_comparison_months(
    message: str,
    monthly_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    """
    Pick `(current_row, previous_row, current_is_partial)` from `monthly_rows` (ordered DESC).
    Honors explicit month mentions like 'tháng 10 với tháng 11' or 'T9 và T10'.
    """
    if not monthly_rows:
        return None, None, False

    by_month = {str(r.get("month", "")): r for r in monthly_rows if r.get("month")}
    mentioned: list[str] = []
    for m_str, y_str in _MONTH_MENTION_RE.findall(message):
        m_num = int(m_str)
        if not 1 <= m_num <= 12:
            continue
        if y_str:
            key = f"{y_str}-{m_num:02d}"
            if key in by_month and key not in mentioned:
                mentioned.append(key)
        else:
            # Match newest year having that month
            suffix = f"-{m_num:02d}"
            for ym in by_month:
                if ym.endswith(suffix) and ym not in mentioned:
                    mentioned.append(ym)
                    break

    if len(mentioned) >= 2:
        sorted_pair = sorted(mentioned[:2])
        return by_month[sorted_pair[1]], by_month[sorted_pair[0]], False

    if len(mentioned) == 1:
        target = mentioned[0]
        ordered_asc = sorted(by_month.keys())
        idx = ordered_asc.index(target)
        prev = by_month[ordered_asc[idx - 1]] if idx > 0 else None
        return by_month[target], prev, False

    # Default: if the newest month is the current in-progress calendar month and has
    # far fewer orders than the previous full month, compare the latest full month vs prior!
    now_ym = datetime.now(UTC).strftime("%Y-%m")
    if (
        len(monthly_rows) >= 3
        and str(monthly_rows[0].get("month")) == now_ym
        and datetime.now(UTC).day < 25
    ):
        return monthly_rows[1], monthly_rows[2], True

    curr = monthly_rows[0]
    prev = monthly_rows[1] if len(monthly_rows) >= 2 else None
    return curr, prev, False


def _estimate_export_kb(sheets: list[dict[str, Any]]) -> int:
    total_cells = sum(
        len(s.get("columns") or []) * (len(s.get("rows") or []) + 1)
        for s in sheets
    )
    return max(6, int(round(4 + total_cells * 0.045)))


def _make_export_card(
    *,
    export_id: str,
    title: str,
    description: str,
    filename_base: str,
    source_system: str,
    sheets: list[dict[str, Any]],
    formats: list[str] | None = None,
    primary_format: str | None = None,
    doc_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    usable_sheets = [s for s in sheets if s.get("columns") and s.get("rows")]
    first_sheet = usable_sheets[0] if usable_sheets else {"columns": [], "rows": []}
    row_count = sum(len(s.get("rows") or []) for s in usable_sheets)
    date_tag = datetime.now(UTC).strftime("%Y%m%d")
    resolved_formats = formats or (
        ["xlsx", "pdf", "docx", "csv", "md"] if usable_sheets else ["docx", "pdf", "md"]
    )
    resolved_primary = primary_format or (resolved_formats[0] if resolved_formats else "docx")
    resolved_meta = doc_meta or build_default_doc_meta(
        document_type="business_report",
        include_motto=True,
        include_signature=False,
    )
    return {
        "kind": "export_card",
        "export_id": export_id,
        "title": title,
        "description": description,
        "filename_base": f"{filename_base}_{date_tag}",
        "source_system": source_system,
        "primary_format": resolved_primary,
        "formats": resolved_formats,
        "row_count": row_count,
        "sheet_count": len(usable_sheets),
        "estimated_size_kb": _estimate_export_kb(usable_sheets),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "preview_columns": list(first_sheet.get("columns") or [])[:6],
        "preview_rows": [
            list(r)[:6] for r in (first_sheet.get("rows") or [])[:5]
        ],
        "sheets": usable_sheets,
        "doc_meta": resolved_meta,
    }


def _build_sfa_focused_team_visuals(
    message: str,
    sfa_data: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]] | None:
    """Build dedicated KPI Grid, Member Chart & Excel sheets when user asks about specific SFA team(s)."""
    focused_teams: list[dict[str, Any]] = list(sfa_data.get("focused_teams_detail") or [])
    leaderboard: list[dict[str, Any]] = list(sfa_data.get("sale_teams_leaderboard") or [])
    if not focused_teams:
        return None

    # Build shared teams leaderboard sheet
    sheets: list[dict[str, Any]] = []
    if len(focused_teams) == 1:
        team = focused_teams[0]
        team_name = str(team.get("sale_team_name") or "Team SFA")
        req_month = team.get("requested_month")
        members: list[dict[str, Any]] = list(team.get("members_detail") or [])
        monthly_totals: list[dict[str, Any]] = list(team.get("monthly_totals") or [])

        # Pick requested month if present in team monthly totals, otherwise all-time totals
        selected_period = None
        if req_month:
            selected_period = next(
                (m for m in monthly_totals if str(m.get("month")) == str(req_month)),
                None,
            )
        base_totals = selected_period or dict(team.get("all_time_totals") or {})
        period_label = (
            _fmt_month_label(str(req_month))
            if selected_period is not None and req_month
            else "Lũy kế toàn kỳ"
        )

        net_rev = _num(base_totals.get("net_recognized_revenue_vnd"))
        gmv = _num(base_totals.get("gross_order_value_vnd"))
        cash = _num(base_totals.get("collected_cash_vnd"))
        commission = _num(base_totals.get("commission_vnd"))
        recog_orders = int(_num(base_totals.get("recognized_orders")))
        created_orders = int(_num(base_totals.get("active_created_orders")))
        returned = _num(base_totals.get("returned_amount_vnd"))

        kpi_grid = {
            "kind": "kpi_grid",
            "title": f"Số bán {team_name} (SFA) · {period_label}",
            "subtitle": (
                f"Leader: {team.get('leader_name') or '—'} · "
                f"{len(members)} thành viên bán hàng"
            ),
            "source_system": "SFA",
            "metrics": [
                {
                    "id": "sfa_team_net_rev",
                    "label": "DT thuần ghi nhận",
                    "value_formatted": _fmt_vnd_compact(net_rev),
                    "value_raw": round(net_rev),
                    "delta_text": None,
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"{_fmt_vn_number(recog_orders)} đơn ghi nhận · Trả: {_fmt_vnd_compact(returned)}",
                },
                {
                    "id": "sfa_team_gmv",
                    "label": "Giá trị đơn bán (GMV)",
                    "value_formatted": _fmt_vnd_compact(gmv),
                    "value_raw": round(gmv),
                    "delta_text": None,
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"{_fmt_vn_number(created_orders)} đơn tạo mới",
                },
                {
                    "id": "sfa_team_cash",
                    "label": "Tiền thực thu",
                    "value_formatted": _fmt_vnd_compact(cash),
                    "value_raw": round(cash),
                    "delta_text": None,
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"Tỷ lệ thu đơn ghi nhận: {base_totals.get('collection_rate_pct', 0)}%",
                },
                {
                    "id": "sfa_team_commission",
                    "label": "Hoa hồng ghi nhận",
                    "value_formatted": _fmt_vnd_compact(commission),
                    "value_raw": round(commission),
                    "delta_text": None,
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"{_fmt_vn_number(int(_num(base_totals.get('units_sold'))))} SP đã bán",
                },
            ],
        }

        # Member comparison chart (in Triệu VNĐ for readability on mobile)
        chart = None
        if members:
            m_labels: list[str] = []
            m_net: list[float] = []
            m_gmv: list[float] = []
            m_cash: list[float] = []
            for mem in members[:8]:
                m_labels.append(str(mem.get("member_name") or "NV"))
                if selected_period is not None and req_month:
                    m_row = next(
                        (
                            r
                            for r in (mem.get("monthly_breakdown") or [])
                            if str(r.get("m") or r.get("month")) == str(req_month)
                        ),
                        {},
                    )
                    m_net.append(
                        round(_num(m_row.get("net_rev") or m_row.get("net_rev_vnd")) / 1e6, 1)
                    )
                    m_gmv.append(
                        round(_num(m_row.get("gmv") or m_row.get("gmv_vnd")) / 1e6, 1)
                    )
                    m_cash.append(
                        round(_num(m_row.get("cash") or m_row.get("cash_vnd")) / 1e6, 1)
                    )
                else:
                    at = dict(mem.get("all_time") or {})
                    m_net.append(round(_num(at.get("net_recognized_revenue_vnd")) / 1e6, 1))
                    m_gmv.append(round(_num(at.get("gross_order_value_vnd")) / 1e6, 1))
                    m_cash.append(round(_num(at.get("collected_cash_vnd")) / 1e6, 1))
            chart = {
                "kind": "inline_chart",
                "chart_id": f"sfa_team_members_{re.sub(r'[^a-z0-9]+', '_', team_name.lower())[:24]}",
                "title": f"Đóng góp theo thành viên · {team_name} ({period_label})",
                "subtitle": "Đơn vị: Triệu VNĐ · Đối soát trực tiếp từ Picare SFA",
                "chart_type": "bar",
                "switchable_types": ["bar", "line"],
                "unit": "tr ₫",
                "value_format": "vnd_million",
                "source_system": "SFA",
                "labels": m_labels,
                "datasets": [
                    {"label": "DT thuần ghi nhận", "data": m_net, "color": "#2563EB"},
                    {"label": "Giá trị đơn bán", "data": m_gmv, "color": "#10B981"},
                    {"label": "Tiền thực thu", "data": m_cash, "color": "#F59E0B"},
                ],
                "footnote": f"Gồm toàn bộ {len(members)} thành viên trong {team_name}.",
            }

        sheets.append(
            {
                "name": "Thanh_Vien_Team",
                "columns": [
                    "Thành viên",
                    "Vai trò",
                    "Đơn ghi nhận",
                    "DT thuần ghi nhận (VNĐ)",
                    "Giá trị đơn bán (VNĐ)",
                    "Tiền thực thu (VNĐ)",
                    "Hoa hồng (VNĐ)",
                    "Tỷ trọng (%)",
                ],
                "rows": [
                    [
                        str(m.get("member_name", "")),
                        str(m.get("role_in_team", "")),
                        int(_num((m.get("all_time") or {}).get("recognized_orders"))),
                        round(_num((m.get("all_time") or {}).get("net_recognized_revenue_vnd"))),
                        round(_num((m.get("all_time") or {}).get("gross_order_value_vnd"))),
                        round(_num((m.get("all_time") or {}).get("collected_cash_vnd"))),
                        round(_num((m.get("all_time") or {}).get("commission_vnd"))),
                        float(m.get("share_of_team_net_rev_pct") or 0),
                    ]
                    for m in members
                ],
            }
        )
        if monthly_totals:
            sheets.append(
                {
                    "name": "Team_Theo_Thang",
                    "columns": [
                        "Tháng",
                        "Đơn ghi nhận",
                        "DT thuần ghi nhận (VNĐ)",
                        "Giá trị đơn bán (VNĐ)",
                        "Tiền thực thu (VNĐ)",
                        "Hoa hồng (VNĐ)",
                    ],
                    "rows": [
                        [
                            str(r.get("month", "")),
                            int(_num(r.get("recognized_orders"))),
                            round(_num(r.get("net_recognized_revenue_vnd"))),
                            round(_num(r.get("gross_order_value_vnd"))),
                            round(_num(r.get("collected_cash_vnd"))),
                            round(_num(r.get("commission_vnd"))),
                        ]
                        for r in monthly_totals
                    ],
                }
            )
        top_cust = list(team.get("top_customers") or [])
        if top_cust:
            sheets.append(
                {
                    "name": "Top_Khach_Hang_Team",
                    "columns": ["Khách hàng", "Phụ trách", "Số đơn", "Giá trị đơn bán (VNĐ)"],
                    "rows": [
                        [
                            str(c.get("customer_name", "")),
                            str(c.get("owner", "")),
                            int(_num(c.get("orders"))),
                            round(_num(c.get("gmv_vnd"))),
                        ]
                        for c in top_cust
                    ],
                }
            )
        return kpi_grid, chart, sheets

    # 2+ focused teams -> direct team comparison chart (discount/promo rate OR sales)
    lowered_msg = " ".join((message or "").strip().lower().split())
    asks_discount_promo = any(
        k in lowered_msg
        for k in ("chiết khấu", "chiet khau", "khuyến mãi", "khuyen mai", "ctkm", "hàng tặng", "hang tang", "quà tặng", "qua tang")
    )
    labels = [str(t.get("sale_team_name", "")) for t in focused_teams]
    has_promo_stats = all(
        isinstance(t.get("discount_and_promo_summary"), dict)
        and int(_num((t.get("discount_and_promo_summary") or {}).get("active_orders"))) > 0
        for t in focused_teams
    )
    if asks_discount_promo and has_promo_stats:
        prod_disc_pcts = [
            float((t.get("discount_and_promo_summary") or {}).get("product_discount_order_rate_pct") or 0)
            for t in focused_teams
        ]
        gift_pcts = [
            float((t.get("discount_and_promo_summary") or {}).get("gift_promo_order_rate_pct") or 0)
            for t in focused_teams
        ]
        eff_promo_pcts = [
            float((t.get("discount_and_promo_summary") or {}).get("effective_total_promo_rate_pct") or 0)
            for t in focused_teams
        ]
        chart = {
            "kind": "inline_chart",
            "chart_id": "sfa_focused_teams_discount_promo",
            "title": "So sánh Tỷ lệ Chiết khấu & Khuyến mãi theo Team SFA",
            "subtitle": "Đơn vị: % · Đối soát trực tiếp từ đơn hàng SFA không hủy",
            "chart_type": "bar",
            "switchable_types": ["bar", "horizontal_bar"],
            "unit": "%",
            "value_format": "percent",
            "source_system": "SFA",
            "labels": labels,
            "datasets": [
                {"label": "% đơn có CK sản phẩm", "data": prod_disc_pcts, "color": "#2563EB"},
                {"label": "% đơn có tặng hàng KM", "data": gift_pcts, "color": "#10B981"},
                {"label": "% tổng ưu đãi / niêm yết", "data": eff_promo_pcts, "color": "#F59E0B"},
            ],
            "footnote": "Tỷ lệ tổng ưu đãi gồm chiết khấu sản phẩm, chiết khấu đơn và giá trị niêm yết hàng tặng KM.",
        }
        sheets.append(
            {
                "name": "So_Sanh_CK_KM_Team",
                "columns": [
                    "Team",
                    "Leader",
                    "Đơn hiệu lực",
                    "Đơn có CK SP",
                    "% đơn CK SP",
                    "Đơn có tặng KM",
                    "% đơn tặng KM",
                    "% đơn có CK/KM",
                    "CK sản phẩm (VNĐ)",
                    "% CK SP / niêm yết",
                    "Giá trị hàng tặng (VNĐ)",
                    "Tổng ưu đãi (VNĐ)",
                    "% tổng ưu đãi / niêm yết",
                ],
                "rows": [
                    [
                        str(t.get("sale_team_name") or ""),
                        str(t.get("leader_name") or ""),
                        int(_num((t.get("discount_and_promo_summary") or {}).get("active_orders"))),
                        int(_num((t.get("discount_and_promo_summary") or {}).get("orders_with_product_discount"))),
                        float((t.get("discount_and_promo_summary") or {}).get("product_discount_order_rate_pct") or 0),
                        int(_num((t.get("discount_and_promo_summary") or {}).get("orders_with_gift_promo"))),
                        float((t.get("discount_and_promo_summary") or {}).get("gift_promo_order_rate_pct") or 0),
                        float((t.get("discount_and_promo_summary") or {}).get("any_promo_order_rate_pct") or 0),
                        round(_num((t.get("discount_and_promo_summary") or {}).get("product_discount_vnd"))),
                        float((t.get("discount_and_promo_summary") or {}).get("product_discount_value_rate_pct") or 0),
                        round(_num((t.get("discount_and_promo_summary") or {}).get("gift_list_value_vnd"))),
                        round(_num((t.get("discount_and_promo_summary") or {}).get("total_promo_benefit_vnd"))),
                        float((t.get("discount_and_promo_summary") or {}).get("effective_total_promo_rate_pct") or 0),
                    ]
                    for t in focused_teams
                ],
            }
        )
        return None, chart, sheets

    net_data = [
        round(_num((t.get("all_time_totals") or {}).get("net_recognized_revenue_vnd")) / 1e6, 1)
        for t in focused_teams
    ]
    gmv_data = [
        round(_num((t.get("all_time_totals") or {}).get("gross_order_value_vnd")) / 1e6, 1)
        for t in focused_teams
    ]
    chart = {
        "kind": "inline_chart",
        "chart_id": "sfa_focused_teams_comparison",
        "title": "So sánh số bán các Team SFA",
        "subtitle": "Đơn vị: Triệu VNĐ · Lũy kế toàn kỳ",
        "chart_type": "bar",
        "switchable_types": ["bar", "line"],
        "unit": "tr ₫",
        "value_format": "vnd_million",
        "source_system": "SFA",
        "labels": labels,
        "datasets": [
            {"label": "DT thuần ghi nhận", "data": net_data, "color": "#2563EB"},
            {"label": "Giá trị đơn bán", "data": gmv_data, "color": "#10B981"},
        ],
        "footnote": None,
    }
    if leaderboard:
        sheets.append(
            {
                "name": "SFA_Cac_Team",
                "columns": [
                    "Team",
                    "Leader",
                    "Đơn ghi nhận",
                    "DT thuần ghi nhận (VNĐ)",
                    "Giá trị đơn bán (VNĐ)",
                    "Tiền thực thu (VNĐ)",
                ],
                "rows": [
                    [
                        str(r.get("sale_team_name") or r.get("team") or ""),
                        str(r.get("leader", "")),
                        int(_num(r.get("total_orders") or r.get("orders"))),
                        round(_num(r.get("total_net_rev_vnd") or r.get("net_rev_vnd"))),
                        round(_num(r.get("total_gmv_vnd") or r.get("gmv_vnd"))),
                        round(_num(r.get("total_cash_vnd") or r.get("cash_vnd"))),
                    ]
                    for r in leaderboard
                ],
            }
        )
    return None, chart, sheets


def _build_sfa_visuals(
    message: str,
    sfa_data: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]:
    focused_bundle = _build_sfa_focused_team_visuals(message, sfa_data)
    if focused_bundle is not None:
        return focused_bundle

    monthly: list[dict[str, Any]] = list(sfa_data.get("monthly_kpis") or [])
    if not monthly:
        return None, None, []

    curr, prev, skipped_partial = _pick_comparison_months(message, monthly)
    if curr is None:
        return None, None, []

    curr_ym = str(curr.get("month", ""))
    prev_ym = str(prev.get("month", "")) if prev else ""
    curr_label = _fmt_month_label(curr_ym)
    prev_short = _fmt_month_short(prev_ym) if prev_ym else ""

    net_curr = _num(curr.get("net_recognized_revenue_vnd"))
    net_prev = _num(prev.get("net_recognized_revenue_vnd")) if prev else None
    net_delta, net_dir, net_tone = _calc_delta(net_curr, net_prev, prev_label=prev_short)

    gross_curr = _num(curr.get("gross_order_value_vnd"))
    gross_prev = _num(prev.get("gross_order_value_vnd")) if prev else None
    gross_delta, gross_dir, gross_tone = _calc_delta(gross_curr, gross_prev, prev_label=prev_short)

    cash_curr = _num(curr.get("collected_cash_vnd"))
    cash_prev = _num(prev.get("collected_cash_vnd")) if prev else None
    cash_delta, cash_dir, cash_tone = _calc_delta(cash_curr, cash_prev, prev_label=prev_short)

    orders_curr = int(_num(curr.get("recognized_orders")))
    orders_prev = int(_num(prev.get("recognized_orders"))) if prev else None
    ord_delta, ord_dir, ord_tone = _calc_delta(
        float(orders_curr),
        float(orders_prev) if orders_prev is not None else None,
        prev_label=prev_short,
    )

    period_title = f"{curr_label} vs {prev_short}" if prev_short else curr_label
    kpi_grid = {
        "kind": "kpi_grid",
        "title": f"Chỉ số kinh doanh B2B (SFA) · {period_title}",
        "subtitle": (
            "Số liệu thực từ Picare SFA (so sánh kỳ chốt gần nhất; T12 đang lũy kế)"
            if skipped_partial
            else "Số liệu thực đối soát trực tiếp từ Picare SFA"
        ),
        "source_system": "SFA",
        "metrics": [
            {
                "id": "sfa_net_revenue",
                "label": "Doanh thu thuần ghi nhận",
                "value_formatted": _fmt_vnd_compact(net_curr),
                "value_raw": round(net_curr),
                "delta_text": net_delta,
                "delta_direction": net_dir,
                "delta_tone": net_tone,
                "caption": (
                    f"{prev_short}: {_fmt_vnd_compact(net_prev)}"
                    if net_prev is not None
                    else f"{orders_curr} đơn ghi nhận"
                ),
            },
            {
                "id": "sfa_gross_order_value",
                "label": "Giá trị đơn bán mới",
                "value_formatted": _fmt_vnd_compact(gross_curr),
                "value_raw": round(gross_curr),
                "delta_text": gross_delta,
                "delta_direction": gross_dir,
                "delta_tone": gross_tone,
                "caption": f"{int(_num(curr.get('active_created_orders')))} đơn lên mới",
            },
            {
                "id": "sfa_collected_cash",
                "label": "Tiền thực thu (Dòng tiền)",
                "value_formatted": _fmt_vnd_compact(cash_curr),
                "value_raw": round(cash_curr),
                "delta_text": cash_delta,
                "delta_direction": cash_dir,
                "delta_tone": cash_tone,
                "caption": (
                    f"{prev_short}: {_fmt_vnd_compact(cash_prev)}"
                    if cash_prev is not None
                    else "Theo ngày thu tiền"
                ),
            },
            {
                "id": "sfa_recognized_orders",
                "label": "Đơn ghi nhận doanh thu",
                "value_formatted": f"{_fmt_vn_number(orders_curr)} đơn",
                "value_raw": orders_curr,
                "delta_text": ord_delta,
                "delta_direction": ord_dir,
                "delta_tone": ord_tone,
                "caption": f"Hàng trả: {_fmt_vnd_compact(_num(curr.get('returned_amount_vnd')))}",
            },
        ],
    }

    # Chronological trend chart (last 6 months ASC)
    chrono = list(reversed(monthly[:6]))
    chart = {
        "kind": "inline_chart",
        "chart_id": "sfa_monthly_revenue_trend",
        "title": "Biến động Doanh thu ghi nhận & Giá trị đơn bán B2B (SFA)",
        "subtitle": f"Đơn vị: Tỷ VNĐ · {len(chrono)} tháng gần nhất",
        "chart_type": "bar",
        "switchable_types": ["bar", "line"],
        "unit": "tỷ ₫",
        "value_format": "vnd_billion",
        "source_system": "SFA",
        "labels": [_fmt_month_label(str(r.get("month", ""))) for r in chrono],
        "datasets": [
            {
                "label": "DT thuần ghi nhận",
                "data": [round(_num(r.get("net_recognized_revenue_vnd")) / 1e9, 2) for r in chrono],
                "color": "#2563EB",
            },
            {
                "label": "Giá trị đơn bán mới",
                "data": [round(_num(r.get("gross_order_value_vnd")) / 1e9, 2) for r in chrono],
                "color": "#10B981",
            },
            {
                "label": "Tiền thực thu",
                "data": [round(_num(r.get("collected_cash_vnd")) / 1e9, 2) for r in chrono],
                "color": "#F59E0B",
            },
        ],
        "footnote": (
            f"{_fmt_month_label(str(monthly[0].get('month', '')))} là số liệu lũy kế đầu tháng."
            if skipped_partial
            else None
        ),
    }

    # Export sheets
    sheets: list[dict[str, Any]] = [
        {
            "name": "SFA_KPI_Thang",
            "columns": [
                "Tháng",
                "Đơn ghi nhận",
                "DT ghi nhận (VNĐ)",
                "Hàng trả (VNĐ)",
                "DT thuần ghi nhận (VNĐ)",
                "Đơn tạo mới",
                "Giá trị đơn bán (VNĐ)",
                "Tiền thực thu (VNĐ)",
            ],
            "rows": [
                [
                    str(r.get("month", "")),
                    int(_num(r.get("recognized_orders"))),
                    round(_num(r.get("recognized_revenue_vnd"))),
                    round(_num(r.get("returned_amount_vnd"))),
                    round(_num(r.get("net_recognized_revenue_vnd"))),
                    int(_num(r.get("active_created_orders"))),
                    round(_num(r.get("gross_order_value_vnd"))),
                    round(_num(r.get("collected_cash_vnd"))),
                ]
                for r in monthly
            ],
        }
    ]
    booking_lag = list(sfa_data.get("booking_lag_breakdown") or [])
    if booking_lag:
        sheets.append(
            {
                "name": "Do_Tre_Ghi_Nhan",
                "columns": [
                    "Tháng ghi nhận",
                    "Tháng tạo đơn",
                    "Số đơn ghi nhận",
                    "Doanh thu ghi nhận (VNĐ)",
                ],
                "rows": [
                    [
                        str(r.get("booking_month", "")),
                        str(r.get("order_created_month", "")),
                        int(_num(r.get("recognized_orders"))),
                        round(_num(r.get("recognized_revenue_vnd"))),
                    ]
                    for r in booking_lag
                ],
            }
        )
    top_products = list(sfa_data.get("top_b2b_products") or [])
    if top_products:
        sheets.append(
            {
                "name": "Top_San_Pham_B2B",
                "columns": ["Mã SKU", "Tên sản phẩm", "Số lượng", "Giá trị thuần (VNĐ)"],
                "rows": [
                    [
                        str(r.get("sku_code", "")),
                        str(r.get("product_name", "")),
                        int(_num(r.get("total_qty"))),
                        round(_num(r.get("order_net_value_vnd"))),
                    ]
                    for r in top_products
                ],
            }
        )

    return kpi_grid, chart, sheets


def _build_oms_visuals(
    oms_data: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    overview: list[dict[str, Any]] = list(oms_data.get("company_overview") or [])
    shops: list[dict[str, Any]] = list(oms_data.get("shops_finance") or [])
    monthly: list[dict[str, Any]] = list(oms_data.get("recent_monthly_by_platform") or [])
    if not overview and not monthly:
        return None, [], []

    total_rev = sum(_num(r.get("total_revenue")) for r in overview)
    total_recv = sum(_num(r.get("total_seller_receive_amount")) for r in overview)
    total_fee = sum(_num(r.get("total_platform_fee")) for r in overview)
    total_orders = sum(int(_num(r.get("total_orders"))) for r in overview)
    total_returns = sum(int(_num(r.get("total_return_orders"))) for r in overview)
    fee_rate = (total_fee / total_rev * 100.0) if total_rev > 0 else 0.0
    return_rate = (total_returns / total_orders * 100.0) if total_orders > 0 else 0.0
    aov = (total_rev / total_orders) if total_orders > 0 else 0.0

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Tổng quan Kinh doanh TMĐT (OMS)",
        "subtitle": f"Tổng hợp {len(overview)} pháp nhân · {len(shops)} gian hàng Shopee / TikTok",
        "source_system": "OMS",
        "metrics": [
            {
                "id": "oms_total_revenue",
                "label": "Tổng doanh thu sàn",
                "value_formatted": _fmt_vnd_compact(total_rev),
                "value_raw": round(total_rev),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": f"AOV bình quân: {_fmt_vn_number(aov)} ₫",
            },
            {
                "id": "oms_seller_receive",
                "label": "Tiền thực nhận về",
                "value_formatted": _fmt_vnd_compact(total_recv),
                "value_raw": round(total_recv),
                "delta_text": (
                    f"{_fmt_vn_number((total_recv / total_rev) * 100.0, 1)}% DT sàn"
                    if total_rev > 0
                    else None
                ),
                "delta_direction": "flat",
                "delta_tone": "positive",
                "caption": f"Phí sàn: {_fmt_vnd_compact(total_fee)}",
            },
            {
                "id": "oms_total_orders",
                "label": "Tổng đơn hàng TMĐT",
                "value_formatted": f"{_fmt_vn_number(total_orders)} đơn",
                "value_raw": total_orders,
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": (
                    f"Hoàn hàng: {_fmt_vn_number(total_returns)} đơn "
                    f"({_fmt_vn_number(return_rate, 2)}%)"
                ),
            },
            {
                "id": "oms_platform_fee_rate",
                "label": "Tỷ lệ phí sàn bình quân",
                "value_formatted": f"{_fmt_vn_number(fee_rate, 2)}%",
                "value_raw": round(fee_rate, 2),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "warning" if fee_rate > 18 else "neutral",
                "caption": f"Tổng phí: {_fmt_vnd_compact(total_fee)}",
            },
        ],
    }

    charts: list[dict[str, Any]] = []
    if monthly:
        months_asc = sorted({str(r.get("month", "")) for r in monthly if r.get("month")})[-6:]
        platforms = sorted(
            {str(r.get("platform", "")).lower() for r in monthly if r.get("platform")}
        )
        lookup: dict[tuple[str, str], float] = {}
        for row in monthly:
            ym = str(row.get("month", ""))
            plat = str(row.get("platform", "")).lower()
            lookup[(ym, plat)] = lookup.get((ym, plat), 0.0) + _num(row.get("gross_vnd"))

        plat_labels = {"shopee": "Shopee", "tiktok": "TikTok Shop", "haravan": "Haravan"}
        plat_colors = {"shopee": "#EA580C", "tiktok": "#2563EB", "haravan": "#10B981"}
        datasets = []
        for idx, plat in enumerate(platforms[:3]):
            datasets.append(
                {
                    "label": plat_labels.get(plat, plat.title()),
                    "data": [round(lookup.get((ym, plat), 0.0) / 1e6, 1) for ym in months_asc],
                    "color": plat_colors.get(plat, _CHART_PALETTE[idx % len(_CHART_PALETTE)]),
                }
            )
        if months_asc and datasets:
            charts.append(
                {
                    "kind": "inline_chart",
                    "chart_id": "oms_monthly_by_platform",
                    "title": "Doanh thu TMĐT theo Sàn & Tháng (OMS)",
                    "subtitle": f"Đơn vị: Triệu VNĐ · {len(months_asc)} tháng gần nhất",
                    "chart_type": "bar",
                    "switchable_types": ["bar", "line"],
                    "unit": "tr ₫",
                    "value_format": "vnd_million",
                    "source_system": "OMS",
                    "labels": [_fmt_month_label(ym) for ym in months_asc],
                    "datasets": datasets,
                    "footnote": None,
                }
            )

    if len(shops) >= 2:
        top_shops = shops[:7]
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "oms_top_shops",
                "title": "Top Gian hàng theo Doanh thu (OMS)",
                "subtitle": "Đơn vị: Triệu VNĐ · Lũy kế toàn kỳ",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "tr ₫",
                "value_format": "vnd_million",
                "source_system": "OMS",
                "labels": [str(s.get("shop_name") or "Shop")[:26] for s in top_shops],
                "datasets": [
                    {
                        "label": "Doanh thu sàn",
                        "data": [round(_num(s.get("total_revenue")) / 1e6, 1) for s in top_shops],
                        "color": "#2563EB",
                    },
                    {
                        "label": "Thực nhận",
                        "data": [
                            round(_num(s.get("total_seller_receive_amount")) / 1e6, 1)
                            for s in top_shops
                        ],
                        "color": "#10B981",
                    },
                ],
                "footnote": None,
            }
        )

    sheets: list[dict[str, Any]] = []
    if overview:
        sheets.append(
            {
                "name": "OMS_Tong_Quan",
                "columns": [
                    "Pháp nhân",
                    "Tổng đơn",
                    "Đơn hoàn",
                    "Tỷ lệ hoàn (%)",
                    "Doanh thu sàn (VNĐ)",
                    "Thực nhận (VNĐ)",
                    "Phí sàn (VNĐ)",
                    "Tỷ lệ phí (%)",
                ],
                "rows": [
                    [
                        str(r.get("company_name", "")),
                        int(_num(r.get("total_orders"))),
                        int(_num(r.get("total_return_orders"))),
                        round(_num(r.get("return_rate")), 2),
                        round(_num(r.get("total_revenue"))),
                        round(_num(r.get("total_seller_receive_amount"))),
                        round(_num(r.get("total_platform_fee"))),
                        round(_num(r.get("platform_fee_rate")), 2),
                    ]
                    for r in overview
                ],
            }
        )
    if shops:
        sheets.append(
            {
                "name": "OMS_Gian_Hang",
                "columns": [
                    "Gian hàng",
                    "Sàn",
                    "Số đơn",
                    "Doanh thu (VNĐ)",
                    "Thực nhận (VNĐ)",
                    "Phí sàn (VNĐ)",
                    "AOV (VNĐ)",
                ],
                "rows": [
                    [
                        str(r.get("shop_name", "")),
                        str(r.get("platform", "")),
                        int(_num(r.get("total_orders"))),
                        round(_num(r.get("total_revenue"))),
                        round(_num(r.get("total_seller_receive_amount"))),
                        round(_num(r.get("total_platform_fee"))),
                        round(_num(r.get("avg_order_value"))),
                    ]
                    for r in shops
                ],
            }
        )
    if monthly:
        sheets.append(
            {
                "name": "OMS_Thang_San",
                "columns": ["Tháng", "Sàn", "Số đơn", "Giá trị đơn (VNĐ)"],
                "rows": [
                    [
                        str(r.get("month", "")),
                        str(r.get("platform", "")),
                        int(_num(r.get("order_count"))),
                        round(_num(r.get("gross_vnd"))),
                    ]
                    for r in monthly
                ],
            }
        )

    return kpi_grid, charts, sheets


def _build_wms_supply_chain_visuals(
    message: str,
    wms_data: dict[str, Any] | None,
    supply_data: dict[str, Any] | None,
    catalog_data: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Synthesize Supply-Chain KPI Grid, compact WMS/FEFO/Replenishment Charts & Export Sheets."""
    lowered = " ".join(message.strip().lower().split())
    comp_inv = list((wms_data or {}).get("company_inventory_summary") or [])
    sellable_wh = list((wms_data or {}).get("sellable_warehouses") or [])
    non_sellable_wh = list((wms_data or {}).get("non_sellable_warehouses") or [])
    fefo_tiers = list((wms_data or {}).get("fefo_4_tier_summary") or [])
    expiring = list((wms_data or {}).get("expiring_within_180d") or [])
    res_health = (wms_data or {}).get("reservation_and_ebiz_health") or {}
    drifted_samples = list(res_health.get("drifted_lot_samples") or [])

    replenishment = list((supply_data or {}).get("replenishment_alerts") or [])
    fefo_targets = list((supply_data or {}).get("fefo_clearance_targets") or [])
    supply_counts = (supply_data or {}).get("counts") or {}

    if not comp_inv and not sellable_wh and not replenishment and not fefo_tiers:
        return _build_stock_visuals(catalog_data, wms_data)

    total_sellable_avail = sum(_num(c.get("sellable_available_qty")) for c in comp_inv)
    total_online_avail = sum(_num(c.get("kho_online_available_qty")) for c in comp_inv)
    total_non_sellable = sum(_num(c.get("non_sellable_qty")) for c in comp_inv)

    fefo_map = {str(t.get("tier") or ""): t for t in fefo_tiers}
    expired_lots = int(_num((fefo_map.get("EXPIRED") or {}).get("lot_count")))
    exp_90_lots = int(_num((fefo_map.get("URGENT_90D") or {}).get("lot_count")))
    exp_180_lots = int(_num((fefo_map.get("WARNING_180D") or {}).get("lot_count")))
    exp_180_units = _num((fefo_map.get("URGENT_90D") or {}).get("total_qty")) + _num(
        (fefo_map.get("WARNING_180D") or {}).get("total_qty")
    )

    repl_cnt = int(_num(supply_counts.get("replenishment_alerts_count")))
    conflict_cnt = int(_num(supply_counts.get("channel_conflicts_count")))
    drifted_lots = int(_num(res_health.get("drifted_lots_count")))
    stale_units = _num(res_health.get("stale_gt_7d_units"))

    metrics: list[dict[str, Any]] = [
        {
            "id": "wms_sellable_available",
            "label": "Tồn khả dụng bán được",
            "value_formatted": f"{_fmt_vn_number(total_sellable_avail)} đv",
            "value_raw": round(total_sellable_avail),
            "delta_text": f"Online: {_fmt_vn_number(total_online_avail)} đv",
            "delta_direction": "flat",
            "delta_tone": "neutral",
            "caption": f"Tách riêng {_fmt_vn_number(total_non_sellable)} đv đổi trả/hủy/sample",
        },
        {
            "id": "wms_fefo_180d",
            "label": "Cận hạn ≤ 180 ngày (FEFO)",
            "value_formatted": f"{_fmt_vn_number(exp_180_units)} đv",
            "value_raw": round(exp_180_units),
            "delta_text": f"{exp_90_lots + exp_180_lots} lô" + (f" · {expired_lots} hết hạn" if expired_lots else ""),
            "delta_direction": "flat",
            "delta_tone": "warning" if (exp_90_lots + exp_180_lots) > 0 else "positive",
            "caption": f"Khẩn ≤90N: {exp_90_lots} lô · 91–180N: {exp_180_lots} lô",
        },
    ]

    if supply_data:
        metrics.append(
            {
                "id": "supply_replenishment_alerts",
                "label": "Cần bổ sung KHO ONLINE",
                "value_formatted": f"{repl_cnt} SKU",
                "value_raw": repl_cnt,
                "delta_text": "DOS < 10 ngày" if repl_cnt > 0 else "Ổn định",
                "delta_direction": "down" if repl_cnt > 0 else "flat",
                "delta_tone": "warning" if repl_cnt > 0 else "positive",
                "caption": "Kho tổng sẵn hàng điều chuyển" if repl_cnt > 0 else "Tồn KHO ONLINE đáp ứng tốt",
            }
        )
    else:
        active_res = _num(res_health.get("active_reserved_units"))
        metrics.append(
            {
                "id": "wms_active_reserved",
                "label": "Đang giữ chỗ (Reserved)",
                "value_formatted": f"{_fmt_vn_number(active_res)} đv",
                "value_raw": round(active_res),
                "delta_text": f"{int(_num(res_health.get('active_reserved_orders')))} đơn",
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": "Đã trừ khỏi tồn khả dụng",
            }
        )

    if drifted_lots > 0 or stale_units > 0:
        metrics.append(
            {
                "id": "wms_reservation_drift",
                "label": "Giữ chỗ treo / Lệch số",
                "value_formatted": f"{drifted_lots} lô lệch",
                "value_raw": drifted_lots,
                "delta_text": f"{_fmt_vn_number(stale_units)} đv treo >7N" if stale_units > 0 else None,
                "delta_direction": "flat",
                "delta_tone": "warning",
                "caption": f"Xung đột B2B/Ecom: {conflict_cnt} SKU" if supply_data else "Cần đối soát reservation WMS",
            }
        )
    else:
        metrics.append(
            {
                "id": "supply_channel_conflicts",
                "label": "Xung đột nguồn B2B/Ecom",
                "value_formatted": f"{conflict_cnt} SKU",
                "value_raw": conflict_cnt,
                "delta_text": "Khớp SKU " + f"{_num(((supply_data or {}).get('sku_match_coverage') or {}).get('matched_pct'))}%"
                if supply_data
                else None,
                "delta_direction": "flat",
                "delta_tone": "warning" if conflict_cnt > 0 else "positive",
                "caption": "Cần phân bổ tồn ưu tiên" if conflict_cnt > 0 else "Không có xung đột kênh",
            }
        )

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Chuỗi cung ứng & Tồn kho Đa kênh (WMS × OMS × SFA)",
        "subtitle": "Tồn khả dụng bán được theo pháp nhân PIC / TH / DMC",
        "source_system": "WMS",
        "metrics": metrics[:4],
    }

    charts: list[dict[str, Any]] = []
    asks_fefo = any(w in lowered for w in ("cận date", "can date", "cận hạn", "can han", "fefo", "hết hạn", "xả tồn", "xả hàng"))
    asks_repl = any(w in lowered for w in ("cháy hàng", "chay hang", "bổ sung", "bo sung", "chuyển kho", "chuyen kho", "điều chuyển", "kho online", "dos"))

    # Chart 1: Top Warehouses by Available Stock (clearly prefixed with company_id PIC/TH/DMC)
    combined_wh = sellable_wh[:6] + non_sellable_wh[:1]
    if combined_wh:
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "wms_warehouse_distribution",
                "title": "Phân bổ Tồn kho theo Kho & Pháp nhân (WMS)",
                "subtitle": "Đơn vị: Sản phẩm khả dụng (tách rõ PIC / TH / DMC)",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "đv",
                "value_format": "count",
                "source_system": "WMS",
                "labels": [
                    f"[{w.get('company_id', '')}] {str(w.get('warehouse_code', ''))[:20]}"
                    for w in combined_wh
                ],
                "datasets": [
                    {
                        "label": "Tồn khả dụng",
                        "data": [
                            round(_num(w.get("available_qty") if w.get("is_sellable") else w.get("on_hand_qty")))
                            for w in combined_wh
                        ],
                        "color": "#0D9488",
                    }
                ],
                "footnote": "Kho đổi trả / tiêu hủy / sample không tính vào tồn bán được.",
            }
        )

    # Chart 2: Context-adaptive — Replenishment comparison OR 4-tier FEFO funnel
    if (asks_repl or (replenishment and not asks_fefo)) and replenishment:
        top_repl = replenishment[:6]
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "supply_online_replenishment",
                "title": "Top SKU Cần chuyển từ Kho Tổng → KHO ONLINE",
                "subtitle": "So sánh Tồn Online hiện tại vs Đề xuất bổ sung (21 ngày bán)",
                "chart_type": "bar",
                "switchable_types": ["horizontal_bar"],
                "unit": "đv",
                "value_format": "count",
                "source_system": "MULTI",
                "labels": [f"{r.get('sku_code', '')} ({r.get('company_id', '')})" for r in top_repl],
                "datasets": [
                    {
                        "label": "Tồn KHO ONLINE",
                        "data": [round(_num(r.get("kho_online_available"))) for r in top_repl],
                        "color": "#F59E0B",
                    },
                    {
                        "label": "Đề xuất chuyển",
                        "data": [round(_num(r.get("suggested_transfer_qty"))) for r in top_repl],
                        "color": "#2563EB",
                    },
                ],
                "footnote": "Tính từ tốc độ bán OMS 30 ngày gần nhất (đã giải nén combo/pack).",
            }
        )
    elif fefo_tiers:
        short_labels = {
            "EXPIRED": "Đã hết hạn",
            "URGENT_90D": "≤ 90 ngày",
            "WARNING_180D": "91–180 ngày",
            "WATCH_365D": "181–365 ngày",
        }
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "wms_fefo_4_tier",
                "title": "Sức khỏe Hạn dùng FEFO (4 tầng · Kho bán được)",
                "subtitle": "Đơn vị: Số lượng sản phẩm theo mốc hạn sử dụng",
                "chart_type": "bar",
                "switchable_types": [],
                "unit": "đv",
                "value_format": "count",
                "source_system": "WMS",
                "labels": [short_labels.get(str(t.get("tier")), str(t.get("tier"))) for t in fefo_tiers],
                "datasets": [
                    {
                        "label": "Số lượng tồn",
                        "data": [round(_num(t.get("total_qty"))) for t in fefo_tiers],
                        "color": "#F59E0B",
                    }
                ],
                "footnote": "Chỉ tính trên các kho bán được, không gồm kho đổi trả/tiêu hủy.",
            }
        )

    sheets: list[dict[str, Any]] = []
    if sellable_wh or non_sellable_wh:
        all_wh = sellable_wh + non_sellable_wh
        sheets.append(
            {
                "name": "Ton_Kho_Theo_Kho_WMS",
                "columns": [
                    "Pháp nhân",
                    "Mã kho",
                    "Nhóm kho",
                    "Bán được",
                    "Số SKU",
                    "Tồn thực tế",
                    "Giữ chỗ",
                    "Tồn khả dụng",
                ],
                "rows": [
                    [
                        str(w.get("company_id", "")),
                        str(w.get("warehouse_code", "")),
                        str(w.get("warehouse_role", "")),
                        "Có" if w.get("is_sellable") else "Không",
                        int(_num(w.get("sku_count"))),
                        round(_num(w.get("on_hand_qty")), 1),
                        round(_num(w.get("reserved_qty")), 1),
                        round(_num(w.get("available_qty")), 1),
                    ]
                    for w in all_wh
                ],
            }
        )
    if replenishment:
        sheets.append(
            {
                "name": "Canh_Bao_Bo_Sung_Online",
                "columns": [
                    "Pháp nhân",
                    "SKU",
                    "Tên sản phẩm",
                    "Bán OMS 30N",
                    "Tồn Online",
                    "DOS Online (ngày)",
                    "Tồn Kho Tổng",
                    "Đề xuất chuyển",
                ],
                "rows": [
                    [
                        str(r.get("company_id", "")),
                        str(r.get("sku_code", "")),
                        str(r.get("product_name", "")),
                        round(_num(r.get("oms_units_30d")), 1),
                        round(_num(r.get("kho_online_available")), 1),
                        round(_num(r.get("online_dos_days")), 1),
                        round(_num(r.get("kho_tong_available")), 1),
                        int(_num(r.get("suggested_transfer_qty"))),
                    ]
                    for r in replenishment
                ],
            }
        )
    if fefo_targets or expiring:
        source_fefo = fefo_targets if fefo_targets else expiring
        if fefo_targets:
            sheets.append(
                {
                    "name": "Ke_Hoach_Xa_FEFO_180N",
                    "columns": [
                        "Pháp nhân",
                        "SKU",
                        "Tên sản phẩm",
                        "Hạn sớm nhất",
                        "Tồn ≤180N",
                        "Bán OMS 30N",
                        "Bán SFA 30N",
                        "Dự báo dư rủi ro",
                        "Kênh xả đề xuất",
                    ],
                    "rows": [
                        [
                            str(f.get("company_id", "")),
                            str(f.get("sku_code", "")),
                            str(f.get("product_name", "")),
                            str(f.get("earliest_expiry", "")),
                            round(_num(f.get("expiring_180d_qty")), 1),
                            round(_num(f.get("oms_units_30d")), 1),
                            round(_num(f.get("sfa_units_30d")), 1),
                            round(_num(f.get("projected_at_risk_qty")), 1),
                            str(f.get("recommended_channel", "")),
                        ]
                        for f in source_fefo
                    ],
                }
            )
        else:
            sheets.append(
                {
                    "name": "Lo_Can_Han_FEFO_180N",
                    "columns": ["Pháp nhân", "SKU", "Tên sản phẩm", "Kho", "Số lô", "Hạn dùng", "Tồn kho"],
                    "rows": [
                        [
                            str(e.get("company_id", "")),
                            str(e.get("sku_code", "")),
                            str(e.get("product_name", "")),
                            str(e.get("warehouse_code", "")),
                            str(e.get("lot_no", "")),
                            str(e.get("expired_date", "")),
                            round(_num(e.get("qty")), 1),
                        ]
                        for e in source_fefo
                    ],
                }
            )
    if drifted_samples:
        sheets.append(
            {
                "name": "Lo_Lech_Reservation_WMS",
                "columns": ["Pháp nhân", "Kho", "SKU", "Số lô", "Tồn", "stock.reserved_qty", "SUM(RESERVED)", "Đơn liên quan"],
                "rows": [
                    [
                        str(d.get("company_id", "")),
                        str(d.get("warehouse_code", "")),
                        str(d.get("sku_code", "")),
                        str(d.get("lot_no", "")),
                        round(_num(d.get("qty")), 1),
                        round(_num(d.get("stock_reserved_qty")), 1),
                        round(_num(d.get("active_res_qty")), 1),
                        str(d.get("refs", "")),
                    ]
                    for d in drifted_samples
                ],
            }
        )

    return kpi_grid, charts[:2], sheets[:4]


def _build_stock_visuals(
    catalog_data: dict[str, Any] | None,
    wms_data: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    summary = (catalog_data or {}).get("catalog_summary") or {}
    brands = list((catalog_data or {}).get("top_brands_by_stock") or [])
    top_skus = list((catalog_data or {}).get("top_selling_ecom_skus") or [])
    expiring = list((wms_data or {}).get("expiring_within_180d") or [])
    low_stock = list((wms_data or {}).get("low_stock_skus_le_10") or [])

    if not summary and not brands:
        return None, [], []

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Tổng quan Tồn kho & Danh mục Sản phẩm",
        "subtitle": "Dữ liệu tồn kho đồng bộ OMS / MISA",
        "source_system": "WMS" if wms_data else "OMS",
        "metrics": [
            {
                "id": "stock_total_units",
                "label": "Tổng đơn vị tồn kho",
                "value_formatted": f"{_fmt_vn_number(_num(summary.get('total_stock_units')))} đv",
                "value_raw": round(_num(summary.get("total_stock_units"))),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": f"{int(_num(summary.get('stocked_skus')))} SKU đang có tồn",
            },
            {
                "id": "catalog_misa_products",
                "label": "Danh mục sản phẩm MISA",
                "value_formatted": f"{_fmt_vn_number(_num(summary.get('total_misa_products')))} SP",
                "value_raw": int(_num(summary.get("total_misa_products"))),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": f"{int(_num(summary.get('total_combos')))} mã combo",
            },
            {
                "id": "stock_top_brand",
                "label": "Nhóm tồn kho lớn nhất",
                "value_formatted": (
                    f"{_fmt_vn_number(_num(brands[0].get('total_stock_qty')))} đv"
                    if brands
                    else "0 đv"
                ),
                "value_raw": round(_num(brands[0].get("total_stock_qty"))) if brands else 0,
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": str(brands[0].get("brand_category", ""))[:32] if brands else "",
            },
            {
                "id": "stock_expiring_warning",
                "label": "Lô cận hạn ≤ 180 ngày",
                "value_formatted": f"{len(expiring)} lô",
                "value_raw": len(expiring),
                "delta_text": f"{len(low_stock)} SKU tồn thấp ≤10" if low_stock else None,
                "delta_direction": "flat",
                "delta_tone": "warning" if expiring else "positive",
                "caption": "Cần theo dõi FEFO đẩy bán" if expiring else "Không có lô cận hạn",
            },
        ],
    }

    charts: list[dict[str, Any]] = []
    if brands:
        top8 = brands[:8]
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "stock_top_brands",
                "title": "Top 8 Nhóm nhãn hàng theo Tồn kho",
                "subtitle": "Đơn vị: Số lượng sản phẩm tồn",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "đv",
                "value_format": "count",
                "source_system": "OMS",
                "labels": [str(b.get("brand_category") or "Khác")[:24] for b in top8],
                "datasets": [
                    {
                        "label": "Số lượng tồn",
                        "data": [round(_num(b.get("total_stock_qty"))) for b in top8],
                        "color": "#2563EB",
                    }
                ],
                "footnote": None,
            }
        )
    if top_skus:
        top8_sku = top_skus[:8]
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "ecom_top_selling_skus",
                "title": "Top 8 SKU Bán chạy nhất trên Sàn (OMS)",
                "subtitle": "Đơn vị: Triệu VNĐ · Doanh số gộp",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "tr ₫",
                "value_format": "vnd_million",
                "source_system": "OMS",
                "labels": [str(s.get("product_name") or s.get("sku") or "")[:26] for s in top8_sku],
                "datasets": [
                    {
                        "label": "Doanh số gộp",
                        "data": [round(_num(s.get("gross_sales_vnd")) / 1e6, 1) for s in top8_sku],
                        "color": "#10B981",
                    }
                ],
                "footnote": None,
            }
        )

    sheets: list[dict[str, Any]] = []
    if brands:
        sheets.append(
            {
                "name": "Ton_Kho_Thuong_Hieu",
                "columns": ["Nhóm thương hiệu", "Số SKU", "Tổng tồn kho"],
                "rows": [
                    [
                        str(b.get("brand_category", "")),
                        int(_num(b.get("sku_count"))),
                        round(_num(b.get("total_stock_qty")), 1),
                    ]
                    for b in brands
                ],
            }
        )
    if top_skus:
        sheets.append(
            {
                "name": "Top_SKU_Ban_Chay",
                "columns": ["SKU", "Tên sản phẩm", "Số lượng bán", "Doanh số gộp (VNĐ)"],
                "rows": [
                    [
                        str(s.get("sku", "")),
                        str(s.get("product_name", "")),
                        int(_num(s.get("units_sold"))),
                        round(_num(s.get("gross_sales_vnd"))),
                    ]
                    for s in top_skus
                ],
            }
        )
    if expiring:
        sheets.append(
            {
                "name": "Lo_Can_Han_180N",
                "columns": ["Mã SP", "Tên sản phẩm", "Số lô", "Hạn dùng", "Tồn kho"],
                "rows": [
                    [
                        str(e.get("product_code") or e.get("sku_code") or ""),
                        str(e.get("product_name", "")),
                        str(e.get("lot_no", "")),
                        str(e.get("expired_date", "")),
                        round(_num(e.get("qty")), 1),
                    ]
                    for e in expiring
                ],
            }
        )

    return kpi_grid, charts, sheets


def _build_office_finance_visuals(
    office_data: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    budgets = list(office_data.get("budget_plans") or [])
    expenses = list(office_data.get("expense_requests_by_status") or [])
    if not budgets and not expenses:
        return None, [], []

    approved_budgets = [b for b in budgets if str(b.get("status", "")).upper() == "APPROVED"]
    total_cap = sum(_num(b.get("approved_cap_vnd")) for b in approved_budgets)
    total_actual = sum(_num(b.get("actual_vnd")) for b in approved_budgets)
    total_committed = sum(_num(b.get("committed_vnd")) for b in approved_budgets)
    used_pct = ((total_actual + total_committed) / total_cap * 100.0) if total_cap > 0 else 0.0

    exp_map = {str(e.get("status", "")).upper(): e for e in expenses}
    pending = exp_map.get("PENDING") or {}
    paid = exp_map.get("PAID") or {}

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Ngân sách & Đề xuất Chi phí (Office Finance)",
        "subtitle": f"{len(approved_budgets)} kế hoạch ngân sách đã duyệt · Dữ liệu thật Office",
        "source_system": "OFFICE",
        "metrics": [
            {
                "id": "office_budget_cap",
                "label": "Hạn mức ngân sách duyệt",
                "value_formatted": _fmt_vnd_compact(total_cap),
                "value_raw": round(total_cap),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": f"{len(approved_budgets)} kế hoạch hiệu lực",
            },
            {
                "id": "office_budget_used",
                "label": "Thực chi + Cam kết",
                "value_formatted": _fmt_vnd_compact(total_actual + total_committed),
                "value_raw": round(total_actual + total_committed),
                "delta_text": f"{_fmt_vn_number(used_pct, 1)}% hạn mức",
                "delta_direction": "flat",
                "delta_tone": "warning" if used_pct > 80 else "positive",
                "caption": f"Thực chi: {_fmt_vnd_compact(total_actual)}",
            },
            {
                "id": "office_pending_expenses",
                "label": "Đề xuất chi chờ duyệt",
                "value_formatted": _fmt_vnd_compact(_num(pending.get("total_amount_vnd"))),
                "value_raw": round(_num(pending.get("total_amount_vnd"))),
                "delta_text": f"{int(_num(pending.get('request_count')))} phiếu",
                "delta_direction": "flat",
                "delta_tone": "warning" if _num(pending.get("request_count")) > 0 else "neutral",
                "caption": "Đang trong luồng phê duyệt",
            },
            {
                "id": "office_paid_expenses",
                "label": "Đề xuất đã thanh toán",
                "value_formatted": _fmt_vnd_compact(_num(paid.get("total_amount_vnd"))),
                "value_raw": round(_num(paid.get("total_amount_vnd"))),
                "delta_text": f"{int(_num(paid.get('request_count')))} phiếu",
                "delta_direction": "flat",
                "delta_tone": "positive",
                "caption": "Đã giải ngân hoàn tất",
            },
        ],
    }

    charts: list[dict[str, Any]] = []
    if expenses:
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "office_expenses_by_status",
                "title": "Cơ cấu Đề xuất Chi phí theo Trạng thái",
                "subtitle": "Đơn vị: Triệu VNĐ · Picare Office",
                "chart_type": "doughnut",
                "switchable_types": [],
                "unit": "tr ₫",
                "value_format": "vnd_million",
                "source_system": "OFFICE",
                "labels": [
                    _EXPENSE_STATUS_LABELS.get(
                        str(e.get("status", "")).upper(), str(e.get("status"))
                    )
                    for e in expenses
                ],
                "datasets": [
                    {
                        "label": "Giá trị đề xuất",
                        "data": [round(_num(e.get("total_amount_vnd")) / 1e6, 1) for e in expenses],
                        "colors": _CHART_PALETTE[: len(expenses)],
                    }
                ],
                "footnote": None,
            }
        )
    if budgets:
        top_b = budgets[:6]
        charts.append(
            {
                "kind": "inline_chart",
                "chart_id": "office_budget_plans",
                "title": "Hạn mức vs Thực chi theo Kế hoạch Ngân sách",
                "subtitle": "Đơn vị: Triệu VNĐ · Top kế hoạch mới nhất",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "tr ₫",
                "value_format": "vnd_million",
                "source_system": "OFFICE",
                "labels": [str(b.get("title") or b.get("plan_code") or "")[:24] for b in top_b],
                "datasets": [
                    {
                        "label": "Hạn mức duyệt",
                        "data": [round(_num(b.get("approved_cap_vnd")) / 1e6, 1) for b in top_b],
                        "color": "#2563EB",
                    },
                    {
                        "label": "Thực chi + Cam kết",
                        "data": [
                            round(
                                (_num(b.get("actual_vnd")) + _num(b.get("committed_vnd"))) / 1e6,
                                1,
                            )
                            for b in top_b
                        ],
                        "color": "#F59E0B",
                    },
                ],
                "footnote": None,
            }
        )

    sheets: list[dict[str, Any]] = []
    if budgets:
        sheets.append(
            {
                "name": "Ke_Hoach_Ngan_Sach",
                "columns": [
                    "Mã KH",
                    "Tiêu đề",
                    "Phòng ban",
                    "Năm/Tháng",
                    "Trạng thái",
                    "Hạn mức (VNĐ)",
                    "Cam kết (VNĐ)",
                    "Thực chi (VNĐ)",
                ],
                "rows": [
                    [
                        str(b.get("plan_code", "")),
                        str(b.get("title", "")),
                        str(b.get("department", "")),
                        (
                            f"{b.get('fiscal_year', '')}-M"
                            f"{b.get('fiscal_month') or b.get('fiscal_quarter') or ''}"
                        ),
                        str(b.get("status", "")),
                        round(_num(b.get("approved_cap_vnd"))),
                        round(_num(b.get("committed_vnd"))),
                        round(_num(b.get("actual_vnd"))),
                    ]
                    for b in budgets
                ],
            }
        )
    if expenses:
        sheets.append(
            {
                "name": "Tong_Hop_Chi_Phi",
                "columns": ["Trạng thái", "Số phiếu", "Tổng giá trị (VNĐ)"],
                "rows": [
                    [
                        _EXPENSE_STATUS_LABELS.get(
                            str(e.get("status", "")).upper(), str(e.get("status", ""))
                        ),
                        int(_num(e.get("request_count"))),
                        round(_num(e.get("total_amount_vnd"))),
                    ]
                    for e in expenses
                ],
            }
        )

    return kpi_grid, charts, sheets


def _build_org_visuals(
    org_data: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    depts = list(org_data.get("departments") or [])
    headcount_rows = list(org_data.get("members_headcount_summary") or [])
    if not depts:
        return None, [], []

    total_members = sum(int(_num(r.get("headcount"))) for r in headcount_rows) or sum(
        int(_num(d.get("member_count"))) for d in depts
    )
    active_members = sum(
        int(_num(r.get("headcount")))
        for r in headcount_rows
        if str(r.get("status", "")).upper() in {"ACTIVE", "WORKING", "OFFICIAL"}
    )
    top_dept = depts[0] if depts else {}

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Cơ cấu Tổ chức & Nhân sự (Office)",
        "subtitle": "Dữ liệu nhân sự & phòng ban trực tiếp từ Picare Office",
        "source_system": "OFFICE",
        "metrics": [
            {
                "id": "org_dept_count",
                "label": "Tổng số phòng ban",
                "value_formatted": f"{len(depts)} phòng",
                "value_raw": len(depts),
                "delta_text": None,
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": f"Lớn nhất: {top_dept.get('department_name', '')}",
            },
            {
                "id": "org_total_members",
                "label": "Tổng nhân sự hệ thống",
                "value_formatted": f"{_fmt_vn_number(total_members)} người",
                "value_raw": total_members,
                "delta_text": (
                    f"{_fmt_vn_number(active_members)} đang hoạt động"
                    if active_members > 0
                    else None
                ),
                "delta_direction": "flat",
                "delta_tone": "positive",
                "caption": "Theo bảng hồ sơ nhân sự Office",
            },
        ],
    }

    top_depts = [d for d in depts if _num(d.get("member_count")) > 0][:10]
    charts = (
        [
            {
                "kind": "inline_chart",
                "chart_id": "office_departments_headcount",
                "title": "Phân bổ Nhân sự theo Phòng ban",
                "subtitle": "Đơn vị: Thành viên",
                "chart_type": "horizontal_bar",
                "switchable_types": [],
                "unit": "người",
                "value_format": "count",
                "source_system": "OFFICE",
                "labels": [str(d.get("department_name", ""))[:24] for d in top_depts],
                "datasets": [
                    {
                        "label": "Số thành viên",
                        "data": [int(_num(d.get("member_count"))) for d in top_depts],
                        "color": "#2563EB",
                    }
                ],
                "footnote": None,
            }
        ]
        if top_depts
        else []
    )

    sheets = [
        {
            "name": "Phong_Ban_Office",
            "columns": ["Phòng ban", "Số thành viên"],
            "rows": [
                [str(d.get("department_name", "")), int(_num(d.get("member_count")))]
                for d in depts
            ],
        }
    ]
    return kpi_grid, charts, sheets


def _build_sfa_shipping_visuals(
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Synthesize KPI grid, carrier/stuck-audit bar chart & export sheets for SFA × WMS shipping."""
    stuck = payload.get("stuck_shipping_audit")
    carriers = payload.get("sfa_carrier_breakdown") or []
    if not carriers and not isinstance(stuck, dict):
        return None, [], []

    if isinstance(stuck, dict):
        sfa_cnt = int(_num(stuck.get("sfa_shipping_total_count")))
        sfa_val = _num(stuck.get("sfa_shipping_total_value_vnd"))
        wms_transit_cnt = int(_num(stuck.get("wms_in_transit_total_count")))
        mismatch_cnt = int(_num(stuck.get("sfa_wms_sync_mismatch_count")))
        window_label = str(stuck.get("filter_window") or "Lũy kế hiện tại")
        by_wms_st = stuck.get("sfa_shipping_by_wms_status") or {}

        kpi_grid = {
            "kind": "kpi_grid",
            "title": f"Đối soát Đơn SFA Treo Giao Hàng ({window_label})",
            "subtitle": "Đối chiếu trực tiếp bảng order (SFA) ↔ shipping_order (WMS)",
            "source_system": "WMS",
            "items": [
                {
                    "id": "sfa_stuck_total",
                    "label": "Đơn SFA treo SHIPPING",
                    "value_formatted": f"{_fmt_vn_number(sfa_cnt)} đơn",
                    "value_raw": sfa_cnt,
                    "delta_text": window_label,
                    "delta_direction": "flat",
                    "delta_tone": "warning" if sfa_cnt > 0 else "positive",
                    "caption": "Trạng thái SHIPPING trên SFA",
                },
                {
                    "id": "sfa_stuck_value",
                    "label": "Giá trị đơn SFA treo",
                    "value_formatted": _fmt_vnd_compact(sfa_val),
                    "value_raw": sfa_val,
                    "delta_text": "Chưa kết chuyển hoàn tất",
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": "Tổng total_amount các đơn đang treo",
                },
                {
                    "id": "wms_stuck_in_transit",
                    "label": "Vận đơn WMS IN_TRANSIT",
                    "value_formatted": f"{_fmt_vn_number(wms_transit_cnt)} đơn",
                    "value_raw": wms_transit_cnt,
                    "delta_text": f"Thêm {_fmt_vn_number(int(_num(stuck.get('wms_created_count_in_window'))))} đơn CREATED",
                    "delta_direction": "flat",
                    "delta_tone": "warning" if wms_transit_cnt > 0 else "positive",
                    "caption": "Thực sự đang vận chuyển trên WMS",
                },
                {
                    "id": "sfa_wms_sync_mismatch",
                    "label": "Lệch đồng bộ WMS → SFA",
                    "value_formatted": f"{_fmt_vn_number(mismatch_cnt)} đơn",
                    "value_raw": mismatch_cnt,
                    "delta_text": "Đã DELIVERED/CANCELLED/RETURNED bên WMS",
                    "delta_direction": "down" if mismatch_cnt > 0 else "flat",
                    "delta_tone": "negative" if mismatch_cnt > 0 else "positive",
                    "caption": "Cần đối soát & cập nhật lại trạng thái SFA",
                },
            ],
        }

        st_labels = list(by_wms_st.keys())[:8]
        charts: list[dict[str, Any]] = []
        if st_labels:
            charts.append(
                {
                    "kind": "inline_chart",
                    "chart_id": "sfa_stuck_by_wms_status",
                    "title": f"Phân rã {sfa_cnt} Đơn SFA SHIPPING theo Trạng thái WMS",
                    "subtitle": window_label,
                    "chart_type": "horizontal_bar",
                    "switchable_types": ["bar"],
                    "unit": "đơn",
                    "value_format": "count",
                    "source_system": "WMS",
                    "labels": st_labels,
                    "datasets": [
                        {
                            "label": "Số đơn SFA",
                            "data": [int(_num(by_wms_st[k])) for k in st_labels],
                            "color": "#F59E0B",
                        }
                    ],
                    "footnote": "Đối chiếu mã đơn SFA (SHIPPING) với bản ghi shipping_order tương ứng trên WMS.",
                }
            )

        sfa_rows_list = stuck.get("sfa_shipping_orders") or []
        wms_rows_list = stuck.get("wms_in_transit_orders") or []
        sheets: list[dict[str, Any]] = []
        if sfa_rows_list:
            sheets.append(
                {
                    "name": "Don_SFA_Treo_SHIPPING",
                    "columns": [
                        "Mã đơn SFA",
                        "Ngày tạo",
                        "Pháp nhân",
                        "Khách hàng",
                        "Giá trị đơn (VND)",
                        "Trạng thái WMS",
                        "Đơn vị vận chuyển",
                        "Mã vận đơn",
                        "Cước WMS (VND)",
                    ],
                    "rows": [
                        [
                            str(r.get("order_id") or ""),
                            str(r.get("date") or ""),
                            str(r.get("co") or ""),
                            str(r.get("cust") or ""),
                            int(_num(r.get("amt"))),
                            str(r.get("wms_st") or ""),
                            str(r.get("car") or ""),
                            str(r.get("trk") or r.get("order_id") or ""),
                            int(_num(r.get("fee"))),
                        ]
                        for r in sfa_rows_list
                    ],
                }
            )
        if wms_rows_list:
            sheets.append(
                {
                    "name": "Van_Don_WMS_IN_TRANSIT",
                    "columns": [
                        "Mã đơn nguồn",
                        "Ngày tạo",
                        "Pháp nhân",
                        "Đơn vị vận chuyển",
                        "Mã vận đơn",
                        "Người nhận",
                        "Trạng thái WMS",
                        "Trạng thái SFA",
                        "Cước WMS (VND)",
                    ],
                    "rows": [
                        [
                            str(r.get("order_id") or ""),
                            str(r.get("date") or ""),
                            str(r.get("co") or ""),
                            str(r.get("car") or ""),
                            str(r.get("trk") or r.get("order_id") or ""),
                            str(r.get("cust") or ""),
                            str(r.get("wms_st") or "IN_TRANSIT"),
                            str(r.get("sfa_st") or ""),
                            int(_num(r.get("fee"))),
                        ]
                        for r in wms_rows_list
                    ],
                }
            )
        return kpi_grid, charts, sheets

    total_shipments = int(_num(payload.get("total_sfa_wms_shipments"))) or sum(
        int(_num(c.get("total_shipments"))) for c in carriers
    )
    total_delivered = sum(int(_num(c.get("delivered"))) for c in carriers)
    total_active = sum(int(_num(c.get("active_shipments"))) for c in carriers)
    total_fee = sum(_num(c.get("active_fee_vnd")) for c in carriers)
    delivered_pct = round((total_delivered / total_active) * 100, 1) if total_active > 0 else 0.0
    top_carrier = carriers[0]

    kpi_items = [
        {
            "id": "sfa_ship_total",
            "label": "Tổng vận đơn SFA (WMS)",
            "value_formatted": f"{_fmt_vn_number(total_shipments)} đơn",
            "value_raw": total_shipments,
            "delta_text": f"{len(carriers)} đơn vị giao vận",
            "delta_direction": "flat",
            "delta_tone": "neutral",
            "caption": "Liên kết trực tiếp SFA ↔ WMS",
        },
        {
            "id": "sfa_ship_delivered",
            "label": "Đã giao thành công",
            "value_formatted": f"{_fmt_vn_number(total_delivered)} đơn",
            "value_raw": total_delivered,
            "delta_text": f"Tỷ lệ giao đạt {delivered_pct:.1f}%".replace(".", ","),
            "delta_direction": "up" if delivered_pct >= 80 else "flat",
            "delta_tone": "positive" if delivered_pct >= 80 else "warning",
            "caption": f"Trên {_fmt_vn_number(total_active)} vận đơn hiệu lực",
        },
        {
            "id": "sfa_ship_top_carrier",
            "label": "Đơn vị chủ lực",
            "value_formatted": str(top_carrier.get("carrier_name") or top_carrier.get("carrier_code") or ""),
            "value_raw": int(_num(top_carrier.get("total_shipments"))),
            "delta_text": f"{_fmt_vn_number(int(_num(top_carrier.get('total_shipments'))))} đơn ({top_carrier.get('share_pct', 0)}%)",
            "delta_direction": "flat",
            "delta_tone": "positive",
            "caption": "Chiếm tỷ trọng cao nhất",
        },
        {
            "id": "sfa_ship_fee",
            "label": "Tổng cước vận chuyển",
            "value_formatted": _fmt_vnd_compact(total_fee),
            "value_raw": total_fee,
            "delta_text": "Không tính vận đơn đã hủy",
            "delta_direction": "flat",
            "delta_tone": "neutral",
            "caption": "Viettel Post · 247 Express · Chành xe",
        },
    ]

    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Tổng quan Giao vận SFA × WMS",
        "subtitle": "Phân bổ theo đơn vị vận chuyển trên WMS",
        "source_system": "WMS",
        "items": kpi_items,
    }

    charts = [
        {
            "kind": "inline_chart",
            "chart_id": "sfa_wms_shipping_carriers",
            "title": "Số lượng Vận đơn SFA theo Đơn vị Vận chuyển",
            "subtitle": "Đơn vị: Vận đơn (WMS)",
            "chart_type": "horizontal_bar",
            "switchable_types": ["bar"],
            "unit": "đơn",
            "value_format": "count",
            "source_system": "WMS",
            "labels": [
                str(c.get("carrier_name") or c.get("carrier_code") or "")[:28]
                for c in carriers[:6]
            ],
            "datasets": [
                {
                    "label": "Tổng vận đơn",
                    "data": [int(_num(c.get("total_shipments"))) for c in carriers[:6]],
                    "color": "#2563EB",
                },
                {
                    "label": "Đã giao thành công",
                    "data": [int(_num(c.get("delivered"))) for c in carriers[:6]],
                    "color": "#10B981",
                },
            ],
            "footnote": "Dữ liệu trực tiếp từ bảng shipping_order trên Picare WMS cho các đơn SFA (SF-/LC-/LCO-).",
        }
    ]

    sheets = [
        {
            "name": "Don_Vi_Van_Chuyen_SFA",
            "columns": [
                "Đơn vị vận chuyển",
                "Hình thức",
                "Tổng vận đơn",
                "Tỷ trọng (%)",
                "Đã giao",
                "Đang giao",
                "Mới tạo",
                "Giao lỗi / Hoàn",
                "Đã hủy",
                "Tỷ lệ giao (%)",
                "Tổng cước (VND)",
            ],
            "rows": [
                [
                    str(c.get("carrier_name") or c.get("carrier_code") or ""),
                    str(c.get("delivery_method_vi") or ""),
                    int(_num(c.get("total_shipments"))),
                    float(_num(c.get("share_pct"))),
                    int(_num(c.get("delivered"))),
                    int(_num(c.get("in_transit"))),
                    int(_num(c.get("created"))),
                    int(_num(c.get("delivery_failed"))) + int(_num(c.get("returned"))),
                    int(_num(c.get("cancelled"))),
                    float(_num(c.get("delivered_rate_pct"))),
                    int(_num(c.get("active_fee_vnd"))),
                ]
                for c in carriers
            ],
        }
    ]
    return kpi_grid, charts, sheets


def _build_brand_drilldown_visuals(
    message: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Build KPI grid, inline chart & multi-sheet Excel export for `brand_and_sfa_orders`."""
    lowered = " ".join((message or "").strip().lower().split())
    mode = str(payload.get("mode") or "")

    if mode == "brand_360_and_orders":
        brand = str(payload.get("brand") or "Nhãn hàng").strip()
        safe_slug = re.sub(r"[^a-zA-Z0-9]+", "_", brand).strip("_")[:18] or "Brand"
        kpi = payload.get("brand_kpi_summary") or {}
        skus = (
            payload.get("_export_all_skus")
            or payload.get("sku_inventory_velocity_and_po_plan")
            or []
        )
        all_orders = (
            payload.get("_export_all_sfa_orders")
            or payload.get("sfa_orders_list")
            or []
        )
        oms_orders = payload.get("oms_orders_sample") or []

        sfa_recog = _num(kpi.get("sfa_recognized_net_revenue_vnd"))
        sfa_active = _num(kpi.get("sfa_active_brand_line_net_vnd"))
        sfa_pipeline = _num(kpi.get("sfa_pipeline_unrecognized_vnd"))
        sfa_returned = _num(kpi.get("sfa_brand_returned_vnd"))
        sfa_active_orders = int(_num(kpi.get("sfa_active_orders")))
        sfa_recog_orders = int(_num(kpi.get("sfa_recognized_orders")))
        sfa_cancelled_orders = int(_num(kpi.get("sfa_cancelled_orders")))
        sfa_paid = int(_num(kpi.get("sfa_paid_qty")))
        sfa_gift = int(_num(kpi.get("sfa_gift_qty")))
        sfa_outflow = int(_num(kpi.get("sfa_total_outflow_qty")))
        oms_qty = int(_num(kpi.get("oms_total_qty")))
        oms_gross = _num(kpi.get("oms_gross_revenue_vnd"))
        wms_avail = _num(kpi.get("wms_sellable_available_qty"))
        wms_reserved = _num(kpi.get("wms_reserved_qty"))
        wms_sku_cnt = int(_num(kpi.get("wms_sku_count")))
        urgent_po = list(kpi.get("urgent_po_skus") or [])

        kpi_grid: dict[str, Any] = {
            "kind": "kpi_grid",
            "title": f"Tổng quan Nhãn hàng {brand} (SFA × OMS × WMS)",
            "subtitle": "Truy vấn trực tiếp dữ liệu đơn hàng, doanh số & tồn kho theo từng SKU",
            "source_system": "MULTI",
            "metrics": [
                {
                    "id": "brand_sfa_recognized",
                    "label": "Doanh thu ghi nhận SFA",
                    "value_formatted": _fmt_vnd_compact(sfa_recog),
                    "value_raw": sfa_recog,
                    "delta_text": f"{sfa_recog_orders}/{sfa_active_orders} đơn đã chốt",
                    "delta_direction": "up" if sfa_recog > 0 else "flat",
                    "delta_tone": "positive" if sfa_recog > 0 else "neutral",
                    "caption": f"Hàng trả: {_fmt_vnd_compact(sfa_returned)}",
                },
                {
                    "id": "brand_sfa_active_value",
                    "label": "Giá trị đơn bán SFA",
                    "value_formatted": _fmt_vnd_compact(sfa_active),
                    "value_raw": sfa_active,
                    "delta_text": f"Chờ chốt: {_fmt_vnd_compact(sfa_pipeline)}",
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"{sfa_active_orders} đơn hiệu lực · {sfa_cancelled_orders} đơn hủy",
                },
                {
                    "id": "brand_total_outflow",
                    "label": "Tổng xuất (Bán + Tặng)",
                    "value_formatted": f"{_fmt_vn_number(sfa_outflow)} SP",
                    "value_raw": sfa_outflow,
                    "delta_text": f"{_fmt_vn_number(sfa_paid)} bán + {_fmt_vn_number(sfa_gift)} tặng",
                    "delta_direction": "flat",
                    "delta_tone": "neutral",
                    "caption": f"OMS: {_fmt_vn_number(oms_qty)} SP ({_fmt_vnd_compact(oms_gross)})",
                },
                {
                    "id": "brand_wms_available",
                    "label": "Tồn khả dụng WMS",
                    "value_formatted": f"{_fmt_vn_number(wms_avail)} đv",
                    "value_raw": wms_avail,
                    "delta_text": (
                        f"Cần nhập gấp: {len(urgent_po)} SKU"
                        if urgent_po
                        else "Đủ tồn an toàn"
                    ),
                    "delta_direction": "down" if urgent_po else "up",
                    "delta_tone": "negative" if urgent_po else "positive",
                    "caption": f"{wms_sku_cnt} SKU · Giữ chỗ: {_fmt_vn_number(wms_reserved)} đv",
                },
            ],
        }

        wants_po_chart = any(
            k in lowered
            for k in (
                "nhập hàng",
                "nhap hang",
                "kế hoạch nhập",
                "ke hoach nhap",
                "đặt po",
                "dat po",
                "tồn kho",
                "ton kho",
                "tồn khả dụng",
                "ton kha dung",
                "dos",
            )
        )
        charts: list[dict[str, Any]] = []
        active_skus = [r for r in skus if r.get("po_priority") != "INACTIVE_NO_STOCK"]
        if active_skus:
            if wants_po_chart:
                top_po = active_skus[:8]
                charts.append(
                    {
                        "kind": "inline_chart",
                        "chart_id": f"brand_po_stock_vs_outflow_{safe_slug.lower()}",
                        "title": f"Tồn WMS vs Xuất 30N (Bán+Tặng) · {brand}",
                        "subtitle": "Ưu tiên các mã sắp cạn tồn cần đặt PO trước",
                        "chart_type": "horizontal_bar",
                        "switchable_types": ["bar"],
                        "unit": "SP",
                        "value_format": "count",
                        "source_system": "WMS",
                        "labels": [str(r.get("sku_code") or "") for r in top_po],
                        "datasets": [
                            {
                                "label": "Tồn khả dụng WMS",
                                "data": [round(_num(r.get("sellable_available_qty")), 1) for r in top_po],
                                "color": "#2563EB",
                            },
                            {
                                "label": "Xuất 30N (bán+tặng)",
                                "data": [
                                    int(_num(r.get("sfa_recent_30d_outflow_qty")))
                                    for r in top_po
                                ],
                                "color": "#F59E0B",
                            },
                        ],
                        "footnote": "Xuất kho 30N bao gồm cả hàng bán tính tiền và hàng tặng khuyến mãi trên SFA.",
                    }
                )
            else:
                top_rev = sorted(
                    active_skus,
                    key=lambda r: -_num(r.get("sfa_active_net_vnd")),
                )[:8]
                if any(_num(r.get("sfa_active_net_vnd")) > 0 for r in top_rev):
                    charts.append(
                        {
                            "kind": "inline_chart",
                            "chart_id": f"brand_sfa_revenue_by_sku_{safe_slug.lower()}",
                            "title": f"Doanh số SFA theo SKU · {brand}",
                            "subtitle": "So sánh giá trị đơn bán hiệu lực & doanh thu đã ghi nhận (VND)",
                            "chart_type": "horizontal_bar",
                            "switchable_types": ["bar"],
                            "unit": "VND",
                            "value_format": "currency",
                            "source_system": "SFA",
                            "labels": [str(r.get("sku_code") or "") for r in top_rev],
                            "datasets": [
                                {
                                    "label": "Giá trị đơn bán",
                                    "data": [int(_num(r.get("sfa_active_net_vnd"))) for r in top_rev],
                                    "color": "#2563EB",
                                },
                                {
                                    "label": "DT đã ghi nhận",
                                    "data": [int(_num(r.get("sfa_recognized_net_vnd"))) for r in top_rev],
                                    "color": "#10B981",
                                },
                            ],
                            "footnote": "Số liệu dòng sản phẩm thực tế không tính đơn đã hủy (CANCELLED).",
                        }
                    )

        sheets: list[dict[str, Any]] = []
        if active_skus:
            sheets.append(
                {
                    "name": f"SKU_PO_{safe_slug}"[:31],
                    "columns": [
                        "Mã SKU",
                        "Tên sản phẩm",
                        "Tồn khả dụng WMS",
                        "Kho Tổng",
                        "Kho Online",
                        "Kho Khách sỉ",
                        "Giữ chỗ",
                        "HSD sớm nhất",
                        "SL bán SFA",
                        "SL tặng SFA",
                        "Xuất 30N (bán+tặng)",
                        "Giá trị bán SFA (VND)",
                        "DT ghi nhận SFA (VND)",
                        "SL OMS",
                        "DT OMS (VND)",
                        "DOS (ngày)",
                        "Mức ưu tiên PO",
                        "Đề xuất nhập 60N",
                    ],
                    "rows": [
                        [
                            str(r.get("sku_code") or ""),
                            str(r.get("product_name") or ""),
                            round(_num(r.get("sellable_available_qty")), 1),
                            round(_num(r.get("kho_tong_avail")), 1),
                            round(_num(r.get("kho_online_avail")), 1),
                            round(_num(r.get("kho_b2b_avail")), 1),
                            round(_num(r.get("reserved_qty")), 1),
                            str(r.get("earliest_expiry") or "—"),
                            int(_num(r.get("sfa_paid_qty"))),
                            int(_num(r.get("sfa_gift_qty"))),
                            int(_num(r.get("sfa_recent_30d_outflow_qty"))),
                            int(_num(r.get("sfa_active_net_vnd"))),
                            int(_num(r.get("sfa_recognized_net_vnd"))),
                            int(_num(r.get("oms_total_qty"))),
                            int(_num(r.get("oms_gross_vnd"))),
                            r.get("dos_days") if r.get("dos_days") is not None else "—",
                            str(r.get("po_priority") or "OK"),
                            int(_num(r.get("suggested_po_qty_60d"))),
                        ]
                        for r in active_skus
                    ],
                }
            )
        if all_orders:
            sheets.append(
                {
                    "name": f"Don_SFA_{safe_slug}"[:31],
                    "columns": [
                        "Mã đơn SFA",
                        "Ngày đặt",
                        "Trạng thái",
                        "Đã ghi nhận DT",
                        "Khách hàng",
                        "Team Sales",
                        "SL bán",
                        "SL tặng",
                        f"Giá trị {brand} (VND)",
                        "Tổng đơn (VND)",
                        "Chi tiết SKU",
                    ],
                    "rows": [
                        [
                            str(o.get("id") or ""),
                            str(o.get("date") or ""),
                            str(o.get("st") or ""),
                            "Đã chốt" if o.get("recog") else "Chưa chốt",
                            str(o.get("cust") or ""),
                            str(o.get("team") or ""),
                            int(_num(o.get("paid_qty"))),
                            int(_num(o.get("gift_qty"))),
                            int(_num(o.get("brand_vnd"))),
                            int(_num(o.get("order_vnd"))),
                            str(o.get("skus") or ""),
                        ]
                        for o in all_orders
                    ],
                }
            )
        if oms_orders:
            sheets.append(
                {
                    "name": f"Don_OMS_{safe_slug}"[:31],
                    "columns": [
                        "Mã đơn OMS",
                        "Sàn",
                        "Gian hàng",
                        "Ngày bán",
                        "Trạng thái",
                        "SKU",
                        "SL",
                        "Doanh thu (VND)",
                    ],
                    "rows": [
                        [
                            str(o.get("order_id") or ""),
                            str(o.get("platform") or ""),
                            str(o.get("shop") or ""),
                            str(o.get("date") or ""),
                            str(o.get("status") or ""),
                            str(o.get("sku") or ""),
                            int(_num(o.get("qty"))),
                            int(_num(o.get("gross_vnd"))),
                        ]
                        for o in oms_orders
                    ],
                }
            )
        return kpi_grid, charts, sheets

    # Mode B: General SFA brand leaderboard & filtered orders
    leaderboard = payload.get("sfa_brand_leaderboard") or []
    recent_orders = payload.get("sfa_orders_list") or []
    if not leaderboard:
        return None, [], []

    total_top_active = sum(_num(r.get("active_net_vnd")) for r in leaderboard)
    total_top_recog = sum(_num(r.get("recognized_net_vnd")) for r in leaderboard)
    top1 = leaderboard[0]
    kpi_grid = {
        "kind": "kpi_grid",
        "title": "Xếp hạng Nhãn hàng B2B (SFA)",
        "subtitle": f"Top {len(leaderboard)} nhãn hàng dẫn đầu theo giá trị đơn bán không hủy",
        "source_system": "SFA",
        "metrics": [
            {
                "id": "sfa_brands_top1",
                "label": f"Dẫn đầu: {top1.get('brand')}",
                "value_formatted": _fmt_vnd_compact(_num(top1.get("active_net_vnd"))),
                "value_raw": _num(top1.get("active_net_vnd")),
                "delta_text": f"{int(_num(top1.get('active_orders')))} đơn hiệu lực",
                "delta_direction": "up",
                "delta_tone": "positive",
                "caption": f"Ghi nhận: {_fmt_vnd_compact(_num(top1.get('recognized_net_vnd')))}",
            },
            {
                "id": "sfa_brands_total_active",
                "label": f"Tổng Top {len(leaderboard)} nhãn",
                "value_formatted": _fmt_vnd_compact(total_top_active),
                "value_raw": total_top_active,
                "delta_text": f"Đã chốt: {_fmt_vnd_compact(total_top_recog)}",
                "delta_direction": "flat",
                "delta_tone": "neutral",
                "caption": "Dữ liệu đơn hàng SFA trực tiếp",
            },
        ],
    }
    top8 = leaderboard[:8]
    charts = [
        {
            "kind": "inline_chart",
            "chart_id": "sfa_brand_leaderboard_chart",
            "title": "Top Nhãn hàng theo Doanh số SFA",
            "subtitle": "Giá trị đơn bán không hủy & Doanh thu đã ghi nhận (VND)",
            "chart_type": "horizontal_bar",
            "switchable_types": ["bar"],
            "unit": "VND",
            "value_format": "currency",
            "source_system": "SFA",
            "labels": [str(r.get("brand") or "")[:20] for r in top8],
            "datasets": [
                {
                    "label": "Giá trị đơn bán",
                    "data": [int(_num(r.get("active_net_vnd"))) for r in top8],
                    "color": "#2563EB",
                },
                {
                    "label": "DT ghi nhận",
                    "data": [int(_num(r.get("recognized_net_vnd"))) for r in top8],
                    "color": "#10B981",
                },
            ],
            "footnote": "Dữ liệu trực tiếp từ bảng order_detail & sale_tracking trên Picare SFA.",
        }
    ]
    sheets = [
        {
            "name": "Top_Nhan_Hang_SFA",
            "columns": [
                "Nhãn hàng",
                "Đơn hiệu lực",
                "SL bán",
                "SL tặng",
                "Giá trị đơn bán (VND)",
                "DT ghi nhận (VND)",
            ],
            "rows": [
                [
                    str(r.get("brand") or ""),
                    int(_num(r.get("active_orders"))),
                    int(_num(r.get("paid_qty"))),
                    int(_num(r.get("gift_qty"))),
                    int(_num(r.get("active_net_vnd"))),
                    int(_num(r.get("recognized_net_vnd"))),
                ]
                for r in leaderboard
            ],
        }
    ]
    if recent_orders:
        sheets.append(
            {
                "name": "Don_SFA_Gan_Nhat",
                "columns": ["Mã đơn", "Ngày đặt", "Trạng thái", "Khách hàng", "Team", "Tổng đơn (VND)", "Nhãn hàng"],
                "rows": [
                    [
                        str(o.get("id") or ""),
                        str(o.get("date") or ""),
                        str(o.get("st") or ""),
                        str(o.get("cust") or ""),
                        str(o.get("team") or ""),
                        int(_num(o.get("order_vnd"))),
                        str(o.get("brands") or ""),
                    ]
                    for o in recent_orders
                ],
            }
        )
    return kpi_grid, charts, sheets


def build_enterprise_visual_bundle(
    *,
    message: str,
    tool_results: list[EnterpriseToolExecution],
    response_mode: str,
    has_entity_cards: bool,
    allow_visuals: bool = True,
    decision_needs_charts: float | None = None,
) -> AnalyticsVisualBundle:
    """
    Deterministically synthesize verified KPI Cards, Inline Mini Charts, and Export Cards
    from successful read-only Enterprise DB executions — strictly opt-in so charts ONLY
    appear when the user genuinely needs visual analytics, comparisons, or trends.
    """
    if not allow_visuals or response_mode in {"greeting", "self_intro", "empathy_chat"}:
        return AnalyticsVisualBundle()

    lowered = " ".join(message.strip().lower().split())
    explicit_chart = wants_explicit_chart(lowered)
    wants_export = wants_export_intent(lowered)
    emit_charts = should_emit_visual_charts(
        message=message,
        response_mode=response_mode,
        has_entity_cards=has_entity_cards,
        allow_visuals=allow_visuals,
        decision_needs_charts=decision_needs_charts,
    )

    succeeded = {
        r.tool_name: r.data
        for r in tool_results
        if r.status == "success" and r.data
    }
    if not succeeded:
        return AnalyticsVisualBundle()

    has_stuck_shipping_audit = isinstance(
        (succeeded.get("sfa_wms_shipping") or {}).get("stuck_shipping_audit"), dict
    )
    if has_stuck_shipping_audit:
        emit_charts = True

    if (
        not emit_charts
        and "brand_and_sfa_orders" in succeeded
        and should_emit_visual_charts(
            message=message,
            response_mode=response_mode,
            has_entity_cards=False,
            allow_visuals=allow_visuals,
            decision_needs_charts=None,
        )
    ):
        emit_charts = True

    # If user neither needs visual charts/KPIs nor asked for a data export, emit ZERO clutter!
    if not emit_charts and not wants_export:
        return AnalyticsVisualBundle()

    def _finalize(
        kpi_grid: dict[str, Any] | None,
        charts: list[dict[str, Any]],
        exports: list[dict[str, Any]],
    ) -> AnalyticsVisualBundle:
        include_exports = wants_export or (
            emit_charts and response_mode == "analytical_report"
        )
        return AnalyticsVisualBundle(
            kpi_grid=kpi_grid if emit_charts else None,
            charts=charts[:2] if emit_charts else [],
            exports=exports if include_exports else [],
        )

    asks_stock = any(
        w in lowered
        for w in (
            "tồn kho",
            "ton kho",
            "tồn khả dụng",
            "ton kha dung",
            "wms",
            "kho ",
            "kho tổng",
            "kho online",
            "cận hạn",
            "can han",
            "cận date",
            "can date",
            "fefo",
            "sku",
            "chuyển kho",
            "chuyen kho",
            "điều chuyển",
            "dieu chuyen",
            "cháy hàng",
            "chay hang",
            "xả tồn",
            "xa ton",
            "xả hàng",
            "xa hang",
            "chuỗi cung ứng",
            "chuoi cung ung",
            "reservation",
            "giữ chỗ",
        )
    )
    asks_budget = any(
        w in lowered for w in ("ngân sách", "ngan sach", "budget", "đề xuất chi", "chi phí", "giải ngân")
    )
    asks_org = any(
        w in lowered
        for w in (
            "nhân sự",
            "nhan su",
            "nhân viên",
            "nhan vien",
            "phòng ban",
            "phong ban",
            "cơ cấu",
            "co cau",
            "bao nhiêu người",
            "bao nhieu nguoi",
            "headcount",
            "hr",
        )
    )
    asks_oms = any(w in lowered for w in ("oms", "shopee", "tiktok", "gian hàng", "sàn", "ecom", "đa kênh", "da kenh"))
    asks_explicit_sfa = any(
        w in lowered
        for w in (
            "sfa",
            "b2b",
            "đa kênh",
            "da kenh",
            "số bán",
            "so ban",
            "team chị",
            "team chi",
            "team sale",
            "team b2b",
            "chị cúc",
            "chi cuc",
            "chị diễm",
            "chi diem",
            "chị thúy",
            "chi thuy",
            "chị hằng",
            "chi hang",
            "team cúc",
            "team cuc",
            "team diễm",
            "team diem",
            "team thúy",
            "team thuy",
            "chiết khấu",
            "chiet khau",
            "khuyến mãi",
            "khuyen mai",
        )
    )
    asks_sfa = asks_explicit_sfa or any(
        w in lowered
        for w in ("sales", "doanh thu", "doanh số", "doanh so", "kinh doanh", "hoa hồng", "hoa hong")
    )

    # Case 1: Combined Executive Overview (both SFA + OMS succeeded & user asked multi-channel/overview)
    if (
        "sfa_b2b_sales" in succeeded
        and "oms_orders_and_finance" in succeeded
        and asks_oms
        and (asks_explicit_sfa or "tổng hợp" in lowered or "tổng quan" in lowered)
        and not asks_stock
    ):
        sfa_kpi, sfa_chart, sfa_sheets = _build_sfa_visuals(message, succeeded["sfa_b2b_sales"])
        oms_kpi, oms_charts, oms_sheets = _build_oms_visuals(succeeded["oms_orders_and_finance"])
        combined_metrics: list[dict[str, Any]] = []
        if sfa_kpi:
            combined_metrics.extend(sfa_kpi["metrics"][:2])
        if oms_kpi:
            combined_metrics.extend(oms_kpi["metrics"][:2])

        kpi_grid = (
            {
                "kind": "kpi_grid",
                "title": "Bức tranh Doanh thu Đa kênh (SFA B2B & OMS TMĐT)",
                "subtitle": "Dữ liệu đối soát trực tiếp từ Picare SFA & OMS",
                "source_system": "MULTI",
                "metrics": combined_metrics[:4],
            }
            if combined_metrics
            else None
        )
        charts = [c for c in [sfa_chart, oms_charts[0] if oms_charts else None] if c is not None]
        all_sheets = (sfa_sheets[:2] + oms_sheets[:2])[:4]
        exports = (
            [
                _make_export_card(
                    export_id="picare_multi_channel_report",
                    title="Báo cáo Tổng hợp Doanh thu Đa kênh (SFA & OMS)",
                    description=(
                        f"Gồm {len(all_sheets)} bảng đối soát dữ liệu thật SFA B2B & OMS TMĐT."
                    ),
                    filename_base="picare_doanh_thu_da_kenh",
                    source_system="MULTI",
                    sheets=all_sheets,
                )
            ]
            if all_sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 2a: SFA × WMS Shipping Carrier / Stuck Audit analytics priority
    if (
        "sfa_wms_shipping" in succeeded
        and (has_shipping_carrier_cue(lowered) or has_stuck_shipping_audit)
        and "wms_warehouse_stock" not in succeeded
        and "cross_channel_supply_demand" not in succeeded
    ):
        kpi_grid, charts, sheets = _build_sfa_shipping_visuals(succeeded["sfa_wms_shipping"])
        exports = (
            [
                _make_export_card(
                    export_id=(
                        "picare_sfa_wms_stuck_shipping_audit"
                        if has_stuck_shipping_audit
                        else "picare_sfa_wms_shipping_report"
                    ),
                    title=(
                        "Đối soát Đơn SFA Treo Giao Hàng (SFA × WMS)"
                        if has_stuck_shipping_audit
                        else "Báo cáo Đơn vị Vận chuyển SFA (WMS)"
                    ),
                    description=(
                        f"Gồm {len(sheets)} bảng danh sách chi tiết đơn SFA treo SHIPPING & vận đơn WMS IN_TRANSIT."
                        if has_stuck_shipping_audit
                        else f"Gồm {len(sheets)} bảng đối chiếu tỷ trọng, trạng thái & cước giao vận SFA ↔ WMS."
                    ),
                    filename_base=(
                        "picare_don_sfa_treo_giao_hang"
                        if has_stuck_shipping_audit
                        else "picare_van_chuyen_sfa_wms"
                    ),
                    source_system="WMS",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 2b: Dynamic Brand 360° & SFA Order Drill-Down priority
    if (
        "brand_and_sfa_orders" in succeeded
        and "wms_warehouse_stock" not in succeeded
        and "cross_channel_supply_demand" not in succeeded
    ):
        brand_payload = succeeded["brand_and_sfa_orders"]
        kpi_grid, charts, sheets = _build_brand_drilldown_visuals(message, brand_payload)
        brand_name = str(brand_payload.get("brand") or "SFA").strip()
        brand_slug = re.sub(r"[^a-zA-Z0-9]+", "_", brand_name).strip("_").lower()[:20] or "sfa"
        is_single_brand = brand_payload.get("mode") == "brand_360_and_orders"
        order_cnt_export = len(
            brand_payload.get("_export_all_sfa_orders")
            or brand_payload.get("sfa_orders_list")
            or []
        )
        exports = (
            [
                _make_export_card(
                    export_id=(
                        f"picare_brand_drilldown_{brand_slug}"
                        if is_single_brand
                        else "picare_sfa_brands_leaderboard"
                    ),
                    title=(
                        f"Báo cáo Đơn hàng, Doanh số & PO · {brand_name}"
                        if is_single_brand
                        else "Báo cáo Xếp hạng Nhãn hàng & Đơn hàng SFA"
                    ),
                    description=(
                        f"Gồm {len(sheets)} bảng đầy đủ: SKU/Tồn WMS/PO & toàn bộ {order_cnt_export} đơn SFA thật."
                        if is_single_brand
                        else f"Gồm {len(sheets)} bảng xếp hạng nhãn hàng & danh sách đơn SFA gần nhất."
                    ),
                    filename_base=(
                        f"picare_nhan_hang_{brand_slug}"
                        if is_single_brand
                        else "picare_top_nhan_hang_sfa"
                    ),
                    source_system="MULTI" if is_single_brand else "SFA",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        # Always include full Excel export for Brand/SFA order listing & PO planning when visuals are active
        return AnalyticsVisualBundle(
            kpi_grid=kpi_grid if emit_charts else None,
            charts=charts[:2] if emit_charts else [],
            exports=exports if (wants_export or (emit_charts and bool(exports))) else [],
        )

    # Case 2: Stock, WMS & Cross-Channel Supply Chain priority
    if asks_stock and (
        "oms_catalog_and_stock" in succeeded
        or "wms_warehouse_stock" in succeeded
        or "cross_channel_supply_demand" in succeeded
    ):
        wms_payload = succeeded.get("wms_warehouse_stock")
        supply_payload = succeeded.get("cross_channel_supply_demand")
        has_live_wms = bool(
            (wms_payload and wms_payload.get("company_inventory_summary")) or supply_payload
        )
        if has_live_wms:
            kpi_grid, charts, sheets = _build_wms_supply_chain_visuals(
                message,
                wms_payload,
                supply_payload,
                succeeded.get("oms_catalog_and_stock"),
            )
            exports = (
                [
                    _make_export_card(
                        export_id="picare_wms_supply_chain_report",
                        title="Báo cáo Tồn kho & Chuỗi cung ứng (WMS × OMS × SFA)",
                        description=(
                            f"Gồm {len(sheets)} bảng đối soát kho, FEFO & cảnh báo bổ sung đa kênh."
                        ),
                        filename_base="picare_chuoi_cung_ung_wms",
                        source_system="WMS",
                        sheets=sheets,
                    )
                ]
                if sheets
                else []
            )
            return _finalize(kpi_grid, charts, exports)

        kpi_grid, charts, sheets = _build_stock_visuals(
            succeeded.get("oms_catalog_and_stock"),
            wms_payload,
        )
        exports = (
            [
                _make_export_card(
                    export_id="picare_stock_catalog_report",
                    title="Báo cáo Tồn kho & SKU Chủ lực (OMS/WMS)",
                    description=f"Gồm {len(sheets)} bảng: tồn theo thương hiệu, top SKU & cận hạn.",
                    filename_base="picare_ton_kho_sku",
                    source_system="OMS",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 3: Office Budgets & Expenses priority
    if asks_budget and "office_revenue_and_budgets" in succeeded:
        kpi_grid, charts, sheets = _build_office_finance_visuals(
            succeeded["office_revenue_and_budgets"]
        )
        exports = (
            [
                _make_export_card(
                    export_id="picare_office_budget_report",
                    title="Báo cáo Ngân sách & Đề xuất Chi phí (Office)",
                    description=(
                        f"Gồm {len(sheets)} bảng kế hoạch ngân sách & trạng thái giải ngân."
                    ),
                    filename_base="picare_ngan_sach_office",
                    source_system="OFFICE",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 4: Office Org & HR priority
    if asks_org and "office_org_and_approvals" in succeeded:
        kpi_grid, charts, sheets = _build_org_visuals(succeeded["office_org_and_approvals"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_office_org_report",
                    title="Danh sách Phòng ban & Nhân sự (Office)",
                    description="Tổng hợp cơ cấu nhân sự các phòng ban Picare.",
                    filename_base="picare_nhan_su_phong_ban",
                    source_system="OFFICE",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 5: OMS-specific query
    if asks_oms and "oms_orders_and_finance" in succeeded and not (
        "sfa" in lowered or "b2b" in lowered
    ):
        kpi_grid, charts, sheets = _build_oms_visuals(succeeded["oms_orders_and_finance"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_oms_ecom_report",
                    title="Báo cáo Doanh thu & Gian hàng TMĐT (OMS)",
                    description=f"Gồm {len(sheets)} bảng tổng quan pháp nhân, gian hàng & sàn.",
                    filename_base="picare_oms_ecom",
                    source_system="OMS",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    # Case 6: SFA B2B sales (only when user actually asked about SFA/revenue/sales)
    if asks_sfa and "sfa_b2b_sales" in succeeded:
        kpi_grid, chart, sheets = _build_sfa_visuals(message, succeeded["sfa_b2b_sales"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_sfa_b2b_report",
                    title="Báo cáo Doanh thu & Đối soát B2B (SFA)",
                    description=(
                        f"Gồm {len(sheets)} bảng chuẩn: KPI tháng, độ trễ ghi nhận & top SP B2B."
                    ),
                    filename_base="picare_sfa_b2b",
                    source_system="SFA",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, [chart] if chart else [], exports)

    # Fallback ONLY when the user EXPLICITLY requested a chart ("vẽ biểu đồ") or data export
    # (e.g., short follow-up "vẽ biểu đồ đi" / "xuất file Excel đi") — NEVER dump unsolicited charts!
    if not explicit_chart and not wants_export:
        return AnalyticsVisualBundle()

    if "brand_and_sfa_orders" in succeeded:
        brand_payload = succeeded["brand_and_sfa_orders"]
        kpi_grid, charts, sheets = _build_brand_drilldown_visuals(message, brand_payload)
        brand_name = str(brand_payload.get("brand") or "SFA").strip()
        brand_slug = re.sub(r"[^a-zA-Z0-9]+", "_", brand_name).strip("_").lower()[:20] or "sfa"
        exports = (
            [
                _make_export_card(
                    export_id=f"picare_brand_drilldown_{brand_slug}",
                    title=f"Báo cáo Nhãn hàng & Đơn hàng SFA · {brand_name}",
                    description=f"Gồm {len(sheets)} bảng chi tiết SKU, tồn kho WMS & danh sách đơn SFA.",
                    filename_base=f"picare_nhan_hang_{brand_slug}",
                    source_system="MULTI",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    if "sfa_b2b_sales" in succeeded:
        kpi_grid, chart, sheets = _build_sfa_visuals(message, succeeded["sfa_b2b_sales"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_sfa_b2b_report",
                    title="Báo cáo Doanh thu & Đối soát B2B (SFA)",
                    description=(
                        f"Gồm {len(sheets)} bảng chuẩn: KPI tháng, độ trễ ghi nhận & top SP B2B."
                    ),
                    filename_base="picare_sfa_b2b",
                    source_system="SFA",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, [chart] if chart else [], exports)

    if "oms_orders_and_finance" in succeeded:
        kpi_grid, charts, sheets = _build_oms_visuals(succeeded["oms_orders_and_finance"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_oms_ecom_report",
                    title="Báo cáo Doanh thu & Gian hàng TMĐT (OMS)",
                    description=f"Gồm {len(sheets)} bảng dữ liệu thật từ Picare OMS.",
                    filename_base="picare_oms_ecom",
                    source_system="OMS",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    if "oms_catalog_and_stock" in succeeded or "wms_warehouse_stock" in succeeded or "cross_channel_supply_demand" in succeeded:
        wms_payload = succeeded.get("wms_warehouse_stock")
        supply_payload = succeeded.get("cross_channel_supply_demand")
        if (wms_payload and wms_payload.get("company_inventory_summary")) or supply_payload:
            kpi_grid, charts, sheets = _build_wms_supply_chain_visuals(
                message,
                wms_payload,
                supply_payload,
                succeeded.get("oms_catalog_and_stock"),
            )
        else:
            kpi_grid, charts, sheets = _build_stock_visuals(
                succeeded.get("oms_catalog_and_stock"),
                wms_payload,
            )
        exports = (
            [
                _make_export_card(
                    export_id="picare_stock_catalog_report",
                    title="Báo cáo Tồn kho & Danh mục Sản phẩm",
                    description=f"Gồm {len(sheets)} bảng dữ liệu thật từ OMS/WMS.",
                    filename_base="picare_ton_kho",
                    source_system="OMS",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    if "office_revenue_and_budgets" in succeeded:
        kpi_grid, charts, sheets = _build_office_finance_visuals(
            succeeded["office_revenue_and_budgets"]
        )
        exports = (
            [
                _make_export_card(
                    export_id="picare_office_budget_report",
                    title="Báo cáo Ngân sách & Chi phí (Office)",
                    description=f"Gồm {len(sheets)} bảng ngân sách & đề xuất chi.",
                    filename_base="picare_office_finance",
                    source_system="OFFICE",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    if "office_org_and_approvals" in succeeded:
        kpi_grid, charts, sheets = _build_org_visuals(succeeded["office_org_and_approvals"])
        exports = (
            [
                _make_export_card(
                    export_id="picare_office_org_report",
                    title="Danh sách Phòng ban & Nhân sự (Office)",
                    description="Tổng hợp cơ cấu nhân sự các phòng ban Picare.",
                    filename_base="picare_nhan_su_phong_ban",
                    source_system="OFFICE",
                    sheets=sheets,
                )
            ]
            if sheets
            else []
        )
        return _finalize(kpi_grid, charts, exports)

    return AnalyticsVisualBundle()


def build_markdown_fallback_export_card(
    *,
    message: str,
    assistant_content: str,
    bot_display_name: str,
) -> dict[str, Any] | None:
    """
    When no live DB export was produced but the user explicitly requested a file/report export
    (e.g. 'xuất báo cáo chiến lược cạnh tranh Hasaki'), synthesize a real downloadable card
    from any Markdown tables + the full AI narrative.
    """
    if not assistant_content.strip() or not wants_export_intent(message):
        return None

    sheets = extract_markdown_tables(assistant_content)
    if sheets:
        return _make_export_card(
            export_id="ai_generated_table_report",
            title=f"Báo cáo Tổng hợp · {bot_display_name}",
            description=(
                f"Trích xuất {len(sheets)} bảng dữ liệu kèm toàn văn phân tích của "
                f"{bot_display_name}."
            ),
            filename_base="picare_ai_report",
            source_system="AI",
            sheets=sheets,
            formats=["xlsx", "docx", "pdf", "csv", "md"],
        )

    return _make_export_card(
        export_id="ai_generated_document_report",
        title=f"Tài liệu & Báo cáo · {bot_display_name}",
        description=f"Bản Word (.docx), PDF (.pdf) và Markdown kèm tiêu ngữ từ {bot_display_name}.",
        filename_base="picare_ai_report",
        source_system="AI",
        sheets=[],
        formats=["docx", "pdf", "md"],
    )
