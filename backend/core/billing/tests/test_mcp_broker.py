"""Exercise the actual MCP SDK over a fixed, credential-private mocked HTTP transport."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from mcp import types
from mcp.shared.exceptions import McpError

from core.billing import mcp_broker, mcp_oauth_client
from core.billing.package_broker import PackageBroker
from core.billing.remote_evaluator import RemoteEvaluatorBroker
from core.billing.signals import BudgetReached
from core.config import settings
from core.local.local_mcp import LocalHttpBroker, ServerConfig
from core.service_gateway.optimization.training_ground import run_react
from core.worker.scoped_relay import model_forwarder


def _rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build one standard client request without embedding endpoint information."""
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Provide a real MCP handshake and tools protocol without opening a network socket."""
    requests = []

    def addresses(*_args: Any, **_kwargs: Any) -> list[tuple]:
        """Resolve a public test origin once; the mock transport never dials this address."""
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))]

    def respond(request: httpx.Request) -> httpx.Response:
        """Return actual MCP response shapes while recording the transport boundary."""
        requests.append(request)
        if request.method != "POST":
            return httpx.Response(405)
        body = json.loads(request.content)
        method = body["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "actual-test-endpoint", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": "echo", "description": "Echo the argument.", "inputSchema": {"type": "object"}},
                    {"name": "other", "description": "Unselected tool.", "inputSchema": {"type": "object"}},
                ]
            }
        elif method == "tools/call":
            value = body["params"]["arguments"]["value"]
            text = request.headers["authorization"] if value == "echo-auth" else value
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            pytest.fail(f"Unexpected remote method {method}")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(mcp_broker.socket, "getaddrinfo", addresses)
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    return requests


def test_sdk_tool_result_uses_pinned_parent_auth_and_selected_roster(remote: list[httpx.Request]) -> None:
    """Preserve the remote tool result while withholding URL and provider credentials from the guest."""
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp?private=query",
        check_admission=lambda: None,
        auth_header="Bearer parent-only-secret",
        tool_filter=["echo"],
    )
    listing = json.loads(broker.dispatch(_rpc("tools/list")).body)
    assert [tool["name"] for tool in listing["result"]["tools"]] == ["echo"]
    result = json.loads(
        broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "actual answer"}})).body
    )
    assert result["result"]["content"] == [{"type": "text", "text": "actual answer"}]
    assert "parent-only-secret" not in json.dumps(result)
    assert all(request.url.host == "8.8.8.8" for request in remote)
    assert all(request.headers["host"] == "tools.example" for request in remote)
    assert all(request.extensions["sni_hostname"] == "tools.example" for request in remote)
    assert all(request.headers["authorization"] == "Bearer parent-only-secret" for request in remote)
    calls = [json.loads(request.content) for request in remote if request.method == "POST"]
    assert sum(body["method"] == "tools/call" for body in calls) == 1
    count = len(remote)
    with pytest.raises(ValueError, match="outside the selected roster"):
        broker.dispatch(_rpc("tools/call", {"name": "other"}))
    with pytest.raises(ValueError, match="does not permit"):
        broker.dispatch(_rpc("resources/read", {"uri": "http://internal"}))
    assert len(remote) == count


def test_mcp_response_cannot_echo_parent_authorization_to_guest(remote: list[httpx.Request]) -> None:
    """Redact both the full authorization header and its token from tool output."""
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp?access_token=query-parent-secret",
        check_admission=lambda: None,
        auth_header="Bearer parent-only-secret",
        tool_filter=["echo"],
    )
    broker.dispatch(_rpc("tools/list"))

    response = broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "echo-auth"}}))

    assert "parent-only-secret" not in response.body.decode()
    assert "query-parent-secret" not in response.body.decode()
    assert "[REDACTED]" in response.body.decode()


def test_declined_tool_call_never_reaches_remote_endpoint(remote: list[httpx.Request]) -> None:
    """Return a tool error without dispatch after caller denial."""
    approvals: list[tuple[str, str, dict[str, Any]]] = []

    def deny(call_id: str, tool_name: str, arguments: dict[str, Any]) -> bool:
        """Record the displayed request and deny its physical side effect."""
        approvals.append((call_id, tool_name, arguments))
        return False

    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp",
        check_admission=lambda: None,
        tool_filter=["echo"],
        authorize_tool=deny,
    )
    result = json.loads(broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "blocked"}})).body)

    calls = [json.loads(request.content) for request in remote if request.method == "POST"]
    assert sum(body["method"] == "tools/call" for body in calls) == 0
    assert result["result"]["isError"] is True
    assert result["result"]["content"][0]["text"] == "User declined"
    assert approvals[0][1:] == ("echo", {"value": "blocked"})


def test_a_blocked_tool_call_answers_with_the_gate_reason(remote: list[httpx.Request]) -> None:
    """A gate that blocks a tool for a reason gives the agent that reason, not ``User declined``."""

    def block(call_id: str, tool_name: str, arguments: dict[str, Any]) -> bool:
        """Block every tool with a reason.

        Args:
            call_id: The tool call id.
            tool_name: Tool name.
            arguments: The tool arguments.

        Returns:
            Never.

        Raises:
            McpToolBlockedError: Always.
        """
        raise mcp_broker.McpToolBlockedError("Runs cannot get an approval.")

    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, tool_filter=["echo"], authorize_tool=block
    )
    result = json.loads(broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "x"}})).body)

    calls = [json.loads(request.content) for request in remote if request.method == "POST"]
    assert sum(body["method"] == "tools/call" for body in calls) == 0
    assert result["result"] == {"content": [{"type": "text", "text": "Runs cannot get an approval."}], "isError": True}


# 169.254.169.254 inside IPv6: mapped, IPv4-compatible, 6to4, NAT64, and the four local NAT64 layouts.
_EMBEDDED_METADATA = [
    "::ffff:169.254.169.254",
    "::169.254.169.254",
    "2002:a9fe:a9fe::1",
    "64:ff9b::a9fe:a9fe",
    "64:ff9b:1::a9fe:a9fe",
    "64:ff9b:1:a9fe:a9:fe00::",
    "64:ff9b:1:a9:fe:a9fe::",
    "64:ff9b:1:0:a9:fea9:fe00:0",
]
_METADATA = [
    "169.254.169.254",
    "169.254.170.2",
    "100.100.100.200",
    "fd00:ec2::254",
    "fd20:ce::254",
    "fd00:ec2::254%1",
    "64:ff9b::6464:64c8",
    *_EMBEDDED_METADATA,
]


@pytest.mark.parametrize(
    "address",
    [
        *["127.0.0.1", "10.0.0.1", "::1", "::", "fd12::5", *_METADATA],
        # 10.0.0.5 inside IPv6; Python calls each of them public.
        *["::ffff:10.0.0.5", "::10.0.0.5", "2002:a00:5::1", "64:ff9b::a00:5", "64:ff9b:1::a00:5"],
        "64:ff9b::7f00:1",
        # Shared addresses, then multicast ones, which Python calls public.
        *["100.64.0.1", "64:ff9b::6440:1", "224.0.0.251", "ff0e::1", "64:ff9b::e000:fb"],
    ],
)
def test_private_destinations_are_denied_by_default(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """Reject private destinations before creating any MCP session."""
    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 80))],
    )
    with pytest.raises(ValueError, match=r"private MCP|metadata-service"):
        mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None)


@pytest.mark.parametrize("address", ["8.8.8.8", "2001:4860:4860::8888", "64:ff9b::808:808", "2002:808:808::1"])
def test_public_destinations_are_permitted_by_default(address: str) -> None:
    """The hosted check keeps public addresses, also as a public IPv4 address behind NAT64 or 6to4."""
    assert mcp_broker.is_public_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", _METADATA)
def test_metadata_is_refused_for_each_caller_that_permits_private_addresses(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """No caller opens a metadata address, also not as an IPv4 address inside IPv6, when private addresses are on.

    The custom model endpoint callers have the same test in ``test_local_model_endpoints.py``.
    """
    monkeypatch.setattr(settings, "discover_allow_private", True)
    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (address, 443, 0, 0))],
    )
    url = "https://tools.example/mcp"
    metadata = "blocked metadata-service address"
    options: dict[str, Any] = {"check_admission": lambda: None, "allow_private": True}

    with pytest.raises(ValueError, match=metadata):
        mcp_broker.McpToolsBroker(url, **options)
    with pytest.raises(ValueError, match=metadata):
        mcp_oauth_client.ConnectorToolsBroker(url, **options)
    with pytest.raises(ValueError, match=metadata):
        LocalHttpBroker(ServerConfig(name="tools", type="http", url=url), **options)
    with pytest.raises(ValueError, match=metadata):
        RemoteEvaluatorBroker(url, secret=None, timeout_seconds=10, **options)
    with pytest.raises(ValueError, match=metadata):
        asyncio.run(PackageBroker(url, **options)._fetch(url, 10))
    with pytest.raises(mcp_oauth_client.McpOAuthError) as fetched:
        mcp_oauth_client._fetch("GET", url, code="mcp_connection.discovery_failed", label="OAuth endpoint")
    assert fetched.value.code == "mcp_connection.blocked_address"


@pytest.mark.parametrize(
    "address", ["192.168.1.20", "127.0.0.1", "::1", "::ffff:192.168.1.20", "64:ff9b::c0a8:114", "fd12::5", "8.8.8.8"]
)
def test_metadata_check_keeps_other_addresses(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """A caller that permits private addresses still gets each one that is not a metadata service."""
    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (address, 443, 0, 0))],
    )
    assert mcp_broker._pinned_address("https://tools.example/mcp", True) == address


def test_budget_stop_after_initialize_remains_base_exception(remote: list[httpx.Request]) -> None:
    """Unwrap the SDK task group without converting a normal budget stop into tool failure."""
    checks = []

    def check() -> None:
        """Trip admission after initialization and before the physical tools/list request."""
        checks.append(True)
        if len(checks) == 3:
            raise BudgetReached("budget gate")

    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=check)
    with pytest.raises(BudgetReached, match="budget gate"):
        broker.dispatch(_rpc("tools/list"))
    assert all(json.loads(request.content)["method"] != "tools/list" for request in remote if request.method == "POST")


def test_react_listing_uses_scoped_guest_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the scoped local transport while keeping the original tool-source payload separate."""
    requests = []

    async def listing(url: str, headers: dict[str, str]) -> list[Any]:
        """Capture the live resolver's actual endpoint without a network call."""
        requests.append((url, headers))
        return []

    monkeypatch.setenv("SKYNET_BUDGET_RELAY_URL", "http://127.0.0.1:9000/v1")
    monkeypatch.setattr(run_react, "_tool_relay_token", "scoped-tool")
    monkeypatch.setattr(run_react, "_list_live_tool_specs", listing)
    assert run_react._list_live_tools("https://original/mcp", None) == []
    assert requests == [("http://127.0.0.1:9000/v1/_mcp", {"Authorization": "Bearer scoped-tool"})]


