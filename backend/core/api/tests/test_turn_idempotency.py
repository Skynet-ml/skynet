"""A send that the client repeats, the stored history, and the key that every client of a turn can use.

The agent, the charge and the Redis server are fakes, as in ``test_turn_events``. The rest is the real path.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.orm import Session

from ...constants import WAKE_MARK
from ...service_gateway.agents.steering import get_steer_store
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    Base,
    BillingCustomerModel,
    ChatShareGrantModel,
    UserModel,
)
from ..routers import generalist_agent as agent_mod
from ..routers import turn_events
from ..routers._chat_window import stored_window
from ..routers.agent_history import TURN_RUNS_KEY
from .test_generalist_persistence import _fund, _RunningChat, running_chat
from .test_turn_events import (
    _KEY,
    _POST,
    _STOP,
    _ended,
    _follow,
    _other_instance,
    _start,
    _Stream,
    _until,
    chat,
    store,
)

__all__ = ["chat", "running_chat", "store"]

_ID = "send-0123456789abcdef"
_EDITOR = "mallory@example.com"
_DB_URL = os.environ.get("SKYNET_SCHEDULE_TEST_DB_URL", "")


def _rows(engine: Engine, content: str = "slow") -> list[AgentMessageModel]:
    """Return the stored user messages with a text.

    Args:
        engine: The chat database.
        content: The text.

    Returns:
        The rows, the oldest first.
    """
    with Session(engine) as session:
        found = select(AgentMessageModel).where(AgentMessageModel.role == "user", AgentMessageModel.content == content)
        return list(session.scalars(found.order_by(AgentMessageModel.id)))


def _chats(engine: Engine) -> int:
    """Return the number of chats.

    Args:
        engine: The chat database.

    Returns:
        The number.
    """
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(AgentConversationModel)) or 0


def _fund_too(engine: Engine) -> None:
    """Give the second user a balance.

    Args:
        engine: The chat database.
    """
    with Session(engine) as session:
        session.add(BillingCustomerModel(username=_EDITOR, stripe_customer_id="cus_2", balance_cents=10_000))
        session.commit()


def _send(chat: _RunningChat, fields: dict[str, Any]) -> _Stream:
    """Send the slow message with these fields of the request.

    Args:
        chat: The served chat.
        fields: Fields that replace the ones of the request, or add to them.

    Returns:
        The request.
    """
    request = {"user_message": "slow", "conversation_id": chat.conversation_id, "steer_key": _KEY, "detach": True}
    return _Stream(chat.app, "POST", _POST, json={**request, **fields})


def _start_as_editor(chat: _RunningChat, **body: Any) -> _Stream:
    """Send the slow message as the second user.

    Args:
        chat: The served chat.
        **body: As ``fields`` of :func:`_send`.

    Returns:
        The request.
    """
    request = {"user_message": "slow", "conversation_id": chat.conversation_id, "steer_key": _KEY, "detach": True}
    return _Stream(chat.app, "POST", _POST, name=_EDITOR, json={**request, **body})


def _finished(stream: _Stream, turn_id: str, conversation_id: str) -> None:
    """Check that a response names a turn that ended.

    Args:
        stream: The response, which ended.
        turn_id: The turn's id.
        conversation_id: The turn's chat.
    """
    assert stream.status == 200
    assert json.loads(stream.text) == {"conversation_id": conversation_id, "turn_id": turn_id, "state": "finished"}


@pytest.fixture
def titles(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the title model's calls.

    Args:
        monkeypatch: Replaces the title model.

    Returns:
        The chats that got a title, one entry for each call.
    """
    calls: list[str] = []

    def title(*args: Any) -> str:
        """Note the chat that gets a title.

        Args:
            *args: The title model's arguments; the fourth one is the chat.

        Returns:
            No title.
        """
        calls.append(args[3])
        return ""

    monkeypatch.setattr(agent_mod, "_ai_title", title)
    return calls


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Give the test its own schema of a real PostgreSQL.

    Yields:
        The engine.
    """
    if not _DB_URL.startswith("postgresql"):
        pytest.skip("Set SKYNET_SCHEDULE_TEST_DB_URL to a disposable PostgreSQL database.")
    schema = f"turn_ids_{uuid4().hex[:12]}"
    admin = create_engine(_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        # A disposable PostgreSQL can lack the vector extension, which only the embedding tables need.
        tables = [table for table in Base.metadata.sorted_tables if "embedding" not in table.name]
        Base.metadata.create_all(engine, tables=tables)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("new_chat", [False, True])
async def test_a_repeated_send_joins_the_running_turn_and_then_names_it(
    chat: _RunningChat, titles: list[str], new_chat: bool
) -> None:
    """A client that lost every reply gets the first turn, also with no id of the new chat and no credit left."""
    before = _chats(chat.engine)
    send = {"client_turn_id": _ID, "conversation_id": None if new_chat else chat.conversation_id}
    first = _send(chat, send)
    await first.until("partial")
    await first.leave()
    with Session(chat.engine) as session:
        session.query(BillingCustomerModel).delete()
        session.commit()
    again = _send(chat, {**send, "steer_key": "another-key"})
    await again.until("partial")
    assert again.text.startswith('event: turn_replay\ndata: {"last": ')
    assert again.turn_id == first.turn_id
    chat.gate.set()
    await again.end()
    await _ended()
    assert again.events[: len(first.events)] == first.events
    assert again.events[-1][2] == "event: turn_end\ndata: {}"

    (row,) = _rows(chat.engine)
    late = _send(chat, send)
    await late.end()
    _finished(late, first.turn_id, row.conversation_id)
    assert len(_rows(chat.engine)) == 1
    assert chat.ran == ["slow"]
    assert chat.charged == ["alice@example.com"]
    assert _chats(chat.engine) == before + new_chat
    assert titles == ([row.conversation_id] if new_chat else [])


async def _send_at_once(chat: _RunningChat, conversation_id: str | None, count: int = 4) -> list[_Stream]:
    """Send one message several times, each time after every request looked for an earlier one.

    Args:
        chat: The served chat.
        conversation_id: The chat, or ``None`` for a new one.
        count: How many times.

    Returns:
        The requests.
    """
    looks = 0
    look = agent_mod._first_send

    def wait(*args: Any) -> Any:
        """Hold the first look of each request until all of them found nothing.

        Args:
            *args: The arguments of the look.

        Returns:
            What the look found.
        """
        nonlocal looks
        found = look(*args)
        looks += 1
        if looks <= count:
            until = time.monotonic() + 5
            while looks < count and time.monotonic() < until:
                time.sleep(0.005)
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agent_mod, "_first_send", wait)
        sends = [_start(chat, conversation_id=conversation_id, client_turn_id=_ID) for _ in range(count)]
        for send in sends:
            await send.until("partial")
    return sends


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("new_chat", [False, True])
async def test_equal_sends_at_the_same_time_run_once(chat: _RunningChat, titles: list[str], new_chat: bool) -> None:
    """All of them pass the first look, and the database lets one of them start the turn."""
    before = _chats(chat.engine)
    sends = await _send_at_once(chat, None if new_chat else chat.conversation_id)
    chat.gate.set()
    for send in sends:
        await send.end()
    await _ended()
    assert all(send.events == sends[0].events for send in sends)
    assert (len(_rows(chat.engine)), chat.ran, chat.charged) == (1, ["slow"], ["alice@example.com"])
    assert (_chats(chat.engine), len(titles)) == (before + new_chat, int(new_chat))
    # The sends that started nothing left the chat as free as one send does.
    chat.ran.clear()
    after = _start(chat, text="next")
    await after.end()
    assert (after.status, chat.ran) == (200, ["next"])


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("new_chat", [False, True])
async def test_equal_sends_run_once_on_postgresql(
    chat: _RunningChat, postgres: Engine, monkeypatch: pytest.MonkeyPatch, titles: list[str], new_chat: bool
) -> None:
    """The row lock and the unique keys of PostgreSQL decide, as for two app copies."""
    with Session(postgres) as session:
        session.add(UserModel(email="alice@example.com", name="A", password_hash="x"))
        session.add(AgentConversationModel(id="c" * 36, username="alice@example.com", title="t"))
        session.commit()
    _fund(postgres)
    app_store = chat.app.state.job_store
    routes = list(chat.app.router.routes)
    monkeypatch.setattr(app_store, "engine", postgres)
    monkeypatch.setattr(agent_mod.get_pi_subagent_stops(), "_engine", postgres)
    chat.app.router.routes.clear()
    chat.app.include_router(agent_mod.create_generalist_agent_router(job_store=app_store))
    chat.app.include_router(turn_events.create_turn_events_router(job_store=app_store))
    try:
        sends = await _send_at_once(chat, None if new_chat else "c" * 36)
        chat.gate.set()
        for send in sends:
            await send.end()
        await _ended()
        assert len({send.turn_id for send in sends}) == 1
        assert (len(_rows(postgres)), chat.ran, chat.charged) == (1, ["slow"], ["alice@example.com"])
        assert (_chats(postgres), len(titles)) == (1 + new_chat, int(new_chat))
    finally:
        chat.app.router.routes[:] = routes
        get_steer_store().bind_engine(chat.engine)
        agent_mod.get_approval_registry().bind_engine(chat.engine)


@pytest.mark.usefixtures("store")
async def test_a_repeated_send_of_a_turn_without_a_log_says_that_it_runs(chat: _RunningChat) -> None:
    """Nobody can follow a turn without ``detach``, so the answer comes at once and starts nothing."""
    first = _start(chat, detach=False, client_turn_id=_ID)
    await first.until("partial")
    since = time.monotonic()
    again = _start(chat, detach=False, client_turn_id=_ID)
    await again.end()
    assert time.monotonic() - since < 3
    (row,) = _rows(chat.engine)
    assert json.loads(again.text) == {
        "conversation_id": chat.conversation_id,
        "turn_id": str(row.id),
        "state": "running",
    }
    chat.gate.set()
    await first.end()
    assert chat.ran == ["slow"]


async def test_a_repeated_send_of_a_turn_that_lost_its_log_waits_only_a_moment(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, store: Any
) -> None:
    """The turn runs on after its log is gone, and the repeated send says so."""
    monkeypatch.setattr(agent_mod, "_FIRST_TURN_SECONDS", 0.3)
    first = _start(chat, client_turn_id=_ID)
    await first.until("partial")
    await store.drop(first.turn_id)
    again = _start(chat, client_turn_id=_ID)
    await again.end()
    assert json.loads(again.text)["state"] == "running"


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("new_chat", [False, True])
@pytest.mark.parametrize("edit", [False, True])
async def test_a_send_that_failed_before_its_turn_ran_starts_with_the_next_try(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, titles: list[str], new_chat: bool, edit: bool
) -> None:
    """Its message stays one row, an edit deletes the replaced turns only once, and a new chat gets its title."""
    await chat.send("hi")
    chat.ran.clear()
    # The turn before the replaced one has the same text, so a second replace would delete it.
    fields: dict[str, Any] = {"regenerate": True, "text": "hi"} if edit else {"text": "slow"}
    fields |= {"client_turn_id": _ID, "conversation_id": None if new_chat else chat.conversation_id}
    chat.gate.set()
    with monkeypatch.context() as patch:
        patch.setattr(agent_mod, "_with_media_references", lambda *_args: 1 / 0)
        failed = _start(chat, **fields)
        with pytest.raises(ZeroDivisionError):
            await failed.end()
    (row,) = [row for row in _rows(chat.engine, fields["text"]) if row.client_turn_id == _ID]
    assert TURN_RUNS_KEY not in (row.router_metadata or {})
    stored = len(_rows(chat.engine, fields["text"]))
    chats = _chats(chat.engine)
    again = _start(chat, **fields)
    await again.end()
    await _ended()
    assert "event: done" in again.text
    assert (len(_rows(chat.engine, fields["text"])), _chats(chat.engine)) == (stored, chats)
    assert len(titles) == new_chat
    late = _start(chat, **fields)
    await late.end()
    _finished(late, again.turn_id, row.conversation_id)


@pytest.mark.usefixtures("store")
async def test_the_next_try_keeps_a_title_that_the_user_wrote(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, titles: list[str]
) -> None:
    """The first try made the chat, and the user named it before the next one."""
    chat.gate.set()
    with monkeypatch.context() as patch:
        patch.setattr(agent_mod, "_with_media_references", lambda *_args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            await _start(chat, client_turn_id=_ID, conversation_id=None).end()
    (row,) = [row for row in _rows(chat.engine) if row.client_turn_id == _ID]
    renamed = await chat.request("PATCH", f"/agent/conversations/{row.conversation_id}", json={"title": "Mine"})
    assert renamed.is_success
    assert "event: done" in await _start(chat, client_turn_id=_ID, conversation_id=None).end()
    assert titles == []


@pytest.mark.usefixtures("store")
async def test_a_message_that_cannot_be_saved_starts_no_turn(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the row nothing would stop a second turn. A send without the id runs unsaved, as before."""
    monkeypatch.setattr(agent_mod, "_persist_user_turn", lambda *_args, **_kwargs: 1 / 0)
    chat.gate.set()
    refused = _start(chat, client_turn_id=_ID)
    await refused.end()
    assert (refused.status, chat.ran) == (503, [])
    plain = _start(chat)
    await plain.end()
    assert (plain.status, chat.ran) == (200, ["slow"])


