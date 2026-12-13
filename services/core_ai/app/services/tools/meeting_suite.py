from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.core.config import Settings
from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger
from app.services.tools.pinote_suite import (
    VN_TZ,
    _call_pinote_json_llm,
    parse_vn_schedule_hint,
)

logger = get_logger("core_ai.tools.meeting_suite")


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", raw).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


_EXPLICIT_PINOTE_WORDS: tuple[str, ...] = (
    "pinote",
    "note lai",
    "note giup",
    "note dum",
    "note gium",
    "note cho",
    "tao note",
    "viet note",
    "luu note",
    "not lai",
    "ghi chu",
)

_MEETING_SCHEDULE_CUES: tuple[str, ...] = (
    "len lich hop",
    "len lich cuoc hop",
    "tao cuoc hop",
    "dat lich hop",
    "dat cuoc hop",
    "tao phong hop",
    "mo cuoc hop",
    "mo phong hop",
    "sap xep cuoc hop",
    "sap xep lich hop",
    "to chuc cuoc hop",
    "book lich hop",
    "doi lich hop",
    "chuyen lich hop",
    "set lich hop",
    "hen hop",
    "hop gap voi",
    "hop khan voi",
    "schedule meeting",
    "create meeting",
)

_MEETING_SCHEDULE_RE = re.compile(
    r"\b(?:len\s+lich|dat\s+lich|tao\s+lich|doi\s+lich|sap\s+xep|book|moi|set\s+lich)\b.{0,55}\b(?:cuoc\s+hop|phong\s+hop|hop)\b"
    r"|\b(?:cuoc\s+hop|phong\s+hop|hop)\b.{0,35}\b(?:len\s+lich|dat\s+lich|doi\s+lich|tao\s+phong|mo\s+phong)\b"
    r"|\b(?:moi|goi)\b.{0,35}\b(?:phong|ban\s+giam\s+doc|bgd|toan\s+cong\s+ty)\b.{0,20}\bhop\b",
    re.IGNORECASE,
)

_MEETING_FOLLOWUP_ACTION_CUES: tuple[str, ...] = (
    "len lich",
    "dat lich",
    "doi lich",
    "tao lai",
    "len lai",
    "book lai",
    "set lai",
    "tao di",
    "tao luon",
    "len di",
    "len luon",
    "ok tao",
    "cu tao",
    "mo di",
    "mo luon",
    "len giup",
    "tao giup",
)

_MEETING_HISTORY_ASSISTANT_PROMPT_CUES: tuple[str, ...] = (
    "ngay nao va luc may gio",
    "khung gio",
    "doi cuoc hop",
    "len lich cuoc hop",
    "tao phong hop",
    "muon moi phong ban",
    "thanh phan moi",
    "chua xac dinh ro phong ban",
    "chua neu gio bat dau",
    "goi y cac phong ban",
    "thoi gian moi",
    "thong tin cuoc hop",
    "cuoc hop toan cong ty",
)

_MEETING_HISTORY_TOPIC_CUES: tuple[str, ...] = (
    "cuoc hop",
    "phong hop",
    "lich hop",
    "len lich hop",
    "hop toan cong ty",
    "hop voi phong",
    "mo phong hop",
)

_MEETING_TIME_OR_AUDIENCE_RE = re.compile(
    r"\b\d{1,2}\s*(?:h|g|gio|:)\s*(?:\d{2})?\b"
    r"|\b(?:sang|chieu|toi|trua)\s*(?:nay|mai|hom\s+nay|ngay\s+mai)?\b"
    r"|\b(?:hom\s+nay|ngay\s+mai|ngay\s+mot|ngay\s+bay\s+gio|ngay\s+lap\s+tuc|thu\s+[2-7]|chu\s+nhat)\b"
    r"|\b(?:toan\s+cong\s+ty|ca\s+cong\s+ty|tat\s+ca\s+nhan\s+vien|ban\s+giam\s+doc|bgd|phong\s+\w+|cuoc\s+hop)\b",
    re.IGNORECASE,
)

_NON_MEETING_TOPIC_SWITCH_CUES: tuple[str, ...] = (
    "pinote o dau",
    "danh gia suc khoe tai chinh",
    "bao cao tai chinh",
    "ton kho",
    "doanh thu",
    "ngan sach",
    "tiktok",
    "chi phi",
)

_INSTANT_MEETING_CUES: tuple[str, ...] = (
    "ngay bay gio",
    "ngay lap tuc",
    "hop ngay",
    "hop lien",
    "mo ngay",
    "bat dau ngay",
)

