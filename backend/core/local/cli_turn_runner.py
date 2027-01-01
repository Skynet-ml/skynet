"""Run one unattended turn of the user's own CLI for an optimization run, inside a ``sandbox-exec`` profile.

The chat's own providers (``core.local.chat_providers``) run the turn. A chat turn and this turn differ: no user
is present, the CLI starts through the launcher of :mod:`core.local.cli_sandbox`, and nothing stays after the turn.

Callers are plain threads of the worker and the engine process, and some of them already run an event loop. So each
turn gets its own thread with its own loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import CodeType
from typing import Any

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from ..config import settings
from ..models.blackbox import CliSetup
from ..sandbox import sync_bridge
from ..service_gateway.agents.command_groups import process_alive
from . import cli_accounts, cli_reaper, cli_run_options, cli_sandbox, cli_settings, run_clis
from .chat_providers import acp_registry, base, pi, registry
from .chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    ChatMode,
    ChatProvider,
    InteractionMode,
    McpEndpoint,
    ProviderFactory,
    ReasoningDelta,
    SessionConfig,
    TextDelta,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
)
from .chat_providers.claude import project_folder_name
from .claude_chrome import mac_signed_in
from .claude_code import find_cli
from .cli_login_folders import claude_login_token
from .cli_probe import cli_env, cli_folder_env
from .cli_session import chat_sign_in

logger = logging.getLogger(__name__)

_MCP_NAME = "skynet"
_NO_USER = "No user is present. Decide yourself."
_POLL_SECONDS = 0.2
# How long the CLI gets to end by itself after a good turn, when it still writes its files.
_CLOSE_SECONDS = 15.0
# How long each step may take when a turn ends early. The worker kills a job three seconds after its stop, so the CLI
# must be dead after the first two steps.
_HURRY_SECONDS = 0.4
_SWEEP_SECONDS = 1.0
# How long a turn may go on after its CLI died. A child of the CLI can keep the CLI's output open for hours.
_DEAD_SECONDS = 5.0
# ``_CS_DARWIN_USER_TEMP_DIR`` and ``_CS_DARWIN_USER_CACHE_DIR``; Python has no names for them.
_USER_DIRS = (65537, 65538)
# These and the ``acp:`` agents take the word ``default`` for the CLI's own default model; the others an empty id.
_DEFAULT_WORD = frozenset({"pi", "muse", "fx", "antigravity"})
# These cannot start a turn with no model id, so Skynet asks the CLI which model is its default.
_NEEDS_MODEL = frozenset({"codex-cli", "opencode"})
_DEFAULT_SECONDS = 30.0
# The default of each CLI and account, so that all turns of a run use one model.
_defaults: dict[tuple[str, str], str] = {}
# The agent protocol's own words. Copilot gives them too when it has no sign-in of its own: outside a run it can borrow
# the one of GitHub's ``gh``, whose settings the profile keeps closed.
_SIGNED_OUT = "Authentication required"
# Only a CLI that runs gives these.
_CLI_WORKS = (TextDelta, ReasoningDelta, ToolStarted, ApprovalRequested, UserInputRequested)
# The registry index has one ``asyncio.Lock`` for the process, and that lock cannot wait in two event loops.
_resolve_lock = threading.Lock()


@dataclass(frozen=True)
class CliTurnReply:
    """What one CLI turn gives back."""

    text: str = ""
    # ``prompt_tokens`` and ``completion_tokens`` of the turn, or ``None`` when the CLI does not say.
    usage: Mapping[str, Any] | None = None
    model: str | None = None
    # Why the turn has no usable end, in words for the user; ``None`` after a good turn.
    error: str | None = None
    timed_out: bool = False
    cancelled: bool = False


class _TurnError(Exception):
    """The turn cannot start. The message is for the user."""


class _QuietServer(uvicorn.Server):
    """A uvicorn server that leaves the host process's signal handlers alone."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        """Skip uvicorn's signal capture, which works only in the main thread.

        Yields:
            Nothing.
        """
        yield


@dataclass
class _Outcome:
    """What the events of a turn said so far."""

    text: list[str] = field(default_factory=list)
    # Whether ``text`` holds text that the CLI did not mark as commentary or as the answer.
    loose: bool = False
    calls: list[UsageUpdated] = field(default_factory=list)
    # Whether the CLI started a tool.
    tools: bool = False
    completed: TurnCompleted | None = None
    limited: bool = False
    # The model of the turn, after a missing choice became the CLI's default.
    model: str | None = None

    def add(self, event: object) -> None:
        """Take one event of the provider.

        Args:
            event: The event.
        """
        if isinstance(event, TextDelta):
            if event.phase == "commentary" or event.parent_call_id is not None:
                return
            if event.replaces:
                self.text = ["".join(self.text).removesuffix(event.replaces)]
            self.text.append(event.text)
            self.loose = self.loose or event.phase is None
        elif isinstance(event, ToolStarted):
            self.tools = True
            # Unmarked text before a tool call is commentary, as in the chat.
            if event.parent_call_id is None and self.loose:
                self.text, self.loose = [], False
        elif isinstance(event, UsageUpdated):
            self._add_usage(event)
        elif isinstance(event, UsageLimitReached):
            self.limited = True
        elif isinstance(event, TurnCompleted):
            self.completed = event

    def _add_usage(self, event: UsageUpdated) -> None:
        """Keep the counts of one model call.

        Args:
            event: The counts; some CLIs send them more than once for one call.
        """
        if event.input_tokens is None or event.output_tokens is None:
            return
        if event.turn_total:
            self.calls = [event]
            return
        last = self.calls[-1] if self.calls else None
        if last and (last.input_tokens, last.cached_input_tokens) == (event.input_tokens, event.cached_input_tokens):
            self.calls.pop()
        self.calls.append(event)

    def usage(self) -> dict[str, int] | None:
        """Add up the counts of the turn.

        Returns:
            The counts, or ``None`` when the CLI reported none.
        """
        if not self.calls:
            return None
        prompt = sum(call.input_tokens or 0 for call in self.calls)
        completion = sum(call.output_tokens or 0 for call in self.calls)
        return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


@dataclass(frozen=True)
class _Processes:
    """The processes of one turn: the CLI and everything that it started."""

    launcher_folder: Path
    marker: str

    def pids(self) -> list[int]:
        """Read the process ids that the launcher wrote.

        Returns:
            The ids; none when the launcher never ran.
        """
        try:
            text = (self.launcher_folder / cli_sandbox.PIDS_FILE).read_text(encoding="utf-8")
            return [int(line) for line in text.split()]
        except (OSError, ValueError):
            return []

    def dead(self) -> bool:
        """Tell whether the CLI started and is gone.

        Returns:
            Whether no process that the launcher started is left.
        """
        pids = self.pids()
        return bool(pids) and not any(process_alive(pid) for pid in pids)

    def kill(self) -> bool:
        """Kill what is left of the turn, and let its launcher start no other CLI.

        Returns:
            Whether no process is left.
        """
        # With no profile file ``sandbox-exec`` starts nothing.
        (self.launcher_folder / cli_sandbox.PROFILE_FILE).unlink(missing_ok=True)
        return cli_reaper.sweep(self.marker, _SWEEP_SECONDS)


async def _no_tools() -> list[types.Tool]:
    """List the tools of the turn's MCP server.

    Returns:
        None: the run gives the CLI no tool of Skynet.
    """
    return []


@contextlib.asynccontextmanager
async def _empty_mcp() -> AsyncGenerator[tuple[McpEndpoint, int]]:
    """Serve an MCP server with no tools on one port of the Mac, because each provider needs an endpoint.

    Yields:
        The endpoint and its port.
    """
    server = Server(_MCP_NAME)
    server.list_tools()(_no_tools)
    manager = StreamableHTTPSessionManager(server, stateless=True)
    token = secrets.token_urlsafe(32)
    expected = f"Bearer {token}".encode()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        """Answer one request that holds the turn's token.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http":
            return
        given = dict(scope["headers"]).get(b"authorization", b"")
        if secrets.compare_digest(given, expected):
            await manager.handle_request(scope, receive, send)
        else:
            await Response(status_code=401)(scope, receive, send)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        host = _QuietServer(
            uvicorn.Config(
                app, interface="asgi3", lifespan="off", log_config=None, access_log=False, log_level="warning"
            )
        )
        async with manager.run():
            task = asyncio.ensure_future(host.serve(sockets=[sock]))
            try:
                while not host.started:
                    if task.done():
                        raise _TurnError("The tool server of the turn did not start.")
                    await asyncio.sleep(0.01)
                yield McpEndpoint(_MCP_NAME, f"http://127.0.0.1:{port}/mcp", token), port
            finally:
                host.should_exit = host.force_exit = True
                with contextlib.suppress(Exception):
                    await task


