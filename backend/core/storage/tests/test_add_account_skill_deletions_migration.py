"""Run the SKY-1407 migration in a real PostgreSQL database.

The migrated schema must equal the ORM's: the test drops what the revision adds,
runs it, and compares the table. It needs a disposable database in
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

_FILE = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "d8f1a6c3b9e2_add_account_skill_deletions.py"


def _load() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1407_migration", _FILE)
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


def test_the_migration_gives_the_schema_of_the_models_and_goes_back(conn: Connection) -> None:
    """Downgrade removes the table; upgrade gives back the ORM's shape."""
    wanted = _shape(conn)
    migration = _load()

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert _shape(conn) is None
        migration.upgrade()

    assert wanted is not None
    assert _shape(conn) == wanted
