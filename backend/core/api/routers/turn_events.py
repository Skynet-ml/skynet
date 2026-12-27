"""The event log of a chat turn that runs with no client, and the route that joins the turn.

The turn's task writes each event to the turn's log, and every client only
follows that log. The contract for a client:

* An event's SSE ``id`` is ``<log_id>:<n>``. ``n`` starts at 1 and grows by 1.
  ``log_id`` is random for each log, so a new one means that the chat has to
  load again and that its events start from the first one.
* ``turn_end`` is the last event. The turn's reply is saved and charged then.
  A stream that ends without it lost only its connection: join again with the
  last id.
* 410 means that the log cannot give every event after that id. Read the
  stored chat then.

The logs are in Redis when ``REDIS_URL`` is set, so every API process can
follow a turn that another one runs. Else they are in this process's memory.
A failure of Redis ends only the log and never the turn. No log line names the
content of an event.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import sys
import time
import weakref
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, NamedTuple, Protocol

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException
from redis import asyncio as aioredis
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ...config import settings
from ...service_gateway.agents.chat_stop import server_stops
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ._helpers import SSE_KEEPALIVE_SECONDS
from .agent_history import is_steer
from .late_subagents import AUTHOR_KEY, author_mark

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The last event of every log. Only :class:`TurnLog` writes it.
TURN_END = "event: turn_end\ndata: {}\n\n"
_KEEP_ALIVE = ": keep-alive\n\n"
_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}

# How long a client can still read a turn that ended.
KEEP_SECONDS = 15 * 60
# The writer renews its log this often. A log that nobody renews for LEASE_SECONDS lost its process.
BEAT_SECONDS = 5.0
LEASE_SECONDS = 20
# As for the log: a follower whose process died counts for this long.
FOLLOWER_BEAT_SECONDS = 5.0
FOLLOWER_SECONDS = 15
# The oldest events leave a log above either limit. One tool result can be large, so a count alone is no limit.
MAX_EVENTS = 50_000
MAX_CHARS = 16_000_000
# What all logs of the memory store hold together, in bytes. Python needs up to 4 bytes for each character.
MAX_MEMORY_BYTES = 32 * 1024 * 1024
# One write or read takes at most this much, so a long backlog does not need one long command.
_BATCH_EVENTS = 200
_BATCH_CHARS = 1_000_000
# The events that wait for a client of the turn's own process. A client that reads too slowly joins again.
_MAX_WAITING_EVENTS = 5_000
# A read returns after this time without an event, so a follower sees that the writer died.
_READ_SECONDS = 2.0
# A Redis that needs longer ends the log.
_REDIS_SECONDS = 2.0
# A store that is down can come back with a log that misses events, so its delete is tried again this often.
_DROP_SECONDS = 0.5


class Entry(NamedTuple):
    """One event of a log: its number, and its SSE text without the id."""

    n: int
    text: str


class LogState(NamedTuple):
    """What a log holds now. ``first`` and ``last`` are 0 while it has no event."""

    log_id: str
    first: int
    last: int
    ended: bool


class TurnLogStore(Protocol):
    """Where the logs and the followers of the turns are. Every method can raise when the store fails."""

    async def create(self, turn_id: str, log_id: str) -> None:
        """Start an empty log in place of an older one of the turn.

        Args:
            turn_id: The turn.
            log_id: The new log.
        """

    async def write(self, turn_id: str, log_id: str, entries: list[Entry], first: int, ended: bool) -> None:
        """Add entries, drop the ones before ``first``, and renew the log; ``ended`` starts its last KEEP_SECONDS.

        Args:
            turn_id: The turn.
            log_id: The log.
            entries: The new events.
            first: The oldest event to keep.
            ended: Whether the last event is in ``entries``.
        """

    async def drop(self, turn_id: str) -> None:
        """Delete a log that misses events.

        Args:
            turn_id: The turn.
        """

    async def state(self, turn_id: str) -> LogState | None:
        """Return what the log holds, or ``None`` when there is none or its writer died.

        Args:
            turn_id: The turn.

        Returns:
            The state, or ``None``.
        """

    async def read(self, turn_id: str, after: int) -> list[Entry]:
        """Return the next entries after a number. Wait a short time for one, and return none after it.

        Args:
            turn_id: The turn.
            after: The number.

        Returns:
            The entries; none after a short wait.
        """

    async def follow(self, turn_id: str, follower: str) -> None:
        """Count a follower for the next FOLLOWER_SECONDS.

        Args:
            turn_id: The turn.
            follower: The follower's random id.
        """

    async def unfollow(self, turn_id: str, follower: str) -> None:
        """Count a follower no more.

        Args:
            turn_id: The turn.
            follower: The follower.
        """

    async def followers(self, turn_id: str) -> int:
        """Return how many followers count now.

        Args:
            turn_id: The turn.

        Returns:
            Their number.
        """


class RedisTurnLogs:
    """Logs that every API process shares. A log is one stream, with the entry ``<n>-0`` for the event ``n``."""

    def __init__(self, client: aioredis.Redis) -> None:
        """Bind the store.

        Args:
            client: The client, which decodes its answers. Its socket timeout is longer than a waiting read.
        """
        self._client: Any = client

    @staticmethod
    def _keys(turn_id: str) -> tuple[str, str, str]:
        """Return the keys of a turn.

        Args:
            turn_id: The turn.

        Returns:
            Its stream, the ``log_id`` that its writer renews, and its followers.
        """
        base = f"skynet:turn:{turn_id}"
        return f"{base}:events", f"{base}:log", f"{base}:followers"

    async def create(self, turn_id: str, log_id: str) -> None:
        """Start an empty log in place of an older one of the turn.

        Args:
            turn_id: The turn.
            log_id: The new log.
        """
        events, log, _ = self._keys(turn_id)
        async with asyncio.timeout(_REDIS_SECONDS), self._client.pipeline() as pipe:
            await pipe.delete(events).set(log, log_id, ex=LEASE_SECONDS).execute()

    async def write(self, turn_id: str, log_id: str, entries: list[Entry], first: int, ended: bool) -> None:
        """Add entries, drop the ones before ``first``, and renew the log.

        Args:
            turn_id: The turn.
            log_id: The log.
            entries: The new events.
            first: The oldest event to keep.
            ended: Whether the last event is in ``entries``.
        """
        events, log, _ = self._keys(turn_id)
        async with asyncio.timeout(_REDIS_SECONDS), self._client.pipeline() as pipe:
            for entry in entries:
                pipe.xadd(events, {"e": entry.text}, id=f"{entry.n}-0")
            if entries and first > 1:
                pipe.xtrim(events, minid=f"{first}-0", approximate=False)
            # Also while the turn runs, so the events of a process that dies do not stay.
            pipe.expire(events, KEEP_SECONDS)
            await pipe.set(log, log_id, ex=KEEP_SECONDS if ended else LEASE_SECONDS).execute()

    async def drop(self, turn_id: str) -> None:
        """Delete a log.

        Args:
            turn_id: The turn.
        """
        async with asyncio.timeout(_REDIS_SECONDS):
            await self._client.delete(*self._keys(turn_id)[:2])

    async def state(self, turn_id: str) -> LogState | None:
        """Read what a log holds in one step, so its parts fit together.

        Args:
            turn_id: The turn.

        Returns:
            The state, or ``None``.
        """
        events, log, _ = self._keys(turn_id)
        async with asyncio.timeout(_REDIS_SECONDS), self._client.pipeline() as pipe:
            log_id, first, last = await pipe.get(log).xrange(events, count=1).xrevrange(events, count=1).execute()
        if log_id is None:
            return None
        if not last:
            return LogState(log_id, 0, 0, False)
        return LogState(log_id, _number(first[0][0]), _number(last[0][0]), last[0][1]["e"] == TURN_END)

    async def read(self, turn_id: str, after: int) -> list[Entry]:
        """Return the next entries after a number.

        Args:
            turn_id: The turn.
            after: The number.

        Returns:
            The entries; none after a short wait.
        """
        events = self._keys(turn_id)[0]
        found = await self._client.xread({events: f"{after}-0"}, count=_BATCH_EVENTS, block=round(_READ_SECONDS * 1000))
        return [Entry(_number(key), fields["e"]) for _, rows in found or () for key, fields in rows]

    async def follow(self, turn_id: str, follower: str) -> None:
        """Count a follower for the next FOLLOWER_SECONDS.

        Args:
            turn_id: The turn.
            follower: The follower's random id.
        """
        key, now = self._keys(turn_id)[2], time.time()
        async with asyncio.timeout(_REDIS_SECONDS), self._client.pipeline() as pipe:
            pipe.zremrangebyscore(key, "-inf", now)
            await pipe.zadd(key, {follower: now + FOLLOWER_SECONDS}).expire(key, FOLLOWER_SECONDS).execute()

    async def unfollow(self, turn_id: str, follower: str) -> None:
        """Count a follower no more.

        Args:
            turn_id: The turn.
            follower: The follower.
        """
        async with asyncio.timeout(_REDIS_SECONDS):
            await self._client.zrem(self._keys(turn_id)[2], follower)

    async def followers(self, turn_id: str) -> int:
        """Return how many followers count now.

        Args:
            turn_id: The turn.

        Returns:
            Their number.
        """
        async with asyncio.timeout(_REDIS_SECONDS):
            return await self._client.zcount(self._keys(turn_id)[2], time.time(), "+inf")


def _number(stream_id: str) -> int:
    """Return the event number of a Redis stream id.

    Args:
        stream_id: The id, ``<n>-0``.

    Returns:
        ``n``.
    """
    return int(stream_id.partition("-")[0])


@dataclass(eq=False)
class _MemoryLog:
    """One log in this process. Its numbers have no gap, so an entry's place follows from the first one."""

    log_id: str
    entries: list[Entry] = field(default_factory=list)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    followers: dict[str, float] = field(default_factory=dict)
    size: int = 0
    ended: bool = False

    def drop_oldest(self, count: int) -> None:
        """Forget the oldest entries.

        Args:
            count: How many.
        """
        self.size -= sum(sys.getsizeof(entry.text) for entry in self.entries[:count])
        del self.entries[:count]


