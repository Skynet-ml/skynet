"""Run a host CLI's own sign-in command in a real shell for the Mac app's Add provider wizard.

Every provider with its own login command signs in here, on the Mac itself, the way the Codex
and Claude desktop apps run their terminals: the user's login shell (``$SHELL -l``) starts in a pseudo-terminal, the
CLI's login command is typed into it, and the raw output streams to an xterm.js terminal in
the wizard. Keys and size changes come back as they are.

Claude Code and Codex sign in on an account's folder. The key ``<provider id>@<account id>`` names
the account, and the bare provider id is the first account, the Mac's own sign-in. The VM sign-in in
``cli_login_folders`` stays for a Mac without these CLIs, and for Antigravity.

:func:`login_methods` lists the ways to sign in to a provider, as T3 Code offers them. A request names
a method by its id only: a fixed table, or the agent's own list, gives the command. An API key goes from
the user's keyboard through a hidden shell prompt to the CLI's stdin, so it is never in an argument, an
environment variable, the shell history or the kept output.

A registry (ACP) agent names its sign-in in ``initialize.authMethods``: a ``terminal``
method (the ACP spec form, or Zed's legacy ``_meta["terminal-auth"]`` form) is a command
that runs here the same way. An agent with only an ``agent`` method signs in through ACP
``authenticate``, which opens the vendor's page itself.

An install uses the same terminal. A built-in CLI's install is the vendor's own command
(``provider_choices.INSTALL_COMMANDS``), typed into the shell the same way. A registry agent
installs through Skynet's registry catalog, and its progress lines go to the same terminal.

On Windows the terminal runs the sign-in command itself, with no shell around it. Skynet cannot install
a built-in CLI there yet.

Nothing here reads, stores or returns a credential: the CLI keeps its own login.
"""

from __future__ import annotations

import asyncio
import contextlib
import ntpath
import re
import shlex
import shutil
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from core.local import cli_session, cli_settings, provider_usage
from core.local.chat_providers import kept_clis, provider_choices, registry
from core.local.chat_providers.acp import AcpError
from core.local.chat_providers.acp_registry import RegistryError, RegistryProviderFactory
from core.local.claude_code import find_cli
from core.local.cli_accounts import FIRST, VENDORS, AccountError, folder_env, login_changed, login_line
from core.local.cli_login_folders import _ANSI, _DEVICE_CODE, _URL, LOGIN_SECONDS
from core.local.terminal import TerminalSession, find_program, shell_env
from core.platform_compat import IS_WINDOWS

# The cleaned text keeps the URL whole for the open-page button; the terminal wraps it.
_RAW_LIMIT = 64_000
# The shell is ready for the typed command once its start-up output goes quiet.
_SHELL_QUIET_SECONDS = 0.3
_SHELL_READY_SECONDS = 5.0
# Pi has no login subcommand: its TUI takes ``/login`` once it has drawn its prompt.
_PI_PROMPT_SECONDS = 1.5
_ACP_PROBE_SECONDS = 120.0
# T3's limit for reading an agent's sign-in methods.
_METHODS_SECONDS = 30.0
_MAX_ACP_METHODS = 32
_MAX_METHOD_ID = 128

# Built-in CLIs with a login subcommand. Antigravity has none for the Mac: its first chat signs in.
COMMANDS: dict[str, tuple[str, list[str]]] = {
    "muse": ("muse", ["login"]),
    "opencode": ("opencode", ["auth", "login"]),
    "kiro": ("kiro-cli", ["login", "--use-device-flow"]),
    "copilot": ("copilot", ["login", "--device-code"]),
    "fx": ("fx", ["login"]),
    "pi": ("pi", []),
}


@dataclass(frozen=True)
class _Method:
    """One way to sign in to a built-in CLI."""

    id: str
    name: str
    description: str | None
    args: tuple[str, ...]
    # A shell script that asks for a value and then runs the login command, which it gets as ``"$@"``.
    script: str | None = None
    # Whether the helper VM can do it, for a Mac without the CLI.
    vm: bool = False


