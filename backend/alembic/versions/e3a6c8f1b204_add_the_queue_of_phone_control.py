"""add the queue of the messages that phones sent during a turn

Revision ID: e3a6c8f1b204
Revises: b9d4f2a8e375
Create Date: 2026-12-27 18:00:00.000000

A message that waits must be there after a restart of the app (SKY-1706). Only
local mode writes the table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e3a6c8f1b204"
down_revision: str | None = "b9d4f2a8e375"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "remote_control_queues",
        sa.Column(
            "conversation_id",
            sa.String(length=36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("held", sa.Boolean(), nullable=False),
        sa.Column("messages", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_remote_control_queues_username", "remote_control_queues", ["username"])


def downgrade() -> None:
    """Remove the table."""
    op.drop_table("remote_control_queues")
