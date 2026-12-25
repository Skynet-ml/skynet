"""Let the subagents of a saved chat work on after the reply that started them.

A turn ends when its main agent replies. A subagent that still works then goes
on in the same process: the turn's own task stays alive for it, without the
chat stream. :class:`LateTurn` is the link between that task, the reply that is
stored already, and the chat's next turns.

The registry is only in this process. When the process ends, its late subagents
end too, and the reader of the chat shows them as lost.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, NamedTuple

from ...billing.metering import TOKEN_SOURCE_MANAGED
from .subagent_runs import SubagentRuns

# The stream events of a subagent that waits for the user, and the ones that end such a wait.
_ASKS = {"pending_approval": "id", "user_input_request": "request_id"}
_ANSWERED = {"approval_resolved": "id", "approval_expired": "id", "user_input_resolved": "request_id"}

_LOCK = threading.Lock()
# The turns whose subagents still work after the reply, by chat, oldest first.
_LATE_TURNS: dict[str, list[LateTurn]] = {}


class ResultWake(NamedTuple):
    """The turn that gives a chat's main agent the results of its late subagents.

    ``start`` gets the chat's turn-order lock, held, and frees it.
    """

    owner: str
    model: str | None
    start: Callable[[asyncio.Lock], Awaitable[None]]


class LateTurn:
    """One turn of a saved chat, whose subagents can go on after its reply.

    Its methods run on the turn's event loop, except the ones of the registry.
    """

    def __init__(self, conversation_id: str, owner: str, chat_owner: str) -> None:
        """Take the subagents of the user's earlier turns in the chat that still work.

        Args:
            conversation_id: The stored chat.
            owner: The username that pays for the turn.
            chat_owner: Who owns the chat now. An editor's turn runs in the chat of another user.
        """
        self.conversation_id = conversation_id
        self.owner = owner
        self.chat_owner = chat_owner
        # Another editor's subagents run on that editor's wallet and rights, so this turn neither reads nor stops them.
        self.earlier = tuple(
            turn.runs for turn in late_turns(conversation_id) if turn.runs is not None and turn.owner == owner
        )
        self.runs: SubagentRuns | None = None
        # The reply, once it is given while subagents still work.
        self.reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        # The events of the late subagents. ``None`` is the last one: nothing works any more.
        self.events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        # The calls that were open when the reply went out.
        self.open: tuple[str, ...] = ()
        # The model clients of the late subagents. The turn's own bill leaves them out.
        self.lms: list[Any] = []
        # The stored reply that shows each subagent call, once it is known.
        self.homes: dict[str, int | None] = {}
        # Who pays for a client that names no source of its own.
        self.token_source = TOKEN_SOURCE_MANAGED
        # What a result of this turn starts. A later message of the same user replaces it.
        self.wake: ResultWake | None = None
        self.task: asyncio.Task[str] | None = None

    @property
    def handed_over(self) -> bool:
        """Return whether the reply went out while subagents still worked."""
        return self.reply.done()

    def hand_over(
        self, reply: str, stream: asyncio.Queue[dict[str, Any]], calls: tuple[str, ...], sink: list[Any] | None
    ) -> None:
        """Give the reply now and keep the open subagents.

        Args:
            reply: The turn's reply.
            stream: The turn's event queue, which gets each open call's background state.
            calls: The open subagent calls.
            sink: The turn's metered model clients, or ``None``. The open subagents' own ones move out of it,
                so each one is billed once, at its subagent's end.
        """
        self.open = calls
        for call_id in calls:
            stream.put_nowait(
                {
                    "event": "tool_end",
                    "data": {"id": call_id, "tool": "subagent", "status": "ok", "result": "", "background": True},
                }
            )
        if sink is not None:
            self.lms = [lm for lm in sink if getattr(lm, "helper_call", None) in calls]
            sink[:] = [lm for lm in sink if getattr(lm, "helper_call", None) not in calls]
        with _LOCK:
            _LATE_TURNS.setdefault(self.conversation_id, []).append(self)
        self.reply.set_result(reply)

    def take_lms(self, call_id: str) -> list[Any]:
        """Take the model clients of one ended subagent, so nothing bills them again.

        Args:
            call_id: The subagent's call.

        Returns:
            The clients.
        """
        taken = [lm for lm in self.lms if getattr(lm, "helper_call", None) == call_id]
        self.lms = [lm for lm in self.lms if getattr(lm, "helper_call", None) != call_id]
        return taken

    def stop(self) -> None:
        """Stop the subagents that still work."""
        if self.runs is not None:
            self.runs.closing.set()

    def drop(self, replies: set[int | None]) -> None:
        """Stop the subagents of replies that are gone, as nothing shows their work.

        Args:
            replies: The rows; ``None`` stands for a reply that was never stored.
        """
        gone = {call_id for call_id, home in self.homes.items() if home in replies}
        self.homes = {call_id: home for call_id, home in self.homes.items() if call_id not in gone}
        if not self.homes:
            self.stop()
        elif self.runs is not None:
            for run in self.runs.working():
                if run.call_id in gone:
                    run.stop.set()

    def leave(self) -> None:
        """Take the turn out of the registry, after the ends of its subagents are stored."""
        with _LOCK:
            turns = _LATE_TURNS.get(self.conversation_id, [])
            if self in turns:
                turns.remove(self)
            if not turns:
                _LATE_TURNS.pop(self.conversation_id, None)


class TurnEvents:
    """The way of a turn's events: to the chat stream, and after the reply to the late subagents' queue."""

    def __init__(self, stream: asyncio.Queue[dict[str, Any]], late: LateTurn | None) -> None:
        """Start with the stream.

        Args:
            stream: The turn's event queue.
            late: The turn's late part, or ``None`` when no subagent can outlive the reply.
        """
        self.stream = stream
        self._late = late
        self._open: dict[str, None] = {}
        self._asking: set[tuple[str, str]] = set()

    def put_nowait(self, event: dict[str, Any]) -> None:
        """Send one event. It runs on the turn's loop.

        Args:
            event: The stream event.
        """
        if self._late is not None and self._late.handed_over:
            self._late.events.put_nowait(event)
            return
        self._follow(event)
        self.stream.put_nowait(event)

    def open_calls(self, known: Iterable[str]) -> tuple[str, ...]:
        """Return the subagent calls that began on the stream and did not end there.

        Args:
            known: The ids of the turn's subagent calls; a CLI's own subagents are not among them.

        Returns:
            The ids, oldest first.
        """
        ours = set(known)
        return tuple(call_id for call_id in self._open if call_id in ours)

    def asks_user(self) -> bool:
        """Tell whether a subagent waits for the user's approval or answer.

        Returns:
            Whether a card of a subagent is open.
        """
        return bool(self._asking)

    def _follow(self, event: dict[str, Any]) -> None:
        """Note which subagents are open and which ones wait for the user.

        Args:
            event: The stream event.
        """
        name, data = str(event.get("event")), event.get("data") or {}
        if name in _ASKS and data.get("parent_id"):
            self._asking.add((_ASKS[name], str(data.get(_ASKS[name]))))
        elif name in _ANSWERED:
            self._asking.discard((_ANSWERED[name], str(data.get(_ANSWERED[name]))))
        elif name == "tool_start":
            # A script's subagent has a parent too; ``open_calls`` leaves out the calls that are no subagents.
            self._open[str(data.get("id"))] = None
        elif name == "tool_end":
            self._open.pop(str(data.get("id")), None)
            # A stopped subagent ends its waiting call with no answer event.
            self._asking.discard(("id", str(data.get("id"))))


def late_turns(conversation_id: str) -> tuple[LateTurn, ...]:
    """Return the chat's turns whose subagents work after their reply.

    Args:
        conversation_id: The chat.

    Returns:
        The turns, oldest first.
    """
    with _LOCK:
        return tuple(_LATE_TURNS.get(conversation_id, ()))


def late_calls(conversation_id: str) -> set[str]:
    """Return the subagent calls of a chat that this process still runs after their reply.

    Args:
        conversation_id: The chat.

    Returns:
        The call ids.
    """
    return {run.call_id for turn in late_turns(conversation_id) if turn.runs is not None for run in turn.runs.working()}


def open_late_calls(conversation_id: str) -> set[str]:
    """Return the late subagent calls whose end is not stored yet.

    Args:
        conversation_id: The chat.

    Returns:
        The call ids.
    """
    return {call_id for turn in late_turns(conversation_id) for call_id in turn.open}


def turns_of(owner: str) -> list[LateTurn]:
    """Return a user's turns whose subagents work after their reply, or have an end that is not billed yet.

    Args:
        owner: The username.

    Returns:
        The turns, in every chat of the user in this process.
    """
    with _LOCK:
        return [turn for turns in _LATE_TURNS.values() for turn in turns if turn.owner == owner]


def stop_late_turns(conversation_id: str, owner: str | None = None) -> None:
    """Stop the late subagents of a chat, because the chat goes or a user loses it.

    Args:
        conversation_id: The chat.
        owner: Stops only the subagents that this user started; ``None`` stops all.
    """
    for turn in late_turns(conversation_id):
        if owner is None or turn.owner == owner:
            turn.stop()