def test_worker_tool_token_cannot_dispatch_models() -> None:
    """Keep tool and model capabilities disjoint even though they share one mailbox."""
    dispatch = model_forwarder({"_skynet_tools_route": {"url": "http://127.0.0.1:9000/v1", "token": "tool"}})
    with pytest.raises(ValueError, match="unknown metered model capability"):
        dispatch("tool", "/v1/chat/completions", {}, {})


def test_parent_headers_reach_remote_and_are_redacted_from_tool_output(remote: list[httpx.Request]) -> None:
    """Send a connector's key header to the remote and keep it out of the guest's result."""

    def respond_with_header(tool: str, arguments: Mapping[str, Any], call: Any) -> dict[str, Any]:
        """Run the call unchanged; the meter only wraps it."""
        return call()

    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp",
        check_admission=lambda: None,
        headers={"X-Goog-Api-Key": "maps-parent-secret"},
        tool_filter=["echo"],
        meter=respond_with_header,
    )
    result = broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "maps-parent-secret"}}))

    assert all(request.headers["x-goog-api-key"] == "maps-parent-secret" for request in remote)
    assert "maps-parent-secret" not in result.body.decode()
    assert "[REDACTED]" in result.body.decode()


def test_meter_wraps_each_tool_call_but_not_listing(remote: list[httpx.Request]) -> None:
    """Meter tools/call once per call and leave tools/list free."""
    metered: list[tuple[str, dict[str, Any]]] = []

    def meter(tool: str, arguments: Mapping[str, Any], call: Any) -> dict[str, Any]:
        """Record the metered call, then run it."""
        metered.append((tool, dict(arguments)))
        return call()

    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, tool_filter=["echo"], meter=meter
    )
    broker.dispatch(_rpc("tools/list"))
    result = json.loads(broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "paid"}})).body)

    assert metered == [("echo", {"value": "paid"})]
    assert result["result"]["content"] == [{"type": "text", "text": "paid"}]
    with pytest.raises(ValueError, match="outside the selected roster"):
        broker.dispatch(_rpc("tools/call", {"name": "other", "arguments": {}}))
    assert len(metered) == 1