@pytest.mark.parametrize("value", ["", "short", "x" * 65, "send 0123456789abcdef", "שלום-0123456789abcdef", f"{_ID}\n"])
async def test_a_bad_id_is_refused(chat: _RunningChat, value: str) -> None:
    """An id is 16 to 64 letters, digits, ``-`` or ``_``."""
    send = _start(chat, client_turn_id=value)
    await send.end()
    assert (send.status, chat.ran) == (422, [])


def _share(engine: Engine, conversation_id: str) -> None:
    """Let another user write in the chat.

    Args:
        engine: The chat database.
        conversation_id: The chat.
    """
    with Session(engine) as session:
        session.add(
            ChatShareGrantModel(
                conversation_id=conversation_id, grantee_username=_EDITOR, role="editor", created_by="alice@example.com"
            )
        )
        session.commit()


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("shared", [False, True])
async def test_the_id_of_another_users_send_gives_nothing(chat: _RunningChat, shared: bool) -> None:
    """Also an editor of the chat gets no turn of another user by its id."""
    if shared:
        _share(chat.engine, chat.conversation_id)
    chat.gate.set()
    first = _start(chat, client_turn_id=_ID)
    await first.end()
    other = _start_as_editor(chat, client_turn_id=_ID)
    await other.end()
    assert (other.status, "agent.conversation.forbidden" in other.text) == (403, True)
    assert chat.ran == ["slow"]


