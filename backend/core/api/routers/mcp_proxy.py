"""The hosted MCP proxy: ``POST /v1/mcp/{connection_id}`` for one of the caller's connections (SKY-1233).

A client, such as a run on the Mac, sends MCP JSON-RPC here with only its
Skynet credential: the web session, an API key, or a Mac desktop token with
the ``connectors`` scope. The route forwards the call through
:class:`McpToolsBroker` to the connection's server with the stored token, so
the provider token never leaves the server. The broker keeps its rules: DNS
pinning, the four allowed methods, credential redaction and one total deadline
for the whole request, also for a ``tools/call`` that first lists the roster.
The route applies the same body cap as the model gateway.

The connection's policy applies here. A disabled connection answers an error.
``tools/list`` hides no tool. ``tools/call`` runs only a tool in ``auto`` mode:
``approve`` and ``prompt`` answer ``approval_required``, because no caller of
this route can show a prompt and no recorded approval reaches it yet.

When the token is not usable, the JSON-RPC error carries ``data.reason``
(``missing_link``, ``oauth_upgrade_required`` or ``reauthentication_required``)
and ``data.reconnect_url``, the web connectors page for the connection.

A dataset connection (SKY-1240) has no token and no server: the route serves
its tools in process with :class:`DatasetToolsBroker`, under the same policy.
A Notion or Hugging Face connection also serves the dataset tools of its
provider when the user linked that provider. A dead connector credential
answers ``reauthentication_required`` with the connectors page alone as
``data.reconnect_url``, because only that page renews the credential.

``guest_model_proxy.MCP_PATH`` is also ``/v1/mcp/``, but that path lives on the
in-sandbox guest proxy, not on this API.

Calls run on the proxy's own small thread limiter, not on the shared thread
pool, and one user can hold only a few of its slots, so slow MCP servers cannot
starve the other routes. A token refresh runs before the broker's deadline
starts, under its own total deadline of 20 seconds for the token endpoint.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from typing import Any
from urllib.parse import urlencode

import anyio.to_thread
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from ...billing.mcp_broker import (
    ALLOWED_METHODS,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_REQUEST_BYTES,
    EndpointResolutionError,
    McpEndpointAuthError,
    McpToolsBroker,
)
from ...billing.mcp_oauth_client import (
    DEFAULT_TOOL_APPROVAL,
    KIND_DATASET,
    ConnectionView,
    McpOAuthError,
    access_token_and_url,
    connections_engine,
    get_connection,
    mark_needs_auth,
    touch_connection,
)
from ...config import settings
from ...connectors.dataset_mcp import (
    WHOLE_READ_HEADER,
    WHOLE_READ_VALUE,
    DatasetCredentialError,
    DatasetToolsBroker,
    dataset_provider,
    is_linked,
)
from ...i18n_en import t_en
from ..auth import AuthenticatedUser
from ..errors import DomainError
from .mcp_connections import UserDep

logger = logging.getLogger(__name__)

_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603
# Server-defined JSON-RPC codes, in the -32000 to -32099 range.
_AUTH_REQUIRED = -32001
_APPROVAL_REQUIRED = -32002
_DISABLED = -32003
_BUSY = -32004

# Each call can hold a thread for a token refresh (the token endpoint's 20 s
# total deadline), then the broker's total deadline, plus the short session-end
# cap after a success; these caps keep the proxy's worst case small next to the
# shared pool of 40 threads.
PROXY_THREADS = 8
PER_USER_CALLS = 4

MISSING_LINK = "missing_link"
OAUTH_UPGRADE_REQUIRED = "oauth_upgrade_required"
REAUTHENTICATION_REQUIRED = "reauthentication_required"
_AUTH_REASONS = {
    "mcp_connection.not_connected": MISSING_LINK,
    "mcp_connection.reauth_required": REAUTHENTICATION_REQUIRED,
    "mcp_connection.vault_key_changed": REAUTHENTICATION_REQUIRED,
}
_AUTO = "auto"


def _reply(identity: Any, result: dict[str, Any] | None = None, *, error: dict[str, Any] | None = None) -> Response:
    """Wrap one JSON-RPC result or error in an HTTP 200 answer.

    Args:
        identity: The request id, or ``None`` when the request had none.
        result: The result, for a success.
        error: The JSON-RPC error object, for a failure.

    Returns:
        The JSON answer.
    """
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": identity}
    payload.update({"error": error} if error is not None else {"result": result})
    return JSONResponse(payload)


def _error(code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a JSON-RPC error object.

    Args:
        code: The JSON-RPC error code.
        message: A token-free English message.
        data: Optional machine-readable details.

    Returns:
        The error object.
    """
    return {"code": code, "message": message, **({"data": data} if data is not None else {})}


def reconnect_url(connection_id: str, app_url: str | None = None) -> str:
    """Return the web connectors page for one connection.

    Args:
        connection_id: The connection id, or ``""`` for the connectors page alone.
        app_url: The web app base URL. The default is this deployment's public app URL.

    Returns:
        The absolute URL on the web app.
    """
    query = urlencode({"settings": "connectors", **({"connection": connection_id} if connection_id else {})})
    return f"{(app_url or settings.app_public_url).rstrip('/')}/?{query}"


