"""Cross-database SFA × WMS Shipping Carrier & Delivery Tracking Engine (Read-Only).

Bridges Picare SFA (`"order"`, `payment`, `working_team`, `sale_team`) with Picare WMS
(`shipping_order`, `shipping_delivery_session`, `shipping_tracking_event`, `shipping_package`)
and Picare Core (`users`) to answer any question about shipping carriers, tracking codes,
delivery methods, self-delivery drivers, coach delivery, fees, and delivery status for SFA B2B orders.

Handles all real Picare linkage patterns:
1. Direct `wms.shipping_order.source_order_id = sfa."order".order_id` (`SF-*`, `LC-*`, `LCO-*`)
2. Clustered SFA orders (`order.cluster_id`, e.g. `SF-PIC-CL0051`) where sibling orders share one
   WMS `shipping_order` created under the cluster leader's `order_id` and linked via
   `order.shipping_snapshot->'wmsShipments'[i]->>'shippingOrderId'`
3. Reverse lookup by carrier `tracking_code` / `provider_order_code` or standalone `DELI-*` ID
4. Pre-shipment / unshipped SFA orders (reads `shipping_snapshot->>'carrierCode'` & explains why
   no WMS shipment exists yet: `WAITING_FINANCE`, `WAITING_ADMIN`, `APPROVED`, `INDEPENDENT_SALE`, etc.)
5. Aggregate SFA × WMS carrier analytics (by carrier, company, month, status, driver, problem shipments)
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.external_dbs import ExternalDbRegistry, ExternalDbUnavailableError
from app.core.telemetry import get_logger
from app.services.tools.supply_chain_bridge import COMPANY_DISPLAY_NAMES, normalize_company_id

logger = get_logger("core_ai.tools.sfa_wms_shipping")

_VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# Canonical order & shipment code matchers grounded in live SFA + WMS databases
SFA_ORDER_CODE_RE = re.compile(
    r"\b((?:SF|LC|LCO)-[A-Z0-9]{2,6}-\d{6}-\d{4,6})\b",
    re.IGNORECASE,
)
SFA_CLUSTER_CODE_RE = re.compile(
    r"\b((?:SF|LC|LCO)-[A-Z0-9]{2,6}-CL\d{3,6})\b",
    re.IGNORECASE,
)
WMS_DELI_CODE_RE = re.compile(
    r"\b(DELI-[A-Z0-9]{2,6}-\d{6}-\d{3,6})\b",
    re.IGNORECASE,
)
# Carrier tracking codes (e.g. Viettel Post 10-15 digits like 159471947824; excludes VN 10-digit phones starting with 0)
CARRIER_TRACKING_CODE_RE = re.compile(r"\b([1-9]\d{9,14})\b")
VN_PHONE_RE = re.compile(r"\b(0\d{8,10})\b")
_MONTH_RE = re.compile(r"(?:thang|tháng|\bt)\s*0?(\d{1,2})(?:\s*[/\-]\s*(20\d{2}))?", re.IGNORECASE)
_ISO_MONTH_RE = re.compile(r"(20\d{2})-(0[1-9]|1[0-2])")
_VN_DATE_RE = re.compile(r"\b(0?[1-9]|[12]\d|3[01])[/\-.](0?[1-9]|1[0-2])[/\-.](20\d{2})\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")

CARRIER_DISPLAY_VI: dict[str, str] = {
    "VIETTEL_POST": "Viettel Post",
    "247_EXPRESS": "247 Express",
    "SELF_DELIVERY": "Tự giao (Xe nội bộ Picare)",
    "COACH_DELIVERY": "Giao chành xe",
}

DELIVERY_METHOD_VI: dict[str, str] = {
    "THIRD_PARTY": "Đơn vị vận chuyển bên thứ 3",
    "SELF_DELIVERY": "Tự giao nội bộ",
    "COACH_DELIVERY": "Gửi chành xe",
}

SHIPPING_STATUS_VI: dict[str, str] = {
    "DRAFT": "Bản nháp vận đơn",
    "CREATE_FAILED": "Tạo vận đơn lỗi",
    "CREATED": "Đã tạo vận đơn (chờ lấy/giao)",
    "PICKING_UP": "Đang đến lấy hàng",
    "PICKED_UP": "Đã lấy hàng",
    "IN_TRANSIT": "Đang vận chuyển",
    "DELIVERED": "Đã giao thành công",
    "DELIVERY_FAILED": "Giao hàng thất bại",
    "RETURNING": "Đang chuyển hoàn",
    "RETURNED": "Đã hoàn hàng",
    "CANCELLED": "Đã hủy vận đơn",
}

PAYMENT_COLLECTION_MODE_VI: dict[str, str] = {
    "DO_NOT_COLLECT": "Không thu hộ",
    "COLLECT_COD": "Thu hộ tiền hàng (COD)",
    "COLLECT_SHIPPING": "Thu hộ phí vận chuyển",
    "COLLECT_SHIPPING_AND_COD": "Thu hộ tiền hàng + phí vận chuyển",
}

SFA_ORDER_STATUS_VI: dict[str, str] = {
    "PENDING": "Chờ xử lý",
    "SYNC_PENDING": "Chờ đồng bộ",
    "WAITING_FINANCE": "Chờ duyệt tài chính",
    "WAITING_ADMIN": "Chờ duyệt quản trị",
    "APPROVED": "Đã duyệt (chờ kho xuất/tạo vận đơn)",
    "SHIPPING": "Đang giao hàng",
    "SHIPPED": "Đã giao hàng",
    "COMPLETED": "Hoàn thành",
    "INDEPENDENT_SALE": "Bán hàng độc lập (không qua luồng giao vận WMS)",
    "RETURN_PROCESSING": "Đang xử lý trả hàng",
    "RETURN_COMPLETED": "Đã hoàn tất trả hàng",
    "CANCEL_PENDING": "Chờ hủy",
    "CANCELLED": "Đã hủy",
}

SFA_SHIPPING_CUES: tuple[str, ...] = (
    "đơn vị vận chuyển",
    "don vi van chuyen",
    "nhà vận chuyển",
    "nha van chuyen",
    "đvvc",
    "dvvc",
    "vận chuyển",
    "van chuyen",
    "vận đơn",
    "van don",
    "mã vận đơn",
    "ma van don",
    "giao vận",
    "giao van",
    "giao hàng",
    "giao hang",
    "bên vận chuyển",
    "ben van chuyen",
    "hãng vận chuyển",
    "hang van chuyen",
    "viettel post",
    "viettelpost",
    "viettel_post",
    "247 express",
    "247express",
    "247_express",
    "chành xe",
    "chanh xe",
    "coach_delivery",
    "tự giao",
    "tu giao",
    "self_delivery",
    "xe nhà",
    "xe nha",
    "xe nội bộ",
    "xe noi bo",
    "tài xế",
    "tai xe",
    "shipper",
    "giao bằng gì",
    "giao bang gi",
    "đi đơn vị nào",
    "di don vi nao",
    "đi hãng nào",
    "di hang nao",
    "giao qua đâu",
    "giao qua dau",
    "ai giao",
    "người giao",
    "nguoi giao",
    "phí ship",
    "phi ship",
    "phí vận chuyển",
    "phi van chuyen",
    "cước vận chuyển",
    "cuoc van chuyen",
    "tracking",
    "hành trình giao",
    "hanh trinh giao",
    "giao tới đâu",
    "giao toi dau",
    "giao đến đâu",
    "giao den dau",
    "giao thất bại",
    "giao that bai",
    "chuyển hoàn",
    "chuyen hoan",
    "shipping",
    "in transit",
    "in_transit",
    "trạng thái giao",
    "trang thai giao",
    "treo giao",
    "đang giao",
    "dang giao",
    "chưa giao",
    "chua giao",
    "chờ giao",
    "cho giao",
    "quá hạn giao",
    "qua han giao",
    "tồn đọng giao",
    "ton dong giao",
    "chưa giao xong",
    "chua giao xong",
)


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", str(raw)).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def format_carrier_label(carrier_code: Any, delivery_method: Any = None) -> str:
    code = str(carrier_code or delivery_method or "").strip().upper()
    if not code:
        return "Chưa xác định"
    return CARRIER_DISPLAY_VI.get(code, code)


def format_delivery_method(method: Any) -> str:
    m = str(method or "").strip().upper()
    if not m:
        return ""
    return DELIVERY_METHOD_VI.get(m, m)


def format_shipping_status(status: Any) -> str:
    st = str(status or "").strip().upper()
    if not st:
        return "Chưa cập nhật"
    return SHIPPING_STATUS_VI.get(st, st)


def _parse_sort_iso(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, datetime):
        return raw.astimezone(_VN_TZ).isoformat() if raw.tzinfo else raw.isoformat()
    txt = str(raw).strip()
    if not txt:
        return ""
    # Handle already-formatted DD/MM/YYYY HH:MM
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}):(\d{2}))?", txt)
    if m:
        hh = m.group(4) or "00"
        mm = m.group(5) or "00"
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}T{hh}:{mm}:00"
    try:
        parsed = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        return parsed.astimezone(_VN_TZ).isoformat() if parsed.tzinfo else parsed.isoformat()
    except ValueError:
        return txt


def _format_vn_datetime(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw.astimezone(_VN_TZ) if raw.tzinfo else raw
        return dt.strftime("%d/%m/%Y %H:%M")
    txt = str(raw).strip()
    if not txt:
        return None
    try:
        parsed = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        dt = parsed.astimezone(_VN_TZ) if parsed.tzinfo else parsed
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return txt[:16]


def _num(val: Any) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _format_address_from_wms_snapshot(addr: Any) -> str:
    if not isinstance(addr, dict):
        return ""
    parts: list[str] = []
    line = str(addr.get("addressLine") or "").strip()
    if line:
        parts.append(line)
    for key in ("ward", "district", "province"):
        node = addr.get(key)
        name = str(node.get("name") or "").strip() if isinstance(node, dict) else ""
        if name and name.lower() not in line.lower():
            parts.append(name)
    return ", ".join(parts)


def _format_address_from_sfa_snapshot(snap: Any) -> str:
    if not isinstance(snap, dict):
        return ""
    parts: list[str] = []
    line = str(snap.get("fullAddress") or "").strip()
    if line:
        parts.append(line)
    for key in ("wardName", "districtName", "provinceName"):
        val = str(snap.get(key) or "").strip()
        if val and val.lower() not in line.lower():
            parts.append(val)
    return ", ".join(parts)


def has_sfa_shipping_code(text: str) -> bool:
    return bool(
        SFA_ORDER_CODE_RE.search(text)
        or SFA_CLUSTER_CODE_RE.search(text)
        or WMS_DELI_CODE_RE.search(text)
    )


def has_shipping_carrier_cue(text_lower: str) -> bool:
    return any(cue in text_lower for cue in SFA_SHIPPING_CUES)


@dataclass(frozen=True)
class SfaShippingQuery:
    order_codes: tuple[str, ...] = ()
    cluster_codes: tuple[str, ...] = ()
    deli_codes: tuple[str, ...] = ()
    tracking_codes: tuple[str, ...] = ()
    phone_numbers: tuple[str, ...] = ()
    carrier_filter: str | None = None  # VIETTEL_POST | 247_EXPRESS | SELF_DELIVERY | COACH_DELIVERY
    status_filter: str | None = None  # IN_TRANSIT | DELIVERED | CREATED | PROBLEM | UNSHIPPED | CANCELLED
    company_filter: str | None = None  # PIC | TH | DMC
    month_filter: str | None = None  # YYYY-MM
    from_date: str | None = None  # YYYY-MM-DD (inclusive)
    cutoff_until_date: str | None = None  # YYYY-MM-DD
    cutoff_inclusive: bool = True
    is_stuck_audit: bool = False
    driver_filter: str | None = None
    customer_search: str | None = None
    is_long_chau_only: bool = False

    @property
    def is_targeted_lookup(self) -> bool:
        return bool(
            self.order_codes
            or self.cluster_codes
            or self.deli_codes
            or self.tracking_codes
            or self.phone_numbers
            or self.customer_search
        )


def _extract_customer_phrase(raw_text: str) -> str | None:
    """Extract customer/pharmacy/clinic/person name when user asks about a specific customer's SFA order."""
    patterns = (
        r"(?:nhà thuốc|nha thuoc|phòng khám|phong kham|bệnh viện|benh vien|công ty|cong ty|hộ kinh doanh|ho kinh doanh|khách hàng|khach hang|khách|khach|bác sĩ|bac si|\bbs\.?)\s+([A-Za-zÀ-ỹ0-9][A-Za-zÀ-ỹ0-9\s.&-]{1,42})",
        r"(?:đơn(?:\s+hàng)?\s+(?:sfa\s+)?của|don(?:\s+hang)?\s+(?:sfa\s+)?cua)\s+([A-Za-zÀ-ỹ0-9][A-Za-zÀ-ỹ0-9\s.&-]{1,42})",
    )
    stop_tail = re.compile(
        r"\b(?:đi|di|giao|vận\s*chuyển|van\s*chuyen|đơn\s*vị|don\s*vi|nhà\s*vận|nha\s*van|"
        r"mã\s*vận|ma\s*van|bằng|bang|qua|từ|tu|trên|tren|trong|tháng|thang|hôm|hom|gần|gan|"
        r"mới|moi|hiện|hien|đang|dang|như|nhu|nào|nao|không|khong|chưa|chua|có|co|bao|ở|o|sfa|wms|b2b)\b.*$",
        re.IGNORECASE,
    )
    generic_skip = {
        "sfa",
        "wms",
        "b2b",
        "pic",
        "th",
        "dmc",
        "picare",
        "picare viet nam",
        "trung hanh",
        "dermacoon",
        "cong ty",
        "minh",
        "ben minh",
        "nha thuoc",
        "phong kham",
        "khach hang",
        "khach",
        "long chau",
    }
    for pat in patterns:
        m = re.search(pat, raw_text, flags=re.IGNORECASE)
        if not m:
            continue
        candidate = stop_tail.sub("", m.group(1)).strip(" ,.?:;\"'()-")
        folded = _fold_vn(candidate)
        if len(folded) < 2 or folded in generic_skip:
            continue
        # Ignore if it's actually a team name ("chi cuc", "team ...")
        if folded.startswith("team ") or folded in {"chi cuc", "chi diem", "chi thuy", "chi hang"}:
            continue
        return candidate
    return None