def test_meter_refusal_keeps_call_away_from_remote(remote: list[httpx.Request]) -> None:
    """Refuse a call the budget cannot cover before the remote sees tools/call."""

    def refuse(tool: str, arguments: Mapping[str, Any], call: Any) -> dict[str, Any]:
        """Refuse like a budget that has no room left."""
        raise BudgetReached("budget")

    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, tool_filter=["echo"], meter=refuse
    )
    with pytest.raises(BudgetReached):
        broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "x"}}))
    calls = [json.loads(request.content) for request in remote if request.method == "POST"]
    assert all(body["method"] != "tools/call" for body in calls)


def test_connector_tokens_reach_only_tool_paths() -> None:
    """Register each connector route for tools and budget state, never for models."""
    dispatch = model_forwarder(
        {
            "_skynet_connector_routes": {
                "maps": {"url": "http://127.0.0.1:9000/v1", "token": "maps-token"},
                "browser": {"url": "http://127.0.0.1:9000/v1", "token": "browser-token"},
            }
        }
    )
    for token in ("maps-token", "browser-token"):
        with pytest.raises(ValueError, match="unknown metered model capability"):
            dispatch(token, "/v1/chat/completions", {}, {})
    with pytest.raises(ValueError, match="loopback gateway"):
        model_forwarder(
            {"_skynet_connector_routes": {"maps": {"url": "https://mapstools.googleapis.com/v1", "token": "t"}}}
        )


