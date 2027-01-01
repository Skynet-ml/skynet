"""Run a Mac app chat on the user's own ``codex`` CLI through ``codex app-server``, as T3 Code does.

Ported from T3 Code: ``apps/server/src/provider/CodexProvider.ts`` (initialize
params, ``model/list``), ``codexLaunchArgs.ts`` (``codexAppServerArgs``),
``CodexMcpElicitation.ts`` (``toMcpElicitationResponse``),
``CodexThreadRevert.ts`` (``revertCodexThread``), ``codexModelOptions.ts``
(service tier) and ``orchestration-v2/Adapters/CodexAdapter.ts`` (runtime mode
map, thread config, turn params, approval handlers and prompts, legacy review
decisions, item events, user input, plan mode, subagents, compaction, goals,
steering, fork and rollback).

The app-server speaks JSON-RPC without the ``jsonrpc`` field, one JSON object
per line on stdio. The CLI keeps its native tools, sandbox and approvals, and
reads its own sign-in from its own home. Skynet's MCP server joins the thread
through thread config; the CLI reads the bearer token from an environment
variable, so the token is never in argv or in the thread config Codex stores.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
import re
import shlex
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path, PurePath
from textwrap import shorten
from typing import Any, Literal

from core.async_tasks import log_failure
from core.local import cli_accounts, cli_quota, cli_settings, codex_turn_tiers, tool_images, wsl_engine, wsl_home
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    ContextCompacting,
    ContextItem,
    FileChange,
    GoalUpdated,
    InputOption,
    InputQuestion,
    ModelOption,
    ModelOptionChoice,
    Notice,
    PlanStep,
    PlanUpdated,
    ProposedPlan,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SignedOutModels,
    SubagentOutcome,
    TextDelta,
    ToolFinished,
    ToolImage,
    ToolKind,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    unsent_text,
)
from core.local.chat_providers.context_split import Counter, Parts, count_parts, estimated_split, shown_path
from core.local.chat_providers.elicitation import CANCEL, elicitation_input
from core.local.claude_code import cli_argv
from core.local.cli_accounts import AccountError, listing_env
from core.local.cli_commands import (
    CliCommand,
    CliHook,
    clean,
    clean_hooks,
    resolve_command,
    split_command,
)
from core.local.codex_cli import TOKEN_ENV, codex_env, find_codex
from core.platform_compat import new_group_kwargs

logger = logging.getLogger(__name__)

PROVIDER_ID = "codex-cli"
_CLIENT_NAME = "skynet"
_REQUEST_TIMEOUT_SECONDS = 60.0
# The shell in WSL writes it before it starts Codex.
_WSL_READY = "skynet-ready"
# T3: "Initialize normally answers in under a second; leave room for a slow first launch."
_INITIALIZE_TIMEOUT_SECONDS = 30.0
_STOP_GRACE_SECONDS = 3.0
_ACCOUNT_READ_SECONDS = 5.0
# How long one stop of a command or a subagent may take, first for Codex's answer and then for the end.
_STOP_CALL_SECONDS = 2.0
_GOAL_PAUSE_SECONDS = 10.0
_LIMITS_READ_SECONDS = 10.0
# T3's wait: Codex holds a rename back while another thread loads.
_MCP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_NAME_SECONDS = 10.0
_STANDARD_TIER = "default"
# T3 replaces Codex's own text of this tier, which does not say that it costs more.
_TIER_DESCRIPTIONS = {"ultrafast": "Even faster, more expensive"}
# T3's retry bounds. Codex answers -32001 when its queue is full.
_OVERLOADED = -32001
_INTERRUPT_RETRIES = 30
_INTERRUPT_RETRY_SECONDS = 1.0
_CAPACITY_RETRIES = 5
_LATE_INTERRUPT_RETRIES = 2
_RETRY_BASE_SECONDS = 2.0
_RETRY_MAX_SECONDS = 30.0
_LATE_INTERRUPT = {
    "type": "error",
    "status": 400,
    "error": {
        "type": "invalid_request_error",
        "message": "no active upstream websocket for response.interrupt",
    },
}
_TRY_AGAIN_AT = re.compile(
    r"[Tt]ry again at (?:([A-Z][a-z]{2}) (\d{1,2})(?:st|nd|rd|th), (\d{4}) )?(\d{1,2}:\d{2} [AP]M)\."
)
_EXIT_POLL_SECONDS = 1.0
# The tail of a background command's output, and the part of a subagent's report, that the chat keeps.
_END_OUTPUT_CHARS = 2_000
_REPORT_CHARS = 40_000
# One line can hold a whole base64 image, and a longer line would end the turn.
_STDOUT_LIMIT = 64 * 1024 * 1024
# Codex cuts a project's instruction files at this total size (its ``project_doc_max_bytes`` default).
_PROJECT_DOC_BYTES = 32 * 1024
_STDERR_TAIL = 4000
# T3's CODEX_T3_MCP_TOOL_TIMEOUT_SEC.
_MCP_TOOL_TIMEOUT_SECONDS = 65 * 60
# T3's CODEX_THREAD_CONFIG.
_THREAD_CONFIG: dict[str, Any] = {
    "tools.update_plan.enabled": True,
    "mcp_optional_startup_grace_ms": 10_000,
    "features.concurrent_reasoning_summaries": True,
}
_TOOL_ITEMS = {
    "commandExecution",
    "fileChange",
    "mcpToolCall",
    "dynamicToolCall",
    "webSearch",
    "imageGeneration",
    "imageView",
}
_TOOL_KINDS: dict[str, ToolKind] = {
    "commandExecution": "command",
    "fileChange": "file_change",
    "mcpToolCall": "mcp_tool",
    "webSearch": "web_search",
    "imageGeneration": "image_generation",
    "imageView": "file_read",
}
_ONCE_OPTION = re.compile(
    r"^(?:once|accept|approve|allow)(?:[_\s-]*(?:once(?:[_\s-]*only)?|this[_\s-]*time))?$", re.IGNORECASE
)
_V2_DECISIONS = {
    ApprovalDecision.ACCEPT: "accept",
    ApprovalDecision.ACCEPT_FOR_SESSION: "acceptForSession",
    ApprovalDecision.DECLINE: "decline",
    ApprovalDecision.CANCEL: "cancel",
}
_LEGACY_DECISIONS: dict[ApprovalDecision, Any] = {
    ApprovalDecision.ACCEPT: "approved",
    ApprovalDecision.ACCEPT_FOR_SESSION: "approved_for_session",
    ApprovalDecision.DECLINE: {"denied": {"rejection": "User declined the request."}},
    ApprovalDecision.CANCEL: "abort",
}
# The first Codex that keeps ``additionalContext`` when it compacts the thread. An older one loses it there, or
# ignores the field.
_CONTEXT_VERSION = (0, 171)
# Codex cuts the middle out of a longer context value: 10,000 tokens of 4 bytes.
_CONTEXT_BYTES = 40_000
# Codex's ``sandbox_workspace_write`` settings and their names in a turn's sandbox policy.
_WORKSPACE_SETTINGS = {
    "writable_roots": "writableRoots",
    "network_access": "networkAccess",
    "exclude_tmpdir_env_var": "excludeTmpdirEnvVar",
    "exclude_slash_tmp": "excludeSlashTmp",
}
# T3's isProviderSendTurnSupportedImageMimeType: the images Codex takes inline.
_NATIVE_IMAGE_TYPES = {"image/gif", "image/jpeg", "image/png", "image/webp"}
# T3's MAX_THREAD_GOAL_OBJECTIVE_CHARS.
_MAX_GOAL_CHARS = 4000
# T3's CODEX_GOAL_STATUSES.
_GOAL_STATUSES = {
    "active": "active",
    "paused": "paused",
    "blocked": "blocked",
    "usageLimited": "usage_limited",
    "budgetLimited": "budget_limited",
    "complete": "complete",
}
_NO_GOAL = ("", "cleared")
_GOAL_COMMAND = re.compile(r"^/goal(?:\s+([\s\S]*))?$", re.IGNORECASE)
_PLAN_STATUSES: dict[str, Literal["pending", "in_progress", "completed"]] = {
    "pending": "pending",
    "inProgress": "in_progress",
    "completed": "completed",
}
_SUBAGENT_GONE = {"shutdown", "notFound"}
_SUBAGENT_DONE = {"interrupted", "completed", "errored", *_SUBAGENT_GONE}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# T3's quoteGitPatchPath escapes.
_PATCH_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\a": "\\a",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\v": "\\v",
    "\f": "\\f",
    "\r": "\\r",
}
_PATCH_NEEDS_QUOTES = re.compile(r'["\\\x00-\x1f\x7f]')
_EOF = object()
# Put in the event queue when Codex starts a turn that nobody asked for.
_SELF_TURN = object()
# The user asks for a skill anywhere in a message, also with another currency sign or in bold (T3
# ``SKILL_MENTION_PATTERN``). An amount such as $20k is no skill.
_WIDE_MARKS = "\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65\u060c\u061b\u061f\u06d4"
_AMOUNT = "[0-9][0-9_]*(?:[kK]|[mMbBtT]n?|[eE][0-9]+)?"
_SKILL_MENTION = re.compile(
    rf"((?:^|(?<=\s)|(?<=[{_WIDE_MARKS}]))[*~]*)"
    r"[$\u00a2-\u00a5\u058f\u060b\u09f2\u09f3\u0e3f\u17db\u20a0-\u20cf\ufdfc\ufe69\uff04\uffe0\uffe1\uffe5\uffe6]"
    rf"(?!{_AMOUNT}(?:-{_AMOUNT})?(?![a-zA-Z0-9_-]|:[a-zA-Z0-9_-]))(?=[a-zA-Z0-9:_-]*[a-zA-Z])"
    r"([a-zA-Z0-9][a-zA-Z0-9_-]*(?::[a-zA-Z0-9_-]+)*)"
    rf"(?=\s|$|[{_WIDE_MARKS}]|[*~.,;:!?\u2026)\]}}\"'\u2019\u201d\u00bb]+(?=\s|$|[{_WIDE_MARKS}]))"
)
_REMOTE_SKILLS_SECONDS = 2.0
# How Codex refuses a thread that another client, an archive or a slow close still holds.
_INVALID_REQUEST = -32600
_THREAD_ARCHIVED = re.compile(r"\bsession \S+ is archived\b|\bcodex unarchive\b", re.IGNORECASE)
_THREAD_CLOSING = re.compile(r"\bthread \S+ is closing\b", re.IGNORECASE)
_THREAD_BUSY = (
    "This conversation is open in another Codex client, such as the Codex app, the Codex CLI, or an IDE extension. "
    "Codex lets one client write to a conversation at a time. Quit that client, then send your message again."
)
# A limit stopped the turn: the account's own limit, or a rate limit that can also be a short one.
_LIMIT_SURE = object()
_LIMIT_MAYBE = object()


# The app-server lists skills only. Skynet runs these built-ins of the terminal by their own requests, so they
# do not depend on the text a model gets. ``init`` has no request; the terminal sends a stored prompt too.
_BUILT_INS: tuple[dict[str, Any], ...] = (
    {"name": "compact"},
    {"name": "goal", "hint": "[objective|clear|edit|pause|resume]"},
    {"name": "review", "hint": "[instructions]"},
    {"name": "init"},
)
# The text of the terminal's own ``/init``, unchanged: codex-rs/tui/assets/prompt_for_init_command.md in
# https://github.com/openai/codex. Copyright 2025 OpenAI, licensed under the Apache License, Version 2.0
# (http://www.apache.org/licenses/LICENSE-2.0).
_INIT_PROMPT = """\
Generate a file named AGENTS.md that serves as a contributor guide for this repository.
Before writing, check whether AGENTS.md already exists in the current working directory. If it does, do not overwrite or modify it.
Your goal is to produce a clear, concise, and well-structured document with descriptive headings and actionable explanations for each section.
Follow the outline below, but adapt as needed — add sections if relevant, and omit those that do not apply to this project.

Document Requirements

