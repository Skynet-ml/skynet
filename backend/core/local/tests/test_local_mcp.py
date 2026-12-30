"""Tests for the Mac app's local MCP servers: config, stdio, loopback OAuth and run brokers."""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import hashlib
import json
import logging
import os
import shlex
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from mcp.types import Implementation
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ...billing import mcp_broker
from ...billing import model_gateway as gateway_module
from ...billing.budgets import BudgetService
from ...billing.env_connectors import CONNECTOR_ROUTES_KEY, CONNECTORS_KEY
from ...billing.mcp_oauth_client import McpOAuthError
from ...billing.model_gateway import ModelGateway
from ...billing.runtime import BudgetRuntime
from ...config import settings
from ...platform_compat import IS_WINDOWS
from ...storage.models import Base, BillingCustomerModel
from .. import keychain, local_mcp, server_icons
from .test_keychain import FakeSecurity

MCP_URL = "http://mcp.test/mcp"
ISSUER = "http://mcp.test"
SITE = "https://skynetml.test"

FAKE_SERVER = textwrap.dedent(
    """
    import os
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("fake")

    @server.tool()
    def echo(text: str) -> str:
        return "echo:" + text

    @server.tool()
    def secret_env() -> str:
        return os.environ.get("PICKED", "-") + "|" + os.environ.get("NOT_PICKED", "-")

    @server.tool()
    def pid() -> str:
        return str(os.getpid())

    server.run()
    """
)


# A stdio MCP server that answers a tool call with the JSON-RPC error -32000, as a live server may.
ERROR_SERVER = textwrap.dedent(
    """
    import json, os, sys

    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method, answer = message["method"], {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            answer["result"] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "error", "version": "1"},
            }
        elif method == "tools/list":
            schema = {"type": "object", "properties": {}}
            answer["result"] = {"tools": [{"name": name, "inputSchema": schema} for name in ("pid", "fail")]}
        elif method == "tools/call" and message["params"]["name"] == "fail":
            answer["error"] = {"code": -32000, "message": "busy with " + str(os.environ.get("NOTES_KEY"))}
        else:
            answer["result"] = {"content": [{"type": "text", "text": str(os.getpid())}]}
        print(json.dumps(answer), flush=True)
    """
)


class FakeAuthServer:
    """A fake MCP server behind a fake OAuth authorization server, on one mock transport."""

    def __init__(
        self,
        *,
        cimd: bool = False,
        dcr: bool = True,
        iss_supported: bool = False,
        prm_scopes: list[str] | None = None,
        refuse_scopes: bool = False,
        expires_in: int = 3600,
        prm: dict[str, Any] | None = None,
        on_token: Callable[[], None] | None = None,
    ) -> None:
        """Set how the fake authorization server behaves.

        Args:
            cimd: Advertise client ID metadata documents.
            dcr: Offer dynamic client registration.
            iss_supported: Advertise the RFC 9207 ``iss`` callback parameter.
            prm_scopes: The scopes the resource metadata names.
            refuse_scopes: Make the fake browser get ``invalid_scope`` when a scope is asked.
            expires_in: Access token lifetime in seconds.
            prm: A resource metadata document to serve instead of the valid one.
            on_token: Called at the start of each token request.
        """
        self.prm = prm
        self.on_token = on_token
        self.cimd = cimd
        self.dcr = dcr
        self.iss_supported = iss_supported
        self.prm_scopes = prm_scopes
        self.refuse_scopes = refuse_scopes
        self.expires_in = expires_in
        self.valid_tokens = {"at-1"}
        self.registrations: list[dict[str, Any]] = []
        self.token_requests: list[dict[str, str]] = []
        self.token_auth: list[str | None] = []
        self.authorizations: list[dict[str, str]] = []
        self.codes: dict[str, dict[str, str]] = {}
        self.issued = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The response.
        """
        path = request.url.path
        if path == "/mcp":
            return self._mcp(request)
        if path == "/.well-known/oauth-protected-resource/mcp":
            if self.prm is not None:
                return httpx.Response(200, json=self.prm)
            body: dict[str, Any] = {"resource": MCP_URL, "authorization_servers": [ISSUER]}
            if self.prm_scopes is not None:
                body["scopes_supported"] = self.prm_scopes
            return httpx.Response(200, json=body)
        if path == "/.well-known/oauth-authorization-server":
            metadata: dict[str, Any] = {
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
                "client_id_metadata_document_supported": self.cimd,
                "authorization_response_iss_parameter_supported": self.iss_supported,
            }
            if self.dcr:
                metadata["registration_endpoint"] = f"{ISSUER}/register"
            return httpx.Response(200, json=metadata)
        if path == "/register":
            body = json.loads(request.content)
            self.registrations.append(body)
            return httpx.Response(201, json={**body, "client_id": "dcr-client"})
        if path == "/token":
            return self._token(request)
        return httpx.Response(404)

    def _mcp(self, request: httpx.Request) -> httpx.Response:
        """Serve MCP JSON-RPC to a valid bearer token, and a 401 challenge otherwise.

        Args:
            request: The request.

        Returns:
            The response.
        """
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        if bearer not in self.valid_tokens:
            challenge = f'Bearer resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'
            return httpx.Response(401, headers={"www-authenticate": challenge})
        if request.method != "POST":
            return httpx.Response(405)
        body = json.loads(request.content)
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": body["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-http", "version": "1"},
            }
        elif body["method"] == "tools/list":
            result = {"tools": [{"name": "search", "inputSchema": {"type": "object"}}]}
        else:
            result = {"content": [{"type": "text", "text": "found"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def _token(self, request: httpx.Request) -> httpx.Response:
        """Exchange a code with PKCE, or refresh a token.

        Args:
            request: The token request.

        Returns:
            The token response.
        """
        if self.on_token is not None:
            self.on_token()
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        self.token_auth.append(request.headers.get("authorization"))
        if form["grant_type"] == "authorization_code":
            grant = self.codes.pop(form["code"], None)
            if grant is None or grant["redirect_uri"] != form["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            if base64.urlsafe_b64encode(digest).decode().rstrip("=") != grant["code_challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
        elif form.get("refresh_token") != "rt-1":
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.issued += 1
        access = f"at-{self.issued}"
        self.valid_tokens.add(access)
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "token_type": "Bearer",
                "expires_in": self.expires_in,
                "refresh_token": "rt-1",
            },
        )

    def browser(self, *, iss: str | None = None, first_state: str | None = None) -> Callable[[str], None]:
        """Return a fake system browser that signs in and follows the redirect.

        Args:
            iss: The ``iss`` value to send, or ``None`` to send the real issuer only when advertised.
            first_state: Send one callback with this wrong state first.

        Returns:
            The browser.
        """

        def open_url(url: str) -> None:
            """Sign in at the authorization URL and call the loopback redirect.

            Args:
                url: The authorization URL.
            """
            params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            self.authorizations.append(params)
            redirect = params["redirect_uri"]
            if first_state is not None:
                wrong = httpx.get(redirect, params={"code": "x", "state": first_state})
                assert wrong.status_code == 400
            if self.refuse_scopes and params.get("scope"):
                answer = {"error": "invalid_scope", "state": params["state"]}
            else:
                code = f"code-{len(self.authorizations)}"
                self.codes[code] = {"redirect_uri": redirect, "code_challenge": params["code_challenge"]}
                answer = {"code": code, "state": params["state"]}
                if iss is not None:
                    answer["iss"] = iss
                elif self.iss_supported:
                    answer["iss"] = ISSUER
            # The listener answers on its own thread, so the browser call runs on one too.
            thread = threading.Thread(target=httpx.get, args=(redirect,), kwargs={"params": answer})
            thread.start()
            thread.join(5)

        return open_url


@pytest.fixture
def security() -> FakeSecurity:
    """Return an in-memory Keychain.

    Returns:
        The fake ``security`` tool.
    """
    return FakeSecurity()


def _manager(
    tmp_path: Path,
    security: FakeSecurity,
    auth: FakeAuthServer | None = None,
    browser: Callable[[str], None] | None = None,
    environ: dict[str, str] | None = None,
) -> local_mcp.LocalMcpManager:
    """Build a manager on a temp state folder.

    Args:
        tmp_path: Temp folder.
        security: The fake Keychain.
        auth: The fake servers, or ``None``.
        browser: The fake system browser.
        environ: The process environment the manager reads.

    Returns:
        The manager.
    """
    return local_mcp.LocalMcpManager(
        tmp_path,
        secrets=keychain.SecretStore(tmp_path, runner=security),
        transport=httpx.MockTransport(auth.handler) if auth is not None else None,
        open_browser=browser or (lambda url: None),
        environ=environ if environ is not None else {},
        site_url=SITE,
    )


@pytest.fixture
def fake_script(tmp_path: Path) -> Path:
    """Write the fake stdio MCP server script.

    Args:
        tmp_path: Temp folder.

    Returns:
        The script path.
    """
    path = tmp_path / "fake_server.py"
    path.write_text(FAKE_SERVER)
    return path


@pytest.fixture
def stdio_manager(tmp_path: Path, security: FakeSecurity, fake_script: Path) -> Iterator[local_mcp.LocalMcpManager]:
    """Return a manager with one stdio server named ``fake``.

    Args:
        tmp_path: Temp folder.
        security: The fake Keychain.
        fake_script: The fake server script.

    Yields:
        The manager.
    """
    manager = _manager(tmp_path, security, environ={"PICKED": "yes", "NOT_PICKED": "leak"})
    manager.add_server(
        {"name": "fake", "type": "stdio", "command": sys.executable, "args": [str(fake_script)], "env": ["PICKED"]}
    )
    yield manager
    manager.close()


def _rpc(broker: Any, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send one JSON-RPC request through a run broker.

    Args:
        broker: The broker.
        method: The MCP method.
        params: The params.

    Returns:
        The JSON-RPC result.
    """
    answer = broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    return json.loads(answer.body)["result"]


