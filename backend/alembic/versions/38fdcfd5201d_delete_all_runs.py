"""Delete every stored run before the harness switch (SKY-1089).

Revision ID: 38fdcfd5201d
Revises: fcfb3f099b9a
Create Date: 2026-12-01 16:00:00.000000

Old runs used the in-process agent loop. A stored run that resumes on the new
harness path fails, so this revision deletes every job (Gilad, 2026-12-01).

``gepa_checkpoints``, ``blackbox_agent_runs``, ``run_calls``,
``run_candidates``, ``agent_steps``, ``agent_effects`` and ``sandbox_trials``
reference ``jobs.optimization_id`` with ``ON DELETE CASCADE``, so the job
delete removes their rows. The tables in ``_JOB_ID_TABLES`` name a job with no
foreign key, so their rows go first, as ``fcfb3f099b9a`` does. A table that no
longer exists is skipped.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "38fdcfd5201d"
down_revision: str | Sequence[str] | None = "fcfb3f099b9a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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
    """Delete the rows that name a job, then every job and its cascaded rows."""
    for table in _JOB_ID_TABLES:
        if _has_table(table):
            op.execute(f"DELETE FROM {table} WHERE optimization_id IN (SELECT optimization_id FROM jobs)")
    op.execute("DELETE FROM jobs")


def downgrade() -> None:
    """Do nothing: the deleted runs cannot come back, and no schema changed."""
