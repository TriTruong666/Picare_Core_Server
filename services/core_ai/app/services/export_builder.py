from __future__ import annotations

import csv
import io
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from xml.sax.saxutils import escape as xml_escape

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

_VN_TZ = UTC
_VN_OFFSET = timedelta(hours=7)

_INVALID_SHEET_NAME_RE = re.compile(r"[\\/*?:\[\]]+")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`|\*[^*\n]+\*)")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*•]\s+(.+?)\s*$")
_ORDERED_RE = re.compile(r"^\s*(\d+[.)])\s+(.+?)\s*$")
_HR_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$")
_VN_CURRENCY_RE = re.compile(
    r"^\s*([+-]?\d{1,3}(?:\.\d{3})+(?:,\d+)?|[+-]?\d+(?:,\d+)?)\s*(?:vnđ|vnd|đ|₫)?\s*$",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"^\s*([+-]?\d+(?:[.,]\d+)?)\s*%\s*$")
_NON_ADDITIVE_COL_HINTS = (
    "%",
    "tỷ lệ",
    "ty le",
    "tăng trưởng",
    "tang truong",
    "đơn giá",
    "don gia",
    "giá bán",
    "gia ban",
    "biên",
    "margin",
    "mã",
    "code",
    "sku",
    "tháng",
    "ngày",
    "năm",
    "stt",
    "trạng thái",
    "tỷ trọng",
    "hệ số",
    "điểm",
    "score",
)

DEFAULT_ORG_NAME = "CÔNG TY TNHH PICARE VIỆT NAM"
NATIONAL_MOTTO_TOP = "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"
NATIONAL_MOTTO_BOTTOM = "Độc lập - Tự do - Hạnh phúc"


def _vn_now() -> datetime:
    return datetime.now(UTC) + _VN_OFFSET


def build_default_doc_meta(
    *,
    document_type: str = "business_report",
    doc_number: str | None = None,
    include_motto: bool = True,
    include_signature: bool | None = None,
    signer_left: str = "NGƯỜI LẬP BIỂU",
    signer_right: str = "BAN GIÁM ĐỐC",
    author_bot: str = "Picare AI",
) -> dict[str, Any]:
    now = _vn_now()
    is_admin = document_type == "administrative"
    resolved_sig = is_admin if include_signature is None else include_signature
    resolved_num = doc_number or f"Số: {now.strftime('%d%m/%Y')}/PIC"
    return {
        "organization": DEFAULT_ORG_NAME,
        "national_motto_top": NATIONAL_MOTTO_TOP,
        "national_motto_bottom": NATIONAL_MOTTO_BOTTOM,
        "doc_number": resolved_num,
        "issue_place_date": (
            f"TP. Hồ Chí Minh, ngày {now.day:02d} tháng {now.month:02d} năm {now.year}"
        ),
        "document_type": document_type,
        "include_motto": include_motto,
        "include_signature": resolved_sig,
        "signer_left": signer_left,
        "signer_right": signer_right,
        "author_bot": author_bot,
    }


def _resolve_doc_meta(card: dict[str, Any]) -> dict[str, Any]:
    raw = card.get("doc_meta")
    base = build_default_doc_meta()
    if isinstance(raw, dict):
        base.update({k: v for k, v in raw.items() if v is not None})
    return base


def _sanitize_sheet_name(raw: str, used: set[str]) -> str:
    cleaned = _INVALID_SHEET_NAME_RE.sub("_", (raw or "Sheet").strip())
    cleaned = cleaned.strip("'").strip() or "Sheet"
    base = cleaned[:31]
    candidate = base
    idx = 2
    while candidate.lower() in used:
        suffix = f"_{idx}"
        candidate = f"{base[: 31 - len(suffix)]}{suffix}"
        idx += 1
    used.add(candidate.lower())
    return candidate


def _parse_cell_value_and_format(val: Any, col_name: str = "") -> tuple[Any, str | None]:
    """Convert raw Python/Markdown values into native Excel types + display formats."""
    if val is None:
        return "", None
    if isinstance(val, bool):
        return val, None
    if isinstance(val, int):
        col_low = col_name.lower()
        currency_keys = (
            "vnđ",
            "vnd",
            "doanh thu",
            "giá trị",
            "tiền",
            "ngân sách",
            "chi phí",
        )
        if any(k in col_low for k in currency_keys):
            return val, '#,##0" ₫"'
        return val, "#,##0"
    if isinstance(val, float):
        col_low = col_name.lower()
        if "%" in col_low or "tỷ lệ" in col_low:
            if abs(val) > 1.0:
                return round(val / 100.0, 4), "0.0%"
            return val, "0.0%"
        if abs(val - round(val)) < 1e-6:
            return int(round(val)), "#,##0"
        return val, "#,##0.00"

    text = str(val).strip()
    if not text:
        return "", None
    # Preserve real Excel formulas
    if text.startswith("=") and len(text) > 2:
        return text, "#,##0"

    # Parse percentage strings e.g. "+31,29%" or "12.5%"
    pct_match = _PERCENT_RE.match(text)
    if pct_match:
        try:
            num = float(pct_match.group(1).replace(",", ".")) / 100.0
            return num, "0.0%"
        except ValueError:
            return text, None

    # Parse Vietnamese currency / grouped numbers e.g. "14.721.905.465 VNĐ"
    cur_match = _VN_CURRENCY_RE.match(text)
    if cur_match and (
        "." in cur_match.group(1)
        or "," in cur_match.group(1)
        or any(tok in text.lower() for tok in ("vnđ", "vnd", "₫"))
    ):
        raw_num = cur_match.group(1).replace(".", "").replace(",", ".")
        try:
            parsed = float(raw_num)
            has_vnd = any(tok in text.lower() for tok in ("vnđ", "vnd", "₫"))
            if abs(parsed - round(parsed)) < 1e-6:
                return int(round(parsed)), ('#,##0" ₫"' if has_vnd else "#,##0")
            return parsed, ('#,##0.00" ₫"' if has_vnd else "#,##0.00")
        except ValueError:
            return text, None

    return text, None


def _is_additive_column(col_name: str) -> bool:
    low = col_name.lower()
    return not any(h in low for h in _NON_ADDITIVE_COL_HINTS)


# ============================================================================
# 1. Markdown AST Parser (shared cleanly by DOCX & PDF builders)
# ============================================================================
@dataclass
class _MdBlock:
    kind: str  # heading | paragraph | bullet | ordered | blockquote | table | hr
    level: int = 0
    text: str = ""
    prefix: str = ""
    columns: list[str] | None = None
    rows: list[list[str]] | None = None


def _strip_duplicate_header_lines(markdown: str) -> str:
    """Remove redundant plain-text Quốc hiệu / Tiêu ngữ lines if LLM wrote them manually."""
    lines = markdown.splitlines()
    cleaned: list[str] = []
    skip_budget = 8
    for line in lines:
        low = line.strip().lower()
        if skip_budget > 0 and (
            "cộng hòa xã hội chủ nghĩa việt nam" in low
            or "cộng hoà xã hội chủ nghĩa việt nam" in low
            or "độc lập - tự do - hạnh phúc" in low
            or "độc lập – tự do – hạnh phúc" in low
        ):
            skip_budget -= 1
            continue
        if line.strip():
            skip_budget = max(0, skip_budget - 1)
        cleaned.append(line)
    return "\n".join(cleaned).strip()


def _sanitize_document_subtitle(raw_desc: Any) -> str:
    """Drop generic file-type boilerplate or 'Quốc hiệu & Tiêu ngữ Picare' from document body."""
    desc = str(raw_desc or "").strip()
    if not desc:
        return ""
    low = desc.lower()
    if any(
        token in low
        for token in (
            "quốc hiệu",
            "tiêu ngữ",
            "word / pdf",
            "bảng tính excel",
            "văn bản hành chính",
            "tài liệu & báo cáo",
            "báo cáo & tài liệu",
        )
    ):
        return ""
    return desc


def _parse_markdown_blocks(markdown: str) -> list[_MdBlock]:
    text = _strip_duplicate_header_lines(markdown or "")
    if not text:
        return []
    lines = text.splitlines()
    blocks: list[_MdBlock] = []
    i = 0
    in_code_block = False
    code_lines: list[str] = []

    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()

        if stripped.startswith("```"):
            if in_code_block:
                if code_lines:
                    blocks.append(_MdBlock(kind="blockquote", text="\n".join(code_lines)))
                code_lines = []
                in_code_block = False
            else:
                in_code_block = True
            i += 1
            continue

        if in_code_block:
            code_lines.append(raw)
            i += 1
            continue

        if not stripped:
            i += 1
            continue

        if _HR_RE.match(stripped):
            blocks.append(_MdBlock(kind="hr"))
            i += 1
            continue

        # Markdown Table
        if i + 1 < len(lines) and "|" in stripped and _MD_TABLE_SEP_RE.match(lines[i + 1].strip()):
            cols = [
                c.strip().strip("*").strip("`")
                for c in stripped.strip("|").split("|")
            ]
            cols = [c for c in cols if c]
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines):
                row_line = lines[j].strip()
                if not row_line or "|" not in row_line:
                    break
                cells = [
                    c.strip().replace("<br>", "\n").replace("<br/>", "\n")
                    for c in row_line.strip("|").split("|")
                ]
                if cells and any(cell for cell in cells):
                    padded = cells + [""] * max(0, len(cols) - len(cells))
                    rows.append(padded[: len(cols)])
                j += 1
            if cols:
                blocks.append(_MdBlock(kind="table", columns=cols, rows=rows))
            i = j
            continue

        h_match = _HEADING_RE.match(stripped)
        if h_match:
            blocks.append(
                _MdBlock(
                    kind="heading",
                    level=len(h_match.group(1)),
                    text=h_match.group(2).strip().strip("*"),
                )
            )
            i += 1
            continue

        if stripped.startswith(">"):
            quote_lines = [stripped.lstrip(">").strip()]
            j = i + 1
            while j < len(lines) and lines[j].strip().startswith(">"):
                quote_lines.append(lines[j].strip().lstrip(">").strip())
                j += 1
            blocks.append(_MdBlock(kind="blockquote", text=" ".join(q for q in quote_lines if q)))
            i = j
            continue

        b_match = _BULLET_RE.match(raw)
        if b_match:
            blocks.append(_MdBlock(kind="bullet", text=b_match.group(1).strip()))
            i += 1
            continue

        o_match = _ORDERED_RE.match(raw)
        if o_match:
            blocks.append(
                _MdBlock(
                    kind="ordered",
                    prefix=o_match.group(1),
                    text=o_match.group(2).strip(),
                )
            )
            i += 1
            continue

        # Merge contiguous plain paragraph lines
        para_lines = [stripped]
        j = i + 1
        while j < len(lines):
            nxt = lines[j].strip()
            if (
                not nxt
                or nxt.startswith("#")
                or nxt.startswith(">")
                or nxt.startswith("```")
                or _HR_RE.match(nxt)
                or _BULLET_RE.match(lines[j])
                or _ORDERED_RE.match(lines[j])
                or (
                    j + 1 < len(lines)
                    and "|" in nxt
                    and _MD_TABLE_SEP_RE.match(lines[j + 1].strip())
                )
            ):
                break
            para_lines.append(nxt)
            j += 1
        blocks.append(_MdBlock(kind="paragraph", text=" ".join(para_lines)))
        i = j

    return blocks