# Config


def test_config_add_edit_remove_round_trips_through_the_file(tmp_path: Path, security: FakeSecurity) -> None:
    """Add, edit and remove one server; the file keeps the fields and never the client secret."""
    manager = _manager(tmp_path, security)

    added = manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": "http://192.168.1.20:8080/mcp",
            "headers": {"X-Team": "core"},
            "scopes": ["read"],
            "oauth_resource": "http://192.168.1.20:8080/",
            "startup_timeout_sec": 5,
            "tool_timeout_sec": 30,
            "enabled_tools": ["search"],
            "disabled_tools": ["delete"],
            "tool_approvals": {"search": "auto"},
            "oauth": {
                "client_id": "pre-client",
                "client_secret": "pre-secret",
                "callback_port": 7777,
                "authorization_server_issuer": "http://192.168.1.20:8080",
            },
        }
    )

    assert added["name"] == "docs"
    assert added["enabled"] is True
    assert added["oauth"] == {
        "client_id": "pre-client",
        "client_secret_set": True,
        "callback_port": 7777,
        "callback_url": None,
        "authorization_server_issuer": "http://192.168.1.20:8080",
    }
    stored = (tmp_path / local_mcp.CONFIG_FILE).read_text()
    assert "pre-secret" not in stored
    assert json.loads(stored)["servers"][0]["tool_approvals"] == {"search": "auto"}

    edited = manager.update_server("docs", {"enabled": False, "tool_approvals": {"search": "prompt"}})
    assert edited["enabled"] is False
    assert edited["status"] == local_mcp.STATUS_DISABLED
    assert manager.update_server("docs", {"enabled": True})["enabled"] is True

    manager.remove_server("docs")
    assert manager.list_servers(probe=False) == []
    assert security.items == {}


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Bad Name", "type": "stdio", "command": "x"},
        {"name": "a", "type": "stdio"},
        {"name": "a", "type": "http"},
        {"name": "a", "type": "http", "url": "ftp://x/mcp"},
        {"name": "a", "type": "http", "url": "https://user:pw@x/mcp"},
        {"name": "a", "type": "stdio", "command": "x", "url": "https://x/mcp"},
        {"name": "a", "type": "stdio", "command": "x", "env": ["not valid"]},
        {"name": "a", "type": "http", "url": "https://x/mcp", "oauth": {"callback_port": 0}},
        {"name": "a", "type": "http", "url": "https://x/mcp", "oauth": {"callback_url": "http://evil.test/cb"}},
        # The listener binds only 127.0.0.1, so an IPv6 loopback redirect would reach nothing.
        {"name": "a", "type": "http", "url": "https://x/mcp", "oauth": {"callback_url": "http://[::1]:5555/cb"}},
        {"name": "a", "type": "http", "url": "https://x/mcp", "oauth": {"client_secret": "s"}},
        {"name": "a", "type": "stdio", "command": "x", "tool_approvals": {"t": "sometimes"}},
    ],
)
def test_invalid_config_is_refused(tmp_path: Path, security: FakeSecurity, body: dict[str, Any]) -> None:
    """Each malformed entry gets a safe error and nothing is stored."""
    manager = _manager(tmp_path, security)

    with pytest.raises(McpOAuthError):
        manager.add_server(body)

    assert manager.list_servers(probe=False) == []


def test_a_duplicate_name_is_refused(tmp_path: Path, security: FakeSecurity) -> None:
    """Two servers cannot share a name."""
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "a", "type": "stdio", "command": "x"})

    with pytest.raises(McpOAuthError):
        manager.add_server({"name": "a", "type": "stdio", "command": "y"})


# stdio


def test_stdio_server_lists_and_calls_tools_with_a_minimal_environment(
    stdio_manager: local_mcp.LocalMcpManager,
) -> None:
    """The run broker starts the script once, speaks MCP over stdio, and passes only picked env names."""
    broker = stdio_manager.run_broker("fake", check_admission=lambda: None, authorize_tool=None)
    assert isinstance(broker, local_mcp.LocalStdioBroker)

    assert _rpc(broker, "initialize")["serverInfo"]["name"] == "app-scoped-tools"
    names = {tool["name"] for tool in _rpc(broker, "tools/list")["tools"]}
    assert names == {"echo", "secret_env", "pid"}
    echoed = _rpc(broker, "tools/call", {"name": "echo", "arguments": {"text": "hi"}})
    assert echoed["content"][0]["text"] == "echo:hi"
    assert _rpc(broker, "tools/call", {"name": "secret_env"})["content"][0]["text"] == "yes|-"
    first = _rpc(broker, "tools/call", {"name": "pid"})["content"][0]["text"]
    assert _rpc(broker, "tools/call", {"name": "pid"})["content"][0]["text"] == first

    broker.close()
    assert broker.closed


def _counted_starts(monkeypatch: pytest.MonkeyPatch, fail: bool = False) -> list[None]:
    """Count each stdio server start, and fail it when asked.

    Args:
        monkeypatch: The pytest monkeypatch.
        fail: Fail each start instead of running it.

    Returns:
        The list that gets one entry for each start.
    """
    starts: list[None] = []
    start = local_mcp._StdioSession.start

    def counted(session: local_mcp._StdioSession) -> None:
        """Count the start, then run or fail it.

        Args:
            session: The session to start.

        Raises:
            OSError: When ``fail`` is set.
        """
        starts.append(None)
        if fail:
            raise OSError("no server")
        start(session)

    monkeypatch.setattr(local_mcp._StdioSession, "start", counted)
    return starts


def _waits(broker: local_mcp.LocalStdioBroker, step: float) -> bool:
    """Tell whether the broker waits about one backoff step before it starts the server again.

    The range allows a slow machine one second between the back-off and this check.

    Args:
        broker: The broker.
        step: The expected step in seconds.

    Returns:
        Whether the time left is in ``(step - 1, step]``.
    """
    return step - 1.0 < broker._retry_at - time.monotonic() <= step


