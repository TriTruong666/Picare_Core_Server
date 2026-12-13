from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.response import ApiError
from app.main import app
from app.services.llm.speech_transcriber import (
    SpeechTranscriberService,
    TranscriptionResult,
    clean_transcribed_text,
    resolve_audio_mime_type,
)


def test_resolve_audio_mime_type_normalizes_mobile_formats() -> None:
    assert resolve_audio_mime_type("audio/m4a", "voice.m4a") == "audio/mp4"
    assert resolve_audio_mime_type("audio/x-m4a; codecs=mp4a", "voice.m4a") == "audio/mp4"
    assert resolve_audio_mime_type("application/octet-stream", "clip.m4a") == "audio/mp4"
    assert resolve_audio_mime_type("audio/webm; codecs=opus", "clip.webm") == "audio/webm"
    assert resolve_audio_mime_type("audio/mpeg", "clip.mp3") == "audio/mpeg"

    with pytest.raises(ApiError) as exc_info:
        resolve_audio_mime_type("application/pdf", "doc.pdf")
    assert exc_info.value.status_code == 400


def test_clean_transcribed_text_strips_quotes_and_silence() -> None:
    assert clean_transcribed_text('"Báo cáo doanh thu SFA tháng 11"') == "Báo cáo doanh thu SFA tháng 11"
    assert clean_transcribed_text("```text\nKiểm tra tồn kho WMS\n```") == "Kiểm tra tồn kho WMS"
    assert clean_transcribed_text("Dòng 1\n\nDòng 2") == "Dòng 1 Dòng 2"
    assert clean_transcribed_text("[NO_SPEECH]") == ""
    assert clean_transcribed_text("(silence)") == ""
    assert clean_transcribed_text("   ") == ""


@pytest.mark.asyncio
async def test_transcribe_endpoint_success_and_validation() -> None:
    fake_result = TranscriptionResult(
        text="Kiểm tra giúp Sếp doanh thu SFA tháng 11 với tồn kho WMS nhé.",
        model="gemini-3.1-flash-lite",
        latency_ms=420,
    )
    headers = {"Authorization": "Bearer dev-preview:ceo:ceo-voice-test"}

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch.object(
                SpeechTranscriberService,
                "transcribe",
                new=AsyncMock(return_value=fake_result),
            ) as mock_stt:
                resp = await client.post(
                    "/api/v1/chat/transcribe",
                    headers=headers,
                    files={"file": ("voice_123.m4a", b"\x00" * 1024, "audio/mp4")},
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["success"] is True
                assert body["data"]["text"] == fake_result.text
                assert body["data"]["model"] == "gemini-3.1-flash-lite"
                assert body["data"]["latency_ms"] == 420
                mock_stt.assert_awaited_once()

            # Empty/tiny audio returns 400 cleanly
            resp_tiny = await client.post(
                "/api/v1/chat/transcribe",
                headers=headers,
                files={"file": ("voice_empty.m4a", b"abc", "audio/mp4")},
            )
            assert resp_tiny.status_code == 400

            # Unsupported file type returns 400 cleanly
            resp_bad = await client.post(
                "/api/v1/chat/transcribe",
                headers=headers,
                files={"file": ("notes.pdf", b"%PDF-1.4" + b"0" * 512, "application/pdf")},
            )
            assert resp_bad.status_code == 400
