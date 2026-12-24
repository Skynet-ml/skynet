"""Run a host CLI's own sign-in command in a real shell for the Mac app's Add provider wizard.

The VM sign-in in ``cli_login_folders`` covers Claude Code, Codex and Antigravity. Every
other provider signs in here, on the Mac itself, the way the Codex and Claude desktop apps
run their terminals: the user's login shell (``$SHELL -l``) starts in a pseudo-terminal, the
CLI's login command is typed into it, and the raw output streams to an xterm.js terminal in
the wizard. Keys and size changes come back as they are.

An added account of Claude Code or Codex signs in here too, under the key
``<provider id>@<account id>``: the vendor's own login command runs on the account's folder.

A registry (ACP) agent names its sign-in in ``initialize.authMethods``: a ``terminal``
method (the ACP spec form, or Zed's legacy ``_meta["terminal-auth"]`` form) is a command
that runs here the same way. An agent with only an ``agent`` method signs in through ACP
``authenticate``, which opens the vendor's page itself.

An install uses the same terminal. A built-in CLI's install is the vendor's own command
(``provider_choices.INSTALL_COMMANDS``), typed into the shell the same way. A registry agent
installs through Skynet's registry catalog, and its progress lines go to the same terminal.

Nothing here reads, stores or returns a credential: the CLI keeps its own login.
"""

from __future__ import annotations

import asyncio
import contextlib
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

from core.local import provider_usage
from core.local.chat_providers import kept_clis, provider_choices, registry
from core.local.chat_providers.acp import AcpError
from core.local.chat_providers.acp_registry import RegistryError, RegistryProviderFactory
from core.local.claude_code import find_cli
from core.local.cli_accounts import VENDORS, AccountError, folder_env, login_changed, login_line
from core.local.cli_login_folders import _ANSI, _DEVICE_CODE, _URL, LOGIN_SECONDS
from core.local.terminal import TerminalSession, shell_env

# The cleaned text keeps the URL whole for the open-page button; the terminal wraps it.
_RAW_LIMIT = 64_000
# The shell is ready for the typed command once its start-up output goes quiet.
_SHELL_QUIET_SECONDS = 0.3
_SHELL_READY_SECONDS = 5.0
# Pi has no login subcommand: its TUI takes ``/login`` once it has drawn its prompt.
_PI_PROMPT_SECONDS = 1.5
_ACP_PROBE_SECONDS = 120.0

# Built-in CLIs with a login subcommand; Claude Code, Codex and Antigravity sign in in a VM.
COMMANDS: dict[str, tuple[str, list[str]]] = {
    "muse": ("muse", ["login"]),
    "opencode": ("opencode", ["auth", "login"]),
    "kiro": ("kiro-cli", ["login", "--use-device-flow"]),
    "copilot": ("copilot", ["login", "--device-code"]),
    "fx": ("fx", ["login"]),
    "pi": ("pi", []),
}


class LoginError(Exception):
    """A sign-in that cannot start; ``reason`` is a stable code for the wizard."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: ``unknown_provider``, ``not_installed``, ``no_sign_in``, ``start_failed`` or
                ``install_failed``, or an ``AccountError`` reason.
        """
        super().__init__(reason)
        self.reason = reason


