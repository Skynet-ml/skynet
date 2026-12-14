"""Keep each CLI's login in its own Mac folder, and run its sign-in in a helper VM (SKY-1215).

Each vendor CLI (Claude Code, Codex, Antigravity) gets one master folder,
``<local_state_dir>/cli-logins/<cli>``, mode 0700. It is the CLI's home
folder: the installer puts the CLI in ``.local/bin`` and the CLI writes its
login there. Install, sign-in, sign-out, the state check and the token
refresh each run in a short-lived Apple container VM ("helper VM") that
mounts the master folder at ``/home/user`` through virtiofs. Its egress is an
allowlist of the vendor's hosts on port 443. The host never reads a token and
never copies host credentials or Keychain items into a VM.

No run VM mounts the master. SKY-1211 trial 1 showed that VMs which share one
login folder read-write rewrite the same files at the same second, and the
login was lost in minutes. So ``run_copy`` copies the master into a
per-sandbox folder (0700), gives the mount for it, and deletes the copy when
the sandbox ends.

One in-process ``asyncio.Lock`` per vendor orders every change to a master:
install, sign-in, sign-out, the state check, the refresh and each copy.
``flock`` over virtiofs does not lock across VMs, so the lock is on the host.

A refresh keeps the master's login alive. When the stored expiry is near,
the host moves only that expiry field into the past, then runs one cheap
CLI call in a helper VM, so the CLI refreshes its tokens into the master.
Expiry detection reads only the expiry field: ``claudeAiOauth.expiresAt``
for Claude Code, ``last_refresh`` for Codex. Antigravity keeps no expiry in a
file that Skynet knows, so the host does not refresh it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import Settings
from ..sandbox import sync_bridge
from ..sandbox.capabilities import SandboxSpecError
from ..sandbox.errors import SandboxError
from ..sandbox.providers.apple_container import AppleContainerEnvironment
from ..sandbox.resources import HostMount, SandboxSpec
from .cli_catalog import CliProvider
from .cli_quota import clear_quota_cache

logger = logging.getLogger(__name__)

GUEST_HOME = "/home/user"
_GUEST_PATH = f"{GUEST_HOME}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_MASTERS_DIR = "cli-logins"
_COPIES_DIR = "cli-login-copies"
_LOGIN_FIFO = "/tmp/skynet-login-input"

# A sign-in that nobody finishes stops after this time, so no VM waits forever.
LOGIN_SECONDS = 600.0
URL_WAIT_SECONDS = 15.0
_INSTALL_SECONDS = 300.0
_STATUS_SECONDS = 60.0
_LOGOUT_SECONDS = 30.0
_REFRESH_CALL_SECONDS = 240.0
_CODE_SECONDS = 15.0
# The helper VM outlives its longest command by this margin, then its idle process exits.
_VM_SLACK_SECONDS = 120.0
# Refresh a master this long before its access token expires. SKY-1211 trial 2 may tune it.
REFRESH_LEAD_SECONDS = 2 * 3600.0
REFRESH_CHECK_SECONDS = 300.0
# After a refresh fails, wait this long before a new try boots another helper VM.
REFRESH_RETRY_SECONDS = 1800.0
# Codex refreshes its tokens when ``last_refresh`` is older than about 8 days.
_CODEX_REFRESH_AGE_SECONDS = 8 * 86400.0
_MAX_CODE_LENGTH = 512
_MAX_OUTPUT_CHARS = 64_000

_ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
_URL = re.compile(r"https://[^\s\"'<>\x1b]+")
_DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")
_CODEX_FILE_STORE = (
    "mkdir -p ~/.codex && { grep -qs cli_auth_credentials_store ~/.codex/config.toml"
    " || echo 'cli_auth_credentials_store = \"file\"' >> ~/.codex/config.toml; }"
)


@dataclass(frozen=True)
class _Vendor:
    """Hold one vendor CLI's binary, commands and allowed hosts."""

    binary: str
    install: str
    install_hosts: tuple[str, ...]
    login: str
    login_hosts: tuple[str, ...]
    status: str
    logout: str
    refresh: str