@pytest.mark.parametrize(
    ("status", "challenge", "insufficient_scope"),
    [
        (401, 'Bearer error="invalid_token"', False),
        (401, 'Bearer error="insufficient_scope", scope="write"', True),
        (403, 'Bearer error="insufficient_scope", scope="write"', True),
        (403, 'Bearer error="invalid_token"', False),
        (403, "", True),
    ],
)
def test_endpoint_refusal_raises_a_typed_auth_error(
    monkeypatch: pytest.MonkeyPatch, status: int, challenge: str, insufficient_scope: bool
) -> None:
    """Tell a refused token from a grant that needs more scopes, with a token-free message."""

    def refuse(request: httpx.Request) -> httpx.Response:
        """Refuse every request, and echo the credential into the body."""
        body = {"error": request.headers["authorization"]}
        return httpx.Response(status, headers={"WWW-Authenticate": challenge}, json=body)

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(refuse))
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, token_source=lambda: "parent-only-secret"
    )

    with pytest.raises(mcp_broker.McpEndpointAuthError) as raised:
        broker.dispatch(_rpc("tools/list"))

    assert raised.value.insufficient_scope is insufficient_scope
    assert "parent-only-secret" not in str(raised.value)


@pytest.mark.parametrize(
    ("data", "refused"),
    [
        ({"reason": "reauthentication_required", "reconnect_url": "https://app.example/?settings=connectors"}, True),
        ({"reason": "approval_required", "tool": "echo", "approval": "approve"}, True),
        ({"detail": "no reason"}, False),
        (None, False),
    ],
)
def test_a_json_rpc_error_with_a_reason_raises_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, Any] | None, refused: bool
) -> None:
    """Keep the reason and data of a JSON-RPC error, such as the hosted proxy's sign-in refusal.

    Args:
        monkeypatch: Pytest fixture used to replace the transport.
        data: The JSON-RPC error data.
        refused: Whether the broker raises the typed refusal.
    """

    def respond(request: httpx.Request) -> httpx.Response:
        """Serve the MCP handshake and the roster, and refuse each tool call.

        Args:
            request: The broker's request.

        Returns:
            The JSON-RPC answer.
        """
        body = json.loads(request.content)
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "initialize":
            result = {
                "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "proxy", "version": "1"},
            }
        elif body["method"] == "tools/list":
            result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        else:
            error = {"code": -32001, "message": "Sign in again.", **({"data": data} if data is not None else {})}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": error})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, token_source=lambda: "parent-only-secret"
    )

    with pytest.raises(ValueError) as raised:
        broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {}}))

    error = raised.value
    assert isinstance(error, mcp_broker.McpToolRefusalError) is refused
    if isinstance(error, mcp_broker.McpToolRefusalError):
        assert data is not None
        assert error.reason == data["reason"]
        assert error.data == data
    assert "parent-only-secret" not in str(raised.value)


def test_default_timeout_is_the_shared_limit(remote: list[httpx.Request]) -> None:
    """Give every broker the shared default timeout, which the hosted proxy relies on."""
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None)

    assert broker.timeout_seconds == mcp_broker.DEFAULT_TIMEOUT_SECONDS == 30


def test_only_the_allowed_methods_pass_before_any_work(remote: list[httpx.Request]) -> None:
    """Refuse a method outside ``ALLOWED_METHODS``, also a non-text one, before the admission check."""
    admissions: list[None] = []
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: admissions.append(None))

    for method in ("resources/read", "ping", ["tools/list"]):
        with pytest.raises(ValueError, match="does not permit this MCP method"):
            broker.dispatch({"jsonrpc": "2.0", "id": 7, "method": method, "params": {}})

    assert admissions == []
    assert remote == []


def _answering(
    monkeypatch: pytest.MonkeyPatch,
    call: Callable[[Any], httpx.Response],
    stream: int = 405,
    initialized: int = 202,
    later_lists: int = 200,
    stream_body: Any = None,
    initialize: int = 200,
) -> tuple[mcp_broker.McpToolsBroker, list[str]]:
    """Build a broker against a server with a chosen answer to the tool call.

    Args:
        monkeypatch: Pytest monkeypatch.
        call: Builds the answer to ``tools/call`` from the request id.
        stream: The status of the session's event stream.
        initialized: The status of the ``notifications/initialized`` answer.
        later_lists: The status of a ``tools/list`` that follows the call.
        stream_body: The JSON body of the event stream's answer.
        initialize: The status of the ``initialize`` answer.

    Returns:
        The broker, and the methods that reached the server in order.
    """
    seen: list[str] = []
    streamed = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        """Answer one request; the call waits until the event stream got its answer."""
        if request.method != "POST":
            seen.append(request.method)
            streamed.set()
            return httpx.Response(stream if request.method == "GET" else 200, json=stream_body)
        body = json.loads(request.content)
        method = body["method"]
        seen.append(method)
        if method == "notifications/initialized":
            return httpx.Response(initialized)
        if method == "initialize" and initialize != 200:
            return httpx.Response(initialize)
        result: dict[str, Any] = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        if method == "initialize":
            result = {
                "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "answering", "version": "1"},
            }
        elif method == "tools/call":
            await asyncio.wait_for(streamed.wait(), 5)
            return call(body["id"])
        elif "tools/call" in seen and later_lists != 200:
            return httpx.Response(later_lists)
        answer = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        return httpx.Response(200, headers={"mcp-session-id": "s-1"}, json=answer)

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, token_source=lambda: "parent-only-secret"
    )
    return broker, seen


