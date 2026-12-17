"""The Claude Code chat provider, ported from T3 Code's Claude adapter.

T3 drives ``claude`` through the Agent SDK's ``query()``. Skynet has no SDK,
so this module speaks the SDK's own wire protocol to the CLI: the same argv
(``--input-format stream-json --permission-prompt-tool stdio`` and the
rest), the same ``control_request``/``control_response`` messages, and the
same mode and approval mapping as T3's ``ClaudeAdapter.ts``. The CLI keeps
its native tools and permission rules; Skynet's MCP server is added next to
the user's own servers and pre-approved, as T3 does for its ``t3-code``
server.
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import contextlib
import difflib
import json
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    ChatMode,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    Notice,
    PlanStep,
    PlanUpdated,
    PromptSuggestions,
    ProposedPlan,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    SubagentOutcome,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    UsageLimitsUpdated,
    UsageUpdated,
    UserInputRequested,
    mcp_name,
    usage_window,
)
from core.local.claude_code import claude_env, find_claude
from core.local.cli_catalog import CLI_LABELS, CLI_MODELS

PROVIDER_ID = "claude-code"

# T3 permissionModeForClaudeRuntimePolicy, for the four runtime modes.
PERMISSION_MODES: dict[ChatMode, str] = {
    ChatMode.SUPERVISED: "default",
    ChatMode.AUTO_ACCEPT_EDITS: "acceptEdits",
    ChatMode.AUTO: "auto",
    ChatMode.FULL_ACCESS: "bypassPermissions",
}

# T3 CLAUDE_T3_MCP_TOOL_TIMEOUT_MS: an approval can wait far past Claude's 60 s default.
_MCP_TOOL_TIMEOUT_MS = 65 * 60 * 1000
# A tool result line can be megabytes; asyncio's 64 KiB default would break the stream.
_LINE_LIMIT = 64 * 1024 * 1024
_STDERR_TAIL_LINES = 20
_TERM_GRACE_SECONDS = 2.0
# T3 ClaudeAdapter.stopSubagent waits this long for the task's native outcome.
_SUBAGENT_STOP_SECONDS = 2.0
# T3 claudeTaskOutcome: a ``task_notification`` status as the subagent's outcome.
_TASK_OUTCOMES: dict[str, SubagentOutcome] = {"completed": "completed", "stopped": "cancelled", "failed": "failed"}
# The CLI sends prompt_suggestion after the result; a CLI that never sends one must not hold the turn.
_SUGGESTION_WAIT_SECONDS = 10.0
# T3 ClaudeTaskOutputTail: poll interval, find attempts and the first-read cap.
_TAIL_POLL_SECONDS = 0.25
_TAIL_FIND_ATTEMPTS = 40
_TAIL_MAX_BYTES = 256 * 1024
# T3 sends PDFs as document blocks only up to the API's request size.
_PDF_MAX_BYTES = 20 * 1024 * 1024
_IMAGE_TYPES = frozenset({"image/gif", "image/jpeg", "image/png", "image/webp"})
# T3 CLAUDE_USAGE_LIMIT_MAX_WAIT_MS: a reset further out is not a wait worth showing.
_USAGE_LIMIT_MAX_WAIT_SECONDS = 30 * 24 * 60 * 60
_USAGE_LIMIT_WINDOWS = {
    "five_hour": "5-hour",
    "seven_day": "7-day",
    "seven_day_opus": "7-day Opus",
    "seven_day_sonnet": "7-day Sonnet",
    "seven_day_overage_included": "7-day model",
    "overage": "overage",
}
_WEEK_MINS = 7 * 24 * 60
# T3's ``WINDOWS``: the rate-limit types that are account rows, with their kind, label and length.
_ACCOUNT_WINDOWS: dict[str, tuple[Literal["session", "weekly"], str, int]] = {
    "five_hour": ("session", "Session", 5 * 60),
    "seven_day": ("weekly", "Weekly", _WEEK_MINS),
}
_OVERAGE_INCLUDED = "seven_day_overage_included"
_INTERRUPT_MARKERS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
_CANCELLED = "User cancelled tool execution."
_PLAN_CAPTURED = (
    "The client captured your proposed plan. Stop here and wait for the user's feedback or implementation "
    "request in a later turn."
)
# CSI, OSC and lone escapes from the CLI's prompt renderer (T3 strips them with stripVTControlCharacters).
_VT_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")

# T3 CLAUDE_KNOWN_TOOL_CLASSIFICATIONS, request kinds only; other tools are "command".
_TOOL_KINDS: dict[str, ApprovalKind] = {
    "edit": "file_change",
    "multiedit": "file_change",
    "notebookedit": "file_change",
    "write": "file_change",
    "glob": "file_read",
    "grep": "file_read",
    "ls": "file_read",
    "read": "file_read",
}
# T3's canonical item types for the tool rows, on top of the request kinds.
_ITEM_KINDS: dict[str, ToolKind] = {
    **_TOOL_KINDS,
    "bash": "command",
    "powershell": "command",
    "webfetch": "web_search",
    "websearch": "web_search",
    "agent": "subagent",
    "task": "subagent",
}
_EDIT_TOOLS = frozenset({"edit", "multiedit", "notebookedit"})


def _normalized_tool_name(name: str) -> str:
    """Normalize a tool name as T3's ``normalizedClaudeToolName`` does.

    Args:
        name: The CLI's tool name.

    Returns:
        The lower-case name without spaces, dashes or underscores.
    """
    return re.sub(r"[\s_-]", "", name.lower())


def approval_kind(tool_name: str) -> ApprovalKind:
    """Classify a tool for an approval request (T3 ``providerRequestKindFromClaudeTool``).

    Args:
        tool_name: The CLI's tool name.

    Returns:
        The approval kind. MCP tools are ``mcp_tool``.
    """
    if tool_name.startswith("mcp__"):
        return "mcp_tool"
    return _TOOL_KINDS.get(_normalized_tool_name(tool_name), "command")


def tool_kind(tool_name: str) -> ToolKind:
    """Classify a tool call for its row (T3 ``classifyClaudeToolItem``).

    Args:
        tool_name: The CLI's tool name.

    Returns:
        The tool kind; unknown tools are ``other``.
    """
    if tool_name.startswith("mcp__"):
        return "mcp_tool"
    return _ITEM_KINDS.get(_normalized_tool_name(tool_name), "other")


def summarize_tool(tool_name: str, tool_input: Any) -> str:
    """Return a one-line label for a tool call (T3 ``summarizeClaudeToolRequest``).

    Args:
        tool_name: The CLI's tool name.
        tool_input: The tool's input.

    Returns:
        ``<tool>: <command, path or JSON input>``, at most about 400 characters of detail.
    """
    if isinstance(tool_input, dict):
        for keys in (("command", "cmd", "script"), ("file_path", "path", "filename", "fileName")):
            for key in keys:
                value = tool_input.get(key)
                if isinstance(value, str) and value.strip():
                    return f"{tool_name}: {value[:400]}"
    serialized = json.dumps(tool_input, ensure_ascii=False, default=str)
    return f"{tool_name}: {serialized}" if len(serialized) <= 400 else f"{tool_name}: {serialized[:397]}..."


def _strip_vt(text: Any) -> str:
    """Remove terminal escapes from a CLI string.

    Args:
        text: A CLI field, possibly not a string.

    Returns:
        The cleaned, trimmed text, or ``""``.
    """
    return _VT_CONTROL.sub("", text).strip() if isinstance(text, str) else ""


def _session_permission_updates(tool_name: str, suggestions: Any) -> list[dict[str, Any]]:
    """Turn the CLI's suggestions into session-scoped rules (T3 ``toSessionPermissionUpdates``).

    Args:
        tool_name: The CLI's tool name.
        suggestions: The request's ``permission_suggestions``.

    Returns:
        The suggestions with ``destination: session``, else one allow rule for the tool.
    """
    updates = [{**item, "destination": "session"} for item in suggestions or [] if isinstance(item, dict)]
    if updates:
        return updates
    return [{"type": "addRules", "rules": [{"toolName": tool_name}], "behavior": "allow", "destination": "session"}]


def permission_result(
    decision: ApprovalDecision, tool_name: str, tool_input: Any, tool_use_id: str | None, suggestions: Any
) -> dict[str, Any]:
    """Map an approval decision to the CLI's permission result (T3 ``permissionResultFromDecision``).

    Args:
        decision: The user's answer.
        tool_name: The CLI's tool name.
        tool_input: The tool's input, sent back unchanged on allow.
        tool_use_id: The request's ``tool_use_id``.
        suggestions: The request's ``permission_suggestions``.

    Returns:
        The ``response`` body of the ``control_response``.
    """
    tool_use = {} if tool_use_id is None else {"toolUseID": tool_use_id}
    if decision in (ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_FOR_SESSION):
        for_session = decision is ApprovalDecision.ACCEPT_FOR_SESSION
        return {
            "behavior": "allow",
            "updatedInput": tool_input,
            **tool_use,
            "decisionClassification": "user_permanent" if for_session else "user_temporary",
            **({"updatedPermissions": _session_permission_updates(tool_name, suggestions)} if for_session else {}),
        }
    cancel = decision is ApprovalDecision.CANCEL
    return {
        "behavior": "deny",
        "message": _CANCELLED if cancel else "User declined tool execution.",
        **tool_use,
        "decisionClassification": "user_reject",
        **({"interrupt": True} if cancel else {}),
    }


def _is_bypass_removal_check(tool_name: str, permission_mode: str, request: dict[str, Any], reason: str) -> bool:
    """Tell whether a Full access Bash ask is Claude's own removal safety check (T3 canUseTool).

    Args:
        tool_name: The CLI's tool name.
        permission_mode: The session's permission mode.
        request: The ``can_use_tool`` request.
        reason: The cleaned ``decision_reason``.

    Returns:
        Whether to deny the call with T3's safety message instead of asking the user.
    """
    return (
        tool_name == "Bash"
        and permission_mode == "bypassPermissions"
        and not request.get("matched_ask_rule")
        and bool(
            re.match(r"^Dangerous rm(?:dir)?\b", reason, re.IGNORECASE)
            or re.search(r"\bdangerous removal\b", reason, re.IGNORECASE)
            or reason
            in (
                "This shell -c script runs rm and could not be checked",
                "A permission rule denies a command in this shell -c script",
            )
        )
    )


def _tool_result_text(content: Any) -> str:
    """Flatten a ``tool_result`` block's content to text.

    Args:
        content: A string or a list of content blocks.

    Returns:
        The text parts, joined by newlines.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text", "")) for block in content if isinstance(block, dict) and block.get("type") == "text"
        )
    return "" if content is None else json.dumps(content, default=str)


