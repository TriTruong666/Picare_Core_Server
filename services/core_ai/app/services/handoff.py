from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CanonicalRole
from app.models.bot import AiBot
from app.services.llm.decision_router import TurnDecisionResult
from app.services.tools.meeting_suite import detect_meeting_schedule_intent
from app.services.tools.mobile_app_guide import detect_mobile_app_guide_intent
from app.services.tools.pinote_suite import detect_pinote_intent

# Canonical default RBAC matrix (mirrors seed_defaults.BOTS_SEED; live DB allowed_roles overrides)
DEFAULT_BOT_ALLOWED_ROLES: dict[str, frozenset[str]] = {
    "prototype-1": frozenset(
        {"ceo", "admin", "finance", "hr", "sales", "marketing_ecom", "operations", "intern"}
    ),
    "prototype-2": frozenset({"ceo", "admin", "finance"}),
    "prototype-3": frozenset(
        {"ceo", "admin", "finance", "hr", "sales", "marketing_ecom", "operations", "intern"}
    ),
    "prototype-4": frozenset({"ceo", "admin", "sales", "marketing_ecom"}),
    "prototype-5": frozenset({"ceo"}),
}

_BOT_ROLE_AUDIENCE_LABELS: dict[str, str] = {
    "prototype-1": "toàn bộ nhân viên Picare",
    "prototype-2": "Ban Giám Đốc, Admin & bộ phận Tài chính - Kế toán",
    "prototype-3": "toàn bộ nhân viên Picare (Nhân sự & Tri thức nội bộ)",
    "prototype-4": "Ban Giám Đốc, Admin & bộ phận Kinh doanh - Marketing/E-commerce",
    "prototype-5": "độc quyền CEO / Ban Giám Đốc",
}


def get_allowed_bot_ids_for_role(effective_role: CanonicalRole) -> set[str]:
    """Return the default set of Prototype IDs accessible to this canonical role."""
    return {
        bot_id
        for bot_id, roles in DEFAULT_BOT_ALLOWED_ROLES.items()
        if effective_role in roles
    }


def _compile_cue_patterns(cues: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    """Compile word-boundary patterns so acronyms ('hr', 'oms', 'sfa') never substring-match."""
    patterns: list[re.Pattern[str]] = []
    for cue in cues:
        escaped = re.escape(cue)
        if cue.endswith("-"):
            # Document / order code prefixes like 'apr-' or 'sf-' must precede a token
            patterns.append(re.compile(rf"(?<!\w){escaped}[a-z0-9]", re.IGNORECASE))
        else:
            patterns.append(re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE))
    return tuple(patterns)


def _count_cue_hits(text: str, patterns: tuple[re.Pattern[str], ...]) -> int:
    return sum(1 for pat in patterns if pat.search(text))


# Typo-resilient explicit bot mentions: 'Prototype 5', 'prototyp 5', 'proto 5', 'P5', 'p-5'
_EXPLICIT_BOT_RE = re.compile(
    r"(?:prototyp[e]?[\s\-_]*([1-5])\b|\bproto[\s\-_]*([1-5])\b|\bp[\s\-_]?([1-5])\b)",
    re.IGNORECASE,
)

_CEO_ALIAS_CUES: tuple[str, ...] = (
    "quân sư",
    "quan su",
    "cố vấn chiến lược",
    "co van chien luoc",
    "trợ lý ceo",
    "tro ly ceo",
)

# Writing / proofreading / creative / pure-formula guard: NEVER auto-hijack non-CEO to P3!
_NON_ROUTING_WRITING_CUES: tuple[str, ...] = (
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
    "lời dẫn mc",
    "loi dan mc",
    "kịch bản mc",
    "kich ban mc",
    "gala dinner",
    "lời chúc",
    "loi chuc",
    "chúc mừng sinh nhật",
    "thư xin lỗi",
    "thư cảm ơn",
    "tâm thư",
    "khai xuân",
    "slogan",
    "caption",
    "sửa lỗi chính tả",
    "sua loi chinh ta",
    "sửa chính tả",
    "sua chinh ta",
    "soát lỗi chính tả",
    "soat loi chinh ta",
    "hiệu đính",
    "hieu dinh",
    "viết lại câu này",
    "trình bày lại cho chuyên nghiệp",
    "công thức tính",
    "cong thuc tinh",
)

