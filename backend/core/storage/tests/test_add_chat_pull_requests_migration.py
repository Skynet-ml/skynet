"""Run the SKY-1409 migration in a real PostgreSQL database.

The migrated schema must equal the ORM's: the test drops what the revision adds,
runs it, and compares the table and the marks of the chats. It needs a disposable database in
``APP_BUDGET_TEST_DB_URL`` and skips without one. It works in its own schema and
drops it afterwards. Never point the URL at staging or production.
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
from sqlalchemy import Connection, create_engine, inspect, select, text
from sqlalchemy.orm import Session

from ...config import app_env
from ..models import AgentConversationModel, Base, ChatEnvironmentModel, ChatShareGrantModel

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

_FILE = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "c3f8a1d6e925_add_chat_pull_requests.py"


def _load() -> ModuleType:
    """Load the migration module from its file.

    Returns:
        The migration module.
    """
    spec = importlib.util.spec_from_file_location("sky1409_pull_requests", _FILE)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn() -> Iterator[Connection]:
    """Yield a connection to a fresh schema with the ORM tables, dropped after."""
    schema = f"sky1409_pulls_{uuid4().hex}"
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


def _shape(connection: Connection) -> dict[str, object] | None:
    """Reflect the table that the revision adds.

    Args:
        connection: The test schema connection.

    Returns:
        Its columns, keys and indexes, or None when it is not there.
    """
    inspector = inspect(connection)
    if "chat_pull_requests" not in inspector.get_table_names():
        return None
    return {
        "columns": {
            column["name"]: (str(column["type"]), column["nullable"])
            for column in inspector.get_columns("chat_pull_requests")
        },
        "key": inspector.get_pk_constraint("chat_pull_requests")["constrained_columns"],
        "indexes": sorted(
            (index["name"] or "", tuple(index["column_names"]), index["unique"])
            for index in inspector.get_indexes("chat_pull_requests")
        ),
        "links": [
            (link["constrained_columns"], link["referred_table"], link["options"])
            for link in inspector.get_foreign_keys("chat_pull_requests")
        ],
    }


def test_the_migration_gives_the_table_of_the_model_and_goes_back(conn: Connection) -> None:
    """Downgrade removes the table; upgrade gives back the ORM's shape."""
    wanted = _shape(conn)
    migration = _load()

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert _shape(conn) is None
        migration.upgrade()

    assert wanted is not None
    assert _shape(conn) == wanted


def _marks(connection: Connection) -> dict[str, tuple[str, bool, str | None]]:
    """Reflect the marks that the revision adds to a chat.

    Args:
        connection: The test schema connection.

    Returns:
        The type, whether it can be NULL, and the default of each mark that is there.
    """
    return {
        column["name"]: (str(column["type"]), column["nullable"], column["default"])
        for column in inspect(connection).get_columns("agent_conversations")
        if column["name"].startswith("had_")
    }


def test_the_migration_marks_the_chats_that_have_an_editor_or_variables(conn: Connection) -> None:
    """Nothing recorded the past, so what a chat has now decides; every chat of an owner with variables counts."""
    wanted = _marks(conn)
    now = datetime.now(UTC)
    with Session(conn) as session:
        session.add_all(
            AgentConversationModel(id=chat, username=owner, title=chat)
            for chat, owner in (("edited", "alice"), ("viewed", "alice"), ("private", "bob"), ("plain", "carol"))
        )
        session.flush()
        session.add_all(
            ChatShareGrantModel(
                conversation_id=chat, grantee_username="dana", role=role, created_by="alice", created_at=now
            )
            for chat, role in (("edited", "editor"), ("viewed", "viewer"))
        )
        session.add_all(
            ChatEnvironmentModel(
                id=owner, username=owner, name="Default", setup_script="", allowed_hosts=[], variables=variables
            )
            for owner, variables in (("bob", "sealed"), ("carol", None))
        )
        session.commit()
    migration = _load()

    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()
        assert _marks(conn) == {}
        migration.upgrade()

    assert _marks(conn) == wanted
    rows = conn.execute(
        select(
            AgentConversationModel.id, AgentConversationModel.had_other_writers, AgentConversationModel.had_variables
        )
    ).all()
    assert {tuple(row) for row in rows} == {
        ("edited", True, False),
        ("viewed", False, False),
        ("private", False, True),
        ("plain", False, False),
    }
