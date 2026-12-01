"""Add the account BYOK only switch and per-key allowed models (SKY-960).

Revision ID: d5a9b3e7f1c4
Revises: d8513deb266f
Create Date: 2026-11-30 21:00:00.000000

Adds ``byok_only`` to ``model_privacy_preferences``: every existing account
starts with the switch off, so its runs keep the routes they use today. Adds a
nullable ``allowed_models`` list to ``billing_provider_keys``: null means the
key serves every model, which is what every existing key does now.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "d5a9b3e7f1c4"
down_revision: str | Sequence[str] | None = "d8513deb266f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the BYOK only switch and the allowed models list."""
    op.execute(
        "ALTER TABLE model_privacy_preferences ADD COLUMN IF NOT EXISTS byok_only BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute("ALTER TABLE billing_provider_keys ADD COLUMN IF NOT EXISTS allowed_models JSONB")


def downgrade() -> None:
    """Drop the BYOK only switch and the allowed models list.

    The older code then uses every key for every model of its provider and
    may use the managed route again, as it did before this revision.
    """
    op.execute("ALTER TABLE billing_provider_keys DROP COLUMN IF EXISTS allowed_models")
    op.execute("ALTER TABLE model_privacy_preferences DROP COLUMN IF EXISTS byok_only")