class MemoryTurnLogs:
    """Logs of one process, for a server without Redis."""

    def __init__(self) -> None:
        """Start with no log."""
        self._logs: dict[str, _MemoryLog] = {}

    async def create(self, turn_id: str, log_id: str) -> None:
        """Start an empty log in place of an older one of the turn.

        Args:
            turn_id: The turn.
            log_id: The new log.
        """
        self._logs[turn_id] = _MemoryLog(log_id)

    async def write(self, turn_id: str, log_id: str, entries: list[Entry], first: int, ended: bool) -> None:
        """Add entries and drop the ones before ``first``. A log needs no renewal: it dies with its writer.

        Args:
            turn_id: The turn.
            log_id: The log.
            entries: The new events.
            first: The oldest event to keep.
            ended: Whether the last event is in ``entries``.
        """
        log = self._logs[turn_id]
        async with log.changed:
            log.entries.extend(entries)
            log.size += sum(sys.getsizeof(entry.text) for entry in entries)
            if log.entries:
                log.drop_oldest(max(0, first - log.entries[0].n))
            log.changed.notify_all()
        log.ended = ended
        self._fit()
        if ended:
            asyncio.get_running_loop().call_later(KEEP_SECONDS, self._forget, turn_id, log)

    def _fit(self) -> None:
        """Forget the oldest events until all logs fit into the memory limit: first of an ended turn, then of the largest.

        A client that still needs one of them gets 410, as for each other event that is gone.
        """
        while sum(log.size for log in self._logs.values()) > MAX_MEMORY_BYTES:
            long = [log for log in self._logs.values() if len(log.entries) > 1]
            if not long:
                return
            log = max(long, key=lambda one: (one.ended, one.size))
            log.drop_oldest(max(1, len(log.entries) // 8))

    def _forget(self, turn_id: str, log: _MemoryLog) -> None:
        """Delete a log, unless a newer one took its place.

        Args:
            turn_id: The turn.
            log: The log.
        """
        if self._logs.get(turn_id) is log:
            del self._logs[turn_id]

    async def drop(self, turn_id: str) -> None:
        """Delete a log.

        Args:
            turn_id: The turn.
        """
        self._logs.pop(turn_id, None)

    async def state(self, turn_id: str) -> LogState | None:
        """Return what a log holds.

        Args:
            turn_id: The turn.

        Returns:
            The state, or ``None``.
        """
        log = self._logs.get(turn_id)
        if log is None:
            return None
        if not log.entries:
            return LogState(log.log_id, 0, 0, False)
        last = log.entries[-1]
        return LogState(log.log_id, log.entries[0].n, last.n, last.text == TURN_END)

    async def read(self, turn_id: str, after: int) -> list[Entry]:
        """Return the next entries after a number.

        Args:
            turn_id: The turn.
            after: The number.

        Returns:
            The entries; none after a short wait.
        """
        log = self._logs.get(turn_id)
        if log is None:
            return []
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_READ_SECONDS), log.changed:
                await log.changed.wait_for(lambda: log.entries and log.entries[-1].n > after)
        start = max(0, after + 1 - log.entries[0].n) if log.entries else 0
        return log.entries[start : start + _BATCH_EVENTS]

    async def follow(self, turn_id: str, follower: str) -> None:
        """Count a follower for the next FOLLOWER_SECONDS.

        Args:
            turn_id: The turn.
            follower: The follower's random id.
        """
        if (log := self._logs.get(turn_id)) is not None:
            log.followers[follower] = time.monotonic() + FOLLOWER_SECONDS

    async def unfollow(self, turn_id: str, follower: str) -> None:
        """Count a follower no more.

        Args:
            turn_id: The turn.
            follower: The follower.
        """
        if (log := self._logs.get(turn_id)) is not None:
            log.followers.pop(follower, None)

    async def followers(self, turn_id: str) -> int:
        """Return how many followers count now.

        Args:
            turn_id: The turn.

        Returns:
            Their number.
        """
        log = self._logs.get(turn_id)
        return 0 if log is None else sum(until > time.monotonic() for until in log.followers.values())


_store: TurnLogStore | None = None


def turn_log_store() -> TurnLogStore:
    """Return this process's store, built once from the settings.

    Returns:
        The Redis store, or the memory store when ``REDIS_URL`` is not set.
    """
    global _store
    if _store is None:
        # Not the rate limiter's client: that one blocks the event loop, and it gives up before a read can wait.
        _store = (
            RedisTurnLogs(
                aioredis.Redis.from_url(
                    settings.redis_url,
                    socket_connect_timeout=_REDIS_SECONDS,
                    socket_timeout=_READ_SECONDS + _REDIS_SECONDS,
                    decode_responses=True,
                )
            )
            if settings.redis_url
            else MemoryTurnLogs()
        )
    return _store


def uses_turn_log(detach: bool, *, followed: bool = False) -> bool:
    """Decide if a turn runs without its client and writes a log. No other place decides it.

    Args:
        detach: Whether the client asked for it.
        followed: Whether phone control follows the local turn.

    Returns:
        True for a hosted turn whose client asked, and for a local turn while phone control is on. Each other local
        turn ends with its client.
    """
    return followed if settings.local_mode else detach


async def follower_count(turn_id: str) -> int:
    """Count the clients that follow a turn now, on every API process.

    Args:
        turn_id: The turn.

    Returns:
        The number. A client whose process died counts for up to FOLLOWER_SECONDS. 0 when Redis does not answer.
    """
    try:
        return await turn_log_store().followers(turn_id)
    except Exception as error:
        logger.warning("Could not count the followers of a chat turn: %s", type(error).__name__)
        return 0


# The event loop keeps only weak references to its tasks.
_DROPPING: set[asyncio.Task[None]] = set()


class TurnLog:
    """The writer of one turn's log. The turn never waits for the store."""

    def __init__(self, turn_id: str) -> None:
        """Prepare the log. :meth:`write` creates it in the store.

        Args:
            turn_id: The turn.
        """
        self.log_id = secrets.token_hex(8)
        self._turn_id = turn_id
        self._store = turn_log_store()
        self._last = 0
        self._pending: deque[Entry] = deque()
        self._pending_chars = 0
        self._wake = asyncio.Event()
        # The sizes of the stored entries, the oldest first.
        self._kept: deque[int] = deque()
        self._kept_chars = 0
        self._failed = False
        self._created = asyncio.Event()
        self._client: asyncio.Queue[Entry] | None = None
        # The memory of what waits for the client, in bytes.
        self._client_size = 0
        # Since when the oldest waiting event is there.
        self.waits_since = 0.0

    def append(self, text: str) -> None:
        """Add the turn's next event.

        Args:
            text: The event's SSE text, without an id.
        """
        self._last += 1
        entry = Entry(self._last, text)
        if self._client is not None:
            if self._client.full():
                self._client = None
            else:
                if self._client.empty():
                    self.waits_since = time.monotonic()
                self._client.put_nowait(entry)
                self._client_size += sys.getsizeof(text)
                if self in _WINDOWS:
                    _fit_windows()
        if not self._failed:
            self._pending.append(entry)
            self._pending_chars += len(text)
            self._wake.set()

    def waiting(self) -> tuple[int, int]:
        """Return how much waits for the client.

        Returns:
            The number of events, and their memory in bytes.
        """
        return (self._client.qsize(), self._client_size) if self._client is not None else (0, 0)

    def end_client(self) -> None:
        """End the stream of the client, and forget what waits for it."""
        client, self._client, self._client_size = self._client, None, 0
        while client is not None and not client.empty():
            client.get_nowait()

    async def write(self) -> None:
        """Store the events until the last one is stored, and renew the log meanwhile.

        A failed write can leave a gap, so the first failure ends the log for good.
        """
        ended = False
        try:
            await self._store.create(self._turn_id, self.log_id)
            self._created.set()
            while not ended:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), BEAT_SECONDS)
                if self._pending_chars > MAX_CHARS:
                    raise TimeoutError
                entries = self._take()
                ended = bool(entries) and entries[-1].text == TURN_END
                first = (entries[-1].n if entries else self._last) - len(self._kept) + 1
                await self._store.write(self._turn_id, self.log_id, entries, first, ended)
        except Exception as error:
            self._failed = True
            self._pending.clear()
            logger.warning("The event log of a chat turn ended early: %s", type(error).__name__)
            # Not part of the turn, which does not wait for a store that is down.
            dropping = asyncio.create_task(self._drop())
            _DROPPING.add(dropping)
            dropping.add_done_callback(_DROPPING.discard)
        finally:
            self._created.set()

    async def _drop(self) -> None:
        """Delete the log that misses events. Try again while the store is down, until the log's lease is over."""
        until = time.monotonic() + LEASE_SECONDS
        while time.monotonic() < until and not server_stops():
            try:
                await self._store.drop(self._turn_id)
                return
            except Exception:
                await asyncio.sleep(_DROP_SECONDS)

    def _take(self) -> list[Entry]:
        """Take the next entries to store, and forget the sizes of the ones that leave the log for them.

        Returns:
            The entries.
        """
        entries: list[Entry] = []
        chars = 0
        while self._pending and len(entries) < _BATCH_EVENTS and chars < _BATCH_CHARS:
            entry = self._pending.popleft()
            entries.append(entry)
            chars += len(entry.text)
            self._kept.append(len(entry.text))
        self._pending_chars -= chars
        self._kept_chars += chars
        while len(self._kept) > 1 and (len(self._kept) > MAX_EVENTS or self._kept_chars > MAX_CHARS):
            self._kept_chars -= self._kept.popleft()
        if not self._pending:
            self._wake.clear()
        return entries

    def follow(self) -> StreamingResponse:
        """Answer the request that started the turn with the turn's events. Call it before the first event.

        The events come from this process and not from the store, so this client also sees a turn whose log failed.

        Returns:
            The response. It ends early for a client that reads too slowly, which then joins again.
        """
        client: asyncio.Queue[Entry] = asyncio.Queue(0 if settings.local_mode else _MAX_WAITING_EVENTS)
        self._client = client
        if settings.local_mode:
            _WINDOWS.add(self)

        async def read() -> list[Entry] | None:
            """Take what the turn wrote since the last read.

            Returns:
                As for :func:`_events`.
            """
            # A client that has an id can join with it, so the log is there first.
            await self._created.wait()
            if client.empty():
                if self._client is not client:
                    return None
                try:
                    entries = [await asyncio.wait_for(client.get(), _READ_SECONDS)]
                except TimeoutError:
                    return []
            else:
                entries = [client.get_nowait() for _ in range(client.qsize())]
            if self._client is client:
                self._client_size -= sum(sys.getsizeof(entry.text) for entry in entries)
                self.waits_since = time.monotonic()
            return entries

        async def events() -> AsyncGenerator[str]:
            """Follow the turn, and leave no queue that fills behind a client that left.

            Yields:
                The SSE text.
            """
            try:
                async with contextlib.aclosing(_events(self._store, self._turn_id, self.log_id, read)) as stream:
                    async for text in stream:
                        yield text
            finally:
                if self._client is client:
                    self.end_client()

        return _FollowerResponse(events())


