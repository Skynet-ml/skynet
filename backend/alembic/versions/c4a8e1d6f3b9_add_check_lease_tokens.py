"""Give the checks of scheduled optimizations the lease of chat schedules.

Revision ID: c4a8e1d6f3b9
Revises: b7d2e9f4c1a6
Create Date: 2026-12-24 00:00:00.000000

``lease_token`` names the worker that holds a check, and ``started_at`` says
that its run may cost money already. Both stay empty on existing rows, which
keep their timing, state and history. ``schedule_runs`` lists the starts of all
schedules for the hourly limits. The chat schedules lose their own limits, which
no released version had.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c4a8e1d6f3b9"
down_revision: str | Sequence[str] | None = "b7d2e9f4c1a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_OLD_LIMITS = {
    "max_runs": "INTEGER",
    "ends_at": "TIMESTAMP WITH TIME ZONE",
    "daily_limit_cents": "INTEGER",
    "spent_day": "VARCHAR(10)",
    "spent_cents": "DOUBLE PRECISION NOT NULL DEFAULT 0",
    "failure_streak": "INTEGER NOT NULL DEFAULT 0",
    "unknown_day": "VARCHAR(10)",
    "unknown_token": "VARCHAR(36)",
}


def upgrade() -> None:
    """Change the tables idempotently."""
    op.execute("ALTER TABLE continuous_cycles ADD COLUMN IF NOT EXISTS lease_token VARCHAR(36)")
    op.execute("ALTER TABLE continuous_cycles ADD COLUMN IF NOT EXISTS started_at TIMESTAMP WITH TIME ZONE")
    op.execute("ALTER TABLE continuous_plans ADD COLUMN IF NOT EXISTS resumed_at TIMESTAMP WITH TIME ZONE")
    op.execute("ALTER TABLE chat_schedules ADD COLUMN IF NOT EXISTS run_now_at TIMESTAMP WITH TIME ZONE")
    for column in _OLD_LIMITS:
        op.execute(f"ALTER TABLE chat_schedules DROP COLUMN IF EXISTS {column}")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_runs (
            id SERIAL PRIMARY KEY,
            username VARCHAR(255) NOT NULL,
            schedule_id VARCHAR(36) NOT NULL,
            trigger VARCHAR(16) NOT NULL,
            token VARCHAR(36),
            outcome VARCHAR(16),
            error TEXT,
            conversation_id VARCHAR(36),
            cents DOUBLE PRECISION,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_schedule_runs_schedule_id ON schedule_runs (schedule_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_schedule_runs_token ON schedule_runs (token)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_schedule_runs_username_created_at ON schedule_runs (username, created_at)"
    )


def downgrade() -> None:
    """Undo the changes; plans, checks and chat schedules stay."""
    op.execute("DROP TABLE IF EXISTS schedule_runs")
    for column, kind in _OLD_LIMITS.items():
        op.execute(f"ALTER TABLE chat_schedules ADD COLUMN IF NOT EXISTS {column} {kind}")
    op.execute("ALTER TABLE chat_schedules DROP COLUMN IF EXISTS run_now_at")
    op.execute("ALTER TABLE continuous_plans DROP COLUMN IF EXISTS resumed_at")
    op.execute("ALTER TABLE continuous_cycles DROP COLUMN IF EXISTS started_at")
    op.execute("ALTER TABLE continuous_cycles DROP COLUMN IF EXISTS lease_token")
