"""Drop the tagging tables (SKY-1079).

Revision ID: fcfb3f099b9a
Revises: 09ee878e24f4
Create Date: 2026-12-01 13:00:00.000000

SKY-1058 removed the tagger. Its revision ``d8513deb266f`` deleted the
``tagging_autotag`` jobs and kept ``tagging_sessions``,
``tagging_session_share_links`` and ``tagging_session_share_grants`` for one
deploy, because aws-deploy migrates before the rollout and the old pods still
read ``tagging_sessions``. Merge this revision only after production runs a
build with SKY-1058.

Old pods can create new auto-tag jobs during the SKY-1058 rollout, after
``d8513deb266f`` runs. So this revision first deletes the ``tagging_autotag``
jobs again, with the same table list as ``d8513deb266f``. A table that no
longer exists (``run_folder_items``, dropped by ``09ee878e24f4``) is skipped.
Then it drops the share tables and the sessions. Every step changes nothing on
a second run. The downgrade creates the three tables again, empty, as
``f2b3c4d5e6a7``, ``d9e0f1a2b3c4``, ``a3b4c5d6e7f8`` and ``a7c9e1f3b5d7`` left
them. The deleted jobs and sessions do not come back.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "fcfb3f099b9a"
down_revision: str | Sequence[str] | None = "09ee878e24f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTOTAG_TYPE = "tagging_autotag"
_TAGGING_JOBS = f"SELECT optimization_id FROM jobs WHERE optimization_type = '{AUTOTAG_TYPE}'"

_JOB_ID_TABLES = (
    "job_logs",
    "job_progress_events",
    "job_embeddings",
    "notifications",
    "optimization_share_links",
    "optimization_share_grants",
    "run_folder_items",
)


def _has_table(table: str) -> bool:
    """Return whether ``table`` exists.

    Args:
        table: The table name.

    Returns:
        True when the table exists.
    """
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    """Delete the auto-tag jobs and the rows that name them, then drop the tagging tables."""
    for table in _JOB_ID_TABLES:
        if _has_table(table):
            op.execute(f"DELETE FROM {table} WHERE optimization_id IN ({_TAGGING_JOBS})")
    op.execute(f"DELETE FROM jobs WHERE optimization_id IN ({_TAGGING_JOBS})")
    op.execute("DROP TABLE IF EXISTS tagging_session_share_grants")
    op.execute("DROP TABLE IF EXISTS tagging_session_share_links")
    op.execute("DROP TABLE IF EXISTS tagging_sessions")


def downgrade() -> None:
    """Create the three tagging tables again, empty, with their keys and indexes."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tagging_sessions (
            id VARCHAR(36) PRIMARY KEY,
            username VARCHAR(255) NOT NULL,
            name VARCHAR(200) NOT NULL DEFAULT '',
            phase VARCHAR(20) NOT NULL DEFAULT 'annotating',
            config JSONB NOT NULL DEFAULT '{}'::jsonb,
            columns JSONB NOT NULL DEFAULT '[]'::jsonb,
            data JSONB NOT NULL DEFAULT '[]'::jsonb,
            annotations JSONB NOT NULL DEFAULT '{}'::jsonb,
            current_index INTEGER NOT NULL DEFAULT 0,
            row_count INTEGER NOT NULL DEFAULT 0,
            tagged_count INTEGER NOT NULL DEFAULT 0,
            pinned BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            assist JSONB
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_tagging_sessions_username ON tagging_sessions (username)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_tagging_sessions_user_updated ON tagging_sessions (username, updated_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_tagging_sessions_user_pinned ON tagging_sessions (username, pinned)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tagging_session_share_links (
            token VARCHAR(48) PRIMARY KEY,
            session_id VARCHAR(36) NOT NULL REFERENCES tagging_sessions(id) ON DELETE CASCADE,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            revoked_at TIMESTAMP WITH TIME ZONE,
            general_access VARCHAR(16) NOT NULL DEFAULT 'restricted',
            general_role VARCHAR(16) NOT NULL DEFAULT 'viewer'
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_tagging_session_share_links_session_id "
        "ON tagging_session_share_links (session_id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tagging_session_share_grants (
            session_id VARCHAR(36) NOT NULL REFERENCES tagging_sessions(id) ON DELETE CASCADE,
            grantee_username VARCHAR(255) NOT NULL,
            role VARCHAR(16) NOT NULL,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            hidden_at TIMESTAMP WITH TIME ZONE,
            PRIMARY KEY (session_id, grantee_username)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_tagging_session_share_grants_grantee "
        "ON tagging_session_share_grants (grantee_username)"
    )
