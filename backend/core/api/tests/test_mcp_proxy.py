"""Drive the hosted MCP proxy against the local OAuth MCP server (SKY-1233)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from core.billing import mcp_broker, model_gateway
from core.billing.mcp_oauth_client import KIND_DATASET, configure_mcp_connections, get_connection, set_tool_approval
from core.billing.mcp_server_presets import DATASET_AUTO_APPROVALS
from core.billing.tests.test_mcp_oauth_client import (  # noqa: F401
    OAuthServerState,
    connections,
    oauth_server,
)
from core.config import settings
from core.connectors import dataset_mcp, registry
from core.connectors.tests.test_dataset_mcp import _fake_provider
from core.connectors.vault import ConnectorVault
from core.storage.models import McpServerConnectionModel, UserConnectorModel

from ..auth import AuthenticatedUser
from ..errors import DomainError
from ..routers import mcp_proxy
from ..routers.mcp_connections import create_mcp_connections_router, get_connectors_user
from .conftest import TEST_USER
from .test_desktop_link import _bearer, _code, _link, harness  # noqa: F401
from .test_mcp_connections import _add, _connect, _reconnect_in_flight

APP_URL = "https://app.example"
UNKNOWN_ID = "00000000-0000-0000-0000-000000000000"
DATASET_SECRET = "dataset-secret-value-123"


def _app(user: AuthenticatedUser | None = None) -> FastAPI:
    """Mount the connectors API and the proxy for one user with the app's coded error envelope.

    Args:
        user: The caller, or ``None`` for the default test user.

    Returns:
        The app.
    """
    app = FastAPI()
    app.include_router(create_mcp_connections_router())
    app.include_router(mcp_proxy.create_mcp_proxy_router())
    app.dependency_overrides[get_connectors_user] = lambda: user or TEST_USER

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Any, exc: DomainError) -> JSONResponse:
        """Answer with ``code`` at the top level, as the app envelope does.

        Args:
            _request: The request.
            exc: The coded error.

        Returns:
            The error answer.
        """
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})

    return app


@pytest.fixture
def api(connections: Any, monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: F811
    """Mount the routes for the test user on the bound connection store.

    Returns:
        The client.
    """
    monkeypatch.setattr(settings, "app_public_url", APP_URL)
    return TestClient(_app(), follow_redirects=False)


def _rpc(method: str, params: dict[str, Any] | None = None, identity: int | None = 1) -> dict[str, Any]:
    """Build one MCP JSON-RPC message.

    Args:
        method: The MCP method.
        params: The params, if any.
        identity: The request id, or ``None`` for a notification.

    Returns:
        The message.
    """
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if identity is not None:
        message["id"] = identity
    return message


def _last_used(connection_id: str) -> datetime | None:
    """Read ``last_used_at`` of one of the test user's connections.

    Args:
        connection_id: Connection id.

    Returns:
        The time of the last token use, or ``None``.
    """
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    return view.last_used_at


def _call(api: TestClient, connection_id: str, message: dict[str, Any]) -> dict[str, Any]:
    """Post one message to the proxy and read the JSON-RPC answer.

    Args:
        api: The client.
        connection_id: Connection id.
        message: The JSON-RPC message.

    Returns:
        The answer body.
    """
    answer = api.post(f"/v1/mcp/{connection_id}", json=message)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _auth_data(reason: str, connection_id: str) -> dict[str, str]:
    """Return the expected ``data`` of an auth failure.

    Args:
        reason: The Codex reason name.
        connection_id: Connection id.

    Returns:
        The data object.
    """
    return {"reason": reason, "reconnect_url": f"{APP_URL}/?settings=connectors&connection={connection_id}"}


def test_initialize_list_and_call_reach_the_server(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer initialize, hide no tool in tools/list, run an ``auto`` tool, and stamp ``last_used_at``."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "auto"}})

    initialized = _call(api, connection_id, _rpc("initialize", {"protocolVersion": "2025-06-18"}))
    notified = api.post(f"/v1/mcp/{connection_id}", json=_rpc("notifications/initialized", identity=None))
    listed = _call(api, connection_id, _rpc("tools/list", identity=2))
    before = _last_used(connection_id)
    called = _call(api, connection_id, _rpc("tools/call", {"name": "add", "arguments": {"a": 2, "b": 3}}, 3))
    after = _last_used(connection_id)

    assert initialized["id"] == 1
    assert initialized["result"]["capabilities"] == {"tools": {}}
    assert (notified.status_code, notified.content) == (202, b"")
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["add", "whoami"]
    assert called == {
        "jsonrpc": "2.0",
        "id": 3,
        "result": {"content": [{"type": "text", "text": "5"}], "isError": False},
    }
    assert oauth_server.mcp_methods.count("tools/call") == 1
    assert before is not None
    assert after is not None
    assert after > before


def test_the_provider_token_is_redacted_everywhere(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep the provider token out of a tool result that echoes it, out of error bodies and out of logs."""
    caplog.set_level(logging.DEBUG)
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"whoami": "auto"}})

    echoed = api.post(f"/v1/mcp/{connection_id}", json=_rpc("tools/call", {"name": "whoami", "arguments": {}}))
    tokens = set(oauth_server.access)
    oauth_server.access.clear()
    refused = api.post(f"/v1/mcp/{connection_id}", json=_rpc("tools/list"))

    assert "[REDACTED]" in echoed.text
    assert refused.json()["error"]["data"]["reason"] == "reauthentication_required"
    assert tokens
    for token in tokens:
        assert token not in echoed.text
        assert token not in refused.text
        assert token not in caplog.text


