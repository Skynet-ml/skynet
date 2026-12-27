"""add the deletion times of account skills

Revision ID: d8f1a6c3b9e2
Revises: d4a9c1e6b7f2
Create Date: 2026-12-25 18:00:00.000000

Adds ``account_skill_deletions`` (SKY-1407): when a skill left an account, so
the sync with the Mac app can tell whether a change or the deletion was later.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f1a6c3b9e2"
down_revision: str | None = "d4a9c1e6b7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "account_skill_deletions",
        sa.Column("skill_id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_account_skill_deletions_username", "account_skill_deletions", ["username"])


def downgrade() -> None:
    """Drop the table."""
    op.drop_index("ix_account_skill_deletions_username", table_name="account_skill_deletions")
    op.drop_table("account_skill_deletions")
