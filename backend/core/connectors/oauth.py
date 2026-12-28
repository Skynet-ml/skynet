"""Provider-agnostic OAuth 2.0 authorization-code flow with PKCE.

GitHub, GitLab and Notion share one flow: mint an authorize URL
whose encrypted ``state`` carries the initiating user and the PKCE verifier,
trade the code for tokens, and refresh when a token lapses. Each provider
describes itself with an :class:`OAuthApp`; the Hugging Face connector
predates this module and keeps its own copy of the flow.
"""

from __future__ import annotations

import base64
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..config import settings
from ..storage.models import WebAuthnChallengeModel
from .transport import label, no_answer, raise_for_status
from .vault import ConnectorSecret, vault_cipher

if TYPE_CHECKING:
    from .vault import ConnectorVault

STATE_TTL_SECONDS = 600
API_TIMEOUT = httpx.Timeout(30.0)
REFRESH_LEEWAY = timedelta(seconds=60)
# Each deployment sends a phone sign-in to its own app only. An environment without an entry accepts no phone.
PHONE_CLIENTS = {"production": "ios", "staging": "ios-staging"}
PHONE_CALLBACK_URLS = {
    "ios": "skynet-ios://connectors/callback",
    "ios-staging": "skynet-ios-staging://connectors/callback",
}
# Phone sign-ins keep their one-time value in the table of single-use challenges, apart from the passkey purposes.
_PHONE_PURPOSE = "phone_connect"


@dataclass(frozen=True)
class OAuthApp:
    """Everything the flow needs to know about one provider's OAuth app."""

    provider: str
    authorize_url: str
    token_url: str
    scopes: str
    client_id: str | None
    client_secret: str | None
    extra_authorize_params: dict[str, str]
    # Notion's token endpoint only takes a JSON body with the client in HTTP Basic auth, and no PKCE verifier.
    basic_auth_json: bool = False


@dataclass(frozen=True)
class TokenSet:
    """Tokens returned by a token endpoint."""

    access_token: str
    refresh_token: str | None
    expires_at: datetime | None
    scope: str | None


def oauth_available(app: OAuthApp) -> bool:
    """Report whether the "Continue with …" button can be offered.

    Args:
        app: The provider's OAuth app.

    Returns:
        ``True`` when a client id and the vault key are configured.
    """
    return bool(app.client_id) and settings.byok_vault_key is not None


def _require_client_id(app: OAuthApp) -> str:
    """Return the configured client id or refuse the flow.

    Args:
        app: The provider's OAuth app.

    Returns:
        The client id.

    Raises:
        DomainError: 503 when the OAuth app is not configured.
    """
    if not app.client_id:
        raise DomainError("connectors.oauth_not_configured", status=503, provider=label(app.provider))
    return app.client_id


def build_authorize_url(
    app: OAuthApp,
    username: str,
    redirect_uri: str,
    *,
    client: str | None = None,
    phone: tuple[str, str] | None = None,
) -> str:
    """Start the PKCE authorization-code flow for ``username``.

    Args:
        app: The provider's OAuth app.
        username: The app user linking their account.
        redirect_uri: Callback URL registered on the OAuth app.
        client: ``web``, ``mac`` or ``mac-staging`` when an MCP connection sign-in starts the
            flow (SKY-1240), so the callback ends it with a completion handle.
        phone: The phone app and the one-time value from :func:`remember_phone_nonce` when a
            phone starts the flow, so the callback returns to that app.

    Returns:
        The URL to send the browser to.

    Raises:
        DomainError: 503 when OAuth or the vault is not configured.
    """
    client_id = _require_client_id(app)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    payload = {"p": app.provider, "u": username, "v": verifier, "r": redirect_uri}
    if client is not None:
        payload["m"] = client
    if phone is not None:
        payload["c"], payload["n"] = phone
    state_payload = json.dumps(payload).encode("utf-8")
    state = vault_cipher().encrypt(state_payload).decode("ascii")
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": app.scopes,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **app.extra_authorize_params,
    }
    # Notion grants access per page at consent time and takes no scope parameter.
    if not app.scopes:
        del params["scope"]
    return f"{app.authorize_url}?{urlencode(params)}"


