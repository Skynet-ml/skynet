"""Run a Mac app chat on the user's own ``muse`` CLI through ``muse serve`` (MSP), as T3 Code does.

Ported from T3 Code: ``packages/provider-muse/src/server/sdk.ts`` (serve
arguments, initialize, approval and permission modes), ``adapter.ts`` (session
start and resume with session MCP servers, item and turn notifications,
approvals, questions, to-do lists, token and context usage, retries, joined
turns, steering, reasoning effort, image attachments, ``/compact``, Stop),
``itemPresentation.ts`` (command, file-change, web and subagent items),
``protocol.ts`` (approval choices) and ``modelCatalog.ts``
(``discoverMuseModels``). Like T3, Muse has no plan mode, rollback or fork.

MSP is JSON-RPC 2.0, one JSON object per line on stdio. Every command carries
a client-minted UUIDv7 ``commandId``; a turn's id is its ``turn/start`` command
id. The Skynet MCP server reaches Muse in ``session/start`` config, so the
token is in no file and no argument.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import tempfile
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from core.local import cli_settings
from core.local.chat_providers.base import (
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
    Notice,
    PlanStep,
    PlanUpdated,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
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
    mcp_name,
    unsent_text,
)
from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_commands import CliCommand, clean, command_word, resolve_command, split_command
from core.local.cli_probe import cli_env
from core.platform_compat import new_group_kwargs

PROVIDER_ID = "muse"
# T3 sends Muse's own default by omitting ``modelId``.
DEFAULT_MODEL = "default"
_META = "meta"
_REQUEST_TIMEOUT_SECONDS = 60.0
_STOP_GRACE_SECONDS = 3.0
_STDOUT_LIMIT = 16 * 1024 * 1024
_STDERR_TAIL = 4000
_CLIENT_INFO = {"name": "skynet", "title": "Skynet", "version": "1"}
_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"})
# T3's FALLBACK_EFFORTS, for a model whose levels Muse does not know.
_FALLBACK_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# T3's Muse modes: Muse has no edits-only policy.
_MODES = (ChatMode.SUPERVISED, ChatMode.AUTO, ChatMode.FULL_ACCESS)
# T3 draws these tools as their own rows (to-do list, question, workflow), not as tool items.
_TOOLS_WITH_NATIVE_ROWS = frozenset({"write_todos", "request_user_input", "workflow"})
# Muse's skill-reminder child runs on every model step; T3 treats it as housekeeping.
_HIDDEN_KINDS = frozenset({"userMessage", "reminderChild"})
_MAX_FREE_TEXT = 500
_EOF = object()
# Muse pushes its plan limits in ``usage/changed``; it has no pull call. The Usage tab reads the last push.
_last_usage: dict[str, Any] | None = None


def last_usage() -> dict[str, Any] | None:
    """Return the last ``usage/changed`` payload that Muse pushed in this backend process.

    Returns:
        The payload, or ``None`` before the first push.
    """
    return _last_usage


# Muse runs this built-in by a request, and ``skill/list`` leaves it out.
_COMPACT = "compact"
# The error code of ``turn/start`` for a skill that Muse does not have (``skillNotFound``).
_NO_SKILL = -32032
# The instructions each session holds. Each turn can be a new process, so the session object cannot keep them.
_MAX_NOTES = 512
_NOTES: OrderedDict[str, str] = OrderedDict()


class MuseRpcError(RuntimeError):
    """Muse answered with a JSON-RPC error, or went away."""


class MuseSkillError(MuseRpcError):
    """Muse does not know the skill of ``turn/start``."""


class MuseResumeError(MuseRpcError):
    """Muse could not resume ``SessionConfig.resume_id``."""


def _env() -> dict[str, str]:
    """Return the allow-listed environment for ``muse`` (T3 ``makeMuseEnvironment``).

    Returns:
        The environment, with the usual CLI install folders on PATH and auto-update off.
    """
    return {
        **cli_env(),
        **windows_env(),
        **cli_settings.user_env("muse"),
        "PATH": search_path(),
        "MUSE_NO_AUTO_UPDATE": "1",
    }


def command_id() -> str:
    """Mint a UUIDv7, which MSP requires for every ``commandId`` (Python 3.11 has no ``uuid.uuid7``).

    Returns:
        The UUID text.
    """
    value = (time.time_ns() // 1_000_000) << 80 | int.from_bytes(os.urandom(10), "big")
    value = value & ~(0xF << 76) | 0x7 << 76
    value = value & ~(0x3 << 62) | 0x2 << 62
    return str(uuid.UUID(int=value))


def launch_args(mode: ChatMode) -> list[str]:
    """Build the ``muse`` arguments for a chat host (T3 ``museServeArgs``).

    Args:
        mode: The runtime mode.

    Returns:
        The arguments after the binary.
    """
    args = ["serve", "--trust-workspace"]
    return [*args, "--disable-sandbox"] if mode is ChatMode.FULL_ACCESS else args


def approval_mode(mode: ChatMode) -> str:
    """Map a runtime mode to Muse's approval mode (T3 ``museApprovalMode``).

    Args:
        mode: The runtime mode.

    Returns:
        ``allowAll`` or ``promptUnmatched``.
    """
    return "allowAll" if mode is ChatMode.FULL_ACCESS else "promptUnmatched"


def permission_profile(mode: ChatMode) -> str:
    """Map a runtime mode to Muse's permission profile (T3 ``musePermissionProfile``).

    Args:
        mode: The runtime mode.

    Returns:
        The profile name.
    """
    if mode is ChatMode.FULL_ACCESS:
        return ":unrestricted"
    return ":auto-review" if mode is ChatMode.AUTO else ":ask-me"


def _choice_decision(choice: dict[str, Any]) -> ApprovalDecision | None:
    """Map one Muse approval choice to a Skynet decision (T3 ``museApprovalDecision``).

    Args:
        choice: One ``availableChoices`` entry.

    Returns:
        The decision, or ``None`` for a choice Skynet does not offer.
    """
    decision = choice.get("decision")
    if decision == "approved":
        return ApprovalDecision.ACCEPT
    if decision == "approvedForSession" or (decision == "approvedPolicyAmendment" and choice.get("scope") == "session"):
        return ApprovalDecision.ACCEPT_FOR_SESSION
    if decision in ("denied", "deniedPolicyAmendment"):
        return ApprovalDecision.DECLINE
    if decision == "abort":
        return ApprovalDecision.CANCEL
    return None


def approval_choices(choices: list[dict[str, Any]]) -> dict[ApprovalDecision, str]:
    """Pick the narrowest choice id for each decision (T3 ``museApprovalChoices``).

    Args:
        choices: The approval's ``availableChoices``.

    Returns:
        A choice id for each decision Muse offers; decline falls back to abort.
    """

    def rank(choice: dict[str, Any]) -> int:
        """Prefer once over session over persistent, and plain choices over policy amendments.

        Args:
            choice: One choice.

        Returns:
            The rank; lower wins.
        """
        scope = choice.get("scope")
        amendment = str(choice.get("decision") or "").endswith("PolicyAmendment")
        return (0 if scope == "once" else 2 if scope == "session" else 4) + int(amendment)

    best: dict[ApprovalDecision, dict[str, Any]] = {}
    for choice in choices:
        decision = _choice_decision(choice)
        if decision is not None and (decision not in best or rank(choice) < rank(best[decision])):
            best[decision] = choice
    if ApprovalDecision.DECLINE not in best and ApprovalDecision.CANCEL in best:
        best[ApprovalDecision.DECLINE] = best[ApprovalDecision.CANCEL]
    return {decision: str(choice["choiceId"]) for decision, choice in best.items()}


def _approval_kind(subject: dict[str, Any]) -> ApprovalKind:
    """Classify an approval by its subject, as T3 does.

    Args:
        subject: The approval's ``subject``.

    Returns:
        The approval kind.
    """
    if subject.get("kind") == "shell":
        return "command"
    if subject.get("kind") == "fileAccess":
        return "file_read" if subject.get("access") == "read" else "file_change"
    return "other"


def _parse_args(raw: Any) -> dict[str, Any]:
    """Parse a tool's verbatim argument JSON.

    Args:
        raw: The ``args`` or ``rawArgs`` text.

    Returns:
        The object, or ``{}`` when it is not a JSON object.
    """
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def is_command(item: dict[str, Any]) -> bool:
    """Return whether an item runs a shell command (T3 ``isMuseCommand``).

    Args:
        item: The Muse item.

    Returns:
        Whether it is a user shell or a shell-like tool call.
    """
    return item.get("kind") == "userShell" or bool(
        re.search(r"shell|bash|exec_command", str(item.get("tool") or ""), re.IGNORECASE)
    )


def _string_arg(args: dict[str, Any], *keys: str) -> str | None:
    """Return the first string argument among ``keys``.

    Args:
        args: The tool's arguments.
        *keys: The argument names, in order of preference.

    Returns:
        The value, or ``None``.
    """
    for key in keys:
        value = args.get(key)
        if isinstance(value, str):
            return value
    return None


def tool_presentation(item: dict[str, Any]) -> tuple[ToolKind, tuple[FileChange, ...]]:
    """Classify a tool item as T3's ``museToolPresentation`` does.

    Args:
        item: The Muse item.

    Returns:
        The tool kind, and the file a write, edit or patch tool changes.
    """
    name = str(item.get("tool") or item.get("kind"))
    args = _parse_args(item.get("args"))
    if is_command(item):
        return "command", ()
    if item.get("kind") == "toolCall" and re.search(r"write|edit|patch", name, re.IGNORECASE):
        path = (_string_arg(args, "file_path", "path", "filePath") or "").strip()
        if path:
            return "file_change", (FileChange(path, "modify", _string_arg(args, "diff", "patch", "diffStr") or ""),)
    if item.get("kind") == "toolCall" and re.search(r"web|browse|fetch", name, re.IGNORECASE):
        return "web_search", ()
    return ("mcp_tool" if name.startswith("mcp__") else "other"), ()


def item_status(item: dict[str, Any]) -> str:
    """Map an item's status to T3's (``museItemStatus`` and the adapter's ``itemStatus``).

    Args:
        item: The Muse item.

    Returns:
        ``running``, ``completed``, ``cancelled`` or ``failed``.
    """
    status = item.get("status")
    if status == "inProgress":
        # A subagent whose result is ready counts as done, though its child session lives on.
        return (
            "completed" if item.get("kind") == "subagent" and item.get("controlStatus") == "resultReady" else "running"
        )
    if status == "cancelled":
        return "cancelled"
    outcome = item.get("outcome")
    if status == "completed" and not (item.get("kind") == "compaction" and outcome and outcome != "compacted"):
        return "completed"
    return "failed"


def _first_text(*values: Any) -> str:
    """Return the first value that is a string, as JavaScript ``??`` picks it.

    Args:
        *values: The candidates.

    Returns:
        The first string, or ``""``.
    """
    return next((value for value in values if isinstance(value, str)), "")


def item_title(item: dict[str, Any]) -> str:
    """Return a tool item's title (T3 ``museToolPresentation``).

    Args:
        item: The Muse item.

    Returns:
        The title.
    """
    if item.get("kind") == "subagent":
        return str(item.get("objective") or item.get("role") or "Muse agent")
    if item.get("kind") == "workflow":
        return str(item.get("entryId") or "Workflow")
    return str(item.get("tool") or item.get("kind"))


def item_output(item: dict[str, Any], status: str, streamed: str) -> str:
    """Return a finished tool item's output (T3 ``museToolPresentation`` and ``publishNativeSubagent``).

    Args:
        item: The Muse item.
        status: Its T3 status.
        streamed: The output its deltas carried, for an item that does not repeat it.

    Returns:
        The output; a failure puts its reason first.
    """
    result = item.get("result") or {}
    if item.get("kind") == "subagent":
        return _first_text(
            result.get("text"), result.get("summary"), item.get("failureReason") if status == "failed" else None
        )
    summary = item.get("summary")
    text = _first_text(
        item.get("visibleOutput"),
        streamed or None,
        result.get("summary"),
        item.get("text"),
        "\n".join(summary) if isinstance(summary, list) else None,
        item.get("finalSummary"),
        item.get("fallbackText"),
        item.get("objective"),
    )
    if status != "failed":
        return text
    detail = item.get("failureReason") or f"Muse reported {item.get('status')}."
    return "\n".join(part for part in (detail, text) if part)


def question(params: dict[str, Any]) -> UserInputRequested:
    """Map ``userInput/requested`` to a question event (T3 ``user_input_request``).

    Args:
        params: The notification parameters.

    Returns:
        The event; its request id is the ``userInputId``.
    """
    questions = []
    for raw in params.get("questions") or []:
        options = tuple(
            InputOption(str(option.get("label")), str(option.get("description") or option.get("label")))
            for option in raw.get("options") or []
        )
        selection = raw.get("selection") or {}
        multiple = selection.get("mode") == "multiple"
        questions.append(
            InputQuestion(
                str(raw.get("id")),
                str(raw.get("question") or ""),
                str(raw.get("header") or ""),
                options,
                multiple,
                max_selections=max_selections(selection.get("maxSelections"), len(options)) if multiple else None,
            )
        )
    return UserInputRequested(str(params.get("userInputId")), tuple(questions))


def answer(raw: dict[str, Any], values: list[str]) -> dict[str, Any] | None:
    """Build one ``userInput/answer`` entry as T3's ``respondToRuntimeRequest`` does.

    Option labels become selections; any other text becomes the free-text answer,
    or the note beside a selection.

    Args:
        raw: The question as Muse sent it.
        values: The user's picked labels and typed text.

    Returns:
        The answer, or ``None`` when Muse would reject it.
    """
    values = list(dict.fromkeys(values))
    labels = {option.get("label") for option in raw.get("options") or []}
    selected = [value for value in values if value in labels]
    free_text = "\n".join(value for value in values if value not in selected)
    selection = raw.get("selection") or {}
    single = selection.get("mode") != "multiple"
    if (not free_text and not selected) or len(free_text) > _MAX_FREE_TEXT or (single and len(selected) > 1):
        return None
    lowest, highest = selection.get("minSelections") or 0, selection.get("maxSelections")
    if selected and (len(selected) < lowest or (highest is not None and len(selected) > highest)):
        return None
    entry: dict[str, Any] = {"questionId": raw.get("id")}
    if selected:
        entry.update({"selectedLabel": selected[0]} if single else {"selectedLabels": selected})
    if free_text:
        entry["note" if selected else "freeText"] = free_text
    return entry


def prompt_parts(prompt: str, attachments: tuple[Attachment, ...]) -> list[dict[str, str]]:
    """Build the user's input parts (T3 ``prompt``).

    The text names every attachment's path; images also go as base64 parts.

    Args:
        prompt: The user's message.
        attachments: The turn's attachments.

    Returns:
        The text part, then one part for each image.
    """
    images = []
    for attachment in attachments:
        kind = "image" if attachment.mime_type.startswith("image/") else "file"
        context = f'[Attached {kind} "{attachment.name}" is saved at: {attachment.path}]'
        prompt = f"{prompt}\n\n{context}" if prompt else context
        if kind == "image":
            data = base64.b64encode(attachment.path.read_bytes()).decode()
            images.append({"type": "image", "base64Data": data, "mediaType": attachment.mime_type})
    return [*([{"type": "text", "text": prompt}] if prompt else []), *images]


@dataclass
class _Item:
    """What this session already sent the chat for one Muse item."""

    kind: str
    text: str = ""
    output: str = ""
    started: bool = False
    finished: bool = False
    children: dict[str, bool] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    item: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Pending:
    """One approval that waits for the user."""

    approval_id: str
    requirement_id: Any
    choices: dict[ApprovalDecision, str] = field(default_factory=dict)


class MuseChatSession:
    """One chat session on ``muse serve``. See ``base.ChatProvider``."""

    provider_id = PROVIDER_ID

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; the host starts on the first turn.

        Args:
            binary: The ``muse`` binary; ``None`` finds it on this host.
        """
        self._binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._session_id: str | None = None
        self._reset()

    def _reset(self) -> None:
        """Set the state that a new host starts with."""
        self._stderr = bytearray()
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._waiters: dict[int, asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._items: dict[str, _Item] = {}
        self._pending: dict[str, _Pending] = {}
        self._questions: dict[str, list[dict[str, Any]]] = {}
        self._mode: ChatMode | None = None
        self._model: str | None = None
        self._turn_id: str | None = None
        self._compacting = False
        # A Stop before the turn starts: the turn then sends nothing.
        self._stop_requested = False
        self._joined: set[str] = set()
        self._context: tuple[int, int | None] | None = None
        self._tokens: tuple[int | None, int | None, int | None, int | None] = (None, None, None, None)

    async def _start(
        self, args: list[str], cwd: Path, env: dict[str, str], capabilities: list[str], launcher: Path | None = None
    ) -> None:
        """Start ``muse serve`` and run the MSP handshake.

        Args:
            args: The arguments after the binary.
            cwd: The process's working folder.
            env: The process environment.
            capabilities: The capabilities to request in ``initialize``.
            launcher: The program to start in the place of ``muse``.

        Raises:
            MuseRpcError: When the binary is missing or the handshake fails.
        """
        binary = str(launcher) if launcher else self._binary or find_cli("muse")
        if binary is None:
            raise MuseRpcError("the muse CLI is not installed")
        self._proc = await asyncio.create_subprocess_exec(
            *cli_argv(binary),
            *args,
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        record_cli(self._proc)
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]
        result = await self._request(
            "initialize",
            {"clientInfo": _CLIENT_INFO, "capabilities": {"requestedCapabilities": capabilities}},
        )
        missing = set(capabilities) - set((result or {}).get("grantedCapabilities") or [])
        if missing:
            raise MuseRpcError("update Muse Code to a version that supports session MCP servers")
        await self._send({"jsonrpc": "2.0", "method": "initialized"})

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message to Muse.

        Args:
            message: The message.

        Raises:
            MuseRpcError: When the process is gone.
        """
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise MuseRpcError("muse is not running")
        async with self._write_lock:
            try:
                self._proc.stdin.write(json.dumps(message).encode() + b"\n")
                await self._proc.stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise MuseRpcError("muse closed its input") from exc

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        """Send a request and wait for its result.

        Args:
            method: The method.
            params: The parameters.

        Returns:
            The result.

        Raises:
            MuseRpcError: On an error answer, a timeout, or when the process ends.
        """
        self._next_id += 1
        rpc_id = self._next_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[rpc_id] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_REQUEST_TIMEOUT_SECONDS):
                return await future
        except TimeoutError as exc:
            raise MuseRpcError(f"{method} timed out") from exc
        finally:
            self._waiters.pop(rpc_id, None)

    async def _command(self, method: str, params: dict[str, Any], minted_id: str | None = None) -> Any:
        """Send an MSP command: a session request with a fresh ``commandId``.

        Args:
            method: The method.
            params: The parameters without ``sessionId`` and ``commandId``.
            minted_id: A command id minted earlier, for ``turn/start``.

        Returns:
            The result.
        """
        session = {"sessionId": self._session_id} if self._session_id else {}
        return await self._request(method, {**session, **params, "commandId": minted_id or command_id()})

    async def _read_stdout(self) -> None:
        """Route every Muse line until the process closes stdout."""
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
                    future.set_exception(MuseRpcError("muse stopped"))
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
        """Dispatch one Muse line: a result, a server request or a notification.

        Args:
            message: The parsed line.
        """
        method = message.get("method")
        if method is None:
            future = self._waiters.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                error = message.get("error")
                if error is not None:
                    failure = MuseSkillError if error.get("code") == _NO_SKILL else MuseRpcError
                    future.set_exception(failure(str(error.get("message") or error)))
                else:
                    future.set_result(message.get("result"))
            return
        if "id" in message:
            # T3 answers the approval and question requests empty: the matching notifications carry the work.
            if method in ("approval/request", "userInput/request"):
                reply: dict[str, Any] = {"result": {}}
            else:
                reply = {"error": {"code": -32601, "message": f"unsupported request {method}"}}
            with contextlib.suppress(MuseRpcError):
                await self._send({"jsonrpc": "2.0", "id": message["id"], **reply})
            return
        params = message.get("params") or {}
        if method == "usage/changed":
            # The limits belong to the account, not the session, and can arrive between turns.
            global _last_usage
            if isinstance(params, dict):
                _last_usage = params
            return
        if params.get("sessionId") != self._session_id:
            return
        if method == "session/contextUsage":
            self._on_context(params)
        elif self._turn_id is not None:
            await self._on_notification(str(method), params)

    def _owns(self, turn_id: Any) -> bool:
        """Return whether a turn id is this turn or a turn Muse joined to it.

        Args:
            turn_id: The notification's turn id.

        Returns:
            Whether the notification belongs to the current turn.
        """
        return turn_id == self._turn_id or turn_id in self._joined

    async def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        """Turn one notification of the current turn into chat events.

        Args:
            method: The notification method.
            params: Its parameters.
        """
        turn_id = params.get("turnId")
        if method == "turn/started" and turn_id is not None and turn_id != self._turn_id:
            # T3: Muse runs a held or queued turn first and joins it to this one.
            self._joined.add(turn_id)
            return
        # A workflow child's approval carries the child's run id, not a session turn.
        child_approval = method.startswith("approval/") and params.get("subagentOrigin") is not None
        # T3: Muse compacts its latest run, so a compaction's events can carry another turn id.
        if turn_id is not None and not self._owns(turn_id) and not child_approval and not self._compacting:
            return
        if method in ("item/started", "item/updated", "item/completed"):
            self._on_item(params.get("item") or {})
        elif method == "item/delta":
            self._on_delta(params)
        elif method == "turn/completed" and turn_id == self._turn_id and not self._compacting:
            terminal = params.get("terminal")
            status = terminal if terminal in ("completed", "cancelled") else "failed"
            self._finish_turn(status, self._completed(params))
        elif method == "approval/requested":
            self._on_approval(params)
        elif method == "approval/updated":
            pending = self._pending.get(str(params.get("approvalId")))
            if pending is not None:
                pending.requirement_id = params.get("currentRequirementId")
                pending.choices = approval_choices(params.get("availableChoices") or [])
        elif method == "approval/resolved":
            self._pending.pop(str(params.get("approvalId")), None)
        elif method == "userInput/requested":
            event = question(params)
            self._questions[event.request_id] = list(params.get("questions") or [])
            self._events.put_nowait(event)
        elif method == "userInput/settled":
            self._questions.pop(str(params.get("userInputId")), None)
        elif method == "session/tokenUsage":
            self._on_tokens(params.get("usage") or {})
        elif method == "session/todoListChanged":
            self._on_todos(params.get("items") or [])
        elif method in ("turn/retryScheduled", "turn/modelRetryScheduled"):
            self._on_retry(params)

    def _on_context(self, params: dict[str, Any]) -> None:
        """Keep the context fill from ``session/contextUsage``, and send it during a turn.

        Args:
            params: The notification parameters.
        """
        used = params.get("usedTokens")
        if not isinstance(used, int):
            return
        window = params.get("windowTokens") or (self._context[1] if self._context else None)
        self._context = (used, window)
        if self._turn_id is not None:
            self._events.put_nowait(UsageUpdated(used, window, *self._tokens))

    def _on_tokens(self, usage: dict[str, Any]) -> None:
        """Send the last model call's token counts beside the context fill (T3 ``session/tokenUsage``).

        Args:
            usage: The notification's ``usage``.
        """
        cached = usage.get("cacheReadTokens")
        self._tokens = (
            usage.get("inputTokens"),
            usage.get("cachedTokens") if cached is None else cached,
            usage.get("outputTokens"),
            usage.get("reasoningTokens"),
        )
        # T3 reports token use only once Muse has said how full the context is.
        if self._context is not None:
            self._events.put_nowait(UsageUpdated(*self._context, *self._tokens))

    def _on_todos(self, items: list[dict[str, Any]]) -> None:
        """Send Muse's to-do list without cancelled or empty items (T3 ``session/todoListChanged``).

        Args:
            items: The list's items.
        """
        statuses: dict[str, Literal["pending", "in_progress", "completed"]] = {
            "completed": "completed",
            "inProgress": "in_progress",
        }
        steps = tuple(
            PlanStep(str(item.get("text")).strip(), statuses.get(str(item.get("status")), "pending"))
            for item in items
            if str(item.get("text") or "").strip() and item.get("status") != "cancelled"
        )
        self._events.put_nowait(PlanUpdated(steps))

    def _on_retry(self, params: dict[str, Any]) -> None:
        """Send a scheduled model retry as a notice (T3 ``turn/retryScheduled``).

        Args:
            params: The notification parameters.
        """
        status = params.get("httpStatus")
        cause = params.get("errorKind") if status is None else f"HTTP {status}"
        message = params.get("reason") or (f"Model request failed ({cause})" if cause else "Model request failed")
        delay = params.get("retryDelayMs")
        self._events.put_nowait(
            Notice("warning", str(message), "retry", delay / 1000 if isinstance(delay, (int, float)) else None)
        )

    def _on_item(self, item: dict[str, Any]) -> None:
        """Send what is new in one item revision.

        Args:
            item: The full item.
        """
        kind = str(item.get("kind"))
        if (
            item.get("turnId") is not None
            and not self._owns(item.get("turnId"))
            and not (self._compacting and kind == "compaction")
        ):
            return
        if kind in _HIDDEN_KINDS or (
            kind == "toolCall" and item.get("tool") in _TOOLS_WITH_NATIVE_ROWS and item.get("status") != "failed"
        ):
            return
        item_id = str(item.get("itemId"))
        seen = self._items.get(item_id)
        if seen is None:
            seen = self._items[item_id] = _Item(kind)
        seen.item = item
        if kind == "agentMessage":
            self._emit_text(seen, str(item.get("text") or ""), TextDelta)
        elif kind == "reasoning":
            self._emit_text(seen, "".join(item.get("summary") or []) or str(item.get("text") or ""), ReasoningDelta)
        elif kind == "compaction":
            self._on_compaction(item, seen)
        else:
            self._on_tool(item_id, item, seen)

    def _on_compaction(self, item: dict[str, Any], seen: _Item) -> None:
        """Report a finished compaction item (T3 ``compaction`` turn item).

        Args:
            item: The Muse item.
            seen: The item's record.
        """
        status = item_status(item)
        if status == "running" or seen.finished:
            return
        seen.finished = True
        summary = str(item.get("text") or "".join(item.get("summary") or []) or item.get("reason") or "")
        reason = str(item.get("failureReason") or item.get("reason") or "Muse could not compact the context.")
        if status == "completed":
            trigger = "manual" if item.get("trigger") == "manual" else "auto"
            self._events.put_nowait(ContextCompacted(trigger, summary))
            # The summary can drop the instructions, so the next message brings them again.
            _NOTES.pop(str(self._session_id), None)
        else:
            self._events.put_nowait(Notice("error", reason))
        # T3: the compaction item, not ``turn/completed``, ends a manual compaction turn.
        if self._compacting:
            end = (
                TurnCompleted(self._session_id)
                if status == "completed"
                else TurnCompleted(self._session_id, "interrupted")
                if status == "cancelled"
                else TurnCompleted(self._session_id, "error", reason)
            )
            self._finish_turn(status, end)

    def _finish_turn(self, status: str, event: TurnCompleted) -> None:
        """Close the turn's open tool items, then end the turn (T3 ``finish``).

        Args:
            status: The turn's T3 status: ``completed``, ``cancelled`` or ``failed``.
            event: The turn's end.
        """
        for item_id, seen in self._items.items():
            if not seen.started or seen.finished:
                continue
            # A subagent or workflow outlives a turn that ends well; T3 leaves it running.
            if seen.kind in ("subagent", "workflow") and status == "completed":
                continue
            # Unlike T3: without an exit code nothing proves that the command finished, so the turn shows it as lost.
            unproven = tool_presentation(seen.item)[0] == "command" and not isinstance(seen.item.get("exitCode"), int)
            if unproven and status == "completed":
                continue
            self._on_tool(item_id, seen.item, seen, status)
        self._turn_id = None
        self._compacting = False
        self._events.put_nowait(event)

    def _on_tool(self, item_id: str, item: dict[str, Any], seen: _Item, terminal: str | None = None) -> None:
        """Send a tool, subagent or workflow item's start and end.

        Args:
            item_id: The item id.
            item: The Muse item.
            seen: The item's record.
            terminal: The status of the turn that ends while the item still runs.
        """
        status = terminal or item_status(item)
        kind, changes = tool_presentation(item)
        if not seen.started:
            seen.started = True
            if seen.kind == "subagent":
                name, kind, args = (
                    "subagent",
                    "subagent",
                    {"prompt": _first_text(item.get("objective"), item.get("fallbackText"))},
                )
            else:
                name, args = str(item.get("tool") or seen.kind), _parse_args(item.get("args"))
            server, tool = mcp_name(name) if seen.kind != "subagent" else ("", "")
            self._events.put_nowait(
                ToolStarted(item_id, name, item_title(item), args, kind, mcp_server=server, mcp_tool=tool)
            )
        if seen.kind == "workflow":
            self._on_workflow_agents(item_id, item, status, seen)
        if status == "running" or seen.finished:
            return
        seen.finished = True
        exit_code = item.get("exitCode")
        self._events.put_nowait(
            ToolFinished(
                item_id,
                item_output(item, status, seen.output),
                status != "completed",
                changes if status == "completed" else (),
                exit_code if isinstance(exit_code, int) else None,
            )
        )

    def _on_workflow_agents(self, item_id: str, item: dict[str, Any], workflow: str, seen: _Item) -> None:
        """Send a workflow's agents as subagent tools under the workflow (T3 ``publishWorkflowAgents``).

        Args:
            item_id: The workflow item id.
            item: The workflow item.
            workflow: The workflow's T3 status.
            seen: The workflow's record.
        """
        latest = {child.get("childId"): child for child in item.get("children") or []}
        for index, child in enumerate(latest.values()):
            call_id = f"{item_id}:agent:{child.get('childId')}"
            # Later revisions drop the label; T3 keeps the last one seen.
            label = str(child.get("label") or "").strip()
            if label:
                seen.labels[call_id] = label
            if call_id not in seen.children:
                seen.children[call_id] = False
                title = seen.labels.get(call_id) or f"Agent {index + 1}"
                self._events.put_nowait(ToolStarted(call_id, "agent", title, {}, "subagent", item_id))
            terminal = child.get("terminal")
            # Muse marks a failed attempt with ``failureKind``, even when its terminal is ``completed``.
            if terminal == "completed" and child.get("failureKind") is None:
                status = "completed"
            elif terminal is not None:
                status = "cancelled" if terminal == "cancelled" else "failed"
            else:
                status = "running" if workflow == "running" else workflow
            if status == "running" or seen.children[call_id]:
                continue
            seen.children[call_id] = True
            reason = child.get("failureReason") or child.get("failureKind") or ""
            self._events.put_nowait(ToolFinished(call_id, str(reason), status != "completed"))

    def _emit_text(self, seen: _Item, text: str, event: type[TextDelta] | type[ReasoningDelta]) -> None:
        """Send the part of an item's text that the deltas did not send.

        Args:
            seen: The item's record.
            text: The item's full text so far.
            event: The event type to send.
        """
        if rest := unsent_text(text, seen.text):
            self._events.put_nowait(event(rest))
            seen.text = text

    def _on_delta(self, params: dict[str, Any]) -> None:
        """Send one streamed append to an item.

        Args:
            params: The ``item/delta`` parameters.
        """
        seen = self._items.get(str(params.get("itemId")))
        delta = str(params.get("delta") or "")
        if seen is None or not delta:
            return
        path = params.get("field") or "text"
        if path in ("output", "visibleOutput"):
            seen.output += delta
            if seen.started and not seen.finished:
                self._events.put_nowait(ToolOutputDelta(str(params.get("itemId")), delta))
        elif seen.kind == "agentMessage" and path == "text":
            seen.text += delta
            self._events.put_nowait(TextDelta(delta))
        elif seen.kind == "reasoning" and (path == "text" or str(path).startswith("summary.")):
            seen.text += delta
            self._events.put_nowait(ReasoningDelta(delta))

    def _on_approval(self, params: dict[str, Any]) -> None:
        """Ask the user about one approval (T3 ``publishRequest``).

        Args:
            params: The ``approval/requested`` parameters.
        """
        approval_id = str(params.get("approvalId"))
        subject = params.get("subject") or {}
        raw = params.get("rawArgs")
        title = str(subject.get("command") or subject.get("path") or params.get("toolName") or "")
        detail = raw if isinstance(raw, str) else json.dumps(raw) if raw is not None else ""
        pending = _Pending(
            approval_id, params.get("currentRequirementId"), approval_choices(params.get("availableChoices") or [])
        )
        self._pending[approval_id] = pending
        server, tool = mcp_name(str(params.get("toolName") or ""))
        event = ApprovalRequested(
            approval_id,
            _approval_kind(subject),
            title,
            detail,
            _parse_args(raw),
            session_scope=ApprovalDecision.ACCEPT_FOR_SESSION in pending.choices,
            options=tuple(decision for decision in ApprovalDecision if decision in pending.choices),
            mcp_server=server,
            mcp_tool=tool,
        )
        # T3: Muse does not pass allowAll to workflow children, so full access accepts for them.
        if params.get("subagentOrigin") is not None and self._mode is ChatMode.FULL_ACCESS:
            self._tasks.append(asyncio.create_task(self._accept_child(pending, event)))
        else:
            self._events.put_nowait(event)

    async def _accept_child(self, pending: _Pending, event: ApprovalRequested) -> None:
        """Accept a workflow child's approval in full access; show it when Muse refuses.

        Args:
            pending: The approval.
            event: The event that asks the user.
        """
        try:
            await self._decide(pending, ApprovalDecision.ACCEPT)
        except MuseRpcError:
            # Muse may settle or replace the approval while the accept is in flight.
            if self._pending.get(pending.approval_id) is pending:
                self._events.put_nowait(event)

    def _completed(self, params: dict[str, Any]) -> TurnCompleted:
        """Map ``turn/completed`` to the turn's end.

        Args:
            params: The notification parameters.

        Returns:
            The ``TurnCompleted``.
        """
        terminal = params.get("terminal")
        if terminal == "completed":
            return TurnCompleted(self._session_id)
        if terminal == "cancelled":
            return TurnCompleted(self._session_id, "interrupted")
        error = params.get("error") or {}
        # Muse gives a quota only for a used-up plan. A short limit is a ``turn/retryScheduled``.
        if isinstance(quota := error.get("quota"), dict):
            resets_at = quota.get("resetsAtMs")
            self._events.put_nowait(UsageLimitReached(resets_at / 1000 if isinstance(resets_at, int | float) else None))
        return TurnCompleted(self._session_id, "error", str(error.get("message") or params.get("reason") or terminal))

    async def _ensure_session(self, config: SessionConfig) -> None:
        """Start Muse with the runtime mode's launch flags, and open or resume its session.

        Args:
            config: The session config.
        """
        resume_id = config.resume_id
        self._mode = config.mode
        env = {**_env(), **config.env}
        await self._start(launch_args(config.mode), config.cwd, env, ["sessionMcp"], config.launcher)
        mcp = config.mcp
        session_config = {
            "mcpServers": {
                # T3: Muse's required default fails runs when the server is unreachable.
                mcp.name: {"transport": "streamableHttp", "mode": "optional", "url": mcp.url, "headers": mcp.headers()}
            }
        }
        profile = permission_profile(config.mode)
        if resume_id:
            self._session_id = resume_id
            try:
                await self._command(
                    "session/resume", {"excludeItems": True, "config": session_config, "permissionProfile": profile}
                )
            except MuseRpcError as exc:
                self._session_id = None
                raise MuseResumeError(str(exc)) from exc
            await self._command("session/setApprovalMode", {"mode": approval_mode(config.mode)})
            return
        self._session_id = command_id()
        model = config.model if config.model and config.model != DEFAULT_MODEL else None
        await self._command(
            "session/start",
            {
                "workspaceRoot": str(config.cwd),
                "config": session_config,
                **({"modelId": model} if model else {}),
                "providerId": _META,
                "approvalMode": approval_mode(config.mode),
                # A run's host keeps no session log, and Muse refuses a profile there: its launch flags decide.
                **({} if config.launcher else {"permissionProfile": profile}),
            },
        )
        self._model = model

    async def _select_model(self, model: str) -> None:
        """Select the turn's model with ``session/setModel``; ``default`` keeps the current one.

        Args:
            model: The model id.
        """
        if not model or model == DEFAULT_MODEL or model == self._model:
            return
        await self._command("session/setModel", {"model": {"modelId": model, "providerId": _META}})
        self._model = model

    async def _command_rows(self) -> tuple[dict[str, Any], ...]:
        """Read the skills of the open session, and add ``/compact``, which has a request of its own.

        Returns:
            The command rows; a skill's name is its selector.
        """
        result = await self._request("skill/list", {"sessionId": self._session_id})
        listed = result.get("skills") if isinstance(result, dict) else None
        rows = [skill for skill in listed or [] if isinstance(skill, dict)]
        return (
            {"name": _COMPACT},
            *(
                {
                    "name": skill.get("selector"),
                    "description": skill.get("description"),
                    "hint": skill.get("argumentHint"),
                    "aliases": skill.get("aliases"),
                }
                for skill in rows
            ),
        )

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        turn_id = command_id()
        unsupported = (
            "Muse does not support dedicated Plan mode"
            if config.interaction_mode == "plan"
            else "Muse Code does not support conversation rollback or forks"
            if config.fork or config.rollback_turns
            else None
        )
        if unsupported:
            yield TurnCompleted(self._session_id or config.resume_id, "error", unsupported)
            return
        effort = config.options.effort if config.options.effort in _EFFORTS else None
        typed = split_command(prompt.strip())
        compact = not config.attachments and typed is not None and typed[0].lower() == _COMPACT
        try:
            await self._ensure_session(config)
            # Muse has no field for instructions, so they go before the user's text, once per session.
            note = config.system_prompt
            send_note = bool(note) and _NOTES.get(str(self._session_id)) != note
            parts = [
                *([{"type": "text", "text": note}] if send_note else []),
                *prompt_parts(prompt, config.attachments),
            ]
            await self._select_model(config.model)
            if typed and not compact:
                rows = await self._command_rows()
                yield CommandsListed(rows)
                text, known = resolve_command(clean(rows), prompt.strip())
                skill = split_command(text) if known == "command" else None
                if skill:
                    # Muse reads a skill only from its own input part; as text it is a paid question to the model.
                    part = {"type": "skill", "selector": skill[0], **({"arguments": skill[1]} if skill[1] else {})}
                    parts = [*parts[: -len(prompt_parts(prompt, config.attachments))], part]
                    parts += prompt_parts("", config.attachments)
            if self._stop_requested:
                # A Stop during the setup sends no prompt, so no tool runs after it.
                yield TurnCompleted(self._session_id or config.resume_id, "interrupted")
                return
            self._items = {}
            self._joined = set()
            # A context fill before this turn's first token report must not resend the last turn's counts (SKY-1353).
            self._tokens = (None, None, None, None)
            self._turn_id = turn_id
            self._compacting = compact
            if compact:
                # T3 ``compactThread``: the compaction item ends the turn; only ``accepted`` starts one.
                result = await self._command("session/compact", {}, turn_id) or {}
                status = result.get("status")
                if status != "accepted":
                    self._turn_id = None
                    self._compacting = False
                    reason = (
                        str(result.get("reason") or "Muse has no context to compact.")
                        if status == "noop"
                        else f"Muse returned an unsupported compaction status: {status}"
                    )
                    yield TurnCompleted(self._session_id, "error", reason)
                    return
            else:
                if send_note:
                    _NOTES[str(self._session_id)] = note
                    if len(_NOTES) > _MAX_NOTES:
                        _NOTES.popitem(last=False)
                await self._command(
                    "turn/start",
                    {
                        "input": parts,
                        "displayText": prompt or "Image attachment",
                        "workspaceRoots": [str(config.cwd)],
                        "ifBusy": "queue",
                        **({"reasoningEffort": effort} if effort else {}),
                    },
                    turn_id,
                )
        except (MuseRpcError, OSError) as exc:
            # A Stop while ``session/compact`` waits already ended the turn and stopped the host.
            stopped = compact and self._turn_id is None
            # Muse refused the message, so the session may not hold the instructions that it brought.
            if not compact:
                _NOTES.pop(str(self._session_id), None)
            self._turn_id = None
            self._compacting = False
            failed = isinstance(exc, MuseResumeError)
            if isinstance(exc, MuseSkillError):
                yield TurnCompleted(self._session_id, "error", unknown_command=command_word(prompt.strip()))
            elif stopped:
                yield TurnCompleted(self._session_id, "interrupted")
            elif failed:
                # Like codex: a failed resume lets the caller run the turn again in a new session.
                yield TurnCompleted(None, "error", self._failure(str(exc)), resume_failed=True)
            else:
                yield TurnCompleted(self._session_id or config.resume_id, "error", self._failure(str(exc)))
            return
        while True:
            event = await self._events.get()
            if event is _EOF:
                self._turn_id = None
                await self._wait_exit()
                yield TurnCompleted(self._session_id, "error", self._failure("muse stopped"))
                return
            yield event
            if isinstance(event, TurnCompleted):
                return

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

        Raises:
            MuseRpcError: When Muse did not offer the decision; the request stays open (T3 ``decideApproval``).
        """
        pending = self._pending.get(request_id)
        if pending is None:
            return
        if decision not in pending.choices:
            raise MuseRpcError("Muse did not offer this approval decision")
        del self._pending[request_id]
        with contextlib.suppress(MuseRpcError):
            await self._decide(pending, decision)
        if decision is ApprovalDecision.CANCEL:
            await self.interrupt()

    async def _decide(self, pending: _Pending, decision: ApprovalDecision) -> None:
        """Send Muse's choice for one offered decision with ``approval/decide``.

        Args:
            pending: The approval.
            decision: A decision in ``pending.choices``.
        """
        await self._command(
            "approval/decide",
            {
                "approvalId": pending.approval_id,
                "requirementId": pending.requirement_id,
                "choiceId": pending.choices[decision],
            },
        )

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event with ``userInput/answer``.

        An empty or invalid answer, which Muse would reject, cancels the question instead.

        Args:
            request_id: The event's request id, the ``userInputId``.
            answers: The picked labels or typed text per question id.

        Returns:
            Whether the CLI got the answers.
        """
        questions = self._questions.pop(request_id, None)
        if questions is None:
            return False
        entries = [answer(raw, answers.get(str(raw.get("id"))) or []) for raw in questions]
        valid = all(entry is not None for entry in entries)
        try:
            if valid:
                await self._command("userInput/answer", {"userInputId": request_id, "answers": entries})
            else:
                await self._command(
                    "userInput/cancel", {"userInputId": request_id, "reason": "The user did not answer."}
                )
        except MuseRpcError:
            return False
        return valid

    async def steer(self, text: str) -> bool:
        """Add a message to the running turn with ``turn/steer`` (T3 ``steerTurn``).

        Args:
            text: The user's message.

        Returns:
            Whether Muse took the message into this turn.
        """
        turn_id = self._turn_id
        if turn_id is None or self._compacting:
            return False
        try:
            result = await self._command("turn/steer", {"expectedTurnId": turn_id, "input": prompt_parts(text, ())})
        except MuseRpcError:
            return False
        return (result or {}).get("turnId") == turn_id

    async def interrupt(self) -> None:
        """Stop the current turn with ``turn/interrupt``; T3 also stops the turns Muse joined to it.

        Muse cannot stop a compaction, so T3 stops the host; the next turn resumes the session.
        """
        if self._compacting:
            self._finish_turn("cancelled", TurnCompleted(self._session_id, "interrupted"))
            await self.close()
        elif self._turn_id is None:
            self._stop_requested = True
        else:
            with contextlib.suppress(MuseRpcError):
                for joined in list(self._joined):
                    await self._command("turn/interrupt", {"turnId": joined})
                await self._command("turn/interrupt", {"turnId": self._turn_id})

    async def close(self) -> None:
        """Kill Muse's process group. Safe to call twice."""
        proc, self._proc = self._proc, None
        if proc is not None:
            await stop_cli(proc, _STOP_GRACE_SECONDS)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def list_models(self) -> list[ProviderModel]:
        """Read Muse's models with ``model/list`` on a read-only host (T3 ``discoverMuseModels``).

        Returns:
            The ``meta`` models without duplicates, or ``[]`` when the CLI is missing or fails.
        """
        models: list[ProviderModel] = []
        seen: set[str] = set()
        try:
            with tempfile.TemporaryDirectory(prefix="skynet-muse-", ignore_cleanup_errors=True) as folder:
                try:
                    args = ["serve", "--disable-shell", "--disable-write", "--no-session-log"]
                    await self._start(args, Path(folder), _env(), [])
                    result = await self._request("model/list", {})
                    for row in result.get("models") or []:
                        model_id = str(row["modelId"])
                        if row.get("providerId") != _META or model_id in seen:
                            continue
                        seen.add(model_id)
                        label = str(row.get("displayLabel") or "").strip() or model_id
                        if label == model_id and label.startswith("muse-"):
                            label = " ".join(word[:1].upper() + word[1:] for word in label.split("-"))
                        variants = row.get("variants")
                        reported = variants if isinstance(variants, list) else _FALLBACK_EFFORTS
                        efforts = tuple(level for level in reported if level in _EFFORTS)
                        models.append(ProviderModel(model_id, label, efforts, modes=_MODES))
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except (MuseRpcError, OSError, KeyError, TypeError, AttributeError):
            return []
        return models

    async def list_commands(self, folder: Path) -> list[CliCommand]:
        """Read Muse's skills for a folder on a read-only host that keeps no session log.

        Args:
            folder: The folder.

        Returns:
            The commands.
        """
        try:
            args = ["serve", "--disable-shell", "--disable-write", "--no-session-log"]
            await self._start(args, folder, _env(), [])
            self._session_id = command_id()
            await self._command("session/start", {"workspaceRoot": str(folder), "providerId": _META})
            return clean(await self._command_rows())
        finally:
            await self.close()


class _MuseFactory:
    """The ``muse`` provider module hooks."""

    provider_id = PROVIDER_ID
    label = "Muse"
    binary = "muse"
    # No rollback: T3's Muse declares canRollbackThread false (provider-muse capabilities.ts).
    capabilities = frozenset({"attachments", "auto_review", "effort", "interrupt", "steer", "user_input", "todo_list"})

    def available(self) -> bool:
        """Return whether ``muse`` is on this host.

        Returns:
            Whether the binary was found.
        """
        return find_cli("muse") is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return Muse's models from ``model/list``.

        Returns:
            The models, or ``[]``.
        """
        return await MuseChatSession().list_models()

    async def list_commands(self, env: Mapping[str, str]) -> list[CliCommand]:
        """Return the CLI's slash commands, read in an empty folder so that no code of a project runs.

        Args:
            env: Not used: Muse has one account.

        Returns:
            The commands.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-muse-", ignore_cleanup_errors=True) as empty:
            return await MuseChatSession().list_commands(Path(empty))

    def create(self) -> MuseChatSession:
        """Return a new session.

        Returns:
            The session.
        """
        return MuseChatSession()


PROVIDER = _MuseFactory()
