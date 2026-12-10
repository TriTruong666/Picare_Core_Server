from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from app.services.export_builder import build_default_doc_meta, extract_markdown_tables

DocumentFormat = Literal["docx", "pdf", "xlsx", "csv", "md"]
DocumentType = Literal["administrative", "business_report", "spreadsheet"]

_EXPLICIT_FILE_ACTION_CUES: tuple[str, ...] = (
    "tạo file",
    "tao file",
    "xuất file",
    "xuat file",
    "gen file",
    "sinh file",
    "làm file",
    "lam file",
    "tạo tài liệu",
    "tao tai lieu",
    "xuất tài liệu",
    "xuat tai lieu",
    "xuất báo cáo",
    "xuat bao cao",
    "tạo báo cáo",
    "tao bao cao",
    "tạo bảng excel",
    "tao bang excel",
    "lập bảng excel",
    "lap bang excel",
    "xuất excel",
    "xuat excel",
    "xuất xlsx",
    "xuat xlsx",
    "tạo excel",
    "tao excel",
    "tạo xlsx",
    "tao xlsx",
    "file excel",
    "xuất word",
    "xuat word",
    "xuất docx",
    "xuat docx",
    "tạo word",
    "tao word",
    "tạo docx",
    "tao docx",
    "file word",
    "file docx",
    "xuất pdf",
    "xuat pdf",
    "tạo pdf",
    "tao pdf",
    "file pdf",
    "tải file",
    "tai file",
    "tải về",
    "tai ve",
    "export",
)

_ADMINISTRATIVE_DOC_CUES: tuple[str, ...] = (
    "tờ trình",
    "to trinh",
    "biên bản",
    "bien ban",
    "quyết định",
    "quyet dinh",
    "công văn",
    "cong van",
    "thông báo",
    "thong bao",
    "đề xuất",
    "de xuat",
    "hợp đồng",
    "hop dong",
    "cam kết",
    "cam ket",
    "quy trình",
    "quy trinh",
    "quy chế",
    "quy che",
    "kế hoạch",
    "ke hoach",
    "tài liệu",
    "tai lieu",
    "văn bản",
    "van ban",
    "đơn xin",
    "don xin",
)

_DRAFTING_VERBS: tuple[str, ...] = (
    "soạn",
    "soan",
    "viết giúp",
    "viet giup",
    "lập giúp",
    "lap giup",
    "tạo giúp",
    "tao giup",
    "làm giúp",
    "lam giup",
    "lập mẫu",
    "lap mau",
    "soạn mẫu",
    "soan mau",
)

_FORMAL_ADMIN_TYPES: tuple[str, ...] = (
    "tờ trình",
    "to trinh",
    "biên bản",
    "bien ban",
    "quyết định",
    "quyet dinh",
    "công văn",
    "cong van",
    "thông báo",
    "thong bao",
    "hợp đồng",
    "hop dong",
    "cam kết",
    "cam ket",
    "đơn xin",
    "don xin",
    "đề xuất ngân sách",
    "de xuat ngan sach",
    "đề xuất chi",
    "de xuat chi",
)


@dataclass(frozen=True)
class DocumentGenerationIntent:
    requested: bool
    primary_format: DocumentFormat = "docx"
    requested_formats: tuple[DocumentFormat, ...] = ()
    document_type: DocumentType = "business_report"
    include_motto: bool = True
    include_signature: bool = False


