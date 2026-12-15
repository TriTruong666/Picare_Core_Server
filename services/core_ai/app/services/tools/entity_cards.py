from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger
from app.services.tools.sfa_wms_shipping import (
    CARRIER_TRACKING_CODE_RE,
    SFA_CLUSTER_CODE_RE,
    SFA_ORDER_CODE_RE,
    WMS_DELI_CODE_RE,
    fetch_wms_shipping_map_for_sfa_orders,
    format_carrier_label,
    format_shipping_status,
)
from app.services.tools.supply_chain_bridge import (
    COMPANY_DISPLAY_NAMES,
    classify_warehouse,
    normalize_company_id,
)

logger = get_logger("core_ai.tools.entity_cards")

_VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

EntitySystem = Literal["OMS", "SFA", "OFFICE", "WMS"]
EntityType = Literal[
    "OMS_ORDER",
    "SFA_ORDER",
    "OFFICE_EXPENSE",
    "WMS_SKU",
    "WMS_TRANSFER",
    "WMS_SHIPMENT",
]
StatusTone = Literal["success", "warning", "danger", "info", "neutral"]

# Exact code matchers grounded in live Picare DB patterns
_SFA_CODE_RE = SFA_ORDER_CODE_RE
_SFA_CLUSTER_RE = SFA_CLUSTER_CODE_RE
_WMS_DELI_RE = WMS_DELI_CODE_RE
_OFFICE_APR_RE = re.compile(r"\b(APR-[A-Z0-9]{2,6}-\d{6}-\d{4,6})\b", re.IGNORECASE)
_WMS_TRANSFER_RE = re.compile(r"\b(WMSCK-\d{6}-\d{4,6})\b", re.IGNORECASE)
_WMS_SKU_RE = re.compile(r"\b([A-Z]{3,5}\d{3,6}(?:-[A-Z0-9]{1,3})?)\b")
_OMS_SHOPEE_RE = re.compile(r"\b(\d{6}[A-Z0-9]{8})\b")
_OMS_TIKTOK_RE = re.compile(r"\b(\d{16,20})\b")

_NON_SKU_TOKENS: frozenset[str] = frozenset({"SPF100", "UVB300", "UVA400"})

_OMS_ALLOWED_ROLES: frozenset[CanonicalRole] = frozenset(
    {"ceo", "admin", "finance", "sales", "marketing_ecom"}
)
_SFA_ALLOWED_ROLES: frozenset[CanonicalRole] = frozenset(
    {"ceo", "admin", "finance", "sales", "marketing_ecom"}
)
_OFFICE_EXPENSE_ALLOWED_ROLES: frozenset[CanonicalRole] = frozenset(
    {"ceo", "admin", "finance"}
)
_WMS_ALLOWED_ROLES: frozenset[CanonicalRole] = frozenset(
    {"ceo", "admin", "finance", "sales", "marketing_ecom", "operations"}
)

_WMS_TRANSFER_STATUS_MAP: dict[str, tuple[str, StatusTone]] = {
    "pending": ("Chờ duyệt chuyển kho", "warning"),
    "approved": ("Đã duyệt", "info"),
    "in_transit": ("Đang luân chuyển", "info"),
    "completed": ("Đã hoàn tất", "success"),
    "rejected": ("Từ chối", "danger"),
    "cancelled": ("Đã hủy", "danger"),
}

_WMS_SHIPPING_STATUS_MAP: dict[str, tuple[str, StatusTone]] = {
    "DRAFT": ("Bản nháp vận đơn", "neutral"),
    "CREATE_FAILED": ("Tạo vận đơn lỗi", "danger"),
    "CREATED": ("Mới tạo vận đơn", "warning"),
    "PICKING_UP": ("Đang lấy hàng", "info"),
    "PICKED_UP": ("Đã lấy hàng", "info"),
    "IN_TRANSIT": ("Đang vận chuyển", "info"),
    "DELIVERED": ("Đã giao thành công", "success"),
    "DELIVERY_FAILED": ("Giao thất bại", "danger"),
    "RETURNING": ("Đang chuyển hoàn", "warning"),
    "RETURNED": ("Đã hoàn trả", "danger"),
    "CANCELLED": ("Đã hủy", "danger"),
}

_SFA_STATUS_MAP: dict[str, tuple[str, StatusTone]] = {
    "PENDING": ("Chờ xử lý", "warning"),
    "SYNC_PENDING": ("Chờ đồng bộ", "warning"),
    "WAITING_FINANCE": ("Chờ duyệt tài chính", "warning"),
    "WAITING_ADMIN": ("Chờ duyệt quản trị", "warning"),
    "APPROVED": ("Đã duyệt", "info"),
    "SHIPPING": ("Đang giao hàng", "info"),
    "SHIPPED": ("Đã giao hàng", "info"),
    "COMPLETED": ("Hoàn thành", "success"),
    "INDEPENDENT_SALE": ("Bán lẻ trực tiếp", "success"),
    "RETURN_PROCESSING": ("Đang xử lý trả hàng", "warning"),
    "RETURN_COMPLETED": ("Đã hoàn tất trả hàng", "neutral"),
    "CANCEL_PENDING": ("Chờ hủy", "danger"),
    "CANCELLED": ("Đã hủy", "danger"),
}

_OFFICE_STATUS_MAP: dict[str, tuple[str, StatusTone]] = {
    "DRAFT": ("Bản nháp", "neutral"),
    "PENDING": ("Chờ phê duyệt", "warning"),
    "APPROVED": ("Đã duyệt chi", "info"),
    "PAID": ("Đã thanh toán", "success"),
    "REJECTED": ("Từ chối", "danger"),
    "CANCELLED": ("Đã hủy", "danger"),
}

_OMS_STATUS_MAP: dict[str, tuple[str, StatusTone]] = {
    "pending": ("Chờ xử lý", "warning"),
    "processing": ("Đang xử lý", "info"),
    "shipping": ("Đang vận chuyển", "info"),
    "shipped": ("Đã giao vận chuyển", "info"),
    "completed": ("Hoàn thành", "success"),
    "delivered": ("Đã giao", "success"),
    "cancelled": ("Đã hủy", "danger"),
    "returned": ("Hoàn hàng", "danger"),
}

