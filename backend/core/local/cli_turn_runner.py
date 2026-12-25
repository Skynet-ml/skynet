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
import signal
import socket
import sys
import tempfile
import threading
import time
from collections.abc import AsyncGenerator, Generator, Mapping, Sequence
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
from ..service_gateway.agents.command_groups import _process_table, end_session, started_groups
from . import cli_accounts, cli_run_options, cli_sandbox, cli_settings, run_clis
from .chat_providers import acp_registry, base, pi, registry
from .chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    ChatMode,
    ChatProvider,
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
# How often the turn looks for new process groups. A child whose parent ended is found only if a look saw it before.
_GROUPS_SECONDS = 2.0
# How long the CLI gets to end by itself after an interrupt.
_INTERRUPT_SECONDS = 3.0
_CLOSE_SECONDS = 15.0
# These and the ``acp:`` agents take the word ``default`` for the CLI's own default model; the others an empty id.
_DEFAULT_WORD = frozenset({"pi", "muse", "fx", "antigravity"})
# These cannot start a turn with no model id, so Skynet asks the CLI which model is its default.
_NEEDS_MODEL = frozenset({"codex-cli", "opencode"})
_DEFAULT_SECONDS = 30.0
# The default of each CLI and account, so that all turns of a run use one model.
_defaults: dict[tuple[str, str], str] = {}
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


@dataclass
class _Processes:
    """The processes that the launcher of one turn started."""

    pids_file: Path
    # Each process group, with the last time that it was seen.
    seen: dict[int, float] = field(default_factory=dict)

    def pids(self) -> list[int]:
        """Read the process ids that the launcher wrote.

        Returns:
            The ids; none when the launcher never ran.
        """
        try:
            return [int(line) for line in self.pids_file.read_text(encoding="utf-8").split()]
        except (OSError, ValueError):
            return []

    def look(self) -> None:
        """Remember the process groups of everything that the turn started and that still has its parents."""
        for pid in self.pids():
            groups = started_groups(pid)
            with contextlib.suppress(OSError):
                groups.add(os.getpgid(pid))
            now = time.time()
            self.seen.update(dict.fromkeys(groups - {os.getpgrp()}, now))

    def kill(self) -> None:
        """Kill what is left of the turn, and nothing else."""
        self.look()
        table = _process_table() or []
        started = {pid: at for pid, group, at in table if pid == group}
        # A copy: a look of the watch can still run in its thread.
        for group, seen in list(self.seen.items()):
            # A leader that is younger than the last look took a free id, so the group is not the turn's.
            if table and started.get(group, 0.0) <= seen:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(group, signal.SIGKILL)
        for pid in self.pids():
            # A provider that starts the CLI in no session of its own leaves nothing to find here.
            end_session(pid, leader_reaped=True)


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
        raise _TurnError(f"{factory.label} is not installed on this Mac.")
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
    """
    key = (factory.provider_id, account_id)
    if key not in _defaults:
        by_account = getattr(factory, "list_account_models", None)
        listing = by_account(account_id) if by_account else factory.list_models()
        try:
            models = await asyncio.wait_for(listing, _DEFAULT_SECONDS)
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
        ValueError: When the CLI does not name its default; the message is for the user.
    """
    if cli not in _NEEDS_MODEL:
        return None
    try:
        return sync_bridge.run(_default_model, registry.PROVIDERS[cli], cli_accounts.choose(cli).id)
    except (_TurnError, cli_accounts.AccountError) as exc:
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