def _parse_inline_runs(text: str) -> list[tuple[str, bool, bool, bool]]:
    """Split inline markdown into `(text, bold, italic, code)` tuples."""
    parts: list[tuple[str, bool, bool, bool]] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            parts.append((text[pos : match.start()], False, False, False))
        token = match.group(0)
        if (token.startswith("**") and token.endswith("**")) or (
            token.startswith("__") and token.endswith("__")
        ):
            parts.append((token[2:-2], True, False, False))
        elif token.startswith("`") and token.endswith("`"):
            parts.append((token[1:-1], False, False, True))
        elif token.startswith("*") and token.endswith("*"):
            parts.append((token[1:-1], False, True, False))
        else:
            parts.append((token, False, False, False))
        pos = match.end()
    if pos < len(text):
        parts.append((text[pos:], False, False, False))
    return parts or [(text, False, False, False)]


def _inline_to_rl_markup(text: str) -> str:
    """Convert inline markdown safely into ReportLab XML markup."""
    out: list[str] = []
    for chunk, bold, italic, code in _parse_inline_runs(text):
        escaped = xml_escape(chunk).replace("\n", "<br/>")
        if bold:
            out.append(f"<b>{escaped}</b>")
        elif italic:
            out.append(f"<i>{escaped}</i>")
        elif code:
            out.append(f'<font color="#1E3A8A">{escaped}</font>')
        else:
            out.append(escaped)
    return "".join(out)