_PAYMENT_METHOD_VI: dict[str, str] = {
    "BANK_TRANSFER": "Chuyển khoản",
    "COD": "Thu hộ (COD)",
    "CREDIT": "Công nợ",
    "CASH": "Tiền mặt",
}

_PAYMENT_STATUS_VI: dict[str, str] = {
    "UNPAID": "Chưa thu",
    "PARTIAL": "Thu một phần",
    "PAID": "Đã thanh toán",
    "WAIVED": "Miễn trừ",
}

_FORM_TYPE_VI: dict[str, str] = {
    "PAYMENT_REQUEST": "Đề xuất thanh toán",
    "ADVANCE_REQUEST": "Đề xuất tạm ứng",
    "SUPPLEMENTAL_PAYMENT_REQUEST": "Thanh toán bổ sung",
}


@dataclass(frozen=True)
class EntityLookupIntent:
    sfa_codes: tuple[str, ...] = ()
    sfa_cluster_codes: tuple[str, ...] = ()
    wms_deli_codes: tuple[str, ...] = ()
    wms_tracking_codes: tuple[str, ...] = ()
    office_codes: tuple[str, ...] = ()
    oms_codes: tuple[str, ...] = ()
    wms_transfer_codes: tuple[str, ...] = ()
    wms_sku_codes: tuple[str, ...] = ()
    list_sfa_filter: str | None = None  # "recent" | "waiting_finance" | "unpaid" | "completed"
    list_oms_filter: str | None = None  # "recent" | "shopee" | "tiktok" | "pending"
    list_office_filter: str | None = None  # "recent" | "pending" | "paid" | "over_budget"
    list_wms_filter: str | None = None  # "transfers_recent" | "transfers_pending" | "shipments_recent"

    @property
    def has_any(self) -> bool:
        return bool(
            self.sfa_codes
            or self.sfa_cluster_codes
            or self.wms_deli_codes
            or self.wms_tracking_codes
            or self.office_codes
            or self.oms_codes
            or self.wms_transfer_codes
            or self.wms_sku_codes
            or self.list_sfa_filter
            or self.list_oms_filter
            or self.list_office_filter
            or self.list_wms_filter
        )


@dataclass
class EntityCardExtractionResult:
    cards: list[dict[str, Any]] = field(default_factory=list)
    snapshot_text: str = ""


def _format_vnd(amount: Any) -> str:
    try:
        val = round(float(amount or 0))
    except (TypeError, ValueError):
        val = 0
    return f"{val:,}".replace(",", ".") + " ₫"


def _format_vn_datetime(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, datetime):
        dt = raw.astimezone(_VN_TZ) if raw.tzinfo else raw
        return dt.strftime("%d/%m/%Y %H:%M")
    text = str(raw).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        dt = parsed.astimezone(_VN_TZ) if parsed.tzinfo else parsed
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return text[:16]


