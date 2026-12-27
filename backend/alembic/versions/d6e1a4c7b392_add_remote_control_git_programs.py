"""add the approved Git programs of phone control

Revision ID: d6e1a4c7b392
Revises: b9d4f2a8e375
Create Date: 2026-12-27 18:00:00.000000

The digest of the Git hooks and programs that the person approved for a phone
(SKY-1715). Only local mode writes the table. Without a row, a phone cannot
change a repository that has such a program.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d6e1a4c7b392"
down_revision: str | None = "b9d4f2a8e375"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "remote_control_git_programs",
        sa.Column("username", sa.String(length=255), primary_key=True),
        sa.Column("place", sa.String(length=64), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    """Drop the table."""
    op.drop_table("remote_control_git_programs")
