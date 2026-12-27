"""Add the client kind of a link and the refresh id of a phone.

Revision ID: c2e7b9d4f1a6
Revises: a8c3f1e7d264
Create Date: 2026-12-27 12:00:00.000000

SKY-1709: ``desktop_links`` and ``desktop_link_codes`` get ``client_kind``.
Each present row becomes ``desktop``, and so does a row that an older release
writes during the deploy. ``desktop_tokens`` gets ``refresh_id_hash``, the
SHA-256 hash of the random id that a phone sends with a refresh.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c2e7b9d4f1a6"
down_revision: str | None = "a8c3f1e7d264"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("desktop_link_codes", "desktop_links")


def upgrade() -> None:
    """Add the ``client_kind`` columns and the ``refresh_id_hash`` column."""
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS client_kind VARCHAR(16) NOT NULL DEFAULT 'desktop'")
    op.execute("ALTER TABLE desktop_tokens ADD COLUMN IF NOT EXISTS refresh_id_hash VARCHAR(64)")


def downgrade() -> None:
    """End every phone link and code, then drop the columns.

    Without the kind, the older release would take a phone link for a Mac link.
    """
    op.execute("DELETE FROM desktop_link_codes WHERE client_kind <> 'desktop'")
    op.execute("UPDATE desktop_links SET revoked_at = now() WHERE client_kind <> 'desktop' AND revoked_at IS NULL")
    op.execute("ALTER TABLE desktop_tokens DROP COLUMN IF EXISTS refresh_id_hash")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS client_kind")