# The logs that a window of this computer follows.
_WINDOWS: weakref.WeakSet[TurnLog] = weakref.WeakSet()
# A window that reads takes a waiting event in much less time than this.
_STALLED_SECONDS = 5.0


def _fit_windows() -> None:
    """End the stream of the window that did not read for the longest time until all fit into the memory limit.

    The desktop window cannot join a turn again, so no count of events ends its stream. A window that reads can have
    the largest event, so the size does not choose. One event that just came says nothing about its window, so it can
    stay above the limit for a moment. Then a window with more events ends only when all need more than twice the limit.
    """
    while (size := sum(log.waiting()[1] for log in _WINDOWS)) > MAX_MEMORY_BYTES:
        waiting = sorted((log for log in _WINDOWS if log.waiting()[0]), key=lambda log: log.waits_since)
        if waiting[0].waiting()[0] == 1 and time.monotonic() - waiting[0].waits_since < _STALLED_SECONDS:
            waiting = [log for log in waiting if log.waiting()[0] > 1]
            if size <= 2 * MAX_MEMORY_BYTES or not waiting:
                return
        waiting[0].end_client()


class _FollowerResponse(StreamingResponse):
    """An SSE response that follows a turn. Its end ends only the follower."""

    def __init__(self, events: AsyncGenerator[str]) -> None:
        """Build the response.

        Args:
            events: The SSE text.
        """
        super().__init__(events, media_type="text/event-stream", headers=_HEADERS)
        self._events = events

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the events until the turn ends or the client leaves.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A client that leaves during a send leaves the generator open, and it would count as a follower.
            with anyio.CancelScope(shield=True):
                await self._events.aclose()


