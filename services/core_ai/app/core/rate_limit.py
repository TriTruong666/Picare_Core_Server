from __future__ import annotations

import time
import uuid

from fastapi import Depends, Request
from redis.asyncio import Redis

from app.core.auth import Principal, get_current_principal
from app.core.config import Settings
from app.core.response import ApiError
from app.core.telemetry import get_logger

logger = get_logger("core_ai.rate_limit")


async def enforce_chat_rate_limit(
    request: Request,
    principal: Principal = Depends(get_current_principal),
) -> None:
    """Sliding-window distributed Redis rate limiter per user_id."""
    redis: Redis | None = getattr(request.app.state, "redis", None)
    if redis is None:
        return

    settings: Settings = request.app.state.settings
    limit = (
        settings.PLAYGROUND_RATE_LIMIT_PER_MINUTE
        if principal.is_playground_admin
        else settings.CHAT_RATE_LIMIT_PER_MINUTE
    )
    window_seconds = 60
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - window_seconds * 1000
    key = f"ai:rl:chat:{principal.user_id}"
    member = f"{now_ms}:{uuid.uuid4().hex[:8]}"

    try:
        pipe = redis.pipeline()
        pipe.zremrangebyscore(key, "-inf", cutoff_ms)
        pipe.zcard(key)
        pipe.zadd(key, {member: now_ms})
        pipe.expire(key, window_seconds + 5)
        results = await pipe.execute()
        current_count = int(results[1])
        if current_count >= limit:
            # Remove the speculative entry we just inserted
            await redis.zrem(key, member)
            raise ApiError(
                f"Bạn đã vượt giới hạn {limit} lượt chat/phút. Vui lòng thử lại sau ít giây.",
                status_code=429,
                code="ERR_AI_RATE_LIMITED",
                headers={"Retry-After": "15"},
            )
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("rate_limit_redis_unavailable_fail_open", error=str(exc))
