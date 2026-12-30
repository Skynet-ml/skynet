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
import atexit
import base64
import codecs
import contextlib
import difflib
import json
import logging
import math
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from textwrap import shorten
from typing import Any, Literal

from core.async_tasks import log_failure
from core.config import settings
from core.local import claude_messages, claude_policy, cli_accounts, cli_quota, cli_settings, tool_images
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import (
    USER_AWAY,
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    ContextCompacted,
    ContextCompacting,
    ContextItem,
    FileChange,
    GoalUpdated,
    InputOption,
    InputQuestion,
    ModelOption,
    Notice,
    PlanStep,
    PlanUpdated,
    PromptSuggestions,
    ProposedPlan,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SessionTitled,
    SignedOutModels,
    SubagentOutcome,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolsListed,
    ToolStarted,
    TurnCompleted,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    mcp_name,
)
from core.local.chat_providers.context_split import row_items, shown_path
from core.local.chat_providers.elicitation import CANCEL, elicitation_input
from core.local.chat_providers.kept_clis import (
    LOST_CHAT_REWOUND,
    LOST_CLI_CLOSED,
    LOST_SETTINGS_CHANGED,
    LOST_SIGNED_OUT,
    LOST_TIME_LIMIT,
    LOST_TOO_MANY,
    LOST_TURN_ENDED,
    KeptCli,
    kill_cli,
    open_calls,
    stop_cli,
)
from core.local.claude_chrome import mac_signed_in
from core.local.claude_code import claude_env, cli_argv, find_claude
from core.local.cli_catalog import (
    CLAUDE_EFFORTS,
    CLAUDE_INITIALIZE,
    CLAUDE_LIST_ARGS,
    CLI_LABELS,
    CLI_MODELS,
    ClaudeModel,
    cli_fast,
    parse_claude_catalog,
    parse_claude_models,
)
from core.local.cli_commands import CliCommand, clean
from core.local.cli_login_folders import claude_login_token
from core.platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from core.service_gateway.agents.local_command_runner import STOPPED_BY_USER

logger = logging.getLogger(__name__)

PROVIDER_ID = "claude-code"
# What the Agent SDK sets for ``enableFileCheckpointing``: the CLI saves each file before an edit, so a rewind can
# restore it.
FILE_CHECKPOINTS = {"CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING": "true"}

# T3 permissionModeForClaudeRuntimePolicy, for the four runtime modes.
PERMISSION_MODES: dict[ChatMode, str] = {
    ChatMode.SUPERVISED: "default",
    ChatMode.AUTO_ACCEPT_EDITS: "acceptEdits",
    ChatMode.AUTO: "auto",
    ChatMode.FULL_ACCESS: "bypassPermissions",
}

# Claude Code's code mode: the tool that runs a script, and how the ids of the script's own calls start.
_SCRIPT_TOOL = "REPL"
_NESTED_IDS = ("repl_", "toolu_cc_")
_NO_RESULT = "Claude Code did not report a result for this call."

# T3 CLAUDE_T3_MCP_TOOL_TIMEOUT_MS: an approval can wait far past Claude's 60 s default.
_MCP_TOOL_TIMEOUT_MS = 65 * 60 * 1000
# A tool result line can be megabytes; asyncio's 64 KiB default would break the stream.
_LINE_LIMIT = 64 * 1024 * 1024
_STDERR_TAIL_LINES = 20
_TERM_GRACE_SECONDS = 2.0
_AUTH_STATUS_SECONDS = 5.0
# Shorter than the registry's limit for the whole list, so a slow CLI still gives the catalog file's models.
_MODEL_LIST_SECONDS = 14.0
_MODEL_LIST_CACHE_SECONDS = 30 * 60.0
# A read that got no answer is tried again soon.
_MODEL_LIST_RETRY_SECONDS = 2 * 60.0
# Reasons why Claude skipped a compaction. The turn goes on, so they are not errors.
_SKIPPED_COMPACTIONS = frozenset({"aborted", "too_few_groups"})
# T3 ClaudeAdapter.stopSubagent waits this long for the task's native outcome.
_SUBAGENT_STOP_SECONDS = 2.0
# T3 claudeTaskOutcome: a ``task_notification`` status as the subagent's outcome.
_TASK_OUTCOMES: dict[str, SubagentOutcome] = {
    "completed": "completed",
    "stopped": "cancelled",
    "killed": "cancelled",
    "failed": "failed",
}
# How the CLI's summary of a background shell command starts, and the exit code that it names.
_SHELL_SUMMARY = "Background command "
_SUMMARY_EXIT_CODE = re.compile(r"exit code (-?\d+)")
# The newest text that an end keeps, as Skynet's own commands keep it.
_END_OUTPUT_CHARS = 2_000
# The most text that a background subagent's report keeps: the limit of Skynet's own tool results.
_REPORT_CHARS = 40_000
# The same reasons in the notice about a lost reply, for each reason that can end a CLI that owes one.
_LOST_REPLY = {
    LOST_CLI_CLOSED: "Claude Code closed.",
    LOST_TIME_LIMIT: "Claude Code reached its time limit.",
    LOST_TOO_MANY: "Too many chats kept Claude Code open.",
    LOST_SIGNED_OUT: "The account was signed out.",
    LOST_SETTINGS_CHANGED: "The settings changed.",
    LOST_CHAT_REWOUND: "The chat went back.",
    STOPPED_BY_USER: "You cancelled its scheduled prompts.",
}
# The CLI sends prompt_suggestion after the result; a CLI that never sends one must not hold the turn.
_SUGGESTION_WAIT_SECONDS = 10.0
# Claude Desktop names a new session with the CLI's ``generate_session_title``: it sends the first
# message's first 2000 UTF-16 units and waits 15 s for the title.
_TITLE_INPUT_UNITS = 2000
_TITLE_WAIT_SECONDS = 15.0
# Claude Desktop's spare: dropped after 10 min, no new spare after 3 failures in 10 min, and a
# claim that waits 10 s at most.
_SPARE_TTL_SECONDS = 600.0
_SPARE_MISS_LIMIT = 3
_SPARE_MISS_WINDOW_SECONDS = 600.0
_SPARE_CLAIM_SECONDS = 10.0
# A kept CLI must take the new MCP server within 10 s.
_LIVE_REUSE_SECONDS = 10.0
# A kept CLI never reaches stdin EOF, so the turn waits this long for the prompt_suggestion
# that the CLI sends about 1 s after its result, not the full suggestion wait.
_LIVE_SUGGESTION_SECONDS = 2.0
# Stands in for the private MCP file in a kept CLI's start key: each turn writes a new one.
_LIVE_MCP_PATH = Path("mcp.json")
# T3 ClaudeTaskOutputTail: poll interval, find attempts and the first-read cap.
_TAIL_POLL_SECONDS = 0.25
_TAIL_FIND_ATTEMPTS = 40
_TAIL_MAX_BYTES = 256 * 1024
# How long the model API may send nothing after a request before the turn ends (T3).
_API_SILENCE_SECONDS = 10 * 60.0
# A message that the user sends while a command or subagent runs moves that call to the background (T3), so the
# model reads the message now. The call must run for some seconds, and the CLI can refuse for some time.
_MOVABLE_TOOLS = frozenset({"Bash", "PowerShell", "Task", "Agent"})
_MOVE_AFTER_SECONDS = 3.0
_MOVE_RETRY_SECONDS = 1.0
_MOVE_GIVE_UP_SECONDS = 15.0
_SCHEDULE_TOOLS = frozenset({"CronCreate", "ScheduleWakeup"})
# A schedule can fire a little before its time, and later when the CLI is busy then.
_SCHEDULE_EARLY_SECONDS = 120.0
_SCHEDULE_LATE_SECONDS = 15 * 60.0
# Claude Code ends a prompt that repeats after seven days.
_SCHEDULE_DAYS_SECONDS = 7 * 24 * 60 * 60.0
# How many messages of its session a chat knows, and how much of the transcript's end is read to find one.
_KNOWN_MESSAGES = 400
_TRANSCRIPT_ENDS = (16 * 1024, 2 * 1024 * 1024, 32 * 1024 * 1024)
# The notices that a session already gave, as session id and text.
_told: deque[tuple[str, str]] = deque(maxlen=1000)
# How long a finished turn waits for the ``get_context_usage`` answer (SKY-1334).
_CONTEXT_USAGE_WAIT_SECONDS = 3.0
# The CLI binaries that let :data:`_CONTEXT_TIMEOUTS_TO_SILENCE` ``get_context_usage`` waits in a row run out.
# A CLI version that does not answer never will, and each cold start is a new session object, so the
# provider remembers it by binary (SKY-1334). One slow answer on a busy machine does not silence it.
_CONTEXT_TIMEOUTS_TO_SILENCE = 2
# How long a silenced binary stays silent. Only a kept CLI can answer late, so a binary whose chats
# all cold start would stay silent until a restart; after this time one request is tried again.
_CONTEXT_SILENCE_SECONDS = 10 * 60.0
# The silenced binaries, with the ``time.monotonic()`` of their silence.
_silent_context_binaries: dict[str, float] = {}
# The waits in a row that ran out, by binary.
_context_timeouts: dict[str, int] = {}
# The timed-out request ids, with their binary: a late answer to one shows the CLI does answer.
_late_context_requests: dict[str, str] = {}
# Claude Code's context categories that match Skynet's row ids, by the category's id and, for
# an older CLI without ids, by its name. Any other category keeps its own snake_case name.
_CONTEXT_ROW_IDS = {
    "system_prompt": "system_prompt",
    "system_tools": "builtin_tools",
    "mcp_tools": "connector_tools",
    "mcp_instructions": "connector_instructions",
    "mcp_server_instructions": "connector_instructions",
    "custom_agents": "custom_agents",
    "skills": "skills",
    "memory_files": "memory_files",
    "messages": "messages",
}
# The room left in the window, not a part of the context.
_CONTEXT_FREE_SPACE = "free_space"
_CONTEXT_BUFFERS = frozenset({"autocompact_buffer", "compact_buffer"})
# T3 sends PDFs as document blocks only up to the API's request size.
_PDF_MAX_BYTES = 20 * 1024 * 1024
# The API refuses a request over 32 MB or 100 PDF pages, and each later turn sends the files again.
_FILES_MAX_BYTES = 28 * 1024 * 1024
_PDF_MAX_PAGES = 100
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
# A CLI at its limit ends its turn at once. One that still runs after this time waits for the reset.
_USAGE_LIMIT_GRACE_SECONDS = 5.0
_OVERAGE_INCLUDED = "seven_day_overage_included"
# These stop one model; the account still works with the other ones.
# The other models always think, so T3's manifest gives the switch only to these.
_OPTIONAL_THINKING = re.compile(r"haiku-4-5")
_THINKING = (ModelOption("thinking", "Thinking", default=True),)
_MODEL_WINDOWS = frozenset({"seven_day_opus", "seven_day_sonnet", _OVERAGE_INCLUDED})
_INTERRUPT_MARKERS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")
_CANCELLED = "User cancelled tool execution."
# The levels ``claude --effort`` takes; it runs one that a model lacks at the nearest level.
_EFFORTS = CLAUDE_EFFORTS
# These models have no xhigh level (T3 ``model-manifest.json``).
_NO_XHIGH = frozenset({"anthropic/claude-opus-4.5", "anthropic/claude-opus-4.6", "anthropic/claude-sonnet-4.6"})
_PLAN_CAPTURED = (
    "The client captured your proposed plan. Stop here and wait for the user's feedback or implementation "
    "request in a later turn."
)
# How Claude Code words a prompt that a hook of the user did not let through.
_HOOK_BLOCK = re.compile(r"operation (blocked|stopped) by hook", re.IGNORECASE)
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
_TASK_TOOLS = ("TaskCreate", "TaskUpdate")
_TASK_CREATED = re.compile(r"Task #(\S+) created successfully: (.+)", re.DOTALL)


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


def _row_title(tool_name: str, tool_input: Any) -> str:
    """Return the short detail of a tool row, which already shows the tool's own label.

    Args:
        tool_name: The tool's name.
        tool_input: The tool's input.

    Returns:
        The call's description, command, path, pattern or address; or ``""`` when the input has none.
    """
    if not isinstance(tool_input, dict) or tool_name == "TodoWrite":
        return ""
    if tool_name == "TaskCreate":
        # The description is the whole task; the subject is its title.
        return str(tool_input.get("subject") or "").strip()[:400]
    for key in ("description", "command", "file_path", "notebook_path", "path", "pattern", "query", "url", "skill"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:400]
    return ""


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
    decision: ApprovalDecision,
    tool_name: str,
    tool_input: Any,
    tool_use_id: str | None,
    suggestions: Any,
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


def _is_bypass_removal_check(tool_name: str, request: dict[str, Any], reason: str) -> bool:
    """Tell whether a Full access Bash ask is Claude's own removal safety check (T3 canUseTool).

    Args:
        tool_name: The CLI's tool name.
        request: The ``can_use_tool`` request.
        reason: The cleaned ``decision_reason``.

    Returns:
        Whether to deny the call with T3's safety message instead of asking the user.
    """
    return (
        tool_name == "Bash"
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


def _bypass_reply(request: dict[str, Any]) -> dict[str, Any] | None:
    """Deny a dangerous removal that the CLI stops in its bypass mode (T3 ``requiresClaudeApproval``).

    The CLI answers the calls that its mode allows. A request that it still sends needs a person, also in
    bypass mode, and after the model left that mode by itself (``EnterPlanMode``).

    Args:
        request: The ``can_use_tool`` request.

    Returns:
        The reply for the CLI, or ``None`` when a turn or the user must answer.
    """
    tool_name = str(request.get("tool_name") or "")
    tool_use_id = request.get("tool_use_id")
    tool_use = {} if tool_use_id is None else {"toolUseID": tool_use_id}
    reason = _strip_vt(request.get("decision_reason"))
    if _is_bypass_removal_check(tool_name, request, reason):
        return {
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
        }
    return None


def _automatic_answer(request_id: str, request: dict[str, Any]) -> dict[str, Any] | None:
    """Answer a control request that no turn and no user can answer.

    Args:
        request_id: The request's id.
        request: The control request body.

    Returns:
        The control response for the CLI, or ``None`` for a ``can_use_tool`` request.
    """
    subtype = request.get("subtype")
    if subtype == "can_use_tool":
        return None
    if subtype == "elicitation":
        # Not ``decline``, which tells the MCP server that the user said no.
        response = {"subtype": "success", "request_id": request_id, "response": CANCEL}
    else:
        error = f"Unsupported control request subtype: {subtype}"
        response = {"subtype": "error", "request_id": request_id, "error": error}
    return {"type": "control_response", "response": response}


def _between_turns_answer(line: bytes, full_access: bool, wakes: bool) -> dict[str, Any] | None:
    """Answer a request that a kept CLI writes between turns, as a background subagent does.

    Args:
        line: One line of the CLI's stdout.
        full_access: Whether the CLI is in its bypass mode.
        wakes: Whether a wake turn can show the request to the user. Without one, an ask gets a decline.

    Returns:
        The control response for the CLI, or ``None`` when the line is no request to the host, or one that
        the user must answer (:func:`_is_request`).
    """
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("type") != "control_request":
        return None
    raw_request = record.get("request")
    request: dict[str, Any] = raw_request if isinstance(raw_request, dict) else {}
    request_id = str(record.get("request_id") or "")
    if wakes and request.get("subtype") == "elicitation" and elicitation_input(request) is not None:
        return None
    answer = _automatic_answer(request_id, request)
    if answer is not None:
        return answer
    reply = _bypass_reply(request) if full_access else None
    if reply is None:
        if wakes:
            return None
        tool_use_id = request.get("tool_use_id")
        tool_use = {} if tool_use_id is None else {"toolUseID": tool_use_id}
        reply = {"behavior": "deny", "message": USER_AWAY, **tool_use}
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": reply},
    }


