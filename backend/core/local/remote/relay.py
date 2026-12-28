"""Keep the connection of this computer to the relay, and pass encrypted texts over it (SKY-1706).

The relay is not trusted. Each input of it has a limit, and nothing here reads the content of a text. A connection
that breaks comes back with growing delays, and the encrypted sessions stay for a short time. :class:`Transport` is
all that this module knows about the server, so the tests use a fake one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

from ...remote_control.pairing import PairedPhone
from ...remote_control.protocol import MAX_PARTS, MAX_WIRE_BYTES

logger = logging.getLogger(__name__)

# ``unapproved``: the sign-in of this computer has no approval for phone control, or a person removed the computer.
RelayState = Literal["off", "connecting", "online", "offline", "unapproved"]
# The server sends a heartbeat after 20 silent seconds. A computer that misses two of them has no connection: a change
# of the network can leave the stream open with no data and no error.
SILENCE_SECONDS = 45.0
MAX_BATCH_BYTES = MAX_WIRE_BYTES
MAX_BATCH_TEXTS = 50
# What waits for one phone. The largest answer has 64 parts, which is 16 MB, and 4 MB can wait before it. A phone that
# reads slower than this loses its session.
MAX_UNSENT_BYTES = (MAX_PARTS + 16) * MAX_WIRE_BYTES
# What waits for all phones together, for example while the relay is away. The phone with the most loses its session.
MAX_ALL_UNSENT_BYTES = 3 * MAX_UNSENT_BYTES
_ROOM_BYTES = 1024 * 1024
_MAX_RECEIVERS = 20
_FIRST_DELAY = 1.0
_LAST_DELAY = 60.0
_STABLE_SECONDS = 60.0
_POST_TRIES = 5
# The code of the server for a phone that did not read enough yet, and its own time until the next try.
QUEUE_FULL = "remote.queue_full"
_FULL_RETRY_SECONDS = 5.0
# A phone that makes no room for this time loses its session.
_FULL_SECONDS = 60.0


# The server does not know this computer on this link, or thinks that phone control is off. A new proof helps.
UNPROVED_CODES = frozenset({"remote.computer_not_found", "remote.phone_control_off"})


class RelayError(Exception):
    """The relay refused a call or did not answer. ``code`` is a short word."""

    def __init__(self, code: str, *, final: bool = False) -> None:
        """Keep the code.

        Args:
            code: Such as ``unreachable``, ``unavailable`` or ``limit``.
            final: Whether the same call can never work.
        """
        super().__init__(code)
        self.code = code
        self.final = final


@dataclass(frozen=True)
class RemovedPhones:
    """Phones that a person removed on the web. The first frame of each connection is the full list.

    The transport gives the full list again each hour, also when it is empty: a connection can live for days, and the
    direct route refuses all commands without a list of the last 24 hours.
    """

    phone_ids: tuple[str, ...]


@dataclass(frozen=True)
class SessionWanted:
    """A phone asks for a new session. It has no signature, so it only makes the computer send a hello."""

    phone_id: str


@dataclass(frozen=True)
class PhonePresence:
    """The stream of a phone at the relay is open or not. It comes for each paired phone after a new connection."""

    phone_id: str
    connected: bool


@dataclass(frozen=True)
class PhoneText:
    """An encrypted text, or an answer of a handshake."""

    phone_id: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class PairingText:
    """A message of a phone for the offer that is open. ``phone_link_id`` is its sign-in, as the server knows it."""

    offer_id: str
    phone_link_id: str
    text: str = field(repr=False)


Frame = RemovedPhones | SessionWanted | PhonePresence | PhoneText | PairingText


# What a receiver id names: a paired phone by its id, or a phone that pairs by its sign-in.
Receiver = Literal["phone", "pairing"]


class Transport(Protocol):
    """The server, as the computer needs it (SKY-1700, SKY-1736). Each call raises :class:`RelayError`."""

    def frames(self) -> AsyncIterator[Frame]:
        """Prove the key of this computer, open the stream and read it until it ends.

        Yields:
            The frames. The first one is the full :class:`RemovedPhones`, which comes again at least each hour.
        """
        ...

    async def post(self, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Send texts to one receiver in this order, all of them or none. A text that comes again is no second one.

        Args:
            kind: What ``to`` names.
            to: The receiver.
            texts: The texts, at most 256 KB.

        Raises:
            RelayError: ``QUEUE_FULL`` when the phone must read first. A final error: the phone is gone.
        """
        ...

    async def open_offer(self, offer_id: str, offer: str) -> None:
        """Let the phones of the account read an offer. A new one ends the one before it.

        Args:
            offer_id: Names the offer.
            offer: Message 1.
        """
        ...

    async def close_offer(self, offer_id: str) -> None:
        """End an offer.

        Args:
            offer_id: The offer.
        """
        ...

    async def add_phone(self, phone: PairedPhone, phone_link_id: str) -> None:
        """Tell the server about a phone that the person allowed.

        Args:
            phone: The phone.
            phone_link_id: The one of its pairing message.
        """
        ...

    async def confirm_removed(self, phone_ids: Sequence[str]) -> None:
        """Say that this computer removed the phones.

        Args:
            phone_ids: The phones.
        """
        ...

    async def keep_phones(self, phone_ids: Sequence[str]) -> None:
        """Say which phones are paired here, so that the server removes each other one.

        Args:
            phone_ids: All phones.
        """
        ...

    async def turn_off(self) -> None:
        """Tell the server that the person turned phone control off here."""
        ...

    async def signal(self, signal: Mapping[str, Any]) -> None:
        """Ask the server for a push.

        Args:
            signal: A value of ``SIGNAL`` from the protocol module. It has no content of the chat.
        """
        ...