def detect_entity_lookup_intent(message: str) -> EntityLookupIntent:
    """Detect whether the user is referencing specific OMS/SFA/Office records or listing items."""
    text = message.strip()
    lowered = " ".join(text.lower().split())

    sfa_codes = tuple(dict.fromkeys(m.upper() for m in _SFA_CODE_RE.findall(text)))
    sfa_cluster_codes = tuple(dict.fromkeys(m.upper() for m in _SFA_CLUSTER_RE.findall(text)))
    wms_deli_codes = tuple(dict.fromkeys(m.upper() for m in _WMS_DELI_RE.findall(text)))
    office_codes = tuple(dict.fromkeys(m.upper() for m in _OFFICE_APR_RE.findall(text)))
    wms_transfer_codes = tuple(dict.fromkeys(m.upper() for m in _WMS_TRANSFER_RE.findall(text)))
    oms_candidates = _OMS_SHOPEE_RE.findall(text) + _OMS_TIKTOK_RE.findall(text)
    oms_codes = tuple(dict.fromkeys(oms_candidates))
    wants_tracking_lookup = any(
        k in lowered
        for k in (
            "vận đơn",
            "van don",
            "mã vận đơn",
            "ma van don",
            "tracking",
            "viettel",
            "247",
            "đơn vị vận chuyển",
            "don vi van chuyen",
        )
    )
    cleaned_for_trk = _SFA_CODE_RE.sub(" ", _WMS_DELI_RE.sub(" ", _SFA_CLUSTER_RE.sub(" ", text)))
    wms_tracking_codes = (
        tuple(
            dict.fromkeys(
                t for t in CARRIER_TRACKING_CODE_RE.findall(cleaned_for_trk) if t not in oms_codes
            )
        )
        if wants_tracking_lookup
        else ()
    )

    # Extract explicit SKU codes when user asks to check/inspect a product or SKU
    sku_found: list[str] = []
    upper_text = text.upper()
    wants_sku_card = any(
        cue in lowered
        for cue in (
            "sku",
            "tồn kho",
            "ton kho",
            "còn hàng",
            "con hang",
            "kiểm tra",
            "kiem tra",
            "tra cứu",
            "tra cuu",
            "hạn dùng",
            "han dung",
            "cận date",
            "can date",
            "xả",
            "xa ",
            "bán chạy",
            "kho ",
        )
    )
    if wants_sku_card:
        for m in _WMS_SKU_RE.finditer(upper_text):
            tok = m.group(1)
            if tok in _NON_SKU_TOKENS:
                continue
            win = upper_text[max(0, m.start(1) - 6) : m.start(1) + len(tok) + 2]
            if any(
                win.startswith(p) or tok.startswith(p)
                for p in ("SF-", "LC-", "LCO-", "DELI-", "APR-", "WMSCK-", "COM00", "PO-")
            ):
                continue
            pack_m = re.match(r"^([A-Z]{3,5}\d{3,6})-(\d{1,2})$", tok)
            canonical_tok = pack_m.group(1) if (pack_m and tok != "EAP006-5") else tok
            if canonical_tok not in sku_found:
                sku_found.append(canonical_tok)
    wms_sku_codes = tuple(sku_found[:2])

    list_sfa_filter: str | None = None
    list_oms_filter: str | None = None
    list_office_filter: str | None = None
    list_wms_filter: str | None = None

    if not wms_transfer_codes:
        if any(
            k in lowered
            for k in (
                "phiếu chuyển kho",
                "phieu chuyen kho",
                "đơn chuyển kho",
                "don chuyen kho",
                "lệnh chuyển kho",
                "lenh chuyen kho",
                "chuyển kho gần nhất",
                "chuyển kho chờ duyệt",
            )
        ):
            list_wms_filter = (
                "transfers_pending"
                if any(k in lowered for k in ("chờ duyệt", "cho duyet", "pending"))
                else "transfers_recent"
            )
        elif any(
            k in lowered
            for k in (
                "vận đơn mới nhất",
                "van don moi nhat",
                "vận đơn gần nhất",
                "van don gan nhat",
                "tra cứu vận đơn",
                "tra cuu van don",
                "danh sách vận đơn",
                "danh sach van don",
            )
        ):
            list_wms_filter = "shipments_recent"

    # Only trigger list-mode entity cards when the user asks to inspect/list individual records
    # (never spam cards on aggregate revenue evaluation or strategy questions)
    wants_individual_items = any(
        cue in lowered
        for cue in (
            "xem đơn",
            "xem don",
            "tra cứu đơn",
            "tra cuu don",
            "kiểm tra đơn",
            "kiem tra don",
            "chi tiết đơn",
            "chi tiet don",
            "đơn mới nhất",
            "don moi nhat",
            "đơn gần nhất",
            "don gan nhat",
            "mấy đơn",
            "may don",
            "các đơn",
            "cac don",
            "danh sách đơn",
            "danh sach don",
            "đơn đang chờ",
            "don dang cho",
            "đơn chờ duyệt",
            "don cho duyet",
            "đề xuất chi",
            "de xuat chi",
            "đề xuất thanh toán",
            "de xuat thanh toan",
            "phiếu chi",
            "phieu chi",
            "đơn chi phí",
            "don chi phi",
            "chứng từ chi",
            "chung tu chi",
            "vượt ngân sách",
            "vuot ngan sach",
        )
    )

    if wants_individual_items:
        mentions_sfa = any(k in lowered for k in ("sfa", "b2b", "saleforce", "đơn bán", "don ban"))
        mentions_oms = any(
            k in lowered for k in ("oms", "shopee", "tiktok", "ecom", "haravan", "sàn")
        )
        mentions_office = any(
            k in lowered
            for k in (
                "office",
                "đề xuất chi",
                "de xuat chi",
                "phiếu chi",
                "phieu chi",
                "đơn chi phí",
                "don chi phi",
                "thanh toán",
                "thanh toan",
                "vượt ngân sách",
                "vuot ngan sach",
                "duyệt chi",
            )
        )

        if mentions_sfa and not sfa_codes:
            if any(k in lowered for k in ("chờ duyệt", "chờ tài chính", "waiting_finance")):
                list_sfa_filter = "waiting_finance"
            elif any(k in lowered for k in ("chưa thu", "công nợ", "nợ", "unpaid")):
                list_sfa_filter = "unpaid"
            elif any(k in lowered for k in ("hoàn thành", "completed")):
                list_sfa_filter = "completed"
            else:
                list_sfa_filter = "recent"

        if mentions_oms and not oms_codes:
            if "shopee" in lowered and "tiktok" not in lowered:
                list_oms_filter = "shopee"
            elif "tiktok" in lowered and "shopee" not in lowered:
                list_oms_filter = "tiktok"
            elif any(k in lowered for k in ("chờ", "pending")):
                list_oms_filter = "pending"
            else:
                list_oms_filter = "recent"

        if mentions_office and not office_codes:
            if any(k in lowered for k in ("vượt ngân sách", "over_budget")):
                list_office_filter = "over_budget"
            elif any(k in lowered for k in ("chờ duyệt", "đang chờ", "pending")):
                list_office_filter = "pending"
            elif any(k in lowered for k in ("đã thanh toán", "đã chi", "paid")):
                list_office_filter = "paid"
            else:
                list_office_filter = "recent"

    return EntityLookupIntent(
        sfa_codes=sfa_codes,
        sfa_cluster_codes=sfa_cluster_codes,
        wms_deli_codes=wms_deli_codes,
        wms_tracking_codes=wms_tracking_codes,
        office_codes=office_codes,
        oms_codes=oms_codes,
        wms_transfer_codes=wms_transfer_codes,
        wms_sku_codes=wms_sku_codes,
        list_sfa_filter=list_sfa_filter,
        list_oms_filter=list_oms_filter,
        list_office_filter=list_office_filter,
        list_wms_filter=list_wms_filter,
    )


