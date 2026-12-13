from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass

import httpx
from google import genai
from google.genai import types

from app.core.config import Settings
from app.core.response import ApiError
from app.core.telemetry import get_logger

logger = get_logger("core_ai.llm.speech_transcriber")

# Ultra-fast, low-cost Gemini multimodal audio models with automatic fallback
_STT_MODEL_CANDIDATES: tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash",
)

_MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB (~20 minutes of 64kbps mono speech)
_MIN_AUDIO_BYTES = 128
_MAX_CONCURRENT_TRANSCRIPTIONS = 20

_ALLOWED_AUDIO_MIME_MAP: dict[str, str] = {
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "video/mp4": "audio/mp4",
    "audio/aac": "audio/aac",
    "audio/mpeg": "audio/mpeg",
    "audio/mp3": "audio/mpeg",
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/webm": "audio/webm",
    "video/webm": "audio/webm",
    "audio/ogg": "audio/ogg",
    "audio/flac": "audio/flac",
    "audio/3gpp": "audio/3gpp",
}

_EXT_MIME_FALLBACK: dict[str, str] = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".3gp": "audio/3gpp",
}

_NO_SPEECH_TOKENS: frozenset[str] = frozenset(
    {
        "[no_speech]",
        "no_speech",
        "[silence]",
        "(silence)",
        "(im lặng)",
        "[im lặng]",
        "không có giọng nói",
        "không có âm thanh",
    }
)

_STT_PROMPT_VI = (
    "Chuyển chính xác toàn bộ lời nói trong đoạn âm thanh này sang văn bản tiếng Việt tự nhiên, "
    "đúng chính tả và dấu câu.\n"
    "Quy tắc bắt buộc:\n"
    "1. CHỈ xuất duy nhất nội dung văn bản người nói đã nói — KHÔNG trả lời câu hỏi, KHÔNG thêm lời mở đầu, "
    "KHÔNG thêm dấu ngoặc kép bao ngoài, KHÔNG giải thích.\n"
    "2. Lược bỏ từ ngập ngừng vô nghĩa (ờm, à, ừm) nhưng giữ nguyên toàn bộ ý nghĩa, số liệu, tên riêng và đại từ.\n"
    "3. Chuẩn hóa đúng thuật ngữ nội bộ doanh nghiệp & ngành dược mỹ phẩm nếu nghe thấy: "
    "Picare, Picare Office, Picare Intelligence, Prototype-1, Prototype-2, Prototype-3, Prototype-4, Prototype-5, "
    "Sếp Trung, Sếp Hạnh, OMS, SFA, WMS, FEFO, DOS, SKU, MISA, Ebiz, Shopee, TikTok, Haravan, "
    "Hasaki, Watsons, Guardian, Long Châu, SVR, Paxmoly, Sebamed, Eucerin, La Roche-Posay, A-Derma, "
    "Fixderma, ACM, Cetaphil, Heliocare, Easydew, Avene, Vichy, Dermacoon, Dr.Ciccarelli, "
    "Kho Tổng Chấn Hưng, Kho Online, Kho Khách Sỉ.\n"
    "4. Nếu đoạn âm thanh chỉ có tiếng ồn nền hoặc hoàn toàn im lặng không có lời nói, trả về đúng chuỗi: [NO_SPEECH]"
)

_STT_CLIENT_POOL: dict[tuple[int, str], genai.Client] = {}
_STT_SEMAPHORE_BY_LOOP: dict[int, asyncio.Semaphore] = {}


def _get_stt_semaphore() -> asyncio.Semaphore:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    sem = _STT_SEMAPHORE_BY_LOOP.get(loop_id)
    if sem is None:
        if len(_STT_SEMAPHORE_BY_LOOP) > 8:
            _STT_SEMAPHORE_BY_LOOP.clear()
        sem = asyncio.Semaphore(_MAX_CONCURRENT_TRANSCRIPTIONS)
        _STT_SEMAPHORE_BY_LOOP[loop_id] = sem
    return sem


def resolve_audio_mime_type(content_type: str | None, filename: str | None) -> str:
    """Normalize uploaded audio MIME type from content-type header or filename extension."""
    raw_ct = (content_type or "").split(";", 1)[0].strip().lower()
    if raw_ct in _ALLOWED_AUDIO_MIME_MAP:
        return _ALLOWED_AUDIO_MIME_MAP[raw_ct]

    lower_name = (filename or "").strip().lower()
    for ext, mime in _EXT_MIME_FALLBACK.items():
        if lower_name.endswith(ext):
            return mime

    raise ApiError(
        "Định dạng âm thanh chưa được hỗ trợ. Vui lòng dùng M4A, MP3, WAV, AAC hoặc WEBM.",
        status_code=400,
        code="ERR_AI_UNSUPPORTED_AUDIO",
    )