# Sign-in hosts are the vendors' OAuth and API hosts; the manual Mac check in
# the PR confirms them. ``status`` exits 0 only when the CLI is signed in.
VENDORS: dict[CliProvider, _Vendor] = {
    "claude": _Vendor(
        binary="claude",
        install="curl -fsSL https://claude.ai/install.sh | bash",
        install_hosts=("claude.ai", "downloads.claude.ai"),
        login="claude auth login --claudeai",
        login_hosts=("claude.ai", "platform.claude.com", "console.anthropic.com", "api.anthropic.com"),
        status="claude auth status | grep -q '\"loggedIn\": true'",
        logout="claude auth logout",
        refresh="claude -p 'Reply with the single word OK.' --model haiku",
    ),
    "codex": _Vendor(
        binary="codex",
        install="curl -fsSL https://chatgpt.com/codex/install.sh | sh",
        install_hosts=("chatgpt.com", "releases.openai.com"),
        login=f"{_CODEX_FILE_STORE} && codex login --device-auth",
        login_hosts=("auth.openai.com", "chatgpt.com", "api.openai.com"),
        status="codex login status",
        logout="codex logout",
        refresh="codex exec --skip-git-repo-check --ephemeral 'Reply with the single word OK.'",
    ),
    "antigravity": _Vendor(
        binary="agy",
        install="curl -fsSL https://antigravity.google/cli/install.sh | bash",
        install_hosts=(
            "antigravity.google",
            "antigravity-cli-auto-updater-974169037036.us-central1.run.app",
            "storage.googleapis.com",
        ),
        login="agy login --no-browser",
        login_hosts=(
            "accounts.google.com",
            "oauth2.googleapis.com",
            "www.googleapis.com",
            "cloudcode-pa.googleapis.com",
        ),
        status="agy login --status",
        # agy has no logout command. Its ACP server has a ``logout`` method;
        # the status check after it decides the result.
        logout=(
            "{ printf '%s\\n' "
            '\'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}\' '
            '\'{"jsonrpc":"2.0","id":3,"method":"logout","params":{}}\'; sleep 10; } | timeout 15 agy acp'
        ),
        refresh="",
    ),
}

# The provider class; tests swap it for a fake with the same async interface.
environment_factory: Callable[..., Any] = AppleContainerEnvironment

_locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}
_refresh_failed_at: dict[str, float] = {}
_logins: dict[str, dict[str, Any]] = {}
_refresher: asyncio.Task[None] | None = None


class LoginFolderError(Exception):
    """Raise when a helper VM cannot start or the Mac app has no Apple container image."""


def _lock(cli: CliProvider) -> asyncio.Lock:
    """Return the vendor's lock, made on first use on the running loop.

    The sync functions of this module run on the ``sync_bridge`` loop, so
    async callers (``run_copy``, ``refresh_if_due``) must run there too.

    Args:
        cli: The vendor CLI.

    Returns:
        The one lock that orders every change to this vendor's master folder.

    Raises:
        LoginFolderError: The caller runs on another event loop than the lock's.
    """
    loop = asyncio.get_running_loop()
    entry = _locks.get(cli)
    if entry is None:
        entry = _locks[cli] = (loop, asyncio.Lock())
    if entry[0] is not loop:
        # An asyncio.Lock that another loop waits on fails late and obscurely; fail at once instead.
        raise LoginFolderError("CLI login folders work only on the sandbox bridge loop.")
    return entry[1]


