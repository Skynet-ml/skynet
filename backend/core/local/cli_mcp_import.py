"""Find the MCP servers that the user's own coding CLIs already have on this Mac.

Each CLI keeps its user-level servers in one config file with its own field
names. This module reads those files and gives every server in the shape of the
Mac's own list (:mod:`core.local.local_mcp`). It starts no CLI and changes no
CLI file. Project-level servers do not come in, because they belong to one folder;
:func:`project_servers` reads them so that a chat there gets no server twice.

The values of environment variables and headers can be keys, so they come back
apart from the config fields. The caller keeps them in the Keychain, and no
value goes into a log line. A server with a key in its URL or command stays
out, because the list shows and stores those fields as plain text.

A server never comes in with more rights than its CLI gave it: its tool filter
comes along, and a limit that the list cannot hold leaves the server off.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import re
import tomllib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

_NAME_LENGTH = 40
# ``${NAME}`` and ``${NAME:-default}`` as Claude Code writes them, and ``{env:NAME}`` as OpenCode does.
_REFERENCE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}|\{env:(\w+)\}")
_OPEN_REFERENCE = re.compile(r"\$\{|\{(?:env|file):")
# A rule of an organization knows only the form of Claude Code.
_RULE_REFERENCE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")
_RULE_ADDRESS = re.compile(
    r"(?:(?P<scheme>[^:/?#]*)://)?(?:[^/?#@]*@)?(?P<host>\[[^\]/?#@]*\]|[^:/?#@]*)(?::(?P<port>[^/?#@]*))?(?P<rest>[/?].*)?",
    re.DOTALL,
)
_PLAIN_VALUE = re.compile(r"[\w.-]*")
_PORTS = {"http": 80, "https": 443}
_COMMENT = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
_LAST_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', re.DOTALL)
# A field of another type means that the entry is not what it seems, so the whole entry stays out.
_FIELD_TYPES: tuple[tuple[tuple[type, ...], tuple[str, ...]], ...] = (
    ((bool,), ("enabled", "disabled")),
    ((str,), ("type", "url", "httpUrl", "serverUrl", "cwd", "bearer_token_env_var", "headersHelper")),
    ((str, list), ("command",)),
    ((list,), ("args", "env_vars")),
    ((dict,), ("env", "environment", "headers", "http_headers", "env_http_headers")),
    ((int, float), ("startup_timeout_sec", "tool_timeout_sec")),
)
_ALLOWED_TOOLS = ("enabled_tools", "enabledTools", "tools")
_DENIED_TOOLS = ("disabled_tools", "disabledTools")
# A flag whose next word is a key, such as ``--api-key``.
_KEY_FLAG = re.compile(r"-.*(?:key|token|secret|password|passwd)|--?(?:.*[-_])?(?:pat|auth|pwd|bearer)", re.IGNORECASE)
# ``name=key``, ``name: key``, ``Bearer key``, and the password of a URL.
_KEY_IN_TEXT = re.compile(
    r"(?:key|token|secret|password|passwd|pwd|pat|auth|authorization)[\"']?\s*[=:]\s*\S|bearer\s+\S|://[^/\s@]*:[^/\s@]+@",
    re.IGNORECASE,
)
# The key forms of well-known services, and long random text.
_KEY = re.compile(
    r"(?:sk|pk|rk|gh[a-z]|github_pat|glpat|xox[a-z]|hf|npm|pypi)[-_][\w-]{6,}|AKIA\w{8,}|eyJ[\w-]{8,}"
    r"|(?=\w*\d)(?=\w*[a-z])(?=\w*[A-Z])\w{24,}|(?=\w*\d)(?=\w*[A-Za-z])[A-Za-z0-9]{24,}"
)


def _identity(source: str, name: str) -> str:
    """Return the text that stands for one server of one CLI.

    Args:
        source: The CLI name.
        name: The server's name, as :func:`_server_name` gives it.

    Returns:
        The text.
    """
    return f"{source}:{name}"


@dataclass(frozen=True)
class FoundServer:
    """One server of a CLI: its config fields, and its secret values apart from them."""

    config: dict[str, Any]
    values: dict[str, str] = field(default_factory=dict, repr=False)
    # The CLI itself has it off. ``enabled`` does not tell: the import has each command off at first.
    off: bool = False
    # The names of the app's environment variables whose values are in ``values``.
    used_env: list[str] = field(default_factory=list)

    @property
    def identity(self) -> str:
        """Return what stays the same when the user changes the server in the CLI.

        Returns:
            The CLI and the server's name. It holds no part of the URL or command, where a key can hide.
        """
        return _identity(self.config["source"], self.config["name"])


@dataclass(frozen=True)
class CliServers:
    """All that the CLIs' files hold: the servers that can come in, and what else is there."""

    servers: list[FoundServer]
    # The identity of each entry, also of one that Skynet cannot use.
    names: set[str]
    # The CLIs with a file that cannot be read, so a server that is not in ``names`` can still be there.
    unread: set[str]


