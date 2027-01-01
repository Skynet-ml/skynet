"""Skynet's own tools in an engine chat: one address and one token for the chat's whole life.

One loopback listener serves every chat, each at its own path. For an engine in WSL it is in the Linux system. The
tokens and the port are in one private file, so both stay the same after a restart of the app. A chat's tool list is
built at its first request, and again after each message that Skynet sends to the chat. The approval gate around each tool is the one of Skynet's other chats.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import dspy
import uvicorn
from mcp import types
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from ...billing.credential_safety import scrub_model_config
from ...config import settings
from ...connectors.saved_secrets import SavedSecretStore
from ...service_gateway.agents.agent_program import AgentProgram
from ...service_gateway.agents.artifact_manage import delete_artifacts_tool
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.cli_turn import _result, _ToolServer
from ...service_gateway.agents.code import _reply_language
from ...service_gateway.agents.computer_tools import computer_available, computer_needs_approval, computer_tools
from ...service_gateway.agents.connector_tools import DATASET_IMPORT_TOOLS
from ...service_gateway.agents.deferred_tools import (
    CALL_TOOL,
    SEARCH_TOOL,
    DeferredTools,
    call_tool_spec,
    proxied_call,
    search_text,
)
from ...service_gateway.agents.docs_tools import build_docs_tools
from ...service_gateway.agents.feedback import FeedbackTarget, send_feedback_tool
from ...service_gateway.agents.generalist import (
    WizardState,
    _ApprovalGatedTool,
    _github_repo_tools,
    _mcp_session,
    _never_ask,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    get_approval_registry,
    note_sample_language,
    scope_artifact_tool,
    scope_wizard_tool,
    screen_tools,
    tools_for,
)
from ...service_gateway.agents.github_mcp import tool_from_mcp
from ...service_gateway.agents.local_chat_tools import add_mcp_server_tool, send_to_user_tool
from ...service_gateway.agents.mcp_connector_tools import account_connector_tools
from ...service_gateway.agents.other_chats import other_chat_tools
from ...service_gateway.agents.pi_bridge import _LoopbackServer
from ...service_gateway.agents.secret_manage import secret_current_hosts, secret_manage_tools, secret_save_hosts
from ...service_gateway.agents.secret_request import secret_request_tool
from ...service_gateway.agents.skills import discover_skills, listed_skills, skill_tool
from ...storage.artifacts import ArtifactStore
from .. import wsl_engine
from ..chat_providers import registry
from ..chat_providers.base import ChatMode, turn_mode
from ..chat_providers.claude import PROVIDER_ID as CLAUDE
from ..cli_accounts import AccountError, account_env
from ..installed_skills import own_skill_names
from ..picked_folders import is_picked
from .accounts import sync
from .client import T3Client, T3DisconnectedError, T3EngineError
from .engine import get_engine
from .history import MAX_CHAT_ID, link_chats
from .own_modes import WORKING
from .skill_switch import switched_on
from .tool_relay import Allow, relay
from .turn_context import repository_token, screen_key, screen_own_tools, turn_state

logger = logging.getLogger(__name__)

STATE_FILE = "engine-chat-tools.json"
CHAT_MODES = {
    "approval-required": ChatMode.SUPERVISED,
    "auto-accept-edits": ChatMode.AUTO_ACCEPT_EDITS,
    "auto": ChatMode.AUTO,
    "full-access": ChatMode.FULL_ACCESS,
}
# A chat can work for hours after its last message. Each message makes a new header.
AUTHORIZATION_SECONDS = 24 * 60 * 60
_PATH = re.compile(r"/chats/([^/]+)/mcp/?")
_CLOSE_SECONDS = 10
_RELAY_SECONDS = 10.0
_RELAY_WAIT_SECONDS = 1.0
_MODEL_CONFIGS = ("model_config", "reflection_model_config")
_KEPT_ENDS = 50
_UNCHECKED = "Skynet cannot check this chat now, so the tool did not run."
_LENT = (
    "This chat's tools are closed while an agent that this chat started does its first work, because that agent "
    "holds the same key. Try again when it is done."
)
_NO_ROW = "chat_not_found"
_IMPORTED = (
    "This chat came from another app, and Skynet cannot connect runs, tabs or files to it. Tell the user to start "
    "a new chat for this, or to fork this chat. Do not try again here."
)
# The CLI's own id of the call that runs. Claude Code sends it with each call; a CLI that sends none leaves this empty.
_NATIVE_META = "claudecode/toolUseId"
_NATIVE_CALL: ContextVar[str | None] = ContextVar("native_call", default=None)
# A card or a question opens with the first event and ends with one of the others.
_OPENS = {"pending_approval": "id", "user_input_request": "request_id"}
_CLOSES = {"approval_resolved": "id", "user_input_resolved": "request_id"}


@dataclass(frozen=True)
class ChatTools:
    """What the tools of one chat are built from."""

    chat_id: str
    username: str
    provider_id: str
    account_id: str | None
    model: str
    folder: str
    mode: ChatMode
    away: bool
    allowed: set[str]
    emit: Callable[[dict[str, Any]], None]
    # The engine's own mode. ``mode`` is Supervised in plan mode, but the engine still loads what this mode allows.
    engine_mode: str = ""
    # The user's MCP servers that are on or off for this chat, by name: the chat's switches over its folder's.
    mcp_switches: Mapping[str, bool] = field(default_factory=dict)
    # The wizard fields that came with the turn's message, and the language of the user's screen.
    wizard_state: Mapping[str, Any] = field(default_factory=dict)
    locale: str | None = None


@dataclass(frozen=True)
class _Screen:
    """What the user's screen had when a message left it."""

    message_id: str = ""
    state: Mapping[str, Any] = field(default_factory=dict)
    locale: str | None = None


