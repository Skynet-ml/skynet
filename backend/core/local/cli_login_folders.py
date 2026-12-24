"""Keep each CLI's login in its own Mac folder, and run its sign-in in a helper VM (SKY-1215).

Each vendor CLI (Claude Code, Codex, Antigravity) gets one master folder,
``<local_state_dir>/cli-logins/<cli>``, mode 0700. It is the CLI's home
folder: the installer puts the CLI in ``.local/bin`` and the CLI keeps its
login there. Install, sign-in, sign-out, the state check and the Codex
refresh each run in a short-lived Apple container VM ("helper VM") that
mounts the master folder at ``/home/user`` through virtiofs. A helper VM's
egress is an allowlist of the vendor's hosts on port 443; the state-check
VM has no network. Claude is the exception for the state check and
sign-out: they run on the host, which checks only the token file's metadata
and deletes the token files. The host never copies host credentials or
Keychain items into a VM, and never logs a token.

The rule for every CLI is "static credential in, nothing comes back". No run
VM mounts the master: ``run_copy`` copies it into a per-sandbox folder (0700)
before the sandbox starts, never rewrites that copy while it is mounted,
never copies it back, and deletes it when the sandbox ends. No run VM gets a
credential whose refresh can end the login of another VM (SKY-1211):

- Claude Code signs in with ``claude setup-token``, a one-year token. The
  helper VM stores it in a 0600 file in the master, and a run VM gets it only
  as ``CLAUDE_CODE_OAUTH_TOKEN``, with no ``.credentials.json`` in its copy.
  Nothing refreshes it.
- Codex rotates its refresh token, so the host refreshes the master in a
  helper VM when ``last_refresh`` is older than 5 days, and ``run_copy``
  refuses a copy whose login would need a refresh inside the sandbox.
- Antigravity's refresh token does not rotate, so a run VM may refresh its
  own access token and the host does not refresh it.

One in-process ``asyncio.Lock`` per vendor orders every change to a master.
``flock`` over virtiofs does not lock across VMs, so the lock is on the host.
Helper VMs can write the master, so every host read or write in it follows
no symlink.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..async_tasks import log_failure
from ..config import Settings
from ..sandbox import sync_bridge
from ..sandbox.capabilities import SandboxSpecError
from ..sandbox.environment import ExecResult
from ..sandbox.errors import SandboxError
from ..sandbox.providers.apple_container import AppleContainerEnvironment
from ..sandbox.resources import HostMount, SandboxSpec
from .cli_catalog import CliProvider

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
# Codex links twice (.local/bin -> current -> releases/<version>); a loop of links stops here.
_MAX_BINARY_LINKS = 8
_LOGOUT_SECONDS = 30.0
_REFRESH_CALL_SECONDS = 240.0
_CODE_SECONDS = 15.0
# The helper VM outlives its longest command by this margin, then its idle process exits.
_VM_SLACK_SECONDS = 120.0
REFRESH_CHECK_SECONDS = 300.0
# After a refresh fails, wait this long before a new try boots another helper VM.
REFRESH_RETRY_SECONDS = 1800.0
# Even a login that cannot last a run waits this long between refresh VMs, so many run starts boot one.
_REFRESH_MIN_RETRY_SECONDS = 60.0
# Codex refreshes its tokens by itself when ``last_refresh`` is older than 8 days
# (codex-rs/login/src/auth/manager.rs). The host refreshes the master well before that.
_CODEX_SELF_REFRESH_AGE_SECONDS = 8 * 86400.0
CODEX_REFRESH_AGE_SECONDS = 5 * 86400.0
# Codex also refreshes within 5 minutes of the access token's end; a run copy keeps this
# much more life than its sandbox, so the run VM never refreshes.
COPY_MARGIN_SECONDS = 3600.0
# ``claude setup-token`` writes its one-year token here, in the master only.
CLAUDE_TOKEN_FILE = ".skynet/claude-oauth-token"
_CLAUDE_TOKEN_DAYS = 365
_MAX_CODE_LENGTH = 512
_MAX_OUTPUT_CHARS = 64_000
_MAX_LOGIN_FILE_BYTES = 1_000_000

_ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
_URL = re.compile(r"https://[^\s\"'<>\x1b]+")
_DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")
_CLAUDE_TOKEN_PATTERN = "sk-ant-[A-Za-z0-9_-]{20,}"
# The token line never reaches the output stream that the host reads: the VM masks
# it there and keeps it only in a 0600 file in the master, written whole and then renamed.
_CLAUDE_TOKEN_STEP = (
    "token=$(sed -E 's/\\x1b\\[[0-9;?]*[A-Za-z]//g' ~/.skynet/setup.log"
    f" | grep -oE '{_CLAUDE_TOKEN_PATTERN}' | tail -n 1); rm -f ~/.skynet/setup.log;"
    ' [ -n "$token" ] && printf %s "$token" > ~/.skynet/.token.tmp'
    f" && mv ~/.skynet/.token.tmp ~/{CLAUDE_TOKEN_FILE}"
)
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


# Sign-in hosts are the vendors' OAuth and API hosts. They are best guesses until a
# manual Mac sign-in confirms them. ``status`` exits 0 only when the CLI is signed in.
VENDORS: dict[CliProvider, _Vendor] = {
    "claude": _Vendor(
        binary="claude",
        install="curl -fsSL https://claude.ai/install.sh | bash",
        install_hosts=("claude.ai", "downloads.claude.ai"),
        login="claude setup-token",
        login_hosts=("claude.ai", "platform.claude.com", "console.anthropic.com", "api.anthropic.com"),
        # The host checks the token file; no VM, no command.
        status="",
        logout="",
        refresh="",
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
            "daily-cloudcode-pa.googleapis.com",
        ),
        status="",
        logout="agy logout",
        refresh="",
    ),
}

# Where agy saves its login. Its own status command verifies the token with
# Google, so it always fails in the offline status VM; the host checks the file.
# Newer agy releases write the ``-unified`` file; older ones wrote the first name.
_AGY_TOKEN_FILES = (
    ".gemini/antigravity-cli/antigravity-oauth-token-unified",
    ".gemini/antigravity-cli/antigravity-oauth-token",
)

# The provider class; tests swap it for a fake with the same async interface.
environment_factory: Callable[..., Any] = AppleContainerEnvironment

_locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}
_refresh_failed_at: dict[str, float] = {}
_logins: dict[str, dict[str, Any]] = {}
_refresher: asyncio.Task[None] | None = None
# Background VM removals of the usage reads; the set keeps each task alive until it ends.
_stopping: set[asyncio.Task[None]] = set()
# Called after each change to a master login. ``cli_quota`` adds its cache clear here,
# so it can import this module for its helper VM reads without an import cycle.
login_change_listeners: list[Callable[[], None]] = []


class LoginFolderError(Exception):
    """Raise when a login folder action cannot run, or a run must sign in again."""


def _login_changed() -> None:
    """Tell each listener in ``login_change_listeners`` that a master login changed."""
    for listener in login_change_listeners:
        listener()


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
    if entry is None or entry[0].is_closed():
        # sync_bridge.shutdown() closes the old loop; the next portal gets new locks.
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
    in its login folder. Otherwise sign-in and sign-out answer ``error``:
    no CLI runs on the host (SKY-1219).

    Args:
        cli: The vendor CLI.
        settings: Settings with the provider and state folder.

    Returns:
        Whether the login folder path applies.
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
        Whether ``.local/bin/<binary>`` leads to a program in the master folder.
    """
    return _has_binary(master_dir(cli, settings), cli)


