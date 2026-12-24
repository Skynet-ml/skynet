"""Which turns of a chat run, in every order of the events that can happen to one or two turns.

Each row runs through the route's own claim, stream wrapper and database
writes, on a clock that the test moves.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta, tzinfo
from itertools import combinations, product
from typing import Any, Self

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...storage.models import AgentConversationModel, Base, UserModel
from ..routers import agent_history, chat_turns
from ..routers import generalist_agent as agent_mod
from ..routers.agent_history import ACTIVITY_STALE_SECONDS, turn_may_run
from ..routers.chat_turns import ChatTurns

_STALE = timedelta(seconds=ACTIVITY_STALE_SECONDS)
_MISSED = "missed beats"
_RESTART = "restart"
# A failed save can miss the database, or land there and still raise.
_FAILURES = ("lost", "landed")


class _Clock(datetime):
    """The time of the test; each reading is later than the one before."""

    time = datetime(2026, 1, 1, tzinfo=UTC)

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> Self:
        """Return the next time."""
        cls.time += timedelta(microseconds=1)
        return cls.fromtimestamp(cls.time.timestamp(), tz)


class _Chat:
    """One chat, and the turns that this server process ("here") and another one run in it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
        """Start with an idle chat.

        Args:
            monkeypatch: Chooses the server process that acts, and fails saves.
            engine: The database.
        """
        self.monkeypatch = monkeypatch
        self.store = type("Store", (), {"engine": engine})()
        self.servers = {"here": ChatTurns(), "other": ChatTurns()}
        self.claims: dict[str, Any] = {}
        self.turns: dict[str, tuple[str, Any]] = {}
        self.dead: list[Any] = []
        self.fails = ""
        with Session(engine) as session:
            row = session.get_one(AgentConversationModel, "c")
            row.activity = row.activity_at = None
            session.commit()
        write = agent_mod.__dict__["_write_activity"]

        def save(*args: Any) -> bool:
            """Store a mark, or fail as the step says."""
            if self.fails == "lost":
                raise RuntimeError("no database")
            overlaps = write(*args)
            if self.fails == "landed":
                raise RuntimeError("no answer")
            return overlaps

        monkeypatch.setattr(agent_mod, "_write_activity", save)

    async def step(self, event: str, server: str = "here", fails: str = "") -> None:
        """Let one event happen.

        Args:
            event: "missed beats", "restart", or a turn's name with "claims", "begins", "starts" (both), "beats" or "ends".
            server: The process that runs the turn.
            fails: How the event's save fails.
        """
        if event == _MISSED:
            _Clock.time += _STALE + timedelta(seconds=1)
            return
        if event == _RESTART:
            self.servers["here"] = ChatTurns()
            for name in [name for name, (where, _) in self.turns.items() if where == "here"]:
                self.dead.append(self.turns.pop(name)[1])
            return
        name, what = event.split()
        if what in ("beats", "ends") and name not in self.turns:
            return
        self.monkeypatch.setattr(agent_mod, "chat_turns", self.servers[server])
        self.fails = fails
        if what in ("claims", "starts"):
            self.claims[name] = agent_mod._turn_owner(self.store, "c", "alice", False, known_ends=name == "auto")
        if what in ("begins", "starts"):
            claim = self.claims.pop(name)
            stream = agent_mod._wrap_with_persistence(
                self._beats(),
                job_store=self.store,
                conversation_id="c",
                title=None,
                claimed_beat=claim.beat,
                claim_overlaps=claim.overlaps,
            )
            self.turns[name] = (server, stream)
            await anext(stream)
            await anext(stream)
        if what == "beats":
            await anext(self.turns[name][1])
        if what == "ends":
            await self.turns.pop(name)[1].aclose()
        self.fails = ""

    async def _beats(self) -> AsyncIterator[dict[str, Any]]:
        """Give an event that stores the turn's mark, as often as the test asks."""
        while True:
            yield {"event": "approval_resolved", "data": {"id": "none"}}

    def other_chat_claims(self) -> None:
        """Let a turn claim another chat of this process, which drops the old claims of all chats."""
        self.monkeypatch.setattr(agent_mod, "chat_turns", self.servers["here"])
        agent_mod._turn_owner(self.store, "d", "alice", False)

    def free(self, known_ends: bool = True) -> bool:
        """Tell whether this process would start a turn by itself now."""
        self.monkeypatch.setattr(agent_mod, "chat_turns", self.servers["here"])
        return agent_mod._chat_works(self.store.engine, "c", known_ends) is False


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Give a database with one chat, and the test's clock to the route."""
    made = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(made)
    with Session(made) as session:
        session.add(UserModel(email="alice", name="alice", password_hash="x"))
        session.add_all(AgentConversationModel(id=chat, username="alice", title="t") for chat in ("c", "d"))
        session.commit()
    for module in (agent_history, chat_turns, agent_mod):
        monkeypatch.setattr(module, "datetime", _Clock)
    yield made
    made.dispose()