async def _fetch_sfa_cards(
    dbs: ExternalDbRegistry,
    *,
    codes: tuple[str, ...],
    cluster_codes: tuple[str, ...] = (),
    list_filter: str | None,
) -> list[dict[str, Any]]:
    if codes or cluster_codes:
        rows = await dbs.query_rows(
            "sfa",
            """
            SELECT o.order_id, o.order_uuid, o.cluster_id, o.company_id, o.status,
                   o.total_amount, o.shipping_amount, o.returned_amount,
                   o.warehouse_code, o.is_long_chau, o."createdAt" AS created_at,
                   o.customer_snapshot, o.shipping_snapshot,
                   o.customer_snapshot->>'customerName' AS customer_name,
                   o.customer_snapshot->>'ebizCustomerCode' AS customer_code,
                   p.payment_method, p.status AS payment_status,
                   p.amount_collected, p.outstanding_amount
            FROM "order" o
            LEFT JOIN payment p ON p.order_id = o.order_id
            WHERE UPPER(o.order_id) = ANY(:codes)
               OR UPPER(COALESCE(o.cluster_id, '')) = ANY(:cids)
            ORDER BY o."createdAt" DESC
            LIMIT 4
            """,
            {"codes": list(codes), "cids": list(cluster_codes)},
        )
    elif list_filter:
        where_extra = ""
        if list_filter == "waiting_finance":
            where_extra = "WHERE o.status = 'WAITING_FINANCE'"
        elif list_filter == "unpaid":
            where_extra = "WHERE COALESCE(p.outstanding_amount, 0) > 0 AND o.status <> 'CANCELLED'"
        elif list_filter == "completed":
            where_extra = "WHERE o.status IN ('COMPLETED', 'INDEPENDENT_SALE')"
        rows = await dbs.query_rows(
            "sfa",
            f"""
            SELECT o.order_id, o.order_uuid, o.cluster_id, o.company_id, o.status,
                   o.total_amount, o.shipping_amount, o.returned_amount,
                   o.warehouse_code, o.is_long_chau, o."createdAt" AS created_at,
                   o.customer_snapshot, o.shipping_snapshot,
                   o.customer_snapshot->>'customerName' AS customer_name,
                   o.customer_snapshot->>'ebizCustomerCode' AS customer_code,
                   p.payment_method, p.status AS payment_status,
                   p.amount_collected, p.outstanding_amount
            FROM "order" o
            LEFT JOIN payment p ON p.order_id = o.order_id
            {where_extra}
            ORDER BY o."createdAt" DESC
            LIMIT 3
            """,
        )
    else:
        return []

    if not rows:
        return []

    order_ids = [str(r["order_id"]) for r in rows]
    detail_rows, wms_ship_map = await asyncio.gather(
        dbs.query_rows(
            "sfa",
            """
            SELECT order_id,
                   COALESCE(product_snapshot->>'productName', product_id) AS product_name,
                   COALESCE(product_snapshot->>'skuCode', product_id) AS sku,
                   COALESCE(quantity, 0) AS qty
            FROM order_detail
            WHERE order_id = ANY(:order_ids) AND is_gift IS DISTINCT FROM TRUE
            ORDER BY id ASC
            """,
            {"order_ids": order_ids},
        ),
        fetch_wms_shipping_map_for_sfa_orders(dbs, rows),
    )
    items_by_order: dict[str, list[dict[str, Any]]] = {}
    for d in detail_rows:
        oid = str(d["order_id"])
        items_by_order.setdefault(oid, []).append(
            {
                "name": str(d.get("product_name") or "Sản phẩm"),
                "sku": str(d.get("sku") or ""),
                "qty": int(d.get("qty") or 0),
            }
        )

    cards: list[dict[str, Any]] = []
    for r in rows:
        oid = str(r["order_id"])
        raw_status = str(r.get("status") or "PENDING")
        status_label, status_tone = _SFA_STATUS_MAP.get(raw_status, (raw_status, "neutral"))
        pm = _PAYMENT_METHOD_VI.get(str(r.get("payment_method") or ""), "")
        ps = _PAYMENT_STATUS_VI.get(str(r.get("payment_status") or ""), "")
        payment_display = " · ".join(part for part in (pm, ps) if part) or "Chưa cập nhật"
        all_items = items_by_order.get(oid, [])

        meta_rows = [
            {"label": "Thanh toán", "value": payment_display},
        ]
        if r.get("warehouse_code"):
            meta_rows.append({"label": "Kho xuất", "value": str(r["warehouse_code"])})

        # Enrich SFA order card with live WMS shipping carrier & tracking!
        fused_ship = wms_ship_map.get(oid.upper())
        wms_ship = (
            fused_ship.get("wms_shipment")
            if isinstance(fused_ship, dict) and isinstance(fused_ship.get("wms_shipment"), dict)
            else None
        )
        if wms_ship:
            carrier_val = str(wms_ship.get("carrier_name") or format_carrier_label(wms_ship.get("carrier_code")))
            svc = wms_ship.get("carrier_service_name")
            sess = wms_ship.get("self_delivery_session")
            if svc:
                carrier_val = f"{carrier_val} ({svc})"
            elif isinstance(sess, dict) and sess.get("driver_name"):
                carrier_val = f"{carrier_val} · {sess['driver_name']}"
            meta_rows.append({"label": "Đơn vị vận chuyển", "value": carrier_val})
            trk = str(wms_ship.get("tracking_code") or "").strip()
            if trk:
                meta_rows.append({"label": "Mã vận đơn", "value": trk})
            if wms_ship.get("wms_status_vi"):
                meta_rows.append({"label": "Trạng thái giao vận", "value": str(wms_ship["wms_status_vi"])})
        else:
            ship_snap = r.get("shipping_snapshot") if isinstance(r.get("shipping_snapshot"), dict) else {}
            planned_cc = str(ship_snap.get("carrierCode") or "").strip().upper()
            if planned_cc:
                meta_rows.append(
                    {
                        "label": "Đơn vị vận chuyển",
                        "value": f"{format_carrier_label(planned_cc)} (chưa tạo vận đơn WMS)",
                    }
                )

        outstanding = float(r.get("outstanding_amount") or 0)
        if outstanding > 0:
            meta_rows.append({"label": "Còn phải thu", "value": _format_vnd(outstanding)})

        cards.append(
            {
                "kind": "entity_card",
                "system": "SFA",
                "entity_type": "SFA_ORDER",
                "entity_id": oid,
                "code": oid,
                "title": str(r.get("customer_name") or "Khách hàng B2B"),
                "subtitle": (
                    f"Mã KH {r['customer_code']} · Saleforce B2B"
                    if r.get("customer_code")
                    else "Picare Saleforce B2B"
                ),
                "status": raw_status,
                "status_label": status_label,
                "status_tone": status_tone,
                "amount_vnd": float(r.get("total_amount") or 0),
                "amount_formatted": _format_vnd(r.get("total_amount")),
                "created_at": _format_vn_datetime(r.get("created_at")),
                "deep_link_path": f"/dashboard/orders/{oid}",
                "meta_rows": meta_rows,
                "line_items": all_items[:3],
                "total_items_count": len(all_items),
                "extra_badge": "Long Châu" if r.get("is_long_chau") else None,
            }
        )
    return cards


