"""The host CLIs a Mac app chat turn can run on: Claude Code and Codex (SKY-1286).

Antigravity (``agy``) is not here. Checked on agy 1.5.25: its ACP mode
serves a session MCP server only to the default agent, which keeps its
file, shell, web and subagent tools. A workspace agent with
``excludeDefaultComponents`` drops those tools, but then sees neither the
session's MCP servers nor ones in its own frontmatter. So no tested setup
limits agy to Skynet's tools.
"""

from __future__ import annotations

from typing import Any

from core.local.claude_code import claude_code_models, is_claude_code_model
from core.local.codex_cli import codex_cli_models, is_codex_cli_model


def is_host_cli_model(name: str | None) -> bool:
    """Tell whether a composer pick names a model on a host CLI.

    Args:
        name: The composer's model pick.

    Returns:
        Whether a ``claude-code/`` or ``codex-cli/`` pick.
    """
    return is_claude_code_model(name) or is_codex_cli_model(name)


def host_cli_models() -> list[dict[str, Any]]:
    """List the models of every host CLI that is installed and signed in.

    Returns:
        The Claude Code rows, then the Codex rows.
    """
    return [*claude_code_models(), *codex_cli_models()]