@pytest.mark.usefixtures("store")
async def test_two_users_and_two_chats_can_use_one_id(chat: _RunningChat) -> None:
    """The id counts for one chat, and for one user when it creates a chat."""
    chat.gate.set()
    _fund_too(chat.engine)
    for sent in (
        _start(chat, client_turn_id=_ID),
        _start(chat, client_turn_id=_ID, conversation_id=None),
        _start_as_editor(chat, client_turn_id=_ID, conversation_id=None),
    ):
        await sent.end()
    await _ended()
    assert len({row.conversation_id for row in _rows(chat.engine)}) == 3


@pytest.mark.usefixtures("store")
async def test_a_copy_of_the_chat_and_a_replaced_message_do_not_keep_the_id(chat: _RunningChat) -> None:
    """A fork takes the same id for a send of its own, and a retry with a new id replaces the row."""
    chat.gate.set()
    first = _start(chat, client_turn_id=_ID)
    await first.end()
    for _ in range(2):
        fork = await chat.request("POST", f"/agent/conversations/{chat.conversation_id}/fork", json={"user_turns": 2})
        assert fork.status_code in (200, 201), fork.text
    copies = [row for row in _rows(chat.engine) if row.conversation_id != chat.conversation_id]
    assert [row.client_turn_id for row in copies] == [None, None]
    sent = _start(chat, client_turn_id=_ID, conversation_id=fork.json()["id"])
    await sent.end()
    assert "event: done" in sent.text
    retried = _start(chat, client_turn_id=f"{_ID}-2", regenerate=True)
    await retried.end()
    (row,) = [row for row in _rows(chat.engine) if row.conversation_id == chat.conversation_id]
    assert row.client_turn_id == f"{_ID}-2"


