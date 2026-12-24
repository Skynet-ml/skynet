"""What this server process knows of the turns that overlap in a chat.

The chat's row holds one activity mark for all its turns. So after two turns
overlapped, the row alone cannot tell that both ended, and the chat counts as
busy for ACTIVITY_STALE_SECONDS more (``turn_may_run``). A turn that Skynet
starts by itself would wait that long. When every mark in the row came from a
turn of this process, and all of those ended, no wait is needed.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ...service_gateway.agents.background_calls import as_utc
from ...storage.models import AgentConversationModel
from .agent_history import ACTIVITY_STALE_SECONDS, turn_may_run


@dataclass
class _Turns:
    """The turns of one chat, from the first mark until none of them runs."""

    # Each running turn: its first mark, and its latest.
    running: dict[datetime, datetime] = field(default_factory=dict)
    marks: set[datetime] = field(default_factory=set)
    # Whether the row held a live mark of a turn that this process does not know.
    unknown: bool = False


class ChatTurns:
    """The running turns of this process's chats, and the last mark of the chats whose turns all ended.

    The caller holds the chat's row lock, so the order here is the order of the
    marks in the row. A chat that this class knows nothing of keeps the shared
    rule, so a lost entry costs only the wait.
    """

    def __init__(self) -> None:
        """Start with no turn."""
        self._lock = threading.Lock()
        self._chats: dict[str, _Turns] = {}
        self._ended: dict[str, datetime] = {}

    def mark(self, row: AgentConversationModel, first: datetime, at: datetime) -> None:
        """Note a turn's mark, before it replaces the one in the row.

        Args:
            row: The chat, with the mark that it holds now.
            first: The turn's first mark, which names the turn.
            at: The mark that the turn writes now.
        """
        with self._lock:
            self._forget_stale()
            turns = self._chats.get(row.id)
            if turns is None:
                ended = self._ended.get(row.id)
                turns = self._chats[row.id] = _Turns(marks={ended} if ended else set())
            if row.activity_at is not None and as_utc(row.activity_at) not in turns.marks and turn_may_run(row):
                turns.unknown = True
            turns.running[first] = at
            turns.marks.add(at)

    def end(self, row: AgentConversationModel, first: datetime) -> None:
        """Note a turn's end, once the row holds what the turn leaves there.

        Args:
            row: The chat.
            first: The turn's first mark.
        """
        with self._lock:
            turns = self._chats.get(row.id)
            if turns is None:
                return
            turns.running.pop(first, None)
            if turns.running:
                return
            del self._chats[row.id]
            left = as_utc(row.activity_at) if row.activity_at is not None else None
            if left is not None and left in turns.marks and not turns.unknown:
                self._ended[row.id] = left

    def may_run(self, row: AgentConversationModel) -> bool:
        """Tell whether a turn of the chat may still run; ``turn_may_run`` without its wait after known ends.

        Args:
            row: The chat.

        Returns:
            False also when the row holds the mark that this process's last running turn left.
        """
        if not turn_may_run(row):
            return False
        with self._lock:
            return row.activity_at is None or self._ended.get(row.id) != as_utc(row.activity_at)

    def _forget_stale(self) -> None:
        """Drop the turns with no fresh mark, as the row's readers do, and the ends that no longer matter."""
        oldest = datetime.now(UTC) - timedelta(seconds=ACTIVITY_STALE_SECONDS)
        for chat, turns in list(self._chats.items()):
            fresh = {first: at for first, at in turns.running.items() if at >= oldest}
            # A turn with a late mark can still run, so the others' ends do not free the chat.
            turns.unknown |= len(fresh) < len(turns.running)
            turns.running = fresh
            if not turns.running:
                del self._chats[chat]
        self._ended = {chat: at for chat, at in self._ended.items() if at >= oldest}


chat_turns = ChatTurns()


__all__ = ["ChatTurns", "chat_turns"]
