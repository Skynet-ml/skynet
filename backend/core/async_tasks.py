"""Stop a stream's own asyncio task without leaving it at work behind the stream."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from typing import Any

import anyio

logger = logging.getLogger(__name__)

# A stopped step saves and charges in well under a second. A model call that already runs in a thread
# can take minutes, and the chat's next message waits for this stop, so the wait has an end.
CANCEL_WAIT_SECONDS = 5.0

# The stopped steps, and the tasks that then store and charge what the stopped stream did. No request
# waits for them any more, so the app's stop does.
closing_tasks: set[asyncio.Future[Any]] = set()


def keep_until_closed(task: asyncio.Future[Any] | None) -> None:
    """Let the app's stop wait for a task that ends a stream.

    Args:
        task: The task; ``None`` does nothing.
    """
    if task is not None and not task.done():
        closing_tasks.add(task)
        task.add_done_callback(closing_tasks.discard)


def log_failure(task: asyncio.Future[Any] | concurrent.futures.Future[Any], level: int = logging.ERROR) -> None:
    """Log the error of a task that nobody reads any more, as its done callback.

    Without it, asyncio logs "Task exception was never retrieved" at a random later time, and the error of a
    task that another thread started is never logged.

    Args:
        task: The ended task, or the future of a coroutine that another thread started.
        level: The log level.
    """
    if task.cancelled():
        return
    error = task.exception()
    # A stream's step that catches its cancel and returns, or that ends just before it: then the stream was over.
    if error is not None and not isinstance(error, StopAsyncIteration):
        logger.log(level, "A task that nobody waits for any more failed", exc_info=error)


async def cancel_and_wait(task: asyncio.Future[Any]) -> None:
    """Cancel ``task`` and wait until it ended, for at most ``CANCEL_WAIT_SECONDS``.

    A generator that runs its source's ``anext`` in a task calls this when it
    closes. Without the wait, the source still runs after the close: its save
    and its charge come late, and closing it raises "asynchronous generator is
    already running". A task that is still at work after the wait ends by itself,
    and ``closing_tasks`` holds it until then.

    Args:
        task: The task to stop.
    """
    task.add_done_callback(log_failure)
    keep_until_closed(task)
    keep_until_closed(asyncio.current_task())
    task.cancel()
    # A client that leaves cancels its anyio scope again at every await, so without the shield the wait ends at once.
    with anyio.CancelScope(shield=True):
        _, running = await asyncio.wait({task}, timeout=CANCEL_WAIT_SECONDS)
    if running:
        logger.warning("A stopped stream still runs after %s seconds; it ends by itself", CANCEL_WAIT_SECONDS)
