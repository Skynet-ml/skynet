"""add the saved repository files of a chat

Revision ID: f3a8d1c6b9e2
Revises: c4a8e1d6f3b9
Create Date: 2026-12-24 12:00:00.000000

Adds ``chat_workspaces`` (SKY-1403). A chat's sandbox can end at any time.
One row for each repository and branch of a chat names the tree of its
changed files, so the next sandbox starts with them. The files themselves
are ``tree_objects`` rows under the owner ``chat:<id>``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f3a8d1c6b9e2"
down_revision: str | None = "c4a8e1d6f3b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    json_store = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.create_table(
        "chat_workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("repository", sa.String(255), nullable=False),
        sa.Column("ref", sa.String(255), nullable=False),
        sa.Column("commit", sa.String(64), nullable=False),
        sa.Column("tree_id", sa.String(64), nullable=True),
        sa.Column("deleted", json_store, nullable=False),
        sa.Column("left_out", json_store, nullable=False),
        sa.Column("box_id", sa.String(36), nullable=True),
        sa.Column("commands", json_store, nullable=False),
        sa.Column("snapshot", json_store, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("conversation_id", "repository", "ref", name="uq_chat_workspaces_source"),
    )


def downgrade() -> None:
    """Drop the table; the compactor drops the pack bytes of the tree objects."""
    op.execute(sa.text("DELETE FROM tree_objects WHERE username LIKE 'chat:%'"))
    op.drop_table("chat_workspaces")