class _Session(TerminalSession):
    """One running or finished sign-in or install, in its own shell."""

    def __init__(self, provider_id: str, kind: Literal["login", "install"] = "login") -> None:
        """Set up the sign-in or install.

        Args:
            provider_id: The provider.
            kind: ``login`` or ``install``.
        """
        super().__init__()
        self.provider_id = provider_id
        self.kind = kind
        self.mode: Literal["terminal", "agent"] = "terminal"
        self.method = ""
        self.error: str | None = None
        self.raw = ""
        self.task: asyncio.Task[None] | None = None
        self.finished = asyncio.Event()

    def feed(self, data: bytes) -> str:
        """Keep the output, and the cleaned text for URL and code search.

        Args:
            data: Bytes the shell wrote.

        Returns:
            The decoded text.
        """
        text = super().feed(data)
        clean = _ANSI.sub("", text).replace("\r", "")
        with self.lock:
            self.raw = (self.raw + clean)[-_RAW_LIMIT:]
        return text

    def state(self) -> dict[str, Any]:
        """Return the wizard's view of the sign-in.

        Returns:
            ``{provider, kind, mode, status, method, url, user_code, exit_code, error}``.
        """
        with self.lock:
            raw = self.raw
        urls = _URL.findall(raw)
        codes = _DEVICE_CODE.findall(raw)
        return {
            "provider": self.provider_id,
            "kind": self.kind,
            "mode": self.mode,
            "status": self.status,
            "method": self.method,
            "url": urls[-1].rstrip(".,)") if urls else None,
            "user_code": codes[-1] if codes else None,
            "exit_code": self.exit_code,
            "error": self.error,
        }


_SESSIONS: dict[str, _Session] = {}


def _spawn(session: _Session, env: dict[str, str]) -> None:
    """Start the sign-in's login shell.

    Args:
        session: The sign-in.
        env: The environment.

    Raises:
        LoginError: ``start_failed`` when the shell cannot start.
    """
    try:
        session.start(env)
    except OSError as exc:
        raise LoginError("start_failed") from exc


async def _type_command(session: _Session, argv: list[str]) -> None:
    """Type the login command into the shell once it is ready, so the shell runs it.

    Args:
        session: The sign-in.
        argv: The command and its arguments.
    """
    await _type_line(session, shlex.join(argv))


async def _type_line(session: _Session, line: str) -> None:
    """Type a shell line once the shell is ready, so the shell runs it.

    The line ends with ``exit``: the shell then ends with the command's exit code, which
    tells the wizard whether the command worked.

    Args:
        session: The sign-in or install.
        line: The shell line.
    """
    deadline = time.monotonic() + _SHELL_READY_SECONDS
    while time.monotonic() < deadline and session.status == "running":
        quiet = time.monotonic() - session.last_output
        if session.last_output and quiet >= _SHELL_QUIET_SECONDS:
            break
        await asyncio.sleep(0.05)
    session.write(f"{line}; exit\r")


def _terminal_method(methods: Any) -> dict[str, Any] | None:
    """Pick the first terminal sign-in from ``initialize.authMethods``.

    Args:
        methods: The ``authMethods`` list.

    Returns:
        ``{name, command, args, env}`` with ``command`` ``None`` for the agent's own
        command (the spec form), or ``None`` when the agent has no terminal sign-in.
    """
    for method in methods if isinstance(methods, list) else []:
        if not isinstance(method, dict):
            continue
        name = str(method.get("name") or method.get("id") or "")
        if method.get("type") == "terminal":
            return {
                "name": name,
                "command": None,
                "args": [str(arg) for arg in method.get("args") or []],
                "env": {str(k): str(v) for k, v in (method.get("env") or {}).items()},
            }
        legacy = (method.get("_meta") or {}).get("terminal-auth")
        if isinstance(legacy, dict) and legacy.get("command"):
            return {
                "name": str(legacy.get("label") or name),
                "command": str(legacy["command"]),
                "args": [str(arg) for arg in legacy.get("args") or []],
                "env": {str(k): str(v) for k, v in (legacy.get("env") or {}).items()},
            }
    return None


def _agent_method(methods: Any) -> dict[str, Any] | None:
    """Pick the first ACP ``agent`` sign-in (no type, or ``agent``).

    Args:
        methods: The ``authMethods`` list.

    Returns:
        The method, or ``None``.
    """
    for method in methods if isinstance(methods, list) else []:
        if isinstance(method, dict) and method.get("id") and method.get("type", "agent") == "agent":
            return method
    return None


