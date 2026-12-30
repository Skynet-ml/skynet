"""add the source of each forked chat

Revision ID: a9d4c7e2b816
Revises: e4b8d1f6a3c7
Create Date: 2026-12-29 12:00:00.000000

Adds ``chat_forks``: one row for each chat that is a fork, with its source chat, the
source's title at that time and the count of user messages that the fork took over.
Forks made before this have no row, so the app shows no source for them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9d4c7e2b816"
down_revision: str | None = "e4b8d1f6a3c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "chat_forks",
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("user_turns", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["agent_conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("conversation_id"),
    )


def downgrade() -> None:
    """Drop the table."""
    op.drop_table("chat_forks")
