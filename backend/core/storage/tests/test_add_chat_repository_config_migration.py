"""Run the migration of the repository switches in a real PostgreSQL database.

The migrated schema must equal the ORM's: the test drops what the revision adds,
runs it, and compares the column. It needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. It works in its own schema and
drops it afterwards. Never point the URL at staging or production.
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

from ...config import app_env
from ...service_gateway.agents.chat_environment import RepositoryConfig, stored_config
from ..models import Base

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_FILE = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "d4a9c1e6b7f2_add_chat_repository_config.py"


def _load() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("chat_repository_config_migration", _FILE)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables, dropped after."""
    schema = f"repo_config_test_{uuid4().hex}"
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


def _column(connection: Connection) -> tuple[str, bool] | None:
    """Reflect the column that the revision adds.

    Args:
        connection: The test schema connection.

    Returns:
        Its type and whether it can be NULL, or None when there is no column.
    """
    columns = {column["name"]: column for column in inspect(connection).get_columns("chat_environments")}
    column = columns.get("repository_config")
    return (str(column["type"]), column["nullable"]) if column else None


def test_the_migration_keeps_old_environments_on_the_defaults(conn: Connection) -> None:
    """Downgrade removes the column; upgrade gives back the ORM's column, and an old row has no value in it."""
    wanted = _column(conn)
    migration = _load()

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert _column(conn) is None
        conn.execute(
            text(
                "INSERT INTO chat_environments (id, username, name, setup_script, variables, allowed_hosts, created_at,"
                " updated_at) VALUES ('old', 'alice', 'Web', '', '', '[]', now(), now())"
            )
        )
        migration.upgrade()

    assert _column(conn) == wanted == ("JSONB", True)
    value = conn.execute(text("SELECT repository_config FROM chat_environments")).scalar_one()
    assert stored_config(value) == RepositoryConfig(instructions=True, skills=True, hooks=False, mcp_servers=False)
