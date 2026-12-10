from __future__ import annotations

import re
from collections.abc import Iterable

_MOOD_PREFIX = "[MOOD:"
_MOOD_TAG_RE = re.compile(r"^\s*\[MOOD:([a-zA-Z0-9_-]{1,24})\][ \t]*\r?\n?")

# Deterministic raw-HTML sanitizer patterns (keeps Markdown tables & math comparisons safe)
_HTML_BR_RE = re.compile(r"[ \t]*<br\s*/?>[ \t]*", re.IGNORECASE)
_HTML_BOLD_RE = re.compile(r"</?(?:b|strong)\b[^>]*>", re.IGNORECASE)
_HTML_ITALIC_RE = re.compile(r"</?(?:i|em)\b[^>]*>", re.IGNORECASE)
_HTML_BLOCK_RE = re.compile(r"</?(?:p|div|tr)\b[^>]*>", re.IGNORECASE)
_HTML_STRIP_RE = re.compile(r"</?(?:span|table|thead|tbody|td|th)\b[^>]*>", re.IGNORECASE)
_HTML_PARTIAL_TAIL_RE = re.compile(
    r"<(?:/?(?:b(?:r)?|i|p|em|div|span|strong|table|thead|tbody|tr|td|th)(?:\s[^>]*)?|/)?$",
    re.IGNORECASE,
)


def sanitize_stream_html(text: str) -> str:
    """Replace stray raw HTML tags emitted by LLMs with clean Markdown/plain text."""
    if "<" not in text:
        return text
    cleaned = _HTML_BR_RE.sub("; ", text)
    cleaned = _HTML_BOLD_RE.sub("**", cleaned)
    cleaned = _HTML_ITALIC_RE.sub("*", cleaned)
    cleaned = _HTML_BLOCK_RE.sub("\n", cleaned)
    cleaned = _HTML_STRIP_RE.sub("", cleaned)
    return cleaned


class StreamMoodParser:
    """Two-phase streaming state machine that strips leading `[MOOD:<mood>]` tags
    and deterministically sanitizes stray raw HTML tags across arbitrary chunk splits.

    Guarantees `[MOOD:...]` and `<br>`/`<table>`/`<b>` never leak into user-facing Markdown.
    """

    MAX_BUFFER_CHARS = 36
    MAX_HTML_TAIL_CHARS = 24

    def __init__(self, supported_moods: Iterable[str]) -> None:
        self._supported_moods = {m.strip().lower() for m in supported_moods if m.strip()}
        if "idle" not in self._supported_moods:
            self._supported_moods.add("idle")
        self._state: str = "BUFFERING"
        self._buffer: str = ""
        self._html_tail: str = ""
        self._detected_mood: str | None = None
        self._trim_post_tag_newlines: bool = False

    @property
    def detected_mood(self) -> str | None:
        return self._detected_mood

    @property
    def is_passthrough(self) -> bool:
        return self._state == "PASSTHROUGH"

    def _emit_sanitized(self, text: str) -> str:
        if not text:
            return ""
        combined = self._html_tail + text
        self._html_tail = ""
        if "<" not in combined:
            return combined

        last_lt = combined.rfind("<")
        if last_lt != -1 and ">" not in combined[last_lt:]:
            tail = combined[last_lt:]
            if len(tail) <= self.MAX_HTML_TAIL_CHARS and _HTML_PARTIAL_TAIL_RE.fullmatch(tail):
                self._html_tail = tail
                combined = combined[:last_lt]

        return sanitize_stream_html(combined)

    def feed(self, chunk: str) -> tuple[str | None, str]:
        """Process an incoming text delta.

        Returns `(mood_event, emit_text)` where `mood_event` is emitted at most once
        as soon as the leading `[MOOD:...]` header is resolved (or defaulted).
        """
        if not chunk:
            return None, ""

        if self._state == "PASSTHROUGH":
            if self._trim_post_tag_newlines:
                trimmed = chunk.lstrip(" \t\r\n")
                if not trimmed:
                    return None, ""
                self._trim_post_tag_newlines = False
                return None, self._emit_sanitized(trimmed)
            return None, self._emit_sanitized(chunk)

        self._buffer += chunk
        stripped = self._buffer.lstrip(" \t\r\n")

        # Pure whitespace so far — wait briefly unless buffer grows unusually large
        if not stripped:
            if len(self._buffer) >= self.MAX_BUFFER_CHARS:
                return self._switch_to_passthrough(self._buffer, mood="idle")
            return None, ""

        # Immediately passthrough if leading non-whitespace does not start with `[`
        if not stripped.startswith("["):
            return self._switch_to_passthrough(self._buffer, mood="idle")

        # Check if stripped prefix still matches `[MOOD:`
        prefix_len = min(len(stripped), len(_MOOD_PREFIX))
        if stripped[:prefix_len].upper() != _MOOD_PREFIX[:prefix_len]:
            return self._switch_to_passthrough(self._buffer, mood="idle")

        # Check for complete `[MOOD:xxx]` tag
        close_idx = stripped.find("]")
        if close_idx != -1:
            match = _MOOD_TAG_RE.match(self._buffer)
            if match:
                raw_mood = match.group(1).strip().lower()
                resolved_mood = raw_mood if raw_mood in self._supported_moods else "idle"
                remainder = self._buffer[match.end() :].lstrip("\r\n")
                self._trim_post_tag_newlines = not bool(remainder)
                return self._switch_to_passthrough(remainder, mood=resolved_mood)
            # Malformed `[MOOD:...]` (e.g., empty or invalid chars) -> drop tag safely
            raw_end = self._buffer.find("]")
            remainder = self._buffer[raw_end + 1 :].lstrip(" \t\r\n")
            self._trim_post_tag_newlines = not bool(remainder)
            return self._switch_to_passthrough(remainder, mood="idle")

        # Safety valve: never stall stream indefinitely if model emits unclosed `[MOOD:`
        if len(self._buffer) >= self.MAX_BUFFER_CHARS:
            return self._switch_to_passthrough(self._buffer, mood="idle")

        return None, ""

    def flush(self) -> tuple[str | None, str]:
        """Flush any remaining buffered characters at end-of-stream."""
        if self._state == "PASSTHROUGH":
            if self._html_tail:
                rem = sanitize_stream_html(self._html_tail)
                self._html_tail = ""
                return None, rem
            return None, ""
        mood_event, text = self._switch_to_passthrough(self._buffer, mood="idle")
        if self._html_tail:
            text += sanitize_stream_html(self._html_tail)
            self._html_tail = ""
        return mood_event, text

    def _switch_to_passthrough(self, text: str, *, mood: str) -> tuple[str | None, str]:
        self._state = "PASSTHROUGH"
        self._buffer = ""
        mood_event = None
        if self._detected_mood is None:
            self._detected_mood = mood
            mood_event = mood
        return mood_event, self._emit_sanitized(text)
