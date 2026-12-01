"""Run the SKY-1079 migration in a real PostgreSQL database.

The migration deletes the auto-tag jobs with their rows again, then drops the
three tagging tables. Its downgrade creates the tables again, empty. The tests
build the tables with the revisions that made them, so the downgrade must
give back the same columns, keys and indexes. Only PostgreSQL runs it, so this
module needs a disposable database in ``APP_BUDGET_TEST_DB_URL`` and skips
without one. Each test works in its own schema and drops it afterwards. Never
point the URL at staging or production.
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

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
_TAGGING_TABLES = ("tagging_sessions", "tagging_session_share_links", "tagging_session_share_grants")
# run_folder_items is gone after 09ee878e24f4; the migration must skip it.
_JOB_ID_TABLES = (
    "job_logs",
    "job_progress_events",
    "job_embeddings",
    "notifications",
    "optimization_share_links",
    "optimization_share_grants",
    "gepa_checkpoints",
)
_LIVE = ("repo-run", "untyped-run")


def _load(filename: str) -> ModuleType:
    """Load a migration module from its file.

    Args:
        filename: The file name in ``alembic/versions``.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location(f"sky1079_{filename.removesuffix('.py')}", _VERSIONS / filename)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load("fcfb3f099b9a_drop_tagging_tables.py")
_CREATE_TAGGING = (
    _load("f2b3c4d5e6a7_add_tagging_sessions.py"),
    _load("d9e0f1a2b3c4_add_tagging_sessions_assist.py"),
    _load("a3b4c5d6e7f8_add_tagging_session_share_tables.py"),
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
    """Yield a connection to a fresh schema with the ORM tables and the tagging tables, dropped after."""
    schema = f"sky1079_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    # The search path keeps public for the vector type, so a second upgrade
    # would drop a public tagging table. Refuse to run against one.
    in_public = [name for name in _TAGGING_TABLES if inspect(admin).has_table(name, schema="public")]
    assert not in_public, f"public holds tagging tables {in_public}; use an empty disposable database"
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            for module in _CREATE_TAGGING:
                _run(connection, module, "upgrade")
            # a7c9e1f3b5d7 added this column; the rest of that revision needs other tables.
            connection.execute(
                text("ALTER TABLE tagging_session_share_grants ADD COLUMN hidden_at TIMESTAMP WITH TIME ZONE")
            )
            connection.commit()
            yield connection
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _seed(connection: Connection) -> None:
    """Write auto-tag and live jobs with their rows, and one shared tagging session.

    Args:
        connection: The test schema connection.
    """
    tables = Base.metadata.tables
    jobs = [
        {"optimization_id": "autotag-one", "optimization_type": migration.AUTOTAG_TYPE, "payload": {}},
        {"optimization_id": "autotag-two", "optimization_type": migration.AUTOTAG_TYPE, "payload": {}},
        {"optimization_id": "repo-run", "optimization_type": "blackbox", "payload": {"objective": "x"}},
        {"optimization_id": "untyped-run", "optimization_type": None, "payload": None},
    ]
    connection.execute(tables["jobs"].insert(), jobs)
    ids = [job["optimization_id"] for job in jobs]
    connection.execute(
        tables["job_logs"].insert(),
        [{"optimization_id": i, "level": "INFO", "logger": "t", "message": "m"} for i in ids],
    )
    connection.execute(tables["job_progress_events"].insert(), [{"optimization_id": i} for i in ids])
    connection.execute(tables["job_embeddings"].insert(), [{"optimization_id": i} for i in ids])
    connection.execute(
        tables["notifications"].insert(),
        [{"username": "u", "event_type": "done", "optimization_id": i} for i in ids],
    )
    connection.execute(
        tables["optimization_share_links"].insert(),
        [{"token": f"tok-{i}", "optimization_id": i, "created_by": "u"} for i in ids],
    )
    connection.execute(
        tables["optimization_share_grants"].insert(),
        [{"optimization_id": i, "grantee_username": "g", "role": "viewer", "created_by": "u"} for i in ids],
    )
    connection.execute(tables["gepa_checkpoints"].insert(), [{"optimization_id": i, "data": b"x"} for i in ids])
    connection.execute(text("INSERT INTO tagging_sessions (id, username) VALUES ('s1', 'u')"))
    connection.execute(
        text("INSERT INTO tagging_session_share_links (token, session_id, created_by) VALUES ('t1', 's1', 'u')")
    )
    connection.execute(
        text(
            "INSERT INTO tagging_session_share_grants (session_id, grantee_username, role, created_by) "
            "VALUES ('s1', 'g', 'viewer', 'u')"
        )
    )
    connection.commit()


def _ids(connection: Connection, table: str) -> set[str]:
    """Return the distinct job ids in ``table``.

    Args:
        connection: The test schema connection.
        table: The table name.

    Returns:
        The distinct job ids.
    """
    return {row[0] for row in connection.execute(text(f"SELECT DISTINCT optimization_id FROM {table}"))}


def _existing(connection: Connection) -> set[str]:
    """Return the tagging tables that exist in the test schema.

    Args:
        connection: The test schema connection.

    Returns:
        The names of the tagging tables that exist.
    """
    inspector = inspect(connection)
    return {table for table in _TAGGING_TABLES if inspector.has_table(table)}


def _shape(connection: Connection) -> dict[str, dict[str, Any]]:
    """Return the columns, keys and indexes of each tagging table.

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
            "foreign_keys": sorted(
                (
                    tuple(key["constrained_columns"]),
                    key["referred_table"],
                    tuple(key["referred_columns"]),
                    key["options"].get("ondelete"),
                )
                for key in inspector.get_foreign_keys(table)
            ),
            "indexes": sorted(
                (index["name"], tuple(index["column_names"]), index["unique"]) for index in inspector.get_indexes(table)
            ),
        }
        for table in _TAGGING_TABLES
    }


def test_upgrade_twice_deletes_the_autotag_jobs_and_drops_the_tagging_tables(conn: Connection) -> None:
    """Delete every auto-tag job row, keep the live jobs, drop the tables, then run again with no change."""
    _seed(conn)

    _run(conn, migration, "upgrade")
    _run(conn, migration, "upgrade")

    assert (
        conn.execute(
            text("SELECT count(*) FROM jobs WHERE optimization_type = :kind"), {"kind": migration.AUTOTAG_TYPE}
        ).scalar()
        == 0
    )
    assert _ids(conn, "jobs") == set(_LIVE)
    for table in _JOB_ID_TABLES:
        assert _ids(conn, table) == set(_LIVE), table
    assert _existing(conn) == set()


def test_downgrade_creates_the_tables_again_empty_with_the_same_shape(conn: Connection) -> None:
    """Give back the original columns, keys and indexes, with no rows, and allow a new upgrade."""
    original = _shape(conn)
    _seed(conn)
    _run(conn, migration, "upgrade")
    _run(conn, migration, "upgrade")

    _run(conn, migration, "downgrade")

    assert _shape(conn) == original
    for table in _TAGGING_TABLES:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0, table

    _run(conn, migration, "upgrade")
    assert _existing(conn) == set()