def clean_transcribed_text(raw: str | None) -> str:
    """Strip wrappers, markdown fences, or silence sentinels from STT output."""
    text = (raw or "").strip()
    if not text:
        return ""
    if text.startswith("```") and text.endswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'", "“", "”"}:
        text = text[1:-1].strip()
    if text.lower() in _NO_SPEECH_TOKENS or "[no_speech]" in text.lower():
        return ""
    # Collapse accidental multi-newlines into clean single spaces for single-box chat input
    text = re.sub(r"\s*\n+\s*", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    model: str
    latency_ms: int


class SpeechTranscriberService:
    """
    In-memory Speech-to-Text backed by Gemini Flash Lite / Flash multimodal audio.
    Zero audio persistence to disk or S3 — raw audio bytes live strictly in RAM per request.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _get_client(self) -> genai.Client:
        api_key = (
            self._settings.resolve_secret("GEMINI_API_KEY")
            or self._settings.resolve_secret("GOOGLE_GEMINI_API_KEY")
        )
        if not api_key:
            raise ApiError(
                "Dịch vụ nhận diện giọng nói chưa được cấu hình khóa API.",
                status_code=503,
                code="ERR_AI_PROVIDER_UNAVAILABLE",
            )
        cleaned = api_key.strip()
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key = (loop_id, hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16])
        client = _STT_CLIENT_POOL.get(key)
        if client is None:
            if len(_STT_CLIENT_POOL) > 8:
                _STT_CLIENT_POOL.clear()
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
            _STT_CLIENT_POOL[key] = client
        return client

    async def _call_model(
        self,
        client: genai.Client,
        *,
        model: str,
        audio_part: types.Part,
        prompt: str,
        timeout_s: float,
    ) -> str:
        thinking_cfg = (
            types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
            if "flash-lite" in model
            else types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
            if model.startswith("gemini-3")
            else None
        )
        cfg_kwargs: dict[str, object] = {
            "temperature": 0.0,
            "max_output_tokens": 1024,
        }
        if thinking_cfg is not None:
            cfg_kwargs["thinking_config"] = thinking_cfg

        try:
            resp = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model,
                    contents=[audio_part, prompt],
                    config=types.GenerateContentConfig(**cfg_kwargs),
                ),
                timeout=timeout_s,
            )
            return str(getattr(resp, "text", None) or "")
        except Exception as exc:  # noqa: BLE001
            # Retry cleanly without thinking_config if a model rejects thinking_level
            if "thinking" in str(exc).lower() and "thinking_config" in cfg_kwargs:
                cfg_kwargs.pop("thinking_config", None)
                resp = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=model,
                        contents=[audio_part, prompt],
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    ),
                    timeout=timeout_s,
                )
                return str(getattr(resp, "text", None) or "")
            raise

    async def transcribe(
        self,
        *,
        audio_bytes: bytes,
        content_type: str | None,
        filename: str | None,
        timeout_s: float = 22.0,
    ) -> TranscriptionResult:
        if not audio_bytes or len(audio_bytes) < _MIN_AUDIO_BYTES:
            raise ApiError(
                "Đoạn ghi âm quá ngắn hoặc trống. Vui lòng nói lại rõ hơn nhé.",
                status_code=400,
                code="ERR_AI_BAD_REQUEST",
            )
        if len(audio_bytes) > _MAX_AUDIO_BYTES:
            raise ApiError(
                "Đoạn ghi âm vượt quá giới hạn 10 MB. Vui lòng nói ngắn gọn hơn nhé.",
                status_code=413,
                code="ERR_AI_PAYLOAD_TOO_LARGE",
            )

        resolved_mime = resolve_audio_mime_type(content_type, filename)
        client = self._get_client()
        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=resolved_mime)

        t0 = time.perf_counter()
        last_exc: Exception | None = None
        sem = _get_stt_semaphore()

        async with sem:
            for model in _STT_MODEL_CANDIDATES:
                try:
                    raw_text = await self._call_model(
                        client,
                        model=model,
                        audio_part=audio_part,
                        prompt=_STT_PROMPT_VI,
                        timeout_s=timeout_s,
                    )
                    cleaned = clean_transcribed_text(raw_text)
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    logger.info(
                        "speech_transcribe_ok",
                        model=model,
                        audio_bytes=len(audio_bytes),
                        mime_type=resolved_mime,
                        chars=len(cleaned),
                        latency_ms=latency_ms,
                    )
                    return TranscriptionResult(
                        text=cleaned,
                        model=model,
                        latency_ms=latency_ms,
                    )
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    logger.warning(
                        "speech_transcribe_model_fallback",
                        model=model,
                        error=str(exc)[:180],
                    )
                    continue

        logger.error("speech_transcribe_all_failed", error=str(last_exc)[:200])
        raise ApiError(
            "Không thể chuyển giọng nói thành văn bản lúc này. Bạn vui lòng thử lại sau vài giây nhé.",
            status_code=503,
            code="ERR_AI_PROVIDER_UNAVAILABLE",
        )
