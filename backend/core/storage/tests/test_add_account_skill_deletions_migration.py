"""Run the SKY-1407 migrations in a real PostgreSQL database.

Each test drops what a revision adds, runs it, and compares the table with the
shape of that revision. The models can hold more, because later revisions change
the tables. It needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. It works in its own schema and
drops it afterwards. Never point the URL at staging or production.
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

# The table as its revision makes it. Never add what a later revision changes.
_SHAPE = {
    "columns": [
        ("deleted_at", "TIMESTAMP", False),
        ("skill_id", "VARCHAR(36)", False),
        ("username", "VARCHAR(255)", False),
    ],
    "indexes": [("ix_account_skill_deletions_username", ("username",))],
    "unique": [],
}


def _load(name: str) -> ModuleType:
    """Load a migration module from its file.

    Args:
        name: The file's name without its suffix.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1407_migration", _VERSIONS / f"{name}.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables, dropped after."""
    schema = f"sky1407_test_{uuid4().hex}"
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


def _shape(connection: Connection) -> dict[str, Any] | None:
    """Reflect the table of the skills.

    Args:
        connection: The test schema connection.

    Returns:
        Its columns, indexes and unique constraints, or None without the table.
    """
    inspector = inspect(connection)
    if not inspector.has_table("account_skill_deletions"):
        return None
    return {
        "columns": sorted(
            (column["name"], str(column["type"]), column["nullable"])
            for column in inspector.get_columns("account_skill_deletions")
        ),
        "indexes": sorted(
            (index["name"], tuple(index["column_names"])) for index in inspector.get_indexes("account_skill_deletions")
        ),
        "unique": [
            (unique["name"], tuple(unique["column_names"]))
            for unique in inspector.get_unique_constraints("account_skill_deletions")
        ],
    }


def test_the_migration_makes_its_table_and_goes_back(conn: Connection) -> None:
    """Downgrade removes the table; upgrade makes it in the shape of this revision."""
    migration = _load("d8f1a6c3b9e2_add_account_skill_deletions")

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert _shape(conn) is None
        migration.upgrade()
        assert _shape(conn) == _SHAPE
        migration.downgrade()
        assert _shape(conn) is None


def test_the_writer_column_comes_and_goes_with_the_rows_kept(conn: Connection) -> None:
    """Upgrade adds the column to the table of its time, and an older row has no known writer."""

    def writer() -> list[tuple[str, bool]]:
        """Reflect the column.

        Returns:
            Its type and whether it can be null, or nothing without the column.
        """
        columns = inspect(conn).get_columns("account_skills")
        return [(str(column["type"]), column["nullable"]) for column in columns if column["name"] == "written_by"]

    old_insert = (
        "INSERT INTO account_skills (id, username, name, name_key, description, enabled, listed, instructions,"
        " archive, digest, byte_size, file_count, created_at, updated_at)"
        " VALUES ('{0}', 'a', 'n{0}', 'n{0}', '', true, true, '', '', '', 0, 0, now(), now())"
    )
    table = _load("c5b8e2d7a4f3_add_account_skills")
    migration = _load("e6b2d9f4a7c1_add_account_skill_writer")

    with Operations.context(MigrationContext.configure(conn)):
        # The table of the models can have columns that no server of that time knew.
        table.downgrade()
        table.upgrade()
        assert writer() == []
        conn.execute(text(old_insert.format("1")))
        migration.upgrade()
        assert writer() == [("VARCHAR(40)", True)]
        # A server of the version before runs during a deploy, and it does not know the column.
        conn.execute(text(old_insert.format("2")))
        assert conn.execute(text("SELECT written_by FROM account_skills")).all() == [(None,), (None,)]
        migration.downgrade()
        assert writer() == []
        assert conn.execute(text("SELECT count(*) FROM account_skills")).scalar() == 2