def _tool_result_text(content: Any) -> str:
    """Flatten a ``tool_result`` block's content to text.

    Args:
        content: A string or a list of content blocks.

    Returns:
        The text parts and the names of the tools that a tool search found, joined by newlines.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        keys = {"text": "text", "tool_reference": "tool_name"}
        return "\n".join(
            str(block.get(keys[block["type"]], ""))
            for block in content
            if isinstance(block, dict) and block.get("type") in keys
        )
    return "" if content is None else json.dumps(content, default=str)


def _server_result_text(content: Any) -> str:
    """Read the result of a tool that Claude's own servers ran.

    Args:
        content: The ``content`` of a ``*_tool_result`` block in an assistant message.

    Returns:
        The text, or a web search's links in the form of the ``WebSearch`` tool.
    """
    if isinstance(content, dict):
        text = content.get("text") or content.get("stdout") or content.get("error_code")
        return text if isinstance(text, str) else json.dumps(content, default=str)
    links = [
        {"title": block.get("title"), "url": block.get("url")}
        for block in (content if isinstance(content, list) else [])
        if isinstance(block, dict) and block.get("type") == "web_search_result"
    ]
    return f"Links: {json.dumps(links)}" if links else _tool_result_text(content)


def user_input_questions(tool_input: Any) -> tuple[InputQuestion, ...]:
    """Read ``AskUserQuestion``'s questions (T3 ``claudeUserInputQuestions``).

    Args:
        tool_input: The tool's input.

    Returns:
        The questions with a non-empty text; each question's id is its text.
    """
    raw = tool_input.get("questions") if isinstance(tool_input, dict) else None
    questions: list[InputQuestion] = []
    for item in raw if isinstance(raw, list) else []:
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
                header=header.strip() if isinstance(header, str) else "",
                options=tuple(options),
                multi_select=item.get("multiSelect") is True,
            )
        )
    return tuple(questions)


def _plan_step(text: str, status: Any, active_form: Any) -> PlanStep:
    """Build one step of the to-do list from Claude's fields.

    Args:
        text: The step's text.
        status: Claude's status; an unknown one is ``pending``.
        active_form: The text shown while the step runs, if any.

    Returns:
        The step.
    """
    return PlanStep(
        step=text.strip(),
        active_form=active_form.strip() if isinstance(active_form, str) else "",
        status="completed" if status == "completed" else "in_progress" if status == "in_progress" else "pending",
    )


def _saved_tasks(folder: Path) -> dict[str, PlanStep]:
    """Read the task list that the CLI keeps for a session, one ``<id>.json`` for each task.

    A turn sees only its own ``TaskCreate`` calls, so the tasks of earlier turns come from here.

    Args:
        folder: The list's folder.

    Returns:
        The steps by task id, in the order of the ids; empty when there is no list.
    """
    tasks: dict[str, PlanStep] = {}
    paths = [path for path in folder.glob("*.json") if path.stem.isdigit()]
    for path in sorted(paths, key=lambda item: int(item.stem)):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict) or not isinstance(row.get("subject"), str) or not row["subject"].strip():
            continue
        # The CLI keeps rows of its own in the list and hides them from its user too.
        if isinstance(row.get("metadata"), dict) and row["metadata"].get("_internal"):
            continue
        tasks[path.stem] = _plan_step(row["subject"], row.get("status"), row.get("activeForm"))
    return tasks


def _apply_task(
    tasks: dict[str, PlanStep], name: str, tool_input: dict[str, Any], detail: Any, text: str
) -> PlanUpdated | None:
    """Apply the result of a ``TaskCreate`` or ``TaskUpdate`` call to the to-do list, as T3 does.

    Args:
        tasks: The steps by task id; changed in place.
        name: The tool.
        tool_input: The call's input.
        detail: The CLI's ``tool_use_result``, if any.
        text: The result's text.

    Returns:
        The whole list, or ``None`` when the call changed no known task.
    """
    fields: dict[str, Any] = detail if isinstance(detail, dict) else {}
    if name == "TaskCreate":
        created = fields.get("task")
        said = _TASK_CREATED.match(text)
        task_id = created.get("id") if isinstance(created, dict) else said and said[1]
        subject = tool_input.get("subject") or (said and said[2])
        if not task_id or not isinstance(subject, str) or not subject.strip():
            return None
        tasks[str(task_id)] = _plan_step(subject, "pending", tool_input.get("activeForm"))
        return PlanUpdated(steps=tuple(tasks.values()))
    done = fields["success"] is True if "success" in fields else text.startswith("Updated task #")
    task_id = str(tool_input.get("taskId") or fields.get("taskId") or "")
    if not done or not task_id:
        return None
    if tool_input.get("status") == "deleted":
        tasks.pop(task_id, None)
        return PlanUpdated(steps=tuple(tasks.values()))
    old = tasks.get(task_id)
    if old is None:
        return None
    subject = tool_input.get("subject")
    tasks[task_id] = _plan_step(
        subject if isinstance(subject, str) and subject.strip() else old.step,
        tool_input.get("status") or old.status,
        tool_input.get("activeForm") or old.active_form,
    )
    return PlanUpdated(steps=tuple(tasks.values()))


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
        steps.append(_plan_step(todo["content"], todo.get("status"), todo.get("activeForm")))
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
    return f"Claude {window}usage limit reached." + (f" It resets in {wait}." if wait else "")


def _int(value: Any) -> int:
    """Read a token count.

    Args:
        value: A CLI field.

    Returns:
        The integer, or 0.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _optional_int(value: Any) -> int | None:
    """Read a count that may be missing.

    Args:
        value: A CLI field.

    Returns:
        The integer, or ``None`` when the field is not an integer.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _context_rows(categories: Any) -> tuple[tuple[tuple[str, int], ...], int | None]:
    """Map the categories of a ``get_context_usage`` answer to context rows.

    Args:
        categories: The answer's ``categories``: ``{id?, name, tokens, isDeferred?}`` items.

    Returns:
        The ``(id, tokens)`` rows in the CLI's order, one row for each id,
        and the autocompact buffer's tokens, or ``None`` when absent.
    """
    rows: dict[str, int] = {}
    buffer_tokens = None
    for category in categories if isinstance(categories, list) else []:
        if not isinstance(category, dict) or category.get("isDeferred"):
            continue
        name, tokens = category.get("name"), _optional_int(category.get("tokens"))
        if not isinstance(name, str) or tokens is None:
            continue
        label = category_id if isinstance(category_id := category.get("id"), str) else name
        key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        if key == _CONTEXT_FREE_SPACE:
            continue
        if key in _CONTEXT_BUFFERS:
            buffer_tokens = tokens
            continue
        row_id = _CONTEXT_ROW_IDS.get(key, key)
        if row_id:
            rows[row_id] = rows.get(row_id, 0) + tokens
    return tuple(rows.items()), buffer_tokens


def _context_items(answer: dict[str, Any], cwd: Path) -> dict[str, list[ContextItem]]:
    """Read the parts of each context row from a ``get_context_usage`` answer.

    Args:
        answer: The CLI's answer; an older CLI leaves some lists out.
        cwd: The chat's folder.

    Returns:
        The items by row id. A tool that the CLI holds back until it is needed is no item.
    """

    def listed(value: Any, name_key: str) -> list[tuple[dict[str, Any], str, int]]:
        """Read the well-formed entries of one of the answer's lists.

        Args:
            value: The list.
            name_key: The field with the entry's name.

        Returns:
            Each entry with its name and tokens.
        """
        return [
            (entry, name, tokens)
            for entry in (value if isinstance(value, list) else [])
            if isinstance(entry, dict)
            and entry.get("isLoaded") is not False
            and isinstance(name := entry.get(name_key), str)
            and name
            and (tokens := _optional_int(entry.get("tokens"))) is not None
        ]

    skills = answer.get("skills")
    frontmatter = skills.get("skillFrontmatter") if isinstance(skills, dict) else None
    builtin = {
        name: ContextItem(name, tokens)
        for key in ("deferredBuiltinTools", "systemTools")
        for _, name, tokens in listed(answer.get(key), "name")
    }
    raw = answer.get("messageBreakdown")
    breakdown = {key: _optional_int(value) or 0 for key, value in raw.items()} if isinstance(raw, dict) else {}
    return {
        "builtin_tools": list(builtin.values()),
        "connector_tools": [
            ContextItem(mcp_name(name)[1] or name, tokens, str(entry.get("serverName") or mcp_name(name)[0]))
            for entry, name, tokens in listed(answer.get("mcpTools"), "name")
        ],
        "connector_instructions": [
            ContextItem(name, tokens) for _, name, tokens in listed(answer.get("mcpInstructions"), "serverName")
        ],
        "custom_agents": [ContextItem(name, tokens) for _, name, tokens in listed(answer.get("agents"), "agentType")],
        "skills": [ContextItem(name, tokens) for _, name, tokens in listed(frontmatter, "name")],
        "memory_files": [
            ContextItem(shown_path(path, cwd), tokens) for _, path, tokens in listed(answer.get("memoryFiles"), "path")
        ],
        "messages": [
            ContextItem("user", breakdown.get("userMessageTokens", 0)),
            # A tool call is text that the model wrote.
            ContextItem("assistant", breakdown.get("assistantMessageTokens", 0) + breakdown.get("toolCallTokens", 0)),
            ContextItem("tool_results", breakdown.get("toolResultTokens", 0)),
            ContextItem("attachments", breakdown.get("attachmentTokens", 0)),
        ],
    }


def _token_usage(usage: dict[str, Any]) -> tuple[int, int, int, int]:
    """Read one API call's token counts (T3 ``claudeUsageSnapshot``).

    Args:
        usage: A message's ``usage``.

    Returns:
        Input tokens (with cache reads and writes), cached input tokens, output tokens
        and cache writes.
    """
    iterations = usage.get("iterations")
    if isinstance(iterations, list):
        messages = [item for item in iterations if isinstance(item, dict) and item.get("type") == "message"]
        if messages:
            usage = messages[-1]
    cached = _int(usage.get("cache_read_input_tokens"))
    writes = _int(usage.get("cache_creation_input_tokens"))
    total_input = _int(usage.get("input_tokens")) + writes + cached
    return total_input, cached, _int(usage.get("output_tokens")), writes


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
        Image and PDF blocks, then one text block that lists every attachment's path. A file that does not
        fit in the request, or a PDF that cannot be read, has only its path.
    """
    blocks: list[dict[str, Any]] = []
    text = prompt
    bytes_left, pages_left = _FILES_MAX_BYTES, _PDF_MAX_PAGES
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
        size = 4 * math.ceil(len(data) / 3) + 128
        if size > bytes_left:
            continue
        if attachment.mime_type == "application/pdf":
            pages = claude_messages.pdf_pages(data) if len(data) <= _PDF_MAX_BYTES else 0
            if not 0 < pages <= pages_left:
                continue
            pages_left -= pages
        bytes_left -= size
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


# Where an organization's managed settings live on a Mac.
_MANAGED_SETTINGS_DIR = claude_policy.MANAGED_FOLDER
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


def _changed_elsewhere(env: dict[str, str], session_id: str, cwd: Path, known: set[str]) -> bool:
    """Tell whether another process, such as the user's own terminal, wrote to a session after its kept CLI.

    The kept CLI holds the session in memory, so it would answer without those messages.

    Args:
        env: The CLI's environment.
        session_id: The session.
        cwd: The chat's folder.
        known: The ids of the messages that this chat sent or read.

    Returns:
        Whether it did. A transcript that shows no known message does not tell, so it counts as unchanged.
    """
    path = _transcript_path(env, session_id, cwd)
    if path is None or not known:
        return False
    for size in _TRANSCRIPT_ENDS:
        try:
            with path.open("rb") as handle:
                length = handle.seek(0, os.SEEK_END)
                handle.seek(max(0, length - size))
                lines = handle.read(size).splitlines()
        except OSError:
            return False
        rows: list[dict[str, Any]] = []
        for line in lines:
            # The first line can be cut.
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
        others = claude_messages.written_by_others(rows, known)
        if others is not None:
            return _before_trailing_aborts(others) > 0
        if length <= size:
            break
    return False


def _tell_once(session_id: str | None, message: str) -> list[ProviderEvent]:
    """Give a warning the first time that a session has it.

    Args:
        session_id: The CLI's session id.
        message: The warning.

    Returns:
        The notice, or nothing when the session gave it before.
    """
    key = (session_id or "", message)
    if key in _told:
        return []
    _told.append(key)
    return [Notice(level="warning", message=message)]


def _task_output_root(env: dict[str, str]) -> Path:
    """Return the folder where the CLI writes task output files (T3 ``claudeTaskOutputRoot``).

    Args:
        env: The CLI's environment.

    Returns:
        ``<tmp>/claude-<uid>``; ``<tmp>/claude`` on Windows, which has no user number.
    """
    if IS_WINDOWS:
        return Path(env.get("CLAUDE_CODE_TMPDIR") or env.get("TEMP") or tempfile.gettempdir()) / "claude"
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


def _code_mode(config: SessionConfig) -> bool:
    """Tell whether Skynet turns Claude Code's code mode on for a chat.

    Args:
        config: The turn's settings.

    Returns:
        Whether the switch is on and the chat is not in Auto mode.
    """
    # In auto mode Claude's classifier reviews a script's code once and none of its calls, so a path that the
    # script computes gets no review. The other modes ask for each call.
    return config.code_mode and config.mode is not ChatMode.AUTO


def _thinks(config: SessionConfig) -> bool:
    """Tell whether a turn's model may think.

    Args:
        config: The session config.

    Returns:
        ``False`` only when the user turned thinking off on a model that can work without it (T3 ``thinking``).
    """
    return config.options.picked("thinking") is not False or not _OPTIONAL_THINKING.search(config.model or "")


def claude_settings(config: SessionConfig) -> dict[str, Any]:
    """Build the ``--settings`` flag settings (T3 ``claudeFlagSettings``).

    Args:
        config: The session config.

    Returns:
        The fast mode, thinking-summary, code mode and auto-compact settings.
    """
    code_mode = _code_mode(config)
    compact = cli_settings.value_for("claude-code", "autoCompactTokens")
    env = {
        **({"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"} if code_mode else {}),
        # The variable outranks the setting, so one from the user's own settings file would win without it.
        **({"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(int(compact))} if compact else {}),
    }
    return {
        # Off is not sent, so the user's own Claude settings decide.
        **({"fastMode": True} if config.options.fast_mode else {}),
        "showThinkingSummaries": True,
        # On is not sent, so the user's own Claude settings decide.
        **({} if _thinks(config) else {"alwaysThinkingEnabled": False}),
        **({"autoCompactWindow": int(compact)} if compact else {}),
        **({"env": env} if env else {}),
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
                # The first turn waits for the server. The server itself marks the
                # tools that Claude's tool search loads on demand.
                "alwaysLoad": True,
            }
        }
    }


def claude_argv(
    binary: str,
    config: SessionConfig,
    mcp_config_path: Path | None,
    resume_id: str | None = None,
    resume_at: str | None = None,
) -> list[str]:
    """Build the argv the Agent SDK builds for T3's chat query.

    Args:
        binary: The ``claude`` binary.
        config: The session config.
        mcp_config_path: The private file that holds ``mcp_config(config)``, or ``None`` for a
            spare: it gets the MCP server and the system prompt at its claim.
        resume_id: The session to resume, if any.
        resume_at: The message to resume at after a rollback, if any.

    Returns:
        The argv.
    """
    plan = config.interaction_mode == "plan"
    permission_mode = "plan" if plan else PERMISSION_MODES[config.mode]
    settings = claude_settings(config)
    folders = [
        folder for folder in cli_settings.value_for("claude-code", "extraFolders") or [] if Path(folder).is_dir()
    ]
    return [
        binary,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--input-format",
        "stream-json",
        # T3 requests summarized adaptive thinking.
        *(["--thinking=adaptive", "--thinking-display", "summarized"] if _thinks(config) else []),
        *(["--effort", config.options.effort] if config.options.effort in _EFFORTS else []),
        *(["--settings", json.dumps(settings)] if settings else []),
        *(["--model", config.model] if config.model else []),
        "--permission-prompt-tool=stdio",
        *(["--resume", resume_id] if resume_id else []),
        *(["--resume-session-at", resume_at] if resume_id and resume_at else []),
        *(["--fork-session"] if resume_id and config.fork else []),
        # T3 pre-approves its own MCP tools; the user's servers keep their native prompts.
        "--allowedTools",
        f"mcp__{config.mcp.name}__*",
        *(["--mcp-config", str(mcp_config_path)] if mcp_config_path else ["--await-claim"]),
        *(argument for folder in folders for argument in ("--add-dir", folder)),
        # A flag must come after these: the last one can take any number of values.
        *cli_settings.launch_flags("claude-code"),
        "--permission-mode",
        permission_mode,
        *(["--allow-dangerously-skip-permissions"] if permission_mode == "bypassPermissions" else []),
        "--include-partial-messages",
        *(["--prompt-suggestions", "true"] if config.prompt_suggestions else []),
        *(["--append-system-prompt", config.system_prompt] if config.system_prompt and mcp_config_path else []),
    ]


def title_input(message: str) -> str:
    """Cut a chat's first message to the text Claude Desktop sends to ``generate_session_title``.

    Claude Desktop trims the message and keeps its first 2000 UTF-16 code units. It drops a
    high surrogate that the cut leaves alone at the end.

    Args:
        message: The chat's first message.

    Returns:
        The title request's ``description``; empty when the message is blank.
    """
    units = message.strip().encode("utf-16-le")[: 2 * _TITLE_INPUT_UNITS]
    return units.decode("utf-16-le", errors="ignore")


@dataclass
class _Spare:
    """A parked ``claude --await-claim`` that waits for a new chat's first message."""

    key: tuple[Any, ...]
    proc: asyncio.subprocess.Process
    home: tempfile.TemporaryDirectory[str]
    loop: asyncio.AbstractEventLoop
    born: float
    account: str = ""


_spare: _Spare | None = None
_spare_misses: deque[float] = deque()
_spare_lock = asyncio.Lock()


