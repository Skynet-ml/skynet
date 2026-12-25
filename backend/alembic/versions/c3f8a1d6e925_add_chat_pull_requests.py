"""add the pull requests that web chats opened

Revision ID: c3f8a1d6e925
Revises: b7e2c5a80d14
Create Date: 2026-12-25 16:00:00.000000

Adds ``chat_pull_requests`` (SKY-1409): one row for each pull request of a chat,
with the user's choice to let the agent follow up its checks and comments.
Adds two permanent marks to ``agent_conversations``: another person could write in
the chat, and a sandbox of the chat could get saved variables. Nothing recorded this
before, so each chat that has an editor now, or whose owner has saved variables now,
gets the mark.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c3f8a1d6e925"
down_revision: str | None = "b7e2c5a80d14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table and its index, and mark the chats."""
    json_store = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.create_table(
        "chat_pull_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("repository", sa.String(length=255), nullable=False),
        sa.Column("ref", sa.String(length=255), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("branch", sa.String(length=255), nullable=False),
        sa.Column("base", sa.String(length=255), nullable=False),
        sa.Column("head_sha", sa.String(length=64), nullable=False),
        sa.Column("follow_up", sa.Boolean(), nullable=False),
        sa.Column("stopped", sa.String(length=32), nullable=True),
        sa.Column("seen", json_store, nullable=False),
        sa.Column("turns", sa.Integer(), nullable=False),
        sa.Column("options", json_store, nullable=False),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["agent_conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversation_id", "repository", "number", name="uq_chat_pull_requests_number"),
    )
    op.create_index("ix_chat_pull_requests_due", "chat_pull_requests", ["follow_up", "next_check_at"])
    for mark in ("had_other_writers", "had_variables"):
        op.add_column(
            "agent_conversations", sa.Column(mark, sa.Boolean(), nullable=False, server_default=sa.text("false"))
        )
    op.execute(
        "UPDATE agent_conversations SET had_other_writers = true "
        "WHERE id IN (SELECT conversation_id FROM chat_share_grants WHERE role = 'editor')"
    )
    op.execute(
        "UPDATE agent_conversations SET had_variables = true "
        "WHERE username IN (SELECT username FROM chat_environments WHERE variables IS NOT NULL)"
    )


def downgrade() -> None:
    """Drop the marks and the table."""
    op.drop_column("agent_conversations", "had_variables")
    op.drop_column("agent_conversations", "had_other_writers")
    op.drop_index("ix_chat_pull_requests_due", table_name="chat_pull_requests")
    op.drop_table("chat_pull_requests")
