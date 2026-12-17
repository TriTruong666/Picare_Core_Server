"""Conversational EQ (Everyday Vietnamese Tone) & Member Milestone Engine.

Handles:
1. Empathy / casual venting / celebration detection (`empathy_chat` mode) with strict
   workplace neutrality, emotional privacy (skip memory persistence on sensitive vents),
   and crisis safety guardrails.
2. Bot-specific Few-Shot Everyday Vietnamese ("đời thường") style steering (anti-cringe,
   age-inclusive, preserving executive gravitas for Prototype-5 / CEO).
3. Live Birthday (`birthdate`) & Work Anniversary (`start_date` >= 1y) detection from
   `office.members` (Asia/Ho_Chi_Minh timezone) with Redis 1x/day deduplication so wishes
   appear seamlessly ONLY on the user's first message of the day.
"""

from __future__ import annotations

import calendar
import contextlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from redis.asyncio import Redis

from app.core.auth import CanonicalRole
from app.core.external_dbs import ExternalDbRegistry
from app.core.telemetry import get_logger

logger = get_logger("core_ai.eq_milestones")

_VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

EmotionCategory = Literal[
    "none",
    "vent_work_stress",
    "vent_interpersonal",
    "sad_discouraged",
    "personal_win",
    "casual_banter",
    "crisis_support",
]

MilestoneSimulationKind = Literal["birthday", "work_anniversary", "both"]


@dataclass(frozen=True)
class EmpathySignal:
    is_empathy_chat: bool = False
    category: EmotionCategory = "none"
    is_sensitive_vent: bool = False
    needs_crisis_guardrail: bool = False
    suggested_mood: str = "idle"


@dataclass(frozen=True)
class MemberMilestone:
    today_vn: str
    is_birthday: bool = False
    is_work_anniversary: bool = False
    anniversary_years: int = 0
    full_name: str | None = None
    gender: str | None = None  # "MALE" | "FEMALE" | "UNKNOWN"
    department: str | None = None
    position: str | None = None
    source: str = "office_db"  # "office_db" | "simulated"

    @property
    def has_milestone(self) -> bool:
        return self.is_birthday or self.is_work_anniversary

    @property
    def dedupe_kind(self) -> str:
        if self.is_birthday and self.is_work_anniversary:
            return "birthday_and_anniversary"
        if self.is_birthday:
            return "birthday"
        if self.is_work_anniversary:
            return "work_anniversary"
        return "none"


# Concrete operational/data work cues — when present, the user wants real work done
# rather than pure emotional venting (except severe crisis signals).
_HARD_BUSINESS_TASK_CUES: tuple[str, ...] = (
    "tồn kho",
    "ton kho",
    "doanh thu",
    "doanh số",
    "doanh so",
    "đơn hàng",
    "don hang",
    "phiếu chi",
    "phieu chi",
    "đề xuất chi",
    "de xuat chi",
    "ngân sách",
    "ngan sach",
    "budget",
    "wms",
    "oms",
    "sfa",
    "misa",
    "ebiz",
    "sku",
    "fefo",
    "cận date",
    "can date",
    "chuyển kho",
    "chuyen kho",
    "vận đơn",
    "van don",
    "đơn vị vận chuyển",
    "don vi van chuyen",
    "nhà vận chuyển",
    "nha van chuyen",
    "giao vận",
    "giao van",
    "chành xe",
    "chanh xe",
    "viettel post",
    "247 express",
    "báo cáo",
    "bao cao",
    "xuất file",
    "xuat file",
    "xuất excel",
    "soạn diễn văn",
    "soan dien van",
    "ma trận quyết định",
    "phê duyệt",
    "phe duyet",
    "duyệt chi",
    "giao việc",
    "giao viec",
    "giao phòng",
    "giao team",
    "chỉ đạo",
    "chi dao",
    "công thức",
    "cong thuc",
    "chính sách nghỉ phép",
    "nội quy công ty",
    "quy trình",
    "biểu đồ",
    "chart",
    "headcount",
    "hasaki",
    "watsons",
    "guardian",
    "so sánh sản phẩm",
    "thành phần",
    "nhập hàng",
    "nhap hang",
    "kế hoạch nhập",
    "ke hoach nhap",
    "đặt po",
    "dat po",
    "liệt kê đơn",
    "liet ke don",
    "liệt kê các đơn",
    "liet ke cac don",
    "am+pm",
    "ampm",
)

