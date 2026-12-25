"""Short uvicorn polls for the tests.

uvicorn looks each 0.1 s whether it must stop, and then waits 0.1 s more. Each chat turn on a host CLI or on Pi
has its own tool server, so each turn of a test waited 0.2 s with nothing to do.
"""

from __future__ import annotations

import asyncio
from types import ModuleType

import uvicorn.server

_POLL_SECONDS = 0.02


async def _sleep(delay: float) -> None:
    """Sleep, but not longer than the short poll.

    Args:
        delay: The seconds that uvicorn asks for.
    """
    await asyncio.sleep(min(delay, _POLL_SECONDS))


def install() -> None:
    """Give ``uvicorn.server`` its own copy of ``asyncio``: each sleep in that module is a poll with a fixed time."""
    quick = ModuleType("asyncio")
    vars(quick).update(vars(asyncio), sleep=_sleep)
    uvicorn.server.asyncio = quick  # ty: ignore[invalid-assignment]