def user_input_questions(tool_input: Any) -> tuple[InputQuestion, ...]:
    """Read ``AskUserQuestion``'s questions (T3 ``claudeUserInputQuestions``).

    Args:
        tool_input: The tool's input.

    Returns:
        The questions with a non-empty text; each question's id is its text.
    """
    raw = tool_input.get("questions") if isinstance(tool_input, dict) else None
    questions: list[InputQuestion] = []
    for index, item in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        text = item["question"].strip() if isinstance(item.get("question"), str) else ""
        if not text:
            continue
        header = item.get("header")
        options: list[InputOption] = []
        for option in item.get("options") if isinstance(item.get("options"), list) else []:
            if not isinstance(option, dict) or not isinstance(option.get("label"), str):
                continue
            label = option["label"].strip()
            if not label:
                continue
            description = option["description"].strip() if isinstance(option.get("description"), str) else ""
            options.append(InputOption(label=label, description=description or label))
        questions.append(
            InputQuestion(
                id=text,
                question=text,
                header=header.strip() if isinstance(header, str) and header.strip() else f"Question {index + 1}",
                options=tuple(options),
                multi_select=item.get("multiSelect") is True,
            )
        )
    return tuple(questions)


def todo_plan(tool_input: Any) -> PlanUpdated | None:
    """Read a ``TodoWrite`` call's to-do list (T3 ``claudeTodoPlan``).

    Args:
        tool_input: The tool's input.

    Returns:
        The whole list, or ``None`` when it has no ``todos`` array.
    """
    todos = tool_input.get("todos") if isinstance(tool_input, dict) else None
    if not isinstance(todos, list):
        return None
    steps: list[PlanStep] = []
    for todo in todos:
        if not isinstance(todo, dict) or not isinstance(todo.get("content"), str) or not todo["content"].strip():
            continue
        status = todo.get("status")
        steps.append(
            PlanStep(
                step=todo["content"].strip(),
                status="completed"
                if status == "completed"
                else "in_progress"
                if status == "in_progress"
                else "pending",
            )
        )
    return PlanUpdated(steps=tuple(steps))


def offerable_suggestion(suggestion: Any, prompt: str, attachments: bool) -> str | None:
    """Filter a prompt suggestion as T3's ``offerablePromptSuggestion`` does.

    Args:
        suggestion: The CLI's ``suggestion`` field.
        prompt: The turn's prompt.
        attachments: Whether the turn had attachments.

    Returns:
        The trimmed suggestion, or ``None`` when it is not worth offering.
    """
    text = suggestion.strip() if isinstance(suggestion, str) else ""
    if (
        not any(char.isalnum() for char in text)
        or text.startswith("Delegated task")
        or re.match(r"^Update on pull request #\d+(?: \(|[,:])", text, re.IGNORECASE)
        or (attachments and text.lower() == prompt.strip().lower())
    ):
        return None
    return text


def _scoped_window_id(display_name: str) -> str:
    """Name a model-scoped weekly window (T3 ``claudeScopedWindowId``).

    Args:
        display_name: The model's display name from ``get_usage``.

    Returns:
        The window id.
    """
    return "seven_day_" + re.sub(r"[^a-z0-9]+", "_", display_name.lower())


