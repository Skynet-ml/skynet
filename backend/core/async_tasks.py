"""Stop a stream's own asyncio task without leaving it at work behind the stream."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import anyio

logger = logging.getLogger(__name__)

# A stopped step saves and charges in well under a second. A model call that already runs in a thread
# can take minutes, and the chat's next message waits for this stop, so the wait has an end.
CANCEL_WAIT_SECONDS = 5.0


def _log_failure(task: asyncio.Future[Any]) -> None:
    """Log the error of a cancelled task, which nobody reads any more.

    Args:
        task: The ended task.
    """
    if task.cancelled():
        return
    error = task.exception()
    # The task can end by itself just before the cancel: then the stream was over.
    if error is not None and not isinstance(error, StopAsyncIteration):
        logger.error("A stopped stream failed while it ended", exc_info=error)


async def cancel_and_wait(task: asyncio.Future[Any]) -> None:
    """Cancel ``task`` and wait until it ended, for at most ``CANCEL_WAIT_SECONDS``.

    A generator that runs its source's ``anext`` in a task calls this when it
    closes. Without the wait, the source still runs after the close: its save
    and its charge come late, and closing it raises "asynchronous generator is
    already running". A task that is still at work after the wait goes on alone.

    Args:
        task: The task to stop.
    """
    task.add_done_callback(_log_failure)
    task.cancel()
    # A client that leaves cancels its anyio scope again at every await, so without the shield the wait ends at once.
    with anyio.CancelScope(shield=True):
        _, running = await asyncio.wait({task}, timeout=CANCEL_WAIT_SECONDS)
    if running:
        logger.warning("A stopped stream still runs after %s seconds; it ends by itself", CANCEL_WAIT_SECONDS)
