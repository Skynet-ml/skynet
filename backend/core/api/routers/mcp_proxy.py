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
``tools/list`` hides no tool. This route cannot show a prompt, so a
``tools/call`` that needs an approval is refused, with a tool result with
``isError`` that says why: a tool in ``approve`` or ``prompt`` mode, and a tool
in ``auto`` mode whose MCP annotations do not mark it as safe, as Codex's
``requires_mcp_tool_approval`` does. The model gateway applies the same policy
function and broker (SKY-1253).

A chat on the Mac asks the person itself. After the click, the Mac app gets a
one-call approval from ``POST /desktop/v1/connectors/{connection_id}/approvals``
and sends it with the call (:mod:`core.billing.mcp_call_approvals`). A call
with a valid approval skips the two checks above, but not the check for a
disabled connection. Only a desktop token can get or send an approval.
Optimization runs send none.

When the token is not usable, a ``tools/call`` answers a tool result with
``isError`` and Codex's ``_meta._codex_apps.connector_auth_failure`` object,
so the agent sees a tool failure and the reconnect URL (SKY-1253). Hosted runs
get the same result from the model gateway. Other methods answer a JSON-RPC
error whose ``data.reason`` is ``missing_link``, ``oauth_upgrade_required`` or
``reauthentication_required`` and whose ``data.reconnect_url`` is the web
connectors page for the connection.

A dataset connection (SKY-1240) has no token and no server: the route serves
its tools in process with :class:`DatasetToolsBroker`, under the same policy.
A Notion or Hugging Face connection also serves the dataset tools of its
provider when the user linked that provider. Skynet's dataset tools only
read, so the policy treats them as read-only. A dead connector credential
answers ``reauthentication_required`` with the connectors page alone as the
reconnect URL, because only that page renews the credential.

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
from typing import Annotated, Any, NamedTuple
from urllib.parse import urlencode

import anyio.to_thread
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...billing import mcp_call_approvals
from ...billing.mcp_broker import (
    ALLOWED_METHODS,
    DEFAULT_TIMEOUT_SECONDS,
    MAX_REQUEST_BYTES,
    NO_ANSWER,
    NOT_SENT,
    ORIGIN_KEY,
    SERVER_ANSWERED,
    EndpointResolutionError,
    McpEndpointAuthError,
    McpNoAnswerError,
    McpServerError,
    McpToolBlockedError,
    McpToolRefusalError,
    McpToolsBroker,
)
from ...billing.mcp_oauth_client import (
    ANNOTATIONS_UNKNOWN,
    KIND_DATASET,
    SKYNET_META_KEY,
    ConnectionView,
    ConnectorToolsBroker,
    McpOAuthError,
    access_token_and_url,
    auto_would_run,
    connections_engine,
    get_connection,
    mark_needs_auth,
    tool_approval_mode,
    touch_connection,
    unattended_tool_refusal,
)
from ...billing.mcp_server_presets import DATASET_TOOL_NAMES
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
from ..desktop_auth import DesktopPrincipal, get_desktop_principal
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
AUTH_REASONS = {
    "mcp_connection.not_connected": MISSING_LINK,
    "mcp_connection.reauth_required": REAUTHENTICATION_REQUIRED,
    "mcp_connection.vault_key_changed": REAUTHENTICATION_REQUIRED,
}

DesktopDep = Annotated[DesktopPrincipal, Depends(get_desktop_principal("connectors"))]


class CallApprovalRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)
    tool: str = Field(min_length=1, max_length=1024)
    arguments_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class CallApprovalResponse(BaseModel):
    approval: str


class _CallApproval(NamedTuple):
    """The approval secret and the chat that a Mac sent with a call."""

    secret: str
    conversation_id: str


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
    # The error can repeat a tool name with a lone surrogate, which only ASCII JSON can hold.
    return Response(content=json.dumps(payload), media_type="application/json")


