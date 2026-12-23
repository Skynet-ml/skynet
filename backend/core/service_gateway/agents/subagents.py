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
model to give each tagged model its part through this tool. A finished
subagent can take a follow-up task by its id: :func:`stored_helpers` reads
the finished ones back from the stored chat.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import copy
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Coroutine, Generator, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal, cast
from urllib.parse import quote

import dspy
from sqlalchemy import delete, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ...api.model_catalog import REASONING_EFFORTS, CatalogModel
from ...storage.models import AgentApprovalModel
from .agent_program import SUBMIT_TOOL, AgentProgram, history_from_turns
from .host_shell import USE_FOLDER_TOOL
from .pi_bridge import joined_turn_stop, turn_stopped
from .pi_react import run_react_program_on_pi

logger = logging.getLogger(__name__)

SUBAGENT_TOOL = "subagent"
SUBAGENT_MAX_ITERS = 12
# More calls wait for a free place. Each running subagent is a whole agent, on the Mac often a CLI process.
SUBAGENT_MAX_RUNNING = 4
# The earlier subagents that the note lists for a follow-up, newest last.
_LISTED_HELPERS = 8
_HELPER_TASK_CHARS = 120
_HELPER_ID = re.compile(r"[0-9a-f]{12}")
BALANCE_RAN_OUT = "The balance ran out while this subagent ran. Stop and tell the user to add credit."
_STOP_POLL_SECONDS = 0.5
# How often a running subagent reads a stop that another API task stored, and how long that
# task waits for the subagent to take it before it says no subagent runs under the id.
_DURABLE_STOP_POLL_SECONDS = 1.0
_DURABLE_STOP_WAIT_SECONDS = 3.0
# Thinking off: ``none`` in a remote chat, ``off`` in a Mac app Pi chat. No
# effort ladder lists it, yet a subagent on the parent's model keeps it.
_THINKING_OFF = frozenset({"none", "off"})

# The subagent call that a nested tool runs under. The turn's emitter reads
# it, so the nested tool's row shows inside the subagent's row.
_PARENT_CALL: ContextVar[str | None] = ContextVar("subagent_parent_call", default=None)
# The scratch shell's refusal (host_shell.SCRATCH_PATH_REFUSAL) ends with this step, and a subagent has no
# use_folder, so its copy of exec_command gives the step back to the parent.
_PARENT_FOLDER_STEP = f"Call {USE_FOLDER_TOOL} with the absolute path of the user's folder first."
_SUBAGENT_FOLDER_STEP = "Say in your report which folder the task needs, so your parent can pick it."
# A Mac app Pi subagent calls the turn's tool server under this path, so the server knows which subagent calls.
_SUBAGENT_MCP_PATH = "/subagent/"
# The parent gets this report from a subagent that the user stopped, and its turn goes on.
STOPPED_REPORT = "The user stopped this subagent before it finished."
# The nested turn's events that go to the subagent's transcript. Its message_reset
# is left out: the transcript keeps the subagent's text before each tool, and a reset
# would take back the parent's text; a paragraph break stands for it. Its pending-call
# events are the main row's.
_TRANSCRIPT_EVENTS = frozenset({"message_patch", "reasoning_patch"})
# The events of a child CLI turn that show inside the subagent's row; the tagged ones name the row.
_TAGGED_ROW_EVENTS = frozenset({"tool_start", "tool_end"})
_CLI_ROW_EVENTS = _TAGGED_ROW_EVENTS | {"tool_output", "approval_expired", "provider_notice"}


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
        it, so a requester answers "stopped" only for a stop that a subagent took.

        Args:
            call_id: The subagent's ``tool_start`` id.
            owner: The username of the caller.

        Returns:
            True when the running subagent took the stop; False when no shared store is bound or no
            subagent of the caller took it in time, so none runs under the id.
        """
        if self._engine is None:
            return False
        key = _durable_stop_key(call_id, owner)
        try:
            state = await asyncio.to_thread(self._store_stop, key)
            deadline = time.monotonic() + _DURABLE_STOP_WAIT_SECONDS
            while state == "waiting" and time.monotonic() < deadline:
                await asyncio.sleep(_DURABLE_STOP_POLL_SECONDS / 2)
                state = await asyncio.to_thread(self._stop_state, key)
            if state == "waiting":
                # Deleting the waiting row decides the race: if it is not there, the subagent took it.
                removed = await asyncio.to_thread(self._delete_stop, key, waiting_only=True)
                state = "gone" if removed else await asyncio.to_thread(self._stop_state, key)
            if state == "taken":
                await asyncio.to_thread(self._delete_stop, key)
        except SQLAlchemyError:
            logger.warning("Could not store a subagent stop for another API task", exc_info=True)
            return False
        return state == "taken"

    def _store_stop(self, key: str) -> Literal["waiting", "taken"]:
        """Write a waiting stop, unless a subagent already took one under the key.

        Args:
            key: The stop's ``agent_approvals`` key.

        Returns:
            ``taken`` when a subagent already took a stop under the key, else ``waiting``.
        """
        with Session(self._engine) as session:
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

    def take_stored_stop(self, call_id: str, owner: str) -> bool:
        """Take a stop that another API task stored for a subagent that runs here.

        Args:
            call_id: The subagent's ``tool_start`` id.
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
    return f"subagent-stop:{digest}"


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
class HelperTask:
    """One finished task of a subagent, which the subagent can continue from.

    Attributes:
        helper: The subagent's id, the call id of its first task.
        model: The model it ran on.
        effort: The effort it ran at, or ``None``.
        task: The task.
        report: Its report.
    """

    helper: str
    model: str
    effort: str | None
    task: str
    report: str


