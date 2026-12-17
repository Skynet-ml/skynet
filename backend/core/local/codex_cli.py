"""Run a Mac app chat turn on the user's own ``codex`` CLI (SKY-1286).

The same shape as ``claude_code``: the sign-in check, the model rows, the
argv, the environment and the ``codex exec --json`` parser.

Skynet never reads the CLI's credentials. The sign-in state comes only from
``codex login status``, and the CLI reads its own login from its own home.

What keeps the turn to Skynet's tools, checked on codex-cli 0.177.4:

* ``--disable`` turns off the shell, exec, image, browser, computer-use,
  app, plugin, hook, memory and subagent tools; ``web_search="disabled"``
  turns off web search. ``--ignore-user-config`` drops the user's own MCP
  servers and settings; ``--ignore-rules`` drops their exec rules.
* ``apply_patch`` stays in the tool list: no flag removes it. The
  ``read-only`` sandbox with ``approval_policy="never"`` refuses its
  writes, and the turn runs in an empty temporary folder.
* Codex 0.177 calls every tool through its code-mode host, so that feature
  stays on; turned off, the CLI fails closed and calls no tool at all.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.local.claude_code import MCP_SERVER_NAME, find_cli, search_path
from core.local.cli_catalog import CLI_LABELS, CLI_MODELS, cli_efforts, parse_codex_models
from core.local.cli_probe import cli_env

CODEX_CLI_PREFIX = "codex-cli/"
# The CLI reads the MCP bearer token from this variable, so the token stays out of argv.
TOKEN_ENV = "SKYNET_MCP_TOKEN"
_PROBE_TIMEOUT_SECONDS = 15.0
# An approval can wait for the user for a long time; Codex's default MCP
# tool timeout would end the call first.
_MCP_TOOL_TIMEOUT_SECONDS = 24 * 60 * 60
# ``ultra`` only adds subagents, which a chat turn keeps off.
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Feature flags (``codex features list``) whose tools act outside Skynet's tools.
_DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "view_image",
    "sleep_tool",
    "apps",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "image_generation",
    "in_app_browser",
    "multi_agent",
    "memories",
    "plugins",
    "remote_plugin",
    "hooks",
    "goals",
    "tool_suggest",
    "skill_mcp_dependency_install",
    "workspace_dependencies",
)


def is_codex_cli_model(name: str | None) -> bool:
    """Tell whether a composer pick names a model on the host ``codex`` CLI.

    Args:
        name: The composer's model pick.

    Returns:
        Whether it starts with ``codex-cli/``.
    """
    return str(name or "").strip().startswith(CODEX_CLI_PREFIX)


def find_codex() -> str | None:
    """Find the host ``codex`` binary.

    Returns:
        The binary's absolute path, or ``None`` when it is not installed.
    """
    return find_cli("codex")


def codex_env(token: str | None = None) -> dict[str, str]:
    """Return the environment a ``codex`` process gets.

    It is the probe allow-list, so no provider key or Skynet secret reaches
    the CLI, and the CLI uses its own sign-in from HOME.

    Args:
        token: The turn's MCP bearer token, or ``None`` for a probe.

    Returns:
        The environment.
    """
    return {**cli_env(), "PATH": search_path(), **({TOKEN_ENV: token} if token else {})}


def _run(binary: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run one ``codex`` probe command with no input.

    Args:
        binary: The ``codex`` binary.
        *args: The subcommand and its arguments.

    Returns:
        The finished process, or ``None`` when it could not start or timed out.
    """
    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            env=codex_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def codex_signed_in(binary: str) -> bool:
    """Ask the CLI whether it is signed in.

    Args:
        binary: The ``codex`` binary.

    Returns:
        Whether ``codex login status`` exits 0 and reports a login.
    """
    result = _run(binary, "login", "status")
    if result is None or result.returncode != 0:
        return False
    return (result.stdout + result.stderr).strip().startswith("Logged in")


def _listed_efforts(text: str) -> dict[str, tuple[str, ...]]:
    """Read each model's effort levels from ``codex debug models``.

    Args:
        text: The command's JSON output.

    Returns:
        The levels a chat turn can send, by model name; empty for unexpected output.
    """
    try:
        rows = json.loads(text).get("models")
    except (ValueError, AttributeError):
        return {}
    efforts: dict[str, tuple[str, ...]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("slug"), str):
            continue
        levels = row.get("supported_reasoning_levels")
        named = (
            {level.get("effort") for level in levels if isinstance(level, dict)} if isinstance(levels, list) else set()
        )
        efforts[row["slug"]] = tuple(level for level in _EFFORTS if level in named)
    return efforts


