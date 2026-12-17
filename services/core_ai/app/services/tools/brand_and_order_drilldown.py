"""Dynamic Cross-Database Brand, SKU & SFA Order Drill-Down Engine (Read-Only).

Solves deep brand-level and order-line-level queries across Picare SFA (`"order"`,
`order_detail`, `sale_tracking`, `sale_tracking_detail`, `order_return`, `order_return_detail`,
`working_team`, `sale_team`), OMS (`ecom_orders`, `ecom_order_details`, `stocks`), and
WMS (`brand`, `product`, `stock`, `warehouse`) without hardcoded snapshot limits.

Capabilities:
1. Dynamic catalog discovery for all 109+ real Picare brands (including `AM+PM`, `OPV`,
   `LE PETIT MARSEILLAIS`, `TIMODORE`, `PAXMOLY`, `SACOPHAR`, `TÂM ĐỨC`, `ANASTASIA`,
   `SOS SKIN`, `SOS DENTI`, `EASYDEW`, `SEBAMED`, `CAPITANO`, `EUCERIN`, `SVR`, etc.)
   with punctuation-tolerant & accent-insensitive matching (`am+pm` == `ampm` == `am pm`).
2. Exact SFA brand accounting:
   - Official Recognized Net Revenue (`sale_tracking_detail.commissionable_amount - returned_amount`)
   - Active (non-cancelled) order line value (`order_detail.line_net_amount`)
   - Real physical stock outflow separated into `paid_qty` + `gift_qty` = `total_outflow_qty`
   - Complete filtered list of real SFA orders containing the brand (with SKUs, qty, value, team, customer)
3. OMS E-commerce brand sales breakdown (Shopee / TikTok / Haravan) + recent OMS order lines.
4. WMS live stock by company & sellable/non-sellable warehouse + FEFO + 30/90-day velocity
   (including SFA gift outflow!) + DOS & PO import replenishment plan per SKU.
5. General SFA order listing & brand leaderboard when querying SFA orders without a single brand.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry, ExternalDbUnavailableError
from app.core.telemetry import get_logger
from app.services.tools.supply_chain_bridge import (
    FINANCIAL_VALUATION_ROLES,
    classify_warehouse,
    normalize_company_id,
)

logger = get_logger("core_ai.tools.brand_and_order_drilldown")

# Built-in fallback mirror of real WMS/SFA brands (dynamically refreshed from live DBs every 10 min)
BUILTIN_KNOWN_BRANDS: tuple[str, ...] = (
    "A-DERMA",
    "ACM",
    "ACNE-AID",
    "ACNEMY",
    "AKNICARE",
    "ALLERGOFF®",
    "AM+PM",
    "ANASTASIA",
    "ATOPICLAIR",
    "AURA BEAUTY",
    "AVENE",
    "BABE",
    "BAYER",
    "BENZAC",
    "BIODERMA",
    "BOEHRINGER",
    "BRV HEALTHCARE",
    "CADITAR",
    "CANOVA",
    "CAPITANO",
    "CERAVE",
    "CETAPHIL",
    "CHARMING",
    "DALIV",
    "DERMA FORTE",
    "DERMA WHITE",
    "DERMATIX",
    "DR CICCARELLI",
    "DR HER PARIS",
    "DUCRAY",
    "EASYDEW",
    "ECLAT DU TEINT",
    "ELABAND",
    "ELLIPS",
    "ENDOCARE",
    "EUCERIN",
    "FCL",
    "FIXDERMA",
    "FLOSLEK",
    "GIGAMED",
    "GREEN TRIBU",
    "HELIOCARE",
    "HIRUSCAR",
    "HULO",
    "HURO",
    "HYPHENS PHARMAPTE",
    "IMEXPHARM",
    "IPEK",
    "IPSEN",
    "ISDIN",
    "ISDIN-ĐQ",
    "ISIS PHARMA",
    "IVATHERM",
    "J MEDICAL",
    "J MEDICAL INTER",
    "JOMI",
    "JUVE HEAL",
    "KINO",
    "LA ROCHE POSAY",
    "LABORATOIRES CHEMINEAU",
    "LATOPIC",
    "LE PETIT MARSEILLAIS",
    "LUX DERMA",
    "MARTIDERM",
    "MEDIPHARCO",
    "MEGADUO",
    "MELANCLAIR",
    "NEORETIN",
    "NEOSTRATA",
    "NGP",
    "NOURKRIN",
    "NOVO NORDISK",
    "OBAGI",
    "OLEA",
    "OPV",
    "ORLAVI",
    "PAXMOLY",
    "PFIZER",
    "PHARMALIFE",
    "PHYSIOGEL",
    "PIER PHARMA",
    "PIERROT",
    "REBONCEL",
    "ROCHE",
    "SACOPHAR",
    "SAFORELLE",
    "SANGPHARMA",
    "SANOFI",
    "SEBAMED",
    "SKINLOVERS",
    "SOS DENTI",
    "SOS SKIN",
    "SPM",
    "SVR",
    "SVR DQ",
    "SVR_CICA",
    "TAI YU",
    "THERAMID",
    "TIMODORE",
    "TOSARA",
    "TRANSPARENT",
    "TÂM ĐỨC",
    "URIAGE",
    "VICHY",
    "YUEJIN",
)

# Extra human spelling aliases -> canonical WMS/SFA brand codes
BRAND_ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "am+pm": ("AM+PM",),
    "ampm": ("AM+PM",),
    "am pm": ("AM+PM",),
    "am-pm": ("AM+PM",),
    "am + pm": ("AM+PM",),
    "am+pm skincare": ("AM+PM",),
    "ampm skincare": ("AM+PM",),
    "la roche": ("LA ROCHE POSAY",),
    "la roche-posay": ("LA ROCHE POSAY",),
    "la roche posay": ("LA ROCHE POSAY",),
    "laroche": ("LA ROCHE POSAY",),
    "lrp": ("LA ROCHE POSAY",),
    "a-derma": ("A-DERMA",),
    "aderma": ("A-DERMA",),
    "dr ciccarelli": ("DR CICCARELLI",),
    "dr.ciccarelli": ("DR CICCARELLI",),
    "drciccarelli": ("DR CICCARELLI",),
    "ciccarelli": ("DR CICCARELLI",),
    "dr.cicarelli": ("DR CICCARELLI",),
    "cicarelli": ("DR CICCARELLI",),
    "svr": ("SVR", "SVR DQ", "SVR_CICA"),
    "svr cica": ("SVR_CICA",),
    "svr_cica": ("SVR_CICA",),
    "svr dq": ("SVR DQ",),
    "isdin": ("ISDIN", "ISDIN-ĐQ"),
    "j medical": ("J MEDICAL", "J MEDICAL INTER"),
    "pax moly": ("PAXMOLY",),
    "isis": ("ISIS PHARMA",),
    "isispharma": ("ISIS PHARMA",),
    "le petit": ("LE PETIT MARSEILLAIS",),
    "marseillais": ("LE PETIT MARSEILLAIS",),
    "sos": ("SOS SKIN", "SOS DENTI"),
    "tam duc": ("TÂM ĐỨC",),
    "dermacoon": ("DERMACOON",),
    "acne aid": ("ACNE-AID",),
    "acneaid": ("ACNE-AID",),
    "allergoff": ("ALLERGOFF®",),
}

# Brand names that are generic English/Vietnamese words and must ONLY match when preceded by brand/product cues
_AMBIGUOUS_SINGLE_WORD_BRANDS: frozenset[str] = frozenset(
    {
        "UNIQUE",
        "TRANSPARENT",
        "INDUSTRIES",
        "CHARMING",
        "UNBRANDED",
        "KINO",
        "BABE",
        "HÀNG VIỆT NAM",
    }
)

_SFA_STATUS_VI: dict[str, str] = {
    "PENDING": "Chờ xử lý",
    "SYNC_PENDING": "Chờ đồng bộ",
    "WAITING_FINANCE": "Chờ duyệt TC",
    "WAITING_ADMIN": "Chờ duyệt Admin",
    "APPROVED": "Đã duyệt",
    "SHIPPING": "Đang giao",
    "SHIPPED": "Đã giao",
    "COMPLETED": "Hoàn thành",
    "INDEPENDENT_SALE": "Bán độc lập",
    "RETURN_PROCESSING": "Đang trả hàng",
    "RETURN_COMPLETED": "Đã trả hàng",
    "CANCEL_PENDING": "Chờ hủy",
    "CANCELLED": "Đã hủy",
}

_BRAND_OR_ORDER_DRILLDOWN_CUES: tuple[str, ...] = (
    "liệt kê đơn",
    "liet ke don",
    "liệt kê các đơn",
    "liet ke cac don",
    "danh sách đơn",
    "danh sach don",
    "các đơn có",
    "cac don co",
    "những đơn có",
    "nhung don co",
    "đơn có hàng",
    "don co hang",
    "đơn có sản phẩm",
    "don co san pham",
    "đơn chứa",
    "don chua",
    "đơn hàng sfa",
    "don hang sfa",
    "các đơn sfa",
    "cac don sfa",
    "tính doanh số",
    "tinh doanh so",
    "tính doanh thu",
    "tinh doanh thu",
    "doanh số của",
    "doanh so cua",
    "doanh thu của",
    "doanh thu cua",
    "doanh số nhãn",
    "doanh so nhan",
    "doanh thu nhãn",
    "doanh thu nhan",
    "doanh số theo nhãn",
    "doanh so theo nhan",
    "doanh thu theo nhãn",
    "doanh thu theo nhan",
    "doanh số brand",
    "doanh so brand",
    "doanh thu brand",
    "doanh thu brand",
    "nhập hàng",
    "nhap hang",
    "kế hoạch nhập",
    "ke hoach nhap",
    "đặt po",
    "dat po",
    "đặt hàng nhập",
    "dat hang nhap",
    "nhập thêm",
    "nhap them",
    "bổ sung hàng",
    "bo sung hang",
    "top nhãn hàng",
    "top nhan hang",
    "top brand",
    "top thương hiệu",
    "top thuong hieu",
    "theo nhãn hàng",
    "theo nhan hang",
    "theo thương hiệu",
    "theo thuong hieu",
)

_BUSINESS_ACTION_CUES_FOR_BRAND: tuple[str, ...] = (
    *_BRAND_OR_ORDER_DRILLDOWN_CUES,
    "đơn hàng",
    "don hang",
    "các đơn",
    "cac don",
    "những đơn",
    "nhung don",
    "đơn bán",
    "don ban",
    "đơn sfa",
    "don sfa",
    "đơn oms",
    "don oms",
    "số đơn",
    "so don",
    "tổng đơn",
    "tong don",
    "doanh số",
    "doanh so",
    "doanh thu",
    "số bán",
    "so ban",
    "bán được",
    "ban duoc",
    "bán chạy",
    "ban chay",
    "sức bán",
    "suc ban",
    "tồn kho",
    "ton kho",
    "tồn khả dụng",
    "ton kha dung",
    "còn hàng",
    "con hang",
    "sfa",
    "oms",
    "wms",
    "b2b",
    "shopee",
    "tiktok",
    "picare",
    "bên mình",
    "ben minh",
    "của mình",
    "cua minh",
    "công ty",
    "cong ty",
    "hệ thống",
    "he thong",
    "khách mua",
    "khach mua",
    "khách hàng",
    "khach hang",
    "hàng tặng",
    "hang tang",
    "quà tặng",
    "qua tang",
    "hạn dùng",
    "han dung",
    "cận date",
    "can date",
    "fefo",
    "dos",
    "chiết khấu",
    "chiet khau",
)

_MONTH_RE = re.compile(r"(?:thang|tháng|\bt)\s*0?(\d{1,2})(?:\s*[/\-]\s*(20\d{2}))?", re.IGNORECASE)
_ISO_MONTH_RE = re.compile(r"(20\d{2})-(0[1-9]|1[0-2])")

# Process-level live brand catalog cache (refreshed every 10 minutes)
_LIVE_BRAND_CACHE: dict[str, Any] = {"loaded_at": 0.0, "brands": list(BUILTIN_KNOWN_BRANDS)}
_BRAND_CACHE_TTL_SECONDS = 600.0


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", str(raw)).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def _compact_brand_token(raw: str) -> str:
    """Fold text removing spaces & punctuation except keeping '+' collapsed (e.g. 'am+pm' -> 'ampm')."""
    return re.sub(r"[^a-z0-9]+", "", _fold_vn(raw))


def _num(val: Any) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_vi_int(val: float | int) -> str:
    return f"{int(round(val)):,}".replace(",", ".")


def _brand_pattern_match(text_folded: str, phrase_folded: str) -> re.Match[str] | None:
    """Boundary-aware brand match that safely handles '+' and '-' (e.g. 'am+pm', 'a-derma')."""
    if not phrase_folded or not text_folded:
        return None
    escaped = re.escape(phrase_folded)
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text_folded)


def _mask_span(text: str, match: re.Match[str]) -> str:
    """Replace matched span with spaces so shorter brand substrings (e.g. ROCHE inside LA ROCHE-POSAY) never false-match."""
    start, end = match.span()
    return text[:start] + (" " * (end - start)) + text[end:]


def detect_brands_in_text(
    text: str,
    *,
    extra_brands: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Detect canonical Picare brand code(s) mentioned in natural Vietnamese/English text."""
    folded = _fold_vn(text)
    if not folded:
        return []

    working = folded
    found: list[str] = []

    def _add_many(codes: tuple[str, ...] | list[str]) -> None:
        for code in codes:
            up = str(code).strip().upper()
            if up and up not in found:
                found.append(up)

    # 1. Check explicit multi-spelling aliases first (longest phrase first so 'la roche-posay' beats 'roche')
    for alias in sorted(BRAND_ALIAS_MAP.keys(), key=len, reverse=True):
        m = _brand_pattern_match(working, _fold_vn(alias))
        if m is not None:
            _add_many(BRAND_ALIAS_MAP[alias])
            working = _mask_span(working, m)

    # 2. Check all known brands (live DB cache + built-in + optional extra_brands)
    catalog: list[str] = list(
        dict.fromkeys([*_LIVE_BRAND_CACHE.get("brands", []), *BUILTIN_KNOWN_BRANDS, *(extra_brands or ())])
    )
    has_brand_prefix = any(
        cue in folded for cue in ("nhan hang", "thuong hieu", "brand", "hang ", "san pham ")
    )
    for brand in sorted(catalog, key=len, reverse=True):
        b_up = str(brand).strip().upper()
        if not b_up or len(b_up) < 3:
            continue
        if b_up in _AMBIGUOUS_SINGLE_WORD_BRANDS and not has_brand_prefix:
            continue
        if b_up in found:
            continue
        b_folded = _fold_vn(b_up)
        m = _brand_pattern_match(working, b_folded)
        if m is not None:
            found.append(b_up)
            working = _mask_span(working, m)
            continue
        # Punctuation-collapsed match for hyphen/plus/underscore brands (e.g. "am+pm" -> "ampm", "a-derma" -> "aderma")
        if any(ch in b_folded for ch in ("+", "-", "_", ".")):
            collapsed = _compact_brand_token(b_folded)
            if len(collapsed) >= 4:
                m2 = _brand_pattern_match(working, collapsed)
                if m2 is not None:
                    found.append(b_up)
                    working = _mask_span(working, m2)

    return found[:6]