# ============================================================================
# 2. Excel (.xlsx) Builder via openpyxl (Real formulas + Picare Banner)
# ============================================================================
def build_xlsx_bytes(
    sheets: list[dict[str, Any]],
    *,
    card: dict[str, Any] | None = None,
) -> bytes:
    """Build a polished multi-sheet .xlsx workbook with real Excel formulas & Picare header."""
    normalized_sheets = sheets or [
        {"name": "Tong_Hop", "columns": ["Thông tin"], "rows": [["Không có dữ liệu bảng"]]}
    ]
    doc_meta = _resolve_doc_meta(card) if card else None
    doc_title = str((card or {}).get("title") or "")

    wb = Workbook()
    default_ws = wb.active
    if default_ws is not None:
        wb.remove(default_ws)

    used_names: set[str] = set()
    thin_border_side = Side(style="thin", color="D1D5DB")
    top_total_side = Side(style="thin", color="1F2937")
    bottom_total_side = Side(style="double", color="1F2937")
    cell_border = Border(
        left=thin_border_side,
        right=thin_border_side,
        top=thin_border_side,
        bottom=thin_border_side,
    )
    total_border = Border(
        left=thin_border_side,
        right=thin_border_side,
        top=top_total_side,
        bottom=bottom_total_side,
    )
    header_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    zebra_fill = PatternFill(start_color="F9FAFB", end_color="F9FAFB", fill_type="solid")
    total_fill = PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid")

    header_font = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10.5, color="111827")
    total_font = Font(name="Calibri", size=10.5, bold=True, color="111827")
    org_font = Font(name="Calibri", size=11, bold=True, color="111827")
    motto_font = Font(name="Calibri", size=9.5, italic=True, color="4B5563")
    title_font = Font(name="Calibri", size=12, bold=True, color="111827")

    for raw_sheet in normalized_sheets[:10]:
        name = _sanitize_sheet_name(str(raw_sheet.get("name") or "Data"), used_names)
        columns = [str(c) for c in (raw_sheet.get("columns") or [])]
        raw_rows = raw_sheet.get("rows") or []
        rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in raw_rows]
        col_count = max(len(columns), max((len(r) for r in rows), default=0), 1)

        ws = wb.create_sheet(title=name)
        ws.views.sheetView[0].showGridLines = True

        header_row_idx = 1
        if doc_meta is not None:
            ws.cell(row=1, column=1, value=doc_meta["organization"]).font = org_font
            if col_count >= 2 and doc_meta.get("include_motto", True):
                right_cell = ws.cell(
                    row=1,
                    column=col_count,
                    value=f"{doc_meta['national_motto_top']} — {doc_meta['national_motto_bottom']}",
                )
                right_cell.font = motto_font
                right_cell.alignment = Alignment(horizontal="right", vertical="center")
            ws.row_dimensions[1].height = 20

            title_text = doc_title or name
            ws.cell(row=2, column=1, value=title_text).font = title_font
            if col_count >= 2:
                ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=col_count)
            ws.row_dimensions[2].height = 22

            meta_line = f"{doc_meta['doc_number']} · {doc_meta['issue_place_date']}"
            ws.cell(row=3, column=1, value=meta_line).font = motto_font
            ws.row_dimensions[3].height = 17
            header_row_idx = 5

        col_widths: list[float] = [13.0] * col_count
        if columns:
            for c_idx, col_name in enumerate(columns, start=1):
                cell = ws.cell(row=header_row_idx, column=c_idx, value=col_name)
                cell.font = header_font
                cell.fill = header_fill
                cell.border = cell_border
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                col_widths[c_idx - 1] = max(
                    col_widths[c_idx - 1], min(44.0, len(col_name) + 6.0)
                )
            ws.row_dimensions[header_row_idx].height = 26
            ws.freeze_panes = f"A{header_row_idx + 1}"

        data_start_row = header_row_idx + (1 if columns else 0)
        numeric_col_counts = [0] * col_count
        has_existing_total = False

        for r_offset, row in enumerate(rows):
            excel_row = data_start_row + r_offset
            first_label = str(row[0] if row else "").strip().lower()
            is_row_total = first_label.startswith(("tổng", "tong", "total", "cộng"))
            if is_row_total and r_offset == len(rows) - 1:
                has_existing_total = True

            for c_idx in range(1, col_count + 1):
                raw_val = row[c_idx - 1] if c_idx - 1 < len(row) else None
                col_label = columns[c_idx - 1] if c_idx - 1 < len(columns) else ""
                val, num_fmt = _parse_cell_value_and_format(raw_val, col_label)
                cell = ws.cell(row=excel_row, column=c_idx, value=val)
                cell.font = total_font if is_row_total else body_font
                cell.border = total_border if is_row_total else cell_border
                if is_row_total:
                    cell.fill = total_fill
                elif r_offset % 2 == 1:
                    cell.fill = zebra_fill

                if isinstance(val, (int, float)) or (isinstance(val, str) and val.startswith("=")):
                    numeric_col_counts[c_idx - 1] += 1
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                    if num_fmt:
                        cell.number_format = num_fmt
                else:
                    cell.alignment = Alignment(
                        horizontal="left", vertical="center", wrap_text=len(str(val)) > 36
                    )
                col_widths[c_idx - 1] = max(
                    col_widths[c_idx - 1],
                    min(46.0, len(str(raw_val or "")) + 4.0),
                )
            ws.row_dimensions[excel_row].height = 20

        # Auto-append live =SUM(...) formula row for additive numeric columns
        data_end_row = data_start_row + len(rows) - 1
        additive_cols = [
            c_idx
            for c_idx in range(2, col_count + 1)
            if len(rows) >= 2
            and not has_existing_total
            and numeric_col_counts[c_idx - 1] >= max(2, len(rows) // 2)
            and _is_additive_column(columns[c_idx - 1] if c_idx - 1 < len(columns) else "")
        ]
        if additive_cols:
            sum_row = data_end_row + 1
            lbl_cell = ws.cell(row=sum_row, column=1, value="Tổng cộng")
            lbl_cell.font = total_font
            lbl_cell.fill = total_fill
            lbl_cell.border = total_border
            lbl_cell.alignment = Alignment(horizontal="left", vertical="center")
            for c_idx in range(2, col_count + 1):
                cell = ws.cell(row=sum_row, column=c_idx)
                cell.font = total_font
                cell.fill = total_fill
                cell.border = total_border
                if c_idx in additive_cols:
                    col_letter = get_column_letter(c_idx)
                    cell.value = f"=SUM({col_letter}{data_start_row}:{col_letter}{data_end_row})"
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                    sample_fmt = ws.cell(row=data_start_row, column=c_idx).number_format
                    cell.number_format = sample_fmt if sample_fmt != "General" else "#,##0"
            ws.row_dimensions[sum_row].height = 22

        for c_idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(c_idx)].width = round(width, 1)

        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ============================================================================
