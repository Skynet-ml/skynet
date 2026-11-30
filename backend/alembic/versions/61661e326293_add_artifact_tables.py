"""Add the artifact tables (SKY-1046).

Revision ID: 61661e326293
Revises: c7d3f9a2b5e1
Create Date: 2026-11-29 12:00:00.000000

One revision creates every table that the artifact issues need, so the issues
that build on it in parallel add no second Alembic head. An artifact belongs to
one chat: deleting the chat deletes the artifact, and deleting the artifact
deletes its versions, storage, library entries, shares, jobs and connector
grants.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "61661e326293"
down_revision: str | Sequence[str] | None = "c7d3f9a2b5e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _artifact_fk(*, primary_key: bool = False) -> sa.Column:
    """Build the ``artifact_id`` column that cascades from ``artifacts``.

    Args:
        primary_key: Whether the column is part of the table's primary key.

    Returns:
        The column.
    """
    return sa.Column(
        "artifact_id",
        sa.String(36),
        sa.ForeignKey("artifacts.id", ondelete="CASCADE"),
        primary_key=primary_key,
        nullable=False,
    )


def _timestamp(name: str) -> sa.Column:
    """Build a required timezone-aware timestamp column.

    Args:
        name: The column name.

    Returns:
        The column.
    """
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def upgrade() -> None:
    """Create the seven artifact tables and their indexes."""
    op.create_table(
        "artifacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("latest_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dataset_id", sa.String(36), nullable=True),
        sa.Column("budget_id", sa.String(64), nullable=True),
        sa.Column("budget_cap_cents", sa.Integer(), nullable=True),
        sa.Column("first_label_write_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_index("ix_artifacts_username", "artifacts", ["username"])
    op.create_index("ix_artifacts_conversation_id", "artifacts", ["conversation_id"])

    op.create_table(
        "artifact_versions",
        _artifact_fk(primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("message_id", sa.String(64), nullable=True),
        _timestamp("created_at"),
    )

    op.create_table(
        "artifact_storage",
        _artifact_fk(primary_key=True),
        sa.Column("key", sa.String(255), primary_key=True),
        sa.Column("value", _JSON, nullable=True),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        _timestamp("updated_at"),
    )

    op.create_table(
        "artifact_library_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        _artifact_fk(),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        _timestamp("created_at"),
        sa.UniqueConstraint("username", "artifact_id", name="uq_artifact_library_entries_owner_artifact"),
    )
    op.create_index("ix_artifact_library_entries_username", "artifact_library_entries", ["username"])
    op.create_index("ix_artifact_library_entries_artifact_id", "artifact_library_entries", ["artifact_id"])

    op.create_table(
        "artifact_shares",
        sa.Column("token", sa.String(48), primary_key=True),
        _artifact_fk(),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=False),
        _timestamp("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_artifact_shares_artifact_id", "artifact_shares", ["artifact_id"])
    op.create_index("ix_artifact_shares_created_by", "artifact_shares", ["created_by"])

    op.create_table(
        "artifact_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        _artifact_fk(),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("request", _JSON, nullable=False),
        sa.Column("result", _JSON, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("cost_cents", sa.Integer(), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_index("ix_artifact_jobs_artifact_id", "artifact_jobs", ["artifact_id"])
    op.create_index("ix_artifact_jobs_username", "artifact_jobs", ["username"])
    op.create_index("ix_artifact_jobs_status_created", "artifact_jobs", ["status", "created_at"])

    op.create_table(
        "artifact_connector_grants",
        _artifact_fk(primary_key=True),
        sa.Column("connector", sa.String(64), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        _timestamp("created_at"),
    )
    op.create_index("ix_artifact_connector_grants_username", "artifact_connector_grants", ["username"])


def downgrade() -> None:
    """Drop the seven artifact tables, children first."""
    op.drop_table("artifact_connector_grants")
    op.drop_table("artifact_jobs")
    op.drop_table("artifact_shares")
    op.drop_table("artifact_library_entries")
    op.drop_table("artifact_storage")
    op.drop_table("artifact_versions")
    op.drop_table("artifacts")
