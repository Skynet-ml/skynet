"""The ``subagent`` tool of a chat that runs on the Pi bridge.

A remote Pi turn cannot spawn child ``pi`` processes: it runs offline with
only the relay model. So the backend runs each subagent as a nested Pi turn
inside the tool call. The nested turn gets the parent's tools without
``subagent``, so a subagent never spawns another one. The ``subagent``
calls of one model reply run at the same time (SKY-1348).

In the Mac app a subagent can also run on a host CLI model, as a child CLI
turn with the same tools. The Mac app reads its model picker again at each
call, so the subagent models are always the picker's models (SKY-1373).

One catalogue check serves every chat. :func:`build_catalog` turns the
chat's model catalogue into the allowed models and efforts,
:func:`tool_parameters` turns that into the tool schema, and
:func:`resolve_pick` refuses a model or an effort the catalogue does not
allow. A pick is never replaced by another model or effort.

The user can tag models in a message. :func:`helpers_note` tells the chat's
model to give each tagged model its part through this tool. A
subagent can take a follow-up task by its id: :func:`stored_helpers` reads
the finished ones back from the stored chat.

A call returns at once, or waits a short time for the report with ``wait``. The
result of a subagent that works on comes by itself: in the same turn through
the reply guard, and later as a new turn of the chat (:mod:`.late_helpers`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import copy
import hashlib
import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator, Iterable, Mapping, Sequence
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import quote

import dspy
from sqlalchemy import delete, or_, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ...api.model_catalog import CLI_EFFORTS, REASONING_EFFORTS, CatalogModel
from ...billing.credential_safety import credential_fragments, redact_secret_text
from ...storage.models import AgentApprovalModel
from .agent_program import SUBMIT_TOOL, AgentProgram, history_from_turns
from .code_mode import CodeMode
from .host_shell import USE_FOLDER_TOOL
from .local_command_runner import LOST_APP_CLOSED, LOST_CONNECTION
from .pi_bridge import joined_turn_stop, own_turn_stop, turn_stopped
from .pi_react import run_react_program_on_pi
from .subagent_runs import (
    AGENT_STOPPED_REPORT,
    LOST_CONNECTION_REPORT,
    LOST_REPORT,
    MAX_WAIT_SECONDS,
    SUBAGENT_TASKS_TOOL,
    TOOL_REQUEST,
    SubagentNotice,
    SubagentRun,
    SubagentRuns,
    cut_utf16,
    quoted,
)

if TYPE_CHECKING:
    from .start_line import StartLine
    from .tagged_models import StartFailure, TaggedModels

logger = logging.getLogger(__name__)

SUBAGENT_TOOL = "subagent"
SUBAGENT_MAX_ITERS = 12
# The earlier subagents that the note lists for a follow-up, newest last.
_LISTED_HELPERS = 8
_HELPER_TASK_CHARS = 120
# The longest task and title that a call takes. A longer one is an error, never a cut task.
_MAX_TASK_CHARS = 120_000
_MAX_TITLE_CHARS = 512
# The most text of a task that ended early which its subagent's next task gets; the end says the most.
_KEPT_OUTPUT_CHARS = 20_000
_HELPER_ID = re.compile(r"[0-9a-f]{12}")
BALANCE_RAN_OUT = "The balance ran out while this subagent ran. Stop and tell the user to add credit."
_STOP_POLL_SECONDS = 0.5
# How often a running subagent reads a stop that another API task stored, and how long that
# task waits for the subagent to take it before it says no subagent runs under the id.
_DURABLE_STOP_POLL_SECONDS = 1.0
_DURABLE_STOP_WAIT_SECONDS = 3.0
# How long that task waits for the end of a command whose worker saw the stop: longer than a kill takes.
_DURABLE_STOP_CONFIRM_SECONDS = 8.0
# How long a stop row stays for the requesters that still read it: longer than both waits together.
_DURABLE_STOP_KEEP_SECONDS = 60.0
_STOP_KEY_PREFIX = "subagent-stop:"
_SEEN_KEY_PREFIX = "command-stop-seen:"
# Thinking off: ``none`` in a remote chat, ``off`` in a Mac app Pi chat. No
# effort ladder lists it, so it is no level that a subagent can take.
_THINKING_OFF = frozenset({"none", "off"})

# The subagent call that a nested tool runs under. The turn's emitter reads
# it, so the nested tool's row shows inside the subagent's row.
_PARENT_CALL: ContextVar[str | None] = ContextVar("subagent_parent_call", default=None)
# An approval and a question name their subagent too, so its row shows that it waits for the user.
_NESTED_EVENTS = frozenset({"tool_start", "tool_end", "pending_approval", "user_input_request"})
# The scratch shell's refusal (host_shell.SCRATCH_PATH_REFUSAL) ends with this step, and a subagent has no
# use_folder, so its copy of exec_command gives the step back to the parent.
_PARENT_FOLDER_STEP = f"Call {USE_FOLDER_TOOL} with the absolute path of the user's folder first."
_SUBAGENT_FOLDER_STEP = "Say in your report which folder the task needs, so your parent can pick it."
# A Mac app Pi subagent calls the turn's tool server under this path, so the server knows which subagent calls.
_SUBAGENT_MCP_PATH = "/subagent/"
# The parent gets this report from a subagent that the user stopped, and its turn goes on.
STOPPED_REPORT = "The user stopped this subagent before it finished."
# A subagent that ended with its whole turn has no report in its stored row.
_NO_REPORT = "The turn ended before this subagent finished."
# The nested turn's events that go to the subagent's transcript. Its message_reset
# is left out: the transcript keeps the subagent's text before each tool, and a reset
# would take back the parent's text; a paragraph break stands for it. Its pending-call
# events are the main row's.
_TRANSCRIPT_EVENTS = frozenset({"message_patch", "reasoning_patch"})
# The events of a child CLI turn that show inside the subagent's row; the tagged ones name the row.
_TAGGED_ROW_EVENTS = frozenset({"tool_start", "tool_end"})
_CLI_ROW_EVENTS = _TAGGED_ROW_EVENTS | {
    "tool_output",
    "background_end",
    "approval_expired",
    "provider_notice",
    "user_input_undelivered",
}


class StopUnconfirmedError(Exception):
    """The API task that runs a command saw its stop, but did not confirm the command's end in time."""


