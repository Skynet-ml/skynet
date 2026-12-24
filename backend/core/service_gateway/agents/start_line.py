"""The line in which new subagents wait while the hosted server has too little free memory.

Each subagent of a hosted chat is one more Pi process in the server's own
container. When the container reaches its memory limit, the kernel kills the
server with every chat in it. So a start waits here until its process fits.
There is no fixed number of subagents: only the memory decides.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, Awaitable, Callable

from ...worker.memory_guard import container_memory

_MB = 1024 * 1024
# One Pi process measured 119 MB resident; rounded up.
START_BYTES = 128 * _MB
# Kept free for what does not wait here: about three more chats with their own Pi process, and the
# growth of the server itself. It is a sixth of the 3072 MB task.
RESERVE_BYTES = 512 * _MB
# A new process counts in full for this long, because it is not at its full size at once. Many
# processes that start together share half a CPU, so they grow slowly.
WARM_SECONDS = 30.0
_POLL_SECONDS = 1.0
# While memory is free, a start waits only for the ones before it, so the line moves fast.
_NEXT_SECONDS = 0.02


class _Ticket:
    """One start in the line. Only its identity matters."""


class StartLine:
    """The subagent starts of this server process: the ones that wait, and the ones that run.

    The oldest start of each user can go next, and the users take turns. A
    waiting start is one ticket and one sleeping task: it holds no process, no
    database connection and no lock.
    """

    def __init__(self, read_memory: Callable[[], tuple[int, int] | None] = container_memory) -> None:
        """Start with an empty line.

        Args:
            read_memory: Returns the used bytes and the limit, or ``None`` when they cannot be read.
        """
        self._read_memory = read_memory
        self._lock = threading.Lock()
        self._waiting: OrderedDict[str, deque[_Ticket]] = OrderedDict()
        self._running: dict[_Ticket, float] = {}
        # Whether the first start in the line did not fit at its last check.
        self._full = False

    @contextlib.asynccontextmanager
    async def place(self, user: str, on_wait: Callable[[], Awaitable[None]]) -> AsyncGenerator[bool]:
        """Wait until one more subagent fits, and count it until the block ends.

        A cancelled wait leaves the line at once.

        Args:
            user: Whose subagent it is.
            on_wait: Runs once, when the start has to wait for memory.

        Yields:
            Whether the start waited for memory.
        """
        ticket = _Ticket()
        with self._lock:
            self._waiting.setdefault(user, deque()).append(ticket)
        waited = False
        try:
            while not await self._admit(user, ticket):
                if self._full and not waited:
                    waited = True
                    await on_wait()
                await asyncio.sleep(_POLL_SECONDS if self._full else _NEXT_SECONDS)
            yield waited
        finally:
            with self._lock:
                self._running.pop(ticket, None)
                self._leave(user, ticket)

    async def _admit(self, user: str, ticket: _Ticket) -> bool:
        """Let the start go when it is its turn and its process fits.

        Args:
            user: Whose subagent it is.
            ticket: Its place in the line.

        Returns:
            Whether it can start now.
        """
        with self._lock:
            if not self._is_next(user, ticket):
                return False
        # The first read can ask ECS over the network, so it holds neither the event loop nor the lock.
        memory = await asyncio.to_thread(self._read_memory)
        with self._lock:
            if not self._is_next(user, ticket):
                return False
            self._full = not self._fits(memory)
            if self._full:
                return False
            self._leave(user, ticket)
            if user in self._waiting:
                self._waiting.move_to_end(user)
            self._running[ticket] = time.monotonic()
            return True

    def _is_next(self, user: str, ticket: _Ticket) -> bool:
        """Tell whether a start is the first one of the user whose turn it is.

        Args:
            user: Whose subagent it is.
            ticket: Its place in the line.

        Returns:
            Whether no other start goes before it.
        """
        return next(iter(self._waiting), None) == user and self._waiting[user][0] is ticket

    def _fits(self, memory: tuple[int, int] | None) -> bool:
        """Tell whether one more process fits.

        Args:
            memory: The used bytes and the limit, or ``None`` when they are unknown.

        Returns:
            Whether it fits. Unknown memory blocks nothing.
        """
        if memory is None:
            return True
        used, limit = memory
        young = sum(time.monotonic() - at < WARM_SECONDS for at in self._running.values())
        # With no subagent at work, none can end and free memory. One may then use the reserve, so
        # that a server full of chats still moves.
        reserve = RESERVE_BYTES if self._running else 0
        return limit - used - young * START_BYTES >= START_BYTES + reserve

    def _leave(self, user: str, ticket: _Ticket) -> None:
        """Take a start out of the line, if it is still there.

        Args:
            user: Whose subagent it is.
            ticket: Its place in the line.
        """
        own = self._waiting.get(user)
        if own is None or ticket not in own:
            return
        own.remove(ticket)
        if not own:
            del self._waiting[user]
        if not self._waiting:
            self._full = False


_START_LINE = StartLine()


def get_start_line() -> StartLine:
    """Return the line of this server process.

    Returns:
        The line that all its chats share.
    """
    return _START_LINE


__all__ = ["RESERVE_BYTES", "START_BYTES", "WARM_SECONDS", "StartLine", "get_start_line"]