async def _fetch_oms_cards(
    dbs: ExternalDbRegistry,
    *,
    codes: tuple[str, ...],
    list_filter: str | None,
) -> list[dict[str, Any]]:
    if codes:
        rows = await dbs.query_rows(
            "oms",
            """
            SELECT id, order_id, platform, shop_name, status, carrier_status,
                   total_price, total_discount_price, tracking_number, sale_date, customer_name
            FROM ecom_orders
            WHERE order_id = ANY(:codes)
            ORDER BY sale_date DESC NULLS LAST
            LIMIT 4
            """,
            {"codes": list(codes)},
        )
    elif list_filter:
        where_extra = ""
        if list_filter == "shopee":
            where_extra = "WHERE LOWER(platform) = 'shopee'"
        elif list_filter == "tiktok":
            where_extra = "WHERE LOWER(platform) = 'tiktok'"
        elif list_filter == "pending":
            where_extra = "WHERE LOWER(status) = 'pending'"
        rows = await dbs.query_rows(
            "oms",
            f"""
            SELECT id, order_id, platform, shop_name, status, carrier_status,
                   total_price, total_discount_price, tracking_number, sale_date, customer_name
            FROM ecom_orders
            {where_extra}
            ORDER BY sale_date DESC NULLS LAST
            LIMIT 3
            """,
        )
    else:
        return []

    if not rows:
        return []

    order_ids = [str(r["order_id"]) for r in rows]
    detail_rows = await dbs.query_rows(
        "oms",
        """
        SELECT order_id, sku, product_name, COALESCE(qty, 0) AS qty
        FROM ecom_order_details
        WHERE order_id = ANY(:order_ids)
        ORDER BY id ASC
        """,
        {"order_ids": order_ids},
    )
    items_by_order: dict[str, list[dict[str, Any]]] = {}
    for d in detail_rows:
        oid = str(d["order_id"])
        items_by_order.setdefault(oid, []).append(
            {
                "name": str(d.get("product_name") or d.get("sku") or "Sản phẩm"),
                "sku": str(d.get("sku") or ""),
                "qty": int(d.get("qty") or 0),
            }
        )

    cards: list[dict[str, Any]] = []
    for r in rows:
        oid = str(r["order_id"])
        platform_raw = str(r.get("platform") or "shopee").lower()
        platform_label = (
            "Shopee"
            if platform_raw == "shopee"
            else "TikTok Shop"
            if platform_raw == "tiktok"
            else platform_raw.capitalize()
        )
        route_platform = (
            platform_raw if platform_raw in {"shopee", "tiktok", "haravan"} else "shopee"
        )
        raw_status = str(r.get("status") or "pending").lower()
        status_label, status_tone = _OMS_STATUS_MAP.get(raw_status, (raw_status, "neutral"))
        all_items = items_by_order.get(oid, [])

        meta_rows = [
            {"label": "Gian hàng", "value": str(r.get("shop_name") or platform_label)},
        ]
        if r.get("carrier_status"):
            meta_rows.append({"label": "Vận chuyển", "value": str(r["carrier_status"])})
        if r.get("tracking_number"):
            meta_rows.append({"label": "Mã vận đơn", "value": str(r["tracking_number"])})

        cards.append(
            {
                "kind": "entity_card",
                "system": "OMS",
                "entity_type": "OMS_ORDER",
                "entity_id": oid,
                "code": oid,
                "title": str(r.get("shop_name") or f"Đơn hàng {platform_label}"),
                "subtitle": (
                    f"{platform_label} · KH {r['customer_name']}"
                    if r.get("customer_name")
                    else platform_label
                ),
                "status": raw_status.upper(),
                "status_label": status_label,
                "status_tone": status_tone,
                "amount_vnd": float(r.get("total_price") or 0),
                "amount_formatted": _format_vnd(r.get("total_price")),
                "created_at": _format_vn_datetime(r.get("sale_date")),
                "deep_link_path": f"/dashboard/{route_platform}/orders?search={oid}",
                "meta_rows": meta_rows,
                "line_items": all_items[:3],
                "total_items_count": len(all_items),
                "extra_badge": platform_label,
            }
        )
    return cards


async def _fetch_office_expense_cards(
    dbs: ExternalDbRegistry,
    *,
    codes: tuple[str, ...],
    list_filter: str | None,
) -> list[dict[str, Any]]:
    if codes:
        rows = await dbs.query_rows(
            "office",
            """
            SELECT e.expense_id, e.approval_id, a.approval_code, a.form_type,
                   e.purpose, e.total_amount, e.currency, e.status, e.budget_status,
                   e.vendor_name, e.brand_code, e.payment_due_date, e.paid_at, e.created_at,
                   d.department_name, m.full_name AS requester_name
            FROM expense_requests e
            LEFT JOIN approvals a ON a.approval_id = e.approval_id
            LEFT JOIN departments d ON d.department_id = e.department_id
            LEFT JOIN members m ON m.member_id = e.requester_member_id
            WHERE UPPER(COALESCE(a.approval_code, '')) = ANY(:codes)
            ORDER BY e.id DESC
            LIMIT 4
            """,
            {"codes": list(codes)},
        )
    elif list_filter:
        where_extra = ""
        if list_filter == "over_budget":
            where_extra = "WHERE e.budget_status = 'OVER_BUDGET'"
        elif list_filter == "pending":
            where_extra = "WHERE e.status = 'PENDING'"
        elif list_filter == "paid":
            where_extra = "WHERE e.status = 'PAID'"
        rows = await dbs.query_rows(
            "office",
            f"""
            SELECT e.expense_id, e.approval_id, a.approval_code, a.form_type,
                   e.purpose, e.total_amount, e.currency, e.status, e.budget_status,
                   e.vendor_name, e.brand_code, e.payment_due_date, e.paid_at, e.created_at,
                   d.department_name, m.full_name AS requester_name
            FROM expense_requests e
            LEFT JOIN approvals a ON a.approval_id = e.approval_id
            LEFT JOIN departments d ON d.department_id = e.department_id
            LEFT JOIN members m ON m.member_id = e.requester_member_id
            {where_extra}
            ORDER BY e.id DESC
            LIMIT 3
            """,
        )
    else:
        return []

    cards: list[dict[str, Any]] = []
    for r in rows:
        approval_id = str(r.get("approval_id") or r.get("expense_id") or "")
        code = str(r.get("approval_code") or f"EXP-{approval_id[:8]}")
        raw_status = str(r.get("status") or "PENDING")
        status_label, status_tone = _OFFICE_STATUS_MAP.get(raw_status, (raw_status, "neutral"))
        form_label = _FORM_TYPE_VI.get(str(r.get("form_type") or ""), "Đề xuất chi phí")
        dept_part = str(r.get("department_name") or "Picare Office")
        req_part = str(r.get("requester_name") or "")

        meta_rows = [{"label": "Loại phiếu", "value": form_label}]
        if r.get("vendor_name"):
            meta_rows.append({"label": "Nhà cung cấp", "value": str(r["vendor_name"])})
        if r.get("payment_due_date"):
            meta_rows.append({"label": "Hạn thanh toán", "value": str(r["payment_due_date"])})

        extra_badge = (
            "Vượt ngân sách" if str(r.get("budget_status") or "") == "OVER_BUDGET" else None
        )
        cards.append(
            {
                "kind": "entity_card",
                "system": "OFFICE",
                "entity_type": "OFFICE_EXPENSE",
                "entity_id": approval_id,
                "code": code,
                "title": str(r.get("purpose") or form_label),
                "subtitle": f"{dept_part} · {req_part}" if req_part else dept_part,
                "status": raw_status,
                "status_label": status_label,
                "status_tone": status_tone,
                "amount_vnd": float(r.get("total_amount") or 0),
                "amount_formatted": _format_vnd(r.get("total_amount")),
                "created_at": _format_vn_datetime(r.get("created_at")),
                "deep_link_path": f"/dashboard/finance/approvals/{approval_id}",
                "meta_rows": meta_rows,
                "line_items": [],
                "total_items_count": 0,
                "extra_badge": extra_badge,
            }
        )
    return cards


