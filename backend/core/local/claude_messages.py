"""Read and word what Claude Code reports in its stream, as T3 Code does.

The rules and texts follow T3 Code (``ClaudeAdapter.ts`` and its Claude helper files),
MIT License, Copyright (c) 2026 T3 Tools Inc. This module only reads messages: it holds no
process and no session.
"""

from __future__ import annotations

import io
import re
from collections.abc import Collection
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PyPdfError

_DENIAL_CHARS = 400
_OVERLOADED = "Claude API is overloaded (529). Try again shortly."
_CONTEXT_FULL = "Claude stopped: the prompt exceeds the model's context window. Run /compact or start a new chat."
# The ``terminal_reason`` values of a result that did not do the work, also when the result says success.
_FAILED_REASONS = {
    "api_error": "Claude gave up after repeated API errors.",
    "malformed_tool_use_exhausted": "Claude gave up after repeated malformed tool calls.",
    "budget_exhausted": "Claude stopped: the turn's token budget was exhausted.",
    "structured_output_retry_exhausted": "Claude could not produce the requested structured output.",
    "tool_deferred_unavailable": "Claude could not resume a deferred tool call: the tool is no longer available.",
    "turn_setup_failed": "Claude could not start the turn.",
    "blocking_limit": _CONTEXT_FULL,
    "prompt_too_long": _CONTEXT_FULL,
    "rapid_refill_breaker": "Claude stopped: the context refilled too quickly after compaction.",
    "image_error": "Claude stopped: an image in the conversation could not be processed.",
    "model_error": "Claude stopped: the model returned an error.",
}
# For these the CLI's own text says more than the reason does.
_OWN_TEXT_FIRST = frozenset({"api_error", "model_error"})
_FAST_MODE_OFF = {
    "free": "it needs a paid Claude plan",
    "preference": "your organization turned it off",
    "extra_usage_disabled": "it needs usage credits, which are off for this account",
    "network_error": "Claude Code could not check whether it is available",
    "not_first_party": "this API provider does not offer it",
    "disabled_by_env": "CLAUDE_CODE_DISABLE_FAST_MODE is set",
    "model_not_allowed": "this model cannot use it",
}
_GOAL_ACTIVE = re.compile(r"^Goal active: ([\s\S]+?) \((?:not yet evaluated|\d+ turns?)\)")


def denial_text(record: dict[str, Any], titles: dict[str, str]) -> str:
    """Word a tool call that Claude Code refused by itself, with no question to the user.

    Args:
        record: The ``permission_denied`` message.
        titles: What each background task is called, by task id.

    Returns:
        The text, or an empty string when the message gives no reason.
    """
    reason = str(record.get("decision_reason") or "").strip() or str(record.get("message") or "").strip()
    if not reason:
        return ""
    agent = record.get("agent_id")
    title = titles.get(agent, "") if isinstance(agent, str) else ""
    where = f' in subagent "{title}"' if title else " in a subagent" if agent else ""
    return f"Claude Code blocked {record.get('tool_name') or 'a tool'}{where}: {reason[:_DENIAL_CHARS]}"


def failed_quietly(record: dict[str, Any]) -> bool:
    """Tell whether a result that says success did not do the work.

    Args:
        record: The ``result`` message.

    Returns:
        Whether its ``terminal_reason`` names a failure.
    """
    return record.get("terminal_reason") in _FAILED_REASONS


def error_text(record: dict[str, Any], limited: bool) -> str:
    """Word a failed result.

    Args:
        record: The ``result`` message.
        limited: Whether a usage limit refused the call; the CLI's own text then stays.

    Returns:
        The text, or an empty string when the result holds nothing for the user.
    """
    if record.get("api_error_status") == 529:
        return _OVERLOADED
    terminal = record.get("terminal_reason")
    reason = _FAILED_REASONS.get(terminal, "") if isinstance(terminal, str) and not limited else ""
    if reason and terminal not in _OWN_TEXT_FIRST:
        return reason
    errors = record.get("errors")
    listed = [
        str(error)
        for error in (errors if isinstance(errors, list) else [])
        # The CLI's own debug lines mean nothing to the user.
        if error and not str(error).startswith("[ede_diagnostic]")
    ]
    return str(record.get("result") or (listed[0] if listed else reason))


def fast_mode_text(record: dict[str, Any], usage: dict[str, Any]) -> str:
    """Say why a turn that asked for fast mode ran at standard speed.

    Args:
        record: The turn's ``result`` message.
        usage: The usage of the turn's last API call.

    Returns:
        The text, or an empty string when the turn was fast, had no reply or does not tell.
    """
    if "speed" not in usage or usage["speed"] == "fast":
        return ""
    state, reason = record.get("fast_mode_state"), record.get("fast_mode_disabled_reason")
    turned_off = state == "off" and reason != "pending"
    cause = ""
    if state == "cooldown":
        cause = "Fast mode is cooling down after a rate limit."
    elif turned_off and isinstance(reason, str) and reason in _FAST_MODE_OFF:
        cause = f"Fast mode is off: {_FAST_MODE_OFF[reason]}."
    if usage["speed"] is None and not cause and not turned_off:
        return ""
    return f"{cause or 'Fast mode was not applied.'} Claude is answering at standard speed."