class SubagentStops:
    """The subagents of remote Pi turns that a user can stop, by call id.

    Entries live in the process that runs the turn. A stop that reaches
    another API task goes through the shared ``agent_approvals`` table, as
    an approval does: that task stores it, and the running subagent takes it.
    """

    def __init__(self) -> None:
        """Start with no running subagent and no shared store."""
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, threading.Event]] = {}
        self._engine: Any = None

    def bind_engine(self, engine: Any) -> None:
        """Attach the app database, which carries a stop to the API task that runs the subagent.

        Args:
            engine: SQLAlchemy engine for the shared application database.
        """
        self._engine = engine

    def add(self, call_id: str, owner: str) -> threading.Event:
        """Register a running subagent.

        Args:
            call_id: The subagent's ``tool_start`` id.
            owner: The username of the turn's owner.

        Returns:
            The event that a stop sets.
        """
        event = threading.Event()
        with self._lock:
            self._entries[call_id] = (owner, event)
        return event

    def discard(self, call_id: str) -> None:
        """Forget a subagent that ended.

        Args:
            call_id: The subagent's ``tool_start`` id.
        """
        with self._lock:
            self._entries.pop(call_id, None)

    def stop(self, call_id: str, owner: str) -> Literal["stopped", "unknown", "forbidden"]:
        """Ask one running subagent to stop.

        Args:
            call_id: The subagent's ``tool_start`` id.
            owner: The username of the caller.

        Returns:
            ``stopped`` when the stop is set, ``unknown`` when no subagent runs
            under the id, ``forbidden`` when another user's turn runs it.
        """
        # The stop is set under the lock, so a subagent that checks it after its discard sees every
        # stop that this method reported.
        with self._lock:
            entry = self._entries.get(call_id)
            if entry is None:
                return "unknown"
            if entry[0] != owner:
                return "forbidden"
            entry[1].set()
        return "stopped"

    async def stop_elsewhere(self, call_id: str, owner: str) -> bool:
        """Store a stop for a subagent that another API task runs, and wait until that task takes it.

        The stored row's ``approved`` is True while the stop waits and False once the subagent took
        it, so a requester answers "stopped" only for a stop that a subagent took. A taken row stays
        for :data:`_DURABLE_STOP_KEEP_SECONDS`, so every requester of the same stop gets that answer.

        Args:
            call_id: The subagent's ``tool_start`` id.
            owner: The username of the caller.

        Returns:
            True when the running subagent took the stop, or a command ended by it; False when no shared
            store is bound or nobody took it in time, so nothing of the caller runs under the id.

        Raises:
            StopUnconfirmedError: When a command's worker saw the stop but the command did not end in time.
        """
        if self._engine is None:
            return False
        key, seen_key = _durable_stop_key(call_id, owner), _seen_stop_key(call_id, owner)
        seen = False
        try:
            state = await asyncio.to_thread(self._store_stop, key)
            deadline = time.monotonic() + _DURABLE_STOP_WAIT_SECONDS
            while state == "waiting" and time.monotonic() < deadline:
                await asyncio.sleep(_DURABLE_STOP_POLL_SECONDS / 2)
                state = await asyncio.to_thread(self._stop_state, key)
                if state == "gone":
                    # Another requester gave up and deleted the shared row, but this one still waits.
                    state = await asyncio.to_thread(self._store_stop, key)
                if not seen and await asyncio.to_thread(self._stop_state, seen_key) != "gone":
                    seen = True
                    deadline = time.monotonic() + _DURABLE_STOP_CONFIRM_SECONDS
            if state == "waiting":
                # Deleting the waiting row decides the race: if it is not there, the subagent took it.
                removed = await asyncio.to_thread(self._delete_stop, key, waiting_only=True)
                state = "gone" if removed else await asyncio.to_thread(self._stop_state, key)
            # Also without a seen mark: the worker can write it after the last look, and it would reach a later stop.
            marked = await asyncio.to_thread(self._delete_stop, seen_key)
            seen = seen or marked > 0
        except SQLAlchemyError:
            logger.warning("Could not store a subagent stop for another API task", exc_info=True)
            return False
        if seen and state != "taken":
            raise StopUnconfirmedError
        return state == "taken"

    def store_turn_stop(self, steer_key: str, owner: str) -> None:
        """Store the user's Stop of a whole turn that another API task streams.

        That task reads it with :meth:`take_stored_stop` when the client's connection ends, and about each
        second while the turn runs without its client.

        Args:
            steer_key: The turn's key.
            owner: The username of the caller.
        """
        if self._engine is None:
            return
        try:
            self._store_stop(_durable_stop_key(steer_key, owner))
        except SQLAlchemyError:
            logger.warning("Could not store a turn's stop for another API task", exc_info=True)

    def _store_stop(self, key: str) -> Literal["waiting", "taken"]:
        """Delete the old stop rows, then write a waiting stop, unless a subagent already took one under the key.

        Args:
            key: The stop's ``agent_approvals`` key.

        Returns:
            ``taken`` when a subagent already took a stop under the key, else ``waiting``.
        """
        oldest = datetime.now(UTC) - timedelta(seconds=_DURABLE_STOP_KEEP_SECONDS)
        with Session(self._engine) as session:
            session.execute(
                delete(AgentApprovalModel).where(
                    or_(
                        AgentApprovalModel.call_id.startswith(_STOP_KEY_PREFIX),
                        AgentApprovalModel.call_id.startswith(_SEEN_KEY_PREFIX),
                    ),
                    AgentApprovalModel.created_at < oldest,
                )
            )
            session.commit()
            row = session.get(AgentApprovalModel, key)
            if row is not None and not row.approved:
                return "taken"
            if row is None:
                session.add(AgentApprovalModel(call_id=key, approved=True, created_at=datetime.now(UTC)))
                try:
                    session.commit()
                except IntegrityError:
                    # A second stop for the same call wrote the row first: share its state.
                    session.rollback()
                    return "taken" if self._stop_state(key) == "taken" else "waiting"
        return "waiting"

    def _stop_state(self, key: str) -> Literal["waiting", "taken", "gone"]:
        """Read a stored stop's state.

        Args:
            key: The stop's ``agent_approvals`` key.

        Returns:
            ``waiting``, ``taken``, or ``gone`` when another requester gave up and deleted it.
        """
        with Session(self._engine) as session:
            row = session.get(AgentApprovalModel, key)
        if row is None:
            return "gone"
        return "waiting" if row.approved else "taken"

    def _delete_stop(self, key: str, *, waiting_only: bool = False) -> int:
        """Delete a stored stop.

        Args:
            key: The stop's ``agent_approvals`` key.
            waiting_only: Delete only a stop that no subagent took.

        Returns:
            The number of rows deleted.
        """
        query = delete(AgentApprovalModel).where(AgentApprovalModel.call_id == key)
        if waiting_only:
            query = query.where(AgentApprovalModel.approved.is_(True))
        with Session(self._engine) as session:
            removed = cast("CursorResult[Any]", session.execute(query)).rowcount
            session.commit()
        return removed

    def see_stored_stop(self, call_id: str, owner: str) -> bool:
        """Look for a new stop that another API task stored for a command that runs here, and mark it seen.

        A command's end needs time, so its worker takes the stop only later, with
        :meth:`take_stored_stop`. The mark makes the requester wait for that.

        Args:
            call_id: The id of the call that started the command.
            owner: The username of the turn's owner.

        Returns:
            True once for each waiting stop.
        """
        if self._engine is None:
            return False
        key, seen_key = _durable_stop_key(call_id, owner), _seen_stop_key(call_id, owner)
        try:
            if self._stop_state(key) != "waiting":
                return False
            with Session(self._engine) as session:
                if session.get(AgentApprovalModel, seen_key) is not None:
                    return False
                session.add(AgentApprovalModel(call_id=seen_key, approved=True, created_at=datetime.now(UTC)))
                session.commit()
            if self._stop_state(key) == "gone":
                # The requester gave up before the mark came, so nobody else deletes it.
                self._delete_stop(seen_key)
        except SQLAlchemyError:
            logger.warning("Could not read a stored command stop", exc_info=True)
            return False
        return True

    def take_stored_stop(self, call_id: str, owner: str) -> bool:
        """Take a stop that another API task stored for a subagent or a command that runs here.

        Args:
            call_id: The ``tool_start`` id of the subagent or of the command's call.
            owner: The username of the turn's owner.

        Returns:
            True when a waiting stop was stored, and this call took it.
        """
        if self._engine is None:
            return False
        key = _durable_stop_key(call_id, owner)
        # A database error must not fail the running subagent; the next poll reads again.
        try:
            # A read first, so the poll writes only when a stop came.
            if self._stop_state(key) != "waiting":
                return False
            with Session(self._engine) as session:
                taken = session.execute(
                    update(AgentApprovalModel)
                    .where(AgentApprovalModel.call_id == key, AgentApprovalModel.approved.is_(True))
                    .values(approved=False)
                )
                session.commit()
        except SQLAlchemyError:
            logger.warning("Could not read a stored subagent stop", exc_info=True)
            return False
        return cast("CursorResult[Any]", taken).rowcount > 0


def _durable_stop_key(call_id: str, owner: str) -> str:
    """Return the ``agent_approvals`` key of a stored stop.

    The owner is part of the key, so a stop from another user never matches.

    Args:
        call_id: The subagent's ``tool_start`` id.
        owner: The username of the turn's owner.

    Returns:
        A key that fits the table's 64-character id.
    """
    digest = hashlib.sha256(f"{owner}\0{call_id}".encode()).hexdigest()[:40]
    return f"{_STOP_KEY_PREFIX}{digest}"


def _seen_stop_key(call_id: str, owner: str) -> str:
    """Return the ``agent_approvals`` key that marks a stored stop as seen by the command's worker.

    Args:
        call_id: The id of the call that started the command.
        owner: The username of the turn's owner.

    Returns:
        A key that fits the table's 64-character id.
    """
    return _durable_stop_key(call_id, owner).replace(_STOP_KEY_PREFIX, _SEEN_KEY_PREFIX)


_STOPS = SubagentStops()


def get_subagent_stops() -> SubagentStops:
    """Return the process's registry of stoppable remote Pi subagents.

    Returns:
        The registry.
    """
    return _STOPS


class SubagentPickError(ValueError):
    """A subagent model or effort that the chat's catalogue does not allow."""


@dataclass(frozen=True)
class PlanLimits:
    """What a subagent may do while its chat is in plan mode, whatever it runs on.

    Attributes:
        can_plan: Tells whether a host CLI model has a plan mode. A pick with none is refused.
        read_tools: The parent's tools that only read. A subagent gets no other tool.
    """

    can_plan: Callable[[str], bool]
    read_tools: frozenset[str]


@dataclass(frozen=True)
class HelperTask:
    """One ended task of a subagent, which the subagent can continue from.

    Attributes:
        helper: The subagent's id, the call id of its first task.
        model: The model it ran on.
        effort: The effort it ran at, or ``None``.
        task: The task.
        report: Its report. For a task that ended early, the reason and the text so far.
        end: How the task ended.
        began: Whether its model started. A task that only waited is in no session and changed nothing.
    """

    helper: str
    model: str
    effort: str | None
    task: str
    report: str
    end: Literal["done", "stopped", "failed"] = "done"
    began: bool = True


@dataclass(frozen=True)
class HelperThread:
    """The subagent that a host CLI run belongs to.

    Attributes:
        helper: The subagent's id.
        earlier: Its ended tasks, oldest first; empty for a new subagent.
        on_restart: Called when no session holds the earlier tasks, so the run gets them as text.
        own_worktree: Whether this task asks for the subagent's own Git worktree.
    """

    helper: str
    earlier: tuple[HelperTask, ...] = ()
    on_restart: Callable[[], None] = field(default=lambda: None, compare=False)
    own_worktree: bool = False


_OWN_WORKTREE_PARAMETER = {
    "type": "boolean",
    "default": False,
    "description": (
        "True gives a new subagent its own Git worktree and branch, so subagents that change files at the same time "
        "do not collide. It starts from the last commit, so it does not have your uncommitted changes. Its report "
        "names the folder and the branch. Only for a model that runs on a coding CLI, in a Git repository."
    ),
}
_PLAN_PROMPT = (
    "The chat is in plan mode. You can only read, and you have no tool that runs a command or changes something. "
    "Report your findings or a plan."
)

# Runs a subagent as a child host CLI turn: its program, task, model, effort, transcript emitter and thread, to the
# reply.
CliRunner = Callable[
    [AgentProgram, str, str, str | None, Callable[[dict[str, Any]], None], HelperThread], Coroutine[Any, Any, str]
]