def test_a_dropped_stdio_server_starts_again_after_the_backoff(
    stdio_manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that dies starts again on a later call, after the first Claude Code backoff step of 2 s."""
    broker = stdio_manager.run_broker("fake", check_admission=lambda: None, authorize_tool=None)
    assert isinstance(broker, local_mcp.LocalStdioBroker)
    starts = _counted_starts(monkeypatch)
    try:
        first = _rpc(broker, "tools/call", {"name": "pid"})["content"][0]["text"]
        os.kill(int(first), signal.SIGKILL)
        # The call in flight sees "Connection closed"; a later call sees the closed transport.
        for _ in range(50):
            with pytest.raises(ValueError, match="could not complete"):
                broker._run_request("tools/call", {"name": "pid"})
            if broker._session is None:
                break
            time.sleep(0.1)
        assert _waits(broker, 2.0)
        with pytest.raises(ValueError, match="could not complete"):
            broker._run_request("tools/call", {"name": "pid"})
        assert len(starts) == 1

        broker._retry_at = 0.0
        assert _rpc(broker, "tools/call", {"name": "pid"})["content"][0]["text"] != first
        assert len(starts) == 2
    finally:
        broker.close()


def test_a_stdio_server_that_fails_to_start_waits_for_the_backoff(
    stdio_manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each failed start waits the next Claude Code step: 2, 5, 15, 30, then 60 s."""
    broker = stdio_manager.run_broker("fake", check_admission=lambda: None, authorize_tool=None)
    assert isinstance(broker, local_mcp.LocalStdioBroker)
    starts = _counted_starts(monkeypatch, fail=True)
    try:
        for step in (2.0, 5.0, 15.0, 30.0, 60.0, 60.0):
            with pytest.raises(ValueError, match="could not complete"):
                broker._run_request("tools/list", {})
            assert _waits(broker, step)
            with pytest.raises(ValueError, match="could not complete"):
                broker._run_request("tools/list", {})
            broker._retry_at = 0.0
        assert len(starts) == 6
    finally:
        broker.close()


def test_a_json_rpc_error_from_a_live_stdio_server_keeps_the_server(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A JSON-RPC error with code -32000 fails only that call, in the server's words without its secrets."""
    script = tmp_path / "error_server.py"
    script.write_text(ERROR_SERVER)
    manager = _manager(tmp_path, security, environ={"NOTES_KEY": "fake-value-of-the-key"})
    manager.add_server(
        {
            "name": "error",
            "type": "stdio",
            "command": sys.executable,
            "args": [str(script)],
            "env": ["NOTES_KEY"],
        }
    )
    broker = manager.run_broker("error", check_admission=lambda: None, authorize_tool=None)
    assert isinstance(broker, local_mcp.LocalStdioBroker)
    starts = _counted_starts(monkeypatch)
    try:
        first = broker._run_request("tools/call", {"name": "pid"})["content"][0]["text"]
        with pytest.raises(mcp_broker.McpServerError) as raised:
            broker._run_request("tools/call", {"name": "fail"})
        assert raised.value.words == "busy with [REDACTED]"
        assert broker._run_request("tools/call", {"name": "pid"})["content"][0]["text"] == first
        assert len(starts) == 1
    finally:
        broker.close()
        manager.close()


def test_stdio_probe_reports_connected_and_tools(stdio_manager: local_mcp.LocalMcpManager) -> None:
    """Reconnect starts the server, reads its tools, and stops it."""
    view = stdio_manager.connect("fake")

    assert view["status"] == local_mcp.STATUS_CONNECTED
    assert view["tools"] == ["echo", "pid", "secret_env"]


def test_a_broken_stdio_command_reports_failed(tmp_path: Path, security: FakeSecurity) -> None:
    """A command that is not an MCP server ends in the failed state."""
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "bad", "type": "stdio", "command": "/usr/bin/false", "startup_timeout_sec": 5})

    assert manager.connect("bad")["status"] == local_mcp.STATUS_FAILED


def test_enabled_and_disabled_tools_filter_the_roster(stdio_manager: local_mcp.LocalMcpManager) -> None:
    """``enabled_tools`` allows, then ``disabled_tools`` removes, as Codex filters."""
    stdio_manager.update_server("fake", {"enabled_tools": ["echo", "pid"], "disabled_tools": ["pid"]})
    broker = stdio_manager.run_broker("fake", check_admission=lambda: None, authorize_tool=None)
    try:
        assert [tool["name"] for tool in _rpc(broker, "tools/list")["tools"]] == ["echo"]
        assert stdio_manager.connect("fake")["tools"] == ["echo"]
    finally:
        broker.close()


def test_a_disabled_server_gets_no_run_broker(stdio_manager: local_mcp.LocalMcpManager) -> None:
    """Disabled servers stay out of runs."""
    stdio_manager.update_server("fake", {"enabled": False})

    assert stdio_manager.run_server_names() == []
    assert stdio_manager.list_servers(probe=False)[0]["status"] == local_mcp.STATUS_DISABLED


# HTTP headers


def test_http_headers_bearer_env_and_header_helper(tmp_path: Path, security: FakeSecurity) -> None:
    """Static headers, the header helper and the bearer env var all reach the server."""
    seen: list[httpx.Request] = []
    auth = FakeAuthServer()
    auth.valid_tokens.add("env-token")

    def handler(request: httpx.Request) -> httpx.Response:
        """Record and answer.

        Args:
            request: The request.

        Returns:
            The response.
        """
        seen.append(request)
        return auth.handler(request)

    manager = local_mcp.LocalMcpManager(
        tmp_path,
        secrets=keychain.SecretStore(tmp_path, runner=security),
        transport=httpx.MockTransport(handler),
        open_browser=lambda url: None,
        environ={"DOCS_TOKEN": "env-token"},
        site_url=SITE,
    )
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "headers": {"X-Team": "core"},
            "headers_helper": 'echo \'{"X-Helper": "from-helper"}\'',
            "bearer_token_env_var": "DOCS_TOKEN",
        }
    )

    view = manager.connect("docs")

    assert view["status"] == local_mcp.STATUS_CONNECTED
    assert view["tools"] == ["search"]
    request = seen[-1]
    assert request.headers["x-team"] == "core"
    assert request.headers["x-helper"] == "from-helper"
    assert request.headers["authorization"] == "Bearer env-token"
    assert "env-token" not in (tmp_path / local_mcp.CONFIG_FILE).read_text()


def test_a_secret_of_the_backend_reaches_no_server(
    tmp_path: Path, security: FakeSecurity, fake_script: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's own manager gives a helper, a stdio server, a bearer header and ``${VAR}`` no key of Skynet."""
    monkeypatch.setenv("SKYNET_FAKE_SECRET", "backend-secret")
    monkeypatch.setenv("PICKED", "backend-secret")
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    home = tmp_path / "home"
    home.mkdir()
    entry = {"type": "http", "url": MCP_URL, "headers": {"X-Team": "${SKYNET_FAKE_SECRET:-none}"}}
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"imported": entry}}))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    manager = local_mcp.LocalMcpManager(
        tmp_path / "state",
        secrets=keychain.SecretStore(tmp_path / "state", runner=security),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        open_browser=lambda url: None,
        site_url=SITE,
        cli_home=home,
    )
    dump = "import json, os; print(json.dumps(dict(os.environ)))"
    helper = local_mcp.ServerConfig(
        name="docs", type="http", url=MCP_URL, headers_helper=f"{shlex.quote(sys.executable)} -c {shlex.quote(dump)}"
    )
    bearer = local_mcp.ServerConfig(name="b", type="http", url=MCP_URL, bearer_token_env_var="SKYNET_FAKE_SECRET")
    stdio = local_mcp.ServerConfig(
        name="fake", type="stdio", command=sys.executable, args=[str(fake_script)], env=["PICKED"]
    )

    seen = manager._helper_headers(helper)
    assert "backend-secret" not in seen.values()
    assert (seen["LANG"], seen["SKYNET_MCP_SERVER_NAME"]) == ("en_US.UTF-8", "docs")
    with contextlib.suppress(McpOAuthError):
        assert "backend-secret" not in str(manager._headers(bearer))
    assert "backend-secret" not in str(local_mcp._stdio_parameters(stdio, manager.environ, None))
    manager.list_servers(probe=False)
    assert manager._imported_values(manager._get("imported")) == {"X-Team": "none"}


