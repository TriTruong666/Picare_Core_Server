from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict


class PrincipalResponse(BaseModel):
    user_id: str
    name: str
    raw_role: str
    canonical_role: str
    dept_groups: list[str]
    auth_method: str
    is_playground_admin: bool


class ActivePromptSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    status: str


class BotSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    display_name: str
    specialty: str
    description: str
    supported_moods: list[str]
    avatar_pack_meta: dict[str, Any]
    enable_rag: bool
    enable_web_search: bool
    enable_memory: bool
    sort_order: int
    active_prompt_version_id: uuid.UUID | None = None
    allowed_roles: list[str] = []
    default_route_name: str | None = None


class BotDetailResponse(BotSummaryResponse):
    enabled_tools: list[str]
    default_collection_slugs: list[str]
    default_route_id: uuid.UUID | None = None
    escalation_route_id: uuid.UUID | None = None
    escalation_route_name: str | None = None
    active_prompt: ActivePromptSummary | None = None