def has_brand_or_sfa_order_drilldown_intent(text: str) -> bool:
    """Return True when the user asks about a Picare brand with business intent OR SFA order listing/brand sales."""
    lowered = " ".join((text or "").strip().lower().split())
    if not lowered:
        return False

    # Explicit drill-down verbs (listing orders, calculating brand sales, PO planning, brand leaderboard)
    if any(cue in lowered for cue in _BRAND_OR_ORDER_DRILLDOWN_CUES):
        return True

    # Any known Picare brand combined with an internal business / sales / stock / order cue
    brands = detect_brands_in_text(text)
    return bool(brands and any(cue in lowered for cue in _BUSINESS_ACTION_CUES_FOR_BRAND))


@dataclass(frozen=True)
class BrandOrderDrilldownQuery:
    brand_codes: tuple[str, ...] = ()
    primary_brand_label: str | None = None
    wants_order_list: bool = False
    wants_po_plan: bool = False
    wants_brand_leaderboard: bool = False
    include_cancelled: bool = False
    status_filter: str | None = None  # COMPLETED | SHIPPED | SHIPPING | APPROVED | WAITING_FINANCE | WAITING_ADMIN | CANCELLED
    month_filter: str | None = None  # YYYY-MM
    company_filter: str | None = None  # PIC | TH | DMC
    is_long_chau_only: bool = False
    sfa_only: bool = False
    oms_only: bool = False


