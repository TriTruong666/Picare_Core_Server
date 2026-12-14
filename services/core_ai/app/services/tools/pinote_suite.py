from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from google import genai
from google.genai import types

from app.core.config import Settings
from app.core.external_dbs import ExternalDbRegistry
from app.core.response import ApiError
from app.core.telemetry import get_logger
from app.services.llm.thought_localizer import ThoughtLocalizerService

logger = get_logger("core_ai.tools.pinote")

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULT_PINOTE_TAG_NAMES: tuple[str, ...] = (
    "Công việc",
    "Cá nhân",
    "Ý tưởng",
    "Họp",
    "Quan trọng",
    "Cần làm",
)

_PINOTE_ASSIST_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash",
)

_PINOTE_CREATE_CUES: tuple[str, ...] = (
    "tạo pinote",
    "tao pinote",
    "lưu pinote",
    "luu pinote",
    "lưu vào pinote",
    "luu vao pinote",
    "thêm pinote",
    "them pinote",
    "ghi vào pinote",
    "ghi vao pinote",
    "pinote giúp",
    "pinote giup",
    "pinote dùm",
    "pinote dum",
    "pinote giùm",
    "pinote gium",
    "pinote cho",
    "pinote lại",
    "pinote lai",
    "note lại",
    "note lai",
    "note giúp",
    "note giup",
    "note dùm",
    "note dum",
    "note giùm",
    "note gium",
    "note cho",
    "note cái",
    "note cai",
    "note vào",
    "note vao",
    "note vô",
    "note vo",
    "nốt lại",
    "not lai",
    "nốt giúp",
    "not giup",
    "nốt dùm",
    "not dum",
    "ghi chú lại",
    "ghi chu lai",
    "ghi chú giúp",
    "ghi chu giup",
    "ghi chú dùm",
    "ghi chu dum",
    "ghi chú giùm",
    "ghi chu gium",
    "ghi chú cho",
    "tạo ghi chú",
    "tao ghi chu",
    "lưu ghi chú",
    "luu ghi chu",
    "viết ghi chú",
    "viet ghi chu",
    "soạn ghi chú",
    "soan ghi chu",
    "tạo note",
    "tao note",
    "viết note",
    "viet note",
    "ghi note",
    "lưu note",
    "luu note",
    "soạn note",
    "soan note",
    "viết pinote",
    "viet pinote",
    "soạn pinote",
    "soan pinote",
    "ghi lại giúp",
    "ghi lai giup",
    "ghi lại dùm",
    "ghi lai dum",
    "nhắc lịch",
    "nhac lich",
    "đặt lịch nhắc",
    "dat lich nhac",
    "lên lịch nhắc",
    "len lich nhac",
    "nhắc anh ",
    "nhac anh ",
    "nhắc chị ",
    "nhac chi ",
    "nhắc em ",
    "nhac em ",
    "nhắc mình ",
    "nhac minh ",
    "nhắc sếp ",
    "nhac sep ",
    "nhắc tôi ",
    "nhac toi ",
    "nhắc tao ",
    "nhac tao ",
)

_PINOTE_READ_CUES: tuple[str, ...] = (
    "pinote",
    "ghi chú của",
    "ghi chu cua",
    "mấy ghi chú",
    "may ghi chu",
    "các ghi chú",
    "cac ghi chu",
    "xem ghi chú",
    "xem ghi chu",
    "tìm ghi chú",
    "tim ghi chu",
    "đọc ghi chú",
    "doc ghi chu",
    "có ghi chú",
    "co ghi chu",
    "đã ghi chú",
    "da ghi chu",
    "anh ghi chú",
    "anh ghi chu",
    "chị ghi chú",
    "chi ghi chu",
    "em ghi chú",
    "em ghi chu",
    "mình ghi chú",
    "minh ghi chu",
    "sếp ghi chú",
    "sep ghi chu",
    "tôi ghi chú",
    "toi ghi chu",
    "tao ghi chú",
    "tao ghi chu",
    "đã note",
    "da note",
    "anh note",
    "chị note",
    "em note",
    "mình note",
    "sếp note",
    "tôi note",
    "tao note",
    "có note ",
    "co note ",
    "mấy note",
    "may note",
    "các note",
    "cac note",
    "xem note",
    "tìm note",
    "lịch nhắc của",
    "lich nhac cua",
    "có lịch nhắc",
    "co lich nhac",
    "những ghi chú",
    "nhung ghi chu",
)

_PINOTE_CLIENT_POOL: dict[tuple[int, str], genai.Client] = {}


@dataclass(frozen=True)
class PinoteTurnIntent:
    wants_read: bool = False
    wants_create: bool = False

    @property
    def has_any(self) -> bool:
        return self.wants_read or self.wants_create