# Specialist routing cues — STRICT, high-precision phrases (no casual 'nhân viên'/'phòng ban'/'hr')
_FINANCE_CUES: tuple[str, ...] = (
    "giá vốn",
    "gia von",
    "cogs",
    "ngân sách",
    "ngan sach",
    "đề xuất chi",
    "de xuat chi",
    "phiếu chi",
    "phieu chi",
    "đơn chi phí",
    "don chi phi",
    "chứng từ chi",
    "chung tu chi",
    "thanh toán",
    "thanh toan",
    "công nợ",
    "cong no",
    "dòng tiền",
    "dong tien",
    "biên lợi nhuận",
    "bien loi nhuan",
    "điểm hòa vốn",
    "diem hoa von",
    "kế toán",
    "ke toan",
    "vượt ngân sách",
    "vuot ngan sach",
    "lợi nhuận ròng",
    "thuế tndn",
    "thuế gtgt",
    "báo cáo tài chính",
    "bao cao tai chinh",
    "phòng tài chính",
    "tài chính",
    "tai chinh",
    "apr-",
)

_HR_CUES: tuple[str, ...] = (
    "nghỉ phép",
    "nghi phep",
    "chấm công",
    "cham cong",
    "nội quy công ty",
    "noi quy cong ty",
    "nội quy lao động",
    "noi quy lao dong",
    "thực tập sinh",
    "thuc tap sinh",
    "số lượng nhân viên",
    "so luong nhan vien",
    "bao nhiêu nhân viên",
    "bao nhieu nhan vien",
    "nhân viên và phòng ban",
    "nhan vien va phong ban",
    "cơ cấu phòng ban",
    "co cau phong ban",
    "danh sách phòng ban",
    "danh sach phong ban",
    "phòng ban trong công ty",
    "quy mô nhân sự",
    "quy mo nhan su",
    "headcount",
    "hợp đồng lao động",
    "hop dong lao dong",
    "phúc lợi nhân viên",
    "phuc loi nhan vien",
    "chính sách nhân sự",
    "chinh sach nhan su",
    "quy trình thử việc",
    "lộ trình thử việc",
    "lo trinh thu viec",
    "đánh giá thử việc",
    "phỏng vấn ứng viên",
    "phong van ung vien",
    "bộ câu hỏi phỏng vấn",
    "bo cau hoi phong van",
    "onboarding",
    "bảo hiểm xã hội",
    "bhxh",
    "phòng nhân sự",
    "phong nhan su",
    "bộ phận hr",
    "bo phan hr",
    "chính sách hr",
    "nhân sự nội bộ",
)

_SALES_CUES: tuple[str, ...] = (
    "livestream",
    "từ cấm livestream",
    "kịch bản bán hàng",
    "shopee",
    "tiktok",
    "sfa",
    "oms",
    "b2b",
    "đội sales",
    "doi sales",
    "doanh số",
    "doanh so",
    "doanh thu",
    "chốt đơn",
    "chot don",
    "tỷ lệ hoàn",
    "ty le hoan",
    "hasaki",
    "guardian",
    "watsons",
    "watson",
    "sociolla",
    "beauty box",
    "khuyến mãi",
    "khuyen mai",
    "kpi bán hàng",
    "phí sàn",
    "phi san",
    "tồn kho",
    "ton kho",
    "cận date",
    "can date",
    "cận hạn",
    "can han",
    "fefo",
    "xả tồn",
    "xa ton",
    "xả hàng",
    "xa hang",
    "cháy hàng",
    "chay hang",
    "kho online",
    "flash sale",
    "sku",
    "sf-",
    "lc-",
    "lco-",
)

_CEO_STRATEGY_CUES: tuple[str, ...] = (
    "chiến lược",
    "chien luoc",
    "cạnh tranh",
    "canh tranh",
    "thị phần",
    "thi phan",
    "định vị",
    "dinh vi",
    "mở rộng",
    "mo rong",
    "phân bổ nguồn lực",
    "executive briefing",
    "ban giám đốc",
    "toàn công ty",
    "roadmap",
    "watsons",
    "watson",
    "hasaki",
    "guardian",
    "đối thủ",
    "doi thu",
    "diễn văn",
    "dien van",
    "year end party",
)