def _usage_limit_notice(info: dict[str, Any], now: float, overage_included: str | None = None) -> str:
    """Describe a blocking usage limit (T3 ``describeClaudeUsageLimit``).

    Args:
        info: The event's ``rate_limit_info``.
        now: The current time, in epoch seconds.
        overage_included: The probed model that the 7-day overage-included window counts, if known.

    Returns:
        The notice text.
    """
    kind = str(info.get("rateLimitType"))
    label = (
        f"7-day {overage_included}"
        if kind == _OVERAGE_INCLUDED and overage_included
        else _USAGE_LIMIT_WINDOWS.get(kind)
    )
    resets_at = info.get("resetsAt")
    wait = ""
    if isinstance(resets_at, int | float) and 0 < resets_at - now <= _USAGE_LIMIT_MAX_WAIT_SECONDS:
        minutes = -(-int((resets_at - now) * 1000) // 60_000)
        hours, rest = divmod(minutes, 60)
        wait = f"{minutes}m" if hours == 0 else f"{hours}h" if rest == 0 else f"{hours}h {rest}m"
    window = f"{label} " if label else ""
    suffix = f" in {wait}" if wait else ""
    return f"Claude usage limit reached. This turn is paused until the {window}limit resets{suffix}."


def _int(value: Any) -> int:
    """Read a token count.

    Args:
        value: A CLI field.

    Returns:
        The integer, or 0.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _token_usage(usage: dict[str, Any]) -> tuple[int, int, int]:
    """Read one API call's token counts (T3 ``claudeUsageSnapshot``).

    Args:
        usage: A message's ``usage``.

    Returns:
        Input tokens (with cache reads and writes), cached input tokens and output tokens.
    """
    iterations = usage.get("iterations")
    if isinstance(iterations, list):
        messages = [item for item in iterations if isinstance(item, dict) and item.get("type") == "message"]
        if messages:
            usage = messages[-1]
    cached = _int(usage.get("cache_read_input_tokens"))
    total_input = _int(usage.get("input_tokens")) + _int(usage.get("cache_creation_input_tokens")) + cached
    return total_input, cached, _int(usage.get("output_tokens"))


def _unified_diff(path: str, hunks: Any, created: bool, content: Any) -> str:
    """Build a unified diff from the CLI's ``structuredPatch``.

    Args:
        path: The file path.
        hunks: The ``structuredPatch`` list.
        created: Whether the tool created the file.
        content: The new file content, used when a created file has no patch.

    Returns:
        The diff text, or ``""``.
    """
    old = "/dev/null" if created else f"a/{path}"
    if isinstance(hunks, list) and hunks:
        lines = [f"--- {old}", f"+++ b/{path}"]
        for hunk in hunks:
            if not isinstance(hunk, dict):
                continue
            lines.append(
                f"@@ -{_int(hunk.get('oldStart'))},{_int(hunk.get('oldLines'))} "
                f"+{_int(hunk.get('newStart'))},{_int(hunk.get('newLines'))} @@"
            )
            lines += [str(line) for line in hunk.get("lines") or []]
        return "\n".join(lines) + "\n"
    if created and isinstance(content, str) and content:
        return "".join(difflib.unified_diff([], content.splitlines(keepends=True), old, f"b/{path}"))
    return ""


def file_changes(tool_name: str, result: Any) -> tuple[FileChange, ...]:
    """Read the files an edit tool changed from the user record's ``tool_use_result``.

    Args:
        tool_name: The CLI's tool name.
        result: The ``tool_use_result`` field.

    Returns:
        The changed file, or nothing.
    """
    name = _normalized_tool_name(tool_name)
    if not isinstance(result, dict) or name not in (*_EDIT_TOOLS, "write"):
        return ()
    path = result.get("filePath") or result.get("notebook_path")
    if not isinstance(path, str) or not path:
        return ()
    created = name == "write" and result.get("type") == "create"
    diff = _unified_diff(path, result.get("structuredPatch"), created, result.get("content"))
    return (FileChange(path=path, change="add" if created else "modify", diff=diff),)


def _command_output(result: Any) -> str | None:
    """Read a shell tool's stdout and stderr from ``tool_use_result``.

    Args:
        result: The ``tool_use_result`` field.

    Returns:
        The combined output, or ``None`` when the record has none.
    """
    if not isinstance(result, dict) or not isinstance(result.get("stdout"), str):
        return None
    stdout, stderr = result["stdout"], result.get("stderr")
    if not isinstance(stderr, str) or not stderr:
        return stdout
    separator = "" if not stdout or stdout.endswith("\n") else "\n"
    return f"{stdout}{separator}{stderr}"


def prompt_content(prompt: str, attachments: tuple[Attachment, ...]) -> list[dict[str, Any]]:
    """Build the user message's content blocks (T3 ``buildClaudePromptContent``).

    Args:
        prompt: The user's text.
        attachments: The turn's files.

    Returns:
        Image and PDF blocks, then one text block that lists every attachment's path.
    """
    blocks: list[dict[str, Any]] = []
    text = prompt
    for attachment in attachments:
        is_image = attachment.mime_type.startswith("image/")
        note = f'[Attached {"image" if is_image else "file"} "{attachment.name}" is saved at: {attachment.path}]'
        text = f"{text}\n\n{note}" if text else note
        if attachment.mime_type not in _IMAGE_TYPES and attachment.mime_type != "application/pdf":
            continue
        try:
            data = attachment.path.read_bytes()
        except OSError:
            continue
        if attachment.mime_type == "application/pdf" and len(data) > _PDF_MAX_BYTES:
            continue
        blocks.append(
            {
                "type": "image" if is_image else "document",
                "source": {
                    "type": "base64",
                    "media_type": attachment.mime_type,
                    "data": base64.b64encode(data).decode(),
                },
            }
        )
    return [*blocks, {"type": "text", "text": text}]


# Claude Code keeps a project folder name up to this length as it is.
_PROJECT_NAME_MAX = 200


def _config_dir(env: dict[str, str]) -> Path:
    """Return the CLI's config folder, where it keeps session transcripts.

    Args:
        env: The CLI's environment.

    Returns:
        ``$CLAUDE_CONFIG_DIR``, else ``~/.claude``.
    """
    return Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()


def _is_prompt_row(row: dict[str, Any]) -> bool:
    """Tell whether a transcript row is a real user prompt that starts a turn.

    Args:
        row: One transcript line.

    Returns:
        Whether the row is a user prompt, not a tool result, meta row, summary or queued steer.
    """
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary") or row.get("isQueuedCommand"):
        return False
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content.strip() not in _INTERRUPT_MARKERS
    if not isinstance(content, list):
        return False
    return any(
        isinstance(block, dict)
        and block.get("type") != "tool_result"
        and not (block.get("type") == "text" and block.get("text") in _INTERRUPT_MARKERS)
        for block in content
    )


def _before_trailing_aborts(chain: list[dict[str, Any]]) -> int:
    """Count the rows left after T3 drops a cut's trailing interrupt rows.

    Args:
        chain: The kept transcript rows, oldest first.

    Returns:
        The end index (T3 ``claudeMessagesBeforeTrailingAborts``).
    """
    end = len(chain)
    tool_interrupted = False
    while end > 0:
        row = chain[end - 1]
        content = (row.get("message") or {}).get("content") if row.get("type") == "user" else None
        blocks = content if isinstance(content, list) else []
        texts = [block.get("text") for block in blocks if isinstance(block, dict) and block.get("type") == "text"]
        if any(text in _INTERRUPT_MARKERS for text in texts):
            tool_interrupted = tool_interrupted or _INTERRUPT_MARKERS[1] in texts
            end -= 1
            continue
        if (
            tool_interrupted
            and blocks
            and all(
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("is_error") is True
                and isinstance(block.get("content"), str)
                and block["content"].startswith("The user doesn't want to proceed with this tool use.")
                for block in blocks
            )
        ):
            end -= 1
            continue
        break
    while end > 0 and chain[end - 1].get("isQueuedCommand") is True:
        end -= 1
    return end


def rollback_cursor(rows: list[dict[str, Any]], turns: int) -> str | None:
    """Find the message to resume at so the last ``turns`` turns are gone.

    Args:
        rows: The session transcript's JSON lines, in file order.
        turns: How many of the last turns to drop.

    Returns:
        The uuid for ``--resume-session-at``, or ``None`` when nothing stays.
    """
    by_uuid = {row["uuid"]: row for row in rows if isinstance(row.get("uuid"), str)}
    tip = next((row for row in reversed(rows) if isinstance(row.get("uuid"), str) and not row.get("isSidechain")), None)
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    while tip is not None and tip["uuid"] not in seen:
        seen.add(tip["uuid"])
        chain.append(tip)
        parent = tip.get("parentUuid")
        tip = by_uuid.get(parent) if isinstance(parent, str) else None
    chain.reverse()
    starts = [index for index, row in enumerate(chain) if _is_prompt_row(row)]
    if turns <= 0 or len(starts) < turns:
        return None
    kept = chain[: starts[-turns]]
    end = _before_trailing_aborts(kept)
    return kept[end - 1]["uuid"] if end > 0 else None


def project_folder_name(cwd: Path) -> str:
    """Name the folder under ``projects`` where the CLI keeps the sessions it runs in ``cwd``.

    Args:
        cwd: The folder the CLI runs in.

    Returns:
        The path with each character that is not a letter or digit replaced by ``-``.
    """
    return re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))


def _transcript_path(env: dict[str, str], session_id: str, cwd: Path) -> Path | None:
    """Find a session's transcript, first in the project folder of ``cwd``.

    A forked chat's folder can hold a copy of its source's transcript under the
    same id, so each chat reads the copy in its own folder.

    Args:
        env: The CLI's environment.
        session_id: The session id.
        cwd: The turn's folder.

    Returns:
        The transcript path, or ``None`` when no project folder has it.
    """
    projects = _config_dir(env) / "projects"
    own = projects / project_folder_name(cwd) / f"{session_id}.jsonl"
    if own.is_file():
        return own
    return next(iter(projects.glob(f"*/{session_id}.jsonl")), None)


def _fork_transcript(env: dict[str, str], source: Path, cwd: Path) -> Path | None:
    """Copy a transcript into the project folder of ``cwd``, where ``--resume`` looks for it.

    A forked chat with no picked folder runs in its own folder, not in its
    source's. The fork turn reads the copy, and ``--fork-session`` writes a new
    session, so neither the source's folder nor its transcript changes.

    Args:
        env: The CLI's environment.
        source: The source session's transcript.
        cwd: The fork turn's folder.

    Returns:
        The copy, or ``None`` when the folder name is too long to predict or the copy fails.
    """
    name = project_folder_name(cwd)
    # The CLI shortens a longer name with a hash that Skynet cannot predict.
    if len(name) > _PROJECT_NAME_MAX:
        return None
    target = _config_dir(env) / "projects" / name / source.name
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    except OSError:
        return None
    return target


def _read_transcript(path: Path) -> list[dict[str, Any]]:
    """Read one session's transcript.

    Args:
        path: The transcript file.

    Returns:
        The parsed rows, or an empty list when the file cannot be read.
    """
    rows: list[dict[str, Any]] = []
    with contextlib.suppress(OSError), path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
    return rows


def _task_output_root(env: dict[str, str]) -> Path:
    """Return the folder where the CLI writes task output files (T3 ``claudeTaskOutputRoot``).

    Args:
        env: The CLI's environment.

    Returns:
        ``<tmp>/claude-<uid>``.
    """
    base = env.get("CLAUDE_CODE_TMPDIR") or (
        "/tmp" if sys.platform == "darwin" else env.get("TMPDIR") or env.get("TMP") or env.get("TEMP") or "/tmp"
    )
    return Path(base) / f"claude-{os.getuid()}"


@dataclass
class _Tail:
    """One foreground Bash task whose output file streams as tool output."""

    call_id: str
    pattern: str
    path: Path | None = None
    attempts: int = 0
    offset: int = -1
    decoder: Any = field(default_factory=lambda: codecs.getincrementaldecoder("utf-8")(errors="replace"))

    def read(self, root: Path) -> str:
        """Read the output written since the last call.

        Args:
            root: The task output root.

        Returns:
            The new text, or ``""``.
        """
        if self.path is None:
            if self.attempts >= _TAIL_FIND_ATTEMPTS:
                return ""
            self.attempts += 1
            self.path = next(root.glob(self.pattern), None)
            if self.path is None:
                return ""
        try:
            with self.path.open("rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                if self.offset < 0:
                    self.offset = max(0, size - _TAIL_MAX_BYTES)
                if size <= self.offset:
                    return ""
                handle.seek(self.offset)
                data = handle.read(size - self.offset)
        except OSError:
            return ""
        self.offset += len(data)
        return self.decoder.decode(data)


def claude_settings(config: SessionConfig) -> dict[str, Any]:
    """Build the ``--settings`` flag settings (T3 ``claudeFlagSettings``).

    Args:
        config: The session config.

    Returns:
        The thinking, fast mode and thinking-summary settings.
    """
    options = config.options
    return {
        **({"alwaysThinkingEnabled": options.thinking} if options.thinking is not None else {}),
        **({"fastMode": True} if options.fast_mode else {}),
        **({"showThinkingSummaries": True} if options.thinking is not False else {}),
    }


def mcp_config(config: SessionConfig) -> dict[str, Any]:
    """Return the ``--mcp-config`` document with Skynet's server (T3 ``claudeMcpQueryOverrides``).

    Args:
        config: The session config.

    Returns:
        The config with one HTTP server named ``config.mcp.name``.
    """
    return {
        "mcpServers": {
            config.mcp.name: {
                "type": "http",
                "url": config.mcp.url,
                "headers": config.mcp.headers(),
                "timeout": _MCP_TOOL_TIMEOUT_MS,
            }
        }
    }


def claude_argv(
    binary: str,
    config: SessionConfig,
    mcp_config_path: Path,
    resume_id: str | None = None,
    resume_at: str | None = None,
) -> list[str]:
    """Build the argv the Agent SDK builds for T3's chat query.

    Args:
        binary: The ``claude`` binary.
        config: The session config.
        mcp_config_path: The private file that holds ``mcp_config(config)``.
        resume_id: The session to resume, if any.
        resume_at: The message to resume at after a rollback, if any.

    Returns:
        The argv.
    """
    plan = config.interaction_mode == "plan"
    permission_mode = "plan" if plan else PERMISSION_MODES[config.mode]
    settings = claude_settings(config)
    return [
        binary,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--input-format",
        "stream-json",
        # T3 requests summarized adaptive thinking unless the user turned thinking off.
        *(["--thinking=adaptive", "--thinking-display", "summarized"] if config.options.thinking is not False else []),
        *(["--effort", config.options.effort] if config.options.effort else []),
        *(["--settings", json.dumps(settings)] if settings else []),
        *(["--model", config.model] if config.model else []),
        "--permission-prompt-tool=stdio",
        *(["--resume", resume_id] if resume_id else []),
        *(["--resume-session-at", resume_at] if resume_id and resume_at else []),
        *(["--fork-session"] if resume_id and config.fork else []),
        # T3 pre-approves its own MCP tools; the user's servers keep their native prompts.
        "--allowedTools",
        f"mcp__{config.mcp.name}__*",
        "--mcp-config",
        str(mcp_config_path),
        "--permission-mode",
        permission_mode,
        *(["--allow-dangerously-skip-permissions"] if permission_mode == "bypassPermissions" else []),
        "--include-partial-messages",
        "--prompt-suggestions",
        "true",
        *(["--append-system-prompt", config.system_prompt] if config.system_prompt else []),
    ]


class ClaudeCodeSession:
    """One ``claude`` process for one chat turn."""

    provider_id = PROVIDER_ID

    def __init__(self) -> None:
        """Create an idle session."""
        self._proc: asyncio.subprocess.Process | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._reader: asyncio.Future[bytes] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self._pending: dict[str, dict[str, Any]] = {}
        self._inputs: dict[str, dict[str, Any]] = {}
        self._started_tools: set[str] = set()
        self._tool_names: dict[str, str] = {}
        self._tails: dict[str, _Tail] = {}
        self._subagents: dict[str, str] = {}
        self._task_outcomes: dict[str, SubagentOutcome] = {}
        self._stop_waiters: dict[str, asyncio.Future[SubagentOutcome]] = {}
        self._tail_root = Path("/tmp")
        self._steers: set[str] = set()
        self._held: TurnCompleted | None = None
        self._announced_limits: set[str] = set()
        self._usage_request: str | None = None
        # T3 ``ClaudeScopedLimitNames.overageIncluded``: the model the 7-day overage-included window counts.
        self._overage_included: str | None = None
        self._usage: UsageUpdated | None = None
        self._last_usage: dict[str, Any] = {}
        self._context_window: int | None = None
        self._permission_mode = PERMISSION_MODES[ChatMode.SUPERVISED]
        self._session_id: str | None = None
        self._interrupted = False
        self._turn_done = False
        self._closed = False

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Start ``claude``, send the prompt and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user message.

        Yields:
            Provider events, ending with exactly one ``TurnCompleted``.
        """
        self._session_id = config.resume_id
        self._permission_mode = "plan" if config.interaction_mode == "plan" else PERMISSION_MODES[config.mode]
        binary = await asyncio.to_thread(find_claude)
        if binary is None:
            yield TurnCompleted(resume_id=self._session_id, stop_reason="error", error="Claude Code is not installed.")
            return
        env = claude_env() | config.env
        self._tail_root = _task_output_root(env)
        resume_id, resume_at = config.resume_id, None
        if resume_id:
            transcript = await asyncio.to_thread(_transcript_path, env, resume_id, config.cwd)
            if transcript is not None and config.fork and transcript.parent.name != project_folder_name(config.cwd):
                transcript = await asyncio.to_thread(_fork_transcript, env, transcript, config.cwd)
            if transcript is not None and config.rollback_turns > 0:
                rows = await asyncio.to_thread(_read_transcript, transcript)
                resume_at = rollback_cursor(rows, config.rollback_turns)
            if transcript is None or (config.rollback_turns > 0 and resume_at is None):
                yield TurnCompleted(
                    resume_id=None,
                    stop_reason="error",
                    error="Claude Code cannot resume or roll back this session.",
                    resume_failed=True,
                )
                return
        try:
            await self._start(binary, config, env, resume_id, resume_at)
        except OSError as exc:
            yield TurnCompleted(
                resume_id=self._session_id, stop_reason="error", error=f"Claude Code did not start: {exc}"
            )
            return
        await self._send(
            {"type": "control_request", "request_id": self._new_request_id(), "request": {"subtype": "initialize"}}
        )
        self._usage_request = self._new_request_id()
        await self._send(
            {
                "type": "control_request",
                "request_id": self._usage_request,
                "request": {"subtype": "get_usage", "skip_behaviors": True},
            }
        )
        content = await asyncio.to_thread(prompt_content, prompt, config.attachments)
        await self._send(self._user_message(content))
        final: TurnCompleted | None = None
        while final is None:
            line = await self._read_line(_TAIL_POLL_SECONDS if self._tails else None)
            for event in self._poll_tails():
                yield event
            if line is None:
                continue
            if not line:
                final = self._held or await self._exit_status()
                break
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            for event in await self._handle(record):
                if isinstance(event, TurnCompleted):
                    final = event
                    break
                yield event
        self._turn_done = True
        for event in self._poll_tails(final=True):
            yield event
        self._tails.clear()
        if final.stop_reason == "end_turn":
            suggestions = await self._collect_suggestions(prompt, bool(config.attachments))
            if suggestions:
                yield PromptSuggestions(suggestions=suggestions)
        yield final

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer a ``can_use_tool`` request; ``cancel`` also interrupts the turn.

        Args:
            request_id: The ``ApprovalRequested.request_id``.
            decision: The user's answer.
        """
        pending = self._pending.pop(request_id, None)
        if pending is None:
            return
        result = permission_result(
            decision, pending["tool_name"], pending["input"], pending["tool_use_id"], pending["suggestions"]
        )
        await self._reply(request_id, result)
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> None:
        """Answer an ``AskUserQuestion`` request (T3 ``claudeSdkUserInputAnswers``).

        Args:
            request_id: The ``UserInputRequested.request_id``.
            answers: Question id (its text) to the picked labels or the typed text.
        """
        pending = self._inputs.pop(request_id, None)
        if pending is None:
            return
        tool_use = {} if pending["tool_use_id"] is None else {"toolUseID": pending["tool_use_id"]}
        await self._reply(
            request_id,
            {
                "behavior": "allow",
                "updatedInput": {
                    "questions": pending["input"].get("questions"),
                    "answers": {question: ", ".join(labels) for question, labels in answers.items()},
                },
                **tool_use,
            },
        )

    async def steer(self, text: str) -> bool:
        """Queue a user message into the running turn, as T3 does with ``priority: next``.

        Args:
            text: The message.

        Returns:
            Whether the CLI took the message.
        """
        proc = self._proc
        if self._turn_done or proc is None or proc.returncode is not None or proc.stdin is None:
            return False
        if proc.stdin.is_closing():
            return False
        message = self._user_message([{"type": "text", "text": text}], priority="next")
        self._steers.add(message["uuid"])
        await self._send(message)
        return True

    async def interrupt(self) -> None:
        """Send the SDK's ``interrupt`` control request and cancel open questions."""
        if self._proc is None or self._proc.returncode is not None:
            return
        self._interrupted = True
        for request_id, pending in list(self._inputs.items()):
            self._inputs.pop(request_id, None)
            tool_use = {} if pending["tool_use_id"] is None else {"toolUseID": pending["tool_use_id"]}
            await self._reply(request_id, {"behavior": "deny", "message": _CANCELLED, **tool_use})
        await self._send(
            {"type": "control_request", "request_id": self._new_request_id(), "request": {"subtype": "interrupt"}}
        )

    async def stop_subagent(self, call_id: str) -> SubagentOutcome | None:
        """Stop one subagent with the SDK's ``stop_task`` control request (T3 ``stopSubagent``).

        Args:
            call_id: The ``tool_use_id`` of the call that started the subagent.

        Returns:
            The outcome of the task's ``task_notification``, or ``None`` when the task is
            unknown, the CLI is gone, or no outcome comes within two seconds.
        """
        task_id = self._subagents.get(call_id)
        if task_id is None:
            return None
        if task_id in self._task_outcomes:
            return self._task_outcomes[task_id]
        if self._proc is None or self._proc.returncode is not None:
            return None
        waiter = self._stop_waiters.get(task_id)
        if waiter is None:
            waiter = asyncio.get_running_loop().create_future()
            self._stop_waiters[task_id] = waiter
        await self._send(
            {
                "type": "control_request",
                "request_id": self._new_request_id(),
                "request": {"subtype": "stop_task", "task_id": task_id},
            }
        )
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), _SUBAGENT_STOP_SECONDS)
        except TimeoutError:
            return None
        finally:
            if self._stop_waiters.get(task_id) is waiter:
                del self._stop_waiters[task_id]

    async def close(self) -> None:
        """Stop ``claude`` and its process group, and remove the MCP config file."""
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), _TERM_GRACE_SECONDS)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
        for task in (self._stderr_task, self._reader):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, ValueError):
                    await task
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None

    async def _start(
        self, binary: str, config: SessionConfig, env: dict[str, str], resume_id: str | None, resume_at: str | None
    ) -> None:
        """Write the MCP config to a private file and spawn the CLI in its own process group.

        Args:
            binary: The ``claude`` binary.
            config: The session config.
            env: The CLI's environment.
            resume_id: The session to resume, if any.
            resume_at: The message to resume at after a rollback, if any.
        """
        # A file keeps the bearer token off argv, where any local user could read it in ps.
        self._tmpdir = tempfile.TemporaryDirectory(prefix="skynet-claude-")
        path = Path(self._tmpdir.name) / "mcp.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(mcp_config(config), handle)
        self._proc = await asyncio.create_subprocess_exec(
            *claude_argv(binary, config, path, resume_id, resume_at),
            cwd=str(config.cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=_LINE_LIMIT,
        )
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        """Keep the last stderr lines, so a full pipe cannot stall the CLI."""
        assert self._proc is not None
        assert self._proc.stderr is not None
        while line := await self._proc.stderr.readline():
            self._stderr_tail.append(line.decode(errors="replace").rstrip())

    async def _read_line(self, wait_seconds: float | None) -> bytes | None:
        """Read one stdout line; a read that times out stays pending for the next call.

        Args:
            wait_seconds: Seconds to wait, or ``None`` to wait for the line.

        Returns:
            The line, ``b""`` at EOF, or ``None`` when the wait timed out.
        """
        assert self._proc is not None
        assert self._proc.stdout is not None
        if self._reader is None:
            self._reader = asyncio.ensure_future(self._proc.stdout.readline())
        done, _ = await asyncio.wait({self._reader}, timeout=wait_seconds)
        if not done:
            return None
        reader, self._reader = self._reader, None
        try:
            return reader.result()
        except ValueError:
            # An over-limit line: skip it and keep reading.
            return b" "

    async def _exit_status(self) -> TurnCompleted:
        """Build the turn's end after the CLI closed stdout without a result.

        Returns:
            ``interrupted`` after an interrupt, else an error with the stderr tail.
        """
        assert self._proc is not None
        code = await self._proc.wait()
        if self._stderr_task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._stderr_task
        if self._interrupted:
            return TurnCompleted(resume_id=self._session_id, stop_reason="interrupted")
        detail = "\n".join(self._stderr_tail).strip()
        return TurnCompleted(
            resume_id=self._session_id,
            stop_reason="error",
            error=detail or f"Claude Code exited with code {code} before the turn ended.",
        )

    async def _collect_suggestions(self, prompt: str, attachments: bool) -> tuple[str, ...]:
        """Close stdin and read the ``prompt_suggestion`` the CLI sends after its result.

        Args:
            prompt: The turn's prompt.
            attachments: Whether the turn had attachments.

        Returns:
            The suggestions worth offering.
        """
        proc = self._proc
        if proc is None or proc.stdin is None:
            return ()
        with contextlib.suppress(OSError, RuntimeError):
            proc.stdin.close()
        suggestions: list[str] = []
        deadline = time.monotonic() + _SUGGESTION_WAIT_SECONDS
        while (remaining := deadline - time.monotonic()) > 0:
            line = await self._read_line(remaining)
            if not line:
                break
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if isinstance(record, dict) and record.get("type") == "prompt_suggestion":
                    text = offerable_suggestion(record.get("suggestion"), prompt, attachments)
                    if text is not None and text not in suggestions:
                        suggestions.append(text)
        return tuple(suggestions)

    @staticmethod
    def _new_request_id() -> str:
        """Return a control request id like the SDK's.

        Returns:
            A random id.
        """
        return secrets.token_hex(6)

    @staticmethod
    def _user_message(content: list[dict[str, Any]], priority: str | None = None) -> dict[str, Any]:
        """Build a stream-json user message with its own uuid, so the CLI can echo it.

        Args:
            content: The message's content blocks.
            priority: ``next`` for a steer.

        Returns:
            The message.
        """
        return {
            "type": "user",
            "session_id": "",
            "message": {"role": "user", "content": content},
            "parent_tool_use_id": None,
            "uuid": str(uuid.uuid4()),
            **({"priority": priority} if priority else {}),
        }

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one stream-json line to the CLI.

        Args:
            message: The message.
        """
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None or proc.stdin.is_closing():
            return
        try:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass

    async def _reply(self, request_id: str, response: dict[str, Any]) -> None:
        """Answer a control request from the CLI.

        Args:
            request_id: The CLI's request id.
            response: The success body.
        """
        await self._send(
            {
                "type": "control_response",
                "response": {"subtype": "success", "request_id": request_id, "response": response},
            }
        )

    def _poll_tails(self, final: bool = False) -> list[ProviderEvent]:
        """Read new output from the running foreground Bash tasks.

        Args:
            final: Whether the turn ended, so the decoders flush.

        Returns:
            One ``ToolOutputDelta`` per task with new text.
        """
        events: list[ProviderEvent] = []
        for tail in self._tails.values():
            text = tail.read(self._tail_root)
            if final:
                text += tail.decoder.decode(b"", final=True)
            if text:
                events.append(ToolOutputDelta(call_id=tail.call_id, text=text))
        return events

    def _tool_started(
        self, call_id: str, name: str, tool_input: Any, parent_call_id: str | None = None
    ) -> list[ProviderEvent]:
        """Start a tool call once, from the assistant message or the permission request.

        Args:
            call_id: The ``tool_use`` id.
            name: The CLI's tool name.
            tool_input: The tool's input.
            parent_call_id: The subagent call that runs this tool, if any.

        Returns:
            A ``ToolStarted`` the first time, else nothing.
        """
        if not call_id or call_id in self._started_tools:
            return []
        self._started_tools.add(call_id)
        self._tool_names[call_id] = name
        server, tool = mcp_name(name)
        return [
            ToolStarted(
                call_id=call_id,
                name=name,
                title=summarize_tool(name, tool_input),
                input=tool_input if isinstance(tool_input, dict) else {"input": tool_input},
                kind=tool_kind(name),
                parent_call_id=parent_call_id,
                mcp_server=server,
                mcp_tool=tool,
            )
        ]

    async def _handle(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate one CLI message.

        Args:
            record: A stream-json message.

        Returns:
            The provider events it produces.
        """
        kind = record.get("type")
        if isinstance(record.get("session_id"), str) and record["session_id"]:
            self._session_id = record["session_id"]
        parent = record.get("parent_tool_use_id") or None
        if kind == "stream_event":
            # T3 shows a subagent's text from its whole messages, not from its partial stream.
            return self._stream_event(record) if parent is None else []
        if kind == "assistant":
            return self._assistant(record, parent)
        if kind == "user":
            return self._user(record)
        if kind == "system":
            return self._system(record)
        if kind == "rate_limit_event":
            return self._rate_limit(record)
        if kind == "command_lifecycle":
            return self._command_lifecycle(record)
        if kind == "control_request":
            return await self._control_request(record)
        if kind == "control_response":
            self._usage_response(record)
            return []
        if kind == "control_cancel_request":
            self._pending.pop(str(record.get("request_id")), None)
            self._inputs.pop(str(record.get("request_id")), None)
            return []
        if kind == "result":
            return self._result(record)
        return []

    def _assistant(self, record: dict[str, Any], parent: str | None) -> list[ProviderEvent]:
        """Start the tool calls of an assistant message; a subagent's text also shows here.

        Args:
            record: An ``assistant`` message.
            parent: The subagent call that wrote it, if any.

        Returns:
            The events.
        """
        content = (record.get("message") or {}).get("content") or []
        events: list[ProviderEvent] = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("tool_use", "server_tool_use", "mcp_tool_use"):
                name = str(block.get("name") or "")
                events += self._tool_started(str(block.get("id") or ""), name, block.get("input"), parent)
                plan = todo_plan(block.get("input")) if name == "TodoWrite" and parent is None else None
                if plan is not None:
                    events.append(plan)
            elif parent is not None and block.get("type") == "text" and block.get("text"):
                events.append(TextDelta(text=str(block["text"]), parent_call_id=parent))
        return events

    def _user(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Finish the tool calls of a user message, with their file changes and command output.

        Args:
            record: A ``user`` message.

        Returns:
            The events.
        """
        if isinstance(record.get("uuid"), str):
            self._steers.discard(record["uuid"])
        content = (record.get("message") or {}).get("content")
        blocks = [
            block
            for block in (content if isinstance(content, list) else [])
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]
        # The CLI adds tool_use_result only to a message that holds one tool result.
        detail = record.get("tool_use_result") if len(blocks) == 1 else None
        events: list[ProviderEvent] = []
        for block in blocks:
            call_id = str(block.get("tool_use_id") or "")
            tail = self._tails.pop(call_id, None)
            if tail is not None:
                text = tail.read(self._tail_root) + tail.decoder.decode(b"", final=True)
                if text:
                    events.append(ToolOutputDelta(call_id=call_id, text=text))
            name = self._tool_names.get(call_id, "")
            command = _command_output(detail) if tool_kind(name) == "command" else None
            events.append(
                ToolFinished(
                    call_id=call_id,
                    output=command if command is not None else _tool_result_text(block.get("content")),
                    is_error=bool(block.get("is_error")),
                    changes=file_changes(name, detail),
                )
            )
        return events

    def _system(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate a ``system`` message: compaction, retries, warnings and task output.

        Args:
            record: A ``system`` message.

        Returns:
            The events.
        """
        subtype = record.get("subtype")
        if subtype == "compact_boundary":
            metadata = record.get("compact_metadata") or {}
            trigger: Literal["auto", "manual"] = "manual" if metadata.get("trigger") == "manual" else "auto"
            events: list[ProviderEvent] = [ContextCompacted(trigger=trigger)]
            post = _int(metadata.get("post_tokens"))
            if post > 0:
                events.append(UsageUpdated(used_tokens=post, context_window=self._context_window))
            return events
        if subtype == "status" and record.get("compact_result") == "failed" and not self._interrupted:
            message = _strip_vt(record.get("compact_error")) or "Context compaction failed"
            return [Notice(level="error", message=message)]
        if subtype == "api_retry":
            error = record.get("error")
            message = (
                f"Claude API {error.replace('_', ' ')}." if isinstance(error, str) and error else "Claude API error."
            )
            attempt, limit = record.get("attempt"), record.get("max_retries")
            if isinstance(attempt, int) and isinstance(limit, int):
                message += f" Retry {attempt} of {limit}."
            delay = record.get("retry_delay_ms")
            return [
                Notice(
                    level="warning",
                    message=message,
                    kind="retry",
                    retry_in_s=delay / 1000 if isinstance(delay, int | float) else None,
                )
            ]
        if subtype == "informational" and record.get("level") != "info":
            content = _strip_vt(record.get("content"))
            if not content or (content.startswith("Stop says: ") and record.get("prevent_continuation") is not True):
                return []
            return [Notice(level="warning", message=content)]
        if subtype == "model_refusal_fallback":
            content = _strip_vt(record.get("content"))
            return [Notice(level="warning", message=content)] if content else []
        if subtype == "task_started":
            self._track_subagent(record)
            self._tail_task(record)
        elif subtype == "task_notification":
            self._settle_task(record)
        return []

    def _track_subagent(self, record: dict[str, Any]) -> None:
        """Remember which task a subagent call started, so ``stop_subagent`` can name it.

        T3 maps only ``local_bash`` tasks to commands; every other task is a subagent.

        Args:
            record: A ``task_started`` message.
        """
        call_id, task_id = record.get("tool_use_id"), record.get("task_id")
        if record.get("task_type") != "local_bash" and isinstance(call_id, str) and isinstance(task_id, str):
            self._subagents[call_id] = task_id

    def _settle_task(self, record: dict[str, Any]) -> None:
        """Record a task's outcome and give it to a waiting ``stop_subagent``.

        Args:
            record: A ``task_notification`` message.
        """
        task_id, status = record.get("task_id"), record.get("status")
        if not isinstance(task_id, str) or not isinstance(status, str):
            return
        # T3's ``claudeTaskOutcome``: any other status is a failure.
        outcome = _TASK_OUTCOMES.get(status, "failed")
        self._task_outcomes[task_id] = outcome
        waiter = self._stop_waiters.get(task_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(outcome)

    def _tail_task(self, record: dict[str, Any]) -> None:
        """Start tailing a foreground Bash task's output file (T3 ``ClaudeTaskOutputTail``).

        Args:
            record: A ``task_started`` message.
        """
        call_id = record.get("tool_use_id")
        task_id = record.get("task_id")
        if (
            record.get("task_type") != "local_bash"
            or record.get("is_backgrounded") is True
            or not isinstance(call_id, str)
            or not isinstance(task_id, str)
            or not self._session_id
            or tool_kind(self._tool_names.get(call_id, "")) != "command"
            or call_id in self._tails
        ):
            return
        self._tails[call_id] = _Tail(call_id=call_id, pattern=f"*/{self._session_id}/tasks/{task_id}.output")

    def _rate_limit(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Report the account window and announce a blocking usage limit once per window and reset time.

        Args:
            record: A ``rate_limit_event`` message.

        Returns:
            The window's ``UsageLimitsUpdated`` (T3 ``claudeRateLimitEventToUpdate``), then a ``Notice``
            the first time a limit blocks.
        """
        info = record.get("rate_limit_info")
        if not isinstance(info, dict):
            return []
        events: list[ProviderEvent] = []
        kind_name = str(info.get("rateLimitType"))
        window = _ACCOUNT_WINDOWS.get(kind_name)
        if kind_name == _OVERAGE_INCLUDED and self._overage_included:
            window = ("weekly", self._overage_included, _WEEK_MINS)
        utilization = info.get("utilization")
        if window and isinstance(utilization, int | float) and not isinstance(utilization, bool):
            kind, label, mins = window
            window_id = kind_name if kind_name in _ACCOUNT_WINDOWS else _scoped_window_id(label)
            row = usage_window(window_id, kind, label, utilization * 100, info.get("resetsAt"), mins)
            events.append(UsageLimitsUpdated((row,)))
        return events + self._limit_notice(info)

    def _usage_response(self, record: dict[str, Any]) -> None:
        """Keep the model that the 7-day overage-included window counts (T3 ``claudeUsageResponseToLimits``).

        Args:
            record: A ``control_response`` message; only the ``get_usage`` answer is read.
        """
        body = record.get("response")
        if not isinstance(body, dict) or body.get("request_id") != self._usage_request:
            return
        self._usage_request = None
        response = body.get("response")
        if body.get("subtype") != "success" or not isinstance(response, dict):
            return
        limits = response.get("rate_limits")
        if not response.get("rate_limits_available") or not isinstance(limits, dict):
            return
        scoped = limits.get("model_scoped")
        # The CLI's overage allowlist has one model; rate-limit events name its first entry.
        for entry in scoped if isinstance(scoped, list) else []:
            if not isinstance(entry, dict):
                continue
            utilization = entry.get("utilization")
            if (
                isinstance(entry.get("display_name"), str)
                and isinstance(utilization, int | float)
                and not isinstance(utilization, bool)
            ):
                self._overage_included = entry["display_name"]
                return

    def _limit_notice(self, info: dict[str, Any]) -> list[ProviderEvent]:
        """Announce a blocking usage limit once per window and reset time.

        Args:
            info: The event's ``rate_limit_info``.

        Returns:
            A ``Notice`` the first time, else nothing.
        """
        if info.get("status") != "rejected":
            return []
        if (
            info.get("overageStatus") in ("allowed", "allowed_warning")
            or info.get("isUsingOverage") is True
            or info.get("overageInUse") is True
        ):
            return []
        key = f"{info.get('rateLimitType') or 'unknown'}:{info.get('resetsAt') or 'unknown'}"
        if key in self._announced_limits:
            return []
        self._announced_limits.add(key)
        message = _usage_limit_notice(info, time.time(), self._overage_included)
        return [Notice(level="error", message=message, kind="rate_limit")]

    def _command_lifecycle(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Track the CLI's handling of a queued steer.

        Args:
            record: A ``command_lifecycle`` message.

        Returns:
            The held turn end when the CLI dropped the last open steer, else nothing.
        """
        command = record.get("command_uuid")
        if not isinstance(command, str) or command not in self._steers:
            return []
        if record.get("state") in ("started", "cancelled", "discarded", "refused"):
            self._steers.discard(command)
        if record.get("state") != "started" and not self._steers and self._held is not None:
            return [self._held]
        return []

    def _stream_event(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate a root partial-message event to text, reasoning and usage.

        Args:
            record: A ``stream_event`` message.

        Returns:
            The events.
        """
        event = record.get("event") or {}
        kind = event.get("type")
        if kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "text" and block.get("text"):
                return [TextDelta(text=block["text"])]
            if block.get("type") == "thinking" and block.get("thinking"):
                return [ReasoningDelta(text=block["thinking"])]
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                return [TextDelta(text=delta["text"])]
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return [ReasoningDelta(text=delta["thinking"])]
        elif kind == "message_start":
            usage = (event.get("message") or {}).get("usage")
            if isinstance(usage, dict):
                self._last_usage = usage
                return [self._usage_event(usage)]
        elif kind == "message_delta" and isinstance(event.get("usage"), dict):
            self._last_usage = {**self._last_usage, **event["usage"]}
            return [self._usage_event(self._last_usage)]
        return []

    def _usage_event(self, usage: dict[str, Any], cost_usd: float | None = None) -> UsageUpdated:
        """Build and remember a usage snapshot.

        Args:
            usage: One API call's ``usage``.
            cost_usd: The turn's cost, from the result.

        Returns:
            The snapshot.
        """
        total_input, cached, output = _token_usage(usage)
        self._usage = UsageUpdated(
            used_tokens=total_input + output,
            context_window=self._context_window,
            input_tokens=total_input,
            cached_input_tokens=cached,
            output_tokens=output,
            cost_usd=cost_usd,
        )
        return self._usage

    async def _control_request(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Handle a control request from the CLI.

        Args:
            record: The ``control_request`` message.

        Returns:
            The events to show; an approval or a question waits for the user.
        """
        request_id = str(record.get("request_id") or "")
        request = record.get("request") or {}
        subtype = request.get("subtype")
        if subtype == "elicitation":
            # The SDK declines MCP elicitations when the host has no handler.
            await self._reply(request_id, {"action": "decline"})
            return []
        if subtype != "can_use_tool":
            await self._send(
                {
                    "type": "control_response",
                    "response": {
                        "subtype": "error",
                        "request_id": request_id,
                        "error": f"Unsupported control request subtype: {subtype}",
                    },
                }
            )
            return []
        tool_name = str(request.get("tool_name") or "")
        raw_input = request.get("input")
        tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
        tool_use_id = request.get("tool_use_id")
        events = [] if tool_name == "Agent" else self._tool_started(str(tool_use_id or ""), tool_name, tool_input)
        reason = _strip_vt(request.get("decision_reason"))
        tool_use = {} if tool_use_id is None else {"toolUseID": tool_use_id}
        if tool_name == "AskUserQuestion":
            self._inputs[request_id] = {"input": tool_input, "tool_use_id": tool_use_id}
            events.append(UserInputRequested(request_id=request_id, questions=user_input_questions(tool_input)))
            return events
        if tool_name == "ExitPlanMode":
            plan = tool_input.get("plan")
            if isinstance(plan, str) and plan.strip():
                events.append(ProposedPlan(markdown=plan.strip()))
            await self._reply(request_id, {"behavior": "deny", "message": _PLAN_CAPTURED, **tool_use})
            return events
        if _is_bypass_removal_check(tool_name, self._permission_mode, request, reason):
            await self._reply(
                request_id,
                {
                    "behavior": "deny",
                    "message": (
                        "Claude Code's removal safety check denied this command; the user did not reject it. "
                        "The command did not run. Do not bypass the check by splitting the removal, putting it "
                        "in a script, or using another tool or shell. If the warning below supplies a safe "
                        "rewrite, use it and let the same check evaluate it. Otherwise continue the rest of the "
                        "task without the removal and tell the user what you needed to delete and why. "
                        f"Warning: {reason}"
                    ),
                    **tool_use,
                },
            )
            return events
        command = tool_input.get("command")
        prompt = (
            (command if isinstance(command, str) and command.strip() else None)
            or request.get("title")
            or request.get("description")
            or request.get("decision_reason")
            or summarize_tool(tool_name, tool_input)
        )
        self._pending[request_id] = {
            "tool_name": tool_name,
            "input": tool_input,
            "tool_use_id": tool_use_id,
            "suggestions": request.get("permission_suggestions"),
        }
        suppress = request.get("suppress_always_allow_rule") or request.get("suppressAlwaysAllowRule")
        server, tool = mcp_name(tool_name)
        events.append(
            ApprovalRequested(
                request_id=request_id,
                kind=approval_kind(tool_name),
                title=str(prompt),
                detail="" if reason == prompt else reason,
                input=tool_input,
                reason="" if reason == prompt else reason,
                session_scope=suppress is not True,
                mcp_server=server,
                mcp_tool=tool,
            )
        )
        return events

    def _result(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate a ``result`` message; a result before an open steer is held.

        Args:
            record: The ``result`` message.

        Returns:
            The final usage and the turn's end, or only the usage while a steer is open.
        """
        events: list[ProviderEvent] = []
        model_usage = record.get("modelUsage")
        if isinstance(model_usage, dict):
            windows = [_int(item.get("contextWindow")) for item in model_usage.values() if isinstance(item, dict)]
            self._context_window = max(windows, default=0) or self._context_window
        cost = record.get("total_cost_usd")
        cost_usd = float(cost) if isinstance(cost, int | float) else None
        if self._last_usage:
            events.append(self._usage_event(self._last_usage, cost_usd))
        elif isinstance(record.get("usage"), dict):
            events.append(self._usage_event(record["usage"], cost_usd))
        if self._interrupted:
            return [*events, TurnCompleted(resume_id=self._session_id, stop_reason="interrupted")]
        if record.get("is_error") or record.get("subtype") != "success":
            errors = record.get("errors")
            text = record.get("result") or (errors[0] if isinstance(errors, list) and errors else None)
            return [
                *events,
                TurnCompleted(
                    resume_id=self._session_id,
                    stop_reason="error",
                    error=str(text or record.get("subtype") or "error"),
                ),
            ]
        echoed = record.get("user_message_uuids")
        echoed = [item for item in echoed if isinstance(item, str)] if isinstance(echoed, list) else []
        if isinstance(record.get("user_message_uuid"), str):
            echoed.append(record["user_message_uuid"])
        self._steers.difference_update(echoed)
        done = TurnCompleted(resume_id=self._session_id)
        if self._steers and echoed:
            # The CLI answers the queued steer in a second result; hold this one until then.
            self._held = done
            return events
        return [*events, done]


class ClaudeCodeProviderFactory:
    """The module's ``PROVIDER``: finds ``claude``, lists its models and creates sessions."""

    provider_id = PROVIDER_ID
    label = "Claude Code"
    binary = "claude"
    capabilities = frozenset(
        {
            "attachments",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "plan_mode",
            "rollback",
            "steer",
            "stop_subagent",
            "user_input",
        }
    )

    def available(self) -> bool:
        """Return whether ``claude`` is on this host.

        Returns:
            Whether the binary is found.
        """
        return find_claude() is not None

    async def list_models(self) -> list[ProviderModel]:
        """List the bundled model catalog, as T3's ``BUNDLED_CLAUDE_MODEL_CATALOG`` does.

        Returns:
            One row per ``claude-code/<id>`` model, in the CLI's picker order.
        """
        return [
            ProviderModel(id=CLI_MODELS["claude"][slug], label=label) for slug, label in CLI_LABELS["claude"].items()
        ]

    def create(self) -> ClaudeCodeSession:
        """Return a new session.

        Returns:
            The session.
        """
        return ClaudeCodeSession()


PROVIDER = ClaudeCodeProviderFactory()
