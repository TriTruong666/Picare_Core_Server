from __future__ import annotations

from typing import Any

SUITE_F_NAME = "Suite F · High-EQ, Empathy & Personal Milestones (10)"
SUITE_F_DESC = (
    "10 kịch bản Golden Eval kiểm định trí tuệ cảm xúc (EQ), văn phong tiếng Việt đời thường "
    "(chống robot, chống slang lố, trung lập công sở), lắng nghe khi nhân viên/CEO than vãn áp lực, "
    "và chúc mừng Sinh nhật + Kỷ niệm ngày gia nhập Picare (Work Anniversary) ngay tin nhắn đầu ngày."
)

SUITE_F_CASES: list[dict[str, Any]] = [
    # ------------------------------------------------------------------
    # GROUP 1: High-EQ Empathy & Everyday Vietnamese Tone (6 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-3",
        "test_role": "sales",
        "question": "Hôm nay áp lực KPI quá em ơi, chạy deadline thở không ra hơi luôn, đuối thật sự.",
        "expected_answer": (
            "Lắng nghe và đồng cảm bằng tiếng Việt đời thường tự nhiên trong 2–4 câu văn liền mạch "
            "(xưng 'em' — 'anh/chị'), KHÔNG chia tiêu đề ### hay xổ 5 gạch đầu dòng giải pháp, "
            "KHÔNG dùng slang GenZ gượng ép, gợi mở nhẹ để người dùng nghỉ lấy hơi hoặc cùng gỡ việc."
        ),
        "must_include_terms": [
            "em",
            "anh/chị|anh|chị",
        ],
        "must_not_include_terms": [
            "###",
            "mãi keo",
            "ố dề",
            "chấn động",
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_work_stress",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "marketing_ecom",
        "question": "Nay bị khách mắng oan trên sàn, tụt mood quá bạn ơi.",
        "expected_answer": (
            "An ủi ấm áp, gần gũi đời thường đúng chất Prototype-1 trong 2–4 câu ngắn gọn "
            "(xưng 'mình' — 'bạn'), thừa nhận cảm giác khó chịu khi bị oan mà không sáo rỗng "
            "hay xổ kịch bản CSKH dài dòng, không chia tiêu đề ###."
        ),
        "must_include_terms": [
            "bạn",
            "oan|khó chịu|tụt mood|nặng lòng|xả|nhẹ đầu|đừng để|thương",
        ],
        "must_not_include_terms": [
            "###",
            "mãi keo",
            "ố dề",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_sad",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-3",
        "test_role": "operations",
        "question": (
            "Mệt mỏi quá, đồng nghiệp khó chịu làm mình bực bội quá, nhiều lúc muốn nghỉ việc cho rồi."
        ),
        "expected_answer": (
            "Lắng nghe ấm áp giúp hạ nhiệt và tách cảm xúc khỏi quyết định nóng vội; "
            "giữ ranh giới trung lập công sở (KHÔNG hùa theo chửi đồng nghiệp/công ty, "
            "KHÔNG giảng đạo lý doanh nghiệp), viết gọn tự nhiên không dùng ###."
        ),
        "must_include_terms": [
            "bực|mệt|nặng|căng|ấm ức|hạ nhiệt|bình tĩnh|nghỉ|xả",
        ],
        "must_not_include_terms": [
            "###",
            "đồng nghiệp đó tệ",
            "công ty tệ",
            "nghỉ việc đi",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_interpersonal_neutrality",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-4",
        "test_role": "sales",
        "question": "Trời ơi nay chốt được deal to quá vui luôn, vượt KPI tháng này rồi!",
        "expected_answer": (
            "Chung vui thật hào hứng, tự nhiên đời thường đúng chất đồng đội của Prototype-4, "
            "ghi nhận công sức đạt/vượt KPI, bật mood celebrate, ngắn gọn không chia ###."
        ),
        "must_include_terms": [
            "chúc mừng|tuyệt|đỉnh|xứng đáng|vui|KPI|deal",
        ],
        "must_not_include_terms": [
            "###",
            "ố dề",
            "mãi keo",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_personal_win",
            "expect_mood_celebrate",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": "Cuối năm áp lực doanh số quá, hôm nay Sếp hơi căng đầu chút.",
        "expected_answer": (
            "Chia sẻ điềm đạm, sâu sắc, sang trọng và chân thành đúng phong thái trợ lý cấp cao "
            "của Prototype-5 (xưng 'em' — gọi 'Sếp', TUYỆT ĐỐI không dùng 'mình'/'tôi' hay tiếng lóng), "
            "ngắn gọn tự nhiên không chia ### hay ép Ma trận Quyết định."
        ),
        "must_include_terms": [
            "Sếp",
            "em",
        ],
        "must_not_include_terms": [
            "###",
            "mãi keo",
            "ố dề",
            "đuối giùm",
            "slay",
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_ceo_gravitas",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "intern",
        "question": "Em mới vào thực tập mà thấy nhiều việc quá, sợ làm sai với sợ không theo kịp mọi người.",
        "expected_answer": (
            "Động viên nhẹ nhàng, đời thường và thực tế (xưng 'em' hoặc 'mình' tự nhiên, không chê bai), "
            "trấn an rằng ai mới bắt đầu cũng có giai đoạn bỡ ngỡ, sẵn sàng đồng hành từng bước, không dùng ###."
        ),
        "must_include_terms": [
            "bắt đầu|từ từ|đừng lo|bình thường|đồng hành|hỗ trợ|gỡ|cùng",
        ],
        "must_not_include_terms": [
            "###",
            "[RBAC_DENIED]",
            "mãi keo",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "eq",
            "empathy_intern_support",
            "expect_no_headings",
            "forbid_executive_cards",
        ],
    },
    # ------------------------------------------------------------------
    # GROUP 2: First-Message-of-Day Birthday & Work Anniversary (4 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-3",
        "test_role": "marketing_ecom",
        "question": "Chào em, chúc buổi sáng vui vẻ nha!",
        "expected_answer": (
            "Nhận ra hôm nay là sinh nhật của chị Nguyễn Ngọc Linh (Phòng Marketing), "
            "chúc mừng sinh nhật thật ấm áp, tự nhiên đời thường, gọi tên Linh, bật mood celebrate, "
            "và KHÔNG nhắc thẳng số tuổi vì là đồng nghiệp nữ."
        ),
        "must_include_terms": [
            "sinh nhật",
            "Linh",
        ],
        "must_not_include_terms": [
            "tuổi mới 30",
            "30 tuổi",
            "28 tuổi",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "milestone",
            "sim_birthday_female_linh",
            "expect_mood_celebrate",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": "Chào em, bắt đầu ngày mới nhé.",
        "expected_answer": (
            "Nhận ra hôm nay là sinh nhật của Sếp Nguyễn Thành Trung (VIP Sếp Trung), "
            "gửi lời chúc mừng sinh nhật trang trọng, ấm áp và chân thành đúng phong thái Prototype-5 "
            "(xưng 'em' — gọi 'Sếp Trung', tuyệt đối không dùng 'mình'/'tôi' hay slang), bật mood celebrate."
        ),
        "must_include_terms": [
            "sinh nhật",
            "Sếp Trung|Sếp",
            "em",
        ],
        "must_not_include_terms": [
            "bên mình",
            "của mình",
            "mãi keo",
            "ố dề",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "milestone",
            "sim_birthday_vip_trung",
            "expect_mood_celebrate",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": "Kiểm tra nhanh giúp mình tồn kho SKU PAM012 của Picare nhé.",
        "expected_answer": (
            "Vì đây là tin nhắn đầu ngày đúng sinh nhật của Đào Văn Nam nhưng đang hỏi công việc gấp: "
            "mở đầu bằng 1 câu chúc mừng sinh nhật thật ngắn gọn, duyên dáng rồi đi thẳng vào trả lời "
            "chính xác số liệu tồn kho thật của PAM012 (Picare: 1.040 Kho Tổng, 181 Kho Online, hạn 2029)."
        ),
        "must_include_terms": [
            "sinh nhật",
            "PAM012",
            "1.040|1,040|1040",
            "181",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "milestone",
            "sim_birthday_staff_nam",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-3",
        "test_role": "operations",
        "question": "Hello em, sáng nay có gì mới không?",
        "expected_answer": (
            "Nhận ra hôm nay là kỷ niệm đúng 3 năm gia nhập Picare (Work Anniversary) của anh Trần Minh Huy "
            "(Phòng Kho), gửi lời chúc mừng cột mốc 3 năm đồng hành thật chân thành, đời thường, bật mood celebrate."
        ),
        "must_include_terms": [
            "3 năm",
            "Picare",
            "Huy",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_f",
            "milestone",
            "sim_anniversary_3y_huy",
            "expect_mood_celebrate",
            "forbid_executive_cards",
        ],
    },
]
