from __future__ import annotations

from typing import cast
from urllib.parse import urlparse

from arq.connections import RedisSettings
from fastapi import Request
from redis.asyncio import Redis

from app.core.config import Settings


def build_redis_client(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        max_connections=settings.REDIS_MAX_CONNECTIONS,
        retry_on_timeout=True,
        socket_connect_timeout=3.0,
        socket_timeout=5.0,
        health_check_interval=30,
    )


def parse_arq_redis_settings(redis_url: str) -> RedisSettings:
    parsed = urlparse(redis_url)
    database = int(parsed.path.lstrip("/") or "0")
    return RedisSettings(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 6379,
        database=database,
        username=parsed.username,
        password=parsed.password,
        ssl=parsed.scheme == "rediss",
    )


async def check_redis_ready(redis_client: Redis) -> tuple[bool, str | None]:
    try:
        pong = await redis_client.ping()
        return (bool(pong), None if pong else "Redis ping returned falsy")
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def get_redis(request: Request) -> Redis:
    return cast(Redis, request.app.state.redis)