async def _fetch_wms_sku_cards(
    dbs: ExternalDbRegistry,
    *,
    sku_codes: tuple[str, ...],
) -> list[dict[str, Any]]:
    if not sku_codes or not dbs.is_configured("wms"):
        return []
    rows = await dbs.query_rows(
        "wms",
        """
        SELECT COALESCE(s.company_id, 'PIC') AS company_id,
               UPPER(TRIM(s.sku_code)) AS sku_code,
               COALESCE(MAX(p.product_name), MAX(s.product_name), UPPER(TRIM(s.sku_code))) AS product_name,
               COALESCE(MAX(b.brand_name), MAX(p.brand_id), '') AS brand_name,
               s.warehouse_code,
               MAX(w.sale_channel) AS sale_channel,
               ROUND(SUM(GREATEST(COALESCE(s.qty, 0), 0))::numeric, 1) AS on_hand_qty,
               ROUND(SUM(GREATEST(COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS reserved_qty,
               ROUND(SUM(GREATEST(COALESCE(s.qty, 0) - COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS available_qty,
               MIN(s.expired_date::date) FILTER (WHERE s.expired_date < '2100-01-01'::timestamptz AND COALESCE(s.qty, 0) > 0) AS earliest_expiry
        FROM stock s
        LEFT JOIN warehouse w
               ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
        LEFT JOIN product p
               ON p.company_id = s.company_id AND UPPER(TRIM(p.sku)) = UPPER(TRIM(s.sku_code))
        LEFT JOIN brand b
               ON b.brand_code = p.brand_id
        WHERE UPPER(TRIM(s.sku_code)) = ANY(:skus)
          AND (COALESCE(s.qty, 0) > 0 OR COALESCE(s.reserved_qty, 0) > 0)
        GROUP BY 1, 2, s.warehouse_code
        ORDER BY available_qty DESC NULLS LAST
        """,
        {"skus": list(sku_codes)},
    )
    if not rows:
        return []

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        cid = normalize_company_id(r.get("company_id"))
        sku = str(r.get("sku_code") or "")
        key = (cid, sku)
        slot = by_key.setdefault(
            key,
            {
                "company_id": cid,
                "sku_code": sku,
                "product_name": str(r.get("product_name") or sku),
                "brand_name": str(r.get("brand_name") or ""),
                "sellable_avail": 0.0,
                "online_avail": 0.0,
                "main_avail": 0.0,
                "b2b_avail": 0.0,
                "reserved": 0.0,
                "non_sellable": 0.0,
                "earliest_expiry": None,
                "line_items": [],
            },
        )
        role, is_sellable = classify_warehouse(
            r.get("warehouse_code"), sale_channel=r.get("sale_channel")
        )
        avail = float(r.get("available_qty") or 0)
        on_hand = float(r.get("on_hand_qty") or 0)
        res = float(r.get("reserved_qty") or 0)
        if is_sellable:
            slot["sellable_avail"] += avail
            slot["reserved"] += res
            if role == "ECOM_FULFILLMENT":
                slot["online_avail"] += avail
            elif role == "MAIN_STORAGE":
                slot["main_avail"] += avail
            elif role == "B2B_CHANNEL":
                slot["b2b_avail"] += avail
            exp = r.get("earliest_expiry")
            if exp and (slot["earliest_expiry"] is None or str(exp) < str(slot["earliest_expiry"])):
                slot["earliest_expiry"] = str(exp)
            slot["line_items"].append(
                {
                    "name": f"{r.get('warehouse_code')} ({role})",
                    "sku": sku,
                    "qty": int(round(avail)),
                }
            )
        else:
            slot["non_sellable"] += on_hand

    cards: list[dict[str, Any]] = []
    today_iso = datetime.now(_VN_TZ).date()
    for slot in sorted(by_key.values(), key=lambda x: -x["sellable_avail"])[:2]:
        avail_int = int(round(slot["sellable_avail"]))
        exp_str = slot["earliest_expiry"]
        status = "HEALTHY"
        status_label = "Sẵn sàng xuất"
        status_tone: StatusTone = "success"
        if avail_int <= 0:
            status = "OUT_OF_STOCK"
            status_label = "Hết tồn khả dụng"
            status_tone = "danger"
        elif exp_str:
            try:
                days_left = (datetime.fromisoformat(exp_str).date() - today_iso).days
                if days_left < 0:
                    status, status_label, status_tone = "EXPIRED", "Có lô hết hạn", "danger"
                elif days_left <= 90:
                    status, status_label, status_tone = "URGENT_FEFO", f"Cận hạn {days_left}N", "danger"
                elif days_left <= 180:
                    status, status_label, status_tone = "WARNING_FEFO", f"Cận hạn {days_left}N", "warning"
            except ValueError:
                pass

        comp_label = COMPANY_DISPLAY_NAMES.get(slot["company_id"], slot["company_id"])
        meta_rows = [
            {
                "label": "Kho Tổng / Online / Sỉ",
                "value": f"{int(round(slot['main_avail'])):,} / {int(round(slot['online_avail'])):,} / {int(round(slot['b2b_avail'])):,}".replace(",", "."),
            },
            {
                "label": "Hạn dùng sớm nhất",
                "value": exp_str or "Chưa ghi nhận hạn",
            },
        ]
        if slot["reserved"] > 0:
            meta_rows.append(
                {
                    "label": "Đang giữ chỗ",
                    "value": f"{int(round(slot['reserved'])):,} đv".replace(",", "."),
                }
            )
        extra_badge = (
            f"Riêng kho đổi trả/hủy: {int(round(slot['non_sellable'])):,} đv".replace(",", ".")
            if slot["non_sellable"] > 0
            else None
        )
        cards.append(
            {
                "kind": "entity_card",
                "system": "WMS",
                "entity_type": "WMS_SKU",
                "entity_id": f"{slot['company_id']}:{slot['sku_code']}",
                "code": slot["sku_code"],
                "title": slot["product_name"],
                "subtitle": f"{comp_label} · {slot['brand_name']}" if slot["brand_name"] else comp_label,
                "status": status,
                "status_label": status_label,
                "status_tone": status_tone,
                "amount_vnd": float(avail_int),
                "amount_formatted": f"{avail_int:,} đv khả dụng".replace(",", "."),
                "created_at": f"FEFO: {exp_str}" if exp_str else "WMS Live",
                "deep_link_path": f"/wms/stocks?search={slot['sku_code']}",
                "meta_rows": meta_rows,
                "line_items": slot["line_items"][:5],
                "total_items_count": len(slot["line_items"]),
                "extra_badge": extra_badge,
            }
        )
    return cards


