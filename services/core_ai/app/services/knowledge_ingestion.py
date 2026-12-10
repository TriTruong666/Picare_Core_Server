from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import re
import time
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import httpx
from google import genai
from google.genai import types
from pypdf import PdfReader
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import CanonicalRole
from app.core.config import Settings
from app.core.grpc_clients import LocalFileStorageClient, ObjectStorageClient, StorageRpcError
from app.core.telemetry import get_logger
from app.models.knowledge import (
    KbChunk,
    KbCollection,
    KbDocument,
    KbGlossaryTerm,
    KbIngestionJob,
    KbParentChunk,
)

logger = get_logger("core_ai.kb_ingestion")

_WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
_XLSX_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)

EMBEDDING_MODEL_NAME = "gemini-embedding-001"
EMBEDDING_DIM = 1536

# Common Vietnamese conversational filler words stripped when constructing OR-FTS keywords
_VI_STOPWORDS: frozenset[str] = frozenset(
    {
        "la",
        "cua",
        "va",
        "co",
        "duoc",
        "trong",
        "cho",
        "minh",
        "toi",
        "anh",
        "chi",
        "em",
        "sep",
        "con",
        "ban",
        "hoi",
        "ve",
        "noi",
        "gi",
        "nao",
        "nhu",
        "the",
        "thi",
        "khong",
        "ko",
        "cai",
        "nay",
        "do",
        "kia",
        "nhung",
        "cac",
        "mot",
        "tu",
        "den",
        "voi",
        "tai",
        "lieu",
        "file",
        "vua",
        "moi",
        "up",
        "len",
        "gui",
        "xem",
        "giup",
        "tom",
        "tat",
        "phan",
        "tich",
        "biet",
        "bao",
        "nhieu",
        "dang",
        "da",
        "se",
        "rat",
        "hay",
        "di",
        "nha",
        "nhe",
        "a",
        "o",
        "ra",
        "vao",
        "theo",
        "khi",
        "neu",
        "de",
        "ma",
        "bi",
        "vi",
        "sao",
        "can",
        "phai",
        "muon",
        "for",
        "and",
        "with",
        "about",
        "what",
    }
)


def normalize_nfc(value: str) -> str:
    """Normalize macOS NFD decomposed Vietnamese Unicode into standard NFC."""
    if not value:
        return ""
    return unicodedata.normalize("NFC", value)


def strip_accents_lower(value: str) -> str:
    nfc = normalize_nfc(value).lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", nfc)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def extract_search_keywords(query: str) -> list[str]:
    """Extract high-signal unaccented search keywords (filtering conversational stopwords)."""
    ascii_q = strip_accents_lower(query)
    raw_tokens = _TOKEN_RE.findall(ascii_q)
    seen: set[str] = set()
    keywords: list[str] = []
    for tok in raw_tokens:
        if tok in _VI_STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        keywords.append(tok)
    if not keywords:
        # Fallback to all non-empty tokens if user wrote very short words
        for tok in raw_tokens:
            if tok not in seen:
                seen.add(tok)
                keywords.append(tok)
    return keywords[:18]


@dataclass
class ParsedPage:
    page_number: int
    markdown: str
    used_ocr: bool = False
    ocr_engine: str | None = None


@dataclass
class ParsedDocumentResult:
    pages: list[ParsedPage]
    parse_engine: str
    ocr_pages_count: int = 0


@dataclass
class RetrievedKbChunk:
    chunk_id: str
    document_id: str
    document_title: str
    doc_code: str | None
    collection_slug: str
    department: str
    page_number: int | None
    section_path: str
    raw_content: str
    contextual_header: str
    score: float
    vector_score: float = 0.0
    fts_score: float = 0.0
    trgm_score: float = 0.0
    rrf_score: float = 0.0
    allowed_roles: list[str] = field(default_factory=list)


@dataclass
class HybridRetrievalDiagnostics:
    normalized_query: str
    keywords_extracted: list[str]
    has_vector_embedding: bool
    embed_ms: int
    sql_ms: int
    total_ms: int
    total_chunks_in_kb: int
    authorized_chunks_count: int
    blocked_by_rbac_count: int
    vector_hits: list[RetrievedKbChunk]
    fts_hits: list[RetrievedKbChunk]
    rrf_hits: list[RetrievedKbChunk]
    final_hits: list[RetrievedKbChunk]


def estimate_tokens(text_str: str) -> int:
    """Fast multilingual token approximation (~1.35 tokens per Vietnamese word)."""
    words = len(text_str.split())
    return max(1, int(round(words * 1.35)))


