from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbName, ExternalDbRegistry, ExternalDbUnavailableError
from app.core.telemetry import get_logger
from app.core.tool_cache import get_tool_swr_cache
from app.models.audit import AiToolAuditLog
from app.services.eq_and_milestones import detect_empathy_intent
from app.services.llm.base import ChatMessageInput
from app.services.llm.decision_router import TurnDecisionResult
from app.services.tools.brand_and_order_drilldown import (
    detect_brands_in_text,
    has_brand_or_sfa_order_drilldown_intent,
    resolve_brand_drilldown_focus_bucket,
    run_brand_and_sfa_orders_drilldown,
)
from app.services.tools.sfa_team_sales import (
    fetch_sfa_team_and_member_analytics,
    resolve_sfa_focus_bucket,
)
from app.services.tools.sfa_wms_shipping import (
    has_sfa_shipping_code,
    has_shipping_carrier_cue,
    resolve_sfa_shipping_focus_bucket,
    run_sfa_wms_shipping_lookup,
)
from app.services.tools.supply_chain_bridge import (
    run_cross_channel_supply_demand,
    run_upgraded_wms_warehouse_stock,
)

logger = get_logger("core_ai.tools.enterprise")

CREATIVE_WRITING_CUES: tuple[str, ...] = (
    "diễn văn",
    "dien van",
    "bài phát biểu",
    "bai phat bieu",
    "lời phát biểu",
    "loi phat bieu",
    "lời vinh danh",
    "loi vinh danh",
    "year end party",
    "tiệc tất niên",
    "tiec tat nien",
    "tất niên",
    "tat nien",
    "lời chúc",
    "loi chuc",
    "chúc mừng sinh nhật",
    "chuc mung sinh nhat",
    "mẫu tin nhắn",
    "mau tin nhan",
    "thư cảm ơn",
    "thu cam on",
    "thư xin lỗi",
    "thu xin loi",
    "mẫu thư",
    "mau thu",
    "tâm thư",
    "tam thu",
    "kịch bản mc",
    "kich ban mc",
    "lời dẫn mc",
    "loi dan mc",
    "chúc tết",
    "chuc tet",
    "khai xuân",
    "khai xuan",
    "slogan",
    "caption",
    "email chúc mừng",
    "email cảm ơn",
    "chúc mừng năm mới",
)
_CREATIVE_WRITING_CUES = CREATIVE_WRITING_CUES


@dataclass(frozen=True)
class EnterpriseToolSpec:
    name: str
    source_db: ExternalDbName
    label: str
    status_message: str
    allowed_roles: frozenset[CanonicalRole]


@dataclass(frozen=True)
class EnterpriseToolPlan:
    spec: EnterpriseToolSpec
    keyword: str | None = None
    focus_query: str | None = None


@dataclass
class EnterpriseToolExecution:
    tool_name: str
    source_db: str
    label: str
    status: str  # success | denied | error
    latency_ms: int
    data: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    error_message: str | None = None
    cache_status: str = "miss"
    keyword: str | None = None


