"""Find the MCP servers that the user's own coding CLIs already have on this Mac.

Each CLI keeps its user-level servers in one config file with its own field
names. This module reads those files and gives every server in the shape of the
Mac's own list (:mod:`core.local.local_mcp`). It starts no CLI and changes no
CLI file. Project-level servers stay out, because they belong to one folder.

The values of environment variables and headers can be keys, so they come back
apart from the config fields. The caller keeps them in the Keychain, and no
value goes into a log line.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_NAME_LENGTH = 40
# ``${NAME}`` and ``${NAME:-default}`` as Claude Code writes them, and ``{env:NAME}`` as OpenCode does.
_REFERENCE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}|\{env:(\w+)\}")


@dataclass(frozen=True)
class FoundServer:
    """One server of a CLI: its config fields, and its secret values apart from them."""

    config: dict[str, Any]
    values: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def target(self) -> str:
        """Return a hash of the URL or the command line, which can hold a key.

        Returns:
            The same text for the same server, whatever CLI or name it has.
        """
        config = self.config
        parts = [config["url"].rstrip("/")] if "url" in config else [config["command"], *config["args"]]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def config_files(home: Path, environ: Mapping[str, str]) -> list[tuple[str, Path, str]]:
    """Return the config files to read, in the order that settles a name used twice.

    Args:
        home: The user's home folder.
        environ: The app's environment, which can move the Claude Code and Codex folders.

    Returns:
        The CLI name, the file and the key of its server table.
    """
    claude = Path(environ.get("CLAUDE_CONFIG_DIR") or home)
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    return [
        ("Claude Code", claude / ".claude.json", "mcpServers"),
        ("Codex", codex / "config.toml", "mcp_servers"),
        ("Copilot", home / ".copilot" / "mcp-config.json", "mcpServers"),
        ("Kiro", home / ".kiro" / "settings" / "mcp.json", "mcpServers"),
        ("Gemini", home / ".gemini" / "settings.json", "mcpServers"),
        ("Antigravity", home / ".gemini" / "config" / "mcp_config.json", "mcpServers"),
        ("Antigravity", home / ".gemini" / "antigravity" / "mcp_config.json", "mcpServers"),
        ("OpenCode", home / ".config" / "opencode" / "opencode.json", "mcp"),
    ]


def _strings(value: object) -> list[str]:
    """Keep the texts of a list.

    Args:
        value: A value from a config file.

    Returns:
        The texts; empty when the value is not a list.
    """
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _table(value: object) -> dict[str, Any]:
    """Keep a table.

    Args:
        value: A value from a config file.

    Returns:
        The table; empty when the value is something else.
    """
    return value if isinstance(value, dict) else {}


def _resolve(values: Mapping[str, Any], environ: Mapping[str, str]) -> dict[str, str] | None:
    """Fill in the environment references of a table of values.

    Args:
        values: The variables or headers of one server.
        environ: The app's environment.

    Returns:
        The values as texts, or ``None`` when this app does not have a variable they name.
    """
    resolved = {}
    for name, value in values.items():
        text = str(value)
        for match in _REFERENCE.finditer(text):
            if (match[1] or match[3]) not in environ and match[2] is None:
                return None
        resolved[name] = _REFERENCE.sub(lambda match: environ.get(match[1] or match[3], match[2] or ""), text)
    return resolved


def _server_name(raw: str) -> str:
    """Turn a CLI's server name into one that Skynet accepts.

    Args:
        raw: The name in the CLI.

    Returns:
        The name; empty when nothing is left of it.
    """
    name = re.sub(r"^[^a-z]+", "", re.sub(r"[^a-z0-9_-]+", "-", raw.lower()))
    return name[:_NAME_LENGTH].rstrip("-")


def _read_server(source: str, raw_name: str, raw: dict[str, Any], environ: Mapping[str, str]) -> FoundServer | None:
    """Read one server of any CLI.

    A command server comes in turned off: each chat starts every server that is
    on, and one CLI config can hold tens of commands.

    Args:
        source: The CLI name.
        raw_name: The server's name in the CLI.
        raw: The server's table.
        environ: The app's environment.

    Returns:
        The server, or ``None`` when Skynet cannot run it.
    """
    name = _server_name(raw_name)
    on = raw.get("enabled") is not False and raw.get("disabled") is not True
    config: dict[str, Any] = {"name": name, "source": source, "enabled": on}
    url = raw.get("url") or raw.get("httpUrl") or raw.get("serverUrl")
    # OpenCode writes the command and its arguments as one list.
    command = raw.get("command")
    words = _strings(command) if isinstance(command, list) else [command, *_strings(raw.get("args"))]
    if isinstance(url, str) and url and raw.get("type") != "sse":
        if urlsplit(url).scheme not in ("http", "https") or "@" in urlsplit(url).netloc:
            return None
        config |= {"type": "http", "url": url}
        if isinstance(raw.get("bearer_token_env_var"), str):
            config["bearer_token_env_var"] = raw["bearer_token_env_var"]
        headers = {**_table(raw.get("headers")), **_table(raw.get("http_headers"))}
        headers |= {key: f"${{{variable}}}" for key, variable in _table(raw.get("env_http_headers")).items()}
        values = _resolve(headers, environ)
    elif words and isinstance(words[0], str) and words[0]:
        config |= {"type": "stdio", "command": words[0], "args": words[1:], "enabled": False}
        config["env"] = _strings(raw.get("env_vars"))
        if isinstance(raw.get("cwd"), str):
            config["cwd"] = raw["cwd"]
        values = _resolve({**_table(raw.get("environment")), **_table(raw.get("env"))}, environ)
    else:
        return None
    if not name or values is None or any(_REFERENCE.search(text) for text in [config.get("url", ""), *map(str, words)]):
        return None
    for key in ("startup_timeout_sec", "tool_timeout_sec", "enabled_tools", "disabled_tools"):
        if raw.get(key) is not None:
            config[key] = raw[key]
    config["secret_names"] = sorted(values)
    return FoundServer(config, values)


def find_servers(home: Path, environ: Mapping[str, str]) -> list[FoundServer]:
    """Read the user-level MCP servers of every CLI on this Mac.

    Args:
        home: The user's home folder.
        environ: The app's environment.

    Returns:
        The servers in file order. One server can appear once for each CLI that has it.
    """
    found = []
    for source, path, key in config_files(home, environ):
        try:
            text = path.read_text(encoding="utf-8")
            data = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            logger.info("The MCP servers of %s cannot be read: %s", source, type(error).__name__)
            continue
        for name, raw in _table(_table(data).get(key)).items():
            server = _read_server(source, name, raw, environ) if isinstance(raw, dict) else None
            if server is not None:
                found.append(server)
    return found
