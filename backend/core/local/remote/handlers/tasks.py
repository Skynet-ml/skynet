"""Show a paired phone the subagents and background tasks of a chat, and stop one (SKY-1731). [INTERNAL]

The tool calls of the chat are the one source, as on the desktop: each row says
whether its work still runs, and how it ended. :func:`chat_calls_reader` reads
them with the present chat route, so the end of lost work is known here too.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from fastapi.routing import APIRoute

from ....api.auth import AuthenticatedUser
from ....api.routers.agent_history import ConversationMessage, _end_lost_shells, create_agent_history_router
from ....api.routers.generalist_agent import SubagentStopRequest, SubagentStopResponse, _fold_late_event
from ....remote_control.protocol import TASK_ID, Code, Result
from ....service_gateway.agents.background_calls import command_session_id, ended_payload, left_work_running
from ....service_gateway.agents.subagents import SUBAGENT_TOOL
from ..turns import LiveTurn
from .base import CommandContext, GroupHandler, Run, Services, failed

MAX_ENDED = 50
# The contract allows this number of tasks.
_MAX_TASKS = 200
MAX_TEXT_CHARS = 200

_ENDS = {"completed": "done", "cancelled": "stopped", "failed": "failed", "lost": "lost"}
_STOP_CODES = {404: "not_found", 409: "not_confirmed"}
_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_TASK_ID = re.compile(TASK_ID["pattern"])
_ASKS = ("pending_approval", "user_input_request")

Calls = Sequence[dict[str, Any]]
# The function of the stop route: the call and its chat, and the local user.
StopCall = Callable[[SubagentStopRequest, AuthenticatedUser], Awaitable[SubagentStopResponse]]


class TaskRefusedError(Exception):
    """A stop that the computer refuses or could not finish, with a code for the phone."""

    def __init__(self, code: str) -> None:
        """Keep the code.

        Args:
            code: ``not_found``, ``cannot_stop`` or ``not_confirmed``.
        """
        super().__init__(code)
        self.code = code


def chat_calls_reader(job_store: Any, user: AuthenticatedUser) -> Callable[[str, Iterable[dict[str, Any]]], Calls]:
    """Build the reader of a chat's tool calls.

    Args:
        job_store: The application job store.
        user: The local user, who owns the chats.

    Returns:
        A function that takes the chat's id and the stream events of its running turn, which no reply holds yet.
        It returns the calls, oldest first, and raises the route's ``DomainError`` for a chat that is not the user's.
    """
    routes = create_agent_history_router(job_store=job_store).routes
    read = next(route.endpoint for route in routes if isinstance(route, APIRoute) and route.name == "get_conversation")

    def chat_calls(conversation_id: str, events: Iterable[dict[str, Any]] = ()) -> Calls:
        """Read the calls of one chat.

        Args:
            conversation_id: The chat.
            events: The stream events of the running turn.

        Returns:
            The calls, oldest first.
        """
        stored = [call for message in read(conversation_id, user).messages for call in message.tool_calls or []]
        known = {call["id"] for call in stored}
        rows = [row for row in _live_rows(events) if row["id"] not in known]
        live = ConversationMessage(role="assistant", content="", tool_calls=rows, created_at=datetime.now(UTC))
        _end_lost_shells(conversation_id, [live])
        return [*stored, *(live.tool_calls or [])]

    return chat_calls


def running_events(turns: Iterable[LiveTurn]) -> list[dict[str, Any]]:
    """Return the stream events of the running turns of a chat.

    Args:
        turns: The turns, oldest first.

    Returns:
        The events, in order.
    """
    return [event for turn in turns for event in turn.events]


def _live_rows(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build the rows of a running turn from its events, as the turn itself stores them at its end.

    Args:
        events: The stream events, in order.

    Returns:
        The rows, in the order of their start.
    """
    rows: dict[str, dict[str, Any]] = {}
    for event in events:
        data = event.get("data") or {}
        row = rows.get(str(data.get("id", "")))
        if event.get("event") != "background_end":
            _fold_late_event(rows, event)
        elif row is not None:
            end = {key: value for key, value in data.items() if key.startswith("background")}
            end = {"backgroundEnd": data.get("outcome"), "backgroundEndedAt": None, **end}
            tools = sum((other.get("payload") or {}).get("parentId") == row["id"] for other in rows.values())
            row["payload"] = ended_payload(row["payload"], end, tools)
    return list(rows.values())