def codex_cli_models() -> list[dict[str, Any]]:
    """List the Codex models when the host CLI is installed and signed in.

    The list comes from ``codex debug models``, in the CLI's picker order.
    When that command fails, the catalog's Codex rows stand in.

    Returns:
        ``{value, label, provider, reasoning_efforts}`` rows, or ``[]``.
    """
    binary = find_codex()
    if binary is None or not codex_signed_in(binary):
        return []
    result = _run(binary, "debug", "models")
    text = result.stdout if result is not None and result.returncode == 0 else ""
    listed = parse_codex_models(text)
    if listed:
        efforts = _listed_efforts(text)
        pairs = [(name, label, efforts.get(name, ())) for name, label in listed]
    else:
        pairs = [
            (CLI_MODELS["codex"][slug], label, cli_efforts("codex", slug))
            for slug, label in CLI_LABELS["codex"].items()
        ]
    return [
        {"value": f"{CODEX_CLI_PREFIX}{name}", "label": label, "provider": "openai", "reasoning_efforts": list(levels)}
        for name, label, levels in pairs
    ]


def _toml_string(text: str) -> str:
    """Quote text as a TOML basic string for a ``-c`` override.

    Args:
        text: The text.

    Returns:
        The quoted string. JSON escapes are valid TOML; DEL is the one
        character TOML refuses raw that JSON leaves as is.
    """
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def codex_argv(binary: str, model: str, effort: str | None, workdir: Path, url: str, instructions: str) -> list[str]:
    """Build the argv of one ``codex exec`` turn.

    The prompt goes in on stdin. The module docstring says which flags keep
    the turn to Skynet's tools.

    Args:
        binary: The ``codex`` binary.
        model: The composer pick, ``codex-cli/<model>``.
        effort: The composer's effort; one the CLI does not name is left out.
        workdir: The turn's empty work folder.
        url: The turn's MCP endpoint.
        instructions: The program's instructions.

    Returns:
        The argv.
    """
    server = f"mcp_servers.{MCP_SERVER_NAME}"
    overrides = [
        'approval_policy="never"',
        'web_search="disabled"',
        "check_for_update_on_startup=false",
        f"{server}.url={_toml_string(url)}",
        f'{server}.bearer_token_env_var="{TOKEN_ENV}"',
        # Skynet's own approval wrappers gate each tool; Codex's prompt cannot reach the user here.
        f'{server}.default_tools_approval_mode="approve"',
        f"{server}.tool_timeout_sec={_MCP_TOOL_TIMEOUT_SECONDS}",
        f"developer_instructions={_toml_string(instructions)}",
        *([f'model_reasoning_effort="{effort}"'] if effort in _EFFORTS else []),
    ]
    return [
        binary,
        "exec",
        "--json",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--cd",
        str(workdir),
        "--model",
        model.strip().removeprefix(CODEX_CLI_PREFIX),
        *(arg for feature in _DISABLED_FEATURES for arg in ("--disable", feature)),
        *(arg for override in overrides for arg in ("-c", override)),
        "-",
    ]


class CodexStream:
    """Turn the CLI's ``exec --json`` events into the chat's SSE events.

    ``codex exec`` sends each message whole, not in parts. Each message
    replaces the one before it on screen: an earlier one was a progress
    note, and the last one is the reply.
    """

    def __init__(self, emit: Callable[[dict], None]) -> None:
        """Bind the parser to the turn's emitter.

        Args:
            emit: The SSE emitter.
        """
        self._emit = emit
        self._shown = False
        self._last: str | None = None
        self.reply: str | None = None
        self.error: str | None = None

    def feed(self, line: bytes) -> None:
        """Read one stdout line.

        Args:
            line: One JSON event; other lines are skipped.
        """
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if kind == "item.started" and item.get("type") == "mcp_tool_call":
            self._clear()
        elif kind == "item.completed" and item.get("type") == "agent_message" and item.get("text"):
            self._clear()
            self._last = str(item["text"])
            self._shown = True
            self._emit({"event": "message_patch", "data": {"chunk": self._last}})
        elif kind == "item.completed" and item.get("type") == "reasoning" and item.get("text"):
            self._emit({"event": "reasoning_patch", "data": {"chunk": str(item["text"])}})
        elif kind == "turn.completed":
            self.reply = self._last or ""
        elif kind == "turn.failed":
            self.error = str((event.get("error") or {}).get("message") or "the turn failed")
        elif kind == "error" and event.get("message"):
            self.error = str(event["message"])

    def _clear(self) -> None:
        """Take the shown message off the screen before the next one."""
        if self._shown:
            self._shown = False
            self._emit({"event": "message_reset", "data": {}})
