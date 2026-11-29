"""Add the repository or local folder binding of an agent conversation.

Revision ID: c7d3f9a2b5e1
Revises: 6db6fa226aca
Create Date: 2026-11-28 13:00:00.000000

A chat can name the repository (``repo_provider`` and ``repository``) or the
local folder (``repo_provider = 'local'`` and ``repo_path``) it is about.
Every existing chat stays unbound, so all three columns are nullable.

The run folder tables (``run_folders``, ``run_folder_items``,
``run_folder_share_links``, ``run_folder_share_grants``) stay for this deploy:
aws-deploy migrates before the rollout, and the old pods still read them. The
new code does not map or use them. A later revision drops them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c7d3f9a2b5e1"
down_revision: str | Sequence[str] | None = "6db6fa226aca"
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
