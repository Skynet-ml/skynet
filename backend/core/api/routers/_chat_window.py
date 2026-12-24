"""Rebuild the window of a stored chat that a turn sends to the model (SKY-1409).

The app keeps this window in the browser. A turn that the server starts by
itself has no browser, so it reads the same window from the stored rows.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...constants import WAKE_MARK
from ...storage.models import AgentMessageModel


def _tool_calls(row: AgentMessageModel) -> list[dict[str, Any]]:
    """Return a reply's ended tool calls as the app sends them.

    Args:
        row: The reply.

    Returns:
        The calls.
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
    """Read the turns since the chat's last compaction, and that compaction's summary.

    Args:
        session: The open session.
        conversation_id: The chat.

    Returns:
        ``(turns, summary)``, in the shape of the turn request.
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
