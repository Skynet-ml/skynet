"""Rebuild from the database the chat history that the web client sends with a user's turn.

A scheduled turn and a follow-up turn have no client, and a client can ask for the stored history. This
is the server's side of ``chatWindow`` in ``frontend/src/features/agent-panel/lib/compaction.ts``; keep
the two the same, so these turns read the chat as the next user turn of the web app does.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from ...service_gateway.agents.code_mode import CODE_ROW_KIND
from ...service_gateway.agents.late_helpers import open_late_calls
from ...storage.models import AgentMessageModel
from .late_subagents import with_lost_ends

# No chat view or fork uses these training columns; the tool hashes alone can be several KB for each reply.
# ``raiseload`` makes a later use fail instead of sending one query for each row.
WITHOUT_TRAINING = (
    defer(AgentMessageModel.wizard_state_before, raiseload=True),
    defer(AgentMessageModel.wizard_state_after, raiseload=True),
    defer(AgentMessageModel.tool_schema_hashes, raiseload=True),
)


# The words of ``CUT_OFF`` and ``cutOffScript`` in ``compaction.ts``.
_CUT_OFF = "This call was cut off before it ended. It may have taken effect: check first."
_CUT_OFF_SCRIPT = (
    "This script{owner} was cut off before it ended. It can have made more calls than the ones listed before it. "
    "Check what it changed before you repeat a change."
)


def _result_text(result: Any) -> str:
    """Write a result as the browser's ``JSON.stringify`` does.

    Args:
        result: The stored result.

    Returns:
        The JSON text.
    """
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _cut_scripts_last(calls: list[dict[str, Any]], cut: set[int]) -> list[tuple[int, dict[str, Any]]]:
    """Put each cut-off script directly after the last call that ran inside it.

    Args:
        calls: The reply's calls. A call comes after its parent.
        cut: The places of the cut-off scripts.

    Returns:
        Each call with its old place, in the new order.
    """
    places = {call.get("id"): place for place, call in enumerate(calls)}
    last = list(range(len(calls)))
    for place in range(len(calls) - 1, -1, -1):
        parent = places.get((calls[place].get("payload") or {}).get("parentId"))
        if parent is not None:
            last[parent] = max(last[parent], last[place])
    return sorted(enumerate(calls), key=lambda item: (last[item[0]] if item[0] in cut else item[0], -item[0]))


def _tool_calls(row: AgentMessageModel, live: Iterable[str]) -> list[dict[str, Any]]:
    """Return a stored reply's finished tool calls with their results.

    The model saw only a script's output, so the calls of a script that has one are left out.

    Args:
        row: The stored message.
        live: The late subagent calls of this process, read before the row.

    Returns:
        ``{tool, status, result}`` for each call, oldest first.
    """
    calls = with_lost_ends(row.tool_calls, row.router_metadata, live) or []
    scripts = {place for place, call in enumerate(calls) if (call.get("payload") or {}).get("kind") == CODE_ROW_KIND}
    cut = {place for place in scripts if calls[place]["payload"].get("result") in (None, "")}
    told = {calls[place].get("id") for place in scripts - cut}
    found = []
    for place, call in _cut_scripts_last(calls, cut):
        payload = call.get("payload") or {}
        if call.get("tool") == "submit" or call.get("status") == "running" or payload.get("parentId") in told:
            continue
        failed = call.get("status") == "error"
        entry = {"tool": call.get("tool", ""), "status": "error" if failed else "done"}
        if place in cut:
            owner = " of a subagent" if payload.get("parentId") else ""
            entry |= {"status": "done", "result": _result_text(_CUT_OFF_SCRIPT.format(owner=owner))}
        elif "result" in payload:
            entry["result"] = _result_text(payload["result"])
        elif failed or payload.get("stopped") is True:
            entry |= {"status": "error", "result": _result_text(_CUT_OFF)}
        found.append(entry)
    return found


def _summary(meta: dict[str, Any]) -> str | None:
    """Return the summary of a message's compaction, as ``parseCompaction`` in ``compaction.ts`` reads it.

    Args:
        meta: The message's metadata.

    Returns:
        The summary, or ``None`` when the message has no compaction with one.
    """
    entry = meta.get("compaction")
    summary = entry.get("summary") if isinstance(entry, dict) else None
    return (summary.strip() or None) if isinstance(summary, str) else None


def stored_window(session: Session, conversation_id: str) -> tuple[list[dict[str, Any]], str | None]:
    """Read the turns after the chat's latest compaction, and its summary.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        The turns in the shape of the request's ``chat_history``, and the
        summary of what came before them, if any.
    """
    live = open_late_calls(conversation_id)
    rows = list(
        session.scalars(
            select(AgentMessageModel)
            .options(*WITHOUT_TRAINING)
            .where(AgentMessageModel.conversation_id == conversation_id)
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
        )
    )
    metas = [row.router_metadata or {} for row in rows]
    start = max((index for index, meta in enumerate(metas) if _summary(meta)), default=0)
    turns = []
    for row, meta in zip(rows[start:], metas[start:], strict=True):
        media = (meta.get("media") or []) if row.role == "user" else []
        calls = _tool_calls(row, live) if row.role == "assistant" else []
        # A reply that a stop cut off before its text still says what its tools did.
        if not row.content.strip() and not media and not calls:
            continue
        turn: dict[str, Any] = {"role": row.role, "content": row.content, "id": row.id}
        if row.role == "assistant":
            turn["tool_calls"] = calls
        if row.role == "user" and meta.get("model_parts"):
            turn["model_parts"] = meta["model_parts"]
        if media:
            turn["media"] = [{"name": item["name"], "kind": item["kind"]} for item in media]
        turns.append(turn)
    return turns, _summary(metas[start]) if metas else None


def misses_scheduled_turn(session: Session, conversation_id: str, seen: int) -> bool:
    """Tell whether the chat's latest scheduled turn is newer than what a client showed.

    Message ids only grow, so one id says what the client saw. The part of the chat that its
    history sends does not matter.

    Args:
        session: The open session.
        conversation_id: The chat.
        seen: The newest saved message id that the client showed, or 0.

    Returns:
        True when the scheduled prompt or its stored reply is newer than ``seen``.
    """
    in_chat = AgentMessageModel.conversation_id == conversation_id
    prompt = session.scalar(
        select(func.max(AgentMessageModel.id)).where(
            in_chat, AgentMessageModel.router_metadata["scheduled"].as_string().is_not(None)
        )
    )
    if prompt is None:
        return False
    rows = session.execute(
        select(
            AgentMessageModel.id, AgentMessageModel.role, AgentMessageModel.content, AgentMessageModel.router_metadata
        )
        .where(in_chat, AgentMessageModel.id >= prompt)
        .order_by(AgentMessageModel.id)
    ).all()
    for row in rows:
        if row.role == "user" and row.id != prompt and not (row.router_metadata or {}).get("steer"):
            return False
        # A client gets no id for an empty reply. A steer may still show without its id.
        if row.id > seen and row.content.strip() and (row.role == "assistant" or row.id == prompt):
            return True
    return False


def misses_newest_turn(session: Session, conversation_id: str, known: set[int | None]) -> bool:
    """Tell whether a turn was stored after a scheduled turn read its history.

    Args:
        session: The open session.
        conversation_id: The chat.
        known: The message ids that the history names.

    Returns:
        True when the newest turn that the window sends is not in the history.
    """
    turns, _ = stored_window(session, conversation_id)
    return bool(turns) and turns[-1]["id"] not in known
