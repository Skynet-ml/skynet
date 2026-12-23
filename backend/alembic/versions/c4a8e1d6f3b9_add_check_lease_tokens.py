"""Give the checks of scheduled optimizations the lease of chat schedules.

Revision ID: c4a8e1d6f3b9
Revises: b7d2e9f4c1a6
Create Date: 2026-12-24 00:00:00.000000

``lease_token`` names the worker that holds a check, and ``started_at`` says
that its run may cost money already. ``resumed_at`` is the owner's last Resume
of a plan. Every new column stays empty on existing rows, which keep their
timing, state and history.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c4a8e1d6f3b9"
down_revision: str | Sequence[str] | None = "b7d2e9f4c1a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the empty columns idempotently."""
    op.execute("ALTER TABLE continuous_cycles ADD COLUMN IF NOT EXISTS lease_token VARCHAR(36)")
    op.execute("ALTER TABLE continuous_cycles ADD COLUMN IF NOT EXISTS started_at TIMESTAMP WITH TIME ZONE")
    op.execute("ALTER TABLE continuous_plans ADD COLUMN IF NOT EXISTS resumed_at TIMESTAMP WITH TIME ZONE")


def downgrade() -> None:
    """Drop the columns; plans and checks stay."""
    op.execute("ALTER TABLE continuous_plans DROP COLUMN IF EXISTS resumed_at")
    op.execute("ALTER TABLE continuous_cycles DROP COLUMN IF EXISTS started_at")
    op.execute("ALTER TABLE continuous_cycles DROP COLUMN IF EXISTS lease_token")