def detect_pinote_intent(message: str) -> PinoteTurnIntent:
    """Detect whether the user wants to read their private Pinotes and/or create a new Pinote."""
    lowered = " ".join(message.strip().lower().split())
    if not lowered:
        return PinoteTurnIntent()

    # Pure app usage / location questions ('Pinote ở đâu?', 'Cách tạo Pinote như thế nào?') belong to Mobile App Guide
    if any(
        q in lowered
        for q in (
            "ở đâu",
            "o dau",
            "chỗ nào",
            "cho nao",
            "như thế nào",
            "nhu the nao",
            "cách tạo",
            "cach tao",
            "cách dùng",
            "cach dung",
            "hướng dẫn",
            "huong dan",
            "làm sao tạo",
            "lam sao tao",
            "làm sao để",
            "lam sao de",
            "route",
            "màn hình",
            "man hinh",
        )
    ):
        return PinoteTurnIntent()

    wants_create = any(cue in lowered for cue in _PINOTE_CREATE_CUES)
    if (
        not wants_create
        and re.search(
            r"\b(?:nhắc|nhac)\s+(?:anh|chị|chi|em|mình|minh|sếp|sep|tôi|toi|tao)\b",
            lowered,
        )
        and (
            not re.search(
                r"\b(?:nhắc|nhac)\s+(?:anh|chị|chi|team|phòng|phong|bộ phận|bo phan)\s+[a-zà-ỹ]{2,}",
                lowered,
            )
            or any(
                w in lowered
                for w in (
                    "họp",
                    "hop",
                    "lúc",
                    "luc",
                    "giờ",
                    "gio",
                    "ngày mai",
                    "ngay mai",
                    "sáng mai",
                    "sang mai",
                    "chiều mai",
                    "chieu mai",
                    "thứ ",
                    "thu ",
                    "tuần",
                    "tuan",
                    "pinote",
                    "note",
                    "ghi chú",
                )
            )
        )
    ):
        wants_create = True

    if (
        not wants_create
        and re.search(
            r"\b(?:viết|viet|tạo|tao|lưu|luu|soạn|soan|ghi|thêm|them)\s+"
            r"(?:(?:giúp|giup|cho|dùm|dum|giùm|gium|anh|chị|chi|em|mình|minh|sếp|sep|tôi|toi|tao|vào|vao|vô|vo|một|mot|1|cái|cai|bản|ban)\s+)*"
            r"(?:pinote|note|ghi\s*chú|ghi\s*chu)\b"
            r"|\b(?:pinote|note|nốt)\s+(?:giúp|giup|dùm|dum|giùm|gium|cho|lại|lai|cái|cai|vào|vao|vô|vo|nhé|nhe|nha|đi|di|ngay|:)\b"
            r"|\b(?:pinote|note)\s+(?:anh|chị|chi|em|mình|minh|sếp|sep|tôi|toi|tao)\b",
            lowered,
        )
    ):
        wants_create = True

    # Guard: explicit company meeting room creation without explicit Pinote/note words
    # belongs to the Meeting Scheduler, NOT personal Pinote!
    if (
        wants_create
        and not any(w in lowered for w in ("pinote", "note", "nốt", "ghi chú", "ghi chu"))
        and re.search(
            r"\b(?:lên\s+lịch|len\s+lich|đặt\s+lịch|dat\s+lich|tạo\s+cuộc\s+họp|tạo\s+phòng\s+họp|mở\s+phòng\s+họp)\b.{0,45}\b(?:cuộc\s+họp|phòng\s+họp|họp)\b",
            lowered,
        )
    ):
        wants_create = False

    # Read intent: explicitly asking about existing Pinotes / notes / reminder schedule
    is_asking_existing = any(
        q in lowered
        for q in (
            "xem",
            "tìm",
            "tim ",
            "kiểm tra",
            "kiem tra",
            "có ",
            "co ",
            "đã ",
            "da ",
            "hôm trước",
            "hom truoc",
            "tuần này",
            "tuan nay",
            "hôm nay",
            "hom nay",
            "gần đây",
            "gan day",
            "tổng hợp",
            "tong hop",
            "rà lại",
            "ra lai",
            "còn sót",
            "con sot",
            "những gì",
            "nhung gi",
            "gì không",
            "gi khong",
            "nào không",
            "nao khong",
            "đọc ",
            "doc ",
            "liệt kê",
            "liet ke",
        )
    )
    mentions_pinote_read = any(cue in lowered for cue in _PINOTE_READ_CUES)
    wants_read = bool(
        mentions_pinote_read
        and (
            not wants_create
            or is_asking_existing
            or "rà lại" in lowered
            or "tổng hợp" in lowered
        )
    )
    return PinoteTurnIntent(wants_read=wants_read, wants_create=wants_create)


def normalize_pinote_schedule(raw: Any) -> dict[str, Any] | None:
    """Strictly normalize schedule payload to match Picare Office Server Pinote contract."""
    if not isinstance(raw, dict):
        return None
    start_date = str(raw.get("startDate") or raw.get("start_date") or "").strip()
    if not _ISO_DATE_RE.match(start_date):
        return None
    raw_end = str(raw.get("endDate") or raw.get("end_date") or start_date).strip()
    end_date = raw_end if (_ISO_DATE_RE.match(raw_end) and raw_end >= start_date) else start_date
    raw_mode = str(raw.get("mode") or "reminder").strip().lower()
    mode = "duration" if end_date > start_date else ("duration" if raw_mode == "duration" else "reminder")
    raw_time = str(raw.get("time") or "").strip()
    valid_time = raw_time if _TIME_RE.match(raw_time) else None
    all_day = bool(raw.get("allDay", raw.get("all_day", valid_time is None))) or valid_time is None

    result: dict[str, Any] = {
        "mode": mode,
        "startDate": start_date,
        "endDate": end_date,
        "allDay": all_day,
    }
    if not all_day and valid_time:
        result["time"] = valid_time
    return result


def parse_vn_schedule_hint(text: str, now_vn: datetime | None = None) -> dict[str, Any] | None:
    """Deterministic Vietnamese natural-language date & time extractor (Asia/Ho_Chi_Minh)."""
    lowered = " ".join(text.strip().lower().split())
    if not lowered:
        return None

    now = now_vn or datetime.now(VN_TZ)
    today = now.date()
    target_date: date | None = None

    # 1. Explicit dd/mm(/yyyy) or dd-mm
    m_dmy = re.search(
        r"(?:ngày|ngay)?\s*\b(\d{1,2})[/-](\d{1,2})(?:[/-](20\d{2}))?\b",
        lowered,
    )
    if m_dmy:
        day_num, month_num, year_str = int(m_dmy.group(1)), int(m_dmy.group(2)), m_dmy.group(3)
        year_num = int(year_str) if year_str else today.year
        try:
            cand = date(year_num, month_num, day_num)
            if not year_str and cand < today - timedelta(days=1):
                cand = date(year_num + 1, month_num, day_num)
            target_date = cand
        except ValueError:
            target_date = None

    # 2. Relative day keywords
    if target_date is None:
        if any(k in lowered for k in ("ngày mốt", "ngay mot", "ngày kia", "ngay kia")):
            target_date = today + timedelta(days=2)
        elif any(
            k in lowered
            for k in (
                "ngày mai",
                "ngay mai",
                "sáng mai",
                "sang mai",
                "trưa mai",
                "trua mai",
                "chiều mai",
                "chieu mai",
                "tối mai",
                "toi mai",
            )
        ):
            target_date = today + timedelta(days=1)
        elif any(
            k in lowered
            for k in (
                "hôm nay",
                "hom nay",
                "tối nay",
                "toi nay",
                "chiều nay",
                "chieu nay",
                "sáng nay",
                "sang nay",
                "trưa nay",
                "trua nay",
            )
        ) or re.search(r"\b\d{1,2}\s*(?:h|g|giờ|gio)\s*(?:\d{2}\s*)?nay\b", lowered):
            target_date = today
        else:
            # Weekday: thứ 2..7 (Monday=0 .. Saturday=5) or chủ nhật (Sunday=6)
            wd_target: int | None = None
            m_thu = re.search(r"\b(?:thứ|thu|t)\s*([2-7])\b", lowered)
            if m_thu:
                wd_target = int(m_thu.group(1)) - 2
            elif "chủ nhật" in lowered or "chu nhat" in lowered:
                wd_target = 6
            if wd_target is not None:
                delta = (wd_target - today.weekday()) % 7
                if "tuần sau" in lowered or "tuan sau" in lowered:
                    delta = delta + 7 if delta < 7 else delta
                    if delta < 7:
                        delta += 7
                elif delta == 0 and any(k in lowered for k in ("tới", "toi", "sau")):
                    delta = 7
                target_date = today + timedelta(days=delta)

    # 3. Extract time HH:mm (handles 9h, 9h30, 9 giờ sáng, 2 giờ chiều, 14:30, 8h tối)
    parsed_time: str | None = None
    m_time = re.search(
        r"\b(\d{1,2})\s*(?:h|g|giờ|gio|:)\s*(\d{2})?\s*(sáng|sang|trưa|trua|chiều|chieu|tối|toi|đêm|dem)?\b",
        lowered,
    )
    if m_time:
        hour = int(m_time.group(1))
        minute = int(m_time.group(2) or 0)
        period = (m_time.group(3) or "").strip()
        if period in {"chiều", "chieu", "tối", "toi", "đêm", "dem"} and 1 <= hour <= 11 or period in {"trưa", "trua"} and 1 <= hour <= 4:
            hour += 12
        elif (
            not period
            and any(k in lowered for k in ("chiều", "chieu", "tối", "toi"))
            and 1 <= hour <= 11
        ):
            # Infer afternoon/evening if user wrote "chiều mai 2h" or "tối nay 8h"
            hour += 12
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            parsed_time = f"{hour:02d}:{minute:02d}"

    if target_date is None and parsed_time is not None:
        # User specified only a time (e.g. "nhắc anh lúc 16h30") -> today if upcoming, else tomorrow
        hh, mm = map(int, parsed_time.split(":"))
        target_date = today if (hh, mm) > (now.hour, now.minute) else today + timedelta(days=1)

    if target_date is None:
        return None

    iso = target_date.isoformat()
    schedule: dict[str, Any] = {
        "mode": "reminder",
        "startDate": iso,
        "endDate": iso,
        "allDay": parsed_time is None,
    }
    if parsed_time:
        schedule["time"] = parsed_time
    return schedule