def goal_change(record: dict[str, Any]) -> str | None:
    """Read a change of the session's ``/goal`` from one message.

    Args:
        record: One stream-json message.

    Returns:
        The active goal, an empty string when no goal is active, or ``None`` when the message says nothing.
    """
    kind = record.get("type")
    if kind == "active_goal":
        value = record.get("value")
        condition = value.get("condition") if isinstance(value, dict) else None
        # An empty value does not say whether the goal was met or cleared; the messages below do.
        return condition if isinstance(condition, str) and condition else None
    if kind == "system" and record.get("subtype") == "informational":
        cleared = str(record.get("content") or "").startswith("Goal cleared after an unrecoverable error (")
        return "" if cleared else None
    message = record.get("message")
    if kind != "assistant" or record.get("parent_tool_use_id") or not isinstance(message, dict):
        return None
    if message.get("model") != "<synthetic>":
        return None
    content = message.get("content")
    text = "".join(
        str(block.get("text") or "")
        for block in (content if isinstance(content, list) else [])
        if isinstance(block, dict) and block.get("type") == "text"
    ).strip()
    if text.startswith("Goal set: "):
        return text.removeprefix("Goal set: ").strip()
    if text.startswith(("Goal cleared: ", "No goal set")):
        return ""
    active = _GOAL_ACTIVE.match(text)
    return active.group(1) if active else None


def mcp_problems(answer: Any, own: str) -> tuple[dict[str, str], bool]:
    """Find the user's MCP servers that Claude Code could not use.

    Args:
        answer: The body of the ``mcp_status`` answer.
        own: The name of Skynet's own server, which this leaves out.

    Returns:
        A text by server name, and whether a server still connects.
    """
    servers = answer.get("mcpServers") if isinstance(answer, dict) else None
    problems: dict[str, str] = {}
    pending = False
    for server in servers if isinstance(servers, list) else []:
        # The account's claude.ai connectors are not set up on this computer, so they are not reported.
        if not isinstance(server, dict) or server.get("scope") == "claudeai" or server.get("name") == own:
            continue
        name, status = str(server.get("name") or ""), server.get("status")
        pending = pending or status == "pending"
        if status == "failed":
            detail = str(server.get("error") or "").strip()[:_DENIAL_CHARS]
            problems[name] = f'MCP server "{name}" did not connect{": " + detail if detail else "."}'
        elif status == "needs-auth":
            problems[name] = f'MCP server "{name}" needs you to sign in. Its tools are not available.'
    return problems, pending


def schedule_change(name: str, detail: Any) -> tuple[str, float | None, bool] | None:
    """Read what a finished tool call changed in the prompts that Claude Code scheduled for itself.

    Args:
        name: The tool.
        detail: The call's ``tool_use_result``.

    Returns:
        The schedule's id, its one fire time in seconds since the epoch (``None`` when it repeats or the
        time is not known) and whether it is now set; ``None`` when the call changed no schedule.
    """
    if not isinstance(detail, dict):
        return None
    if name == "ScheduleWakeup":
        at = detail.get("scheduledFor")
        if isinstance(at, int | float) and at > 0:
            return "wakeup", at / 1000, True
        return "wakeup", None, False
    if name not in ("CronCreate", "CronDelete") or not isinstance(detail.get("id"), str):
        return None
    at = None if detail.get("recurring") else detail.get("nextFireAt")
    return f"cron:{detail['id']}", at / 1000 if isinstance(at, int | float) else None, name == "CronCreate"


def written_by_others(rows: list[dict[str, Any]], known: Collection[str]) -> list[dict[str, Any]] | None:
    """Find the messages that another process added to a session after this one's last message.

    Args:
        rows: The last rows of the session's transcript, oldest first.
        known: The ids of the messages that this chat sent or read.

    Returns:
        The other messages, or ``None`` when the rows hold no known message.
    """
    unseen: list[dict[str, Any]] | None = None
    for row in rows:
        message = row.get("message")
        if row.get("type") not in ("user", "assistant") or not isinstance(message, dict) or not message.get("content"):
            continue
        if row.get("uuid") in known:
            unseen = []
            continue
        origin = row.get("origin")
        if (
            unseen is None
            or not isinstance(row.get("uuid"), str)
            or row.get("isSidechain")
            or row.get("isMeta")
            or row.get("isCompactSummary")
            or (isinstance(origin, dict) and origin.get("kind") == "task-notification")
        ):
            continue
        unseen.append(row)
    return unseen


def pdf_pages(data: bytes) -> int:
    """Count the pages of a PDF.

    Args:
        data: The file.

    Returns:
        The count, or 0 when the file cannot be read.
    """
    try:
        return len(PdfReader(io.BytesIO(data)).pages)
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        return 0