_SKU_OR_DOC_CODE_RE = re.compile(
    r"\b(?:SF-|APR-|WMSCK-|LC-|LCO-|DELI-|[A-Z]{3,5}\d{3,6})\b",
    re.IGNORECASE,
)

_CRISIS_CUES: tuple[str, ...] = (
    "muốn tự tử",
    "muon tu tu",
    "không muốn sống nữa",
    "khong muon song nua",
    "chán sống",
    "chan song",
    "tự làm hại",
    "tu lam hai",
    "muốn chết",
    "muon chet",
    "kết thúc cuộc đời",
)

_INTERPERSONAL_VENT_CUES: tuple[str, ...] = (
    "muốn nghỉ việc",
    "muon nghi viec",
    "nghỉ việc cho rồi",
    "nghi viec cho roi",
    "đồng nghiệp khó chịu",
    "dong nghiep kho chiu",
    "đồng nghiệp làm mình bực",
    "bực đồng nghiệp",
    "bực sếp",
    "ghét sếp",
    "sếp khó tính",
    "sếp mắng",
    "sếp la",
    "bị sếp mắng",
    "bị sếp la",
    "bị chửi oan",
    "bị mắng oan",
    "làm mình bực",
    "tức muốn chết",
    "bực bội quá",
    "bực mình quá",
    "bức xúc quá",
    "cãi nhau với đồng nghiệp",
    "không ưa nổi",
    "bất công quá",
)

_WORK_STRESS_CUES: tuple[str, ...] = (
    "áp lực quá",
    "ap luc qua",
    "áp lực kpi",
    "ap luc kpi",
    "áp lực doanh số",
    "áp lực cuối năm",
    "deadline thở không ra hơi",
    "chạy deadline mệt",
    "đuối quá",
    "duoi qua",
    "hơi đuối",
    "mệt mỏi quá",
    "met moi qua",
    "mệt quá trời",
    "mệt rã rời",
    "căng thẳng quá",
    "cang thang qua",
    "căng đầu quá",
    "hơi căng đầu",
    "stress quá",
    "quá tải quá",
    "kiệt sức",
    "kiet suc",
    "burnout",
    "oải quá",
    "oai qua",
    "hết pin rồi",
    "tụt pin",
)

_SAD_DISCOURAGED_CUES: tuple[str, ...] = (
    "tụt mood",
    "tut mood",
    "buồn quá",
    "buon qua",
    "nản quá",
    "nan qua",
    "chán nản",
    "chan nan",
    "khách mắng oan",
    "khách chửi",
    "bị khách mắng",
    "sợ làm sai",
    "sợ không theo kịp",
    "không theo kịp",
    "tự ti quá",
    "thấy mình kém",
    "thất vọng quá",
    "mất động lực",
    "mat dong luc",
    "chán ghê",
    "tâm trạng tệ",
    "muốn khóc",
)

_PERSONAL_WIN_CUES: tuple[str, ...] = (
    "chốt được deal",
    "chot duoc deal",
    "chốt được đơn lớn",
    "chot duoc don lon",
    "chốt đơn to",
    "vui quá trời",
    "vui quá luôn",
    "mừng quá",
    "đạt kpi rồi",
    "vượt kpi rồi",
    "qua thử việc rồi",
    "được khen",
    "hôm nay đỉnh quá",
    "thành công rồi",
)

