"""Check Docker for local mode, and keep the coding CLI ids and the probe environment allow-list.

Local mode runs sandboxes with one of two providers: ``docker`` or
``apple_container``. This module checks the Docker daemon for ``docker``;
``container_sandbox.container_status`` checks the ``apple_container`` CLI.

No vendor CLI runs on the host: each one runs in a VM on its login folder
(SKY-1219).
"""

from __future__ import annotations

import os
import shutil
import subprocess

from core.config import Settings
from core.local import cli_settings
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
    }
)
CLI_ENV_PREFIXES = ("LC_", "XDG_")

_PROBE_TIMEOUT_SECONDS = 15.0


def cli_env() -> dict[str, str]:
    """Return the allow-listed part of this process's environment.

    Returns:
        The variables in ``CLI_ENV_KEYS`` or with a prefix in ``CLI_ENV_PREFIXES``.
    """
    return {key: value for key, value in os.environ.items() if key in CLI_ENV_KEYS or key.startswith(CLI_ENV_PREFIXES)}


def cli_folder_env(*names: str) -> dict[str, str]:
    """Return the vendor folder variables: the user's own setting, or the one this process has.

    They stay out of :func:`cli_env`, so a probe or another vendor's CLI never gets them.

    Args:
        *names: The variables, such as ``CLAUDE_CONFIG_DIR``.

    Returns:
        The variables that have a folder.
    """
    found = {name: cli_settings.folder_for(name) or os.environ.get(name) for name in names}
    return {name: folder for name, folder in found.items() if folder}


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
