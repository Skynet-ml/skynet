"""Delete the tagger's auto-tag jobs (SKY-1058).

Revision ID: d8513deb266f
Revises: c4f8a2d6e0b3

The tagger and its auto-tag worker are gone. This revision deletes every
``tagging_autotag`` job and the rows that name one of those jobs in the
tables that keep a job id with no FK: ``job_logs``, ``job_progress_events``,
``job_embeddings``, ``notifications``, ``optimization_share_links``,
``optimization_share_grants`` and ``run_folder_items``. The tables with a
cascading FK to ``jobs.optimization_id`` lose their rows with the job. An
auto-tag job reserved no budget, so no billing row changes.

It keeps ``tagging_sessions``, ``tagging_session_share_links`` and
``tagging_session_share_grants``: aws-deploy migrates before the rollout, and
the old pods still read ``tagging_sessions`` in the storage usage count on
every quota check. The new ORM does not map the three tables, and nothing new
reads or writes them. A later revision drops them after this deploy.

Every step matches no rows on a second run, so the revision is idempotent.
Postgres only, like the revisions that added these tables: the SQLite test
schema comes from the ORM models. The downgrade does nothing: it cannot bring
the deleted jobs back.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8513deb266f"
down_revision: str | Sequence[str] | None = "c4f8a2d6e0b3"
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
    """Delete the auto-tag jobs and the rows that name them."""
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in _JOB_ID_TABLES:
        if _has_table(table):
            op.execute(f"DELETE FROM {table} WHERE optimization_id IN ({_TAGGING_JOBS})")
    op.execute(f"DELETE FROM jobs WHERE optimization_id IN ({_TAGGING_JOBS})")


def downgrade() -> None:
    """Do nothing: the schema is unchanged and the deleted jobs stay gone."""