# 3. Word (.docx) Builder via python-docx (Quốc hiệu & Tiêu ngữ Nghị định 30)
# ============================================================================
def _docx_set_table_borders(
    table: Any,
    *,
    border_color: str = "D1D5DB",
    none: bool = False,
) -> None:
    tbl_pr = table._tbl.tblPr
    for existing in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(existing)
    val = "none" if none else "single"
    sz = "0" if none else "4"
    borders_xml = parse_xml(
        f"<w:tblBorders {nsdecls('w')}>"
        f'<w:top w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        f'<w:left w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        f'<w:bottom w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        f'<w:right w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        f'<w:insideH w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        f'<w:insideV w:val="{val}" w:sz="{sz}" w:space="0" w:color="{border_color}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders_xml)


def _docx_set_cell_shading(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))


def _docx_set_cell_margins(
    cell: Any,
    top: int = 80,
    bottom: int = 80,
    left: int = 110,
    right: int = 110,
) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = parse_xml(
        f"<w:tcMar {nsdecls('w')}>"
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        "</w:tcMar>"
    )
    tc_pr.append(tc_mar)


def _docx_add_paragraph_bottom_border(paragraph: Any, color: str = "D1D5DB", sz: str = "6") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = parse_xml(
        f"<w:pBdr {nsdecls('w')}>"
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="4" w:color="{color}"/>'
        "</w:pBdr>"
    )
    p_pr.append(p_bdr)


def _docx_add_blockquote_style(paragraph: Any) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_pr.append(
        parse_xml(
            f"<w:pBdr {nsdecls('w')}>"
            '<w:left w:val="single" w:sz="18" w:space="8" w:color="374151"/>'
            "</w:pBdr>"
        )
    )
    p_pr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F9FAFB"/>'))


def _docx_add_page_number_field(paragraph: Any, font_name: str) -> None:
    run1 = paragraph.add_run("Trang ")
    run1.font.name = font_name
    run1.font.size = Pt(9)
    run1.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    for fld_name, trailing in (("PAGE", " / "), ("NUMPAGES", "")):
        r = paragraph.add_run()
        r.font.name = font_name
        r.font.size = Pt(9)
        r.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" {fld_name} "
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        r._r.append(fld_begin)
        r._r.append(instr)
        r._r.append(fld_end)
        if trailing:
            rt = paragraph.add_run(trailing)
            rt.font.name = font_name
            rt.font.size = Pt(9)
            rt.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)


def _docx_append_inline_runs(
    paragraph: Any,
    text: str,
    *,
    font_name: str,
    font_size_pt: float = 12.0,
    base_color: RGBColor = RGBColor(0x11, 0x18, 0x27),
) -> None:
    for chunk, bold, italic, code in _parse_inline_runs(text):
        run = paragraph.add_run(chunk)
        run.font.name = "Consolas" if code else font_name
        run.font.size = Pt(font_size_pt - 1.0 if code else font_size_pt)
        run.bold = bold
        run.italic = italic
        run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A) if code else base_color


def _docx_render_table(
    doc: Any,
    *,
    columns: list[str],
    rows: list[list[Any]],
    font_name: str,
) -> None:
    if not columns:
        return
    tbl = doc.add_table(rows=1 + len(rows), cols=len(columns))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = True
    _docx_set_table_borders(tbl, border_color="D1D5DB", none=False)

    # Header row (repeat across pages)
    hdr_row = tbl.rows[0]
    tr_pr = hdr_row._tr.get_or_add_trPr()
    tr_pr.append(parse_xml(f"<w:tblHeader {nsdecls('w')}/>"))
    tr_pr.append(parse_xml(f"<w:cantSplit {nsdecls('w')}/>"))
    for idx, col in enumerate(columns):
        cell = hdr_row.cells[idx]
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _docx_set_cell_shading(cell, "1F2937")
        _docx_set_cell_margins(cell, top=90, bottom=90, left=100, right=100)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(str(col))
        r.font.name = font_name
        r.font.size = Pt(10)
        r.bold = True
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for r_idx, row in enumerate(rows):
        row_obj = tbl.rows[r_idx + 1]
        row_obj._tr.get_or_add_trPr().append(parse_xml(f"<w:cantSplit {nsdecls('w')}/>"))
        padded = list(row) + [""] * max(0, len(columns) - len(row))
        for c_idx, cell_val in enumerate(padded[: len(columns)]):
            cell = row_obj.cells[c_idx]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if r_idx % 2 == 1:
                _docx_set_cell_shading(cell, "F9FAFB")
            _docx_set_cell_margins(cell, top=70, bottom=70, left=100, right=100)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            is_num = isinstance(cell_val, (int, float))
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if is_num else WD_ALIGN_PARAGRAPH.LEFT
            formatted = _md_escape_cell(cell_val).replace("\\|", "|")
            _docx_append_inline_runs(
                p,
                formatted,
                font_name=font_name,
                font_size_pt=10.0,
            )

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(6)


