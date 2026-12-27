"""Add the iPhones that get push notifications.

Revision ID: d8f3a6c1e5b9
Revises: c9e2a7b4d135
Create Date: 2026-12-27 15:00:00.000000

SKY-1737: ``mobile_devices`` has one row for each phone link that registered
an APNs token. A token belongs to one link, and a link has one token.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f3a6c1e5b9"
down_revision: str | None = "c9e2a7b4d135"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the device table."""
    op.create_table(
        "mobile_devices",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("token", sa.String(255), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("locale", sa.String(35), nullable=False),
        sa.Column("app_version", sa.String(32), nullable=True),
        sa.Column("link_id", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token", name="uq_mobile_devices_token"),
        sa.UniqueConstraint("link_id", name="uq_mobile_devices_link_id"),
    )
    op.create_index("ix_mobile_devices_username", "mobile_devices", ["username"])


def downgrade() -> None:
    """Drop the device table."""
    op.drop_index("ix_mobile_devices_username", table_name="mobile_devices")
    op.drop_table("mobile_devices")
