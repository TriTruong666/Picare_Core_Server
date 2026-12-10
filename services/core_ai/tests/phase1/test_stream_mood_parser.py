from __future__ import annotations

import pytest

from app.services.llm.stream_parser import StreamMoodParser

DEFAULT_MOODS = ["idle", "wave", "thinking", "approve", "alert", "celebrate", "sad"]


def _feed_all(parser: StreamMoodParser, chunks: list[str]) -> tuple[list[str], str]:
    moods: list[str] = []
    out: list[str] = []
    for chunk in chunks:
        mood, text = parser.feed(chunk)
        if mood is not None:
            moods.append(mood)
        if text:
            out.append(text)
    mood, text = parser.flush()
    if mood is not None:
        moods.append(mood)
    if text:
        out.append(text)
    return moods, "".join(out)


def test_single_chunk_standard_mood_tag():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["[MOOD:approve]\n### Kết quả\nĐạt chỉ tiêu."])
    assert moods == ["approve"]
    assert text == "### Kết quả\nĐạt chỉ tiêu."


def test_split_across_four_tiny_chunks():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(
        parser,
        ["[", "MOOD:", "cele", "brate]\n\n### Xin chào", "\nNội dung tiếp theo."],
    )
    assert moods == ["celebrate"]
    assert text == "### Xin chào\nNội dung tiếp theo."


def test_character_by_character_stream():
    parser = StreamMoodParser(DEFAULT_MOODS)
    raw = "[MOOD:alert]\nCảnh báo tồn kho."
    moods, text = _feed_all(parser, list(raw))
    assert moods == ["alert"]
    assert text == "Cảnh báo tồn kho."


def test_no_mood_tag_passthrough_immediately():
    parser = StreamMoodParser(DEFAULT_MOODS)
    mood, text = parser.feed("### Tóm tắt nhanh")
    assert mood == "idle"
    assert text == "### Tóm tắt nhanh"
    assert parser.is_passthrough is True


def test_leading_spaces_without_tag_passthrough():
    parser = StreamMoodParser(DEFAULT_MOODS)
    mood, text = parser.feed("   ### Bảng số liệu")
    assert mood == "idle"
    assert text == "   ### Bảng số liệu"


def test_leading_spaces_before_valid_mood_tag():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["  \n", "[MOOD:thinking]\n", "Đang phân tích..."])
    assert moods == ["thinking"]
    assert text == "Đang phân tích..."


def test_unknown_mood_falls_back_to_idle_and_strips_tag():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["[MOOD:dancing]\nNội dung sạch."])
    assert moods == ["idle"]
    assert text == "Nội dung sạch."
    assert "[MOOD" not in text


def test_case_insensitive_mood_value():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["[MOOD:Wave]\nXin chào."])
    assert moods == ["wave"]
    assert text == "Xin chào."


def test_markdown_link_starting_with_bracket_not_stripped():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["[Picare](https://picare.vn)", " là công ty dược mỹ phẩm."])
    assert moods == ["idle"]
    assert text == "[Picare](https://picare.vn) là công ty dược mỹ phẩm."


def test_unclosed_mood_tag_exceeding_max_buffer_flushes_safely():
    parser = StreamMoodParser(DEFAULT_MOODS)
    long_broken = "[MOOD:this_tag_never_closes_and_is_way_too_long_to_hold"
    mood, text = parser.feed(long_broken)
    assert mood == "idle"
    assert text == long_broken


def test_empty_chunks_ignored_until_content():
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, ["", "", "[MOOD:sad]", "", "\nRất tiếc."])
    assert moods == ["sad"]
    assert text == "Rất tiếc."


@pytest.mark.parametrize("newline", ["\n", "\r\n", "  \n\n"])
def test_newline_variants_after_mood_tag(newline: str):
    parser = StreamMoodParser(DEFAULT_MOODS)
    moods, text = _feed_all(parser, [f"[MOOD:idle]{newline}Câu trả lời."])
    assert moods == ["idle"]
    assert text == "Câu trả lời."