async def _count_follower(store: TurnLogStore, turn_id: str, follower: str) -> None:
    """Keep a follower counted until this is cancelled.

    Args:
        store: The store.
        turn_id: The turn.
        follower: The follower.
    """
    while True:
        # Without a count, a person gets one notification too many, and the events still arrive.
        with contextlib.suppress(Exception):
            await store.follow(turn_id, follower)
        await asyncio.sleep(FOLLOWER_BEAT_SECONDS)


async def _events(
    store: TurnLogStore,
    turn_id: str,
    log_id: str,
    read: Callable[[], Awaitable[list[Entry] | None]],
) -> AsyncGenerator[str]:
    """Turn the entries of a log into SSE text, and count the follower meanwhile.

    Args:
        store: The store.
        turn_id: The turn.
        log_id: The log.
        read: Returns the next entries, none after a short wait, or ``None`` when no more come.

    Yields:
        The events with their ids, and a comment when the turn stays quiet.
    """
    follower = secrets.token_hex(8)
    counting = asyncio.create_task(_count_follower(store, turn_id, follower))
    sent = time.monotonic()
    try:
        while (entries := await read()) is not None:
            for entry in entries:
                yield f"id: {log_id}:{entry.n}\n{entry.text}"
                if entry.text == TURN_END:
                    return
            if entries:
                sent = time.monotonic()
            elif time.monotonic() - sent >= SSE_KEEPALIVE_SECONDS:
                sent = time.monotonic()
                yield _KEEP_ALIVE
    finally:
        counting.cancel()
        with anyio.CancelScope(shield=True):
            # First, as a count that is under way would come after the removal.
            await asyncio.wait({counting})
            with contextlib.suppress(Exception):
                await store.unfollow(turn_id, follower)


