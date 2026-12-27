"""Follow the turns of local chats in memory while phone control is on (SKY-1706).

While phone control is off, :meth:`LiveTurns.open` gives nothing, and a turn is the body of its HTTP response as
before. While it is on, each turn has a :class:`LiveTurn`: its events, its mode and the requests that wait. A task of
the server reads the turn, so the desktop window and a phone only follow it, and a closed window does not end it.

This module is the one seam to the turn event log of SKY-1699. That log can replace the lists here: nothing outside
uses more than :class:`LiveTurn` and the methods of :class:`LiveTurns`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import AbstractContextManager, aclosing
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, cast
from uuid import uuid4

from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from ...api.routers._helpers import sse_from_events
from ...remote_control.protocol import approval_to_show
from ...service_gateway.agents.chat_stop import TurnEnd, stop_ending, stoppable_turn
from ...service_gateway.agents.generalist import APPROVAL_TIMEOUT_SECONDS
from ...service_gateway.agents.local_command_runner import chat_deleted
from ..chat_providers.base import ChatMode
from .feed import held_bytes
from .policy import normalize_mode
from .requests import approval_of, questions_of

logger = logging.getLogger(__name__)

# How a phone reads the desk in ``chat.answered``. The window and the stored reply name only phones.
DESK = "computer"
SETTINGS_KEY = "turn_settings"
DEVICE_KEY = "from_device"
# What all turns together hold, in bytes of memory. The largest one loses its oldest events first. A follower that is
# not that far must load the chat again.
MAX_HELD_BYTES = 32 * 1024 * 1024
# What a list needs for each text beside the text.
_EVENT_BYTES = 64
_ENDED_KEPT = 200
_TITLE_CHARS = 200
# What gives a chat back to the lists after its turn: the last event of a turn that failed.
_FAILED_EVENTS = frozenset({"error"})
# The last event of each log of SKY-1699, with ``{}``.
_LOG_END = "turn_end"


@dataclass(frozen=True)
class TurnSettings:
    """What a turn of a chat ran with. The next text from a phone uses the same."""

    model: str | None = None
    effort: str | None = None
    fast: bool = False
    ultrafast: bool = False
    # The narrowest one, for a chat whose mode nobody knows.
    mode: ChatMode = ChatMode.SUPERVISED
    plan: bool = False

    def request_fields(self) -> dict[str, Any]:
        """Return the fields of ``GeneralistAgentRequest`` that these settings set.

        Returns:
            The fields.
        """
        return {
            "model": self.model,
            "reasoning_effort": self.effort,
            "fast_mode": self.fast,
            "ultrafast_mode": self.ultrafast,
            "trust_mode": self.mode.value,
            "interaction_mode": "plan" if self.plan else "default",
        }

    def stored(self) -> dict[str, Any]:
        """Return the form that the chat's message keeps.

        Returns:
            The values by name.
        """
        return {**asdict(self), "mode": self.mode.value}

    @classmethod
    def of_request(cls, request: Any) -> TurnSettings:
        """Read the settings of a message.

        Args:
            request: The ``GeneralistAgentRequest``.

        Returns:
            The settings.
        """
        return cls(
            model=request.model,
            effort=request.reasoning_effort,
            fast=request.fast_mode,
            ultrafast=request.ultrafast_mode,
            mode=ChatMode(request.trust_mode),
            plan=request.interaction_mode == "plan",
        )

    @classmethod
    def read(cls, stored: object) -> TurnSettings | None:
        """Read what :meth:`stored` wrote.

        Args:
            stored: The stored value.

        Returns:
            The settings, or ``None`` for another value.
        """
        if not isinstance(stored, dict) or not stored.keys() <= cls.__dataclass_fields__.keys():
            return None
        mode = normalize_mode(stored.get("mode"))
        values: dict[str, Any] = {**stored, "mode": mode}
        return cls(**values) if mode is not None else None


@dataclass(frozen=True)
class RemoteTurn:
    """A message of a phone that starts a turn.

    ``commit`` is the block around the database commit of the message. It asks the limits again, raises when they
    refuse the message, and holds back their changes until the message is stored.

    For a chat that does not exist yet, ``new_chat`` has the fields of the ``GeneralistAgentRequest``, with the
    workspace. The chat then gets ``conversation_id``, and the turn gets ``turn_id``. No HTTP request can give an id.
    """

    phone_id: str
    device: str
    username: str
    conversation_id: str
    commit: Callable[[], AbstractContextManager[None]] = field(repr=False)
    text: str = field(default="", repr=False)
    settings: TurnSettings = TurnSettings()
    new_chat: Mapping[str, Any] | None = field(default=None, repr=False)
    turn_id: str | None = None
    media_ids: tuple[str, ...] = ()
    language: str | None = None
    time_zone: str | None = None


@dataclass(eq=False)
class LiveTurn:
    """One turn that this process runs. The events change only on the event loop."""

    chat_id: str
    username: str
    settings: TurnSettings
    end: TurnEnd = field(repr=False)
    steer_key: str | None = field(default=None, repr=False)
    # The phone whose text started the turn.
    phone_id: str | None = None
    device: str | None = None
    # The approved folder that holds the chat's folder: its id and its name. The approval cards show it.
    folder: tuple[str, str] = ("", "")
    id: str = field(default_factory=lambda: str(uuid4()))
    started_at: int = field(default_factory=lambda: int(time.time() * 1000))
    # Names the log of this turn. ``<log_id>:<n>`` is the id of an event, and ``n`` starts at 1 with no gap.
    log_id: str = field(default_factory=lambda: uuid4().hex)
    # The JSON of each event. Only this is held, and :attr:`events` reads it again.
    texts: deque[str] = field(default_factory=deque, repr=False)
    last_event: str | None = None
    # The memory of the texts, in bytes.
    size: int = 0
    dropped: int = 0
    # The requests that wait now, as the phone gets them, by call id.
    approvals: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    questions: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    # The phone that answered a request, from the moment of its answer. The desk is not in it.
    answered: dict[str, str] = field(default_factory=dict, repr=False)
    # The same answers in the form that the stored reply keeps, with what the person read in short.
    answers: list[dict[str, Any]] = field(default_factory=list, repr=False)
    # When each request came, on the monotonic clock, and its short text. The approval of a host CLI does not say that its time ended.
    asked: dict[str, tuple[float, str]] = field(default_factory=dict, repr=False)
    # The texts that phones sent into the turn, with the name of each phone that sent the same one, oldest first. Then
    # their ids in the steer store.
    steers: dict[str, list[str]] = field(default_factory=dict, repr=False)
    steer_ids: dict[str, Any] = field(default_factory=dict, repr=False)
    # The requests that ended with no answer event, because their call was cancelled.
    withdrawn: set[str] = field(default_factory=set, repr=False)
    detached: bool = False
    # Takes the message of a phone back, when the turn must not take its first step.
    take_back: Callable[[], None] | None = field(default=None, repr=False)
    # A stop that came before the task of the turn took its first step.
    stop_wanted: bool = False
    ended: bool = False
    failed: bool = False
    _followers: int = field(default=0, repr=False)
    _changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def events(self) -> list[dict[str, Any]]:
        """Return the events that are still here, oldest first. Each call reads them again, in any thread."""
        return [json.loads(text) for text in self.texts.copy()]

    def add_steer(self, text: str, device: str) -> None:
        """Note who sends a text into the turn.

        Args:
            text: The text.
            device: The name of the phone.
        """
        self.steers.setdefault(text, []).append(device)

    def drop_steer(self, text: str, device: str) -> None:
        """Forget one text of a phone. The same text of another phone keeps its name.

        Args:
            text: The text.
            device: The name of the phone.
        """
        # An empty list stays: a worker thread can add to it at the same time.
        names = self.steers.get(text, [])
        if device in names:
            names.remove(device)

    def steer_device(self, text: str) -> str | None:
        """Return the phone whose text the turn reads next.

        Args:
            text: The text.

        Returns:
            Its name, or ``None`` when no phone sent the text.
        """
        return next(iter(self.steers.get(text, ())), None)

    @property
    def position(self) -> int:
        """Return the number of the newest event."""
        return self.dropped + len(self.texts)

    def event_id(self) -> str:
        """Return the id of the newest event."""
        return f"{self.log_id}:{self.position}"

    def add(self, event: dict[str, Any]) -> str:
        """Append an event, and wake the followers.

        Args:
            event: The stream event.

        Returns:
            Its JSON text.
        """
        text = json.dumps({"event": event.get("event"), "data": event.get("data")}, ensure_ascii=False, default=str)
        # A lone surrogate from a tool cannot go into UTF-8.
        text = text.encode("utf-8", "replace").decode()
        self.texts.append(text)
        if event.get("event") != _LOG_END:
            # The end of the log says nothing about how the turn ended.
            self.last_event = event.get("event")
        self.size += held_bytes(text) + _EVENT_BYTES
        self.wake()
        return text

    def forget_oldest(self) -> None:
        """Forget the oldest event."""
        self.size -= held_bytes(self.texts.popleft()) + _EVENT_BYTES
        self.dropped += 1

    def expect_follower(self) -> None:
        """Keep the events for a follower that reads them later, also after the end of the turn."""
        self._followers += 1

    def leave(self) -> None:
        """Note that a follower needs the events no more."""
        self._followers -= 1
        self.free()

    def free(self) -> None:
        """Forget the events of an ended turn that nobody reads any more."""
        if self.ended and self._followers <= 0:
            self.dropped += len(self.texts)
            self.texts.clear()
            self.size = 0

    def wake(self) -> None:
        """Let each follower look again."""
        self._changed.set()
        self._changed = asyncio.Event()

    def stop(self) -> bool:
        """Stop the turn, as the user's Stop does. Safe to call from any thread.

        Returns:
            Whether the turn ran.
        """
        self.stop_wanted = True
        return stop_ending(self.end)

    async def follow(self, after: int = 0) -> AsyncIterator[dict[str, Any]]:
        """Give each event after a number until the end of the turn.

        Args:
            after: The number of the last event that the follower has. 0 is the start.

        Yields:
            The events.

        Raises:
            RuntimeError: The follower is so slow that the next event is gone.
        """
        position = after
        while True:
            changed = self._changed
            while position < self.position:
                if position < self.dropped:
                    raise RuntimeError("The follower of a turn is too slow.")
                event = json.loads(self.texts[position - self.dropped])
                position += 1
                yield event
            if self.ended:
                return
            await changed.wait()


class TurnListener(Protocol):
    """What the bridge learns about turns. All calls come on the event loop, and must not block."""

    def turn_started(self, turn: LiveTurn) -> None:
        """Learn that a turn runs, and that its message is stored."""

    def turn_event(self, turn: LiveTurn, event: Mapping[str, Any], text: str) -> None:
        """Get one event and its JSON text."""

    def turn_ended(self, turn: LiveTurn) -> None:
        """Learn that a turn is over and that its reply is stored."""


class _OwnsLiveTurn(Protocol):
    """A turn's response with its live turn."""

    live: LiveTurn | None
    conversation_id: str | None
    turn_end: TurnEnd
    body_iterator: Any

    async def close(self) -> None:
        """Close the stages of the turn."""