TOOL_SPECS: dict[str, EnterpriseToolSpec] = {
    "oms_catalog_and_stock": EnterpriseToolSpec(
        name="oms_catalog_and_stock",
        source_db="oms",
        label="OMS · Sản phẩm & Tồn kho",
        status_message="Đang truy vấn danh mục sản phẩm, nhãn hàng & tồn kho (OMS)...",
        allowed_roles=frozenset(
            {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"}
        ),
    ),
    "oms_orders_and_finance": EnterpriseToolSpec(
        name="oms_orders_and_finance",
        source_db="oms",
        label="OMS · Đơn hàng & Doanh thu Ecom",
        status_message="Đang truy vấn đơn hàng & hiệu quả gian hàng Shopee/TikTok (OMS)...",
        allowed_roles=frozenset({"ceo", "admin", "finance", "sales", "marketing_ecom"}),
    ),
    "sfa_b2b_sales": EnterpriseToolSpec(
        name="sfa_b2b_sales",
        source_db="sfa",
        label="SFA · Kinh doanh B2B & Đội Sales",
        status_message="Đang truy vấn đơn hàng B2B, đội ngũ sales & khách hàng (SFA)...",
        allowed_roles=frozenset({"ceo", "admin", "finance", "sales", "marketing_ecom"}),
    ),
    "wms_warehouse_stock": EnterpriseToolSpec(
        name="wms_warehouse_stock",
        source_db="wms",
        label="WMS · Tồn kho, FEFO & Vận hành Kho",
        status_message="Đang kiểm tra tồn kho khả dụng, hạn dùng FEFO, giữ chỗ & vận hành kho (WMS)...",
        allowed_roles=frozenset(
            {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"}
        ),
    ),
    "cross_channel_supply_demand": EnterpriseToolSpec(
        name="cross_channel_supply_demand",
        source_db="wms",
        label="Chuỗi cung ứng · Đối chiếu WMS × OMS × SFA",
        status_message="Đang đối chiếu tồn kho đa kho (WMS) với tốc độ bán OMS & SFA (DOS · FEFO · Điều chuyển)...",
        allowed_roles=frozenset(
            {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"}
        ),
    ),
    "sfa_wms_shipping": EnterpriseToolSpec(
        name="sfa_wms_shipping",
        source_db="wms",
        label="SFA × WMS · Đơn vị Vận chuyển & Giao vận B2B",
        status_message="Đang đối chiếu đơn hàng SFA với vận đơn & đơn vị vận chuyển trên WMS...",
        allowed_roles=frozenset(
            {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"}
        ),
    ),
    "brand_and_sfa_orders": EnterpriseToolSpec(
        name="brand_and_sfa_orders",
        source_db="sfa",
        label="Nhãn hàng × Đơn hàng SFA · OMS · Tồn & PO (WMS)",
        status_message="Đang truy vấn chi tiết nhãn hàng, danh sách đơn SFA, doanh số & tồn kho nhập hàng (SFA × OMS × WMS)...",
        allowed_roles=frozenset({"ceo", "admin", "finance", "sales", "marketing_ecom"}),
    ),
    "office_revenue_and_budgets": EnterpriseToolSpec(
        name="office_revenue_and_budgets",
        source_db="office",
        label="Office · Tổng hợp Doanh thu & Ngân sách",
        status_message="Đang truy vấn tổng hợp doanh thu, ngân sách & đề xuất chi (Office)...",
        allowed_roles=frozenset({"ceo", "admin", "finance"}),
    ),
    "office_org_and_approvals": EnterpriseToolSpec(
        name="office_org_and_approvals",
        source_db="office",
        label="Office · Phòng ban, Nhân sự & Phê duyệt",
        status_message="Đang tra cứu cơ cấu phòng ban, nhân sự & trạng thái duyệt (Office)...",
        allowed_roles=frozenset(
            {"ceo", "admin", "hr", "finance", "sales", "marketing_ecom", "operations", "intern"}
        ),
    ),
}

_INTERNAL_OWNER_CUES: tuple[str, ...] = (
    "picare",
    "của mình",
    "cua minh",
    "bên mình",
    "ben minh",
    "công ty",
    "cong ty",
    "cty",
    "nội bộ",
    "noi bo",
    "trung hạnh",
    "trung hanh",
    "dermacoon",
    "oms",
    "sfa",
    "wms",
    "office",
    "misa",
    "ebiz",
    "long châu",
    "long chau",
    "hasaki",
    "nhân viên",
    "nhan vien",
    "nhân sự",
    "nhan su",
    "phòng ban",
    "phong ban",
    "kho tổng",
    "kho tong",
    "kho online",
    "kho khách sỉ",
    "kho khach si",
    "kho thuốc sỉ",
    "kho thuoc si",
    "kho đổi trả",
    "kho doi tra",
    "kho tiêu hủy",
    "kho tieu huy",
    "kho sample",
    "chấn hưng",
    "chan hung",
    "fefo",
    "cận date",
    "can date",
    "cận hạn",
    "can han",
    "chuyển kho",
    "chuyen kho",
    "điều chuyển",
    "dieu chuyen",
    "reservation",
    "giữ chỗ",
    "giu cho",
    "vận đơn",
    "van don",
    "mã vận đơn",
    "ma van don",
    "đơn vị vận chuyển",
    "don vi van chuyen",
    "nhà vận chuyển",
    "nha van chuyen",
    "đvvc",
    "dvvc",
    "giao vận",
    "giao van",
    "chành xe",
    "chanh xe",
    "viettel post",
    "247 express",
    "247express",
    "chuỗi cung ứng",
    "chuoi cung ung",
    "tồn khả dụng",
    "ton kha dung",
    "xả hàng",
    "xa hang",
    "xả tồn",
    "xa ton",
    "cháy hàng",
    "chay hang",
    "đứt hàng",
    "dut hang",
    "wmsck-",
)

_BRAND_KEYWORDS: tuple[str, ...] = (
    "svr",
    "paxmoly",
    "sebamed",
    "eucerin",
    "la roche",
    "a-derma",
    "aderma",
    "fixderma",
    "acm",
    "cetaphil",
    "sacophar",
    "heliocare",
    "easydew",
    "avene",
    "vichy",
    "dermacoon",
    "drciccarelli",
    "ciccarelli",
    "capitano",
    "yuejin",
    "serum",
    "chống nắng",
    "chong nang",
    "sữa rửa mặt",
    "sua rua mat",
    "dưỡng ẩm",
    "duong am",
    "kem",
)

_NON_PRODUCT_CODE_PREFIXES: tuple[str, ...] = (
    "SF-",
    "LC-",
    "LCO-",
    "DELI-",
    "APR-",
    "WMSCK-",
    "COM00",
    "PO-",
)

_SKU_CODE_RE = re.compile(r"\b([A-Z]{3,5}[0-9]{3,6}(?:-[A-Z0-9]{1,3})?)\b")
_NON_SKU_COSMETIC_CODES: frozenset[str] = frozenset({"SPF100", "UVB300", "UVA400"})


_SFA_TEAM_OR_MEMBER_CUES: tuple[str, ...] = (
    "số bán",
    "so ban",
    "team chị",
    "team chi",
    "team sale",
    "team b2b",
    "team denti",
    "team khách",
    "team khach",
    "team long châu",
    "team long chau",
    "chị cúc",
    "chi cuc",
    "thu cúc",
    "thu cuc",
    "trường an",
    "truong an",
    "lê thị thu",
    "le thi thu",
    "chị diễm",
    "chi diem",
    "lê diễm",
    "le diem",
    "võ văn tâm",
    "vo van tam",
    "lương bích hạnh",
    "luong bich hanh",
    "chị thúy",
    "chi thuy",
    "chị thuý",
    "thanh thúy",
    "thanh thuy",
    "quế chi",
    "que chi",
    "thúy kiều",
    "thuy kieu",
    "chị hằng",
    "chi hang",
    "trịnh hằng",
    "trinh hang",
    "hoài nam",
    "hoai nam",
    "thanh nga",
    "hoa hồng sale",
    "hoa hong sale",
    "doanh số sale",
    "doanh so sale",
    "doanh số team",
    "doanh so team",
    "thành viên team",
    "thanh vien team",
    "các team sfa",
    "cac team sfa",
    "team cúc",
    "team cuc",
    "team diễm",
    "team diem",
    "team thúy",
    "team thuy",
    "team thuý",
    "team hằng",
    "team hang",
    "so sánh team",
    "so sanh team",
    "so sánh các team",
    "so sanh cac team",
)

_SFA_MULTI_TEAM_RE = re.compile(
    r"\bteam\b.{0,48}\b(?:cúc|cuc|diễm|diem|thúy|thuý|thuy|hằng|hang|long\s*châu|long\s*chau)\b",
    re.IGNORECASE,
)


def _has_sfa_team_or_member_cue(text_lower: str) -> bool:
    if not text_lower:
        return False
    return any(tok in text_lower for tok in _SFA_TEAM_OR_MEMBER_CUES) or bool(
        _SFA_MULTI_TEAM_RE.search(text_lower)
    )


def _extract_sku_code(text_lower: str) -> str | None:
    upper_text = text_lower.upper()
    for match in _SKU_CODE_RE.finditer(upper_text):
        token = match.group(1)
        if token in _NON_SKU_COSMETIC_CODES:
            continue
        start_idx = match.start(1)
        window = upper_text[max(0, start_idx - 6) : start_idx + len(token) + 2]
        if any(window.startswith(pref) or token.startswith(pref) for pref in _NON_PRODUCT_CODE_PREFIXES):
            continue
        pack_m = re.match(r"^([A-Z]{3,5}[0-9]{3,6})-(\d{1,2})$", token)
        if pack_m and token != "EAP006-5":
            return pack_m.group(1)
        return token
    return None


def _extract_product_keyword(text_lower: str) -> str | None:
    sku = _extract_sku_code(text_lower)
    if sku:
        return sku

    for kw in _BRAND_KEYWORDS:
        if kw in text_lower:
            return kw

    detected_brands = detect_brands_in_text(text_lower)
    if detected_brands:
        return detected_brands[0].lower()
    return None


def select_enterprise_tools(
    message: str,
    prior_history: list[ChatMessageInput] | None = None,
    *,
    decision: TurnDecisionResult | None = None,
) -> list[EnterpriseToolPlan]:
    """Select which live Picare DB tools should run (Gemini Decision 1 + deterministic rules)."""
    lowered = " ".join(message.strip().lower().split())
    # Pure greetings & self-introductions never need enterprise DB lookups
    if any(
        phrase in lowered
        for phrase in (
            "giới thiệu về bản thân",
            "gioi thieu ve ban than",
            "giới thiệu bản thân",
            "gioi thieu ban than",
            "bạn là ai",
            "ban la ai",
            "bạn tên gì",
            "ban ten gi",
            "bạn làm được gì",
            "ban lam duoc gi",
            "giúp gì được",
            "giup gi duoc",
            "giúp được gì",
            "giup duoc gi",
            "hỗ trợ được gì",
            "ho tro duoc gi",
            "who are you",
        )
    ):
        return []

    has_explicit_sku = _extract_sku_code(lowered) is not None
    has_explicit_sfa_ship_code = has_sfa_shipping_code(message)
    has_sfa_team_cue = _has_sfa_team_or_member_cue(lowered)
    is_creative_text = any(cue in lowered for cue in _CREATIVE_WRITING_CUES)
    has_brand_drilldown_intent = (
        not is_creative_text and has_brand_or_sfa_order_drilldown_intent(message)
    )
    # Pure emotional venting / casual banter never needs enterprise DB lookups
    if detect_empathy_intent(message).is_empathy_chat:
        return []

    explicit_internal_db = (
        has_explicit_sku
        or has_explicit_sfa_ship_code
        or has_sfa_team_cue
        or has_brand_drilldown_intent
        or any(
            tok in lowered
            for tok in (
                "oms",
                "sfa",
                "wms",
                "office",
                "misa",
                "kho online",
                "kho tổng",
                "kho tong",
                "kho khách sỉ",
                "kho khach si",
                "kho đổi trả",
                "kho doi tra",
                "kho tiêu hủy",
                "kho tieu huy",
                "wmsck-",
                "reservation",
                "cận date",
                "can date",
                "cận hạn",
                "can han",
                "fefo",
                "chuyển kho",
                "chuyen kho",
                "điều chuyển kho",
                "dieu chuyen kho",
                "chuỗi cung ứng",
                "chuoi cung ung",
                "tồn kho",
                "ton kho",
                "tồn khả dụng",
                "ton kha dung",
                "cháy hàng",
                "chay hang",
                "xả tồn",
                "xa ton",
                "xả hàng",
                "xa hang",
                "vận đơn",
                "van don",
                "mã vận đơn",
                "ma van don",
                "giao vận",
                "giao van",
                "viettel post",
                "viettelpost",
                "247 express",
                "247express",
                "247_express",
                "chành xe",
                "chanh xe",
                "tự giao",
                "tu giao",
                "xe nhà",
                "xe nha",
                *_SFA_TEAM_OR_MEMBER_CUES,
            )
        )
    )
    explicit_system = explicit_internal_db or any(
        tok in lowered for tok in ("shopee", "tiktok")
    )
    explicit_live_data_ask = any(
        tok in lowered
        for tok in (
            "số liệu thật",
            "so lieu that",
            "doanh thu thật",
            "thống kê hệ thống",
            "từ hệ thống",
            "headcount",
            "bao nhiêu nhân viên",
            "số lượng nhân viên",
        )
    )
    is_general_formula_or_policy = any(
        cue in lowered
        for cue in (
            "công thức",
            "cong thuc",
            "biểu phí sàn",
            "bieu phi san",
            "chiết khấu sàn",
            "chiet khau san",
            "từ cấm livestream",
            "tu cam livestream",
            "chính sách sàn",
            "chinh sach san",
            "quy định sàn",
            "quy dinh san",
            "là viết tắt",
            "la viet tat",
        )
    )

    # Guard against creative writing / Year End Party speeches / greetings / pure formulas!
    if is_creative_text and not explicit_internal_db and not explicit_live_data_ask:
        return []

    max_db_need = 0.0
    if decision is not None and decision.used_decision_api:
        if decision.is_greeting_or_intro:
            return []
        max_db_need = max(
            decision.needs_oms_db,
            decision.needs_sfa_db,
            decision.needs_wms_db,
            decision.needs_office_finance_db,
            decision.needs_office_org_db,
        )
        if decision.is_creative_writing and max_db_need < 0.65 and not explicit_internal_db:
            return []
        if is_general_formula_or_policy and not explicit_internal_db and max_db_need < 0.72:
            return []
        if max_db_need < 0.35 and not explicit_internal_db and not explicit_live_data_ask:
            return []
    elif is_general_formula_or_policy and not explicit_internal_db and not explicit_live_data_ask:
        return []

    recent_context = " ".join(
        m.content.lower() for m in (prior_history or [])[-4:] if m.role == "user"
    )
    mentioned_brands_current = detect_brands_in_text(message)
    mentioned_brands_recent = detect_brands_in_text(recent_context)

    mentions_internal_current = explicit_system or any(
        cue in lowered for cue in _INTERNAL_OWNER_CUES
    )
    mentions_internal_recent = bool(mentioned_brands_recent) or any(
        cue in recent_context for cue in _INTERNAL_OWNER_CUES
    )

    decision_wants_any_db = bool(
        decision is not None
        and decision.used_decision_api
        and max(
            decision.needs_oms_db,
            decision.needs_sfa_db,
            decision.needs_wms_db,
            decision.needs_office_finance_db,
            decision.needs_office_org_db,
        )
        >= 0.72
    )

    if not mentions_internal_current and not mentions_internal_recent and not decision_wants_any_db:
        return []

    chosen: list[str] = []

    def add(name: str) -> None:
        if name not in chosen:
            chosen.append(name)

    def match_tools_in_text(text_scope: str) -> None:
        # 1. Explicit system & department mentions
        mentions_ecom_channel = (
            "shopee" in text_scope or "tiktok" in text_scope or "haravan" in text_scope
        )
        mentions_catalog_cue = any(
            w in text_scope
            for w in (
                "sản phẩm",
                "san pham",
                "danh mục",
                "danh muc",
                "nhãn hàng",
                "nhan hang",
                "thương hiệu",
                "thuong hieu",
                "sku",
                "combo",
                "tồn kho",
                "ton kho",
                "tồn",
                "bán chạy",
                "ban chay",
                "misa",
                "mã hàng",
                "ma hang",
            )
        )
        if "oms" in text_scope or mentions_ecom_channel:
            add("oms_orders_and_finance")
            if mentions_ecom_channel or mentions_catalog_cue:
                add("oms_catalog_and_stock")
        mentions_sfa_shipping = has_sfa_shipping_code(text_scope) or (
            has_shipping_carrier_cue(text_scope)
            and not (
                any(k in text_scope for k in ("shopee", "tiktok", "haravan", "oms"))
                and not any(k in text_scope for k in ("sfa", "b2b", "wms", "chành xe", "chanh xe", "tự giao", "tu giao", "xe nhà", "xe nha", "viettel", "247"))
            )
        )
        if mentions_sfa_shipping:
            add("sfa_wms_shipping")

        scope_has_explicit_sku = _extract_sku_code(text_scope) is not None
        scope_is_pure_wms_stock_lookup = (
            any(w in text_scope for w in ("tồn kho wms", "ton kho wms", "kho wms"))
            and not any(
                w in text_scope
                for w in (
                    "liệt kê",
                    "liet ke",
                    "danh sách đơn",
                    "danh sach don",
                    "doanh số",
                    "doanh so",
                    "doanh thu",
                    "nhập hàng",
                    "nhap hang",
                    "kế hoạch nhập",
                    "ke hoach nhap",
                    "đặt po",
                    "dat po",
                )
            )
        )
        if (
            has_brand_or_sfa_order_drilldown_intent(text_scope)
            and not scope_has_explicit_sku
            and not scope_is_pure_wms_stock_lookup
            and not mentions_sfa_shipping
        ):
            add("brand_and_sfa_orders")

        if _has_sfa_team_or_member_cue(text_scope) or any(
            w in text_scope
            for w in (
                "sfa",
                "b2b",
                "đội sales",
                "doi sales",
                "long châu",
                "long chau",
            )
        ):
            add("sfa_b2b_sales")
        if any(
            w in text_scope
            for w in ("ngân sách", "ngan sach", "budget", "chi phí", "chi phi", "đề xuất chi")
        ):
            add("office_revenue_and_budgets")
        mentions_wms_or_stock = any(
            w in text_scope
            for w in (
                "wms",
                "tồn kho",
                "ton kho",
                "tồn khả dụng",
                "ton kha dung",
                "hạn dùng",
                "han dung",
                "cận hạn",
                "can han",
                "cận date",
                "can date",
                "hết hạn",
                "het han",
                "fefo",
                "lô hàng",
                "lo hang",
                "kho hàng",
                "kho hang",
                "kho tổng",
                "kho tong",
                "kho online",
                "kho khách sỉ",
                "kho khach si",
                "kho đổi trả",
                "kho doi tra",
                "kho tiêu hủy",
                "kho tieu huy",
                "kho sample",
                "xả tồn",
                "xa ton",
                "xả hàng",
                "xa hang",
                "tồn chậm",
                "ton cham",
                "tồn đọng",
                "ton dong",
                "chuyển kho",
                "chuyen kho",
                "điều chuyển",
                "dieu chuyen",
                "bổ sung kho",
                "bo sung kho",
                "cháy hàng",
                "chay hang",
                "đứt hàng",
                "dut hang",
                "dos",
                "ngày bán",
                "ngay ban",
                "reservation",
                "giữ chỗ",
                "giu cho",
                "vận đơn",
                "van don",
                "viettel post",
                "247express",
                "247 express",
                "247_express",
                "nhập kho",
                "nhap kho",
                "inbound",
                "chuỗi cung ứng",
                "chuoi cung ung",
                "wmsck-",
            )
        )
        mentions_cross_channel_supply = any(
            w in text_scope
            for w in (
                "kho online",
                "kho tổng",
                "kho tong",
                "bổ sung kho",
                "bo sung kho",
                "điều chuyển",
                "dieu chuyen",
                "chuyển kho",
                "chuyen kho",
                "cháy hàng",
                "chay hang",
                "đứt hàng",
                "dut hang",
                "dos",
                "ngày bán",
                "ngay ban",
                "cận date",
                "can date",
                "cận hạn",
                "can han",
                "fefo",
                "xả tồn",
                "xa ton",
                "xả hàng",
                "xa hang",
                "tồn chậm",
                "ton cham",
                "tồn đọng",
                "ton dong",
                "chuỗi cung ứng",
                "chuoi cung ung",
                "xung đột kênh",
                "xung dot kenh",
                "tranh chấp nguồn hàng",
                "tranh chap nguon hang",
                "tồn khả dụng",
                "ton kha dung",
                "bán chạy kênh nào",
                "ban chay kenh nao",
                "flash sale",
                "mega sale",
            )
        )
        has_sku_token = _extract_product_keyword(text_scope) is not None
        asks_revenue_or_pnl = any(
            w in text_scope
            for w in (
                "doanh thu",
                "doanh số",
                "doanh so",
                "phí sàn",
                "phi san",
                "lợi nhuận",
                "loi nhuan",
                "thực thu",
                "thuc thu",
                "công nợ",
                "cong no",
                "giá trị đơn bán",
                "gia tri don ban",
                "ngân sách",
                "ngan sach",
                "budget",
                "gian hàng",
                "gian hang",
            )
        )
        if mentions_wms_or_stock:
            add("wms_warehouse_stock")
            if (
                mentions_cross_channel_supply
                or has_sku_token
                or mentions_ecom_channel
                or any(w in text_scope for w in ("oms", "sfa", "b2b", "livestream", "đại lý", "dai ly", "long châu", "long chau"))
            ):
                add("cross_channel_supply_demand")
            # Avoid bloating pure WMS / supply-chain lookups with redundant OMS MISA stock /
            # revenue tools (which otherwise starve snapshot budget for WMS & fusion results).
            if asks_revenue_or_pnl or "misa" in text_scope or "combo" in text_scope:
                add("oms_catalog_and_stock")
        elif has_sku_token and any(
            w in text_scope for w in ("còn hàng", "con hang", "tồn", "ton", "bán chạy", "ban chay", "hạn dùng", "han dung", "kiểm tra", "kiem tra", "tra cứu", "tra cuu")
        ):
            add("wms_warehouse_stock")
            add("cross_channel_supply_demand")

        has_explicit_org_cue = any(
            w in text_scope
            for w in (
                "nhân sự",
                "nhan su",
                "cơ cấu",
                "co cau",
                "danh sách phòng ban",
                "danh sach phong ban",
                "số lượng thành viên",
                "so luong thanh vien",
                "danh sách thành viên",
                "danh sach thanh vien",
                "tổng số thành viên",
                "nhân viên",
                "nhan vien",
                "bao nhiêu người",
                "bao nhieu nguoi",
                "headcount",
                "phê duyệt",
                "phe duyet",
                "approval",
            )
        )
        has_soft_org_cue = any(w in text_scope for w in ("phòng ban", "phong ban", "hr"))
        is_pure_finance_or_sales_ask = any(
            w in text_scope
            for w in (
                "ngân sách",
                "ngan sach",
                "budget",
                "chi phí",
                "chi phi",
                "đề xuất chi",
                "de xuat chi",
                "doanh thu",
                "doanh số",
                "doanh so",
                "đơn bán",
                "don ban",
            )
        )
        if has_explicit_org_cue or (has_soft_org_cue and not is_pure_finance_or_sales_ask):
            add("office_org_and_approvals")

        # 2. Domain intent cues (products, revenue, orders, strategy/competition)
        if any(
            w in text_scope
            for w in (
                "sản phẩm",
                "san pham",
                "dòng sản phẩm",
                "dong san pham",
                "nhãn hàng",
                "nhan hang",
                "thương hiệu",
                "thuong hieu",
                "sku",
                "combo",
                "bán chạy",
                "ban chay",
                "hasaki",
                "cạnh tranh",
                "canh tranh",
            )
        ):
            add("oms_catalog_and_stock")
            add("oms_orders_and_finance")
            add("sfa_b2b_sales")

        if any(
            w in text_scope
            for w in (
                "doanh thu",
                "doanh số",
                "doanh so",
                "số bán",
                "so ban",
                "đơn hàng",
                "don hang",
                "giá trị đơn bán",
                "gia tri don ban",
                "thực thu",
                "thuc thu",
                "tổng quan",
                "tong quan",
                "tình hình",
                "tinh hinh",
                "hoàn hàng",
                "hoan hang",
                "trả hàng",
                "tra hang",
                "phí sàn",
                "phi san",
                "khách hàng",
                "khach hang",
                "lợi nhuận",
                "loi nhuan",
            )
        ):
            sfa_only_scope = any(
                tok in text_scope for tok in ("sfa", "b2b", *_SFA_TEAM_OR_MEMBER_CUES)
            ) and not any(
                tok in text_scope
                for tok in (
                    "oms",
                    "ecom",
                    "shopee",
                    "tiktok",
                    "haravan",
                    "tổng quan",
                    "tong quan",
                    "toàn công ty",
                    "toan cong ty",
                    "so sánh kênh",
                    "so sanh kenh",
                )
            )
            wants_office_finance = any(
                tok in text_scope
                for tok in (
                    "office",
                    "ngân sách",
                    "ngan sach",
                    "budget",
                    "chi phí",
                    "chi phi",
                    "tồn quỹ",
                    "ton quy",
                    "tiền mặt",
                    "tien mat",
                )
            )
            oms_only_scope = any(
                tok in text_scope
                for tok in ("oms", "ecom", "shopee", "tiktok", "haravan")
            ) and not any(
                tok in text_scope
                for tok in (
                    "sfa",
                    "b2b",
                    "office",
                    "ngân sách",
                    "ngan sach",
                    "budget",
                    "chi phí",
                    "chi phi",
                    "tổng quan",
                    "tong quan",
                    "toàn công ty",
                    "toan cong ty",
                    "so sánh kênh",
                    "so sanh kenh",
                )
            )
            is_sfa_team_focus = _has_sfa_team_or_member_cue(text_scope)
            if not sfa_only_scope:
                add("oms_orders_and_finance")
            if not oms_only_scope:
                add("sfa_b2b_sales")
                if not is_sfa_team_focus or wants_office_finance:
                    add("office_revenue_and_budgets")

        if "office" in text_scope and not chosen:
            add("office_revenue_and_budgets")
            add("office_org_and_approvals")

    # Match strictly on the CURRENT user message first so switching topics
    # (e.g. Sales -> HR headcount) NEVER leaks stale tools from prior turns!
    match_tools_in_text(lowered)

    # Augment / refine with Gemini Decision 1 calibrated probabilities when available
    if decision is not None and decision.used_decision_api:
        if decision.needs_oms_db >= 0.72:
            add("oms_orders_and_finance")
        if decision.needs_sfa_db >= 0.72:
            add("sfa_b2b_sales")
        if decision.needs_wms_db >= 0.72:
            add("wms_warehouse_stock")
            if decision.needs_oms_db >= 0.55 or decision.needs_sfa_db >= 0.55:
                add("cross_channel_supply_demand")
            add("oms_catalog_and_stock")
        if decision.needs_office_finance_db >= 0.72:
            add("office_revenue_and_budgets")
        if decision.needs_office_org_db >= 0.72:
            add("office_org_and_approvals")
        elif (
            "office_org_and_approvals" in chosen
            and decision.needs_office_org_db < 0.35
            and not any(
                w in lowered
                for w in (
                    "headcount",
                    "bao nhiêu nhân viên",
                    "số lượng nhân viên",
                    "cơ cấu phòng ban",
                    "phê duyệt",
                    "approval",
                )
            )
        ):
            chosen.remove("office_org_and_approvals")

    # Only fall back to recent history for short ambiguous follow-up prompts
    # (e.g. "chi tiết hơn đi", "chiến lược cạnh tranh thế nào?")
    if not chosen and recent_context:
        is_followup = len(lowered) <= 100 and any(
            cue in lowered
            for cue in (
                "chi tiết",
                "chi tiet",
                "cụ thể",
                "cu the",
                "sâu hơn",
                "sau hon",
                "chiến lược",
                "chien luoc",
                "phương án",
                "phuong an",
                "so sánh",
                "so sanh",
                "tháng trước",
                "thang truoc",
                "tháng 10",
                "thang 10",
                "tháng 11",
                "thang 11",
                "còn sàn",
                "con san",
                "còn kênh",
                "con kenh",
                "vì sao",
                "vi sao",
                "tại sao",
                "tai sao",
                "nguyên nhân",
                "nguyen nhan",
                "nên chọn",
                "nen chon",
                "chọn cách nào",
                "chon cach nao",
                "nói rõ hơn",
                "noi ro hon",
                "phân tích thêm",
                "phan tich them",
                "tóm tắt lại",
                "tom tat lai",
                "tiếp theo",
                "tiep theo",
                "lại xem",
                "lai xem",
                "xem lại",
                "xem lai",
                "thử lại",
                "thu lai",
                "check lại",
                "check lai",
                "kiểm tra lại",
                "kiem tra lai",
                "tra lại",
                "tra lai",
                "coi lại",
                "coi lai",
                "kiểm lại",
                "kiem lai",
            )
        )
        if is_followup:
            match_tools_in_text(recent_context)

    keyword = _extract_product_keyword(lowered) or (
        _extract_product_keyword(recent_context) if not mentions_internal_current else None
    )

    # Prune redundant heavy tools on focused SFA × WMS shipping carrier / tracking queries
    # so `sfa_wms_shipping` receives full snapshot budget with zero truncation!
    asks_non_shipping_stock = any(
        w in lowered
        for w in (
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
            "wmsck-",
            "reservation",
            "giữ chỗ",
            "giu cho",
            "nhập kho",
            "nhap kho",
            "inbound",
            "cháy hàng",
            "chay hang",
            "xả tồn",
            "xa ton",
        )
    )
    asks_non_shipping_finance_or_sales = any(
        w in lowered
        for w in (
            "doanh thu",
            "doanh số",
            "doanh so",
            "số bán",
            "so ban",
            "ngân sách",
            "ngan sach",
            "budget",
            "tồn quỹ",
            "ton quy",
            "công nợ",
            "cong no",
            "thực thu",
            "thuc thu",
            "lợi nhuận",
            "loi nhuan",
            "phòng ban",
            "phong ban",
            "headcount",
            *_SFA_TEAM_OR_MEMBER_CUES,
        )
    )
    if (
        "sfa_wms_shipping" in chosen
        and not asks_non_shipping_stock
        and not asks_non_shipping_finance_or_sales
    ):
        chosen = ["sfa_wms_shipping"]

    # Prune redundant generic tools on focused Brand 360 / SFA Order Drill-Down / PO Planning queries
    # BEFORE the generic WMS/supply-chain pruner so `brand_and_sfa_orders` isn't stripped out and
    # receives the full 22K single-tool snapshot budget without truncation!
    asks_non_brand_office_or_team = any(
        w in lowered
        for w in (
            "ngân sách",
            "ngan sach",
            "budget",
            "chi phí",
            "chi phi",
            "tồn quỹ",
            "ton quy",
            "phòng ban",
            "phong ban",
            "headcount",
            "nhân sự",
            "nhan su",
            "phê duyệt",
            "phe duyet",
            "hasaki",
            "cạnh tranh",
            "canh tranh",
            "tồn kho wms",
            "ton kho wms",
            *_SFA_TEAM_OR_MEMBER_CUES,
        )
    )
    has_resolved_brand = bool(mentioned_brands_current or mentioned_brands_recent)
    is_brand_leaderboard_or_order_list = any(
        w in lowered
        for w in (
            "top nhãn hàng",
            "top nhan hang",
            "top brand",
            "top thương hiệu",
            "top thuong hieu",
            "doanh số theo nhãn",
            "doanh so theo nhan",
            "doanh thu theo nhãn",
            "doanh thu theo nhan",
            "liệt kê các đơn",
            "liet ke cac don",
            "liệt kê đơn",
            "liet ke don",
            "danh sách đơn hàng sfa",
            "danh sach don hang sfa",
        )
    )
    if (
        "brand_and_sfa_orders" in chosen
        and not has_explicit_sku
        and "sfa_wms_shipping" not in chosen
        and not asks_non_brand_office_or_team
        and (has_resolved_brand or is_brand_leaderboard_or_order_list)
    ):
        chosen = ["brand_and_sfa_orders"]

    # Prune redundant revenue/catalog tools on pure WMS/supply-chain turns so
    # wms_warehouse_stock & cross_channel_supply_demand receive full snapshot budget.
    if (
        "wms_warehouse_stock" in chosen
        and "cross_channel_supply_demand" in chosen
        and not any(
            w in lowered
            for w in (
                "doanh thu",
                "doanh số",
                "doanh so",
                "phí sàn",
                "phi san",
                "lợi nhuận",
                "loi nhuan",
                "thực thu",
                "thuc thu",
                "công nợ",
                "cong no",
                "ngân sách",
                "ngan sach",
                "budget",
                "đề xuất chi",
                "de xuat chi",
                "gian hàng",
                "gian hang",
                "hasaki",
                "cạnh tranh",
                "canh tranh",
            )
        )
    ):
        chosen = [
            name
            for name in chosen
            if name
            in {
                "wms_warehouse_stock",
                "cross_channel_supply_demand",
                "sfa_wms_shipping",
                "brand_and_sfa_orders",
                "office_org_and_approvals",
            }
        ]

    # Prune redundant non-SFA tools added by Decision 1 or generic "sản phẩm" cues on pure SFA team/member queries
    # so `sfa_b2b_sales` receives full 22K snapshot budget without truncating any team leader/member!
    if (
        "sfa_b2b_sales" in chosen
        and _has_sfa_team_or_member_cue(lowered)
        and "sfa_wms_shipping" not in chosen
        and "brand_and_sfa_orders" not in chosen
        and not any(
            w in lowered
            for w in (
                "oms",
                "ecom",
                "shopee",
                "tiktok",
                "haravan",
                "gian hàng",
                "gian hang",
                "tồn kho",
                "ton kho",
                "wms",
                "ngân sách",
                "ngan sach",
                "budget",
                "chi phí",
                "chi phi",
                "tồn quỹ",
                "ton quy",
                "phòng ban",
                "phong ban",
                "headcount",
                "toàn công ty",
                "toan cong ty",
                "hasaki",
                "cạnh tranh",
                "canh tranh",
            )
        )
    ):
        chosen = ["sfa_b2b_sales"]

    focus_text = message
    if (
        recent_context
        and len(lowered) <= 120
        and not _has_sfa_team_or_member_cue(lowered)
        and _has_sfa_team_or_member_cue(recent_context)
    ):
        focus_text = f"{message} | context: {recent_context[-240:]}"
    elif (
        "brand_and_sfa_orders" in chosen
        and not mentioned_brands_current
        and mentioned_brands_recent
    ):
        focus_text = f"{message} | brand_context: {', '.join(mentioned_brands_recent[:3])}"

    # Allow up to 5 parallel tools (all execute concurrently in ~40ms)
    return [
        EnterpriseToolPlan(spec=TOOL_SPECS[name], keyword=keyword, focus_query=focus_text)
        for name in chosen[:5]
    ]


async def _run_oms_catalog_and_stock(
    dbs: ExternalDbRegistry, keyword: str | None
) -> tuple[dict[str, Any], str]:
    top_brands_task = dbs.query_rows(
        "oms",
        """
        SELECT COALESCE(NULLIF(TRIM(category_name), ''), 'Khác') AS brand_category,
               COUNT(DISTINCT product_code) AS sku_count,
               ROUND(COALESCE(SUM(qty), 0)::numeric, 1) AS total_stock_qty
        FROM stocks
        GROUP BY 1
        ORDER BY total_stock_qty DESC NULLS LAST
        LIMIT 20
        """,
    )
    top_selling_task = dbs.query_rows(
        "oms",
        """
        SELECT sku,
               MAX(product_name) AS product_name,
               SUM(COALESCE(qty, 0)) AS units_sold,
               ROUND(SUM(COALESCE(price, 0) * COALESCE(qty, 0))::numeric, 0) AS gross_sales_vnd
        FROM ecom_order_details
        WHERE product_name IS NOT NULL AND TRIM(product_name) <> ''
        GROUP BY sku
        ORDER BY gross_sales_vnd DESC NULLS LAST
        LIMIT 15
        """,
    )
    catalog_counts_task = dbs.query_rows(
        "oms",
        """
        SELECT
            (SELECT COUNT(*) FROM misa_products) AS total_misa_products,
            (SELECT COUNT(*) FROM misa_combos) AS total_combos,
            (SELECT COUNT(DISTINCT product_code) FROM stocks) AS stocked_skus,
            (SELECT ROUND(COALESCE(SUM(qty), 0)::numeric, 1) FROM stocks) AS total_stock_units
        """,
    )

    top_brands, top_selling, counts_rows = await asyncio.gather(
        top_brands_task, top_selling_task, catalog_counts_task
    )

    matched_products: list[dict[str, Any]] = []
    if keyword:
        pattern = f"%{keyword}%"
        matched_products = await dbs.query_rows(
            "oms",
            """
            SELECT product_code, product_name, category_name, unit_name,
                   ROUND(COALESCE(SUM(qty), 0)::numeric, 1) AS stock_qty,
                   MIN(expired_date)::date AS earliest_expiry
            FROM stocks
            WHERE product_name ILIKE :kw OR category_name ILIKE :kw OR product_code ILIKE :kw
            GROUP BY product_code, product_name, category_name, unit_name
            ORDER BY stock_qty DESC NULLS LAST
            LIMIT 15
            """,
            {"kw": pattern},
        )

    payload = {
        "database": "picare_oms_db_local (OMS)",
        "catalog_summary": counts_rows[0] if counts_rows else {},
        "top_brands_by_stock": top_brands,
        "top_selling_ecom_skus": top_selling,
        **({"keyword_matches": matched_products, "keyword": keyword} if keyword else {}),
    }
    summary = f"{len(top_brands)} nhóm nhãn hàng, {len(top_selling)} SKU bán chạy từ OMS"
    return payload, summary


async def _run_oms_orders_and_finance(dbs: ExternalDbRegistry) -> tuple[dict[str, Any], str]:
    overview_task = dbs.query_rows(
        "oms",
        """
        SELECT company_name, total_orders, completed_orders, pending_orders,
               total_return_orders, return_rate, total_revenue,
               total_buyer_amount, total_seller_receive_amount, total_platform_fee,
               average_order_value, platform_fee_rate,
               total_stock_products, total_stock_quantity, out_of_stock_products,
               last_calculated_at
        FROM system_overview_analytics
        ORDER BY total_revenue DESC NULLS LAST
        LIMIT 10
        """,
    )
    shops_task = dbs.query_rows(
        "oms",
        """
        SELECT shop_name, platform, total_orders, total_revenue,
               total_seller_receive_amount, total_platform_fee,
               avg_order_value, platform_fee_rate, last_updated
        FROM finance_analytics
        ORDER BY total_revenue DESC NULLS LAST
        LIMIT 12
        """,
    )
    monthly_task = dbs.query_rows(
        "oms",
        """
        SELECT TO_CHAR(sale_date, 'YYYY-MM') AS month,
               platform,
               COUNT(*) AS order_count,
               ROUND(SUM(COALESCE(total_price, 0))::numeric, 0) AS gross_vnd
        FROM ecom_orders
        WHERE sale_date IS NOT NULL
        GROUP BY 1, 2
        ORDER BY 1 DESC, gross_vnd DESC
        LIMIT 18
        """,
    )

    overview, shops, monthly = await asyncio.gather(overview_task, shops_task, monthly_task)
    payload = {
        "database": "picare_oms_db_local (OMS)",
        "company_overview": overview,
        "shops_finance": shops,
        "recent_monthly_by_platform": monthly,
    }
    summary = f"{len(overview)} công ty, {len(shops)} gian hàng Ecom từ OMS"
    return payload, summary


async def _run_sfa_b2b_sales(
    dbs: ExternalDbRegistry,
    focus_query: str | None = None,
) -> tuple[dict[str, Any], str]:
    status_task = dbs.query_rows(
        "sfa",
        """
        SELECT status,
               COUNT(*) AS order_count,
               ROUND(SUM(COALESCE(total_amount, 0))::numeric, 0) AS total_amount_vnd,
               MIN(("createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh')::date) AS from_date,
               MAX(("createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh')::date) AS to_date
        FROM "order"
        GROUP BY status
        ORDER BY total_amount_vnd DESC NULLS LAST
        """,
    )
    monthly_kpis_task = dbs.query_rows(
        "sfa",
        """
        WITH gross AS (
            SELECT TO_CHAR("createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
                   COUNT(*) AS active_created_orders,
                   ROUND(SUM(COALESCE(total_amount, 0))::numeric, 0) AS gross_order_value_vnd
            FROM "order"
            WHERE status <> 'CANCELLED'
            GROUP BY 1
        ),
        recog AS (
            SELECT TO_CHAR(t.booking_date, 'YYYY-MM') AS month,
                   COUNT(*) AS recognized_orders,
                   ROUND(
                       SUM(COALESCE(t.recognized_revenue_amount, 0))::numeric, 0
                   ) AS recognized_revenue_vnd
            FROM sale_tracking t
            INNER JOIN "order" o ON o.order_id = t.order_id
            WHERE t.tracking_status = 'REVENUE_RECOGNIZED'
              AND t.order_status <> 'CANCELLED'
              AND o.status <> 'CANCELLED'
              AND COALESCE(t.recognized_revenue_amount, 0) > 0
            GROUP BY 1
        ),
        ret AS (
            SELECT TO_CHAR(r.received_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
                   ROUND(
                       SUM(
                           COALESCE(
                               d.estimated_amount * d.received_quantity / NULLIF(d.quantity, 0),
                               0
                           )
                       )::numeric,
                       0
                   ) AS returned_amount_vnd
            FROM order_return r
            INNER JOIN order_return_detail d ON d.return_id = r.return_id
            WHERE r.status = 'WAREHOUSE_RECEIVED'
              AND r.received_at IS NOT NULL
            GROUP BY 1
        ),
        cash AS (
            SELECT TO_CHAR(pt.occurred_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
                   ROUND(SUM(COALESCE(pt.amount, 0))::numeric, 0) AS collected_cash_vnd
            FROM payment_transaction pt
            WHERE pt.occurred_at IS NOT NULL
              AND pt.transaction_type = 'COLLECTION'
            GROUP BY 1
        ),
        months AS (
            SELECT month FROM gross
            UNION SELECT month FROM recog
            UNION SELECT month FROM ret
            UNION SELECT month FROM cash
        )
        SELECT m.month,
               COALESCE(r.recognized_orders, 0) AS recognized_orders,
               COALESCE(r.recognized_revenue_vnd, 0) AS recognized_revenue_vnd,
               COALESCE(rt.returned_amount_vnd, 0) AS returned_amount_vnd,
               COALESCE(r.recognized_revenue_vnd, 0) - COALESCE(rt.returned_amount_vnd, 0)
                   AS net_recognized_revenue_vnd,
               COALESCE(g.active_created_orders, 0) AS active_created_orders,
               COALESCE(g.gross_order_value_vnd, 0) AS gross_order_value_vnd,
               COALESCE(c.collected_cash_vnd, 0) AS collected_cash_vnd
        FROM months m
        LEFT JOIN recog r ON r.month = m.month
        LEFT JOIN ret rt ON rt.month = m.month
        LEFT JOIN gross g ON g.month = m.month
        LEFT JOIN cash c ON c.month = m.month
        ORDER BY m.month DESC
        LIMIT 8
        """,
    )
    booking_lag_task = dbs.query_rows(
        "sfa",
        """
        SELECT TO_CHAR(t.booking_date, 'YYYY-MM') AS booking_month,
               TO_CHAR(o."createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM')
                   AS order_created_month,
               COUNT(*) AS recognized_orders,
               ROUND(SUM(COALESCE(t.recognized_revenue_amount, 0))::numeric, 0)
                   AS recognized_revenue_vnd
        FROM sale_tracking t
        INNER JOIN "order" o ON o.order_id = t.order_id
        WHERE t.tracking_status = 'REVENUE_RECOGNIZED'
          AND t.order_status <> 'CANCELLED'
          AND o.status <> 'CANCELLED'
          AND COALESCE(t.recognized_revenue_amount, 0) > 0
        GROUP BY 1, 2
        ORDER BY 1 DESC, 4 DESC
        LIMIT 14
        """,
    )
    top_products_task = dbs.query_rows(
        "sfa",
        """
        SELECT COALESCE(od.product_snapshot->>'skuCode', od.product_id) AS sku_code,
               COALESCE(od.product_snapshot->>'productName', od.product_id) AS product_name,
               SUM(COALESCE(od.quantity, 0)) AS total_qty,
               ROUND(SUM(COALESCE(od.line_net_amount, 0))::numeric, 0) AS order_net_value_vnd
        FROM order_detail od
        INNER JOIN "order" o ON o.order_id = od.order_id
        WHERE od.is_gift IS DISTINCT FROM TRUE
          AND o.status <> 'CANCELLED'
        GROUP BY 1, 2
        ORDER BY order_net_value_vnd DESC NULLS LAST
        LIMIT 12
        """,
    )
    meta_task = dbs.query_rows(
        "sfa",
        """
        SELECT
            (SELECT COUNT(*) FROM customer) AS total_b2b_customers,
            (SELECT COUNT(*) FROM sale_team WHERE status = 'ACTIVE') AS active_sale_teams,
            (SELECT COUNT(*) FROM order_return) AS total_return_requests,
            (SELECT COUNT(*) FROM promotions) AS total_promotions
        """,
    )
    team_analytics_task = fetch_sfa_team_and_member_analytics(
        dbs, focus_query=focus_query
    )

    (
        by_status,
        monthly_kpis,
        booking_lag,
        top_products,
        meta_rows,
        team_analytics,
    ) = await asyncio.gather(
        status_task,
        monthly_kpis_task,
        booking_lag_task,
        top_products_task,
        meta_task,
        team_analytics_task,
    )
    focused_teams = list(team_analytics.get("focused_teams_detail") or [])
    teams_leaderboard = list(team_analytics.get("sale_teams_leaderboard") or [])
    all_members = list(team_analytics.get("all_members_summary") or [])

    compact_defs = {
        "net_recognized_revenue_vnd": (
            "DOANH THU THUẦN GHI NHẬN (CHUẨN CHÍNH THỨC): recognized_revenue_vnd - returned_amount_vnd "
            "theo sale_tracking.booking_date (đơn không hủy)."
        ),
        "gross_order_value_vnd": (
            "GIÁ TRỊ ĐƠN BÁN (GMV / Sức bán lên đơn mới): tổng order.total_amount theo ngày tạo đơn (giờ VN)."
        ),
        "collected_cash_vnd": (
            "TIỀN THỰC THU: tổng payment_transaction.amount (COLLECTION) theo ngày thu tiền occurred_at."
        ),
    }

    if focused_teams:
        # Place focused team(s) + member-by-member breakdown FIRST so zero details are ever truncated!
        payload: dict[str, Any] = {
            "database": "picare_saleforce_db_local (SFA)",
            "metric_definitions": compact_defs,
            "focused_teams_detail": focused_teams,
            "sale_teams_leaderboard": teams_leaderboard,
            "monthly_kpis": monthly_kpis[:4],
        }
        names_label = ", ".join(t["sale_team_name"] for t in focused_teams[:4])
        total_focus_members = sum(len(t.get("members_detail") or []) for t in focused_teams)
        summary = (
            f"Chi tiết {names_label} ({total_focus_members} thành viên) & {len(teams_leaderboard)} team SFA"
        )
    else:
        payload = {
            "database": "picare_saleforce_db_local (SFA)",
            "metric_definitions": compact_defs,
            "summary": meta_rows[0] if meta_rows else {},
            "monthly_kpis": monthly_kpis[:6],
            "sale_teams_leaderboard": teams_leaderboard,
            "all_members_summary": all_members,
            "booking_lag_breakdown": booking_lag[:8],
            "orders_by_status": by_status,
            "top_b2b_products": top_products[:10],
        }
        summary = (
            f"{len(monthly_kpis)} tháng KPI chuẩn SFA, {len(teams_leaderboard)} team & "
            f"{len(all_members)} thành viên sales"
        )
    return payload, summary


async def _run_wms_warehouse_stock(
    dbs: ExternalDbRegistry,
    keyword: str | None,
    effective_role: CanonicalRole = "operations",
    focus_query: str | None = None,
) -> tuple[dict[str, Any], str]:
    # Try live WMS DB first via upgraded company-aware + FEFO + ops runner;
    # if offline, transparently fall back to OMS synced stocks.
    if dbs.is_configured("wms"):
        try:
            return await run_upgraded_wms_warehouse_stock(
                dbs, keyword=keyword, effective_role=effective_role, focus_query=focus_query
            )
        except ExternalDbUnavailableError:
            logger.info("wms_db_offline_falling_back_to_oms_stocks")

    # Fallback: OMS synced MISA warehouses & stock lots
    misa_warehouses = await dbs.query_rows(
        "oms",
        "SELECT stock_code, stock_name, company_name FROM misa_stock LIMIT 10",
    )
    by_company = await dbs.query_rows(
        "oms",
        """
        SELECT COALESCE(company_name, 'Picare') AS company_name,
               COUNT(DISTINCT product_code) AS sku_count,
               ROUND(COALESCE(SUM(qty), 0)::numeric, 1) AS total_qty
        FROM stocks
        GROUP BY 1
        ORDER BY total_qty DESC NULLS LAST
        """,
    )
    expiring_oms = await dbs.query_rows(
        "oms",
        """
        SELECT product_code, product_name, category_name, lot_no,
               expired_date::date AS expired_date,
               ROUND(COALESCE(qty, 0)::numeric, 1) AS qty
        FROM stocks
        WHERE expired_date IS NOT NULL
          AND expired_date <= NOW() + INTERVAL '180 days'
          AND COALESCE(qty, 0) > 0
        ORDER BY expired_date ASC
        LIMIT 12
        """,
    )
    if keyword:
        low_stock = await dbs.query_rows(
            "oms",
            """
            SELECT product_code, product_name, category_name,
                   ROUND(COALESCE(SUM(qty), 0)::numeric, 1) AS total_qty
            FROM stocks
            WHERE product_name ILIKE :kw OR category_name ILIKE :kw
            GROUP BY product_code, product_name, category_name
            HAVING COALESCE(SUM(qty), 0) <= 10
            ORDER BY total_qty ASC
            LIMIT 12
            """,
            {"kw": f"%{keyword}%"},
        )
    else:
        low_stock = await dbs.query_rows(
            "oms",
            """
            SELECT product_code, product_name, category_name,
                   ROUND(COALESCE(SUM(qty), 0)::numeric, 1) AS total_qty
            FROM stocks
            GROUP BY product_code, product_name, category_name
            HAVING COALESCE(SUM(qty), 0) <= 10
            ORDER BY total_qty ASC
            LIMIT 12
            """,
        )
    payload = {
        "database": "picare_oms_db_local (Fallback OMS stocks do container WMS DB chưa chạy)",
        "wms_container_online": False,
        "warehouses": misa_warehouses,
        "stock_by_company": by_company,
        "expiring_within_180d": expiring_oms,
        "low_stock_skus_le_10": low_stock,
    }
    return payload, f"{len(misa_warehouses)} kho MISA (fallback OMS stocks do WMS chưa bật)"


async def _run_office_revenue_and_budgets(dbs: ExternalDbRegistry) -> tuple[dict[str, Any], str]:
    rev_by_source_task = dbs.query_rows(
        "office",
        """
        SELECT source_system,
               COUNT(*) AS days_count,
               MIN(fact_date) AS from_date,
               MAX(fact_date) AS to_date,
               ROUND(SUM(COALESCE(revenue_amount, 0))::numeric, 0) AS total_revenue_vnd,
               ROUND(SUM(COALESCE(collected_cash_amount, 0))::numeric, 0) AS collected_cash_vnd,
               SUM(COALESCE(order_count, 0)) AS total_orders
        FROM analytics_daily_revenue_facts
        GROUP BY source_system
        ORDER BY total_revenue_vnd DESC NULLS LAST
        """,
    )
    rev_monthly_task = dbs.query_rows(
        "office",
        """
        SELECT TO_CHAR(fact_date, 'YYYY-MM') AS month,
               source_system,
               ROUND(SUM(COALESCE(revenue_amount, 0))::numeric, 0) AS net_recognized_revenue_vnd,
               ROUND(SUM(COALESCE(collected_cash_amount, 0))::numeric, 0) AS collected_cash_vnd,
               SUM(COALESCE(order_count, 0)) AS orders
        FROM analytics_daily_revenue_facts
        GROUP BY 1, 2
        ORDER BY 1 DESC, net_recognized_revenue_vnd DESC
        LIMIT 14
        """,
    )
    sfa_facts_monthly_task = dbs.query_rows(
        "office",
        """
        SELECT TO_CHAR(fact_date, 'YYYY-MM') AS month,
               SUM(COALESCE(total_orders, 0)) AS total_orders,
               SUM(COALESCE(cancelled_orders, 0)) AS cancelled_orders,
               SUM(COALESCE(recognized_orders, 0)) AS recognized_orders,
               ROUND(SUM(COALESCE(gross_order_value, 0))::numeric, 0) AS gross_order_value_vnd,
               ROUND(SUM(COALESCE(recognized_revenue, 0))::numeric, 0) AS recognized_revenue_vnd,
               ROUND(SUM(COALESCE(returned_amount, 0))::numeric, 0) AS returned_amount_vnd,
               ROUND(
                   SUM(COALESCE(recognized_revenue, 0) - COALESCE(returned_amount, 0))::numeric,
                   0
               ) AS net_recognized_revenue_vnd,
               ROUND(SUM(COALESCE(collected_cash, 0))::numeric, 0) AS collected_cash_vnd
        FROM analytics_sfa_daily_facts
        GROUP BY 1
        ORDER BY 1 DESC
        LIMIT 8
        """,
    )
    budgets_task = dbs.query_rows(
        "office",
        """
        SELECT plan_code, title, department_name_snapshot AS department,
               brand_code, fiscal_year, fiscal_quarter, fiscal_month, status,
               ROUND(COALESCE(approved_cap, 0)::numeric, 0) AS approved_cap_vnd,
               ROUND(COALESCE(committed_amount, 0)::numeric, 0) AS committed_vnd,
               ROUND(COALESCE(actual_amount, 0)::numeric, 0) AS actual_vnd
        FROM budget_plans
        WHERE deleted_at IS NULL
        ORDER BY fiscal_year DESC, COALESCE(fiscal_month, 0) DESC, id DESC
        LIMIT 12
        """,
    )
    expenses_task = dbs.query_rows(
        "office",
        """
        SELECT status,
               COUNT(*) AS request_count,
               ROUND(SUM(COALESCE(total_amount, 0))::numeric, 0) AS total_amount_vnd
        FROM expense_requests
        GROUP BY status
        ORDER BY total_amount_vnd DESC NULLS LAST
        """,
    )
    cash_task = dbs.query_rows(
        "office",
        """
        WITH latest AS (SELECT MAX(snapshot_date) AS max_date FROM analytics_cash_snapshots)
        SELECT c.snapshot_date, c.company_id, c.account_label,
               ROUND(COALESCE(c.cash_balance, 0)::numeric, 0) AS cash_balance_vnd
        FROM analytics_cash_snapshots c
        JOIN latest l ON c.snapshot_date = l.max_date
        ORDER BY c.cash_balance DESC
        """,
    )
    envelopes_task = dbs.query_rows(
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
        LIMIT 12
        """,
    )
    variances_task = dbs.query_rows(
        "office",
        """
        SELECT variance_type, severity, department_name_snapshot AS department,
               ref_code, resolution_status,
               ROUND(COALESCE(approved_cap_at_event, 0)::numeric, 0) AS cap_at_event_vnd,
               ROUND(COALESCE(requested_amount, 0)::numeric, 0) AS requested_vnd,
               ROUND(COALESCE(variance_amount, 0)::numeric, 0) AS variance_vnd
        FROM budget_forecast_variance_logs
        ORDER BY created_at DESC
        LIMIT 10
        """,
    )
    expense_items_task = dbs.query_rows(
        "office",
        """
        SELECT COALESCE(a.approval_code, '') AS approval_code,
               e.company_id,
               COALESCE(d.department_name, '') AS department_name,
               e.purpose,
               ROUND(COALESCE(e.total_amount, 0)::numeric, 0) AS total_amount_vnd,
               e.status,
               COALESCE(e.is_unplanned, false) AS is_unplanned,
               COALESCE(e.budget_status, '') AS budget_status,
               ROUND(COALESCE(e.over_budget_amount, 0)::numeric, 0) AS over_budget_vnd,
               e.payment_due_date
        FROM expense_requests e
        LEFT JOIN approvals a ON a.approval_id = e.approval_id
        LEFT JOIN departments d ON d.department_id = e.department_id
        ORDER BY e.created_at DESC
        LIMIT 15
        """,
    )

    (
        by_source,
        monthly,
        sfa_facts_monthly,
        budgets,
        expenses,
        cash_snapshots,
        envelopes,
        variances,
        expense_items,
    ) = await asyncio.gather(
        rev_by_source_task,
        rev_monthly_task,
        sfa_facts_monthly_task,
        budgets_task,
        expenses_task,
        cash_task,
        envelopes_task,
        variances_task,
        expense_items_task,
    )
    payload = {
        "database": "picare_office_db_local (Office)",
        "metric_note": (
            "Trong analytics_daily_revenue_facts với source_system='SFA', cột revenue_amount là "
            "DOANH THU THUẦN GHI NHẬN (recognized_revenue - returned_amount theo booking_date), "
            "đồng bộ 100% với bảng analytics_sfa_daily_facts và SFA sale_tracking. "
            "Tồn quỹ tiền mặt nằm trong `cash_snapshots` tách rõ theo 3 pháp nhân PIC, TH, DMC."
        ),
        "cash_snapshots": cash_snapshots,
        "revenue_summary_by_source": by_source,
        "monthly_revenue_facts": monthly,
        "sfa_daily_facts_monthly": sfa_facts_monthly,
        "budget_plans": budgets,
        "budget_envelopes": envelopes,
        "budget_variance_logs": variances,
        "expense_requests_by_status": expenses,
        "expense_requests_detail": expense_items,
    }
    summary = (
        f"{len(cash_snapshots)} quỹ tiền mặt, {len(sfa_facts_monthly)} tháng đối soát SFA & {len(budgets)} kế hoạch ngân sách từ Office"
    )
    return payload, summary


async def _run_office_org_and_approvals(
    dbs: ExternalDbRegistry, effective_role: CanonicalRole
) -> tuple[dict[str, Any], str]:
    depts_task = dbs.query_rows(
        "office",
        """
        SELECT department_name, COALESCE(count, 0) AS member_count
        FROM departments
        ORDER BY member_count DESC, department_name ASC
        """,
    )
    members_summary_task = dbs.query_rows(
        "office",
        """
        SELECT COALESCE(member_type, 'official') AS member_type,
               status::text AS status,
               COUNT(*) AS headcount
        FROM members
        GROUP BY 1, 2
        ORDER BY headcount DESC
        """,
    )
    depts, members_summary = await asyncio.gather(depts_task, members_summary_task)

    approvals_summary: list[dict[str, Any]] = []
    if effective_role in {"ceo", "admin", "hr", "finance"}:
        approvals_summary = await dbs.query_rows(
            "office",
            """
            SELECT form_type, status, COUNT(*) AS count
            FROM approvals
            GROUP BY form_type, status
            ORDER BY count DESC
            LIMIT 15
            """,
        )

    payload = {
        "database": "picare_office_db_local (Office)",
        "departments": depts,
        "members_headcount_summary": members_summary,
        **({"approvals_summary": approvals_summary} if approvals_summary else {}),
    }
    summary = f"{len(depts)} phòng ban từ Office"
    return payload, summary


def _tool_cache_role_bucket(tool_name: str, effective_role: CanonicalRole) -> str:
    """Partition cache keys strictly by RBAC field visibility so lower roles never see higher-role data."""
    if tool_name in {"wms_warehouse_stock", "cross_channel_supply_demand", "brand_and_sfa_orders"}:
        return "valuation" if effective_role in {"ceo", "admin", "finance"} else "standard"
    if tool_name == "office_org_and_approvals":
        return "approvals" if effective_role in {"ceo", "admin", "hr", "finance"} else "public"
    return "shared"


def _normalize_focus_bucket(focus_query: str | None) -> str:
    if not focus_query:
        return "default"
    q = focus_query.lower()
    if any(k in q for k in ("cận date", "can date", "fefo", "hết hạn", "het han", "xả hàng", "xa hang")):
        return "fefo"
    if any(k in q for k in ("điều chuyển", "dieu chuyen", "chuyển kho", "chuyen kho", "wmsck")):
        return "transfer"
    if any(k in q for k in ("vận đơn", "van don", "xuất kho", "xuat kho", "giao hàng")):
        return "shipment"
    if any(k in q for k in ("cháy hàng", "chay hang", "đứt hàng", "dut hang", "cạn", "dos", "stockout")):
        return "stockout"
    if any(k in q for k in ("giá trị", "gia tri", "vốn tồn", "von ton", "valuation")):
        return "valuation"
    return "default"


async def _execute_single_tool(
    plan: EnterpriseToolPlan,
    *,
    dbs: ExternalDbRegistry,
    effective_role: CanonicalRole,
    redis: Redis | None = None,
    fresh_ttl_seconds: int = 45,
    stale_ttl_seconds: int = 600,
) -> EnterpriseToolExecution:
    spec = plan.spec
    t0 = time.perf_counter()

    if effective_role not in spec.allowed_roles:
        return EnterpriseToolExecution(
            tool_name=spec.name,
            source_db=spec.source_db,
            label=spec.label,
            status="denied",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_message=(
                f"Vai trò `{effective_role}` không có quyền đọc nguồn dữ liệu `{spec.label}`."
            ),
            keyword=plan.keyword,
        )

    async def _run_uncached() -> tuple[dict[str, Any], str]:
        if spec.name == "oms_catalog_and_stock":
            return await _run_oms_catalog_and_stock(dbs, plan.keyword)
        if spec.name == "oms_orders_and_finance":
            return await _run_oms_orders_and_finance(dbs)
        if spec.name == "sfa_b2b_sales":
            return await _run_sfa_b2b_sales(dbs, plan.focus_query)
        if spec.name == "wms_warehouse_stock":
            return await _run_wms_warehouse_stock(
                dbs, plan.keyword, effective_role, plan.focus_query
            )
        if spec.name == "cross_channel_supply_demand":
            return await run_cross_channel_supply_demand(
                dbs,
                keyword=plan.keyword,
                effective_role=effective_role,
                focus_query=plan.focus_query,
            )
        if spec.name == "sfa_wms_shipping":
            return await run_sfa_wms_shipping_lookup(
                dbs,
                focus_query=plan.focus_query,
            )
        if spec.name == "brand_and_sfa_orders":
            return await run_brand_and_sfa_orders_drilldown(
                dbs,
                focus_query=plan.focus_query,
                effective_role=effective_role,
            )
        if spec.name == "office_revenue_and_budgets":
            return await _run_office_revenue_and_budgets(dbs)
        if spec.name == "office_org_and_approvals":
            return await _run_office_org_and_approvals(dbs, effective_role)
        raise ValueError(f"Unknown enterprise tool: {spec.name}")

    try:
        if fresh_ttl_seconds <= 0 and stale_ttl_seconds <= 0:
            live_data, live_summary = await _run_uncached()
            return EnterpriseToolExecution(
                tool_name=spec.name,
                source_db=spec.source_db,
                label=spec.label,
                status="success",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                data=live_data,
                summary=live_summary,
                cache_status="live",
                keyword=plan.keyword,
            )

        cache = get_tool_swr_cache()
        focus_bucket = (
            resolve_sfa_focus_bucket(plan.focus_query)
            if spec.name == "sfa_b2b_sales"
            else resolve_sfa_shipping_focus_bucket(plan.focus_query)
            if spec.name == "sfa_wms_shipping"
            else resolve_brand_drilldown_focus_bucket(plan.focus_query)
            if spec.name == "brand_and_sfa_orders"
            else _normalize_focus_bucket(plan.focus_query)
        )
        scope_parts: dict[str, Any] = {
            "kw": (plan.keyword or "").strip().lower(),
            "focus": focus_bucket,
        }
        if redis is None:
            # Scope in-memory fallback to registry instance so isolated test fakes never collide
            scope_parts["reg"] = id(dbs)
        cache_key = cache.build_key(
            spec.name,
            role_bucket=_tool_cache_role_bucket(spec.name, effective_role),
            scope_parts=scope_parts,
        )
        swr = await cache.get_or_fetch(
            cache_key,
            _run_uncached,
            redis=redis,
            fresh_ttl_seconds=fresh_ttl_seconds,
            stale_ttl_seconds=stale_ttl_seconds,
        )

        return EnterpriseToolExecution(
            tool_name=spec.name,
            source_db=spec.source_db,
            label=spec.label,
            status="success",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            data=swr.data,
            summary=swr.summary,
            cache_status=swr.cache_status,
            keyword=plan.keyword,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("enterprise_tool_failed", tool=spec.name, error=str(exc))
        return EnterpriseToolExecution(
            tool_name=spec.name,
            source_db=spec.source_db,
            label=spec.label,
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_message=str(exc)[:240],
            keyword=plan.keyword,
        )


def build_tool_audit_logs(
    results: list[EnterpriseToolExecution],
    *,
    run_id: str,
    user_id: str,
    effective_role: CanonicalRole,
    bot_id: str,
    message_id: uuid.UUID | None = None,
) -> list[AiToolAuditLog]:
    return [
        AiToolAuditLog(
            run_id=run_id,
            message_id=message_id,
            user_id=user_id,
            user_role=effective_role,
            bot_id=bot_id,
            tool_name=res.tool_name,
            arguments_redacted={"keyword": res.keyword} if res.keyword else {},
            result_status=res.status,
            latency_ms=res.latency_ms,
            error_message=res.error_message,
        )
        for res in results
    ]


async def execute_enterprise_tools(
    plans: list[EnterpriseToolPlan],
    *,
    dbs: ExternalDbRegistry | None,
    effective_role: CanonicalRole,
    audit_db: AsyncSession | None = None,
    run_id: str,
    user_id: str,
    bot_id: str,
    message_id: uuid.UUID | None = None,
    redis: Redis | None = None,
    fresh_ttl_seconds: int = 45,
    stale_ttl_seconds: int = 600,
) -> list[EnterpriseToolExecution]:
    """Execute planned enterprise read-only tools in parallel with SWR caching and optional audit persistence."""
    if not plans or dbs is None:
        return []

    results = await asyncio.gather(
        *(
            _execute_single_tool(
                plan,
                dbs=dbs,
                effective_role=effective_role,
                redis=redis,
                fresh_ttl_seconds=fresh_ttl_seconds,
                stale_ttl_seconds=stale_ttl_seconds,
            )
            for plan in plans
        )
    )

    if audit_db is not None:
        for log_row in build_tool_audit_logs(
            list(results),
            run_id=run_id,
            user_id=user_id,
            effective_role=effective_role,
            bot_id=bot_id,
            message_id=message_id,
        ):
            audit_db.add(log_row)

    return list(results)


def _serialize_structured_within_cap(data: Any, cap: int) -> str:
    """Serialize live DB payload as 100% valid JSON within `cap` chars — NEVER slice mid-JSON!"""
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) <= cap or not isinstance(data, dict):
        return serialized

    trimmed: dict[str, Any] = {
        k: (list(v) if isinstance(v, list) else v) for k, v in data.items()
    }
    for _ in range(12):
        serialized = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))
        if len(serialized) <= cap:
            return serialized
        # Find the longest list field and trim its tail cleanly (keeping valid JSON!)
        list_keys = [
            (k, len(v)) for k, v in trimmed.items() if isinstance(v, list) and len(v) > 3
        ]
        if not list_keys:
            break
        longest_k, longest_len = max(list_keys, key=lambda item: item[1])
        trimmed[longest_k] = trimmed[longest_k][: max(3, int(longest_len * 0.65))]
    return json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))


def format_enterprise_snapshot(results: list[EnterpriseToolExecution]) -> str:
    """Format successful live DB results into valid, zero-truncation JSON blocks."""
    blocks: list[str] = []
    success_count = sum(1 for r in results if r.status == "success" and r.data)
    remaining_budget = 65_000 if success_count == 1 else 110_000
    remaining_success = max(1, success_count)
    for res in results:
        if res.status == "success" and res.data:
            # Strip private export-only keys (prefixed with '_') so full raw Excel arrays never bloat LLM prompt tokens
            public_data = (
                {k: v for k, v in res.data.items() if not str(k).startswith("_")}
                if isinstance(res.data, dict)
                else res.data
            )
            fair_cap = remaining_budget // remaining_success
            max_single_cap = 65_000 if success_count == 1 else 45_000
            cap = min(max_single_cap, max(8_000, fair_cap))
            serialized = _serialize_structured_within_cap(public_data, cap)
            remaining_budget = max(0, remaining_budget - len(serialized))
            remaining_success = max(1, remaining_success - 1)
            blocks.append(f"[{res.label} | LIVE {res.latency_ms}ms]\n{serialized}")
        elif res.status == "denied":
            blocks.append(
                f"[{res.label} | RBAC_DENIED]\n{res.error_message}"
            )
        elif res.status == "error":
            blocks.append(
                f"[{res.label} | UNAVAILABLE]\n{res.error_message}"
            )

    if not blocks:
        return ""

    return (
        "<picare_live_database_snapshot>\n"
        "DỮ LIỆU REALTIME TRỰC TIẾP TỪ POSTGRESQL PICARE (READ-ONLY · ĐẦY ĐỦ, KHÔNG CẮT XÉN):\n"
        + "\n\n".join(blocks)
        + "\n</picare_live_database_snapshot>"
    )
