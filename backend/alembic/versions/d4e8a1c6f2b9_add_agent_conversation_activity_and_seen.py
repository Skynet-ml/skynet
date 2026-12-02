"""Add the activity and read state of an agent conversation.

Revision ID: d4e8a1c6f2b9
Revises: 38fdcfd5201d
Create Date: 2026-11-29 10:00:00.000000

``activity`` and ``activity_at`` hold what the chat's latest turn does and
its last heartbeat, so the sidebar shows a working or waiting chat on every
tab and device. ``last_seen_at`` is when the owner last read the chat. Every
existing chat starts read (``last_seen_at = updated_at``), so the upgrade
marks no old chat unread.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4e8a1c6f2b9"
down_revision: str | Sequence[str] | None = "38fdcfd5201d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the three columns and mark every existing chat read."""
    op.add_column("agent_conversations", sa.Column("activity", sa.String(16), nullable=True))
    op.add_column("agent_conversations", sa.Column("activity_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("agent_conversations", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE agent_conversations SET last_seen_at = updated_at")


def downgrade() -> None:
    """Drop the three columns."""
    with op.batch_alter_table("agent_conversations") as batch:
        batch.drop_column("last_seen_at")
        batch.drop_column("activity_at")
        batch.drop_column("activity")