_FINANCE_PATTERNS = _compile_cue_patterns(_FINANCE_CUES)
_HR_PATTERNS = _compile_cue_patterns(_HR_CUES)
_SALES_PATTERNS = _compile_cue_patterns(_SALES_CUES)
_CEO_STRATEGY_PATTERNS = _compile_cue_patterns(_CEO_STRATEGY_CUES)
_NON_ROUTING_WRITING_PATTERNS = _compile_cue_patterns(_NON_ROUTING_WRITING_CUES)

_BOT_JURISDICTION_DESCRIPTIONS: dict[str, str] = {
    "prototype-1": (
        "Trợ lý Đa năng, Điều phối Vận hành & Ghi chú Pinote: viết/tạo Pinote & đặt lịch nhắc "
        "công việc cho toàn bộ thành viên, giải đáp câu hỏi tổng quát, tra cứu nhanh 360° tồn kho "
        "đa kho WMS/OMS/SFA, phiếu chuyển kho, đơn vị vận chuyển & vận đơn SFA ↔ WMS và chuyển tiếp đúng chuyên gia khi vào nghiệp vụ sâu."
    ),
    "prototype-2": (
        "Chuyên gia Tài chính, Kế toán & Ngân sách: doanh thu chuẩn kế toán, COGS, dòng tiền, "
        "công nợ, kế hoạch ngân sách & phiếu đề xuất chi phí (Office Finance)."
    ),
    "prototype-3": (
        "Chuyên gia Nhân sự, Hành chính, Văn hoá & Ghi chú Pinote: viết/tạo Pinote & lịch nhắc "
        "nhân sự/hành chính cho thành viên, quy mô nhân viên, cơ cấu phòng ban, chấm công, "
        "nghỉ phép, hợp đồng, tuyển dụng, nội quy & thực tập sinh."
    ),
    "prototype-4": (
        "Chuyên gia Kinh doanh, E-commerce, Livestream & Thực chiến Tồn kho: doanh số/đơn hàng SFA & OMS, "
        "chống cháy hàng KHO ONLINE, playbook xả tồn cận date FEFO, tồn khả dụng chốt đơn B2B & kịch bản bán hàng."
    ),
    "prototype-5": (
        "Trợ lý Toàn diện Cấp Cao Độc quyền cho CEO (All-in-One): trực tiếp giải quyết "
        "MỌI bài toán Ban Giám Đốc từ điều hành chuỗi cung ứng (WMS × OMS × SFA), vốn lưu động, "
        "tài chính/ngân sách, chiến lược đối thủ, nhân sự/văn hoá đến chỉ đạo 1 chạm, ma trận quyết định & xuất tài liệu."
    ),
}

_HANDOFF_REASONS: dict[str, str] = {
    "prototype-1": (
        "Việc ghi chú nhanh, tạo Pinote & điều phối công việc chung thuộc phụ trách của "
        "Prototype-1 — chuyển tiếp để tạo ghi chú và lịch nhắc gọn gàng cho bạn."
    ),
    "prototype-2": (
        "Phần Tài chính, Ngân sách, Giá vốn hoặc Chứng từ chi phí thuộc chuyên môn sâu của "
        "Prototype-2 — chuyển tiếp để soi chi tiết số liệu và rủi ro dòng tiền."
    ),
    "prototype-3": (
        "Phần Nhân sự, Cơ cấu phòng ban & Chính sách nội bộ thuộc thẩm quyền của Prototype-3 — "
        "chuyển tiếp để tra cứu và giải đáp chuẩn quy định nhân sự Picare."
    ),
    "prototype-4": (
        "Phần Kinh doanh B2B (SFA), Gian hàng E-commerce (OMS), Tồn kho & Livestream thuộc "
        "chuyên môn của Prototype-4 — chuyển tiếp để đi sâu số liệu bán hàng và tối ưu kênh."
    ),
    "prototype-5": (
        "Prototype-5 là Trợ lý Toàn diện & Quân sư Cấp Cao độc quyền của CEO — chuyển tiếp để "
        "xử lý trọn vẹn chiến lược, thị trường đối thủ và mọi mảng điều hành ngay tại một nơi."
    ),
}