def _open_parent(home: Path, relative: str) -> tuple[int, str]:
    """Open the folder that holds ``relative`` under ``home``, following no symlink.

    Helper VMs mount the master read-write, so a VM can plant a symlink at
    any path in it. The host opens each folder with ``O_NOFOLLOW``, so a link
    can never send a host read or write outside the master.

    Args:
        home: A login folder.
        relative: A ``/``-separated path under ``home``.

    Returns:
        An open descriptor of the parent folder, and the file name in it.

    Raises:
        OSError: A part is missing, or is a symlink or not a folder.
    """
    *folders, name = relative.split("/")
    descriptor = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for folder in folders:
            child = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor, name


def _open_regular(name: str, folder: int) -> int:
    """Open a small regular file for reading, following no symlink.

    A helper VM can plant a FIFO, a device or a huge file in the master; each
    would block or flood the bridge loop, so only a regular file of at most
    ``_MAX_LOGIN_FILE_BYTES`` opens.

    Args:
        name: The entry name in ``folder``.
        folder: An open folder descriptor.

    Returns:
        The open descriptor; the caller closes it.

    Raises:
        OSError: The entry is missing, a symlink, not a regular file, or too large.
    """
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_LOGIN_FILE_BYTES:
        os.close(descriptor)
        raise OSError(f"The login file {name} is not a small regular file.")
    return descriptor


def _read_in(home: Path, relative: str) -> str:
    """Read a text file under ``home``, following no symlink.

    Args:
        home: A login folder.
        relative: A ``/``-separated path under ``home``.

    Returns:
        The file text.

    Raises:
        OSError: The file is missing, not a small regular file, or a part of its path is a symlink.
    """
    parent, name = _open_parent(home, relative)
    try:
        descriptor = _open_regular(name, parent)
    finally:
        os.close(parent)
    with os.fdopen(descriptor, encoding="utf-8") as handle:
        return handle.read(_MAX_LOGIN_FILE_BYTES)


def _unlink_in(home: Path, relative: str) -> None:
    """Delete one entry under ``home`` if it is there, following no symlink.

    A symlink at ``relative`` is deleted itself; a symlink in a parent folder
    stops the walk, so nothing outside ``home`` is deleted.

    Args:
        home: A login folder.
        relative: A ``/``-separated path under ``home``.

    Raises:
        OSError: The entry is a folder, or cannot be deleted.
    """
    try:
        parent, name = _open_parent(home, relative)
    except (FileNotFoundError, NotADirectoryError):
        return
    try:
        os.unlink(name, dir_fd=parent)
    except FileNotFoundError:
        pass
    finally:
        os.close(parent)