def _error(code: int, message: str, origin: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a JSON-RPC error object that says where the failure comes from.

    Args:
        code: The JSON-RPC error code.
        message: A token-free English message.
        origin: ``NOT_SENT`` when Skynet refused or failed before the request left,
            ``NO_ANSWER`` when it left and got no readable answer, or
            ``SERVER_ANSWERED`` when the message is the server's own.
        data: Optional machine-readable details.

    Returns:
        The error object.
    """
    return {"code": code, "message": message, "data": {**(data or {}), ORIGIN_KEY: origin}}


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


def connector_title(title: str, name: str) -> str:
    """Return the connector name the user sees in Settings.

    Args:
        title: The connection's title, which an old row can have empty.
        name: The connection's name.

    Returns:
        The title, else the name.
    """
    return title or name


def connector_auth_failure(
    connection_id: str,
    title: str,
    reason: str,
    message: str,
    error_code: str,
    app_url: str | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Build the tool result for a ``tools/call`` whose connector sign-in is not usable.

    The hosted proxy and hosted runs in the model gateway both answer with it (SKY-1253).

    Args:
        connection_id: The connection id.
        title: The connector title the user sees.
        reason: ``missing_link``, ``oauth_upgrade_required`` or ``reauthentication_required``.
        message: A token-free English message.
        error_code: A stable code for the failure.
        app_url: The web app base URL. The default is this deployment's public app URL.
        url: The page where the user signs in again. The default is the
            connection's own page.

    Returns:
        A tool result with ``isError`` and Codex's ``connector_auth_failure``.
    """
    url = url or reconnect_url(connection_id, app_url)
    # The field names match Codex's ``connector_auth_failure``. It has no
    # ``error_http_status_code``: the broker's error does not keep the status,
    # and Codex skips an empty field (``skip_serializing_if = Option::is_none``).
    failure = {
        "is_auth_failure": True,
        "connector_id": connection_id,
        "connector_name": title,
        "install_url": url,
        "auth_reason": reason,
        "link_id": connection_id,
        "error_code": error_code,
        "error_action": "reconnect",
    }
    return {
        "content": [{"type": "text", "text": f"{message} Sign in to the connector {title} again at {url}."}],
        "isError": True,
        "_meta": {"_codex_apps": {"connector_auth_failure": failure}},
    }


def approval_required_meta(tool: str, mode: str, safe: bool | None) -> dict[str, Any]:
    """Build the ``_meta`` mark of a tool result that the approval policy refused.

    On the Mac, a run calls the connector through this proxy. A mode change
    during the run reaches the Mac only as this result, so the mark lets the
    Mac write its ``connector.approval_required`` notice (SKY-1253).

    Args:
        tool: The tool name.
        mode: The tool's approval mode.
        safe: Whether Auto would let the tool run, or ``None`` when not known.

    Returns:
        The ``_meta`` object.
    """
    return {SKYNET_META_KEY: {"approval_required": {"tool": tool, "approval": mode, "auto_would_run": safe}}}


def _auth_error(
    identity: Any,
    view: ConnectionView,
    method: str,
    reason: str,
    message: str,
    *,
    error_code: str,
    origin: str,
    url: str | None = None,
) -> Response:
    """Answer an auth failure with its reason and the page where the user signs in again.

    Args:
        identity: The request id.
        view: The connection.
        method: The JSON-RPC method.
        reason: ``missing_link``, ``oauth_upgrade_required`` or ``reauthentication_required``.
        message: A token-free English message.
        error_code: A stable code for the failure.
        origin: Where the failure comes from, as in :func:`_error`.
        url: The page where the user signs in again. The default is the
            connection's own page.

    Returns:
        For ``tools/call``, a tool result with ``isError`` and Codex's
        ``connector_auth_failure``; else the JSON-RPC error answer.
    """
    if method != "tools/call":
        data = {"reason": reason, "reconnect_url": url or reconnect_url(view.id)}
        return _reply(identity, error=_error(_AUTH_REQUIRED, message, origin, data))
    title = connector_title(view.title, view.name)
    return _reply(identity, connector_auth_failure(view.id, title, reason, message, error_code, url=url))


def _disabled(identity: Any, view: ConnectionView) -> Response:
    """Answer a call to a connection that the user turned off.

    Args:
        identity: The request id.
        view: The connection.

    Returns:
        The JSON-RPC error answer.
    """
    message = t_en("mcp_connection.disabled", name=connector_title(view.title, view.name))
    return _reply(identity, error=_error(_DISABLED, message, NOT_SENT, {"reason": "disabled"}))


def _policy_refusal(
    identity: Any, view: ConnectionView, method: str, params: dict[str, Any], approved: bool = False
) -> Response | None:
    """Apply the connection's policy: a disabled connection, or a tool that is not in ``auto`` mode.

    An ``auto`` tool passes here; the broker's gate then checks its annotations.

    Args:
        identity: The request id.
        view: The connection, as one read saw it.
        method: The JSON-RPC method.
        params: The JSON-RPC params.
        approved: A person approved this call, so the tool's mode does not stop it.

    Returns:
        The JSON-RPC error answer for a disabled connection, a tool result with
        ``isError`` for a tool that needs a person, or ``None`` when the policy
        allows the call.
    """
    if not view.enabled:
        return _disabled(identity, view)
    tool = str(params.get("name") or "")
    if approved or method != "tools/call" or tool_approval_mode(view.tool_approvals, tool) == "auto":
        return None
    # The tools are not listed yet, so the text cannot say whether Auto would help.
    title = connector_title(view.title, view.name)
    refusal = unattended_tool_refusal(view.tool_approvals, title, tool, ANNOTATIONS_UNKNOWN)
    if refusal is None:
        return None
    return _reply(
        identity,
        {
            "content": [{"type": "text", "text": refusal[1]}],
            "isError": True,
            "_meta": approval_required_meta(tool, refusal[0], None),
        },
    )


def tool_annotations(broker: McpToolsBroker, tool: str) -> Any:
    """Return the MCP annotations of one tool that a broker listed.

    Args:
        broker: The connection's broker, after it listed the tools.
        tool: The MCP tool name.

    Returns:
        The ``annotations`` object, or ``None`` when the listing had none.
    """
    if isinstance(broker, DatasetToolsBroker):
        if tool in DATASET_TOOL_NAMES:
            # Skynet's own dataset tools only browse and read, and their
            # definitions carry no annotations.
            return {"readOnlyHint": True}
        if broker.remote is None:
            return None
        broker = broker.remote
    # A local server's broker keeps no annotations, so it has no lookup.
    listed = getattr(broker, "tool_annotations", None)
    return listed(tool) if listed is not None else None


def _annotation_gate(view: ConnectionView, broker: McpToolsBroker, refused: list[dict[str, Any]]) -> Any:
    """Build the broker gate that refuses an ``auto`` tool whose annotations do not mark it as safe.

    Args:
        view: The connection, as the last read saw it.
        broker: The broker that lists the tools first.
        refused: Gets the ``_meta`` mark of a refusal, which the broker's own result cannot carry.

    Returns:
        The gate for :class:`McpToolsBroker`.
    """

    def gate(call_id: str, tool: str, arguments: dict[str, Any]) -> bool:
        """Run the tool only when the shared policy allows it with its listed annotations.

        Args:
            call_id: The tool call id.
            tool: The tool name.
            arguments: The tool arguments.

        Returns:
            ``True`` when the tool may run.

        Raises:
            McpToolBlockedError: When the tool needs a person, so the broker
                answers a tool result with ``isError`` and the reason.
        """
        title = connector_title(view.title, view.name)
        annotations = tool_annotations(broker, tool)
        refusal = unattended_tool_refusal(view.tool_approvals, title, tool, annotations)
        if refusal is not None:
            refused.append(approval_required_meta(tool, refusal[0], auto_would_run(annotations)))
            raise McpToolBlockedError(refusal[1])
        return True

    return gate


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


def _serve(
    user: AuthenticatedUser,
    connection_id: str,
    raw: bytes,
    whole_reads: bool = False,
    approval: _CallApproval | None = None,
) -> Response:
    """Check one JSON-RPC request against the connection's policy and forward it.

    Args:
        user: The caller.
        connection_id: Connection id from the path.
        raw: The request body.
        whole_reads: Answer a dataset read with ``"all": true`` with every row;
            only a Mac import request sets it.
        approval: The one-call approval that a Mac sent, or ``None``.

    Returns:
        The JSON-RPC answer, or an empty 202 for a notification.

    Raises:
        DomainError: 404 ``mcp_connection.not_found`` for an unknown connection
            or one that belongs to another user.
    """
    view = get_connection(user.username, connection_id)
    if view is None:
        raise DomainError("mcp_connection.not_found", status=404, params={ORIGIN_KEY: NOT_SENT})
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        return _reply(None, error=_error(_PARSE_ERROR, "The request body is not valid JSON.", NOT_SENT))
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _reply(None, error=_error(_INVALID_REQUEST, "The request is not one MCP JSON-RPC request.", NOT_SENT))
    identity, method, params = message.get("id"), message["method"], message.get("params") or {}
    if method not in ALLOWED_METHODS:
        return _reply(identity, error=_error(_METHOD_NOT_FOUND, "Method not found.", NOT_SENT))
    if not isinstance(params, dict):
        return _reply(identity, error=_error(_INVALID_PARAMS, "The request params must be a JSON object.", NOT_SENT))
    arguments = params.get("arguments")
    # An approval that does not match counts as none, so the normal checks below decide.
    approved = (
        approval is not None
        and method == "tools/call"
        and (arguments is None or isinstance(arguments, dict))
        and mcp_call_approvals.consume(
            approval.secret,
            user.username,
            approval.conversation_id,
            view.id,
            str(params.get("name") or ""),
            arguments,
        )
    )
    refusal = _policy_refusal(identity, view, method, params, approved)
    if refusal is not None:
        return refusal
    provider = dataset_provider(view.kind, view.preset)
    if view.kind == KIND_DATASET:
        if provider is None:
            return _reply(
                identity, error=_error(_INTERNAL_ERROR, "The dataset connection names no known provider.", NOT_SENT)
            )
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
        return _dispatch(message, view, broker, user.username, approved=approved)
    try:
        # One row read gives the token and the server that issued it, so the
        # token never goes to another URL. It also stamps ``last_used_at``.
        token, token_url = access_token_and_url(user.username, view.name)
    except McpOAuthError as error:
        if error.code == "mcp_connection.disabled":
            return _disabled(identity, view)
        reason = AUTH_REASONS.get(error.code)
        if reason is not None:
            return _auth_error(identity, view, method, reason, error.message, error_code=error.code, origin=NOT_SENT)
        return _reply(identity, error=_error(_INTERNAL_ERROR, error.message, NOT_SENT))
    # The policy above comes from an earlier read. A sign-in to another URL, or
    # a disconnect and re-add under the same name, between the two reads would
    # run the new server's tools under the old policy, so fail closed. A policy
    # edit in that window must also apply, so check the policy again.
    current = get_connection(user.username, connection_id)
    if current is None or token_url != view.server_url or current.server_url != view.server_url:
        return _reply(
            identity, error=_error(_INTERNAL_ERROR, "The connection changed. Send the request again.", NOT_SENT)
        )
    refusal = _policy_refusal(identity, current, method, params, approved)
    if refusal is not None:
        return refusal
    try:
        remote = ConnectorToolsBroker(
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
    return _dispatch(message, current, broker, user.username, token, approved=approved)


def _failed(identity: Any, view: ConnectionView, error: ValueError) -> Response:
    """Answer a broker failure with a token-free message.

    Args:
        identity: The request id.
        view: The connection.
        error: The failure.

    Returns:
        The JSON-RPC error answer.
    """
    origin, text = NO_ANSWER, "The MCP server could not complete the request."
    if isinstance(error, McpNoAnswerError | McpToolRefusalError) and not error.sent:
        # The server's words stay out: here they would read as Skynet's own.
        origin, text = NOT_SENT, "The MCP server failed before Skynet sent it the request."
    elif isinstance(error, McpServerError | McpToolRefusalError) and error.words:
        # The broker already made the server's words safe. The reason stays out: only the proxy names one.
        origin, text = SERVER_ANSWERED, error.words
    elif type(error) in (ValueError, EndpointResolutionError):
        # The broker's own refusals are fixed, token-free sentences, and it raises them before the request
        # leaves. A subclass, such as a pydantic validation error, can quote the server's answer.
        origin, text = NOT_SENT, str(error)
    logger.warning("The MCP proxy call for connection %s failed: %s", view.id, type(error).__name__)
    return _reply(identity, error=_error(_INTERNAL_ERROR, text, origin))


def _dispatch(
    message: dict[str, Any],
    view: ConnectionView,
    broker: McpToolsBroker,
    username: str,
    token: str | None = None,
    *,
    approved: bool = False,
) -> Response:
    """Send one checked JSON-RPC request through a broker and answer it.

    Args:
        message: The JSON-RPC request.
        view: The connection.
        broker: The connection's broker.
        username: The caller.
        token: The provider token that the broker sends, or ``None`` for a dataset connection.
        approved: A person approved this call, so the tool's annotations do not stop it.

    Returns:
        The JSON-RPC answer, or an empty 202 for a notification.
    """
    identity, method = message.get("id"), message["method"]
    refused: list[dict[str, Any]] = []
    broker.authorize_tool = None if approved else _annotation_gate(view, broker, refused)
    try:
        answer = broker.dispatch(message)
    except DatasetCredentialError as error:
        # The connector credential died, not this row's sign-in: the row's own
        # token still works, so it stays connected, and only the connectors
        # page can renew the credential.
        return _auth_error(
            identity,
            view,
            method,
            REAUTHENTICATION_REQUIRED,
            str(error),
            error_code="dataset.credential_invalid",
            origin=SERVER_ANSWERED,
            url=reconnect_url(""),
        )
    except McpEndpointAuthError as error:
        if error.insufficient_scope:
            return _auth_error(
                identity,
                view,
                method,
                OAUTH_UPGRADE_REQUIRED,
                str(error),
                error_code="mcp_endpoint.insufficient_scope",
                origin=SERVER_ANSWERED,
            )
        if token is not None:
            mark_needs_auth(username, view.id, token)
        return _auth_error(
            identity,
            view,
            method,
            REAUTHENTICATION_REQUIRED,
            str(error),
            error_code="mcp_endpoint.unauthorized",
            origin=SERVER_ANSWERED,
        )
    except ValueError as error:
        return _failed(identity, view, error)
    if answer.status == 202:
        return Response(status_code=202)
    body = json.loads(answer.body) if refused else None
    if isinstance(body, dict) and isinstance(body.get("result"), dict):
        body["result"]["_meta"] = refused[0]
        return Response(content=json.dumps(body), media_type="application/json")
    return Response(content=answer.body, media_type="application/json")


def create_mcp_proxy_router() -> APIRouter:
    """Build the hosted MCP proxy route and the route for its one-call approvals.

    Returns:
        A router with ``POST /v1/mcp/{connection_id}`` and
        ``POST /desktop/v1/connectors/{connection_id}/approvals``.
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
            error = _error(_BUSY, "Too many MCP requests are in progress. Try again soon.", NOT_SENT)
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, status_code=429)
        active[user.username] += 1
        try:
            raw = await _read_body(request)
            if raw is None:
                error = _error(_INVALID_REQUEST, "The MCP request exceeds the supported size.", NOT_SENT)
                return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, status_code=413)
            # Only the Mac app's import asks for a whole read: one provider read
            # for each import. A model's call through the same desktop token
            # sends no import header, so it keeps the paged answers.
            whole = user.desktop and request.headers.get(WHOLE_READ_HEADER) == WHOLE_READ_VALUE
            secret = request.headers.get(mcp_call_approvals.APPROVAL_HEADER)
            chat = request.headers.get(mcp_call_approvals.CHAT_HEADER)
            approval = _CallApproval(secret, chat) if user.desktop and secret and chat else None
            return await anyio.to_thread.run_sync(_serve, user, connection_id, raw, whole, approval, limiter=limiter)
        finally:
            active[user.username] -= 1
            if not active[user.username]:
                del active[user.username]

    @router.post(
        "/desktop/v1/connectors/{connection_id}/approvals",
        response_model=CallApprovalResponse,
        summary="Approve one connector tool call that a person allowed in a chat of the desktop app",
    )
    def approve_call(connection_id: str, payload: CallApprovalRequest, principal: DesktopDep) -> CallApprovalResponse:
        """Issue one approval, bound to the caller, the chat, the connection, the tool and the arguments.

        Args:
            connection_id: Connection id.
            payload: The chat, the tool and the hash of the exact arguments.
            principal: The computer's desktop token.

        Returns:
            The approval secret, to send with the call.

        Raises:
            DomainError: 401 or 403 without a desktop token with ``connectors``;
                404 for an unknown or foreign connection; 409 for a disabled one.
        """
        view = get_connection(principal.username, connection_id)
        if view is None:
            raise DomainError("mcp_connection.not_found", status=404)
        if not view.enabled:
            raise DomainError("mcp_connection.disabled", status=409, name=connector_title(view.title, view.name))
        secret = mcp_call_approvals.issue(
            principal.username, payload.conversation_id, view.id, payload.tool, payload.arguments_hash
        )
        return CallApprovalResponse(approval=secret)

    return router