def _account_env(factory: ProviderFactory, account_id: str) -> dict[str, str]:
    """Build the environment that signs a CLI in to an account, as a chat turn does.

    Args:
        factory: The CLI's factory.
        account_id: The account.

    Returns:
        The variables.

    Raises:
        AccountError: When the account's folder is gone.
    """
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
) -> None:
    """Run the provider's turn and answer what it asks.

    Args:
        provider: The provider.
        config: The session config.
        prompt: The prompt.
        tools: Whether the CLI may use tools.
        outcome: Takes the events.
        processes: The turn's processes.

    Raises:
        _TurnError: When the CLI did not start through the launcher.
    """
    async for event in provider.run_turn(config, prompt):
        ended = isinstance(event, TurnCompleted) and event.stop_reason == "end_turn"
        if (ended or isinstance(event, _CLI_WORKS)) and not processes.pids():
            raise _TurnError("The CLI did not start inside the protected environment, so Skynet stopped it.")
        outcome.add(event)
        if isinstance(event, TurnCompleted):
            return
        if isinstance(event, ApprovalRequested):
            await provider.respond(event.request_id, _decision(event, tools))
        elif isinstance(event, UserInputRequested):
            answers = {ask.id: ["decline" if ask.confirm else _NO_USER] for ask in event.questions}
            await provider.respond_input(event.request_id, answers)


async def _watch(processes: _Processes) -> None:
    """Look for new process groups of the turn until the task is cancelled.

    Args:
        processes: The turn's processes.
    """
    while True:
        await asyncio.to_thread(processes.look)
        await asyncio.sleep(_GROUPS_SECONDS)


async def _end(provider: ChatProvider, turn: asyncio.Task[None], processes: _Processes) -> None:
    """Interrupt and close the CLI, then kill what is left of the turn.

    Args:
        provider: The provider.
        turn: The task of :func:`_consume`.
        processes: The turn's processes.
    """
    try:
        # Before the CLI ends: a child is found through its parent.
        await asyncio.to_thread(processes.look)
        try:
            await asyncio.wait_for(provider.interrupt(), _INTERRUPT_SECONDS)
            await asyncio.wait({turn}, timeout=_INTERRUPT_SECONDS)
        except Exception as exc:
            logger.info("The interrupt of a CLI turn failed: %s", type(exc).__name__)
        turn.cancel()
        await asyncio.wait({turn}, timeout=_INTERRUPT_SECONDS)
        try:
            await asyncio.wait_for(provider.close(), _CLOSE_SECONDS)
        except Exception as exc:
            logger.warning("The close of a CLI turn failed: %s", type(exc).__name__)
    finally:
        processes.kill()


@contextlib.contextmanager
def _transcript(cli: str, env: Mapping[str, str], workdir: Path) -> Generator[str | None]:
    """Name the folder that Claude Code makes for the turn's folder, and delete it after the turn.

    Args:
        cli: The chat provider id.
        env: The CLI's environment.
        workdir: The turn's folder.

    Yields:
        The folder's name under ``projects``, or ``None`` for another CLI.
    """
    state = cli_sandbox.state_folder(cli, env) if "claude" in cli else None
    if state is None:
        yield None
        return
    name = project_folder_name(workdir)
    folder = state / "projects" / name
    # A folder from before this turn can hold the user's own chats.
    fresh = not folder.exists()
    try:
        yield name
    finally:
        if fresh:
            shutil.rmtree(folder, ignore_errors=True)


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