def _early_report(reason: str, said: str) -> str:
    """Write what a subagent's next task must know of a task that ended early.

    Args:
        reason: Why the task has no report.
        said: The text that the subagent wrote before the end.

    Returns:
        The text.
    """
    said = said.strip()
    if len(said) > _KEPT_OUTPUT_CHARS:
        said = f"…{said[-_KEPT_OUTPUT_CHARS:]}"
    return f"This task did not finish: {reason}\nIt can have changed files before that, so read them first." + (
        f"\nThe output before the end:\n\n{said}" if said else ""
    )


def stored_helpers(calls: Iterable[Any]) -> tuple[HelperTask, ...]:
    """Read the ended subagent tasks from a chat's stored tool calls.

    Args:
        calls: The stored calls, oldest first.

    Returns:
        The tasks, oldest first. A failed or stopped one holds its reason and its text so far.
    """
    tasks = []
    for call in calls:
        if not isinstance(call, dict) or call.get("tool") != SUBAGENT_TOOL:
            continue
        status = call.get("status")
        if status not in ("done", "error"):
            continue
        payload = call.get("payload")
        # Codex names its own subagent calls the same; those have no ``subagent`` payload of Skynet.
        if not isinstance(payload, dict) or payload.get("kind") != "subagent":
            continue
        # A tagged model that never started has a row, but no subagent to continue.
        if payload.get("startFailure"):
            continue
        if payload.get("late"):
            if not payload.get("backgroundEnd"):
                # It works after its reply, so the turn's own table holds it.
                continue
            # A copy of the chat holds the subagent as lost: only the source chat gets its report.
            status = "error"
        arguments = payload.get("arguments")
        report = payload.get("result")
        if not isinstance(arguments, dict) or (status == "done" and not isinstance(report, str)):
            continue
        helper, model = arguments.get("helper") or call.get("id"), arguments.get("model")
        if not isinstance(helper, str) or not _HELPER_ID.fullmatch(helper) or not isinstance(model, str):
            continue
        end: Literal["done", "stopped", "failed"] = "done"
        began = payload.get("not_started") is not True
        if payload.get("stopped") or status == "error":
            end = "stopped" if payload.get("stopped") else "failed"
            said = [
                str(entry.get("text") or "")
                for entry in payload.get("transcript") or []
                if isinstance(entry, dict) and entry.get("kind") == "text"
            ]
            reason = report if isinstance(report, str) and report else _NO_REPORT
            report = _early_report(reason, "\n\n".join(said)) if began else f"This task did not start: {reason}"
        task = str(arguments.get("task") or "")
        tasks.append(HelperTask(helper, model, arguments.get("effort"), task, report, end, began))
    return tuple(tasks)


def stored_notices(calls: Iterable[Any]) -> tuple[SubagentNotice, ...]:
    """Read the subagent ends that the main agent did not get from a chat's stored tool calls.

    Args:
        calls: The stored calls, oldest first.

    Returns:
        The ends, oldest first.
    """
    notices = []
    for call in calls:
        payload = call.get("payload") if isinstance(call, dict) else None
        if not isinstance(payload, dict) or payload.get("uncollected") is not True:
            continue
        late = payload.get("late")
        arguments = payload.get("arguments")
        if call.get("tool") != SUBAGENT_TOOL or not isinstance(arguments, dict):
            continue
        if late and not payload.get("backgroundEnd"):
            continue
        done = call.get("status") == "done" and not late
        state = "stopped" if payload.get("stopped") else "done" if done else "failed"
        report = payload.get("result")
        call_id = str(call.get("id"))
        notices.append(
            SubagentNotice(
                call_id,
                str(arguments.get("helper") or call_id),
                str(arguments.get("model") or ""),
                str(arguments.get("description") or "") or _short(str(arguments.get("task") or "")),
                state,
                report if isinstance(report, str) and report else _NO_REPORT,
            )
        )
    return tuple(notices)


def lost_calls(calls: Iterable[Any], reason: str = LOST_APP_CLOSED) -> list[dict[str, Any]]:
    """Give the calls of a turn that Skynet did not finish their true end.

    Args:
        calls: The turn's subagent calls, as they were when Skynet stopped watching them.
        reason: Why their results are lost. A running call in the database is the record of a crash.

    Returns:
        The calls. One that still worked is an error that says its result is lost, with the background state
        and reason that the panel shows.
    """
    return [
        {
            **call,
            "status": "error",
            "endedAt": call.get("startedAt"),
            "payload": {
                **(call.get("payload") or {}),
                "result": LOST_CONNECTION_REPORT if reason == LOST_CONNECTION else LOST_REPORT,
                "backgroundEnd": "lost",
                "backgroundReason": reason,
            },
        }
        if call.get("status") == "running"
        else call
        for call in calls
        if isinstance(call, dict)
    ]


def _short(text: str) -> str:
    """Put a text on one short line.

    Args:
        text: The text.

    Returns:
        The line.
    """
    line = " ".join(text.split())
    return f"{line[: _HELPER_TASK_CHARS - 1]}…" if len(line) > _HELPER_TASK_CHARS else line


def _one_line(text: str, limit: int) -> str:
    """Put a text on one line of limited length, as a JSON string.

    Args:
        text: The text.
        limit: The most characters to keep.

    Returns:
        The quoted text, so it cannot end the note or read as a part of it.
    """
    line = " ".join(text.split())
    short = f"{line[: limit - 1]}…" if len(line) > limit else line
    return quoted(short)


def helpers_note(
    tags: Sequence[Mapping[str, str]], earlier: Sequence[HelperTask], catalog: SubagentCatalog | None
) -> str:
    """Write the note about the models the user tagged and the subagents that can continue.

    Args:
        tags: The tagged models of this message, each with its ``value`` and ``label``, and the
            ``effort`` when the user chose one.
        earlier: The chat's ended subagent tasks, oldest first.
        catalog: The models the chat's subagents may use, or ``None`` when the turn has no subagent tool.

    Returns:
        The note and a blank line, or an empty string when there is nothing to say.
    """
    lines: list[str] = []
    if tags:
        ready = [
            tag
            for tag in tags
            if catalog is not None
            and tag["value"] in catalog.efforts
            and (not tag.get("effort") or tag["effort"] in catalog.efforts[tag["value"]])
        ]
        if ready:
            lines += [
                "The user tagged these models in this message. You stay in charge of the chat and of the final answer.",
                *(
                    f"- {_one_line(tag['label'], 80)}: model {quoted(tag['value'])}"
                    + (f", effort {quoted(tag['effort'])}" if tag.get("effort") else "")
                    for tag in ready
                ),
                f"Give each tagged model its part with the `{SUBAGENT_TOOL}` tool, and set `model` to its exact id. "
                "If the tool is not in your list, find it with your tool search. Your CLI's own subagents "
                "cannot run these models.",
                *(
                    [
                        "Where a line names an effort, the user chose it: set `effort` to exactly that. "
                        "Two lines of one model with different efforts are two subagents, each with its own call."
                    ]
                    if any(tag.get("effort") for tag in ready)
                    else []
                ),
                *(
                    ["Where a line names no effort, leave `effort` out: the model runs at its default level."]
                    if not all(tag.get("effort") for tag in ready)
                    else []
                ),
                "Decide each part from the message. If the message gives one job to all, give each model that job. "
                "A subagent sees only its task, so write all the context into it.",
                "Subagents run at the same time and in the background. You can do your own part and end your reply "
                "while they work; each result comes to you by itself. All of them work in this chat's folder: let "
                "tasks run together only when they read, or when each changes different files. Else give the next "
                "task after the result of the one before it.",
                "Never do a tagged model's part with another model. When one fails or is stopped, say so to the "
                "user with the reason.",
            ]
        if missing := [tag for tag in tags if tag not in ready]:
            lines += [
                "These tagged models cannot run in this chat now. Tell the user, and do not use another model "
                "in their place:",
                *(
                    f"- {_one_line(tag['label'], 80)}: model {_one_line(tag['value'], 200)}"
                    + (
                        f", effort {_one_line(tag['effort'], 40)} (the model accepts: "
                        f"{', '.join(catalog.efforts[tag['value']]) or 'no effort'})"
                        if tag.get("effort") and catalog is not None and tag["value"] in catalog.efforts
                        else ""
                    )
                    for tag in missing
                ),
            ]
    if catalog is not None and earlier:
        latest = {task.helper: task for task in earlier}
        first: dict[str, HelperTask] = {}
        for task in earlier:
            first.setdefault(task.helper, task)
        lines += [
            f"These subagents of this chat ended. For a follow-up on the same work, continue the subagent; for an "
            "independent review, start a new one with the first task and the findings. To continue one with its "
            f"context, call `{SUBAGENT_TOOL}` with its `helper` id:",
            *(
                f"- helper {task.helper}: model {quoted(task.model)}, "
                f"first task {_one_line(first[task.helper].task, _HELPER_TASK_CHARS)}"
                + ("" if task.end == "done" else f" (its last task {task.end} before it ")
                + ("" if task.end == "done" else "finished)" if task.began else "started)")
                for task in list(latest.values())[-_LISTED_HELPERS:]
            ),
        ]
    return "<subagent_note>\n" + "\n".join(lines) + "\n</subagent_note>\n\n" if lines else ""