async def _fetch_wms_ops_cards(
    dbs: ExternalDbRegistry,
    *,
    transfer_codes: tuple[str, ...],
    shipment_source_codes: tuple[str, ...] = (),
    tracking_codes: tuple[str, ...] = (),
    list_filter: str | None,
) -> list[dict[str, Any]]:
    if not dbs.is_configured("wms"):
        return []
    cards: list[dict[str, Any]] = []
    if transfer_codes or list_filter in {"transfers_recent", "transfers_pending"}:
        if transfer_codes:
            rows = await dbs.query_rows(
                "wms",
                """
                SELECT transfer_id::text, code, company_id, from_warehouse_code,
                       to_warehouse_code, status, item_count, total_quantity,
                       created_by_name, "createdAt" AS created_at
                FROM warehouse_transfer
                WHERE UPPER(code) = ANY(:codes)
                ORDER BY id DESC
                LIMIT 3
                """,
                {"codes": list(transfer_codes)},
            )
        else:
            where_sql = "WHERE status = 'pending'" if list_filter == "transfers_pending" else ""
            rows = await dbs.query_rows(
                "wms",
                f"""
                SELECT transfer_id::text, code, company_id, from_warehouse_code,
                       to_warehouse_code, status, item_count, total_quantity,
                       created_by_name, "createdAt" AS created_at
                FROM warehouse_transfer
                {where_sql}
                ORDER BY id DESC
                LIMIT 3
                """,
            )
        for r in rows:
            raw_st = str(r.get("status") or "pending").lower()
            st_label, st_tone = _WMS_TRANSFER_STATUS_MAP.get(raw_st, (raw_st, "neutral"))
            qty = int(round(float(r.get("total_quantity") or 0)))
            cid = normalize_company_id(r.get("company_id"))
            cards.append(
                {
                    "kind": "entity_card",
                    "system": "WMS",
                    "entity_type": "WMS_TRANSFER",
                    "entity_id": str(r.get("transfer_id") or r.get("code") or ""),
                    "code": str(r.get("code") or ""),
                    "title": f"{r.get('from_warehouse_code')} → {r.get('to_warehouse_code')}",
                    "subtitle": f"{COMPANY_DISPLAY_NAMES.get(cid, cid)} · {int(r.get('item_count') or 0)} dòng hàng",
                    "status": raw_st.upper(),
                    "status_label": st_label,
                    "status_tone": st_tone,
                    "amount_vnd": float(qty),
                    "amount_formatted": f"{qty:,} đv".replace(",", "."),
                    "created_at": _format_vn_datetime(r.get("created_at")),
                    "deep_link_path": f"/wms/transfers/{r.get('transfer_id')}",
                    "meta_rows": [
                        {"label": "Người tạo", "value": str(r.get("created_by_name") or "Hệ thống WMS")},
                        {"label": "Pháp nhân", "value": COMPANY_DISPLAY_NAMES.get(cid, cid)},
                    ],
                    "line_items": [],
                    "total_items_count": int(r.get("item_count") or 0),
                    "extra_badge": None,
                }
            )
    if shipment_source_codes or tracking_codes or list_filter == "shipments_recent":
        if shipment_source_codes or tracking_codes:
            rows = await dbs.query_rows(
                "wms",
                """
                SELECT shipping_order_id::text, source_order_id, company_id,
                       delivery_method, carrier_code, carrier_service_name,
                       tracking_code, status, total_fee, cod_amount,
                       recipient_name, "createdAt" AS created_at
                FROM shipping_order
                WHERE UPPER(source_order_id) = ANY(:src_codes)
                   OR UPPER(COALESCE(tracking_code, '')) = ANY(:trk_codes)
                   OR UPPER(COALESCE(provider_order_code, '')) = ANY(:trk_codes)
                ORDER BY CASE WHEN status = 'CANCELLED' THEN 1 ELSE 0 END, shipment_no DESC, id DESC
                LIMIT 3
                """,
                {
                    "src_codes": list(shipment_source_codes),
                    "trk_codes": list(tracking_codes),
                },
            )
        else:
            rows = await dbs.query_rows(
                "wms",
                """
                SELECT shipping_order_id::text, source_order_id, company_id,
                       delivery_method, carrier_code, carrier_service_name,
                       tracking_code, status, total_fee, cod_amount,
                       recipient_name, "createdAt" AS created_at
                FROM shipping_order
                ORDER BY id DESC
                LIMIT 3
                """,
            )
        for r in rows:
            raw_st = str(r.get("status") or "CREATED").upper()
            st_label, st_tone = _WMS_SHIPPING_STATUS_MAP.get(
                raw_st, (format_shipping_status(raw_st), "neutral")
            )
            cid = normalize_company_id(r.get("company_id"))
            carrier_vi = format_carrier_label(r.get("carrier_code"), r.get("delivery_method"))
            if r.get("carrier_service_name"):
                carrier_vi = f"{carrier_vi} ({r['carrier_service_name']})"
            meta_rows = [
                {"label": "Đơn nguồn SFA", "value": str(r.get("source_order_id") or "")},
                {"label": "Đơn vị vận chuyển", "value": carrier_vi},
            ]
            if r.get("tracking_code"):
                meta_rows.append({"label": "Mã vận đơn", "value": str(r["tracking_code"])})
            cod = float(r.get("cod_amount") or 0)
            if cod > 0:
                meta_rows.append({"label": "Thu hộ (COD)", "value": _format_vnd(cod)})
            cards.append(
                {
                    "kind": "entity_card",
                    "system": "WMS",
                    "entity_type": "WMS_SHIPMENT",
                    "entity_id": str(r.get("shipping_order_id") or ""),
                    "code": str(r.get("tracking_code") or r.get("source_order_id") or ""),
                    "title": f"Vận đơn {format_carrier_label(r.get('carrier_code'), r.get('delivery_method'))} · {r.get('source_order_id')}",
                    "subtitle": f"{COMPANY_DISPLAY_NAMES.get(cid, cid)} · {r.get('recipient_name') or 'Khách B2B'}",
                    "status": raw_st,
                    "status_label": st_label,
                    "status_tone": st_tone,
                    "amount_vnd": float(r.get("total_fee") or 0),
                    "amount_formatted": _format_vnd(r.get("total_fee")),
                    "created_at": _format_vn_datetime(r.get("created_at")),
                    "deep_link_path": f"/wms/shipping/{r.get('shipping_order_id')}",
                    "meta_rows": meta_rows,
                    "line_items": [],
                    "total_items_count": 0,
                    "extra_badge": None,
                }
            )
    return cards