# ``unset`` first: a variable that the shell inherited stays exported when it gets a new value. ``printf`` is a
# builtin of bash, so the key is in no process's arguments.
_KEY_SCRIPT = (
    'unset key; printf "OpenAI API key (hidden): "; IFS= read -rs key; echo; '
    '[ -n "$key" ] || { echo "No key."; exit 1; }; printf %s "$key" | "$@"'
)
# Copilot signs in on github.com and ``<company>.ghe.com`` only (T3 ``ENTERPRISE_HOST``).
_ENTERPRISE_SCRIPT = (
    'printf "GitHub Enterprise Cloud address (company.ghe.com): "; IFS= read -r host; '
    'host=$(printf %s "$host" | tr "[:upper:]" "[:lower:]" | tr -d "[:space:]"); '
    "host=${host#https://}; host=${host%%/*}; "
    'pattern="^[a-z0-9]([a-z0-9-]*[a-z0-9])?[.]ghe[.]com$"; '
    '[[ $host =~ $pattern ]] || { echo "Not a ghe.com address."; exit 1; }; "$@" --host "https://$host"'
)
# The same two prompts for Windows, which has no bash. Python runs them and gets the command in ``sys.argv``.
_WINDOWS_SCRIPTS = {
    _KEY_SCRIPT: (
        "import getpass, subprocess, sys\n"
        "key = getpass.getpass('OpenAI API key (hidden): ')\n"
        "if not key: sys.exit('No key.')\n"
        "sys.exit(subprocess.run(sys.argv[1:], input=key.encode()).returncode)\n"
    ),
    _ENTERPRISE_SCRIPT: (
        "import re, subprocess, sys\n"
        "host = ''.join(input('GitHub Enterprise Cloud address (company.ghe.com): ').lower().split())\n"
        "host = host.removeprefix('https://').split('/')[0]\n"
        "if not re.fullmatch('[a-z0-9]([a-z0-9-]*[a-z0-9])?[.]ghe[.]com', host): sys.exit('Not a ghe.com address.')\n"
        "sys.exit(subprocess.run([*sys.argv[1:], '--host', 'https://' + host]).returncode)\n"
    ),
}
# The line of an npm or pnpm ``.cmd`` file that starts the program: Node flags, then a path from the file's folder.
_SHIM_TARGET = re.compile(r'((?:\s--?[\w=:.,-]+)*)\s+"(?:%~dp0|%dp0%)\\?([^"%]+)"\s+%\*')
_SHIM_NODE = re.compile(r'_prog=node"|^\s*"?(?:%~dp0\\?)?node(?:\.exe)?"?\s', re.IGNORECASE | re.MULTILINE)
_ENV_PAIR = re.compile(r"([A-Z_]+)=(.*)", re.DOTALL)
# T3's methods of each CLI, its default first. A CLI that is not here has one way, or asks in the terminal.
_METHODS: dict[str, tuple[_Method, ...]] = {
    "claude-code": (
        _Method(
            "claude-subscription",
            "Claude subscription",
            "Use a Claude Pro, Max, Team, or Enterprise plan.",
            ("auth", "login", "--claudeai"),
            vm=True,
        ),
        _Method(
            "anthropic-console",
            "Anthropic Console",
            "Use API usage billing from an Anthropic Console account.",
            ("auth", "login", "--console"),
        ),
        _Method("sso", "Single sign-on", "Use your organization's SSO.", ("auth", "login", "--sso")),
    ),
    "codex-cli": (
        _Method("chatgpt", "ChatGPT account", None, ("login",), vm=True),
        _Method(
            "chatgpt-device-code",
            "ChatGPT account with a code",
            "Use this when the browser does not come back to Codex.",
            ("login", "--device-auth"),
        ),
        _Method("api-key", "API key", None, ("login", "--with-api-key"), _KEY_SCRIPT),
    ),
    "copilot": (
        _Method("github", "GitHub.com", None, ("login", "--device-code")),
        _Method(
            "enterprise",
            "GitHub Enterprise Cloud (ghe.com)",
            None,
            ("login", "--device-code"),
            _ENTERPRISE_SCRIPT,
        ),
    ),
}
# The first choice for an agent with several methods: Skynet picks, as it did before the list (T3 "Provider default").
_PROVIDER_DEFAULT = "provider-default"


class LoginError(Exception):
    """A sign-in that cannot start; ``reason`` is a stable code for the wizard."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: ``unknown_provider``, ``unknown_method``, ``not_installed``, ``no_sign_in``, ``start_failed`` or
                ``install_failed``, or an ``AccountError`` reason.
        """
        super().__init__(reason)
        self.reason = reason