_ALL_COMPANY_CUES: tuple[str, ...] = (
    "toan cong ty",
    "ca cong ty",
    "tat ca nhan vien",
    "tat ca moi nguoi",
    "toan the nhan vien",
    "toan the cong ty",
    "all hands",
    "all company",
)

# Alias map from common Vietnamese department shorthands -> canonical folded substrings
_DEPT_ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "tai chinh": ("tai chinh", "ke toan", "finance", "tc-kt", "tckt"),
    "kinh doanh": ("kinh doanh", "sales", "sale", "ban hang", "sfa"),
    "nhan su": ("nhan su", "hr", "hanh chinh", "hcns"),
    "marketing": ("marketing", "mkt", "truyen thong", "ecom", "e-commerce"),
    "kho": ("phong kho", "kho van", "wms", "kho hang"),
    "logistics": ("logistics", "giao van", "van chuyen"),
    "supply chain": ("supply chain", "chuoi cung ung"),
    "ql chat luong": ("ql chat luong", "quan ly chat luong", "chat luong", "qa", "qc"),
    "it": ("phong it", "cong nghe", "ky thuat", "phan mem", "bo phan it"),
    "admin": ("phong admin", "quan tri"),
    "ban giam doc": ("ban giam doc", "bgd", "ban lanh dao"),
}


@dataclass(frozen=True)
class MeetingScheduleIntent:
    wants_schedule: bool = False
    wants_instant: bool = False


def _extract_history_pairs(prior_history: list[Any] | None, *, limit: int = 6) -> list[tuple[str, str]]:
    if not prior_history:
        return []
    pairs: list[tuple[str, str]] = []
    for item in prior_history[-limit:]:
        if isinstance(item, dict):
            role = str(item.get("role") or "").strip().lower()
            content = str(item.get("content") or "").strip()
        else:
            role = str(getattr(item, "role", "") or "").strip().lower()
            content = str(getattr(item, "content", "") or "").strip()
        if role in {"user", "assistant"} and content:
            pairs.append((role, content))
    return pairs


def detect_meeting_schedule_intent(
    message: str,
    prior_history: list[Any] | None = None,
) -> MeetingScheduleIntent:
    """
    Distinguish true company Meeting Room scheduling ('lên lịch cho sếp 10h họp với phòng tài chính',
    or multi-turn follow-ups like 'Lên lịch lại cho sêps' -> '10h sáng hôm nay, cuộc họp BUD')
    from personal Pinote note-taking ('note lại 10h họp với Hasaki').
    """
    folded = _fold_vn(message)
    if not folded:
        return MeetingScheduleIntent()

    explicit_room = any(
        c in folded
        for c in (
            "tao cuoc hop",
            "tao phong hop",
            "mo phong hop",
            "mo cuoc hop",
            "len lich cuoc hop",
        )
    )
    # Pure app usage / how-to / location questions ('cách tạo cuộc họp ở đâu?') belong to Mobile App Guide
    is_howto_question = any(
        q in folded
        for q in (
            "o dau",
            "cho nao",
            "nhu the nao",
            "cach tao",
            "cach mo",
            "cach dat",
            "huong dan tao",
            "lam sao tao",
            "lam sao de tao",
            "route",
            "man hinh",
        )
    )
    if is_howto_question:
        return MeetingScheduleIntent()

    if not explicit_room and any(w in folded for w in _EXPLICIT_PINOTE_WORDS):
        return MeetingScheduleIntent()

    wants_schedule = any(cue in folded for cue in _MEETING_SCHEDULE_CUES) or bool(
        _MEETING_SCHEDULE_RE.search(folded)
    )

    if not wants_schedule and prior_history:
        pairs = _extract_history_pairs(prior_history, limit=4)
        if pairs and not any(k in folded for k in _NON_MEETING_TOPIC_SWITCH_CUES):
            last_assistant_folded = next(
                (_fold_vn(content) for role, content in reversed(pairs) if role == "assistant"),
                "",
            )
            recent_combined = " ".join(_fold_vn(content) for _, content in pairs)
            prev_assistant_asked_meeting = any(
                cue in last_assistant_folded for cue in _MEETING_HISTORY_ASSISTANT_PROMPT_CUES
            )
            recent_mentions_meeting = any(
                cue in recent_combined for cue in _MEETING_HISTORY_TOPIC_CUES
            )

            has_followup_action = any(cue in folded for cue in _MEETING_FOLLOWUP_ACTION_CUES)
            has_time_or_audience = bool(_MEETING_TIME_OR_AUDIENCE_RE.search(folded))

            if recent_mentions_meeting and has_followup_action and len(folded) <= 180 or (
                prev_assistant_asked_meeting
                and has_time_or_audience
                and len(folded) <= 180
                and "?" not in message
            ):
                wants_schedule = True

    if not wants_schedule:
        return MeetingScheduleIntent()

    wants_instant = any(cue in folded for cue in _INSTANT_MEETING_CUES)
    return MeetingScheduleIntent(wants_schedule=True, wants_instant=wants_instant)