def _private_dir(path: Path) -> Path:
    """Make ``path`` and set it to mode 0700.

    Args:
        path: The folder to make.

    Returns:
        The same path.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def master_dir(cli: CliProvider, settings: Settings) -> Path:
    """Return the vendor's master login folder, and make it with mode 0700.

    Args:
        cli: The vendor CLI.
        settings: Settings with ``local_state_dir``.

    Returns:
        ``<local_state_dir>/cli-logins/<cli>``.

    Raises:
        LoginFolderError: ``local_state_dir`` is not set.
    """
    if not settings.local_state_dir:
        raise LoginFolderError("The Mac app has no local state folder.")
    return _private_dir(_private_dir(Path(settings.local_state_dir) / _MASTERS_DIR) / cli)


def uses_login_folder(cli: CliProvider, settings: Settings) -> bool:
    """Return True when sign-in and sign-out for ``cli`` go to its login folder.

    That is when the Mac app uses Apple container VMs and the CLI is installed
    in its login folder. Until the setup step installs it, the host CLI path
    stays, so the current sign-in keeps working.

    Args:
        cli: The vendor CLI.
        settings: Settings with the provider and state folder.

    Returns:
        Whether the helper VM path applies.
    """
    if settings.local_sandbox_provider != "apple_container" or not settings.local_state_dir or cli not in VENDORS:
        return False
    return _has_binary(Path(settings.local_state_dir) / _MASTERS_DIR / cli, cli)


def is_installed(cli: CliProvider, settings: Settings) -> bool:
    """Return True when the CLI's binary is in the master folder.

    Args:
        cli: The vendor CLI.
        settings: Settings with ``local_state_dir``.

    Returns:
        Whether ``.local/bin/<binary>`` exists in the master folder.
    """
    return _has_binary(master_dir(cli, settings), cli)


def _has_binary(home: Path, cli: CliProvider) -> bool:
    """Return True when ``.local/bin/<binary>`` is in a login folder.

    Args:
        home: The login folder.
        cli: The vendor CLI.

    Returns:
        Whether the binary entry exists.
    """
    # The installers make an absolute symlink to /home/user/..., which only resolves
    # inside the VM, so the host must not follow it.
    return os.path.lexists(home / ".local" / "bin" / VENDORS[cli].binary)


def _helper(cli: CliProvider, settings: Settings, home: Path, hosts: tuple[str, ...], seconds: float) -> Any:
    """Build a helper VM that mounts ``home`` at ``/home/user`` and reaches only ``hosts``.

    Args:
        cli: The vendor CLI, for the VM name.
        settings: Settings with the Apple container image and CLI.
        home: The host folder to mount as the CLI's home.
        hosts: The hosts that egress may reach on port 443; empty means no network.
        seconds: The longest command time; the VM lives a little longer.

    Returns:
        The unstarted environment.

    Raises:
        LoginFolderError: The Mac app does not use Apple container VMs, has no
            image, or the spec is not valid.
    """
    if settings.local_sandbox_provider != "apple_container" or not settings.local_sandbox_image:
        raise LoginFolderError("CLI sign-in needs the Mac app's Apple container image.")
    try:
        spec = SandboxSpec(
            lifetime_seconds=seconds + _VM_SLACK_SECONDS,
            env={"HOME": GUEST_HOME, "PATH": _GUEST_PATH, "TERM": "xterm-256color"},
            name=f"skynet-cli-{cli}-{uuid.uuid4().hex[:8]}",
            network_disabled=not hosts,
            allowed_hosts=hosts,
            mounts=(HostMount(str(home), GUEST_HOME),),
        )
        return environment_factory(spec, image=settings.local_sandbox_image, container_bin=settings.container_bin)
    except SandboxSpecError as error:
        # For example a state folder path with ":" or ",", which the -v argument cannot carry.
        raise LoginFolderError(f"The {cli} helper VM spec is not valid.") from error


async def _run_once(
    cli: CliProvider, settings: Settings, home: Path, hosts: tuple[str, ...], command: str, seconds: float
) -> bool:
    """Run one command as root in a new helper VM, then remove the VM. The output is dropped.

    The caller holds the vendor lock.

    Args:
        cli: The vendor CLI.
        settings: Settings with the Apple container image and CLI.
        home: The host folder to mount as the CLI's home.
        hosts: The hosts that egress may reach.
        command: The shell command.
        seconds: The command's time limit.

    Returns:
        True when the command exits 0 in time.

    Raises:
        LoginFolderError: The VM cannot start, or the Mac app has no image.
    """
    environment = _helper(cli, settings, home, hosts, seconds)
    try:
        await environment.start()
    except BaseException as error:
        # A cancel during the readiness probe would otherwise leave a VM with no network running.
        await environment.stop()
        if isinstance(error, SandboxError):
            raise LoginFolderError(f"The {cli} helper VM did not start.") from error
        raise
    try:
        # Output can hold account details; only the exit code leaves the VM.
        result = await environment.exec(command, cwd=GUEST_HOME, timeout_sec=seconds, sudo=True)
    except SandboxError:
        logger.warning("The %s helper VM command failed to run.", cli)
        return False
    finally:
        await environment.stop()
    return result.ok


async def _signed_in(cli: CliProvider, settings: Settings) -> bool:
    """Run the CLI's status command in a helper VM with no network. The caller holds the lock.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        True when the CLI reports a login.
    """
    command = f"{VENDORS[cli].status} >/dev/null 2>&1"
    return await _run_once(cli, settings, master_dir(cli, settings), (), command, _STATUS_SECONDS)


async def _login_state(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Return the vendor's state; see ``login_state``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``.
    """
    running = _logins.get(cli)
    if running is not None and not running["task"].done():
        return {"status": "signing_in"}
    async with _lock(cli):
        if not is_installed(cli, settings):
            return {"status": "not_installed"}
        return {"status": "signed_in" if await _signed_in(cli, settings) else "signed_out"}


