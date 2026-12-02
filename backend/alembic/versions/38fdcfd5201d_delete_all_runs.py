"""Delete every stored run before the harness switch (SKY-1089).

Revision ID: 38fdcfd5201d
Revises: fcfb3f099b9a
Create Date: 2026-12-01 16:00:00.000000

Old runs used the in-process agent loop. A stored run that resumes on the new
harness path fails, so this revision deletes every job (Gilad, 2026-12-01).
Active runs go too, on purpose. The revision deletes every run that exists
when it runs. A run that an old API pod accepts during the rollout, after this
revision commits, can survive. That gap is accepted: the runs are deleted only
once, and the window is the rollout time.

The steps follow the app's run delete (``delete_run_rows``,
``mark_run_packs`` and ``BudgetService.close_for_deleted_jobs``):

- Each budget of a job is closed and detached, and its unstarted holds are
  released, so no money stays held. ``wallet_ledger`` and
  ``execution_budgets`` are billing records, so they keep their rows.
- Each pack that a step points at gets ``needs_rewrite``, so the compactor
  removes the step bytes from packs that tree objects also use.
- ``continuous_cycles`` and ``continuous_plans`` are cleared, because every
  plan names a run.
- ``DELETE FROM jobs`` removes the rows of ``gepa_checkpoints``,
  ``blackbox_agent_runs``, ``run_calls``, ``run_candidates``, ``agent_steps``,
  ``agent_effects`` and ``sandbox_trials`` through ``ON DELETE CASCADE``.
- The tables in ``_JOB_ID_TABLES`` name a job with no foreign key. Their rows
  go after the job delete: every row whose job no longer exists. This also
  removes the rows that an old pod writes for a deleted job while the
  revision runs.

Every step matches no rows on a second run, and a missing table is skipped.
Postgres only, like ``f3a9c2d81b56``: the SQLite test schema comes from the
ORM models. Step log shards other than the main database keep their
``agent_steps`` rows. The downgrade does nothing: it cannot bring the deleted
rows back.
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
)


def _has_table(table: str) -> bool:
    """Return whether ``table`` exists.

    Args:
        table: The table name.

    Returns:
        True when the table exists.
    """
    return sa.inspect(op.get_bind()).has_table(table)


def _close_budgets() -> None:
    """Release the holds of every job's budget, then close and detach those budgets.

    This is ``BudgetService.close_for_deleted_jobs`` in SQL, as in
    ``f3a9c2d81b56``. A reserved operation never started, so its units go back
    to the budget and the wallet reserve. Dispatched work keeps its coverage
    until its usage reconciles. A blocked budget keeps its state and reason.
    """
    if not (_has_table("execution_budgets") and _has_table("execution_operations")):
        return
    budgets = "SELECT id FROM execution_budgets WHERE job_id IN (SELECT optimization_id FROM jobs)"
    # Each UPDATE below reads a new snapshot. A reserve() locks the wallet and the budget, not the job, so
    # without these locks a reserve could commit between the UPDATEs and leave its units held for good.
    op.execute(f"{budgets} ORDER BY id FOR UPDATE")
    op.execute(
        f"""
        UPDATE execution_budgets AS budget
        SET reserved_units = budget.reserved_units - held.units,
            wallet_reserved_units = budget.wallet_reserved_units - held.wallet_units
        FROM (
            SELECT budget_id, SUM(max_units) AS units, SUM(max_wallet_units) AS wallet_units
            FROM execution_operations
            WHERE state = 'reserved' AND budget_id IN ({budgets})
            GROUP BY budget_id
        ) AS held
        WHERE budget.id = held.budget_id
        """
    )
    op.execute(
        f"""
        UPDATE execution_operations SET state = 'released', updated_at = now()
        WHERE state = 'reserved' AND budget_id IN ({budgets})
        """
    )
    op.execute(
        f"""
        UPDATE execution_budgets
        SET blocked_reason = CASE WHEN state = 'blocked' THEN blocked_reason ELSE 'job_deleted' END,
            state = CASE WHEN state = 'blocked' THEN state ELSE 'closed' END,
            job_id = NULL,
            updated_at = now()
        WHERE id IN ({budgets})
        """
    )


def _mark_packs() -> None:
    """Mark for rewrite each pack that a step points at, as ``mark_run_packs`` does."""
    if _has_table("storage_packs") and _has_table("agent_steps"):
        op.execute(
            "UPDATE storage_packs SET needs_rewrite = true WHERE pack_key IN (SELECT DISTINCT pack_key FROM agent_steps)"
        )


def upgrade() -> None:
    """Lock the jobs, close the budgets, mark the packs, then delete every job and every row that names one."""
    if op.get_bind().dialect.name != "postgresql":
        return
    # Lock the jobs before any budget, as the app does (job, wallet, budget; SKY-733). EXCLUSIVE also
    # conflicts with a worker's SELECT ... FOR UPDATE, so the migration waits for that worker to commit.
    op.execute("LOCK TABLE jobs IN EXCLUSIVE MODE")
    _close_budgets()
    _mark_packs()
    if _has_table("continuous_cycles"):
        op.execute("DELETE FROM continuous_cycles")
    if _has_table("continuous_plans"):
        op.execute("DELETE FROM continuous_plans")
    op.execute("DELETE FROM jobs")
    for table in _JOB_ID_TABLES:
        if _has_table(table):
            # NULL NOT IN an empty set is true, so a row with no job (a news notification) needs the NULL check.
            op.execute(
                f"DELETE FROM {table} WHERE optimization_id IS NOT NULL "
                "AND optimization_id NOT IN (SELECT optimization_id FROM jobs)"
            )


def downgrade() -> None:
    """Do nothing: the deleted runs cannot come back, and no schema changed."""