def _is_real_bearer_auth(auth_header: str | None) -> bool:
    if not auth_header:
        return False
    cleaned = auth_header.strip()
    if not cleaned.lower().startswith("bearer "):
        return False
    token = cleaned[7:].strip()
    return bool(token) and not token.lower().startswith("dev-preview:")


async def auto_create_pinote_via_office(
    *,
    pinote_card: dict[str, Any],
    settings: Settings,
    auth_header: str | None,
) -> tuple[dict[str, Any], bool, str | None]:
    """
    Directly create & persist a personal Pinote via Picare Office Server (`POST /api/v1/pinotes`)
    using the authenticated user's own Bearer JWT (all 5 bots allowed, strictly user-scoped).
    Returns `(updated_card, auto_saved, error_note)`.
    """
    card = dict(pinote_card)
    base_url = settings.OFFICE_API_URL.strip().rstrip("/")
    if not base_url or not _is_real_bearer_auth(auth_header):
        return card, False, None

    headers = {
        "Authorization": auth_header.strip(),  # type: ignore[union-attr]
        "Content-Type": "application/json",
    }

    matched_tag_ids: list[str] = []
    suggested_names = [
        _fold_vn(str(t)) for t in (card.get("suggested_tags") or []) if str(t).strip()
    ]

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=2.5)) as client:
            if suggested_names:
                try:
                    t_resp = await client.get(
                        f"{base_url}/api/v1/pinotes/tags",
                        headers=headers,
                    )
                    if t_resp.status_code == 200:
                        t_body = t_resp.json()
                        raw_tags = t_body.get("data") if isinstance(t_body, dict) else []
                        if isinstance(raw_tags, list):
                            for tag in raw_tags:
                                if not isinstance(tag, dict):
                                    continue
                                t_id = str(tag.get("id") or tag.get("tagId") or "").strip()
                                t_name = _fold_vn(str(tag.get("name") or ""))
                                if t_id and t_name and t_name in suggested_names:
                                    matched_tag_ids.append(t_id)
                except Exception as tag_exc:  # noqa: BLE001
                    logger.debug("office_pinote_tags_fetch_skipped", error=str(tag_exc)[:120])

            payload: dict[str, Any] = {
                "title": str(card.get("title") or "").strip()[:200],
                "content": str(card.get("content") or "").strip()[:50000],
            }
            if matched_tag_ids:
                payload["tags"] = matched_tag_ids[:10]
            if isinstance(card.get("schedule"), dict):
                payload["schedule"] = card["schedule"]

            resp = await client.post(
                f"{base_url}/api/v1/pinotes",
                headers=headers,
                json=payload,
            )
            if resp.status_code in {200, 201}:
                body = resp.json()
                data = body.get("data") if isinstance(body, dict) else None
                note_id = ""
                if isinstance(data, dict):
                    note_id = str(data.get("id") or data.get("noteId") or data.get("note_id") or "").strip()
                if note_id:
                    card["status"] = "saved"
                    card["saved_note_id"] = note_id
                    card["auto_saved"] = True
                    return card, True, None

            err_msg = f"HTTP {resp.status_code}"
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and err_json.get("message"):
                    err_msg = str(err_json["message"])
            except Exception:  # noqa: BLE001
                pass
            logger.warning("office_pinote_auto_create_failed", status=resp.status_code, error=err_msg[:180])
            return card, False, err_msg
    except Exception as exc:  # noqa: BLE001
        logger.warning("office_pinote_auto_create_error", error=str(exc)[:180])
        return card, False, str(exc)[:140]