def _probe_class(provider: RegistryProviderFactory) -> type:
    """Make the agent's session class advertise terminal sign-in and skip its own ``authenticate``.

    Args:
        provider: The registry agent.

    Returns:
        The session class for the probe.
    """
    base = provider._session_class

    class _Probe(base):  # ty: ignore[unsupported-base]
        auth_method = None

        def client_capabilities(self) -> dict[str, Any]:
            """Add the spec ``auth.terminal`` flag and Zed's legacy ``terminal-auth`` meta.

            Returns:
                The capabilities.
            """
            capabilities = super().client_capabilities()
            return {
                **capabilities,
                "auth": {**(capabilities.get("auth") or {}), "terminal": True},
                "_meta": {**(capabilities.get("_meta") or {}), "terminal-auth": True},
            }

    return _Probe


async def _start_acp(session: _Session, provider: RegistryProviderFactory) -> None:
    """Sign in to a registry agent: its terminal method in the PTY, else ACP ``authenticate``.

    Args:
        session: The sign-in.
        provider: The registry agent.

    Raises:
        LoginError: ``start_failed`` when the agent cannot start, ``no_sign_in`` when it names no sign-in.
    """
    probe = _probe_class(provider)()
    try:
        with tempfile.TemporaryDirectory(prefix="skynet-login-") as folder:
            await asyncio.wait_for(probe._start(Path(folder), {}), _ACP_PROBE_SECONDS)
            methods = probe._init.get("authMethods")
            terminal = _terminal_method(methods)
            if terminal is not None:
                env = probe.launch_env()
                command = terminal["command"] or probe._binary
                command = shutil.which(command, path=env.get("PATH")) or command
                argv = [command, *([] if terminal["command"] else probe.launch_args()), *terminal["args"]]
                session.method = terminal["name"]
                _spawn(session, shell_env({**env, **terminal["env"]}, env.get("PATH")))
                await _type_command(session, argv)
                return
            agent = _agent_method(methods)
            if agent is None:
                raise LoginError("no_sign_in")
            session.mode, session.method = "agent", str(agent.get("name") or agent["id"])
            await probe._request("authenticate", {"methodId": agent["id"]}, LOGIN_SECONDS)
            session.status = "done"
    except (AcpError, OSError, TimeoutError) as exc:
        raise LoginError("start_failed") from exc
    finally:
        await probe.close()


async def _start_account(session: _Session) -> None:
    """Type the vendor's own login command for one account of the Mac.

    Args:
        session: The sign-in; its provider id is ``<provider id>@<account id>``.

    Raises:
        LoginError: ``not_installed``, ``start_failed``, ``removed`` or ``unreadable``.
    """
    provider_id, _, account_id = session.provider_id.partition("@")
    binary = await asyncio.to_thread(find_cli, VENDORS[provider_id].binary)
    if binary is None:
        raise LoginError("not_installed")
    try:
        argv = login_line(provider_id, account_id, binary)
    except AccountError as error:
        raise LoginError(error.reason) from error
    _spawn(session, shell_env())
    await _type_command(session, argv)


async def _install_agent(session: _Session, provider: RegistryProviderFactory) -> None:
    """Install a registry agent through Skynet's catalog, with its progress as terminal lines.

    Args:
        session: The install.
        provider: The registry agent.

    Raises:
        LoginError: ``install_failed`` when the catalog cannot install it.
    """
    session.feed(f"Installing {provider.label} from the ACP registry...\r\n".encode())
    try:
        await provider._catalog.resolve(provider._agent_id)
    except (RegistryError, OSError) as exc:
        session.feed(f"\x1b[31m{exc}\x1b[0m\r\n".encode())
        raise LoginError("install_failed") from exc
    session.feed(f"\x1b[32m{provider.label} is installed.\x1b[0m\r\n".encode())
    session.status = "done"