def resolve_jurisdiction_guidance(
    bot: AiBot,
    *,
    effective_role: CanonicalRole | None = None,
    allowed_bot_ids: set[str] | None = None,
) -> str:
    """Explicit RBAC-aware squad jurisdiction contract injected into every Prototype's prompt."""
    if bot.id == "prototype-5":
        return (
            "THẨM QUYỀN TOÀN DIỆN CỦA PROTOTYPE-5 (CEO ALL-IN-ONE — BẮT BUỘC TUÂN THỦ):\n"
            "- Bạn là **Prototype-5**, trợ lý toàn năng & quân sư cấp cao độc quyền dành riêng "
            "cho CEO Picare Việt Nam.\n"
            "- Bạn trực tiếp xử lý TRỌN VẸN mọi yêu cầu của Sếp: phân tích thị trường & đối thủ "
            "(Watsons, Hasaki, Guardian...), doanh thu SFA/OMS, tài chính/ngân sách/COGS Office, "
            "tồn kho WMS, nhân sự/cơ cấu phòng ban, văn hoá nội bộ, ghi chú Pinote, **tự động lên lịch cuộc họp công ty (Picare Meetings)**, "
            "soạn diễn văn/thông điệp lãnh đạo và tạo tài liệu Word/PDF/Excel.\n"
            "- TUYỆT ĐỐI KHÔNG từ chối hay bảo Sếp phải chuyển sang Prototype-1..4 để hỏi việc "
            "của phòng ban khác; hãy giải quyết trọn vẹn ngay cho Sếp."
        )

    permitted = (
        allowed_bot_ids
        if allowed_bot_ids is not None
        else (
            get_allowed_bot_ids_for_role(effective_role)
            if effective_role is not None
            else set(_BOT_JURISDICTION_DESCRIPTIONS.keys())
        )
    )

    squad_lines = []
    for bot_id, desc in _BOT_JURISDICTION_DESCRIPTIONS.items():
        label = bot_id.replace("prototype-", "Prototype-")
        if bot_id in permitted:
            squad_lines.append(f"- **{label}** (vai trò hiện tại ĐƯỢC quyền chuyển tiếp): {desc}")
        else:
            audience = _BOT_ROLE_AUDIENCE_LABELS.get(bot_id, "bộ phận chuyên trách")
            squad_lines.append(
                f"- **{label}** (GIỚI HẠN PHÂN QUYỀN — chỉ mở cho {audience}): {desc}"
            )

    own_desc = _BOT_JURISDICTION_DESCRIPTIONS.get(bot.id, bot.specialty)
    return (
        "PHÂN ĐỊNH THẨM QUYỀN & PHÂN QUYỀN RBAC HỆ 5 PROTOTYPE PICARE (BẮT BUỘC TUÂN THỦ):\n"
        f"- Bạn đang là **{bot.display_name}** — {own_desc}\n"
        "- Cơ cấu 5 trợ lý chuyên trách (kèm quyền truy cập theo vai trò hiện tại):\n"
        + "\n".join(squad_lines)
        + "\n- Nguyên tắc ranh giới & phân quyền:\n"
        "  1) Chỉ khẳng định số liệu nội bộ trong đúng phạm vi quyền hạn của người hỏi.\n"
        "  2) Với các trợ lý được đánh dấu **ĐƯỢC quyền chuyển tiếp**, nếu câu hỏi giao thoa "
        "sang mảng đó thì gợi ý chuyển sang trợ lý tương ứng (hệ thống sẽ hiện thẻ chuyển tiếp).\n"
        "  3) Với các trợ lý bị đánh dấu **GIỚI HẠN PHÂN QUYỀN**, TUYỆT ĐỐI KHÔNG hứa hẹn "
        "'bấm thẻ chuyển tiếp bên dưới' vì tài khoản hiện tại không có quyền mở trợ lý đó; thay "
        "vào đó hãy giải đáp gọn kiến thức chung (nếu là công thức/khái niệm phổ thông) và nhắc "
        "nhẹ số liệu nội bộ chuyên sâu thuộc thẩm quyền bộ phận phụ trách (Prototype tương ứng).\n"
        "  4) Riêng tính năng **ghi chú cá nhân (Pinote)** được mở quyền cho CẢ 5 TRỢ LÝ — khi "
        "người dùng nhờ note/tạo Pinote, bạn trực tiếp hỗ trợ và hệ thống sẽ tự động lưu vào Pinote "
        "(KHÔNG từ chối quyền note). Riêng tính năng **tự động lên lịch cuộc họp công ty** là đặc "
        "quyền riêng của **Prototype-5 (CEO)**."
    )


