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
from core.local import cli_settings, login_env
from core.local.cli_catalog import CliProvider
from core.platform_compat import IS_WINDOWS, new_group_kwargs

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

# What a Windows program needs to start, to find its commands and the user's folders, and to write
# temporary files (SKY-1472). Each value is a folder, a program or a list of file endings.
_WINDOWS_ENV_KEYS = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
    }
)

# How the Docker CLI on Windows finds its plugins and the engine that the user chose. No name here holds a secret.
_WINDOWS_DOCKER_ENV_KEYS = frozenset(
    {
        "PROGRAMFILES",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
    }
)

# The app reads PATH only when it starts.
DOCKER_NOT_INSTALLED = (
    "Docker is not installed on this computer. Install Docker Desktop or Rancher Desktop, then restart Skynet."
)
DOCKER_NOT_RUNNING = "Docker is not running on this computer. Start Docker Desktop or Rancher Desktop, then try again."
DOCKER_WINDOWS_CONTAINERS = (
    "Docker runs Windows containers on this computer. Switch Docker Desktop to Linux containers, then try again."
)

_PROBE_TIMEOUT_SECONDS = 15.0


def probe_env() -> dict[str, str]:
    """Return the allow-listed part of this process's environment.

    Returns:
        The variables in ``CLI_ENV_KEYS`` or with a prefix in ``CLI_ENV_PREFIXES``. On Windows, where a
        name has no case, also the ones in ``_WINDOWS_ENV_KEYS``.
    """
    if IS_WINDOWS:
        keys = CLI_ENV_KEYS | _WINDOWS_ENV_KEYS
        return {
            key: value
            for key, value in os.environ.items()
            if key.upper() in keys or key.upper().startswith(CLI_ENV_PREFIXES)
        }
    return {key: value for key, value in os.environ.items() if key in CLI_ENV_KEYS or key.startswith(CLI_ENV_PREFIXES)}


def cli_env() -> dict[str, str]:
    """Return the environment that each of the user's CLIs starts from, below Skynet's own variables.

    Returns:
        :func:`probe_env`, and in the Mac app also the few variables of the login shell that T3 Code passes on.
        A CLI's own key is not one of them: it comes from the CLI's settings.
    """
    return {**probe_env(), **login_env.variables()}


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


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str] | None:
    """Run one probe command without a shell, input, or provider keys.

    Args:
        args: The command and its arguments.
        env: The command's whole environment.

    Returns:
        The finished process, or ``None`` when it could not start or timed out.
    """
    try:
        return subprocess.run(
            args,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=env,
            stdin=subprocess.DEVNULL,
            check=False,
            **new_group_kwargs(),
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


def _windows_docker_status(docker_bin: str) -> tuple[bool, str | None]:
    """Check that Docker on Windows is there, runs, and runs Linux containers.

    Args:
        docker_bin: The Docker program.

    Returns:
        ``(True, None)`` when boxes can run, else ``(False, reason)``. Each reason
        names the one step that the user must do.
    """
    path = shutil.which(docker_bin)
    if path is None:
        return False, DOCKER_NOT_INSTALLED
    docker_env = {key: value for key, value in os.environ.items() if key.upper() in _WINDOWS_DOCKER_ENV_KEYS}
    result = _run([path, "info", "--format", "{{.OSType}}"], probe_env() | docker_env)
    system = result.stdout.strip() if result is not None and result.returncode == 0 else ""
    # An old CLI exits with 0 and prints nothing when no engine answers.
    if not system:
        return False, DOCKER_NOT_RUNNING
    if system != "linux":
        return False, DOCKER_WINDOWS_CONTAINERS
    return True, None


def docker_status(settings: Settings) -> tuple[bool, str | None]:
    """Check that the Docker CLI exists and its daemon answers.

    On Windows, also check that Docker runs Linux containers.

    Args:
        settings: Settings with ``docker_bin``.

    Returns:
        ``(True, None)`` when ``docker info`` succeeds, else ``(False, reason)``.
    """
    if IS_WINDOWS:
        return _windows_docker_status(settings.docker_bin)
    path = shutil.which(settings.docker_bin)
    if path is None:
        return False, f"Docker CLI not found: {settings.docker_bin}"
    result = _run([path, "info", "--format", "{{.ServerVersion}}"], probe_env())
    if result is None:
        return False, "Docker did not answer in time"
    if result.returncode != 0:
        lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        return False, lines[-1][:300] if lines else f"docker info exited with {result.returncode}"
    return True, None
