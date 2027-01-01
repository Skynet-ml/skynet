"""Run a Mac app chat on the user's own ``opencode`` CLI through ``opencode serve``, as T3 Code does.

Ported from T3 Code: ``packages/provider-opencode/src/server/OpenCodeRuntime.ts``
(``startServerAttempt``, ``createOpenCodeSdkClient``, ``toOpenCodePermissionReply``,
``parseOpenCodeModelSlug``), ``adapter.ts`` (``openCodeRuntimePermissionRules``,
``openCodePermissionRequestKind``, the ``t3-code`` MCP add, the session event
handlers, ``turnPromptOptions``, ``steerTurn``, the fork and rewind boundary,
``emitTodo``, ``requestQuestions`` and ``openCodeContextUsage``),
``toolItems.ts`` (``openCodeToolProjectionKind``, the file-change and command
items) and ``status.ts`` (``flattenOpenCodeModels``).

Each session starts its own ``opencode serve`` on a free loopback port with a
random password, so no other local process can drive it. The CLI keeps its
native tools and permission engine and reads its own sign-in. Skynet's MCP
server joins that one server process through ``POST /mcp``, so the user's
OpenCode config files never change.

When the user set a server URL, the session joins that server and starts none.
Other clients share it, so it gets no Skynet MCP server, as in T3 Code.

OpenCode 2 has other routes and events. The session asks the running server
which API it has, and ``opencode_v2`` translates for OpenCode 2.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import secrets
import socket
import tempfile
import time
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

import httpx

from core.async_tasks import log_failure
from core.local import cli_settings, tool_images
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import (
    LIST_READ_SECONDS,
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    BackgroundOutcome,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    Notice,
    PlanStep,
    PlanUpdated,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    SessionTitled,
    SignedOutModels,
    SubagentOutcome,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    max_selections,
)
from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.local.chat_providers.opencode_v2 import EVENTS_PATH, OpenCodeV2
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_accounts import listing_env
from core.local.cli_commands import CliCommand, clean, is_path, resolve_command, split_command
from core.local.cli_probe import cli_env
from core.local.project_commands import read_project_commands
from core.platform_compat import new_group_kwargs

PROVIDER_ID = "opencode"
_HOSTNAME = "127.0.0.1"
_USERNAME = "opencode"
# T3's DEFAULT_OPENCODE_SERVER_TIMEOUT_MS.
_START_TIMEOUT_SECONDS = 30.0
_REQUEST_TIMEOUT_SECONDS = 30.0
# T3 aborts with a 10 s budget.
_ABORT_TIMEOUT_SECONDS = 10.0
_T = TypeVar("_T")
# The variant names that are effort levels, lowest first.
_EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
# OpenCode's names for a used-up plan. The other rate limits have other names, and pass after a short time.
_USAGE_LIMITS = frozenset(
    {
        "provider.go-limit",
        "provider.free-limit",
        "provider.chatgpt-limit",
        "provider.chatgpt-workspace-limit",
    }
)
# The actions that OpenCode 1 offers with the retry of a used-up plan (T3 ``openCodeRetryFailure``).
_LIMIT_ACTIONS = frozenset({"account_rate_limit", "free_tier_limit"})
# The texts for a used-up plan. T3 also takes "rate limit", "too many requests" and "quota" here. Those also
# name a short limit, and OpenCode's own retry passes that one.
_LIMIT_TEXT = re.compile(
    r"^You've hit your [^\n·]*\blimit\b|\busage[ _]limit|\busage exceeded\b|\bfree messages\b", re.IGNORECASE
)
_LIMIT_RESET = re.compile(r"\bResets at (\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d))\.?\s*$", re.IGNORECASE)
# The ChatGPT service puts the reset of a used-up plan in the body, as epoch seconds (T3 ``usageLimitResetAt``).
_BODY_RESET = re.compile(r"\"resets_at\"\s*:\s*(\d+)")
# Both server versions compact by a request, and no command list has it.
_COMPACT = "compact"
# The names that OpenCode 2 lists before it loads the user's config, and Skynet's own one.
_BUILT_IN = frozenset({"init", "review", "goal", _COMPACT})
_STOP_GRACE_SECONDS = 1.0
_NOTE_HEAD = "This note from Skynet belongs to the user's next command, "
_OUTPUT_TAIL = 4000
# How long a quiet OpenCode 2 turn waits before it asks again whether the reply is complete.
_SETTLE_SECONDS = 1.0
# How often the watcher of a kept server checks that the process lives.
_EXIT_POLL_SECONDS = 5.0
_LISTENING = re.compile(r"server listening on\s+(https?://\S+)", re.IGNORECASE)
_ALWAYS_ALLOWED = ("question", "read", "glob", "grep", "lsp", "todowrite", "task", "skill")
_RESTRICTED = ("bash", "edit", "webfetch", "websearch", "codesearch", "external_directory", "doom_loop")
_FILE_CHANGE = {"edit", "write", "patch", "apply_patch"}
_FILE_READ = {"read", "glob", "grep", "lsp", "external_directory"}
_CODE_MODE_FLAG = "full_codemode"
# T3: "OpenCode 1.x keeps an 'always' reply for every session of the project",
# so accept-for-session answers "once" like accept.
_REPLIES = {
    ApprovalDecision.ACCEPT: "once",
    ApprovalDecision.ACCEPT_FOR_SESSION: "once",
    ApprovalDecision.DECLINE: "reject",
    ApprovalDecision.CANCEL: "reject",
}
# T3 OpenCodeRuntime: OpenCode inlines only these MIME types; others reach APIs that reject them.
_NATIVE_IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_NATIVE_FILE_MAX_BYTES = 20 * 1024 * 1024
_TODO_STATUS: dict[str, Literal["pending", "in_progress", "completed"]] = {
    "completed": "completed",
    "in_progress": "in_progress",
}
_FILE_STATUS: dict[str, Literal["add", "modify", "delete", "move"]] = {
    "add": "add",
    "added": "add",
    "create": "add",
    "delete": "delete",
    "deleted": "delete",
    "move": "move",
}
_EOF = object()
# OpenCode's own names for a session until it writes a title.
_DEFAULT_TITLE = re.compile(r"(?:New|Child) session - \d{4}-\d\d-\d\dT")
# From this version on, a subagent keeps the denials of its parent session.
_SUBAGENT_RULES_VERSION = (1, 14, 33)


class OpenCodeError(RuntimeError):
    """The OpenCode server did not start or did not answer."""


class OpenCodeResumeError(OpenCodeError):
    """The OpenCode server could not resume, fork or roll back the session."""


def _session_rules(session: Any) -> list[dict[str, Any]]:
    """Read the permission rules of a session.

    Args:
        session: The server's answer.

    Returns:
        The rules, oldest first; none when the session has none.
    """
    rules = session.get("permission") if isinstance(session, dict) else None
    return [rule for rule in rules if isinstance(rule, dict)] if isinstance(rules, list) else []


def _rule(permission: str, action: str, pattern: str = "*") -> dict[str, str]:
    """Build one OpenCode permission rule.

    Args:
        permission: The permission name.
        action: ``allow``, ``ask`` or ``deny``.
        pattern: The pattern the rule matches.

    Returns:
        The rule.
    """
    return {"permission": permission, "pattern": pattern, "action": action}


def permission_rules(mode: ChatMode) -> list[dict[str, str]]:
    """Return the session's permission rules for a mode (T3 ``openCodeRuntimePermissionRules``).

    OpenCode applies the last matching rule, so later rules win.

    Args:
        mode: The runtime mode.

    Returns:
        The rule list for ``POST /session`` and ``PATCH /session/{id}``.
    """
    if mode is ChatMode.FULL_ACCESS:
        return [_rule("*", "allow"), _rule("external_directory", "allow")]
    rules = [_rule("*", "deny"), *(_rule(name, "deny") for name in _RESTRICTED)]
    rules += [_rule("*", "ask"), *(_rule(name, "ask") for name in _RESTRICTED)]
    rules += [_rule(name, "allow") for name in _ALWAYS_ALLOWED]
    rules += [_rule("read", "ask", "*.env"), _rule("read", "ask", "*.env.*"), _rule("read", "allow", "*.env.example")]
    if mode is ChatMode.AUTO_ACCEPT_EDITS:
        rules.append(_rule("edit", "allow"))
    return rules


def plan_rules(mode: ChatMode, subagents: str = "*") -> list[dict[str, str]]:
    """Return a plan turn's permission rules.

    OpenCode reads the session's rules after the plan agent's own, so an allow of the mode would let the
    plan agent change files. The denials at the end stop that.

    Args:
        mode: The runtime mode.
        subagents: The subagents that the turn must not start. OpenCode 1 before 1.14.33 gives a subagent no
            rule of its parent, so there each one could change files.

    Returns:
        The rule list.
    """
    return [*permission_rules(mode), _rule("edit", "deny"), _rule("task", "deny", subagents)]


def approval_kind(permission: str, tool_name: str = "") -> ApprovalKind:
    """Classify a permission request (T3 ``openCodePermissionRequestKind``).

    Args:
        permission: The request's permission name.
        tool_name: The tool that asked, when known.

    Returns:
        The approval kind.
    """
    name = permission.lower()
    tool = tool_name.lower()
    if name in _FILE_CHANGE or tool in _FILE_CHANGE:
        return "file_change"
    if name in _FILE_READ or tool == "read" or any(word in tool for word in ("glob", "grep", "search")):
        return "file_read"
    return "command"


def _variants(names: Iterable[Any]) -> tuple[str, ...]:
    """Return a model's variants that are effort levels, lowest first.

    Args:
        names: The variant ids that OpenCode reports.

    Returns:
        The levels; a variant of another name, such as ``thinking``, is left out.
    """
    offered = set(names)
    return tuple(level for level in _EFFORT_LEVELS if level in offered)


def split_model(model: str) -> dict[str, str]:
    """Split ``providerID/modelID`` at the first slash (T3 ``parseOpenCodeModelSlug``).

    Args:
        model: The provider-local model id.

    Returns:
        The ``model`` field of a prompt.

    Raises:
        OpenCodeError: When the id has no provider part.
    """
    provider_id, _, model_id = model.partition("/")
    if not provider_id or not model_id:
        raise OpenCodeError(f"the OpenCode model {model!r} is not providerID/modelID")
    return {"providerID": provider_id, "modelID": model_id}


def tool_kind(tool: str, mcp_name: str = "") -> ToolKind:
    """Classify a tool as T3's ``openCodeToolProjectionKind`` does.

    Args:
        tool: The OpenCode tool name.
        mcp_name: Skynet's MCP server name; OpenCode names its tools ``<server>_<tool>``.

    Returns:
        The tool kind.
    """
    name = tool.lower()
    if tool.startswith("mcp__") or (mcp_name and tool.startswith(f"{mcp_name}_")):
        return "mcp_tool"
    if name in ("task", "subagent"):
        return "subagent"
    if name == "todowrite":
        return "other"
    if "bash" in name or "shell" in name:
        return "command"
    if any(word in name for word in ("edit", "write", "patch")):
        return "file_change"
    if "web" in name or name in ("codesearch", "code_search"):
        return "web_search"
    if name == "read" or any(word in name for word in ("glob", "grep", "search", "lsp")):
        return "file_read"
    return "other"


def question_id(index: int, question: dict[str, Any]) -> str:
    """Return T3's stable id for one OpenCode question (``openCodeQuestionId``).

    Args:
        index: The question's position.
        question: The OpenCode ``QuestionInfo``.

    Returns:
        The question id.
    """
    header = re.sub(r"[^a-z0-9_-]+", "-", str(question.get("header") or "").strip().lower())
    return f"question-{index}-{header}" if header else f"question-{index}"


def file_parts(attachments: tuple[Attachment, ...]) -> list[dict[str, str]]:
    """Turn attachments into OpenCode file parts (T3 ``toOpenCodeFileParts``).

    T3 skips the MIME types OpenCode cannot inline and files over 20 MB.

    Args:
        attachments: The turn's files.

    Returns:
        The file parts.
    """
    parts = []
    for attachment in attachments:
        mime = attachment.mime_type.strip().lower()
        if mime not in _NATIVE_IMAGE_MIMES and mime not in ("text/plain", "application/pdf"):
            continue
        try:
            if attachment.path.stat().st_size > _NATIVE_FILE_MAX_BYTES:
                continue
        except OSError:
            continue
        url = attachment.path.resolve().as_uri()
        parts.append({"type": "file", "mime": attachment.mime_type, "filename": attachment.name, "url": url})
    return parts


def file_changes(tool: str, tool_input: dict[str, Any], metadata: dict[str, Any]) -> tuple[FileChange, ...]:
    """Read the files a file-change tool touched (T3 ``openCodeToolTurnItem`` ``file_change``).

    Args:
        tool: The tool name.
        tool_input: The tool's input.
        metadata: The completed tool's metadata.

    Returns:
        The file changes.
    """
    files = [file for file in metadata.get("files") or [] if isinstance(file, dict)]
    changes = []
    for file in files:
        source = str(file.get("filePath") or file.get("file") or "").strip()
        # T3 `patchChanges`: a moved file reports its new path, with the source as oldPath.
        moved = str(file.get("movePath") or "").strip()
        path = moved or source
        if path:
            change = _FILE_STATUS.get(str(file.get("type") or file.get("status") or ""), "modify")
            diff = str(file.get("patch") or file.get("diff") or "")
            changes.append(FileChange(path, change, diff, old_path=source if moved else ""))
    if changes:
        return tuple(changes)
    path = str(tool_input.get("filePath") or tool_input.get("path") or tool_input.get("file") or "").strip()
    if not path:
        return ()
    change = "add" if tool.lower() == "write" and metadata.get("exists") is False else "modify"
    return (FileChange(path, change, str(metadata.get("diff") or metadata.get("patch") or "")),)


def opencode_env(password: str, extra: dict[str, str] | None = None, *, code_mode: bool = False) -> dict[str, str]:
    """Return the environment of one ``opencode serve`` process.

    Args:
        password: The server's basic-auth password.
        extra: Allow-listed variables from the caller.
        code_mode: Whether to add OpenCode's code mode to the flags that the environment already has.

    Returns:
        The environment.
    """
    env = {**cli_env(), **windows_env(), **cli_settings.user_env(PROVIDER_ID), "PATH": search_path(), **(extra or {})}
    env["OPENCODE_SERVER_PASSWORD"] = password
    env.setdefault("OPENCODE_CONFIG_CONTENT", "{}")
    if code_mode:
        flags = [flag for flag in env.get("OPENCODE_FLAGS", "").split(",") if flag]
        env["OPENCODE_FLAGS"] = ",".join(dict.fromkeys([*flags, _CODE_MODE_FLAG]))
    return env


def _free_port() -> int:
    """Ask the OS for a free loopback port.

    Returns:
        The port.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((_HOSTNAME, 0))
        return int(sock.getsockname()[1])


