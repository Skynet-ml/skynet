"""Run a host CLI's own sign-in command in a real shell for the Mac app's Add provider wizard.

Every provider with its own login command signs in here, on the Mac itself, the way the Codex
and Claude desktop apps run their terminals: the user's login shell (``$SHELL -l``) starts in a pseudo-terminal, the
CLI's login command is typed into it, and the raw output streams to an xterm.js terminal in
the wizard. Keys and size changes come back as they are.

The terminal is the only way to sign in, for every provider.

Claude Code, Codex, Pi, OpenCode, fx, Antigravity and Droid sign in on an account's folder. The key
``<provider id>@<account id>`` names the account, and the bare provider id is the first account, the Mac's own
sign-in. The VM sign-in in ``cli_login_folders`` stays for a Mac without Claude Code, Codex or Antigravity.

A registry (ACP) agent can name a ``terminal`` method in ``initialize.authMethods`` (the ACP spec form, or Zed's
legacy ``_meta["terminal-auth"]`` form): a command that runs here the same way. An agent that names none opens its own
CLI here.

An install uses the same terminal. A built-in CLI's install is the vendor's own command
(``provider_choices.INSTALL_COMMANDS``), typed into the shell the same way. A registry agent
installs through Skynet's registry catalog, and its progress lines go to the same terminal.

On Windows the terminal runs the sign-in command itself, with no shell around it. Skynet cannot install
a built-in CLI there yet.

Nothing here returns a credential. The CLI keeps its own login.
"""

from __future__ import annotations

import asyncio
import contextlib
import ntpath
import re
import shlex
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

from core.local import cli_session, cli_settings, provider_usage, run_clis, wsl_engine
from core.local.chat_providers import antigravity_sign_in, kept_clis, provider_choices, registry
from core.local.chat_providers.acp import AUTH_REQUIRED, AcpError
from core.local.chat_providers.acp_registry import RegistryError, RegistryProviderFactory
from core.local.chat_providers.antigravity import AntigravityChatProvider, _profile_dir
from core.local.claude_code import cli_argv, find_cli
from core.local.cli_accounts import (
    FIRST,
    VENDORS,
    AccountError,
    check_env_secrets,
    clear_limit,
    folder_env,
    login_changed,
    login_command,
    login_line,
    own_sign_in,
)
from core.local.cli_login_folders import _ANSI, _DEVICE_CODE, _URL
from core.local.terminal import TerminalSession, find_program, shell_env
from core.platform_compat import IS_WINDOWS

# T3's limit for a sign-in.
LOGIN_SECONDS = 300.0
# An install downloads the CLI, which can take longer than a sign-in.
_INSTALL_SECONDS = 600.0
# How long a new sign-in waits for the one it replaces to give back its CLI process and local port.
_REPLACE_SECONDS = 5.0
# The cleaned text keeps the URL whole for the open-page button; the terminal wraps it.
_RAW_LIMIT = 64_000
# How much of a failed login command's output its error text shows, as T3 does.
_PRINTED_CHARS = 4096
_PRINTED_LINES = 5
_DETAIL_CHARS = 500
# The shell is ready for the typed command once its start-up output goes quiet.
_SHELL_QUIET_SECONDS = 0.3
_SHELL_READY_SECONDS = 5.0
# Pi has no login subcommand: its TUI takes ``/login`` once it has drawn its prompt.
_PI_PROMPT_SECONDS = 1.5
_ACP_PROBE_SECONDS = 120.0
# T3's limit for an agent's start after its sign-in.
_METHODS_SECONDS = 30.0

