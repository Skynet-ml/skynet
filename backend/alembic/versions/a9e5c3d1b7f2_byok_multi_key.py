"""Let an account keep many BYOK keys for one provider (SKY-958).

Revision ID: a9e5c3d1b7f2
Revises: 61661e326293
Create Date: 2026-11-30 12:00:00.000000

Adds ``disabled``, ``sort_order`` and ``deleted_at`` to ``billing_provider_keys``.
The run path uses the first enabled key of a provider by ``sort_order``. The
backfill numbers each account's keys by provider, and inside a provider in the
old run-path order (verified first, then most recently updated). So every
existing key that runs today stays the first key of its provider and keeps
working with no user action.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "a9e5c3d1b7f2"
down_revision: str | Sequence[str] | None = "61661e326293"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the multi-key columns and backfill ``sort_order``."""
    op.execute("ALTER TABLE billing_provider_keys ADD COLUMN IF NOT EXISTS disabled BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE billing_provider_keys ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE billing_provider_keys ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITH TIME ZONE")
    op.execute(
        """
        UPDATE billing_provider_keys AS k
        SET sort_order = ranked.position
        FROM (
            SELECT id,
                   row_number() OVER (PARTITION BY username
                       ORDER BY provider, status <> 'verified', updated_at DESC, id) - 1 AS position
            FROM billing_provider_keys
        ) AS ranked
        WHERE k.id = ranked.id
        """
    )


def downgrade() -> None:
    """Drop the multi-key columns.

    Deleted and disabled rows are removed first: the older code has no
    ``deleted_at`` and would list deleted keys again, and has no ``disabled``
    and would run with a key the user turned off.
    """
    op.execute("DELETE FROM billing_provider_keys WHERE deleted_at IS NOT NULL OR disabled")
    op.execute("ALTER TABLE billing_provider_keys DROP COLUMN IF EXISTS deleted_at")
    op.execute("ALTER TABLE billing_provider_keys DROP COLUMN IF EXISTS sort_order")
    op.execute("ALTER TABLE billing_provider_keys DROP COLUMN IF EXISTS disabled")
