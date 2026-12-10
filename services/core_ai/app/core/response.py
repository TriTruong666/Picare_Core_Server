from __future__ import annotations

from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.core.telemetry import current_request_id


class ApiError(Exception):
    """Domain/HTTP error rendered in the standardized Picare Core AI envelope."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str = "ERR_AI_BAD_REQUEST",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.headers = headers


def success_response(
    data: Any = None,
    message: str = "OK",
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload = {
        "success": True,
        "message": message,
        "data": jsonable_encoder(data),
        "request_id": current_request_id(),
    }
    return JSONResponse(content=payload, status_code=status_code, headers=headers)


def error_response(
    error: ApiError,
    request_id: str | None = None,
) -> JSONResponse:
    payload = {
        "success": False,
        "error": {
            "code": error.code,
            "message": error.message,
        },
        "request_id": request_id or current_request_id(),
    }
    return JSONResponse(
        content=payload,
        status_code=error.status_code,
        headers=error.headers,
    )