async def _join(store: TurnLogStore, turn_id: str, last_event_id: str | None) -> AsyncGenerator[str]:
    """Open a turn's log after an event.

    Args:
        store: The store.
        turn_id: The turn.
        last_event_id: The last event that the client has, or ``None`` for the turn's start.

    Returns:
        The SSE text from the next event on.

    Raises:
        HTTPException: 410 when the log cannot give every event after that one.
    """
    try:
        state = await store.state(turn_id)
    except Exception as error:
        logger.warning("Could not read the event log of a chat turn: %s", type(error).__name__)
        state = None
    log_id, _, number = (last_event_id or "").partition(":")
    after = int(number or 0)
    if state is None or (log_id and log_id != state.log_id) or state.first > after + 1:
        raise HTTPException(status_code=410, detail="The events of this turn are gone. Load the chat.")

    async def read() -> list[Entry] | None:
        """Read on in the log.

        Returns:
            As for :func:`_events`. ``None`` also when the next event is gone or the turn's process died.
        """
        nonlocal after
        # The server waits for open streams, and the turn can run on another one, where the client can join again.
        if server_stops():
            return None
        try:
            entries = await store.read(turn_id, after)
            if not entries:
                now = await store.state(turn_id)
                if now is None or now.log_id != state.log_id or (now.ended and now.last <= after):
                    return None
                return []
        except Exception as error:
            logger.warning("Lost the event log of a chat turn: %s", type(error).__name__)
            return None
        if entries[0].n != after + 1:
            return None
        after = entries[-1].n
        return entries

    return _events(store, turn_id, state.log_id, read)