def detect_document_generation_intent(message: str) -> DocumentGenerationIntent:
    """Detect whether the user wants a downloadable Word (.docx), PDF (.pdf), or Excel (.xlsx)."""
    lowered = " ".join((message or "").strip().lower().split())
    if not lowered:
        return DocumentGenerationIntent(requested=False)

    # Ignore meta-questions asking whether the system supports file generation
    meta_question_cues = (
        "có thể gen ra",
        "co the gen ra",
        "có tạo được",
        "co tao duoc",
        "có xuất được",
        "co xuat duoc",
        "hỗ trợ xuất",
        "ho tro xuat",
        "được chưa",
        "duoc chua",
    )
    if any(m in lowered for m in meta_question_cues) and not any(
        v in lowered for v in ("tạo giúp", "soạn giúp", "xuất giúp", "làm giúp", "tạo ngay")
    ):
        return DocumentGenerationIntent(requested=False)

    wants_docx = any(k in lowered for k in ("docx", "file word", "bản word", "word", "docs"))
    wants_pdf = "pdf" in lowered
    wants_xlsx = any(k in lowered for k in ("xlsx", "excel", "bảng tính", "bang tinh", "sheet"))
    wants_csv = "csv" in lowered

    has_explicit_file_cue = any(c in lowered for c in _EXPLICIT_FILE_ACTION_CUES)
    has_draft_admin = any(v in lowered for v in _DRAFTING_VERBS) and any(
        d in lowered for d in _ADMINISTRATIVE_DOC_CUES
    )

    if not (has_explicit_file_cue or has_draft_admin or wants_docx or wants_pdf or wants_xlsx):
        return DocumentGenerationIntent(requested=False)

    # Guard against casual mentions of "word" unless paired with document/file intent
    if (
        wants_docx
        and not has_explicit_file_cue
        and not has_draft_admin
        and "docx" not in lowered
        and "file word" not in lowered
        and "bản word" not in lowered
        and "word" in lowered
        and not any(
            k in lowered for k in ("xuất", "tạo", "soạn", "làm", "gửi", "tải", "export", "gen")
        )
    ):
        return DocumentGenerationIntent(requested=False)

    is_formal_admin = any(k in lowered for k in _FORMAL_ADMIN_TYPES)
    if wants_xlsx and not wants_docx and not wants_pdf and not is_formal_admin:
        doc_type: DocumentType = "spreadsheet"
    elif is_formal_admin:
        doc_type = "administrative"
    else:
        doc_type = "business_report"

    ordered: list[DocumentFormat] = []
    if wants_docx:
        ordered.append("docx")
    if wants_pdf:
        ordered.append("pdf")
    if wants_xlsx:
        ordered.append("xlsx")
    if wants_csv:
        ordered.append("csv")

    if not ordered:
        if doc_type == "spreadsheet":
            ordered = ["xlsx", "pdf", "docx", "csv"]
        elif doc_type == "administrative":
            ordered = ["docx", "pdf", "md"]
        else:
            ordered = ["docx", "pdf", "xlsx", "md"]

    primary: DocumentFormat = ordered[0]
    include_sig = is_formal_admin or any(
        k in lowered for k in ("ký duyệt", "ky duyet", "chữ ký", "chu ky", "trình sếp", "trinh sep")
    )
    return DocumentGenerationIntent(
        requested=True,
        primary_format=primary,
        requested_formats=tuple(ordered),
        document_type=doc_type,
        include_motto=True,
        include_signature=include_sig,
    )


def build_document_generation_directive(intent: DocumentGenerationIntent) -> str:
    """System instruction telling the LLM that DOCX/PDF/XLSX generation tool is active."""
    fmt_names = ", ".join(f".{f}" for f in intent.requested_formats) or ".docx, .pdf, .xlsx"
    extra_excel = (
        "- Vì người dùng cần file Excel (`.xlsx`), hãy trình bày số liệu thành các bảng Markdown "
        "sạch, đầy đủ cột, đặt tiêu đề `### Tên bảng` ngay phía trên mỗi bảng để công cụ tự tách "
        "thành từng sheet riêng kèm công thức `=SUM(...)` và định dạng tiền tệ VNĐ tự động.\n"
        if "xlsx" in intent.requested_formats or intent.document_type == "spreadsheet"
        else ""
    )
    extra_admin = (
        "- Văn bản thuộc nhóm hành chính/đề xuất: hãy viết chuẩn văn phong công vụ doanh nghiệp "
        "Việt Nam (Căn cứ, Mục đích, Nội dung chi tiết, Dự toán/Hạng mục dạng bảng Markdown nếu "
        "có, Kiến nghị phê duyệt). KHÔNG tự gõ lại dòng 'CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM' hay "
        "khối chữ ký bằng ký tự thô vì công cụ sẽ tự dựng Quốc hiệu, Tiêu ngữ chuẩn 2 cột và "
        "khối ký duyệt ở đầu/cuối file Word & PDF.\n"
        if intent.document_type == "administrative"
        else "- KHÔNG tự gõ lại dòng Quốc hiệu/Tiêu ngữ bằng chữ thô — công cụ sẽ tự động gắn "
        "header chuẩn **Công ty TNHH Picare Việt Nam** kèm Quốc hiệu & Tiêu ngữ vào file xuất.\n"
    )
    return (
        f"CÔNG CỤ TẠO FILE TÀI LIỆU ĐANG BẬT (`generate_document` — hỗ trợ {fmt_names}):\n"
        "- Hệ thống sẽ TỰ ĐỘNG chuyển toàn bộ nội dung phản hồi này thành thẻ tải file thật "
        "(`.docx`, `.pdf`, `.xlsx`) ngay bên dưới tin nhắn.\n"
        "- TUYỆT ĐỐI KHÔNG nói 'tôi không thể tạo file Word/PDF/Excel' hay yêu cầu người dùng tự "
        "copy sang Word.\n"
        "- Bắt đầu trực tiếp bằng tiêu đề chính `# <Tên văn bản / báo cáo rõ ràng>` rồi trình bày "
        "trọn vẹn nội dung sẵn sàng sử dụng ngay (đề mục `##`/`###`, gạch đầu dòng, bảng Markdown "
        "chuẩn — không dùng thẻ HTML thô).\n"
        + extra_admin
        + extra_excel
    )


