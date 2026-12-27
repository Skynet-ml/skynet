"""Number the events of a chat or of the chat list, so that a phone can continue after a short break (SKY-1706)."""

from __future__ import annotations

import sys
import time
from collections import deque
from typing import Any
from uuid import uuid4

MAX_EVENTS = 5_000
BATCH_EVENTS = 64
BATCH_BYTES = 512 * 1024
# What Python needs for one small event beside its texts.
_EVENT_BYTES = 1024


def held_bytes(text: str) -> int:
    """Return the memory of a text. Python needs 1, 2 or 4 bytes for each character.

    Args:
        text: The text.

    Returns:
        The bytes.
    """
    return sys.getsizeof(text)


class Feed:
    """The last events of one topic. It is only for the event loop.

    An id is the random name of the feed and a number. So no id comes back after a restart, and an id of an older feed
    is never read as one of this feed.
    """

    def __init__(self) -> None:
        """Start an empty feed with a new name."""
        self.log_id = uuid4().hex
        # Each event with its memory and the moment when it came. ``None`` is an event that nobody may read any more.
        self._events: deque[tuple[dict[str, Any] | None, int, float]] = deque()
        # The memory of the events, in bytes.
        self.size = 0
        # When a phone last used the feed, on the monotonic clock.
        self.used_at = time.monotonic()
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

    def add(self, event: dict[str, Any], *texts: str) -> None:
        """Append an event.

        Args:
            event: The event with its ``type``. It gets its ``event_id`` here.
            *texts: Its long texts, which count for the size.
        """
        self.position += 1
        size = _EVENT_BYTES + sum(map(held_bytes, texts))
        self._events.append(({**event, "event_id": self.event_id()}, size, time.monotonic()))
        self.size += size
        while len(self._events) > MAX_EVENTS:
            self.forget_oldest()

    def forget_oldest(self) -> bool:
        """Forget the oldest event. A reader that is not that far then loads the chat again.

        Returns:
            False for an empty feed.
        """
        if not self._events:
            return False
        self.size -= self._events.popleft()[1]
        return True

    def chat_ids(self) -> set[str]:
        """Return the chats whose cards are in the events of the list."""
        return {event["chat"]["chat_id"] for event, _, _ in self._events if event is not None and "chat" in event}

    def forget_chat(self, chat_id: str) -> None:
        """Forget each card of a chat in the events of the list. The numbers of the other events stay.

        Args:
            chat_id: The chat.
        """
        for index, (event, size, came_at) in enumerate(self._events):
            if event is not None and "chat" in event and event["chat"]["chat_id"] == chat_id:
                self._events[index] = (None, 0, came_at)
                self.size -= size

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

    def read(self, position: int, since: float) -> tuple[list[dict[str, Any]], int] | None:
        """Return the next events after a number, as many as fit into one batch.

        Args:
            position: The number of the last event that the reader has.
            since: When the reader was paired, on the monotonic clock. No older event is for it.

        Returns:
            The events and the number of the last one, or ``None`` when the reader cannot have all of them.
        """
        first = self.position - len(self._events)
        if position < first or (position < self.position and self._events[position - first][2] <= since):
            return None
        batch: list[dict[str, Any]] = []
        size = 0
        for index in range(position - first, len(self._events)):
            event, needed, _ = self._events[index]
            if batch and (len(batch) >= BATCH_EVENTS or size + needed > BATCH_BYTES):
                break
            position += 1
            if event is not None:
                batch.append(event)
                size += needed
        return batch, position
