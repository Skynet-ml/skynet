"""Force the two orders of a turn's late save and the user's next action on the chat.

A turn can end while the user sends, edits, retries or deletes. The chat's row lock decides which write
comes first, so each test holds one side open between its reads and its commit while the other side runs.

The PostgreSQL cases need ``APP_TEST_DB_URL``, a disposable database. Each uses its own schema.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import AsyncIterator, Generator, Iterator
from datetime import UTC, datetime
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
from ...storage.models import (
    AgentCodeCallModel,
    AgentConversationModel,
    AgentMessageModel,
    Base,
    ChatShareGrantModel,
    UserModel,
)
from .. import auth as auth_mod
from ..routers import generalist_agent as agent_mod
from ..routers import late_subagents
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


_OPEN_LIST = [{"step": "one", "status": "in_progress"}, {"step": "two", "status": "pending"}]


def _steps_of(part: str) -> list[dict[str, Any]]:
    """Return the events of one part of a reply: reasoning, a call, a list and text.

    Args:
        part: The name of the part.

    Returns:
        The events.
    """
    call = {"id": f"call-{part}", "tool": "exec_command"}
    return [
        {"event": "reasoning_patch", "data": {"chunk": f"think {part}"}},
        {"event": "tool_start", "data": {**call, "arguments": {}}},
        {"event": "tool_end", "data": {**call, "status": "ok", "result": part}},
        {"event": "todo_update", "data": {"explanation": part, "steps": _OPEN_LIST}},
        {"event": "message_patch", "data": {"chunk": f"text {part}"}},
    ]


def _shown(client: TestClient) -> list[dict[str, Any]]:
    """Return the chat's messages as a reload reads them, without the ids and times.

    Args:
        client: The signed-in client.

    Returns:
        The messages, oldest first.
    """
    messages = client.get(f"/agent/conversations/{_CHAT}").json()["messages"]
    return [{key: value for key, value in m.items() if key not in ("id", "created_at")} for m in messages]


@pytest.mark.parametrize("model", [None, "claude-code/claude-haiku-5-5"], ids=["skynet", "cli"])
@pytest.mark.parametrize("action", ["retry", "edit"])
@pytest.mark.parametrize("end", ["done", "error", "stop"])
@pytest.mark.parametrize("steers", [1, 2])
def test_a_new_run_of_a_message_sent_during_a_turn_keeps_the_reply_before_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, steers: int, end: str, action: str, model: str | None
) -> None:
    """Each part of the reply is stored before the message that closed it, so only the later part goes (TD-c-2).

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
        steers: How many messages the user sent during the turn.
        end: How the turn ended.
        action: What the user does with the last of these messages.
        model: The picked model.
    """
    parts = [f"p{number}" for number in range(steers + 1)]

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer in parts, with a message of the user between them.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        for number, part in enumerate(parts):
            if number:
                await asyncio.to_thread(kwargs["on_steer"], f"steer {number}")
                yield {"event": "steer_applied", "data": {"ids": [f"s{number}"], "text": f"steer {number}"}}
            for step in _steps_of(part):
                yield step
        if end == "stop":
            raise asyncio.CancelledError
        if end == "error":
            yield {"event": "error", "data": {"error": "broken"}}
        else:
            text = "".join(f"text {part}" for part in parts)
            yield {"event": "done", "data": {"assistant_message": text, "model": "m", "stats": {"tokens": 5}}}

    answer = agent_mod.run_generalist_agent
    monkeypatch.setattr(agent_mod.settings, "local_mode", model is not None)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"chat_history": [], "wizard_state": {}, "conversation_id": _CHAT, "model": model}
    url = "/optimizations/generalist-agent"
    with contextlib.suppress(asyncio.CancelledError):
        client.post(url, json={**body, "user_message": "go"})
    before = _shown(client)
    asked = ["go", *(f"steer {number}" for number in range(1, steers + 1))]
    assert [m["content"] for m in before[1:]] == [
        text for ask, part in zip(asked, parts, strict=True) for text in (ask, f"text {part}")
    ]
    for reply, part in zip(before[2::2], parts, strict=True):
        assert [(call["id"], call["status"]) for call in reply["tool_calls"]] == [(f"call-{part}", "done")]
        assert [(row["reasoning"], row["toolsBefore"]) for row in reply["thinking"]] == [(f"think {part}", 0)]
        assert reply["todos"]["explanation"] == part
        # Only the turn's last list ends with the turn.
        assert bool(reply["todos"].get("cut_short")) == (end != "done" and part == parts[-1])

    monkeypatch.setattr(agent_mod, "run_generalist_agent", answer)
    again = {"user_message": asked[-1], "regenerate": True}
    if action == "edit":
        again = {"user_message": "changed", "edit_user_text": asked[-1]}
    assert client.post(url, json={**body, **again}).status_code == 200
    after = _shown(client)
    assert after[:-2] == before[:-2]
    assert [m["content"] for m in after[-2:]] == [again["user_message"], f"re: {again['user_message']}"]


def test_each_part_of_a_reply_is_stored_without_text_that_no_database_can_hold(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A NUL or half an emoji in one part must not lose the reply that the user pays for.

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
    """

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer in two parts with bad text in each.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        for step in _steps_of("one\x00"):
            yield step
        await asyncio.to_thread(kwargs["on_steer"], "also")
        yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
        for step in _steps_of("two\ud83d"):
            yield step
        yield {"event": "done", "data": {"assistant_message": "text one\x00text two\ud83d", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    shown = _shown(client)
    assert [m["content"] for m in shown[1:]] == ["go", "text one", "also", "text two?"]
    for reply, part in zip(shown[2::2], ("one", "two?"), strict=True):
        assert [call["id"] for call in reply["tool_calls"]] == [f"call-{part}"]
        assert [row["reasoning"] for row in reply["thinking"]] == [f"think {part}"]
        assert reply["todos"]["explanation"] == part


@pytest.mark.parametrize(("action", "steers"), [("retry", 1), ("edit", 1), ("edit", 2)])
def test_a_late_save_after_a_new_run_of_a_message_keeps_only_the_reply_before_it(
    database: Engine, client: TestClient, action: str, steers: int
) -> None:
    """The user acts on a message of a stopped turn before the turn's reply is stored.

    Args:
        database: The engine.
        client: The signed-in client.
        action: What the user does with the first message sent during the turn.
        steers: How many messages the user sent during the turn.
    """
    store = _StubStore(database)
    with Session(database) as session:
        asked = session.scalars(select(AgentMessageModel.id).where(AgentMessageModel.conversation_id == _CHAT)).one()
    sent_during = ["also", "more"][:steers]
    ids = {text_: agent_mod._persist_user_turn(store, _CHAT, text_, steer=True, author=_ALICE) for text_ in sent_during}

    async def run() -> None:
        """Stop the turn after the message, with the new run between the stop and the save."""

        async def source() -> AsyncIterator[dict[str, Any]]:
            """Give one part before the first message and one after each.

            Yields:
                The turn's events.
            """
            for step in _steps_of("p0"):
                yield step
            for number, text_ in enumerate(sent_during, start=1):
                yield {"event": "steer_applied", "data": {"ids": [f"s{number}"], "text": text_}}
                for step in _steps_of(f"p{number}"):
                    yield step
            body = {"chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
            again: dict[str, Any] = {"user_message": "also", "regenerate": True}
            if action == "edit":
                again = {"user_message": "changed", "edit_user_text": "also"}
            answer = await asyncio.to_thread(client.post, "/optimizations/generalist-agent", json={**body, **again})
            assert answer.status_code == 200

        wrapped = agent_mod._wrap_with_persistence(
            source(),
            job_store=store,
            conversation_id=_CHAT,
            title="hi",
            wizard_state_before={},
            user_message_id=asked,
            steer_ids=ids,
        )
        async for _ in wrapped:
            pass

    asyncio.run(run())
    sent = "also" if action == "retry" else "changed"
    assert [m["content"] for m in _shown(client)] == ["ask", "text p0", sent, f"re: {sent}"]


@pytest.mark.parametrize("cut", [False, True])
def test_a_message_with_no_work_on_one_side_adds_no_empty_reply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    """The open chat has no bubble without work. The part that ends the reply holds the turn's stats.

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
        cut: Whether the turn fails.
    """

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Write a list, then work after the first message only.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield {"event": "todo_update", "data": {"explanation": "early", "steps": _OPEN_LIST}}
        for number in (1, 2):
            await asyncio.to_thread(kwargs["on_steer"], f"steer {number}")
            yield {"event": "steer_applied", "data": {"ids": [f"s{number}"], "text": f"steer {number}"}}
            if number == 1:
                yield {"event": "message_patch", "data": {"chunk": "working", "phase": "commentary"}}
        if cut:
            yield {"event": "error", "data": {"error": "broken"}}
        else:
            yield {"event": "done", "data": {"assistant_message": "", "model": "m", "stats": {"output_tokens": 5}}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    shown = _shown(client)
    assert [m["content"] for m in shown] == ["ask", "go", "steer 1", "", "steer 2"]
    assert shown[3]["commentary"] == "working"
    assert shown[3]["todos"]["explanation"] == "early"
    assert bool(shown[3]["todos"].get("cut_short")) == cut
    assert bool(shown[3].get("stats")) != cut


@pytest.mark.parametrize("last", ["list", "notice"])
def test_a_list_or_a_notice_alone_after_the_last_message_is_stored(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    """A new list gets a row of its own, a notice goes on the reply before it, and one row has the late stats.

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
        last: What comes after the user's message.
    """
    after = {
        "list": {"event": "todo_update", "data": {"explanation": "new", "steps": _OPEN_LIST}},
        "notice": {"event": "provider_notice", "data": {"level": "info", "kind": "other", "message": "switched"}},
    }[last]

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer, get a message, and report the cost after the end.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield {"event": "message_patch", "data": {"chunk": "p0"}}
        await asyncio.to_thread(kwargs["on_steer"], "also")
        yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
        yield after
        yield {"event": "done", "data": {"assistant_message": "p0", "model": "m"}}
        yield {"event": "turn_stats", "data": {"stats": {"output_tokens": 5}}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    replies = [message for message in _shown(client) if message["role"] == "assistant"]
    assert [reply["content"] for reply in replies] == (["p0", ""] if last == "list" else ["p0"])
    assert [bool(reply.get("stats")) for reply in replies] == [reply is replies[-1] for reply in replies]
    if last == "list":
        assert not replies[0].get("todos")
        assert replies[1]["todos"]["explanation"] == "new"
    else:
        assert [notice["message"] for notice in replies[0]["notices"]] == ["switched"]


def test_a_script_before_a_message_keeps_the_record_of_its_changes(database: Engine) -> None:
    """The record moves into the row of the part that ran the script.

    Args:
        database: The engine.
    """
    store = _StubStore(database)
    asked = agent_mod._persist_user_turn(store, _CHAT, "go", author=_ALICE)
    steer = agent_mod._persist_user_turn(store, _CHAT, "also", steer=True, author=_ALICE)
    with Session(database) as session:
        session.add(
            AgentCodeCallModel(
                conversation_id=_CHAT,
                run_id="script",
                seq=0,
                title="t",
                tool="write_workspace_file",
                arguments={"path": "a"},
                status="ok",
                created_at=datetime.now(UTC),
            )
        )
        session.commit()
    outcome = {"state": "ok", "calls": 1, "more": {"changes": 1}}
    script = {"id": "script", "tool": "run_code", "status": "done", "payload": {"kind": "code", "outcome": outcome}}
    first = agent_mod._ReplyPart(steer_id=steer, content="p0", metadata={}, calls=1, thoughts=0, tool_calls=[script])
    agent_mod._persist_assistant_turn(store, _CHAT, "p1", [], "m", user_message_id=asked, earlier=[first])
    with Session(database) as session:
        calls = session.scalars(select(AgentMessageModel.tool_calls).where(AgentMessageModel.content == "p0")).one()
        assert session.scalars(select(AgentCodeCallModel)).all() == []
    [stored] = calls or []
    assert stored["payload"]["outcome"] == {**outcome, "record": [["write_workspace_file", {"path": "a"}, "ok"]]}


@contextlib.contextmanager
def _message_selects(engine: Engine) -> Generator[list[tuple[str, int]]]:
    """Record each read of the message table with the number of rows that the database returned.

    Args:
        engine: The engine.

    Yields:
        The statements and their row counts, in order. SQLite gives no count for a read.
    """
    seen: list[tuple[str, int]] = []

    def record(_connection: Any, cursor: Any, statement: str, *_args: Any) -> None:
        """Keep one read.

        Args:
            _connection: The connection.
            cursor: The cursor that ran the statement.
            statement: The SQL text.
            *_args: The rest of the event.
        """
        if statement.startswith("SELECT") and "FROM agent_messages" in statement:
            seen.append((statement, cursor.rowcount))

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "after_cursor_execute", record)


@pytest.mark.parametrize("cut", [False, True])
def test_a_stored_reply_is_not_read_back(database: Engine, cut: bool) -> None:
    """Each part gets the id of its own row, and no read loads the calls that the save just wrote.

    Args:
        database: The engine.
        cut: Whether the user deleted the message that closed the first part.
    """
    store = _StubStore(database)
    asked = agent_mod._persist_user_turn(store, _CHAT, "go", author=_ALICE)
    steer = agent_mod._persist_user_turn(store, _CHAT, "also", steer=True, author=_ALICE)
    first = agent_mod._ReplyPart(
        steer_id=steer + 1000 if cut else steer,
        content="p0",
        metadata={},
        calls=1,
        thoughts=0,
        tool_calls=[{"id": "1", "tool": "read", "status": "done"}],
    )
    calls = [{"id": "2", "tool": "read", "status": "done"}]
    with _message_selects(database) as seen:
        last = agent_mod._persist_assistant_turn(store, _CHAT, "p1", calls, "m", user_message_id=asked, earlier=[first])
    # The one read is of the user's messages under the lock.
    assert len(seen) == 1
    with Session(database) as session:
        replies = select(AgentMessageModel).where(AgentMessageModel.role == "assistant")
        rows = {row.content: row.id for row in session.scalars(replies)}
    assert rows == ({"p0": first.message_id} if cut else {"p0": first.message_id, "p1": last})
    assert (last is None) == cut


def test_a_reply_whose_commit_fails_gives_no_ids(database: Engine) -> None:
    """The caller saves late data on the ids, so they must not name rows that do not exist.

    Args:
        database: The engine.
    """
    store = _StubStore(database)
    asked = agent_mod._persist_user_turn(store, _CHAT, "go", author=_ALICE)
    steer = agent_mod._persist_user_turn(store, _CHAT, "also", steer=True, author=_ALICE)
    first = agent_mod._ReplyPart(steer_id=steer, content="p0", metadata={}, calls=0, thoughts=0)

    def fail(_session: Session) -> None:
        """Fail the commit.

        Args:
            _session: The session that commits.
        """
        raise RuntimeError("lost")

    event.listen(Session, "before_commit", fail)
    try:
        with pytest.raises(RuntimeError, match="lost"):
            agent_mod._persist_assistant_turn(store, _CHAT, "p1", [], "m", user_message_id=asked, earlier=[first])
    finally:
        event.remove(Session, "before_commit", fail)
    assert first.message_id is None
    with Session(database) as session:
        assert not session.scalars(select(AgentMessageModel).where(AgentMessageModel.role == "assistant")).all()


def _ask_call(status: str, options: int = 2) -> dict[str, Any]:
    """Build a stored question call.

    Args:
        status: The call's state.
        options: How many answers it offers.

    Returns:
        The call.
    """
    question = {"question": "Which?", "options": [{"label": f"o{number}"} for number in range(options)]}
    return {"id": "q", "tool": "ask_user", "status": status, "payload": {"result": {"questions": [question]}}}


_READ_CALL = {"id": "r", "tool": "read", "status": "done", "payload": {"result": "ask_user"}}


@pytest.mark.parametrize(
    ("rows", "asks", "loads"),
    [
        ([("assistant", "a", [_READ_CALL, _ask_call("done")])], True, True),
        ([("assistant", "a", [_ask_call("done"), _READ_CALL])], True, True),
        # A wake turn's hidden row does not count.
        ([("assistant", "a", [_ask_call("done")]), ("user", agent_mod._WAKE_MARK, None)], True, True),
        ([("assistant", "a", [_ask_call("error")])], False, True),
        ([("assistant", "a", [_ask_call("done", options=1)])], False, True),
        ([("assistant", "a", [_READ_CALL])], False, False),
        ([("assistant", "a", None)], False, False),
        # Only the newest message counts.
        ([("assistant", "a", [_ask_call("done")]), ("user", "answer", None)], False, False),
        ([("assistant", "a", [_ask_call("done")]), ("assistant", "b", [_READ_CALL])], False, False),
    ],
)
def test_a_reply_without_a_question_does_not_load_its_calls(
    database: Engine, rows: list[tuple[str, str, list[dict[str, Any]] | None]], asks: bool, loads: bool
) -> None:
    """The answer is the same on both databases. PostgreSQL returns the calls only when one is a question.

    Args:
        database: The engine.
        rows: The role, the text and the calls of each message.
        asks: Whether the chat waits on a question.
        loads: Whether PostgreSQL returns the newest message.
    """
    with Session(database) as session:
        for role, content, calls in rows:
            session.add(AgentMessageModel(conversation_id=_CHAT, role=role, content=content, tool_calls=calls))
            session.commit()
    with _message_selects(database) as seen, Session(database) as session:
        assert agent_mod._newest_message_asks(session, _CHAT) is asks
    [(_, returned)] = seen
    if database.dialect.name == "postgresql":
        assert returned == int(loads)


def test_a_subagents_later_call_stays_with_it_and_narration_counts_the_calls_of_its_own_part(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message during a turn does not move a subagent's work, and each part counts its calls from zero.

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
    """

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Start a subagent, then get a message while it works.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield {"event": "tool_start", "data": {"id": "sub", "tool": "subagent", "arguments": {}}}
        early = {"id": "early", "tool": "exec_command", "parent_id": "sub"}
        yield {"event": "tool_start", "data": {**early, "arguments": {}}}
        yield {"event": "tool_end", "data": {**early, "status": "ok", "result": ""}}
        await asyncio.to_thread(kwargs["on_steer"], "also")
        yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
        for call in (
            {"id": "child", "tool": "exec_command", "parent_id": "sub"},
            {"id": "own", "tool": "exec_command"},
        ):
            yield {"event": "tool_start", "data": {**call, "arguments": {}}}
            yield {"event": "tool_end", "data": {**call, "status": "ok", "result": ""}}
        yield {"event": "reasoning_patch", "data": {"chunk": "hmm"}}
        yield {"event": "message_patch", "data": {"chunk": "looking", "phase": "commentary"}}
        yield {"event": "tool_start", "data": {"id": "next", "tool": "exec_command", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "next", "tool": "exec_command", "status": "ok", "result": ""}}
        yield {"event": "tool_end", "data": {"id": "sub", "tool": "subagent", "status": "ok", "result": ""}}
        yield {"event": "done", "data": {"assistant_message": "", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    _, _, first, _, second = _shown(client)
    assert [call["id"] for call in first["tool_calls"]] == ["sub", "early", "child"]
    assert [call["id"] for call in second["tool_calls"]] == ["own", "next"]
    assert second["narration"] == [{"text": "looking", "toolsBefore": 1}]
    assert [(row["reasoning"], row["toolsBefore"]) for row in second["thinking"]] == [("hmm", 1)]


_CLI = "claude-code/claude-haiku-5-5"


@pytest.mark.parametrize("action", ["retry", "edit"])
@pytest.mark.parametrize("turns", [1, 2])
@pytest.mark.parametrize(("model", "kept"), [(_CLI, 24), ("claude-code/claude-sonnet-5-5", 7)], ids=["same", "other"])
def test_a_new_run_of_a_message_sent_during_a_turn_keeps_the_context_window(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, action: str, turns: int, model: str, kept: int
) -> None:
    """The CLI gets as much history as the window it reported allows, and another model gets the default (TD-d-1).

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
        action: What the user does with the message.
        turns: How many turns the chat has. The user sent a message during the last one.
        model: The model of the new run.
        kept: How many rows the agent gets, with the note about messages that do not fit.
    """
    seen: dict[str, Any] = {}
    window = {"event": "context_usage", "data": {"context_window": 1_000_000, "used": 5}}

    async def plain(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Report the window and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.update(kwargs)
        yield window
        yield {"event": "done", "data": {"assistant_message": "first", "model": "m"}}

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Report the window and answer around a message of the user.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield window
        yield {"event": "message_patch", "data": {"chunk": "p0"}}
        await asyncio.to_thread(kwargs["on_steer"], "also")
        yield {"event": "steer_applied", "data": {"ids": ["s"], "text": "also"}}
        yield {"event": "message_patch", "data": {"chunk": "p1"}}
        yield {"event": "done", "data": {"assistant_message": "p0p1", "model": "m"}}

    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    big = [{"role": role, "content": f"w{n} " * 12_000} for n in range(12) for role in ("user", "assistant")]
    again = {"user_message": "also", "regenerate": True}
    if action == "edit":
        again = {"user_message": "changed", "edit_user_text": "also"}
    last = {"user_message": "b"}
    for agent, body in [(plain, {"user_message": "a"})] * (turns - 1) + [
        (steered, last),
        (plain, {**again, "chat_history": big, "model": model}),
    ]:
        monkeypatch.setattr(agent_mod, "run_generalist_agent", agent)
        body = {"chat_history": [], "wizard_state": {}, "conversation_id": _CHAT, "model": _CLI, **body}
        assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    assert len(seen["chat_history"]) == kept


@pytest.mark.parametrize("stopped", [False, True], ids=["reported", "stopped"])
async def test_each_part_of_a_reply_holds_the_turns_context_and_one_holds_its_cost(
    database: Engine, stopped: bool
) -> None:
    """A stopped turn reports its context after its reply is stored, and each part gets it too (TD-d-1).

    Args:
        database: The engine.
        stopped: The user stops the turn before it reports.
    """
    store = _StubStore(database)
    state = {"system_and_tools": 900, "turn_model": "m"}
    asked = agent_mod._persist_user_turn(store, _CHAT, "go", author=_ALICE)
    steer = agent_mod._persist_user_turn(store, _CHAT, "also", steer=True, author=_ALICE)

    async def turn() -> AsyncIterator[dict[str, Any]]:
        """Answer around the message of the user.

        Yields:
            The turn's events.
        """
        if not stopped:
            yield {"event": "context_state", "data": state}
        yield {"event": "message_patch", "data": {"chunk": "p0"}}
        yield {"event": "steer_applied", "data": {"ids": ["s"], "text": "also"}}
        yield {"event": "message_patch", "data": {"chunk": "p1"}}
        if stopped:
            await asyncio.Event().wait()
        yield {"event": "done", "data": {"assistant_message": "p0p1", "model": "m", "stats": {"tokens": 5}}}

    async def stopped_context() -> dict[str, Any]:
        """Report the context of the stopped turn.

        Returns:
            The state.
        """
        return state

    # The wrapper is an async generator; its declared type has no ``aclose``.
    wrapped: Any = agent_mod._wrap_with_persistence(
        turn(),
        job_store=store,
        conversation_id=_CHAT,
        title="hi",
        wizard_state_before={},
        user_message_id=asked,
        steer_ids={"also": steer},
        stopped_context=stopped_context,
    )
    async for event_ in wrapped:
        if stopped and event_.get("data", {}).get("chunk") == "p1":
            break
    await wrapped.aclose()
    await asyncio.gather(*agent_mod._stopped_context_tasks)
    with Session(database) as session:
        rows = [row for row in late_subagents.chat_rows(session, _CHAT) if row.role == "assistant"]
    assert [row.content for row in rows] == ["p0", "p1"]
    assert [row.router_metadata.get("context") for row in rows] == [state, state]
    assert ["stats" in row.router_metadata for row in rows] == [False, not stopped]


def test_a_cut_turn_that_holds_only_a_list_is_stored(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The open tab shows the list as cut short, so a reload does too (TD-c-1).

    Args:
        client: The signed-in client.
        monkeypatch: Fakes the agent.
    """
    steps: list[dict[str, Any]] = []

    async def listed(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Write a list, then fail.

        Args:
            **_kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield {"event": "todo_update", "data": {"explanation": "", "steps": steps}}
        yield {"event": "error", "data": {"error": "broken"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", listed)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    # An empty list shows nothing, so it needs no reply.
    assert [m["content"] for m in _shown(client)] == ["ask", "go"]
    steps = _OPEN_LIST
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    assert _shown(client)[-1]["todos"] == {"explanation": "", "steps": _OPEN_LIST, "cut_short": True}


_ALICE, _BOB = "alice@example.com", "bob@example.com"


def _late_call(name: str) -> dict[str, Any]:
    """Build the stored call of a subagent whose end its main agent did not get.

    Args:
        name: The part that started it.

    Returns:
        The call. Its id has the form that a real one has.
    """
    payload = {"kind": "subagent", "uncollected": True, "result": name, "arguments": {"model": "m", "task": name}}
    return {"id": name * 6, "tool": agent_mod.SUBAGENT_TOOL, "status": "done", "payload": payload}


def _reply_around_bob(database: Engine, order: list[str], asker: str | None = _ALICE) -> list[Any]:
    """Store a reply of Alice's turn while Bob's message and her own messages into the turn come.

    Args:
        database: The engine.
        order: "bob" for his message, or the text of a message that Alice sends into her turn.
        asker: The stored author of the message that the turn answers.

    Returns:
        The chat's rows in order.
    """
    store = _StubStore(database)
    with Session(database) as session:
        session.add(UserModel(email=_BOB, name="bob", password_hash="x"))
        session.add(ChatShareGrantModel(conversation_id=_CHAT, grantee_username=_BOB, role="editor", created_by=_ALICE))
        session.commit()
    asked = agent_mod._persist_user_turn(store, _CHAT, "go", author=asker)
    steers = []
    for text_ in order:
        if text_ == "bob":
            bobs = agent_mod._persist_user_turn(store, _CHAT, "bob", author=_BOB)
            # Bob's own turn runs too, and its subagents are on his message until its reply is stored.
            agent_mod._save_late_metadata(store, bobs, {"helpers": [_late_call("b0")]})
        else:
            steers.append(agent_mod._persist_user_turn(store, _CHAT, text_, steer=True, author=_ALICE))
    parts = [
        agent_mod._ReplyPart(
            content=f"p{number}",
            tool_calls=[_late_call(f"a{number}")],
            metadata={"todos": {"explanation": f"p{number}", "steps": _OPEN_LIST}},
            steer_id=steer,
            calls=0,
            thoughts=0,
        )
        for number, steer in enumerate([*steers, None])
    ]
    last = parts.pop()
    agent_mod._persist_assistant_turn(
        store,
        _CHAT,
        last.content,
        last.tool_calls,
        "m",
        router_metadata=last.metadata,
        user_message_id=asked,
        earlier=parts,
    )
    with Session(database) as session:
        return list(late_subagents.chat_rows(session, _CHAT))


@pytest.mark.parametrize(
    ("order", "shown"),
    [
        (["bob"], ["go", "p0", "bob"]),
        (["bob", "s1"], ["go", "bob", "p0", "s1", "p1"]),
        (["s1", "bob"], ["go", "p0", "s1", "p1", "bob"]),
        (["s1", "bob", "s2"], ["go", "p0", "s1", "bob", "p1", "s2", "p2"]),
        (["bob", "s1", "s2"], ["go", "bob", "p0", "s1", "p1", "s2", "p2"]),
    ],
    ids="-".join,
)
@pytest.mark.parametrize("asker", [_ALICE, None], ids=["alice", "unknown"])
def test_a_reply_around_another_users_message_stays_with_its_asker(
    database: Engine, client: TestClient, order: list[str], shown: list[str], asker: str | None
) -> None:
    """Each part belongs to who asked, also when another user's message stands before it (TD-d-0).

    Args:
        database: The engine.
        client: The signed-in client.
        order: What the users send while the turn runs.
        shown: The chat after the turn.
        asker: Who asked. An unknown user's reply belongs to nobody.
    """
    rows = _reply_around_bob(database, order, asker)
    assert [row.content for row in rows][1:] == shown
    # The mark of the asker joins the part's own data (TD-e-2).
    lists = {row.content: row.router_metadata["todos"]["explanation"] for row in rows if row.content.startswith("p")}
    assert lists == {f"p{number}": f"p{number}" for number in range(len(order) - order.count("bob") + 1)}
    alices = [text_ for text_ in shown if text_ != "bob" and (asker or text_.startswith("s"))]
    for user, own in ((_ALICE, alices), (_BOB, ["bob"])):
        assert [row.content for row in late_subagents.own_rows(rows, user) if row] == own
    new = [f"a{number}" for number in range(len(order) - order.count("bob") + 1)]
    for away in (False, True):
        for user, notices in ((_ALICE, new if asker else []), (_BOB, ["b0"])):
            if not asker and not away:
                # Nobody else can get the ends of an unknown user's subagents, so each user's turn does.
                continue
            _, ends = agent_mod._chat_helpers(database, _CHAT, user, away=away)
            assert [end.call_id for end in ends] == [_late_call(name)["id"] for name in notices]

    # A summary of all rows has no author. One that stops before Bob's message is Alice's.
    end = AgentMessageModel(id=0, role="user", content="", router_metadata={})
    assert late_subagents.summary_author([*rows, end], end, _BOB) is None
    assert late_subagents.summary_author([*rows[1:], end], end, _ALICE) is None
    bobs = next(row for row in rows if row.content == "bob")
    mark = late_subagents.author_mark(_ALICE) if asker else None
    assert late_subagents.summary_author(rows[1:], bobs, _ALICE) == mark
    without_bob = [row for row in rows[1:] if row is not bobs]
    assert late_subagents.summary_author([*without_bob, end], end, _ALICE) == mark

    # The mark stays on the server.
    messages = client.get(f"/agent/conversations/{_CHAT}").json()["messages"]
    assert late_subagents.author_mark(_ALICE) not in str(messages)
    assert not any("author" in message for message in messages)


@pytest.mark.parametrize("order", [["bob", "s1"], ["s1", "bob", "s2"]], ids="-".join)
def test_a_result_of_a_reply_after_another_users_message_starts_only_the_askers_turn(
    database: Engine, client: TestClient, order: list[str]
) -> None:
    """Skynet reads a reply's subagents as the asker's, also when they stand after Bob's message.

    Args:
        database: The engine.
        client: The signed-in client.
        order: What the users send while the turn runs.
    """
    rows = _reply_around_bob(database, order)
    pending = {call["id"] for row in rows if row.content == "p1" for call in row.tool_calls}
    assert late_subagents.wake_permit(database, _CHAT, _ALICE, pending) == "refused"
    with Session(database) as session:
        session.query(ChatShareGrantModel).delete()
        session.commit()
    # Bob's message came after Alice's last one.
    assert late_subagents.wake_permit(database, _CHAT, _ALICE, pending) == "refused"
    agent_mod._persist_user_turn(_StubStore(database), _CHAT, "next", author=_ALICE)
    assert late_subagents.wake_permit(database, _CHAT, _ALICE, pending) == "start"
    with Session(database) as session:
        session.query(AgentConversationModel).filter_by(id=_CHAT).update({"username": _BOB})
        session.commit()
    agent_mod._persist_user_turn(_StubStore(database), _CHAT, "bob again", author=_BOB)
    assert late_subagents.wake_permit(database, _CHAT, _BOB, pending) != "start"


@pytest.mark.parametrize(
    ("action", "sent", "kept"),
    [
        ("retry", "s1", ["ask", "go", "bob", "p0"]),
        ("edit", "s1", ["ask", "go", "bob", "p0"]),
        ("edit", "bob", ["ask", "go"]),
    ],
)
def test_a_new_run_keeps_what_stands_before_the_message(
    database: Engine, client: TestClient, action: str, sent: str, kept: list[str]
) -> None:
    """A new run of a message drops the rows after it, and what the chat still shows is what is stored.

    Args:
        database: The engine.
        client: The signed-in client.
        action: What the user does with the message.
        sent: The message.
        kept: The rows that stay.
    """
    _reply_around_bob(database, ["bob", "s1"])
    before = _shown(client)
    again: dict[str, Any] = {"user_message": sent, "regenerate": True}
    if action == "edit":
        again = {"user_message": "changed", "edit_user_text": sent}
    body = {"chat_history": [], "wizard_state": {}, "conversation_id": _CHAT, **again}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    # Bob's turn has no reply yet, so the chat shows its subagents in a row without text.
    after = [m for m in _shown(client) if m["content"]]
    new = again["user_message"]
    assert [m["content"] for m in after] == [*kept, new, f"re: {new}"]
    assert after[: len(kept)] == before[: len(kept)]


def test_a_fork_has_no_authors(database: Engine, client: TestClient) -> None:
    """A copied reply has no mark, so it belongs to nobody, as every copied row.

    Args:
        database: The engine.
        client: The signed-in client.
    """
    _reply_around_bob(database, ["bob", "s1"])
    fork = client.post(f"/agent/conversations/{_CHAT}/fork", json={"user_turns": 4})
    assert fork.is_success, fork.text
    with Session(database) as session:
        rows = late_subagents.chat_rows(session, fork.json()["id"])
    assert [row.content for row in rows] == ["ask", "go", "bob", "p0", "s1", "p1"]
    assert not any("author" in (row.router_metadata or {}) for row in rows)
    for user in (_ALICE, _BOB):
        assert not any(late_subagents.own_rows(rows, user))


@contextlib.contextmanager
def _statements(engine: Engine) -> Generator[list[str]]:
    """Collect the reads of the chat's rows.

    Args:
        engine: The engine.

    Yields:
        The statements, filled while the block runs.
    """
    seen: list[str] = []

    def note(_connection: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        """Keep a statement on the messages.

        Args:
            _connection: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_args: The rest of the event.
        """
        if "agent_messages" in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def _store(
    engine: Engine, role: str, metadata: dict[str, Any] | None, calls: list[dict[str, Any]] | None = None
) -> None:
    """Store one row at the end of the chat.

    Args:
        engine: The engine.
        role: The row's role.
        metadata: The row's metadata.
        calls: The row's tool calls.
    """
    with Session(engine) as session:
        row = AgentMessageModel(conversation_id=_CHAT, role=role, content="x", router_metadata=metadata)
        row.tool_calls = calls
        session.add(row)
        session.commit()


def _todos(name: str) -> dict[str, Any]:
    """Build the metadata of a row with a to-do list.

    Args:
        name: Tells the list from the others.
    """
    return {"todos": {"explanation": name, "steps": _OPEN_LIST}}


def _signed(username: str) -> dict[str, Any]:
    """Build the metadata that names who sent a row.

    Args:
        username: The sender.
    """
    return {"author": late_subagents.author_mark(username)}


@pytest.mark.parametrize(
    ("rows", "alices", "bobs"),
    [
        # An empty author is an unknown user, also right after the reader's own message.
        ([("user", _signed(_ALICE)), ("assistant", {"author": None, **_todos("no")})], None, None),
        # A reply with no author answers the message before it.
        ([("user", _signed(_ALICE)), ("assistant", _todos("a"))], "a", None),
        ([("user", _signed(_ALICE)), ("user", _signed(_BOB)), ("assistant", _todos("b"))], None, "b"),
        ([("user", _signed(_ALICE)), ("user", {}), ("assistant", _todos("no"))], None, None),
        ([("user", _signed(_ALICE)), ("user", None), ("assistant", _todos("no"))], None, None),
        # A named author wins over the message before the reply.
        ([("user", _signed(_BOB)), ("assistant", {**_signed(_ALICE), **_todos("a")})], "a", None),
        # A steer does not change whose message the reply answers.
        (
            [("user", _signed(_ALICE)), ("user", {**_signed(_BOB), "steer": True}), ("assistant", _todos("a"))],
            "a",
            None,
        ),
        # The latest own list counts, not the latest list.
        (
            [
                ("user", _signed(_ALICE)),
                ("assistant", _todos("old")),
                ("assistant", _todos("a")),
                ("user", _signed(_BOB)),
                ("assistant", _todos("b")),
            ],
            "a",
            "b",
        ),
    ],
    ids=["null-author", "own", "missing-author", "unsigned", "no-metadata", "named", "steer", "latest"],
)
def test_a_turn_reads_only_its_users_last_list(
    database: Engine, rows: list[tuple[str, dict[str, Any] | None]], alices: str | None, bobs: str | None
) -> None:
    """The to-do read gives the rule for own rows the same metadata, and does not load texts or calls.

    Args:
        database: The engine.
        rows: The role and the metadata of each row.
        alices: The list that Alice's turn gets.
        bobs: The list that Bob's turn gets.
    """
    for role, metadata in rows:
        _store(database, role, metadata)
    for user, name in ((_ALICE, alices), (_BOB, bobs)):
        with _statements(database) as seen:
            found = agent_mod._last_todos(database, _CHAT, user)
        assert found == (_todos(name)["todos"] if name else None)
        assert len(seen) == 1
        assert "agent_messages.tool_calls" not in seen[0]
        assert "agent_messages.content" not in seen[0]


def test_a_chat_without_subagents_does_not_load_its_calls(database: Engine) -> None:
    """PostgreSQL looks for a subagent first. SQLite reads the rows, as it has no such operators.

    Args:
        database: The engine.
    """
    _store(database, "user", _signed(_ALICE))
    # The name in a result or another chat's subagent is not a subagent of this chat.
    _store(database, "assistant", _todos("a"), [{"id": "1", "tool": "read", "payload": {"result": "subagent helpers"}}])
    _store(database, "assistant", None)
    with Session(database) as session:
        session.add(
            AgentMessageModel(conversation_id="other", role="assistant", content="x", tool_calls=[_late_call("o0")])
        )
        session.commit()
    with _statements(database) as seen:
        assert agent_mod._chat_helpers(database, _CHAT, _ALICE) == ((), ())
    assert len(seen) == 1
    assert seen[0].startswith("SELECT EXISTS") == (database.dialect.name == "postgresql")


@pytest.mark.parametrize("away", [False, True])
@pytest.mark.parametrize("stored", ["reply", "crash"])
def test_a_subagent_is_found_on_a_reply_and_on_a_message_without_reply(
    database: Engine, stored: str, away: bool
) -> None:
    """Both places that can hold a subagent call make the turn read the rows.

    Args:
        database: The engine.
        stored: Where the call is. A crash leaves it on the user's row.
        away: Whether Skynet starts the turn by itself.
    """
    calls = [_late_call("a0")]
    if stored == "crash":
        _store(database, "user", {**_signed(_ALICE), "helpers": calls})
    else:
        _store(database, "user", _signed(_ALICE))
        _store(database, "assistant", None, [{"id": "1", "tool": "read"}, *calls])
    _, ends = agent_mod._chat_helpers(database, _CHAT, _ALICE, away=away)
    assert [end.call_id for end in ends] == [calls[0]["id"]]