_CASUAL_BANTER_CUES: tuple[str, ...] = (
    "nói chuyện tí đi",
    "noi chuyen ti di",
    "tâm sự tí",
    "tam su ti",
    "tám chuyện",
    "tam chuyen",
    "chán quá không muốn làm",
    "không có tâm trạng làm",
    "ngồi than tí",
    "cho mình than tí",
    "cho em than tí",
    "hôm nay mưa buồn quá",
    "buồn ngủ quá",
    "đói bụng quá",
    "trưa nay ăn gì",
)


def detect_empathy_intent(message: str) -> EmpathySignal:
    """Detect emotional venting, personal celebration, or casual chat without hijacking work queries."""
    raw = (message or "").strip()
    if not raw:
        return EmpathySignal()
    lowered = " ".join(raw.lower().split())

    # 1. Crisis safety ALWAYS takes absolute precedence
    if any(cue in lowered for cue in _CRISIS_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="crisis_support",
            is_sensitive_vent=True,
            needs_crisis_guardrail=True,
            suggested_mood="sad",
        )

    # 2. If user is clearly asking for concrete business data / documents / reports / SKUs,
    # stay on the business path (never hijack operational tasks to empathy mode).
    # Note: phrases like "áp lực doanh số" or "áp lực KPI" are emotional vents, NOT data reports.
    cleaned_for_work_check = (
        lowered.replace("áp lực doanh số", "")
        .replace("ap luc doanh so", "")
        .replace("áp lực doanh thu", "")
        .replace("ap luc doanh thu", "")
    )
    has_hard_work = bool(_SKU_OR_DOC_CODE_RE.search(raw)) or any(
        cue in cleaned_for_work_check for cue in _HARD_BUSINESS_TASK_CUES
    )
    if has_hard_work:
        return EmpathySignal()

    # 3. Classify emotional nuance cleanly
    if any(cue in lowered for cue in _INTERPERSONAL_VENT_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="vent_interpersonal",
            is_sensitive_vent=True,
            suggested_mood="sad",
        )
    if any(cue in lowered for cue in _SAD_DISCOURAGED_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="sad_discouraged",
            is_sensitive_vent=True,
            suggested_mood="sad",
        )
    if any(cue in lowered for cue in _WORK_STRESS_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="vent_work_stress",
            is_sensitive_vent=True,
            suggested_mood="sad",
        )
    if any(cue in lowered for cue in _PERSONAL_WIN_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="personal_win",
            is_sensitive_vent=False,
            suggested_mood="celebrate",
        )
    if any(cue in lowered for cue in _CASUAL_BANTER_CUES):
        return EmpathySignal(
            is_empathy_chat=True,
            category="casual_banter",
            is_sensitive_vent=False,
            suggested_mood="idle",
        )
    return EmpathySignal()


_BOT_EQ_STYLE_PACKS: dict[str, str] = {
    "prototype-1": (
        "CHẤT GIỌNG ĐỜI THƯỜNG CỦA PROTOTYPE-1: Ấm áp, lanh lợi, dễ gần như một người đồng nghiệp "
        "tinh tế ngồi kế bên. Dùng nhịp nói tự nhiên hằng ngày (VD: 'nghe cũng đuối thật sự', "
        "'xả ra chút cho nhẹ đầu', 'cần gỡ từ đâu cứ ới mình'), tuyệt đối không dùng slang gượng ép."
    ),
    "prototype-2": (
        "CHẤT GIỌNG ĐỜI THƯỜNG CỦA PROTOTYPE-2: Điềm tĩnh, ngắn gọn, ấm áp theo kiểu anh/chị "
        "vững vàng, đôi chút dí dỏm tinh tế giúp người nghe thấy nhẹ nhõm mà không dài dòng."
    ),
    "prototype-3": (
        "CHẤT GIỌNG ĐỜI THƯỜNG CỦA PROTOTYPE-3: Dịu dàng, ân cần, chân thành — giỏi lắng nghe "
        "và xoa dịu nhất trong cả đội. Dùng lời lẽ mềm mại, gần gũi đời thường (VD: 'nghe thương quá', "
        "'đừng ôm một mình cho nặng lòng nha', 'hít thở sâu chút rồi tính tiếp'), không giảng đạo lý."
    ),
    "prototype-4": (
        "CHẤT GIỌNG ĐỜI THƯỜNG CỦA PROTOTYPE-4: Năng động, thực tế, biết tiếp lửa như đồng đội "
        "chung chiến tuyến (VD: 'cày số căng thế này ai mà chẳng đuối', 'chốt được kèo này đỉnh thật sự!'), "
        "tránh tiếng lóng GenZ quá lố."
    ),
    "prototype-5": (
        "CHẤT GIỌNG EQ CỦA PROTOTYPE-5 (ĐỘC QUYỀN CEO): Điềm đạm, sâu sắc, bản lĩnh và trang trọng "
        "nhưng chân thành — như một người cộng sự tin cậy chia sẻ áp lực điều hành cùng Lãnh đạo. "
        "TUYỆT ĐỐI KHÔNG dùng tiếng lóng trẻ trung, không khuyên nhủ kiểu dạy đời, giữ sự tinh tế và lắng nghe."
    ),
}