class DetachedResponse(StreamingResponse):
    """The response of a client that only follows a turn."""

    def __init__(self, live: LiveTurn, source: Any, failed: str, deleted: str) -> None:
        """Build the response.

        Args:
            live: The turn.
            source: The turn's own response, whose headers are kept.
            failed: The last text of a turn that broke.
            deleted: The last text of a turn whose chat was deleted.
        """
        super().__init__(_follow_as_sse(live, failed, deleted), headers=dict(source.headers))
        self.live = live
        self._is_expected = True
        live.expect_follower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the turn until it ends or the client leaves. The turn goes on.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.leave()

    def leave(self) -> None:
        """Let the turn free its events. A caller that sends no response calls it itself."""
        if self._is_expected:
            self._is_expected = False
            self.live.leave()


async def _follow_as_sse(live: LiveTurn, failed: str, deleted: str) -> AsyncIterator[str]:
    """Write a followed turn as Server-Sent Events, with the same end as the turn's own response.

    Args:
        live: The turn.
        failed: The last text of a turn that broke.
        deleted: The last text of a turn whose chat was deleted.

    Yields:
        The texts.
    """
    async for text in sse_from_events(live.follow()):
        yield text
    if live.failed and live.last_event not in ("done", "error"):
        yield failed
    elif chat_deleted(live.chat_id):
        yield deleted