async def _install_cli(session: _Session, provider: Any) -> None:
    """Run a built-in CLI's own install command in the shell, then check that its binary is there.

    Args:
        session: The install.
        provider: The chat provider.
    """
    _spawn(session, shell_env())
    await _type_line(session, provider_choices.INSTALL_COMMANDS[session.provider_id])
    remaining = LOGIN_SECONDS - (time.monotonic() - session.started)
    try:
        await asyncio.wait_for(session.finished.wait(), max(remaining, 0.0))
    except TimeoutError:
        session.status, session.error = "failed", "timed_out"
        return
    # ``curl | sh`` ends with the shell's code even when the download fails, so look for the binary.
    if session.status == "done" and await asyncio.to_thread(find_cli, provider.binary) is None:
        session.status, session.error = "failed", "install_failed"


async def _run(session: _Session, provider: Any, previous: _Session | None = None) -> None:
    """Stop the sign-in this one replaces, start this one, then stop it at the time limit.

    Args:
        session: The sign-in.
        provider: The chat provider.
        previous: The provider's earlier sign-in, if one was registered.
    """
    if previous is not None:
        # ``_stop`` waits for the old shell to end, so it runs off the event loop.
        await asyncio.to_thread(_stop, previous)
    loop = asyncio.get_running_loop()

    def on_exit() -> None:
        """Set ``finished`` on the loop, from the terminal's reader thread."""
        loop.call_soon_threadsafe(session.finished.set)

    session.on_exit = on_exit
    try:
        if session.kind == "install":
            if isinstance(provider, RegistryProviderFactory):
                await _install_agent(session, provider)
            else:
                await _install_cli(session, provider)
        elif "@" in session.provider_id:
            await _start_account(session)
        elif isinstance(provider, RegistryProviderFactory):
            await _start_acp(session, provider)
        else:
            name, args = COMMANDS[session.provider_id]
            # find_cli can run a login shell for up to 15 s; keep the event loop free.
            binary = await asyncio.to_thread(find_cli, name)
            if binary is None:
                raise LoginError("not_installed")
            _spawn(session, shell_env())
            await _type_command(session, [binary, *args])
            if session.provider_id == "pi":
                await asyncio.sleep(_PI_PROMPT_SECONDS)
                session.write("/login\r")
        if session.status == "running":
            remaining = LOGIN_SECONDS - (time.monotonic() - session.started)
            try:
                await asyncio.wait_for(session.finished.wait(), max(remaining, 0.0))
            except TimeoutError:
                session.status, session.error = "failed", "timed_out"
    except LoginError as exc:
        session.status, session.error = "failed", exc.reason
    except AcpError:
        session.status, session.error = "failed", "sign_in_failed"
    finally:
        # The wizard cancels this task when it closes, so a login that succeeded is handled here. A kept
        # CLI still holds the login from before.
        if session.kind == "login" and session.status == "done":
            # The Usage tab reads again at once, and a cached answer is from before the sign-in.
            provider_usage.clear_cache()
            vendor, _, account_id = session.provider_id.partition("@")
            # An account that was removed meanwhile has no kept CLI: the removal stopped them.
            with contextlib.suppress(AccountError):
                env = folder_env(vendor, account_id) if account_id else {}
                await kept_clis.stop_provider(vendor, kept_clis.account_folder(vendor, env))
        # ``kill`` waits for the shell to stop, so it runs off the event loop.
        await asyncio.to_thread(session.kill)
        vendor, _, account_id = session.provider_id.partition("@")
        if account_id:
            login_changed(vendor, account_id)