def _reads_launcher(code: CodeType) -> bool:
    """Tell whether a function reads an attribute with the name ``launcher``.

    Args:
        code: The function's code.

    Returns:
        Whether it or a function inside it does.
    """
    return "launcher" in code.co_names or any(
        _reads_launcher(inner) for inner in code.co_consts if isinstance(inner, CodeType)
    )


def _honours_launcher(provider: ChatProvider) -> bool:
    """Tell whether a provider starts the CLI through ``SessionConfig.launcher``.

    A provider that ignores the launcher would start the CLI with no profile, and nothing in the turn shows it before
    the CLI runs. So the provider's code must name the launcher.

    Args:
        provider: The provider.

    Returns:
        Whether the modules of the provider's classes read the launcher.
    """
    modules = {klass.__module__ for klass in type(provider).__mro__} - {base.__name__, "builtins", "typing"}
    for name in modules:
        members = list(vars(sys.modules[name]).values())
        members += [item for klass in members if isinstance(klass, type) for item in vars(klass).values()]
        for member in members:
            code = getattr(member, "__code__", None)
            if getattr(member, "__module__", None) == name and code is not None and _reads_launcher(code):
                return True
    return False


@contextlib.asynccontextmanager
async def _registry_alone() -> AsyncGenerator[None]:
    """Let one turn of this process at a time use the registry of ACP agents.

    Yields:
        Nothing.
    """
    # A blocking wait would hold the loop, and with it the time limit and the stop.
    while not _resolve_lock.acquire(blocking=False):  # noqa: ASYNC110
        await asyncio.sleep(_POLL_SECONDS)
    try:
        yield
    finally:
        _resolve_lock.release()