class RelayHost(Protocol):
    """What the connection needs from the bridge. All calls come on the event loop."""

    async def phones_removed(self, phone_ids: Sequence[str]) -> None:
        """Remove phones here. The computer confirms them after this.

        Args:
            phone_ids: The phones.
        """

    def paired_ids(self) -> list[str]:
        """Return the ids of all paired phones.

        Raises:
            LimitError: Nobody can read them now. An empty list would remove each phone at the server.
        """
        ...

    def relay_frame(self, frame: Frame) -> None:
        """Take a frame. It must not block.

        Args:
            frame: The frame.
        """

    def relay_overflow(self, phone_id: str) -> None:
        """End the session of a phone that does not read, or that the relay does not know.

        Args:
            phone_id: The phone.
        """

    def relay_changed(self) -> None:
        """Learn that the state of the connection is another one."""


class RelayConnection:
    """The one connection of this computer. All methods are for the event loop."""

    def __init__(self, transport: Transport, host: RelayHost, *, first_delay: float = _FIRST_DELAY) -> None:
        """Prepare the connection.

        Args:
            transport: The server.
            host: The bridge.
            first_delay: The first wait after an error. Tests make it short.
        """
        self.transport = transport
        self._host = host
        self._first_delay = first_delay
        self.state: RelayState = "off"
        # On the monotonic clock: when the connection was lost.
        self.lost_at: float | None = None
        self._online = asyncio.Event()
        self._again = asyncio.Event()
        self._waiting: OrderedDict[tuple[Receiver, str], deque[str]] = OrderedDict()
        self._sizes: dict[tuple[Receiver, str], int] = {}
        self._news = asyncio.Event()
        self._sent = asyncio.Event()
        self._posting: tuple[Receiver, str] | None = None
        # The receivers with a full mailbox: when the next try comes, and since when nothing went through.
        self._full: dict[tuple[Receiver, str], tuple[float, float]] = {}

    async def run(self) -> None:
        """Stay connected until the task is cancelled."""
        sender = asyncio.create_task(self._send_all())
        failures = 0
        try:
            while True:
                if self.state != "unapproved":
                    # Else the screen would lose the reason at each try.
                    self._set("connecting")
                started = time.monotonic()
                code = "ended"
                try:
                    await self._read()
                except RelayError as error:
                    code = error.code
                except Exception as error:
                    # Without the text: an error of a parser can quote what the relay sent.
                    code = type(error).__name__
                self._online.clear()
                self._set("unapproved" if code == "desktop.scope_missing" else "offline")
                # A server that ends each connection at once must not get a new one at once.
                failures = 0 if time.monotonic() - started >= _STABLE_SECONDS else failures + 1
                logger.info("The connection to the relay ended (%s)", code)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self._delay(failures)):
                        await self._again.wait()
                        failures = 0
                self._again.clear()
        finally:
            sender.cancel()
            self._online.clear()
            self._waiting.clear()
            self._sizes.clear()
            self._full.clear()
            self._set("off")

    def retry(self) -> None:
        """Try to connect now, because the person approved this computer. Nothing changes while it is connected."""
        if self.state not in ("off", "online"):
            # Also during a try, which can still use the old sign-in.
            self._set("connecting")
            self._again.set()

    def _delay(self, failures: int) -> float:
        """Return how long to wait before the next try.

        Args:
            failures: The number of short connections in a row.

        Returns:
            Seconds that grow, with a random part, so that not all computers come back together.
        """
        most = min(_LAST_DELAY, self._first_delay * 2 ** min(failures, 10))
        return most * (0.5 + random.random() / 2)

    def _set(self, state: RelayState) -> None:
        """Keep the state, and tell the bridge about a change.

        Args:
            state: The state now.
        """
        if state == self.state:
            return
        if state == "online":
            self.lost_at = None
        elif self.state == "online":
            self.lost_at = time.monotonic()
        self.state = state
        self._host.relay_changed()

    async def _read(self) -> None:
        """Read one connection to its end. Nothing passes before the full list of removed phones."""
        frames = self.transport.frames()
        async with aclosing(cast(AsyncGenerator[Frame], frames)) as stream:
            async for frame in stream:
                if isinstance(frame, RemovedPhones):
                    await self._host.phones_removed(frame.phone_ids)
                    if frame.phone_ids:
                        await self.transport.confirm_removed(frame.phone_ids)
                    if not self._online.is_set():
                        await self.transport.keep_phones(self._host.paired_ids())
                        self._online.set()
                        # A retry that came during this try is done, so it must not skip a later wait.
                        self._again.clear()
                        self._set("online")
                elif self._online.is_set():
                    self._host.relay_frame(frame)
                    # A stream with many frames at once must not hold the event loop.
                    await asyncio.sleep(0)

    def send(self, kind: Receiver, to: str, texts: Sequence[str]) -> None:
        """Put texts in the queue of a receiver.

        Args:
            kind: What ``to`` names.
            to: The phone or the pairing.
            texts: The texts, in order.
        """
        key: tuple[Receiver, str] = (kind, to)
        size = sum(len(text) for text in texts)
        if self._sizes.get(key, 0) + size > MAX_UNSENT_BYTES or (
            key not in self._waiting and len(self._waiting) >= _MAX_RECEIVERS
        ):
            self._give_up(kind, to)
            return
        self._waiting.setdefault(key, deque()).extend(texts)
        self._sizes[key] = self._sizes.get(key, 0) + size
        while sum(self._sizes.values()) > MAX_ALL_UNSENT_BYTES:
            self._give_up(*max(self._sizes, key=lambda other: self._sizes[other]))
        self._news.set()

    def _give_up(self, kind: Receiver, to: str) -> None:
        """Drop what waits for a receiver, and end the session of a phone: it sees a gap as an attack.

        Args:
            kind: What ``to`` names.
            to: The phone or the pairing.
        """
        self.forget(kind, to)
        if kind == "phone":
            self._host.relay_overflow(to)

    def forget(self, kind: Receiver, to: str) -> None:
        """Drop what waits for a receiver.

        Args:
            kind: What ``to`` names.
            to: The phone or the pairing.
        """
        self._waiting.pop((kind, to), None)
        self._sizes.pop((kind, to), None)
        self._full.pop((kind, to), None)
        if self._posting == (kind, to):
            # What goes out now does not come back into the queue.
            self._posting = None
        self._wake_waiters()

    async def has_room(self, phone_id: str) -> None:
        """Wait until most texts of a phone went out.

        Args:
            phone_id: The phone.
        """
        while self._sizes.get(("phone", phone_id), 0) > _ROOM_BYTES:
            await self._sent.wait()

    async def sent(self, kind: Receiver, to: str) -> None:
        """Wait until nothing waits for a receiver.

        Args:
            kind: What ``to`` names.
            to: The receiver.
        """
        while (kind, to) in self._waiting or self._posting == (kind, to):
            await self._sent.wait()

    def _wake_waiters(self) -> None:
        """Let each waiter of :meth:`has_room` look again."""
        self._sent.set()
        self._sent = asyncio.Event()

    def _take_batch(self) -> tuple[Receiver, str, list[str]] | None:
        """Take the next texts of one receiver, as many as fit. The receivers take turns.

        Returns:
            The receiver and its texts, or ``None`` when nothing can go out now.
        """
        now = time.monotonic()
        key = next((key for key in self._waiting if self._full.get(key, (0.0, 0.0))[0] <= now), None)
        if key is None:
            return None
        waiting = self._waiting[key]
        texts = [waiting.popleft()]
        size = len(texts[0])
        while waiting and len(texts) < MAX_BATCH_TEXTS and size + len(waiting[0]) <= MAX_BATCH_BYTES:
            size += len(waiting[0])
            texts.append(waiting.popleft())
        self._sizes[key] -= size
        if waiting:
            self._waiting.move_to_end(key)
        else:
            del self._waiting[key]
            del self._sizes[key]
        self._wake_waiters()
        return *key, texts

    async def _send_all(self) -> None:
        """Post the queued texts one batch after the other, so that the order stays."""
        while True:
            await self._online.wait()
            batch = self._take_batch()
            if batch is None:
                self._news.clear()
                next_try = min((until for until, _ in self._full.values()), default=None)
                try:
                    async with asyncio.timeout(None if next_try is None else max(0.0, next_try - time.monotonic())):
                        await self._news.wait()
                except TimeoutError:
                    pass
                continue
            kind, to, texts = batch
            key = self._posting = (kind, to)
            error = await self._post(kind, to, texts)
            is_wanted, self._posting = self._posting == key, None
            if is_wanted:
                self._posted(key, texts, error)
            self._wake_waiters()

    def _posted(self, key: tuple[Receiver, str], texts: list[str], error: RelayError | None) -> None:
        """Go on after a batch.

        Args:
            key: The receiver.
            texts: The batch.
            error: Why it did not arrive.
        """
        now = time.monotonic()
        since = self._full.pop(key, (now, now))[1]
        if error is None:
            return
        if error.code != QUEUE_FULL or now - since >= _FULL_SECONDS:
            self._give_up(*key)
            return
        # The other receivers do not wait for this one.
        self._full[key] = now + _FULL_RETRY_SECONDS, since
        self._waiting.setdefault(key, deque()).extendleft(reversed(texts))
        self._sizes[key] = self._sizes.get(key, 0) + sum(map(len, texts))

    async def _post(self, kind: Receiver, to: str, texts: list[str]) -> RelayError | None:
        """Post one batch, and try again after an error that can pass.

        Args:
            kind: What ``to`` names.
            to: The receiver.
            texts: The texts.

        Returns:
            ``None`` when it arrived, else the last error.
        """
        last = RelayError("unreachable")
        for failures in range(_POST_TRIES):
            await self._online.wait()
            try:
                await self.transport.post(kind, to, texts)
                return None
            except RelayError as error:
                logger.info("The relay did not take a batch (%s)", error.code)
                last = error
            except Exception as error:
                # One task sends for all phones, so an error that nobody expected must not end it.
                logger.warning("A batch for the relay failed (%s)", type(error).__name__)
                last = RelayError("unreachable")
            if last.final or last.code == QUEUE_FULL:
                return last
            await asyncio.sleep(self._delay(failures))
        return last


class RelayLink:
    """The way to one phone through the relay."""

    route: Literal["relay", "direct"] = "relay"

    def __init__(self, relay: RelayConnection, phone_id: str) -> None:
        """Name the phone.

        Args:
            relay: The connection.
            phone_id: The phone.
        """
        self._relay = relay
        self._phone_id = phone_id
        self._is_open = True

    def send(self, texts: Sequence[str]) -> None:
        """Send texts in this order.

        Args:
            texts: The texts.
        """
        if self._is_open:
            self._relay.send("phone", self._phone_id, texts)

    async def has_room(self) -> None:
        """Wait until the relay took most of what waits."""
        await self._relay.has_room(self._phone_id)

    def close(self) -> None:
        """Send nothing more. The connection to the relay stays for the other phones."""
        self._is_open = False
