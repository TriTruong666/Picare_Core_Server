"""Live SFA Sale Team & Member-by-Member Sales Analytics Engine (Read-Only).

Queries Picare SFA (`sale_team`, `sale_team_member`, `working_team`,
`working_team_support_member`, `sale_tracking`, `sale_tracking_detail`,
`"order"`, `payment_transaction`, `order_return`, `order_history`) combined with
Picare Core (`users`) to deliver 100% live, zero-UUID, team-level and
member-by-member B2B sales intelligence matching `Picare_Saleforce_Server`.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import Any

from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger

logger = get_logger("core_ai.tools.sfa_team_sales")

_HONORIFICS: frozenset[str] = frozenset(
    {"team", "nhom", "doi", "chi", "anh", "co", "chu", "em", "ban", "sep", "sale", "sales"}
)

_SFA_MEMBER_DETAIL_CUES: tuple[str, ...] = (
    "thanh vien",
    "tung thanh vien",
    "chi tiet thanh vien",
    "tung nhan vien",
    "tung sale",
    "tung ban",
    "moi nguoi",
    "ai ban",
    "ai cao nhat",
    "bang xep hang",
    "leaderboard",
    "xep hang",
    "hoa hong",
    "commission",
    "doi ngu",
    "nhan su ban",
    "cac team",
    "toan bo team",
    "so sanh team",
    "so sanh cac team",
    "chi tiet team",
    "chiet khau",
    "khuyen mai",
    "ctkm",
    "hang tang",
    "qua tang",
)

_MONTH_RE = re.compile(r"(?:thang|tháng|t)\s*0?(\d{1,2})(?:\s*[/\-]\s*(20\d{2}))?", re.IGNORECASE)
_ISO_MONTH_RE = re.compile(r"(20\d{2})-(0[1-9]|1[0-2])")


def fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", str(raw)).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def _clean_note_name(note: str | None) -> str:
    if not note:
        return ""
    cleaned = str(note).strip()
    cleaned = re.sub(r"^(?:Leader|Thành viên|Thanh vien|Member|NV|Sale)\s*[-–:]\s*", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _extract_requested_month(focus_query: str | None) -> str | None:
    if not focus_query:
        return None
    m_iso = _ISO_MONTH_RE.search(focus_query)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}"
    folded = fold_vn(focus_query)
    m = _MONTH_RE.search(folded)
    if m:
        month_num = int(m.group(1))
        if 1 <= month_num <= 12:
            year = m.group(2) or "2026"
            return f"{year}-{month_num:02d}"
    return None


def resolve_sfa_focus_bucket(focus_query: str | None) -> str:
    """Deterministic SWR cache bucket for SFA team/member focus queries."""
    if not focus_query:
        return "sfa:general"
    folded = fold_vn(focus_query)
    if not folded:
        return "sfa:general"

    # Extract meaningful tokens (excluding stopwords) so team/member queries don't share stale buckets
    stopwords = {
        "sfa",
        "b2b",
        "so",
        "ban",
        "doanh",
        "thu",
        "cua",
        "trong",
        "cho",
        "xem",
        "kiem",
        "tra",
        "bao",
        "cao",
        "chi",
        "tiet",
        "the",
        "nao",
        "nhieu",
        "voi",
        "va",
        "cac",
        "em",
        "anh",
        "sep",
        "minh",
        "toi",
        "giup",
        "tinh",
        "hinh",
        "kinh",
        "hien",
        "tai",
        "nay",
    }
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9]+", folded)
        if len(tok) >= 2 and tok not in stopwords
    ]
    if not tokens:
        return "sfa:general"
    # Keep stable sorted unique signature (up to 6 tokens)
    sig = "_".join(sorted(dict.fromkeys(tokens))[:6])
    return f"sfa:{sig[:64]}"


def _extract_name_aliases(display_name: str) -> list[str]:
    """Generate robust Vietnamese search aliases for a team or person name."""
    folded = fold_vn(display_name)
    if not folded:
        return []
    aliases: list[str] = [folded]
    # Remove leading "team " prefix
    no_team = re.sub(r"^team\s+", "", folded).strip()
    if no_team and no_team not in aliases:
        aliases.append(no_team)
    # Remove honorifics like "chi ", "anh ", "sale "
    parts = [p for p in no_team.split() if p not in _HONORIFICS]
    core = " ".join(parts).strip()
    if core and len(core) >= 3 and core not in aliases:
        aliases.append(core)
    # Last 2 words (e.g., "le thi thu" -> "thi thu", "phan thi thanh nga" -> "thanh nga")
    if len(parts) >= 2:
        last_two = " ".join(parts[-2:])
        if len(last_two) >= 4 and last_two not in aliases:
            aliases.append(last_two)
    # Single distinctive given name when team specifically uses it (e.g. "cuc", "diem", "thuy", "hang", "denti")
    if len(parts) == 1 and len(parts[0]) >= 3:
        if parts[0] not in aliases:
            aliases.append(parts[0])
        if folded.startswith("team ") and f"team {parts[0]}" not in aliases:
            aliases.append(f"team {parts[0]}")
    return aliases


def _alias_matches_query(alias: str, folded_query: str) -> bool:
    if not alias or not folded_query:
        return False
    # Require word boundary match so "thu" ("doanh thu") & "hang" ("khách hàng", "đơn hàng") never false-match!
    if alias in {"thu", "tam", "nam", "an", "hang"}:
        # Short common Vietnamese words must appear with full 2-word name or honorific (e.g. "chi hang", "team hang", "trinh hang")
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", folded_query))


def match_focused_teams_and_members(
    focus_query: str | None,
    *,
    teams: list[dict[str, Any]],
    members_by_team: dict[str, list[dict[str, Any]]],
) -> tuple[list[str], list[str], bool]:
    """Return `(matched_team_ids, matched_member_ids, wants_all_teams_detail)`."""
    folded = fold_vn(focus_query)
    if not folded:
        return [], [], False

    matched_team_ids: list[str] = []
    matched_member_ids: list[str] = []

    for team in teams:
        tid = str(team["sale_team_id"])
        tname = str(team.get("sale_team_name") or "")
        leader_name = str(team.get("leader_name") or "")
        team_aliases = _extract_name_aliases(tname) + _extract_name_aliases(leader_name)
        if any(_alias_matches_query(al, folded) for al in team_aliases) and tid not in matched_team_ids:
            matched_team_ids.append(tid)

        for mem in members_by_team.get(tid, []):
            uid = str(mem["user_id"])
            mname = str(mem.get("member_name") or "")
            # Full name & last 2 words (safe against "doanh thu" collision)
            m_aliases = _extract_name_aliases(mname)
            if any(_alias_matches_query(al, folded) for al in m_aliases):
                if uid not in matched_member_ids:
                    matched_member_ids.append(uid)
                if tid not in matched_team_ids:
                    matched_team_ids.append(tid)

    wants_all_teams_detail = bool(
        not matched_team_ids and any(cue in folded for cue in _SFA_MEMBER_DETAIL_CUES)
    )
    return matched_team_ids, matched_member_ids, wants_all_teams_detail


async def _resolve_user_names(
    dbs: ExternalDbRegistry,
    user_ids: list[str],
    note_fallback_by_uid: dict[str, str],
) -> dict[str, str]:
    """Resolve 100% human-readable names via core.users -> sfa.order_history -> sale_team_member.note."""
    clean_ids = sorted({str(uid).strip() for uid in user_ids if uid and str(uid).strip()})
    resolved: dict[str, str] = {}
    if not clean_ids:
        return resolved

    # Tier 1: Picare Core `users` table (canonical account names)
    if dbs.is_configured("core"):
        try:
            core_rows = await dbs.query_rows(
                "core",
                "SELECT user_id::text AS user_id, name FROM users WHERE user_id::text = ANY(:ids)",
                {"ids": clean_ids},
            )
            for r in core_rows:
                uid = str(r.get("user_id") or "")
                nm = str(r.get("name") or "").strip()
                if uid and nm:
                    resolved[uid] = nm
        except Exception as exc:  # noqa: BLE001
            logger.warning("sfa_core_user_resolve_failed", error=str(exc)[:180])

    # Tier 2: SFA `order_history` actor_name for any remaining UUIDs
    missing_ids = [uid for uid in clean_ids if uid not in resolved]
    if missing_ids:
        try:
            oh_rows = await dbs.query_rows(
                "sfa",
                """
                SELECT DISTINCT ON (actor_id) actor_id, actor_name
                FROM order_history
                WHERE actor_id = ANY(:ids)
                  AND actor_name IS NOT NULL
                  AND TRIM(actor_name) <> ''
                ORDER BY actor_id, "createdAt" DESC
                """,
                {"ids": missing_ids},
            )
            for r in oh_rows:
                uid = str(r.get("actor_id") or "")
                nm = str(r.get("actor_name") or "").strip()
                if uid and nm:
                    resolved[uid] = nm
        except Exception as exc:  # noqa: BLE001
            logger.warning("sfa_order_history_name_resolve_failed", error=str(exc)[:180])

    # Tier 3: Cleaned `sale_team_member.note` fallback (e.g., "Thành viên - Lê Thị Thu" -> "Lê Thị Thu")
    for uid in clean_ids:
        if uid not in resolved:
            fallback = _clean_note_name(note_fallback_by_uid.get(uid))
            if fallback:
                resolved[uid] = fallback
            else:
                resolved[uid] = f"NV SFA ({uid[:6]})"

    return resolved


async def fetch_sfa_team_and_member_analytics(
    dbs: ExternalDbRegistry,
    *,
    focus_query: str | None = None,
) -> dict[str, Any]:
    """Query comprehensive live team + member sales metrics from SFA & Core DBs."""
    teams_task = dbs.query_rows(
        "sfa",
        """
        SELECT sale_team_id::text AS sale_team_id,
               sale_team_name,
               sale_leader_id::text AS sale_leader_id,
               status,
               note
        FROM sale_team
        ORDER BY sale_team_name
        """,
    )
    members_task = dbs.query_rows(
        "sfa",
        """
        SELECT sale_team_id::text AS sale_team_id,
               user_id::text AS user_id,
               status,
               note
        FROM sale_team_member
        ORDER BY sale_team_id, id
        """,
    )
    support_task = dbs.query_rows(
        "sfa",
        """
        SELECT wt.sale_team_id::text AS sale_team_id,
               wt.working_team_id::text AS working_team_id,
               wt.working_team_name,
               wt.is_independent_sale,
               sm.user_id::text AS support_user_id,
               sm.role AS support_role,
               sm.status AS support_status
        FROM working_team wt
        LEFT JOIN working_team_support_member sm
          ON sm.working_team_id = wt.working_team_id
         AND sm.status = 'ACTIVE'
        WHERE wt.status = 'ACTIVE'
        ORDER BY wt.sale_team_id, wt.working_team_name, sm.role
        """,
    )
    # Member-level monthly recognized revenue + returns + commission + units (exact SFA SaleTrackingService logic)
    member_tracking_task = dbs.query_rows(
        "sfa",
        """
        WITH order_agg AS (
            SELECT t.sale_team_id::text AS sale_team_id,
                   t.sale_user_id::text AS sale_user_id,
                   TO_CHAR(t.booking_date, 'YYYY-MM') AS month,
                   t.order_id,
                   MAX(COALESCE(t.recognized_revenue_amount, 0)) AS recognized_revenue_vnd,
                   MAX(COALESCE(t.returned_amount, 0)) AS returned_amount_vnd,
                   MAX(COALESCE(t.collected_amount, 0)) AS recognized_collected_vnd,
                   COALESCE(SUM(COALESCE(d.quantity, 0)), 0) AS units_sold,
                   COALESCE(SUM(COALESCE(d.commission_amount, 0)), 0) AS commission_vnd,
                   COALESCE(
                       SUM(CASE WHEN d.is_sale_main THEN COALESCE(d.commissionable_amount, 0) ELSE 0 END),
                       0
                   ) AS main_brand_revenue_vnd
            FROM sale_tracking t
            INNER JOIN "order" o ON o.order_id = t.order_id
            LEFT JOIN sale_tracking_detail d ON d.sale_tracking_id = t.sale_tracking_id
            WHERE t.tracking_status = 'REVENUE_RECOGNIZED'
              AND t.order_status <> 'CANCELLED'
              AND o.status <> 'CANCELLED'
              AND COALESCE(t.recognized_revenue_amount, 0) > 0
            GROUP BY 1, 2, 3, 4
        )
        SELECT sale_team_id,
               sale_user_id,
               month,
               COUNT(*) AS recognized_orders,
               ROUND(SUM(recognized_revenue_vnd)::numeric, 0) AS recognized_revenue_vnd,
               ROUND(SUM(returned_amount_vnd)::numeric, 0) AS returned_amount_vnd,
               ROUND(SUM(recognized_revenue_vnd)::numeric, 0) AS net_recognized_revenue_vnd,
               ROUND(SUM(recognized_collected_vnd)::numeric, 0) AS recognized_collected_vnd,
               SUM(units_sold)::bigint AS units_sold,
               ROUND(SUM(commission_vnd)::numeric, 0) AS commission_vnd,
               ROUND(SUM(main_brand_revenue_vnd)::numeric, 0) AS main_brand_revenue_vnd
        FROM order_agg
        GROUP BY 1, 2, 3
        ORDER BY 3 DESC, 5 DESC
        """,
    )
    # Member-level monthly Gross Order Value (GMV by order createdAt in VN timezone)
    member_gmv_task = dbs.query_rows(
        "sfa",
        """
        SELECT wt.sale_team_id::text AS sale_team_id,
               o.created_by::text AS sale_user_id,
               TO_CHAR(o."createdAt" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
               COUNT(*) AS active_created_orders,
               ROUND(SUM(COALESCE(o.total_amount, 0))::numeric, 0) AS gross_order_value_vnd
        FROM "order" o
        INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
        WHERE o.status <> 'CANCELLED'
          AND wt.sale_team_id IS NOT NULL
        GROUP BY 1, 2, 3
        ORDER BY 3 DESC, 5 DESC
        """,
    )
    # Member-level monthly real Cash Collections (payment_transaction COLLECTION by occurred_at VN)
    member_cash_task = dbs.query_rows(
        "sfa",
        """
        SELECT wt.sale_team_id::text AS sale_team_id,
               o.created_by::text AS sale_user_id,
               TO_CHAR(pt.occurred_at AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') AS month,
               ROUND(SUM(COALESCE(pt.amount, 0))::numeric, 0) AS collected_cash_vnd
        FROM payment_transaction pt
        INNER JOIN "order" o ON o.order_id = pt.order_id
        INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
        WHERE pt.occurred_at IS NOT NULL
          AND pt.transaction_type = 'COLLECTION'
          AND wt.sale_team_id IS NOT NULL
        GROUP BY 1, 2, 3
        ORDER BY 3 DESC, 4 DESC
        """,
    )
    requested_month_early = _extract_requested_month(focus_query)
    promo_month_sql = (
        "AND TO_CHAR(o.\"createdAt\" AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYY-MM') = :req_mo"
        if requested_month_early
        else ""
    )
    promo_params = {"req_mo": requested_month_early} if requested_month_early else {}
    # Team-level product discount (PERCENT), order discount & gift promotion (GIFT/is_gift) usage
    team_discount_promo_task = dbs.query_rows(
        "sfa",
        f"""
        WITH order_stats AS (
            SELECT wt.sale_team_id::text AS sale_team_id,
                   o.order_id,
                   COALESCE(o.order_discount_amount, 0) AS order_discount_amount,
                   COALESCE(o.total_amount, 0) AS total_amount,
                   BOOL_OR(COALESCE(od.line_item_discount_amount, 0) > 0 AND od.is_gift IS DISTINCT FROM TRUE) AS has_product_discount,
                   BOOL_OR(COALESCE(o.order_discount_amount, 0) > 0) AS has_order_discount,
                   BOOL_OR(od.is_gift IS TRUE) AS has_gift_promo,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN 1 ELSE 0 END) AS paid_lines,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE AND COALESCE(od.line_item_discount_amount, 0) > 0 THEN 1 ELSE 0 END) AS discounted_lines,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS paid_qty,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) ELSE 0 END) AS gift_qty,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_item_amount, 0) ELSE 0 END) AS line_gross_vnd,
                   SUM(CASE WHEN od.is_gift IS DISTINCT FROM TRUE THEN COALESCE(od.line_item_discount_amount, 0) ELSE 0 END) AS line_disc_vnd,
                   SUM(CASE WHEN od.is_gift IS TRUE THEN COALESCE(od.quantity, 0) * COALESCE(od.unit_list_price, 0) ELSE 0 END) AS gift_list_value_vnd
            FROM "order" o
            INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
            LEFT JOIN order_detail od ON od.order_id = o.order_id
            WHERE o.status <> 'CANCELLED'
              AND wt.sale_team_id IS NOT NULL
              {promo_month_sql}
            GROUP BY 1, 2, 3, 4
        )
        SELECT sale_team_id,
               COUNT(*) AS active_orders,
               COUNT(*) FILTER (WHERE has_product_discount) AS orders_with_product_discount,
               COUNT(*) FILTER (WHERE has_order_discount) AS orders_with_order_discount,
               COUNT(*) FILTER (WHERE has_gift_promo) AS orders_with_gift_promo,
               COUNT(*) FILTER (WHERE has_product_discount OR has_order_discount OR has_gift_promo) AS orders_with_any_promo,
               SUM(paid_lines)::bigint AS paid_lines,
               SUM(discounted_lines)::bigint AS discounted_lines,
               SUM(paid_qty)::bigint AS paid_qty,
               SUM(gift_qty)::bigint AS gift_qty,
               ROUND(SUM(line_gross_vnd)::numeric, 0) AS line_gross_vnd,
               ROUND(SUM(line_disc_vnd)::numeric, 0) AS product_discount_vnd,
               ROUND(SUM(order_discount_amount)::numeric, 0) AS order_discount_vnd,
               ROUND(SUM(gift_list_value_vnd)::numeric, 0) AS gift_list_value_vnd,
               ROUND(SUM(total_amount)::numeric, 0) AS net_gmv_vnd
        FROM order_stats
        GROUP BY 1
        """,
        promo_params,
    )

    (
        teams_rows,
        members_rows,
        support_rows,
        tracking_rows,
        gmv_rows,
        cash_rows,
        discount_promo_rows,
    ) = await asyncio.gather(
        teams_task,
        members_task,
        support_task,
        member_tracking_task,
        member_gmv_task,
        member_cash_task,
        team_discount_promo_task,
    )

    # Collect every user_id & fallback note for 100% human name resolution
    all_uids: set[str] = set()
    note_fallbacks: dict[str, str] = {}
    for t in teams_rows:
        if t.get("sale_leader_id"):
            all_uids.add(str(t["sale_leader_id"]))
    for m in members_rows:
        uid = str(m.get("user_id") or "")
        if uid:
            all_uids.add(uid)
            if m.get("note"):
                note_fallbacks[uid] = str(m["note"])
    for s in support_rows:
        if s.get("support_user_id"):
            all_uids.add(str(s["support_user_id"]))
    for r in tracking_rows:
        if r.get("sale_user_id"):
            all_uids.add(str(r["sale_user_id"]))
    for r in gmv_rows:
        if r.get("sale_user_id"):
            all_uids.add(str(r["sale_user_id"]))

    user_names = await _resolve_user_names(dbs, list(all_uids), note_fallbacks)

    # Organize working teams & active support staff per sale_team_id
    working_teams_by_tid: dict[str, set[str]] = {}
    support_by_tid: dict[str, list[dict[str, str]]] = {}
    seen_support: set[tuple[str, str, str]] = set()
    for sr in support_rows:
        tid = str(sr.get("sale_team_id") or "")
        if not tid:
            continue
        wt_name = str(sr.get("working_team_name") or "").strip()
        if wt_name:
            working_teams_by_tid.setdefault(tid, set()).add(wt_name)
        suid = str(sr.get("support_user_id") or "")
        srole = str(sr.get("support_role") or "")
        if suid and (tid, suid, srole) not in seen_support:
            seen_support.add((tid, suid, srole))
            support_by_tid.setdefault(tid, []).append(
                {
                    "name": user_names.get(suid, f"Support ({suid[:6]})"),
                    "role": srole,
                }
            )

    # Index member roster per team (including any active rep with sales even if missing from sale_team_member)
    team_meta_by_id: dict[str, dict[str, Any]] = {}
    members_by_team: dict[str, list[dict[str, Any]]] = {}
    seen_team_member: set[tuple[str, str]] = set()

    for t in teams_rows:
        tid = str(t["sale_team_id"])
        leader_uid = str(t.get("sale_leader_id") or "")
        team_meta_by_id[tid] = {
            "sale_team_id": tid,
            "sale_team_name": str(t.get("sale_team_name") or ""),
            "sale_leader_id": leader_uid,
            "leader_name": user_names.get(leader_uid, "") if leader_uid else "",
            "status": str(t.get("status") or "ACTIVE"),
            "working_teams": sorted(working_teams_by_tid.get(tid, set())),
            "support_members": support_by_tid.get(tid, []),
        }
        members_by_team[tid] = []

    for m in members_rows:
        tid = str(m.get("sale_team_id") or "")
        uid = str(m.get("user_id") or "")
        if not tid or not uid or tid not in team_meta_by_id:
            continue
        if (tid, uid) in seen_team_member:
            continue
        seen_team_member.add((tid, uid))
        is_leader = uid == team_meta_by_id[tid]["sale_leader_id"]
        members_by_team[tid].append(
            {
                "user_id": uid,
                "member_name": user_names.get(uid, f"NV ({uid[:6]})"),
                "role_in_team": "Leader" if is_leader else "Thành viên",
                "status": str(m.get("status") or "ACTIVE"),
            }
        )

    # Merge monthly metrics per (team_id, user_id, month)
    # key -> dict of metrics
    cell_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    all_months: set[str] = set()

    def _get_cell(tid: str, uid: str, month: str) -> dict[str, Any]:
        all_months.add(month)
        if tid in team_meta_by_id and (tid, uid) not in seen_team_member:
            seen_team_member.add((tid, uid))
            is_leader = uid == team_meta_by_id[tid]["sale_leader_id"]
            members_by_team[tid].append(
                {
                    "user_id": uid,
                    "member_name": user_names.get(uid, f"NV ({uid[:6]})"),
                    "role_in_team": "Leader" if is_leader else "Thành viên",
                    "status": "ACTIVE",
                }
            )
        k = (tid, uid, month)
        if k not in cell_map:
            cell_map[k] = {
                "month": month,
                "recognized_orders": 0,
                "recognized_revenue_vnd": 0,
                "returned_amount_vnd": 0,
                "net_recognized_revenue_vnd": 0,
                "recognized_collected_vnd": 0,
                "units_sold": 0,
                "commission_vnd": 0,
                "main_brand_revenue_vnd": 0,
                "active_created_orders": 0,
                "gross_order_value_vnd": 0,
                "collected_cash_vnd": 0,
            }
        return cell_map[k]

    for r in tracking_rows:
        tid = str(r.get("sale_team_id") or "")
        uid = str(r.get("sale_user_id") or "")
        month = str(r.get("month") or "")
        if not tid or not uid or not month:
            continue
        c = _get_cell(tid, uid, month)
        c["recognized_orders"] += int(_num(r.get("recognized_orders")))
        c["recognized_revenue_vnd"] += int(round(_num(r.get("recognized_revenue_vnd"))))
        c["returned_amount_vnd"] += int(round(_num(r.get("returned_amount_vnd"))))
        c["net_recognized_revenue_vnd"] += int(round(_num(r.get("net_recognized_revenue_vnd"))))
        c["recognized_collected_vnd"] += int(round(_num(r.get("recognized_collected_vnd"))))
        c["units_sold"] += int(_num(r.get("units_sold")))
        c["commission_vnd"] += int(round(_num(r.get("commission_vnd"))))
        c["main_brand_revenue_vnd"] += int(round(_num(r.get("main_brand_revenue_vnd"))))

    for r in gmv_rows:
        tid = str(r.get("sale_team_id") or "")
        uid = str(r.get("sale_user_id") or "")
        month = str(r.get("month") or "")
        if not tid or not uid or not month:
            continue
        c = _get_cell(tid, uid, month)
        c["active_created_orders"] += int(_num(r.get("active_created_orders")))
        c["gross_order_value_vnd"] += int(round(_num(r.get("gross_order_value_vnd"))))

    for r in cash_rows:
        tid = str(r.get("sale_team_id") or "")
        uid = str(r.get("sale_user_id") or "")
        month = str(r.get("month") or "")
        if not tid or not uid or not month:
            continue
        c = _get_cell(tid, uid, month)
        c["collected_cash_vnd"] += int(round(_num(r.get("collected_cash_vnd"))))

    sorted_months = sorted(all_months, reverse=True)
    latest_months = sorted_months[:2]  # e.g., ["2026-12", "2026-11"]
    requested_month = _extract_requested_month(focus_query)

    # Aggregate full metrics per team and per member
    def _empty_totals() -> dict[str, Any]:
        return {
            "recognized_orders": 0,
            "recognized_revenue_vnd": 0,
            "returned_amount_vnd": 0,
            "net_recognized_revenue_vnd": 0,
            "recognized_collected_vnd": 0,
            "active_created_orders": 0,
            "gross_order_value_vnd": 0,
            "collected_cash_vnd": 0,
            "units_sold": 0,
            "commission_vnd": 0,
            "main_brand_revenue_vnd": 0,
        }

    def _add_into(dst: dict[str, Any], src: dict[str, Any]) -> None:
        for k in (
            "recognized_orders",
            "recognized_revenue_vnd",
            "returned_amount_vnd",
            "net_recognized_revenue_vnd",
            "recognized_collected_vnd",
            "active_created_orders",
            "gross_order_value_vnd",
            "collected_cash_vnd",
            "units_sold",
            "commission_vnd",
            "main_brand_revenue_vnd",
        ):
            dst[k] += int(src.get(k, 0))

    def _finalize_totals(t: dict[str, Any]) -> dict[str, Any]:
        recog = t["recognized_revenue_vnd"]
        orders = t["recognized_orders"]
        out = dict(t)
        out["aov_vnd"] = int(round(recog / orders)) if orders > 0 else 0
        out["collection_rate_pct"] = (
            round((t["recognized_collected_vnd"] * 100.0) / recog, 1) if recog > 0 else 0.0
        )
        return out

    team_totals_by_id: dict[str, dict[str, Any]] = {}
    team_monthly_by_id: dict[str, dict[str, dict[str, Any]]] = {}
    member_totals_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    member_monthly_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for (tid, uid, month), cell in cell_map.items():
        _add_into(team_totals_by_id.setdefault(tid, _empty_totals()), cell)
        _add_into(team_monthly_by_id.setdefault(tid, {}).setdefault(month, _empty_totals()), cell)
        _add_into(member_totals_by_key.setdefault((tid, uid), _empty_totals()), cell)
        member_monthly_by_key.setdefault((tid, uid), []).append(cell)

    for mlist in member_monthly_by_key.values():
        mlist.sort(key=lambda x: x["month"], reverse=True)

    # Match focused teams / members from user query
    team_list = list(team_meta_by_id.values())
    focused_team_ids, focused_member_ids, wants_all_teams_detail = match_focused_teams_and_members(
        focus_query,
        teams=team_list,
        members_by_team=members_by_team,
    )

    # Build standardized discount & promotion metrics per team
    discount_promo_by_tid: dict[str, dict[str, Any]] = {}
    for dr in discount_promo_rows:
        tid = str(dr.get("sale_team_id") or "")
        if not tid:
            continue
        act_ord = int(_num(dr.get("active_orders")))
        ord_prod_disc = int(_num(dr.get("orders_with_product_discount")))
        ord_order_disc = int(_num(dr.get("orders_with_order_discount")))
        ord_gift = int(_num(dr.get("orders_with_gift_promo")))
        ord_any = int(_num(dr.get("orders_with_any_promo")))
        ord_full_price = max(0, act_ord - ord_any)
        paid_lines = int(_num(dr.get("paid_lines")))
        disc_lines = int(_num(dr.get("discounted_lines")))
        paid_qty = int(_num(dr.get("paid_qty")))
        gift_qty = int(_num(dr.get("gift_qty")))
        total_outflow_qty = paid_qty + gift_qty
        line_gross = int(round(_num(dr.get("line_gross_vnd"))))
        prod_disc_vnd = int(round(_num(dr.get("product_discount_vnd"))))
        order_disc_vnd = int(round(_num(dr.get("order_discount_vnd"))))
        gift_list_vnd = int(round(_num(dr.get("gift_list_value_vnd"))))
        total_benefit_vnd = prod_disc_vnd + order_disc_vnd + gift_list_vnd
        total_list_base_vnd = line_gross + gift_list_vnd
        discount_promo_by_tid[tid] = {
            "scope": requested_month_early or "all_time",
            "active_orders": act_ord,
            "orders_with_product_discount": ord_prod_disc,
            "product_discount_order_rate_pct": round((ord_prod_disc * 100.0) / act_ord, 1) if act_ord > 0 else 0.0,
            "orders_with_order_discount": ord_order_disc,
            "orders_with_gift_promo": ord_gift,
            "gift_promo_order_rate_pct": round((ord_gift * 100.0) / act_ord, 1) if act_ord > 0 else 0.0,
            "orders_with_any_promo": ord_any,
            "any_promo_order_rate_pct": round((ord_any * 100.0) / act_ord, 1) if act_ord > 0 else 0.0,
            "full_price_orders": ord_full_price,
            "full_price_order_rate_pct": round((ord_full_price * 100.0) / act_ord, 1) if act_ord > 0 else 0.0,
            "paid_lines": paid_lines,
            "discounted_lines": disc_lines,
            "discounted_line_rate_pct": round((disc_lines * 100.0) / paid_lines, 1) if paid_lines > 0 else 0.0,
            "paid_qty": paid_qty,
            "gift_qty": gift_qty,
            "gift_unit_share_pct": round((gift_qty * 100.0) / total_outflow_qty, 1) if total_outflow_qty > 0 else 0.0,
            "line_gross_vnd": line_gross,
            "product_discount_vnd": prod_disc_vnd,
            "product_discount_value_rate_pct": round((prod_disc_vnd * 100.0) / line_gross, 1) if line_gross > 0 else 0.0,
            "order_discount_vnd": order_disc_vnd,
            "gift_list_value_vnd": gift_list_vnd,
            "total_promo_benefit_vnd": total_benefit_vnd,
            "effective_total_promo_rate_pct": round((total_benefit_vnd * 100.0) / total_list_base_vnd, 1) if total_list_base_vnd > 0 else 0.0,
        }

    # Build compact all-teams leaderboard (ALL 10 teams!)
    all_teams_leaderboard: list[dict[str, Any]] = []
    for tid, tmeta in team_meta_by_id.items():
        tot = _finalize_totals(team_totals_by_id.get(tid, _empty_totals()))
        dp = discount_promo_by_tid.get(tid)
        m_dict = team_monthly_by_id.get(tid, {})
        recent_months_compact: dict[str, dict[str, Any]] = {}
        months_to_show = list(dict.fromkeys(([requested_month] if requested_month else []) + latest_months))
        for ym in months_to_show:
            if ym and ym in m_dict:
                mt = m_dict[ym]
                recent_months_compact[ym] = {
                    "net_rev_vnd": mt["net_recognized_revenue_vnd"],
                    "gmv_vnd": mt["gross_order_value_vnd"],
                    "cash_vnd": mt["collected_cash_vnd"],
                    "orders": mt["recognized_orders"],
                }
        roster = members_by_team.get(tid, [])
        if focused_team_ids and not wants_all_teams_detail:
            # Compact leaderboard when focused team detail already carries full monthly/member granularity
            all_teams_leaderboard.append(
                {
                    "team": tmeta["sale_team_name"],
                    "leader": tmeta["leader_name"],
                    "members": [m["member_name"] for m in roster],
                    "net_rev_vnd": tot["net_recognized_revenue_vnd"],
                    "gmv_vnd": tot["gross_order_value_vnd"],
                    "orders": tot["recognized_orders"],
                    **(
                        {
                            "prod_disc_ord_pct": dp["product_discount_order_rate_pct"],
                            "gift_ord_pct": dp["gift_promo_order_rate_pct"],
                            "any_promo_ord_pct": dp["any_promo_order_rate_pct"],
                            "eff_promo_val_pct": dp["effective_total_promo_rate_pct"],
                        }
                        if dp
                        else {}
                    ),
                }
            )
        else:
            all_teams_leaderboard.append(
                {
                    "sale_team_name": tmeta["sale_team_name"],
                    "leader": tmeta["leader_name"],
                    "members": [m["member_name"] for m in roster],
                    "total_net_rev_vnd": tot["net_recognized_revenue_vnd"],
                    "total_gmv_vnd": tot["gross_order_value_vnd"],
                    "total_cash_vnd": tot["collected_cash_vnd"],
                    "total_orders": tot["recognized_orders"],
                    "total_commission_vnd": tot["commission_vnd"],
                    **({"discount_promo": dp} if dp else {}),
                    "recent_months": recent_months_compact,
                }
            )
    all_teams_leaderboard.sort(
        key=lambda x: (
            x.get("total_net_rev_vnd", x.get("net_rev_vnd", 0)),
            x.get("total_gmv_vnd", x.get("gmv_vnd", 0)),
        ),
        reverse=True,
    )

    # Build compact all-members summary across all teams (only ~19 reps total!)
    all_members_summary: list[dict[str, Any]] = []
    for tid, tmeta in team_meta_by_id.items():
        for m in members_by_team.get(tid, []):
            uid = m["user_id"]
            mtot = _finalize_totals(member_totals_by_key.get((tid, uid), _empty_totals()))
            m_months = {row["month"]: row for row in member_monthly_by_key.get((tid, uid), [])}
            recent_m: dict[str, dict[str, Any]] = {}
            months_to_show = list(dict.fromkeys(([requested_month] if requested_month else []) + latest_months))
            for ym in months_to_show:
                if ym and ym in m_months:
                    rm = m_months[ym]
                    recent_m[ym] = {
                        "net_rev_vnd": rm["net_recognized_revenue_vnd"],
                        "gmv_vnd": rm["gross_order_value_vnd"],
                        "cash_vnd": rm["collected_cash_vnd"],
                        "orders": rm["recognized_orders"],
                    }
            all_members_summary.append(
                {
                    "member_name": m["member_name"],
                    "role": m["role_in_team"],
                    "team": tmeta["sale_team_name"],
                    "total_net_rev_vnd": mtot["net_recognized_revenue_vnd"],
                    "total_gmv_vnd": mtot["gross_order_value_vnd"],
                    "total_cash_vnd": mtot["collected_cash_vnd"],
                    "total_orders": mtot["recognized_orders"],
                    "commission_vnd": mtot["commission_vnd"],
                    "recent_months": recent_m,
                }
            )
    all_members_summary.sort(
        key=lambda x: (x["total_net_rev_vnd"], x["total_gmv_vnd"]),
        reverse=True,
    )

    # Deep drill-down for focused team(s) (pipeline + top customers + top products + full per-member monthly + discounts!)
    focused_teams_detail: list[dict[str, Any]] = []
    if focused_team_ids:
        target_tids = focused_team_ids[:4]
        is_multi_team_compare = len(target_tids) >= 2
        member_months_cap = 2 if is_multi_team_compare else 5
        team_months_cap = 3 if is_multi_team_compare else 5
        top_n_cap = 3 if is_multi_team_compare else 5
        pipeline_task = dbs.query_rows(
            "sfa",
            """
            SELECT wt.sale_team_id::text AS sale_team_id,
                   o.status,
                   COUNT(*) AS order_count,
                   ROUND(SUM(COALESCE(o.total_amount, 0))::numeric, 0) AS total_amount_vnd
            FROM "order" o
            INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
            WHERE wt.sale_team_id::text = ANY(:tids)
            GROUP BY 1, 2
            ORDER BY 1, 4 DESC
            """,
            {"tids": target_tids},
        )
        top_customers_task = dbs.query_rows(
            "sfa",
            """
            SELECT wt.sale_team_id::text AS sale_team_id,
                   COALESCE(
                       NULLIF(TRIM(o.customer_snapshot->>'customerName'), ''),
                       NULLIF(TRIM(o.customer_snapshot->>'name'), ''),
                       o.ebiz_customer_code,
                       'Khách B2B'
                   ) AS customer_name,
                   o.created_by::text AS sale_user_id,
                   COUNT(*) AS orders,
                   ROUND(SUM(COALESCE(o.total_amount, 0))::numeric, 0) AS gmv_vnd
            FROM "order" o
            INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
            WHERE wt.sale_team_id::text = ANY(:tids)
              AND o.status <> 'CANCELLED'
            GROUP BY 1, 2, 3
            ORDER BY 1, 5 DESC
            """,
            {"tids": target_tids},
        )
        top_products_task = dbs.query_rows(
            "sfa",
            """
            SELECT wt.sale_team_id::text AS sale_team_id,
                   COALESCE(od.product_snapshot->>'skuCode', od.product_id) AS sku_code,
                   COALESCE(od.product_snapshot->>'productName', od.product_id) AS product_name,
                   SUM(COALESCE(od.quantity, 0))::bigint AS total_qty,
                   ROUND(SUM(COALESCE(od.line_net_amount, 0))::numeric, 0) AS order_net_value_vnd
            FROM order_detail od
            INNER JOIN "order" o ON o.order_id = od.order_id
            INNER JOIN working_team wt ON wt.working_team_id = o.working_team_id
            WHERE wt.sale_team_id::text = ANY(:tids)
              AND o.status <> 'CANCELLED'
              AND od.is_gift IS DISTINCT FROM TRUE
            GROUP BY 1, 2, 3
            ORDER BY 1, 5 DESC
            """,
            {"tids": target_tids},
        )
        pipe_rows, cust_rows, prod_rows = await asyncio.gather(
            pipeline_task, top_customers_task, top_products_task
        )

        pipe_by_tid: dict[str, list[dict[str, Any]]] = {}
        for r in pipe_rows:
            pipe_by_tid.setdefault(str(r["sale_team_id"]), []).append(
                {
                    "status": r["status"],
                    "orders": int(_num(r["order_count"])),
                    "amount_vnd": int(round(_num(r["total_amount_vnd"]))),
                }
            )
        cust_by_tid: dict[str, list[dict[str, Any]]] = {}
        for r in cust_rows:
            tid = str(r["sale_team_id"])
            lst = cust_by_tid.setdefault(tid, [])
            if len(lst) < 8:
                lst.append(
                    {
                        "customer_name": str(r["customer_name"]),
                        "owner": user_names.get(str(r["sale_user_id"]), "NV SFA"),
                        "orders": int(_num(r["orders"])),
                        "gmv_vnd": int(round(_num(r["gmv_vnd"]))),
                    }
                )
        prod_by_tid: dict[str, list[dict[str, Any]]] = {}
        for r in prod_rows:
            tid = str(r["sale_team_id"])
            lst = prod_by_tid.setdefault(tid, [])
            if len(lst) < 8:
                lst.append(
                    {
                        "sku_code": str(r["sku_code"]),
                        "product_name": str(r["product_name"]),
                        "qty": int(_num(r["total_qty"])),
                        "net_value_vnd": int(round(_num(r["order_net_value_vnd"]))),
                    }
                )

        for tid in target_tids:
            tmeta = team_meta_by_id[tid]
            ttot = _finalize_totals(team_totals_by_id.get(tid, _empty_totals()))
            team_net_total = max(0, ttot["net_recognized_revenue_vnd"])
            t_monthly_list = [
                {
                    "month": ym,
                    "recognized_orders": m_vals["recognized_orders"],
                    "net_recognized_revenue_vnd": m_vals["net_recognized_revenue_vnd"],
                    "returned_amount_vnd": m_vals["returned_amount_vnd"],
                    "active_created_orders": m_vals["active_created_orders"],
                    "gross_order_value_vnd": m_vals["gross_order_value_vnd"],
                    "collected_cash_vnd": m_vals["collected_cash_vnd"],
                    "commission_vnd": m_vals["commission_vnd"],
                }
                for ym, m_vals in sorted(team_monthly_by_id.get(tid, {}).items(), reverse=True)
            ][:team_months_cap]

            detailed_members: list[dict[str, Any]] = []
            for m in members_by_team.get(tid, []):
                uid = m["user_id"]
                mtot = _finalize_totals(member_totals_by_key.get((tid, uid), _empty_totals()))
                share_pct = (
                    round((mtot["net_recognized_revenue_vnd"] * 100.0) / team_net_total, 1)
                    if team_net_total > 0
                    else 0.0
                )
                m_months_list = [
                    {
                        "m": row["month"],
                        "ord": row["recognized_orders"],
                        "net_rev": row["net_recognized_revenue_vnd"],
                        "gmv": row["gross_order_value_vnd"],
                        "created_ord": row["active_created_orders"],
                        "cash": row["collected_cash_vnd"],
                        "comm": row["commission_vnd"],
                        "units": row["units_sold"],
                        **({"ret": row["returned_amount_vnd"]} if row["returned_amount_vnd"] > 0 else {}),
                    }
                    for row in member_monthly_by_key.get((tid, uid), [])[:member_months_cap]
                ]
                detailed_members.append(
                    {
                        "member_name": m["member_name"],
                        "role_in_team": m["role_in_team"],
                        "share_of_team_net_rev_pct": share_pct,
                        "all_time": {
                            "recognized_orders": mtot["recognized_orders"],
                            "net_recognized_revenue_vnd": mtot["net_recognized_revenue_vnd"],
                            "returned_amount_vnd": mtot["returned_amount_vnd"],
                            "active_created_orders": mtot["active_created_orders"],
                            "gross_order_value_vnd": mtot["gross_order_value_vnd"],
                            "collected_cash_vnd": mtot["collected_cash_vnd"],
                            "collection_rate_pct": mtot["collection_rate_pct"],
                            "commission_vnd": mtot["commission_vnd"],
                            "units_sold": mtot["units_sold"],
                        },
                        "monthly_breakdown": m_months_list,
                    }
                )
            detailed_members.sort(
                key=lambda x: (
                    x["all_time"]["net_recognized_revenue_vnd"],
                    x["all_time"]["gross_order_value_vnd"],
                ),
                reverse=True,
            )

            # Put exact `leader_name`, `discount_and_promo_summary` & `all_time_totals` FIRST so zero core fields ever truncate!
            focused_teams_detail.append(
                {
                    "sale_team_name": tmeta["sale_team_name"],
                    "leader_name": tmeta["leader_name"],
                    "member_count": len(detailed_members),
                    "requested_month": requested_month,
                    "discount_and_promo_summary": discount_promo_by_tid.get(tid, {}),
                    "all_time_totals": ttot,
                    "members_detail": detailed_members,
                    "support_members": tmeta["support_members"],
                    "monthly_totals": t_monthly_list,
                    "orders_by_status": pipe_by_tid.get(tid, []),
                    "top_customers": cust_by_tid.get(tid, [])[:top_n_cap],
                    "top_products": prod_by_tid.get(tid, [])[:top_n_cap],
                }
            )

    return {
        "focused_teams_detail": focused_teams_detail,
        "wants_all_teams_detail": wants_all_teams_detail,
        "requested_month": requested_month,
        "sale_teams_leaderboard": all_teams_leaderboard,
        "all_members_summary": all_members_summary,
    }
