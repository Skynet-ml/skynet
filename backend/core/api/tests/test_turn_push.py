"""What a person gets on their devices when a chat waits for them or is done.

The agent, the charge, the Redis server and the outside of each channel are
fakes. The turn's stages, its log, the routes and the database are real.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Generator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import fakeredis
import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from ...async_tasks import closing_tasks
from ...config import app_env
from ...constants import WAKE_MARK
from ...notifications import apns, slack
from ...notifications import channels as channels_mod
from ...notifications import dispatch as dispatch_mod
from ...notifications.catalog import CHAT_EVENTS
from ...notifications.channels import Delivery, DeliveryState, NotificationChannel
from ...notifications.dispatch import notify_chat
from ...notifications.preferences import configure_notification_preferences
from ...notifications.tests.test_apns import _FakeApns, _phone, servers, signing_key
from ...service_gateway.agents.chat_stop import end_detached_turns
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    BillingCustomerModel,
    ChatShareGrantModel,
    NotificationModel,
    NotificationPreferenceModel,
    PushSubscriptionModel,
    SlackConnectionModel,
)
from ...storage.tests.test_remote_jobstore_postgres import migrate_test_db
from ..routers import generalist_agent as agent_mod
from ..routers import turn_events
from ..routers.turn_events import MemoryTurnLogs, TurnNotices
from .test_generalist_persistence import _errors, _RunningChat, running_chat
from .test_turn_events import (
    _KEY,
    _POST,
    _STOP,
    _BrokenRedis,
    _ended,
    _follow,
    _redis,
    _start,
    _Stream,
    _until,
    chat,
    store,
)

__all__ = ["chat", "running_chat", "servers", "signing_key", "store"]

TEST_DB_URL = app_env("APP_TEST_DB_URL")
_ALICE = "alice@example.com"
_EDITOR = "mallory@example.com"
_ALONE = 0.3
_CARD: dict[str, Any] = {"id": "call-1", "tool": "exec_command", "arguments": {}}
_ASKS = {"event": "pending_approval", "data": _CARD}
_ANSWERED = {"event": "approval_resolved", "data": {"id": "call-1", "tool": "exec_command", "approved": True}}
_DONE = {"event": "done", "data": {"assistant_message": "the answer", "model": "m"}}
_QUESTION = {"questions": [{"question": "Which one?", "options": [{"label": "A"}, {"label": "B"}]}]}
_ASK_USER = [
    {"event": "tool_start", "data": {"id": "ask-1", "tool": "ask_user", "reason": "", "arguments": {}}},
    {"event": "tool_end", "data": {"id": "ask-1", "tool": "ask_user", "status": "ok", "result": _QUESTION}},
]


class _Channel(NotificationChannel):
    """A channel that keeps what it gets, and can hang."""

    def __init__(self, name: str) -> None:
        """Start as a channel that answers.

        Args:
            name: Its catalog name.
        """
        self.name = name  # ty: ignore[invalid-attribute-access]
        self.sent: list[Delivery] = []
        self.answers = threading.Event()
        self.answers.set()

    def send(self, delivery: Delivery) -> DeliveryState:
        """Keep the delivery, and answer when the channel does.

        Args:
            delivery: The notification.

        Returns:
            ``sent``.
        """
        self.sent.append(delivery)
        self.answers.wait(10)
        return "sent"


@pytest.fixture
def pushed(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> Generator[_Channel]:
    """Let the chat store notifications, and send them to a fake Chrome after a short time alone.

    Args:
        chat: The served chat.
        monkeypatch: Sets the channels and the times.

    Yields:
        The Chrome channel.
    """
    chrome = _Channel("chrome")
    monkeypatch.setattr(channels_mod, "_REGISTRY", {"chrome": chrome})
    monkeypatch.setattr(turn_events, "_LOOK_SECONDS", 0.05)
    monkeypatch.setattr(turn_events, "_ALONE_SECONDS", _ALONE)
    configure_notification_preferences(chat.engine)
    yield chrome
    chrome.answers.set()
    configure_notification_preferences(None)


def _runs(monkeypatch: pytest.MonkeyPatch, *steps: Any) -> None:
    """Replace the agent of the next turns.

    Args:
        monkeypatch: Sets the agent.
        *steps: Its events, and the :class:`asyncio.Event` objects that it waits for.
    """

    async def turn(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Play the steps."""
        for step in steps:
            if isinstance(step, asyncio.Event):
                await step.wait()
            else:
                yield step

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)


