"""Run the Mac app's own MCP servers: stdio commands and HTTP servers with a loopback OAuth sign-in (SKY-1237).

The behavior copies Codex and Claude Code. The config is a JSON file in the
local state folder. A stdio server starts on first use with a minimal
environment and stops when its run ends. An HTTP server gets static headers,
a header helper command, a bearer token from an environment variable, or an
OAuth sign-in in the system browser with a loopback redirect (RFC 8252).

The OAuth client is the pre-registered one, then a client ID metadata
document (CIMD), then dynamic client registration (DCR), in that order. The
sign-in uses PKCE S256 and the RFC 8707 ``resource``, and checks the RFC 9207
``iss``. Tokens stay in the Keychain under the server name and a URL hash,
bound to the issuer and the client; never in the config file or a log line.

The list also takes in the servers of the user's own CLIs by itself
(:mod:`core.local.cli_mcp_import`). The Keychain holds the values of their
variables and headers. A server that the user removes does not come back.
The servers of the CLIs' plugins (:mod:`core.local.installed_plugins`) follow
their plugin: only the plugin turns them on and off, or removes them. When an
update changes what a server runs, it stays off until the user turns it on here.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import logging
import ntpath
import os
import re
import secrets as secrets_module
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Collection, Generator, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import anyio
import httpx
from mcp import ClientSession
from mcp.client.auth.oauth2 import PKCEParameters
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_field_from_www_auth,
    extract_scope_from_www_auth,
    get_client_metadata_scopes,
    issuers_match,
)
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from mcp.shared.exceptions import McpError
from mcp.types import LATEST_PROTOCOL_VERSION, Implementation
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..billing.credential_safety import credential_fragments
from ..billing.mcp_broker import (
    McpNoAnswerError,
    McpServerError,
    McpToolsBroker,
    ToolCall,
    call_tool_once,
    server_words,
)
from ..billing.mcp_oauth_client import (
    NAME_PATTERN,
    McpOAuthError,
    callback_error_key,
    is_web_address,
    serves_client_documents,
)
from ..config import settings
from ..platform_compat import IS_WINDOWS, kill_tree, lock_file, new_group_kwargs
from . import cli_settings, wsl_engine
from .cli_mcp_import import (
    CliServers,
    FoundServer,
    config_files,
    find_servers,
    free_server_name,
    own_servers,
    place_mark,
    project_servers,
    read_plugin_server,
)
from .cli_probe import cli_env, cli_folder_env
from .installed_plugins import (
    InstalledPlugin,
    codex_folder,
    installed_plugins,
    managed_files,
    managed_settings,
    only_managed_servers,
    plugin_files,
    read_toml,
    slug_id,
    table,
)
from .keychain import SecretStore, secret_name, store_key
from .server_icons import IconSubject, find_icon, named_subject

logger = logging.getLogger(__name__)

CONFIG_FILE = "mcp_servers.json"
# What decides whose account a server uses, next to its URL or command.
_ACCOUNT_FIELDS = ("env", "cwd", "headers_helper", "bearer_token_env_var")
# What a listed server takes from its CLI again after a change there.
_CLI_FIELDS = ("type", "url", "command", "args", *_ACCOUNT_FIELDS)
# What the user sets on the server of a plugin; the plugin owns all else.
_PLUGIN_USER_FIELDS = frozenset({"tool_approvals", "oauth", "oauth_resource", "scopes"})
# What only the import of the plugins writes.
_PLUGIN_FIELDS = ("plugin", "plugin_server", "plugin_root", "plugin_revision", "waits_for_user", "used_env")
IMPORTED_FILE = "mcp_imported.json"
# The signs of the notes in the import's record; see ``_note_doubts``.
_GONE, _SETTLED, _DOUBT = "-", "+", "?"
STATUS_CONNECTED = "connected"
STATUS_NEEDS_AUTH = "needs_auth"
STATUS_FAILED = "failed"
STATUS_DISABLED = "disabled"

# The import's name for each CLI whose config it reads, by chat provider.
_CLI_SOURCES = {
    "claude-code": "Claude Code",
    "codex-cli": "Codex",
    "copilot": "Copilot",
    "kiro": "Kiro",
    "antigravity": "Antigravity",
    "opencode": "OpenCode",
}
# The CLIs that load one file: the variable that moves the folder, the folder in the home, and the file.
_CLI_FILES = {
    # Each account runs on a private profile that links this file only, not the older one that the import also reads.
    "antigravity": ("", ".gemini", "config/mcp_config.json"),
    "fx": ("FX_HOME", ".fx", "mcp.json"),
    "acp:cursor": ("", ".cursor", "mcp.json"),
    "acp:factory-droid": ("FACTORY_HOME_OVERRIDE", "", ".factory/mcp.json"),
    "acp:kimi-code": ("KIMI_CODE_HOME", ".kimi-code", "mcp.json"),
}
# The file of the same shape that a CLI also loads from the chat's folder.
_CLI_PROJECT_FILES = {
    "acp:cursor": ".cursor/mcp.json",
    "acp:factory-droid": ".factory/mcp.json",
    "kiro": ".kiro/settings/mcp.json",
}
# The issue asks for 60 s; Codex refreshes 30 s before expiry.
_REFRESH_LEAD_MS = 60_000
_LOGIN_TIMEOUT_SECONDS = 300.0
_HTTP_TIMEOUT = httpx.Timeout(15.0)
_HELPER_TIMEOUT_SECONDS = 10.0
# Windows opens any address with the program of its scheme, so ``file:`` or ``skynet:`` would start something else. A
# quote or a space could add an argument to the browser's command line.
_BROWSER_URL = re.compile(r"https?://[^\s\"<>]+", re.IGNORECASE)
# Python defines this option only on Windows, as the complement of SO_REUSEADDR (4).
_SO_EXCLUSIVEADDRUSE = ~4
# The listener binds 127.0.0.1 only, so an IPv6 loopback redirect would reach nothing.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
# The server list waits this long for its probes; a slower probe records its state later.
_LIST_PROBE_SECONDS = 10.0
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REFRESH_REFUSED = frozenset({"invalid_grant", "invalid_client", "unauthorized_client"})
_CALLBACK_OK = "Authentication complete. You may close this window."
_CALLBACK_INVALID = "Invalid OAuth callback"
_TOOL_FAILED = "The selected MCP endpoint could not complete the tool request."
# Claude Code desktop waits 2, 5, 15, 30, then 60 s between reconnects to a dropped MCP server.
_RESTART_BACKOFF_SECONDS = (2.0, 5.0, 15.0, 30.0, 60.0)


def callback_id(url: str) -> str:
    """Return the per-server callback id, as Codex derives it.

    Args:
        url: The MCP server URL.

    Returns:
        12 base64url characters from the first 9 bytes of a SHA-256 of the URL without its fragment.
    """
    digest = hashlib.sha256(url.split("#", 1)[0].encode()).digest()[:9]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _is_loopback_http(url: str) -> bool:
    """Tell whether a URL is a plain-HTTP loopback address.

    Args:
        url: The URL.

    Returns:
        Whether the scheme is ``http`` and the host is a loopback name.
    """
    parts = urlsplit(url)
    return parts.scheme == "http" and (parts.hostname or "") in _LOOPBACK_HOSTS


class OAuthSettings(BaseModel):
    """The pre-registered OAuth client of one server; the client secret lives in the Keychain."""

    model_config = ConfigDict(extra="forbid")

    client_id: str | None = Field(default=None, min_length=1, max_length=512)
    callback_port: int | None = Field(default=None, ge=1, le=65535)
    callback_url: str | None = None
    authorization_server_issuer: str | None = None

    @model_validator(mode="after")
    def _check(self) -> OAuthSettings:
        """Refuse a callback URL that the loopback listener cannot receive.

        Returns:
            The settings.

        Raises:
            ValueError: When the callback URL is not plain-HTTP loopback, or has no port to bind.
        """
        if self.callback_url is not None:
            if not _is_loopback_http(self.callback_url):
                raise ValueError("callback_url must be http on a loopback host")
            if urlsplit(self.callback_url).port is None and self.callback_port is None:
                raise ValueError("callback_url needs a port")
        return self


class ServerConfig(BaseModel):
    """One local MCP server, with the Codex and Claude Code fields."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: Literal["stdio", "http"]
    command: str | None = Field(default=None, min_length=1)
    args: list[str] = Field(default_factory=list)
    env: list[str] = Field(default_factory=list)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    headers_helper: str | None = Field(default=None, min_length=1)
    headers_helper_ttl_sec: int | None = Field(default=None, ge=0)
    bearer_token_env_var: str | None = None
    scopes: list[str] | None = None
    oauth_resource: str | None = None
    oauth: OAuthSettings | None = None
    startup_timeout_sec: float = Field(default=10.0, gt=0, le=600)
    tool_timeout_sec: float = Field(default=60.0, gt=0, le=3600)
    enabled_tools: list[str] | None = None
    disabled_tools: list[str] = Field(default_factory=list)
    enabled: bool = True
    tool_approvals: dict[str, Literal["auto", "prompt", "approve"]] = Field(default_factory=dict)
    # The CLI that the server came from, and the variables or headers whose values the Keychain holds.
    source: str | None = None
    secret_names: list[str] = Field(default_factory=list)
    # The server's name in that CLI, once the user gave it a new one there.
    cli_name: str | None = None
    # The plugin that brings the server, and the server's name in it. Only the plugin turns it on, off or removes it.
    plugin: str | None = None
    plugin_server: str | None = None
    # The plugin's folder, which has a new name after each update.
    plugin_root: str | None = None
    # A random id for what the server runs now. The user's "turn on" names it, so it is not for a later change.
    plugin_revision: str | None = None
    # The user did not approve yet what the server runs, so it stays off until the user turns it on here.
    waits_for_user: bool = False
    # The names of the app's environment variables whose values the plugin puts in its variables or headers.
    used_env: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ServerConfig:
        """Keep each transport's fields to that transport.

        Returns:
            The config.

        Raises:
            ValueError: When a field does not fit the transport.
        """
        http_only = (
            self.headers or self.headers_helper or self.bearer_token_env_var or self.scopes or self.oauth_resource
        )
        if self.type == "stdio" and (self.command is None or self.url is not None or http_only or self.oauth):
            raise ValueError("a stdio server needs a command and no HTTP fields")
        if self.type == "http" and (self.url is None or self.command is not None or self.args or self.env or self.cwd):
            raise ValueError("an HTTP server needs a URL and no stdio fields")
        names = [*self.env, *([self.bearer_token_env_var] if self.bearer_token_env_var else [])]
        if not all(_ENV_NAME.match(name) for name in names):
            raise ValueError("environment variable names only")
        return self


def _approval_form(config: ServerConfig, values: Mapping[str, str] | None = None) -> dict[str, list[Any]]:
    """Return what the user approves about a plugin's server: what it runs, and which values of the user go where.

    This is the one rule for the gate, the compare and the text on the screen. A new field that decides one of
    these things belongs here.

    Args:
        config: The server.
        values: Its variables or headers. With them the form is for a compare only: it holds the values, and it is
            the same for each version folder of the plugin. Without them it holds their names and can go out.

    Returns:
        The parts by field; empty for a server that runs nothing here and gets no variable of the app's
        environment, which needs no approval.
    """

    def neutral(text: str) -> str:
        """Put a fixed mark in place of the plugin's folder.

        Args:
            text: A part of the form.

        Returns:
            The part without the folder, or as it is in a form for the screen.
        """
        return text if values is None or not config.plugin_root else text.replace(config.plugin_root, "\0")

    bearer = [config.bearer_token_env_var] if config.bearer_token_env_var else []
    environment = {*config.env, *config.used_env, *bearer}
    if not (config.command or config.headers_helper or environment):
        return {}
    fields = {
        "command": [config.command, *config.args],
        "headers_helper": [config.headers_helper],
        "cwd": [config.cwd],
        "url": [config.url],
        "environment": sorted(environment),
    }
    form: dict[str, list[Any]] = {
        field: [neutral(part) for part in parts if part is not None] for field, parts in fields.items()
    }
    form["values"] = [
        name if values is None else (name, neutral(values[name]) if name in values else None)
        for name in config.secret_names
    ]
    return {field: parts for field, parts in form.items() if parts}


@dataclass
class _State:
    """The last known state of one server; never a token."""

    status: str | None = None
    error: str | None = None
    tools: list[str] | None = None
    authorization_url: str | None = None
    # What the server says about itself, with the addresses of its icons.
    info: Implementation | None = None


@dataclass
class _Plan:
    """What discovery found about one server's authorization server."""

    issuer: str
    metadata: OAuthMetadata
    resource: str
    scope: str | None
    scope_discovered: bool
    iss_supported: bool


@dataclass
class _Client:
    """The OAuth client of one sign-in attempt."""

    client_id: str
    client_secret: str | None = None


@dataclass
class _Attempt:
    """One authorization request and its loopback listener."""

    plan: _Plan
    client: _Client
    redirect_uri: str
    state: str
    verifier: str
    url: str
    server: _CallbackServer
    thread: threading.Thread = field(repr=False)