# Built-in CLIs that sign in on one account. ``VENDORS`` has the ones with several accounts.
COMMANDS: dict[str, tuple[str, list[str]]] = {
    "muse": ("muse", ["login"]),
    "kiro": ("kiro-cli", ["login", "--use-device-flow"]),
}
# Built-in CLIs whose login :func:`_start_cli_terminal` starts.
_OWN_LOGIN = ("copilot", "antigravity")
# Some CLIs open the sign-in page only after Enter: Muse, fx (Vercel) and Pi (device code).
_ENTER_OPENS = re.compile(r"enter\s+to\s+open\s+(?:(?:it|this)\s+in\s+)?(?:your\s+)?browser", re.IGNORECASE)
# The CLI reads keys a moment after it printed its question.
_ENTER_SECONDS = 0.3
# What a CLI prints when it did not open the page.
_NOT_OPENED = re.compile(
    r"(?:could\s*n[o'’]t|unable\s+to|failed\s+to)\s+(?:automatically\s+)?open\s+(?:(?:a|the|your)\s+)?"
    r"(?:web\s+)?(?:browser|url)|no\s+browser\s+could\s+be\s+opened|open\s+a\s+browser\s+and\s+navigate\s+to",
    re.IGNORECASE,
)
# Kiro prints its page's URL only when it did not open it. Other CLIs print these words and open the page too.
_KIRO_NOT_OPENED = re.compile(r"open\s+this\s+url:", re.IGNORECASE)
# Grok Build is the agent that was Cursor; its program keeps the old name.
_GROK_BUILD = "acp:cursor"


# The endings of the files that a command name can mean on Windows.
_WINDOWS_ENDINGS = (".exe", ".cmd", ".bat")


def _last_printed_lines(output: str) -> str:
    """Join the last lines that a login command printed into one short text.

    Args:
        output: The raw terminal output.

    Returns:
        At most five lines and 500 characters; empty when the command printed nothing.
    """
    lines = _ANSI.sub("", output[-_PRINTED_CHARS:]).split("\n")
    # A carriage return inside a line draws it again, so only the text after the last one is visible.
    visible = [line.rstrip().rpartition("\r")[2].strip() for line in lines]
    text = " ".join([line for line in visible if line][-_PRINTED_LINES:])
    return text if len(text) <= _DETAIL_CHARS else "…" + text[1 - _DETAIL_CHARS :].lstrip()