def _claude_token_time(home: Path) -> float | None:
    """Return when ``claude setup-token`` stored the token, and keep the file at mode 0600.

    Only the file's metadata is read, not the token.

    Args:
        home: A login folder.

    Returns:
        The file's modification time as Unix seconds, or ``None`` when there is
        no token file, it is empty or not a regular file, or a part of its path
        is a symlink.
    """
    try:
        parent, name = _open_parent(home, CLAUDE_TOKEN_FILE)
    except OSError:
        return None
    try:
        descriptor = _open_regular(name, parent)
    except OSError:
        return None
    finally:
        os.close(parent)
    try:
        with contextlib.suppress(OSError):
            os.fchmod(descriptor, 0o600)
        info = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    return info.st_mtime if info.st_size > 0 else None


def _claude_token(home: Path) -> str:
    """Read the setup-token for one run VM's environment. Never log the result.

    Args:
        home: The master folder.

    Returns:
        The token.

    Raises:
        LoginFolderError: There is no token, so the user must sign in again.
    """
    try:
        token = _read_in(home, CLAUDE_TOKEN_FILE).strip()
    except OSError:
        token = ""
    if not token:
        raise LoginFolderError("Sign in to Claude Code again: its login folder has no token.")
    return token


def claude_login_token(settings: Settings) -> str | None:
    """Return the setup-token of the Claude Code account signed in to Skynet. Never log the result.

    A host chat turn uses it, so the chat runs on the same account that the
    plan-use read reports, not on the Mac's own Claude Code sign-in.

    Args:
        settings: Settings with the provider and state folder.

    Returns:
        The token, or ``None`` when the login folder does not apply or has no token.
    """
    if not uses_login_folder("claude", settings):
        return None
    try:
        return _claude_token(master_dir("claude", settings))
    except LoginFolderError:
        return None


def _lstat_in(home: Path, parts: list[str], name: str) -> os.stat_result:
    """Stat one entry under ``home`` itself, following no symlink.

    Args:
        home: A login folder.
        parts: The resolved folder names from ``home`` to the entry's parent.
        name: The entry name.

    Returns:
        The entry's metadata; a link reports itself, not its target.

    Raises:
        OSError: The entry or a folder on its path is missing, or a folder is a symlink.
    """
    parent, name = _open_parent(home, "/".join([*parts, name]))
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    finally:
        os.close(parent)


def _readlink_in(home: Path, parts: list[str], name: str) -> str:
    """Read one symlink's target under ``home``, following no symlink on the way.

    Args:
        home: A login folder.
        parts: The resolved folder names from ``home`` to the link's parent.
        name: The link name.

    Returns:
        The link target text.

    Raises:
        OSError: The link or a folder on its path is missing, or a folder is a symlink.
    """
    parent, name = _open_parent(home, "/".join([*parts, name]))
    try:
        return os.readlink(name, dir_fd=parent)
    finally:
        os.close(parent)


