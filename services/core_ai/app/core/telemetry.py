from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import MutableMapping
from contextvars import ContextVar
from typing import Any

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_CTX: ContextVar[str] = ContextVar("request_id", default="")

_REQUEST_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{16,64}$")
_SENSITIVE_KEY_TOKENS = (
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "token",
    "password",
    "secret",
    "credential",
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if _is_sensitive_key(str(k)) else redact_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value


def redact_sensitive_fields(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    for key in list(event_dict.keys()):
        if _is_sensitive_key(str(key)):
            event_dict[key] = "[REDACTED]"
        else:
            event_dict[key] = redact_value(event_dict[key])
    return event_dict


def inject_request_id(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    request_id = REQUEST_ID_CTX.get()
    if request_id and "request_id" not in event_dict:
        event_dict["request_id"] = request_id
    return event_dict


def configure_logging(log_level: str = "INFO") -> None:
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            inject_request_id,
            redact_sensitive_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)


def current_request_id() -> str:
    return REQUEST_ID_CTX.get() or uuid.uuid4().hex


class RequestContextMiddleware:
    """Attach correlation X-Request-ID and emit structured access logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._logger = get_logger("core_ai.http")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_req_id = headers.get(b"x-request-id", b"").decode("latin-1").strip()
        request_id = raw_req_id if _REQUEST_ID_PATTERN.fullmatch(raw_req_id) else uuid.uuid4().hex

        token = REQUEST_ID_CTX.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id

        started_at = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_headers = list(message.get("headers", []))
                response_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 2)
            path = scope.get("path", "")
            if path != "/health/live":
                self._logger.info(
                    "http_request",
                    method=scope.get("method", ""),
                    path=path,
                    status_code=status_code,
                    elapsed_ms=elapsed_ms,
                )
            REQUEST_ID_CTX.reset(token)
