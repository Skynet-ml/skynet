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
import re
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from textwrap import shorten
from typing import Any, Literal

from core.async_tasks import log_failure
from core.local import cli_settings, tool_images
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
    command_word,
    resolve_command,
    split_command,
)
from core.local.codex_cli import TOKEN_ENV, codex_env, find_codex
from core.platform_compat import new_group_kwargs

PROVIDER_ID = "codex-cli"
_CLIENT_NAME = "skynet"
_REQUEST_TIMEOUT_SECONDS = 60.0
# T3: "Initialize normally answers in under a second; leave room for a slow first launch."
_INITIALIZE_TIMEOUT_SECONDS = 30.0
_STOP_GRACE_SECONDS = 3.0
_ACCOUNT_READ_SECONDS = 5.0
# How long one stop of a command or a subagent may take, first for Codex's answer and then for the end.
_STOP_CALL_SECONDS = 2.0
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
# Codex's ``ReasoningEffort`` values; Skynet's retired ``ultra`` and ``ultracode`` levels are left out.
_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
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


# The app-server lists skills only. Skynet runs these built-ins of the terminal by their own requests, so they
# do not depend on the text a model gets. ``init`` has no request; the terminal sends a stored prompt too.
_BUILT_INS: tuple[dict[str, Any], ...] = (
    {"name": "compact"},
    {"name": "goal", "hint": "[objective|clear|edit|pause|resume]"},
    {"name": "review", "hint": "[instructions]"},
    {"name": "init"},
)
_INIT_PROMPT = (
    "Write an AGENTS.md file in the root of this project for the coding agents that work here. Read the project "
    "first. Say how to build, test and check it, how its files are arranged, and which rules its code follows. "
    "Keep it short and use only facts from the project. If AGENTS.md exists, improve it and keep what is still right."
)


class CodexRpcError(RuntimeError):
    """The app-server answered a request with a JSON-RPC error, or went away."""


class CodexResumeError(CodexRpcError):
    """The app-server could not resume, fork or roll back the thread."""


