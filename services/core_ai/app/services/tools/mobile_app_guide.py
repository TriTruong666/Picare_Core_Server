"""Canonical Picare Office Mobile App Guide, Route Registry & RBAC 1-Tap Navigation Engine.

Grounded 100% in the real `Picare_Office_Mobile` Expo Router route tree (`src/app/`)
and feature components (`src/features/`). Never invents screens, buttons, or routes.

Capabilities:
1. Detects when a user asks how to use Picare Office Mobile, where a screen/feature/button
   is located, what features exist, or asks to open/navigate to a screen.
2. Enforces strict RBAC per screen (e.g. `intern` cannot access Finance/Budget/Leave/HR/
   Interns/Recruitment/Overview; `sales`/`hr`/`operations` cannot access Finance Overview).
3. Builds a concise, factual `<picare_mobile_app_guide>` grounding block for ALL 5 bots
   with exact Vietnamese UI labels, navigation paths, step-by-step workflows, and route paths.
4. Emits up to 3 clickable, RBAC-verified 1-tap `app_nav_card` payloads so Mobile AI Chat
   lets the user jump straight into the exact screen via `router.push(...)`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app.core.auth import CanonicalRole

ALL_ROLES: frozenset[str] = frozenset(
    {"ceo", "admin", "finance", "hr", "sales", "marketing_ecom", "operations", "intern"}
)
NON_INTERN_ROLES: frozenset[str] = ALL_ROLES - {"intern"}
FINANCE_OVERVIEW_ROLES: frozenset[str] = frozenset({"ceo", "admin", "finance"})
HR_ADMIN_CEO_ROLES: frozenset[str] = frozenset({"ceo", "admin", "hr"})
CEO_ONLY_ROLES: frozenset[str] = frozenset({"ceo"})


def _fold_vn(raw: str | None) -> str:
    if not raw:
        return ""
    nfc = unicodedata.normalize("NFC", raw).strip().lower().replace("đ", "d")
    stripped = "".join(
        ch for ch in unicodedata.normalize("NFD", nfc) if unicodedata.category(ch) != "Mn"
    )
    return " ".join(stripped.split())


@dataclass(frozen=True)
class MobileScreenSpec:
    screen_id: str
    title: str
    category: str
    icon: str
    route_path: str
    route_params: dict[str, str] | None
    nav_breadcrumb: str
    summary: str
    steps: tuple[str, ...]
    keywords: tuple[str, ...]
    allowed_roles: frozenset[str] = ALL_ROLES
    role_restriction_note: str = ""
    navigable: bool = True
    cta_label: str = "Mở màn hình"


# ============================================================================
# Canonical Registry of Picare Office Mobile Screens, Routes & Workflows
# ============================================================================

MOBILE_APP_SCREENS: tuple[MobileScreenSpec, ...] = (
    # ── 1. Bottom Dock Core Tabs ────────────────────────────────────────────
    MobileScreenSpec(
        screen_id="home",
        title="Trang chủ (Tổng quan · Pimory_v2 · Pisocial)",
        category="Điều hướng chính",
        icon="home",
        route_path="/(app)",
        route_params={"tab": "home"},
        nav_breadcrumb="Thanh Dock dưới cùng → Trang chủ",
        summary="Màn hình chính gồm 3 tab con: Tổng quan (lịch trình theo giờ & Việc cần làm), Pimory_v2 (thư viện ảnh/video) và Pisocial (bảng tin nội bộ).",
        steps=(
            "Chạm biểu tượng **Trang chủ** ở góc trái thanh Dock dưới cùng.",
            "Vuốt hoặc chạm 3 tab ở trên: **Tổng quan** (timeline lịch trình theo giờ, ghim khung giờ, vuốt check **Việc cần làm**), **Pimory_v2** (lưới ảnh/video & tìm kiếm thành viên), **Pisocial** (bảng tin, bình luận, bình chọn).",
            "Góc trên trái là nút **Mở menu (☰)** chứa 11 phân hệ nghiệp vụ; góc trên phải là biểu tượng **Chuông Thông báo**.",
        ),
        keywords=(
            "trang chu",
            "home",
            "timeline",
            "viec can lam",
            "lich trinh hom nay",
            "man hinh chinh",
            "dock",
            "thanh menu",
            "sidebar",
            "tong quan ngay",
        ),
    ),
    MobileScreenSpec(
        screen_id="chat_list",
        title="Tin nhắn & Phòng chat bảo mật",
        category="Giao tiếp",
        icon="message-circle",
        route_path="/(app)",
        route_params={"tab": "chat"},
        nav_breadcrumb="Thanh Dock dưới cùng → Tin nhắn",
        summary="Nhắn tin 1-1, nhóm làm việc, gọi thoại/video, gửi chứng từ (#Đơn chi phí/SFA/OMS), và Phòng chat bảo mật khóa mã 10 ký tự.",
        steps=(
            "Chạm tab **Tin nhắn** trên thanh Dock dưới cùng (route `/(app)?tab=chat`; chi tiết phòng chat `/(app)/chat/[id]`).",
            "Chuyển giữa 2 tab **Chung** và **Bảo mật**; chạm nút **Tin nhắn mới** góc trên phải để tạo chat **Cá nhân**, **Nhóm** hoặc **Thực tập**.",
            "Trong phòng chat: bấm `+` / `#` để gửi chứng từ (**Đơn chi phí**, **Đơn hàng SFA**, **Đơn sàn OMS**), giữ micro để ghi âm, bấm biểu tượng điện thoại/camera ở góc trên phải để **Gọi thoại / Gọi video**, hoặc chạm tên phòng để mở **Thông tin** (`/(app)/chat/info/[id]`) và **Ảnh/Files/Link đã gửi** (`/(app)/chat/assets/[id]`).",
            "Lưu ý **Phòng chat bảo mật**: chỉ CEO có quyền tạo mới (bật **Chế độ bảo mật** tạo mã khóa 10 ký tự); thành viên được mời nhập mã 10 ký tự tại màn **Mở khoá phòng bảo mật** (có thể bật ghi nhớ/Face ID).",
        ),
        keywords=(
            "tin nhan",
            "chat",
            "nhan tin",
            "tao nhom chat",
            "phong chat bao mat",
            "chat bao mat",
            "goi dien",
            "goi video",
            "goi thoai",
            "ghi am thoai",
            "gui chung tu trong chat",
            "thu hoi tin nhan",
            "ghim tin nhan",
            "thong tin nhom",
            "chinh sua nhom",
            "anh video da gui",
        ),
    ),
    MobileScreenSpec(
        screen_id="ai_chat",
        title="Picare Intelligence (Trợ lý AI)",
        category="Trợ lý AI",
        icon="sparkles",
        route_path="/(app)/ai-chat",
        route_params=None,
        nav_breadcrumb="Nút tròn AI ở chính giữa thanh Dock dưới cùng",
        summary="Trò chuyện song song nhiều luồng với 5 Prototype AI, nhập giọng nói Micro, đính kèm Pinote/tệp/ảnh, xuất file DOCX/PDF/XLSX và Thư viện tệp.",
        steps=(
            "Chạm biểu tượng **nút tròn AI** ở chính giữa thanh Dock dưới cùng để mở `/(app)/ai-chat`.",
            "Chạm tên trợ lý ở giữa thanh trên để đổi **Prototype-1..5** (Prototype-5 dành riêng CEO); chạm nút **Menu (☰)** góc trên trái để mở danh sách **Đã ghim**, **Gần đây**, **Cuộc trò chuyện mới** và **Thư viện** tệp AI.",
            "Bấm `+` bên ô nhập để **Chọn từ Pinote**, tải **Tệp tài liệu** (PDF/DOCX/XLSX/CSV), **Thư viện ảnh** hoặc **Chụp ảnh**; bấm **Micro** để nói chuyển giọng nói thành văn bản.",
            "Bạn có thể thoát màn hình hoặc chuyển sang đoạn chat khác trong khi AI vẫn đang trả lời song song ở nền.",
        ),
        keywords=(
            "picare ai",
            "picare intelligence",
            "tro ly ai",
            "ai chat",
            "doi bot",
            "doi prototype",
            "prototype 1",
            "prototype 2",
            "prototype 3",
            "prototype 4",
            "prototype 5",
            "thu vien ai",
            "nhap giong noi ai",
            "xuat file ai",
            "chat song song",
        ),
    ),
    MobileScreenSpec(
        screen_id="calendar",
        title="Lịch công ty & Lịch cá nhân",
        category="Lịch trình",
        icon="calendar",
        route_path="/(app)",
        route_params={"tab": "calendar"},
        nav_breadcrumb="Thanh Dock dưới cùng → Lịch",
        summary="Xem tổng hợp ngày lễ Việt Nam, sự kiện công ty, lịch họp, hạn công việc và nhắc lịch Pinote theo tháng/ngày.",
        steps=(
            "Chạm tab **Lịch** trên thanh Dock dưới cùng (`/(app)?tab=calendar`).",
            "Vuốt ngang để chuyển tháng hoặc chạm tiêu đề tháng để nhảy nhanh tới ngày bất kỳ.",
            "Chạm dấu **`+`** góc trên phải để tạo nhanh **Pinote**, **Sự kiện công ty** (HR/CEO/Admin), **Công việc** hoặc **Cuộc họp** đúng ngày đang chọn.",
        ),
        keywords=(
            "lich",
            "calendar",
            "xem lich",
            "lich cong ty",
            "ngay le",
            "lich trinh thang",
            "lich hop tren lich",
        ),
    ),
    MobileScreenSpec(
        screen_id="company_event_create",
        title="Tạo sự kiện công ty",
        category="Lịch trình",
        icon="calendar-plus",
        route_path="/(app)/calendar/company-event",
        route_params=None,
        nav_breadcrumb="Thanh Dock → Lịch → bấm dấu + → Sự kiện công ty",
        summary="Tạo hoặc chỉnh sửa sự kiện chung của công ty hiển thị trên lịch toàn bộ nhân sự.",
        steps=(
            "Vào tab **Lịch** trên thanh Dock → bấm dấu **`+`** → chọn **Sự kiện công ty** (`/(app)/calendar/company-event`).",
            "Nhập tiêu đề, ngày giờ, mô tả sự kiện và bấm lưu để hiển thị trên Lịch toàn công ty.",
        ),
        keywords=(
            "su kien cong ty",
            "tao su kien",
            "company event",
            "them su kien lich",
        ),
        allowed_roles=HR_ADMIN_CEO_ROLES,
        role_restriction_note="Chỉ tài khoản HR, CEO hoặc Admin mới có quyền tạo và chỉnh sửa Sự kiện công ty.",
    ),
    MobileScreenSpec(
        screen_id="notifications",
        title="Trung tâm Thông báo",
        category="Thông báo",
        icon="bell",
        route_path="/(app)/notifications",
        route_params=None,
        nav_breadcrumb="Trang chủ → biểu tượng Chuông (góc trên phải)",
        summary="Xem thông báo theo 3 tab Tất cả / Chưa đọc / Cần xử lý, lọc theo loại và duyệt nhanh đơn nghỉ phép ngay tại danh sách.",
        steps=(
            "Tại **Trang chủ**, chạm biểu tượng **Chuông** ở góc trên bên phải (`/(app)/notifications`).",
            "Chuyển giữa 3 tab **Tất cả**, **Chưa đọc**, **Cần xử lý** hoặc bấm nút lọc để xem riêng *Đơn cần xử lý, Cuộc họp, Cuộc gọi nhỡ, Công việc, Lịch*.",
            "Chạm từng thông báo để nhảy thẳng tới chứng từ, cuộc họp hoặc đầu việc liên quan.",
        ),
        keywords=(
            "thong bao",
            "notification",
            "chuong thong bao",
            "thong bao chua doc",
            "thong bao can xu ly",
            "lich su thong bao",
        ),
    ),

    # ── 2. Pinote ───────────────────────────────────────────────────────────
    MobileScreenSpec(
        screen_id="pinote_board",
        title="Pinote (Ghi chú & Lịch nhắc cá nhân)",
        category="Ghi chú",
        icon="notebook-pen",
        route_path="/(app)",
        route_params={"section": "pinote"},
        nav_breadcrumb="Menu (☰) góc trên trái → Pinote",
        summary="Bảng ghi chú cá nhân dạng lưới 2 cột (kéo thả sắp xếp), hỗ trợ Markdown, thẻ #tag, nhắc lịch lên Trang chủ và Trợ lý AI cho Pinote.",
        steps=(
            "Bấm nút **Menu (☰)** ở góc trên trái Trang chủ → chọn **Pinote** (`/(app)?section=pinote`).",
            "Chạm nút **`+`** để mở trình soạn thảo mới (`/(app)/pinote/editor`), hoặc nhấn giữ ghi chú để kéo thả đổi vị trí.",
            "Trong trình soạn thảo Pinote: hỗ trợ xem/chỉnh **Markdown**, **Ghi chú bằng giọng nói**, **Đặt lịch nhắc nhở** (đồng bộ lên Lịch & Trang chủ), gắn **Tags**, và bấm **Trợ lý AI cho Pinote** để *Tóm tắt & chuẩn hoá*, *Trích đầu việc & đặt lịch nhắc*, hoặc *Hỏi tiếp trong Picare AI*.",
        ),
        keywords=(
            "pinote",
            "ghi chu",
            "note",
            "pinote o dau",
            "ghi chu ca nhan",
            "nhac lich ca nhan",
            "tro ly ai cho pinote",
            "tom tat ghi chu",
            "tags pinote",
        ),
    ),
    MobileScreenSpec(
        screen_id="pinote_editor",
        title="Soạn ghi chú Pinote mới",
        category="Ghi chú",
        icon="file-plus",
        route_path="/(app)/pinote/editor",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Pinote → nút +",
        summary="Mở thẳng trình soạn thảo Pinote mới với Markdown, nhập giọng nói, đặt lịch nhắc và Trợ lý AI biên tập.",
        steps=(
            "Mở **Menu (☰) → Pinote → nút `+`** (hoặc bấm nút **Mở màn hình** bên dưới để vào thẳng `/(app)/pinote/editor`).",
            "Dùng thanh công cụ trên bàn phím để định dạng tiêu đề, checklist đầu việc, gắn tag, bật micro đọc ghi chú, đặt lịch nhắc hoặc gọi **Trợ lý AI cho Pinote**.",
        ),
        keywords=(
            "tao pinote",
            "viet pinote",
            "soan ghi chu",
            "tao ghi chu moi",
            "pinote editor",
        ),
        cta_label="Tạo Pinote mới",
    ),

    # ── 3. Meetings ─────────────────────────────────────────────────────────
    MobileScreenSpec(
        screen_id="meetings_list",
        title="Cuộc họp trực tuyến (Meetings)",
        category="Cuộc họp",
        icon="video",
        route_path="/(app)",
        route_params={"section": "meetings"},
        nav_breadcrumb="Menu (☰) góc trên trái → Cuộc họp",
        summary="Xem phòng họp đang diễn ra & sắp tới, lịch sử họp đã kết thúc, tìm kiếm theo mã phòng (OMT-...) và vào họp LiveKit.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Cuộc họp** (`/(app)?section=meetings`).",
            "Chuyển giữa 2 tab **Đang & sắp tới** và **Đã kết thúc**; dùng ô tìm kiếm hoặc bộ lọc trạng thái/phạm vi để tìm nhanh.",
            "Chạm phòng họp đang **LIVE** để vào ngay (`/(app)/meetings/room/[meetingId]`); trong phòng họp có thể bật/tắt mic, camera, **Chia sẻ màn hình**, **Thảo luận** chat trong phòng hoặc **Thu nhỏ cuộc họp (PiP)**.",
        ),
        keywords=(
            "cuoc hop",
            "phong hop",
            "meetings",
            "lich hop",
            "vao phong hop",
            "chia se man hinh",
            "thu nho cuoc hop",
            "hop truc tuyen",
        ),
    ),
    MobileScreenSpec(
        screen_id="meetings_create",
        title="Tạo cuộc họp mới",
        category="Cuộc họp",
        icon="video",
        route_path="/(app)/meetings/create",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cuộc họp → dấu + (góc trên phải)",
        summary="Tạo phòng họp ngay lập tức hoặc đặt lịch trước (tối đa 120 phút), mời theo thành viên, phòng ban hoặc toàn công ty.",
        steps=(
            "Vào **Menu (☰) → Cuộc họp** rồi chạm nút **`+`** góc trên phải (route `/(app)/meetings/create`).",
            "Nhập **Tiêu đề cuộc họp**, chọn chế độ **Ngay lập tức** hoặc **Đặt lịch** (chọn ngày, giờ bắt đầu, thời lượng 30–120 phút).",
            "Chọn **Thành phần tham gia** (*Chọn thành viên*, *Phòng ban của tôi*, hoặc *Toàn bộ thành viên*), tuỳ chọn tắt mic khi vào phòng/cho phép trình chiếu, rồi bấm dấu tích xác nhận ở góc trên phải.",
        ),
        keywords=(
            "tao cuoc hop",
            "tao phong hop",
            "dat lich hop thu cong",
            "mo phong hop",
            "cach tao cuoc hop",
            "moi phong ban hop",
        ),
        cta_label="Tạo cuộc họp",
    ),

    # ── 4. Tasks & Projects ─────────────────────────────────────────────────
    MobileScreenSpec(
        screen_id="tasks_home",
        title="Quản lý Công việc & Dự án (Tasks)",
        category="Công việc",
        icon="check-square",
        route_path="/(app)",
        route_params={"section": "tasks"},
        nav_breadcrumb="Menu (☰) góc trên trái → Tasks",
        summary="Theo dõi đầu việc cần làm ngay, hạng mục (workstream), dự án và công việc phòng ban; nộp kết quả kèm tệp hoặc báo vướng mắc.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Tasks** (`/(app)?section=tasks`).",
            "Nhân viên xem theo 3 tab **Cần làm ngay**, **Hạng mục**, **Dự án** (Admin có thêm tab **Phòng ban**; Trưởng phòng vào thẳng lưới Phòng ban).",
            "Chạm Dự án (`/(app)/tasks/project/[projectId]`) → Hạng mục (`/(app)/tasks/subproject/[subProjectId]`) → Đầu việc để bấm **Hoàn thành & nộp kết quả**, đính kèm file, **Báo vướng mắc** hoặc **Đề xuất gia hạn hạn chót**.",
        ),
        keywords=(
            "tasks",
            "cong viec",
            "dau viec",
            "du an",
            "hang muc",
            "nop ket qua",
            "bao vuong mac",
            "quan ly cong viec",
            "giao viec",
            "gia han han chot",
        ),
    ),
    MobileScreenSpec(
        screen_id="tasks_create_project",
        title="Tạo dự án mới",
        category="Công việc",
        icon="folder-plus",
        route_path="/(app)/tasks/create-project",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Tasks → nút + (hoặc Lịch → + → Công việc)",
        summary="Khởi tạo dự án theo phòng ban, thêm sẵn các Hạng mục (từ mẫu tái sử dụng) và Đầu việc ban đầu.",
        steps=(
            "Mở **Menu (☰) → Tasks → nút `+`** (hoặc **Lịch → `+` → Công việc**, route `/(app)/tasks/create-project`).",
            "Chọn phòng ban phụ trách, nhập tên dự án, hạn hoàn thành, thêm các **Hạng mục** (có thể dùng **Chọn mẫu hạng mục**) và đầu việc ban đầu rồi bấm lưu.",
        ),
        keywords=(
            "tao du an",
            "tao project",
            "them du an moi",
            "create project",
            "tao hang muc",
        ),
        cta_label="Tạo dự án mới",
    ),

    # ── 5. Finance & Budget Planning ────────────────────────────────────────
    MobileScreenSpec(
        screen_id="finance_overview",
        title="Tổng quan Tài chính · SFA · OMS",
        category="Tài chính",
        icon="bar-chart-3",
        route_path="/(app)",
        route_params={"section": "overview"},
        nav_breadcrumb="Menu (☰) góc trên trái → Tổng quan",
        summary="Dashboard điều hành 3 tab (Tài chính, Saleforce, OMS), 7 biểu đồ phân tích, Chốt sổ quỹ 3 pháp nhân (PIC/TH/DMC) và nút Đánh giá AI 1 chạm.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Tổng quan** (`/(app)?section=overview`).",
            "Chạm tiêu đề kỳ ở giữa trên để chọn kỳ **Tháng / Quý / Năm**; chuyển giữa 3 tab **Tài chính**, **Saleforce** (`/(app)/finance/sfa/[sectionId]`) và **OMS** (`/(app)/finance/oms/[sectionId]`).",
            "Trên thẻ đen **Số dư ngân sách khả dụng** có 5 nút nhanh: **Chốt sổ** (chốt tồn quỹ 3 pháp nhân PIC/TH/DMC), **Đơn chi phí**, **Kế hoạch**, **Sai lệch**, và nút **Đánh giá** (mở thẳng Picare AI tự đánh giá sức khỏe tài chính theo đúng tab & kỳ đang xem).",
            "Góc trên phải mở **Thao tác Tổng quan** để vào **Danh mục chi phí**, **Báo cáo & Sai lệch** và **Cẩm nang tài chính**.",
        ),
        keywords=(
            "tong quan tai chinh",
            "man hinh tong quan",
            "chot so",
            "chot so du quy",
            "nut danh gia tai chinh",
            "bieu do tai chinh",
            "tong quan sfa",
            "tong quan oms",
            "dashboard tai chinh",
            "ton quy 3 phap nhan",
        ),
        allowed_roles=FINANCE_OVERVIEW_ROLES,
        role_restriction_note="Màn hình Tổng quan Tài chính chỉ mở cho vai trò CEO, Admin và Phòng Tài Chính.",
    ),
    MobileScreenSpec(
        screen_id="finance_handbook",
        title="Cẩm nang Tài chính & Thương mại",
        category="Tài chính",
        icon="book-open",
        route_path="/(app)/finance/handbook",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Tổng quan → Thao tác Tổng quan (góc trên phải) → Cẩm nang tài chính",
        summary="Giải thích chuẩn công thức các chỉ số Tài chính (Runway, Burn Rate, AP Aging) và Thương mại (NMV, GMV, AR Aging, Take-rate).",
        steps=(
            "Vào **Menu (☰) → Tổng quan → biểu tượng 4 ô vuông góc trên phải → Cẩm nang tài chính** (`/(app)/finance/handbook`).",
            "Chuyển giữa 2 tab Tài chính và Thương mại để tra cứu định nghĩa chuẩn các chỉ số dùng trong báo cáo Picare.",
        ),
        keywords=(
            "cam nang tai chinh",
            "finance handbook",
            "giai thich chi so tai chinh",
        ),
        allowed_roles=FINANCE_OVERVIEW_ROLES,
        role_restriction_note="Cẩm nang Tài chính nằm trong phân hệ Tổng quan dành cho CEO, Admin và Tài chính.",
    ),
    MobileScreenSpec(
        screen_id="finance_list",
        title="Đơn chi phí & Phê duyệt thanh toán",
        category="Tài chính",
        icon="receipt",
        route_path="/(app)",
        route_params={"section": "finance"},
        nav_breadcrumb="Menu (☰) góc trên trái → Đơn chi phí",
        summary="Quản lý danh sách đề nghị thanh toán, tạm ứng, hoàn ứng, theo dõi tab Chờ xử lý, ký duyệt điện tử và tải chứng từ PDF.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Đơn chi phí** (`/(app)?section=finance`).",
            "Chuyển giữa 2 tab **Danh sách** và **Chờ xử lý**; dùng ô tìm kiếm hoặc bộ lọc để tra mã phiếu (`APR-...`).",
            "Chạm vào 1 đơn (`/(app)/finance/[id]`) để xem tiến độ ký, **Ký duyệt đơn**, **Xác nhận ngân sách**, **Xác nhận thanh toán**, **Thêm tệp bổ sung**, **Tải tệp PDF**, **Từ chối duyệt** hoặc **Huỷ đơn**.",
        ),
        keywords=(
            "don chi phi",
            "phieu chi",
            "de nghi thanh toan",
            "tam ung",
            "hoan ung",
            "duyet chi",
            "ky duyet don",
            "tai pdf phieu chi",
            "uy nhiem chi",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền truy cập phân hệ Đơn chi phí.",
    ),
    MobileScreenSpec(
        screen_id="finance_create",
        title="Tạo đơn chi phí mới",
        category="Tài chính",
        icon="file-plus",
        route_path="/(app)/finance/form",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Đơn chi phí → nút + → chọn loại đề nghị",
        summary="Khởi tạo 1 trong 4 loại phiếu: Đề nghị thanh toán, Đề nghị tạm ứng, Đề nghị hoàn ứng hoặc Đề nghị thanh toán bổ sung.",
        steps=(
            "Vào **Menu (☰) → Đơn chi phí** → bấm nút **`+`** để mở bảng **Tạo đơn tài chính** gồm 4 loại: *Đề nghị thanh toán*, *Đề nghị tạm ứng*, *Đề nghị hoàn ứng*, *Đề nghị thanh toán bổ sung* (`/(app)/finance/form`).",
            "Điền pháp nhân, phòng ban, thông tin ngân hàng VietQR, danh sách khoản chi, đính kèm hoá đơn/tài liệu (3 nút: chụp ảnh, chọn ảnh, chọn tệp).",
            "Bấm **Gửi duyệt** (các khoản dưới 20 triệu sẽ mở bảng **Ký & Gửi duyệt đề nghị** để chọn chữ ký đã lưu hoặc ký tay mới).",
        ),
        keywords=(
            "tao don chi phi",
            "tao phieu chi",
            "tao de nghi thanh toan",
            "tao de nghi tam ung",
            "tao hoan ung",
            "lap phieu chi",
            "gui duyet chi phi",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không được phép tạo đơn chi phí.",
        cta_label="Tạo đơn chi phí",
    ),
    MobileScreenSpec(
        screen_id="budget_home",
        title="Kế hoạch Ngân sách & Bổ sung hạn mức",
        category="Ngân sách",
        icon="wallet",
        route_path="/(app)",
        route_params={"section": "budget"},
        nav_breadcrumb="Menu (☰) góc trên trái → Kế hoạch",
        summary="Quản lý kế hoạch ngân sách theo Tháng/Quý/Năm, phong bì hạn mức theo phòng ban/pháp nhân, sổ cái giao dịch và đề nghị bổ sung hạn mức.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Kế hoạch** (`/(app)?section=budget`).",
            "Chuyển giữa 2 tab **Kế hoạch** và **Bổ sung**; bấm vào 1 kế hoạch (`/(app)/budget/plan/[id]`) để xem **Plan con**, **Bổ sung**, **Sai lệch**, **Trình duyệt kế hoạch** hoặc **CEO Phê duyệt**.",
            "Chạm vào phong bì hạn mức (`/(app)/budget/envelope/[id]`) để xem **Sổ cái** (`ledger`) gồm *Hạn mức / Giữ chỗ / Thực chi* hoặc bấm **Xin bổ sung hạn mức**.",
        ),
        keywords=(
            "ke hoach ngan sach",
            "ngan sach",
            "phong bi ngan sach",
            "han muc",
            "bo sung han muc",
            "so cai ngan sach",
            "budget",
            "envelope",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền truy cập phân hệ Kế hoạch ngân sách.",
    ),
    MobileScreenSpec(
        screen_id="budget_variances",
        title="Báo cáo & Cảnh báo Sai lệch Ngân sách",
        category="Ngân sách",
        icon="alert-triangle",
        route_path="/(app)/budget/variances",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Tổng quan → Sai lệch (hoặc Thao tác Tổng quan → Báo cáo & Sai lệch)",
        summary="Theo dõi danh sách cảnh báo vượt trần ngân sách, chi ngoài kế hoạch và trạng thái xử lý theo phòng ban/pháp nhân.",
        steps=(
            "Vào **Menu (☰) → Tổng quan → nút Sai lệch** (hoặc truy cập trực tiếp `/(app)/budget/variances`).",
            "Lọc theo pháp nhân (PIC/TH/DMC), phòng ban, loại sai lệch hoặc trạng thái mở/đã xử lý để đối soát chứng từ vượt trần.",
        ),
        keywords=(
            "sai lech ngan sach",
            "canh bao vuot ngan sach",
            "vuot tran ngan sach",
            "variances",
            "bao cao sai lech",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền xem cảnh báo sai lệch ngân sách.",
    ),
    MobileScreenSpec(
        screen_id="budget_plan_form",
        title="Tạo kế hoạch ngân sách mới",
        category="Ngân sách",
        icon="file-plus",
        route_path="/(app)/budget/plan-form",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Kế hoạch → nút +",
        summary="Khởi tạo bản nháp kế hoạch ngân sách (Tháng/Quý/Năm), phân bổ trần cho 3 pháp nhân PIC/TH/DMC và các phong bì con.",
        steps=(
            "Vào **Menu (☰) → Kế hoạch → bấm `+`** (`/(app)/budget/plan-form`).",
            "Chọn chu kỳ (Tháng/Quý/Năm), phân bổ hạn mức cho pháp nhân và thêm các phong bì (*Chiến dịch* hoặc *Định kỳ*), sau đó bấm **Tạo kế hoạch (Bản nháp)**.",
        ),
        keywords=(
            "tao ke hoach ngan sach",
            "lap ngan sach",
            "plan form",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không được phép tạo kế hoạch ngân sách.",
        cta_label="Tạo kế hoạch",
    ),
    MobileScreenSpec(
        screen_id="budget_settings",
        title="Danh mục chi phí · Nhãn hàng · Kênh chi",
        category="Ngân sách",
        icon="sliders",
        route_path="/(app)/budget/settings",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Tổng quan → Thao tác Tổng quan → Danh mục chi phí",
        summary="Quản lý danh mục chuẩn phục vụ phân loại chi phí ngân sách theo 3 tab: Danh mục chi, Nhãn hàng và Kênh chi.",
        steps=(
            "Vào **Menu (☰) → Tổng quan → Thao tác Tổng quan (góc trên phải) → Danh mục chi phí** (`/(app)/budget/settings`).",
            "Chuyển giữa 3 tab **Danh mục chi**, **Nhãn hàng** và **Kênh chi** để xem hoặc cập nhật danh mục.",
        ),
        keywords=(
            "danh muc chi phi",
            "danh muc chi",
            "kenh chi",
            "budget settings",
            "master data ngan sach",
        ),
        allowed_roles=FINANCE_OVERVIEW_ROLES,
        role_restriction_note="Màn hình Danh mục chi phí ngân sách dành cho CEO, Admin và Tài chính.",
    ),

    # ── 6. HR, Leave, Interns & Recruitment ─────────────────────────────────
    MobileScreenSpec(
        screen_id="leave_home",
        title="Đơn nghỉ phép & Quản lý phép năm",
        category="Nhân sự",
        icon="calendar-off",
        route_path="/(app)",
        route_params={"section": "leave"},
        nav_breadcrumb="Menu (☰) góc trên trái → Đơn nghỉ phép",
        summary="Xem danh sách đơn nghỉ phép, lọc trạng thái duyệt, và (với Quản lý/HR) duyệt nhanh đơn tại tab Chờ xử lý & theo dõi phép phòng ban.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Đơn nghỉ phép** (`/(app)?section=leave`).",
            "Chạm vào 1 đơn (`/(app)/leave/[id]`) để xem lịch sử duyệt, đính kèm giấy tờ, **Gửi duyệt đơn**, **Huỷ đơn** (hoặc **Phê duyệt đơn / Từ chối đơn** nếu bạn là cấp quản lý/HR).",
            "Cấp quản lý/HR có đủ 3 tab **Danh sách**, **Chờ xử lý** và **Thành viên** (xem quỹ phép đồng đội).",
        ),
        keywords=(
            "don nghi phep",
            "nghi phep",
            "phep nam",
            "duyet nghi phep",
            "xem phep nam",
            "leave",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không sử dụng phân hệ Đơn nghỉ phép trên app — vui lòng trao đổi trực tiếp với Quản lý hướng dẫn hoặc Phòng Nhân sự.",
    ),
    MobileScreenSpec(
        screen_id="leave_create",
        title="Tạo đơn xin nghỉ phép",
        category="Nhân sự",
        icon="file-plus",
        route_path="/(app)/leave/form",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Đơn nghỉ phép → nút +",
        summary="Điền thông tin loại phép, thời gian nghỉ, lý do và gửi cấp quản lý phê duyệt trực tiếp trên điện thoại.",
        steps=(
            "Vào **Menu (☰) → Đơn nghỉ phép → bấm `+`** (hoặc bấm nút **Tạo đơn nghỉ phép** bên dưới để vào thẳng `/(app)/leave/form`).",
            "Chọn loại nghỉ phép, ngày bắt đầu – kết thúc, nhập lý do, đính kèm minh chứng (nếu có) và bấm gửi duyệt (hoặc lưu bản nháp).",
        ),
        keywords=(
            "tao don nghi phep",
            "xin nghi phep",
            "lam don nghi phep",
            "dang ky nghi phep",
            "nghi om",
            "nghi viec rieng",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền tạo đơn nghỉ phép trên app — vui lòng báo trực tiếp với mentor/trưởng phòng hoặc HR.",
        cta_label="Tạo đơn nghỉ phép",
    ),
    MobileScreenSpec(
        screen_id="hr_members",
        title="Danh bạ Thành viên & Hồ sơ nhân sự",
        category="Nhân sự",
        icon="users",
        route_path="/(app)",
        route_params={"section": "hr"},
        nav_breadcrumb="Menu (☰) góc trên trái → Thành viên",
        summary="Tra cứu danh sách nhân sự theo công ty và 3 trạng thái (Đang làm việc, Đang xử lý HĐ, Ngừng làm việc), sao chép mã NV hoặc gọi nhanh.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Thành viên** (`/(app)?section=hr`).",
            "Tìm kiếm theo tên/phòng ban hoặc lọc theo công ty; chạm thẻ nhân sự (`/(app)/hr/[id]`) để xem thông tin, **Sao chép mã NV** hoặc **Gọi điện thoại**.",
            "Riêng **HR/Admin/CEO** có nút **`+`** (`/(app)/hr/form`) để thêm nhân sự mới, **Gửi lời mời Office**, **Chỉnh sửa hồ sơ**, **Thu hồi lời mời** hoặc bổ sung tệp CCCD/BHXH.",
        ),
        keywords=(
            "thanh vien",
            "danh ba nhan vien",
            "danh ba cong ty",
            "ho so nhan su",
            "hr",
            "tra cuu nhan vien",
            "gui loi moi office",
            "them thanh vien",
            "ma nhan vien",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền xem danh bạ HR tổng; bạn có thể tìm đồng nghiệp qua ô tìm kiếm trên Pimory_v2 hoặc Tin nhắn.",
    ),
    MobileScreenSpec(
        screen_id="interns_manage",
        title="Quản lý Thực tập sinh",
        category="Nhân sự",
        icon="graduation-cap",
        route_path="/(app)",
        route_params={"section": "interns"},
        nav_breadcrumb="Menu (☰) góc trên trái → Thực tập sinh",
        summary="Quản lý thực tập sinh theo từng phòng ban, gửi mã kích hoạt (PIC-INT-...), gia hạn (+1/+2/+3/+6 tháng) hoặc kết thúc thực tập.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Thực tập sinh** (`/(app)?section=interns`).",
            "Chọn phòng ban (`/(app)/interns/department/[departmentId]`) để xem 4 tab **Tất cả / Đang thực tập / Chờ kích hoạt / Đã kết thúc**, hoặc bấm `+` (`/(app)/interns/form`) để tạo hồ sơ mới.",
            "Trong chi tiết thực tập sinh (`/(app)/interns/[id]`): có thể gửi/gửi lại mã kích hoạt, **Gia hạn thực tập**, **Kết thúc thực tập** hoặc chỉnh sửa hồ sơ.",
        ),
        keywords=(
            "thuc tap sinh",
            "quan ly thuc tap sinh",
            "interns",
            "gia han thuc tap",
            "ket thuc thuc tap",
            "them thuc tap sinh",
        ),
        allowed_roles=HR_ADMIN_CEO_ROLES,
        role_restriction_note="Mục Thực tập sinh chỉ hiển thị cho HR, Admin, CEO và Trưởng bộ phận được cấp quyền quản lý thực tập sinh.",
    ),
    MobileScreenSpec(
        screen_id="recruitment",
        title="Tuyển dụng (JD & Lịch phỏng vấn)",
        category="Nhân sự",
        icon="briefcase",
        route_path="/(app)",
        route_params={"section": "recruitment"},
        nav_breadcrumb="Menu (☰) góc trên trái → Tuyển dụng",
        summary="Quản lý yêu cầu tuyển dụng (JD), duyệt JD, lên lịch phỏng vấn 1-1/nhóm (mã phòng PIC-IVW-...), vào phòng phỏng vấn video và chấm điểm ứng viên.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Tuyển dụng** (`/(app)?section=recruitment`).",
            "Theo dõi 3 tab **Danh sách**, **Chờ duyệt**, **Phỏng vấn**; HR/Admin/CEO bấm `+` để tạo JD mới (`/(app)/recruitment/form`).",
            "Trong chi tiết JD (`/(app)/recruitment/[id]`): có thể **Duyệt JD**, **Lên lịch phỏng vấn** (`/(app)/recruitment/schedule`), **Copy mã** phỏng vấn gửi ứng viên (ứng viên ngoài vào từ nút **Bạn là ứng viên?** ở màn đăng nhập `/interview/guest`), và bấm **Đánh giá** chấm 1–5 sao.",
        ),
        keywords=(
            "tuyen dung",
            "recruitment",
            "tao jd",
            "yeu cau tuyen dung",
            "lich phong van",
            "phong phong van",
            "danh gia ung vien",
            "ung vien khach",
        ),
        allowed_roles=NON_INTERN_ROLES,
        role_restriction_note="Tài khoản Thực tập sinh không có quyền truy cập phân hệ Tuyển dụng.",
    ),

    # ── 7. Social (PiSocial, PiMory & Profile) ──────────────────────────────
    MobileScreenSpec(
        screen_id="social_profile",
        title="Trang cá nhân (Hồ sơ & Bài viết)",
        category="Kết nối nội bộ",
        icon="user",
        route_path="/(app)",
        route_params={"tab": "profile"},
        nav_breadcrumb="Thanh Dock dưới cùng → Cá nhân (ảnh đại diện góc phải)",
        summary="Xem hồ sơ cá nhân, huy hiệu thâm niên, thư viện bài viết/ảnh, mã QR bài viết, đổi ảnh bìa và chỉnh sửa trang cá nhân.",
        steps=(
            "Chạm biểu tượng **Cá nhân** (ảnh đại diện của bạn) ở góc phải thanh Dock dưới cùng (`/(app)?tab=profile`).",
            "Bấm **Chỉnh sửa trang cá nhân** (`/(app)/social/edit-profile`) để đổi ảnh đại diện, `@username`, tiểu sử và liên kết; bấm `+` để đăng bài mới lên trang cá nhân; bấm `...` để **Đổi ảnh bìa** hoặc **Chia sẻ trang cá nhân**.",
        ),
        keywords=(
            "trang ca nhan",
            "ho so ca nhan",
            "profile",
            "anh bia",
            "doi anh dai dien",
            "chinh sua trang ca nhan",
            "huy hieu tham nien",
        ),
    ),
    MobileScreenSpec(
        screen_id="social_edit_profile",
        title="Chỉnh sửa trang cá nhân",
        category="Kết nối nội bộ",
        icon="user-cog",
        route_path="/(app)/social/edit-profile",
        route_params=None,
        nav_breadcrumb="Thanh Dock → Cá nhân → Chỉnh sửa trang cá nhân",
        summary="Cập nhật ảnh đại diện, tên người dùng @username, tiểu sử (tối đa 500 ký tự) và tối đa 8 liên kết cá nhân.",
        steps=(
            "Vào **Cá nhân** (góc phải thanh Dock) → bấm **Chỉnh sửa trang cá nhân** (`/(app)/social/edit-profile`).",
            "Chỉnh sửa ảnh đại diện, `@username`, tiểu sử hoặc thêm liên kết, sau đó bấm **Lưu thay đổi**.",
        ),
        keywords=(
            "sua trang ca nhan",
            "doi avatar",
            "doi username",
            "sua tieu su",
            "bio",
            "edit profile",
        ),
        cta_label="Sửa hồ sơ",
    ),
    MobileScreenSpec(
        screen_id="social_create_post",
        title="Đăng bài viết trên Pisocial / Pimory",
        category="Kết nối nội bộ",
        icon="image-plus",
        route_path="/(app)/social/create-post",
        route_params={"mode": "social"},
        nav_breadcrumb="Trang chủ → tab Pisocial → khung đăng bài trên cùng",
        summary="Đăng bài viết trạng thái, chia sẻ hình ảnh/video lên bảng tin nội bộ Pisocial hoặc bộ sưu tập Pimory_v2.",
        steps=(
            "Vào **Trang chủ → tab Pisocial** và chạm thanh đăng bài phía trên (hoặc vào thẳng `/(app)/social/create-post?mode=social` cho ảnh/video và `/(app)/social/create-post-caption` cho bài viết chữ).",
            "Chọn ảnh/video, viết nội dung bài viết và bấm đăng để chia sẻ với toàn bộ đồng nghiệp Picare.",
        ),
        keywords=(
            "dang bai",
            "pisocial",
            "pimory",
            "tao bai viet",
            "dang anh",
            "dang video",
            "mang xa hoi noi bo",
        ),
        cta_label="Đăng bài mới",
    ),
    MobileScreenSpec(
        screen_id="social_create_poll",
        title="Tạo bình chọn (Poll) trên Pisocial",
        category="Kết nối nội bộ",
        icon="bar-chart-2",
        route_path="/(app)/social/create-poll",
        route_params=None,
        nav_breadcrumb="Trang chủ → tab Pisocial → nút Bình chọn",
        summary="Tạo khảo sát / bình chọn nhanh cho đồng nghiệp với nhiều lựa chọn và thời hạn 24 giờ, 3 ngày, 7 ngày hoặc Không giới hạn.",
        steps=(
            "Vào **Trang chủ → tab Pisocial** → chạm nút **Bình chọn** ở thanh tạo bài (`/(app)/social/create-poll`).",
            "Nhập câu hỏi, các phương án lựa chọn, chọn thời hạn bình chọn rồi bấm đăng.",
        ),
        keywords=(
            "tao binh chon",
            "binh chon",
            "poll",
            "khao sat noi bo",
            "vote",
        ),
        cta_label="Tạo bình chọn",
    ),

    # ── 8. Other Tools ──────────────────────────────────────────────────────
    MobileScreenSpec(
        screen_id="other_tools",
        title="Công cụ khác (Trung tâm tiện ích)",
        category="Tiện ích",
        icon="grid",
        route_path="/(app)",
        route_params={"section": "tools"},
        nav_breadcrumb="Menu (☰) góc trên trái → Công cụ khác",
        summary="Nơi tập trung các tiện ích mở rộng sắp ra mắt của Picare (Quét mã QR nội bộ, Chấm công, Tính công tác phí, Biểu mẫu, Tra cứu tài sản).",
        steps=(
            "Mở **Menu (☰)** góc trên trái → chọn **Công cụ khác** (`/(app)?section=tools`).",
            "Hiện 5 tiện ích mở rộng đang hiển thị trạng thái **Sắp ra mắt** và sẽ lần lượt kích hoạt ở các bản cập nhật tới.",
        ),
        keywords=(
            "cong cu khac",
            "tien ich",
            "cham cong",
            "bang cong",
            "quet ma qr",
            "tra cuu tai san",
            "cong tac phi",
        ),
    ),

    # ── 9. All 12 Settings, Security, Safety & Legal Screens ────────────────
    MobileScreenSpec(
        screen_id="settings_main",
        title="Cài đặt ứng dụng",
        category="Cài đặt",
        icon="settings",
        route_path="/(app)/settings",
        route_params=None,
        nav_breadcrumb="Menu (☰) góc trên trái → Cài đặt (cuối menu)",
        summary="Quản lý Chế độ tối (Dark Mode), Thông báo, Tin nhắn, Lịch, Mật khẩu, Face ID, 2FA, Thiết bị, Tài khoản đã chặn, Xóa tài khoản và Trợ giúp.",
        steps=(
            "Mở **Menu (☰)** góc trên trái → kéo xuống cuối chọn **Cài đặt** (`/(app)/settings`).",
            "Tại đây bạn có thể gạt bật/tắt nhanh **Chế độ tối** hoặc **Face ID / Touch ID**, hay mở từng mục bảo mật, thông báo, hỗ trợ và **Đăng xuất**.",
        ),
        keywords=(
            "cai dat",
            "settings",
            "che do toi",
            "dark mode",
            "giao dien toi",
            "dang xuat",
            "log out",
        ),
    ),
    MobileScreenSpec(
        screen_id="settings_biometric",
        title="Cài đặt Face ID / Touch ID / Vân tay",
        category="Bảo mật",
        icon="fingerprint",
        route_path="/(app)/settings/biometric",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Face ID / Touch ID",
        summary="Bật khóa ứng dụng bằng sinh trắc học, chọn thời gian tự khóa (Ngay lập tức / 1 / 5 / 15 phút), bảo vệ ký duyệt tài chính và mở phòng chat bảo mật.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → mục Bảo mật → Face ID / Touch ID / Vân tay** (`/(app)/settings/biometric`).",
            "Bật **Khoá ứng dụng bằng Face ID/Touch ID**, chọn **Thời gian tự động khoá**, bật thêm **Xác thực khi ký duyệt tài chính** hoặc **Mở khoá tin nhắn bảo mật**, rồi bấm **Thử xác thực ngay** để kiểm tra.",
        ),
        keywords=(
            "face id",
            "touch id",
            "van tay",
            "sinh trac hoc",
            "khoa ung dung",
            "khoa app",
            "biometric",
        ),
        cta_label="Cài đặt Face ID",
    ),
    MobileScreenSpec(
        screen_id="settings_password",
        title="Đổi mật khẩu tài khoản",
        category="Bảo mật",
        icon="key-round",
        route_path="/(app)/settings/password",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Mật khẩu",
        summary="Đổi mật khẩu đăng nhập Picare Office và tuỳ chọn tự động đăng xuất tất cả thiết bị khác.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bảo mật → Mật khẩu** (`/(app)/settings/password`).",
            "Nhập mật khẩu hiện tại, mật khẩu mới và xác nhận; bật **Giữ đăng nhập trên thiết bị này** nếu muốn buộc các thiết bị khác đăng xuất ngay.",
        ),
        keywords=(
            "doi mat khau",
            "mat khau",
            "password",
            "quen mat khau",
            "cap nhat mat khau",
        ),
        cta_label="Đổi mật khẩu",
    ),
    MobileScreenSpec(
        screen_id="settings_two_factor",
        title="Xác thực 2 lớp (2FA & OTP)",
        category="Bảo mật",
        icon="shield-check",
        route_path="/(app)/settings/two-factor",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Xác thực 2FA",
        summary="Liên kết ứng dụng Authenticator (mã 6 chữ số TOTP), tạo 8 mã khôi phục dự phòng và bật/tắt OTP Email khi đăng nhập từ IP lạ.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bảo mật → Xác thực 2FA** (`/(app)/settings/two-factor`).",
            "Xác thực bằng Face ID/Mật khẩu để **Liên kết ứng dụng Authenticator**, lưu lại 8 **Mã khôi phục dự phòng**, và tuỳ chọn bật **OTP Email khi IP lạ**.",
        ),
        keywords=(
            "2fa",
            "xac thuc 2 lop",
            "xac thuc hai yeu to",
            "authenticator",
            "ma khoi phuc",
            "otp ip la",
            "bao mat 2 lop",
        ),
        cta_label="Cài đặt 2FA",
    ),
    MobileScreenSpec(
        screen_id="settings_devices",
        title="Quản lý thiết bị & IP tin cậy",
        category="Bảo mật",
        icon="smartphone",
        route_path="/(app)/settings/devices",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Quản lý thiết bị",
        summary="Xem thiết bị đang đăng nhập, đăng xuất từ xa từng máy hoặc tất cả thiết bị khác, thu hồi IP tin cậy và xem nhật ký bảo mật.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bảo mật → Quản lý thiết bị** (`/(app)/settings/devices`).",
            "Kiểm tra mục **Thiết bị khác** để thu hồi từng máy hoặc bấm **Đăng xuất tất cả thiết bị khác**; xem và thu hồi **IP tin cậy** hoặc kiểm tra **Nhật ký bảo mật gần đây**.",
        ),
        keywords=(
            "quan ly thiet bi",
            "dang xuat thiet bi khac",
            "mat dien thoai",
            "ip tin cay",
            "nhat ky bao mat",
            "phien dang nhap",
            "devices",
        ),
        cta_label="Quản lý thiết bị",
    ),
    MobileScreenSpec(
        screen_id="settings_notifications",
        title="Cài đặt Thông báo & Giờ yên lặng",
        category="Cài đặt",
        icon="bell-ring",
        route_path="/(app)/settings/notifications",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Thông báo",
        summary="Bật/tắt thông báo đẩy, âm thanh, rung, ẩn nội dung màn hình khóa, hẹn khung Không làm phiền (Quiet Hours) và cấu hình từng nhóm thông báo.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Thông báo** (`/(app)/settings/notifications`).",
            "Tuỳ chỉnh thông báo đẩy, âm thanh/rung, **Không làm phiền (Quiet Hours)** và bật/tắt chi tiết từng nhóm (Chat 1-1, Nhóm, @nhắc, Cuộc gọi, Phê duyệt, Tasks, Cuộc họp, Nghỉ phép, Pisocial...).",
        ),
        keywords=(
            "cai dat thong bao",
            "tat thong bao",
            "khong lam phien",
            "quiet hours",
            "gio yen lang",
            "am thanh thong bao",
            "an noi dung man hinh khoa",
        ),
        cta_label="Cài đặt Thông báo",
    ),
    MobileScreenSpec(
        screen_id="settings_messages",
        title="Cài đặt Tin nhắn & Cuộc gọi",
        category="Cài đặt",
        icon="message-square",
        route_path="/(app)/settings/messages",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Tin nhắn",
        summary="Chỉnh quyền riêng tư chat (trạng thái online, đã xem, đang nhập), tự tải ảnh/video, cỡ chữ khung chat và chất lượng video gọi nhóm.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Tin nhắn** (`/(app)/settings/messages`).",
            "Tuỳ chỉnh **Hiển thị trạng thái hoạt động**, **Gửi trạng thái đã xem**, **Cỡ chữ khung chat**, tự tải ảnh/video, **Chất lượng video** và **Tự tắt micro khi vào gọi nhóm**.",
        ),
        keywords=(
            "cai dat tin nhan",
            "tat da xem",
            "an trang thai hoat dong",
            "co chu khung chat",
            "chat luong video goi",
            "tu tai anh video",
        ),
        cta_label="Cài đặt Tin nhắn",
    ),
    MobileScreenSpec(
        screen_id="settings_calendar",
        title="Cài đặt Lịch & Chế độ ngày nghỉ",
        category="Cài đặt",
        icon="calendar-cog",
        route_path="/(app)/settings/calendar",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Lịch",
        summary="Cài đặt tự động đổi giao diện tối vào ngày nghỉ, tạm yên lặng thông báo khi nghỉ phép, lớp ngày lễ/sự kiện và khung giờ làm việc.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Lịch** (`/(app)/settings/calendar`).",
            "Tuỳ chỉnh chế độ tự động theo ngày nghỉ, **Tạm yên lặng thông báo công việc khi nghỉ**, ngày bắt đầu tuần, nhắc lịch mặc định và các lớp hiển thị lịch.",
        ),
        keywords=(
            "cai dat lich",
            "ngay nghi",
            "gio lam viec",
            "nhac lich mac dinh",
            "ngay bat dau tuan",
        ),
        cta_label="Cài đặt Lịch",
    ),
    MobileScreenSpec(
        screen_id="settings_blocked_users",
        title="Tài khoản đã chặn",
        category="An toàn",
        icon="user-x",
        route_path="/(app)/settings/blocked-users",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Tài khoản đã chặn",
        summary="Xem danh sách tài khoản bạn đã chặn trên Chat/Pisocial/Pimory và bấm Bỏ chặn tài khoản bất kỳ lúc nào.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bảo mật → Tài khoản đã chặn** (`/(app)/settings/blocked-users`).",
            "Chạm **Bỏ chặn tài khoản** cạnh tên người dùng nếu muốn khôi phục lại tương tác.",
        ),
        keywords=(
            "tai khoan da chan",
            "bo chan",
            "chan nguoi dung",
            "blocked users",
            "danh sach chan",
        ),
        cta_label="Tài khoản đã chặn",
    ),
    MobileScreenSpec(
        screen_id="settings_delete_account",
        title="Yêu cầu Xóa tài khoản",
        category="Bảo mật",
        icon="trash-2",
        route_path="/(app)/settings/delete-account",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Bảo mật → Xóa tài khoản",
        summary="Xem rõ tác động dữ liệu (khóa đăng nhập tức thì, ẩn danh hồ sơ sau 7 ngày, chứng từ kế toán/HR lưu 5–10 năm theo luật) và gửi yêu cầu xóa tài khoản.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bảo mật → Xóa tài khoản** (`/(app)/settings/delete-account`).",
            "Đọc kỹ tóm tắt tác động, chọn lý do, xác thực mật khẩu và bật **Tôi hiểu và đồng ý xóa** trước khi xác nhận.",
        ),
        keywords=(
            "xoa tai khoan",
            "huy tai khoan",
            "delete account",
            "xoa du lieu ca nhan",
        ),
        cta_label="Xóa tài khoản",
    ),
    MobileScreenSpec(
        screen_id="settings_help",
        title="Bạn cần trợ giúp & Gửi yêu cầu IT",
        category="Hỗ trợ",
        icon="help-circle",
        route_path="/(app)/settings/help",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Cài đặt → Chính sách & Hỗ trợ → Bạn cần trợ giúp",
        summary="Tra cứu câu hỏi thường gặp (FAQ) và gửi phiếu hỗ trợ kỹ thuật / báo lỗi / đề xuất tính năng trực tiếp cho đội ngũ IT Picare.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Bạn cần trợ giúp** (`/(app)/settings/help`).",
            "Xem mục Câu hỏi thường gặp (FAQ) hoặc gửi yêu cầu hỗ trợ theo nhóm (*Báo lỗi kỹ thuật, Tài khoản & Bảo mật, Đề xuất tính năng, Nhân sự & Văn phòng*) và theo dõi trạng thái xử lý ngay trên màn hình.",
        ),
        keywords=(
            "tro giup",
            "bao loi",
            "bao loi ky thuat",
            "gui ticket",
            "ho tro it",
            "faq",
            "de xuat tinh nang",
            "lien he it",
        ),
        cta_label="Mở Trợ giúp IT",
    ),
    MobileScreenSpec(
        screen_id="settings_about",
        title="Giới thiệu ứng dụng Picare Office",
        category="Hỗ trợ",
        icon="info",
        route_path="/(app)/settings/about",
        route_params=None,
        nav_breadcrumb="Menu (☰) → Giới thiệu (hoặc Cài đặt → Giới thiệu ứng dụng)",
        summary="Xem phiên bản ứng dụng, thông tin chẩn đoán kỹ thuật (sao chép gửi IT), kiến trúc bảo mật và liên kết văn bản pháp lý.",
        steps=(
            "Mở **Menu (☰) → Giới thiệu** (hoặc **Cài đặt → Giới thiệu ứng dụng**, route `/(app)/settings/about`).",
            "Có nút **Sao chép toàn bộ thông tin chẩn đoán để gửi IT** khi cần hỗ trợ kỹ thuật.",
        ),
        keywords=(
            "gioi thieu ung dung",
            "phien ban app",
            "thong tin chan doan",
            "about app",
        ),
    ),
    MobileScreenSpec(
        screen_id="legal_terms",
        title="Điều khoản sử dụng (Phiên bản 2.1)",
        category="Pháp lý",
        icon="file-text",
        route_path="/legal",
        route_params={"type": "terms"},
        nav_breadcrumb="Menu (☰) → Cài đặt → Điều khoản dịch vụ",
        summary="Toàn văn 12 điều quy định sử dụng Picare Office, chữ ký điện tử, bảo mật thông tin và Điều 5 về Trợ lý AI Picare Intelligence.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Điều khoản dịch vụ** (`/legal?type=terms`; nhảy thẳng điều khoản AI tại `/legal?type=terms&section=ai-terms`).",
        ),
        keywords=(
            "dieu khoan su dung",
            "dieu khoan dich vu",
            "dieu khoan ai",
            "terms",
            "quy dinh su dung app",
        ),
        cta_label="Xem Điều khoản",
    ),
    MobileScreenSpec(
        screen_id="legal_privacy",
        title="Chính sách quyền riêng tư & Minh bạch AI",
        category="Pháp lý",
        icon="shield",
        route_path="/legal",
        route_params={"type": "privacy", "section": "ai-privacy"},
        nav_breadcrumb="Menu (☰) → Cài đặt → Chính sách quyền riêng tư (hoặc Menu ⋯ trong AI Chat)",
        summary="Chi tiết dữ liệu thu thập theo Nghị định 13/2023/NĐ-CP, giải thích từng quyền thiết bị và Mục 7 về xử lý dữ liệu AI qua Google Gemini API.",
        steps=(
            "Vào **Menu (☰) → Cài đặt → Chính sách quyền riêng tư** (`/legal?type=privacy`), hoặc bấm thẳng **Quyền riêng tư AI** ngay dưới khung chat Picare AI (`/legal?type=privacy&section=ai-privacy`).",
        ),
        keywords=(
            "chinh sach quyen rieng tu",
            "quyen rieng tu",
            "quyen rieng tu ai",
            "minh bach ai",
            "nghi dinh 13",
            "privacy",
            "bao mat du lieu ai",
        ),
        cta_label="Xem Quyền riêng tư",
    ),
)


# ============================================================================
# Intent Detection & Precision Matching
# ============================================================================

_HOW_TO_OR_LOCATION_CUES: tuple[str, ...] = (
    "o dau",
    "cho nao",
    "nam o dau",
    "vao dau",
    "vao muc nao",
    "mo o dau",
    "tim o dau",
    "bam vao dau",
    "bam cho nao",
    "lam sao de",
    "lam sao tao",
    "lam sao bat",
    "lam sao tat",
    "lam sao doi",
    "lam sao xem",
    "lam sao gui",
    "lam sao vao",
    "lam sao xoa",
    "lam sao chan",
    "lam sao bo chan",
    "cach tao",
    "cach bat",
    "cach tat",
    "cach doi",
    "cach dung",
    "cach su dung",
    "cach mo",
    "cach xem",
    "cach gui",
    "cach xoa",
    "cach chan",
    "huong dan su dung",
    "huong dan dung",
    "huong dan thao tac",
    "huong dan tao",
    "huong dan bat",
    "huong dan vao",
    "huong dan",
    "chuc nang nao",
    "tinh nang nao",
    "co nhung chuc nang gi",
    "co nhung tinh nang gi",
    "app co gi",
    "app nay co gi",
    "app picare",
    "picare office mobile",
    "trong app",
    "tren app",
    "tren dien thoai",
    "man hinh nao",
    "cac man hinh",
    "route cua",
    "route nao",
    "duong dan man hinh",
    "mo giup",
    "mo man hinh",
    "mo trang",
    "di toi man hinh",
    "chuyen toi man hinh",
    "nhay toi",
)

# High-precision direct app-feature queries (even without explicit "ở đâu")
_DIRECT_APP_FEATURE_CUES: tuple[str, ...] = (
    "pinote o dau",
    "face id",
    "touch id",
    "xac thuc 2fa",
    "bat 2fa",
    "doi mat khau",
    "quan ly thiet bi",
    "dang xuat thiet bi",
    "tai khoan da chan",
    "bo chan tai khoan",
    "xoa tai khoan",
    "gui ticket",
    "bao loi ky thuat",
    "quiet hours",
    "khong lam phien",
    "phong chat bao mat",
    "che do toi",
    "dark mode",
    "dieu khoan su dung",
    "chinh sach quyen rieng tu",
    "quyen rieng tu ai",
    "cam nang tai chinh",
    "tao don nghi phep",
    "gui don nghi phep",
    "don nghi phep o dau",
    "tao don chi phi",
    "don chi phi o dau",
    "tao binh chon",
    "chinh sua trang ca nhan",
    "pisocial",
    "pimory",
    "cong cu khac",
    "onboarding 5 buoc",
    "kich hoat tai khoan",
)

# Queries clearly asking for live business numbers or direct AI execution (NOT app usage guide!)
_BUSINESS_DATA_EXCLUSION_CUES: tuple[str, ...] = (
    "doanh thu",
    "ton kho",
    "can date",
    "fefo",
    "tiktok_finance",
    "take-rate",
    "von luu dong",
    "working capital",
    "danh gia suc khoe tai chinh",
    "kiem toan tai chinh",
    "so du tai khoan ngan hang",
    "vietcombank",
    "acb",
    "techcombank",
    "bgt-20",
    "apr-th-",
    "apr-pic-",
    "sku ",
    "hasaki",
    "watsons",
    "guardian",
    "ma tran quyet dinh",
    "ton quy",
    "cong no",
    "tuoi no",
    "cho duyet",
    "duyet phieu chi",
    "giao viec cho",
    "chi dao phong",
)

_APP_OVERVIEW_CUES: tuple[str, ...] = (
    "tat ca man hinh",
    "cac man hinh",
    "nhung man hinh nao",
    "man hinh nao",
    "cac chuc nang trong app",
    "cac tinh nang trong app",
    "co nhung chuc nang",
    "chuc nang chinh",
    "co nhung tinh nang",
    "app co nhung gi",
    "huong dan su dung app",
    "huong dan su dung picare office",
    "tong quan app",
    "cau truc thanh dieu huong",
    "cau truc dieu huong",
    "danh sach route",
    "cac route",
    "gioi thieu app picare",
)


@dataclass(frozen=True)
class MobileAppGuideResult:
    active: bool = False
    is_overview: bool = False
    matched_screens: tuple[MobileScreenSpec, ...] = ()
    blocked_screens: tuple[MobileScreenSpec, ...] = ()
    nav_cards: tuple[dict[str, Any], ...] = ()
    snapshot_text: str = ""
    directive_text: str = ""


def detect_mobile_app_guide_intent(message: str) -> bool:
    """Return True when the user is asking how to navigate/use Picare Office Mobile."""
    folded = _fold_vn(message)
    if not folded or len(folded) < 4:
        return False

    has_how_or_loc = any(cue in folded for cue in _HOW_TO_OR_LOCATION_CUES)
    has_direct_feature = any(cue in folded for cue in _DIRECT_APP_FEATURE_CUES)
    has_overview = any(cue in folded for cue in _APP_OVERVIEW_CUES)

    if has_overview:
        return True

    # Guard against live business analytics / CFO audits / competitor questions
    if any(b in folded for b in _BUSINESS_DATA_EXCLUSION_CUES) and not has_how_or_loc:
        return False

    if has_direct_feature:
        return True

    if has_how_or_loc:
        # Verify it touches at least one known app screen/feature concept
        for spec in MOBILE_APP_SCREENS:
            if any(kw in folded for kw in spec.keywords):
                return True
        if any(
            w in folded
            for w in (
                "app",
                "man hinh",
                "route",
                "menu",
                "dock",
                "sidebar",
                "picare office",
                "tinh nang",
                "chuc nang",
            )
        ):
            return True

    return False


def _score_screen(folded_query: str, spec: MobileScreenSpec) -> float:
    score = 0.0
    folded_title = _fold_vn(spec.title)
    if folded_title and folded_title in folded_query:
        score += 12.0
    if spec.route_path.lower() in folded_query:
        score += 15.0

    for kw in spec.keywords:
        if kw in folded_query:
            # Prefer longer, more specific multi-word Vietnamese phrases
            word_bonus = min(4.0, len(kw.split()) * 1.4)
            score += 4.5 + word_bonus

    # Token overlap tie-breaker for partial natural phrasing
    q_tokens = {t for t in re.findall(r"[a-z0-9_]+", folded_query) if len(t) >= 3}
    if q_tokens:
        spec_tokens = {
            t
            for kw in spec.keywords
            for t in re.findall(r"[a-z0-9_]+", kw)
            if len(t) >= 3
        }
        overlap = len(q_tokens & spec_tokens)
        if overlap >= 2:
            score += overlap * 1.1

    return score


def _to_nav_card(spec: MobileScreenSpec) -> dict[str, Any]:
    return {
        "kind": "app_nav_card",
        "screen_id": spec.screen_id,
        "title": spec.title,
        "category": spec.category,
        "icon": spec.icon,
        "route_path": spec.route_path,
        "route_params": dict(spec.route_params) if spec.route_params else None,
        "nav_breadcrumb": spec.nav_breadcrumb,
        "summary": spec.summary,
        "cta_label": spec.cta_label,
    }


def resolve_mobile_app_guide(
    message: str,
    *,
    effective_role: CanonicalRole,
    max_cards: int = 3,
) -> MobileAppGuideResult:
    """Resolve matching Mobile screens, RBAC restrictions, 1-tap nav cards, and grounding snapshot."""
    if not detect_mobile_app_guide_intent(message):
        return MobileAppGuideResult()

    folded = _fold_vn(message)
    is_overview = any(cue in folded for cue in _APP_OVERVIEW_CUES)

    if is_overview:
        allowed_all = [s for s in MOBILE_APP_SCREENS if effective_role in s.allowed_roles]
        blocked_all = [s for s in MOBILE_APP_SCREENS if effective_role not in s.allowed_roles]
        featured_ids = (
            ("home", "chat_list", "ai_chat")
            if effective_role == "intern"
            else ("home", "finance_overview", "ai_chat")
            if effective_role in FINANCE_OVERVIEW_ROLES
            else ("home", "tasks_home", "pinote_board")
        )
        featured = [s for s in allowed_all if s.screen_id in featured_ids][:max_cards]
        cards = tuple(_to_nav_card(s) for s in featured if s.navigable)

        lines = [
            f"TỔNG QUAN HỆ THỐNG MÀN HÌNH & ROUTE PICARE OFFICE MOBILE (Vai trò hiện tại: `{effective_role}`):",
            "- Thanh Dock 5 nút dưới cùng: **Trang chủ** (`/(app)?tab=home`: gồm 3 tab Tổng quan / Pimory_v2 / Pisocial) · **Tin nhắn** (`/(app)?tab=chat`) · **Picare Intelligence** (`/(app)/ai-chat`) · **Lịch** (`/(app)?tab=calendar`) · **Cá nhân** (`/(app)?tab=profile`).",
            "- Các phân hệ & màn hình tài khoản này ĐƯỢC PHÉP sử dụng:",
        ]
        for s in allowed_all:
            params_str = (
                "?" + "&".join(f"{k}={v}" for k, v in s.route_params.items())
                if s.route_params
                else ""
            )
            lines.append(
                f"  • **{s.title}** (`{s.route_path}{params_str}`) — Đường vào: {s.nav_breadcrumb}. {s.summary}"
            )
        if blocked_all:
            lines.append(
                "- Các phân hệ KHÔNG hiển thị cho vai trò hiện tại (KHÔNG hướng dẫn mở hoặc cấp thẻ điều hướng): "
                + ", ".join(s.title for s in blocked_all[:10])
                + "."
            )

        directive = (
            "\n\nHƯỚNG DẪN TRẢ LỜI VỀ PICARE OFFICE MOBILE: Trình bày gọn gàng theo nhóm chức năng "
            "(Thanh Dock, Menu ☰, Cài đặt/Bảo mật), dùng ĐÚNG tên màn hình và nút tiếng Việt như trong "
            "`<picare_mobile_app_guide>` (KHÔNG bịa tên nút hay route không tồn tại). "
            "Nếu người dùng hỏi đúng route kỹ thuật thì ghi kèm route chính xác; nếu chỉ hỏi cách dùng "
            "thì hướng dẫn thao tác tự nhiên thân thiện và nhắc họ có thể bấm trực tiếp thẻ **Mở màn hình** bên dưới."
        )
        return MobileAppGuideResult(
            active=True,
            is_overview=True,
            matched_screens=tuple(featured),
            blocked_screens=tuple(blocked_all),
            nav_cards=cards,
            snapshot_text="\n".join(lines),
            directive_text=directive,
        )

    scored: list[tuple[float, MobileScreenSpec]] = []
    for spec in MOBILE_APP_SCREENS:
        sc = _score_screen(folded, spec)
        if sc >= 4.5:
            scored.append((sc, spec))
    scored.sort(key=lambda pair: pair[0], reverse=True)

    # Keep top candidates close to best match (avoid unrelated noise)
    top_candidates: list[MobileScreenSpec] = []
    if scored:
        best_score = scored[0][0]
        for sc, spec in scored[:5]:
            if sc >= max(4.5, best_score * 0.45):
                top_candidates.append(spec)

    if not top_candidates:
        # Fallback to overview snapshot if user asked a generic app question ("app dùng sao")
        fallback_ids = ("home", "chat_list", "pinote_board")
        fallback_specs = [
            s
            for s in MOBILE_APP_SCREENS
            if s.screen_id in fallback_ids and effective_role in s.allowed_roles and s.navigable
        ][:max_cards]
        return MobileAppGuideResult(
            active=True,
            is_overview=False,
            matched_screens=tuple(fallback_specs),
            nav_cards=tuple(_to_nav_card(s) for s in fallback_specs),
            snapshot_text=(
                "CẤU TRÚC ĐIỀU HƯỚNG CHUNG PICARE OFFICE MOBILE:\n"
                "- Thanh Dock dưới cùng (5 nút): Trang chủ (Tổng quan / Pimory_v2 / Pisocial), Tin nhắn, "
                "Picare Intelligence (AI), Lịch, Cá nhân.\n"
                "- Nút Menu (☰) góc trên trái: Tổng quan Tài chính (CEO/Admin/Finance), Đơn chi phí, Kế hoạch, "
                "Tasks, Cuộc họp, Đơn nghỉ phép, Pinote, Thành viên, Thực tập sinh (HR/Admin/CEO), Tuyển dụng, "
                "Công cụ khác, Cài đặt, Giới thiệu và Đăng xuất.\n"
                "- Góc trên phải Trang chủ: biểu tượng Chuông Thông báo (`/(app)/notifications`)."
            ),
            directive_text=(
                "\n\nHƯỚNG DẪN TRẢ LỜI VỀ PICARE OFFICE MOBILE: Dựa đúng vào `<picare_mobile_app_guide>` "
                "và tài liệu KB để hướng dẫn ngắn gọn, chính xác tên màn hình/nút tiếng Việt trên app."
            ),
        )

    allowed_hits = [s for s in top_candidates if effective_role in s.allowed_roles]
    blocked_hits = [s for s in top_candidates if effective_role not in s.allowed_roles]

    cards = tuple(_to_nav_card(s) for s in allowed_hits[:max_cards] if s.navigable)

    lines = [
        f"HƯỚNG DẪN MÀN HÌNH & ROUTE PICARE OFFICE MOBILE (Vai trò hiện tại: `{effective_role}`):"
    ]
    for s in allowed_hits[:4]:
        params_str = (
            "?" + "&".join(f"{k}={v}" for k, v in s.route_params.items())
            if s.route_params
            else ""
        )
        lines.append(f"\n### {s.title}")
        lines.append(f"- Route chuẩn: `{s.route_path}{params_str}`")
        lines.append(f"- Đường dẫn thao tác: {s.nav_breadcrumb}")
        lines.append(f"- Chức năng: {s.summary}")
        lines.append("- Các bước thực hiện:")
        for i, st in enumerate(s.steps, start=1):
            lines.append(f"  {i}. {st}")

    for b in blocked_hits[:3]:
        lines.append(f"\n### [GIỚI HẠN PHÂN QUYỀN] {b.title}")
        lines.append(
            f"- Trạng thái với vai trò `{effective_role}`: KHÔNG ĐƯỢC PHÉP TRUY CẬP."
        )
        if b.role_restriction_note:
            lines.append(f"- Giải thích cho người dùng: {b.role_restriction_note}")

    if blocked_hits and not allowed_hits:
        directive = (
            "\n\nHƯỚNG DẪN PHÂN QUYỀN MÀN HÌNH MOBILE: Màn hình người dùng đang hỏi hiện bị ẩn / "
            "giới hạn với vai trò của họ (`"
            f"{effective_role}`). Hãy giải thích lịch sự, rõ ràng dựa đúng vào mục `[GIỚI HẠN PHÂN QUYỀN]` "
            "trong `<picare_mobile_app_guide>` và gợi ý cách phối hợp thay thế phù hợp (KHÔNG hướng dẫn vượt quyền "
            "và KHÔNG nói có nút mở màn hình đó bên dưới)."
        )
    else:
        has_cards_hint = (
            " Hệ thống đã đính kèm sẵn thẻ **Mở màn hình 1 chạm** ngay bên dưới câu trả lời — "
            "hãy nhắc ngắn gọn ở cuối rằng người dùng có thể bấm trực tiếp thẻ bên dưới để đi tới màn hình ngay."
            if cards
            else ""
        )
        directive = (
            "\n\nHƯỚNG DẪN TRẢ LỜI VỀ PICARE OFFICE MOBILE: Hướng dẫn rõ ràng từng bước dựa ĐÚNG trên "
            "`<picare_mobile_app_guide>` (đúng tên nút, tab, menu tiếng Việt trên app, tuyệt đối không bịa nút "
            "hay đường dẫn sai). Chỉ in mã route kỹ thuật (ví dụ `/(app)/...`) nếu người dùng hỏi về route/kỹ thuật "
            "hoặc khi hữu ích; bình thường ưu tiên đường dẫn nút trực quan (`Menu (☰) → ...`)."
            f"{has_cards_hint}"
        )

    return MobileAppGuideResult(
        active=True,
        is_overview=False,
        matched_screens=tuple(allowed_hits[:4]),
        blocked_screens=tuple(blocked_hits[:3]),
        nav_cards=cards,
        snapshot_text="\n".join(lines),
        directive_text=directive,
    )