def _infer_tags_from_text(text: str) -> list[str]:
    lowered = text.lower()
    tags: list[str] = []
    if any(k in lowered for k in ("họp", "hop", "meeting", "gặp", "gap")):
        tags.append("Họp")
    if any(k in lowered for k in ("gấp", "gap", "khẩn", "khan", "quan trọng", "quan trong")):
        tags.append("Quan trọng")
    if any(k in lowered for k in ("ý tưởng", "y tuong", "idea", "chiến dịch", "chien dich")):
        tags.append("Ý tưởng")
    if any(k in lowered for k in ("nhắc", "nhac", "cần làm", "can lam", "todo", "gửi", "gui", "duyệt", "duyet", "kiểm tra", "kiem tra")):
        tags.append("Cần làm")
    if not tags:
        tags.append("Công việc")
    return tags[:2]


_PINOTE_PLACEHOLDER_CONTENT_CUES: tuple[str, ...] = (
    "chua duoc xac dinh",
    "chua xac dinh",
    "chua ro noi dung",
    "chua co noi dung",
    "khong co noi dung",
    "khong xac dinh",
    "noi dung chua duoc",
    "noi dung ghi chu chua",
    "can bo sung noi dung",
    "chua cung cap",
    "tbd",
    "n/a",
)

_PINOTE_PLACEHOLDER_TITLES: frozenset[str] = frozenset(
    {
        "",
        "ghi chu moi",
        "ghi chu",
        "pinote",
        "note",
        "chua duoc xac dinh",
        "chua xac dinh",
        "khong co tieu de",
        "untitled",
    }
)

_PINOTE_GENERATION_ACTION_CUES: tuple[str, ...] = (
    "soan giup",
    "soan dum",
    "soan cho",
    "viet giup",
    "viet dum",
    "viet cho",
    "lap ke hoach",
    "len ke hoach",
    "ke hoach",
    "lap checklist",
    "tao checklist",
    "checklist",
    "phan tich",
    "tong hop",
    "bao cao",
    "so ban",
    "doanh thu",
    "doanh so",
    "ton kho",
    "danh gia",
    "so sanh",
    "de xuat",
    "tu van",
    "y tuong",
    "cac buoc",
    "bai dien van",
    "kich ban",
    "quy trinh",
    "tra cuu",
    "kiem tra",
    "xem giup",
    "xem dum",
    "tom tat",
)

_PINOTE_CONTEXT_REF_CUES: tuple[str, ...] = (
    "cai tren",
    "phan tren",
    "doan tren",
    "noi dung tren",
    "o tren",
    "vua roi",
    "vua xong",
    "vua noi",
    "vua tra loi",
    "ket qua nay",
    "bao cao nay",
    "ban nay",
    "cai nay",
    "thong tin nay",
    "noi dung nay",
    "toan bo",
    "het lai",
    "luu lai giup",
    "luu lai dum",
    "note lai giup",
    "note lai dum",
    "note giup",
    "note dum",
    "note gium",
    "note lai di",
    "luu vao pinote",
)


def _fold_pinote_vn(raw: str | None) -> str:
    if not raw:
        return ""
    import unicodedata

    nfc = unicodedata.normalize("NFC", str(raw)).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


