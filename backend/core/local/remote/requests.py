"""Write the approval cards and questions of a turn in the form that a phone shows and hashes (SKY-1706).

Each text is made one time and kept, because the hash of an answer covers its exact characters. A part of a card that
has no field of its own goes into ``detail``, so the person never approves something that the phone did not show.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from ...remote_control.pairing import RemoteControlError
from ...remote_control.protocol import APPROVAL, QUESTIONS, TASK_ID, _check, approval_to_show
from ...service_gateway.agents.attachment_sandbox import EXEC_COMMAND_TOOL

logger = logging.getLogger(__name__)

_KINDS = ("command", "file_change", "file_read", "mcp_tool", "other")
_CHOICES = ("accept", "accept_for_session", "decline", "cancel")
_NAME_CHARS = 256
_SHOWN_CHARS = 4096
_MAX_QUESTIONS_CHARS = 200_000
# The fields of a card that have their own place, or that only tell the window which buttons to draw.
_PLACED = frozenset(
    {
        "id",
        "tool",
        "kind",
        "title",
        "detail",
        "arguments",
        "reason",
        "options",
        "session_scope",
        "session_warning",
        "chat_rule",
        "native",
        "comment",
        "parent_id",
        "subagent",
    }
)


def _text(value: object) -> str:
    """Return a value as text that UTF-8 can hold.

    Args:
        value: Text, or a value for JSON.

    Returns:
        The text; empty for nothing.
    """
    if value is None or value == {} or value == []:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return text.encode("utf-8", "replace").decode()


def approval_of(turn_id: str, folder: tuple[str, str], card: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build the full request from a ``pending_approval`` event.

    Args:
        turn_id: The turn that asks.
        folder: The id and the name of the approved folder of the chat.
        card: The data of the event.

    Returns:
        A value of ``APPROVAL``, whose texts can be longer than a phone shows, or ``None`` for a card that no phone
        can name.
    """
    kind = card.get("kind")
    if kind not in _KINDS:
        kind = "command" if card.get("tool") == EXEC_COMMAND_TOOL else "other"
    more = {name: value for name, value in card.items() if name not in _PLACED and value not in (None, {}, [])}
    detail = "\n".join(part for part in (_text(card.get("detail")), _text(more)) if part)
    if card.get("native"):
        choices = [choice for choice in card.get("options") or _CHOICES if choice in _CHOICES]
    else:
        choices = ["accept", *(["accept_for_session"] if card.get("chat_rule") else []), "decline"]
    tool, warning = _text(card.get("tool")), _text(card.get("session_warning"))
    approval = {
        "turn_id": turn_id,
        "call_id": str(card.get("id")),
        "kind": kind,
        "tool": tool[:_NAME_CHARS],
        "title": _text(card.get("title")),
        "detail": detail,
        "reason": _text(card.get("reason")),
        "arguments": _text(card.get("arguments")),
        "folder_id": folder[0],
        "folder_name": folder[1][:_NAME_CHARS],
        "choices": choices,
        "session_warning": warning[:_SHOWN_CHARS],
        "complete": len(tool) <= _NAME_CHARS and len(warning) <= _SHOWN_CHARS,
        **_subagent(card),
    }
    return approval if _fits(approval_to_show(approval), APPROVAL) else None


def questions_of(turn_id: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    """Build the questions from a ``user_input_request`` event.

    Args:
        turn_id: The turn that asks.
        data: The data of the event.

    Returns:
        A value of ``QUESTIONS``, or ``None`` when a phone cannot show all of it. Then only the desk can answer.
    """
    questions = {
        "turn_id": turn_id,
        "call_id": str(data.get("request_id")),
        "questions": [
            {
                "question_id": _text(question.get("id")),
                "question": _text(question.get("question")),
                "header": _text(question.get("header")),
                "options": [
                    {"label": _text(option.get("label")), "description": _text(option.get("description"))}
                    for option in question.get("options") or []
                ],
                **{name: question.get(name) is True for name in ("multi_select", "optional", "skippable", "confirm")},
                "link": _text(question.get("link")),
            }
            for question in data.get("questions") or []
        ],
        **_subagent(data),
    }
    if len(json.dumps(questions, ensure_ascii=False)) > _MAX_QUESTIONS_CHARS:
        logger.warning("A question is too large for a phone, so only the desk can answer it")
        return None
    return questions if _fits(questions, QUESTIONS) else None


def _subagent(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the subagent that a request names.

    Args:
        data: The data of the event.

    Returns:
        The field ``subagent``, or nothing. A subagent whose id the contract does not allow has no name on the card,
        because the name must not keep the request from the phone.
    """
    subagent = data.get("subagent")
    if not isinstance(subagent, dict) or not re.fullmatch(TASK_ID["pattern"], str(subagent.get("id") or "")):
        return {}
    return {"subagent": {"id": str(subagent["id"]), "name": _text(subagent.get("name"))[:_NAME_CHARS]}}


def _fits(value: Mapping[str, Any], schema: dict[str, Any]) -> bool:
    """Tell whether the contract allows a value.

    Args:
        value: The value.
        schema: Its schema.

    Returns:
        False for a request that stays at the desk.
    """
    try:
        _check(value, schema)
    except RemoteControlError:
        logger.warning("A request does not fit on a phone, so only the desk can answer it")
        return False
    return True
