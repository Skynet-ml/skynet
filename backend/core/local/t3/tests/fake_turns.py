"""An engine that runs the turns which Skynet itself starts, from a script of events."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

from .. import turns

DONE = [{"event": "done", "data": {"model": "opus", "stats": {"cents": None}}}, {"event": "turn_end", "data": {}}]
# The user stopped the turn in the chat, so it ends with no answer and no error.
CUT = DONE[1:]


def failed(code: str) -> list[dict[str, Any]]:
    """Return the events of a turn that fails.

    Args:
        code: The engine's class of the failure.

    Returns:
        The events.
    """
    return [{"event": "error", "data": {"code": code, "error": "It broke."}}, *CUT]


class FakeTurns:
    """Stands in for ``open_backend_turn``, and keeps what each turn got."""

    def __init__(self, events: list[dict[str, Any]], *, busy: bool = False) -> None:
        """Start with no turn.

        Args:
            events: What each turn sends.
            busy: Whether the chat works on another turn.
        """
        self.events = events
        self.busy = busy
        self.calls: list[dict[str, Any]] = []
        self.closed: list[AsyncMock] = []

    async def __call__(
        self,
        username: str,
        text: str,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        **options: Any,
    ) -> turns.EngineRun:
        """Run one turn to its end.

        Args:
            username: The chat's owner.
            text: The message.
            on_event: Gets each event.
            **options: The other arguments.

        Returns:
            The turn, as the router gets it from the engine.

        Raises:
            ChatBusyError: The chat works on another turn.
        """
        self.calls.append({"username": username, "text": text, **options})
        if self.busy:
            raise turns.ChatBusyError("The chat works on another turn.")
        turn = turns.EngineTurn(chat_id=options["chat_id"] or "new-chat", message_id="m1", text=text)
        run = turns.EngineRun(username, turn, on_event)
        await run._publish({"event": "conversation_meta", "data": {"conversation_id": run.conversation_id}})
        for event in self.events:
            await run._publish(event)
        run.finished = True
        run._placed.set()
        self.closed.append(AsyncMock(wraps=run.close))
        run.close = self.closed[-1]
        return run