def _strip_pinote_trigger_words(message: str) -> str:
    cleaned = " ".join(message.strip().split())
    stripped = re.sub(
        r"^(?:hãy\s+|giúp\s+(?:anh|chị|em|mình|sếp|tôi|tao)\s+)?"
        r"(?:tạo\s+pinote|lưu\s+(?:lại\s+)?(?:vào\s+)?pinote|ghi\s+(?:lại\s+)?(?:vào\s+)?pinote|"
        r"pinote\s+(?:lại|giúp|dùm|giùm|cho)|"
        r"note\s+(?:lại|giúp|dùm|giùm|cho|cái|vào|vô)|nốt\s+(?:lại|giúp|dùm)|"
        r"ghi\s+chú\s+(?:lại|giúp|dùm|giùm|cho)|ghi\s+chú|tạo\s+ghi\s+chú|"
        r"lưu\s+ghi\s+chú|viết\s+ghi\s+chú|soạn\s+ghi\s+chú|tạo\s+note|viết\s+note|lưu\s+note|"
        r"ghi\s+lại\s+(?:giúp|dùm)|đặt\s+lịch\s+nhắc|nhắc\s+lịch|"
        r"nhắc\s+(?:anh|chị|em|mình|sếp|tôi|tao))"
        r"(?:\s+(?:giúp|dùm|giùm|cho)\s+(?:anh|chị|em|mình|sếp|tôi|tao))?"
        r"(?:\s+(?:anh|chị|em|mình|sếp|tôi|tao))?"
        r"(?:\s+(?:đi|nhé|nha|với|luôn|ạ|vào\s+pinote|lên\s+pinote))?[\s:,-]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    # Also strip trailing filler like "dùm anh đi", "giúp mình nhé", "vào pinote đi"
    stripped = re.sub(
        r"[\s,.-]*(?:(?:lại|vào\s+pinote|lên\s+pinote|vô\s+pinote)?\s*"
        r"(?:giúp|dùm|giùm|cho)?\s*(?:anh|chị|em|mình|sếp|tôi|tao)?\s*"
        r"(?:đi|nhé|nha|với|luôn|ạ))+$",
        "",
        stripped,
        flags=re.IGNORECASE,
    ).strip(" ,.;:!?-")
    return stripped


def is_placeholder_pinote_text(title: str | None, content: str | None) -> bool:
    """Return True if title/content is an empty or LLM-hallucinated placeholder."""
    f_title = _fold_pinote_vn(title)
    f_content = _fold_pinote_vn(content)
    if not f_content or len(f_content) < 4:
        return True
    if any(cue in f_content for cue in _PINOTE_PLACEHOLDER_CONTENT_CUES):
        return True
    if f_title in _PINOTE_PLACEHOLDER_TITLES and len(f_content) < 28:
        return True
    # Content is just the trigger phrase itself ("note dùm", "lưu pinote")
    stripped_content = _strip_pinote_trigger_words(content or "")
    return not stripped_content


def pinote_needs_ai_generation_first(
    message: str,
    prior_history: list[Any] | None = None,
) -> bool:
    """Return True when the user asks AI to generate/query/draft NEW content AND save it to Pinote."""
    folded = _fold_pinote_vn(message)
    if not folded:
        return False

    # Short follow-up like "note dùm" / "lưu phần trên vào pinote" when prior assistant answer exists
    # already has rich content in prior_history — no need to defer!
    has_prior_assistant = any(
        getattr(m, "role", None) == "assistant" and len(str(getattr(m, "content", "") or "").strip()) >= 30
        for m in (prior_history or [])[-4:]
    )
    stripped = _strip_pinote_trigger_words(message)
    if has_prior_assistant and len(_fold_pinote_vn(stripped)) <= 36 and not any(
        cue in folded for cue in _PINOTE_GENERATION_ACTION_CUES
    ):
        return False

    # Single-turn compound ask: generate/write/analyze/query data AND save to Pinote!
    return any(cue in folded for cue in _PINOTE_GENERATION_ACTION_CUES)


def _extract_clean_note_from_markdown(
    source_text: str,
    *,
    fallback_title_hint: str = "",
) -> tuple[str, str]:
    """Deterministically derive a crisp title and clean Markdown body from an AI reply."""
    text = (source_text or "").strip()
    if not text:
        return "", ""

    lines = text.splitlines()
    # Drop pure conversational greeting opener (first 1 line like "Dạ Sếp, em gửi Sếp...")
    while lines:
        first = lines[0].strip()
        f_first = _fold_pinote_vn(first)
        if not first:
            lines.pop(0)
            continue
        if (
            len(first) <= 180
            and not first.startswith(("#", "-", "*", "1.", "|", ">"))
            and any(
                f_first.startswith(p)
                for p in (
                    "da ",
                    "da,",
                    "chao ",
                    "em gui ",
                    "em xin gui ",
                    "minh gui ",
                    "duoi day la",
                    "ok ",
                    "vâng",
                    "vang",
                )
            )
        ):
            lines.pop(0)
            continue
        break

    # Drop trailing conversational sign-off ("Sếp cần em hỗ trợ thêm..." / "Bạn cần chỉnh sửa...")
    while lines:
        last = lines[-1].strip()
        f_last = _fold_pinote_vn(last)
        if not last or last == "---":
            lines.pop()
            continue
        if (
            len(last) <= 200
            and not last.startswith(("#", "-", "*", "|"))
            and any(
                cue in f_last
                for cue in (
                    "can ho tro them",
                    "can em ho tro",
                    "can chinh sua",
                    "bam mo pinote",
                    "can them thong tin",
                    "cho em biet nhe",
                    "bao minh nhe",
                )
            )
        ):
            lines.pop()
            continue
        break

    body = "\n".join(lines).strip() or text

    # Derive title from first heading, bold phrase, or first substantive line
    title = ""
    for ln in body.splitlines():
        s = ln.strip()
        if not s or s == "---" or s.startswith("|"):
            continue
        heading_m = re.match(r"^#{1,4}\s+(?:\d+[.)]\s*)?(.+)$", s)
        if heading_m:
            title = re.sub(r"[*_`]+", "", heading_m.group(1)).strip()
            break
        bold_m = re.match(r"^\*\*([^*]{4,80})\*\*", s)
        if bold_m:
            title = bold_m.group(1).strip(" :-–")
            break
        cleaned_line = re.sub(r"^[-*•\d.)\s]+", "", s)
        cleaned_line = re.sub(r"[*_`]+", "", cleaned_line).strip()
        if len(cleaned_line) >= 6:
            title = cleaned_line
            break

    if not title and fallback_title_hint:
        title = fallback_title_hint.strip()
    title = re.split(r"[.!?\n;]", title, maxsplit=1)[0].strip(" :-–#*")
    if len(title) > 76:
        title = title[:74].rsplit(" ", 1)[0] + "..."
    return title, body[:15000]


def _format_recent_history_for_pinote(
    prior_history: list[Any] | None,
    *,
    max_chars: int = 7000,
) -> tuple[str, str]:
    """Return `(formatted_history_text, latest_assistant_text)` from recent turns."""
    if not prior_history:
        return "", ""
    recent = list(prior_history)[-6:]
    parts: list[str] = []
    latest_assistant = ""
    for msg in recent:
        role = getattr(msg, "role", None)
        content = str(getattr(msg, "content", "") or "").strip()
        if not content:
            continue
        if role == "assistant":
            latest_assistant = content
            parts.append(f"[Trợ lý AI]:\n{content[:4500]}")
        elif role == "user":
            parts.append(f"[Người dùng]:\n{content[:1200]}")
    combined = "\n\n".join(parts)
    if len(combined) > max_chars:
        combined = combined[-max_chars:]
    return combined, latest_assistant


def _build_deterministic_pinote_action(
    message: str,
    now_vn: datetime | None = None,
) -> dict[str, Any]:
    cleaned = " ".join(message.strip().split())
    stripped = _strip_pinote_trigger_words(cleaned)
    body = stripped
    if body:
        body = body[0].upper() + body[1:]

    # Derive crisp title (<= 72 chars)
    first_clause = (
        re.split(r"[.!?\n;]|,\s*(?:nhớ|nho|lưu ý|luu y|chuẩn bị|chuan bi)", body, maxsplit=1)[0].strip()
        if body
        else ""
    )
    title = first_clause[:72].rstrip(" ,;:-")
    if len(first_clause) > 72:
        title = title.rsplit(" ", 1)[0] + "..."
    if not title:
        title = "Ghi chú mới"

    schedule = parse_vn_schedule_hint(cleaned, now_vn=now_vn)
    return {
        "kind": "pinote_action",
        "action_id": f"pinote-{uuid.uuid4().hex[:10]}",
        "title": title,
        "content": body,
        "suggested_tags": _infer_tags_from_text(cleaned),
        "schedule": schedule,
        "status": "pending",
    }


def _get_pinote_genai_client(settings: Settings) -> genai.Client | None:
    api_key = (
        settings.resolve_secret("GEMINI_API_KEY")
        or settings.resolve_secret("GOOGLE_GEMINI_API_KEY")
    )
    if not api_key:
        return None
    cleaned = api_key.strip()
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16])
    client = _PINOTE_CLIENT_POOL.get(key)
    if client is None:
        if len(_PINOTE_CLIENT_POOL) > 8:
            _PINOTE_CLIENT_POOL.clear()
        client = genai.Client(
            api_key=cleaned,
            http_options=types.HttpOptions(
                async_client_args={
                    "limits": httpx.Limits(
                        max_connections=60,
                        max_keepalive_connections=15,
                        keepalive_expiry=45.0,
                    )
                }
            ),
        )
        _PINOTE_CLIENT_POOL[key] = client
    return client


