"""The stop of a chat's running turns, and the one record of why each turn ended.

A turn can end by the user's Stop, by an error, or because Skynet stopped
watching it. Each place that ends a turn records its cause on the turn's
:class:`TurnEnd`, and the stored rows take their state from there.

Every path that deletes a chat calls :func:`stop_deleted_chat`, which also stops
the chat's CLI, commands, box and terminal shells. So no path depends on the
client to stop the turn first.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Collection, Generator
from dataclasses import dataclass
from typing import Literal

import anyio

from ...local import app_terminal
from .attachment_sandbox import stop_chat_runner
from .cli_turn import end_chat_cli
from .late_helpers import stop_late_turns
from .local_command_runner import LOST_APP_CLOSED, LOST_CONNECTION, STOPPED_BY_USER, chat_deleted

# Why a turn ended: the user stopped it, its work failed, or Skynet stopped watching it. ``app_closed`` needs
# proof that the app or server ended. A client that only left (a reload, a network drop) is ``connection_lost``.
TurnCause = Literal["stopped", "failed", "app_closed", "connection_lost"]


def background_end(cause: TurnCause) -> tuple[str, str | None]:
    """Decide what the work that still ran at the end of a turn shows. No other place decides it.

    ``endToolCalls`` in the web app shows the same for a turn that ends on screen.

    Args:
        cause: Why the turn ended.

    Returns:
        The background state and its reason; a failure has no reason.
    """
    if cause == "stopped":
        return "cancelled", STOPPED_BY_USER
    if cause == "failed":
        return "failed", None
    return "lost", LOST_APP_CLOSED if cause == "app_closed" else LOST_CONNECTION


@dataclass(eq=False)
class TurnEnd:
    """Why one turn ended. The first cause wins, so the end of a turn that is ending already changes nothing.

    One exception: a stop signal explains a connection that was lost just before it.
    """

    owner: str = ""
    steer_key: str | None = None
    cause: TurnCause | None = None
    # Whether a server task runs the turn, so no client ends it.
    detached: bool = False

    def record(self, cause: TurnCause) -> None:
        """Keep the cause, unless the turn has one.

        Args:
            cause: Why the turn ends now.
        """
        # No lock, because a signal handler records too. An app that quits can close its page before its server
        # gets the signal. The work is lost in both cases, so only the reason becomes exact.
        if self.cause is None or (self.cause == "connection_lost" and cause == "app_closed"):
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
        self.cancel()

    def cancel(self) -> None:
        """End the turn. Safe to call from any thread."""
        # A closed loop has no turn left to stop.
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.scope.cancel)


_TURNS: list[_Turn] = []
_TURNS_LOCK = threading.Lock()
# Whether the server stops. A message can still be on its way to its turn then.
_SERVER_STOPS = threading.Event()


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
        # A Stop can also come before the task of a detached turn takes its first step.
        if end.cause == "stopped":
            scope.cancel()
        # As for a delete: the stop of the server did not find a turn that began later.
        if end.detached and server_stops():
            end.record("app_closed")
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


def stop_ending(end: TurnEnd) -> bool:
    """Stop the one turn that has this end, also a turn with no steer key.

    Args:
        end: The end of the turn.

    Returns:
        Whether the turn runs here.
    """
    with _TURNS_LOCK:
        turns = [turn for turn in _TURNS if turn.end is end]
    for turn in turns:
        turn.stop()
    return bool(turns)


def turn_runs(but_not: Collection[TurnEnd] = ()) -> bool:
    """Tell whether this process streams any turn now.

    Args:
        but_not: The ends of the turns that do not count.

    Returns:
        True when another turn runs.
    """
    return any(all(turn.end is not end for end in but_not) for turn in tuple(_TURNS))


def lose_turns() -> None:
    """Record on every turn that the app closes, when the stop signal arrives. It stops no turn."""
    # No lock: the signal handler can interrupt the thread that holds it. The copy is safe against other threads.
    for turn in tuple(_TURNS):
        turn.end.record("app_closed")


def server_stops() -> bool:
    """Tell whether the server stops, so nothing without an end of its own may hold it back.

    Returns:
        True from :func:`end_detached_turns` until :func:`allow_detached_turns`.
    """
    return _SERVER_STOPS.is_set()


def allow_detached_turns() -> None:
    """Let detached turns run, when a server starts."""
    _SERVER_STOPS.clear()


def end_detached_turns() -> None:
    """Cut the detached turns when the server stops: it waits for the clients that follow them, or for nobody.

    Each one saves its partial reply. Call it just before the server closes: a turn calls its tools through it.
    """
    _SERVER_STOPS.set()
    with _TURNS_LOCK:
        turns = [turn for turn in _TURNS if turn.end.detached]
    for turn in turns:
        turn.end.record("app_closed")
        turn.cancel()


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
    stop_late_turns(conversation_id)
    stop_chat_runner(conversation_id)
    app_terminal.close(conversation_id)