def _slugify_filename(text: str, fallback: str = "picare_tai_lieu") -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    ascii_only = ascii_only.replace("đ", "d").replace("Đ", "D")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_only).strip("_").lower()
    return (slug[:48] or fallback)


def _extract_document_title(markdown: str, user_message: str, fallback: str) -> str:
    for line in (markdown or "").splitlines():
        cleaned = line.strip()
        if cleaned.startswith("#"):
            title = cleaned.lstrip("#").strip().strip("*").strip()
            if 4 <= len(title) <= 130:
                return title
    # Derive concise fallback title from user prompt
    short_msg = " ".join((user_message or "").strip().split())
    if short_msg:
        return short_msg[:84] + ("..." if len(short_msg) > 84 else "")
    return fallback


def build_generated_document_card(
    *,
    intent: DocumentGenerationIntent,
    message: str,
    assistant_content: str,
    bot_display_name: str,
    existing_sheets: list[dict[str, Any]] | None = None,
    source_system: str = "AI",
) -> dict[str, Any] | None:
    """Build a complete multi-format (DOCX / PDF / XLSX) Export Card for a generated document."""
    body = (assistant_content or "").strip()
    if not body:
        return None

    md_sheets = extract_markdown_tables(body)
    sheets: list[dict[str, Any]] = list(existing_sheets or [])
    if not sheets and md_sheets:
        sheets = md_sheets
    elif sheets and md_sheets and len(sheets) < 4:
        # Keep authoritative DB sheets first; append extra distinct Markdown tables if helpful
        existing_names = {str(s.get("name") or "").lower() for s in sheets}
        for ms in md_sheets:
            if str(ms.get("name") or "").lower() not in existing_names:
                sheets.append(ms)

    title = _extract_document_title(body, message, f"Tài liệu · {bot_display_name}")
    date_tag = datetime.now(UTC).strftime("%Y%m%d")
    filename_base = f"{_slugify_filename(title)}_{date_tag}"

    # Build ordered available formats with user's primary requested format first
    formats: list[DocumentFormat] = []

    def add_fmt(fmt: DocumentFormat) -> None:
        if fmt not in formats:
            formats.append(fmt)

    for req_fmt in intent.requested_formats:
        # Always allow xlsx even for narrative docs when user explicitly requested Excel
        if req_fmt == "xlsx" and not sheets:
            sheets = [
                {
                    "name": "Noi_Dung",
                    "columns": ["Mục", "Nội dung chi tiết"],
                    "rows": _markdown_to_fallback_rows(body),
                }
            ]
        add_fmt(req_fmt)

    # Always offer companion executive formats (DOCX + PDF + XLSX when tables exist + MD)
    add_fmt("docx")
    add_fmt("pdf")
    if sheets:
        add_fmt("xlsx")
        add_fmt("csv")
    add_fmt("md")

    usable_sheets = [s for s in sheets if s.get("columns") and s.get("rows")]
    first_sheet = usable_sheets[0] if usable_sheets else {"columns": [], "rows": []}
    row_count = sum(len(s.get("rows") or []) for s in usable_sheets)

    doc_meta = build_default_doc_meta(
        document_type=intent.document_type,
        include_motto=intent.include_motto,
        include_signature=intent.include_signature,
        author_bot=bot_display_name,
    )

    type_label = {
        "administrative": "Văn bản hành chính · Word / PDF",
        "spreadsheet": "Bảng tính Excel (.xlsx có công thức)",
        "business_report": "Báo cáo & Tài liệu · Word / PDF",
    }[intent.document_type]

    estimated_kb = max(
        18,
        int(round(len(body.encode("utf-8")) / 280)) + len(usable_sheets) * 6,
    )

    return {
        "kind": "export_card",
        "export_id": f"doc_{intent.document_type}_{date_tag}",
        "title": title,
        "description": type_label,
        "filename_base": filename_base,
        "source_system": source_system,
        "primary_format": intent.primary_format,
        "formats": formats,
        "row_count": row_count,
        "sheet_count": len(usable_sheets),
        "estimated_size_kb": estimated_kb,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "preview_columns": list(first_sheet.get("columns") or [])[:6],
        "preview_rows": [list(r)[:6] for r in (first_sheet.get("rows") or [])[:5]],
        "sheets": usable_sheets,
        "doc_meta": doc_meta,
    }


def _markdown_to_fallback_rows(markdown: str) -> list[list[str]]:
    rows: list[list[str]] = []
    current_section = "Tổng quan"
    for line in markdown.splitlines():
        s = line.strip()
        if not s or s.startswith("---"):
            continue
        if s.startswith("#"):
            current_section = s.lstrip("#").strip().strip("*")[:60]
        else:
            cleaned = re.sub(r"^[-*•]\s+", "", s).replace("**", "")
            rows.append([current_section, cleaned[:400]])
    return rows[:100] or [["Nội dung", markdown[:400]]]
