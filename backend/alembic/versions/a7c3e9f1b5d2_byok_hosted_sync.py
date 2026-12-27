"""Add the hosted sync columns to billing_provider_keys (SKY-1363).

Revision ID: a7c3e9f1b5d2
Revises: d4e6f8a0b2c4
Create Date: 2026-12-21 12:00:00.000000

SKY-1363: the Mac app syncs its provider keys with the linked hosted account.
Each local key records the hosted key it mirrors, a digest of its synced
fields at the last sync, and a tag of the hosted account. All three columns are nullable and only the Mac app sets
them, so there is no backfill and no key changes.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7c3e9f1b5d2"
down_revision: str | None = "d4e6f8a0b2c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the nullable sync columns."""
    op.add_column("billing_provider_keys", sa.Column("hosted_key_id", sa.String(32), nullable=True))
    op.add_column("billing_provider_keys", sa.Column("hosted_sync_digest", sa.String(64), nullable=True))
    op.add_column("billing_provider_keys", sa.Column("hosted_account", sa.String(64), nullable=True))


def downgrade() -> None:
    """Drop the sync columns; the keys stay."""
    with op.batch_alter_table("billing_provider_keys") as batch:
        batch.drop_column("hosted_account")
        batch.drop_column("hosted_sync_digest")
        batch.drop_column("hosted_key_id")
