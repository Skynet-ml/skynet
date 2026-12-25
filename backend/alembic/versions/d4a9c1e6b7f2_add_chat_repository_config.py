"""add the repository configuration switches of the chat environments

Revision ID: d4a9c1e6b7f2
Revises: c3f8a1d6e925
Create Date: 2026-12-25 09:00:00.000000

Adds ``chat_environments.repository_config``: which kinds of agent
configuration a web chat uses from its repository. An environment without a
value keeps the defaults: instructions and skills on, hooks and MCP servers off.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d4a9c1e6b7f2"
down_revision: str | None = "c3f8a1d6e925"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the column."""
    op.add_column(
        "chat_environments",
        sa.Column("repository_config", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
    )


def downgrade() -> None:
    """Drop the column."""
    op.drop_column("chat_environments", "repository_config")