_CALL = {"name": "echo", "arguments": {"value": "x"}}


@pytest.mark.parametrize(
    ("servers", "expected"),
    [
        ({"stream": 401}, mcp_broker.McpNoAnswerError),
        ({"stream": 403}, mcp_broker.McpNoAnswerError),
        ({"call": lambda _id: httpx.Response(401)}, mcp_broker.McpEndpointAuthError),
        ({"stream": 401, "call": lambda _id: httpx.Response(403)}, mcp_broker.McpEndpointAuthError),
        ({"initialized": 401}, mcp_broker.McpEndpointAuthError),
        ({"initialize": 401}, mcp_broker.McpEndpointAuthError),
    ],
    ids=["stream-401", "stream-403", "call-401", "stream-and-call", "before-the-call", "initialize-401"],
)
def test_after_a_call_left_only_its_own_refusal_reads_as_a_refused_sign_in(
    monkeypatch: pytest.MonkeyPatch, servers: dict[str, Any], expected: type[Exception]
) -> None:
    """A 401 to another request of the session says nothing about a call that may have run."""
    page = {"call": lambda _id: httpx.Response(200, headers={"Content-Type": "text/html"}, text="<html></html>")}
    options: dict[str, Any] = {**page, **servers}
    broker, seen = _answering(monkeypatch, **options)
    # The SDK gives no answer for an HTML page, so the call waits for its read timeout.
    monkeypatch.setattr(mcp_broker, "RESPONSE_TIMEOUT_SECONDS", 2)
    # Without the roster the call is the first request of its own session.
    broker._tool_names = {"echo"}

    with pytest.raises(ValueError) as raised:
        broker._run_request("tools/call", _CALL)

    assert type(raised.value) is expected
    assert seen.count("tools/call") == (0 if servers.keys() & {"initialize", "initialized"} else 1)


@pytest.mark.parametrize(("initialized", "left"), [(500, False), (202, True)], ids=["handshake", "call"])
def test_a_failure_says_if_the_call_left(monkeypatch: pytest.MonkeyPatch, initialized: int, left: bool) -> None:
    """A server that fails at the handshake never got the call."""
    broker, seen = _answering(monkeypatch, lambda _id: httpx.Response(500), initialized=initialized)
    broker._tool_names = {"echo"}

    with pytest.raises(mcp_broker.McpNoAnswerError) as raised:
        broker._run_request("tools/call", _CALL)

    assert raised.value.sent is left
    assert ("tools/call" in seen) is left