def _spare_key(binary: str, config: SessionConfig, env: dict[str, str]) -> tuple[Any, ...]:
    """Return what a spare must share with a turn to serve it.

    Claude Desktop binds the folder, the system prompt and the MCP servers at the claim; every
    other start option must match.

    Args:
        binary: The ``claude`` binary.
        config: The turn's config.
        env: The CLI's environment.

    Returns:
        The spare's argv and environment.
    """
    return (tuple(claude_argv(binary, config, None)), tuple(sorted(env.items())))


def _spare_live(spare: _Spare) -> bool:
    """Tell whether a spare can still be claimed in this event loop.

    Args:
        spare: The spare.

    Returns:
        Whether its process runs, its TTL holds and it belongs to the running loop.
    """
    return (
        spare.proc.returncode is None
        and time.monotonic() - spare.born < _SPARE_TTL_SECONDS
        and spare.loop is asyncio.get_running_loop()
    )


def _remove_home(home: tempfile.TemporaryDirectory[str]) -> None:
    """Remove a stopped CLI's folder; a failure must not keep the next CLI up.

    Args:
        home: The folder.
    """
    try:
        home.cleanup()
    except OSError:
        logger.exception("The folder of a stopped Claude Code was not removed")


async def _drop_spare(spare: _Spare) -> None:
    """Kill a spare's process group and remove its folder.

    Args:
        spare: The spare.
    """
    if spare.proc.returncode is None:
        if spare.loop is asyncio.get_running_loop():
            await kill_cli(spare.proc)
        else:
            await asyncio.to_thread(kill_tree, spare.proc)
    _remove_home(spare.home)


def _expire_spare(spare: _Spare) -> None:
    """Drop a spare at its TTL, if nobody claimed or replaced it.

    Args:
        spare: The spare.
    """
    global _spare
    if _spare is spare:
        _spare = None
        if IS_WINDOWS:
            # ``taskkill`` takes a moment, and Windows removes no folder that a live process works in.
            task = asyncio.get_running_loop().create_task(_drop_spare(spare))
            kept_clis.closing.add(task)
            task.add_done_callback(kept_clis.closing.discard)
            task.add_done_callback(log_failure)
            return
        # The loop's child watcher reaps the killed process.
        kill_tree(spare.proc)
        _remove_home(spare.home)


async def prewarm(config: SessionConfig) -> bool:
    """Park one spare ``claude`` for the next new chat, as Claude Desktop does for a draft.

    A new prewarm replaces the old spare. The CLI's start-up then runs before the user sends,
    so the first message gets its title and reply about 3 s sooner.

    Args:
        config: The draft's config; its folder, system prompt and MCP server do not count.

    Returns:
        Whether a spare that fits the config is parked.
    """
    global _spare
    account = kept_clis.account_folder(PROVIDER_ID, config.env)
    generation = login_generation(account) if config.login_generation is None else config.login_generation
    binary = await asyncio.to_thread(find_claude)
    if binary is None:
        return False
    env = claude_env() | FILE_CHECKPOINTS | config.env
    key = _spare_key(binary, config, env)
    async with _spare_lock:
        if generation != login_generation(account):
            return False
        old = _spare
        if old is not None and old.key == key and _spare_live(old):
            return True
        _spare = None
        if old is not None:
            await _drop_spare(old)
        now = time.monotonic()
        while _spare_misses and now - _spare_misses[0] > _SPARE_MISS_WINDOW_SECONDS:
            _spare_misses.popleft()
        if len(_spare_misses) >= _SPARE_MISS_LIMIT:
            return False
        # A neutral folder: the claim moves the CLI to the chat's folder.
        home = tempfile.TemporaryDirectory(prefix="skynet-claude-spare-")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cli_argv(binary),
                *key[0][1:],
                cwd=home.name,
                env=env | {"CLAUDE_CODE_AWAIT_FIRST_MESSAGE": "1", "CLAUDE_CODE_SPARE_DEFER_ALL_MCP": "1"},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **new_group_kwargs(),
                limit=_LINE_LIMIT,
            )
        except OSError:
            home.cleanup()
            _spare_misses.append(now)
            return False
        kept_clis.record_cli(proc)
        loop = asyncio.get_running_loop()
        _spare = _Spare(key, proc, home, loop, now, account)
        loop.call_later(_SPARE_TTL_SECONDS, _expire_spare, _spare)
        return True


async def _take_spare(key: tuple[Any, ...]) -> _Spare | None:
    """Take the parked spare when it fits a turn; a spare that does not fit stays for the next draft.

    Args:
        key: The turn's ``_spare_key``.

    Returns:
        The spare, or ``None`` for a cold start.
    """
    global _spare
    async with _spare_lock:
        spare = _spare
        if spare is None or spare.key != key:
            return None
        _spare = None
    if _spare_live(spare):
        return spare
    await _drop_spare(spare)
    return None


def _note_context_answer(binary: str | None, request_id: object) -> None:
    """Clear a binary's timeouts when the CLI answers ``get_context_usage``, also too late (SKY-1334).

    Args:
        binary: The binary of the session that read the answer.
        request_id: The answer's request id.
    """
    late = _late_context_requests.pop(request_id, None) if isinstance(request_id, str) else None
    for name in {binary, late} - {None}:
        _context_timeouts.pop(name, None)
        _silent_context_binaries.pop(name, None)


def _note_context_timeout(binary: str | None, request_id: str) -> None:
    """Count a ``get_context_usage`` wait that ran out, and silence the binary after enough in a row.

    Args:
        binary: The CLI binary the session runs.
        request_id: The request that got no answer in time.
    """
    if binary is None:
        return
    _late_context_requests[request_id] = binary
    _context_timeouts[binary] = _context_timeouts.get(binary, 0) + 1
    if _context_timeouts[binary] >= _CONTEXT_TIMEOUTS_TO_SILENCE:
        _silent_context_binaries[binary] = time.monotonic()


def _context_silenced(binary: str | None) -> bool:
    """Tell whether a binary is still silenced; a silence that is over lets one request try again.

    Args:
        binary: The CLI binary the session runs.

    Returns:
        Whether the session must not send ``get_context_usage``.
    """
    since = _silent_context_binaries.get(binary) if binary is not None else None
    if binary is None or since is None:
        return False
    if time.monotonic() - since < _CONTEXT_SILENCE_SECONDS:
        return True
    del _silent_context_binaries[binary]
    # One more timeout silences the binary again, so a CLI that never answers costs one wait per period.
    _context_timeouts[binary] = _CONTEXT_TIMEOUTS_TO_SILENCE - 1
    return False


def _is_idle_output(line: bytes) -> bool:
    """Tell whether a stdout line is one that an idle kept CLI writes between turns.

    Args:
        line: One line of the CLI's stdout.

    Returns:
        Whether the line is a ``control_response``, a ``prompt_suggestion`` or
        a ``session_state_changed`` message whose state is ``idle``.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return False
    if not isinstance(record, dict):
        return False
    # The Agent SDK types (0.3.286) say that system messages such as task notifications, session state
    # changes and prompt suggestions can follow a result. Only the idle state change and the suggestion
    # are proven harmless: a task notification or a ``running`` state can start a turn by itself, and any
    # other line is not known to follow a result, so it counts as a stray turn and the next turn starts cold.
    if record.get("type") == "system":
        return record.get("subtype") == "session_state_changed" and record.get("state") == "idle"
    return record.get("type") in ("control_response", "prompt_suggestion")


_TASK_SUBTYPES = frozenset(
    ("task_started", "task_progress", "task_updated", "task_notification", "background_tasks_changed")
)


def _is_task_output(line: bytes) -> bool:
    """Tell whether a stdout line comes from background tasks and not from a new turn.

    Args:
        line: One line of the CLI's stdout.

    Returns:
        Whether the line is idle output, a task ``system`` message or a line of a subagent. A request
        to the host is none of them, whatever it names, because the CLI waits for its answer.
    """
    if _is_idle_output(line):
        return True
    try:
        record = json.loads(line)
    except ValueError:
        return False
    if not isinstance(record, dict):
        return False
    if record.get("type") == "control_request":
        return False
    if record.get("type") == "system" and record.get("subtype") in _TASK_SUBTYPES:
        return True
    # A subagent's own messages name the Agent call that started it; the main thread's do not.
    return bool(record.get("parent_tool_use_id"))


_TURN_TYPES = frozenset(("assistant", "user", "stream_event", "result"))


def _is_request(line: bytes) -> bool:
    """Tell whether a stdout line asks the host for something.

    Args:
        line: One line of the CLI's stdout.

    Returns:
        Whether the line is a ``control_request``.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return False
    return isinstance(record, dict) and record.get("type") == "control_request"


