"""Run the SKY-1039 migration in a real PostgreSQL database.

The migration drops the four run folder tables, and its downgrade creates them
again, empty. The tests build the tables with the revisions that made them,
so the downgrade must give back the same columns, keys and indexes. Only
PostgreSQL runs it, so this module needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. Each test works in its own
schema and drops it afterwards. Never point the URL at staging or production.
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

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
_TABLES = ("run_folders", "run_folder_items", "run_folder_share_links", "run_folder_share_grants")


def _load(filename: str) -> ModuleType:
    """Load a migration module from its file.

    Args:
        filename: The file name in ``alembic/versions``.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location(f"sky1039_{filename.removesuffix('.py')}", _VERSIONS / filename)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load("09ee878e24f4_drop_run_folder_tables.py")
create_folders = _load("a7c3e9f1b2d4_add_run_folders.py")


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
    """Yield a connection to a fresh schema with the run folder tables, dropped after."""
    schema = f"sky1039_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        with engine.connect() as connection:
            _run(connection, create_folders, "upgrade")
            # a7c9e1f3b5d7 added this column; the rest of that revision needs other tables.
            connection.execute(
                text("ALTER TABLE run_folder_share_grants ADD COLUMN hidden_at TIMESTAMP WITH TIME ZONE")
            )
            connection.commit()
            yield connection
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _seed(connection: Connection) -> None:
    """Write one folder with an item, a share link and a share grant.

    Args:
        connection: The test schema connection.
    """
    connection.execute(text("INSERT INTO run_folders (id, owner_username, name) VALUES ('f1', 'u', 'Folder')"))
    connection.execute(
        text("INSERT INTO run_folder_items (optimization_id, folder_id, added_by) VALUES ('r1', 'f1', 'u')")
    )
    connection.execute(
        text("INSERT INTO run_folder_share_links (token, folder_id, created_by) VALUES ('t1', 'f1', 'u')")
    )
    connection.execute(
        text(
            "INSERT INTO run_folder_share_grants (folder_id, grantee_username, role, created_by) "
            "VALUES ('f1', 'g', 'viewer', 'u')"
        )
    )
    connection.commit()


def _shape(connection: Connection) -> dict[str, dict[str, Any]]:
    """Return the columns, primary key and indexes of each run folder table.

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
            "indexes": sorted(
                (index["name"], tuple(index["column_names"]), index["unique"]) for index in inspector.get_indexes(table)
            ),
        }
        for table in _TABLES
    }


def _existing(connection: Connection) -> set[str]:
    """Return the run folder tables that exist in the test schema.

    Args:
        connection: The test schema connection.

    Returns:
        The names of the run folder tables that exist.
    """
    inspector = inspect(connection)
    return {table for table in _TABLES if inspector.has_table(table)}


def test_upgrade_drops_the_tables_and_a_second_upgrade_changes_nothing(conn: Connection) -> None:
    """Drop all four tables with their rows, then run the upgrade again with no error."""
    _seed(conn)

    _run(conn, migration, "upgrade")
    assert _existing(conn) == set()

    _run(conn, migration, "upgrade")
    assert _existing(conn) == set()


def test_downgrade_creates_the_tables_again_empty_with_the_same_shape(conn: Connection) -> None:
    """Give back the original columns, keys and indexes, with no rows, and allow a new upgrade."""
    original = _shape(conn)
    _seed(conn)
    _run(conn, migration, "upgrade")
    _run(conn, migration, "upgrade")

    _run(conn, migration, "downgrade")

    assert _shape(conn) == original
    for table in _TABLES:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0, table

    _run(conn, migration, "upgrade")
    assert _existing(conn) == set()