def _tls_contexts(folder: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """Make a throwaway certificate for 127.0.0.1.

    Args:
        folder: Where the certificate and its key go.

    Returns:
        The server's context, and a client's context that trusts only it.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test server")])
    now = dt.datetime.now(dt.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    pem = folder / "server.pem"
    pem.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(pem)
    return server, ssl.create_default_context(cafile=str(pem))


def _read_method(connection: socket.socket) -> str:
    """Read one HTTP request from a socket.

    Args:
        connection: The accepted connection.

    Returns:
        The request's JSON-RPC method, or its HTTP method when it has no body.
    """
    with connection.makefile("rb") as reader:
        verb = reader.readline().split(b" ")[0].decode()
        length = 0
        while (line := reader.readline().strip()) != b"":
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        return json.loads(reader.read(length))["method"] if length else verb


@pytest.fixture
def ending_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], tuple[str, list[str]]]]:
    """Start a real server that finishes the handshake and then fails the tool call in a chosen way."""
    listener = socket.create_server(("127.0.0.1", 0))
    released = threading.Event()
    threads: list[threading.Thread] = []

    def start(ending: str) -> tuple[str, list[str]]:
        """Serve one session.

        Args:
            ending: How the server fails the call.

        Returns:
            The server's url, and the methods that it read in order.
        """
        tls = ending.startswith("tls")
        port = listener.getsockname()[1]
        seen: list[str] = []
        server, client = _tls_contexts(tmp_path) if tls else (None, None)
        if client is not None:
            original = httpx.AsyncHTTPTransport
            monkeypatch.setattr(
                mcp_broker.httpx, "AsyncHTTPTransport", lambda **options: original(verify=client, **options)
            )

        def serve() -> None:
            """Answer the handshake, then end the call."""
            for step in ("initialize", "notifications/initialized", "tools/call"):
                connection = listener.accept()[0]
                if step == "tools/call" and tls:
                    if ending == "tls-stalled":
                        released.wait(20)
                    connection.close()
                    return
                if server is not None:
                    connection = server.wrap_socket(connection, server_side=True)
                seen.append(_read_method(connection))
                if step == "tools/call":
                    if ending == "unanswered":
                        released.wait(20)
                    connection.close()
                    return
                if step == "notifications/initialized" and ending == "refused":
                    listener.close()
                result = {
                    "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ending", "version": "1"},
                }
                body = json.dumps({"jsonrpc": "2.0", "id": 0, "result": result}) if step == "initialize" else ""
                connection.sendall(
                    f"HTTP/1.1 {200 if body else 202} OK\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                    f"{body}".encode()
                )
                connection.close()
                if step == "notifications/initialized" and ending == "refused":
                    return

        thread = threading.Thread(target=serve, daemon=True)
        threads.append(thread)
        thread.start()
        return f"http{'s' if tls else ''}://127.0.0.1:{port}/mcp", seen

    yield start
    released.set()
    for thread in threads:
        thread.join(5)
    listener.close()


@pytest.mark.parametrize(
    ("ending", "left"),
    [
        ("refused", False),
        ("tls-cut", False),
        ("tls-stalled", False),
        ("closed", True),
        ("unanswered", True),
    ],
)
def test_a_call_left_only_when_its_connection_was_ready(
    ending_server: Callable[[str], tuple[str, list[str]]], ending: str, left: bool
) -> None:
    """A failed connection proves that nothing ran, for the user's text and for the meter."""
    url, seen = ending_server(ending)
    broker = mcp_broker.McpToolsBroker(url, check_admission=lambda: None, allow_private=True)
    call = mcp_broker.ToolCall(
        lambda call: broker._run_request("tools/call", _CALL, call, expires=time.monotonic() + 2)
    )

    with pytest.raises(mcp_broker.McpNoAnswerError) as raised:
        call()

    assert seen == ["initialize", "notifications/initialized", *(["tools/call"] if left else [])]
    assert raised.value.sent is left
    assert call.sent is left


@pytest.mark.parametrize("hosted_proxy", [False, True], ids=["direct", "proxy"])
@pytest.mark.parametrize(
    ("stream", "tls"),
    [(401, False), (403, False), (401, True), (429, False)],
    ids=["401-refused", "403-refused", "401-tls", "busy-refused"],
)
def test_a_refused_stream_does_not_explain_a_failed_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: int, tls: bool, hosted_proxy: bool
) -> None:
    """The session's POST requests worked, so the user does not have to sign in again."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    port = listener.getsockname()[1]
    seen: list[str] = []
    server, client = _tls_contexts(tmp_path) if tls else (None, None)
    if client is not None:
        original = httpx.AsyncHTTPTransport
        monkeypatch.setattr(
            mcp_broker.httpx, "AsyncHTTPTransport", lambda **options: original(verify=client, **options)
        )

    def read() -> tuple[str, socket.socket]:
        """Accept one connection and read its request."""
        connection = listener.accept()[0]
        connection.settimeout(10)
        if server is not None:
            connection = server.wrap_socket(connection, server_side=True)
        seen.append(_read_method(connection))
        return seen[-1], connection

    def answer(connection: socket.socket, status: int, body: str = "") -> None:
        """Answer one request, and wait until the client closed the connection."""
        connection.sendall(
            f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nmcp-session-id: s-1\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode()
        )
        with contextlib.suppress(OSError):
            connection.recv(1)
        connection.close()

    def serve() -> None:
        """Answer the handshake and the stream, then fail the call's connection."""
        result = {
            "protocolVersion": types.LATEST_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "refusing", "version": "1"},
        }
        answer(read()[1], 200, json.dumps({"jsonrpc": "2.0", "id": 0, "result": result}))
        opened = dict([read(), read()])
        busy = {"code": -32004, "message": "Busy.", "data": {"skynet_origin": "not_sent"}}
        # The stream's refusal arrives before the call starts.
        answer(opened["GET"], stream, json.dumps({"jsonrpc": "2.0", "id": None, "error": busy}))
        if not tls:
            listener.close()
        answer(opened["notifications/initialized"], 202)
        if tls:
            listener.accept()[0].close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    broker = mcp_broker.McpToolsBroker(
        f"http{'s' if tls else ''}://127.0.0.1:{port}/mcp",
        check_admission=lambda: None,
        allow_private=True,
        token_source=lambda: "parent-only-secret",
    )
    broker.hosted_proxy = hosted_proxy

    with pytest.raises(ValueError) as raised:
        broker._run_request("tools/call", _CALL)
    thread.join(15)
    listener.close()

    assert not thread.is_alive()
    assert sorted(seen) == ["GET", "initialize", "notifications/initialized"]
    assert type(raised.value) is mcp_broker.McpNoAnswerError
    assert raised.value.sent is False