def extract_sfa_shipping_query(focus_query: str | None) -> SfaShippingQuery:
    raw = (focus_query or "").strip()
    if not raw:
        return SfaShippingQuery()

    folded = _fold_vn(raw)
    order_codes = tuple(dict.fromkeys(m.upper() for m in SFA_ORDER_CODE_RE.findall(raw)))
    cluster_codes = tuple(dict.fromkeys(m.upper() for m in SFA_CLUSTER_CODE_RE.findall(raw)))
    deli_codes = tuple(dict.fromkeys(m.upper() for m in WMS_DELI_CODE_RE.findall(raw)))

    # Exclude digits embedded inside already-matched order codes
    cleaned_for_digits = SFA_ORDER_CODE_RE.sub(" ", raw)
    cleaned_for_digits = SFA_CLUSTER_CODE_RE.sub(" ", cleaned_for_digits)
    cleaned_for_digits = WMS_DELI_CODE_RE.sub(" ", cleaned_for_digits)
    phone_numbers = tuple(dict.fromkeys(VN_PHONE_RE.findall(cleaned_for_digits)))
    tracking_codes = tuple(
        dict.fromkeys(
            tok
            for tok in CARRIER_TRACKING_CODE_RE.findall(cleaned_for_digits)
            if tok not in phone_numbers
        )
    )

    carrier_filter: str | None = None
    carrier_hits: list[str] = []
    if any(k in folded for k in ("viettel post", "viettelpost", "viettel_post", "viettel")):
        carrier_hits.append("VIETTEL_POST")
    if any(k in folded for k in ("247 express", "247express", "247_express", "buu chinh 247", "hang 247", "qua 247", "di 247")):
        carrier_hits.append("247_EXPRESS")
    if any(k in folded for k in ("tu giao", "self_delivery", "xe nha", "xe noi bo", "giao noi bo")):
        carrier_hits.append("SELF_DELIVERY")
    if any(k in folded for k in ("chanh xe", "coach_delivery", "xe khach")):
        carrier_hits.append("COACH_DELIVERY")
    # Only apply single-carrier filter when user asks about ONE specific carrier (not comparing 2+ carriers)
    if len(carrier_hits) == 1:
        carrier_filter = carrier_hits[0]

    status_filter: str | None = None
    if any(k in folded for k in ("giao that bai", "that bai", "chuyen hoan", "hoan hang", "bi hoan", "delivery_failed", "returned", "returning", "loi tao van don")):
        status_filter = "PROBLEM"
    elif any(k in folded for k in ("chua tao van don", "chua co van don", "chua giao van", "chua xuat van don")):
        status_filter = "UNSHIPPED"
    elif any(
        k in folded
        for k in (
            "dang giao",
            "dang van chuyen",
            "in_transit",
            "in transit",
            "dang di phat",
            "shipping",
            "treo trang thai giao",
            "treo giao",
            "chua giao xong",
            "qua han giao",
        )
    ):
        status_filter = "IN_TRANSIT"
    elif any(k in folded for k in ("cho lay", "moi tao", "chua lay hang", "picking_up")):
        status_filter = "CREATED"
    elif any(k in folded for k in ("da giao thanh cong", "delivered")):
        status_filter = "DELIVERED"
    elif any(k in folded for k in ("da huy van don", "huy van don")):
        status_filter = "CANCELLED"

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

    # Extract explicit calendar dates (DD/MM/YYYY or YYYY-MM-DD) for cutoff / range audits
    found_dates: list[str] = []
    for m_vn_d in _VN_DATE_RE.finditer(raw):
        dd, mm, yyyy = int(m_vn_d.group(1)), int(m_vn_d.group(2)), int(m_vn_d.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            iso_d = f"{yyyy:04d}-{mm:02d}-{dd:02d}"
            if iso_d not in found_dates:
                found_dates.append(iso_d)
    for m_iso_d in _ISO_DATE_RE.finditer(raw):
        iso_d = f"{m_iso_d.group(1)}-{m_iso_d.group(2)}-{m_iso_d.group(3)}"
        if iso_d not in found_dates:
            found_dates.append(iso_d)

    from_date: str | None = None
    cutoff_until_date: str | None = None
    cutoff_inclusive = True
    if len(found_dates) >= 2:
        sorted_d = sorted(found_dates[:2])
        from_date, cutoff_until_date = sorted_d[0], sorted_d[1]
    elif len(found_dates) == 1:
        single_d = found_dates[0]
        asks_until = any(
            k in folded
            for k in (
                "toi ngay",
                "den ngay",
                "tinh toi",
                "tinh den",
                "luy ke",
                "tu truoc",
                "tro ve truoc",
                "truoc ngay",
                "truoc ",
                "<= ",
                "het ngay",
            )
        )
        asks_since = any(k in folded for k in ("tu ngay", "sau ngay", "ke tu")) and not asks_until
        if asks_since:
            from_date = single_d
        else:
            cutoff_until_date = single_d
            # "từ đầu năm đến DD/MM/YYYY" -> set YTD start date from the cutoff year
            if any(k in folded for k in ("tu dau nam", "dau nam nay", "dau nam den", "dau nam toi")):
                from_date = f"{single_d[:4]}-01-01"
            # Pure "trước ngày DD/MM/YYYY" without "tới/đến/lũy kế/trở về trước" -> strict <
            if (
                any(k in folded for k in ("truoc ngay", "truoc "))
                and not any(
                    k in folded
                    for k in ("toi", "den", "luy ke", "tro ve truoc", "tinh den", "tinh toi", "het ngay")
                )
            ):
                cutoff_inclusive = False
    elif any(k in folded for k in ("tu dau nam", "dau nam nay")):
        from_date = f"{datetime.now(_VN_TZ).year:04d}-01-01"

    # Only extract month_filter when NOT already parsed as a specific full date
    raw_without_dates = _ISO_DATE_RE.sub(" ", _VN_DATE_RE.sub(" ", raw))
    folded_without_dates = _fold_vn(raw_without_dates)
    month_filter: str | None = None
    if not cutoff_until_date and not from_date:
        m_iso = _ISO_MONTH_RE.search(raw_without_dates)
        if m_iso:
            month_filter = f"{m_iso.group(1)}-{m_iso.group(2)}"
        else:
            m_vn = _MONTH_RE.search(folded_without_dates)
            if m_vn:
                m_num = int(m_vn.group(1))
                if 1 <= m_num <= 12:
                    year = m_vn.group(2) or "2026"
                    month_filter = f"{year}-{m_num:02d}"

    is_stuck_audit = any(
        k in folded
        for k in (
            "treo",
            "ton dong",
            "qua han",
            "lau chua giao",
            "chua hoan tat giao",
            "chua giao xong",
            "chua dong bo",
            "lech trang thai",
            "doi soat giao",
            "luy ke",
        )
    ) or (
        status_filter == "IN_TRANSIT"
        and (
            cutoff_until_date is not None
            or from_date is not None
            or any(
                k in folded
                for k in (
                    "shipping",
                    "in transit",
                    "in_transit",
                    "danh sach",
                    "liet ke",
                    "loc ",
                )
            )
        )
    )

    driver_filter: str | None = None
    for driver_cue, canonical in (
        ("dao van nam", "Đào Văn Nam"),
        ("van nam", "Đào Văn Nam"),
        ("manh tuong", "Mạnh Tường"),
        ("viet anh", "Việt Anh"),
    ):
        if driver_cue in folded:
            driver_filter = canonical
            break

    is_long_chau_only = "long chau" in folded and not order_codes

    customer_search = None
    if not order_codes and not cluster_codes and not deli_codes and not tracking_codes:
        customer_search = _extract_customer_phrase(raw)

    return SfaShippingQuery(
        order_codes=order_codes,
        cluster_codes=cluster_codes,
        deli_codes=deli_codes,
        tracking_codes=tracking_codes,
        phone_numbers=phone_numbers,
        carrier_filter=carrier_filter,
        status_filter=status_filter,
        company_filter=company_filter,
        month_filter=month_filter,
        from_date=from_date,
        cutoff_until_date=cutoff_until_date,
        cutoff_inclusive=cutoff_inclusive,
        is_stuck_audit=is_stuck_audit,
        driver_filter=driver_filter,
        customer_search=customer_search,
        is_long_chau_only=is_long_chau_only,
    )


def resolve_sfa_shipping_focus_bucket(focus_query: str | None) -> str:
    """Deterministic SWR cache key bucket so specific order/tracking/customer lookups never collide."""
    q = extract_sfa_shipping_query(focus_query)
    parts: list[str] = []
    if q.order_codes:
        parts.append("ord:" + ",".join(q.order_codes[:3]))
    if q.cluster_codes:
        parts.append("cls:" + ",".join(q.cluster_codes[:2]))
    if q.deli_codes:
        parts.append("deli:" + ",".join(q.deli_codes[:2]))
    if q.tracking_codes:
        parts.append("trk:" + ",".join(q.tracking_codes[:2]))
    if q.phone_numbers:
        parts.append("tel:" + ",".join(q.phone_numbers[:2]))
    if q.carrier_filter:
        parts.append("car:" + q.carrier_filter)
    if q.status_filter:
        parts.append("st:" + q.status_filter)
    if q.company_filter:
        parts.append("co:" + q.company_filter)
    if q.month_filter:
        parts.append("mo:" + q.month_filter)
    if q.from_date:
        parts.append("from:" + q.from_date)
    if q.cutoff_until_date:
        parts.append(("until:" if q.cutoff_inclusive else "before:") + q.cutoff_until_date)
    if q.is_stuck_audit:
        parts.append("stuck:1")
    if q.driver_filter:
        parts.append("drv:" + _fold_vn(q.driver_filter).replace(" ", "_"))
    if q.is_long_chau_only:
        parts.append("lc:1")
    if q.customer_search:
        parts.append("cus:" + _fold_vn(q.customer_search).replace(" ", "_")[:30])
    return "ship:" + ("|".join(parts) if parts else "overview")


def _extract_snapshot_wms_shipment_ids(shipping_snapshot: Any) -> list[str]:
    if not isinstance(shipping_snapshot, dict):
        return []
    items = shipping_snapshot.get("wmsShipments")
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, dict) and item.get("shippingOrderId"):
            sid = str(item["shippingOrderId"]).strip()
            if sid and sid not in out:
                out.append(sid)
    return out