def build_explicit_denied_directive(
    target_bot_id: str,
    *,
    effective_role: CanonicalRole,
) -> str:
    """System directive when a user explicitly asks to switch to an RBAC-restricted Prototype."""
    label = target_bot_id.replace("prototype-", "Prototype-")
    audience = _BOT_ROLE_AUDIENCE_LABELS.get(target_bot_id, "bộ phận được cấp quyền")
    return (
        f"LƯU Ý PHÂN QUYỀN CHUYỂN TRỢ LÝ (BẮT BUỘC THÔNG BÁO RÕ):\n"
        f"- Người dùng (vai trò `{effective_role}`) vừa yêu cầu chuyển sang **{label}**, "
        f"nhưng theo phân quyền RBAC của Picare, **{label}** chỉ mở cho {audience}.\n"
        f"- Hãy thông báo lịch sự, rõ ràng bằng tiếng Việt tự nhiên rằng tài khoản hiện tại chưa "
        f"được cấp quyền truy cập **{label}**, đồng thời KHÔNG tiết lộ dữ liệu mật của bộ phận "
        f"đó và sẵn sàng hỗ trợ các phần thuộc phạm vi quyền hiện tại."
    )


def detect_explicit_bot_mention(
    message: str,
    *,
    effective_role: CanonicalRole | None = None,
) -> str | None:
    """Detect explicit bot mentions including typos ('prototyp 5', 'proto 5', 'P5', 'quân sư')."""
    match = _EXPLICIT_BOT_RE.search(message or "")
    if match:
        digit = match.group(1) or match.group(2) or match.group(3)
        if digit:
            return f"prototype-{digit}"
    lowered = " ".join((message or "").strip().lower().split())
    if effective_role == "ceo" and any(alias in lowered for alias in _CEO_ALIAS_CUES):
        return "prototype-5"
    return None


_PINOTE_P3_EXTRA_CUES: tuple[str, ...] = (
    "nhân sự",
    "nhan su",
    "tuyển dụng",
    "tuyen dung",
    "ứng viên",
    "ung vien",
    "phỏng vấn",
    "phong van",
    "sinh nhật",
    "sinh nhat",
    "teambuilding",
    "văn hoá",
    "van hoa",
    "đào tạo",
    "dao tao",
    "thử việc",
    "thu viec",
    "hành chính",
    "hanh chinh",
    "lương thưởng",
    "luong thuong",
)


def _pick_pinote_owner_bot(
    message: str,
    *,
    current_bot_id: str,
    permitted: set[str],
) -> str | None:
    """Route member Pinote / note-taking tasks strictly to Prototype-1 (general) or Prototype-3 (HR/admin)."""
    if current_bot_id in {"prototype-1", "prototype-3"} and current_bot_id in permitted:
        return current_bot_id
    lowered = " ".join((message or "").strip().lower().split())
    wants_p3 = (
        _count_cue_hits(lowered, _HR_PATTERNS) > 0
        or any(cue in lowered for cue in _PINOTE_P3_EXTRA_CUES)
    )
    if wants_p3 and "prototype-3" in permitted:
        return "prototype-3"
    if "prototype-1" in permitted:
        return "prototype-1"
    if "prototype-3" in permitted:
        return "prototype-3"
    return None


def _is_non_routing_writing_or_formula(message: str) -> bool:
    lowered = " ".join((message or "").strip().lower().split())
    return any(pat.search(lowered) for pat in _NON_ROUTING_WRITING_PATTERNS)


