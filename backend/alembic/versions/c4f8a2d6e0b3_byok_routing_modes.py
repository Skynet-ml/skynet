"""Add the BYOK key routing modes (SKY-959).

Revision ID: c4f8a2d6e0b3
Revises: a9e5c3d1b7f2
Create Date: 2026-11-30 15:00:00.000000

Adds ``is_fallback``, ``is_required``, ``is_byok_only`` and ``is_exclusive`` to
``billing_provider_keys``. Every existing key gets all flags off (prefer): a
run tries the user's keys first and then the managed route. The check
constraint refuses a fallback key that is also BYOK only or exclusive, because
a fallback key comes after the managed route that those modes forbid.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c4f8a2d6e0b3"
down_revision: str | Sequence[str] | None = "a9e5c3d1b7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FLAGS = ("is_fallback", "is_required", "is_byok_only", "is_exclusive")
_CONSTRAINT = "ck_billing_provider_keys_fallback_mode"


def upgrade() -> None:
    """Add the routing mode flags and the fallback check."""
    for flag in _FLAGS:
        op.execute(f"ALTER TABLE billing_provider_keys ADD COLUMN IF NOT EXISTS {flag} BOOLEAN NOT NULL DEFAULT false")
    op.execute(f"ALTER TABLE billing_provider_keys DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute(
        f"ALTER TABLE billing_provider_keys ADD CONSTRAINT {_CONSTRAINT} "
        "CHECK (NOT (is_fallback AND (is_byok_only OR is_exclusive)))"
    )


def downgrade() -> None:
    """Drop the routing mode flags.

    No row is removed. The older code has no managed route for a BYOK model,
    so it already keeps every call on the user's keys, as the required, BYOK
    only and exclusive modes ask.
    """
    op.execute(f"ALTER TABLE billing_provider_keys DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    for flag in reversed(_FLAGS):
        op.execute(f"ALTER TABLE billing_provider_keys DROP COLUMN IF EXISTS {flag}")
