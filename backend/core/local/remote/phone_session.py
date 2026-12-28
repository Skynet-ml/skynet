"""Keep one encrypted session with one phone over one connection (SKY-1706).

The session reads the signed commands, sends the results, and sends the events of the chat and of the list that the
phone follows. It reads the events from the feeds with its own place, so a slow phone holds no copy of them. All
methods are for the event loop, except :meth:`PhoneSession.end_now`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from ...remote_control.pairing import PairedPhone, RemoteControlError
from ...remote_control.protocol import Code, ComputerChannel, Result
from ...remote_control.session import Session
from .feed import Feed, batch_of
from .policy import ChatMissingError, Limits
from .topics import SNAPSHOT_MARK, Topics

logger = logging.getLogger(__name__)

Route = Literal["relay", "direct"]
# What handlers may put aside for a phone that reads slowly.
MAX_PUSHED = 1_000
MAX_PUSHED_CHARS = 4 * 1024 * 1024


class PhoneLink(Protocol):
    """One way to a phone. It carries only encrypted texts."""

    route: Route

    def send(self, texts: Sequence[str]) -> None:
        """Send texts in this order, without a wait. Above its limit, the link ends.

        Args:
            texts: The texts.
        """

    async def has_room(self) -> None:
        """Wait until the phone read most of what was sent."""

    def close(self) -> None:
        """End the link."""


class PhoneSession:
    """One open session."""

    def __init__(
        self,
        phone: PairedPhone,
        link: PhoneLink,
        session: Session,
        channel: ComputerChannel,
        topics: Topics,
        on_end: Callable[[PhoneSession], None],
        limits_shown: Callable[[Limits], dict[str, Any]],
        limits_now: Callable[[], Limits],
        events_from: float,
        visible: Callable[[Any], Awaitable[Any]],
        is_cut: Callable[[PhoneSession], bool],
    ) -> None:
        """Start a session after a correct handshake.

        Args:
            phone: The phone.
            link: The way to it.
            session: The encryption.
            channel: Reads commands and makes the messages.
            topics: The chats.
            on_end: Called one time when the session ends.
            limits_shown: Writes the limits for the phone.
            limits_now: Returns the limits now.
            events_from: When the phone was paired, on the monotonic clock. It gets no older event.
            visible: Leaves out what the phone may not see at this moment. After it, the send must not wait.
            is_cut: Tells immediately before each batch of events that this session must not get it.
        """
        self.phone = phone
        self.link = link
        self.since = datetime.now(UTC)
        self.shown_limits = limits_shown
        self._limits_now = limits_now
        self._events_from = events_from
        self._visible = visible
        self._is_cut = is_cut
        self.chat_id: str | None = None
        # The moment when the relay said that the phone left, on the monotonic clock.
        self.lost_at: float | None = None
        self._chat_position = 0
        self._list_position: int | None = None
        self._session = session
        self._channel = channel
        self._topics = topics
        self._on_end = on_end
        self._pushed: deque[tuple[dict[str, Any], int]] = deque()
        self._pushed_chars = 0
        self._news = asyncio.Event()
        self._ended = asyncio.Event()
        self.is_open = True
        topics.followers.add(self)
        self._pump = asyncio.get_running_loop().create_task(self._send_events())

    @property
    def follows_list(self) -> bool:
        """Return whether the phone follows the chat list."""
        return self.is_open and self._list_position is not None

    @property
    def channel(self) -> ComputerChannel:
        """Return the reader of the commands."""
        return self._channel

    def end_now(self) -> None:
        """Delete the keys at once, from any thread. Nothing can go in or out after this."""
        self._session.close()

    def end(self) -> None:
        """End the session and its connection."""
        if not self.is_open:
            return
        self.is_open = False
        self._ended.set()
        self._session.close()
        self._topics.followers.discard(self)
        if self._pump is not asyncio.current_task():
            self._pump.cancel()
        self.link.close()
        self._on_end(self)

    def is_expired(self) -> bool:
        """Tell whether the 24 hours of the keys are over."""
        return self._session.is_expired()

    def send_ready(self, limits: Mapping[str, Any], app_version: str) -> None:
        """Send the first message.

        Args:
            limits: The limits as the phone gets them.
            app_version: The version of the app.
        """
        self._send(lambda: self._channel.ready(limits, app_version))

    def send_result(self, command_id: str, command_type: str, result: Result) -> None:
        """Send the answer to a command.

        Args:
            command_id: The id of the command.
            command_type: Its name.
            result: The answer. When it does not fit into the contract, the phone gets a failure.
        """
        if not self.is_open:
            return
        try:
            texts = self._channel.result(command_id, command_type, result)
        except RemoteControlError as error:
            if error.code not in (Code.MALFORMED, Code.TOO_LARGE):
                self.end()
                return
            logger.warning("The answer to %s does not fit into the contract (%s)", command_type, error.code)
            small = Result(Code.FAILED, reason="too_large" if error.code == Code.TOO_LARGE else "bad_answer")
            self._send(lambda: self._channel.result(command_id, command_type, small))
            return
        self.link.send(texts)

    def _send(self, make: Callable[[], list[str]]) -> None:
        """Encrypt and send one message. Both happen with no wait in between, so the order stays.

        Args:
            make: Makes the texts.
        """
        if not self.is_open:
            return
        try:
            self.link.send(make())
        except RemoteControlError as error:
            logger.info("A session with a phone ended (%s)", error.code)
            self.end()

    def push(self, events: Sequence[Mapping[str, Any]]) -> None:
        """Send events of a handler, such as terminal output, after the ones before them.

        Args:
            events: The events. A phone that does not read them loses its session.
        """
        for event in events:
            size = len(json.dumps(event, ensure_ascii=False, default=str))
            self._pushed.append((dict(event), size))
            self._pushed_chars += size
        if len(self._pushed) > MAX_PUSHED or self._pushed_chars > MAX_PUSHED_CHARS:
            self.end()
        self.wake()

    async def has_room(self) -> None:
        """Wait until the phone read most of what was sent, or until the session ended."""
        waits = {asyncio.create_task(self.link.has_room()), asyncio.create_task(self._ended.wait())}
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()

    def wake(self) -> None:
        """Look for new events."""
        self._news.set()

    def follow_chat(self, chat_id: str | None, position: int = 0) -> None:
        """Follow a chat from a place in its feed, and leave the one before.

        Args:
            chat_id: The chat, or ``None`` for none.
            position: The number of the last event that the phone has.
        """
        self.chat_id, self._chat_position = chat_id, position
        self.wake()

    def lose_chat(self) -> None:
        """End the view of a chat that the phone may not see any more, and let the phone delete its text."""
        if self.chat_id is not None:
            gone = self.chat_id
            self.follow_chat(None)
            self.push([{"type": "chat.removed", "chat_id": gone}])

    def can_continue(self, feed: Feed, position: int) -> bool:
        """Tell whether the phone gets the events after a place, or needs the state of now.

        Args:
            feed: The feed of a chat or of the list.
            position: The number of the last event that the phone has.
        """
        return feed.read(position, self._events_from) is not None

    def follow_list(self, position: int | None) -> None:
        """Follow the chat list from a place in its feed.

        Args:
            position: The number of the last event that the phone has. ``None`` stops.
        """
        self._list_position = position
        self.wake()

    async def _send_events(self) -> None:
        """Send new events until the session ends."""
        try:
            while self.is_open:
                await self._news.wait()
                self._news.clear()
                while self.is_open and await self._send_batch():
                    await self.link.has_room()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # The phone cannot trust a session with a gap, so it starts a new one.
            logger.warning("The events of a phone session failed (%s)", type(error).__name__)
            self.end()

    async def _send_batch(self) -> bool:
        """Send the next events of each source.

        Returns:
            Whether there can be more.
        """
        batch: list[dict[str, Any]] = []
        while self._pushed and len(batch) < 64:
            event, size = self._pushed.popleft()
            self._pushed_chars -= size
            batch.append(event)
        if self._list_position is not None:
            batch += await self._list_events(self._list_position)
        if self.chat_id is not None:
            batch += await self._chat_events(self.chat_id)
        if not batch:
            return False
        # The one place where events go out, also those of a handler. An event can be older than a limit.
        shown = await self._visible(batch)
        # After the last wait, so that no event goes out late.
        if shown and not self._is_cut(self):
            self._send(lambda: self._channel.events(shown))
        return True

    async def _list_events(self, position: int) -> list[dict[str, Any]]:
        """Read the next events of the list.

        Args:
            position: The place of this session.

        Returns:
            The events. When some are gone, the phone gets the whole list.
        """
        feed = self._topics.list_feed
        waiting = feed.read(position, self._events_from)
        if waiting is not None:
            if not waiting:
                self._list_position = feed.position
                return []
            events, self._list_position = batch_of(waiting)
            return events
        snapshot = await self._topics.chat_list(self._limits_now())
        self._list_position = self._topics.list_feed.find(snapshot["last_event_id"])
        return [{"type": "list.snapshot", "snapshot": snapshot}]

    async def _chat_events(self, chat_id: str) -> list[dict[str, Any]]:
        """Read the next events of the followed chat.

        Args:
            chat_id: The chat.

        Returns:
            The events, or a snapshot when the chat has new messages or when some events are gone.
        """
        feed = self._topics.chat_feed(chat_id)
        waiting = feed.read(self._chat_position, self._events_from)
        if waiting is not None and all(event["type"] != SNAPSHOT_MARK for event in waiting):
            if not waiting:
                self._chat_position = feed.position
                return []
            events, self._chat_position = batch_of(waiting)
            # The contract gives an answer no id.
            return [
                {name: value for name, value in event.items() if name != "event_id"}
                if event["type"] == "chat.answered"
                else event
                for event in events
            ]
        try:
            snapshot, position = await self._topics.snapshot(chat_id)
        except ChatMissingError:
            snapshot = None
        if self.chat_id != chat_id:
            # The phone followed another chat in the meantime.
            return []
        if snapshot is None:
            self.follow_chat(None)
            return [{"type": "chat.removed", "chat_id": chat_id}]
        self._chat_position = position
        return [{"type": "chat.snapshot", "snapshot": snapshot}]
