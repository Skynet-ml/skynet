"""add the saved vendor token counts and their limiter

Revision ID: a4c7e1f9b3d6
Revises: e6b2d9f4a7c1
Create Date: 2026-12-26 09:00:00.000000

Adds ``vendor_count_cache`` and ``vendor_count_limits`` (SKY-1456): the token
counts of requests with no user text, and the count requests that all servers
sent to each vendor in the current minute.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4c7e1f9b3d6"
down_revision: str | None = "e6b2d9f4a7c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create both tables."""
    op.create_table(
        "vendor_count_cache",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("vendor", sa.String(16), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("counted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_vendor_count_cache_counted_at", "vendor_count_cache", ["counted_at"])
    op.create_table(
        "vendor_count_limits",
        sa.Column("vendor", sa.String(16), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.Column("paused_until", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Drop both tables."""
    op.drop_table("vendor_count_limits")
    op.drop_index("ix_vendor_count_cache_counted_at", table_name="vendor_count_cache")
    op.drop_table("vendor_count_cache")
