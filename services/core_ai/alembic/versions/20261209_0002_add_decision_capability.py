"""Add 'decision' capability to ai_model_routes for Gemini Decision 1.

Revision ID: 20261209_0002
Revises: 20261207_0001
Create Date: 2026-12-09 03:05:00
"""

from __future__ import annotations

from alembic import op

revision = "20261209_0002"
down_revision = "20261207_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai_model_routes "
        "DROP CONSTRAINT IF EXISTS ck_ai_model_routes_ck_ai_model_routes_model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes "
        "DROP CONSTRAINT IF EXISTS ck_ai_model_routes_model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes DROP CONSTRAINT IF EXISTS model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes "
        "ADD CONSTRAINT ck_ai_model_routes_model_routes_capability "
        "CHECK (capability IN ('chat', 'embedding', 'rerank', 'vision_ocr', 'decision'))"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE ai_model_routes "
        "DROP CONSTRAINT IF EXISTS ck_ai_model_routes_ck_ai_model_routes_model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes "
        "DROP CONSTRAINT IF EXISTS ck_ai_model_routes_model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes DROP CONSTRAINT IF EXISTS model_routes_capability"
    )
    op.execute(
        "ALTER TABLE ai_model_routes "
        "ADD CONSTRAINT ck_ai_model_routes_model_routes_capability "
        "CHECK (capability IN ('chat', 'embedding', 'rerank', 'vision_ocr'))"
    )