# The same rows and the same result as in the frontend's ``conversation-api.test.ts``, which sends them.
_ROWS: list[dict[str, Any]] = [
    {"role": "user", "content": "old"},
    {"role": "assistant", "content": "old reply"},
    {
        "role": "user",
        "content": "see שלום",
        "router_metadata": {
            "model_parts": [[0, 3]],
            "media": [{"id": "m1", "name": "a.png", "kind": "image"}],
            "compaction": {"summary": " The old part. ", "kept_turns": 0},
        },
    },
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": call_id, "tool": tool, "status": status, "payload": payload}
            for call_id, tool, status, payload in (
                ("t1", "read_file", "done", {"result": {"text": "שלום", "lines": [1, 2]}}),
                ("t2", "read_file", "error", {"result": None}),
                ("t3", "exec_command", "error", {"arguments": {}}),
                ("s1", "run_code", "done", {"kind": "code", "result": "out"}),
                ("t4", "read_file", "done", {"parentId": "s1", "result": "inside"}),
                ("s2", "run_code", "done", {"kind": "code", "stopped": True}),
                ("t5", "read_file", "done", {"parentId": "s2", "result": "before the cut"}),
                ("t6", "submit", "done", {"result": 1}),
            )
        ],
    },
    {"role": "user", "content": "and this", "router_metadata": {"steer": True}},
    {"role": "assistant", "content": " "},
    {"role": "user", "content": WAKE_MARK},
    {"role": "assistant", "content": "done"},
]
_CUT = "This call was cut off before it ended. It may have taken effect: check first."
_CUT_SCRIPT = (
    "This script was cut off before it ended. It can have made more calls than the ones listed before it. "
    "Check what it changed before you repeat a change."
)
# Each turn's place in ``_ROWS``, and the turn without its id.
_SENT: list[tuple[int, dict[str, Any]]] = [
    (
        2,
        {
            "role": "user",
            "content": "see שלום",
            "model_parts": [[0, 3]],
            "media": [{"name": "a.png", "kind": "image"}],
        },
    ),
    (
        3,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"tool": "read_file", "status": "done", "result": '{"text":"שלום","lines":[1,2]}'},
                {"tool": "read_file", "status": "error", "result": "null"},
                {"tool": "exec_command", "status": "error", "result": f'"{_CUT}"'},
                {"tool": "run_code", "status": "done", "result": '"out"'},
                {"tool": "read_file", "status": "done", "result": '"before the cut"'},
                {"tool": "run_code", "status": "done", "result": f'"{_CUT_SCRIPT}"'},
            ],
        },
    ),
    (4, {"role": "user", "content": "and this"}),
    (6, {"role": "user", "content": WAKE_MARK}),
    (7, {"role": "assistant", "content": "done"}),
]