def _scoped_call(call: dict[str, Any]) -> str:
    """Name a tool call for the whole chat, because a model can use a call id again in a later message.

    Args:
        call: A tool part, or the ``tool`` of a permission request. OpenCode 2 and code mode calls come here with
            a scoped ``callID`` and no ``messageID``.

    Returns:
        The call id.
    """
    call_id = str(call.get("callID"))
    return f"{call['messageID']}:{call_id}" if call.get("messageID") else call_id


def _typed_user_message(entry: Any) -> bool:
    """Tell a turn the user typed from the user-role messages OpenCode adds itself.

    A compaction request carries a ``compaction`` part, and the follow-up after an auto
    compaction holds only synthetic text (T3 ``isOpenCodeCompaction``).

    Args:
        entry: One entry of ``GET /session/{id}/message``.

    Returns:
        Whether the entry is a user turn that a rewind counts.
    """
    if not isinstance(entry, dict) or (entry.get("info") or {}).get("role") != "user":
        return False
    parts = [part for part in entry.get("parts") or [] if isinstance(part, dict)]
    if any(part.get("type") == "compaction" for part in parts):
        return False
    return not parts or any(part.get("type") != "text" or not part.get("synthetic") for part in parts)


def _is_note(entry: Any) -> bool:
    """Tell whether a stored message is Skynet's note for the command after it.

    Args:
        entry: One entry of ``GET /session/{id}/message``.

    Returns:
        Whether it is such a note.
    """
    parts = entry.get("parts") if isinstance(entry, dict) else None
    return bool(parts) and str(parts[0].get("text") or "").startswith(_NOTE_HEAD)


def _error_message(error: Any) -> str:
    """Read a readable message from an OpenCode error (T3 ``openCodeErrorMessage``).

    Args:
        error: The ``error`` field of ``session.error``.

    Returns:
        The message.
    """
    if not isinstance(error, dict):
        return "OpenCode session failed without an error payload."
    data = value if isinstance(value := error.get("data"), dict) else {}
    return str(data.get("message") or error.get("name") or "OpenCode session failed")


def _usage_limit(error: Mapping[str, Any], message: str, window: str) -> UsageLimitReached | None:
    """Tell a used-up plan from another error or a short rate limit.

    Args:
        error: OpenCode's error, or the retry status that has it.
        message: OpenCode's text.
        window: The turn's model provider. One OpenCode account holds a sign-in per provider, so the others still work.

    Returns:
        The limit, with its reset when OpenCode gives one, or ``None`` for another error.
    """
    body_reset = _BODY_RESET.search(str(error.get("body") or ""))
    if not (
        _USAGE_LIMITS & {error.get("name"), error.get("type")}
        # OpenCode 2 uses this type for an empty balance too, with status 402 (T3 ``isUsageLimit``).
        or (error.get("type") == "provider.quota" and error.get("status") != 402)
        or (error.get("action") or {}).get("reason") in _LIMIT_ACTIONS
        or body_reset
        or _LIMIT_TEXT.search(message)
    ):
        return None
    if body_reset:
        return UsageLimitReached(float(body_reset[1]), window)
    resets_at = None
    if (text_reset := _LIMIT_RESET.search(message)) is not None:
        with contextlib.suppress(ValueError):
            resets_at = datetime.fromisoformat(text_reset[1]).timestamp()
    return UsageLimitReached(resets_at, window)


def _kept_key(config: SessionConfig) -> tuple[Any, ...]:
    """Name what a turn must share with a kept server to run on it.

    A running subagent keeps the rules it started with, so the chat mode is part of it.

    Args:
        config: The session config.

    Returns:
        The key. It never holds the MCP token, which is new for each turn.
    """
    env = tuple(sorted(config.env.items()))
    modes = (config.mode, config.interaction_mode, config.tools, config.code_mode)
    return (str(config.cwd), env, str(config.launcher or ""), *modes, config.mcp.name)


def _refuse_page(response: httpx.Response) -> None:
    """Refuse OpenCode's web page, which it serves with status 200 on a route that it does not have.

    Args:
        response: The server's answer.

    Raises:
        OpenCodeError: When the answer is a web page.
    """
    if response.headers.get("content-type", "").startswith("text/html"):
        path = response.request.url.path
        raise OpenCodeError(f"OpenCode answered {path} with a web page, so Skynet does not support this version")