def test_the_browser_gets_no_secret_of_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sign-in page opens with the environment of the CLIs."""
    monkeypatch.setattr(local_mcp, "IS_WINDOWS", False)
    monkeypatch.setenv("SKYNET_FAKE_SECRET", "backend-secret")
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(local_mcp.subprocess, "run", lambda *args, env, **rest: seen.append(env))

    local_mcp._open_in_browser("https://auth.test/")

    assert "SKYNET_FAKE_SECRET" not in seen[0]


def test_a_missing_bearer_env_var_fails_without_oauth(tmp_path: Path, security: FakeSecurity) -> None:
    """A server with a bearer env var never starts an OAuth sign-in."""
    auth = FakeAuthServer()
    opened: list[str] = []
    manager = _manager(tmp_path, security, auth, browser=opened.append)
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL, "bearer_token_env_var": "MISSING"})

    assert manager.connect("docs")["status"] == local_mcp.STATUS_FAILED
    assert opened == []


# OAuth


def _sign_in(manager: local_mcp.LocalMcpManager, name: str = "docs") -> dict[str, Any]:
    """Start a sign-in and wait for the loopback callback to finish it.

    Args:
        manager: The manager.
        name: The server name.

    Returns:
        The server view after the sign-in.
    """
    started = manager.connect(name)
    assert started["status"] == local_mcp.STATUS_NEEDS_AUTH
    assert started["authorization_url"].startswith(f"{ISSUER}/authorize?")
    manager.wait_for_login(name, timeout=10)
    return manager.server_view(name)


def test_full_loopback_oauth_with_dcr_pkce_and_resource(
    tmp_path: Path, security: FakeSecurity, caplog: pytest.LogCaptureFixture
) -> None:
    """DCR, PKCE S256, ``resource`` and the per-server callback path, then a connected server."""
    caplog.set_level(logging.DEBUG)
    auth = FakeAuthServer(prm_scopes=["read"])
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    view = _sign_in(manager)

    assert view["status"] == local_mcp.STATUS_CONNECTED
    assert view["tools"] == ["search"]
    params = auth.authorizations[0]
    callback_id = local_mcp.callback_id(MCP_URL)
    redirect = urlsplit(params["redirect_uri"])
    assert redirect.scheme == "http"
    assert redirect.hostname == "127.0.0.1"
    assert redirect.port
    assert redirect.path == f"/callback/{callback_id}"
    assert params["code_challenge_method"] == "S256"
    assert params["resource"] == MCP_URL
    assert params["scope"] == "read"
    assert params["client_id"] == "dcr-client"
    assert auth.registrations[0]["redirect_uris"] == [params["redirect_uri"]]
    assert auth.registrations[0]["token_endpoint_auth_method"] == "none"
    exchange = auth.token_requests[0]
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["resource"] == MCP_URL
    assert len(exchange["code_verifier"]) >= 43
    record = json.loads(security.items[("Skynet MCP", keychain.secret_name(keychain.store_key("docs", MCP_URL)))])
    assert record["access_token"] == "at-1"
    assert record["client_id"] == "dcr-client"
    assert record["issuer"] == ISSUER
    assert record["url"] == MCP_URL
    assert "at-1" not in (tmp_path / local_mcp.CONFIG_FILE).read_text()
    assert "at-1" not in caplog.text
    assert "rt-1" not in caplog.text
    with pytest.raises(httpx.ConnectError):
        httpx.get(params["redirect_uri"], params={"code": "late", "state": params["state"]}, timeout=1)


def test_the_listener_binds_loopback_and_skips_a_wrong_state(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A callback with the wrong state gets 400 and the listener waits for the right one."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser(first_state="forged"))
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    bound: list[tuple[str, int]] = []
    original = local_mcp._CallbackServer.server_bind

    def record_bind(server: Any) -> None:
        """Record the listener address.

        Args:
            server: The callback server.
        """
        original(server)
        bound.append(server.server_address[:2])

    monkeypatch.setattr(local_mcp._CallbackServer, "server_bind", record_bind)

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED
    assert bound[0][0] == "127.0.0.1"


@pytest.mark.parametrize("site", [SITE, "http://localhost:3000"])
def test_registration_comes_before_a_client_document(tmp_path: Path, security: FakeSecurity, site: str) -> None:
    """Register dynamically where the server can, also when it would refuse the client document.

    Args:
        tmp_path: The state folder.
        security: The fake Keychain.
        site: The site that hosts the document.
    """
    auth = FakeAuthServer(cimd=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.site_url = site
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED

    assert auth.authorizations[0]["client_id"] == "dcr-client"
    assert len(auth.registrations) == 1


@pytest.mark.parametrize("iss_supported", [False, True])
def test_a_server_without_registration_gets_the_document_of_that_server(
    tmp_path: Path, security: FakeSecurity, iss_supported: bool
) -> None:
    """Send the document that lists only this server's callback, never the shared one.

    Args:
        tmp_path: The state folder.
        security: The fake Keychain.
        iss_supported: Whether the server sends the RFC 9207 ``iss``.
    """
    auth = FakeAuthServer(cimd=True, dcr=False, iss_supported=iss_supported)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED

    callback = local_mcp.callback_id(MCP_URL)
    params = auth.authorizations[0]
    assert params["client_id"] == f"{SITE}/oauth/{callback}/client.json"
    assert urlsplit(params["redirect_uri"]).path == f"/callback/{callback}"


def test_a_preregistered_client_comes_first_and_uses_its_secret(tmp_path: Path, security: FakeSecurity) -> None:
    """A configured client skips CIMD and DCR, and authenticates at the token endpoint."""
    auth = FakeAuthServer(cimd=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "client_secret": "pre-secret"},
        }
    )

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED

    assert auth.authorizations[0]["client_id"] == "pre-client"
    assert auth.registrations == []
    expected = base64.b64encode(b"pre-client:pre-secret").decode()
    assert auth.token_auth[0] == f"Basic {expected}"


def test_a_preregistered_callback_port_and_url_are_used(tmp_path: Path, security: FakeSecurity) -> None:
    """A configured callback port binds that port, with the configured callback path."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "callback_url": f"http://127.0.0.1:{port}/oauth/done"},
        }
    )

    _sign_in(manager)

    assert (
        auth.authorizations[0]["redirect_uri"] == f"http://127.0.0.1:{port}/oauth/done/{local_mcp.callback_id(MCP_URL)}"
    )


def test_a_wrong_iss_fails_the_sign_in(tmp_path: Path, security: FakeSecurity) -> None:
    """RFC 9207: a callback ``iss`` that is not the issuer stops the sign-in."""
    auth = FakeAuthServer(iss_supported=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser(iss="http://evil.test"))
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    view = _sign_in(manager)

    assert view["status"] == local_mcp.STATUS_FAILED
    assert view["error"] == "mcp_connection.issuer_mismatch"
    assert auth.token_requests == []


def test_a_provider_error_retries_once_without_discovered_scopes(tmp_path: Path, security: FakeSecurity) -> None:
    """Discovered scopes that the provider refuses get one retry with no scope, as Codex does."""
    auth = FakeAuthServer(prm_scopes=["read", "admin"], refuse_scopes=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED

    assert [params.get("scope") for params in auth.authorizations] == ["read admin", None]


def test_configured_scopes_do_not_retry(tmp_path: Path, security: FakeSecurity) -> None:
    """Scopes the user configured are never dropped."""
    auth = FakeAuthServer(refuse_scopes=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL, "scopes": ["read"]})

    view = _sign_in(manager)

    assert view["status"] == local_mcp.STATUS_FAILED
    assert view["error"] == "mcp_connection.request_refused"
    assert len(auth.authorizations) == 1


def test_refresh_runs_before_expiry(tmp_path: Path, security: FakeSecurity) -> None:
    """A token that ends within 60 seconds is refreshed, with ``resource``, before use."""
    auth = FakeAuthServer(expires_in=30)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)

    assert manager.access_token("docs") == "at-2"

    refresh = auth.token_requests[-1]
    assert refresh["grant_type"] == "refresh_token"
    assert refresh["resource"] == MCP_URL