def _begins_turn(line: bytes) -> bool:
    """Tell whether a stdout line shows that a kept CLI works on a turn of its own.

    Args:
        line: One line of the CLI's stdout.

    Returns:
        Whether the line is a main-thread message, a result, or a ``system`` message that starts a turn.
        Late status lines, hook messages and lines that are not JSON are not. A request to the host is not
        either: a background subagent asks between turns too, and must not hold back the user's prompt.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return False
    if not isinstance(record, dict) or _is_task_output(line):
        return False
    if record.get("type") == "system":
        subtype = record.get("subtype")
        return subtype == "init" or (subtype == "session_state_changed" and record.get("state") == "running")
    return record.get("type") in _TURN_TYPES


def _note_text(record: dict[str, Any], texts: dict[str, str]) -> None:
    """Keep the newest text of each subagent; the last one is its report.

    Args:
        record: One stream-json message.
        texts: The newest text by the call that started the subagent; changed in place.
    """
    call_id = record.get("parent_tool_use_id")
    if record.get("type") != "assistant" or not isinstance(call_id, str):
        return
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    text = _tool_result_text(content) if isinstance(content, list) else ""
    if text.strip():
        texts[call_id] = text[:_REPORT_CHARS]


def _still_waits(record: dict[str, Any]) -> bool:
    """Tell whether a ``task_notification`` is only a pause of a subagent that waits for its own agents.

    The CLI sends it with the status ``completed`` and notifies again when the subagent ends.

    Args:
        record: The notification.

    Returns:
        Whether the subagent still runs.
    """
    return record.get("waiting_on_agents") is True or record.get("summary_ends_in_waiting_note") is True


def _task_ended(record: dict[str, Any], paused: set[str]) -> dict[str, Any] | None:
    """Tell whether a task's ``system`` message says that the task ended.

    A stopped subagent that waits for its own agents gets no ``task_notification``, only a ``task_updated``
    with the status ``killed``. Any other task gets both, and its notification holds the output.

    Args:
        record: The message.
        paused: The tasks that wait for their own agents; changed in place.

    Returns:
        The message with the task's final ``status``, or ``None`` when the task did not end.
    """
    task_id, subtype = record.get("task_id"), record.get("subtype")
    if not isinstance(task_id, str):
        return None
    if subtype == "task_started":
        paused.discard(task_id)
    elif subtype == "task_notification":
        if not _still_waits(record):
            return record
        paused.add(task_id)
    elif subtype == "task_updated" and task_id in paused:
        patch = record.get("patch")
        if "killed" in (record.get("status"), patch.get("status") if isinstance(patch, dict) else None):
            # No end clears ``paused``: the next turn reads this message again from the kept CLI's buffer.
            return {**record, "status": "killed"}
    return None


def _note_task(line: bytes, tasks: set[str], paused: set[str], texts: dict[str, str]) -> dict[str, Any] | None:
    """Keep the open task ids and the subagents' newest texts current from one stdout line.

    Args:
        line: One line of the CLI's stdout.
        tasks: The open task ids; changed in place.
        paused: The tasks that wait for their own agents; changed in place.
        texts: The newest text of each subagent; changed in place.

    Returns:
        The parsed message when the line says that an open task ended, else ``None``.
    """
    with contextlib.suppress(ValueError):
        record = json.loads(line)
        if not isinstance(record, dict):
            return None
        _note_text(record, texts)
        task_id = record.get("task_id")
        if record.get("type") != "system" or not isinstance(task_id, str):
            return None
        if record.get("subtype") == "task_started":
            tasks.add(task_id)
        ended = _task_ended(record, paused)
        if ended is not None and task_id in tasks:
            tasks.discard(task_id)
            return ended
    return None


def _between_turns_notice(line: bytes, titles: dict[str, str], told: set[str]) -> list[BackgroundEnded | Notice]:
    """Name the subagents that start between turns, and tell of a call that the CLI refused by itself.

    Args:
        line: One line of the CLI's stdout.
        titles: What each task is called, by task id; changed in place.
        told: The refusals that the chat already has; changed in place.

    Returns:
        The notice of a new refusal, or nothing.
    """
    with contextlib.suppress(ValueError):
        record = json.loads(line)
        if not isinstance(record, dict) or record.get("type") != "system":
            return []
        task_id = record.get("task_id")
        if record.get("subtype") == "task_started" and isinstance(task_id, str):
            titles[task_id] = shorten(_strip_vt(record.get("description")), 80, placeholder="...")
        if record.get("subtype") == "permission_denied":
            text = claude_messages.denial_text(record, titles)
            if text and text not in told:
                told.add(text)
                return [Notice(level="info", message=text)]
    return []


def _read_end(path: Path) -> str:
    """Read the end of a task's output file.

    Args:
        path: The file.

    Returns:
        At most ``_END_OUTPUT_CHARS`` characters, or ``""`` when the file cannot be read.
    """
    try:
        with path.open("rb") as handle:
            # A character takes at most four bytes.
            handle.seek(max(0, os.fstat(handle.fileno()).st_size - 4 * _END_OUTPUT_CHARS))
            return handle.read().decode("utf-8", errors="replace")[-_END_OUTPUT_CHARS:]
    except OSError:
        return ""


def _subagent_report(record: dict[str, Any], text: str) -> str:
    """Read what a completed background subagent reported.

    CLI 2.1.353 describes these fields: ``handback_report`` replaces the summary, and the
    summary is the report only under ``summary_is_report``.

    Args:
        record: The subagent's ``task_notification``.
        text: The newest text that the subagent wrote.

    Returns:
        The report, or ``""`` when the CLI held it back or gave none.
    """
    handback = record.get("handback_report")
    if isinstance(handback, dict) and isinstance(handback.get("text"), str):
        report = handback["text"]
    elif record.get("handback") == "withheld":
        report = ""
    elif record.get("summary_is_report") is True and isinstance(record.get("summary"), str):
        report = record["summary"]
    else:
        report = text
    return report.strip()[:_REPORT_CHARS]


def _task_end(record: dict[str, Any], call_id: str, root: Path | None, text: str = "") -> BackgroundEnded:
    """Read the end of a background task from its ``task_notification``.

    Args:
        record: The notification.
        call_id: The call that started the task.
        root: The CLI's task output root; a file outside it is not read.
        text: The newest text that the call's subagent wrote.

    Returns:
        The end. A shell command gives its exit code and last output, a subagent its summary and its report.
    """
    # T3's ``claudeTaskOutcome``: any other status is a failure.
    outcome = _TASK_OUTCOMES.get(str(record.get("status")), "failed")
    raw = record.get("summary")
    summary = raw if isinstance(raw, str) else ""
    if record.get("summary_is_report") is True or not summary.startswith(_SHELL_SUMMARY):
        return BackgroundEnded(
            call_id=call_id,
            outcome=outcome,
            output=summary[-_END_OUTPUT_CHARS:],
            report=_subagent_report(record, text) if outcome == "completed" else "",
        )
    code = _SUMMARY_EXIT_CODE.search(summary)
    output = ""
    file = record.get("output_file")
    if root is not None and isinstance(file, str) and file:
        path = Path(file).resolve()
        if path.is_relative_to(root.resolve()):
            output = _read_end(path)
    return BackgroundEnded(
        call_id=call_id, outcome=outcome, exit_code=int(code[1]) if code is not None else None, output=output
    )


def _lost_work(
    calls: Mapping[str, str], tasks: set[str], owes: bool, reason: str, scheduled: bool = False
) -> list[BackgroundEnded | Notice]:
    """Word what stops with a CLI that no turn takes.

    Args:
        calls: The call that started each task, by task id.
        tasks: The open task ids.
        owes: Whether the CLI still owed a reply about a task that ended.
        reason: Why the CLI ends.
        scheduled: Whether the CLI still had prompts that it scheduled for itself.

    Returns:
        The ends of the open calls, and the notices about the reply and the schedule.
    """
    lost: list[BackgroundEnded | Notice] = [*open_calls(calls, tasks, reason)]
    if owes:
        # The CLI does not show whether it already used the task's result, so the text does not say that it did not.
        message = f"{_LOST_REPLY[reason]} Claude Code may not have replied to a background task that ended."
        lost.append(Notice(level="warning", message=message))
    if scheduled:
        message = (
            f"{_LOST_REPLY.get(reason, 'Claude Code closed.')} The prompts that it scheduled for itself will not run."
        )
        lost.append(Notice(level="warning", message=message))
    return lost


@dataclass(kw_only=True, eq=False)
class _Live(KeptCli):
    """A chat's ``claude`` that stays up after its turn, waiting on stdin for the next message.

    The table above :class:`KeptCli` gives the states. ``ClaudeCodeSession._park`` sets the first one, and
    :func:`_watch_live` moves the CLI on.
    """

    stderr_task: asyncio.Task[None] | None
    reader: asyncio.Future[bytes] | None
    stderr_tail: deque[str]
    # The subagents that wait for their own agents.
    paused_tasks: set[str] = field(default_factory=set)
    # The newest text of each subagent, by the call that started it.
    texts: dict[str, str] = field(default_factory=dict)
    # What each open task is called, by task id.
    titles: dict[str, str] = field(default_factory=dict)
    # The end that each requested stop waits for, by task id.
    stops: dict[str, asyncio.Future[SubagentOutcome]] = field(default_factory=dict)
    # Where the CLI writes the output of its tasks.
    tail_root: Path | None = None
    # The ends of background tasks and the first line of the turn that the CLI started by itself, or
    # the first request that the user must answer, kept for the next turn that takes the CLI.
    buffer: deque[bytes] = field(default_factory=deque)
    # Whether permission requests between turns get the answer of Full access, and do not go to the user.
    full_access: bool = False
    # Whether the CLI started in code mode; the switch can change while it runs.
    code_mode: bool = False
    # The last total spend that the CLI reported, or None when no turn read one after a resume.
    spent: float | None = None
    # The model, effort and fast mode that the CLI runs with; a turn can change them while it is up.
    selection: tuple[str, str, bool] = ("", "", False)
    # The active goal, as in the session's ``_goal``.
    goal: str | None = None
    # The ids of the session's messages that the chat sent or read.
    known: deque[str] = field(default_factory=lambda: deque(maxlen=_KNOWN_MESSAGES))
    # Whether every MCP server of the CLI gave its state.
    mcp_checked: bool = False
    # The refused calls that the chat got a notice for between turns.
    denials: set[str] = field(default_factory=set)

    def lost(self, reason: str) -> list[BackgroundEnded | Notice]:
        """Word what stops with this CLI, with the notice about a reply that was due.

        Args:
            reason: Why the CLI ends.

        Returns:
            The ends of the open calls, and the notice. An app close gives no notice.
        """
        said = reason in _LOST_REPLY
        return _lost_work(self.task_calls, self.open_tasks, self.owes and said, reason, bool(self.schedules) and said)

    async def shut(self) -> None:
        """Stop the CLI as a turn's close does."""
        session = ClaudeCodeSession()
        session._adopt(self)
        await session._stop_process()

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Stop one background task; :func:`_watch_live` reads its end.

        Args:
            task_id: The task.

        Returns:
            How the task ended, or ``None`` when no end comes within two seconds.
        """
        if self.proc.stdin is None:
            return None
        request = {
            "type": "control_request",
            "request_id": f"stop-{uuid.uuid4()}",
            "request": {"subtype": "stop_task", "task_id": task_id},
        }
        end = self.stops.setdefault(task_id, asyncio.get_running_loop().create_future())
        try:
            self.proc.stdin.write(json.dumps(request).encode() + b"\n")
            await self.proc.stdin.drain()
            return await asyncio.wait_for(asyncio.shield(end), _SUBAGENT_STOP_SECONDS)
        except (OSError, TimeoutError):
            return None


def _live(session_id: str) -> _Live | None:
    """Return the kept ``claude`` of a session.

    Args:
        session_id: The CLI's session id.

    Returns:
        The kept CLI, or ``None``.
    """
    entry = kept_clis.kept.get(session_id)
    return entry if isinstance(entry, _Live) else None


def _scheduled_prompt(
    schedule_id: str, fires_at: float | None, asked: dict[str, Any], detail: dict[str, Any]
) -> kept_clis.ScheduledPrompt:
    """Describe a prompt that Claude Code scheduled for itself.

    Args:
        schedule_id: The id of the schedule.
        fires_at: Its one fire time in seconds since the epoch, or ``None``.
        asked: The input of the call that set it.
        detail: The call's ``tool_use_result``.

    Returns:
        The prompt.
    """
    rule = detail.get("humanSchedule") or asked.get("cron")
    return kept_clis.ScheduledPrompt(
        id=schedule_id,
        prompt=str(asked.get("prompt") or asked.get("reason") or ""),
        fires_at=fires_at,
        recurring=bool(detail.get("recurring")),
        schedule=rule if isinstance(rule, str) else "",
        until=time.time() + _SCHEDULE_DAYS_SECONDS if fires_at is None else fires_at + _SCHEDULE_LATE_SECONDS,
    )


async def _watch_live(session_id: str, entry: _Live) -> None:
    """Read a kept CLI's stdout until it starts a turn by itself or asks the user, then call its ``on_wake``.

    The read future is shielded, so a turn that takes the CLI goes on with the same read.

    Args:
        session_id: The CLI's session id.
        entry: The kept CLI.
    """
    stdout = entry.proc.stdout
    if stdout is None:
        return
    while True:
        if entry.unread:
            line = entry.unread.popleft()
        else:
            if entry.reader is None:
                entry.reader = asyncio.ensure_future(stdout.readline())
            try:
                line = await asyncio.shield(entry.reader)
            except ValueError:
                line = b" "
            entry.reader = None
        if not line:
            entry.watcher = None
            kept_clis.lose(session_id, entry, LOST_CLI_CLOSED)
            return
        denied = _between_turns_notice(line, entry.titles, entry.denials)
        if denied and entry.on_background_end is not None:
            entry.on_background_end(denied)
        if _is_task_output(line):
            if (ended := _note_task(line, entry.open_tasks, entry.paused_tasks, entry.texts)) is not None:
                entry.buffer.append(line)
                entry.reply_until = time.monotonic() + kept_clis.REPLY_SECONDS
                # The next turn may come hours later, so the chat learns of the end now.
                call_id = entry.task_calls.get(ended["task_id"])
                if call_id is not None:
                    end = _task_end(ended, call_id, entry.tail_root, entry.texts.get(call_id, ""))
                    stop = entry.stops.pop(ended["task_id"], None)
                    if stop is not None and not stop.done():
                        stop.set_result(_TASK_OUTCOMES.get(str(ended.get("status")), "failed"))
                    if entry.on_background_end is not None:
                        entry.on_background_end([end])
            kept_clis.set_limit(session_id, entry)
            continue
        answer = _between_turns_answer(line, entry.full_access, entry.on_wake is not None)
        if answer is not None and entry.proc.stdin is not None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                entry.proc.stdin.write(json.dumps(answer).encode() + b"\n")
                await entry.proc.stdin.drain()
            continue
        if not _begins_turn(line) and not _is_request(line):
            continue
        entry.buffer.append(line)
        entry.woke = True
        entry.watcher = None
        kept_clis.set_limit(session_id, entry)
        if entry.on_wake is not None:
            entry.wake = entry.on_wake()
        return


def _live_key(binary: str, config: SessionConfig, env: dict[str, str]) -> tuple[Any, ...]:
    """Return what a kept CLI must share with a turn to serve it.

    Claude Desktop compares the argv without its resume part, and the environment. The MCP
    server comes over stdin at each reuse, so its file path does not count. The model, the effort and
    fast mode do not count either: :meth:`ClaudeCodeSession._select` changes them while the CLI is up.

    Args:
        binary: The ``claude`` binary.
        config: The turn's config.
        env: The CLI's environment.

    Returns:
        The argv, the environment, the folder and whether the model may think, which only a start can change.
    """
    plain = replace(config, model="", options=replace(config.options, effort=None, fast_mode=False))
    return (
        tuple(claude_argv(binary, plain, _LIVE_MCP_PATH)),
        tuple(sorted(env.items())),
        str(config.cwd),
        _thinks(config),
    )


def _selection(config: SessionConfig) -> tuple[str, str, bool]:
    """Return what a turn can change on a CLI that is up.

    Args:
        config: The turn's config.

    Returns:
        The model, the effort and fast mode; an empty text leaves the choice to the CLI.
    """
    effort = config.options.effort
    return config.model or "", effort if effort in _EFFORTS else "", bool(config.options.fast_mode)


def _only_suggestions_differ(kept: tuple[Any, ...], key: tuple[Any, ...]) -> bool:
    """Tell whether the suggestion setting is the only change since a kept CLI started.

    Args:
        kept: The kept CLI's ``_live_key``.
        key: The turn's ``_live_key``.

    Returns:
        Whether it is.
    """
    flag = "--prompt-suggestions"
    if (flag in kept[0]) is (flag in key[0]):
        return False

    def without(argv: tuple[str, ...]) -> tuple[str, ...]:
        """Leave the flag and its value out.

        Args:
            argv: The arguments of a CLI.

        Returns:
            The others.
        """
        at = argv.index(flag) if flag in argv else len(argv)
        return argv[:at] + argv[at + 2 :]

    return (without(kept[0]), *kept[1:]) == (without(key[0]), *key[1:])


async def _take_live(session_id: str, key: tuple[Any, ...] | None) -> _Live | None:
    """Take the kept CLI of a session when it fits a turn; one that does not fit is stopped.

    The turn then starts a cold ``--resume`` of the same session, so the old CLI must be gone first.

    Args:
        session_id: The session the turn resumes.
        key: The turn's ``_live_key``, or ``None`` when the turn cannot reuse a CLI.

    Returns:
        The kept CLI, or ``None`` for a cold start.
    """
    entry = _live(session_id)
    if entry is None:
        return None
    del kept_clis.kept[session_id]
    if (
        key is not None
        and entry.key == key
        and entry.proc.returncode is None
        and entry.loop is asyncio.get_running_loop()
    ):
        kept_clis.release(entry)
        return entry
    await kept_clis.end(entry)
    return None


def _kill_spare() -> None:
    """Kill the spare at interpreter exit, so no ``claude`` outlives the backend."""
    if _spare is not None:
        kill_tree(_spare.proc)


atexit.register(_kill_spare)


def login_generation(account: str = "") -> int:
    """Return the Claude Code sign-out count of one account; an update of the CLI counts for each account.

    A caller reads it before the login token and passes it as ``SessionConfig.login_generation``,
    so a sign-out between the two reads keeps no CLI with the old token.

    Args:
        account: The added account's folder, or ``""`` for the first account.

    Returns:
        The count.
    """
    return kept_clis.login_count(PROVIDER_ID, account)


async def _stop_spare(account: str | None) -> None:
    """Stop the spare, so it keeps no login that the user signed out of, and no old binary.

    Args:
        account: The account's folder, or ``None`` for each account.
    """
    global _spare
    spare = None
    async with _spare_lock:
        if _spare is not None and account in (None, _spare.account):
            spare, _spare = _spare, None
    if spare is not None:
        await _drop_spare(spare)


kept_clis.spare_stops[PROVIDER_ID] = _stop_spare


class ClaudeCodeSession:
    """One chat turn on a ``claude`` process; a chat's process can stay up for its next turn."""

    provider_id = PROVIDER_ID

    def __init__(self) -> None:
        """Create an idle session."""
        self._proc: asyncio.subprocess.Process | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._reader: asyncio.Future[bytes] | None = None
        # Lines read ahead of the turn, as before a claim's answer, or not handled by it; they come before stdout.
        self._early: deque[bytes] = deque()
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self._pending: dict[str, dict[str, Any]] = {}
        self._inputs: dict[str, dict[str, Any]] = {}
        self._started_tools: set[str] = set()
        self._tool_names: dict[str, str] = {}
        # The to-do list of ``TaskCreate`` and ``TaskUpdate`` by task id, read from disk at its first change.
        self._tasks: dict[str, PlanStep] | None = None
        self._task_inputs: dict[str, dict[str, Any]] = {}
        self._tasks_root = Path()
        self._task_list = ""
        # Rows that only a permission request opened, with their script if it is certain. The CLI may never
        # report such a call's end, so the answer, the script's end or the turn's end closes the row.
        self._asked: dict[str, str | None] = {}
        self._code_mode = False
        self._ended: set[str] = set()
        self._ends: list[ToolFinished] = []
        self._scripts: set[str] = set()
        self._tails: dict[str, _Tail] = {}
        self._subagents: dict[str, str] = {}
        self._task_outcomes: dict[str, SubagentOutcome] = {}
        self._stop_waiters: dict[str, asyncio.Future[SubagentOutcome]] = {}
        self._tail_root = Path("/tmp")
        self._steers: set[str] = set()
        self._prompt_uuid: str | None = None
        self._prompt_queued = False
        # The session also got a turn that the CLI began by itself, so it holds more prompts than this turn sent.
        self._joined = False
        # The turn's last own message is the CLI's typed "authentication_failed" error.
        self._auth_failed = False
        self._held: TurnCompleted | None = None
        self._announced_limits: set[str] = set()
        # The limit that refuses the turn's model call and its window, and when this side ends the turn for it.
        self._limit_error = ""
        self._limit_window: Any = None
        self._limit_deadline = 0.0
        self._usage_request: str | None = None
        self._title_message = ""
        self._title_request: str | None = None
        self._title_deadline = 0.0
        # The ``get_context_usage`` request that waits for its answer after the result (SKY-1334).
        self._context_request: str | None = None
        self._cwd = Path()
        self._context_deadline = 0.0
        # The CLI binary this turn runs; :data:`_silent_context_binaries` is keyed by it.
        self._binary: str | None = None
        # A kept CLI wrote turn output while the context answer was awaited, so it must not be kept.
        self._stray = False
        # T3 ``ClaudeScopedLimitNames.overageIncluded``: the model the 7-day overage-included window counts.
        self._overage_included: str | None = None
        self._usage: UsageUpdated | None = None
        self._last_usage: dict[str, Any] = {}
        # Why a hook of the user blocked the prompt.
        self._hook_block = ""
        # The CLI reports the total spend of its process. A turn costs what it adds to the total before it,
        # which is ``None`` for a resumed session: its first total also counts the session's earlier spend.
        self._spent: float | None = 0.0
        self._spent_before: float | None = 0.0
        self._context_window: int | None = None
        # The CLI is in its bypass mode. It reports its mode at the start and at each change.
        self._full_access = False
        self._planning = False
        self._session_id: str | None = None
        # Whether the CLI sent a record of its session. A CLI that exits before one can refuse the session.
        self._session_open = False
        self._interrupted = False
        # A steer waits for the turn's own prompt, so the CLI reads the user's messages in order.
        self._prompted = False
        self._turn_done = False
        self._closed = False
        # The start key of a turn whose CLI may stay up, and whether it ended cleanly enough to stay.
        self._keep_key: tuple[Any, ...] | None = None
        self._keep = False
        # Tasks with a task_started and no task_notification; such a task can start a turn after this one.
        self._open_tasks: set[str] = set()
        self._paused_tasks: set[str] = set()
        self._task_calls: dict[str, str] = {}
        # The newest text of each subagent, by the call that started it.
        self._texts: dict[str, str] = {}
        # Starts a turn when the kept CLI begins one by itself, as after background tasks end.
        self._on_wake: Callable[[], asyncio.Task[None] | None] | None = None
        self._on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = None
        # What each task is called, by task id; a card names the background subagent that asks.
        self._titles: dict[str, str] = {}
        # The turn only shows what a background subagent asks; the CLI's main thread began nothing.
        self._asks_only = False
        # A background task ended and the CLI began no turn since, so it can still begin one about that end.
        self._reply_due = False
        # The calls whose tool result came. A task that ends before its call's result ran in the foreground.
        self._finished_tools: set[str] = set()
        self._account = ""
        self._generation = 0
        # The turn's selection for its CLI, and what the CLI runs with.
        self._selection: tuple[str, str, bool] = ("", "", False)
        self._wants_fast = False
        # When the CLI asked the model API and got nothing since, on the monotonic clock.
        self._silent_since: float | None = None
        self._denials: set[str] = set()
        # The active goal; empty when there is none, ``None`` while the CLI did not say.
        self._goal: str | None = None
        # The model answered while the goal was active, so a normal end of the turn means that the goal is met.
        self._goal_checked = False
        self._mcp_name = ""
        self._mcp_request: str | None = None
        self._mcp_checked = False
        self._known: deque[str] = deque(maxlen=_KNOWN_MESSAGES)
        self._schedules: dict[str, kept_clis.ScheduledPrompt] = {}
        # The input of each call that can set a schedule, by call id.
        self._schedule_inputs: dict[str, dict[str, Any]] = {}
        # The main agent's running calls that can move to the background: the start, the message and the tool.
        self._running_calls: dict[str, tuple[float, str, bool]] = {}
        # The first and the next try to move each call, and the call of each open request.
        self._moves: dict[str, tuple[float, float]] = {}
        self._move_requests: dict[str, str] = {}

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Start ``claude``, send the prompt and stream the turn's events.

        Each way out of the turn passes here, so a CLI that does not stay up ends its open calls in the turn.

        Args:
            config: The session config.
            prompt: The user message.

        Yields:
            Provider events, ending with exactly one ``TurnCompleted``.
        """
        async for event in self._run_turn(config, prompt):
            if isinstance(event, TurnCompleted) and not self._keep:
                for lost in self._lose_tasks(LOST_CLI_CLOSED if event.stop_reason == "end_turn" else LOST_TURN_ENDED):
                    yield lost
            yield event

    def _lose_tasks(self, reason: str) -> list[BackgroundEnded | Notice]:
        """End the calls whose tasks stop with this turn's CLI, once.

        Args:
            reason: Why the CLI ends.

        Returns:
            One ``BackgroundEnded`` for each open call, and the notice about the scheduled prompts.
        """
        lost = _lost_work(self._task_calls, self._open_tasks, False, reason, bool(self._schedules))
        self._open_tasks.clear()
        self._schedules.clear()
        return lost

    async def _run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Run the turn for :meth:`run_turn`, which ends the calls that this leaves open.

        Args:
            config: The session config.
            prompt: The user message.

        Yields:
            Provider events, ending with exactly one ``TurnCompleted``.
        """
        self._session_id = config.resume_id
        self._account = kept_clis.account_folder(PROVIDER_ID, config.env)
        self._generation = (
            login_generation(self._account) if config.login_generation is None else config.login_generation
        )
        self._title_message = title_input(config.title_message)
        self._planning = config.interaction_mode == "plan"
        self._full_access = config.mode is ChatMode.FULL_ACCESS and not self._planning
        self._on_wake, self._on_background_end = config.on_wake, config.on_background_end
        binary = str(config.launcher) if config.launcher else await asyncio.to_thread(find_claude)
        if binary is None:
            yield TurnCompleted(resume_id=self._session_id, stop_reason="error", error="Claude Code is not installed.")
            return
        self._binary = binary
        self._cwd = config.cwd
        env = claude_env() | FILE_CHECKPOINTS | config.env
        self._tail_root = _task_output_root(env)
        self._tasks_root = _config_dir(env) / "tasks"
        self._task_list = env.get("CLAUDE_CODE_TASK_LIST_ID", "")
        resume_id, resume_at = config.resume_id, None
        self._selection = _selection(config)
        self._wants_fast = bool(config.options.fast_mode) and not config.wake
        self._mcp_name = config.mcp.name
        key = _live_key(binary, config, env)
        self._keep_key = key if config.keep_alive and config.launcher is None else None
        reused = False
        if config.wake:
            # The kept CLI began this turn by itself; it streams here with no user message.
            woken = _live(resume_id or "")
            # The background work belongs to the folder and settings of the CLI that started it, so the wake
            # keeps that CLI's own key: a later turn with other settings starts a new CLI.
            key = woken.key if woken is not None else key
            self._keep_key = key if config.keep_alive else None
            taken = woken if woken is not None and woken.woke else None
            gone = open_calls(taken.task_calls, taken.open_tasks, LOST_CLI_CLOSED) if taken is not None else []
            live = await _take_live(resume_id, key) if taken is not None and resume_id else None
            if live is None or not await self._reuse(live, config):
                for event in gone:
                    yield event
                yield TurnCompleted(
                    resume_id=resume_id, stop_reason="error", error="The background work ended.", resume_failed=True
                )
                return
            reused = True
            self._selection = live.selection
            self._asks_only = not any(map(_begins_turn, self._early))
        elif resume_id:
            # The table above ``KeptCli`` gives the decisions. A rollback rewrites the session, so it needs a new CLI.
            fits = None if config.rollback_turns else key
            kept = _live(resume_id)
            waits = fits is not None and kept is not None and not config.fork and kept.open_tasks
            if waits and _only_suggestions_differ(kept.key, key):
                # A restart would end the background work. The setting reaches the CLI after that work ends.
                fits = key = kept.key
                self._keep_key = key if config.keep_alive and config.launcher is None else None
            # The CLI's own turn is in the session even when this turn cannot take that CLI.
            self._joined = kept is not None and kept.woke
            if config.fork:
                # A fork writes a new session. The kept CLI is the source chat's, with its work and its reply.
                kept = None
            # A CLI that owes a reply of its own gives it first, whatever this turn's settings are.
            owned = kept.key if fits is not None and kept is not None and kept.owes else fits
            lost: list[BackgroundEnded | Notice] = []
            if kept is not None:
                reason = LOST_CLI_CLOSED if fits == kept.key else LOST_SETTINGS_CHANGED if fits else LOST_CHAT_REWOUND
                lost = kept.lost(reason)
                if (
                    owned is not None
                    and not kept.works
                    and await asyncio.to_thread(_changed_elsewhere, env, resume_id, config.cwd, set(kept.known))
                ):
                    owned = None
            live = await _take_live(resume_id, owned) if kept is not None else None
            reused = live is not None and await self._reuse(live, config)
            if live is not None and reused and owned != key:
                await self._await_own_turn(min(live.reply_until, time.monotonic() + kept_clis.BEGIN_SECONDS))
            if reused and any(map(_begins_turn, self._early)):
                self._joined = True
                said = False
                async for event in self._stream_turn():
                    if not isinstance(event, TurnCompleted):
                        said = said or (isinstance(event, TextDelta) and event.parent_call_id is None)
                        yield event
                    elif event.stop_reason == "interrupted":
                        yield event
                        return
                if said:
                    yield TextDelta(text="\n\n")
                self._turn_done, self._last_usage = False, {}
            if reused and (owned != key or self._proc is None or self._proc.returncode is not None):
                for line in list(self._early):
                    # A task can end during the wait, so its real end counts.
                    if (ended := _note_task(line, self._open_tasks, self._paused_tasks, self._texts)) is not None:
                        self._reply_due = True
                        for event in self._settle_task(ended):
                            yield event
                reason = LOST_SETTINGS_CHANGED if owned != key else LOST_CLI_CLOSED
                lost = _lost_work(self._task_calls, self._open_tasks, self._reply_due, reason, bool(self._schedules))
                await self._stop_process()
                reused = False
            if not reused:
                for event in lost:
                    yield event
        if resume_id and not reused:
            if config.leave_session:
                yield TurnCompleted(
                    resume_id=None,
                    stop_reason="error",
                    error="The turn needs a new session.",
                    resume_failed=True,
                )
                return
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
        if not reused:
            if self._keep_key is not None and not config.wake:
                self._keep_key = _live_key(binary, config, env)
            self._code_mode = _code_mode(config)
        # The spare is a CLI outside the launcher, and it belongs to the user's next chat.
        spare = None if resume_id or config.launcher else await _take_spare(_spare_key(binary, config, env))
        claimed = spare is not None and await self._claim(spare, config)
        if not claimed and not reused:
            try:
                await self._start(binary, config, env, resume_id, resume_at)
            except OSError as exc:
                yield TurnCompleted(
                    resume_id=self._session_id, stop_reason="error", error=f"Claude Code did not start: {exc}"
                )
                return
        if not reused:
            await self._send(
                {
                    "type": "control_request",
                    "request_id": self._new_request_id(),
                    "request": {
                        "subtype": "initialize",
                        # CLI 2.1.353 drops a claim's appendSystemPrompt; only initialize applies it.
                        # On Windows, ``_start`` leaves the prompt out of the arguments.
                        **(
                            {"appendSystemPrompt": config.system_prompt}
                            if (claimed or IS_WINDOWS) and config.system_prompt
                            else {}
                        ),
                    },
                }
            )
        if claimed:
            await self._send(
                {
                    "type": "control_request",
                    "request_id": self._new_request_id(),
                    "request": {"subtype": "mcp_set_servers", "servers": mcp_config(config)["mcpServers"]},
                }
            )
        self._usage_request = self._new_request_id()
        await self._send(
            {
                "type": "control_request",
                "request_id": self._usage_request,
                "request": {"subtype": "get_usage", "skip_behaviors": True},
            }
        )
        if self._interrupted:
            # A Stop during the setup sends no prompt, so no tool runs after it.
            yield TurnCompleted(resume_id=self._session_id or resume_id, stop_reason="interrupted")
            return
        if not config.wake:
            content = await asyncio.to_thread(prompt_content, prompt, config.attachments)
            message = self._user_message(content)
            self._prompt_uuid = message["uuid"]
            self._prompt_queued = False
            self._auth_failed = False
            self._known.append(message["uuid"])
            await self._send(message)
        self._prompted = True
        if self._title_message and not config.wake:
            # The CLI answers control requests while the turn runs, so the title lands in about a second.
            await self._ask_title()
        if not self._mcp_checked and not config.wake:
            self._mcp_request = self._new_request_id()
            await self._send(
                {
                    "type": "control_request",
                    "request_id": self._mcp_request,
                    "request": {"subtype": "mcp_status"},
                }
            )
        final: TurnCompleted | None = None
        async for event in self._stream_turn():
            if isinstance(event, TurnCompleted):
                final = event
            else:
                yield event
        assert final is not None
        if final.stop_reason == "end_turn":
            await self._ask_context_usage()
            for event in await self._read_after_result(prompt, bool(config.attachments), config.prompt_suggestions):
                yield event
        self._keep = (
            self._keep_key is not None
            # A hook that blocked the message ran no turn, so the CLI and its background tasks are as before.
            and (final.stop_reason == "end_turn" or bool(self._hook_block and final.error == self._hook_block))
            and not self._interrupted
            and not self._steers
            and not self._pending
            and not self._inputs
            # Claude Code keeps the CLI up while background tasks run, and their end starts a new turn.
            and (not self._open_tasks or self._on_wake is not None)
            and not self._stray
            and self._can_park()
        )
        yield final

    async def _stream_turn(self) -> AsyncIterator[ProviderEvent]:
        """Stream the CLI's output until a turn ends.

        Yields:
            Provider events, ending with exactly one ``TurnCompleted``.
        """
        final: TurnCompleted | None = None
        while final is None:
            while self._ends:
                yield self._ends.pop(0)
            if self._asks_only and (self._interrupted or not (self._early or self._pending or self._inputs)):
                # No result comes for an answered ask, and the CLI works on between turns.
                final = TurnCompleted(
                    resume_id=self._session_id, stop_reason="interrupted" if self._interrupted else "end_turn"
                )
                break
            limited = bool(self._limit_error) and not self._asks_only and not self._interrupted
            if limited and time.monotonic() >= self._limit_deadline:
                await self.interrupt()
                final = TurnCompleted(resume_id=self._session_id, stop_reason="error", error=self._limit_error)
                break
            silence = None
            if self._silent_since is not None and not limited and not self._interrupted and not self._asks_only:
                silence = max(0.0, self._silent_since + _API_SILENCE_SECONDS - time.monotonic())
                if silence == 0.0:
                    await self.interrupt()
                    final = TurnCompleted(
                        resume_id=self._session_id,
                        stop_reason="error",
                        error="Claude sent nothing for 10 minutes. The API or a gateway in front of it is not responding.",
                    )
                    break
            await self._move_to_background()
            # A denied call sends no line, so an open one keeps the loop awake for its end. An answer to an
            # ask sends none either.
            polls = self._tails or self._asked or self._asks_only or limited or self._movable_calls()
            line = await self._read_line(_TAIL_POLL_SECONDS if polls else silence)
            for event in self._poll_tails():
                yield event
            if line is None:
                continue
            if not line:
                final = self._held or await self._exit_status()
                if self._limit_error and final.stop_reason == "error":
                    final = replace(final, error=self._limit_error)
                break
            if self._asks_only and _begins_turn(line):
                self._asks_only = False
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            self._watch_silence(record)
            for event in [*self._goal_events(record), *await self._handle(record)]:
                if isinstance(event, TurnCompleted):
                    final = event
                    break
                yield event
        self._turn_done = True
        for event in self._poll_tails(final=True):
            yield event
        self._tails.clear()
        self._end_asked(list(self._asked), _NO_RESULT, is_error=final.stop_reason != "end_turn")
        while self._ends:
            yield self._ends.pop(0)
        yield final

    def _watch_silence(self, record: dict[str, Any]) -> None:
        """Note when the CLI asks the model API, and when anything of the main agent comes after that.

        Args:
            record: One stream-json message.
        """
        kind, subtype = record.get("type"), record.get("subtype")
        started = kind == "command_lifecycle" and record.get("state") == "started"
        if (kind == "system" and subtype == "status" and record.get("status") == "requesting") or (
            started and record.get("command_uuid") == self._prompt_uuid
        ):
            self._silent_since = time.monotonic()
        elif not (
            record.get("parent_tool_use_id")
            or kind == "control_response"
            or (kind == "system" and subtype in _TASK_SUBTYPES)
        ):
            self._silent_since = None

    def _goal_events(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Follow the session's ``/goal``. The CLI does not report that a goal is met, so T3's rule reads it.

        Args:
            record: One stream-json message.

        Returns:
            The change of the goal, if there is one.
        """
        change = claude_messages.goal_change(record)
        if change is not None:
            if change == self._goal:
                return []
            self._goal, self._goal_checked = change, False
            return [GoalUpdated(objective=change, status="active" if change else "cleared")]
        kind = record.get("type")
        if not self._goal:
            return []
        if kind == "assistant" and not record.get("parent_tool_use_id"):
            self._goal_checked = (record.get("message") or {}).get("model") != "<synthetic>"
        elif kind == "system" and record.get("key") == "stop-hook-block-cap":
            self._goal_checked = False
        elif (
            kind == "result"
            and self._goal_checked
            and record.get("subtype") == "success"
            and not record.get("is_error")
            and record.get("terminal_reason") in (None, "completed")
            and not (self._interrupted or self._limit_error or self._hook_block)
            and not (self._open_tasks or self._steers or self._prompt_queued)
        ):
            met, self._goal, self._goal_checked = self._goal, "", False
            return [GoalUpdated(objective=met, status="complete")]
        return []

    def _movable_calls(self) -> list[str]:
        """List the running calls that a message of the user can move to the background.

        Returns:
            The calls. There are none when the CLI ends with the turn, because the moved work would end too.
        """
        if self._on_wake is None or self._keep_key is None or self._interrupted or self._turn_done:
            return []
        return [call for call, (_, _, movable) in self._running_calls.items() if movable]

    async def _move_to_background(self) -> None:
        """Move the running calls to the background while a message of the user waits for them."""
        if not self._steers:
            return
        now = time.monotonic()
        asked = {pending["tool_use_id"] for pending in self._pending.values()}
        for call_id in self._movable_calls():
            started, message, _ = self._running_calls[call_id]
            order = list(self._running_calls)
            # While later calls of the same message wait, a move would only start the next of them.
            later = any(self._running_calls[other][1] == message for other in order[order.index(call_id) + 1 :])
            first, retry_at = self._moves.get(call_id, (now, now))
            if now - started < _MOVE_AFTER_SECONDS or later or call_id in asked or now < retry_at:
                continue
            if now - first >= _MOVE_GIVE_UP_SECONDS:
                self._running_calls[call_id] = (started, message, False)
                continue
            self._moves[call_id] = (first, now + _MOVE_RETRY_SECONDS)
            request_id = self._new_request_id()
            self._move_requests[request_id] = call_id
            await self._send(
                {
                    "type": "control_request",
                    "request_id": request_id,
                    "request": {"subtype": "background_tasks", "tool_use_id": call_id},
                }
            )

    def _move_response(self, record: dict[str, Any]) -> None:
        """Read whether the CLI moved a call to the background; a call that it moved is not asked again.

        Args:
            record: A ``control_response`` message.
        """
        body = record.get("response")
        call_id = self._move_requests.pop(str(body.get("request_id")), None) if isinstance(body, dict) else None
        if call_id is None or not isinstance(body, dict) or call_id not in self._running_calls:
            return
        answer = body.get("response")
        if isinstance(answer, dict) and answer.get("backgrounded") is False:
            return
        started, message, _ = self._running_calls[call_id]
        self._running_calls[call_id] = (started, message, False)

    def _mcp_response(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Read the CLI's answer to ``mcp_status``.

        Args:
            record: A ``control_response`` message.

        Returns:
            A notice for each server of the user that does not work, once in a session.
        """
        body = record.get("response")
        if self._mcp_request is None or not isinstance(body, dict) or body.get("request_id") != self._mcp_request:
            return []
        self._mcp_request = None
        problems, pending = claude_messages.mcp_problems(body.get("response"), self._mcp_name)
        # A server that still connects gets its check in the next turn.
        self._mcp_checked = not pending
        return [event for text in problems.values() for event in _tell_once(self._session_id, text)]

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer a ``can_use_tool`` request; ``cancel`` also interrupts the turn.

        Args:
            request_id: The ``ApprovalRequested.request_id``.
            decision: The user's answer.
        """
        pending = self._pending.pop(request_id, None)
        if pending is None:
            return
        if pending["once"] and decision is ApprovalDecision.ACCEPT_FOR_SESSION:
            decision = ApprovalDecision.ACCEPT
        result = permission_result(
            decision,
            pending["tool_name"],
            pending["input"],
            pending["tool_use_id"],
            pending["suggestions"],
        )
        await self._reply(request_id, result)
        if result["behavior"] == "deny":
            self._end_asked([str(pending["tool_use_id"] or "")], result["message"], is_error=True)
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer an ``AskUserQuestion`` request (T3 ``claudeSdkUserInputAnswers``) or an MCP server's form.

        Args:
            request_id: The ``UserInputRequested.request_id``.
            answers: Question id (its text) to the picked labels or the typed text.

        Returns:
            Whether the CLI got the answers.
        """
        pending = self._inputs.pop(request_id, None)
        if pending is None:
            return False
        if "form" in pending:
            return await self._reply(request_id, pending["form"].respond(answers))
        tool_use = {} if pending["tool_use_id"] is None else {"toolUseID": pending["tool_use_id"]}
        return await self._reply(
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
        if not self._prompted or self._interrupted or self._turn_done:
            return False
        if proc is None or proc.returncode is not None or proc.stdin is None:
            return False
        if proc.stdin.is_closing():
            return False
        message = self._user_message([{"type": "text", "text": text}], priority="next")
        self._steers.add(message["uuid"])
        self._known.append(message["uuid"])
        await self._send(message)
        return True

    async def interrupt(self) -> None:
        """Send the SDK's ``interrupt`` control request and cancel open questions."""
        self._interrupted = True
        if self._proc is None or self._proc.returncode is not None:
            return
        for request_id, pending in list(self._inputs.items()):
            self._inputs.pop(request_id, None)
            if "form" in pending:
                await self._reply(request_id, CANCEL)
                continue
            tool_use = {} if pending["tool_use_id"] is None else {"toolUseID": pending["tool_use_id"]}
            await self._reply(request_id, {"behavior": "deny", "message": _CANCELLED, **tool_use})
        await self._send(
            {"type": "control_request", "request_id": self._new_request_id(), "request": {"subtype": "interrupt"}}
        )

    async def stop_subagent(self, call_id: str) -> SubagentOutcome | None:
        """Stop one subagent or background command with the SDK's ``stop_task`` request (T3 ``stopSubagent``).

        Args:
            call_id: The ``tool_use_id`` of the call that started the work.

        Returns:
            The outcome of the task's ``task_notification``, or ``None`` when the task is
            unknown, the CLI is gone, or no outcome comes within two seconds.
        """
        task_id = self._subagents.get(call_id) or next(
            (task for task, call in self._task_calls.items() if call == call_id), None
        )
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
        if not (self._keep and not self._interrupted and self._park()):
            # The turn's last event said that the CLI stays, so its stream cannot tell this end.
            lost = self._lose_tasks(LOST_CLI_CLOSED) if self._keep else []
            if lost and self._on_background_end is not None:
                self._on_background_end([*lost])
            await self._stop_process()

    async def _claim(self, spare: _Spare, config: SessionConfig) -> bool:
        """Move a parked spare into the chat's folder; a failed claim ends the spare.

        Args:
            spare: The spare that ``_take_spare`` gave.
            config: The turn's config.

        Returns:
            Whether the spare is now this turn's CLI.
        """
        self._proc, self._tmpdir = spare.proc, spare.home
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        # The spare started with no system prompt. CLI 2.1.353 drops a claim's appendSystemPrompt,
        # so only the initialize after the claim sends it.
        request = {"subtype": "claim_session", "cwd": str(config.cwd)}
        if await self._await_answer(request, _SPARE_CLAIM_SECONDS):
            return True
        _spare_misses.append(time.monotonic())
        await self._stop_process()
        return False

    async def _reuse(self, entry: _Live, config: SessionConfig) -> bool:
        """Take a kept CLI for this turn and give it the turn's MCP server; a failure stops it.

        The answer to ``mcp_set_servers`` also shows that the CLI still reads its stdin. The lines
        before the answer stay in ``_early``. When one of them begins a turn of the CLI's own
        (:func:`_begins_turn`), the caller streams that turn before it sends a prompt.

        Args:
            entry: The kept CLI that ``_take_live`` gave.
            config: The turn's config.

        Returns:
            Whether the kept CLI is now this turn's CLI.
        """
        self._adopt(entry)
        request = {"subtype": "mcp_set_servers", "servers": mcp_config(config)["mcpServers"]}
        if await self._await_answer(request, _LIVE_REUSE_SECONDS) and (config.wake or await self._select(entry)):
            return True
        await self._stop_process()
        return False

    async def _select(self, entry: _Live) -> bool:
        """Give the reused CLI the turn's model, effort and fast mode, as T3 does.

        Args:
            entry: The kept CLI.

        Returns:
            Whether the CLI runs with them now. It cannot go back to its own default model or effort.
        """
        (model, effort, fast), (old_model, old_effort, old_fast) = self._selection, entry.selection
        if (old_model and not model) or (old_effort and not effort):
            return False
        if model != old_model and not await self._await_answer(
            {"subtype": "set_model", "model": model}, _LIVE_REUSE_SECONDS
        ):
            return False
        if (effort, fast) == (old_effort, old_fast):
            return True
        # ``None`` takes the setting away, so the user's own Claude settings decide.
        changed = {**({"effortLevel": effort} if effort else {}), "fastMode": True if fast else None}
        return await self._await_answer({"subtype": "apply_flag_settings", "settings": changed}, _LIVE_REUSE_SECONDS)

    async def _await_own_turn(self, deadline: float) -> None:
        """Wait until the reused CLI begins a turn by itself; the lines stay in ``_early``.

        Args:
            deadline: The end of the wait, on the monotonic clock.
        """
        lines: list[bytes] = []
        while not self._interrupted and not any(map(_begins_turn, lines[-1:])):
            left = deadline - time.monotonic()
            # A line that is already read costs no wait, also after the deadline.
            line = await self._read_line(left) if self._early or left > 0 else None
            if not line:
                break
            lines.append(line)
        self._early.extendleft(reversed(lines))

    def _adopt(self, entry: _Live) -> None:
        """Make a kept CLI this session's process.

        Args:
            entry: The kept CLI.
        """
        self._proc, self._tmpdir, self._stderr_task = entry.proc, entry.tmpdir, entry.stderr_task
        self._reader, self._stderr_tail = entry.reader, entry.stderr_tail
        self._early.extend(entry.buffer)
        self._early.extend(entry.unread)
        self._reply_due = self._reply_due or time.monotonic() < entry.reply_until
        self._open_tasks |= entry.open_tasks
        self._paused_tasks |= entry.paused_tasks
        self._task_calls |= entry.task_calls
        self._texts |= entry.texts
        self._titles |= entry.titles
        self._spent = self._spent_before = entry.spent
        self._code_mode = entry.code_mode
        self._open_tasks -= entry.schedules.keys()
        self._schedules |= entry.schedules
        self._goal, self._mcp_checked = entry.goal, entry.mcp_checked
        self._known.extend(entry.known)

    def _can_park(self) -> bool:
        """Tell whether the CLI is up, and no sign-out or update came since the turn began.

        Returns:
            Whether :meth:`_park` can keep it.
        """
        proc = self._proc
        return (
            self._generation == login_generation(self._account)
            and proc is not None
            and proc.returncode is None
            and proc.stdin is not None
            and not proc.stdin.is_closing()
        )

    def _park(self) -> bool:
        """Keep the CLI up for the chat's next turn, and close the oldest kept CLI over the cap.

        Returns:
            Whether the CLI is kept; when not, the caller stops it.
        """
        proc, key, session_id = self._proc, self._keep_key, self._session_id
        if key is None or not session_id or proc is None or not self._can_park():
            return False
        watched = self._on_wake is not None and bool(
            self._open_tasks or self._reply_due or self._early or self._schedules
        )
        if not watched and kept_clis.full_of_work(session_id):
            # The cap would end this idle CLI next. The caller waits for its stop, so the chat's next
            # turn cannot resume the session while this CLI still runs.
            return False
        loop = asyncio.get_running_loop()
        entry = _Live(
            provider_id=PROVIDER_ID,
            account=self._account,
            key=key,
            proc=proc,
            tmpdir=self._tmpdir,
            stderr_task=self._stderr_task,
            reader=self._reader,
            stderr_tail=self._stderr_tail,
            loop=loop,
            spent=self._spent,
            code_mode=self._code_mode,
            unread=deque(self._early),
            selection=self._selection,
            goal=self._goal,
            known=self._known,
            mcp_checked=self._mcp_checked,
        )
        self._proc = self._tmpdir = self._stderr_task = self._reader = None
        self._stderr_tail = deque(maxlen=_STDERR_TAIL_LINES)
        if watched:
            entry.on_wake, entry.open_tasks = self._on_wake, self._open_tasks | self._schedules.keys()
            entry.schedules = dict(self._schedules)
            entry.paused_tasks = set(self._paused_tasks)
            entry.task_calls = dict(self._task_calls)
            entry.texts = {call: text for call, text in self._texts.items() if call in self._task_calls.values()}
            entry.titles = {task: title for task, title in self._titles.items() if task in self._open_tasks}
            entry.full_access, entry.on_background_end = self._full_access, self._on_background_end
            entry.tail_root = self._tail_root
            if self._reply_due or self._early:
                entry.reply_until = time.monotonic() + kept_clis.REPLY_SECONDS
            entry.watcher = loop.create_task(_watch_live(session_id, entry))
            entry.watcher.add_done_callback(log_failure)
        kept_clis.park(session_id, entry)
        return True

    async def _await_answer(self, request: dict[str, Any], wait_seconds: float) -> bool:
        """Send a control request and wait for its success; lines before the answer stay for the turn.

        Args:
            request: The control request body.
            wait_seconds: The longest wait.

        Returns:
            Whether the CLI answered with success in time.
        """
        request_id = self._new_request_id()
        await self._send({"type": "control_request", "request_id": request_id, "request": request})
        early: list[bytes] = []
        deadline = time.monotonic() + wait_seconds
        while (left := deadline - time.monotonic()) > 0:
            line = await self._read_line(left)
            if not line:
                break
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            response = record.get("response") if isinstance(record, dict) else None
            if (
                isinstance(record, dict)
                and record.get("type") == "control_response"
                and isinstance(response, dict)
                and response.get("request_id") == request_id
            ):
                if response.get("subtype") == "success":
                    self._early.extend(early)
                    return True
                break
            early.append(line)
        return False

    async def _ask_context_usage(self) -> None:
        """Ask the CLI for its context report once the turn ends; :meth:`_read_after_result` reads the answer.

        The question goes out after the result, not during the stream, so it
        never delays a reply. The answer comes with the title and suggestion
        lines, so no line of a later turn is read here. A CLI binary that let
        two waits in a row run out is not asked again, until it answers late
        or :data:`_CONTEXT_SILENCE_SECONDS` pass.
        """
        proc = self._proc
        if _context_silenced(self._binary) or proc is None or proc.stdin is None or proc.stdin.is_closing():
            return
        request_id = self._new_request_id()
        try:
            await self._send(
                {"type": "control_request", "request_id": request_id, "request": {"subtype": "get_context_usage"}}
            )
        except (OSError, RuntimeError):
            return
        self._context_request = request_id
        self._context_deadline = time.monotonic() + _CONTEXT_USAGE_WAIT_SECONDS

    def _context_response(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Read the CLI's answer to ``get_context_usage`` and merge it into the last usage.

        Args:
            record: A ``control_response`` message; only the context answer is read.

        Returns:
            The last usage with the report's total, window, threshold, buffer
            and rows, or nothing when the answer has no total.
        """
        body = record.get("response")
        if isinstance(body, dict) and body.get("request_id") in _late_context_requests:
            _note_context_answer(self._binary, body.get("request_id"))
            return []
        if (
            self._context_request is None
            or not isinstance(body, dict)
            or body.get("request_id") != self._context_request
        ):
            return []
        self._context_request = None
        _note_context_answer(self._binary, None)
        answer = body.get("response")
        if body.get("subtype") != "success" or not isinstance(answer, dict):
            return []
        total = _optional_int(answer.get("totalTokens"))
        if total is None:
            return []
        rows, buffer_tokens = _context_rows(answer.get("categories"))
        window = _optional_int(answer.get("maxTokens")) or _optional_int(answer.get("rawMaxTokens"))
        last = self._usage
        self._usage = UsageUpdated(
            used_tokens=total,
            context_window=window or self._context_window,
            input_tokens=last.input_tokens if last else None,
            cached_input_tokens=last.cached_input_tokens if last else None,
            output_tokens=last.output_tokens if last else None,
            reasoning_tokens=last.reasoning_tokens if last else None,
            cost_usd=last.cost_usd if last else None,
            cache_write_tokens=last.cache_write_tokens if last else 0,
            auto_compact_threshold=_optional_int(answer.get("autoCompactThreshold")),
            buffer_tokens=buffer_tokens,
            rows=rows,
            row_items=row_items(rows, _context_items(answer, self._cwd)),
            count_method="cli" if rows else None,
        )
        return [self._usage]

    async def _stop_process(self) -> None:
        """Stop the CLI's process group, and remove its folder, so a cold start can follow."""
        proc = self._proc
        if proc is not None:
            await stop_cli(proc, _TERM_GRACE_SECONDS)
        for task in (self._stderr_task, self._reader):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, ValueError):
                    await task
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None
        self._proc = self._stderr_task = self._reader = None
        self._early.clear()
        self._stderr_tail.clear()
        self._open_tasks.clear()
        self._paused_tasks.clear()
        self._task_calls.clear()
        self._texts.clear()
        self._schedules.clear()
        self._reply_due = False
        self._goal, self._mcp_checked = None, False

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
        self._spent = self._spent_before = None if resume_id else 0.0
        # A file keeps the bearer token off argv, where any local user could read it in ps.
        self._tmpdir = tempfile.TemporaryDirectory(
            prefix="skynet-claude-", dir=config.launcher.parent if config.launcher else None
        )
        path = Path(self._tmpdir.name) / "mcp.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(mcp_config(config), handle)
        if IS_WINDOWS:
            # A Windows command line ends at 32,767 characters, so ``initialize`` sends the prompt over stdin.
            config = replace(config, system_prompt="")
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            *claude_argv(binary, config, path, resume_id, resume_at)[1:],
            cwd=str(config.cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_LINE_LIMIT,
        )
        kept_clis.record_cli(self._proc)
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        """Keep the last stderr lines, so a full pipe cannot stall the CLI."""
        assert self._proc is not None
        assert self._proc.stderr is not None
        # A kept CLI moves to the next turn's session, so the task holds its own pipe and tail.
        stderr, tail = self._proc.stderr, self._stderr_tail
        while line := await stderr.readline():
            tail.append(line.decode(errors="replace").rstrip())

    async def _read_line(self, wait_seconds: float | None) -> bytes | None:
        """Read one stdout line; a read that times out stays pending for the next call.

        Args:
            wait_seconds: Seconds to wait, or ``None`` to wait for the line.

        Returns:
            The line, ``b""`` at EOF, or ``None`` when the wait timed out.
        """
        if self._early:
            return self._early.popleft()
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
            resume_id=self._session_id if self._session_open else None,
            stop_reason="error",
            error=detail or f"Claude Code exited with code {code} before the turn ended.",
        )

    async def _read_after_result(self, prompt: str, attachments: bool, suggest: bool) -> list[ProviderEvent]:
        """Read the session title, the context report and the ``prompt_suggestion`` after the result.

        The CLI can exit at stdin close before it answers ``generate_session_title`` or
        ``get_context_usage``, so stdin stays open until both answers come or their waits end.
        A CLI that stays up for the next turn keeps stdin open and never reaches EOF, so the
        turn waits only briefly for its suggestion.

        Args:
            prompt: The turn's prompt.
            attachments: Whether the turn had attachments.
            suggest: Whether the CLI writes a suggestion. A kept CLI holds the turn for nothing else.

        Returns:
            The session title and the context report, if they came, then the
            suggestions worth offering.
        """
        proc = self._proc
        if proc is None or proc.stdin is None:
            return []
        events: list[ProviderEvent] = []
        suggestions: list[str] = []
        keep = self._keep_key is not None
        self._stray = False
        started = time.monotonic()
        # Zero while the title wait runs; then the end of the suggestion wait.
        deadline = 0.0
        suggested = not suggest
        while True:
            if not deadline and self._title_request is None and self._context_request is None:
                if keep:
                    deadline = started + _LIVE_SUGGESTION_SECONDS
                else:
                    with contextlib.suppress(OSError, RuntimeError):
                        proc.stdin.close()
                    deadline = time.monotonic() + _SUGGESTION_WAIT_SECONDS
            if deadline and keep and suggested:
                break
            waits = [
                end
                for request, end in (
                    (self._title_request, self._title_deadline),
                    (self._context_request, self._context_deadline),
                )
                if request is not None
            ]
            remaining = (deadline or min(waits)) - time.monotonic()
            if remaining <= 0:
                if deadline:
                    break
                now = time.monotonic()
                if self._title_request is not None and self._title_deadline <= now:
                    self._title_request = None
                if self._context_request is not None and self._context_deadline <= now:
                    _note_context_timeout(self._binary, self._context_request)
                    self._context_request = None
                continue
            line = await self._read_line(remaining)
            if line is None:
                continue
            if not line:
                break
            events += _between_turns_notice(line, self._titles, self._denials)
            if keep and self._on_wake is not None and not _is_idle_output(line) and _is_task_output(line):
                ended = _note_task(line, self._open_tasks, self._paused_tasks, self._texts)
                if ended is not None:
                    self._reply_due = True
                    events += self._settle_task(ended)
                continue
            answer = _between_turns_answer(line, self._full_access, self._on_wake is not None) if keep else None
            if answer is not None:
                await self._send(answer)
                continue
            if keep and self._on_wake is not None and not _is_idle_output(line):
                if not _begins_turn(line) and not _is_request(line):
                    continue
                # The CLI began a turn by itself, as after background tasks end, or a background subagent
                # asks the user; a wake turn streams it.
                self._early.appendleft(line)
                break
            if keep and not _is_idle_output(line):
                # A turn the CLI started by itself; reading on would hide it from the next turn's check.
                self._stray = True
                break
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if isinstance(record, dict) and record.get("type") == "prompt_suggestion":
                    suggested = True
                    text = offerable_suggestion(record.get("suggestion"), prompt, attachments)
                    # A CLI kept for its background work can still have the setting of an earlier turn.
                    if suggest and text is not None and text not in suggestions:
                        suggestions.append(text)
                elif isinstance(record, dict) and record.get("type") == "control_response":
                    events += self._title_response(record) + self._context_response(record)
                    events += self._mcp_response(record)
        if suggestions:
            events.append(PromptSuggestions(suggestions=tuple(suggestions)))
        return events

    async def _ask_title(self) -> None:
        """Ask the CLI to name the new session, once, right after the first prompt goes out."""
        self._title_request = self._new_request_id()
        self._title_deadline = time.monotonic() + _TITLE_WAIT_SECONDS
        description, self._title_message = self._title_message, ""
        await self._send(
            {
                "type": "control_request",
                "request_id": self._title_request,
                "request": {"subtype": "generate_session_title", "description": description, "persist": False},
            }
        )

    def _title_response(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Read the CLI's answer to ``generate_session_title``.

        Args:
            record: A ``control_response`` message; only the title answer is read.

        Returns:
            A ``SessionTitled`` when the CLI wrote a title, else nothing.
        """
        body = record.get("response")
        if self._title_request is None or not isinstance(body, dict) or body.get("request_id") != self._title_request:
            return []
        self._title_request = None
        response = body.get("response")
        title = response.get("title") if body.get("subtype") == "success" and isinstance(response, dict) else None
        return [SessionTitled(title=title.strip())] if isinstance(title, str) and title.strip() else []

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

    async def _send(self, message: dict[str, Any]) -> bool:
        """Write one stream-json line to the CLI.

        Args:
            message: The message.

        Returns:
            Whether the CLI still ran to read it.
        """
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None or proc.stdin.is_closing():
            return False
        try:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            return False
        return True

    async def _reply(self, request_id: str, response: dict[str, Any]) -> bool:
        """Answer a control request from the CLI.

        Args:
            request_id: The CLI's request id.
            response: The success body.

        Returns:
            Whether the CLI still ran to read it.
        """
        return await self._send(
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

    def _end_asked(self, call_ids: list[str], output: str, is_error: bool) -> None:
        """Queue the end of rows that only a permission request opened; other rows end with the CLI's result.

        Args:
            call_ids: The calls to end.
            output: The text to show as the result.
            is_error: Whether the calls failed.
        """
        for call_id in call_ids:
            if call_id in self._asked:
                del self._asked[call_id]
                self._ended.add(call_id)
                self._finished_tools.add(call_id)
                self._ends.append(ToolFinished(call_id=call_id, output=output, is_error=is_error))

    def _script_of(self, call_id: str, request: dict[str, Any]) -> str | None:
        """Find the script that makes a call, only when no other script can be the one.

        Args:
            call_id: The call's id.
            request: The ``can_use_tool`` request.

        Returns:
            The script's call id, or ``None`` when it is not certain.
        """
        # A subagent runs scripts too, and its script can have no row here.
        if not self._code_mode or not call_id.startswith(_NESTED_IDS) or request.get("agent_id") or self._open_tasks:
            return None
        return next(iter(self._scripts)) if len(self._scripts) == 1 else None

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
        if name in _TASK_TOOLS and isinstance(tool_input, dict):
            self._task_inputs[call_id] = tool_input
        if name in _SCHEDULE_TOOLS and isinstance(tool_input, dict):
            self._schedule_inputs[call_id] = tool_input
        if name == _SCRIPT_TOOL:
            self._scripts.add(call_id)
        server, tool = mcp_name(name)
        return [
            ToolStarted(
                call_id=call_id,
                name=name,
                title=_row_title(name, tool_input),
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
            self._session_open = True
        parent = record.get("parent_tool_use_id") or None
        if kind in ("assistant", "user") and parent is None and isinstance(record.get("uuid"), str):
            self._known.append(record["uuid"])
        if kind == "stream_event":
            if parent is not None:
                # T3 shows a subagent's text from its whole messages, not from its partial stream.
                return []
            # The model answers, so no limit holds the turn.
            self._limit_error = ""
            return self._stream_event(record)
        if kind == "assistant":
            _note_text(record, self._texts)
            if parent is not None and parent not in self._started_tools:
                # A background agent of an earlier turn: this turn has no row to put its work under.
                return []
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
            body = record.get("response")
            if isinstance(body, dict):
                # A late context answer can come in the next turn's stream.
                _note_context_answer(None, body.get("request_id"))
            self._move_response(record)
            return self._title_response(record) + self._mcp_response(record)
        if kind == "control_cancel_request":
            request_id = str(record.get("request_id"))
            approval = self._pending.pop(request_id, None)
            question = self._inputs.pop(request_id, None)
            return [] if approval is None and question is None else [RequestWithdrawn(request_id)]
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
        if parent is None:
            self._auth_failed = record.get("error") == "authentication_failed"
        content = (record.get("message") or {}).get("content") or []
        events: list[ProviderEvent] = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("tool_use", "server_tool_use", "mcp_tool_use"):
                name = str(block.get("name") or "")
                if not str(block.get("id") or "").startswith(_NESTED_IDS):
                    # The CLI reports this call itself, so its result ends the row.
                    self._asked.pop(str(block.get("id") or ""), None)
                events += self._tool_started(str(block.get("id") or ""), name, block.get("input"), parent)
                if parent is None and block.get("type") == "tool_use":
                    given = block.get("input")
                    in_background = isinstance(given, dict) and given.get("run_in_background") is True
                    self._running_calls[str(block.get("id") or "")] = (
                        time.monotonic(),
                        str((record.get("message") or {}).get("id") or ""),
                        name in _MOVABLE_TOOLS and not in_background,
                    )
                plan = todo_plan(block.get("input")) if name == "TodoWrite" and parent is None else None
                if plan is not None:
                    events.append(plan)
            elif str(block.get("type")).endswith("_tool_result") and block.get("tool_use_id") in self._started_tools:
                # Claude's servers ran this tool, so no user message brings its result.
                result = block.get("content")
                failed = isinstance(result, dict) and str(result.get("type")).endswith("_error")
                self._finished_tools.add(block["tool_use_id"])
                events.append(
                    ToolFinished(
                        call_id=block["tool_use_id"],
                        output=_server_result_text(result),
                        is_error=failed or block.get("is_error") is True,
                    )
                )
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
            self._running_calls.pop(call_id, None)
            if call_id in self._ended:
                continue
            self._asked.pop(call_id, None)
            self._finished_tools.add(call_id)
            tail = self._tails.pop(call_id, None)
            if tail is not None:
                text = tail.read(self._tail_root) + tail.decoder.decode(b"", final=True)
                if text:
                    events.append(ToolOutputDelta(call_id=call_id, text=text))
            name = self._tool_names.get(call_id, "")
            asked_schedule = self._schedule_inputs.pop(call_id, {})
            schedule = None if block.get("is_error") else claude_messages.schedule_change(name, detail)
            if schedule is not None:
                schedule_id, fires_at, is_set = schedule
                self._schedules.pop(schedule_id, None)
                if is_set:
                    self._schedules[schedule_id] = _scheduled_prompt(
                        schedule_id, fires_at, asked_schedule, detail or {}
                    )
            command = _command_output(detail) if tool_kind(name) == "command" else None
            background = isinstance(detail, dict) and detail.get("status") == "async_launched"
            if call_id in self._scripts and not background:
                self._scripts.discard(call_id)
                # A nested call with no certain script ends with the last open script.
                nested = [
                    asked
                    for asked, script in self._asked.items()
                    if script == call_id or (script is None and not self._scripts and asked.startswith(_NESTED_IDS))
                ]
                self._end_asked(nested, _NO_RESULT, is_error=bool(block.get("is_error")))
                events += self._ends
                self._ends.clear()
            output = command if command is not None else _tool_result_text(block.get("content"))
            events.append(
                ToolFinished(
                    call_id=call_id,
                    output=output,
                    is_error=bool(block.get("is_error")),
                    changes=file_changes(name, detail),
                    background=background,
                    images=tool_images.part_images(block.get("content")),
                )
            )
            task = self._task_inputs.pop(call_id, None)
            if task is not None and not block.get("is_error"):
                if self._tasks is None:
                    self._tasks = _saved_tasks(self._tasks_root / (self._task_list or self._session_id or "-"))
                plan = _apply_task(self._tasks, name, task, detail, output)
                if plan is not None:
                    events.append(plan)
        return events

    def _system(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate a ``system`` message: compaction, retries, warnings and task output.

        Args:
            record: A ``system`` message.

        Returns:
            The events.
        """
        subtype = record.get("subtype")
        if subtype in ("init", "status") and isinstance(record.get("permissionMode"), str):
            self._full_access = record["permissionMode"] == "bypassPermissions"
        if subtype == "permission_denied":
            text = claude_messages.denial_text(record, self._titles)
            if not text or text in self._denials:
                return []
            self._denials.add(text)
            return [Notice(level="info", message=text)]
        if subtype == "init":
            self._reply_due = False
            # A turn at the time of a schedule is its turn.
            now = time.time() + _SCHEDULE_EARLY_SECONDS
            self._schedules = {
                key: prompt
                for key, prompt in self._schedules.items()
                if (prompt.until if prompt.fires_at is None else prompt.fires_at) > now
            }
            tools = record.get("tools")
            names = tuple(name for name in tools if isinstance(name, str)) if isinstance(tools, list) else ()
            return [ToolsListed(names)] if names else []
        if subtype == "compact_boundary":
            metadata = record.get("compact_metadata") or {}
            trigger: Literal["auto", "manual"] = "manual" if metadata.get("trigger") == "manual" else "auto"
            events: list[ProviderEvent] = [ContextCompacted(trigger=trigger)]
            post = _int(metadata.get("post_tokens"))
            if post > 0:
                events.append(UsageUpdated(used_tokens=post, context_window=self._context_window))
            return events
        if subtype == "status" and record.get("status") == "compacting":
            return [ContextCompacting()]
        if subtype == "status" and record.get("compact_result") == "failed" and not self._interrupted:
            reason = _strip_vt(record.get("compact_error"))
            if reason in _SKIPPED_COMPACTIONS:
                return [ContextCompacting(active=False)]
            # Claude names some failures only with a code, such as ``media_unstrippable``.
            message = reason if reason and " " in reason else "Context compaction failed"
            return [ContextCompacting(active=False), Notice(level="error", message=message)]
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
            if _HOOK_BLOCK.search(content) or record.get("prevent_continuation") is True:
                # The CLI repeats the whole prompt after the reason.
                content = content.partition("\n\nOriginal prompt: ")[0].strip()
                if not self._last_usage:
                    # The result that follows says "success" with nothing in it, so the reason becomes the turn's end.
                    self._hook_block = shorten(content, 300, placeholder="...")
                    return []
            return [Notice(level="warning", message=content)]
        if subtype == "notification" and record.get("key") == "fast-mode-overage-rejected":
            content = _strip_vt(record.get("text"))
            return [Notice(level="warning", message=content)] if content else []
        if subtype == "model_refusal_fallback":
            content = _strip_vt(record.get("content"))
            return [Notice(level="warning", message=content)] if content else []
        task_id = record.get("task_id")
        if subtype == "task_started":
            if isinstance(task_id, str):
                self._open_tasks.add(task_id)
                self._titles[task_id] = shorten(_strip_vt(record.get("description")), 80, placeholder="...")
                if isinstance(record.get("tool_use_id"), str):
                    self._task_calls[task_id] = record["tool_use_id"]
            self._track_subagent(record)
            self._tail_task(record)
        ended = _task_ended(record, self._paused_tasks)
        if ended is not None:
            self._open_tasks.discard(task_id)
            call_id = self._task_calls.get(str(task_id))
            if call_id not in self._started_tools or call_id in self._finished_tools:
                self._reply_due = True
            return self._settle_task(ended)
        return []

    def _asker(self, request: dict[str, Any]) -> str:
        """Name the background subagent that asks (T3 ``backgroundAgentAsking``).

        Args:
            request: The control request body.

        Returns:
            The subagent's title; empty when the main agent or a subagent that it waits for asks.
        """
        agent_id = str(request.get("agent_id") or "")
        call_id = self._task_calls.get(agent_id)
        if agent_id not in self._open_tasks or (call_id in self._started_tools and call_id not in self._finished_tools):
            return ""
        return self._titles.get(agent_id, "")

    def _track_subagent(self, record: dict[str, Any]) -> None:
        """Remember which task a subagent call started, so ``stop_subagent`` can name it.

        T3 maps only ``local_bash`` tasks to commands; every other task is a subagent.

        Args:
            record: A ``task_started`` message.
        """
        call_id, task_id = record.get("tool_use_id"), record.get("task_id")
        if record.get("task_type") != "local_bash" and isinstance(call_id, str) and isinstance(task_id, str):
            self._subagents[call_id] = task_id

    def _settle_task(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Record a task's outcome and give it to a waiting ``stop_subagent``.

        Args:
            record: The message that ended the task, from :func:`_task_ended`.

        Returns:
            A ``BackgroundEnded`` when the call that started the task is known.
        """
        task_id, status = record.get("task_id"), record.get("status")
        if not isinstance(task_id, str) or not isinstance(status, str):
            return []
        # T3's ``claudeTaskOutcome``: any other status is a failure.
        self._task_outcomes[task_id] = outcome = _TASK_OUTCOMES.get(status, "failed")
        waiter = self._stop_waiters.get(task_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(outcome)
        call_id = self._task_calls.pop(task_id, None)
        if call_id is None:
            return []
        return [_task_end(record, call_id, self._tail_root, self._texts.pop(call_id, ""))]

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
        """Read a rate-limit event for the usage bars and announce a blocking usage limit.

        Args:
            record: A ``rate_limit_event`` message.

        Returns:
            A ``Notice`` and a ``UsageLimitReached`` the first time a limit blocks, else nothing.
        """
        info = record.get("rate_limit_info")
        if not isinstance(info, dict):
            return []
        cli_quota.note_claude_limit(self._account_id(), info, self._overage_included)
        return self._limit_notice(info)

    def _account_id(self) -> str:
        """Name the account that this session uses.

        Returns:
            The added account's id, which is the name of its folder, or the first account's id.
        """
        return Path(self._account).name if self._account else cli_accounts.FIRST

    def _usage_response(self, record: dict[str, Any]) -> None:
        """Give the limits to the usage bars, and keep the model that the overage-included window counts.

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
        cli_quota.note_claude_usage(self._account_id(), response)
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
            A ``Notice`` and a ``UsageLimitReached`` the first time, else nothing.
        """
        window = info.get("rateLimitType")
        if (
            info.get("status") != "rejected"
            or info.get("overageStatus") in ("allowed", "allowed_warning")
            or info.get("isUsingOverage") is True
            or info.get("overageInUse") is True
        ):
            if window == self._limit_window:
                self._limit_error = ""
            return []
        message = _usage_limit_notice(info, time.time(), self._overage_included)
        if not self._limit_error:
            self._limit_deadline = time.monotonic() + _USAGE_LIMIT_GRACE_SECONDS
        self._limit_error, self._limit_window = message, window
        key = f"{info.get('rateLimitType') or 'unknown'}:{info.get('resetsAt') or 'unknown'}"
        if key in self._announced_limits:
            return []
        self._announced_limits.add(key)
        resets_at = info.get("resetsAt")
        return [
            Notice(level="error", message=message, kind="rate_limit"),
            UsageLimitReached(
                float(resets_at) if isinstance(resets_at, int | float) else None,
                window if window in _MODEL_WINDOWS else None,
                {"five_hour": "5h", "seven_day": "7d"}.get(str(window)),
            ),
        ]

    def _command_lifecycle(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Track the CLI's handling of the queued prompt and of queued steers.

        Args:
            record: A ``command_lifecycle`` message.

        Returns:
            The held turn end when the CLI dropped the last open steer, an error end when it
            dropped the prompt, else nothing.
        """
        command = record.get("command_uuid")
        if command is not None and command == self._prompt_uuid:
            waited = self._prompt_queued
            self._prompt_queued = record.get("state") == "queued"
            if waited and record.get("state") in ("cancelled", "discarded", "refused"):
                return [
                    TurnCompleted(
                        resume_id=self._session_id,
                        stop_reason="interrupted" if self._interrupted else "error",
                        error=None if self._interrupted else "Claude Code did not run the message.",
                    )
                ]
            return []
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
        total_input, cached, output, writes = _token_usage(usage)
        self._usage = UsageUpdated(
            used_tokens=total_input + output,
            context_window=self._context_window,
            input_tokens=total_input,
            cached_input_tokens=cached,
            output_tokens=output,
            cost_usd=cost_usd,
            cache_write_tokens=writes,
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
        form = elicitation_input(request) if request.get("subtype") == "elicitation" else None
        if form is not None:
            self._inputs[request_id] = {"form": form}
            return [UserInputRequested(request_id=request_id, questions=form.questions)]
        answer = _automatic_answer(request_id, request)
        if answer is not None:
            await self._send(answer)
            return []
        tool_name = str(request.get("tool_name") or "")
        raw_input = request.get("input")
        tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
        tool_use_id = request.get("tool_use_id")
        automatic = _bypass_reply(request) if self._full_access else None
        if automatic is not None:
            # The agent's own line adds the row; the request does not say which agent asks.
            await self._reply(request_id, automatic)
            return []
        call_id = str(tool_use_id or "")
        script = self._script_of(call_id, request)
        # An ask of a background subagent opens no row: the CLI sends no line that would end it.
        quiet = tool_name == "Agent" or self._asks_only
        events = [] if quiet else self._tool_started(call_id, tool_name, tool_input, script)
        if events and self._code_mode:
            self._asked[call_id] = script
        reason = _strip_vt(request.get("decision_reason"))
        tool_use = {} if tool_use_id is None else {"toolUseID": tool_use_id}
        asker = self._asker(request)
        if tool_name == "AskUserQuestion":
            self._inputs[request_id] = {"input": tool_input, "tool_use_id": tool_use_id}
            questions = tuple(
                replace(question, header=" · ".join(filter(None, (asker, question.header))))
                for question in user_input_questions(tool_input)
            )
            events.append(UserInputRequested(request_id=request_id, questions=questions))
            return events
        if tool_name == "ExitPlanMode":
            plan = tool_input.get("plan")
            if isinstance(plan, str) and plan.strip():
                events.append(ProposedPlan(markdown=plan.strip()))
            await self._reply(request_id, {"behavior": "deny", "message": _PLAN_CAPTURED, **tool_use})
            return events
        command = tool_input.get("command")
        command = command if isinstance(command, str) and command.strip() else None
        prompt = (
            command
            or request.get("title")
            or request.get("description")
            or request.get("decision_reason")
            or summarize_tool(tool_name, tool_input)
        )
        suggestions = request.get("permission_suggestions")
        once = False
        if (self._code_mode or self._planning) and isinstance(suggestions, list):
            # "Allow for this chat" must not put a code mode session in auto mode, see ``_code_mode``. In a plan
            # turn, no other mode may take the place of plan mode.
            kept = [
                item
                for item in suggestions
                if not (
                    isinstance(item, dict)
                    and item.get("type") == "setMode"
                    and (self._planning or item.get("mode") == "auto")
                )
            ]
            # An empty list means that the CLI suggests nothing, and then the answer allows the whole tool.
            once = bool(suggestions) and not kept
            suggestions = kept
        self._pending[request_id] = {
            "tool_name": tool_name,
            "input": tool_input,
            "tool_use_id": tool_use_id,
            "suggestions": suggestions,
            "once": once,
        }
        suppress = request.get("suppress_always_allow_rule") or request.get("suppressAlwaysAllowRule")
        server, tool = mcp_name(tool_name)
        events.append(
            ApprovalRequested(
                request_id=request_id,
                kind=approval_kind(tool_name),
                # The card shows a command in its scroll box, as Codex sends it, so a long one is seen whole.
                title="" if command else str(prompt),
                detail=command or ("" if reason == prompt else reason),
                input=tool_input,
                reason="\n".join(filter(None, (asker, "" if reason == prompt else reason))),
                session_scope=suppress is not True and not once,
                mcp_server=server,
                mcp_tool=tool,
            )
        )
        return events

    def _result(self, record: dict[str, Any]) -> list[ProviderEvent]:
        """Translate a ``result`` message; a result before an open steer is held.

        A result that comes while the prompt still waits in the CLI's queue belongs to another
        turn. A resumed CLI first reports the background agents that its last process left
        unfinished, in a turn of its own.

        Args:
            record: The ``result`` message.

        Returns:
            The final usage and the turn's end, only the usage while a steer is open, or nothing
            while the prompt is queued.
        """
        total = record.get("total_cost_usd")
        cost_usd = None
        if isinstance(total, int | float):
            self._spent = float(total)
            if self._spent_before is not None:
                # A total below the last one started again from zero.
                cost_usd = self._spent - (self._spent_before if self._spent >= self._spent_before else 0.0)
        if self._prompt_queued and not self._interrupted:
            self._spent_before = self._spent
            self._joined = True
            self._auth_failed = False
            self._limit_error = ""
            self._last_usage = {}
            return []
        events: list[ProviderEvent] = []
        model_usage = record.get("modelUsage")
        if isinstance(model_usage, dict):
            windows = [_int(item.get("contextWindow")) for item in model_usage.values() if isinstance(item, dict)]
            self._context_window = max(windows, default=0) or self._context_window
        if self._last_usage:
            events.append(self._usage_event(self._last_usage, cost_usd))
        elif isinstance(record.get("usage"), dict):
            events.append(self._usage_event(record["usage"], cost_usd))
        if self._interrupted:
            return [*events, TurnCompleted(resume_id=self._session_id, stop_reason="interrupted")]
        refused = bool(self._limit_error) and not record.get("result")
        failed = record.get("is_error") or claude_messages.failed_quietly(record)
        if failed or record.get("subtype") != "success" or refused:
            text = claude_messages.error_text(record, limited=bool(self._limit_error))
            return [
                *events,
                TurnCompleted(
                    resume_id=self._session_id,
                    stop_reason="error",
                    error=str(text or self._hook_block or self._limit_error or record.get("subtype") or "error"),
                    signed_out=self._auth_failed,
                ),
            ]
        echoed = record.get("user_message_uuids")
        echoed = [item for item in echoed if isinstance(item, str)] if isinstance(echoed, list) else []
        if isinstance(record.get("user_message_uuid"), str):
            echoed.append(record["user_message_uuid"])
        self._steers.difference_update(echoed)
        slow = claude_messages.fast_mode_text(record, self._last_usage) if self._wants_fast else ""
        if slow:
            events += _tell_once(self._session_id, slow)
        done = TurnCompleted(resume_id=self._session_id, joined=self._joined)
        if self._hook_block and not self._last_usage:
            done = replace(done, stop_reason="error", error=self._hook_block)
        if self._steers and echoed:
            # The CLI answers the queued steer in a second result; hold this one until then.
            self._held = done
            return events
        return [*events, done]


async def _signed_out(folder: Mapping[str, str]) -> bool:
    """Ask ``claude auth status`` whether nobody is signed in to the account that a chat uses.

    Args:
        folder: The folder variable of an added account; empty for the first account.

    Returns:
        Whether the CLI said so; a failure or no answer in time is not such an answer.
    """
    # The first account runs on the account signed in to Skynet, which the CLI's own status does not show.
    if not folder and await asyncio.to_thread(claude_login_token, settings):
        return False
    binary = await asyncio.to_thread(find_claude)
    if binary is None:
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            "auth",
            "status",
            "--json",
            env={**claude_env(), **folder},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            **new_group_kwargs(),
        )
    except OSError:
        return False
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), _AUTH_STATUS_SECONDS)
        status = json.loads(stdout)
    except (TimeoutError, ValueError):
        return False
    finally:
        await kill_cli(proc)
    return isinstance(status, dict) and status.get("loggedIn") is False


async def _ask_models(binary: str, token: str | None, folder: Mapping[str, str]) -> list[ClaudeModel]:
    """Ask Claude Code which models it offers, with no prompt and so no model call.

    Args:
        binary: The ``claude`` binary.
        token: The token of the account signed in to Skynet, which a chat of the first account uses first.
        folder: The folder variable of an added account; empty for the first account.

    Returns:
        The models in the CLI's order; empty for a failure or no answer in time.
    """
    env = {**claude_env(), **folder}
    # With this switch, the CLI can keep an old model catalog.
    env.pop("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", None)
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    with tempfile.TemporaryDirectory(prefix="skynet-claude-models-", ignore_cleanup_errors=True) as cwd:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cli_argv(binary),
                *CLAUDE_LIST_ARGS,
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                **new_group_kwargs(),
                limit=_LINE_LIMIT,
            )
        except OSError:
            return []
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            async with asyncio.timeout(_MODEL_LIST_SECONDS):
                proc.stdin.write(f"{CLAUDE_INITIALIZE}\n".encode())
                await proc.stdin.drain()
                async for line in proc.stdout:
                    if b'"control_response"' in line:
                        return parse_claude_models(line.decode(errors="replace"))
        except (TimeoutError, OSError, ValueError):
            return []
        finally:
            await kill_cli(proc)
    return []