async def _find_factory(cli: str) -> ProviderFactory:
    """Find the provider of a CLI.

    Args:
        cli: The chat provider id, or ``acp:<agent id>``.

    Returns:
        The provider's factory.

    Raises:
        _TurnError: When this Mac has no such CLI.
    """
    async with _registry_alone():
        known = await registry._known(cli)
    if not known:
        raise _TurnError(f"Skynet does not know the CLI {cli}. Choose another CLI for the run.")
    return registry.PROVIDERS[cli]


async def _program(factory: ProviderFactory, provider: ChatProvider) -> list[str]:
    """Find the program that the launcher starts.

    Args:
        factory: The CLI's factory.
        provider: The CLI's provider.

    Returns:
        The program, after its interpreter if Skynet chooses one.

    Raises:
        _TurnError: When the CLI is not installed.
    """
    if isinstance(provider, acp_registry.RegistryChatProvider):
        own = cli_settings.own_program(factory.provider_id)
        if own is not None:
            return [own]
        assert provider.catalog is not None
        try:
            async with _registry_alone():
                return [(await provider.catalog.resolve(provider.agent_id))[0]]
        except (acp_registry.RegistryError, OSError) as exc:
            raise _TurnError(f"Skynet could not install {factory.label}.") from exc
    binary = find_cli(factory.binary)
    if binary is None:
        raise _TurnError(f"{factory.label} is not installed on this computer.")
    return pi._pi_command(binary) if factory.provider_id == "pi" else [binary]


async def _default_model(factory: ProviderFactory, account_id: str) -> str:
    """Ask a CLI which model is its default, once for each account.

    Args:
        factory: The CLI's factory.
        account_id: The account that the turn uses.

    Returns:
        The model id.

    Raises:
        _TurnError: When the CLI names no default.
        AccountError: ``env_secret`` when the value of a variable cannot be read.
    """
    # The listing and the start after it run on the event loop, which cannot wait for the password manager.
    await asyncio.to_thread(cli_accounts.check_env_secrets, factory.provider_id, retry=True)
    key = (factory.provider_id, account_id)
    if key not in _defaults:
        by_account = getattr(factory, "list_account_models", None)
        listing = by_account(account_id) if by_account else factory.list_models()
        try:
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(_DEFAULT_SECONDS):
                models = await listing
        except TimeoutError:
            models = []
        found = next((model.id for model in models if model.default), None)
        if found is None:
            raise _TurnError(f"{factory.label} did not name its default model. Choose a model in the run's settings.")
        _defaults[key] = found
    return _defaults[key]