def extract_brand_order_query(
    focus_query: str | None,
    *,
    extra_brands: list[str] | None = None,
) -> BrandOrderDrilldownQuery:
    raw = (focus_query or "").strip()
    if not raw:
        return BrandOrderDrilldownQuery()

    folded = _fold_vn(raw)
    brands = detect_brands_in_text(raw, extra_brands=extra_brands)
    primary_label = brands[0] if brands else None
    if primary_label and set(brands) == {"SVR", "SVR DQ", "SVR_CICA"}:
        primary_label = "SVR"
    elif primary_label and set(brands) == {"ISDIN", "ISDIN-ĐQ"}:
        primary_label = "ISDIN"
    elif primary_label and set(brands) == {"J MEDICAL", "J MEDICAL INTER"}:
        primary_label = "J MEDICAL"

    wants_order_list = any(
        k in folded
        for k in (
            "liet ke",
            "danh sach don",
            "cac don",
            "nhung don",
            "don co hang",
            "don co san pham",
            "don chua",
            "don nao",
            "chi tiet don",
            "xem don",
            "don hang sfa",
        )
    )
    wants_po_plan = any(
        k in folded
        for k in (
            "nhap hang",
            "ke hoach nhap",
            "dat po",
            "dat hang nhap",
            "nhap them",
            "bo sung hang",
            "ton kho",
            "ton kha dung",
            "dos",
            "fefo",
            "can date",
        )
    )
    wants_brand_leaderboard = not brands and any(
        k in folded
        for k in (
            "nhan hang",
            "thuong hieu",
            "brand",
            "theo hang",
            "top hang",
        )
    )
    include_cancelled = any(k in folded for k in ("ca don huy", "gom don huy", "don huy", "bi huy", "tat ca don"))

    status_filter: str | None = None
    if any(k in folded for k in ("cho duyet tai chinh", "waiting_finance")):
        status_filter = "WAITING_FINANCE"
    elif any(k in folded for k in ("cho duyet admin", "waiting_admin")):
        status_filter = "WAITING_ADMIN"
    elif any(k in folded for k in ("da huy", "bi huy", "don huy", "cancelled")):
        status_filter = "CANCELLED"
    elif any(k in folded for k in ("dang giao", "shipping")):
        status_filter = "SHIPPING"
    elif any(k in folded for k in ("da duyet", "approved")):
        status_filter = "APPROVED"
    elif any(k in folded for k in ("hoan thanh", "completed")):
        status_filter = "COMPLETED"

    month_filter: str | None = None
    m_iso = _ISO_MONTH_RE.search(raw)
    if m_iso:
        month_filter = f"{m_iso.group(1)}-{m_iso.group(2)}"
    else:
        m_vn = _MONTH_RE.search(folded)
        if m_vn:
            m_num = int(m_vn.group(1))
            if 1 <= m_num <= 12:
                year = m_vn.group(2) or "2026"
                month_filter = f"{year}-{m_num:02d}"

    company_filter: str | None = None
    comp_hits: list[str] = []
    if "trung hanh" in folded or re.search(r"\bth\b", folded):
        comp_hits.append("TH")
    if "dermacoon" in folded or re.search(r"\bdmc\b", folded):
        comp_hits.append("DMC")
    if re.search(r"\bpic\b", folded):
        comp_hits.append("PIC")
    if len(comp_hits) == 1:
        company_filter = comp_hits[0]

    is_long_chau_only = "long chau" in folded
    mentions_sfa = any(k in folded for k in ("sfa", "b2b", "dai ly", "phong kham", "nha thuoc"))
    mentions_oms = any(k in folded for k in ("oms", "shopee", "tiktok", "ecom", "san"))
    sfa_only = mentions_sfa and not mentions_oms
    oms_only = mentions_oms and not mentions_sfa

    return BrandOrderDrilldownQuery(
        brand_codes=tuple(brands),
        primary_brand_label=primary_label,
        wants_order_list=wants_order_list,
        wants_po_plan=wants_po_plan,
        wants_brand_leaderboard=wants_brand_leaderboard,
        include_cancelled=include_cancelled,
        status_filter=status_filter,
        month_filter=month_filter,
        company_filter=company_filter,
        is_long_chau_only=is_long_chau_only,
        sfa_only=sfa_only,
        oms_only=oms_only,
    )


def resolve_brand_drilldown_focus_bucket(focus_query: str | None) -> str:
    """Deterministic SWR cache bucket so different brands / months / statuses never collide."""
    q = extract_brand_order_query(focus_query)
    parts: list[str] = []
    if q.brand_codes:
        parts.append("br:" + ",".join(_compact_brand_token(b) for b in q.brand_codes[:3]))
    if q.wants_order_list:
        parts.append("list:1")
    if q.wants_po_plan:
        parts.append("po:1")
    if q.status_filter:
        parts.append("st:" + q.status_filter)
    if q.month_filter:
        parts.append("mo:" + q.month_filter)
    if q.company_filter:
        parts.append("co:" + q.company_filter)
    if q.is_long_chau_only:
        parts.append("lc:1")
    return "brand_sfa:" + ("|".join(parts) if parts else "leaderboard")


async def _refresh_live_brand_catalog(dbs: ExternalDbRegistry) -> list[str]:
    """Refresh live brand list from WMS + SFA + OMS every 10 minutes (fast, read-only)."""
    now = time.monotonic()
    if now - float(_LIVE_BRAND_CACHE.get("loaded_at", 0.0)) < _BRAND_CACHE_TTL_SECONDS:
        return list(_LIVE_BRAND_CACHE.get("brands", BUILTIN_KNOWN_BRANDS))

    found: set[str] = set(BUILTIN_KNOWN_BRANDS)
    tasks: list[Any] = []
    if dbs.is_configured("wms"):
        tasks.append(
            dbs.query_rows(
                "wms",
                "SELECT DISTINCT UPPER(TRIM(brand_code)) AS b FROM brand WHERE brand_code IS NOT NULL AND TRIM(brand_code) <> ''",
            )
        )
    if dbs.is_configured("sfa"):
        tasks.append(
            dbs.query_rows(
                "sfa",
                """
                SELECT DISTINCT UPPER(TRIM(product_snapshot->>'brandId')) AS b
                FROM order_detail
                WHERE product_snapshot->>'brandId' IS NOT NULL
                  AND TRIM(product_snapshot->>'brandId') <> ''
                """,
            )
        )
    if tasks:
        res = await asyncio.gather(*tasks, return_exceptions=True)
        for batch in res:
            if isinstance(batch, list):
                for r in batch:
                    b = str(r.get("b") or "").strip().upper()
                    if b and len(b) >= 2:
                        found.add(b)

    brands_list = sorted(found)
    _LIVE_BRAND_CACHE["loaded_at"] = now
    _LIVE_BRAND_CACHE["brands"] = brands_list
    return brands_list