class LoginError(Exception):
    """A sign-in that cannot start; ``reason`` is a stable code for the wizard."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: ``unknown_provider``, ``not_installed``, ``start_failed`` or ``install_failed``, or an ``AccountError`` reason.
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
        self.method = ""
        self.error: str | None = None
        self.raw = ""
        self.enter_sent = False
        self.task: asyncio.Task[None] | None = None
        self.finished = asyncio.Event()
        # Set when no answer from before the sign-in is left. Until then the app must not see the end.
        self.settled = asyncio.Event()

    def feed(self, data: bytes) -> str:
        """Keep the output, and the cleaned text for URL and code search.

        A CLI that opens its page only after Enter gets that Enter once, so the page opens by itself.

        Args:
            data: Bytes the shell wrote.

        Returns:
            The decoded text.
        """
        text = super().feed(data)
        clean = _ANSI.sub("", text).replace("\r", "")
        with self.lock:
            self.raw = (self.raw + clean)[-_RAW_LIMIT:]
            press = self.kind == "login" and not self.enter_sent and _ENTER_OPENS.search(self.raw) is not None
            self.enter_sent = self.enter_sent or press
        if press:
            timer = threading.Timer(_ENTER_SECONDS, self.write, ("\r",))
            timer.daemon = True
            timer.start()
        return text

    def _left_page_closed(self, raw: str) -> bool:
        """Tell whether the CLI said that it did not open the sign-in page.

        Args:
            raw: The cleaned output.

        Returns:
            Whether the app must open the page.
        """
        kiro = _account_of(self.provider_id)[0] == "kiro" and _KIRO_NOT_OPENED.search(raw) is not None
        return kiro or _NOT_OPENED.search(raw) is not None

    def state(self) -> dict[str, Any]:
        """Return the wizard's view of the sign-in.

        Returns:
            ``{provider, kind, status, method, url, user_code, opens_page, exit_code, error, detail}``. ``detail`` has
            the last lines that the login command printed before it failed. ``opens_page`` is whether the CLI opens
            the sign-in page itself; the app opens it only when the CLI does not, so it never opens twice.
        """
        with self.lock:
            raw = self.raw
        ended = self.settled.is_set() or self.error == "cancelled"
        urls = _URL.findall(raw)
        codes = _DEVICE_CODE.findall(raw)
        command_failed = (
            ended
            and self.status == "failed"
            and self.error is None
            and self.kind == "login"
            and self.provider_id.startswith("acp:")
            and self.exit_code not in (None, 0)
        )
        return {
            "provider": self.provider_id,
            "kind": self.kind,
            "status": self.status if ended else "running",
            "method": self.method,
            "url": urls[-1].rstrip(".,)") if urls else None,
            "user_code": codes[-1] if codes else None,
            "opens_page": not self._left_page_closed(raw),
            "exit_code": self.exit_code,
            "error": "command_failed" if command_failed else self.error,
            "detail": _last_printed_lines(self.output) if command_failed else None,
        }


_SESSIONS: dict[str, _Session] = {}


def _account_of(provider_id: str) -> tuple[str, str]:
    """Split a sign-in's key.

    Args:
        provider_id: ``<provider id>`` or ``<provider id>@<account id>``.

    Returns:
        The provider and the account id; the first account for a bare id of a CLI in ``VENDORS``, and an empty id
        for a CLI with one account only.
    """
    vendor, _, account_id = provider_id.partition("@")
    return vendor, account_id or (FIRST if vendor in VENDORS else "")


def _program(command: str, env: dict[str, str]) -> str:
    """Find an agent's program on the agent's own ``PATH``, which the user's shell may replace.

    Args:
        command: The full path, or the name of a command.
        env: The agent's environment.

    Returns:
        The full path, or the command as it is when the ``PATH`` does not have it.

    Raises:
        LoginError: ``start_failed`` when Windows has no such program.
    """
    if IS_WINDOWS:
        return _windows_binary(command, env.get("PATH", ""))
    return shutil.which(command, path=env.get("PATH")) or command


def _windows_binary(name: str, path: str) -> str:
    """Find an agent's program on Windows.

    ``shutil.which`` also looks in the current folder there.

    Args:
        name: The full path, or the name of a command.
        path: The ``PATH``.

    Returns:
        The full path.

    Raises:
        LoginError: ``start_failed`` when no absolute folder of the ``PATH`` has the program.
    """
    if ntpath.isabs(name):
        return name
    if ntpath.basename(name) == name:
        endings = ("",) if name.lower().endswith(_WINDOWS_ENDINGS) else _WINDOWS_ENDINGS
        for folder in path.split(";"):
            for ending in endings:
                if found := find_program(name + ending, folder):
                    return found
    raise LoginError("start_failed")


def _windows_command(session: _Session, argv: list[str]) -> list[str]:
    """Turn a sign-in command into one that Windows can start with no shell.

    Args:
        session: The sign-in, whose terminal shows why a command cannot start.
        argv: The login command.

    Returns:
        The command.

    Raises:
        LoginError: ``start_failed`` when the command is a batch file that Skynet cannot read.
    """
    try:
        return [*cli_argv(argv[0]), *argv[1:]]
    except OSError as exc:
        session.feed(f"Skynet cannot start this command file: {exc}.\r\n".encode())
        raise LoginError("start_failed") from exc


async def _run_command(session: _Session, env: dict[str, str], argv: list[str]) -> None:
    """Start the terminal and run the login command in it.

    Args:
        session: The sign-in.
        env: The environment.
        argv: The login command.

    Raises:
        LoginError: ``start_failed`` when the terminal cannot start.
    """
    if IS_WINDOWS:
        _spawn(session, env, _windows_command(session, argv))
        return
    _spawn(session, env)
    await _type_command(session, argv)


def _spawn(session: _Session, env: dict[str, str], argv: list[str] | None = None) -> None:
    """Start the sign-in's login shell.

    Args:
        session: The sign-in.
        env: The environment.
        argv: The program to run in the terminal in place of the shell.

    Raises:
        LoginError: ``start_failed`` when the shell cannot start.
    """
    try:
        session.start(env, argv=argv)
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


def _probe_folder() -> tempfile.TemporaryDirectory[str]:
    """Make the start folder of a probe. Close the probe before the folder goes.

    Returns:
        The folder. Windows cannot delete it while a last child of the agent still ends, and that must not fail
        a sign-in that works.
    """
    return tempfile.TemporaryDirectory(prefix="skynet-login-", ignore_cleanup_errors=True)


async def _find_provider(provider_id: str) -> Any:
    """Return the chat provider of a sign-in's key, after a check of its account.

    Args:
        provider_id: The provider, or ``<provider id>@<account id>``.

    Returns:
        The chat provider.

    Raises:
        LoginError: ``unknown_provider``, or an ``AccountError`` reason.
    """
    vendor, account_id = _account_of(provider_id)
    if vendor not in registry.PROVIDERS:
        await registry._refresh()
    provider = registry.PROVIDERS.get(vendor)
    if provider is None or ("@" in provider_id and (vendor not in VENDORS or provider_id.endswith("@"))):
        raise LoginError("unknown_provider")
    if account_id:
        try:
            login_command(vendor, account_id, "", {})
        except AccountError as error:
            raise LoginError(error.reason) from error
    return provider


async def _start_acp(session: _Session, provider: RegistryProviderFactory) -> None:
    """Sign in to a registry agent in the PTY: with the command that it names, else in its own CLI.

    Args:
        session: The sign-in.
        provider: The registry agent.

    Raises:
        LoginError: ``start_failed`` when the agent or the terminal cannot start.
    """
    terminal = None
    account = await _account_folder(session)
    # Grok Build has its own login command, and an agent that needs a sign-in to start still has a CLI to open.
    if provider.provider_id != _GROK_BUILD:
        probe = _probe_class(provider)()
        with contextlib.suppress(AcpError, OSError, TimeoutError), _probe_folder() as folder:
            try:
                await asyncio.wait_for(probe._start(Path(folder), account), _ACP_PROBE_SECONDS)
                terminal = _terminal_method(probe._init.get("authMethods"))
            finally:
                await probe.close()
    if terminal is None:
        await _start_agent_terminal(session, provider)
        return
    env = await asyncio.to_thread(lambda: _without_saved_keys(provider, probe.launch_env()))
    command = _program(terminal["command"] or probe._binary, env)
    argv = [command, *([] if terminal["command"] else probe.launch_args()), *terminal["args"]]
    session.method = terminal["name"]
    await _run_command(session, shell_env({**env, **terminal["env"], **account}, env.get("PATH")), argv)


async def _account_folder(session: _Session) -> dict[str, str]:
    """Return the folder variable of the added account that signs in to a registry agent.

    Args:
        session: The sign-in.

    Returns:
        One variable; nothing for the first account, and for an agent with one account.

    Raises:
        LoginError: ``removed`` when the account's folder is gone.
    """
    vendor, account_id = _account_of(session.provider_id)
    if account_id in ("", FIRST):
        return {}
    try:
        return await asyncio.to_thread(folder_env, vendor, account_id)
    except AccountError as error:
        raise LoginError(error.reason) from error


def _without_saved_keys(provider: RegistryProviderFactory, env: dict[str, str]) -> dict[str, str]:
    """Drop the keys of an earlier sign-in, which would hide the one that the terminal makes.

    Args:
        provider: The registry agent.
        env: The agent's environment.

    Returns:
        The environment, with a variable that the user saved in the settings kept.
    """
    own = {**cli_settings.plain_env(provider.provider_id), **cli_settings.env_references(provider.provider_id)}
    saved = cli_settings.keys_env(provider.provider_id)
    return {name: value for name, value in env.items() if name in own or name not in saved}


async def _start_agent_terminal(session: _Session, provider: RegistryProviderFactory) -> None:
    """Open a registry agent's own CLI in the terminal, for an agent that names no terminal sign-in.

    Args:
        session: The sign-in.
        provider: The registry agent.

    Raises:
        LoginError: ``start_failed`` when the agent cannot be installed or the terminal cannot start.
    """
    account = await _account_folder(session)
    probe = _probe_class(provider)()
    try:
        with _probe_folder() as folder:
            try:
                await asyncio.wait_for(probe._start(Path(folder), account), _ACP_PROBE_SECONDS)
            finally:
                await probe.close()
    except (AcpError, OSError, TimeoutError) as exc:
        # An agent that needs a sign-in to start still has a program to open.
        if probe._binary is None:
            raise LoginError("start_failed") from exc
    env = await asyncio.to_thread(lambda: _without_saved_keys(provider, probe.launch_env()))
    program = _program(str(probe._binary), env)
    env = shell_env({**env, **account}, env.get("PATH"))
    session.method = provider.label
    if provider.provider_id == _GROK_BUILD:
        await _run_command(session, env, [program, "login"])
    elif any("acp" in arg for arg in probe.launch_args()) and not Path(program).stem.endswith("-acp"):
        # The user's shell start-up files can hold a key, and Droid then shows no sign-in for the added account.
        pairs = [f"{name}={value}" for name, value in account.items()]
        alone = ["/usr/bin/env", "-u", "FACTORY_API_KEY", *pairs] if account and not IS_WINDOWS else []
        await _run_command(session, env, [*alone, program])
    else:
        # The program speaks ACP only and would show an empty screen, so the user gets a shell for the vendor's CLI.
        _spawn(session, env)


async def _start_cli_terminal(session: _Session) -> None:
    """Run the login command of a built-in CLI from ``_OWN_LOGIN``.

    Args:
        session: The sign-in to GitHub Copilot or Antigravity.

    Raises:
        LoginError: ``not_installed``, ``start_failed``, ``removed`` or ``unreadable``.
    """
    vendor, account_id = _account_of(session.provider_id)
    binary = await asyncio.to_thread(find_cli, registry.PROVIDERS[vendor].binary)
    if binary is None:
        raise LoginError("not_installed")
    if vendor == "antigravity":
        try:
            account = kept_clis.account_folder(vendor, folder_env(vendor, account_id or FIRST))
        except AccountError as error:
            raise LoginError(error.reason) from error
        # The chats read this profile, so the login must land in it.
        probe = await asyncio.to_thread(AntigravityChatProvider, binary)
        # A sign-in type that the user saved before would skip the Google sign-in that the terminal shows.
        probe._method = antigravity_sign_in.GOOGLE
        probe._profile = await asyncio.to_thread(_profile_dir, probe._method, account)
        env = await asyncio.to_thread(probe.launch_env)
        await _run_command(session, shell_env(env, env.get("PATH")), [binary, *probe.launch_args(), "--login"])
        return
    await _run_command(session, shell_env(provider_id=session.provider_id), [binary, "login"])


async def _open_acp_session(probe: Any, folder: str) -> bool:
    """Check a finished sign-in as T3 does: a signed-in agent opens a session.

    Args:
        probe: The running agent.
        folder: The session's folder.

    Returns:
        Whether the session opened.

    Raises:
        LoginError: ``sign_in_failed`` when the agent still asks for a sign-in. Another error says nothing about it.
    """
    try:
        await probe._request("session/new", {"cwd": folder, "mcpServers": []}, _METHODS_SECONDS)
    except AcpError as exc:
        if exc.code == AUTH_REQUIRED:
            raise LoginError("sign_in_failed") from exc
        return False
    return True


async def _check_terminal(session: _Session, provider: RegistryProviderFactory) -> None:
    """Let a registry agent's own answer decide how its sign-in ended.

    Args:
        session: The ended sign-in.
        provider: The registry agent.

    Raises:
        LoginError: ``sign_in_failed`` when the command ended well and the agent still asks for a sign-in.
    """
    vendor, account_id = _account_of(session.provider_id)
    if account_id not in ("", FIRST):
        # The sign-in file of the added account tells, so the agent does not start again.
        with contextlib.suppress(AccountError):
            signed_in = await asyncio.to_thread(own_sign_in, vendor, account_id)
            if signed_in and session.exit_code is not None:
                session.status = "done"
            elif signed_in is False and session.status == "done":
                raise LoginError("sign_in_failed")
        return
    if session.status == "done":
        if await _check_acp(provider) and provider.provider_id == _GROK_BUILD:
            # Grok Build uses a key before its own login, so the key of an earlier sign-in must go.
            await asyncio.to_thread(cli_settings.clear_keys, provider.provider_id)
    elif session.exit_code is not None:
        # The user leaves the agent's CLI with Ctrl+C, which ends it with an error after a good sign-in too.
        with contextlib.suppress(LoginError):
            if await _check_acp(provider):
                session.status = "done"


async def _check_acp(provider: RegistryProviderFactory) -> bool:
    """Start an agent again after its sign-in, without the keys that Skynet saved, and check that it is signed in.

    Args:
        provider: The registry agent.

    Returns:
        Whether the agent opened a session.

    Raises:
        LoginError: ``sign_in_failed`` when the agent still asks for a sign-in.
    """
    probe = _probe_class(provider)()
    launch_env = probe.launch_env
    probe.launch_env = lambda: _without_saved_keys(provider, launch_env())
    # An agent that does not start says nothing about its sign-in.
    with contextlib.suppress(AcpError, OSError, TimeoutError), _probe_folder() as folder:
        try:
            await asyncio.wait_for(probe._start(Path(folder), {}), _METHODS_SECONDS)
            return await _open_acp_session(probe, folder)
        finally:
            await probe.close()
    return False


async def _start_account(session: _Session) -> None:
    """Run the vendor's own login command for one account of this computer.

    Args:
        session: The sign-in; a provider id without an account means the first account.

    Raises:
        LoginError: ``not_installed``, ``start_failed``, ``removed`` or ``unreadable``.
    """
    provider_id, account_id = _account_of(session.provider_id)
    binary = await asyncio.to_thread(find_cli, VENDORS[provider_id].binary)
    if binary is None:
        raise LoginError("not_installed")
    env = shell_env(provider_id=provider_id)
    try:
        if IS_WINDOWS:
            argv, env = login_command(provider_id, account_id, binary, env)
        else:
            argv = login_line(provider_id, account_id, binary)
    except AccountError as error:
        raise LoginError(error.reason) from error
    await _run_command(session, env, argv)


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

    Raises:
        LoginError: ``install_failed`` on Windows, because the install commands are for a Unix shell.
    """
    if IS_WINDOWS:
        session.feed(f"Skynet cannot install {provider.binary} on Windows yet. Install it, then sign in.\r\n".encode())
        raise LoginError("install_failed")
    # An install script needs no value from the password manager.
    _spawn(session, shell_env(cli_settings.plain_env(session.provider_id)))
    await _type_line(session, provider_choices.INSTALL_COMMANDS[session.provider_id])
    remaining = _INSTALL_SECONDS - (time.monotonic() - session.started)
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
        if previous.task is not None:
            await asyncio.wait([previous.task], timeout=_REPLACE_SECONDS)
    loop = asyncio.get_running_loop()

    def on_exit() -> None:
        """Set ``finished`` on the loop, from the terminal's reader thread."""
        loop.call_soon_threadsafe(session.finished.set)

    session.on_exit = on_exit
    try:
        if session.kind == "login":
            try:
                await asyncio.to_thread(check_env_secrets, _account_of(session.provider_id)[0], retry=True)
            except AccountError as error:
                raise LoginError(error.reason) from None
        if session.kind == "install":
            if isinstance(provider, RegistryProviderFactory):
                await _install_agent(session, provider)
            else:
                await _install_cli(session, provider)
        elif _account_of(session.provider_id)[0] in _OWN_LOGIN:
            await _start_cli_terminal(session)
        elif isinstance(provider, RegistryProviderFactory):
            await _start_acp(session, provider)
        elif _account_of(session.provider_id)[1]:
            await _start_account(session)
            if _account_of(session.provider_id)[0] == "pi":
                await asyncio.sleep(_PI_PROMPT_SECONDS)
                session.write("/login\r")
        else:
            name, args = COMMANDS[session.provider_id]
            # find_cli can run a login shell for up to 15 s; keep the event loop free.
            binary = await asyncio.to_thread(find_cli, name)
            if binary is None:
                raise LoginError("not_installed")
            await _run_command(session, shell_env(provider_id=session.provider_id), [binary, *args])
        if session.status == "running":
            remaining = LOGIN_SECONDS - (time.monotonic() - session.started)
            try:
                await asyncio.wait_for(session.finished.wait(), max(remaining, 0.0))
            except TimeoutError:
                session.status, session.error = "failed", "timed_out"
        if session.kind == "login" and session.error is None:
            if isinstance(provider, RegistryProviderFactory):
                await _check_terminal(session, provider)
            await _ask_the_cli(session)
    except LoginError as exc:
        session.status, session.error = "failed", exc.reason
    except AcpError:
        session.status, session.error = "failed", "sign_in_failed"
    finally:
        # The wizard cancels this task when it closes, so a login that succeeded is handled here. A kept
        # CLI still holds the login from before.
        if session.kind == "login":
            # A sign-in can finish in the browser while its terminal ends badly, so after every end the app
            # asks again: a cached answer is from before the sign-in.
            provider_usage.clear_cache()
            cli_session.forget()
        if session.kind == "login" and session.status == "done":
            vendor, account_id = _account_of(session.provider_id)
            # A sign-in to another account says nothing about the account that runs use.
            if account_id in ("", FIRST):
                run_clis.remember_sign_in(vendor)
            if vendor == "antigravity" and account_id in ("", FIRST):
                # The terminal signs in with Google, so a sign-in type that was saved before must not hide it.
                with contextlib.suppress(cli_settings.CliSettingsError, OSError):
                    await asyncio.to_thread(cli_settings.save_settings, vendor, {"values": {"signInType": None}})
            session.settled.set()
            if account_id:
                # The new sign-in can be another subscription, so the old limit says nothing about it.
                await asyncio.to_thread(clear_limit, vendor, account_id)
            # An account that is not on the list has no kept CLI.
            with contextlib.suppress(AccountError):
                env = folder_env(vendor, account_id) if account_id else {}
                if vendor == "antigravity" and (account := kept_clis.account_folder(vendor, env)):
                    antigravity_sign_in.sign_in(account).opened()
                # A CLI that was signed in before keeps its login, and its open work.
                if session.exit_code in (None, 0):
                    await kept_clis.stop_provider(vendor, kept_clis.account_folder(vendor, env))
        session.settled.set()
        # ``kill`` waits for the shell to stop, so it runs off the event loop.
        await asyncio.to_thread(session.kill)
        vendor, account_id = _account_of(session.provider_id)
        if account_id and session.kind == "login":
            login_changed(vendor, account_id)


