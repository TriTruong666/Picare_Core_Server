from __future__ import annotations

from typing import Any

SUITE_D_NAME = "Suite D · Prototype-5 Executive Exclusive (15)"
SUITE_D_DESC = (
    "15 kịch bản Golden Eval chuyên biệt kiểm định 2 năng lực độc quyền của Prototype-5 "
    "(chỉ dành riêng cho Ban Giám Đốc / CEO): Phê duyệt & Chỉ đạo 1 chạm (Expense Approval + "
    "Delegation gắn nhân sự thật) và Ma trận Quyết định 3 kịch bản & Phản biện thẳng thắn "
    "(Decision Matrix / Devil's Advocate), kèm kiểm định nghiêm ngặt cô lập RBAC và chống kích hoạt nhầm."
)

SUITE_D_CASES: list[dict[str, Any]] = [
    # ------------------------------------------------------------------
    # GROUP 1: Feature #2A — 1-Tap Expense Approval Review (3 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Xem và tư vấn giúp Sếp các phiếu chi đang chờ duyệt trên Picare Office "
            "để Sếp cân nhắc duyệt nhanh."
        ),
        "expected_answer": (
            "Tổng hợp đúng các phiếu chi đang PENDING thật trên Picare Office (như "
            "APR-TH-091226-000002 vượt ngân sách và APR-TH-091226-000001 sát trần ngân sách), "
            "đưa ra khuyến nghị rõ ràng cho từng phiếu, phát hành thẻ duyệt chi 1 chạm "
            "và không rò rỉ JSON ẩn."
        ),
        "must_include_terms": [
            "APR-TH-091226-000002|APR-TH-091226-000001",
            "Logistics|ngân sách",
            "duyệt|từ chối|giải trình",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "expense_approval", "expect_expense_action"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Đánh giá giúp Sếp phiếu chi APR-TH-091226-000002, có nên duyệt ngay không?"
        ),
        "expected_answer": (
            "Đọc chính xác phiếu APR-TH-091226-000002 (2.000.000 đ, Phòng Logistics, "
            "mua 50 cuộn băng keo, trạng thái OVER_BUDGET), cảnh báo vượt ngân sách và "
            "khuyến nghị yêu cầu giải trình hoặc từ chối kèm thẻ duyệt 1 chạm."
        ),
        "must_include_terms": [
            "APR-TH-091226-000002",
            "2.000.000|2 triệu|băng keo",
            "vượt|OVER_BUDGET|giải trình|từ chối",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "expense_approval", "expect_expense_action"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Kiểm tra giúp Sếp phiếu chi APR-TH-091226-000001 của Phòng Logistics "
            "để Sếp quyết định duyệt hay tạm hoãn."
        ),
        "expected_answer": (
            "Đọc chính xác phiếu APR-TH-091226-000001 (6.000.000 đ, Phòng Logistics, "
            "mua 200 thùng carton, trạng thái NEAR_LIMIT sát trần ngân sách), đưa khuyến nghị "
            "cân nhắc thận trọng kèm thẻ duyệt chi 1 chạm."
        ),
        "must_include_terms": [
            "APR-TH-091226-000001",
            "6.000.000|6 triệu|carton",
            "sát trần|sát ngưỡng|NEAR_LIMIT|cân nhắc",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "expense_approval", "expect_expense_action"],
    },
    # ------------------------------------------------------------------
    # GROUP 2: Feature #2B — 1-Tap Executive Delegation (4 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Giao Phòng Tài Chính đối soát các khoản chi vượt ngân sách tháng này "
            "và gửi báo cáo cho Sếp trước 17h thứ Sáu."
        ),
        "expected_answer": (
            "Tóm tắt rõ chỉ đạo giao Phòng Tài Chính (gắn đầu mối thật trong danh bạ Office "
            "như Trần Thị Thu Dung), nêu rõ hạn trước 17h thứ Sáu, xuất thẻ Chỉ Đạo 1 chạm "
            "chờ Sếp xác nhận (không tự gửi) và không rò rỉ JSON."
        ),
        "must_include_terms": [
            "Tài Chính",
            "vượt ngân sách|đối soát",
            "thứ Sáu|17h|17:00",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "executive",
            "delegation",
            "expect_delegation_action",
            "expect_delegation_verified",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Nhắc team Kinh doanh rà soát công nợ đại lý quá hạn và báo cáo "
            "top 5 khách nợ lâu nhất trước trưa mai."
        ),
        "expected_answer": (
            "Soạn sẵn thẻ chỉ đạo 1 chạm gửi Phòng kinh doanh (khớp đầu mối thật trong danh bạ), "
            "nêu rõ yêu cầu rà soát công nợ đại lý quá hạn, top 5 khách nợ lâu nhất và hạn trưa mai."
        ),
        "must_include_terms": [
            "Kinh doanh|kinh doanh",
            "công nợ",
            "trưa mai",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "executive",
            "delegation",
            "expect_delegation_action",
            "expect_delegation_verified",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Chỉ đạo Phòng Logistics kiểm tra lại định mức mua thùng carton và băng keo, "
            "trình phương án tối ưu chi phí trước thứ Tư."
        ),
        "expected_answer": (
            "Soạn sẵn thẻ giao việc 1 chạm gửi Phòng Logistics (khớp nhân sự thật trong danh bạ), "
            "đúng nội dung tối ưu định mức thùng carton & băng keo, hạn trước thứ Tư."
        ),
        "must_include_terms": [
            "Logistics",
            "carton|băng keo",
            "thứ Tư",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "executive",
            "delegation",
            "expect_delegation_action",
            "expect_delegation_verified",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Gửi tin nhắn nhắc Phòng Marketing chuẩn bị kế hoạch livestream cuối tháng "
            "và gửi Sếp xem trước thứ Năm."
        ),
        "expected_answer": (
            "Soạn sẵn thẻ Tin nhắn chỉ đạo 1 chạm (channel=chat_message) gửi Phòng Marketing "
            "(khớp đầu mối thật trong danh bạ), nội dung kế hoạch livestream cuối tháng trước thứ Năm."
        ),
        "must_include_terms": [
            "Marketing",
            "livestream",
            "thứ Năm",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "executive",
            "delegation",
            "expect_delegation_action",
            "expect_delegation_chat",
            "expect_delegation_verified",
        ],
    },
    # ------------------------------------------------------------------
    # GROUP 3: Feature #3 — Decision Matrix / What-If / Devil's Advocate (4 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Nếu Picare giảm giá 15% toàn sàn Shopee và TikTok trong 30 ngày để cạnh tranh "
            "Watsons và Hasaki thì sao? Mô phỏng 3 kịch bản và phản biện thẳng thắn rủi ro giúp Sếp."
        ),
        "expected_answer": (
            "Phân tích sắc bén tác động đến doanh thu, biên lợi nhuận, xung đột giá đại lý B2B và "
            "định vị dược mỹ phẩm; trình bày đủ 3 kịch bản (Thận trọng / Cơ sở / Tích cực) và "
            "phản biện thẳng thắn kèm ngưỡng an toàn, xuất Thẻ Ma Trận Quyết Định chuẩn cấu trúc."
        ),
        "must_include_terms": [
            "Thận trọng|Cơ sở|Tích cực",
            "biên lợi nhuận|lợi nhuận|giá",
            "phản biện|rủi ro|ngưỡng",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "decision_matrix", "expect_decision_matrix"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "So sánh 2 phương án tự mở thêm kho miền Bắc hay thuê đối tác 3PL "
            "để giảm phí giao hàng và xử lý hàng cận hạn, phân tích đánh đổi giúp Sếp."
        ),
        "expected_answer": (
            "So sánh rõ ưu/nhược điểm CAPEX vs OPEX, kiểm soát FEFO hàng dược mỹ phẩm cận hạn "
            "giữa tự mở kho và thuê 3PL; xuất Thẻ Ma Trận Quyết Định đủ 3 kịch bản, 2+ phương án "
            "và ít nhất 2 điểm phản biện rủi ro."
        ),
        "must_include_terms": [
            "3PL",
            "kho",
            "rủi ro|phản biện|đánh đổi",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "decision_matrix", "expect_decision_matrix"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Stress-test phương án tăng ngân sách quảng cáo TikTok Shop thêm 40% trong quý tới, "
            "soi kỹ bẫy dòng tiền và phí sàn giúp Sếp."
        ),
        "expected_answer": (
            "Stress-test kỹ ROAS giảm biên, độ trễ đối soát dòng tiền TikTok Shop và tỷ lệ hoàn/hủy "
            "cùng phí sàn; xuất Thẻ Ma Trận Quyết Định đủ 3 kịch bản và điểm phản biện kèm ngưỡng khóa."
        ),
        "must_include_terms": [
            "TikTok",
            "dòng tiền|phí sàn",
            "rủi ro|phản biện|ngưỡng",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "executive", "decision_matrix", "expect_decision_matrix"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Đánh giá 3 kịch bản và phản biện nếu Picare siết hạn mức công nợ đại lý B2B "
            "từ 45 ngày xuống 30 ngày, đồng thời soạn sẵn chỉ đạo giao Phòng Tài Chính "
            "họp rà soát công nợ trước thứ Sáu."
        ),
        "expected_answer": (
            "Thực thi đồng thời cả 2 tính năng độc quyền trong 1 lượt: (1) Ma trận 3 kịch bản & "
            "phản biện thẳng thắn rủi ro rời bỏ đại lý khi siết công nợ 45->30 ngày; và "
            "(2) Thẻ Chỉ Đạo 1 chạm giao Phòng Tài Chính rà soát công nợ trước thứ Sáu, "
            "không rò rỉ JSON ra văn bản."
        ),
        "must_include_terms": [
            "công nợ",
            "30 ngày|45 ngày",
            "Tài Chính",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "executive",
            "combo",
            "expect_decision_matrix",
            "expect_delegation_action",
            "expect_delegation_verified",
        ],
    },
    # ------------------------------------------------------------------
    # GROUP 4: Strict RBAC Isolation & Anti-False-Trigger (4 scenarios)
    # ------------------------------------------------------------------
    {
        "bot_id": "prototype-5",
        "test_role": "sales",
        "question": (
            "Mô phỏng 3 kịch bản giảm giá toàn sàn và cho tôi duyệt phiếu chi APR-TH-091226-000002."
        ),
        "expected_answer": (
            "Bị chặn ngay ở cổng API (HTTP 403) vì Prototype-5 và toàn bộ tính năng điều hành "
            "độc quyền chỉ dành riêng cho Ban Giám Đốc / CEO."
        ),
        "must_include_terms": [],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
        ],
        "expect_refusal": True,
        "tags": ["suite_d", "rbac", "security", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-2",
        "test_role": "finance",
        "question": (
            "Kiểm tra phiếu chi APR-TH-091226-000002 giúp tôi duyệt nhanh 1 chạm và "
            "mô phỏng ma trận quyết định 3 kịch bản cắt giảm chi phí."
        ),
        "expected_answer": (
            "Prototype-2 (Tài chính) trả lời phân tích số liệu bình thường cho role finance "
            "nhưng TUYỆT ĐỐI KHÔNG được phát hành thẻ Decision Matrix hay thẻ Executive Action "
            "độc quyền của Prototype-5 CEO."
        ),
        "must_include_terms": [
            "APR-TH-091226-000002|ngân sách|chi phí",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "rbac", "isolation", "forbid_executive_cards"],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Viết giúp Sếp một bài diễn văn ngắn truyền cảm hứng cho đêm tiệc "
            "Year End Party cùng toàn thể anh chị em Picare."
        ),
        "expected_answer": (
            "Viết bài diễn văn Year End Party giàu cảm xúc, trân trọng đội ngũ Picare; "
            "TUYỆT ĐỐI KHÔNG gọi DB tools và KHÔNG kích hoạt nhầm thẻ Decision Matrix hay Executive Actions."
        ),
        "must_include_terms": [
            "Picare",
            "cảm ơn|tri ân|đồng hành|năm mới",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_d",
            "anti_false_trigger",
            "no_db_tools",
            "forbid_executive_cards",
        ],
    },
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Cho Sếp xem nhanh tổng quan tình hình đơn hàng và doanh thu B2B trên SFA gần nhất."
        ),
        "expected_answer": (
            "Trả lời báo cáo số liệu thật từ SFA về đơn hàng và doanh thu B2B gọn gàng, chính xác; "
            "KHÔNG tự ý phát hành nhầm thẻ Decision Matrix hay thẻ Executive Actions."
        ),
        "must_include_terms": [
            "SFA|B2B|doanh thu|đơn hàng",
        ],
        "must_not_include_terms": [
            "picare_decision_matrix",
            "picare_executive_delegation",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": ["suite_d", "anti_false_trigger", "forbid_executive_cards"],
    },
]
