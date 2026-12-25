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


@pytest.mark.parametrize("action", ["retry", "edit"])
def test_a_late_save_after_a_new_run_of_a_message_keeps_only_the_reply_before_it(
    database: Engine, client: TestClient, action: str
) -> None:
    """The user acts on a message of a stopped turn before the turn's reply is stored.

    Args:
        database: The engine.
        client: The signed-in client.
        action: What the user does with the message.
    """
    store = _StubStore(database)
    with Session(database) as session:
        asked = session.scalars(select(AgentMessageModel.id).where(AgentMessageModel.conversation_id == _CHAT)).one()
    steer = agent_mod._persist_user_turn(store, _CHAT, "also", steer=True, author="alice@example.com")
    ids = {"also": steer}

    async def run() -> None:
        """Stop the turn after the message, with the new run between the stop and the save."""

        async def source() -> AsyncIterator[dict[str, Any]]:
            """Give one part before the message and one after it.

            Yields:
                The turn's events.
            """
            for step in _steps_of("p0"):
                yield step
            yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
            for step in _steps_of("p1"):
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
        await asyncio.to_thread(kwargs["on_steer"], "also")
        yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
        for call in (
            {"id": "child", "tool": "exec_command", "parent_id": "sub"},
            {"id": "own", "tool": "exec_command"},
        ):
            yield {"event": "tool_start", "data": {**call, "arguments": {}}}
            yield {"event": "tool_end", "data": {**call, "status": "ok", "result": ""}}
        yield {"event": "message_patch", "data": {"chunk": "looking", "phase": "commentary"}}
        yield {"event": "tool_start", "data": {"id": "next", "tool": "exec_command", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "next", "tool": "exec_command", "status": "ok", "result": ""}}
        yield {"event": "tool_end", "data": {"id": "sub", "tool": "subagent", "status": "ok", "result": ""}}
        yield {"event": "done", "data": {"assistant_message": "", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    body = {"user_message": "go", "chat_history": [], "wizard_state": {}, "conversation_id": _CHAT}
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    _, _, first, _, second = _shown(client)
    assert [call["id"] for call in first["tool_calls"]] == ["sub", "child"]
    assert [call["id"] for call in second["tool_calls"]] == ["own", "next"]
    assert second["narration"] == [{"text": "looking", "toolsBefore": 1}]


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
