"""Keep one desktop link per Mac (SKY-1302).

Revision ID: b1d3f5a7c9e2
Revises: c5d1a7e93b42
Create Date: 2026-12-18 12:00:00.000000

SKY-1302: the Mac app sends a hashed hardware id with each sign-in, and a new
sign-in from the same Mac revokes that Mac's older link. ``desktop_link_codes``
and ``desktop_links`` get a nullable ``device_hash`` column. The existing links
have no hash, so no later sign-in could replace them: the upgrade revokes every
live link once, and each Mac signs in again. A revoked link fails every one of
its tokens, so the token rows need no change.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b1d3f5a7c9e2"
down_revision: str | None = "c5d1a7e93b42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("desktop_link_codes", "desktop_links")


def upgrade() -> None:
    """Add the ``device_hash`` columns and revoke every live link once."""
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS device_hash VARCHAR(64)")
    op.execute("UPDATE desktop_links SET revoked_at = now() WHERE revoked_at IS NULL")


def downgrade() -> None:
    """Drop the ``device_hash`` columns; the revoked links stay revoked."""
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS device_hash")