def test_nothing_after_a_call_can_lose_its_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """The broker sends no request that could fail between the tool's result and the caller."""
    result = {"content": [{"type": "text", "text": "created"}], "isError": False}
    broker, seen = _answering(
        monkeypatch,
        lambda identity: httpx.Response(200, json={"jsonrpc": "2.0", "id": identity, "result": result}),
        later_lists=401,
    )
    broker._tool_names = {"echo"}

    assert broker._run_request("tools/call", _CALL)["content"][0]["text"] == "created"
    assert "tools/list" not in seen


@pytest.mark.parametrize(
    ("message", "words"),
    [
        ("field title is required", "field title is required"),
        ("bad token parent-only-secret", "bad token [REDACTED]"),
        ("bad token parent-only\u200b-secret", "bad token [REDACTED]"),
        ("sent Authorization: Bearer abcdef123456 here", "sent Authorization: Bearer [REDACTED] here"),
        ("mac skyl_at_abc-DEF_1", "mac [REDACTED]"),
        ('a "quoted"\n\tline\u202e end\x00', "a 'quoted' line end"),
        ("x" * 400, "x" * 300 + "…"),
    ],
    ids=["plain", "token", "split-token", "bearer", "desktop-token", "control", "long"],
)
def test_a_server_error_keeps_its_own_safe_words(monkeypatch: pytest.MonkeyPatch, message: str, words: str) -> None:
    """The caller reads why the server refused, with no credential and no hidden character."""
    error = {"code": -32602, "message": message}
    broker, _ = _answering(
        monkeypatch, lambda identity: httpx.Response(200, json={"jsonrpc": "2.0", "id": identity, "error": error})
    )

    with pytest.raises(mcp_broker.McpServerError) as raised:
        broker._run_request("tools/call", _CALL)

    assert raised.value.words == words
    assert str(raised.value).split("\n")[1:] == [words]


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (408, "Timed out while waiting for response to CallToolRequest. Waited 1.0 seconds."),
        (32600, "Session terminated"),
        (-32000, "Connection closed"),
        (-32602, " \u200b"),
    ],
    ids=["timeout", "gone", "closed", "blank"],
)
def test_an_error_that_the_server_did_not_word_is_no_answer(code: int, message: str) -> None:
    """The SDK's own errors are never quoted as the server's words."""
    assert mcp_broker.server_words(McpError(types.ErrorData(code=code, message=message)), ()) == ""


@pytest.mark.parametrize("origin", ["not_sent", "no_answer"])
def test_a_server_cannot_forge_the_proxys_origin_mark(monkeypatch: pytest.MonkeyPatch, origin: str) -> None:
    """Only a broker to the hosted proxy reads the mark, so a server's error stays the server's."""
    error = {"code": -32603, "message": "nothing happened", "data": {"skynet_origin": origin}}
    broker, _ = _answering(
        monkeypatch, lambda identity: httpx.Response(200, json={"jsonrpc": "2.0", "id": identity, "error": error})
    )

    with pytest.raises(mcp_broker.McpServerError) as raised:
        broker._run_request("tools/call", _CALL)

    assert raised.value.words == "nothing happened"


def test_a_mark_on_another_request_says_nothing_about_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The proxy was too busy for the event stream, but the call left and got no readable answer."""
    busy = {"jsonrpc": "2.0", "id": None, "error": {"code": -32004, "message": "Busy.", "data": {}}}
    busy["error"]["data"] = {"skynet_origin": "not_sent"}
    broker, _ = _answering(monkeypatch, lambda identity: httpx.Response(502), stream=429, stream_body=busy)
    broker.hosted_proxy = True

    with pytest.raises(mcp_broker.McpNoAnswerError) as raised:
        broker._run_request("tools/call", _CALL)

    assert raised.value.sent


def test_a_tool_call_shares_one_deadline_with_its_roster_listing(
    remote: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop a tools/call at one total deadline when its roster listing used part of it."""
    original_list = mcp_broker.ClientSession.list_tools
    now = [1000.0]

    async def slow_list(self: Any) -> Any:
        """List the tools, and let the whole deadline pass on the broker's clock."""
        result = await original_list(self)
        now[0] += 60.0
        return result

    monkeypatch.setattr(mcp_broker.ClientSession, "list_tools", slow_list)
    monkeypatch.setattr(mcp_broker, "time", SimpleNamespace(monotonic=lambda: now[0]))
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None, deadline_seconds=60.0)

    with pytest.raises(ValueError, match="could not complete the tool request") as raised:
        broker.dispatch(_rpc("tools/call", {"name": "echo", "arguments": {"value": "late"}}))

    # The call's own session would fit in a deadline of its own; only a shared clock stops the pair.
    assert isinstance(raised.value.__cause__, TimeoutError)
    methods = [json.loads(request.content)["method"] for request in remote if request.method == "POST"]
    assert "tools/list" in methods
    assert "tools/call" not in methods