@dataclass
class _Chat:
    """The state of one chat in this process."""

    # The "allow for this chat" answers; they outlive one build of the tool list.
    allowed: set[str] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    session: "_Session | None" = None
    open_cards: dict[str, dict[str, Any]] = field(default_factory=dict)
    readers: set[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=set)
    # The last ended calls, for a reader whose stream broke or opened late.
    ended: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=_KEPT_ENDS))
    screen: _Screen = field(default_factory=_Screen)
    # The screens of messages that wait behind a running turn, the oldest first.
    waiting: list[_Screen] = field(default_factory=list)
    # A side chat has Skynet's own row.
    linked: bool = False


def _without_keys(state: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the wizard fields without the model keys that the user typed.

    Args:
        state: The wizard fields.

    Returns:
        The copy, which can go to a file.
    """
    configs = {name: value for name, value in state.items() if name in _MODEL_CONFIGS and isinstance(value, dict)}
    return {**state, **{name: scrub_model_config(value) for name, value in configs.items()}}


Builder = Callable[[ChatTools, AsyncExitStack], Any]


class _Backend:
    """What the API gives this module at its start."""

    engine: Any = None
    authorization: Callable[[str], str | None] | None = None


def configure(engine: Any, authorization: Callable[[str], str | None]) -> None:
    """Set the database and the signer of the platform tools' header.

    Args:
        engine: The database engine.
        authorization: Makes the ``Authorization`` header of an account.
    """
    _Backend.engine = engine
    _Backend.authorization = authorization


def server_name(chat_id: str) -> str:
    """Return the name of a chat's tool server in the engine. It must match ``serverName`` of the engine adapter.

    Args:
        chat_id: The chat.

    Returns:
        The name.
    """
    return f"skynet-{hashlib.sha256(chat_id.encode()).hexdigest()[:16]}"


def chat_mode(chat: Mapping[str, Any]) -> ChatMode:
    """Return the mode that Skynet's gate uses for an engine chat now.

    Args:
        chat: The engine's summary of the chat.

    Returns:
        The mode. Plan mode asks as Supervised does.
    """
    mode = CHAT_MODES.get(str(chat.get("permissionMode")), ChatMode.SUPERVISED)
    return turn_mode(mode, "plan" if chat.get("interactionMode") == "plan" else "default")


def lent(chat_id: str, chats: Iterable[Mapping[str, Any]], owners: Iterable[str]) -> bool:
    """Tell whether another agent can hold this chat's token now.

    T3 gives a chat that an agent starts the tools of the parent chat, until its first turn ends.

    Args:
        chat_id: The chat whose token came in.
        chats: The engine's chats.
        owners: The chats that Skynet gave a token of their own, such as forks.

    Returns:
        True while a chat with no token of its own works below this chat.
    """
    own = set(owners)
    children: dict[Any, list[Mapping[str, Any]]] = {}
    for chat in chats:
        if chat["id"] not in own:
            children.setdefault(chat.get("parentId"), []).append(chat)
    below, seen = [chat_id], {chat_id}
    while below:
        for child in children.get(below.pop(), []):
            if child["id"] in seen:
                continue
            if child.get("status") in WORKING:
                return True
            seen.add(child["id"])
            below.append(child["id"])
    return False


def _link_side_chat(username: str, chat: Mapping[str, Any]) -> None:
    """Add Skynet's own row of a side chat, so that its runs, tabs and files have a chat.

    Args:
        username: The chat's owner.
        chat: The engine's summary of the chat.
    """
    with Session(_Backend.engine) as session:
        if link_chats(session, username, [{**chat, "sideChat": False}]):
            session.commit()


def _unattributed(chats: Iterable[Mapping[str, Any]], owners: Iterable[str]) -> bool:
    """Tell whether a chat works that an agent started and whose parent the engine does not name.

    T3 names no parent for a chat from its tool ``create_threads``. Only the form of the id shows its origin.

    Args:
        chats: The engine's chats.
        owners: The chats that Skynet gave a token of their own.

    Returns:
        True while one works.
    """
    own = set(owners)
    return any(
        str(chat["id"]).startswith("thread:")
        and chat["id"] not in own
        and chat.get("parentId") is None
        and chat.get("status") in WORKING
        for chat in chats
    )


def _started_chats(snapshot: Mapping[str, Any]) -> bool:
    """Tell whether the agent of a chat used T3's own tools, so another chat can hold this chat's token.

    Args:
        snapshot: The engine's copy of the chat.

    Returns:
        True after such a call, also while it still runs.
    """
    for message in snapshot.get("messages") or []:
        for frame in message.get("frames") or []:
            data = frame.get("data") or {}
            if data.get("kind") == "thread_created" or "t3-code" in str(data.get("tool") or ""):
                return True
    return False


class _ChatServer(_ToolServer):
    """The tool server of one chat, which reads the chat's state in the engine before each call."""

    def __init__(
        self, program: AgentProgram, token: str, *, chat_id: str, tool_search: bool, check: Callable[[], Any]
    ) -> None:
        """Bind the server to one chat.

        Args:
            program: The chat's tools.
            token: The chat's token.
            chat_id: The chat.
            tool_search: Whether the CLI searches for tools itself.
            check: Returns why the call must not run, or ``None``.
        """
        super().__init__(program, token, tool_search=tool_search)
        self._check = check
        self._chat_id = chat_id
        # Most CLIs read the tool list one time, but the list changes with the screen of the setup.
        self._all = DeferredTools(
            (tool.format_as_litellm_function_call()["function"] for tool in self._tools.values()), (), limit=0
        )

    async def _list_tools(self) -> list[types.Tool]:
        """List the chat's tools, with a search and a call for the ones that the CLI's own list lacks.

        Returns:
            The tools.
        """
        listed = await super()._list_tools()
        names = {tool.name for tool in listed}
        search: dict[str, Any] = {
            **self._all.search_spec(),
            "description": "Read the input schemas of this server's tools that your own list lacks. Query forms: "
            '"select:name_a,name_b" for exact names; other words search names and descriptions.',
        }
        return listed + [
            types.Tool(
                name=spec["name"],
                description=spec["description"],
                inputSchema=spec["parameters"],
                _meta={"anthropic/alwaysLoad": False} if self._tool_search else None,
            )
            for spec in (search, call_tool_spec())
            if spec["name"] not in names
        ]

    async def _run_tool(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        """Run one tool call when the chat may use its tools now.

        Args:
            name: The tool.
            args: The arguments.

        Returns:
            The result.
        """
        meta = self._server.request_context.meta
        native = (meta.model_extra or {}).get(_NATIVE_META) if meta else None
        _NATIVE_CALL.set(native if isinstance(native, str) else None)
        if refusal := await self._check():
            return types.CallToolResult(content=[types.TextContent(type="text", text=refusal)], isError=True)
        if name == SEARCH_TOOL:
            return _result(search_text(self._all.search(args), schemas=True))
        if name == CALL_TOOL:
            name, args = proxied_call(args)
        result = await super()._run_tool(name, args)
        if len(self._chat_id) > MAX_CHAT_ID and any(
            isinstance(part, types.TextContent) and _NO_ROW in part.text for part in result.content
        ):
            return _result(_IMPORTED, is_error=True)
        return result


class _Session:
    """One build of a chat's tool list, in a task that owns its connections."""

    def __init__(self, chat: ChatTools, token: str, build: Builder, check: Callable[[dict[str, Any]], Any]) -> None:
        """Store what the build needs.

        Args:
            chat: What the tools are built from.
            token: The chat's token.
            build: Makes the tools.
            check: Returns why a call must not run, or ``None``; it gets the tools.
        """
        self._chat, self._token, self._build, self._check = chat, token, build, check
        self.tools: dict[str, dspy.Tool] = {}
        self._closing = asyncio.Event()
        self._ready: asyncio.Future[_ChatServer] = asyncio.get_running_loop().create_future()
        # The connections must close in the task that opened them.
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        """Build the tools and keep their connections until :meth:`close`."""
        server = None
        try:
            async with AsyncExitStack() as stack:
                self.tools = tools = {str(tool.name): tool for tool in await self._build(self._chat, stack)}
                server = _ChatServer(
                    AgentProgram("request -> answer", list(tools.values())),
                    self._token,
                    chat_id=self._chat.chat_id,
                    tool_search=self._chat.provider_id == CLAUDE,
                    check=partial(self._check, tools),
                )
                async with server.manager.run():
                    self._ready.set_result(server)
                    await self._closing.wait()
                    server.stop.set()
        except Exception as error:
            if self._ready.done():
                logger.warning("The tools of an engine chat did not close cleanly: %r", error)
            else:
                self._ready.set_exception(error)
        finally:
            if not self._ready.done():
                self._ready.cancel()

    async def server(self) -> _ChatServer:
        """Wait for the tools.

        Returns:
            The server.
        """
        return await asyncio.shield(self._ready)

    def outdated(self, engine_mode: str) -> bool:
        """Tell whether a new mode of the chat needs another tool list now.

        A message that waits behind a running turn gets no new list from :meth:`ChatToolServers.before_turn`. Only
        Cursor's list depends on the mode, because the engine loads its project servers only with full access.

        Args:
            engine_mode: The chat's present mode in the engine.

        Returns:
            True when the mode changed and no call runs that a new list would end.
        """
        return self._chat.provider_id == "acp:cursor" and self._chat.engine_mode != engine_mode and self.idle()

    def idle(self) -> bool:
        """Tell whether the tools are ready and no call runs.

        Returns:
            True when a new list ends nothing.
        """
        ready = self._ready.done() and not self._ready.cancelled() and self._ready.exception() is None
        return ready and not self._ready.result()._requests

    async def close(self) -> None:
        """End the calls and close the connections."""
        self._closing.set()
        _done, running = await asyncio.wait({self._task}, timeout=_CLOSE_SECONDS)
        for task in running:
            task.cancel()
        if self._ready.done() and not self._ready.cancelled():
            # Mark the error as read. The request that waited for the tools reported it.
            self._ready.exception()


class ChatToolServers:
    """The tool servers of all engine chats."""

    def __init__(
        self, state_dir: str, *, build: Builder | None = None, client: Callable[[], T3Client] | None = None
    ) -> None:
        """Read the stored tokens.

        Args:
            state_dir: The folder of the token file.
            build: Makes a chat's tools.
            client: Returns the client of the engine that runs now.
        """
        self._file = Path(state_dir) / STATE_FILE
        self._build: Builder = build or build_tools
        self._client = client or (lambda: get_engine().client())
        self._chats: dict[str, _Chat] = {}
        self._last_end = 0
        self._start = asyncio.Lock()
        self._server: _LoopbackServer | None = None
        self._serving: asyncio.Task[None] | None = None
        self._relaying = asyncio.Event()
        self._allow: Allow | None = None
        self._allowed: set[str] = set()
        self._allowing = asyncio.Lock()
        # The engine in WSL started with new tokens and did not tell its port yet.
        self._starting = False
        self._port = 0
        self._owners: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(FileNotFoundError):
            try:
                stored = json.loads(self._file.read_text(encoding="utf-8"))
                self._port, self._owners = int(stored["port"]), dict(stored["chats"])
                for chat_id, owner in self._owners.items():
                    if "screens" in owner:
                        screen, *waiting = (_Screen(**row) for row in owner["screens"])
                        self._chats[chat_id] = _Chat(screen=screen, waiting=waiting)
            except (ValueError, KeyError, TypeError):
                self._port, self._owners = 0, {}
                self._chats.clear()
                # The chats get new tokens before their next message.
                logger.warning("The token file of the engine chats is damaged.")

    def _save(self) -> None:
        """Store the port and the tokens where only this user can read them."""
        self._file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._file.with_suffix(f".{secrets.token_hex(4)}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({"port": self._port, "chats": self._owners}, file)
        temporary.replace(self._file)

    async def resume(self) -> None:
        """Listen again after a restart of the app, because the engine can continue a turn by itself."""
        if not self._owners:
            return
        if wsl_engine.is_on():
            # The engine, which has the address, starts after this.
            self._start_relay()
        else:
            await self._listen()

    def _start_relay(self) -> None:
        """Let the engine in the Linux system listen for its CLIs, each time that it starts."""
        if self._serving is None or self._serving.done():
            self._serving = asyncio.ensure_future(self._relay())

    async def _relay(self) -> None:
        """Keep the address in the Linux system open until :meth:`stop`."""

        async def listening(port: int, allow: Allow) -> None:
            """Note the port that the engine took, and let the chats through.

            Args:
                port: The port.
                allow: Tells the engine the valid tokens.
            """
            if self._starting and self._port != port:
                # The program that has the old port knows only old tokens, and T3 already has this address.
                self._port = port
                self._save()
            elif self._port != port:
                await self._move(port)
                for chat_id, owner in list(self._owners.items()):
                    # A chat can go away while the engine takes the address of another one.
                    if chat_id not in self._owners:
                        continue
                    await self._client().call("mcp", "register", chat_id, self._address(chat_id))
                    owner["url"] = self._url(chat_id)
                self._save()
            self._starting = False
            self._allow, self._allowed = allow, set()
            await self._let_through()
            self._relaying.set()

        while True:
            try:
                await relay(self._client(), self.asgi, self._port, listening)
            except T3EngineError as error:
                logger.info("The engine in WSL does not relay the tools now: %s", type(error).__name__)
            finally:
                self._relaying.clear()
            await asyncio.sleep(_RELAY_WAIT_SECONDS)

    async def _let_through(self) -> None:
        """Tell the engine in WSL the tokens of the chats, when it does not know all of them."""
        # Each list replaces the one before it in the engine, so the newest list must arrive last.
        async with self._allowing:
            tokens = {owner["token"] for owner in self._owners.values()}
            if self._allow is not None and not tokens <= self._allowed:
                await self._allow(tokens)
                self._allowed = tokens

    async def _move(self, port: int) -> None:
        """Take another port, because another program has the old one. That program can know the tokens of now.

        Args:
            port: The new port.
        """
        self._port = port
        await self._renew_tokens()

    async def _renew_tokens(self) -> None:
        """Give each chat a new token, and end the tool lists, which hold the old ones."""
        for owner in self._owners.values():
            owner["token"] = secrets.token_urlsafe(32)
            owner.pop("url", None)
        self._save()
        await asyncio.gather(*(self._close(state) for state in self._chats.values()))

    async def starting(self) -> dict[str, Any]:
        """Return what the engine needs before T3 starts, because T3 then continues a cut turn by itself.

        In WSL the port is known only when the engine has it, and another program can have the old one. So each start
        gets new tokens there. The engine keeps a request that comes before the relay is open.

        Returns:
            The keys for the engine's first line. Empty when T3 already has the addresses of now.
        """
        if not wsl_engine.is_on():
            moved = [chat_id for chat_id, owner in self._owners.items() if owner.get("url") != self._url(chat_id)]
            return {"toolServers": {chat_id: self._address(chat_id) for chat_id in moved}} if moved else {}
        if not self._owners:
            return {}
        self._starting = True
        await self._renew_tokens()
        root = f"http://127.0.0.1:{self._port}"
        chats = {
            chat_id: {"path": self._url(chat_id).removeprefix(root), "token": owner["token"]}
            for chat_id, owner in self._owners.items()
        }
        return {"toolRelay": {"port": self._port, "chats": chats}}

    async def _listen(self) -> None:
        """Start the listener at the port of the last time, or at a new one when another program has it.

        Raises:
            T3DisconnectedError: The engine in WSL does not open its address.
        """
        if wsl_engine.is_on():
            self._start_relay()
            try:
                await asyncio.wait_for(self._relaying.wait(), _RELAY_SECONDS)
            except TimeoutError as error:
                raise T3DisconnectedError("disconnected", "The chat engine starts. Try again in a moment.") from error
            return
        async with self._start:
            if self._serving is not None and not self._serving.done():
                return
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", self._port))
            except OSError:
                sock.bind(("127.0.0.1", 0))
            if self._port != sock.getsockname()[1]:
                await self._move(sock.getsockname()[1])
            config = uvicorn.Config(
                self.asgi, interface="asgi3", lifespan="off", log_config=None, access_log=False, log_level="warning"
            )
            self._server = _LoopbackServer(config)
            self._serving = asyncio.ensure_future(self._server.serve(sockets=[sock]))
            # uvicorn has no event for its start, only this flag.
            while not self._server.started and not self._serving.done():  # noqa: ASYNC110
                await asyncio.sleep(0.01)

    async def stop(self) -> None:
        """Close every chat's tools and the listener. The tokens stay valid for the next start."""
        for state in self._chats.values():
            for reader in state.readers:
                reader.put_nowait(None)
        await asyncio.gather(*(self._close(state) for state in self._chats.values()))
        if self._server is not None and self._serving is not None:
            self._server.should_exit = self._server.force_exit = True
            await self._serving
        elif self._serving is not None:
            self._serving.cancel()
            await asyncio.gather(self._serving, return_exceptions=True)
        self._server = self._serving = None

    def knows(self, chat_id: str) -> bool:
        """Tell whether a chat got tools, so whether it is a chat of the engine, also while the engine is off.

        Args:
            chat_id: The chat.

        Returns:
            The answer.
        """
        return chat_id in self._owners

    async def server_for(self, chat_id: str, username: str) -> dict[str, str]:
        """Return the address and the token of a chat, and make them the first time.

        Args:
            chat_id: The chat.
            username: The chat's owner.

        Returns:
            The engine's ``ChatToolServer``.
        """
        await self._listen()
        if chat_id not in self._owners:
            self._owners[chat_id] = {"token": secrets.token_urlsafe(32), "username": username}
            self._keep_screens(chat_id)
            self._save()
        if wsl_engine.is_on():
            await self._let_through()
        return self._address(chat_id)

    def _address(self, chat_id: str) -> dict[str, str]:
        """Return the address and the token of a chat that has them.

        Args:
            chat_id: The chat.

        Returns:
            The engine's ``ChatToolServer``.
        """
        return {"url": self._url(chat_id), "token": self._owners[chat_id]["token"]}

    def _url(self, chat_id: str) -> str:
        """Return the address of a chat's tools.

        Claude and Codex read the list again when the address changes, so a wizard screen has its own.

        Args:
            chat_id: The chat.

        Returns:
            The address.
        """
        state = self._chats.get(chat_id)
        key = screen_key(WizardState(**state.screen.state)) if state is not None else ""
        return f"http://127.0.0.1:{self._port}/chats/{chat_id}/mcp{f'?screen={key}' if key else ''}"

    def set_screen(
        self, chat_id: str, message_id: str, state: Mapping[str, Any], locale: str | None, *, working: bool
    ) -> Callable[[], None]:
        """Note the wizard fields that a message came with.

        Args:
            chat_id: The chat.
            message_id: The message.
            state: The wizard fields.
            locale: The language of the user's screen.
            working: Whether a turn runs now, so that the message can wait behind it.

        Returns:
            What takes the fields back when the engine does not take the message.
        """
        chat = self._chats.setdefault(chat_id, _Chat())
        screen, before = _Screen(message_id, state, locale), (chat.screen, chat.waiting)
        if working:
            chat.waiting.append(screen)
        else:
            chat.screen, chat.waiting = screen, []
        if self._keep_screens(chat_id):
            self._save()

        def undo() -> None:
            """Take the fields back, if they are still those of this message."""
            if working:
                chat.waiting = [each for each in chat.waiting if each is not screen]
            elif chat.screen is screen:
                chat.screen, chat.waiting = before
            if self._keep_screens(chat_id):
                self._save()

        return undo

    def _keep_screens(self, chat_id: str) -> bool:
        """Put a chat's wizard fields beside its token, because the engine can continue a turn after a restart.

        Args:
            chat_id: The chat.

        Returns:
            True when the token file must be stored.
        """
        owner, chat = self._owners.get(chat_id), self._chats.get(chat_id)
        if owner is None or chat is None:
            return False
        before = owner.pop("screens", None)
        screens = [chat.screen, *chat.waiting]
        if any("wizard_screen" in screen.state for screen in screens):
            owner["screens"] = [{**vars(screen), "state": _without_keys(screen.state)} for screen in screens]
        return owner.get("screens") != before

    async def _next_screen(self, chat_id: str, state: _Chat) -> bool:
        """Take the screen of the message that started the turn of now, when the message had to wait.

        Args:
            chat_id: The chat.
            state: The chat's state.

        Returns:
            True when the tools need another build.
        """
        if not state.waiting or (state.session is not None and not state.session.idle()):
            return False
        snapshot = await self._client().call("threads", "get", chat_id)
        active = snapshot.get("activeTurnId")
        started = {row["id"] for row in snapshot["messages"] if active is not None and row.get("turnId") == active}
        places = [place for place, screen in enumerate(state.waiting) if screen.message_id in started]
        if not places:
            return False
        before = state.screen
        state.screen = state.waiting[places[-1]]
        del state.waiting[: places[-1] + 1]
        if self._keep_screens(chat_id):
            self._save()
        return (before.state, before.locale) != (state.screen.state, state.screen.locale)

    async def before_turn(
        self, client: T3Client, chat: Mapping[str, Any], *, away: str | None = None, username: str | None = None
    ) -> None:
        """Make an existing chat's tools ready for a message.

        Args:
            client: The engine's client.
            chat: The engine's summary of the chat.
            away: The message's id when nobody can answer a card in its turn.
            username: The chat's owner, so that a chat whose token was lost gets a new one. ``None`` when the
                chat's CLI takes no tool server.
        """
        chat_id = str(chat["id"])
        if chat.get("status") in WORKING:
            # A running turn keeps its tools.
            return
        owner = self._owners.get(chat_id)
        # A chat that an agent started can hold the token of its parent, so it gets none of its own.
        if owner is None and (username is None or chat_id.startswith("thread:")):
            return
        server = await self.server_for(chat_id, owner["username"] if owner else str(username))
        owner = self._owners[chat_id]
        if owner.get("url") != server["url"]:
            await client.call("mcp", "register", chat_id, server)
            owner["url"] = server["url"]
            self._save()
        await self.renew(chat_id, away=away)

    def created(self, chat_id: str) -> None:
        """Note that the engine made the chat with its present address.

        Args:
            chat_id: The chat.
        """
        self._owners[chat_id]["url"] = self._url(chat_id)
        self._save()

    async def renew(self, chat_id: str, *, away: str | None) -> None:
        """Drop the tool list, so the next request builds it with the settings of now.

        Args:
            chat_id: The chat.
            away: The message's id when nobody can answer a card in its turn.
        """
        owner = self._owners[chat_id]
        if owner.get("away") != away:
            # In the file, because the engine can continue the turn after a restart of the app.
            owner.pop("away", None)
            if away is not None:
                owner["away"] = away
            self._save()
        await self._close(self._chats.setdefault(chat_id, _Chat()))

    async def _away(self, chat_id: str) -> bool:
        """Tell whether nobody can answer a card of the turn that works now.

        Args:
            chat_id: The chat.

        Returns:
            False also for a message of the user that waited behind the unattended turn.

        Raises:
            T3EngineError: The engine does not answer.
        """
        message_id = self._owners[chat_id].get("away")
        if message_id is None:
            return False
        snapshot = await self._client().call("threads", "get", chat_id)
        turn_id = next((row.get("turnId") for row in snapshot["messages"] if row["id"] == message_id), None)
        return turn_id is None or turn_id == snapshot.get("activeTurnId")

    async def _close(self, state: _Chat) -> None:
        """Close the present tool list of a chat.

        Args:
            state: The chat's state.
        """
        async with state.lock:
            session, state.session = state.session, None
            if session is not None:
                await session.close()

    async def forget(self, chat_id: str) -> None:
        """End a deleted chat's token.

        Args:
            chat_id: The chat.
        """
        if self._owners.pop(chat_id, None) is not None:
            self._save()
        state = self._chats.pop(chat_id, None)
        if state is not None:
            for reader in state.readers:
                reader.put_nowait(None)
            await self._close(state)

    async def _summary(self, chat_id: str) -> tuple[Mapping[str, Any] | None, list[dict[str, Any]]]:
        """Read a chat in the engine.

        Args:
            chat_id: The chat.

        Returns:
            Its summary, or ``None`` for a deleted chat, and all chats.

        Raises:
            T3EngineError: The engine does not answer.
        """
        chats = await self._client().call("threads", "list")
        return next((chat for chat in chats if chat["id"] == chat_id), None), chats

    async def _refusal(self, chat_id: str, tools: Mapping[str, dspy.Tool]) -> str | None:
        """Check a call, and give the gates the chat's present mode.

        Args:
            chat_id: The chat.
            tools: The chat's tools.

        Returns:
            Why the call must not run, or ``None``.
        """
        try:
            chat, chats = await self._summary(chat_id)
            stray = _unattributed(chats, self._owners) and _started_chats(
                await self._client().call("threads", "get", chat_id)
            )
            if chat is None or chat_id not in self._owners:
                return "This chat does not exist."
            away = await self._away(chat_id)
        except T3EngineError:
            return _UNCHECKED
        if stray or lent(chat_id, chats, self._owners):
            return _LENT
        mode = chat_mode(chat)
        for tool in tools.values():
            # The user can change the mode while the turn runs.
            if isinstance(tool.func, _ApprovalGatedTool):
                tool.func._trust_mode = mode.value
                tool.func._authoring_flag.away = away
        if len(chat_id) > MAX_CHAT_ID:
            return None
        if chat.get("sideChat") and not self._chats.setdefault(chat_id, _Chat()).linked:
            await asyncio.to_thread(_link_side_chat, self._owners[chat_id]["username"], chat)
            self._chats[chat_id].linked = True
        return None

    async def _tools(self, chat_id: str, chat: Mapping[str, Any]) -> _ChatServer:
        """Return the chat's tools, and build them when there are none.

        Args:
            chat_id: The chat.
            chat: The engine's summary of the chat.

        Returns:
            The server.
        """
        state = self._chats.setdefault(chat_id, _Chat())
        owner = self._owners[chat_id]
        engine_mode = str(chat.get("permissionMode") or "")
        async with state.lock:
            changed = await self._next_screen(chat_id, state)
            if state.session is not None and (changed or state.session.outdated(engine_mode)):
                session, state.session = state.session, None
                await session.close()
            if state.session is None:
                choice = chat.get("model") or {}
                engine_id = str(choice.get("account") or "")
                try:
                    accounts = await sync(self._client())
                except AccountError:
                    accounts = []
                account = next((entry for entry in accounts if entry.engine_id == engine_id), None)
                # An error here stops the build: the chat must not get a server that the user turned off for it.
                scope = await self._client().call(
                    "mcpScope", "get", {"chatId": chat_id, "folder": str(chat.get("folder") or "")}
                )
                state.session = _Session(
                    ChatTools(
                        chat_id=chat_id,
                        username=owner["username"],
                        provider_id=account.provider_id if account else "",
                        account_id=account.account_id if account else None,
                        model=str(choice.get("model") or ""),
                        folder=str(chat.get("worktreePath") or chat.get("folder") or ""),
                        mode=chat_mode(chat),
                        away=await self._away(chat_id),
                        allowed=state.allowed,
                        emit=partial(self._emit, state),
                        engine_mode=engine_mode,
                        mcp_switches={**scope["folder"], **scope["chat"]},
                        wizard_state=state.screen.state,
                        locale=state.screen.locale,
                    ),
                    owner["token"],
                    self._build,
                    partial(self._refusal, chat_id),
                )
            try:
                return await state.session.server()
            except Exception:
                state.session = None
                raise

    async def decides(self, chat_id: str, name: str, arguments: Mapping[str, Any]) -> bool:
        """Tell whether Skynet's own gate decides about a call that the engine asks the user about.

        The engine may then let the call go on, because the user answers Skynet's card.

        Args:
            chat_id: The chat.
            name: The tool as the CLI names it: ``mcp__<server>__<tool>`` or ``<server>.<tool>``.
            arguments: The call's arguments.

        Returns:
            True only for a tool of this chat's own server whose gate asks about this call. The user can name a
            server ``skynet-x``, so the whole name must match.
        """
        server = server_name(chat_id)
        prefix = next((start for start in (f"mcp__{server}__", f"{server}.") if name.startswith(start)), None)
        if prefix is None or chat_id not in self._owners:
            return False
        chat, _chats = await self._summary(chat_id)
        if chat is None:
            return False
        await self._tools(chat_id, chat)
        session = self._chats[chat_id].session
        name = name.removeprefix(prefix)
        if name == CALL_TOOL:
            name, arguments = proxied_call(dict(arguments))
        tool = session.tools.get(name) if session else None
        if session is None or tool is None or not isinstance(tool.func, _ApprovalGatedTool):
            return False
        # This also gives the gate the chat's present mode.
        return await self._refusal(chat_id, session.tools) is None and await tool.func.decides(arguments)

    async def asgi(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one request of a CLI.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http":
            return
        path = _PATH.fullmatch(scope["path"])
        owner = self._owners.get(path.group(1)) if path else None
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        # Compare also for an unknown chat, so the time does not tell which chats exist.
        expected = f"Bearer {owner['token'] if owner else secrets.token_urlsafe(32)}".encode()
        if not secrets.compare_digest(header, expected) or path is None:
            await _answer(send, 401)
            return
        chat_id = path.group(1)
        try:
            chat, _chats = await self._summary(chat_id)
            if chat is None:
                # The engine's list can miss a new chat for a moment, so the token stays.
                await _answer(send, 503)
                return
            server = await self._tools(chat_id, chat)
        except Exception as error:
            logger.warning("The tools of an engine chat are not available: %r", error)
            await _answer(send, 503)
            return
        await server.asgi(scope, receive, send)

    def _emit(self, state: _Chat, event: dict[str, Any]) -> None:
        """Give one event of a tool to the readers of the chat.

        Args:
            state: The chat's state.
            event: The event, ``{"event", "data"}``.
        """
        name, data = event["event"], event["data"]
        if name in ("tool_start", "tool_end") and (native := _NATIVE_CALL.get()):
            # The engine's row of the call has the same id, so a client can match two calls of one tool.
            event = {**event, "data": {**data, "native_id": native}}
        if name in _OPENS:
            state.open_cards[str(data[_OPENS[name]])] = event
        elif name in _CLOSES:
            state.open_cards.pop(str(data.get(_CLOSES[name])), None)
        if name == "tool_end":
            # A wall clock time in microseconds: a client can compare it with the time its page loaded.
            self._last_end = max(self._last_end + 1, time.time_ns() // 1000)
            event = {**event, "at": self._last_end}
            state.ended.append(event)
        for reader in state.readers:
            reader.put_nowait(event)

    def open_cards(self, chat_id: str) -> list[str]:
        """Return the ids of the cards and questions of a chat that wait for an answer.

        Args:
            chat_id: The chat.

        Returns:
            The ids.
        """
        state = self._chats.get(chat_id)
        return list(state.open_cards) if state else []

    @contextlib.asynccontextmanager
    async def events(self, chat_id: str, *, after: int | None = None) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        """Follow the cards and the calls of a chat's Skynet tools.

        Args:
            chat_id: The chat.
            after: Give also the calls that ended after this time, from the ``at`` of an earlier event.

        Yields:
            The events: first each card that waits for an answer, then each new event. It ends with the chat.
        """
        state = self._chats.setdefault(chat_id, _Chat())
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for card in state.open_cards.values():
            queue.put_nowait(card)
        for event in state.ended if after is not None else ():
            if event["at"] > after:
                queue.put_nowait(event)
        state.readers.add(queue)

        async def read() -> AsyncIterator[dict[str, Any]]:
            """Read the queue.

            Yields:
                Each event.
            """
            while (event := await queue.get()) is not None:
                yield event

        try:
            yield read()
        finally:
            state.readers.discard(queue)


async def _answer(send: Send, status: int) -> None:
    """Send an answer with no body.

    Args:
        send: The ASGI send channel.
        status: The HTTP status.
    """
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def build_tools(chat: ChatTools, stack: AsyncExitStack) -> list[dspy.Tool]:
    """Build Skynet's tools for a local chat, each behind the approval gate.

    The CLI has its own shell, file, todo and subagent tools, so those are not here.

    Args:
        chat: What the tools are built from.
        stack: Closes the connections.

    Returns:
        The tools.
    """
    engine, username, chat_id = _Backend.engine, chat.username, chat.chat_id
    if engine is None or _Backend.authorization is None:
        raise RuntimeError("configure() did not run")
    state = await asyncio.to_thread(turn_state, engine, chat_id, chat.folder, chat.wizard_state)
    # Windows must not read a Linux path: it would mean a folder on the drive of this process.
    folder = Path(chat.folder) if chat.folder and not wsl_engine.is_on() else None
    secret_store = SavedSecretStore(engine)
    flag = _TurnAuthoringFlag()
    flag.away = chat.away
    flag.chat_allowed = chat.allowed
    flag.secret_current_hosts = partial(secret_current_hosts, secret_store, username)
    flag.secret_save_hosts = partial(secret_save_hosts, secret_store, username)
    loop = asyncio.get_running_loop()

    def emit(event: dict[str, Any]) -> None:
        """Send one event from a tool's thread.

        Args:
            event: The event.
        """
        loop.call_soon_threadsafe(chat.emit, event)

    wrap = partial(
        _wrap_tool_with_approval,
        trust_mode=chat.mode.value,
        registry=get_approval_registry(),
        emit=emit,
        outer_loop=loop,
        wizard_state=state,
        authoring_flag=flag,
        approval_owner=username,
        staged_dataset_id=state.get("staged_dataset_id") or None,
    )
    session = await stack.enter_async_context(
        _mcp_session(settings.generalist_agent_mcp_url, auth_header=_Backend.authorization(username))
    )
    allowed = screen_tools(tools_for(state), state)

    def scoped(spec: Any) -> dspy.Tool:
        """Make one platform tool for this chat.

        Args:
            spec: The tool of the platform's server.

        Returns:
            The tool, without its gate.
        """
        tool = scope_wizard_tool(tool_from_mcp(session, spec), state)
        if chat.locale:
            tool = note_sample_language(tool, _reply_language(chat.locale))
        return scope_artifact_tool(tool, chat_id, None)

    tools = [wrap(scoped(spec)) for spec in (await session.list_tools()).tools if spec.name in allowed]
    own = [
        *build_docs_tools(),
        # For the account's secrets only. T3's own request_secret asks for a secret of the chat.
        secret_request_tool(),
        *secret_manage_tools(secret_store, username),
        *([delete_artifacts_tool(ArtifactStore(engine), username)] if "delete_artifact" in allowed else []),
        *other_chat_tools(engine, username, chat_id),
        add_mcp_server_tool(),
        send_feedback_tool(FeedbackTarget(engine, username, chat_id, None), agent="generalist"),
        *screen_own_tools(engine, username, chat_id, state, flag),
        *await _github_repo_tools(stack, dict(state), allowed, partial(repository_token, engine, username, state)),
    ]
    if chat.provider_id == CLAUDE:
        # Only Claude shortens the text that it writes before a tool call.
        own.append(send_to_user_tool())
    tools += [wrap(tool) for tool in own]
    try:
        env = (
            await asyncio.to_thread(account_env, chat.provider_id, chat.account_id, local_workspace(chat_id))
            if chat.provider_id
            else {}
        )
    except AccountError:
        # The CLI itself tells the user.
        env = {}
    connectors = await account_connector_tools(
        engine,
        username,
        chat_id,
        plugins=False,
        cli=(chat.provider_id, env) if chat.provider_id else None,
        project=folder,
        engine_mode=chat.engine_mode,
        switches=chat.mcp_switches,
    )
    stack.callback(connectors.close)
    tools += [
        wrap(tool, needs_approval=connectors.needs_approval, external=tool.name not in DATASET_IMPORT_TOOLS)
        for tool in connectors.tools
        # A wizard screen sets its dataset with its own tools.
        if "wizard_screen" not in state or tool.name not in DATASET_IMPORT_TOOLS
    ]
    tools += [wrap(tool, needs_approval=_never_ask) for tool in await _skill_tools(chat, folder, env)]
    if await asyncio.to_thread(computer_available, settings.local_state_dir):
        computer = computer_tools(settings.local_state_dir, chat_id)
        tools += [wrap(tool, needs_approval=computer_needs_approval) for tool in computer]
    return tools


async def _skill_tools(chat: ChatTools, folder: Path | None, env: Mapping[str, str]) -> list[dspy.Tool]:
    """Build the skill tool for the skills that the CLI does not find itself.

    Args:
        chat: What the tools are built from.
        folder: The chat's folder.
        env: The variables of the CLI's account.

    Returns:
        One tool, or none.
    """
    provider = registry.PROVIDERS.get(chat.provider_id)
    # The skills here are on the Windows disk. The engine in WSL finds those of its own system.
    if wsl_engine.is_on():
        return []
    if provider is None or "own_skills" in provider.capabilities:
        return []
    # A folder that the user did not pick must not load its skills into the chat.
    if folder is not None and not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
        folder = None
    found = await asyncio.to_thread(discover_skills, str(folder) if folder else None, environ=os.environ)
    names = await asyncio.to_thread(own_skill_names, chat.provider_id, folder, environ={**os.environ, **env})
    skills = listed_skills(await switched_on(skill for skill in found if skill.name not in names))
    return [skill_tool(skills, chat.chat_id)] if skills else []


class _Shared:
    """The servers of this process."""

    servers: ChatToolServers | None = None


def get_chat_tools() -> ChatToolServers:
    """Return the tool servers of this process.

    Returns:
        The servers.
    """
    if _Shared.servers is None:
        _Shared.servers = ChatToolServers(settings.local_state_dir)
    return _Shared.servers


async def start_engine() -> None:
    """Start the engine after the tools, because T3 continues a cut turn as soon as it starts."""
    if settings.local_state_dir:
        servers = get_chat_tools()
        await servers.resume()
        get_engine().tool_servers = servers.starting
    await get_engine().start()


async def tool_server_for(chat_id: str, username: str) -> dict[str, str] | None:
    """Return the tool server of a chat, for ``threads.create`` and ``threads.fork``.

    Args:
        chat_id: The chat.
        username: The chat's owner.

    Returns:
        ``{"url", "token"}``, or ``None`` when this backend has no state folder.
    """
    if not settings.local_state_dir:
        return None
    servers = get_chat_tools()
    server = await servers.server_for(chat_id, username)
    servers.created(chat_id)
    return server