def parse_vn_date(raw: str | None) -> date | None:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _decode_text_bytes(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
        try:
            return normalize_nfc(raw_bytes.decode(enc))
        except UnicodeDecodeError:
            continue
    return normalize_nfc(raw_bytes.decode("utf-8", errors="replace"))


async def store_binary_object(
    *,
    storage_client: ObjectStorageClient | None,
    settings: Settings,
    data: bytes,
    original_name: str,
    mime_type: str,
    folder: str,
    uploaded_by: str,
    description: str = "",
) -> tuple[str, str]:
    """
    Upload binary to Private S3 via CoreS3GrpcClient, gracefully falling back to
    LocalFileStorageClient in dev if Core gRPC is temporarily offline.
    Returns `(storage_key, backend_used)`.
    """
    clean_name = normalize_nfc(original_name).strip() or "document.bin"
    if storage_client is not None:
        try:
            res = await storage_client.upload_bytes(
                data=data,
                original_name=clean_name,
                mime_type=mime_type or "application/octet-stream",
                folder=folder,
                uploaded_by=uploaded_by,
                description=description,
            )
            return res.key, settings.STORAGE_PROVIDER
        except StorageRpcError as exc:
            logger.warning(
                "s3_grpc_upload_failed_checking_fallback",
                folder=folder,
                error=str(exc)[:180],
            )
            if not settings.STORAGE_FALLBACK_LOCAL:
                raise

    local = LocalFileStorageClient(settings.LOCAL_STORAGE_DIR)
    res = await local.upload_bytes(
        data=data,
        original_name=clean_name,
        mime_type=mime_type or "application/octet-stream",
        folder=folder,
        uploaded_by=uploaded_by,
        description=description,
    )
    return res.key, "local"


async def load_binary_object(
    *,
    storage_client: ObjectStorageClient | None,
    settings: Settings,
    storage_key: str,
) -> bytes | None:
    """Download binary from S3 gRPC or LocalFileStorageClient."""
    if storage_client is not None:
        try:
            obj = await storage_client.download_bytes(storage_key)
            if obj.data:
                return obj.data
        except StorageRpcError:
            pass
    if settings.STORAGE_FALLBACK_LOCAL:
        try:
            local = LocalFileStorageClient(settings.LOCAL_STORAGE_DIR)
            obj = await local.download_bytes(storage_key)
            return obj.data
        except StorageRpcError:
            return None
    return None


_EMBED_CLIENT_POOL: dict[tuple[int, bool, str], genai.Client] = {}
_QUERY_EMBED_CACHE: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()
_QUERY_EMBED_INFLIGHT: dict[str, asyncio.Future[list[float] | None]] = {}
_QUERY_EMBED_TTL_SECONDS = 300.0
_QUERY_EMBED_MAX_ENTRIES = 512


def _get_embed_client(api_key: str, *, use_vertexai: bool) -> genai.Client:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    key = (loop_id, use_vertexai, digest)
    client = _EMBED_CLIENT_POOL.get(key)
    if client is None:
        if len(_EMBED_CLIENT_POOL) > 8:
            _EMBED_CLIENT_POOL.clear()
        client = genai.Client(
            api_key=api_key,
            vertexai=use_vertexai,
            http_options=types.HttpOptions(
                async_client_args={
                    "limits": httpx.Limits(
                        max_connections=100,
                        max_keepalive_connections=30,
                        keepalive_expiry=45.0,
                    )
                }
            ),
        )
        _EMBED_CLIENT_POOL[key] = client
    return client


async def embed_texts_gemini(
    texts: list[str],
    *,
    settings: Settings,
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> list[list[float] | None]:
    """Generate 1536-dim embeddings via pooled gemini-embedding-001 with query singleflight cache."""
    if not texts:
        return []
    api_key = settings.resolve_secret("GEMINI_API_KEY")
    if not api_key:
        return [None] * len(texts)

    # Fast-path cache + singleflight for single RETRIEVAL_QUERY embeddings (hot chat path)
    if task_type == "RETRIEVAL_QUERY" and len(texts) == 1:
        norm_text = " ".join(normalize_nfc(texts[0]).strip().split())[:4000] or " "
        cache_key = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()[:24]
        now = time.monotonic()
        cached = _QUERY_EMBED_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) <= _QUERY_EMBED_TTL_SECONDS:
            _QUERY_EMBED_CACHE.move_to_end(cache_key)
            return [cached[1]]

        existing = _QUERY_EMBED_INFLIGHT.get(cache_key)
        if existing is not None:
            vec = await asyncio.shield(existing)
            return [vec]

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[list[float] | None] = loop.create_future()
        _QUERY_EMBED_INFLIGHT[cache_key] = fut
        try:
            client = _get_embed_client(api_key.strip(), use_vertexai=settings.GEMINI_USE_VERTEXAI)
            resp = await asyncio.wait_for(
                client.aio.models.embed_content(
                    model=EMBEDDING_MODEL_NAME,
                    contents=[norm_text],  # type: ignore[arg-type]
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=EMBEDDING_DIM,
                    ),
                ),
                timeout=8.0,
            )
            embs = resp.embeddings or []
            vals = embs[0].values if embs else None
            vec = [float(v) for v in vals] if vals is not None else None
            if vec is not None:
                _QUERY_EMBED_CACHE[cache_key] = (time.monotonic(), vec)
                _QUERY_EMBED_CACHE.move_to_end(cache_key)
                while len(_QUERY_EMBED_CACHE) > _QUERY_EMBED_MAX_ENTRIES:
                    _QUERY_EMBED_CACHE.popitem(last=False)
            if not fut.done():
                fut.set_result(vec)
            return [vec]
        except Exception as exc:  # noqa: BLE001
            logger.warning("gemini_embed_query_failed", error=str(exc)[:180])
            if not fut.done():
                fut.set_result(None)
            return [None]
        finally:
            if _QUERY_EMBED_INFLIGHT.get(cache_key) is fut:
                _QUERY_EMBED_INFLIGHT.pop(cache_key, None)

    client = _get_embed_client(api_key.strip(), use_vertexai=settings.GEMINI_USE_VERTEXAI)
    results: list[list[float] | None] = []
    batch_size = 32
    for start in range(0, len(texts), batch_size):
        batch = [normalize_nfc(t)[:4000] or " " for t in texts[start : start + batch_size]]
        try:
            resp = await asyncio.wait_for(
                client.aio.models.embed_content(
                    model=EMBEDDING_MODEL_NAME,
                    contents=list(batch),  # type: ignore[arg-type]
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=EMBEDDING_DIM,
                    ),
                ),
                timeout=15.0,
            )
            embs = resp.embeddings or []
            for idx in range(len(batch)):
                vals = embs[idx].values if idx < len(embs) else None
                if vals is not None:
                    results.append([float(v) for v in vals])
                else:
                    results.append(None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gemini_embed_batch_failed", error=str(exc)[:180])
            results.extend([None] * len(batch))
    return results


def infer_smart_document_metadata(
    *,
    file_name: str,
    pages: list[ParsedPage],
) -> tuple[str, str]:
    """
    Derive a clean Vietnamese canonical title and suggested KB collection slug
    from document content + filename so messy filenames remain easily discoverable.
    """
    clean_fname = normalize_nfc(file_name)
    stem = clean_fname.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").strip()
    stem = re.sub(r"\s+", " ", stem)

    sample_text = "\n".join(pg.markdown[:1200] for pg in pages[:3]).strip()
    first_meaningful_heading = ""
    for line in sample_text.splitlines():
        cleaned_line = line.strip().strip("|").strip("#").strip("*").strip()
        if (
            not cleaned_line
            or cleaned_line.startswith("---")
            or cleaned_line.lower().startswith("sheet:")
        ):
            continue
        # Remove trailing empty markdown table delimiters
        cleaned_line = cleaned_line.split("|")[0].strip()
        if 8 <= len(cleaned_line) <= 110 and not cleaned_line.isdigit():
            first_meaningful_heading = cleaned_line
            break

    # If filename looks cryptic (mostly digits/hashes/generic words like final/scan/draft),
    # prefer the real semantic heading from the document body!
    meaningful_tokens = [
        tok
        for tok in re.findall(r"[a-zA-ZÀ-ỹ0-9]+", stem)
        if tok.lower() not in {"final", "draft", "copy", "scan", "img", "doc", "file", "new"}
        and not re.match(r"^v?\d+$", tok.lower())
    ]
    alpha_chars = sum(1 for ch in " ".join(meaningful_tokens) if ch.isalpha())
    digit_chars = sum(1 for ch in stem if ch.isdigit())
    looks_cryptic = (
        len(stem) < 6
        or alpha_chars < 6
        or (len(stem) > 0 and digit_chars / max(len(stem.replace(" ", "")), 1) >= 0.4)
    )
    if first_meaningful_heading and (looks_cryptic or len(stem) > 75):
        suggested_title = first_meaningful_heading
    else:
        suggested_title = (
            stem[:120] if stem else (first_meaningful_heading or "Tài liệu nội bộ Picare")
        )

    combined_ascii = strip_accents_lower(f"{suggested_title} {sample_text[:2500]}")
    if any(
        kw in combined_ascii
        for kw in (
            "phong van",
            "tuyen dung",
            "nhan su",
            "cham cong",
            "nghi phep",
            "thu viec",
            "hop dong lao dong",
            "thuc tap sinh",
            "noi quy",
        )
    ):
        suggested_collection = "hr-policies"
    elif any(
        kw in combined_ascii
        for kw in (
            "gia von",
            "cogs",
            "ngan sach",
            "ke toan",
            "cong no",
            "dong tien",
            "chi phi",
            "hoa don",
            "thue",
            "tai chinh",
        )
    ):
        suggested_collection = "finance-internal"
    elif any(
        kw in combined_ascii
        for kw in (
            "livestream",
            "shopee",
            "tiktok",
            "sebamed",
            "cicarelli",
            "heliocare",
            "easydew",
            "my pham",
            "duoc my pham",
            "da lieu",
            "sales",
            "b2b",
            "marketing",
            "skincare",
        )
    ):
        suggested_collection = "sales-ecom-playbook"
    else:
        suggested_collection = "company-general"

    return normalize_nfc(suggested_title), suggested_collection


def _parse_csv_to_markdown(raw_text: str, delimiter: str = ",") -> str:
    reader = csv.reader(io.StringIO(raw_text), delimiter=delimiter)
    rows = [
        [normalize_nfc(c.strip()) for c in r]
        for r in reader
        if any(cell.strip() for cell in r)
    ]
    if not rows:
        return raw_text.strip()
    # Trim trailing empty columns across all rows
    max_col = max(
        (max((idx + 1 for idx, val in enumerate(r) if val), default=0) for r in rows),
        default=1,
    )
    rows = [r[:max_col] + [""] * max(0, max_col - len(r)) for r in rows]
    headers = [c or f"Cột {i + 1}" for i, c in enumerate(rows[0])]
    lines = [
        "| " + " | ".join(h.replace("|", "\\|") for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows[1:250]:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row[:max_col]) + " |")
    return "\n".join(lines)


def _parse_docx_bytes(raw_bytes: bytes) -> ParsedDocumentResult:
    """Pure-Python OOXML .docx extractor preserving headings, paragraphs & tables."""
    blocks: list[str] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ParsedDocumentResult(
                pages=[ParsedPage(page_number=1, markdown="(Tệp DOCX trống)")],
                parse_engine="ooxml-docx-walker",
            )
        root = ET.fromstring(zf.read("word/document.xml"))
        body = root.find("w:body", _WORD_NS)
        if body is None:
            return ParsedDocumentResult(
                pages=[ParsedPage(page_number=1, markdown="(Tệp DOCX không có nội dung)")],
                parse_engine="ooxml-docx-walker",
            )

        for child in body:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                texts = [t.text or "" for t in child.findall(".//w:t", _WORD_NS) if t.text]
                para = normalize_nfc("".join(texts).strip())
                if not para:
                    continue
                p_style = child.find("./w:pPr/w:pStyle", _WORD_NS)
                style_val = (
                    p_style.attrib.get(f"{{{_WORD_NS['w']}}}val", "")
                    if p_style is not None
                    else ""
                ).lower()
                if "heading1" in style_val or style_val == "title":
                    blocks.append(f"# {para}")
                elif "heading2" in style_val:
                    blocks.append(f"## {para}")
                elif "heading3" in style_val:
                    blocks.append(f"### {para}")
                else:
                    blocks.append(para)
            elif tag == "tbl":
                table_rows: list[list[str]] = []
                for tr in child.findall("./w:tr", _WORD_NS):
                    cells: list[str] = []
                    for tc in tr.findall("./w:tc", _WORD_NS):
                        cell_text = " ".join(
                            "".join(t.text or "" for t in p.findall(".//w:t", _WORD_NS)).strip()
                            for p in tc.findall(".//w:p", _WORD_NS)
                        ).strip()
                        cells.append(normalize_nfc(cell_text).replace("|", "\\|"))
                    if any(cells):
                        table_rows.append(cells)
                if table_rows:
                    col_count = max(
                        (
                            max((idx + 1 for idx, val in enumerate(r) if val), default=0)
                            for r in table_rows
                        ),
                        default=1,
                    )
                    header = [
                        (table_rows[0][i] if i < len(table_rows[0]) else "") or f"Cột {i + 1}"
                        for i in range(col_count)
                    ]
                    md_tbl = [
                        "| " + " | ".join(header) + " |",
                        "| " + " | ".join("---" for _ in range(col_count)) + " |",
                    ]
                    for r in table_rows[1:]:
                        padded = r[:col_count] + [""] * max(0, col_count - len(r))
                        md_tbl.append("| " + " | ".join(padded) + " |")
                    blocks.append("\n".join(md_tbl))

    full_md = "\n\n".join(blocks).strip() or "(Không trích xuất được văn bản từ DOCX)"
    pages = _paginate_markdown(full_md, max_chars_per_page=2400)
    return ParsedDocumentResult(pages=pages, parse_engine="ooxml-docx-table-walker")


def _excel_col_index_from_ref(cell_ref: str) -> int | None:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    if not letters:
        return None
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _parse_xlsx_bytes(raw_bytes: bytes) -> ParsedDocumentResult:
    """Pure-Python OOXML .xlsx sheet extractor trimming empty trailing/blank columns."""
    pages: list[ParsedPage] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("s:si", _XLSX_NS):
                text_parts = [t.text or "" for t in si.findall(".//s:t", _XLSX_NS)]
                shared_strings.append(normalize_nfc("".join(text_parts)))

        sheet_titles: list[str] = []
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb_root.findall(".//s:sheets/s:sheet", _XLSX_NS):
                sheet_titles.append(
                    normalize_nfc(sh.attrib.get("name", f"Sheet {len(sheet_titles) + 1}"))
                )

        sheet_files = sorted(
            [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
            key=lambda p: int(re.sub(r"\D+", "", p) or "0"),
        )

        for idx, sheet_path in enumerate(sheet_files[:12]):
            title = sheet_titles[idx] if idx < len(sheet_titles) else f"Sheet {idx + 1}"
            sh_root = ET.fromstring(zf.read(sheet_path))
            sparse_rows: list[dict[int, str]] = []
            non_empty_cols: set[int] = set()

            for row_el in sh_root.findall(".//s:sheetData/s:row", _XLSX_NS):
                row_map: dict[int, str] = {}
                fallback_col = 0
                for c_el in row_el.findall("s:c", _XLSX_NS):
                    col_idx = _excel_col_index_from_ref(c_el.attrib.get("r", ""))
                    if col_idx is None:
                        col_idx = fallback_col
                    fallback_col = col_idx + 1

                    c_type = c_el.attrib.get("t", "")
                    val_text = ""
                    if c_type == "inlineStr":
                        val_text = "".join(t.text or "" for t in c_el.findall(".//s:t", _XLSX_NS))
                    else:
                        v_el = c_el.find("s:v", _XLSX_NS)
                        if v_el is not None and v_el.text is not None:
                            if c_type == "s":
                                try:
                                    val_text = shared_strings[int(v_el.text)]
                                except (ValueError, IndexError):
                                    val_text = v_el.text
                            else:
                                val_text = v_el.text
                    cleaned = (
                        normalize_nfc(val_text).replace("\r\n", " ").replace("\n", " ").strip()
                    )
                    cleaned = cleaned.replace("|", "\\|")
                    if cleaned:
                        row_map[col_idx] = cleaned
                        non_empty_cols.add(col_idx)
                if row_map:
                    sparse_rows.append(row_map)

            if not sparse_rows or not non_empty_cols:
                continue

            # Keep ONLY columns that actually have content (eliminates 25 blank Excel columns!)
            active_cols = sorted(non_empty_cols)[:20]
            compact_rows = [[r.get(c, "") for c in active_cols] for r in sparse_rows]
            header = [
                cell or f"Cột {i + 1}" for i, cell in enumerate(compact_rows[0])
            ]

            # Chunk tall sheets into readable pages (max ~35 rows per page so RAG chunks are crisp)
            data_rows = compact_rows[1:300]
            rows_per_page = 35
            for p_start in range(0, max(1, len(data_rows)), rows_per_page):
                slice_rows = data_rows[p_start : p_start + rows_per_page]
                part_suffix = f" (Phần {p_start // rows_per_page + 1})" if p_start > 0 else ""
                md_lines = [
                    f"## {title}{part_suffix}",
                    "",
                    "| " + " | ".join(header) + " |",
                    "| " + " | ".join("---" for _ in header) + " |",
                ]
                for r in slice_rows:
                    md_lines.append("| " + " | ".join(r) + " |")
                pages.append(ParsedPage(page_number=len(pages) + 1, markdown="\n".join(md_lines)))

    if not pages:
        pages = [ParsedPage(page_number=1, markdown="(Bảng tính Excel trống)")]
    return ParsedDocumentResult(pages=pages, parse_engine="ooxml-xlsx-compact-parser")


async def _ocr_pdf_with_gemini(
    raw_bytes: bytes,
    *,
    settings: Settings,
) -> list[ParsedPage] | None:
    """Use Gemini multimodal PDF understanding when force_ocr is enabled or PDF is scanned."""
    api_key = settings.resolve_secret("GEMINI_API_KEY")
    if not api_key or len(raw_bytes) > 15 * 1024 * 1024:
        return None
    try:
        client = genai.Client(api_key=api_key, vertexai=settings.GEMINI_USE_VERTEXAI)
        prompt = (
            "Hãy trích xuất toàn bộ nội dung tài liệu PDF này sang Markdown chuẩn tiếng Việt "
            "(kiểm tra chính tả tiếng Việt chính xác, giữ nguyên tiêu đề #, ##, ### và bảng GFM "
            "|...|). Phân tách từng trang bằng `---PAGE---`. Không bình luận thêm."
        )
        response = await client.aio.models.generate_content(
            model="gemini-flash-latest",
            contents=[
                types.Part.from_bytes(data=raw_bytes, mime_type="application/pdf"),
                prompt,
            ],
        )
        extracted = normalize_nfc((response.text or "").strip())
        if not extracted:
            return None
        raw_pages = [p.strip() for p in extracted.split("---PAGE---") if p.strip()]
        return [
            ParsedPage(
                page_number=idx,
                markdown=md,
                used_ocr=True,
                ocr_engine="Gemini Vision OCR",
            )
            for idx, md in enumerate(raw_pages, start=1)
        ]
    except Exception as exc:  # noqa: BLE001
        logger.warning("kb_pdf_gemini_ocr_failed", error=str(exc))
        return None


async def _parse_pdf_bytes(
    raw_bytes: bytes,
    *,
    force_ocr: bool,
    settings: Settings,
) -> ParsedDocumentResult:
    if force_ocr:
        ocr_pages = await _ocr_pdf_with_gemini(raw_bytes, settings=settings)
        if ocr_pages:
            return ParsedDocumentResult(
                pages=ocr_pages,
                parse_engine="pypdf + Gemini Vision OCR",
                ocr_pages_count=len(ocr_pages),
            )

    pages: list[ParsedPage] = []
    total_chars = 0
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        for idx, page in enumerate(reader.pages[:80], start=1):
            text_content = normalize_nfc((page.extract_text() or "").strip())
            total_chars += len(text_content)
            pages.append(
                ParsedPage(
                    page_number=idx,
                    markdown=text_content or f"*(Trang {idx} không có lớp văn bản nhúng)*",
                )
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("kb_pypdf_parse_failed", error=str(exc))

    # Auto-fallback to Gemini Vision OCR if scanned PDF yielded almost no text
    if total_chars < 40:
        ocr_pages = await _ocr_pdf_with_gemini(raw_bytes, settings=settings)
        if ocr_pages:
            return ParsedDocumentResult(
                pages=ocr_pages,
                parse_engine="Gemini Vision OCR (Auto-Scanned)",
                ocr_pages_count=len(ocr_pages),
            )

    if not pages:
        pages = [ParsedPage(page_number=1, markdown="(Không đọc được nội dung PDF)")]
    return ParsedDocumentResult(pages=pages, parse_engine="pypdf")


def _paginate_markdown(markdown: str, *, max_chars_per_page: int = 2400) -> list[ParsedPage]:
    nfc_md = normalize_nfc(markdown)
    if len(nfc_md) <= max_chars_per_page:
        return [ParsedPage(page_number=1, markdown=nfc_md)]
    paragraphs = nfc_md.split("\n\n")
    pages: list[ParsedPage] = []
    buf: list[str] = []
    buf_len = 0
    for para in paragraphs:
        if buf and buf_len + len(para) > max_chars_per_page:
            pages.append(ParsedPage(page_number=len(pages) + 1, markdown="\n\n".join(buf)))
            buf = [para]
            buf_len = len(para)
        else:
            buf.append(para)
            buf_len += len(para) + 2
    if buf:
        pages.append(ParsedPage(page_number=len(pages) + 1, markdown="\n\n".join(buf)))
    return pages


async def parse_uploaded_file(
    *,
    raw_bytes: bytes,
    file_name: str,
    file_ext: str,
    force_ocr: bool,
    settings: Settings,
) -> ParsedDocumentResult:
    ext = file_ext.lower().lstrip(".")
    if ext == "pdf":
        return await _parse_pdf_bytes(raw_bytes, force_ocr=force_ocr, settings=settings)
    if ext == "docx":
        return _parse_docx_bytes(raw_bytes)
    if ext == "xlsx":
        return _parse_xlsx_bytes(raw_bytes)

    decoded = _decode_text_bytes(raw_bytes).strip()
    if ext in {"csv", "tsv"}:
        md = _parse_csv_to_markdown(decoded, delimiter="\t" if ext == "tsv" else ",")
        return ParsedDocumentResult(
            pages=_paginate_markdown(md),
            parse_engine="csv-table-parser",
        )
    return ParsedDocumentResult(
        pages=_paginate_markdown(decoded or f"(Tệp {normalize_nfc(file_name)} trống)"),
        parse_engine="markdown-native",
    )


@dataclass
class _BuiltChild:
    raw_content: str
    contextual_header: str
    enriched_content: str
    page_number: int
    section_path: str
    token_count: int


@dataclass
class _BuiltParent:
    heading: str
    section_path: str
    content_md: str
    has_table: bool
    page_start: int
    page_end: int
    token_count: int
    children: list[_BuiltChild] = field(default_factory=list)


def build_parent_child_chunks(
    *,
    doc_title: str,
    pages: list[ParsedPage],
    max_child_chars: int = 1200,
) -> list[_BuiltParent]:
    """Split parsed pages into hierarchical Parent sections -> Child chunks preserving tables."""
    clean_title = normalize_nfc(doc_title)
    parents: list[_BuiltParent] = []

    for page in pages:
        lines = normalize_nfc(page.markdown).splitlines()
        cur_heading = f"Trang {page.page_number}"
        cur_lines: list[str] = []

        def flush_section(h: str, body_lines: list[str], page_no: int) -> None:
            body = "\n".join(body_lines).strip()
            if not body:
                return
            has_table = "| ---" in body or "|---" in body
            section_path = f"{clean_title} > {h}"
            parent = _BuiltParent(
                heading=h,
                section_path=section_path,
                content_md=body,
                has_table=has_table,
                page_start=page_no,
                page_end=page_no,
                token_count=estimate_tokens(body),
            )
            blocks = [b.strip() for b in body.split("\n\n") if b.strip()]
            buf: list[str] = []
            buf_len = 0
            for blk in blocks:
                if buf and buf_len + len(blk) > max_child_chars:
                    raw_c = "\n\n".join(buf)
                    ctx_h = f"[Tài liệu: {clean_title} | Mục: {h} | Trang {page_no}]"
                    parent.children.append(
                        _BuiltChild(
                            raw_content=raw_c,
                            contextual_header=ctx_h,
                            enriched_content=f"{ctx_h}\n{raw_c}",
                            page_number=page_no,
                            section_path=section_path,
                            token_count=estimate_tokens(raw_c),
                        )
                    )
                    buf = [blk]
                    buf_len = len(blk)
                else:
                    buf.append(blk)
                    buf_len += len(blk) + 2
            if buf:
                raw_c = "\n\n".join(buf)
                ctx_h = f"[Tài liệu: {clean_title} | Mục: {h} | Trang {page_no}]"
                parent.children.append(
                    _BuiltChild(
                        raw_content=raw_c,
                        contextual_header=ctx_h,
                        enriched_content=f"{ctx_h}\n{raw_c}",
                        page_number=page_no,
                        section_path=section_path,
                        token_count=estimate_tokens(raw_c),
                    )
                )
            parents.append(parent)

        for line in lines:
            m = _HEADING_RE.match(line.strip())
            if m:
                flush_section(cur_heading, cur_lines, page.page_number)
                cur_heading = m.group(2).strip()[:160]
                cur_lines = []
            else:
                cur_lines.append(line)
        flush_section(cur_heading, cur_lines, page.page_number)

    if not parents:
        fallback_text = normalize_nfc(pages[0].markdown) if pages else clean_title
        ctx_h = f"[Tài liệu: {clean_title} | Trang 1]"
        parents.append(
            _BuiltParent(
                heading="Nội dung chính",
                section_path=f"{clean_title} > Nội dung chính",
                content_md=fallback_text,
                has_table=False,
                page_start=1,
                page_end=1,
                token_count=estimate_tokens(fallback_text),
                children=[
                    _BuiltChild(
                        raw_content=fallback_text,
                        contextual_header=ctx_h,
                        enriched_content=f"{ctx_h}\n{fallback_text}",
                        page_number=1,
                        section_path=f"{clean_title} > Nội dung chính",
                        token_count=estimate_tokens(fallback_text),
                    )
                ],
            )
        )
    return parents


async def persist_document_chunks(
    db: AsyncSession,
    *,
    doc: KbDocument,
    collection: KbCollection,
    parsed: ParsedDocumentResult,
    triggered_by: str,
    settings: Settings | None = None,
) -> KbIngestionJob:
    """Replace parent & child chunks for `doc`, compute Gemini 1536-dim vectors & record job."""
    started = datetime.now(UTC)
    await db.execute(delete(KbChunk).where(KbChunk.document_id == doc.id))
    await db.execute(delete(KbParentChunk).where(KbParentChunk.document_id == doc.id))

    doc.title = normalize_nfc(doc.title)
    doc.file_name = normalize_nfc(doc.file_name)
    built_parents = build_parent_child_chunks(doc_title=doc.title, pages=parsed.pages)

    # Batch-compute real 1536-dim semantic embeddings for all child chunks
    all_enriched_texts = [ch.enriched_content for p in built_parents for ch in p.children]
    embeddings: list[list[float] | None] = (
        await embed_texts_gemini(
            all_enriched_texts,
            settings=settings,
            task_type="RETRIEVAL_DOCUMENT",
        )
        if settings is not None and all_enriched_texts
        else [None] * len(all_enriched_texts)
    )
    has_vectors = any(e is not None for e in embeddings)

    chunk_seq = 0
    total_tokens = 0
    for p_idx, p in enumerate(built_parents):
        parent_row = KbParentChunk(
            document_id=doc.id,
            parent_index=p_idx,
            section_path=p.section_path,
            heading=p.heading,
            content_md=p.content_md,
            has_table=p.has_table,
            page_start=p.page_start,
            page_end=p.page_end,
            token_count=p.token_count,
        )
        db.add(parent_row)
        await db.flush()

        for ch in p.children:
            total_tokens += ch.token_count
            vec = embeddings[chunk_seq] if chunk_seq < len(embeddings) else None
            db.add(
                KbChunk(
                    document_id=doc.id,
                    parent_chunk_id=parent_row.id,
                    collection_id=collection.id,
                    chunk_index=chunk_seq,
                    raw_content=ch.raw_content,
                    contextual_header=ch.contextual_header,
                    enriched_content=ch.enriched_content,
                    embedding=vec,
                    embedding_model=EMBEDDING_MODEL_NAME if vec is not None else "fts-dual-vi-trgm",
                    embedding_dim=EMBEDDING_DIM,
                    allowed_roles=list(doc.allowed_roles),
                    department=doc.department,
                    residency_policy=doc.residency_policy,
                    is_latest=doc.is_latest,
                    is_active=True,
                    page_number=ch.page_number,
                    section_path=ch.section_path,
                    token_count=ch.token_count,
                    is_manually_edited=False,
                )
            )
            chunk_seq += 1

    now = datetime.now(UTC)
    doc.parse_engine = parsed.parse_engine
    doc.page_count = len(parsed.pages)
    doc.parent_chunk_count = len(built_parents)
    doc.child_chunk_count = chunk_seq
    doc.status = "indexed"
    doc.error_message = None
    doc.indexed_at = now
    doc.meta = {
        **(doc.meta or {}),
        "ocr_pages_count": parsed.ocr_pages_count,
        "has_vectors": has_vectors,
        "pages": [
            {
                "pageNumber": pg.page_number,
                "markdown": normalize_nfc(pg.markdown),
                "usedOcr": pg.used_ocr,
                "ocrEngine": pg.ocr_engine,
            }
            for pg in parsed.pages
        ],
    }

    job = KbIngestionJob(
        document_id=doc.id,
        status="succeeded",
        stage="indexed",
        progress=100,
        ocr_pages_count=parsed.ocr_pages_count,
        total_tokens_embedded=total_tokens,
        triggered_by=triggered_by,
        started_at=started,
        finished_at=now,
    )
    db.add(job)
    await db.flush()
    return job


async def expand_query_with_glossary(
    db: AsyncSession,
    norm_query: str,
) -> tuple[str, list[str]]:
    """Expand Picare acronyms & brand jargon using active kb_glossary_terms."""
    if not norm_query:
        return norm_query, []
    try:
        terms = list(
            (
                await db.execute(
                    select(KbGlossaryTerm).where(KbGlossaryTerm.is_active.is_(True))
                )
            )
            .scalars()
            .all()
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("kb_glossary_load_failed", error=str(exc))
        return norm_query, []

    if not terms:
        return norm_query, []

    stripped_q = strip_accents_lower(norm_query)
    padded_q = f" {stripped_q} "
    matched_expansions: list[str] = []
    extra_keywords: list[str] = []

    for row in terms:
        candidates = [row.term, *(row.synonyms or [])]
        hit = False
        for cand in candidates:
            c_clean = strip_accents_lower(cand).strip()
            if len(c_clean) < 2:
                continue
            if len(c_clean) <= 5 and c_clean.isalnum():
                if re.search(rf"(?<!\w){re.escape(c_clean)}(?!\w)", stripped_q):
                    hit = True
                    break
            elif c_clean in padded_q:
                hit = True
                break
        if hit:
            exp_clean = normalize_nfc(row.expansion).strip()
            if exp_clean and exp_clean not in matched_expansions:
                matched_expansions.append(f"{row.term}: {exp_clean}")
            for kw in extract_search_keywords(
                f"{row.term} {exp_clean} {' '.join(row.synonyms or [])}"
            ):
                if kw not in extra_keywords:
                    extra_keywords.append(kw)

    if not matched_expansions:
        return norm_query, []

    expanded_query = f"{norm_query} ({'; '.join(matched_expansions[:4])})"
    return expanded_query, extra_keywords[:10]


async def hybrid_search_kb(
    db: AsyncSession,
    *,
    query: str,
    effective_role: CanonicalRole,
    settings: Settings | None = None,
    collection_slug: str | None = None,
    preferred_collection_slugs: list[str] | None = None,
    vector_weight: float = 0.65,
    min_score: float = 0.12,
    limit: int = 10,
    precomputed_embedding: list[float] | None = None,
) -> HybridRetrievalDiagnostics:
    """
    Production 3-Signal Hybrid Retrieval + Glossary Query Expansion (ZERO LLM cost):
      1. Glossary Acronym/Synonym Query Expansion (`kb_glossary_terms`)
      2. Vector Semantic Similarity (`gemini-embedding-001` 1536-dim halfvec cosine)
      3. Stopword-stripped OR Full-Text Search (`fts_unaccent` + `fts_vi`) + Trigram
    Fused via Reciprocal Rank Fusion (RRF k=60) + strict PostgreSQL RBAC filtering.
    """
    t0 = time.perf_counter()
    norm_query = " ".join(normalize_nfc(query).strip().split())
    expanded_query, glossary_kws = await expand_query_with_glossary(db, norm_query)
    base_keywords = extract_search_keywords(norm_query)
    keywords = list(dict.fromkeys([*base_keywords, *glossary_kws]))[:18]
    or_tsquery = " | ".join(keywords) if keywords else strip_accents_lower(norm_query)
    clean_phrase = " ".join(base_keywords[:8]) or strip_accents_lower(norm_query)

    # Count total vs authorized chunks (for Retrieval Lab diagnostics)
    counts_row = (
        await db.execute(
            text(
                """
                SELECT
                    COUNT(*) AS total_chunks,
                    COUNT(*) FILTER (WHERE :role_val = ANY(c.allowed_roles)) AS auth_chunks
                FROM kb_chunks c
                INNER JOIN kb_documents d ON d.id = c.document_id
                WHERE c.is_latest IS TRUE
                  AND c.is_active IS TRUE
                  AND d.is_latest IS TRUE
                  AND d.status = 'indexed'
                """
            ),
            {"role_val": effective_role},
        )
    ).mappings().first()
    total_chunks = int(counts_row["total_chunks"] or 0) if counts_row else 0
    auth_chunks = int(counts_row["auth_chunks"] or 0) if counts_row else 0
    blocked_chunks = max(0, total_chunks - auth_chunks)

    if total_chunks == 0 or auth_chunks == 0 or not norm_query:
        total_ms = int((time.perf_counter() - t0) * 1000)
        return HybridRetrievalDiagnostics(
            normalized_query=norm_query,
            keywords_extracted=keywords,
            has_vector_embedding=False,
            embed_ms=0,
            sql_ms=0,
            total_ms=total_ms,
            total_chunks_in_kb=total_chunks,
            authorized_chunks_count=auth_chunks,
            blocked_by_rbac_count=blocked_chunks,
            vector_hits=[],
            fts_hits=[],
            rrf_hits=[],
            final_hits=[],
        )

    # 1. Embed query if any chunk has embeddings & Gemini key is configured
    t_embed = time.perf_counter()
    q_vec_literal: str | None = None
    if precomputed_embedding is not None:
        q_vec_literal = "[" + ",".join(f"{v:.6f}" for v in precomputed_embedding) + "]"
    elif settings is not None:
        has_vec = (
            await db.execute(
                select(KbChunk.id)
                .where(
                    KbChunk.is_latest.is_(True),
                    KbChunk.is_active.is_(True),
                    KbChunk.embedding.is_not(None),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if has_vec is not None:
            embs = await embed_texts_gemini(
                [expanded_query],
                settings=settings,
                task_type="RETRIEVAL_QUERY",
            )
            if embs and embs[0] is not None:
                q_vec_literal = "[" + ",".join(f"{v:.6f}" for v in embs[0]) + "]"
    embed_ms = int((time.perf_counter() - t_embed) * 1000)

    # 2. Run unified RBAC-filtered Hybrid SQL scoring all candidate chunks
    t_sql = time.perf_counter()
    has_col_filter = bool(collection_slug and collection_slug != "all")
    sql = text(
        """
        WITH q AS (
            SELECT
                to_tsquery('simple', :or_tsq) AS tsq_or,
                :clean_phrase AS q_phrase
        )
        SELECT
            c.id::text AS chunk_id,
            c.document_id::text AS document_id,
            d.title AS document_title,
            d.doc_code AS doc_code,
            col.slug AS collection_slug,
            c.department AS department,
            c.page_number AS page_number,
            c.section_path AS section_path,
            c.raw_content AS raw_content,
            c.contextual_header AS contextual_header,
            c.allowed_roles AS allowed_roles,
            CASE
                WHEN CAST(:q_vec AS text) IS NOT NULL AND c.embedding IS NOT NULL
                THEN GREATEST(0.0, 1.0 - (c.embedding <=> CAST(:q_vec AS halfvec(1536))))
                ELSE 0.0
            END AS vector_score,
            CASE
                WHEN :or_tsq <> ''
                THEN (
                    ts_rank_cd(c.fts_unaccent, q.tsq_or) * 1.6
                    + ts_rank_cd(c.fts_vi, q.tsq_or) * 0.8
                )
                ELSE 0.0
            END AS fts_score,
            word_similarity(
                q.q_phrase,
                public.immutable_unaccent(lower(c.enriched_content))
            ) AS trgm_score
        FROM kb_chunks c
        INNER JOIN kb_documents d ON d.id = c.document_id
        INNER JOIN kb_collections col ON col.id = c.collection_id
        CROSS JOIN q
        WHERE c.is_latest IS TRUE
          AND c.is_active IS TRUE
          AND d.is_latest IS TRUE
          AND d.status = 'indexed'
          AND :role_val = ANY(c.allowed_roles)
          AND (:has_col_filter = FALSE OR col.slug = :col_slug)
        ORDER BY
            (
                CASE
                    WHEN CAST(:q_vec AS text) IS NOT NULL AND c.embedding IS NOT NULL
                    THEN GREATEST(0.0, 1.0 - (c.embedding <=> CAST(:q_vec AS halfvec(1536))))
                    ELSE 0.0
                END
            ) DESC,
            word_similarity(
                q.q_phrase,
                public.immutable_unaccent(lower(c.enriched_content))
            ) DESC
        LIMIT 80
        """
    )

    rows = (
        await db.execute(
            sql,
            {
                "or_tsq": or_tsquery,
                "clean_phrase": clean_phrase[:180],
                "q_vec": q_vec_literal,
                "role_val": effective_role,
                "has_col_filter": has_col_filter,
                "col_slug": collection_slug or "",
            },
        )
    ).mappings().all()
    sql_ms = int((time.perf_counter() - t_sql) * 1000)

    candidates: list[RetrievedKbChunk] = []
    for r in rows:
        vec_s = float(r["vector_score"] or 0.0)
        fts_s = float(r["fts_score"] or 0.0)
        trgm_s = float(r["trgm_score"] or 0.0)
        candidates.append(
            RetrievedKbChunk(
                chunk_id=str(r["chunk_id"]),
                document_id=str(r["document_id"]),
                document_title=str(r["document_title"]),
                doc_code=str(r["doc_code"]) if r["doc_code"] else None,
                collection_slug=str(r["collection_slug"]),
                department=str(r["department"]),
                page_number=int(r["page_number"]) if r["page_number"] is not None else None,
                section_path=str(r["section_path"] or ""),
                raw_content=str(r["raw_content"]),
                contextual_header=str(r["contextual_header"] or ""),
                score=0.0,
                vector_score=round(vec_s, 4),
                fts_score=round(min(1.0, fts_s), 4),
                trgm_score=round(trgm_s, 4),
                allowed_roles=list(r["allowed_roles"] or []),
            )
        )

    # 3. Compute RRF Fusion + normalized final confidence score (0.0 -> 1.0)
    w_vec = min(max(vector_weight, 0.0), 1.0)
    w_fts = 1.0 - w_vec
    pref_set = set(preferred_collection_slugs or [])

    by_vec = sorted(candidates, key=lambda c: c.vector_score, reverse=True)
    by_kw = sorted(candidates, key=lambda c: (c.fts_score * 0.7 + c.trgm_score * 0.3), reverse=True)

    vec_rank = {c.chunk_id: idx + 1 for idx, c in enumerate(by_vec)}
    kw_rank = {c.chunk_id: idx + 1 for idx, c in enumerate(by_kw)}

    for c in candidates:
        rv = vec_rank.get(c.chunk_id, 60)
        rk = kw_rank.get(c.chunk_id, 60)
        if q_vec_literal is not None and c.vector_score > 0:
            rrf = (w_vec / (60.0 + rv)) + (w_fts / (60.0 + rk))
            kw_norm = min(1.0, c.fts_score * 0.65 + c.trgm_score * 0.65)
            # Calibrate Gemini 1536d cosine similarity: unrelated VN text sits around ~0.58-0.64,
            # while genuine semantic matches score 0.72-0.90+.
            vec_cal = max(0.0, min(1.0, (c.vector_score - 0.58) / 0.28))
            final = w_vec * vec_cal + w_fts * kw_norm
        else:
            rrf = 1.0 / (60.0 + rk)
            final = min(1.0, c.fts_score * 0.65 + c.trgm_score * 0.75)

        if pref_set and c.collection_slug in pref_set:
            final = min(1.0, final + 0.04)

        c.rrf_score = round(rrf, 5)
        c.score = round(final, 4)

    by_rrf = sorted(candidates, key=lambda c: (c.score, c.rrf_score), reverse=True)
    final_hits = [c for c in by_rrf if c.score >= min_score][:limit]

    # Helpful fallback: when user explicitly refers to recently uploaded internal docs
    # with vague phrasing ("file vừa up", "tài liệu mới nạp") and score is borderline,
    # surface top 3 RBAC-authorized chunks so offline/web-off chat still understands!
    vague_doc_cue = any(
        cue in strip_accents_lower(norm_query)
        for cue in ("tai lieu", "file", "vua up", "moi nap", "bo nao", "noi bo")
    )
    if not final_hits and vague_doc_cue and by_rrf:
        final_hits = by_rrf[: min(3, limit)]

    total_ms = int((time.perf_counter() - t0) * 1000)
    return HybridRetrievalDiagnostics(
        normalized_query=norm_query,
        keywords_extracted=keywords,
        has_vector_embedding=q_vec_literal is not None,
        embed_ms=embed_ms,
        sql_ms=sql_ms,
        total_ms=total_ms,
        total_chunks_in_kb=total_chunks,
        authorized_chunks_count=auth_chunks,
        blocked_by_rbac_count=blocked_chunks,
        vector_hits=by_vec[:limit],
        fts_hits=by_kw[:limit],
        rrf_hits=by_rrf[:limit],
        final_hits=final_hits,
    )


async def search_kb_chunks(
    db: AsyncSession,
    *,
    query: str,
    effective_role: CanonicalRole,
    settings: Settings | None = None,
    preferred_collection_slugs: list[str] | None = None,
    vector_weight: float = 0.65,
    min_score: float = 0.35,
    limit: int = 4,
    precomputed_embedding: list[float] | None = None,
) -> list[RetrievedKbChunk]:
    """Chat orchestrator wrapper returning top RBAC-verified KB chunks across all allowed docs."""
    diag = await hybrid_search_kb(
        db,
        query=query,
        effective_role=effective_role,
        settings=settings,
        collection_slug=None,  # Strict RBAC handles access; preferred slugs only boost ranking!
        preferred_collection_slugs=preferred_collection_slugs,
        vector_weight=vector_weight,
        min_score=min_score,
        limit=limit,
        precomputed_embedding=precomputed_embedding,
    )
    return diag.final_hits


def format_kb_snapshot(chunks: list[RetrievedKbChunk]) -> str:
    if not chunks:
        return ""
    blocks = []
    for idx, ch in enumerate(chunks, start=1):
        code_note = f" ({ch.doc_code})" if ch.doc_code else ""
        page_note = f" · Trang {ch.page_number}" if ch.page_number else ""
        blocks.append(
            f"[KB #{idx}: {ch.document_title}{code_note}{page_note} | score={ch.score:.2f}]\n"
            f"{ch.raw_content[:1800]}"
        )
    return (
        "<picare_knowledge_base_context>\n"
        "TRÍCH ĐOẠN TÀI LIỆU NỘI BỘ CHÍNH THỨC TỪ KHO TRI THỨC PICARE (đã kiểm duyệt RBAC):\n"
        + "\n\n".join(blocks)
        + "\n</picare_knowledge_base_context>"
    )


def format_kb_document_dict(
    doc: KbDocument,
    collection_slug: str,
    *,
    parents: list[KbParentChunk] | None = None,
    chunks_by_parent: dict[uuid.UUID, list[KbChunk]] | None = None,
) -> dict[str, Any]:
    size_bytes = int(doc.file_size_bytes or 0)
    if size_bytes < 1024:
        size_label = f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        size_label = f"{max(1, round(size_bytes / 1024))} KB"
    else:
        size_label = f"{size_bytes / (1024 * 1024):.1f} MB"

    updated_dt = doc.updated_at or doc.indexed_at or doc.created_at
    updated_label = updated_dt.strftime("%d/%m/%Y %H:%M") if updated_dt else "Vừa xong"
    eff_label = (
        doc.effective_from.strftime("%d/%m/%Y")
        if doc.effective_from
        else (doc.created_at.strftime("%d/%m/%Y") if doc.created_at else "")
    )
    meta = doc.meta or {}
    pages = list(meta.get("pages") or [])
    ocr_pages_count = int(meta.get("ocr_pages_count") or 0)

    parents_out: list[dict[str, Any]] = []
    if parents is not None:
        cb_map = chunks_by_parent or {}
        for p in parents:
            kids = cb_map.get(p.id, [])
            parents_out.append(
                {
                    "id": str(p.id),
                    "heading": p.heading,
                    "sectionPath": p.section_path,
                    "pageStart": p.page_start or 1,
                    "pageEnd": p.page_end or p.page_start or 1,
                    "tokenCount": p.token_count,
                    "hasTable": p.has_table,
                    "children": [
                        {
                            "id": str(c.id),
                            "chunkIndex": c.chunk_index,
                            "pageNumber": c.page_number or 1,
                            "tokenCount": c.token_count,
                            "contextualHeader": c.contextual_header,
                            "rawContent": c.raw_content,
                            "isManuallyEdited": c.is_manually_edited,
                        }
                        for c in kids
                    ],
                }
            )

    return {
        "id": str(doc.id),
        "collectionSlug": collection_slug,
        "title": normalize_nfc(doc.title),
        "docCode": doc.doc_code or "",
        "fileName": normalize_nfc(doc.file_name),
        "fileExt": doc.file_ext,
        "fileSizeLabel": size_label,
        "status": doc.status,
        "progress": 100 if doc.status == "indexed" else 0,
        "stageLabel": "Đã lập chỉ mục" if doc.status == "indexed" else doc.status,
        "version": doc.version,
        "isLatest": doc.is_latest,
        "effectiveFrom": eff_label,
        "department": doc.department,
        "allowedRoles": list(doc.allowed_roles or []),
        "residency": doc.residency_policy,
        "parseEngine": doc.parse_engine or "markdown-native",
        "pageCount": doc.page_count,
        "ocrPagesCount": ocr_pages_count,
        "parentCount": doc.parent_chunk_count,
        "childCount": doc.child_chunk_count,
        "updatedAt": updated_label,
        "pages": pages,
        "parents": parents_out,
    }