async def extract_entity_cards(
    message: str,
    *,
    dbs: ExternalDbRegistry | None,
    effective_role: CanonicalRole,
) -> EntityCardExtractionResult:
    """Fetch RBAC-checked OMS/SFA/Office entity cards + concise grounding snapshot."""
    if dbs is None:
        return EntityCardExtractionResult()

    intent = detect_entity_lookup_intent(message)
    if not intent.has_any:
        return EntityCardExtractionResult()

    tasks: list[Any] = []
    if (
        intent.sfa_codes or intent.sfa_cluster_codes or intent.list_sfa_filter
    ) and effective_role in _SFA_ALLOWED_ROLES:
        tasks.append(
            _fetch_sfa_cards(
                dbs,
                codes=intent.sfa_codes,
                cluster_codes=intent.sfa_cluster_codes,
                list_filter=intent.list_sfa_filter,
            )
        )
    if (intent.oms_codes or intent.list_oms_filter) and effective_role in _OMS_ALLOWED_ROLES:
        tasks.append(
            _fetch_oms_cards(
                dbs, codes=intent.oms_codes, list_filter=intent.list_oms_filter
            )
        )
    if (
        intent.office_codes or intent.list_office_filter
    ) and effective_role in _OFFICE_EXPENSE_ALLOWED_ROLES:
        tasks.append(
            _fetch_office_expense_cards(
                dbs, codes=intent.office_codes, list_filter=intent.list_office_filter
            )
        )
    if intent.wms_sku_codes and effective_role in _WMS_ALLOWED_ROLES:
        tasks.append(_fetch_wms_sku_cards(dbs, sku_codes=intent.wms_sku_codes))
    if (
        intent.wms_transfer_codes
        or intent.wms_deli_codes
        or intent.wms_tracking_codes
        or intent.list_wms_filter
        or (intent.sfa_codes and effective_role == "operations")
    ) and effective_role in _WMS_ALLOWED_ROLES:
        tasks.append(
            _fetch_wms_ops_cards(
                dbs,
                transfer_codes=intent.wms_transfer_codes,
                shipment_source_codes=(
                    (*intent.wms_deli_codes, *intent.sfa_codes)
                    if effective_role == "operations"
                    else intent.wms_deli_codes
                ),
                tracking_codes=intent.wms_tracking_codes,
                list_filter=intent.list_wms_filter,
            )
        )

    if not tasks:
        return EntityCardExtractionResult()

    gathered = await asyncio.gather(*tasks, return_exceptions=True)
    all_cards: list[dict[str, Any]] = []
    for item in gathered:
        if isinstance(item, BaseException):
            logger.warning("entity_card_lookup_failed", error=str(item))
            continue
        all_cards.extend(item)

    # Fallback: if explicit SFA codes had no row in SFA DB (e.g. newer order already in WMS shipping_order),
    # fetch WMS_SHIPMENT card directly so the user still gets a clickable shipping card!
    if intent.sfa_codes and effective_role in _WMS_ALLOWED_ROLES:
        existing_sfa_codes = {
            str(c.get("code") or "").upper()
            for c in all_cards
            if c.get("entity_type") == "SFA_ORDER"
        }
        existing_wms_sources = {
            str(m.get("value") or "").upper()
            for c in all_cards
            if c.get("entity_type") == "WMS_SHIPMENT"
            for m in c.get("meta_rows") or []
            if m.get("label") in {"Đơn nguồn SFA", "Đơn nguồn"}
        }
        missing_sfa_codes = tuple(
            code
            for code in intent.sfa_codes
            if code.upper() not in existing_sfa_codes and code.upper() not in existing_wms_sources
        )
        if missing_sfa_codes:
            try:
                fallback_ship_cards = await _fetch_wms_ops_cards(
                    dbs,
                    transfer_codes=(),
                    shipment_source_codes=missing_sfa_codes,
                    list_filter=None,
                )
                all_cards.extend(fallback_ship_cards)
            except Exception as exc:  # noqa: BLE001
                logger.warning("entity_card_wms_sfa_fallback_failed", error=str(exc))

    all_cards = all_cards[:4]
    if not all_cards:
        return EntityCardExtractionResult()

    lines = [
        "<picare_matched_entities>",
        "CÁC CHỨNG TỪ / ĐƠN HÀNG THẬT KHỚP VỚI CÂU HỎI (ĐÃ ĐÍNH KÈM THẺ DEEP-LINK TRÊN UI):",
    ]
    for card in all_cards:
        meta_txt = "; ".join(f"{m['label']}: {m['value']}" for m in card["meta_rows"])
        badge_txt = f" | Cảnh báo: {card['extra_badge']}" if card.get("extra_badge") else ""
        lines.append(
            f"- [{card['system']}] #{card['code']} | {card['title']} | {card['subtitle']} | "
            f"Trạng thái: {card['status_label']} | Giá trị: {card['amount_formatted']} | "
            f"Ngày: {card['created_at']} | {meta_txt}{badge_txt}"
        )
    lines.append("</picare_matched_entities>")
    return EntityCardExtractionResult(cards=all_cards, snapshot_text="\n".join(lines))