def build_docx_bytes(
    *,
    card: dict[str, Any],
    assistant_content: str,
) -> bytes:
    """Build an official Vietnamese Word (.docx) document with Quốc hiệu & Tiêu ngữ."""
    doc_meta = _resolve_doc_meta(card)
    font_name = "Times New Roman"

    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(1.8)

    normal_style = cast(Any, doc.styles["Normal"])
    normal_style.font.name = font_name
    normal_style.font.size = Pt(12)
    normal_style.font.color.rgb = RGBColor(0x11, 0x18, 0x27)

    # Footer with organization name & page numbers
    footer_tbl = section.footer.add_table(rows=1, cols=2, width=Cm(16.7))
    _docx_set_table_borders(footer_tbl, none=True)
    fl = footer_tbl.rows[0].cells[0].paragraphs[0]
    fl.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fl_r = fl.add_run(f"{doc_meta['organization']} · Tài liệu nội bộ")
    fl_r.font.name = font_name
    fl_r.font.size = Pt(9)
    fl_r.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
    fr = footer_tbl.rows[0].cells[1].paragraphs[0]
    fr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _docx_add_page_number_field(fr, font_name)

    # 1. Official Quốc hiệu & Tiêu ngữ 2-column header (Nghị định 30/2020/NĐ-CP)
    if doc_meta.get("include_motto", True):
        motto_tbl = doc.add_table(rows=1, cols=2)
        motto_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        motto_tbl.autofit = False
        _docx_set_table_borders(motto_tbl, none=True)

        left_cell, right_cell = motto_tbl.rows[0].cells[0], motto_tbl.rows[0].cells[1]
        left_cell.width = Cm(7.4)
        right_cell.width = Cm(9.3)
        _docx_set_cell_margins(left_cell, top=20, bottom=40, left=20, right=60)
        _docx_set_cell_margins(right_cell, top=20, bottom=40, left=60, right=20)

        p_org = left_cell.paragraphs[0]
        p_org.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_org.paragraph_format.space_after = Pt(2)
        r_org = p_org.add_run(str(doc_meta["organization"]))
        r_org.font.name = font_name
        r_org.font.size = Pt(11.5)
        r_org.bold = True

        p_rule_l = left_cell.add_paragraph()
        p_rule_l.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_rule_l.paragraph_format.space_before = Pt(0)
        p_rule_l.paragraph_format.space_after = Pt(4)
        rl_run = p_rule_l.add_run("──────────")
        rl_run.font.name = font_name
        rl_run.font.size = Pt(9)
        rl_run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)

        p_num = left_cell.add_paragraph()
        p_num.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_num.paragraph_format.space_after = Pt(0)
        r_num = p_num.add_run(str(doc_meta["doc_number"]))
        r_num.font.name = font_name
        r_num.font.size = Pt(11)
        r_num.italic = True

        p_m1 = right_cell.paragraphs[0]
        p_m1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_m1.paragraph_format.space_after = Pt(1)
        r_m1 = p_m1.add_run(str(doc_meta["national_motto_top"]))
        r_m1.font.name = font_name
        r_m1.font.size = Pt(11.5)
        r_m1.bold = True

        p_m2 = right_cell.add_paragraph()
        p_m2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_m2.paragraph_format.space_before = Pt(0)
        p_m2.paragraph_format.space_after = Pt(2)
        r_m2 = p_m2.add_run(str(doc_meta["national_motto_bottom"]))
        r_m2.font.name = font_name
        r_m2.font.size = Pt(12)
        r_m2.bold = True

        p_rule_r = right_cell.add_paragraph()
        p_rule_r.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_rule_r.paragraph_format.space_before = Pt(0)
        p_rule_r.paragraph_format.space_after = Pt(4)
        rr_run = p_rule_r.add_run("────────────────")
        rr_run.font.name = font_name
        rr_run.font.size = Pt(9)
        rr_run.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)

        p_date = right_cell.add_paragraph()
        p_date.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_date.paragraph_format.space_after = Pt(0)
        r_date = p_date.add_run(str(doc_meta["issue_place_date"]))
        r_date.font.name = font_name
        r_date.font.size = Pt(11)
        r_date.italic = True

        sp = doc.add_paragraph()
        sp.paragraph_format.space_after = Pt(6)

    # 2. Document Title & Subtitle
    title = str(card.get("title") or "Tài liệu Picare Việt Nam").strip()
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(4)
    p_title.paragraph_format.space_after = Pt(4)
    r_title = p_title.add_run(title)
    r_title.font.name = font_name
    r_title.font.size = Pt(15)
    r_title.bold = True
    r_title.font.color.rgb = RGBColor(0x11, 0x18, 0x27)

    desc = _sanitize_document_subtitle(card.get("description"))
    if desc:
        p_sub = doc.add_paragraph()
        p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_sub.paragraph_format.space_before = Pt(0)
        p_sub.paragraph_format.space_after = Pt(10)
        r_sub = p_sub.add_run(desc)
        r_sub.font.name = font_name
        r_sub.font.size = Pt(11)
        r_sub.italic = True
        r_sub.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)

    # 3. Render Markdown Body
    body_text = str(card.get("document_markdown") or assistant_content or "").strip()
    blocks = _parse_markdown_blocks(body_text)
    has_inline_tables = any(b.kind == "table" for b in blocks)

    for idx, blk in enumerate(blocks):
        # Skip duplicate top H1 if it matches document title
        if (
            idx == 0
            and blk.kind == "heading"
            and blk.level == 1
            and blk.text.strip().lower() == title.lower()
        ):
            continue

        if blk.kind == "heading":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(12 if blk.level <= 2 else 8)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            size = {1: 14.0, 2: 13.0, 3: 12.0}.get(blk.level, 11.5)
            r = p.add_run(blk.text)
            r.font.name = font_name
            r.font.size = Pt(size)
            r.bold = True
            r.font.color.rgb = RGBColor(0x11, 0x18, 0x27)
        elif blk.kind == "paragraph":
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.25
            _docx_append_inline_runs(p, blk.text, font_name=font_name, font_size_pt=12.0)
        elif blk.kind == "bullet":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.75)
            p.paragraph_format.first_line_indent = Cm(-0.35)
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.2
            b_run = p.add_run("•  ")
            b_run.font.name = font_name
            b_run.font.size = Pt(12)
            _docx_append_inline_runs(p, blk.text, font_name=font_name, font_size_pt=12.0)
        elif blk.kind == "ordered":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.85)
            p.paragraph_format.first_line_indent = Cm(-0.45)
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.2
            o_run = p.add_run(f"{blk.prefix} ")
            o_run.font.name = font_name
            o_run.font.size = Pt(12)
            o_run.bold = True
            _docx_append_inline_runs(p, blk.text, font_name=font_name, font_size_pt=12.0)
        elif blk.kind == "blockquote":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            p.paragraph_format.right_indent = Cm(0.3)
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.2
            _docx_add_blockquote_style(p)
            _docx_append_inline_runs(
                p,
                blk.text,
                font_name=font_name,
                font_size_pt=11.0,
                base_color=RGBColor(0x37, 0x41, 0x51),
            )
        elif blk.kind == "hr":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(6)
            _docx_add_paragraph_bottom_border(p)
        elif blk.kind == "table" and blk.columns:
            _docx_render_table(
                doc,
                columns=blk.columns,
                rows=blk.rows or [],
                font_name=font_name,
            )

    # 4. Append DB appendix tables if present & not already embedded in markdown
    sheets = card.get("sheets") or []
    if sheets and not has_inline_tables:
        p_app = doc.add_paragraph()
        p_app.paragraph_format.space_before = Pt(12)
        p_app.paragraph_format.space_after = Pt(6)
        p_app.paragraph_format.keep_with_next = True
        r_app = p_app.add_run("Phụ lục bảng số liệu đối soát")
        r_app.font.name = font_name
        r_app.font.size = Pt(13)
        r_app.bold = True
        for sheet in sheets:
            cols = [str(c) for c in (sheet.get("columns") or [])]
            rows = sheet.get("rows") or []
            if not cols:
                continue
            p_sh = doc.add_paragraph()
            p_sh.paragraph_format.space_before = Pt(6)
            p_sh.paragraph_format.space_after = Pt(3)
            p_sh.paragraph_format.keep_with_next = True
            r_sh = p_sh.add_run(str(sheet.get("name") or "Bảng dữ liệu"))
            r_sh.font.name = font_name
            r_sh.font.size = Pt(11.5)
            r_sh.bold = True
            _docx_render_table(doc, columns=cols, rows=rows, font_name=font_name)

    # 5. Signature block for administrative documents
    if doc_meta.get("include_signature", False):
        sp_sig = doc.add_paragraph()
        sp_sig.paragraph_format.space_before = Pt(10)
        sig_tbl = doc.add_table(rows=1, cols=2)
        sig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _docx_set_table_borders(sig_tbl, none=True)
        for idx, label in enumerate((doc_meta["signer_left"], doc_meta["signer_right"])):
            cell = sig_tbl.rows[0].cells[idx]
            p_l = cell.paragraphs[0]
            p_l.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_l.paragraph_format.space_after = Pt(2)
            r_l = p_l.add_run(str(label))
            r_l.font.name = font_name
            r_l.font.size = Pt(11.5)
            r_l.bold = True
            p_hint = cell.add_paragraph()
            p_hint.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_hint.paragraph_format.space_after = Pt(42)
            r_h = p_hint.add_run("(Ký, ghi rõ họ tên)")
            r_h.font.name = font_name
            r_h.font.size = Pt(10.5)
            r_h.italic = True
            r_h.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ============================================================================
