"""Run the SKY-1349 migration in a real PostgreSQL database.

The migration drops ``agent_turn_events``, ``agent_turns`` and
``wizard_agent_usage`` and nothing else. Its downgrade creates the three tables
again, empty. The tests build the three tables with the revisions that made
them, so the downgrade must give back the
same columns, keys and indexes. Only PostgreSQL runs it, so this module needs a
disposable database in ``APP_BUDGET_TEST_DB_URL`` and skips without one. Each
test works in its own schema and drops it afterwards. Never point the URL at
staging or production.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, create_engine, inspect, text

from ...config import app_env
from ..models import Base

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
_DROPPED = ("agent_turn_events", "agent_turns", "wizard_agent_usage")


def _load(filename: str) -> ModuleType:
    """Load a migration module from its file.

    Args:
        filename: The file name in ``alembic/versions``.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location(f"sky1349_{filename.removesuffix('.py')}", _VERSIONS / filename)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load("e1ebef2ce641_drop_intake_interview_tables.py")
_CREATE_DROPPED = (
    _load("e8a1f3c5b7d9_add_agent_turns.py"),
    _load("a3c5e7f9b1d2_add_wizard_agent_usage.py"),
)


def _run(connection: Connection, module: ModuleType, step: str) -> None:
    """Run ``module``'s ``upgrade`` or ``downgrade`` on ``connection`` and commit.

    Args:
        connection: The test schema connection.
        module: The migration module.
        step: ``"upgrade"`` or ``"downgrade"``.
    """
    with Operations.context(MigrationContext.configure(connection)):
        getattr(module, step)()
    connection.commit()


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables and the three old tables, dropped after."""
    schema = f"sky1349_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    # The search path keeps public for the vector type, so an upgrade would
    # drop a public table of the same name. Refuse to run against one.
    in_public = [name for name in _DROPPED if inspect(admin).has_table(name, schema="public")]
    assert not in_public, f"public holds {in_public}; use an empty disposable database"
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            for module in _CREATE_DROPPED:
                _run(connection, module, "upgrade")
            yield connection
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _seed(connection: Connection) -> None:
    """Write a user, a BYOK key and rows in the three old tables.

    Args:
        connection: The test schema connection.
    """
    tables = Base.metadata.tables
    connection.execute(tables["users"].insert(), [{"email": "u@example.test", "name": "U", "password_hash": ""}])
    connection.execute(
        tables["billing_provider_keys"].insert(),
        [{"username": "u@example.test", "provider": "openai", "secret_ciphertext": b"x", "last4": "abcd"}],
    )
    connection.execute(
        text(
            "INSERT INTO agent_turns (turn_id, owner, status, cancel_requested, created_at, heartbeat_at, last_read_at)"
            " VALUES ('t1', 'u@example.test', 'running', false, now(), now(), now())"
        )
    )
    connection.execute(
        text("INSERT INTO agent_turn_events (turn_id, seq, event, data) VALUES ('t1', 1, 'delta', '{}')")
    )
    connection.execute(
        text("INSERT INTO wizard_agent_usage (day, username, turns) VALUES (current_date, 'u@example.test', 3)")
    )
    connection.commit()


def _count(connection: Connection, table: str) -> int:
    """Return the number of rows in ``table``.

    Args:
        connection: The test schema connection.
        table: The table name.

    Returns:
        The row count.
    """
    return connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def _existing(connection: Connection) -> set[str]:
    """Return the dropped tables that exist in the test schema.

    Args:
        connection: The test schema connection.

    Returns:
        The names of the dropped tables that exist.
    """
    inspector = inspect(connection)
    return {table for table in _DROPPED if inspector.has_table(table)}


def _shape(connection: Connection) -> dict[str, dict[str, Any]]:
    """Return the columns, keys and indexes of each dropped table.

    Args:
        connection: The test schema connection.

    Returns:
        The reflected shape of each table, by table name.
    """
    inspector = inspect(connection)
    return {
        table: {
            "columns": [
                (column["name"], str(column["type"]), column["nullable"], column["default"])
                for column in inspector.get_columns(table)
            ],
            "primary_key": inspector.get_pk_constraint(table)["constrained_columns"],
            "foreign_keys": inspector.get_foreign_keys(table),
            "indexes": sorted(
                (index["name"], tuple(index["column_names"]), index["unique"]) for index in inspector.get_indexes(table)
            ),
        }
        for table in _DROPPED
    }


def test_upgrade_twice_drops_only_the_three_tables(conn: Connection) -> None:
    """Drop the three tables, keep the users and BYOK keys, then run again with no change."""
    _seed(conn)

    _run(conn, migration, "upgrade")
    _run(conn, migration, "upgrade")

    assert _existing(conn) == set()
    assert _count(conn, "users") == 1
    assert _count(conn, "billing_provider_keys") == 1


def test_downgrade_creates_the_tables_again_empty_with_the_same_shape(conn: Connection) -> None:
    """Give back the original columns, keys and indexes, with no rows, and allow a new upgrade."""
    original = _shape(conn)
    _seed(conn)
    _run(conn, migration, "upgrade")

    _run(conn, migration, "downgrade")

    assert _shape(conn) == original
    for table in _DROPPED:
        assert _count(conn, table) == 0, table

    _run(conn, migration, "upgrade")
    assert _existing(conn) == set()
