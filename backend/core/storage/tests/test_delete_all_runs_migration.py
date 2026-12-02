"""Run the SKY-1089 migration on seeded rows in a real PostgreSQL database.

The migration deletes every job with its rows, closes the jobs' budgets,
clears the continuous plans and marks the step packs for rewrite. Only
PostgreSQL runs it, so this module needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. Each test works in its own
schema and drops it afterwards. Never point the URL at staging or production.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, create_engine, text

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
    "agent_steps",
)


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema made from the ORM models, dropped after."""
    schema = f"sky1089_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            yield connection
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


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
        "packs": dict(connection.execute(text("SELECT pack_key, needs_rewrite FROM storage_packs")).all()),
        "notifications": {row[0] for row in connection.execute(text("SELECT id FROM notifications"))},
    }


def test_upgrade_deletes_every_run_and_closes_its_budget(conn: Connection) -> None:
    """Delete every job and the rows that name one, release the hold and mark the step packs."""
    _seed(conn)

    _upgrade(conn)

    assert _count(conn, "jobs") == 0
    for table in _SIDE_TABLES:
        column = "run_id" if table == "agent_steps" else "optimization_id"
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
