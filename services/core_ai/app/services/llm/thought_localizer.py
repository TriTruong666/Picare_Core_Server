from __future__ import annotations

import asyncio
import hashlib
import re

import httpx
from google import genai
from google.genai import types

from app.core.config import Settings
from app.core.telemetry import get_logger

logger = get_logger("core_ai.llm.thought_localizer")

_VI_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]",
    re.IGNORECASE,
)
_LEADING_BOLD_TITLE_RE = re.compile(r"^\s*\*\*([^*\n]{3,140})\*\*\s*\n*(.*)$", re.DOTALL)
_LEADING_HEADING_RE = re.compile(r"^\s*#{1,4}\s+([^\n]{3,140})\n*(.*)$", re.DOTALL)

_LIGHT_TRANSLATOR_MODEL = "gemini-3.1-flash-lite"


def parse_thought_chunk(raw_text: str) -> tuple[str, str]:
    """Split a Gemini Thought Summary chunk into (title, body)."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return "", ""

    m_bold = _LEADING_BOLD_TITLE_RE.match(cleaned)
    if m_bold:
        title = m_bold.group(1).strip().strip(":. ")
        body = m_bold.group(2).strip()
        return title, body

    m_head = _LEADING_HEADING_RE.match(cleaned)
    if m_head:
        title = m_head.group(1).strip().strip("*: .")
        body = m_head.group(2).strip()
        return title, body

    first_line, _, rest = cleaned.partition("\n")
    first_clean = first_line.strip().strip("*# ")
    if len(first_clean) <= 100 and rest.strip():
        return first_clean, rest.strip()
    snippet = first_clean[:88].rstrip(" ,;:") + ("..." if len(first_clean) > 88 else "")
    return snippet, cleaned


def _looks_vietnamese(text: str) -> bool:
    if not text:
        return False
    hits = len(_VI_DIACRITIC_RE.findall(text))
    return hits >= 4 and (hits / max(len(text), 1)) >= 0.03


_THOUGHT_CLIENT_POOL: dict[tuple[int, str], genai.Client] = {}
_THOUGHT_SEMAPHORE_BY_LOOP: dict[int, asyncio.Semaphore] = {}
_MAX_CONCURRENT_THOUGHT_TRANSLATIONS = 12


def _get_thought_semaphore() -> asyncio.Semaphore:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    sem = _THOUGHT_SEMAPHORE_BY_LOOP.get(loop_id)
    if sem is None:
        if len(_THOUGHT_SEMAPHORE_BY_LOOP) > 8:
            _THOUGHT_SEMAPHORE_BY_LOOP.clear()
        sem = asyncio.Semaphore(_MAX_CONCURRENT_THOUGHT_TRANSLATIONS)
        _THOUGHT_SEMAPHORE_BY_LOOP[loop_id] = sem
    return sem


class ThoughtLocalizerService:
    """Fast non-blocking translator turning Gemini Thought Summaries into crisp Vietnamese."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _get_client(self) -> genai.Client | None:
        api_key = (
            self._settings.resolve_secret("GEMINI_API_KEY")
            or self._settings.resolve_secret("GOOGLE_GEMINI_API_KEY")
        )
        if not api_key:
            return None
        cleaned = api_key.strip()
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key = (loop_id, hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16])
        client = _THOUGHT_CLIENT_POOL.get(key)
        if client is None:
            if len(_THOUGHT_CLIENT_POOL) > 8:
                _THOUGHT_CLIENT_POOL.clear()
            client = genai.Client(
                api_key=cleaned,
                http_options=types.HttpOptions(
                    async_client_args={
                        "limits": httpx.Limits(
                            max_connections=80,
                            max_keepalive_connections=20,
                            keepalive_expiry=45.0,
                        )
                    }
                ),
            )
            _THOUGHT_CLIENT_POOL[key] = client
        return client

    async def localize_thought(
        self, raw_thought: str, *, timeout_s: float = 3.0
    ) -> tuple[str, str]:
        """Return (vietnamese_title, vietnamese_body) cleanly without ever raising."""
        raw_title, raw_body = parse_thought_chunk(raw_thought)
        if not raw_title and not raw_body:
            return "", ""

        combined = f"{raw_title}\n{raw_body}".strip()
        if _looks_vietnamese(combined):
            return raw_title, raw_body

        client = self._get_client()
        if client is None:
            return raw_title, raw_body

        prompt = (
            "Chuyển đoạn suy luận nội bộ dưới đây của trợ lý AI sang tiếng Việt tự nhiên, "
            "ngắn gọn theo phong cách hiển thị quá trình suy nghĩ (không xưng 'Tôi đang', "
            "dùng dạng hành động như 'Phân tích...', 'Đánh giá...', 'Đối chiếu...').\n"
            "Đúng 2 phần:\n"
            "**<Tiêu đề ngắn 4–9 từ>**\n"
            "<1–2 câu tóm lược súc tích, không thêm lời mở đầu>\n\n"
            f"{raw_thought.strip()[:1200]}"
        )
        sem = _get_thought_semaphore()
        if sem.locked():
            # Under heavy concurrent load, gracefully skip translation instead of amplifying Gemini RPM.
            return raw_title, raw_body

        try:
            async with sem:
                resp = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=_LIGHT_TRANSLATOR_MODEL,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0.1,
                            max_output_tokens=200,
                            thinking_config=types.ThinkingConfig(
                                thinking_level=types.ThinkingLevel.MINIMAL
                            ),
                        ),
                    ),
                    timeout=timeout_s,
                )
            translated = (getattr(resp, "text", None) or "").strip()
            if translated:
                vi_title, vi_body = parse_thought_chunk(translated)
                if vi_title:
                    return vi_title, vi_body
        except Exception as exc:  # noqa: BLE001
            logger.debug("thought_localize_fallback", error=str(exc)[:140])

        return raw_title, raw_body