# Each account's last answer: what it is for, when it ends, and the models.
_listed: dict[tuple[tuple[str, str], ...], tuple[tuple[Any, ...], float, list[ClaudeModel]]] = {}
_list_lock = asyncio.Lock()


async def _cli_models(folder: Mapping[str, str]) -> list[ClaudeModel]:
    """Return the models that Claude Code names, from the cache or from one read.

    An update replaces the binary, so the next list comes from the new version at once.

    Args:
        folder: The folder variable of an added account; empty for the first account.

    Returns:
        The models; empty when the CLI is missing or gave no answer.
    """
    account = tuple(sorted(folder.items()))
    binary = await asyncio.to_thread(find_claude)
    if binary is None:
        return []
    async with _list_lock:
        generation = login_generation()
        # Only the first account runs on the account signed in to Skynet, and only with no sign-in of the Mac's own.
        token = None if folder else await asyncio.to_thread(claude_login_token, settings)
        if token and await asyncio.to_thread(mac_signed_in):
            token = None
        try:
            real = await asyncio.to_thread(Path(binary).resolve, True)
            changed = (await asyncio.to_thread(real.stat)).st_mtime_ns
        except OSError:
            return []
        key = (real, changed, generation, bool(token))
        last = _listed.get(account)
        if last is not None and last[0] == key and time.monotonic() < last[1]:
            return last[2]
        models = await _ask_models(binary, token, folder)
        logger.info("Claude Code listed %d models", len(models))
        keep = _MODEL_LIST_CACHE_SECONDS if models else _MODEL_LIST_RETRY_SECONDS
        _listed[account] = (key, time.monotonic() + keep, models)
        return models


