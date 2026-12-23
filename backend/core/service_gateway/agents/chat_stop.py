"""The stop of a chat's running turns, and the one record of why each turn ended.

A turn can end by the user's Stop, by an error, because its client left, or
because the app closes. Each place that ends a turn records its cause on the turn's
:class:`TurnEnd`, and the stored rows take their state from there.

Every path that deletes a chat calls :func:`stop_deleted_chat`, which also stops
the chat's CLI, commands, box and terminal shells. So no path depends on the
client to stop the turn first.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Generator
from dataclasses import dataclass
from typing import Literal

import anyio

from ...local import app_terminal
from .attachment_sandbox import stop_chat_runner
from .cli_turn import end_chat_cli
from .local_command_runner import chat_deleted

# Why a turn ended: the user stopped it, its work failed, its client left, or the app got its stop signal.
# Only "closed" says that the app closed. A client also leaves on a reload or a lost connection.
TurnCause = Literal["stopped", "failed", "lost", "closed"]


@dataclass(eq=False)
class TurnEnd:
    """Why one turn ended. The first cause wins, so the end of a turn that is ending already changes nothing."""

    owner: str = ""
    steer_key: str | None = None
    cause: TurnCause | None = None

    def record(self, cause: TurnCause) -> None:
        """Keep the cause, unless the turn has one.

        Args:
            cause: Why the turn ends now.
        """
        # No lock, because a signal handler records too.
        if self.cause is None:
            self.cause = cause


@dataclass(eq=False)
class _Turn:
    """A turn that this process streams now."""

    conversation_id: str | None
    loop: asyncio.AbstractEventLoop
    scope: anyio.CancelScope
    end: TurnEnd

    def stop(self) -> None:
        """End the turn for the user. Safe to call from any thread."""
        self.end.record("stopped")
        # A closed loop has no turn left to stop.
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.scope.cancel)


_TURNS: list[_Turn] = []
_TURNS_LOCK = threading.Lock()


@contextlib.contextmanager
def stoppable_turn(conversation_id: str | None, end: TurnEnd) -> Generator[anyio.CancelScope]:
    """Cancel the block when the user stops the turn or deletes its chat, as a client that disconnects does.

    A turn of a deleted chat saves nothing new to it, and it still charges the
    cost that it already has.

    Args:
        conversation_id: The chat, or ``None`` for a turn of no stored chat.
        end: The turn's end, which gets the cause.

    Yields:
        The scope, whose ``cancelled_caught`` tells after the block whether such a stop ended it.
    """
    with anyio.CancelScope() as scope:
        turn = _Turn(conversation_id, asyncio.get_running_loop(), scope, end)
        with _TURNS_LOCK:
            _TURNS.append(turn)
        # Checked after the turn is listed: a delete during the turn's setup did not find it.
        if conversation_id is not None and chat_deleted(conversation_id):
            end.record("stopped")
            scope.cancel()
        try:
            yield scope
        finally:
            with _TURNS_LOCK:
                _TURNS.remove(turn)


def stop_turn(owner: str, steer_key: str) -> bool:
    """Stop the user's turn that runs under a steer key, if this process streams it.

    Args:
        owner: The caller's username.
        steer_key: The key that the client gave the turn.

    Returns:
        Whether such a turn runs here.
    """
    with _TURNS_LOCK:
        turns = [turn for turn in _TURNS if turn.end.owner == owner and turn.end.steer_key == steer_key]
    for turn in turns:
        turn.stop()
    return bool(turns)


def lose_turns() -> None:
    """Record on every turn that the app closes, when the stop signal arrives. It stops no turn."""
    # No lock: the signal handler can interrupt the thread that holds it. The copy is safe against other threads.
    for turn in tuple(_TURNS):
        turn.end.record("closed")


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
        turns = [turn for turn in _TURNS if turn.conversation_id == conversation_id]
    for turn in turns:
        turn.stop()
    stop_chat_runner(conversation_id)
    app_terminal.close(conversation_id)