class _CallbackHandler(BaseHTTPRequestHandler):
    """Take the browser's redirect, as the Codex loopback listener does."""

    def do_GET(self) -> None:
        """Answer one callback; keep listening after a request that is not the right one."""
        server = cast(_CallbackServer, self.server)
        parts = urlsplit(self.path)
        params = {key: values[0] for key, values in parse_qs(parts.query).items()}
        if parts.path != server.expected_path or params.get("state") != server.state:
            self._reply(400, _CALLBACK_INVALID)
            return
        if "error" in params:
            self._reply(400, f"OAuth error: {params['error']}")
            server.finish({"error": params["error"]})
            return
        if not params.get("code"):
            self._reply(400, _CALLBACK_INVALID)
            return
        self._reply(200, _CALLBACK_OK)
        server.finish({"code": params["code"], "iss": params.get("iss")})

    def _reply(self, status: int, text: str) -> None:
        """Send a short plain-text answer.

        Args:
            status: HTTP status.
            text: The body.
        """
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Log nothing: the request line holds the authorization code.

        Args:
            format: Unused.
            *args: Unused.
        """


class _CallbackServer(socketserver.TCPServer):
    """A one-shot loopback listener; TCPServer skips HTTPServer's slow host-name lookup."""

    allow_reuse_address = True

    def __init__(self, port: int, expected_path: str, state: str) -> None:
        """Bind 127.0.0.1 only.

        Args:
            port: The port, or 0 for any free port.
            expected_path: The redirect path.
            state: The OAuth state the redirect must carry.
        """
        super().__init__(("127.0.0.1", port), _CallbackHandler)
        self.expected_path = expected_path
        self.state = state
        self.result: dict[str, Any] | None = None
        self.done = threading.Event()

    def server_bind(self) -> None:
        """Bind the port, on Windows only when no other program can use it too."""
        if IS_WINDOWS:
            # SO_REUSEADDR on Windows lets two programs listen on one port, so a busy port would give no error.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, _SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def finish(self, result: dict[str, Any]) -> None:
        """Keep the first result and wake the sign-in.

        Args:
            result: The code and ``iss``, or the provider error.
        """
        if not self.done.is_set():
            self.result = result
            self.done.set()


