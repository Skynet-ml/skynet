"""add the stored tokenizers and their checks

Revision ID: a8c3f1e7d264
Revises: e6b2d9f4a7c1
Create Date: 2026-12-26 12:00:00.000000

What the tokenizer job found for each open model, and how well each
tokenizer counts (SKY-1456). Both tables start empty.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a8c3f1e7d264"
down_revision: str | None = "e6b2d9f4a7c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the two tables."""
    op.create_table(
        "stored_tokenizers",
        sa.Column("model", sa.String(length=255), primary_key=True),
        sa.Column("repo", sa.String(length=255), nullable=False),
        sa.Column("commit", sa.String(length=40), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("license", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_stored_tokenizers_sha256", "stored_tokenizers", ["sha256"])
    op.create_table(
        "token_count_checks",
        sa.Column("model", sa.String(length=255), primary_key=True),
        sa.Column("method", sa.String(length=16), primary_key=True),
        sa.Column("tokenizer", sa.String(length=80), primary_key=True),
        sa.Column("turns", sa.Integer(), nullable=False),
        sa.Column("checks", sa.Integer(), nullable=False),
        sa.Column("bad", sa.Integer(), nullable=False),
        sa.Column("last_gap", sa.Float(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("warned_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Remove both tables."""
    op.drop_table("token_count_checks")
    op.drop_index("ix_stored_tokenizers_sha256", table_name="stored_tokenizers")
    op.drop_table("stored_tokenizers")
