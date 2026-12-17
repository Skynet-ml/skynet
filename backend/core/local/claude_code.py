"""Run a Mac app chat turn on the user's own ``claude`` CLI (SKY-1286).

The host CLI owns the model and the loop; Skynet serves its chat tools to it
over MCP. This module holds everything that is specific to Claude Code: the
binary search, the sign-in check, the model rows, the argv, the environment
and the stream-json parser. Codex and Antigravity get modules of the same
shape.

Skynet never reads the CLI's credentials. The sign-in state comes only from
``claude auth status``, and the CLI reads its own login from its own home.
Unlike the usage and sign-in probes, which run each vendor CLI in a VM on
its login folder (SKY-1219), a chat turn runs the host binary, as the user
asked.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.local.cli_catalog import CLI_LABELS, CLI_MODELS, cli_efforts
from core.local.cli_probe import cli_env

CLAUDE_CODE_PREFIX = "claude-code/"
# The MCP server name; the CLI calls its tools ``mcp__skynet__<tool>``.
MCP_SERVER_NAME = "skynet"
# A GUI app gets launchd's short PATH, which has none of the usual install folders.
_EXTRA_PATH = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
_PROBE_TIMEOUT_SECONDS = 15.0
# An approval can wait for the user for a long time; the CLI's default MCP
# tool timeout would end the call first.
_MCP_TOOL_TIMEOUT_MS = str(24 * 60 * 60 * 1000)
# The levels ``claude --effort`` takes; it runs one a model lacks at the nearest level.
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})


def is_claude_code_model(name: str | None) -> bool:
    """Tell whether a composer pick names a model on the host ``claude`` CLI.

    Args:
        name: The composer's model pick.

    Returns:
        Whether it starts with ``claude-code/``.
    """
    return str(name or "").strip().startswith(CLAUDE_CODE_PREFIX)


def search_path() -> str:
    """Return this process's PATH with the usual CLI install folders added.

    Returns:
        A PATH string.
    """
    extra = [str(Path(folder).expanduser()) for folder in _EXTRA_PATH]
    return os.pathsep.join([*filter(None, os.environ.get("PATH", "").split(os.pathsep)), *extra])


def find_cli(name: str) -> str | None:
    """Find a host CLI binary.

    It looks on PATH and the usual install folders first, then asks the
    user's login shell, which reads the PATH their profile sets.

    Args:
        name: The binary's name, such as ``claude`` or ``codex``.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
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
    the CLI, and the CLI uses its own sign-in. HOME stays, because the CLI
    reads its login from there.

    Returns:
        The environment.
    """
    return {
        **cli_env(),
        "PATH": search_path(),
        "MCP_TOOL_TIMEOUT": _MCP_TOOL_TIMEOUT_MS,
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
    }


def claude_signed_in(binary: str) -> bool:
    """Ask the CLI whether it is signed in.

    Only the ``loggedIn`` field is read; the account fields are dropped.

    Args:
        binary: The ``claude`` binary.

    Returns:
        Whether ``claude auth status`` reports a sign-in.
    """
    try:
        result = subprocess.run(
            [binary, "auth", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=claude_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
        return json.loads(result.stdout).get("loggedIn") is True
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return False


def claude_code_models() -> list[dict[str, Any]]:
    """List the Claude Code models when the host CLI is installed and signed in.

    Returns:
        ``{value, label, provider, reasoning_efforts}`` rows in the CLI's picker order, or ``[]``.
    """
    binary = find_claude()
    if binary is None or not claude_signed_in(binary):
        return []
    return [
        {
            "value": f"{CLAUDE_CODE_PREFIX}{CLI_MODELS['claude'][slug]}",
            "label": label,
            "provider": "anthropic",
            "reasoning_efforts": list(cli_efforts("claude", slug)),
        }
        for slug, label in CLI_LABELS["claude"].items()
    ]


def claude_argv(binary: str, model: str, effort: str | None, mcp_config: Path, system_prompt: Path) -> list[str]:
    """Build the argv of one headless turn.

    The CLI gets no built-in tools, no settings files, hooks, skills or
    memory, and only Skynet's MCP server. The prompt goes in on stdin.

    Args:
        binary: The ``claude`` binary.
        model: The composer pick, ``claude-code/<model>``.
        effort: The composer's effort; one the CLI does not name is left out.
        mcp_config: The turn's MCP config file.
        system_prompt: The turn's system prompt file.

    Returns:
        The argv.
    """
    return [
        binary,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--model",
        model.strip().removeprefix(CLAUDE_CODE_PREFIX),
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        str(mcp_config),
        "--allowedTools",
        f"mcp__{MCP_SERVER_NAME}",
        "--permission-mode",
        "dontAsk",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt-file",
        str(system_prompt),
        *(["--effort", effort] if effort in _EFFORTS else []),
    ]


def mcp_config(url: str, token: str) -> dict[str, Any]:
    """Return the ``--mcp-config`` document for the turn's loopback server.

    Args:
        url: The server's MCP endpoint.
        token: The turn's bearer token.

    Returns:
        The config.
    """
    return {
        "mcpServers": {MCP_SERVER_NAME: {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {token}"}}}
    }


def stdin_message(prompt: str) -> bytes:
    """Encode the turn's prompt as one stream-json user message.

    Args:
        prompt: The user message text.

    Returns:
        The stdin line.
    """
    return json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}).encode() + b"\n"


class ClaudeStream:
    """Turn the CLI's stream-json records into the chat's SSE events."""

    def __init__(self, emit: Callable[[dict], None]) -> None:
        """Bind the parser to the turn's emitter.

        Args:
            emit: The SSE emitter.
        """
        self._emit = emit
        self._streamed = False
        self.reply: str | None = None
        self.error: str | None = None

    def feed(self, line: bytes) -> None:
        """Read one stdout line.

        Args:
            line: A stream-json record; other lines are skipped.
        """
        try:
            record = json.loads(line)
        except ValueError:
            return
        if not isinstance(record, dict):
            return
        kind = record.get("type")
        if kind == "stream_event":
            self._stream_event(record.get("event") or {})
        elif kind == "assistant" and record.get("error"):
            self.error = str(record["error"])
        elif kind == "result":
            text = record.get("result")
            if record.get("is_error") or record.get("subtype") != "success":
                self.error = str(text or self.error or record.get("subtype") or "error")
            else:
                self.reply = str(text or "")

    def _stream_event(self, event: dict[str, Any]) -> None:
        """Emit one partial-message event.

        Args:
            event: The Anthropic stream event inside the record.
        """
        kind = event.get("type")
        if kind == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                self._streamed = True
                self._emit({"event": "message_patch", "data": {"chunk": delta["text"]}})
            elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                self._emit({"event": "reasoning_patch", "data": {"chunk": delta["thinking"]}})
        elif (
            kind == "content_block_start"
            and (event.get("content_block") or {}).get("type") == "tool_use"
            and self._streamed
        ):
            # Text before a tool call is a plan, not the reply.
            self._streamed = False
            self._emit({"event": "message_reset", "data": {}})
