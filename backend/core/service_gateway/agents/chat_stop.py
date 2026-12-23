"""The one stop of a deleted chat: its running turns, their CLIs, its commands and box, and its terminal shells.

Every path that deletes a chat calls :func:`stop_deleted_chat`, so no path
depends on the client to stop the turn first.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Generator

import anyio

from ...local import app_terminal
from .attachment_sandbox import stop_chat_runner
from .cli_turn import end_chat_cli
from .local_command_runner import chat_deleted

# The turns that this process streams now, by chat id, each with its event loop.
_TURNS: dict[str, list[tuple[asyncio.AbstractEventLoop, anyio.CancelScope]]] = {}
_TURNS_LOCK = threading.Lock()


@contextlib.contextmanager
def stopped_on_delete(conversation_id: str | None) -> Generator[anyio.CancelScope]:
    """Cancel the block when its chat is deleted, as a client that disconnects does.

    So the turn ends as a user's Stop ends it: it saves nothing new to the
    deleted chat, and it still charges the cost that it already has.

    Args:
        conversation_id: The chat, or ``None`` for a turn of no stored chat, which nothing stops here.

    Yields:
        The scope, whose ``cancelled_caught`` tells after the block whether a delete ended it.
    """
    with anyio.CancelScope() as scope:
        if conversation_id is None:
            yield scope
            return
        turn = (asyncio.get_running_loop(), scope)
        with _TURNS_LOCK:
            _TURNS.setdefault(conversation_id, []).append(turn)
        # Checked after the turn is listed: a delete during the turn's setup did not find it.
        if chat_deleted(conversation_id):
            scope.cancel()
        try:
            yield scope
        finally:
            with _TURNS_LOCK:
                left = [other for other in _TURNS[conversation_id] if other is not turn]
                if left:
                    _TURNS[conversation_id] = left
                else:
                    del _TURNS[conversation_id]


def stop_deleted_chat(conversation_id: str) -> None:
    """Stop everything that a deleted chat keeps running, and refuse what would start later.

    Call it after the delete is committed, so a failed delete leaves the chat
    usable. Safe to call from any thread.

    Args:
        conversation_id: The chat.
    """
    # First, because it marks the chat as deleted, and the runner's stop deletes the folder with the session
    # file that names the CLI.
    end_chat_cli(conversation_id)
    with _TURNS_LOCK:
        turns = list(_TURNS.get(conversation_id, []))
    for loop, scope in turns:
        # A closed loop has no turn left to stop.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(scope.cancel)
    stop_chat_runner(conversation_id)
    app_terminal.close(conversation_id)