def parse_state(app: OAuthApp, state: str) -> dict[str, str]:
    """Decrypt and validate the ``state`` echoed back by the callback.

    Args:
        app: The provider whose callback received the state.
        state: The opaque state parameter.

    Returns:
        The ``{"u": username, "v": verifier, "r": redirect_uri}`` payload,
        plus ``"a"`` when an account label was chosen before sign-in,
        ``"m"`` when an MCP connection sign-in started the flow, and ``"c"``
        (the app) with ``"n"`` (the one-time value) when a phone started it.

    Raises:
        DomainError: 400 when the state is forged, tampered with, minted for
            another provider or older than :data:`STATE_TTL_SECONDS`.
    """
    try:
        raw = vault_cipher().decrypt(state.encode("ascii"), ttl=STATE_TTL_SECONDS)
        payload = json.loads(raw)
    except (InvalidToken, ValueError, UnicodeEncodeError) as exc:
        raise DomainError("connectors.oauth_state_invalid", status=400) from exc
    if not all(isinstance(payload.get(k), str) for k in ("p", "u", "v", "r")) or payload["p"] != app.provider:
        raise DomainError("connectors.oauth_state_invalid", status=400)
    if not all(isinstance(payload.get(k, ""), str) for k in ("a", "m", "c", "n")):
        raise DomainError("connectors.oauth_state_invalid", status=400)
    return payload


def _unchecked_field(state: str, key: str) -> str | None:
    """Read one text field of a state, with no age check.

    Args:
        state: The ``state`` value from the callback, which may be forged.
        key: The payload key.

    Returns:
        The value, or ``None`` when it is absent or the state does not decrypt.
    """
    try:
        payload = json.loads(vault_cipher().decrypt(state.encode("ascii")))
    except (InvalidToken, ValueError, UnicodeEncodeError, DomainError):
        return None
    value = payload.get(key) if isinstance(payload, dict) else None
    return value if isinstance(value, str) else None


def connection_client(state: str) -> str | None:
    """Return the app of the MCP connection sign-in that minted a state, with no age check.

    The provider callback has no session. It uses this to tell an MCP
    connection sign-in (SKY-1240) from a plain link. The connection row
    checks the age, so an old state still ends at the right app.

    Args:
        state: The ``state`` value from the callback, which may be forged.

    Returns:
        ``web``, ``mac`` or ``mac-staging``, or ``None`` for a plain link or a state that does not decrypt.
    """
    return _unchecked_field(state, "m")


def phone_client(state: str) -> str | None:
    """Return the phone app that started a sign-in, with no age check.

    An old state still returns to the app; the finish step refuses it.

    Args:
        state: The ``state`` value from the callback, which may be forged.

    Returns:
        ``ios`` or ``ios-staging``, or ``None`` when no phone started it.
    """
    return _unchecked_field(state, "c")


def accepts_phone(client: str) -> bool:
    """Report whether this deployment serves a phone app.

    Args:
        client: ``ios`` or ``ios-staging``.

    Returns:
        ``True`` only for the one app of this environment.
    """
    return PHONE_CLIENTS.get(settings.app_environment) == client


def phone_callback_url(client: str, *, state: str | None, code: str | None, error: str | None) -> str | None:
    """Build the app URL that ends a phone sign-in.

    Args:
        client: The phone app from :func:`phone_client`.
        state: The state from the callback.
        code: The authorization code from the callback.
        error: The provider's error, which the URL never repeats.

    Returns:
        The app's fixed URL with only the state and code, or only an error
        code; ``None`` when this deployment does not serve the app.
    """
    if not accepts_phone(client):
        return None
    failed = error or not code or not state
    params = {"error": "connectors.oauth_failed"} if failed else {"state": state, "code": code}
    # ``quote`` writes a space as %20: an app does not read ``+`` as a space.
    return f"{PHONE_CALLBACK_URLS[client]}?{urlencode(params, quote_via=quote)}"


