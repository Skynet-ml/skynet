"""add ai consent and content reports

Revision ID: c5e2b7a9d418
Revises: a8c3f1e7d264
Create Date: 2026-12-27 12:00:00.000000

SKY-1740: ``ai_consent`` holds the consent of an account to send its content
to outside AI providers from a phone. ``content_reports`` holds the reports of
people about bad AI answers. Both tables start empty.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e2b7a9d418"
down_revision: str | None = "a8c3f1e7d264"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the two tables."""
    op.create_table(
        "ai_consent",
        sa.Column("username", sa.String(255), primary_key=True),
        sa.Column("text_version", sa.Integer(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "content_reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("note", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("username", "message_id", name="uq_content_reports_person_message"),
    )
    op.create_index("ix_content_reports_conversation_id", "content_reports", ["conversation_id"])


def downgrade() -> None:
    """Drop the two tables."""
    op.drop_index("ix_content_reports_conversation_id", table_name="content_reports")
    op.drop_table("content_reports")
    op.drop_table("ai_consent")