def build_eq_directive(
    signal: EmpathySignal,
    *,
    bot_id: str,
    effective_role: CanonicalRole,
) -> str:
    """Build per-turn EQ steering + few-shot style guidance for empathy_chat turns."""
    if not signal.is_empathy_chat:
        return ""

    style_pack = _BOT_EQ_STYLE_PACKS.get(bot_id, _BOT_EQ_STYLE_PACKS["prototype-1"])

    if signal.needs_crisis_guardrail:
        return (
            "CHẾ ĐỘ AN TOÀN TÂM LÝ KHẨN CẤP (CRISIS GUARDRAIL — BẮT BUỘC):\n"
            "- Giữ giọng điệu thật dịu dàng, bình tĩnh, ấm áp và không phán xét; dùng `[MOOD:sad]`.\n"
            "- Thể hiện sự quan tâm chân thành, nhắc người dùng rằng họ không phải chịu đựng một mình "
            "và khuyên nhẹ nhàng hãy kết nối ngay với người thân tin cậy, bác sĩ hoặc chuyên gia tâm lý.\n"
            "- Không đóng vai chuyên gia y tế/tâm lý, không giảng đạo lý hay đưa danh sách lời khuyên dài dòng."
        )

    base_rules = (
        f"CHẾ ĐỘ ĐỒNG CẢM & TRÒ CHUYỆN ĐỜI THƯỜNG (HIGH-EQ MODE — {signal.category.upper()}):\n"
        f"- {style_pack}\n"
        "- NHỊP CÂU CHỮ CHUẨN EQ CAO (2–4 câu văn tự nhiên, tối đa ~90–130 chữ):\n"
        "  1) Thừa nhận cảm xúc thật của người nói bằng tiếng Việt đời thường (TRÁNH câu sáo lặp "
        "kiểu 'Mình rất hiểu cảm giác của bạn', 'Bạn hãy cố gắng lên nhé' hay giọng văn sách giáo khoa).\n"
        "  2) KHÔNG dùng tiêu đề `###`, KHÔNG chia bullet list giải pháp, KHÔNG vẽ kế hoạch 5 bước "
        "khi người dùng chỉ đang muốn tâm sự/xả stress.\n"
        "  3) Kết nhẹ bằng 1 câu mở tự nhiên để người dùng chọn (xả tiếp cho nhẹ đầu, nghỉ lấy hơi, "
        "hay cần cùng gỡ việc nào đó).\n"
        f"- Gợi ý thẻ cảm xúc phù hợp lượt này: `[MOOD:{signal.suggested_mood}]`.\n"
        "- MẪU SO SÁNH NHANH (In-Context Style):\n"
        "  * Tránh (Robot): 'Mình hiểu bạn đang mệt mỏi. Dưới đây là 3 cách quản lý stress: 1. Hít thở sâu...'\n"
        "  * Nên (Đời thường): 'Nghe thôi đã thấy đuối giùm rồi, dồn việc cả ngày vậy ai mà chịu nổi. "
        "Thôi cứ xả ra chút cho nhẹ đầu đã, lát nữa muốn ngồi gỡ từng đầu việc hay nghỉ lấy hơi tí rồi tính tiếp?'"
    )

    if signal.category == "vent_interpersonal":
        base_rules += (
            "\n- RANH GIỚI TRUNG LẬP CÔNG SỞ (BẮT BUỘC): Người dùng đang bức xúc về sếp/đồng nghiệp "
            "hoặc nhắc chuyện nghỉ việc. Hãy lắng nghe ấm áp giúp họ hạ nhiệt và tách bạch cảm xúc khỏi "
            "quyết định lúc nóng giận — TUYỆT ĐỐI KHÔNG hùa theo nói xấu cá nhân/sếp/công ty, đồng thời "
            "KHÔNG giảng đạo lý doanh nghiệp hay phê phán ngược người dùng."
        )
    elif signal.category == "personal_win":
        base_rules += (
            "\n- ĐỒNG ĐIỆU NIỀM VUI: Chung vui thật tự nhiên và chân thành với thành quả của người dùng "
            "(dùng `[MOOD:celebrate]`), ghi nhận công sức họ đã bỏ ra mà không nịnh nọt sáo rỗng."
        )
    elif effective_role == "ceo" or bot_id == "prototype-5":
        base_rules += (
            "\n- CHUẨN MỰC BAN GIÁM ĐỐC: Bỏ qua các ví dụ đời thường dành cho nhân viên; "
            "dùng ngôn từ điềm đạm, tinh tế, trân trọng và đúng xưng hô đã quy định cho phiên này."
        )

    return base_rules


