"""Delete the tagger's jobs and drop its tables (SKY-1058).

Revision ID: d8513deb266f
Revises: a9e5c3d1b7f2

The tagger and its auto-tag worker are gone. This revision deletes every
``tagging_autotag`` job and the rows that name one of those jobs in the
tables that keep a job id with no FK: ``job_logs``, ``job_progress_events``,
``job_embeddings``, ``notifications``, ``optimization_share_links``,
``optimization_share_grants`` and ``run_folder_items``. The tables with a
cascading FK to ``jobs.optimization_id`` lose their rows with the job. An
auto-tag job reserved no budget, so no billing row changes.

Then it drops ``tagging_session_share_grants``, ``tagging_session_share_links``
and ``tagging_sessions``. aws-deploy migrates before the rollout, so old pods
still run for a short time. On an old pod, the tagger routes and the storage
usage count fail until the new pods replace it. Nothing else reads these
tables.

Every step uses ``IF EXISTS`` or matches no rows on a second run, so the
revision is idempotent. Postgres only, like the revisions that added these
tables: the SQLite test schema comes from the ORM models. The downgrade
creates the three tables again, empty. It cannot bring the deleted rows back.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8513deb266f"
down_revision: str | Sequence[str] | None = "a9e5c3d1b7f2"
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
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in _JOB_ID_TABLES:
        if _has_table(table):
            op.execute(f"DELETE FROM {table} WHERE optimization_id IN ({_TAGGING_JOBS})")
    op.execute(f"DELETE FROM jobs WHERE optimization_id IN ({_TAGGING_JOBS})")
    op.execute("DROP TABLE IF EXISTS tagging_session_share_grants")
    op.execute("DROP TABLE IF EXISTS tagging_session_share_links")
    op.execute("DROP TABLE IF EXISTS tagging_sessions")


def downgrade() -> None:
    """Create the three tagging tables again, empty, with the shape they had before the upgrade."""
    if op.get_bind().dialect.name != "postgresql":
        return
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
            assist JSONB,
            current_index INTEGER NOT NULL DEFAULT 0,
            row_count INTEGER NOT NULL DEFAULT 0,
            tagged_count INTEGER NOT NULL DEFAULT 0,
            pinned BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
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
