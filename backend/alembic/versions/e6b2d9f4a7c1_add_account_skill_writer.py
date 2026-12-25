"""add the writer of an account skill

Revision ID: e6b2d9f4a7c1
Revises: d8f1a6c3b9e2
Create Date: 2026-12-25 20:00:00.000000

Adds ``account_skills.written_by`` (SKY-1407): the token that wrote the
current files, or ``web``. Null means that the writer is not known: a personal
access token could write an older row, and a server of the version before does
not name the writer during a deploy.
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
    op.add_column("account_skills", sa.Column("written_by", sa.String(40), nullable=True))


def downgrade() -> None:
    """Drop the column."""
    op.drop_column("account_skills", "written_by")
