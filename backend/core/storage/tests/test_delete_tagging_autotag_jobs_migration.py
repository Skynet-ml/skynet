"""Run the SKY-1058 migration on seeded rows in a real PostgreSQL database.

The migration deletes the auto-tag jobs with their rows and keeps the three
tagging tables, which old pods still read during the rollout. Its downgrade
does nothing. Only PostgreSQL runs it, so this module needs a disposable
database in ``APP_BUDGET_TEST_DB_URL`` and skips without one. Each test works
in its own schema and drops it afterwards. Never point the URL at staging or
production.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterator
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

_MIGRATION = (
    Path(__file__).resolve().parents[3] / "alembic" / "versions" / "d8513deb266f_delete_tagging_autotag_jobs.py"
)

_TAGGING_TABLES = ("tagging_sessions", "tagging_session_share_links", "tagging_session_share_grants")
_JOB_ID_TABLES = (
    "job_logs",
    "job_progress_events",
    "job_embeddings",
    "notifications",
    "optimization_share_links",
    "optimization_share_grants",
    "run_folder_items",
    "gepa_checkpoints",
)
_LIVE = ("repo-run", "untyped-run")


def _load_migration() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1058_delete_tagging_autotag_jobs", _MIGRATION)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migration = _load_migration()


def _run(connection: Connection, step: str) -> None:
    """Run the migration's ``upgrade`` or ``downgrade`` on ``connection`` and commit.

    Args:
        connection: The test schema connection.
        step: ``"upgrade"`` or ``"downgrade"``.
    """
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()
    connection.commit()


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the pre-migration tagging tables, dropped after."""
    schema = f"sky1058_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            # The ORM no longer has run folders, but this migration still clears them.
            connection.execute(
                text(
                    """
                    CREATE TABLE run_folder_items (
                        optimization_id VARCHAR(36) PRIMARY KEY,
                        folder_id VARCHAR(36) NOT NULL,
                        added_by VARCHAR(255) NOT NULL,
                        added_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
                    )
                    """
                )
            )
            # The ORM no longer has the tagging tables, but staging still has them.
            connection.execute(
                text("CREATE TABLE tagging_sessions (id VARCHAR(36) PRIMARY KEY, username VARCHAR(255) NOT NULL)")
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE tagging_session_share_links (
                        token VARCHAR(48) PRIMARY KEY,
                        session_id VARCHAR(36) NOT NULL REFERENCES tagging_sessions(id) ON DELETE CASCADE,
                        created_by VARCHAR(255) NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TABLE tagging_session_share_grants (
                        session_id VARCHAR(36) NOT NULL REFERENCES tagging_sessions(id) ON DELETE CASCADE,
                        grantee_username VARCHAR(255) NOT NULL,
                        role VARCHAR(16) NOT NULL,
                        created_by VARCHAR(255) NOT NULL,
                        PRIMARY KEY (session_id, grantee_username)
                    )
                    """
                )
            )
        with engine.connect() as connection:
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
    connection.execute(
        text("INSERT INTO run_folder_items (optimization_id, folder_id, added_by) VALUES (:id, 'f', 'u')"),
        [{"id": i} for i in ids],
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


def test_upgrade_deletes_the_autotag_jobs_and_keeps_the_tagging_tables(conn: Connection) -> None:
    """Delete every auto-tag job row, keep the live jobs and their rows, and keep the tagging tables."""
    _seed(conn)

    _run(conn, "upgrade")

    live = set(_LIVE)
    assert _ids(conn, "jobs") == live
    for table in _JOB_ID_TABLES:
        assert _ids(conn, table) == live, table
    for table in _TAGGING_TABLES:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 1, table


def test_upgrade_runs_twice_and_downgrade_changes_nothing(conn: Connection) -> None:
    """Run the upgrade again with no change, then run the downgrade with no change."""
    _seed(conn)
    _run(conn, "upgrade")

    _run(conn, "upgrade")
    assert _ids(conn, "jobs") == set(_LIVE)

    _run(conn, "downgrade")
    assert _ids(conn, "jobs") == set(_LIVE)
    for table in _TAGGING_TABLES:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 1, table