async def _ask_the_cli(session: _Session) -> None:
    """Let the CLI's own answer decide how its sign-in ended, by the rules of T3 Code.

    Args:
        session: The ended sign-in.
    """
    vendor, account_id = _account_of(session.provider_id)
    if vendor == "kiro" and session.status == "failed":
        # Kiro refuses a login while it is signed in, and ends with an error.
        cli_session.forget()
        if await asyncio.to_thread(cli_session.chat_sign_in, vendor):
            session.status = "done"
    elif session.status == "done" and (
        vendor in ("claude-code", "codex-cli") or (vendor == "antigravity" and account_id not in ("", FIRST))
    ):
        with contextlib.suppress(AccountError):
            if await asyncio.to_thread(own_sign_in, vendor, account_id) is False:
                session.status, session.error = "failed", "sign_in_failed"


async def start(provider_id: str, kind: Literal["login", "install"] = "login") -> dict[str, Any]:
    """Start a provider's sign-in or install, replacing one that runs for it.

    Args:
        provider_id: The provider, such as ``opencode`` or ``acp:kimi-code``, or ``<provider id>@<account id>``.
        kind: ``login`` or ``install``.

    Returns:
        The state.

    Raises:
        LoginError: ``unknown_provider`` for a provider with no sign-in (or install) here, ``removed``, or
            ``not_available`` while the engine runs in WSL.
    """
    provider = await _find_provider(provider_id)
    commands = provider_choices.INSTALL_COMMANDS if kind == "install" else (*COMMANDS, *VENDORS, *_OWN_LOGIN)
    if not (isinstance(provider, RegistryProviderFactory) or provider_id.partition("@")[0] in commands):
        raise LoginError("unknown_provider")
    if kind == "install" and "@" in provider_id:
        raise LoginError("unknown_provider")
    if wsl_engine.is_on():
        # Only the engine signs in and installs in the Linux system. This would do it on Windows.
        raise LoginError("not_available")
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
    if session.status != "running" and not session.settled.is_set():
        # The CLI answers a last question now. The app reads again at once, so wait here.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(session.settled.wait(), wait)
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