def compute_brand_po_plan(
    *,
    wms_products: list[dict[str, Any]],
    wms_stock_rows: list[dict[str, Any]],
    sfa_sku_rows: list[dict[str, Any]],
    oms_sku_rows: list[dict[str, Any]],
    sfa_window_days: int = 30,
    oms_window_days: int = 30,
    target_cover_days: int = 60,
    include_valuation: bool = False,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Pure Python SKU-level inventory, FEFO, real physical velocity (incl. gifts!) & PO suggestion."""
    ref_day = today or datetime.now(UTC).date()
    sku_map: dict[str, dict[str, Any]] = {}

    def _ensure(sku: str, name: str = "", company_id: str = "PIC") -> dict[str, Any]:
        code = str(sku).strip().upper()
        entry = sku_map.get(code)
        if entry is None:
            entry = {
                "sku_code": code,
                "product_name": name or code,
                "companies": set(),
                "sellable_on_hand": 0.0,
                "sellable_reserved": 0.0,
                "sellable_available": 0.0,
                "kho_tong_avail": 0.0,
                "kho_online_avail": 0.0,
                "kho_b2b_avail": 0.0,
                "non_sellable_qty": 0.0,
                "earliest_expiry": None,
                "list_price_vnd": 0.0,
                "imported_price_vnd": 0.0,
                # All-time & recent velocity
                "sfa_paid_qty": 0.0,
                "sfa_gift_qty": 0.0,
                "sfa_total_outflow_qty": 0.0,
                "sfa_recent_outflow_qty": 0.0,
                "sfa_active_net_vnd": 0.0,
                "sfa_recognized_net_vnd": 0.0,
                "oms_total_qty": 0.0,
                "oms_recent_qty": 0.0,
                "oms_gross_vnd": 0.0,
            }
            sku_map[code] = entry
        if name and (not entry["product_name"] or entry["product_name"] == code):
            entry["product_name"] = name
        if company_id:
            entry["companies"].add(normalize_company_id(company_id))
        return entry

    for p in wms_products:
        sku = str(p.get("sku") or "").strip().upper()
        if not sku:
            continue
        ent = _ensure(sku, str(p.get("product_name") or sku), str(p.get("company_id") or "PIC"))
        if _num(p.get("price")) > 0:
            ent["list_price_vnd"] = max(ent["list_price_vnd"], _num(p.get("price")))
        if _num(p.get("imported_price")) > 0:
            ent["imported_price_vnd"] = max(ent["imported_price_vnd"], _num(p.get("imported_price")))

    for s in wms_stock_rows:
        sku = str(s.get("sku_code") or "").strip().upper()
        if not sku:
            continue
        ent = _ensure(sku, str(s.get("product_name") or sku), str(s.get("company_id") or "PIC"))
        role, is_sellable = classify_warehouse(
            s.get("warehouse_code"),
            sale_channel=s.get("sale_channel"),
            db_role=s.get("warehouse_role"),
            db_is_sellable=s.get("is_sellable"),
        )
        on_hand = _num(s.get("on_hand"))
        reserved = _num(s.get("reserved"))
        avail = _num(s.get("available"))
        if is_sellable:
            ent["sellable_on_hand"] += on_hand
            ent["sellable_reserved"] += reserved
            ent["sellable_available"] += avail
            if role == "MAIN_STORAGE":
                ent["kho_tong_avail"] += avail
            elif role == "ECOM_FULFILLMENT":
                ent["kho_online_avail"] += avail
            elif role == "B2B_CHANNEL":
                ent["kho_b2b_avail"] += avail
            exp_raw = str(s.get("earliest_exp") or "").strip()[:10]
            if (
                exp_raw
                and exp_raw < "2100-01-01"
                and (ent["earliest_expiry"] is None or exp_raw < ent["earliest_expiry"])
            ):
                ent["earliest_expiry"] = exp_raw
        else:
            ent["non_sellable_qty"] += on_hand

    for r in sfa_sku_rows:
        sku = str(r.get("sku_code") or "").strip().upper()
        if not sku:
            continue
        ent = _ensure(sku, str(r.get("product_name") or sku))
        ent["sfa_paid_qty"] += _num(r.get("paid_qty"))
        ent["sfa_gift_qty"] += _num(r.get("gift_qty"))
        ent["sfa_total_outflow_qty"] += _num(r.get("total_outflow_qty"))
        ent["sfa_recent_outflow_qty"] += _num(r.get("recent_outflow_qty"))
        ent["sfa_active_net_vnd"] += _num(r.get("active_net_vnd"))
        ent["sfa_recognized_net_vnd"] += _num(r.get("recognized_net_vnd"))

    for r in oms_sku_rows:
        sku = str(r.get("base_sku") or r.get("sku") or "").strip().upper()
        if not sku:
            continue
        ent = _ensure(sku, str(r.get("product_name") or sku))
        ent["oms_total_qty"] += _num(r.get("total_qty"))
        ent["oms_recent_qty"] += _num(r.get("recent_qty"))
        ent["oms_gross_vnd"] += _num(r.get("gross_vnd"))

    out_rows: list[dict[str, Any]] = []
    s_days = max(1, int(sfa_window_days))
    o_days = max(1, int(oms_window_days))

    for ent in sku_map.values():
        daily_sfa = ent["sfa_recent_outflow_qty"] / s_days
        daily_oms = ent["oms_recent_qty"] / o_days
        daily_total = daily_sfa + daily_oms
        avail = ent["sellable_available"]
        dos = round(avail / daily_total, 1) if daily_total > 0 else None

        suggested_po_60d = 0
        priority = "OK"
        if daily_total > 0:
            need_60d = math.ceil(daily_total * target_cover_days - avail)
            if need_60d > 0:
                suggested_po_60d = int(need_60d)
            if avail <= 0 or (dos is not None and dos < 15):
                priority = "URGENT_REORDER"
            elif dos is not None and dos < 45:
                priority = "REORDER_SOON"
            elif dos is not None and dos > 180:
                priority = "OVERSTOCK_HOLD"
        elif avail <= 10 and ent["sfa_total_outflow_qty"] > 0:
            priority = "LOW_STOCK_WATCH"
            suggested_po_60d = max(0, int(math.ceil(ent["sfa_total_outflow_qty"] * 0.5 - avail)))
        elif avail > 100:
            priority = "SLOW_MOVER_HOLD"
        elif (
            avail <= 0
            and ent["sfa_total_outflow_qty"] <= 0
            and ent["oms_total_qty"] <= 0
            and ent["non_sellable_qty"] <= 0
        ):
            priority = "INACTIVE_NO_STOCK"

        days_to_exp: int | None = None
        if ent["earliest_expiry"]:
            with contextlib.suppress(ValueError):
                days_to_exp = (date.fromisoformat(ent["earliest_expiry"]) - ref_day).days

        row: dict[str, Any] = {
            "sku_code": ent["sku_code"],
            "product_name": ent["product_name"],
            "sellable_available_qty": round(avail, 1),
            "kho_tong_avail": round(ent["kho_tong_avail"], 1),
            "kho_online_avail": round(ent["kho_online_avail"], 1),
            "kho_b2b_avail": round(ent["kho_b2b_avail"], 1),
            "reserved_qty": round(ent["sellable_reserved"], 1),
            "non_sellable_qty": round(ent["non_sellable_qty"], 1),
            "earliest_expiry": ent["earliest_expiry"],
            "days_to_expiry": days_to_exp,
            "sfa_paid_qty": int(round(ent["sfa_paid_qty"])),
            "sfa_gift_qty": int(round(ent["sfa_gift_qty"])),
            "sfa_total_outflow_qty": int(round(ent["sfa_total_outflow_qty"])),
            "sfa_recent_30d_outflow_qty": int(round(ent["sfa_recent_outflow_qty"])),
            "sfa_active_net_vnd": round(ent["sfa_active_net_vnd"]),
            "sfa_recognized_net_vnd": round(ent["sfa_recognized_net_vnd"]),
            "oms_total_qty": int(round(ent["oms_total_qty"])),
            "oms_gross_vnd": round(ent["oms_gross_vnd"]),
            "daily_outflow_velocity": round(daily_total, 2),
            "dos_days": dos,
            "po_priority": priority,
            "suggested_po_qty_60d": suggested_po_60d,
        }
        if include_valuation:
            if ent["imported_price_vnd"] > 0:
                row["imported_price_vnd"] = round(ent["imported_price_vnd"])
            if ent["list_price_vnd"] > 0:
                row["list_price_vnd"] = round(ent["list_price_vnd"])
        out_rows.append(row)

    priority_rank = {
        "URGENT_REORDER": 0,
        "REORDER_SOON": 1,
        "LOW_STOCK_WATCH": 2,
        "OK": 3,
        "OVERSTOCK_HOLD": 4,
        "SLOW_MOVER_HOLD": 5,
        "INACTIVE_NO_STOCK": 9,
    }
    out_rows.sort(
        key=lambda r: (
            priority_rank.get(r["po_priority"], 8),
            -(r["sfa_active_net_vnd"] + r["oms_gross_vnd"]),
            -r["sfa_total_outflow_qty"],
            r["sellable_available_qty"],
        )
    )
    return out_rows


async def _run_brand_deep_dive(
    dbs: ExternalDbRegistry,
    q: BrandOrderDrilldownQuery,
    *,
    effective_role: CanonicalRole,
) -> tuple[dict[str, Any], str]:
    brand_codes = [b.upper() for b in q.brand_codes]
    brand_label = q.primary_brand_label or brand_codes[0]
    include_valuation = effective_role in FINANCIAL_VALUATION_ROLES
    wms_online = dbs.is_configured("wms")
    sfa_online = dbs.is_configured("sfa")
    oms_online = dbs.is_configured("oms")

    # 1. Fetch all canonical SKUs for this brand from WMS product catalog first (fast ~5ms)
    wms_products: list[dict[str, Any]] = []
    brand_skus: list[str] = []
    if wms_online:
        with contextlib.suppress(ExternalDbUnavailableError):
            wms_products = await dbs.query_rows(
                "wms",
                """
                SELECT p.company_id, UPPER(TRIM(p.sku)) AS sku,
                       COALESCE(p.product_name, p.sku) AS product_name,
                       UPPER(TRIM(COALESCE(p.brand_id, ''))) AS brand_id,
                       p.price::float AS price,
                       p.imported_price::float AS imported_price
                FROM product p
                LEFT JOIN brand b ON UPPER(TRIM(b.brand_code)) = UPPER(TRIM(p.brand_id))
                WHERE UPPER(TRIM(COALESCE(p.brand_id, ''))) = ANY(:brands)
                   OR UPPER(TRIM(COALESCE(b.brand_name, ''))) = ANY(:brands)
                ORDER BY p.company_id, p.sku
                """,
                {"brands": brand_codes},
            )
            brand_skus = sorted({str(r["sku"]) for r in wms_products if r.get("sku")})

    # Optional filters for SFA order queries
    sfa_extra_where: list[str] = []
    sfa_params: dict[str, Any] = {"brands": brand_codes, "skus": brand_skus}
    if q.month_filter:
        sfa_extra_where.append(
            "TO_CHAR(o.\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :mo"
        )
        sfa_params["mo"] = q.month_filter
    if q.company_filter:
        sfa_extra_where.append("UPPER(o.company_id) = :co")
        sfa_params["co"] = q.company_filter
    if q.is_long_chau_only:
        sfa_extra_where.append("o.is_long_chau IS TRUE")
    if q.status_filter:
        sfa_extra_where.append("UPPER(o.status) = :st")
        sfa_params["st"] = q.status_filter

    sfa_filter_sql = (" AND " + " AND ".join(sfa_extra_where)) if sfa_extra_where else ""
    brand_match_sfa_sql = (
        "(UPPER(TRIM(COALESCE(od.product_snapshot->>'brandId', ''))) = ANY(:brands)"
        + (" OR UPPER(TRIM(COALESCE(od.product_snapshot->>'skuCode', ''))) = ANY(:skus)" if brand_skus else "")
        + ")"
    )

    # 2. Run SFA, OMS, and WMS queries concurrently
    sfa_status_task = (
        dbs.query_rows(
            "sfa",
            f"""
            SELECT o.status,
                   COUNT(DISTINCT o.order_id) AS order_cnt,
                   COUNT(DISTINCT o.order_id) FILTER (WHERE st.tracking_status = 'REVENUE_RECOGNIZED') AS recognized_order_cnt,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   SUM(COALESCE(od.quantity, 0)) AS total_outflow_qty,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS line_net_vnd
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            LEFT JOIN sale_tracking st ON st.order_id = o.order_id
            WHERE {brand_match_sfa_sql} {sfa_filter_sql}
            GROUP BY o.status
            ORDER BY order_cnt DESC
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    # Exact accounting-grade recognized revenue & returns for this brand from sale_tracking_detail!
    sfa_recognized_task = (
        dbs.query_rows(
            "sfa",
            f"""
            SELECT COUNT(DISTINCT st.order_id) AS recognized_orders,
                   ROUND(SUM(COALESCE(d.commissionable_amount, 0))::numeric, 0) AS recognized_gross_net_vnd,
                   ROUND(SUM(COALESCE(d.returned_amount, 0))::numeric, 0) AS returned_amount_vnd,
                   ROUND(SUM(COALESCE(d.commissionable_amount, 0) - COALESCE(d.returned_amount, 0))::numeric, 0) AS recognized_net_revenue_vnd,
                   SUM(COALESCE(d.returned_quantity, 0)) AS returned_qty
            FROM sale_tracking_detail d
            INNER JOIN sale_tracking st ON st.sale_tracking_id = d.sale_tracking_id
            INNER JOIN "order" o ON o.order_id = st.order_id
            WHERE st.tracking_status = 'REVENUE_RECOGNIZED'
              AND st.order_status <> 'CANCELLED'
              AND o.status <> 'CANCELLED'
              AND UPPER(TRIM(COALESCE(d.brand_id, ''))) = ANY(:brands)
              {sfa_filter_sql}
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    sfa_monthly_task = (
        dbs.query_rows(
            "sfa",
            f"""
            SELECT TO_CHAR(o."createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
                   COUNT(DISTINCT o.order_id) AS active_orders,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   SUM(COALESCE(od.quantity, 0)) AS total_outflow_qty,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS active_line_net_vnd,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE AND st.tracking_status = 'REVENUE_RECOGNIZED' THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS recognized_line_net_vnd
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            LEFT JOIN sale_tracking st ON st.order_id = o.order_id
            WHERE o.status <> 'CANCELLED'
              AND {brand_match_sfa_sql} {sfa_filter_sql}
            GROUP BY 1
            ORDER BY 1 DESC
            LIMIT 8
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    sfa_sku_task = (
        dbs.query_rows(
            "sfa",
            f"""
            WITH anchor AS (SELECT COALESCE(MAX("createdAt"), NOW()) AS max_dt FROM "order")
            SELECT UPPER(TRIM(COALESCE(od.product_snapshot->>'skuCode', od.product_id))) AS sku_code,
                   MAX(COALESCE(od.product_snapshot->>'productName', od.product_id)) AS product_name,
                   COUNT(DISTINCT o.order_id) AS order_cnt,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   SUM(COALESCE(od.quantity, 0)) AS total_outflow_qty,
                   SUM(CASE WHEN o."createdAt" >= a.max_dt - INTERVAL '30 days' THEN COALESCE(od.quantity, 0) ELSE 0 END) AS recent_outflow_qty,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS active_net_vnd,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE AND st.tracking_status = 'REVENUE_RECOGNIZED' THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS recognized_net_vnd
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            LEFT JOIN sale_tracking st ON st.order_id = o.order_id
            CROSS JOIN anchor a
            WHERE o.status <> 'CANCELLED'
              AND {brand_match_sfa_sql} {sfa_filter_sql}
            GROUP BY 1
            ORDER BY active_net_vnd DESC, total_outflow_qty DESC
            LIMIT 30
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    sfa_team_task = (
        dbs.query_rows(
            "sfa",
            f"""
            SELECT COALESCE(stm.sale_team_name, 'Chưa gắn team') AS sale_team_name,
                   COUNT(DISTINCT o.order_id) AS active_orders,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS active_net_vnd
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
            LEFT JOIN sale_team stm ON stm.sale_team_id = wt.sale_team_id
            WHERE o.status <> 'CANCELLED'
              AND {brand_match_sfa_sql} {sfa_filter_sql}
            GROUP BY 1
            ORDER BY active_net_vnd DESC
            LIMIT 10
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    # Full detailed SFA order list containing this brand (up to 100 real orders!)
    order_list_status_cond = "" if (q.include_cancelled or q.status_filter == "CANCELLED") else "AND o.status <> 'CANCELLED'"
    sfa_orders_list_task = (
        dbs.query_rows(
            "sfa",
            f"""
            SELECT o.order_id,
                   o.company_id,
                   o.status,
                   (st.tracking_status = 'REVENUE_RECOGNIZED') AS is_recognized,
                   TO_CHAR(o."createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'DD/MM/YYYY') AS order_date,
                   COALESCE(o.customer_snapshot->>'customerName', o.shipping_snapshot->>'recipientName', 'Khách B2B') AS customer_name,
                   COALESCE(stm.sale_team_name, '') AS sale_team_name,
                   ROUND(COALESCE(o.total_amount, 0)::numeric, 0) AS order_total_vnd,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS brand_net_vnd,
                   STRING_AGG(
                       COALESCE(od.product_snapshot->>'skuCode', od.product_id)
                       || ' x' || COALESCE(od.quantity, 0)::text
                       || CASE WHEN od.is_gift IS TRUE THEN '(tặng)' ELSE '' END,
                       ', ' ORDER BY od.id
                   ) AS skus
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            LEFT JOIN sale_tracking st ON st.order_id = o.order_id
            LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
            LEFT JOIN sale_team stm ON stm.sale_team_id = wt.sale_team_id
            WHERE {brand_match_sfa_sql} {order_list_status_cond} {sfa_filter_sql}
            GROUP BY o.order_id, o.company_id, o.status, st.tracking_status, o."createdAt",
                     o.customer_snapshot, o.shipping_snapshot, stm.sale_team_name, o.total_amount
            ORDER BY o."createdAt" DESC
            LIMIT 250
            """,
            sfa_params,
        )
        if sfa_online
        else None
    )

    # OMS Ecom brand sales (matched by base SKU OR brand name in product_name)
    brand_like_patterns = list(
        dict.fromkeys([f"%{b}%" for b in brand_codes] + [f"%{_compact_brand_token(b)}%" for b in brand_codes if len(_compact_brand_token(b)) >= 4])
    )
    oms_totals_task = (
        dbs.query_rows(
            "oms",
            """
            SELECT COUNT(DISTINCT o.order_id) AS order_cnt,
                   SUM(GREATEST(COALESCE(d.qty, 0), 0))::float AS total_qty,
                   ROUND(SUM(GREATEST(COALESCE(d.price, 0) * COALESCE(d.qty, 0), 0))::numeric, 0) AS gross_vnd
            FROM ecom_order_details d
            INNER JOIN ecom_orders o ON o.order_id = d.order_id
            WHERE LOWER(COALESCE(o.status, '')) NOT IN ('cancelled', 'canceled', 'returned', 'failed')
              AND (
                  UPPER(TRIM(d.sku)) = ANY(:skus)
                  OR UPPER(SPLIT_PART(TRIM(d.sku), '-', 1)) = ANY(:skus)
                  OR d.product_name ILIKE ANY(:pats)
              )
            """,
            {"skus": brand_skus, "pats": brand_like_patterns},
        )
        if oms_online
        else None
    )

    oms_sku_task = (
        dbs.query_rows(
            "oms",
            """
            WITH anchor AS (SELECT COALESCE(MAX(sale_date), NOW()) AS max_dt FROM ecom_orders)
            SELECT UPPER(SPLIT_PART(TRIM(d.sku), '-', 1)) AS base_sku,
                   MAX(d.product_name) AS product_name,
                   COUNT(DISTINCT o.order_id) AS order_cnt,
                   SUM(GREATEST(COALESCE(d.qty, 0), 0))::float AS total_qty,
                   SUM(CASE WHEN o.sale_date >= a.max_dt - INTERVAL '30 days' THEN GREATEST(COALESCE(d.qty, 0), 0) ELSE 0 END)::float AS recent_qty,
                   ROUND(SUM(GREATEST(COALESCE(d.price, 0) * COALESCE(d.qty, 0), 0))::numeric, 0) AS gross_vnd
            FROM ecom_order_details d
            INNER JOIN ecom_orders o ON o.order_id = d.order_id
            CROSS JOIN anchor a
            WHERE LOWER(COALESCE(o.status, '')) NOT IN ('cancelled', 'canceled', 'returned', 'failed')
              AND (
                  UPPER(TRIM(d.sku)) = ANY(:skus)
                  OR UPPER(SPLIT_PART(TRIM(d.sku), '-', 1)) = ANY(:skus)
                  OR d.product_name ILIKE ANY(:pats)
              )
            GROUP BY 1
            ORDER BY gross_vnd DESC
            LIMIT 25
            """,
            {"skus": brand_skus, "pats": brand_like_patterns},
        )
        if oms_online
        else None
    )

    oms_orders_task = (
        dbs.query_rows(
            "oms",
            """
            SELECT o.order_id, o.platform, o.shop_name, o.status,
                   TO_CHAR(o.sale_date, 'DD/MM/YYYY') AS sale_date,
                   d.sku, d.qty,
                   ROUND((COALESCE(d.price, 0) * COALESCE(d.qty, 0))::numeric, 0) AS line_gross_vnd
            FROM ecom_order_details d
            INNER JOIN ecom_orders o ON o.order_id = d.order_id
            WHERE LOWER(COALESCE(o.status, '')) NOT IN ('cancelled', 'canceled', 'returned', 'failed')
              AND (
                  UPPER(TRIM(d.sku)) = ANY(:skus)
                  OR UPPER(SPLIT_PART(TRIM(d.sku), '-', 1)) = ANY(:skus)
                  OR d.product_name ILIKE ANY(:pats)
              )
            ORDER BY o.sale_date DESC NULLS LAST
            LIMIT 15
            """,
            {"skus": brand_skus, "pats": brand_like_patterns},
        )
        if oms_online
        else None
    )

    # WMS stock for this brand's SKUs
    wms_stock_task = (
        dbs.query_rows(
            "wms",
            """
            SELECT COALESCE(s.company_id, 'PIC') AS company_id,
                   s.warehouse_code,
                   MAX(w.sale_channel) AS sale_channel,
                   UPPER(TRIM(s.sku_code)) AS sku_code,
                   COALESCE(MAX(p.product_name), MAX(s.product_name), UPPER(TRIM(s.sku_code))) AS product_name,
                   ROUND(SUM(GREATEST(COALESCE(s.qty, 0), 0))::numeric, 1) AS on_hand,
                   ROUND(SUM(GREATEST(COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS reserved,
                   ROUND(SUM(GREATEST(COALESCE(s.qty, 0) - COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS available,
                   MIN(s.expired_date::date) FILTER (WHERE s.expired_date < '2100-01-01'::timestamptz AND COALESCE(s.qty, 0) > 0) AS earliest_exp
            FROM stock s
            LEFT JOIN warehouse w
                   ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
            LEFT JOIN product p
                   ON p.company_id = s.company_id AND UPPER(TRIM(p.sku)) = UPPER(TRIM(s.sku_code))
            WHERE (
                UPPER(TRIM(s.sku_code)) = ANY(:skus)
                OR UPPER(TRIM(COALESCE(p.brand_id, ''))) = ANY(:brands)
            )
              AND (COALESCE(s.qty, 0) > 0 OR COALESCE(s.reserved_qty, 0) > 0)
            GROUP BY 1, 2, 4
            ORDER BY 4, available DESC
            """,
            {"skus": brand_skus, "brands": brand_codes},
        )
        if wms_online
        else None
    )

    task_map: dict[str, Any] = {
        "sfa_status": sfa_status_task,
        "sfa_recognized": sfa_recognized_task,
        "sfa_monthly": sfa_monthly_task,
        "sfa_sku": sfa_sku_task,
        "sfa_team": sfa_team_task,
        "sfa_orders": sfa_orders_list_task,
        "oms_totals": oms_totals_task,
        "oms_sku": oms_sku_task,
        "oms_orders": oms_orders_task,
        "wms_stock": wms_stock_task,
    }
    active_keys = [k for k, v in task_map.items() if v is not None]
    gathered = await asyncio.gather(*(task_map[k] for k in active_keys), return_exceptions=True)
    res_map: dict[str, list[dict[str, Any]]] = {}
    for k, val in zip(active_keys, gathered, strict=True):
        if isinstance(val, list):
            res_map[k] = val
        elif isinstance(val, BaseException):
            logger.warning("brand_drilldown_subquery_failed", key=k, error=str(val))
            res_map[k] = []

    sfa_by_status = res_map.get("sfa_status", [])
    sfa_recog_row = (res_map.get("sfa_recognized") or [{}])[0]
    sfa_monthly = res_map.get("sfa_monthly", [])
    sfa_skus = res_map.get("sfa_sku", [])
    sfa_teams = res_map.get("sfa_team", [])
    sfa_orders_raw = res_map.get("sfa_orders", [])
    oms_totals_row = (res_map.get("oms_totals") or [{}])[0]
    oms_skus = res_map.get("oms_sku", [])
    oms_orders_raw = res_map.get("oms_orders", [])
    wms_stock_raw = res_map.get("wms_stock", [])

    # Compute exact SFA brand totals
    active_statuses = [r for r in sfa_by_status if str(r.get("status") or "").upper() != "CANCELLED"]
    cancelled_row = next(
        (r for r in sfa_by_status if str(r.get("status") or "").upper() == "CANCELLED"),
        None,
    )
    sfa_active_orders = sum(int(_num(r.get("order_cnt"))) for r in active_statuses)
    sfa_cancelled_orders = int(_num(cancelled_row.get("order_cnt"))) if cancelled_row else 0
    sfa_paid_qty = sum(int(_num(r.get("paid_qty"))) for r in active_statuses)
    sfa_gift_qty = sum(int(_num(r.get("gift_qty"))) for r in active_statuses)
    sfa_total_outflow_qty = sum(int(_num(r.get("total_outflow_qty"))) for r in active_statuses)
    sfa_active_line_net_vnd = sum(round(_num(r.get("line_net_vnd"))) for r in active_statuses)
    sfa_cancelled_net_vnd = round(_num(cancelled_row.get("line_net_vnd"))) if cancelled_row else 0

    sfa_recognized_orders = int(_num(sfa_recog_row.get("recognized_orders")))
    sfa_recognized_net_vnd = round(_num(sfa_recog_row.get("recognized_net_revenue_vnd")))
    sfa_returned_vnd = round(_num(sfa_recog_row.get("returned_amount_vnd")))
    sfa_pipeline_unrecognized_vnd = max(0, sfa_active_line_net_vnd - sfa_recognized_net_vnd)

    # Compute exact OMS brand totals (never capped by sample LIMIT)
    oms_orders_cnt = int(_num(oms_totals_row.get("order_cnt"))) or len(
        {str(r.get("order_id")) for r in oms_orders_raw if r.get("order_id")}
    )
    oms_total_qty = int(_num(oms_totals_row.get("total_qty"))) or sum(int(_num(r.get("total_qty"))) for r in oms_skus)
    oms_gross_vnd = round(_num(oms_totals_row.get("gross_vnd"))) or sum(round(_num(r.get("gross_vnd"))) for r in oms_skus)

    # Compute SKU-level 360° stock + velocity + PO replenishment plan!
    sku_360 = compute_brand_po_plan(
        wms_products=wms_products,
        wms_stock_rows=wms_stock_raw,
        sfa_sku_rows=sfa_skus,
        oms_sku_rows=oms_skus,
        include_valuation=include_valuation,
    )
    active_sku_360 = [r for r in sku_360 if r.get("po_priority") != "INACTIVE_NO_STOCK"]
    if not q.wants_po_plan:
        # For sales/order queries, prioritize highest-revenue SKUs first while still exposing PO priority
        sku_for_snapshot = sorted(
            active_sku_360,
            key=lambda r: (
                -(r["sfa_active_net_vnd"] + r["oms_gross_vnd"]),
                -r["sfa_total_outflow_qty"],
                -r["sellable_available_qty"],
            ),
        )[:12]
    else:
        sku_for_snapshot = active_sku_360[:18]
    total_wms_sellable_avail = round(sum(r["sellable_available_qty"] for r in sku_360), 1)
    total_wms_reserved = round(sum(r["reserved_qty"] for r in sku_360), 1)
    total_wms_non_sellable = round(sum(r["non_sellable_qty"] for r in sku_360), 1)
    urgent_po_skus = [r["sku_code"] for r in sku_360 if r["po_priority"] in {"URGENT_REORDER", "REORDER_SOON"}]

    # Compact SFA orders rows so rich order lists fit cleanly inside snapshot token budget!
    compact_sfa_orders: list[dict[str, Any]] = []
    for o in sfa_orders_raw:
        st_code = str(o.get("status") or "").upper()
        compact_sfa_orders.append(
            {
                "id": str(o.get("order_id") or ""),
                "date": str(o.get("order_date") or ""),
                "st": _SFA_STATUS_VI.get(st_code, st_code),
                "recog": bool(o.get("is_recognized")),
                "cust": str(o.get("customer_name") or "")[:40],
                "team": str(o.get("sale_team_name") or ""),
                "paid_qty": int(_num(o.get("paid_qty"))),
                "gift_qty": int(_num(o.get("gift_qty"))),
                "brand_vnd": round(_num(o.get("brand_net_vnd"))),
                "order_vnd": round(_num(o.get("order_total_vnd"))),
                "skus": str(o.get("skus") or "")[:95],
            }
        )

    # Build top customers buying this brand on SFA
    cust_agg: dict[str, dict[str, Any]] = {}
    for o in sfa_orders_raw:
        if str(o.get("status") or "").upper() == "CANCELLED":
            continue
        cname = str(o.get("customer_name") or "Khách B2B").strip()
        slot = cust_agg.setdefault(
            cname,
            {"customer_name": cname, "orders": 0, "paid_qty": 0, "gift_qty": 0, "brand_net_vnd": 0},
        )
        slot["orders"] += 1
        slot["paid_qty"] += int(_num(o.get("paid_qty")))
        slot["gift_qty"] += int(_num(o.get("gift_qty")))
        slot["brand_net_vnd"] += round(_num(o.get("brand_net_vnd")))
    top_customers = sorted(cust_agg.values(), key=lambda x: (-x["brand_net_vnd"], -x["orders"]))[:10]

    payload: dict[str, Any] = {
        "database": "Dynamic Brand × SFA × OMS × WMS Drill-Down (Live Read-Only)",
        "mode": "brand_360_and_orders",
        "brand": brand_label,
        "matched_brand_codes": brand_codes,
        "accounting_note": (
            "Số liệu doanh số nhãn hàng trên SFA tách rõ: "
            "(1) Doanh thu thuần ghi nhận chính thức (sfa_recognized_net_revenue_vnd — từ sale_tracking_detail sau chiết khấu & hàng trả của chính nhãn hàng đó), "
            "(2) Tổng giá trị dòng hàng trên đơn không hủy (sfa_active_brand_line_net_vnd — gồm cả đơn đang giao/đã giao chưa chốt ghi nhận), "
            "(3) Tách riêng đơn đã hủy (cancelled), và (4) Tách rõ SL bán tính tiền (paid_qty) + SL hàng tặng KM (gift_qty) = Tổng xuất kho thực tế (total_outflow_qty) để tính kế hoạch nhập hàng PO không bị hụt."
        ),
        "brand_kpi_summary": {
            "sfa_active_orders": sfa_active_orders,
            "sfa_recognized_orders": sfa_recognized_orders,
            "sfa_cancelled_orders": sfa_cancelled_orders,
            "sfa_total_orders_incl_cancelled": sfa_active_orders + sfa_cancelled_orders,
            "sfa_recognized_net_revenue_vnd": sfa_recognized_net_vnd,
            "sfa_active_brand_line_net_vnd": sfa_active_line_net_vnd,
            "sfa_pipeline_unrecognized_vnd": sfa_pipeline_unrecognized_vnd,
            "sfa_brand_returned_vnd": sfa_returned_vnd,
            "sfa_cancelled_line_net_vnd": sfa_cancelled_net_vnd,
            "sfa_paid_qty": sfa_paid_qty,
            "sfa_gift_qty": sfa_gift_qty,
            "sfa_total_outflow_qty": sfa_total_outflow_qty,
            "oms_active_orders": oms_orders_cnt,
            "oms_total_qty": oms_total_qty,
            "oms_gross_revenue_vnd": oms_gross_vnd,
            "combined_active_sales_vnd": sfa_active_line_net_vnd + oms_gross_vnd,
            "wms_sku_count": len(sku_360),
            "wms_sellable_available_qty": total_wms_sellable_avail,
            "wms_reserved_qty": total_wms_reserved,
            "wms_non_sellable_qty": total_wms_non_sellable,
            "urgent_po_skus": urgent_po_skus,
        },
        "sfa_by_status": [
            {
                "status": str(r.get("status") or ""),
                "status_vi": _SFA_STATUS_VI.get(str(r.get("status") or "").upper(), str(r.get("status") or "")),
                "orders": int(_num(r.get("order_cnt"))),
                "recognized_orders": int(_num(r.get("recognized_order_cnt"))),
                "paid_qty": int(_num(r.get("paid_qty"))),
                "gift_qty": int(_num(r.get("gift_qty"))),
                "brand_net_vnd": round(_num(r.get("line_net_vnd"))),
            }
            for r in sfa_by_status
        ],
        "sfa_monthly_breakdown": [
            {
                "month": str(r.get("month") or ""),
                "active_orders": int(_num(r.get("active_orders"))),
                "paid_qty": int(_num(r.get("paid_qty"))),
                "gift_qty": int(_num(r.get("gift_qty"))),
                "total_outflow_qty": int(_num(r.get("total_outflow_qty"))),
                "active_line_net_vnd": round(_num(r.get("active_line_net_vnd"))),
                "recognized_line_net_vnd": round(_num(r.get("recognized_line_net_vnd"))),
            }
            for r in sfa_monthly
        ],
        "sku_inventory_velocity_and_po_plan": sku_for_snapshot,
        "_export_all_skus": active_sku_360 or sku_360,
        "sfa_by_team": [
            {
                "sale_team_name": str(r.get("sale_team_name") or ""),
                "active_orders": int(_num(r.get("active_orders"))),
                "paid_qty": int(_num(r.get("paid_qty"))),
                "gift_qty": int(_num(r.get("gift_qty"))),
                "active_net_vnd": round(_num(r.get("active_net_vnd"))),
            }
            for r in sfa_teams[:8]
        ],
        "top_sfa_customers": top_customers[:8],
    }

    if oms_orders_raw:
        payload["oms_orders_sample"] = [
            {
                "order_id": str(r.get("order_id") or ""),
                "platform": str(r.get("platform") or ""),
                "shop": str(r.get("shop_name") or ""),
                "date": str(r.get("sale_date") or ""),
                "status": str(r.get("status") or ""),
                "sku": str(r.get("sku") or ""),
                "qty": int(_num(r.get("qty"))),
                "gross_vnd": round(_num(r.get("line_gross_vnd"))),
            }
            for r in oms_orders_raw[:10]
        ]

    # Place SFA order list cleanly sized to fit inside the 22K single-tool snapshot cap without mid-JSON truncation!
    if compact_sfa_orders:
        limit_orders = 30 if q.wants_order_list else 10
        true_matching_orders = (
            sfa_active_orders + sfa_cancelled_orders
            if (q.include_cancelled or q.status_filter == "CANCELLED")
            else sfa_active_orders
        )
        payload["sfa_orders_list_meta"] = {
            "total_matching_orders": max(true_matching_orders, len(compact_sfa_orders)),
            "shown_in_snapshot": min(len(compact_sfa_orders), limit_orders),
            "excel_export_orders": len(compact_sfa_orders),
            "includes_cancelled": bool(q.include_cancelled or q.status_filter == "CANCELLED"),
            "note": (
                f"Đang hiển thị {min(len(compact_sfa_orders), limit_orders)}/{max(true_matching_orders, len(compact_sfa_orders))} đơn mới nhất trong snapshot; "
                f"file Excel đính kèm chứa đầy đủ {len(compact_sfa_orders)} đơn."
            ),
        }
        payload["sfa_orders_list"] = compact_sfa_orders[:limit_orders]
        # Store full unfiltered list under a private key used by analytics_cards Excel export (stripped from LLM prompt)
        payload["_export_all_sfa_orders"] = compact_sfa_orders

    summary = (
        f"Nhãn hàng {brand_label}: {sfa_active_orders} đơn SFA hiệu lực "
        f"({_fmt_vi_int(sfa_recognized_net_vnd)} ₫ ghi nhận / {_fmt_vi_int(sfa_active_line_net_vnd)} ₫ giá trị đơn bán, "
        f"{_fmt_vi_int(sfa_paid_qty)} bán + {_fmt_vi_int(sfa_gift_qty)} tặng), {oms_orders_cnt} đơn OMS, "
        f"{_fmt_vi_int(total_wms_sellable_avail)} đv tồn khả dụng WMS"
    )
    return payload, summary


async def _run_general_sfa_brands_and_orders(
    dbs: ExternalDbRegistry,
    q: BrandOrderDrilldownQuery,
) -> tuple[dict[str, Any], str]:
    """Brand leaderboard + filtered SFA orders list when no single brand is named."""
    if not dbs.is_configured("sfa"):
        raise ExternalDbUnavailableError("SFA database is not configured")

    extra_where: list[str] = []
    params: dict[str, Any] = {}
    if q.month_filter:
        extra_where.append(
            "TO_CHAR(o.\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :mo"
        )
        params["mo"] = q.month_filter
    if q.company_filter:
        extra_where.append("UPPER(o.company_id) = :co")
        params["co"] = q.company_filter
    if q.is_long_chau_only:
        extra_where.append("o.is_long_chau IS TRUE")
    if q.status_filter:
        extra_where.append("UPPER(o.status) = :st")
        params["st"] = q.status_filter
    where_sql = (" AND " + " AND ".join(extra_where)) if extra_where else ""
    active_cond = "" if (q.include_cancelled or q.status_filter == "CANCELLED") else "AND o.status <> 'CANCELLED'"

    leaderboard_task = dbs.query_rows(
        "sfa",
        f"""
        SELECT COALESCE(NULLIF(TRIM(od.product_snapshot->>'brandId'), ''), 'KHÁC') AS brand_id,
               COUNT(DISTINCT o.order_id) AS active_orders,
               SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
               SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
               ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS active_net_vnd,
               ROUND(SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE AND st.tracking_status = 'REVENUE_RECOGNIZED' THEN COALESCE(od.line_net_amount, 0) ELSE 0 END)::numeric, 0) AS recognized_net_vnd
        FROM order_detail od
        INNER JOIN "order" o ON o.order_id = od.order_id
        LEFT JOIN sale_tracking st ON st.order_id = o.order_id
        WHERE o.status <> 'CANCELLED' {where_sql}
        GROUP BY 1
        ORDER BY active_net_vnd DESC NULLS LAST
        LIMIT 25
        """,
        params,
    )

    orders_task = dbs.query_rows(
        "sfa",
        f"""
        SELECT o.order_id, o.company_id, o.status,
               (st.tracking_status = 'REVENUE_RECOGNIZED') AS is_recognized,
               TO_CHAR(o."createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'DD/MM/YYYY') AS order_date,
               COALESCE(o.customer_snapshot->>'customerName', o.shipping_snapshot->>'recipientName', 'Khách B2B') AS customer_name,
               COALESCE(stm.sale_team_name, '') AS sale_team_name,
               ROUND(COALESCE(o.total_amount, 0)::numeric, 0) AS order_total_vnd,
               STRING_AGG(DISTINCT COALESCE(od.product_snapshot->>'brandId', ''), ', ') AS brands
        FROM "order" o
        LEFT JOIN order_detail od ON od.order_id = o.order_id
        LEFT JOIN sale_tracking st ON st.order_id = o.order_id
        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
        LEFT JOIN sale_team stm ON stm.sale_team_id = wt.sale_team_id
        WHERE 1=1 {active_cond} {where_sql}
        GROUP BY o.order_id, o.company_id, o.status, st.tracking_status, o."createdAt",
                 o.customer_snapshot, o.shipping_snapshot, stm.sale_team_name, o.total_amount
        ORDER BY o."createdAt" DESC
        LIMIT 30
        """,
        params,
    )

    leaderboard, orders = await asyncio.gather(leaderboard_task, orders_task)
    payload = {
        "database": "Dynamic SFA Brand Leaderboard & Order Listing (Live Read-Only)",
        "mode": "sfa_brands_and_orders",
        "filters": {
            k: v
            for k, v in {
                "month": q.month_filter,
                "company": q.company_filter,
                "status": q.status_filter,
                "long_chau_only": q.is_long_chau_only or None,
            }.items()
            if v
        },
        "sfa_brand_leaderboard": [
            {
                "brand": str(r.get("brand_id") or ""),
                "active_orders": int(_num(r.get("active_orders"))),
                "paid_qty": int(_num(r.get("paid_qty"))),
                "gift_qty": int(_num(r.get("gift_qty"))),
                "active_net_vnd": round(_num(r.get("active_net_vnd"))),
                "recognized_net_vnd": round(_num(r.get("recognized_net_vnd"))),
            }
            for r in leaderboard
        ],
        "sfa_orders_list": [
            {
                "id": str(r.get("order_id") or ""),
                "date": str(r.get("order_date") or ""),
                "st": _SFA_STATUS_VI.get(str(r.get("status") or "").upper(), str(r.get("status") or "")),
                "recog": bool(r.get("is_recognized")),
                "cust": str(r.get("customer_name") or "")[:44],
                "team": str(r.get("sale_team_name") or ""),
                "order_vnd": round(_num(r.get("order_total_vnd"))),
                "brands": str(r.get("brands") or "")[:80],
            }
            for r in orders
        ],
    }
    summary = f"Top {len(leaderboard)} nhãn hàng SFA & {len(orders)} đơn hàng SFA gần nhất"
    return payload, summary


async def run_brand_and_sfa_orders_drilldown(
    dbs: ExternalDbRegistry,
    *,
    focus_query: str | None = None,
    effective_role: CanonicalRole = "sales",
) -> tuple[dict[str, Any], str]:
    """Entry point for `brand_and_sfa_orders` enterprise tool."""
    live_brands = await _refresh_live_brand_catalog(dbs)
    q = extract_brand_order_query(focus_query, extra_brands=live_brands)
    if q.brand_codes:
        return await _run_brand_deep_dive(dbs, q, effective_role=effective_role)
    return await _run_general_sfa_brands_and_orders(dbs, q)