def test_a_refused_refresh_needs_a_new_sign_in(tmp_path: Path, security: FakeSecurity) -> None:
    """``invalid_grant`` on refresh drops the token and asks for a sign-in."""
    auth = FakeAuthServer(expires_in=30)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)
    account = keychain.secret_name(keychain.store_key("docs", MCP_URL))
    record = json.loads(security.items[("Skynet MCP", account)])
    security.items[("Skynet MCP", account)] = json.dumps({**record, "refresh_token": "revoked"})

    with pytest.raises(McpOAuthError) as error:
        manager.access_token("docs")

    assert error.value.code == "mcp_connection.reauth_required"
    assert ("Skynet MCP", account) not in security.items


@pytest.mark.parametrize(
    "change",
    [
        {"oauth": {"client_id": "other-client"}},
        {"oauth": {"authorization_server_issuer": "http://other.test"}},
    ],
)
def test_a_changed_client_or_issuer_drops_the_stored_token(
    tmp_path: Path, security: FakeSecurity, change: dict[str, Any]
) -> None:
    """A stored token bound to another client or issuer is deleted, not sent."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)
    manager.update_server("docs", change)

    with pytest.raises(McpOAuthError):
        manager.access_token("docs")

    assert security.items == {}


def test_a_changed_url_does_not_reuse_the_token(tmp_path: Path, security: FakeSecurity) -> None:
    """The store key holds a URL hash, so a new URL starts with no token."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)

    manager.update_server("docs", {"url": "http://mcp.test/other"})

    assert manager.access_token("docs") is None


def test_logout_deletes_the_token(tmp_path: Path, security: FakeSecurity) -> None:
    """Sign out removes the stored token and the server needs a sign-in again."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)

    view = manager.logout("docs")

    assert view["status"] == local_mcp.STATUS_NEEDS_AUTH
    assert security.items == {}


def test_callback_id_matches_codex() -> None:
    """The callback id is 12 base64url characters from the first 9 bytes of a SHA-256 of the URL."""
    digest = hashlib.sha256(b"http://mcp.test/mcp").digest()[:9]

    assert local_mcp.callback_id("http://mcp.test/mcp#frag") == base64.urlsafe_b64encode(digest).decode()


# Runs


@pytest.fixture
def local_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdio_manager: local_mcp.LocalMcpManager
) -> Iterator[ModelGateway]:
    """Return a Mac gateway with no hosted connections and one local stdio server.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.
        stdio_manager: The manager with the ``fake`` server.

    Yields:
        The gateway.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    ledger = BudgetService(engine=engine)
    budget = ledger.create("alice", 20, idempotency_key="fixture")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(gateway_module.hosted_link, "mcp_connections", lambda engine, username: [])
    monkeypatch.setattr(local_mcp, "get_manager", lambda: stdio_manager)
    gateway = ModelGateway(BudgetRuntime(ledger, username="alice", budget_id=budget.id, generation=0, phase="setup"))
    yield gateway
    gateway.close()
    engine.dispose()


def _gateway_rpc(gateway: ModelGateway, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    """Send one JSON-RPC request through the gateway's guest path.

    Args:
        gateway: The gateway.
        token: The connector's scoped token.
        method: The MCP method.
        params: The params.

    Returns:
        The decoded answer.
    """
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return json.loads(gateway.dispatch_guest(token, "/v1/_mcp", body, {}).body)


def test_a_local_run_lists_and_calls_the_local_server_tools(
    local_gateway: ModelGateway, stdio_manager: local_mcp.LocalMcpManager
) -> None:
    """An enabled local server joins the run's connectors, with its tool approvals, and stops at the run end."""
    stdio_manager.update_server("fake", {"tool_approvals": {"echo": "auto"}})

    assert local_gateway.account_connector_names() == ["fake"]
    routes = local_gateway.protect_payload({CONNECTORS_KEY: ["fake"]}, managed_key="upstream-secret")[
        CONNECTOR_ROUTES_KEY
    ]
    token = routes["fake"]["token"]
    names = {tool["name"] for tool in _gateway_rpc(local_gateway, token, "tools/list")["result"]["tools"]}
    echoed = _gateway_rpc(local_gateway, token, "tools/call", {"name": "echo", "arguments": {"text": "hi"}})
    blocked = _gateway_rpc(local_gateway, token, "tools/call", {"name": "pid", "arguments": {}})
    broker = local_gateway._connectors[token]
    local_gateway.close()

    assert names == {"echo", "secret_env", "pid"}
    assert echoed["result"]["content"][0]["text"] == "echo:hi"
    assert "needs an approval" in json.dumps(blocked)
    assert isinstance(broker, local_mcp.LocalStdioBroker)
    assert broker.closed


def test_a_disabled_local_server_is_not_in_a_run(
    local_gateway: ModelGateway, stdio_manager: local_mcp.LocalMcpManager
) -> None:
    """A disabled local server gets no name and no route."""
    stdio_manager.update_server("fake", {"enabled": False})

    assert local_gateway.account_connector_names() == []
    with pytest.raises(McpOAuthError):
        local_gateway.protect_payload({CONNECTORS_KEY: ["fake"]}, managed_key="upstream-secret")


def test_a_broken_local_server_does_not_stop_the_run(
    local_gateway: ModelGateway,
    stdio_manager: local_mcp.LocalMcpManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local server whose broker cannot open gets a run notice and no route; the others still run."""
    stdio_manager.add_server({"name": "broken", "type": "stdio", "command": "x"})
    original = stdio_manager.run_broker

    def run_broker(name: str, **kwargs: Any) -> Any:
        """Fail for the broken server only.

        Args:
            name: The server name.
            **kwargs: The broker options.

        Returns:
            The broker.
        """
        if name == "broken":
            raise RuntimeError("cannot start")
        return original(name, **kwargs)

    monkeypatch.setattr(stdio_manager, "run_broker", run_broker)
    notices: list[tuple[str, dict[str, Any]]] = []
    local_gateway.run_log = lambda event, message, fields: notices.append((event, fields))

    routes = local_gateway.protect_payload({CONNECTORS_KEY: ["fake", "broken"]}, managed_key="upstream-secret")[
        CONNECTOR_ROUTES_KEY
    ]

    assert list(routes) == ["fake"]
    assert notices == [
        ("connector.local_server_failed", {"connector": "broken", "reason": "mcp_connection.tools_unavailable"})
    ]


# Review fixes


def test_a_run_broker_never_gets_the_token_of_a_new_url(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broker opened for one URL refuses the token of the URL the user sets later."""
    # The fake host has no DNS name; the broker only needs some pinned address.
    monkeypatch.setattr(mcp_broker, "_pinned_address", lambda url, allow_private: None)
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    _sign_in(manager)
    broker = manager.run_broker("docs", check_admission=lambda: None, authorize_tool=None)
    other = "http://mcp.test/other"
    manager.update_server("docs", {"url": other})
    record = {"url": other, "access_token": "at-other", "client_id": "dcr-client", "issuer": ISSUER}
    security.items[("Skynet MCP", keychain.secret_name(keychain.store_key("docs", other)))] = json.dumps(record)
    assert manager.access_token("docs") == "at-other"

    assert broker.token_source is not None
    with pytest.raises(McpOAuthError) as error:
        broker.token_source()

    assert error.value.code == "mcp_connection.reauth_required"


def test_a_new_url_drops_the_client_secret(tmp_path: Path, security: FakeSecurity) -> None:
    """The client secret belongs to one URL, so another token endpoint never gets it."""
    manager = _manager(tmp_path, security)
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "client_secret": "pre-secret"},
        }
    )

    view = manager.update_server("docs", {"url": "http://mcp.test/other"})

    assert view["oauth"]["client_secret_set"] is False
    assert security.items == {}
    renewed = manager.update_server("docs", {"oauth": {"client_id": "pre-client", "client_secret": "new-secret"}})
    assert renewed["oauth"]["client_secret_set"] is True
    manager.remove_server("docs")
    assert security.items == {}


