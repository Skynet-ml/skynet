"""Force the two orders of a turn's late save and the user's next action on the chat.

A turn can end while the user sends, edits, retries or deletes. The chat's row lock decides which write
comes first, so each test holds one side open between its reads and its commit while the other side runs.

The PostgreSQL cases need ``APP_TEST_DB_URL``, a disposable database. Each uses its own schema.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, create_engine, event, select, text
from sqlalchemy.orm import Session

from ...config import app_env
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, UserModel
from .. import auth as auth_mod
from ..routers import generalist_agent as agent_mod
from ..routers.agent_history import create_agent_history_router
from ..routers.generalist_agent import create_generalist_agent_router
from .test_generalist_persistence import _SECRET, _fund, _session_token, _StubStore

TEST_DB_URL = app_env("APP_TEST_DB_URL") or ""
_CHAT = "chat-late"
_LATE = "late reply"
_DELETE = "delete"
# The chat's rows after each action. A reply that lost its message is not stored in any order.
_ROWS = {
    "send": ["ask", _LATE, "new", "re: new"],
    "edit": ["new", "re: new"],
    "retry": ["ask", "re: ask"],
    _DELETE: [],
}


def honor_row_locks(engine: Engine) -> None:
    """Make a locked read on SQLite wait for the other writer, as a row lock does on PostgreSQL.

    SQLite ignores ``FOR UPDATE``. Two writers of one chat then both read before one of them writes, which
    the product's database never allows. The whole database is locked in place of the row.

    Args:
        engine: The SQLite engine.
    """

    def lock(connection: Connection, statement: Any, *_args: Any) -> None:
        """Take the write lock before a read ``FOR UPDATE``.

        Args:
            connection: The connection that reads.
            statement: The statement.
            *_args: The rest of the event.
        """
        if getattr(statement, "_for_update_arg", None) is None:
            return
        if not cast(sqlite3.Connection, connection.connection.driver_connection).in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    event.listen(engine, "before_execute", lock)


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(
                not TEST_DB_URL.startswith("postgresql"),
                reason="Set APP_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
            ),
        ),
    ]
)
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    """Give each race its own database with one chat whose only message has no reply yet.

    Args:
        request: Names the database.
        tmp_path: Holds the SQLite file.

    Yields:
        The engine.
    """
    schema = f"late_reply_test_{uuid4().hex}"
    admin = None
    if request.param == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
        event.listen(engine, "connect", lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"))
        honor_row_locks(engine)
    else:
        admin = create_engine(TEST_DB_URL)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        # A disposable PostgreSQL can lack the vector extension, and no chat table needs it.
        Base.metadata.create_all(
            engine,
            tables=[t for t in Base.metadata.sorted_tables if not any(isinstance(c.type, Vector) for c in t.columns)],
        )
        _fund(engine)
        with Session(engine) as session:
            session.add(UserModel(email="alice@example.com", name="alice", password_hash="x"))
            for chat in (_CHAT, "other"):
                session.add(AgentConversationModel(id=chat, username="alice@example.com", title="hi"))
            session.flush()
            session.add(AgentMessageModel(conversation_id=_CHAT, role="user", content="ask"))
            session.flush()
            # SQLite gives the id of a deleted last row to the next row. PostgreSQL does not.
            session.add(AgentMessageModel(conversation_id="other", role="user", content="x"))
            session.commit()
        yield engine
    finally:
        engine.dispose()
        if admin is not None:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


@pytest.fixture
def client(database: Engine, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Serve the real chat and history routes with an agent that answers at once.

    Args:
        database: The engine.
        monkeypatch: Fakes the agent and the sign-in secret.

    Returns:
        The signed-in client.
    """

    async def answer(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer a turn.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The end of the turn.
        """
        yield {"event": "done", "data": {"assistant_message": f"re: {kwargs['user_message']}", "model": "m"}}

    monkeypatch.setattr(auth_mod.settings, "backend_auth_secret", SecretStr(_SECRET))
    monkeypatch.setattr(agent_mod, "run_generalist_agent", answer)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    store = _StubStore(database)
    app = FastAPI()
    app.state.job_store = store
    app.include_router(create_generalist_agent_router(job_store=store))
    app.include_router(create_agent_history_router(job_store=store))
    return TestClient(app, headers={"Authorization": f"Bearer {_session_token()}"})


def _act(client: TestClient, action: str) -> None:
    """Do the user's next action on the chat.

    Args:
        client: The signed-in client.
        action: A key of ``_ROWS``.
    """
    if action == _DELETE:
        assert client.delete(f"/agent/conversations/{_CHAT}").is_success
        return
    body = {
        "user_message": "ask" if action == "retry" else "new",
        "chat_history": [],
        "wizard_state": {},
        "conversation_id": _CHAT,
        "regenerate": action == "retry",
        "edit_user_text": "ask" if action == "edit" else None,
    }
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200


@pytest.mark.parametrize("first", ["save", "action"])
@pytest.mark.parametrize("action", list(_ROWS))
def test_a_late_reply_and_the_next_action_never_mix(
    database: Engine, client: TestClient, action: str, first: str
) -> None:
    """An edit, a retry and a delete keep the old reply out, and a new message comes after it.

    Args:
        database: The engine.
        client: The signed-in client.
        action: What the user does while the turn's reply is saved.
        first: The side that reads the chat first. It writes only when the other side ended or had a second to.
    """
    with Session(database) as session:
        asked = session.scalars(select(AgentMessageModel.id).where(AgentMessageModel.conversation_id == _CHAT)).one()
    errors: list[BaseException] = []

    def run(side: str) -> None:
        """Run one side and keep its error.

        Args:
            side: "save" or "action".
        """
        try:
            if side == "save":
                agent_mod._persist_assistant_turn(_StubStore(database), _CHAT, _LATE, [], None, user_message_id=asked)
            else:
                _act(client, action)
        except BaseException as error:
            errors.append(error)

    sides = {side: threading.Thread(target=run, args=(side,), daemon=True) for side in ("save", "action")}
    other = sides["action" if first == "save" else "save"]
    mark = _LATE if first == "save" else {"retry": "ask"}.get(action, "new")
    held = threading.Event()

    def hold(session: Session, *_args: Any) -> None:
        """Let the other side run after this side's reads and before its write.

        Args:
            session: The session that is about to write.
            *_args: The rest of the event.
        """
        writes = {row.content for row in session.new if isinstance(row, AgentMessageModel)}
        deletes = any(isinstance(row, AgentConversationModel) for row in session.deleted)
        if held.is_set() or not (mark in writes or (first == "action" and deletes)):
            return
        held.set()
        other.start()
        other.join(1)

    event.listen(Session, "before_flush", hold)
    try:
        sides[first].start()
        assert held.wait(30), errors
        for side in (sides[first], other):
            side.join(30)
            assert not side.is_alive()
    finally:
        event.remove(Session, "before_flush", hold)
    assert errors == []
    with Session(database) as session:
        shown = session.scalars(
            select(AgentMessageModel.content)
            .where(AgentMessageModel.conversation_id == _CHAT)
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
        ).all()
    assert shown == _ROWS[action]