def _orders() -> list[tuple[str, ...]]:
    """List every order of the starts, beats and ends of one or two turns."""
    auto, user = ([f"{name} {what}" for what in ("starts", "beats", "ends")] for name in ("auto", "user"))
    both = []
    for places in combinations(range(6), 3):
        left = {True: iter(auto), False: iter(user)}
        both.append(tuple(next(left[place in places]) for place in range(6)))
    return [tuple(auto), *both]


_Row = tuple[tuple[str, str, str], ...]


def _table(place: str) -> list[_Row]:
    """List the rows for one place of the user's turn.

    Args:
        place: The process that runs the user's turn, or "restart" when this process restarts at some point.

    Returns:
        Each order, alone and with missed beats at each point, and each of those with one failed save.
    """
    rows = []
    for order in _orders():
        plain = [(event, place if place == "other" and event.startswith("user") else "here", "") for event in order]
        cuts = [None, *range(1, len(plain))]
        for missed, restart in product(cuts, cuts[1:] if place == _RESTART else [None]):
            steps = []
            for index, step in enumerate(plain):
                steps += [(_MISSED, "here", "")] * (index == missed) + [(_RESTART, "here", "")] * (index == restart)
                steps.append(step)
            rows.append(tuple(steps))
            if restart is None:
                saves = [index for index, step in enumerate(steps) if step[0] != _MISSED]
                # Both failures act the same after missed beats, so one of them is enough there.
                for index, fails in product(saves, _FAILURES if missed is None else _FAILURES[:1]):
                    rows.append((*steps[:index], (*steps[index][:2], fails), *steps[index + 1 :]))
    return rows


async def _faults(chat: _Chat, row: _Row) -> str:
    """Run one row and return what went wrong first, or an empty string."""
    for event, server, fails in row:
        await chat.step(event, server, fails)
        if not chat.free():
            continue
        if any(where == "here" for where, _ in chat.turns.values()):
            return f"a second turn starts after {event!r}"
        # This process cannot see a turn of another one that misses its beats; nor can the shared rule.
        if chat.turns and not chat.free(known_ends=False):
            return f"a turn starts beside the other process's after {event!r}"
    # After a lost save and missed beats, an old mark of this process looks like one of a turn that died elsewhere.
    old_mark = any(fails for *_, fails in row) and (_MISSED, "here", "") in row
    if not old_mark and all(server == "here" and event != _RESTART for event, server, _ in row):
        for _ in range(2):
            if not chat.free():
                return "the next turn waits, though this process saw every end"
            await chat.step("auto starts")
            await chat.step("auto ends")
    _Clock.time += _STALE
    return "" if chat.free() else "the next turn waits longer than the shared rule"