def default_model(cli: str) -> str | None:
    """Return the default model of a CLI that cannot start a turn without a model id.

    Args:
        cli: The chat provider id.

    Returns:
        The model id, or ``None`` for a CLI that picks its default by itself.

    Raises:
        ValueError: When the CLI does not name its default, or on Windows; the message is for the user.
    """
    if cli not in _NEEDS_MODEL:
        return None
    try:
        # No turn can run there, so the CLI does not start for its models either.
        cli_sandbox.refuse_on_windows()
        return sync_bridge.run(_default_model, registry.PROVIDERS[cli], _account_id(cli))
    except (_TurnError, cli_accounts.AccountError, cli_sandbox.CliSandboxError) as exc:
        raise ValueError(_failure(cli, exc)) from exc


async def _model_id(factory: ProviderFactory, model: str | None, account_id: str) -> str:
    """Return the model id that the provider takes.

    Args:
        factory: The CLI's factory.
        model: The chosen model, or ``None`` for the CLI's default.
        account_id: The account that the turn uses.

    Returns:
        The id, or the provider's own word for the default.

    Raises:
        _TurnError: When the CLI needs a model and names no default.
    """
    if model:
        return model
    if factory.provider_id in _NEEDS_MODEL:
        return await _default_model(factory, account_id)
    by_word = factory.provider_id in _DEFAULT_WORD or factory.provider_id.startswith("acp:")
    return "default" if by_word else ""


def _account_id(cli: str) -> str:
    """Return the account that a turn of a run uses.

    A turn of OpenCode has a private data folder with the sign-ins of the first account. An added account
    would need a copy of its sign-in there, and Skynet never copies one, so a run always uses the first account.

    Args:
        cli: The chat provider id.

    Returns:
        The account's id.

    Raises:
        AccountError: When the CLI's account cannot be used.
    """
    return cli_accounts.FIRST if cli == "opencode" else cli_accounts.choose(cli).id


def _account_env(factory: ProviderFactory, account_id: str) -> dict[str, str]:
    """Build the environment that signs a CLI in to an account, as a chat turn does.

    Args:
        factory: The CLI's factory.
        account_id: The account.

    Returns:
        The variables.

    Raises:
        AccountError: When the account's folder is gone, or a variable's value cannot be read.
    """
    cli_accounts.check_env_secrets(factory.provider_id, retry=True)
    env = cli_accounts.folder_env(factory.provider_id, account_id)
    # The token outranks a folder's own login, so an added account must never get it.
    if factory.binary == "claude" and account_id == cli_accounts.FIRST and not mac_signed_in():
        token = claude_login_token(settings)
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


def _whole_env(cli: str, env: Mapping[str, str]) -> dict[str, str]:
    """Return the environment that the CLI gets, so that the profile opens the state folder that it really uses.

    Args:
        cli: The chat provider id.
        env: What the turn adds.

    Returns:
        The environment.
    """
    folders = [variable for variable, owner in cli_settings.FOLDER_IDS.items() if owner == cli]
    return {**cli_env(), **cli_settings.user_env(cli), **cli_folder_env(*folders), **env}


def _decision(request: ApprovalRequested, tools: bool) -> ApprovalDecision:
    """Answer an approval request with no user.

    Args:
        request: The request.
        tools: Whether the CLI may use tools.

    Returns:
        Yes for a turn with tools, else no, in a form that the CLI offers.
    """
    wanted = (
        (ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_FOR_SESSION)
        if tools
        else (ApprovalDecision.DECLINE, ApprovalDecision.CANCEL)
    )
    return next((choice for choice in wanted if choice in request.options), wanted[0])


async def _consume(
    provider: ChatProvider,
    config: SessionConfig,
    prompt: str,
    *,
    tools: bool,
    outcome: _Outcome,
    processes: _Processes,
    strict: bool = False,
) -> None:
    """Run the provider's turn and answer what it asks.

    Args:
        provider: The provider.
        config: The session config.
        prompt: The prompt.
        tools: Whether the CLI may use tools.
        outcome: Takes the events.
        processes: The turn's processes.
        strict: Whether the first tool call ends the turn.

    Raises:
        _TurnError: When the CLI did not start through the launcher, or a strict turn called a tool.
    """
    async for event in provider.run_turn(config, prompt):
        ended = isinstance(event, TurnCompleted) and event.stop_reason == "end_turn"
        if (ended or isinstance(event, _CLI_WORKS)) and not processes.pids():
            raise _TurnError("The CLI did not start inside the protected environment, so Skynet stopped it.")
        outcome.add(event)
        if strict and outcome.tools:
            raise _TurnError("The CLI called a tool in a turn that has none, so Skynet stopped it.")
        if isinstance(event, TurnCompleted):
            return
        if isinstance(event, ApprovalRequested):
            await provider.respond(event.request_id, _decision(event, tools))
        elif isinstance(event, UserInputRequested):
            answers = {ask.id: ["decline" if ask.confirm else _NO_USER] for ask in event.questions}
            await provider.respond_input(event.request_id, answers)