def login_state(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Report whether the CLI is installed in its folder, and signed in.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``: ``not_installed``, ``signed_out``, ``signed_in``,
        ``signing_in`` while a sign-in runs, or ``error`` when no helper VM starts.
    """
    try:
        ensure_refresher(settings)
        return sync_bridge.run(_login_state, cli, settings)
    except LoginFolderError:
        return {"status": "error"}


async def _install(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Install the CLI into its master folder; see ``install_cli``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``.
    """
    vendor = VENDORS[cli]
    async with _lock(cli):
        home = master_dir(cli, settings)
        command = f"{vendor.install} >/dev/null 2>&1"
        ok = await _run_once(cli, settings, home, vendor.install_hosts, command, _INSTALL_SECONDS)
        installed = ok and is_installed(cli, settings)
    if not installed:
        logger.warning("The %s CLI install in its helper VM failed.", cli)
    return {"status": "installed" if installed else "error"}


def install_cli(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Install the CLI into its master folder in a helper VM that reaches only the installer hosts.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``: ``installed``, or ``error``.
    """
    try:
        return sync_bridge.run(_install, cli, settings)
    except LoginFolderError:
        return {"status": "error"}


def _login_sink(state: dict[str, Any]) -> Callable[[str, str], None]:
    """Return an output sink that finds the sign-in URL and the Codex device code.

    The sink keeps a bounded text buffer in memory only; nothing is logged.

    Args:
        state: Gets ``url`` and ``user_code``; ``found`` is set when the URL is known.

    Returns:
        The ``on_output`` callable for the sign-in command.
    """

    def sink(_stream: str, text: str) -> None:
        """Add ``text`` to the buffer and look for the URL and code."""
        state["output"] = (state["output"] + text)[-_MAX_OUTPUT_CHARS:]
        clean = _ANSI.sub("", state["output"]).replace("\r", "")
        if state["url"] is None:
            match = _URL.search(clean)
            # A URL at the very end may still be arriving.
            if match and match.end() < len(clean):
                state["url"] = match.group(0)
        if state["url"] is not None and state["user_code"] is None and state["cli"] == "codex":
            code = _DEVICE_CODE.search(clean.split(state["url"], 1)[-1])
            if code:
                state["user_code"] = code.group(0)
        if state["url"] is not None and (state["cli"] != "codex" or state["user_code"] is not None):
            state["found"].set()

    return sink


async def _login_session(cli: CliProvider, settings: Settings, state: dict[str, Any]) -> None:
    """Run the CLI's sign-in in a helper VM, holding the vendor lock for the whole sign-in.

    The CLI runs under ``script`` so it gets a terminal. Its input comes from
    a FIFO that ``submit_login_code`` writes, so a pasted code never appears
    in a command line.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        state: The sign-in's shared state; see ``_start_login``.
    """
    vendor = VENDORS[cli]
    try:
        async with _lock(cli):
            if not is_installed(cli, settings):
                return
            environment = _helper(cli, settings, master_dir(cli, settings), vendor.login_hosts, LOGIN_SECONDS)
            try:
                await environment.start()
                state["environment"] = environment
                inner = f"stty cols 2000 rows 50; {vendor.login}"
                command = (
                    f"rm -f {_LOGIN_FIFO} && mkfifo -m 600 {_LOGIN_FIFO} && exec 3<>{_LOGIN_FIFO} && "
                    f"script -qfec {_shell_quote(inner)} /dev/null <&3"
                )
                await environment.exec(
                    command, cwd=GUEST_HOME, timeout_sec=LOGIN_SECONDS, on_output=_login_sink(state), sudo=True
                )
            except SandboxError:
                logger.warning("The %s sign-in helper VM failed.", cli)
            finally:
                state["environment"] = None
                await environment.stop()
    except LoginFolderError:
        logger.warning("The %s sign-in has no helper VM.", cli)
    finally:
        state["output"] = ""
        state["found"].set()
        clear_quota_cache()


def _shell_quote(text: str) -> str:
    """Quote ``text`` as one POSIX shell word.

    Args:
        text: Any text.

    Returns:
        The quoted word.
    """
    return "'" + text.replace("'", "'\\''") + "'"


def _started(state: dict[str, Any]) -> dict[str, Any]:
    """Return the answer for a sign-in that runs.

    Args:
        state: The sign-in's ``url``, ``user_code`` and ``ends`` (monotonic stop time).

    Returns:
        ``{status, url, user_code, seconds_left}`` with ``status`` ``started``.
    """
    return {
        "status": "started",
        "url": state["url"],
        "user_code": state["user_code"],
        "seconds_left": max(0.0, state["ends"] - time.monotonic()),
    }


_ERROR: dict[str, Any] = {"status": "error", "url": None, "user_code": None, "seconds_left": None}


async def _start_login(cli: CliProvider, settings: Settings, url_wait: float) -> dict[str, Any]:
    """Start the sign-in session task, or return the one that runs; see ``start_login``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        url_wait: How long to wait for the URL.

    Returns:
        The ``start_login`` answer.
    """
    running = _logins.get(cli)
    if running is not None and not running["task"].done():
        return _started(running)
    state: dict[str, Any] = {
        "cli": cli,
        "url": None,
        "user_code": None,
        "output": "",
        "environment": None,
        "ends": time.monotonic() + LOGIN_SECONDS,
        "found": asyncio.Event(),
    }
    state["task"] = asyncio.get_running_loop().create_task(_login_session(cli, settings, state))
    _logins[cli] = state
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(url_wait):
            await state["found"].wait()
    if state["url"] is None and state["task"].done():
        return dict(_ERROR)
    return _started(state)


def start_login(cli: CliProvider, settings: Settings, *, url_wait: float = URL_WAIT_SECONDS) -> dict[str, Any]:
    """Start the CLI's sign-in in a helper VM on its master folder, or return the one that runs.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        url_wait: How long to wait for the CLI to print its sign-in URL.

    Returns:
        ``{status, url, user_code, seconds_left}``. ``status`` is ``started``
        while the sign-in runs, or ``error`` when the CLI is not installed,
        no VM starts, or the sign-in ended with no URL. ``user_code`` is the
        Codex device code to enter on the page, else ``None``.
    """
    if cli not in VENDORS:
        return dict(_ERROR)
    ensure_refresher(settings)
    return sync_bridge.run(_start_login, cli, settings, url_wait)


async def _submit_code(cli: CliProvider, code: str) -> dict[str, str]:
    """Write ``code`` into the running sign-in's input; see ``submit_login_code``.

    Args:
        cli: The vendor CLI.
        code: The checked code.

    Returns:
        ``{status}``.
    """
    running = _logins.get(cli)
    environment = running["environment"] if running is not None and not running["task"].done() else None
    if environment is None:
        return {"status": "error"}
    try:
        # The code goes in the command's environment, which the provider
        # sends on stdin, so it is never in a command line or a log.
        result = await environment.exec(
            f'printf "%s\\r" "$SKYNET_LOGIN_CODE" > {_LOGIN_FIFO}',
            env={"SKYNET_LOGIN_CODE": code},
            timeout_sec=_CODE_SECONDS,
            sudo=True,
        )
    except SandboxError:
        return {"status": "error"}
    return {"status": "sent" if result.ok else "error"}


def submit_login_code(cli: CliProvider, code: str) -> dict[str, str]:
    """Send the code that the vendor's page shows to the running sign-in (Claude Code, Antigravity).

    Args:
        cli: The vendor CLI.
        code: The code that the user copied from the vendor's page.

    Returns:
        ``{status}``: ``sent``, or ``error`` when no sign-in runs or the code is not one line of text.
    """
    code = code.strip()
    if cli not in VENDORS or not code or len(code) > _MAX_CODE_LENGTH or not code.isprintable():
        return {"status": "error"}
    return sync_bridge.run(_submit_code, cli, code)


async def _stop_login(cli: CliProvider) -> None:
    """Cancel a running sign-in and wait until its helper VM stops.

    Args:
        cli: The vendor CLI.
    """
    running = _logins.pop(cli, None)
    if running is not None and not running["task"].done():
        # A sign-in still alive after a sign-out or delete could save new credentials.
        running["task"].cancel()
        # wait() does not raise the task's CancelledError, so a cancel of this caller still raises.
        await asyncio.wait({running["task"]})


async def _sign_out(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Stop a running sign-in, then sign the CLI out; see ``sign_out``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``.
    """
    await _stop_login(cli)
    vendor = VENDORS[cli]
    try:
        async with _lock(cli):
            if not is_installed(cli, settings):
                return {"status": "signed_out"}
            home = master_dir(cli, settings)
            await _run_once(
                cli, settings, home, vendor.login_hosts, f"{vendor.logout} >/dev/null 2>&1", _LOGOUT_SECONDS
            )
            signed_in = await _signed_in(cli, settings)
    finally:
        clear_quota_cache()
    return {"status": "error" if signed_in else "signed_out"}


def sign_out(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Sign the CLI out in a helper VM on its master folder, and stop a running sign-in.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``: ``signed_out`` when the status check finds no login, else ``error``.
    """
    if cli not in VENDORS:
        return {"status": "error"}
    try:
        return sync_bridge.run(_sign_out, cli, settings)
    except LoginFolderError:
        return {"status": "error"}


async def _delete_folder(cli: CliProvider, settings: Settings) -> None:
    """Stop a running sign-in, then delete the master folder under the vendor's lock.

    Args:
        cli: The vendor CLI.
        settings: Settings with ``local_state_dir``.
    """
    await _stop_login(cli)
    async with _lock(cli):
        shutil.rmtree(master_dir(cli, settings))
    clear_quota_cache()


def delete_login_folder(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Delete the vendor's master folder: its CLI and its login, with no VM.

    Run copies that are open keep their own folder until their sandbox ends.

    Args:
        cli: The vendor CLI.
        settings: Settings with ``local_state_dir``.

    Returns:
        ``{status}``: ``not_installed`` when the folder is gone, else ``error``.
    """
    if cli not in VENDORS:
        return {"status": "error"}
    try:
        sync_bridge.run(_delete_folder, cli, settings)
    except (LoginFolderError, OSError):
        return {"status": "error"}
    return {"status": "not_installed"}


def _claude_expiry(home: Path) -> float | None:
    """Return when Claude Code's access token expires, from ``claudeAiOauth.expiresAt`` only.

    Args:
        home: A login folder.

    Returns:
        The expiry as Unix seconds, or ``None`` when the file or field is missing.
    """
    try:
        data = json.loads((home / ".claude" / ".credentials.json").read_text(encoding="utf-8"))
        value = data["claudeAiOauth"]["expiresAt"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value / 1000.0 if isinstance(value, int | float) and not isinstance(value, bool) else None


def _codex_expiry(home: Path) -> float | None:
    """Return when Codex next refreshes its tokens, from ``last_refresh`` only.

    Args:
        home: A login folder.

    Returns:
        ``last_refresh`` plus 8 days as Unix seconds, or ``None`` when the file or field is missing.
    """
    try:
        value = json.loads((home / ".codex" / "auth.json").read_text(encoding="utf-8"))["last_refresh"]
        stamp = datetime.fromisoformat(value)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.timestamp() + _CODEX_REFRESH_AGE_SECONDS


_EXPIRY_FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "claude": (".claude/.credentials.json", ("claudeAiOauth", "expiresAt")),
    "codex": (".codex/auth.json", ("last_refresh",)),
}
_FILE_ERRORS = (OSError, ValueError, KeyError, TypeError)

EXPIRY_READERS: dict[CliProvider, Callable[[Path], float | None]] = {
    "claude": _claude_expiry,
    "codex": _codex_expiry,
}


def _swap_expiry(cli: CliProvider, home: Path, value: Any, *, only_if: Any = None) -> Any:
    """Set only the vendor's expiry field to ``value``, and return the old value.

    Every other value stays as it is. The new file is written and synced
    beside the old one, keeps its mode, and replaces it in one rename, so a
    reader never sees a half-written file.

    Args:
        cli: ``claude`` or ``codex``.
        home: The master folder.
        value: The new expiry value.
        only_if: When set, change the field only while it still holds this value.

    Returns:
        The old value.

    Raises:
        OSError: The file cannot be read or written.
        ValueError: The file is not JSON.
        KeyError: The field is missing.
        TypeError: The file does not have the expected shape.
    """
    path, keys = _EXPIRY_FIELDS[cli]
    path = home / path
    data = json.loads(path.read_text(encoding="utf-8"))
    parent = data
    for key in keys[:-1]:
        parent = parent[key]
    old = parent[keys[-1]]
    if only_if is not None and old != only_if:
        return old
    parent[keys[-1]] = value
    temporary = path.with_name(f".{path.name}.skynet-{uuid.uuid4().hex}")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, path.stat().st_mode & 0o777)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return old


async def refresh_if_due(
    cli: CliProvider, settings: Settings, *, now: float | None = None, lead_seconds: float = REFRESH_LEAD_SECONDS
) -> bool:
    """Refresh the master's login in a helper VM when its token expires within ``lead_seconds``.

    A refresh that does not renew, or whose VM does not start, puts the old
    expiry back, so run copies never get a forced one, and the next try waits
    ``REFRESH_RETRY_SECONDS``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        now: The current Unix time; tests set it.
        lead_seconds: Refresh when the token expires sooner than this.

    Returns:
        True when a refresh ran and moved the expiry past ``now``.

    Raises:
        LoginFolderError: The caller is not on the bridge loop, or the state folder is not set.
    """
    reader = EXPIRY_READERS.get(cli)
    if reader is None:
        return False
    current = time.time() if now is None else now
    if current - _refresh_failed_at.get(cli, -math.inf) < REFRESH_RETRY_SECONDS:
        return False
    async with _lock(cli):
        home = master_dir(cli, settings)
        expiry = reader(home)
        if expiry is None or expiry - current > lead_seconds or not is_installed(cli, settings):
            return False
        past: Any = int((time.time() - 120) * 1000) if cli == "claude" else "2020-01-01T00:00:00Z"
        try:
            old = _swap_expiry(cli, home, past)
        except _FILE_ERRORS:
            return False
        command = f"cd /tmp && {VENDORS[cli].refresh} </dev/null >/dev/null 2>&1"
        try:
            await _run_once(cli, settings, home, VENDORS[cli].login_hosts, command, _REFRESH_CALL_SECONDS)
        except LoginFolderError:
            # The token may still be valid for a while; a run copy must not fail for it.
            logger.warning("The %s refresh helper VM did not start.", cli)
        finally:
            after = reader(home)
            if after is None or after <= current:
                with contextlib.suppress(*_FILE_ERRORS):
                    _swap_expiry(cli, home, old, only_if=past)
    refreshed = after is not None and after > current
    if refreshed:
        _refresh_failed_at.pop(cli, None)
    else:
        _refresh_failed_at[cli] = current
        logger.warning("The %s login refresh did not renew the token.", cli)
    clear_quota_cache()
    return refreshed


async def _refresh_loop(settings: Settings) -> None:
    """Check every vendor's master on a fixed interval and refresh the ones that are due.

    Args:
        settings: Settings with the image and state folder.
    """
    while True:
        for cli in EXPIRY_READERS:
            try:
                await refresh_if_due(cli, settings)
            except Exception:
                # One failed check must not stop the loop; the next interval tries again.
                logger.warning("The %s login refresh check failed.", cli, exc_info=True)
        await asyncio.sleep(REFRESH_CHECK_SECONDS)


async def _ensure_refresher(settings: Settings) -> None:
    """Start the refresh loop on this loop once, and sweep copies of dead backends.

    Args:
        settings: Settings with the image and state folder.
    """
    global _refresher
    if _refresher is None or _refresher.done():
        sweep_copies(settings)
        _refresher = asyncio.get_running_loop().create_task(_refresh_loop(settings))


def ensure_refresher(settings: Settings) -> None:
    """Start the host refresher on the sandbox bridge loop, once per process.

    Args:
        settings: Settings with the image and state folder.
    """
    if settings.local_mode and settings.local_state_dir and settings.local_sandbox_provider == "apple_container":
        sync_bridge.run(_ensure_refresher, settings)


def _copy_tree(source: Path, target: Path) -> None:
    """Copy a login folder, with an APFS clone on macOS so the CLI binaries take no space.

    Args:
        source: The master folder.
        target: The new folder; it must not exist.
    """
    if platform.system() == "Darwin":
        # cp -c clones each file on APFS; -R keeps symlinks, -p keeps modes and times.
        subprocess.run(["/bin/cp", "-c", "-R", "-p", str(source), str(target)], check=True, capture_output=True)
    else:
        shutil.copytree(source, target, symlinks=True)


def sweep_copies(settings: Settings) -> int:
    """Delete run copies that a backend which no longer runs left behind.

    Args:
        settings: Settings with ``local_state_dir``.

    Returns:
        How many copies were deleted.
    """
    root = Path(settings.local_state_dir) / _COPIES_DIR
    removed = 0
    for path in root.glob("*-*-*") if root.is_dir() else ():
        pid = path.name.split("-")[-2]
        if pid.isdigit() and int(pid) != os.getpid() and not _alive(int(pid)):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


def _alive(pid: int) -> bool:
    """Return True when a process with ``pid`` runs.

    Args:
        pid: The process id.

    Returns:
        Whether the process exists.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextlib.asynccontextmanager
async def run_copy(cli: CliProvider, settings: Settings, *, lifetime_seconds: float = 0.0) -> AsyncGenerator[HostMount]:
    """Copy the master login into a private folder for one sandbox, and delete it at the end.

    The master is refreshed first when it is due, and the copy is made under
    the vendor lock, so it never catches a half-written refresh or sign-in.
    Call it on the ``sync_bridge`` loop, where the vendor locks live.

    The VM must not refresh its own copy: Claude Code rotates the refresh
    token, so a copy's refresh can end the master's login (SKY-1211). The
    host refreshes first when the token would expire inside the sandbox's
    lifetime plus ``REFRESH_LEAD_SECONDS``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        lifetime_seconds: How long the sandbox can run.

    Yields:
        The mount that puts the copy at ``/home/user`` in the run sandbox.
    """
    master = master_dir(cli, settings)
    await refresh_if_due(cli, settings, lead_seconds=lifetime_seconds + REFRESH_LEAD_SECONDS)
    root = _private_dir(Path(settings.local_state_dir) / _COPIES_DIR)
    target = root / f"{cli}-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        # The copy is complete before the sandbox mounts it, and nothing writes it again
        # from the host: a rewrite under a running VM's virtiofs mount can show it a
        # half-written file (SKY-1211). The copy never goes back to the master.
        async with _lock(cli):
            # A cancel must not stop the wait while cp still writes: the rmtree below
            # would race it and could leave a partial copy.
            copy = asyncio.ensure_future(asyncio.to_thread(_copy_tree, master, target))
            try:
                await asyncio.shield(copy)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await copy
                raise
        target.chmod(0o700)
        yield HostMount(str(target), GUEST_HOME)
    finally:
        await asyncio.to_thread(shutil.rmtree, target, True)
