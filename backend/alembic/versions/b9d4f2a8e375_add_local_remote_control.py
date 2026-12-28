"""add the limits, the phones and the command log of phone control

Revision ID: b9d4f2a8e375
Revises: c5e2b7a9d418
Create Date: 2026-12-27 12:00:00.000000

What a paired phone may do on this computer, and what it did (SKY-1739). The
tables exist in each database, but only local mode writes them. They start
empty, and an empty table means that phone control is off.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b9d4f2a8e375"
down_revision: str | None = "c5e2b7a9d418"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the five tables."""
    op.create_table(
        "remote_control_limits",
        sa.Column("username", sa.String(length=255), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("all_chats", sa.Boolean(), nullable=False),
        sa.Column("max_mode", sa.String(length=32), nullable=False),
        sa.Column("full_access", sa.Boolean(), nullable=False),
        sa.Column("terminal", sa.Boolean(), nullable=False),
        sa.Column("files", sa.Boolean(), nullable=False),
        sa.Column("git", sa.Boolean(), nullable=False),
        sa.Column("route", sa.Boolean(), nullable=False),
        sa.Column("session_approval", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "remote_control_folders",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
    )
    op.create_index("ix_remote_control_folders_username", "remote_control_folders", ["username"])
    op.create_table(
        "remote_control_chats",
        sa.Column(
            "conversation_id",
            sa.String(length=36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_remote_control_chats_username", "remote_control_chats", ["username"])
    op.create_table(
        "remote_control_phones",
        sa.Column("username", sa.String(length=255), primary_key=True),
        sa.Column("phone_id", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("device_public_key", sa.LargeBinary(), nullable=False),
        sa.Column("command_public_key", sa.LargeBinary(), nullable=False),
        sa.Column("paired_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "remote_control_commands",
        sa.Column("username", sa.String(length=255), primary_key=True),
        sa.Column("phone_id", sa.String(length=64), primary_key=True),
        sa.Column("command_id", sa.String(length=64), primary_key=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("phone_name", sa.String(length=100), nullable=False),
        sa.Column("command", sa.String(length=64), nullable=False),
        sa.Column("conversation_id", sa.String(length=200), nullable=True),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.Column("message", sa.String(length=300), nullable=True),
        sa.Column("ids", postgresql.JSONB(), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_remote_control_commands_received_at", "remote_control_commands", ["received_at"])


def downgrade() -> None:
    """Remove the five tables."""
    op.drop_table("remote_control_commands")
    op.drop_table("remote_control_phones")
    op.drop_table("remote_control_chats")
    op.drop_table("remote_control_folders")
    op.drop_table("remote_control_limits")
