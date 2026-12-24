"""What this server process knows of the running turns of its chats.

The chat's row holds one activity mark for all its turns, and a mark says only
when a turn last reached the database. So the row alone cannot tell that
overlapped turns ended (it then counts the chat as busy for
ACTIVITY_STALE_SECONDS more, ``turn_may_run``), nor that a turn still runs
after its marks failed for that long. For the turns of this process no mark is
needed: they say when they begin and end. The row decides only for the turns of
other processes.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ...service_gateway.agents.background_calls import as_utc
from ...storage.models import AgentConversationModel
from .agent_history import ACTIVITY_APPROVAL, ACTIVITY_STALE_SECONDS, ACTIVITY_WORKING, turn_may_run


def _oldest_mark() -> datetime:
    """Return the time before which a mark no longer counts."""
    return datetime.now(UTC) - timedelta(seconds=ACTIVITY_STALE_SECONDS)


@dataclass
class _Turns:
    """The turns of one chat, from the first claim until none of them runs."""

    # Named by their first mark. A claimed turn has no stream yet.
    claimed: set[datetime] = field(default_factory=set)
    running: set[datetime] = field(default_factory=set)
    # Every mark that this process wrote: a failed save can leave an old one in the row.
    marks: set[datetime] = field(default_factory=set)
    # Whether a turn can run that would not say its end here.
    unknown: bool = False


class ChatTurns:
    """The turns of this process's chats, and the marks that they left in the chats where all ended.

    Time never ends a running turn here. A chat that this class knows nothing
    of keeps the shared rule, so a lost entry costs only the wait.
    """

    def __init__(self) -> None:
        """Start with no turn."""
        self._lock = threading.Lock()
        self._chats: dict[str, _Turns] = {}
        self._ended: dict[str, set[datetime]] = {}

    def mark(self, row: AgentConversationModel, first: datetime, at: datetime) -> None:
        """Note a turn's mark, before it replaces the one in the row. The caller holds the row's lock.

        Args:
            row: The chat, with the mark that it holds now.
            first: The turn's first mark, which names the turn.
            at: The mark that the turn writes now.
        """
        with self._lock:
            self._forget_old()
            turns = self._chats.get(row.id)
            if turns is None:
                turns = self._chats[row.id] = _Turns(marks=set(self._ended.get(row.id, ())))
            foreign = row.activity_at is not None and as_utc(row.activity_at) not in turns.marks
            # The mark of a turn that did not end counts at any age: its saves can fail while it runs.
            if foreign and (row.activity in (ACTIVITY_WORKING, ACTIVITY_APPROVAL) or turn_may_run(row)):
                turns.unknown = True
            if first not in turns.running:
                turns.claimed.add(first)
            turns.marks.add(at)

    def begin(self, chat: str, first: datetime) -> None:
        """Note that a turn's stream starts. From now on the turn runs until :meth:`end`.

        Args:
            chat: The chat's id.
            first: The turn's first mark.
        """
        with self._lock:
            turns = self._chats.setdefault(chat, _Turns(marks=set(self._ended.get(chat, ()))))
            # Its claim was dropped as old. Others can be dropped with it, and their turns can still begin.
            turns.unknown |= first not in turns.claimed and first < _oldest_mark()
            turns.claimed.discard(first)
            turns.running.add(first)
            turns.marks.add(first)

    def end(self, chat: str, first: datetime) -> None:
        """Note that a turn is over, also when its last save failed. Call it after that save.

        Args:
            chat: The chat's id.
            first: The turn's first mark.
        """
        with self._lock:
            turns = self._chats.get(chat)
            if turns is None:
                return
            turns.claimed.discard(first)
            turns.running.discard(first)
            if turns.claimed or turns.running:
                return
            del self._chats[chat]
            if not turns.unknown:
                self._ended[chat] = turns.marks

    def may_run(self, row: AgentConversationModel) -> bool:
        """Tell whether a turn of the chat may still run; ``turn_may_run`` with what this process knows.

        Args:
            row: The chat.

        Returns:
            True while a turn runs here. Else the shared rule, but False when
            the row holds a mark of turns that all ended here.
        """
        with self._lock:
            turns = self._chats.get(row.id)
            if turns is not None and turns.running:
                return True
            left = row.activity_at is not None and as_utc(row.activity_at) in self._ended.get(row.id, ())
        return not left and turn_may_run(row)

    def _forget_old(self) -> None:
        """Drop the claims whose request ended without a word, and the left marks that no longer count."""
        oldest = _oldest_mark()
        for chat, turns in list(self._chats.items()):
            fresh = {first for first in turns.claimed if first >= oldest}
            # Such a turn can still begin, so the others' ends do not free the chat.
            turns.unknown |= len(fresh) < len(turns.claimed)
            turns.claimed = fresh
            if not turns.claimed and not turns.running:
                del self._chats[chat]
        self._ended = {chat: marks for chat, marks in self._ended.items() if max(marks) >= oldest}


chat_turns = ChatTurns()


__all__ = ["ChatTurns", "chat_turns"]