def _replace_file(path: Path, data: Any) -> None:
    """Write a JSON file in one step, readable only by the user.

    Args:
        path: The file.
        data: The new content.
    """
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temp_name).replace(path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def _read_record(path: Path) -> set[str]:
    """Read the record of the CLIs' servers that came in once.

    A record that cannot be read stops the import: without it, no one knows
    which servers the user removed.

    Args:
        path: The file.

    Returns:
        The identity of each server. A record of the import's first version also
        holds the :func:`place_mark` of each server that it read.

    Raises:
        ValueError: When the file holds something else.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    entries = json.loads(text)
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise ValueError("not a list of texts")
    return set(entries)


def _origin(url: str | None) -> tuple[str, str | None, int | None] | None:
    """Return the scheme, host and port that a URL sends its requests to.

    Args:
        url: The URL, or ``None`` for a command server.

    Returns:
        The three parts, with the scheme's own port when the URL names none, or
        ``None`` when no request can go to the URL.
    """
    if url is None or not is_web_address(url):
        return None
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or {"http": 80, "https": 443}.get(parts.scheme)


def _modified(path: Path) -> int:
    """Return when a file changed last.

    Args:
        path: The file.

    Returns:
        The time in nanoseconds, or 0 when the file is missing or closed to this user.
    """
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _unreadable(path: Path) -> bool:
    """Tell whether a file or folder is there but does not give its content.

    Args:
        path: A JSON or TOML file, or a folder.

    Returns:
        True for one that is closed to this user, or that a CLI wrote only in part.
    """
    try:
        if path.is_dir():
            any(path.iterdir())
        elif path.suffix == ".toml":
            tomllib.loads(path.read_text(encoding="utf-8"))
        elif path.suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True
    return False


def _half_there(home: Path, environ: Mapping[str, str], plugins: list[InstalledPlugin]) -> set[str]:
    """Find the plugins that a CLI still has, but whose files Skynet cannot read now.

    An update can move a plugin's folder or write its files at this moment, so nothing of it is gone yet.

    Args:
        home: The user's home folder.
        environ: The environment, which can move the Codex folder.
        plugins: The plugins that Skynet could read.

    Returns:
        The plugin ids.
    """
    copies = [(plugin.id, copy.root, copy.server_files) for plugin in plugins for copy in plugin.copies]
    codex = table(read_toml(codex_folder(home, environ) / "config.toml").get("plugins"))
    folders = (home / ".gemini" / "config" / "plugins").glob("*/")
    return {
        *(slug_id(plugin_id.partition("@")[0]) for plugin_id in codex),
        *(slug_id(folder.name) for folder in folders),
    }.difference(plugin.id for plugin in plugins) | {
        plugin_id
        for plugin_id, root, server_files in copies
        if not root.is_dir()
        or any(_unreadable(path) for path in [*root.glob("*.json"), *root.glob(".*/*.json"), *server_files])
    }


class _ConfigStore:
    """Read and write the server list file under a lock, readable only by the user."""

    def __init__(self, directory: Path) -> None:
        """Bind the store to the state folder.

        Args:
            directory: The local state folder.
        """
        self.directory = directory
        self.path = directory / CONFIG_FILE

    def _load(self) -> tuple[dict[str, Any], list[ServerConfig], dict[int, Any]]:
        """Read all that the file holds, so a write can keep what this version does not understand.

        Returns:
            The file's data, the servers in file order, and by position each entry that does not validate.

        Raises:
            McpOAuthError: 409 when there is a file but it cannot be read.
        """
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError, RecursionError) as error:
            raise McpOAuthError("mcp_connection.local_list_unreadable", 409) from error
        entries = data.get("servers", []) if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise McpOAuthError("mcp_connection.local_list_unreadable", 409)
        servers, unknown = [], {}
        for position, entry in enumerate(entries):
            try:
                servers.append(ServerConfig.model_validate(entry))
            except ValidationError:
                logger.warning("A local MCP server entry is not valid and is skipped.")
                unknown[position] = entry
        return data, servers, unknown

    def read(self) -> list[ServerConfig]:
        """Read the servers to show or use them; skip an entry that no longer validates.

        Returns:
            The servers in file order; none when the file cannot be read.
        """
        try:
            return self._load()[1]
        except McpOAuthError:
            return []

    def read_to_change(self) -> tuple[list[ServerConfig], set[str]]:
        """Read the servers before a write; call it under ``locked``.

        Returns:
            The servers in file order, and the names of the entries that do not validate.

        Raises:
            McpOAuthError: 409 when the file cannot be read, so nothing writes over it.
        """
        _, servers, unknown = self._load()
        return servers, {str(entry.get("name")) for entry in unknown.values() if isinstance(entry, dict)}

    @contextlib.contextmanager
    def locked(self) -> Generator[None]:
        """Hold the file lock, so two writers do not lose a change.

        Yields:
            Nothing; the lock is held while the block runs.
        """
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.directory / f"{CONFIG_FILE}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            lock_file(fd)
            yield
        finally:
            os.close(fd)

    def known_plugins(self) -> set[str]:
        """Read which plugins this list imported before; a new command of one of them waits for the user.

        Returns:
            The plugin ids. They stay when a plugin goes away, until the user uninstalls it here.
        """
        return set(self._load()[0].get("known_plugins", []))

    def write(self, servers: list[ServerConfig], known_plugins: Collection[str] | None = None) -> None:
        """Replace the servers in one step; call it under ``locked``.

        What this version does not understand stays in the file unchanged.

        Args:
            servers: The full server list.
            known_plugins: The plugins that this list knows; ``None`` keeps them.

        Raises:
            McpOAuthError: 409 when the file cannot be read.
        """
        data, _, unknown = self._load()
        if known_plugins is not None:
            data["known_plugins"] = sorted(known_plugins)
        entries: list[Any] = [server.model_dump(exclude_none=True) for server in servers]
        for position, entry in unknown.items():
            entries.insert(position, entry)
        _replace_file(self.path, {**data, "servers": entries})


def _keep_tool(config: ServerConfig, name: str) -> bool:
    """Apply ``enabled_tools`` and then ``disabled_tools``, as Codex filters.

    Args:
        config: The server.
        name: A tool name.

    Returns:
        Whether a run may see the tool.
    """
    if config.enabled_tools is not None and name not in config.enabled_tools:
        return False
    return name not in config.disabled_tools


def _filter_roster(result: dict[str, Any], config: ServerConfig) -> dict[str, Any]:
    """Drop the tools that the config hides from a ``tools/list`` result.

    Args:
        result: The result.
        config: The server.

    Returns:
        The same result, filtered.
    """
    result["tools"] = [tool for tool in result.get("tools", []) if _keep_tool(config, str(tool.get("name")))]
    return result


def _leaf_errors(error: BaseException) -> list[BaseException]:
    """Flatten exception groups.

    Args:
        error: The error.

    Returns:
        The leaf errors.
    """
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _leaf_errors(inner)]
    return [error]


def _stdio_parameters(
    config: ServerConfig, environ: Mapping[str, str], values: Mapping[str, str] | None = None
) -> StdioServerParameters:
    """Build the process parameters with a minimal environment.

    The SDK adds only HOME, LOGNAME, PATH, SHELL, TERM and USER, or on Windows
    PATH and the variables that name the system, the user and their folders. The
    config's ``env`` names pass their values through from the app's environment.

    Args:
        config: The stdio server.
        environ: The app's environment.
        values: The variables that the Keychain holds for this server.

    Returns:
        The SDK parameters.
    """
    picked = {**{name: environ[name] for name in config.env if name in environ}, **(values or {})}
    return StdioServerParameters(command=config.command or "", args=config.args, env=picked, cwd=config.cwd)


class _StdioSession:
    """Keep one stdio server process and its MCP session open on a background event loop."""

    def __init__(self, parameters: StdioServerParameters, startup_timeout: float) -> None:
        """Prepare the loop; the process starts on ``start``.

        Args:
            parameters: The process parameters.
            startup_timeout: Seconds for the process to answer ``initialize``.
        """
        self.parameters = parameters
        self.startup_timeout = startup_timeout
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="local-mcp-stdio", daemon=True)
        self._stop: asyncio.Event | None = None
        self._session: ClientSession | None = None
        self._serving: concurrent.futures.Future[None] | None = None
        self.dropped = False
        self.info: Implementation | None = None
        # The server's stderr can echo secrets from its environment, so it goes nowhere.
        self._errlog = Path(os.devnull).open("w")  # noqa: SIM115 - closed in close()

    def start(self) -> None:
        """Start the process and wait for its MCP session.

        Raises:
            Exception: When the process does not start or does not answer in time.
        """
        ready: concurrent.futures.Future[None] = concurrent.futures.Future()
        self._thread.start()
        self._serving = asyncio.run_coroutine_threadsafe(self._serve(ready), self._loop)
        try:
            ready.result(timeout=self.startup_timeout + 5)
        except BaseException:
            self.close()
            raise

    async def _serve(self, ready: concurrent.futures.Future[None]) -> None:
        """Hold the process and the session open until ``close``.

        Args:
            ready: Set when the session is ready, or with the start error.
        """
        self._stop = asyncio.Event()
        try:
            async with (
                stdio_client(self.parameters, errlog=self._errlog) as (read, write),
                ClientSession(read, write) as session,
            ):
                async with asyncio.timeout(self.startup_timeout):
                    self.info = (await session.initialize()).serverInfo
                self._session = session
                ready.set_result(None)
                await self._stop.wait()
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)

    def request(self, method: str, params: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        """Run ``tools/list`` or ``tools/call`` on the open session.

        Args:
            method: The MCP method.
            params: The call params.
            timeout: Seconds to wait.

        Returns:
            The JSON result.

        Raises:
            anyio.ClosedResourceError: When the server process is gone; this sets ``dropped``.
                ``anyio.BrokenResourceError`` does the same. The call that is in flight when the
                process exits gets ``McpError`` instead, and the next call gets the transport error.
        """
        session = self._session
        if session is None:
            raise ValueError(_TOOL_FAILED)
        work = session.list_tools() if method == "tools/list" else call_tool_once(session, params)
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        try:
            result = future.result(timeout=timeout)
        except TimeoutError:
            # Without this the call keeps running on the server after the run gave up on it.
            future.cancel()
            raise
        except (anyio.ClosedResourceError, anyio.BrokenResourceError):
            # Only the transport tells a drop: a live server can also answer with JSON-RPC code -32000.
            self.dropped = True
            raise
        return result.model_dump(mode="json", by_alias=True, exclude_none=True)

    def close(self) -> None:
        """Stop the process and the loop."""
        if self._loop.is_closed():
            return
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._serving is not None:
            with contextlib.suppress(BaseException):
                self._serving.result(timeout=5)
            if not self._serving.done():
                self._serving.cancel()
                with contextlib.suppress(BaseException):
                    self._serving.result(timeout=5)
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)
        if not self._loop.is_running():
            self._loop.close()
        self._errlog.close()


class LocalStdioBroker(McpToolsBroker):
    """Serve one stdio server's tools to a run through the same guest relay as an HTTP broker."""

    def __init__(
        self,
        config: ServerConfig,
        environ: Mapping[str, str],
        values: Mapping[str, str] | None = None,
        *,
        check_admission: Callable[[], None],
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None,
    ) -> None:
        """Keep the server config; the process starts on the first request.

        The parent constructor resolves a network address, so it does not run.

        Args:
            config: The stdio server.
            environ: The app's environment.
            values: The variables that the Keychain holds for this server.
            check_admission: The run's admission guard.
            authorize_tool: The approval gate.
        """
        self.config = config
        self.parameters = _stdio_parameters(config, environ, values)
        self.url = f"stdio://{config.name}"
        self.address = ""
        self.headers = None
        self._redactions = ()
        self.meter = None
        self.token_source = None
        self.tool_filter = None
        self.check_admission = check_admission
        self.timeout_seconds = config.tool_timeout_sec
        self.deadline_seconds = config.tool_timeout_sec
        self.authorize_tool = authorize_tool
        self._tool_names = None
        self._roster_lock = threading.Lock()
        self._session_lock = threading.Lock()
        self._session: _StdioSession | None = None
        self._failures = 0
        self._retry_at = 0.0
        self.closed = False

    def _back_off(self) -> None:
        """Wait the next Claude Code backoff step before the next start, under the session lock."""
        step = _RESTART_BACKOFF_SECONDS[min(self._failures, len(_RESTART_BACKOFF_SECONDS) - 1)]
        self._failures += 1
        self._retry_at = time.monotonic() + step

    def _run_request(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None = None,
        expires: float | None = None,
    ) -> dict[str, Any]:
        """Send one request over stdio, and start the server on first use.

        A server that exits or fails to start starts again on a later request,
        after the Claude Code reconnect backoff.

        Args:
            method: ``tools/list`` or ``tools/call``.
            params: The call params.
            call: The metered call, if any.
            expires: Unused; the tool timeout bounds each request.

        Returns:
            The JSON result, filtered for ``tools/list``.

        Raises:
            ValueError: When the server cannot answer.
        """
        self.check_admission()
        with self._session_lock:
            if self.closed:
                raise ValueError(_TOOL_FAILED)
            if self._session is None:
                if time.monotonic() < self._retry_at:
                    raise ValueError(_TOOL_FAILED)
                session = _StdioSession(self.parameters, self.config.startup_timeout_sec)
                try:
                    session.start()
                except Exception as error:
                    self._back_off()
                    raise ValueError(_TOOL_FAILED) from error
                self._session = session
            session = self._session
        if call is not None:
            call.sent = True
        try:
            result = session.request(method, params, self.config.tool_timeout_sec)
        except McpError as error:
            values = [*(self.parameters.env or {}).values(), *self.parameters.args]
            # A short value, such as a flag, is no secret, and its removal would garble the words.
            secrets = {part for value in values for part in credential_fragments(value) if len(part) >= 8}
            words = server_words(error, tuple(sorted(secrets, key=len, reverse=True)))
            raise (McpServerError(words) if words else McpNoAnswerError()) from error
        except Exception as error:
            if session.dropped:
                self._drop(session)
            raise McpNoAnswerError from error
        self._failures = 0
        return _filter_roster(result, self.config) if method == "tools/list" else result

    def _drop(self, session: _StdioSession) -> None:
        """Forget a session whose server process is gone, so a later request starts a new one.

        Args:
            session: The dropped session.
        """
        with self._session_lock:
            if self._session is not session:
                return
            self._session = None
            self._back_off()
        session.close()

    def close(self) -> None:
        """Stop the server process when the run ends."""
        with self._session_lock:
            self.closed = True
            session, self._session = self._session, None
        if session is not None:
            session.close()


class LocalHttpBroker(McpToolsBroker):
    """An HTTP broker that also applies the config's tool filter."""

    def __init__(self, config: ServerConfig, **kwargs: Any) -> None:
        """Keep the config for the filter.

        Args:
            config: The HTTP server.
            **kwargs: The ``McpToolsBroker`` options.
        """
        super().__init__(config.url or "", **kwargs)
        self.config = config

    def _run_request(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None = None,
        expires: float | None = None,
    ) -> dict[str, Any]:
        """Run the request and filter a tool list.

        Args:
            method: The MCP method.
            params: The call params.
            call: The metered call, if any.
            expires: The dispatch deadline.

        Returns:
            The JSON result.
        """
        result = super()._run_request(method, params, call, expires)
        return _filter_roster(result, self.config) if method == "tools/list" else result

    def close(self) -> None:
        """Do nothing: each request opens and closes its own connection, so the run can close every local broker alike."""


def _open_in_browser(url: str) -> None:
    """Open a URL in the system browser.

    Args:
        url: The authorization URL.

    Raises:
        McpOAuthError: On Windows, when the URL is not a plain ``http`` or ``https`` address.
    """
    if IS_WINDOWS:
        if not _BROWSER_URL.fullmatch(url):
            raise McpOAuthError("mcp_connection.invalid_request", 400)
        try:
            os.startfile(url)
        except OSError as error:
            # The sign-in waits, as on a Mac: the user can open the shown address by hand. The error's text holds
            # the address, so only its type goes to the log.
            logger.info("The browser did not open for a sign-in: %s", type(error).__name__)
        return
    subprocess.run(["/usr/bin/open", url], check=False, timeout=10, env=cli_env())


def _run_windows_helper(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a header helper with ``cmd.exe``, and end all that it started at the time limit.

    Args:
        command: The command line from the user's own config.
        env: The helper's environment.

    Returns:
        The exit code and the output.

    Raises:
        subprocess.TimeoutExpired: When the helper takes too long.
    """
    # The full path, so that no program with this name in the current folder or on PATH runs instead.
    shell = ntpath.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "cmd.exe")
    # One string, not a list: ``/s`` removes only the outer quotes, and a list would escape the quotes in the command.
    line = f'"{shell}" /d /s /c "{command}"'
    process = subprocess.Popen(
        line,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        env=env,
        **new_group_kwargs(),
    )
    try:
        output, _ = process.communicate(timeout=_HELPER_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # ``cmd.exe`` stays the parent of the helper, so killing only ``cmd.exe`` would leave the helper.
        kill_tree(process)
        process.wait()
        raise
    return subprocess.CompletedProcess(line, process.returncode, output)


def server_key(url: str) -> str:
    """Return one text for each server address, so two spellings of the same URL compare equal.

    Args:
        url: The server URL.

    Returns:
        The URL with a lower-case scheme and host, and no slash at the end of its path.
    """
    parts = urlsplit(url)
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}{query}"


class LocalMcpManager:
    """Hold the local MCP server list, their states, the sign-ins and the run brokers."""

    def __init__(
        self,
        state_dir: str | os.PathLike[str],
        *,
        secrets: SecretStore | None = None,
        transport: httpx.MockTransport | None = None,
        open_browser: Callable[[str], None] = _open_in_browser,
        environ: Mapping[str, str] | None = None,
        site_url: str | None = None,
        cli_home: Path | None = None,
    ) -> None:
        """Bind the manager to the local state folder.

        Args:
            state_dir: The local state folder.
            secrets: The secret store; the Keychain by default.
            transport: The HTTP transport; tests give a mock.
            open_browser: Opens the authorization URL.
            environ: The environment for the servers; tests give one. See :attr:`environ`.
            site_url: The site that hosts the CIMD documents.
            cli_home: The home folder whose CLI configs give their servers to the list; none by default.
        """
        directory = Path(state_dir)
        self.cli_home = cli_home
        self._cli_stamps: list[int] | None = None
        self._plugin_stamps: list[tuple[Path, int]] | None = None
        self._plugin_lock = threading.Lock()
        self.store = _ConfigStore(directory)
        self.secrets = secrets or SecretStore(directory)
        self.transport = transport
        self.open_browser = open_browser
        self._environ = environ
        self.site_url = (site_url or settings.hosted_app_url).rstrip("/")
        self._lock = threading.Lock()
        self._states: dict[str, _State] = {}
        self._logins: dict[str, threading.Thread] = {}
        self._listeners: dict[str, _CallbackServer] = {}
        self._helper_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._refresh_lock = threading.Lock()
        self._name_locks: dict[str, threading.RLock] = {}
        self._generations: dict[str, int] = {}
        self._probing: set[str] = set()

    @property
    def environ(self) -> Mapping[str, str]:
        """Return the variables that a server, a header helper or a ``${VAR}`` in a server's settings can read.

        Returns:
            The allow-listed environment of the user's CLIs, with their folders. It is read each time, because the
            login shell can answer after the manager starts.
        """
        if self._environ is not None:
            return self._environ
        # The backend's own environment holds Skynet's keys, and a server's settings choose what they read.
        return {**cli_env(), **cli_folder_env(*cli_settings.FOLDER_IDS)}

    # Config

    def _servers(self) -> dict[str, ServerConfig]:
        """Read the server list.

        Returns:
            The servers by name.
        """
        return {server.name: server for server in self.store.read()}

    def _get(self, name: str) -> ServerConfig:
        """Find one server.

        Args:
            name: The server name.

        Returns:
            The server.

        Raises:
            McpOAuthError: When there is no such server.
        """
        server = self._servers().get(name)
        if server is None:
            raise McpOAuthError("mcp_connection.not_found", 404)
        return server

    @staticmethod
    def _validate(body: Mapping[str, Any], stored: ServerConfig | None = None) -> tuple[ServerConfig, str | None, bool]:
        """Validate a server body and split out the client secret.

        Args:
            body: The request body.
            stored: The server as it is now. What it has stays valid, so the
                user can still turn off a server whose stored URL cannot be used.

        Returns:
            The config, the client secret, and whether the body names a client secret.

        Raises:
            McpOAuthError: When the body is not valid.
        """
        data = dict(body)
        oauth = dict(data.get("oauth") or {}) if isinstance(data.get("oauth"), Mapping) else data.get("oauth")
        has_secret = isinstance(oauth, dict) and "client_secret" in oauth
        client_secret = oauth.pop("client_secret") if has_secret and isinstance(oauth, dict) else None
        if oauth is not None:
            data["oauth"] = oauth
        if not isinstance(data.get("name"), str) or not NAME_PATTERN.match(data["name"]):
            raise McpOAuthError("mcp_connection.invalid_name", 422)
        url = data.get("url")
        if url is not None and (stored is None or url != stored.url):
            parts = urlsplit(url) if is_web_address(url) else None
            if parts is None or parts.scheme not in ("http", "https") or "@" in parts.netloc:
                raise McpOAuthError("mcp_connection.invalid_url", 422)
        try:
            config = ServerConfig.model_validate(data)
            # Half a character passes the model, but then no answer can hold the list, and no Keychain the secret.
            kept = {name for name in data if stored and getattr(config, name, None) == getattr(stored, name, None)}
            json.dumps([config.model_dump(exclude=kept), client_secret], ensure_ascii=False).encode()
        except ValueError as error:
            raise McpOAuthError("mcp_connection.invalid_request", 422) from error
        if client_secret is not None and not (
            isinstance(client_secret, str) and config.oauth and config.oauth.client_id
        ):
            raise McpOAuthError("mcp_connection.invalid_request", 422)
        return config, client_secret, has_secret

    @staticmethod
    def _client_account(config: ServerConfig) -> str:
        """Return the Keychain account of a server's pre-registered client secret.

        Args:
            config: The server.

        Returns:
            The account name, from the server name, a URL hash, the client id and
            the issuer, so a new URL, client or issuer never sends the old secret
            to another token endpoint.
        """
        oauth = config.oauth or OAuthSettings()
        key = json.dumps([store_key(config.name, config.url or ""), oauth.client_id, oauth.authorization_server_issuer])
        return secret_name(f"{key}|client", "MCP_CLIENT")

    def _name_lock(self, name: str) -> threading.RLock:
        """Return the lock that orders one server's sign-in, sign-out and config changes.

        Args:
            name: The server name.

        Returns:
            The lock.
        """
        with self._lock:
            return self._name_locks.setdefault(name, threading.RLock())

    @staticmethod
    def _token_account(config: ServerConfig) -> str:
        """Return the Keychain account of a server's OAuth tokens.

        Args:
            config: The HTTP server.

        Returns:
            The account name, from the server name and a URL hash.
        """
        return secret_name(store_key(config.name, config.url or ""))

    @staticmethod
    def _values_account(config: ServerConfig) -> str:
        """Return the Keychain account of an imported server's variables or headers.

        Args:
            config: The server.

        Returns:
            The account name, from the server name and its URL or full command
            line, so an edited server never sends the values to another place.
        """
        place = config.url or json.dumps([config.command, *config.args])
        return secret_name(store_key(config.name, place), "MCP_IMPORT")

    @staticmethod
    def _first_values_account(config: ServerConfig) -> str:
        """Return the account that the import's first version used for a command server's variables.

        Args:
            config: The command server.

        Returns:
            The account name, from the server name and its command without the arguments.
        """
        return secret_name(store_key(config.name, config.command or ""), "MCP_IMPORT")

    def _accounts(self, config: ServerConfig) -> list[str]:
        """Return every Keychain account that a server can use.

        Args:
            config: The server.

        Returns:
            The account names.
        """
        accounts = [self._client_account(config)]
        if config.type == "http":
            accounts.append(self._token_account(config))
        if config.secret_names:
            accounts.append(self._values_account(config))
            if config.command:
                accounts.append(self._first_values_account(config))
        return accounts

    def _delete_values(self, config: ServerConfig) -> None:
        """Remove the variables or headers of an imported server from the Keychain.

        Args:
            config: The server.
        """
        self.secrets.delete(self._values_account(config))
        if config.command:
            self.secrets.delete(self._first_values_account(config))

    def _imported_values(self, config: ServerConfig) -> dict[str, str]:
        """Read the variables or headers that came with an imported server.

        Args:
            config: The server.

        Returns:
            The values by name; empty for a server that has none.
        """
        if not config.secret_names:
            return {}
        stored = self.secrets.load(self._values_account(config))
        if stored is None and config.command:
            stored = self._first_values(config)
        try:
            values = json.loads(stored or "{}")
        except (ValueError, RecursionError):
            values = None
        if not isinstance(values, dict):
            # No values: the import then saves them again.
            return {}
        return {name: values[name] for name in config.secret_names if name in values}

    def _first_values(self, config: ServerConfig) -> str | None:
        """Read what the import's first version saved for a command server, when it saved it for this command line.

        That account name has no arguments in it, so only the record tells that
        the user changed them.

        Args:
            config: The command server.

        Returns:
            The saved text, or ``None`` for another command line or when the record cannot be read.
        """
        try:
            seen = _read_record(self.store.directory / IMPORTED_FILE)
        except (OSError, ValueError):
            return None
        if place_mark(config.url, config.command, config.args) not in seen:
            return None
        return self.secrets.load(self._first_values_account(config))

    def _cli_environ(self) -> dict[str, str]:
        """Return the app's environment with the CLI folders that the user set in Skynet.

        Returns:
            The environment.
        """
        # The user can move a CLI's folder in its settings, so its servers come from there.
        folders = {name: cli_settings.folder_for(name) for name in cli_settings.FOLDER_IDS}
        return {**self.environ, **{name: folder for name, folder in folders.items() if folder}}

    def _import_cli_servers(self) -> None:
        """Bring the servers of the user's CLIs into this list.

        One rule holds for each step: an import never makes anything looser,
        never sends an old value to a new destination, never brings back what
        the user removed, and never writes over data that it could not read.
        When it cannot tell, it takes the stricter side: the server comes in
        off and with no values.

        A server is known by its CLI and its name, whatever its URL, command or
        keys are. The record holds the servers that came in once: one that is no
        longer in the list was removed by the user and stays away. One that is
        still in the list follows its CLI, until the user edits it here.

        The import's first version recorded a mark of the URL or command line in
        place of the name. Those marks stay in the record, so what the user
        removed then stays away too. No new mark is written. :meth:`_note_doubts`
        tells what else the record holds.
        """
        if self.cli_home is None:
            return
        environ = self._cli_environ()
        stamps = [_modified(path) for _, path, _, _ in config_files(self.cli_home, environ)]
        if stamps == self._cli_stamps:
            return
        record = self.store.directory / IMPORTED_FILE
        complete = True
        replaced: list[ServerConfig] = []
        changed: list[tuple[ServerConfig, Mapping[str, str]]] = []
        with self.store.locked():
            seen = _read_record(record)
            listed_servers, unknown_names = self.store.read_to_change()
            # The servers of plugins are no part of the record: :meth:`_sync_plugin_servers` alone keeps them.
            servers = [server for server in listed_servers if not server.plugin]
            before = (set(seen), list(servers))
            cli = find_servers(self.cli_home, environ)
            old_marks = {entry for entry in seen if ":" not in entry}
            self._note_doubts(seen, servers, cli, old_marks)
            for found in cli.servers:
                try:
                    config, _, _ = self._validate(found.config)
                except McpOAuthError:
                    logger.info("An MCP server of %s does not fit and is skipped.", found.config["source"])
                    continue
                mark = place_mark(config.url, config.command, config.args)
                index = self._listed_index(servers, config, found, cli)
                if index is not None:
                    listed = servers[index]
                    listed_mark = place_mark(listed.url, listed.command, listed.args)
                    if found.identity not in seen and listed_mark != mark and listed_mark not in seen:
                        servers[index] = self._users_own(listed)
                    else:
                        if config.name != (listed.cli_name or listed.name):
                            listed = self._stricter(listed, config, found)
                            # The old name is no removed server.
                            seen.add(f"{_GONE}{listed.source}:{listed.cli_name or listed.name}")
                        cli_name = config.name if config.name != listed.name else None
                        servers[index] = listed.model_copy(update={"cli_name": cli_name})
                        changed.append((config.model_copy(update={"name": listed.name}), found.values))
                    seen.add(found.identity)
                    continue
                if found.identity in seen:
                    continue
                if any(self._same_server(server, config, found.values) for server in servers) or (
                    # The first version took one server for each mark. When that one is listed, it never took this one.
                    mark in seen
                    and not any(
                        server.source and place_mark(server.url, server.command, server.args) == mark
                        for server in servers
                    )
                ):
                    seen.add(found.identity)
                    continue
                if config.name in unknown_names or any(server.name == config.name for server in servers):
                    continue
                if any(
                    place_mark(server.url, server.command, server.args) == mark
                    and (
                        not server.enabled
                        or (
                            server.source == config.source
                            and f"{server.source}:{server.cli_name or server.name}" not in cli.names
                        )
                    )
                    for server in servers
                ):
                    # Maybe a new name with a new key at once. The user can have the listed one off, so this one waits.
                    config.enabled = False
                if f"{_DOUBT}{found.identity}" in seen:
                    seen.add(found.identity)
                    nothing = {"env": [], "headers_helper": None, "bearer_token_env_var": None, "secret_names": []}
                    # With no CLI it is the user's own, so no later run gives it the values either.
                    servers.append(config.model_copy(update={"enabled": False, "source": None, **nothing}))
                    continue
                if not self._save_imported(config, found.values):
                    complete = False
                    continue
                seen.add(found.identity)
                servers.append(config)
            for index, server in enumerate(servers):
                identity = f"{server.source}:{server.cli_name or server.name}"
                mark = place_mark(server.url, server.command, server.args)
                if server.source and identity not in seen and mark not in seen:
                    if old_marks:
                        # The same edit, of a server that the CLI no longer has. Only a record of the first version
                        # shows it: with the record lost, no one edited the server as far as Skynet knows.
                        servers[index] = self._users_own(server)
                    seen.add(identity)
            seen -= {f"{_DOUBT}{identity}" for identity in seen}
            if (seen, servers) != before:
                # The user's own server wins a name; the plugin's one keeps all but its sign-in under another.
                names = {server.name for server in servers}
                plugin_servers = [server for server in listed_servers if server.plugin]
                taken = names | {server.name for server in plugin_servers} | unknown_names
                for index, server in enumerate(plugin_servers):
                    if server.name in names:
                        name = free_server_name(str(server.plugin), str(server.plugin_server), taken)
                        taken.add(name)
                        replaced.append(server)
                        plugin_servers[index] = server.model_copy(update={"name": name})
                        self._save_imported(plugin_servers[index], self._imported_values(server))
                # The list goes first: a stop between the two writes then loses no server.
                self.store.write([*servers, *plugin_servers])
                _replace_file(record, sorted(seen))
        for server in replaced:
            self._forget(server)
        for config, values in changed:
            try:
                complete = self._follow_cli(config, values) and complete
            except (McpOAuthError, ValueError):
                logger.info("A change of an MCP server of %s failed and is tried again later.", config.source)
                complete = False
        # The next list tries a server again that waits for the Keychain.
        self._cli_stamps = stamps if complete else None

    def _sync_plugins(self, confirmed: str | None = None) -> None:
        """Bring the servers of the CLIs' plugins into this list, and follow each change of the plugins.

        The list must open without them, so a failure changes nothing and goes to the log.

        Args:
            confirmed: The revision that the user turns on now.
        """
        if self.cli_home is None:
            return
        try:
            with self._plugin_lock:
                environ = self._cli_environ()
                files = plugin_files(self.cli_home, environ)
                stamps = [(path, _modified(path)) for path in files]
                if not confirmed and [*stamps, (self.store.path, _modified(self.store.path))] == self._plugin_stamps:
                    return
                plugins = installed_plugins(home=self.cli_home, environ=environ)
                # The reader takes a broken file as an empty one, and then all its plugins would seem to be gone.
                state = Path(environ.get("CLAUDE_CONFIG_DIR") or self.cli_home) / ".claude.json"
                complete = True
                # A broken file of the organization's settings turns servers off, so it must not stop the write.
                managed = managed_files(self.cli_home, environ)
                if not any(_unreadable(path) for path in [*files, state] if path not in managed):
                    complete = self._write_plugin_servers(plugins, environ, confirmed)
                # A server that waits for the Keychain is tried again on the next call.
                self._plugin_stamps = [*stamps, (self.store.path, _modified(self.store.path))] if complete else None
        except Exception as error:
            # The message could hold a value, so only its type goes out.
            logger.warning("The MCP servers of the plugins cannot be read: %s", type(error).__name__)

    def _plugin_server(
        self, plugin: InstalledPlugin, name: str, environ: Mapping[str, str]
    ) -> tuple[ServerConfig, Mapping[str, str]] | None:
        """Read one server of a plugin, from a copy that has it on when there is one.

        Args:
            plugin: The plugin.
            name: The server's name in the plugin.
            environ: The app's environment.

        Returns:
            The server and its variables or headers, or ``None`` when Skynet cannot run it.
        """
        if self.cli_home is None:
            return None
        readable = []
        rules, complete = managed_settings(self.cli_home, environ)
        managed = rules if complete and not only_managed_servers() else None
        for copy in plugin.copies:
            for server in copy.servers:
                if server.name != name:
                    continue
                cli_name = copy.plugin_id.partition("@")[0]
                found = read_plugin_server(
                    copy.cli, cli_name, name, server.raw, copy.root, self.cli_home, environ, managed
                )
                if found is None:
                    continue
                owner = {
                    "plugin": plugin.id,
                    "plugin_server": name,
                    "plugin_root": str(copy.root),
                    "enabled": copy.enabled and not found.off,
                    "used_env": found.used_env,
                }
                try:
                    readable.append((self._validate({**found.config, **owner})[0], found.values))
                except McpOAuthError:
                    logger.info("An MCP server of a plugin of %s does not fit and is skipped.", copy.cli)
        return next((found for found in readable if found[0].enabled), readable[0] if readable else None)

    def _write_plugin_servers(
        self, plugins: list[InstalledPlugin], environ: Mapping[str, str], confirmed: str | None = None
    ) -> bool:
        """Make the plugin part of the list the same as the plugins; the user's own servers never change here.

        The first import of a plugin approves its servers. After that each server with another ``_approval_form``
        waits for the user, also under a new name or after a removal. A list with no record of a plugin approves
        only its servers that are on.

        Args:
            plugins: Every plugin of the CLIs, also those that are off.
            environ: The app's environment.
            confirmed: The revision that the user turns on now.

        Returns:
            Whether the list is up to date.
        """
        found = {
            (plugin.id, server.name): self._plugin_server(plugin, server.name, environ)
            for plugin in plugins
            for copy in plugin.copies
            for server in copy.servers
        }
        unsure = _half_there(self.cli_home or Path.home(), environ, plugins)
        complete = True
        with self.store.locked():
            listed_servers, unknown_names = self.store.read_to_change()
            recorded = self.store.known_plugins()
            before = recorded | {server.plugin for server in listed_servers if server.plugin}
            known = before | {plugin.id for plugin in plugins}
            own = [server for server in listed_servers if not server.plugin]
            old = {
                (str(server.plugin), str(server.plugin_server)): server for server in listed_servers if server.plugin
            }
            taken = {server.name for server in listed_servers} | set(unknown_names)
            kept: list[ServerConfig] = []
            # By place in ``kept``: a server that comes there only when the Keychain has its values.
            unsaved: dict[int, tuple[ServerConfig, Mapping[str, str]]] = {}
            for key in [*old, *(key for key in found if key not in old)]:
                listed, wanted = old.get(key), found.get(key)
                if listed is not None and not listed.enabled and key[0] not in recorded and _approval_form(listed):
                    listed = listed.model_copy(update={"waits_for_user": True})
                if wanted is None:
                    if listed is not None and (key in found or key[0] in unsure):
                        # It cannot run now. It keeps its sign-in, and the next call looks again.
                        kept.append(listed.model_copy(update={"enabled": False}))
                        complete = complete and key[0] not in unsure
                    continue
                config, values = wanted
                if any(self._same_server(server, config, values) for server in own):
                    continue
                form = _approval_form(config, values)
                asks = bool(form)
                if listed is None:
                    config = config.model_copy(
                        update={"name": free_server_name(*key, taken), "plugin_revision": uuid.uuid4().hex}
                    )
                    taken.add(config.name)
                    waits, stored = asks and key[0] in before, not values
                    safe = config.model_copy(update={"enabled": False, "waits_for_user": asks})
                else:
                    old_values = self._imported_values(listed)
                    changed = _approval_form(listed, old_values) != form
                    config = self._with_user_fields(listed, config, changed)
                    # A change since the last look has a new revision, so this click is not for it.
                    clicked = config.enabled and confirmed is not None and listed.plugin_revision == confirmed
                    # A server that became a plain remote one has nothing left to approve.
                    waits = asks and (changed or (listed.waits_for_user and not clicked))
                    stored = old_values == values and self._values_account(listed) == self._values_account(config)
                    safe = listed.model_copy(update={"enabled": listed.enabled and config.enabled})
                    if changed:
                        # The old command stays until the values are saved, so the next try finds the change again.
                        # Without a revision no click can turn it on.
                        asking = {
                            "enabled": False,
                            "waits_for_user": True,
                            "tool_approvals": config.tool_approvals,
                            "plugin_revision": None,
                        }
                        safe = safe.model_copy(update=asking)
                    config = config.model_copy(update={"plugin_revision": safe.plugin_revision or uuid.uuid4().hex})
                config = config.model_copy(update={"waits_for_user": waits, "enabled": config.enabled and not waits})
                if not stored:
                    unsaved[len(kept)] = (config, values)
                kept.append(config if stored else safe)
            if kept != list(old.values()) or known != recorded:
                self.store.write([*own, *kept], known)
            # The list is safe now, so a stop at any point from here leaves each changed server off.
            for index, (config, values) in unsaved.items():
                if self._save_imported(config, values):
                    kept[index] = config
                else:
                    complete = False
            if unsaved:
                self.store.write([*own, *kept])
            left = [server for server in old.values() if server not in kept]
        for server in left:
            self._forget(server)
        return complete

    def forget_plugin(self, plugin_id: str) -> None:
        """Forget a plugin that the user uninstalled, so a new install is a first import again.

        Args:
            plugin_id: The plugin's id.
        """
        # A plugin with a listed server is a known one, so its servers leave the list first.
        self._sync_plugins()
        # When the list cannot be changed, nothing is forgotten, and the plugin's servers then ask after a new install.
        with contextlib.suppress(McpOAuthError, OSError), self._plugin_lock, self.store.locked():
            servers, _ = self.store.read_to_change()
            self.store.write(servers, self.store.known_plugins() - {plugin_id})

    @staticmethod
    def _with_user_fields(listed: ServerConfig, config: ServerConfig, changed: bool) -> ServerConfig:
        """Give a plugin's server what the user set on it here: its name, its sign-in and its tool approvals.

        Args:
            listed: The server in the list.
            config: The server as the plugin has it now.
            changed: Whether it runs something else now.

        Returns:
            The server. In another place it is another server and needs a new sign-in. A tool runs unasked only
            while the server is in the same place and also has the same folder, variables and headers.
        """
        asks = {"tool_approvals": {tool: mode for tool, mode in listed.tool_approvals.items() if mode != "auto"}}
        if place_mark(listed.url, listed.command, listed.args) == place_mark(config.url, config.command, config.args):
            fields = {field: getattr(listed, field) or getattr(config, field) for field in _PLUGIN_USER_FIELDS}
            if changed or any(
                getattr(listed, field) != getattr(config, field) for field in (*_ACCOUNT_FIELDS, "secret_names")
            ):
                fields |= asks
        else:
            fields = asks
        return config.model_copy(update={**fields, "name": listed.name})

    def _note_doubts(self, seen: set[str], servers: list[ServerConfig], cli: CliServers, old_marks: set[str]) -> None:
        """Note each new entry of the CLIs that can be a server that the user removed.

        The record then holds, next to the identities, each with a sign in front:

        - ``_GONE``: a removed server that its CLI no longer has. Entries that
          are new when it goes can be that server with a new name.
        - ``_SETTLED``: a CLI that was read after the import's first version.
          Until then a mark that fits no listed server can be a removed server
          whose URL or command changed.
        - ``_DOUBT``: such an entry, for as long as it cannot come in.

        Args:
            seen: The record; the notes go into it.
            servers: The list.
            cli: All that the CLIs' files hold now.
            old_marks: The marks of the import's first version in the record.
        """
        lost = old_marks - {place_mark(server.url, server.command, server.args) for server in servers}
        followed = {f"{server.source}:{name}" for server in servers for name in (server.cli_name, server.name)}
        known = {entry for entry in seen if ":" in entry and entry[0] not in (_GONE, _SETTLED, _DOUBT)}
        for source in {identity.partition(":")[0] for identity in known | cli.names}:
            names = {identity for identity in cli.names if identity.startswith(f"{source}:")}
            gone = {
                identity
                for identity in known - names - followed
                if identity.startswith(f"{source}:") and source not in cli.unread and f"{_GONE}{identity}" not in seen
            }
            unsettled = bool(old_marks) and f"{_SETTLED}{source}:" not in seen
            if gone or (unsettled and lost):
                seen |= {f"{_DOUBT}{identity}" for identity in names - known}
            seen |= {f"{_GONE}{identity}" for identity in gone}
            if unsettled and names and source not in cli.unread:
                seen.add(f"{_SETTLED}{source}:")

    def _listed_index(
        self, servers: list[ServerConfig], config: ServerConfig, found: FoundServer, cli: CliServers
    ) -> int | None:
        """Find the listed server that came from one entry of a CLI, also after a new name there.

        Args:
            servers: The list.
            config: The entry as a server of the list.
            found: The entry.
            cli: All that the CLIs' files hold now.

        Returns:
            The server's place in the list, or ``None`` when no listed server follows this entry.
        """
        own = {
            f"{server.source}:{server.cli_name or server.name}": index
            for index, server in enumerate(servers)
            if server.source == config.source
        }
        if found.identity in own:
            return own[found.identity]
        if config.source in cli.unread:
            return None
        for identity, index in own.items():
            if identity not in cli.names and self._same_server(servers[index], config, found.values):
                return index
        return None

    def _users_own(self, listed: ServerConfig) -> ServerConfig:
        """Take a server that the user edited in the import's first version away from its CLI.

        That version did not note the edit, but its record shows it.

        Args:
            listed: The server of the list.

        Returns:
            The server with no CLI and no values.
        """
        self._delete_values(listed)
        return listed.model_copy(update={"source": None, "secret_names": []})

    def _stricter(self, listed: ServerConfig, config: ServerConfig, found: FoundServer) -> ServerConfig:
        """Join the limits of a listed server and of its new entry in the CLI, so a new name loosens nothing.

        Args:
            listed: The server of the list.
            config: The entry with the new name, as a server of the list.
            found: The entry.

        Returns:
            The listed server with the limits of both. For another account it
            is off, and no tool runs unasked, until the user says so.
        """
        same = self._same_account(listed, config, found.values)
        enabled_tools = config.enabled_tools if listed.enabled_tools is None else listed.enabled_tools
        if enabled_tools is not None and config.enabled_tools is not None:
            enabled_tools = [tool for tool in enabled_tools if tool in config.enabled_tools]
        return listed.model_copy(
            update={
                "enabled": listed.enabled and not found.off and same,
                "enabled_tools": enabled_tools,
                "disabled_tools": list(dict.fromkeys([*listed.disabled_tools, *config.disabled_tools])),
                "tool_approvals": {
                    tool: mode for tool, mode in listed.tool_approvals.items() if same or mode != "auto"
                },
            }
        )

    def _same_account(self, listed: ServerConfig, config: ServerConfig, values: Mapping[str, str]) -> bool:
        """Tell whether a listed server and a server of a CLI sign in with the same values.

        Args:
            listed: A server of the list.
            config: The server of the CLI.
            values: The variables or headers of the server of the CLI.

        Returns:
            Whether they are the same. Values that cannot be read are never the same.
        """
        return (
            sorted(values) == sorted(listed.secret_names)
            and all(getattr(listed, field) == getattr(config, field) for field in _ACCOUNT_FIELDS)
            and self._imported_values(listed) == values
        )

    def _same_server(self, listed: ServerConfig, config: ServerConfig, values: Mapping[str, str]) -> bool:
        """Tell whether a server of a CLI is in the list already, maybe under another name.

        Two accounts on one URL or command are two servers, but not under one name.

        Args:
            listed: A server of the list.
            config: The server of the CLI.
            values: The variables or headers of the server of the CLI.

        Returns:
            Whether they are the same.
        """
        if place_mark(listed.url, listed.command, listed.args) != place_mark(config.url, config.command, config.args):
            return False
        return listed.name == config.name or self._same_account(listed, config, values)

    def _save_imported(self, config: ServerConfig, values: Mapping[str, str]) -> bool:
        """Keep the variables or headers of a server of a CLI in the Keychain, and nowhere else.

        Args:
            config: The server.
            values: The values by name.

        Returns:
            Whether the Keychain has them.
        """
        if not values or self.secrets.save(self._values_account(config), json.dumps(values), fallback=False):
            if config.command:
                self.secrets.delete(self._first_values_account(config))
            return True
        logger.info("The Keychain does not take the values of an MCP server of %s.", config.source)
        return False

    def _follow_cli(self, config: ServerConfig, values: Mapping[str, str]) -> bool:
        """Take a change in the CLI over to the listed server; the user's own settings here stay.

        Args:
            config: The server as the CLI has it now.
            values: Its variables or headers.

        Returns:
            Whether the list is up to date.
        """
        listed = self._get(config.name)
        changes = {field: getattr(config, field) for field in _CLI_FIELDS}
        moved = any(getattr(listed, field) != value for field, value in changes.items())
        # A command server of the first version has its values under another account until they are saved again.
        stored = not values or self.secrets.load(self._values_account(listed)) is not None
        if not moved and stored and self._imported_values(listed) == values:
            return True
        if not self._save_imported(config, values):
            return False
        if moved and (config.command or config.headers_helper):
            # The user turned on another command than this one.
            changes["enabled"] = False
        try:
            self.update_server(config.name, {**changes, "secret_names": config.secret_names}, from_cli=True)
        except McpOAuthError:
            logger.info("A change of an MCP server of %s does not fit and is skipped.", config.source)
        return True

    @staticmethod
    def _refuse_unknown(name: str, unknown_names: Collection[str]) -> None:
        """Say which entry of the list Skynet cannot read, in place of a wrong reason.

        Args:
            name: The server name.
            unknown_names: The names of the entries that Skynet cannot read.

        Raises:
            McpOAuthError: When the name belongs to such an entry.
        """
        if name in unknown_names:
            raise McpOAuthError("mcp_connection.local_entry_unknown", 409, name=name)

    def add_server(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Add one server.

        Args:
            body: The server fields, with an optional ``oauth.client_secret``.

        Returns:
            The server view.

        Raises:
            McpOAuthError: When the body is not valid, the name is taken or the list cannot be read.
        """
        config, client_secret, _ = self._validate(body)
        if any(getattr(config, field) for field in _PLUGIN_FIELDS):
            raise McpOAuthError("mcp_connection.invalid_request", 422)
        with self.store.locked():
            servers, unknown_names = self.store.read_to_change()
            self._refuse_unknown(config.name, unknown_names)
            if any(server.name == config.name for server in servers):
                raise McpOAuthError("mcp_connection.name_reserved", 409, name=config.name)
            if client_secret:
                self.secrets.save(self._client_account(config), client_secret)
            self.store.write([*servers, config])
        return self._view(config)

    def update_server(self, name: str, changes: Mapping[str, Any], *, from_cli: bool = False) -> dict[str, Any]:
        """Change some fields of one server, such as ``enabled``.

        A new URL starts with no token; a changed client or issuer drops the
        stored token when it is next read.

        Args:
            name: The server name.
            changes: The fields to replace.
            from_cli: Whether the change comes from the CLI's config, not from the user.

        Returns:
            The server view.

        Raises:
            McpOAuthError: When the server is missing, the result is not valid, the list cannot be read or the
                plugin of the server owns the field.
        """
        if (
            changes.get("enabled") is True
            and changes.keys() <= {"enabled", "plugin_revision"}
            and any(server.name == name and server.waits_for_user for server in self.store.read())
        ):
            return self._turn_on_plugin_server(name, changes.get("plugin_revision"))
        with self._name_lock(name), self.store.locked():
            servers, unknown_names = self.store.read_to_change()
            index = next((i for i, server in enumerate(servers) if server.name == name), None)
            if index is None:
                self._refuse_unknown(name, unknown_names)
                raise McpOAuthError("mcp_connection.not_found", 404)
            old = servers[index]
            if from_cli and old.source is None:
                return self._view(old)
            merged = {**old.model_dump(exclude_none=True), **dict(changes), "name": name}
            config, client_secret, has_secret = self._validate(merged, old)
            fixed = ServerConfig.model_fields.keys() - _PLUGIN_USER_FIELDS if old.plugin else _PLUGIN_FIELDS
            if any(getattr(old, field) != getattr(config, field) for field in fixed):
                raise McpOAuthError("mcp_connection.invalid_request", 409, name=name)
            if from_cli and place_mark(old.url, old.command, old.args) != place_mark(
                config.url, config.command, config.args
            ):
                # The user gave all this to the old place. Another host or command is another server, so it is off too.
                config.headers, config.oauth, config.oauth_resource, config.scopes = {}, None, None, None
                config.tool_approvals = {tool: mode for tool, mode in config.tool_approvals.items() if mode != "auto"}
                origin = _origin(config.url)
                if origin is None or _origin(old.url) != origin:
                    config.enabled = False
            if has_secret:
                if client_secret:
                    self.secrets.save(self._client_account(config), client_secret)
                else:
                    self.secrets.delete(self._client_account(config))
            # Only after the save: when it fails, the list keeps the old client, which needs its secret.
            if self._client_account(old) != self._client_account(config):
                self.secrets.delete(self._client_account(old))
            if not (config.oauth and config.oauth.client_id):
                self.secrets.delete(self._client_account(config))
            moved = self._values_account(old) != self._values_account(config)
            if old.secret_names and (moved or not config.secret_names):
                self._delete_values(old)
                if not from_cli:
                    config.secret_names = []
            if not from_cli and any(getattr(old, field) != getattr(config, field) for field in _CLI_FIELDS):
                # The server is the user's own from here on, and no longer follows the CLI.
                config.source = None
            if old.type == "http" and (config.type != "http" or config.url != old.url):
                self.secrets.delete(self._token_account(old))
            servers[index] = config
            self.store.write(servers)
        with self._lock:
            self._generations[name] = self._generations.get(name, 0) + 1
            self._states.pop(name, None)
            self._helper_cache.pop(name, None)
        return self._view(config)

    def _turn_on_plugin_server(self, name: str, revision: str | None) -> dict[str, Any]:
        """Turn on a plugin's server that waits for the user, unless its plugin or a rule keeps it off.

        Args:
            name: The server name.
            revision: The ``plugin_revision`` that the user saw.

        Returns:
            The server view.

        Raises:
            McpOAuthError: When the server must stay off, or the user saw another command than it has now.
        """
        self._sync_plugins(confirmed=revision)
        config = self._get(name)
        if not config.enabled or config.plugin_revision != revision:
            raise McpOAuthError("mcp_connection.invalid_request", 409, name=name)
        return self._view(config)

    def remove_server(self, name: str) -> None:
        """Remove one server and its secrets.

        Args:
            name: The server name.

        Raises:
            McpOAuthError: When there is no such server, the list cannot be read or a plugin brings the server.
        """
        with self._name_lock(name):
            with self.store.locked():
                servers, unknown_names = self.store.read_to_change()
                config = next((server for server in servers if server.name == name), None)
                if config is None:
                    self._refuse_unknown(name, unknown_names)
                    raise McpOAuthError("mcp_connection.not_found", 404)
                if config.plugin:
                    raise McpOAuthError("mcp_connection.invalid_request", 409, name=name)
                self.store.write([server for server in servers if server.name != name])
            self._forget(config)
        # The name is free now for a server of another CLI.
        self._cli_stamps = None

    def _forget(self, config: ServerConfig) -> None:
        """Stop the sign-in of a server that left the list or its place, and delete all that was kept for it.

        Args:
            config: The server as it was in the list.
        """
        with self._name_lock(config.name):
            self._stop_login(config.name)
            listed = self._servers().get(config.name)
            # A server that has the name now can use some of the same Keychain entries.
            used = self._accounts(listed) if listed else []
            for account in self._accounts(config):
                if account not in used:
                    self.secrets.delete(account)
            with self._lock:
                self._states.pop(config.name, None)
                self._helper_cache.pop(config.name, None)

    # Views

    def _view(self, config: ServerConfig) -> dict[str, Any]:
        """Return a server's public view; never a secret.

        Args:
            config: The server.

        Returns:
            The config fields, the OAuth client without its secret, and the state.
        """
        data = config.model_dump(exclude={"oauth", "plugin_root"})
        data["approval"] = _approval_form(config) if config.waits_for_user else None
        data["oauth"] = None
        if config.oauth is not None:
            data["oauth"] = {
                "client_id": config.oauth.client_id,
                "client_secret_set": self.secrets.load(self._client_account(config)) is not None,
                "callback_port": config.oauth.callback_port,
                "callback_url": config.oauth.callback_url,
                "authorization_server_issuer": config.oauth.authorization_server_issuer,
            }
        with self._lock:
            state = self._states.get(config.name, _State())
        data["status"] = STATUS_DISABLED if not config.enabled else state.status
        data["error"] = state.error
        data["tools"] = state.tools
        data["authorization_url"] = state.authorization_url
        return data

    def server_view(self, name: str) -> dict[str, Any]:
        """Return one server's view without a probe.

        Args:
            name: The server name.

        Returns:
            The view.
        """
        return self._view(self._get(name))

    def server_icon(self, name: str) -> str | None:
        """Return one server's logo; this never starts the server.

        Args:
            name: The server name.

        Returns:
            The logo as a data URL, or ``None``.
        """
        config = self._get(name)
        with self._lock:
            info = self._states.get(name, _State()).info
        subject = IconSubject(
            declared=tuple(icon.src for icon in (info.icons or [])) if info else (),
            website=info.websiteUrl if info else None,
            url=config.url,
            command=config.command,
            args=tuple(config.args),
        )
        folder = self.store.path.parent
        icon = find_icon(folder, subject, self.environ)
        known = None if icon else named_subject(config.plugin_server or name)
        return find_icon(folder, known, self.environ) if known else icon

    def host_icon(self, host: str) -> str | None:
        """Return the logo of an account server, from its host alone.

        Args:
            host: The server's host.

        Returns:
            The logo as a data URL, or ``None``.
        """
        return find_icon(self.store.path.parent, IconSubject(url=f"https://{host}"), self.environ)

    def list_servers(self, *, probe: bool = True) -> list[dict[str, Any]]:
        """List the servers, with new ones from the user's CLIs; probe each enabled one that has no known state.

        Args:
            probe: Whether to probe servers with no known state.

        Returns:
            The views.
        """
        try:
            self._import_cli_servers()
        except Exception as error:
            # The list must open without the CLIs' servers; the message could hold a value, so only its type goes out.
            logger.warning("The MCP servers of the CLIs cannot be added: %s", type(error).__name__)
        self._sync_plugins()
        # Copy the generations before the read: an edit between the two then
        # changes the generation, and the probe of the old config saves nothing.
        with self._lock:
            before = dict(self._generations)
        servers = self.store.read()
        if probe:
            with self._lock:
                pending = [
                    config
                    for config in servers
                    if config.enabled and config.name not in self._states and config.name not in self._probing
                ]
                self._probing.update(config.name for config in pending)
            if pending:
                pool = concurrent.futures.ThreadPoolExecutor(len(pending), thread_name_prefix="local-mcp-probe")
                futures = [
                    pool.submit(self._probe_in_background, config, before.get(config.name, 0)) for config in pending
                ]
                concurrent.futures.wait(futures, timeout=_LIST_PROBE_SECONDS)
                pool.shutdown(wait=False)
        return [self._view(config) for config in servers]

    def _probe_in_background(self, config: ServerConfig, generation: int) -> None:
        """Probe one server for the list and record its state.

        Args:
            config: The server.
            generation: The server's generation when the probe started.
        """
        try:
            state = self._probe(config)
        finally:
            with self._lock:
                self._probing.discard(config.name)
        with self._lock:
            # A connect, logout, edit or removal while the probe ran knows better.
            if config.name not in self._states and self._generations.get(config.name, 0) == generation:
                self._states[config.name] = state

    def _set_state(self, name: str, state: _State) -> None:
        """Record a server's state.

        Args:
            name: The server name.
            state: The state.
        """
        with self._lock:
            self._states[name] = state

    # Probes

    def _probe(self, config: ServerConfig, token: str | None = None) -> _State:
        """Start a session, read the tools and stop.

        Args:
            config: The server.
            token: A fresh access token to use instead of the stored one.

        Returns:
            The state.
        """
        if config.type == "stdio":
            return self._probe_stdio(config)
        try:
            headers = self._headers(config, token)
        except McpOAuthError as error:
            status = STATUS_NEEDS_AUTH if error.code == "mcp_connection.reauth_required" else STATUS_FAILED
            return _State(status, error.code)
        if headers is None:
            return _State(STATUS_FAILED, "mcp_connection.invalid_request")
        try:
            names, info = asyncio.run(asyncio.wait_for(self._http_tools(config, headers), config.startup_timeout_sec))
        except Exception as error:
            refused = any(
                isinstance(leaf, httpx.HTTPStatusError) and leaf.response.status_code in (401, 403)
                for leaf in _leaf_errors(error)
            )
            if refused and not config.bearer_token_env_var:
                return _State(STATUS_NEEDS_AUTH, "mcp_connection.needs_auth")
            logger.info("The local MCP server %s did not answer: %s", config.name, type(error).__name__)
            return _State(STATUS_FAILED, "mcp_connection.tools_unavailable")
        return _State(STATUS_CONNECTED, None, sorted(name for name in names if _keep_tool(config, name)), info=info)

    async def _http_tools(self, config: ServerConfig, headers: dict[str, str]) -> tuple[list[str], Implementation]:
        """List an HTTP server's tools.

        Args:
            config: The server.
            headers: The request headers.

        Returns:
            The tool names, and what the server says about itself.
        """
        client = httpx.AsyncClient(
            headers=headers,
            timeout=_HTTP_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
            transport=self.transport,
        )
        async with (
            client,
            streamable_http_client(config.url or "", http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            info = (await session.initialize()).serverInfo
            result = await session.list_tools()
        return [tool.name for tool in result.tools], info

    def _probe_stdio(self, config: ServerConfig) -> _State:
        """Start a stdio server, read its tools and stop it.

        Args:
            config: The server.

        Returns:
            The state.
        """
        session = _StdioSession(
            _stdio_parameters(config, self.environ, self._imported_values(config)), config.startup_timeout_sec
        )
        try:
            session.start()
            result = session.request("tools/list", {}, config.startup_timeout_sec)
        except Exception as error:
            logger.info("The local MCP server %s did not start: %s", config.name, type(error).__name__)
            return _State(STATUS_FAILED, "mcp_connection.tools_unavailable")
        finally:
            session.close()
        names = sorted(tool["name"] for tool in _filter_roster(result, config)["tools"])
        return _State(STATUS_CONNECTED, None, names, info=session.info)

    def _helper_headers(self, config: ServerConfig) -> dict[str, str]:
        """Run the header helper, as Claude Code's ``headersHelper`` does, with its cache.

        Args:
            config: The server.

        Returns:
            The headers the helper prints as a JSON object.

        Raises:
            McpOAuthError: When the helper fails or prints something else.
        """
        if not config.headers_helper:
            return {}
        with self._lock:
            cached = self._helper_cache.get(config.name)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        env = {**self.environ, "SKYNET_MCP_SERVER_NAME": config.name, "SKYNET_MCP_SERVER_URL": config.url or ""}
        try:
            if IS_WINDOWS:
                done = _run_windows_helper(config.headers_helper, env)
            else:
                done = subprocess.run(
                    ["/bin/sh", "-c", config.headers_helper],
                    capture_output=True,
                    text=True,
                    timeout=_HELPER_TIMEOUT_SECONDS,
                    env=env,
                    check=False,
                )
            headers = json.loads(done.stdout) if done.returncode == 0 else None
        except (OSError, subprocess.SubprocessError, ValueError):
            headers = None
        if not isinstance(headers, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in headers.items()
        ):
            raise McpOAuthError("mcp_connection.invalid_request", 502)
        if config.headers_helper_ttl_sec:
            with self._lock:
                self._helper_cache[config.name] = (time.monotonic() + config.headers_helper_ttl_sec, headers)
        return headers

    def _headers(self, config: ServerConfig, token: str | None = None) -> dict[str, str] | None:
        """Build an HTTP server's request headers.

        Args:
            config: The server.
            token: A fresh access token; the stored one is used when it is ``None``.

        Returns:
            The headers, or ``None`` when the bearer environment variable is missing.
        """
        headers = {**config.headers, **self._imported_values(config), **self._helper_headers(config)}
        if config.bearer_token_env_var:
            value = self.environ.get(config.bearer_token_env_var)
            if not value:
                return None
            headers["Authorization"] = f"Bearer {value}"
            return headers
        token = token or self.access_token(config.name)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    # Actions

    def connect(self, name: str) -> dict[str, Any]:
        """Reconnect a server, and start a browser sign-in when it needs one.

        Args:
            name: The server name.

        Returns:
            The view; during a sign-in it holds ``needs_auth`` and the authorization URL.

        Raises:
            McpOAuthError: When the server is off, or discovery or registration fails.
        """
        # Two connects at once would each bind a listener and orphan one of them.
        with self._name_lock(name):
            config = self._get(name)
            if not config.enabled:
                raise McpOAuthError("mcp_connection.disabled", 409, name=name)
            self._stop_login(name)
            with self._lock:
                self._helper_cache.pop(name, None)
                generation = self._generations.get(name, 0)
            state = self._probe(config)
            if state.status != STATUS_NEEDS_AUTH or config.type != "http" or config.bearer_token_env_var:
                self._set_state(name, state)
                return self._view(config)
            attempt = self._start_attempt(config, None)
            self._set_state(name, _State(STATUS_NEEDS_AUTH, None, None, attempt.url))
            thread = threading.Thread(
                target=self._login,
                args=(config, attempt, generation),
                name=f"local-mcp-login-{name}",
                daemon=True,
            )
            with self._lock:
                self._logins[name] = thread
            thread.start()
            return self._view(config)

    def wait_for_login(self, name: str, timeout: float | None = None) -> None:
        """Wait for a running sign-in to end.

        Args:
            name: The server name.
            timeout: Seconds to wait.
        """
        with self._lock:
            thread = self._logins.get(name)
        if thread is not None:
            thread.join(timeout)

    def logout(self, name: str) -> dict[str, Any]:
        """Sign out: delete the stored tokens.

        Args:
            name: The server name.

        Returns:
            The view.
        """
        with self._name_lock(name):
            config = self._get(name)
            self._stop_login(name)
            if config.type == "http":
                self.secrets.delete(self._token_account(config))
            self._set_state(name, _State(STATUS_NEEDS_AUTH if config.type == "http" else None))
            return self._view(config)

    def _stop_login(self, name: str) -> None:
        """Stop a running sign-in's listener, and mark any sign-in in flight as cancelled.

        Args:
            name: The server name.
        """
        with self._lock:
            self._generations[name] = self._generations.get(name, 0) + 1
            listener = self._listeners.pop(name, None)
        if listener is not None:
            listener.finish({"error": "cancelled"})

    def _login_current(self, config: ServerConfig, generation: int) -> bool:
        """Tell whether a sign-in may still store its tokens; call it under the server's lock.

        Args:
            config: The config the sign-in started with.
            generation: The sign-in's generation.

        Returns:
            Whether no logout, removal, new connect or config change came since the sign-in began.
        """
        with self._lock:
            if self._generations.get(config.name, 0) != generation:
                return False
        return self._servers().get(config.name) == config

    def close(self) -> None:
        """Stop every running sign-in."""
        with self._lock:
            names = list(self._listeners)
        for name in names:
            self._stop_login(name)

    # OAuth

    def _http(self) -> httpx.Client:
        """Return an HTTP client for discovery and token calls.

        Returns:
            The client.
        """
        return httpx.Client(timeout=_HTTP_TIMEOUT, follow_redirects=False, trust_env=False, transport=self.transport)

    def _first_json(self, client: httpx.Client, urls: list[str]) -> dict[str, Any] | None:
        """Read the first metadata document that answers.

        Args:
            client: The HTTP client.
            urls: The candidate URLs, in order.

        Returns:
            The document, or ``None``.
        """
        for url in urls:
            try:
                response = client.get(url, headers={"Accept": "application/json"})
            except httpx.HTTPError:
                continue
            if response.status_code == 200:
                with contextlib.suppress(ValueError):
                    data = response.json()
                    if isinstance(data, dict):
                        return data
        return None

    def _discover(self, config: ServerConfig) -> _Plan:
        """Find the authorization server, the resource and the scope (RFC 9728, RFC 8414).

        Args:
            config: The HTTP server.

        Returns:
            The plan.

        Raises:
            McpOAuthError: When discovery fails, the issuer differs, or PKCE S256 is missing.
        """
        url = config.url or ""
        headers = {
            **config.headers,
            **self._imported_values(config),
            **self._helper_headers(config),
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "Skynet", "version": "1"},
            },
        }
        with self._http() as client:
            try:
                probe = client.post(url, headers=headers, json=body)
            except httpx.HTTPError as error:
                raise McpOAuthError("mcp_connection.discovery_failed", 502) from error
            raw_prm = self._first_json(
                client,
                build_protected_resource_metadata_discovery_urls(
                    extract_field_from_www_auth(probe, "resource_metadata"), url
                ),
            )
            prm = None
            if raw_prm is not None:
                try:
                    prm = ProtectedResourceMetadata.model_validate(raw_prm)
                except ValidationError as error:
                    raise McpOAuthError("mcp_connection.discovery_failed", 502) from error
                # RFC 9728 section 3.3: metadata for another resource must not be used.
                if not check_resource_allowed(
                    requested_resource=resource_url_from_server_url(url), configured_resource=str(prm.resource)
                ):
                    raise McpOAuthError("mcp_connection.discovery_failed", 502)
            configured_issuer = config.oauth.authorization_server_issuer if config.oauth else None
            # The raw value keeps the issuer as written; the URL model may add a slash.
            issuer = configured_issuer or (str(raw_prm["authorization_servers"][0]) if raw_prm else None)
            raw_metadata = self._first_json(
                client, build_oauth_authorization_server_metadata_discovery_urls(issuer, url)
            )
        if raw_metadata is None:
            raise McpOAuthError("mcp_connection.discovery_failed", 502)
        try:
            metadata = OAuthMetadata.model_validate(raw_metadata)
        except ValidationError as error:
            raise McpOAuthError("mcp_connection.discovery_failed", 502) from error
        parts = urlsplit(url)
        expected = issuer or f"{parts.scheme}://{parts.netloc}"
        if not issuers_match(str(metadata.issuer), expected):
            raise McpOAuthError("mcp_connection.issuer_mismatch", 502)
        if "S256" not in (metadata.code_challenge_methods_supported or []):
            raise McpOAuthError("mcp_connection.pkce_unsupported", 502)
        resource = config.oauth_resource or (raw_prm or {}).get("resource") or resource_url_from_server_url(url)
        if config.scopes:
            scope, discovered = " ".join(config.scopes), False
        else:
            scope = get_client_metadata_scopes(extract_scope_from_www_auth(probe), prm, metadata)
            discovered = scope is not None
        return _Plan(
            issuer=str(raw_metadata.get("issuer") or metadata.issuer),
            metadata=metadata,
            resource=str(resource),
            scope=scope,
            scope_discovered=discovered,
            # The SDK model drops this RFC 9207 field, so it comes from the raw document.
            iss_supported=raw_metadata.get("authorization_response_iss_parameter_supported") is True,
        )

    def _redirect(self, config: ServerConfig, plan: _Plan) -> tuple[int, str]:
        """Choose the listener port and the redirect URI.

        The path names the server, so one server's redirect cannot finish
        another's, and the client document lists no other redirect. The redirect
        of a client that the user registered stays the plain one when RFC 9207
        already tells servers apart.

        Args:
            config: The server.
            plan: The discovery plan.

        Returns:
            The port to bind (0 for any) and the redirect URI, with ``{port}``
            in place of a port that is not known yet.
        """
        oauth = config.oauth or OAuthSettings()
        own_client = oauth.callback_url or oauth.client_id
        suffix = "" if plan.iss_supported and own_client else f"/{callback_id(config.url or '')}"
        if oauth.callback_url:
            parts = urlsplit(oauth.callback_url)
            path = parts.path.rstrip("/")
            if suffix and not path.endswith(suffix):
                path += suffix
            return oauth.callback_port or parts.port or 0, f"{parts.scheme}://{parts.netloc}{path}"
        return oauth.callback_port or 0, f"http://127.0.0.1:{{port}}/callback{suffix}"

    def _start_attempt(self, config: ServerConfig, plan: _Plan | None, *, scope_override: bool = False) -> _Attempt:
        """Discover, bind the listener, pick the client and build the authorization URL.

        Args:
            config: The HTTP server.
            plan: A plan to reuse, or ``None`` to discover.
            scope_override: Ask for no scope, for the Codex retry.

        Returns:
            The attempt, with its listener serving.

        Raises:
            McpOAuthError: When discovery or registration fails.
        """
        plan = plan or self._discover(config)
        if scope_override:
            plan = _Plan(plan.issuer, plan.metadata, plan.resource, None, False, plan.iss_supported)
        oauth = config.oauth or OAuthSettings()
        methods = plan.metadata.token_endpoint_auth_methods_supported or []
        # The CIMD document names only the default redirect, so a custom callback URL uses DCR.
        cimd = (
            not oauth.client_id
            and not oauth.callback_url
            and plan.metadata.client_id_metadata_document_supported is True
            and "none" in methods
            and serves_client_documents(self.site_url)
        )
        port, template = self._redirect(config, plan)
        state = secrets_module.token_urlsafe(32)
        path = urlsplit(template.replace("{port}", "1")).path
        try:
            server = _CallbackServer(port, path, state)
        except OSError as error:
            raise McpOAuthError("mcp_connection.invalid_request", 409) from error
        redirect_uri = template.replace("{port}", str(server.server_address[1]))
        try:
            client = self._pick_client(config, plan, redirect_uri, cimd)
        except BaseException:
            server.server_close()
            raise
        pkce = PKCEParameters.generate()
        params = {
            "response_type": "code",
            "client_id": client.client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": plan.resource,
        }
        if plan.scope:
            params["scope"] = plan.scope
        endpoint = str(plan.metadata.authorization_endpoint)
        url = f"{endpoint}{'&' if '?' in endpoint else '?'}{urlencode(params)}"
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="local-mcp-callback", daemon=True
        )
        thread.start()
        with self._lock:
            self._listeners[config.name] = server
        return _Attempt(plan, client, redirect_uri, state, pkce.code_verifier, url, server, thread)

    def _pick_client(self, config: ServerConfig, plan: _Plan, redirect_uri: str, cimd: bool) -> _Client:
        """Pick the OAuth client: pre-registered, then DCR, then CIMD.

        A server refuses a client document only on its own page in the
        browser, with no callback, so nothing can follow it. A refused
        registration is an answer to Skynet, so the document can still follow.

        Args:
            config: The server.
            plan: The discovery plan.
            redirect_uri: The redirect URI.
            cimd: Whether the CIMD client applies.

        Returns:
            The client.

        Raises:
            McpOAuthError: When no client is possible.
        """
        oauth = config.oauth or OAuthSettings()
        if oauth.client_id:
            return _Client(oauth.client_id, self.secrets.load(self._client_account(config)))
        try:
            return self._register(plan, redirect_uri)
        except McpOAuthError:
            if not cimd:
                raise
            return _Client(f"{self.site_url}/oauth/{callback_id(config.url or '')}/client.json")

    def _register(self, plan: _Plan, redirect_uri: str) -> _Client:
        """Register Skynet dynamically.

        Args:
            plan: The discovery plan.
            redirect_uri: The redirect URI.

        Returns:
            The registered client.

        Raises:
            McpOAuthError: When the server has no registration or refuses it.
        """
        if plan.metadata.registration_endpoint is None:
            raise McpOAuthError("mcp_connection.registration_required", 400)
        body: dict[str, Any] = {
            "client_name": "Skynet",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }
        if plan.scope:
            body["scope"] = plan.scope
        with self._http() as client:
            try:
                response = client.post(str(plan.metadata.registration_endpoint), json=body)
                data = response.json() if response.status_code in (200, 201) else None
            except (httpx.HTTPError, ValueError) as error:
                raise McpOAuthError("mcp_connection.registration_required", 400) from error
        if not isinstance(data, dict) or not isinstance(data.get("client_id"), str):
            raise McpOAuthError("mcp_connection.registration_required", 400)
        secret = data.get("client_secret")
        return _Client(data["client_id"], secret if isinstance(secret, str) else None)

    def _login(self, config: ServerConfig, attempt: _Attempt, generation: int) -> None:
        """Open the browser, wait for the redirect, exchange the code and probe.

        Args:
            config: The server.
            attempt: The first attempt.
            generation: The sign-in's generation; a logout or a new connect changes it.
        """
        retried = False
        try:
            while True:
                try:
                    self.open_browser(attempt.url)
                    finished = attempt.server.done.wait(_LOGIN_TIMEOUT_SECONDS)
                    result = attempt.server.result
                finally:
                    attempt.server.shutdown()
                    attempt.server.server_close()
                    with self._lock:
                        if self._listeners.get(config.name) is attempt.server:
                            del self._listeners[config.name]
                if not finished or result is None:
                    raise McpOAuthError("mcp_connection.state_expired", 408)
                if result.get("error") == "cancelled":
                    return
                if "error" in result:
                    if attempt.plan.scope_discovered and not retried:
                        retried = True
                        with self._name_lock(config.name):
                            if not self._login_current(config, generation):
                                return
                            attempt = self._start_attempt(config, attempt.plan, scope_override=True)
                            self._set_state(config.name, _State(STATUS_NEEDS_AUTH, None, None, attempt.url))
                        continue
                    raise McpOAuthError(callback_error_key(result["error"]), 400)
                break
            iss = result.get("iss")
            if attempt.plan.iss_supported and not iss:
                raise McpOAuthError("mcp_connection.issuer_missing", 400)
            if iss and not issuers_match(iss, attempt.plan.issuer):
                raise McpOAuthError("mcp_connection.issuer_mismatch", 400)
            # The lock holds a logout, removal or edit until the tokens are stored, and the
            # check stops a sign-in that one of them already cancelled.
            with self._name_lock(config.name):
                if not self._login_current(config, generation):
                    return
                token = self._exchange(config, attempt, result["code"])
                self._set_state(config.name, self._probe(config, token))
        except McpOAuthError as error:
            self._set_failed(config, generation, error.code)
        except Exception as error:
            logger.info("The local MCP sign-in for %s failed: %s", config.name, type(error).__name__)
            self._set_failed(config, generation, "mcp_connection.exchange_failed")

    def _set_failed(self, config: ServerConfig, generation: int, code: str) -> None:
        """Record a failed sign-in, unless a newer action replaced it.

        Args:
            config: The config the sign-in started with.
            generation: The sign-in's generation.
            code: The error code.
        """
        with self._name_lock(config.name):
            if self._login_current(config, generation):
                self._set_state(config.name, _State(STATUS_FAILED, code))

    def _client_auth(self, plan: _Plan, client: _Client, form: dict[str, str]) -> dict[str, str]:
        """Add client authentication to a token request.

        Args:
            plan: The discovery plan.
            client: The client.
            form: The form; changed in place.

        Returns:
            Extra headers.
        """
        if client.client_secret is None:
            form["client_id"] = client.client_id
            return {}
        methods = plan.metadata.token_endpoint_auth_methods_supported or []
        if "client_secret_post" in methods and "client_secret_basic" not in methods:
            form["client_id"] = client.client_id
            form["client_secret"] = client.client_secret
            return {}
        pair = f"{quote(client.client_id, safe='')}:{quote(client.client_secret, safe='')}"
        return {"Authorization": f"Basic {base64.b64encode(pair.encode()).decode()}"}

    def _token_call(
        self, endpoint: str, plan: _Plan, client: _Client, form: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        """Send one token request.

        Args:
            endpoint: The token endpoint.
            plan: The discovery plan.
            client: The client.
            form: The form.

        Returns:
            The HTTP status and the JSON body.

        Raises:
            McpOAuthError: When the server does not answer.
        """
        headers = {"Accept": "application/json", **self._client_auth(plan, client, form)}
        with self._http() as http:
            try:
                response = http.post(endpoint, data=form, headers=headers)
                data = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise McpOAuthError("mcp_connection.exchange_failed", 502) from error
        return response.status_code, data if isinstance(data, dict) else {}

    def _exchange(self, config: ServerConfig, attempt: _Attempt, code: str) -> str:
        """Exchange the code with PKCE and ``resource``, and store the tokens.

        Args:
            config: The server.
            attempt: The attempt.
            code: The authorization code.

        Returns:
            The access token.

        Raises:
            McpOAuthError: When the exchange fails.
        """
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": attempt.redirect_uri,
            "code_verifier": attempt.verifier,
            "resource": attempt.plan.resource,
        }
        endpoint = str(attempt.plan.metadata.token_endpoint)
        status, data = self._token_call(endpoint, attempt.plan, attempt.client, form)
        if status != 200 or not isinstance(data.get("access_token"), str):
            raise McpOAuthError("mcp_connection.exchange_failed", 502)
        record = {
            "server_name": config.name,
            "url": config.url,
            "issuer": attempt.plan.issuer,
            "client_id": attempt.client.client_id,
            "client_secret": attempt.client.client_secret if not (config.oauth and config.oauth.client_id) else None,
            "token_endpoint": endpoint,
            "token_endpoint_auth_methods": attempt.plan.metadata.token_endpoint_auth_methods_supported or [],
            "resource": attempt.plan.resource,
        }
        self._save_tokens(config, record, data)
        return data["access_token"]

    def _save_tokens(self, config: ServerConfig, record: dict[str, Any], data: Mapping[str, Any]) -> None:
        """Store a token response in the Keychain.

        Args:
            config: The server.
            record: The binding fields and the old tokens.
            data: The token response.
        """
        expires_in = data.get("expires_in")
        record = {
            **record,
            "access_token": data["access_token"],
            "token_type": data.get("token_type", "Bearer"),
            "refresh_token": data.get("refresh_token") or record.get("refresh_token"),
            "scope": data.get("scope") or record.get("scope"),
            "expires_at": int(time.time() * 1000) + int(expires_in) * 1000
            if isinstance(expires_in, int | float)
            else None,
        }
        self.secrets.save(self._token_account(config), json.dumps(record))

    def access_token(self, name: str, url: str | None = None) -> str | None:
        """Return a current access token, refreshed when it ends within 60 seconds.

        Args:
            name: The server name.
            url: The URL the caller sends to; when the server now has another
                URL, there is no token for the caller.

        Returns:
            The token, or ``None`` when the server has no sign-in.

        Raises:
            McpOAuthError: When the sign-in is bound to another client or issuer,
                or the refresh is refused; the stored tokens are then deleted.
        """
        config = self._get(name)
        if config.type != "http" or (url is not None and config.url != url):
            return None
        # One refresh at a time: a provider that rotates refresh tokens refuses the second use of the old one.
        with self._refresh_lock:
            return self._current_token(config)

    def _current_token(self, config: ServerConfig) -> str | None:
        """Read the stored token, check its binding and refresh it when needed; call it under the refresh lock.

        Args:
            config: The HTTP server.

        Returns:
            The token, or ``None`` when the server has no sign-in.

        Raises:
            McpOAuthError: When the sign-in no longer fits the config, or the refresh is refused.
        """
        name = config.name
        account = self._token_account(config)
        raw = self.secrets.load(account)
        if raw is None:
            return None
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if not isinstance(record, dict) or record.get("url") != config.url:
            return None
        oauth = config.oauth or OAuthSettings()
        if (oauth.client_id and record.get("client_id") != oauth.client_id) or (
            oauth.authorization_server_issuer
            and not issuers_match(str(record.get("issuer")), oauth.authorization_server_issuer)
        ):
            self.secrets.delete(account)
            raise McpOAuthError("mcp_connection.reauth_required", 401, name=name)
        expires_at = record.get("expires_at")
        if not isinstance(expires_at, int) or expires_at - _REFRESH_LEAD_MS > time.time() * 1000:
            return str(record["access_token"])
        if not record.get("refresh_token"):
            self.secrets.delete(account)
            raise McpOAuthError("mcp_connection.reauth_required", 401, name=name)
        return self._refresh(config, account, record)

    def _refresh(self, config: ServerConfig, account: str, record: dict[str, Any]) -> str:
        """Refresh the tokens with ``resource``; keep the old refresh token when none comes back.

        Args:
            config: The server.
            account: The Keychain account.
            record: The stored record.

        Returns:
            The new access token.

        Raises:
            McpOAuthError: When the refresh is refused or fails.
        """
        secret = record.get("client_secret")
        if config.oauth and config.oauth.client_id:
            secret = self.secrets.load(self._client_account(config))
        client = _Client(str(record["client_id"]), secret)
        metadata = OAuthMetadata.model_construct(
            token_endpoint_auth_methods_supported=record.get("token_endpoint_auth_methods") or []
        )
        plan = _Plan(str(record.get("issuer")), metadata, str(record.get("resource")), None, False, False)
        form = {"grant_type": "refresh_token", "refresh_token": str(record["refresh_token"])}
        if record.get("resource"):
            form["resource"] = str(record["resource"])
        status, data = self._token_call(str(record["token_endpoint"]), plan, client, form)
        if status != 200 or not isinstance(data.get("access_token"), str):
            if data.get("error") in _REFRESH_REFUSED:
                self.secrets.delete(account)
                with self._lock:
                    self._states[config.name] = _State(STATUS_NEEDS_AUTH, "mcp_connection.reauth_required")
                raise McpOAuthError("mcp_connection.reauth_required", 401, name=config.name)
            raise McpOAuthError("mcp_connection.exchange_failed", 502)
        self._save_tokens(config, record, data)
        return data["access_token"]

    # Runs

    def _required_token(self, name: str, url: str) -> str:
        """Return the current OAuth token for the broker's URL, or ask for a new sign-in.

        Args:
            name: The server name.
            url: The URL the broker is pinned to.

        Returns:
            The token.

        Raises:
            McpOAuthError: When there is no sign-in for that URL.
        """
        token = self.access_token(name, url)
        if token is None:
            raise McpOAuthError("mcp_connection.reauth_required", 401, name=name)
        return token

    def _loaded_by(
        self,
        provider_id: str,
        account: Mapping[str, str],
        project: Path | None = None,
        engine_mode: str | None = None,
    ) -> tuple[str, set[str], set[str]]:
        """Return the servers that a CLI loads from its own config.

        Args:
            provider_id: The CLI's chat provider.
            account: The variables of the CLI's account, which can move its config folder.
            project: The chat's folder, or ``None`` to read only the user's own config.
            engine_mode: The engine's permission mode of the chat, or ``None`` when Skynet starts the CLI itself.

        Returns:
            The CLI's name in the import, or ``""``, the names of its servers and their :func:`place_mark`. All are
            empty for a CLI whose config Skynet does not read: a server twice is better than a lost one.
        """
        if self.cli_home is None:
            return "", set(), set()
        environ = {**self._cli_environ(), **cli_settings.known_env(provider_id), **account}
        source = _CLI_SOURCES.get(provider_id, "")
        if provider_id in _CLI_FILES:
            variable, folder, file = _CLI_FILES[provider_id]
            path = Path(environ.get(variable) or self.cli_home / folder) / file
            found = own_servers(source or provider_id, path, environ)
        elif source:
            found = [s for s in find_servers(self.cli_home, environ).servers if s.config["source"] == source]
        else:
            return "", set(), set()
        # The engine loads the project's Cursor config only with full access, as its ``cursorLoadsProjectConfig`` does.
        loads_project = provider_id != "acp:cursor" or engine_mode in (None, "full-access")
        if project is not None and loads_project:
            file = _CLI_PROJECT_FILES.get(provider_id)
            theirs = (
                own_servers(source or provider_id, project / file, environ)
                if file
                else project_servers(source, self.cli_home, environ, project)
            )
            # The project wins a name used twice, but Droid keeps the user's on and off in the user's own file.
            found = [*theirs, *found] if provider_id == "acp:factory-droid" else [*found, *theirs]
        own = [server.config for server in {s.config["name"]: s for s in found}.values() if not server.off]
        return (
            source,
            {config["name"] for config in own},
            {place_mark(config.get("url"), config.get("command"), config.get("args") or []) for config in own},
        )

    def run_server_names(
        self,
        *,
        plugins: bool = True,
        account_urls: Iterable[str] = (),
        cli: tuple[str, Mapping[str, str]] | None = None,
        project: Path | None = None,
        engine_mode: str | None = None,
        switches: Mapping[str, bool] | None = None,
    ) -> list[str]:
        """Return the enabled servers a local run gets.

        Args:
            plugins: False to leave out the servers of plugins, for a CLI that loads its own plugins.
            account_urls: The URLs that the account is connected to; a server with one of them stays out.
            cli: The provider and the account variables of the CLI that runs the turn. The servers that it
                loads itself stay out.
            project: The chat's folder, whose servers ``cli`` can load too.
            engine_mode: The engine's permission mode of the chat, or ``None`` when Skynet starts the CLI itself.
            switches: The servers that the user turned on or off for this chat, by name. They win over the list.

        Returns:
            The names.
        """
        self._sync_plugins()
        chosen = switches or {}
        held = {server_key(url) for url in account_urls if url}
        source, names, places = self._loaded_by(*cli, project, engine_mode) if cli else ("", set(), set())
        return [
            server.name
            for server in self.store.read()
            if chosen.get(server.name, server.enabled)
            and (plugins or not server.plugin)
            and not (server.url and server_key(server.url) in held)
            and not (source and server.source == source and (server.cli_name or server.name) in names)
            and place_mark(server.url, server.command, server.args) not in places
        ]

    def tool_approvals(self, name: str) -> dict[str, str]:
        """Return a server's tool approval modes.

        Args:
            name: The server name.

        Returns:
            The modes by tool name.
        """
        return dict(self._get(name).tool_approvals)

    def run_broker(
        self,
        name: str,
        *,
        check_admission: Callable[[], None],
        authorize_tool: Callable[[str, str, dict[str, Any]], bool] | None,
        switched_on: bool = False,
    ) -> LocalStdioBroker | LocalHttpBroker:
        """Open a run broker for one enabled server.

        Args:
            name: The server name.
            check_admission: The run's admission guard.
            authorize_tool: The approval gate.
            switched_on: Whether the user turned the server on for this chat, also when the list has it off.

        Returns:
            The broker; a stdio broker must be closed when the run ends.

        Raises:
            McpOAuthError: When the server is off or missing.
        """
        config = self._get(name)
        if not config.enabled and not switched_on:
            raise McpOAuthError("mcp_connection.disabled", 409, name=name)
        if config.type == "stdio":
            return LocalStdioBroker(
                config,
                self.environ,
                self._imported_values(config),
                check_admission=check_admission,
                authorize_tool=authorize_tool,
            )
        headers = {**config.headers, **self._imported_values(config), **self._helper_headers(config)}
        value = self.environ.get(config.bearer_token_env_var) if config.bearer_token_env_var else None
        if value:
            headers["Authorization"] = f"Bearer {value}"
        # A server with no sign-in may not need one; a signed-in server gets a fresh token on each request.
        signed_in = not config.bearer_token_env_var and self.secrets.load(self._token_account(config)) is not None
        token_source = partial(self._required_token, name, config.url or "") if signed_in else None
        return LocalHttpBroker(
            config,
            check_admission=check_admission,
            authorize_tool=authorize_tool,
            headers=headers or None,
            allow_private=True,
            timeout_seconds=config.tool_timeout_sec,
            deadline_seconds=config.tool_timeout_sec,
            token_source=token_source,
        )


_manager: LocalMcpManager | None = None
_manager_lock = threading.Lock()


def get_manager() -> LocalMcpManager:
    """Return the process's manager, bound to the local state folder.

    Returns:
        The manager.
    """
    global _manager
    with _manager_lock:
        if _manager is None:
            # With the engine in WSL, the chats use the CLIs of the Linux system, and the engine lists their servers.
            cli_home = None if wsl_engine.is_on() else Path.home()
            _manager = LocalMcpManager(settings.local_state_dir, cli_home=cli_home)
        return _manager
