"""add the environments of the web chat

Revision ID: a9d4e7f2c1b8
Revises: f3a8d1c6b9e2
Create Date: 2026-12-24 18:00:00.000000

Adds ``chat_environments`` (SKY-1406): the setup script, the environment
variables, the allowed hosts and the image that a user's chat sandboxes
start with. ``agent_conversations.environment_id`` names the environment of
one chat; ``NULL`` means its owner's default environment.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a9d4e7f2c1b8"
down_revision: str | None = "f3a8d1c6b9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table and add the chat's column."""
    json_store = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.create_table(
        "chat_environments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("setup_script", sa.Text(), nullable=False),
        sa.Column("variables", sa.Text(), nullable=True),
        sa.Column("allowed_hosts", json_store, nullable=False),
        sa.Column("image", sa.Text(), nullable=True),
        sa.Column("dockerfile", sa.Text(), nullable=True),
        sa.Column("saved_copy", json_store, nullable=True),
        sa.Column("setup", json_store, nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_chat_environments_username", "chat_environments", ["username"])
    op.add_column("agent_conversations", sa.Column("environment_id", sa.String(36), nullable=True))


def downgrade() -> None:
    """Drop the chat's column and the table."""
    op.drop_column("agent_conversations", "environment_id")
    op.drop_index("ix_chat_environments_username", table_name="chat_environments")
    op.drop_table("chat_environments")