def _catalog_models(folder: Mapping[str, str]) -> tuple[list[ClaudeModel], frozenset[str]]:
    """Read the newest model catalog that Claude Code saved on this host.

    Its picker shows the older models of this file behind a "more" row, and the CLI's answer leaves them out.

    Args:
        folder: The folder variable of an added account; empty for the first account.

    Returns:
        The models, and the ids that the catalog turns off; both empty with no readable file.
    """
    saved = _config_dir({**claude_env(), **folder}) / "cache" / "model-catalog"
    try:
        newest = max(saved.glob("*-cc.json"), key=lambda path: path.stat().st_mtime)
        return parse_claude_catalog(newest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], frozenset()


def _known_models() -> list[ClaudeModel]:
    """Return Skynet's own table of Claude models.

    Returns:
        The models, in the table's order.
    """
    return [
        ClaudeModel(
            CLI_MODELS["claude"][slug],
            label,
            tuple(level for level in _EFFORTS if level != "xhigh" or slug not in _NO_XHIGH),
            cli_fast("claude", slug),
        )
        for slug, label in CLI_LABELS["claude"].items()
    ]


def _auto_mode_disabled(folder: Mapping[str, str]) -> bool:
    """Tell whether a Claude Code settings file of an account turns its auto mode off (T3 ``ClaudeModeAvailability``).

    Args:
        folder: The folder variable of the added account; empty for the first account.

    Returns:
        Whether the organization's settings or the account's settings hold ``disableAutoMode``.
    """
    config_dir = _config_dir({**claude_env(), **folder})
    files = [
        *claude_policy.policy_files(_MANAGED_SETTINGS_DIR, config_dir),
        config_dir / "settings.json",
    ]
    for path in files:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        permissions = document.get("permissions")
        nested = permissions.get("disableAutoMode") if isinstance(permissions, dict) else None
        if "disable" in (document.get("disableAutoMode"), nested):
            return True
    return False