@dataclass(frozen=True)
class SubagentCatalog:
    """The models and efforts a chat's subagents may use.

    Attributes:
        efforts: Each allowed model id, with the efforts it accepts. An empty
            tuple means the model has no effort control.
        parent_model: The model a pick with no model runs on: the parent
            turn's own model.
        missing_keys: Models the chat does not list because no key is
            saved for their provider, each with that provider. A pick of one
            gets a refusal that names the missing key.
        cli_models: The allowed models that run on a host CLI, as a child CLI turn.
    """

    efforts: Mapping[str, tuple[str, ...]]
    parent_model: str
    missing_keys: Mapping[str, str] = field(default_factory=dict)
    cli_models: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SubagentRouting:
    """What a chat turn needs to run subagents.

    Attributes:
        catalog: The allowed models and efforts.
        route: Resolves a checked pick to the model config the subagent runs
            on, with the same routing and credentials as the parent turn; on
            the server also with its billing source. It raises :class:`SubagentPickError` for a pick that
            the parent's route cannot serve.
        hold: Holds the wallet headroom of one routed subagent while it
            runs. It raises :class:`SubagentPickError` when the wallet cannot
            cover one more subagent. It yields a check that the subagent runs
            before each model call, or ``None`` for no check. The default
            holds nothing and yields ``None``.
        refresh: Builds the routing again from the chat's current model list,
            at each subagent call, or ``None`` to keep this routing for the
            whole turn. The Mac app sets it, so a subagent pick always
            matches the composer's model picker (SKY-1373).
        earlier: The ended subagent tasks of the stored chat, oldest first,
            which a call can continue. Only the turn's first routing holds them.
        notices: The subagent ends of earlier turns that the main agent did not
            get, oldest first. Also only in the first routing.
        accounts: The user's account pick of each host CLI, by provider id. The chat's record holds the pick of
            the CLI that runs the turn, but not yet the pick of another CLI.
    """

    catalog: SubagentCatalog
    route: Callable[[str, str | None], Coroutine[Any, Any, Any]]
    hold: Callable[[Any], contextlib.AbstractContextManager[Any]] = lambda _config: contextlib.nullcontext()
    refresh: Callable[[], Coroutine[Any, Any, SubagentRouting]] | None = None
    earlier: tuple[HelperTask, ...] = ()
    notices: tuple[SubagentNotice, ...] = ()
    accounts: Mapping[str, str] = field(default_factory=dict)

    def report_of(self, helper: str) -> str | None:
        """Return the last report that a subagent of an earlier turn gave.

        Args:
            helper: The subagent's id.

        Returns:
            The whole report, or ``None`` when no earlier turn had the subagent.
        """
        # ``earlier`` holds every end in its order, so a missed end counts only for a helper that it does not name.
        ends = [(notice.helper, notice.report) for notice in self.notices]
        ends += [(task.helper, task.report) for task in self.earlier]
        return next((report for known, report in reversed(ends) if known == helper), None)

    def models_now(self, loop: asyncio.AbstractEventLoop) -> str:
        """Name the models that a subagent can run on now.

        Args:
            loop: The turn's event loop.

        Returns:
            The names.
        """
        if self.refresh is None:
            return _listed_models(self.catalog)
        current = _wait_unless_stopped(
            asyncio.run_coroutine_threadsafe(self.refresh(), loop), "The agent turn stopped before the list was read"
        )
        return _listed_models(current.catalog)


class SubagentHeadroom:
    """The wallet headroom that the running subagents of one turn hold.

    The turn bills at its end, so a subagent that starts while its siblings
    run would see none of their spend. Each running subagent holds a fixed
    headroom instead, and each new one checks the wallet less that headroom.
    A fixed headroom does not cover a long subagent, so each one also checks
    the wallet before each of its model calls.
    """

    def __init__(self, check: Callable[[int], None], cents_each: int) -> None:
        """Start with no running subagent.

        Args:
            check: Checks the wallet; it gets the cents that the running
                subagents hold and raises :class:`SubagentPickError` when the
                rest cannot cover one more subagent.
            cents_each: The headroom that one running subagent holds.
        """
        self._check = check
        self._cents_each = cents_each
        self._held = 0
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def hold(self) -> Generator[Callable[[], None]]:
        """Check the wallet, then hold one subagent's headroom until the block ends.

        Yields:
            The check for each model call of the subagent. It counts the
            turn's spend so far, with the siblings' spend, but no held
            headroom, so a running subagent stops only when the wallet is spent.
        """
        # One lock over the check and the hold: two subagents that start at once must not both
        # pass on the same headroom.
        with self._lock:
            self._check(self._held)
            self._held += self._cents_each
        try:
            yield self._check_running
        finally:
            with self._lock:
                self._held -= self._cents_each

    def _check_running(self) -> None:
        """Check the wallet before a model call of a running subagent.

        Raises:
            SubagentPickError: When the wallet, less the turn's spend, is below
                the minimum. Its text tells the model that the balance ran out,
                not that a new subagent cannot start.
        """
        try:
            self._check(0)
        except SubagentPickError as error:
            # The start check's text tells the parent to do the task itself; with the wallet spent, it must stop.
            raise SubagentPickError(BALANCE_RAN_OUT) from error


class _HeldHeadroom:
    """The wallet headroom of one subagent, which it gives back while it waits to start."""

    def __init__(self, hold: Callable[[], contextlib.AbstractContextManager[Callable[[], None] | None]]) -> None:
        """Check the wallet and hold the headroom.

        Args:
            hold: Checks the wallet and holds the headroom until its block ends.

        Raises:
            SubagentPickError: When the wallet cannot cover the subagent.
        """
        self._hold = hold
        self._lock = threading.Lock()
        self._held: contextlib.AbstractContextManager[Callable[[], None] | None] | None = None
        self._closed = False
        self.before_call: Callable[[], None] | None = None
        self.take()

    def take(self) -> None:
        """Check the wallet and hold the headroom, unless the subagent ended.

        Raises:
            SubagentPickError: When the wallet cannot cover the subagent.
        """
        with self._lock:
            # A stop can end the subagent while a thread still checks the wallet for it.
            if self._closed or self._held is not None:
                return
            held = self._hold()
            self.before_call = held.__enter__()
            self._held = held

    def release(self) -> None:
        """Give the headroom back."""
        with self._lock:
            held, self._held = self._held, None
            if held is not None:
                held.__exit__(None, None, None)

    def close(self) -> None:
        """Give the headroom back for good."""
        with self._lock:
            self._closed = True
        self.release()


def _check_before_each_call(lm: Any, check: Callable[[], None]) -> None:
    """Make the LM run ``check`` before each of its model calls.

    Args:
        lm: The subagent's LM. Each call goes through its ``forward``.
        check: Raises to refuse the call.
    """
    forward = lm.forward

    def checked(*args: Any, **kwargs: Any) -> Any:
        """Run the check, then the model call.

        Args:
            *args: The call's positional arguments.
            **kwargs: The call's keyword arguments.

        Returns:
            The model's response.
        """
        check()
        return forward(*args, **kwargs)

    # The turn's usage sink holds this LM object, so the check goes on the object, not on a wrapper.
    lm.forward = checked


def model_efforts(entry: CatalogModel, on_cli: bool = False) -> tuple[str, ...]:
    """Return the efforts a catalogue model accepts, in ladder order.

    Args:
        entry: The model's catalogue row.
        on_cli: Whether the model runs on a host CLI, which can also list ``ultra``.

    Returns:
        The efforts. A thinking model with an unknown ladder accepts every
        level, as the composer menu shows it. A model without thinking accepts none.
    """
    if not entry.supports_thinking:
        return ()
    listed = set(REASONING_EFFORTS if entry.reasoning_efforts is None else entry.reasoning_efforts)
    ladder = CLI_EFFORTS if on_cli else REASONING_EFFORTS
    return tuple(level for level in ladder if level != "none" and level in listed)


def build_catalog(
    entries: Iterable[CatalogModel],
    parent_model: str,
    parent_effort: str | None,
    missing_keys: Mapping[str, str] | None = None,
    cli_models: Iterable[str] = (),
) -> SubagentCatalog:
    """Build a chat's subagent catalogue from its model catalogue.

    Args:
        entries: The chat's catalogue rows.
        parent_model: The model the parent turn runs on.
        parent_effort: The effort the parent turn runs at, or ``None``.
        missing_keys: Unlisted models that need a key the user did not save,
            each with its provider.
        cli_models: The listed models that run on a host CLI.

    Returns:
        The catalogue. The parent's own model is always in it, also when the
        catalogue does not list it (a server default or a custom endpoint):
        then it accepts only the parent's effort, or none with thinking off.
    """
    on_cli = frozenset(cli_models)
    efforts = {entry.value: model_efforts(entry, entry.value in on_cli) for entry in entries}
    if parent_model not in efforts:
        efforts[parent_model] = (parent_effort,) if parent_effort and parent_effort not in _THINKING_OFF else ()
    return SubagentCatalog(
        efforts=efforts,
        parent_model=parent_model,
        missing_keys={model: provider for model, provider in (missing_keys or {}).items() if model not in efforts},
        cli_models=on_cli,
    )


def _listed_models(catalog: SubagentCatalog) -> str:
    """Write the catalogue's models, each with the efforts it accepts.

    Args:
        catalog: The chat's subagent catalogue.

    Returns:
        One line of text, for the model to read.
    """
    return "; ".join(
        f"{model} (efforts: {', '.join(allowed)})" if allowed else f"{model} (no effort control)"
        for model, allowed in catalog.efforts.items()
    )


