"""Add the repository or local folder binding of an agent conversation.

Revision ID: c7d3f9a2b5e1
Revises: b4e8d2f6a1c3

A chat can name the repository (``repo_provider`` and ``repository``) or the
local folder (``repo_provider = 'local'`` and ``repo_path``) it is about.
Every existing chat stays unbound, so all three columns are nullable.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c7d3f9a2b5e1"
down_revision: str | Sequence[str] | None = "b4e8d2f6a1c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the three binding columns; every existing chat starts unbound."""
    op.add_column("agent_conversations", sa.Column("repo_provider", sa.String(16), nullable=True))
    op.add_column("agent_conversations", sa.Column("repository", sa.String(255), nullable=True))
    op.add_column("agent_conversations", sa.Column("repo_path", sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the three binding columns."""
    with op.batch_alter_table("agent_conversations") as batch:
        batch.drop_column("repo_path")
        batch.drop_column("repository")
        batch.drop_column("repo_provider")