def _items(chat: _RunningChat) -> list[tuple[str, bool]]:
    """Read the notifications of every user.

    Args:
        chat: The served chat.

    Returns:
        The event type of each one, and whether it is read, the oldest first.
    """
    with Session(chat.engine) as session:
        rows = session.scalars(select(NotificationModel).order_by(NotificationModel.created_at)).all()
        return [(row.event_type, row.read_at is not None) for row in rows]


def _connections(chat: _RunningChat) -> int:
    """Count the database connections that the app holds now.

    Args:
        chat: The served chat.

    Returns:
        The number.
    """
    pool = chat.engine.pool
    assert isinstance(pool, QueuePool)
    return pool.checkedout()


async def _settled() -> None:
    """Wait until every turn ended and told what it had to tell."""
    await _ended()
    async with asyncio.timeout(10):
        while tasks := set(closing_tasks):
            await asyncio.wait(tasks)


def _took_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every turn long enough for "An answer is ready".

    Args:
        monkeypatch: Sets the limit.
    """
    monkeypatch.setattr(turn_events, "ANSWER_READY_SECONDS", 0.0)


async def test_a_followed_turn_sends_nothing_until_its_last_follower_leaves(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The follower uses another app copy. An approval that was followed when it was asked is told after they leave."""
    server = fakeredis.FakeServer()
    turn_copy, other_copy = _redis(server), _redis(server)
    monkeypatch.setattr(turn_events, "_store", turn_copy)
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    monkeypatch.setattr(turn_events, "_store", other_copy)
    other = _follow(chat, client.turn_id)
    await other.until("pending_approval")
    monkeypatch.setattr(turn_events, "_store", turn_copy)
    await client.leave()
    await asyncio.sleep(3 * _ALONE)
    assert _items(chat) == []
    await other.leave()
    await _until(lambda: _items(chat) == [("approval_needed", False)])
    answer.set()
    await _settled()
    assert _items(chat) == [("approval_needed", True)]
    assert len(pushed.sent) == 1