def tool_parameters(catalog: SubagentCatalog, fixed: bool = True) -> dict[str, dict[str, Any]]:
    """Return the ``subagent`` tool's argument schema for a catalogue.

    Args:
        catalog: The chat's subagent catalogue.
        fixed: Whether the catalogue stays the same for the whole turn. A
            catalogue that can change at each call gets free-text ``model``
            and ``effort``, with the turn-start models only as a hint.

    Returns:
        The JSON schema of each argument: ``task``, and the optional ``model``, ``effort``,
        ``helper``, ``title``, ``wait`` and ``request_id``. A fixed catalogue limits them to its
        values; with no effort ladder in it, ``effort`` accepts only null.
    """
    if not fixed:
        model_types: list[dict[str, Any]] = [{"type": "string"}]
        effort_types: list[dict[str, Any]] = [{"type": "string"}]
        hint = (
            f" The models when this turn started: {_listed_models(catalog)}. "
            "The list follows the model picker and can change; a refused pick lists the current models."
        )
    else:
        offered = {level for allowed in catalog.efforts.values() for level in allowed}
        levels = [level for level in CLI_EFFORTS if level in offered]
        model_types = [{"type": "string", "enum": sorted(catalog.efforts)}]
        # An empty ``enum`` is valid JSON Schema, but a provider may reject it and fail the whole turn.
        effort_types = [{"type": "string", "enum": levels}] if levels else []
        hint = ""
    return {
        "task": {
            "type": "string",
            "description": "The whole task, with all the context the subagent needs. It sees nothing else.",
        },
        # ``anyOf`` with null: native tool calls fill an optional argument with
        # null, and :func:`resolve_pick` gives the clear refusal, not the schema check.
        "model": {
            "anyOf": [*model_types, {"type": "null"}],
            "default": None,
            "description": f"The model to run. Leave it out to use your own model, {catalog.parent_model}." + hint,
        },
        "effort": {
            "anyOf": [*effort_types, {"type": "null"}],
            "default": None,
            "description": (
                "The reasoning effort. When the user asks for one in words, set it here. "
                "Else leave it out: the model runs at its default effort, also when it is your own model."
            ),
        },
        "helper": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "The id of a subagent, to continue it with its context and its model. One that still works "
                "takes the new task when it ends its present one. Leave it out for a new subagent."
            ),
        },
        "title": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": "A short name for the task, which the user sees.",
        },
        "wait": {
            "type": "boolean",
            "default": False,
            "description": (
                "False returns the helper id at once, and the report comes by itself when the subagent ends. True "
                f"waits for the report, for at most {MAX_WAIT_SECONDS} seconds; the subagent then goes on."
            ),
        },
        "request_id": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "An id of your choice for this call. A repeated call with the same id gives the same subagent, "
                "not a second one."
            ),
        },
    }


def resolve_pick(catalog: SubagentCatalog, model: str | None, effort: str | None) -> tuple[str, str | None]:
    """Check a subagent's model and effort against the catalogue.

    Args:
        catalog: The chat's subagent catalogue.
        model: The picked model id, or ``None`` for the parent's model.
        effort: The picked effort, or ``None`` for the default.

    Returns:
        The model and effort to run. With no model, it is the parent's. With
        no effort, the effort is ``None``, the model's catalogue default, also
        on the parent's model: a subagent never copies the parent's level.

    Raises:
        SubagentPickError: When the model is not in the catalogue, or the
            model does not accept the effort.
    """
    picked = model or catalog.parent_model
    if picked not in catalog.efforts:
        provider = catalog.missing_keys.get(picked)
        if provider:
            raise SubagentPickError(
                f"No key for {provider}: model {picked!r} needs a saved {provider} key. "
                "Save one in Settings, or pick one of the listed models."
            )
        raise SubagentPickError(
            f"Model {picked!r} is not in this chat's model catalogue. Pick one of the listed models."
        )
    allowed = catalog.efforts[picked]
    if not effort:
        return picked, None
    if effort not in allowed:
        if not allowed:
            raise SubagentPickError(f"Model {picked!r} has no effort control. Leave effort out.")
        raise SubagentPickError(
            f"Model {picked!r} does not accept effort {effort!r}. It accepts: {', '.join(allowed)}."
        )
    return picked, effort


def helper_call() -> str | None:
    """Return the call id of the subagent that runs here.

    Returns:
        The id, or ``None`` in the main agent.
    """
    return _PARENT_CALL.get()