async def _call_pinote_json_llm(
    settings: Settings,
    *,
    prompt: str,
    timeout_s: float = 12.0,
    max_output_tokens: int = 2600,
) -> dict[str, Any] | None:
    client = _get_pinote_genai_client(settings)
    if client is None:
        return None

    for model in _PINOTE_ASSIST_MODELS:
        cfg_kwargs: dict[str, object] = {
            "temperature": 0.15,
            "max_output_tokens": max_output_tokens,
            "response_mime_type": "application/json",
        }
        if "flash-lite" in model:
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MINIMAL
            )
        elif model.startswith("gemini-3"):
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.LOW
            )
        try:
            resp = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                ),
                timeout=timeout_s,
            )
            raw = (getattr(resp, "text", None) or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:  # noqa: BLE001
            if "thinking" in str(exc).lower() and "thinking_config" in cfg_kwargs:
                cfg_kwargs.pop("thinking_config", None)
                try:
                    resp = await asyncio.wait_for(
                        client.aio.models.generate_content(
                            model=model,
                            contents=prompt,
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        ),
                        timeout=timeout_s,
                    )
                    raw = (getattr(resp, "text", None) or "").strip()
                    if raw.startswith("```"):
                        raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw).strip()
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:  # noqa: BLE001
                    pass
            logger.debug("pinote_json_llm_fallback", model=model, error=str(exc)[:140])
            continue
    return None


async def build_pinote_action_card(
    *,
    message: str,
    settings: Settings,
    now_vn: datetime | None = None,
    prior_history: list[Any] | None = None,
    attached_files_context: str = "",
    assistant_reply: str = "",
) -> dict[str, Any] | None:
    """
    Build a structured 1-tap Pinote Action Card from natural Vietnamese user input,
    seamlessly incorporating `assistant_reply`, `prior_history`, and `attached_files_context`
    so short follow-ups ("note dùm", "lưu cái trên") or compound generate+note requests
    NEVER save placeholder text like "Ghi chú mới" / "Chưa được xác định".

    Returns `None` only when there is genuinely zero content anywhere (e.g. brand-new
    empty chat where user only wrote "note dùm").
    """
    now = now_vn or datetime.now(VN_TZ)
    fallback = _build_deterministic_pinote_action(message, now_vn=now)
    weekday_vn = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"][now.weekday()]

    history_text, latest_assistant = _format_recent_history_for_pinote(prior_history)
    primary_rich_source = (assistant_reply or "").strip() or latest_assistant
    attached_clean = (attached_files_context or "").strip()[:4000]

    stripped_user_body = _strip_pinote_trigger_words(message)
    folded_msg = _fold_pinote_vn(message)
    has_standalone_user_body = bool(
        stripped_user_body
        and len(_fold_pinote_vn(stripped_user_body)) >= 6
        and not any(
            _fold_pinote_vn(stripped_user_body) in {c, f"lai {c}"}
            for c in _PINOTE_CONTEXT_REF_CUES
        )
    )
    refers_to_context = bool(
        assistant_reply.strip()
        or not has_standalone_user_body
        or any(cue in folded_msg for cue in _PINOTE_CONTEXT_REF_CUES)
    )

    # Guard: brand-new empty chat where user literally wrote only "note dùm" with zero content anywhere
    if not has_standalone_user_body and not primary_rich_source and not attached_clean:
        return None

    context_sections: list[str] = []
    if assistant_reply.strip():
        context_sections.append(
            "=== NỘI DUNG TRỢ LÝ AI VỪA SOẠN CHO NGƯỜI DÙNG (NGUỒN CHÍNH ĐỂ LƯU VÀO PINOTE) ===\n"
            + assistant_reply.strip()[:8000]
        )
    elif refers_to_context and history_text:
        context_sections.append(
            "=== NGỮ CẢNH HỘI THOẠI GẦN NHẤT (NGUỒN NỘI DUNG NGƯỜI DÙNG MUỐN NOTE LẠI) ===\n"
            + history_text
        )
    if attached_clean:
        context_sections.append(
            "=== TỆP / GHI CHÚ ĐÍNH KÈM ===\n" + attached_clean
        )

    context_block = "\n\n".join(context_sections)
    context_rule = (
        "- QUAN TRỌNG: Người dùng đang yêu cầu lưu nội dung từ ngữ cảnh hội thoại / bài trợ lý vừa soạn ở trên. "
        "Hãy đặt `title` cụ thể phản ánh đúng chủ đề chính (TUYỆT ĐỐI KHÔNG đặt là 'Ghi chú mới') và viết `content` "
        "đầy đủ, chi tiết, sạch sẽ dưới dạng Markdown (giữ nguyên các mục chính, số liệu, checklist, bảng/gạch đầu dòng; "
        "chỉ bỏ câu chào hỏi thừa). TUYỆT ĐỐI KHÔNG bao giờ viết 'Chưa được xác định' hay 'Chưa rõ nội dung'.\n"
        if context_block
        else "- Đặt `title` cụ thể, ngắn gọn <= 70 ký tự (không chứa lời nhờ vả 'note dùm'), và `content` rõ ràng.\n"
    )

    prompt = (
        "Trích xuất yêu cầu tạo ghi chú Pinote thành JSON hợp lệ.\n"
        f"Thời điểm hiện tại (Việt Nam UTC+7): {now.strftime('%Y-%m-%d %H:%M')} ({weekday_vn}).\n"
        f"Danh sách tag gợi ý ưu tiên: {', '.join(DEFAULT_PINOTE_TAG_NAMES)}.\n"
        f"{context_rule}"
        "Trả về ĐÚNG JSON với schema:\n"
        "{\n"
        '  "title": "Tiêu đề cụ thể ngắn gọn <= 75 ký tự, không chứa lời nhờ vả",\n'
        '  "content": "Nội dung ghi chú Markdown đầy đủ, rõ ràng, sạch sẽ",\n'
        '  "suggested_tags": ["1-2 tag phù hợp nhất"],\n'
        '  "schedule": null hoặc {\n'
        '    "mode": "reminder" hoặc "duration",\n'
        '    "startDate": "YYYY-MM-DD",\n'
        '    "endDate": "YYYY-MM-DD",\n'
        '    "time": "HH:mm" (hoặc null nếu cả ngày),\n'
        '    "allDay": true hoặc false\n'
        "  }\n"
        "}\n\n"
        + (f"{context_block}\n\n" if context_block else "")
        + f"Yêu cầu người dùng:\n{message.strip()[:2000]}"
    )

    ai_json = await _call_pinote_json_llm(
        settings,
        prompt=prompt,
        timeout_s=12.0 if context_block else 7.0,
        max_output_tokens=2800 if context_block else 1200,
    )

    title = str((ai_json or {}).get("title") or "").strip()[:160]
    content = str((ai_json or {}).get("content") or "").strip()[:15000]
    raw_tags = (ai_json or {}).get("suggested_tags")
    tags = (
        [str(t).strip()[:40] for t in raw_tags if str(t).strip()][:3]
        if isinstance(raw_tags, list)
        else []
    )
    schedule = normalize_pinote_schedule((ai_json or {}).get("schedule")) or fallback["schedule"]

    # Defense-in-depth: NEVER allow placeholder title/content ("Ghi chú mới" / "Chưa được xác định")
    if is_placeholder_pinote_text(title, content):
        if primary_rich_source:
            fb_title, fb_body = _extract_clean_note_from_markdown(
                primary_rich_source,
                fallback_title_hint=stripped_user_body,
            )
            if fb_body:
                title = fb_title or "Ghi chú từ Picare Intelligence"
                content = fb_body
        elif has_standalone_user_body:
            title = fallback["title"]
            content = fallback["content"]
        else:
            return None

    # Also upgrade generic title if we have rich content (e.g. LLM filled great content but generic title)
    if _fold_pinote_vn(title) in _PINOTE_PLACEHOLDER_TITLES and content:
        derived_title, _ = _extract_clean_note_from_markdown(
            content,
            fallback_title_hint=stripped_user_body,
        )
        if derived_title and _fold_pinote_vn(derived_title) not in _PINOTE_PLACEHOLDER_TITLES:
            title = derived_title

    if not tags:
        tags = _infer_tags_from_text(f"{title} {content[:400]}")

    return {
        "kind": "pinote_action",
        "action_id": fallback["action_id"],
        "title": title,
        "content": content,
        "suggested_tags": tags or fallback["suggested_tags"],
        "schedule": schedule,
        "status": "pending",
    }


