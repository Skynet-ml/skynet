"""add the repositories that a user added to a web chat

Revision ID: b7e2c5a80d14
Revises: a9d4e7f2c1b8
Create Date: 2026-12-25 10:00:00.000000

Adds ``agent_conversations.extra_repositories`` (SKY-1409): a list of
``{repository, repo_branch}``. ``NULL`` means the chat has only its own one.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b7e2c5a80d14"
down_revision: str | None = "a9d4e7f2c1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the column."""
    json_store = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.add_column("agent_conversations", sa.Column("extra_repositories", json_store, nullable=True))


def downgrade() -> None:
    """Drop the column."""
    op.drop_column("agent_conversations", "extra_repositories")
