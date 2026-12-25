"""Find the user's own ``claude`` CLI and build the environment it runs with.

The chat turn itself lives in ``chat_providers.claude``. A chat never reads
the CLI's credentials: the CLI reads its own login from its own home. Only a
local run reads them, in ``cli_session``. Unlike
the usage and sign-in probes, which run each vendor CLI in a VM on its login
folder (SKY-1219), a chat turn runs the host binary, as the user asked.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from core.local import cli_settings
from core.local.cli_probe import cli_env, cli_folder_env

# A GUI app gets launchd's short PATH, which has none of the usual install folders.
_EXTRA_PATH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
_PROBE_TIMEOUT_SECONDS = 15.0
# An approval can wait for the user for a long time; the CLI's default MCP
# tool timeout would end the call first.
_MCP_TOOL_TIMEOUT_MS = str(24 * 60 * 60 * 1000)


def search_path() -> str:
    """Return this process's PATH with the usual CLI install folders added.

    Returns:
        A PATH string.
    """
    extra = [str(Path(folder).expanduser()) for folder in _EXTRA_PATH]
    return os.pathsep.join([*filter(None, os.environ.get("PATH", "").split(os.pathsep)), *extra])


def find_cli(name: str) -> str | None:
    """Find a host CLI binary.

    The program that the user set for the CLI comes first. Without one, it
    looks on PATH and the usual install folders, then asks the
    user's login shell, which reads the PATH their profile sets.

    Args:
        name: The binary's name, such as ``claude`` or ``codex``.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    chosen = cli_settings.program_for(name)
    if chosen:
        return chosen
    found = shutil.which(name, path=search_path())
    if found:
        return found
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        result = subprocess.run(
            [shell, "-lc", f"command -v {name}"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=cli_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    return path if path.startswith("/") and os.access(path, os.X_OK) else None


def find_claude() -> str | None:
    """Find the host ``claude`` binary.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    return find_cli("claude")


def claude_env() -> dict[str, str]:
    """Return the environment a turn's ``claude`` process gets.

    It is the probe allow-list, so no provider key or Skynet secret reaches
    the CLI, and the CLI uses its own sign-in. HOME and ``CLAUDE_CONFIG_DIR``
    stay, because the CLI reads its login from there. The variables from the
    user's CLI settings go below Skynet's own.

    Returns:
        The environment.
    """
    return {
        **cli_env(),
        **cli_settings.user_env("claude-code"),
        **cli_folder_env("CLAUDE_CONFIG_DIR"),
        "PATH": search_path(),
        "MCP_TOOL_TIMEOUT": _MCP_TOOL_TIMEOUT_MS,
        "DISABLE_AUTOUPDATER": "1",
        # Claude Code 2.1 offers no to-do tool in print mode. This pair turns on
        # ``TodoWrite``, the tool the chat reads into its plan card; without
        # ``ENABLE_TASKS=0`` the CLI offers ``TaskCreate`` in its place.
        "CLAUDE_CODE_ENABLE_TODO_TOOLS": "1",
        "CLAUDE_CODE_ENABLE_TASKS": "0",
        # Tool search defers ``TodoWrite``, so the model planned only after a
        # ToolSearch, or not at all. The Mac app's plan tool is in every
        # request, as Claude Desktop's own plan tool is.
        "CLAUDE_CODE_UPFRONT_TOOLS": "TodoWrite",
    }
