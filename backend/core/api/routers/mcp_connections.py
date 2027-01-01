"""The connectors API: one list of remote MCP server connections for the web app and the Mac app.

``POST /mcp/connections`` adds a connection from a preset or an HTTPS URL and
returns the server's sign-in URL, or connects at once a server that needs no
sign-in or that takes the access key in the request. The browser comes back to ``GET
/mcp/connections/callback``, which has no Skynet session. It checks the state
and the issuer, keeps the code on the server and sends the browser back to the
web app or to the Mac app with a one-time completion handle (SKY-1232). The
signed-in owner then posts the handle to ``POST
/mcp/connections/{id}/finish``, which trades the code for tokens. So a sign-in
URL that another account started cannot attach the user's MCP account to that
account. No redirect carries a code or a token. A run payload names the connection in ``env_connectors``,
and the broker on the parent adds the token to each tool call, so the token
never reaches the box.

A ``dataset`` preset is a dataset provider (SKY-1240). It signs in with the
provider's own OAuth app and its registered connectors callback, which ends
the same way, with a handle; or it links with pasted credentials that the
provider checks first.

Every route except the callback accepts the web session and the Mac desktop
token with the ``connectors`` scope.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, StringConstraints

from ...billing.mcp_broker import DEFAULT_TIMEOUT_SECONDS, McpEndpointAuthError, McpToolsBroker
from ...billing.mcp_oauth_client import (
    CLIENT_MAC,
    CLIENT_MAC_STAGING,
    CLIENT_WEB,
    DEFAULT_MODE_KEY,
    KIND_DATASET,
    KIND_REMOTE,
    REGISTRATION_KEY,
    REGISTRATION_NONE,
    STATUS_CONNECTED,
    STATUS_FAILED,
    STATUS_NEEDS_AUTH,
    STATUS_PENDING,
    ConnectionView,
    McpOAuthError,
    access_token_and_url,
    authorize_connection,
    callback_client,
    callback_error_key,
    complete_connection,
    connect_with_key,
    connections_engine,
    disconnect,
    get_connection,
    list_connections,
    mark_needs_auth,
    pending_connection_id,
    preset_ready,
    redeem_handle,
    retry_without_scope,
    set_enabled,
    set_tool_approval,
    sign_out,
    start_connection,
    start_dataset_connection,
    tool_approval_mode,
)
from ...billing.mcp_server_presets import PRESETS
from ...config import settings
from ...connectors import huggingface as hf
from ...connectors import oauth as provider_oauth
from ...connectors import registry
from ...connectors.credentials import refuse_mac_repo_host
from ...connectors.dataset_mcp import PROVIDERS as DATASET_PROVIDERS
from ...connectors.dataset_mcp import (
    REPOSITORY_HOSTS,
    TOOL_NAMES,
    DatasetToolsBroker,
    dataset_provider,
    is_linked,
    link_connection,
    tool_definitions,
)
from ...connectors.transport import label
from ...connectors.vault import ConnectorVault
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import resolve_desktop_session_principal
from ..errors import DomainError
from ..token_hashing import DESKTOP_TOKEN_PREFIX

# Each Mac app has its own URL scheme, so the result goes to the app that started
# the sign-in when the release and the staging app are both installed (SKY-1303).
_MAC_CALLBACK_URLS = {
    CLIENT_MAC: "skynet://connectors/callback",
    CLIENT_MAC_STAGING: "skynet-staging://connectors/callback",
}
_AUTHORIZED = "authorized"
# These failures mean the user must sign in again before the server answers.
_NEEDS_AUTH_CODES = frozenset(
    {"mcp_connection.not_connected", "mcp_connection.reauth_required", "mcp_connection.vault_key_changed"}
)

ClientApp = Literal["web", "mac", "mac-staging"]
ToolApproval = Literal["auto", "prompt", "approve"]
ToolName = Annotated[str, StringConstraints(min_length=1, max_length=128)]
# A service account key or a private key in PEM is a few kilobytes.
CredentialField = Annotated[str, StringConstraints(max_length=64)]
CredentialValue = Annotated[str, StringConstraints(max_length=16384)]


# One preset of the directory, marked when the caller has it connected.
class McpDirectoryEntryResponse(BaseModel):
    name: str
    title: str
    url: str
    category: str
    connected: bool


# The presets a user can connect with one click.
class McpDirectoryResponse(BaseModel):
    presets: list[McpDirectoryEntryResponse]


# One connection, without tokens.
class McpConnectionResponse(BaseModel):
    id: str
    name: str
    title: str
    server_url: str
    status: str
    enabled: bool
    last_error: str | None
    tool_approvals: dict[str, str]
    kind: str
    preset: str | None
    uses_key: bool
    signed_in: bool


# The caller's connections, by name.
class McpConnectionListResponse(BaseModel):
    connections: list[McpConnectionResponse]


# Add a connection from a preset, or from a name and an HTTPS MCP server URL.
# A ``dataset`` preset is a dataset provider: it signs in with the provider's
# own OAuth app, or links with ``credentials`` (SKY-1240). A typed URL with
# ``credentials.token`` connects with that access key and no sign-in.
# ``tool_approvals`` gives a new remote connection its first modes, so a server
# that moves here from the Mac is never looser for a moment. ``*`` is the default.
# ``must_be_new`` refuses a name that a connection has already, so that move never
# changes a connection that the Mac did not know of. A ``dataset`` connection refuses both.
class McpConnectionCreateRequest(BaseModel):
    preset: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, max_length=40)
    url: str | None = Field(default=None, max_length=2048)
    title: str | None = Field(default=None, max_length=200)
    client: ClientApp = CLIENT_WEB
    kind: Literal["remote", "dataset"] = "remote"
    credentials: dict[CredentialField, CredentialValue] | None = Field(default=None, max_length=20)
    tool_approvals: dict[ToolName, ToolApproval] | None = Field(default=None, max_length=500)
    must_be_new: bool = False


# Start a new sign-in for a connection.
class McpConnectionReconnectRequest(BaseModel):
    client: ClientApp = CLIENT_WEB


# The connection and the URL where the browser signs in, or no URL when the server needs no
# sign-in or pasted credentials linked it.
class McpConnectionStartResponse(BaseModel):
    connection: McpConnectionResponse
    authorize_url: str | None


# The one-time completion handle from the callback redirect.
class McpConnectionFinishRequest(BaseModel):
    handle: str = Field(min_length=1, max_length=128)


# Turn a connection on or off, or set the approval mode of some tools.
class McpConnectionUpdateRequest(BaseModel):
    enabled: bool | None = None
    # A cap, so one request cannot start an unbounded number of row writes.
    tool_approvals: dict[ToolName, ToolApproval] | None = Field(default=None, max_length=500)


# One tool of the server, with how a run may call it.
class McpToolResponse(BaseModel):
    name: str
    description: str | None = None
    approval: str


# The tools that the server lists.
class McpToolListResponse(BaseModel):
    tools: list[McpToolResponse]


def get_connectors_user(request: Request, authorization: str | None = Header(default=None)) -> AuthenticatedUser:
    """Accept the web session, or a Mac desktop token with the ``connectors`` scope.

    Args:
        request: Incoming request.
        authorization: HTTP Authorization header.

    Returns:
        The caller. A desktop caller is never an admin.

    Raises:
        DomainError: 401 for a missing or invalid credential, or for a desktop
            token without the ``connectors`` scope.
    """
    token = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not (authorization or "").startswith("Bearer ") or not token.startswith(DESKTOP_TOKEN_PREFIX):
        return get_authenticated_user(request, authorization)
    principal = resolve_desktop_session_principal(request, token, "connectors")
    request.state.auth_channel = "desktop"
    return AuthenticatedUser(username=principal.username, role="user", groups=(), desktop=True)


UserDep = Annotated[AuthenticatedUser, Depends(get_connectors_user)]


def _http_error(error: McpOAuthError) -> DomainError:
    """Turn a sign-in failure into its HTTP answer.

    A ``DomainError`` puts ``code`` and ``params`` at the top of the error
    envelope, where the clients read them to show the localized message.

    Args:
        error: The failure with its i18n key and params.

    Returns:
        The exception to raise.
    """
    return DomainError(error.code, status=error.status, params=error.params)


def _signed_in(view: ConnectionView) -> bool:
    """Tell whether a connection holds an OAuth sign-in, which the user can end.

    Args:
        view: The token-free connection.

    Returns:
        ``False`` for a dataset connection, an access key, and a server that needs no sign-in.
    """
    return (
        view.kind == KIND_REMOTE
        and view.status == STATUS_CONNECTED
        and view.client_registration not in (REGISTRATION_KEY, REGISTRATION_NONE)
    )


def _response(view: ConnectionView) -> McpConnectionResponse:
    """Describe one connection for the clients.

    Args:
        view: The token-free connection.

    Returns:
        The response item.
    """
    # A dataset row of a provider that is no longer a dataset provider serves
    # no tools; its stored status stays, and its preset connects it again (SKY-1321).
    retired = view.kind == KIND_DATASET and dataset_provider(view.kind, view.preset) is None
    return McpConnectionResponse(
        id=view.id,
        name=view.name,
        title=view.title,
        server_url=view.server_url,
        status=STATUS_NEEDS_AUTH if retired else view.status,
        enabled=view.enabled,
        last_error=view.last_error,
        tool_approvals=view.tool_approvals,
        kind=view.kind,
        preset=view.preset,
        uses_key=view.client_registration == REGISTRATION_KEY,
        signed_in=_signed_in(view),
    )


def _tool_list(view: ConnectionView, tools: list[dict]) -> McpToolListResponse:
    """Describe a connection's tools with the approval mode of each.

    Args:
        view: The connection.
        tools: The MCP tool definitions.

    Returns:
        The response.
    """
    return McpToolListResponse(
        tools=[
            McpToolResponse(
                name=tool["name"],
                description=tool.get("description"),
                approval=tool_approval_mode(view.tool_approvals, tool["name"]),
            )
            for tool in tools
            # The row default's key is not a tool, so Settings cannot show or set it.
            if tool["name"] != DEFAULT_MODE_KEY
        ]
    )


def _owned(user: AuthenticatedUser, connection_id: str) -> ConnectionView:
    """Return the caller's connection, or answer 404.

    Args:
        user: The caller.
        connection_id: Connection id from the path.

    Returns:
        The connection.

    Raises:
        DomainError: 404 ``not_found`` when it does not exist or belongs to another user.
    """
    view = get_connection(user.username, connection_id)
    if view is None:
        raise DomainError("mcp_connection.not_found", status=404)
    return view


def _refuse_mac_remote() -> None:
    """Stop a remote MCP sign-in on the Mac, so no remote server token is kept there.

    The Mac app adds and signs in remote servers on the linked hosted account,
    through the hosted proxy, so the Mac and the web show the same servers.

    Raises:
        DomainError: 409 ``mcp_connection.mac_uses_hosted`` in ``local_mode``.
    """
    if settings.local_mode:
        raise DomainError("mcp_connection.mac_uses_hosted", status=409)


def _start(
    user: AuthenticatedUser,
    request: Request,
    name: str,
    url: str,
    *,
    preset: str | None,
    title: str | None,
    client: str,
    tool_approvals: dict[ToolName, ToolApproval] | None = None,
    must_be_new: bool = False,
) -> McpConnectionStartResponse:
    """Start a sign-in and return the connection with its sign-in URL.

    Args:
        user: The caller.
        request: Incoming request, for the callback URL.
        name: Connector name.
        url: MCP server URL.
        preset: Preset name, or ``None`` for a URL the user typed.
        title: Name the clients show, or ``None`` for the default.
        client: ``web``, ``mac`` or ``mac-staging``.
        tool_approvals: The first tool modes of a new connection.
        must_be_new: Refuse the name when any connection has it.

    Returns:
        The connection and the authorization URL, or no URL when the server needs no sign-in.

    Raises:
        DomainError: The sign-in failure, with its key and status.
    """
    redirect_uri = str(request.url_for("mcp_connection_callback"))
    try:
        authorize_url = start_connection(
            user.username,
            name,
            url,
            redirect_uri,
            preset=preset,
            title=title,
            client=client,
            tool_approvals=tool_approvals,
            must_be_new=must_be_new,
        )
    except McpOAuthError as error:
        raise _http_error(error) from error
    view = next((item for item in list_connections(user.username) if item.name == name), None)
    if view is None:
        raise DomainError("mcp_connection.not_found", status=404)
    return McpConnectionStartResponse(connection=_response(view), authorize_url=authorize_url)


def _start_with_key(user: AuthenticatedUser, body: McpConnectionCreateRequest) -> McpConnectionStartResponse:
    """Connect a typed server URL with the access key the user pasted.

    Args:
        user: The caller.
        body: The name, the URL and ``credentials.token``. A preset signs in with OAuth and takes no key.

    Returns:
        The connected connection, with no sign-in URL.

    Raises:
        DomainError: The failure, with its key and status.
    """
    if body.preset is not None or not body.name or not body.url or body.credentials is None:
        raise _http_error(McpOAuthError("mcp_connection.invalid_request", 422))
    try:
        connect_with_key(
            user.username,
            body.name,
            body.url,
            body.credentials.get("token", "").strip(),
            title=body.title,
            tool_approvals=body.tool_approvals,
            must_be_new=body.must_be_new,
        )
    except McpOAuthError as error:
        raise _http_error(error) from error
    view = next((item for item in list_connections(user.username) if item.name == body.name), None)
    if view is None:
        raise DomainError("mcp_connection.not_found", status=404)
    return McpConnectionStartResponse(connection=_response(view), authorize_url=None)


def _serving(username: str, provider: str) -> ConnectionView:
    """Return the connection that serves a linked dataset provider.

    Args:
        username: The caller.
        provider: Dataset provider slug.

    Returns:
        The provider's dataset connection, or the remote connection of its preset.

    Raises:
        DomainError: 409 ``name_reserved`` when a connection of another server
            holds the provider's name, so the provider has no connection.
    """
    for view in list_connections(username):
        if dataset_provider(view.kind, view.preset) == provider and view.status != STATUS_PENDING:
            return view
    raise DomainError("mcp_connection.name_reserved", status=409, params={"name": provider})


def _check_name_free(username: str, provider: str) -> None:
    """Refuse a dataset link that would get no connection, before anything is stored.

    Args:
        username: The caller.
        provider: Dataset provider slug.

    Raises:
        DomainError: 409 ``name_reserved`` when no connection serves the
            provider and a connection of another server holds its name.
    """
    views = list_connections(username)
    if any(dataset_provider(view.kind, view.preset) == provider and view.status != STATUS_PENDING for view in views):
        return
    if any(view.name == provider and view.preset != provider for view in views):
        raise DomainError("mcp_connection.name_reserved", status=409, params={"name": provider})


def _link_dataset_credentials(username: str, provider: str, fields: dict[str, str]) -> ConnectionView:
    """Check pasted credentials with the provider, keep them in the vault and link the connection.

    Args:
        username: The caller.
        provider: Dataset provider slug.
        fields: The provider's credential fields; Hugging Face takes ``token``.

    Returns:
        The connection that serves the provider.

    Raises:
        DomainError: The provider's refusal (nothing is saved then); 503 when
            the vault key is unset; 409 ``name_reserved`` as in :func:`_serving`.
    """
    engine = connections_engine()
    _check_name_free(username, provider)
    if provider == hf.PROVIDER:
        secret = fields.get("token", "").strip()
        if not secret:
            raise DomainError("connectors.hf_invalid_token", status=400)
        method, account = "token", hf.verify_token(secret)
    else:
        credential = registry.get_provider(provider).verify_credentials(fields)
        secret, method, account = credential.secret, credential.auth_method, credential.account_label
    known = {} if is_linked(engine, username, provider) else None
    ConnectorVault(engine).save(username, provider, access_token=secret, auth_method=method, account_label=account)
    link_connection(engine, username, provider, approvals=known)
    return _serving(username, provider)


def _start_dataset(user: AuthenticatedUser, request: Request, provider: str, client: str) -> McpConnectionStartResponse:
    """Start a dataset provider's sign-in through its own OAuth app and registered callback.

    Args:
        user: The caller.
        request: Incoming request, for the provider callback URL.
        provider: Dataset provider slug.
        client: ``web``, ``mac`` or ``mac-staging``.

    Returns:
        The pending connection and the provider's authorization URL.

    Raises:
        DomainError: 422 for a provider without OAuth; 503 when its OAuth app
            or the vault is not configured; 409 ``name_reserved``.
    """
    if provider == hf.PROVIDER:
        redirect_uri = settings.hf_oauth_redirect_uri or str(request.url_for("huggingface_oauth_callback"))
        authorize_url = hf.build_authorize_url(user.username, redirect_uri, client=client)
        state = parse_qs(urlsplit(authorize_url).query)["state"][0]
        payload = hf.parse_state(state)
    elif provider in registry.OAUTH_PROVIDERS:
        app = registry.get_provider(provider).oauth_app()
        redirect_uri = provider_oauth.registered_redirect_uri(provider) or str(
            request.url_for("connector_oauth_callback", provider=provider)
        )
        authorize_url = provider_oauth.build_authorize_url(app, user.username, redirect_uri, client=client)
        state = parse_qs(urlsplit(authorize_url).query)["state"][0]
        payload = provider_oauth.parse_state(app, state)
    else:
        raise _http_error(McpOAuthError("mcp_connection.invalid_request", 422))
    try:
        connection_id = start_dataset_connection(
            user.username,
            provider,
            state,
            title=label(provider),
            client=client,
            verifier=payload["v"],
            redirect_uri=redirect_uri,
        )
    except McpOAuthError as error:
        raise _http_error(error) from error
    return McpConnectionStartResponse(connection=_response(_owned(user, connection_id)), authorize_url=authorize_url)


def _finish_dataset(username: str, connection_id: str, pending: dict) -> None:
    """Trade a dataset sign-in's code with the provider's OAuth app, keep the tokens and link the connection.

    A failure deletes the connection when this sign-in made it, so no
    ``pending`` row stays behind; the redeemed handle cannot finish it.

    Args:
        username: The caller, who redeemed the handle.
        connection_id: The connection of the handle.
        pending: The redeemed sign-in from :func:`redeem_handle`.

    Raises:
        DomainError: 400 when the provider refuses the code; 503 when its
            OAuth app or the vault is not configured; 409 ``name_reserved``
            as in :func:`_check_name_free`.
    """
    provider = pending["dataset"]
    code, verifier, redirect_uri = pending["code"], pending["verifier"], pending["redirect_uri"]
    engine = connections_engine()
    try:
        _check_name_free(username, provider)
        if provider == hf.PROVIDER:
            tokens = hf.exchange_code(code, verifier, redirect_uri)
            account = hf.fetch_userinfo(tokens.access_token)
        else:
            module = registry.get_provider(provider)
            tokens = provider_oauth.exchange_code(module.oauth_app(), code, verifier, redirect_uri)
            account = module.fetch_account_label(tokens.access_token)
        known = {} if is_linked(engine, username, provider) else None
        ConnectorVault(engine).save(
            username,
            provider,
            access_token=tokens.access_token,
            auth_method="oauth",
            account_label=account,
            refresh_token=tokens.refresh_token,
            expires_at=tokens.expires_at,
            scopes=tokens.scope,
        )
    except Exception:
        view = get_connection(username, connection_id)
        if view is not None and view.kind == KIND_DATASET and view.status == STATUS_PENDING:
            disconnect(username, view.name)
        raise
    link_connection(engine, username, provider, approvals=known)


def _callback_redirect(client: str, status: str, **params: str) -> RedirectResponse:
    """Send the browser back to the app that started the sign-in.

    Only fixed targets and safe values go into the URL: never a code, a
    token or the server's own error text.

    Args:
        client: ``web``, ``mac`` or ``mac-staging``.
        status: ``authorized`` or ``failed``.
        **params: ``connection`` and ``handle``, or ``error`` with an i18n key and an optional ``connection``.

    Returns:
        A 303 redirect to the web app's connectors settings or to the Mac app.
    """
    mac_callback = _MAC_CALLBACK_URLS.get(client)
    if mac_callback:
        return RedirectResponse(f"{mac_callback}?{urlencode({'status': status, **params})}", status_code=303)
    # The handle goes in the fragment, which the browser sends to no server and no log.
    handle = params.pop("handle", None)
    query = urlencode({"settings": "connectors", "mcp": status, **params})
    fragment = f"#{urlencode({'handle': handle})}" if handle else ""
    return RedirectResponse(f"{settings.app_public_url.rstrip('/')}/?{query}{fragment}", status_code=303)


def end_sign_in(
    client: str, *, code: str | None, state: str | None, iss: str | None, error: str | None
) -> RedirectResponse:
    """Keep the code of a sign-in callback and send the browser back to its app with a handle.

    The MCP callback and, for a dataset preset (SKY-1240), the provider's own
    registered callback both end here.

    Args:
        client: ``web``, ``mac`` or ``mac-staging``.
        code: Authorization code.
        state: The state from the start step.
        iss: The RFC 9207 issuer of the code, when the server sends one.
        error: The server's error code when the user declined or the server refused.

    Returns:
        A redirect with ``authorized``, the connection id and the handle,
        or with ``failed``, an error key and, when the state matched a live
        sign-in, the connection id.
    """
    if error or not code or not state:
        declined = pending_connection_id(state or "")
        ids = {"connection": declined} if declined else {}
        return _callback_redirect(client, STATUS_FAILED, error=callback_error_key(error), **ids)
    try:
        connection_id, handle = authorize_connection(state, code, iss)
    except McpOAuthError as failure:
        ids = {"connection": failure.connection_id} if failure.connection_id else {}
        return _callback_redirect(client, STATUS_FAILED, error=failure.code, **ids)
    return _callback_redirect(client, _AUTHORIZED, connection=connection_id, handle=handle)


def _token_refused(error: BaseException) -> bool:
    """Tell whether the MCP server refused the bearer token.

    The broker raises :class:`McpEndpointAuthError` itself for a 401 or 403,
    so the error arrives unwrapped. The hosted proxy reads the same error, so
    both routes treat one answer the same way: a refusal without
    ``insufficient_scope`` means the grant is gone, for example revoked at the
    provider before expiry. A wider-scope refusal keeps the row connected.

    Args:
        error: The error the broker raised.

    Returns:
        ``True`` when the server refused the token.
    """
    return isinstance(error, McpEndpointAuthError) and not error.insufficient_scope


def create_mcp_connections_router() -> APIRouter:
    """Build the connectors API routes.

    Returns:
        A router under ``/mcp/connections``.
    """
    router = APIRouter()

    @router.get(
        "/mcp/connections",
        response_model=McpConnectionListResponse,
        summary="List the caller's MCP server connections",
    )
    def list_mcp_connections(user: UserDep) -> McpConnectionListResponse:
        """Return the caller's connections without tokens.

        Args:
            user: The caller.

        Returns:
            The connections.
        """
        return McpConnectionListResponse(connections=[_response(view) for view in list_connections(user.username)])

    @router.get(
        "/mcp/connections/directory",
        response_model=McpDirectoryResponse,
        summary="List the MCP server presets, each marked connected or not",
    )
    def mcp_directory(user: UserDep) -> McpDirectoryResponse:
        """Return the presets and whether the caller has each one connected.

        Args:
            user: The caller.

        Returns:
            The directory.
        """
        connected = {
            view.preset
            for view in list_connections(user.username)
            if view.status == STATUS_CONNECTED and view.kind == KIND_REMOTE
        }
        return McpDirectoryResponse(
            presets=[
                McpDirectoryEntryResponse(
                    name=p.name, title=p.title, url=p.url, category=p.category, connected=p.name in connected
                )
                for p in PRESETS.values()
                if preset_ready(p)
            ]
        )

    @router.post(
        "/mcp/connections",
        response_model=McpConnectionStartResponse,
        summary="Add an MCP server connection and start its OAuth sign-in, if the server needs one",
    )
    def add_mcp_connection(
        body: McpConnectionCreateRequest, request: Request, user: UserDep
    ) -> McpConnectionStartResponse:
        """Add a connection from a preset or an HTTPS URL and return its sign-in URL, if any.

        Args:
            body: A preset, or a name and a server URL with an optional access key, and the client app.
            request: Incoming request, for the callback URL.
            user: The caller.

        Returns:
            The pending connection and the authorization URL, or the connected
            connection and no URL when the server needs no sign-in.

        Raises:
            DomainError: 422 for an unknown preset, tool modes for a dataset, a preset whose required
                OAuth client is not configured, a bad name or URL, or a URL
                that resolves to a private or loopback address; 409 when the
                server needs a pre-registered client or a connection has the name
                of one that must be new, ``connectors.mac_uses_git``
                for a repository host's dataset link in the desktop app, or
                ``mcp_connection.mac_uses_hosted`` for a remote server in the desktop app;
                502 when discovery fails.
        """
        if body.kind == KIND_DATASET:
            if body.preset not in DATASET_PROVIDERS:
                raise _http_error(McpOAuthError("mcp_connection.invalid_preset", 422))
            if body.tool_approvals is not None or body.must_be_new:
                # A dataset link has no first modes and can replace a link; to drop either silently is not safe.
                raise _http_error(McpOAuthError("mcp_connection.invalid_request", 422))
            # Before a pasted token is saved or a sign-in starts: the Mac keeps no repository host token.
            refuse_mac_repo_host(body.preset)
            if body.credentials is not None:
                view = _link_dataset_credentials(user.username, body.preset, body.credentials)
                return McpConnectionStartResponse(connection=_response(view), authorize_url=None)
            return _start_dataset(user, request, body.preset, body.client)
        _refuse_mac_remote()
        if body.credentials is not None:
            return _start_with_key(user, body)
        if body.preset is not None:
            preset = PRESETS.get(body.preset)
            if preset is None:
                raise _http_error(McpOAuthError("mcp_connection.invalid_preset", 422))
            name, url = body.name or preset.name, preset.url
        elif body.name and body.url:
            name, url = body.name, body.url
        else:
            raise _http_error(McpOAuthError("mcp_connection.invalid_request", 422))
        return _start(
            user,
            request,
            name,
            url,
            preset=body.preset,
            title=body.title,
            client=body.client,
            tool_approvals=body.tool_approvals,
            must_be_new=body.must_be_new,
        )

    @router.post(
        "/mcp/connections/{connection_id}/reconnect",
        response_model=McpConnectionStartResponse,
        summary="Start a new OAuth sign-in for an MCP server connection, if the server needs one",
    )
    def reconnect_mcp_connection(
        connection_id: str, request: Request, user: UserDep, body: McpConnectionReconnectRequest | None = None
    ) -> McpConnectionStartResponse:
        """Return a fresh sign-in URL for one of the caller's connections, if the server needs one.

        Args:
            connection_id: Connection id.
            request: Incoming request, for the callback URL.
            user: The caller.
            body: The client app; no body means the web app.

        Returns:
            The connection and the authorization URL, or no URL when the
            server needs no sign-in.

        Raises:
            DomainError: 404 for an unknown connection; 409 for a dataset
                connection, whose credential the user links again in
                Connectors, or for any connection in the desktop app, which signs in
                remote servers on the hosted account; the sign-in failures of the add route.
        """
        view = _owned(user, connection_id)
        if view.kind == KIND_DATASET:
            raise DomainError("connectors.reconnect_required", status=409, provider=label(view.preset or view.name))
        _refuse_mac_remote()
        return _start(
            user,
            request,
            view.name,
            view.server_url,
            # A retired preset (Parallel, SKY-1330) reconnects as a custom server at its stored URL.
            preset=view.preset if view.preset in PRESETS else None,
            title=view.title,
            client=(body or McpConnectionReconnectRequest()).client,
        )

    @router.get("/mcp/connections/callback", name="mcp_connection_callback", include_in_schema=False)
    def mcp_connection_callback(
        code: str | None = None,
        state: str | None = None,
        iss: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        """Check the sign-in, keep its code and send the browser back to its app with a handle.

        The callback has no Skynet session, so it does not trade the code: the
        owner does that with the handle at the finish route. The state works once.
        An ``invalid_scope`` answer starts the sign-in once more without scopes,
        as Codex does (SKY-1253).

        Args:
            code: Authorization code.
            state: The state from the start step.
            iss: The RFC 9207 issuer of the code, when the server sends one.
            error: The server's error code when the user declined or the server refused.

        Returns:
            A redirect with ``authorized``, the connection id and the handle,
            or with ``failed``, an error key and, when the state matched a live
            sign-in, the connection id, or a redirect to the server's sign-in
            page without scopes.
        """
        if error == "invalid_scope" and state:
            retry = retry_without_scope(state)
            if retry is not None:
                return RedirectResponse(retry, status_code=303)
        return end_sign_in(callback_client(state or ""), code=code, state=state, iss=iss, error=error)

    @router.post(
        "/mcp/connections/{connection_id}/finish",
        response_model=McpConnectionResponse,
        summary="Finish an MCP server sign-in with the handle from the callback",
    )
    def finish_mcp_connection(
        connection_id: str, body: McpConnectionFinishRequest, user: UserDep
    ) -> McpConnectionResponse:
        """Trade the kept code for tokens when the caller owns the connection.

        A dataset sign-in trades the code with the provider's own OAuth app,
        keeps the tokens in the connector vault and links the connection.

        Args:
            connection_id: Connection id from the callback redirect.
            body: The completion handle from the callback redirect.
            user: The caller.

        Returns:
            The connected connection.

        Raises:
            DomainError: 404 for an unknown or foreign connection; 400 for a
                wrong, used or old handle; 502 when the token endpoint refuses the code.
        """
        try:
            pending = redeem_handle(user.username, connection_id, body.handle)
            if "dataset" not in pending:
                complete_connection(user.username, connection_id, pending)
        except McpOAuthError as failure:
            raise _http_error(failure) from failure
        if "dataset" in pending:
            _finish_dataset(user.username, connection_id, pending)
        return _response(_owned(user, connection_id))

    @router.post(
        "/mcp/connections/{connection_id}/logout",
        response_model=McpConnectionResponse,
        summary="Sign out of an MCP server and keep the connection",
    )
    def sign_out_mcp_connection(connection_id: str, user: UserDep) -> McpConnectionResponse:
        """Revoke and drop the OAuth tokens. The connection keeps its tool approvals.

        Args:
            connection_id: Connection id.
            user: The caller.

        Returns:
            The connection, which now needs a sign-in.

        Raises:
            DomainError: 404 for an unknown connection.
        """
        view = _owned(user, connection_id)
        # A key, a dataset link and an open server have no sign-in to end.
        if _signed_in(view) and not sign_out(user.username, connection_id):
            raise DomainError("mcp_connection.not_found", status=404)
        return _response(_owned(user, connection_id))

    @router.patch(
        "/mcp/connections/{connection_id}",
        response_model=McpConnectionResponse,
        summary="Turn an MCP server connection on or off, or set tool approvals",
    )
    def update_mcp_connection(
        connection_id: str, body: McpConnectionUpdateRequest, user: UserDep
    ) -> McpConnectionResponse:
        """Change ``enabled`` and the approval modes of the given tools.

        Args:
            connection_id: Connection id.
            body: The new state; a field that is not set stays as it is.
            user: The caller.

        Returns:
            The changed connection.

        Raises:
            DomainError: 404 for an unknown connection; 422 for the reserved
                tool name ``DEFAULT_MODE_KEY``.
        """
        _owned(user, connection_id)
        # The setters commit one by one, so refuse the reserved name before
        # any of them runs; else ``enabled`` and earlier tools would change.
        if DEFAULT_MODE_KEY in (body.tool_approvals or {}):
            raise _http_error(McpOAuthError("mcp_connection.invalid_tool_approval", 422))
        # Each setter answers False when a parallel delete removed the row.
        found = body.enabled is None or set_enabled(user.username, connection_id, body.enabled)
        try:
            for tool, mode in (body.tool_approvals or {}).items():
                found = found and set_tool_approval(user.username, connection_id, tool, mode)
        except McpOAuthError as error:
            raise _http_error(error) from error
        if not found:
            raise DomainError("mcp_connection.not_found", status=404)
        return _response(_owned(user, connection_id))

    @router.get(
        "/mcp/connections/{connection_id}/tools",
        response_model=McpToolListResponse,
        summary="List the tools of an MCP server connection with their approval modes",
    )
    def list_mcp_tools(connection_id: str, user: UserDep) -> McpToolListResponse:
        """Ask the server for its tools through the broker, with the caller's token.

        Args:
            connection_id: Connection id.
            user: The caller.

        Returns:
            The tools and the approval mode of each.

        Raises:
            DomainError: 404 for an unknown connection; 409 ``needs_auth``
                when the token is not usable or the server refuses it, which
                also marks the row; 409 ``disabled`` for a connection that is
                off; 502 when the server does not answer.
        """
        view = _owned(user, connection_id)
        provider = dataset_provider(view.kind, view.preset)
        if view.kind == KIND_DATASET:
            if not view.enabled:
                raise _http_error(McpOAuthError("mcp_connection.disabled", 409, name=view.name))
            return _tool_list(view, tool_definitions(provider) if provider is not None else [])
        try:
            token, server_url = access_token_and_url(user.username, view.name)
        except McpOAuthError as error:
            if error.code in _NEEDS_AUTH_CODES:
                raise DomainError("mcp_connection.needs_auth", status=409, params={"name": view.title}) from error
            raise _http_error(error) from error
        try:
            broker = McpToolsBroker(
                server_url,
                check_admission=lambda: None,
                allow_private=settings.discover_allow_private,
                token_source=lambda: token,
                deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
            )
            engine = connections_engine()
            if provider is not None and is_linked(engine, user.username, provider):
                broker = DatasetToolsBroker(
                    engine,
                    user.username,
                    provider,
                    check_admission=lambda: None,
                    remote=broker,
                    deadline_seconds=DEFAULT_TIMEOUT_SECONDS,
                )
            answer = broker.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        except ValueError as error:
            if _token_refused(error):
                mark_needs_auth(user.username, connection_id, token)
                raise DomainError("mcp_connection.needs_auth", status=409, params={"name": view.title}) from error
            raise DomainError("mcp_connection.tools_unavailable", status=502, params={"name": view.title}) from error
        return _tool_list(view, json.loads(answer.body)["result"]["tools"])

    @router.delete(
        "/mcp/connections/{connection_id}",
        status_code=204,
        summary="Disconnect an MCP server and delete the connection",
    )
    def delete_mcp_connection(connection_id: str, user: UserDep) -> Response:
        """Revoke the tokens when the server allows it, then delete the connection.

        A linked dataset connector always has the connection that serves its
        tools. So deleting a dataset connection unlinks the connector, and
        deleting the remote connection that served it makes its dataset
        connection again, with the same dataset tool modes. A remote
        connection that only held a linked provider's name gives the provider
        its dataset connection, with no modes kept. A repository host keeps
        its credential, because repository reads use it.

        Args:
            connection_id: Connection id.
            user: The caller.

        Returns:
            An empty 204 answer.

        Raises:
            DomainError: 404 for an unknown connection.
        """
        view = _owned(user, connection_id)
        if not disconnect(user.username, view.name):
            raise DomainError("mcp_connection.not_found", status=404)
        provider = dataset_provider(view.kind, view.preset)
        engine = connections_engine()
        if view.kind == KIND_DATASET:
            # Read the preset, not the provider: an old row of a removed provider (SKY-1321) also drops its stale credential.
            if view.preset is not None and view.preset not in REPOSITORY_HOSTS:
                ConnectorVault(engine).remove(user.username, view.preset)
        elif provider is not None:
            if is_linked(engine, user.username, provider):
                # Read each mode through the row default: a saved mode equal to it has no key of its own.
                modes = {tool: tool_approval_mode(view.tool_approvals, tool) for tool in TOOL_NAMES}
                link_connection(engine, user.username, provider, approvals=modes)
        elif view.name in DATASET_PROVIDERS and is_linked(engine, user.username, view.name):
            # The deleted server's modes belong to that server, not to the dataset tools.
            link_connection(engine, user.username, view.name, approvals={})
        return Response(status_code=204)

    return router
