"""Add the code mode of a chat and its script state.

Revision ID: a7d4c2e9f1b6
Revises: c9e5a1b3d7f2
Create Date: 2026-12-23 12:00:00.000000

In code mode, the variables of a script stay for the chat's next scripts.
This table keeps the memory of the script machine between turns, and the full
text of results that were cut. Deleting the chat deletes them. A chat also
keeps whether it runs in code mode; its first message decides that.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7d4c2e9f1b6"
down_revision: str | Sequence[str] | None = "c9e5a1b3d7f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the script state table, keyed by chat and name, and the chat's mode."""
    op.add_column("agent_conversations", sa.Column("code_mode", sa.Boolean(), nullable=True))
    op.create_table(
        "agent_code_state",
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(200), primary_key=True),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_code_state_updated_at", "agent_code_state", ["updated_at"])


def downgrade() -> None:
    """Drop the script state table and the chat's mode."""
    op.drop_table("agent_code_state")
    op.drop_column("agent_conversations", "code_mode")