def _build_pinote_assist_prompt(
    *,
    mode: Literal["organize", "extract_schedule", "suggest_meta"],
    clean_title: str,
    clean_content: str,
    available_tags: list[str],
    now: datetime,
) -> str:
    weekday_vn = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"][now.weekday()]

    if mode == "organize":
        task_desc = (
            "Tóm tắt và chuẩn hóa lại ghi chú Pinote dưới đây thành bản trình bày Markdown "
            "cực kỳ rõ ràng, tinh tế, dễ quét nhanh trên điện thoại:\n"
            "- Tuyệt đối giữ nguyên 100% số liệu, tên riêng, đường link và mốc thời gian trong ghi chú gốc; KHÔNG tự bịa thêm thông tin.\n"
            "- Nếu ghi chú dài hoặc có nhiều nhóm ý: mở đầu bằng 1 câu tóm tắt ngắn dạng `> **Tóm tắt:** ...`, rồi chia mục rõ ràng bằng `## Tiêu đề mục`.\n"
            "- Dùng gạch đầu dòng `- ` cho ý chính, dùng checklist `- [ ] ` cho các đầu việc hành động (nếu có việc cần làm), và dùng **in đậm** cho số liệu, mốc thời gian, người phụ trách hoặc từ khóa trọng tâm.\n"
            "- Nếu ghi chú ngắn (< 4 dòng), trình bày gọn gàng tự nhiên, không vẽ thêm mục rườm rà.\n"
            "- Không bọc toàn bộ nội dung trong khối ```markdown``` và không viết lời mở đầu kiểu 'Dưới đây là...'.\n"
            "- Nếu tiêu đề đang trống hoặc sơ sài, đề xuất tiêu đề ngắn gọn, súc tích <= 65 ký tự."
        )
    elif mode == "extract_schedule":
        task_desc = (
            "Rút trích các đầu việc cần làm (action items) từ ghi chú thành danh sách checklist Markdown "
            "`- [ ] **Tên việc** — Người phụ trách / Hạn chót` rõ ràng, dễ tick trực tiếp trên màn hình Pinote "
            "(có thể chia `## Việc cần làm` và `## Ghi chú liên quan` nếu phù hợp), "
            "VÀ trích xuất mốc lịch nhắc quan trọng nhất (nếu có ngày/giờ trong ghi chú) vào trường `schedule`."
        )
    else:
        task_desc = (
            "Giữ NGUYÊN trường `content` đúng như đầu vào (không sửa chữ), chỉ gợi ý `title` gọn đẹp, "
            "`suggested_tags` (1-2 tag) và `schedule` (nếu trong ghi chú có nhắc tới ngày/giờ)."
        )

    return (
        f"{task_desc}\n"
        f"Thời điểm hiện tại (Việt Nam UTC+7): {now.strftime('%Y-%m-%d %H:%M')} ({weekday_vn}).\n"
        f"Tag hiện có của người dùng (ưu tiên chọn khớp tên nếu hợp lý): {', '.join(available_tags)}.\n"
        "Trả về ĐÚNG JSON hợp lệ:\n"
        "{\n"
        '  "title": "Tiêu đề ngắn gọn",\n'
        '  "content": "Nội dung Markdown đã xử lý (hỗ trợ ## mục, > tóm tắt, **in đậm**, - gạch đầu dòng, - [ ] checklist)",\n'
        '  "suggested_tags": ["1-2 tên tag"],\n'
        '  "schedule": null hoặc {"mode":"reminder"|"duration","startDate":"YYYY-MM-DD","endDate":"YYYY-MM-DD","time":"HH:mm"|null,"allDay":bool},\n'
        '  "summary": "1 câu ngắn mô tả thay đổi vừa thực hiện"\n'
        "}\n\n"
        f"Tiêu đề hiện tại: {clean_title or '(trống)'}\n"
        f"Nội dung hiện tại:\n{clean_content[:8000]}"
    )


def _finalize_pinote_assist_payload(
    *,
    ai_json: dict[str, Any] | None,
    mode: Literal["organize", "extract_schedule", "suggest_meta"],
    clean_title: str,
    clean_content: str,
    now: datetime,
    latency_ms: int,
) -> dict[str, Any]:
    if not ai_json:
        fallback_schedule = parse_vn_schedule_hint(f"{clean_title}\n{clean_content}", now_vn=now)
        return {
            "title": clean_title
            or (clean_content.splitlines()[0][:65].strip() if clean_content else "Ghi chú"),
            "content": clean_content,
            "suggested_tags": _infer_tags_from_text(f"{clean_title} {clean_content}"),
            "schedule": fallback_schedule,
            "summary": "Đã phân tích nhanh ghi chú Pinote.",
            "latency_ms": latency_ms,
        }

    out_title = str(ai_json.get("title") or "").strip()[:160] or clean_title
    raw_content = str(ai_json.get("content") or "").strip()
    if raw_content.startswith("```"):
        raw_content = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw_content).strip()
    out_content = (
        clean_content
        if mode == "suggest_meta"
        else raw_content[:12000] or clean_content
    )
    raw_tags = ai_json.get("suggested_tags")
    out_tags = (
        [str(t).strip()[:40] for t in raw_tags if str(t).strip()][:3]
        if isinstance(raw_tags, list)
        else []
    )
    out_schedule = normalize_pinote_schedule(ai_json.get("schedule")) or parse_vn_schedule_hint(
        f"{clean_title}\n{clean_content}", now_vn=now
    )
    out_summary = str(ai_json.get("summary") or "").strip()[:200] or "Đã xử lý ghi chú Pinote."

    return {
        "title": out_title,
        "content": out_content,
        "suggested_tags": out_tags,
        "schedule": out_schedule,
        "summary": out_summary,
        "latency_ms": latency_ms,
    }