def list_tasks(calls: Calls) -> dict[str, Any]:
    """List the subagents and background tasks of a chat, the running ones first and then the newest.

    Args:
        calls: The tool calls of the chat, oldest first.

    Returns:
        ``tasks`` with the running tasks and at most :data:`MAX_ENDED` ended ones, and ``truncated``, which tells
        that older tasks are left out.
    """
    tasks = [_task(call) for call in reversed(calls) if _is_task(call)]
    running = [task for task in tasks if task["state"] == "running"]
    ended = [task for task in tasks if task["state"] != "running"]
    shown = [*running, *ended[:MAX_ENDED]][:_MAX_TASKS]
    return {"tasks": shown, "truncated": len(shown) < len(tasks)}


async def stop_task(
    calls: Calls, conversation_id: str, task_id: str, *, user: AuthenticatedUser, stop: StopCall
) -> dict[str, Any]:
    """Stop one task of a chat, and nothing else.

    Args:
        calls: The tool calls of the chat.
        conversation_id: The chat that the command names.
        task_id: The task's id from :func:`list_tasks`.
        user: The local user, who owns the chat.
        stop: The function of the stop route.

    Returns:
        ``state``: how the task ended. A task that ended before keeps its own end.

    Raises:
        TaskRefusedError: ``not_found``, also for a task of another chat, which the stop route alone would stop;
            ``cannot_stop`` for a task that its CLI cannot stop alone; ``not_confirmed`` when no end came in time.
    """
    task = next((_task(call) for call in calls if call["id"] == task_id and _is_task(call)), None)
    if task is None:
        raise TaskRefusedError("not_found")
    if task["state"] != "running":
        return {"state": task["state"]}
    if not task["stoppable"]:
        raise TaskRefusedError("cannot_stop")
    try:
        answer = await stop(SubagentStopRequest(call_id=task_id, conversation_id=conversation_id), user)
    except HTTPException as error:
        raise TaskRefusedError(_STOP_CODES.get(error.status_code, "not_found")) from error
    return {"state": _ENDS[answer.outcome]}


def name_subagent(calls: Calls, event: dict[str, Any]) -> dict[str, Any]:
    """Add the subagent to an approval or a question that a subagent sent to the chat.

    The card keeps its own id, so the answer goes to the call that waits.

    Args:
        calls: The tool calls of the chat, with the running turn.
        event: The stream event. It does not change.

    Returns:
        The event, with ``subagent`` (``id`` and ``name``) in its data when a subagent sent it.
    """
    data = event.get("data") or {}
    rows = {call["id"]: call for call in calls}
    parent, seen = data.get("parent_id"), set()
    # A script of a subagent can stand between the card and the subagent.
    while event.get("event") in _ASKS and parent in rows and parent not in seen:
        if _is_subagent(rows[parent]):
            return {**event, "data": {**data, "subagent": {"id": parent, "name": _name(rows[parent])}}}
        seen.add(parent)
        parent = (rows[parent].get("payload") or {}).get("parentId")
    return event


def _is_subagent(call: dict[str, Any]) -> bool:
    """Tell whether a call is a subagent of Skynet or of a host CLI.

    Args:
        call: The call, as the chat stores it.

    Returns:
        True for a subagent.
    """
    return call.get("tool") == SUBAGENT_TOOL or (call.get("payload") or {}).get("kind") == "subagent"


def _is_task(call: dict[str, Any]) -> bool:
    """Tell whether the list shows a call.

    Args:
        call: The call, as the chat stores it.

    Returns:
        True for a subagent, and for a command that its call left running, also after its end.
    """
    # A call that still runs can wait for its approval, so its command did not start.
    if not _TASK_ID.fullmatch(call["id"]):
        # The contract does not allow the id, and one such row would refuse the whole list.
        return False
    return _is_subagent(call) or (call.get("status") == "done" and left_work_running(call))


def _state(call: dict[str, Any]) -> str:
    """Read the state of a task, with the rules of ``subagentEnd`` and ``backgroundOf`` in the panel.

    Args:
        call: The call of the task.

    Returns:
        ``running``, ``done``, ``failed``, ``stopped`` or ``lost``.
    """
    payload = call.get("payload") or {}
    end = _ENDS.get(str(payload.get("backgroundEnd")))
    if _is_subagent(call):
        if payload.get("stopped"):
            return "stopped"
        if call.get("status") == "running":
            return "running"
        if call.get("status") == "error" and end != "lost":
            return "failed"
        if call.get("status") != "error" and payload.get("background") is not True:
            return "done"
    return end or "running"


