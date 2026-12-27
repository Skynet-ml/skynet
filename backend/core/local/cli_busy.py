"""Keep a host CLI's chat turns and its update apart.

An updater replaces the binary that a turn runs, so an update never starts
while a turn of that CLI runs, and a turn never starts while the CLI updates.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import Counter
from collections.abc import Generator

_UPDATE_POLL_SECONDS = 0.2

_lock = threading.Lock()
_turns: Counter[str] = Counter()
_updating: set[str] = set()


class CliUpdatingError(RuntimeError):
    """Raised when a turn starts while its CLI updates."""


@contextlib.contextmanager
def turn(provider_id: str) -> Generator[None]:
    """Count one chat turn of a CLI while it runs.

    Args:
        provider_id: The host CLI provider.

    Yields:
        Nothing.

    Raises:
        CliUpdatingError: When the CLI updates now.
    """
    with _lock:
        if provider_id in _updating:
            raise CliUpdatingError(provider_id)
        _turns[provider_id] += 1
    try:
        yield
    finally:
        with _lock:
            _turns[provider_id] -= 1


def begin_update(provider_id: str) -> bool:
    """Claim a CLI for its update.

    Args:
        provider_id: The host CLI provider.

    Returns:
        Whether the claim succeeded: no turn and no other update of the CLI runs.
    """
    with _lock:
        if _turns[provider_id] > 0 or provider_id in _updating:
            return False
        _updating.add(provider_id)
        return True


def end_update(provider_id: str) -> None:
    """Let turns of the CLI start again.

    Args:
        provider_id: The host CLI provider.
    """
    with _lock:
        _updating.discard(provider_id)


def is_updating(provider_id: str) -> bool:
    """Tell whether the CLI updates now.

    Args:
        provider_id: The host CLI provider.

    Returns:
        Whether an update holds the CLI.
    """
    with _lock:
        return provider_id in _updating


async def wait_for_update(provider_id: str) -> None:
    """Wait until no update holds the CLI.

    Args:
        provider_id: The host CLI provider.
    """
    # An update's claim can end on another thread, so no asyncio event can tell it.
    while is_updating(provider_id):  # noqa: ASYNC110
        await asyncio.sleep(_UPDATE_POLL_SECONDS)