@pytest.fixture
def compacted(chat: _RunningChat) -> tuple[str, list[dict[str, Any]]]:
    """Store a compacted chat, and return its id and the history that the web app sends for it.

    Args:
        chat: The served chat.

    Returns:
        The chat's id and the history.
    """
    with Session(chat.engine) as session:
        session.add(AgentConversationModel(id="compacted", username="alice@example.com", title="t"))
        session.flush()
        ids = []
        for row in _ROWS:
            message = AgentMessageModel(conversation_id="compacted", created_at=datetime.now(UTC), **row)
            session.add(message)
            session.flush()
            ids.append(message.id)
        session.commit()
    return "compacted", [{**turn, "id": ids[place]} for place, turn in _SENT]


@pytest.fixture
def prompts(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record the history that each turn gives the agent.

    Args:
        chat: The served chat.
        monkeypatch: Replaces the agent.

    Returns:
        One history for each turn.
    """
    seen: list[Any] = []

    async def turn(**kwargs: Any) -> Any:
        """Note the history, then answer.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The events of the chat's turn.
        """
        seen.append(kwargs["chat_history"])
        async for event in chat.turn(**kwargs):
            yield event

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    chat.gate.set()
    return seen


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("how", ["send", "edit"])
async def test_the_stored_history_equals_the_one_that_the_web_app_sends(
    chat: _RunningChat, compacted: tuple[str, list[dict[str, Any]]], prompts: list[Any], how: str
) -> None:
    """The model reads the same prompt, also for an edit, whose history ends before the edited message."""
    chat_id, sent = compacted
    with Session(chat.engine) as session:
        turns, summary = stored_window(session, chat_id)
    assert summary == "The old part."
    assert [{key: value for key, value in turn.items() if value != []} for turn in turns] == sent

    fields: dict[str, Any] = {"conversation_id": chat_id}
    if how == "edit":
        fields["edit_user_text"] = "and this"
        sent = sent[:2]
    with Session(chat.engine) as session:
        rows = [(m.id, m.role, m.content, m.tool_calls, m.router_metadata) for m in session.query(AgentMessageModel)]
    for history in ({"history": "stored"}, {"chat_history": sent, "compaction_summary": summary}):
        answer = _start(chat, text="now", **fields, **history)
        await answer.end()
        assert answer.status == 200, answer.text
        await _ended()
        # Both ways start from the same chat.
        with Session(chat.engine) as session:
            session.query(AgentMessageModel).delete()
            session.add_all(
                AgentMessageModel(id=i, conversation_id=chat_id, role=r, content=c, tool_calls=t, router_metadata=m)
                for i, r, c, t, m in rows
            )
            session.commit()
    stored, web = prompts
    assert stored == web
    assert "The old part." in json.dumps(stored)


@pytest.mark.usefixtures("store")
async def test_an_edit_of_the_compacted_message_keeps_its_summary(
    chat: _RunningChat, compacted: tuple[str, list[dict[str, Any]]], prompts: list[Any]
) -> None:
    """The summary covers only what came before the message, and the message itself is no history."""
    chat_id, _ = compacted
    edited = _start(chat, text="now", conversation_id=chat_id, history="stored", edit_user_text="see שלום")
    await edited.end()
    (history,) = prompts
    assert "The old part." in json.dumps(history)
    assert not {"now", "old", "old reply"} & {turn["content"] for turn in history}


@pytest.mark.parametrize(
    "fields",
    [
        {"chat_history": [{"role": "user", "content": "x"}]},
        {"chat_history": []},
        {"compaction_summary": "x"},
        {"persist": False},
        {"history": "other"},
    ],
)
async def test_the_stored_history_goes_with_no_other(chat: _RunningChat, fields: dict[str, Any]) -> None:
    """A request with two histories, or with a chat that is not saved, gets 422."""
    refused = _send(chat, {"history": "stored", **fields})
    await refused.end()
    assert (refused.status, chat.ran) == (422, [])


async def test_the_stored_history_of_another_users_chat_is_refused(chat: _RunningChat, prompts: list[Any]) -> None:
    """The agent does not run."""
    _fund_too(chat.engine)
    refused = _start_as_editor(chat, history="stored")
    await refused.end()
    assert (refused.status, prompts) == (403, [])


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("here", [False, True])
async def test_the_owner_stops_a_turn_with_only_its_id(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, here: bool
) -> None:
    """A second tab or a reload knows no steer key. The turn can run in another process."""
    client = _start(chat)
    await client.until("partial")
    assert _KEY not in client.text
    key = f"turn:{client.turn_id}"
    await chat.request("POST", _STOP, json={"steer_key": key}, name=_EDITOR)
    await asyncio.sleep(1.2)
    assert agent_mod._DETACHED_TASKS
    since = time.monotonic()
    with monkeypatch.context() as patch:
        if not here:
            patch.setattr(agent_mod, "stop_turn", _other_instance(agent_mod.stop_turn))
        assert (await chat.request("POST", _STOP, json={"steer_key": key})).status_code == 204
    await _ended()
    assert time.monotonic() - since < 2
    assert "event: done" not in await client.end()


@pytest.mark.usefixtures("store")
async def test_the_owner_stops_an_editors_turn_and_does_not_steer_it(chat: _RunningChat) -> None:
    """The turn uses the editor's wallet and rights, so only the editor puts text into it."""
    _share(chat.engine, chat.conversation_id)
    _fund_too(chat.engine)
    client = _start_as_editor(chat)
    await client.until("partial")
    detail = (await chat.request("GET", f"/agent/conversations/{chat.conversation_id}")).json()
    key = f"turn:{detail['turn_id']}"
    engine = chat.engine
    assert agent_mod._turn_key(engine, key, "alice@example.com") == (_EDITOR, _KEY)
    await chat.request("POST", "/optimizations/agent-steer", json={"steer_key": key, "text": "other"})
    assert get_steer_store().withdraw(_EDITOR, _KEY, None)[0] == []
    # The editor is not the owner of the chat, and has the key anyway.
    assert agent_mod._turn_key(engine, key, _EDITOR) == (_EDITOR, key)
    await chat.request("POST", _STOP, json={"steer_key": key})
    await _ended()
    assert chat.charged == [_EDITOR]


@pytest.mark.usefixtures("store")
async def test_a_client_that_joined_steers_the_turn(chat: _RunningChat) -> None:
    """Its text reaches the mailbox that the turn reads, and it can take the text back."""
    client = _start(chat)
    await client.until("partial")
    key = f"turn:{client.turn_id}"
    sent = await chat.request("POST", "/optimizations/agent-steer", json={"steer_key": key, "text": "faster"})
    assert sent.status_code == 200
    back = await chat.request("POST", "/optimizations/agent-steer/withdraw", json={"steer_key": key})
    assert back.json() == {"ids": [sent.json()["id"]], "delivered": []}
    await chat.request("POST", "/optimizations/agent-steer", json={"steer_key": key, "text": "faster"})
    assert get_steer_store().withdraw("alice@example.com", _KEY, None)[0] != []


@pytest.mark.usefixtures("store")
async def test_a_join_says_which_events_are_old_and_takes_the_id_in_the_url(chat: _RunningChat) -> None:
    """A browser may not send ``Last-Event-ID`` to the API, and an old event must not open a page again."""
    client = _start(chat)
    await client.until("partial")
    log_id, last, _ = client.events[-1]
    await _until(lambda: len(client.events) == last)
    joined = _follow(chat, client.turn_id)
    await joined.until("partial")
    assert joined.text.startswith(f'event: turn_replay\ndata: {{"last": {last}}}\n\nid: {log_id}:1\n')
    chat.gate.set()
    await joined.end()
    path = f"{_POST}/turns/{client.turn_id}/events"
    rest = await chat.request("GET", path, params={"last_event_id": f"{log_id}:{last}"})
    assert rest.text.startswith(f"id: {log_id}:{last + 1}\n")
    assert (await chat.request("GET", path, params={"last_event_id": "7"})).status_code == 422