def score_domain_signals(
    *,
    effective_role: CanonicalRole,
    message: str,
    response_mode: str,
    entity_systems: set[str] | None = None,
) -> dict[str, int]:
    lowered = " ".join(message.strip().lower().split())
    systems = entity_systems or set()
    return {
        "prototype-2": _count_cue_hits(lowered, _FINANCE_PATTERNS)
        + (2 if "OFFICE" in systems else 0),
        "prototype-3": _count_cue_hits(lowered, _HR_PATTERNS),
        "prototype-4": _count_cue_hits(lowered, _SALES_PATTERNS)
        + (1 if ("SFA" in systems or "OMS" in systems) else 0),
        "prototype-5": (
            _count_cue_hits(lowered, _CEO_STRATEGY_PATTERNS)
            + (2 if response_mode == "deep_strategy" else 0)
            if effective_role == "ceo"
            else 0
        ),
    }


def pick_auto_route_bot_id(
    *,
    current_bot_id: str,
    effective_role: CanonicalRole,
    message: str,
    response_mode: str,
    decision: TurnDecisionResult | None = None,
    allowed_bot_ids: set[str] | None = None,
    prior_history: list[Any] | None = None,
) -> tuple[str | None, str | None]:
    """
    RBAC-strict, high-precision automatic Prototype routing:
    1) Explicit user mention ('prototyp 5', 'Hỏi Prototype 3', 'P2'):
       - If permitted by RBAC -> switch immediately ('explicit_mention').
       - If FORBIDDEN by RBAC -> block & return (None, 'explicit_denied:<target>').
    2) CEO Omnipotent Prototype-5 rule (effective_role == 'ceo'):
       - If CEO is ALREADY on prototype-5 -> NEVER switch away unless CEO explicitly named P1..P4.
       - If CEO is on prototype-1 -> route ALL substantive requests straight to prototype-5!
       - If CEO is on prototype-2..4 -> route to prototype-5 whenever out-of-domain, strategic,
         or recommended by Decision 1; NEVER hijack CEO to prototype-3!
    3) Non-CEO high-precision RBAC dispatch:
       - ONLY consider bots inside `allowed_bot_ids` (never route to unauthorized specialists).
       - NEVER hijack creative writing, proofreading, general formulas, or greetings to P3.
       - When Gemini Decision 1 is active: RESPECT `keep_current` (never override with weak cues);
         switch only on high confidence (>=0.86, or >=0.78 + strong cue agreement) & zero overlap.
       - When Decision 1 is offline: require >=2 distinct strong specialist cues & zero overlap.
    """
    if response_mode in {"greeting", "self_intro", "empathy_chat"}:
        return None, None

    permitted = (
        set(allowed_bot_ids)
        if allowed_bot_ids is not None
        else get_allowed_bot_ids_for_role(effective_role)
    )

    # 1. Explicit bot mention with strict RBAC check
    explicit = detect_explicit_bot_mention(message, effective_role=effective_role)
    if explicit:
        if explicit not in permitted:
            return None, f"explicit_denied:{explicit}"
        if explicit != current_bot_id:
            return explicit, "explicit_mention"
        return None, None

    # 1B. Exclusive Prototype-5 (CEO) Company Meeting Scheduling:
    # Distinguish company meeting creation from personal Pinote (multi-turn aware)!
    meeting_intent = detect_meeting_schedule_intent(message, prior_history=prior_history)
    if meeting_intent.wants_schedule:
        if effective_role == "ceo" and "prototype-5" in permitted:
            if current_bot_id == "prototype-5":
                return None, None
            return "prototype-5", "ceo_meeting_scheduler_p5"
        # Non-CEO cannot auto-schedule company meetings; stay on current bot to explain politely
        return None, None

    # 1C. Personal Pinote / note-taking: ALL 5 bots have full permission to write & save notes!
    # Keep the user on whichever Prototype they are currently talking to (never hijack away).
    pinote_intent = detect_pinote_intent(message)
    if pinote_intent.has_any:
        return None, None

    # 1D. Picare Office Mobile App Guide / Screen Navigation: ALL 5 bots are trained equally!
    if detect_mobile_app_guide_intent(message):
        return None, None

    # 2. CEO Omnipotent Prototype-5 rule — CEO NEVER gets hijacked to P3 (or P2/P4)!
    if effective_role == "ceo":
        if current_bot_id == "prototype-5":
            return None, None
        if "prototype-5" not in permitted:
            return None, None

        scores = score_domain_signals(
            effective_role=effective_role,
            message=message,
            response_mode=response_mode,
        )
        own_score = scores.get(current_bot_id, 0)

        # From generalist P1, route every substantive CEO request directly to omnipotent P5
        if current_bot_id == "prototype-1":
            return "prototype-5", "ceo_omnipotent_p5"

        if (
            decision is not None
            and decision.used_decision_api
            and decision.target_bot == "prototype-5"
            and decision.target_bot_confidence >= 0.60
            and own_score == 0
        ):
            return "prototype-5", "decision_router_ceo_p5"

        if scores.get("prototype-5", 0) >= 1 and own_score == 0:
            return "prototype-5", "ceo_omnipotent_p5"

        if own_score == 0:
            # CEO is on a narrow specialist (P2/P3/P4) asking outside its narrow domain -> P5!
            return "prototype-5", "ceo_omnipotent_p5"

        # CEO explicitly stayed on P2/P3/P4 and asked strictly inside that bot's own domain
        return None, None

    # 3. Non-CEO Guardrails: NEVER auto-switch away on creative writing, spelling fixes, or formulas
    if _is_non_routing_writing_or_formula(message):
        return None, None
    if decision is not None and decision.used_decision_api and decision.is_creative_writing:
        return None, None

    scores = score_domain_signals(
        effective_role=effective_role,
        message=message,
        response_mode=response_mode,
    )
    own_score = scores.get(current_bot_id, 0)

    # Cross-domain overlap with current specialist -> keep current bot & show RBAC Handoff Card
    if current_bot_id != "prototype-1" and own_score > 0:
        return None, None

    allowed_specialists = {
        bid for bid in ("prototype-2", "prototype-3", "prototype-4") if bid in permitted
    }

    # 3A. Gemini Decision 1 active -> authoritative router (do NOT let weak cues hijack!)
    if decision is not None and decision.used_decision_api:
        if decision.turn_intent in {"greeting_or_intro", "creative_writing"}:
            return None, None
        target = decision.target_bot
        if target in allowed_specialists and target != current_bot_id and own_score == 0:
            competing = [
                sc
                for bid, sc in scores.items()
                if bid in allowed_specialists and bid != target and sc > 0
            ]
            if not competing:
                strong_agreement = scores.get(target, 0) >= 1
                if decision.target_bot_confidence >= 0.86 or (
                    decision.target_bot_confidence >= 0.78 and strong_agreement
                ):
                    return target, "decision_router_dispatch"
        return None, None

    # 3B. Offline / deterministic fallback (only when Decision 1 API did not run):
    # Require >= 2 distinct strong specialist cues so casual words NEVER hijack to P3!
    specialist_hits = [
        (bid, sc)
        for bid, sc in scores.items()
        if bid in allowed_specialists and bid != current_bot_id and sc > 0
    ]
    if len(specialist_hits) == 1:
        target_id, sc = specialist_hits[0]
        if sc >= 2:
            return target_id, "auto_specialist_dispatch"

    return None, None