def _strictest(cli: str) -> tuple[ChatMode, InteractionMode]:
    """Return the modes in which a CLI asks before it acts, and only plans when it has a plan mode.

    Args:
        cli: The chat provider id.

    Returns:
        The chat mode and the interaction mode.
    """
    # Muse has no plan mode and refuses a plan turn.
    return ChatMode.SUPERVISED, "default" if cli == "muse" else "plan"


async def _until_end(turn: asyncio.Task[None], processes: _Processes) -> None:
    """Wait for the turn, also when its CLI died and a child still holds the CLI's output.

    A cancellation leaves the turn as it is: a stop interrupts the CLI first, and only then ends the task.

    Args:
        turn: The task of :func:`_consume`.
        processes: The turn's processes.

    Raises:
        _TurnError: When the provider does not see the end of its CLI.
    """
    died: float | None = None
    killed = False
    while not (await asyncio.wait({turn}, timeout=_POLL_SECONDS))[0]:
        if not processes.dead():
            died = None
            continue
        died = died or time.monotonic()
        gone = time.monotonic() - died
        if gone >= 2 * _DEAD_SECONDS:
            raise _TurnError("The CLI ended before it finished the turn.")
        if gone >= _DEAD_SECONDS and not killed:
            # This closes the output, so the provider reports the end with the CLI's own error.
            processes.kill()
            killed = True
    turn.result()


async def _within(work: Awaitable[None], seconds: float, what: str) -> None:
    """Give one step of a turn's end a limited time, also when the step ignores its cancellation.

    Args:
        work: The step.
        seconds: The longest time.
        what: The step's name for the log.
    """
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({task}, timeout=seconds)
    finally:
        if not task.done():
            task.cancel()
    if task.done() and not task.cancelled() and (failure := task.exception()) is not None:
        logger.info("The %s of a CLI turn failed: %s", what, type(failure).__name__)


async def _end(provider: ChatProvider, turn: asyncio.Task[None], processes: _Processes, *, hurry: bool) -> bool:
    """Close the CLI and kill what is left of the turn.

    Args:
        provider: The provider.
        turn: The task of :func:`_consume`.
        processes: The turn's processes.
        hurry: Whether the turn ends early: after a stop, its time limit or an error. Then the CLI is killed first.

    Returns:
        Whether no process is left.
    """
    clean = False
    try:
        if hurry:
            await _within(provider.interrupt(), _HURRY_SECONDS, "interrupt")
            await asyncio.wait({turn}, timeout=_HURRY_SECONDS)
            processes.kill()
        turn.cancel()
        await asyncio.wait({turn}, timeout=_HURRY_SECONDS)
        await _within(provider.close(), _HURRY_SECONDS if hurry else _CLOSE_SECONDS, "close")
    finally:
        clean = processes.kill()
    return clean


@contextlib.contextmanager
def _cache_folders(name: str) -> Generator[list[Path]]:
    """Make the turn's own folders for the temporary and cache files that macOS tools keep per user.

    ``git``, ``clang`` and others ignore ``TMPDIR`` for some files and use the folders of ``confstr(3)``, which all
    programs of the user share. ``DIRHELPER_USER_DIR_SUFFIX`` moves them into a folder with that name. macOS makes a
    missing one so that nobody can delete it, so Skynet makes it first. ``xcrun`` ignores the variable: it prints that
    it has no cache and goes on.

    Args:
        name: The folders' name.

    Yields:
        The folders.
    """
    folders = [Path(os.path.realpath(os.confstr(number) or tempfile.gettempdir()), name) for number in _USER_DIRS]
    try:
        for folder in folders:
            folder.mkdir(mode=0o700)
        yield folders
    finally:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)


@contextlib.contextmanager
def _transcript(
    cli: str, env: Mapping[str, str], workdir: Path, session: str | None
) -> Generator[tuple[str | None, list[Path]]]:
    """Name the folder that Claude Code makes for the turn's folder, and delete what the turn leaves in its state.

    Args:
        cli: The chat provider id.
        env: The CLI's environment.
        workdir: The turn's folder.
        session: The id of the turn's session, or ``None`` for another CLI.

    Yields:
        The folder's name under ``projects``, or ``None`` for another CLI, and the folders that end with the turn.
    """
    state = cli_sandbox.state_folder(cli, env) if cli_sandbox.keeps_projects(cli) else None
    if state is None:
        yield None, []
        return
    name = project_folder_name(workdir)
    folder = state / "projects" / name
    # A folder from before this turn can hold the user's own chats.
    leftovers = [] if folder.exists() else [folder]
    if session:
        leftovers.append(state / "session-env" / session)
    try:
        yield name, leftovers
    finally:
        for left in leftovers:
            shutil.rmtree(left, ignore_errors=True)


