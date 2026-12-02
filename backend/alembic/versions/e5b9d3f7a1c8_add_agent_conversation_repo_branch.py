"""Add the repository branch of an agent conversation's binding.

Revision ID: e5b9d3f7a1c8
Revises: d4e8a1c6f2b9
Create Date: 2026-12-01 21:00:00.000000

A chat bound to a repository can name the branch its agent reads. Every
existing chat reads the default branch, so the column is nullable.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5b9d3f7a1c8"
down_revision: str | Sequence[str] | None = "d4e8a1c6f2b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the branch column; every existing chat reads the default branch."""
    op.add_column("agent_conversations", sa.Column("repo_branch", sa.String(255), nullable=True))


def downgrade() -> None:
    """Drop the branch column."""
    with op.batch_alter_table("agent_conversations") as batch:
        batch.drop_column("repo_branch")
