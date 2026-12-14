"""Check Docker for local mode, and keep the coding CLI ids and their recorded rate limits.

Local mode runs sandboxes with one of two providers: ``docker`` or
``apple_container``. This module checks the Docker daemon for ``docker``;
``container_sandbox.container_status`` checks the ``apple_container`` CLI.

No vendor CLI runs on the host: each one runs in a VM on its login folder
(SKY-1219).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

from core.config import Settings
from core.local.cli_catalog import CliProvider

CLI_IDS: tuple[CliProvider, ...] = ("codex", "claude", "antigravity")

# An allow-list, not a deny-list: the backend's environment holds provider keys
# and tokens (three review rounds found new ones), so a probe command gets only
# what it needs to run and reach the network through the user's proxy and CA.
CLI_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "LANG",
        "TERM",
        "TZ",
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
        "CODEX_CA_CERTIFICATE",
    }
)
CLI_ENV_PREFIXES = ("LC_", "XDG_")

CLI_LIMITS_FILENAME = "cli_limits.json"

_PROBE_TIMEOUT_SECONDS = 15.0
_limits_lock = threading.Lock()


def cli_env() -> dict[str, str]:
    """Return the allow-listed part of this process's environment.

    Returns:
        The variables in ``CLI_ENV_KEYS`` or with a prefix in ``CLI_ENV_PREFIXES``.
    """
    return {key: value for key, value in os.environ.items() if key in CLI_ENV_KEYS or key.startswith(CLI_ENV_PREFIXES)}


def _run(args: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Run one probe command without a shell, input, or provider keys.

    Args:
        args: The command and its arguments.

    Returns:
        The finished process, or ``None`` when it could not start or timed out.
    """
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=cli_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def antigravity_signed_out(text: str) -> bool:
    """Tell whether agy output says no Google account is signed in.

    Args:
        text: agy's stdout and stderr.

    Returns:
        ``True`` when agy asks for authentication (a model turn) or a sign-in
        (``agy usage``).
    """
    lowered = text.lower()
    return "authentication required" in lowered or "please sign in" in lowered


def _limits_path(settings: Settings) -> Path | None:
    """Return the rate-limit file path, or ``None`` without a state directory.

    Args:
        settings: Settings with ``local_state_dir``.

    Returns:
        ``<local_state_dir>/cli_limits.json``, or ``None``.
    """
    if not settings.local_state_dir:
        return None
    return Path(settings.local_state_dir) / CLI_LIMITS_FILENAME


def read_cli_limits(settings: Settings) -> dict[str, dict[str, str]]:
    """Read the recorded CLI rate limits.

    Args:
        settings: Settings with ``local_state_dir``.

    Returns:
        ``{"<cli>": {"reset_at": "<ISO UTC>", "message": "..."}}``. A missing,
        unreadable or malformed file gives ``{}``; malformed entries are dropped.
    """
    path = _limits_path(settings)
    if path is None:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    limits: dict[str, dict[str, str]] = {}
    for cli, entry in payload.items():
        if cli in CLI_IDS and isinstance(entry, dict):
            reset_at, message = entry.get("reset_at"), entry.get("message", "")
            if isinstance(reset_at, str) and isinstance(message, str):
                limits[cli] = {"reset_at": reset_at, "message": message}
    return limits


def write_cli_limit(settings: Settings, cli: CliProvider, reset_at: datetime, message: str) -> None:
    """Record that a CLI is rate limited until ``reset_at``.

    The file is replaced atomically, so a concurrent reader never sees half
    of it.

    Args:
        settings: Settings with ``local_state_dir``.
        cli: The limited CLI.
        reset_at: When the limit ends. A naive value is taken as UTC.
        message: The CLI's limit message, shown to the user.

    Raises:
        ValueError: When ``local_state_dir`` is unset or ``cli`` is unknown.
    """
    path = _limits_path(settings)
    if path is None:
        raise ValueError("local_state_dir is not set")
    if cli not in CLI_IDS:
        raise ValueError(f"Unknown CLI {cli!r}")
    if reset_at.tzinfo is None:
        reset_at = reset_at.replace(tzinfo=UTC)
    with _limits_lock:
        limits = read_cli_limits(settings)
        limits[cli] = {"reset_at": reset_at.astimezone(UTC).isoformat(), "message": message}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".cli_limits.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(limits, handle, indent=2, sort_keys=True)
            Path(tmp_name).replace(path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


def docker_status(settings: Settings) -> tuple[bool, str | None]:
    """Check that the Docker CLI exists and its daemon answers.

    Args:
        settings: Settings with ``docker_bin``.

    Returns:
        ``(True, None)`` when ``docker info`` succeeds, else ``(False, reason)``.
    """
    path = shutil.which(settings.docker_bin)
    if path is None:
        return False, f"Docker CLI not found: {settings.docker_bin}"
    result = _run([path, "info", "--format", "{{.ServerVersion}}"])
    if result is None:
        return False, "Docker did not answer in time"
    if result.returncode != 0:
        lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        return False, lines[-1][:300] if lines else f"docker info exited with {result.returncode}"
    return True, None
