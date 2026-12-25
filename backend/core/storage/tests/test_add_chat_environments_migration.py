"""Run the SKY-1406 and SKY-1408 migrations in a real PostgreSQL database.

The migrated schema must equal the ORM's: the test drops what the revision adds,
runs it, and compares the columns and indexes. It needs a disposable database in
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
from sqlalchemy import Connection, create_engine, inspect, select, text
from sqlalchemy.orm import Session

from ...config import app_env
from ...service_gateway.agents.chat_environment import default_environment_id
from ..models import AgentConversationModel, Base, ChatEnvironmentModel, UserSecretModel

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"
_ENVIRONMENTS = "a9d4e7f2c1b8_add_chat_environments.py"
_LEVELS = "b7e2c5f8d1a4_add_chat_network_levels.py"


def _load(name: str) -> ModuleType:
    """Load a migration module from its file.

    Args:
        name: The file's name.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1406_migration", _VERSIONS / name)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables, dropped after."""
    schema = f"sky1406_test_{uuid4().hex}"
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


def _shape(connection: Connection) -> dict[str, Any]:
    """Reflect what the revision adds.

    Args:
        connection: The test schema connection.

    Returns:
        The columns and indexes of the environments, and the chat's new column.
    """
    inspector = inspect(connection)
    chat = {column["name"]: column for column in inspector.get_columns("agent_conversations")}
    link = chat.get("environment_id")
    if not inspector.has_table("chat_environments"):
        return {"table": None, "link": link}
    return {
        "table": sorted(
            (column["name"], str(column["type"]), column["nullable"])
            for column in inspector.get_columns("chat_environments")
            # A later revision (d4a9c1e6b7f2) adds this column.
            if column["name"] != "repository_config"
        ),
        "indexes": sorted(
            (index["name"], tuple(index["column_names"])) for index in inspector.get_indexes("chat_environments")
        ),
        "link": (str(link["type"]), link["nullable"]) if link else None,
    }


def test_the_migration_gives_the_schema_of_the_models_and_goes_back(conn: Connection) -> None:
    """Downgrade removes the table and the column; upgrade gives back the ORM's shape."""
    wanted = _shape(conn)
    migration, levels = _load(_ENVIRONMENTS), _load(_LEVELS)

    with Operations.context(MigrationContext.configure(conn)):
        levels.downgrade()
        migration.downgrade()
        assert _shape(conn) == {"table": None, "link": None}
        migration.upgrade()
        levels.upgrade()

    assert _shape(conn) == wanted


def test_the_levels_open_no_network_for_an_environment_from_before(conn: Connection) -> None:
    """A stored environment keeps its hosts, and a user's unsaved default one stays closed (SKY-1408)."""
    levels = _load(_LEVELS)
    with Operations.context(MigrationContext.configure(conn)):
        levels.downgrade()
        for name, hosts in (("closed", "[]"), ("open", '["a.example.com"]')):
            conn.execute(
                text(
                    "INSERT INTO chat_environments (id, username, name, setup_script, allowed_hosts, created_at,"
                    " updated_at) VALUES (:name, 'alice', :name, 'echo', CAST(:hosts AS jsonb), now(), now())"
                ),
                {"name": name, "hosts": hosts},
            )
        chats = [("1", "alice"), ("2", "bob"), ("3", "bob")]
        with Session(conn, join_transaction_mode="create_savepoint") as session:
            session.add_all(AgentConversationModel(id=key, username=name, title="t") for key, name in chats)
            session.commit()
        levels.upgrade()

    rows = {
        row.id: (row.username, row.network_level, row.allow_package_managers, row.allowed_hosts)
        for row in conn.execute(select(ChatEnvironmentModel.__table__))
    }
    assert rows == {
        "closed": ("alice", "none", False, []),
        "open": ("alice", "limited", False, ["a.example.com"]),
        default_environment_id("alice"): ("alice", "none", False, []),
        default_environment_id("bob"): ("bob", "none", False, []),
    }


def test_the_downgrade_leaves_no_network_secret(conn: Connection) -> None:
    """The version before gives every saved secret to runs, so a network secret must not stay (SKY-1408)."""
    with Session(conn, join_transaction_mode="create_savepoint") as session:
        for name, header in (("PLAIN", None), ("NETWORK", "X-Key")):
            session.add(UserSecretModel(username="alice", name=name, secret_ciphertext=b"c", header=header))
        session.commit()
    with Operations.context(MigrationContext.configure(conn)):
        _load(_LEVELS).downgrade()

    assert conn.scalars(text("SELECT name FROM user_secrets")).all() == ["PLAIN"]
