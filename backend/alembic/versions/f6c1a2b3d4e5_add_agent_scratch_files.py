"""Add the scratch files of a chat with no environment.

Revision ID: f6c1a2b3d4e5
Revises: e5b9d3f7a1c8
Create Date: 2026-12-01 23:00:00.000000

A chat with no folder or repository gets scratch files that its agent can
write and read. Deleting the chat deletes them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f6c1a2b3d4e5"
down_revision: str | Sequence[str] | None = "e5b9d3f7a1c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the scratch file table, keyed by chat and path."""
    op.create_table(
        "agent_scratch_files",
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("path", sa.String(512), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    """Drop the scratch file table."""
    op.drop_table("agent_scratch_files")