@dataclass(frozen=True)
class _Request:
    """The arguments of :func:`run_turn`."""

    cli: str
    model: str | None
    prompt: str
    system: str
    effort: str | None
    workdir: Path
    tools: bool
    setup: CliSetup | None
    closed: tuple[Path, ...]
    discard: tuple[Path, ...]
    account: str | None = None
    strict: bool = False


def _guard(marker: str, folders: Sequence[Path], discard: Sequence[Path]) -> cli_reaper.Guard:
    """Start a process that cleans up when this one dies.

    Args:
        marker: The turn's marker.
        folders: The turn's private folders.
        discard: Folders of the turn's caller.

    Returns:
        The guard.

    Raises:
        CliSandboxError: When the guard cannot start.
    """
    try:
        return cli_reaper.Guard(marker, folders, discard)
    except OSError as exc:
        raise cli_sandbox.CliSandboxError("Skynet cannot guard the processes of the CLI.") from exc


async def _run(request: _Request, root: Path, outcome: _Outcome, marker: str) -> str:
    """Start the CLI in its profile, run the turn and clean up.

    Args:
        request: The turn.
        root: The turn's private folder.
        outcome: Takes what the events say.
        marker: The turn's marker.

    Returns:
        The CLI's name for the user.

    Raises:
        _TurnError: When the turn cannot start.
        CliSandboxError: When the profile cannot close the CLI.
        AccountError: When the CLI's account cannot be used.
    """
    cli = request.cli
    factory = await _find_factory(cli)
    provider = factory.create()
    if not _honours_launcher(provider):
        raise _TurnError(f"This version of Skynet cannot run {factory.label} in a protected environment.")
    # The check before the run can be old or missing, and a CLI ignores a switch that it does not have.
    if parts := run_clis.unsupported_parts(cli, request.setup):
        raise _TurnError(f"{factory.label} cannot turn off {' and '.join(parts)} for one run.")
    if limit := run_clis.cloud_login_problem(cli, request.account):
        raise _TurnError(limit)
    # With no sign-in agy opens a login that waits for a user.
    if cli == "antigravity" and not await asyncio.to_thread(chat_sign_in, cli, request.account):
        raise _TurnError("Antigravity is signed out. Sign in to it in Skynet's settings.")
    command = await _program(factory, provider)
    account_id = request.account or await asyncio.to_thread(_account_id, cli)
    model = await _model_id(factory, request.model, account_id)
    if factory.provider_id in _NEEDS_MODEL:
        outcome.model = model
    temp, launcher_folder = root / "temp", root / "launcher"
    temp.mkdir()
    launcher_folder.mkdir()
    try:
        options = cli_run_options.run_options(
            cli,
            setup=request.setup,
            tools=request.tools,
            workdir=request.workdir,
            temp=temp,
            account=request.account,
        )
    except ValueError as exc:
        # The CLI cannot leave out a part of the setup that the user turned off.
        raise _TurnError(f"{exc}.") from exc
    processes = _Processes(launcher_folder, marker)
    # Claude Code runs the files of ``session-env/<session>``, so the turn gets the folder of its own session only.
    session = str(uuid.uuid4()) if cli == "claude-code" else None
    args = (*options.args, *(["--session-id", session] if session else []))
    mode, interaction_mode = _strictest(cli) if request.strict else (ChatMode.FULL_ACCESS, "default")
    if request.strict and cli == "muse":
        # Muse itself leaves its own sandbox out only in full access, and that sandbox cannot start inside this one.
        args = (*args, "--disable-sandbox")
    with _cache_folders(f"{root.name}-mac") as caches:
        env = {
            **await asyncio.to_thread(_account_env, factory, account_id),
            **options.env,
            # Claude Code uses a shared folder in ``/tmp`` without its own variable.
            **dict.fromkeys(("TMPDIR", "TMP", "TEMP", "CLAUDE_CODE_TMPDIR"), str(temp)),
            # The user's own caches stay closed: a later program of the user could run what is in them.
            "XDG_CACHE_HOME": str(temp / "cache"),
            "npm_config_cache": str(temp / "cache/npm"),
            "PIP_CACHE_DIR": str(temp / "cache/pip"),
            "GOCACHE": str(temp / "cache/go"),
            "DIRHELPER_USER_DIR_SUFFIX": caches[0].name,
        }
        whole = _whole_env(cli, env)
        async with _empty_mcp() as (mcp, port):
            with _transcript(cli, whole, request.workdir, session) as (transcript, leftovers):
                profile = cli_sandbox.turn_profile(
                    cli,
                    # The last word is the CLI; one before it is an interpreter.
                    Path(command[-1]),
                    workspace=request.workdir,
                    temp=temp,
                    env=whole,
                    port=port,
                    transcript=transcript,
                    session=session,
                    closed=request.closed,
                    caches=caches,
                    marker=marker,
                    hooks=request.setup is None or request.setup.hooks,
                    sign_in_folder=options.sign_in,
                )
                launcher = cli_sandbox.write_launcher(
                    launcher_folder, command, profile, turn_word=options.turn_word, extra=args
                )
                config = SessionConfig(
                    model=model,
                    cwd=request.workdir,
                    # Any other mode turns on the own sandbox of Codex and Muse, which cannot start inside this one.
                    mode=mode,
                    interaction_mode=interaction_mode,
                    mcp=mcp,
                    system_prompt="\n\n".join(filter(None, (request.system, options.note))),
                    env=env,
                    options=TurnOptions(effort=request.effort),
                    launcher=launcher,
                    tools=request.tools,
                )
                guard = _guard(marker, [root, *caches, *leftovers], request.discard)
                clean = False
                try:
                    turn = asyncio.create_task(
                        _consume(
                            provider,
                            config,
                            request.prompt,
                            tools=request.tools,
                            outcome=outcome,
                            processes=processes,
                            strict=request.strict,
                        )
                    )
                    good = False
                    try:
                        await _until_end(turn, processes)
                        good = True
                    finally:
                        clean = await _end(provider, turn, processes, hurry=not good)
                finally:
                    guard.release(clean=clean)
    return factory.label


