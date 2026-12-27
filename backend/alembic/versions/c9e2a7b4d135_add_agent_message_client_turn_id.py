"""add agent_messages.client_turn_id

Revision ID: c9e2a7b4d135
Revises: c2e7b9d4f1a6
Create Date: 2026-12-27 12:00:00.000000

The id that the client gave a send (SKY-1714). It is unique for each chat, so
a send that the client repeats finds the first one and starts no second turn.
Every present row keeps NULL, which the partial index leaves out. So its build
is one short scan, and it runs in the transaction of the migration: a failed
``CONCURRENTLY`` build would leave the column without its guard.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9e2a7b4d135"
down_revision: str | None = "c2e7b9d4f1a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_agent_messages_conv_client_turn"


def upgrade() -> None:
    """Add the column and its unique index."""
    op.add_column("agent_messages", sa.Column("client_turn_id", sa.String(length=64), nullable=True))
    op.create_index(
        _INDEX,
        "agent_messages",
        ["conversation_id", "client_turn_id"],
        unique=True,
        postgresql_where=sa.text("client_turn_id IS NOT NULL"),
    )


def downgrade() -> None:
    """Remove the index and the column."""
    op.drop_index(_INDEX, table_name="agent_messages")
    op.drop_column("agent_messages", "client_turn_id")
