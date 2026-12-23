"""Rebuild from the database the chat history that the web client sends with a user's turn.

A scheduled turn has no client. This is the server's side of ``chatWindow`` in
``frontend/src/features/agent-panel/lib/compaction.ts``; keep the two the same,
so a scheduled turn reads the chat as the next user turn does.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...constants import WAKE_MARK
from ...storage.models import AgentMessageModel


def _tool_calls(row: AgentMessageModel) -> list[dict[str, Any]]:
    """Return a stored reply's finished tool calls with their results.

    Args:
        row: The stored message.

    Returns:
        ``{tool, status, result}`` for each call, oldest first.
    """
    calls = []
    for call in row.tool_calls or []:
        if call.get("tool") == "submit" or call.get("status") == "running":
            continue
        entry = {"tool": call.get("tool", ""), "status": "error" if call.get("status") == "error" else "done"}
        payload = call.get("payload") or {}
        if "result" in payload:
            entry["result"] = json.dumps(payload["result"], ensure_ascii=False)
        calls.append(entry)
    return calls


def stored_window(session: Session, conversation_id: str) -> tuple[list[dict[str, Any]], str | None]:
    """Read the turns after the chat's latest compaction, and its summary.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        The turns in the shape of the request's ``chat_history``, and the
        summary of what came before them, if any.
    """
    rows = list(
        session.scalars(
            select(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == conversation_id, AgentMessageModel.content != WAKE_MARK)
            .order_by(AgentMessageModel.created_at, AgentMessageModel.id)
        )
    )
    metas = [row.router_metadata or {} for row in rows]
    start = max((index for index, meta in enumerate(metas) if meta.get("compaction")), default=0)
    turns = []
    for row, meta in zip(rows[start:], metas[start:], strict=True):
        media = (meta.get("media") or []) if row.role == "user" else []
        if not row.content.strip() and not media:
            continue
        turn: dict[str, Any] = {"role": row.role, "content": row.content, "id": row.id}
        if row.role == "assistant":
            turn["tool_calls"] = _tool_calls(row)
        if media:
            turn["media"] = [{"name": item["name"], "kind": item["kind"]} for item in media]
        turns.append(turn)
    summary = (metas[start].get("compaction") or {}).get("summary") if metas else None
    return turns, summary


def misses_scheduled_turn(session: Session, conversation_id: str, known: set[int | None]) -> bool:
    """Tell whether a history lacks the chat's latest scheduled turn, which a client may not show yet.

    Args:
        session: The open session.
        conversation_id: The chat.
        known: The message ids that the history names.

    Returns:
        True when the scheduled prompt or its stored reply is not in the history and no later summary covers it.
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
    if any((row.router_metadata or {}).get("compaction") for row in rows[1:]):
        return False
    for row in rows:
        if row.role == "user" and row.id != prompt and not (row.router_metadata or {}).get("steer"):
            return False
        # The window sends no empty turn, so its id cannot be known. A steer may still show without its id.
        if row.id not in known and row.content.strip() and (row.role == "assistant" or row.id == prompt):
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
