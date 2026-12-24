"""The end of overlapped turns that this process knows, and the cases in which it knows too little."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from ...storage.models import AgentConversationModel
from ..routers.agent_history import ACTIVITY_STALE_SECONDS, turn_may_run
from ..routers.chat_turns import ChatTurns

_STALE = timedelta(seconds=ACTIVITY_STALE_SECONDS)


class _Row:
    """One chat's row, and the turns that write its mark as the chat route does."""

    def __init__(self) -> None:
        """Start with an idle chat."""
        self.turns = ChatTurns()
        self.row = AgentConversationModel(id="c", username="alice", activity=None, activity_at=None)
        self.now = datetime.now(UTC)

    def begin(self) -> datetime:
        """Start a turn.

        Returns:
            Its first mark.
        """
        first = self._tick()
        self.beat(first, first)
        return first

    def beat(self, first: datetime, at: datetime | None = None) -> None:
        """Write a running turn's mark."""
        at = at or self._tick()
        self.turns.mark(self.row, first, at)
        self.row.activity, self.row.activity_at = "working", at

    def end(self, first: datetime) -> None:
        """Write the end mark of an overlapped turn."""
        at = self._tick() + _STALE
        self.turns.mark(self.row, first, at)
        self.row.activity, self.row.activity_at = None, at
        self.turns.end(self.row, first)

    def other_process(self) -> None:
        """Write the mark of a turn that runs in another process."""
        self.row.activity, self.row.activity_at = "working", self._tick()

    def _tick(self) -> datetime:
        """Return the next time, so that no two marks are equal."""
        self.now += timedelta(microseconds=1)
        return self.now


def test_the_last_end_frees_the_chat() -> None:
    """While one of the turns runs, the mark of the ended one holds the chat; the shared rule never changes."""
    chat = _Row()
    one, two = chat.begin(), chat.begin()
    chat.beat(one)
    chat.end(one)
    assert chat.row.activity is None
    assert chat.turns.may_run(chat.row)
    chat.end(two)
    assert not chat.turns.may_run(chat.row)
    assert turn_may_run(chat.row)
    three = chat.begin()
    assert chat.turns.may_run(chat.row)
    chat.end(three)
    assert not chat.turns.may_run(chat.row)


def _during(chat: _Row, one: datetime, two: datetime) -> None:
    """Another process's turn starts while both run."""
    chat.other_process()
    chat.beat(one)
    chat.end(one)
    chat.end(two)


def _after(chat: _Row, one: datetime, two: datetime) -> None:
    """Another process's turn starts after both ended."""
    chat.end(one)
    chat.end(two)
    chat.other_process()


def _ends(chat: _Row, one: datetime, two: datetime) -> None:
    """Another process's turn is the last to write its end."""
    chat.end(one)
    chat.end(two)
    chat.row.activity, chat.row.activity_at = None, chat._tick() + _STALE


def _released(chat: _Row, one: datetime, two: datetime) -> None:
    """Another process's turn starts before a refused turn gives its claim back, which then writes no mark."""
    chat.end(one)
    chat.other_process()
    chat.turns.end(chat.row, two)


@pytest.mark.parametrize("case", [_during, _after, _ends, _released])
def test_a_turn_of_another_process_keeps_the_shared_rule(case: Callable[[_Row, datetime, datetime], None]) -> None:
    """Its end is not visible here."""
    chat = _Row()
    one, two = chat.begin(), chat.begin()
    case(chat, one, two)
    assert chat.turns.may_run(chat.row)


def test_a_restarted_process_knows_no_old_mark() -> None:
    """The mark can belong to a turn of another process, also after a turn of this one."""
    chat = _Row()
    one, two = chat.begin(), chat.begin()
    chat.end(one)
    chat.end(two)
    chat.turns = ChatTurns()
    assert chat.turns.may_run(chat.row)
    chat.end(chat.begin())
    assert chat.turns.may_run(chat.row)


def test_a_turn_that_never_wrote_its_end_counts_until_its_mark_is_stale() -> None:
    """A lost end holds the chat no longer than the shared rule does, and nothing stays in memory."""
    chat = _Row()
    chat.now -= _STALE + timedelta(seconds=5)
    chat.begin()
    chat.now = datetime.now(UTC)
    two = chat.begin()
    chat.end(two)
    assert not chat.turns.may_run(chat.row)
    chat.turns._ended["old"] = chat.now - _STALE - timedelta(seconds=5)
    chat.begin()
    assert "old" not in chat.turns._ended
    assert len(chat.turns._chats["c"].running) == 1


def test_a_turn_with_a_late_mark_keeps_the_shared_rule() -> None:
    """It can still run, so the end of the other turn does not free the chat."""
    chat = _Row()
    one, two = chat.begin(), chat.begin()
    chat.turns._chats["c"].running[one] -= _STALE + timedelta(seconds=5)
    chat.end(two)
    assert chat.turns.may_run(chat.row)