def _explain_missing_wms_shipment(order_status: str, shipping_snapshot: Any) -> str:
    st = str(order_status or "").upper()
    planned = (
        str(shipping_snapshot.get("carrierCode") or "").strip().upper()
        if isinstance(shipping_snapshot, dict)
        else ""
    )
    planned_txt = (
        f" (trên snapshot SFA đã chọn dự kiến: {format_carrier_label(planned)})" if planned else ""
    )
    if st == "INDEPENDENT_SALE":
        return (
            "Đơn thuộc luồng bán hàng độc lập (INDEPENDENT_SALE), không đi qua quy trình "
            "tạo vận đơn trên WMS."
        )
    if st == "CANCELLED":
        return f"Đơn SFA đã hủy và chưa phát sinh vận đơn WMS{planned_txt}."
    if st in {"PENDING", "SYNC_PENDING", "WAITING_FINANCE", "WAITING_ADMIN"}:
        return (
            f"Đơn SFA đang ở trạng thái {SFA_ORDER_STATUS_VI.get(st, st)}, chưa duyệt xuất kho "
            f"nên chưa tạo vận đơn trên WMS{planned_txt}."
        )
    if st == "APPROVED":
        return (
            f"Đơn SFA đã được duyệt (APPROVED) nhưng kho chưa tạo vận đơn trên WMS{planned_txt}."
        )
    return f"Chưa tìm thấy bản ghi vận đơn tương ứng trong WMS cho đơn này{planned_txt}."