def pick_handoff_target_bot_id(
    *,
    current_bot_id: str,
    effective_role: CanonicalRole,
    message: str,
    response_mode: str,
    entity_systems: set[str] | None = None,
    assistant_reply: str = "",
    allowed_bot_ids: set[str] | None = None,
) -> str | None:
    """
    Choose the best RBAC-permitted specialist bot for a clickable Handoff Switch Card:
    - Prototype-5 (CEO All-in-One) NEVER hands off to P1..P4.
    - Strictly filters candidates by `allowed_bot_ids` so unauthorized bots NEVER appear.
    - Safety net: if assistant reply explicitly recommends an authorized Prototype, emit the card.
    """
    if response_mode in {"greeting", "self_intro"}:
        return None
    if current_bot_id == "prototype-5":
        return None

    permitted = (
        set(allowed_bot_ids)
        if allowed_bot_ids is not None
        else get_allowed_bot_ids_for_role(effective_role)
    )

    # Never emit spurious specialist handoff cards on Pinote turns (all 5 bots own Pinote!)
    if detect_pinote_intent(message).has_any:
        return None

    # Company meeting scheduling: CEO hands off to P5 if somehow not auto-routed; non-CEO gets no P5 card
    if detect_meeting_schedule_intent(message).wants_schedule:
        if effective_role == "ceo" and current_bot_id != "prototype-5" and "prototype-5" in permitted:
            return "prototype-5"
        return None

    # Never emit spurious HR/specialist handoff cards on non-CEO writing/editing/formula turns
    if effective_role != "ceo" and _is_non_routing_writing_or_formula(message):
        return None

    scores = score_domain_signals(
        effective_role=effective_role,
        message=message,
        response_mode=response_mode,
        entity_systems=entity_systems,
    )
    scores.pop(current_bot_id, None)

    priority_order = (
        ("prototype-5", "prototype-2", "prototype-3", "prototype-4")
        if effective_role == "ceo"
        else ("prototype-2", "prototype-3", "prototype-4")
    )
    best_bot: str | None = None
    best_score = 0
    for bot_id in priority_order:
        if bot_id not in permitted:
            continue
        sc = scores.get(bot_id, 0)
        if sc >= 1 and sc > best_score:
            best_score = sc
            best_bot = bot_id

    if best_bot is not None:
        return best_bot

    # Safety net: if assistant reply explicitly suggested switching to an AUTHORIZED Prototype
    if assistant_reply:
        reply_mentioned = detect_explicit_bot_mention(
            assistant_reply, effective_role=effective_role
        )
        if reply_mentioned and reply_mentioned != current_bot_id and reply_mentioned in permitted:
            return reply_mentioned

    return None


