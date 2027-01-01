"""Run ``agy usage --json`` with a private copy of the sign-in that Antigravity chats use.

agy reads the sign-in of ``usage`` under ``$HOME/.gemini/antigravity-cli`` and ignores the profile that
``agy acp`` gets. So the read makes a temporary home, copies the token file of the chats' profile into it, runs
agy there and deletes it. The profile stays as it is: the copy never goes back.

This follows T3 Code (``antigravityUsageLimits.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from . import cli_accounts, cli_settings
from .claude_code import cli_argv, find_cli, search_path
from .cli_probe import cli_env

logger = logging.getLogger(__name__)

# agy got its ``usage`` command in this version.
MIN_VERSION = (1, 5, 22)
_TIMEOUT_SECONDS = 30.0
_VERSION_SECONDS = 5.0
_LEGACY = "antigravity-oauth-token"
_UNIFIED = f"{_LEGACY}-unified"
_MARKER = f"{_UNIFIED}-session"
_STDOUT_BYTES = 256 * 1024
_STDERR_BYTES = 16 * 1024
_LOG_BYTES = 256 * 1024
_VERSION = re.compile(r"\d+\.\d+\.\d+")
_LOG_EMAIL = re.compile(r"server_oauth\.go:\d+\] applyAuthResult: email=([^,\s@]+@[^,\s@]+), authMethod=")
_SIGNED_OUT = re.compile(r"please sign in", re.IGNORECASE)
# Each of these can make agy use another account or profile, or change how it starts.
_DROPPED_ENV = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_CLOUD_QUOTA_PROJECT",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GCLOUD_PROJECT",
        "CLOUDSDK_CORE_PROJECT",
        "AGY_ACP_CCPA_PROJECT",
        "AGY_ACP_ENABLE_OAUTH",
        "GEMINI_HOME",
        "AGY_ACP_FORCE_FILE_STORAGE",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
        "AGY_CLI_DISABLE_AUTO_UPDATE",
        "BROWSER",
        "PYTHONUNBUFFERED",
        "ELECTRON_RUN_AS_NODE",
        "CHROME_CRASHPAD_PIPE_NAME",
        # On Windows a name has no case, so a second spelling of these must not stay.
        "HOME",
        "USERPROFILE",
        "PATH",
    }
)
_CA_BUNDLES = (
    "/etc/ssl/certs/ca-bundle.crt",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)
# The version of each agy file, by its path and change time.
_versions: dict[tuple[str, int], tuple[int, ...]] = {}


@dataclass(frozen=True)
class AntigravityUsage:
    """The result of one usage read.

    Attributes:
        state: ``ok``; ``sign_in`` when no Google account is signed in; ``update`` when agy is too old;
            ``failed`` when agy is missing or cannot answer.
        stdout: What agy printed, when the state is ``ok``.
        email: The account that the read used, when agy or its sign-in file names it.
    """

    state: Literal["ok", "sign_in", "update", "failed"]
    stdout: str = ""
    email: str | None = None


class _CredentialChangedError(Exception):
    """The chats' sign-in changed while agy ran on the copy, so the answer can be of another account."""


def read_usage(state_dir: Path) -> AntigravityUsage:
    """Read the usage of the Google account that Antigravity chats use.

    Args:
        state_dir: Skynet's local state folder, which holds the chats' profile.

    Returns:
        The result. It never raises for a CLI or a file that fails.
    """
    profile = state_dir / "chat-providers" / "antigravity" / "antigravity-acp"
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    try:
        try:
            return _read_once(profile, deadline)
        except _CredentialChangedError:
            return _read_once(profile, deadline)
    except (_CredentialChangedError, OSError, ValueError, subprocess.SubprocessError) as error:
        # Only the type: the text of an error can hold paths and output.
        logger.warning("The Antigravity usage read failed: %s", type(error).__name__)
        return AntigravityUsage("failed")


