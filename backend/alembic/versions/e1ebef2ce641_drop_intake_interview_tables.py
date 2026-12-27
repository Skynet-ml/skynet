"""Drop the unused intake interview tables (SKY-1349).

Revision ID: e1ebef2ce641
Revises: b1d3f5a7c9e2
Create Date: 2026-12-20 12:00:00.000000

SKY-1342 removed the intake interview code, the only reader and writer of
``agent_turns``, ``agent_turn_events`` and ``wizard_agent_usage``. This
revision drops only these three tables. ``agent_turn_events`` goes too: its
rows reach their owner only through ``agent_turns``, so without that table
account deletion could no longer find them. It deletes no BYOK setting and no
other user data.

aws-deploy migrates before the rollout, so old pods run for a short time
without the tables. Builds before SKY-1342 use them only in the intake
interview and agent-turn endpoints, and no frontend calls those endpoints.

The downgrade creates the three tables again, empty, as ``e8a1f3c5b7d9`` and
``a3c5e7f9b1d2`` left them. The dropped rows do not come back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "e1ebef2ce641"
down_revision: str | Sequence[str] | None = "b1d3f5a7c9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the agent_turn_events, agent_turns and wizard_agent_usage tables."""
    op.execute("DROP TABLE IF EXISTS agent_turn_events")
    op.execute("DROP TABLE IF EXISTS agent_turns")
    op.execute("DROP TABLE IF EXISTS wizard_agent_usage")


def downgrade() -> None:
    """Create the three tables again, empty, with their keys and index."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_turns (
            turn_id VARCHAR(64) PRIMARY KEY,
            owner VARCHAR(255) NOT NULL,
            status VARCHAR(16) NOT NULL,
            cancel_requested BOOLEAN NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL,
            heartbeat_at TIMESTAMP WITH TIME ZONE NOT NULL,
            last_read_at TIMESTAMP WITH TIME ZONE NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_agent_turns_heartbeat_at ON agent_turns (heartbeat_at)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_turn_events (
            turn_id VARCHAR(64) NOT NULL,
            seq INTEGER NOT NULL,
            event VARCHAR(64) NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (turn_id, seq)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS wizard_agent_usage (
            day DATE NOT NULL,
            username VARCHAR(255) NOT NULL,
            turns INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, username)
        )
        """
    )
