"""Add the code mode of a chat and its script state.

Revision ID: a7d4c2e9f1b6
Revises: e4b7c2d9a6f1
Create Date: 2026-12-23 12:00:00.000000

In code mode, the variables of a script stay for the chat's next scripts.
This table keeps the memory of the script machine between turns, and the full
text of results that were cut. A second table keeps each call of a script
that can change something, until the turn is stored. Deleting the chat deletes them. A chat also
keeps whether it runs in code mode; its first message decides that.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7d4c2e9f1b6"
down_revision: str | Sequence[str] | None = "e4b7c2d9a6f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the script state table, keyed by chat and name, the calls table and the chat's mode."""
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
        sa.Column("key", sa.String(200), nullable=True),
        sa.Column("data", sa.LargeBinary(), nullable=True),
        sa.Column("turn", sa.String(32), nullable=True),
        sa.Column("unsaved", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "agent_code_calls",
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("run_id", sa.String(100), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("tool", sa.String(200), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_code_state_updated_at", "agent_code_state", ["updated_at"])


def downgrade() -> None:
    """Drop the two script tables and the chat's mode."""
    op.drop_table("agent_code_calls")
    op.drop_table("agent_code_state")
    op.drop_column("agent_conversations", "code_mode")
