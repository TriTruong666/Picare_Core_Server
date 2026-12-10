from __future__ import annotations

import json
import uuid
from typing import Literal

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.telemetry import get_logger
from app.models.chat import ChatMessage
from app.services.llm.base import ChatMessageInput

logger = get_logger("core_ai.memory.working")

WORKING_MEMORY_MAX_MESSAGES = 12
WORKING_MEMORY_TTL_SECONDS = 7200  # 2 hours


def _wm_key(conversation_id: uuid.UUID, simulated_role: str | None) -> str:
    prefix = "ai:wm:sim" if simulated_role else "ai:wm"
    return f"{prefix}:{conversation_id}"


class WorkingMemoryService:
    """Short-term conversation window in Redis with transparent Postgres hydration."""

    def __init__(self, redis: Redis | None) -> None:
        self._redis = redis

    async def get_recent_messages(
        self,
        db: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        simulated_role: str | None = None,
        limit: int = WORKING_MEMORY_MAX_MESSAGES,
    ) -> list[ChatMessageInput]:
        key = _wm_key(conversation_id, simulated_role)

        if self._redis is not None:
            try:
                raw_items = await self._redis.lrange(key, -limit, -1)  # type: ignore[misc]
                if raw_items:
                    parsed: list[ChatMessageInput] = []
                    for item in raw_items:
                        data = json.loads(item)
                        role = data.get("role")
                        if role in {"user", "assistant"} and data.get("content"):
                            parsed.append(
                                ChatMessageInput(role=role, content=str(data["content"]))
                            )
                    if parsed:
                        return parsed
            except Exception as exc:  # noqa: BLE001
                logger.warning("working_memory_read_failed", error=str(exc))

        # Hydrate from PostgreSQL on cache miss
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role.in_(("user", "assistant")),
            )
            .order_by(ChatMessage.turn_index.desc())
            .limit(limit)
        )
        rows = list((await db.execute(stmt)).scalars().all())
        rows.reverse()

        hydrated: list[ChatMessageInput] = []
        for row in rows:
            role: Literal["user", "assistant"] = "assistant" if row.role == "assistant" else "user"
            if row.content:
                hydrated.append(ChatMessageInput(role=role, content=row.content))

        if hydrated and self._redis is not None:
            await self._replace_cache(key, hydrated)
        return hydrated

    async def append_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        messages: list[ChatMessageInput],
        simulated_role: str | None = None,
    ) -> None:
        if self._redis is None or not messages:
            return
        key = _wm_key(conversation_id, simulated_role)
        try:
            serialized = [
                json.dumps({"role": m.role, "content": m.content}, ensure_ascii=False)
                for m in messages
                if m.content
            ]
            if not serialized:
                return
            pipe = self._redis.pipeline()
            pipe.rpush(key, *serialized)
            pipe.ltrim(key, -WORKING_MEMORY_MAX_MESSAGES, -1)
            pipe.expire(key, WORKING_MEMORY_TTL_SECONDS)
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            logger.warning("working_memory_append_failed", error=str(exc))

    async def clear(
        self,
        *,
        conversation_id: uuid.UUID,
        simulated_role: str | None = None,
    ) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(
                _wm_key(conversation_id, None),
                _wm_key(conversation_id, simulated_role or "sim"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("working_memory_clear_failed", error=str(exc))

    async def _replace_cache(self, key: str, messages: list[ChatMessageInput]) -> None:
        if self._redis is None:
            return
        try:
            serialized = [
                json.dumps({"role": m.role, "content": m.content}, ensure_ascii=False)
                for m in messages
            ]
            pipe = self._redis.pipeline()
            pipe.delete(key)
            if serialized:
                pipe.rpush(key, *serialized)
                pipe.ltrim(key, -WORKING_MEMORY_MAX_MESSAGES, -1)
                pipe.expire(key, WORKING_MEMORY_TTL_SECONDS)
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001
            logger.warning("working_memory_hydrate_failed", error=str(exc))