@dataclass(frozen=True)
class HelperThread:
    """The subagent that a host CLI run belongs to.

    Attributes:
        helper: The subagent's id.
        earlier: Its finished tasks, oldest first; empty for a new subagent.
    """

    helper: str
    earlier: tuple[HelperTask, ...] = ()


# Runs a subagent as a child host CLI turn: its program, task, model, effort, transcript emitter and thread, to the
# reply.
CliRunner = Callable[
    [AgentProgram, str, str, str | None, Callable[[dict[str, Any]], None], HelperThread], Coroutine[Any, Any, str]
]


def stored_helpers(calls: Iterable[Any]) -> tuple[HelperTask, ...]:
    """Read the finished subagent tasks from a chat's stored tool calls.

    Args:
        calls: The stored calls, oldest first.

    Returns:
        The tasks that ended with a report, oldest first. A failed or stopped task is not one.
    """
    tasks = []
    for call in calls:
        if not isinstance(call, dict) or call.get("tool") != SUBAGENT_TOOL or call.get("status") != "done":
            continue
        payload = call.get("payload")
        # Codex names its own subagent calls the same; those have no ``subagent`` payload of Skynet.
        if not isinstance(payload, dict) or payload.get("kind") != "subagent" or payload.get("stopped"):
            continue
        arguments = payload.get("arguments")
        report = payload.get("result")
        if not isinstance(arguments, dict) or not isinstance(report, str):
            continue
        helper, model = arguments.get("helper") or call.get("id"), arguments.get("model")
        if not isinstance(helper, str) or not _HELPER_ID.fullmatch(helper) or not isinstance(model, str):
            continue
        tasks.append(HelperTask(helper, model, arguments.get("effort"), str(arguments.get("task") or ""), report))
    return tuple(tasks)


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
    return json.dumps(short, ensure_ascii=False).replace("<", "\\u003c")