def _select_primary_shipment(shipments: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not shipments:
        return None
    active = [s for s in shipments if str(s.get("status") or "").upper() != "CANCELLED"]
    pool = active if active else shipments
    return sorted(
        pool,
        key=lambda s: (
            int(s.get("shipment_no") or 0),
            str(s.get("created_at") or ""),
            int(s.get("id") or 0),
        ),
        reverse=True,
    )[0]


def merge_order_and_wms_shipments(
    *,
    sfa_orders: list[dict[str, Any]],
    wms_shipments: list[dict[str, Any]],
    sessions_by_ship_id: dict[str, dict[str, Any]],
    events_by_ship_id: dict[str, list[dict[str, Any]]],
    packages_by_ship_id: dict[str, dict[str, Any]],
    users_by_id: dict[str, str],
    cluster_members_by_cluster: dict[str, list[str]],
) -> list[dict[str, Any]]:
    """Pure Python fusion of SFA orders + WMS shipping_order + delivery sessions + tracking events."""
    by_source_id: dict[str, list[dict[str, Any]]] = {}
    by_ship_id: dict[str, dict[str, Any]] = {}

    for row in wms_shipments:
        sid = str(row.get("shipping_order_id") or "")
        src = str(row.get("source_order_id") or "").upper()
        if sid:
            by_ship_id[sid] = row
        if src:
            by_source_id.setdefault(src, []).append(row)

    def _format_wms_shipment_record(row: dict[str, Any]) -> dict[str, Any]:
        sid = str(row.get("shipping_order_id") or "")
        carrier_code = str(row.get("carrier_code") or "").upper()
        method_code = str(row.get("delivery_method") or "").upper()
        status_code = str(row.get("status") or "").upper()
        session = sessions_by_ship_id.get(sid)
        events = events_by_ship_id.get(sid, [])
        pkg = packages_by_ship_id.get(sid)
        assignee_id = str(row.get("shipping_assignee_id") or "").strip()
        assignee_name = users_by_id.get(assignee_id) if assignee_id else None

        rec: dict[str, Any] = {
            "source_order_id": str(row.get("source_order_id") or ""),
            "shipment_no": int(row.get("shipment_no") or 1),
            "carrier_code": carrier_code,
            "carrier_name": format_carrier_label(carrier_code, method_code),
            "delivery_method": method_code,
            "delivery_method_vi": format_delivery_method(method_code),
            "carrier_service_name": row.get("carrier_service_name") or None,
            "carrier_service_code": row.get("carrier_service_code") or None,
            "tracking_code": row.get("tracking_code") or None,
            "provider_order_code": row.get("provider_order_code") or None,
            "wms_status": status_code,
            "wms_status_vi": format_shipping_status(status_code),
            "provider_status": row.get("provider_status") or None,
            "provider_status_at": _format_vn_datetime(row.get("provider_status_at")),
            "recipient_name": row.get("recipient_name") or None,
            "recipient_phone": row.get("recipient_phone") or None,
            "delivery_address": _format_address_from_wms_snapshot(
                row.get("delivery_address_snapshot")
            )
            or None,
            "shipping_fee_vnd": round(_num(row.get("shipping_fee"))),
            "total_fee_vnd": round(_num(row.get("total_fee"))),
            "cod_amount_vnd": round(_num(row.get("cod_amount"))),
            "created_at": _format_vn_datetime(row.get("created_at") or row.get("createdAt")),
            "note": (str(row.get("note") or "").strip() or None),
            "cancel_reason": (str(row.get("cancel_reason") or "").strip() or None),
        }
        if assignee_name:
            rec["shipping_assignee_name"] = assignee_name
        if pkg:
            rec["package_count"] = int(pkg.get("package_count") or 0)
            rec["total_weight_grams"] = round(_num(pkg.get("total_weight")), 1)
        if session:
            drv_name = (
                str(session.get("driver_name") or "").strip()
                or users_by_id.get(str(session.get("driver_id") or "").strip())
            )
            rec["self_delivery_session"] = {
                "driver_name": drv_name or "Tài xế nội bộ Picare",
                "session_status": str(session.get("status") or ""),
                "started_at": _format_vn_datetime(session.get("started_at")),
                "ended_at": _format_vn_datetime(session.get("ended_at")),
                "received_by": session.get("received_by") or None,
                "completion_note": session.get("completion_note") or None,
            }
        if events:
            rec["recent_tracking_events"] = [
                {
                    "status_vi": format_shipping_status(ev.get("status")),
                    "provider_status": ev.get("provider_status") or None,
                    "event_at": _format_vn_datetime(ev.get("event_at")),
                    "location": ev.get("location") or None,
                    "description": ev.get("description") or None,
                }
                for ev in events[:3]
            ]
        # Strip None values for cleaner compact JSON snapshot
        return {k: v for k, v in rec.items() if v is not None}

    fused_records: list[dict[str, Any]] = []
    covered_ship_ids: set[str] = set()

    for order in sfa_orders:
        oid = str(order.get("order_id") or "")
        oid_upper = oid.upper()
        cid = normalize_company_id(order.get("company_id"))
        cluster_id = str(order.get("cluster_id") or "").strip() or None
        ship_snap = order.get("shipping_snapshot") if isinstance(order.get("shipping_snapshot"), dict) else {}
        cust_snap = order.get("customer_snapshot") if isinstance(order.get("customer_snapshot"), dict) else {}

        # Gather all linked WMS shipments via 3 routes:
        # (a) direct source_order_id = order.order_id
        # (b) shippingOrderId inside order.shipping_snapshot.wmsShipments
        # (c) sibling orders in the same cluster_id
        matched_raw: dict[str, dict[str, Any]] = {}
        for row in by_source_id.get(oid_upper, []):
            matched_raw[str(row.get("shipping_order_id") or row.get("id"))] = row
        for snap_sid in _extract_snapshot_wms_shipment_ids(ship_snap):
            if snap_sid in by_ship_id:
                matched_raw[snap_sid] = by_ship_id[snap_sid]
        if cluster_id:
            for sib_oid in cluster_members_by_cluster.get(cluster_id, []):
                for row in by_source_id.get(sib_oid.upper(), []):
                    matched_raw[str(row.get("shipping_order_id") or row.get("id"))] = row

        linked_list = list(matched_raw.values())
        for row in linked_list:
            sid = str(row.get("shipping_order_id") or "")
            if sid:
                covered_ship_ids.add(sid)

        primary_raw = _select_primary_shipment(linked_list)
        primary_formatted = _format_wms_shipment_record(primary_raw) if primary_raw else None

        # Fallback to SFA shipping_snapshot.wmsShipments if WMS DB was offline or row missing
        snapshot_fallback: dict[str, Any] | None = None
        if primary_formatted is None and isinstance(ship_snap.get("wmsShipments"), list) and ship_snap["wmsShipments"]:
            last_snap = ship_snap["wmsShipments"][-1]
            if isinstance(last_snap, dict):
                snap_carrier = str(last_snap.get("carrierCode") or ship_snap.get("carrierCode") or "").upper()
                snapshot_fallback = {
                    "source": "sfa_shipping_snapshot_fallback",
                    "carrier_code": snap_carrier,
                    "carrier_name": format_carrier_label(snap_carrier, ship_snap.get("deliveryMethod")),
                    "tracking_code": last_snap.get("trackingCode"),
                    "wms_status": str(last_snap.get("status") or ""),
                    "wms_status_vi": format_shipping_status(last_snap.get("status")),
                    "received_by": last_snap.get("receivedBy"),
                    "completed_at": _format_vn_datetime(last_snap.get("completedAt")),
                    "synced_at": _format_vn_datetime(last_snap.get("syncedAt")),
                }
                snapshot_fallback = {k: v for k, v in snapshot_fallback.items() if v is not None}

        order_status = str(order.get("status") or "PENDING").upper()
        creator_uid = str(order.get("created_by") or "").strip()
        creator_name = users_by_id.get(creator_uid)
        cust_name = (
            str(cust_snap.get("customerName") or cust_snap.get("name") or "").strip()
            or str(ship_snap.get("recipientName") or "").strip()
            or "Khách hàng B2B"
        )
        pay_mode_raw = str(ship_snap.get("paymentCollectionMode") or "").upper()

        record: dict[str, Any] = {
            "order_id": oid,
            "company_id": cid,
            "company_name": COMPANY_DISPLAY_NAMES.get(cid, cid),
            "order_status": order_status,
            "order_status_vi": SFA_ORDER_STATUS_VI.get(order_status, order_status),
            "is_long_chau": bool(order.get("is_long_chau")),
            "customer_name": cust_name,
            "total_amount_vnd": round(_num(order.get("total_amount"))),
            "sfa_shipping_amount_vnd": round(_num(order.get("shipping_amount"))),
            "warehouse_code": order.get("warehouse_code") or None,
            "order_created_at": _format_vn_datetime(order.get("created_at") or order.get("createdAt")),
        }
        if order.get("sale_team_name"):
            record["sale_team_name"] = str(order["sale_team_name"])
        if creator_name:
            record["sales_rep_name"] = creator_name
        if cluster_id:
            record["cluster_id"] = cluster_id
            siblings = cluster_members_by_cluster.get(cluster_id, [])
            if siblings:
                record["cluster_orders"] = siblings
        if pay_mode_raw:
            record["payment_collection_mode_vi"] = PAYMENT_COLLECTION_MODE_VI.get(
                pay_mode_raw, pay_mode_raw
            )

        if primary_formatted is not None:
            record["has_wms_shipment"] = True
            record["actual_wms_total_fee_vnd"] = primary_formatted.get("total_fee_vnd", 0)
            record["wms_shipment"] = primary_formatted
            if len(linked_list) > 1:
                others = [
                    {
                        "shipment_no": int(s.get("shipment_no") or 1),
                        "carrier_name": format_carrier_label(s.get("carrier_code"), s.get("delivery_method")),
                        "tracking_code": s.get("tracking_code"),
                        "wms_status_vi": format_shipping_status(s.get("status")),
                        "cancel_reason": s.get("cancel_reason"),
                    }
                    for s in linked_list
                    if str(s.get("shipping_order_id") or "") != str(primary_raw.get("shipping_order_id") or "")
                ]
                record["previous_shipments"] = [
                    {k: v for k, v in o.items() if v is not None} for o in others[:3]
                ]
        elif snapshot_fallback is not None:
            record["has_wms_shipment"] = True
            record["wms_shipment"] = snapshot_fallback
        else:
            record["has_wms_shipment"] = False
            planned_code = str(ship_snap.get("carrierCode") or "").strip().upper()
            if planned_code:
                record["planned_carrier_name"] = format_carrier_label(
                    planned_code, ship_snap.get("deliveryMethod")
                )
            record["recipient_name"] = ship_snap.get("recipientName") or None
            record["recipient_phone"] = ship_snap.get("recipientPhone") or None
            record["delivery_address"] = _format_address_from_sfa_snapshot(ship_snap) or None
            record["shipping_note"] = _explain_missing_wms_shipment(order_status, ship_snap)

        fused_records.append({k: v for k, v in record.items() if v is not None})

    # Include any WMS shipments whose source_order_id wasn't in sfa_orders
    # (either standalone DELI-* or newer SFA orders present in WMS ahead of SFA snapshot)
    for row in wms_shipments:
        sid = str(row.get("shipping_order_id") or "")
        if sid and sid in covered_ship_ids:
            continue
        src_id = str(row.get("source_order_id") or "")
        cid = normalize_company_id(row.get("company_id"))
        is_deli = src_id.upper().startswith("DELI-")
        fused_records.append(
            {
                "order_id": src_id,
                "company_id": cid,
                "company_name": COMPANY_DISPLAY_NAMES.get(cid, cid),
                **(
                    {"is_standalone_wms_shipment": True}
                    if is_deli
                    else {"matched_via": "wms_shipping_order"}
                ),
                "has_wms_shipment": True,
                "wms_shipment": _format_wms_shipment_record(row),
            }
        )

    return fused_records


async def _resolve_user_names(
    dbs: ExternalDbRegistry, user_ids: set[str]
) -> dict[str, str]:
    clean_ids = [uid for uid in user_ids if uid and len(uid) >= 8]
    if not clean_ids or not dbs.is_configured("core"):
        return {}
    try:
        rows = await dbs.query_rows(
            "core",
            """
            SELECT user_id::text AS user_id, name
            FROM users
            WHERE user_id::text = ANY(:ids)
            """,
            {"ids": clean_ids},
        )
        return {
            str(r["user_id"]): str(r["name"]).strip()
            for r in rows
            if r.get("user_id") and r.get("name")
        }
    except Exception:  # noqa: BLE001
        return {}


async def _enrich_wms_shipments(
    dbs: ExternalDbRegistry,
    wms_rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    ship_ids = list(
        dict.fromkeys(
            str(r["shipping_order_id"]) for r in wms_rows if r.get("shipping_order_id")
        )
    )
    if not ship_ids or not dbs.is_configured("wms"):
        return {}, {}, {}

    sessions_task = dbs.query_rows(
        "wms",
        """
        SELECT DISTINCT ON (shipping_order_id)
               shipping_order_id::text AS shipping_order_id,
               driver_id, driver_name, status, started_at, ended_at,
               received_by, completion_note
        FROM shipping_delivery_session
        WHERE shipping_order_id::text = ANY(:sids)
        ORDER BY shipping_order_id, "createdAt" DESC
        """,
        {"sids": ship_ids},
    )
    events_task = dbs.query_rows(
        "wms",
        """
        SELECT shipping_order_id::text AS shipping_order_id,
               status, provider_status, event_at, location, description
        FROM (
            SELECT shipping_order_id, status, provider_status, event_at, location, description,
                   ROW_NUMBER() OVER (PARTITION BY shipping_order_id ORDER BY event_at DESC, id DESC) AS rn
            FROM shipping_tracking_event
            WHERE shipping_order_id::text = ANY(:sids)
        ) ranked
        WHERE rn <= 3
        ORDER BY shipping_order_id, event_at DESC
        """,
        {"sids": ship_ids},
    )
    pkgs_task = dbs.query_rows(
        "wms",
        """
        SELECT shipping_order_id::text AS shipping_order_id,
               COUNT(*) AS package_count,
               ROUND(COALESCE(SUM(weight), 0)::numeric, 3) AS total_weight
        FROM shipping_package
        WHERE shipping_order_id::text = ANY(:sids)
        GROUP BY shipping_order_id
        """,
        {"sids": ship_ids},
    )

    sessions_rows, events_rows, pkg_rows = await asyncio.gather(
        sessions_task, events_task, pkgs_task, return_exceptions=True
    )

    sessions_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(sessions_rows, list):
        for r in sessions_rows:
            sessions_by_id[str(r["shipping_order_id"])] = r

    events_by_id: dict[str, list[dict[str, Any]]] = {}
    if isinstance(events_rows, list):
        for r in events_rows:
            events_by_id.setdefault(str(r["shipping_order_id"]), []).append(r)

    pkgs_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(pkg_rows, list):
        for r in pkg_rows:
            pkgs_by_id[str(r["shipping_order_id"])] = r

    return sessions_by_id, events_by_id, pkgs_by_id


async def fetch_wms_shipping_map_for_sfa_orders(
    dbs: ExternalDbRegistry,
    sfa_order_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Lightweight helper used by `entity_cards.py` to enrich SFA_ORDER cards with live WMS carrier info."""
    if not sfa_order_rows or not dbs.is_configured("wms"):
        return {}

    order_ids = [str(r["order_id"]).upper() for r in sfa_order_rows if r.get("order_id")]
    cluster_ids = list(
        dict.fromkeys(
            str(r["cluster_id"]).strip()
            for r in sfa_order_rows
            if r.get("cluster_id")
        )
    )
    snap_ship_ids: list[str] = []
    for r in sfa_order_rows:
        for sid in _extract_snapshot_wms_shipment_ids(r.get("shipping_snapshot")):
            if sid not in snap_ship_ids:
                snap_ship_ids.append(sid)

    cluster_members: dict[str, list[str]] = {}
    extra_source_ids: list[str] = list(order_ids)
    if cluster_ids and dbs.is_configured("sfa"):
        with contextlib.suppress(Exception):
            sib_rows = await dbs.query_rows(
                "sfa",
                """
                SELECT cluster_id, order_id
                FROM "order"
                WHERE cluster_id = ANY(:cids)
                ORDER BY cluster_position ASC NULLS LAST, id ASC
                """,
                {"cids": cluster_ids},
            )
            for s in sib_rows:
                cid = str(s["cluster_id"])
                oid = str(s["order_id"])
                cluster_members.setdefault(cid, []).append(oid)
                if oid.upper() not in extra_source_ids:
                    extra_source_ids.append(oid.upper())

    try:
        wms_rows = await dbs.query_rows(
            "wms",
            """
            SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                   source_order_id, shipment_no, delivery_method, carrier_code,
                   carrier_service_code, carrier_service_name, tracking_code,
                   provider_order_code, shipping_assignee_id, recipient_name,
                   recipient_phone, delivery_address_snapshot, cod_amount,
                   shipping_fee, total_fee, status, provider_status,
                   provider_status_at, note, cancel_reason, "createdAt" AS created_at
            FROM shipping_order
            WHERE UPPER(source_order_id) = ANY(:src_ids)
               OR shipping_order_id::text = ANY(:ship_ids)
            ORDER BY shipment_no DESC, id DESC
            LIMIT 25
            """,
            {"src_ids": extra_source_ids, "ship_ids": snap_ship_ids},
        )
    except Exception:  # noqa: BLE001
        return {}

    if not wms_rows:
        return {}

    sessions_by_id, events_by_id, pkgs_by_id = await _enrich_wms_shipments(dbs, wms_rows)
    user_ids: set[str] = set()
    for r in wms_rows:
        if r.get("shipping_assignee_id"):
            user_ids.add(str(r["shipping_assignee_id"]))
    for s in sessions_by_id.values():
        if s.get("driver_id"):
            user_ids.add(str(s["driver_id"]))
    users_by_id = await _resolve_user_names(dbs, user_ids)

    fused = merge_order_and_wms_shipments(
        sfa_orders=sfa_order_rows,
        wms_shipments=wms_rows,
        sessions_by_ship_id=sessions_by_id,
        events_by_ship_id=events_by_id,
        packages_by_ship_id=pkgs_by_id,
        users_by_id=users_by_id,
        cluster_members_by_cluster=cluster_members,
    )
    return {str(rec["order_id"]).upper(): rec for rec in fused if rec.get("order_id")}


def _format_iso_date_vn(iso_date: str | None) -> str:
    if not iso_date:
        return ""
    parts = iso_date.split("-")
    if len(parts) == 3:
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return iso_date


def _format_vn_date_only(raw: Any) -> str:
    dt_str = _format_vn_datetime(raw)
    if not dt_str:
        return ""
    return dt_str.split(" ")[0]


def build_stuck_shipping_audit(
    *,
    query: SfaShippingQuery,
    sfa_shipping_rows: list[dict[str, Any]],
    sfa_total_count: int,
    sfa_total_value_vnd: float,
    wms_by_sfa_rows: list[dict[str, Any]],
    wms_in_transit_rows: list[dict[str, Any]],
    wms_status_window_counts: dict[str, int],
    sfa_status_by_order_id: dict[str, str],
    cluster_members_by_cluster: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Pure cross-DB reconciliation of stuck SFA `SHIPPING` orders vs live WMS `shipping_order`."""
    by_src: dict[str, list[dict[str, Any]]] = {}
    by_sid: dict[str, dict[str, Any]] = {}
    for w in wms_by_sfa_rows:
        sid = str(w.get("shipping_order_id") or "")
        src = str(w.get("source_order_id") or "").upper()
        if sid:
            by_sid[sid] = w
        if src:
            by_src.setdefault(src, []).append(w)

    cluster_map = cluster_members_by_cluster or {}
    by_wms_status: dict[str, int] = {}
    by_company: dict[str, int] = {}
    by_carrier: dict[str, int] = {}
    sync_mismatch_count = 0
    sfa_items: list[dict[str, Any]] = []

    for row in sfa_shipping_rows:
        oid = str(row.get("order_id") or "")
        oid_up = oid.upper()
        cid = normalize_company_id(row.get("company_id"))
        cluster_id = str(row.get("cluster_id") or "").strip() or None
        ship_snap = row.get("shipping_snapshot") if isinstance(row.get("shipping_snapshot"), dict) else {}

        candidates: dict[str, dict[str, Any]] = {}
        for w in by_src.get(oid_up, []):
            candidates[str(w.get("shipping_order_id") or w.get("id"))] = w
        for snap_sid in _extract_snapshot_wms_shipment_ids(ship_snap):
            if snap_sid in by_sid:
                candidates[snap_sid] = by_sid[snap_sid]
        if cluster_id:
            for sib in cluster_map.get(cluster_id, []):
                for w in by_src.get(sib.upper(), []):
                    candidates[str(w.get("shipping_order_id") or w.get("id"))] = w

        primary_wms = _select_primary_shipment(list(candidates.values())) if candidates else None
        wms_status = str(primary_wms.get("status") or "").upper() if primary_wms else "NO_WMS_SHIPMENT"
        carrier_code = (
            str(primary_wms.get("carrier_code") or primary_wms.get("delivery_method") or "").upper()
            if primary_wms
            else str(ship_snap.get("carrierCode") or "").upper()
        )
        if query.carrier_filter and carrier_code != query.carrier_filter:
            continue

        carrier_short_map = {
            "SELF_DELIVERY": "Tự giao",
            "VIETTEL_POST": "Viettel Post",
            "247_EXPRESS": "247 Express",
            "COACH_DELIVERY": "Chành xe",
        }
        carrier_name = (
            carrier_short_map.get(carrier_code, format_carrier_label(carrier_code))
            if carrier_code
            else "Chưa chọn"
        )
        tracking_code = (primary_wms.get("tracking_code") or None) if primary_wms else None
        wms_fee = round(_num(primary_wms.get("total_fee"))) if primary_wms else 0

        by_wms_status[wms_status] = by_wms_status.get(wms_status, 0) + 1
        by_company[cid] = by_company.get(cid, 0) + 1
        by_carrier[carrier_name] = by_carrier.get(carrier_name, 0) + 1
        if wms_status in {"DELIVERED", "CANCELLED", "RETURNED"}:
            sync_mismatch_count += 1

        cust_raw = str(row.get("customer_name") or "").strip() or "Khách B2B"
        item: dict[str, Any] = {
            "order_id": oid,
            "date": _format_vn_date_only(row.get("created_at") or row.get("createdAt")),
            "co": cid,
            "cust": cust_raw[:30],
            "amt": round(_num(row.get("total_amount"))),
            "wms_st": wms_status,
            "car": carrier_name,
        }
        if tracking_code and str(tracking_code).upper() != oid_up:
            item["trk"] = str(tracking_code)
        if wms_fee > 0:
            item["fee"] = wms_fee
        if cluster_id:
            item["cls"] = cluster_id
        sfa_items.append(item)

    wms_transit_items: list[dict[str, Any]] = []
    for w in wms_in_transit_rows:
        src_oid = str(w.get("source_order_id") or "")
        c_code = str(w.get("carrier_code") or w.get("delivery_method") or "").upper()
        t_code = w.get("tracking_code") or None
        w_item: dict[str, Any] = {
            "order_id": src_oid,
            "date": _format_vn_date_only(w.get("created_at") or w.get("createdAt")),
            "co": normalize_company_id(w.get("company_id")),
            "car": format_carrier_label(c_code),
            "cust": str(w.get("recipient_name") or "").strip()[:42] or "Khách B2B",
            "wms_st": str(w.get("status") or "IN_TRANSIT").upper(),
        }
        if t_code and str(t_code).upper() != src_oid.upper():
            w_item["trk"] = str(t_code)
        fee_v = round(_num(w.get("total_fee")))
        if fee_v > 0:
            w_item["fee"] = fee_v
        sfa_st = sfa_status_by_order_id.get(src_oid.upper())
        if sfa_st:
            w_item["sfa_st"] = sfa_st
        wms_transit_items.append(w_item)

    # Human-readable filter window description
    if query.from_date and query.cutoff_until_date:
        window_label = f"Từ {_format_iso_date_vn(query.from_date)} đến {_format_iso_date_vn(query.cutoff_until_date)}"
    elif query.cutoff_until_date:
        prefix = "Lũy kế đến hết ngày" if query.cutoff_inclusive else "Lũy kế trước ngày"
        window_label = f"{prefix} {_format_iso_date_vn(query.cutoff_until_date)}"
    elif query.from_date:
        window_label = f"Từ ngày {_format_iso_date_vn(query.from_date)} đến nay"
    elif query.month_filter:
        window_label = f"Tháng {query.month_filter}"
    else:
        window_label = "Lũy kế toàn bộ đến hiện tại"

    effective_sfa_count = len(sfa_items) if query.carrier_filter else max(sfa_total_count, len(sfa_items))
    effective_sfa_value = (
        sum(int(i["amt"]) for i in sfa_items)
        if query.carrier_filter
        else round(sfa_total_value_vnd)
    )

    return {
        "filter_window": window_label,
        "from_date": query.from_date,
        "cutoff_until_date": query.cutoff_until_date,
        "cutoff_inclusive": query.cutoff_inclusive,
        "sfa_shipping_total_count": effective_sfa_count,
        "sfa_shipping_returned_count": len(sfa_items),
        "sfa_shipping_total_value_vnd": effective_sfa_value,
        "sfa_shipping_by_wms_status": dict(
            sorted(by_wms_status.items(), key=lambda kv: kv[1], reverse=True)
        ),
        "sfa_shipping_by_company": dict(
            sorted(by_company.items(), key=lambda kv: kv[1], reverse=True)
        ),
        "sfa_shipping_by_carrier": dict(
            sorted(by_carrier.items(), key=lambda kv: kv[1], reverse=True)
        ),
        "sfa_wms_sync_mismatch_count": sync_mismatch_count,
        "sync_reconciliation_note": (
            f"Trong {effective_sfa_count} đơn SFA đang treo trạng thái SHIPPING ({window_label}), "
            f"có {sync_mismatch_count} đơn đã sang trạng thái kết thúc bên WMS "
            f"(DELIVERED={by_wms_status.get('DELIVERED', 0)}, "
            f"CANCELLED={by_wms_status.get('CANCELLED', 0)}, "
            f"RETURNED={by_wms_status.get('RETURNED', 0)}) nhưng chưa đồng bộ ngược về SFA; "
            f"còn lại đang chờ/đang vận hành trên WMS "
            f"(CREATED={by_wms_status.get('CREATED', 0)}, "
            f"IN_TRANSIT={by_wms_status.get('IN_TRANSIT', 0)}, "
            f"PICKING_UP={by_wms_status.get('PICKING_UP', 0)}, "
            f"NO_WMS_SHIPMENT={by_wms_status.get('NO_WMS_SHIPMENT', 0)})."
        ),
        "wms_in_transit_total_count": int(wms_status_window_counts.get("IN_TRANSIT", len(wms_transit_items))),
        "wms_created_count_in_window": int(wms_status_window_counts.get("CREATED", 0)),
        "wms_picking_up_count_in_window": int(
            wms_status_window_counts.get("PICKING_UP", 0) + wms_status_window_counts.get("PICKED_UP", 0)
        ),
        "wms_in_transit_orders": wms_transit_items[:40],
        "sfa_shipping_orders": sfa_items[:120],
    }


async def _fetch_stuck_shipping_audit(
    dbs: ExternalDbRegistry,
    *,
    q: SfaShippingQuery,
    sfa_online: bool,
    wms_online: bool,
) -> dict[str, Any] | None:
    """Query cross-DB stuck SFA `SHIPPING` orders + WMS `IN_TRANSIT` shipments within date/cutoff window."""
    if not sfa_online and not wms_online:
        return None

    sfa_where = ["o.status = 'SHIPPING'"]
    sfa_params: dict[str, Any] = {}
    if q.company_filter:
        sfa_where.append("UPPER(o.company_id) = :company")
        sfa_params["company"] = q.company_filter
    if q.is_long_chau_only:
        sfa_where.append("(o.is_long_chau = TRUE OR o.order_id LIKE 'LC-%' OR o.order_id LIKE 'LCO-%')")
    if q.from_date:
        sfa_where.append('(o."createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') >= :from_ts')
        sfa_params["from_ts"] = datetime.strptime(f"{q.from_date} 00:00:00", "%Y-%m-%d %H:%M:%S")
    if q.cutoff_until_date:
        if q.cutoff_inclusive:
            sfa_where.append('(o."createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') <= :until_ts')
            sfa_params["until_ts"] = datetime.strptime(
                f"{q.cutoff_until_date} 23:59:59", "%Y-%m-%d %H:%M:%S"
            )
        else:
            sfa_where.append('(o."createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') < :until_ts')
            sfa_params["until_ts"] = datetime.strptime(
                f"{q.cutoff_until_date} 00:00:00", "%Y-%m-%d %H:%M:%S"
            )
    elif q.month_filter:
        sfa_where.append("TO_CHAR(o.\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :mo")
        sfa_params["mo"] = q.month_filter
    sfa_where_sql = " AND ".join(sfa_where)

    wms_where = ["(source_order_id LIKE 'SF-%' OR source_order_id LIKE 'LC-%' OR source_order_id LIKE 'LCO-%')"]
    wms_params: dict[str, Any] = {}
    if q.carrier_filter:
        wms_where.append("UPPER(carrier_code) = :carrier")
        wms_params["carrier"] = q.carrier_filter
    if q.company_filter:
        wms_where.append("UPPER(company_id) = :company")
        wms_params["company"] = q.company_filter
    if q.is_long_chau_only:
        wms_where.append("(source_order_id LIKE 'LC-%' OR source_order_id LIKE 'LCO-%')")
    if q.from_date:
        wms_where.append('("createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') >= :from_ts')
        wms_params["from_ts"] = datetime.strptime(f"{q.from_date} 00:00:00", "%Y-%m-%d %H:%M:%S")
    if q.cutoff_until_date:
        if q.cutoff_inclusive:
            wms_where.append('("createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') <= :until_ts')
            wms_params["until_ts"] = datetime.strptime(
                f"{q.cutoff_until_date} 23:59:59", "%Y-%m-%d %H:%M:%S"
            )
        else:
            wms_where.append('("createdAt" AT TIME ZONE \'Asia/Ho_Chi_Minh\') < :until_ts')
            wms_params["until_ts"] = datetime.strptime(
                f"{q.cutoff_until_date} 00:00:00", "%Y-%m-%d %H:%M:%S"
            )
    elif q.month_filter:
        wms_where.append("TO_CHAR(\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :mo")
        wms_params["mo"] = q.month_filter
    wms_where_sql = " AND ".join(wms_where)

    sfa_shipping_rows: list[dict[str, Any]] = []
    sfa_total_count = 0
    sfa_total_value = 0.0
    wms_in_transit_rows: list[dict[str, Any]] = []
    wms_window_counts: dict[str, int] = {}

    tasks: list[Any] = []
    task_keys: list[str] = []
    if sfa_online:
        tasks.append(
            dbs.query_rows(
                "sfa",
                f"""
                SELECT COUNT(*) AS cnt, COALESCE(SUM(o.total_amount), 0) AS total_val
                FROM "order" o
                WHERE {sfa_where_sql}
                """,
                sfa_params,
            )
        )
        task_keys.append("sfa_agg")
        tasks.append(
            dbs.query_rows(
                "sfa",
                f"""
                SELECT o.order_id, o.cluster_id, o.company_id, o.status, o.total_amount,
                       o.customer_snapshot->>'customerName' AS customer_name,
                       o.shipping_snapshot, o."createdAt" AS created_at
                FROM "order" o
                WHERE {sfa_where_sql}
                ORDER BY o."createdAt" ASC
                LIMIT 150
                """,
                sfa_params,
            )
        )
        task_keys.append("sfa_rows")
    if wms_online:
        tasks.append(
            dbs.query_rows(
                "wms",
                f"""
                SELECT status, COUNT(*) AS cnt
                FROM shipping_order
                WHERE {wms_where_sql}
                  AND status IN ('IN_TRANSIT', 'CREATED', 'PICKING_UP', 'PICKED_UP')
                GROUP BY 1
                """,
                wms_params,
            )
        )
        task_keys.append("wms_agg")
        tasks.append(
            dbs.query_rows(
                "wms",
                f"""
                SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                       source_order_id, shipment_no, delivery_method, carrier_code,
                       tracking_code, recipient_name, total_fee, status,
                       "createdAt" AS created_at
                FROM shipping_order
                WHERE {wms_where_sql}
                  AND status = 'IN_TRANSIT'
                ORDER BY "createdAt" ASC
                LIMIT 50
                """,
                wms_params,
            )
        )
        task_keys.append("wms_transit")

    batch_results = await asyncio.gather(*tasks, return_exceptions=True)
    for key, res in zip(task_keys, batch_results, strict=False):
        if isinstance(res, Exception):
            logger.warning("stuck_shipping_audit_query_failed", query_key=key, error=str(res)[:240])
            continue
        if not isinstance(res, list):
            continue
        if key == "sfa_agg" and res:
            sfa_total_count = int(_num(res[0].get("cnt")))
            sfa_total_value = _num(res[0].get("total_val"))
        elif key == "sfa_rows":
            sfa_shipping_rows = res
        elif key == "wms_agg":
            for r in res:
                st_k = str(r.get("status") or "").upper()
                if st_k:
                    wms_window_counts[st_k] = int(_num(r.get("cnt")))
        elif key == "wms_transit":
            wms_in_transit_rows = res

    # Cross-join cluster siblings + WMS rows for stuck SFA orders, and SFA statuses for WMS IN_TRANSIT rows
    cluster_members_map: dict[str, list[str]] = {}
    found_clusters = list(
        dict.fromkeys(str(r["cluster_id"]).strip() for r in sfa_shipping_rows if r.get("cluster_id"))
    )
    if found_clusters and sfa_online:
        with contextlib.suppress(Exception):
            sib_rows = await dbs.query_rows(
                "sfa",
                """
                SELECT cluster_id, order_id
                FROM "order"
                WHERE cluster_id = ANY(:cids)
                ORDER BY cluster_position ASC NULLS LAST, id ASC
                """,
                {"cids": found_clusters},
            )
            for s in sib_rows:
                cluster_members_map.setdefault(str(s["cluster_id"]), []).append(str(s["order_id"]))

    wms_by_sfa_rows: list[dict[str, Any]] = []
    if wms_online and sfa_shipping_rows:
        oids = list(
            dict.fromkeys(
                [
                    *(str(r["order_id"]).upper() for r in sfa_shipping_rows if r.get("order_id")),
                    *(oid.upper() for sibs in cluster_members_map.values() for oid in sibs),
                ]
            )
        )
        sids: list[str] = []
        for r in sfa_shipping_rows:
            for sid in _extract_snapshot_wms_shipment_ids(r.get("shipping_snapshot")):
                if sid not in sids:
                    sids.append(sid)
        with contextlib.suppress(Exception):
            wms_by_sfa_rows = await dbs.query_rows(
                "wms",
                """
                SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                       source_order_id, shipment_no, delivery_method, carrier_code,
                       tracking_code, status, total_fee, "createdAt" AS created_at
                FROM shipping_order
                WHERE UPPER(source_order_id) = ANY(:oids)
                   OR shipping_order_id::text = ANY(:sids)
                ORDER BY shipment_no DESC, id DESC
                """,
                {"oids": oids, "sids": sids},
            )

    sfa_status_by_oid: dict[str, str] = {}
    if sfa_online and wms_in_transit_rows:
        transit_oids = list(
            dict.fromkeys(
                str(r["source_order_id"]).upper()
                for r in wms_in_transit_rows
                if r.get("source_order_id")
            )
        )
        if transit_oids:
            with contextlib.suppress(Exception):
                st_rows = await dbs.query_rows(
                    "sfa",
                    """
                    SELECT order_id, status
                    FROM "order"
                    WHERE UPPER(order_id) = ANY(:oids)
                    """,
                    {"oids": transit_oids},
                )
                for sr in st_rows:
                    if sr.get("order_id"):
                        sfa_status_by_oid[str(sr["order_id"]).upper()] = str(sr.get("status") or "").upper()

    return build_stuck_shipping_audit(
        query=q,
        sfa_shipping_rows=sfa_shipping_rows,
        sfa_total_count=sfa_total_count,
        sfa_total_value_vnd=sfa_total_value,
        wms_by_sfa_rows=wms_by_sfa_rows,
        wms_in_transit_rows=wms_in_transit_rows,
        wms_status_window_counts=wms_window_counts,
        sfa_status_by_order_id=sfa_status_by_oid,
        cluster_members_by_cluster=cluster_members_map,
    )


async def run_sfa_wms_shipping_lookup(
    dbs: ExternalDbRegistry,
    *,
    focus_query: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Run live cross-database SFA × WMS shipping carrier & delivery intelligence."""
    q = extract_sfa_shipping_query(focus_query)
    wms_online = dbs.is_configured("wms")
    sfa_online = dbs.is_configured("sfa")
    if not wms_online and not sfa_online:
        raise ExternalDbUnavailableError("Cả WMS và SFA DB đều chưa được cấu hình.")

    # 1. Always fetch fast SFA × WMS carrier overview statistics from WMS (if online)
    carrier_stats: list[dict[str, Any]] = []
    monthly_carrier: list[dict[str, Any]] = []
    company_carrier: list[dict[str, Any]] = []
    driver_stats: list[dict[str, Any]] = []
    problem_shipments: list[dict[str, Any]] = []
    filtered_recent_shipments: list[dict[str, Any]] = []

    if wms_online:
        try:
            where_filters = ["(source_order_id LIKE 'SF-%' OR source_order_id LIKE 'LC-%' OR source_order_id LIKE 'LCO-%')"]
            filter_params: dict[str, Any] = {}
            if q.carrier_filter:
                where_filters.append("UPPER(carrier_code) = :carrier")
                filter_params["carrier"] = q.carrier_filter
            if q.company_filter:
                where_filters.append("UPPER(company_id) = :company")
                filter_params["company"] = q.company_filter
            if q.month_filter:
                where_filters.append(
                    "TO_CHAR(\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :mo"
                )
                filter_params["mo"] = q.month_filter
            if q.is_long_chau_only:
                where_filters.append("(source_order_id LIKE 'LC-%' OR source_order_id LIKE 'LCO-%')")
            if q.status_filter == "PROBLEM":
                where_filters.append(
                    "status IN ('DELIVERY_FAILED', 'RETURNING', 'RETURNED', 'CREATE_FAILED')"
                )
            elif q.status_filter in {"IN_TRANSIT", "DELIVERED", "CREATED", "CANCELLED"}:
                where_filters.append("status = :st")
                filter_params["st"] = q.status_filter

            where_recent_sql = " AND ".join(where_filters)

            carrier_task = dbs.query_rows(
                "wms",
                """
                SELECT COALESCE(UPPER(carrier_code), UPPER(delivery_method), 'OTHER') AS carrier_code,
                       MAX(delivery_method) AS delivery_method,
                       COUNT(*) AS total_shipments,
                       COUNT(*) FILTER (WHERE status <> 'CANCELLED') AS active_shipments,
                       COUNT(*) FILTER (WHERE status = 'DELIVERED') AS delivered,
                       COUNT(*) FILTER (WHERE status = 'IN_TRANSIT') AS in_transit,
                       COUNT(*) FILTER (WHERE status IN ('CREATED', 'DRAFT')) AS created,
                       COUNT(*) FILTER (WHERE status IN ('PICKING_UP', 'PICKED_UP')) AS picking_or_picked,
                       COUNT(*) FILTER (WHERE status = 'DELIVERY_FAILED') AS delivery_failed,
                       COUNT(*) FILTER (WHERE status IN ('RETURNING', 'RETURNED')) AS returned,
                       COUNT(*) FILTER (WHERE status = 'CANCELLED') AS cancelled,
                       ROUND(COALESCE(SUM(total_fee) FILTER (WHERE status <> 'CANCELLED'), 0)::numeric, 0) AS active_fee_vnd,
                       ROUND(COALESCE(AVG(NULLIF(total_fee, 0)) FILTER (WHERE status <> 'CANCELLED'), 0)::numeric, 0) AS avg_fee_vnd,
                       ROUND(COALESCE(SUM(cod_amount) FILTER (WHERE status <> 'CANCELLED'), 0)::numeric, 0) AS total_cod_vnd
                FROM shipping_order
                WHERE source_order_id LIKE 'SF-%'
                   OR source_order_id LIKE 'LC-%'
                   OR source_order_id LIKE 'LCO-%'
                GROUP BY 1
                ORDER BY total_shipments DESC
                """,
            )
            monthly_task = dbs.query_rows(
                "wms",
                """
                SELECT TO_CHAR("createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
                       COALESCE(UPPER(carrier_code), 'OTHER') AS carrier_code,
                       COUNT(*) AS shipments,
                       COUNT(*) FILTER (WHERE status = 'DELIVERED') AS delivered,
                       COUNT(*) FILTER (WHERE status IN ('IN_TRANSIT', 'PICKING_UP', 'PICKED_UP')) AS in_progress,
                       ROUND(COALESCE(SUM(total_fee) FILTER (WHERE status <> 'CANCELLED'), 0)::numeric, 0) AS total_fee_vnd
                FROM shipping_order
                WHERE source_order_id LIKE 'SF-%'
                   OR source_order_id LIKE 'LC-%'
                   OR source_order_id LIKE 'LCO-%'
                GROUP BY 1, 2
                ORDER BY 1 DESC, shipments DESC
                LIMIT 20
                """,
            )
            company_task = dbs.query_rows(
                "wms",
                """
                SELECT COALESCE(UPPER(company_id), 'PIC') AS company_id,
                       COALESCE(UPPER(carrier_code), 'OTHER') AS carrier_code,
                       COUNT(*) AS shipments,
                       COUNT(*) FILTER (WHERE status = 'DELIVERED') AS delivered,
                       ROUND(COALESCE(SUM(total_fee) FILTER (WHERE status <> 'CANCELLED'), 0)::numeric, 0) AS total_fee_vnd
                FROM shipping_order
                WHERE source_order_id LIKE 'SF-%'
                   OR source_order_id LIKE 'LC-%'
                   OR source_order_id LIKE 'LCO-%'
                GROUP BY 1, 2
                ORDER BY shipments DESC
                LIMIT 15
                """,
            )
            driver_task = dbs.query_rows(
                "wms",
                """
                SELECT COALESCE(NULLIF(TRIM(driver_name), ''), driver_id) AS driver_name,
                       COUNT(*) AS total_trips,
                       COUNT(*) FILTER (WHERE status = 'COMPLETED') AS completed_trips,
                       COUNT(*) FILTER (WHERE status = 'ACTIVE') AS active_trips
                FROM shipping_delivery_session
                GROUP BY 1
                ORDER BY total_trips DESC
                LIMIT 8
                """,
            )
            problem_task = dbs.query_rows(
                "wms",
                """
                SELECT source_order_id, company_id, carrier_code, tracking_code,
                       status, provider_status, recipient_name, total_fee, "createdAt" AS created_at
                FROM shipping_order
                WHERE status IN ('DELIVERY_FAILED', 'RETURNING', 'RETURNED', 'CREATE_FAILED')
                ORDER BY "createdAt" DESC
                LIMIT 8
                """,
            )
            recent_filtered_task = dbs.query_rows(
                "wms",
                f"""
                SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                       source_order_id, shipment_no, delivery_method, carrier_code,
                       carrier_service_code, carrier_service_name, tracking_code,
                       provider_order_code, shipping_assignee_id, recipient_name,
                       recipient_phone, delivery_address_snapshot, cod_amount,
                       shipping_fee, total_fee, status, provider_status,
                       provider_status_at, note, cancel_reason, "createdAt" AS created_at
                FROM shipping_order
                WHERE {where_recent_sql}
                ORDER BY "createdAt" DESC
                LIMIT 10
                """,
                filter_params,
            )

            (
                carrier_stats,
                monthly_carrier,
                company_carrier,
                driver_stats,
                problem_shipments,
                filtered_recent_shipments,
            ) = await asyncio.gather(
                carrier_task,
                monthly_task,
                company_task,
                driver_task,
                problem_task,
                recent_filtered_task,
            )
        except ExternalDbUnavailableError:
            wms_online = False
            logger.info("wms_db_offline_during_sfa_shipping_lookup")

    # 2. Targeted lookup (exact SFA order IDs, cluster IDs, DELI codes, tracking codes, phone, customer, or driver)
    sfa_orders_matched: list[dict[str, Any]] = []
    wms_shipments_matched: list[dict[str, Any]] = []
    cluster_members_map: dict[str, list[str]] = {}
    not_found_codes: list[str] = []

    if q.is_targeted_lookup or q.driver_filter:
        # 2a. Find matching SFA orders directly
        if sfa_online:
            sfa_tasks: list[Any] = []
            if q.order_codes:
                sfa_tasks.append(
                    dbs.query_rows(
                        "sfa",
                        """
                        SELECT o.order_id, o.order_uuid, o.cluster_id, o.cluster_position,
                               o.company_id, o.is_long_chau, o.warehouse_code, o.status,
                               o.shipping_amount, o.total_amount, o.customer_snapshot,
                               o.shipping_snapshot, o.created_by, o."createdAt" AS created_at,
                               st.sale_team_name
                        FROM "order" o
                        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
                        LEFT JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
                        WHERE UPPER(o.order_id) = ANY(:codes)
                        ORDER BY o."createdAt" DESC
                        LIMIT 12
                        """,
                        {"codes": list(q.order_codes)},
                    )
                )
            if q.cluster_codes:
                sfa_tasks.append(
                    dbs.query_rows(
                        "sfa",
                        """
                        SELECT o.order_id, o.order_uuid, o.cluster_id, o.cluster_position,
                               o.company_id, o.is_long_chau, o.warehouse_code, o.status,
                               o.shipping_amount, o.total_amount, o.customer_snapshot,
                               o.shipping_snapshot, o.created_by, o."createdAt" AS created_at,
                               st.sale_team_name
                        FROM "order" o
                        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
                        LEFT JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
                        WHERE UPPER(o.cluster_id) = ANY(:cids)
                        ORDER BY o.cluster_position ASC NULLS LAST, o."createdAt" DESC
                        LIMIT 12
                        """,
                        {"cids": list(q.cluster_codes)},
                    )
                )
            if q.phone_numbers:
                sfa_tasks.append(
                    dbs.query_rows(
                        "sfa",
                        """
                        SELECT o.order_id, o.order_uuid, o.cluster_id, o.cluster_position,
                               o.company_id, o.is_long_chau, o.warehouse_code, o.status,
                               o.shipping_amount, o.total_amount, o.customer_snapshot,
                               o.shipping_snapshot, o.created_by, o."createdAt" AS created_at,
                               st.sale_team_name
                        FROM "order" o
                        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
                        LEFT JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
                        WHERE o.shipping_snapshot->>'recipientPhone' = ANY(:phones)
                           OR o.customer_snapshot->>'phone' = ANY(:phones)
                        ORDER BY o."createdAt" DESC
                        LIMIT 8
                        """,
                        {"phones": list(q.phone_numbers)},
                    )
                )
            if q.customer_search:
                like_pat = f"%{q.customer_search}%"
                sfa_tasks.append(
                    dbs.query_rows(
                        "sfa",
                        """
                        SELECT o.order_id, o.order_uuid, o.cluster_id, o.cluster_position,
                               o.company_id, o.is_long_chau, o.warehouse_code, o.status,
                               o.shipping_amount, o.total_amount, o.customer_snapshot,
                               o.shipping_snapshot, o.created_by, o."createdAt" AS created_at,
                               st.sale_team_name
                        FROM "order" o
                        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
                        LEFT JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
                        WHERE o.customer_snapshot->>'customerName' ILIKE :kw
                           OR o.shipping_snapshot->>'recipientName' ILIKE :kw
                        ORDER BY o."createdAt" DESC
                        LIMIT 8
                        """,
                        {"kw": like_pat},
                    )
                )
            if sfa_tasks:
                sfa_res = await asyncio.gather(*sfa_tasks, return_exceptions=True)
                seen_oids: set[str] = set()
                for batch in sfa_res:
                    if isinstance(batch, list):
                        for r in batch:
                            oid = str(r.get("order_id") or "")
                            if oid and oid not in seen_oids:
                                seen_oids.add(oid)
                                sfa_orders_matched.append(r)

        # 2b. Resolve cluster siblings so cluster member #2/#3 finds leader's WMS shipping_order!
        found_clusters = list(
            dict.fromkeys(
                str(r["cluster_id"]).strip()
                for r in sfa_orders_matched
                if r.get("cluster_id")
            )
        )
        if found_clusters and sfa_online:
            with contextlib.suppress(Exception):
                sib_rows = await dbs.query_rows(
                    "sfa",
                    """
                    SELECT cluster_id, order_id
                    FROM "order"
                    WHERE cluster_id = ANY(:cids)
                    ORDER BY cluster_position ASC NULLS LAST, id ASC
                    """,
                    {"cids": found_clusters},
                )
                for s in sib_rows:
                    cluster_members_map.setdefault(str(s["cluster_id"]), []).append(
                        str(s["order_id"])
                    )

        # 2c. Query WMS shipping_order by ALL link keys (source_order_id, shipping_order_id, tracking_code, DELI, recipient, driver)
        if wms_online:
            source_id_candidates: list[str] = list(
                dict.fromkeys(
                    [
                        *q.order_codes,
                        *q.deli_codes,
                        *(str(r["order_id"]).upper() for r in sfa_orders_matched if r.get("order_id")),
                        *(
                            oid.upper()
                            for sibs in cluster_members_map.values()
                            for oid in sibs
                        ),
                    ]
                )
            )
            snap_ship_ids: list[str] = []
            for r in sfa_orders_matched:
                for sid in _extract_snapshot_wms_shipment_ids(r.get("shipping_snapshot")):
                    if sid not in snap_ship_ids:
                        snap_ship_ids.append(sid)

            wms_tasks: list[Any] = []
            if source_id_candidates or snap_ship_ids or q.tracking_codes:
                wms_tasks.append(
                    dbs.query_rows(
                        "wms",
                        """
                        SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                               source_order_id, shipment_no, delivery_method, carrier_code,
                               carrier_service_code, carrier_service_name, tracking_code,
                               provider_order_code, shipping_assignee_id, recipient_name,
                               recipient_phone, delivery_address_snapshot, cod_amount,
                               shipping_fee, total_fee, status, provider_status,
                               provider_status_at, note, cancel_reason, "createdAt" AS created_at
                        FROM shipping_order
                        WHERE UPPER(source_order_id) = ANY(:src_ids)
                           OR shipping_order_id::text = ANY(:ship_ids)
                           OR UPPER(COALESCE(tracking_code, '')) = ANY(:trk_ids)
                           OR UPPER(COALESCE(provider_order_code, '')) = ANY(:trk_ids)
                        ORDER BY shipment_no DESC, id DESC
                        LIMIT 25
                        """,
                        {
                            "src_ids": source_id_candidates,
                            "ship_ids": snap_ship_ids,
                            "trk_ids": [t.upper() for t in q.tracking_codes],
                        },
                    )
                )
            if q.customer_search:
                wms_tasks.append(
                    dbs.query_rows(
                        "wms",
                        """
                        SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                               source_order_id, shipment_no, delivery_method, carrier_code,
                               carrier_service_code, carrier_service_name, tracking_code,
                               provider_order_code, shipping_assignee_id, recipient_name,
                               recipient_phone, delivery_address_snapshot, cod_amount,
                               shipping_fee, total_fee, status, provider_status,
                               provider_status_at, note, cancel_reason, "createdAt" AS created_at
                        FROM shipping_order
                        WHERE recipient_name ILIKE :kw
                        ORDER BY "createdAt" DESC
                        LIMIT 8
                        """,
                        {"kw": f"%{q.customer_search}%"},
                    )
                )
            if q.phone_numbers:
                wms_tasks.append(
                    dbs.query_rows(
                        "wms",
                        """
                        SELECT id, shipping_order_id::text AS shipping_order_id, company_id,
                               source_order_id, shipment_no, delivery_method, carrier_code,
                               carrier_service_code, carrier_service_name, tracking_code,
                               provider_order_code, shipping_assignee_id, recipient_name,
                               recipient_phone, delivery_address_snapshot, cod_amount,
                               shipping_fee, total_fee, status, provider_status,
                               provider_status_at, note, cancel_reason, "createdAt" AS created_at
                        FROM shipping_order
                        WHERE recipient_phone = ANY(:phones)
                        ORDER BY "createdAt" DESC
                        LIMIT 8
                        """,
                        {"phones": list(q.phone_numbers)},
                    )
                )
            if q.driver_filter:
                wms_tasks.append(
                    dbs.query_rows(
                        "wms",
                        """
                        SELECT so.id, so.shipping_order_id::text AS shipping_order_id, so.company_id,
                               so.source_order_id, so.shipment_no, so.delivery_method, so.carrier_code,
                               so.carrier_service_code, so.carrier_service_name, so.tracking_code,
                               so.provider_order_code, so.shipping_assignee_id, so.recipient_name,
                               so.recipient_phone, so.delivery_address_snapshot, so.cod_amount,
                               so.shipping_fee, so.total_fee, so.status, so.provider_status,
                               so.provider_status_at, so.note, so.cancel_reason, so."createdAt" AS created_at
                        FROM shipping_order so
                        INNER JOIN shipping_delivery_session sds
                                ON sds.shipping_order_id = so.shipping_order_id
                        WHERE sds.driver_name ILIKE :drv
                        ORDER BY sds."createdAt" DESC
                        LIMIT 8
                        """,
                        {"drv": f"%{q.driver_filter}%"},
                    )
                )

            if wms_tasks:
                wms_res = await asyncio.gather(*wms_tasks, return_exceptions=True)
                seen_sids: set[str] = set()
                for batch in wms_res:
                    if isinstance(batch, list):
                        for r in batch:
                            sid = str(r.get("shipping_order_id") or r.get("id"))
                            if sid not in seen_sids:
                                seen_sids.add(sid)
                                wms_shipments_matched.append(r)

        # 2d. Reverse-pull SFA orders if matched via tracking code / WMS recipient / driver!
        if wms_shipments_matched and sfa_online:
            existing_sfa_oids = {str(r["order_id"]).upper() for r in sfa_orders_matched if r.get("order_id")}
            missing_src_ids = list(
                dict.fromkeys(
                    str(r["source_order_id"]).upper()
                    for r in wms_shipments_matched
                    if r.get("source_order_id")
                    and str(r["source_order_id"]).upper() not in existing_sfa_oids
                    and not str(r["source_order_id"]).upper().startswith("DELI-")
                )
            )
            if missing_src_ids:
                with contextlib.suppress(Exception):
                    rev_rows = await dbs.query_rows(
                        "sfa",
                        """
                        SELECT o.order_id, o.order_uuid, o.cluster_id, o.cluster_position,
                               o.company_id, o.is_long_chau, o.warehouse_code, o.status,
                               o.shipping_amount, o.total_amount, o.customer_snapshot,
                               o.shipping_snapshot, o.created_by, o."createdAt" AS created_at,
                               st.sale_team_name
                        FROM "order" o
                        LEFT JOIN working_team wt ON wt.working_team_id = o.working_team_id
                        LEFT JOIN sale_team st ON st.sale_team_id = wt.sale_team_id
                        WHERE UPPER(o.order_id) = ANY(:oids)
                        ORDER BY o."createdAt" DESC
                        LIMIT 12
                        """,
                        {"oids": missing_src_ids},
                    )
                    sfa_orders_matched.extend(rev_rows)

        # Identify explicit requested codes not found anywhere (anti-hallucination!)
        found_order_ids = {str(r["order_id"]).upper() for r in sfa_orders_matched if r.get("order_id")}
        found_source_ids = {str(r["source_order_id"]).upper() for r in wms_shipments_matched if r.get("source_order_id")}
        found_tracking = {
            str(r.get("tracking_code") or "").upper() for r in wms_shipments_matched if r.get("tracking_code")
        }
        found_clusters_upper = {str(r.get("cluster_id") or "").upper() for r in sfa_orders_matched if r.get("cluster_id")}
        for code in (*q.order_codes, *q.deli_codes):
            if code.upper() not in found_order_ids and code.upper() not in found_source_ids:
                not_found_codes.append(code)
        for cls_code in q.cluster_codes:
            if cls_code.upper() not in found_clusters_upper:
                not_found_codes.append(cls_code)
        for trk in q.tracking_codes:
            if trk.upper() not in found_tracking:
                not_found_codes.append(trk)

    # 3. Also query unshipped APPROVED/SHIPPING SFA orders if requested or for overview context,
    #    OR run the full Cross-DB Stuck/Cumulative Shipping Audit when cutoff/stuck/IN_TRANSIT is requested!
    needs_stuck_audit = not (q.is_targeted_lookup or q.driver_filter) and (
        q.is_stuck_audit
        or q.cutoff_until_date is not None
        or q.from_date is not None
        or q.status_filter == "IN_TRANSIT"
    )
    stuck_shipping_audit: dict[str, Any] | None = None
    unshipped_approved_sfa: list[dict[str, Any]] = []
    if needs_stuck_audit:
        with contextlib.suppress(Exception):
            stuck_shipping_audit = await _fetch_stuck_shipping_audit(
                dbs,
                q=q,
                sfa_online=sfa_online,
                wms_online=wms_online,
            )
    elif sfa_online and (q.status_filter == "UNSHIPPED" or not q.is_targeted_lookup):
        with contextlib.suppress(Exception):
            unshipped_approved_sfa = await dbs.query_rows(
                "sfa",
                """
                SELECT order_id, company_id, status, total_amount,
                       customer_snapshot->>'customerName' AS customer_name,
                       shipping_snapshot->>'carrierCode' AS planned_carrier,
                       "createdAt" AS created_at
                FROM "order"
                WHERE status IN ('APPROVED', 'SHIPPING')
                  AND (
                      shipping_snapshot IS NULL
                      OR shipping_snapshot->'wmsShipments' IS NULL
                      OR jsonb_typeof(shipping_snapshot->'wmsShipments') <> 'array'
                      OR jsonb_array_length(shipping_snapshot->'wmsShipments') = 0
                  )
                ORDER BY "createdAt" DESC
                LIMIT 8
                """,
            )

    # 4. Enrich matched (or filtered recent) WMS shipments with delivery sessions, tracking events & human names
    shipments_to_enrich = wms_shipments_matched if (q.is_targeted_lookup or q.driver_filter) else filtered_recent_shipments[:6]
    sessions_by_id, events_by_id, pkgs_by_id = await _enrich_wms_shipments(dbs, shipments_to_enrich)

    user_ids: set[str] = set()
    for o in sfa_orders_matched:
        if o.get("created_by"):
            user_ids.add(str(o["created_by"]))
    for s in shipments_to_enrich:
        if s.get("shipping_assignee_id"):
            user_ids.add(str(s["shipping_assignee_id"]))
    for sess in sessions_by_id.values():
        if sess.get("driver_id"):
            user_ids.add(str(sess["driver_id"]))
    users_by_id = await _resolve_user_names(dbs, user_ids)

    matched_fused = (
        merge_order_and_wms_shipments(
            sfa_orders=sfa_orders_matched,
            wms_shipments=wms_shipments_matched,
            sessions_by_ship_id=sessions_by_id,
            events_by_ship_id=events_by_id,
            packages_by_ship_id=pkgs_by_id,
            users_by_id=users_by_id,
            cluster_members_by_cluster=cluster_members_map,
        )
        if (q.is_targeted_lookup or q.driver_filter)
        else []
    )
    if matched_fused:
        requested_set = {c.upper() for c in (*q.order_codes, *q.deli_codes)}
        if requested_set:
            matched_fused.sort(
                key=lambda rec: (
                    0 if str(rec.get("order_id") or "").upper() in requested_set else 1,
                    0 if rec.get("has_wms_shipment") else 1,
                )
            )
        else:
            def _latest_ts(rec: dict[str, Any]) -> tuple[str, int]:
                wms_block = (
                    rec.get("wms_shipment") if isinstance(rec.get("wms_shipment"), dict) else {}
                )
                ts_str = max(
                    _parse_sort_iso(wms_block.get("created_at")),
                    _parse_sort_iso(rec.get("order_created_at")),
                )
                return (ts_str, 1 if rec.get("has_wms_shipment") else 0)

            matched_fused.sort(key=_latest_ts, reverse=True)

    # Format carrier breakdown cleanly
    formatted_carriers: list[dict[str, Any]] = []
    total_all_sfa_shipments = sum(int(_num(r.get("total_shipments"))) for r in carrier_stats)
    for r in carrier_stats:
        cc = str(r.get("carrier_code") or "OTHER").upper()
        total_c = int(_num(r.get("total_shipments")))
        active_c = int(_num(r.get("active_shipments")))
        delivered_c = int(_num(r.get("delivered")))
        formatted_carriers.append(
            {
                "carrier_code": cc,
                "carrier_name": format_carrier_label(cc, r.get("delivery_method")),
                "delivery_method_vi": format_delivery_method(r.get("delivery_method")),
                "total_shipments": total_c,
                "share_pct": round((total_c / total_all_sfa_shipments) * 100, 1)
                if total_all_sfa_shipments > 0
                else 0.0,
                "active_shipments": active_c,
                "delivered": delivered_c,
                "in_transit": int(_num(r.get("in_transit"))),
                "created": int(_num(r.get("created"))),
                "picking_or_picked": int(_num(r.get("picking_or_picked"))),
                "delivery_failed": int(_num(r.get("delivery_failed"))),
                "returned": int(_num(r.get("returned"))),
                "cancelled": int(_num(r.get("cancelled"))),
                "delivered_rate_pct": round((delivered_c / active_c) * 100, 1) if active_c > 0 else 0.0,
                "active_fee_vnd": round(_num(r.get("active_fee_vnd"))),
                "avg_fee_vnd": round(_num(r.get("avg_fee_vnd"))),
                "total_cod_vnd": round(_num(r.get("total_cod_vnd"))),
            }
        )

    formatted_monthly = [
        {
            "month": str(r.get("month") or ""),
            "carrier_code": str(r.get("carrier_code") or ""),
            "carrier_name": format_carrier_label(r.get("carrier_code")),
            "shipments": int(_num(r.get("shipments"))),
            "delivered": int(_num(r.get("delivered"))),
            "in_progress": int(_num(r.get("in_progress"))),
            "total_fee_vnd": round(_num(r.get("total_fee_vnd"))),
        }
        for r in monthly_carrier[:16]
    ]
    formatted_company_carrier = [
        {
            "company_id": normalize_company_id(r.get("company_id")),
            "company_name": COMPANY_DISPLAY_NAMES.get(
                normalize_company_id(r.get("company_id")), str(r.get("company_id") or "")
            ),
            "carrier_code": str(r.get("carrier_code") or ""),
            "carrier_name": format_carrier_label(r.get("carrier_code")),
            "shipments": int(_num(r.get("shipments"))),
            "delivered": int(_num(r.get("delivered"))),
            "total_fee_vnd": round(_num(r.get("total_fee_vnd"))),
        }
        for r in company_carrier[:12]
    ]
    formatted_problems = [
        {
            "order_id": str(r.get("source_order_id") or ""),
            "company_id": normalize_company_id(r.get("company_id")),
            "carrier_name": format_carrier_label(r.get("carrier_code")),
            "tracking_code": r.get("tracking_code"),
            "wms_status_vi": format_shipping_status(r.get("status")),
            "recipient_name": r.get("recipient_name"),
            "total_fee_vnd": round(_num(r.get("total_fee"))),
            "created_at": _format_vn_datetime(r.get("created_at")),
        }
        for r in problem_shipments[:8]
    ]

    # Build recent sample list (for non-targeted overview / carrier-filtered list queries)
    recent_samples: list[dict[str, Any]] = []
    if not (q.is_targeted_lookup or q.driver_filter):
        for r in filtered_recent_shipments[:6]:
            sid = str(r.get("shipping_order_id") or "")
            sess = sessions_by_id.get(sid)
            evs = events_by_id.get(sid, [])
            sample_item: dict[str, Any] = {
                "order_id": str(r.get("source_order_id") or ""),
                "company_id": normalize_company_id(r.get("company_id")),
                "carrier_code": str(r.get("carrier_code") or ""),
                "carrier_name": format_carrier_label(r.get("carrier_code"), r.get("delivery_method")),
                "carrier_service_name": r.get("carrier_service_name") or None,
                "tracking_code": r.get("tracking_code") or None,
                "wms_status_vi": format_shipping_status(r.get("status")),
                "recipient_name": r.get("recipient_name") or None,
                "total_fee_vnd": round(_num(r.get("total_fee"))),
                "cod_amount_vnd": round(_num(r.get("cod_amount"))),
                "created_at": _format_vn_datetime(r.get("created_at")),
            }
            if sess:
                sample_item["driver_name"] = sess.get("driver_name") or None
                sample_item["received_by"] = sess.get("received_by") or None
            if evs:
                sample_item["latest_tracking"] = {
                    "event_at": _format_vn_datetime(evs[0].get("event_at")),
                    "location": evs[0].get("location") or None,
                    "description": evs[0].get("description") or None,
                }
            recent_samples.append({k: v for k, v in sample_item.items() if v is not None})

    # Assemble payload with targeted lookups FIRST so zero matched order details are ever truncated!
    payload: dict[str, Any] = {
        "database": "SFA × WMS Cross-DB Shipping Bridge (Live Read-Only)",
        "wms_live_connected": wms_online,
        "linkage_note": (
            "Đơn hàng SFA (mã SF-*, LC-*, LCO-*) kết nối trực tiếp sang bảng shipping_order của WMS "
            "qua mã đơn nguồn (source_order_id) và shippingOrderId trong shipping_snapshot.wmsShipments "
            "(đơn gộp cụm cluster_id dùng chung 1 vận đơn WMS của đơn đầu cụm). "
            "4 hình thức/đơn vị vận chuyển chính: Tự giao (Xe nội bộ Picare), Viettel Post, 247 Express và Giao chành xe."
        ),
    }

    if q.is_targeted_lookup or q.driver_filter:
        payload["matched_sfa_shipping_orders"] = matched_fused[:10]
        if not_found_codes:
            payload["not_found_codes"] = not_found_codes
        payload["sfa_carrier_breakdown"] = formatted_carriers
    elif stuck_shipping_audit is not None:
        # Put stuck/in-transit audit FIRST and keep payload super tight so 100+ rows fit with ZERO truncation!
        payload["stuck_shipping_audit"] = stuck_shipping_audit
        payload["total_sfa_wms_shipments"] = total_all_sfa_shipments
    else:
        payload["total_sfa_wms_shipments"] = total_all_sfa_shipments
        payload["sfa_carrier_breakdown"] = formatted_carriers
        if q.month_filter:
            payload["filtered_month"] = q.month_filter
            payload["monthly_by_carrier"] = [
                m for m in formatted_monthly if m["month"] == q.month_filter
            ] or formatted_monthly[:8]
        else:
            payload["monthly_by_carrier"] = formatted_monthly[:12]
        payload["company_by_carrier"] = formatted_company_carrier
        if driver_stats:
            payload["self_delivery_drivers"] = driver_stats
        if recent_samples:
            payload["recent_sfa_shipments"] = recent_samples
        if formatted_problems:
            payload["problem_shipments_failed_or_returned"] = formatted_problems
        if unshipped_approved_sfa:
            payload["approved_sfa_orders_without_wms_shipment"] = [
                {
                    "order_id": str(r.get("order_id") or ""),
                    "company_id": normalize_company_id(r.get("company_id")),
                    "order_status_vi": SFA_ORDER_STATUS_VI.get(
                        str(r.get("status") or "").upper(), str(r.get("status") or "")
                    ),
                    "customer_name": r.get("customer_name") or "Khách B2B",
                    "planned_carrier_name": (
                        format_carrier_label(r.get("planned_carrier"))
                        if r.get("planned_carrier")
                        else "Chưa chọn"
                    ),
                    "total_amount_vnd": round(_num(r.get("total_amount"))),
                    "created_at": _format_vn_datetime(r.get("created_at")),
                }
                for r in unshipped_approved_sfa[:6]
            ]

    if q.is_targeted_lookup or q.driver_filter:
        summary = (
            f"Đối chiếu {len(matched_fused)} đơn SFA ↔ WMS"
            + (f" ({len(not_found_codes)} mã không tồn tại)" if not_found_codes else "")
        )
    elif stuck_shipping_audit is not None:
        summary = (
            f"Đối chiếu {stuck_shipping_audit['sfa_shipping_total_count']} đơn SFA treo SHIPPING "
            f"& {stuck_shipping_audit['wms_in_transit_total_count']} vận đơn WMS IN_TRANSIT "
            f"({stuck_shipping_audit['filter_window']})"
        )
    else:
        summary = (
            f"{total_all_sfa_shipments:,} vận đơn SFA trên WMS "
            f"({len(formatted_carriers)} đơn vị vận chuyển)"
        ).replace(",", ".")

    return payload, summary