async def _run(request: _Request, root: Path, outcome: _Outcome) -> str:
    """Start the CLI in its profile, run the turn and clean up.

    Args:
        request: The turn.
        root: The turn's private folder.
        outcome: Takes what the events say.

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
    # With no sign-in agy opens a login that waits for a user.
    if cli == "antigravity" and not await asyncio.to_thread(chat_sign_in, cli):
        raise _TurnError("Antigravity is signed out. Sign in to it in Skynet's settings.")
    command = await _program(factory, provider)
    account = await asyncio.to_thread(cli_accounts.choose, cli)
    model = await _model_id(factory, request.model, account.id)
    if factory.provider_id in _NEEDS_MODEL:
        outcome.model = model
    temp, launcher_folder = root / "temp", root / "launcher"
    temp.mkdir()
    launcher_folder.mkdir()
    try:
        options = cli_run_options.run_options(
            cli, setup=request.setup, tools=request.tools, workdir=request.workdir, temp=temp
        )
    except ValueError as exc:
        # The CLI cannot leave out a part of the setup that the user turned off.
        raise _TurnError(f"{exc}.") from exc
    processes = _Processes(launcher_folder / cli_sandbox.PIDS_FILE)
    with cli_accounts.using(cli, account.id):
        env = {
            **await asyncio.to_thread(_account_env, factory, account.id),
            **options.env,
            # Claude Code uses a shared folder in ``/tmp`` without its own variable.
            **dict.fromkeys(("TMPDIR", "TMP", "TEMP", "CLAUDE_CODE_TMPDIR"), str(temp)),
        }
        whole = _whole_env(cli, env)
        async with _empty_mcp() as (mcp, port):
            with _transcript(cli, whole, request.workdir) as transcript:
                profile = cli_sandbox.turn_profile(
                    cli,
                    # The last word is the CLI; one before it is an interpreter.
                    Path(command[-1]),
                    workspace=request.workdir,
                    temp=temp,
                    env=whole,
                    port=port,
                    transcript=transcript,
                    closed=request.closed,
                )
                launcher = cli_sandbox.write_launcher(
                    launcher_folder, command, profile, turn_word=options.turn_word, extra=options.args
                )
                config = SessionConfig(
                    model=model,
                    cwd=request.workdir,
                    # Any other mode turns on the own sandbox of Codex and Muse, which cannot start inside this one.
                    mode=ChatMode.FULL_ACCESS,
                    mcp=mcp,
                    system_prompt="\n\n".join(filter(None, (request.system, options.note))),
                    env=env,
                    options=TurnOptions(effort=request.effort),
                    launcher=launcher,
                    tools=request.tools,
                )
                turn = asyncio.create_task(
                    _consume(
                        provider,
                        config,
                        request.prompt,
                        tools=request.tools,
                        outcome=outcome,
                        processes=processes,
                    )
                )
                watch = asyncio.create_task(_watch(processes))
                try:
                    # Shielded: a stop interrupts the CLI first, and only then ends the task.
                    await asyncio.shield(turn)
                finally:
                    watch.cancel()
                    await _end(provider, turn, processes)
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
    if done is not None and done.stop_reason == "end_turn" and not done.error:
        return CliTurnReply(text=text, usage=usage, model=outcome.model or request.model)
    if done is not None and done.signed_out:
        detail = "it is signed out. Sign in to it in Skynet's settings."
    elif outcome.limited:
        detail = "your plan's usage limit is reached."
    elif done is None:
        detail = "the CLI ended with no answer."
    else:
        detail = done.error or "the turn was interrupted."
    return CliTurnReply(
        text=text,
        usage=usage,
        model=outcome.model or request.model,
        error=f"{label} could not finish the turn: {detail}",
    )


async def _supervise(request: _Request, root: Path, seconds: float, stops: Sequence[threading.Event]) -> CliTurnReply:
    """Run the turn, and end it at its time limit or when the run stops.

    Args:
        request: The turn.
        root: The turn's private folder.
        seconds: The longest time.
        stops: Each of these ends the turn when it is set.

    Returns:
        The reply.
    """
    outcome = _Outcome()
    deadline = time.monotonic() + seconds
    task = asyncio.create_task(_run(request, root, outcome))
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

    Returns:
        The reply. A failure is in ``error``; this function does not raise for it.
    """
    # The real path: the profile and Claude Code's folder name both use it.
    request = _Request(cli, model, prompt, system, effort, Path(workdir).resolve(), tools, setup, tuple(closed))
    # Set when the calling thread itself is interrupted.
    abandoned = threading.Event()
    stops = [abandoned, *([cancel] if cancel else [])]
    replies: list[CliTurnReply] = []

    def work() -> None:
        """Run the turn in this thread's own event loop."""
        try:
            root = Path(tempfile.mkdtemp(prefix="skynet-run-turn-")).resolve()
            try:
                replies.append(asyncio.run(_supervise(request, root, timeout, stops)))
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
