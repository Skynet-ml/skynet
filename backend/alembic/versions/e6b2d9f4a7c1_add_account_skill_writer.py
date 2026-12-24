"""add the writer of an account skill

Revision ID: e6b2d9f4a7c1
Revises: d8f1a6c3b9e2
Create Date: 2026-12-25 20:00:00.000000

Adds ``account_skills.written_by`` (SKY-1407): the token that wrote the
current files. Null means the web session, which wrote every older row,
because no token of a Mac could reach the skills before.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e6b2d9f4a7c1"
down_revision: str | None = "d8f1a6c3b9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the column."""
    op.add_column("account_skills", sa.Column("written_by", sa.String(36), nullable=True))


def downgrade() -> None:
    """Drop the column."""
    op.drop_column("account_skills", "written_by")