@dataclass(kw_only=True, eq=False)
class _KeptOpenCode(kept_clis.KeptCli):
    """An ``opencode serve`` that stays up for the work its turn left running."""

    session: OpenCodeSession

    async def shut(self) -> None:
        """End the server."""
        await self.session.shut()

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Stop one background command or subagent.

        Args:
            task_id: The work's id in OpenCode.

        Returns:
            How it ended, or ``None`` when no end came in time.
        """
        return await self.session.stop_work(task_id)


class OpenCodeSession:
    """One chat turn on a private ``opencode serve``. See ``base.ChatProvider``."""

    provider_id = PROVIDER_ID

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; the server starts on the first turn.

        Args:
            binary: The ``opencode`` binary; ``None`` finds it on this host.
        """
        self._binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._output = bytearray()
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._session_id: str | None = None
        self._sessions: set[str] = set()
        self._roles: dict[str, str] = {}
        self._parts: dict[str, dict[str, Any]] = {}
        self._emitted: dict[str, int] = {}
        self._tools: dict[str, str] = {}
        self._started_tools: set[str] = set()
        self._pending: set[str] = set()
        self._questions: dict[str, list[dict[str, Any]]] = {}
        self._task_by_child: dict[str, str] = {}
        self._tool_output: dict[str, int] = {}
        # OpenCode can run scripts by itself; with Skynet's switch off they keep their plain row.
        self._code_mode = False
        # The calls of each running code mode script that have no end yet.
        self._script_calls: dict[str, set[str]] = {}
        self._script_calls_done: set[str] = set()
        self._steps: set[str] = set()
        self._prompt: dict[str, Any] = {}
        self._mcp_name = ""
        self._context_window: int | None = None
        self._busy = False
        self._compacting = False
        self._interrupted = False
        # Wakes a wait inside the turn; ``_interrupted`` alone is only read between two steps.
        self._stopped = asyncio.Event()
        # Whether the server listed a command of its own.
        self._has_commands = False
        self._title = ""
        # Set when the server is OpenCode 2; OpenCode 1 has other routes.
        self._v2: OpenCodeV2 | None = None
        # Set when the user runs the server; it outlives the turn and other clients use it.
        self._external = False
        # Set when the server is one turn of an optimization run, which must leave no session in the user's list.
        self._discard = False
        self._no_tools = False
        # The run state of each OpenCode 1 subagent session, and the call of each one that runs in the background.
        self._child_states: dict[str, str] = {}
        self._background: dict[str, str] = {}
        # Waiting stops, by the call that started the work.
        self._stops: dict[str, asyncio.Future[str]] = {}
        # The kept session that runs this turn in the place of this one.
        self._inner: OpenCodeSession | None = None
        self._config: SessionConfig | None = None
        self._account = ""
        self._sign_outs = 0
        # Whether the turn came to its normal end.
        self._finished = False
        self._parked = False
        # The background work of earlier turns; no row of this turn shows it.
        self._carried: set[str] = set()
        # The prompt options of the last turn, for a turn that OpenCode begins by itself.
        self._last_prompt: dict[str, Any] = {}
        # Requests to the user that came between turns.
        self._late: list[ProviderEvent] = []

    async def _start(
        self, cwd: Path, extra_env: dict[str, str], *, code_mode: bool = False, launcher: Path | None = None
    ) -> None:
        """Join the user's server, or start ``opencode serve`` and wait until it listens (T3 ``startServerAttempt``).

        Args:
            cwd: The server's working folder.
            extra_env: Allow-listed variables from the caller.
            code_mode: Whether this server runs with OpenCode's code mode.
            launcher: The program to start in the place of ``opencode``, also when the user runs a server.

        Raises:
            OpenCodeError: When the binary is missing or the server does not start.
        """
        self._discard = launcher is not None
        # The user's own server has the sign-in of its own data folder, so an added account needs its own server.
        own = launcher or "XDG_DATA_HOME" in (extra_env or {})
        server_url = None if own else cli_settings.value_for(PROVIDER_ID, "serverUrl")
        if server_url:
            self._external = True
            user_password = await asyncio.to_thread(cli_settings.secret_for, PROVIDER_ID, "serverPassword")
            await self._connect(server_url.rstrip("/"), user_password, cwd)
            return
        binary = str(launcher) if launcher else self._binary or find_cli("opencode")
        if binary is None:
            raise OpenCodeError("the opencode CLI is not installed")
        password = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        started = time.monotonic()
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            "serve",
            f"--hostname={_HOSTNAME}",
            f"--port={_free_port()}",
            cwd=str(cwd),
            env=opencode_env(password, extra_env, code_mode=code_mode),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
        )
        record_cli(self._proc)
        ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._tasks = [
            asyncio.create_task(self._read_output(self._proc.stdout, ready)),
            asyncio.create_task(self._read_output(self._proc.stderr, None)),
        ]
        try:
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the URL.
            async with asyncio.timeout(_START_TIMEOUT_SECONDS):
                url = await ready
        except TimeoutError as exc:
            raise OpenCodeError(self._failure("opencode serve did not start in time")) from exc
        await self._connect(url, password, cwd, started)

    async def _connect(self, url: str, password: str | None, cwd: Path, started: float | None = None) -> None:
        """Open the client and ask the server which API it has.

        Args:
            url: The server's URL.
            password: Its basic-auth password; ``None`` when it has none.
            cwd: The chat's folder.
            started: The ``time.monotonic()`` of the server's start, or ``None`` for the user's own server.
        """
        self._client = httpx.AsyncClient(
            base_url=url,
            auth=(_USERNAME, password) if password else None,
            params={"directory": str(cwd)},
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
        # OpenCode 1 answers this route with its web page.
        with contextlib.suppress(OpenCodeError):
            info = await self._call("GET", "/api/info")
            if isinstance(info, dict) and info.get("version"):
                self._client.params = httpx.QueryParams({"location[directory]": str(cwd)})
                self._v2 = OpenCodeV2(self._call, self._code_mode, started)

    async def _read_output(self, stream: asyncio.StreamReader | None, ready: asyncio.Future[str] | None) -> None:
        """Keep the output tail and resolve ``ready`` with the server URL.

        Args:
            stream: The process's stdout or stderr.
            ready: The future to resolve from the listening line, or ``None``.
        """
        if stream is None:
            return
        async for line in stream:
            self._output += line
            del self._output[:-_OUTPUT_TAIL]
            match = _LISTENING.search(line.decode(errors="replace"))
            if ready is not None and match and not ready.done():
                ready.set_result(match.group(1).rstrip("/"))
        if ready is not None and not ready.done():
            ready.set_exception(OpenCodeError(self._failure("opencode serve exited before it listened")))

    def _failure(self, reason: str) -> str:
        """Add the last output line to a failure reason.

        Args:
            reason: The failure.

        Returns:
            The reason, with the last server output line when there is one.
        """
        tail = self._output.decode(errors="replace").strip().splitlines()
        return f"{reason}: {tail[-1]}" if tail else reason

    async def _call(
        self, method: str, path: str, body: Any = None, *, wait: bool = False, query: dict[str, Any] | None = None
    ) -> Any:
        """Send one request to the server.

        Args:
            method: The HTTP method.
            path: The route.
            body: The JSON body, if any.
            wait: Wait with no time limit, for a route that answers only when the turn ends.
            query: More query parameters, if any.

        Returns:
            The JSON answer, or ``None`` for an empty answer.

        Raises:
            OpenCodeError: When the server is gone, or answers with an error, its web page or no JSON.
        """
        if self._client is None:
            raise OpenCodeError("the OpenCode server is not running")
        try:
            if wait:
                response = await self._client.request(method, path, json=body, params=query, timeout=None)
            else:
                response = await self._client.request(method, path, json=body, params=query)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            # A timeout has no text of its own.
            raise OpenCodeError(f"{method} {path} failed: {str(exc) or type(exc).__name__}") from exc
        _refuse_page(response)
        try:
            return response.json() if response.content else None
        except ValueError as exc:
            raise OpenCodeError(f"{method} {path} failed: the answer is not JSON") from exc

    async def _read_events(self, connected: asyncio.Future[None]) -> None:
        """Read the server's event stream into the queue.

        Args:
            connected: Resolved when the stream is open, so no turn event is lost.
        """
        assert self._client is not None
        try:
            path = EVENTS_PATH if self._v2 else "/event"
            async with self._client.stream("GET", path, timeout=None) as response:
                response.raise_for_status()
                _refuse_page(response)
                if not connected.done():
                    connected.set_result(None)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    with contextlib.suppress(ValueError):
                        event = json.loads(line[5:])
                        if isinstance(event, dict):
                            self._events.put_nowait(event)
        except (httpx.HTTPError, OpenCodeError) as exc:
            if not connected.done():
                connected.set_exception(OpenCodeError(f"the OpenCode event stream failed: {exc}"))
        finally:
            self._events.put_nowait(_EOF)

    async def _open_session(self, config: SessionConfig) -> None:
        """Add Skynet's MCP server to Skynet's own server, and create, fork or update the OpenCode session.

        Args:
            config: The session config.
        """
        mcp = {"type": "remote", "url": config.mcp.url, "headers": config.mcp.headers(), "oauth": False}
        if self._external:
            # Every client of a shared server could call Skynet's tools with this chat's token.
            pass
        elif self._v2:
            await self._v2.add_mcp(config.mcp.name, mcp)
        else:
            await self._call("POST", "/mcp", {"name": config.mcp.name, "config": mcp})
        self._no_tools = not config.tools
        rules = permission_rules(config.mode)
        if self._no_tools:
            # T3 text generation: this one rule gives a session with no tools. In OpenCode 2 it asks, and ``respond``
            # refuses, because the free models do not start with a denied read or shell tool.
            rules = [_rule("*", "ask" if self._v2 else "deny")]
        elif config.interaction_mode == "plan":
            rules = plan_rules(config.mode, await self._plan_denied_subagents())
        if self._v2 and not self._external and not self._no_tools:
            # As in T3 ``sessionRules``: OpenCode 2's own browser tools need its desktop app, which this server never has.
            rules = [*rules, _rule("browser", "deny")]
        session_id = config.resume_id
        if session_id:
            try:
                if config.fork or config.rollback_turns > 0:
                    session_id = await self._fork(session_id, config.rollback_turns)
                if self._v2:
                    await self._v2.resume(session_id, rules)
                else:
                    session_id = await self._resume(session_id, rules)
            except OpenCodeError as exc:
                raise OpenCodeResumeError(str(exc)) from exc
            self._session_id = session_id
        elif self._v2:
            self._session_id = await self._v2.create(str(config.cwd), rules)
        else:
            session = await self._call("POST", "/session", {"permission": rules})
            self._session_id = str(session["id"])
        # A kept server's subagents stay part of the chat.
        self._sessions.add(self._session_id)

    async def _plan_denied_subagents(self) -> str:
        """Find the subagents that a plan turn must not start.

        OpenCode's own plan agent denies only ``general``. The rules of the mode come after that denial, so the
        session repeats it.

        Returns:
            The pattern for ``plan_rules``.
        """
        if self._v2:
            return "general"
        try:
            health = await self._call("GET", "/global/health")
        except OpenCodeError:
            return "*"
        version = re.match(r"(\d+)\.(\d+)\.(\d+)", str(health.get("version")) if isinstance(health, dict) else "")
        return "general" if version and tuple(map(int, version.groups())) >= _SUBAGENT_RULES_VERSION else "*"

    async def _resume(self, session_id: str, rules: list[dict[str, str]]) -> str:
        """Give a session the turn's rules.

        OpenCode 1 adds new rules to the stored ones, and a subagent takes each stored denial, whatever comes
        after it. So a denial that this turn does not have, such as one of a plan turn, needs a copy of the
        session: a copy has all messages and no rules.

        Args:
            session_id: The session.
            rules: The turn's rules.

        Returns:
            The id of the session with the rules.

        Raises:
            OpenCodeError: When the server does not take the rules, as OpenCode before 1.14.
        """
        stored = _session_rules(await self._call("GET", f"/session/{session_id}"))
        if any(rule.get("action") == "deny" and rule not in rules for rule in stored):
            session_id = await self._fork(session_id, 0)
        stored = _session_rules(await self._call("PATCH", f"/session/{session_id}", {"permission": rules}))
        if stored[-len(rules) :] != rules:
            raise OpenCodeError("this OpenCode version cannot change the permissions of a session")
        return session_id

    async def _fork(self, session_id: str, rollback_turns: int) -> str:
        """Fork a session, cut before the last ``rollback_turns`` user turns (T3's fork and rewind).

        T3 rewinds an OpenCode thread by forking it at the boundary message, so the
        old session stays as it is.

        Args:
            session_id: The session to copy.
            rollback_turns: How many of the last user turns to leave out.

        Returns:
            The new session's id.

        Raises:
            OpenCodeError: When the boundary message is gone.
        """
        if self._v2:
            try:
                return await self._v2.fork(session_id, rollback_turns)
            except ValueError as exc:
                raise OpenCodeError(str(exc)) from exc
        body: dict[str, Any] = {}
        if rollback_turns > 0:
            messages = await self._call("GET", f"/session/{session_id}/message") or []
            users = [index for index, entry in enumerate(messages) if _typed_user_message(entry)]
            if len(users) < rollback_turns:
                raise OpenCodeError("The OpenCode fork or rewind boundary is no longer available.")
            index = users[-rollback_turns]
            # A command's note goes with it, or a later turn would read the tags again.
            while index and _is_note(messages[index - 1]):
                index -= 1
            body["messageID"] = str(messages[index]["info"]["id"])
        fork = await self._call("POST", f"/session/{session_id}/fork", body)
        return str(fork["id"])

    async def _read_catalog_model(self, model: dict[str, str], variant: str) -> dict[str, Any] | None:
        """Read the model's catalog entry from ``GET /provider`` (T3 ``readOpenCodeCatalogModel``).

        Args:
            model: The prompt's ``providerID`` and ``modelID``.
            variant: The effort that the user chose, or ``""``.

        Returns:
            The model entry, or ``None`` when the read fails, the user stops the turn or the model is unknown.
        """
        try:
            async with asyncio.timeout(_ABORT_TIMEOUT_SECONDS):
                if self._v2:
                    return await self._until_stopped(self._v2.catalog_model(model, variant))
                listing = await self._until_stopped(self._call("GET", "/provider"))
        except (OpenCodeError, TimeoutError):
            return None
        for provider in (listing or {}).get("all") or []:
            if provider.get("id") == model["providerID"]:
                entry = (provider.get("models") or {}).get(model["modelID"])
                return entry if isinstance(entry, dict) else None
        return None

    async def _prompt_options(self, config: SessionConfig, model: dict[str, str]) -> dict[str, Any]:
        """Build the options every prompt of the turn repeats (T3 ``turnPromptOptions``).

        Args:
            config: The session config.
            model: The prompt's model.

        Returns:
            The ``model``, ``agent``, ``variant`` and ``system`` fields.
        """
        options: dict[str, Any] = {"model": model}
        if config.interaction_mode == "plan":
            options["agent"] = "plan"
        entry = await self._read_catalog_model(model, config.options.effort or "")
        limit = (entry or {}).get("limit") or {}
        self._context_window = limit.get("input") or limit.get("context") or None
        variant = config.options.effort
        # T3 drops a variant only when the catalog confirms the model lacks it. Few models have ``ultra``, so an
        # unknown model does not get it.
        known = entry.get("variants") or {} if entry is not None else None
        if variant and (variant in known if known is not None else variant != "ultra"):
            options["variant"] = variant
        if config.system_prompt:
            options["system"] = config.system_prompt
        if self._v2:
            await self._v2.configure(options)
        return options

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message with ``prompt_async`` and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        session_id = config.resume_id
        entry = kept_clis.kept.get(session_id) if session_id else None
        kept = entry if isinstance(entry, _KeptOpenCode) else None
        same_loop = kept is not None and kept.loop is asyncio.get_running_loop()
        if config.wake and (kept is None or not kept.woke or not same_loop):
            yield TurnCompleted(session_id, "error", "The background work ended.", resume_failed=True)
            return
        if kept is None or session_id is None or config.fork:
            turn = self._new_turn(config, prompt)
        else:
            del kept_clis.kept[session_id]
            reason = None
            if config.rollback_turns > 0:
                reason = kept_clis.LOST_CHAT_REWOUND
            elif not config.wake and kept.key != _kept_key(config):
                reason = kept_clis.LOST_SETTINGS_CHANGED
            elif kept.proc.returncode is not None or not same_loop:
                reason = kept_clis.LOST_CLI_CLOSED
            if reason:
                await kept_clis.end(kept)
                for lost in kept.lost(reason):
                    yield lost
                turn = self._new_turn(config, prompt)
            else:
                kept_clis.release(kept)
                self._inner = kept.session
                if self._interrupted:
                    self._inner._interrupted = True
                    self._inner._stopped.set()
                turn = self._inner._wake_turn(config) if config.wake else self._inner._new_turn(config, prompt)
        async with contextlib.aclosing(turn):
            async for event in turn:
                yield event

    async def _wake_turn(self, config: SessionConfig) -> AsyncGenerator[ProviderEvent]:
        """Stream a turn that the kept OpenCode began by itself, or a request of its background work.

        Args:
            config: The session config.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._begin(config)
        self._prompt = self._last_prompt
        late, self._late = self._late, []
        for event in late:
            yield event
        async with contextlib.aclosing(self._stream(config)) as turn:
            async for event in turn:
                yield event

    def _begin(self, config: SessionConfig) -> None:
        """Take the state of a new turn, also on a kept server.

        Args:
            config: The session config.
        """
        self._config = config
        self._finished = self._parked = False
        self._carried = set(self._open_work().values())
        self._account = kept_clis.account_folder(PROVIDER_ID, config.env)
        self._sign_outs = kept_clis.login_count(PROVIDER_ID, self._account)
        self._mcp_name = config.mcp.name
        self._code_mode = config.code_mode

    async def _catch_up(self) -> list[ProviderEvent]:
        """Read what the kept OpenCode did since its watcher stopped.

        Returns:
            The events for the next turn. The end of OpenCode's own turn is not the end of the next one.
        """
        out, self._late = self._late, []
        while not self._events.empty():
            event = self._events.get_nowait()
            if event is _EOF:
                raise OpenCodeError("the OpenCode server stopped")
            for each in await self._translated(event):
                for mapped in await self._handle(each):
                    if isinstance(mapped, TurnCompleted):
                        self._rest()
                    elif not isinstance(mapped, UsageLimitReached):
                        out.append(mapped)
        return out

    async def _translated(self, event: dict[str, Any]) -> list[Any]:
        """Give an event the OpenCode 1 shape.

        Args:
            event: The server's event.

        Returns:
            The events.
        """
        return await self._v2.translate(event) if self._v2 else [event]

    def _rest(self) -> None:
        """Mark the agent as idle, so an old end does not end the next turn."""
        self._busy = False
        if self._v2:
            self._v2.rest()

    async def _new_turn(self, config: SessionConfig, prompt: str) -> AsyncGenerator[ProviderEvent]:
        """Send a prompt, on a new server or on this kept one, and stream the turn.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._begin(config)
        try:
            model = split_model(config.model)
            if self._client is None:
                await self._start(config.cwd, config.env, code_mode=config.code_mode, launcher=config.launcher)
                connected: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self._tasks.append(asyncio.create_task(self._read_events(connected)))
                # Python 3.11's ``wait_for`` loses a cancel that comes together with the connection.
                async with asyncio.timeout(_START_TIMEOUT_SECONDS):
                    await connected
            else:
                self._prompt = self._last_prompt
                for event in await self._catch_up():
                    yield event
            await self._open_session(config)
            self._prompt = await self._prompt_options(config, model)
            parts = [{"type": "text", "text": prompt}, *file_parts(config.attachments)]
            typed = split_command(prompt.strip())
            rows, full = await self._wait_for_command(prompt.strip(), config.cwd) if typed else ((), False)
            text, known = resolve_command(clean(rows), prompt.strip())
            command = split_command(text) if known == "command" else None
            # A command file of the user can have the same name, and then OpenCode runs the file.
            own = {row["name"] for row in rows[:-1]}
            self._compacting = command is not None and command[0] == _COMPACT and _COMPACT not in own
            if command and config.command_note and not self._compacting and not self._interrupted:
                # A command takes no ``system`` text, and OpenCode runs the shell spans of a template after it
                # fills in the arguments. A message of its own is never expanded, and the model still reads it.
                note = f"{_NOTE_HEAD}/{command[0]}.\n\n{config.command_note}"
                if self._v2:
                    await self._v2.note(note)
                else:
                    body = {"noReply": True, "parts": [{"type": "text", "text": note, "synthetic": True}]}
                    await self._call("POST", f"/session/{self._session_id}/message", {**self._prompt, **body})
            sent = not self._interrupted
            if sent and command:
                self._tasks.append(asyncio.create_task(self._send_command(*command, parts)))
            elif sent:
                await self._until_stopped(self._send_prompt(prompt, parts, wait=True))
        except (OpenCodeError, OSError, TimeoutError, KeyError, TypeError, ValueError) as exc:
            failed = isinstance(exc, OpenCodeResumeError)
            resume_id = None if failed else self._session_id or config.resume_id
            yield TurnCompleted(resume_id, "error", self._failure(str(exc)), resume_failed=failed)
            return
        if len(rows) > 1:
            yield CommandsListed(rows, full)
        if not sent:
            # A Stop during the setup sends no prompt, so no tool runs after it.
            yield TurnCompleted(self._session_id or config.resume_id, "interrupted")
            return
        async with contextlib.aclosing(self._stream(config)) as turn:
            async for event in turn:
                yield event

    async def _stream(self, config: SessionConfig) -> AsyncGenerator[ProviderEvent]:
        """Stream the server's events until the turn ends.

        Args:
            config: The session config.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        while True:
            events: list[Any]
            try:
                events = await self._next_events()
            except OpenCodeError:
                events = [_EOF]
            if events == [_EOF]:
                yield TurnCompleted(self._session_id, "error", self._failure("the OpenCode server stopped"))
                return
            outs = [out for event in events for out in await self._handle(event)]
            if config.wake and not (outs or self._busy or self._pending or self._questions):
                # Only a request of the background work began this turn, and the user answered it.
                outs = [self._completed()]
            for out in outs:
                if isinstance(out, TurnCompleted):
                    self._finished = out.stop_reason == "end_turn"
                    if self._v2 and config.title_message:
                        with contextlib.suppress(OpenCodeError):
                            for titled in self._titled(await self._v2.title()):
                                yield titled
                    # T3 steerTurn refuses a finalized turn; a steer now would start a run that nobody reads.
                    self._last_prompt, self._prompt = self._prompt, {}
                yield out
                if isinstance(out, TurnCompleted):
                    return

    async def _next_events(self) -> list[Any]:
        """Wait for the next server event, in the OpenCode 1 shape.

        Returns:
            The events; ``[_EOF]`` when the server stopped.
        """
        try:
            # Python 3.11's ``wait_for`` loses a cancel that comes together with an event.
            async with asyncio.timeout(_SETTLE_SECONDS):
                event = await self._events.get()
        except TimeoutError:
            # The agent can still count as active when its last event arrives, and no other event follows.
            return await self._v2.settle() if self._v2 else []
        return [_EOF] if event is _EOF else await self._translated(event)

    async def _send_prompt(self, text: str, parts: list[dict[str, Any]], *, wait: bool = False) -> None:
        """Send a user message to the session.

        Args:
            text: The message.
            parts: The prompt parts, with the message as the first one.
            wait: Wait with no time limit until OpenCode 2 took the message.
        """
        if self._v2:
            await self._v2.prompt(text, parts, wait=wait)
        else:
            await self._call("POST", f"/session/{self._session_id}/prompt_async", {**self._prompt, "parts": parts})

    async def _command_lists(self) -> AsyncIterator[tuple[tuple[dict[str, Any], ...], bool, bool]]:
        """Read the server's commands until the list is full.

        Yields:
            The command rows, whether the server loaded the user's config before this read, and whether the list
            is full. The last list is the only full one.
        """
        if self._v2 is None:
            # OpenCode 1 answers only when its list is full.
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_ABORT_TIMEOUT_SECONDS):
                listed = await self._call("GET", "/command")
            yield self._take_commands(listed or []), True, True
            return
        async for entries, loaded, full in self._v2.commands():
            yield self._take_commands(entries), loaded, full

    async def _wait_for_command(self, prompt: str, cwd: Path) -> tuple[tuple[dict[str, Any], ...], bool]:
        """Read the server's commands until the typed one is there, the list is full or the user stops the turn.

        Args:
            prompt: The message.
            cwd: The chat's folder.

        Returns:
            The command rows, and whether the list is full.
        """
        return await self._until_stopped(self._read_until(prompt, cwd)) or ((), False)

    async def _until_stopped(self, work: Coroutine[Any, Any, _T]) -> _T | None:
        """Run a request to the server that ends at once when the user stops the turn.

        Args:
            work: The request.

        Returns:
            The answer, or ``None`` after a Stop.
        """
        read = asyncio.create_task(work)
        stopped = asyncio.create_task(self._stopped.wait())
        try:
            await asyncio.wait({read, stopped}, return_when=asyncio.FIRST_COMPLETED)
            return read.result() if read.done() else None
        finally:
            read.cancel()
            stopped.cancel()
            await asyncio.gather(read, stopped, return_exceptions=True)

    async def _read_until(self, prompt: str, cwd: Path) -> tuple[tuple[dict[str, Any], ...], bool]:
        """Read the server's commands until the typed one is there or the list is full.

        Args:
            prompt: The message.
            cwd: The chat's folder.

        Returns:
            The command rows, and whether the list is full.
        """
        name = (split_command(prompt) or ("", ""))[0]
        path = is_path(name)
        if path:
            # A message can start with a file path, and it waits for the config only, not for the MCP servers.
            files = await asyncio.to_thread(read_project_commands, PROVIDER_ID, cwd)
            path = name.lower() not in {str(row["name"]).lower() for row in files}
        rows: tuple[dict[str, Any], ...] = ()
        before = None
        async for rows, loaded, full in self._command_lists():
            known = resolve_command(clean(rows), prompt)[1]
            # The user's file replaces a built-in command of the same name, and the server lists the built-in first.
            if known == "command" and (loaded or name.lower() not in _BUILT_IN):
                return rows, full
            if path and loaded and self._has_commands and rows == before:
                return rows, full
            before = rows
        return rows, True

    def _take_commands(self, listed: list[Any]) -> tuple[dict[str, Any], ...]:
        """Build the command rows, and add ``/compact``, which has a request of its own.

        Args:
            listed: The server's entries.

        Returns:
            The command rows. A skill is a command too, because OpenCode runs it in the same way.
        """
        rows = [entry for entry in listed if isinstance(entry, dict)]
        self._has_commands = bool(rows)
        return (
            *(
                {
                    "name": entry.get("name"),
                    "description": entry.get("description"),
                    "hint": " ".join(hint for hint in entry.get("hints") or [] if isinstance(hint, str)),
                }
                for entry in rows
            ),
            {"name": _COMPACT},
        )

    async def list_commands(
        self, folder: Path, account_env: Mapping[str, str] | None = None
    ) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Read the commands of a folder from a throwaway server; no session opens.

        Args:
            folder: The folder.
            account_env: The variables of the account, or ``None`` for the first one.

        Yields:
            The commands so far, and whether the list is full.
        """
        try:
            await self._start(folder, dict(account_env or {}))
            async for rows, _, full in self._command_lists():
                if self._has_commands:
                    yield clean(rows), full
        finally:
            await self.close()

    async def _send_command(self, name: str, arguments: str, parts: list[dict[str, Any]]) -> None:
        """Run a server command in the session (T3 ``session.command``).

        OpenCode answers only when the command's generation ends, so the event
        stream reports the turn, and only a failed request ends it here.

        Args:
            name: The command name.
            arguments: The text after the name.
            parts: The prompt parts; only the files go with the command.
        """
        model = self._prompt["model"]
        body: dict[str, Any] = {
            "command": name,
            "arguments": arguments,
            "model": f"{model['providerID']}/{model['modelID']}",
            "parts": [part for part in parts if part.get("type") == "file"],
        }
        body.update({key: self._prompt[key] for key in ("agent", "variant") if key in self._prompt})
        try:
            if self._compacting:
                path = (
                    f"/api/session/{self._session_id}/compact" if self._v2 else f"/session/{self._session_id}/summarize"
                )
                await self._call("POST", path, {} if self._v2 else model, wait=True)
            elif self._v2:
                await self._v2.command(name, arguments, parts)
            else:
                await self._call("POST", f"/session/{self._session_id}/command", body, wait=True)
        except OpenCodeError as exc:
            if self._v2:
                failure = {"sessionID": self._session_id, "error": {"message": str(exc)}}
                self._events.put_nowait({"type": "session.execution.failed", "data": failure})
                return
            error = {"name": "UnknownError", "data": {"message": str(exc)}}
            self._events.put_nowait(
                {"type": "session.error", "properties": {"sessionID": self._session_id, "error": error}}
            )

    async def steer(self, text: str) -> bool:
        """Send another prompt to the busy session, as T3 ``steerTurn`` does.

        Args:
            text: The user's message.

        Returns:
            Whether OpenCode took the message.
        """
        if self._inner is not None:
            return await self._inner.steer(text)
        if self._session_id is None or not self._prompt or self._interrupted:
            return False
        try:
            await self._send_prompt(text, [{"type": "text", "text": text}])
        except OpenCodeError:
            return False
        if self._v2:
            await self._v2.steered()
        return True

    async def _handle(self, event: dict[str, Any] | BackgroundEnded) -> list[ProviderEvent]:
        """Map one server event to provider events (T3's OpenCode session event handlers).

        Args:
            event: The event.

        Returns:
            The provider events.
        """
        if isinstance(event, BackgroundEnded):
            stop = self._stops.pop(event.call_id, None)
            if stop is not None and not stop.done():
                stop.set_result(event.outcome)
            return [*self._end_script_calls(event.call_id, is_error=event.outcome != "completed"), event]
        kind = event.get("type")
        props = event.get("properties") or {}
        if kind in ("session.created", "session.updated"):
            info = props.get("info") or {}
            if info.get("parentID") in self._sessions and info.get("id"):
                self._sessions.add(str(info["id"]))
                if kind == "session.created":
                    self._child_states.setdefault(str(info["id"]), "new")
            return self._titled(str(info.get("title") or "")) if info.get("id") == self._session_id else []
        if kind == "message.updated":
            info = props.get("info") or {}
            if info.get("id"):
                self._roles[str(info["id"])] = str(info.get("role"))
            return []
        if kind == "message.part.updated":
            return self._on_part(props.get("part") or {})
        if kind == "message.part.delta":
            part = self._parts.get(str(props.get("partID")))
            if props.get("field") != "text" or part is None:
                return []
            part["text"] = str(part.get("text") or "") + str(props.get("delta") or "")
            return self._text(part)
        if kind == "permission.asked":
            return self._on_permission(props)
        if kind == "question.asked":
            return self._on_question(props)
        if kind == "session.status" and props.get("sessionID") in self._sessions:
            status = props.get("status") or {}
            if status.get("type") == "retry" and (limited := await self._limited_retry(status, props["sessionID"])):
                return limited
        if props.get("sessionID") != self._session_id:
            return await self._on_child(str(kind), props) if props.get("sessionID") in self._sessions else []
        if kind == "todo.updated":
            return [self._todo(props.get("todos") or [])]
        if kind == "session.compacted":
            if self._compacting:
                return [ContextCompacted("manual"), self._completed()]
            return [ContextCompacted("auto")]
        if kind == "session.status":
            status = (props.get("status") or {}).get("type")
            if status in ("busy", "retry"):
                self._busy = True
                return []
            return [self._completed()] if status == "idle" and self._busy else []
        if kind == "session.idle":
            return [self._completed()] if self._busy else []
        if kind == "session.error":
            error = props.get("error") or {}
            if error.get("name") == "ContextOverflowError":
                return []
            if self._interrupted or error.get("name") == "MessageAbortedError":
                return [TurnCompleted(self._session_id, "interrupted")]
            message = _error_message(error)
            completed = TurnCompleted(self._session_id, "error", message)
            limit = _usage_limit(error, message, (self._prompt or self._last_prompt)["model"]["providerID"])
            return [limit, completed] if limit else [completed]
        return []

    async def _on_child(self, kind: str, props: dict[str, Any]) -> list[ProviderEvent]:
        """Follow an OpenCode 1 subagent, whose session tells when its background work ends (T3 ``settleChild``).

        Args:
            kind: The event's type.
            props: The event's properties.

        Returns:
            The end of the background work, if this is one.
        """
        child = str(props["sessionID"])
        status = (props.get("status") or {}).get("type") if kind == "session.status" else None
        if kind == "session.error":
            error = props.get("error") or {}
            if error.get("name") != "ContextOverflowError":
                aborted = error.get("name") == "MessageAbortedError"
                self._child_states[child] = "cancelled" if aborted else "failed"
        elif status in ("busy", "retry"):
            self._child_states[child] = "busy"
        elif status == "idle" or kind == "session.idle":
            state = self._child_states.get(child)
            call_id = self._background.pop(child, None)
            self._child_states[child] = "idle"
            if call_id is not None:
                outcome: BackgroundOutcome = "completed"
                if state == "failed":
                    outcome = "failed"
                elif state == "cancelled" or call_id in self._stops:
                    outcome = "cancelled"
                return await self._handle(BackgroundEnded(call_id, outcome))
        return []

    async def _limited_retry(self, status: dict[str, Any], session_id: str) -> list[ProviderEvent]:
        """End the turn when OpenCode, or a subagent of it, retries a used-up plan.

        OpenCode waits for the reset, which can be hours, and it shows no error for that time.

        Args:
            status: The ``retry`` status.
            session_id: The session that retries.

        Returns:
            The limit and the end of the turn; none for a retry that can pass.
        """
        message = str(status.get("message") or "OpenCode usage limit reached")
        prompt = self._last_prompt if self._parked else self._prompt
        if self._interrupted or not prompt:
            return []
        limit = _usage_limit(status.get("error") or status, message, prompt["model"]["providerID"])
        if limit is None:
            return []
        if self._parked and session_id in self._background:
            # No turn is open that can show the limit. The subagent ends, and OpenCode's own reply then meets it.
            with contextlib.suppress(OpenCodeError):
                await self._call("POST", f"/session/{session_id}/abort")
            call_id = self._background.pop(session_id)
            self._child_states[session_id] = "idle"
            return [BackgroundEnded(call_id, "failed", output=message)]
        await self._abort()
        return [limit, TurnCompleted(self._session_id, "error", message)]

    def _titled(self, title: str) -> list[ProviderEvent]:
        """Report a title that OpenCode wrote for the session, once.

        Args:
            title: The session's title.

        Returns:
            The event; none for a title that did not change or that OpenCode gives each new session.
        """
        title = title.strip()
        if not title or title == self._title or _DEFAULT_TITLE.match(title):
            return []
        self._title = title
        return [SessionTitled(title)]

    def _todo(self, todos: list[dict[str, Any]]) -> PlanUpdated:
        """Turn OpenCode's to-do list into a plan update (T3 ``emitTodo``).

        T3 drops a cancelled to-do: it is not outstanding work, and a plan step has
        no cancelled status.

        Args:
            todos: The whole to-do list.

        Returns:
            The plan update.
        """
        steps = tuple(
            PlanStep(
                str(todo.get("content") or "").strip() or f"Todo {index + 1}",
                _TODO_STATUS.get(str(todo.get("status")), "pending"),
            )
            for index, todo in enumerate(todos)
            if todo.get("status") != "cancelled"
        )
        return PlanUpdated(steps)

    def _on_question(self, request: dict[str, Any]) -> list[ProviderEvent]:
        """Turn a ``question.asked`` request into a user-input request (T3 ``requestQuestions``).

        Args:
            request: The OpenCode ``QuestionRequest``.

        Returns:
            The user-input request, or none for another session's request.
        """
        if request.get("sessionID") not in self._sessions or not request.get("id"):
            return []
        questions = [question for question in request.get("questions") or [] if isinstance(question, dict)]
        self._questions[str(request["id"])] = questions
        asked = []
        for index, question in enumerate(questions):
            header = str(question.get("header") or "").strip()
            options = tuple(
                InputOption(
                    str(option.get("label") or "").strip() or "Option",
                    str(option.get("description") or "").strip() or str(option.get("label") or "").strip() or "Option",
                )
                for option in question.get("options") or []
            )
            asked.append(
                InputQuestion(
                    question_id(index, question),
                    str(question.get("question") or "").strip() or header,
                    header,
                    options,
                    bool(question.get("multiple")),
                    max_selections=max_selections(question.get("maxItems"), len(options))
                    if question.get("multiple")
                    else None,
                )
            )
        return [UserInputRequested(str(request["id"]), tuple(asked))]

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a question request with ``POST /question/{id}/reply`` (T3 ``toOpenCodeQuestionAnswers``).

        Args:
            request_id: The event's request id.
            answers: Question id to the picked labels or the typed text.

        Returns:
            Whether the CLI got the answers.
        """
        if self._inner is not None:
            return await self._inner.respond_input(request_id, answers)
        questions = self._questions.pop(request_id, None)
        if questions is None:
            return False
        replies = [
            [
                str(value)
                for value in answers.get(question_id(index, question))
                or answers.get(str(question.get("header")))
                or answers.get(str(question.get("question")))
                or []
            ]
            for index, question in enumerate(questions)
        ]
        try:
            if self._v2:
                await self._v2.answer_form(request_id, replies, questions)
            else:
                await self._call("POST", f"/question/{request_id}/reply", {"answers": replies})
        except OpenCodeError:
            return False
        return True

    def _completed(self) -> TurnCompleted:
        """End the turn when the session goes idle.

        Returns:
            The turn end.
        """
        return TurnCompleted(self._session_id, "interrupted" if self._interrupted else "end_turn")

    def _on_part(self, part: dict[str, Any]) -> list[ProviderEvent]:
        """Map a ``message.part.updated`` part of this session or one of its subagents.

        Args:
            part: The part.

        Returns:
            The provider events.
        """
        session_id = part.get("sessionID")
        if session_id not in self._sessions:
            return []
        # A fork announces each message that it copies, and the turn's own parts come after ``busy``.
        if self._v2 is None and not self._busy:
            return []
        if self._roles.get(str(part.get("messageID"))) == "user":
            return []
        parent = self._task_by_child.get(str(session_id))
        kind = part.get("type")
        if kind in ("text", "reasoning"):
            self._parts[str(part.get("id"))] = {**part, "parent": parent}
            return self._text(self._parts[str(part.get("id"))])
        if kind == "step-finish" and session_id == self._session_id:
            return self._usage(part)
        if kind != "tool":
            return []
        return self._on_tool(part, parent)

    def _on_tool(self, part: dict[str, Any], parent: str | None) -> list[ProviderEvent]:
        """Map a tool part to tool events (T3 ``openCodeToolTurnItem``).

        Args:
            part: The tool part.
            parent: The subagent call that owns the part's session, if any.

        Returns:
            The provider events.
        """
        call_id = _scoped_call(part)
        tool = str(part.get("tool") or "")
        self._tools[call_id] = tool
        state = value if isinstance(value := part.get("state"), dict) else {}
        status = state.get("status")
        metadata = value if isinstance(value := state.get("metadata"), dict) else {}
        kind = tool_kind(tool, self._mcp_name)
        tool_input = dict(state.get("input") or {})
        out: list[ProviderEvent] = []
        if call_id not in self._started_tools:
            self._started_tools.add(call_id)
            out.append(ToolStarted(call_id, tool, str(state.get("title") or tool), tool_input, kind, parent))
        child = metadata.get("sessionId") or metadata.get("sessionID")
        if kind == "subagent" and child and str(child) not in self._task_by_child:
            self._task_by_child[str(child)] = call_id
            self._sessions.add(str(child))
        if self._code_mode and tool == "execute":
            out.extend(self._on_script_calls(call_id, metadata.get("toolCalls")))
            # A script that moved to the background still runs, and so do its open calls.
            if status in ("completed", "error") and not part.get("background"):
                out.extend(self._end_script_calls(call_id, is_error=status == "error"))
        live = metadata.get("output")
        if status == "running" and kind == "command" and isinstance(live, str):
            start = self._tool_output.get(call_id, 0)
            if len(live) > start:
                self._tool_output[call_id] = len(live)
                out.append(ToolOutputDelta(call_id, live[start:]))
        if status == "completed":
            exit_code = metadata.get("exit", metadata.get("exitCode"))
            exit_code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None
            changes = file_changes(tool, tool_input, metadata) if kind == "file_change" else ()
            # T3 openCodeCommandFailed: OpenCode's shell tool succeeds when the command exits non-zero.
            failed = kind == "command" and exit_code not in (None, 0)
            images = tool_images.part_images(state.get("attachments"))
            output = str(state.get("output") or "")
            background = bool(part.get("background"))
            if self._v2 is None and child and self._child_states.get(str(child)) in ("new", "busy"):
                # T3: the call of a background subagent completes at once, and its session goes on.
                background = True
                self._background[str(child)] = call_id
            out.append(ToolFinished(call_id, output, failed, changes, exit_code, background=background, images=images))
        elif status == "error":
            out.append(ToolFinished(call_id, str(state.get("error") or ""), is_error=True))
        return out

    def _on_script_calls(self, script_id: str, calls: Any) -> list[ProviderEvent]:
        """Map the calls that a code mode script made to rows under the script.

        OpenCode sends the script's whole call list again with each update and only adds to its end,
        so a call's place in the list names the call.

        Args:
            script_id: The ``execute`` call.
            calls: The ``toolCalls`` metadata, if any.

        Returns:
            The provider events.
        """
        running = self._script_calls.setdefault(script_id, set())
        out: list[ProviderEvent] = []
        for index, call in enumerate(calls if isinstance(calls, list) else []):
            call_id = f"{script_id}/{index}"
            if not isinstance(call, dict) or call_id in self._script_calls_done:
                continue
            tool_input = value if isinstance(value := call.get("input"), dict) else {}
            state = {
                "status": "error" if call.get("status") == "interrupted" else call.get("status"),
                "input": tool_input,
                "title": tool_input.get("description"),
                "metadata": call.get("metadata"),
            }
            events = self._on_tool({"callID": call_id, "tool": call.get("tool"), "state": state}, script_id)
            out.extend(events)
            if any(isinstance(event, ToolFinished) for event in events):
                running.discard(call_id)
                self._script_calls_done.add(call_id)
            else:
                running.add(call_id)
        return out

    def _end_script_calls(self, script_id: str, is_error: bool) -> list[ProviderEvent]:
        """End a script's open calls: an ended script sends no more updates, so they would show as running forever.

        Args:
            script_id: The call that ended; one that is no script has no such calls.
            is_error: Whether the script failed.

        Returns:
            The ends.
        """
        calls = sorted(self._script_calls.pop(script_id, ()))
        self._script_calls_done.update(calls)
        return [ToolFinished(call_id, "", is_error=is_error) for call_id in calls]

    def _usage(self, part: dict[str, Any]) -> list[ProviderEvent]:
        """Report the context use after one model step (T3 ``openCodeContextUsage``).

        The last step's prompt plus output is the context the next request starts from.

        Args:
            part: The ``step-finish`` part.

        Returns:
            One usage update, or none for a step already counted or without tokens.
        """
        part_id = str(part.get("id"))
        tokens = part.get("tokens")
        if part_id in self._steps or not isinstance(tokens, dict):
            return []
        cache = tokens.get("cache") or {}
        cached = int(cache.get("read") or 0)
        writes = int(cache.get("write") or 0)
        prompt_tokens = int(tokens.get("input") or 0) + cached + writes
        output = int(tokens.get("output") or 0)
        reasoning = int(tokens.get("reasoning") or 0)
        if not prompt_tokens + output + reasoning:
            # A step that failed before its request reports zeros, which would clear the shown context use.
            return []
        self._steps.add(part_id)
        return [
            UsageUpdated(
                prompt_tokens + output,
                self._context_window,
                prompt_tokens,
                cached,
                output,
                reasoning,
                cache_write_tokens=writes,
            )
        ]

    def _text(self, part: dict[str, Any]) -> list[ProviderEvent]:
        """Emit the new suffix of a text or reasoning part.

        Args:
            part: The part with its full text so far.

        Returns:
            One delta, or none when nothing is new.
        """
        part_id = str(part.get("id"))
        text = str(part.get("text") or "")
        start = self._emitted.get(part_id, 0)
        if len(text) <= start:
            return []
        self._emitted[part_id] = len(text)
        delta = text[start:]
        if part.get("type") == "reasoning":
            return [] if part.get("parent") else [ReasoningDelta(delta)]
        return [TextDelta(delta, parent_call_id=part.get("parent"))]

    def _on_permission(self, request: dict[str, Any]) -> list[ProviderEvent]:
        """Turn a ``permission.asked`` request into an approval request.

        Args:
            request: The OpenCode ``PermissionRequest``.

        Returns:
            The approval request, or none for another session's request.
        """
        if request.get("sessionID") not in self._sessions or not request.get("id"):
            return []
        request_id = str(request["id"])
        permission = str(request.get("permission") or "")
        patterns = [str(pattern) for pattern in request.get("patterns") or []]
        tool = self._tools.get(_scoped_call(request.get("tool") or {}), "")
        self._pending.add(request_id)
        # OpenCode names an MCP tool only as ``<server>_<tool>``, which cannot name the server with
        # certainty, so every request shows its card, as T3's OpenCode adapter asks for every one.
        return [
            ApprovalRequested(
                request_id,
                approval_kind(permission, tool),
                permission,
                "\n".join(patterns) or permission,
                {"permission": permission, "patterns": patterns, "metadata": request.get("metadata") or {}},
            )
        ]

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer a permission request (T3 ``toOpenCodePermissionReply``); ``CANCEL`` also aborts.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        if self._inner is not None:
            await self._inner.respond(request_id, decision)
            return
        if request_id not in self._pending:
            return
        self._pending.discard(request_id)
        if self._no_tools:
            decision = ApprovalDecision.DECLINE
        with contextlib.suppress(OpenCodeError):
            if self._v2:
                await self._v2.answer_permission(request_id, _REPLIES[decision])
            else:
                await self._call("POST", f"/permission/{request_id}/reply", {"reply": _REPLIES[decision]})
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def interrupt(self) -> None:
        """Stop the current turn."""
        if self._inner is not None:
            await self._inner.interrupt()
            return
        self._interrupted = True
        self._stopped.set()
        await self._abort()

    async def _abort(self) -> None:
        """Ask the server to stop the session's work."""
        if self._session_id is None:
            return
        with contextlib.suppress(OpenCodeError, TimeoutError):
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_ABORT_TIMEOUT_SECONDS):
                if self._v2 is None:
                    await self._call("POST", f"/session/{self._session_id}/abort")
                elif not await self._v2.interrupt():
                    stopped = {"sessionID": self._session_id, "reason": "user"}
                    self._events.put_nowait({"type": "session.execution.interrupted", "data": stopped})

    def _open_work(self) -> dict[str, str]:
        """Name the background work that still runs.

        Returns:
            The call that started each work, by the work's id.
        """
        return self._v2.open_work() if self._v2 else dict(self._background)

    async def stop_subagent(self, call_id: str) -> SubagentOutcome | None:
        """Stop one background command or subagent; the turn goes on.

        Args:
            call_id: The call that started the work.

        Returns:
            How it ended, or ``None`` when it does not run here or no end came in time.
        """
        if self._inner is not None:
            return await self._inner.stop_subagent(call_id)
        work = next((work for work, call in self._open_work().items() if call == call_id), None)
        return None if work is None else await self.stop_work(work)

    async def stop_work(self, work: str) -> SubagentOutcome | None:
        """Ask OpenCode to stop one background work, and wait for its end.

        The running turn or the watcher reads the end.

        Args:
            work: The work's id.

        Returns:
            How it ended, or ``None`` when no end came in time.
        """
        call_id = self._open_work().get(work)
        if call_id is None:
            return None
        ended = self._stops.setdefault(call_id, asyncio.get_running_loop().create_future())
        try:
            async with asyncio.timeout(_ABORT_TIMEOUT_SECONDS):
                if self._v2:
                    await self._v2.stop_job(work)
                else:
                    await self._call("POST", f"/session/{work}/abort")
                outcome = await asyncio.shield(ended)
        except (OpenCodeError, TimeoutError):
            return None
        finally:
            self._stops.pop(call_id, None)
        return cast(SubagentOutcome, outcome)

    def _park(self) -> bool:
        """Keep the server for the work that the turn left running.

        Returns:
            Whether it stays up.
        """
        config, proc, session_id = self._config, self._proc, self._session_id
        if config is None or config.on_background_end is None or not (work := self._open_work()):
            return False
        signed_out = self._sign_outs != kept_clis.login_count(PROVIDER_ID, self._account)
        # An unanswered request leaves OpenCode waiting for an answer that nobody can give.
        cut = not self._finished or bool(self._pending or self._questions)
        stays = config.keep_alive and config.launcher is None and not cut and not signed_out
        if proc is None or proc.returncode is not None or session_id is None or not stays:
            reason = kept_clis.LOST_SIGNED_OUT if signed_out else kept_clis.LOST_CLI_CLOSED
            # The chat itself ends the calls of a turn that did not come to its normal end.
            calls = [call for call in work.values() if self._finished or call in self._carried]
            if calls:
                config.on_background_end([BackgroundEnded(call, "lost", reason) for call in calls])
            return False
        self._rest()
        self._interrupted = False
        self._stopped.clear()
        entry = _KeptOpenCode(
            provider_id=PROVIDER_ID,
            account=self._account,
            proc=proc,
            loop=asyncio.get_running_loop(),
            key=_kept_key(config),
            open_tasks=set(work),
            task_calls=work,
            on_background_end=config.on_background_end,
            on_wake=config.on_wake,
            session=self,
        )
        self._parked = True
        entry.watcher = asyncio.create_task(self._watch(session_id, entry))
        entry.watcher.add_done_callback(log_failure)
        kept_clis.park(session_id, entry)
        return True

    async def _watch(self, session_id: str, entry: _KeptOpenCode) -> None:
        """Report the ends of a kept server's work, and wake a turn when OpenCode replies or asks by itself.

        Args:
            session_id: The kept session.
            entry: The kept server.
        """
        while True:
            try:
                # Python 3.11's ``wait_for`` loses a cancel that comes together with an event.
                async with asyncio.timeout(_EXIT_POLL_SECONDS):
                    event = await self._events.get()
            except TimeoutError:
                # A command can hold the connection open after the server died.
                if entry.proc.returncode is None:
                    continue
                break
            if event is _EOF:
                break
            try:
                outs = [out for each in await self._translated(event) for out in await self._handle(each)]
            except OpenCodeError:
                break
            ends: list[BackgroundEnded | Notice] = [out for out in outs if isinstance(out, BackgroundEnded)]
            if ends:
                if entry.on_background_end is not None:
                    entry.on_background_end(ends)
                work = self._open_work()
                entry.open_tasks &= work.keys()
                entry.task_calls = {task: call for task, call in entry.task_calls.items() if task in work}
                entry.reply_until = time.monotonic() + kept_clis.REPLY_SECONDS
                kept_clis.set_limit(session_id, entry)
            asked = [out for out in outs if isinstance(out, (ApprovalRequested, UserInputRequested))]
            if entry.on_wake is None:
                for request in asked:
                    if isinstance(request, ApprovalRequested):
                        await self.respond(request.request_id, ApprovalDecision.DECLINE)
                    else:
                        await self.respond_input(request.request_id, {})
                if any(isinstance(out, TurnCompleted) for out in outs):
                    self._rest()
                continue
            self._late += asked
            if self._busy or asked:
                entry.woke, entry.watcher = True, None
                kept_clis.set_limit(session_id, entry)
                entry.wake = entry.on_wake()
                return
        entry.watcher = None
        kept_clis.lose(session_id, entry, kept_clis.LOST_CLI_CLOSED)

    async def close(self) -> None:
        """End the turn, and keep the server only for work that still runs. Safe to call twice."""
        if self._inner is not None:
            await self._inner.close()
        elif not self._parked and not self._park():
            await self.shut()

    async def shut(self) -> None:
        """Kill the server's process group (SIGTERM, then SIGKILL after 1 s). Safe to call twice.

        The user's own server stays; only this session's work on it stops.
        """
        # The turn's end clears the prompt. Later work in the session comes from another client.
        if (self._external or self._discard) and self._client is not None and self._prompt:
            await self.interrupt()
        if self._v2 and self._session_id:
            with contextlib.suppress(OpenCodeError, TimeoutError):
                async with asyncio.timeout(_STOP_GRACE_SECONDS):
                    await self._v2.stop_shells()
        if self._discard and self._client is not None and self._session_id:
            path = f"/api/session/{self._session_id}" if self._v2 else f"/session/{self._session_id}"
            with contextlib.suppress(OpenCodeError, TimeoutError):
                async with asyncio.timeout(_ABORT_TIMEOUT_SECONDS):
                    await self._call("DELETE", path)
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()
        proc, self._proc = self._proc, None
        if proc is not None:
            await stop_cli(proc, _STOP_GRACE_SECONDS)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def list_models(
        self, account_env: Mapping[str, str] | None = None, project: Path | None = None
    ) -> list[ProviderModel]:
        """Read the connected providers' models (T3 ``flattenOpenCodeModels``).

        Args:
            account_env: The variables of the account, or ``None`` for the first one.
            project: The chat's folder, whose own config can add models. ``None`` lists in an empty folder.

        Returns:
            The models as ``providerID/modelID``, sorted by name, or ``[]`` when the CLI fails.
        """
        try:
            with tempfile.TemporaryDirectory(prefix="skynet-opencode-", ignore_cleanup_errors=True) as empty:
                try:
                    await self._start(project or Path(empty), dict(account_env or {}))
                    if self._v2:
                        entries = await self._v2.models()
                        default = None
                        # An older server without this route must not lose the models.
                        with contextlib.suppress(OpenCodeError):
                            default = await self._v2.default_model()
                        usable = [
                            ProviderModel(
                                model_id := f"{entry['providerID']}/{entry['id']}",
                                str(entry["name"]),
                                _variants(variant.get("id") for variant in entry.get("variants") or []),
                                default=model_id == default,
                            )
                            for entry in entries
                        ]
                        return sorted(usable, key=lambda model: model.label)
                    listing = await self._call("GET", "/provider")
                    default = None
                    with contextlib.suppress(OpenCodeError):
                        default = (await self._call("GET", "/config")).get("model")
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except (OpenCodeError, OSError):
            return []
        if listing.get("connected") == []:
            return SignedOutModels()
        connected = set(listing.get("connected") or [])
        if not default:
            # With no model in the user's config, take the default of the first connected provider.
            own = listing.get("default") or {}
            default = next((f"{name}/{own[name]}" for name in listing.get("connected") or [] if own.get(name)), None)
        models = [
            ProviderModel(
                model_id := f"{provider['id']}/{model['id']}",
                str(model["name"]),
                _variants(model.get("variants") or {}),
                default=model_id == default,
            )
            for provider in listing.get("all") or []
            if provider.get("id") in connected
            for model in (provider.get("models") or {}).values()
            if model.get("name")
        ]
        return sorted(models, key=lambda model: model.label)