@pytest.mark.usefixtures("store")
async def test_an_open_chat_in_a_window_without_the_focus_tells_its_owner(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client follows the turn all the time. Nothing comes while the window has the focus."""
    away = [False]
    monkeypatch.setattr(turn_events, "is_away", lambda _user: away[0])
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    await asyncio.sleep(3 * _ALONE)
    assert _items(chat) == []
    away[0] = True
    await _until(lambda: _items(chat) == [("approval_needed", False)])
    answer.set()
    await client.until("done")
    await client.leave()
    await _settled()
    assert _items(chat) == [("approval_needed", True)]


@pytest.mark.usefixtures("store")
async def test_an_answer_waits_for_the_subagents_that_still_run(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn with their results tells the answer, also when that turn is short."""
    _took_a_minute(monkeypatch)
    comes = [True]
    monkeypatch.setattr(turn_events, "_HELD_ANSWERS", set())
    monkeypatch.setattr(turn_events, "_results_come", lambda *_: comes[0])
    leaves = asyncio.Event()
    _runs(monkeypatch, {"event": "message_patch", "data": {"chunk": "a"}}, leaves, _DONE)
    client = _start(chat)
    await client.until("message_patch")
    await client.leave()
    leaves.set()
    await _until(lambda: bool(turn_events._HELD_ANSWERS))
    await _settled()
    assert _items(chat) == []
    monkeypatch.setattr(turn_events, "ANSWER_READY_SECONDS", 60)
    comes[0] = False
    leaves.clear()
    later = _start(chat)
    await later.until("message_patch")
    await later.leave()
    leaves.set()
    await _until(lambda: _items(chat) == [("answer_ready", False)])
    assert not turn_events._HELD_ANSWERS


@pytest.mark.parametrize("shared", [True, False])
async def test_a_client_that_joins_again_soon_gets_no_notification(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch, shared: bool
) -> None:
    """A lost connection shorter than the wait is no absence, also when the turn ends in that time."""
    server = fakeredis.FakeServer()
    turn_copy = _redis(server) if shared else MemoryTurnLogs()
    monkeypatch.setattr(turn_events, "_store", turn_copy)

    async def rejoin(last: str | None = None) -> _Stream:
        """Follow the turn from another app copy: fakeredis mixes up the answers of a client whose read was cancelled."""
        with monkeypatch.context() as patch:
            patch.setattr(turn_events, "_store", _redis(server) if shared else turn_copy)
            stream = _follow(chat, client.turn_id, last)
            await stream.until("event: ")
            return stream

    _took_a_minute(monkeypatch)
    monkeypatch.setattr(turn_events, "_ALONE_SECONDS", 1.5)
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    await client.leave()
    await asyncio.sleep(0.3)
    again = await rejoin()
    await again.until("pending_approval")
    await asyncio.sleep(1.5)
    await again.leave()
    answer.set()
    await _ended()
    late = await rejoin(f"{client.events[-1][0]}:{client.events[-1][1]}")
    await late.end()
    await _settled()
    assert _items(chat) == []
    assert pushed.sent == []


@pytest.mark.usefixtures("store")
async def test_a_turn_with_no_listener_sends_one_notification_for_each_call(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the call is asked twice, and each item is read once its own call has an answer."""
    second = {"event": "pending_approval", "data": {**_CARD, "id": "call-2"}}
    expired = {"event": "approval_resolved", "data": {"id": "call-2", "approved": False, "expired": True}}
    first_answer, second_answer = asyncio.Event(), asyncio.Event()
    _runs(monkeypatch, _ASKS, _ASKS, second, first_answer, _ANSWERED, second_answer, expired, _DONE)
    client = _start(chat)
    await client.until("call-2")
    await client.leave()
    await _until(lambda: len(pushed.sent) == 2)
    await asyncio.sleep(2 * _ALONE)
    assert _items(chat) == [("approval_needed", False)] * 2
    first_answer.set()
    await _until(lambda: _items(chat) == [("approval_needed", True), ("approval_needed", False)])
    second_answer.set()
    await _settled()
    assert _items(chat) == [("approval_needed", True)] * 2
    assert len(pushed.sent) == 2
    assert {delivery.link for delivery in pushed.sent} == {f"/chat?chat={chat.conversation_id}"}


async def test_two_app_copies_and_a_restart_send_one_notification_for_one_call(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database keeps the one row, so nothing depends on the memory of a process."""
    monkeypatch.setattr(turn_events, "_store", MemoryTurnLogs())
    for _restart in range(2):
        copies = [TurnNotices("1", chat.conversation_id, _ALICE) for _ in range(2)]
        for copy in copies:
            copy.waits("approval_needed", "call-1")
        await asyncio.sleep(3 * _ALONE)
        assert len(pushed.sent) == 1
        for copy in copies:
            copy.end(stopped=False)
        await _settled()
    assert _items(chat) == [("approval_needed", True)]


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("end", ["stop", "server", "error", "delete"])
async def test_a_call_that_the_end_of_the_turn_closes_is_read(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """No such end sends "An answer is ready"."""
    _took_a_minute(monkeypatch)
    go_on = asyncio.Event()
    _runs(monkeypatch, _ASKS, go_on, {"event": "error", "data": {"error": "SECRET"}})
    client = _start(chat)
    await client.until("pending_approval")
    await client.leave()
    await _until(lambda: _items(chat) == [("approval_needed", False)])
    if end == "stop":
        assert (await chat.request("POST", _STOP, json={"steer_key": _KEY})).status_code == 204
    elif end == "server":
        end_detached_turns()
    elif end == "delete":
        assert (await chat.delete("single")).is_success
    else:
        go_on.set()
    await _settled()
    assert _items(chat) == [("approval_needed", True)]
    assert len(pushed.sent) == 1


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("long", [True, False])
async def test_only_a_long_turn_that_nobody_follows_says_that_its_answer_is_ready(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch, long: bool
) -> None:
    """It says it once."""
    assert turn_events.ANSWER_READY_SECONDS == 60
    if long:
        _took_a_minute(monkeypatch)
    client = _start(chat)
    await client.until("partial")
    await client.leave()
    chat.gate.set()
    await _settled()
    assert _items(chat) == ([("answer_ready", False)] if long else [])
    assert len(pushed.sent) == int(long)


@pytest.mark.usefixtures("store")
async def test_who_follows_the_turn_at_its_end_gets_no_answer_ready(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also with a question at its end."""
    _took_a_minute(monkeypatch)
    chat.gate.set()
    await _start(chat).end()
    _runs(monkeypatch, *_ASK_USER, _DONE)
    await _start(chat).end()
    await asyncio.sleep(2 * _ALONE)
    await _settled()
    assert _items(chat) == []


@pytest.mark.usefixtures("store")
async def test_a_reply_that_ends_on_a_question_says_so_until_the_person_answers(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A short turn too. The next message in the chat, from any device, is the answer."""
    go_on = asyncio.Event()
    _runs(monkeypatch, *_ASK_USER, go_on, _DONE)
    client = _start(chat)
    await client.until("tool_end")
    await client.leave()
    go_on.set()
    await _settled()
    assert _items(chat) == [("question", False)]
    await _start(chat, text="A", detach=False).end()
    assert _items(chat) == [("question", True)]


@pytest.mark.usefixtures("store")
async def test_a_message_within_the_wait_leaves_nothing_to_tell(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person read the reply on a device that did not follow the turn, and wrote before the notification."""
    monkeypatch.setattr(turn_events, "_ALONE_SECONDS", 1.5)
    go_on = asyncio.Event()
    _runs(monkeypatch, *_ASK_USER, go_on, _DONE)
    client = _start(chat)
    await client.until("tool_end")
    await client.leave()
    go_on.set()
    await _ended()
    _runs(monkeypatch, _DONE)
    await _start(chat, text="A", detach=False).end()
    await _settled()
    assert _items(chat) == []
    assert pushed.sent == []


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize(
    ("row", "late"),
    [
        ({"author": _ALICE}, True),
        ({"author": _ALICE, "steer": True}, True),
        ({"author": _EDITOR}, False),
        ({"author": _ALICE, "scheduled": {"id": "s", "title": "t"}}, False),
        ({"author": _ALICE, "content": WAKE_MARK}, False),
    ],
)
async def test_only_the_persons_own_newer_message_makes_it_late(
    chat: _RunningChat, pushed: _Channel, row: dict[str, Any], late: bool
) -> None:
    """Another writer, a schedule or Skynet itself says nothing about what this person saw."""
    with Session(chat.engine) as session:
        reply = AgentMessageModel(conversation_id=chat.conversation_id, role="assistant", content="answer")
        session.add(reply)
        session.commit()
        reply_id = reply.id
    fields: dict[str, Any] = {"content": "next", **row}
    agent_mod._persist_user_turn(chat.app.state.job_store, chat.conversation_id, fields.pop("content"), **fields)
    turn_events._send_notice(_ALICE, "answer_ready", chat.conversation_id, str(reply_id), reply_id, lambda: True)
    assert _items(chat) == ([] if late else [("answer_ready", False)])


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("end", ["answered", "ended"])
async def test_an_approval_that_ends_around_the_insert_stays_not_unread(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch, before: bool, end: str
) -> None:
    """It ends just before the row is stored, and then none is, or just after it, and then the row is read."""
    notices = TurnNotices("1", chat.conversation_id, _ALICE)
    loop = asyncio.get_running_loop()
    send = dispatch_mod._notify

    def close() -> None:
        """End the call on the turn's loop, as the stream does, and wait for it."""
        step = partial(notices.answered, "call-1") if end == "answered" else partial(notices.end, False)
        closed = threading.Event()
        loop.call_soon_threadsafe(lambda: (step(), closed.set()))
        assert closed.wait(5)

    def around(*args: Any) -> str | None:
        """End the call before or after the insert."""
        if before:
            close()
        made = send(*args)
        if not before:
            close()
        return made

    monkeypatch.setattr(dispatch_mod, "_notify", around)
    notices.waits("approval_needed", "call-1")
    if before:
        await asyncio.sleep(3 * _ALONE)
    else:
        await _until(lambda: _items(chat) == [("approval_needed", True)])
    notices.end(stopped=False)
    await _settled()
    assert _items(chat) == ([] if before else [("approval_needed", True)])
    assert len(pushed.sent) == int(not before)


@pytest.mark.usefixtures("store")
async def test_a_stop_after_the_answer_was_told_marks_it_as_read(chat: _RunningChat, pushed: _Channel) -> None:
    """The stream can go on for some seconds after the reply, and Stop still ends it."""
    notices = TurnNotices("1", chat.conversation_id, _ALICE)
    notices.finished(10**6, "ask-1")
    await _until(lambda: _items(chat) == [("question", False)])
    notices.end(stopped=True)
    await _settled()
    assert _items(chat) == [("question", True)]


@pytest.mark.skipif(not (TEST_DB_URL or "").startswith("postgresql"), reason="APP_TEST_DB_URL is no PostgreSQL URL")
@pytest.mark.parametrize("message_first", [True, False])
def test_a_message_and_a_notification_at_the_same_time_on_postgres(message_first: bool) -> None:
    """The chat's row lock puts them in an order, so no unread item stays in either one."""
    migrate_test_db(TEST_DB_URL or "")
    engine = create_engine(TEST_DB_URL or "")
    user, chat_id = f"{uuid4()}@example.com", str(uuid4())
    store = SimpleNamespace(engine=engine)
    holding, go_on = threading.Event(), threading.Event()

    def waits() -> bool:
        """Hold the notification's transaction, which has the lock now."""
        if not message_first:
            holding.set()
            assert go_on.wait(10)
        return True

    def write() -> None:
        """Store the person's message as a turn's start does, then mark the chat's items."""
        with Session(engine) as session:
            agent_mod._ensure_conversation(store, chat_id, user, "next", session=session)
            agent_mod._persist_user_turn(store, chat_id, "next", author=user, session=session)
            if message_first:
                holding.set()
                assert go_on.wait(10)
            session.commit()
        turn_events.read_chat_notices(user, chat_id)

    configure_notification_preferences(engine)
    try:
        with Session(engine) as session:
            session.add(AgentConversationModel(id=chat_id, username=user, title="t"))
            session.flush()
            reply = AgentMessageModel(conversation_id=chat_id, role="assistant", content="answer")
            session.add(reply)
            session.commit()
            reply_id = reply.id
        notify = partial(turn_events._send_notice, user, "answer_ready", chat_id, str(reply_id), reply_id, waits)
        first, second = (write, notify) if message_first else (notify, write)
        with ThreadPoolExecutor(2) as threads:
            one = threads.submit(first)
            assert holding.wait(10)
            other = threads.submit(second)
            time.sleep(0.3)
            assert not other.done()
            go_on.set()
            one.result(10)
            other.result(10)
        with Session(engine) as session:
            rows = session.scalars(select(NotificationModel).where(NotificationModel.username == user)).all()
            assert [row.read_at is not None for row in rows] == ([] if message_first else [True])
    finally:
        go_on.set()
        configure_notification_preferences(None)
        with Session(engine) as session:
            session.execute(delete(NotificationModel).where(NotificationModel.username == user))
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == chat_id))
            session.commit()
        engine.dispose()


@pytest.mark.usefixtures("store")
async def test_a_server_that_stops_does_not_wait_to_tell_of_a_ready_answer(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reply is stored, so the notification goes out before the process ends."""
    _took_a_minute(monkeypatch)
    monkeypatch.setattr(turn_events, "_ALONE_SECONDS", 600)
    client = _start(chat)
    await client.until("partial")
    await client.leave()
    chat.gate.set()
    await _ended()
    assert _items(chat) == []
    end_detached_turns()
    await _settled()
    assert _items(chat) == [("answer_ready", False)]


@pytest.mark.usefixtures("store")
async def test_a_turn_without_a_log_sends_nothing(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its client is there, or Skynet started it and nobody waits for it."""
    _took_a_minute(monkeypatch)
    _runs(monkeypatch, _ASKS, _ANSWERED, *_ASK_USER, _DONE)
    await _start(chat, detach=False).end()
    await _settled()
    assert _items(chat) == []


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("stays", [True, False])
async def test_the_person_whose_turn_it_is_gets_the_notification(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch, stays: bool
) -> None:
    """An editor's turn tells the editor, and not the owner. The editor's own request counts while it stays open."""
    with Session(chat.engine) as session:
        session.add(
            ChatShareGrantModel(
                conversation_id=chat.conversation_id, grantee_username=_EDITOR, role="editor", created_by=_ALICE
            )
        )
        session.add(
            BillingCustomerModel(
                username=_EDITOR, stripe_customer_id="cus_editor", balance_cents=10_000, grant_remaining=0
            )
        )
        session.commit()
    _took_a_minute(monkeypatch)
    body = {"user_message": "slow", "conversation_id": chat.conversation_id, "steer_key": _KEY, "detach": True}
    client = _Stream(chat.app, "POST", _POST, name=_EDITOR, json=body)
    await client.until("partial")
    assert "turn_id" not in client.text
    if not stays:
        await client.leave()
    chat.gate.set()
    await client.task if stays else await _ended()
    await _settled()
    with Session(chat.engine) as session:
        assert session.scalars(select(NotificationModel.username)).all() == ([] if stays else [_EDITOR])


async def test_a_redis_that_does_not_answer_counts_as_nobody(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A needless notification costs less than an approval that nobody hears of."""
    broken = _BrokenRedis(fakeredis.FakeAsyncRedis(decode_responses=True))
    monkeypatch.setattr(turn_events, "_store", broken)
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    broken.fails = "refuses"
    await _until(lambda: _items(chat) == [("approval_needed", False)])
    answer.set()
    await client.end()
    await _settled()
    assert _items(chat) == [("approval_needed", True)]


@pytest.mark.usefixtures("store")
async def test_a_dead_channel_does_not_delay_the_turn(
    chat: _RunningChat, pushed: _Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next events, the reply and the charge come while the channel hangs, and the app holds no connection."""
    pushed.answers.clear()
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    await client.leave()
    await _until(lambda: len(pushed.sent) == 1)
    assert _connections(chat) == 0
    back = _follow(chat, client.turn_id)
    await back.until("pending_approval")
    since = time.monotonic()
    answer.set()
    await back.until("event: done")
    await back.end()
    await _ended()
    assert time.monotonic() - since < 2
    assert not pushed.answers.is_set()
    pushed.answers.set()
    await _settled()
    assert _items(chat) == [("approval_needed", True)]


@pytest.mark.parametrize("new_chat", [True, False])
async def test_no_channel_gets_any_part_of_the_chat(
    chat: _RunningChat,
    pushed: _Channel,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    new_chat: bool,
) -> None:
    """Email, Chrome and Slack send the fixed text, also when the prompt is the first message and becomes the title."""
    caplog.set_level(logging.DEBUG, logger="core")
    monkeypatch.setattr(turn_events, "_store", MemoryTurnLogs())
    _took_a_minute(monkeypatch)
    out: list[str] = []

    def push(**kwargs: Any) -> None:
        """Keep a web push, which holds no database connection while it waits."""
        assert _connections(chat) == 0
        out.append(kwargs["data"])

    def post(request: httpx.Request) -> httpx.Response:
        """Keep a Slack call, as :func:`push` does."""
        assert _connections(chat) == 0
        out.append(json.dumps(json.loads(request.content), ensure_ascii=False))
        return httpx.Response(200, json={"ok": True, "channel": {"id": "D1"}})

    def mail(_to: str, *parts: str, text_body: str) -> bool:
        """Keep an email."""
        out.append("".join((*parts, text_body)))
        return True

    channels = (channels_mod.EmailChannel(), channels_mod.ChromeChannel(), channels_mod.SlackChannel())
    monkeypatch.setattr(channels_mod, "_REGISTRY", {channel.name: channel for channel in channels})
    monkeypatch.setattr(channels_mod, "webpush", push)
    monkeypatch.setattr(channels_mod, "send_mail", mail)
    monkeypatch.setattr(channels_mod, "resolve_email", lambda _username: _ALICE)
    monkeypatch.setattr(slack, "_TRANSPORT", httpx.MockTransport(post))
    for name, value in {
        "vapid_public_key": "public",
        "vapid_private_key": SecretStr("private"),
        "slack_client_id": "1.2",
        "slack_client_secret": SecretStr("shh"),
        "byok_vault_key": SecretStr(Fernet.generate_key().decode()),
    }.items():
        monkeypatch.setattr(channels_mod.settings, name, value)
    with Session(chat.engine) as session:
        session.add(PushSubscriptionModel(username=_ALICE, endpoint="https://push.example/a", p256dh="k", auth="a"))
        session.add(
            SlackConnectionModel(
                username=_ALICE,
                team_id="T1",
                team_name="Team",
                bot_user_id="B1",
                slack_user_id="U1",
                bot_token_encrypted=slack.encrypt_token("token"),
            )
        )
        # The iPhone has tests of its own below.
        cells = {"email": True, "chrome": True, "slack": True, "ios": False}
        session.add(
            NotificationPreferenceModel(username=_ALICE, channel_grid=dict.fromkeys(CHAT_EVENTS, cells), hold_minutes=0)
        )
        session.commit()
    secret = "ghp_SECRETtoken"
    call = {**_CARD, "arguments": {"command": f"echo {secret}"}}
    answer = asyncio.Event()
    said = [
        {"event": "message_patch", "data": {"chunk": secret}},
        {"event": "done", "data": {"assistant_message": secret, "model": "m"}},
    ]
    _runs(monkeypatch, {"event": "pending_approval", "data": call}, answer, _ANSWERED, *said)
    body: dict[str, Any] = {"conversation_id": None} if new_chat else {}
    client = _start(chat, text=f"{secret} is my key", **body)
    await client.until("pending_approval")
    await client.leave()
    # Email and Chrome, and Slack in two calls: it opens the direct message first.
    await _until(lambda: len(out) >= 4)
    answer.set()
    await _settled()
    _runs(monkeypatch, *_ASK_USER, *said)
    asking = _start(chat, text=secret, **body)
    await asking.until("conversation_meta")
    await asking.leave()
    await _settled()
    assert {event for event, _ in _items(chat)} == CHAT_EVENTS
    assert len(out) == 3 * 3 + 1
    with Session(chat.engine) as session:
        rows = session.scalars(select(NotificationModel)).all()
        assert all((row.title, row.facts, row.username) == ("", {}, _ALICE) for row in rows)
        out += [repr((row.link, row.dedupe_key, row.deliveries)) for row in rows]
        assert all(set(row.deliveries) == {"email", "chrome", "slack"} for row in rows)
        assert all(state["state"] == "sent" for row in rows for state in row.deliveries.values())
    # The log lines of the notifications, not those of the fake agent's turn.
    out += [record.getMessage() for record in caplog.records]
    assert "SECRET" not in "".join(out)
    assert "the answer" not in "".join(out)
    assert _errors(caplog) == []


@pytest.fixture
def phone(
    chat: _RunningChat,
    pushed: _Channel,
    servers: dict[str, _FakeApns],
    signing_key: object,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[_FakeApns]:
    """Give Alice an iPhone in German, behind the real sender and a fake Apple.

    Args:
        chat: The served chat.
        pushed: The notifications of the chat.
        servers: The fake Apple hosts.
        signing_key: The APNs key.
        monkeypatch: Adds the channel.

    Yields:
        The fake Apple.
    """
    monkeypatch.setattr(channels_mod, "_REGISTRY", {"chrome": pushed, "ios": channels_mod.IosChannel()})
    _phone(chat.engine, user=_ALICE, locale="de-DE")
    yield servers["production"]
    apns._queue.join()


@pytest.mark.usefixtures("store")
async def test_the_iphone_gets_one_fixed_push_for_each_thing_that_a_chat_tells(
    chat: _RunningChat, phone: _FakeApns, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the phone's language, with the chat's path and thread, and nothing of the prompt that becomes the title."""
    secret = "ghp_SECRETtoken"
    answer = asyncio.Event()
    card = {"event": "pending_approval", "data": {**_CARD, "arguments": {"command": secret}}}
    done = {"event": "done", "data": {"assistant_message": secret, "model": "m"}}
    _runs(monkeypatch, card, card, answer, _ANSWERED, *_ASK_USER, done)
    client = _start(chat, text=f"{secret} is my key", conversation_id=None)
    await client.until("pending_approval")
    chat_id = json.loads(client.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    await client.leave()
    await _until(lambda: len(phone.requests) == 1)
    await asyncio.sleep(2 * _ALONE)
    answer.set()
    await _settled()
    await _until(lambda: len(phone.requests) == 2)
    texts = [("Genehmigung nötig", "Ein Chat braucht Ihre Genehmigung"), ("Frage", "Ein Chat hat eine Frage an Sie")]
    assert [json.loads(request.body) for request in phone.requests] == [
        {
            "aps": {"alert": {"title": title, "body": body}, "badge": 1, "thread-id": chat_id},
            "path": f"/chat?chat={chat_id}",
        }
        for title, body in texts
    ]
    assert "SECRET" not in "".join(f"{request.headers}{request.body}" for request in phone.requests)


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("why", ["followed", "off"])
async def test_the_iphone_gets_nothing_from_a_followed_turn_or_with_the_switch_off(
    chat: _RunningChat, phone: _FakeApns, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """A saved opt-out stops only the phone."""
    if why == "off":
        with Session(chat.engine) as session:
            grid = {"approval_needed": {"ios": False}}
            session.add(NotificationPreferenceModel(username=_ALICE, channel_grid=grid))
            session.commit()
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    if why == "off":
        await client.leave()
        await _until(lambda: _items(chat) == [("approval_needed", False)])
    await asyncio.sleep(2 * _ALONE)
    answer.set()
    await (_settled() if why == "off" else client.end())
    await _settled()
    apns._queue.join()
    assert phone.requests == []
    assert len(_items(chat)) == int(why == "off")


@pytest.mark.usefixtures("store")
async def test_a_dead_apple_service_does_not_delay_the_turn(
    chat: _RunningChat, phone: _FakeApns, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn ends, and its item is read, while the request to Apple still hangs."""
    monkeypatch.setattr(apns, "REQUEST_TIMEOUT_SECONDS", 4)
    phone.script = ["hang"]
    answer = asyncio.Event()
    _runs(monkeypatch, _ASKS, answer, _ANSWERED, _DONE)
    client = _start(chat)
    await client.until("pending_approval")
    await client.leave()
    await _until(lambda: len(phone.requests) == 1)
    since = time.monotonic()
    answer.set()
    await _settled()
    assert time.monotonic() - since < 2
    assert _items(chat) == [("approval_needed", True)]
    assert apns._queue.unfinished_tasks == 1


def test_a_deleted_chat_sends_nothing(chat: _RunningChat, pushed: _Channel) -> None:
    """Another API process deleted it, so only the database knows."""
    turn_events._send_notice(_ALICE, "answer_ready", "gone", "1", 10**6, lambda: True)
    assert pushed.sent == []
    turn_events._send_notice(_ALICE, "answer_ready", chat.conversation_id, "1", 10**6, lambda: True)
    assert len(pushed.sent) == 1


def test_a_long_call_id_fits_its_column(chat: _RunningChat, pushed: _Channel) -> None:
    """PostgreSQL refuses a longer value, and the notification would be lost."""
    assert notify_chat(_ALICE, "question", chat.conversation_id, "call|" + "x" * 400) is not None
    with Session(chat.engine) as session:
        key = session.scalar(select(NotificationModel.dedupe_key))
    assert key is not None
    assert len(key) == 160
