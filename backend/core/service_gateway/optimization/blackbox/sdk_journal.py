"""Answer a finished optimizer SDK call id from the journal (SKY-1295).

A program sends each step call with a call id (the openascent wire protocol, SKY-1294). The Python SDK makes the id
from the call's place in the program, the id of the call before it and a digest of its items, so a restarted program
sends the same ids for its finished calls.

The journal keeps the answer of each finished call. The same id with the same step and items gets the kept answer and
does no work. The same id with another step or other items raises :class:`SdkCallDivergedError`, as the wire
protocol's 409 answer.

The journal adds no second recovery path. On the worker engine loop, the work of a call commits its model, command
and score steps (SKY-719), and a restarted run replays those steps with no new model call and no new box. The journal
only answers a call id that comes again in the same process, such as a retry after a lost connection.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from typing import Any


class SdkCallDivergedError(RuntimeError):
    """Report a call id that came again with another step or other items."""


def request_digest(step: str, items: Any) -> str:
    """Return the SHA-256 of a call's step and items, as canonical JSON.

    Args:
        step: ``edit``, ``run``, ``eval`` or another SDK step.
        items: The call's JSON items.

    Returns:
        The hex digest.

    Raises:
        TypeError: When the items are not JSON.
    """
    return hashlib.sha256(json.dumps([step, items], sort_keys=True).encode()).hexdigest()


class SdkJournal:
    """Keep the answer of each finished call by its call id."""

    def __init__(self) -> None:
        """Start an empty journal."""
        self._lock = threading.Lock()
        self._done: dict[str, tuple[str, Any]] = {}

    def call(self, call_id: str, step: str, items: Any, work: Callable[[], Any]) -> Any:
        """Answer one SDK call: the kept answer of a finished call id, else ``work()``.

        Args:
            call_id: The program's id for the call.
            step: The SDK step.
            items: The call's JSON items.
            work: Does the call and returns its JSON answer.

        Returns:
            The answer.

        Raises:
            SdkCallDivergedError: When ``call_id`` finished before with another step or other items.
        """
        digest = request_digest(step, items)
        with self._lock:
            kept = self._done.get(call_id)
        if kept is not None:
            if kept[0] != digest:
                raise SdkCallDivergedError(f"The call id {call_id!r} was used for other items or another step.")
            return kept[1]
        answer = work()
        with self._lock:
            self._done[call_id] = (digest, answer)
        return answer

    @property
    def finished(self) -> int:
        """Return how many call ids have a kept answer."""
        with self._lock:
            return len(self._done)