class _OpenCodeFactory:
    """The ``opencode`` provider module hooks."""

    provider_id = PROVIDER_ID
    label = "OpenCode"
    binary = "opencode"
    capabilities = frozenset(
        {
            "attachments",
            "background_work",
            "effort",
            "fork",
            "interrupt",
            "plan_mode",
            "rollback",
            "steer",
            "stop_subagent",
            "todo_list",
            "user_input",
        }
    )
    # The model list waits for the user's config, so the usual limit of the model menu can be too short.
    list_models_seconds = LIST_READ_SECONDS

    def available(self) -> bool:
        """Return whether ``opencode`` is on this host, or the user set a server.

        Returns:
            Whether a turn can run.
        """
        return bool(cli_settings.value_for(PROVIDER_ID, "serverUrl")) or find_cli(self.binary) is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return the models of the first account's connected providers.

        Returns:
            The models, or ``[]``.
        """
        return await OpenCodeSession().list_models()

    async def list_account_models(self, account: str | None, project: Path | None = None) -> list[ProviderModel]:
        """Return the models that the sign-in of one account gives.

        Args:
            account: The account, or ``None`` for the default.
            project: The chat's folder, or ``None`` to list no models of a project.

        Returns:
            The models, or ``[]``.
        """
        env = await asyncio.to_thread(listing_env, PROVIDER_ID, account)
        return await OpenCodeSession().list_models(env, project)

    async def list_commands(self, env: Mapping[str, str]) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Read the CLI's slash commands in an empty folder so that no code of a project runs.

        Args:
            env: The variables of the chat's account.

        Yields:
            The commands so far, and whether the list is full.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-opencode-", ignore_cleanup_errors=True) as empty:
            async with contextlib.aclosing(OpenCodeSession().list_commands(Path(empty), env)) as lists:
                async for listed in lists:
                    yield listed

    def create(self) -> OpenCodeSession:
        """Return a new session.

        Returns:
            The session.
        """
        return OpenCodeSession()


PROVIDER = _OpenCodeFactory()