def _auth_error(identity: Any, view: ConnectionView, reason: str, message: str, url: str | None = None) -> Response:
    """Answer an auth failure with its reason and the page where the user signs in again.

    Args:
        identity: The request id.
        view: The connection.
        reason: ``missing_link``, ``oauth_upgrade_required`` or ``reauthentication_required``.
        message: A token-free English message.
        url: The page where the user signs in again. The default is the
            connection's own page.

    Returns:
        The JSON-RPC error answer.
    """
    data = {"reason": reason, "reconnect_url": url or reconnect_url(view.id)}
    return _reply(identity, error=_error(_AUTH_REQUIRED, message, data))


def _disabled(identity: Any, view: ConnectionView) -> Response:
    """Answer a call to a connection that the user turned off.

    Args:
        identity: The request id.
        view: The connection.

    Returns:
        The JSON-RPC error answer.
    """
    message = t_en("mcp_connection.disabled", name=view.title)
    return _reply(identity, error=_error(_DISABLED, message, {"reason": "disabled"}))


def _policy_refusal(identity: Any, view: ConnectionView, method: str, params: dict[str, Any]) -> Response | None:
    """Apply the connection's policy: a disabled connection, or a tool that is not in ``auto`` mode.

    Args:
        identity: The request id.
        view: The connection, as one read saw it.
        method: The JSON-RPC method.
        params: The JSON-RPC params.

    Returns:
        The JSON-RPC error answer, or ``None`` when the policy allows the call.
    """
    if not view.enabled:
        return _disabled(identity, view)
    if method != "tools/call":
        return None
    tool = str(params.get("name") or "")
    mode = view.tool_approvals.get(tool, DEFAULT_TOOL_APPROVAL)
    if mode == _AUTO:
        return None
    data = {"reason": "approval_required", "tool": tool, "approval": mode}
    return _reply(identity, error=_error(_APPROVAL_REQUIRED, "This tool needs an approval to run.", data))


async def _read_body(request: Request) -> bytes | None:
    """Read the request body, and stop as soon as it passes the broker's cap.

    Args:
        request: Incoming request.

    Returns:
        The body, or ``None`` when it is larger than ``MAX_REQUEST_BYTES``.
    """
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_REQUEST_BYTES):
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_REQUEST_BYTES:
            return None
    return bytes(body)


def _serve(user: AuthenticatedUser, connection_id: str, raw: bytes, whole_reads: bool = False) -> Response:
    """Check one JSON-RPC request against the connection's policy and forward it.

    Args:
        user: The caller.
        connection_id: Connection id from the path.
        raw: The request body.
        whole_reads: Answer a dataset read with ``"all": true`` with every row;
            only a Mac import request sets it.

    Returns:
        The JSON-RPC answer, or an empty 202 for a notification.

    Raises:
        DomainError: 404 ``mcp_connection.not_found`` for an unknown connection
            or one that belongs to another user.
    """
    view = get_connection(user.username, connection_id)
    if view is None:
        raise DomainError("mcp_connection.not_found", status=404)
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        return _reply(None, error=_error(_PARSE_ERROR, "The request body is not valid JSON."))
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _reply(None, error=_error(_INVALID_REQUEST, "The request is not one MCP JSON-RPC request."))
    identity, method, params = message.get("id"), message["method"], message.get("params") or {}
    if method not in ALLOWED_METHODS:
        return _reply(identity, error=_error(_METHOD_NOT_FOUND, "Method not found."))
    if not isinstance(params, dict):
        return _reply(identity, error=_error(_INVALID_PARAMS, "The request params must be a JSON object."))
    refusal = _policy_refusal(identity, view, method, params)
    if refusal is not None:
        return refusal
    provider = dataset_provider(view.kind, view.preset)
    if view.kind == KIND_DATASET:
        if provider is None:
            return _reply(identity, error=_error(_INTERNAL_ERROR, "The dataset connection names no known provider."))
        broker = DatasetToolsBroker(
            connections_engine(),
            user.username,
            provider,
            check_admission=lambda: None,
            deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
            reconnect_errors=True,
            whole_reads=whole_reads,
        )
        # A remote connection stamps it when it reads its token.
        touch_connection(user.username, view.id)
        return _dispatch(message, view, broker, user.username)
    try:
        # One row read gives the token and the server that issued it, so the
        # token never goes to another URL. It also stamps ``last_used_at``.
        token, token_url = access_token_and_url(user.username, view.name)
    except McpOAuthError as error:
        if error.code == "mcp_connection.disabled":
            return _disabled(identity, view)
        reason = _AUTH_REASONS.get(error.code)
        if reason is not None:
            return _auth_error(identity, view, reason, error.message)
        return _reply(identity, error=_error(_INTERNAL_ERROR, error.message))
    # The policy above comes from an earlier read. A sign-in to another URL, or
    # a disconnect and re-add under the same name, between the two reads would
    # run the new server's tools under the old policy, so fail closed. A policy
    # edit in that window must also apply, so check the policy again.
    current = get_connection(user.username, connection_id)
    if current is None or token_url != view.server_url or current.server_url != view.server_url:
        return _reply(identity, error=_error(_INTERNAL_ERROR, "The connection changed. Send the request again."))
    refusal = _policy_refusal(identity, current, method, params)
    if refusal is not None:
        return refusal
    try:
        remote = McpToolsBroker(
            token_url,
            check_admission=lambda: None,
            allow_private=settings.discover_allow_private,
            token_source=lambda: token,
            deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
        )
    except ValueError as error:
        return _failed(identity, view, error)
    engine = connections_engine()
    broker = remote
    if provider is not None and is_linked(engine, user.username, provider):
        broker = DatasetToolsBroker(
            engine,
            user.username,
            provider,
            check_admission=lambda: None,
            remote=remote,
            deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
            reconnect_errors=True,
            whole_reads=whole_reads,
        )
    return _dispatch(message, view, broker, user.username, token)


