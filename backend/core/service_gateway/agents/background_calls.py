"""Store how a chat's background work ended, on the tool call that started it.

A command or a CLI's task can outlive its tool call. Its end then goes to the
stored call as payload keys: ``backgroundEnd`` (``completed``, ``cancelled``,
``failed`` or ``lost``), ``backgroundEndedAt``, and, when they are known,
``backgroundReason``, ``backgroundExitCode`` and ``backgroundOutput``. A
subagent's report goes to the end of the call's ``transcript``, where the panel
reads what a subagent wrote.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...config import settings
from ...local.chat_providers.base import BackgroundEnded
from ...storage.artifacts import make_storable
from ...storage.models import AgentConversationModel, AgentMessageModel
from .attachment_sandbox import EXEC_COMMAND_TOOL, held_chat_runner
from .cli_turn import running_cli_calls, runs_in_background
from .command_groups import crash_records
from .host_shell import held_host_runner
from .late_helpers import late_calls
from .local_command_runner import STOPPED_BY_AGENT, SessionTable

logger = logging.getLogger(__name__)

# How ``exec_command`` says that its command still runs.
RUNNING_COMMAND = re.compile(r"Process running with session ID (\d+)")

# A command and its output are untrusted text, so they cannot close the notice block, load a skill or attach a file.
_NOTICE_ESCAPES = str.maketrans({"<": "\\u003c", ">": "\\u003e", "&": "\\u0026", "$": "\\u0024", "@": "\\u0040"})
_NOTICE_COMMAND_CHARS = 300
_NOTICE_OUTPUT_CHARS = 500

# The ended work of kept CLIs that the agent did not hear about yet, by chat.
_UNREAD_CLI_ENDS: dict[str, list[dict[str, Any]]] = {}
_UNREAD_LOCK = threading.Lock()


def command_session_id(call: dict[str, Any]) -> int | None:
    """Return the session of the command that an ``exec_command`` call left running.

    Args:
        call: The call, as the chat stores it.

    Returns:
        The session id, or None for any other call. A folder copy's commands
        give a dict; the chat lists no row for them.
    """
    result = (call.get("payload") or {}).get("result")
    if call.get("tool") != EXEC_COMMAND_TOOL or not isinstance(result, str):
        return None
    started = RUNNING_COMMAND.search(result)
    return int(started[1]) if started is not None else None


def left_work_running(call: dict[str, Any]) -> bool:
    """Tell whether a stored tool call left work running after it returned, on any host.

    Args:
        call: The call, as the chat stores it.

    Returns:
        True for a CLI's background work and for a Skynet command with a session ID.
    """
    return runs_in_background(call) or command_session_id(call) is not None


def as_utc(value: datetime) -> datetime:
    """Read a stored time as UTC; SQLite returns it without a time zone.

    Args:
        value: A time read from the database.

    Returns:
        The same time with a UTC time zone.
    """
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def mark_changed(row: AgentConversationModel) -> None:
    """Move a chat's change time to now, so open tabs read it again; a read chat stays read.

    Args:
        row: The conversation.
    """
    now = datetime.now(UTC)
    if row.last_seen_at is not None and as_utc(row.last_seen_at) >= as_utc(row.updated_at):
        row.last_seen_at = cast(Any, now)
    row.updated_at = cast(Any, now)


def ended_payload(payload: dict[str, Any], end: dict[str, Any], tools: int) -> dict[str, Any]:
    """Add the end of background work to its call's payload, as ``onBackgroundEnd`` does in the panel.

    Args:
        payload: The call's payload.
        end: The payload keys that hold the end, with a subagent's report under ``backgroundReport``.
        tools: How many tool calls of the subagent the chat holds.

    Returns:
        The payload with the end. The report is the transcript's last text entry.
    """
    merged = {**payload, **end}
    report = merged.pop("backgroundReport", None)
    transcript = list(payload.get("transcript") or [])
    if report and not (transcript and transcript[-1]["kind"] == "text" and transcript[-1]["text"].strip() == report):
        at = end["backgroundEndedAt"]
        transcript.append({"kind": "text", "text": report, "at": at, "end": at, "tools": tools})
        merged["transcript"] = transcript
    return merged


def end_background_call(engine: Engine, conversation_id: str, call_id: str, end: dict[str, Any]) -> bool:
    """Store on a saved reply's tool call that its background work ended.

    A ``lost`` end is only a statement that nobody knows the result, so it
    never replaces a stored end, and a real end replaces it.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        call_id: The call that left the work running.
        end: The payload keys that hold the end.

    Returns:
        Whether a stored background call has this id.
    """
    end = make_storable(end)
    with Session(engine) as session:
        replies = session.execute(
            select(AgentMessageModel.id, AgentMessageModel.tool_calls)
            .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "assistant")
            .order_by(AgentMessageModel.id.desc())
        )
        found = next(
            (
                reply_id
                for reply_id, calls in replies
                if any(call.get("id") == call_id and left_work_running(call) for call in calls or [])
            ),
            None,
        )
        if found is None:
            return False
        # Locked like a turn's write, chat first, so the change time never falls behind a reply stored now.
        row = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        # Several ends of one reply come at the same time, so the row is locked before it is read again.
        reply = session.get(AgentMessageModel, found, with_for_update=True)
        if reply is None:
            return False
        calls = list(reply.tool_calls or [])
        tools = sum((call.get("payload") or {}).get("parentId") == call_id for call in calls)
        for index, call in enumerate(calls):
            payload = call.get("payload") or {}
            stored = payload.get("backgroundEnd")
            if (
                call.get("id") == call_id
                and stored in (None, "lost")
                and not (stored and end["backgroundEnd"] == "lost")
            ):
                calls[index] = {**call, "payload": ended_payload(payload, end, tools)}
                reply.tool_calls = cast(Any, calls)
                if row is not None:
                    mark_changed(row)
        session.commit()
    return True


def clear_crash_records(engine: Engine | None) -> None:
    """Remove each crash record that no stored call needs: its calls have an end, or their chat is gone.

    A record is read before the chats. Its backend was dead by then and stores no more replies, so a call
    that no chat has open now is never open later.

    Args:
        engine: The chat database, or None for a job store without one.
    """
    records = crash_records()
    if engine is None or not records:
        return
    try:
        with Session(engine) as session:
            replies = session.scalars(select(AgentMessageModel.tool_calls), execution_options={"yield_per": 100})
            # Every stored call counts, also one with a ``parentId`` inside another row, by the same test as the
            # chat's reader. An id that no row has needs nothing, so it keeps no record.
            still_open = {
                call.get("id")
                for calls in replies
                for call in calls or []
                if left_work_running(call) and not (call.get("payload") or {}).get("backgroundEnd")
            }
        for record, calls in records.items():
            if calls.isdisjoint(still_open):
                record.unlink(missing_ok=True)
    except Exception:
        # One bad row or file must not stop the start of the app.
        logger.warning("Could not clear the crash records; the next start tries again", exc_info=True)


def add_reply_notice(engine: Engine, conversation_id: str, notice: dict[str, Any]) -> bool:
    """Add a notice to a chat's last stored reply, for a CLI that ended while no turn ran.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        notice: The notice, as a reply stores it.

    Returns:
        Whether the chat has a reply.
    """
    with Session(engine) as session:
        # Locked like a turn's write, chat first.
        row = session.get(AgentConversationModel, conversation_id, with_for_update={"key_share": True})
        reply = session.scalars(
            select(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.role == "assistant")
            .order_by(AgentMessageModel.created_at.desc(), AgentMessageModel.id.desc())
            .limit(1)
            .with_for_update()
        ).first()
        if row is None or reply is None:
            return False
        meta = reply.router_metadata or {}
        reply.router_metadata = cast(Any, {**meta, "notices": [*(meta.get("notices") or []), make_storable(notice)]})
        mark_changed(row)
        session.commit()
    return True


def command_end_saver(
    engine: Engine, conversation_id: str, emit: Callable[[dict[str, Any]], None]
) -> Callable[[str, dict[str, Any]], bool]:
    """Bind the end of a chat's commands to its stored calls and to its running turn.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        emit: The turn's event emitter; after the turn nobody reads it.

    Returns:
        The ``SessionTable.save_end`` callback.
    """

    def save(call_id: str, end: dict[str, Any]) -> bool:
        """Send and store one end.

        Args:
            call_id: The call that started the command.
            end: The payload keys that hold the end.

        Returns:
            Whether the end is stored; the reply of a running turn is not stored yet.
        """
        saved = end_background_call(engine, conversation_id, call_id, end)
        # The event loop of an older turn can be closed; the stored end is enough then.
        with contextlib.suppress(RuntimeError):
            emit({"event": "background_end", "data": {"id": call_id, "outcome": end["backgroundEnd"], **end}})
        return saved

    return save


def command_tables(conversation_id: str) -> list[SessionTable]:
    """Return the tables that hold a chat's commands in this process.

    Args:
        conversation_id: The chat.

    Returns:
        The tables of its workspace and of its folder, when they exist.
    """
    return [
        runner
        for runner in (held_chat_runner(conversation_id), held_host_runner(conversation_id))
        if isinstance(runner, SessionTable)
    ]


def running_background_count(conversation_id: str) -> int:
    """Count the work of a chat that still runs after its tool call returned.

    Only the Mac app has a count: on the web several workers hold commands,
    and one worker does not know about the others.

    Args:
        conversation_id: The chat.

    Returns:
        The running commands, the running tasks of the chat's kept CLI, and the subagents that outlived their reply.
    """
    if not settings.local_mode:
        return 0
    commands = [session for table in command_tables(conversation_id) for session in table.held()]
    running = sum(session.left_running and not session.done for session in commands)
    return running + len(running_cli_calls(conversation_id)) + len(late_calls(conversation_id))


def save_command_ends(conversation_id: str) -> None:
    """Store the ends of commands that ended before their reply was stored.

    Args:
        conversation_id: The chat.
    """
    for table in command_tables(conversation_id):
        table.save_ends()


def note_cli_ends(conversation_id: str, ends: list[BackgroundEnded]) -> None:
    """Hold the ends that a CLI does not tell its own model, for the chat's next turn.

    Args:
        conversation_id: The chat.
        ends: The ended work.
    """
    notices = [
        {
            "command": end.title[:_NOTICE_COMMAND_CHARS],
            "status": end.outcome,
            "exit_code": end.exit_code,
            "reason": end.reason,
            "last_output": (end.report or end.output)[-_NOTICE_OUTPUT_CHARS:],
        }
        for end in ends
        if end.title
    ]
    if notices:
        with _UNREAD_LOCK:
            _UNREAD_CLI_ENDS.setdefault(conversation_id, []).extend(notices)


def _forget_cli_ends(conversation_id: str, notices: list[dict[str, Any]]) -> None:
    """Drop the ends that the agent has now. Ends that came later stay.

    Args:
        conversation_id: The chat.
        notices: The ends, as :data:`_UNREAD_CLI_ENDS` holds them.
    """
    told = {id(notice) for notice in notices}
    with _UNREAD_LOCK:
        left = [notice for notice in _UNREAD_CLI_ENDS.pop(conversation_id, []) if id(notice) not in told]
        if left:
            _UNREAD_CLI_ENDS[conversation_id] = left


def command_notices_block(conversation_id: str | None, told: list[Callable[[], None]] | None = None) -> str:
    """Take the commands that ended since the agent last looked and write them as one notice block.

    Each end reaches the agent once, on the chat's next turn; nothing starts a
    turn when a command ends.

    Args:
        conversation_id: The stored chat of the turn; None for a chat that is not stored.
        told: Gets what takes the ends. The caller calls it when the agent has the block. None takes them now.

    Returns:
        A ``<command_notices>`` block and a blank line, or an empty string when no command ended.
    """
    if conversation_id is None:
        return ""
    with _UNREAD_LOCK:
        notices = list(_UNREAD_CLI_ENDS.get(conversation_id, []))
        if told is None:
            _UNREAD_CLI_ENDS.pop(conversation_id, None)
        elif notices:
            told.append(partial(_forget_cli_ends, conversation_id, list(notices)))
    for table in command_tables(conversation_id):
        ended = table.take_ended() if told is None else table.untold_ends()
        if told is not None and ended:
            told.append(partial(table.mark_told, ended))
        for session in ended:
            if session.reason == STOPPED_BY_AGENT:
                continue
            end = session.end()
            notices.append(
                {
                    "session_id": session.id,
                    "command": session.cmd[:_NOTICE_COMMAND_CHARS],
                    "status": end["backgroundEnd"],
                    "exit_code": end.get("backgroundExitCode"),
                    "reason": end.get("backgroundReason"),
                    "last_output": session.last_output()[-_NOTICE_OUTPUT_CHARS:],
                }
            )
    if not notices:
        return ""
    lines = [json.dumps(notice, ensure_ascii=False).translate(_NOTICE_ESCAPES) for notice in notices]
    return "<command_notices>\n" + "\n".join(lines) + "\n</command_notices>\n\n"