- Title the document "Repository Guidelines".
- Use Markdown headings (#, ##, etc.) for structure.
- Keep the document concise. 200-400 words is optimal.
- Keep explanations short, direct, and specific to this repository.
- Provide examples where helpful (commands, directory paths, naming patterns).
- Maintain a professional, instructional tone.

Recommended Sections

Project Structure & Module Organization

- Outline the project structure, including where the source code, tests, and assets are located.

Build, Test, and Development Commands

- List key commands for building, testing, and running locally (e.g., npm test, make build).
- Briefly explain what each command does.

Coding Style & Naming Conventions

- Specify indentation rules, language-specific style preferences, and naming patterns.
- Include any formatting or linting tools used.

Testing Guidelines

- Identify testing frameworks and coverage requirements.
- State test naming conventions and how to run tests.

Commit & Pull Request Guidelines

- Summarize commit message conventions found in the project’s Git history.
- Outline pull request requirements (descriptions, linked issues, screenshots, etc.).

(Optional) Add other sections if relevant, such as Security & Configuration Tips, Architecture Overview, or Agent-Specific Instructions.
"""


class CodexRpcError(RuntimeError):
    """The app-server answered a request with a JSON-RPC error, or went away."""

    def __init__(self, message: str, code: int | None = None) -> None:
        """Keep the message and the JSON-RPC error code.

        Args:
            message: What went wrong.
            code: The JSON-RPC code; ``None`` when Codex gave no answer.
        """
        super().__init__(message)
        self.code = code


class CodexResumeError(CodexRpcError):
    """The app-server could not resume, fork or roll back the thread."""


def _workspace_policy(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Build the sandbox policy that lets Codex write in the workspace.

    A turn's policy replaces the one that Codex builds from its config, so it repeats the user's settings.

    Args:
        settings: The user's effective Codex config.

    Returns:
        The ``sandboxPolicy``.
    """
    own = settings.get("sandbox_workspace_write") or {}
    return {
        "type": "workspaceWrite",
        **{wire: own[name] for name, wire in _WORKSPACE_SETTINGS.items() if own.get(name)},
    }


def turn_permissions(mode: ChatMode, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Map a runtime mode to Codex turn permissions (T3 ``codexRuntimeModeTurnDefaults``).

    Args:
        mode: The chat's runtime mode.
        settings: The user's effective Codex config.

    Returns:
        ``approvalPolicy``, ``approvalsReviewer`` and ``sandboxPolicy`` for ``turn/start``.
    """
    if mode is ChatMode.SUPERVISED:
        return {"approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandboxPolicy": {"type": "readOnly"}}
    if mode is ChatMode.AUTO_ACCEPT_EDITS:
        return {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "user",
            "sandboxPolicy": _workspace_policy(settings),
        }
    if mode is ChatMode.AUTO:
        return {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandboxPolicy": _workspace_policy(settings),
        }
    # T3: "`never` also rejects browser and app access prompts before the client sees them."
    return {
        "approvalPolicy": {
            "granular": {
                "mcp_elicitations": True,
                "request_permissions": False,
                "rules": False,
                "sandbox_approval": False,
                "skill_approval": False,
            }
        },
        "approvalsReviewer": "user",
        "sandboxPolicy": {"type": "dangerFullAccess"},
    }


def load_permissions(mode: ChatMode) -> dict[str, Any]:
    """Map a runtime mode to ``thread/resume`` permissions (T3 ``codexLoadPermissions``).

    A load takes a sandbox mode only, so any sandbox but full access loads
    read-only: a turn Codex starts on load never gets more than the run's turn.

    Args:
        mode: The chat's runtime mode.

    Returns:
        ``approvalPolicy``, ``approvalsReviewer`` and ``sandbox``.
    """
    turn = turn_permissions(mode, {})
    sandbox = "danger-full-access" if turn["sandboxPolicy"]["type"] == "dangerFullAccess" else "read-only"
    return {
        "approvalPolicy": turn["approvalPolicy"],
        "approvalsReviewer": turn["approvalsReviewer"],
        "sandbox": sandbox,
    }


def _effort(config: SessionConfig) -> str:
    """Return the effort to send; Codex's own model list says which ones the menu offers.

    Args:
        config: The session config.

    Returns:
        The effort, or an empty string for Codex's own default.
    """
    # An old chat can hold one of Claude Code's own levels, which no Codex model has.
    return "" if config.options.effort in ("ultracode", "ultrathink") else config.options.effort or ""


def thread_config(config: SessionConfig) -> dict[str, Any]:
    """Build the thread config with Skynet's MCP server (T3 ``codexThreadRuntimeParams``).

    T3 sends the Authorization header in ``http_headers``; Skynet names the
    variable that holds the token instead, because Codex records thread
    config in the session files under the user's home.

    Args:
        config: The session config.

    Returns:
        The ``config`` object for ``thread/start`` and ``thread/resume``.
    """
    return {
        **_THREAD_CONFIG,
        **({"features.code_mode": True} if config.code_mode else {}),
        # T3: a loaded thread runs at its load effort and ignores a higher one on ``turn/start``.
        **({"model_reasoning_effort": effort} if (effort := _effort(config)) else {}),
        f"mcp_servers.{config.mcp.name}": {
            "url": config.mcp.url,
            "bearer_token_env_var": TOKEN_ENV,
            "tool_timeout_sec": _MCP_TOOL_TIMEOUT_SECONDS,
        },
    }


def instruction_parts(sources: Sequence[str], codex_home: Path, cwd: Path, count: Counter) -> Parts:
    """Count the instruction files that Codex loaded.

    Args:
        sources: The file paths that Codex reports, the user's own file first.
        codex_home: Codex's own folder. The user's file in it has no size limit.
        cwd: The chat's folder.
        count: The token counter.

    Returns:
        The memory files, or nothing when Codex may have cut the project's files.
    """
    # Codex goes by the folder where it found a file, not by where a link points. Only the first file can be the user's.
    has_user_file = bool(sources) and Path(sources[0]).parent.resolve() == codex_home.resolve()
    if sum(Path(path).stat().st_size for path in sources[has_user_file:]) > _PROJECT_DOC_BYTES:
        return {}
    return {
        "memory_files": [
            ContextItem(shown_path(path, cwd), count([Path(path).read_bytes().decode("utf-8", "replace")]))
            for path in sources
        ]
    }


def _skill_mentions(text: str, skills: Sequence[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Name each skill that a message asks for, so Codex does not search for it.

    Args:
        text: The message.
        skills: The enabled skills.

    Returns:
        The message with each such skill as ``$name``, and one input item per skill.
    """
    paths = {skill["name"]: skill.get("path") for skill in skills}
    named: dict[str, None] = {}

    def spell(match: re.Match[str]) -> str:
        """Write one mention as Codex reads it.

        Args:
            match: The mention.

        Returns:
            ``$name``, or the same text when Codex has no such skill.
        """
        if match[2] not in paths:
            return match[0]
        named[match[2]] = None
        return f"{match[1]}${match[2]}"

    text = _SKILL_MENTION.sub(spell, text)
    return text, [{"type": "skill", "name": name, "path": paths[name]} for name in named if paths[name]]


def turn_input(text: str, attachments: Sequence[Attachment] = ()) -> list[dict[str, Any]]:
    """Build Codex user input (T3 ``toCodexInput``, ``providerMessageTextWithAttachmentPaths``).

    Every attachment's path goes into the text, so the model always knows the
    file exists. Images Codex can read also go inline as data URLs.

    Args:
        text: The user's message.
        attachments: The turn's files.

    Returns:
        The ``input`` items for ``turn/start`` and ``turn/steer``.
    """
    for attachment in attachments:
        kind = "image" if attachment.mime_type.startswith("image/") else "file"
        context = f'[Attached {kind} "{attachment.name}" is saved at: {attachment.path}]'
        text = f"{text}\n\n{context}" if text else context
    items: list[dict[str, Any]] = [{"type": "text", "text": text, "text_elements": []}] if text else []
    for attachment in attachments:
        if attachment.mime_type in _NATIVE_IMAGE_TYPES:
            data = base64.b64encode(attachment.path.read_bytes()).decode()
            items.append({"type": "image", "url": f"data:{attachment.mime_type};base64,{data}"})
    return items


def goal_command(prompt: str) -> tuple[str, str] | None:
    """Read a ``/goal`` control message (T3 ``parseGoalCommand``).

    Args:
        prompt: The user's message.

    Returns:
        ``(command, objective)`` with command ``show``, ``clear``, ``pause``, ``resume`` or ``set``;
        ``None`` for an ordinary prompt.
    """
    match = _GOAL_COMMAND.match(prompt.strip())
    if match is None:
        return None
    argument = (match.group(1) or "").strip()
    command = {"": "show", "edit": "show", "clear": "clear", "pause": "pause", "resume": "resume"}
    return command.get(argument.lower(), "set"), argument


def _skill_rows(result: Any) -> list[dict[str, Any]]:
    """Read the enabled skills of a ``skills/list`` answer.

    Args:
        result: The answer, with one entry per folder.

    Returns:
        The skills.
    """
    entries = result.get("data") if isinstance(result, dict) else None
    return [
        skill
        for entry in entries or []
        if isinstance(entry, dict)
        for skill in entry.get("skills") or []
        if isinstance(skill, dict) and skill.get("name") and skill.get("enabled") is not False
    ]


def _hook_rows(result: Any) -> list[dict[str, Any]]:
    """Read the hooks of a ``hooks/list`` answer.

    Args:
        result: The answer, with one entry per folder.

    Returns:
        The rows for :func:`clean_hooks`.

    Raises:
        CodexRpcError: If Codex could not read a hooks file and lists no hook.
    """
    entries = [
        entry for entry in (result.get("data") if isinstance(result, dict) else None) or [] if isinstance(entry, dict)
    ]
    rows = []
    for entry in entries:
        for hook in entry.get("hooks") or []:
            if not isinstance(hook, dict):
                continue
            kind = hook.get("handlerType")
            runs = f"{hook.get('server')}: {hook.get('tool')}" if kind == "mcpTool" else kind
            rows.append(
                {
                    "event": hook.get("eventName"),
                    "matcher": hook.get("matcher"),
                    "runs": hook.get("command") if kind == "command" else runs,
                    "source": hook.get("sourcePath"),
                    # Codex skips a hook that the user did not trust yet, or that changed after that.
                    # An older Codex has no such field.
                    "enabled": hook.get("enabled") is not False
                    and hook.get("trustStatus") not in ("untrusted", "modified"),
                }
            )
    if not rows and any(entry.get("errors") for entry in entries):
        raise CodexRpcError("Codex could not read the hooks")
    return rows


def command_rows(skills: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """List the built-ins that Skynet runs, and then the skills.

    Args:
        skills: The skills of :func:`_skill_rows`.

    Returns:
        The command rows. A skill with a built-in's name keeps Codex's own ``$name`` form, so both can run.
    """
    built_in = {row["name"] for row in _BUILT_INS}
    return (
        *_BUILT_INS,
        *(
            {
                "name": f"${skill['name']}" if str(skill["name"]).lower() in built_in else skill["name"],
                "description": skill.get("shortDescription") or skill.get("description"),
            }
            for skill in skills
        ),
    )


def _goal_of(goal: Any) -> tuple[str, str] | None:
    """Read a Codex goal (T3 ``providerGoalFromCodex``).

    Args:
        goal: The ``goal`` object, or ``None``.

    Returns:
        ``(objective, status)``, or ``None`` when no goal is set.
    """
    if not isinstance(goal, dict) or not str(goal.get("objective") or "").strip():
        return None
    status = str(goal.get("status") or "")
    return str(goal["objective"]).strip(), _GOAL_STATUSES.get(status, status)


def _quote_patch_path(path: str) -> str:
    """Quote a patch path the way Git does (T3 ``quoteGitPatchPath``).

    Args:
        path: The path, with its ``a/`` or ``b/`` prefix.

    Returns:
        The path as is, or quoted and escaped when it has quotes, backslashes or control characters.
    """
    if not _PATCH_NEEDS_QUOTES.search(path):
        return path
    body = "".join(
        _PATCH_ESCAPES.get(char) or (f"\\{ord(char):03o}" if ord(char) < 0x20 or ord(char) == 0x7F else char)
        for char in path
    )
    return f'"{body}"'


def _always_quoted(path: str) -> str:
    """Quote a patch path, so whitespace stays inside its token (T3 ``quotedPatchPath``).

    Args:
        path: The path, with its prefix.

    Returns:
        The quoted path.
    """
    quoted = _quote_patch_path(path)
    return quoted if quoted.startswith('"') else f'"{quoted}"'


def file_change_patch(path: str, kind: dict[str, Any], diff: str) -> str:
    """Build one file's Git patch from a Codex file change (T3 ``codexFileChangePatch``).

    Args:
        path: The changed path.
        kind: The change kind: ``{"type": "add" | "delete" | "update", "move_path"?}``.
        diff: Codex's diff, or the raw contents for an added or deleted file.

    Returns:
        The patch section, ending with a newline.
    """
    change = kind.get("type")
    new_path = (change == "update" and kind.get("move_path")) or path
    rename = (
        ""
        if new_path == path
        else f"similarity index {0 if re.search(r'^@@', diff, re.MULTILINE) else 100}%\n"
        f"rename from {_quote_patch_path(path)}\nrename to {_quote_patch_path(new_path)}\n"
    )
    git = f"diff --git {_always_quoted(f'a/{path}')} {_always_quoted(f'b/{new_path}')}\n{rename}"
    if change == "update" and diff.startswith("diff --git "):
        section = diff
    elif change == "update" and diff.startswith("--- "):
        section = f"{git}{diff}"
    else:
        hunks = diff
        # T3: Codex records added and deleted files as their raw contents; Git gives an empty one no hunk.
        if change != "update" and diff:
            lines = diff.split("\n")
            final_newline = diff.endswith("\n")
            if final_newline:
                lines.pop()
            added = change == "add"
            span = f"1,{len(lines)}"
            sign = "+" if added else "-"
            body = "\n".join(f"{sign}{line}" for line in lines)
            hunks = (
                f"@@ -{'0,0' if added else span} +{span if added else '0,0'} @@\n{body}\n"
                f"{'' if final_newline else chr(92) + ' No newline at end of file' + chr(10)}"
            )
        before = "/dev/null" if change == "add" else _always_quoted(f"a/{path}")
        after = "/dev/null" if change == "delete" else _always_quoted(f"b/{new_path}")
        mode = "" if change == "update" else f"{'new' if change == 'add' else 'deleted'} file mode 100644\n"
        section = f"{git}{mode}--- {before}\n+++ {after}\n{hunks}"
    return section if section.endswith("\n") else f"{section}\n"


def _file_changes(item: dict[str, Any]) -> tuple[FileChange, ...]:
    """Read a finished ``fileChange`` item's changes with their patches.

    Args:
        item: The completed item.

    Returns:
        One ``FileChange`` per changed file.
    """
    names: dict[Any, Literal["add", "modify", "delete"]] = {"add": "add", "delete": "delete"}
    changes = []
    for entry in item.get("changes") or []:
        kind = entry.get("kind") if isinstance(entry.get("kind"), dict) else {"type": entry.get("kind")}
        path = str(entry.get("path") or "")
        diff = file_change_patch(path, kind, str(entry.get("diff") or ""))
        move_path = str((kind.get("type") == "update" and kind.get("move_path")) or "")
        # T3 keeps a renamed update's operation and adds the source as ``oldPath``.
        old_path = path if move_path else ""
        changes.append(FileChange(move_path or path, names.get(kind.get("type"), "modify"), diff, old_path))
    return tuple(changes)


def _command_prompt(params: dict[str, Any]) -> str:
    """Describe a command approval (T3 ``codexCommandApprovalPrompt``).

    Args:
        params: The approval request params.

    Returns:
        The command, its folder and its network target, one per line.
    """
    command = params.get("command")
    command = " ".join(command) if isinstance(command, list) else str(command or "")
    cwd = str(params.get("cwd") or "")
    network = params.get("networkApprovalContext")
    lines = [command] if command.strip() else []
    lines += [f"cwd {cwd}"] if cwd.strip() else []
    if isinstance(network, dict):
        lines.append(f"network {network.get('protocol')} {network.get('host')}")
    return "\n".join(lines)


def _file_change_prompt(kinds: dict[str, Any], grant_root: str) -> str:
    """Describe a file-change approval (T3 ``codexFileChangeApprovalPrompt``).

    Args:
        kinds: The item's change kinds, by path.
        grant_root: The folder Codex asks write access to, or ``""``.

    Returns:
        One ``<type> <path>`` line per file, then ``write <root>``.
    """
    lines = []
    for path, kind in sorted(kinds.items()):
        change = kind if isinstance(kind, dict) else {"type": kind}
        move = change.get("move_path") if change.get("type") == "update" else None
        lines.append(f"{change.get('type')} {path} -> {move}" if move else f"{change.get('type')} {path}")
    if grant_root.strip():
        lines.append(f"write {grant_root.strip()}")
    return "\n".join(lines)


def _path_label(path: dict[str, Any]) -> str:
    """Name a permissions path (T3 ``codexFileSystemPathLabel``).

    Args:
        path: The ``path``, ``glob_pattern`` or special path entry.

    Returns:
        A short label.
    """
    if path.get("type") == "path":
        return str(path.get("path"))
    if path.get("type") == "glob_pattern":
        return str(path.get("pattern"))
    special = path.get("value") or {}
    names = {
        "root": "/ (entire filesystem)",
        "slash_tmp": "/tmp",
        "tmpdir": "temporary directory",
        "minimal": "minimal system paths",
    }
    kind = special.get("kind")
    if kind in names:
        return names[kind]
    if kind == "project_roots":
        return "/".join(part for part in ("project roots", special.get("subpath")) if part)
    return "/".join(part for part in (special.get("path"), special.get("subpath")) if part) or "unknown path"


def _permissions_prompt(permissions: dict[str, Any]) -> str:
    """Describe a permissions approval (T3 ``codexPermissionsApprovalPrompt``).

    Args:
        permissions: The requested permission profile.

    Returns:
        One ``<access> <path>`` line per path, then ``network`` when asked.
    """
    file_system = permissions.get("fileSystem") or {}
    lines = [f"{access} {path}" for access in ("read", "write") for path in file_system.get(access) or []]
    lines += [
        f"{entry.get('access')} {_path_label(entry.get('path') or {})}" for entry in file_system.get("entries") or []
    ]
    if (permissions.get("network") or {}).get("enabled"):
        lines.append("network")
    return "\n".join(dict.fromkeys(lines))


def _error_code(info: Any) -> str | None:
    """Read the code of a ``codexErrorInfo`` (T3 ``codexErrorInfoCode``).

    Args:
        info: A code string, or an object keyed by the code.

    Returns:
        The code, or ``None``.
    """
    if isinstance(info, str):
        return info
    return next(iter(info), None) if isinstance(info, dict) else None


def _is_usage_limit(info: Any) -> bool:
    """Tell whether a ``codexErrorInfo`` names a usage or rate limit.

    Args:
        info: The error info.

    Returns:
        Whether it does.
    """
    exhausted = info.get("responseTooManyFailedAttempts") if isinstance(info, dict) else None
    return _error_code(info) in ("usageLimitExceeded", "rateLimitExceeded") or (
        isinstance(exhausted, dict) and exhausted.get("httpStatusCode") == 429
    )


def _is_late_interrupt(message: str) -> bool:
    """Tell whether a turn failed only because an interrupt reached a model call that was over.

    Args:
        message: The failure's message.

    Returns:
        Whether it is exactly that error.
    """
    try:
        return bool(json.loads(message) == _LATE_INTERRUPT)
    except ValueError:
        return False


def _limit_reset(limits: Mapping[str, Any] | None) -> tuple[bool, float | None]:
    """Find when an exhausted account can work again (T3 ``codexUsageLimits``).

    Args:
        limits: The rate limit snapshot.

    Returns:
        Whether a window is used up, and when the last such window resets as epoch seconds; ``None`` when Codex
        does not say it.
    """
    limits = limits or {}
    windows = [
        window
        for name in ("primary", "secondary")
        if isinstance(window := limits.get(name), dict) and (window.get("usedPercent") or 0) >= 100
    ]
    individual = limits.get("individualLimit")
    if isinstance(individual, dict) and individual.get("remainingPercent") is not None:
        windows += [individual] if individual["remainingPercent"] <= 0 else []
    resets = [window.get("resetsAt") for window in windows]
    # A window whose reset is over is full only in an old snapshot.
    resets = [reset for reset in resets if reset is None or reset > time.time()]
    known = [float(reset) for reset in resets if reset is not None]
    return bool(resets), max(known) if known and len(known) == len(resets) else None


def _full_window(limits: Mapping[str, Any] | None) -> str | None:
    """Name the plan window that is used up, for the user to read.

    Args:
        limits: The rate limit snapshot.

    Returns:
        ``5h``, ``7d`` or ``month``, the longest one when more are used up; ``None`` when Codex does not say it.
    """
    windows = [(limits or {}).get(name) for name in ("primary", "secondary")]
    minutes = [
        window["windowDurationMins"]
        for window in windows
        if isinstance(window, dict)
        and (window.get("usedPercent") or 0) >= 100
        and isinstance(window.get("windowDurationMins"), int | float)
    ]
    if not minutes:
        return None
    longest = max(minutes)
    return "month" if longest >= 30 * 24 * 60 else "7d" if longest >= 7 * 24 * 60 else "5h"


def _reset_in_text(message: str) -> float | None:
    """Read the reset time from Codex's own limit message, which gives it in local time.

    Args:
        message: The failure's message.

    Returns:
        The reset as epoch seconds, or ``None``.
    """
    found = _TRY_AGAIN_AT.search(message)
    if found is None:
        return None
    month, day, year, clock = found.groups()
    now = datetime.now()
    try:
        if month is not None:
            return datetime.strptime(f"{month} {day} {year} {clock}", "%b %d %Y %I:%M %p").timestamp()
        at = datetime.combine(now.date(), datetime.strptime(clock, "%I:%M %p").time())
    except ValueError:
        return None
    return (at if at > now else at + timedelta(days=1)).timestamp()


def _retry_notice(error: dict[str, Any]) -> Notice:
    """Describe a retry Codex makes (T3's ``error`` handler with ``willRetry``).

    Args:
        error: The notification's ``error``.

    Returns:
        A warning, ``rate_limit`` for a usage or rate limit, else ``retry``.
    """
    limited = _is_usage_limit(error.get("codexErrorInfo"))
    message = str(error.get("message") or "")
    details = str(error.get("additionalDetails") or "").strip()
    return Notice("warning", details or message, "rate_limit" if limited else "retry")


def _questions(questions: list[Any]) -> tuple[tuple[InputQuestion, ...], dict[str, str]]:
    """Read Codex questions (T3 ``buildUserInputRequestArtifacts``).

    Args:
        questions: The ``item/tool/requestUserInput`` questions.

    Returns:
        The questions, and the native question id for each question id.
    """
    parsed = []
    native: dict[str, str] = {}
    for index, question in enumerate(item for item in questions if isinstance(item, dict)):
        question_id = str(question.get("id") or "").strip() or f"question-{index + 1}"
        native[question_id] = str(question.get("id") or "")
        options = tuple(
            InputOption(
                str(option.get("label") or "").strip() or f"Option {number + 1}",
                str(option.get("description") or "").strip() or str(option.get("label") or ""),
            )
            for number, option in enumerate(question.get("options") or [])
        )
        parsed.append(
            InputQuestion(
                question_id,
                str(question.get("question") or "").strip(),
                str(question.get("header") or "").strip(),
                options,
            )
        )
    return tuple(parsed), native


def _persistence(value: str) -> ApprovalDecision | None:
    """Read a persistence choice from an elicitation option (T3 ``mcpElicitationPersistenceDecision``).

    Args:
        value: An option value, key, title or description.

    Returns:
        The lasting answer that it names, else ``None``.
    """
    text = value.lower()
    if "session" in text:
        return ApprovalDecision.ACCEPT_FOR_SESSION
    if any(word in text for word in ("always", "permanent", "forever", "persistent")):
        return ApprovalDecision.ACCEPT_ALWAYS
    return None


def _elicitation_answers(params: dict[str, Any]) -> tuple[ApprovalDecision, ...]:
    """List the answers that an MCP elicitation takes (T3 ``describeMcpElicitation``).

    Args:
        params: The ``mcpServer/elicitation/request`` params.

    Returns:
        The usual answers, with a lasting one only when its ``_meta`` or its form offers it and would accept it.
    """
    meta = value if isinstance(value := params.get("_meta"), dict) else {}
    persist = meta.get("persist")
    offered = [persist] if isinstance(persist, str) else persist if isinstance(persist, list) else []
    if meta.get("allowPersistentApproval") is True:
        offered = [*offered, "always"]
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    for key, field in properties.items() if isinstance(properties, dict) else ():
        if isinstance(field, dict):
            if field.get("type") == "boolean" and _is_always_field(key, field):
                offered = [*offered, "always"]
            options = [option.get("const") for option in field.get("oneOf") or [] if isinstance(option, dict)]
            offered = [*offered, *(options or field.get("enum") or [])]
    lasting = {_persistence(str(value)) for value in offered}
    return (
        ApprovalDecision.ACCEPT,
        *(
            answer
            for answer in (ApprovalDecision.ACCEPT_FOR_SESSION, ApprovalDecision.ACCEPT_ALWAYS)
            if answer in lasting and elicitation_response(params, answer)["action"] == "accept"
        ),
        ApprovalDecision.DECLINE,
        ApprovalDecision.CANCEL,
    )


def _is_always_field(key: str, field: dict[str, Any]) -> bool:
    """Tell whether a form field asks to persist the answer (T3 ``isMcpElicitationPersistenceField``).

    Args:
        key: The field name.
        field: The field schema.

    Returns:
        Whether the field is a persistence switch.
    """
    words = (key, str(field.get("title") or ""), str(field.get("description") or ""))
    persistent = ("session", "always", "permanent", "forever", "persistent")
    return key.lower() == "persist" or any(word in text.lower() for text in words for word in persistent)


def _is_approval(params: dict[str, Any]) -> bool:
    """Tell whether an elicitation only asks for permission, so the approval card answers it.

    Args:
        params: The ``mcpServer/elicitation/request`` params.

    Returns:
        Whether Codex marks it as an approval, or its form asks for nothing but how long the permission lasts.
    """
    meta = params.get("_meta")
    if isinstance(meta, dict) and meta.get("codex_approval_kind"):
        return True
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if params.get("mode") == "url":
        return False

    def lasting(key: str, field: Any) -> bool:
        """Tell whether one field only asks how long the permission lasts.

        Args:
            key: The field name.
            field: The field schema.

        Returns:
            Whether it is a persistence switch, or a choice of once, session and always.
        """
        if not isinstance(field, dict):
            return False
        options = [str(option.get("const")) for option in field.get("oneOf") or [] if isinstance(option, dict)]
        options = options or [str(value) for value in field.get("enum") or []]
        if not options:
            return field.get("type") == "boolean" and _is_always_field(key, field)
        return all(_persistence(option) or _ONCE_OPTION.match(option.strip()) for option in options)

    # A form without fields only asks for a yes.
    return not isinstance(properties, dict) or all(lasting(key, field) for key, field in properties.items())


def elicitation_response(params: dict[str, Any], decision: ApprovalDecision) -> dict[str, Any]:
    """Answer an MCP elicitation (T3 ``toMcpElicitationResponse``).

    Args:
        params: The ``mcpServer/elicitation/request`` params.
        decision: The user's answer.

    Returns:
        The elicitation result.
    """
    if decision in (ApprovalDecision.DECLINE, ApprovalDecision.CANCEL):
        return {"action": decision.value}
    # T3: a URL elicitation cannot be answered here; `cancel` leaves no saved decision.
    if params.get("mode") == "url":
        return {"action": "cancel"}
    schema = params.get("requestedSchema")
    form = schema if isinstance(schema, dict) else None
    persist = {ApprovalDecision.ACCEPT_FOR_SESSION: "session", ApprovalDecision.ACCEPT_ALWAYS: "always"}.get(decision)
    content: dict[str, Any] = {}
    properties = (form or {}).get("properties") or {}
    for key, field in properties.items() if isinstance(properties, dict) else ():
        if not isinstance(field, dict):
            continue
        options = [str(option.get("const")) for option in field.get("oneOf") or [] if isinstance(option, dict)]
        options = options or [str(value) for value in field.get("enum") or []]
        chosen = next(
            (
                option
                for option in options
                if (_persistence(option) is decision if persist else _ONCE_OPTION.match(option.strip()))
                and (persist or _persistence(option) is None)
            ),
            None,
        )
        if chosen is not None:
            content[key] = chosen
        elif field.get("type") == "boolean" and _is_always_field(key, field):
            content[key] = decision is ApprovalDecision.ACCEPT_ALWAYS
        elif field.get("default") is not None:
            content[key] = field["default"]
    if any(key not in content for key in (form or {}).get("required") or []):
        return {"action": "cancel"}
    return {
        "action": "accept",
        **({"_meta": {"persist": persist}} if persist else {}),
        **({"content": content} if form is not None else {}),
    }


def _permissions_kind(permissions: dict[str, Any]) -> ApprovalKind:
    """Classify a permissions request (T3 ``providerRequestKindFromPermissions``).

    Args:
        permissions: The requested permission profile.

    Returns:
        ``file_change`` for writes, ``file_read`` for reads, else ``command``.
    """
    file_system = permissions.get("fileSystem") or {}

    def asks(access: str) -> bool:
        """Tell whether the request asks for one access level.

        Args:
            access: ``read`` or ``write``.

        Returns:
            Whether any path asks for it.
        """
        entries = file_system.get("entries") or []
        return bool(file_system.get(access)) or any(entry.get("access") == access for entry in entries)

    return "file_change" if asks("write") else "file_read" if asks("read") else "command"


def _content_text(parts: Any) -> str:
    """Join the text of a tool's content parts.

    Args:
        parts: MCP content, or the content items of a dynamic tool.

    Returns:
        The texts.
    """
    texts = [part.get("text") for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []
    return "\n".join(str(text) for text in texts if text)


def _made_image(item: dict[str, Any]) -> tuple[str, bool, tuple[ToolImage, ...]]:
    """Read a finished image generation.

    Args:
        item: The completed ``imageGeneration`` item.

    Returns:
        The prompt that Codex used or the reason that there is no image, whether the generation failed, and
        the image.
    """
    failure = item.get("failure")
    if isinstance(failure, dict) and failure.get("type") == "usageLimitExceeded":
        return "Your plan's image limit is reached.", True, ()
    image = tool_images.encoded_image(item.get("result")) or tool_images.file_image(item.get("savedPath"))
    # An item can hold only ``fileId``, a file of the vendor that this app cannot read.
    if image is None or (failure and not image.data):
        return "Codex did not return an image.", True, ()
    return str(item.get("revisedPrompt") or ""), False, (image,)


def _shown_images(item: dict[str, Any]) -> tuple[ToolImage, ...]:
    """Read the images that a finished tool item shows, other than a made one.

    Args:
        item: The completed thread item.

    Returns:
        The images.
    """
    if item.get("type") == "imageView":
        image = tool_images.file_image(item.get("path"))
        return (image,) if image else ()
    if item.get("type") == "mcpToolCall":
        return tool_images.part_images((item.get("result") or {}).get("content"))
    return tool_images.part_images(item.get("contentItems"))


def _web_output(item: dict[str, Any]) -> str:
    """Read what a finished web search did; Codex names the query only at the end.

    Args:
        item: The completed ``webSearch`` item.

    Returns:
        The queries or the page, then the results in Claude Code's ``Links:`` form, which the chat shows as links.
    """
    action = value if isinstance(value := item.get("action"), dict) else {}
    if action.get("type") == "openPage":
        texts = [action.get("url")]
    elif action.get("type") == "findInPage":
        texts = [action.get("pattern"), action.get("url")]
    else:
        texts = action.get("queries") or [action.get("query") or item.get("query")]
    links = [
        {"title": str(result.get("title") or result["url"]), "url": result["url"]}
        for result in item.get("results") or []
        if isinstance(result, dict) and result.get("url")
    ]
    lines = [str(text) for text in texts if text]
    return "\n".join([*lines, f"Links: {json.dumps(links, ensure_ascii=False)}"] if links else lines)


def _tool_output(item: dict[str, Any]) -> tuple[str, bool]:
    """Read a finished tool item's output.

    Args:
        item: The completed thread item.

    Returns:
        The output text and whether the call failed.
    """
    kind = item.get("type")
    failed = item.get("status") in ("failed", "declined")
    if kind == "commandExecution":
        exit_code = item.get("exitCode")
        return str(item.get("aggregatedOutput") or ""), failed or (exit_code is not None and exit_code != 0)
    if kind == "fileChange":
        return "\n".join(str(change.get("path")) for change in item.get("changes") or []), failed
    if kind == "mcpToolCall":
        error = item.get("error") or {}
        if error:
            return str(error.get("message") or error), True
        return _content_text((item.get("result") or {}).get("content")), failed
    if kind == "dynamicToolCall":
        return _content_text(item.get("contentItems")), failed or item.get("success") is False
    if kind == "webSearch":
        return _web_output(item), failed
    return "", failed


def _model_fast(row: dict[str, Any]) -> bool:
    """Return whether a ``model/list`` row has the fast tier, as T3's ``CodexProvider`` reads it.

    Args:
        row: One model row.

    Returns:
        Whether a service tier, or on an older Codex a speed tier, is the fast one.
    """
    tiers = [tier.get("id") for tier in row.get("serviceTiers") or [] if isinstance(tier, dict)]
    return bool({"fast", "priority"}.intersection(tiers or row.get("additionalSpeedTiers") or []))


def _tier_options(row: dict[str, Any]) -> tuple[ModelOption, ...]:
    """Read a ``model/list`` row's service tiers as one picker (T3 ``mapCodexModelCapabilities``).

    Args:
        row: One model row.

    Returns:
        The picker with the standard tier first, or nothing for a model with one speed.
    """
    tiers = [
        ModelOptionChoice(tier["id"], str(tier.get("name") or tier["id"]), str(tier.get("description") or ""))
        for tier in row.get("serviceTiers") or []
        if isinstance(tier, dict) and isinstance(tier.get("id"), str) and tier["id"]
    ] or [
        # An older Codex names only the ids.
        ModelOptionChoice(tier, "Fast" if tier == "fast" else tier)
        for tier in row.get("additionalSpeedTiers") or []
        if isinstance(tier, str) and tier
    ]
    tiers = [
        replace(tier, description=_TIER_DESCRIPTIONS.get(tier.id, tier.description))
        for tier in tiers
        if tier.id != _STANDARD_TIER
    ]
    if not tiers:
        return ()
    usual = row.get("defaultServiceTier")
    default = usual if any(tier.id == usual for tier in tiers) else _STANDARD_TIER
    standard = ModelOptionChoice(_STANDARD_TIER, "Standard")
    return (ModelOption("service_tier", "Speed", choices=(standard, *tiers), default=default),)


def _service_tier(options: TurnOptions) -> str | None:
    """Return the ``serviceTier`` to send, or ``None`` to leave it to Codex.

    Args:
        options: The turn's options.

    Returns:
        The picked tier, which wins over the fast-mode switch.
    """
    picked = options.picked("service_tier")
    if isinstance(picked, str):
        return picked
    return "fast" if options.fast_mode else None


def _default_effort(model: str, row: dict[str, Any]) -> str:
    """Return the effort of a model when the user picks none (T3 ``mapCodexModelCapabilities``).

    Args:
        model: The model.
        row: Its ``model/list`` row, or an empty one.

    Returns:
        The effort, or an empty string to leave it to Codex.
    """
    if model.removeprefix("openai.") == "gpt-6-astra":
        return "medium"
    return str(row.get("defaultReasoningEffort") or "")


def _model_efforts(row: dict[str, Any]) -> tuple[str, ...]:
    """Read a ``model/list`` row's effort levels, as T3's ``CodexProvider`` reads ``supportedReasoningEfforts``.

    Args:
        row: One model row.

    Returns:
        The levels in the CLI's order; empty when the row names none.
    """
    levels = row.get("supportedReasoningEfforts")
    if not isinstance(levels, list):
        return ()
    return tuple(
        level["reasoningEffort"]
        for level in levels
        if isinstance(level, dict) and isinstance(level.get("reasoningEffort"), str) and level["reasoningEffort"]
    )


def _elicitation_tool(params: dict[str, Any]) -> tuple[str, str]:
    """Return the MCP server and tool of a Codex tool-call approval (T3 ``persistableCodexMcpTool``).

    Codex itself writes ``serverName`` and the ``_meta`` of its tool-call approval;
    the MCP server writes only the message and the form.

    Args:
        params: The ``mcpServer/elicitation/request`` params.

    Returns:
        The server and the tool, or two empty strings for another elicitation.
    """
    meta = value if isinstance(value := params.get("_meta"), dict) else {}
    server, tool = params.get("serverName"), meta.get("tool_name")
    if meta.get("codex_approval_kind") != "mcp_tool_call" or not isinstance(server, str) or not isinstance(tool, str):
        return "", ""
    return server, tool


def _tool_started(item: dict[str, Any], parent: str | None = None) -> ToolStarted:
    """Turn a started tool item into a ``ToolStarted`` event.

    Args:
        item: The started thread item.
        parent: The subagent call that runs this tool, or ``None`` on the root thread.

    Returns:
        The event.
    """
    kind = str(item.get("type"))
    call_id = str(item.get("id"))
    tool_kind = _TOOL_KINDS.get(kind, "other")
    if kind == "commandExecution":
        command = str(item.get("command") or "")
        return ToolStarted(call_id, kind, command, {"command": command, "cwd": item.get("cwd")}, tool_kind, parent)
    if kind == "fileChange":
        changes = [{"path": change.get("path"), "kind": change.get("kind")} for change in item.get("changes") or []]
        title = "Edit " + ", ".join(str(c["path"]) for c in changes)
        return ToolStarted(call_id, kind, title, {"changes": changes}, tool_kind, parent)
    if kind == "webSearch":
        return ToolStarted(call_id, kind, str(item.get("query") or ""), {"query": item.get("query")}, tool_kind, parent)
    if kind == "imageGeneration":
        return ToolStarted(call_id, kind, "", {}, tool_kind, parent)
    if kind == "imageView":
        path = str(item.get("path") or "")
        return ToolStarted(call_id, kind, path, {"path": path}, tool_kind, parent)
    arguments = item.get("arguments")
    tool = str(item.get("tool") or kind)
    server = item.get("server")
    title = f"{server}: {tool}" if server else tool
    mcp = (str(server or ""), tool) if kind == "mcpToolCall" else ("", "")
    return ToolStarted(call_id, tool, title, arguments if isinstance(arguments, dict) else {}, tool_kind, parent, *mcp)


def _text_phase(phase: str | None) -> Literal["commentary", "final"]:
    """Map Codex's message phase to the text phase.

    T3 treats an untagged message as a final answer, because non-OpenAI
    models never tag their messages.

    Args:
        phase: ``commentary``, ``partial_answer``, ``final_answer`` or ``None``.

    Returns:
        ``commentary`` or ``final``.
    """
    return "commentary" if phase == "commentary" else "final"


@dataclass
class _Pending:
    """One approval request that waits for the user."""

    rpc_id: Any
    method: str
    params: dict[str, Any]


@dataclass
class _PendingInput:
    """One user-input request that waits for the user."""

    rpc_id: Any
    native_ids: dict[str, str]
    # Builds the result of an MCP form; ``None`` for Codex's own questions.
    respond: Callable[[dict[str, list[str]]], dict[str, Any]] | None = None
    # The questions of a message that Codex does not wait for; the answer goes back as a message.
    questions: tuple[InputQuestion, ...] = ()


def _own_model_first(models: list[ProviderModel], own: Any) -> list[ProviderModel]:
    """Make the model of the user's config.toml the default, as it is in the terminal.

    Args:
        models: Codex's list, which marks the default of its catalogue.
        own: The config's ``model``, or ``None`` when the user set none.

    Returns:
        The models with the user's own one first, because the menu picks its first row.
    """
    if not own:
        return models
    # A model of the user's own provider is not in Codex's list.
    mine = next((model for model in models if model.id == own), ProviderModel(str(own), str(own), fast=False))
    others = [replace(model, default=False) for model in models if model.id != own]
    return [replace(mine, default=True), *others]


def _app_server_args() -> list[str]:
    """Return the arguments that start the app-server.

    Returns:
        The arguments after the program.
    """
    return ["app-server", *cli_settings.launch_flags("codex-cli"), "-c", "thread_unload_delay_secs=0"]


class CodexChatSession:
    """One chat session on ``codex app-server``. See ``base.ChatProvider``."""

    provider_id = PROVIDER_ID

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; the process starts on the first turn.

        Args:
            binary: The ``codex`` binary; ``None`` finds it on this host.
        """
        self._binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        # The calls that ``run_turn`` handed over as background work, and whether a Stop reaches each. ``close``
        # keeps the process for those that it reaches.
        self._handed: dict[str, bool] = {}
        self._on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = None
        self._account = ""
        self._limits: dict[str, Any] | None = None
        self._sign_outs = 0
        self._parked = False
        self._reset()

    def _reset(self) -> None:
        """Set the state that a new process starts with."""
        self._stderr = bytearray()
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._waiters: dict[int, asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[str, _Pending] = {}
        self._inputs: dict[str, _PendingInput] = {}
        self._version = (0, 0)
        # The user's effective Codex config, and the model that the thread runs.
        self._settings: dict[str, Any] = {}
        self._model = ""
        # Skynet's instructions, when they go with the turn and not with the thread.
        self._context = ""
        self._mode = ChatMode.SUPERVISED
        self._thread_id: str | None = None
        self._thread_name: str | None = None
        self._cwd = Path()
        # The effort for a turn without a pick, when the user's config.toml has none that the model takes.
        self._own_effort = ""
        # Set when Codex reports new skills, and whether the first list already waited for them.
        self._skills_changed = asyncio.Event()
        self._skills_waited = False
        # The commands that ended because their thread closed; Codex can still report their results.
        self._closed_calls: set[str] = set()
        # The count of the instruction files that Codex says it loaded.
        self._parts: asyncio.Task[Parts] | None = None
        self._turn_id: str | None = None
        self._interrupting = False
        self._compacting = False
        # Whether the chat shows a compaction that has no result yet.
        self._compaction_open = False
        self._new_chat = True
        self._warned: set[str] = set()
        self._error: str | None = None
        self._error_info: Any = None
        # What starts the turn again after a failure that passes; ``None`` for a turn that is not a plain one.
        self._retry_start: tuple[SessionConfig, dict[str, Any]] | None = None
        self._retries = {"capacity": 0, "late_interrupt": 0}
        self._stopped = asyncio.Event()
        # Whether Codex did not take the prompt yet; ``None`` for a retry, which sends no prompt.
        self._prompt_pending: bool | None = None
        # Whether the model did anything since the last late interrupt.
        self._output_seen = False
        self._limit_message = ""
        # Child thread id to the subagent call that started it.
        self._children: dict[str, str] = {}
        # What a thread did before a call named it as a child.
        self._early: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self._open_subagents: set[str] = set()
        # Each working child thread's turn, which ``turn/interrupt`` must name; empty until a new child begins it.
        self._child_turns: dict[str, str] = {}
        # The row of the newest task that ``sendInput`` gave each known child; its next turn opens it.
        self._next_tasks: dict[str, ToolStarted] = {}
        # Each subagent call's last message.
        self._reports: dict[str, str] = {}
        # Each open command's thread and Codex process id, and the tail of its output.
        self._commands: dict[str, tuple[str, str | None]] = {}
        # The row of each command and subagent, by call id.
        self._rows: dict[str, ToolStarted] = {}
        self._tails: dict[str, str] = {}
        self._outcomes: dict[str, SubagentOutcome] = {}
        self._stops: dict[str, asyncio.Future[SubagentOutcome]] = {}
        self._turn_over = False
        self._phases: dict[str, str] = {}
        self._buffers: dict[str, str] = {}
        self._streamed: dict[str, str] = {}
        self._final_items: list[str] = []
        self._final_texts: set[str] = set()
        self._review = ""
        # Why a hook blocked or stopped the turn, and whether the turn did anything that the chat shows.
        self._hook_block = ""
        self._active = False
        self._plans: dict[str, str] = {}
        self._file_kinds: dict[str, dict[str, Any]] = {}
        self._denials: dict[str, str] = {}
        self._goal: tuple[str, str] = _NO_GOAL
        # Whether a ``/goal`` command is making the goal active now.
        self._goal_starting = False
        self._mcp_name = ""
        self._mcp_failed: set[str] = set()
        self._background: set[asyncio.Task[None]] = set()

    async def _start(self, cwd: Path, env: dict[str, str], launcher: Path | None = None) -> None:
        """Start ``codex app-server`` and initialize it (T3 ``codexAppServerArgs``, ``buildCodexInitializeParams``).

        Args:
            cwd: The process's working folder.
            env: The process environment.
            launcher: The program to start in the place of ``codex``.

        Raises:
            CodexRpcError: When the binary is missing or initialize fails.
        """
        binary = str(launcher) if launcher else self._binary or find_codex()
        if binary is None:
            raise CodexRpcError("the codex CLI is not installed")
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            *_app_server_args(),
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        kept_clis.record_cli(self._proc)
        await self._initialize()

    async def _start_in_wsl(self, env: Mapping[str, str]) -> None:
        """Start ``codex app-server`` in an empty folder of the Linux system in which the engine runs.

        Args:
            env: The account's folder variable there.

        Raises:
            CodexRpcError: When Linux does not answer, the CLI is missing, or initialize fails.
        """
        variables = {
            **cli_settings.user_env(PROVIDER_ID),
            **wsl_home.variables(),
            **env,
        }
        command = [cli_settings.engine_program(PROVIDER_ID) or "codex", *_app_server_args()]
        # Each user of the Linux system can read the arguments of a process, so the variables are in none.
        exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in variables.items())
        # ``wsl.exe`` changes the quotes in its arguments, so the command goes over stdin. The shell reads to the end
        # of the block before it says that it is ready, and Codex gets the input after that.
        script = (
            f'{{ d=$(mktemp -d) && cd "$d" || exit 1\ntrap \'rmdir "$d"\' EXIT\n'
            f"echo {_WSL_READY}\n(unset SHELL\n{exports}exec {shlex.join(command)})\nexit\n}}\n"
        )
        self._proc = await asyncio.create_subprocess_exec(
            *wsl_engine.script_command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None
        try:
            async with asyncio.timeout(_INITIALIZE_TIMEOUT_SECONDS):
                self._proc.stdin.write(script.encode())
                await self._proc.stdin.drain()
                ready = await self._proc.stdout.readline()
        except (OSError, TimeoutError) as exc:
            raise CodexRpcError("the Linux system did not answer") from exc
        if ready.strip() != _WSL_READY.encode():
            raise CodexRpcError("the Linux system did not answer")
        await self._initialize()

    async def _initialize(self) -> None:
        """Read the output of the new app-server and do the ``initialize`` handshake.

        Raises:
            CodexRpcError: When it fails.
        """
        assert self._proc is not None
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]
        started = await self._request(
            "initialize",
            {
                "clientInfo": {"name": _CLIENT_NAME, "title": _CLIENT_NAME, "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
            _INITIALIZE_TIMEOUT_SECONDS,
        )
        # The user agent is `<client>/<version> (...)`; an unknown version counts as an old one.
        version = re.search(r"/(\d+)\.(\d+)", str((started or {}).get("userAgent")))
        self._version = (int(version[1]), int(version[2])) if version else (0, 0)
        await self._send({"method": "initialized"})

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one message to the app-server.

        Args:
            message: The JSON-RPC message.

        Raises:
            CodexRpcError: When the process is gone.
        """
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise CodexRpcError("the codex app-server is not running")
        async with self._write_lock:
            try:
                self._proc.stdin.write(json.dumps(message).encode() + b"\n")
                await self._proc.stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise CodexRpcError("the codex app-server closed its input") from exc

    async def _request(self, method: str, params: dict[str, Any] | None, wait: float = _REQUEST_TIMEOUT_SECONDS) -> Any:
        """Send a request and wait for its result.

        Args:
            method: The method.
            params: The params.
            wait: Seconds to wait.

        Returns:
            The result.

        Raises:
            CodexRpcError: On an error answer or when the process ends.
        """
        self._next_id += 1
        rpc_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[rpc_id] = future
        try:
            await self._send({"id": rpc_id, "method": method, "params": params})
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(wait):
                return await future
        except TimeoutError as exc:
            raise CodexRpcError(f"{method} timed out") from exc
        finally:
            self._waiters.pop(rpc_id, None)

    async def _read_stdout(self) -> None:
        """Route every app-server line until the process closes stdout."""
        assert self._proc is not None
        assert self._proc.stdout is not None
        try:
            async for line in self._proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await self._route(message)
        finally:
            for future in self._waiters.values():
                if not future.done():
                    future.set_exception(CodexRpcError("the codex app-server stopped"))
                    # A request whose send fails now never awaits this answer, and asyncio would report it.
                    future.exception()
            self._events.put_nowait(_EOF)

    async def _read_stderr(self) -> None:
        """Keep the tail of stderr for the error message."""
        assert self._proc is not None
        assert self._proc.stderr is not None
        async for line in self._proc.stderr:
            self._stderr += line
            del self._stderr[:-_STDERR_TAIL]

    async def _route(self, message: dict[str, Any]) -> None:
        """Dispatch one message: a response, a server request or a notification.

        Args:
            message: The parsed message.
        """
        method = message.get("method")
        raw_params = message.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if method is None:
            future = self._waiters.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                if "error" in message:
                    error = message["error"] or {}
                    code = error.get("code") if isinstance(error, dict) else None
                    future.set_exception(CodexRpcError(str(error.get("message") or error), code))
                else:
                    future.set_result(message.get("result"))
        elif "id" in message:
            await self._on_server_request(message["id"], str(method), params)
        else:
            self._on_notification(str(method), params)

    def _emit(self, event: ProviderEvent) -> None:
        """Queue one event for ``run_turn``.

        Args:
            event: The event.
        """
        if isinstance(event, ToolStarted) and event.kind in ("command", "subagent"):
            self._rows[event.call_id] = event
        if isinstance(event, TextDelta | ReasoningDelta | ToolStarted | ProposedPlan):
            self._active = True
            self._output_seen = True
        self._events.put_nowait(event)

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        """Turn a notification into chat events.

        A subagent's child thread reports on its own thread id; its events
        carry the spawning call as ``parent_call_id`` and never end the turn.

        Args:
            method: The notification method.
            params: Its params.
        """
        if method == "account/rateLimits/updated":
            if isinstance(params.get("rateLimits"), dict):
                self._on_rate_limits(params["rateLimits"])
            return
        if method == "skills/changed":
            self._skills_changed.set()
            return
        thread = params.get("threadId")
        if method == "thread/closed":
            self._on_thread_closed(str(thread))
            return
        parent = self._children.get(thread) if isinstance(thread, str) else None
        if thread not in (None, self._thread_id) and parent is None:
            # A child can start its turn before the spawn call names its thread.
            if method in ("turn/started", "turn/completed", "item/started", "item/completed"):
                self._early.setdefault(str(thread), []).append((method, params))
            return
        if method == "serverRequest/resolved":
            request_id = str(params.get("requestId"))
            # An answer of the user already left both maps; Codex dropped a request that is still in one.
            if self._pending.pop(request_id, None) or self._inputs.pop(request_id, None):
                self._emit(RequestWithdrawn(request_id))
            return
        raw_item = params.get("item")
        item: dict[str, Any] = raw_item if isinstance(raw_item, dict) else {}
        if str(params.get("itemId") or item.get("id")) in self._closed_calls:
            return
        if method == "item/agentMessage/delta" and params.get("delta"):
            self._on_text_delta(str(params.get("itemId")), str(params["delta"]), parent)
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta") and params.get("delta"):
            # A child's reasoning names its subagent call, so it shows only in that subagent's chat.
            self._emit(ReasoningDelta(str(params["delta"]), parent_call_id=parent))
        elif method == "item/commandExecution/outputDelta" and params.get("delta"):
            item_id, text = str(params.get("itemId")), str(params["delta"])
            self._tails[item_id] = (self._tails.get(item_id, "") + text)[-_END_OUTPUT_CHARS:]
            self._emit(ToolOutputDelta(item_id, text))
        elif method == "item/mcpToolCall/progress" and params.get("message"):
            self._emit(ToolOutputDelta(str(params.get("itemId")), f"{params['message']}\n"))
        elif method == "item/plan/delta" and parent is None:
            item_id = str(params.get("itemId"))
            self._plans[item_id] = self._plans.get(item_id, "") + str(params.get("delta") or "")
        elif method == "item/started":
            if item.get("type") == "commandExecution":
                process = item.get("processId")
                self._commands[str(item.get("id"))] = (
                    str(thread or self._thread_id),
                    None if process is None else str(process),
                )
            self._on_item_started(item, parent)
        elif method == "item/completed":
            self._on_item_completed(item, parent)
        elif method == "item/autoApprovalReview/completed":
            review = params.get("review") or {}
            rationale = str(review.get("rationale") or "").strip()
            if review.get("status") == "denied" and params.get("targetItemId") and rationale:
                self._denials[str(params["targetItemId"])] = f"Auto-review denied this command: {rationale}"
        elif parent is not None:
            turn = params.get("turn") or {}
            if method == "turn/started":
                self._on_child_turn_started(str(thread), str(turn.get("id")))
            elif method == "turn/completed":
                self._child_turns.pop(str(thread), None)
                status = turn.get("status")
                self._finish_subagent(parent, "", status == "failed", status == "interrupted")
        else:
            self._on_root_notification(method, params)

    def _on_thread_closed(self, thread: str) -> None:
        """End the commands of a thread that Codex unloaded, as no more results come for them.

        Args:
            thread: The closed thread.
        """
        for call in [call for call, (owner, _) in self._commands.items() if owner == thread]:
            del self._commands[call]
            self._closed_calls.add(call)
            self._settle(call, True, interrupted=True)
            self._emit(ToolFinished(call, self._tails.pop(call, ""), True))

    def _add_child(self, thread: str, call_id: str, starts: bool = True) -> None:
        """Name a child thread's subagent call, and handle what the thread did before.

        Args:
            thread: The child thread.
            call_id: The call.
            starts: Whether the child is new, so its first turn is sure to come.
        """
        self._children[thread] = call_id
        if starts:
            self._child_turns[thread] = ""
        for method, params in self._early.pop(thread, ()):
            self._on_notification(method, params)

    def _on_child_turn_started(self, thread: str, turn_id: str) -> None:
        """Track a child's turn. A turn of a subagent whose call ended gets a row of its own, with the turn's id.

        Args:
            thread: The child thread.
            turn_id: Its turn.
        """
        self._child_turns[thread] = turn_id
        call_id = self._children[thread]
        if call_id not in self._open_subagents:
            self._children[thread] = turn_id
            self._open_subagents.add(turn_id)
            self._emit(replace(self._next_tasks.get(thread, self._rows[call_id]), call_id=turn_id))

    def _on_rate_limits(self, update: dict[str, Any]) -> None:
        """Show the account limits that Codex reports during a turn in the usage bars.

        Args:
            update: The partial limit snapshot.
        """
        previous = self._limits
        self._limits = cli_quota.merge_codex_limits(previous, update)
        if self._limits is not None and self._limits is not previous:
            account_id = Path(self._account).name if self._account else cli_accounts.FIRST
            cli_quota.note_codex_limits(account_id, self._limits, previous)

    def _on_root_notification(self, method: str, params: dict[str, Any]) -> None:
        """Handle a root-thread notification that is not about one item.

        Args:
            method: The notification method.
            params: Its params.
        """
        if method == "turn/plan/updated":
            steps = tuple(
                PlanStep(
                    str(step.get("step") or "").strip() or f"Step {index + 1}",
                    _PLAN_STATUSES.get(str(step.get("status")), "pending"),
                )
                for index, step in enumerate(params.get("plan") or [])
            )
            self._emit(PlanUpdated(steps, str(params.get("explanation") or "")))
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            last = usage.get("last") or {}
            self._emit(
                UsageUpdated(
                    max(0, int(last.get("totalTokens") or 0)),
                    usage.get("modelContextWindow"),
                    max(0, int(last.get("inputTokens") or 0)),
                    max(0, int(last.get("cachedInputTokens") or 0)),
                    max(0, int(last.get("outputTokens") or 0)),
                    max(0, int(last.get("reasoningOutputTokens") or 0)),
                )
            )
        elif method == "error":
            error = params.get("error") or {}
            if params.get("willRetry"):
                self._emit(_retry_notice(error))
            else:
                details = str(error.get("additionalDetails") or "").strip()
                self._error = details or str(error.get("message") or "the turn failed")
                self._error_info = error.get("codexErrorInfo")
        elif method == "model/rerouted":
            self._warn(f"Codex switched from {params.get('fromModel')} to {params.get('toModel')} for this turn.")
        elif method in ("warning", "guardianWarning", "configWarning", "deprecationNotice"):
            text = "\n".join(str(params[key]) for key in ("message", "summary", "details") if params.get(key))
            self._warn(text, "deprecation" if method == "deprecationNotice" else "other")
        elif method == "hook/completed" and params.get("turnId") is not None:
            self._on_hook(params.get("run") or {})
        elif method == "mcpServer/startupStatus/updated" and params.get("status") == "failed":
            name = str(params.get("name") or "")
            # T3 skips process-wide reports (no thread) and its own server; Codex repeats a failure per
            # thread load, so each server reports once.
            if params.get("threadId") is not None and name and name not in (self._mcp_name, *self._mcp_failed):
                self._mcp_failed.add(name)
                error = str(params.get("error") or "").strip()
                text = f"MCP server {name} failed to start" + (f": {error}" if error else ".")
                # The chat offers a sign-in button for this exact command, which the user runs in the terminal.
                if params.get("failureReason") == "reauthenticationRequired" and _MCP_NAME.fullmatch(name):
                    text += f" Run `codex mcp login {name}`."
                self._emit(Notice("warning", text))
        elif method == "thread/goal/updated":
            for event in self._goal_change(_goal_of(params.get("goal"))):
                self._emit(event)
            if self._interrupting and self._goal[1] == "active":
                self._spawn(self._pause_goal())
        elif method == "thread/goal/cleared":
            for event in self._goal_change(None):
                self._emit(event)
        elif method == "turn/started":
            turn_id = (params.get("turn") or {}).get("id")
            # T3 adopts the turn `thread/compact/start` opens, which its response does not name.
            if self._compacting and self._turn_id is None and turn_id:
                self._turn_id = str(turn_id)
                if self._interrupting:
                    self._spawn(self._send_interrupt(self._turn_id))
            elif self._turn_over:
                self._events.put_nowait(_SELF_TURN)
        elif method == "turn/completed":
            self._on_turn_completed(params.get("turn") or {})

    def _warn(self, message: str, kind: Literal["deprecation", "other"] = "other") -> None:
        """Show one of Codex's warnings, once.

        Args:
            message: The warning.
            kind: The notice kind.
        """
        # Each message starts a new process, which repeats its start-up warnings; only a new chat shows them.
        if not message or message in self._warned or (self._turn_id is None and not self._new_chat):
            return
        self._warned.add(message)
        self._emit(Notice("warning", message, kind))

    def _on_hook(self, run: dict[str, Any]) -> None:
        """Report a hook's warnings and its stop reason (T3's ``hook/completed`` handler).

        Codex ends a turn whose prompt a hook blocked as a good turn with nothing in it, so the reason is kept for
        the turn's end.

        Args:
            run: The hook run.
        """

        def text(kind: str) -> str:
            """Join the run's entries of one kind.

            Args:
                kind: ``warning``, ``stop`` or ``feedback``.

            Returns:
                The plain entry texts, one per line.
            """
            entries = [_ANSI.sub("", str(entry.get("text") or "")).strip() for entry in run.get("entries") or []]
            kinds = [entry.get("kind") for entry in run.get("entries") or []]
            return "\n".join(
                entry for entry, entry_kind in zip(entries, kinds, strict=True) if entry_kind == kind and entry
            )

        source = f" ({run['source']})" if run.get("source") is not None else ""
        label = f"{run.get('eventName')} hook{source}"
        if warning := text("warning"):
            self._emit(Notice("warning", f"{label}: {warning}"))
        if run.get("status") == "stopped" and (reason := text("stop")):
            self._emit(Notice("info", f"{label}: {reason}"))
        if run.get("status") in ("blocked", "stopped"):
            detail = shorten(text("feedback") or text("stop") or "it gave no reason", 300, placeholder="...")
            blocked = f"The {label} blocked the message: {detail}"
            if not self._active:
                self._hook_block = self._hook_block or blocked
            elif run["status"] == "blocked" and run.get("eventName") == "userPromptSubmit":
                # A message sent into a running turn: the turn goes on without it.
                self._emit(Notice("warning", blocked))

    def _on_text_delta(self, item_id: str, delta: str, parent: str | None) -> None:
        """Stream assistant text (T3's ``item/agentMessage/delta`` handler).

        Args:
            item_id: The message item.
            delta: The new text.
            parent: The subagent call, or ``None`` on the root thread.
        """
        phase = self._phases.get(item_id)
        self._buffers[item_id] = self._buffers.get(item_id, "") + delta
        # T3: after a retry, a tagged final answer may repeat one already shown, so it waits for completion.
        first = self._final_items[0] if self._final_items else item_id
        if parent is None and phase == "final_answer" and (self._final_texts or first != item_id):
            return
        self._streamed[item_id] = self._streamed.get(item_id, "") + delta
        self._emit(TextDelta(delta, _text_phase(phase), parent))

    def _on_item_started(self, item: dict[str, Any], parent: str | None) -> None:
        """Handle ``item/started``.

        Args:
            item: The started item.
            parent: The subagent call, or ``None`` on the root thread.
        """
        kind = item.get("type")
        item_id = str(item.get("id"))
        if kind == "agentMessage":
            if item.get("phase") is not None:
                self._phases[item_id] = str(item["phase"])
            if parent is None and item.get("phase") in (None, "final_answer") and item_id not in self._final_items:
                self._final_items.append(item_id)
        elif kind == "collabAgentToolCall" and item.get("tool") in ("spawnAgent", "sendInput"):
            prompt = str(item.get("prompt") or "")
            title = prompt or "Subagent"
            row = ToolStarted(
                item_id, "spawnAgent", title, {"prompt": prompt, "model": item.get("model")}, "subagent", parent
            )
            if item["tool"] == "spawnAgent":
                self._open_subagents.add(item_id)
                self._emit(row)
                return
            for thread in item.get("receiverThreadIds") or []:
                if thread in self._children:
                    known = self._rows[self._children[thread]]
                    self._next_tasks[thread] = replace(known, title=title, input={**known.input, "prompt": prompt})
                else:
                    # A subagent of an earlier process; the turn that this input starts opens its row.
                    self._rows[item_id] = row
                    self._add_child(str(thread), item_id, starts=False)
        elif kind == "subAgentActivity":
            self._on_subagent_activity(item, parent)
        elif kind == "contextCompaction" and parent is None:
            self._compaction_open = True
            self._emit(ContextCompacting())
        elif kind in _TOOL_ITEMS:
            if kind == "fileChange":
                self._file_kinds[item_id] = {
                    str(change.get("path")): change.get("kind") for change in item.get("changes") or []
                }
            self._emit(_tool_started(item, parent))

    def _on_item_completed(self, item: dict[str, Any], parent: str | None) -> None:
        """Handle ``item/completed``.

        Args:
            item: The completed item.
            parent: The subagent call, or ``None`` on the root thread.
        """
        kind = item.get("type")
        item_id = str(item.get("id"))
        if kind == "userMessage" and parent is None and self._prompt_pending:
            self._prompt_pending = False
        elif kind == "agentMessage":
            self._on_text_completed(item, parent)
        elif kind == "plan" and parent is None:
            text = str(item.get("text") or self._plans.pop(item_id, ""))
            if text.strip():
                self._emit(ProposedPlan(text))
        elif kind == "exitedReviewMode" and parent is None:
            # Codex can repeat the result as an assistant message, which the retry dedupe then drops.
            self._review = str(item.get("review") or "")
            self._on_text_completed({**item, "text": self._review, "phase": "final_answer"}, None)
        elif kind == "contextCompaction" and parent is None:
            self._compaction_open = False
            self._emit(ContextCompacted("manual" if self._compacting else "auto"))
        elif kind == "collabAgentToolCall":
            self._on_collab_completed(item, parent)
        elif kind == "subAgentActivity":
            self._on_subagent_activity(item, parent)
        elif kind in _TOOL_ITEMS:
            if kind == "imageGeneration":
                output, is_error, images = _made_image(item)
            else:
                output, is_error = _tool_output(item)
                images = _shown_images(item)
            denial = self._denials.pop(item_id, None)
            if item.get("status") == "declined" and denial and not output:
                output = denial
            changes = _file_changes(item) if kind == "fileChange" else ()
            exit_code = item.get("exitCode") if isinstance(item.get("exitCode"), int) else None
            if self._commands.pop(item_id, None) is not None:
                self._tails.pop(item_id, None)
                self._settle(item_id, is_error)
            self._emit(ToolFinished(item_id, output, is_error, changes, exit_code, images=images))

    def _on_text_completed(self, item: dict[str, Any], parent: str | None) -> None:
        """Finish an assistant message (T3's ``agentMessage`` completion and retry dedupe).

        Text Codex sent only in the completed item, or held back as a possible
        retry, goes out here. A tagged final answer that repeats one already
        shown is dropped.

        Args:
            item: The completed ``agentMessage`` item.
            parent: The subagent call, or ``None`` on the root thread.
        """
        item_id = str(item.get("id"))
        # Codex goes on after such a message, so it is not the turn's answer.
        goes_on = item.get("delivery") == "async"
        if goes_on and parent is None and item_id in self._final_items:
            self._final_items.remove(item_id)
        if goes_on and parent is None and self._ask_later(item_id, item.get("questions")):
            self._buffers.pop(item_id, None)
            return
        if item.get("phase") is not None:
            self._phases[item_id] = str(item["phase"])
        phase = self._phases.get(item_id)
        buffered = self._buffers.pop(item_id, "")
        streamed = self._streamed.pop(item_id, "")
        text = str(item.get("text") or buffered)
        if parent is not None and text:
            self._reports[parent] = text
        if parent is None and not goes_on and phase in (None, "final_answer"):
            if item_id in self._final_items:
                self._final_items.remove(item_id)
            duplicate = bool(self._final_texts) and (
                not text or ((phase == "final_answer" or text == self._review) and text in self._final_texts)
            )
            if text:
                self._final_texts.add(text)
            if duplicate:
                return
        if rest := unsent_text(text, streamed):
            self._emit(TextDelta(rest, _text_phase(phase), parent))

    def _ask_later(self, item_id: str, questions: Any) -> bool:
        """Show the questions of a message as a question card. Codex works on and does not wait for the answer.

        Args:
            item_id: The message's item.
            questions: The message's questions.

        Returns:
            Whether the message has questions.
        """
        asked = tuple(
            InputQuestion(
                str(index),
                str(question.get("title") or "").strip(),
                "Question",
                tuple(InputOption(str(label), "") for label in question.get("options") or []),
            )
            for index, question in enumerate(questions if isinstance(questions, list) else [])
            if isinstance(question, dict)
        )
        if not asked:
            return False
        request_id = f"async:{item_id}"
        self._inputs[request_id] = _PendingInput(None, {}, questions=asked)
        self._emit(UserInputRequested(request_id, asked))
        return True

    def _on_collab_completed(self, item: dict[str, Any], parent: str | None) -> None:
        """Track subagents from a finished ``collabAgentToolCall`` (T3 ``registerSubagentThread``, ``updateSubagentStates``).

        Args:
            item: The completed item.
            parent: The subagent call, or ``None`` on the root thread.
        """
        item_id = str(item.get("id"))
        if item.get("tool") == "spawnAgent":
            receivers = [str(thread) for thread in item.get("receiverThreadIds") or []]
            for thread in receivers:
                self._add_child(thread, item_id)
            if not receivers:
                self._finish_subagent(item_id, "", item.get("status") == "failed")
        states = item.get("agentsStates") or {}
        for thread, state in states.items() if isinstance(states, dict) else ():
            call_id = self._children.get(thread)
            status = (state or {}).get("status")
            # Codex reads the state before the child must begin the new input, and each thread sends its events
            # alone. So the state can be the one of the task before; the end of the open turn ends this row.
            if call_id == self._child_turns.get(thread) and status not in _SUBAGENT_GONE:
                continue
            if call_id is not None and status in _SUBAGENT_DONE:
                message = str((state or {}).get("message") or "")
                failed = status in ("errored", "notFound")
                self._finish_subagent(call_id, message, failed, status == "interrupted")

    def _on_subagent_activity(self, item: dict[str, Any], parent: str | None) -> None:
        """Track a subagent Codex reports as activity (T3 ``registerSubagentActivity``).

        Args:
            item: The ``subAgentActivity`` item.
            parent: The subagent call, or ``None`` on the root thread.
        """
        thread = str(item.get("agentThreadId") or "")
        kind = item.get("kind")
        # T3: a fresh session sees an existing child only as interacted; a child can message its root.
        resumed = kind == "interacted" and thread not in self._children and thread != self._thread_id
        if kind == "started" or resumed:
            if thread in self._children:
                return
            call_id = str(item.get("id"))
            self._open_subagents.add(call_id)
            path = str(item.get("agentPath") or "Subagent")
            self._emit(ToolStarted(call_id, "subAgent", path, {"agentPath": path}, "subagent", parent))
            # A message to an existing child need not start a turn.
            self._add_child(thread, call_id, starts=not resumed)
        elif kind in ("completed", "interrupted") and thread in self._children:
            self._finish_subagent(self._children[thread], "", kind == "interrupted", kind == "interrupted")

    def _finish_subagent(self, call_id: str, output: str, is_error: bool, interrupted: bool = False) -> None:
        """End a subagent call once.

        Args:
            call_id: The call that started the subagent.
            output: The subagent's result text.
            is_error: Whether it failed or stopped.
            interrupted: Whether it was stopped.
        """
        if call_id in self._open_subagents:
            self._open_subagents.discard(call_id)
            self._settle(call_id, is_error, interrupted)
            self._emit(ToolFinished(call_id, output, is_error))

    def _settle(self, call_id: str, is_error: bool, interrupted: bool = False) -> None:
        """Record how a command or a subagent ended, and answer a Stop that waits for it.

        Args:
            call_id: The call.
            is_error: Whether it failed or stopped.
            interrupted: Whether Codex says that it was stopped.
        """
        stop = self._stops.get(call_id)
        # Codex reports a stopped command as a failed one, so only the Stop tells them apart.
        stopped = interrupted or (is_error and stop is not None)
        outcome: SubagentOutcome = "cancelled" if stopped else "failed" if is_error else "completed"
        self._outcomes[call_id] = outcome
        if stop is not None and not stop.done():
            stop.set_result(outcome)

    def _goal_change(self, goal: tuple[str, str] | None) -> list[GoalUpdated]:
        """Record the thread's goal.

        Args:
            goal: ``(objective, status)``, or ``None`` when no goal is set.

        Returns:
            One ``GoalUpdated`` when the goal changed, else nothing.
        """
        value = goal or _NO_GOAL
        if value == self._goal:
            return []
        self._goal = value
        return [GoalUpdated(*value)]

    def _spawn(self, coroutine: Any) -> None:
        """Run a request outside the stdout reader, which must stay free to read its answer.

        Args:
            coroutine: The coroutine to run.
        """
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        task.add_done_callback(log_failure)

    def _on_turn_completed(self, turn: dict[str, Any]) -> None:
        """End the turn (T3's ``turn/completed`` handler).

        Args:
            turn: The finished turn.
        """
        if self._turn_id is not None and turn.get("id") != self._turn_id:
            return
        if self._turn_id is None and self._compacting:
            return
        if self._compaction_open:
            self._compaction_open = False
            self._emit(ContextCompacting(active=False))
        status = turn.get("status")
        message = (turn.get("error") or {}).get("message") or self._error
        if status == "interrupted" or (status == "completed" and self._interrupting):
            event = TurnCompleted(self._thread_id, "interrupted")
        elif status == "failed":
            infos = (self._error_info, (turn.get("error") or {}).get("codexErrorInfo"))
            codes = [_error_code(info) for info in infos]
            limited = any(_is_usage_limit(info) for info in infos)
            message = message or ("Codex reached its usage limit." if limited else None)
            event = TurnCompleted(
                self._thread_id, "error", str(message or "the turn failed"), signed_out="unauthorized" in codes
            )
            # A limit ends the turn at once with Codex's own text; only a busy model is worth another try.
            if not limited and self._retry(codes[1] or codes[0], str(message or ""), event):
                return
            if limited:
                self._limit_message = str(message or "")
                # Only this code is sure to be the account's limit, also when Codex shows no full window.
                self._events.put_nowait(_LIMIT_SURE if "usageLimitExceeded" in codes else _LIMIT_MAYBE)
        elif self._hook_block and not self._active:
            event = TurnCompleted(self._thread_id, "error", self._hook_block)
        else:
            event = TurnCompleted(self._thread_id)
        self._end_turn(event)

    def _retry(self, code: str | None, message: str, failed: TurnCompleted) -> bool:
        """Start a failed turn again when the failure passes by itself (T3 ``retryTerminalFailure``).

        Args:
            code: The failure's code.
            message: Its message.
            failed: The turn's end, for when the retry cannot start.

        Returns:
            Whether a retry comes.
        """
        # Without an answer to the prompt, only the first retry can trust that Codex has the prompt.
        late = (
            code == "other"
            and self._prompt_pending is not True
            and (self._output_seen or (self._prompt_pending is False and not self._retries["late_interrupt"]))
            and _is_late_interrupt(message)
        )
        if self._retry_start is None or self._interrupting or not (late or code == "serverOverloaded"):
            return False
        reason, most = ("late_interrupt", _LATE_INTERRUPT_RETRIES) if late else ("capacity", _CAPACITY_RETRIES)
        if self._retries[reason] >= most:
            return False
        delay = min(_RETRY_BASE_SECONDS * 2 ** self._retries[reason], _RETRY_MAX_SECONDS)
        self._retries[reason] += 1
        if late:
            self._output_seen = False
        self._error = self._error_info = None
        self._emit(Notice("warning", message or "Selected model is at capacity.", "retry", delay))
        self._spawn(self._start_again(*self._retry_start, delay, failed))
        return True

    async def _start_again(
        self, config: SessionConfig, params: dict[str, Any], delay: float, failed: TurnCompleted
    ) -> None:
        """Wait, then go on with the turn. The thread holds the prompt, so the new turn sends none.

        Args:
            config: The session config.
            params: The failed turn's ``turn/start`` params.
            delay: Seconds to wait.
            failed: The end to report when the turn does not start.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(delay):
                await self._stopped.wait()
        if self._interrupting:
            self._end_turn(TurnCompleted(self._thread_id, "interrupted"))
            return
        self._turn_id = None
        self._prompt_pending = None
        try:
            await self._begin_turn(config, {**params, "input": []})
        except (CodexRpcError, OSError, KeyError, TypeError) as exc:
            logger.warning("Codex did not start the turn again: %s", exc)
            self._end_turn(TurnCompleted(self._thread_id, "interrupted") if self._interrupting else failed)

    def _end_turn(self, event: TurnCompleted) -> None:
        """Clear the turn's state and report its end.

        Args:
            event: The end.
        """
        for request_id in [key for key, waiting in self._inputs.items() if waiting.questions]:
            # The card closes with the turn, so a question without an answer stays in the chat as text.
            for question in self._inputs.pop(request_id).questions:
                lines = [question.question, *(f"- {option.label}" for option in question.options)]
                self._emit(TextDelta("\n\n" + "\n".join(lines), "final"))
        self._hook_block, self._active = "", False
        self._turn_id = None
        self._interrupting = False
        self._compacting = False
        self._error = None
        self._turn_over = True
        self._emit(event)

    async def _on_server_request(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Answer at once, or ask the user (T3's ``handleServerRequest`` handlers).

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
        """
        full_access = self._mode is ChatMode.FULL_ACCESS
        reason = str(params.get("reason") or "")
        if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
            # T3: under the granular Full access policy Codex still asks before commands it deems
            # dangerous; network asks enforce the user's allowlist, so they still ask.
            no_network = not params.get("networkApprovalContext") and not params.get("proposedNetworkPolicyAmendments")
            if method == "item/commandExecution/requestApproval" and full_access and no_network:
                await self._answer(rpc_id, {"decision": "accept"})
                return
            detail = _command_prompt(params)
            await self._ask(rpc_id, method, params, "command", "", detail, reason)
        elif method in ("item/fileChange/requestApproval", "applyPatchApproval"):
            kinds = self._file_kinds.get(str(params.get("itemId")))
            legacy = params.get("fileChanges")
            kinds = kinds if kinds is not None else legacy if isinstance(legacy, dict) else {}
            detail = _file_change_prompt(kinds, str(params.get("grantRoot") or ""))
            await self._ask(rpc_id, method, params, "file_change", "", detail, reason)
        elif method == "item/permissions/requestApproval":
            permissions = params.get("permissions") or {}
            kind = _permissions_kind(permissions)
            detail = _permissions_prompt(permissions)
            await self._ask(rpc_id, method, params, kind, "", detail, reason)
        elif method == "mcpServer/elicitation/request" and not _is_approval(params):
            # The user's own data or link is no permission, so full access asks for it too.
            form = elicitation_input(params)
            if form is None:
                await self._answer(rpc_id, CANCEL)
                return
            request_id = str(rpc_id)
            self._inputs[request_id] = _PendingInput(rpc_id, {}, form.respond)
            self._emit(UserInputRequested(request_id, form.questions))
        elif method == "mcpServer/elicitation/request":
            acceptance = elicitation_response(params, ApprovalDecision.ACCEPT)
            if acceptance["action"] != "accept":
                await self._answer(rpc_id, {"action": "cancel"})
            elif full_access:
                await self._answer(rpc_id, acceptance)
            else:
                title = f"Allow {params.get('serverName')}"
                message = str(params.get("message") or "")
                await self._ask(rpc_id, method, params, "mcp_tool", title, message, "", _elicitation_tool(params))
        elif method == "item/tool/requestUserInput":
            questions, native = _questions(params.get("questions") or [])
            request_id = str(rpc_id)
            self._inputs[request_id] = _PendingInput(rpc_id, native)
            self._emit(UserInputRequested(request_id, questions))
        else:
            await self._send({"id": rpc_id, "error": {"code": -32601, "message": f"{method} is not supported"}})

    async def _ask(
        self,
        rpc_id: Any,
        method: str,
        params: dict[str, Any],
        kind: ApprovalKind,
        title: str,
        detail: str,
        reason: str,
        mcp: tuple[str, str] = ("", ""),
    ) -> None:
        """Emit ``ApprovalRequested``. Codex itself skips what its own session acceptance covers.

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
            kind: The approval kind.
            title: A short label.
            detail: What the user approves: the command, the paths or the permissions.
            reason: Codex's reason for the request.
            mcp: The MCP server and tool that Codex names, or two empty strings.
        """
        request_id = str(rpc_id)
        self._pending[request_id] = _Pending(rpc_id, method, params)
        offers = _elicitation_answers(params) if method == "mcpServer/elicitation/request" else ()
        self._emit(
            ApprovalRequested(
                request_id,
                kind,
                title,
                detail,
                params,
                reason,
                options=offers,
                mcp_server=mcp[0],
                mcp_tool=mcp[1],
            )
        )

    @staticmethod
    def _response(method: str, params: dict[str, Any], decision: ApprovalDecision) -> dict[str, Any]:
        """Build the answer to an approval request.

        Args:
            method: The request method.
            params: Its params.
            decision: The user's answer.

        Returns:
            The JSON-RPC result.
        """
        if method in ("execCommandApproval", "applyPatchApproval"):
            return {"decision": _LEGACY_DECISIONS[decision]}
        if method == "mcpServer/elicitation/request":
            return elicitation_response(params, decision)
        if method == "item/permissions/requestApproval":
            granted = decision in (ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_FOR_SESSION)
            scope = "session" if decision is ApprovalDecision.ACCEPT_FOR_SESSION else "turn"
            return {"permissions": params.get("permissions") if granted else {}, "scope": scope if granted else "turn"}
        return {"decision": _V2_DECISIONS[decision]}

    async def _answer(self, rpc_id: Any, result: dict[str, Any]) -> None:
        """Send the result of a server request.

        Args:
            rpc_id: The request id.
            result: The result.
        """
        await self._send({"id": rpc_id, "result": result})

    async def _read_config(self, cwd: Path | None = None) -> dict[str, Any]:
        """Read the user's effective Codex config with ``config/read``.

        Args:
            cwd: The project's folder, whose own config counts too; ``None`` reads the user's only.

        Returns:
            The config.

        Raises:
            CodexRpcError: When Codex cannot read it.
        """
        params = {"includeLayers": False, **({"cwd": str(cwd)} if cwd else {})}
        read = (await self._request("config/read", params) or {}).get("config")
        return read if isinstance(read, dict) else {}

    async def _instructions(self, config: SessionConfig, review: bool) -> dict[str, Any]:
        """Read the user's config, and choose how Skynet's instructions reach Codex.

        ``developerInstructions`` replaces the user's own ``developer_instructions``. So Skynet's text goes with
        the turn as ``additionalContext``, as in T3, and only joins the user's text where Codex cannot take that.

        Args:
            config: The session config.
            review: Whether the turn is a ``/review``, whose request has no field for the context.

        Returns:
            The thread params for the instructions.

        Raises:
            CodexRpcError: When the user's text is needed and Codex cannot read it.
        """
        prompt = config.system_prompt
        with_turn = not review and self._version >= _CONTEXT_VERSION and len(prompt.encode()) <= _CONTEXT_BYTES
        self._context = prompt if with_turn else ""
        try:
            self._settings = await self._read_config(config.cwd)
        except CodexRpcError:
            if prompt and not with_turn:
                raise
            self._settings = {}
        if not prompt or with_turn:
            return {}
        own = str(self._settings.get("developer_instructions") or "")
        return {"developerInstructions": f"{own}\n\n{prompt}" if own else prompt}

    async def _ensure_thread(self, config: SessionConfig, review: bool = False) -> None:
        """Start the process and open, resume or fork the thread, then roll it back.

        A fork copies ``resume_id`` without its turns (T3 ``forkThread``), so
        the old thread stays as it is; the rollback then runs on the fork.

        Args:
            config: The session config.
            review: Whether the turn is a ``/review``.
        """
        self._mode = config.mode
        self._cwd = config.cwd
        self._new_chat = not config.resume_id
        self._mcp_name = config.mcp.name
        env = {**codex_env(config.mcp.token), **config.env}
        if config.resume_id and not config.fork:
            # A resume of a thread that another process still runs would share that process's rollout file.
            rewound = config.rollback_turns > 0
            reason = kept_clis.LOST_CHAT_REWOUND if rewound else kept_clis.LOST_NEXT_MESSAGE
            await kept_clis.end_before_turn(config.resume_id, reason)
        self._account = kept_clis.account_folder(PROVIDER_ID, config.env)
        self._sign_outs = kept_clis.login_count(PROVIDER_ID, self._account)
        # A new process can use another account, so its limits start new.
        self._limits = None
        await self._start(config.cwd, env, config.launcher)
        params: dict[str, Any] = {
            "cwd": str(config.cwd),
            # Without a pick, the model of the user's config.toml runs.
            **({"model": config.model} if config.model else {}),
            "config": thread_config(config),
            **await self._instructions(config, review),
        }
        if not config.resume_id:
            # Unlike `turn/start`, `review/start` takes no permissions, so the thread must have the chat's.
            load = load_permissions(config.mode) if review else {}
            # An ephemeral thread leaves no session file, so a run adds nothing to the user's Codex history.
            ephemeral = {"ephemeral": True} if config.launcher else {}
            result = await self._request("thread/start", {**params, **load, "threadSource": "user", **ephemeral})
            self._thread_id = str(result["thread"]["id"])
            self._thread_name = result["thread"].get("name")
            self._model = config.model or str(result.get("model") or "")
            self._note_instructions(result, env, config)
            return
        try:
            if config.fork:
                source = {"threadId": config.resume_id, "excludeTurns": True}
                result = await self._load_thread("thread/fork", {**source, **params, **load_permissions(config.mode)})
            else:
                result = await self._load_thread(
                    "thread/resume", {"threadId": config.resume_id, **params, **load_permissions(config.mode)}
                )
            self._thread_id = str(result["thread"]["id"])
            self._thread_name = result["thread"].get("name")
            self._model = config.model or str(result.get("model") or "")
            self._note_instructions(result, env, config)
            if config.rollback_turns > 0:
                await self._revert(config.rollback_turns)
        except CodexRpcError as exc:
            raise CodexResumeError(str(exc), exc.code) from exc

    async def _name_thread(self, config: SessionConfig) -> None:
        """Give the thread the chat's title, which ``codex resume`` lists (T3 ``applyThreadName``).

        Args:
            config: The session config.
        """
        # The thread of a run's own program is ephemeral, so nothing lists it.
        if not config.title or config.launcher or config.title == self._thread_name:
            return
        # An older Codex has no such request, and a name is not worth a failed turn.
        with contextlib.suppress(CodexRpcError, OSError):
            await self._request("thread/name/set", {"threadId": self._thread_id, "name": config.title}, _NAME_SECONDS)
            self._thread_name = config.title

    async def _load_thread(self, method: str, params: dict[str, Any]) -> Any:
        """Resume or fork a thread, also one that is archived or that Codex closes at this moment.

        Args:
            method: ``thread/resume`` or ``thread/fork``.
            params: The request's params.

        Returns:
            The result.

        Raises:
            CodexRpcError: When Codex cannot load the thread.
        """
        try:
            return await self._request(method, params)
        except CodexRpcError as exc:
            if _THREAD_ARCHIVED.search(str(exc)):
                await self._request("thread/unarchive", {"threadId": params["threadId"]})
            elif not _THREAD_CLOSING.search(str(exc)):
                raise
        return await self._request(method, params)

    def _note_instructions(self, result: dict[str, Any], env: Mapping[str, str], config: SessionConfig) -> None:
        """Start to count the instruction files that Codex loaded for the thread.

        The count starts here, so its time limit is mostly over before the first usage needs it.

        Args:
            result: The answer to ``thread/start``, ``thread/resume`` or ``thread/fork``.
            env: The process's environment.
            config: The session config.
        """
        sources = result.get("instructionSources")
        paths = [path for path in sources if isinstance(path, str)] if isinstance(sources, list) else []
        home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
        self._parts = None
        if paths:
            self._parts = asyncio.create_task(
                count_parts(lambda count: instruction_parts(paths, home, config.cwd, count), config.model)
            )

    async def _split(self, usage: UsageUpdated) -> UsageUpdated:
        """Show the loaded instruction files next to the messages; Codex itself reports only totals.

        Args:
            usage: Codex's total.

        Returns:
            The usage, with rows when Codex named its instruction files.
        """
        if self._parts is None:
            return usage
        # A cancelled turn must not cancel the count that the next turn uses.
        return estimated_split(usage, await asyncio.shield(self._parts))

    async def _revert(self, turns: int) -> None:
        """Drop the thread's last turns (T3 ``revertCodexThread``).

        Args:
            turns: How many of the newest turns to drop.

        Raises:
            CodexRpcError: When the history pages repeat a cursor, or the thread has fewer turns.
        """
        remaining = turns
        before: str | None = None
        cursor: str | None = None
        seen: set[str | None] = set()
        while remaining > 0:
            if cursor in seen:
                raise CodexRpcError("Thread history pagination repeated a cursor.")
            seen.add(cursor)
            page = await self._request(
                "thread/turns/list",
                {
                    "threadId": self._thread_id,
                    "cursor": cursor,
                    "limit": min(remaining, 100),
                    "sortDirection": "desc",
                    "itemsView": "summary",
                },
            )
            for turn in page.get("data") or []:
                before = str(turn["id"])
                remaining -= 1
                if remaining == 0:
                    break
            cursor = page.get("nextCursor")
            if cursor is None:
                break
        if remaining > 0 or before is None:
            raise CodexRpcError(f"The thread has fewer than {turns} turns.")
        result = await self._request("thread/revert", {"threadId": self._thread_id, "beforeTurnId": before})
        thread = (result or {}).get("thread") or {}
        self._thread_id = str(thread.get("id") or self._thread_id)

    def _turn_params(self, config: SessionConfig, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Build ``turn/start`` params (T3 ``buildCodexTurnStartParams``).

        Args:
            config: The session config.
            items: The user input.

        Returns:
            The params.
        """
        effort = _effort(config) or self._own_effort
        tier = _service_tier(config.options)
        return {
            "threadId": self._thread_id,
            "input": items,
            "cwd": str(config.cwd),
            **({"model": config.model} if config.model else {}),
            **turn_permissions(config.mode, self._settings),
            **({"effort": effort} if effort else {}),
            **({"serviceTier": tier} if tier else {}),
            **(
                {"additionalContext": {"skynet_instructions": {"kind": "application", "value": self._context}}}
                if self._context
                else {}
            ),
            # T3: Codex supplies its own mode instructions; send both modes to clear Plan on exit.
            "collaborationMode": {
                "mode": config.interaction_mode,
                "settings": {"model": self._model, **({"reasoning_effort": effort} if effort else {})},
            },
        }

    async def _start_turn(self, config: SessionConfig, items: list[dict[str, Any]]) -> None:
        """Start a turn and remember its id.

        Args:
            config: The session config.
            items: The user input.
        """
        params = self._turn_params(config, items)
        self._retry_start = config, params
        self._prompt_pending = True
        await self._begin_turn(config, params)

    async def _begin_turn(self, config: SessionConfig, params: dict[str, Any]) -> None:
        """Send ``turn/start`` and remember the turn's id.

        Args:
            config: The session config.
            params: The request's params.
        """
        result = await self._request("turn/start", params)
        self._turn_id = str(result["turn"]["id"])
        # The thread of a run's own program is ephemeral, so no session file needs its tier.
        if config.launcher is None:
            codex_turn_tiers.note_turn(
                cli_accounts.settings.local_state_dir,
                params["threadId"],
                self._turn_id,
                self._model,
                params.get("serviceTier"),
            )
        # An interrupt can arrive before Codex names the turn.
        if self._interrupting:
            await self._send_interrupt(self._turn_id)

    async def _start_review(self, instructions: str) -> None:
        """Start a review of the uncommitted changes, or of what the user asks for.

        Args:
            instructions: The text after ``/review``.
        """
        target = {"type": "custom", "instructions": instructions} if instructions else {"type": "uncommittedChanges"}
        params = {"threadId": self._thread_id, "target": target, "delivery": "inline"}
        result = await self._request("review/start", params)
        self._turn_id = str(result["turn"]["id"])
        if self._interrupting:
            await self._send_interrupt(self._turn_id)

    async def _skills(self, folder: Path) -> list[dict[str, Any]]:
        """Read the enabled skills of a folder.

        Args:
            folder: The folder.

        Returns:
            The skills.
        """
        if not self._skills_waited:
            self._skills_waited = True
            with contextlib.suppress(TimeoutError, CodexRpcError, OSError):
                async with asyncio.timeout(_REMOTE_SKILLS_SECONDS):
                    await self._remote_skills()
        return _skill_rows(await self._request("skills/list", {"cwds": [str(folder)]}))

    async def _remote_skills(self) -> None:
        """Wait until Codex loaded the skills of remote plugins, which come some time after its start."""
        if self._skills_changed.is_set():
            return
        answer = await self._request("plugin/installed", {})
        markets = answer.get("marketplaces") if isinstance(answer, dict) else None
        plugins = [
            plugin
            for market in markets or []
            if isinstance(market, dict)
            for plugin in market.get("plugins") or []
            if isinstance(plugin, dict) and plugin.get("installed") and plugin.get("enabled")
        ]
        if any(
            isinstance(plugin.get("source"), dict) and plugin["source"].get("type") == "remote" for plugin in plugins
        ):
            await self._skills_changed.wait()

    async def _message_input(self, text: str, attachments: Sequence[Attachment] = ()) -> list[dict[str, Any]]:
        """Build the input of a plain message, with the skills that it names.

        Args:
            text: The message.
            attachments: The turn's files.

        Returns:
            The input items.
        """
        if _SKILL_MENTION.search(text) is None:
            return turn_input(text, attachments)
        try:
            skills = await self._skills(self._cwd)
        except CodexRpcError:
            return turn_input(text, attachments)
        text, items = _skill_mentions(text, skills)
        return [*turn_input(text, attachments), *items]

    async def _skill_input(self, config: SessionConfig, prompt: str) -> tuple[CommandsListed, list[dict[str, Any]]]:
        """Turn a typed command that is no built-in into the input for its skill.

        Args:
            config: The session config.
            prompt: The message, which starts with a slash.

        Returns:
            The command list, and the turn's input: the plain text when Codex has no such skill.
        """
        skills = await self._skills(config.cwd)
        rows = command_rows(skills)
        text, known = resolve_command(clean(rows), prompt)
        if known == "text":
            text, items = _skill_mentions(prompt, skills)
            return CommandsListed(rows), [*turn_input(text, config.attachments), *items]
        # Codex reads a skill from its `$name`; the extra item names the file, so it does not search for it.
        text = f"${text.removeprefix('/').removeprefix('$')}"
        name = text.split(maxsplit=1)[0][1:]
        path = next((skill.get("path") for skill in skills if skill["name"] == name), None)
        item = [{"type": "skill", "name": name, "path": path}] if path else []
        text, items = _skill_mentions(text, skills)
        others = [other for other in items if other["name"] != name]
        return CommandsListed(rows), [*turn_input(text, config.attachments), *item, *others]

    async def _goal_turn(
        self, command: str, objective: str
    ) -> tuple[list[GoalUpdated], str | None, list[dict[str, Any]] | None]:
        """Run a ``/goal`` command (T3 ``runGoalCommand``).

        The goal events go back to ``run_turn`` and not to the queue, so they
        come before the events of the turn the command starts.

        Args:
            command: ``show``, ``clear``, ``pause``, ``resume`` or ``set``.
            objective: The new objective for ``set``.

        Returns:
            The goal events, the reply text, and the input of the turn to start;
            ``None`` input means the command needs no turn.

        Raises:
            CodexRpcError: When the objective is too long or a goal request fails.
        """
        if command == "set" and len(objective) > _MAX_GOAL_CHARS:
            raise CodexRpcError(f"the goal has {len(objective)} characters; the limit is {_MAX_GOAL_CHARS}")
        thread = {"threadId": self._thread_id}
        current = _goal_of((await self._request("thread/goal/get", thread) or {}).get("goal"))
        events = self._goal_change(current)
        if command == "show":
            if current is None:
                return events, "No goal is set.", None
            return events, f"Goal {current[1].replace('_', ' ')}: {current[0]}", None
        if command == "clear":
            cleared = (await self._request("thread/goal/clear", thread) or {}).get("cleared")
            return events + self._goal_change(None), (None if cleared else "No goal is set."), None
        if current is None and command != "set":
            return events, "No goal is set.", None
        if command == "pause":
            result = await self._request("thread/goal/set", {**thread, "status": "paused"})
            return events + self._goal_change(_goal_of((result or {}).get("goal"))), None, None
        if command == "set":
            if current is not None:
                await self._request("thread/goal/clear", thread)
            # T3: keep it paused until our turn starts, so Codex cannot start one first.
            result = await self._request("thread/goal/set", {**thread, "objective": objective, "status": "paused"})
            events += self._goal_change(_goal_of((result or {}).get("goal")))
            # T3: a bare objective gets echoed back, and Codex rejects a create_goal for a goal that exists.
            text = f"This thread's goal is already set. Do not call create_goal. Start working on it now: {objective}"
            return events, None, turn_input(text)
        return events, None, []

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message and stream the turn's events.

        ``/compact`` compacts the thread and ``/goal`` runs a goal command, as in T3. ``/review`` starts Codex's
        own review, and the name of a skill runs the skill.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        typed = split_command(prompt.strip())
        command = typed[0].lower() if typed else ""
        try:
            await self._ensure_thread(config, command == "review")
            await self._name_thread(config)
            if self._interrupting:
                # A Stop during the setup sends no prompt, so no tool runs after it.
                yield TurnCompleted(self._thread_id or config.resume_id, "interrupted")
                return
            self._own_effort = "" if _effort(config) else await self._checked_effort()
            self._mode = config.mode
            self._final_items.clear()
            self._final_texts.clear()
            self._review = ""
            self._hook_block, self._active = "", False
            # A resumed thread can keep its older instructions, so the note also goes with the turn.
            note = turn_input(config.command_note)
            goal = goal_command(prompt)
            if goal is not None:
                goal_events, reply, items = await self._goal_turn(*goal)
                if items is None:
                    for event in goal_events:
                        yield event
                    if reply:
                        yield TextDelta(reply, "final")
                    yield TurnCompleted(self._thread_id)
                    return
                await self._start_turn(config, items + turn_input("", config.attachments) + note)
                # A Stop that came first keeps the goal paused.
                if not self._interrupting:
                    self._goal_starting = True
                    try:
                        params = {"threadId": self._thread_id, "status": "active"}
                        result = await self._request("thread/goal/set", params)
                    finally:
                        self._goal_starting = False
                    goal_events += self._goal_change(_goal_of((result or {}).get("goal")))
                for event in goal_events:
                    yield event
            elif command == "compact":
                if config.attachments:
                    yield Notice("warning", "/compact takes no files, so the agent did not read them.")
                self._compacting = True
                await self._request("thread/compact/start", {"threadId": self._thread_id})
            elif typed and command == "review":
                # `review/start` takes no note. Codex gives the reviewer the thread's developer instructions, which hold it.
                items = turn_input(typed[1], config.attachments)
                await self._start_review(items[0]["text"] if items else "")
            elif typed and command == "init":
                text = f"{_INIT_PROMPT}\n\n{typed[1]}" if typed[1] else _INIT_PROMPT
                await self._start_turn(config, turn_input(text, config.attachments) + note)
            elif typed:
                listed, items = await self._skill_input(config, prompt.strip())
                yield listed
                await self._start_turn(config, items + note)
            else:
                await self._start_turn(config, await self._message_input(prompt, config.attachments) + note)
        except (CodexRpcError, OSError, KeyError, TypeError) as exc:
            busy = (
                isinstance(exc, CodexRpcError)
                and exc.code == _INVALID_REQUEST
                and "already has an active writer" in str(exc)
            )
            # The thread is good, so the chat keeps it.
            failed = isinstance(exc, CodexResumeError) and not busy
            resume_id = None if failed else self._thread_id or config.resume_id
            error = _THREAD_BUSY if busy else self._failure(str(exc))
            yield TurnCompleted(resume_id, "error", error, resume_failed=failed)
            return
        while True:
            event = await self._events.get()
            if event is _EOF:
                await self._wait_exit()
                yield TurnCompleted(self._thread_id, "error", self._failure("the codex app-server stopped"))
                return
            if isinstance(event, TurnCompleted):
                for late in self._hand_over(config, event):
                    yield late
                yield event
                return
            if event is _LIMIT_SURE or event is _LIMIT_MAYBE:
                exhausted, resets_at = await self._account_reset()
                if not exhausted and event is _LIMIT_MAYBE:
                    continue
                event = UsageLimitReached(resets_at, window_label=_full_window(self._limits))
            if isinstance(event, UsageUpdated):
                event = await self._split(event)
            yield event

    async def _checked_effort(self) -> str:
        """Find the effort for a turn without a pick, as config.toml can name one that the model rejects.

        Returns:
            The model's default effort, or an empty string when Codex's own choice works.
        """
        level = self._settings.get("model_reasoning_effort")
        if not level:
            return _default_effort(self._model, {})
        try:
            rows = (await self._request("model/list", {})).get("data") or []
        except (CodexRpcError, AttributeError):
            return ""
        row = next((row for row in rows if isinstance(row, dict) and row.get("model") == self._model), {})
        efforts = _model_efforts(row)
        return _default_effort(self._model, row) if efforts and level not in efforts else ""

    async def _account_reset(self) -> tuple[bool, float | None]:
        """Find when the used-up account can work again; Codex names no time in the failure itself.

        Returns:
            Whether a limit window is used up, and its reset as epoch seconds when it is known.
        """
        exhausted, resets_at = _limit_reset(self._limits)
        if resets_at is None:
            with contextlib.suppress(CodexRpcError, OSError):
                answer = await self._request("account/rateLimits/read", None, _LIMITS_READ_SECONDS) or {}
                limits = (answer.get("rateLimitsByLimitId") or {}).get("codex") or answer.get("rateLimits")
                if isinstance(limits, dict):
                    self._on_rate_limits(limits)
                    exhausted, resets_at = _limit_reset(self._limits)
        return exhausted, resets_at or _reset_in_text(self._limit_message)

    def _hand_over(self, config: SessionConfig, end: TurnCompleted) -> list[ProviderEvent]:
        """Turn the work that is open at the end of the turn into background work, when Codex can go on with it.

        Args:
            config: The session config.
            end: The end of the turn.

        Returns:
            The events to stream before ``end``: the calls that started or ended right behind it, and one
            background end for each open call. Only the first when the process closes with the turn.
        """
        queued = []
        while not self._events.empty():
            queued.append(self._events.get_nowait())
        # What follows the process's end or a turn that Codex began by itself is not this turn's.
        own = list(itertools.takewhile(lambda event: event is not _EOF and event is not _SELF_TURN, queued))
        # Only the turn can add a row. And no watcher reads these when the process closes, and then the chat
        # would hear that ended work is lost.
        late: list[ProviderEvent] = [
            event for event in own if isinstance(event, ToolStarted | ToolFinished | ToolOutputDelta)
        ]
        for event in queued:
            if event not in late:
                self._events.put_nowait(event)
        running = {self._children[thread] for thread in self._child_turns if thread in self._children}
        # A command without a process id has no Stop, so Codex does not stay up for it alone.
        handed = {call: process is not None for call, (_, process) in self._commands.items()}
        handed |= {call: True for call in self._open_subagents if call in running}
        # An active goal makes Codex start paid turns by itself. An open question needs the user, who is gone.
        if (
            not config.keep_alive
            or config.launcher is not None
            or config.on_background_end is None
            or end.stop_reason != "end_turn"
            or self._interrupting
            or self._goal[1] == "active"
            or self._pending
            or self._inputs
            or not any(handed.values())
            or len(own) < len(queued)
        ):
            return late
        self._on_background_end = config.on_background_end
        self._handed = handed
        return [
            *late,
            *(
                ToolFinished(call, self._tails.get(call, ""), False, background=True, stoppable=stoppable)
                for call, stoppable in handed.items()
            ),
        ]

    def _failure(self, reason: str) -> str:
        """Add the stderr tail to a failure reason.

        Args:
            reason: The failure.

        Returns:
            The reason, with the last stderr line when there is one.
        """
        tail = self._stderr.decode(errors="replace").strip().splitlines()
        return f"{reason}: {tail[-1]}" if tail else reason

    async def _wait_exit(self) -> None:
        """Give a dying process a moment to exit so its stderr is read."""
        if self._proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._proc.wait(), _STOP_GRACE_SECONDS)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*self._tasks[1:], return_exceptions=True), _STOP_GRACE_SECONDS)

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an ``ApprovalRequested`` event; ``CANCEL`` also interrupts the turn.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        pending = self._pending.pop(request_id, None)
        if pending is None:
            return
        with contextlib.suppress(CodexRpcError):
            await self._answer(pending.rpc_id, self._response(pending.method, pending.params, decision))
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event (T3 ``toCodexUserInputAnswers``).

        Args:
            request_id: The event's request id.
            answers: Question id to the picked labels or the typed text.

        Returns:
            Whether the CLI got the answers.
        """
        pending = self._inputs.pop(request_id, None)
        if pending is None:
            return False
        if pending.questions:
            parts = [
                f"{question.question}\n{', '.join(values)}"
                for question in pending.questions
                if (values := [str(value) for value in answers.get(question.id, []) if str(value).strip()])
            ]
            # A closed card sends nothing, as Codex does not wait.
            return await self.steer("\n\n".join(parts)) if parts else True
        if pending.respond is not None:
            result = pending.respond(answers)
        else:
            native = {
                pending.native_ids[question]: {"answers": [str(value) for value in values]}
                for question, values in answers.items()
                if question in pending.native_ids
            }
            result = {"answers": native}
        try:
            await self._answer(pending.rpc_id, result)
        except CodexRpcError:
            return False
        return True

    async def steer(self, text: str) -> bool:
        """Add a user message to the running turn with ``turn/steer`` (T3 ``steerTurn``).

        Args:
            text: The message.

        Returns:
            Whether Codex took it; ``False`` when no turn runs.
        """
        if self._turn_id is None or self._thread_id is None or self._compacting:
            return False
        items = await self._message_input(text)
        params = {
            "threadId": self._thread_id,
            "expectedTurnId": self._turn_id,
            "clientUserMessageId": str(uuid.uuid4()),
            "input": items,
        }
        try:
            await self._request("turn/steer", params)
        except CodexRpcError:
            return False
        return True

    async def _send_interrupt(self, turn_id: str) -> None:
        """Ask Codex to stop a turn, again and again while its queue is full.

        Args:
            turn_id: The turn.
        """
        for _ in range(_INTERRUPT_RETRIES + 1):
            try:
                await self._request("turn/interrupt", {"threadId": self._thread_id, "turnId": turn_id})
                return
            except CodexRpcError as exc:
                if exc.code != _OVERLOADED:
                    return
            await asyncio.sleep(_INTERRUPT_RETRY_SECONDS)
            if self._turn_id != turn_id:
                return

    async def _pause_goal(self) -> None:
        """Pause the thread's goal, so Codex starts no more turns for it."""
        params = {"threadId": self._thread_id, "status": "paused"}
        try:
            result = await self._request("thread/goal/set", params, _GOAL_PAUSE_SECONDS)
        except CodexRpcError as exc:
            logger.warning("Codex did not pause the goal: %s", exc)
            return
        for event in self._goal_change(_goal_of((result or {}).get("goal"))):
            self._emit(event)

    async def interrupt(self) -> None:
        """Stop the current turn with ``turn/interrupt``, and pause an active goal first."""
        self._interrupting = True
        self._stopped.set()
        # An interrupt alone leaves the goal active, and Codex then starts the next paid turn by itself. The
        # process closes with the turn, so the pause goes first.
        if self._goal_starting or self._goal[1] == "active":
            await self._pause_goal()
        if self._turn_id is not None:
            await self._send_interrupt(self._turn_id)

    async def stop_subagent(self, call_id: str) -> SubagentOutcome | None:
        """Stop one subagent of the running turn; the turn goes on.

        Args:
            call_id: The call that started the subagent.

        Returns:
            How it ended, or ``None`` when it is not open here or no end came in time.
        """
        return await self.stop_call(call_id) if call_id in self._open_subagents else None

    async def stop_call(self, call_id: str) -> SubagentOutcome | None:
        """Stop one open command or subagent, and wait for its end.

        Args:
            call_id: The call.

        Returns:
            How it ended, or ``None`` when Codex cannot stop it or no end came in time.
        """
        thread, process = self._commands.get(call_id, (None, None))
        if process is not None:
            method, params = "thread/backgroundTerminals/terminate", {"threadId": thread, "processId": process}
        else:
            child = next((child for child, call in self._children.items() if call == call_id), None)
            if child is None or not self._child_turns.get(child):
                return None
            method, params = "turn/interrupt", {"threadId": child, "turnId": self._child_turns[child]}
        stop = self._stops.setdefault(call_id, asyncio.get_running_loop().create_future())
        try:
            answer = await self._request(method, params, _STOP_CALL_SECONDS)
            refused = process is not None and not (answer or {}).get("terminated")
        except CodexRpcError:
            refused = True
        # The end can come before the answer, and then it counts, also when the process closed meanwhile.
        if refused and not stop.done():
            self._stops.pop(call_id, None)
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(stop), _STOP_CALL_SECONDS)
        except TimeoutError:
            return None

    def _park(self) -> bool:
        """Keep the process for the work that the turn handed over.

        Returns:
            Whether it stays up.
        """
        proc, thread = self._proc, self._thread_id
        signed_out = self._sign_outs != kept_clis.login_count(PROVIDER_ID, self._account)
        if proc is None or proc.returncode is not None or thread is None or self._interrupting or signed_out:
            reason = kept_clis.LOST_SIGNED_OUT if signed_out else kept_clis.LOST_CLI_CLOSED
            if self._on_background_end is not None:
                self._on_background_end(
                    [BackgroundEnded(call, "lost", reason, title=self._rows[call].title) for call in self._handed]
                )
            return False
        entry = _KeptCodex(
            provider_id=PROVIDER_ID,
            account=self._account,
            takes_turns=False,
            proc=proc,
            loop=asyncio.get_running_loop(),
            open_tasks=set(self._handed),
            task_calls={call: call for call in self._handed},
            titles={call: self._rows[call].title for call in self._handed},
            on_background_end=self._on_background_end,
            session=self,
        )
        entry.watcher = asyncio.create_task(self._watch(thread, entry))
        entry.watcher.add_done_callback(log_failure)
        self._parked = True
        kept_clis.park(thread, entry)
        return True

    async def _watch(self, thread: str, entry: _KeptCodex) -> None:
        """Report the ends of a kept process's work, and close the process after the last one that has a Stop.

        Work that a kept subagent starts now has no row, so nobody can stop it. It does not keep the process
        up, and the chat hears when it is lost.

        Args:
            thread: The kept process's thread.
            entry: The kept process.
        """
        holds = {call for call, stoppable in self._handed.items() if stoppable}
        # The subagent call that started each call without a row.
        rowless: dict[str, str | None] = {}
        while entry.open_tasks & holds or not self._events.empty():
            try:
                # Python 3.11's ``wait_for`` loses a cancel that comes together with an event.
                async with asyncio.timeout(_EXIT_POLL_SECONDS):
                    event = await self._events.get()
            except TimeoutError:
                # A command that Codex started can hold stdout open after Codex died, and then no end of file comes.
                if entry.proc.returncode is None:
                    continue
                event = _EOF
            if event is _EOF or event is _SELF_TURN:
                # No chat turn would stream or bill a turn that Codex starts by itself, so it does not go on.
                entry.watcher = None
                kept_clis.lose(thread, entry, kept_clis.LOST_CLI_CLOSED)
                return
            if isinstance(event, ApprovalRequested):
                await self.respond(event.request_id, ApprovalDecision.DECLINE)
            elif isinstance(event, UserInputRequested):
                await self.respond_input(event.request_id, {})
            elif isinstance(event, ToolStarted) and event.kind in ("command", "subagent"):
                call = event.call_id
                rowless[call] = event.parent_call_id
                entry.open_tasks.add(call)
                entry.task_calls[call] = call
                entry.titles[call] = event.title
            elif isinstance(event, ToolFinished) and event.call_id in entry.open_tasks:
                call = event.call_id
                is_agent = self._rows[call].kind == "subagent"
                ended = BackgroundEnded(
                    call,
                    self._outcomes.get(call, "completed"),
                    exit_code=event.exit_code,
                    output="" if is_agent else event.output[-_END_OUTPUT_CHARS:],
                    report=(self._reports.get(call) or event.output)[:_REPORT_CHARS] if is_agent else "",
                    title=entry.titles.get(call, ""),
                )
                # A subagent that still works hears itself how the work that it started ended.
                heard = rowless.get(call) in entry.open_tasks
                if entry.on_background_end is not None and not heard:
                    entry.on_background_end([ended])
                entry.open_tasks.discard(call)
                del entry.task_calls[call]
        entry.watcher = None
        kept_clis.lose(thread, entry, kept_clis.LOST_CLI_CLOSED)

    async def close(self) -> None:
        """End the app-server, or keep it for the work that the turn handed over. Safe to call twice."""
        if self._parked or (self._handed and self._park()):
            return
        self._handed = {}
        await self.shut()

    async def shut(self) -> None:
        """Kill the app-server's process group. Safe to call twice."""
        for thread in {thread for thread, process in self._commands.values() if process is not None}:
            # Codex can run a background command in a process session of its own, which the kill below misses.
            with contextlib.suppress(CodexRpcError):
                await self._request("thread/backgroundTerminals/clean", {"threadId": thread}, _STOP_CALL_SECONDS)
        proc, self._proc = self._proc, None
        if proc is not None:
            await kept_clis.stop_cli(proc, _STOP_GRACE_SECONDS)
        tasks = [*self._tasks, *self._background]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []

    async def list_commands(self, folder: Path, env: Mapping[str, str]) -> list[CliCommand]:
        """Read the skills of a folder with ``skills/list``, and add the built-ins.

        Args:
            folder: The folder.
            env: The account's folder variable.

        Returns:
            The commands.
        """
        try:
            await self._start(folder, {**codex_env(), **env})
            return clean(command_rows(await self._skills(folder)))
        finally:
            await self.close()

    async def list_hooks(self, folder: PurePath, env: Mapping[str, str]) -> list[CliHook]:
        """Read the hooks of a folder with ``hooks/list``, which starts none of them.

        Args:
            folder: The project's folder. It goes as data only: the process runs in an empty folder, because a
                CLI can run what its own folder holds.
            env: The account's folder variable.

        Returns:
            The hooks. With the engine in WSL, they come from the Linux system.
        """
        if wsl_engine.is_on():
            try:
                await self._start_in_wsl(env)
                return clean_hooks(_hook_rows(await self._request("hooks/list", {"cwds": [str(folder)]})))
            finally:
                await self.close()
        with tempfile.TemporaryDirectory(prefix="skynet-codex-", ignore_cleanup_errors=True) as empty:
            try:
                await self._start(Path(empty), {**codex_env(), **env})
                return clean_hooks(_hook_rows(await self._request("hooks/list", {"cwds": [str(folder)]})))
            finally:
                # Windows removes no folder that a live process works in.
                await self.close()

    async def list_models(self, account: str | None = None) -> list[ProviderModel]:
        """Read the CLI's models with ``model/list``, page by page (T3 ``CodexProvider.ts``).

        Args:
            account: The account of the chat whose menu asks, or ``None`` for the default.

        Returns:
            The models, or ``[]`` when the CLI is missing or fails, or its account cannot be used.
        """
        models: list[ProviderModel] = []
        signed_out = False
        try:
            env = {**codex_env(), **listing_env(PROVIDER_ID, account)}
            with tempfile.TemporaryDirectory(prefix="skynet-codex-", ignore_cleanup_errors=True) as folder:
                try:
                    await self._start(Path(folder), env)
                    cursor: str | None = None
                    while True:
                        result = await self._request("model/list", {"cursor": cursor} if cursor else {})
                        models.extend(
                            ProviderModel(
                                str(row["model"]),
                                str(row.get("displayName") or row["model"]),
                                _model_efforts(row),
                                _model_fast(row),
                                default=row.get("isDefault") is True,
                                options=_tier_options(row),
                            )
                            for row in result.get("data") or []
                        )
                        cursor = result.get("nextCursor")
                        if not cursor:
                            break
                    # An older codex answers with an error, which must not lose the models.
                    with contextlib.suppress(CodexRpcError):
                        models = _own_model_first(models, (await self._read_config()).get("model"))
                    with contextlib.suppress(CodexRpcError):
                        read = await self._request("account/read", {}, _ACCOUNT_READ_SECONDS)
                        signed_out = read.get("account") is None and read.get("requiresOpenaiAuth") is True
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except (AccountError, CodexRpcError, OSError, KeyError, TypeError, AttributeError):
            return []
        return SignedOutModels(models) if signed_out else models


@dataclass(kw_only=True, eq=False)
class _KeptCodex(kept_clis.KeptCli):
    """A Codex app-server that stays up for its background commands and subagents."""

    session: CodexChatSession

    async def shut(self) -> None:
        """Stop the app-server."""
        await self.session.shut()

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Stop one command or subagent; its call id is also its task id.

        Args:
            task_id: The call.

        Returns:
            How it ended, or ``None`` when no end came in time.
        """
        return await self.session.stop_call(task_id)


class _CodexFactory:
    """The ``codex-cli`` provider module hooks."""

    provider_id = PROVIDER_ID
    label = "Codex"
    binary = "codex"
    capabilities = frozenset(
        {
            "attachments",
            "auto_review",
            "background_work",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "plan_mode",
            "rollback",
            "steer",
            "stop_subagent",
            "todo_list",
            "tool_search",
            "user_input",
        }
    )

    def available(self) -> bool:
        """Return whether ``codex`` is on this host.

        Returns:
            Whether the binary was found.
        """
        return find_codex() is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return the CLI's models from ``model/list``.

        Returns:
            The models, or ``[]``.
        """
        return await CodexChatSession().list_models()

    async def list_account_models(self, account: str) -> list[ProviderModel]:
        """Return the models that one account can use.

        Args:
            account: The account's id.

        Returns:
            The models, or ``[]``.
        """
        return await CodexChatSession().list_models(account)

    async def list_commands(self, env: Mapping[str, str]) -> list[CliCommand]:
        """Return the CLI's slash commands, read in an empty folder so that no code of a project runs.

        Args:
            env: The account's folder variable.

        Returns:
            The commands.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-codex-", ignore_cleanup_errors=True) as empty:
            return await CodexChatSession().list_commands(Path(empty), env)

    async def list_hooks(self, folder: PurePath, env: Mapping[str, str]) -> list[CliHook]:
        """Return the hooks that the CLI has for a folder.

        Args:
            folder: The project's folder.
            env: The account's folder variable.

        Returns:
            The hooks.
        """
        return await CodexChatSession().list_hooks(folder, env)

    def create(self) -> CodexChatSession:
        """Return a new session.

        Returns:
            The session.
        """
        return CodexChatSession()


PROVIDER = _CodexFactory()