async def build_bot_handoff_card(
    db: AsyncSession,
    *,
    current_bot: AiBot,
    effective_role: CanonicalRole,
    user_message: str,
    assistant_reply: str,
    response_mode: str,
    entity_systems: set[str] | None = None,
    allowed_bot_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Build RBAC-verified Bot Handoff Card payload carrying condensed context."""
    if response_mode == "empathy_chat":
        return None
    target_bot_id = pick_handoff_target_bot_id(
        current_bot_id=current_bot.id,
        effective_role=effective_role,
        message=user_message,
        response_mode=response_mode,
        entity_systems=entity_systems,
        assistant_reply=assistant_reply,
        allowed_bot_ids=allowed_bot_ids,
    )
    if target_bot_id is None:
        return None

    target_bot = (
        await db.execute(
            select(AiBot).where(AiBot.id == target_bot_id, AiBot.is_active.is_(True))
        )
    ).scalar_one_or_none()
    if target_bot is None:
        return None

    # Double-check live DB RBAC enforcement: never leak restricted bots to unauthorized roles
    if effective_role not in (target_bot.allowed_roles or []):
        return None

    clean_reply_excerpt = " ".join(assistant_reply.strip().split())
    if len(clean_reply_excerpt) > 260:
        clean_reply_excerpt = clean_reply_excerpt[:257].rstrip() + "..."

    theme_color = str((target_bot.avatar_pack_meta or {}).get("themeColor") or "#4B7BF5")
    reason = _HANDOFF_REASONS.get(
        target_bot.id,
        f"{target_bot.display_name} chuyên trách mảng {target_bot.specialty} để hỗ trợ sâu hơn.",
    )
    handoff_prompt = (
        f"[Chuyển tiếp từ {current_bot.display_name}]\n"
        f"- Câu hỏi trước đó: {user_message.strip()}\n"
        f"- Tóm tắt đã trao đổi: {clean_reply_excerpt}\n\n"
        "Hãy tiếp tục phân tích chuyên sâu và giải quyết tiếp yêu cầu trên "
        "theo đúng chuyên môn của bạn."
    )

    return {
        "kind": "handoff",
        "source_bot_id": current_bot.id,
        "source_display_name": current_bot.display_name,
        "target_bot_id": target_bot.id,
        "target_display_name": target_bot.display_name,
        "target_specialty": target_bot.specialty,
        "target_theme_color": theme_color,
        "reason": reason,
        "context_summary": clean_reply_excerpt,
        "handoff_prompt": handoff_prompt,
        "cta_label": f"Hỏi tiếp với {target_bot.display_name} (kèm ngữ cảnh)",
    }