async def run_pinote_editor_assist(
    *,
    mode: Literal["organize", "extract_schedule", "suggest_meta"],
    title: str,
    content: str,
    existing_tags: list[str],
    settings: Settings,
    now_vn: datetime | None = None,
) -> dict[str, Any]:
    """Fast in-editor Pinote AI assistant (organize / extract action items & schedule / suggest meta)."""
    clean_title = title.strip()
    clean_content = content.strip()
    if not clean_title and not clean_content:
        raise ApiError(
            "Vui lòng nhập nội dung ghi chú trước khi dùng trợ lý AI.",
            status_code=400,
            code="ERR_AI_BAD_REQUEST",
        )

    now = now_vn or datetime.now(VN_TZ)
    available_tags = [t.strip() for t in existing_tags if t.strip()] or list(DEFAULT_PINOTE_TAG_NAMES)
    prompt = _build_pinote_assist_prompt(
        mode=mode,
        clean_title=clean_title,
        clean_content=clean_content,
        available_tags=available_tags,
        now=now,
    )

    t0 = time.perf_counter()
    ai_json = await _call_pinote_json_llm(settings, prompt=prompt, timeout_s=18.0)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return _finalize_pinote_assist_payload(
        ai_json=ai_json,
        mode=mode,
        clean_title=clean_title,
        clean_content=clean_content,
        now=now,
        latency_ms=latency_ms,
    )