def _reply(request: _Request, outcome: _Outcome, label: str) -> CliTurnReply:
    """Turn the events of an ended turn into the reply.

    Args:
        request: The turn.
        outcome: What the events said.
        label: The CLI's name.

    Returns:
        The reply.
    """
    text, usage, done = "".join(outcome.text).strip(), outcome.usage(), outcome.completed
    good = done is not None and done.stop_reason == "end_turn" and not done.error
    # A CLI can call a turn good in which it did nothing, as when a hook of the user blocks the prompt.
    empty = not text and not outcome.tools and not any((usage or {}).values())
    if good and not empty:
        return CliTurnReply(text=text, usage=usage, model=outcome.model or request.model)
    if done is not None and (done.signed_out or _SIGNED_OUT in (done.error or "")):
        detail = "it is signed out. Sign in to it in Skynet's settings."
    elif outcome.limited:
        detail = "your plan's usage limit is reached."
    elif done is None or good:
        detail = "the CLI ended with no answer."
    else:
        detail = done.error or "the turn was interrupted."
    return CliTurnReply(
        text=text,
        usage=usage,
        model=outcome.model or request.model,
        error=f"{label} could not finish the turn: {detail}",
    )


async def _supervise(
    request: _Request, root: Path, marker: str, seconds: float, stops: Sequence[threading.Event]
) -> CliTurnReply:
    """Run the turn, and end it at its time limit or when the run stops.

    Args:
        request: The turn.
        root: The turn's private folder.
        marker: The turn's marker.
        seconds: The longest time.
        stops: Each of these ends the turn when it is set.

    Returns:
        The reply.
    """
    outcome = _Outcome()
    deadline = time.monotonic() + seconds
    task = asyncio.create_task(_run(request, root, outcome, marker))
    timed_out = cancelled = False
    while not task.done():
        cancelled = any(stop.is_set() for stop in stops)
        timed_out = not cancelled and time.monotonic() >= deadline
        if cancelled or timed_out:
            task.cancel()
        await asyncio.wait({task}, timeout=None if cancelled or timed_out else _POLL_SECONDS)
    if not (cancelled or timed_out):
        return _reply(request, outcome, task.result())
    if not task.cancelled() and (failure := task.exception()) is not None:
        logger.warning("The end of a CLI turn failed: %s", type(failure).__name__)
    return CliTurnReply(
        text="".join(outcome.text).strip(),
        usage=outcome.usage(),
        model=outcome.model or request.model,
        error="The run stopped the turn." if cancelled else f"The turn took longer than {seconds:.0f} seconds.",
        timed_out=timed_out,
        cancelled=cancelled,
    )