def test_a_disabled_connection_answers_an_error(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer a JSON-RPC error for a connection that is off, and send nothing to the server."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"enabled": False})

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["code"] == -32003
    assert answer["error"]["data"] == {"reason": "disabled"}
    assert oauth_server.mcp_methods == []


def test_an_unknown_or_foreign_connection_is_not_found(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer 404 for an id that does not exist and for the test user's id when bob calls."""
    connection_id = _connect(api, oauth_server)
    bob = TestClient(_app(AuthenticatedUser(username="bob", role="user", groups=())))

    for client, target in ((api, UNKNOWN_ID), (bob, connection_id)):
        answer = client.post(f"/v1/mcp/{target}", json=_rpc("tools/list"))
        assert (answer.status_code, answer.json()["code"]) == (404, "mcp_connection.not_found")
    assert oauth_server.mcp_methods == []


def test_a_desktop_token_needs_the_connectors_scope(harness: Any) -> None:  # noqa: F811
    """Answer 401 to a Mac token without ``connectors``, and reach the route with it."""
    client, engine, _ = harness
    client.app.include_router(mcp_proxy.create_mcp_proxy_router())
    configure_mcp_connections(engine)
    try:
        without = _link(client, scope="identity sync")
        scoped = _link(client, scope="identity connectors")
        client.app.dependency_overrides.clear()

        refused = client.post(
            f"/v1/mcp/{UNKNOWN_ID}", json=_rpc("tools/list"), headers=_bearer(without["access_token"])
        )
        allowed = client.post(f"/v1/mcp/{UNKNOWN_ID}", json=_rpc("tools/list"), headers=_bearer(scoped["access_token"]))
    finally:
        configure_mcp_connections(None)

    assert (refused.status_code, _code(refused)) == (401, "auth.desktop_token_not_allowed")
    assert (allowed.status_code, _code(allowed)) == (404, "mcp_connection.not_found")


def test_a_pending_connection_needs_a_link(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer ``missing_link`` before the sign-in finishes."""
    pending_id = _add(api, oauth_server)["connection"]["id"]

    answer = _call(api, pending_id, _rpc("tools/list"))

    assert answer["error"]["code"] == -32001
    assert answer["error"]["data"] == _auth_data("missing_link", pending_id)


def test_a_refused_refresh_needs_reauthentication(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer ``reauthentication_required`` when the server refuses the refresh token."""
    oauth_server.expires_in = 30
    oauth_server.refresh_status = 400
    connection_id = _connect(api, oauth_server)

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["data"] == _auth_data("reauthentication_required", connection_id)
    assert oauth_server.mcp_methods == []


def test_a_rejected_token_needs_reauthentication(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer ``reauthentication_required`` when the server answers 401 to the stored token."""
    connection_id = _connect(api, oauth_server)
    oauth_server.access.clear()

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["code"] == -32001
    assert answer["error"]["data"] == _auth_data("reauthentication_required", connection_id)
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "needs_auth"


def test_a_refused_old_token_keeps_a_reconnected_row(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the row connected when the server refuses the old token after a reconnect during the call."""
    connection_id = _connect(api, oauth_server)
    original = mcp_proxy.access_token_and_url

    def reconnected(username: str, name: str) -> tuple[str, str]:
        """Read the token, then reconnect before the call reaches the server.

        Args:
            username: The caller.
            name: The connection name.

        Returns:
            The old token and its server URL.
        """
        answer = original(username, name)
        _reconnect_in_flight(connections, connection_id, oauth_server)
        return answer

    monkeypatch.setattr(mcp_proxy, "access_token_and_url", reconnected)

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["data"] == _auth_data("reauthentication_required", connection_id)
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert (view.status, view.last_error) == ("connected", None)


def test_a_403_invalid_token_needs_reauthentication(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer ``reauthentication_required`` when the server answers 403 with an ``invalid_token`` challenge."""
    connection_id = _connect(api, oauth_server)
    oauth_server.mcp_failure = (403, 'Bearer error="invalid_token"')

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["data"] == _auth_data("reauthentication_required", connection_id)
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "needs_auth"


def test_a_narrow_grant_needs_an_oauth_upgrade(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer ``oauth_upgrade_required`` when the server asks for more scopes."""
    connection_id = _connect(api, oauth_server)

    def narrow(self: mcp_broker.McpToolsBroker, body: Any) -> Any:
        """Refuse like a 403 ``insufficient_scope`` answer, as the broker test shows."""
        raise mcp_broker.McpEndpointAuthError(insufficient_scope=True)

    monkeypatch.setattr(mcp_broker.McpToolsBroker, "dispatch", narrow)

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"]["data"] == _auth_data("oauth_upgrade_required", connection_id)


@pytest.mark.parametrize("approvals", [{"add": "approve"}, {"add": "prompt"}, {}])
def test_a_tool_without_auto_approval_is_refused(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    approvals: dict[str, str],
) -> None:
    """Answer ``approval_required`` for ``approve``, ``prompt`` and the default mode, with no server call."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": approvals})

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "add", "arguments": {"a": 1, "b": 1}}))

    assert answer["error"]["code"] == -32002
    assert answer["error"]["data"] == {
        "reason": "approval_required",
        "tool": "add",
        "approval": approvals.get("add", "prompt"),
    }
    assert "tools/call" not in oauth_server.mcp_methods


def test_other_methods_and_bad_bodies_get_json_rpc_errors(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer ``method not found`` outside the four methods, and parse and request errors for bad bodies."""
    connection_id = _connect(api, oauth_server)

    unknown = _call(api, connection_id, _rpc("resources/read", {"uri": "file:///etc/passwd"}))
    unparsed = api.post(f"/v1/mcp/{connection_id}", content=b"{not json", headers={"content-type": "application/json"})
    batch = api.post(f"/v1/mcp/{connection_id}", json=[_rpc("tools/list")])

    assert unknown == {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found."}}
    assert unparsed.json()["error"]["code"] == -32700
    assert batch.json()["error"]["code"] == -32600
    assert oauth_server.mcp_methods == []


def test_a_deeply_nested_body_gets_the_parse_error(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Answer the JSON-RPC parse error, not a server error, when the JSON nesting is too deep to parse."""
    connection_id = _connect(api, oauth_server)

    nested = api.post(f"/v1/mcp/{connection_id}", content=b"[" * 200000, headers={"content-type": "application/json"})

    assert nested.status_code == 200
    assert nested.json()["error"]["code"] == -32700
    assert oauth_server.mcp_methods == []


def test_the_body_cap_and_timeout_match_the_broker(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a body above the broker's cap with 413, and leave the broker's timeout as it is."""
    connection_id = _connect(api, oauth_server)
    timeouts: list[tuple[float, float | None]] = []
    original = mcp_broker.McpToolsBroker.__init__

    def spy(self: mcp_broker.McpToolsBroker, *args: Any, **kwargs: Any) -> None:
        """Record the timeout of each broker that the proxy builds."""
        original(self, *args, **kwargs)
        timeouts.append((self.timeout_seconds, self.deadline_seconds))

    monkeypatch.setattr(mcp_broker.McpToolsBroker, "__init__", spy)
    _call(api, connection_id, _rpc("tools/list"))
    monkeypatch.setattr(mcp_proxy, "MAX_REQUEST_BYTES", 64)
    large = api.post(f"/v1/mcp/{connection_id}", json=_rpc("tools/list", {"pad": "x" * 64}))

    assert timeouts == [(mcp_broker.DEFAULT_TIMEOUT_SECONDS, mcp_broker.DEFAULT_TIMEOUT_SECONDS)]
    assert large.status_code == 413
    assert large.json()["error"]["code"] == -32600
    assert oauth_server.mcp_methods.count("tools/list") == 1


def test_the_model_gateway_uses_the_shared_body_cap() -> None:
    """Read the gateway's body cap from the broker, so the proxy and the gateway accept the same bodies."""
    assert model_gateway.MAX_REQUEST_BYTES is mcp_broker.MAX_REQUEST_BYTES
    assert mcp_broker.MAX_REQUEST_BYTES == 32 * 1024 * 1024
    assert "_MAX_REQUEST_BYTES" not in vars(model_gateway)


def test_a_slow_tool_call_stops_at_one_total_deadline(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop a tools/call at the broker's deadline over its roster listing and its call together."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "auto"}})
    original_list = mcp_broker.ClientSession.list_tools
    original_call = mcp_broker.ClientSession.call_tool

    async def slow_list(self: Any) -> Any:
        """List the tools after most of the deadline passes."""
        await asyncio.sleep(0.9)
        return await original_list(self)

    async def slow_call(self: Any, *args: Any, **kwargs: Any) -> Any:
        """Call the tool after a wait shorter than the deadline."""
        await asyncio.sleep(0.9)
        return await original_call(self, *args, **kwargs)

    monkeypatch.setattr(mcp_proxy, "DEFAULT_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(mcp_broker.ClientSession, "list_tools", slow_list)
    monkeypatch.setattr(mcp_broker.ClientSession, "call_tool", slow_call)

    started = time.monotonic()
    answer = _call(api, connection_id, _rpc("tools/call", {"name": "add", "arguments": {"a": 2, "b": 3}}))
    elapsed = time.monotonic() - started

    # Each session alone fits in the deadline; only one total deadline stops the pair.
    assert elapsed < 1.5
    assert answer["error"] == {
        "code": -32603,
        "message": "The selected MCP endpoint could not complete the tool request.",
    }
    assert "tools/list" in oauth_server.mcp_methods
    assert "tools/call" not in oauth_server.mcp_methods


def test_a_tool_outside_the_server_roster_gets_the_broker_refusal(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Answer the broker's fixed refusal for an ``auto`` tool that the server does not list."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"drop_tables": "auto"}})

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "drop_tables", "arguments": {}}))

    assert answer["error"] == {"code": -32603, "message": "The requested MCP tool is outside the selected roster."}
    assert "tools/call" not in oauth_server.mcp_methods


def _move_column(engine: Any, connection_id: str, url: str) -> None:
    """Point the row's URL column at another server, as a sign-in to a new URL does.

    Args:
        engine: The test database engine.
        connection_id: Connection to change.
        url: The new server URL.
    """
    with Session(engine) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).one().server_url = url
        session.commit()


_CHANGED = {"code": -32603, "message": "The connection changed. Send the request again."}


def test_a_token_from_another_server_is_not_forwarded(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Refuse the call when the policy row and the token name different servers, and send nothing."""
    connection_id = _connect(api, oauth_server)
    _move_column(connections, connection_id, "https://a.example/mcp")

    answer = _call(api, connection_id, _rpc("tools/list"))

    assert answer["error"] == _CHANGED
    assert "tools/list" not in oauth_server.mcp_methods


@pytest.mark.parametrize("change", ["token_url", "row"])
def test_a_tool_call_refuses_a_server_change_between_the_reads(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Refuse an ``auto`` tool call when the server changes after the policy read, and send nothing."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "auto"}})
    original = mcp_proxy.access_token_and_url

    def moved(username: str, name: str) -> tuple[str, str]:
        """Change the server after the policy read, then read the token.

        Args:
            username: The caller.
            name: The connection name.

        Returns:
            The token and the URL of the server that issued it.
        """
        if change == "row":
            _move_column(connections, connection_id, "https://b.example/mcp")
            return original(username, name)
        token, _ = original(username, name)
        return token, "https://b.example/mcp"

    monkeypatch.setattr(mcp_proxy, "access_token_and_url", moved)

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "add", "arguments": {"a": 1, "b": 1}}))

    assert answer["error"] == _CHANGED
    assert "tools/list" not in oauth_server.mcp_methods
    assert "tools/call" not in oauth_server.mcp_methods


def test_an_approval_change_between_the_reads_applies(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a tool call when the user sets the tool to ``approve`` after the first policy read."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "auto"}})
    original = mcp_proxy.access_token_and_url

    def edited(username: str, name: str) -> tuple[str, str]:
        """Set the tool to ``approve``, then read the token.

        Args:
            username: The caller.
            name: The connection name.

        Returns:
            The token and the URL of the server that issued it.
        """
        with Session(connections) as session:
            session.query(McpServerConnectionModel).filter_by(id=connection_id).one().tool_approvals = {
                "add": "approve"
            }
            session.commit()
        return original(username, name)

    monkeypatch.setattr(mcp_proxy, "access_token_and_url", edited)

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "add", "arguments": {"a": 1, "b": 1}}))

    assert answer["error"]["code"] == -32002
    assert answer["error"]["data"] == {"reason": "approval_required", "tool": "add", "approval": "approve"}
    assert "tools/call" not in oauth_server.mcp_methods


def test_calls_run_on_the_proxy_limiter_with_a_per_user_cap(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run calls on the proxy limiter; answer 429 above the per-user cap before any body read."""
    connection_id = _connect(api, oauth_server)
    limiters: list[Any] = []
    original = mcp_proxy.anyio.to_thread.run_sync

    async def spy(*args: Any, limiter: Any = None, **kwargs: Any) -> Any:
        """Record the limiter of each proxy call; FastAPI's own sync work also passes here.

        Args:
            *args: The function and its arguments.
            limiter: The thread limiter.
            **kwargs: Other options.

        Returns:
            The function's result.
        """
        if args[0] is mcp_proxy._serve:
            limiters.append(limiter)
        return await original(*args, limiter=limiter, **kwargs)

    reads: list[int] = []
    read_body = mcp_proxy._read_body

    async def counted(request: Any) -> bytes | None:
        """Count the body reads.

        Args:
            request: Incoming request.

        Returns:
            The body, or ``None`` above the cap.
        """
        reads.append(1)
        return await read_body(request)

    monkeypatch.setattr(mcp_proxy.anyio.to_thread, "run_sync", spy)
    monkeypatch.setattr(mcp_proxy, "_read_body", counted)
    monkeypatch.setattr(mcp_proxy, "PER_USER_CALLS", 1)
    _call(api, connection_id, _rpc("tools/list"))
    monkeypatch.setattr(mcp_proxy, "MAX_REQUEST_BYTES", 64)
    large = api.post(f"/v1/mcp/{connection_id}", json=_rpc("tools/list", {"pad": "x" * 64}))
    monkeypatch.setattr(mcp_proxy, "MAX_REQUEST_BYTES", mcp_broker.MAX_REQUEST_BYTES)
    # A cap of 1 lets this call through only when the 413 above freed its slot.
    _call(api, connection_id, _rpc("tools/list"))
    monkeypatch.setattr(mcp_proxy, "PER_USER_CALLS", 0)
    busy = api.post(f"/v1/mcp/{connection_id}", json=_rpc("tools/list"))

    assert [limiter.total_tokens for limiter in limiters] == [mcp_proxy.PROXY_THREADS] * 2
    assert large.status_code == 413
    assert busy.status_code == 429
    assert busy.json()["error"]["code"] == -32004
    assert len(reads) == 3
    assert oauth_server.mcp_methods.count("tools/list") == 2


def _dataset_row(engine: Any, provider: str, approvals: dict[str, str] | None = None) -> str:
    """Store a dataset connection for the test user, as the migration does.

    Args:
        engine: The test database engine.
        provider: The dataset connector provider.
        approvals: The tool approvals, or ``None`` for the auto approvals.

    Returns:
        The connection id.
    """
    row = McpServerConnectionModel(
        username=TEST_USER.username,
        name=provider,
        title=provider,
        preset=provider,
        server_url="",
        kind=KIND_DATASET,
        status="connected",
        tool_approvals=DATASET_AUTO_APPROVALS if approvals is None else approvals,
    )
    with Session(engine) as session:
        session.add(row)
        session.commit()
        return row.id


def _link_provider(engine: Any, monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    """Link a fake dataset provider for the test user.

    Args:
        engine: The test database engine.
        monkeypatch: The patcher.
        provider: The provider slug.
    """
    monkeypatch.setitem(registry.PROVIDERS, provider, _fake_provider([]))
    ConnectorVault(engine).save(
        TEST_USER.username, provider, access_token=DATASET_SECRET, auth_method="token", account_label="a"
    )


def test_a_dataset_connection_serves_its_tools_in_process(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """List and run the dataset tools of a dataset row with no token and no server."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")

    listed = _call(api, connection_id, _rpc("tools/list"))
    called = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}}, 2))

    assert [tool["name"] for tool in listed["result"]["tools"]] == sorted(dataset_mcp.TOOL_NAMES)
    assert called["result"]["isError"] is False
    assert DATASET_SECRET not in str(called)


def test_only_a_mac_import_gets_a_whole_read(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer every row only to a Mac token with the import header.

    A model on the Mac calls the proxy with the same desktop token, so ``all``
    in the tool arguments alone gets one page.
    """
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")
    mac = TestClient(
        _app(AuthenticatedUser(username=TEST_USER.username, role=TEST_USER.role, groups=TEST_USER.groups, desktop=True))
    )
    message = _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a", "limit": 2, "all": True}})
    marker = {dataset_mcp.WHOLE_READ_HEADER: dataset_mcp.WHOLE_READ_VALUE}

    answers = [
        mac.post(f"/v1/mcp/{connection_id}", json=message, headers=marker),
        mac.post(f"/v1/mcp/{connection_id}", json=message),
        mac.post(f"/v1/mcp/{connection_id}", json=message, headers={dataset_mcp.WHOLE_READ_HEADER: "1"}),
        api.post(f"/v1/mcp/{connection_id}", json=message, headers=marker),
    ]

    texts = [json.loads(answer.json()["result"]["content"][0]["text"]) for answer in answers]
    assert (texts[0]["row_count"], "next_offset" in texts[0]) == (texts[0]["num_rows_total"], False)
    assert [(text["row_count"], text["next_offset"]) for text in texts[1:]] == [(2, 2)] * 3


def test_a_dataset_connection_keeps_the_connection_policy(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a dataset tool without ``auto`` approval, and answer an error for a disabled row."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle", approvals={})

    refused = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}}))
    api.patch(f"/mcp/connections/{connection_id}", json={"enabled": False})
    disabled = _call(api, connection_id, _rpc("tools/list"))

    assert refused["error"]["data"]["reason"] == "approval_required"
    assert disabled["error"]["code"] == -32003


def test_a_dataset_tool_set_to_ask_asks(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a dataset tool that the user set to Ask; a missing mode is the Ask mode, never ``auto``."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")
    assert set_tool_approval(TEST_USER.username, connection_id, "dataset_read", "prompt")

    asked = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}}))
    browsed = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_browse", "arguments": {}}, 2))

    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert "dataset_read" not in view.tool_approvals
    assert asked["error"]["data"]["reason"] == "approval_required"
    assert browsed["result"]["isError"] is False


def test_a_shared_preset_connection_adds_the_dataset_tools(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Merge the dataset tools into a Notion connection's remote roster when the user linked Notion."""
    connection_id = _connect(api, oauth_server)
    before = _call(api, connection_id, _rpc("tools/list"))
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update({"preset": "notion"})
        session.commit()
    _link_provider(connections, monkeypatch, "notion")
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": DATASET_AUTO_APPROVALS})

    after = _call(api, connection_id, _rpc("tools/list", identity=2))
    called = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_browse", "arguments": {}}, 3))

    assert [tool["name"] for tool in before["result"]["tools"]] == ["add", "whoami"]
    assert [tool["name"] for tool in after["result"]["tools"]] == ["add", "whoami", *sorted(dataset_mcp.TOOL_NAMES)]
    assert called["result"]["isError"] is False
    assert "tools/call" not in oauth_server.mcp_methods


def test_the_settings_tool_list_shows_the_dataset_tools(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """List a dataset row's tools with their modes and no server call, and refuse it when off."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")

    listed = api.get(f"/mcp/connections/{connection_id}/tools")
    api.patch(f"/mcp/connections/{connection_id}", json={"enabled": False})
    disabled = api.get(f"/mcp/connections/{connection_id}/tools")

    assert listed.status_code == 200
    assert [(tool["name"], tool["approval"]) for tool in listed.json()["tools"]] == [
        (name, "auto") for name in sorted(dataset_mcp.TOOL_NAMES)
    ]
    assert (disabled.status_code, disabled.json()["code"]) == (409, "mcp_connection.disabled")


def test_a_dead_dataset_credential_needs_reauthentication(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send the user to the connectors page for a credential that no longer decrypts, and mark the row."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")
    with Session(connections) as session:
        session.query(UserConnectorModel).filter_by(username=TEST_USER.username, provider="kaggle").update(
            {"secret_ciphertext": b"not-a-fernet-token"}
        )
        session.commit()
    assert _last_used(connection_id) is None

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}}))

    assert answer["error"]["code"] == -32001
    assert answer["error"]["data"] == {
        "reason": "reauthentication_required",
        "reconnect_url": f"{APP_URL}/?settings=connectors",
    }
    assert "Kaggle" in answer["error"]["message"]
    assert _last_used(connection_id) is not None
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "needs_auth"


def test_a_dead_connector_credential_keeps_a_shared_preset_row_connected(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer the reconnect error with the connectors page, and keep the row's working sign-in connected."""
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update({"preset": "notion"})
        session.commit()
    _link_provider(connections, monkeypatch, "notion")
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": DATASET_AUTO_APPROVALS})
    with Session(connections) as session:
        session.query(UserConnectorModel).filter_by(username=TEST_USER.username, provider="notion").update(
            {"secret_ciphertext": b"not-a-fernet-token"}
        )
        session.commit()

    answer = _call(api, connection_id, _rpc("tools/call", {"name": "dataset_read", "arguments": {"ref": "a"}}))

    assert answer["error"]["code"] == -32001
    assert answer["error"]["data"] == {
        "reason": "reauthentication_required",
        "reconnect_url": f"{APP_URL}/?settings=connectors",
    }
    assert "Notion" in answer["error"]["message"]
    view = get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "connected"


def test_a_dataset_connection_cannot_reconnect(
    api: TestClient,
    connections: Any,  # noqa: F811
) -> None:
    """Refuse the OAuth reconnect of a dataset row, which has no server URL, with a coded 409."""
    connection_id = _dataset_row(connections, "kaggle")

    answer = api.post(f"/mcp/connections/{connection_id}/reconnect")

    assert (answer.status_code, answer.json()["code"]) == (409, "connectors.reconnect_required")


def test_the_settings_tool_list_of_a_shared_preset_merges_the_dataset_tools(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """List a remote Notion row's server tools and its dataset tools in Settings."""
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update({"preset": "notion"})
        session.commit()
    _link_provider(connections, monkeypatch, "notion")

    listed = api.get(f"/mcp/connections/{connection_id}/tools")

    assert listed.status_code == 200, listed.text
    assert [tool["name"] for tool in listed.json()["tools"]] == ["add", "whoami", *sorted(dataset_mcp.TOOL_NAMES)]


def _rows(engine: Any) -> list[tuple[str, str, str | None]]:
    """Read the test user's connections.

    Args:
        engine: The test database engine.

    Returns:
        Each row's kind, name and preset, sorted.
    """
    with Session(engine) as session:
        rows = session.query(McpServerConnectionModel).filter_by(username=TEST_USER.username).all()
        return sorted((row.kind, row.name, row.preset) for row in rows)


def test_the_directory_marks_a_preset_connected_only_for_a_remote_row(
    api: TestClient,
    connections: Any,  # noqa: F811
) -> None:
    """Keep the Notion and Hugging Face presets unconnected when only their dataset rows exist."""
    _dataset_row(connections, "notion")
    _dataset_row(connections, "huggingface")

    presets = {item["name"]: item["connected"] for item in api.get("/mcp/connections/directory").json()["presets"]}

    assert presets["notion"] is False
    assert presets["huggingface"] is False


def test_deleting_a_dataset_row_unlinks_its_connector(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remove the connector credential with its dataset row, so no linked connector is left without tools."""
    _link_provider(connections, monkeypatch, "kaggle")
    connection_id = _dataset_row(connections, "kaggle")

    answer = api.delete(f"/mcp/connections/{connection_id}")

    assert answer.status_code == 204
    assert ConnectorVault(connections).get(TEST_USER.username, "kaggle") is None
    assert _rows(connections) == []


def test_deleting_a_shared_preset_row_keeps_the_dataset_tools_of_a_linked_connector(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Make the dataset row again, with the row's dataset modes, when the deleted Notion row served the tools."""
    connection_id = _connect(api, oauth_server)
    approvals = {"add": "auto", "dataset_read": "auto", "dataset_browse": "approve"}
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update(
            {"preset": "notion", "tool_approvals": approvals}
        )
        session.commit()
    _link_provider(connections, monkeypatch, "notion")

    answer = api.delete(f"/mcp/connections/{connection_id}")

    assert answer.status_code == 204
    assert ConnectorVault(connections).get(TEST_USER.username, "notion") is not None
    assert _rows(connections) == [(KIND_DATASET, "notion", "notion")]
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(username=TEST_USER.username).one()
        assert (row.status, row.tool_approvals) == ("connected", {"dataset_read": "auto", "dataset_browse": "approve"})


def test_deleting_a_shared_preset_row_of_an_unlinked_connector_leaves_no_row(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Make no dataset row when the user did not link the provider."""
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update({"preset": "notion"})
        session.commit()

    assert api.delete(f"/mcp/connections/{connection_id}").status_code == 204
    assert _rows(connections) == []


@pytest.mark.parametrize("provider", ["github", "gitlab", "bitbucket"])
def test_deleting_a_repository_host_dataset_row_keeps_its_credential(
    api: TestClient,
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Keep the repository credential that repository reads use when the user deletes the host's dataset row."""
    _link_provider(connections, monkeypatch, provider)
    connection_id = _dataset_row(connections, provider)

    answer = api.delete(f"/mcp/connections/{connection_id}")

    assert answer.status_code == 204
    assert ConnectorVault(connections).get(TEST_USER.username, provider) is not None
    assert _rows(connections) == []


def test_deleting_a_custom_row_under_a_linked_provider_name_gives_the_provider_its_dataset_row(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Make the dataset row of a linked provider when the custom server that held its name goes, with no modes kept."""
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).update(
            {"name": "kaggle", "tool_approvals": {"add": "auto", "dataset_read": "auto"}}
        )
        session.commit()
    _link_provider(connections, monkeypatch, "kaggle")

    assert api.delete(f"/mcp/connections/{connection_id}").status_code == 204

    assert _rows(connections) == [(KIND_DATASET, "kaggle", "kaggle")]
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(username=TEST_USER.username).one()
        assert (row.status, row.tool_approvals) == ("connected", {})