def _failed(identity: Any, view: ConnectionView, error: ValueError) -> Response:
    """Answer a broker failure with a token-free message.

    Args:
        identity: The request id.
        view: The connection.
        error: The failure.

    Returns:
        The JSON-RPC error answer.
    """
    # The broker's own refusals are fixed, token-free sentences. A subclass,
    # such as a pydantic validation error, can quote the server's answer.
    known = type(error) in (ValueError, EndpointResolutionError)
    text = str(error) if known else "The MCP server could not complete the request."
    logger.warning("The MCP proxy call for connection %s failed: %s", view.id, type(error).__name__)
    return _reply(identity, error=_error(_INTERNAL_ERROR, text))


def _dispatch(
    message: dict[str, Any],
    view: ConnectionView,
    broker: McpToolsBroker,
    username: str,
    token: str | None = None,
) -> Response:
    """Send one checked JSON-RPC request through a broker and answer it.

    Args:
        message: The JSON-RPC request.
        view: The connection.
        broker: The connection's broker.
        username: The caller.
        token: The provider token that the broker sends, or ``None`` for a dataset connection.

    Returns:
        The JSON-RPC answer, or an empty 202 for a notification.
    """
    identity = message.get("id")
    try:
        answer = broker.dispatch(message)
    except DatasetCredentialError as error:
        # The connector credential died, not this row's sign-in: the row's own
        # token still works, so it stays connected, and only the connectors
        # page can renew the credential.
        return _auth_error(identity, view, REAUTHENTICATION_REQUIRED, str(error), reconnect_url(""))
    except McpEndpointAuthError as error:
        if error.insufficient_scope:
            return _auth_error(identity, view, OAUTH_UPGRADE_REQUIRED, str(error))
        if token is not None:
            mark_needs_auth(username, view.id, token)
        return _auth_error(identity, view, REAUTHENTICATION_REQUIRED, str(error))
    except ValueError as error:
        return _failed(identity, view, error)
    if answer.status == 202:
        return Response(status_code=202)
    return Response(content=answer.body, media_type="application/json")


def create_mcp_proxy_router() -> APIRouter:
    """Build the hosted MCP proxy route.

    Returns:
        A router with ``POST /v1/mcp/{connection_id}``.
    """
    router = APIRouter()
    limiter = anyio.CapacityLimiter(PROXY_THREADS)
    # Only the event loop thread changes it, so it needs no lock.
    active: Counter[str] = Counter()

    @router.post(
        "/v1/mcp/{connection_id}",
        response_model=None,
        summary="Forward one MCP JSON-RPC request to a connected MCP server",
    )
    async def mcp_proxy(connection_id: str, request: Request, user: UserDep) -> Response:
        """Forward one MCP request with the stored token, under the connection's policy.

        Args:
            connection_id: Connection id.
            request: Incoming request with the JSON-RPC body.
            user: The caller.

        Returns:
            The JSON-RPC answer; 413 for a body above the broker's cap; 429
            when the caller already has ``PER_USER_CALLS`` calls in flight.

        Raises:
            DomainError: 401 for a missing or invalid credential, or a desktop
                token without ``connectors``; 404 for an unknown or foreign connection.
        """
        # The cap comes before the body read, so one user cannot make the server
        # read many large bodies at the same time.
        if active[user.username] >= PER_USER_CALLS:
            error = _error(_BUSY, "Too many MCP requests are in progress. Try again soon.")
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, status_code=429)
        active[user.username] += 1
        try:
            raw = await _read_body(request)
            if raw is None:
                error = _error(_INVALID_REQUEST, "The MCP request exceeds the supported size.")
                return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, status_code=413)
            # Only the Mac app's import asks for a whole read: one provider read
            # for each import. A model's call through the same desktop token
            # sends no import header, so it keeps the paged answers.
            whole = user.desktop and request.headers.get(WHOLE_READ_HEADER) == WHOLE_READ_VALUE
            return await anyio.to_thread.run_sync(_serve, user, connection_id, raw, whole, limiter=limiter)
        finally:
            active[user.username] -= 1
            if not active[user.username]:
                del active[user.username]

    return router