async def start(provider_id: str, kind: Literal["login", "install"] = "login") -> dict[str, Any]:
    """Start a provider's sign-in or install, replacing one that runs for it.

    Args:
        provider_id: The provider, such as ``opencode`` or ``acp:gemini``, or ``<provider id>@<account id>``.
        kind: ``login`` or ``install``.

    Returns:
        The state.

    Raises:
        LoginError: ``unknown_provider`` for a provider with no sign-in (or install) here, or ``removed``.
    """
    vendor, _, account_id = provider_id.partition("@")
    if vendor not in registry.PROVIDERS:
        await registry._refresh()
    provider = registry.PROVIDERS.get(vendor)
    commands = provider_choices.INSTALL_COMMANDS if kind == "install" else COMMANDS
    if "@" in provider_id:
        if not account_id or provider is None or kind != "login" or vendor not in VENDORS:
            raise LoginError("unknown_provider")
        try:
            login_line(vendor, account_id, "")
        except AccountError as error:
            raise LoginError(error.reason) from error
    elif provider is None or not (isinstance(provider, RegistryProviderFactory) or provider_id in commands):
        raise LoginError("unknown_provider")
    # Swap the sessions with no ``await`` in between, so an overlapping start replaces this one
    # (and cancels its task) instead of leaving a shell that nothing tracks. Attach the task
    # before the session is visible: ``cancel`` runs in a worker thread and must find it.
    previous = _SESSIONS.pop(provider_id, None)
    session = _Session(provider_id, kind)
    session.task = asyncio.create_task(_run(session, provider, previous))
    _SESSIONS[provider_id] = session
    # Let a fast failure (a missing binary) show in the first answer.
    await asyncio.sleep(0.2)
    return session.state()


def state(provider_id: str) -> dict[str, Any] | None:
    """Return a provider's sign-in state.

    Args:
        provider_id: The provider.

    Returns:
        The state, or ``None`` when no sign-in started.
    """
    session = _SESSIONS.get(provider_id)
    return session.state() if session else None


def write(provider_id: str, data: str) -> dict[str, Any] | None:
    """Send keys to a running sign-in, as the terminal gives them.

    Args:
        provider_id: The provider.
        data: The keys, for example ``"y\\r"`` or an arrow key's escape sequence.

    Returns:
        The state, or ``None`` when no sign-in started.
    """
    session = _SESSIONS.get(provider_id)
    if session is None:
        return None
    session.write(data)
    return session.state()


def resize(provider_id: str, columns: int, rows: int) -> dict[str, Any] | None:
    """Give the shell the terminal's new size; the kernel tells the running command.

    Args:
        provider_id: The provider.
        columns: The terminal's width in cells.
        rows: The terminal's height in cells.

    Returns:
        The state, or ``None`` when no sign-in started.
    """
    session = _SESSIONS.get(provider_id)
    if session is None:
        return None
    session.resize(columns, rows)
    return session.state()


async def output(provider_id: str, since: int, wait: float) -> dict[str, Any] | None:
    """Return the terminal output after an offset, waiting a short time for new output.

    Args:
        provider_id: The provider.
        since: The offset the terminal has; 0 draws the whole kept output again.
        wait: How long to wait for output or an end, in seconds.

    Returns:
        The state with ``data`` (the new output) and ``offset`` (to send next time), or
        ``None`` when no sign-in started.
    """
    session = _SESSIONS.get(provider_id)
    if session is None:
        return None
    data, offset = await session.wait_output(since, wait)
    return {**session.state(), "data": data, "offset": offset}


def cancel(provider_id: str) -> None:
    """Stop a provider's sign-in and forget it. Safe when none runs.

    Args:
        provider_id: The provider.
    """
    session = _SESSIONS.pop(provider_id, None)
    if session is not None:
        _stop(session)


def _stop(session: _Session) -> None:
    """Mark a sign-in cancelled, kill its shell and cancel its task.

    Args:
        session: The sign-in, already removed from ``_SESSIONS``.
    """
    if session.status == "running":
        session.status, session.error = "failed", "cancelled"
    session.kill()
    if session.task is not None:
        # Callers run this in a worker thread; a task is cancelled only on its own loop.
        with contextlib.suppress(RuntimeError):
            session.task.get_loop().call_soon_threadsafe(session.task.cancel)
