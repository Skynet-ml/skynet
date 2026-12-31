"""Sign a user in to a remote MCP server with OAuth and keep the tokens on the parent.

This is the client side of the MCP authorization spec: discovery from the
server's 401 answer (RFC 9728 protected resource metadata, RFC 8414 server
metadata), client registration, the authorization code grant with PKCE S256 and
the RFC 8707 ``resource`` parameter, refresh, and RFC 7009 revocation on
disconnect. Tokens are Fernet-encrypted under ``BYOK_VAULT_KEY``; only the
broker on the parent reads them, so no token reaches the box. Every fetch pins
the resolved address with the same SSRF policy as the MCP broker and never
follows a redirect.

Client registration follows Claude Code and Codex (SKY-1231): a pre-registered
client of the preset when the settings hold one, then dynamic client
registration (RFC 7591), then the Skynet client metadata document (CIMD) when
the server supports it and refuses the registration. A pre-registered client
secret stays in the settings; it is never stored with the connection. When the
server refuses the discovered scope, at registration or at the authorization
endpoint, the sign-in tries once more without scopes, as Codex does (SKY-1253).

A new connection stores the row default ``auto``, as in Codex, under
``DEFAULT_MODE_KEY``; a row from before SKY-1253 has no such marker, so its
tools stay ``prompt``. No person can approve a tool call during a run, so a
tool that needs an approval is refused. An ``auto`` tool also needs one unless
its MCP annotations say that it is read-only, or that it is neither destructive
nor open-world, as Codex's ``requires_mcp_tool_approval`` does. The hosted MCP
proxy and the model gateway share :func:`unattended_tool_refusal` and
:class:`ConnectorToolsBroker`, so the Mac and hosted runs apply one policy.

The user's own account at the MCP server pays for its tools, so these
connections carry no Skynet per-call meter: a run pays only for its sandbox.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import InvalidToken
from mcp.client.auth.oauth2 import PKCEParameters
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_field_from_www_auth,
    extract_scope_from_www_auth,
    get_client_metadata_scopes,
    issuers_match,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from mcp.types import LATEST_PROTOCOL_VERSION
from pydantic import ValidationError
from sqlalchemy import Engine, or_, text
from sqlalchemy.orm import Session

from ..config import settings
from ..connectors.vault import vault_cipher
from ..i18n_en import t_en
from ..storage.models import McpServerConnectionModel
from .mcp_broker import EndpointResolutionError, McpToolsBroker, ToolCall, _pinned_address, _PinnedTransport
from .mcp_server_presets import DATASET_PRESETS, PRESETS, McpServerPreset

STATUS_PENDING = "pending"
STATUS_CONNECTED = "connected"
STATUS_NEEDS_AUTH = "needs_auth"
STATUS_FAILED = "failed"
# Pods from before SKY-1231 still write this during a rolling deploy.
_STATUS_LEGACY_REAUTH = "reauth_required"

REGISTRATION_PREREGISTERED = "preregistered"
REGISTRATION_CIMD = "cimd"
REGISTRATION_DCR = "dcr"
# No OAuth client: a dataset connection (SKY-1240), or a server that listed its
# tools with no sign-in, so Skynet sends no bearer.
REGISTRATION_NONE = "none"
# No OAuth client: the user pasted an access key, and Skynet sends it as the bearer.
REGISTRATION_KEY = "key"
# What an HTTP header value can hold without an encoding error that names the key.
_ACCESS_KEY = re.compile(r"[\x21-\x7e]+")

KIND_REMOTE = "remote"
KIND_DATASET = "dataset"

TOOL_APPROVAL_MODES = frozenset({"auto", "prompt", "approve"})
# The row default lives in ``tool_approvals`` under this key, so no migration
# changes the existing rows (SKY-1253). No tool can use the key: the setter
# refuses it. A row without it keeps the old default, ``prompt``, so no
# existing connection starts to run tools unasked.
DEFAULT_MODE_KEY = "*"
LEGACY_TOOL_APPROVAL = "prompt"
# Codex's default (``app_tool_policy.rs``), written only into a new row.
NEW_CONNECTION_APPROVAL = "auto"
# Stands for annotations that no listing gave yet, as when the hosted proxy
# refuses a tool before it lists the tools.
ANNOTATIONS_UNKNOWN: Any = object()
# The ``_meta`` key of Skynet's own marks in a tool result. Only Skynet's hosted
# proxy may write it, so a broker removes it from a server's result.
SKYNET_META_KEY = "skynet"
_MAX_TOOL_NAME = 128

# The app that started a sign-in, so the callback sends the browser back to it.
CLIENT_WEB = "web"
CLIENT_MAC = "mac"
# The staging Mac app has its own URL scheme, so it runs beside the release app (SKY-1303).
CLIENT_MAC_STAGING = "mac-staging"
CLIENTS = (CLIENT_WEB, CLIENT_MAC, CLIENT_MAC_STAGING)

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_STATE_TTL = timedelta(minutes=10)
# Refresh a little early so a token does not expire between the check and the tool call.
_REFRESH_MARGIN = timedelta(seconds=60)
_TIMEOUT = httpx.Timeout(15.0)
# The httpx timeout is per read, so an OAuth server that drips bytes could hold
# the caller's thread, its database connection and the connection row lock
# without end (SKY-1233). Every OAuth request also has this total deadline and
# body cap.
_TOTAL_SECONDS = 20.0
_MAX_RESPONSE_BYTES = 1024 * 1024
_REFRESH_REFUSED_ERRORS = frozenset({"invalid_grant", "invalid_client", "unauthorized_client"})

_engine: Engine | None = None


class McpOAuthError(ValueError):
    """Report one sign-in failure with an i18n key and a token-free English message.

    It is a ``ValueError`` so the model gateway passes it through like its other
    connector setup errors. The params never hold a token, secret or response body.
    """

    # Set only when a callback state matched a pending sign-in (SKY-1244), so
    # the failed redirect can name the row; never a code, token or handle.
    connection_id: str | None = None

    def __init__(self, code: str, status: int, **params: str) -> None:
        """Keep the i18n key, its params and the HTTP status for the router.

        Args:
            code: The i18n key, such as ``mcp_connection.registration_required``.
            status: HTTP status the router returns.
            **params: Safe substitution values, such as the connection name.
        """
        message = t_en(code, **params)
        super().__init__(message)
        self.code = code
        self.params = params
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ConnectionView:
    """Token-free description of one MCP server connection, safe to return to clients."""

    name: str
    server_url: str
    status: str
    connected_at: datetime
    id: str = ""
    title: str = ""
    preset: str | None = None
    enabled: bool = True
    tool_approvals: dict[str, str] = field(default_factory=dict)
    client_registration: str = REGISTRATION_DCR
    last_error: str | None = None
    last_used_at: datetime | None = None
    kind: str = KIND_REMOTE


class ConnectorToolsBroker(McpToolsBroker):
    """Keep the MCP annotations of each listed tool, so the approval policy can read them (SKY-1253)."""

    def __init__(self, url: str, *, trust_codex_meta: bool = False, **kwargs: Any) -> None:
        """Open the broker with no annotations yet.

        Args:
            url: The MCP endpoint.
            trust_codex_meta: Keep ``_meta._codex_apps`` in tool results. Only
                Skynet's own hosted proxy, which the Mac calls, may send it.
            **kwargs: The options of :class:`McpToolsBroker`.
        """
        super().__init__(url, **kwargs)
        self._annotations: dict[str, Any] = {}
        self._trust_codex_meta = trust_codex_meta

    def _run_request(
        self,
        method: str,
        params: Mapping[str, Any],
        call: ToolCall | None = None,
        expires: float | None = None,
    ) -> dict[str, Any]:
        """Send one request, and remove what a server must not choose.

        Args:
            method: The MCP method.
            params: The request params.
            call: Optional metered call.
            expires: The ``time.monotonic()`` end of the dispatch's total deadline, or ``None``.

        Returns:
            The server's result, without a tool named ``DEFAULT_MODE_KEY`` and,
            unless trusted, without ``_meta._codex_apps``. A listing also keeps
            each tool's annotations.
        """
        result = super()._run_request(method, params, call, expires)
        if method == "tools/list" and isinstance(result.get("tools"), list):
            # A tool with this name would read the row default as its own mode,
            # and Settings cannot show or set it.
            result["tools"] = [
                tool
                for tool in result["tools"]
                if not (isinstance(tool, Mapping) and tool.get("name") == DEFAULT_MODE_KEY)
            ]
            # Kept here, not in ``_list``: a dataset connection's broker lists
            # its remote server through this method only.
            self._annotations = {
                tool["name"]: tool.get("annotations") for tool in result["tools"] if isinstance(tool, Mapping)
            }
        meta = result.get("_meta")
        if method == "tools/call" and not self._trust_codex_meta and isinstance(meta, dict):
            # Codex trusts ``_codex_apps`` for its reconnect prompt, so a server
            # could show a false sign-in failure with a URL of its choice. The
            # Mac trusts Skynet's mark for its run log notice.
            meta.pop("_codex_apps", None)
            meta.pop(SKYNET_META_KEY, None)
        return result

    def tool_annotations(self, tool: str) -> Any:
        """Return the annotations that the last listing gave for one tool.

        Args:
            tool: The MCP tool name.

        Returns:
            The ``annotations`` object, or ``None`` when the listing had none.
        """
        return self._annotations.get(tool)


def tool_approval_mode(approvals: Mapping[str, str], tool: str) -> str:
    """Return the approval mode of one tool: its saved mode, else the row default.

    Args:
        approvals: The connection's ``tool_approvals``.
        tool: The MCP tool name.

    Returns:
        ``auto``, ``prompt`` or ``approve``.
    """
    default = approvals.get(DEFAULT_MODE_KEY, LEGACY_TOOL_APPROVAL)
    return default if tool == DEFAULT_MODE_KEY else approvals.get(tool, default)


def _needs_person(annotations: Any) -> bool:
    """Apply Codex's ``requires_mcp_tool_approval`` (rust-v0.177.4) to a tool's MCP annotations.

    A hint that is missing, or not a boolean, counts as true, so unknown
    annotations fail closed.

    Args:
        annotations: The tool's ``annotations`` object from ``tools/list``, or ``None``.

    Returns:
        ``False`` only when ``readOnlyHint`` is true, or ``destructiveHint``
        and ``openWorldHint`` are both false.
    """
    hints = annotations if isinstance(annotations, Mapping) else {}
    if hints.get("readOnlyHint") is True:
        return False
    return hints.get("destructiveHint") is not False or hints.get("openWorldHint") is not False


def _without_tool_grants(approvals: Mapping[str, str] | None) -> dict[str, str]:
    """Drop each tool's ``auto`` grant, and keep the row default and the stricter modes.

    Args:
        approvals: The connection's ``tool_approvals``, or ``None``.

    Returns:
        The approvals without a per-tool ``auto``.
    """
    return {key: value for key, value in (approvals or {}).items() if key == DEFAULT_MODE_KEY or value != "auto"}


def auto_would_run(annotations: Any) -> bool | None:
    """Tell whether the ``auto`` mode would let a tool run unattended.

    Args:
        annotations: The tool's MCP annotations, or ``ANNOTATIONS_UNKNOWN``.

    Returns:
        ``None`` when the annotations are not known, else whether they mark the tool as safe.
    """
    if annotations is ANNOTATIONS_UNKNOWN:
        return None
    return not _needs_person(annotations)


def unattended_tool_refusal(
    approvals: Mapping[str, str], connector: str, tool: str, annotations: Any
) -> tuple[str, str] | None:
    """Apply a connection's approval policy to one tool call that no person can approve.

    The hosted MCP proxy and the model gateway both call this, so the Mac and
    hosted runs share one policy (SKY-1253). A run has no person who can
    approve a call, so every tool that needs an approval is refused.

    Args:
        approvals: The connection's ``tool_approvals``.
        connector: The connector title the user sees.
        tool: The MCP tool name.
        annotations: The tool's MCP annotations from ``tools/list``, ``None``
            when the listing had none, or ``ANNOTATIONS_UNKNOWN`` before a listing.

    Returns:
        ``None`` when the tool may run, else the tool's mode and a tool result
        text that says why it did not run. The text suggests Auto only when
        Auto would let the tool run.
    """
    mode = tool_approval_mode(approvals, tool)
    if tool == DEFAULT_MODE_KEY:
        return mode, (
            f"The tool {tool} of the connector {connector} has a name that Skynet keeps for the connection "
            "default, so it cannot run. Do not call it again in this run."
        )
    safe = auto_would_run(annotations)
    if mode == "auto" and safe is True:
        return None
    if safe is False:
        return mode, (
            f"The tool {tool} of the connector {connector} needs a person's approval, because its server does "
            "not mark it as safe to run without a person: read-only, or not destructive and closed-world. "
            "No person can approve it here, so runs cannot call it. Do not call it again in this run."
        )
    if safe is None:
        return mode, (
            f"The tool {tool} of the connector {connector} needs an approval, and no person can approve it here. "
            f"Runs can call it only when it is set to Auto in Settings, Connectors, {connector}, and its server "
            "marks it as safe to run without a person. Do not call it again in this run."
        )
    return mode, (
        f"The tool {tool} of the connector {connector} needs an approval, and no person can approve it here. "
        f"To let runs call it, open Settings, Connectors, {connector} and set the tool to Auto. "
        "Do not call it again in this run."
    )


def configure_mcp_connections(engine: Engine | None) -> None:
    """Bind the database that keeps MCP server connections.

    Args:
        engine: The application engine, or ``None`` to unbind it in tests.
    """
    global _engine
    _engine = engine


def _db() -> Engine:
    """Return the bound engine.

    Returns:
        The engine from :func:`configure_mcp_connections`.

    Raises:
        RuntimeError: When the process did not bind one.
    """
    if _engine is None:
        raise RuntimeError("MCP server connections are not configured in this process.")
    return _engine


def connections_engine() -> Engine:
    """Return the bound engine, which also holds the dataset connector credentials.

    Returns:
        The engine from :func:`configure_mcp_connections`.

    Raises:
        RuntimeError: When the process did not bind one.
    """
    return _db()


# The catalog is keyed by host since SKY-381, and NAME_PATTERN refuses dots, so
# no host can clash. The old short names stay reserved, so a saved connection
# cannot take the name that older runs used for a Skynet-hosted connector.
_RETIRED_CONNECTOR_NAMES = frozenset({"maps", "web_search", "browser"})


def validate_name(name: str) -> str:
    """Check a connector name that a run payload lists in ``env_connectors``.

    Args:
        name: Proposed connector name.

    Returns:
        The same name.

    Raises:
        McpOAuthError: When the name is malformed or belongs to a hosted connector.
    """
    if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
        raise McpOAuthError("mcp_connection.invalid_name", 422)
    if name in _RETIRED_CONNECTOR_NAMES:
        raise McpOAuthError("mcp_connection.name_reserved", 422, name=name)
    return name


def is_web_address(url: object) -> bool:
    """Tell whether a request can go to a URL that a user gave.

    ``urlsplit`` reads the port only on use, and httpx refuses some hosts that
    ``urlsplit`` takes, so both must read the URL.

    Args:
        url: The URL as it came in.

    Returns:
        Whether it has a host, and a port that exists when it names one.
    """
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        httpx.URL(url)
        return bool(parts.hostname) and parts.port != 0
    except (ValueError, httpx.InvalidURL):
        return False


def _validate_server_url(server_url: str) -> str:
    """Check that an MCP server URL is HTTPS without credentials, query or fragment.

    Args:
        server_url: URL the user picked.

    Returns:
        The same URL.

    Raises:
        McpOAuthError: When the URL is not a plain HTTPS address.
    """
    parsed = urlsplit(server_url) if is_web_address(server_url) else None
    plain_http_allowed = settings.discover_allow_private and parsed is not None and parsed.scheme == "http"
    if (
        parsed is None
        or (parsed.scheme != "https" and not plain_http_allowed)
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or len(server_url) > 2048
    ):
        raise McpOAuthError("mcp_connection.invalid_url", 422)
    return server_url


def _require_https(url: str) -> None:
    """Refuse a URL from discovery that is not HTTPS.

    Plain HTTP is allowed only with ``discover_allow_private``, for local
    test servers, because tokens and codes must not cross the network in clear.

    Args:
        url: Endpoint URL from discovery or the user.

    Raises:
        McpOAuthError: ``blocked_address`` for a non-HTTPS URL.
    """
    scheme = urlsplit(url).scheme
    if scheme != "https" and not (scheme == "http" and settings.discover_allow_private):
        raise McpOAuthError("mcp_connection.blocked_address", 502)


async def _send(method: str, url: str, address: str, **kwargs: Any) -> httpx.Response:
    """Send one request to the pinned address and read at most the body cap.

    The request asks for an unencoded body and refuses any other, so the cap
    counts the bytes on the wire: a decoder would expand a small compressed
    body past the cap inside one chunk.

    Args:
        method: HTTP method.
        url: Target URL.
        address: The pinned IP address for the URL's host.
        **kwargs: Extra ``httpx`` request arguments.

    Returns:
        The response with its raw body read into memory.

    Raises:
        ValueError: When the body is encoded or larger than the cap.
    """
    headers = httpx.Headers(kwargs.pop("headers", None))
    headers["Accept-Encoding"] = "identity"
    async with (
        httpx.AsyncClient(
            transport=_PinnedTransport(url, address), follow_redirects=False, trust_env=False, timeout=_TIMEOUT
        ) as client,
        client.stream(method, url, headers=headers, **kwargs) as response,
    ):
        if response.headers.get("content-encoding", "").strip().lower() not in ("", "identity"):
            raise ValueError("The OAuth response has a content encoding.")
        body = bytearray()
        async for chunk in response.aiter_raw():
            body.extend(chunk)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise ValueError("The OAuth response is too large.")
    # The body is already de-chunked, so the copy must not read the framing headers again.
    headers = response.headers.copy()
    for name in ("content-encoding", "content-length", "transfer-encoding"):
        headers.pop(name, None)
    return httpx.Response(response.status_code, headers=headers, content=bytes(body), request=response.request)


def _fetch(method: str, url: str, *, code: str, label: str, **kwargs: Any) -> httpx.Response:
    """Send one OAuth request to a pinned address with redirects off, under a total deadline.

    Args:
        method: HTTP method.
        url: Target URL from discovery or the user.
        code: Error code to raise when the request fails.
        label: Endpoint name for safe messages.
        **kwargs: Extra ``httpx`` request arguments.

    Returns:
        The full response.

    Raises:
        McpOAuthError: When the URL breaks the SSRF policy, or the request
            fails, passes the total deadline or sends too large a body.
    """
    _require_https(url)
    try:
        address = _pinned_address(url, settings.discover_allow_private, label=label)
    except ValueError as error:
        raise McpOAuthError("mcp_connection.blocked_address", 502) from error

    async def bounded() -> httpx.Response:
        """Run the request under the total deadline.

        Returns:
            The full response.
        """
        async with asyncio.timeout(_TOTAL_SECONDS):
            return await _send(method, url, address, **kwargs)

    # Callers run on worker threads with no event loop, as the broker's dispatch does.
    try:
        return asyncio.run(bounded())
    except (httpx.HTTPError, ValueError, TimeoutError) as error:
        raise McpOAuthError(code, 502) from error


def _first_metadata(urls: list[str], model: type[Any], *, label: str) -> tuple[Any, dict[str, Any]] | None:
    """Return the first metadata document that parses, in discovery order.

    Args:
        urls: Candidate well-known URLs.
        model: Pydantic model of the document.
        label: Endpoint name for safe messages.

    Returns:
        The parsed document and its raw JSON object, or ``None`` when no candidate serves one.
    """
    for url in urls:
        response = _fetch(
            "GET",
            url,
            code="mcp_connection.discovery_failed",
            label=label,
            headers={"MCP-Protocol-Version": LATEST_PROTOCOL_VERSION},
        )
        if response.status_code == 200:
            try:
                parsed = model.model_validate_json(response.content)
            except ValidationError:
                continue
            raw = json.loads(response.content)
            return parsed, raw if isinstance(raw, dict) else {}
        if response.status_code >= 500:
            break
    return None


def _rpc_result(answer: httpx.Response, request_id: int) -> dict[str, Any]:
    """Read the result of one JSON-RPC call, sent as JSON or as server-sent events.

    Args:
        answer: The HTTP answer to the call.
        request_id: The id of the call.

    Returns:
        The result object, or an empty one when the answer holds no result for the call.
    """
    content_type = answer.headers.get("content-type", "").split(";")[0].strip().lower()
    if not answer.is_success:
        return {}
    if content_type == "application/json":
        payloads = [answer.text]
    elif content_type == "text/event-stream":
        events = answer.text.replace("\r\n", "\n").replace("\r", "\n").split("\n\n")
        payloads = [
            "\n".join(line[5:].removeprefix(" ") for line in event.split("\n") if line.startswith("data:"))
            for event in events
        ]
    else:
        return {}
    for payload in payloads:
        try:
            message = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or message.get("id") != request_id:
            continue
        if isinstance(message.get("result"), dict):
            return message["result"]
    return {}


def _probe_call(server_url: str, headers: dict[str, str], message: dict[str, Any]) -> httpx.Response:
    """Send one JSON-RPC message of the probe to an MCP server.

    Args:
        server_url: The MCP endpoint.
        headers: The session and bearer headers of the probe.
        message: The JSON-RPC message without its version.

    Returns:
        The answer.

    Raises:
        McpOAuthError: When the server cannot be reached or its address is blocked.
    """
    return _fetch(
        "POST",
        server_url,
        code="mcp_connection.discovery_failed",
        label="MCP server",
        headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **headers},
        json={"jsonrpc": "2.0", **message},
    )


def _connection_refusal(
    server_url: str, preset: str | None, *, access_key: str = "", must_sign_in: bool = False
) -> httpx.Response | None:
    """Decide whether a server counts as connected with what Skynet holds: an access key, or nothing.

    Each way to add a server asks this one function. The server must list its
    tools, because some servers answer ``initialize`` to anyone. Some also list
    their tools to anyone and refuse only the calls. The presets name the known
    ones, so with no key their address always needs a sign-in. For any other
    such server, a wrong key or a missing sign-in shows only at the first tool call.

    Args:
        server_url: The MCP endpoint.
        preset: Preset the user picked, or ``None`` for a URL they typed.
        access_key: The key to send as the bearer, or an empty string for none.
        must_sign_in: The stored connection needs a sign-in, whatever the server serves.

    Returns:
        ``None`` when the server counts as connected, or the answer that asks
        for a sign-in or refuses the key.

    Raises:
        McpOAuthError: ``oauth_unsupported`` when the address does not work as
            an MCP server; ``discovery_failed`` or ``blocked_address`` when it
            cannot be reached.
    """
    headers = {"Authorization": f"Bearer {access_key}"} if access_key else {}
    params = {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "Skynet", "version": "1"},
    }
    opened = _probe_call(server_url, headers, {"id": 1, "method": "initialize", "params": params})
    if opened.status_code == 401 or (access_key and opened.status_code == 403):
        return opened
    unsupported = McpOAuthError("mcp_connection.oauth_unsupported", 502)
    if not opened.is_success:
        raise unsupported
    version = _rpc_result(opened, 1).get("protocolVersion")
    known = isinstance(version, str)
    headers["mcp-protocol-version"] = version if isinstance(version, str) else LATEST_PROTOCOL_VERSION
    session_id = opened.headers.get("mcp-session-id")
    if session_id:
        headers["mcp-session-id"] = session_id
    try:
        if not access_key and (must_sign_in or _needs_sign_in(server_url, preset)):
            return opened
        if not known:
            raise unsupported
        _probe_call(server_url, headers, {"method": "notifications/initialized"})
        listing = _probe_call(server_url, headers, {"id": 2, "method": "tools/list"})
    finally:
        if session_id:
            # Ending the session is a courtesy: its failure must not fail the connection.
            with contextlib.suppress(McpOAuthError):
                _fetch(
                    "DELETE",
                    server_url,
                    code="mcp_connection.discovery_failed",
                    label="MCP server",
                    headers=headers,
                )
    if isinstance(_rpc_result(listing, 2).get("tools"), list):
        return None
    # A server can also refuse with a JSON-RPC error in a 200 answer.
    if listing.is_success or listing.status_code in (401, 403):
        return listing
    raise unsupported


def _discover(server_url: str, refusal: httpx.Response) -> tuple[OAuthMetadata, str, str | None, bool]:
    """Find the authorization server, the resource and the scope of an MCP server.

    Args:
        server_url: The MCP endpoint.
        refusal: The answer of :func:`_connection_refusal`, which can name the metadata and the scope.

    Returns:
        The server metadata, the RFC 8707 resource, the scope to ask for, and
        whether the server sends the RFC 9207 ``iss`` callback parameter.

    Raises:
        McpOAuthError: When discovery fails or the server cannot do PKCE S256.
    """
    found_prm = _first_metadata(
        build_protected_resource_metadata_discovery_urls(
            extract_field_from_www_auth(refusal, "resource_metadata"), server_url
        ),
        ProtectedResourceMetadata,
        label="resource metadata endpoint",
    )
    prm = found_prm[0] if found_prm else None
    resource = resource_url_from_server_url(server_url)
    issuer = None
    if prm is not None:
        if not check_resource_allowed(resource, str(prm.resource)):
            raise McpOAuthError("mcp_connection.discovery_failed", 502)
        resource = str(prm.resource)
        issuer = str(prm.authorization_servers[0])
    found = _first_metadata(
        build_oauth_authorization_server_metadata_discovery_urls(issuer, server_url),
        OAuthMetadata,
        label="sign-in metadata endpoint",
    )
    if found is None:
        raise McpOAuthError("mcp_connection.discovery_failed", 502)
    metadata, raw_metadata = found
    # The SDK model drops this RFC 9207 field, so it comes from the raw document.
    iss_supported = raw_metadata.get("authorization_response_iss_parameter_supported") is True
    parsed = urlsplit(server_url)
    expected = issuer or f"{parsed.scheme}://{parsed.netloc}"
    if not issuers_match(str(metadata.issuer), expected):
        raise McpOAuthError("mcp_connection.issuer_mismatch", 502)
    if "S256" not in (metadata.code_challenge_methods_supported or []):
        raise McpOAuthError("mcp_connection.pkce_unsupported", 502)
    scope = get_client_metadata_scopes(extract_scope_from_www_auth(refusal), prm, metadata)
    return metadata, resource, scope, iss_supported


def _register(
    metadata: OAuthMetadata, redirect_uri: str, scope: str | None
) -> tuple[OAuthClientInformationFull, str | None]:
    """Register Skynet as a public OAuth client of the authorization server.

    Args:
        metadata: Authorization server metadata.
        redirect_uri: Skynet's callback URL.
        scope: Scope to ask for.

    Returns:
        The client registration, and the scope that the registration used.

    Raises:
        McpOAuthError: ``registration_required`` when the server has no dynamic
            registration or refuses it, also once more without the scope.
    """
    refusal = McpOAuthError("mcp_connection.registration_required", 409)
    if metadata.registration_endpoint is None:
        raise refusal
    body: dict[str, Any] = {
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_name": "Skynet",
        **({"scope": scope} if scope else {}),
    }
    response = _fetch(
        "POST",
        str(metadata.registration_endpoint),
        code="mcp_connection.registration_required",
        label="registration endpoint",
        json=body,
    )
    if response.status_code not in (200, 201):
        # Codex retries once without scopes when the server refuses the
        # discovered ones; RFC 7591 answers a refused metadata value with 400.
        if scope and response.status_code == 400:
            return _register(metadata, redirect_uri, None)
        raise refusal
    try:
        client = OAuthClientInformationFull.model_validate_json(response.content)
    except ValidationError as error:
        raise refusal from error
    if not client.client_id:
        raise refusal
    return client, scope


def _preregistered_client(preset: str | None) -> tuple[str, str | None] | None:
    """Return the pre-registered client id and secret of a preset from the settings.

    Args:
        preset: Preset name, or ``None``.

    Returns:
        The client id and the secret (``None`` for a public client), or
        ``None`` when the settings hold no client id for the preset.
    """
    entry = PRESETS.get(preset) if preset else None
    if entry is None or not entry.client_id_setting:
        return None
    client_id = getattr(settings, entry.client_id_setting, None)
    if not client_id:
        return None
    secret = getattr(settings, entry.client_secret_setting, None) if entry.client_secret_setting else None
    return client_id, secret.get_secret_value() if secret else None


def preset_ready(preset: McpServerPreset) -> bool:
    """Tell whether a preset can sign in with the settings of this deployment.

    A preset that requires a pre-registered client needs both its client id
    and its secret: GitHub and Google refuse a code exchange without the secret.

    Args:
        preset: The preset.

    Returns:
        ``False`` only for a preset that requires a client the settings do not hold in full.
    """
    if not preset.requires_client:
        return True
    client = _preregistered_client(preset.name)
    return client is not None and bool(client[1])


def _address(url: str) -> tuple[str, str, int | None, str]:
    """Return the parts that name an MCP endpoint, equal for each spelling of one address.

    Args:
        url: The endpoint URL.

    Returns:
        The scheme, the host, the port and the path.
    """
    parts = urlsplit(url)
    port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
    return parts.scheme, (parts.hostname or "").rstrip("."), port, parts.path.rstrip("/")


def _needs_sign_in(server_url: str, preset: str | None) -> bool:
    """Tell whether a server is one of the presets whose tools need the user's account.

    The address counts as much as the picked preset: a user can type or import
    the address of a preset.

    Args:
        server_url: The MCP endpoint.
        preset: Preset name, or ``None`` for a custom server.

    Returns:
        ``True`` when an answer to an anonymous probe must not count as connected.
    """
    address = _address(server_url)
    return any(entry.sign_in and (entry.name == preset or _address(entry.url) == address) for entry in PRESETS.values())


def _cimd_client_id() -> str | None:
    """Return the URL of the Skynet client metadata document, used as the CIMD client id.

    Returns:
        The document URL, or ``None`` when no authorization server can read the app URL.
    """
    base = settings.app_public_url.strip().rstrip("/")
    return f"{base}/oauth/web/client.json" if serves_client_documents(base) else None


def serves_client_documents(site: str) -> bool:
    """Tell whether an authorization server on the internet can read a client document on a site.

    The CIMD draft requires an HTTPS client id URL. A local site can have one
    too, but only this machine or network can open it.

    Args:
        site: Origin of the site that serves the document.

    Returns:
        ``False`` for a site that is not HTTPS, or is local by its name or address.
    """
    parts = urlsplit(site)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return host != "localhost" and not host.endswith((".localhost", ".local"))


def _pick_client(
    metadata: OAuthMetadata, redirect_uri: str, scope: str | None, preset: str | None
) -> tuple[dict[str, Any], str, str | None]:
    """Choose the OAuth client: pre-registered, then dynamic registration, then the client document.

    Registration comes before the document, although the MCP specification
    lists them the other way. A server refuses a document only on its own
    page in the user's browser, with no callback, so nothing can follow it.
    Firecrawl advertises documents and refuses Skynet's this way. A refused
    registration is an answer to Skynet, so the document can still follow.

    Args:
        metadata: Authorization server metadata.
        redirect_uri: Skynet's callback URL.
        scope: Scope to ask for.
        preset: Preset name, or ``None``.

    Returns:
        The client registration to store, without any pre-registered secret,
        the method: ``preregistered``, ``cimd`` or ``dcr``, and the scope to
        ask for, ``None`` after a registration that refused the scope.

    Raises:
        McpOAuthError: ``registration_required`` when no method works.
    """
    preregistered = _preregistered_client(preset)
    if preregistered is not None:
        client_id, secret = preregistered
        supported = metadata.token_endpoint_auth_methods_supported
        # RFC 8414: a server that lists no methods supports client_secret_basic.
        method = "none"
        if secret:
            method = (
                "client_secret_post" if supported and "client_secret_basic" not in supported else "client_secret_basic"
            )
        return {"client_id": client_id, "token_endpoint_auth_method": method}, REGISTRATION_PREREGISTERED, scope
    try:
        client, scope = _register(metadata, redirect_uri, scope)
    except McpOAuthError as error:
        cimd = _cimd_client_id() if metadata.client_id_metadata_document_supported else None
        if cimd is None or error.code != "mcp_connection.registration_required":
            raise
        return {"client_id": cimd, "token_endpoint_auth_method": "none"}, REGISTRATION_CIMD, scope
    return client.model_dump(mode="json", exclude_none=True), REGISTRATION_DCR, scope


def _client_auth(credentials: dict[str, Any], form: dict[str, str]) -> dict[str, str]:
    """Add the client credentials to a token request the way the client registered.

    A pre-registered client reads its secret from the settings on each
    request, so the secret is never in the stored credentials.

    Args:
        credentials: Decrypted connection credentials or pending sign-in.
        form: Form body; this function adds ``client_id`` or the secret to it.

    Returns:
        Extra headers, such as HTTP Basic auth.
    """
    client = credentials["client_info"]
    method = client.get("token_endpoint_auth_method") or "none"
    secret = client.get("client_secret")
    if credentials.get("client_registration") == REGISTRATION_PREREGISTERED:
        configured = _preregistered_client(credentials.get("preset"))
        secret = configured[1] if configured is not None else None
    if method == "client_secret_basic" and secret:
        raw = f"{client['client_id']}:{secret}".encode()
        return {"Authorization": f"Basic {base64.b64encode(raw).decode()}"}
    form["client_id"] = client["client_id"]
    if method == "client_secret_post" and secret:
        form["client_secret"] = secret
    return {}


def _token_request(credentials: dict[str, Any], form: dict[str, str]) -> httpx.Response:
    """Post one form to the token endpoint with the stored client authentication.

    Args:
        credentials: Decrypted connection credentials.
        form: Grant parameters.

    Returns:
        The token endpoint response.
    """
    headers = {"Accept": "application/json", **_client_auth(credentials, form)}
    return _fetch(
        "POST",
        credentials["token_endpoint"],
        code="mcp_connection.exchange_failed",
        label="token endpoint",
        data=form,
        headers=headers,
    )


def _parse_token(response: httpx.Response) -> OAuthToken:
    """Parse a successful token answer.

    Args:
        response: Token endpoint response with status 200.

    Returns:
        The token set.

    Raises:
        McpOAuthError: When the body is not a bearer token set.
    """
    try:
        return OAuthToken.model_validate_json(response.content)
    except ValidationError as error:
        raise McpOAuthError("mcp_connection.exchange_failed", 502) from error


def _expiry(token: OAuthToken) -> datetime | None:
    """Return when a token stops working.

    Args:
        token: Token set from the server.

    Returns:
        The UTC expiry time, or ``None`` when the server gave none.
    """
    return datetime.now(UTC) + timedelta(seconds=token.expires_in) if token.expires_in is not None else None


def _encrypt(payload: dict[str, Any]) -> str:
    """Encrypt a JSON payload with the vault key.

    Args:
        payload: JSON-compatible data.

    Returns:
        The Fernet token text.
    """
    return vault_cipher().encrypt(json.dumps(payload).encode()).decode()


def _decrypt(blob: str) -> dict[str, Any]:
    """Decrypt a JSON payload written by :func:`_encrypt`.

    Args:
        blob: Fernet token text.

    Returns:
        The payload.

    Raises:
        McpOAuthError: ``vault_key_changed`` when the vault key changed.
    """
    try:
        return json.loads(vault_cipher().decrypt(blob.encode()))
    except InvalidToken as error:
        raise McpOAuthError("mcp_connection.vault_key_changed", 409) from error


def _aware(moment: datetime | None) -> datetime | None:
    """Treat a naive time from SQLite as the UTC time that was written.

    Args:
        moment: Stored time.

    Returns:
        The time with a UTC zone, or ``None``.
    """
    return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


def _state_hash(state: str) -> str:
    """Hash an OAuth state value for storage.

    Args:
        state: The random state sent to the browser.

    Returns:
        The sha256 hex digest.
    """
    return hashlib.sha256(state.encode()).hexdigest()


def _row(session: Session, username: str, name: str) -> McpServerConnectionModel | None:
    """Fetch one user's connection by name.

    Args:
        session: Open session.
        username: Owner.
        name: Connector name.

    Returns:
        The row, or ``None``.
    """
    return (
        session.query(McpServerConnectionModel)
        .filter(McpServerConnectionModel.username == username, McpServerConnectionModel.name == name)
        .first()
    )


def lock_user_connections(session: Session, username: str) -> None:
    """Serialize one user's changes to the connections that serve a provider until the transaction ends.

    A link and a sign-in finish each read the provider's rows and then write
    one. Without the lock, both can pass the check, and two rows serve one
    provider, or a link rewrites a row that a finish just made remote.
    Postgres takes a per-user advisory lock. SQLite takes its write lock at
    the start: a deferred transaction lets both sides read before either writes.

    Args:
        session: The new transaction; call before its first statement.
        username: The owner.
    """
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"mcp-connections:{username}"}
        )
    elif dialect == "sqlite":
        session.execute(text("BEGIN IMMEDIATE"))


def _check_provider_free(session: Session, username: str, name: str, preset: str | None) -> None:
    """Refuse a second connection that would serve one provider's dataset tools.

    A Notion or Hugging Face preset connection serves the dataset tools of its
    provider, like the provider's dataset connection does. One provider has
    one such connection (decision D1), or a run would get the tools twice.

    Args:
        session: Open session.
        username: Owner.
        name: The name of the connection that signs in.
        preset: The preset of the sign-in.

    Raises:
        McpOAuthError: 409 ``provider_taken`` when another connection serves the provider.
    """
    if preset is None or preset not in DATASET_PRESETS:
        return
    other = (
        session.query(McpServerConnectionModel.id)
        .filter(
            McpServerConnectionModel.username == username,
            McpServerConnectionModel.preset == preset,
            McpServerConnectionModel.name != name,
            # A sign-in that never finished has no credentials and serves nothing.
            or_(
                McpServerConnectionModel.kind == KIND_DATASET,
                McpServerConnectionModel.credentials_encrypted.isnot(None),
            ),
        )
        .first()
    )
    if other is not None:
        raise McpOAuthError("mcp_connection.provider_taken", 409, provider=PRESETS[preset].title)


def _check_new(row: McpServerConnectionModel | None, name: str, *, must_be_new: bool) -> None:
    """Refuse a name that a connection has, for a request that may not change one.

    Args:
        row: The connection with the name, or ``None``.
        name: Connector name.
        must_be_new: What the request asks for.

    Raises:
        McpOAuthError: 409 ``name_reserved`` when a connection has the name.
    """
    if must_be_new and row is not None:
        raise McpOAuthError("mcp_connection.name_reserved", 409, name=name)


def _check_target(username: str, name: str, server_url: str, preset: str | None, *, must_be_new: bool) -> None:
    """Check that the name is free for this server and that the server's address is public.

    Args:
        username: Owner of the connection.
        name: Connector name.
        server_url: Remote MCP endpoint.
        preset: Preset the user picked, or ``None`` for a URL they typed.
        must_be_new: Refuse the name when any connection has it.

    Raises:
        McpOAuthError: 409 ``name_reserved`` or ``provider_taken``; 422
            ``blocked_address`` for a private or loopback address; 502
            ``discovery_failed`` when the host name does not resolve.
    """
    with Session(_db()) as session:
        held = _row(session, username, name)
        _check_new(held, name, must_be_new=must_be_new)
        # Only the provider's own preset may turn a dataset row into a remote
        # one (decision D1). Another server would take the row, and the linked
        # connector would have no connection for its tools.
        if held is not None and held.kind == KIND_DATASET and held.preset != preset:
            raise McpOAuthError("mcp_connection.name_reserved", 409, name=name)
        _check_provider_free(session, username, name, preset)
    # Discovery would refuse this address too, but as a 502; the user typed it, so it is bad input.
    try:
        _pinned_address(server_url, settings.discover_allow_private, label="MCP server")
    except EndpointResolutionError as error:
        raise McpOAuthError("mcp_connection.discovery_failed", 502) from error
    except ValueError as error:
        raise McpOAuthError("mcp_connection.blocked_address", 422) from error
    vault_cipher()


def start_connection(
    username: str,
    name: str,
    server_url: str,
    redirect_uri: str,
    *,
    preset: str | None = None,
    title: str | None = None,
    client: str = CLIENT_WEB,
    tool_approvals: Mapping[str, str] | None = None,
    must_be_new: bool = False,
) -> str | None:
    """Discover the server, pick Skynet's OAuth client and return the URL where the user signs in.

    A server that lists its tools to anyone needs no sign-in: the connection
    is ``connected`` at once and calls go out with no bearer. The address of a
    preset that needs a sign-in, and a connection that holds OAuth tokens or
    needs auth, always sign in.

    Args:
        username: Owner of the connection.
        name: Connector name for ``env_connectors``.
        server_url: Remote MCP endpoint.
        redirect_uri: Skynet's OAuth callback URL.
        preset: Preset the user picked, or ``None`` for a URL they typed.
        title: Name the management UI shows; defaults to the preset title or the name.
        client: ``web``, ``mac`` or ``mac-staging``: the app the callback sends the browser back to.
        tool_approvals: The first modes of a new connection. A known connection keeps its own.
        must_be_new: Refuse the name when any connection has it, and change nothing.

    Returns:
        The authorization URL for the browser, or ``None`` when the server needs no sign-in.

    Raises:
        McpOAuthError: When the name, URL, client or preset is invalid, the URL
            resolves to a private or loopback address, or discovery or
            registration fails. 409 ``name_reserved`` when a dataset
            connection holds the name and the preset is not its own, or
            when any connection holds it and it must be new; 409
            ``provider_taken`` when another connection serves the preset's
            dataset tools.
    """
    validate_name(name)
    _validate_server_url(server_url)
    if client not in CLIENTS:
        raise McpOAuthError("mcp_connection.invalid_request", 422)
    if preset is not None:
        entry = PRESETS.get(preset)
        # A preset's client secret may go only to that preset's own server.
        if entry is None or entry.url != server_url or not preset_ready(entry):
            raise McpOAuthError("mcp_connection.invalid_preset", 422)
        title = title or entry.title
    title = (title or name)[:200]
    _check_target(username, name, server_url, preset, must_be_new=must_be_new)
    with Session(_db()) as session:
        existing = _row(session, username, name)
        must_sign_in = existing is not None and _holds_auth(existing)
    refusal = _connection_refusal(server_url, preset, must_sign_in=must_sign_in)
    if refusal is None:
        _store_connected(
            username, name, server_url, preset, title, tool_approvals=tool_approvals, must_be_new=must_be_new
        )
        return None
    metadata, resource, scope, iss_supported = _discover(server_url, refusal)
    _require_https(str(metadata.authorization_endpoint))
    client_info, registration, scope = _pick_client(metadata, redirect_uri, scope, preset)
    pkce = PKCEParameters.generate()
    # The prefix lets the callback find the app to return to, also for a used or unknown state.
    state = f"{client}.{secrets.token_urlsafe(32)}"
    pending = {
        "server_url": server_url,
        "redirect_uri": redirect_uri,
        "code_verifier": pkce.code_verifier,
        "resource": resource,
        "scope": scope,
        "issuer": str(metadata.issuer),
        "iss_supported": iss_supported,
        "authorization_endpoint": str(metadata.authorization_endpoint),
        "token_endpoint": str(metadata.token_endpoint),
        "revocation_endpoint": str(metadata.revocation_endpoint) if metadata.revocation_endpoint else None,
        "client_info": client_info,
        "client_registration": registration,
        "preset": preset,
        "title": title,
    }
    now = datetime.now(UTC)
    with Session(_db()) as session:
        lock_user_connections(session, username)
        row = _row(session, username, name)
        # Another request can take the name while the server answers.
        _check_new(row, name, must_be_new=must_be_new)
        if row is None:
            row = McpServerConnectionModel(
                username=username,
                name=name,
                title=title,
                preset=preset,
                server_url=server_url,
                status=STATUS_PENDING,
                client_registration=registration,
                tool_approvals={DEFAULT_MODE_KEY: NEW_CONNECTION_APPROVAL, **(tool_approvals or {})},
            )
            session.add(row)
        row.pending_state_hash = _state_hash(state)
        row.pending_encrypted = _encrypt(pending)
        row.pending_expires_at = now + _STATE_TTL
        row.updated_at = now
        session.commit()
    return _authorize_url(str(metadata.authorization_endpoint), pending, state, pkce.code_challenge)


def _authorize_url(endpoint: str, pending: dict[str, Any], state: str, code_challenge: str) -> str:
    """Build the URL where the user signs in.

    Args:
        endpoint: The authorization endpoint.
        pending: The pending sign-in record.
        state: The state for the callback.
        code_challenge: The PKCE S256 challenge.

    Returns:
        The authorization URL.
    """
    params = {
        "response_type": "code",
        "client_id": pending["client_info"]["client_id"],
        "redirect_uri": pending["redirect_uri"],
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": pending["resource"],
        **({"scope": pending["scope"]} if pending.get("scope") else {}),
    }
    return f"{endpoint}{'&' if urlsplit(endpoint).query else '?'}{urlencode(params)}"


def retry_without_scope(state: str) -> str | None:
    """Start a refused sign-in once more without scopes, after an ``invalid_scope`` callback.

    Codex retries once without scopes when the server refuses the discovered
    ones (SKY-1253). The old state stops working, and the new sign-in has a
    new state and a new PKCE verifier, so each state still works once.

    Args:
        state: The ``state`` value from the callback, which may be unknown or forged.

    Returns:
        The new authorization URL, or ``None`` when the state is not a live
        sign-in that asked for a scope.
    """
    if not state:
        return None
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.pending_state_hash == _state_hash(state))
            .with_for_update()
            .first()
        )
        if row is None or row.pending_encrypted is None:
            return None
        pending = _decrypt(row.pending_encrypted)
        expired = (_aware(row.pending_expires_at) or datetime.min.replace(tzinfo=UTC)) < datetime.now(UTC)
        # A pending record from before SKY-1253 has no authorization endpoint.
        if expired or "code" in pending or not pending.get("scope") or not pending.get("authorization_endpoint"):
            return None
        pkce = PKCEParameters.generate()
        fresh = f"{callback_client(state)}.{secrets.token_urlsafe(32)}"
        pending = {**pending, "scope": None, "code_verifier": pkce.code_verifier}
        row.pending_state_hash = _state_hash(fresh)
        row.pending_encrypted = _encrypt(pending)
        row.pending_expires_at = datetime.now(UTC) + _STATE_TTL
        row.updated_at = datetime.now(UTC)
        session.commit()
    return _authorize_url(str(pending["authorization_endpoint"]), pending, fresh, pkce.code_challenge)


def start_dataset_connection(
    username: str, provider: str, state: str, *, title: str, client: str, verifier: str, redirect_uri: str
) -> str:
    """Bind a provider OAuth sign-in to the provider's connection, for a dataset preset (SKY-1240).

    The provider's own OAuth app and its registered callback run the sign-in,
    so no provider app gets a new redirect URI. The provider state stands in
    for the MCP state: the callback swaps it for a one-time completion handle
    with :func:`authorize_connection`, and only the owner redeems the handle.

    Args:
        username: Owner of the connection.
        provider: Dataset provider slug; it is also the connection name.
        state: The encrypted state of the provider authorize URL.
        title: Name the clients show for a new connection.
        client: ``web``, ``mac`` or ``mac-staging``: the app the callback sends the browser back to.
        verifier: The PKCE verifier inside ``state``, for the token request at finish.
        redirect_uri: The registered callback URL inside ``state``.

    Returns:
        The connection id.

    Raises:
        McpOAuthError: 422 for a bad name or client; 409 ``name_reserved``
            when a connection of another server holds the provider's name.
    """
    validate_name(provider)
    if client not in CLIENTS:
        raise McpOAuthError("mcp_connection.invalid_request", 422)
    now = datetime.now(UTC)
    with Session(_db()) as session:
        lock_user_connections(session, username)
        rows = (
            session.query(McpServerConnectionModel)
            .filter(
                McpServerConnectionModel.username == username,
                or_(McpServerConnectionModel.preset == provider, McpServerConnectionModel.name == provider),
            )
            .all()
        )
        # The row that serves the provider, else an unfinished sign-in under its
        # name, as in link_connection (decision D1).
        own = [r for r in rows if r.preset == provider and (r.kind == KIND_DATASET or r.credentials_encrypted)]
        named = next((r for r in rows if r.name == provider), None)
        row = own[0] if own else named
        if row is not None and row.preset != provider:
            raise McpOAuthError("mcp_connection.name_reserved", 409, name=provider)
        if row is None:
            row = McpServerConnectionModel(
                username=username,
                name=provider,
                title=title[:200],
                preset=provider,
                server_url="",
                kind=KIND_DATASET,
                status=STATUS_PENDING,
                enabled=True,
                tool_approvals={},
                client_registration=REGISTRATION_NONE,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
        row.pending_state_hash = _state_hash(state)
        row.pending_encrypted = _encrypt(
            {"dataset": provider, "client": client, "verifier": verifier, "redirect_uri": redirect_uri}
        )
        row.pending_expires_at = now + _STATE_TTL
        session.commit()
        return row.id


def connect_with_key(
    username: str,
    name: str,
    server_url: str,
    access_key: str,
    *,
    title: str | None = None,
    tool_approvals: Mapping[str, str] | None = None,
    must_be_new: bool = False,
) -> None:
    """Connect a server that takes an access key in place of an OAuth sign-in.

    The key has no expiry. A later 401 for it sets ``needs_auth``, as for a
    token. A server that lists its tools to anyone does not prove the key, so
    a wrong key for it shows only at the first tool call.

    Args:
        username: Owner of the connection.
        name: Connector name.
        server_url: Remote MCP endpoint.
        access_key: The key, sent as ``Authorization: Bearer``.
        title: Name the management UI shows; defaults to the name.
        tool_approvals: The first modes of a new connection. A known connection keeps its own.
        must_be_new: Refuse the name when any connection has it, and change nothing.

    Raises:
        McpOAuthError: When the name or URL is invalid, the URL resolves to a
            private or loopback address, or the server cannot be reached; 422
            ``key_refused`` when the server or the header format refuses the
            key; ``oauth_unsupported`` when the address is not an MCP server.
    """
    validate_name(name)
    _validate_server_url(server_url)
    if _ACCESS_KEY.fullmatch(access_key) is None:
        raise McpOAuthError("mcp_connection.key_refused", 422)
    _check_target(username, name, server_url, None, must_be_new=must_be_new)
    if _connection_refusal(server_url, None, access_key=access_key) is not None:
        raise McpOAuthError("mcp_connection.key_refused", 422)
    _store_connected(
        username,
        name,
        server_url,
        None,
        (title or name)[:200],
        access_key=access_key,
        tool_approvals=tool_approvals,
        must_be_new=must_be_new,
    )


def _holds_auth(row: McpServerConnectionModel) -> bool:
    """Tell whether a connection must keep OAuth, so a probe that passes cannot make it a no-auth one.

    A server refused the call (``needs_auth``), or the row holds OAuth tokens.
    Codex and Claude Code also start OAuth after any 401.

    Args:
        row: The connection row.

    Returns:
        ``True`` when the next start must sign in.
    """
    oauth_tokens = row.credentials_encrypted is not None and row.client_registration != REGISTRATION_NONE
    return _status(row) == STATUS_NEEDS_AUTH or oauth_tokens


def _store_connected(
    username: str,
    name: str,
    server_url: str,
    preset: str | None,
    title: str,
    *,
    access_key: str = "",
    tool_approvals: Mapping[str, str] | None = None,
    must_be_new: bool = False,
) -> None:
    """Store a connected row for a server that needs no sign-in, or that took an access key.

    The empty access token keeps every caller on the one token path: the
    broker sends no bearer for it, and a later 401 for it sets ``needs_auth``.

    Args:
        username: Owner of the connection.
        name: Connector name.
        server_url: Remote MCP endpoint.
        preset: Preset the user picked, or ``None``.
        title: Name the management UI shows.
        access_key: The key that the server took, or an empty string for a server with no auth.
        tool_approvals: The first modes of a new connection. A known connection keeps its own.
        must_be_new: Refuse the name when any connection has it, and change nothing.

    Raises:
        McpOAuthError: ``discovery_failed`` when a parallel request stored
            OAuth state on the row after the probe; ``name_reserved`` (409)
            when a dataset connection of another preset took the name, or
            any connection did and it must be new;
            ``provider_taken`` (409) when another connection took the
            preset's provider.
    """
    registration = REGISTRATION_KEY if access_key else REGISTRATION_NONE
    credentials = {
        "server_url": server_url,
        "client_registration": registration,
        "preset": preset,
        "title": title,
        "access_token": access_key,
        "refresh_token": None,
    }
    now = datetime.now(UTC)
    with Session(_db()) as session:
        # The same write steps as finish_connection: the checks in
        # start_connection ran before the probe, so run them again under the lock.
        lock_user_connections(session, username)
        row = _row(session, username, name)
        _check_new(row, name, must_be_new=must_be_new)
        upgrade = row is not None and row.kind == KIND_DATASET and row.preset == preset
        if row is not None and row.kind == KIND_DATASET and not upgrade:
            raise McpOAuthError("mcp_connection.name_reserved", 409, name=name)
        _check_provider_free(session, username, name, preset)
        if row is None:
            row = McpServerConnectionModel(
                username=username,
                name=name,
                server_url=server_url,
                status=STATUS_PENDING,
                tool_approvals={DEFAULT_MODE_KEY: NEW_CONNECTION_APPROVAL, **(tool_approvals or {})},
            )
            session.add(row)
        # A key is the user's own choice of auth, so it may replace an OAuth sign-in.
        elif not access_key and _holds_auth(row):
            raise McpOAuthError("mcp_connection.discovery_failed", 502)
        # Approvals belong to the server the user granted them for, as in a
        # sign-in. A dataset row of the same preset keeps its dataset tools.
        if row.server_url != server_url and not upgrade:
            row.tool_approvals = _without_tool_grants(row.tool_approvals)
        row.kind = KIND_REMOTE
        row.server_url = server_url
        row.credentials_encrypted = _encrypt(credentials)
        row.expires_at = None
        row.status = STATUS_CONNECTED
        row.last_error = None
        row.client_registration = registration
        row.preset = preset
        row.title = title
        row.pending_state_hash = None
        row.pending_encrypted = None
        row.pending_expires_at = None
        row.created_at = now
        row.updated_at = now
        session.commit()


def callback_client(state: str) -> str:
    """Return the app that started a sign-in, from the prefix of its state.

    Args:
        state: The ``state`` value from the callback, which may be unknown or forged.

    Returns:
        ``mac`` or ``mac-staging`` for a sign-in of that Mac app, else ``web``.
    """
    for client in (CLIENT_MAC, CLIENT_MAC_STAGING):
        if state.startswith(f"{client}."):
            return client
    return CLIENT_WEB


def _handle_hash(handle: str) -> str:
    """Hash a completion handle for storage, apart from the state hashes.

    The prefix keeps a handle from ever matching a state in the same column.

    Args:
        handle: The random completion handle sent to the app.

    Returns:
        The sha256 hex digest.
    """
    return _state_hash(f"handle.{handle}")


def _take_pending(row: McpServerConnectionModel) -> tuple[dict[str, Any], bool]:
    """Read and clear the pending sign-in of a locked row, so its secret works once.

    Args:
        row: The connection row, locked by the caller.

    Returns:
        The decrypted pending payload and whether it expired.
    """
    pending = _decrypt(row.pending_encrypted or "")
    expired = (_aware(row.pending_expires_at) or datetime.min.replace(tzinfo=UTC)) < datetime.now(UTC)
    row.pending_state_hash = None
    row.pending_encrypted = None
    row.pending_expires_at = None
    return pending, expired


def authorize_connection(state: str, code: str, iss: str | None = None) -> tuple[str, str]:
    """Check the callback and keep its code until the signed-in owner finishes the sign-in.

    The callback has no Skynet session (the Mac's system browser has none),
    so it must not trade the code: a sign-in URL that another account started
    would attach this user's MCP account to that account. It swaps the state
    for a one-time completion handle, and only the owner can redeem the
    handle with :func:`finish_connection`.

    Args:
        state: The ``state`` value from the callback.
        code: The authorization code from the callback.
        iss: The RFC 9207 ``iss`` value from the callback, if the server sent one.

    Returns:
        The connection id and the completion handle.

    Raises:
        McpOAuthError: ``state_invalid`` for an unknown or used state, ``state_expired`` for an old one;
            ``issuer_mismatch`` when ``iss`` names another server; ``issuer_missing``
            when the server promised ``iss`` and sent none. Only the issuer failures
            carry the ``connection_id``.
    """
    if not state or not code:
        raise McpOAuthError("mcp_connection.state_invalid", 400)
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.pending_state_hash == _state_hash(state))
            .with_for_update()
            .first()
        )
        if row is None or row.pending_encrypted is None:
            raise McpOAuthError("mcp_connection.state_invalid", 400)
        pending, expired = _take_pending(row)
        failure = None
        if expired or "code" in pending:
            failure = McpOAuthError("mcp_connection.state_expired" if expired else "mcp_connection.state_invalid", 400)
        # RFC 9207 stops a mix-up attack: a code from another authorization server
        # must never reach this server's token endpoint. The stored issuer went
        # through pydantic, which adds a slash to a root URL, so a plain == fails.
        # A pending record from before SKY-1231 has no iss_supported flag.
        elif iss is None and pending.get("iss_supported"):
            failure = McpOAuthError("mcp_connection.issuer_missing", 502)
        elif iss is not None and not issuers_match(iss, pending["issuer"]):
            failure = McpOAuthError("mcp_connection.issuer_mismatch", 502)
        # One commit under the lock: a sign-in that starts after this callback
        # must never see its fresh state overwritten by this one.
        if failure is not None:
            session.commit()
            if not expired and "code" not in pending:
                failure.connection_id = row.id
            raise failure
        handle = secrets.token_urlsafe(32)
        row.pending_state_hash = _handle_hash(handle)
        row.pending_encrypted = _encrypt({**pending, "code": code})
        row.pending_expires_at = datetime.now(UTC) + _STATE_TTL
        session.commit()
        return row.id, handle


def callback_error_key(error: str | None) -> str:
    """Return the error key for a callback that carries no usable code.

    Only ``access_denied`` is the user's own choice. Any other RFC 6749 error
    is the server's, and shown as a decline it would hide the real cause.

    Args:
        error: The ``error`` value of the callback, which is untrusted text.

    Returns:
        The key to show.
    """
    if not error or error == "access_denied":
        return "mcp_connection.declined"
    if error in ("server_error", "temporarily_unavailable"):
        return "mcp_connection.exchange_failed"
    return "mcp_connection.request_refused"


def pending_connection_id(state: str) -> str | None:
    """Return the connection a live sign-in state belongs to, for a declined callback.

    It reads only: a declined callback leaves the state as it is.

    Args:
        state: The ``state`` value from the callback, which may be unknown or forged.

    Returns:
        The connection id, or ``None`` for an empty, unknown, used or expired state.
    """
    if not state:
        return None
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.pending_state_hash == _state_hash(state))
            .first()
        )
        if row is None or row.pending_encrypted is None:
            return None
        if (_aware(row.pending_expires_at) or datetime.min.replace(tzinfo=UTC)) < datetime.now(UTC):
            return None
        return row.id


def finish_connection(username: str, connection_id: str, handle: str) -> str:
    """Trade the kept code for tokens and store them encrypted, for the owner only.

    Each handle works once and only for ten minutes. A handle of another
    user's connection fails like an unknown connection, before any token request.

    Args:
        username: The signed-in caller.
        connection_id: Connection id from the callback redirect.
        handle: The completion handle from the callback redirect.

    Returns:
        The connection id.

    Raises:
        McpOAuthError: The failures of :func:`redeem_handle` and :func:`complete_connection`.
    """
    return complete_connection(username, connection_id, redeem_handle(username, connection_id, handle))


def redeem_handle(username: str, connection_id: str, handle: str) -> dict[str, Any]:
    """Use a completion handle once, for the owner only, and return the kept sign-in.

    Args:
        username: The signed-in caller.
        connection_id: Connection id from the callback redirect.
        handle: The completion handle from the callback redirect.

    Returns:
        The pending sign-in with its ``code``. A dataset sign-in
        (SKY-1240) has a ``dataset`` key with the provider slug.
        ``was_signed_in`` tells whether the connection held credentials.

    Raises:
        McpOAuthError: ``not_found`` (404) for an unknown or foreign connection;
            ``state_invalid`` for a wrong or used handle, ``state_expired`` for an old one.
    """
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.id == connection_id, McpServerConnectionModel.username == username)
            .with_for_update()
            .first()
        )
        if row is None:
            raise McpOAuthError("mcp_connection.not_found", 404)
        if (
            not handle
            or row.pending_encrypted is None
            or not hmac.compare_digest(row.pending_state_hash or "", _handle_hash(handle))
        ):
            raise McpOAuthError("mcp_connection.state_invalid", 400)
        pending, expired = _take_pending(row)
        was_signed_in = row.credentials_encrypted is not None
        session.commit()
        if expired:
            raise McpOAuthError("mcp_connection.state_expired", 400)
    if "code" not in pending:
        raise McpOAuthError("mcp_connection.state_invalid", 400)
    return {**pending, "was_signed_in": was_signed_in}


def complete_connection(username: str, connection_id: str, pending: dict[str, Any]) -> str:
    """Trade the code of a redeemed remote sign-in for tokens and store them encrypted.

    Args:
        username: The signed-in caller, who redeemed the handle.
        connection_id: The connection of the handle.
        pending: The payload from :func:`redeem_handle`.

    Returns:
        The connection id.

    Raises:
        McpOAuthError: ``exchange_failed`` when the token endpoint refuses the code;
            ``state_invalid`` when the user signed out during the exchange;
            ``name_reserved`` (409) when a dataset connection of another
            preset took the name after the sign-in started; ``provider_taken``
            (409) when another connection took the preset's provider.
    """
    pending = dict(pending)
    was_signed_in = pending.pop("was_signed_in", False)
    code = pending.pop("code", None)
    if code is None:
        raise McpOAuthError("mcp_connection.state_invalid", 400)
    credentials = {key: pending[key] for key in pending if key != "code_verifier"}
    response = _token_request(
        credentials,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["code_verifier"],
            "resource": pending["resource"],
        },
    )
    if response.status_code != 200:
        raise McpOAuthError("mcp_connection.exchange_failed", 502)
    token = _parse_token(response)
    credentials["access_token"] = token.access_token
    credentials["refresh_token"] = token.refresh_token
    now = datetime.now(UTC)
    with Session(_db()) as session:
        lock_user_connections(session, username)
        row = session.get(McpServerConnectionModel, connection_id, with_for_update=True)
        if row is None:
            raise McpOAuthError("mcp_connection.state_invalid", 400)
        if was_signed_in and row.credentials_encrypted is None:
            # The user signed out while the server traded the code, and that later choice wins.
            session.rollback()
            _revoke(_encrypt(credentials))
            raise McpOAuthError("mcp_connection.state_invalid", 400)
        # A sign-in with the provider's own preset turns its dataset row into
        # the provider's one connection (SKY-1240 decision D1). The dataset
        # tools stay the same, so their approvals stay too.
        upgrade = row.kind == KIND_DATASET and row.preset == credentials.get("preset")
        # A dataset connection can take the name after the sign-in started.
        # Only its own preset may turn it remote, as in start_connection.
        if row.kind == KIND_DATASET and not upgrade:
            raise McpOAuthError("mcp_connection.name_reserved", 409, name=row.name)
        _check_provider_free(session, username, row.name, credentials.get("preset"))
        # An ``auto`` grant belongs to the server the user gave it for. A sign-in
        # under the same name to another URL must not let a tool run unasked, so
        # it drops each tool's ``auto``. A ``prompt`` or ``approve`` only asks for
        # more, so it stays. The row default stays too: on a row that has one it
        # is the ``auto`` a new connection gets, which the annotation rule limits.
        if row.server_url != credentials["server_url"] and not upgrade:
            row.tool_approvals = _without_tool_grants(row.tool_approvals)
        row.kind = KIND_REMOTE
        row.server_url = credentials["server_url"]
        row.credentials_encrypted = _encrypt(credentials)
        row.expires_at = _expiry(token)
        row.status = STATUS_CONNECTED
        row.last_error = None
        # A sign-in that started before SKY-1231 has no registration in its pending payload.
        row.client_registration = credentials.get("client_registration", REGISTRATION_DCR)
        row.preset = credentials.get("preset")
        row.title = credentials.get("title") or row.title or row.name
        row.created_at = now
        row.updated_at = now
        session.commit()
    return connection_id


def _status(row: McpServerConnectionModel) -> str:
    """Return the row's status, with the pre-SKY-1231 reauth status read as ``needs_auth``.

    An anonymous row for the address of a preset that needs a sign-in reads as
    ``needs_auth`` too: its server answered ``initialize`` to anyone, and serves no account.

    Args:
        row: The connection row.

    Returns:
        The status.
    """
    anonymous = (
        row.kind == KIND_REMOTE
        and row.credentials_encrypted is not None
        and row.client_registration == REGISTRATION_NONE
        and _needs_sign_in(row.server_url, row.preset)
    )
    return STATUS_NEEDS_AUTH if anonymous or row.status == _STATUS_LEGACY_REAUTH else row.status


def connected_server_url(username: str, name: str) -> str | None:
    """Return the server URL of a usable connection, for the model gateway.

    Args:
        username: Owner of the run.
        name: Connector name from ``env_connectors``.

    Returns:
        The MCP endpoint that issued the stored token, or ``None`` when the
        user has no such connection.

    Raises:
        McpOAuthError: ``disabled`` when the user turned the connection off;
            ``reauth_required`` when the user must sign in again.
    """
    # A process that never bound the table (a test or a one-off script) has no
    # connections, so an unknown name stays an "Unknown connector" error.
    if _engine is None:
        return None
    with Session(_db()) as session:
        row = _row(session, username, name)
        if row is None or row.credentials_encrypted is None:
            return None
        if not row.enabled:
            raise McpOAuthError("mcp_connection.disabled", 409, name=name)
        if _status(row) == STATUS_NEEDS_AUTH:
            raise McpOAuthError("mcp_connection.reauth_required", 409, name=name)
        # The credentials, not the column, name the server that issued the token.
        return _decrypt(row.credentials_encrypted)["server_url"]


def _refresh_refused(response: httpx.Response) -> bool:
    """Tell whether the token endpoint refused the refresh token for good.

    Only these RFC 6749 section 5.2 errors mean the user must sign in again,
    so the row gets ``needs_auth``. Any other non-200 answer, such as a 408,
    a 429, a 5xx or another 4xx, sets ``failed`` and ``last_error`` instead.

    Args:
        response: The token endpoint's answer to the refresh.

    Returns:
        True when the user must sign in again.
    """
    if response.status_code not in (400, 401):
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("error") in _REFRESH_REFUSED_ERRORS


def access_token(username: str, name: str, server_url: str) -> str:
    """Return a live access token, only for the server URL the caller sends it to.

    A broker keeps its URL for the whole run. A sign-in under the same name
    to another server can land later, and its token must never go to the
    old URL.

    Args:
        username: Owner of the connection.
        name: Connector name.
        server_url: The URL the caller sends the token to.

    Returns:
        The bearer token for the broker. It never goes to the box.

    Raises:
        McpOAuthError: ``reauth_required`` when the connection now belongs to
            another server URL; the failures of :func:`access_token_and_url`.
    """
    token, token_url = access_token_and_url(username, name)
    if token_url != server_url:
        raise McpOAuthError("mcp_connection.reauth_required", 409, name=name)
    return token


def access_token_and_url(username: str, name: str) -> tuple[str, str]:
    """Return a live access token and the server URL it belongs to, from one row read.

    A sign-in under the same name to another URL can land between two reads,
    so a caller that reads the URL separately could send this token to the
    wrong server. The row lock also stops two broker calls from spending the
    same refresh token.

    Args:
        username: Owner of the connection.
        name: Connector name.

    Returns:
        The bearer token for the broker (it never goes to the box) and the
        server URL that issued it.

    Raises:
        McpOAuthError: ``not_connected`` for a missing connection, ``disabled``
            when the user turned the connection off, ``reauth_required`` when
            the server refuses the refresh (the row becomes ``needs_auth``), or
            ``exchange_failed`` when the refresh fails another way (the row
            becomes ``failed`` with ``last_error``).
    """
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.username == username, McpServerConnectionModel.name == name)
            .with_for_update()
            .first()
        )
        if row is None or row.credentials_encrypted is None:
            raise McpOAuthError("mcp_connection.not_connected", 404, name=name)
        if not row.enabled:
            raise McpOAuthError("mcp_connection.disabled", 409, name=name)
        if _status(row) == STATUS_NEEDS_AUTH:
            raise McpOAuthError("mcp_connection.reauth_required", 409, name=name)
        credentials = _decrypt(row.credentials_encrypted)
        now = datetime.now(UTC)
        expires_at = _aware(row.expires_at)
        if expires_at is None or expires_at - _REFRESH_MARGIN > now:
            row.last_used_at = now
            session.commit()
            return credentials["access_token"], credentials["server_url"]
        if not credentials.get("refresh_token"):
            _mark(session, row, STATUS_NEEDS_AUTH, "mcp_connection.reauth_required")
            raise McpOAuthError("mcp_connection.reauth_required", 409, name=name)
        try:
            response = _token_request(
                credentials,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": credentials["refresh_token"],
                    "resource": credentials["resource"],
                },
            )
        except McpOAuthError as error:
            # Only a failed transport is a network error; a blocked address is a policy refusal.
            if error.code == "mcp_connection.exchange_failed":
                _mark(session, row, STATUS_FAILED, error.code)
            raise
        if _refresh_refused(response):
            _mark(session, row, STATUS_NEEDS_AUTH, "mcp_connection.reauth_required")
            raise McpOAuthError("mcp_connection.reauth_required", 409, name=name)
        if response.status_code != 200:
            _mark(session, row, STATUS_FAILED, "mcp_connection.exchange_failed")
            raise McpOAuthError("mcp_connection.exchange_failed", 502)
        try:
            token = _parse_token(response)
        except McpOAuthError as error:
            _mark(session, row, STATUS_FAILED, error.code)
            raise
        credentials["access_token"] = token.access_token
        # RFC 6749 section 6: a server may keep the old refresh token valid and send no new one.
        credentials["refresh_token"] = token.refresh_token or credentials["refresh_token"]
        row.credentials_encrypted = _encrypt(credentials)
        row.expires_at = _expiry(token)
        row.status = STATUS_CONNECTED
        row.last_error = None
        row.last_used_at = row.updated_at = datetime.now(UTC)
        session.commit()
        return token.access_token, credentials["server_url"]


def touch_connection(username: str, connection_id: str) -> None:
    """Stamp ``last_used_at`` on a connection that has no token to read, such as a dataset connection.

    Args:
        username: Owner of the connection.
        connection_id: The connection id.
    """
    now = datetime.now(UTC)
    with Session(_db()) as session:
        session.query(McpServerConnectionModel).filter(
            McpServerConnectionModel.id == connection_id, McpServerConnectionModel.username == username
        ).update({McpServerConnectionModel.last_used_at: now})
        session.commit()


def _mark(session: Session, row: McpServerConnectionModel, status: str, error: str) -> None:
    """Store a failed refresh on the row and commit it.

    Args:
        session: Open session that holds the row lock.
        row: The connection.
        status: ``needs_auth`` or ``failed``.
        error: The i18n key of the failure.
    """
    row.status = status
    row.last_error = error
    row.updated_at = datetime.now(UTC)
    session.commit()


def _view(row: McpServerConnectionModel) -> ConnectionView:
    """Describe one connection row without its tokens.

    Args:
        row: The connection row.

    Returns:
        The view.
    """
    return ConnectionView(
        name=row.name,
        server_url=row.server_url,
        status=_status(row),
        connected_at=row.created_at,
        id=row.id,
        title=row.title or row.name,
        preset=row.preset,
        enabled=row.enabled,
        tool_approvals=dict(row.tool_approvals or {}),
        client_registration=row.client_registration,
        last_error=row.last_error,
        last_used_at=row.last_used_at,
        kind=row.kind,
    )


def list_connections(username: str) -> list[ConnectionView]:
    """List the user's connections without tokens, also the ones that wait for a sign-in.

    Args:
        username: Owner.

    Returns:
        One view for each connection, by name.
    """
    with Session(_db()) as session:
        rows = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.username == username)
            .order_by(McpServerConnectionModel.name)
            .all()
        )
        return [_view(row) for row in rows]


def get_connection(username: str, connection_id: str) -> ConnectionView | None:
    """Return one of the user's connections by id, without tokens.

    Args:
        username: The caller.
        connection_id: Connection id.

    Returns:
        The view, or ``None`` when it does not exist or belongs to another user.
    """
    # The id comes from a URL, and PostgreSQL refuses a NUL.
    if "\0" in connection_id:
        return None
    with Session(_db()) as session:
        row = (
            session.query(McpServerConnectionModel)
            .filter(McpServerConnectionModel.id == connection_id, McpServerConnectionModel.username == username)
            .first()
        )
        return _view(row) if row is not None else None


def _owned(session: Session, username: str, connection_id: str) -> McpServerConnectionModel | None:
    """Fetch one connection by id when the user owns it, under a row lock.

    Args:
        session: Open session.
        username: The caller.
        connection_id: Connection id.

    Returns:
        The row, or ``None`` when it does not exist or belongs to another user.
    """
    return (
        session.query(McpServerConnectionModel)
        .filter(McpServerConnectionModel.id == connection_id, McpServerConnectionModel.username == username)
        .with_for_update()
        .first()
    )


def set_enabled(username: str, connection_id: str, enabled: bool) -> bool:
    """Turn a connection on or off. Runs cannot use a disabled connection.

    Args:
        username: The caller.
        connection_id: Connection id.
        enabled: The new state.

    Returns:
        ``True`` when the caller owns the connection.
    """
    with Session(_db()) as session:
        row = _owned(session, username, connection_id)
        if row is None:
            return False
        row.enabled = bool(enabled)
        row.updated_at = datetime.now(UTC)
        session.commit()
        return True


def mark_needs_auth(username: str, connection_id: str, refused_token: str) -> None:
    """Record that the server refused the stored token, so the user signs in again.

    A reconnect or a refresh can store a new token while the refused call is in
    flight. Only the refused token is bad, so the row changes only while it
    still holds that token.

    Args:
        username: The caller.
        connection_id: Connection id.
        refused_token: The access token that the server refused.
    """
    with Session(_db()) as session:
        row = _owned(session, username, connection_id)
        if row is None or row.credentials_encrypted is None:
            return
        stored = _decrypt(row.credentials_encrypted).get("access_token")
        if stored is not None and hmac.compare_digest(stored, refused_token):
            _mark(session, row, STATUS_NEEDS_AUTH, "mcp_connection.reauth_required")


def set_tool_approval(username: str, connection_id: str, tool: str, mode: str) -> bool:
    """Set how a run may call one tool: ``auto``, ``prompt`` or ``approve``.

    The row default (``DEFAULT_MODE_KEY``) removes the tool from the map.

    Args:
        username: The caller.
        connection_id: Connection id.
        tool: MCP tool name, 1 to 128 characters.
        mode: The approval mode.

    Returns:
        ``True`` when the caller owns the connection.

    Raises:
        McpOAuthError: ``invalid_tool_approval`` for a bad tool name or mode,
            also for ``DEFAULT_MODE_KEY``.
    """
    if (
        not isinstance(tool, str)
        or not 0 < len(tool) <= _MAX_TOOL_NAME
        or tool == DEFAULT_MODE_KEY
        or mode not in TOOL_APPROVAL_MODES
    ):
        raise McpOAuthError("mcp_connection.invalid_tool_approval", 422)
    with Session(_db()) as session:
        row = _owned(session, username, connection_id)
        if row is None:
            return False
        approvals = {key: value for key, value in (row.tool_approvals or {}).items() if key != tool}
        if mode != tool_approval_mode(approvals, DEFAULT_MODE_KEY):
            approvals[tool] = mode
        row.tool_approvals = approvals
        row.updated_at = datetime.now(UTC)
        session.commit()
        return True


def _revoke(blob: str | None) -> None:
    """Ask the server to revoke the stored tokens, when it has an address for that.

    Best effort: the caller already removed the tokens from the row.

    Args:
        blob: The encrypted credentials that the row held, if any.
    """
    if blob is None:
        return
    try:
        credentials = _decrypt(blob)
    except McpOAuthError:
        return
    endpoint = credentials.get("revocation_endpoint")
    if not endpoint:
        return
    for kind in ("refresh_token", "access_token"):
        token = credentials.get(kind)
        if not token:
            continue
        form = {"token": token, "token_type_hint": kind}
        headers = _client_auth(credentials, form)
        try:
            _fetch(
                "POST",
                endpoint,
                code="mcp_connection.exchange_failed",
                label="revocation endpoint",
                data=form,
                headers=headers,
            )
        except McpOAuthError:
            continue


def sign_out(username: str, connection_id: str) -> bool:
    """Drop and revoke the tokens of a connection, and keep the connection and its settings.

    A sign-in that is still open ends too, so its callback cannot sign in again.

    Args:
        username: The caller.
        connection_id: Connection id.

    Returns:
        ``True`` when the caller owns the connection.
    """
    with Session(_db()) as session:
        row = _owned(session, username, connection_id)
        if row is None:
            return False
        blob = row.credentials_encrypted
        row.credentials_encrypted = None
        row.pending_state_hash = None
        row.pending_encrypted = None
        row.pending_expires_at = None
        row.status = STATUS_NEEDS_AUTH
        row.last_error = None
        row.updated_at = datetime.now(UTC)
        session.commit()
    _revoke(blob)
    return True


def disconnect(username: str, name: str) -> bool:
    """Revoke the tokens when the server allows it, then delete the connection.

    Revocation is best effort: the row and its tokens go away even when the
    server cannot be reached.

    Args:
        username: Owner.
        name: Connector name.

    Returns:
        ``True`` when a connection existed.
    """
    with Session(_db()) as session:
        row = _row(session, username, name)
        if row is None:
            return False
        blob = row.credentials_encrypted
        session.delete(row)
        session.commit()
    _revoke(blob)
    return True