def _parse_duration_minutes(message: str) -> int:
    folded = _fold_vn(message)
    m_min = re.search(r"\b(\d{1,3})\s*(?:phut|p\b|min)\b", folded)
    if m_min:
        val = int(m_min.group(1))
        return max(15, min(120, val))
    if "tieng ruoi" in folded or "gio ruoi" in folded or "1h30" in folded:
        return 90
    m_hr = re.search(r"\b([12])\s*(?:tieng|gio)\b(?!\s*(?:sang|trua|chieu|toi|dem))", folded)
    if m_hr and any(k in folded for k in ("trong ", "keo dai", "thoi luong", "khoang ")):
        return max(15, min(120, int(m_hr.group(1)) * 60))
    return 60


def _format_meeting_time_label(
    date_iso: str,
    start_time: str,
    duration_minutes: int,
    schedule_type: str,
    now_vn: datetime,
) -> str:
    hh, mm = map(int, start_time.split(":"))
    end_total = hh * 60 + mm + duration_minutes
    end_hm = f"{(end_total // 60) % 24:02d}:{end_total % 60:02d}"
    if schedule_type == "INSTANT":
        return f"{start_time} – {end_hm} · Ngay lập tức"
    today_iso = now_vn.date().isoformat()
    tomorrow_iso = (now_vn.date() + timedelta(days=1)).isoformat()
    if date_iso == today_iso:
        day_label = "Hôm nay"
    elif date_iso == tomorrow_iso:
        day_label = "Ngày mai"
    else:
        y, m, d = date_iso.split("-")
        day_label = f"{d}/{m}/{y}"
    return f"{start_time} – {end_hm} · {day_label}"