async def stream_pinote_editor_assist(
    *,
    mode: Literal["organize", "extract_schedule", "suggest_meta"],
    title: str,
    content: str,
    existing_tags: list[str],
    settings: Settings,
    now_vn: datetime | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """
    Streaming in-editor Pinote AI assistant yielding live SSE `(event_name, payload)` pairs:
    - `status`: genuine execution phases (`reading` -> `thinking` -> `structuring` -> `finalizing`)
    - `thought`: real Gemini native thought summaries localized into crisp Vietnamese
    - `done`: final normalized Pinote assist result (`title`, `content`, `suggested_tags`, `schedule`, `summary`)
    """
    clean_title = title.strip()
    clean_content = content.strip()
    if not clean_title and not clean_content:
        yield (
            "error",
            {"message": "Vui lòng nhập nội dung ghi chú trước khi dùng trợ lý AI."},
        )
        return

    now = now_vn or datetime.now(VN_TZ)
    available_tags = [t.strip() for t in existing_tags if t.strip()] or list(DEFAULT_PINOTE_TAG_NAMES)
    prompt = _build_pinote_assist_prompt(
        mode=mode,
        clean_title=clean_title,
        clean_content=clean_content,
        available_tags=available_tags,
        now=now,
    )

    t0 = time.perf_counter()
    read_label = (
        "Đang đọc ghi chú & phân tích đầu việc..."
        if mode == "extract_schedule"
        else "Đang đọc toàn bộ nội dung ghi chú..."
    )
    yield (
        "status",
        {
            "stage": "reading",
            "label": read_label,
            "detail": "Giữ nguyên toàn bộ số liệu, tên riêng và mốc thời gian gốc",
        },
    )

    client = _get_pinote_genai_client(settings)
    if client is None:
        fallback = _finalize_pinote_assist_payload(
            ai_json=None,
            mode=mode,
            clean_title=clean_title,
            clean_content=clean_content,
            now=now,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        yield ("done", fallback)
        return

    localizer = ThoughtLocalizerService(settings)
    ai_json: dict[str, Any] | None = None

    for model in _PINOTE_ASSIST_MODELS:
        cfg_kwargs: dict[str, object] = {
            "temperature": 0.15,
            "max_output_tokens": 2200,
            "response_mime_type": "application/json",
            "thinking_config": types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.LOW,
                include_thoughts=True,
            ),
        }

        emitted_structuring = False
        thought_chunks: list[str] = []
        output_chunks: list[str] = []
        seen_thought_titles: set[str] = set()

        try:
            yield (
                "status",
                {
                    "stage": "thinking",
                    "label": (
                        "Đang bóc tách đầu việc & mốc lịch nhắc..."
                        if mode == "extract_schedule"
                        else "Đang phân nhóm ý chính & lên bố cục..."
                    ),
                    "detail": "AI đang phân tích cấu trúc câu chữ tự nhiên",
                },
            )
            try:
                stream = await client.aio.models.generate_content_stream(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
            except Exception as first_exc:  # noqa: BLE001
                if "thinking" in str(first_exc).lower():
                    cfg_kwargs.pop("thinking_config", None)
                    stream = await client.aio.models.generate_content_stream(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                else:
                    raise

            async for chunk in stream:
                candidates = getattr(chunk, "candidates", None) or []
                for cand in candidates:
                    cand_content = getattr(cand, "content", None)
                    parts = getattr(cand_content, "parts", None) or []
                    for part in parts:
                        part_text = getattr(part, "text", None) or ""
                        if not part_text:
                            continue
                        if getattr(part, "thought", False):
                            thought_chunks.append(part_text)
                            joined_thought = "".join(thought_chunks).strip()
                            # Emit crisp localized Vietnamese thought when a full sentence/paragraph settles
                            if len(joined_thought) >= 40 and (
                                "\n" in part_text or len(joined_thought) >= 120
                            ):
                                vi_title, vi_body = await localizer.localize_thought(
                                    joined_thought, timeout_s=2.2
                                )
                                thought_chunks.clear()
                                norm_key = vi_title.strip().lower()
                                if vi_title and norm_key not in seen_thought_titles:
                                    seen_thought_titles.add(norm_key)
                                    yield (
                                        "thought",
                                        {
                                            "title": vi_title,
                                            "body": vi_body[:220],
                                        },
                                    )
                        else:
                            if thought_chunks:
                                leftover = "".join(thought_chunks).strip()
                                thought_chunks.clear()
                                if len(leftover) >= 24:
                                    vi_title, vi_body = await localizer.localize_thought(
                                        leftover, timeout_s=1.8
                                    )
                                    norm_key = vi_title.strip().lower()
                                    if vi_title and norm_key not in seen_thought_titles:
                                        seen_thought_titles.add(norm_key)
                                        yield (
                                            "thought",
                                            {
                                                "title": vi_title,
                                                "body": vi_body[:220],
                                            },
                                        )
                            if not emitted_structuring:
                                emitted_structuring = True
                                yield (
                                    "status",
                                    {
                                        "stage": "structuring",
                                        "label": (
                                            "Đang tạo danh sách checklist Markdown..."
                                            if mode == "extract_schedule"
                                            else "Đang biên tập & định dạng Markdown..."
                                        ),
                                        "detail": "Sắp xếp tiêu đề, làm nổi bật ý trọng tâm và số liệu",
                                    },
                                )
                            output_chunks.append(part_text)

            raw = "".join(output_chunks).strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw).strip()
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                ai_json = parsed
                break
        except Exception as exc:  # noqa: BLE001
            logger.debug("pinote_stream_assist_fallback", model=model, error=str(exc)[:160])
            continue

    yield (
        "status",
        {
            "stage": "finalizing",
            "label": "Đang rà soát lịch nhắc & hoàn tất ghi chú...",
            "detail": "Kiểm tra lại thẻ tag và đồng bộ cấu trúc",
        },
    )

    latency_ms = int((time.perf_counter() - t0) * 1000)
    final_data = _finalize_pinote_assist_payload(
        ai_json=ai_json,
        mode=mode,
        clean_title=clean_title,
        clean_content=clean_content,
        now=now,
        latency_ms=latency_ms,
    )
    yield ("done", final_data)


def _extract_search_tokens(query: str) -> list[str]:
    stop = {
        "pinote",
        "note",
        "ghi",
        "chú",
        "chu",
        "của",
        "cua",
        "anh",
        "chị",
        "chi",
        "em",
        "mình",
        "minh",
        "sếp",
        "sep",
        "tôi",
        "toi",
        "tao",
        "có",
        "co",
        "không",
        "khong",
        "xem",
        "tìm",
        "tim",
        "lại",
        "lai",
        "giúp",
        "giup",
        "tuần",
        "tuan",
        "này",
        "nay",
        "hôm",
        "hom",
        "trước",
        "truoc",
        "lịch",
        "lich",
        "nhắc",
        "nhac",
        "gì",
        "gi",
        "nào",
        "nao",
        "các",
        "cac",
        "mấy",
        "may",
        "những",
        "nhung",
        "về",
        "ve",
        "và",
        "va",
        "cho",
    }
    raw_tokens = re.findall(r"[a-zA-Z0-9À-ỹ_-]{2,}", query.lower())
    return [t for t in raw_tokens if t not in stop][:6]


async def fetch_user_pinotes_snapshot(
    dbs: ExternalDbRegistry | None,
    *,
    user_id: str,
    query: str = "",
) -> tuple[dict[str, Any], str]:
    """
    Strictly private, read-only query against Office DB `pinotes` & `pinote_tags`
    scoped EXCLUSIVELY to `user_id` (zero cross-user access, zero shared cache).
    """
    if dbs is None or not dbs.is_configured("office"):
        return {"total_notes": 0, "notes": [], "upcoming_scheduled": [], "tags": []}, "Nguồn dữ liệu Office chưa sẵn sàng."

    try:
        uid = str(uuid.UUID(user_id.strip()))
    except (ValueError, AttributeError):
        return {
            "total_notes": 0,
            "notes": [],
            "upcoming_scheduled": [],
            "tags": [],
        }, "Tài khoản xem trước chưa có dữ liệu Pinote cá nhân."

    today_iso = datetime.now(VN_TZ).date().isoformat()
    notes_rows = await dbs.query_rows(
        "office",
        """
        SELECT
            p.note_id,
            p.title,
            p.content,
            p.schedule_mode,
            p.schedule_start_date,
            p.schedule_end_date,
            p.schedule_time,
            p.schedule_all_day,
            p.created_at,
            p.updated_at,
            COALESCE(
                ARRAY_AGG(t.name ORDER BY t.name) FILTER (WHERE t.tag_id IS NOT NULL),
                ARRAY[]::text[]
            ) AS tag_names
        FROM pinotes p
        LEFT JOIN pinote_tag_links l ON l.note_id = p.note_id
        LEFT JOIN pinote_tags t ON t.tag_id = l.tag_id AND t.user_id = p.user_id
        WHERE p.user_id = CAST(:uid AS uuid)
        GROUP BY p.note_id
        ORDER BY p.updated_at DESC
        LIMIT 60
        """,
        {"uid": uid},
    )

    tag_rows = await dbs.query_rows(
        "office",
        """
        SELECT tag_id, name
        FROM pinote_tags
        WHERE user_id = CAST(:uid AS uuid)
        ORDER BY created_at ASC
        LIMIT 30
        """,
        {"uid": uid},
    )

    def _serialize(row: dict[str, Any], max_content: int = 500) -> dict[str, Any]:
        content_raw = str(row.get("content") or "").strip()
        sched = (
            {
                "mode": row.get("schedule_mode"),
                "startDate": row.get("schedule_start_date"),
                "endDate": row.get("schedule_end_date") or row.get("schedule_start_date"),
                "time": row.get("schedule_time"),
                "allDay": bool(row.get("schedule_all_day", True)),
            }
            if row.get("schedule_start_date")
            else None
        )
        return {
            "note_id": str(row.get("note_id") or ""),
            "title": str(row.get("title") or "").strip() or "(Không có tiêu đề)",
            "content": content_raw[:max_content] + ("..." if len(content_raw) > max_content else ""),
            "tags": list(row.get("tag_names") or []),
            "schedule": sched,
            "updated_at": str(row.get("updated_at") or ""),
        }

    upcoming_rows = [
        r
        for r in notes_rows
        if r.get("schedule_start_date")
        and str(r.get("schedule_end_date") or r.get("schedule_start_date")) >= today_iso
    ]
    upcoming_rows.sort(
        key=lambda r: (
            str(r.get("schedule_start_date") or "9999-12-31"),
            str(r.get("schedule_time") or "23:59"),
        )
    )

    tokens = _extract_search_tokens(query)
    matched_rows: list[dict[str, Any]] = []
    if tokens:
        for r in notes_rows:
            hay = f"{r.get('title', '')} {r.get('content', '')} {' '.join(r.get('tag_names') or [])}".lower()
            if any(tok in hay for tok in tokens):
                matched_rows.append(r)

    payload = {
        "today_vn": today_iso,
        "total_notes": len(notes_rows),
        "upcoming_scheduled": [_serialize(r, max_content=600) for r in upcoming_rows[:15]],
        "matched_notes": [_serialize(r, max_content=1100) for r in matched_rows[:10]],
        "recent_notes": [_serialize(r, max_content=420) for r in notes_rows[:15]],
        "tags": [str(t.get("name") or "") for t in tag_rows if t.get("name")],
    }
    summary = (
        f"Đã truy xuất {len(notes_rows)} ghi chú Pinote cá nhân "
        f"({len(upcoming_rows)} lịch nhắc sắp tới)."
    )
    return payload, summary