def _read_once(profile: Path, deadline: float) -> AntigravityUsage:
    """Run agy one time on a fresh copy of the sign-in.

    Args:
        profile: The data folder of the chats' profile.
        deadline: The monotonic time at which agy must be done.

    Returns:
        The result.

    Raises:
        _CredentialChangedError: When the chats' sign-in changed during the run.
    """
    base = _base_env()
    token = _active_token(profile, base)
    # The chats keep their sign-in only in this file, so a missing one must not lead agy to the user's
    # keychain or to the sign-in of their terminal.
    if token is None or not os.path.lexists(profile / token):
        return AntigravityUsage("sign_in")
    binary = find_cli("agy")
    if binary is None:
        return AntigravityUsage("failed")
    version = _version(binary, base)
    if version is not None and version < MIN_VERSION:
        return AntigravityUsage("update")
    # ``mkdtemp`` makes the folder with mode 0700.
    home = Path(tempfile.mkdtemp(prefix="skynet-agy-usage-"))
    try:
        folder = home / ".gemini" / "antigravity-cli"
        for path in (folder.parent, folder):
            path.mkdir(mode=0o700)
        content = _read_token(profile / token)
        _write_private(folder / token, content)
        if token == _UNIFIED:
            _write_private(folder / _MARKER, b"")
        log = home / "usage.log"
        argv = [*cli_argv(binary), "--log-file", str(log), "usage", "--json"]
        exit_code, stdout, stderr = _run(argv, home, _usage_env(base, home, binary), deadline)
        if _active_token(profile, base) != token or not _same(profile / token, content):
            raise _CredentialChangedError
        email = _stored_email(content)
        if exit_code == 0:
            return AntigravityUsage("ok", stdout, _log_email(log) or email)
        if _SIGNED_OUT.search(stderr):
            return AntigravityUsage("sign_in")
        # An agy that does not tell its version is known to be too old only now.
        if 'unexpected argument "usage"' in stderr:
            return AntigravityUsage("update", email=email)
        logger.warning("The Antigravity usage read failed with exit code %s", exit_code)
        return AntigravityUsage("failed", email=email)
    finally:
        _remove(home)


def _active_token(profile: Path, env: dict[str, str]) -> str | None:
    """Name the token file that agy uses in the chats' profile.

    agy 1.5.30 can keep two accounts. Only the session marker selects the unified one.

    Args:
        profile: The data folder of the profile.
        env: The environment of the chats' agy.

    Returns:
        The file name, or ``None`` with no sign-in.
    """
    unified = env.get("AGY_UNIFIED_LOGIN", "").strip().lower() in ("", "1", "true", "on")
    if unified and os.path.lexists(profile / _MARKER):
        return _UNIFIED
    return _LEGACY if os.path.lexists(profile / _LEGACY) else None


def _read_token(path: Path) -> bytes:
    """Read a token file without following a symbolic link.

    Args:
        path: The file in the chats' profile.

    Returns:
        Its content.

    Raises:
        OSError: When the file or its profile folder is a link, or the file is not a regular one.
    """
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise OSError("The sign-in file is a link")
    # O_NONBLOCK: the open of a named pipe would wait for a writer.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError("The sign-in file is not a regular file")
        return file.read()


