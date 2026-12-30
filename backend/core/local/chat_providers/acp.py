"""Run a Mac app chat on an Agent Client Protocol (ACP) CLI, as T3 Code does.

Ported from T3 Code: ``packages/provider-acp/src/server/AcpSessionRuntime.ts``
(initialize, session open and resume, model and mode selection, cancel),
``clientPolicy.ts`` (``acpPermissionDisposition``, ``acpChangedPathsOfToolCall``,
``acpMutationStaysInWorkspace``), ``adapter.ts`` (``selectPermissionOptionId``,
``selectAutoApprovedPermissionOption``, ``acpMcpContext``), ``runtimeModel.ts``
(``parsePermissionRequest``, ``findModelConfigOption``) and
``apps/server/src/mcp/AcpMcpStdioBridge.ts`` (the stdio MCP bridge).

ACP is JSON-RPC 2.0, one JSON object per line on stdio. The CLI keeps its
native tools and asks before it acts with ``session/request_permission``; the
chat mode answers some requests at once, as T3's runtime policy does, and the
user answers the rest. Skynet's MCP server joins through ``session/new``: as an
HTTP entry when the flavor takes HTTP MCP, else as a stdio bridge that this
module runs (``python -m core.local.chat_providers.acp mcp-bridge``).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import itertools
import json
import os
import re
import sys
import tempfile
import threading
import uuid
from collections import OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import httpx

from core.async_tasks import log_failure
from core.local import cli_settings, tool_images
from core.local.chat_providers.base import (
    COMMAND_LIST_MISSING,
    COMMAND_NOTE_REFUSED,
    LIST_READY_SECONDS,
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    InteractionMode,
    McpEndpoint,
    ModelOption,
    ModelOptionChoice,
    Notice,
    PlanStep,
    PlanUpdated,
    ProposedPlan,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    SessionTitled,
    SignedOutModels,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    max_selections,
)
from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_commands import CliCommand, LiveCommands, acp_command_rows
from core.local.cli_probe import cli_env
from core.platform_compat import kill_tree, new_group_kwargs

Disposition = Literal["allow", "ask", "deny"]

# T3's ACP_PROTOCOL_VERSION; agents answer with the version they speak.
_PROTOCOL_VERSION = 2
_CLIENT_INFO = {"name": "skynet", "title": "Skynet", "version": "1"}
_REQUEST_TIMEOUT_SECONDS = 60.0
# T3's cancelBehavior "wait-for-prompt" bound: some agents never answer the cancelled prompt.
_CANCEL_GRACE_SECONDS = 10.0
_LATE_MODEL_OPTION_SECONDS = 5.0
# Together these stay below the registry's limit for the whole list, which drops every model.
_EFFORT_PROBE_SECONDS = 8.0
_MODEL_RESTORE_SECONDS = 3.0
# An agent sends its command list some time after it opened the session.
_COMMANDS_SECONDS = 3.0
_STOP_GRACE_SECONDS = 3.0
# The error code of the ACP specification for "sign in first".
AUTH_REQUIRED = -32000
_STDOUT_LIMIT = 16 * 1024 * 1024
_STDERR_TAIL = 4000
_METHOD_NOT_FOUND = -32601
# T3's bound on a listed session id.
_MAX_SESSION_ID = 1024
# T3's MAX_ACP_CHANGED_PATHS.
_MAX_CHANGED_PATHS = 256
_RAW_INPUT_PATH_KEYS = ("path", "filePath", "file_path")
_READ_KINDS = {"read", "search", "think"}
_MUTATION_KINDS = {"edit", "delete", "move"}
_DIFF_OPERATIONS: dict[str, Literal["add", "delete", "move", "copy"]] = {
    "add": "add",
    "delete": "delete",
    "move": "move",
    "copy": "copy",
}
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_MCP_TITLE = re.compile(r"^(?:Run mcp_|MCP Tool )")
_BRIDGE_URL_ENV = "SKYNET_ACP_MCP_URL"
_BRIDGE_AUTH_ENV = "SKYNET_ACP_MCP_AUTHORIZATION"
_BACKEND_ROOT = Path(__file__).resolve().parents[3]
_EOF = object()
_TOOL_KINDS: dict[str, ToolKind] = {
    "execute": "command",
    "edit": "file_change",
    "delete": "file_change",
    "move": "file_change",
    "read": "file_read",
    "search": "web_search",
    "fetch": "web_search",
}
_FINISHED_STATUSES = ("completed", "failed", "cancelled")
# T3's tool output bound; the end of a long output matters most.
_TOOL_OUTPUT_LIMIT = 8000
_TRUNCATED_PREFIX = "[Earlier output truncated]\n\n"
_NOTICE_TITLE_LIMIT = 1024
_NOTICE_DESCRIPTION_LIMIT = 4096
_NOTICE_LEVELS: dict[str, Literal["info", "warning", "error"]] = {
    "warning": "warning",
    "warn": "warning",
    "error": "error",
}
_IMAGE_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_PLAN_MODE_NAMES = ("plan", "architect")
_PLAN_OPTION_CATEGORIES = ("mode", "collaboration_mode")
_ELICITATION_METHODS = ("session/elicitation", "_session/elicitation", "elicitation/create")
# Droid, OMP, OpenCode and Antigravity pair a choice question with a free-text field.
_COMPANION_SUFFIXES = ("__other", "_other", "_custom")
# T3 orchestrationInstructions.ts, with Skynet named in place of T3 Code.
_PLAN_INSTRUCTIONS = (
    "## Skynet interaction mode: Plan\n\n"
    "Investigate with read-only actions and do not edit files or otherwise execute the implementation. "
    "Resolve discoverable facts before asking questions. When the requirements are decision complete, "
    "return a concrete implementation plan and do not start implementing it. Treat this mode as active "
    "until Skynet supplies a different interaction-mode instruction."
)
_DEFAULT_INSTRUCTIONS = (
    "## Skynet interaction mode: Default\n\n"
    "Prefer making reasonable assumptions and carrying out the user's request. Ask a concise question "
    "only when a missing user decision would materially change the result. Treat this mode as active "
    "until Skynet supplies a different interaction-mode instruction."
)
_INSTRUCTIONS_TAG = "<skynet_instructions>"
_INVALID = object()


@dataclass
class _SessionMemory:
    """What one agent session holds. Each turn can be a new process, so the provider object cannot keep it.

    Attributes:
        note: Skynet's instructions that the session got, or ``""`` when it must get them.
        mode: The mode text that is active in the session, or ``None`` when that is not known.
        build_mode: The session mode that plan mode replaced.
        build_options: The option ids and values that plan mode replaced.
        commands_approved: Whether the user allowed every shell command that the agent runs through Skynet.
    """

    note: str = ""
    mode: InteractionMode | None = None
    build_mode: str | None = None
    build_options: tuple[tuple[str, str], ...] = ()
    commands_approved: bool = False


@dataclass(frozen=True)
class AcpSession:
    """One row of an agent's ``session/list``.

    Attributes:
        session_id: The agent's id.
        title: The agent's title, or ``""``.
        updated_at: The ISO time of the last change, or ``None``.
    """

    session_id: str
    title: str
    updated_at: str | None


_MEMORY_LIMIT = 512
_MEMORIES: OrderedDict[tuple[str, str], _SessionMemory] = OrderedDict()


class AcpError(RuntimeError):
    """An ACP request failed or the agent stopped."""

    def __init__(self, message: str, method: str | None = None, code: Any = None, data: Any = None) -> None:
        """Keep the JSON-RPC error fields that flavor quirks read.

        Args:
            message: The error message.
            method: The request method, when an error answer ended it.
            code: The JSON-RPC error code.
            data: The JSON-RPC error data.
        """
        super().__init__(message)
        self.method = method
        self.code = code
        self.data = data
        # Only a flavor whose agent has a code of its own for "nobody is signed in" sets this.
        self.signed_out = False


class AcpResumeError(AcpError):
    """The agent could not load or resume ``SessionConfig.resume_id``."""


def merge_changed_paths(left: list[str] | None, right: list[str] | None) -> list[str] | None:
    """Join two changed-path lists; ``None`` (unknown) wins (T3 ``mergeAcpChangedPaths``).

    Args:
        left: The tracked paths.
        right: The new paths.

    Returns:
        The union, or ``None`` when either side is unknown or the union is too long.
    """
    if left is None or right is None:
        return None
    merged = list(dict.fromkeys([*left, *right]))
    return merged if len(merged) <= _MAX_CHANGED_PATHS else None


def with_tracked_changed_paths(params: dict[str, Any], seen: list[str] | None) -> dict[str, Any]:
    """Add a tracked call's changed paths to a permission request's locations (T3 ``withTrackedChangedPaths``).

    Args:
        params: The ``session/request_permission`` params.
        seen: The tracked call's changed paths, or ``None`` when they are unknown.

    Returns:
        The params that policy reads.
    """
    if seen == []:
        return params
    tool_call = _record(params.get("toolCall"))
    own = tool_call.get("locations")
    if seen is None or (own is not None and not isinstance(own, list)):
        # T3 UNREADABLE_LOCATION: no path can be read from it, so the paths are unknown.
        locations: list[Any] = [{"path": ""}]
    else:
        locations = [*(own or []), *({"path": path} for path in seen)]
    return {**params, "toolCall": {**tool_call, "locations": locations}}


def _record(value: Any) -> dict[str, Any]:
    """Return ``value`` when it is a JSON object, else an empty dict.

    Args:
        value: Any JSON value.

    Returns:
        The object or ``{}``.
    """
    return value if isinstance(value, dict) else {}


def _checkable_path(value: Any) -> str | None:
    """Return a path the policy can resolve as the agent will (T3 ``acpCheckablePath``).

    Args:
        value: A path the agent sent.

    Returns:
        The path, or ``None`` when it names no file this client can check.
    """
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        return None
    if Path(value).is_absolute():
        return value
    if value.startswith("~") or _URL_SCHEME.match(value) or (os.sep == "/" and "\\" in value):
        return None
    return value


def changed_paths(tool_call: dict[str, Any]) -> list[str] | None:
    """List every path a tool call changes (T3 ``acpChangedPathsOfToolCall``).

    Args:
        tool_call: The ACP tool call.

    Returns:
        The paths, or ``None`` when any part of the change cannot be read.
    """
    paths: list[str] = []
    complete = True

    def require(value: Any) -> None:
        """Add one location's path, or mark the list as incomplete when the path cannot be checked.

        Args:
            value: A location or a content item's path field.
        """
        nonlocal complete
        path = _checkable_path(value)
        if path is None:
            complete = False
        elif path not in paths:
            paths.append(path)

    locations, content = tool_call.get("locations"), tool_call.get("content")
    if isinstance(locations, list):
        for location in locations:
            require(_record(location).get("path"))
    elif locations is not None:
        complete = False
    if isinstance(content, list):
        for value in content:
            entry = _record(value)
            if entry.get("type") in ("content", "terminal"):
                continue
            if entry.get("type") != "diff":
                complete = False
                continue
            changes = entry.get("changes")
            if changes is None:
                require(entry.get("path"))
                continue
            if not isinstance(changes, list):
                complete = False
                continue
            if entry.get("path") is not None:
                require(entry["path"])
            for change in map(_record, changes):
                operation = change.get("operation")
                if operation == "move":
                    require(change.get("oldPath"))
                    require(change.get("path"))
                elif operation in ("add", "delete", "modify", "copy"):
                    require(change.get("path"))
                else:
                    # An operation this client does not know may write where its fields do not show.
                    complete = False
    elif content is not None:
        complete = False
    raw_input = _record(tool_call.get("rawInput"))
    for key in _RAW_INPUT_PATH_KEYS:
        if raw_input.get(key) is not None:
            require(raw_input[key])
    return paths if complete and len(paths) <= _MAX_CHANGED_PATHS else None


def _canonical(path: str) -> str | None:
    """Resolve symlinks of the deepest existing ancestor (T3 ``acpCanonicalPathForContainment``).

    Args:
        path: An absolute path.

    Returns:
        The canonical path, or ``None`` when an entry exists but cannot be resolved.
    """
    candidate, missing = Path(path), []
    while True:
        if os.path.lexists(candidate):
            try:
                return str(candidate.resolve(strict=True).joinpath(*missing))
            except OSError:
                return None
        if candidate.parent == candidate:
            return None
        missing.insert(0, candidate.name)
        candidate = candidate.parent


def _within(path: str, root: str) -> bool:
    """Return whether ``path`` is ``root`` or below it.

    Args:
        path: A canonical path.
        root: A canonical folder.

    Returns:
        Whether the path is inside the folder.
    """
    relative = os.path.relpath(path, root)
    return relative == "." or (relative != ".." and not relative.startswith(f"..{os.sep}"))


def stays_in_workspace(cwd: Path, paths: list[str] | None) -> bool:
    """Return whether every changed path is inside the chat folder (T3 ``acpMutationStaysInWorkspace``).

    Args:
        cwd: The chat folder.
        paths: The changed paths, or ``None`` when unknown.

    Returns:
        ``True`` only when at least one path is named and all are inside.
    """
    root = _canonical(str(cwd.resolve()))
    if not paths or root is None:
        return False
    for path in paths:
        canonical = _canonical(str(cwd / path))
        if canonical is None or not _within(canonical, root):
            return False
    return True


def acp_disposition(mode: ChatMode, cwd: Path, params: dict[str, Any]) -> Disposition:
    """Decide a permission request from the chat mode (T3 ``acpPermissionDisposition``).

    Args:
        mode: The chat mode.
        cwd: The chat folder.
        params: The ``session/request_permission`` params.

    Returns:
        ``allow``, ``ask`` or ``deny``.
    """
    tool_call = _record(params.get("toolCall"))
    kind = request_kind(params)
    if kind in _READ_KINDS:
        return "allow"
    # T3 allows all in auto. Here no plain ACP agent has a review of its own, so the user decides.
    if mode in (ChatMode.SUPERVISED, ChatMode.AUTO):
        return "ask"
    if mode is ChatMode.AUTO_ACCEPT_EDITS:
        mutation = kind in _MUTATION_KINDS and stays_in_workspace(cwd, changed_paths(tool_call))
        return "allow" if mutation else "ask"
    return "allow"


def request_kind(params: dict[str, Any]) -> str:
    """Return the ACP tool kind of a permission request.

    Args:
        params: The ``session/request_permission`` params.

    Returns:
        ``execute`` for a command subject, else the tool call's kind or ``other``.
    """
    if _record(params.get("subject")).get("type") == "command":
        return "execute"
    return str(_record(params.get("toolCall")).get("kind") or "other")


def _option_id(options: list[Any], kind: str) -> str | None:
    """Return the id of the first permission option of a kind.

    Args:
        options: The request's options.
        kind: ``allow_once``, ``allow_always``, ``reject_once`` or ``reject_always``.

    Returns:
        The option id, or ``None``.
    """
    for option in map(_record, options):
        if option.get("kind") == kind and str(option.get("optionId") or "").strip():
            return str(option["optionId"])
    return None


def select_option(options: list[Any], decision: ApprovalDecision) -> str | None:
    """Pick the option for a decision (T3 ``selectPermissionOptionId``).

    Args:
        options: The request's options.
        decision: The answer, not ``CANCEL``.

    Returns:
        The option id, or ``None`` when the agent offers none.
    """
    if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
        # T3: agents may offer only allow_once, and "cancelled" would stop the turn the user approved.
        return _option_id(options, "allow_always") or _option_id(options, "allow_once")
    return _option_id(options, "allow_once" if decision is ApprovalDecision.ACCEPT else "reject_once")


def _same_folder(path: str, folder: Path) -> bool:
    """Compare two folder paths after their links.

    Args:
        path: The path that the agent gave.
        folder: The project folder.

    Returns:
        Whether both name one folder.
    """
    return Path(path).resolve() == folder.resolve()


def _outcome(option_id: str | None) -> dict[str, Any]:
    """Build a ``session/request_permission`` result.

    Args:
        option_id: The chosen option, or ``None`` to cancel.

    Returns:
        The result.
    """
    if option_id is None:
        return {"outcome": {"outcome": "cancelled"}}
    return {"outcome": {"outcome": "selected", "optionId": option_id}}


def _approval_kind(kind: str, title: str) -> ApprovalKind:
    """Map an ACP tool kind to the chat's approval kind.

    Args:
        kind: The ACP tool kind.
        title: The tool call title.

    Returns:
        The approval kind.
    """
    if kind == "execute":
        return "command"
    if kind in _MUTATION_KINDS:
        return "file_change"
    if kind in _READ_KINDS:
        return "file_read"
    return "mcp_tool" if _MCP_TITLE.match(title) else "other"


def _approval_detail(params: dict[str, Any], kind: str) -> str:
    """Build the text the user approves (T3 ``parsePermissionRequest``).

    Args:
        params: The ``session/request_permission`` params.
        kind: The ACP tool kind.

    Returns:
        The command, the changed paths, the read paths or the title.
    """
    tool_call = _record(params.get("toolCall"))
    subject_command = _record(params.get("subject")).get("command")
    if isinstance(subject_command, str) and subject_command.strip():
        return subject_command
    command = _record(tool_call.get("rawInput")).get("command")
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    if kind == "execute" and isinstance(command, str) and command.strip():
        return command
    paths = changed_paths(tool_call) or []
    if kind in _MUTATION_KINDS and paths:
        return "\n".join(paths)
    if kind == "read" and paths:
        return "\n".join(f"Read {path}" for path in paths)
    return str(tool_call.get("title") or params.get("title") or f"Session {params.get('sessionId')}")


def _tool_output(tool_call: dict[str, Any]) -> str:
    """Return a finished tool call's output text.

    Args:
        tool_call: The tracked tool call.

    Returns:
        The content text and diff paths, else the raw output as JSON. Images go with the event, so a call
        that has only images has no text.
    """
    parts: list[str] = []
    for entry in map(_record, tool_call.get("content") or []):
        inner = _record(entry.get("content"))
        if entry.get("type") == "content" and inner.get("type") == "text":
            parts.append(str(inner.get("text") or ""))
        elif entry.get("type") == "diff":
            parts.append(f"Edited {entry.get('path')}")
    if parts or tool_images.part_images(tool_call.get("content")):
        return "\n".join(parts)
    raw = tool_call.get("rawOutput")
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else json.dumps(raw)


def clip_output(text: str) -> str:
    """Keep the end of a long tool output (T3's tool output bound).

    Args:
        text: The output.

    Returns:
        The output, or its last part after a truncation marker.
    """
    if len(text) <= _TOOL_OUTPUT_LIMIT:
        return text
    return _TRUNCATED_PREFIX + text[-_TOOL_OUTPUT_LIMIT:]


def tool_kind(kind: Any, title: str) -> ToolKind:
    """Map an ACP tool kind to T3's canonical item type.

    Args:
        kind: The ACP tool kind.
        title: The tool call title.

    Returns:
        The item type.
    """
    mapped = _TOOL_KINDS.get(str(kind or ""))
    if mapped is not None:
        return mapped
    return "mcp_tool" if _MCP_TITLE.match(title) else "other"


def _mcp_identity(tool_call: dict[str, Any]) -> tuple[str, str] | None:
    """Return the MCP server and tool that a tool call's ``_meta`` names (T3 ``acpMcpIdentity``).

    Args:
        tool_call: The tracked tool call.

    Returns:
        The server and the tool, without the server's ``mcp__``/``mcp::`` prefix; else ``None``.
    """
    meta = _record(tool_call.get("_meta"))
    server = meta["serverId"].strip() if isinstance(meta.get("serverId"), str) else ""
    name = meta["toolName"].strip() if isinstance(meta.get("toolName"), str) else ""
    if not server or not name:
        return None
    for prefix in (f"mcp__{server}__", f"mcp::{server}::"):
        name = name.removeprefix(prefix)
    return (server, name) if name else None


def _content_text(tool_call: dict[str, Any]) -> str:
    """Return the text content of a tool call, which grows while the tool runs.

    Args:
        tool_call: The tracked tool call.

    Returns:
        The text blocks, one per line.
    """
    parts = []
    for entry in map(_record, tool_call.get("content") or []):
        inner = _record(entry.get("content"))
        if entry.get("type") == "content" and inner.get("type") == "text":
            parts.append(str(inner.get("text") or ""))
    return "\n".join(parts)


def _patch_text(entry: dict[str, Any]) -> str:
    """Return the patch of an ACP v2 ``diff`` block (T3 ``acpToolCallDiffPatch``).

    Args:
        entry: The ``diff`` block with ``changes`` and ``patch``.

    Returns:
        The patch; a bare git hunk gets its file headers. ``""`` when there is none.
    """
    patch = _record(entry.get("patch"))
    text = patch.get("text")
    if not isinstance(text, str):
        return ""
    changes = entry.get("changes")
    change = _record(changes[0]) if isinstance(changes, list) and len(changes) == 1 else {}
    if (
        patch.get("format") != "git_patch"
        or not text.lstrip().startswith("@@ ")
        or not isinstance(change.get("path"), str)
    ):
        return text
    old_name = json.dumps(f"a/{change['oldPath'] if isinstance(change.get('oldPath'), str) else change['path']}")
    new_name = json.dumps(f"b/{change['path']}")
    before = "/dev/null" if change.get("operation") == "add" else old_name
    after = "/dev/null" if change.get("operation") == "delete" else new_name
    return f"diff --git {old_name} {new_name}\n--- {before}\n+++ {after}\n{text.lstrip()}"


def structured_changes(entry: dict[str, Any], entries: list[dict[str, Any]]) -> list[FileChange] | None:
    """Read an ACP v2 ``diff`` block's ``changes`` (T3 ``structuredFileChanges``).

    Args:
        entry: One content block of the tool call.
        entries: All content blocks of the tool call.

    Returns:
        ``None`` when the block is not a v2 diff; else one change per entry with an operation and
        a path. Only a single change carries the patch.
    """
    if entry.get("type") != "diff" or not isinstance(entry.get("changes"), list):
        return None
    found = []
    for change in map(_record, entry["changes"]):
        operation = str(change.get("operation") or "").strip()
        path = str(change.get("path") or "").strip()
        if operation and path:
            # T3 keeps the operation and the source path; an operation outside the contract shows as a change.
            kind = _DIFF_OPERATIONS.get(operation, "modify")
            old_path = change.get("oldPath")
            found.append(FileChange(path, kind, old_path=old_path.strip() if isinstance(old_path, str) else ""))
    # T3 previews no patch of a tool call that has an omitted (too large) or snippet (line unknown) diff.
    preview = not any(_record(other.get("patch")).get("format") in ("omitted", "snippet") for other in entries)
    if preview and len(found) == 1:
        found[0] = replace(found[0], diff=_patch_text(entry))
    return found


def tool_changes(tool_call: dict[str, Any]) -> tuple[FileChange, ...]:
    """Read the file changes of a tool call's diff content.

    Args:
        tool_call: The tracked tool call.

    Returns:
        One change per v1 diff (``add`` when it has no old text, else ``modify``), and one per
        v2 ``changes`` entry.
    """
    entries = [_record(entry) for entry in tool_call.get("content") or []]
    changes = []
    for entry in entries:
        found = structured_changes(entry, entries)
        if found is not None:
            changes.extend(found)
            continue
        path = entry.get("path")
        if entry.get("type") != "diff" or not isinstance(path, str) or not path:
            continue
        old, new = entry.get("oldText"), str(entry.get("newText") or "")
        diff = difflib.unified_diff(
            str(old or "").splitlines(keepends=True),
            new.splitlines(keepends=True),
            "/dev/null" if old is None else f"a/{path}",
            f"b/{path}",
        )
        changes.append(FileChange(path, "add" if old is None else "modify", "".join(diff)))
    return tuple(changes)


def _exit_code(tool_call: dict[str, Any]) -> int | None:
    """Return a command's exit code from its raw output.

    Args:
        tool_call: The tracked tool call.

    Returns:
        The exit code, or ``None``.
    """
    raw = _record(tool_call.get("rawOutput"))
    for key in ("exitCode", "exit_code"):
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def plan_status(value: Any) -> Literal["pending", "in_progress", "completed"]:
    """Map an ACP plan entry status (T3 ``normalizePlanStepStatus``).

    Args:
        value: The status.

    Returns:
        The step status; an unknown status is ``pending``.
    """
    if value == "completed":
        return "completed"
    return "in_progress" if value in ("in_progress", "inProgress") else "pending"


def plan_steps(entries: Any) -> tuple[PlanStep, ...]:
    """Turn ACP plan entries into plan steps (T3 runtimeModel ``plan``).

    Args:
        entries: The plan entries.

    Returns:
        The steps; an entry with no text becomes ``Step N``.
    """
    steps = []
    for index, entry in enumerate(entries if isinstance(entries, list) else []):
        content = _record(entry).get("content")
        if isinstance(content, str):
            steps.append(PlanStep(content.strip() or f"Step {index + 1}", plan_status(_record(entry).get("status"))))
    return tuple(steps)


def notice_event(update: dict[str, Any]) -> Notice | None:
    """Turn an ACP ``notice`` update into a notice (T3 runtimeModel ``notice``).

    Args:
        update: The update.

    Returns:
        The notice, or ``None`` when it has no title.
    """
    title = str(update.get("title") or "").strip()[:_NOTICE_TITLE_LIMIT]
    if not title:
        return None
    description = str(update.get("description") or "").strip()[:_NOTICE_DESCRIPTION_LIMIT]
    level = _NOTICE_LEVELS.get(str(update.get("severity") or "").strip().lower(), "info")
    return Notice(level, f"{title}\n{description}" if description else title)


def usage_event(update: dict[str, Any]) -> UsageUpdated | None:
    """Turn an ACP ``usage_update`` into a usage event (T3 runtimeModel ``usage_update``).

    Args:
        update: The update.

    Returns:
        The usage, or ``None`` when it has no token count.
    """
    used, size = update.get("used"), update.get("size")
    if not isinstance(used, int) or isinstance(used, bool):
        return None
    cost = _record(update.get("cost"))
    amount = cost.get("amount")
    usd = str(cost.get("currency") or "").strip().upper() == "USD" and isinstance(amount, int | float)
    return UsageUpdated(
        used,
        size if isinstance(size, int) and size > 0 else None,
        cost_usd=float(amount) if usd and isinstance(amount, int | float) else None,
    )


def prompt_usage(result: dict[str, Any], add_cached_read: bool = False) -> UsageUpdated | None:
    """Read the per-turn usage of a ``session/prompt`` result (T3 ``reportsPerTurnPromptUsage``).

    Args:
        result: The prompt result.
        add_cached_read: Whether the agent reports cached reads apart from the input tokens.

    Returns:
        The usage, or ``None`` when the result has none.
    """
    usage = _record(result.get("usage"))

    def count(key: str) -> int:
        """Read one token count.

        Args:
            key: The usage field.

        Returns:
            The count, or 0.
        """
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    cached_read, output = count("cachedReadTokens"), count("outputTokens")
    input_tokens = count("inputTokens") + (cached_read if add_cached_read else 0)
    if not input_tokens + output:
        return None
    return UsageUpdated(
        input_tokens + output,
        input_tokens=input_tokens,
        cached_input_tokens=min(cached_read, input_tokens),
        output_tokens=output,
        reasoning_tokens=min(count("thoughtTokens"), output),
        turn_total=True,
    )


def add_usage(total: UsageUpdated | None, usage: UsageUpdated) -> UsageUpdated:
    """Add one prompt's usage to the turn's total: each steer is a prompt with a usage of its own.

    Args:
        total: The usage of the turn's earlier prompts, or ``None``.
        usage: The usage of the prompt that ended.

    Returns:
        The turn's total.
    """
    if total is None:
        return usage
    return replace(
        usage,
        used_tokens=total.used_tokens + usage.used_tokens,
        input_tokens=(total.input_tokens or 0) + (usage.input_tokens or 0),
        cached_input_tokens=(total.cached_input_tokens or 0) + (usage.cached_input_tokens or 0),
        output_tokens=(total.output_tokens or 0) + (usage.output_tokens or 0),
        reasoning_tokens=(total.reasoning_tokens or 0) + (usage.reasoning_tokens or 0),
    )


def is_plan_mode_id(value: str) -> bool:
    """Tell whether a mode id names a plan mode (T3 ``isAcpPlanModeId``).

    Args:
        value: A mode id or option value.

    Returns:
        Whether the part after the last ``#`` is ``plan`` or ``architect``.
    """
    return value.rsplit("#", 1)[-1] in _PLAN_MODE_NAMES


def attachment_text(text: str, attachments: tuple[Attachment, ...]) -> dict[str, Any]:
    """Build the prompt's text block, which names each attachment's path so the agent can read it.

    Args:
        text: The user's message.
        attachments: The turn's files.

    Returns:
        The text block.
    """
    if not attachments:
        return {"type": "text", "text": text}
    lines = [
        f"Attached {'image' if item.mime_type.startswith('image/') else 'file'} "
        f"{json.dumps(item.name)}: {json.dumps(str(item.path))}"
        for item in attachments
    ]
    return {"type": "text", "text": "\n\n".join([text, "\n".join(lines)])}


@dataclass(frozen=True)
class InputForm:
    """Questions the user answers, and how to turn the answers into the agent's result."""

    questions: tuple[InputQuestion, ...]
    respond: Callable[[dict[str, list[str]]], dict[str, Any]]


@dataclass(frozen=True)
class _FormField:
    """One field of an elicitation form (T3 elicitationForm.ts ``parseField``)."""

    id: str
    kind: Literal["text", "choice", "multi", "boolean", "number", "integer"]
    question: InputQuestion
    values: dict[str, Any]
    required: bool
    min_length: int = 0
    min_items: int = 0
    max_items: int | None = None
    companion: str | None = None


def _unique_labels(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Map labels to values, numbering repeated labels (T3 ``distinctLabels``).

    Args:
        pairs: The ``(label, value)`` pairs.

    Returns:
        The label to value map.
    """
    labels: dict[str, Any] = {}
    for label, value in pairs:
        unique, count = label, 2
        while unique in labels:
            unique, count = f"{label} ({count})", count + 1
        labels[unique] = value
    return labels


def _titled_options(options: Any) -> list[tuple[str, Any]]:
    """Read ``oneOf`` or ``anyOf`` ``const`` options (T3 ``titledOption``).

    Args:
        options: The schema options.

    Returns:
        The ``(label, value)`` pairs; empty when any option has no ``const``.
    """
    pairs = []
    for option in options if isinstance(options, list) else []:
        option = _record(option)
        if "const" not in option:
            return []
        const = option["const"]
        fallback = const.strip() if isinstance(const, str) else json.dumps(const)
        pairs.append((str(option.get("title") or "").strip() or fallback or json.dumps(const), const))
    return pairs


def _is_choice_schema(schema: dict[str, Any]) -> bool:
    """Tell whether a field schema asks for a choice.

    Args:
        schema: The field schema.

    Returns:
        Whether it has options.
    """
    return schema.get("type") == "array" or any(key in schema for key in ("oneOf", "anyOf", "enum"))


def _form_field(key: str, schema: dict[str, Any], message: str, required: bool) -> _FormField | None:
    """Parse one elicitation field (T3 ``parseField``).

    Args:
        key: The field id.
        schema: The field schema.
        message: The elicitation message.
        required: Whether the form requires the field.

    Returns:
        The field, or ``None`` when its type is not supported.
    """
    header = str(schema.get("title") or "").strip()
    question = str(schema.get("description") or "").strip() or message or header
    field_type, values = schema.get("type"), {}
    kind: Literal["text", "choice", "multi", "boolean", "number", "integer"]
    if field_type == "string" and ("oneOf" in schema or "anyOf" in schema):
        values, kind = _unique_labels(_titled_options(schema.get("oneOf") or schema.get("anyOf"))), "choice"
    elif field_type == "string" and isinstance(schema.get("enum"), list):
        names = schema.get("enumNames")
        names = names if isinstance(names, list) and len(names) == len(schema["enum"]) else schema["enum"]
        values, kind = _unique_labels([(str(n), v) for n, v in zip(names, schema["enum"], strict=True)]), "choice"
    elif field_type == "string":
        kind = "text"
    elif field_type == "array":
        items = _record(schema.get("items"))
        if isinstance(items.get("enum"), list):
            values = _unique_labels([(str(value), value) for value in items["enum"]])
        else:
            values = _unique_labels(_titled_options(items.get("anyOf") or items.get("oneOf")))
        kind = "multi"
    elif field_type == "boolean":
        values, kind = {"Yes": True, "No": False}, "boolean"
    elif field_type in ("number", "integer"):
        kind = field_type
    else:
        return None
    if kind in ("choice", "multi") and not values:
        return None
    max_items = schema.get("maxItems")
    max_items = max_items if isinstance(max_items, int) else None
    return _FormField(
        key,
        kind,
        InputQuestion(
            key,
            question,
            header,
            tuple(InputOption(label) for label in values),
            kind == "multi",
            max_selections=max_selections(max_items, len(values)) if kind == "multi" else None,
        ),
        values,
        required,
        int(schema.get("minLength") or 0),
        int(schema.get("minItems") or 0),
        max_items,
    )


def _typed_answer(field: _FormField, answer: list[str]) -> Any:
    """Convert one answer to the field's type (T3 ``typedAnswer``).

    Args:
        field: The field.
        answer: The picked labels or the typed text.

    Returns:
        The value, or ``_INVALID``.
    """
    if field.kind == "multi":
        if any(label not in field.values for label in answer):
            return _INVALID
        if len(answer) < field.min_items or (field.max_items is not None and len(answer) > field.max_items):
            return _INVALID
        return [field.values[label] for label in answer]
    text = answer[0].strip() if answer else ""
    if field.kind in ("choice", "boolean"):
        return field.values.get(text, _INVALID)
    if field.kind == "text":
        return text if len(text) >= field.min_length else _INVALID
    try:
        number = float(text)
    except ValueError:
        return _INVALID
    if field.kind == "integer":
        return int(number) if number.is_integer() else _INVALID
    return number


def _form_content(fields: list[_FormField], answers: dict[str, list[str]], allow_other: bool) -> dict[str, Any] | None:
    """Build an elicitation result's content (T3 elicitationForm ``content``).

    Args:
        fields: The form's fields.
        answers: Question id to the picked labels or the typed text.
        allow_other: Whether the agent takes free text for a choice.

    Returns:
        The content, or ``None`` when a required field has no valid answer, a typed number does not read,
        or a multiple choice does not fit its limits.
    """
    content: dict[str, Any] = {}
    for field in fields:
        answer = [item.strip() for item in answers.get(field.id, []) if item.strip()]
        value = _typed_answer(field, answer)
        if value is not _INVALID:
            content[field.id] = value
            continue
        known = [label for label in answer if label in field.values]
        extra = ", ".join(label for label in answer if label not in field.values)
        if field.kind == "multi" and field.companion and extra:
            content[field.id] = [field.values[label] for label in known]
            content[field.companion] = extra
        elif field.companion and extra:
            content[field.companion] = extra
            # Droid's choice has an ``other`` value that marks its free-text answer.
            if "other" in field.values.values():
                content[field.id] = "other"
        elif allow_other and extra:
            content[field.id] = extra
        # The agent must not get a form that silently lacks a number the user typed, or choices the user picked.
        elif field.required or (answer and field.kind in ("number", "integer", "multi")):
            return None
    return content


def elicitation_form(params: dict[str, Any]) -> InputForm | None:
    """Parse a form elicitation into questions (T3 elicitationForm.ts).

    Args:
        params: The elicitation request params.

    Returns:
        The form, or ``None`` for a URL elicitation or a form this client cannot show.
    """
    if params.get("mode") not in (None, "form"):
        return None
    schema = _record(params.get("requestedSchema"))
    properties = {str(key): _record(value) for key, value in _record(schema.get("properties")).items()}
    if not properties:
        return None
    required = {str(key) for key in schema.get("required") or [] if isinstance(key, str)}
    message = str(params.get("message") or "").strip()
    companions: dict[str, str] = {}
    for key, value in properties.items():
        for suffix in _COMPANION_SUFFIXES:
            base = key[: -len(suffix)]
            if key.endswith(suffix) and base in properties and _is_choice_schema(properties[base]):
                if value.get("type") == "string" and base not in companions:
                    companions[base] = key
                break
    fields: list[_FormField] = []
    for key, value in properties.items():
        if key in companions.values():
            continue
        field = _form_field(key, value, message, key in required)
        if field is None:
            return None
        if key in companions:
            # The chat's own free-text row fills the companion, so the agent's "other" row would show twice.
            question = field.question
            rows = tuple(row for row in question.options if field.values.get(row.label) != "other")
            field = replace(field, question=replace(question, options=rows), companion=companions[key])
        fields.append(field)
    allow_other = _record(params.get("_meta")).get("cognition.ai/allowOther") is True

    def respond(answers: dict[str, list[str]]) -> dict[str, Any]:
        """Build the elicitation result.

        Args:
            answers: Question id to the picked labels or the typed text.

        Returns:
            ``accept`` with the content, or ``cancel``.
        """
        # With only optional fields, no answer would read as an accepted empty form.
        if not any(text.strip() for texts in answers.values() for text in texts):
            return {"action": "cancel"}
        content = _form_content(fields, answers, allow_other)
        return {"action": "cancel"} if content is None else {"action": "accept", "content": content}

    return InputForm(tuple(field.question for field in fields), respond)


def _select_values(option: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a select config option's values, grouped or not.

    Args:
        option: An ACP session config option.

    Returns:
        The ``{value, name}`` entries.
    """
    values: list[dict[str, Any]] = []
    for entry in map(_record, option.get("options") or []):
        if isinstance(entry.get("options"), list):
            values.extend(map(_record, entry["options"]))
        elif "value" in entry:
            values.append(entry)
    return values


def find_config_option(options: list[Any], category: str) -> dict[str, Any] | None:
    """Return the select option of a category (T3 ``findModelConfigOption``).

    Args:
        options: The session's config options.
        category: ``model`` or ``mode``.

    Returns:
        The option, or ``None``.
    """
    for option in map(_record, options):
        if option.get("category") == category and option.get("type") == "select":
            return option
    return None


def effort_option(options: list[Any]) -> dict[str, Any] | None:
    """Return the select option that sets the current model's thinking level.

    Args:
        options: The session's config options.

    Returns:
        The option, or ``None``.
    """
    for option in map(_record, options):
        if option.get("type") == "select" and option.get("category") in ("thought_level", "thinking"):
            return option
    return None


def model_options(options: list[Any]) -> tuple[ModelOption, ...]:
    """Read the options that the current model takes (T3 ``acpProviderOptionDescriptors``).

    Only the category ``model_config`` counts. A mode or a permission option of the CLI never gets here, because
    the chat mode decides about those.

    Args:
        options: The session's config options.

    Returns:
        The select and boolean options.
    """
    found: list[ModelOption] = []
    for option in map(_record, options):
        if option.get("category") != "model_config" or not isinstance(option.get("id"), str):
            continue
        current = option.get("currentValue")
        texts = (option["id"], str(option.get("name") or option["id"]), str(option.get("description") or ""))
        if option.get("type") == "boolean":
            found.append(ModelOption(*texts, default=current if isinstance(current, bool) else None))
        elif option.get("type") == "select" and (choices := option_choices(option)):
            found.append(ModelOption(*texts, choices, current if isinstance(current, str) else None))
    return tuple(found)


def option_choices(option: dict[str, Any]) -> tuple[ModelOptionChoice, ...]:
    """Read the values of a select option for the menu.

    Args:
        option: An ACP select option.

    Returns:
        The choices, in the CLI's order.
    """
    return tuple(
        ModelOptionChoice(str(v["value"]), str(v.get("name") or v["value"]), str(v.get("description") or ""))
        for v in _select_values(option)
    )


def session_models(config_options: list[Any], models: dict[str, Any]) -> list[ProviderModel]:
    """Read the session's models the way T3 does: the model option, else ``models.availableModels``.

    Args:
        config_options: The session's config options.
        models: The session's ``models`` state.

    Returns:
        The models.
    """
    option = find_config_option(config_options, "model")
    if option is not None:
        return [
            ProviderModel(str(value["value"]), str(value.get("name") or value["value"]))
            for value in _select_values(option)
        ]
    return [
        ProviderModel(str(row["modelId"]), str(row.get("name") or row["modelId"]))
        for row in map(_record, models.get("availableModels") or [])
        if row.get("modelId")
    ]


def bridge_entry(mcp: McpEndpoint) -> dict[str, Any]:
    """Build the stdio MCP server entry that bridges to Skynet's HTTP endpoint (T3 ``acpMcpContext``).

    Args:
        mcp: Skynet's MCP endpoint.

    Returns:
        The ACP stdio ``McpServer``. The bearer token travels in its environment, never in argv.
    """
    return {
        "name": mcp.name,
        # -P keeps the chat folder off sys.path, so its files cannot shadow the bridge's modules.
        "command": sys.executable,
        "args": ["-P", "-m", "core.local.chat_providers.acp", "mcp-bridge"],
        "env": [
            {"name": "PYTHONPATH", "value": str(_BACKEND_ROOT)},
            {"name": _BRIDGE_URL_ENV, "value": mcp.url},
            {"name": _BRIDGE_AUTH_ENV, "value": mcp.headers()["Authorization"]},
        ],
    }


def http_entry(mcp: McpEndpoint) -> dict[str, Any]:
    """Build the HTTP MCP server entry (T3 ``acpMcpContext`` ``httpServers``).

    Args:
        mcp: Skynet's MCP endpoint.

    Returns:
        The ACP HTTP ``McpServer``.
    """
    headers = [{"name": name, "value": value} for name, value in mcp.headers().items()]
    return {"type": "http", "name": mcp.name, "url": mcp.url, "headers": headers}


def other_prompt_open(prompts: list[asyncio.Task[bool]]) -> bool:
    """Tell whether the turn has an open prompt besides the one that runs now.

    Args:
        prompts: The turn's prompts, oldest first.

    Returns:
        Whether it has.
    """
    current = asyncio.current_task()
    return any(task is not current and not task.done() for task in prompts)


def later_prompt_open(prompts: list[asyncio.Task[bool]]) -> bool:
    """Tell whether a steer after the prompt that runs now carries the turn on.

    Args:
        prompts: The turn's prompts, oldest first.

    Returns:
        Whether one does.
    """
    current = asyncio.current_task()
    later = itertools.dropwhile(lambda task: task is not current, prompts)
    return any(task is not current and not task.done() for task in later)


def _answered(prompt: asyncio.Task[bool]) -> bool:
    """Tell whether the agent answered a prompt.

    Args:
        prompt: The prompt.

    Returns:
        ``False`` also for an open, a cancelled and a failed one.
    """
    return prompt.done() and not prompt.cancelled() and prompt.exception() is None and prompt.result()


def steer_refused(prompts: list[asyncio.Task[bool]]) -> bool:
    """Tell whether the agent refused a steer of this turn; the turn then tries no other.

    Args:
        prompts: The turn's prompts, oldest first.

    Returns:
        Whether it did.
    """
    return any(prompt.done() and not _answered(prompt) for prompt in prompts)


async def steer_taken(prompts: list[asyncio.Task[bool]]) -> bool:
    """Wait until the agent takes the turn's newest prompt, a steer, or drops it.

    The agent ends the steered prompt when it takes the steer. An error, an exit or a Stop before that
    leaves the message with the caller, which sends it as the next turn.

    Args:
        prompts: The turn's prompts, oldest first.

    Returns:
        Whether the agent took the steer.
    """
    steer = prompts[-1]
    earlier = [prompt for prompt in prompts[:-1] if not prompt.done()]
    await asyncio.wait([*earlier, steer], return_when=asyncio.FIRST_COMPLETED)
    if not steer.done() and any(_answered(prompt) for prompt in earlier):
        return True
    await asyncio.wait([steer])
    return _answered(steer)


class AcpChatProvider:
    """One chat session on an ACP CLI. See ``base.ChatProvider``.

    Subclasses set the class attributes and override the hooks for their flavor.
    """

    provider_id = "acp"
    binary = ""
    # T3 flavor fields.
    resume_method: Literal["load", "resume"] = "load"
    mcp_over_http = False
    accepts_unadvertised_http_mcp = False
    # The agent's exact texts for a used-up plan; empty for an agent whose text is not known.
    limit_texts: tuple[str, ...] = ()
    always_set_model = False
    auth_method: str | None = None
    model_option_arrives_late = False
    # The limit of each request that opens a session: a first launch can update or sign in before it answers.
    opening_seconds = _REQUEST_TIMEOUT_SECONDS
    # A session that cannot resume opens the new one in the same process, for a CLI whose start can ask to sign in.
    reopens = False
    # T3 sends plan instructions to every ACP agent and switches its plan mode where it has one.
    # T3's ACP capabilities: canRollbackThread with no provider truncation, so a rollback replays the kept turns.
    capabilities: frozenset[str] = frozenset(
        {"attachments", "effort", "interrupt", "plan_mode", "replay_rollback", "user_input"}
    )
    # T3 ``sessionModeForPolicy``: a flavor whose chat mode picks the CLI's mode keeps it after plan mode.
    sets_policy_mode = False
    # Whether ``list_models`` selects each model in its throwaway session to read that model's thinking levels.
    probes_model_efforts = False

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; the process starts on the first turn.

        Args:
            binary: The CLI binary; ``None`` finds it on this host.
        """
        self._binary = binary
        # The program that starts in the place of the CLI, for a turn of an optimization run.
        self._launcher: Path | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._reset()

    def launch_args(self) -> list[str]:
        """Return the CLI arguments that start its ACP server.

        Returns:
            The arguments after the binary.
        """
        return []

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment of the CLI process, with the variables that the user set for it.

        Returns:
            The environment.
        """
        return {**cli_env(), **cli_settings.user_env(self.provider_id), "PATH": search_path()}

    def client_capabilities(self) -> dict[str, Any]:
        """Return the ``clientCapabilities`` of ``initialize`` (T3 ``AcpSessionRuntime``).

        Returns:
            The capabilities.
        """
        return {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False, "elicitation": {"form": {}}}

    def session_meta(self, config: SessionConfig) -> dict[str, Any] | None:
        """Return the ``_meta`` of ``session/new``.

        Args:
            config: The session config.

        Returns:
            The meta, or ``None``.
        """
        return None

    async def apply_mode(self, mode: ChatMode) -> None:
        """Set the CLI's own session mode for the chat mode. The base flavor sets none.

        Args:
            mode: The chat mode.
        """

    def disposition(self, mode: ChatMode, cwd: Path, params: dict[str, Any]) -> Disposition:
        """Decide a permission request from the chat mode.

        Args:
            mode: The chat mode.
            cwd: The chat folder.
            params: The ``session/request_permission`` params, with the tracked tool call merged in.

        Returns:
            ``allow``, ``ask`` or ``deny``.
        """
        return acp_disposition(mode, cwd, params)

    def select_option(self, options: list[Any], decision: ApprovalDecision) -> str | None:
        """Pick the permission option for a user decision.

        Args:
            options: The request's options.
            decision: The answer, not ``CANCEL``.

        Returns:
            The option id, or ``None``.
        """
        return select_option(options, decision)

    def normalize_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Rewrite a ``session/update`` before it is routed (T3 flavor ``normalizeSessionUpdate``).

        Args:
            params: The notification params.

        Returns:
            The params to route.
        """
        return params

    def normalize_tool(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Rewrite a tracked tool call before it becomes an event (T3 flavor ``normalizeToolCall``).

        Args:
            tool: The tracked tool call.

        Returns:
            The tool call to show.
        """
        return tool

    def permission_options(self, options: list[Any]) -> list[Any]:
        """Return the permission options the client may answer with (T3 ``answerablePermissionOptions``).

        Args:
            options: The request's options.

        Returns:
            The answerable options.
        """
        return options

    async def watch_prompt_outcome(self) -> Any:
        """Prepare a check of the prompt's real outcome (T3 flavor ``watchPromptOutcome``).

        Returns:
            An async callable that takes the prompt result and returns an error or ``None``;
            ``None`` when the flavor has no check.
        """
        return None

    def mcp_identity(self, tool: dict[str, Any]) -> tuple[str, str] | None:
        """Return the MCP server and tool that the agent's protocol metadata names; flavors add their own forms.

        Args:
            tool: The tool call.

        Returns:
            The server and the tool, or ``None`` when the agent does not name them.
        """
        return _mcp_identity(tool)

    def tool_kind(self, tool: dict[str, Any]) -> ToolKind:
        """Return a tool call's item type; flavors mark their subagent tools here.

        Args:
            tool: The shown tool call.

        Returns:
            The item type.
        """
        if self.mcp_identity(tool) is not None:
            return "mcp_tool"
        return tool_kind(tool.get("kind"), str(tool.get("title") or ""))

    def tool_plan(self, tool: dict[str, Any]) -> tuple[PlanStep, ...] | None:
        """Return the plan of a tool call that carries the agent's to-do list, which the chat hides.

        Args:
            tool: The tracked tool call.

        Returns:
            ``None`` for an ordinary tool, else its steps (empty while it has none).
        """
        return None

    def elicitation_form(self, params: dict[str, Any]) -> InputForm | None:
        """Parse an elicitation request into questions.

        Args:
            params: The elicitation params.

        Returns:
            The form, or ``None`` to decline it.
        """
        return elicitation_form(params)

    def permission_question(self, params: dict[str, Any], options: list[Any]) -> InputForm | None:
        """Return the question a permission request really asks, for agents that ask through it.

        Args:
            params: The ``session/request_permission`` params.
            options: The answerable options.

        Returns:
            The form, or ``None`` for an ordinary approval.
        """
        return None

    def session_warning(self, options: list[Any]) -> str:
        """Return the agent's warning for approving for the session.

        Args:
            options: The answerable options.

        Returns:
            The warning, or ``""``.
        """
        return ""

    def session_scope(self, options: list[Any]) -> bool:
        """Tell whether approving for the session is a real choice (T3 ``allow_always`` check).

        Args:
            options: The answerable options.

        Returns:
            Whether the agent offers ``allow_always``.
        """
        return _option_id(options, "allow_always") is not None

    def turn_usage(self, result: dict[str, Any]) -> UsageUpdated | None:
        """Read the turn's token usage from the prompt result, for agents that report it there.

        Args:
            result: The ``session/prompt`` result.

        Returns:
            The usage, or ``None``.
        """
        return prompt_usage(result)

    def limit_reached(self, error: AcpError) -> bool:
        """Tell whether a failed prompt met a usage limit of the plan, not an error or a short rate limit.

        Args:
            error: The ``session/prompt`` error.

        Returns:
            Whether the agent gave one of the flavor's :attr:`limit_texts`.
        """
        told = f"{error} {error.data or ''}"
        return any(text in told for text in self.limit_texts)

    def prompt_failure(self, error: AcpError) -> str:
        """Describe a failed prompt, with the failure class where the flavor knows it.

        Args:
            error: The ``session/prompt`` error.

        Returns:
            The message.
        """
        return str(error)

    def notification_events(self, method: str, params: dict[str, Any]) -> list[ProviderEvent]:
        """Turn an extension notification into events (T3 flavor ``registerExtensions``).

        Args:
            method: The notification method.
            params: Its params.

        Returns:
            The events.
        """
        return []

    def attachment_prompt(self, text: str, attachments: tuple[Attachment, ...]) -> list[dict[str, Any]]:
        """Build the prompt blocks: the text, with each file's path, and images the agent takes.

        Args:
            text: The user's message.
            attachments: The turn's files.

        Returns:
            The ``session/prompt`` content blocks; the text block is first.
        """
        blocks = [attachment_text(text, attachments)]
        if self._prompt_capabilities().get("image") is True:
            for item in attachments:
                if item.mime_type in _IMAGE_MIME_TYPES:
                    data = base64.b64encode(item.path.read_bytes()).decode()
                    blocks.append({"type": "image", "data": data, "mimeType": item.mime_type})
        return blocks

    def _prompt_capabilities(self) -> dict[str, Any]:
        """Return the agent's ``promptCapabilities``.

        Returns:
            The capabilities.
        """
        return _record(_record(self._init.get("agentCapabilities")).get("promptCapabilities"))

    def _reset(self) -> None:
        """Set the state that a new process starts with."""
        self._stderr = bytearray()
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._waiters: dict[int, asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[str, tuple[Any, list[Any]]] = {}
        # The open approval requests that are for a shell command.
        self._pending_commands: set[str] = set()
        # T3 keys tracked tools by session: a tool id is unique only within one session.
        self._tools: dict[tuple[str, str], dict[str, Any]] = {}
        # T3 ``AcpToolCallState.changedPaths``: every path any update of the call named.
        self._tool_paths: dict[tuple[str, str], list[str] | None] = {}
        # T3 ``ActiveAcpTurn.tools``: the root session's tools of the current turn.
        self._turn_tools: list[tuple[str, str]] = []
        self._finished: set[str] = set()
        self._init: dict[str, Any] = {}
        self._session_id: str | None = None
        self._config_options: list[Any] = []
        self._modes: dict[str, Any] = {}
        self._models: dict[str, Any] = {}
        self._options_changed = asyncio.Event()
        self._commands = LiveCommands()
        self._mode = ChatMode.SUPERVISED
        self._cwd = Path.cwd()
        self._prompting = False
        self._turn_ended = False
        self._interrupting = False
        # A turn with no tools, such as a suggestion, refuses each permission request, also a read.
        self._no_tools = False
        self._replaying = False
        # The messages that a ``session/load`` replays, for a reader of the session's history.
        self._history: list[tuple[Literal["user", "assistant"], str]] = []
        self._inputs: dict[str, tuple[Any, Callable[[dict[str, list[str]]], dict[str, Any]], dict[str, Any]]] = {}
        self._tool_text: dict[str, str] = {}
        self._plan_tools: dict[str, tuple[PlanStep, ...]] = {}
        # T3 marks a removed plan superseded, so the last steps of each plan id stay known.
        self._plans: dict[str, tuple[PlanStep, ...]] = {}
        # A subagent's child session id, to the call id of the item that shows it.
        self._subagents: dict[str, str] = {}
        self._plan_turn = False
        # What the session held before the turn's message, for a message that the agent refuses.
        self._before_prompt: tuple[str, InteractionMode | None] = ("", None)
        self._proposed = False
        self._turn_text: list[str] = []
        self._prompt_tasks: list[asyncio.Task[bool]] = []
        # The token total of the turn's prompts that ended, and the turn's last context report.
        self._used: UsageUpdated | None = None
        self._context: UsageUpdated | None = None

    def _memory(self) -> _SessionMemory:
        """Return what the open session holds. A session that this backend does not know holds nothing for sure.

        Returns:
            The session's record; a change to it stays for the next turns.
        """
        key = (self.binary, str(self._session_id))
        memory = _MEMORIES.setdefault(key, _SessionMemory())
        _MEMORIES.move_to_end(key)
        if len(_MEMORIES) > _MEMORY_LIMIT:
            _MEMORIES.popitem(last=False)
        return memory

    async def _start(self, cwd: Path, env: dict[str, str]) -> None:
        """Start the CLI, ``initialize`` it and sign in when the flavor needs it.

        Args:
            cwd: The process's working folder.
            env: Extra environment variables.

        Raises:
            AcpError: When the binary is missing or the handshake fails.
        """
        binary = str(self._launcher) if self._launcher else self._binary or find_cli(self.binary)
        if binary is None:
            raise AcpError(f"the {self.binary} CLI is not installed")
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            *self.launch_args(),
            cwd=str(cwd),
            env={**windows_env(), **self.launch_env(), **env},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        record_cli(self._proc)
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]
        self._init = _record(
            await self._request(
                "initialize",
                {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "clientCapabilities": self.client_capabilities(),
                    "clientInfo": _CLIENT_INFO,
                },
                self.opening_seconds,
            )
        )
        if self.auth_method is not None:
            await self._request("authenticate", {"methodId": self.auth_method}, self.opening_seconds)

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message.

        Args:
            message: The message, without ``jsonrpc``.

        Raises:
            AcpError: When the process is gone.
        """
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise AcpError(f"the {self.binary} CLI is not running")
        async with self._write_lock:
            try:
                self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
                await self._proc.stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise AcpError(f"the {self.binary} CLI closed its input") from exc

    async def _request(self, method: str, params: dict[str, Any], wait: float | None = _REQUEST_TIMEOUT_SECONDS) -> Any:
        """Send a request and wait for its result.

        Args:
            method: The method.
            params: The params.
            wait: Seconds to wait, or ``None`` for no limit.

        Returns:
            The result.

        Raises:
            AcpError: On an error answer, a timeout, or when the process ends.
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
        except AcpError as exc:
            exc.method = method
            raise
        except TimeoutError as exc:
            raise AcpError(f"{method} timed out") from exc
        finally:
            self._waiters.pop(rpc_id, None)

    async def _read_stdout(self) -> None:
        """Route every line until the process closes stdout."""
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
                    future.set_exception(AcpError(f"the {self.binary} CLI stopped"))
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
        """Dispatch one message: a response, an agent request or a notification.

        Args:
            message: The parsed message.
        """
        method = message.get("method")
        params = _record(message.get("params"))
        if method is None:
            future = self._waiters.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                if "error" in message:
                    error = _record(message["error"])
                    future.set_exception(
                        AcpError(
                            str(error.get("message") or message["error"]),
                            None,
                            error.get("code"),
                            error.get("data"),
                        )
                    )
                else:
                    future.set_result(message.get("result"))
        elif "id" in message:
            await self._on_request(message["id"], str(method), params)
        elif method == "session/update":
            self._on_update(self.normalize_update(params))
        elif not self._replaying:
            for event in self.notification_events(str(method), params):
                self._events.put_nowait(event)

    def _on_update(self, params: dict[str, Any]) -> None:
        """Turn a ``session/update`` notification into chat events.

        Args:
            params: The notification params.
        """
        session_id = params.get("sessionId")
        # A subagent's child session streams under its parent's subagent item.
        parent = self._subagents.get(str(session_id)) if session_id is not None else None
        # An update can arrive before the session/new answer is handled, while the id is still unset.
        if parent is None and self._session_id is not None and session_id not in (None, self._session_id):
            return
        update = _record(params.get("update"))
        kind = update.get("sessionUpdate")
        if parent is None and kind == "config_option_update" and isinstance(update.get("configOptions"), list):
            self._config_options = update["configOptions"]
            self._options_changed.set()
        elif parent is None and kind == "current_mode_update":
            self._modes["currentModeId"] = update.get("currentModeId")
        elif parent is None and kind == "available_commands_update":
            rows = acp_command_rows(update)
            self._commands.take(rows)
            self._events.put_nowait(CommandsListed(rows))
        content = _record(update.get("content"))
        if self._replaying and parent is None and kind in ("user_message_chunk", "agent_message_chunk"):
            self._keep_history("user" if kind == "user_message_chunk" else "assistant", content.get("text"))
        if self._replaying or _record(params.get("_meta")).get("isReplay") is True:
            return
        if kind == "agent_message_chunk" and content.get("type") == "text" and content.get("text"):
            if parent is None:
                self._turn_text.append(str(content["text"]))
            self._events.put_nowait(TextDelta(str(content["text"]), parent_call_id=parent))
        elif kind == "agent_message_chunk" and parent is None and (images := tool_images.part_images([content])):
            # The chat shows a made image as its own row, so an image in the reply uses the same row.
            call_id = f"image-{uuid.uuid4()}"
            self._events.put_nowait(ToolStarted(call_id, "imageGeneration", "", {}, "image_generation"))
            self._events.put_nowait(ToolFinished(call_id, "", images=images))
        elif kind == "agent_thought_chunk" and content.get("type") == "text" and content.get("text"):
            if parent is None:
                self._events.put_nowait(ReasoningDelta(str(content["text"])))
        elif kind in ("tool_call", "tool_call_update") and update.get("toolCallId"):
            self._on_tool(str(session_id), update, parent)
        elif parent is None:
            self._on_session_update(kind, update)

    def _keep_history(self, role: Literal["user", "assistant"], text: Any) -> None:
        """Keep one replayed text chunk; chunks of one speaker in a row are one message.

        Args:
            role: Who wrote it.
            text: The chunk's text; a chunk of another type has none.
        """
        if not isinstance(text, str) or not text:
            return
        if self._history and self._history[-1][0] == role:
            text = self._history.pop()[1] + text
        self._history.append((role, text))

    def _on_session_update(self, kind: Any, update: dict[str, Any]) -> None:
        """Turn the plan, plan removal, usage, compaction, notice and subagent updates into events (T3 runtimeModel).

        Args:
            kind: The ``sessionUpdate`` kind.
            update: The update.
        """
        event: ProviderEvent | None = None
        if kind == "plan":
            event = PlanUpdated(plan_steps(update.get("entries")))
        elif kind == "plan_update":
            event = self._plan_update(_record(update.get("plan")))
        elif kind == "plan_removed":
            steps = self._plans.pop(str(update.get("planId") or "").strip(), None)
            event = None if steps is None else PlanUpdated(steps, status="superseded")
        elif kind == "compaction_update" and update.get("status") == "completed":
            texts = [str(_record(block).get("text") or "") for block in update.get("summary") or []]
            event = ContextCompacted(summary="\n".join(text for text in texts if text))
            # The summary can drop the instructions, so the next message brings them again, as in T3.
            memory = self._memory()
            memory.note = ""
            if memory.mode == "plan":
                memory.mode = None
            self._before_prompt = ("", memory.mode)
        elif kind == "usage_update":
            event = usage_event(update)
            self._context = event or self._context
        elif kind == "notice":
            event = notice_event(update)
        elif kind == "subagent_update":
            self._on_subagent(update)
        elif kind == "session_info_update" and isinstance(update.get("title"), str):
            title = update["title"].strip()
            # Some agents cut the title from the first message, which can start with Skynet's instructions.
            if title and not title.startswith(_INSTRUCTIONS_TAG[:12]):
                event = SessionTitled(title)
        if event is not None:
            self._events.put_nowait(event)

    def _plan_update(self, plan: dict[str, Any]) -> ProviderEvent | None:
        """Turn an ACP ``plan_update`` into a to-do list or a proposed plan (T3 runtimeModel ``plan_update``).

        Args:
            plan: The update's plan.

        Returns:
            The event, or ``None`` for a plan with no id.
        """
        plan_id = str(plan.get("planId") or "").strip()
        if not plan_id:
            return None
        plan_type = plan.get("type")
        if plan_type == "items" and isinstance(plan.get("entries"), list):
            steps = self._plans[plan_id] = plan_steps(plan["entries"])
            return PlanUpdated(steps)
        self._proposed = True
        if plan_type == "markdown" and isinstance(plan.get("content"), str):
            return ProposedPlan(plan["content"])
        if plan_type == "file" and isinstance(plan.get("uri"), str):
            return ProposedPlan(f"Plan file: {plan['uri']}")
        return ProposedPlan(f"[Unsupported ACP plan content: {plan_type}]")

    def _on_subagent(self, update: dict[str, Any]) -> None:
        """Show a subagent's child session as one subagent item (T3 ``extractSubagentSessionEvent``).

        Args:
            update: A ``subagent_update``.
        """
        child = str(update.get("sessionId") or "")
        if not child:
            return
        state = _record(update.get("state"))
        status = str(state.get("state") or "running")
        if child not in self._subagents:
            self._subagents[child] = child
            title = str(update.get("title") or update.get("description") or "Subagent")
            description = update.get("description")
            prompt = {"description": description} if isinstance(description, str) else {}
            self._events.put_nowait(ToolStarted(child, "subagent", title, prompt, kind="subagent"))
        if status in ("running", "requires_action") or child in self._finished:
            return
        self._finished.add(child)
        error = state.get("error")
        message = str(_record(error).get("message") or error or "") if status == "error" else ""
        is_error = status in ("error", "cancelled")
        # A stop reason is not an answer: the child's own text deltas carry that.
        output = message or str(state.get("stopReason") or status) if is_error else ""
        self._events.put_nowait(ToolFinished(child, output, is_error))

    def _merge_tool(self, session_id: str, update: dict[str, Any]) -> dict[str, Any]:
        """Merge a tool call update into the tracked tool call.

        Args:
            session_id: The session that sent the update.
            update: A ``tool_call`` or ``tool_call_update`` payload.

        Returns:
            The tracked tool call.
        """
        key = (session_id, str(update.get("toolCallId")))
        tool = {**self._tools.get(key, {}), **{name: value for name, value in update.items() if value is not None}}
        self._tools[key] = tool
        paths = changed_paths(update)
        if paths != []:
            self._tool_paths[key] = merge_changed_paths(self._tool_paths.get(key, []), paths)
        return tool

    def _on_tool(self, session_id: str, update: dict[str, Any], parent: str | None = None) -> None:
        """Emit ``ToolStarted`` once, output as it grows, and ``ToolFinished`` when the call ends.

        Args:
            session_id: The session that sent the update.
            update: A ``tool_call`` or ``tool_call_update`` payload.
            parent: The subagent item whose child session runs the tool.
        """
        call_id = str(update["toolCallId"])
        started = (session_id, call_id) in self._tools
        tool = self._merge_tool(session_id, update)
        if not started and session_id == self._session_id:
            self._turn_tools.append((session_id, call_id))
        steps = self.tool_plan(tool) if call_id in self._plan_tools or not started else None
        if steps is not None:
            # T3 shows a to-do tool as the plan, never as a tool item.
            if steps and steps != self._plan_tools.get(call_id):
                self._events.put_nowait(PlanUpdated(steps))
            self._plan_tools[call_id] = steps
            return
        shown = self.normalize_tool(tool)
        if not started:
            title = str(shown.get("title") or shown.get("kind") or "Tool")
            mcp = self.mcp_identity(shown)
            self._events.put_nowait(
                ToolStarted(
                    call_id,
                    f"{mcp[0]}.{mcp[1]}" if mcp else str(shown.get("kind") or "other"),
                    title,
                    _record(shown.get("rawInput")),
                    kind=self.tool_kind(shown),
                    parent_call_id=parent,
                    mcp_server=mcp[0] if mcp else "",
                    mcp_tool=mcp[1] if mcp else "",
                )
            )
        if call_id in self._finished:
            return
        status = shown.get("status")
        if status not in _FINISHED_STATUSES:
            text, sent = _content_text(shown), self._tool_text.get(call_id, "")
            if len(text) > len(sent) and text.startswith(sent):
                self._tool_text[call_id] = text
                self._events.put_nowait(ToolOutputDelta(call_id, text[len(sent) :]))
            return
        self._finished.add(call_id)
        self._events.put_nowait(
            ToolFinished(
                call_id,
                clip_output(_tool_output(shown)),
                status != "completed",
                tool_changes(shown),
                _exit_code(shown),
                images=tool_images.part_images(shown.get("content")),
            )
        )

    async def _on_request(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Answer an agent request.

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
        """
        if method == "session/request_permission":
            await self._on_permission(rpc_id, params)
        elif method in _ELICITATION_METHODS:
            form = None if self._interrupting else self.elicitation_form(params)
            if form is None:
                action = "cancel" if self._interrupting else "decline"
                await self._send({"id": rpc_id, "result": {"action": action}})
            else:
                self._ask(rpc_id, form, {"action": "cancel"})
        else:
            error = {"code": _METHOD_NOT_FOUND, "message": f"{method} is not supported"}
            await self._send({"id": rpc_id, "error": error})

    async def _on_permission(self, rpc_id: Any, params: dict[str, Any]) -> None:
        """Answer from the chat mode, or emit ``ApprovalRequested`` (T3 ``handleRequestPermission``).

        Args:
            rpc_id: The request id.
            params: The ``session/request_permission`` params.
        """
        tool_call = _record(params.get("toolCall"))
        # T3 tracks only the root session's tools: another session's request gets no tracked tool.
        key = (str(params.get("sessionId")), str(tool_call.get("toolCallId")))
        known = self._tools.get(key) if key[0] == self._session_id else None
        if known is not None:
            own = {name: value for name, value in tool_call.items() if value is not None}
            kind = tool_call.get("kind")
            if kind is None and (
                _record(params.get("subject")).get("type") != "command" or known.get("kind") == "execute"
            ):
                kind = known.get("kind")
            tool_call = {**known, **own, "kind": kind}
        request = {**params, "toolCall": tool_call}
        policy = with_tracked_changed_paths(request, self._tool_paths.get(key, []) if known is not None else [])
        options = self.permission_options(params["options"] if isinstance(params.get("options"), list) else [])
        if self._interrupting:
            await self._send({"id": rpc_id, "result": _outcome(None)})
            return
        if self._no_tools:
            await self._send({"id": rpc_id, "result": _outcome(self.select_option(options, ApprovalDecision.DECLINE))})
            return
        form = self.permission_question(request, options)
        if form is not None:
            self._ask(rpc_id, form, _outcome(None))
            return
        disposition = self.disposition(self._mode, self._cwd, policy)
        if disposition == "deny":
            await self._send({"id": rpc_id, "result": _outcome(self.select_option(options, ApprovalDecision.DECLINE))})
            return
        if disposition == "allow":
            # T3 selectAutoApprovedPermissionOption: allow-always can persist beyond the session.
            option_id = self.select_option(options, ApprovalDecision.ACCEPT) or self.select_option(
                options, ApprovalDecision.ACCEPT_FOR_SESSION
            )
            await self._send({"id": rpc_id, "result": _outcome(option_id)})
            return
        kind = request_kind(request)
        title = str(tool_call.get("title") or params.get("title") or "")
        request_id = str(rpc_id)
        self._pending[request_id] = (rpc_id, options)
        mcp = self.mcp_identity(tool_call) or ("", "")
        if kind == "execute" and not mcp[0]:
            self._pending_commands.add(request_id)
        self._events.put_nowait(
            ApprovalRequested(
                request_id,
                _approval_kind(kind, title),
                title,
                _approval_detail(request, kind),
                _record(tool_call.get("rawInput")),
                session_scope=self.session_scope(options),
                session_warning=self.session_warning(options),
                mcp_server=mcp[0],
                mcp_tool=mcp[1],
            )
        )

    def _ask(self, rpc_id: Any, form: InputForm, cancel: dict[str, Any]) -> None:
        """Keep an agent request open and emit its questions.

        Args:
            rpc_id: The request id.
            form: The questions and the answer builder.
            cancel: The result that cancels the request.
        """
        request_id = str(rpc_id)
        self._inputs[request_id] = (rpc_id, form.respond, cancel)
        self._events.put_nowait(UserInputRequested(request_id, form.questions))

    def _mcp_servers(self, mcp: McpEndpoint) -> list[dict[str, Any]]:
        """Return Skynet's MCP server entry in the transport this flavor takes (T3 ``acpMcpContext``).

        Args:
            mcp: Skynet's MCP endpoint.

        Returns:
            The ``mcpServers`` list.
        """
        advertised = _record(_record(self._init.get("agentCapabilities")).get("mcpCapabilities")).get("http")
        # T3 drops HTTP entries the agent does not advertise unless the flavor accepts them anyway.
        if self.mcp_over_http and (advertised is True or self.accepts_unadvertised_http_mcp):
            return [http_entry(mcp)]
        # The sandbox of an optimization run closes Skynet's own Python, and the run's server has no tools.
        return [] if self._launcher else [bridge_entry(mcp)]

    def _take_session_state(self, result: Any, opening: bool = False) -> None:
        """Keep the config options, modes and models a session answer reports.

        Args:
            result: The session answer.
            opening: Whether it answers ``session/new``, ``session/load`` or
                ``session/resume``; a ``config_option_update`` read before it is newer.
        """
        result = _record(result)
        if isinstance(result.get("configOptions"), list) and not (opening and self._options_changed.is_set()):
            self._config_options = result["configOptions"]
        if result.get("modes") is not None:
            self._modes = _record(result["modes"])
        if result.get("models") is not None:
            self._models = _record(result["models"])

    async def _open_session(self, config: SessionConfig) -> None:
        """Start the CLI and open, load or resume the session (T3 ``AcpSessionRuntime`` start).

        Args:
            config: The session config.
        """
        self._mode, self._cwd, self._launcher = config.mode, config.cwd, config.launcher
        if not self.reopens or self._proc is None:
            await self._start(config.cwd, config.env)
        base = {"cwd": str(config.cwd), "mcpServers": self._mcp_servers(config.mcp)}
        capabilities = _record(self._init.get("agentCapabilities"))
        resume_id = config.resume_id
        if resume_id and config.fork:
            await self._fork_session(resume_id, base)
            return
        method = None
        if resume_id and capabilities.get("loadSession") is True and self.resume_method != "resume":
            method = "session/load"
        elif resume_id and _record(capabilities.get("sessionCapabilities")).get("resume") is not None:
            method = "session/resume"
        if resume_id and method is None:
            raise AcpResumeError(
                "ACP agent does not advertise session/load or session/resume support", "session/resume", -32601
            )
        if method is not None:
            # session/load replays the history as updates; the chat already shows it.
            self._replaying = method == "session/load"
            self._session_id = resume_id
            try:
                opened = await self._request(method, {"sessionId": resume_id, **base}, self.opening_seconds)
                self._take_session_state(opened, True)
            except AcpError as exc:
                self._session_id = None
                # Only a session that the running, signed-in CLI refuses can give way to a new one in it.
                if self.reopens and exc.code in (None, AUTH_REQUIRED):
                    raise
                raise AcpResumeError(str(exc), exc.method, exc.code, exc.data) from exc
            finally:
                self._replaying = False
            return
        meta = self.session_meta(config)
        params = {**base, **({"_meta": meta} if meta else {})}
        result = _record(await self._request("session/new", params, self.opening_seconds))
        self._session_id = str(result["sessionId"])
        _MEMORIES.pop((self.binary, self._session_id), None)
        memory = self._memory()
        memory.mode = "default"
        if meta:
            memory.note = config.system_prompt
        self._take_session_state(result, True)

    async def _fork_session(self, source_id: str, base: dict[str, Any]) -> None:
        """Open a copy of a session with the agent's own ``session/fork``.

        Args:
            source_id: The session to copy.
            base: The folder and the MCP servers of the new session.

        Raises:
            AcpResumeError: The agent has no fork or refuses this one; the caller then replays the chat.
        """
        capabilities = _record(_record(self._init.get("agentCapabilities")).get("sessionCapabilities"))
        if capabilities.get("fork") is None:
            raise AcpResumeError("ACP agent does not advertise session/fork support", "session/fork", _METHOD_NOT_FOUND)
        try:
            forked = _record(
                await self._request("session/fork", {"sessionId": source_id, **base}, self.opening_seconds)
            )
        except AcpError as exc:
            raise AcpResumeError(str(exc), exc.method, exc.code, exc.data) from exc
        self._session_id = str(forked["sessionId"])
        source = _MEMORIES.get((self.binary, source_id))
        if source is not None:
            _MEMORIES[(self.binary, self._session_id)] = replace(source)
        self._take_session_state(forked, True)

    async def _set_config(self, config_id: str, value: str | bool) -> None:
        """Set one session config option and keep the options it reports.

        Args:
            config_id: The option id.
            value: The value.
        """
        params: dict[str, Any] = {"sessionId": self._session_id, "configId": config_id, "value": value}
        if isinstance(value, bool):
            params["type"] = "boolean"
        result = await self._request("session/set_config_option", params)
        self._take_session_state(result)

    async def _set_option_value(self, config_id: str, value: str) -> bool:
        """Set a select option when it offers ``value`` and holds another one.

        Args:
            config_id: The option id.
            value: The wanted value.

        Returns:
            Whether the option offers the value.
        """
        option = next((_record(o) for o in self._config_options if _record(o).get("id") == config_id), None)
        if option is None or value not in {str(v.get("value")) for v in _select_values(option)}:
            return False
        if option.get("currentValue") != value:
            await self._set_config(config_id, value)
        return True

    async def _apply_model(self, model: str) -> None:
        """Select the model (T3 ``AcpSessionRuntime.setModel``). A chat skips a model the CLI does not offer.

        A model id that the user added in the settings goes out also when the CLI does not list it (T3
        ``allowUnlistedValue``), so the CLI says itself when it refuses the id.

        Args:
            model: The provider-local model id; empty keeps the CLI default.

        Raises:
            AcpError: This is a turn of an optimization run, and the CLI does not offer the model.
        """
        if not model:
            return
        if self.model_option_arrives_late and find_config_option(self._config_options, "model") is None:
            with contextlib.suppress(TimeoutError):
                # Python 3.11's ``wait_for`` loses a cancel that comes together with the option.
                async with asyncio.timeout(_LATE_MODEL_OPTION_SECONDS):
                    await self._options_changed.wait()
        option = find_config_option(self._config_options, "model")
        if option is not None and model in {str(v.get("value")) for v in _select_values(option)}:
            if self.always_set_model or option.get("currentValue") != model:
                await self._set_config(str(option["id"]), model)
            return
        available = {str(_record(row).get("modelId")) for row in self._models.get("availableModels") or []}
        if model not in available and model in (cli_settings.value_for(self.provider_id, "customModels") or []):
            if option is not None:
                await self._set_config(str(option["id"]), model)
                return
            available.add(model)
        if model in available and (self.always_set_model or self._models.get("currentModelId") != model):
            await self._request("session/set_model", {"sessionId": self._session_id, "modelId": model})
            self._models["currentModelId"] = model
        current = (self._models.get("currentModelId"), (option or {}).get("currentValue"))
        # The word "default" means that the user chose no model.
        if self._launcher and model != "default" and model not in available and model not in current:
            # An optimization run must not work with another model than the user chose. A chat shows its model.
            raise AcpError(f"this agent does not offer the model {model}. Choose another model for this run.")

    async def _set_mode(self, mode_id: str) -> None:
        """Switch the CLI's session mode.

        Args:
            mode_id: A mode the session offers.
        """
        await self._request("session/set_mode", {"sessionId": self._session_id, "modeId": mode_id})
        self._modes["currentModeId"] = mode_id

    async def _apply_effort(self, effort: str | None) -> None:
        """Set the thought-level option to the composer's effort when the CLI offers that value.

        Args:
            effort: The effort, or ``None`` to keep the CLI's.
        """
        if not effort:
            return
        option = effort_option(self._config_options)
        if option is not None:
            await self._set_option_value(str(option.get("id")), effort)

    async def _apply_agent(self, options: TurnOptions) -> None:
        """Select the user's agent before the model goes out. This CLI has no agents of its own.

        Args:
            options: The turn's options.
        """

    async def _apply_model_options(self, options: TurnOptions) -> None:
        """Set the picked options that the current model offers. A refused one keeps the CLI's own value.

        Args:
            options: The turn's options.
        """
        for offered in model_options(self._config_options):
            picked = options.picked(offered.id)
            with contextlib.suppress(AcpError):
                if offered.choices and isinstance(picked, str):
                    await self._set_option_value(offered.id, picked)
                elif not offered.choices and isinstance(picked, bool) and picked != offered.default:
                    await self._set_config(offered.id, picked)

    async def _apply_interaction_mode(self, interaction_mode: InteractionMode, required: bool = False) -> bool:
        """Switch to the CLI's plan mode, or out of a plan mode that the loaded session still has (T3 ``configureSession``).

        Args:
            interaction_mode: The turn's interaction mode.
            required: Whether a plan turn needs a plan mode that the agent enforces.

        Returns:
            Whether the agent enforces a plan mode now.

        Raises:
            AcpError: When a required plan mode is not there.
        """
        available = [str(_record(mode).get("id")) for mode in self._modes.get("availableModes") or []]
        current = self._modes.get("currentModeId")
        plan_options = [
            option
            for option in map(_record, self._config_options)
            if option.get("type") == "select" and option.get("category") in _PLAN_OPTION_CATEGORIES
        ]
        memory = self._memory()
        if interaction_mode == "plan":
            if current is not None and not is_plan_mode_id(str(current)):
                memory.build_mode = str(current)
            replaced = {
                str(option.get("id")): str(option["currentValue"])
                for option in plan_options
                if option.get("currentValue") is not None and not is_plan_mode_id(str(option["currentValue"]))
            }
            memory.build_options = tuple({**dict(memory.build_options), **replaced}.items())
            plan_mode = next((mode for mode in available if is_plan_mode_id(mode)), None)
            if plan_mode is not None and current != plan_mode:
                await self._set_mode(plan_mode)
            enforced = plan_mode is not None
            for option in plan_options:
                values = [str(value.get("value")) for value in _select_values(option)]
                choice = next((value for value in values if is_plan_mode_id(value)), None)
                if choice is not None and await self._set_option_value(str(option.get("id")), choice):
                    enforced = True
            if required and not enforced:
                raise AcpError("this agent has no plan mode, so it could change files")
            return enforced
        # T3 restores the mode that plan mode replaced. After a restart of Skynet that mode is not known, so a
        # session that is still in plan mode goes to its first mode that is not a plan mode.
        if not self.sets_policy_mode and current is not None and is_plan_mode_id(str(current)):
            build = next((mode for mode in available if not is_plan_mode_id(mode)), None)
            if memory.build_mode in available:
                build = memory.build_mode
            if build is not None:
                await self._set_mode(build)
        for option in plan_options:
            if self.sets_policy_mode and option.get("category") == "mode":
                continue
            if not is_plan_mode_id(str(option.get("currentValue"))):
                continue
            values = [str(value.get("value")) for value in _select_values(option)]
            build = next((value for value in values if not is_plan_mode_id(value)), None)
            saved = dict(memory.build_options).get(str(option.get("id")))
            if saved in values:
                build = saved
            if build is not None:
                await self._set_option_value(str(option.get("id")), build)
        memory.build_mode, memory.build_options = None, ()
        return False

    def _wrap_prompt(self, prompt: str, interaction_mode: InteractionMode, note: str = "") -> str:
        """Add the instructions that the session does not hold yet (T3 ``t3AcpPromptWithInstructions``).

        Args:
            prompt: The user's message.
            interaction_mode: The turn's interaction mode.
            note: Skynet's instructions for the session.

        Returns:
            The prompt to send. The session's record counts its instructions as sent.
        """
        memory = self._memory()
        blocks = [note] if note and note != memory.note else []
        # A session this backend does not know can still hold an earlier plan instruction, so it gets the text too.
        # A plan turn with no tools, such as a suggestion, writes no plan. The session keeps its last mode text.
        silent = self._no_tools and interaction_mode == "plan"
        if interaction_mode != memory.mode and not silent:
            blocks.append(_PLAN_INSTRUCTIONS if interaction_mode == "plan" else _DEFAULT_INSTRUCTIONS)
        memory.note, memory.mode = note or memory.note, memory.mode if silent else interaction_mode
        if not blocks:
            return prompt
        text = "\n\n".join(blocks)
        return f"{_INSTRUCTIONS_TAG}\n{text}\n</skynet_instructions>\n\n<user_request>\n{prompt}\n</user_request>"

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._no_tools = not config.tools
        # A looser mode can let the CLI run a tool without a permission request.
        mode = ChatMode.SUPERVISED if self._no_tools else config.mode
        try:
            await self._open_session(config)
            self._mode, self._cwd = mode, config.cwd
            await self.apply_mode(mode)
            planning = config.interaction_mode == "plan"
            enforced = await self._apply_interaction_mode(config.interaction_mode, config.plan_required)
            if not planning:
                await self._apply_agent(config.options)
            await self._apply_model(config.model)
            await self._apply_effort(config.options.effort)
            await self._apply_model_options(config.options)
            prompt, known = await self._commands.resolve(prompt, _COMMANDS_SECONDS)
            # A listed `$name` skill is a command too, so it also goes out with no text around it.
            typed = known == "command" or (prompt.startswith("/") and not (planning and known == "text"))
            if planning and typed and not enforced and not self._interrupting:
                raise AcpError(
                    "this agent has no plan mode, so a command could change files. Turn plan mode off to run it"
                )
            memory = self._memory()
            self._before_prompt = (memory.note, memory.mode)
            text = prompt if typed else self._wrap_prompt(prompt, config.interaction_mode, config.system_prompt)
            # A replay puts the earlier messages in front of the command, so there the note is plain text.
            if config.command_note and not typed and config.command_note not in text:
                text = f"{text}\n\n{config.command_note}"
            blocks = self.attachment_prompt(text, config.attachments)
        except (AcpError, OSError, KeyError, TypeError) as exc:
            # Like codex: a failed resume lets the caller run the turn again in a new session.
            failed = isinstance(exc, AcpResumeError)
            resume_id = None if failed else self._session_id or config.resume_id
            signed_out = isinstance(exc, AcpError) and exc.signed_out
            yield TurnCompleted(
                resume_id, "error", self._failure(str(exc)), resume_failed=failed, signed_out=signed_out
            )
            return
        if self._interrupting:
            # A Stop during the setup sends no prompt, so no tool runs after it.
            memory.note, memory.mode = self._before_prompt
            yield TurnCompleted(self._session_id or config.resume_id, "interrupted")
            return
        if known == "unlisted":
            yield COMMAND_LIST_MISSING
        # Only a new session takes the instructions, and only from an agent that has a field for them.
        if config.command_note and typed and (config.resume_id or not self.session_meta(config)):
            yield COMMAND_NOTE_REFUSED
        self._plan_turn, self._proposed, self._turn_text = planning, False, []
        self._prompting = True
        self._turn_ended = False
        self._used = self._context = None
        self._turn_tools = []
        self._prompt_tasks = [asyncio.create_task(self._prompt(blocks))]
        try:
            while True:
                event = await self._events.get()
                if event is _EOF:
                    await self._wait_exit()
                    for closed in self._close_open_tools("failed"):
                        yield closed
                    yield TurnCompleted(self._session_id, "error", self._failure(f"the {self.binary} CLI stopped"))
                    return
                yield event
                if isinstance(event, TurnCompleted):
                    return
        finally:
            self._prompting = False
            for task in self._prompt_tasks:
                task.add_done_callback(log_failure)
                task.cancel()

    async def _prompt(self, blocks: list[dict[str, Any]]) -> bool:
        """Run ``session/prompt`` and queue the ``TurnCompleted`` its stop reason gives.

        Args:
            blocks: The prompt content blocks.

        Returns:
            Whether the agent answered the prompt; ``False`` for an error, an exit and a Stop.
        """
        try:
            check = await self.watch_prompt_outcome()
            result = _record(
                await self._request("session/prompt", {"sessionId": self._session_id, "prompt": blocks}, None)
            )
        except AcpError as exc:
            # The turn goes on under the prompt that is still open: the steer, or the one that the steer did not reach.
            if other_prompt_open(self._prompt_tasks):
                return False
            if self._interrupting:
                self._queue_closed_tools("interrupted")
                self._queue_end(TurnCompleted(self._session_id, "interrupted"))
                return False
            # The agent refused the message, so the session may not hold the instructions that it brought.
            memory = self._memory()
            memory.note, memory.mode = self._before_prompt
            if self._proc is not None and self._proc.returncode is None:
                self._queue_closed_tools("failed")
                failure = self._failure(self.prompt_failure(exc))
                if self.limit_reached(exc):
                    self._events.put_nowait(UsageLimitReached())
                self._queue_end(TurnCompleted(self._session_id, "error", failure, signed_out=exc.signed_out))
            return False
        answered = result.get("stopReason") != "cancelled" and not self._interrupting
        usage = self.turn_usage(result)
        if usage is not None:
            self._used = add_usage(self._used, usage)
            context = self._context
            # The context meter shows the last report, so the total must not replace what the agent said there.
            self._events.put_nowait(
                self._used
                if context is None
                else replace(
                    self._used,
                    used_tokens=context.used_tokens,
                    context_window=context.context_window,
                    cost_usd=context.cost_usd,
                )
            )
        # T3 steersWithPrompt: the agent ends the steered prompt and carries the turn on under the new one.
        if later_prompt_open(self._prompt_tasks):
            return answered
        failure = None if check is None or self._interrupting else await check(result)
        if failure is not None:
            self._queue_closed_tools("failed")
            self._queue_end(TurnCompleted(self._session_id, "error", failure))
            return answered
        self._end_turn(result.get("stopReason"))
        return answered

    def _end_turn(self, reason: Any) -> None:
        """Queue the ``TurnCompleted`` that a stop reason gives, after a plan turn's ``ProposedPlan``.

        Args:
            reason: The ACP stop reason.
        """
        text = "".join(self._turn_text).strip()
        complete = reason not in ("cancelled", "refusal") and not self._interrupting
        if self._plan_turn and not self._proposed and text and complete:
            # Skynet's contract ends a plan turn with ProposedPlan; T3 shows this text as the answer.
            self._events.put_nowait(ProposedPlan(text))
        if reason == "cancelled" or self._interrupting:
            self._queue_closed_tools("interrupted")
            self._queue_end(TurnCompleted(self._session_id, "interrupted"))
        elif reason == "refusal":
            self._queue_closed_tools("failed")
            self._queue_end(TurnCompleted(self._session_id, "error", "the agent refused the request"))
        else:
            self._queue_closed_tools("completed")
            self._queue_end(TurnCompleted(self._session_id))

    def _close_open_tools(self, status: Literal["completed", "failed", "interrupted"]) -> list[ToolFinished]:
        """End the turn's open tools when its prompt ends.

        T3 ``terminalizeOpenForegroundTools`` and ``terminalizeOpenRunOwnedItems``: a completed or
        failed turn leaves subagent tools open, because their own events end them.

        Unlike T3, a completed turn also leaves a command open when the agent reported no end of it. Nothing
        proves that the command finished, so the turn shows it as lost.

        Args:
            status: How the prompt ended.

        Returns:
            One ``ToolFinished`` for each open tool that ends with the prompt.
        """
        closed = []
        for key in self._turn_tools:
            call_id = key[1]
            if call_id in self._finished or call_id in self._plan_tools or key not in self._tools:
                continue
            shown = self.normalize_tool(self._tools[key])
            if shown.get("status") in _FINISHED_STATUSES:
                continue
            kind, exit_code = self.tool_kind(shown), _exit_code(shown)
            if status != "interrupted" and kind == "subagent":
                continue
            if status == "completed" and kind == "command" and exit_code is None:
                continue
            self._finished.add(call_id)
            output = clip_output(_tool_output(shown))
            images = tool_images.part_images(shown.get("content"))
            closed.append(
                ToolFinished(call_id, output, status != "completed", tool_changes(shown), exit_code, images=images)
            )
        return closed

    def _queue_closed_tools(self, status: Literal["completed", "failed", "interrupted"]) -> None:
        """Queue the ``ToolFinished`` events of the turn's open tools.

        Args:
            status: How the prompt ended.
        """
        for event in self._close_open_tools(status):
            self._queue_end(event)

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
        rpc_id, options = pending
        option_id = None if decision is ApprovalDecision.CANCEL else self.select_option(options, decision)
        with contextlib.suppress(AcpError):
            await self._send({"id": rpc_id, "result": _outcome(option_id)})
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event. An unknown id is ignored.

        Args:
            request_id: The event's request id.
            answers: Question id to the picked labels or the typed text.

        Returns:
            Whether the CLI got the answers.
        """
        pending = self._inputs.pop(request_id, None)
        if pending is None:
            return False
        rpc_id, respond, _cancel = pending
        try:
            await self._send({"id": rpc_id, "result": respond(answers)})
        except AcpError:
            return False
        return True

    async def steer(self, text: str) -> bool:
        """Add a message to the running turn. ACP has no steer method, so the base flavor cannot.

        Args:
            text: The message.

        Returns:
            ``False``.
        """
        return False

    async def steer_with_prompt(self, text: str) -> bool:
        """Send another ``session/prompt`` into the running turn (T3 ``steersWithPrompt``).

        Args:
            text: The message.

        Returns:
            Whether the running turn took it; see ``steer_taken``.
        """
        if not self._prompting or self._interrupting or self._turn_ended or steer_refused(self._prompt_tasks):
            return False
        if self._plan_turn:
            # A `$name` skill in the message is a prompt of its own, so it needs the plan instructions too.
            self._memory().mode = None
            text = self._wrap_prompt(text, "plan")
        blocks = [{"type": "text", "text": text}]
        self._prompt_tasks.append(asyncio.create_task(self._prompt(blocks)))
        return await steer_taken(self._prompt_tasks)

    async def interrupt(self) -> None:
        """Send ``session/cancel`` and cancel the open permission and input requests, as ACP requires."""
        if self._interrupting:
            return
        self._interrupting = True
        self._commands.stop()
        if not self._prompting:
            return
        pending, self._pending = self._pending, {}
        inputs, self._inputs = self._inputs, {}
        with contextlib.suppress(AcpError):
            for rpc_id, _options in pending.values():
                await self._send({"id": rpc_id, "result": _outcome(None)})
            for rpc_id, _respond, cancel in inputs.values():
                await self._send({"id": rpc_id, "result": cancel})
            await self._send({"method": "session/cancel", "params": {"sessionId": self._session_id}})
        asyncio.get_running_loop().call_later(_CANCEL_GRACE_SECONDS, self._cancel_timeout)

    def _queue_end(self, event: Any) -> None:
        """Queue an event of the turn's end; the turn then takes no steer (T3 refuses a finalized turn).

        Args:
            event: The turn's ``TurnCompleted``, or a ``ToolFinished`` for a tool that the end closes.
        """
        self._turn_ended = True
        self._events.put_nowait(event)

    def _cancel_timeout(self) -> None:
        """End a cancelled turn whose agent never answers the prompt."""
        self._queue_closed_tools("interrupted")
        self._queue_end(TurnCompleted(self._session_id, "interrupted"))

    async def close(self) -> None:
        """Kill the CLI's process group. Safe to call twice."""
        proc, self._proc = self._proc, None
        if proc is not None:
            await stop_cli(proc, _STOP_GRACE_SECONDS)
            # Some CLIs relaunch themselves; the group can outlive its leader.
            kill_tree(proc)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    def supported_modes(self) -> tuple[ChatMode, ...]:
        """Return the chat modes this CLI can run, read after a session opened.

        Returns:
            The modes, strict to free.
        """
        return tuple(ChatMode)

    def _current_model(self) -> str:
        """Return the session's model.

        Returns:
            The model id, or ``""`` when the CLI reports none.
        """
        option = find_config_option(self._config_options, "model")
        current = option.get("currentValue") if option is not None else self._models.get("currentModelId")
        return str(current or "")

    async def _with_efforts(self, models: list[ProviderModel]) -> list[ProviderModel]:
        """Add the chat modes and the thinking levels to the listed models.

        A session reports the levels of its current model only (T3 ``AntigravityDriver.publishCatalog``).

        Args:
            models: The session's models.

        Returns:
            The models. One whose levels are unknown, or not read in time, has none.
        """

        def levels() -> tuple[str, ...]:
            """Read the current model's levels.

            Returns:
                The levels in the CLI's order.
            """
            option = effort_option(self._config_options)
            return tuple(str(value["value"]) for value in _select_values(option)) if option is not None else ()

        first = self._current_model()
        efforts = {first: levels()}
        options = {first: model_options(self._config_options)}
        modes = self.supported_modes()
        if self.probes_model_efforts:
            try:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(_EFFORT_PROBE_SECONDS):
                        for model in models:
                            if model.id == first:
                                continue
                            with contextlib.suppress(AcpError):
                                await self._apply_model(model.id)
                                if self._current_model() == model.id:
                                    efforts[model.id] = levels()
                                    options[model.id] = model_options(self._config_options)
            finally:
                # The CLI can save the last model as its default, also one whose answer never came.
                self.always_set_model = True
                with contextlib.suppress(AcpError, TimeoutError):
                    async with asyncio.timeout(_MODEL_RESTORE_SECONDS):
                        await self._apply_model(first)
        return [
            replace(model, efforts=efforts.get(model.id, ()), modes=modes, options=options.get(model.id, ()))
            for model in models
        ]

    async def list_commands(
        self, folder: Path, account_env: Mapping[str, str] | None = None
    ) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Open a throwaway session in a folder and read the agent's command lists; no prompt goes out.

        Args:
            folder: The folder whose own commands count.
            account_env: The variables of the account, or ``None`` for the first one.

        Yields:
            The commands so far, and whether the list is full; nothing when the agent sent no list in time.
        """
        try:
            await self._start(folder, dict(account_env or {}))
            params = {"cwd": str(folder), "mcpServers": []}
            result = _record(await self._request("session/new", params, self.opening_seconds))
            self._session_id = str(result["sessionId"])
            async for listed in self._commands.follow(_COMMANDS_SECONDS, LIST_READY_SECONDS):
                # An agent that ended is quiet too, and its last list can be a part.
                if listed[1] and self._tasks[0].done():
                    return
                yield listed
        finally:
            await self.close()

    async def list_sessions(self, folder: Path, limit: int) -> list[AcpSession]:
        """Read the agent's own sessions of a folder (T3 ``AcpSessionRuntime.listSessions``).

        Args:
            folder: The project folder.
            limit: The most sessions to return.

        Returns:
            The sessions in the agent's order.

        Raises:
            AcpError: The agent does not start or cannot list its sessions.
        """
        try:
            # The agent can load the MCP servers and hooks of its working folder, so it does not start in the project's.
            with tempfile.TemporaryDirectory(prefix=f"skynet-{self.provider_id}-", ignore_cleanup_errors=True) as empty:
                try:
                    await self._start(Path(empty), {})
                    return await self._list_sessions(folder, limit)
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except OSError as exc:
            raise AcpError(f"the {self.binary} CLI did not start: {exc}") from exc

    async def _list_sessions(self, folder: Path, limit: int) -> list[AcpSession]:
        """Page ``session/list`` on the running agent.

        Args:
            folder: The project folder.
            limit: The most sessions to return.

        Returns:
            The sessions.

        Raises:
            AcpError: The agent cannot list its sessions.
        """
        capabilities = _record(_record(self._init.get("agentCapabilities")).get("sessionCapabilities"))
        if capabilities.get("list") is None:
            raise AcpError("ACP agent does not advertise session/list support", "session/list", _METHOD_NOT_FOUND)
        found: dict[str, AcpSession] = {}
        cursor: str | None = None
        cursors: set[str] = set()
        while len(found) < limit:
            page = _record(
                await self._request(
                    "session/list", {"cwd": str(folder), **({"cursor": cursor} if cursor is not None else {})}
                )
            )
            for row in map(_record, page.get("sessions") or []):
                session_id, cwd = row.get("sessionId"), row.get("cwd")
                # An agent can ignore the filter and list the sessions of every folder.
                if (
                    isinstance(session_id, str)
                    and 0 < len(session_id) <= _MAX_SESSION_ID
                    and (not isinstance(cwd, str) or _same_folder(cwd, folder))
                ):
                    title, updated = row.get("title"), row.get("updatedAt")
                    found[session_id] = AcpSession(
                        session_id,
                        title.strip() if isinstance(title, str) else "",
                        updated if isinstance(updated, str) else None,
                    )
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or cursor in cursors:
                break
            cursors.add(cursor)
        return list(found.values())[:limit]

    async def read_history(self, folder: Path, session_id: str) -> list[tuple[Literal["user", "assistant"], str]]:
        """Read the messages of one session: ``session/load`` replays them; no prompt goes out.

        Args:
            folder: The session's project folder.
            session_id: The agent's session id.

        Returns:
            ``(role, text)`` of each message, oldest first.

        Raises:
            AcpError: The agent does not start or cannot load the session.
        """
        try:
            await self._start(folder, {})
            if _record(self._init.get("agentCapabilities")).get("loadSession") is not True:
                raise AcpError("ACP agent does not advertise session/load support", "session/load", _METHOD_NOT_FOUND)
            self._session_id, self._replaying, self._history = session_id, True, []
            params = {"sessionId": session_id, "cwd": str(folder), "mcpServers": []}
            await self._request("session/load", params, self.opening_seconds)
            return self._history
        except OSError as exc:
            raise AcpError(f"the {self.binary} CLI did not start: {exc}") from exc
        finally:
            await self.close()

    async def list_models(self, account_env: Mapping[str, str] | None = None) -> list[ProviderModel]:
        """Open a throwaway session in a temp folder and read its models.

        Args:
            account_env: The variables of the account, or ``None`` for the first one.

        Returns:
            The models, or ``[]`` when the CLI is missing, signed out or fails.
        """
        try:
            with tempfile.TemporaryDirectory(
                prefix=f"skynet-{self.provider_id}-", ignore_cleanup_errors=True
            ) as folder:
                try:
                    await self._start(Path(folder), dict(account_env or {}))
                    params = {"cwd": folder, "mcpServers": []}
                    result = _record(await self._request("session/new", params, self.opening_seconds))
                    self._session_id = str(result["sessionId"])
                    self._take_session_state(result, True)
                    if self.model_option_arrives_late and find_config_option(self._config_options, "model") is None:
                        with contextlib.suppress(TimeoutError):
                            # Python 3.11's ``wait_for`` loses a cancel that comes together with the option.
                            async with asyncio.timeout(_LATE_MODEL_OPTION_SECONDS):
                                await self._options_changed.wait()
                    return await self._with_efforts(session_models(self._config_options, self._models))
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except AcpError as exc:
            return SignedOutModels() if exc.code == AUTH_REQUIRED else []
        except (OSError, KeyError, TypeError):
            return []


class AcpProviderFactory:
    """The ``PROVIDER`` hooks for one ACP flavor."""

    def __init__(self, session_class: type[AcpChatProvider], label: str) -> None:
        """Bind the factory to a session class.

        Args:
            session_class: The flavor's ``AcpChatProvider`` subclass.
            label: The provider's display name.
        """
        self._session_class = session_class
        self.provider_id = session_class.provider_id
        self.binary = session_class.binary
        self.label = label
        self.capabilities = session_class.capabilities

    def available(self) -> bool:
        """Return whether the CLI binary is on this host.

        Returns:
            Whether the binary was found.
        """
        return find_cli(self.binary) is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return the CLI's models, read from a throwaway session.

        Returns:
            The models, or ``[]``.
        """
        return await self._session_class().list_models()

    async def list_commands(self, env: Mapping[str, str]) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Read the CLI's slash commands, read from a throwaway session in an empty folder.

        An agent can load the MCP servers, hooks and extensions of its folder, so no project's folder goes here.

        Args:
            env: Not used: these CLIs have one account.

        Yields:
            The commands so far, and whether the list is full; nothing when the CLI gave no list.
        """
        with tempfile.TemporaryDirectory(prefix=f"skynet-{self.provider_id}-", ignore_cleanup_errors=True) as empty:
            async with contextlib.aclosing(self._session_class().list_commands(Path(empty))) as lists:
                async for listed in lists:
                    yield listed

    def create(self) -> AcpChatProvider:
        """Return a new session.

        Returns:
            The session.
        """
        return self._session_class()


def run_mcp_bridge() -> None:
    """Relay stdio MCP JSON-RPC to Skynet's Streamable HTTP endpoint (T3 ``AcpMcpStdioBridge``).

    The CLI starts this process for an agent without HTTP MCP. Each stdin line
    is POSTed to the endpoint; JSON and SSE answers go back to stdout, one
    message per line.
    """
    url = os.environ[_BRIDGE_URL_ENV]
    authorization = os.environ.get(_BRIDGE_AUTH_ENV, "")
    state: dict[str, str] = {}
    lock = threading.Lock()
    client = httpx.Client(timeout=httpx.Timeout(30.0, read=None))

    def emit(text: str) -> None:
        """Write one message to the CLI.

        Args:
            text: A JSON-RPC message.
        """
        try:
            message = json.loads(text)
        except ValueError:
            return
        version = _record(_record(message).get("result")).get("protocolVersion")
        if isinstance(version, str):
            state.setdefault("version", version)
        with lock:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    def forward(line: str) -> None:
        """POST one message and relay the answer.

        Args:
            line: The JSON-RPC message from the CLI.
        """
        rpc_id = _record(json.loads(line)).get("id")
        headers = {
            "Authorization": authorization,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **({"Mcp-Session-Id": state["session"]} if "session" in state else {}),
            **({"MCP-Protocol-Version": state["version"]} if "version" in state else {}),
        }
        try:
            with client.stream("POST", url, content=line, headers=headers) as response:
                if response.headers.get("mcp-session-id"):
                    state["session"] = response.headers["mcp-session-id"]
                if response.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        f"HTTP {response.status_code}", request=response.request, response=response
                    )
                if "text/event-stream" in response.headers.get("content-type", ""):
                    data: list[str] = []
                    for raw in response.iter_lines():
                        if raw.startswith("data:"):
                            data.append(raw[5:].lstrip())
                        elif not raw and data:
                            emit("\n".join(data))
                            data = []
                    if data:
                        emit("\n".join(data))
                else:
                    body = response.read().decode()
                    if body.strip():
                        emit(body)
        except httpx.HTTPError as exc:
            if rpc_id is not None:
                emit(json.dumps({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32603, "message": str(exc)}}))

    with ThreadPoolExecutor(max_workers=8) as pool:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = _record(json.loads(line))
            except ValueError:
                continue
            # The session id comes from the initialize answer, so later calls wait for it.
            if message.get("method") == "initialize":
                forward(line)
            else:
                pool.submit(forward, line)


if __name__ == "__main__" and sys.argv[1:] == ["mcp-bridge"]:
    run_mcp_bridge()
