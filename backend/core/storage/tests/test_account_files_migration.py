"""Run the SKY-1756 migration in a real PostgreSQL database.

It needs a disposable database in ``APP_BUDGET_TEST_DB_URL`` and skips without
one. Each test works in its own schema and drops it afterwards. Never point the
URL at staging or production.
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
from sqlalchemy import Connection, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from ...config import app_env
from ..models import Base

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_FILE = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "e4b8d1f6a3c7_account_files_in_object_storage.py"


def _load() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1756_migration", _FILE)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables, dropped after."""
    schema = f"sky1756_test_{uuid4().hex}"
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


def _shape(connection: Connection) -> dict[str, list[tuple[str, str, bool]]]:
    """Reflect the two tables.

    Args:
        connection: The test schema connection.

    Returns:
        The columns of each table that exists.
    """
    inspector = inspect(connection)
    return {
        table: sorted((c["name"], str(c["type"]), c["nullable"]) for c in inspector.get_columns(table))
        for table in ("account_skills", "account_exports")
        if inspector.has_table(table)
    }


def _add_skill(connection: Connection, archive: bytes | None) -> None:
    """Add one skill.

    Args:
        connection: The test schema connection.
        archive: Its files, or ``None`` when they are in the object store.
    """
    connection.execute(
        text(
            "INSERT INTO account_skills (id, username, name, name_key, description, listed, instructions, archive,"
            " digest, enabled, byte_size, file_count, written_by, created_at, updated_at)"
            " VALUES ('s', 'u', 'n', 'n', '', true, '', :archive, '', true, 1, 1, 'web', now(), now())"
        ),
        {"archive": archive},
    )


def test_the_migration_keeps_the_archives_and_makes_the_shape_of_the_models(conn: Connection) -> None:
    """Down and up again gives the tables of the models, and an old archive is still in its row."""
    migration = _load()
    models = _shape(conn)
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        old = _shape(conn)
        assert "account_exports" not in old
        assert ("archive", "BYTEA", False) in old["account_skills"]
        assert "storage_key" not in [name for name, _, _ in old["account_skills"]]
        _add_skill(conn, b"files")
        migration.upgrade()
    assert _shape(conn) == models
    archive, key = conn.execute(text("SELECT archive, storage_key FROM account_skills")).one()
    assert (bytes(archive), key) == (b"files", None)
    assert inspect(conn).get_unique_constraints("account_exports")[0]["column_names"] == ["link_hash"]


def test_the_downgrade_refuses_to_lose_a_moved_skill(conn: Connection) -> None:
    """A skill whose files are only in the object store stops the downgrade before it drops the key."""
    _add_skill(conn, None)
    conn.commit()
    with Operations.context(MigrationContext.configure(conn)), pytest.raises(IntegrityError):
        _load().downgrade()
    conn.rollback()
    assert "storage_key" in [name for name, _, _ in _shape(conn)["account_skills"]]
