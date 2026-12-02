"""Run the SKY-1089 migration on seeded rows in a real PostgreSQL database.

The migration deletes every job with its rows, closes the jobs' budgets,
clears the continuous plans and marks the step packs for rewrite. Only
PostgreSQL runs it, so this module needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. Each test works in its own
schema and drops it afterwards. Never point the URL at staging or production.
"""

from __future__ import annotations

import importlib.util
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import OperationalError

from ...config import app_env
from ..models import Base

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_MIGRATION = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "38fdcfd5201d_delete_all_runs.py"


def _load_migration() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1089_delete_all_runs", _MIGRATION)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load_migration()

_JOBS = ("run-a", "run-b")
_SIDE_TABLES = (
    "job_logs",
    "job_progress_events",
    "job_embeddings",
    "notifications",
    "optimization_share_links",
    "optimization_share_grants",
    "gepa_checkpoints",
    "blackbox_agent_runs",
    "run_calls",
    "run_candidates",
    "sandbox_trials",
    "agent_steps",
    "agent_effects",
)
_RUN_ID_TABLES = ("agent_steps", "agent_effects")


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Yield an engine on a fresh schema made from the ORM models, dropped after."""
    schema = f"sky1089_test_{uuid4().hex}"
    url = TEST_DB_URL
    assert url is not None  # pytestmark skips the module without a URL.
    admin = create_engine(url)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    schema_engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(schema_engine)
        yield schema_engine
    finally:
        schema_engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def conn(engine: Engine) -> Iterator[Connection]:
    """Yield a connection to the test schema.

    Args:
        engine: The test schema engine.
    """
    with engine.connect() as connection:
        yield connection


def _seed(connection: Connection) -> None:
    """Write two jobs with rows in every table that names a job, a budget, a plan and packs.

    Args:
        connection: The test schema connection.
    """
    tables = Base.metadata.tables
    now = datetime.now(UTC)
    connection.execute(
        tables["jobs"].insert(), [{"optimization_id": i, "optimization_type": "blackbox", "payload": {}} for i in _JOBS]
    )
    connection.execute(
        tables["job_logs"].insert(),
        [{"optimization_id": i, "level": "INFO", "logger": "t", "message": "m"} for i in _JOBS],
    )
    connection.execute(tables["job_progress_events"].insert(), [{"optimization_id": i} for i in _JOBS])
    connection.execute(tables["job_embeddings"].insert(), [{"optimization_id": i} for i in _JOBS])
    connection.execute(
        tables["notifications"].insert(),
        [{"username": "u", "event_type": "done", "optimization_id": i} for i in _JOBS],
    )
    connection.execute(
        tables["notifications"].insert(),
        [{"id": "news", "username": "u", "event_type": "product_news", "optimization_id": None}],
    )
    connection.execute(
        tables["optimization_share_links"].insert(),
        [{"token": f"tok-{i}", "optimization_id": i, "created_by": "u"} for i in _JOBS],
    )
    connection.execute(
        tables["optimization_share_grants"].insert(),
        [{"optimization_id": i, "grantee_username": "g", "role": "viewer", "created_by": "u"} for i in _JOBS],
    )
    connection.execute(tables["gepa_checkpoints"].insert(), [{"optimization_id": i, "data": b"x"} for i in _JOBS])
    connection.execute(
        tables["blackbox_agent_runs"].insert(),
        [{"optimization_id": i, "run_id": 1, "phase": "propose", "status": "done"} for i in _JOBS],
    )
    connection.execute(
        tables["run_calls"].insert(),
        [
            {
                "id": n,
                "optimization_id": i,
                "candidate_id": "c",
                "seq": 0,
                "kind": "model",
                "started_at": now,
                "status": "done",
            }
            for n, i in enumerate(_JOBS, start=1)
        ],
    )
    connection.execute(
        tables["run_candidates"].insert(),
        [{"optimization_id": i, "candidate_id": "c", "state": "done"} for i in _JOBS],
    )
    connection.execute(
        tables["sandbox_trials"].insert(),
        [{"optimization_id": i, "trial_key": "t", "fingerprint": "f"} for i in _JOBS],
    )
    connection.execute(
        tables["agent_effects"].insert(), [{"run_id": i, "effect_key": "e", "state": "done"} for i in _JOBS]
    )
    connection.execute(
        tables["storage_packs"].insert(),
        [
            {"pack_key": "pack-steps", "worker_id": "w", "byte_size": 10},
            {"pack_key": "pack-trees", "worker_id": "w", "byte_size": 10},
        ],
    )
    connection.execute(
        tables["agent_steps"].insert(),
        [
            {
                "step_id": f"{i}:a:0",
                "run_id": i,
                "agent_id": "a",
                "seq": 0,
                "kind": "command",
                "execution_generation": 0,
                "grant_list_id": "g",
                "pack_key": "pack-steps",
                "pack_offset": 0,
                "pack_length": 1,
            }
            for i in _JOBS
        ],
    )
    connection.execute(
        tables["wallet_ledger"].insert(),
        [
            {"id": n, "username": "u", "delta_cents": -1, "kind": "run", "optimization_id": i}
            for n, i in enumerate(_JOBS)
        ],
    )
    connection.execute(
        tables["continuous_plans"].insert(),
        [
            {
                "id": "plan",
                "username": "u",
                "source_optimization_id": "run-a",
                "incumbent_optimization_id": "run-a",
                "schedule": "monthly",
                "cycle_budget_cents": 1,
            }
        ],
    )
    connection.execute(
        tables["continuous_cycles"].insert(),
        [{"id": "cycle", "plan_id": "plan", "slot": "s", "month": "2026-12", "status": "done"}],
    )
    connection.execute(
        tables["execution_budgets"].insert(),
        [
            {
                "id": "budget",
                "username": "u",
                "creation_key": "budget",
                "creation_fingerprint": "f",
                "total_cents": 100,
                "state": "open",
                "job_id": "run-a",
                "reserved_units": 10,
                "wallet_reserved_units": 4,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    connection.execute(
        tables["execution_operations"].insert(),
        [
            {
                "id": "op-reserved",
                "budget_id": "budget",
                "operation_key": "reserved",
                "attempt": 1,
                "generation": 0,
                "phase": "run",
                "cost_kind": "model",
                "request_fingerprint": "r",
                "admission_fingerprint": "a",
                "price_snapshot": {},
                "state": "reserved",
                "max_units": 10,
                "max_wallet_units": 4,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    connection.commit()


def _upgrade(connection: Connection) -> None:
    """Run the migration's upgrade on ``connection`` and commit.

    Args:
        connection: The test schema connection.
    """
    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
    connection.commit()


def _count(connection: Connection, table: str) -> int:
    """Return the row count of ``table``.

    Args:
        connection: The test schema connection.
        table: The table name.

    Returns:
        The row count.
    """
    return connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def _snapshot(connection: Connection) -> dict[str, object]:
    """Return the state that the migration changes.

    Args:
        connection: The test schema connection.

    Returns:
        The budget, the operation state, the pack marks and the notification ids.
    """
    return {
        "budget": tuple(
            connection.execute(
                text(
                    "SELECT state, blocked_reason, job_id, reserved_units, wallet_reserved_units "
                    "FROM execution_budgets WHERE id = 'budget'"
                )
            ).one()
        ),
        "operation": connection.execute(
            text("SELECT state FROM execution_operations WHERE id = 'op-reserved'")
        ).scalar_one(),
        "packs": {
            row[0]: row[1] for row in connection.execute(text("SELECT pack_key, needs_rewrite FROM storage_packs"))
        },
        "notifications": {row[0] for row in connection.execute(text("SELECT id FROM notifications"))},
    }


def test_upgrade_deletes_every_run_and_closes_its_budget(conn: Connection) -> None:
    """Delete every job and the rows that name one, release the hold and mark the step packs."""
    _seed(conn)
    for table in _SIDE_TABLES:
        column = "run_id" if table in _RUN_ID_TABLES else "optimization_id"
        assert conn.execute(text(f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL")).scalar_one() == len(
            _JOBS
        ), table

    _upgrade(conn)

    assert _count(conn, "jobs") == 0
    for table in _SIDE_TABLES:
        column = "run_id" if table in _RUN_ID_TABLES else "optimization_id"
        assert conn.execute(text(f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL")).scalar_one() == 0, table
    assert _count(conn, "continuous_plans") == 0
    assert _count(conn, "continuous_cycles") == 0
    assert _count(conn, "wallet_ledger") == len(_JOBS)
    state = _snapshot(conn)
    assert state["budget"] == ("closed", "job_deleted", None, 0, 0)
    assert state["operation"] == "released"
    assert state["packs"] == {"pack-steps": True, "pack-trees": False}
    assert state["notifications"] == {"news"}


def test_upgrade_deletes_rows_of_a_job_that_is_already_gone(conn: Connection) -> None:
    """Delete side-table rows whose job no longer exists, as an old pod writes them during the rollout."""
    tables = Base.metadata.tables
    conn.execute(
        tables["job_logs"].insert(), [{"optimization_id": "gone", "level": "INFO", "logger": "t", "message": "m"}]
    )
    conn.commit()

    _upgrade(conn)

    assert _count(conn, "job_logs") == 0


def test_upgrade_runs_twice_with_no_change(conn: Connection) -> None:
    """Run the upgrade again with no change, then run the no-op downgrade."""
    _seed(conn)
    _upgrade(conn)
    before = _snapshot(conn)

    _upgrade(conn)
    assert _snapshot(conn) == before
    assert _count(conn, "jobs") == 0

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
    conn.commit()
    assert _snapshot(conn) == before


def _reserve_concurrently(engine: Engine) -> bool:
    """Reserve 7 more units on budget ``budget-b`` from another session, as ``reserve()`` does.

    ``reserve()`` locks the budget, not the job. A lock timeout stands for a reserve that must wait for the
    migration.

    Args:
        engine: The test schema engine.

    Returns:
        True when the reserve committed, False when it had to wait.
    """
    now = datetime.now(UTC)
    try:
        with engine.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '500ms'"))
            other.execute(text("SELECT id FROM execution_budgets WHERE id = 'budget-b' FOR UPDATE"))
            other.execute(
                Base.metadata.tables["execution_operations"].insert(),
                [
                    {
                        "id": "op-late",
                        "budget_id": "budget-b",
                        "operation_key": "late",
                        "attempt": 1,
                        "generation": 0,
                        "phase": "run",
                        "cost_kind": "model",
                        "request_fingerprint": "r",
                        "admission_fingerprint": "a",
                        "price_snapshot": {},
                        "state": "reserved",
                        "max_units": 7,
                        "max_wallet_units": 3,
                        "created_at": now,
                        "updated_at": now,
                    }
                ],
            )
            other.execute(
                text(
                    "UPDATE execution_budgets SET reserved_units = reserved_units + 7, "
                    "wallet_reserved_units = wallet_reserved_units + 3 WHERE id = 'budget-b'"
                )
            )
        return True
    except OperationalError:
        return False


def test_upgrade_keeps_budget_units_consistent_with_a_concurrent_reserve(
    conn: Connection, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make a reserve that starts between the budget UPDATEs wait, so no held unit is lost.

    Budget ``budget-b`` holds no units, so the first UPDATE does not lock it. Without the budget row locks, the
    reserve commits there and the next UPDATE releases its operation but keeps its units.
    """
    _seed(conn)
    now = datetime.now(UTC)
    conn.execute(
        Base.metadata.tables["execution_budgets"].insert(),
        [
            {
                "id": "budget-b",
                "username": "u",
                "creation_key": "budget-b",
                "creation_fingerprint": "f",
                "total_cents": 100,
                "state": "open",
                "job_id": "run-b",
                "reserved_units": 0,
                "wallet_reserved_units": 0,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    conn.commit()
    real_op = migration.op
    reserved: list[bool] = []

    def execute(sql: object, *args: object, **kwargs: object) -> object:
        """Run the statement, then try a reserve right after the first budget UPDATE.

        Args:
            sql: The statement.
            *args: Positional arguments for ``op.execute``.
            **kwargs: Keyword arguments for ``op.execute``.

        Returns:
            The result of ``op.execute``.
        """
        result = real_op.execute(sql, *args, **kwargs)
        if not reserved and "UPDATE execution_budgets AS budget" in str(sql):
            reserved.append(_reserve_concurrently(engine))
        return result

    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=execute, get_bind=real_op.get_bind))

    _upgrade(conn)

    assert reserved == [False]
    budgets = conn.execute(
        text("SELECT id, state, reserved_units, wallet_reserved_units FROM execution_budgets ORDER BY id")
    ).all()
    assert [tuple(row) for row in budgets] == [("budget", "closed", 0, 0), ("budget-b", "closed", 0, 0)]
    assert conn.execute(text("SELECT count(*) FROM execution_operations WHERE state = 'reserved'")).scalar_one() == 0


def test_upgrade_waits_for_a_worker_that_holds_a_job_row(conn: Connection, engine: Engine) -> None:
    """Let a worker that holds a job row with FOR UPDATE and then updates it finish with no deadlock."""
    _seed(conn)
    errors: list[BaseException] = []

    def run_migration() -> None:
        """Run the upgrade and keep any error."""
        try:
            _upgrade(conn)
        except BaseException as exc:
            errors.append(exc)

    with engine.connect() as worker:
        worker.execute(text("SELECT optimization_id FROM jobs WHERE optimization_id = 'run-a' FOR UPDATE"))
        thread = threading.Thread(target=run_migration)
        thread.start()
        # Give the migration time to queue for its table lock; deadlock_timeout is 1 s.
        time.sleep(1.5)
        worker.execute(text("UPDATE jobs SET status = 'paused' WHERE optimization_id = 'run-a'"))
        worker.commit()
    thread.join(timeout=30)

    assert not thread.is_alive()
    assert errors == []
    assert _count(conn, "jobs") == 0


def _operation(op_id: str, budget_id: str, cost_kind: str, state: str, held: tuple[int, int, int, int]) -> dict:
    """Return an ``execution_operations`` row.

    Args:
        op_id: Operation ID, also its key.
        budget_id: Budget of the operation.
        cost_kind: ``agent_lease``, ``model`` or ``sandbox``.
        state: Operation state.
        held: Max units, max wallet units, actual units and actual wallet units.

    Returns:
        The row.
    """
    now = datetime.now(UTC)
    max_units, max_wallet_units, actual_units, actual_wallet_units = held
    return {
        "id": op_id,
        "budget_id": budget_id,
        "operation_key": op_id,
        "attempt": 1,
        "generation": 0,
        "phase": "run",
        "cost_kind": cost_kind,
        "request_fingerprint": "r",
        "admission_fingerprint": "a",
        "price_snapshot": {},
        "state": state,
        "max_units": max_units,
        "max_wallet_units": max_wallet_units,
        "actual_units": actual_units,
        "actual_wallet_units": actual_wallet_units,
        "created_at": now,
        "updated_at": now,
    }


def test_upgrade_ends_in_flight_lease_slices_and_model_calls(conn: Connection) -> None:
    """Settle lease slices and release dispatched model calls; leave work that reconciliation still settles."""
    _seed(conn)
    tables = Base.metadata.tables
    now = datetime.now(UTC)
    # Budget "budget" already holds 10 and 4 for op-reserved. The three new operations there must stay held.
    # Budget "budget-b" holds only work that the migration ends: 4 + 5 + 3 units and 2 + 2 + 1 wallet units.
    conn.execute(
        tables["execution_budgets"].insert(),
        [
            {
                "id": "budget-b",
                "username": "u",
                "creation_key": "budget-b",
                "creation_fingerprint": "f",
                "total_cents": 100,
                "state": "open",
                "job_id": "run-b",
                "reserved_units": 12,
                "wallet_reserved_units": 5,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    conn.execute(
        tables["execution_operations"].insert(),
        [
            _operation("lease-dispatched", "budget-b", "agent_lease", "dispatched", (6, 3, 2, 1)),
            _operation("lease-pending", "budget-b", "agent_lease", "pending", (5, 2, 0, 0)),
            _operation("model-dispatched", "budget-b", "model", "dispatched", (3, 1, 0, 0)),
            _operation("model-pending", "budget", "model", "pending", (2, 1, 0, 0)),
            _operation("sandbox-dispatched", "budget", "sandbox", "dispatched", (7, 2, 0, 0)),
            _operation("lease-refused", "budget", "agent_lease", "pending", (4, 1, 0, 0)),
        ],
    )
    conn.execute(
        tables["execution_usage_evidence"].insert(),
        [
            {
                "id": "evidence-refused",
                "operation_id": "lease-refused",
                "evidence_key": "refused",
                "fingerprint": "f",
                "actual_units": 0,
                "actual_wallet_units": 0,
                "billed_cents": 0,
                "final": False,
                "issue": "funding_lost",
                "evidence": {},
                "created_at": now,
            }
        ],
    )
    conn.execute(
        text("UPDATE execution_budgets SET reserved_units = 23, wallet_reserved_units = 8 WHERE id = 'budget'")
    )
    conn.commit()

    _upgrade(conn)

    budgets = conn.execute(
        text("SELECT id, state, reserved_units, wallet_reserved_units FROM execution_budgets ORDER BY id")
    ).all()
    assert [tuple(row) for row in budgets] == [("budget", "closed", 13, 4), ("budget-b", "closed", 0, 0)]
    states = {row[0]: row[1] for row in conn.execute(text("SELECT id, state FROM execution_operations"))}
    assert states == {
        "op-reserved": "released",
        "lease-dispatched": "settled",
        "lease-pending": "settled",
        "model-dispatched": "released",
        "model-pending": "pending",
        "sandbox-dispatched": "dispatched",
        "lease-refused": "pending",
    }