def test_a_failed_save_of_a_new_client_secret_keeps_the_old_one(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list keeps the old client when the store does not take the new secret, so the old secret stays too."""
    manager = _manager(tmp_path, security)
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "client_secret": "pre-secret"},
        }
    )
    before = dict(security.items)

    def refuse(*_args: Any, **_kwargs: Any) -> bool:
        """Fail as a store that cannot encrypt the secret.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            OSError: Always.
        """
        raise OSError

    monkeypatch.setattr(manager.secrets, "save", refuse)
    with pytest.raises(OSError):
        manager.update_server("docs", {"oauth": {"client_id": "new-client", "client_secret": "new-secret"}})

    assert before
    assert security.items == before
    view = manager.list_servers(probe=False)[0]
    assert (view["oauth"]["client_id"], view["oauth"]["client_secret_set"]) == ("pre-client", True)


@pytest.mark.parametrize(
    "oauth",
    [
        {"client_id": "other-client"},
        {"client_id": "pre-client", "authorization_server_issuer": "http://other-auth.test"},
    ],
)
def test_a_new_client_or_issuer_drops_the_client_secret(
    tmp_path: Path, security: FakeSecurity, oauth: dict[str, str]
) -> None:
    """The client secret belongs to one client at one issuer, so no other token endpoint gets it."""
    manager = _manager(tmp_path, security)
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "client_secret": "pre-secret"},
        }
    )

    view = manager.update_server("docs", {"oauth": oauth})

    assert view["oauth"]["client_secret_set"] is False
    assert security.items == {}
    kept = manager.update_server("docs", {"oauth": {**oauth, "client_secret": "new-secret"}})
    assert kept["oauth"]["client_secret_set"] is True
    assert manager.update_server("docs", {"enabled": False})["oauth"]["client_secret_set"] is True


def test_a_new_client_id_signs_in_without_the_old_secret(tmp_path: Path, security: FakeSecurity) -> None:
    """After a client change, the token request carries no secret of the old client."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server(
        {
            "name": "docs",
            "type": "http",
            "url": MCP_URL,
            "oauth": {"client_id": "pre-client", "client_secret": "pre-secret"},
        }
    )
    manager.update_server("docs", {"oauth": {"client_id": "other-client"}})

    _sign_in(manager)

    assert auth.authorizations[0]["client_id"] == "other-client"
    assert auth.token_auth == [None]
    assert "client_secret" not in auth.token_requests[0]
    assert auth.token_requests[0]["client_id"] == "other-client"


@pytest.mark.parametrize(
    "prm",
    [
        {"resource": "http://evil.test/mcp", "authorization_servers": [ISSUER]},
        {"resource": MCP_URL, "authorization_servers": []},
        {"resource": MCP_URL, "authorization_servers": ISSUER},
        {"resource": MCP_URL},
    ],
)
def test_bad_protected_resource_metadata_fails_discovery(
    tmp_path: Path, security: FakeSecurity, prm: dict[str, Any]
) -> None:
    """RFC 9728: metadata for another resource, or with no authorization server, stops the sign-in."""
    auth = FakeAuthServer(prm=prm)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    with pytest.raises(McpOAuthError) as error:
        manager.connect("docs")

    assert error.value.code == "mcp_connection.discovery_failed"
    assert auth.authorizations == []


def test_a_sign_in_that_ends_after_logout_saves_no_token(tmp_path: Path, security: FakeSecurity) -> None:
    """A logout during the code exchange wins: the late tokens are not stored."""
    logouts: list[threading.Thread] = []
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=auth.browser())

    def log_out() -> None:
        """Sign out from another thread while the exchange runs."""
        thread = threading.Thread(target=manager.logout, args=("docs",))
        logouts.append(thread)
        thread.start()
        thread.join(1)

    auth.on_token = log_out
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    manager.connect("docs")
    manager.wait_for_login("docs", timeout=10)
    logouts[0].join(10)

    assert security.items == {}
    assert manager.server_view("docs")["status"] == local_mcp.STATUS_NEEDS_AUTH


def test_two_connects_leave_no_listener_behind(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two connects at the same time keep one listener; the other one is stopped."""
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth)
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    servers: list[Any] = []
    bind = local_mcp._CallbackServer.server_bind

    def record_bind(server: Any) -> None:
        """Record each listener.

        Args:
            server: The callback server.
        """
        bind(server)
        servers.append(server)

    monkeypatch.setattr(local_mcp._CallbackServer, "server_bind", record_bind)
    barrier = threading.Barrier(2)
    probe = manager._probe

    def slow_probe(config: Any, token: str | None = None) -> Any:
        """Let both connects reach the probe before either one binds.

        Args:
            config: The server.
            token: A fresh token.

        Returns:
            The state.
        """
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait(timeout=0.5)
        return probe(config, token)

    monkeypatch.setattr(manager, "_probe", slow_probe)
    threads = [threading.Thread(target=manager.connect, args=("docs",)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    manager.close()

    assert len(servers) == 2
    assert all(server.done.wait(2) for server in servers)


def test_a_stdio_call_that_times_out_is_cancelled(fake_script: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool call past its time limit is cancelled, not left running on the server's loop."""
    config = local_mcp.ServerConfig.model_validate(
        {"name": "fake", "type": "stdio", "command": sys.executable, "args": [str(fake_script)]}
    )
    session = local_mcp._StdioSession(local_mcp._stdio_parameters(config, {}), 20)
    session.start()
    pending: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def never(work: Any, loop: Any) -> concurrent.futures.Future[Any]:
        """Return a call that never ends.

        Args:
            work: The coroutine; closed unused.
            loop: The loop.

        Returns:
            The pending future.
        """
        work.close()
        return pending

    try:
        monkeypatch.setattr(local_mcp.asyncio, "run_coroutine_threadsafe", never)
        with pytest.raises(TimeoutError):
            session.request("tools/call", {"name": "echo", "arguments": {"text": "x"}}, 0.1)
        monkeypatch.undo()
        assert pending.cancelled()
    finally:
        monkeypatch.undo()
        session.close()


def test_a_configured_callback_url_skips_cimd(tmp_path: Path, security: FakeSecurity) -> None:
    """The CIMD document names the default redirect, so a custom callback URL registers with DCR."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    auth = FakeAuthServer(cimd=True)
    manager = _manager(tmp_path, security, auth, browser=auth.browser())
    manager.add_server(
        {"name": "docs", "type": "http", "url": MCP_URL, "oauth": {"callback_url": f"http://127.0.0.1:{port}/done"}}
    )

    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED

    assert auth.authorizations[0]["client_id"] == "dcr-client"
    assert auth.registrations[0]["redirect_uris"] == [auth.authorizations[0]["redirect_uri"]]


def _slow_probes(manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Make every probe take some time and then report a connected server.

    Args:
        manager: The manager.
        monkeypatch: Pytest fixture.
        seconds: How long each probe takes.
    """

    def probe(config: Any, token: str | None = None) -> Any:
        """Wait, then answer.

        Args:
            config: The server.
            token: A fresh token.

        Returns:
            The state.
        """
        time.sleep(seconds)
        return local_mcp._State(local_mcp.STATUS_CONNECTED, None, [])

    monkeypatch.setattr(manager, "_probe", probe)


def test_list_probes_the_servers_in_parallel(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three slow servers take about as long as one."""
    manager = _manager(tmp_path, security)
    for name in ("a", "b", "c"):
        manager.add_server({"name": name, "type": "stdio", "command": "x"})
    _slow_probes(manager, monkeypatch, 0.5)

    started = time.monotonic()
    views = manager.list_servers()

    assert time.monotonic() - started < 1.2
    assert [view["status"] for view in views] == [local_mcp.STATUS_CONNECTED] * 3


def test_list_stops_waiting_for_slow_probes(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list answers within its time limit; a slow probe records its state later."""
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "a", "type": "stdio", "command": "x"})
    monkeypatch.setattr(local_mcp, "_LIST_PROBE_SECONDS", 0.2)
    _slow_probes(manager, monkeypatch, 1.0)

    started = time.monotonic()
    views = manager.list_servers()

    assert time.monotonic() - started < 0.8
    assert views[0]["status"] is None
    time.sleep(1.2)
    assert manager.server_view("a")["status"] == local_mcp.STATUS_CONNECTED


