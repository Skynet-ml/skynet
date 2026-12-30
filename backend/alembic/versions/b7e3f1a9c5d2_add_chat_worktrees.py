"""add the Git worktree of each local chat

Revision ID: b7e3f1a9c5d2
Revises: a9d4c7e2b816
Create Date: 2026-12-30 12:00:00.000000

Adds ``chat_worktrees``: one row for each local chat that works in a Git worktree of its
project. ``conversation_id`` has no foreign key: the row outlives the chat until the user
deletes the worktree.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7e3f1a9c5d2"
down_revision: str | None = "a9d4c7e2b816"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "chat_worktrees",
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("project_path", sa.Text(), nullable=False),
        sa.Column("worktree_path", sa.Text(), nullable=True),
        sa.Column("branch", sa.Text(), nullable=True),
        sa.Column("base", sa.Text(), nullable=True),
        sa.Column("from_origin", sa.Boolean(), nullable=False),
        sa.Column("setup_pending", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("conversation_id"),
    )


def downgrade() -> None:
    """Drop the table."""
    op.drop_table("chat_worktrees")
