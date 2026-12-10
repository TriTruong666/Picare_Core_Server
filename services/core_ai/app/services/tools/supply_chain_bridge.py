"""Cross-channel Supply Chain Bridge & Fusion Engine (WMS x OMS x SFA).

Strictly read-only Python + Async SQL layer that unifies Picare WMS inventory/FEFO/ops
with OMS (E-commerce) and SFA (B2B) demand without extra LLM calls.

Adaptive schema compatibility:
- Uses canonical columns/tables created by the 3-repo remediation (`wms.warehouse.warehouse_role`,
  `wms.warehouse.is_sellable`, `wms.stock_restoration.source_channel`,
  `oms.companies.canonical_company_code`, `oms.sku_alias_mapping`) whenever migrated in DB.
- Falls back deterministically when running against pre-migration DB snapshots so Core AI
  remains 100% accurate in both dev and production environments.
"""

from __future__ import annotations

import asyncio
import math
import re
import unicodedata
from datetime import UTC, date, datetime
from typing import Any

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbName, ExternalDbRegistry, ExternalDbUnavailableError
from app.core.telemetry import get_logger

logger = get_logger("core_ai.tools.supply_chain_bridge")

# Canonical company identity bridge across WMS/SFA (PIC/TH/DMC) <-> OMS (COM0001/COM0002/COM0002-1)
CANONICAL_COMPANY_BY_OMS_ID: dict[str, str] = {
    "COM0001": "PIC",
    "COM0002": "TH",
    "COM0002-1": "DMC",
}

COMPANY_DISPLAY_NAMES: dict[str, str] = {
    "PIC": "Picare",
    "TH": "Trung Hạnh",
    "DMC": "Dermacoon",
}

# Real SKUs in WMS that contain hyphens and must NEVER be split by pack-size regex
# (mirrors Picare-WMS-Server/src/services/product.service.js SPECIAL_ALLOWED_SKUS)
SPECIAL_ALLOWED_SKUS: frozenset[str] = frozenset(
    {
        "EAP006-5",
        "CAP020-K",
        "CAP021-K",
        "CAP022-K",
        "CAP023-K",
    }
)

# Roles allowed to see inventory valuation / COGS / list-price monetary estimates
FINANCIAL_VALUATION_ROLES: frozenset[CanonicalRole] = frozenset({"ceo", "admin", "finance"})

_PACK_SKU_RE = re.compile(r"^([A-Z0-9]+)-(\d{1,2})$")

# Lightweight process-level cache for adaptive schema probes: (db_name, table, col_key) -> bool
_SCHEMA_CAPABILITY_CACHE: dict[tuple[str, str, str], bool] = {}


