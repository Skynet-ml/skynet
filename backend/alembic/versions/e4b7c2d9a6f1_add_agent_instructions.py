"""add the account's agent instructions

Revision ID: e4b7c2d9a6f1
Revises: c9e5a1b3d7f2
Create Date: 2026-12-23 12:00:00.000000

Adds the nullable ``users.agent_instructions`` column. NULL means the user
wrote no instructions, so every existing account keeps today's prompts.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e4b7c2d9a6f1"
down_revision: str | None = "c9e5a1b3d7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable instructions column."""
    op.add_column("users", sa.Column("agent_instructions", sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the instructions column."""
    op.drop_column("users", "agent_instructions")