class _Session(TerminalSession):
    """One running or finished sign-in or install, in its own shell."""

    def __init__(
        self, provider_id: str, kind: Literal["login", "install"] = "login", method_id: str | None = None
    ) -> None:
        """Set up the sign-in or install.

        Args:
            provider_id: The provider.
            kind: ``login`` or ``install``.
            method_id: The checked id of the sign-in method, or ``None`` for the provider's default.
        """
        super().__init__()
        self.method_id = method_id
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
# An agent's ``authMethods`` by agent, installed version and own program: reading them starts the agent.
_ACP_METHODS: dict[tuple[str, str, str | None], list[dict[str, Any]]] = {}
_ACP_METHOD_LOCKS: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def _account_of(provider_id: str) -> tuple[str, str]:
    """Split a sign-in's key.

    Args:
        provider_id: ``<provider id>`` or ``<provider id>@<account id>``.

    Returns:
        The provider and the account id; the first account for a bare Claude Code or Codex, and an empty id
        for a CLI with one account only.
    """
    vendor, _, account_id = provider_id.partition("@")
    return vendor, account_id or (FIRST if vendor in VENDORS else "")


def _with_script(method: _Method, argv: list[str]) -> list[str]:
    """Put a method's prompt in front of its login command.

    Args:
        method: The sign-in method.
        argv: The login command.

    Returns:
        The command to type. bash runs the prompt, as the user's own shell can be one with another syntax.
    """
    return argv if method.script is None else ["/bin/bash", "-c", method.script, "sign-in", *argv]


def _built_in_method(vendor: str, method_id: str | None) -> _Method | None:
    """Return a built-in CLI's sign-in method.

    Args:
        vendor: The provider.
        method_id: The method's id, or ``None`` for the first.

    Returns:
        The method, or ``None`` for a CLI without a list.
    """
    methods = _METHODS.get(vendor, ())
    return next((method for method in methods if method_id in (None, method.id)), None)


def _real_program(binary: str, path: str) -> list[str]:
    """Return the program that an npm ``.cmd`` file starts, so no ``cmd.exe`` reads the arguments.

    Args:
        binary: The CLI's full path on Windows.
        path: The ``PATH``, to find Node.

    Returns:
        The program and its first arguments; any other binary as it is.

    Raises:
        LoginError: ``start_failed`` for a batch file that does not have the form of npm or pnpm, or without Node.
    """
    folder, file = ntpath.split(binary)
    name, extension = ntpath.splitext(file.lower())
    if extension not in {".cmd", ".bat"}:
        return [binary]
    if name in {"npm", "npx"}:
        # Node's own files for these two have another form.
        flags, target, node = "", rf"node_modules\npm\bin\{name}-cli.js", True
    else:
        try:
            text = Path(binary).read_text(errors="replace")
        except OSError as exc:
            raise LoginError("start_failed") from exc
        found = _SHIM_TARGET.search(text)
        if found is None:
            raise LoginError("start_failed")
        flags, target = found.groups()
        node = _SHIM_NODE.search(text) is not None
    program = ntpath.normpath(ntpath.join(folder, target))
    if program.lower().endswith(".exe"):
        return [program]
    runtime = (find_program("node.exe", folder) or find_program("node.exe", path)) if node else None
    if runtime is None:
        raise LoginError("start_failed")
    return [runtime, *flags.split(), program]


def _windows_command(
    argv: list[str], env: dict[str, str], method: _Method | None = None
) -> tuple[list[str], dict[str, str]]:
    """Turn a sign-in command into one that Windows can start with no shell.

    Args:
        argv: The login command, maybe with ``/usr/bin/env`` in front (:func:`login_line`).
        env: The environment.
        method: The sign-in method, for its prompt.

    Returns:
        The command and its environment.

    Raises:
        LoginError: ``start_failed`` when the command is a batch file that Skynet cannot read.
    """
    env, rest = dict(env), list(argv)
    if rest[0] == "/usr/bin/env":
        del rest[0]
        while rest:
            if rest[0] == "-u":
                env.pop(rest[1], None)
                del rest[:2]
            elif pair := _ENV_PAIR.fullmatch(rest[0]):
                env[pair[1]] = pair[2]
                del rest[0]
            else:
                break
    command = [*_real_program(rest[0], env.get("PATH", "")), *rest[1:]]
    if method is not None and method.script is not None:
        command = [sys.executable, "-I", "-c", _WINDOWS_SCRIPTS[method.script], *command]
    return command, env


async def _run_command(session: _Session, env: dict[str, str], argv: list[str], method: _Method | None = None) -> None:
    """Start the terminal and run the login command in it.

    Args:
        session: The sign-in.
        env: The environment.
        argv: The login command.
        method: The sign-in method, for its prompt.

    Raises:
        LoginError: ``start_failed`` when the terminal cannot start.
    """
    if IS_WINDOWS:
        command, env = _windows_command(argv, env, method)
        _spawn(session, env, command)
        return
    _spawn(session, env)
    await _type_command(session, _with_script(method, argv) if method else argv)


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


