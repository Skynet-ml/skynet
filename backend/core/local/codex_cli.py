"""Find the user's own ``codex`` CLI and build the environment it runs with.

The chat turn itself lives in ``chat_providers.codex``; ``cli_quota`` uses the
same binary and environment. A chat never reads the CLI's credentials: the CLI
reads its own login from its own home. Only a local run reads them, in
``cli_session``.
"""

from __future__ import annotations

from core.local import cli_settings
from core.local.claude_code import find_cli, search_path, windows_env
from core.local.cli_probe import cli_env, cli_folder_env

# The CLI reads the MCP bearer token from this variable, so the token stays out of argv.
TOKEN_ENV = "SKYNET_MCP_TOKEN"


def find_codex() -> str | None:
    """Find the host ``codex`` binary.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    return find_cli("codex")


def codex_env(token: str | None = None) -> dict[str, str]:
    """Return the environment a ``codex`` process gets.

    It is the probe allow-list, so no provider key or Skynet secret reaches
    the CLI, and the CLI uses its own sign-in from ``CODEX_HOME`` or HOME.

    Args:
        token: The turn's MCP bearer token, or ``None`` for a probe.

    Returns:
        The environment.
    """
    return {
        **cli_env(),
        **windows_env(),
        **cli_settings.user_env("codex-cli"),
        **cli_folder_env("CODEX_HOME"),
        "PATH": search_path(),
        **({TOKEN_ENV: token} if token else {}),
    }