def _has_binary(home: Path, cli: CliProvider) -> bool:
    """Return True when ``.local/bin/<binary>`` in a login folder leads to a program.

    The links resolve as the VM sees them, inside ``home`` only. The end must
    be a non-empty regular file with an execute bit. A dangling link, an empty
    file or a link out of the home does not count, so the user can install again.

    Args:
        home: The login folder.
        cli: The vendor CLI.

    Returns:
        Whether the binary entry leads to a program in the login folder.
    """
    # The installers make absolute symlinks to /home/user/..., which only resolve
    # inside the VM, so the host maps them to ``home`` and walks each part with no follow.
    pending = [".local", "bin", VENDORS[cli].binary]
    parts: list[str] = []
    links = 0
    # None stands for a folder whose stat is not kept: home, or a parent after "..".
    info: os.stat_result | None = None
    try:
        while pending:
            name = pending.pop(0)
            if name in ("", ".", ".."):
                # In the VM "file/", "file/." and "file/.." fail with ENOTDIR.
                if info is not None and not stat.S_ISDIR(info.st_mode):
                    return False
                if name == "..":
                    if not parts:
                        return False
                    parts.pop()
                    info = None
                continue
            entry = _lstat_in(home, parts, name)
            if stat.S_ISLNK(entry.st_mode):
                links += 1
                if links > _MAX_BINARY_LINKS:
                    return False
                target = _readlink_in(home, parts, name)
                if target.startswith("/"):
                    if target != GUEST_HOME and not target.startswith(f"{GUEST_HOME}/"):
                        return False
                    parts = []
                    info = None
                    target = target[len(GUEST_HOME) :]
                pending = target.split("/") + pending
                continue
            parts.append(name)
            info = entry
    except OSError:
        return False
    return (
        info is not None
        and stat.S_ISREG(info.st_mode)
        and info.st_size > 0
        and bool(info.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    )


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
        LoginFolderError: The VM cannot start, or ``_helper`` cannot build it.
    """
    # Output can hold account details; only the exit code leaves this function.
    result = await _exec_once(cli, settings, home, hosts, command, seconds)
    return result is not None and result.ok


async def _exec_once(
    cli: CliProvider,
    settings: Settings,
    home: Path,
    hosts: tuple[str, ...],
    command: str,
    seconds: float,
    env: dict[str, str] | None = None,
    *,
    stop_later: bool = False,
) -> ExecResult | None:
    """Run one command as root in a new helper VM, then remove the VM. The caller holds the vendor lock.

    Args:
        cli: The vendor CLI.
        settings: Settings with the Apple container image and CLI.
        home: The host folder to mount as the CLI's home.
        hosts: The hosts that egress may reach.
        command: The shell command.
        seconds: The command's time limit.
        env: Extra environment for the command. The provider sends it on stdin, never in a command line.
        stop_later: Return the result at once and remove the VM in a background task.

    Returns:
        The command's result, or ``None`` when the command could not run in the VM.

    Raises:
        LoginFolderError: The VM cannot start, or ``_helper`` cannot build it.
    """
    environment = _helper(cli, settings, home, hosts, seconds)
    try:
        await environment.start()
    except BaseException as error:
        # A cancel during the readiness probe would otherwise leave the VM running.
        await environment.stop()
        if isinstance(error, SandboxError):
            raise LoginFolderError(f"The {cli} helper VM did not start.") from error
        raise
    try:
        result = await environment.exec(command, cwd=GUEST_HOME, env=env, timeout_sec=seconds, sudo=True)
    except BaseException as error:
        await environment.stop()
        if isinstance(error, SandboxError):
            logger.warning("The %s helper VM command failed to run.", cli)
            return None
        raise
    if stop_later:
        # The command ended, so nothing writes the master any more; the 1-4 s
        # VM removal need not hold the vendor lock or the caller.
        task = asyncio.get_running_loop().create_task(environment.stop())
        _stopping.add(task)
        task.add_done_callback(_stopping.discard)
        task.add_done_callback(log_failure)
    else:
        await environment.stop()
    return result


async def _signed_in(cli: CliProvider, settings: Settings) -> bool:
    """Check the CLI's login in its master folder. The caller holds the lock.

    For Claude Code and Antigravity, the host checks the token file. Codex runs
    its status command in a helper VM with no network.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        True when the status command exits 0. For the others, when a non-empty token file is there.

    Raises:
        LoginFolderError: The state folder is not set, or the status VM cannot start.
    """
    if cli == "claude":
        return _claude_token_time(master_dir(cli, settings)) is not None
    if cli == "antigravity":
        for relative in _AGY_TOKEN_FILES:
            with contextlib.suppress(OSError, ValueError):
                if _read_in(master_dir(cli, settings), relative).strip():
                    return True
        return False
    command = f"{VENDORS[cli].status} >/dev/null 2>&1"
    return await _run_once(cli, settings, master_dir(cli, settings), (), command, _STATUS_SECONDS)


async def _login_state(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Return the vendor's state; see ``login_state``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``, and ``expires_at`` for a Claude Code token.
    """
    running = _logins.get(cli)
    if running is not None and not running["task"].done():
        return {"status": "signing_in"}
    async with _lock(cli):
        if not is_installed(cli, settings):
            return {"status": "not_installed"}
        if cli == "claude":
            made = _claude_token_time(master_dir(cli, settings))
            if made is None:
                return {"status": "signed_out"}
            # The token itself is opaque; its end is one year after setup-token wrote it.
            ends = datetime.fromtimestamp(made, UTC) + timedelta(days=_CLAUDE_TOKEN_DAYS)
            return {"status": "signed_in", "expires_at": ends.isoformat()}
        return {"status": "signed_in" if await _signed_in(cli, settings) else "signed_out"}


def login_state(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Report whether the CLI is installed in its folder, and signed in.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``: ``not_installed``, ``signed_out``, ``signed_in``,
        ``signing_in`` while a sign-in runs, or ``error`` when the check cannot run,
        for example when no helper VM starts.
        A Claude Code login also has ``expires_at``, an ISO time about one year
        after the sign-in.
    """
    try:
        ensure_refresher(settings)
        return sync_bridge.run(_login_state, cli, settings)
    except LoginFolderError:
        return {"status": "error"}


async def _read_with_login(
    cli: CliProvider, settings: Settings, command: str, seconds: float, env: dict[str, str] | None
) -> ExecResult | None:
    """Run a read command on the master login; see ``read_with_login``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        command: The shell command.
        seconds: The command's time limit.
        env: Extra environment for the command.

    Returns:
        The command's result, or ``None`` when it could not run or another action holds the master.

    Raises:
        LoginFolderError: There is no Claude token, or the helper VM cannot start.
    """
    lock = _lock(cli)
    if lock.locked():
        # A sign-in holds the lock for up to 10 minutes; the usage bars must not wait for it.
        return None
    async with lock:
        home = master_dir(cli, settings)
        extra = dict(env or {})
        if cli == "claude":
            # The same static token a run VM gets; Claude Code never refreshes it.
            extra["CLAUDE_CODE_OAUTH_TOKEN"] = _claude_token(home)
        return await _exec_once(cli, settings, home, VENDORS[cli].login_hosts, command, seconds, extra, stop_later=True)


def read_with_login(
    cli: CliProvider, settings: Settings, command: str, *, seconds: float, env: dict[str, str] | None = None
) -> ExecResult | None:
    """Run one read command on the CLI's master login in a helper VM that reaches only the sign-in hosts.

    The Settings usage bars use it, so no host CLI runs (SKY-1219). The VM
    mounts the master, so the CLI can refresh its own login there under the
    vendor lock. Claude Code gets its setup-token only as an environment
    variable that the provider sends on stdin. The caller must not log the output.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        command: The shell command.
        seconds: The command's time limit.
        env: Extra environment for the command, sent on stdin.

    Returns:
        The command's result, or ``None`` when the CLI is not in its login
        folder or the command could not run.

    Raises:
        LoginFolderError: Claude Code has no token, so the user must sign in again.
    """
    if not uses_login_folder(cli, settings):
        return None
    if cli == "claude" and _claude_token_time(master_dir(cli, settings)) is None:
        raise LoginFolderError("Sign in to Claude Code again: its login folder has no token.")
    try:
        return sync_bridge.run(_read_with_login, cli, settings, command, seconds, env)
    except LoginFolderError:
        logger.warning("The %s read in its helper VM did not run.", cli)
        return None


def read_login_file(cli: CliProvider, settings: Settings, relative: str) -> str | None:
    """Read one text file in the CLI's master login folder, following no symlink.

    Args:
        cli: The vendor CLI.
        settings: Settings with the state folder.
        relative: A ``/``-separated path under the master folder.

    Returns:
        The file text, or ``None`` when the CLI is not in its login folder or the file cannot be read.
    """
    if not uses_login_folder(cli, settings):
        return None
    try:
        return _read_in(master_dir(cli, settings), relative)
    except (OSError, LoginFolderError):
        return None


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


def _log_sign_in_error(cli: CliProvider, output: str) -> None:
    """Log the last error line of a finished sign-in, so a failed one can be explained.

    Only agy's ``Error:`` lines are logged: the rest of the output can hold the code or a token.
    An error line can echo either, so long unbroken runs are masked.

    Args:
        cli: The vendor CLI.
        output: The sign-in command's buffered output.
    """
    if cli != "antigravity":
        return
    errors = [line.strip() for line in _ANSI.sub("", output).splitlines() if line.strip().startswith("Error:")]
    if errors:
        logger.warning("The %s sign-in ended with: %s", cli, re.sub(r"[\w+/=%#-]{24,}", "***", errors[-1])[:300])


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
                result = await environment.exec(
                    _login_command(cli),
                    cwd=GUEST_HOME,
                    timeout_sec=LOGIN_SECONDS,
                    on_output=_login_sink(state),
                    sudo=True,
                )
                # The exit code says that this sign-in worked. A login check would not: an older
                # login that is still valid also passes it after a failed sign-in.
                if result.ok and state["on_signed_in"] is not None:
                    state["on_signed_in"]()
            except SandboxError:
                logger.warning("The %s sign-in helper VM failed.", cli)
            finally:
                _log_sign_in_error(cli, state["output"])
                state["environment"] = None
                await environment.stop()
    except LoginFolderError:
        logger.warning("The %s sign-in has no helper VM.", cli)
    finally:
        state["output"] = ""
        state["found"].set()
        _login_changed()


def _login_command(cli: CliProvider) -> str:
    """Return the shell command that runs the CLI's sign-in in a terminal fed from the FIFO.

    For Claude Code, ``script`` also records the session in a 0600 file. The
    stream that reaches the host has the token masked, and the step after the
    sign-in moves the token from the record into ``CLAUDE_TOKEN_FILE``.

    Args:
        cli: The vendor CLI.

    Returns:
        The command.
    """
    inner = _shell_quote(f"stty cols 2000 rows 50; {VENDORS[cli].login}")
    fifo = f"rm -f {_LOGIN_FIFO} && mkfifo -m 600 {_LOGIN_FIFO} && exec 3<>{_LOGIN_FIFO}"
    if cli != "claude":
        return f"{fifo} && script -qfec {inner} /dev/null <&3"
    return (
        f"umask 077 && mkdir -p ~/.skynet && {fifo} && "
        f"script -qfec {inner} ~/.skynet/setup.log <&3 | sed -u -E 's/{_CLAUDE_TOKEN_PATTERN}/[token]/g'; "
        f"{_CLAUDE_TOKEN_STEP}"
    )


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


async def _start_login(
    cli: CliProvider, settings: Settings, url_wait: float, on_signed_in: Callable[[], object] | None
) -> dict[str, Any]:
    """Start the sign-in session task, or return the one that runs; see ``start_login``.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        url_wait: How long to wait for the URL.
        on_signed_in: Called when the sign-in worked; see ``start_login``.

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
        "on_signed_in": on_signed_in,
    }
    state["task"] = asyncio.get_running_loop().create_task(_login_session(cli, settings, state))
    _logins[cli] = state
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(url_wait):
            await state["found"].wait()
    if state["url"] is None and state["task"].done():
        return dict(_ERROR)
    return _started(state)


def start_login(
    cli: CliProvider,
    settings: Settings,
    *,
    url_wait: float = URL_WAIT_SECONDS,
    on_signed_in: Callable[[], object] | None = None,
) -> dict[str, Any]:
    """Start the CLI's sign-in in a helper VM on its master folder, or return the one that runs.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        url_wait: How long to wait for the CLI to print its sign-in URL.
        on_signed_in: Called once, on the sandbox loop, when the CLI reports a new login. A
            sign-in that fails, stops or runs out of time does not call it. A call that gets
            the sign-in that already runs keeps the first one.

    Returns:
        ``{status, url, user_code, seconds_left}``. ``status`` is ``started``
        while the sign-in runs, or ``error`` when the CLI is not installed,
        no VM starts, or the sign-in ended with no URL. ``url`` is the vendor's
        sign-in page: nothing opens a browser on the host, so the app opens it.
        ``user_code`` is the Codex device code to enter on the page, else ``None``.
    """
    if cli not in VENDORS:
        return dict(_ERROR)
    ensure_refresher(settings)
    return sync_bridge.run(_start_login, cli, settings, url_wait, on_signed_in)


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
        # sends on stdin, so it is never in a command line or a log. Enter is
        # a second write: the CLI's TUI reads "code\\r" in one chunk as a paste
        # and never submits it.
        result = await environment.exec(
            f'printf %s "$SKYNET_LOGIN_CODE" > {_LOGIN_FIFO} && sleep 1 && printf "\\r" > {_LOGIN_FIFO}',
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
        ``{status}``: ``sent``, or ``error`` when no sign-in runs, the code is not one line of
        text, or the write into the VM fails.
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
            if cli == "claude":
                # A setup-token login is only the token file; the token stays valid at
                # Anthropic until the user revokes it there.
                # An interrupted sign-in can leave the token in its session record or temp file.
                for relative in (CLAUDE_TOKEN_FILE, ".skynet/setup.log", ".skynet/.token.tmp"):
                    _unlink_in(home, relative)
            else:
                await _run_once(
                    cli, settings, home, vendor.login_hosts, f"{vendor.logout} >/dev/null 2>&1", _LOGOUT_SECONDS
                )
            signed_in = await _signed_in(cli, settings)
    finally:
        _login_changed()
    return {"status": "error" if signed_in else "signed_out"}


def sign_out(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Sign the CLI out of its master folder, and stop a running sign-in.

    For Claude Code, no command runs: the host deletes the token files, and the
    token stays valid at Anthropic until the user revokes it there. Other CLIs
    run their sign-out command in a helper VM that reaches only the vendor's
    sign-in hosts.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.

    Returns:
        ``{status}``: ``signed_out`` when the CLI is not installed, or when the check
        after the sign-out finds no login, else ``error``. For Claude Code the host
        checks the token file; other CLIs run their status command in a separate
        helper VM with no network.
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
    _login_changed()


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


@dataclass(frozen=True)
class CodexLogin:
    """Hold the times in a Codex login that decide when it refreshes."""

    last_refresh: float | None
    access_expires: float | None

    def due(self, now: float, lifetime: float) -> bool:
        """Return True when the host should refresh the master now.

        Args:
            now: The current Unix time.
            lifetime: How long a sandbox that gets a copy can run, or 0.

        Returns:
            Whether ``last_refresh`` is old, or the login would need a refresh inside ``lifetime``.
        """
        if self.last_refresh is None:
            return False
        return now - self.last_refresh > CODEX_REFRESH_AGE_SECONDS or not self.lasts(now, lifetime)

    def lasts(self, now: float, lifetime: float) -> bool:
        """Return True when Codex does not refresh this login by itself inside ``lifetime``.

        A login with no ``last_refresh`` and no access token (an API key) never refreshes.

        Args:
            now: The current Unix time.
            lifetime: How long the sandbox can run.

        Returns:
            Whether the login lasts ``lifetime`` plus ``COPY_MARGIN_SECONDS``.
        """
        if self.last_refresh is None and self.access_expires is None:
            return True
        end = now + lifetime + COPY_MARGIN_SECONDS
        return (
            self.last_refresh is not None
            and self.last_refresh + _CODEX_SELF_REFRESH_AGE_SECONDS > end
            and (self.access_expires is None or self.access_expires > end)
        )


def _codex_login(home: Path) -> CodexLogin | None:
    """Read only ``last_refresh`` and the access token's ``exp`` from the master's ``auth.json``.

    The access token is decoded in memory for its ``exp`` claim; nothing else
    of it is kept or logged.

    Args:
        home: A login folder.

    Returns:
        The times, or ``None`` when there is no readable ``auth.json``.
    """
    try:
        data = json.loads(_read_in(home, ".codex/auth.json"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    last = access = None
    with contextlib.suppress(KeyError, TypeError, ValueError, AttributeError):
        stamp = datetime.fromisoformat(data["last_refresh"])
        last = (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).timestamp()
    with contextlib.suppress(KeyError, TypeError, ValueError, AttributeError, IndexError, binascii.Error):
        payload = data["tokens"]["access_token"].split(".")[1]
        claim = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]
        if isinstance(claim, int | float) and not isinstance(claim, bool):
            access = float(claim)
    if last is None and data.get("tokens"):
        # A ChatGPT login with no readable last_refresh cannot be checked; treat it as one to refresh.
        last = 0.0
    return CodexLogin(last, access)


_EXPIRY_FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "codex": (".codex/auth.json", ("last_refresh",)),
}
_FILE_ERRORS = (OSError, ValueError, KeyError, TypeError)
# Only Codex needs a host refresh; see the module docstring.
REFRESHED_CLIS: tuple[CliProvider, ...] = ("codex",)


def _swap_expiry(cli: CliProvider, home: Path, value: Any, *, only_if: Any = None) -> Any:
    """Set only the vendor's expiry field to ``value``, and return the old value.

    Every other value stays as it is. The new file is written and synced
    beside the old one, keeps its mode, and replaces it in one rename, so a
    reader never sees a half-written file. No symlink is followed, so a link
    that a helper VM plants cannot send the read or the write outside ``home``.

    Args:
        cli: A CLI in ``_EXPIRY_FIELDS``.
        home: The master folder.
        value: The new expiry value, or ``None`` to remove the field.
        only_if: When set, change the field only while it still holds this value.

    Returns:
        The old value, or ``None`` when the field was missing.

    Raises:
        OSError: The file cannot be read or written, or a part of its path is a symlink.
        ValueError: The file is not JSON.
        TypeError: The file does not have the expected shape.
    """
    relative, keys = _EXPIRY_FIELDS[cli]
    folder, name = _open_parent(home, relative)
    try:
        source = _open_regular(name, folder)
        with os.fdopen(source, encoding="utf-8") as handle:
            mode = os.fstat(handle.fileno()).st_mode & 0o777
            data = json.loads(handle.read(_MAX_LOGIN_FILE_BYTES))
        parent = data
        for key in keys[:-1]:
            parent = parent[key]
        old = parent.get(keys[-1])
        if only_if is not None and old != only_if:
            return old
        if value is None:
            parent.pop(keys[-1], None)
        else:
            parent[keys[-1]] = value
        temporary = f".{name}.skynet-{uuid.uuid4().hex}"
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=folder)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            # rename() replaces a symlink at ``name`` itself and never writes through it.
            os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=folder)
        return old
    finally:
        os.close(folder)


async def refresh_if_due(
    cli: CliProvider, settings: Settings, *, now: float | None = None, lifetime_seconds: float = 0.0
) -> bool:
    """Refresh the master's Codex login in a helper VM when it is due.

    It is due when ``last_refresh`` is older than ``CODEX_REFRESH_AGE_SECONDS``,
    or when Codex would refresh by itself inside ``lifetime_seconds``. The host
    moves only ``last_refresh`` into the past and runs one cheap Codex call,
    so Codex refreshes into the master. A refresh that does not renew, or
    whose VM does not start, puts the old value back. After a failure, the
    next try waits ``REFRESH_RETRY_SECONDS``, unless the login would not last
    ``lifetime_seconds``: then a run start tries again after
    ``_REFRESH_MIN_RETRY_SECONDS``.

    Args:
        cli: The vendor CLI; only Codex is refreshed.
        settings: Settings with the image and state folder.
        now: The current Unix time; tests set it.
        lifetime_seconds: How long a sandbox that gets a copy can run, or 0.

    Returns:
        True when a refresh ran and moved ``last_refresh`` past ``now``.

    Raises:
        LoginFolderError: The caller is not on the bridge loop, or the state folder is not set.
    """
    if cli not in REFRESHED_CLIS:
        return False
    current = time.time() if now is None else now
    async with _lock(cli):
        home = master_dir(cli, settings)
        login = _codex_login(home)
        if login is None or not login.due(current, lifetime_seconds) or not is_installed(cli, settings):
            return False
        since_failure = current - _refresh_failed_at.get(cli, -math.inf)
        if since_failure < _REFRESH_MIN_RETRY_SECONDS:
            return False
        if since_failure < REFRESH_RETRY_SECONDS and login.lasts(current, lifetime_seconds):
            return False
        past = "2020-01-01T00:00:00Z"
        try:
            old = _swap_expiry(cli, home, past)
        except _FILE_ERRORS:
            return False
        command = f"cd /tmp && {VENDORS[cli].refresh} </dev/null >/dev/null 2>&1"
        try:
            await _run_once(cli, settings, home, VENDORS[cli].login_hosts, command, _REFRESH_CALL_SECONDS)
        except LoginFolderError:
            logger.warning("The %s refresh helper VM did not start.", cli)
        finally:
            after = _codex_login(home)
            renewed = after is not None and after.last_refresh is not None and after.last_refresh > current
            if not renewed:
                with contextlib.suppress(*_FILE_ERRORS):
                    _swap_expiry(cli, home, old, only_if=past)
    if renewed:
        _refresh_failed_at.pop(cli, None)
    else:
        _refresh_failed_at[cli] = current
        logger.warning("The %s login refresh did not renew the token.", cli)
    _login_changed()
    return renewed


async def _refresh_loop(settings: Settings) -> None:
    """Check each master in ``REFRESHED_CLIS`` (only Codex) on a fixed interval, and refresh it when due.

    Args:
        settings: Settings with the image and state folder.
    """
    while True:
        for cli in REFRESHED_CLIS:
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
    # A task on a loop that sync_bridge.shutdown() closed never reports done().
    if _refresher is None or _refresher.done() or _refresher.get_loop() is not asyncio.get_running_loop():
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

    Raises:
        OSError: The master is not a plain folder, or the copy fails.
    """
    if source.is_symlink() or not source.is_dir():
        raise OSError(f"The login folder {source.name} is not a plain folder.")
    if platform.system() == "Darwin":
        # A helper VM can plant symlinks in the master; -R without -L or -H copies them
        # as links and never follows them, so no host file outside the master is read.
        # cp -c clones each file on APFS; -R keeps symlinks, -p keeps modes and times.
        try:
            subprocess.run(["/bin/cp", "-c", "-R", "-p", str(source), str(target)], check=True, capture_output=True)
        except subprocess.CalledProcessError as error:
            raise OSError(
                f"Copying the login folder failed: {error.stderr.decode(errors='replace').strip()}"
            ) from error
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


@dataclass(frozen=True)
class RunLogin:
    """Hold what one run sandbox gets: the mount of its login copy, and its login environment."""

    mount: HostMount
    # The Claude Code token; repr=False keeps it out of logs and tracebacks.
    env: dict[str, str] = field(default_factory=dict, repr=False)


def _clean_copy(cli: CliProvider, target: Path) -> None:
    """Remove from a fresh copy the credential files that a run VM must not get.

    Args:
        cli: The vendor CLI.
        target: The copy, before any sandbox mounts it.
    """
    if cli != "claude":
        return
    # The token reaches the run VM only as an environment value, and a stored
    # Claude OAuth login would refresh in the VM.
    marker = target / ".skynet"
    if marker.is_symlink() or marker.is_file():
        marker.unlink()
    elif marker.is_dir():
        shutil.rmtree(marker)
    _unlink_in(target, ".claude/.credentials.json")


@contextlib.asynccontextmanager
async def run_copy(cli: CliProvider, settings: Settings, *, lifetime_seconds: float = 0.0) -> AsyncGenerator[RunLogin]:
    """Copy the master login into a private folder for one sandbox, and delete it at the end.

    No run VM gets a credential whose refresh can end another VM's login
    (SKY-1211). Claude Code gets its setup-token as ``CLAUDE_CODE_OAUTH_TOKEN``
    and no stored login. Codex gets a copy only when its login lasts the
    sandbox's lifetime plus ``COPY_MARGIN_SECONDS``; the host refreshes the
    master first when it must. Antigravity gets its copy as it is. Call it
    on the ``sync_bridge`` loop, where the vendor locks live.

    Args:
        cli: The vendor CLI.
        settings: Settings with the image and state folder.
        lifetime_seconds: How long the sandbox can run.

    Yields:
        The copy's mount, and the login environment. The sandbox broker
        mounts the copy at ``/mnt/skynet-login``, not at the guest path
        given here. Then it copies the mount to ``/home/user`` as root and
        gives that copy to the box user (SKY-1217).

    Raises:
        LoginFolderError: The login cannot last the sandbox, or has no token,
            so the user must sign in again. Also when the state folder is not set, or
            the caller is not on the bridge loop.
        OSError: The copy fails.
    """
    master = master_dir(cli, settings)
    env = {"CLAUDE_CODE_OAUTH_TOKEN": _claude_token(master)} if cli == "claude" else {}
    await refresh_if_due(cli, settings, lifetime_seconds=lifetime_seconds)
    root = _private_dir(Path(settings.local_state_dir) / _COPIES_DIR)
    target = root / f"{cli}-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        # The copy is complete before the sandbox mounts it, and nothing writes it again
        # from the host: a rewrite under a running VM's virtiofs mount can show it a
        # half-written file (SKY-1211). The copy never goes back to the master.
        # Every CLI waits for the lock: an install or delete rewrites the binaries
        # that the copy holds, so a run start also waits for a running sign-in.
        async with _lock(cli):
            if cli in REFRESHED_CLIS:
                login = _codex_login(master)
                if login is None or not login.lasts(time.time(), lifetime_seconds):
                    raise LoginFolderError("Sign in to Codex again: its login cannot last for this run.")
            # A cancel must not stop the wait while cp still writes: the rmtree below
            # would race it and could leave a partial copy.
            copy = asyncio.ensure_future(asyncio.to_thread(_copy_tree, master, target))
            try:
                await asyncio.shield(copy)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await copy
                raise
        _clean_copy(cli, target)
        target.chmod(0o700)
        yield RunLogin(HostMount(str(target), GUEST_HOME), env)
    finally:
        await asyncio.to_thread(shutil.rmtree, target, True)