def _may_follow(engine: Engine, turn_id: str, username: str) -> bool:
    """Tell whether a turn exists that the user sent in a chat of their own. A turn has the id of its user message.

    The events hold what only the sender may see, as the costs and the account that paid. So the owner cannot follow
    the turn of an editor, and nobody can follow one from before the chat went to them.

    Args:
        engine: The chat database.
        turn_id: The turn.
        username: The user.

    Returns:
        Whether it does.
    """
    # More digits do not fit the database's integers, and other digits than ASCII ones are no id.
    if not (turn_id.isascii() and turn_id.isdecimal() and len(turn_id) <= 18):
        return False
    with Session(engine) as session:
        message = session.get(AgentMessageModel, int(turn_id))
        if message is None or message.role != "user" or is_steer(message) or str(message.id) != turn_id:
            return False
        chat = session.get(AgentConversationModel, message.conversation_id)
        sent = (message.router_metadata or {}).get(AUTHOR_KEY) == author_mark(username)
        return sent and chat is not None and chat.username == username


def create_turn_events_router(*, job_store: Any) -> APIRouter:
    """Build the router that joins a running turn.

    Args:
        job_store: The store whose engine holds the chats.

    Returns:
        The router.
    """
    router = APIRouter()

    @router.get(
        "/optimizations/generalist-agent/turns/{turn_id}/events",
        summary="Follow a chat turn that runs without its client",
    )
    async def follow_turn(
        turn_id: str,
        current_user: AuthenticatedUserDep,
        last_event_id: Annotated[str | None, Header(pattern=r"^[0-9a-f]{16}:[0-9]{1,12}$")] = None,
    ) -> StreamingResponse:
        """Send the turn's events after ``Last-Event-ID``, then its new ones until it ends.

        Args:
            turn_id: The turn's id, from ``conversation_meta`` or the conversation.
            current_user: The authenticated caller; only the owner of the conversation can follow, and only a turn of
                their own.
            last_event_id: The id of the last event that the client has; absent sends the turn from its start.

        Returns:
            Server-Sent Events. ``turn_end`` is the last one. A stream without it lost only its connection.

        Raises:
            DomainError: 404 when the caller owns no such turn.
            HTTPException: 410 when the events after ``Last-Event-ID`` are gone, so the client loads the chat.
        """
        engine = getattr(job_store, "engine", None)
        if engine is None or not await asyncio.to_thread(_may_follow, engine, turn_id, current_user.username):
            raise DomainError("agent.conversation.not_found", status=404)
        return _FollowerResponse(await _join(turn_log_store(), turn_id, last_event_id))

    return router


__all__ = [
    "TURN_END",
    "TurnLog",
    "create_turn_events_router",
    "follower_count",
    "turn_log_store",
    "uses_turn_log",
]