def _strip_accents(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.replace("Đ", "D").replace("đ", "d").upper().strip()


def normalize_company_id(
    raw_id: Any = None,
    *,
    company_name: Any = None,
    canonical_code: Any = None,
) -> str:
    """Normalize company identifiers across WMS, SFA, and OMS to PIC / TH / DMC."""
    for candidate in (canonical_code, raw_id):
        cleaned = str(candidate or "").strip().upper()
        if not cleaned:
            continue
        if cleaned in COMPANY_DISPLAY_NAMES:
            return cleaned
        if cleaned in CANONICAL_COMPANY_BY_OMS_ID:
            return CANONICAL_COMPANY_BY_OMS_ID[cleaned]

    name_norm = _strip_accents(str(company_name or ""))
    if "DERMACOON" in name_norm or "DMC" in name_norm:
        return "DMC"
    if "TRUNG HANH" in name_norm or "TTO" in name_norm:
        return "TH"
    if "PICARE" in name_norm or "PON" in name_norm:
        return "PIC"
    return str(raw_id or "PIC").strip().upper() or "PIC"


def classify_warehouse(
    warehouse_code: Any,
    *,
    sale_channel: Any = None,
    db_role: Any = None,
    db_is_sellable: Any = None,
) -> tuple[str, bool]:
    """Classify a WMS warehouse into (warehouse_role, is_sellable).

    Honors migrated DB columns (`warehouse_role`, `is_sellable`) when available;
    otherwise applies canonical deterministic rules matching P0-4 spec.
    """
    valid_roles = {
        "MAIN_STORAGE",
        "ECOM_FULFILLMENT",
        "B2B_CHANNEL",
        "RETURN",
        "SCRAP",
        "SAMPLE",
    }
    if db_role and str(db_role).upper() in valid_roles and db_is_sellable is not None:
        return str(db_role).upper(), bool(db_is_sellable)

    code_norm = _strip_accents(str(warehouse_code or ""))
    if "DOI TRA" in code_norm or "DOITRA" in code_norm or "TRA HANG" in code_norm:
        return "RETURN", False
    if "TIEU HUY" in code_norm or "TIEUHUY" in code_norm or "HUY" in code_norm:
        return "SCRAP", False
    if "SAMPLE" in code_norm or "QUA TANG" in code_norm or "MKT" in code_norm:
        return "SAMPLE", False
    if "KHO ONLINE" in code_norm or code_norm == "ONLINE":
        return "ECOM_FULFILLMENT", True
    if any(
        tok in code_norm
        for tok in ("KHACH SI", "THUOC SI", "EZRX", "DAKLAK", "LONG CHAU", "PHONG KHAM")
    ):
        return "B2B_CHANNEL", True
    if "KHO TONG" in code_norm or "CHAN HUNG" in code_norm or "OPV" in code_norm or "SACOPHAR" in code_norm:
        return "MAIN_STORAGE", True
    if str(sale_channel or "").upper() == "ONLINE":
        return "ECOM_FULFILLMENT", True
    return "MAIN_STORAGE", True


def expand_ecom_sku(
    raw_sku: Any,
    qty: float,
    *,
    wms_skus: set[str] | frozenset[str],
    alias_map: dict[str, list[tuple[str, int]]] | None = None,
    misa_combos: dict[str, list[tuple[str, int]]] | None = None,
) -> list[tuple[str, float, str]]:
    """Expand an OMS channel SKU into canonical WMS base SKUs & real unit quantities.

    Precedence (strictly prevents mis-splitting real hyphenated WMS SKUs like EAP006-5):
    1. Exact match in WMS product.sku or SPECIAL_ALLOWED_SKUS
    2. Active mapping in OMS `sku_alias_mapping`
    3. Active mapping in OMS `misa_combos`
    4. Pack-size pattern `<BASE>-<N>` (1 <= N < 100) when BASE exists in WMS
    5. Hyphenated combo `<SKU1>-<SKU2>` when all parts exist in WMS
    6. Fallback unmapped
    """
    code = str(raw_sku or "").strip().upper()
    q = float(qty or 0.0)
    if not code or q <= 0:
        return []

    if code in wms_skus or code in SPECIAL_ALLOWED_SKUS:
        return [(code, q, "exact")]

    if alias_map and code in alias_map:
        return [(target, q * max(1, int(mult)), "alias") for target, mult in alias_map[code]]

    if misa_combos and code in misa_combos:
        return [(target, q * max(1, int(mult)), "misa_combo") for target, mult in misa_combos[code]]

    pack_match = _PACK_SKU_RE.match(code)
    if pack_match:
        base_sku = pack_match.group(1)
        mult = int(pack_match.group(2))
        if 1 <= mult < 100 and base_sku in wms_skus:
            return [(base_sku, q * mult, "pack_regex")]

    if "-" in code:
        parts = [p.strip() for p in code.split("-") if p.strip()]
        if len(parts) >= 2 and all(p in wms_skus for p in parts):
            return [(p, q, "combo_regex") for p in parts]

    return [(code, q, "unmapped")]


def _parse_valid_expiry(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        d = raw.date()
    elif isinstance(raw, date):
        d = raw
    else:
        txt = str(raw).strip()[:10]
        if not txt:
            return None
        try:
            d = date.fromisoformat(txt)
        except ValueError:
            return None
    # Filter sentinel placeholder dates like 9999-12-30
    if d.year >= 2100 or d.year < 2000:
        return None
    return d


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _round1(val: float) -> float:
    return round(float(val), 1)


def _round2(val: float) -> float:
    return round(float(val), 2)


def compute_cross_channel_metrics(
    *,
    wms_stock_rows: list[dict[str, Any]],
    oms_sales_rows: list[dict[str, Any]],
    sfa_sales_rows: list[dict[str, Any]],
    wms_skus: set[str] | frozenset[str],
    alias_map: dict[str, list[tuple[str, int]]] | None = None,
    misa_combos: dict[str, list[tuple[str, int]]] | None = None,
    window_days: int = 30,
    today: date | None = None,
    include_valuation: bool = False,
    keyword: str | None = None,
    focus_query: str | None = None,
) -> dict[str, Any]:
    """Pure Python fusion engine combining WMS stock/FEFO with OMS & SFA demand."""
    ref_day = today or datetime.now(UTC).date()
    days = max(1, int(window_days))
    kw_norm = _strip_accents(keyword) if keyword else ""

    # Key: (company_id, sku_code)
    agg: dict[tuple[str, str], dict[str, Any]] = {}

    def ensure_entry(company_id: str, sku_code: str, product_name: str = "", brand_name: str = "") -> dict[str, Any]:
        key = (company_id, sku_code)
        entry = agg.get(key)
        if entry is None:
            entry = {
                "company_id": company_id,
                "company_name": COMPANY_DISPLAY_NAMES.get(company_id, company_id),
                "sku_code": sku_code,
                "product_name": product_name or sku_code,
                "brand_name": brand_name or "",
                "barcode": "",
                "main_storage_available": 0.0,
                "ecom_online_available": 0.0,
                "b2b_available": 0.0,
                "total_sellable_on_hand": 0.0,
                "total_sellable_reserved": 0.0,
                "total_sellable_available": 0.0,
                "non_sellable_qty": 0.0,
                "non_sellable_breakdown": {"RETURN": 0.0, "SCRAP": 0.0, "SAMPLE": 0.0},
                "warehouses": {},
                "earliest_expiry": None,
                "expired_qty": 0.0,
                "expiring_90d_qty": 0.0,
                "expiring_180d_qty": 0.0,
                "expiring_lots": [],
                "unit_price": 0.0,
                "imported_price": 0.0,
                "oms_units_window": 0.0,
                "oms_revenue_vnd": 0.0,
                "oms_orders": 0,
                "sfa_units_window": 0.0,
                "sfa_revenue_vnd": 0.0,
                "sfa_orders": 0,
                "sfa_pending_qty": 0.0,
            }
            agg[key] = entry
        else:
            if product_name and entry["product_name"] == entry["sku_code"]:
                entry["product_name"] = product_name
            if brand_name and not entry["brand_name"]:
                entry["brand_name"] = brand_name
        return entry

    # 1. Aggregate WMS stock lots by (company_id, sku_code) and warehouse role
    for row in wms_stock_rows:
        company_id = normalize_company_id(row.get("company_id"))
        sku_code = str(row.get("sku_code") or "").strip().upper()
        if not sku_code:
            continue
        wh_code = str(row.get("warehouse_code") or "DEFAULT").strip()
        role, is_sellable = classify_warehouse(
            wh_code,
            sale_channel=row.get("sale_channel"),
            db_role=row.get("warehouse_role"),
            db_is_sellable=row.get("is_sellable"),
        )
        qty = max(0.0, _to_float(row.get("qty")))
        reserved = max(0.0, _to_float(row.get("reserved_qty")))
        avail = max(0.0, qty - reserved)
        if qty <= 0 and reserved <= 0:
            continue

        entry = ensure_entry(
            company_id,
            sku_code,
            str(row.get("product_name") or "").strip(),
            str(row.get("brand_name") or row.get("brand_id") or "").strip(),
        )
        if row.get("barcode") and not entry["barcode"]:
            entry["barcode"] = str(row["barcode"]).strip()
        if _to_float(row.get("price")) > 0 and entry["unit_price"] <= 0:
            entry["unit_price"] = _to_float(row.get("price"))
        if _to_float(row.get("imported_price")) > 0 and entry["imported_price"] <= 0:
            entry["imported_price"] = _to_float(row.get("imported_price"))

        wh_slot = entry["warehouses"].setdefault(
            wh_code,
            {"warehouse_code": wh_code, "role": role, "is_sellable": is_sellable, "qty": 0.0, "reserved": 0.0, "available": 0.0},
        )
        wh_slot["qty"] += qty
        wh_slot["reserved"] += reserved
        wh_slot["available"] += avail

        if is_sellable:
            entry["total_sellable_on_hand"] += qty
            entry["total_sellable_reserved"] += reserved
            entry["total_sellable_available"] += avail
            if role == "MAIN_STORAGE":
                entry["main_storage_available"] += avail
            elif role == "ECOM_FULFILLMENT":
                entry["ecom_online_available"] += avail
            elif role == "B2B_CHANNEL":
                entry["b2b_available"] += avail

            exp_date = _parse_valid_expiry(row.get("expired_date"))
            if exp_date is not None and qty > 0:
                if entry["earliest_expiry"] is None or exp_date < entry["earliest_expiry"]:
                    entry["earliest_expiry"] = exp_date
                days_left = (exp_date - ref_day).days
                if days_left < 0:
                    entry["expired_qty"] += qty
                elif days_left <= 90:
                    entry["expiring_90d_qty"] += qty
                    entry["expiring_180d_qty"] += qty
                    entry["expiring_lots"].append(
                        {
                            "lot_no": str(row.get("lot_no") or ""),
                            "warehouse_code": wh_code,
                            "expired_date": exp_date.isoformat(),
                            "days_left": days_left,
                            "qty": _round1(qty),
                            "tier": "URGENT_90D",
                        }
                    )
                elif days_left <= 180:
                    entry["expiring_180d_qty"] += qty
                    entry["expiring_lots"].append(
                        {
                            "lot_no": str(row.get("lot_no") or ""),
                            "warehouse_code": wh_code,
                            "expired_date": exp_date.isoformat(),
                            "days_left": days_left,
                            "qty": _round1(qty),
                            "tier": "WARNING_180D",
                        }
                    )
        else:
            entry["non_sellable_qty"] += qty
            if role in entry["non_sellable_breakdown"]:
                entry["non_sellable_breakdown"][role] += qty

    # 2. Fold OMS sales into canonical (company_id, sku_code) via expand_ecom_sku
    match_stats: dict[str, float] = {
        "exact": 0.0,
        "alias": 0.0,
        "misa_combo": 0.0,
        "pack_regex": 0.0,
        "combo_regex": 0.0,
        "unmapped": 0.0,
    }
    for row in oms_sales_rows:
        company_id = normalize_company_id(
            row.get("company_id"),
            company_name=row.get("company_name"),
            canonical_code=row.get("canonical_company_code"),
        )
        raw_sku = row.get("sku")
        raw_qty = _to_float(row.get("qty"))
        rev = _to_float(row.get("revenue_vnd"))
        orders = int(_to_float(row.get("orders")))
        expanded = expand_ecom_sku(
            raw_sku,
            raw_qty,
            wms_skus=wms_skus,
            alias_map=alias_map,
            misa_combos=misa_combos,
        )
        if not expanded:
            continue
        split_n = len(expanded)
        for target_sku, exp_qty, src in expanded:
            match_stats[src] = match_stats.get(src, 0.0) + exp_qty
            if src == "unmapped":
                continue
            entry = ensure_entry(company_id, target_sku, str(row.get("product_name") or "").strip())
            entry["oms_units_window"] += exp_qty
            entry["oms_revenue_vnd"] += rev / split_n
            entry["oms_orders"] += orders

    # 3. Fold SFA B2B sales & open demand
    for row in sfa_sales_rows:
        company_id = normalize_company_id(row.get("company_id"))
        sku_code = str(row.get("sku_code") or "").strip().upper()
        if not sku_code:
            continue
        entry = ensure_entry(company_id, sku_code, str(row.get("product_name") or "").strip())
        entry["sfa_units_window"] += _to_float(row.get("qty"))
        entry["sfa_revenue_vnd"] += _to_float(row.get("revenue_vnd"))
        entry["sfa_orders"] += int(_to_float(row.get("orders")))
        entry["sfa_pending_qty"] += _to_float(row.get("pending_qty"))

    # 4. Derive DOS, replenishment, stockout, FEFO clearance, dead stock & conflicts
    replenishment_alerts: list[dict[str, Any]] = []
    stockout_risks: list[dict[str, Any]] = []
    fefo_clearance_targets: list[dict[str, Any]] = []
    dead_stock_slow_movers: list[dict[str, Any]] = []
    channel_conflicts: list[dict[str, Any]] = []
    sku_360_matches: list[dict[str, Any]] = []

    company_totals: dict[str, dict[str, Any]] = {}
    has_any_cogs = False

    for entry in agg.values():
        cid = entry["company_id"]
        ct = company_totals.setdefault(
            cid,
            {
                "company_id": cid,
                "company_name": entry["company_name"],
                "sellable_available_qty": 0.0,
                "main_storage_available_qty": 0.0,
                "ecom_online_available_qty": 0.0,
                "b2b_available_qty": 0.0,
                "non_sellable_qty": 0.0,
                "oms_units_30d": 0.0,
                "sfa_units_30d": 0.0,
                "expiring_180d_qty": 0.0,
            },
        )
        ct["sellable_available_qty"] += entry["total_sellable_available"]
        ct["main_storage_available_qty"] += entry["main_storage_available"]
        ct["ecom_online_available_qty"] += entry["ecom_online_available"]
        ct["b2b_available_qty"] += entry["b2b_available"]
        ct["non_sellable_qty"] += entry["non_sellable_qty"]
        ct["oms_units_30d"] += entry["oms_units_window"]
        ct["sfa_units_30d"] += entry["sfa_units_window"]
        ct["expiring_180d_qty"] += entry["expiring_180d_qty"]

        oms_vel = entry["oms_units_window"] / days
        sfa_vel = entry["sfa_units_window"] / days
        total_vel = oms_vel + sfa_vel

        online_dos = (
            _round1(entry["ecom_online_available"] / oms_vel) if oms_vel > 0.01 else None
        )
        total_dos = (
            _round1(entry["total_sellable_available"] / total_vel) if total_vel > 0.01 else None
        )
        reserved_ratio = (
            entry["total_sellable_reserved"] / entry["total_sellable_on_hand"]
            if entry["total_sellable_on_hand"] > 0
            else 0.0
        )

        # Valuation helper (strictly RBAC-gated)
        unit_val = 0.0
        val_basis: str | None = None
        if include_valuation:
            if entry["imported_price"] > 0:
                unit_val = entry["imported_price"]
                val_basis = "imported_price_cogs"
                has_any_cogs = True
            elif entry["unit_price"] > 0:
                unit_val = entry["unit_price"]
                val_basis = "wms_list_price_estimate"

        # A. Keyword 360° SKU/Brand match
        if kw_norm:
            haystack = _strip_accents(
                f"{entry['sku_code']} {entry['product_name']} {entry['brand_name']} {entry['barcode']}"
            )
            if kw_norm in haystack:
                wh_list = sorted(
                    [
                        {
                            "warehouse_code": w["warehouse_code"],
                            "role": w["role"],
                            "is_sellable": w["is_sellable"],
                            "qty": _round1(w["qty"]),
                            "reserved_qty": _round1(w["reserved"]),
                            "available_qty": _round1(w["available"]),
                        }
                        for w in entry["warehouses"].values()
                    ],
                    key=lambda item: (-int(item["is_sellable"]), -item["available_qty"]),
                )
                match_item: dict[str, Any] = {
                    "company_id": cid,
                    "company_name": entry["company_name"],
                    "sku_code": entry["sku_code"],
                    "product_name": entry["product_name"],
                    "brand_name": entry["brand_name"],
                    "total_sellable_available": _round1(entry["total_sellable_available"]),
                    "total_sellable_reserved": _round1(entry["total_sellable_reserved"]),
                    "main_storage_available": _round1(entry["main_storage_available"]),
                    "ecom_online_available": _round1(entry["ecom_online_available"]),
                    "b2b_available": _round1(entry["b2b_available"]),
                    "non_sellable_qty": _round1(entry["non_sellable_qty"]),
                    "earliest_expiry": (
                        entry["earliest_expiry"].isoformat() if entry["earliest_expiry"] else None
                    ),
                    "expiring_180d_qty": _round1(entry["expiring_180d_qty"]),
                    "oms_units_30d": _round1(entry["oms_units_window"]),
                    "oms_daily_velocity": _round2(oms_vel),
                    "sfa_units_30d": _round1(entry["sfa_units_window"]),
                    "sfa_daily_velocity": _round2(sfa_vel),
                    "online_dos_days": online_dos,
                    "total_dos_days": total_dos,
                    "warehouses": wh_list[:8],
                }
                if include_valuation and unit_val > 0:
                    match_item["unit_valuation_vnd"] = round(unit_val)
                    match_item["valuation_basis"] = val_basis
                    match_item["sellable_stock_value_vnd"] = round(
                        entry["total_sellable_available"] * unit_val
                    )
                sku_360_matches.append(match_item)

        # B. Replenishment Alert (KHO ONLINE running low while KHO TONG has healthy stock)
        if (
            entry["oms_units_window"] >= 5
            and online_dos is not None
            and online_dos < 10.0
            and entry["main_storage_available"] >= 10.0
        ):
            target_online_qty = math.ceil(oms_vel * 21.0)
            needed = max(1, target_online_qty - int(entry["ecom_online_available"]))
            suggested_transfer = min(int(entry["main_storage_available"]), needed)
            if suggested_transfer > 0:
                replenishment_alerts.append(
                    {
                        "company_id": cid,
                        "company_name": entry["company_name"],
                        "sku_code": entry["sku_code"],
                        "product_name": entry["product_name"],
                        "brand_name": entry["brand_name"],
                        "oms_units_30d": _round1(entry["oms_units_window"]),
                        "oms_daily_velocity": _round2(oms_vel),
                        "kho_online_available": _round1(entry["ecom_online_available"]),
                        "online_dos_days": online_dos,
                        "kho_tong_available": _round1(entry["main_storage_available"]),
                        "suggested_transfer_qty": suggested_transfer,
                        "urgency": "CRITICAL" if online_dos < 3.0 else "HIGH" if online_dos < 7.0 else "MEDIUM",
                    }
                )

        # C. System-wide Stockout Risk (total sellable DOS < 21 days with active demand)
        if (
            total_vel >= 0.4
            and total_dos is not None
            and total_dos < 21.0
            and (entry["oms_units_window"] + entry["sfa_units_window"]) >= 12
        ):
            stockout_risks.append(
                {
                    "company_id": cid,
                    "company_name": entry["company_name"],
                    "sku_code": entry["sku_code"],
                    "product_name": entry["product_name"],
                    "brand_name": entry["brand_name"],
                    "total_sellable_available": _round1(entry["total_sellable_available"]),
                    "oms_units_30d": _round1(entry["oms_units_window"]),
                    "sfa_units_30d": _round1(entry["sfa_units_window"]),
                    "total_daily_velocity": _round2(total_vel),
                    "total_dos_days": total_dos,
                    "suggested_po_qty_45d": max(
                        1, math.ceil(total_vel * 45.0 - entry["total_sellable_available"])
                    ),
                }
            )

        # D. FEFO Clearance Targets (lots expiring within <= 180d vs actual burn rate)
        if entry["expiring_180d_qty"] > 0:
            lots_sorted = sorted(entry["expiring_lots"], key=lambda x: x["days_left"])
            earliest_days = max(1, lots_sorted[0]["days_left"]) if lots_sorted else 90
            projected_burn = total_vel * earliest_days
            projected_at_risk = max(0.0, entry["expiring_180d_qty"] - projected_burn)

            if entry["expiring_90d_qty"] > 0 and oms_vel >= sfa_vel:
                rec_channel = "OMS Flash Sale / Combo tặng kèm (ưu tiên quay vòng nhanh <90 ngày)"
            elif entry["expiring_180d_qty"] >= 500 or sfa_vel > oms_vel:
                rec_channel = "SFA Chiết khấu Đại lý / Chuỗi B2B + Combo OMS"
            else:
                rec_channel = "Đẩy ghim giỏ Livestream OMS kết hợp ưu đãi SFA"

            fefo_item: dict[str, Any] = {
                "company_id": cid,
                "company_name": entry["company_name"],
                "sku_code": entry["sku_code"],
                "product_name": entry["product_name"],
                "brand_name": entry["brand_name"],
                "earliest_expiry": lots_sorted[0]["expired_date"] if lots_sorted else None,
                "days_to_earliest_expiry": earliest_days,
                "expiring_90d_qty": _round1(entry["expiring_90d_qty"]),
                "expiring_180d_qty": _round1(entry["expiring_180d_qty"]),
                "oms_units_30d": _round1(entry["oms_units_window"]),
                "sfa_units_30d": _round1(entry["sfa_units_window"]),
                "total_daily_velocity": _round2(total_vel),
                "projected_at_risk_qty": _round1(projected_at_risk),
                "recommended_channel": rec_channel,
                "earliest_lot": lots_sorted[0] if lots_sorted else None,
            }
            if include_valuation and unit_val > 0:
                fefo_item["estimated_180d_value_vnd"] = round(
                    entry["expiring_180d_qty"] * unit_val
                )
                fefo_item["estimated_at_risk_value_vnd"] = round(projected_at_risk * unit_val)
                fefo_item["valuation_basis"] = val_basis
            fefo_clearance_targets.append(fefo_item)

        # E. Dead Stock / Slow Movers (high sellable stock, near-zero 30d demand)
        if (
            entry["total_sellable_available"] >= 200.0
            and (entry["oms_units_window"] + entry["sfa_units_window"]) <= 2.0
        ):
            dead_item: dict[str, Any] = {
                "company_id": cid,
                "company_name": entry["company_name"],
                "sku_code": entry["sku_code"],
                "product_name": entry["product_name"],
                "brand_name": entry["brand_name"],
                "sellable_available_qty": _round1(entry["total_sellable_available"]),
                "oms_units_30d": _round1(entry["oms_units_window"]),
                "sfa_units_30d": _round1(entry["sfa_units_window"]),
                "earliest_expiry": (
                    entry["earliest_expiry"].isoformat() if entry["earliest_expiry"] else None
                ),
            }
            if include_valuation and unit_val > 0:
                dead_item["estimated_stock_value_vnd"] = round(
                    entry["total_sellable_available"] * unit_val
                )
                dead_item["valuation_basis"] = val_basis
            dead_stock_slow_movers.append(dead_item)

        # F. Channel Allocation Conflicts (both OMS & SFA pulling hard on tight stock)
        if (
            entry["oms_units_window"] >= 10.0
            and entry["sfa_units_window"] >= 10.0
            and (
                (total_dos is not None and total_dos < 25.0)
                or reserved_ratio >= 0.25
                or (online_dos is not None and online_dos < 7.0)
            )
        ):
            channel_conflicts.append(
                {
                    "company_id": cid,
                    "company_name": entry["company_name"],
                    "sku_code": entry["sku_code"],
                    "product_name": entry["product_name"],
                    "oms_units_30d": _round1(entry["oms_units_window"]),
                    "sfa_units_30d": _round1(entry["sfa_units_window"]),
                    "kho_online_available": _round1(entry["ecom_online_available"]),
                    "total_sellable_available": _round1(entry["total_sellable_available"]),
                    "reserved_qty": _round1(entry["total_sellable_reserved"]),
                    "online_dos_days": online_dos,
                    "total_dos_days": total_dos,
                }
            )

    # Sort lists by business impact
    sku_360_matches.sort(
        key=lambda x: -(x["oms_units_30d"] + x["sfa_units_30d"] + x["total_sellable_available"] * 0.01)
    )
    _urgency_rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
    replenishment_alerts.sort(
        key=lambda x: (_urgency_rank.get(x["urgency"], 3), -x["oms_units_30d"], x["online_dos_days"])
    )
    stockout_risks.sort(key=lambda x: (x["total_dos_days"], -(x["oms_units_30d"] + x["sfa_units_30d"])))
    fefo_clearance_targets.sort(
        key=lambda x: (
            -(x.get("estimated_at_risk_value_vnd", 0) if include_valuation else 0),
            -x["projected_at_risk_qty"],
            x["days_to_earliest_expiry"],
        )
    )
    dead_stock_slow_movers.sort(
        key=lambda x: (
            -(x.get("estimated_stock_value_vnd", 0) if include_valuation else 0),
            -x["sellable_available_qty"],
        )
    )
    channel_conflicts.sort(
        key=lambda x: (x["total_dos_days"] if x["total_dos_days"] is not None else 999.0, -(x["oms_units_30d"] + x["sfa_units_30d"]))
    )

    total_oms_units = sum(match_stats.values())
    matched_oms_units = total_oms_units - match_stats["unmapped"]
    coverage_pct = round((matched_oms_units / total_oms_units) * 100.0, 1) if total_oms_units > 0 else 100.0

    companies_summary = [
        {
            **v,
            "sellable_available_qty": _round1(v["sellable_available_qty"]),
            "main_storage_available_qty": _round1(v["main_storage_available_qty"]),
            "ecom_online_available_qty": _round1(v["ecom_online_available_qty"]),
            "b2b_available_qty": _round1(v["b2b_available_qty"]),
            "non_sellable_qty": _round1(v["non_sellable_qty"]),
            "oms_units_30d": _round1(v["oms_units_30d"]),
            "sfa_units_30d": _round1(v["sfa_units_30d"]),
            "expiring_180d_qty": _round1(v["expiring_180d_qty"]),
        }
        for v in sorted(company_totals.values(), key=lambda c: -c["sellable_available_qty"])
    ]

    q_low = " ".join((focus_query or "").strip().lower().split())
    focus_fefo = any(
        w in q_low for w in ("cận date", "can date", "cận hạn", "can han", "fefo", "hết hạn", "xả")
    )
    focus_conflict = any(
        w in q_low for w in ("xung đột", "xung dot", "tranh chấp", "bán lố", "ban lo", "chốt đơn b2b", "b2b lớn")
    )
    focus_dead = any(w in q_low for w in ("tồn chậm", "ton cham", "tồn đọng", "ton dong", "chậm luân chuyển"))

    result: dict[str, Any] = {
        "window_days": days,
        "reference_date": ref_day.isoformat(),
    }

    if include_valuation:
        total_fefo_val = sum(x.get("estimated_180d_value_vnd", 0) for x in fefo_clearance_targets)
        total_at_risk_val = sum(x.get("estimated_at_risk_value_vnd", 0) for x in fefo_clearance_targets)
        result["valuation_summary"] = {
            "total_fefo_180d_value_vnd": round(total_fefo_val),
            "total_fefo_at_risk_value_vnd": round(total_at_risk_val),
            "valuation_disclosure": (
                "Định giá theo giá vốn nhập chuẩn WMS (imported_price)."
                if has_any_cogs
                else "Ước tính tạm theo giá niêm yết WMS (product.price, hiện phủ ~25,8% danh mục) "
                "do dữ liệu giá vốn nhập (imported_price) chưa được đồng bộ đầy đủ từ MISA/Ebiz."
            ),
        }

    # Always place matched SKU 360° RIGHT AT THE TOP when keyword is provided so it is never truncated
    if keyword:
        result["keyword_filter"] = keyword
        result["sku_360_matches"] = sku_360_matches[:8]

    result["sku_match_coverage"] = {
        "matched_pct": coverage_pct,
        "exact_units": _round1(match_stats["exact"]),
        "alias_and_combo_units": _round1(match_stats["alias"] + match_stats["misa_combo"]),
        "regex_expanded_units": _round1(match_stats["pack_regex"] + match_stats["combo_regex"]),
        "unmapped_units": _round1(match_stats["unmapped"]),
    }
    result["counts"] = {
        "replenishment_alerts_count": len(replenishment_alerts),
        "stockout_risks_count": len(stockout_risks),
        "fefo_clearance_targets_count": len(fefo_clearance_targets),
        "dead_stock_slow_movers_count": len(dead_stock_slow_movers),
        "channel_conflicts_count": len(channel_conflicts),
    }
    result["company_supply_demand_summary"] = companies_summary

    focus_repl = any(
        w in q_low for w in ("cháy hàng", "chay hang", "bổ sung", "bo sung", "kho online", "điều chuyển", "flash sale")
    )
    is_broad_overview = (focus_fefo and focus_repl) or any(
        w in q_low for w in ("tổng hợp", "tong hop", "tổng quan", "tong quan", "bức tranh", "buc tranh")
    )

    # Prioritize the most relevant action lists first based on user query focus.
    # On broad executive overview queries, keep each section tight (top 5) so EVERY section
    # (replenishment + FEFO + conflicts + stockout) fits cleanly inside the 6,500-char snapshot cap.
    top_n = 5 if is_broad_overview else 7
    sections: list[tuple[str, list[dict[str, Any]]]] = [
        ("replenishment_alerts", replenishment_alerts[:top_n]),
        ("fefo_clearance_targets", fefo_clearance_targets[:top_n]),
        ("channel_allocation_conflicts", channel_conflicts[:top_n]),
        ("stockout_risks", stockout_risks[:4]),
        ("dead_stock_slow_movers", dead_stock_slow_movers[:4]),
    ]
    if focus_conflict and not is_broad_overview:
        order = [
            "channel_allocation_conflicts",
            "replenishment_alerts",
            "stockout_risks",
            "fefo_clearance_targets",
            "dead_stock_slow_movers",
        ]
    elif focus_fefo and not focus_repl:
        order = [
            "fefo_clearance_targets",
            "dead_stock_slow_movers",
            "replenishment_alerts",
            "channel_allocation_conflicts",
            "stockout_risks",
        ]
    elif focus_dead and not is_broad_overview:
        order = [
            "dead_stock_slow_movers",
            "fefo_clearance_targets",
            "replenishment_alerts",
            "channel_allocation_conflicts",
            "stockout_risks",
        ]
    else:
        order = [
            "replenishment_alerts",
            "fefo_clearance_targets",
            "channel_allocation_conflicts",
            "stockout_risks",
            "dead_stock_slow_movers",
        ]

    sec_map = dict(sections)
    for sec_key in order:
        result[sec_key] = sec_map[sec_key]

    return result


# ---------------------------------------------------------------------------
# Adaptive schema capability probes (safe on both pre- & post-migration DBs)
# ---------------------------------------------------------------------------


async def _db_has_columns(
    dbs: ExternalDbRegistry,
    source: ExternalDbName,
    table_name: str,
    columns: tuple[str, ...],
) -> bool:
    cache_key = (source, table_name, ",".join(sorted(columns)))
    if cache_key in _SCHEMA_CAPABILITY_CACHE:
        return _SCHEMA_CAPABILITY_CACHE[cache_key]
    try:
        rows = await dbs.query_rows(
            source,
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :tbl
            """,
            {"tbl": table_name},
        )
        existing = {str(r["column_name"]) for r in rows}
        ok = all(col in existing for col in columns)
    except Exception:  # noqa: BLE001
        ok = False
    _SCHEMA_CAPABILITY_CACHE[cache_key] = ok
    return ok


async def _db_has_table(dbs: ExternalDbRegistry, source: ExternalDbName, table_name: str) -> bool:
    cache_key = (source, table_name, "__table__")
    if cache_key in _SCHEMA_CAPABILITY_CACHE:
        return _SCHEMA_CAPABILITY_CACHE[cache_key]
    try:
        rows = await dbs.query_rows(
            source,
            """
            SELECT 1 AS ok
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = :tbl
            LIMIT 1
            """,
            {"tbl": table_name},
        )
        ok = bool(rows)
    except Exception:  # noqa: BLE001
        ok = False
    _SCHEMA_CAPABILITY_CACHE[cache_key] = ok
    return ok


# ---------------------------------------------------------------------------
# Live Async DB Runners
# ---------------------------------------------------------------------------


async def run_upgraded_wms_warehouse_stock(
    dbs: ExternalDbRegistry,
    *,
    keyword: str | None,
    effective_role: CanonicalRole,
    focus_query: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Comprehensive live WMS tool: company-aware sellable vs non-sellable stock,
    keyword SKU/brand lookup, 4-tier FEFO, reservation/EBIZ drift, transfers,
    inbound receipts, shipping SLA, and OMS return restoration status.
    """
    include_valuation = effective_role in FINANCIAL_VALUATION_ROLES

    has_wh_roles, has_restoration_channel = await asyncio.gather(
        _db_has_columns(dbs, "wms", "warehouse", ("warehouse_role", "is_sellable")),
        _db_has_columns(dbs, "wms", "stock_restoration", ("source_channel", "external_return_id")),
    )

    wh_role_select = (
        "MAX(w.warehouse_role) AS warehouse_role, BOOL_OR(w.is_sellable) AS is_sellable,"
        if has_wh_roles
        else "NULL::text AS warehouse_role, NULL::boolean AS is_sellable,"
    )

    warehouses_task = dbs.query_rows(
        "wms",
        f"""
        SELECT COALESCE(s.company_id, 'PIC') AS company_id,
               COALESCE(s.warehouse_code, 'DEFAULT') AS warehouse_code,
               MAX(w.warehouse_name) AS warehouse_name,
               MAX(w.sale_channel) AS sale_channel,
               {wh_role_select}
               COUNT(*) FILTER (WHERE COALESCE(s.qty, 0) > 0 OR COALESCE(s.reserved_qty, 0) > 0) AS active_lots,
               COUNT(DISTINCT s.sku_code) FILTER (WHERE COALESCE(s.qty, 0) > 0) AS sku_count,
               ROUND(COALESCE(SUM(GREATEST(COALESCE(s.qty, 0), 0)), 0)::numeric, 1) AS on_hand_qty,
               ROUND(COALESCE(SUM(GREATEST(COALESCE(s.reserved_qty, 0), 0)), 0)::numeric, 1) AS reserved_qty,
               ROUND(COALESCE(SUM(GREATEST(COALESCE(s.qty, 0) - COALESCE(s.reserved_qty, 0), 0)), 0)::numeric, 1) AS available_qty
        FROM stock s
        LEFT JOIN warehouse w
               ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
        GROUP BY 1, 2
        ORDER BY available_qty DESC NULLS LAST
        """,
    )

    fefo_lots_task = dbs.query_rows(
        "wms",
        f"""
        SELECT COALESCE(s.company_id, 'PIC') AS company_id,
               s.warehouse_code,
               MAX(w.sale_channel) AS sale_channel,
               {wh_role_select}
               s.sku_code,
               COALESCE(MAX(p.product_name), MAX(s.product_name), s.sku_code) AS product_name,
               COALESCE(MAX(b.brand_name), MAX(p.brand_id), '') AS brand_name,
               s.lot_no,
               s.expired_date::date AS expired_date,
               ROUND(SUM(GREATEST(COALESCE(s.qty, 0), 0))::numeric, 1) AS qty,
               ROUND(SUM(GREATEST(COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS reserved_qty,
               MAX(p.price)::float AS price,
               MAX(p.imported_price)::float AS imported_price
        FROM stock s
        LEFT JOIN warehouse w
               ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
        LEFT JOIN product p
               ON p.company_id = s.company_id AND UPPER(TRIM(p.sku)) = UPPER(TRIM(s.sku_code))
        LEFT JOIN brand b
               ON b.brand_code = p.brand_id
        WHERE s.expired_date IS NOT NULL
          AND s.expired_date < '2100-01-01'::timestamptz
          AND s.expired_date <= NOW() + INTERVAL '365 days'
          AND COALESCE(s.qty, 0) > 0
        GROUP BY 1, 2, s.sku_code, s.lot_no, s.expired_date::date
        ORDER BY s.expired_date::date ASC
        LIMIT 300
        """,
    )

    reservation_health_task = dbs.query_rows(
        "wms",
        """
        WITH active_res AS (
            SELECT sr.stock_id,
                   sr.reference_id,
                   sr.quantity,
                   sr."createdAt" AS created_at
            FROM stock_reservation sr
            WHERE sr.status = 'RESERVED'
        ),
        per_stock AS (
            SELECT s.stock_id,
                   s.company_id,
                   s.warehouse_code,
                   s.sku_code,
                   s.lot_no,
                   COALESCE(s.qty, 0)::float AS qty,
                   COALESCE(s.reserved_qty, 0)::float AS stock_reserved_qty,
                   COALESCE(SUM(ar.quantity), 0)::float AS table_reserved_qty,
                   STRING_AGG(DISTINCT ar.reference_id, ', ') AS refs
            FROM stock s
            LEFT JOIN active_res ar ON ar.stock_id = s.stock_id
            GROUP BY s.stock_id, s.company_id, s.warehouse_code, s.sku_code, s.lot_no, s.qty, s.reserved_qty
            HAVING ABS(COALESCE(s.reserved_qty, 0) - COALESCE(SUM(ar.quantity), 0)) > 0.0001
        )
        SELECT (SELECT COUNT(*) FROM active_res) AS active_reserved_rows,
               (SELECT COUNT(DISTINCT reference_id) FROM active_res) AS active_reserved_orders,
               (SELECT ROUND(COALESCE(SUM(quantity), 0)::numeric, 1) FROM active_res) AS active_reserved_units,
               (SELECT COUNT(*) FROM active_res WHERE created_at < NOW() - INTERVAL '7 days') AS stale_gt_7d_rows,
               (SELECT ROUND(COALESCE(SUM(quantity), 0)::numeric, 1) FROM active_res WHERE created_at < NOW() - INTERVAL '7 days') AS stale_gt_7d_units,
               (SELECT COUNT(*) FROM per_stock) AS drifted_lots_count,
               (SELECT ROUND(COALESCE(SUM(ABS(stock_reserved_qty - table_reserved_qty)), 0)::numeric, 1) FROM per_stock) AS drifted_units_total,
               (SELECT COUNT(*) FROM stock WHERE ABS(COALESCE(pending_ebiz_in_qty, 0)) > 0 OR ABS(COALESCE(pending_ebiz_out_qty, 0)) > 0) AS pending_ebiz_lots
        """,
    )

    drifted_samples_task = dbs.query_rows(
        "wms",
        """
        SELECT s.company_id, s.warehouse_code, s.sku_code, s.lot_no,
               ROUND(COALESCE(s.qty, 0)::numeric, 1) AS qty,
               ROUND(COALESCE(s.reserved_qty, 0)::numeric, 1) AS stock_reserved_qty,
               ROUND(COALESCE(SUM(sr.quantity) FILTER (WHERE sr.status = 'RESERVED'), 0)::numeric, 1) AS active_res_qty,
               STRING_AGG(DISTINCT sr.reference_id, ', ') FILTER (WHERE sr.status = 'RESERVED') AS refs
        FROM stock s
        LEFT JOIN stock_reservation sr ON sr.stock_id = s.stock_id
        GROUP BY s.stock_id, s.company_id, s.warehouse_code, s.sku_code, s.lot_no, s.qty, s.reserved_qty
        HAVING ABS(COALESCE(s.reserved_qty, 0) - COALESCE(SUM(sr.quantity) FILTER (WHERE sr.status = 'RESERVED'), 0)) > 0.0001
        ORDER BY ABS(COALESCE(s.reserved_qty, 0) - COALESCE(SUM(sr.quantity) FILTER (WHERE sr.status = 'RESERVED'), 0)) DESC
        LIMIT 8
        """,
    )

    transfers_task = dbs.query_rows(
        "wms",
        """
        SELECT status, COUNT(*) AS transfer_count,
               ROUND(COALESCE(SUM(total_quantity), 0)::numeric, 1) AS total_units
        FROM warehouse_transfer
        GROUP BY status
        ORDER BY transfer_count DESC
        """,
    )
    recent_transfers_task = dbs.query_rows(
        "wms",
        """
        SELECT code, company_id, from_warehouse_code, to_warehouse_code, status,
               item_count, ROUND(COALESCE(total_quantity, 0)::numeric, 1) AS total_quantity,
               "createdAt"::date AS created_date
        FROM warehouse_transfer
        ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC
        LIMIT 8
        """,
    )
    inbounds_task = dbs.query_rows(
        "wms",
        """
        SELECT po_code, company_id, supplier_name, brand_name, status,
               expected_date::date AS expected_date, package_count
        FROM inbound_receipt
        ORDER BY id DESC
        LIMIT 8
        """,
    )
    shipping_task = dbs.query_rows(
        "wms",
        """
        SELECT COALESCE(carrier_code, delivery_method, 'OTHER') AS carrier_code,
               COUNT(*) AS total_shipments,
               COUNT(*) FILTER (WHERE status = 'DELIVERED') AS delivered,
               COUNT(*) FILTER (WHERE status = 'IN_TRANSIT') AS in_transit,
               COUNT(*) FILTER (WHERE status = 'CREATED') AS created,
               COUNT(*) FILTER (WHERE status IN ('CANCELLED', 'RETURNED')) AS cancelled_or_returned,
               ROUND(COALESCE(SUM(total_fee), 0)::numeric, 0) AS total_fee_vnd
        FROM shipping_order
        GROUP BY 1
        ORDER BY total_shipments DESC
        LIMIT 8
        """,
    )

    keyword_task = None
    if keyword:
        kw_like = f"%{keyword.strip()}%"
        keyword_task = dbs.query_rows(
            "wms",
            f"""
            SELECT COALESCE(s.company_id, 'PIC') AS company_id,
                   s.warehouse_code,
                   MAX(w.sale_channel) AS sale_channel,
                   {wh_role_select}
                   s.sku_code,
                   COALESCE(MAX(p.product_name), MAX(s.product_name), s.sku_code) AS product_name,
                   COALESCE(MAX(b.brand_name), MAX(p.brand_id), '') AS brand_name,
                   MAX(p.barcode) AS barcode,
                   MIN(s.expired_date::date) FILTER (WHERE s.expired_date < '2100-01-01'::timestamptz AND COALESCE(s.qty, 0) > 0) AS earliest_expiry,
                   COUNT(*) FILTER (WHERE COALESCE(s.qty, 0) > 0) AS lot_count,
                   ROUND(SUM(GREATEST(COALESCE(s.qty, 0), 0))::numeric, 1) AS on_hand_qty,
                   ROUND(SUM(GREATEST(COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS reserved_qty,
                   ROUND(SUM(GREATEST(COALESCE(s.qty, 0) - COALESCE(s.reserved_qty, 0), 0))::numeric, 1) AS available_qty,
                   MAX(p.price)::float AS price,
                   MAX(p.imported_price)::float AS imported_price
            FROM stock s
            LEFT JOIN warehouse w
                   ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
            LEFT JOIN product p
                   ON p.company_id = s.company_id AND UPPER(TRIM(p.sku)) = UPPER(TRIM(s.sku_code))
            LEFT JOIN brand b
                   ON b.brand_code = p.brand_id
            WHERE (
                s.sku_code ILIKE :kw
                OR s.product_name ILIKE :kw
                OR p.product_name ILIKE :kw
                OR p.barcode ILIKE :kw
                OR b.brand_name ILIKE :kw
                OR p.brand_id ILIKE :kw
                OR s.warehouse_code ILIKE :kw
                OR s.lot_no ILIKE :kw
            )
              AND (COALESCE(s.qty, 0) > 0 OR COALESCE(s.reserved_qty, 0) > 0)
            GROUP BY 1, 2, s.sku_code
            ORDER BY available_qty DESC NULLS LAST
            LIMIT 25
            """,
            {"kw": kw_like},
        )

    restoration_task = (
        dbs.query_rows(
            "wms",
            """
            SELECT source_channel, status, COUNT(*) AS count,
                   ROUND(COALESCE(SUM(quantity), 0)::numeric, 1) AS total_units
            FROM stock_restoration
            GROUP BY 1, 2
            ORDER BY count DESC
            """,
        )
        if has_restoration_channel
        else None
    )

    coros: list[Any] = [
        warehouses_task,
        fefo_lots_task,
        reservation_health_task,
        drifted_samples_task,
        transfers_task,
        recent_transfers_task,
        inbounds_task,
        shipping_task,
    ]
    if keyword_task is not None:
        coros.append(keyword_task)
    if restoration_task is not None:
        coros.append(restoration_task)

    results = await asyncio.gather(*coros)
    wh_raw, fefo_raw, res_health_rows, drifted_samples, transfers_by_status, recent_transfers, inbounds, shipping = results[:8]
    idx = 8
    keyword_rows = results[idx] if keyword_task is not None else []
    if keyword_task is not None:
        idx += 1
    restoration_rows = results[idx] if restoration_task is not None else []

    # Post-process warehouses into clean sellable vs non-sellable breakdown by company
    sellable_warehouses: list[dict[str, Any]] = []
    non_sellable_warehouses: list[dict[str, Any]] = []
    role_totals: dict[str, dict[str, Any]] = {}
    company_summary: dict[str, dict[str, Any]] = {}

    for r in wh_raw:
        cid = normalize_company_id(r.get("company_id"))
        role, is_sellable = classify_warehouse(
            r.get("warehouse_code"),
            sale_channel=r.get("sale_channel"),
            db_role=r.get("warehouse_role"),
            db_is_sellable=r.get("is_sellable"),
        )
        on_hand = _to_float(r.get("on_hand_qty"))
        reserved = _to_float(r.get("reserved_qty"))
        available = _to_float(r.get("available_qty"))
        if on_hand <= 0 and reserved <= 0:
            continue

        item = {
            "company_id": cid,
            "company_name": COMPANY_DISPLAY_NAMES.get(cid, cid),
            "warehouse_code": str(r.get("warehouse_code") or ""),
            "warehouse_role": role,
            "is_sellable": is_sellable,
            "sku_count": int(_to_float(r.get("sku_count"))),
            "on_hand_qty": _round1(on_hand),
            "reserved_qty": _round1(reserved),
            "available_qty": _round1(available),
        }
        if is_sellable:
            sellable_warehouses.append(item)
        else:
            non_sellable_warehouses.append(item)

        rt = role_totals.setdefault(role, {"warehouse_role": role, "is_sellable": is_sellable, "on_hand_qty": 0.0, "available_qty": 0.0, "warehouses": 0})
        rt["on_hand_qty"] += on_hand
        rt["available_qty"] += available
        rt["warehouses"] += 1

        cs = company_summary.setdefault(
            cid,
            {
                "company_id": cid,
                "company_name": COMPANY_DISPLAY_NAMES.get(cid, cid),
                "sellable_on_hand_qty": 0.0,
                "sellable_reserved_qty": 0.0,
                "sellable_available_qty": 0.0,
                "kho_online_available_qty": 0.0,
                "main_storage_available_qty": 0.0,
                "b2b_available_qty": 0.0,
                "non_sellable_qty": 0.0,
            },
        )
        if is_sellable:
            cs["sellable_on_hand_qty"] += on_hand
            cs["sellable_reserved_qty"] += reserved
            cs["sellable_available_qty"] += available
            if role == "ECOM_FULFILLMENT":
                cs["kho_online_available_qty"] += available
            elif role == "MAIN_STORAGE":
                cs["main_storage_available_qty"] += available
            elif role == "B2B_CHANNEL":
                cs["b2b_available_qty"] += available
        else:
            cs["non_sellable_qty"] += on_hand

    # Post-process 4-tier FEFO strictly on SELLABLE warehouses (plus separate count for expired)
    today_date = datetime.now(UTC).date()
    fefo_tiers: dict[str, dict[str, Any]] = {
        "EXPIRED": {"tier": "EXPIRED", "label": "Đã hết hạn (cần cách ly/hủy)", "lot_count": 0, "total_qty": 0.0, "estimated_value_vnd": 0.0},
        "URGENT_90D": {"tier": "URGENT_90D", "label": "Khẩn cấp ≤ 90 ngày", "lot_count": 0, "total_qty": 0.0, "estimated_value_vnd": 0.0},
        "WARNING_180D": {"tier": "WARNING_180D", "label": "Cảnh báo 91–180 ngày", "lot_count": 0, "total_qty": 0.0, "estimated_value_vnd": 0.0},
        "WATCH_365D": {"tier": "WATCH_365D", "label": "Theo dõi 181–365 ngày", "lot_count": 0, "total_qty": 0.0, "estimated_value_vnd": 0.0},
    }
    urgent_expiring_list: list[dict[str, Any]] = []
    has_cogs_in_fefo = False

    for r in fefo_raw:
        role, is_sellable = classify_warehouse(
            r.get("warehouse_code"),
            sale_channel=r.get("sale_channel"),
            db_role=r.get("warehouse_role"),
            db_is_sellable=r.get("is_sellable"),
        )
        if not is_sellable:
            continue
        exp_d = _parse_valid_expiry(r.get("expired_date"))
        if exp_d is None:
            continue
        days_left = (exp_d - today_date).days
        qty = _to_float(r.get("qty"))
        if qty <= 0:
            continue
        if days_left < 0:
            tier_key = "EXPIRED"
        elif days_left <= 90:
            tier_key = "URGENT_90D"
        elif days_left <= 180:
            tier_key = "WARNING_180D"
        else:
            tier_key = "WATCH_365D"

        bucket = fefo_tiers[tier_key]
        bucket["lot_count"] += 1
        bucket["total_qty"] += qty

        unit_val = 0.0
        if include_valuation:
            if _to_float(r.get("imported_price")) > 0:
                unit_val = _to_float(r.get("imported_price"))
                has_cogs_in_fefo = True
            elif _to_float(r.get("price")) > 0:
                unit_val = _to_float(r.get("price"))
            bucket["estimated_value_vnd"] += qty * unit_val

        if days_left <= 180:
            lot_entry: dict[str, Any] = {
                "company_id": normalize_company_id(r.get("company_id")),
                "sku_code": str(r.get("sku_code") or ""),
                "product_name": str(r.get("product_name") or ""),
                "brand_name": str(r.get("brand_name") or ""),
                "warehouse_code": str(r.get("warehouse_code") or ""),
                "lot_no": str(r.get("lot_no") or ""),
                "expired_date": exp_d.isoformat(),
                "days_left": days_left,
                "tier": tier_key,
                "qty": _round1(qty),
            }
            if include_valuation and unit_val > 0:
                lot_entry["estimated_value_vnd"] = round(qty * unit_val)
            urgent_expiring_list.append(lot_entry)

    # Sort urgent expiring lots: prioritize < 180d with highest impact/earliest expiry
    urgent_expiring_list.sort(
        key=lambda x: (
            0 if x["tier"] == "URGENT_90D" else 1 if x["tier"] == "WARNING_180D" else 2,
            -(x.get("estimated_value_vnd", 0) if include_valuation else 0),
            x["days_left"],
            -x["qty"],
        )
    )

    fefo_summary_list = []
    for k in ("EXPIRED", "URGENT_90D", "WARNING_180D", "WATCH_365D"):
        b = fefo_tiers[k]
        out_b: dict[str, Any] = {
            "tier": b["tier"],
            "label": b["label"],
            "lot_count": b["lot_count"],
            "total_qty": _round1(b["total_qty"]),
        }
        if include_valuation:
            out_b["estimated_value_vnd"] = round(b["estimated_value_vnd"])
        fefo_summary_list.append(out_b)

    # Format keyword matches cleanly with RBAC guard
    matched_stock_rows: list[dict[str, Any]] = []
    for r in keyword_rows:
        role, is_sellable = classify_warehouse(
            r.get("warehouse_code"),
            sale_channel=r.get("sale_channel"),
            db_role=r.get("warehouse_role"),
            db_is_sellable=r.get("is_sellable"),
        )
        m_row: dict[str, Any] = {
            "company_id": normalize_company_id(r.get("company_id")),
            "warehouse_code": str(r.get("warehouse_code") or ""),
            "warehouse_role": role,
            "is_sellable": is_sellable,
            "sku_code": str(r.get("sku_code") or ""),
            "product_name": str(r.get("product_name") or ""),
            "brand_name": str(r.get("brand_name") or ""),
            "lot_count": int(_to_float(r.get("lot_count"))),
            "earliest_expiry": str(r.get("earliest_expiry") or "") or None,
            "on_hand_qty": _round1(_to_float(r.get("on_hand_qty"))),
            "reserved_qty": _round1(_to_float(r.get("reserved_qty"))),
            "available_qty": _round1(_to_float(r.get("available_qty"))),
        }
        if include_valuation and (_to_float(r.get("imported_price")) > 0 or _to_float(r.get("price")) > 0):
            if _to_float(r.get("imported_price")) > 0:
                m_row["imported_price_vnd"] = round(_to_float(r.get("imported_price")))
            if _to_float(r.get("price")) > 0:
                m_row["list_price_vnd"] = round(_to_float(r.get("price")))
        matched_stock_rows.append(m_row)

    q_low = " ".join((focus_query or "").strip().lower().split())
    focus_ops = any(
        w in q_low
        for w in (
            "chuyển kho",
            "chuyen kho",
            "transfer",
            "wmsck",
            "vận đơn",
            "van don",
            "giao vận",
            "giao van",
            "viettel",
            "247",
            "nhập kho",
            "nhap kho",
            "inbound",
        )
    )
    focus_fefo = any(
        w in q_low for w in ("cận date", "can date", "cận hạn", "can han", "fefo", "hết hạn", "xả")
    )

    payload: dict[str, Any] = {
        "database": "picare_wms_db_local (WMS · Live)",
        "warehouse_schema_migrated": has_wh_roles,
        "inventory_rules_note": (
            "Tách rõ 3 pháp nhân (PIC/TH/DMC) và tách KHO BÁN ĐƯỢC khỏi KHO KHÔNG BÁN ĐƯỢC "
            "(Đổi trả, Tiêu hủy, Sample). Tồn khả dụng = on_hand_qty - reserved_qty."
        ),
    }

    if include_valuation:
        payload["valuation_disclosure"] = (
            "Định giá tồn cận hạn theo giá vốn nhập (imported_price)."
            if has_cogs_in_fefo
            else "Lưu ý: giá trị tiền tồn cận hạn được ước tính tạm theo giá niêm yết WMS "
            "(product.price, hiện phủ ~25,8% danh mục) do giá vốn nhập (imported_price) chưa đồng bộ."
        )

    # Always place keyword SKU matches RIGHT AT THE TOP when searching a specific SKU/brand
    if keyword:
        payload["keyword_filter"] = keyword
        payload["matched_sku_stock"] = matched_stock_rows[:12]

    # Always place transfer/shipping/inbound at the top when asking about WMS ops
    if focus_ops:
        payload["warehouse_transfers"] = {
            "by_status": transfers_by_status,
            "recent": recent_transfers[:6],
        }
        payload["shipping_sla_by_carrier"] = shipping[:6]
        payload["inbound_receipts"] = inbounds[:5]

    payload["company_inventory_summary"] = [
        {
            **c,
            "sellable_on_hand_qty": _round1(c["sellable_on_hand_qty"]),
            "sellable_reserved_qty": _round1(c["sellable_reserved_qty"]),
            "sellable_available_qty": _round1(c["sellable_available_qty"]),
            "kho_online_available_qty": _round1(c["kho_online_available_qty"]),
            "main_storage_available_qty": _round1(c["main_storage_available_qty"]),
            "b2b_available_qty": _round1(c["b2b_available_qty"]),
            "non_sellable_qty": _round1(c["non_sellable_qty"]),
        }
        for c in sorted(company_summary.values(), key=lambda x: -x["sellable_available_qty"])
    ]
    payload["fefo_4_tier_summary"] = fefo_summary_list
    payload["reservation_and_ebiz_health"] = {
        **(res_health_rows[0] if res_health_rows else {}),
        "drifted_lot_samples": drifted_samples[:5],
    }

    if focus_fefo:
        payload["expiring_within_180d"] = urgent_expiring_list[:10]

    payload["sellable_warehouses"] = sellable_warehouses[:10]
    payload["non_sellable_warehouses"] = non_sellable_warehouses[:6]
    payload["warehouse_role_breakdown"] = [
        {
            **v,
            "on_hand_qty": _round1(v["on_hand_qty"]),
            "available_qty": _round1(v["available_qty"]),
        }
        for v in sorted(role_totals.values(), key=lambda x: (-int(x["is_sellable"]), -x["available_qty"]))
    ]

    if not focus_fefo:
        payload["expiring_within_180d"] = urgent_expiring_list[:8]

    if not focus_ops:
        payload["warehouse_transfers"] = {
            "by_status": transfers_by_status,
            "recent": recent_transfers[:5],
        }
        payload["shipping_sla_by_carrier"] = shipping[:6]
        payload["inbound_receipts"] = inbounds[:5]

    if restoration_rows:
        payload["stock_restoration_by_channel"] = restoration_rows

    total_sellable = sum(c["sellable_available_qty"] for c in company_summary.values())
    summary = (
        f"{len(sellable_warehouses)} kho bán được ({round(total_sellable):,} đv khả dụng), "
        f"{len(non_sellable_warehouses)} kho đổi trả/hủy/sample, "
        f"{fefo_tiers['URGENT_90D']['lot_count'] + fefo_tiers['WARNING_180D']['lot_count']} lô cận hạn ≤180 ngày"
    ).replace(",", ".")
    return payload, summary


async def run_cross_channel_supply_demand(
    dbs: ExternalDbRegistry,
    *,
    keyword: str | None,
    effective_role: CanonicalRole,
    window_days: int = 30,
    focus_query: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Run parallel read-only queries on WMS, OMS, and SFA and fuse in Python."""
    if not dbs.is_configured("wms"):
        raise ExternalDbUnavailableError("WMS database is not configured")

    include_valuation = effective_role in FINANCIAL_VALUATION_ROLES
    days = max(7, min(90, int(window_days)))

    has_wh_roles, has_oms_canonical, has_sku_alias = await asyncio.gather(
        _db_has_columns(dbs, "wms", "warehouse", ("warehouse_role", "is_sellable")),
        _db_has_columns(dbs, "oms", "companies", ("canonical_company_code",)),
        _db_has_table(dbs, "oms", "sku_alias_mapping"),
    )

    wh_role_select = (
        "w.warehouse_role, w.is_sellable,"
        if has_wh_roles
        else "NULL::text AS warehouse_role, NULL::boolean AS is_sellable,"
    )
    oms_canonical_select = (
        "c.canonical_company_code," if has_oms_canonical else "NULL::text AS canonical_company_code,"
    )

    wms_stock_task = dbs.query_rows(
        "wms",
        f"""
        SELECT COALESCE(s.company_id, 'PIC') AS company_id,
               COALESCE(s.warehouse_code, 'DEFAULT') AS warehouse_code,
               w.sale_channel,
               {wh_role_select}
               UPPER(TRIM(s.sku_code)) AS sku_code,
               COALESCE(p.product_name, s.product_name, s.sku_code) AS product_name,
               COALESCE(b.brand_name, p.brand_id, '') AS brand_name,
               p.barcode,
               s.lot_no,
               s.expired_date::date AS expired_date,
               COALESCE(s.qty, 0)::float AS qty,
               COALESCE(s.reserved_qty, 0)::float AS reserved_qty,
               p.price::float AS price,
               p.imported_price::float AS imported_price
        FROM stock s
        LEFT JOIN warehouse w
               ON w.company_id = s.company_id AND w.warehouse_code = s.warehouse_code
        LEFT JOIN product p
               ON p.company_id = s.company_id AND UPPER(TRIM(p.sku)) = UPPER(TRIM(s.sku_code))
        LEFT JOIN brand b
               ON b.brand_code = p.brand_id
        WHERE COALESCE(s.qty, 0) > 0 OR COALESCE(s.reserved_qty, 0) > 0
        """,
    )

    wms_skus_task = dbs.query_rows(
        "wms",
        """
        SELECT DISTINCT UPPER(TRIM(sku)) AS sku
        FROM product
        WHERE sku IS NOT NULL AND TRIM(sku) <> ''
        """,
    )

    oms_sales_task = dbs.query_rows(
        "oms",
        f"""
        WITH anchor AS (
            SELECT COALESCE(MAX(sale_date), NOW()) AS max_dt FROM ecom_orders
        )
        SELECT COALESCE(sh.company_id, 'COM0001') AS company_id,
               COALESCE(sh.company_name, 'Picare') AS company_name,
               {oms_canonical_select}
               UPPER(TRIM(d.sku)) AS sku,
               MAX(d.product_name) AS product_name,
               SUM(GREATEST(COALESCE(d.qty, 0), 0))::float AS qty,
               ROUND(SUM(GREATEST(COALESCE(d.price, 0) * COALESCE(d.qty, 0), 0))::numeric, 0)::float AS revenue_vnd,
               COUNT(DISTINCT o.order_id) AS orders
        FROM ecom_order_details d
        INNER JOIN ecom_orders o ON o.order_id = d.order_id
        LEFT JOIN shops sh ON sh.shop_id = o.shop_id
        LEFT JOIN companies c ON c.company_id = sh.company_id
        CROSS JOIN anchor a
        WHERE d.sku IS NOT NULL AND TRIM(d.sku) <> ''
          AND LOWER(COALESCE(o.status, '')) NOT IN ('cancelled', 'canceled', 'returned', 'failed')
          AND o.sale_date >= a.max_dt - make_interval(days => :days)
        GROUP BY 1, 2, 3, 4
        """,
        {"days": days},
    )

    oms_combos_task = dbs.query_rows(
        "oms",
        """
        SELECT UPPER(TRIM(ma_combo)) AS ma_combo,
               UPPER(TRIM(inventory_item_code)) AS target_sku,
               COALESCE(quantity, 1)::int AS mult
        FROM misa_combos
        WHERE ma_combo IS NOT NULL AND inventory_item_code IS NOT NULL
        """,
    )

    oms_alias_task = (
        dbs.query_rows(
            "oms",
            """
            SELECT UPPER(TRIM(channel_sku)) AS channel_sku,
                   UPPER(TRIM(wms_sku)) AS wms_sku,
                   COALESCE(multiplier, 1)::int AS mult
            FROM sku_alias_mapping
            WHERE is_active IS TRUE
            """,
        )
        if has_sku_alias
        else None
    )

    sfa_sales_task = dbs.query_rows(
        "sfa",
        """
        WITH anchor AS (
            SELECT COALESCE(MAX("createdAt"), NOW()) AS max_dt FROM "order"
        )
        SELECT COALESCE(o.company_id, 'PIC') AS company_id,
               UPPER(TRIM(COALESCE(od.product_snapshot->>'skuCode', ''))) AS sku_code,
               MAX(COALESCE(od.product_snapshot->>'productName', '')) AS product_name,
               SUM(GREATEST(COALESCE(od.quantity, 0), 0))::float AS qty,
               ROUND(SUM(GREATEST(COALESCE(od.line_net_amount, 0), 0))::numeric, 0)::float AS revenue_vnd,
               COUNT(DISTINCT o.order_id) AS orders,
               SUM(CASE WHEN o.status IN ('PENDING', 'SYNC_PENDING', 'WAITING_FINANCE', 'WAITING_ADMIN', 'APPROVED', 'SHIPPING')
                        THEN GREATEST(COALESCE(od.quantity, 0), 0) ELSE 0 END)::float AS pending_qty
        FROM order_detail od
        INNER JOIN "order" o ON o.order_id = od.order_id
        CROSS JOIN anchor a
        WHERE o.status <> 'CANCELLED'
          AND o."createdAt" >= a.max_dt - make_interval(days => :days)
          AND COALESCE(od.product_snapshot->>'skuCode', '') <> ''
        GROUP BY 1, 2
        """,
        {"days": days},
    )

    coros: list[Any] = [
        wms_stock_task,
        wms_skus_task,
        oms_sales_task,
        oms_combos_task,
        sfa_sales_task,
    ]
    if oms_alias_task is not None:
        coros.append(oms_alias_task)

    gathered = await asyncio.gather(*coros)
    wms_stock_rows, wms_sku_rows, oms_sales_rows, oms_combo_rows, sfa_sales_rows = gathered[:5]
    oms_alias_rows = gathered[5] if oms_alias_task is not None else []

    wms_skus = {str(r["sku"]) for r in wms_sku_rows if r.get("sku")}
    # Include SKUs present in live stock table too
    wms_skus.update(str(r["sku_code"]) for r in wms_stock_rows if r.get("sku_code"))

    misa_combos: dict[str, list[tuple[str, int]]] = {}
    for row in oms_combo_rows:
        combo = str(row.get("ma_combo") or "").strip().upper()
        target = str(row.get("target_sku") or "").strip().upper()
        if combo and target:
            misa_combos.setdefault(combo, []).append((target, max(1, int(row.get("mult") or 1))))

    alias_map: dict[str, list[tuple[str, int]]] = {}
    for row in oms_alias_rows:
        ch = str(row.get("channel_sku") or "").strip().upper()
        tgt = str(row.get("wms_sku") or "").strip().upper()
        if ch and tgt:
            alias_map.setdefault(ch, []).append((tgt, max(1, int(row.get("mult") or 1))))

    payload = compute_cross_channel_metrics(
        wms_stock_rows=wms_stock_rows,
        oms_sales_rows=oms_sales_rows,
        sfa_sales_rows=sfa_sales_rows,
        wms_skus=wms_skus,
        alias_map=alias_map or None,
        misa_combos=misa_combos or None,
        window_days=days,
        include_valuation=include_valuation,
        keyword=keyword,
        focus_query=focus_query,
    )
    payload["database"] = "Cross-Channel Fusion (WMS × OMS × SFA · Read-Only)"
    payload["schema_flags"] = {
        "wms_warehouse_roles": has_wh_roles,
        "oms_canonical_company": has_oms_canonical,
        "oms_sku_alias_mapping": has_sku_alias,
    }

    counts = payload["counts"]
    summary = (
        f"Đối chiếu WMS×OMS×SFA ({days}N, khớp {payload['sku_match_coverage']['matched_pct']}% SKU): "
        f"{counts['replenishment_alerts_count']} SKU cần bổ sung KHO ONLINE, "
        f"{counts['fefo_clearance_targets_count']} SKU cận hạn ≤180N, "
        f"{counts['channel_conflicts_count']} xung đột B2B/Ecom"
    )
    return payload, summary
