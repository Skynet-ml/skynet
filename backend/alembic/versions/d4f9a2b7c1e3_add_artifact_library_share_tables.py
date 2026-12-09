"""Add the sharing tables of library UIs.

Revision ID: d4f9a2b7c1e3
Revises: c3e8f1a4d7b2
Create Date: 2026-12-07 10:00:00.000000

Library UIs get the same sharing as library datasets: one link table (the
active ``revoked_at IS NULL`` row holds ``general_access`` and
``general_role``) and one member-grant table. Both entry foreign keys
cascade, so a deleted entry clears its sharing rows. ``grantee_username`` is
indexed for the "shared with me" listing.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "d4f9a2b7c1e3"
down_revision: str | None = "c3e8f1a4d7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the artifact_library_share_links and artifact_library_share_grants tables."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS artifact_library_share_links (
            token VARCHAR(48) PRIMARY KEY,
            entry_id VARCHAR(36) NOT NULL REFERENCES artifact_library_entries(id) ON DELETE CASCADE,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            revoked_at TIMESTAMP WITH TIME ZONE,
            general_access VARCHAR(16) NOT NULL DEFAULT 'restricted',
            general_role VARCHAR(16) NOT NULL DEFAULT 'viewer'
        )
        """
    )
    op.create_index(
        "ix_artifact_library_share_links_entry_id",
        "artifact_library_share_links",
        ["entry_id"],
        if_not_exists=True,
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS artifact_library_share_grants (
            entry_id VARCHAR(36) NOT NULL REFERENCES artifact_library_entries(id) ON DELETE CASCADE,
            grantee_username VARCHAR(255) NOT NULL,
            role VARCHAR(16) NOT NULL,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            hidden_at TIMESTAMP WITH TIME ZONE,
            PRIMARY KEY (entry_id, grantee_username)
        )
        """
    )
    op.create_index(
        "ix_artifact_library_share_grants_grantee",
        "artifact_library_share_grants",
        ["grantee_username"],
        if_not_exists=True,
    )


def downgrade() -> None:
    """Drop the library UI share tables and their indexes."""
    op.drop_index(
        "ix_artifact_library_share_grants_grantee",
        table_name="artifact_library_share_grants",
        if_exists=True,
    )
    op.execute("DROP TABLE IF EXISTS artifact_library_share_grants")
    op.drop_index(
        "ix_artifact_library_share_links_entry_id",
        table_name="artifact_library_share_links",
        if_exists=True,
    )
    op.execute("DROP TABLE IF EXISTS artifact_library_share_links")