def _failure(cli: str, exc: Exception) -> str:
    """Say why a turn could not run, with no secret in the text.

    Args:
        cli: The chat provider id.
        exc: The error.

    Returns:
        The reason, for the user.
    """
    # The tool server's task group puts the turn's own error in a group.
    while isinstance(exc, ExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    if isinstance(exc, (_TurnError, cli_sandbox.CliSandboxError)):
        return str(exc)
    if isinstance(exc, cli_accounts.AccountError) and exc.reason == "env_secret":
        return f"{cli} did not start. The value of {exc.name} cannot be read from its password manager."
    if isinstance(exc, cli_accounts.AccountError):
        return f"Skynet cannot use the account of {cli} ({exc.reason}). Check it in Skynet's settings."
    # The message of an unknown error can hold a token, so only its type is kept.
    logger.warning("A CLI turn of %s failed: %s", cli, type(exc).__name__)
    return f"The turn of {cli} failed ({type(exc).__name__})."


def run_turn(
    cli: str,
    model: str | None,
    prompt: str,
    *,
    system: str = "",
    effort: str | None = None,
    workdir: str | Path,
    tools: bool,
    setup: CliSetup | None = None,
    timeout: float,
    cancel: threading.Event | None = None,
    closed: Sequence[Path] = (),
    discard: Sequence[Path] = (),
    account: str | None = None,
    strict: bool = False,
) -> CliTurnReply:
    """Run one turn and leave no process behind.

    Args:
        cli: The chat provider id, or ``acp:<agent id>``.
        model: The CLI's model id, or ``None`` for its default model.
        prompt: The turn's prompt.
        system: More system text.
        effort: The effort level, or ``None`` for the CLI's default.
        workdir: The only folder of the run that the CLI may read and write.
        tools: Whether the CLI may use tools.
        setup: The parts of the user's setup that the turn uses; ``None`` for all of them.
        timeout: The longest time of the turn, in seconds.
        cancel: Ends the turn when it is set.
        closed: More folders that the CLI must not read, such as the original repository.
        discard: Folders of the caller to delete if this process dies during the turn.
        account: The account id of the turn, or ``None`` for the CLI's default account.
        strict: For a CLI that has no switch against tools: use its strictest mode, and end the turn at its first
            tool call. Not for Codex, whose own sandbox such a mode starts.

    Returns:
        The reply. A failure is in ``error``; this function does not raise for it.
    """
    try:
        # Before the guard, the model list or any other process starts.
        cli_sandbox.refuse_on_windows()
    except cli_sandbox.CliSandboxError as exc:
        return CliTurnReply(model=model, error=str(exc))
    # The real path: the profile and Claude Code's folder name both use it.
    folder = Path(workdir).resolve()
    request = _Request(
        cli, model, prompt, system, effort, folder, tools, setup, tuple(closed), tuple(discard), account, strict
    )
    # Set when the calling thread itself is interrupted.
    abandoned = threading.Event()
    stops = [abandoned, *([cancel] if cancel else [])]
    replies: list[CliTurnReply] = []

    def work() -> None:
        """Run the turn in this thread's own event loop."""
        try:
            root = Path(tempfile.mkdtemp(prefix="skynet-run-turn-")).resolve()
            try:
                with cli_reaper.hold(request.discard):
                    for parent in {folder.parent for folder in request.discard}:
                        cli_reaper.clear_old(parent)
                    marker = f"skynet.turn.{secrets.token_hex(16)}"
                    # From the start: the folder gets a copy of sign-ins before the CLI's own guard can start.
                    guard = _guard(marker, [root], request.discard)
                    try:
                        replies.append(asyncio.run(_supervise(request, root, marker, timeout, stops)))
                    finally:
                        # When a process of the CLI stays, the CLI's own guard goes on.
                        guard.release(clean=True)
            finally:
                shutil.rmtree(root, ignore_errors=True)
        except Exception as exc:
            replies.append(CliTurnReply(model=model, error=_failure(cli, exc)))

    thread = threading.Thread(target=work, name="cli-turn")
    thread.start()
    try:
        thread.join()
    except BaseException:
        abandoned.set()
        thread.join()
        raise
    return replies[0] if replies else CliTurnReply(model=model, error=f"The turn of {cli} ended with no answer.")