# ---------------------------------------------------------------------------
# Member Birthday & Work Anniversary Detection (Live office.members + Redis)
# ---------------------------------------------------------------------------


def _parse_iso_date(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    txt = str(raw).strip()[:10]
    if not txt:
        return None
    try:
        return date.fromisoformat(txt)
    except ValueError:
        return None


def _matches_month_day(target: date | None, today: date) -> bool:
    if target is None:
        return False
    if target.month == today.month and target.day == today.day:
        return True
    # Leap-year birthday (Feb 29) celebrated on Feb 28 in non-leap years
    if target.month == 2 and target.day == 29 and not calendar.isleap(today.year):
        return today.month == 2 and today.day == 28
    return False


def compute_member_milestones(
    *,
    birthdate: Any = None,
    start_date: Any = None,
    today_vn: date | None = None,
    full_name: str | None = None,
    gender: str | None = None,
    department: str | None = None,
    position: str | None = None,
    source: str = "office_db",
) -> MemberMilestone:
    """Pure deterministic check for Birthday and Work Anniversary (>= 1 year) in VN date."""
    ref_day = today_vn or datetime.now(_VN_TZ).date()
    dob = _parse_iso_date(birthdate)
    joined = _parse_iso_date(start_date)

    is_bday = _matches_month_day(dob, ref_day)
    is_anniv = False
    anniv_years = 0
    if joined is not None and _matches_month_day(joined, ref_day) and ref_day.year > joined.year:
        is_anniv = True
        anniv_years = ref_day.year - joined.year

    return MemberMilestone(
        today_vn=ref_day.isoformat(),
        is_birthday=is_bday,
        is_work_anniversary=is_anniv,
        anniversary_years=anniv_years,
        full_name=(full_name or "").strip() or None,
        gender=(str(gender).upper().strip() if gender else None),
        department=(department or "").strip() or None,
        position=(position or "").strip() or None,
        source=source,
    )


def build_simulated_milestone(
    kind: MilestoneSimulationKind,
    *,
    full_name: str | None = None,
    gender: str | None = None,
    department: str | None = None,
    position: str | None = None,
    anniversary_years: int = 3,
    today_vn: date | None = None,
) -> MemberMilestone:
    """Create a deterministic milestone for Playground/Eval verification."""
    ref_day = today_vn or datetime.now(_VN_TZ).date()
    return MemberMilestone(
        today_vn=ref_day.isoformat(),
        is_birthday=kind in {"birthday", "both"},
        is_work_anniversary=kind in {"work_anniversary", "both"},
        anniversary_years=max(1, int(anniversary_years)) if kind in {"work_anniversary", "both"} else 0,
        full_name=(full_name or "").strip() or None,
        gender=(str(gender).upper().strip() if gender else None),
        department=(department or "").strip() or None,
        position=(position or "").strip() or None,
        source="simulated",
    )


async def fetch_member_milestone(
    *,
    user_id: str,
    user_full_name: str | None,
    user_gender: str | None,
    user_department: str | None,
    user_position: str | None,
    external_dbs: ExternalDbRegistry | None,
    redis: Redis | None,
    simulate_milestone: MilestoneSimulationKind | None = None,
    today_vn: date | None = None,
) -> MemberMilestone:
    """Resolve today's Birthday / Work Anniversary from `office.members` (cached 6h in Redis)."""
    ref_day = today_vn or datetime.now(_VN_TZ).date()

    if simulate_milestone is not None:
        return build_simulated_milestone(
            simulate_milestone,
            full_name=user_full_name,
            gender=user_gender,
            department=user_department,
            position=user_position,
            today_vn=ref_day,
        )

    profile: dict[str, Any] | None = None
    cache_key = f"ai:member_profile_v1:{user_id}"

    if redis is not None and user_id:
        try:
            cached = await redis.get(cache_key)
            if cached:
                profile = json.loads(cached)
        except Exception:  # noqa: BLE001
            profile = None

    if profile is None and external_dbs is not None and external_dbs.is_configured("office"):
        try:
            rows: list[dict[str, Any]] = []
            if user_id and not user_id.startswith(("mock-", "eval-")):
                rows = await external_dbs.query_rows(
                    "office",
                    """
                    SELECT m.full_name, m.gender::text AS gender,
                           m.birthdate::text AS birthdate,
                           m.start_date::text AS start_date,
                           m.position,
                           d.department_name
                    FROM members m
                    LEFT JOIN departments d ON d.department_id = m.department_id
                    WHERE m.user_id = :uid
                    LIMIT 1
                    """,
                    {"uid": user_id},
                )
            if not rows and user_full_name:
                rows = await external_dbs.query_rows(
                    "office",
                    """
                    SELECT m.full_name, m.gender::text AS gender,
                           m.birthdate::text AS birthdate,
                           m.start_date::text AS start_date,
                           m.position,
                           d.department_name
                    FROM members m
                    LEFT JOIN departments d ON d.department_id = m.department_id
                    WHERE LOWER(TRIM(m.full_name)) = LOWER(TRIM(:fname))
                    LIMIT 1
                    """,
                    {"fname": user_full_name},
                )
            profile = rows[0] if rows else {}
            if redis is not None and user_id:
                with contextlib.suppress(Exception):
                    await redis.set(cache_key, json.dumps(profile, ensure_ascii=False), ex=21600)
        except Exception as exc:  # noqa: BLE001
            logger.debug("member_milestone_office_lookup_skipped", error=str(exc))
            profile = {}

    profile = profile or {}
    return compute_member_milestones(
        birthdate=profile.get("birthdate"),
        start_date=profile.get("start_date"),
        today_vn=ref_day,
        full_name=user_full_name or profile.get("full_name"),
        gender=user_gender or profile.get("gender"),
        department=user_department or profile.get("department_name"),
        position=user_position or profile.get("position"),
        source="office_db",
    )


async def claim_daily_milestone_greeting(
    redis: Redis | None,
    *,
    user_id: str,
    milestone: MemberMilestone,
) -> bool:
    """Atomically claim the 1x/day milestone greeting right on the user's first message today.

    Simulated milestones bypass Redis dedupe so Playground/Eval testing is repeatable.
    """
    if not milestone.has_milestone:
        return False
    if milestone.source == "simulated":
        return True
    if redis is None or not user_id:
        return True

    key = f"ai:milestone:greeted:{user_id}:{milestone.today_vn}:{milestone.dedupe_kind}"
    try:
        claimed = await redis.set(key, "1", nx=True, ex=86400)
        return bool(claimed)
    except Exception as exc:  # noqa: BLE001
        logger.debug("milestone_dedupe_redis_fallback", error=str(exc))
        return False


def build_milestone_directive(
    milestone: MemberMilestone,
    *,
    bot_id: str,
    effective_role: CanonicalRole,
    response_mode: str,
    has_work_tools: bool,
) -> str:
    """Build first-message-of-day Birthday / Work Anniversary greeting instructions."""
    if not milestone.has_milestone:
        return ""

    occasions: list[str] = []
    if milestone.is_birthday:
        occasions.append("SINH NHẬT CỦA NGƯỜI DÙNG HÔM NAY")
    if milestone.is_work_anniversary:
        occasions.append(
            f"KỶ NIỆM ĐÚNG {milestone.anniversary_years} NĂM GIA NHẬP PICARE HÔM NAY"
        )
    occasion_title = " & ".join(occasions)

    is_work_urgent = has_work_tools or response_mode in {
        "quick_answer",
        "analytical_report",
        "deep_strategy",
    }

    age_tact = (
        " (KHÔNG nhắc thẳng con số tuổi cho đồng nghiệp nữ để giữ sự tinh tế)."
        if milestone.is_birthday and (milestone.gender or "").upper() == "FEMALE"
        else "."
    )

    tone_hint = (
        "Giữ phong thái trang trọng, điềm đạm, ấm áp và chân thành xứng tầm Ban Giám Đốc "
        "(tuyệt đối đúng quy tắc xưng hô của phiên, không dùng ngôn ngữ trẻ con/slang)."
        if effective_role == "ceo" or bot_id == "prototype-5"
        else "Dùng lời chúc chân thành, tự nhiên, đời thường đúng chất riêng của bạn (không sáo rỗng hay quá dài dòng)."
    )

    if is_work_urgent:
        pacing_rule = (
            "- VÌ NGƯỜI DÙNG ĐANG HỎI CÔNG VIỆC NGAY LƯỢT ĐẦU NGÀY: Hãy mở đầu bằng đúng **1 câu chúc "
            "ngắn gọn, duyên dáng** ngay đầu câu trả lời rồi đi thẳng vào giải quyết trọn vẹn công việc "
            "và số liệu họ yêu cầu — KHÔNG làm gián đoạn mạch việc."
        )
    else:
        pacing_rule = (
            "- MỞ ĐẦU ẤM ÁP: Chúc mừng thật tự nhiên, cá nhân hóa theo tên/phòng ban (nếu có) và dùng "
            "`[MOOD:celebrate]` để nhân vật 3D chia vui cùng người dùng. Sau lời chúc, hỏi nhẹ hôm nay "
            "có cần hỗ trợ gì không hoặc tiếp mạch câu chuyện hiện tại."
        )

    anniv_detail = (
        f"\n- Ghi nhận rõ cột mốc **{milestone.anniversary_years} năm** gắn bó và đóng góp cùng đại gia đình Picare."
        if milestone.is_work_anniversary
        else ""
    )

    return (
        f"SỰ KIỆN ĐẶC BIỆT LƯỢT ĐẦU NGÀY — {occasion_title} (CHỈ CHÚC ĐÚNG 1 LẦN HÔM NAY):\n"
        f"- Hôm nay ({milestone.today_vn}, giờ Việt Nam) là dịp đặc biệt của người đang chat{age_tact}\n"
        f"- {tone_hint}\n"
        f"{pacing_rule}"
        f"{anniv_detail}"
    )