# 4. PDF (.pdf) Builder via ReportLab + Vietnamese Unicode TTF Fonts
# ============================================================================
_PDF_FONT_FAMILY_REGISTERED: str | None = None

_FONT_CANDIDATE_FAMILIES: tuple[tuple[str, str, str, str, str], ...] = (
    # Docker Debian (fonts-liberation — Times New Roman metric equivalent + full Vietnamese)
    (
        "PicareSerif",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-BoldItalic.ttf",
    ),
    # Docker Debian fallback (fonts-dejavu-core — full Vietnamese)
    (
        "PicareSans",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf",
    ),
    # macOS dev (Times New Roman — full Vietnamese)
    (
        "PicareTimesMac",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Italic.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman Bold Italic.ttf",
    ),
    # macOS dev fallback (Arial — full Vietnamese)
    (
        "PicareArialMac",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Italic.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf",
    ),
)


def _ensure_vn_pdf_fonts() -> tuple[str, str, str, str]:
    """Register Vietnamese-capable TTF font family once and return (reg, bold, italic, bi)."""
    global _PDF_FONT_FAMILY_REGISTERED
    if _PDF_FONT_FAMILY_REGISTERED is not None:
        fam = _PDF_FONT_FAMILY_REGISTERED
        return fam, f"{fam}-Bold", f"{fam}-Italic", f"{fam}-BoldItalic"

    for fam, reg_path, bold_path, italic_path, bi_path in _FONT_CANDIDATE_FAMILIES:
        if os.path.isfile(reg_path) and os.path.isfile(bold_path):
            pdfmetrics.registerFont(TTFont(fam, reg_path))
            pdfmetrics.registerFont(TTFont(f"{fam}-Bold", bold_path))
            eff_italic = italic_path if os.path.isfile(italic_path) else reg_path
            eff_bi = bi_path if os.path.isfile(bi_path) else bold_path
            pdfmetrics.registerFont(TTFont(f"{fam}-Italic", eff_italic))
            pdfmetrics.registerFont(TTFont(f"{fam}-BoldItalic", eff_bi))
            registerFontFamily(
                fam,
                normal=fam,
                bold=f"{fam}-Bold",
                italic=f"{fam}-Italic",
                boldItalic=f"{fam}-BoldItalic",
            )
            _PDF_FONT_FAMILY_REGISTERED = fam
            return fam, f"{fam}-Bold", f"{fam}-Italic", f"{fam}-BoldItalic"

    return "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"


def _pdf_build_table(
    *,
    columns: list[str],
    rows: list[list[Any]],
    avail_width: float,
    hdr_style: ParagraphStyle,
    cell_style: ParagraphStyle,
    cell_right_style: ParagraphStyle,
) -> Table:
    col_count = max(len(columns), 1)
    # Compute proportional column widths from header + sample content lengths
    weights = [max(len(str(c)), 6) for c in columns]
    for row in rows[:30]:
        for idx in range(min(len(row), col_count)):
            weights[idx] = max(weights[idx], min(38, len(str(row[idx] or ""))))
    total_w = sum(weights) or col_count
    col_widths = [max(22 * mm, avail_width * (w / total_w)) for w in weights]
    scale = avail_width / sum(col_widths)
    col_widths = [w * scale for w in col_widths]

    table_data: list[list[Any]] = [
        [Paragraph(xml_escape(str(c)), hdr_style) for c in columns]
    ]
    for row in rows:
        padded = list(row) + [""] * max(0, col_count - len(row))
        rendered_row = []
        for cell_val in padded[:col_count]:
            is_num = isinstance(cell_val, (int, float))
            formatted = _md_escape_cell(cell_val).replace("\\|", "|")
            rendered_row.append(
                Paragraph(
                    _inline_to_rl_markup(formatted),
                    cell_right_style if is_num else cell_style,
                )
            )
        table_data.append(rendered_row)

    tbl = Table(table_data, colWidths=col_widths, repeatRows=1)
    style_cmds: list[Any] = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D1D5DB")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    for r_idx in range(1, len(table_data)):
        if r_idx % 2 == 0:
            style_cmds.append(
                ("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F9FAFB"))
            )
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