def tag_parent(emit: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """Wrap a turn's emitter so a subagent's tool rows and requests to the user name the subagent.

    Args:
        emit: The turn's emitter.

    Returns:
        An emitter that adds ``parent_id`` to each event in ``_NESTED_EVENTS``
        sent from a subagent's tool call.
    """

    def tagged(event: dict[str, Any]) -> None:
        """Send one event, with the subagent's call id on a nested one.

        Args:
            event: The stream event.
        """
        parent = _PARENT_CALL.get()
        if parent and event.get("event") in _NESTED_EVENTS and isinstance(event.get("data"), dict):
            # A row that already has a parent belongs to a code-mode script of the subagent.
            event = {**event, "data": {"parent_id": parent, **event["data"]}}
        emit(event)

    return tagged


def _wait_unless_stopped(
    future: concurrent.futures.Future[Any],
    stopped_message: str,
    cancelled: Callable[[], bool] = lambda: False,
) -> Any:
    """Wait for work on the turn's loop, and cancel it when the turn stops.

    A stopped turn cannot cancel the tool's thread, so the thread polls the
    stop and cancels the work itself.

    Args:
        future: The work, sent to the turn's loop.
        stopped_message: The error text when the turn stops first.
        cancelled: Tells whether the user stopped only this work; checked before the turn's stop.

    Returns:
        The work's value, or ``None`` when ``cancelled`` cancelled it.

    Raises:
        RuntimeError: When the turn stops before the work ends.
    """
    while True:
        done, _ = concurrent.futures.wait((future,), timeout=_STOP_POLL_SECONDS)
        if done:
            return future.result()
        if cancelled():
            future.cancel()
            return None
        if turn_stopped():
            future.cancel()
            raise RuntimeError(stopped_message)


class _SubagentSig(dspy.Signature):
    """Do the task with your tools. Nobody answers questions while you work.

    When you finish, submit a complete report: what you found or did, with
    the facts the caller needs. The caller sees only your report.
    """

    task: str = dspy.InputField(desc="The task from the agent that called you.")
    report: str = dspy.OutputField(desc="Your complete report of the result.")


_NO_QUESTIONS = "Nobody answers questions while you work."
# A tagged CLI can ask with its own question tool, and the user sees the card.
_FEW_QUESTIONS = "Ask the user a question only when you cannot do the task without the answer."


def run_as_subagent(call_id: str, func: Callable[..., Any], /, **kwargs: Any) -> Any:
    """Run one parent tool call for a subagent.

    Args:
        call_id: The subagent call's id, which the turn's emitter puts on the tool's rows.
        func: The parent's tool.
        **kwargs: The tool call's arguments.

    Returns:
        The tool's value, with the folder step of a scratch refusal given back to the parent.
    """
    token = _PARENT_CALL.set(call_id)
    try:
        result = func(**kwargs)
    finally:
        _PARENT_CALL.reset(token)
    if isinstance(result, str) and _PARENT_FOLDER_STEP in result:
        return result.replace(_PARENT_FOLDER_STEP, _SUBAGENT_FOLDER_STEP)
    return result


def subagent_instructions(environment: Iterable[str] | None, asks: bool = False) -> str:
    """Return a subagent's instructions: its brief, then the parent's notes about its environment.

    Args:
        environment: The notes, none of which names a tool the subagent does not get.
        asks: Whether the subagent's own questions reach the user.

    Returns:
        The instructions, the same on the remote and the Mac app Pi paths.
    """
    brief = _SubagentSig.instructions.replace(_NO_QUESTIONS, _FEW_QUESTIONS) if asks else _SubagentSig.instructions
    return "\n\n".join([brief, *(note for note in environment or () if note)])


def subagent_mcp_url(url: str, call_id: str) -> str:
    """Return the tool server URL that a Mac app Pi subagent uses.

    Args:
        url: The turn's MCP endpoint.
        call_id: The subagent call's id.

    Returns:
        The endpoint under the subagent's path.
    """
    return f"{url}{_SUBAGENT_MCP_PATH}{quote(call_id, safe='')}"


def subagent_of_path(path: str) -> str | None:
    """Return the subagent call that an MCP request path names.

    Args:
        path: The request's decoded path.

    Returns:
        The subagent call's id, or ``None`` for a call from the parent.
    """
    _, found, call_id = path.partition(_SUBAGENT_MCP_PATH)
    return call_id if found and call_id else None


def _child_tool(tool: dspy.Tool, call_id: str) -> dspy.Tool:
    """Copy a parent tool so its calls run under a subagent call.

    Args:
        tool: The parent's tool.
        call_id: The subagent call's id.

    Returns:
        A copy whose calls carry ``call_id`` to the emitter and never point to a parent-only tool.
    """
    original = tool.func

    def run(**kwargs: Any) -> Any:
        """Run the parent tool with the subagent call set.

        Args:
            **kwargs: The tool call's arguments.

        Returns:
            The tool's value, with the folder step of a scratch refusal given back to the parent.
        """
        return run_as_subagent(call_id, original, **kwargs)

    child = copy.copy(tool)
    child.func = run
    return child


def _stop_reason(run: SubagentRun) -> str:
    """Say who stopped a subagent.

    Args:
        run: The stopped task.

    Returns:
        The text.
    """
    return AGENT_STOPPED_REPORT if run.agent_stopped else STOPPED_REPORT


def _helper_end(run: SubagentRun) -> str:
    """Return what the main agent gets after each result: the folder warning, then the id to continue with.

    Args:
        run: The task.

    Returns:
        The text that ends the result.
    """
    note = run.folder_note()
    return (f"\n\n({note})" if note else "") + f"\n\n(helper id: {run.helper})"


def _tagged_effort(
    tags: Sequence[Mapping[str, str]], model: str, effort: str | None, own: str | None = None
) -> str | None:
    """Hold a subagent call to the effort that the user tagged its model with.

    Args:
        tags: The tagged models of this message.
        model: The model that the call runs on.
        effort: The call's effort, or ``None``.
        own: The effort of the subagent's earlier task, for a follow-up.

    Returns:
        The effort to ask for.

    Raises:
        SubagentPickError: When the call names another effort than the tags, or must choose between them.
    """
    asked = effort or own
    chosen = list(dict.fromkeys(tag.get("effort") for tag in tags if tag["value"] == model))
    if not chosen or asked in chosen:
        return asked
    # A tag without an effort asks for the model's default. The main agent never picks the level.
    if chosen == [None] or (not effort and len(chosen) == 1):
        return chosen[0]
    levels = [level for level in chosen if level]
    raise SubagentPickError(
        f"The user tagged model {model!r} with effort {', '.join(map(repr, levels))}. "
        f"Set effort to {'one of these' if len(levels) > 1 else 'exactly that'}"
        + (", or leave it out for the tag with no effort." if None in chosen else ".")
    )


def subagent_tool(
    *,
    routing: SubagentRouting,
    tools: list[Any],
    build_lm: Callable[[Any], Any],
    emit: Callable[[dict[str, Any]], None],
    outer_loop: asyncio.AbstractEventLoop,
    binary: str,
    exclude: frozenset[str] = frozenset(),
    environment: list[str] | None = None,
    owner: str | None = None,
    run_cli: CliRunner | None = None,
    runs: SubagentRuns | None = None,
    plan: PlanLimits | None = None,
    code_mode: Callable[[Callable[[dict[str, Any]], None]], CodeMode] | None = None,
    tags: Sequence[Mapping[str, str]] = (),
    tagged: TaggedModels | None = None,
    line: StartLine | None = None,
) -> dspy.Tool:
    """Build the ``subagent`` tool of one chat turn.

    Args:
        routing: The chat's catalogue and model routing.
        tools: The parent turn's tool list. It is read at call time, so tools
            added after this one reach the subagent too.
        build_lm: Builds the metered LM of a routed model config and adds it
            to the turn's metering.
        emit: The turn's emitter; safe from any thread.
        outer_loop: The loop the turn runs on.
        binary: The ``pi`` executable.
        exclude: More parent tools the subagent does not get.
        environment: The parent's instructions about its environment (host
            shell, scratch folder, files, skills). It is read at call time,
            so the parent can fill it after this tool is built.
        owner: The username of the turn's owner, who can stop each subagent;
            ``None`` registers no stop.
        run_cli: Runs a subagent on a host CLI model as a child CLI turn: it
            gets the subagent's program, task, model, effort, transcript
            emitter and thread, and returns the CLI's reply. ``None`` refuses a host CLI pick.
        runs: The turn's subagents, shared with the ``subagent_tasks`` tool. The turn must
            settle and close it. ``None`` keeps them only here.
        plan: The limits of a chat in plan mode; ``None`` for a chat that may make changes.
        code_mode: Builds the ``run_code`` tool of one subagent, with its own variables, from
            the emitter of its rows. ``None`` when the chat has code mode off.
        tags: The models the user tagged in this message. A call for one runs at its tagged effort.
        tagged: The check that each tagged model starts. It shows a tagged model that fails to start.

    Returns:
        The tool.
    """
    skip = {SUBAGENT_TOOL, SUBAGENT_TASKS_TOOL, SUBMIT_TOOL, *exclude}
    table = runs or SubagentRuns(emit)
    stored: dict[str, tuple[HelperTask, ...]] = {}
    # The newest stored task of each subagent. One whose only task never started has no thread, but can go on.
    known = {task.helper: task for task in routing.earlier}
    for done in routing.earlier:
        if done.began:
            stored[done.helper] = (*stored.get(done.helper, ()), done)
    requests: dict[str, concurrent.futures.Future[SubagentRun]] = {}
    # The text of each running task by its call id, for a follow-up on a task that ends early.
    said: dict[str, str] = {}
    lock = threading.Lock()

    def thread_of(helper: str) -> tuple[HelperTask, ...]:
        """Return a subagent's ended tasks.

        Args:
            helper: The subagent's id.

        Returns:
            The tasks, oldest first. What this process saw wins over what the chat stored when the turn began.
        """
        seen = table.thread(helper)
        return stored.get(helper, ()) if seen is None else seen

    def keep(run: SubagentRun, task: str, end: Literal["done", "stopped", "failed"], report: str) -> None:
        """Keep an ended task once, so a follow-up knows it.

        A task that never began is not kept: the subagent's session does not have it, and it changed no file.

        Args:
            run: The task's record.
            task: The task.
            end: How it ended.
            report: Its report, or the reason it has none.
        """
        if not run.began:
            return
        with lock:
            # Both the run and the thread that waits for it can see the end first.
            text = said.pop(run.call_id, None)
            if text is None:
                return
            if end != "done":
                report = _early_report(report, text)
            ended = HelperTask(run.helper, run.model, run.effort, task, report, end)
            table.threads[run.helper] = (*thread_of(run.helper), ended)

    def continued(helper: str, model: str | None) -> tuple[str, str | None]:
        """Check that a subagent can take one more task.

        Args:
            helper: The subagent's id.
            model: The picked model, or ``None``.

        Returns:
            The subagent's model and effort.

        Raises:
            SubagentPickError: When the chat has no such subagent, or it runs on another model.
        """
        run = table.of(helper)
        with lock:
            earlier = thread_of(helper)
        last = earlier[-1] if earlier else run or known.get(helper)
        if last is None:
            raise SubagentPickError(f"No subagent {helper!r} is in this chat. Start a new one.")
        if model and model != last.model:
            raise SubagentPickError(
                f"Subagent {helper!r} runs on {last.model!r}. Leave model out, or start a new subagent."
            )
        return last.model, last.effort

    def child_program(call_id: str, asks: bool = False, continues: bool = False) -> AgentProgram:
        """Build a subagent's program: the parent's tools under the subagent's call, and its brief.

        Args:
            call_id: The subagent call's id.
            asks: Whether the subagent's own questions reach the user.
            continues: Whether the program takes the subagent's earlier tasks as its ``history`` input.

        Returns:
            The program.
        """
        offered = [tool for tool in tools if getattr(tool, "name", None) not in skip]
        notes = environment
        if plan is not None:
            offered = [tool for tool in offered if getattr(tool, "name", None) in plan.read_tools]
            notes = [*(environment or []), _PLAN_PROMPT]
        child_tools = [_child_tool(tool, call_id) for tool in offered]
        signature = _SubagentSig.with_instructions(subagent_instructions(notes, asks))
        if continues:
            signature = signature.append("history", dspy.InputField(), type_=dspy.History)
        return AgentProgram(signature, tools=child_tools, max_iters=SUBAGENT_MAX_ITERS)

    def transcript_of(call_id: str, native_rows: bool) -> Callable[[dict[str, Any]], None]:
        """Build the emitter of a nested turn, which shows its events as the subagent's.

        Args:
            call_id: The subagent call's id.
            native_rows: Whether the nested turn is a host CLI turn, whose own tool rows and
                approval events show inside the subagent's row.

        Returns:
            The emitter.
        """
        text_since_reset = [False]

        def transcript(event: dict[str, Any]) -> None:
            """Send the nested turn's text and thinking as the subagent's, never as the parent's.

            Args:
                event: The nested turn's stream event.
            """
            name = event.get("event")
            data = event.get("data") or {}
            if name == "message_patch" and "parent_id" not in data:
                with lock:
                    if (text := said.get(call_id)) is not None:
                        said[call_id] = cut_utf16(text, data.get("replace") or 0) + str(data.get("chunk") or "")
            if name in _TRANSCRIPT_EVENTS:
                text_since_reset[0] = text_since_reset[0] or name == "message_patch"
                # A CLI's own subagent text already names its own row.
                emit(
                    {**event, "data": {"parent_id": call_id, **data} if native_rows else {**data, "parent_id": call_id}}
                )
            elif name == "message_reset" and text_since_reset[0]:
                # The kept text and the next text are two messages; a break keeps them apart in both views.
                text_since_reset[0] = False
                with lock:
                    if call_id in said:
                        said[call_id] += "\n\n"
                emit({"event": "message_patch", "data": {"chunk": "\n\n", "parent_id": call_id}})
            elif native_rows and name in _CLI_ROW_EVENTS:
                # The child CLI's session, usage, plan and todo events belong to no row of the parent.
                emit({**event, "data": {"parent_id": call_id, **data}} if name in _TAGGED_ROW_EVENTS else event)

        return transcript

    async def run_nested(
        task: str,
        config: Any,
        headroom: _HeldHeadroom,
        call_id: str,
        thread: HelperThread,
    ) -> str:
        """Run the subagent as a nested Pi turn.

        Args:
            task: The task.
            config: The subagent's routed model config.
            headroom: Its wallet headroom. The check of it runs before each
                model call of the subagent, and raises to stop the subagent.
            call_id: The subagent call's id.
            thread: The subagent and its ended tasks.

        Returns:
            The subagent's report.
        """

        def child_emit(event: dict[str, Any]) -> None:
            """Send an event of the subagent's scripts under the subagent's row.

            Args:
                event: The stream event.
            """
            emit({**event, "data": {"parent_id": call_id, **event["data"]}})

        lm = build_lm(config)
        if headroom.before_call is not None:
            _check_before_each_call(lm, headroom.before_call)
        inputs: dict[str, Any] = {"task": task}
        if thread.earlier:
            thread.on_restart()
            inputs["history"] = history_from_turns(
                [turn for past in thread.earlier for turn in (("user", past.task), ("assistant", past.report))],
                input_field="task",
                output_field="report",
            )
        outputs = await run_react_program_on_pi(
            child_program(call_id, continues=bool(thread.earlier)),
            inputs,
            lm,
            input_field="task",
            binary=binary,
            emit=transcript_of(call_id, native_rows=False),
            code_mode=code_mode(child_emit) if code_mode is not None else None,
        )
        report = str(outputs.get("report") or "") if isinstance(outputs, dict) else outputs
        # The parent can run on another provider, and a later turn that knows no key can read the report.
        return redact_secret_text(report, credential_fragments(config.extra.get("api_key")))

    async def run_on_cli(
        runner: CliRunner,
        task: str,
        model: str,
        effort: str | None,
        call_id: str,
        thread: HelperThread,
        own_worktree: bool = False,
    ) -> str:
        """Run the subagent as a child host CLI turn.

        Args:
            runner: Runs the child CLI turn.
            task: The task.
            model: The host CLI model.
            effort: The effort, or ``None`` for the CLI's default.
            call_id: The subagent call's id.
            thread: The subagent and its ended tasks.
            own_worktree: Whether the subagent gets its own Git worktree.

        Returns:
            The CLI's reply, which is the subagent's report.
        """
        return await runner(
            child_program(call_id, asks=True),
            task,
            model,
            effort,
            transcript_of(call_id, native_rows=True),
            replace(thread, own_worktree=own_worktree),
        )

    def subagent(
        task: str,
        model: str | None = None,
        effort: str | None = None,
        helper: str | None = None,
        title: str | None = None,
        wait: bool = False,
        request_id: str | None = None,
        own_worktree: bool = False,
    ) -> str:
        """Start one subagent, and return its id or its report.

        Args:
            task: The task.
            model: The picked model, or ``None``.
            effort: The picked effort, or ``None``.
            helper: The id of a subagent to continue, or ``None``.
            title: The task's short name, or ``None``.
            wait: Whether to wait a short time for the report.
            request_id: The caller's id of this request, or ``None``.
            own_worktree: Whether a new subagent works in its own Git worktree.

        Returns:
            The subagent's id. With ``wait``, its report when it ends in time, or
            :data:`STOPPED_REPORT` when the user stopped it.

        Raises:
            SubagentPickError: When the task is blank or too long, the turn is over, the
                subagent to continue is unknown, the catalogue or the
                parent's route refuses the pick, or the wallet cannot cover
                one more subagent.
            RuntimeError: When the turn stops while the subagent is routed or runs.
        """
        if not task.strip():
            raise SubagentPickError("Give the subagent its task.")
        if len(task) > _MAX_TASK_CHARS or len(title or "") > _MAX_TITLE_CHARS:
            raise SubagentPickError(
                f"The task may have {_MAX_TASK_CHARS} characters and the title {_MAX_TITLE_CHARS}. Shorten them."
            )
        if table.closing.is_set():
            raise SubagentPickError("This turn is over, so it starts no subagent.")
        if own_worktree and helper:
            raise SubagentPickError("A subagent keeps its folder. Leave own_worktree out, or start a new subagent.")
        if own_worktree and plan is not None:
            raise SubagentPickError("This chat is in plan mode, so a subagent cannot get its own worktree.")
        started: concurrent.futures.Future[SubagentRun] = concurrent.futures.Future()
        if request_id:
            with lock:
                first = requests.setdefault(request_id, started)
            if first is not started:
                run = _wait_unless_stopped(first, "The agent turn stopped before the subagent started")
                return joined(run) if wait else started_text(run)

        def work() -> str:
            """Start the subagent and wait for its report.

            Returns:
                The report for the parent.
            """
            try:
                picked, own_effort = continued(helper, model) if helper else (model, None)
                picked_effort = _tagged_effort(tags, picked or routing.catalog.parent_model, effort, own_effort)
                return start_one(task, picked, picked_effort, helper or None, title or "", started, own_worktree)
            except BaseException as error:
                if not started.done():
                    # A refused request started nothing, so the same id may try again.
                    with lock:
                        requests.pop(request_id or "", None)
                    started.set_exception(error)
                raise

        def in_background() -> None:
            """Do the work under the stop of the turn's subagents. The run keeps its end for the parent."""
            with own_turn_stop(table.closing), contextlib.suppress(Exception):
                work()

        threading.Thread(target=copy_context().run, args=(in_background,), name="subagent", daemon=True).start()
        run = _wait_unless_stopped(started, "The agent turn stopped before the subagent started")
        return joined(run) if wait else started_text(run)

    def started_text(run: SubagentRun) -> str:
        """Tell the parent about a subagent that it does not wait for.

        Args:
            run: The started task.

        Returns:
            The text, with the subagent's id.
        """
        return (
            f"Subagent {run.helper} works on this task with {run.model}. You get its report by itself when it ends, "
            f"so go on with your other work.{_helper_end(run)}"
        )

    def joined(run: SubagentRun) -> str:
        """Wait for a task that works in another thread.

        The wait is short, because a CLI has its own limit for one tool call. The task goes on after it.

        Args:
            run: The task.

        Returns:
            The report for the parent, or the subagent's id when the wait ended first.

        Raises:
            RuntimeError: When the turn stops first, or the subagent failed.
        """
        request = TOOL_REQUEST.get()
        table.wait([run], MAX_WAIT_SECONDS if request is None else max(0.0, request.until - time.monotonic()))
        if not run.ended.is_set():
            if turn_stopped():
                raise RuntimeError("The agent turn stopped before the subagent finished")
            return (
                f"Subagent {run.helper} still works on this task with {run.model}. It goes on, so do not start it "
                "again. You get its report by itself when it ends, so go on with your other work."
                f"{_helper_end(run)}"
            )
        table.deliver([run])
        if run.state == "failed":
            raise RuntimeError(f"{run.report}{_helper_end(run)}")
        return f"{run.report}{_helper_end(run)}"

    def start_one(
        task: str,
        model: str | None,
        effort: str | None,
        helper: str | None,
        title: str,
        started: concurrent.futures.Future[SubagentRun],
        own_worktree: bool,
    ) -> str:
        """Check the pick against the current models, then run the subagent.

        Args:
            task: The task.
            model: The picked model, or ``None``.
            effort: The picked effort, or ``None``.
            helper: The subagent to continue, or ``None`` for a new one.
            title: The task's short name, or an empty string.
            started: Gets the run once its row shows.
            own_worktree: Whether the subagent gets its own Git worktree.

        Returns:
            The report for the parent.

        Raises:
            SubagentPickError: When the pick cannot run.
            RuntimeError: When the turn stops while the subagent is routed or runs.
        """
        current = routing
        if routing.refresh is not None:
            # The picker's models can change during a turn, so each call reads them again.
            current = _wait_unless_stopped(
                asyncio.run_coroutine_threadsafe(routing.refresh(), outer_loop),
                "The agent turn stopped before the subagent started",
            )
        try:
            if tagged is not None:
                tagged.keep_available(current.catalog.efforts)
            if helper and model not in current.catalog.efforts and model not in current.catalog.missing_keys:
                # Another model can have another payer, so a follow-up never moves to one.
                raise SubagentPickError(
                    f"Subagent {helper!r} runs on {model!r}, which is not available in this chat now. "
                    "A subagent keeps its model, so start a new subagent for this task."
                )
            picked, picked_effort = resolve_pick(current.catalog, model, effort)
        except SubagentPickError as error:
            if routing.refresh is None:
                raise
            raise SubagentPickError(f"{error} The models now: {_listed_models(current.catalog)}.") from error

        def starting(failure: StartFailure) -> contextlib.AbstractContextManager[None]:
            """Show a tagged model that fails in this step, because then it gets no row of its own.

            Args:
                failure: The kind of a failure in this step.

            Returns:
                The context of the step.
            """
            if tagged is None:
                return contextlib.nullcontext()
            return tagged.starting(picked, picked_effort, failure, task, started)

        # Checked on every start, so a follow-up obeys the mode that the chat has now.
        if plan is not None and picked in current.catalog.cli_models and not plan.can_plan(picked):
            with starting("plan"):
                raise SubagentPickError(
                    f"This chat is in plan mode, and {picked!r} has no plan mode, so it could change files. "
                    "Pick another model."
                )
        run_picked = partial(run_one, task, picked, picked_effort, helper, title, started)
        if picked in current.catalog.cli_models:
            with starting("start"):
                if run_cli is None:
                    raise SubagentPickError(f"Model {picked!r} runs on a coding CLI, which this chat cannot start.")
                # A host CLI bills the user's own CLI account, so it holds no wallet headroom.
                return run_picked(partial(run_on_cli, run_cli, task, picked, picked_effort, own_worktree=own_worktree))
        if own_worktree:
            raise SubagentPickError(
                f"{picked!r} does not run on a coding CLI, so it cannot get its own worktree. Pick another model."
            )
        # Route and hold the headroom before the row: a refused pick or an empty wallet
        # is a result for the model, and a failed call on screen only for a tagged model.
        with starting("start"):
            config = _wait_unless_stopped(
                asyncio.run_coroutine_threadsafe(current.route(picked, picked_effort), outer_loop),
                "The agent turn stopped before the subagent started",
            )
        with starting("credit"), contextlib.closing(_HeldHeadroom(partial(current.hold, config))) as headroom:
            return run_picked(partial(run_nested, task, config, headroom), partial(in_line, headroom))

    @contextlib.asynccontextmanager
    async def in_line(headroom: _HeldHeadroom, run: SubagentRun) -> AsyncGenerator[None]:
        """Keep a subagent's place on the server, from its wait for free memory to its end.

        Args:
            headroom: Its wallet headroom. A subagent that waits holds none.
            run: The task's record.

        Yields:
            Once its process may start.
        """
        if line is None:
            yield
            return

        async def on_wait() -> None:
            """Give the headroom back and show the wait."""
            # In a thread: another subagent's wallet check can hold the same lock.
            await asyncio.to_thread(headroom.release)
            table.queue(run)

        async with line.place(owner or "", on_wait) as waited:
            if waited:
                await asyncio.to_thread(headroom.take)
            yield

    async def in_turn(
        start: Callable[[str, HelperThread], Coroutine[Any, Any, str]],
        place: Callable[[SubagentRun], contextlib.AbstractAsyncContextManager[None]] | None,
        run: SubagentRun,
        task: str,
    ) -> str:
        """Run a task once its subagent ended the task before it.

        Args:
            start: Builds the subagent's run from its call id and its thread.
            place: Waits until the subagent may start, and keeps its place; ``None`` when it never waits.
            run: The task's record.
            task: The task.

        Returns:
            Its report.
        """
        # This task has its own context, so a CLI's approvals and questions name the subagent too.
        _PARENT_CALL.set(run.call_id)
        restarted = threading.Event()
        async with table.one_task(run.helper):
            # Kept before the lock is free, so the subagent's next task always knows this one.
            try:
                async with place(run) if place else contextlib.nullcontext():
                    # A stop ends the task that works first, and it must start no queued task.
                    if turn_stopped():
                        raise RuntimeError("The agent turn stopped before the subagent started")
                    with lock:
                        earlier = thread_of(run.helper)
                    table.begin(run)
                    report = (await start(run.call_id, HelperThread(run.helper, earlier, restarted.set))).strip()
            except BaseException as error:
                if isinstance(error, asyncio.CancelledError):
                    keep(run, task, "stopped", _stop_reason(run))
                else:
                    keep(run, task, "failed", str(error))
                raise
            report = report or "The subagent gave no answer."
            if restarted.is_set() and earlier[-1].end != "done":
                report += (
                    "\n\n(This subagent had no session to continue. It started again with its earlier task and "
                    "the output of that task.)"
                )
            if run.stop.is_set():
                keep(run, task, "stopped", _stop_reason(run))
            else:
                keep(run, task, "done", report)
            return report

    def run_one(
        task: str,
        picked: str,
        picked_effort: str | None,
        helper: str | None,
        title: str,
        started: concurrent.futures.Future[SubagentRun],
        start: Callable[[str, HelperThread], Coroutine[Any, Any, str]],
        place: Callable[[SubagentRun], contextlib.AbstractAsyncContextManager[None]] | None = None,
    ) -> str:
        """Run one checked subagent, with its row, its stop and its report.

        Args:
            task: The task.
            picked: The checked model.
            picked_effort: The checked effort, or ``None``.
            helper: The subagent to continue, or ``None`` for a new one.
            title: The task's short name, or an empty string.
            started: Gets the run once its row shows.
            start: Builds the subagent's run from its call id and its thread.
            place: Waits until the subagent may start, and keeps its place; ``None`` when it never waits.

        Returns:
            The subagent's report, or :data:`STOPPED_REPORT` when the user
            stopped this subagent, with its id.

        Raises:
            RuntimeError: When the turn stops while the subagent runs, or the subagent failed.
        """
        call_id = uuid.uuid4().hex[:12]
        arguments = {
            "task": task,
            "model": picked,
            **({"effort": picked_effort} if picked_effort else {}),
            **({"helper": helper} if helper else {}),
            # The name that the row of a CLI's own subagent reads its title from.
            **({"description": title} if title else {}),
        }
        # Registered before the row shows, so a Stop from the row always finds the subagent.
        stop = get_subagent_stops().add(call_id, owner) if owner else threading.Event()
        run = SubagentRun(call_id, helper or call_id, picked, picked_effort, title or _short(task), stop, plan is None)
        with lock:
            said[call_id] = ""
        try:
            emit(
                {
                    "event": "tool_start",
                    "data": {
                        "id": call_id,
                        "tool": SUBAGENT_TOOL,
                        "reason": "",
                        "arguments": arguments,
                        "kind": "subagent",
                        # The panel offers Stop only for a subagent that a stop can reach.
                        "stoppable": owner is not None,
                        # True until the parent gets the end; a stored true becomes a notice.
                        "uncollected": True,
                        # True until its model starts; a stored true is a task that did nothing.
                        "not_started": True,
                    },
                }
            )
            # The nested turn copies this context, so its tool threads and approval waits see the
            # subagent's own stop through turn_stopped(), as they see a turn stop, and end with it.
            with joined_turn_stop(stop):
                future = asyncio.run_coroutine_threadsafe(in_turn(start, place, run, task), outer_loop)
        except BaseException:
            get_subagent_stops().discard(call_id)
            with lock:
                said.pop(call_id, None)
            raise
        table.add(run)
        started.set_result(run)
        next_read = [time.monotonic()]

        def cancelled() -> bool:
            """Tell whether the user stopped this subagent, here or through another API task.

            Returns:
                Whether the stop is set.
            """
            if not stop.is_set() and owner and time.monotonic() >= next_read[0]:
                next_read[0] = time.monotonic() + _DURABLE_STOP_POLL_SECONDS
                if get_subagent_stops().take_stored_stop(call_id, owner):
                    stop.set()
            return stop.is_set()

        def end(state: Literal["done", "failed", "stopped"], report: str, status: str) -> None:
            """Show and record how the subagent ended.

            Args:
                state: How it ended.
                report: Its report, or the reason it has none.
                status: The row's status. ``stopped`` is only for this subagent's own Stop, not the turn's.
            """
            try:
                emit(
                    {
                        "event": "tool_end",
                        "data": {"id": call_id, "tool": SUBAGENT_TOOL, "status": status, "result": report},
                    }
                )
            finally:
                run.finish(state, report)

        try:
            failure: Exception | None = None
            try:
                report = _wait_unless_stopped(future, "The agent turn stopped before the subagent finished", cancelled)
            except Exception as error:
                failure = error
            finally:
                get_subagent_stops().discard(call_id)
            # Checked after the discard: a stop that the route reported also wins over a report, a turn stop
            # or a failure that came at the same time, so the live row, the saved row and the parent all say
            # stopped.
            if stop.is_set():
                # A task that is cancelled before its first step cannot keep itself.
                keep(run, task, "stopped", _stop_reason(run))
                future.cancel()
                end("stopped", _stop_reason(run), "stopped")
                return f"{_stop_reason(run)}{_helper_end(run)}"
            if failure is not None:
                raise failure
        except BaseException as error:
            if not run.ended.is_set():
                state: Literal["stopped", "failed"] = "stopped" if turn_stopped() else "failed"
                keep(run, task, state, str(error))
                end(state, str(error), "error")
                if state == "failed" and isinstance(error, Exception):
                    raise RuntimeError(f"{error}{_helper_end(run)}") from error
            raise
        end("done", report, "ok")
        return f"{report}{_helper_end(run)}"

    return dspy.Tool(
        subagent,
        name=SUBAGENT_TOOL,
        desc=(
            "Hand a self-contained task to a subagent. It works in the background: this call returns its helper id "
            "at once, and you get its report by itself when it ends. The subagent has your tools, "
            "except this one"
            + (f" and these: {', '.join(sorted(exclude))}" if exclude else "")
            + ". It sees only the task. Pick a model from the list, or leave it out to use "
            + "your own. "
            + "When you have several independent tasks for subagents, put all their calls in the same reply: they run "
            "at the same time. Then go on with your own work, or end your reply while they work: a result that comes "
            "later starts your next turn. "
            "Set wait to true only when you cannot take your next step without the report. A model that is not in the "
            "list cannot run: say so, and never use another one in its place. "
            "A result ends with the subagent's helper id: give it as `helper` to continue that subagent, also "
            "when it failed or was stopped."
        ),
        args={
            **tool_parameters(routing.catalog, fixed=routing.refresh is None),
            **({"own_worktree": _OWN_WORKTREE_PARAMETER} if run_cli is not None and plan is None else {}),
        },
    )


__all__ = [
    "BALANCE_RAN_OUT",
    "STOPPED_REPORT",
    "SUBAGENT_TOOL",
    "HelperTask",
    "HelperThread",
    "SubagentCatalog",
    "SubagentHeadroom",
    "SubagentPickError",
    "SubagentRouting",
    "SubagentStops",
    "build_catalog",
    "get_subagent_stops",
    "helpers_note",
    "lost_calls",
    "model_efforts",
    "resolve_pick",
    "run_as_subagent",
    "stored_helpers",
    "stored_notices",
    "subagent_instructions",
    "subagent_mcp_url",
    "subagent_of_path",
    "subagent_tool",
    "tag_parent",
    "tool_parameters",
]