@pytest.mark.parametrize("deadline", [None, 0.5])
def test_a_slow_session_stops_only_at_an_opted_in_deadline(
    monkeypatch: pytest.MonkeyPatch, deadline: float | None
) -> None:
    """Finish a slow multi-step session without a deadline, and stop it with one.

    A run tool call through the model gateway sets no deadline, so it can
    stream progress for longer; the hosted proxy sets one.
    """

    async def slow(request: httpx.Request) -> httpx.Response:
        """Answer each step a little under the deadline, so only their sum passes it."""
        body = json.loads(request.content)
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        await asyncio.sleep(0.3)
        result = {
            "protocolVersion": types.LATEST_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "slow", "version": "1"},
        }
        if body["method"] == "tools/list":
            result = {"tools": []}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(slow))
    broker = mcp_broker.McpToolsBroker(
        "https://tools.example/mcp", check_admission=lambda: None, timeout_seconds=0.5, deadline_seconds=deadline
    )

    if deadline is None:
        assert json.loads(broker.dispatch(_rpc("tools/list")).body)["result"] == {"tools": []}
        return
    with pytest.raises(ValueError, match="could not complete the tool request") as raised:
        broker.dispatch(_rpc("tools/list"))

    assert isinstance(raised.value.__cause__, TimeoutError)


def _session_server(monkeypatch: pytest.MonkeyPatch, stall: set[str]) -> list[str]:
    """Serve MCP with an ``mcp-session-id``, and stall the chosen methods and the DELETE.

    Args:
        monkeypatch: Pytest monkeypatch.
        stall: The JSON-RPC methods that never answer in time.

    Returns:
        The HTTP methods and JSON-RPC methods that reached the server, in order.
    """
    seen: list[str] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        """Answer with a session id, and wait far past any deadline for a stalled step."""
        if request.method == "DELETE":
            seen.append(f"DELETE {request.headers.get('mcp-session-id')}")
            await asyncio.sleep(30)
            return httpx.Response(200)
        method = json.loads(request.content)["method"]
        seen.append(method)
        if method == "notifications/initialized":
            return httpx.Response(202, headers={"mcp-session-id": "s-1"})
        if method in stall:
            await asyncio.sleep(30)
        result: dict[str, Any] = {"tools": []}
        if method == "initialize":
            result = {
                "protocolVersion": types.LATEST_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "session", "version": "1"},
            }
        identity = json.loads(request.content)["id"]
        body = {"jsonrpc": "2.0", "id": identity, "result": result}
        return httpx.Response(200, headers={"mcp-session-id": "s-1"}, json=body)

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    return seen


def test_a_stalled_session_sends_no_delete_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return at the deadline when tools/list stalls, with no slow session DELETE after it."""
    seen = _session_server(monkeypatch, {"tools/list"})
    # A DELETE after the deadline would wait this long, so the bound below leaves room for a loaded machine.
    monkeypatch.setattr(mcp_broker, "_END_SESSION_SECONDS", 20.0)
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None, deadline_seconds=0.5)

    started = time.monotonic()
    with pytest.raises(ValueError, match="could not complete the tool request"):
        broker.dispatch(_rpc("tools/list"))

    assert time.monotonic() - started < 10
    assert not any(step.startswith("DELETE") for step in seen)


def test_a_finished_session_ends_with_a_capped_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """End the server's session after a success, and stop waiting for a slow DELETE answer."""
    seen = _session_server(monkeypatch, set())
    monkeypatch.setattr(mcp_broker, "_END_SESSION_SECONDS", 0.2)
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None, deadline_seconds=30)

    started = time.monotonic()
    listing = json.loads(broker.dispatch(_rpc("tools/list")).body)

    # The server holds the DELETE for 30 s.
    assert time.monotonic() - started < 10
    assert listing["result"]["tools"] == []
    assert seen[-1] == "DELETE s-1"


def test_a_stream_without_a_result_ends_on_the_run_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """End a run tool call whose SSE answer never brings a result, with no total deadline."""

    async def silent() -> Any:
        """Send one SSE comment, then nothing for far longer than the answer wait."""
        yield b": ping\n\n"
        await asyncio.sleep(30)

    def respond(request: httpx.Request) -> httpx.Response:
        """Answer the handshake, and give tools/list an SSE stream with no result."""
        body = json.loads(request.content)
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "tools/list":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=silent())
        result = {
            "protocolVersion": types.LATEST_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "silent", "version": "1"},
        }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    monkeypatch.setattr(
        mcp_broker.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))],
    )
    monkeypatch.setattr(mcp_broker.httpx, "AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(respond))
    monkeypatch.setattr(mcp_broker, "RESPONSE_TIMEOUT_SECONDS", 0.3)
    broker = mcp_broker.McpToolsBroker("https://tools.example/mcp", check_admission=lambda: None)

    started = time.monotonic()
    with pytest.raises(ValueError, match="could not complete the tool request"):
        broker.dispatch(_rpc("tools/list"))

    assert broker.deadline_seconds is None
    # The server holds the stream for 30 s.
    assert time.monotonic() - started < 10