def build_pdf_bytes(
    *,
    card: dict[str, Any],
    assistant_content: str,
) -> bytes:
    """Build a crisp A4 Vietnamese PDF with Quốc hiệu & Tiêu ngữ and Unicode TTF fonts."""
    doc_meta = _resolve_doc_meta(card)
    f_reg, f_bold, f_italic, _f_bi = _ensure_vn_pdf_fonts()

    buf = io.BytesIO()
    left_m, right_m, top_m, bottom_m = 20 * mm, 18 * mm, 18 * mm, 18 * mm
    avail_w = A4[0] - left_m - right_m

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=left_m,
        rightMargin=right_m,
        topMargin=top_m,
        bottomMargin=bottom_m,
        title=str(card.get("title") or "Tài liệu Picare Việt Nam"),
        author=str(doc_meta.get("organization") or DEFAULT_ORG_NAME),
    )

    s_motto_bold = ParagraphStyle(
        "MottoBold",
        fontName=f_bold,
        fontSize=10.5,
        leading=13.5,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#111827"),
    )
    s_motto_sub = ParagraphStyle(
        "MottoSub",
        fontName=f_italic,
        fontSize=9.5,
        leading=12.5,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#374151"),
    )
    s_title = ParagraphStyle(
        "DocTitle",
        fontName=f_bold,
        fontSize=14.5,
        leading=19,
        alignment=TA_CENTER,
        spaceBefore=6,
        spaceAfter=4,
        textColor=colors.HexColor("#111827"),
    )
    s_subtitle = ParagraphStyle(
        "DocSubtitle",
        fontName=f_italic,
        fontSize=10,
        leading=13.5,
        alignment=TA_CENTER,
        spaceAfter=10,
        textColor=colors.HexColor("#4B5563"),
    )
    s_h1 = ParagraphStyle(
        "H1",
        fontName=f_bold,
        fontSize=12.5,
        leading=16.5,
        spaceBefore=10,
        spaceAfter=4,
        keepWithNext=True,
        textColor=colors.HexColor("#111827"),
    )
    s_h2 = ParagraphStyle(
        "H2",
        fontName=f_bold,
        fontSize=11.5,
        leading=15,
        spaceBefore=8,
        spaceAfter=3,
        keepWithNext=True,
        textColor=colors.HexColor("#111827"),
    )
    s_h3 = ParagraphStyle(
        "H3",
        fontName=f_bold,
        fontSize=10.8,
        leading=14,
        spaceBefore=6,
        spaceAfter=2,
        keepWithNext=True,
        textColor=colors.HexColor("#1F2937"),
    )
    s_body = ParagraphStyle(
        "Body",
        fontName=f_reg,
        fontSize=10.5,
        leading=15.5,
        alignment=TA_JUSTIFY,
        spaceAfter=5,
        textColor=colors.HexColor("#111827"),
    )
    s_bullet = ParagraphStyle(
        "Bullet",
        fontName=f_reg,
        fontSize=10.5,
        leading=15,
        leftIndent=14,
        firstLineIndent=-8,
        spaceAfter=3,
        textColor=colors.HexColor("#111827"),
    )
    s_quote = ParagraphStyle(
        "Quote",
        fontName=f_italic,
        fontSize=10,
        leading=14.5,
        leftIndent=10,
        rightIndent=8,
        spaceBefore=3,
        spaceAfter=5,
        textColor=colors.HexColor("#374151"),
        backColor=colors.HexColor("#F9FAFB"),
        borderPadding=6,
    )
    s_th = ParagraphStyle(
        "TH",
        fontName=f_bold,
        fontSize=9.2,
        leading=12,
        alignment=TA_LEFT,
        textColor=colors.white,
    )
    s_td = ParagraphStyle(
        "TD",
        fontName=f_reg,
        fontSize=9.2,
        leading=12.5,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#111827"),
    )
    s_td_right = ParagraphStyle(
        "TDRight",
        parent=s_td,
        alignment=TA_RIGHT,
    )

    story: list[Any] = []

    # 1. Quốc hiệu & Tiêu ngữ header block
    if doc_meta.get("include_motto", True):
        left_html = (
            f"<b>{xml_escape(str(doc_meta['organization']))}</b><br/>"
            "<font color='#6B7280'>──────────</font><br/>"
            f"<i>{xml_escape(str(doc_meta['doc_number']))}</i>"
        )
        right_html = (
            f"<b>{xml_escape(str(doc_meta['national_motto_top']))}</b><br/>"
            f"<b>{xml_escape(str(doc_meta['national_motto_bottom']))}</b><br/>"
            "<font color='#6B7280'>────────────────</font><br/>"
            f"<i>{xml_escape(str(doc_meta['issue_place_date']))}</i>"
        )
        motto_tbl = Table(
            [[Paragraph(left_html, s_motto_bold), Paragraph(right_html, s_motto_bold)]],
            colWidths=[avail_w * 0.44, avail_w * 0.56],
        )
        motto_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 2),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(motto_tbl)
        story.append(Spacer(1, 4 * mm))

    # 2. Title & Description
    title = str(card.get("title") or "Tài liệu Picare Việt Nam").strip()
    story.append(Paragraph(xml_escape(title), s_title))
    desc = _sanitize_document_subtitle(card.get("description"))
    if desc:
        story.append(Paragraph(xml_escape(desc), s_subtitle))

    # 3. Markdown Body
    body_text = str(card.get("document_markdown") or assistant_content or "").strip()
    blocks = _parse_markdown_blocks(body_text)
    has_inline_tables = any(b.kind == "table" for b in blocks)

    for idx, blk in enumerate(blocks):
        if (
            idx == 0
            and blk.kind == "heading"
            and blk.level == 1
            and blk.text.strip().lower() == title.lower()
        ):
            continue

        if blk.kind == "heading":
            st = {1: s_h1, 2: s_h2}.get(blk.level, s_h3)
            story.append(Paragraph(_inline_to_rl_markup(blk.text), st))
        elif blk.kind == "paragraph":
            story.append(Paragraph(_inline_to_rl_markup(blk.text), s_body))
        elif blk.kind == "bullet":
            story.append(Paragraph(f"• {_inline_to_rl_markup(blk.text)}", s_bullet))
        elif blk.kind == "ordered":
            story.append(
                Paragraph(
                    f"<b>{xml_escape(blk.prefix)}</b> {_inline_to_rl_markup(blk.text)}",
                    s_bullet,
                )
            )
        elif blk.kind == "blockquote":
            story.append(Paragraph(_inline_to_rl_markup(blk.text), s_quote))
        elif blk.kind == "hr":
            story.append(Spacer(1, 2 * mm))
            story.append(
                HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#D1D5DB"))
            )
            story.append(Spacer(1, 2.5 * mm))
        elif blk.kind == "table" and blk.columns:
            story.append(Spacer(1, 1.5 * mm))
            story.append(
                _pdf_build_table(
                    columns=blk.columns,
                    rows=blk.rows or [],
                    avail_width=avail_w,
                    hdr_style=s_th,
                    cell_style=s_td,
                    cell_right_style=s_td_right,
                )
            )
            story.append(Spacer(1, 3 * mm))

    # 4. Append DB appendix tables if not already inline
    sheets = card.get("sheets") or []
    if sheets and not has_inline_tables:
        story.append(Paragraph("Phụ lục bảng số liệu đối soát", s_h1))
        for sheet in sheets:
            cols = [str(c) for c in (sheet.get("columns") or [])]
            rows = sheet.get("rows") or []
            if not cols:
                continue
            story.append(Paragraph(xml_escape(str(sheet.get("name") or "Bảng dữ liệu")), s_h3))
            story.append(
                _pdf_build_table(
                    columns=cols,
                    rows=rows,
                    avail_width=avail_w,
                    hdr_style=s_th,
                    cell_style=s_td,
                    cell_right_style=s_td_right,
                )
            )
            story.append(Spacer(1, 3 * mm))

    # 5. Signature block
    if doc_meta.get("include_signature", False):
        sig_left = (
            f"<b>{xml_escape(str(doc_meta['signer_left']))}</b><br/>"
            "<font size='9' color='#6B7280'><i>(Ký, ghi rõ họ tên)</i></font>"
        )
        sig_right = (
            f"<b>{xml_escape(str(doc_meta['signer_right']))}</b><br/>"
            "<font size='9' color='#6B7280'><i>(Ký, ghi rõ họ tên)</i></font>"
        )
        sig_tbl = Table(
            [[Paragraph(sig_left, s_motto_sub), Paragraph(sig_right, s_motto_sub)]],
            colWidths=[avail_w * 0.5, avail_w * 0.5],
        )
        sig_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 10),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 36),
                ]
            )
        )
        story.append(KeepTogether([Spacer(1, 6 * mm), sig_tbl]))

    org_footer = str(doc_meta.get("organization") or DEFAULT_ORG_NAME)

    def _draw_footer(canvas_obj: Any, doc_obj: Any) -> None:
        canvas_obj.saveState()
        canvas_obj.setStrokeColor(colors.HexColor("#E5E7EB"))
        canvas_obj.setLineWidth(0.5)
        canvas_obj.line(left_m, 13 * mm, A4[0] - right_m, 13 * mm)
        canvas_obj.setFont(f_reg, 8.5)
        canvas_obj.setFillColor(colors.HexColor("#6B7280"))
        canvas_obj.drawString(left_m, 9 * mm, f"{org_footer} · Tài liệu nội bộ")
        canvas_obj.drawRightString(A4[0] - right_m, 9 * mm, f"Trang {doc_obj.page}")
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()


