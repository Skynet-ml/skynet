"""Number the events of a chat or of the chat list, so that a phone can continue after a short break (SKY-1706)."""

from __future__ import annotations

import json
import sys
import time
from collections import deque
from collections.abc import Mapping, Sequence
from itertools import islice
from typing import Any
from uuid import uuid4

from ...remote_control.protocol import can_replay

MAX_EVENTS = 5_000
BATCH_EVENTS = 64
BATCH_BYTES = 512 * 1024
# What Python needs for one small event beside its texts.
_EVENT_BYTES = 1024
# The start of the JSON of an event that adds text, so that no other event is read.
_PIECES = ('{"event": "message_patch"', '{"event": "reasoning_patch"')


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

    def read(self, position: int, since: float) -> list[dict[str, Any]] | None:
        """Return all events after a number, with the text pieces that wait joined.

        Args:
            position: The number of the last event that the reader has.
            since: When the reader was paired, on the monotonic clock. No older event is for it.

        Returns:
            The events, or ``None`` when the reader cannot have all of them, or when they are more than a slow phone
            should read. It then needs the state of now.
        """
        first = self.position - len(self._events)
        if position < first or (position < self.position and self._events[position - first][2] <= since):
            return None
        waiting = islice(self._events, position - first, None)
        events = _joined([event for event, _, _ in waiting if event is not None])
        return events if can_replay(events) else None


def batch_of(events: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Take the first events that go out together.

    Args:
        events: What :meth:`Feed.read` returned, at least one event.

    Returns:
        The events and the number of the last one.
    """
    batch: list[dict[str, Any]] = []
    size = 0
    for event in events[:BATCH_EVENTS]:
        size += len(json.dumps(event, ensure_ascii=False))
        if batch and size > BATCH_BYTES:
            break
        batch.append(event)
    return batch, int(batch[-1]["event_id"].rpartition(":")[2])


def _joined(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join the pieces of one text that wait, so that a slow phone does not fall behind by thousands of events.

    Args:
        events: The events in order.

    Returns:
        The events. A joined one has the id of its last piece.
    """
    if len(events) < 2:
        return events
    found: list[dict[str, Any]] = []
    # The pieces of the text that is open: the event with its data, and its chunks.
    head: dict[str, Any] | None = None
    chunks: list[str] = []

    def close() -> None:
        """Write the open text as one event."""
        if head is not None and len(chunks) > 1:
            data = {**head, "data": {**head["data"], "chunk": "".join(chunks)}}
            found[-1] = {**found[-1], "data": json.dumps(data, ensure_ascii=False)}

    for event in events:
        piece = _text_piece(event)
        if piece is not None and head is not None and _same_text(head, piece):
            chunks.append(piece["data"]["chunk"])
            found[-1] = event
            continue
        close()
        found.append(event)
        head, chunks = piece, [piece["data"]["chunk"]] if piece is not None else []
    close()
    return found


def _text_piece(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """Read an event that only adds text to a reply or to the reasoning.

    Args:
        event: The event of a chat.

    Returns:
        Its data, or ``None`` for another event.
    """
    text = event.get("data")
    if event["type"] != "chat.event" or not isinstance(text, str) or not text.startswith(_PIECES):
        return None
    value = json.loads(text)
    return value if isinstance(value["data"], dict) and isinstance(value["data"].get("chunk"), str) else None


def _same_text(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Tell whether a piece continues a text.

    Args:
        first: The data of the first piece.
        second: The data of the next event.

    Returns:
        False for a piece that takes back a part of the text, and for one of another subagent or phase.
    """
    return (
        first["event"] == second["event"]
        and "replace" not in second["data"]
        and {**first["data"], "chunk": "", "replace": 0} == {**second["data"], "chunk": "", "replace": 0}
    )
