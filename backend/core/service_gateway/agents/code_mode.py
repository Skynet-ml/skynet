"""Let the model call its tools from one script instead of one reply at a time.

With code mode on, the model gets one ``run_code`` tool in place of most tool
schemas. It writes JavaScript that calls the tools as functions, so calls
overlap, a loop needs no model call per step, and only what the script logs
or ends with enters the context.

* **Where the code runs.** In a QuickJS WebAssembly machine inside the turn's
  Pi process (``pi_extensions/skynet-code-mode.ts``), on hosted and on desktop.
  It has no files, network, environment or modules. Its only way out is a tool
  call that comes back here through the turn's bridge.
* **What a nested call may do.** The same as a direct call: it runs the
  program's own tool object, so the chat mode, the approval card, the
  auto-review and the audit rows apply. In Auto the whole script also passes
  the review before it runs.
* **Order.** Calls start in the script's order and overlap. Calls that change
  the same shared thing run one after the other (``resource``).
* **State.** The machine's memory stays between the scripts of one chat. A
  turn saves it at its end, and the next turn of that chat loads it.
* **Fallback.** The model sees ``run_code`` only after the extension reports
  that the machine works. Without that report the turn keeps its normal tools.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol
from uuid import uuid4

from ...billing.signals import BudgetReached
from .approval_choices import approval_comments
from .code_mode_text import (
    MAX_OUTPUT_CHARS,
    MAX_PART_CHARS,
    NOT_STARTED,
    NOT_STORED,
    OLD_VARIABLES,
    OUTPUT_FOLDER,
    REPLY_NOT_KEPT,
    REPORTED_CALLS,
    STATE_NOT_KEPT,
    EndedCall,
    as_text,
    call_lines,
    counted,
    cut,
    json_line,
    marked,
    name_list,
    plain,
    report_notes,
    result_text,
    row_outcome,
    short_arguments,
    spec_parameters,
    tool_description,
)
from .deferred_tools import _score
from .pi_bridge import joined_turn_stop, turn_stopped
from .read_only_tools import READ_ONLY_TOOLS
from .repo_browser import script_reads
from .tool_images import result_images

logger = logging.getLogger(__name__)

RUN_CODE_TOOL = "run_code"
# The ``kind`` of the script's chat row; its nested rows name it as their parent.
CODE_ROW_KIND = "code"
# The row of ``searchTools`` and ``describeTool``.
_SEARCH_ROW = "search_tools"
# :data:`.subagents.SUBAGENT_TOOL`, which imports this module's caller. Its row holds its own transcript.
_SUBAGENT = "subagent"

# Both limits hold twice: the extension gets them from here and keeps a call past them from becoming
# a request, and this module refuses what still arrives. Searches count too. One call costs the
# backend about 2 ms of processor time, so a full script holds one core for about 20 seconds on a
# server that others share, and for about 100 seconds in the Mac app.
_HOSTED_CALLS = 10_000
_LOCAL_CALLS = 50_000
MAX_CONCURRENT_CALLS = 10
# The time that a script waits for the user does not count.
SCRIPT_SECONDS = 600.0
# How long a script may compute by itself; the machine keeps this clock.
COMPUTE_MS = 30_000
COMPUTE_MAX_MS = 600_000
# One backend process holds the machines of many users; the Mac app has one.
_HOSTED_MEMORY = 256 * 1024 * 1024
_LOCAL_MEMORY = 1024 * 1024 * 1024
MAX_STATE_BYTES = 8 * 1024 * 1024
STATE_DAYS = 7
MAX_IMAGES = 8
# Past these, a row waits: the chat and its history show the first and the last calls and a count.
SHOWN_CALLS = 100
LAST_CALLS = 20
_SEARCH_RESULTS = 8
_SEARCH_MAX = 25
_INPUT_CHARS = 6_000
_SEARCH_CHARS = 13_000
_DESCRIBE_CHARS = 4_000
_DESCRIBE_CONNECTOR_CHARS = 20_000
_TICK_SECONDS = 0.25
_CANCEL_WAIT_SECONDS = 12.0
# How long the end of a turn waits for the store. A later write is still right: it changes nothing after a newer turn.
_SAVE_WAIT_SECONDS = 2.0

# What :class:`CodeMode`'s ``resource`` names for a call that no other call may overlap.
EVERYTHING = "*"

_LOST = (
    "The variables and functions of the scripts before this one are gone, because {why}. "
    "Build again what you still need."
)
_RESETS = {
    # The words for earlier scripts say "can", because a state that is too large to keep is lost with its machine.
    "stop": "This script did not stop in time, so its variables are lost. Those of earlier scripts can be lost too.",
    "memory": (
        "The machine could not keep the variables of this script, so they are lost. The usual cause is too much "
        "memory: look for a loop with no end, or keep less in variables."
    ),
    "crash": "The machine ended, so the variables of this script are lost. Those of earlier scripts can be lost too.",
}


@dataclass(frozen=True)
class SavedMachine:
    """The machine's memory after a chat's last script."""

    # Names the build of the machine that wrote ``data``; another build cannot read it.
    key: str
    # ``None`` when it was too large to keep or too old, and empty when there were no variables to keep.
    data: bytes | None


_NO_VARIABLES = SavedMachine(key="", data=b"")


@dataclass(frozen=True)
class LoadedMachine:
    """What the earlier turns of a chat left."""

    # The last machine that was saved, or ``None`` when the store does not have the machine of an earlier script.
    machine: SavedMachine | None = None
    # The marks of earlier scripts whose changes are not in ``machine``, and of cuts of the chat's history,
    # until a result told the model.
    unsaved: tuple[str, ...] = ()


class StateStore(Protocol):
    """Where a chat keeps its machine; :class:`core.storage.code_state.CodeState` is the real one."""

    def begin(self, turn: str, *, ran_before: bool = False) -> LoadedMachine:
        """Make a turn the only one that may write the machine, and read what the earlier turns left.

        Args:
            turn: The id of the turn that starts.
            ran_before: Whether the chat's history has a script, for a chat that the store does not know.

        Returns:
            What the earlier turns left.
        """
        ...

    def mark_unsaved(self, turn: str) -> bool:
        """Mark that a script of the turn is about to change the variables, also when a newer turn started.

        Args:
            turn: The turn's id.

        Returns:
            ``False`` when a newer turn started, so that this one cannot save.
        """
        ...

    def save(
        self, turn: str, machine: SavedMachine | None, *, unsaved: bool = False, told: Collection[str] = ()
    ) -> None:
        """End a turn, and keep its machine unless a newer turn started.

        The turn's own marks go, unless its changes are lost.

        Args:
            turn: The turn's id.
            machine: The machine, or ``None`` when the turn has no change that the model still counts on.
            unsaved: Whether the next turn must tell the model that variables can be missing or old.
            told: The marks of earlier scripts and history cuts that the model knows of now.
        """
        ...

    def write_output(self, name: str, text: str) -> bool:
        """Keep the full text of a result that was cut.

        Args:
            name: Its path, as the model reads it.
            text: The text.

        Returns:
            Whether the text was stored.
        """
        ...

    def read_output(self, name: str) -> str | None:
        """Read such a text.

        Args:
            name: Its path.

        Returns:
            The text, or ``None`` when it is not there.
        """
        ...


class CallJournal(Protocol):
    """Where a chat keeps each change of its scripts while the turn runs."""

    def record(self, run: str, title: str, started: tuple[int, str, dict[str, Any]], ended: dict[int, str]) -> None:
        """Store a call that starts now, before its tool runs, and the ends since the last record.

        Args:
            run: The script's id.
            title: What the script does.
            started: The call's place in the script, its tool and its short arguments.
            ended: The end state of earlier calls, by their place.
        """
        ...

    def record_ends(self, run: str, ended: dict[int, str]) -> None:
        """Store how calls ended.

        Args:
            run: The script's id.
            ended: The end state of the calls, by their place.
        """
        ...


class _TurnStore:
    """The store of a run that has no saved chat: it ends with the turn."""

    def __init__(self) -> None:
        """Start empty."""
        self._outputs: dict[str, str] = {}

    def begin(self, turn: str, *, ran_before: bool = False) -> LoadedMachine:
        """Say that no script ran.

        Args:
            turn: The turn's id.
            ran_before: Whether the chat's history has a script.

        Returns:
            Nothing from an earlier turn.
        """
        return LoadedMachine()

    def mark_unsaved(self, turn: str) -> bool:
        """Do nothing, because no later turn can read an old machine.

        Args:
            turn: The turn's id.

        Returns:
            ``True``.
        """
        return True

    def save(
        self, turn: str, machine: SavedMachine | None, *, unsaved: bool = False, told: Collection[str] = ()
    ) -> None:
        """Drop the machine, because no later turn can read it.

        Args:
            turn: The turn's id.
            machine: The machine.
            unsaved: Whether the machine misses changes.
            told: The marks that the model knows of.
        """

    def write_output(self, name: str, text: str) -> bool:
        """Keep a full text until the turn ends.

        Args:
            name: Its path.
            text: The text.

        Returns:
            ``True``.
        """
        self._outputs[name] = text
        return True

    def read_output(self, name: str) -> str | None:
        """Read such a text.

        Args:
            name: Its path.

        Returns:
            The text, or ``None``.
        """
        return self._outputs.get(name)


@dataclass
class _Call:
    """One tool call that a script made."""

    script: _Script
    seq: int
    name: str
    # waiting, running, ok, error, skipped (it never started) or unsure (it was interrupted).
    state: str = "waiting"
    # The approvals that this call waits for: its own, and those of a subagent that it started.
    asking: set[str] = field(default_factory=set)
    # The id of the call's own chat row; a subagent sends the rows of its tools too.
    row: str = ""
    # The call of another script that runs the subagent that this script belongs to.
    outer: _Call | None = None
    # The stop came while the call waited for the user; an approval in that moment clears it.
    held: bool = False
    # Set by a ``tool_end`` with an error status: some tools return their error as a value.
    failed: bool = False
    # What the script got, for the report of a script that stopped.
    result: str = ""
    # How long all of it was; ``result`` is only its start.
    result_length: int = 0
    # The row's events while the chat does not show the call; ``None`` when it does.
    hidden: list[dict[str, Any]] | None = None
    # A thread sends the hidden events now, so new events wait behind them.
    showing: bool = False
    # Whether the journal has the call, so that it needs the call's end too.
    recorded: bool = False
    work: asyncio.Future[Any] | None = None

    @property
    def open(self) -> bool:
        """Report whether the call did not end yet.

        Returns:
            ``True`` while it waits or runs.
        """
        return self.state in ("waiting", "running")

    @property
    def reads(self) -> bool:
        """Report whether the call changes nothing.

        Returns:
            ``True`` for a read-only tool.
        """
        return self.name in READ_ONLY_TOOLS

    def hold(self, event: dict[str, Any], row: bool) -> bool:
        """Keep back an event of a call that the chat does not show.

        Args:
            event: The stream event.
            row: Whether it opens or ends the call's row.

        Returns:
            Whether the event waits. If not, the caller sends it.
        """
        with self.script.rows_lock:
            if self.hidden is None or not (row or self.showing):
                return False
            self.hidden.append(event)
            return True

    def show(self, emit: Callable[[dict[str, Any]], None], *more: dict[str, Any]) -> None:
        """Send the events that were kept back, and let the later ones pass.

        The tool's thread and the script's end can both do this. The first one
        sends the events of both, in order, and holds no lock while it sends.

        Args:
            emit: Receives the events.
            *more: Events to send after them.
        """
        with self.script.rows_lock:
            self.hidden = [*(self.hidden or []), *more]
            if self.showing:
                return
            self.showing = True
        while True:
            with self.script.rows_lock:
                events, self.hidden = self.hidden, []
                if not events:
                    self.hidden = None
                    self.showing = False
                    return
            for event in events:
                emit(event)

    def interrupt(self) -> None:
        """Set the end state of a call that a stop kept from its own end."""
        if self.open:
            self.state = "skipped" if self.state == "waiting" or self.held else "unsure"

    def keep_result(self, value: Any) -> None:
        """Keep the start of what the script got, for the report of a script that could not show it.

        Args:
            value: All of it, as JSON data.
        """
        text = json_line(value)
        self.result, self.result_length = text[:2_000], len(text)

    def report(self) -> str:
        """Say what became of the call, for the model.

        Returns:
            The tool's name and what happened.
        """
        if self.state == "skipped":
            return f"{self.name} did not run"
        if self.state == "unsure":
            return f"{self.name} {'was interrupted' if self.reads else 'may have taken effect'}"
        return f"{self.name} {self.state}"


@dataclass
class _Script:
    """One run of ``run_code``."""

    id: str
    loop: asyncio.AbstractEventLoop
    # Only the open calls: a script can make thousands.
    calls: dict[int, _Call] = field(default_factory=dict)
    # For the report, by their place: the last calls, and each earlier one that may have taken effect.
    ended_calls: dict[int, EndedCall] = field(default_factory=dict)
    used: Counter[str] = field(default_factory=Counter)
    next_seq: int = 0
    active: int = 0
    # Tells the tool threads of this script, and no others, to give up.
    stop: threading.Event = field(default_factory=threading.Event)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    searches: int = 0
    refused: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    refusals: int = 0
    images: list[tuple[str, str]] = field(default_factory=list)
    more_images: int = 0
    # The searches that a row or ``held_back`` names; ``searches`` also has the reads of old output.
    finds: int = 0
    # The calls whose tool opened a row, also a kept back one, by whether they only read. A call that
    # was refused before that is not in the count that the chat shows, as nothing there names it.
    rows: Counter[bool] = field(default_factory=Counter)
    # Tools open and end their rows in their own threads. It guards ``rows`` and the calls' hidden events.
    rows_lock: threading.Lock = field(default_factory=threading.Lock)
    # The last calls that the chat does not show yet.
    last: deque[_Call] = field(default_factory=lambda: deque(maxlen=LAST_CALLS))
    # All calls that got no row when they ran, by whether they only read.
    held_back: Counter[bool] = field(default_factory=Counter)
    title: str = ""
    # Whether it may have changed variables that :class:`CodeMode` does not have, until the model reads its result.
    unsaved: bool = False
    # The ends that the journal does not have yet.
    ends: dict[int, str] = field(default_factory=dict)
    # One write at a time, so a call's end never comes before its start.
    journal: asyncio.Lock = field(default_factory=asyncio.Lock)
    started: float = field(default_factory=time.monotonic)
    # The part of the time limit that is used, and when that was last measured.
    spent: float = 0.0
    measured: float = field(default_factory=time.monotonic)
    # Held while the user decides on one call, so a script never shows two approval cards at a time.
    decision: asyncio.Lock = field(default_factory=asyncio.Lock)
    # A call that changes what every other call works in runs alone.
    alone: bool = False
    # Why the script had to stop: the text for the model, and the state that the chat row words itself.
    reason: str = ""
    stopped_as: str = ""
    ended: bool = False

    def tick(self) -> bool:
        """Count the time since the last tick, except while the user decides on a call.

        Returns:
            ``True`` when the script used all its time.
        """
        now = time.monotonic()
        passed, self.measured = now - self.measured, now
        if not any(call.asking for call in self.calls.values()):
            self.spent += passed
        return self.spent > SCRIPT_SECONDS

    def halt(self, reason: str, stopped_as: str) -> None:
        """Stop the script and every call that is still open.

        Args:
            reason: What the model reads.
            stopped_as: The row's state: ``declined``, ``stopped`` or ``time``.
        """
        if self.reason:
            return
        self.reason, self.stopped_as = reason, stopped_as
        self.stop_open()

    def stop_open(self) -> None:
        """Stop the calls that did not end.

        A call that did not start is cancelled. A running one sees the stop
        signal and ends by itself, because a cancel would lose the result of
        a change that took effect.
        """
        self.stop.set()
        for call in self.calls.values():
            if call.open and call.work is not None:
                # A subagent whose tool asks the user did run, and it can have changed something.
                call.held = bool(call.asking) and (call.name != _SUBAGENT or call.row in call.asking)
                if call.asking or call.state == "waiting":
                    call.work.cancel()

    def cancel_open(self) -> None:
        """Cancel every call that did not end, when nothing waits for its result."""
        self.stop_open()
        for call in self.calls.values():
            if call.open and call.work is not None:
                call.work.cancel()

    def keep(self, call: _Call) -> None:
        """Keep what the script's report needs of a call that ended.

        Args:
            call: The call.
        """
        unsure = call.state == "unsure" and not call.reads
        self.ended_calls[call.seq] = EndedCall(call.report(), unsure, call.result, call.result_length)
        # Calls end in any order, and the report names the last ones of the script.
        for seq in sorted(self.ended_calls)[:-REPORTED_CALLS]:
            if not self.ended_calls[seq].unsure:
                del self.ended_calls[seq]

    def refuse(self, name: str, why: str) -> None:
        """Note a call that was refused, for the script's result.

        Args:
            name: The tool.
            why: The reason, whole: the longest one is a decline comment, which the API limits.
        """
        self.refusals += 1
        if len(self.refused) < REPORTED_CALLS:
            self.refused.append(f"{name}: {why}")


_CURRENT: ContextVar[_Call | None] = ContextVar("code_mode_call", default=None)


def observe_calls(emit: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """Wrap a turn's emitter so a script sees the events of its own calls.

    The events carry what the script needs and a tool's return value does not:
    whether the call failed, whether it waits for the user, and whether the
    user declined it. A turn without a script passes through unchanged.

    Args:
        emit: The turn's emitter.

    Returns:
        An emitter that also puts the script's id on its nested tool rows, and
        keeps back the rows of a script that makes very many calls.
    """

    def observed(event: dict[str, Any]) -> None:
        """Send one event, after the script that caused it took note.

        Args:
            event: The stream event.
        """
        call = _CURRENT.get()
        data = event.get("data")
        if call is None or not isinstance(data, dict):
            emit(event)
            return
        kind = event.get("event")
        row_id = str(data.get("id") or "")
        waiting: _Call | None = call
        while waiting is not None:
            if kind == "pending_approval":
                waiting.asking.add(row_id)
            elif kind in ("approval_resolved", "tool_end"):
                waiting.asking.discard(row_id)
            waiting = waiting.outer
        row = kind in ("tool_start", "tool_end")
        if row and not call.row and not data.get("parent_id"):
            call.row = row_id
            with call.script.rows_lock:
                call.script.rows[call.reads] += 1
                # The changes have their own share, so many reads never hide one.
                if call.script.rows[call.reads] > SHOWN_CALLS and call.name != _SUBAGENT:
                    call.hidden = []
        if data.get("parent_id") or (row_id and row_id != call.row):
            # A subagent of this call sent it, so its row and its decision are the subagent's.
            emit(event)
            return
        if row:
            event = {**event, "data": {**data, "parent_id": call.script.id}}
        if kind == "tool_end":
            call.failed = data.get("status") == "error"
        if kind == "approval_resolved" and data.get("approved"):
            call.held = False
        if kind == "pending_approval":
            # The card needs its row, however many rows the chat shows.
            call.show(emit, event)
        elif not call.hold(event, row):
            emit(event)
        if kind == "approval_resolved" and data.get("expired"):
            call.script.refuse(call.name, "nobody answered the approval in time")
            # The next question would wait just as long for the same absent user.
            absent = f"Nobody answered the approval of {call.name} in time, and that stopped the script."
            call.script.loop.call_soon_threadsafe(lambda: call.script.halt(absent, "stopped"))
        elif kind == "approval_resolved" and data.get("approved") is False:
            note = str(data.get("note") or "")
            call.script.refuse(call.name, f"the user declined it{f' and wrote: {note}' if note else ''}")
            if not note:
                # A decline with a note answers that one call; without one the user wants the work to stop.
                reason = f"The user declined {call.name}, and that stopped the script. Do not try the call again."
                call.script.loop.call_soon_threadsafe(lambda: call.script.halt(reason, "declined"))

    return observed


@asynccontextmanager
async def one_decision() -> AsyncGenerator[None]:
    """Let the user decide on one call of a script at a time.

    Outside a script it does nothing, as the turn runs such calls one by one.

    Yields:
        ``None``, when it is this call's turn to ask.
    """
    call = _CURRENT.get()
    if call is None:
        yield
        return
    # The call did not start its work yet, so a stop in the queue can cancel it.
    call.asking.add("queue")
    try:
        async with call.script.decision:
            # Not the script's own signal: a background subagent asks here after its script stopped.
            if turn_stopped():
                raise asyncio.CancelledError
            yield
    finally:
        call.asking.discard("queue")


def _throw(error: str) -> dict[str, Any]:
    """Build the reply that a script gets as an exception.

    Args:
        error: Its message.

    Returns:
        The reply.
    """
    return {"ok": False, "throws": True, "error": error}


class CodeMode:
    """The ``run_code`` tool of one turn."""

    def __init__(
        self,
        emit: Callable[[dict[str, Any]], None],
        direct: Collection[str] = (),
        *,
        connectors: Collection[str] = (),
        resource: Callable[[str, dict[str, Any]], str | None] = lambda _name, _args: None,
        review: Callable[[str, str, str], Awaitable[str]] | None = None,
        store: StateStore | None = None,
        journal: CallJournal | None = None,
        local: bool = False,
        others_work: Callable[[], bool] = lambda: False,
    ) -> None:
        """Start with no script and no tools.

        Args:
            emit: Sends one stream event.
            direct: The tools that the model must call itself, never from a script.
            connectors: The tools of the user's connectors. Only a search shows them.
            resource: Names the shared thing that a call changes, or ``None``. Two calls that
                change the same thing never overlap.
            review: Checks a script before it runs, from its row's id, its description and its code.
                It returns why the script may not run, or an empty text.
            store: Keeps the machine between turns. Without it the state ends with the turn.
            journal: Keeps a short record of every call that can change something. The chat shows a
                limited number of rows and stores them at the turn's end; the record misses no change
                and is there before the call runs.
            local: Whether this is the Mac app, where one user has the machine alone.
            others_work: Whether another agent of the chat works now. Then no call of a script starts early.
        """
        self.others_work = others_work
        self._emit = emit
        self._direct = frozenset(direct) | {RUN_CODE_TOOL}
        self._connectors = frozenset(connectors)
        self._resource = resource
        self._review = review
        self._store = store or _TurnStore()
        self._journal = journal
        self._memory = _LOCAL_MEMORY if local else _HOSTED_MEMORY
        self._max_calls = _LOCAL_CALLS if local else _HOSTED_CALLS
        self._specs: dict[str, dict[str, Any]] = {}
        # What the extension made of each tool: ``{name, js, text, input}``.
        self._tools: dict[str, dict[str, str]] = {}
        self._scripts: dict[str, _Script] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None
        self._offer: Callable[[dict[str, Any], frozenset[str]], None] | None = None
        self._images = False
        self._ran_before = False
        # The id that the store knows this turn by; empty before the start and after the end.
        self._turn = ""
        self._loaded = LoadedMachine()
        self._machine: SavedMachine | None = None
        # Whether a mark was sent to the store, also one whose answer never came.
        self._mark_sent = False
        # Whether the store takes this turn's machine, as far as the last mark knows.
        self._can_save = True
        # One write of a mark or of the turn's end at a time, so that no mark comes after the end.
        self._writes = threading.Lock()
        self._notice = ""
        # A stop or a refusal also covers the other scripts of the same reply.
        self._refused_reply: list[tuple[str, str]] = []

    def bind(
        self,
        specs: list[dict[str, Any]],
        run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        offer: Callable[[dict[str, Any], frozenset[str]], None],
        *,
        images: bool = False,
        ran_before: bool = False,
    ) -> None:
        """Take the turn's tools.

        Args:
            specs: One ``{name, description, parameters}`` function spec per tool.
            run_tool: Runs one tool through the turn's normal path and returns its value.
            offer: Shows the model ``run_code`` in place of the named tools.
            images: Whether the model takes images.
            ran_before: Whether the chat's history has a script.
        """
        self._specs = {spec["name"]: spec for spec in specs if spec["name"] not in self._direct}
        self._run_tool = run_tool
        self._offer = offer
        self._images = images
        self._ran_before = ran_before

    def new_reply(self) -> None:
        """Take note that the model reads the results so far and writes a new reply."""
        self._refused_reply = []

    async def step(self, body: dict[str, Any]) -> dict[str, Any]:
        """Answer one request of the extension.

        Args:
            body: ``{step, ...}``.

        Returns:
            The JSON body, with ``ok``.
        """
        name = body.get("step")
        if name == "tools":
            return await self._offer_tools()
        if name == "ready":
            return self._ready(body["tools"], bool(body.get("restored")))
        if name == "failed":
            logger.warning("Code mode is not available: %s", body.get("error"))
            # The panel words this notice from its kind, in the viewer's language.
            message = "Code mode is not available for this reply, because it could not start."
            notice = {"level": "warning", "kind": CODE_ROW_KIND, "message": message}
            self._emit({"event": "provider_notice", "data": notice})
            return {"ok": True}
        if name == "start":
            return await self._start(str(body["run"]), str(body.get("description") or ""), str(body.get("code") or ""))
        script = self._scripts.get(str(body.get("run")))
        if script is None:
            return _throw("This script does not run.")
        if name == "watch":
            return await self._watch(script)
        if name in ("search", "describe", "output"):
            # An old output opens no row, but it uses up the limit like the others.
            script.searches += 1
            if script.searches > self._max_calls:
                return _throw(_limit_text(self._max_calls))
            if name == "output":
                return await self._read_output(str(body.get("path")))
            return self._look_up(script, name, body)
        if name == "call":
            args = body["args"] if isinstance(body.get("args"), dict) else {}
            return await self._call(script, int(body["seq"]), str(body.get("name")), args)
        if name == "end":
            return await self._end(script, body)
        return {"ok": False, "error": f"Unknown step: {name}"}

    async def close(self) -> None:
        """End the rows of scripts that a stopped turn left open, and keep the machine for the next turn."""
        # The next turn tells the model what no result of this one did.
        unsaved = bool(self._notice)
        for script in list(self._scripts.values()):
            unsaved = unsaved or script.unsaved
            script.cancel_open()
            self._finish(script, "stopped", "", {"state": "stopped"})
            await self._store_ends(script)
        turn, self._turn = self._turn, ""
        machine, self._machine = self._machine, None
        if machine == self._loaded.machine or not (self._can_save or self._notice):
            # Nothing changed, or the model read that this reply cannot keep its variables.
            machine = None
        if turn and self._mark_sent:
            await asyncio.wait({asyncio.ensure_future(self._save(turn, machine, unsaved))}, timeout=_SAVE_WAIT_SECONDS)

    async def _save(self, turn: str, machine: SavedMachine | None, unsaved: bool) -> None:
        """End the turn in the store.

        Args:
            turn: The turn's id.
            machine: The machine of the last script that ended, if the model counts on its changes.
            unsaved: Whether the next turn must tell the model that variables can be missing or old.
        """
        told = () if self._notice else self._loaded.unsaved

        def save() -> None:
            """Write after a mark that still waits, so that the mark of a script that never ran goes."""
            with self._writes:
                self._store.save(turn, machine, unsaved=unsaved, told=told)

        try:
            await asyncio.to_thread(save)
        except Exception:
            # The marks of the turn's scripts stay, so the next script says that variables can be old.
            logger.exception("Could not keep the state of the scripts")

    async def _offer_tools(self) -> dict[str, Any]:
        """Give the extension the tools and the machine of the last turn.

        Without a store, no later turn could learn that a script changed a variable. So the model then
        keeps its normal tools.

        Returns:
            ``{ok, tools, machine}``, or why the turn has no scripts.
        """
        self._turn, self._loaded, self._mark_sent, self._can_save = "", LoadedMachine(), False, True
        turn = uuid4().hex
        begin = partial(self._store.begin, turn, ran_before=self._ran_before)
        try:
            try:
                self._loaded = await asyncio.to_thread(begin)
            except Exception:
                logger.warning("Could not load the state of the scripts, so try once more", exc_info=True)
                self._loaded = await asyncio.to_thread(begin)
        except Exception:
            logger.exception("Could not load the state of the scripts")
            return {"ok": False, "error": "Skynet could not load the variables of the scripts."}
        self._turn = turn
        state = None
        saved = self._loaded.machine
        if saved is not None and saved.data:
            state = {"key": saved.key, "data": base64.b64encode(saved.data).decode()}
        machine = {"memory_bytes": self._memory, "state_bytes": MAX_STATE_BYTES, "state": state}
        return {"ok": True, "tools": list(self._specs.values()), "machine": machine}

    def _ready(self, tools: list[dict[str, str]], restored: bool) -> dict[str, Any]:
        """Switch the model to ``run_code``, now that the machine works.

        Args:
            tools: ``{name, js, text, input}`` per tool that a script can call: its name, its name
                in the script, its declaration and the type of its input.
            restored: Whether the machine has the variables of the last turn.

        Returns:
            ``run_code``'s spec for Pi, and the limits that the extension keeps.
        """
        known = [tool for tool in tools if tool["name"] in self._specs]
        if not known or self._offer is None:
            return {"ok": False, "error": "No tool can run in a script."}
        self._tools = {tool["name"]: tool for tool in known}
        saved = self._loaded.machine
        lost = not restored and (self._ran_before if saved is None else saved.data != b"")
        if self._loaded.unsaved and not lost:
            self._notice = OLD_VARIABLES
        elif lost:
            why = "the machine is new"
            if saved is not None and saved.data is None:
                why = "they were too old or too large to keep"
            self._notice = _LOST.replace("{why}", why)
        shown = [tool["text"] for tool in known if tool["name"] not in self._connectors]
        numbers = {
            "calls": self._max_calls,
            "open": MAX_CONCURRENT_CALLS,
            "minutes": int(SCRIPT_SECONDS // 60),
            "compute": COMPUTE_MS // 1000,
            "part": MAX_PART_CHARS,
            "chars": MAX_OUTPUT_CHARS,
            "days": STATE_DAYS,
        }
        spec = {
            "name": RUN_CODE_TOOL,
            "description": tool_description(shown, self._tools.keys(), len(known) - len(shown), numbers),
            "parameters": spec_parameters(),
        }
        self._offer(spec, frozenset(self._tools))
        limits = {
            "calls": self._max_calls,
            "open": MAX_CONCURRENT_CALLS,
            "error": _limit_text(self._max_calls),
            "compute_ms": COMPUTE_MS,
            "compute_max_ms": COMPUTE_MAX_MS,
        }
        return {"ok": True, "spec": spec, "limits": limits}

    def _look_up(self, script: _Script, step: str, body: dict[str, Any]) -> dict[str, Any]:
        """Answer ``searchTools`` or ``describeTool`` and show its chat row.

        Args:
            script: The script.
            step: ``search`` or ``describe``.
            body: ``{query, max?}`` or ``{name}``.

        Returns:
            The reply for the script.
        """
        query = str(body.get("query" if step == "search" else "name") or "").strip()
        row = f"{script.id}-find-{script.searches}"
        script.finds += 1
        shown = script.finds <= SHOWN_CALLS
        if not shown:
            script.held_back[True] += 1
        head = {"id": row, "tool": _SEARCH_ROW, "parent_id": script.id}
        if shown:
            self._emit({"event": "tool_start", "data": {**head, "reason": "", "arguments": {"query": query}}})
        reply = self._search(query, body.get("max")) if step == "search" else self._describe(query)
        if shown:
            result = as_text(reply["value"]) if reply["ok"] else reply["error"]
            status = "ok" if reply["ok"] else "error"
            self._emit({"event": "tool_end", "data": {**head, "status": status, "result": cut(result, 2_000)}})
        return reply

    def _search(self, query: str, most: Any) -> dict[str, Any]:
        """Find tools by name or by words.

        Args:
            query: Exact tool names, or words.
            most: How many tools to give, or ``None``.

        Returns:
            The reply, with ``[{name, call, description, input}]``, best match first.
        """
        if not query:
            return _throw("searchTools(query) needs words or a tool name. tools.list() gives all names.")
        count = min(max(int(most), 1), _SEARCH_MAX) if isinstance(most, int | float) else _SEARCH_RESULTS
        words = re.findall(r"[^\W_]+", query.lower())
        named = set(re.findall(r"[\w-]+", query))
        exact = [name for name, tool in self._tools.items() if name in named or tool["js"] in named]
        scores = {name: _score(self._specs[name], words) for name in self._tools}
        ranked = sorted((name for name, score in scores.items() if score), key=lambda name: -scores[name])
        hits = []
        room = _SEARCH_CHARS
        for name in list(dict.fromkeys([*exact, *ranked]))[:count]:
            tool = self._tools[name]
            text = str(self._specs[name].get("description") or "").strip()
            hit = {"name": tool["js"], "call": f"await {tool['js']}({{...}})", "description": cut(text, 300)}
            size = min(_INPUT_CHARS, room)
            hit["input"] = (
                tool["input"] if len(tool["input"]) <= size else f'Too long here. Use describeTool("{tool["js"]}").'
            )
            room -= len(hit["input"])
            hits.append(hit)
        return {"ok": True, "value": hits}

    def _describe(self, wanted: str) -> dict[str, Any]:
        """Give the full text of one tool.

        Args:
            wanted: Its name, as a script or as the instructions write it.

        Returns:
            The reply, with the text and the input type.
        """
        for name, tool in self._tools.items():
            if wanted in (name, tool["js"]):
                size = _DESCRIBE_CONNECTOR_CHARS if name in self._connectors else _DESCRIBE_CHARS
                text = cut(str(self._specs[name].get("description") or "").strip(), size)
                return {"ok": True, "value": f"{text}\n\n{tool['js']}(args: {tool['input']})"}
        return _throw(f"There is no tool {wanted!r}. searchTools(query) finds tools.")

    async def _read_output(self, path: str) -> dict[str, Any]:
        """Read the full text of an earlier result that was cut.

        Args:
            path: Its path.

        Returns:
            The reply for the script.
        """
        try:
            text = await asyncio.to_thread(self._store.read_output, path)
        except Exception:
            logger.exception("Could not read the full text of a script's result")
            return _throw(f"{path} could not be read. Try again later.")
        if text is None:
            return _throw(f"{path} does not exist. The chat keeps only the last long results.")
        return {"ok": True, "value": text}

    async def _start(self, run: str, description: str, code: str) -> dict[str, Any]:
        """Open a script and its chat row.

        Args:
            run: The script's id, which is also the row's id.
            description: What the script does.
            code: Its code.

        Returns:
            ``{"ok": True}``, or why the script may not run.
        """
        if self._refused_reply:
            return {"ok": False, "error": marked(self._refused_reply)}
        title = description.strip() or next((line.strip() for line in code.splitlines() if line.strip()), "")[:80]
        script = self._scripts[run] = _Script(id=run, loop=asyncio.get_running_loop(), title=title)
        self._emit(
            {
                "event": "tool_start",
                "data": {
                    "id": run,
                    "tool": RUN_CODE_TOOL,
                    "reason": title,
                    "arguments": {"description": title, "code": code},
                    "kind": CODE_ROW_KIND,
                },
            }
        )
        if self._review is None:
            return await self._mark_unsaved(script)
        approval_comments.set(script.comments)
        review = asyncio.ensure_future(self._review(run, title, code))
        try:
            while not review.done():
                await asyncio.wait({review}, timeout=_TICK_SECONDS)
                if turn_stopped() or script.ended:
                    break
        finally:
            review.cancel()
        if not review.done():
            await asyncio.wait({review}, timeout=_CANCEL_WAIT_SECONDS)
            self._finish(script, "stopped", "The script was stopped.", row_outcome("stopped", []))
            return {"ok": False, "error": "The script was stopped before it ran."}
        if refusal := review.result():
            self._refused_reply = [
                ("note", "This script did not run, because an earlier one was refused."),
                ("refused", refusal),
            ]
            text = marked([("note", "The script did not run."), ("refused", refusal)])
            self._finish(script, "stopped", text, row_outcome("refused", []))
            return {"ok": False, "error": text}
        # The user's time to decide is not the script's time.
        script.started = script.measured = time.monotonic()
        return await self._mark_unsaved(script)

    async def _mark_unsaved(self, script: _Script) -> dict[str, Any]:
        """Mark in the store that the script can change variables, before it runs.

        The mark goes only when the change is saved or the model knows that it is not. So a stop, a crash,
        a failed save and a newer turn all leave it for the next turn. Each script has its own mark, because
        a newer turn can already have told the model about the earlier ones.

        Args:
            script: The script that is about to run.

        Returns:
            ``{"ok": True}``, or why the script may not run.
        """
        turn = self._turn

        def mark() -> bool:
            """Write the mark, unless the turn ended while this waited.

            Returns:
                Whether the turn can still save.
            """
            with self._writes:
                return turn == self._turn and self._store.mark_unsaved(turn)

        # Before the wait: a stop ends the wait, and the write still happens.
        self._mark_sent = True
        try:
            can_save = await asyncio.to_thread(mark)
        except Exception:
            logger.exception("Could not mark the state of the scripts")
            self._finish(script, "error", NOT_STARTED, row_outcome("error", [], NOT_STARTED))
            return {"ok": False, "error": marked([("note", NOT_STARTED)])}
        if self._can_save and not can_save:
            self._can_save = False
            self._notice = f"{self._notice} {REPLY_NOT_KEPT}".strip()
        script.unsaved = True
        return {"ok": True}

    async def _watch(self, script: _Script) -> dict[str, Any]:
        """Keep the script's wall clock until it ends or must stop.

        Args:
            script: The script.

        Returns:
            The reason to stop, or an empty reason when the script ended first.
        """
        while not script.reason and not script.ended:
            await asyncio.sleep(_TICK_SECONDS)
            if script.tick():
                script.halt(_time_text(), "time")
        return {"ok": True, "reason": script.reason}

    async def _call(self, script: _Script, seq: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run one tool call of a script.

        Args:
            script: The script.
            seq: The call's place in the script, from 0.
            name: The tool.
            args: Its arguments.

        Returns:
            ``{ok, value}``, ``{ok, error}`` for a failure that the script gets as a value, or the
            same with ``throws``.
        """
        if seq >= self._max_calls:
            return _throw(_limit_text(self._max_calls))
        call = script.calls[seq] = _Call(script=script, seq=seq, name=name, outer=_CURRENT.get())
        try:
            if script.reason or script.ended:
                call.state = "skipped"
                return _throw("The script stopped before this call.")
            call.work = asyncio.ensure_future(self._invoke(call, args))
            try:
                await asyncio.wait({call.work})
            except asyncio.CancelledError:
                call.work.cancel()
                await asyncio.wait({call.work}, timeout=_CANCEL_WAIT_SECONDS)
                ended = call.work.done() and not call.work.cancelled()
                if ended and isinstance(stop := call.work.exception(), BudgetReached):
                    # The turn must hear a stop, also of a tool that it left.
                    raise stop from None
                raise
            if call.work.cancelled():
                return _throw(script.reason or "The script ended before this call did.")
            return call.work.result()
        finally:
            call.interrupt()
            del script.calls[seq]
            script.keep(call)
            with script.rows_lock:
                self._note_end(call)

    async def _invoke(self, call: _Call, args: dict[str, Any]) -> dict[str, Any]:
        """Wait for the call's turn and run its tool.

        Two requests can arrive in the wrong order, so the calls start by
        their number. A call then holds one of the places until it ends.

        Args:
            call: The call.
            args: Its arguments.

        Returns:
            The reply for the script.
        """
        script = call.script
        shared = self._resource(call.name, args)
        room = 1 if shared == EVERYTHING else MAX_CONCURRENT_CALLS
        async with script.changed:
            await script.changed.wait_for(
                lambda: call.seq == script.next_seq and script.active < room and not script.alone
            )
            script.next_seq += 1
            script.active += 1
            script.alone = shared == EVERYTHING
            script.changed.notify_all()
        try:
            if problem := self._problem(call.name, args):
                call.state = "error"
                return _throw(problem)
            async with self._locks[shared] if shared else nullcontext():
                return await self._run(call, args)
        finally:
            script.active -= 1
            script.alone = False
            async with script.changed:
                script.changed.notify_all()

    def _problem(self, name: str, args: dict[str, Any]) -> str:
        """Say why a call cannot start.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            The reason, or an empty text.
        """
        if name not in self._tools:
            return f"{name} cannot run in a script."
        if name in self._connectors:
            # A server often ignores what it does not know, and the script would trust the wrong result.
            known = (self._specs[name].get("parameters") or {}).get("properties") or {}
            if known and (extra := [key for key in args if key not in known]):
                return f"{name} does not take {', '.join(extra)}. It takes {', '.join(known)}."
        return ""

    async def _run(self, call: _Call, args: dict[str, Any]) -> dict[str, Any]:
        """Run the tool of a call whose turn came.

        Args:
            call: The call.
            args: Its arguments.

        Returns:
            The reply for the script.
        """
        script = call.script
        if turn_stopped() or script.stop.is_set():
            call.state = "skipped"
            return _throw("The script stopped before this call.")
        try:
            await self._record(call, args)
        except Exception:
            logger.exception("Could not record a call of a script")
            call.state, call.recorded = "error", False
            return _throw(f"{call.name} did not run, because the chat could not record it. Try again later.")
        if turn_stopped() or script.stop.is_set():
            call.state = "skipped"
            return _throw("The script stopped before this call.")
        call.state = "running"
        script.used[call.name] += 1
        assert self._run_tool is not None
        _CURRENT.set(call)
        approval_comments.set(script.comments)
        script_reads.set(True)
        try:
            with joined_turn_stop(script.stop):
                value = await self._run_tool(call.name, args)
        except Exception as error:
            return self._failed(call, str(error), None)
        data = plain(value)
        if call.failed:
            detail = data.get("error") if isinstance(data, dict) else None
            return self._failed(call, as_text(detail or data), data)
        call.state = "ok"
        call.keep_result(data)
        if self._images:
            found = result_images(value)
            room = MAX_IMAGES - len(script.images)
            script.images.extend(found[:room])
            script.more_images += len(found[room:])
        return {"ok": True, "value": data}

    async def _record(self, call: _Call, args: dict[str, Any]) -> None:
        """Store a call that can change something before its tool runs.

        A change without a record must not happen, so a failed write fails the call.

        Args:
            call: The call.
            args: Its arguments.
        """
        if self._journal is None or call.reads:
            return
        script = call.script
        # Set first: a stop during the write leaves a record that needs its end.
        call.recorded = True
        async with script.journal:
            ended, script.ends = script.ends, {}
            started = (call.seq, call.name, short_arguments(args))
            try:
                await asyncio.to_thread(self._journal.record, script.id, script.title, started, ended)
            except Exception:
                script.ends = ended | script.ends
                raise

    async def _store_ends(self, script: _Script) -> None:
        """Store the ends that no later call took along.

        Args:
            script: The script.
        """
        if self._journal is None or not script.ends:
            return
        async with script.journal:
            ended, script.ends = script.ends, {}
            try:
                await asyncio.to_thread(self._journal.record_ends, script.id, ended)
            except Exception:
                # The record then says that the calls may have taken effect.
                logger.exception("Could not store how the calls of a script ended")

    def _note_end(self, call: _Call) -> None:
        """Keep what the chat and the journal still need of a call that ended.

        The caller holds the script's ``rows_lock``.

        Args:
            call: The call.
        """
        if call.hidden is not None and not call.showing:
            call.script.held_back[call.reads] += 1
            call.script.last.append(call)
        if call.recorded:
            call.script.ends[call.seq] = call.state

    def _failed(self, call: _Call, error: str, detail: Any) -> dict[str, Any]:
        """Build the reply of a call that failed.

        Args:
            call: The call.
            error: What went wrong.
            detail: The tool's whole answer, if any.

        Returns:
            An error value, or an exception for a connector's tool.
        """
        call.state = "unsure" if call.script.stop.is_set() else "error"
        call.keep_result(error)
        if call.name not in self._connectors:
            return {"ok": False, "error": error}
        return {**_throw(f"{call.name}: {error}"), "tool": call.name, "detail": detail if detail is not None else error}

    async def _end(self, script: _Script, body: dict[str, Any]) -> dict[str, Any]:
        """Close a script and write what the model reads.

        Args:
            script: The script.
            body: ``{state, report, output, hidden, unsent, refused}`` from the machine. ``unsent``
                names the tool calls that still waited in the machine, ``refused`` has ``{name, why}``
                of those that were too large, and ``hidden`` counts the logs past the limit.

        Returns:
            ``{ok, text, images}`` or ``{ok, error}`` for Pi.
        """
        script.ended = True
        report = body.get("report") or {}
        # Requests can arrive in the wrong order.
        still_open = [call for _, call in sorted(script.calls.items())]
        waited = [call.name for call in still_open if call.state == "waiting"]
        unsent = [str(name) for name in body.get("unsent") or []]
        awaited = [call.name for call in still_open if call.state == "running"]
        await self._settle(script, stopped=bool(script.reason or report.get("stopped")))
        # The calls ran, so from here no failure may take the report from the model.
        kept = self._keep_state(body.get("state"))
        script.unsaved = not kept or bool(report.get("reset"))
        printed = [part for part in body.get("output") or [] if isinstance(part, dict)]
        error = "" if report.get("error") is None else str(report["error"])
        if report.get("stopped") == "compute":
            error = f"The script computed too long by itself. Give a longer `timeout` (up to {COMPUTE_MAX_MS} ms) or do less."
        failed = bool(script.reason or error or report.get("stopped"))
        notes: list[str] = [self._notice] if self._notice else []
        if not kept:
            notes.append(STATE_NOT_KEPT)
        if awaited and not failed:
            these = "this call" if len(awaited) == 1 else "these calls"
            names = name_list(awaited)
            notes.append(f"The script ended while {these} still ran, so this result waited: {names}. Add `await`.")
        for call in body.get("refused") or []:
            script.refuse(str(call["name"]), str(call["why"]))
        calls: list[str] = []
        if failed:
            ended = [call for _, call in sorted(script.ended_calls.items())]
            ended += [EndedCall(f"{name} did not run") for name in unsent]
            calls = call_lines(ended, results=bool(script.reason or report.get("stopped")))
        elif missed := [*waited, *unsent]:
            these, they = ("this call", "it") if len(missed) == 1 else ("these calls", "they")
            names = name_list(missed)
            notes.append(f"The script ended before {these} started, so {they} did not run: {names}. Add `await`.")
        notes += report_notes(
            report,
            calls=bool(calls),
            quiet=not printed and not report.get("value"),
            hidden=int(body.get("hidden") or 0),
            # A failed script gives no image to the model.
            images=script.more_images + (len(script.images) if failed else 0),
        )
        if more := script.refusals - len(script.refused):
            notes.append(f"{counted(more, 'more call was', 'more calls were')} refused.")
        if report.get("reset") in _RESETS:
            notes.append(_RESETS[report["reset"]])
        if script.used:
            used = name_list([name if n == 1 else f"{name} ×{n:,}" for name, n in script.used.most_common()])
            notes.append(f"Tools called: {used}. Time: {time.monotonic() - script.started:.1f} s.")
        value = None if failed else report.get("value")
        main = (script.reason or error or "The script was stopped.") if failed else (value or {}).get("text", "")
        name = f"{OUTPUT_FOLDER}{script.id.removeprefix('code-')}.txt"
        lay_out = partial(
            result_text,
            [part["text"] for part in printed],
            main,
            failed=failed,
            refused=script.refused,
            comments=script.comments,
            unhandled=[str(reason) for reason in report.get("rejections") or []],
            calls=calls,
        )
        text, was_cut = lay_out(notes=notes, where=f'; `await file("{name}")` reads the text without this cut')
        if was_cut:
            full = "\n".join([*(part["text"] for part in printed), main])
            stored = False
            try:
                stored = await asyncio.to_thread(self._store.write_output, name, full)
            except Exception:
                logger.exception("Could not store the full text of a script's result")
            if not stored:
                text, _ = lay_out(notes=[*notes, NOT_STORED], where="")
        parts = [*printed, *([value] if value else [])]
        if not failed:
            text = text or "The script ended and showed nothing. End with a value or use log()."
            self._finish(script, "ok", text, row_outcome("ok", parts))
            self._notice = ""
            images = [{"mimeType": mime, "data": data} for mime, data in script.images]
            return {"ok": True, "text": text, "images": images}
        state = script.stopped_as or (
            "stopped"
            if turn_stopped() or report.get("stopped") == "stopped"
            else "time"
            if report.get("stopped")
            else "limit"
            if _limit_text(self._max_calls) in error
            else "error"
        )
        if script.stopped_as in ("declined", "stopped"):
            self._refused_reply = [("note", f"This script did not run. {script.reason}")]
        row = row_outcome(state, parts, error if state == "error" else "")
        self._finish(script, "stopped" if state in ("declined", "stopped") else "error", text, row)
        self._notice = ""
        return {"ok": False, "error": text}

    async def _settle(self, script: _Script, *, stopped: bool) -> None:
        """Wait until no call of an ended script runs.

        A script that ended by itself gets the results of its running calls,
        inside its time limit. A stopped one tells them to give up.

        Args:
            script: The script.
            stopped: Whether the script was stopped.
        """
        for call in script.calls.values():
            if call.state == "waiting" and call.work is not None:
                call.work.cancel()
        while not stopped and script.calls:
            await asyncio.wait({call.work for call in script.calls.values() if call.work}, timeout=_TICK_SECONDS)
            # Each call notes its own end, some steps of the loop later.
            await asyncio.sleep(0)
            if script.reason or script.tick():
                script.halt(_time_text(), "time")
                stopped = True
        if script.calls:
            script.stop_open()
            works = {call.work for call in script.calls.values() if call.work is not None}
            if works:
                _, late = await asyncio.wait(works, timeout=_CANCEL_WAIT_SECONDS)
                for work in late:
                    work.cancel()
            for _ in range(5):
                await asyncio.sleep(0)
        for call in list(script.calls.values()):
            call.interrupt()
            if call.recorded:
                script.ends[call.seq] = call.state
        await self._store_ends(script)
        # Only now: a call that ended during the write noted itself.
        for call in script.calls.values():
            script.keep(call)

    def _keep_state(self, state: Any) -> bool:
        """Remember the machine that a script left, for the next turn.

        Args:
            state: ``{key, data}``, without the data when it is too large, or ``None`` when no script left variables.

        Returns:
            ``False`` when the state cannot be read.
        """
        if state is None:
            self._machine = _NO_VARIABLES
            return True
        try:
            data = None if state["data"] is None else base64.b64decode(state["data"])
            self._machine = SavedMachine(key=str(state["key"]), data=data)
        except (KeyError, TypeError, ValueError):
            logger.exception("Could not read the state of a script")
            return False
        return True

    def _finish(self, script: _Script, status: str, result: str, outcome: dict[str, Any]) -> None:
        """End the script's chat row once.

        Args:
            script: The script.
            status: ``ok``, ``error`` or ``stopped``.
            result: What the model read. The chat keeps it for the history and never shows it.
            outcome: What the row shows (:func:`.code_mode_text.row_outcome`).
        """
        script.ended = True
        if self._scripts.pop(script.id, None) is None:
            return
        with script.rows_lock:
            for call in script.calls.values():
                self._note_end(call)
            # The rows that the chat has plus the calls in ``more``, and nothing else.
            total = sum(script.rows.values()) + script.finds
        for call in script.last:
            script.held_back[call.reads] -= 1
        more = {
            name: script.held_back[reads]
            for name, reads in (("changes", False), ("reads", True))
            if script.held_back[reads]
        }
        end = {
            "id": script.id,
            "tool": RUN_CODE_TOOL,
            "status": status,
            "result": result,
            "outcome": {**outcome, "calls": total, **({"more": more} if more else {})},
        }
        try:
            for call in script.last:
                # Its tool can still run, and then the chat also needs the row's end.
                call.show(self._emit)
            self._emit({"event": "tool_end", "data": end})
        except Exception:
            # Only the chat's row is wrong then: the model still gets its report.
            logger.exception("Could not end the chat row of a script")


def _time_text() -> str:
    """Say that a script used up its time.

    Returns:
        The reason that the model reads.
    """
    return f"The script ran longer than {SCRIPT_SECONDS:.0f} seconds."


def _limit_text(limit: int) -> str:
    """Say that a script used up its calls.

    Args:
        limit: The most calls of one script.

    Returns:
        The error that the script gets.
    """
    return f"The script reached its limit of {limit} calls. Do the rest in another script."


__all__ = [
    "CODE_ROW_KIND",
    "EVERYTHING",
    "RUN_CODE_TOOL",
    "CodeMode",
    "SavedMachine",
    "StateStore",
    "observe_calls",
    "one_decision",
]