def helpers_note(
    tags: Sequence[Mapping[str, str]], earlier: Sequence[HelperTask], catalog: SubagentCatalog | None
) -> str:
    """Write the note about the models the user tagged and the subagents that can continue.

    Args:
        tags: The tagged models of this message, each with its ``value`` and ``label``.
        earlier: The chat's finished subagent tasks, oldest first.
        catalog: The models the chat's subagents may use, or ``None`` when the turn has no subagent tool.

    Returns:
        The note and a blank line, or an empty string when there is nothing to say.
    """
    lines: list[str] = []
    if tags:
        ready = [tag for tag in tags if catalog is not None and tag["value"] in catalog.efforts]
        if ready:
            lines += [
                "The user tagged these models in this message. You stay in charge of the chat and of the final answer.",
                *(f"- {_one_line(tag['label'], 80)}: model {json.dumps(tag['value'])}" for tag in ready),
                f"Give each tagged model its part with the `{SUBAGENT_TOOL}` tool, and set `model` to its exact id. "
                "If the tool is not in your list, find it with your tool search. Your CLI's own subagents "
                "cannot run these models.",
                "Decide each part from the message. If the message gives one job to all, give each model that job. "
                "A subagent sees only its task, so write all the context into it.",
                "Send independent tasks in one reply, and they run at the same time. All of them work in this "
                "chat's folder: let tasks run together only when they read, or when each changes different files. "
                "Else send them one after the other.",
                "Never do a tagged model's part with another model. When one fails or is stopped, say so to the "
                "user with the reason.",
            ]
        if missing := [tag for tag in tags if tag not in ready]:
            lines += [
                "These tagged models cannot run in this chat now. Tell the user, and do not use another model "
                "in their place:",
                *(f"- {_one_line(tag['label'], 80)}: model {_one_line(tag['value'], 200)}" for tag in missing),
            ]
    if catalog is not None and earlier:
        latest = {task.helper: task for task in earlier}
        first: dict[str, HelperTask] = {}
        for task in earlier:
            first.setdefault(task.helper, task)
        lines += [
            f"These subagents of this chat finished. To continue one with its context, call `{SUBAGENT_TOOL}` with "
            "its `helper` id:",
            *(
                f"- helper {task.helper}: model {json.dumps(task.model)}, "
                f"first task {_one_line(first[task.helper].task, _HELPER_TASK_CHARS)}"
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
        parent_effort: The effort the parent turn runs at, or ``None``.
        missing_keys: Models the chat does not list because no key is
            saved for their provider, each with that provider. A pick of one
            gets a refusal that names the missing key.
        cli_models: The allowed models that run on a host CLI, as a child CLI turn.
    """

    efforts: Mapping[str, tuple[str, ...]]
    parent_model: str
    parent_effort: str | None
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
        earlier: The finished subagent tasks of the stored chat, oldest first,
            which a call can continue. Only the turn's first routing holds them.
    """

    catalog: SubagentCatalog
    route: Callable[[str, str | None], Coroutine[Any, Any, Any]]
    hold: Callable[[Any], contextlib.AbstractContextManager[Any]] = lambda _config: contextlib.nullcontext()
    refresh: Callable[[], Coroutine[Any, Any, SubagentRouting]] | None = None
    earlier: tuple[HelperTask, ...] = ()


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


def model_efforts(entry: CatalogModel) -> tuple[str, ...]:
    """Return the efforts a catalogue model accepts, in ladder order.

    Args:
        entry: The model's catalogue row.

    Returns:
        The efforts. A thinking model with an unknown ladder accepts every
        level, as the composer menu shows it. A model without thinking accepts none.
    """
    if not entry.supports_thinking:
        return ()
    listed = set(REASONING_EFFORTS if entry.reasoning_efforts is None else entry.reasoning_efforts)
    return tuple(level for level in REASONING_EFFORTS if level != "none" and level in listed)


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
    efforts = {entry.value: model_efforts(entry) for entry in entries}
    if parent_model not in efforts:
        efforts[parent_model] = (parent_effort,) if parent_effort and parent_effort not in _THINKING_OFF else ()
    return SubagentCatalog(
        efforts=efforts,
        parent_model=parent_model,
        parent_effort=parent_effort,
        missing_keys={model: provider for model, provider in (missing_keys or {}).items() if model not in efforts},
        cli_models=frozenset(cli_models),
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
        The JSON schema of each argument: ``task``, and the optional
        ``model``, ``effort`` and ``helper``. A fixed catalogue limits them to its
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
        levels = [level for level in REASONING_EFFORTS if level in offered]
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
                "The reasoning effort. Leave it out for your own effort with your own model, "
                "or for the model's default with another model."
            ),
        },
        "helper": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "description": (
                "The id of a finished subagent, to continue it with its context and its model. "
                "Leave it out for a new subagent."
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
        The model and effort to run. With no model, both are the parent's
        unless an effort is picked. With no effort, the effort is ``None``
        (the model's catalogue default), except on the parent's model, which
        keeps the parent's effort when the model accepts it, and keeps
        thinking off when the parent runs with thinking off.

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
    thinking_off = picked == catalog.parent_model and catalog.parent_effort in _THINKING_OFF
    # The route checks the resolved pick again, so the parent's thinking off passes as an effort too.
    if thinking_off and effort in (None, "", catalog.parent_effort):
        return picked, catalog.parent_effort
    if not effort:
        # The composer sends an effort also for a model with no effort control, and
        # ``none`` for thinking off: neither is a level the subagent can be asked to run.
        inherited = catalog.parent_effort if picked == catalog.parent_model else None
        return picked, inherited if inherited in allowed else None
    if effort not in allowed:
        if not allowed:
            raise SubagentPickError(f"Model {picked!r} has no effort control. Leave effort out.")
        raise SubagentPickError(
            f"Model {picked!r} does not accept effort {effort!r}. It accepts: {', '.join(allowed)}."
        )
    return picked, effort


def tag_parent(emit: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """Wrap a turn's emitter so a subagent's tool rows name the subagent.

    Args:
        emit: The turn's emitter.

    Returns:
        An emitter that adds ``parent_id`` to a ``tool_start`` and a
        ``tool_end`` sent from a subagent's tool call.
    """

    def tagged(event: dict[str, Any]) -> None:
        """Send one event, with the subagent's call id on a nested tool row.

        Args:
            event: The stream event.
        """
        parent = _PARENT_CALL.get()
        if parent and event.get("event") in ("tool_start", "tool_end") and isinstance(event.get("data"), dict):
            event = {**event, "data": {**event["data"], "parent_id": parent}}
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

    Returns:
        The tool.
    """
    skip = {SUBAGENT_TOOL, SUBMIT_TOOL, *exclude}
    # Used only on the turn's loop. A waiting subagent already shows its row, so its Stop works.
    places = asyncio.Semaphore(SUBAGENT_MAX_RUNNING)
    threads: dict[str, tuple[HelperTask, ...]] = {}
    for done in routing.earlier:
        threads[done.helper] = (*threads.get(done.helper, ()), done)
    busy: set[str] = set()
    threads_lock = threading.Lock()

    @contextlib.contextmanager
    def continued(helper: str | None, model: str | None) -> Generator[HelperThread | None]:
        """Take a finished subagent for one more task.

        Args:
            helper: The subagent's id, or ``None`` for a new one.
            model: The picked model, or ``None``.

        Yields:
            The subagent's thread, or ``None`` for a new subagent.

        Raises:
            SubagentPickError: When no subagent finished under the id, it runs
                on another model, or it still works.
        """
        if not helper:
            yield None
            return
        with threads_lock:
            if helper in busy:
                raise SubagentPickError(f"Subagent {helper!r} still works. Wait for its report first.")
            earlier = threads.get(helper)
            if earlier is None:
                raise SubagentPickError(f"No finished subagent {helper!r} is in this chat. Start a new one.")
            if model and model != earlier[-1].model:
                raise SubagentPickError(
                    f"Subagent {helper!r} runs on {earlier[-1].model!r}. Leave model out, or start a new subagent."
                )
            busy.add(helper)
        try:
            yield HelperThread(helper, earlier)
        finally:
            with threads_lock:
                busy.discard(helper)

    def child_program(call_id: str, asks: bool = False, continues: bool = False) -> AgentProgram:
        """Build a subagent's program: the parent's tools under the subagent's call, and its brief.

        Args:
            call_id: The subagent call's id.
            asks: Whether the subagent's own questions reach the user.
            continues: Whether the program takes the subagent's earlier tasks as its ``history`` input.

        Returns:
            The program.
        """
        child_tools = [_child_tool(tool, call_id) for tool in tools if getattr(tool, "name", None) not in skip]
        signature = _SubagentSig.with_instructions(subagent_instructions(environment, asks))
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
            if name in _TRANSCRIPT_EVENTS:
                text_since_reset[0] = text_since_reset[0] or name == "message_patch"
                # A CLI's own subagent text already names its own row.
                emit(
                    {**event, "data": {"parent_id": call_id, **data} if native_rows else {**data, "parent_id": call_id}}
                )
            elif name == "message_reset" and text_since_reset[0]:
                # The kept text and the next text are two messages; a break keeps them apart in both views.
                text_since_reset[0] = False
                emit({"event": "message_patch", "data": {"chunk": "\n\n", "parent_id": call_id}})
            elif native_rows and name in _CLI_ROW_EVENTS:
                # The child CLI's session, usage, plan and todo events belong to no row of the parent.
                emit({**event, "data": {"parent_id": call_id, **data}} if name in _TAGGED_ROW_EVENTS else event)

        return transcript

    async def run_nested(
        task: str,
        config: Any,
        before_call: Callable[[], None] | None,
        call_id: str,
        thread: HelperThread,
    ) -> str:
        """Run the subagent as a nested Pi turn.

        Args:
            task: The task.
            config: The subagent's routed model config.
            before_call: Runs before each model call of the subagent; it
                raises to stop the subagent. ``None`` runs nothing.
            call_id: The subagent call's id.
            thread: The subagent and its finished tasks.

        Returns:
            The subagent's report.
        """
        lm = build_lm(config)
        if before_call is not None:
            _check_before_each_call(lm, before_call)
        inputs: dict[str, Any] = {"task": task}
        if thread.earlier:
            inputs["history"] = history_from_turns(
                [
                    turn
                    for past in thread.earlier
                    for turn in (("user", past.task), ("assistant", past.report))
                ],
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
        )
        return str(outputs.get("report") or "") if isinstance(outputs, dict) else outputs

    async def run_on_cli(
        runner: CliRunner,
        task: str,
        model: str,
        effort: str | None,
        call_id: str,
        thread: HelperThread,
    ) -> str:
        """Run the subagent as a child host CLI turn.

        Args:
            runner: Runs the child CLI turn.
            task: The task.
            model: The host CLI model.
            effort: The effort, or ``None`` for the CLI's default.
            call_id: The subagent call's id.
            thread: The subagent and its finished tasks.

        Returns:
            The CLI's reply, which is the subagent's report.
        """
        return await runner(
            child_program(call_id, asks=True), task, model, effort, transcript_of(call_id, native_rows=True), thread
        )

    def subagent(
        task: str, model: str | None = None, effort: str | None = None, helper: str | None = None
    ) -> str:
        """Run one subagent and return its report.

        Args:
            task: The task.
            model: The picked model, or ``None``.
            effort: The picked effort, or ``None``.
            helper: The id of a finished subagent to continue, or ``None``.

        Returns:
            The subagent's report with its id, or :data:`STOPPED_REPORT` when
            the user stopped this subagent.

        Raises:
            SubagentPickError: When the task is blank, the subagent to
                continue is not free, the catalogue or the
                parent's route refuses the pick, or the wallet cannot cover
                one more subagent.
            RuntimeError: When the turn stops while the subagent is routed or runs.
        """
        if not task.strip():
            raise SubagentPickError("Give the subagent its task.")
        with continued(helper, model) as thread:
            if thread is not None:
                model, effort = thread.earlier[-1].model, effort or thread.earlier[-1].effort
            return start_one(task, model, effort, thread)

    def start_one(task: str, model: str | None, effort: str | None, thread: HelperThread | None) -> str:
        """Check the pick against the current models, then run the subagent.

        Args:
            task: The task.
            model: The picked model, or ``None``.
            effort: The picked effort, or ``None``.
            thread: The subagent to continue, or ``None`` for a new one.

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
            picked, picked_effort = resolve_pick(current.catalog, model, effort)
        except SubagentPickError as error:
            if routing.refresh is None:
                raise
            raise SubagentPickError(f"{error} The models now: {_listed_models(current.catalog)}.") from error
        if picked in current.catalog.cli_models:
            if run_cli is None:
                raise SubagentPickError(f"Model {picked!r} runs on a coding CLI, which this chat cannot start.")
            # A host CLI bills the user's own CLI account, so it holds no wallet headroom.
            start = partial(run_on_cli, run_cli, task, picked, picked_effort)
            return run_one(task, picked, picked_effort, thread, start)
        # Route and hold the headroom before the row: a refused pick or an empty wallet
        # is a result for the model, not a failed call on screen.
        config = _wait_unless_stopped(
            asyncio.run_coroutine_threadsafe(current.route(picked, picked_effort), outer_loop),
            "The agent turn stopped before the subagent started",
        )
        with current.hold(config) as before_call:
            return run_one(task, picked, picked_effort, thread, partial(run_nested, task, config, before_call))

    async def in_a_place(start: Callable[[], Coroutine[Any, Any, str]]) -> str:
        """Run a subagent once fewer than :data:`SUBAGENT_MAX_RUNNING` others run.

        Args:
            start: Builds the subagent's run.

        Returns:
            Its report.
        """
        async with places:
            return await start()

    def run_one(
        task: str,
        picked: str,
        picked_effort: str | None,
        thread: HelperThread | None,
        start: Callable[[str, HelperThread], Coroutine[Any, Any, str]],
    ) -> str:
        """Run one checked subagent, with its row, its stop and its report.

        Args:
            task: The task.
            picked: The checked model.
            picked_effort: The checked effort, or ``None``.
            thread: The subagent to continue, or ``None`` for a new one.
            start: Builds the subagent's run from its call id and its thread.

        Returns:
            The subagent's report with its id, or :data:`STOPPED_REPORT` when
            the user stopped this subagent.

        Raises:
            RuntimeError: When the turn stops while the subagent runs.
        """
        call_id = uuid.uuid4().hex[:12]
        arguments = {
            "task": task,
            "model": picked,
            **({"effort": picked_effort} if picked_effort else {}),
            **({"helper": thread.helper} if thread else {}),
        }
        thread = thread or HelperThread(call_id)
        # Registered before the row shows, so a Stop from the row always finds the subagent.
        stop = get_subagent_stops().add(call_id, owner) if owner else threading.Event()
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
                    },
                }
            )
            # The nested turn copies this context, so its tool threads and approval waits see the
            # subagent's own stop through turn_stopped(), as they see a turn stop, and end with it.
            with joined_turn_stop(stop):
                future = asyncio.run_coroutine_threadsafe(in_a_place(partial(start, call_id, thread)), outer_loop)
        except BaseException:
            get_subagent_stops().discard(call_id)
            raise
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
                future.cancel()
                emit(
                    {
                        "event": "tool_end",
                        "data": {"id": call_id, "tool": SUBAGENT_TOOL, "status": "stopped", "result": STOPPED_REPORT},
                    }
                )
                return STOPPED_REPORT
            if failure is not None:
                raise failure
        except BaseException as error:
            emit(
                {
                    "event": "tool_end",
                    "data": {"id": call_id, "tool": SUBAGENT_TOOL, "status": "error", "result": str(error)},
                }
            )
            raise
        report = report.strip() or "The subagent gave no answer."
        emit({"event": "tool_end", "data": {"id": call_id, "tool": SUBAGENT_TOOL, "status": "ok", "result": report}})
        with threads_lock:
            threads[thread.helper] = (
                *thread.earlier,
                HelperTask(thread.helper, picked, picked_effort, task, report),
            )
        return f"{report}\n\n(helper id: {thread.helper})"

    return dspy.Tool(
        subagent,
        name=SUBAGENT_TOOL,
        desc=(
            "Hand a self-contained task to a subagent and get its report. The subagent has your tools, "
            "except this one"
            + (f" and these: {', '.join(sorted(exclude))}" if exclude else "")
            + ". It sees only the task. Pick a model and an effort from the lists, or leave them out to use "
            + "your own. "
            + "When you have several independent tasks for subagents, put all their calls in the same reply: "
            f"they run at the same time. When more than {SUBAGENT_MAX_RUNNING} run, the others wait. "
            "A report ends with the subagent's helper id: give it as `helper` to continue that subagent."
        ),
        args=tool_parameters(routing.catalog, fixed=routing.refresh is None),
    )


__all__ = [
    "BALANCE_RAN_OUT",
    "STOPPED_REPORT",
    "SUBAGENT_MAX_RUNNING",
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
    "model_efforts",
    "resolve_pick",
    "run_as_subagent",
    "stored_helpers",
    "subagent_instructions",
    "subagent_mcp_url",
    "subagent_of_path",
    "subagent_tool",
    "tag_parent",
    "tool_parameters",
]