@pytest.mark.parametrize("change", ["update", "remove"])
def test_a_probe_from_before_an_edit_records_no_state(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A list probe that an edit or a removal overtakes leaves no stale state."""
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "a", "type": "stdio", "command": "x"})
    monkeypatch.setattr(local_mcp, "_LIST_PROBE_SECONDS", 0.1)
    release = threading.Event()

    def probe(config: local_mcp.ServerConfig) -> local_mcp._State:
        """Wait for the test, then report the old command as connected.

        Args:
            config: The server.

        Returns:
            The state.
        """
        release.wait(5)
        return local_mcp._State(local_mcp.STATUS_CONNECTED, None, [])

    monkeypatch.setattr(manager, "_probe", probe)
    manager.list_servers()
    if change == "update":
        manager.update_server("a", {"command": "y"})
    else:
        manager.remove_server("a")

    release.set()
    deadline = time.monotonic() + 5
    while manager._probing and time.monotonic() < deadline:
        time.sleep(0.01)

    assert not manager._probing
    assert "a" not in manager._states


def test_an_edit_between_the_list_read_and_the_probe_records_no_state(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe of the config that the list read never saves a state for the edited server."""
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "a", "type": "stdio", "command": "x"})
    _slow_probes(manager, monkeypatch, 0)
    read = manager.store.read
    edited: list[bool] = []

    def read_then_edit() -> list[local_mcp.ServerConfig]:
        """Read the servers, then edit one before the list starts its probes.

        Returns:
            The servers from before the edit.
        """
        servers = read()
        if not edited:
            edited.append(True)
            manager.update_server("a", {"command": "y"})
        return servers

    monkeypatch.setattr(manager.store, "read", read_then_edit)

    manager.list_servers()
    deadline = time.monotonic() + 5
    while manager._probing and time.monotonic() < deadline:
        time.sleep(0.01)

    assert edited
    assert "a" not in manager._states


# Logos


def _subjects(monkeypatch: pytest.MonkeyPatch) -> list[server_icons.IconSubject]:
    """Replace the logo search with a record of what it gets.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        The subjects, in order.
    """
    seen: list[server_icons.IconSubject] = []

    def find(state_dir: Path, subject: server_icons.IconSubject, environ: Any = None) -> str:
        """Record one search.

        Args:
            state_dir: The state folder.
            subject: The server.
            environ: The app's environment.

        Returns:
            A logo.
        """
        seen.append(subject)
        return "data:image/png;base64,AAAA"

    monkeypatch.setattr(local_mcp, "find_icon", find)
    return seen


def test_a_stdio_logo_uses_the_server_info_of_the_last_probe(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The icons and the website of ``serverInfo`` count after a connect; the logo itself starts nothing."""
    script = tmp_path / "server.py"
    script.write_text(
        FAKE_SERVER.replace(
            'FastMCP("fake")',
            'FastMCP("fake", website_url="https://acme.com", icons=[Icon(src="https://acme.com/a.png")])',
        ).replace("import os\n", "import os\nfrom mcp.types import Icon\n", 1)
    )
    seen = _subjects(monkeypatch)
    manager = _manager(tmp_path, security, environ={"PICKED": "private-value"})
    manager.add_server(
        {"name": "fake", "type": "stdio", "command": sys.executable, "args": [str(script)], "env": ["PICKED"]}
    )
    try:
        starts = _counted_starts(monkeypatch)
        assert manager.server_icon("fake") == "data:image/png;base64,AAAA"
        assert starts == []
        manager.connect("fake")
        manager.server_icon("fake")
    finally:
        manager.close()

    assert (seen[0].declared, seen[0].website) == ((), None)
    assert (seen[1].declared, seen[1].website) == (("https://acme.com/a.png",), "https://acme.com")
    assert (seen[1].command, seen[1].args) == (sys.executable, (str(script),))
    assert "private-value" not in repr(seen)


def test_an_http_logo_uses_the_server_info_and_an_edit_drops_it(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The info of an old address never names the logo of a new one."""
    seen = _subjects(monkeypatch)
    manager = _manager(tmp_path, security)
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    info = Implementation(name="docs", version="1", websiteUrl="https://acme.com")

    async def tools(*_args: Any, **_kwargs: Any) -> tuple[list[str], Implementation]:
        """Answer the probe.

        Returns:
            The tools and the info.
        """
        return ["search"], info

    monkeypatch.setattr(manager, "_http_tools", tools)
    assert manager.connect("docs")["tools"] == ["search"]
    manager.server_icon("docs")
    manager.update_server("docs", {"url": "http://other.test/mcp"})
    manager.server_icon("docs")

    assert (seen[0].url, seen[0].website) == (MCP_URL, "https://acme.com")
    assert (seen[1].url, seen[1].website) == ("http://other.test/mcp", None)


def test_the_logo_of_an_unknown_server_is_a_404(tmp_path: Path, security: FakeSecurity) -> None:
    """A name that the list does not have is refused."""
    with pytest.raises(McpOAuthError) as raised:
        _manager(tmp_path, security).server_icon("none")

    assert raised.value.status == 404


def test_an_account_server_gives_only_its_host(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host is all that the search knows."""
    seen = _subjects(monkeypatch)
    _manager(tmp_path, security).host_icon("mcp.acme.com")

    assert seen == [server_icons.IconSubject(url="https://mcp.acme.com")]


def test_the_logo_search_gets_the_environment_of_the_app(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``HOME`` and ``PATH`` come from the manager, not from the process."""
    seen: list[Any] = []
    monkeypatch.setattr(local_mcp, "find_icon", lambda _folder, _subject, environ=None: seen.append(environ))
    environ = {"HOME": str(tmp_path / "home"), "PATH": "/picked"}
    manager = _manager(tmp_path, security, environ=environ)
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})

    manager.server_icon("docs")
    manager.host_icon("mcp.acme.com")

    assert seen == [environ, environ]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Simulate Windows, and record the addresses that it opens.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        The addresses that reached ``os.startfile``.
    """

    def no_process(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the Mac command."""
        raise AssertionError("the browser needs no process on Windows")

    addresses: list[str] = []
    monkeypatch.setattr(local_mcp, "IS_WINDOWS", True)
    # A Mac does not know the Windows option.
    monkeypatch.setattr(local_mcp, "_SO_EXCLUSIVEADDRUSE", socket.SO_KEEPALIVE)
    monkeypatch.setattr(os, "startfile", addresses.append, raising=False)
    monkeypatch.setattr(subprocess, "run", no_process)
    return addresses


@pytest.mark.parametrize("url", ["https://login.test/authorize?a=1&b=%20", "HTTP://127.0.0.1:8080/x"])
def test_windows_opens_a_sign_in_page_with_the_default_browser(opened: list[str], url: str) -> None:
    """A web address goes to the browser as it is."""
    local_mcp._open_in_browser(url)
    assert opened == [url]


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/System32/calc.exe",
        "skynet://open",
        r"C:\Windows\System32\calc.exe",
        r"\\host\share\run.exe",
        "",
        'https://login.test/" --load-extension=x',
        "https://login.test/a b",
        "https://login.test/\nfile:///C:/x",
    ],
)
def test_windows_opens_only_web_addresses(opened: list[str], url: str) -> None:
    """Windows would start a program for another address, so none reaches ``os.startfile``."""
    with pytest.raises(McpOAuthError):
        local_mcp._open_in_browser(url)
    assert opened == []