def _is_internal(name: str) -> bool:
    """Tell whether Claude Code lists a command that only a session of its own servers can run.

    Args:
        name: The command.

    Returns:
        Whether the menu must leave it out.
    """
    return name.startswith("__") or name == "workflow-launch-exec"


async def _list_commands(folder: Path, env: Mapping[str, str]) -> list[CliCommand]:
    """Ask Claude Code for its commands in a folder, with no prompt and so no model call.

    The answer leaves out what only the terminal can run. It also has no MCP prompts, because the user's MCP
    servers do not start for a list.

    Args:
        folder: The folder.
        env: The account's folder variable.

    Returns:
        The commands.

    Raises:
        OSError: When Claude Code does not start or gives no list.
    """
    binary = find_claude()
    if binary is None:
        raise OSError("claude is not installed")
    proc = await asyncio.create_subprocess_exec(
        *cli_argv(binary),
        *CLAUDE_LIST_ARGS,
        cwd=folder,
        env={**claude_env(), **env},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        **new_group_kwargs(),
        limit=_LINE_LIMIT,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        request = {"type": "control_request", "request_id": "commands", "request": {"subtype": "initialize"}}
        proc.stdin.write(f"{json.dumps(request)}\n".encode())
        await proc.stdin.drain()
        async for line in proc.stdout:
            if b'"control_response"' not in line:
                continue
            response = json.loads(line).get("response") or {}
            commands = (response.get("response") or {}).get("commands")
            if not isinstance(commands, list):
                break
            return clean(
                {**command, "hint": command.get("argumentHint")}
                for command in commands
                if isinstance(command, dict) and not _is_internal(str(command.get("name")))
            )
        raise OSError("claude gave no command list")
    finally:
        await kill_cli(proc)


class ClaudeCodeProviderFactory:
    """The module's ``PROVIDER``: finds ``claude``, lists its models and creates sessions."""

    provider_id = PROVIDER_ID
    label = "Claude Code"
    binary = "claude"
    _capabilities = frozenset(
        {
            "attachments",
            "auto_review",
            "background_work",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "own_skills",
            "plan_mode",
            "rollback",
            "steer",
            "stop_subagent",
            "todo_list",
            "tool_search",
            "user_input",
        }
    )

    @property
    def capabilities(self) -> frozenset[str]:
        """The features for the first account."""
        return self.account_capabilities({})

    def account_capabilities(self, folder: Mapping[str, str]) -> frozenset[str]:
        """Return the features, without the auto review when a settings file of the account turns it off.

        Args:
            folder: The folder variable of the added account; empty for the first account.

        Returns:
            The features.
        """
        return self._capabilities - {"auto_review"} if _auto_mode_disabled(folder) else self._capabilities

    def available(self) -> bool:
        """Return whether ``claude`` is on this host.

        Returns:
            Whether the binary is found.
        """
        return find_claude() is not None

    async def list_models(self) -> list[ProviderModel]:
        """List the models for the first account.

        Returns:
            One row per ``claude-code/<id>`` model, in the CLI's picker order.
        """
        return await self.list_account_models({})

    async def list_account_models(self, folder: Mapping[str, str]) -> list[ProviderModel]:
        """List the models that the installed Claude Code offers, so a CLI update brings its new models.

        The CLI's own answer is first, then its saved catalog. Skynet's table adds only the older models that
        ``--model`` still takes, and it is the whole list when the CLI gives nothing.

        Args:
            folder: The folder variable of the added account whose sign-in counts; empty for the first account.

        Returns:
            One row per ``claude-code/<id>`` model, in the CLI's picker order.
        """
        signed_out, live, (saved, off) = await asyncio.gather(
            _signed_out(folder), _cli_models(folder), asyncio.to_thread(_catalog_models, folder)
        )
        rows: dict[str, ClaudeModel] = {}
        for model in [*live, *saved, *(known for known in _known_models() if known.id not in off)]:
            row = rows.setdefault(model.id, model)
            # The CLI's answer can leave out a fact that its catalog has.
            rows[model.id] = row._replace(efforts=row.efforts or model.efforts, fast=row.fast or model.fast)
        models = [
            ProviderModel(
                id=row.id,
                label=row.label,
                efforts=row.efforts,
                fast=row.fast,
                options=_THINKING if _OPTIONAL_THINKING.search(row.id) else (),
            )
            for row in rows.values()
        ]
        return SignedOutModels(models) if signed_out else models

    async def list_commands(self, env: Mapping[str, str]) -> list[CliCommand]:
        """Return the CLI's slash commands, read in an empty folder so that no code of a project runs.

        Args:
            env: The account's folder variable.

        Returns:
            The commands.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-claude-", ignore_cleanup_errors=True) as empty:
            return await _list_commands(Path(empty), env)

    def create(self) -> ClaudeCodeSession:
        """Return a new session.

        Returns:
            The session.
        """
        return ClaudeCodeSession()

    async def prewarm(self, config: SessionConfig) -> bool:
        """Park a spare ``claude`` for a new chat's first turn.

        Args:
            config: The draft's config.

        Returns:
            Whether a fitting spare is parked.
        """
        return await prewarm(config)


PROVIDER = ClaudeCodeProviderFactory()
