"""Number the events of a chat or of the chat list, so that a phone can continue after a short break (SKY-1706)."""

from __future__ import annotations

from collections import deque
from typing import Any
from uuid import uuid4

MAX_EVENTS = 5_000
MAX_CHARS = 16 * 1024 * 1024
BATCH_EVENTS = 64
BATCH_CHARS = 256 * 1024


class Feed:
    """The last events of one topic. It is only for the event loop.

    An id is the random name of the feed and a number. So no id comes back after a restart, and an id of an older feed
    is never read as one of this feed.
    """

    def __init__(self) -> None:
        """Start an empty feed with a new name."""
        self.log_id = uuid4().hex
        self._events: deque[tuple[dict[str, Any], int]] = deque()
        self._chars = 0
        # The number of the newest event.
        self.position = 0

    def event_id(self, position: int | None = None) -> str:
        """Return the id of an event.

        Args:
            position: Its number; the newest one by default. Number 0 is the start.

        Returns:
            The id.
        """
        return f"{self.log_id}:{self.position if position is None else position}"

    def add(self, event: dict[str, Any], chars: int = 200) -> None:
        """Append an event, and forget the oldest ones above the limits.

        Args:
            event: The event with its ``type``. It gets its ``event_id`` here.
            chars: The size of its texts.
        """
        self.position += 1
        self._events.append(({**event, "event_id": self.event_id()}, chars))
        self._chars += chars
        while len(self._events) > MAX_EVENTS or self._chars > MAX_CHARS:
            self._chars -= self._events.popleft()[1]

    def find(self, event_id: str) -> int | None:
        """Read an id that a phone sends back.

        Args:
            event_id: The id.

        Returns:
            Its number, or ``None`` when the events after it are not all here.
        """
        log_id, _, number = event_id.rpartition(":")
        if log_id != self.log_id or not number.isascii() or not number.isdigit() or len(number) > 15:
            return None
        position = int(number)
        return position if self.position - len(self._events) <= position <= self.position else None

    def read(self, position: int) -> tuple[list[dict[str, Any]], int] | None:
        """Return the next events after a number, as many as fit into one batch.

        Args:
            position: The number of the last event that the reader has.

        Returns:
            The events and the number of the last one, or ``None`` when some of them are gone.
        """
        first = self.position - len(self._events)
        if position < first:
            return None
        batch: list[dict[str, Any]] = []
        chars = 0
        for index in range(position - first, len(self._events)):
            event, size = self._events[index]
            if batch and (len(batch) >= BATCH_EVENTS or chars + size > BATCH_CHARS):
                break
            batch.append(event)
            chars += size
        return batch, position + len(batch)
