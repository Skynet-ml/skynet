"""Know what the turns of local chats do while phone control is on (SKY-1706).

While phone control is off, :meth:`LiveTurns.open` gives nothing, and a turn is the body of its HTTP response as
before. While it is on, a task of the server runs each turn of a message, and the desktop window follows its log
(:mod:`core.api.routers.turn_events`). So a closed window does not end the turn.

A :class:`LiveTurn` has what the log does not have: the mode, the requests that wait, and who sent or answered. It also
keeps the events as JSON for the phones, because the log cannot give them:

* A new phone needs the events and its place in the feed of the chat from one moment. The log stores an event a moment
  after the turn sent it, and it can only be read with a wait.
* The turns that Claude Code or a schedule begins have no log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Collection, Mapping
from contextlib import AbstractContextManager, aclosing
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol, cast
from uuid import uuid4

from ...constants import WAKE_MARK
from ...remote_control.protocol import approval_to_show
from ...service_gateway.agents.chat_stop import TurnEnd, stop_ending
from ...service_gateway.agents.generalist import APPROVAL_TIMEOUT_SECONDS, TurnContext
from ..chat_providers.base import ChatMode
from .feed import held_bytes
from .policy import normalize_mode
from .requests import approval_of, questions_of, session_reach

# How long a turn waits for one look at the files of its folder.
LOOK_SECONDS = 5.0
logger = logging.getLogger(__name__)

# How a phone reads the desk in ``chat.answered``. The window and the stored reply name only phones.
DESK = "computer"
SETTINGS_KEY = "turn_settings"
DEVICE_KEY = "from_device"
# What all turns together hold, in bytes of memory. The largest one loses its oldest events first.
MAX_HELD_BYTES = 32 * 1024 * 1024
# What a list needs for each text beside the text.
_EVENT_BYTES = 64
_ENDED_KEPT = 200
_TITLE_CHARS = 200
# What gives a chat back to the lists after its turn: the last event of a turn that failed.
_FAILED_EVENTS = frozenset({"error"})
# What a restart of the app must know about a turn changes with these events.
_OPEN_EVENTS = frozenset(
    {
        "pending_approval",
        "approval_resolved",
        "approval_expired",
        "user_input_request",
        "user_input_resolved",
        "steer_applied",
    }
)
# A turn from before this moment ran in another process, which is gone.
PROCESS_STARTED = datetime.now(UTC)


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
    # The account of the CLI. ``None`` is the one that the chat has when the turn starts.
    account: str | None = None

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
            "cli_account": self.account,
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
            account=request.cli_account,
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
    # The id with which a window can follow the turn again. It is another one only for a new chat of a phone.
    log_id: str = ""
    started_at: int = field(default_factory=lambda: int(time.time() * 1000))
    # The JSON of each event. Only this is held, and :attr:`events` reads it again.
    texts: deque[str] = field(default_factory=deque, repr=False)
    last_event: str | None = None
    # The answer is complete. The turn can still wait for late thinking labels.
    is_answered: bool = False
    # The CLI started this turn by itself.
    is_wake: bool = False
    # The turn has nothing for the person: a self-started turn with no reply, or a message that did not run.
    is_silent: bool = False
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
    # The calls that did not end, and the requests, by id: the data of their events. ``left`` has the ids of the calls
    # that left work running.
    calls: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    requests: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    left: set[str] = field(default_factory=set, repr=False)
    # When each request came, on the monotonic clock, and its short text. The approval of a host CLI does not say that its time ended.
    asked: dict[str, tuple[float, str]] = field(default_factory=dict, repr=False)
    # The texts that phones sent into the turn, with the name of each phone that sent the same one, oldest first. Then
    # their ids in the steer store.
    steers: dict[str, list[str]] = field(default_factory=dict, repr=False)
    steer_ids: dict[str, Any] = field(default_factory=dict, repr=False)
    # One at a time takes the unread texts of the ended turn, because a text can come while another one does it.
    unread_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    # The ids of the texts that nobody can read from the turn any more, but that have no other place yet.
    taken_back: set[str] = field(default_factory=set, repr=False)
    # The queued messages that were unread texts of the turn. A later unread text goes behind them.
    requeued: set[str] = field(default_factory=set, repr=False)
    # The requests that ended with no answer event, because their call was cancelled.
    withdrawn: set[str] = field(default_factory=set, repr=False)
    # Takes the message of a phone back, when the turn must not take its first step.
    take_back: Callable[[], None] | None = field(default=None, repr=False)
    # The task that drives the model or the CLI, and whether it was told to stop.
    work: TurnContext | None = field(default=None, repr=False)
    # A stop that came before the task of the turn took its first step.
    stop_wanted: bool = False
    # Compares the files of the folder with their state before the turn, and stores the result. It blocks.
    compare: Callable[[], None] | None = field(default=None, repr=False)
    ended: bool = False
    failed: bool = False
    # Set at the end, for a command that waits for it.
    over: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def events(self) -> list[dict[str, Any]]:
        """Return the events that are still here, oldest first. Each call reads them again, in any thread."""
        return [json.loads(text) for text in self.texts.copy()]

    def waits(self) -> bool:
        """Tell whether the turn only waits for the person. Safe to call from any thread.

        Returns:
            False also when a call works that no open request explains, or when nobody can tell.
        """
        calls, after = self.calls.copy(), time.monotonic() - APPROVAL_TIMEOUT_SECONDS
        # The turn goes on after the limit, also when no event closes the request.
        requests = {
            key: data
            for key, data in self.requests.copy().items()
            if (key in self.approvals or key in self.questions) and self.asked[key][0] > after
        }
        if not requests or self.left:
            return False
        waiting: set[str] = set()
        for key, data in requests.items():
            own = [call_id for call_id, call in calls.items() if key == call_id or _is_for(data, call)]
            # A subagent waits for its call, and the agent that started it waits for the subagent.
            for step in (next((call_id for call_id in own if call_id not in waiting), None), data.get("parent_id")):
                while step in calls and step not in waiting:
                    waiting.add(step)
                    step = calls[step].get("parent_id")
        return waiting == calls.keys()

    def is_stopping(self) -> bool:
        """Tell whether the turn was told to stop, and its model or CLI did not end yet."""
        work = self.work
        return work is not None and work.stopped and work.task is not None and not work.task.done()

    def open_requests(self) -> list[dict[str, Any]]:
        """Return the approvals and questions that wait now, in the form of the history."""
        kinds = {**dict.fromkeys(self.approvals, "approval"), **dict.fromkeys(self.questions, "question")}
        return [
            {"id": call_id, "kind": kind, "title": self.asked.get(call_id, (0.0, ""))[1]}
            for call_id, kind in kinds.items()
        ]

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

    def add(self, event: dict[str, Any]) -> str:
        """Append an event.

        Args:
            event: The stream event.

        Returns:
            Its JSON text for a phone.
        """
        name = event.get("event")
        if name == "conversation_meta" and isinstance(event.get("data"), dict):
            # A phone knows the turn by this id in each other message.
            event = {**event, "data": {**event["data"], "turn_id": self.id}}
        text = json.dumps(event, ensure_ascii=False, default=str)
        # A lone surrogate from a tool cannot go into UTF-8.
        text = text.encode("utf-8", "replace").decode()
        self.texts.append(text)
        self.last_event = name
        self.is_answered = self.is_answered or name == "done"
        self.size += held_bytes(text) + _EVENT_BYTES
        return text

    def forget_oldest(self) -> None:
        """Forget the oldest event."""
        self.size -= held_bytes(self.texts.popleft()) + _EVENT_BYTES
        self.dropped += 1

    def stop(self) -> bool:
        """Stop the turn, as the user's Stop does. Safe to call from any thread.

        Returns:
            Whether the turn ran.
        """
        self.stop_wanted = True
        return stop_ending(self.end)


class TurnListener(Protocol):
    """What the bridge learns about turns. All calls come on the event loop, and must not block."""

    def turn_started(self, turn: LiveTurn) -> None:
        """Learn that a turn runs, and that its message is stored."""

    def turn_event(self, turn: LiveTurn, event: Mapping[str, Any], text: str) -> None:
        """Get one event and its JSON text."""

    def turn_ended(self, turn: LiveTurn) -> None:
        """Learn that a turn is over and that its reply is stored."""


class LiveTurns:
    """The turns of the local chats, while phone control is on."""

    def __init__(self) -> None:
        """Start with phone control off."""
        self._lock = threading.Lock()
        self._turns: dict[str, list[LiveTurn]] = {}
        self._outcomes: OrderedDict[str, str] = OrderedDict()
        # The requests of ended turns that a phone answered, for an answer of the desk that comes just after.
        self._phone_answers: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._username: str | None = None
        self.listener: TurnListener | None = None
        # The ended turns with texts that no queue has yet.
        self._left: list[LiveTurn] = []
        # Finds the approved folder of a chat, and names the subagent that a request comes from. Both may block.
        self.find_folder: Callable[[str], tuple[str, str]] | None = None
        self.name_card: Callable[[LiveTurn, dict[str, Any]], dict[str, Any]] | None = None
        self.desk_message: Callable[[str, Any], None] | None = None
        # Corrects a message of the desk whose settings are older than a change of a phone. It may block.
        self.desk_request: Callable[[str, Any], Any] | None = None
        # Stores what waits in a turn, for a restart of the app. It may block.
        self.keep_open: Callable[[LiveTurn], None] | None = None
        # Looks at the files of the folder before a turn, and returns the function for ``LiveTurn.compare``. It blocks.
        self.look: Callable[[LiveTurn], Callable[[], None] | None] | None = None
        # Ends what a phone allowed for a turn that ends after phone control went off, so with no listener.
        self.ended_unheard: Callable[[LiveTurn], None] | None = None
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

    async def for_turn(self, username: str, request: Any) -> Any:
        """Return the message that a turn of the desk runs with.

        Args:
            username: The local user.
            request: The ``GeneralistAgentRequest`` of a person at the desk.

        Returns:
            The message, corrected when its settings are older than a change of a phone.
        """
        if self.desk_request is None or request.conversation_id is None or not self.is_on(username):
            return request
        return await asyncio.to_thread(self.desk_request, request.conversation_id, request)

    def listen(self, listener: TurnListener, username: str) -> list[LiveTurn]:
        """Start to tell a listener about the turns.

        Args:
            listener: The listener.
            username: The local user.

        Returns:
            The turns of the user that ended before, and that still have texts which they did not read.
        """
        with self._lock:
            self.listener = listener
            left = [turn for turn in self._left if turn.username == username]
            self._left = [turn for turn in self._left if turn.username != username]
        return left

    def keep_left(self, turn: LiveTurn) -> None:
        """Keep an ended turn whose texts did not get into a queue, for the next :meth:`listen`.

        Args:
            turn: The ended turn.
        """
        with self._lock:
            if turn not in self._left:
                self._left.append(turn)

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
        turn_id: str | None = None,
        remote: RemoteTurn | None = None,
        by_desk: bool = False,
    ) -> LiveTurn | None:
        """Follow a turn whose message is stored and whose stream did not start.

        Args:
            username: Who runs the turn.
            chat_id: The stored chat.
            request: The ``GeneralistAgentRequest``.
            end: The end of the turn.
            turn_id: The id of the turn in the turn log.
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
            is_wake=request.user_message == WAKE_MARK,
            steer_key=request.steer_key,
            phone_id=remote.phone_id if remote else None,
            device=remote.device if remote else None,
        )
        turn.log_id = turn_id or turn.id
        turn.id = remote.turn_id if remote is not None and remote.turn_id is not None else turn.log_id
        # A removal before this moment did not find the turn in the list.
        turn.stop_wanted = remote is not None and not self.is_known_phone(remote.phone_id)
        # Listed before the first wait, so that no limit misses a turn of the desk.
        with self._lock:
            self._turns.setdefault(chat_id, []).append(turn)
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
                # Only a turn with a log goes on after its last save, where the second look is. The source did not
                # take its first step yet, so no program of the turn works.
                if self.look is not None and turn.folder[0] and turn.end.detached:
                    turn.compare = await self._in_time(partial(self.look, turn))
                async for event in events:
                    named = self._with_device(turn, event)
                    if self.name_card is not None and _asks(event) and (event.get("data") or {}).get("parent_id"):
                        named = await self._named(turn, named)
                    self._note(turn, named)
                    if event.get("event") in _OPEN_EVENTS:
                        await self.save_open(turn)
                    text = turn.add(named)
                    self._fit()
                    if self.listener is not None:
                        self.listener.turn_event(turn, named, text)
                    yield named
        except Exception:
            turn.failed = True
            raise
        finally:
            # A turn with a log ends after its last save.
            if not turn.end.detached:
                self.finish(turn)

    async def compare(self, turn: LiveTurn) -> None:
        """Compare the files of the folder with their state before the turn, after the turn stored its reply.

        Args:
            turn: The turn.
        """
        if turn.compare is not None:
            await self._in_time(turn.compare)

    async def _in_time(self, work: Callable[[], Any]) -> Any:
        """Run one look at the files in a thread. An error or a slow disk changes nothing for the turn.

        Args:
            work: The look. It ends by itself soon after the limit.

        Returns:
            Its result, or ``None`` when it failed or was too slow.
        """
        try:
            return await asyncio.wait_for(asyncio.to_thread(work), LOOK_SECONDS)
        except Exception as error:
            logger.info("The files of a turn were not compared (%s)", type(error).__name__)
            return None

    async def save_open(self, turn: LiveTurn) -> None:
        """Store what waits in a turn. An error changes nothing for the turn.

        Args:
            turn: The turn.
        """
        if self.keep_open is None:
            return
        try:
            await asyncio.to_thread(self.keep_open, turn)
        except Exception as error:
            logger.warning("What waits in a turn was not stored (%s)", type(error).__name__)

    def held_bytes(self) -> int:
        """Return the memory that the events of all turns need."""
        return sum(turn.size for turn in self.all_running())

    def _fit(self) -> None:
        """Forget the oldest events of the largest turns until all turns fit into the limit."""
        left = self.held_bytes() - MAX_HELD_BYTES
        while left > 0:
            largest = max(self.all_running(), key=lambda turn: turn.size)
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
            more = {DEVICE_KEY: turn.device} if turn.device else {}
            if turn.end.detached:
                more["turn_id"] = turn.log_id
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
            key = str(data.get("id") or data.get("request_id"))
            turn.asked[key], turn.requests[key] = (time.monotonic(), _title(data)), data
        call_id = str(data.get("id"))
        if name == "tool_start":
            turn.calls[call_id] = data
        elif name == "tool_end":
            turn.calls.pop(call_id, None)
            if data.get("background"):
                turn.left.add(call_id)
        elif name == "background_end":
            turn.left.discard(call_id)
        if name in ("approval_resolved", "approval_expired", "tool_end", "user_input_resolved"):
            turn.requests.pop(str(data.get("id") or data.get("request_id")), None)
        if name == "pending_approval":
            approval = approval_of(turn.id, turn.folder, data)
            if approval is not None:
                reach = session_reach(data)
                if reach is None:
                    # The phone gets no button that the computer would refuse.
                    approval["choices"] = [choice for choice in approval["choices"] if choice != "accept_for_session"]
                else:
                    approval["session_reach"] = reach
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
        elif name == "steer_applied":
            for message_id in data.get("ids") or ():
                turn.steer_ids.pop(str(message_id), None)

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
            # Under the lock, so that a listener that comes now gets the turn in one of the two ways.
            listener = self.listener
            if listener is None and turn.steer_ids:
                self._left.append(turn)
        turn.texts.clear()
        turn.size = 0
        turn.over.set()
        if listener is not None:
            listener.turn_ended(turn)
        elif self.ended_unheard is not None:
            self.ended_unheard(turn)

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

    def note_lost(self, chat_ids: Collection[str]) -> None:
        """Show each chat as failed whose turn ended with the app before this one.

        Args:
            chat_ids: The chats.
        """
        with self._lock:
            self._outcomes |= dict.fromkeys(chat_ids, "failed")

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


def _is_for(request: Mapping[str, Any], call: Mapping[str, Any]) -> bool:
    """Tell whether a request of a host CLI is about a call. The two have different ids.

    Args:
        request: The data of the request.
        call: The data of the call.

    Returns:
        False also when nothing links them.
    """
    asked, given = request.get("arguments") or {}, call.get("arguments") or {}
    if "questions" in request:
        texts = [question.get("question") for question in request["questions"]]
        shown = given.get("questions")
        return isinstance(shown, list) and texts == [
            str(question.get("question")).strip() for question in shown if isinstance(question, dict)
        ]
    # Codex names the call. Each other CLI sends the same arguments, or only the command.
    if asked.get("itemId"):
        return asked["itemId"] == call.get("id")
    detail = request.get("detail")
    return bool(given) and (asked == given or (bool(detail) and given.get("command") == detail))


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