def _match_departments(
    text: str,
    departments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    folded_text = _fold_vn(text)
    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for dept in departments:
        d_id = str(dept.get("id") or dept.get("department_id") or "").strip()
        d_name = str(dept.get("name") or dept.get("department_name") or "").strip()
        if not d_id or not d_name or d_id in seen_ids:
            continue
        folded_name = _fold_vn(d_name)
        bare_name = re.sub(r"^phong\s+", "", folded_name).strip()

        hit = bool(
            (folded_name and folded_name in folded_text)
            or (
                bare_name
                and len(bare_name) >= 3
                and re.search(rf"(?<!\w){re.escape(bare_name)}(?!\w)", folded_text)
            )
        )
        if not hit:
            for canon, aliases in _DEPT_ALIAS_MAP.items():
                if (canon in folded_name or bare_name == canon) and any(
                    re.search(rf"(?<!\w){re.escape(al)}(?!\w)", folded_text) for al in aliases
                ):
                    hit = True
                    break
        if hit:
            seen_ids.add(d_id)
            matched.append({"id": d_id, "name": d_name, "memberCount": int(dept.get("memberCount") or 0)})

    return matched


def _match_members(
    text: str,
    members: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    folded_text = _fold_vn(text)
    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for m in members:
        m_id = str(m.get("id") or m.get("member_id") or "").strip()
        full_name = str(m.get("fullName") or m.get("full_name") or "").strip()
        if not m_id or not full_name or m_id in seen_ids:
            continue
        folded_full = _fold_vn(full_name)
        parts = folded_full.split()
        short_two = " ".join(parts[-2:]) if len(parts) >= 2 else folded_full
        given = parts[-1] if parts else ""

        hit = bool(
            (len(folded_full) >= 4 and folded_full in folded_text)
            or (
                len(short_two) >= 4
                and re.search(rf"(?<!\w){re.escape(short_two)}(?!\w)", folded_text)
            )
            or (
                len(given) >= 3
                and re.search(
                    rf"\b(?:anh|chi|em|ban|sep|mr|ms|mrs)\s+{re.escape(given)}\b",
                    folded_text,
                )
            )
        )

        if hit:
            seen_ids.add(m_id)
            matched.append({"id": m_id, "fullName": full_name})

    return matched


async def _load_meeting_directory(
    *,
    settings: Settings,
    auth_header: str | None,
    dbs: ExternalDbRegistry | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Fetch live departments & active members via Office bootstrap API or read-only Office DB."""
    base_url = settings.OFFICE_API_URL.strip().rstrip("/")
    if base_url and _is_real_bearer_auth(auth_header):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=2.5)) as client:
                resp = await client.get(
                    f"{base_url}/api/v1/meetings/bootstrap",
                    headers={"Authorization": auth_header.strip()},  # type: ignore[union-attr]
                )
                if resp.status_code == 200:
                    data = (resp.json() or {}).get("data") or {}
                    depts = list(data.get("departments") or [])
                    members = list(data.get("members") or [])
                    total = int(data.get("companyTotalMembers") or len(members) or 1)
                    if depts or members:
                        return depts, members, total
        except Exception as exc:  # noqa: BLE001
            logger.debug("office_meeting_bootstrap_http_fallback", error=str(exc)[:140])

    if dbs is not None and dbs.is_configured("office"):
        try:
            dept_rows = await dbs.query_rows(
                "office",
                """
                SELECT d.department_id AS id, d.department_name AS name,
                       COUNT(m.member_id) FILTER (WHERE m.status = 'ACTIVE') AS member_count
                FROM departments d
                LEFT JOIN members m ON m.department_id = d.department_id
                GROUP BY d.department_id, d.department_name
                ORDER BY d.department_name ASC
                """,
            )
            member_rows = await dbs.query_rows(
                "office",
                """
                SELECT m.member_id AS id, m.user_id, m.full_name, m.department_id,
                       COALESCE(d.department_name, '') AS department_name
                FROM members m
                LEFT JOIN departments d ON d.department_id = m.department_id
                WHERE m.status = 'ACTIVE'
                ORDER BY m.full_name ASC
                LIMIT 300
                """,
            )
            depts = [
                {
                    "id": str(r["id"]),
                    "name": str(r["name"]),
                    "memberCount": int(r.get("member_count") or 0),
                }
                for r in dept_rows
            ]
            members = [
                {
                    "id": str(r["id"]),
                    "userId": str(r.get("user_id") or ""),
                    "fullName": str(r.get("full_name") or ""),
                    "departmentId": str(r.get("department_id") or ""),
                    "departmentName": str(r.get("department_name") or ""),
                }
                for r in member_rows
            ]
            return depts, members, max(1, len(members))
        except Exception as exc:  # noqa: BLE001
            logger.debug("office_meeting_directory_db_fallback_failed", error=str(exc)[:140])

    return [], [], 1


async def execute_ceo_meeting_schedule(
    *,
    message: str,
    settings: Settings,
    auth_header: str | None,
    dbs: ExternalDbRegistry | None,
    prior_history: list[Any] | None = None,
    now_vn: datetime | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """
    Exclusive Prototype-5 (CEO) automatic company meeting scheduler.
    Parses single- or multi-turn Vietnamese scheduling requests, resolves real Picare Office
    departments/members, and directly calls `POST /api/v1/meetings` (with smart 403 -> SPECIFIC_MEMBERS fallback).
    Returns `(meeting_action_card | None, system_directive_for_llm)`.
    """
    now = now_vn or datetime.now(VN_TZ)
    weekday_vn = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"][now.weekday()]
    history_pairs = _extract_history_pairs(prior_history, limit=6)
    recent_user_msgs = [content for role, content in history_pairs if role == "user"]
    prior_user_text = " | ".join(recent_user_msgs[-4:])
    history_context_block = "\n".join(
        f"- {'Sếp' if role == 'user' else 'Trợ lý'}: {content[:260]}"
        for role, content in history_pairs
    )

    intent = detect_meeting_schedule_intent(message, prior_history=prior_history)
    departments, members, company_total = await _load_meeting_directory(
        settings=settings,
        auth_header=auth_header,
        dbs=dbs,
    )

    dept_names_list = [str(d.get("name") or "") for d in departments if d.get("name")]
    det_sched_cur = parse_vn_schedule_hint(message, now_vn=now)
    det_sched_prev = parse_vn_schedule_hint(prior_user_text, now_vn=now) if prior_user_text else None
    det_sched = det_sched_cur or det_sched_prev
    det_duration = _parse_duration_minutes(message)
    if det_duration == 60 and prior_user_text:
        det_duration = _parse_duration_minutes(prior_user_text)

    # Fast LLM extraction to get clean meeting title, agenda, date/time & department hints (multi-turn aware)
    history_section = (
        f"Ngữ cảnh hội thoại gần nhất (kế thừa thành phần mời/thời gian nếu câu hiện tại của Sếp là lượt bổ sung hoặc yêu cầu lên lịch lại; luôn ưu tiên thông tin mới nhất ở câu hiện tại):\n{history_context_block}\n\n"
        if history_context_block
        else ""
    )
    prompt = (
        "Trích xuất thông tin tạo cuộc họp Picare Office từ yêu cầu của CEO thành JSON hợp lệ.\n"
        f"Thời điểm hiện tại (Việt Nam UTC+7): {now.strftime('%Y-%m-%d %H:%M')} ({weekday_vn}).\n"
        f"Danh sách phòng ban hiện có: {', '.join(dept_names_list) or '(chưa có)'}.\n"
        "Trả về ĐÚNG JSON:\n"
        "{\n"
        '  "title": "Tiêu đề cuộc họp ngắn gọn, trang trọng <= 90 ký tự",\n'
        '  "description": "Nội dung/chương trình họp ngắn gọn (hoặc chuỗi rỗng nếu không nêu)",\n'
        '  "scheduleType": "INSTANT" hoặc "SCHEDULED",\n'
        '  "dateIso": "YYYY-MM-DD" hoặc null,\n'
        '  "startTime": "HH:mm" hoặc null,\n'
        '  "durationMinutes": số nguyên từ 15 đến 120 (mặc định 60),\n'
        '  "allCompany": true hoặc false,\n'
        '  "departmentNames": ["tên phòng ban khớp trong danh sách trên"],\n'
        '  "memberNames": ["tên cá nhân được nêu nếu có"]\n'
        "}\n\n"
        f"{history_section}"
        f"Yêu cầu hiện tại của Sếp:\n{message.strip()[:1500]}"
    )
    ai_json = await _call_pinote_json_llm(settings, prompt=prompt, timeout_s=6.0) or {}

    schedule_type = "INSTANT" if intent.wants_instant or str(ai_json.get("scheduleType") or "").upper() == "INSTANT" else "SCHEDULED"

    date_iso = str(ai_json.get("dateIso") or "").strip()
    start_time = str(ai_json.get("startTime") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_iso):
        date_iso = str((det_sched or {}).get("startDate") or "")
    if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", start_time):
        start_time = str((det_sched or {}).get("time") or "")

    # If SCHEDULED but time is completely unspecified, ask Sếp 1 crisp clarifying sentence
    if schedule_type == "SCHEDULED" and not start_time:
        return None, (
            "\n\nHƯỚNG DẪN LÊN LỊCH CUỘC HỌP (PROTOTYPE-5): Sếp muốn đặt lịch cuộc họp nhưng "
            "chưa nêu giờ bắt đầu cụ thể. Hãy hỏi lại Sếp ngắn gọn trong 1 câu về khung giờ "
            "(và ngày nếu cần) để em tự động tạo phòng họp và gửi lịch mời ngay lập tức."
        )

    if schedule_type == "INSTANT":
        date_iso = now.date().isoformat()
        start_time = now.strftime("%H:%M")
    else:
        if not date_iso:
            hh, mm = map(int, start_time.split(":"))
            target_date = now.date() if (hh, mm) > (now.hour, now.minute) else now.date() + timedelta(days=1)
            date_iso = target_date.isoformat()
        else:
            # Ensure scheduled time isn't already in the past (> 5 min ago)
            try:
                y, mo, d = map(int, date_iso.split("-"))
                hh, mm = map(int, start_time.split(":"))
                cand_dt = datetime(y, mo, d, hh, mm, tzinfo=VN_TZ)
                if cand_dt < now - timedelta(minutes=5):
                    cand_dt = cand_dt + timedelta(days=1)
                    date_iso = cand_dt.date().isoformat()
            except ValueError:
                date_iso = now.date().isoformat()

    raw_dur = ai_json.get("durationMinutes")
    try:
        duration_minutes = max(15, min(120, int(raw_dur))) if raw_dur else det_duration
    except (TypeError, ValueError):
        duration_minutes = det_duration

    # Resolve audience cleanly (prioritize current message, then inherit from recent USER turns)
    folded_msg = _fold_vn(message)
    folded_prior_users = _fold_vn(prior_user_text)

    cur_all_company = any(c in folded_msg for c in _ALL_COMPANY_CUES)
    cur_dept_text = " ".join(
        [message, " ".join(str(x) for x in (ai_json.get("departmentNames") or []))]
    )
    cur_member_text = " ".join(
        [message, " ".join(str(x) for x in (ai_json.get("memberNames") or []))]
    )

    matched_depts = [] if cur_all_company else _match_departments(cur_dept_text, departments)
    matched_members = [] if (cur_all_company or matched_depts) else _match_members(cur_member_text, members)

    is_all_company = bool(cur_all_company)
    if not is_all_company and not matched_depts and not matched_members:
        if bool(ai_json.get("allCompany")) or any(c in folded_prior_users for c in _ALL_COMPANY_CUES):
            is_all_company = True
        elif prior_user_text:
            matched_depts = _match_departments(prior_user_text, departments)
            if not matched_depts:
                matched_members = _match_members(prior_user_text, members)

    if not is_all_company and not matched_depts and not matched_members:
        depts_preview = ", ".join(dept_names_list) if dept_names_list else "Phòng Tài Chính, Phòng Nhân Sự, Phòng kinh doanh..."
        return None, (
            "\n\nHƯỚNG DẪN LÊN LỊCH CUỘC HỌP (PROTOTYPE-5): Chưa xác định rõ phòng ban hoặc thành viên "
            "Sếp muốn mời họp. Hãy hỏi lại Sếp ngắn gọn trong 1 câu muốn mời **Toàn công ty**, "
            f"phòng ban hay nhân sự nào (ví dụ: {depts_preview}) để em tạo phòng họp và gửi lịch mời ngay. "
            "TUYỆT ĐỐI KHÔNG nói rằng em không có quyền tạo lịch họp."
        )

    if is_all_company:
        audience_scope = "ALL_COMPANY"
        audience_label = "Toàn công ty Picare"
        invited_dept_ids: list[str] = []
        invited_member_ids: list[str] = []
        est_invited_count = company_total
    elif matched_depts:
        audience_scope = "MY_DEPARTMENTS"
        audience_label = ", ".join(d["name"] for d in matched_depts)
        invited_dept_ids = [d["id"] for d in matched_depts]
        # Pre-collect active member IDs of matched departments for automatic 403 -> SPECIFIC_MEMBERS fallback
        dept_id_set = set(invited_dept_ids)
        invited_member_ids = [
            str(m["id"])
            for m in members
            if str(m.get("departmentId") or "") in dept_id_set and m.get("id")
        ]
        est_invited_count = max(
            1,
            sum(int(d.get("memberCount") or 0) for d in matched_depts) or len(invited_member_ids),
        )
    else:
        audience_scope = "SPECIFIC_MEMBERS"
        audience_label = ", ".join(m["fullName"] for m in matched_members[:3]) + (
            f" (+{len(matched_members) - 3})" if len(matched_members) > 3 else ""
        )
        invited_dept_ids = []
        invited_member_ids = [m["id"] for m in matched_members]
        est_invited_count = max(1, len(invited_member_ids) + 1)

    default_title = f"Họp với {audience_label}"
    title = str(ai_json.get("title") or "").strip()[:200] or default_title
    description = str(ai_json.get("description") or "").strip()[:1000]
    time_label = _format_meeting_time_label(date_iso, start_time, duration_minutes, schedule_type, now)

    create_payload: dict[str, Any] = {
        "title": title,
        "description": description,
        "scheduleType": schedule_type,
        "durationMinutes": duration_minutes,
        "audienceScope": audience_scope,
        "settings": {
            "muteAllOnJoin": False,
            "allowParticipantScreenShare": True,
        },
    }
    if schedule_type == "SCHEDULED":
        create_payload["dateIso"] = date_iso
        create_payload["startTime"] = start_time
    if audience_scope == "MY_DEPARTMENTS":
        create_payload["invitedDepartmentIds"] = invited_dept_ids
    elif audience_scope == "SPECIFIC_MEMBERS":
        create_payload["invitedMemberIds"] = invited_member_ids

    # Directly execute POST /api/v1/meetings on Picare Office Server when user JWT is real
    base_url = settings.OFFICE_API_URL.strip().rstrip("/")
    created_data: dict[str, Any] | None = None
    create_error: str | None = None

    if base_url and _is_real_bearer_auth(auth_header):
        headers = {
            "Authorization": auth_header.strip(),  # type: ignore[union-attr]
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=2.5)) as client:
                resp = await client.post(
                    f"{base_url}/api/v1/meetings",
                    headers=headers,
                    json=create_payload,
                )
                # Smart fallback: if CEO's Office role isn't flagged ADMIN for MY_DEPARTMENTS,
                # retry cleanly with SPECIFIC_MEMBERS inviting all active members of matched departments!
                if (
                    resp.status_code == 403
                    and audience_scope == "MY_DEPARTMENTS"
                    and invited_member_ids
                ):
                    fallback_payload = dict(create_payload)
                    fallback_payload["audienceScope"] = "SPECIFIC_MEMBERS"
                    fallback_payload.pop("invitedDepartmentIds", None)
                    fallback_payload["invitedMemberIds"] = invited_member_ids
                    resp = await client.post(
                        f"{base_url}/api/v1/meetings",
                        headers=headers,
                        json=fallback_payload,
                    )
                    if resp.status_code in {200, 201}:
                        create_payload = fallback_payload

                if resp.status_code in {200, 201}:
                    body = resp.json()
                    if isinstance(body, dict) and isinstance(body.get("data"), dict):
                        created_data = body["data"]
                else:
                    create_error = f"HTTP {resp.status_code}"
                    try:
                        ej = resp.json()
                        if isinstance(ej, dict) and ej.get("message"):
                            create_error = str(ej["message"])
                    except Exception:  # noqa: BLE001
                        pass
                    logger.warning(
                        "office_meeting_create_failed",
                        status=resp.status_code,
                        error=create_error[:180],
                        scope=create_payload.get("audienceScope"),
                        date_iso=create_payload.get("dateIso"),
                        start_time=create_payload.get("startTime"),
                    )
        except Exception as exc:  # noqa: BLE001
            create_error = str(exc)[:140]
            logger.warning("office_meeting_create_error", error=create_error)

    action_id = f"meet-{uuid.uuid4().hex[:10]}"
    if created_data is not None:
        card = {
            "kind": "meeting_action",
            "action_id": action_id,
            "status": "created",
            "meeting_id": str(created_data.get("id") or ""),
            "meeting_code": str(created_data.get("code") or ""),
            "title": str(created_data.get("title") or title),
            "description": str(created_data.get("description") or description),
            "schedule_type": str(created_data.get("scheduleType") or schedule_type),
            "meeting_status": str(created_data.get("status") or ("LIVE" if schedule_type == "INSTANT" else "UPCOMING")),
            "date_iso": str(created_data.get("dateIso") or date_iso),
            "start_time": str(created_data.get("startTime") or start_time),
            "duration_minutes": int(created_data.get("durationMinutes") or duration_minutes),
            "time_label": str(created_data.get("timeLabel") or time_label),
            "audience_scope": str(created_data.get("audienceScope") or audience_scope),
            "audience_label": audience_label,
            "invited_count": int(created_data.get("invitedCount") or est_invited_count),
        }
        directive = (
            "\n\nHƯỚNG DẪN LÊN LỊCH CUỘC HỌP ĐÃ HOÀN TẤT (PROTOTYPE-5): "
            f"Hệ thống ĐÃ TỰ ĐỘNG TẠO THÀNH CÔNG cuộc họp thật trên Picare Office:\n"
            f"- Mã phòng họp: `{card['meeting_code']}`\n"
            f"- Tiêu đề: «{card['title']}»\n"
            f"- Thời gian: {card['time_label']} ({card['duration_minutes']} phút)\n"
            f"- Thành phần mời: {card['audience_label']} ({card['invited_count']} thành viên — hệ thống đã phát thông báo mời họp & gắn lên Lịch).\n"
            "Hãy xác nhận ngắn gọn, điềm đạm trong 2–3 câu cho Sếp biết cuộc họp đã được lên lịch xong "
            "và Sếp có thể bấm vào thẻ cuộc họp ngay bên dưới để mở phòng họp bất cứ lúc nào. "
            "TUYỆT ĐỐI KHÔNG nói rằng em không thể tạo lịch họp hay bảo Sếp tự tạo thủ công."
        )
        return card, directive

    # Fallback pending card (e.g. dev-preview or transient Office API hiccup -> Mobile 1-tap create!)
    pending_card = {
        "kind": "meeting_action",
        "action_id": action_id,
        "status": "pending",
        "meeting_id": None,
        "meeting_code": "",
        "title": title,
        "description": description,
        "schedule_type": schedule_type,
        "meeting_status": "LIVE" if schedule_type == "INSTANT" else "UPCOMING",
        "date_iso": date_iso,
        "start_time": start_time,
        "duration_minutes": duration_minutes,
        "time_label": time_label,
        "audience_scope": audience_scope,
        "audience_label": audience_label,
        "invited_count": est_invited_count,
        "create_payload": create_payload,
        "error_note": create_error,
    }
    err_hint = f" (chi tiết kỹ thuật: {create_error})" if create_error else ""
    directive = (
        "\n\nHƯỚNG DẪN THẺ LÊN LỊCH CUỘC HỌP (PROTOTYPE-5): Hệ thống đã soạn sẵn thẻ cuộc họp "
        f"«{title}» lúc {time_label} cùng {audience_label}{err_hint}. "
        "Hãy xác nhận ngắn gọn cho Sếp và mời Sếp bấm xác nhận «Tạo cuộc họp» ngay trên thẻ bên dưới."
    )
    return pending_card, directive