def place_mark(url: str | None, command: str | None, args: list[str]) -> str:
    """Return one text for the URL or the command line of a server.

    The import's first version kept this mark in its record, so its form must stay.

    Args:
        url: The URL of a remote server.
        command: The command of a command server.
        args: The command's arguments.

    Returns:
        The same text for the same place, whatever CLI or name the server has.
    """
    place = [url.rstrip("/")] if url else [command, *args]
    return hashlib.sha256(json.dumps(place).encode()).hexdigest()


def config_files(home: Path, environ: Mapping[str, str]) -> list[tuple[str, Path, str, Path | None]]:
    """Return the config files to read, in the order that settles a name used twice.

    Args:
        home: The user's home folder.
        environ: The app's environment, which can move the Claude Code and Codex folders.

    Returns:
        The CLI name, the file, the key of its server table, and the second file
        that can turn servers off.
    """
    claude = Path(environ.get("CLAUDE_CONFIG_DIR") or home)
    claude_settings = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "settings.json"
    gemini = home / ".gemini"
    opencode = home / ".config" / "opencode"
    codex = Path(environ.get("CODEX_HOME") or home / ".codex")
    return [
        ("Claude Code", claude / ".claude.json", "mcpServers", claude_settings),
        ("Codex", codex / "config.toml", "mcp_servers", None),
        ("Copilot", home / ".copilot" / "mcp-config.json", "mcpServers", None),
        ("Kiro", home / ".kiro" / "settings" / "mcp.json", "mcpServers", None),
        ("Antigravity", gemini / "config" / "mcp_config.json", "mcpServers", None),
        ("Antigravity", gemini / "antigravity" / "mcp_config.json", "mcpServers", None),
        ("OpenCode", opencode / "opencode.jsonc", "mcp", opencode / "opencode.json"),
        ("OpenCode", opencode / "opencode.json", "mcp", opencode / "opencode.jsonc"),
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
        The values as texts, or ``None`` when this app cannot fill in a reference.
    """
    resolved = {}
    for name, value in values.items():
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(value)
        for match in _REFERENCE.finditer(text):
            if (match[1] or match[3]) not in environ and match[2] is None:
                return None
        if _OPEN_REFERENCE.search(_REFERENCE.sub("", text)):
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


def _tool_names(value: object) -> list[str] | None:
    """Read one tool list as exact names, which is all that the list's own filter knows.

    Args:
        value: The list in the CLI's config.

    Returns:
        The names, or ``None`` when the value is something else or holds a pattern.
    """
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return None if any(re.search(r"[*?\[]", name) for name in value) else value


def _tool_filter(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Read the tool filter of one server, whatever CLI it comes from.

    Args:
        raw: The server's table.

    Returns:
        The ``enabled_tools`` and ``disabled_tools`` fields, or ``None`` when they cannot hold the filter.
    """
    fields: dict[str, Any] = {}
    for target, keys in (("enabled_tools", _ALLOWED_TOOLS), ("disabled_tools", _DENIED_TOOLS)):
        for key in keys:
            value = raw.get(key)
            # Copilot writes ``["*"]`` for all tools. In Codex and Antigravity ``tools`` holds settings, not a filter.
            if value is None or (key == "tools" and (isinstance(value, dict) or value == ["*"])):
                continue
            names = _tool_names(value)
            if names is None or target in fields:
                return None
            fields[target] = names
    return fields


def _touches(pattern: str, prefix: str) -> bool:
    """Tell whether a tool pattern can match a tool of one server.

    Args:
        pattern: The pattern, with ``*`` as a wildcard.
        prefix: The start of the server's tool names.

    Returns:
        Whether a match is possible.
    """
    literal = re.split(r"[*?]", pattern)[0]
    return literal.startswith(prefix) or (literal != pattern and prefix.startswith(literal))


def _denied(data: dict[str, Any]) -> list[str]:
    """Read the tool patterns that an OpenCode file turns off.

    Args:
        data: The config file.

    Returns:
        The patterns.
    """
    permission = data.get("permission")
    rules = data.get("permissions")
    patterns = [pattern for pattern, on in _table(data.get("tools")).items() if on is False]
    # A tool's permission is one word, or a table of words by argument.
    patterns += [
        pattern
        for pattern, effect in (permission if isinstance(permission, dict) else {"*": permission}).items()
        if effect == "deny" or "deny" in _table(effect).values()
    ]
    patterns += [
        str(rule.get("action"))
        for rule in (rules if isinstance(rules, list) else [])
        if isinstance(rule, dict) and rule.get("effect") == "deny"
    ]
    return patterns


def _limited_elsewhere(source: str, name: str, raw: dict[str, Any], data: dict[str, Any], second: object) -> bool:
    """Tell whether a CLI limits a server outside the server's own table.

    Args:
        source: The CLI name.
        name: The server's name in the CLI.
        raw: The server's table.
        data: The config file.
        second: The content of the second file; ``None`` when it cannot be read.

    Returns:
        Whether a rule turns the server or some of its tools off.
    """
    if second is None:
        return True
    tool_name = re.sub(r"[^A-Za-z0-9_-]", "_", name)
    if source == "Claude Code":
        settings = _table(second)
        rules = _strings(_table(settings.get("permissions")).get("deny"))
        denied = settings.get("deniedMcpServers")
        return any(rule == f"mcp__{tool_name}" or _touches(rule, f"mcp__{tool_name}__") for rule in rules) or any(
            rule.get("serverName") == name or fnmatchcase(str(raw.get("url")), str(rule.get("serverUrl")))
            for rule in (denied if isinstance(denied, list) else [])
            if isinstance(rule, dict)
        )
    if source == "OpenCode":
        # OpenCode merges its two files.
        return any(_touches(pattern, f"{tool_name}_") for part in (data, _table(second)) for pattern in _denied(part))
    return False


def _holds_key(words: list[str]) -> bool:
    """Tell whether a URL or a command line seems to hold a key.

    Args:
        words: The URL, or the command and its arguments.

    Returns:
        Whether one of the words looks like a key, or follows the name of one.
    """
    return any(
        _KEY_IN_TEXT.search(word)
        or any(_KEY.fullmatch(piece) for piece in re.split(r"[\s/=:,.@&?#]", word))
        or (i > 0 and not word.startswith("-") and _KEY_FLAG.fullmatch(words[i - 1]))
        for i, word in enumerate(words)
    )


def _read_server(
    source: str, raw_name: str, raw: dict[str, Any], environ: Mapping[str, str], root: Path | None = None
) -> FoundServer | None:
    """Read one server of any CLI.

    A command server comes in turned off: each chat starts every server that is
    on, and one CLI config can hold tens of commands. The same goes for a server
    whose headers come from a command.

    Args:
        source: The CLI name.
        raw_name: The server's name in the CLI.
        raw: The server's table.
        environ: The app's environment.
        root: The folder of the plugin that brings the server. Its own path is no key, also with a long
            version in it.

    Returns:
        The server, or ``None`` when Skynet cannot run it.

    Raises:
        TypeError: When a field has a wrong type.
    """
    for types, fields in _FIELD_TYPES:
        for value in (raw.get(name) for name in fields):
            if value is not None and (not isinstance(value, types) or (isinstance(value, bool) and bool not in types)):
                raise TypeError("a field has a wrong type")
    tools = _tool_filter(raw)
    on = raw.get("enabled") is not False and raw.get("disabled") is not True and tools is not None
    config: dict[str, Any] = {"name": _server_name(raw_name), "source": source, "enabled": on, **(tools or {})}
    url = raw.get("url") or raw.get("httpUrl") or raw.get("serverUrl")
    words: list[Any]
    if isinstance(url, str) and url and raw.get("type") != "sse":
        words = [url]
        config |= {"type": "http", "url": url}
        if isinstance(raw.get("bearer_token_env_var"), str):
            config["bearer_token_env_var"] = raw["bearer_token_env_var"]
        if raw.get("headersHelper"):
            config |= {"headers_helper": raw["headersHelper"], "enabled": False}
            words += str(raw["headersHelper"]).split()
        headers = {**_table(raw.get("headers")), **_table(raw.get("http_headers"))}
        headers |= {key: f"${{{variable}}}" for key, variable in _table(raw.get("env_http_headers")).items()}
        table = headers
    else:
        # OpenCode writes the command and its arguments as one list.
        command = raw.get("command")
        words = command if isinstance(command, list) else [command, *(raw.get("args") or [])]
        if not words or not words[0]:
            return None
        if not all(isinstance(word, str) for word in words):
            raise TypeError("a command line holds texts only")
        config |= {"type": "stdio", "command": words[0], "args": words[1:], "enabled": False}
        # Codex names a variable as a text, or as a table that can also mean one on another computer.
        names = raw.get("env_vars")
        config["env"] = _strings(
            [
                item.get("name") if isinstance(item, dict) and item.get("source") != "remote" else item
                for item in (names if isinstance(names, list) else [])
            ]
        )
        if isinstance(raw.get("cwd"), str):
            config["cwd"] = raw["cwd"]
        table = {**_table(raw.get("environment")), **_table(raw.get("env"))}
    values = _resolve(table, environ)
    if not config["name"] or values is None or any(_OPEN_REFERENCE.search(word) for word in words):
        return None
    if _holds_key([word.replace(str(root), "") for word in words] if root else words):
        logger.info("An MCP server of %s has a key in its URL or command and is skipped.", source)
        return None
    for key in ("startup_timeout_sec", "tool_timeout_sec"):
        if raw.get(key) is not None:
            config[key] = raw[key]
    config["secret_names"] = sorted(values)
    # Also a name with no value now: the variable can get one later.
    used_env = sorted({match[1] or match[3] for match in _REFERENCE.finditer(json.dumps(table, ensure_ascii=False))})
    return FoundServer(config, values, off=not on, used_env=used_env)


def _load(source: str, path: Path) -> object:
    """Read one config file of a CLI.

    Args:
        source: The CLI name.
        path: The file.

    Returns:
        The content; an empty table for a missing file, ``None`` for one that cannot be read.
    """
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".toml":
            return tomllib.loads(text)
        # OpenCode allows comments and a comma after the last item. A text can hold both, and stays.
        text = _COMMENT.sub(lambda match: match[1] or " ", text)
        return json.loads(_LAST_COMMA.sub(lambda match: match[1] or "", text))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as error:
        logger.info("The MCP servers of %s cannot be read: %s", source, type(error).__name__)
        return None


def find_servers(home: Path, environ: Mapping[str, str]) -> CliServers:
    """Read the user-level MCP servers of every CLI on this Mac.

    Args:
        home: The user's home folder.
        environ: The app's environment.

    Returns:
        The servers in file order, one for each CLI and name, and what else the files hold.
    """
    found: dict[str, FoundServer] = {}
    names: set[str] = set()
    unread: set[str] = set()
    for source, path, key, second_path in config_files(home, environ):
        content = _load(source, path)
        data = _table(content)
        table = _table(data.get(key))
        if not isinstance(content, dict) or not isinstance(data.get(key, {}), dict):
            unread.add(source)
        if not table:
            continue
        second = _load(source, second_path) if second_path else {}
        if source == "OpenCode":
            # The current form has one more level than the old one.
            table = {**table, **_table(table.get("servers"))}
        for name, raw in table.items():
            names.add(_identity(source, _server_name(name)))
            try:
                server = _read_server(source, name, raw, environ) if isinstance(raw, dict) else None
                limited = server is not None and _limited_elsewhere(source, name, raw, data, second)
            except Exception as error:
                # One bad entry must not stop the others. The message can hold a value, so only the type goes out.
                logger.info("An MCP server of %s cannot be read and is skipped: %s", source, type(error).__name__)
                continue
            if server is None:
                continue
            if limited:
                server.config["enabled"] = False
                server = replace(server, off=True)
            found.setdefault(server.identity, server)
    return CliServers(list(found.values()), names, unread)


def own_servers(
    source: str,
    path: Path,
    environ: Mapping[str, str],
    keys: Sequence[str] = ("mcpServers",),
    limits: Sequence[object] = (),
) -> list[FoundServer]:
    """Read the servers of one CLI file, also of a CLI whose servers the import does not take.

    Args:
        source: The CLI name.
        path: The file.
        environ: The app's environment.
        keys: The path of keys to the servers in the file.
        limits: The content of the other files that can turn a server off.

    Returns:
        The servers that Skynet can read.
    """
    servers = []
    data = found = _table(_load(source, path))
    for key in keys:
        found = _table(found.get(key))
    if source == "OpenCode":
        # The current form has one more level than the old one.
        found = {**found, **_table(found.get("servers"))}
    for name, raw in found.items():
        try:
            server = _read_server(source, name, raw, environ) if isinstance(raw, dict) else None
            if server and any(_limited_elsewhere(source, name, raw, data, limit) for limit in limits):
                server = replace(server, off=True)
        except Exception as error:
            # The message can hold a value, so only the type goes out.
            logger.info("An MCP server of %s cannot be read and is skipped: %s", source, type(error).__name__)
            continue
        if server is not None:
            servers.append(server)
    return servers


def project_servers(source: str, home: Path, environ: Mapping[str, str], folder: Path) -> list[FoundServer]:
    """Read the servers that a CLI loads from the files of a chat's folder.

    Args:
        source: The CLI name.
        home: The user's home folder.
        environ: The app's environment.
        folder: The chat's folder.

    Returns:
        The servers, the ones that win a name used twice last. Empty for a CLI whose rule Skynet cannot check:
        Copilot loads the files of a trusted folder only, and does not document where it keeps that trust.
    """
    folder = folder.resolve()
    parents = [folder, *folder.parents]
    root = next((at for at in parents if (at / ".git").exists()), folder)
    folders = parents[parents.index(root) :: -1]
    files = [(path, second) for name, path, _, second in config_files(home, environ) if name == source]
    if source == "Claude Code":
        state, settings = files[0]
        own = folder / ".claude"
        limits = [
            _load(source, path) for path in (settings, own / "settings.json", own / "settings.local.json") if path
        ]
        # Without a terminal Claude Code does not ask about these servers: it loads each one that no file rejects.
        rejected = {name for limit in limits for name in _strings(_table(limit).get("disabledMcpjsonServers"))}
        here = _table(_table(_table(_load(source, state)).get("projects")).get(str(folder)))
        off = {_server_name(name) for name in _strings(here.get("disabledMcpServers"))}
        shared = own_servers(source, folder / ".mcp.json", environ, limits=limits)
        private = own_servers(source, state, environ, ("projects", str(folder), "mcpServers"), limits)
        return [
            *(replace(s, off=s.off or s.config["name"] in off | {*map(_server_name, rejected)}) for s in shared),
            *(replace(s, off=s.off or s.config["name"] in off) for s in private),
        ]
    if source == "Codex":
        projects = _table(_table(_load(source, files[0][0])).get("projects"))
        levels = (_table(projects.get(str(at))).get("trust_level") for at in (folder, root))
        if next(filter(None, levels), None) != "trusted":
            return []
        return [s for at in folders for s in own_servers(source, at / ".codex/config.toml", environ, ("mcp_servers",))]
    if source == "OpenCode":
        names = ("opencode.json", "opencode.jsonc", ".opencode/opencode.json", ".opencode/opencode.jsonc")
        paths = [at / name for at in folders for name in names]
        limits = [_load(source, path) for path in [*paths, *(path for path, _ in files)]]
        return [s for path in paths for s in own_servers(source, path, environ, ("mcp",), limits)]
    return []


def _expand(text: str, environ: Mapping[str, str], *, widen: bool) -> str | None:
    """Fill in the variables of a rule of the organization or the user.

    Args:
        text: The text of the rule.
        environ: The variables.
        widen: Whether a value can also hold wildcards and separators, as in a rule that denies.

    Returns:
        The text, or ``None`` when a variable has no value or when its value would allow other addresses.
    """
    values = [environ.get(match[1], match[2]) for match in _RULE_REFERENCE.finditer(text)]
    if any(value is None or not (widen or _PLAIN_VALUE.fullmatch(value)) for value in values):
        return None
    return _RULE_REFERENCE.sub(lambda match: environ.get(match[1], match[2]), text)


def _glob(pattern: str, text: str) -> bool:
    """Match a text with a pattern in which only ``*`` is a wildcard; a ``?`` starts a query.

    Args:
        pattern: The pattern.
        text: The text.

    Returns:
        Whether the whole text fits.
    """
    return re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), text, re.DOTALL) is not None