def _write_private(path: Path, content: bytes) -> None:
    """Write a new file that only the user can read, from its first byte on.

    Args:
        path: The file, which must not exist.
        content: Its content.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as file:
        file.write(content)


def _same(path: Path, content: bytes) -> bool:
    """Tell whether a token file still has the content that agy ran with.

    Args:
        path: The file in the chats' profile.
        content: The content of the copy, before agy ran.

    Returns:
        ``True`` when the content is the same.
    """
    try:
        return hashlib.sha256(_read_token(path)).digest() == hashlib.sha256(content).digest()
    except OSError:
        return False


def _stored_email(content: bytes) -> str | None:
    """Read the account from a token file.

    Args:
        content: The file's content.

    Returns:
        The email, or ``None`` when the file does not name it.
    """
    try:
        document = json.loads(content)
    except ValueError:
        return None
    email = document.get("id_token_email") if isinstance(document, dict) else None
    return (email.strip() or None) if isinstance(email, str) else None


def _log_email(log: Path) -> str | None:
    """Read the account from the log of this run. agy's JSON does not name it.

    Args:
        log: agy's log file.

    Returns:
        The email, or ``None``.
    """
    try:
        found = _LOG_EMAIL.search(_head(log, _LOG_BYTES))
    except OSError:
        return None
    return found[1] if found else None


def _head(path: Path, size: int) -> str:
    """Read the start of a text file.

    Args:
        path: The file.
        size: The most bytes to read.

    Returns:
        The text.
    """
    with path.open("rb") as file:
        return file.read(size).decode(errors="replace")


def _base_env() -> dict[str, str]:
    """Return the environment that Antigravity chats start from.

    Returns:
        The allowed host variables and the ones that the user set for this CLI.
    """
    return {
        **(cli_accounts.windows_env() if IS_WINDOWS else {}),
        **cli_env(),
        **cli_settings.user_env("antigravity"),
    }


def _usage_env(base: dict[str, str], home: Path, binary: str) -> dict[str, str]:
    """Build the environment that keeps agy on the copied sign-in.

    Args:
        base: The environment of the chats.
        home: The temporary home.
        binary: The agy program; its folder comes first on PATH.

    Returns:
        The environment.
    """
    env = {key: value for key, value in base.items() if key.upper() not in _DROPPED_ENV}
    env["PATH"] = os.pathsep.join([str(Path(binary).parent), search_path()])
    if sys.platform == "linux" and not env.get("SSL_CERT_FILE") and not env.get("SSL_CERT_DIR"):
        bundles = (base.get("NIX_SSL_CERT_FILE", ""), *_CA_BUNDLES)
        if found := next((path for path in bundles if Path(path).is_absolute() and Path(path).is_file()), None):
            env["SSL_CERT_FILE"] = found
    if (user_home := base.get("HOME")) and not IS_WINDOWS:
        # A mise shim finds its tools through the user's home, which agy does not get here.
        config = Path(base.get("XDG_CONFIG_HOME") or Path(user_home, ".config"))
        data = Path(base.get("XDG_DATA_HOME") or Path(user_home, ".local", "share"))
        env["MISE_CONFIG_DIR"] = base.get("MISE_CONFIG_DIR") or str(config / "mise")
        env["MISE_DATA_DIR"] = base.get("MISE_DATA_DIR") or str(data / "mise")
    return {
        **env,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
        "AGY_ACP_FORCE_FILE_STORAGE": "1",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
        # agy does not open a browser or the keychain in a remote session.
        "SSH_CONNECTION": base.get("SSH_CONNECTION") or "127.0.0.1 0 127.0.0.1 0",
    }


def _version(binary: str, base: dict[str, str]) -> tuple[int, ...] | None:
    """Read the version of agy, with no sign-in in reach.

    Args:
        binary: The agy program.
        base: The environment of the chats.

    Returns:
        The version, or ``None`` when agy does not tell it. The usage command then shows if agy is too old.
    """
    key = (binary, Path(binary).stat().st_mtime_ns)
    if key in _versions:
        return _versions[key]
    home = Path(tempfile.mkdtemp(prefix="skynet-agy-usage-"))
    try:
        deadline = time.monotonic() + _VERSION_SECONDS
        code, stdout, _ = _run([*cli_argv(binary), "--version"], home, _usage_env(base, home, binary), deadline)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        _remove(home)
    found = _VERSION.search(stdout) if code == 0 else None
    if found is None:
        return None
    _versions[key] = tuple(int(part) for part in found[0].split("."))
    return _versions[key]


def _run(argv: list[str], home: Path, env: dict[str, str], deadline: float) -> tuple[int, str, str]:
    """Run agy in the temporary home until the deadline.

    Args:
        argv: The command.
        home: The temporary home, which also gets agy's output.
        env: The whole environment.
        deadline: The monotonic time at which agy must be done.

    Returns:
        The exit code and the start of stdout and stderr.

    Raises:
        subprocess.TimeoutExpired: When agy is not done in time. It is then stopped.
    """
    # Files, so a program that agy leaves behind cannot keep a pipe open and block the read.
    out, err = home / "stdout", home / "stderr"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        process = subprocess.Popen(
            argv, cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, **new_group_kwargs()
        )
        try:
            code = process.wait(max(0.0, deadline - time.monotonic()))
        except BaseException:
            kill_tree(process)
            process.wait()
            raise
    return code, _head(out, _STDOUT_BYTES), _head(err, _STDERR_BYTES)


def _remove(home: Path) -> None:
    """Delete a temporary home, with the copy of the sign-in in it.

    Args:
        home: The folder.
    """
    # The token goes first, so nothing else that fails can keep it.
    for name in (_LEGACY, _UNIFIED):
        try:
            (home / ".gemini" / "antigravity-cli" / name).unlink(missing_ok=True)
        except OSError as error:
            logger.warning("The copy of the Antigravity sign-in was not deleted: %s", type(error).__name__)
    shutil.rmtree(home, ignore_errors=True)
