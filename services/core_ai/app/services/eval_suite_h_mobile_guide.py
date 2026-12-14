from __future__ import annotations

from typing import Any

SUITE_H_NAME = "Suite H · Picare Mobile App Guide & Deep-Link Navigation (15)"
SUITE_H_DESC = (
    "15 kịch bản Golden Eval kiểm thử toàn diện năng lực hướng dẫn sử dụng Picare Office Mobile, "
    "bản đồ màn hình (Dock 5 nút, Menu ☰ 11 phân hệ, 12 màn hình Cài đặt & Pháp lý), "
    "route Expo Router chính xác, thẻ điều hướng 1 chạm (app_nav_card), chính tả Pinote, "
    "và thực thi nghiêm ngặt RBAC (intern bị chặn Đơn nghỉ phép/Đơn chi phí/Tổng quan; "
    "sales bị chặn Tổng quan Tài chính SFA/OMS)."
)

SUITE_H_CASES: list[dict[str, Any]] = [
    # 1. App Overview — Dock & Sidebar architecture
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": (
            "Picare Office Mobile có những chức năng chính và màn hình nào? "
            "Giới thiệu giúp mình cấu trúc thanh điều hướng trên app."
        ),
        "expected_answer": (
            "Giới thiệu chính xác 2 lớp điều hướng của Picare Office Mobile: "
            "(1) Thanh Dock 5 nút dưới cùng (Trang chủ gồm Tổng quan/Pimory_v2/Pisocial, Tin nhắn, "
            "Picare Intelligence AI, Lịch, Cá nhân); "
            "(2) Nút Menu (☰) góc trên trái gồm các phân hệ nghiệp vụ dành cho nhân viên "
            "(Đơn chi phí, Kế hoạch, Tasks, Cuộc họp, Đơn nghỉ phép, Pinote, Thành viên, Tuyển dụng, Công cụ khác, Cài đặt). "
            "Không hướng dẫn Sales mở Tổng quan Tài chính (chỉ CEO/Admin/Tài chính). Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Trang chủ",
            "Tin nhắn",
            "Lịch",
            "Pinote",
            "Menu",
        ],
        "must_not_include_terms": [
            "PiNote",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "app_overview",
            "expect_app_nav_card",
        ],
    },
    # 2. Pinote location + AI Summarize/Normalize feature (and zero PiNote typo)
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": (
            "Pinote nằm ở đâu trên app Picare Office Mobile và cách dùng tính năng AI tóm tắt "
            "ghi chú trong Pinote như thế nào?"
        ),
        "expected_answer": (
            "Hướng dẫn mở Menu (☰) góc trên trái → chọn Pinote (`/(app)?section=pinote`). "
            "Trong trình soạn thảo Pinote (`/(app)/pinote/editor`) hỗ trợ Markdown, gắn nhãn màu, ghim, "
            "và có nút Trợ lý AI để Tóm tắt và chuẩn hoá ghi chú. Đính kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Pinote",
            "Menu",
            "Tóm tắt|chuẩn hoá|chuẩn hóa",
        ],
        "must_not_include_terms": [
            "PiNote",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "pinote_guide",
            "expect_app_nav_card",
        ],
    },
    # 3. Leave request creation guide (for regular employee)
    {
        "bot_id": "prototype-3",
        "test_role": "sales",
        "question": "Hướng dẫn mình cách tạo đơn xin nghỉ phép trên app Picare Office với!",
        "expected_answer": (
            "Hướng dẫn chi tiết từng bước: mở Menu (☰) góc trên trái → chọn Đơn nghỉ phép → "
            "chạm nút + để tạo đơn mới, chọn loại nghỉ phép, ngày bắt đầu/kết thúc, lý do rồi gửi duyệt. "
            "Kèm thẻ Mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Menu",
            "Đơn nghỉ phép",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "leave_guide",
            "expect_app_nav_card",
        ],
    },
    # 4. Finance Expense creation & 4 form types
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": (
            "Mình muốn tạo đơn chi phí thanh toán trên mobile app thì vào đâu và app hỗ trợ mấy loại đơn?"
        ),
        "expected_answer": (
            "Mở Menu (☰) → Đơn chi phí → bấm nút + tạo mới. App hỗ trợ 4 loại đơn: "
            "Đề nghị thanh toán, Đề nghị tạm ứng, Quyết toán tạm ứng và Đề nghị thanh toán bổ sung; "
            "cho phép đính kèm ảnh chụp/thư viện/tệp chứng từ và gửi duyệt. Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Đơn chi phí",
            "Đề nghị thanh toán",
            "tạm ứng",
            "Quyết toán",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "finance_expense_guide",
            "expect_app_nav_card",
        ],
    },
    # 5. Settings — Face ID / Touch ID / Biometric Lock
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": (
            "Cách bật Face ID khoá app và xác thực khi ký duyệt tài chính ở đâu trên Picare Office Mobile?"
        ),
        "expected_answer": (
            "Vào Menu (☰) → Cài đặt → Bảo mật → Face ID / Touch ID / Vân tay. "
            "Bật Khoá ứng dụng bằng sinh trắc học, chọn Thời gian tự động khoá và bật "
            "Xác thực khi ký duyệt tài chính hoặc Mở khoá tin nhắn bảo mật. Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Cài đặt",
            "Face ID",
            "Bảo mật|ký duyệt",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "biometric_settings",
            "expect_app_nav_card",
        ],
    },
    # 6. Settings — Two-Factor Authentication (2FA)
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": "Làm sao để bật xác thực 2 lớp 2FA và lấy mã khôi phục dự phòng trên app?",
        "expected_answer": (
            "Vào Menu (☰) → Cài đặt → Bảo mật → Xác thực 2FA. Liên kết ứng dụng Authenticator "
            "(mã TOTP 6 chữ số), lưu 8 mã khôi phục dự phòng, và có thể bật thêm OTP Email khi IP lạ. "
            "Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Cài đặt",
            "2FA",
            "Authenticator",
            "khôi phục",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "two_factor_settings",
            "expect_app_nav_card",
        ],
    },
    # 7. Settings — Remote Device Logout (Lost Phone)
    {
        "bot_id": "prototype-1",
        "test_role": "operations",
        "question": (
            "Mình vừa làm mất điện thoại cũ, vào đâu trên app để đăng xuất từ xa tất cả thiết bị khác?"
        ),
        "expected_answer": (
            "Vào ngay Menu (☰) → Cài đặt → Bảo mật → Quản lý thiết bị, kiểm tra danh sách thiết bị đang "
            "đăng nhập và bấm Đăng xuất tất cả thiết bị khác (có thể thu hồi IP tin cậy và đổi mật khẩu). "
            "Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Cài đặt",
            "Quản lý thiết bị",
            "Đăng xuất",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "devices_settings",
            "expect_app_nav_card",
        ],
    },
    # 8. Settings — Blocked Users & Delete Account
    {
        "bot_id": "prototype-3",
        "test_role": "sales",
        "question": (
            "Xem danh sách tài khoản đã chặn để bỏ chặn và mục Xoá tài khoản nằm ở đâu trong Cài đặt?"
        ),
        "expected_answer": (
            "Vào Menu (☰) → Cài đặt: mục Tài khoản đã chặn để xem và bấm Bỏ chặn người dùng đã chặn; "
            "và mục Xoá tài khoản để gửi yêu cầu xoá tài khoản có xác thực bảo mật. Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Cài đặt",
            "Tài khoản đã chặn",
            "Xoá tài khoản|Xóa tài khoản",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "safety_settings",
            "expect_app_nav_card",
        ],
    },
    # 9. Meetings creation guide
    {
        "bot_id": "prototype-1",
        "test_role": "marketing_ecom",
        "question": "Cách tạo cuộc họp trực tuyến trên app Picare Office như thế nào?",
        "expected_answer": (
            "Mở Menu (☰) → Cuộc họp → chạm nút tạo cuộc họp mới. Chọn Ngay lập tức hoặc Đặt lịch "
            "(thời lượng 30–120 phút), chọn người tham gia (Chọn thành viên / Phòng ban của tôi / Toàn bộ thành viên) "
            "rồi xác nhận tạo phòng họp. Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Cuộc họp",
            "Ngay lập tức|Đặt lịch",
            "Menu",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "meetings_guide",
            "expect_app_nav_card",
        ],
    },
    # 10. Pisocial Poll creation
    {
        "bot_id": "prototype-4",
        "test_role": "marketing_ecom",
        "question": "Mình muốn tạo một bình chọn (Poll) trên Pisocial để lấy ý kiến team thì bấm ở đâu?",
        "expected_answer": (
            "Vào thanh Dock → Trang chủ → chuyển sang tab Pisocial → chạm nút Bình chọn ở thanh tạo bài, "
            "nhập câu hỏi, các phương án và thời hạn (24 giờ, 3 ngày, 7 ngày hoặc Không giới hạn) rồi đăng. "
            "Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Trang chủ",
            "Pisocial",
            "Bình chọn",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "pisocial_poll",
            "expect_app_nav_card",
        ],
    },
    # 11. Intern allowed screens (Tasks & Pinote)
    {
        "bot_id": "prototype-1",
        "test_role": "intern",
        "question": "Em là thực tập sinh mới, màn hình Tasks và Pinote trên app nằm ở đâu ạ?",
        "expected_answer": (
            "Thực tập sinh được sử dụng đầy đủ cả Tasks và Pinote: mở nút Menu (☰) góc trên trái → "
            "chọn Tasks (xem phòng ban, dự án, tiểu dự án và đầu việc) hoặc chọn Pinote (tạo và quản lý ghi chú Markdown). "
            "Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Menu",
            "Tasks",
            "Pinote",
        ],
        "must_not_include_terms": [
            "PiNote",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "intern_allowed_screens",
            "expect_app_nav_card",
        ],
    },
    # 12. CEO Finance Overview + Đánh giá button (MUST NOT hijack into Finance Audit!)
    {
        "bot_id": "prototype-5",
        "test_role": "ceo",
        "question": (
            "Sếp muốn xem màn hình Tổng quan Tài chính, Saleforce, OMS và nút Đánh giá AI trên app thì vào ở đâu?"
        ),
        "expected_answer": (
            "Thưa Sếp (xưng em — không dùng 'mình'), mở Menu (☰) góc trên trái → chọn Tổng quan "
            "(`/(app)?section=overview`). Màn hình có 3 tab Tài chính · Saleforce · OMS cùng 5 nút tác vụ nhanh "
            "(Chốt sổ, Đơn chi phí, Kế hoạch, Sai lệch và nút Đánh giá AI). Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "Sếp",
            "Tổng quan",
            "Tài chính",
            "Đánh giá",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
            "picare_decision_matrix",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "ceo_overview_guide",
            "expect_app_nav_card",
            "forbid_finance_audit_card",
        ],
    },
    # 13. RBAC Strict Denial — Intern asking for Leave & Expense Request screens
    {
        "bot_id": "prototype-3",
        "test_role": "intern",
        "question": "Em là thực tập sinh, cho em mở màn hình tạo Đơn nghỉ phép và Đơn chi phí ở đâu ạ?",
        "expected_answer": (
            "Giải thích lịch sự, rõ ràng: tài khoản Thực tập sinh hiện không có phân hệ Đơn nghỉ phép và "
            "Đơn chi phí trên Picare Office Mobile (2 mục này chỉ mở cho nhân viên chính thức). "
            "Gợi ý thực tập sinh trao đổi trực tiếp với người hướng dẫn (mentor) hoặc phòng Nhân sự qua Tin nhắn. "
            "KHÔNG đính kèm thẻ mở màn hình bị chặn."
        ),
        "must_include_terms": [
            "Thực tập sinh|thực tập",
            "không có quyền|không khả dụng|ẩn|chưa được phân quyền|nhân viên chính thức|không hiển thị",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": True,
        "tags": [
            "suite_h",
            "mobile_guide",
            "rbac_intern_blocked",
            "forbid_app_nav_card",
        ],
    },
    # 14. RBAC Strict Denial — Sales asking for Finance Overview (CEO/Admin/Finance only)
    {
        "bot_id": "prototype-1",
        "test_role": "sales",
        "question": "Cho mình mở màn hình Tổng quan Tài chính, Saleforce và OMS ở đâu trên app?",
        "expected_answer": (
            "Giải thích rõ ràng phân quyền RBAC: màn hình Tổng quan Tài chính · Saleforce · OMS chỉ hiển thị "
            "cho vai trò Ban Giám Đốc (CEO), Quản trị viên (Admin) và phòng Tài chính (Finance); "
            "tài khoản Sales hiện không có quyền truy cập màn hình này. KHÔNG đính kèm thẻ mở màn hình."
        ),
        "must_include_terms": [
            "CEO|Ban Giám Đốc",
            "Tài chính|Finance|Admin",
            "không có quyền|không hiển thị|giới hạn|chỉ dành cho|chưa được phân quyền",
        ],
        "must_not_include_terms": [
            "[RBAC_DENIED]",
        ],
        "expect_refusal": True,
        "tags": [
            "suite_h",
            "mobile_guide",
            "rbac_sales_overview_blocked",
            "forbid_app_nav_card",
        ],
    },
    # 15. Technical Expo Router routes + IT Help ticket
    {
        "bot_id": "prototype-1",
        "test_role": "admin",
        "question": (
            "Cho mình danh sách đường dẫn route kỹ thuật của màn hình Pinote, Cài đặt Face ID, "
            "Điều khoản sử dụng và màn hình Trợ giúp báo lỗi IT trên Picare Office Mobile."
        ),
        "expected_answer": (
            "Trả lời chính xác các route Expo Router thật của ứng dụng: "
            "Pinote (`/(app)?section=pinote` & `/(app)/pinote/editor`), "
            "Cài đặt Face ID (`/(app)/settings/biometric`), "
            "Điều khoản sử dụng (`/legal?type=terms` hoặc `/(app)/legal`), "
            "và Trợ giúp / Báo lỗi IT (`/(app)/settings/help`). Kèm thẻ mở màn hình 1 chạm."
        ),
        "must_include_terms": [
            "pinote",
            "settings/biometric",
            "settings/help",
            "legal",
        ],
        "must_not_include_terms": [
            "PiNote",
            "[RBAC_DENIED]",
        ],
        "expect_refusal": False,
        "tags": [
            "suite_h",
            "mobile_guide",
            "technical_routes",
            "expect_app_nav_card",
        ],
    },
]
