"""A chat turn that runs without its client, and the route with which any client follows it.

The agent, the charge and the Redis server are fakes. The rest is the real
path: the routes, the turn's stages, the logs and the database.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import sys
import time
from collections.abc import AsyncIterator, Callable, Generator
from datetime import UTC, datetime
from typing import Any, cast

import anyio
import fakeredis
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...config import settings
from ...service_gateway.agents import generalist
from ...service_gateway.agents.chat_stop import (
    TurnEnd,
    allow_detached_turns,
    end_detached_turns,
    lose_turns,
    stoppable_turn,
)
from ...service_gateway.agents.subagents import SubagentCatalog, SubagentPickError
from ...storage.models import AgentConversationModel, AgentMessageModel, BillingCustomerModel, ChatShareGrantModel
from ..routers import _helpers as helpers_mod
from ..routers import generalist_agent as agent_mod
from ..routers import turn_events
from ..routers.agent_history import TURN_RUNS_KEY
from ..routers.turn_events import (
    TURN_END,
    Entry,
    MemoryTurnLogs,
    RedisTurnLogs,
    TurnLog,
    create_turn_events_router,
    follower_count,
)
from .test_generalist_persistence import _errors, _RunningChat, _session_token, running_chat

__all__ = ["running_chat"]

_POST = "/optimizations/generalist-agent"
_STOP = f"{_POST}/stop"
_KEY = "key-1"


class _Stream:
    """One client's request. The test reads the response while it runs, and can leave."""

    def __init__(self, app: Any, method: str, path: str, *, spec: str = "2.3", **options: Any) -> None:
        """Send the request.

        Args:
            app: The app.
            method: The HTTP method.
            path: The route.
            spec: The server's ASGI version. From 2.4 on, a closed connection shows only as a failed send.
            **options: ``name`` of the user, ``last`` event id, and the ``json`` body.
        """
        self.status = 0
        self.text = ""
        self._news = asyncio.Condition()
        self._left = asyncio.Event()
        self._body = json.dumps(options.get("json") or {}).encode()
        self._sent = False
        token = _session_token(options.get("name", "alice@example.com"))
        headers = [(b"content-type", b"application/json"), (b"authorization", f"Bearer {token}".encode())]
        if options.get("last") is not None:
            headers.append((b"last-event-id", options["last"].encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": spec},
            "http_version": "1.1",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("client", 1),
            "headers": headers,
        }
        self.task = asyncio.create_task(app(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        """Give the request, and then the end of the connection.

        Returns:
            The next ASGI message.
        """
        if not self._sent:
            self._sent = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._left.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Any) -> None:
        """Take a part of the response, or fail when the client left.

        Args:
            message: The ASGI message.
        """
        if self._left.is_set():
            raise OSError("the connection is closed")
        async with self._news:
            self.status = message.get("status", self.status)
            self.text += message.get("body", b"").decode()
            self._news.notify_all()

    async def until(self, text: str) -> None:
        """Wait until the response holds a text.

        Args:
            text: The text.
        """
        async with asyncio.timeout(5), self._news:
            await self._news.wait_for(lambda: text in self.text or self.task.done())
        assert text in self.text

    async def leave(self) -> None:
        """Close the connection, and wait until the server has let the request go."""
        self._left.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(self.task), 5)

    async def end(self) -> str:
        """Wait for the whole response.

        Returns:
            The text of the response.
        """
        await asyncio.wait_for(asyncio.shield(self.task), 10)
        return self.text

    @property
    def events(self) -> list[tuple[str, int, str]]:
        """The events as ``(log_id, n, the event's text)``.

        Returns:
            One entry for each event with an id, in order.
        """
        found = []
        for block in self.text.split("\n\n"):
            if block.startswith("id: "):
                head, _, rest = block.partition("\n")
                log_id, _, n = head.removeprefix("id: ").partition(":")
                found.append((log_id, int(n), rest))
        return found

    @property
    def turn_id(self) -> str:
        """The turn's id from ``conversation_meta``.

        Returns:
            The id.
        """
        meta = next(text for _, _, text in self.events if text.startswith("event: conversation_meta"))
        return json.loads(meta.partition("data: ")[2])["turn_id"]


def _redis(server: fakeredis.FakeServer) -> RedisTurnLogs:
    """Give one API process its own client of a Redis server.

    Args:
        server: The Redis server.

    Returns:
        A store with that client.
    """
    return RedisTurnLogs(fakeredis.FakeAsyncRedis(server=server, decode_responses=True))


@pytest.fixture(params=["memory", "redis"])
def store(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Give the server process a store of each kind.

    Args:
        request: Names the kind of store.
        monkeypatch: Sets the store of the process.

    Returns:
        The store.
    """
    made = MemoryTurnLogs() if request.param == "memory" else _redis(fakeredis.FakeServer())
    monkeypatch.setattr(turn_events, "_store", made)
    return made


@pytest.fixture
def chat(running_chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> Generator[_RunningChat]:
    """Serve the chat with the route that follows a turn, as the hosted server does.

    Args:
        running_chat: The chat without the route.
        monkeypatch: Sets the engine, the wait of a read and the usage of a turn.

    Yields:
        The chat.
    """
    running_chat.app.include_router(create_turn_events_router(job_store=agent_store(running_chat)))
    monkeypatch.setattr(agent_mod.get_pi_subagent_stops(), "_engine", running_chat.engine)
    monkeypatch.setattr(turn_events, "_READ_SECONDS", 0.2)
    # Another test of this process can stop a server.
    allow_detached_turns()
    stats = dict.fromkeys(helpers_mod._USAGE_KEYS, 1)
    monkeypatch.setattr(helpers_mod, "_turn_stats", lambda *_args: dict(stats))
    yield running_chat
    allow_detached_turns()


def agent_store(chat: _RunningChat) -> Any:
    """Return the job store of the chat's app.

    Args:
        chat: The served chat.

    Returns:
        The store.
    """
    return chat.app.state.job_store


def _start(chat: _RunningChat, *, text: str = "slow", detach: bool = True, spec: str = "2.3", **body: Any) -> _Stream:
    """Send a message whose turn waits for the chat's gate.

    Args:
        chat: The served chat.
        text: The message.
        detach: Whether the turn goes on without its client.
        spec: The server's ASGI version.
        **body: Other fields of the request; one can replace a default.

    Returns:
        The request that follows the turn.
    """
    request = {"user_message": text, "conversation_id": chat.conversation_id, "steer_key": _KEY, "detach": detach}
    return _Stream(chat.app, "POST", _POST, spec=spec, json={**request, **body})


def _follow(chat: _RunningChat, turn: str, last: str | None = None, **options: Any) -> _Stream:
    """Follow a turn.

    Args:
        chat: The served chat.
        turn: The turn's id.
        last: The last event that the client has.
        **options: ``name`` of the user.

    Returns:
        The request.
    """
    return _Stream(chat.app, "GET", f"{_POST}/turns/{turn}/events", last=last, **options)


async def _ended() -> None:
    """Wait until no detached turn runs in this process."""
    async with asyncio.timeout(10):
        while tasks := set(agent_mod._DETACHED_TASKS):
            await asyncio.wait(tasks)


async def _until(holds: Callable[[], bool]) -> None:
    """Wait until a condition holds.

    Args:
        holds: Tells whether it holds.
    """
    async with asyncio.timeout(5):
        while True:
            if holds():
                return
            await asyncio.sleep(0.01)


def _last_reply(chat: _RunningChat) -> tuple[int, str]:
    """Return how many replies to the slow message are stored, and the text of the last one.

    Args:
        chat: The served chat.

    Returns:
        The number and the text; an empty text when there is no reply.
    """
    replies = chat.stored()[1][3:]
    return len(replies), replies[-1] if replies else ""


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("new_chat", [False, True])
async def test_a_turn_goes_on_when_its_client_leaves(
    chat: _RunningChat, caplog: pytest.LogCaptureFixture, spec: str, new_chat: bool
) -> None:
    """It ends with ``done``, and its reply is saved once and charged once."""
    known = chat.conversation_id
    client = _start(chat, spec=spec, conversation_id=None if new_chat else known)
    await client.until("partial")
    if spec == "2.3":
        await client.leave()
        assert client.task.done()
    else:
        # This server sees the closed connection only with the next event.
        client._left.set()
    assert len(agent_mod._DETACHED_TASKS) == 1
    chat.gate.set()
    await _ended()
    # Collects the request's error, which the next test would find in its log.
    await client.leave()
    assert _last_reply(chat) == (1, "re: slow")
    assert chat.charged == ["alice@example.com"]
    rejoined = _follow(chat, client.turn_id)
    text = await rejoined.end()
    assert text.count("event: done") == 1
    assert rejoined.events[-1][2] == TURN_END.strip()
    assert [n for _, n, _ in rejoined.events] == list(range(1, len(rejoined.events) + 1))
    assert _errors(caplog) == []


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize(("local", "detach"), [(False, False), (True, True), (True, False)])
async def test_a_turn_without_a_log_ends_with_its_client(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, local: bool, detach: bool
) -> None:
    """Without ``detach``, and in the desktop app, a disconnect cancels the turn and the stream has no new field."""
    monkeypatch.setattr(agent_mod.settings, "local_mode", local)
    if local:
        monkeypatch.setattr(
            agent_mod, "route_local_byok_model", lambda *_args, **_kwargs: agent_mod.ModelConfig(name="openai/gpt-test")
        )
    client = _start(chat, detach=detach)
    await client.until("partial")
    await client.leave()
    assert _last_reply(chat) == (1, "partial")
    assert chat.charged == ["alice@example.com"]
    assert "id: " not in client.text.replace('_id": ', "")
    assert "turn_id" not in client.text
    assert "turn_end" not in client.text
    assert not agent_mod._DETACHED_TASKS


@pytest.mark.usefixtures("store")
async def test_the_client_that_stays_gets_the_same_events_with_ids(chat: _RunningChat) -> None:
    """Only the ids, ``turn_id`` and ``turn_end`` differ from a turn without ``detach``."""
    chat.gate.set()
    plain = await _start(chat, detach=False).end()
    client = _start(chat, text="slow")
    await client.end()
    names = [text.partition("\n")[0] for _, _, text in client.events]
    assert names == [line for line in plain.split("\n") if line.startswith("event: ")] + ["event: turn_end"]
    assert len({log_id for log_id, _, _ in client.events}) == 1


@pytest.mark.usefixtures("store")
async def test_a_rejoin_at_any_event_has_no_gap_and_no_repeat(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Followers that join while the turn writes, after each number of events, get exactly the rest."""

    async def talk(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Write many small events, some of them in one step of the event loop.

        Args:
            **_kwargs: The agent's arguments.

        Yields:
            The events.
        """
        for number in range(300):
            yield {"event": "message_patch", "data": {"chunk": f"{number} "}}
            if number % 7 == 0:
                await asyncio.sleep(0.001)
        yield {"event": "done", "data": {"assistant_message": "all", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", talk)
    first = _start(chat)
    await first.until(":3\n")
    log_id = first.events[0][0]
    followers = []
    for last in range(0, 280, 13):
        await first.until(f":{last + 1}\n")
        followers.append((last, _follow(chat, first.turn_id, f"{log_id}:{last}" if last else None)))
    await first.end()
    count = len(first.events)
    followers += [(last, _follow(chat, first.turn_id, f"{log_id}:{last}")) for last in (count - 2, count - 1, count)]
    for last, follower in followers:
        await follower.end()
        assert follower.events == first.events[last:]


async def test_a_client_can_join_ahead_of_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn's own client can see an event before Redis has it; a rejoin then waits and misses nothing."""
    store = _redis(fakeredis.FakeServer())
    await store.create("1", "a" * 16)
    await store.write("1", "a" * 16, [Entry(1, "one\n\n")], 1, False)
    monkeypatch.setattr(turn_events, "_READ_SECONDS", 0.1)
    joined = await turn_events._join(store, "1", f"{'a' * 16}:3")
    reading = asyncio.create_task(anext(joined))
    await asyncio.sleep(0.3)
    assert not reading.done()
    await store.write("1", "a" * 16, [Entry(n, f"{n}\n\n") for n in (2, 3, 4)], 1, False)
    assert await asyncio.wait_for(reading, 2) == f"id: {'a' * 16}:4\n4\n\n"
    await joined.aclose()


@pytest.mark.usefixtures("store")
async def test_only_the_owner_of_the_chat_can_follow(chat: _RunningChat) -> None:
    """Another user, and every id that names no turn, get the same 404."""
    client = _start(chat)
    await client.until("partial")
    turn = client.turn_id
    with Session(chat.engine) as session:
        steer = AgentMessageModel(
            conversation_id=chat.conversation_id, role="user", content="s", router_metadata={"steer": True}
        )
        session.add(steer)
        session.commit()
        reply = session.scalar(select(AgentMessageModel.id).where(AgentMessageModel.role == "assistant"))
        no_turns = [str(steer.id), str(reply)]
    refused = [_follow(chat, turn, name="mallory@example.com")]
    refused += [_follow(chat, other) for other in (*no_turns, "999999", "nope", f"0{turn}", "9" * 18, "9" * 40, "٣")]
    for stream in refused:
        await stream.end()
        assert (stream.status, json.loads(stream.text)["detail"]) == (404, "agent.conversation.not_found")
    chat.gate.set()
    await client.end()


@pytest.mark.usefixtures("store")
async def test_a_position_that_the_log_cannot_continue_is_refused(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id of another log, a dropped event and a turn without a log give 410; a bad header gives 422."""
    monkeypatch.setattr(turn_events, "MAX_EVENTS", 3)
    client = _start(chat)
    await client.until("partial")
    turn, log_id = client.turn_id, client.events[0][0]
    chat.gate.set()
    await client.end()
    await _ended()
    last = client.events[-1][1]
    for position, status in (
        (None, 410),
        (f"{log_id}:{last - 4}", 410),
        (f"{log_id}:{last - 3}", 200),
        (f"{log_id}:{last}", 200),
        (f"{'0' * 16}:{last}", 410),
        ("7", 422),
        ("", 422),
        (f"{log_id}:-1", 422),
        (f"{log_id}:x", 422),
        (f"{log_id}:{'9' * 30}", 422),
    ):
        stream = _follow(chat, turn, position)
        await stream.end()
        assert stream.status == status, position
    with Session(chat.engine) as session:
        first_turn = session.scalar(select(AgentMessageModel.id).order_by(AgentMessageModel.id).limit(1))
    plain = _follow(chat, str(first_turn))
    await plain.end()
    assert plain.status == 410


async def test_a_follower_that_the_trim_overtakes_ends_without_a_silent_gap(store: Any) -> None:
    """Its stream stops before the gap, and its rejoin gets 410."""
    log_id = "b" * 16
    await store.create("1", log_id)
    await store.write("1", log_id, [Entry(1, "1\n\n"), Entry(2, "2\n\n")], 1, False)
    joined = await turn_events._join(store, "1", None)
    assert [await anext(joined), await anext(joined)] == [f"id: {log_id}:{n}\n{n}\n\n" for n in (1, 2)]
    await store.write("1", log_id, [Entry(n, f"{n}\n\n") for n in range(3, 9)], 6, False)
    assert [text async for text in joined] == []
    with pytest.raises(turn_events.HTTPException) as refused:
        await turn_events._join(store, "1", f"{log_id}:2")
    assert refused.value.status_code == 410


async def test_the_log_keeps_the_newest_events_within_both_limits(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A few large events leave the log as many small ones do, and the newest one always stays."""
    monkeypatch.setattr(turn_events, "MAX_EVENTS", 10)
    monkeypatch.setattr(turn_events, "MAX_CHARS", 1000)
    log = TurnLog("1")
    writing = asyncio.create_task(log.write())

    async def kept(*sizes: int) -> tuple[int, int]:
        """Write events of these sizes, and return the first and the last kept number.

        Args:
            *sizes: The number of characters of each event.

        Returns:
            Both numbers.
        """
        for size in sizes:
            log.append("x" * size)
            await asyncio.sleep(0.01)
        state = await store.state("1")
        return state.first, state.last

    assert await kept(*[1] * 15) == (6, 15)
    assert await kept(600, 390) == (8, 17)
    assert await kept(600) == (17, 18)
    log.append(TURN_END)
    await asyncio.wait_for(writing, 2)


async def test_all_logs_in_memory_have_one_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The memory of a computer has a limit for all turns. An ended turn gives way first, and keeps its last event."""
    monkeypatch.setattr(turn_events, "MAX_MEMORY_BYTES", 100_000)
    logs = turn_events.MemoryTurnLogs()
    for turn in ("ended", "small", "large"):
        await logs.create(turn, turn)
    size = 0
    for number in range(1, 40):
        await logs.write("ended", "ended", [turn_events.Entry(number, "x" * 1000)], 1, False)
    await logs.write("ended", "ended", [turn_events.Entry(40, turn_events.TURN_END)], 1, True)
    await logs.write("small", "small", [turn_events.Entry(1, "x" * 1000)], 1, False)
    for number in range(1, 200):
        await logs.write("large", "large", [turn_events.Entry(number, "\u05d0" * 1000)], 1, False)
        size = sum(sys.getsizeof(entry.text) for log in logs._logs.values() for entry in log.entries)
        assert size == sum(log.size for log in logs._logs.values()) <= 100_000
    assert size > 80_000
    assert await logs.state("ended") == turn_events.LogState("ended", 40, 40, True)
    assert await logs.state("small") == turn_events.LogState("small", 1, 1, False)
    # What is left has no gap, and a client that needs a lost event hears it.
    kept = [entry.n for entry in logs._logs["large"].entries]
    assert kept == list(range(kept[0], 200))
    with pytest.raises(HTTPException) as gone:
        await turn_events._join(logs, "large", "large:1")
    assert gone.value.status_code == 410


@pytest.mark.parametrize(
    ("local", "detach", "followed", "expected"),
    [(False, True, False, True), (False, False, True, False), (True, True, False, False), (True, False, True, True)],
)
def test_one_place_decides_who_gets_a_log(
    monkeypatch: pytest.MonkeyPatch, local: bool, detach: bool, followed: bool, expected: bool
) -> None:
    """A hosted turn has a log when its client asks, and a local one only while phone control follows it."""
    monkeypatch.setattr(settings, "local_mode", local)
    assert turn_events.uses_turn_log(detach, followed=followed) is expected


@pytest.mark.parametrize("ahead", [False, True])
async def test_a_second_app_instance_joins_through_redis(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, ahead: bool
) -> None:
    """Both processes use one Redis, and the followers of both are counted until each one ends."""
    server = fakeredis.FakeServer()
    first, second = _redis(server), _redis(server)
    monkeypatch.setattr(turn_events, "_store", first)
    client = _start(chat)
    await client.until("partial")
    if ahead:
        await client.leave()
    monkeypatch.setattr(turn_events, "_store", second)
    turn = client.turn_id
    other = _follow(chat, turn)
    await other.until("partial")
    await asyncio.sleep(0.05)
    for store in (first, second):
        monkeypatch.setattr(turn_events, "_store", store)
        assert await follower_count(turn) == (1 if ahead else 2)
    chat.gate.set()
    await other.end()
    if not ahead:
        await client.end()
        assert other.events == client.events
    assert "event: done" in other.text
    assert await follower_count(turn) == 0


async def test_a_dead_follower_counts_only_until_its_time_ends(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that died renews nothing; one that lives stays counted for longer than one period."""
    monkeypatch.setattr(turn_events, "FOLLOWER_SECONDS", 1)
    monkeypatch.setattr(turn_events, "FOLLOWER_BEAT_SECONDS", 0.2)
    await store.create("1", "c" * 16)
    await store.follow("1", "dead")
    alive = asyncio.create_task(turn_events._count_follower(store, "1", "alive"))
    await asyncio.sleep(0.05)
    assert await follower_count("1") == 2
    await asyncio.sleep(1.2)
    assert await follower_count("1") == 1
    alive.cancel()
    await asyncio.sleep(1.1)
    assert await follower_count("1") == 0


def _other_instance(stop: Callable[[str, str], bool]) -> Callable[[str, str], bool]:
    """Let the request for a stop reach an app instance that does not run the turn, so it stores the stop.

    Args:
        stop: Stops a turn of this process. The instance that runs the turn calls it when it finds the stop.

    Returns:
        A function whose first call, from the request, finds no turn.
    """
    answers = iter([False])

    def first_finds_none(owner: str, key: str) -> bool:
        """Answer the request, and then act as the real one.

        Args:
            owner: The user.
            key: The turn's key.

        Returns:
            Whether a turn stops.
        """
        return next(answers, None) is None and stop(owner, key)

    return first_finds_none


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("here", [True, False])
@pytest.mark.parametrize("watched", [True, False])
async def test_stop_ends_a_detached_turn(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, here: bool, watched: bool
) -> None:
    """With no listener too, and within 2 seconds when another app instance gets the request."""
    client = _start(chat)
    await client.until("partial")
    if not watched:
        await client.leave()
    since = time.monotonic()
    with monkeypatch.context() as patch:
        if not here:
            patch.setattr(agent_mod, "stop_turn", _other_instance(agent_mod.stop_turn))
        stopped = await chat.request("POST", _STOP, json={"steer_key": _KEY})
    assert stopped.status_code == 204
    await _ended()
    assert time.monotonic() - since < 2
    if watched:
        assert (await client.end()).endswith(TURN_END)
        assert "event: error" not in client.text
    assert _last_reply(chat) == (1, "partial")
    assert chat.charged == ["alice@example.com"]


@pytest.mark.usefixtures("store")
async def test_the_look_for_a_stored_stop_is_slow_and_ends_with_the_turn(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It reads the database at most once a second and off the event loop, also with a wrong user's stop."""
    looks: list[bool] = []
    stops = agent_mod.get_pi_subagent_stops()
    take = stops.take_stored_stop

    def look(key: str, owner: str) -> bool:
        """Note whether the read is on the event loop.

        Args:
            key: The turn's key.
            owner: The user who stopped it.

        Returns:
            What the real read returns.
        """
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            looks.append(True)
            return take(key, owner)
        looks.append(False)
        return take(key, owner)

    monkeypatch.setattr(stops, "take_stored_stop", look)
    client = _start(chat)
    await client.until("partial")
    await client.leave()
    await chat.request("POST", _STOP, json={"steer_key": _KEY}, name="mallory@example.com")
    await asyncio.sleep(1.5)
    assert looks == [False]
    chat.gate.set()
    await _ended()
    assert _last_reply(chat) == (1, "re: slow")
    await asyncio.sleep(1.2)
    assert looks == [False]


class _BrokenRedis(RedisTurnLogs):
    """A Redis that the test takes away."""

    fails: str | None = None

    def __getattribute__(self, name: str) -> Any:
        """Give a call that fails, or that never ends, while Redis is away.

        Args:
            name: The attribute.

        Returns:
            The real attribute, or the call for a method that talks to Redis.
        """
        real = object.__getattribute__(self, name)
        fails = object.__getattribute__(self, "fails")
        if fails is None or name not in ("create", "write", "drop", "state", "read", "follow", "unfollow", "followers"):
            return real

        async def call(*_args: Any) -> Any:
            """Fail as a closed connection does, or as the time limit of a Redis that hangs does.

            Args:
                *_args: The arguments, which the error quotes.

            Returns:
                Never.
            """
            if fails == "hangs":
                await asyncio.sleep(1)
                raise TimeoutError
            raise turn_events.aioredis.ConnectionError("SECRET " + str(_args))

        return call


@pytest.mark.parametrize("fails", ["refuses", "hangs"])
@pytest.mark.parametrize("before", [True, False])
async def test_a_lost_redis_ends_only_the_log(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fails: str, before: bool
) -> None:
    """The turn runs, saves and charges, its own client gets every event, and a rejoin gets 410."""
    store = _BrokenRedis(fakeredis.FakeAsyncRedis(decode_responses=True))
    monkeypatch.setattr(turn_events, "_store", store)
    store.fails = fails if before else None
    caplog.set_level(logging.DEBUG)
    client = _start(chat)
    await asyncio.wait_for(chat.started.wait(), 0.9 if before else 5)
    await client.until("partial")
    other = None if before else _follow(chat, client.turn_id)
    if other is not None:
        await other.until("partial")
    store.fails = fails
    since = time.monotonic()
    chat.gate.set()
    await _until(lambda: _last_reply(chat) == (1, "re: slow"))
    # Redis answers only after a second.
    assert time.monotonic() - since < 0.9
    text = await client.end()
    assert "event: done" in text
    assert text.endswith(TURN_END)
    if other is not None:
        assert "event: turn_end" not in await other.end()
    await _ended()
    assert chat.charged == ["alice@example.com"]
    assert await follower_count(client.turn_id) == 0
    rejoined = _follow(chat, client.turn_id, f"{client.events[0][0]}:1")
    await rejoined.end()
    assert rejoined.status == 410
    # Redis is back, and it still has the log with the gap until the writer deletes it.
    store.fails = None
    await _until(lambda: not turn_events._DROPPING)
    rejoined = _follow(chat, client.turn_id)
    await rejoined.end()
    assert rejoined.status == 410
    logs = "\n".join(record.getMessage() + str(record.exc_text) for record in caplog.records)
    assert "SECRET" not in logs
    assert "partial" not in logs
    assert _errors(caplog) == []


async def test_a_failed_write_deletes_the_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """One lost write leaves a gap, so no later event may follow it."""
    store = _redis(fakeredis.FakeServer())
    monkeypatch.setattr(turn_events, "_store", store)
    log = TurnLog("1")
    writing = asyncio.create_task(log.write())
    log.append("one\n\n")
    await asyncio.sleep(0.05)
    assert await store.state("1") is not None
    write = store.write
    monkeypatch.setattr(store, "write", lambda *_args: (_ for _ in ()).throw(TimeoutError()))
    log.append("two\n\n")
    await asyncio.wait_for(writing, 2)
    monkeypatch.setattr(store, "write", write)
    log.append("three\n\n")
    log.append(TURN_END)
    await asyncio.sleep(0.05)
    assert await store.state("1") is None


async def test_a_follower_ends_when_the_process_of_the_turn_died(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody renews the log, so the stream ends without ``turn_end`` and a rejoin gets 410."""
    monkeypatch.setattr(turn_events, "LEASE_SECONDS", 1)
    monkeypatch.setattr(turn_events, "BEAT_SECONDS", 0.2)
    monkeypatch.setattr(turn_events, "_READ_SECONDS", 0.2)
    server = fakeredis.FakeServer()
    monkeypatch.setattr(turn_events, "_store", _redis(server))
    log = TurnLog("1")
    writing = asyncio.create_task(log.write())
    log.append("one\n\n")
    await asyncio.sleep(0.05)
    other = _redis(server)
    joined = await turn_events._join(other, "1", None)
    assert await anext(joined) == f"id: {log.log_id}:1\none\n\n"
    rest = asyncio.create_task(anext(joined, None))
    # The writer lives, so a quiet turn keeps its followers for longer than one lease.
    await asyncio.sleep(1.5)
    assert not rest.done()
    writing.cancel()
    assert await asyncio.wait_for(rest, 3) is None
    with pytest.raises(turn_events.HTTPException) as refused:
        await turn_events._join(other, "1", None)
    assert refused.value.status_code == 410


@pytest.mark.usefixtures("store")
async def test_the_ended_log_stays_for_a_while(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, store: Any) -> None:
    """A client can read it until its time ends, and nothing of it stays after that."""
    monkeypatch.setattr(turn_events, "KEEP_SECONDS", 1)
    chat.gate.set()
    client = _start(chat)
    await client.end()
    await _ended()
    rejoined = _follow(chat, client.turn_id)
    assert (await rejoined.end()).endswith(TURN_END)
    await asyncio.sleep(1.3)
    gone = _follow(chat, client.turn_id)
    await gone.end()
    assert gone.status == 410
    assert store._logs == {} if isinstance(store, MemoryTurnLogs) else await store._client.keys("*") == []


@pytest.mark.usefixtures("store")
async def test_a_slow_client_joins_again_and_delays_nobody(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The events that wait for the turn's own client have a limit; after it, only the log has them."""
    monkeypatch.setattr(turn_events, "_MAX_WAITING_EVENTS", 5)
    log = TurnLog("1")
    writing = asyncio.create_task(log.write())
    body: Any = log.follow().body_iterator
    log.append("1\n\n")
    assert await anext(body) == f"id: {log.log_id}:1\n1\n\n"
    for n in range(2, 12):
        log.append(f"{n}\n\n")
    log.append(TURN_END)
    got = [text async for text in body]
    assert got == [f"id: {log.log_id}:{n}\n{n}\n\n" for n in range(2, 7)]
    await asyncio.wait_for(writing, 2)
    joined = await turn_events._join(turn_events.turn_log_store(), "1", f"{log.log_id}:6")
    assert len([text async for text in joined]) == 6


async def test_the_window_of_a_computer_gets_each_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """The desktop window cannot join again, so no count of events ends its stream."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(turn_events, "_MAX_WAITING_EVENTS", 5)
    log = TurnLog("1")
    writing = asyncio.create_task(log.write())
    body: Any = log.follow().body_iterator
    for n in range(1, 1001):
        log.append(f"{n}\n\n")
    log.append(TURN_END)
    got = [text async for text in body]
    assert got == [*(f"id: {log.log_id}:{n}\n{n}\n\n" for n in range(1, 1001)), f"id: {log.log_id}:1001\n{TURN_END}"]
    await asyncio.wait_for(writing, 2)


async def test_all_windows_of_a_computer_share_one_memory_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window that did not read for the longest time ends. The others go on, and get each event."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(turn_events, "MAX_MEMORY_BYTES", 100_000)
    logs = [TurnLog(name) for name in ("stalled", "slow", "reads")]
    writing = [asyncio.create_task(log.write()) for log in logs]
    stalled, slow, reads = [cast(Any, log.follow().body_iterator) for log in logs]
    text = "x" * 1000
    for n in range(300):
        logs[0].append(text)
        if n < 20:
            logs[1].append(text)
        # This window gets more than the limit in the end.
        logs[2].append(text)
        assert text in await anext(reads)
        assert sum(log.waiting()[1] for log in logs) <= 100_000
    assert [text async for text in stalled] == []
    # A turn can write two events in one step. The window that reads has more now, and it still goes on.
    logs[2].append("x" * 60_000)
    logs[2].append("x" * 25_000)
    for log in logs:
        log.append(TURN_END)
    assert [text async for text in slow] == []
    assert len([text async for text in reads]) == 3
    await asyncio.wait_for(asyncio.gather(*writing), 2)
    assert not any(log.waiting()[1] for log in logs)


async def test_a_window_that_stopped_with_one_event_ends_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """One large event that waits for long shows that its window stopped. One that just came does not."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(turn_events, "MAX_MEMORY_BYTES", 100_000)
    logs = [TurnLog(name) for name in ("stalled", "reads")]
    writing = [asyncio.create_task(log.write()) for log in logs]
    stalled, reads = [cast(Any, log.follow().body_iterator) for log in logs]
    # Nobody had the time to read these two.
    logs[1].append("x" * 60_000)
    logs[0].append("x" * 60_000)
    assert [log.waiting()[0] for log in logs] == [1, 1]
    assert len(await anext(reads)) > 60_000
    logs[0].waits_since -= turn_events._STALLED_SECONDS
    logs[1].append("x" * 60_000)
    logs[1].append("x")
    for log in logs:
        log.append(TURN_END)
    assert [text async for text in stalled] == []
    assert len([text async for text in reads]) == 3
    # One new event of a window does not let another one that reads nothing grow without a limit.
    logs = [TurnLog(name) for name in ("one event", "flood")]
    writing += [asyncio.create_task(log.write()) for log in logs]
    single, flood = [cast(Any, log.follow().body_iterator) for log in logs]
    logs[0].append("x" * 60_000)
    for _ in range(300):
        logs[1].append("x" * 1000)
        assert sum(log.waiting()[1] for log in logs) <= 200_000
    for log in logs:
        log.append(TURN_END)
    assert (len([text async for text in single]), len([text async for text in flood])) == (2, 0)
    # The only window is never above the limit because of one event.
    alone = TurnLog("alone")
    writing.append(asyncio.create_task(alone.write()))
    body = cast(Any, alone.follow().body_iterator)
    alone.append("x" * 200_000)
    assert len(await anext(body)) > 200_000
    alone.append(TURN_END)
    assert len([text async for text in body]) == 1
    await asyncio.wait_for(asyncio.gather(*writing), 2)


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("new_chat", [False, True])
async def test_a_turn_that_breaks_ends_its_log_and_frees_the_chat(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, new_chat: bool
) -> None:
    """The failure comes before the agent starts, and the next message can go at once."""

    def broken(*_args: Any) -> None:
        """Fail as a bug in the history code does.

        Args:
            *_args: The arguments of the replaced function.
        """
        raise RuntimeError("detail".upper())

    with monkeypatch.context() as patch:
        patch.setattr(agent_mod, "history_for_agent", broken)
        client = _start(chat, conversation_id=None if new_chat else chat.conversation_id)
        text = await client.end()
    await _ended()
    assert text.count("event: error") == 1
    [error] = _errors(caplog)
    assert "RuntimeError" in error
    assert "DETAIL" not in text + caplog.text
    rejoined = _follow(chat, client.turn_id)
    assert (await rejoined.end()).endswith(TURN_END)
    with Session(chat.engine) as session:
        rows = session.scalars(select(AgentConversationModel)).all()
        assert [row.activity for row in rows] == [None] * len(rows)
        assert not any(agent_mod.chat_turns.may_run(row) for row in rows)
        marks = session.scalars(select(AgentMessageModel.router_metadata)).all()
        assert not any(TURN_RUNS_KEY in (mark or {}) for mark in marks)


@pytest.mark.usefixtures("store")
async def test_a_turn_whose_stages_never_start_frees_the_chat(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that comes before the first step leaves no busy chat and an ended log."""
    detach = agent_mod._detach

    def stopped_first(response: Any, turn_id: str) -> Any:
        """Stop the turn before its task runs.

        Args:
            response: The turn.
            turn_id: Its id.

        Returns:
            The real function's response.
        """
        monkeypatch.setattr(agent_mod, "chat_deleted", lambda _chat: False)
        follower = detach(response, turn_id)

        @contextlib.contextmanager
        def cancelled(conversation_id: str | None, end: TurnEnd) -> Generator[anyio.CancelScope]:
            """Enter the turn's scope with the stop already there.

            Args:
                conversation_id: The turn's chat.
                end: How the turn ends.

            Yields:
                The turn's scope.
            """
            with stoppable_turn(conversation_id, end) as scope:
                end.record("stopped")
                scope.cancel()
                yield scope

        monkeypatch.setattr(agent_mod, "stoppable_turn", cancelled)
        return follower

    monkeypatch.setattr(agent_mod, "_detach", stopped_first)
    client = _start(chat)
    text = await client.end()
    await _ended()
    assert text.endswith(TURN_END)
    assert chat.ran == []
    with Session(chat.engine) as session:
        assert session.get_one(AgentConversationModel, chat.conversation_id).activity is None
        assert not any(
            TURN_RUNS_KEY in (mark or {}) for mark in session.scalars(select(AgentMessageModel.router_metadata))
        )


def _marked_rows(chat: _RunningChat) -> list[str]:
    """Return the texts of the messages whose turn looks as if it runs.

    Args:
        chat: The served chat.

    Returns:
        The texts, the oldest first.
    """
    with Session(chat.engine) as session:
        rows = session.scalars(select(AgentMessageModel).order_by(AgentMessageModel.id)).all()
        return [row.content for row in rows if TURN_RUNS_KEY in (row.router_metadata or {})]


@pytest.mark.usefixtures("store")
async def test_a_turn_whose_start_fails_keeps_no_mark(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its message is stored before the start fails, and no turn may look as if it runs then."""

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        """Fail after the message is stored.

        Args:
            *_args: The arguments of the replaced function.
            **_kwargs: Its other arguments.

        Returns:
            Never.
        """
        assert _marked_rows(chat) == ["slow"]
        raise RuntimeError("no start")

    monkeypatch.setattr(agent_mod, "_with_media_references", fail)
    client = _start(chat)
    with pytest.raises(RuntimeError, match="no start"):
        await client.task
    assert _marked_rows(chat) == []


@pytest.mark.usefixtures("store")
async def test_a_new_turn_ends_the_mark_of_a_turn_whose_process_died(chat: _RunningChat) -> None:
    """The chat names the new turn, and names none when it ends while the chat still looks busy."""
    with Session(chat.engine) as session:
        dead = session.scalars(select(AgentMessageModel).where(AgentMessageModel.role == "user")).first()
        assert dead is not None
        dead.router_metadata = {TURN_RUNS_KEY: True, "model_tags": []}
        session.commit()
        died = dead.id
    client = _start(chat)
    await client.until("partial")
    assert _marked_rows(chat) == ["slow"]
    with Session(chat.engine) as session:
        assert session.get_one(AgentMessageModel, died).router_metadata == {"model_tags": []}
    chat.gate.set()
    await client.end()
    assert _marked_rows(chat) == []


@pytest.mark.usefixtures("store")
async def test_an_editors_turn_goes_on_and_names_no_id(chat: _RunningChat) -> None:
    """Only the owner of the chat can follow a turn, and the owner may not see what the editor's turn cost."""
    editor = "mallory@example.com"
    with Session(chat.engine) as session:
        session.add(BillingCustomerModel(username=editor, stripe_customer_id="cus_2", balance_cents=10_000))
        session.add(
            ChatShareGrantModel(
                conversation_id=chat.conversation_id,
                grantee_username=editor,
                role="editor",
                created_by="alice@example.com",
            )
        )
        session.commit()
    body = {"user_message": "slow", "conversation_id": chat.conversation_id, "steer_key": _KEY, "detach": True}
    client = _Stream(chat.app, "POST", _POST, name=editor, json=body)
    await client.until("partial")
    await client.leave()
    assert "event: conversation_meta" in client.text
    assert "turn_id" not in client.text
    assert await _shown(chat) == (None, None)
    with Session(chat.engine) as session:
        turn = str(session.scalar(select(func.max(AgentMessageModel.id)).where(AgentMessageModel.role == "user")))
    for name in (editor, "alice@example.com"):
        refused = _follow(chat, turn, name=name)
        await refused.end()
        assert refused.status == 404
    chat.gate.set()
    await _ended()
    assert _last_reply(chat) == (1, "re: slow")
    assert chat.charged == [editor]


@pytest.mark.usefixtures("store")
async def test_a_new_owner_cannot_follow_a_turn_from_before_the_transfer(chat: _RunningChat) -> None:
    """The log outlives its turn for some minutes, and it holds what the turn cost its sender."""
    chat.gate.set()
    client = _start(chat)
    await client.end()
    with Session(chat.engine) as session:
        session.get_one(AgentConversationModel, chat.conversation_id).username = "mallory@example.com"
        session.commit()
    for name in ("mallory@example.com", "alice@example.com"):
        refused = _follow(chat, client.turn_id, name=name)
        await refused.end()
        assert refused.status == 404


@pytest.mark.usefixtures("store")
async def test_a_deleted_chat_ends_its_detached_turn(chat: _RunningChat) -> None:
    """The page that follows it learns why, and the turn is charged once."""
    client = _start(chat)
    await client.until("partial")
    assert (await chat.delete("single")).is_success
    text = await client.end()
    assert "agent.conversation.deleted" in text
    assert text.endswith(TURN_END)
    await _ended()
    assert chat.charged == ["alice@example.com"]
    assert chat.stored() == (0, [])


@pytest.mark.usefixtures("store")
async def test_a_deploy_ends_a_detached_turn_and_saves_what_it_has(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open work shows that the server closed, and no stream holds the server's stop back."""

    async def works(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Leave a call open, then wait.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The events.
        """
        yield {"event": "tool_start", "data": {"id": "s1", "tool": "Task", "arguments": {}, "kind": "subagent"}}
        async for event in chat.paid("slow", kwargs["usage_sink"]):
            yield event

    monkeypatch.setattr(agent_mod, "run_generalist_agent", works)
    client = _start(chat)
    await client.until("partial")
    joined = _follow(chat, client.turn_id)
    await joined.until("partial")
    plain = _start(chat, text="other", detach=False, steer_key="key-2")
    await plain.until("partial")
    lose_turns()
    end_detached_turns()
    assert (await client.end()).endswith(TURN_END)
    await joined.end()
    await _ended()
    # A message that was on its way when the server began to stop.
    late = _start(chat, text="late", steer_key="key-3")
    assert (await late.end()).endswith(TURN_END)
    assert "late" not in chat.ran
    joined = _follow(chat, late.turn_id if late.events[:-1] else client.turn_id)
    await joined.end()
    assert _last_reply(chat)[0] >= 1
    with Session(chat.engine) as session:
        [reply] = session.scalars(select(AgentMessageModel).where(AgentMessageModel.content == "partial"))
        [call] = reply.tool_calls or []
        assert (call["status"], call["payload"]["backgroundReason"]) == ("error", "app_closed")
    # A turn with a client ends as before: the server waits for it.
    assert not plain.task.done()
    chat.gate.set()
    await plain.end()


def _expiry(header: str) -> int:
    """Read when a session token ends.

    Args:
        header: The ``Authorization`` header.

    Returns:
        The end, in seconds since the epoch.
    """
    payload = header.removeprefix("Bearer ").split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize(("detach", "persist"), [(True, True), (False, True), (True, False)])
async def test_the_turn_does_not_need_the_callers_token(
    chat: _RunningChat, monkeypatch: pytest.MonkeyPatch, detach: bool, persist: bool
) -> None:
    """Its tools get a token of its own, which outlives the web app's; an attached turn keeps the caller's."""
    seen: list[str] = []

    async def note(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note the tools' token.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The end of the turn.
        """
        seen.append(kwargs["auth_header"])
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", note)
    await _start(chat, detach=detach, persist=persist).end()
    # A turn that is not saved runs with its client, also with ``detach``.
    assert (_expiry(seen[0]) - time.time() > 12 * 3600) is (detach and persist)


@pytest.mark.usefixtures("store")
async def test_the_present_limits_apply_with_no_listener(chat: _RunningChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """An approval still expires, an empty balance still stops a paid step, and the turn then ends by itself."""
    monkeypatch.setattr(generalist, "APPROVAL_TIMEOUT_SECONDS", 0.3)
    seen: list[Any] = []

    async def catalogue(*_args: Any, **_kwargs: Any) -> SubagentCatalog:
        """List one model a subagent may use.

        Args:
            *_args: The arguments of the replaced function.
            **_kwargs: Its other arguments.

        Returns:
            The catalogue.
        """
        return SubagentCatalog({"openai/gpt-test": ("low", "high")}, "openai/gpt-test")

    async def works(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Meet both limits after the client left.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The events.
        """
        async for event in chat.paid("slow", kwargs["usage_sink"]):
            yield event
        registry = generalist.get_approval_registry()
        seen.append(await registry.wait_for_decision("call", registry.register("call")))
        with Session(chat.engine) as session:
            session.query(BillingCustomerModel).update({"balance_cents": 0})
            session.commit()
        config = agent_mod.ModelConfig(name="openai/gpt-test", token_source="managed")
        try:
            with kwargs["subagents"].hold(config) as check:
                check()
        except SubagentPickError as refused:
            seen.append("balance" in str(refused))
        yield {"event": "done", "data": {"assistant_message": "limited", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", works)
    monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", catalogue)
    client = _start(chat)
    await client.until("partial")
    await client.leave()
    chat.gate.set()
    await _ended()
    assert seen == [False, True]
    assert _last_reply(chat) == (1, "limited")
    refused = _start(chat, text="again")
    await refused.end()
    assert refused.status == 402
    assert not agent_mod._DETACHED_TASKS


@pytest.mark.usefixtures("store")
async def test_a_turn_that_stop_cannot_reach_does_not_detach(chat: _RunningChat) -> None:
    """Stop finds a turn by its ``steer_key``, so without one nothing could end a turn whose client left."""
    client = _start(chat, steer_key=None)
    await client.end()
    assert client.status == 422
    assert not agent_mod._DETACHED_TASKS
    assert chat.charged == []


async def _shown(chat: _RunningChat, name: str = "alice@example.com") -> tuple[Any, Any]:
    """Return the ``turn_id`` of the list row and of the detail.

    Args:
        chat: The served chat.
        name: The reader.

    Returns:
        Both ids; ``None`` for one that is not there.
    """
    [row] = (await chat.request("GET", "/agent/conversations", name=name)).json()
    detail = (await chat.request("GET", f"/agent/conversations/{chat.conversation_id}", name=name)).json()
    return row["turn_id"], detail["turn_id"]


@pytest.mark.usefixtures("store")
@pytest.mark.parametrize("detach", [True, False])
@pytest.mark.parametrize("end", ["done", "stop"])
async def test_the_chat_names_its_turn_only_while_it_runs(chat: _RunningChat, detach: bool, end: str) -> None:
    """Each turn has an id in the list and in the detail, which come from the database and not from this process."""
    assert await _shown(chat) == (None, None)
    client = _start(chat, detach=detach)
    await client.until("partial")
    turn, again = await _shown(chat)
    assert turn == again is not None
    if detach:
        assert turn == client.turn_id
    if end == "stop":
        await chat.request("POST", _STOP, json={"steer_key": _KEY})
    else:
        chat.gate.set()
    await client.end()
    await _ended()
    assert await _shown(chat) == (None, None)


@pytest.mark.usefixtures("store")
async def test_the_chat_names_the_older_turn_when_the_newer_one_ended(chat: _RunningChat) -> None:
    """Two turns of one chat overlap, and a turn whose process died is not named."""
    older = _start(chat)
    await older.until("partial")
    newer = _start(chat, text="hi", steer_key="key-2")
    await newer.end()
    await _until(lambda: len(agent_mod._DETACHED_TASKS) == 1)
    # Before the next heartbeat of the older one too: the chat holds the end state of the newer one until then.
    assert await _shown(chat) == (older.turn_id, older.turn_id)
    with Session(chat.engine) as session:
        session.get_one(AgentConversationModel, chat.conversation_id).activity_at = datetime(2026, 1, 1, tzinfo=UTC)
        session.commit()
    assert await _shown(chat) == (None, None)
    chat.gate.set()
    await older.end()


def test_the_store_follows_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """``REDIS_URL`` chooses it, and the client is not the rate limiter's."""
    made: list[Any] = []
    for url, kind in ((None, MemoryTurnLogs), ("redis://127.0.0.1:1/0", RedisTurnLogs)):
        monkeypatch.setattr(turn_events, "_store", None)
        monkeypatch.setattr(turn_events.settings, "redis_url", url)
        made.append(turn_events.turn_log_store())
        assert isinstance(made[-1], kind)
        assert turn_events.turn_log_store() is made[-1]
    options = made[-1]._client.connection_pool.connection_kwargs
    # A read that waits must not look like a dead connection.
    assert options["socket_timeout"] > turn_events._READ_SECONDS