def _usable_acp_methods(methods: Any) -> list[dict[str, Any]]:
    """Keep the advertised sign-ins that can run here.

    Args:
        methods: The ``authMethods`` list.

    Returns:
        The methods with an id. An ``env_var`` method is left out: it needs a key in the agent's environment,
        where Skynet puts none.
    """
    found: dict[str, dict[str, Any]] = {}
    for method in methods if isinstance(methods, list) else []:
        if not isinstance(method, dict) or not isinstance(method.get("id"), str):
            continue
        if not 0 < len(method["id"]) <= _MAX_METHOD_ID or method["id"] in found:
            continue
        if _terminal_method([method]) or _agent_method([method]):
            found[method["id"]] = method
    return list(found.values())[:_MAX_ACP_METHODS]


async def _acp_methods(provider: RegistryProviderFactory) -> list[dict[str, Any]]:
    """Read an installed agent's sign-ins from its ``initialize`` answer; nothing installs or signs in.

    Args:
        provider: The registry agent.

    Returns:
        The usable methods; empty when the agent is not installed or does not answer.
    """
    program = cli_settings.own_program(provider.provider_id)
    if program is None and not await asyncio.to_thread(provider.installed):
        return []
    key = (provider.provider_id, str((provider.agent() or {}).get("version") or ""), program)
    async with _ACP_METHOD_LOCKS[provider.provider_id]:
        if key in _ACP_METHODS:
            return _ACP_METHODS[key]
        probe = _probe_class(provider)()
        try:
            with tempfile.TemporaryDirectory(prefix="skynet-login-") as folder:
                await asyncio.wait_for(probe._start(Path(folder), {}), _METHODS_SECONDS)
                _ACP_METHODS[key] = _usable_acp_methods(probe._init.get("authMethods"))
                return _ACP_METHODS[key]
        except (AcpError, OSError, TimeoutError):
            return []
        finally:
            await probe.close()