def remember_phone_nonce(engine: Engine, username: str, nonce: str) -> None:
    """Store the one-time value of a phone sign-in until its state expires.

    Args:
        engine: SQLAlchemy engine for the application database.
        username: The app user who starts the sign-in.
        nonce: The value that the state carries.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.execute(delete(WebAuthnChallengeModel).where(WebAuthnChallengeModel.expires_at < now))
        session.add(
            WebAuthnChallengeModel(
                challenge=nonce,
                purpose=_PHONE_PURPOSE,
                user_email=username,
                expires_at=now + timedelta(seconds=STATE_TTL_SECONDS),
            )
        )
        session.commit()


def spend_phone_nonce(engine: Engine, username: str, nonce: str) -> bool:
    """Use up the one-time value of a phone sign-in.

    One DELETE decides, so of two finish requests at the same time only one wins.

    Args:
        engine: SQLAlchemy engine for the application database.
        username: The app user who finishes the sign-in.
        nonce: The value from the state.

    Returns:
        ``True`` for the first use by the user who started the sign-in.
    """
    with Session(engine) as session:
        spent = session.scalars(
            delete(WebAuthnChallengeModel)
            .where(
                WebAuthnChallengeModel.challenge == nonce,
                WebAuthnChallengeModel.purpose == _PHONE_PURPOSE,
                WebAuthnChallengeModel.user_email == username,
            )
            .returning(WebAuthnChallengeModel.challenge)
        ).all()
        session.commit()
    return bool(spent)


def registered_redirect_uri(provider: str) -> str | None:
    """Return the callback URL that the deployment registered on a provider's OAuth app.

    Args:
        provider: Provider slug.

    Returns:
        The configured URL, or ``None`` when the route's own URL is the registered one.
    """
    return {
        "github": settings.github_oauth_redirect_uri,
        "notion": settings.notion_oauth_redirect_uri,
        "gitlab": settings.gitlab_oauth_redirect_uri,
    }.get(provider)


def _token_request(app: OAuthApp, form: dict[str, str]) -> TokenSet:
    """POST to the token endpoint and normalise the response.

    Args:
        app: The provider's OAuth app.
        form: Grant parameters; the client id/secret are added here, or sent
            as HTTP Basic auth for :attr:`OAuthApp.basic_auth_json` apps.

    Returns:
        The issued tokens.

    Raises:
        DomainError: 502 when unreachable; 400 ``oauth_failed`` when the grant
            is refused.
    """
    client_id = _require_client_id(app)
    try:
        if app.basic_auth_json:
            response = httpx.post(
                app.token_url,
                json={k: v for k, v in form.items() if k != "code_verifier"},
                auth=(client_id, app.client_secret or ""),
                headers={"Accept": "application/json"},
                timeout=API_TIMEOUT,
            )
        else:
            form = {**form, "client_id": client_id}
            if app.client_secret:
                form["client_secret"] = app.client_secret
            response = httpx.post(app.token_url, data=form, headers={"Accept": "application/json"}, timeout=API_TIMEOUT)
    except httpx.HTTPError as exc:
        raise DomainError("connectors.unreachable", status=502, provider=label(app.provider)) from exc
    try:
        raise_for_status(response, app.provider)
    except DomainError as exc:
        raise DomainError("connectors.oauth_failed", status=400, provider=label(app.provider)) from exc
    body: dict[str, Any] = response.json()
    access = body.get("access_token")
    # GitHub answers 200 with an ``error`` field when the code is bad.
    if not isinstance(access, str) or not access or body.get("error"):
        raise DomainError("connectors.oauth_failed", status=400, provider=label(app.provider))
    expires_in = body.get("expires_in")
    expires_at = datetime.now(UTC) + timedelta(seconds=int(expires_in)) if isinstance(expires_in, int | float) else None
    return TokenSet(
        access_token=access,
        refresh_token=body.get("refresh_token") or None,
        expires_at=expires_at,
        scope=body.get("scope") or None,
    )


def exchange_code(app: OAuthApp, code: str, verifier: str, redirect_uri: str) -> TokenSet:
    """Trade an authorization code for tokens.

    Args:
        app: The provider's OAuth app.
        code: The code from the callback.
        verifier: The PKCE verifier minted in :func:`build_authorize_url`.
        redirect_uri: The same redirect URI the code was issued for.

    Returns:
        The issued tokens.
    """
    return _token_request(
        app,
        {"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri},
    )


def refresh_tokens(app: OAuthApp, refresh_token: str) -> TokenSet:
    """Obtain a fresh access token from a refresh token.

    Args:
        app: The provider's OAuth app.
        refresh_token: The stored refresh token.

    Returns:
        The issued tokens.
    """
    return _token_request(app, {"grant_type": "refresh_token", "refresh_token": refresh_token})


def refresh_outage(error: DomainError) -> DomainError | None:
    """Find the outage or rate limit that stopped a token refresh.

    Args:
        error: What :func:`current_oauth_token` raised.

    Returns:
        The provider's failure, or ``None`` when the link itself is missing, expired or refused.
    """
    cause = error.__cause__
    if isinstance(cause, DomainError) and cause.code == "connectors.oauth_failed":
        cause = cause.__cause__
    return cause if isinstance(cause, DomainError) and no_answer(cause) else None


def _usable(secret: ConnectorSecret) -> bool:
    """Report whether a stored token works for at least :data:`REFRESH_LEEWAY` more.

    Args:
        secret: The stored link.

    Returns:
        ``True`` for a token with no known expiry or one that expires later.
    """
    return secret.expires_at is None or secret.expires_at - REFRESH_LEEWAY > datetime.now(UTC)


def current_oauth_token(app: OAuthApp, vault: ConnectorVault, username: str) -> str:
    """Return a usable OAuth access token for ``username``, refreshing when stale.

    Args:
        app: The provider's OAuth app.
        vault: Vault holding the user's connector.
        username: The app user.

    Returns:
        The bearer token.

    Raises:
        DomainError: 409 ``not_connected`` when nothing is linked; 409
            ``expired`` when the token lapsed and could not be refreshed, in
            which case the connector is marked invalid so the UI prompts a
            reconnect.
    """
    secret = vault.resolve(username, app.provider)
    if secret is None:
        raise DomainError("connectors.not_connected", status=409, provider=label(app.provider))
    if _usable(secret):
        return secret.access_token
    if not secret.refresh_token:
        vault.mark_invalid(username, app.provider)
        raise DomainError("connectors.expired", status=409, provider=label(app.provider))
    refused: list[DomainError] = []

    def renew(current: ConnectorSecret) -> tuple[ConnectorSecret, str | None] | None:
        """Refresh the locked link unless a parallel caller already did.

        Args:
            current: The link as stored, read under the row lock.

        Returns:
            The link to keep with its granted scopes, or ``None`` when it cannot be refreshed.
        """
        if _usable(current):
            return current, None
        if not current.refresh_token:
            return None
        try:
            fresh = refresh_tokens(app, current.refresh_token)
        except DomainError as exc:
            refused.append(exc)
            return None
        renewed = ConnectorSecret(
            access_token=fresh.access_token,
            refresh_token=fresh.refresh_token or current.refresh_token,
            expires_at=fresh.expires_at,
            auth_method="oauth",
            account_label=current.account_label,
        )
        return renewed, fresh.scope

    kept = vault.refresh_locked(username, app.provider, renew)
    if kept is None:
        raise DomainError("connectors.expired", status=409, provider=label(app.provider)) from (
            refused[0] if refused else None
        )
    return kept.access_token