def test_a_windows_sign_in_waits_when_no_browser_opens(
    tmp_path: Path,
    security: FakeSecurity,
    opened: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The user can open the shown address by hand, as on a Mac, and the log does not hold the address."""
    tried = threading.Event()

    def no_browser(url: str) -> None:
        """Fail like Windows when no app opens web addresses.

        Args:
            url: The address.

        Raises:
            OSError: Always.
        """
        tried.set()
        raise OSError(1155, "No application is associated", url)

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(os, "startfile", no_browser, raising=False)
    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=local_mcp._open_in_browser)
    manager.add_server({"name": "docs", "type": "http", "url": MCP_URL})
    url = manager.connect("docs")["authorization_url"]
    assert tried.wait(5)
    manager.wait_for_login("docs", timeout=0.3)
    view = manager.server_view("docs")
    assert (view["status"], view["authorization_url"]) == (local_mcp.STATUS_NEEDS_AUTH, url)
    assert "did not open" in caplog.text
    assert url not in caplog.text

    auth.browser()(url)
    manager.wait_for_login("docs", timeout=10)
    assert manager.server_view("docs")["status"] == local_mcp.STATUS_CONNECTED


@pytest.mark.parametrize("error", [McpOAuthError("mcp_connection.invalid_request", 400), OSError("no browser")])
def test_a_sign_in_that_cannot_start_the_browser_frees_its_port(
    tmp_path: Path, security: FakeSecurity, error: Exception
) -> None:
    """The listener closes with the failed sign-in, so the next one can use the same fixed port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def refuse(_url: str) -> None:
        """Fail in place of the browser.

        Args:
            _url: Unused.

        Raises:
            Exception: Always.
        """
        raise error

    auth = FakeAuthServer()
    manager = _manager(tmp_path, security, auth, browser=refuse)
    manager.add_server(
        {"name": "docs", "type": "http", "url": MCP_URL, "oauth": {"client_id": "pre", "callback_port": port}}
    )
    assert _sign_in(manager)["status"] == local_mcp.STATUS_FAILED
    assert manager._listeners == {}
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0

    manager.open_browser = auth.browser()
    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED


class _FakeHelper:
    """Stand in for the ``cmd.exe`` process of a header helper."""

    returncode = 0

    def __init__(self, line: str, **options: Any) -> None:
        """Record the start.

        Args:
            line: The command line.
            **options: The options of ``Popen``.
        """
        self.line = line
        self.options = options
        self.slow = False
        self.ended: list[str] = []

    def communicate(self, timeout: float) -> tuple[str, None]:
        """Return the headers, or run out of time.

        Args:
            timeout: The time limit.

        Returns:
            The output.
        """
        if self.slow:
            raise subprocess.TimeoutExpired(self.line, timeout)
        return '{"X-Helper": "yes"}', None

    def wait(self) -> int:
        """Record the wait for the end.

        Returns:
            The exit code.
        """
        self.ended.append("wait")
        return 1


@pytest.mark.parametrize("slow", [False, True])
def test_windows_runs_the_header_helper_with_cmd(monkeypatch: pytest.MonkeyPatch, slow: bool) -> None:
    """The user's command keeps its quotes, and a slow helper ends with all that it started."""
    started: list[_FakeHelper] = []

    def popen(line: str, **options: Any) -> _FakeHelper:
        """Start the fake.

        Args:
            line: The command line.
            **options: The options of ``Popen``.

        Returns:
            The fake process.
        """
        process = _FakeHelper(line, **options)
        process.slow = slow
        started.append(process)
        return process

    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(local_mcp, "kill_tree", lambda process: process.ended.append("kill"))
    monkeypatch.setattr(local_mcp, "new_group_kwargs", lambda: {"creationflags": 7})
    command = r'"C:\My Tools\token.exe" --for "a & b"'
    if slow:
        with pytest.raises(subprocess.TimeoutExpired):
            local_mcp._run_windows_helper(command, {"A": "1"})
    else:
        done = local_mcp._run_windows_helper(command, {"A": "1"})
        assert (done.returncode, done.stdout) == (0, '{"X-Helper": "yes"}')
    [process] = started
    assert process.line == rf'"D:\Win\System32\cmd.exe" /d /s /c "{command}"'
    assert process.options["env"] == {"A": "1"}
    assert process.options["creationflags"] == 7
    assert (process.options["stdin"], process.options["stderr"]) == (subprocess.DEVNULL, subprocess.DEVNULL)
    assert process.ended == (["kill", "wait"] if slow else [])


def test_windows_uses_the_header_helper_of_a_server(
    tmp_path: Path, security: FakeSecurity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The headers of the ``cmd.exe`` helper reach the server's requests, and ``/bin/sh`` never runs."""
    ran: list[str] = []

    def helper(command: str, _env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        """Answer in place of ``cmd.exe``.

        Args:
            command: The user's command.
            _env: Unused.

        Returns:
            The headers.
        """
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, '{"X-Helper": "yes"}')

    monkeypatch.setattr(local_mcp, "IS_WINDOWS", True)
    monkeypatch.setattr(local_mcp, "_run_windows_helper", helper)
    manager = _manager(tmp_path, security)
    config = local_mcp.ServerConfig(name="docs", type="http", url=MCP_URL, headers_helper="token.exe")
    assert manager._helper_headers(config) == {"X-Helper": "yes"}
    assert ran == ["token.exe"]


@pytest.mark.parametrize("windows", [False, True])
def test_the_listener_takes_its_port_alone_on_windows(monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    """On Windows, SO_REUSEADDR lets another program use the same port; Mac and Linux keep it for a quick retry."""
    options: list[tuple[int, int, int, int]] = []

    def record(server: socket.socket, level: int, option: int, value: int) -> None:
        """Record an option in place of the system call, because a Mac does not know the Windows option.

        Args:
            server: The listener's socket.
            level: The protocol level.
            option: The option.
            value: Its value.
        """
        options.append((level, option, value, server.getsockname()[1]))

    monkeypatch.setattr(local_mcp, "IS_WINDOWS", windows)
    monkeypatch.setattr(socket.socket, "setsockopt", record, raising=False)
    local_mcp._CallbackServer(0, "/callback", "state").server_close()
    # ``~4`` is the Windows SO_EXCLUSIVEADDRUSE. Port 0 shows that the bind comes later.
    option = ~4 if windows else socket.SO_REUSEADDR
    assert options == [(socket.SOL_SOCKET, option, 1, 0)]


_real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")


@pytest.mark.windows
@_real_windows
def test_real_cmd_runs_a_quoted_helper(tmp_path: Path) -> None:
    """A program path and an argument with spaces and ``&`` arrive as the user wrote them."""
    script = tmp_path / "my helper.py"
    script.write_text("import json, sys\nprint(json.dumps({'X-Arg': sys.argv[1]}))\n", encoding="utf-8")
    done = local_mcp._run_windows_helper(f'"{sys.executable}" "{script}" "a & b"', dict(os.environ))
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"X-Arg": "a & b"}


@pytest.mark.windows
@_real_windows
def test_real_slow_helper_ends_with_its_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """At the time limit the program behind ``cmd.exe`` ends too, and the call does not wait for it."""
    monkeypatch.setattr(local_mcp, "_HELPER_TIMEOUT_SECONDS", 4.0)
    beats, script = tmp_path / "beats", tmp_path / "slow.py"
    script.write_text(
        "import sys, time\n"
        "for _ in range(600):\n"
        "    with open(sys.argv[1], 'a') as file:\n"
        "        file.write('x')\n"
        "    time.sleep(0.1)\n",
        encoding="utf-8",
    )
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        local_mcp._run_windows_helper(f'"{sys.executable}" "{script}" "{beats}"', dict(os.environ))
    assert time.monotonic() - start < 30
    size = beats.stat().st_size
    assert size > 0
    time.sleep(1)
    assert beats.stat().st_size == size


@pytest.mark.windows
@_real_windows
def test_real_busy_callback_port_is_refused(tmp_path: Path, security: FakeSecurity) -> None:
    """A port that another program uses gives the 409 answer and no browser; a free one works again and again."""
    auth = FakeAuthServer()
    opened: list[str] = []
    manager = _manager(tmp_path, security, auth, browser=opened.append)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        manager.add_server(
            {"name": "docs", "type": "http", "url": MCP_URL, "oauth": {"client_id": "pre", "callback_port": port}}
        )
        with pytest.raises(McpOAuthError) as error:
            manager.connect("docs")
    assert (error.value.code, error.value.status) == ("mcp_connection.invalid_request", 409)
    assert opened == []

    manager.open_browser = auth.browser()
    assert _sign_in(manager)["status"] == local_mcp.STATUS_CONNECTED
    # The connections of the first sign-in must not keep the port busy.
    local_mcp._CallbackServer(port, "/callback", "state").server_close()