def turn_permissions(mode: ChatMode) -> dict[str, Any]:
    """Map a runtime mode to Codex turn permissions (T3 ``codexRuntimeModeTurnDefaults``).

    Args:
        mode: The chat's runtime mode.

    Returns:
        ``approvalPolicy``, ``approvalsReviewer`` and ``sandboxPolicy`` for ``turn/start``.
    """
    if mode is ChatMode.SUPERVISED:
        return {"approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandboxPolicy": {"type": "readOnly"}}
    if mode is ChatMode.AUTO_ACCEPT_EDITS:
        return {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "user",
            "sandboxPolicy": {"type": "workspaceWrite"},
        }
    if mode is ChatMode.AUTO:
        return {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review",
            "sandboxPolicy": {"type": "workspaceWrite"},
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
    turn = turn_permissions(mode)
    sandbox = "danger-full-access" if turn["sandboxPolicy"]["type"] == "dangerFullAccess" else "read-only"
    return {
        "approvalPolicy": turn["approvalPolicy"],
        "approvalsReviewer": turn["approvalsReviewer"],
        "sandbox": sandbox,
    }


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
        **({"model_reasoning_effort": config.options.effort} if config.options.effort in _EFFORTS else {}),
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


# The fields of a command or file request that ask for more than the command or the file change itself.
_WIDER_FIELDS = ("grantRoot", "networkApprovalContext", "proposedNetworkPolicyAmendments", "additionalPermissions")


def _widens_access(method: str, params: dict[str, Any]) -> bool:
    """Tell whether an approval adds folders, network access or permissions.

    Args:
        method: The request method.
        params: The approval request params.

    Returns:
        True for a permission profile, and for a command or file change that carries one of the wider fields.
    """
    return method == "item/permissions/requestApproval" or any(params.get(field) for field in _WIDER_FIELDS)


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


def _retry_notice(error: dict[str, Any]) -> Notice:
    """Describe a retry Codex makes (T3's ``error`` handler with ``willRetry``).

    Args:
        error: The notification's ``error``.

    Returns:
        A warning, ``rate_limit`` for a usage or rate limit, else ``retry``.
    """
    info = error.get("codexErrorInfo")
    exhausted = info.get("responseTooManyFailedAttempts") if isinstance(info, dict) else None
    limited = _error_code(info) in ("usageLimitExceeded", "rateLimitExceeded") or (
        isinstance(exhausted, dict) and exhausted.get("httpStatusCode") == 429
    )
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
        ``ACCEPT_FOR_SESSION`` for a session option, else ``None``. Skynet has no "always" answer.
    """
    return ApprovalDecision.ACCEPT_FOR_SESSION if "session" in value.lower() else None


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
        return all(
            _persistence(option) or _ONCE_OPTION.match(option.strip()) or "always" in option.lower()
            for option in options
        )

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
    persist = "session" if decision is ApprovalDecision.ACCEPT_FOR_SESSION else None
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
            content[key] = False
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
    allow_key: str | None


@dataclass
class _PendingInput:
    """One user-input request that waits for the user."""

    rpc_id: Any
    native_ids: dict[str, str]
    # Builds the result of an MCP form; ``None`` for Codex's own questions.
    respond: Callable[[dict[str, list[str]]], dict[str, Any]] | None = None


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
        # T3's per-thread session allowance: kinds the user accepted for the session.
        self._allowed: set[str] = set()
        self._mode = ChatMode.SUPERVISED
        self._thread_id: str | None = None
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
        self._code: str | None = None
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
            "app-server",
            *cli_settings.launch_flags("codex-cli"),
            "-c",
            "thread_unload_delay_secs=0",
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        kept_clis.record_cli(self._proc)
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]
        await self._request(
            "initialize",
            {
                "clientInfo": {"name": _CLIENT_NAME, "title": _CLIENT_NAME, "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
            _INITIALIZE_TIMEOUT_SECONDS,
        )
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

    async def _request(self, method: str, params: dict[str, Any], wait: float = _REQUEST_TIMEOUT_SECONDS) -> Any:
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
                    future.set_exception(CodexRpcError(str(error.get("message") or error)))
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
        self._events.put_nowait(event)

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        """Turn a notification into chat events.

        A subagent's child thread reports on its own thread id; its events
        carry the spawning call as ``parent_call_id`` and never end the turn.

        Args:
            method: The notification method.
            params: Its params.
        """
        thread = params.get("threadId")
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
                self._code = _error_code(error.get("codexErrorInfo"))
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
                self._emit(Notice("warning", f"MCP server {name} failed to start" + (f": {error}" if error else ".")))
        elif method == "thread/goal/updated":
            for event in self._goal_change(_goal_of(params.get("goal"))):
                self._emit(event)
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
        if kind == "agentMessage":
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
        if item.get("phase") is not None:
            self._phases[item_id] = str(item["phase"])
        phase = self._phases.get(item_id)
        buffered = self._buffers.pop(item_id, "")
        streamed = self._streamed.pop(item_id, "")
        text = str(item.get("text") or buffered)
        if parent is not None and text:
            self._reports[parent] = text
        if parent is None and phase in (None, "final_answer"):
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
            codes = (self._code, _error_code((turn.get("error") or {}).get("codexErrorInfo")))
            if "usageLimitExceeded" in codes:
                self._emit(UsageLimitReached())
            event = TurnCompleted(
                self._thread_id, "error", str(message or "the turn failed"), signed_out="unauthorized" in codes
            )
        elif self._hook_block and not self._active:
            event = TurnCompleted(self._thread_id, "error", self._hook_block)
        else:
            event = TurnCompleted(self._thread_id)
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
            await self._ask(rpc_id, method, params, "command", "", detail, reason, "command")
        elif method in ("item/fileChange/requestApproval", "applyPatchApproval"):
            kinds = self._file_kinds.get(str(params.get("itemId")))
            legacy = params.get("fileChanges")
            kinds = kinds if kinds is not None else legacy if isinstance(legacy, dict) else {}
            detail = _file_change_prompt(kinds, str(params.get("grantRoot") or ""))
            await self._ask(rpc_id, method, params, "file_change", "", detail, reason, "file_change")
        elif method == "item/permissions/requestApproval":
            permissions = params.get("permissions") or {}
            kind = _permissions_kind(permissions)
            detail = _permissions_prompt(permissions)
            await self._ask(rpc_id, method, params, kind, "", detail, reason, None)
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
                await self._ask(rpc_id, method, params, "mcp_tool", title, message, "", None, _elicitation_tool(params))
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
        allow_key: str | None,
        mcp: tuple[str, str] = ("", ""),
    ) -> None:
        """Answer from the session allowance, or emit ``ApprovalRequested``.

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
            kind: The approval kind.
            title: A short label.
            detail: What the user approves: the command, the paths or the permissions.
            reason: Codex's reason for the request.
            allow_key: The session-allowance kind, or ``None`` when the request has none.
            mcp: The MCP server and tool that Codex names, or two empty strings.
        """
        widens = _widens_access(method, params)
        # The earlier answer was for the kind of action, so it does not cover a new folder or network access.
        if not widens and allow_key is not None and allow_key in self._allowed:
            await self._answer(rpc_id, self._response(method, params, ApprovalDecision.ACCEPT_FOR_SESSION))
            return
        request_id = str(rpc_id)
        self._pending[request_id] = _Pending(rpc_id, method, params, allow_key)
        self._emit(
            ApprovalRequested(
                request_id,
                kind,
                title,
                detail,
                params,
                reason,
                # An MCP question with no tool name has the same key for each tool of its server.
                session_narrow=not widens and (method != "mcpServer/elicitation/request" or all(mcp)),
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

    async def _ensure_thread(self, config: SessionConfig, review: bool = False) -> None:
        """Start the process and open, resume or fork the thread, then roll it back.

        A fork copies ``resume_id`` without its turns (T3 ``forkThread``), so
        the old thread stays as it is; the rollback then runs on the fork.

        Args:
            config: The session config.
            review: Whether the turn is a ``/review``.
        """
        self._mode = config.mode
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
        await self._start(config.cwd, env, config.launcher)
        params: dict[str, Any] = {
            "cwd": str(config.cwd),
            "model": config.model,
            "config": thread_config(config),
            **({"developerInstructions": config.system_prompt} if config.system_prompt else {}),
        }
        if not config.resume_id:
            # Unlike `turn/start`, `review/start` takes no permissions, so the thread must have the chat's.
            load = load_permissions(config.mode) if review else {}
            # An ephemeral thread leaves no session file, so a run adds nothing to the user's Codex history.
            ephemeral = {"ephemeral": True} if config.launcher else {}
            result = await self._request("thread/start", {**params, **load, "threadSource": "user", **ephemeral})
            self._thread_id = str(result["thread"]["id"])
            self._note_instructions(result, env, config)
            return
        try:
            if config.fork:
                source = {"threadId": config.resume_id, "excludeTurns": True}
                result = await self._request("thread/fork", {**source, **params, **load_permissions(config.mode)})
            else:
                result = await self._request(
                    "thread/resume", {"threadId": config.resume_id, **params, **load_permissions(config.mode)}
                )
            self._thread_id = str(result["thread"]["id"])
            self._note_instructions(result, env, config)
            if config.rollback_turns > 0:
                await self._revert(config.rollback_turns)
        except CodexRpcError as exc:
            raise CodexResumeError(str(exc)) from exc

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
        effort = config.options.effort if config.options.effort in _EFFORTS else None
        tier = "fast" if config.options.fast_mode else None
        return {
            "threadId": self._thread_id,
            "input": items,
            "cwd": str(config.cwd),
            "model": config.model,
            # T3: some providers reject `detailed`; `auto` is safe everywhere.
            "summary": "auto",
            **turn_permissions(config.mode),
            **({"effort": effort} if effort else {}),
            **({"serviceTier": tier} if tier else {}),
            # T3: Codex supplies its own mode instructions; send both modes to clear Plan on exit.
            "collaborationMode": {
                "mode": config.interaction_mode,
                "settings": {"model": config.model, **({"reasoning_effort": effort} if effort else {})},
            },
        }

    async def _start_turn(self, config: SessionConfig, items: list[dict[str, Any]]) -> None:
        """Start a turn and remember its id.

        Args:
            config: The session config.
            items: The user input.
        """
        result = await self._request("turn/start", self._turn_params(config, items))
        self._turn_id = str(result["turn"]["id"])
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

    async def _skill_input(
        self, config: SessionConfig, prompt: str
    ) -> tuple[CommandsListed, list[dict[str, Any]] | None]:
        """Turn a typed command that is no built-in into the input for its skill.

        Args:
            config: The session config.
            prompt: The message, which starts with a slash.

        Returns:
            The command list, and the turn's input: the plain text for a file path, or ``None`` when Codex has no
            such skill.
        """
        skills = _skill_rows(await self._request("skills/list", {"cwds": [str(config.cwd)]}))
        rows = command_rows(skills)
        text, known = resolve_command(clean(rows), prompt)
        if known == "unknown":
            return CommandsListed(rows), None
        if known == "text":
            return CommandsListed(rows), turn_input(prompt, config.attachments)
        # Codex reads a skill from its `$name`; the extra item names the file, so it does not search for it.
        text = f"${text.removeprefix('/').removeprefix('$')}"
        name = text.split(maxsplit=1)[0][1:]
        path = next((skill.get("path") for skill in skills if skill["name"] == name), None)
        item = [{"type": "skill", "name": name, "path": path}] if path else []
        return CommandsListed(rows), [*turn_input(text, config.attachments), *item]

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
            if self._interrupting:
                # A Stop during the setup sends no prompt, so no tool runs after it.
                yield TurnCompleted(self._thread_id or config.resume_id, "interrupted")
                return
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
                result = await self._request("thread/goal/set", {"threadId": self._thread_id, "status": "active"})
                for event in goal_events + self._goal_change(_goal_of((result or {}).get("goal"))):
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
                if items is None:
                    yield TurnCompleted(self._thread_id, "error", unknown_command=command_word(prompt.strip()))
                    return
                await self._start_turn(config, items + note)
            else:
                await self._start_turn(config, turn_input(prompt, config.attachments) + note)
        except (CodexRpcError, OSError, KeyError, TypeError) as exc:
            failed = isinstance(exc, CodexResumeError)
            resume_id = None if failed else self._thread_id or config.resume_id
            yield TurnCompleted(resume_id, "error", self._failure(str(exc)), resume_failed=failed)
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
            if isinstance(event, UsageUpdated):
                event = await self._split(event)
            yield event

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
        if decision is ApprovalDecision.ACCEPT_FOR_SESSION and pending.allow_key is not None:
            self._allowed.add(pending.allow_key)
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
        params = {
            "threadId": self._thread_id,
            "expectedTurnId": self._turn_id,
            "clientUserMessageId": str(uuid.uuid4()),
            "input": turn_input(text),
        }
        try:
            await self._request("turn/steer", params)
        except CodexRpcError:
            return False
        return True

    async def _send_interrupt(self, turn_id: str) -> None:
        """Ask Codex to stop a turn.

        Args:
            turn_id: The turn.
        """
        with contextlib.suppress(CodexRpcError):
            await self._request("turn/interrupt", {"threadId": self._thread_id, "turnId": turn_id})

    async def interrupt(self) -> None:
        """Stop the current turn with ``turn/interrupt``."""
        self._interrupting = True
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
            return clean(command_rows(_skill_rows(await self._request("skills/list", {"cwds": [str(folder)]}))))
        finally:
            await self.close()

    async def list_hooks(self, folder: Path, env: Mapping[str, str]) -> list[CliHook]:
        """Read the hooks of a folder with ``hooks/list``, which starts none of them.

        Args:
            folder: The project's folder. It goes as data only: the process runs in an empty folder, because a
                CLI can run what its own folder holds.
            env: The account's folder variable.

        Returns:
            The hooks.
        """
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
                            )
                            for row in result.get("data") or []
                        )
                        cursor = result.get("nextCursor")
                        if not cursor:
                            break
                    # An older codex answers with an error, which must not lose the models.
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

    async def list_hooks(self, folder: Path, env: Mapping[str, str]) -> list[CliHook]:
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
