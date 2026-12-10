from __future__ import annotations

import contextlib

from redis.asyncio import Redis

from app.core.response import ApiError
from app.core.telemetry import get_logger

logger = get_logger("core_ai.chat.cancel")

_OWNER_TTL_SECONDS = 300
_CANCEL_TTL_SECONDS = 60


class ChatCancelService:
    """Multi-worker SSE cancellation coordinator backed by Redis."""

    def __init__(self, redis: Redis | None) -> None:
        self._redis = redis

    async def register_run(self, run_id: str, user_id: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(f"ai:run:{run_id}:owner", user_id, ex=_OWNER_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cancel_register_failed", run_id=run_id, error=str(exc))

    async def request_cancel(self, run_id: str, user_id: str, *, is_admin: bool = False) -> bool:
        if self._redis is None:
            return True
        owner_key = f"ai:run:{run_id}:owner"
        owner = await self._redis.get(owner_key)
        if owner is None:
            # Run already finished or expired
            return False
        if str(owner) != user_id and not is_admin:
            raise ApiError(
                "Bạn không có quyền hủy phiên phản hồi này.",
                status_code=403,
                code="ERR_AI_FORBIDDEN_BOT",
            )
        await self._redis.set(f"ai:cancel:{run_id}", "1", ex=_CANCEL_TTL_SECONDS)
        return True

    async def is_cancelled(self, run_id: str) -> bool:
        if self._redis is None:
            return False
        try:
            val = await self._redis.get(f"ai:cancel:{run_id}")
            return val is not None
        except Exception:  # noqa: BLE001
            return False

    async def cleanup_run(self, run_id: str) -> None:
        if self._redis is None:
            return
        with contextlib.suppress(Exception):
            await self._redis.delete(f"ai:run:{run_id}:owner", f"ai:cancel:{run_id}")
