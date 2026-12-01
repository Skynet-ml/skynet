"""Give library entries their own versions and shares a receiver (SKY-1057).

Revision ID: b3f7d2a9c4e1
Revises: c4f8a2d6e0b3
Create Date: 2026-11-30 18:00:00.000000

A library entry now keeps its own content and versions, so it outlives the
chat and the artifact it came from. A share now names its receiver, copies
the UI code and manifest at one version, and has a status. Until this
revision no route wrote either table, so the upgrade replaces both tables
and copies no rows. Artifacts get the setup state and the network choice of
a shared UI, and the library entry they opened from.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b3f7d2a9c4e1"
down_revision: str | Sequence[str] | None = "c4f8a2d6e0b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _timestamp(name: str, *, nullable: bool = False) -> sa.Column:
    """Build a timezone-aware timestamp column.

    Args:
        name: The column name.
        nullable: Whether the column allows null.

    Returns:
        The column.
    """
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _artifact_fk() -> sa.Column:
    """Build the required ``artifact_id`` column that cascades from ``artifacts``.

    Returns:
        The column.
    """
    return sa.Column("artifact_id", sa.String(36), sa.ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False)


def _drop_old_tables() -> None:
    """Drop the library and share tables of revision 61661e326293."""
    op.drop_index("ix_artifact_shares_created_by", table_name="artifact_shares")
    op.drop_index("ix_artifact_shares_artifact_id", table_name="artifact_shares")
    op.drop_table("artifact_shares")
    op.drop_index("ix_artifact_library_entries_artifact_id", table_name="artifact_library_entries")
    op.drop_index("ix_artifact_library_entries_username", table_name="artifact_library_entries")
    op.drop_table("artifact_library_entries")


def upgrade() -> None:
    """Replace the library and share tables and add the setup columns."""
    _drop_old_tables()
    op.create_table(
        "artifact_library_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("source_artifact_id", sa.String(36), nullable=True),
        sa.Column("shared_by", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("latest_version", sa.Integer(), nullable=False, server_default="0"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_index("ix_artifact_library_entries_username", "artifact_library_entries", ["username"])
    op.create_index(
        "ix_artifact_library_entries_source_artifact_id", "artifact_library_entries", ["source_artifact_id"]
    )
    op.create_table(
        "artifact_library_versions",
        sa.Column(
            "entry_id",
            sa.String(36),
            sa.ForeignKey("artifact_library_entries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("manifest", _JSON, nullable=False),
        _timestamp("created_at"),
    )
    op.create_table(
        "artifact_shares",
        sa.Column("id", sa.String(36), primary_key=True),
        _artifact_fk(),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column("recipient_email", sa.String(255), nullable=False),
        sa.Column("recipient_username", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("manifest", _JSON, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("entry_id", sa.String(36), nullable=True),
        _timestamp("created_at"),
        _timestamp("responded_at", nullable=True),
    )
    op.create_index("ix_artifact_shares_artifact_id", "artifact_shares", ["artifact_id"])
    op.create_index("ix_artifact_shares_created_by", "artifact_shares", ["created_by"])
    op.create_index("ix_artifact_shares_recipient_username", "artifact_shares", ["recipient_username"])
    op.add_column("artifacts", sa.Column("library_entry_id", sa.String(36), nullable=True))
    op.add_column("artifacts", sa.Column("setup_state", sa.String(16), nullable=True))
    op.add_column("artifacts", sa.Column("network_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    """Drop the setup columns and restore the tables of revision 61661e326293, empty."""
    op.drop_column("artifacts", "network_enabled")
    op.drop_column("artifacts", "setup_state")
    op.drop_column("artifacts", "library_entry_id")
    op.drop_index("ix_artifact_shares_recipient_username", table_name="artifact_shares")
    op.drop_index("ix_artifact_shares_created_by", table_name="artifact_shares")
    op.drop_index("ix_artifact_shares_artifact_id", table_name="artifact_shares")
    op.drop_table("artifact_shares")
    op.drop_table("artifact_library_versions")
    op.drop_index("ix_artifact_library_entries_source_artifact_id", table_name="artifact_library_entries")
    op.drop_index("ix_artifact_library_entries_username", table_name="artifact_library_entries")
    op.drop_table("artifact_library_entries")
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
        _timestamp("revoked_at", nullable=True),
    )
    op.create_index("ix_artifact_shares_artifact_id", "artifact_shares", ["artifact_id"])
    op.create_index("ix_artifact_shares_created_by", "artifact_shares", ["created_by"])