def _task(call: dict[str, Any]) -> dict[str, Any]:
    """Describe a task for the phone.

    Args:
        call: The call of the task.

    Returns:
        The row of the contract: the id, kind, name, state, start in epoch ms when it is known, last line, and
        whether a stop can reach it.
    """
    payload = call.get("payload") or {}
    state = _state(call)
    started_at = call.get("startedAt")
    subagent = _is_subagent(call)
    stoppable = payload.get("stoppable")
    if subagent and stoppable is None:
        stoppable = payload.get("background") is True
    return {
        "task_id": call["id"],
        "kind": "subagent" if subagent else "command",
        "title": _name(call),
        "state": state,
        "stoppable": state == "running" and stoppable is not False,
        "last_line": _last_line(call),
        **({} if started_at is None else {"started_at": started_at}),
    }


def _name(call: dict[str, Any]) -> str:
    """Name a task by its title, or by the first line of its work.

    Args:
        call: The call of the task.

    Returns:
        The name; empty when the call has none.
    """
    arguments = (call.get("payload") or {}).get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}
    keys = ("title", "description", "task", "prompt", "command", "cmd")
    texts = [arguments.get(key) for key in keys] + [call.get("reason")]
    return next((lines[0] for text in texts if (lines := _lines(text))), "")


def _last_line(call: dict[str, Any]) -> str:
    """Return the last line that a task wrote.

    Args:
        call: The call of the task.

    Returns:
        The line; empty when nothing is known.
    """
    payload = call.get("payload") or {}
    texts = [entry.get("text") for entry in payload.get("transcript") or [] if entry.get("kind") == "text"]
    texts.append(payload.get("backgroundOutput"))
    if command_session_id(call) is not None:
        # What the command wrote before its call returned. Other background work gives its launch text there.
        texts.insert(0, payload["result"].partition("\nOutput:\n")[2])
    elif payload.get("background") is not True:
        texts.append(payload.get("result"))
    return next((lines[-1] for text in reversed(texts) if (lines := _lines(text))), "")


def _lines(text: Any) -> list[str]:
    """Split a text into its lines, as a terminal shows them.

    Args:
        text: The text, or another value, which has no lines.

    Returns:
        The lines that are not empty, without terminal codes, each with at most :data:`MAX_TEXT_CHARS` characters.
    """
    if not isinstance(text, str):
        return []
    # A stored text can hold half of a surrogate pair, and UTF-8 cannot.
    text = _ESCAPES.sub("", text.encode("utf-8", "replace").decode())
    shown = (line.rstrip("\r").rpartition("\r")[2] for line in text.split("\n"))
    clean = (_CONTROLS.sub("", line).strip() for line in shown)
    return [line[:MAX_TEXT_CHARS] for line in clean if line]


class Handler(GroupHandler):
    """Answer ``tasks.list`` and ``tasks.stop``, and name the subagent of a request."""

    group = "tasks"

    def __init__(self, services: Services) -> None:
        """Build the reader of the tool calls.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        self._read_calls = chat_calls_reader(services.job_store, services.user)

    def commands(self) -> Mapping[str, Run]:
        """Return the function of each command."""
        return {"tasks.list": self._list, "tasks.stop": self._stop}

    def name_card(self, turn: LiveTurn, event: dict[str, Any]) -> dict[str, Any]:
        """Name the subagent that asks. It runs in a worker thread.

        Args:
            turn: The turn of the request.
            event: The request.

        Returns:
            The event, with the subagent when a subagent sent it.
        """
        return name_subagent(self._read_calls(turn.chat_id, turn.events), event)

    def _list(self, context: CommandContext) -> Result:
        """List the tasks of the chat.

        Args:
            context: The command.

        Returns:
            The result.
        """
        answer = list_tasks(self._calls(context))
        if any(turn.dropped for turn in context.turns):
            # A very long turn forgets its oldest events, so its first tasks are missing until its reply is stored.
            answer["truncated"] = True
        return Result(Code.OK, answer)

    async def _stop(self, context: CommandContext) -> Result:
        """Stop one task of the chat.

        Args:
            context: The command.

        Returns:
            The result.
        """
        calls = await asyncio.to_thread(self._calls, context)
        # The person can take the chat out while the calls are read.
        await asyncio.to_thread(self._check_limits, context)
        user = self.services.user
        stop = self.services.agent().stop_subagent
        try:
            answer = await stop_task(calls, context.command.chat_id, context.body["task_id"], user=user, stop=stop)
        except TaskRefusedError as error:
            return Result(Code.NOT_FOUND) if error.code == "not_found" else failed(error.code)
        return Result(Code.OK, answer)

    def _calls(self, context: CommandContext) -> Calls:
        """Read the tool calls of the chat, with the ones of its running turns.

        Args:
            context: The command.

        Returns:
            The calls, oldest first.
        """
        return self._read_calls(context.command.chat_id, running_events(context.turns))

    @staticmethod
    def _check_limits(context: CommandContext) -> None:
        """Ask the limits again before the effect.

        Args:
            context: The command.
        """
        with context.commit():
            pass
