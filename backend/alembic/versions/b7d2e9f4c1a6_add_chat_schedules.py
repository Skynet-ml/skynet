"""Add the schedules of agent chats.

Revision ID: b7d2e9f4c1a6
Revises: c9e5a1b3d7f2
Create Date: 2026-12-23 00:00:00.000000

A chat can repeat a prompt, or run one later. The schedules of a chat go
with the chat. This only creates a new table; no existing row changes.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b7d2e9f4c1a6"
down_revision: str | Sequence[str] | None = "c9e5a1b3d7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the chat schedule table idempotently."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_schedules (
            id VARCHAR(36) PRIMARY KEY,
            username VARCHAR(255) NOT NULL,
            conversation_id VARCHAR(36) NOT NULL REFERENCES agent_conversations (id) ON DELETE CASCADE,
            title VARCHAR(120) NOT NULL,
            prompt TEXT NOT NULL,
            kind VARCHAR(16) NOT NULL,
            target VARCHAR(16) NOT NULL DEFAULT 'chat',
            interval_seconds INTEGER,
            rule JSONB,
            timezone VARCHAR(64) NOT NULL DEFAULT 'UTC',
            model VARCHAR(255),
            reasoning_effort VARCHAR(16),
            trust_mode VARCHAR(32) NOT NULL,
            locale VARCHAR(16),
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            reason VARCHAR(32),
            next_at TIMESTAMP WITH TIME ZONE,
            anchor_at TIMESTAMP WITH TIME ZONE NOT NULL,
            last_run_at TIMESTAMP WITH TIME ZONE,
            last_conversation_id VARCHAR(36),
            run_count INTEGER NOT NULL DEFAULT 0,
            max_runs INTEGER,
            ends_at TIMESTAMP WITH TIME ZONE,
            daily_limit_cents INTEGER,
            spent_day VARCHAR(10),
            spent_cents DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_cents DOUBLE PRECISION NOT NULL DEFAULT 0,
            failure_streak INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            needs_user BOOLEAN NOT NULL DEFAULT FALSE,
            stop_requested BOOLEAN NOT NULL DEFAULT FALSE,
            lease_token VARCHAR(36),
            lease_until TIMESTAMP WITH TIME ZONE,
            started_at TIMESTAMP WITH TIME ZONE,
            unknown_day VARCHAR(10),
            unknown_token VARCHAR(36),
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_chat_schedules_username ON chat_schedules (username)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_chat_schedules_conversation_id ON chat_schedules (conversation_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_chat_schedules_next_at ON chat_schedules (next_at)")


def downgrade() -> None:
    """Drop the chat schedule table."""
    op.execute("DROP TABLE IF EXISTS chat_schedules")