@pytest.mark.parametrize("place", ["here", "other", _RESTART])
async def test_every_order_of_two_turns(place: str, engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """No turn starts by itself beside another, and none waits longer than the shared rule."""
    faults = {}
    for row in _table(place):
        with monkeypatch.context() as patch:
            chat = _Chat(patch, engine)
            fault = await _faults(chat, row)
            for stream in [*chat.dead, *(stream for _, stream in chat.turns.values())]:
                await stream.aclose()
        if fault:
            faults[" > ".join(" ".join(filter(None, step)) for step in row)] = fault
    assert not faults, f"{len(faults)} rows, the first: {next(iter(faults.items()))}"


@pytest.mark.parametrize("beats", [True, False])
async def test_a_turn_of_another_process_that_starts_beside_two_turns(
    beats: bool, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both turns of this process end first, also after an outage; the third one still holds the chat."""
    chat = _Chat(monkeypatch, engine)
    for event in ("auto starts", "user starts"):
        await chat.step(event)
    await chat.step("third starts", "other")
    if not beats:
        await chat.step(_MISSED)
    for event in ("user beats", "user ends", "auto ends"):
        await chat.step(event)
    assert not chat.free()
    await chat.step("third ends", "other")
    _Clock.time += _STALE
    assert chat.free()


async def test_overlapped_turns_of_another_process(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """One of them ended before a turn of this process starts; the other one still runs after that turn."""
    chat = _Chat(monkeypatch, engine)
    for event in ("one starts", "two starts", "one beats", "one ends"):
        await chat.step(event, "other")
    await chat.step("user starts")
    await chat.step("user ends")
    assert not chat.free()


async def test_a_refused_message_beside_a_turn_does_not_delay_the_next_one(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message gives its claim back after the running turn already saw it."""
    chat = _Chat(monkeypatch, engine)
    await chat.step("auto starts")
    claim = agent_mod._turn_owner(chat.store, "c", "alice", False)
    await chat.step("auto beats")
    agent_mod._release_turn_claim(chat.store, "c", claim)
    assert not chat.free()
    await chat.step("auto ends")
    assert chat.free()


def test_a_claim_without_a_stream_holds_the_chat_no_longer_than_its_mark() -> None:
    """A request can end between its claim and its stream, and nothing of it stays in memory."""
    turns = ChatTurns()
    row = AgentConversationModel(id="c", username="alice", activity=None, activity_at=None)
    lost = datetime.now(UTC) - _STALE - timedelta(seconds=5)
    turns.mark(row, lost, lost)
    row.activity, row.activity_at = "working", lost
    assert not turns.may_run(row)
    at = datetime.now(UTC)
    turns.mark(row, at, at)
    assert turns._chats["c"].claimed == {at}
    turns._ended["old"] = {lost}
    turns.mark(row, at, at)
    assert "old" not in turns._ended


def test_a_claim_that_waits_long_for_its_stream_holds_the_chat_after_the_others() -> None:
    """Its turn can still begin, so the end of the turn beside it does not free the chat."""
    turns = ChatTurns()
    slow = datetime.now(UTC) - _STALE - timedelta(seconds=5)
    row = AgentConversationModel(id="c", username="alice", activity=None, activity_at=None)
    turns.mark(row, slow, slow)
    first = datetime.now(UTC)
    turns.begin("c", first)
    turns.mark(row, first, first + _STALE)
    row.activity_at = first + _STALE
    turns.end("c", first)
    assert turns.may_run(row)


@pytest.mark.parametrize("fails", ["", *_FAILURES])
@pytest.mark.parametrize("beats", [True, False])
@pytest.mark.parametrize(("first", "second"), [("one", "two"), ("two", "one")])
async def test_two_claims_that_wait_long_for_their_streams(
    first: str, second: str, beats: bool, fails: str, engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of the turn that begins first does not free the chat, as the other one can still begin."""
    chat = _Chat(monkeypatch, engine)
    await chat.step("one claims")
    await chat.step("two claims")
    await chat.step(_MISSED)
    chat.other_chat_claims()
    await chat.step(f"{first} begins")
    if beats:
        await chat.step(f"{first} beats")
    await chat.step(f"{first} ends", fails=fails)
    # Only the shared rule covers a turn that did not begin, and a lost end write leaves it nothing to go by.
    assert chat.free() == chat.free(known_ends=False)
    assert fails == "lost" or not chat.free()
    await chat.step(f"{second} begins")
    assert not chat.free()
    await chat.step(f"{second} ends")
    _Clock.time += _STALE
    assert chat.free()


async def test_late_claims_whose_turns_never_begin_do_not_block_the_chat(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat waits no longer than the shared rule, and the next turns then leave it free at once."""
    chat = _Chat(monkeypatch, engine)
    for name in ("one", "two", "three"):
        await chat.step(f"{name} claims")
    await chat.step(_MISSED)
    chat.other_chat_claims()
    assert chat.free()
    await chat.step("three begins")
    await chat.step("three ends")
    assert not chat.free()
    _Clock.time += _STALE
    assert chat.free()
    for event in ("auto starts", "user starts", "auto ends", "user ends"):
        await chat.step(event)
    assert chat.free()


@pytest.mark.parametrize("claimed", [True, False])
def test_a_turn_with_no_dropped_claim_beside_it_does_not_delay_the_next_one(claimed: bool) -> None:
    """A late claim that is still known, and the first turn of a new chat, which has no claim."""
    turns = ChatTurns()
    first = datetime.now(UTC) - (_STALE + timedelta(seconds=5) if claimed else timedelta())
    row = AgentConversationModel(id="c", username="alice", activity=None, activity_at=None)
    if claimed:
        turns.mark(row, first, first)
    turns.begin("c", first)
    end = datetime.now(UTC) + _STALE
    turns.mark(row, first, end)
    row.activity_at = end
    turns.end("c", first)
    assert turn_may_run(row)
    assert not turns.may_run(row)


def test_late_claims_leave_nothing_in_memory() -> None:
    """Neither the claims whose turns never begin nor those that begin late and end stay."""
    turns = ChatTurns()
    late = datetime.now(UTC) - _STALE - timedelta(seconds=5)
    for number in range(200):
        chat = f"chat {number}"
        row = AgentConversationModel(id=chat, username="alice", activity=None, activity_at=None)
        for at in (late, late + timedelta(seconds=1)):
            turns.mark(row, at, at)
            row.activity, row.activity_at = "working", at
        if number % 2:
            turns._forget_old()
            turns.begin(chat, late)
            turns.end(chat, late)
    turns._forget_old()
    assert not turns._chats
    assert not turns._ended


def test_the_shared_rule_does_not_change(engine: Any) -> None:
    """The ends that this process knows free the chat only for its own turns."""
    with Session(engine) as session:
        row = session.get_one(AgentConversationModel, "c")
        turns, at = ChatTurns(), _Clock.now(UTC) + _STALE
        turns.mark(row, at, at)
        row.activity_at = at
        turns.end("c", at)
        assert not turns.may_run(row)
        assert turn_may_run(row)