async def login_methods(provider_id: str) -> dict[str, Any]:
    """List the ways to sign in to a provider or to one of its accounts.

    Args:
        provider_id: The provider, or ``<provider id>@<account id>``.

    Returns:
        ``{methods: [{id, name, description, terminal}], default}``. ``terminal`` is ``host`` for a sign-in that
        runs here, or ``vm`` for the helper VM's. A provider with one way has no methods.

    Raises:
        LoginError: ``unknown_provider``, or an ``AccountError`` reason.
    """
    provider = await _find_provider(provider_id)
    vendor, account_id = _account_of(provider_id)
    if isinstance(provider, RegistryProviderFactory):
        offered = await _acp_methods(provider)
        rows = [
            {
                "id": method["id"],
                "name": str(method.get("name") or method["id"]),
                "description": str(method["description"]) if method.get("description") else None,
                "terminal": "host",
            }
            for method in offered
        ]
        if len(rows) > 1:
            rows.insert(
                0, {"id": _PROVIDER_DEFAULT, "name": "Provider default", "description": None, "terminal": "host"}
            )
        return {"methods": rows, "default": rows[0]["id"] if rows else None}
    methods = _METHODS.get(vendor, ())
    # The helper VM knows the first account only, and it is for a Mac without the CLI: the Mac's own sign-in
    # serves the chats and the local runs.
    in_vm = (
        account_id == FIRST
        and any(method.vm for method in methods)
        and await asyncio.to_thread(find_cli, VENDORS[vendor].binary) is None
    )
    rows = [
        {
            "id": method.id,
            "name": method.name,
            "description": method.description,
            "terminal": "vm" if method.vm and in_vm else "host",
        }
        for method in methods
    ]
    return {"methods": rows, "default": rows[0]["id"] if rows else None}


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
            login_line(vendor, account_id, "")
        except AccountError as error:
            raise LoginError(error.reason) from error
    return provider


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
            if session.method_id is not None:
                methods = [each for each in _usable_acp_methods(methods) if each["id"] == session.method_id]
            terminal = _terminal_method(methods)
            if terminal is not None:
                env = probe.launch_env()
                command = terminal["command"] or probe._binary
                command = shutil.which(command, path=env.get("PATH")) or command
                argv = [command, *([] if terminal["command"] else probe.launch_args()), *terminal["args"]]
                session.method = terminal["name"]
                await _run_command(session, shell_env({**env, **terminal["env"]}, env.get("PATH")), argv)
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
        session: The sign-in; a provider id without an account means the first account.

    Raises:
        LoginError: ``not_installed``, ``start_failed``, ``removed`` or ``unreadable``.
    """
    provider_id, account_id = _account_of(session.provider_id)
    binary = await asyncio.to_thread(find_cli, VENDORS[provider_id].binary)
    if binary is None:
        raise LoginError("not_installed")
    # Without a pick the vendor's bare command runs, as an older CLI may not know the method's flag.
    method = _built_in_method(provider_id, session.method_id) if session.method_id else None
    try:
        argv = login_line(provider_id, account_id, binary, method.args if method else None)
    except AccountError as error:
        raise LoginError(error.reason) from error
    await _run_command(session, shell_env(provider_id=provider_id), argv, method)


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
    _spawn(session, shell_env(provider_id=session.provider_id))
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
        elif _account_of(session.provider_id)[1]:
            await _start_account(session)
        elif isinstance(provider, RegistryProviderFactory):
            await _start_acp(session, provider)
        else:
            name, args = COMMANDS[session.provider_id]
            # find_cli can run a login shell for up to 15 s; keep the event loop free.
            binary = await asyncio.to_thread(find_cli, name)
            if binary is None:
                raise LoginError("not_installed")
            method = _built_in_method(session.provider_id, session.method_id)
            argv = [binary, *(method.args if method else args)]
            await _run_command(session, shell_env(provider_id=session.provider_id), argv, method)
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
            cli_session.forget()
            vendor, account_id = _account_of(session.provider_id)
            if isinstance(provider, RegistryProviderFactory):
                await asyncio.to_thread(_follow_pick, provider, session)
            # An account that was removed meanwhile has no kept CLI: the removal stopped them.
            with contextlib.suppress(AccountError):
                env = folder_env(vendor, account_id) if account_id else {}
                await kept_clis.stop_provider(vendor, kept_clis.account_folder(vendor, env))
        # ``kill`` waits for the shell to stop, so it runs off the event loop.
        await asyncio.to_thread(session.kill)
        vendor, account_id = _account_of(session.provider_id)
        if account_id and session.kind == "login":
            login_changed(vendor, account_id)


def _follow_pick(provider: RegistryProviderFactory, session: _Session) -> None:
    """Make the agent's chats follow the sign-in that just worked, when a saved method names another one.

    Args:
        provider: The registry agent.
        session: The sign-in.
    """
    saved = cli_settings.value_for(provider.provider_id, "signInMethod")
    if session.method_id is None or saved in (None, "", session.method_id):
        return
    # A chat can only send ``authenticate`` for an agent method; after a terminal one the agent keeps the login.
    chosen = session.method_id if session.mode == "agent" else None
    with contextlib.suppress(cli_settings.CliSettingsError, OSError):
        cli_settings.save_settings(provider.provider_id, {"values": {"signInMethod": chosen}})


async def start(
    provider_id: str, kind: Literal["login", "install"] = "login", method: str | None = None
) -> dict[str, Any]:
    """Start a provider's sign-in or install, replacing one that runs for it.

    Args:
        provider_id: The provider, such as ``opencode`` or ``acp:gemini``, or ``<provider id>@<account id>``.
        kind: ``login`` or ``install``.
        method: The id of one of :func:`login_methods`, or ``None`` for the provider's default.

    Returns:
        The state.

    Raises:
        LoginError: ``unknown_provider`` for a provider with no sign-in (or install) here, ``unknown_method``,
            or ``removed``.
    """
    provider = await _find_provider(provider_id)
    commands = provider_choices.INSTALL_COMMANDS if kind == "install" else {**COMMANDS, **VENDORS}
    if not (isinstance(provider, RegistryProviderFactory) or provider_id.partition("@")[0] in commands):
        raise LoginError("unknown_provider")
    if kind == "install" and "@" in provider_id:
        raise LoginError("unknown_provider")
    if method is not None:
        if all(offered["id"] != method for offered in (await login_methods(provider_id))["methods"]):
            raise LoginError("unknown_method")
        method = None if method == _PROVIDER_DEFAULT else method
    # Swap the sessions with no ``await`` in between, so an overlapping start replaces this one
    # (and cancels its task) instead of leaving a shell that nothing tracks. Attach the task
    # before the session is visible: ``cancel`` runs in a worker thread and must find it.
    previous = _SESSIONS.pop(provider_id, None)
    session = _Session(provider_id, kind, method)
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