# ============================================================================
# 5. CSV, Markdown & Table Extraction Helpers
# ============================================================================
def build_csv_bytes(sheets: list[dict[str, Any]], sheet_index: int = 0) -> bytes:
    """Build UTF-8 BOM CSV so Microsoft Excel displays Vietnamese diacritics cleanly."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    if sheets:
        target = sheets[min(max(sheet_index, 0), len(sheets) - 1)]
        columns = [str(c) for c in (target.get("columns") or [])]
        if columns:
            writer.writerow(columns)
        for row in target.get("rows") or []:
            if isinstance(row, (list, tuple)):
                writer.writerow(["" if v is None else v for v in row])
            else:
                writer.writerow([row])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _md_escape_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if isinstance(value, int):
        return f"{value:,}".replace(",", ".")
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def build_markdown_report_bytes(
    *,
    card: dict[str, Any],
    assistant_content: str,
) -> bytes:
    """Build a structured Markdown executive report with Quốc hiệu, Tiêu ngữ & tables."""
    doc_meta = _resolve_doc_meta(card)
    title = str(card.get("title") or "Báo cáo Picare AI")
    source_system = str(card.get("source_system") or "PICARE")
    generated_at = str(card.get("generated_at") or datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"))
    lines: list[str] = []
    if doc_meta.get("include_motto", True):
        lines.extend(
            [
                f"**{doc_meta['organization']}** | **{doc_meta['national_motto_top']}**",
                f"*{doc_meta['doc_number']}* | **{doc_meta['national_motto_bottom']}**",
                f"*{doc_meta['issue_place_date']}*",
                "",
                "---",
                "",
            ]
        )
    lines.extend(
        [
            f"# {title}",
            "",
            f"- **Nguồn dữ liệu:** {source_system}",
            f"- **Thời điểm xuất:** {generated_at}",
            "",
            "---",
            "",
        ]
    )

    body_text = str(card.get("document_markdown") or assistant_content or "").strip()
    if body_text:
        lines.extend([body_text, ""])

    sheets = card.get("sheets") or []
    if sheets and "|" not in body_text:
        lines.extend(["---", "", "## Phụ lục bảng dữ liệu đối soát", ""])
        for sheet in sheets:
            name = str(sheet.get("name") or "Bảng dữ liệu")
            columns = [str(c) for c in (sheet.get("columns") or [])]
            rows = sheet.get("rows") or []
            if not columns:
                continue
            lines.append(f"### {name}")
            lines.append("")
            lines.append("| " + " | ".join(_md_escape_cell(c) for c in columns) + " |")
            lines.append("| " + " | ".join("---" for _ in columns) + " |")
            for row in rows:
                row_vals = list(row) if isinstance(row, (list, tuple)) else [row]
                padded = row_vals + [""] * max(0, len(columns) - len(row_vals))
                lines.append(
                    "| " + " | ".join(_md_escape_cell(v) for v in padded[: len(columns)]) + " |"
                )
            lines.append("")

    return "\n".join(lines).encode("utf-8")


def extract_markdown_tables(markdown: str) -> list[dict[str, Any]]:
    """Extract GFM Markdown tables (with nearest preceding heading as sheet name)."""
    if not markdown or "|" not in markdown:
        return []

    lines = markdown.splitlines()
    sheets: list[dict[str, Any]] = []
    last_heading = ""
    i = 0
    while i < len(lines):
        header_line = lines[i].strip()
        h_match = _HEADING_RE.match(header_line)
        if h_match:
            last_heading = re.sub(r"^\d+[.)]\s*", "", h_match.group(2).strip().strip("*"))
            i += 1
            continue

        if (
            i + 1 < len(lines)
            and "|" in header_line
            and _MD_TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            columns = [
                c.strip().strip("*").strip("`")
                for c in header_line.strip("|").split("|")
            ]
            columns = [c for c in columns if c]
            rows: list[list[Any]] = []
            j = i + 2
            while j < len(lines):
                row_line = lines[j].strip()
                if not row_line or "|" not in row_line:
                    break
                raw_cells = [
                    c.strip().replace("<br>", " / ").replace("<br/>", " / ")
                    for c in row_line.strip("|").split("|")
                ]
                if len(raw_cells) >= 1 and any(cell for cell in raw_cells):
                    padded = raw_cells + [""] * max(0, len(columns) - len(raw_cells))
                    rows.append(padded[: len(columns)])
                j += 1
            if columns and rows:
                sheet_title = (
                    last_heading[:28].strip() if last_heading else f"Bang_{len(sheets) + 1}"
                )
                sheets.append(
                    {
                        "name": sheet_title,
                        "columns": columns,
                        "rows": rows[:120],
                    }
                )
                last_heading = ""
            i = j
        else:
            i += 1
    return sheets[:6]
