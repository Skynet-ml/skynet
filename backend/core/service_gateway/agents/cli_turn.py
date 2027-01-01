"""Run one chat turn on a host coding CLI through the chat provider contract, as T3 Code does.

The Mac app can run a turn on the user's own coding CLI (``chat_providers``).
The CLI owns the model, the loop and its native tools, and pays for them
through its own sign-in. Skynet makes no model call for the turn, so nothing
is metered.

* **Tools.** A per-turn loopback MCP server (Streamable HTTP, a random
  bearer token) serves the program's tools, ``submit`` left out. Each call
  runs the program's own tool object, so approvals, ``tool_start`` /
  ``tool_end`` events and wizard writes are unchanged. The global ``/mcp``
  mount is not used: it has no approval wrappers.
* **Session.** The CLI runs in the chat's folder. The provider's resume id
  is kept in a small file in the chat's workspace, so the next turn
  continues the CLI's own session and sends only the new message. The file
  also counts the session's completed turns, and each turn reports its index
  (``cli_session``) for its user row. A forked chat holds a copy of its
  source's file and a fork marker (``CLI_FORK_FILE``) that names the index
  to keep: its first turn forks the session and drops the source session's
  later turns, counted from the source's file at that time, so the source's
  session never changes. A session that cannot be resumed, forked or rolled
  back, or a count that cannot be trusted, gives way to a new session that
  gets the whole history, as T3's fork of a busy thread does.
* **Approvals.** The CLI's own approval requests go to the user through the
  caller's ``approve`` callback; several can wait at the same time. The CLI's
  questions go to the user through ``ask_input`` the same way. A card that
  still waits when the turn ends gets ``approval_expired``, as in T3.
* **Events.** Every provider event maps to one chat stream event. Text deltas
  are coalesced as T3's ``ProviderTextDeltaCoalescer`` does, so the UI does
  not get one event per token.
* **Reply.** A provider that marks its text phases gives the ``final`` text.
  Otherwise the text after the last tool call is the reply.
* **Steering.** A provider with the ``steer`` capability gets the user's
  mid-turn messages; any other provider leaves them for the next turn.
* **Stop.** A cancelled turn interrupts the CLI, waits a short time for its
  end, and then closes it. A provider with the ``stop_subagent`` capability
  can stop one running subagent through ``SubagentStops``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import json
import logging
import re
import secrets
import socket
import tempfile
import threading
import time
import uuid
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePath
from typing import Any, Literal, cast

import uvicorn
from dspy.adapters.base import _tool_result_content
from dspy.utils.exceptions import format_error_for_lm
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.types import Message, Receive, Scope, Send

from ...async_tasks import log_failure
from ...config import settings
from ...exceptions import ServiceError
from ...local import cli_accounts, cli_busy, cli_quota, cli_settings, cli_suggestion, cli_update
from ...local.chat_providers import antigravity_sign_in, registry
from ...local.chat_providers.base import (
    APPROVAL_ENDED,
    COMMAND_WITHOUT_HISTORY,
    ROLLBACK_CAPABILITIES,
    SESSION_RESTARTED,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    ChatProvider,
    CommandsListed,
    ContextCompacted,
    ContextCompacting,
    GoalUpdated,
    InteractionMode,
    McpEndpoint,
    Notice,
    PlanUpdated,
    PromptSuggestions,
    ProposedPlan,
    ProviderEvent,
    ProviderFactory,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SessionTitled,
    SubagentOutcome,
    SubagentStopper,
    TextDelta,
    ToolFinished,
    ToolImage,
    ToolOutputDelta,
    ToolsListed,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
)
from ...local.chat_providers.kept_clis import (
    LOST_CHAT_REWOUND,
    LOST_CLI_CLOSED,
    LOST_ENDS_WITH_REPLY,
    LOST_NEXT_MESSAGE,
    LOST_SETTINGS_CHANGED,
    ScheduledPrompt,
    account_folder,
    end_before_turn,
    end_session,
    login_count,
    running_background_calls,
    scheduled_prompts,
    stop_background_call,
)
from ...local.claude_chrome import chrome_on, mac_signed_in
from ...local.cli_accounts import FIRST, AccountError
from ...local.cli_commands import clean, is_path, remember, split_command, version_stamp
from ...local.cli_login_folders import claude_login_token
from ...local.cli_token_pricing import RateTable, estimate_cost_usd, rate_table
from ...storage.artifacts import HalfCharacterJoiner, make_well_formed
from .agent_program import SUBMIT_TOOL, AgentProgram
from .attachment_sandbox import local_workspace, path_name
from .browser_tools import CONCURRENT_BROWSER_TOOLS
from .deferred_tools import (
    CALL_TOOL,
    CORE_TOOLS,
    SEARCH_TOOL,
    DeferredTools,
    call_tool_spec,
    proxied_call,
    search_text,
)
from .host_shell import SYSTEM_NAME
from .local_command_runner import END_OUTPUT_CHARS, STOPPED_BY_USER, chat_deleted, mark_chat_deleted
from .model_text import mark_model_text, model_text, read_marks
from .pi_bridge import _TURN_STOP, _LoopbackServer
from .pi_react import CONCURRENT_TOOLS, _in_thread
from .skills import SKILL_TOOL
from .steering import SteerInbox, steer_applied
from .subagent_runs import SUBAGENT_TASKS_TOOL, TOOL_REQUEST, ToolRequest, cut_utf16
from .subagents import SUBAGENT_TOOL, run_as_subagent, subagent_of_path
from .todo_tools import TODO_WRITE_TOOL
from .tool_images import result_images

logger = logging.getLogger(__name__)

MCP_SERVER_NAME = "skynet"

# The user's answer to one native approval: approved, and the scope ``once``, ``conversation`` or ``cancel``.
Approve = Callable[[dict[str, Any]], Awaitable[tuple[bool, str]]]
# The user's answers to the CLI's questions: question id to the picked labels or the typed text.
AskInput = Callable[[list[dict[str, Any]]], Awaitable[dict[str, list[str]]]]

# The chat's host CLI session, in its workspace (``read_session_start``).
CLI_SESSION_FILE = "cli-session.json"
# Next to a forked chat's session file:
# ``{"resume_id": <the copied id>, "session": <count key>, "keep_turns": <n>, "source": <source session file>}``.
CLI_FORK_FILE = "cli-fork.json"
# The folder in a chat's workspace that holds one folder, with its own session file, for each tagged helper.
_HELPERS_FOLDER = "helpers"
# How a session file names the CLI's first account, also in a file from before a CLI could have more accounts.
DEFAULT_CLI_ACCOUNT = "default"

# The session files of the turns that run now. A fork never counts a source turn that has not ended.
_RUNNING_TURNS: set[str] = set()


@dataclass(frozen=True)
class _RunningCli:
    """One CLI that runs now for a chat: its turn's own CLI, or a helper agent's."""

    loop: asyncio.AbstractEventLoop
    provider: ChatProvider
    # Whether the CLI runs work past a turn.
    background_work: bool


# By chat id, not by session file: a helper's session file does not name its chat, and a deleted chat must
# stop the helper too.
_RUNNING_PROVIDERS: dict[str, list[_RunningCli]] = {}
_RUNNING_LOCK = threading.Lock()
# The actions each stored chat's user allowed for the session, by session file, folder and mode
# (T3 ``acceptForSession`` holds for one thread in one runtime mode).
# T3 keeps one CLI process for all turns; Skynet starts one for each turn, so the chat keeps them until the app stops.
_SESSION_ALLOWED: dict[str, set[str]] = {}
# The session allowances of each chat that no longer hold, by session file, and whether the chat said so.
_SESSION_ENDED: dict[str, dict[str, bool]] = {}
# One turn of a chat at a time: an edit sent while the stopped turn still ends must read the
# session that turn leaves, and two turns must not resume one CLI session together.
_CHAT_TURN_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

# T3's Claude adapter flushes coalesced text every 50 ms.
_TEXT_FLUSH_SECONDS = 0.05
# How long a stopped turn waits for the CLI to end before it is closed.
_INTERRUPT_GRACE_SECONDS = 3.0
# A turn that ends waits this long for a price table that is still downloading, then sends no cost.
_PRICE_WAIT_SECONDS = 1.0
# How often a steerable turn looks for the user's new messages.
_STEER_POLL_SECONDS = 0.5
# The stop route waits a little longer than the provider's own two-second wait for the outcome.
_SUBAGENT_STOP_WAIT_SECONDS = 5.0
# The start of a Codex ``$skill`` or ``[@plugin](plugin://id)`` mark. A ``${NAME}`` starts none.
_CODEX_MENTION = re.compile(r"\$(?=[A-Za-z0-9_:-])|\[(?=@)")
# A text can already hold one of the escapes. Its backslash is then an escape too, so each text can be read back.
_CODEX_ESCAPE = re.compile(r"\\(?=u0024|u002f|u0040|u005b|u005c)")
# What a CLI can act on in a text that a model wrote. The Claude CLI attaches the file of an ``@path`` and asks nobody.
_MODEL_MENTION = re.compile(f"{_CODEX_MENTION.pattern}|@")
_MODEL_ESCAPED = re.compile(f"{_MODEL_MENTION.pattern}|/|{_CODEX_ESCAPE.pattern}")
_CODEX_ESCAPE_NOTE = (
    "\n\nThis message holds escapes: \\u0024 stands for a dollar sign, \\u002f for a slash, \\u0040 for an at sign, "
    "\\u005b for an opening square bracket and \\u005c for a backslash. Read each of them once, from left to right, "
    "also after another backslash. So \\u005cu0024 is not a dollar sign: it is a backslash and then the text u0024. "
    "All other text means what it says."
)
# A ``/name`` that stands alone in a text. A path such as ``/Users/me`` is none.
_COMMAND_SLASH = re.compile(r"(?<!\S)/(?=[^\s/]+(?:\s|$))")
_LIVE_USAGE_SECONDS = 5.0
# A CLI can announce a retry and never go on. It is longer than the stall handling of any CLI, as in T3.
_RETRY_STALL_SECONDS = 15 * 60.0


class TurnInterruptedError(Exception):
    """A CLI turn ended with no answer of its own; it carries the reply so far.

    The user's Cancel on an approval ends a turn this way, and so do a wake
    whose kept CLI is gone and a chat deleted before its CLI starts.
    """

    def __init__(self, reply: str) -> None:
        """Keep the reply the CLI gave before the turn ended.

        Args:
            reply: The reply so far; often empty, as a tool call drops the plan text before it.
        """
        super().__init__("the turn was interrupted")
        self.reply = reply


@dataclass(frozen=True)
class AttachedFile:
    """A file the user attached to the turn, as stored bytes."""

    name: str
    mime_type: str
    data: bytes


class InputAnswers(dict[str, list[str]]):
    """The user's answers to a CLI's questions, with the files attached to them.

    It is the plain answers map, so the wait for the answers stays the same with and without files.
    """

    def __init__(self, answers: dict[str, list[str]], files: dict[str, tuple[AttachedFile, ...]] | None = None) -> None:
        """Keep the answers and the files.

        Args:
            answers: Question id to the picked labels or the typed text.
            files: Question id to the files of its answer.
        """
        super().__init__(answers)
        self.files = files or {}


@dataclass(frozen=True)
class CliTurnSettings:
    """The composer's per-turn options for a host CLI turn.

    A provider gets an option only when it declares the matching capability.

    Attributes:
        effort: The reasoning-effort pick, or ``None`` for the CLI's default.
        fast_mode: Whether the CLI's fast mode is on.
        model_options: The picked values of the model's own options (``ModelOption``), by option id.
        interaction_mode: ``plan`` asks the CLI for a plan only.
        code_mode: Turn on the CLI's own code mode, where Skynet knows how. ``False`` changes nothing.
        prompt_suggestions: Whether Claude Code writes the user's next message after the turn.
        plan_required: Whether a ``plan`` turn must fail when the CLI cannot enforce its plan mode.
        rewind: Whether the turn rewinds the resumed session to the turns that ``keep`` names.
            A CLI without ``rollback`` starts a new session with the kept history instead.
        keep: For a rewind, the session key and completed turns of the last kept turn (T3 counts
            provider turns, and a steer runs inside its turn). ``None`` replays the kept history
            in a new session, because the kept turns cannot be found in the session.
        files: The turn's attached files.
        title_message: The first message of a new chat, for a CLI that names its sessions; empty asks no title.
        title: The chat's stored title, for a CLI that lists its sessions by name.
        on_title: Saves the title the CLI wrote, or ``None`` when the turn asks no title.
        wake: The turn streams what the chat's kept CLI began by itself after its background tasks.
        on_wake: Starts a wake turn when the kept CLI begins a turn by itself, or ``None``.
        on_background_end: Stores the background work that ended while no turn ran, and the notice about a
            reply that was lost with the CLI, or ``None``.
        account: The CLI account that the user picked, or ``None`` for the chat's own account.
        account_chat: For a subagent, the folder of the chat whose accounts it uses, or ``None``. A helper's own
            session file is in another folder, which never holds the user's choice.
        subagent: The turn is a subagent's: it takes no paused account and offers no other account.
        store_image: Stores an image of a tool with the chat's files and returns its entry for the call, or ``None``.
    """

    effort: str | None = None
    fast_mode: bool = False
    model_options: Mapping[str, str | bool] = dataclasses.field(default_factory=dict)
    interaction_mode: InteractionMode = "default"
    code_mode: bool = False
    prompt_suggestions: bool = False
    plan_required: bool = False
    rewind: bool = False
    keep: tuple[str, int] | None = None
    files: tuple[AttachedFile, ...] = ()
    title_message: str = ""
    title: str = ""
    on_title: Callable[[str], Awaitable[None]] | None = None
    wake: bool = False
    on_wake: Callable[[], asyncio.Task[None] | None] | None = None
    on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = None
    account: str | None = None
    account_chat: Path | None = None
    subagent: bool = False
    # Not an option that the user picks, so it does not make two settings differ.
    store_image: Callable[[ToolImage], dict[str, Any]] | None = dataclasses.field(default=None, compare=False)


# Tools that a CLI with its own tool search also has itself, so Skynet's copies wait for a search.
_CLI_OWN_TOOLS = frozenset({TODO_WRITE_TOOL, SUBAGENT_TOOL, SUBAGENT_TASKS_TOOL, SKILL_TOOL})


# Where the ASGI scope carries the ``ToolRequest``, and the largest body that can be a cancel notice.
_REQUEST_KEY = "skynet.tool_request"
_CANCEL_BODY_BYTES = 4096


def _cancelled_request(body: bytes) -> str | int | None:
    """Read which call an MCP message cancels.

    Args:
        body: The message.

    Returns:
        The call's JSON-RPC id, or ``None`` when the message is no cancel notice.
    """
    try:
        message = json.loads(body)
    except ValueError:
        return None
    if not isinstance(message, dict) or message.get("method") != "notifications/cancelled":
        return None
    params = message.get("params")
    request_id = params.get("requestId") if isinstance(params, dict) else None
    return request_id if isinstance(request_id, (str, int)) else None


class _ToolServer:
    """The per-turn MCP server over a program's tools."""

    def __init__(
        self,
        react: AgentProgram,
        token: str,
        subagent_excluded: frozenset[str] = frozenset(),
        *,
        tool_search: bool = False,
    ) -> None:
        """Bind the server to one turn.

        Args:
            react: The turn's program.
            token: The bearer token the CLI must send.
            subagent_excluded: The tools that a subagent's calls do not get, as on the remote path.
            tool_search: Whether the CLI defers tools itself, so it gets the full list with the core marked.
        """
        self._token = token
        self._tools = {name: tool for name, tool in react.tools.items() if name != SUBMIT_TOOL}
        self._subagent_excluded = subagent_excluded
        self._tool_search = tool_search
        self._deferred = DeferredTools(
            (tool.format_as_litellm_function_call()["function"] for tool in self._tools.values()),
            CORE_TOOLS - _CLI_OWN_TOOLS if tool_search else CORE_TOOLS,
        )
        self._lock = asyncio.Lock()
        # The browser calls that run side by side now; ``_no_shared`` is set when there is none.
        self._shared = 0
        self._no_shared = asyncio.Event()
        self._no_shared.set()
        self.stop = threading.Event()
        self._stops = (*_TURN_STOP.get(), self.stop)
        # The calls that run now, by the caller's path and JSON-RPC id. The MCP server is stateless,
        # so a cancel notice does not reach the call by itself.
        self._requests: dict[tuple[str, str | int], ToolRequest] = {}
        self._server: Server = Server("skynet")
        self._server.list_tools()(self._list_tools)
        self._server.call_tool(validate_input=False)(self._call_tool)
        self.manager = StreamableHTTPSessionManager(self._server, stateless=True)

    @property
    def names(self) -> list[str]:
        """Return the served tool names.

        Returns:
            The names, ``submit`` left out.
        """
        proxies = [SEARCH_TOOL, CALL_TOOL] if self._deferred and not self._tool_search else []
        return [*self._tools, *proxies]

    def _subagent(self) -> str | None:
        """Return the subagent call that the current request comes from.

        Returns:
            The subagent call's id, or ``None`` for a call from the parent.
        """
        request = self._server.request_context.request
        return subagent_of_path(request.url.path) if request is not None else None

    def _served(self, subagent: str | None) -> list[str]:
        """Return the tool names that one caller gets.

        Args:
            subagent: The calling subagent, or ``None`` for the parent.

        Returns:
            The names, the parent-only tools left out for a subagent.
        """
        return [name for name in self._tools if subagent is None or name not in self._subagent_excluded]

    def _hidden(self, subagent: str | None) -> frozenset[str]:
        """Return the tool names that a search keeps from one caller.

        Args:
            subagent: The calling subagent, or ``None`` for the parent.

        Returns:
            The parent-only names for a subagent, or none for the parent.
        """
        return frozenset() if subagent is None else self._subagent_excluded

    async def _list_tools(self) -> list[types.Tool]:
        """List the program's tools as the model sees them.

        Returns:
            One MCP tool per tool the caller gets.
        """
        subagent = self._subagent()
        proxied = bool(self._deferred) and not self._tool_search
        specs = [
            self._tools[name].format_as_litellm_function_call()["function"]
            for name in self._served(subagent)
            if not (proxied and self._deferred.waiting(name))
        ]
        if proxied:
            specs += [self._deferred.search_spec(self._hidden(subagent)), call_tool_spec()]
        return [
            types.Tool(
                name=spec["name"],
                description=spec.get("description") or "",
                inputSchema=spec.get("parameters") or {"type": "object", "properties": {}},
                # Claude Code loads the server's tools at once, except the ones marked here.
                _meta={"anthropic/alwaysLoad": False} if self._deferred.waiting(spec["name"]) else None,
            )
            for spec in specs
        ]

    async def _call_tool(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        """Run one tool call with the program's own tool object.

        Calls run one at a time, as on the Pi loop: the approval wrappers
        expect one pending call per turn. ``subagent`` calls run side by side,
        also as on the Pi loop: each one waits for a whole turn of its own.
        So do the browser calls that need no order, see :meth:`_place`.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The result text, marked as an error when the call failed.
        """
        _TURN_STOP.set(self._stops)
        context = self._server.request_context
        if context.request is None:
            return await self._run_tool(name, args)
        request = context.request.scope[_REQUEST_KEY]
        TOOL_REQUEST.set(request)
        key = (context.request.url.path, context.request_id)
        self._requests[key] = request
        try:
            return await self._run_tool(name, args)
        finally:
            if self._requests.get(key) is request:
                del self._requests[key]

    @contextlib.asynccontextmanager
    async def _place(self, name: str) -> AsyncGenerator[None]:
        """Hold a call's place among the turn's calls.

        A browser call that needs no order waits for the calls before it, then lets the next one start.
        Any other call runs alone, after all of those end. ``subagent`` calls take no place.

        Args:
            name: The tool name.

        Yields:
            Nothing; the call runs inside.
        """
        if name in CONCURRENT_BROWSER_TOOLS:
            async with self._lock:
                self._shared += 1
                self._no_shared.clear()
            try:
                yield
            finally:
                self._shared -= 1
                if not self._shared:
                    self._no_shared.set()
        elif name in CONCURRENT_TOOLS:
            yield
        else:
            async with self._lock:
                await self._no_shared.wait()
                yield

    async def _run_tool(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        """Run one tool call under the caller's stop and request.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The result text, marked as an error when the call failed.
        """
        subagent = self._subagent()
        if self._deferred and not self._tool_search:
            if name == SEARCH_TOOL:
                # The CLI read its tool list at the start, so the tools stay deferred and run through the proxy.
                return _result(search_text(self._deferred.search(args, self._hidden(subagent)), schemas=True))
            if name == CALL_TOOL:
                name, args = proxied_call(args)
        name, args = make_well_formed(name), make_well_formed(args)
        async with self._place(name):
            served = self._served(subagent)
            if name not in served:
                # A bare "Unknown tool" left the agent claiming the action happened anyway (SKY-745).
                return _result(f"Unknown tool: {name}. You can call: {', '.join(served)}.", is_error=True)
            tool = self._tools[name]
            # A subagent's call runs under its call id, so its rows show inside the subagent's row.
            func = tool if subagent is None else functools.partial(run_as_subagent, subagent, tool)
            try:
                # Gated tools block on the event loop for approvals, so they run off it.
                value = await _in_thread(func, args)
            except Exception as error:
                return _result(
                    f"Execution error in {name}: {format_error_for_lm(error, traceback_frames=5)}", is_error=True
                )
            # Host CLIs (Claude Code, Codex, Gemini) read MCP image content, so screenshots reach the model.
            return _result(_tool_result_content(value), images=result_images(value))

    async def asgi(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the bearer token, then hand the request to the MCP transport.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http":
            return
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        if not secrets.compare_digest(header, f"Bearer {self._token}"):
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        request = ToolRequest()
        body = bytearray()

        async def watched_receive() -> Message:
            """Read the caller's next message, and see a hang-up and a cancel notice.

            Returns:
                The message.
            """
            message = await receive()
            if message["type"] == "http.disconnect":
                request.gone.set()
            elif len(body) <= _CANCEL_BODY_BYTES:
                body.extend(message.get("body", b""))
                if not message.get("more_body") and len(body) <= _CANCEL_BODY_BYTES:
                    cancelled = _cancelled_request(bytes(body))
                    call = None if cancelled is None else self._requests.get((scope["path"], cancelled))
                    if call is not None:
                        call.gone.set()
            return message

        async def watched_send(message: Message) -> None:
            """Send a part of the answer, and note when the caller has the tool's result.

            Args:
                message: The part.
            """
            await send(message)
            # A client can hang up right after the result, so this does not wait for the end of the stream.
            # A keep-alive comment has no data.
            if request.receipts and b"data:" in message.get("body", b""):
                request.answered()

        await self.manager.handle_request({**scope, _REQUEST_KEY: request}, watched_receive, watched_send)


def _result(text: str, *, is_error: bool = False, images: tuple[tuple[str, str], ...] = ()) -> types.CallToolResult:
    """Wrap a tool's text, and its images, as an MCP result.

    Args:
        text: The result text.
        is_error: Whether the call failed.
        images: Each image as (MIME type, base64 data).

    Returns:
        The result.
    """
    content: list[types.TextContent | types.ImageContent] = [
        types.TextContent(type="text", text=make_well_formed(text))
    ]
    content += [types.ImageContent(type="image", data=data, mimeType=mime) for mime, data in images]
    return types.CallToolResult(content=list(content), isError=is_error)


@contextlib.asynccontextmanager
async def _serve(tools: _ToolServer) -> AsyncGenerator[str]:
    """Serve the turn's MCP server on an ephemeral loopback port for the block's duration.

    Args:
        tools: The turn's server.

    Yields:
        The MCP endpoint URL.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    # A bound method reads as an ASGI2 app to uvicorn's guess, so the interface is set.
    config = uvicorn.Config(
        tools.asgi, interface="asgi3", lifespan="off", log_config=None, access_log=False, log_level="warning"
    )
    server = _LoopbackServer(config)
    try:
        async with tools.manager.run():
            task = asyncio.ensure_future(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        task.result()
                        raise ServiceError("The tool server for the CLI turn stopped before it started.")
                    await asyncio.sleep(0.01)
                yield f"http://127.0.0.1:{port}/mcp"
            finally:
                # A tool thread does not stop on a cancel; it sees this through ``turn_stopped``.
                tools.stop.set()
                server.should_exit = True
                server.force_exit = True
                with contextlib.suppress(Exception):
                    await task
    finally:
        sock.close()


def turn_prompt(history: list[dict], fields: dict[str, Any], inert: bool = False) -> str:
    """Write the turn's user message: the earlier turns, then the turn's input fields.

    A turn with no CLI session to resume carries the conversation so far. Marks tell the user's own text from
    the earlier replies, the summary of a compaction and the app's own fields, which hold text that a model wrote.

    Args:
        history: Earlier ``{role, content}`` turns, oldest first.
        fields: The turn's inputs by name, the user's message last.
        inert: Whether the ``/`` commands in the earlier turns need marks, for a CLI that runs a command
            anywhere in a prompt.

    Returns:
        The prompt text.
    """
    parts = []
    # Of a reply's tool calls, a CLI gets only what the commands printed, so a stopped reply can hold nothing.
    spoken = [turn for turn in history if turn.get("content") or turn.get("commands") or turn["role"] != "assistant"]
    if turns := "\n\n".join(f"{turn['role']}: {_replayed(turn, inert)}" for turn in spoken):
        parts.append(f"<conversation>\n{turns}\n</conversation>")
    *context, message = fields.items()
    parts += [f"<{name}>\n{model_text(str(value))}\n</{name}>" for name, value in context]
    parts.append("<{0}>\n{1}\n</{0}>".format(*message))
    return "\n\n".join(parts)


def _replayed(turn: dict, inert: bool) -> str:
    """Write an earlier turn for a session that does not hold it.

    Args:
        turn: The ``{role, content}`` turn, with the ``model_parts`` of a user turn and the ``commands`` of a reply.
        inert: Whether the user's own ``/`` commands get marks too, see :func:`turn_prompt`.

    Returns:
        The turn's text. Only the user's own text has no marks.
    """
    text = turn.get("content") or ""
    if turn["role"] != "user":
        return model_text("\n\n".join(filter(None, [*(turn.get("commands") or ()), text])))
    parts = [*(turn.get("model_parts") or ())]
    if inert:
        # An old command already ran, or it was for another CLI.
        parts += [(found.start(), found.end()) for found in _COMMAND_SLASH.finditer(text)]
    return mark_model_text(text, parts)


def typed_text(message: str) -> str:
    """Take the ``$skill`` names that a model wrote out of the user's message.

    Args:
        message: The user's message, with the app's marks.

    Returns:
        The message with no marks, where only the user's own ``$`` and ``&`` signs stay.
    """
    clean, written = read_marks(message)
    # An HTML entity such as `&#36;` also writes a `$`.
    return "".join(" " if model and char in "$&" else char for char, model in zip(clean, written, strict=True))


def _user_text(text: str, anywhere: bool = False) -> str:
    """Take the marks off a message, and keep the text that a model wrote from a command, a file or a skill.

    Every CLI gets the same escapes: an ACP agent can be Claude or Codex behind an adapter. A ``/`` command
    works only at the start of a message in most CLIs, so only that slash is an escape there.

    Args:
        text: A message, or a prompt that holds messages.
        anywhere: Whether the CLI also runs a ``/`` command inside a message.

    Returns:
        The text with no marks. The names that a model wrote are escapes; the user's own ``@path`` or ``$skill`` works.
    """
    clean, written = read_marks(text)
    first = len(clean) - len(clean.lstrip())
    slashes = {first} if clean.startswith("/", first) else set()
    if anywhere:
        slashes |= {found.start() for found in _COMMAND_SLASH.finditer(clean)}
    command = any(written[at] for at in slashes)
    named = command or any(written[part.start()] for part in _MODEL_MENTION.finditer(clean))
    # A message that itself ends with the line would otherwise look like an escaped one.
    if not named and not clean.endswith(_CODEX_ESCAPE_NOTE):
        return clean

    def escaped(part: re.Match[str]) -> str:
        """Write one matched character as an escape when it must be one.

        Args:
            part: The match.

        Returns:
            The escape, or the character itself.
        """
        at = part.start()
        acts = written[at] and (part[0] != "/" or at in slashes)
        return f"\\u{ord(part[0]):04x}" if part[0] == "\\" or acts else part[0]

    return _MODEL_ESCAPED.sub(escaped, clean) + _CODEX_ESCAPE_NOTE


def _skynet_tool(event: ApprovalRequested | ToolStarted, tools: set[str]) -> bool:
    """Tell whether a CLI event is a call to one of Skynet's MCP tools.

    Only the server and tool that the provider took from the CLI protocol count. A
    bare tool name or a tool argument can come from another MCP server, which must
    keep its own approval card.

    Args:
        event: The CLI's approval request or tool call.
        tools: The names Skynet's MCP server serves.

    Returns:
        True when the server is exactly Skynet's and the tool is a served tool.
    """
    return event.mcp_server == MCP_SERVER_NAME and event.mcp_tool in tools


def rollback_refused(
    pick: str | None, state_file: Path | None, keep: tuple[str, int] | None, cwd: Path | None = None
) -> bool:
    """Tell whether a rewind must be refused, as T3's ``ensureRollback`` refuses Muse.

    T3 refuses every rewind of a CLI that cannot take back turns. Skynet refuses one
    only while the chat holds such a CLI's session, with a trusted turn count, that the
    rewind would cut: the turn would leave that session and replay the kept history in
    a new one. With no such session (a failed or stopped turn leaves no count, a
    pending fork, another folder), nothing is lost, so the rewind runs.

    Args:
        pick: The composer's model pick.
        state_file: The chat's session file, or ``None`` for a chat that is not stored.
        keep: The session index of the last kept turn, or ``None`` when no kept turn has one.
        cwd: The turn's folder; ``None`` when the caller does not know it yet, which also
            refuses for a session of another folder, as T3 refuses every Muse rewind.

    Returns:
        True when the pick's CLI declares no rollback, the chat holds that CLI's counted
        session for the folder, and the kept turns are not all of that session's turns.
    """
    resolved = registry.resolve(pick)
    if resolved is None or resolved[0].capabilities & ROLLBACK_CAPABILITIES or state_file is None:
        return False
    state = read_cli_file(state_file) or {}
    resume_id = state.get("resume_id")
    if not resume_id or not _session_matches(state, resolved[0].provider_id, cwd, None):
        return False
    # A rewind of a pending fork resumes only through a rollback, which this CLI does not have.
    marker = read_cli_file(state_file.with_name(CLI_FORK_FILE)) or {}
    if marker.get("resume_id") == resume_id:
        return False
    session, turns = state.get("session"), _count(state.get("turns"))
    # A session with no trusted count (a stopped turn) is not resumed by a rewind.
    if not isinstance(session, str) or turns is None:
        return False
    return keep is None or keep != (session, turns)


def cli_session_key(provider_id: str, cwd: PurePath, account: str = FIRST) -> dict[str, str]:
    """Return what a stored CLI session belongs to; another value of any part starts a new session.

    Args:
        provider_id: The CLI.
        cwd: The turn's folder.
        account: The CLI account that holds the session.

    Returns:
        The key's fields, as the session file stores them.
    """
    return {
        "provider": provider_id,
        "account": DEFAULT_CLI_ACCOUNT if account == FIRST else account,
        "cwd": str(cwd),
    }


def _session_matches(state: dict[str, Any], provider_id: str, cwd: Path | None, account: str | None) -> bool:
    """Tell whether a stored session belongs to a turn's CLI, account and folder.

    Args:
        state: The session file's object.
        provider_id: The turn's CLI.
        cwd: The turn's folder, or ``None`` to accept any folder.
        account: The turn's account, or ``None`` to accept any account.

    Returns:
        True when the turn can continue the session.
    """
    key = cli_session_key(provider_id, cwd or Path(), account or FIRST)
    if cwd is None:
        del key["cwd"]
    if account is None:
        del key["account"]
    # A file from before the account field holds a session of the only account there was.
    return key.items() <= {"account": DEFAULT_CLI_ACCOUNT, **state}.items()


def read_cli_file(path: Path) -> dict[str, Any] | None:
    """Read a session file or a fork marker.

    Args:
        path: The file.

    Returns:
        Its object, or ``None`` when it is missing or cannot be read.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def cli_turn_running(state_file: Path) -> bool:
    """Tell whether a turn of the chat with this session file runs now.

    Args:
        state_file: The chat's session file.

    Returns:
        True while the turn runs.
    """
    with _RUNNING_LOCK:
        return str(state_file) in _RUNNING_TURNS


async def stop_cli_background_call(conversation_id: str, call_id: str) -> SubagentOutcome | None:
    """Stop background work of a chat's CLI or its helper's, during a turn or while the CLI is kept between turns.

    Args:
        conversation_id: The chat.
        call_id: The call that started the work.

    Returns:
        How the work ended, or ``None`` when no CLI of the chat runs it or gave no end in time.
    """
    state_file = local_workspace(conversation_id) / CLI_SESSION_FILE
    with _RUNNING_LOCK:
        running = list(_RUNNING_PROVIDERS.get(conversation_id, []))
    # The call can be a helper's, and a CLI answers None for a call that it does not know. Pi, which runs no
    # work past a turn, answers "completed" for one.
    for cli in running:
        if not cli.background_work:
            continue
        stopper = cast(SubagentStopper, cli.provider)
        future = asyncio.run_coroutine_threadsafe(stopper.stop_subagent(call_id), cli.loop)
        outcome = await asyncio.wrap_future(future)
        if outcome is not None:
            return outcome
    session_id = _own_session_id(state_file)
    return await stop_background_call(session_id, call_id) if session_id is not None else None


def end_chat_cli(conversation_id: str) -> None:
    """Stop every CLI of a deleted chat, its helpers' too, also while a turn runs or starts.

    The mark refuses each CLI that would start later. Call it before the chat's folder goes, as the
    session file there names the CLI. Safe to call from any thread.

    Args:
        conversation_id: The chat.
    """
    # Marked before the list is read: a CLI that starts now is either in the list, or sees the mark.
    mark_chat_deleted(conversation_id)
    with _RUNNING_LOCK:
        running = list(_RUNNING_PROVIDERS.get(conversation_id, []))
    # Read after the mark: a turn that ends now either wrote its session before, or sees the mark.
    session_id = _own_session_id(local_workspace(conversation_id) / CLI_SESSION_FILE)
    for cli in running:
        # An interrupted turn stops its CLI instead of keeping it.
        with contextlib.suppress(RuntimeError):
            asyncio.run_coroutine_threadsafe(cli.provider.interrupt(), cli.loop).add_done_callback(log_failure)
    if session_id is not None:
        end_session(session_id)


def helper_session_file(chat_file: Path, helper: str, done: int) -> Path:
    """Return the session file of one tagged helper of a chat.

    A rewind of the chat, or a helper turn that never began to work, leaves a session that may
    not hold exactly the helper's ended tasks. That session goes, so the helper starts a new one
    that replays them.

    Args:
        chat_file: The chat's own session file.
        helper: The helper's id, the call id of its first task.
        done: How many ended tasks of the helper the chat holds.

    Returns:
        The helper's session file.
    """
    state_file = chat_file.parent / _HELPERS_FOLDER / helper / CLI_SESSION_FILE
    if _count((read_cli_file(state_file) or {}).get("helper_done")) != done:
        state_file.unlink(missing_ok=True)
    return state_file


def mark_helper_done(state_file: Path, done: int, *, refused: bool = False, conversation_id: str | None = None) -> None:
    """Store how many ended tasks a helper's session holds, after each task.

    Each CLI turn writes the session file again without this count. A file that still has a count
    is from an earlier task, so its session does not hold the last one.

    Args:
        state_file: The helper's session file.
        done: The ended tasks, the last one included.
        refused: Whether the last task ended before its CLI started. It did no work, so the session of the
            task before it still holds everything.
        conversation_id: The helper's chat, or ``None`` when it is not stored.
    """
    state = read_cli_file(state_file)
    deleted = conversation_id is not None and chat_deleted(conversation_id)
    if state is not None and (refused or "helper_done" not in state) and not deleted:
        state_file.write_text(json.dumps({**state, "helper_done": done}), encoding="utf-8")


def _add_running_cli(conversation_id: str, cli: _RunningCli) -> bool:
    """List a CLI that is about to start for a chat, unless the chat was deleted.

    Args:
        conversation_id: The chat.
        cli: The CLI with its event loop.

    Returns:
        False for a deleted chat, whose CLI must not start.
    """
    with _RUNNING_LOCK:
        if chat_deleted(conversation_id):
            return False
        _RUNNING_PROVIDERS.setdefault(conversation_id, []).append(cli)
        return True


def _remove_running_cli(conversation_id: str, cli: _RunningCli) -> None:
    """Take an ended CLI off the chat's list.

    Args:
        conversation_id: The chat.
        cli: The entry that :func:`_add_running_cli` added.
    """
    with _RUNNING_LOCK:
        left = [other for other in _RUNNING_PROVIDERS.get(conversation_id, []) if other is not cli]
        if left:
            _RUNNING_PROVIDERS[conversation_id] = left
        else:
            _RUNNING_PROVIDERS.pop(conversation_id, None)


def _own_session_id(state_file: Path) -> str | None:
    """Read the session that belongs to this chat only.

    Args:
        state_file: The chat's session file.

    Returns:
        The id, or ``None`` when there is none or when the file still names the source chat of a pending fork.
    """
    session_id = (read_cli_file(state_file) or {}).get("resume_id")
    marker_file = state_file.with_name(CLI_FORK_FILE)
    if marker_file.exists():
        marker = read_cli_file(marker_file)
        if marker is None or marker.get("resume_id") == session_id:
            return None
    return session_id if isinstance(session_id, str) else None


async def end_replaced_cli(state_file: Path | None, model: str, cwd: Path, rewinds: bool) -> None:
    """End the chat's kept CLI when the next turn runs on another process.

    Call it before the turn's prompt is built, so the prompt can say what was lost.

    Args:
        state_file: The chat's session file, or ``None``.
        model: The turn's host CLI model.
        cwd: The turn's folder.
        rewinds: Whether the turn replaces earlier turns.
    """
    session_id = _own_session_id(state_file) if state_file is not None else None
    resolved = registry.resolve(model)
    if state_file is None or session_id is None or resolved is None:
        return
    state = read_cli_file(state_file) or {}
    # A session belongs to one CLI and one folder.
    if state.get("provider") != resolved[0].provider_id or state.get("cwd") != str(cwd):
        await end_before_turn(session_id, LOST_SETTINGS_CHANGED, resumes=False)
    else:
        await end_before_turn(session_id, LOST_CHAT_REWOUND if rewinds else LOST_NEXT_MESSAGE)


def running_cli_calls(conversation_id: str) -> set[str]:
    """Return the calls whose work still runs in the chat's CLI between turns.

    Args:
        conversation_id: The chat.

    Returns:
        The call ids; empty when no CLI is kept for the chat.
    """
    session_id = _own_session_id(local_workspace(conversation_id) / CLI_SESSION_FILE)
    return running_background_calls(session_id) if session_id is not None else set()


def cli_schedules(conversation_id: str) -> list[ScheduledPrompt] | None:
    """Return the prompts that the chat's CLI scheduled for itself.

    Args:
        conversation_id: The chat.

    Returns:
        The prompts, or ``None`` while a turn runs, as the turn holds the CLI then.
    """
    state_file = local_workspace(conversation_id) / CLI_SESSION_FILE
    if cli_turn_running(state_file):
        return None
    session_id = _own_session_id(state_file)
    return scheduled_prompts(session_id) if session_id is not None else []


def stop_cli_schedules(conversation_id: str) -> bool:
    """Cancel every prompt that the chat's CLI scheduled for itself, by ending that CLI.

    The CLI takes no request to cancel one prompt. Its other background work ends too, and the chat is told.

    Args:
        conversation_id: The chat.

    Returns:
        ``False`` while a turn runs, which changes nothing.
    """
    state_file = local_workspace(conversation_id) / CLI_SESSION_FILE
    if cli_turn_running(state_file):
        return False
    session_id = _own_session_id(state_file)
    if session_id is not None and scheduled_prompts(session_id):
        end_session(session_id, STOPPED_BY_USER)
    return True


def background_end_data(event: BackgroundEnded) -> dict[str, Any]:
    """Build the ``background_end`` event's data.

    Args:
        event: The end of the background work.

    Returns:
        The call's id, the outcome, and the payload keys of what else is known.
    """
    known = {
        "backgroundReason": event.reason,
        "backgroundExitCode": event.exit_code,
        "backgroundOutput": event.output or None,
        "backgroundReport": event.report or None,
    }
    return {
        "id": event.call_id,
        "outcome": event.outcome,
        **{key: value for key, value in known.items() if value is not None},
    }


def notice_data(event: Notice) -> dict[str, Any]:
    """Build the ``provider_notice`` event's data.

    Args:
        event: The notice.

    Returns:
        The notice's fields.
    """
    return {"level": event.level, "kind": event.kind, "message": event.message, "retry_in_s": event.retry_in_s}


def runs_in_background(call: dict[str, Any]) -> bool:
    """Tell whether a stored tool call left work running after it returned.

    Args:
        call: The call, as the chat stores it.

    Returns:
        True for a background subagent and for a shell command that Claude Code runs in the background.
    """
    payload = call.get("payload") or {}
    arguments = payload.get("arguments")
    shell = isinstance(arguments, dict) and arguments.get("run_in_background") is True
    return call.get("status") != "error" and (payload.get("background") is True or shell)


def _count(value: Any) -> int | None:
    """Return a stored turn count, or ``None`` when it is not a count.

    Args:
        value: The stored value.

    Returns:
        The count.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@dataclass(frozen=True)
class SessionStart:
    """The session that a turn continues.

    Attributes:
        resume_id: The session to resume, or ``None`` for a new session.
        fork_rollback: For a fork's first turn, how many of the source session's last turns to drop.
        session: The key of the session's turn count, or ``None`` when the count is unknown.
        turns: The session's completed turns after the fork's rollback, or ``None`` when unknown.
        code_mode: Whether Skynet started the session with code mode on, see :func:`_leaves_session`.
        owes_history: Whether the session does not hold the chat's earlier messages, because a command opened it.
        rewound_to: How many of ``turns`` the chat still shows after a rewind that the CLI does not know yet,
            or ``None`` for no such rewind.
    """

    resume_id: str | None
    fork_rollback: int | None = None
    session: str | None = None
    turns: int | None = None
    code_mode: bool = False
    owes_history: bool = False
    rewound_to: int | None = None


def read_session_start(state_file: Path | None, provider_id: str, cwd: Path, account: str = FIRST) -> SessionStart:
    """Read the session an earlier turn of this chat stored, and a pending fork of it.

    A session belongs to one CLI, account and folder, so a change of any starts a
    new one. A fork marker names how many of the source session's turns the
    fork keeps. The rollback counts the source's turns now, because the source
    chat can go on in the same session after the fork. A marker that cannot be
    read, or a source count that cannot be trusted, gives no id: a plain resume
    could write into the source chat's session, and a wrong rollback could drop
    the context the fork keeps.

    Args:
        state_file: The chat's session file, or ``None`` for a chat that is not stored.
        provider_id: The turn's provider.
        cwd: The turn's folder.
        account: The turn's account.

    Returns:
        The session start.
    """
    if state_file is None:
        return SessionStart(None)
    state = read_cli_file(state_file)
    if state is None or not _session_matches(state, provider_id, cwd, account):
        return SessionStart(None)
    resume_id = state.get("resume_id")
    if not isinstance(resume_id, str) or not resume_id:
        return SessionStart(None)
    session = state.get("session") if isinstance(state.get("session"), str) else None
    turns = _count(state.get("turns")) if session else None
    rewound = _count(state.get("rewound"))
    if "rewound" in state and (rewound is None or turns is None or rewound > turns):
        # A plain resume would show the model the turns that the user removed.
        return SessionStart(None)
    plain = SessionStart(
        resume_id, None, session, turns, state.get("code_mode") is True, state.get("owes_history") is True, rewound
    )
    marker_file = state_file.with_name(CLI_FORK_FILE)
    if not marker_file.exists():
        return plain
    marker = read_cli_file(marker_file)
    if marker is None:
        return SessionStart(None)
    # The fork's first turn wrote its own id and stopped before it removed the marker.
    if marker.get("resume_id") != resume_id:
        return plain
    keep = _count(marker.get("keep_turns"))
    key = marker.get("session")
    source_path = marker.get("source")
    if keep is None or not isinstance(key, str) or not isinstance(source_path, str):
        return SessionStart(None)
    source_file = Path(source_path)
    source = read_cli_file(source_file)
    if (
        source is None
        or cli_turn_running(source_file)
        or source.get("resume_id") != resume_id
        or source.get("session") != key
    ):
        return SessionStart(None)
    source_turns = _count(source.get("turns"))
    # A source turn after the kept ones that took a steer holds one more user message than the rollback
    # counts, so the fork replays its history instead.
    if source_turns is None or source_turns < keep or (_count(source.get("steered")) or 0) > keep:
        return SessionStart(None)
    return SessionStart(resume_id, source_turns - keep, key, keep, source.get("code_mode") is True)


def _write_resume_id(
    state_file: Path | None,
    provider_id: str,
    cwd: Path,
    resume_id: str | None,
    session: str | None = None,
    turns: int | None = None,
    steered: int = 0,
    conversation_id: str | None = None,
    code_mode: bool = False,
    owes_history: bool = False,
    account: str = FIRST,
) -> None:
    """Store the provider session id for the next turn, or forget it, and end a pending fork.

    The marker goes after the new id is written, so a crash between the two
    leaves a marker that names an id the session file no longer holds.

    Args:
        state_file: The chat's session file, or ``None``.
        provider_id: The turn's provider.
        cwd: The turn's folder.
        resume_id: The id to keep; ``None`` removes the file.
        session: The key of the session's turn count, or ``None`` when the count is unknown.
        turns: The session's completed turns.
        steered: The last of those turns that took a steer, or 0 for none.
        conversation_id: The chat, or ``None`` for a turn of no stored chat.
        code_mode: Whether Skynet started the session with code mode on, see :func:`_leaves_session`.
        owes_history: Whether the session does not hold the chat's earlier messages.
        account: The turn's account.
    """
    if state_file is None or (conversation_id is not None and chat_deleted(conversation_id)):
        # A write for a deleted chat would create its folder again.
        return
    if resume_id is None:
        state_file.unlink(missing_ok=True)
    else:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state: dict[str, Any] = {**cli_session_key(provider_id, cwd, account), "resume_id": resume_id}
        if session is not None and turns is not None:
            state |= {"session": session, "turns": turns}
            if steered:
                state["steered"] = steered
        if code_mode:
            state["code_mode"] = True
        if owes_history:
            state["owes_history"] = True
        state_file.write_text(json.dumps(state), encoding="utf-8")
    state_file.with_name(CLI_FORK_FILE).unlink(missing_ok=True)


async def forget_cli_session(state_file: Path) -> None:
    """Remove a chat's CLI session and its pending fork, so the next CLI turn replays the chat.

    The kept CLI ends with its background work first: no later turn could take it, and nothing
    else would name it.

    A CLI turn of the chat that still runs or stops writes its session when it ends, so the
    forget waits for the chat's lock and runs after that write.

    Args:
        state_file: The chat's session file.
    """
    async with chat_lock(state_file):
        await asyncio.to_thread(_remove_cli_session, state_file)


def _remove_cli_session(state_file: Path) -> None:
    """End a chat's kept CLI, then delete its session file and its pending fork file.

    Args:
        state_file: The chat's session file.
    """
    session_id = _own_session_id(state_file)
    if session_id is not None:
        end_session(session_id)
    state_file.unlink(missing_ok=True)
    state_file.with_name(CLI_FORK_FILE).unlink(missing_ok=True)


def rewind_cli_session(state_file: Path, keep: tuple[str, int] | None) -> None:
    """Note that a chat dropped its last turns, so its next CLI turn drops them from the CLI's session first.

    No CLI starts here. The next turn cuts the session with the CLI's own rollback, as it does for an
    edited message, or replays the kept chat in a new session. With no trusted count of the kept turns,
    the session is forgotten, which also gives a replay. A second rewind lowers the count of the first.

    Call it under the chat's lock (:func:`chat_lock`).

    Args:
        state_file: The chat's session file.
        keep: The session index of the last kept turn, or ``None`` when no kept turn has one.
    """
    state = read_cli_file(state_file) or {}
    resume_id = state.get("resume_id")
    marker_file = state_file.with_name(CLI_FORK_FILE)
    marker = (read_cli_file(marker_file) or {}) if marker_file.exists() else None
    if keep is None or not keep[1] or not isinstance(resume_id, str) or marker == {}:
        _remove_cli_session(state_file)
        return
    if marker is not None and marker.get("resume_id") == resume_id:
        # The fork ran no turn yet, so the session is its source's: only the fork's own cut moves back.
        held = _count(marker.get("keep_turns"))
        if marker.get("session") != keep[0] or held is None or held < keep[1]:
            _remove_cli_session(state_file)
        else:
            marker_file.write_text(json.dumps({**marker, "keep_turns": keep[1]}), encoding="utf-8")
        return
    turns = _count(state.get("turns"))
    if state.get("session") != keep[0] or turns is None or turns < keep[1]:
        _remove_cli_session(state_file)
        return
    shown = _count(state.get("rewound"))
    left = keep[1] if shown is None else min(shown, keep[1])
    if left < turns:
        end_session(resume_id, LOST_CHAT_REWOUND)
        state_file.write_text(json.dumps({**state, "rewound": left}), encoding="utf-8")


# The answers of a request that names none. A permanent permission shows only when the CLI itself offers it.
_USUAL_ANSWERS = tuple(answer for answer in ApprovalDecision if answer is not ApprovalDecision.ACCEPT_ALWAYS)


def _decision(approved: bool, scope: str) -> ApprovalDecision:
    """Map the user's answer to the provider's approval decision.

    Args:
        approved: Whether the user approved.
        scope: ``once``, ``conversation``, ``always`` or ``cancel``.

    Returns:
        ``accept``, ``accept_for_session``, ``accept_always``, ``decline`` or ``cancel``.
    """
    if not approved:
        return ApprovalDecision.CANCEL if scope == "cancel" else ApprovalDecision.DECLINE
    if scope == "always":
        return ApprovalDecision.ACCEPT_ALWAYS
    return ApprovalDecision.ACCEPT_FOR_SESSION if scope == "conversation" else ApprovalDecision.ACCEPT


def _allow_key(provider: ChatProvider, event: ApprovalRequested) -> str:
    """Name one exact action, so a session allowance covers only that action again.

    Args:
        provider: The turn's provider session.
        event: The CLI's request.

    Returns:
        The key.
    """
    return json.dumps([provider.provider_id, event.kind, event.title, event.detail, event.mcp_server, event.mcp_tool])


def _session_allowances(state_file: Path, cwd: Path, mode: str) -> tuple[set[str], dict[str, bool]]:
    """Read what the user allowed for a chat's session.

    Args:
        state_file: The chat's session file.
        cwd: The chat's folder.
        mode: The mode of the turn.

    Returns:
        The allowances that hold in this folder and mode, and the ones that ended.
    """
    session = json.dumps([str(state_file), str(cwd), mode])
    ended = _SESSION_ENDED.setdefault(str(state_file), {})
    for other, keys in _SESSION_ALLOWED.items():
        if other != session and json.loads(other)[0] == str(state_file):
            for key in keys:
                ended.setdefault(key, False)
    return _SESSION_ALLOWED.setdefault(session, set()), ended


async def _answer(
    provider: ChatProvider,
    event: ApprovalRequested,
    tools: set[str],
    approve: Approve,
    waiting: set[str],
    allowed: set[str],
    cards: dict[str, str],
    ended: dict[str, bool],
    emit: Callable[[dict], None],
) -> None:
    """Ask the user about one native approval and send the answer to the CLI.

    Args:
        provider: The turn's provider session.
        event: The CLI's request.
        tools: The names Skynet's MCP server serves.
        approve: Asks the user; returns the answer.
        waiting: The ids of the cards that wait for the user; the card's id is in it while it waits.
        allowed: The actions the user allowed for the chat's session; an answer for the session adds one.
        cards: The card's id by the CLI's request id, so a withdrawn request can close its card.
        ended: The allowances that no longer hold, and whether the chat said so.
        emit: The SSE emitter.
    """
    key = _allow_key(provider, event)
    if _skynet_tool(event, tools):
        # Skynet's own approval wrapper gates the call with the same mode, so the user is not asked twice.
        decision = ApprovalDecision.ACCEPT
    elif (
        key in allowed
        and event.session_scope
        and ApprovalDecision.ACCEPT_FOR_SESSION in (event.options or _USUAL_ANSWERS)
    ):
        # A CLI can refuse a session answer it did not offer, so such a request asks the user again.
        decision = ApprovalDecision.ACCEPT_FOR_SESSION
    else:
        if key not in allowed and ended.get(key) is False:
            ended[key] = True
            emit({"event": "provider_notice", "data": notice_data(APPROVAL_ENDED)})
        card_id = uuid.uuid4().hex[:12]
        pending = {
            "id": card_id,
            "tool": event.kind,
            "kind": event.kind,
            "title": event.title,
            "detail": event.detail,
            "arguments": event.input,
            "reason": event.reason,
            "session_scope": event.session_scope,
            "options": [str(decision) for decision in event.options or _USUAL_ANSWERS],
            "session_warning": event.session_warning,
        }
        waiting.add(card_id)
        cards[event.request_id] = card_id
        answer = await approve(pending)
        waiting.discard(card_id)
        cards.pop(event.request_id, None)
        decision = _decision(*answer)
        if decision is ApprovalDecision.ACCEPT_ALWAYS and decision not in event.options:
            decision = ApprovalDecision.ACCEPT
        if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
            allowed.add(key)
            ended.pop(key, None)
    try:
        await provider.respond(event.request_id, decision)
    except Exception:
        logger.warning("The CLI did not take an approval answer", exc_info=True)


def _questions(event: UserInputRequested) -> list[dict[str, Any]]:
    """Write the CLI's questions as the ``user_input_request`` event's ``questions``.

    Args:
        event: The CLI's request.

    Returns:
        One dict per question, with the fields of ``InputQuestion``.
    """
    return [
        {
            "id": question.id,
            "question": question.question,
            "header": question.header,
            "options": [{"label": option.label, "description": option.description} for option in question.options],
            "multi_select": question.multi_select,
            "optional": question.optional,
            "skippable": question.skippable,
            "confirm": question.confirm,
            "link": question.link,
            **({} if question.max_selections is None else {"max_selections": question.max_selections}),
        }
        for question in event.questions
    ]


def _with_answer_files(answers: dict[str, list[str]], folder: Path) -> dict[str, list[str]]:
    """Write the files of the answers to disk, and name each path in its answer (T3 ``userInputAttachments``).

    Args:
        answers: The user's answers.
        folder: The turn's folder of attached files.

    Returns:
        The answers for the CLI.
    """
    if not isinstance(answers, InputAnswers) or not answers.files:
        return answers
    # The registry keeps the answers for a retry, and it must not hold the bytes with them.
    files, answers.files = answers.files, {}
    named = dict(answers)
    for question, attached in files.items():
        written = _write_files(Path(tempfile.mkdtemp(prefix="answer-", dir=folder)), attached)
        paths = "\n".join(
            f"Attached {'image' if item.mime_type.startswith('image/') else 'file'} "
            f"{json.dumps(item.name, ensure_ascii=False)}: {json.dumps(str(item.path), ensure_ascii=False)}"
            for item in written
        )
        named[question] = [*named.get(question, []), paths]
    return named


async def _answer_input(
    provider: ChatProvider,
    event: UserInputRequested,
    ask_input: AskInput | None,
    emit: Callable[[dict], None],
    files_folder: Path | None = None,
) -> None:
    """Ask the user the CLI's questions and send the answers to the CLI.

    Answers that the CLI does not take go back to the chat, which sends them as the next message.

    Args:
        provider: The turn's provider session.
        event: The CLI's request.
        ask_input: Asks the user; ``None`` answers with no answers, so the CLI does not wait.
        emit: The SSE emitter.
        files_folder: The turn's folder of attached files, or ``None`` when an answer takes no files.
    """
    # A request with no question shows no card, so it gets no answers at once instead of waiting.
    answers = await ask_input(_questions(event)) if ask_input is not None and event.questions else {}
    given = await asyncio.to_thread(_with_answer_files, answers, files_folder) if files_folder else answers
    send = asyncio.ensure_future(provider.respond_input(event.request_id, given))
    ended: asyncio.CancelledError | None = None
    try:
        await asyncio.shield(send)
    except asyncio.CancelledError as error:
        # The turn ended during the write. The CLI may still take the answers, and they must not go twice.
        ended = error
        if answers:
            await asyncio.wait({send}, timeout=_INTERRUPT_GRACE_SECONDS)
        send.cancel()
    except Exception:
        logger.warning("The CLI did not take the user's answers", exc_info=True)
    taken = send.done() and not send.cancelled() and send.exception() is None and send.result()
    # The answers to an MCP server's form are for that server, so they never go to the chat.
    if not taken and answers and not any(question.skippable for question in event.questions):
        emit({"event": "user_input_undelivered", "data": {"questions": _questions(event), "answers": answers}})
    if ended is not None:
        raise ended


class _TextCoalescer:
    """Merge text deltas into fewer ``message_patch`` events, as T3's ``ProviderTextDeltaCoalescer`` does.

    Deltas with the same phase and parent wait up to ``_TEXT_FLUSH_SECONDS``.
    A delta of another phase or parent, and every other event, flushes the
    buffer first, so the stream keeps the CLI's order.
    """

    def __init__(self, emit: Callable[[dict], None]) -> None:
        """Bind the coalescer to the stream.

        Args:
            emit: The SSE emitter.
        """
        self._emit = emit
        self._key: tuple[str | None, str | None] | None = None
        self._parts: list[str] = []
        self._replace = 0
        self._timer: asyncio.TimerHandle | None = None

    def add(self, delta: TextDelta) -> None:
        """Buffer one delta, and schedule a flush when the buffer was empty.

        Args:
            delta: The CLI's text.
        """
        key = (delta.phase, delta.parent_call_id)
        if key != self._key or delta.replaces:
            self.flush()
            self._key = key
            self._replace = _utf16_length(delta.replaces)
        self._parts.append(delta.text)
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(_TEXT_FLUSH_SECONDS, self.flush)

    def flush(self) -> None:
        """Send the buffered text as one ``message_patch`` event."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._parts or self._key is None:
            return
        phase, parent = self._key
        data: dict[str, Any] = {"chunk": "".join(self._parts)}
        if phase is not None:
            data["phase"] = phase
        if parent is not None:
            data["parent_id"] = parent
        if self._replace:
            data["replace"] = self._replace
        self._parts = []
        self._replace = 0
        self._emit({"event": "message_patch", "data": data})


def _utf16_length(text: str) -> int:
    """Count ``text`` in UTF-16 code units, the unit of a JavaScript string's length.

    Args:
        text: The text.

    Returns:
        Its length in the browser.
    """
    return len(text.encode("utf-16-le")) // 2


def context_usage_payload(usage: UsageUpdated) -> dict[str, Any]:
    """Map a CLI's last usage of the turn to the turn's one ``context_usage`` event (SKY-1334).

    Args:
        usage: The last usage snapshot the CLI sent in the turn.

    Returns:
        The ``{event, data}`` dict. ``rows`` is empty when the CLI reports only a total. A row has
        ``items`` only when its parts are known, and ``count_method`` says who counted (SKY-1456).
    """
    items = {
        row_id: [
            {"name": item.name, "tokens": item.tokens} | ({"source": item.source} if item.source else {})
            for item in parts
        ]
        for row_id, parts in usage.row_items
    }
    data = {
        "used_tokens": usage.used_tokens,
        "context_window": usage.context_window,
        "auto_compact_threshold": usage.auto_compact_threshold,
        "buffer_tokens": usage.buffer_tokens,
        "rows": [
            {"id": row_id, "tokens": tokens} | ({"items": items[row_id]} if row_id in items else {})
            for row_id, tokens in usage.rows
        ],
        "input_tokens": usage.input_tokens,
        "cached_input_tokens": usage.cached_input_tokens,
        "output_tokens": usage.output_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
        "cost_usd": usage.cost_usd,
    }
    if usage.count_method is not None:
        data["count_method"] = usage.count_method
    return {"event": "context_usage", "data": data}


def _same_call(previous: UsageUpdated, usage: UsageUpdated) -> bool:
    """Tell whether a usage snapshot reports the same model call as the one before it.

    Claude Code reports a call at its start and again with its output, and Muse
    again with each context fill. Each new call sends a longer prompt, so equal
    prompt counts mean the same call.

    Args:
        previous: The last counted snapshot of the turn.
        usage: The new snapshot.

    Returns:
        Whether ``usage`` replaces ``previous`` instead of adding a call.
    """
    return previous.input_tokens == usage.input_tokens and previous.cached_input_tokens == usage.cached_input_tokens


_TOKEN_KINDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")


def _turn_tokens(calls: list[UsageUpdated]) -> dict[str, int | None]:
    """Total the tokens of a CLI turn's model calls, for the message details (SKY-1443).

    Args:
        calls: One counted snapshot for each model call of the turn.

    Returns:
        The total of each token kind, or ``None`` for a kind that the CLI left out of a call.
    """
    if calls and calls[-1].turn_total:
        # This snapshot is already the total of every call.
        calls = calls[-1:]
    return {kind: _sum_known([getattr(call, kind) for call in calls]) if calls else None for kind in _TOKEN_KINDS}


def _sum_known(counts: list[int | None]) -> int | None:
    """Add token counts, without showing a part as the total.

    Args:
        counts: The counts to add.

    Returns:
        Their sum, or ``None`` when one of them is unknown.
    """
    known = [count for count in counts if count is not None]
    return sum(known) if len(known) == len(counts) else None


def _final_usage(usage: UsageUpdated, cost: float | None, calls: list[UsageUpdated]) -> dict[str, Any]:
    """Build a turn's last ``context_usage`` event, which also carries the totals of the whole turn.

    Args:
        usage: The last snapshot the CLI sent.
        cost: The turn's cost in USD, or ``None``.
        calls: One counted snapshot for each model call of the turn.

    Returns:
        The ``{event, data}`` dict.
    """
    event = context_usage_payload(dataclasses.replace(usage, cost_usd=cost))
    return {**event, "data": {**event["data"], "turn_tokens": _turn_tokens(calls)}}


def _turn_cost(
    reported: float | None,
    calls: list[UsageUpdated],
    prices: asyncio.Future[RateTable],
    config: SessionConfig,
) -> float | None:
    """Return a CLI turn's cost: the CLI's own cost, else the local Usage tab's estimate (SKY-1353).

    Args:
        reported: The last cost the CLI reported in the turn, or ``None``.
        calls: One counted snapshot for each model call of the turn.
        prices: The price table lookup that the turn started.
        config: The session config, for the model and the fast mode.

    Returns:
        The cost in USD, or ``None`` when the turn has no counted call, the
        price table is not ready, a call's model has no list price, or the CLI
        gave only one total for the turn's calls.
    """
    if reported is not None:
        return reported
    if not calls or not prices.done() or prices.cancelled() or prices.exception() is not None:
        return None
    total = 0.0
    for call in calls:
        # One total for many calls could cross a long-context price tier that no single call reached.
        if call.turn_total:
            return None
        cost = estimate_cost_usd(
            prices.result().rates,
            config.model,
            input_tokens=call.input_tokens or 0,
            cached_input_tokens=call.cached_input_tokens or 0,
            output_tokens=call.output_tokens or 0,
            cache_write_tokens=call.cache_write_tokens,
            speed=_speed(config.options),
        )
        # A part sum would show a cost lower than the turn's, so one unpriced call makes the total unknown.
        if cost is None:
            return None
        total += cost
    return total


def _event_payload(event: ProviderEvent) -> dict[str, Any] | None:
    """Map a provider event that needs no turn state to its chat stream event.

    Args:
        event: The provider event.

    Returns:
        The ``{event, data}`` dict, or ``None`` for an event the turn handles itself.
    """
    if isinstance(event, ReasoningDelta):
        replace = {"replace": _utf16_length(event.replaces)} if event.replaces else {}
        parent = {"parent_id": event.parent_call_id} if event.parent_call_id else {}
        return {"event": "reasoning_patch", "data": {"chunk": event.text, **replace, **parent}}
    if isinstance(event, PlanUpdated):
        steps = [
            {
                "step": step.step,
                "status": step.status,
                **({"active_form": step.active_form} if step.active_form else {}),
            }
            for step in event.steps
        ]
        plan = {"explanation": event.explanation, "steps": steps, "status": event.status}
        return {"event": "todo_update", "data": plan}
    if isinstance(event, ProposedPlan):
        return {"event": "plan", "data": {"text": event.markdown}}
    if isinstance(event, ContextCompacting):
        name = "compaction_start" if event.active else "compaction_error"
        return {"event": name, "data": {"source": "cli", "reason": "threshold"}}
    if isinstance(event, ContextCompacted):
        return {"event": "compaction", "data": {"source": "cli", "trigger": event.trigger, "summary": event.summary}}
    if isinstance(event, Notice):
        return {"event": "provider_notice", "data": notice_data(event)}
    if isinstance(event, PromptSuggestions):
        return {"event": "prompt_suggestions", "data": {"suggestions": list(event.suggestions)}}
    if isinstance(event, BackgroundEnded):
        return {"event": "background_end", "data": background_end_data(event)}
    if isinstance(event, GoalUpdated):
        return {"event": "goal_update", "data": {"objective": event.objective, "status": event.status}}
    if isinstance(event, ToolsListed):
        return {"event": "tool_names", "data": {"names": list(event.names)}}
    return None


def _typed_command(message: str) -> bool:
    """Tell whether the user typed a message as a CLI's slash command.

    Args:
        message: The message, with the app's marks.

    Returns:
        True for a message that starts with the user's own ``/name``. A path is a normal message.
    """
    clean, written = read_marks(message)
    typed = split_command(clean)
    return typed is not None and not written[0] and not is_path(typed[0])


async def _send_steer(
    provider: ChatProvider, inbox: SteerInbox, taken: list[tuple[str, str]], anywhere: bool = False
) -> None:
    """Send taken steer messages into the CLI turn and record the result.

    A message the CLI does not take goes back unread, so it reaches the next turn.

    Args:
        provider: The turn's provider session.
        inbox: The turn's steer inbox.
        taken: The ``(id, text)`` pairs taken from the store.
        anywhere: Whether the CLI also runs a ``/`` command inside a message.
    """
    store = inbox.store
    text = "\n\n".join(message for _, message in taken)
    delivered = False
    try:
        # A CLI reads a steer as text for the model, so a command waits for the next turn, which can run it.
        if not any(_typed_command(message) for _, message in taken):
            delivered = await provider.steer(_user_text(text, anywhere))
    except Exception:
        logger.warning("The CLI did not take a steer message", exc_info=True)
    if not delivered:
        try:
            await asyncio.to_thread(store.return_unread, inbox.owner, inbox.steer_key, taken)
        except Exception:
            logger.exception("Failed to return steer messages the CLI did not take")
        return
    try:
        await asyncio.to_thread(store.mark_delivered, inbox.owner, inbox.steer_key, taken)
    except Exception:
        # The CLI already holds the steer, so giving it back would send it twice.
        logger.exception("Failed to mark steer messages the CLI took as delivered")
    if inbox.on_taken is not None:
        try:
            await asyncio.to_thread(inbox.on_taken, text)
        except Exception:
            logger.exception("Failed to store a steered user message")
    inbox.emit(steer_applied(taken))


async def _return_taken(inbox: SteerInbox, take: asyncio.Future[list[tuple[str, str]]]) -> None:
    """Give back the steer messages that a cancelled read took from the store.

    Args:
        inbox: The turn's steer inbox.
        take: The store read that was running when the turn ended.
    """
    # The shield drops the read of a store that fails later than this wait.
    take.add_done_callback(functools.partial(log_failure, level=logging.WARNING))
    await asyncio.wait({take}, timeout=_INTERRUPT_GRACE_SECONDS)
    if not take.done() or take.cancelled() or take.exception() is not None or not take.result():
        return
    try:
        await asyncio.to_thread(inbox.store.return_unread, inbox.owner, inbox.steer_key, take.result())
    except Exception:
        logger.exception("Failed to return steer messages that a stopped turn took")


async def _deliver_steers(provider: ChatProvider, inbox: SteerInbox, anywhere: bool = False) -> None:
    """Send the user's mid-turn messages into the running CLI turn until cancelled.

    Args:
        provider: The turn's provider session.
        inbox: The turn's steer inbox.
        anywhere: Whether the CLI also runs a ``/`` command inside a message.
    """
    while True:
        await asyncio.sleep(_STEER_POLL_SECONDS)
        take = asyncio.ensure_future(
            asyncio.to_thread(inbox.store.take, inbox.owner, inbox.steer_key, max_chars=inbox.max_chars)
        )
        try:
            taken = await asyncio.shield(take)
        except asyncio.CancelledError:
            # The thread still takes the messages when the turn ends here; give them back so the next turn gets them.
            await _return_taken(inbox, take)
            raise
        except Exception:
            logger.exception("Failed to read steer messages for a CLI turn")
            continue
        if not taken:
            continue
        send = asyncio.ensure_future(_send_steer(provider, inbox, taken, anywhere))
        try:
            await asyncio.shield(send)
        except asyncio.CancelledError:
            # The turn can end right after the CLI takes the message; finish its bookkeeping, or it is lost.
            await asyncio.wait({send}, timeout=_INTERRUPT_GRACE_SECONDS)
            raise


class SubagentStops:
    """The running subagents the user can stop, by the ``tool_start`` id the UI got.

    The Mac app runs one process, so the stop route reaches the turn's session in memory.
    """

    def __init__(self) -> None:
        """Start with no running subagent."""
        self._lock = threading.Lock()
        self._running: dict[str, tuple[str, asyncio.AbstractEventLoop, SubagentStopper]] = {}

    def add(self, call_id: str, owner: str, session: SubagentStopper) -> None:
        """Make a running subagent stoppable; call it on the turn's event loop.

        Args:
            call_id: The subagent call's id.
            owner: Username of the turn's caller; only this user can stop it.
            session: The turn's provider session.
        """
        with self._lock:
            self._running[call_id] = (owner, asyncio.get_running_loop(), session)

    def discard(self, call_id: str) -> None:
        """Forget a subagent that ended, or whose turn ended.

        Args:
            call_id: The subagent call's id.
        """
        with self._lock:
            self._running.pop(call_id, None)

    def stop(
        self, call_id: str, owner: str
    ) -> tuple[Literal["stopped", "unconfirmed", "unknown", "forbidden"], SubagentOutcome | None]:
        """Stop a running subagent and wait for its outcome; call it from a worker thread.

        Args:
            call_id: The subagent call's id.
            owner: Username of the caller.

        Returns:
            ``stopped`` with the outcome; ``unconfirmed`` when the CLI gave no outcome in
            time; ``unknown`` when no running subagent has the id; ``forbidden`` when
            another user's turn runs it.
        """
        with self._lock:
            entry = self._running.get(call_id)
        if entry is None:
            return "unknown", None
        if entry[0] != owner:
            return "forbidden", None
        _owner, loop, session = entry
        future = asyncio.run_coroutine_threadsafe(session.stop_subagent(call_id), loop)
        try:
            outcome = future.result(timeout=_SUBAGENT_STOP_WAIT_SECONDS)
        except TimeoutError:
            future.cancel()
            outcome = None
        except Exception:
            logger.warning("The CLI did not take a subagent stop", exc_info=True)
            outcome = None
        return ("stopped", outcome) if outcome is not None else ("unconfirmed", None)


_subagent_stops = SubagentStops()


def get_subagent_stops() -> SubagentStops:
    """Return the process-wide :class:`SubagentStops`.

    Returns:
        The shared registry of stoppable subagents.
    """
    return _subagent_stops


def _whole_characters(event: ProviderEvent, joiner: HalfCharacterJoiner) -> ProviderEvent:
    """Repair a text or reasoning delta that holds half a character.

    Args:
        event: The provider's event.
        joiner: Keeps the half that waits for the next delta of the same text.

    Returns:
        The event with whole characters; any other event unchanged.
    """
    if isinstance(event, ToolStarted):
        # The text ended at the call, so its half must not start the text after the call.
        for phase in (None, "commentary", "final"):
            joiner.take(("text_delta", phase, event.parent_call_id))
        joiner.take(("reasoning_delta", None, event.parent_call_id))
    if not isinstance(event, TextDelta | ReasoningDelta):
        return event
    key = (event.type, getattr(event, "phase", None), event.parent_call_id)
    replaces = event.replaces
    if replaces:
        # The browser did not get the half that waits, so it is not in the text to take back.
        replaces = make_well_formed(replaces.removesuffix(joiner.take(key)))
    return dataclasses.replace(event, text=joiner.join(key, event.text), replaces=replaces)


async def _pump(provider: ChatProvider, config: SessionConfig, prompt: str, queue: asyncio.Queue) -> None:
    """Move the provider's events into a queue, so a stopped turn can still read its end.

    Args:
        provider: The turn's provider session.
        config: The session config.
        prompt: The user message for the CLI.
        queue: Gets each event, then ``None`` when the stream ends.
    """
    joiner = HalfCharacterJoiner()
    try:
        async for event in provider.run_turn(config, prompt):
            queue.put_nowait(_whole_characters(event, joiner))
            if isinstance(event, TurnCompleted):
                return
    finally:
        queue.put_nowait(None)


@dataclass
class _SessionTrace:
    """What a turn's events say about the CLI's session, for a helper that goes on after an early end.

    Attributes:
        worked: Whether the CLI began to work, so the session holds the turn's prompt.
        resume_id: The session that the turn's last event names, or ``None``.
    """

    worked: bool = False
    resume_id: str | None = None

    def see(self, event: ProviderEvent | None) -> None:
        """Read one event.

        Args:
            event: The event, or ``None`` at the end of the stream.
        """
        if isinstance(event, TextDelta | ReasoningDelta | ToolStarted):
            self.worked = True
        elif isinstance(event, TurnCompleted):
            self.resume_id = event.resume_id

    @property
    def session(self) -> str | None:
        """The session that a next turn can resume, or ``None``."""
        return self.resume_id if self.worked else None


async def _interrupt(provider: ChatProvider, pump: asyncio.Task[None]) -> None:
    """Interrupt the CLI's turn and wait a short time for it to end.

    Args:
        provider: The turn's provider session.
        pump: The task that reads the provider's events.
    """
    try:
        await provider.interrupt()
    except Exception:
        logger.warning("The CLI did not take an interrupt", exc_info=True)
    await asyncio.wait({pump}, timeout=_INTERRUPT_GRACE_SECONDS)


async def _next_event(
    queue: asyncio.Queue[ProviderEvent | None], retry: Notice | None, provider: ChatProvider, pump: asyncio.Task[None]
) -> ProviderEvent | None:
    """Wait for the CLI's next event, and end the turn of a CLI that announced a retry and then stays silent.

    Args:
        queue: The provider's events.
        retry: The retry notice when it is the CLI's last event, or ``None``.
        provider: The turn's provider session.
        pump: The task that reads the provider's events.

    Returns:
        The event, or an error end with the CLI's own retry message after a stall.
    """
    if retry is None:
        return await queue.get()
    try:
        async with asyncio.timeout(_RETRY_STALL_SECONDS + (retry.retry_in_s or 0)):
            return await queue.get()
    except TimeoutError:
        await _interrupt(provider, pump)
    left = [queue.get_nowait() for _ in range(queue.qsize())]
    ended = next((event for event in left if isinstance(event, TurnCompleted)), None)
    return TurnCompleted(ended.resume_id if ended is not None else None, "error", retry.message)


async def _stream_turn(
    provider: ChatProvider,
    config: SessionConfig,
    prompt: str,
    tools: set[str],
    emit: Callable[[dict], None],
    approve: Approve,
    ask_input: AskInput | None = None,
    steer_inbox: SteerInbox | None = None,
    stop_owner: str | None = None,
    on_event: Callable[[], None] | None = None,
    allowed: set[str] | None = None,
    ended: dict[str, bool] | None = None,
    on_title: Callable[[str], Awaitable[None]] | None = None,
    on_limit: Callable[[UsageLimitReached], None] | None = None,
    trace: _SessionTrace | None = None,
    lost_reason: str = LOST_CLI_CLOSED,
    shown: str = "",
    on_output: Callable[[], None] | None = None,
    on_commands: Callable[[CommandsListed], None] | None = None,
    anywhere: bool = False,
    closed: int = 0,
    store_image: Callable[[ToolImage], dict[str, Any]] | None = None,
    files_folder: Path | None = None,
) -> tuple[str, TurnCompleted | None]:
    """Run the provider's turn and map its events to the chat's stream events.

    Args:
        provider: The turn's provider session.
        config: The session config.
        prompt: The user message for the CLI.
        tools: The names Skynet's MCP server serves.
        emit: The SSE emitter.
        approve: Asks the user about a native approval.
        ask_input: Asks the user the CLI's questions, or ``None``.
        steer_inbox: Sends the user's mid-turn messages to the CLI, or ``None``.
        stop_owner: The user who can stop the turn's subagents, or ``None`` when the provider cannot.
        on_event: Called on each event the CLI sends, before it is handled.
        allowed: The actions the user allowed for the chat's session, or ``None`` for this turn only.
        ended: The allowances of the chat that no longer hold, or ``None`` when it stores none.
        on_title: Saves the session title the CLI writes, or ``None``.
        on_limit: Saves a usage limit, or ``None``.
        trace: Gets what the events say about the CLI's session, also after a stop, or ``None``.
        lost_reason: Why work that is still open at the turn's end is lost.
        shown: Reply text of this turn that the chat already shows; the CLI's text goes on after it.
        on_output: Called on each text and each tool call of the CLI.
        on_commands: Keeps the list of ``/`` commands that the CLI reports, or ``None``.
        anywhere: Whether the CLI also runs a ``/`` command inside a message.
        closed: How much of the reply stands before the last steer. The steer closed its bubble, so it stays there.
        store_image: Stores an image of a tool with the chat's files, or ``None`` when nothing can store it.
        files_folder: The turn's folder of attached files; the files of an answer go there.

    Returns:
        The reply text and the provider's last event, or ``None`` when it sent none.

    Raises:
        asyncio.CancelledError: When the turn is stopped; the CLI gets an interrupt first.
    """
    reply: list[str] = [shown] if shown else []
    session_allowed = set() if allowed is None else allowed
    session_ended = {} if ended is None else ended
    # Text with no phase is the reply only when no tool call follows it.
    loose = bool(shown)
    plan = ""
    names: dict[str, str] = {}
    # The commands and subagents that got no end yet, each with the last output it sent.
    unended: dict[str, str] = {}
    # The calls whose work the CLI moved to the background and that got no end yet.
    moved: set[str] = set()
    skynet_calls: set[str] = set()
    helpers: set[asyncio.Task[None]] = set()
    completed: TurnCompleted | None = None
    retry: Notice | None = None
    # The CLI can send many usage snapshots in a turn; the chat gets one every few seconds, and the last one.
    usage: UsageUpdated | None = None
    usage_sent = time.monotonic()
    waiting: set[str] = set()
    cards: dict[str, str] = {}
    asking: dict[str, asyncio.Task[None]] = {}
    subagents: set[str] = set()
    text = _TextCoalescer(emit)
    queue: asyncio.Queue[ProviderEvent | None] = asyncio.Queue()
    pump = asyncio.create_task(_pump(provider, config, prompt, queue))
    reported: float | None = None
    calls: list[UsageUpdated] = []
    # The table may download, so it loads beside the stream and never delays the CLI's text.
    prices = asyncio.ensure_future(asyncio.to_thread(rate_table, settings.local_state_dir))

    def start(job: Awaitable[None]) -> asyncio.Task[None]:
        """Run a helper next to the stream until the turn ends.

        Args:
            job: The helper coroutine.

        Returns:
            The helper's task.
        """
        task = asyncio.ensure_future(job)
        helpers.add(task)
        task.add_done_callback(helpers.discard)
        return task

    def ask(request_id: str, job: Awaitable[None]) -> None:
        """Run the helper that answers one CLI request, so a withdrawn request can cancel it.

        Args:
            request_id: The CLI's request id.
            job: The helper coroutine.
        """
        task = start(job)
        asking[request_id] = task
        task.add_done_callback(lambda _: asking.pop(request_id, None))

    if steer_inbox is not None:
        send_applied = steer_inbox.emit

        def applied(event: dict) -> None:
            """Send ``steer_applied`` after the text that the CLI wrote before it.

            Args:
                event: The event.
            """
            nonlocal closed
            text.flush()
            closed = len("".join(reply))
            send_applied(event)

        start(_deliver_steers(provider, dataclasses.replace(steer_inbox, emit=applied), anywhere))
    try:
        while (event := await _next_event(queue, retry, provider, pump)) is not None:
            retry = event if isinstance(event, Notice) and event.kind == "retry" else None
            if on_event is not None:
                on_event()
            if on_output is not None and isinstance(event, (TextDelta, ToolStarted)):
                on_output()
            if trace is not None:
                trace.see(event)
            if isinstance(event, TextDelta):
                # A subagent's text shows inside its row; only the main agent's text is the reply.
                if event.phase != "commentary" and event.parent_call_id is None:
                    if event.replaces:
                        reply[:] = ["".join(reply).removesuffix(event.replaces)]
                        closed = min(closed, len(reply[0]))
                    reply.append(event.text)
                    loose = loose or event.phase is None
                text.add(event)
                continue
            text.flush()
            if isinstance(event, ToolStarted) and event.parent_call_id is None:
                # Text with no phase before a tool call is the plan, not the reply.
                if loose and reply:
                    said = "".join(reply)[closed:]
                    reply.clear()
                    closed = 0
                    if said:
                        emit({"event": "message_reset", "data": {}})
                    # Claude sends no phase, so its text before a call comes back as commentary,
                    # as Codex marks it: the panel heads the call's step group with it.
                    if said.strip():
                        emit({"event": "message_patch", "data": {"chunk": said, "phase": "commentary"}})
                loose = False
            if isinstance(event, ToolStarted):
                if _skynet_tool(event, tools):
                    # The approval wrapper of Skynet's tool sends its own tool_start and tool_end.
                    skynet_calls.add(event.call_id)
                    continue
                names[event.call_id] = event.name
                if event.kind in ("command", "subagent"):
                    unended[event.call_id] = ""
                data: dict[str, Any] = {
                    "id": event.call_id,
                    "tool": event.name,
                    "arguments": event.input,
                    # The card shows the reason as its detail line, as T3 shows the item's title.
                    "reason": event.title,
                    "native": True,
                    "kind": event.kind,
                }
                if event.parent_call_id is not None:
                    data["parent_id"] = event.parent_call_id
                if event.kind == "subagent":
                    # The panel offers Stop only for a subagent that a stop can reach.
                    data["stoppable"] = stop_owner is not None and event.stoppable
                    if stop_owner is not None and event.stoppable:
                        get_subagent_stops().add(event.call_id, stop_owner, cast(SubagentStopper, provider))
                        subagents.add(event.call_id)
                emit({"event": "tool_start", "data": data})
            elif isinstance(event, ToolOutputDelta):
                if event.call_id not in skynet_calls:
                    emit({"event": "tool_output", "data": {"id": event.call_id, "chunk": event.text}})
                    if event.call_id in unended:
                        unended[event.call_id] = (unended[event.call_id] + event.text)[-END_OUTPUT_CHARS:]
            elif isinstance(event, ToolFinished):
                if event.call_id in skynet_calls:
                    continue
                unended.pop(event.call_id, None)
                if event.call_id in subagents:
                    subagents.discard(event.call_id)
                    get_subagent_stops().discard(event.call_id)
                result: dict[str, Any] = {
                    "id": event.call_id,
                    "tool": names.pop(event.call_id, ""),
                    "status": "error" if event.is_error else "ok",
                    "result": event.output,
                }
                if event.changes:
                    result["changes"] = [
                        {"path": change.path, "change": change.change, "diff": change.diff}
                        | ({"old_path": change.old_path} if change.old_path else {})
                        for change in event.changes
                    ]
                if event.exit_code is not None:
                    result["exit_code"] = event.exit_code
                if event.images:
                    result["media"] = [
                        await asyncio.to_thread(store_image, image)
                        if store_image
                        else {"kind": "image", "problem": "not_saved"}
                        for image in event.images
                    ]
                if event.background:
                    result["background"] = True
                    if lost_reason == LOST_ENDS_WITH_REPLY or not event.stoppable:
                        # No stop reaches this work alone, so its row shows no Stop.
                        result["stoppable"] = False
                    moved.add(event.call_id)
                emit({"event": "tool_end", "data": result})
            elif isinstance(event, ApprovalRequested):
                ask(
                    event.request_id,
                    _answer(provider, event, tools, approve, waiting, session_allowed, cards, session_ended, emit),
                )
            elif isinstance(event, UserInputRequested):
                ask(event.request_id, _answer_input(provider, event, ask_input, emit, files_folder))
            elif isinstance(event, RequestWithdrawn):
                # The turn goes on, so the card closes now, as the turn's end closes it: a cancelled
                # question closes its own card, and an approval gets approval_expired.
                withdrawn = asking.pop(event.request_id, None)
                if withdrawn is not None:
                    withdrawn.cancel()
                    await asyncio.gather(withdrawn, return_exceptions=True)
                card_id = cards.pop(event.request_id, None)
                if card_id in waiting:
                    waiting.discard(card_id)
                    emit({"event": "approval_expired", "data": {"id": card_id}})
            elif isinstance(event, SessionTitled):
                if on_title is not None:
                    await on_title(event.title)
            elif isinstance(event, UsageUpdated):
                usage = event
                if event.cost_usd is not None:
                    reported = event.cost_usd
                if time.monotonic() - usage_sent >= _LIVE_USAGE_SECONDS:
                    usage_sent = time.monotonic()
                    # The price table can still load, so the cost comes with the turn's last report.
                    live = context_usage_payload(dataclasses.replace(event, cost_usd=None))
                    emit({**live, "data": {**live["data"], "live": True}})
                if event.input_tokens is not None and event.output_tokens is not None:
                    if calls and _same_call(calls[-1], event):
                        calls[-1] = event
                    else:
                        calls.append(event)
            elif isinstance(event, TurnCompleted):
                completed = event
                break
            elif isinstance(event, CommandsListed):
                if on_commands is not None:
                    on_commands(event)
            elif isinstance(event, UsageLimitReached):
                if on_limit is not None:
                    on_limit(event)
            else:
                if isinstance(event, ProposedPlan):
                    plan = event.markdown
                elif isinstance(event, BackgroundEnded):
                    moved.discard(event.call_id)
                if (payload := _event_payload(event)) is not None:
                    emit(payload)
        text.flush()
        if not (completed is not None and completed.resume_failed):
            # The CLI closes after its turn, so nobody will report the end of this work: it is lost, not done.
            for call_id, output in unended.items():
                tool = names.pop(call_id, "")
                emit(
                    {
                        "event": "tool_end",
                        "data": {"id": call_id, "tool": tool, "status": "ok", "result": "", "background": True},
                    }
                )
                lost = BackgroundEnded(call_id=call_id, outcome="lost", reason=lost_reason, output=output)
                emit({"event": "background_end", "data": background_end_data(lost)})
            # A kept CLI reports these ends later; any other CLI ends them with its process.
            for call_id in sorted(moved) if lost_reason == LOST_ENDS_WITH_REPLY else ():
                lost = BackgroundEnded(call_id=call_id, outcome="lost", reason=lost_reason)
                emit({"event": "background_end", "data": background_end_data(lost)})
    except asyncio.CancelledError:
        text.flush()
        # A stopped turn sends the last report the CLI gave, as the Pi path does, before the interrupt waits.
        if usage is not None:
            cost = _turn_cost(reported, calls, prices, config)
            emit(_final_usage(usage, cost, calls))
            usage = None
        await _interrupt(provider, pump)
        while trace is not None and not queue.empty():
            trace.see(queue.get_nowait())
        raise
    finally:
        stopped: asyncio.CancelledError | None = None
        # A turn that ends or fails still filled the context, so the chat gets the CLI's last report. A failed
        # resume runs the turn again in a new session, and only that attempt reports.
        if usage is not None and not (completed is not None and completed.resume_failed):
            try:
                await asyncio.wait({prices}, timeout=_PRICE_WAIT_SECONDS)
            except asyncio.CancelledError as error:
                # A stop during the wait still sends the report and runs the cleanup below, then stops the turn.
                stopped = error
            cost = _turn_cost(reported, calls, prices, config)
            emit(_final_usage(usage, cost, calls))
        pump.cancel()
        prices.cancel()
        for task in list(helpers):
            task.cancel()
        for outcome in await asyncio.gather(pump, prices, *helpers, return_exceptions=True):
            if isinstance(outcome, Exception):
                # An approval or question helper that fails leaves the CLI's request with no answer.
                logger.error("A CLI turn helper failed", exc_info=outcome)
        for call_id in subagents:
            get_subagent_stops().discard(call_id)
        # T3 marks a request the provider can no longer answer as not resumable.
        for card_id in sorted(waiting):
            emit({"event": "approval_expired", "data": {"id": card_id}})
        if stopped is not None:
            raise stopped
    # A plan-mode turn may end with the plan and no other text.
    return "".join(reply) or plan, completed


def _speed(options: TurnOptions) -> Literal["standard", "fast", "ultrafast"]:
    """Name the price tier of a turn's speed choice.

    Args:
        options: The turn's options.

    Returns:
        The tier. A tier that Skynet does not know has the standard price.
    """
    tier = options.picked("service_tier")
    if tier is None:
        return "fast" if options.fast_mode else "standard"
    return "ultrafast" if tier == "ultrafast" else "fast" if tier in ("fast", "priority") else "standard"


def _options(factory_capabilities: frozenset[str], turn: CliTurnSettings) -> TurnOptions:
    """Pick the per-turn model options the provider declares.

    Args:
        factory_capabilities: The provider's capabilities.
        turn: The composer's options.

    Returns:
        The options; an option the provider does not declare keeps its default.
    """
    return TurnOptions(
        effort=turn.effort if "effort" in factory_capabilities else None,
        fast_mode=turn.fast_mode and "fast_mode" in factory_capabilities,
        # Each provider reads only the options that it lists for the model, so the rest change nothing.
        model_options=tuple(sorted(turn.model_options.items())),
    )


def _write_files(folder: Path, files: tuple[AttachedFile, ...]) -> tuple[Attachment, ...]:
    """Write the turn's attached files to disk for the CLI.

    Args:
        folder: An empty folder that lives as long as the turn.
        files: The files.

    Returns:
        One attachment per file, in order.
    """
    attachments = []
    for index, file in enumerate(files):
        name = path_name(Path(file.name).name)
        # One subfolder per file keeps two files with the same name apart.
        path = folder / str(index) / name
        path.parent.mkdir()
        path.write_bytes(file.data)
        attachments.append(Attachment(path=path, name=name, mime_type=file.mime_type))
    return tuple(attachments)


def _files_note(attachments: tuple[Attachment, ...]) -> str:
    """Name the attached files in the prompt, for a provider that cannot take attachments.

    Args:
        attachments: The files on disk.

    Returns:
        The note, or an empty string when there are no files.
    """
    if not attachments:
        return ""
    lines = "\n".join(f"- {item.path} ({item.mime_type})" for item in attachments)
    return f"<attached_files>\nThe user attached these files. Read them from disk.\n{lines}\n</attached_files>"


def _account_env(factory: ProviderFactory, account_id: str) -> tuple[dict[str, str], int]:
    """Build the environment that signs a CLI in to an account.

    Args:
        factory: The CLI's provider factory.
        account_id: The account.

    Returns:
        The variables, and the account's sign-out count.

    Raises:
        AccountError: ``removed`` when the account's folder is gone.
    """
    env = cli_accounts.folder_env(factory.provider_id, account_id)
    # Read before the token: a sign-out between the two reads then keeps no CLI with the old token.
    generation = login_count(factory.provider_id, account_folder(factory.provider_id, env))
    # The plan-use read uses the Claude Code account signed in to Skynet, which is the first account. The
    # token outranks a folder's own login, so an added account must never get it.
    if factory.binary != "claude":
        return env, generation
    login_token = claude_login_token(settings) if account_id == FIRST else None
    # The Mac's own sign-in comes first, as it does for local runs. Claude in Chrome also refuses a setup-token.
    if login_token and mac_signed_in():
        login_token = None
    if login_token is None and chrome_on(env):
        env["CLAUDE_CODE_ENABLE_CFC"] = "1"
    elif login_token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = login_token
    return env, generation


def _signed_out(factory: ProviderFactory, account: cli_accounts.CliAccount, *, unclear: bool = False) -> bool:
    """Tell whether the vendor's CLI says that an account is signed out.

    Args:
        factory: The CLI's provider factory.
        account: The account.
        unclear: What to return when the CLI gives no clear answer.

    Returns:
        Whether it is signed out.
    """
    try:
        known = cli_accounts.signed_in(factory.provider_id, account.id)
    except AccountError:
        return unclear
    return unclear if known is None else not known


async def _antigravity_joined(turn: CliTurnSettings | None, state_file: Path | None) -> bool:
    """Wait for the sign-in that the user's pick of Antigravity started for the turn's account.

    Args:
        turn: The turn's settings.
        state_file: The chat's session file, or ``None``.

    Returns:
        Whether the turn may start the CLI.
    """
    turn = turn or CliTurnSettings()
    chat = turn.account_chat or (state_file.parent if state_file is not None else None)
    try:
        account = await asyncio.to_thread(cli_accounts.choose, "antigravity", turn.account, chat)
        env = await asyncio.to_thread(cli_accounts.folder_env, "antigravity", account.id)
    except AccountError:
        # The turn itself refuses the account, with the reason.
        return True
    return await antigravity_sign_in.sign_in(account_folder("antigravity", env)).joined()


def _keep_account(
    factory: ProviderFactory,
    account: cli_accounts.CliAccount,
    state_file: Path,
    conversation_id: str | None,
    *,
    rewind: bool,
    checked: bool = False,
) -> None:
    """Keep a turn's account for the chat, and start a new session when it is a switch.

    A session belongs to one account, so a switch forgets the session: the turn then starts a new one
    with the earlier chat text. The old session's kept CLI ends, and the chat learns what it lost: the
    chat's route waited for a reply that was due. Every check comes before the first change, so a refused
    switch leaves the chat as it was. Call it under the chat's lock.

    Args:
        factory: The CLI's provider factory.
        account: The turn's account.
        state_file: The chat's session file.
        conversation_id: The chat, or ``None`` for a turn of no stored chat.
        rewind: Whether the turn takes back a part of the chat.
        checked: Whether the caller already found the account signed in.

    Raises:
        AccountError: ``signed_out`` for a switch to a signed-out account, or ``chat_unreadable``.
    """
    provider_id, chat = factory.provider_id, state_file.parent
    try:
        switched = cli_accounts.recorded(provider_id, chat) not in (None, account.id)
    except AccountError:
        # Only the user's pick comes this far with a damaged file, and nobody knows whose session it is.
        switched = True
    if switched and not checked and _signed_out(factory, account):
        raise AccountError("signed_out", account.label, account.id)
    if switched and (read_cli_file(state_file) or {}).get("provider") == provider_id:
        session_id = _own_session_id(state_file)
        if session_id is not None:
            end_session(session_id, LOST_CHAT_REWOUND if rewind else LOST_SETTINGS_CHANGED)
        state_file.unlink(missing_ok=True)
        state_file.with_name(CLI_FORK_FILE).unlink(missing_ok=True)
    if conversation_id is None or not chat_deleted(conversation_id):
        # A write for a deleted chat would create its folder again.
        cli_accounts.remember(provider_id, account.id, chat)


# The events that show the CLI's work apart from its text.
_WORK_EVENTS = frozenset(
    {"tool_start", "tool_output", "tool_end", "todo_update", "plan", "compaction", "pending_approval"}
)


@dataclass
class _LimitHit:
    """What one attempt of a turn says about the usage limit that stopped it.

    ``windows`` holds the limits: the window of one model, or ``None`` for the whole account. ``failed`` tells
    that the attempt ended with an error, and ``worked`` that the CLI did something for the message first.
    ``follow_up`` is the CLI's error when the limit stopped only a prompt after a finished reply.
    """

    windows: list[str | None] = dataclasses.field(default_factory=list)
    failed: bool = False
    worked: bool = False
    follow_up: str = ""

    @property
    def stopped(self) -> bool:
        """Tell whether a usage limit ended the attempt."""
        return self.failed and bool(self.windows)


def _shows_work(event: dict, limited: bool) -> bool:
    """Tell whether an event shows that the CLI worked on the message, so no other account may run it again.

    Args:
        event: The stream event.
        limited: Whether the CLI reported its usage limit before the event. Claude Code then writes the refusal
            as a reply, so text alone is no work.

    Returns:
        True for a tool, a plan, a question or, before a limit, any text.
    """
    return event["event"] in _WORK_EVENTS or (not limited and event["event"] in {"message_patch", "reasoning_patch"})


def _mark_limited(
    factory: ProviderFactory, account: cli_accounts.CliAccount, hit: _LimitHit, reached: UsageLimitReached
) -> None:
    """Remember that the turn's account is at a usage limit.

    Args:
        factory: The CLI's provider factory.
        account: The account at its limit.
        hit: Gets the limit.
        reached: The limit. One that stops a single model leaves the account's other chats where they are.
    """
    hit.windows.append(reached.window)
    try:
        cli_accounts.mark_limited(factory.provider_id, account.id, reached.resets_at, reached.window)
    except (AccountError, OSError):
        logger.warning("%s: could not store the usage limit of an account", factory.label)


def _next_accounts(
    factory: ProviderFactory, tried: set[str], windows: list[str | None]
) -> list[cli_accounts.CliAccount]:
    """List the accounts that can take over a turn, those with known quota first, then in the user's order.

    Args:
        factory: The CLI's provider factory.
        tried: The ids of the accounts that cannot.
        windows: The limits that stopped the turn; empty before it runs.

    Returns:
        The accounts; empty when the CLI's setting is off.
    """
    provider_id = factory.provider_id
    if not cli_settings.switches_accounts(provider_id):
        return []
    try:
        others = [
            other
            for other in cli_accounts.accounts(provider_id)
            if other.id not in tried
            and not other.paused
            and not any(other.limited_for(window) for window in windows or [None])
        ]
    except AccountError:
        return []
    used_up = cli_quota.used_up_accounts(settings, others)
    return sorted((other for other in others if used_up[other.id] is not True), key=lambda o: used_up[o.id] is None)


def _accounts_instead(factory: ProviderFactory, account: cli_accounts.CliAccount) -> list[cli_accounts.CliAccount]:
    """List the accounts to use instead of a turn's account that has no quota left, before the CLI starts.

    The check reads the quota that the usage bars show, so it seldom waits. An unknown quota lets the turn run.

    Args:
        factory: The CLI's provider factory.
        account: The turn's account.

    Returns:
        The accounts; empty when the turn stays on its own.
    """
    provider_id = factory.provider_id
    if not cli_settings.switches_accounts(provider_id):
        return []
    try:
        if len(cli_accounts.accounts(provider_id)) < 2:
            return []
    except AccountError:
        return []
    if not account.limited and cli_quota.used_up_accounts(settings, [account])[account.id] is not True:
        return []
    return _next_accounts(factory, {account.id}, [])


def _account_refusal(factory: ProviderFactory, error: AccountError) -> ServiceError:
    """Word an account that a turn cannot use.

    Args:
        factory: The CLI's provider factory.
        error: The account error.

    Returns:
        The error for the chat.
    """
    # The text can reach the stored chat, the model and the logs. Only ``params``, for the local UI, name the account.
    named = {"name": error.name} if error.name else {}
    unknown = "" if error.name else "_unknown"
    if error.reason == "paused":
        return ServiceError(
            f"This {factory.label} account is paused.",
            code=f"agent.cli.account_paused{unknown}",
            params={"cli": factory.label, **named},
        )
    if error.reason == "signed_out":
        return ServiceError(
            f"This {factory.label} account is signed out. Sign in under Settings > CLI providers.",
            code=f"agent.cli.account_signed_out{unknown}",
            params={
                "cli": factory.label,
                **named,
                "provider": factory.provider_id,
                "account": error.account_id,
            },
        )
    if error.reason == "unreadable":
        return ServiceError(
            f"Skynet cannot read its list of {factory.label} accounts.",
            code="agent.cli.accounts_unreadable",
            params={"cli": factory.label},
        )
    if error.reason == "chat_unreadable":
        return ServiceError(
            f"Skynet cannot read which {factory.label} account this chat uses.",
            code="agent.cli.account_choice_unreadable",
            params={"cli": factory.label},
        )
    if error.reason == "env_secret":
        return ServiceError(
            f"{factory.label} did not start. The value of {error.name} cannot be read from its password manager. "
            "Check that the password manager is unlocked.",
            code="agent.cli.env_secret",
            params={"cli": factory.label, "variable": error.name},
        )
    return ServiceError(
        f"This chat's {factory.label} account was removed.",
        code="agent.cli.account_removed",
        params={"cli": factory.label},
    )


def _chat_code_mode(factory: ProviderFactory, turn: CliTurnSettings, mode: ChatMode) -> bool:
    """Tell whether a turn's CLI runs with its own code mode.

    Claude Code has no code mode in Auto mode, and it cannot resume a code mode session with code mode off. So the
    chat's own mode decides: a plan turn of an Auto chat is Supervised, but the chat's next turn is not.

    Args:
        factory: The CLI's provider.
        turn: The turn's settings.
        mode: The chat's mode.

    Returns:
        Whether code mode is on.
    """
    return turn.code_mode and not (factory.binary == "claude" and mode is ChatMode.AUTO)


async def prewarm_host_cli(model: str, mode: ChatMode, turn: CliTurnSettings) -> bool:
    """Start a new chat's CLI ahead of its first message, for a CLI that can park a spare.

    Claude Desktop does this when a draft opens: the CLI's start-up then runs before the send.

    Args:
        model: The composer pick, ``<provider_id>/<model>``.
        mode: The chat mode.
        turn: The composer's per-turn options; files and title do not count.

    Returns:
        Whether a spare that fits the pick is ready.
    """
    resolved = registry.resolve(model)
    if resolved is None:
        return False
    factory, local_model = resolved
    prewarm = getattr(factory, "prewarm", None)
    if prewarm is None or cli_busy.is_updating(factory.provider_id):
        return False
    if not await asyncio.to_thread(factory.available):
        return False
    capabilities = factory.capabilities
    try:
        await asyncio.to_thread(cli_accounts.check_env_secrets, factory.provider_id)
        # The same account as the turn: the spare's environment is part of its key.
        account = await asyncio.to_thread(cli_accounts.choose, factory.provider_id, turn.account)
        env, generation = await asyncio.to_thread(_account_env, factory, account.id)
        # The code mode also reads this mode, as in the turn: else the spare never fits.
        mode = await asyncio.to_thread(cli_chat_mode, model, mode, env)
        config = SessionConfig(
            model=local_model,
            cwd=Path.home(),
            mode=mode,
            mcp=McpEndpoint(MCP_SERVER_NAME, "", ""),
            system_prompt="",
            env=env,
            options=_options(capabilities, turn),
            interaction_mode=turn.interaction_mode if "plan_mode" in capabilities else "default",
            code_mode=_chat_code_mode(factory, turn, mode),
            prompt_suggestions=turn.prompt_suggestions,
            login_generation=generation,
        )
        return await prewarm(config)
    except AccountError:
        return False


def cli_chat_mode(model: str, mode: ChatMode, folder: Mapping[str, str]) -> ChatMode:
    """Return the chat mode that a host CLI model really runs in.

    Args:
        model: The host CLI model.
        mode: The chat mode that the user picked.
        folder: The folder variable of the turn's account, whose settings can turn the review off.

    Returns:
        Supervised in place of Auto when the CLI has no review of its own, so an old chat asks the user
        and no call runs unchecked. Else the picked mode.
    """
    if mode is not ChatMode.AUTO:
        return mode
    resolved = registry.resolve(model)
    if resolved is None or "auto_review" not in registry.account_capabilities(resolved[0], folder):
        return ChatMode.SUPERVISED
    return mode


def account_chat_mode(model: str, mode: ChatMode, account: str | None, chat_folder: Path | None) -> ChatMode:
    """Return the chat mode that a host CLI model really runs in, before the turn takes its account.

    Args:
        model: The host CLI model.
        mode: The chat mode that the user picked.
        account: The account that the user picked, or ``None``.
        chat_folder: The chat's folder, or ``None`` for a chat that is not stored.

    Returns:
        The mode of :func:`cli_chat_mode` for the account that the turn will use.
    """
    if mode is not ChatMode.AUTO:
        return mode
    try:
        folder = cli_accounts.account_env(model.partition("/")[0], account, chat_folder)
    except AccountError:
        # The turn itself tells the user. Until then no call may run unchecked.
        return ChatMode.SUPERVISED
    return cli_chat_mode(model, mode, folder)


def can_plan(model: str) -> bool:
    """Tell whether a host CLI model has a plan mode that keeps it from changing files.

    Args:
        model: The host CLI model.

    Returns:
        Whether its provider has the mode.
    """
    resolved = registry.resolve(model)
    return resolved is not None and "plan_mode" in resolved[0].capabilities


async def run_host_cli_turn(
    react: AgentProgram,
    *,
    model: str,
    cwd: Path,
    mode: ChatMode,
    system_prompt: str,
    history: list[dict],
    fields: dict[str, Any],
    state_file: Path | None,
    emit: Callable[[dict], None],
    approve: Approve,
    ask_input: AskInput | None = None,
    steer_inbox: SteerInbox | None = None,
    turn_settings: CliTurnSettings | None = None,
    owner: str | None = None,
    subagent_excluded: frozenset[str] = frozenset(),
    subagent_prompt: str = "",
    command_note: str = "",
    typed_commands: bool = True,
    keep_alive: bool = True,
    keep_session: bool = False,
    on_restart: Callable[[], None] | None = None,
    conversation_id: str | None = None,
) -> str:
    """Run one turn on the host CLI that the composer pick names.

    Args:
        react: The turn's program; its tools are served, ``submit`` left out.
        model: The composer pick, ``<provider_id>/<model>``.
        cwd: The chat's folder: the picked folder, else the chat's scratch folder.
        mode: The chat mode; it drives the CLI's own approvals.
        system_prompt: The program's instructions.
        history: Earlier ``{role, content}`` turns; sent only when the CLI has no session to resume.
        fields: The turn's inputs by name, the user's message last.
        state_file: Where the chat keeps the CLI's resume id, or ``None`` for a chat that is not stored.
        emit: The SSE emitter.
        approve: Asks the user about one native approval request.
        ask_input: Asks the user the CLI's questions, or ``None``.
        steer_inbox: The turn's steer inbox; used only when the provider declares ``steer``.
        turn_settings: The composer's per-turn options and files, or ``None`` for the defaults.
        owner: The user who can stop the turn's subagents, when the provider declares ``stop_subagent``.
        subagent_excluded: The served tools that the CLI's subagents do not get.
        subagent_prompt: The instructions of the CLI's subagents, which name none of ``subagent_excluded``.
        command_note: What the CLI must know beside a message that starts with ``/``.
        typed_commands: Whether the user typed the message, so a ``/`` command, an ``@path`` or a ``$skill`` in it works.
        keep_alive: Whether the CLI of a stored chat may stay up after the turn.
        keep_session: Whether the next turn resumes the CLI's session also after a stop or an error, when
            the session holds this turn's prompt.
        on_restart: Called when the CLI gets the history as text, because no session holds it.
        conversation_id: The stored chat whose delete stops this CLI. A helper agent's session file does not
            name its chat, so a helper must give it here.

    Returns:
        The CLI's reply.

    Raises:
        ServiceError: When the CLI is missing, updates now, has no plan mode for a planning turn, cannot
            take back the turns, fails, or ends the turn with an error.
        TurnInterruptedError: When the user's Cancel on an approval ends the turn,
            the chat is deleted before the CLI starts, or a wake finds its kept CLI gone.
    """
    resolved = registry.resolve(model)
    if resolved is None:
        raise ServiceError(f"No CLI on this {SYSTEM_NAME} runs the model {model}.")
    factory, local_model = resolved
    if turn_settings is not None and turn_settings.interaction_mode == "plan" and not can_plan(model):
        # In its normal mode the CLI could change the files that the user only wanted a plan for.
        raise ServiceError(
            f"{factory.label} has no plan mode, so the message was not sent.",
            code="agent.cli.no_plan_mode",
        )
    async with contextlib.AsyncExitStack() as held:
        try:
            held.enter_context(cli_busy.turn(factory.provider_id))
        except cli_busy.CliUpdatingError as exc:
            raise ServiceError(
                f"{factory.label} is updating now. Send the message again when the update ends.",
                code="agent.cli.updating",
                params={"cli": factory.label},
            ) from exc
        # After the update check: a CLI can be missing for a moment while its updater replaces it.
        if not await asyncio.to_thread(factory.available):
            raise ServiceError(f"{factory.label} is not installed on this {SYSTEM_NAME}.")
        if problem := await asyncio.to_thread(cli_update.broken_problem, factory.provider_id):
            raise ServiceError(problem)
        by_agent = turn_settings is not None and turn_settings.subagent
        if (
            factory.provider_id == "antigravity"
            and not by_agent
            and not await _antigravity_joined(turn_settings, state_file)
        ):
            raise ServiceError(
                f"The {factory.label} sign-in did not finish. Send the message again to sign in.",
                code="agent.cli.sign_in_unfinished",
                params={"cli": factory.label},
            )
        await held.enter_async_context(chat_lock(state_file))
        if state_file is not None:
            running = str(state_file)
            with _RUNNING_LOCK:
                _RUNNING_TURNS.add(running)
            held.callback(_end_running, running)
            # A suggestion for the message that just came is of no use.
            cli_suggestion.stop(state_file.parent)
        # The delete finds no new session file yet, so only this turn can name the CLI that it kept. A delete
        # also cancels the turn, so this must run on each way out.
        kept: list[str] = []
        held.callback(_end_deleted_sessions, conversation_id, kept)
        # T3's CommandPolicy.ensureRollback refuses before the provider runs. The check runs under
        # the lock, so a turn of the chat that still stops has written its session.
        if (
            turn_settings
            and turn_settings.rewind
            and await asyncio.to_thread(rollback_refused, model, state_file, turn_settings.keep, cwd)
        ):
            raise ServiceError(
                f"{factory.label} cannot satisfy rollback: conversation rollback is unavailable.",
                code="agent.cli.rollback_unavailable",
            )
        # A fork's first turn holds its source chat until the CLI starts, so no source turn or edit
        # changes the session between the fork's count and the CLI's fork. A running source turn
        # already gives the fork a new session, so the fork does not wait for it.
        source_held: list[asyncio.Lock] = []
        source = await asyncio.to_thread(_fork_source, state_file)
        if source is not None and not cli_turn_running(source):
            source_lock = chat_lock(source)
            await source_lock.acquire()
            source_held.append(source_lock)
            held.callback(_release_source, source_held)

        turn = turn_settings or CliTurnSettings()
        try:
            await asyncio.to_thread(cli_accounts.check_env_secrets, factory.provider_id, retry=True)
            account = await asyncio.to_thread(
                cli_accounts.choose,
                factory.provider_id,
                turn.account,
                turn.account_chat or (state_file.parent if state_file is not None else None),
                subagent=turn.subagent,
            )
        except AccountError as error:
            raise _account_refusal(factory, error) from error

        async def use(other: cli_accounts.CliAccount, *, checked: bool) -> tuple[dict[str, str], int, ChatMode]:
            """Sign the turn in to an account, and keep that account for the chat.

            Args:
                other: The account.
                checked: Whether the account is known to be signed in.

            Returns:
                The CLI's variables, the account's sign-out count and the chat mode there.

            Raises:
                AccountError: When the account cannot be used.
            """
            # A signed-out ``agy`` opens a browser, which does not say which added account it asks for.
            added = factory.provider_id == "antigravity" and other.id != FIRST
            if added and not checked and await asyncio.to_thread(_signed_out, factory, other):
                raise AccountError("signed_out", other.label, other.id)
            env, generation = await asyncio.to_thread(_account_env, factory, other.id)
            account_mode = await asyncio.to_thread(cli_chat_mode, model, mode, env)
            # A subagent only uses the chat's account; it never sets one.
            if state_file is not None and not turn.subagent:
                await asyncio.to_thread(
                    _keep_account, factory, other, state_file, conversation_id, rewind=turn.rewind, checked=checked
                )
            return env, generation, account_mode

        async def switch(
            others: list[cli_accounts.CliAccount],
        ) -> tuple[cli_accounts.CliAccount, tuple[dict[str, str], int, ChatMode]] | None:
            """Move the turn to the first account that is signed in, and tell the chat.

            Args:
                others: The accounts that can take over.

            Returns:
                The account and what :func:`use` gives for it, or ``None`` when none of them can.
            """
            for other in others:
                # A switch must not open Antigravity's browser sign-in, so there an unclear answer counts too.
                if await asyncio.to_thread(_signed_out, factory, other, unclear=factory.provider_id == "antigravity"):
                    continue
                try:
                    signed_in = await use(other, checked=True)
                except AccountError:
                    continue
                ids = {"provider": factory.provider_id, "from": account.id, "to": other.id}
                emit({"event": "account_switched", "data": ids})
                return other, signed_in
            return None

        # A wake turn only streams what the kept CLI of this account began. Another account has no such CLI and
        # no message to answer, so there the turn would end with no text and hide the limit's error.
        switches = not turn.wake
        try:
            moved = await switch(await asyncio.to_thread(_accounts_instead, factory, account)) if switches else None
            account, signed_in = moved or (account, await use(account, checked=False))
        except AccountError as error:
            raise _account_refusal(factory, error) from error

        limit_notices: list[dict] = []
        hit = _LimitHit()

        def hold_back(event: dict) -> None:
            """Send an event, but keep a usage limit's notice until the turn's end says whether it is news.

            Args:
                event: The stream event.
            """
            data = event["data"]
            if event["event"] == "provider_notice" and (data["kind"], data["level"]) == ("rate_limit", "error"):
                limit_notices.append(event)
            else:
                hit.worked = hit.worked or _shows_work(event, bool(hit.windows))
                emit(event)

        tried: set[str] = set()
        while True:
            hit = _LimitHit()
            env, generation, account_mode = signed_in
            if state_file is not None and not turn.subagent:
                cli_suggestion.turn_runs(state_file.parent, factory.provider_id, local_model, account.id)
            try:
                reply = await _run_host_cli_turn(
                    react,
                    factory,
                    local_model,
                    env=env,
                    generation=generation,
                    account=account,
                    cwd=cwd,
                    mode=account_mode,
                    system_prompt=system_prompt,
                    history=history,
                    fields=fields,
                    state_file=state_file,
                    emit=hold_back,
                    approve=approve,
                    ask_input=ask_input,
                    steer_inbox=steer_inbox,
                    turn=turn,
                    owner=owner,
                    subagent_excluded=subagent_excluded,
                    subagent_prompt=subagent_prompt,
                    command_note=command_note,
                    typed_commands=typed_commands,
                    keep_alive=keep_alive,
                    keep_session=keep_session,
                    on_restart=on_restart,
                    conversation_id=conversation_id,
                    kept=kept,
                    hit=hit,
                    # The CLI sends events only once its session runs, so the fork exists by its first one.
                    on_event=functools.partial(_release_source, source_held),
                )
            except ServiceError:
                if not hit.stopped:
                    raise
                # The CLI's own error says it, or another account answers.
                limit_notices.clear()
                tried.add(account.id)
                # A second run could repeat a command or an edit, so only a refused message moves on.
                moved = (
                    await switch(await asyncio.to_thread(_next_accounts, factory, tried, hit.windows))
                    if switches and not hit.worked
                    else None
                )
                if moved is None:
                    raise
                account, signed_in = moved
                # The refusal can stand in the chat as a reply.
                emit({"event": "message_reset", "data": {}})
            else:
                if hit.follow_up:
                    # The reply stands, so the limit that stopped the follow-up prompt shows as the turn's notice.
                    limit_notices[:] = [
                        {"event": "provider_notice", "data": notice_data(Notice("error", hit.follow_up, "other"))}
                    ]
                return reply
            finally:
                for notice in limit_notices:
                    emit(notice)
                limit_notices.clear()


def _last_steered_turn(state_file: Path | None, session: str | None, turns: int | None, took_steer: bool) -> int:
    """Find the last turn of the session that took a steer, for a later fork's count.

    Args:
        state_file: The chat's session file, or ``None``.
        session: The session's count key after this turn, or ``None`` when the count is unknown.
        turns: The session's completed turns after this turn.
        took_steer: Whether this turn took a steer.

    Returns:
        The turn number, or 0 for none.
    """
    if session is None or turns is None:
        return 0
    if took_steer:
        return turns
    state = (read_cli_file(state_file) if state_file is not None else None) or {}
    earlier = _count(state.get("steered")) or 0
    # A new key (a rollback, a new session) starts a new count; a rollback can also drop the steered turn.
    return earlier if state.get("session") == session and earlier <= turns else 0


def _end_running(running: str) -> None:
    """Mark a chat's CLI turn as ended.

    Args:
        running: The chat's session file path.
    """
    with _RUNNING_LOCK:
        _RUNNING_TURNS.discard(running)


def _end_deleted_sessions(conversation_id: str | None, kept: list[str]) -> None:
    """End the CLIs that a turn kept up, when its chat was deleted. A second call for the same CLI does nothing.

    Args:
        conversation_id: The chat, or ``None`` for a turn of no stored chat.
        kept: The session ids of the ended turn.
    """
    if conversation_id is not None and chat_deleted(conversation_id):
        for session_id in kept:
            end_session(session_id)


async def _close_cli(provider: ChatProvider, conversation_id: str | None, kept: list[str]) -> None:
    """Close a turn's CLI, and end it for a deleted chat, also when the turn is cancelled during the close.

    Args:
        provider: The CLI.
        conversation_id: The chat, or ``None`` for a turn of no stored chat.
        kept: The session ids of the ended turn.
    """
    await provider.close()
    _end_deleted_sessions(conversation_id, kept)


def _release_source(held: list[asyncio.Lock]) -> None:
    """Free a fork's source chat once, if the fork still holds it.

    Args:
        held: The source chat's lock, or nothing once it is free.
    """
    if held:
        held.pop().release()


def chat_lock(state_file: Path | None) -> asyncio.Lock:
    """Return the lock that lets one CLI turn of a chat run at a time.

    Args:
        state_file: The chat's session file, or ``None`` for a chat that is not stored.

    Returns:
        The chat's lock; a new one for a chat that is not stored.
    """
    if state_file is None:
        return asyncio.Lock()
    lock = _CHAT_TURN_LOCKS.get(str(state_file)) or asyncio.Lock()
    _CHAT_TURN_LOCKS[str(state_file)] = lock
    return lock


def _fork_source(state_file: Path | None) -> Path | None:
    """Return the source chat's session file that a pending fork marker names.

    Args:
        state_file: The chat's session file, or ``None``.

    Returns:
        The source's session file, or ``None`` when no fork is pending.
    """
    if state_file is None:
        return None
    marker = read_cli_file(state_file.with_name(CLI_FORK_FILE)) or {}
    source = marker.get("source")
    return Path(source) if isinstance(source, str) else None


class _TurnResult:
    """The one result of a turn's prompts. A turn has more than one when a tagged model did not start."""

    def __init__(self, emit: Callable[[dict], None]) -> None:
        """Start with no prompt.

        Args:
            emit: Sends one stream event.
        """
        self._emit = emit
        self._shown = self._written = False
        self._cost: float | None = 0.0
        self._prompt_cost: float | None = None
        self._tokens: dict[str, int | None] = dict.fromkeys(_TOKEN_KINDS, 0)
        self._prompt_tokens: dict[str, int | None] = dict.fromkeys(_TOKEN_KINDS)
        self._reply = ""
        # The part of the reply that no steer closed.
        self._rest = ""
        # The reply text that the chat shows before the last steer, and after it.
        self._closed = self.open = ""
        self.ended: TurnCompleted | None = None
        self.prompts = 0
        self.joined = False

    @property
    def reply(self) -> str:
        """The turn's reply. When steers closed all of it, all closed text, which the chat takes off as a prefix."""
        return self._closed if not self.open and self._reply in self._closed else self._reply

    def steered(self) -> None:
        """Note that a steer closed the text above it. That text stays there, so no later prompt sends it again."""
        if self._shown:
            self._rest = ""
        self._closed += self.open
        self.open = ""

    def _total_cost(self) -> float | None:
        """Return the cost of all prompts, or ``None`` when one of them is unknown."""
        return None if self._cost is None or self._prompt_cost is None else self._cost + self._prompt_cost

    def _total_tokens(self) -> dict[str, int | None]:
        """Return the tokens of all prompts. A kind is ``None`` when one prompt did not report it."""
        return {kind: _sum_known([self._tokens[kind], self._prompt_tokens[kind]]) for kind in _TOKEN_KINDS}

    def send(self, event: dict) -> None:
        """Send an event of the running prompt.

        The earlier reply stays on screen until new text begins, and a cost covers the turn's earlier prompts.

        Args:
            event: The stream event.
        """
        if event["event"] == "message_reset":
            self._shown = self._written = False
            self.open = ""
        elif event["event"] == "message_patch":
            if self._shown:
                self._shown = False
                self.open = ""
                self._emit({"event": "message_reset", "data": {}})
            self._written = True
            data = event["data"]
            if data.get("phase") != "commentary" and "parent_id" not in data:
                self.open = cut_utf16(self.open, data.get("replace", 0)) + data["chunk"]
        elif event["event"] == "context_usage":
            data: dict[str, Any] = event["data"]
            self._prompt_cost = data["cost_usd"]
            data = {**data, "cost_usd": self._total_cost()}
            if "turn_tokens" in data:
                self._prompt_tokens = data["turn_tokens"]
                data["turn_tokens"] = self._total_tokens()
            event = {**event, "data": data}
        self._emit(event)

    def add(self, reply: str, ended: TurnCompleted | None) -> bool:
        """Add one prompt that ended.

        Args:
            reply: Its reply.
            ended: How it ended, or ``None`` when the CLI broke off.

        Returns:
            Whether it did not fail. A prompt that fails after a finished reply leaves that reply and its session
            as the turn's result.
        """
        self.prompts += 1
        self._cost, self._prompt_cost = self._total_cost(), None
        self._tokens, self._prompt_tokens = self._total_tokens(), dict.fromkeys(_TOKEN_KINDS)
        failed = ended is None or ended.stop_reason == "error"
        # The session can hold a part of a failed prompt, so its count is not known.
        self.joined = self.joined or ended is None or failed or ended.joined
        if not failed and reply.strip():
            self._reply, self._rest, self._shown = reply, self.open, True
        elif self._reply and not self._shown:
            if self._written:
                self._emit({"event": "message_reset", "data": {}})
            if self._rest:
                self._emit({"event": "message_patch", "data": {"chunk": self._rest}})
            self.open, self._shown = self._rest, True
        if not failed or not self._reply:
            self.ended = ended
        self._written = False
        return not failed


async def _run_host_cli_turn(
    react: AgentProgram,
    factory: ProviderFactory,
    local_model: str,
    *,
    env: dict[str, str],
    generation: int,
    account: cli_accounts.CliAccount,
    cwd: Path,
    mode: ChatMode,
    system_prompt: str,
    history: list[dict],
    fields: dict[str, Any],
    state_file: Path | None,
    emit: Callable[[dict], None],
    approve: Approve,
    ask_input: AskInput | None,
    steer_inbox: SteerInbox | None,
    turn: CliTurnSettings,
    owner: str | None,
    subagent_excluded: frozenset[str] = frozenset(),
    subagent_prompt: str = "",
    command_note: str = "",
    typed_commands: bool = True,
    keep_alive: bool = True,
    keep_session: bool = False,
    on_restart: Callable[[], None] | None = None,
    conversation_id: str | None,
    kept: list[str],
    hit: _LimitHit,
    on_event: Callable[[], None] | None = None,
) -> str:
    """Run one turn on a resolved host CLI while the chat's turn is marked as running.

    Args:
        react: The turn's program.
        factory: The CLI's provider factory.
        local_model: The CLI's own model id.
        env: The variables that sign the CLI in to the account.
        generation: The account's sign-out count, read before its token.
        account: The account that the turn uses.
        cwd: The chat's folder.
        mode: The chat mode.
        system_prompt: The program's instructions.
        history: Earlier ``{role, content}`` turns.
        fields: The turn's inputs by name.
        state_file: The chat's session file, or ``None``.
        emit: The SSE emitter.
        approve: Asks the user about one native approval request.
        ask_input: Asks the user the CLI's questions, or ``None``.
        steer_inbox: The turn's steer inbox, or ``None``.
        turn: The composer's per-turn options and files.
        owner: The user who can stop the turn's subagents.
        subagent_excluded: The served tools that the CLI's subagents do not get.
        subagent_prompt: The instructions of the CLI's subagents.
        command_note: What the CLI must know beside a message that starts with ``/``.
        typed_commands: Whether the user typed the message, so a ``/`` command, an ``@path`` or a ``$skill`` in it works.
        keep_alive: Whether the CLI of a stored chat may stay up after the turn.
        keep_session: Whether the next turn resumes the CLI's session also after a stop or an error, when
            the session holds this turn's prompt.
        on_restart: Called when the CLI gets the history as text, because no session holds it.
        conversation_id: The stored chat whose delete stops this CLI.
        kept: Gets the session id of the ended turn, whose CLI can stay up.
        hit: Gets the usage limit that stops the turn.
        on_event: Called on each event the CLI sends.

    Returns:
        The CLI's reply.

    Raises:
        ServiceError: When the CLI fails or ends the turn with an error, or a command needs code mode.
        TurnInterruptedError: When the user's Cancel on an approval ends the turn,
            the chat is deleted before the CLI starts, or a wake finds its kept CLI gone.
    """
    capabilities = factory.capabilities
    start = await asyncio.to_thread(read_session_start, state_file, factory.provider_id, cwd, account.id)
    resume_id = start.resume_id
    own_rollback = _rewind_turns(start, turn)
    if own_rollback is None or (own_rollback and "rollback" not in capabilities):
        # T3's ACP rollback: with no truncation in the CLI, a new session replays the kept turns.
        resume_id, own_rollback = None, 0
    rollback = own_rollback
    if start.fork_rollback is not None:
        rollback = own_rollback + start.fork_rollback
        # A plain resume of the copied id would write into the source chat's session.
        if "fork" not in capabilities or (rollback and "rollback" not in capabilities):
            resume_id = None
    if start.rewound_to is not None and state_file is not None:
        # After a crash in this turn nobody knows whether the CLI dropped the turns, and a second rollback
        # would drop kept ones. With no file, the turn after the crash replays the chat.
        await asyncio.to_thread(state_file.unlink, missing_ok=True)
    lost_steer = took_steer = False
    # Claude Code is the only CLI that cannot resume a code mode session with code mode off, so only its
    # sessions get the mark.
    code_mode = factory.binary == "claude" and _chat_code_mode(factory, turn, mode)
    leaves = False
    if resume_id is not None and not turn.wake:
        try:
            leaves = _leaves_session(start, code_mode, str(list(fields.values())[-1]) if fields else "", typed_commands)
        except ServiceError:
            if own_rollback:
                # The edit already took back stored turns that the session still holds.
                await asyncio.to_thread(
                    _write_resume_id, state_file, factory.provider_id, cwd, None, conversation_id=conversation_id
                )
            raise
    new_works = False
    shown = ""
    closed = 0
    taken: list[str] = []

    def on_output() -> None:
        """Note that the new session answers, so it takes the place of the one that the turn leaves."""
        nonlocal new_works
        new_works = True

    def store_unfinished(stopped: bool) -> None:
        """Store what the next turn resumes, after a turn that did not end well.

        Args:
            stopped: Whether the user stopped the turn; else it failed.
        """
        # A follow-up prompt resumes the session of the turn's first prompt, which can be a new one.
        new = not resumed if result.prompts else resume is None
        # The stopped turn may not have given the session the earlier messages that it still needs.
        owed = start.owes_history if resumed else owes_history
        if keep_session:
            # A session that the turn leaves does not hold this turn's prompt, so a helper forgets it.
            left = leaves and not new
            store(
                None if left else trace.session,
                code_mode=code_mode if new else start.code_mode,
                owes_history=owed,
            )
        elif leaves and not new_works:
            # The left session is still the chat's only good one. A pending fork stays pending; its source did
            # not change. The left CLI may have added a turn of its own, so the old count is not trusted.
            if start.fork_rollback is None or own_rollback:
                _write_stopped_turn(store, start, resume_id, own_rollback or 0)
        elif stopped:
            held = dataclasses.replace(start, code_mode=code_mode, owes_history=owed) if new else start
            _write_stopped_turn(store, held, resume, rollback or 0)
        else:
            # T3 keeps the provider thread of a failed run, so the next message goes on in it. The CLI must have
            # shown that it opened the session: a session it refuses would fail every later turn the same way.
            plain = bool(result.prompts) or (resumed and not rollback and start.fork_rollback is None)
            opened = trace.session or (trace.resume_id or (resume if trace.worked else None) if plain else None)
            store(opened, code_mode=code_mode if new else start.code_mode, owes_history=owed)

    result = _TurnResult(emit)
    if steer_inbox is not None:
        store_steer = steer_inbox.on_taken
        send_steered = steer_inbox.emit

        def on_taken(text: str) -> None:
            """Store a steer the CLI took, and note a failure.

            Args:
                text: The steer text.
            """
            nonlocal lost_steer, took_steer
            taken.append(text)
            if store_steer is None:
                return
            try:
                store_steer(text)
            except Exception:
                lost_steer = True
                raise
            took_steer = True

        def send_steer(event: dict) -> None:
            """Close the reply text above the steer.

            Args:
                event: The ``steer_applied`` event.
            """
            result.steered()
            send_steered(event)

        steer_inbox = dataclasses.replace(steer_inbox, on_taken=on_taken, emit=send_steer)
    token = secrets.token_urlsafe(32)
    server = _ToolServer(react, token, subagent_excluded, tool_search="tool_search" in capabilities)
    completed: TurnCompleted | None = None
    deleted = False
    resumed = False
    typed = False
    owes_history = False
    anywhere = getattr(factory, "commands_anywhere", False)
    # A CLI that starts before an update ends must not give its old commands to the new version.
    stamp = await asyncio.to_thread(version_stamp, factory, account_folder(factory.provider_id, env))
    provider: ChatProvider | None = None
    trace = _SessionTrace()
    store = partial(
        _write_resume_id,
        state_file,
        factory.provider_id,
        cwd,
        conversation_id=conversation_id,
        account=account.id,
    )

    def keep_commands(listed: CommandsListed) -> None:
        """Keep the commands that the turn's CLI reported for the composer's menu.

        Args:
            listed: The CLI's list.
        """
        remember(factory, account_folder(factory.provider_id, env), cwd, clean(listed.rows), stamp, listed.full)

    async def run_session(config: SessionConfig, text: str) -> tuple[str, TurnCompleted | None]:
        """Send one prompt to the CLI and stream its turn.

        Args:
            config: The session.
            text: The prompt.

        Returns:
            The reply and how the turn ended; no end when the chat was deleted before the prompt.
        """
        nonlocal trace, deleted, provider
        # A CLI whose start can ask for a sign-in opens the new session in the process that runs.
        provider = provider or factory.create()
        trace = _SessionTrace()
        running = _RunningCli(
            asyncio.get_running_loop(),
            provider,
            background_work="background_work" in capabilities,
        )
        if conversation_id is not None and not _add_running_cli(conversation_id, running):
            deleted = True
            await provider.close()
            return "", None
        ended: TurnCompleted | None = None
        reopen = False
        allowed, lost = _session_allowances(state_file, cwd, config.mode) if state_file else (None, None)
        try:
            said, ended = await _stream_turn(
                provider,
                config,
                text,
                set(server.names),
                result.send,
                approve,
                ask_input=ask_input,
                steer_inbox=steer_inbox if "steer" in capabilities else None,
                stop_owner=owner if "stop_subagent" in capabilities else None,
                on_event=on_event,
                allowed=allowed,
                ended=lost,
                on_title=turn.on_title,
                on_limit=partial(_mark_limited, factory, account, hit),
                trace=trace,
                lost_reason=LOST_CLI_CLOSED if "background_work" in capabilities else LOST_ENDS_WITH_REPLY,
                shown=shown if config.resume_id is None else "",
                closed=closed if config.resume_id is None else 0,
                on_output=on_output if config.resume_id is None else None,
                on_commands=keep_commands,
                anywhere=anywhere,
                store_image=turn.store_image,
                files_folder=Path(folder),
            )
            # Only the first prompt gets another session; a follow-up prompt that fails ends the CLI.
            failed = ended is not None and ended.resume_failed and not turn.wake and not result.prompts
            reopen = failed and getattr(provider, "reopens", False)
            return said, ended
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.to_thread(store_unfinished, True))
            raise
        except Exception:
            await asyncio.to_thread(store_unfinished, False)
            raise
        finally:
            if conversation_id is not None:
                _remove_running_cli(conversation_id, running)
            # A stop must still end the CLI's process group.
            if ended is not None and ended.resume_id:
                kept.append(ended.resume_id)
            if not reopen:
                await asyncio.shield(_close_cli(provider, conversation_id, kept))
                provider = None

    with tempfile.TemporaryDirectory(prefix="skynet-cli-files-") as folder:
        attachments = await asyncio.to_thread(_write_files, Path(folder), turn.files)
        note = "" if "attachments" in capabilities else _files_note(attachments)
        if note:
            attachments = ()
        if server.names:
            emit({"event": "tool_names", "data": {"names": server.names}})
        async with _serve(server) as url:
            # A session that cannot be resumed gives way to a new one; it gets the whole history.
            # A wake turn only streams the kept CLI's own turn; a new session has nothing to stream.
            for resume in (resume_id,) if turn.wake else (resume_id, None) if resume_id else (None,):
                # A resumed session already holds the earlier turns.
                missing = history if resume is None or start.owes_history else []
                if history and not resume and on_restart is not None:
                    on_restart()
                message = str(list(fields.values())[-1]) if fields else ""
                typed = typed_commands and message.startswith("/") and (not missing or _typed_command(message))
                owes_history = typed and bool(missing)
                if typed:
                    # The CLI runs its own slash command (T3 sends ``/goal`` and ``/compact`` as typed). A command
                    # must be the whole message, so the earlier messages wait for the next one.
                    prompt = message
                    if owes_history and not resume:
                        emit({"event": "provider_notice", "data": notice_data(COMMAND_WITHOUT_HISTORY)})
                else:
                    # T3 only logs a lost session; the user must know that context is lost. A session that the
                    # turn leaves on purpose is not lost.
                    if history and resume_id is not None and resume is None and not leaves and not turn.subagent:
                        emit({"event": "provider_notice", "data": notice_data(SESSION_RESTARTED)})
                    prompt = turn_prompt(missing, fields, inert=anywhere)
                # A model wrote each part of a helper's task.
                prompt = _user_text(prompt if typed_commands else model_text(prompt), anywhere)
                config = SessionConfig(
                    model=local_model,
                    cwd=cwd,
                    mode=mode,
                    mcp=McpEndpoint(MCP_SERVER_NAME, url, token),
                    system_prompt=system_prompt,
                    subagent_prompt=subagent_prompt,
                    command_note=command_note,
                    resume_id=resume,
                    env=env,
                    options=_options(capabilities, turn),
                    interaction_mode=turn.interaction_mode,
                    code_mode=_chat_code_mode(factory, turn, mode),
                    prompt_suggestions=turn.prompt_suggestions,
                    leave_session=leaves and resume is not None,
                    plan_required=turn.plan_required,
                    attachments=attachments,
                    fork=resume is not None and start.fork_rollback is not None,
                    rollback_turns=rollback if resume else 0,
                    title_message=turn.title_message if turn.on_title is not None else "",
                    title=turn.title,
                    # Only a stored chat resumes its session, so only its CLI is worth keeping up.
                    keep_alive=keep_alive and state_file is not None,
                    login_generation=generation,
                    wake=turn.wake,
                    subagent=turn.subagent,
                    on_wake=turn.on_wake if state_file is not None else None,
                    on_background_end=turn.on_background_end if state_file is not None else None,
                )
                reply, completed = await run_session(config, f"{prompt}\n\n{note}" if note else prompt)
                if deleted:
                    break
                resumed = resume is not None
                if completed is None or not completed.resume_failed or turn.wake:
                    break
                logger.warning("%s could not resume its session: %s", factory.label, completed.error)
                if leaves and reply:
                    # The left CLI gave a reply of its own first. The chat shows it, and the new session must know it.
                    shown, closed = reply, len(reply) - len(result.open)
                    history = [*history, {"role": "assistant", "content": reply.strip()}]
                if taken:
                    # The refused session took these messages with it, so they join the message that starts the
                    # new one. That session then holds one prompt for the turn, as with no steer.
                    name, message = list(fields.items())[-1]
                    fields = {**fields, name: "\n\n".join([str(message), *taken])}
                    took_steer = False
            # A tagged model that did not start keeps the turn open: the same session gets one more prompt. No CLI
            # has a hook that all of them share, so this works the same for each one.
            going = not deleted and result.add(reply, completed)
            # A first prompt that ended well in the new session settles that the old one is left.
            leaves = leaves and not (going and completed is not None and completed.stop_reason == "end_turn")
            while (
                going
                and react.owed is not None
                and not turn.wake
                and result.ended is not None
                and result.ended.stop_reason == "end_turn"
                and (more := react.owed(bool(result.ended.resume_id))) is not None
            ):
                resume = result.ended.resume_id
                config = dataclasses.replace(
                    config,
                    resume_id=resume,
                    fork=False,
                    rollback_turns=0,
                    attachments=(),
                    title_message="",
                    command_note="",
                    leave_session=False,
                )
                try:
                    reply, completed = await run_session(config, _user_text(model_text(more), anywhere))
                except Exception:
                    if not result.reply:
                        react.owed(False)
                        raise
                    logger.warning("%s broke off in a follow-up prompt", factory.label, exc_info=True)
                    reply, completed = "", None
                if deleted:
                    break
                going = result.add(reply, completed)
                if not going and hit.windows and result.reply:
                    detail = (completed.error if completed else None) or "the usage limit was reached"
                    hit.follow_up = f"{factory.label} could not answer: {detail}"
                if not going:
                    # Nothing asks for the missing models any more, so each one gets its failed row.
                    react.owed(False)
    if deleted:
        # The delete had no CLI to interrupt yet, so the turn ends before its prompt runs.
        raise TurnInterruptedError("")
    reply, completed = result.reply, result.ended
    if completed is not None and completed.stop_reason == "interrupted":
        # The user's Cancel on an approval interrupts the CLI; it ends the turn as a stop does, with no error,
        # as T3 marks the turn interrupted.
        await asyncio.to_thread(store_unfinished, True)
        raise TurnInterruptedError(reply)
    if turn.wake and completed is not None and completed.resume_failed:
        # The kept CLI ended before this turn could take it. The user typed nothing, so there is nothing to
        # fail: the turn ends with no reply, and the session stays for the next message. The CLI may have written
        # its own turn to the session, so the old count is not trusted.
        if resume is not None:
            await asyncio.to_thread(store_unfinished, True)
        logger.info("%s: the kept CLI ended before its wake turn", factory.label)
        raise TurnInterruptedError(reply)
    if completed is not None and completed.unknown_command:
        # Nothing ran, so the chat keeps the session that it had.
        if not resumed or rollback or start.fork_rollback is not None:
            await asyncio.to_thread(_write_stopped_turn, store, start, resume, rollback or 0)
        raise ServiceError(
            f"{factory.label} has no command /{completed.unknown_command} here, so nothing was sent. If it is a "
            "command of the terminal, run it in the CLI in a terminal.",
            code="agent.cli.unknown_command",
            params={"command": f"\u2066/{completed.unknown_command}\u2069", "cli": factory.label},
        )
    if completed is None or completed.stop_reason != "end_turn":
        await asyncio.to_thread(store_unfinished, False)
        hit.failed = True
        # A message that the CLI took while it ran left its store, so a second run would lose it.
        hit.worked = hit.worked or bool(taken)
        detail = (completed.error if completed else None) or (
            "the turn was interrupted" if completed else "the CLI ended with no answer"
        )
        logger.warning("%s turn failed: %s", factory.label, detail)
        # The CLI's own text tells the user to sign in with a command, which would use the wrong folder.
        typed_out = completed is not None and completed.signed_out
        if account.id != FIRST and (typed_out or await asyncio.to_thread(_signed_out, factory, account)):
            raise _account_refusal(factory, AccountError("signed_out", account.label, account.id))
        message = f"{factory.label} could not answer: {detail}"
        if typed_out:
            # The first account keeps the CLI's text: Settings does not hold every sign-in of its own.
            ids = {"provider": factory.provider_id, "account": account.id}
            raise ServiceError(message, code="agent.cli.account_signed_out", params=ids)
        raise ServiceError(message)
    session, turns = _session_count(start, resumed, own_rollback)
    if turns is not None:
        # Each prompt about a missing tagged model is one more turn of the CLI's session.
        turns += result.prompts - 1
    if lost_steer or typed or turn.wake or result.joined:
        # A steer the CLI holds with no stored row would make a later rewind or fork cut one message too
        # few, and a slash command may start no CLI turn. A turn that the CLI began by itself holds one prompt
        # for each background task that ended, and the stream does not say how many. With no count, a rewind
        # over the session replays the kept history instead.
        session, turns = None, None
    steered = await asyncio.to_thread(_last_steered_turn, state_file, session, turns, took_steer)
    code = start.code_mode if resumed else code_mode
    await asyncio.to_thread(
        store, completed.resume_id, session, turns, steered, code_mode=code, owes_history=owes_history
    )
    if session is not None and turns is not None:
        emit({"event": "cli_session", "data": {"session": session, "turns": turns}})
    return reply


def _leaves_session(start: SessionStart, code_mode: bool, message: str, commands: bool) -> bool:
    """Decide, before a CLI starts, whether a turn leaves its session because code mode is off now.

    This is the one rule for the ``code_mode`` mark of the session file. The mark means that Skynet started
    the session with code mode on: Claude Code cannot resume such a session with code mode off, and it gives
    a session that started without code mode none later. So:

    - Only a turn that started a new session sets the mark, from its own setting. A turn that resumed the
      session, a stopped turn and a fork keep the old mark.
    - A marked session with code mode off is left for a new session, which gets the chat's history. Each
      other session is resumed.
    - The session file names the old session until the new one shows its first text or tool call.
    - A new session would get a command of the CLI as text for the model. So the command is refused here, and
      the session stays. Only an edit that took back turns of the session forgets it.

    Args:
        start: The session the turn would resume.
        code_mode: Whether the turn's CLI runs with code mode.
        message: The user's message.
        commands: Whether a message that starts with ``/`` goes to the CLI as its own command.

    Returns:
        Whether the turn needs a new session.

    Raises:
        ServiceError: When the message is a command.
    """
    if not start.code_mode or code_mode:
        return False
    # The new session would run the message by this same rule. With another rule here, a nested command such as
    # ``/git/commit`` would leave the session and then run without the chat's history.
    if commands and message.startswith("/") and _typed_command(message):
        raise ServiceError(
            "This chat started with code mode, so the command did not run. Turn on Code mode and leave Auto mode, "
            "or send a normal message first.",
            code="agent.cli.command_needs_code_mode",
        )
    return True


def _write_stopped_turn(store: Callable[..., None], start: SessionStart, resume: str | None, rollback: int) -> None:
    """Store the session of a turn that the user stopped.

    The stopped turn may or may not be in the session, so its count is unknown. A
    rollback, fork or new session left the stored id pointing at other turns.

    Args:
        store: Stores the session id that the chat keeps, or forgets the session on ``None``.
        start: The session the turn continued.
        resume: The session id the turn resumed, or ``None`` for a new session.
        rollback: How many of the session's last turns the turn dropped.
    """
    plain = resume is not None and not rollback and start.fork_rollback is None
    store(resume if plain else None, code_mode=start.code_mode, owes_history=start.owes_history)


def _rewind_turns(start: SessionStart, turn: CliTurnSettings) -> int | None:
    """Count the session's last turns that a rewind drops.

    Args:
        start: The session the turn continues.
        turn: The composer's per-turn options.

    Returns:
        The count, 0 when nothing was rewound, or ``None`` when the kept turns are not in the session.
    """
    # An earlier rewind of the chat can have left turns in the session.
    shown = start.turns if start.rewound_to is None else start.rewound_to
    if not turn.rewind:
        return 0 if start.turns is None or shown is None else start.turns - shown
    keep = turn.keep
    if keep is None or start.session != keep[0] or start.turns is None or shown is None or start.turns < keep[1]:
        return None
    return start.turns - min(shown, keep[1])


def _session_count(start: SessionStart, resumed: bool, own_rollback: int) -> tuple[str | None, int | None]:
    """Count the completed turns of the session after a turn that ended well.

    A rollback of a plain resume rewrites the session's later turns, so it
    gets a new key: a pending fork that counted the old turns must not trust
    the new ones.

    Args:
        start: The session the turn continued.
        resumed: Whether the turn ran in that session, not in a new one.
        own_rollback: How many of the session's last turns the turn dropped before it ran.

    Returns:
        The count's key and the turn count, or ``(None, None)`` when the count is unknown.
    """
    if not resumed:
        return uuid.uuid4().hex, 1
    if start.session is None or start.turns is None or start.turns < own_rollback:
        return None, None
    session = uuid.uuid4().hex if own_rollback and start.fork_rollback is None else start.session
    return session, start.turns - own_rollback + 1
