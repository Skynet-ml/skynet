"""Drop the run folder tables (SKY-1039).

Revision ID: 09ee878e24f4
Revises: d5a9b3e7f1c4
Create Date: 2026-12-01 12:00:00.000000

SKY-1035 removed run folders from the code. Its revision ``c7d3f9a2b5e1`` kept
``run_folders``, ``run_folder_items``, ``run_folder_share_links`` and
``run_folder_share_grants`` for one deploy, because aws-deploy migrates before
the rollout and the old pods still read them. Merge this revision only after
production runs a build with SKY-1035, so no running code reads the tables.

A run that was in a folder stays a normal run, and its direct shares in
``optimization_share_grants`` stay. The folder shares go first, so no folder
access outlives its folder. Every drop uses ``IF EXISTS``, so a second run
changes nothing. The downgrade creates the four tables again, empty, as
``a7c3e9f1b2d4`` and ``a7c9e1f3b5d7`` left them.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "09ee878e24f4"
down_revision: str | Sequence[str] | None = "d5a9b3e7f1c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the folder share tables, then the folder items and the folders."""
    op.execute("DROP TABLE IF EXISTS run_folder_share_grants")
    op.execute("DROP TABLE IF EXISTS run_folder_share_links")
    op.execute("DROP TABLE IF EXISTS run_folder_items")
    op.execute("DROP TABLE IF EXISTS run_folders")


def downgrade() -> None:
    """Create the four run folder tables again, empty, with their keys and indexes."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS run_folders (
            id VARCHAR(36) PRIMARY KEY,
            owner_username VARCHAR(255) NOT NULL,
            name VARCHAR(255) NOT NULL,
            parent_id VARCHAR(36),
            editors_can_share BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_run_folders_owner_username ON run_folders (owner_username)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_run_folders_parent_id ON run_folders (parent_id)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS run_folder_share_links (
            token VARCHAR(48) PRIMARY KEY,
            folder_id VARCHAR(36) NOT NULL,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            revoked_at TIMESTAMP WITH TIME ZONE,
            general_access VARCHAR(16) NOT NULL DEFAULT 'restricted',
            general_role VARCHAR(16) NOT NULL DEFAULT 'viewer'
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_run_folder_share_links_folder_id ON run_folder_share_links (folder_id)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS run_folder_share_grants (
            folder_id VARCHAR(36) NOT NULL,
            grantee_username VARCHAR(255) NOT NULL,
            role VARCHAR(16) NOT NULL,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            hidden_at TIMESTAMP WITH TIME ZONE,
            PRIMARY KEY (folder_id, grantee_username)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_run_folder_share_grants_folder_id ON run_folder_share_grants (folder_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_run_folder_share_grants_grantee ON run_folder_share_grants (grantee_username)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS run_folder_items (
            optimization_id VARCHAR(36) PRIMARY KEY,
            folder_id VARCHAR(36) NOT NULL,
            added_by VARCHAR(255) NOT NULL,
            added_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_run_folder_items_folder_id ON run_folder_items (folder_id)")
