"""Add is_pinned and pinned_at columns to chat_conversations.

Revision ID: 20261210_0003
Revises: 20261209_0002
Create Date: 2026-12-10 16:12:00
"""

from __future__ import annotations

from alembic import op

revision = "20261210_0003"
down_revision = "20261209_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE chat_conversations "
        "ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN NOT NULL DEFAULT FALSE"
    )
    op.execute(
        "ALTER TABLE chat_conversations "
        "ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chat_conv_user_pinned "
        "ON chat_conversations (user_id, is_pinned DESC, pinned_at DESC NULLS LAST, "
        "last_message_at DESC NULLS LAST) WHERE archived_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_chat_conv_user_pinned")
    op.execute("ALTER TABLE chat_conversations DROP COLUMN IF EXISTS pinned_at")
    op.execute("ALTER TABLE chat_conversations DROP COLUMN IF EXISTS is_pinned")
