"""Keep skill archives and account exports in the object store.

Revision ID: e4b8d1f6a3c7
Revises: d8f3a6c1e5b9
Create Date: 2026-12-27 15:00:00.000000

SKY-1756: ``account_skills`` gets ``storage_key``, and ``archive`` can be null.
This revision moves no archive, because a migration has no object store. The
API moves them one at a time. ``account_exports`` holds the one saved export of
each account.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "e4b8d1f6a3c7"
down_revision: str | None = "d8f3a6c1e5b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the key of the stored archive and the table of the exports."""
    op.execute("ALTER TABLE account_skills ADD COLUMN IF NOT EXISTS storage_key TEXT")
    op.execute("ALTER TABLE account_skills ALTER COLUMN archive DROP NOT NULL")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS account_exports (
            username VARCHAR(255) PRIMARY KEY,
            id VARCHAR(36) NOT NULL,
            format VARCHAR(16) NOT NULL,
            state VARCHAR(16) NOT NULL,
            storage_key TEXT,
            filename TEXT,
            media_type TEXT,
            byte_size BIGINT,
            beat_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            expires_at TIMESTAMPTZ,
            link_hash VARCHAR(64) UNIQUE,
            link_expires_at TIMESTAMPTZ
        )
        """
    )


def downgrade() -> None:
    """Drop the exports and the key, unless a skill has its files only in the object store.

    The older release reads only ``archive``, so the drop of the key would lose those files.
    The ``SET NOT NULL`` runs first and refuses such a row.
    """
    op.execute("ALTER TABLE account_skills ALTER COLUMN archive SET NOT NULL")
    op.execute("ALTER TABLE account_skills DROP COLUMN IF EXISTS storage_key")
    op.execute("DROP TABLE IF EXISTS account_exports")