def _address(url: str) -> tuple[str, str, int, str] | None:
    """Split the address of a server.

    Args:
        url: The address.

    Returns:
        The scheme, the host, the port and the rest without the fragment. ``None`` for an address that two
        programs can read in two ways, so that no rule can be sure about it.
    """
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").removesuffix("."), parts.port or _PORTS.get(parts.scheme)
    except ValueError:
        return None
    dots = {".", ".."} & {unquote(step) for step in parts.path.split("/")}
    if not host or port is None or dots or "%" in host or not url.isascii() or re.search(r"[\\\s\x00-\x1f]", url):
        return None
    return parts.scheme, host, port, (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _fits_address(rule: str, url: str) -> bool:
    """Tell whether a ``serverUrl`` rule names an address.

    A ``*`` in the scheme, host or port never reaches into the next part. Without a port, a full host means
    the default port of the scheme, and a host with a ``*`` means every port. Without a path, all paths fit.

    Args:
        rule: The rule, with its variables filled in.
        url: The server's address.

    Returns:
        Whether the address fits.
    """
    address, parts = _address(url), _RULE_ADDRESS.fullmatch(rule)
    if address is None or parts is None:
        return False
    scheme, host, port, rest = address
    wanted = parts["host"].strip("[]").removesuffix(".").lower()
    any_port = parts["port"] == "*" or (parts["port"] is None and "*" in wanted)
    return (
        _glob((parts["scheme"] or "*").lower(), scheme)
        and _glob(wanted, host)
        and (any_port or str(port) == (parts["port"] or str(_PORTS.get(scheme))))
        and (not parts["rest"] or _glob(parts["rest"], rest))
    )


def _fits(rule: object, name: str, config: Mapping[str, Any], environ: Mapping[str, str], *, deny: bool) -> str | None:
    """Tell by which key a rule of ``allowedMcpServers`` or ``deniedMcpServers`` names a server.

    Args:
        rule: The rule.
        name: The server's name in Claude Code.
        config: The server as Skynet runs it.
        environ: The variables that a rule can use.
        deny: Whether the rule denies the server.

    Returns:
        ``serverUrl``, ``serverCommand`` or ``serverName``; ``None`` when the rule is for another server.
    """
    entry = _table(rule)
    address, command = entry.get("serverUrl"), entry.get("serverCommand")
    if isinstance(address, str) and config.get("url"):
        address = _expand(address, environ, widen=deny)
        if address is not None and _fits_address(address, config["url"]):
            return "serverUrl"
    if isinstance(command, list) and config.get("command"):
        # A command must be the same word for word, so a value in it cannot allow more than one command.
        words = [_expand(word, environ, widen=True) for word in _strings(command)]
        if len(words) == len(command) and words == [config["command"], *config["args"]]:
            return "serverCommand"
    return "serverName" if entry.get("serverName") == name else None


def _policy_stops(
    name: str,
    config: Mapping[str, Any],
    managed: Mapping[str, Any],
    user: Mapping[str, Any],
    environ: Mapping[str, str],
) -> bool:
    """Tell whether the server rules of Claude Code keep a server off.

    Args:
        name: The server's name in Claude Code.
        config: The server as Skynet runs it.
        managed: The settings of the organization.
        user: The settings of the user.
        environ: The app's environment.

    Returns:
        Whether one of the two denies the server, or their lists of allowed servers do not have it. A list
        that is no list counts as a rule against the server.
    """
    sources = [managed] if managed.get("allowManagedMcpServersOnly") else [managed, user]
    denials = [part["deniedMcpServers"] for part in (managed, user) if part.get("deniedMcpServers") is not None]
    lists = [part["allowedMcpServers"] for part in sources if part.get("allowedMcpServers") is not None]
    if (denials or lists) and config.get("url") and _address(config["url"]) is None:
        return True
    environ = {**environ, **_texts(managed.get("env"))}
    # The user's own variables can make a rule deny more, but never allow more.
    wider = {**_texts(user.get("env")), **environ}
    if any(
        not isinstance(rules, list) or any(_fits(rule, name, config, wider, deny=True) for rule in rules)
        for rules in denials
    ):
        return True
    if not lists:
        return False
    allowed = [rule for rules in lists if isinstance(rules, list) for rule in rules]
    # With one rule for an address, a name alone no longer allows a remote server; the same for a command.
    key = "serverUrl" if config.get("url") else "serverCommand"
    strict = any(key in _table(rule) for rule in allowed)
    fits = (_fits(rule, name, config, environ, deny=False) for rule in allowed)
    return not any(fit == key or (fit and not strict) for fit in fits)


def _texts(value: object) -> dict[str, str]:
    """Keep the texts of a table.

    Args:
        value: A value from a config file.

    Returns:
        The entries whose value is a text.
    """
    return {key: text for key, text in _table(value).items() if isinstance(text, str)}


def read_plugin_server(
    source: str,
    plugin: str,
    name: str,
    raw: dict[str, Any],
    root: Path,
    home: Path,
    environ: Mapping[str, str],
    managed: Mapping[str, Any] | None,
) -> FoundServer | None:
    """Read one MCP server that a CLI's plugin brings, with the same care as the servers of the CLI's own config.

    Args:
        source: The CLI name.
        plugin: The plugin's name in the CLI.
        name: The server's name in the plugin.
        raw: The server's table, with the plugin's own paths filled in.
        root: The plugin's folder.
        home: The user's home folder.
        environ: The app's environment.
        managed: The organization's settings for Claude Code; ``None`` when a file of them cannot be read.

    Returns:
        The server, or ``None`` when Skynet cannot run it.
    """
    try:
        server = _read_server(source, name, raw, environ, root)
        if server is None or source != "Claude Code":
            return server
        settings = next(path for cli, _, _, path in config_files(home, environ) if cli == source and path)
        # Claude Code's own rules know a plugin's server by this name.
        full_name, rules = f"plugin:{plugin}:{name}", _load(source, settings)
        # Settings that cannot be read stay ``None``, which counts as a limit.
        limited = _policy_stops(full_name, server.config, _table(managed), _table(rules), environ) or any(
            _limited_elsewhere(source, full_name, raw, {}, part and {"permissions": _table(part).get("permissions")})
            for part in (managed, rules)
        )
        return replace(server, off=True) if limited else server
    except Exception as error:
        # One bad entry must not stop the others. The message can hold a value, so only the type goes out.
        logger.info("A plugin's MCP server of %s cannot be read and is skipped: %s", source, type(error).__name__)
        return None


def free_server_name(plugin: str, name: str, taken: Collection[str]) -> str:
    """Name a plugin's server that is new in the list.

    Args:
        plugin: The plugin's name.
        name: The server's name in the plugin, which :func:`read_plugin_server` accepted.
        taken: The names that the list has already.

    Returns:
        The server's own name when it is free, else one with the plugin's name, else one with a number.
    """
    own, full = _server_name(name), _server_name(f"{plugin}-{name}")
    numbered = (f"{own[: _NAME_LENGTH - 4]}-{number}" for number in itertools.count(2))
    return next(option for option in itertools.chain((own, full), numbered) if option and option not in taken)