class LiveTurns:
    """The turns of the local chats, while phone control is on."""

    def __init__(self) -> None:
        """Start with phone control off."""
        self._lock = threading.Lock()
        self._turns: dict[str, list[LiveTurn]] = {}
        self._outcomes: OrderedDict[str, str] = OrderedDict()
        # The requests of ended turns that a phone answered, for an answer of the desk that comes just after.
        self._phone_answers: OrderedDict[tuple[str, str], str] = OrderedDict()
        # Also an ended turn whose window still reads.
        self._held: list[LiveTurn] = []
        self._tasks: set[asyncio.Task[None]] = set()
        self._username: str | None = None
        self.listener: TurnListener | None = None
        # Finds the approved folder of a chat, and names the subagent that a request comes from. Both may block.
        self.find_folder: Callable[[str], tuple[str, str]] | None = None
        self.name_card: Callable[[LiveTurn, dict[str, Any]], dict[str, Any]] | None = None
        self.desk_message: Callable[[str, Any], None] | None = None
        # Tells from memory whether a phone was not removed, also while phone control is off.
        self.is_known_phone: Callable[[str], bool] = lambda _phone_id: True

    def is_on(self, username: str) -> bool:
        """Tell whether the turns of a user are followed.

        Args:
            username: The local user.

        Returns:
            True while phone control is on.
        """
        return self._username == username

    def set_user(self, username: str | None) -> None:
        """Turn the following on for a user, or off. A turn that runs already keeps its state.

        Args:
            username: The local user, or ``None`` for off.
        """
        self._username = username

    async def open(
        self,
        username: str,
        chat_id: str | None,
        request: Any,
        end: TurnEnd,
        *,
        remote: RemoteTurn | None = None,
        by_desk: bool = False,
    ) -> LiveTurn | None:
        """Follow a turn whose message is stored and whose stream did not start.

        Args:
            username: Who runs the turn.
            chat_id: The stored chat.
            request: The ``GeneralistAgentRequest``.
            end: The end of the turn.
            remote: The message of a phone that starts the turn.
            by_desk: Whether a person at the desk sent the message.

        Returns:
            The turn, or ``None`` while phone control is off and for a chat that is not stored. The stored message
            of a phone always gets a turn, because its limits held at the store.
        """
        if chat_id is None or not (self.is_on(username) or remote is not None):
            return None
        turn = LiveTurn(
            chat_id=chat_id,
            username=username,
            settings=TurnSettings.of_request(request),
            end=end,
            steer_key=request.steer_key,
            phone_id=remote.phone_id if remote else None,
            device=remote.device if remote else None,
        )
        if remote is not None and remote.turn_id is not None:
            turn.id = remote.turn_id
        # A removal before this moment did not find the turn in the list.
        turn.stop_wanted = remote is not None and not self.is_known_phone(remote.phone_id)
        # Listed before the first wait, so that no limit misses a turn of the desk.
        with self._lock:
            self._turns.setdefault(chat_id, []).append(turn)
        self._held.append(turn)
        try:
            if self.find_folder is not None:
                turn.folder = await asyncio.to_thread(self.find_folder, chat_id)
            if by_desk and self.desk_message is not None:
                await asyncio.to_thread(self.desk_message, chat_id, request)
        except BaseException as error:
            if not isinstance(error, Exception):
                self.finish(turn)
                raise
            logger.warning("The state of a turn for phones is not complete (%s)", type(error).__name__)
        if self.listener is not None:
            self.listener.turn_started(turn)
        return turn

    async def tap(self, turn: LiveTurn, source: AsyncIterator[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
        """Keep each event of a turn on its way to the client.

        Args:
            turn: The turn.
            source: Its events.

        Yields:
            The events, with the names of the devices that sent or answered.
        """
        try:
            async with aclosing(cast(AsyncGenerator[dict[str, Any]], source)) as events:
                async for event in events:
                    named = self._with_device(turn, event)
                    if self.name_card is not None and _asks(event) and (event.get("data") or {}).get("parent_id"):
                        named = await self._named(turn, named)
                    self._note(turn, named)
                    text = turn.add(named)
                    self._fit()
                    if self.listener is not None:
                        self.listener.turn_event(turn, named, text)
                    yield named
        finally:
            # A detached turn ends after its last save.
            if not turn.detached:
                self.finish(turn)

    def held_bytes(self) -> int:
        """Return the memory that the events of all turns need."""
        self._held = [turn for turn in self._held if turn.size or not turn.ended]
        return sum(turn.size for turn in self._held)

    def _fit(self) -> None:
        """Forget the oldest events of the largest turns until all turns fit into the limit."""
        left = self.held_bytes() - MAX_HELD_BYTES
        while left > 0:
            largest = max(self._held, key=lambda turn: turn.size)
            if len(largest.texts) < 2:
                return
            before = largest.size
            largest.forget_oldest()
            left -= before - largest.size

    async def _named(self, turn: LiveTurn, event: dict[str, Any]) -> dict[str, Any]:
        """Add the subagent to a request, when its name is known.

        Args:
            turn: The turn.
            event: The request.

        Returns:
            The event.
        """
        assert self.name_card is not None
        try:
            return await asyncio.to_thread(self.name_card, turn, event)
        except Exception as error:
            logger.warning("A request of a subagent has no name (%s)", type(error).__name__)
            return event

    @staticmethod
    def _with_device(turn: LiveTurn, event: dict[str, Any]) -> dict[str, Any]:
        """Add who sent a text or answered a request.

        Args:
            turn: The turn.
            event: The event. It does not change.

        Returns:
            The event with the names.
        """
        name, data = event.get("event"), event.get("data")
        if not isinstance(data, dict):
            return event
        more: dict[str, Any] = {}
        if name == "conversation_meta":
            more = {"turn_id": turn.id, **({DEVICE_KEY: turn.device} if turn.device else {})}
        elif name == "steer_applied" and (device := turn.steer_device(str(data.get("text")))) is not None:
            more = {DEVICE_KEY: device}
            turn.drop_steer(str(data.get("text")), device)
        elif name in ("approval_resolved", "user_input_resolved") and not data.get("expired"):
            call_id = str(data.get("id") or data.get("request_id"))
            asked, title = turn.asked.get(call_id, (time.monotonic(), ""))
            if call_id not in turn.answered:
                # Nothing for an answer of the desk: a phone can have any name, also the one of the desk.
                more = {"expired": True} if time.monotonic() - asked >= APPROVAL_TIMEOUT_SECONDS else {}
            else:
                more = {"answered_by": turn.answered[call_id]}
                kind = "approval" if name == "approval_resolved" else "question"
                decision = {"approved": data.get("approved") is True} if kind == "approval" else {}
                turn.answers.append({"id": call_id, "kind": kind, "title": title, **decision, **more})
        return {**event, "data": {**data, **more}} if more else event

    @staticmethod
    def _note(turn: LiveTurn, event: dict[str, Any]) -> None:
        """Keep which requests wait.

        Args:
            turn: The turn.
            event: The event.
        """
        name, data = event.get("event"), event.get("data")
        if not isinstance(data, dict):
            return
        if _asks(event):
            turn.asked[str(data.get("id") or data.get("request_id"))] = (time.monotonic(), _title(data))
        if name == "pending_approval":
            approval = approval_of(turn.id, turn.folder, data)
            if approval is not None:
                # A request that is too large stays cut and marked, so nobody can approve it.
                turn.approvals[approval["call_id"]] = approval_to_show(approval)
        elif name == "user_input_request":
            questions = questions_of(turn.id, data)
            if questions is not None:
                turn.questions[questions["call_id"]] = questions
        elif name in ("approval_resolved", "approval_expired"):
            turn.approvals.pop(str(data.get("id")), None)
        elif name == "tool_end" and turn.approvals.pop(str(data.get("id")), None) is not None:
            turn.withdrawn.add(str(data.get("id")))
        elif name == "user_input_resolved":
            turn.questions.pop(str(data.get("request_id")), None)

    def detach(self, response: _OwnsLiveTurn, *, failed: str, deleted: str) -> Any:
        """Let a task of the server read a turn, as a wake turn does, so that its client only follows it.

        Args:
            response: The turn's response.
            failed: The last text of a turn that broke.
            deleted: The last text of a turn whose chat was deleted.

        Returns:
            The response for the client. It is the same one for a turn that is not followed.
        """
        turn = response.live
        if turn is None:
            return response
        turn.detached = True

        async def run() -> None:
            """Read the turn to its end."""
            if turn.stop_wanted and turn.take_back is not None:
                try:
                    await response.close()
                    await asyncio.to_thread(turn.take_back)
                except Exception as error:
                    logger.warning("The message of a removed phone was not taken back (%s)", type(error).__name__)
                finally:
                    self.finish(turn)
                return
            try:
                try:
                    with stoppable_turn(response.conversation_id, response.turn_end) as scope:
                        if turn.stop_wanted:
                            turn.end.record("stopped")
                            scope.cancel()
                        async for _ in response.body_iterator:
                            pass
                finally:
                    await response.close()
            except Exception:
                turn.failed = True
                logger.exception("A turn failed")
            finally:
                self.finish(turn)

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return DetachedResponse(turn, response, failed, deleted)

    def finish(self, turn: LiveTurn) -> None:
        """Note that a turn is over.

        Args:
            turn: The turn.
        """
        if turn.ended:
            return
        turn.ended = True
        turn.approvals.clear()
        turn.questions.clear()
        failed = turn.failed or turn.end.cause == "failed"
        failed = failed or turn.last_event in _FAILED_EVENTS
        with self._lock:
            turns = self._turns.get(turn.chat_id, [])
            if turn in turns:
                turns.remove(turn)
            if not turns:
                self._turns.pop(turn.chat_id, None)
            self._outcomes[turn.chat_id] = "failed" if failed else "done"
            self._outcomes.move_to_end(turn.chat_id)
            if len(self._outcomes) > _ENDED_KEPT:
                self._outcomes.popitem(last=False)
            for call_id, device in turn.answered.items():
                self._phone_answers[turn.username, call_id] = device
            while len(self._phone_answers) > _ENDED_KEPT:
                self._phone_answers.popitem(last=False)
        turn.wake()
        turn.free()
        if self.listener is not None:
            self.listener.turn_ended(turn)

    def running(self, chat_id: str) -> tuple[LiveTurn, ...]:
        """Return the turns of a chat that run now.

        Args:
            chat_id: The chat.

        Returns:
            The turns, oldest first.
        """
        with self._lock:
            return tuple(self._turns.get(chat_id, ()))

    def all_running(self) -> tuple[LiveTurn, ...]:
        """Return every turn that runs now."""
        with self._lock:
            return tuple(turn for turns in self._turns.values() for turn in turns)

    def answered_by_phone(self, username: str, call_id: str) -> str | None:
        """Tell which phone answered a request before the desk.

        Args:
            username: The local user.
            call_id: The request.

        Returns:
            The name of the phone, or ``None``.
        """
        with self._lock:
            turns = [turn for turns in self._turns.values() for turn in turns if turn.username == username]
            device = next((turn.answered[call_id] for turn in turns if call_id in turn.answered), None)
            return device or self._phone_answers.get((username, call_id))

    def outcome(self, chat_id: str) -> str | None:
        """Tell how the last turn of a chat ended.

        Args:
            chat_id: The chat.

        Returns:
            ``done`` or ``failed``, or ``None`` when no turn ended in this process.
        """
        with self._lock:
            return self._outcomes.get(chat_id)


def _asks(event: Mapping[str, Any]) -> bool:
    """Tell whether an event is a request to the person.

    Args:
        event: The event.

    Returns:
        True for an approval and for a question.
    """
    return event.get("event") in ("pending_approval", "user_input_request")


def _title(data: Mapping[str, Any]) -> str:
    """Return the short text of a request.

    Args:
        data: The data of the event.

    Returns:
        The title or the tool of an approval, or the first question.
    """
    questions = data.get("questions") or [{}]
    text = data.get("title") or data.get("tool") or questions[0].get("question") or ""
    return str(text)[:_TITLE_CHARS]


live_turns = LiveTurns()
