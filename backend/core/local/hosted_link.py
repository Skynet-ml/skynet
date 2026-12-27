"""Link the Mac app to one hosted Skynet account (SKY-124, addendum section 2).

The local backend runs the client side of the desktop link: it starts a PKCE
flow that returns to the Mac app's URL (``skynet://``, or ``skynet-staging://`` in
the staging app), trades the returned code for a ``skyl_`` token pair, keeps the
pair encrypted in the connector vault under the reserved ``skynet_hosted``
slug, refreshes it, and revokes it on unlink. Tokens never leave this module
except as an ``Authorization`` header to the hosted API.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import Engine, or_, text
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..billing.mcp_oauth_client import KIND_DATASET
from ..config import HOSTED_TARGET_STAMP, settings
from ..connectors.vault import ConnectorVault, ConnectorView, vault_cipher
from ..storage.models import McpServerConnectionModel, RemoteControlLimitsModel, UserConnectorModel
from . import hosted_dns
from .remote import dialog_proof, policy

logger = logging.getLogger(__name__)

PROVIDER = "skynet_hosted"
AUTH_METHOD = "desktop_link"
# The deleted connector relay (SKY-986) saved hosted OAuth tokens on the Mac under
# this method; the Mac now reaches connectors through the hosted MCP proxy (SKY-1239).
_OLD_RELAY_METHOD = "oauth_relay"
# The Mac reads these hosts only with its own git, so it keeps no token for them (SKY-1265).
_REPO_HOSTS = ("github", "gitlab")
# SKY-1322 retired Bitbucket as a host, but old Macs may still hold its tokens to clean.
_RETIRED_REPO_HOSTS = ("bitbucket",)
CLIENT_ID = "skynet-desktop"
SCOPES = "identity balance:read sync models connectors web"
# Only for a computer whose person turns on phone control (SKY-1706).
REMOTE_SCOPE = "remote"
# The Mac app opens the consent page in the default browser, which hands the
# result back through this URL; the app then calls ``finish_link`` (SKY-228).
APP_CALLBACK_URI = "skynet://link/callback"
# The staging app's own scheme, so the browser opens the app that asked (SKY-1303).
STAGING_APP_CALLBACK_URI = "skynet-staging://link/callback"
STATE_TTL_SECONDS = 600
REFRESH_MARGIN = timedelta(minutes=5)
_TIMEOUT = httpx.Timeout(15.0)
# Hosted (#782) gives an old refresh token a 30 s grace after a rotation, from
# when it has the whole first request. When a refresh answer is lost, the client
# sends the same token again, and the resend must reach hosted inside that grace.
# A resend starts at most 12 s after the first request body is sent. It then
# needs a TCP connect (5 s), a TLS handshake (httpcore applies the connect
# timeout again, 5 s) and a write (5 s), so it reaches hosted at most 27 s after
# the first send, plus network transit. The resend's read time does not count.
# After a system DNS failure, hosted_dns caches its answer, so the resend spends
# no time on DNS; a working system resolver answers from the OS cache.
_REFRESH_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_RESEND_TIMEOUT = httpx.Timeout(5.0)
REFRESH_RESEND_DEADLINE = 12.0
# Errors that can come after hosted received the request and rotated the pair.
# A connect error means the request never left, so it gets no resend.
_LOST_ANSWER_ERRORS = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError)
_clock = time.monotonic
# Fixed key so the API and the worker take the same advisory lock (addendum 2.7).
_REFRESH_LOCK_KEY = 0x534B59_124
_ACCESS_PREFIX = "skyl_at_"
_REFRESH_PREFIX = "skyl_rt_"
# Hosted codes that mean this link is gone for good; the Mac clears its link data.
_GONE_CODES = frozenset({"desktop.link_revoked", "desktop.invalid_grant"})
# Hosted (#782) answers ``auth.invalid_token`` when it no longer knows the access
# token, for example after a grace retry replaced the pair. A refresh can still
# save the link, so the client refreshes once before it gives up.
_REFRESH_CODES = frozenset({"desktop.token_expired", "auth.invalid_token"})
_DEAD_CODES = _GONE_CODES | {"auth.invalid_token"}
# Purpose tag in the link state. Other flows seal their states with the same
# vault key, so the tag keeps their states out of this callback.
_STATE_PURPOSE = "hosted_link"
_STATE_FIELDS = ("v", "n", "r", "u")

# Tests swap in an ``httpx.MockTransport`` of the hosted routes.
_TRANSPORT: httpx.BaseTransport | None = None
_REFRESH_LOCK = threading.Lock()
_USED_STATES: dict[str, float] = {}
_USED_STATES_LOCK = threading.Lock()
# Learns that phone control lost its phones, so that open connections end at once.
_ON_SIGN_OUT: Callable[[str], None] | None = None
# Learns that a browser approval made a new link, so that phone control tries it at once.
_ON_NEW_LINK: Callable[[str], None] | None = None
# The local users whose last approval of phone control came from another account.
_OTHER_ACCOUNT: set[str] = set()


def clear_used_states() -> None:
    """Forget the used link-state nonces (tests start each flow clean)."""
    with _USED_STATES_LOCK:
        _USED_STATES.clear()


def on_sign_out(hook: Callable[[str], None] | None) -> None:
    """Set who learns that this computer signed out, or that another account signed in.

    Args:
        hook: Gets the local user after the phones are removed. ``None`` for nobody.
    """
    global _ON_SIGN_OUT
    _ON_SIGN_OUT = hook


def on_new_link(hook: Callable[[str], None] | None) -> None:
    """Set who learns that this computer has a new link, also one for the same account.

    Args:
        hook: Gets the local user after the link is saved. ``None`` for nobody.
    """
    global _ON_NEW_LINK
    _ON_NEW_LINK = hook


def was_other_account(username: str) -> bool:
    """Tell whether the last approval of phone control came from another account.

    Args:
        username: The local user.

    Returns:
        True until the next approval page opens.
    """
    return username in _OTHER_ACCOUNT


@contextmanager
def _pair_lock(engine: Engine) -> Generator[None]:
    """Hold the lock of the token pair, as a refresh does (addendum 2.7).

    Args:
        engine: Local database.

    Yields:
        Nothing.
    """
    with _REFRESH_LOCK, engine.connect() as conn, conn.begin():
        if engine.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REFRESH_LOCK_KEY})
        yield


def _forget_phones(engine: Engine, username: str) -> None:
    """Turn phone control off and remove each paired phone, because the pairs belong to the account.

    A user who never used phone control gets no new row.

    Args:
        engine: Local database.
        username: The local user.
    """
    dialog_proof.drop_all(username)
    with Session(engine) as session:
        if session.get(RemoteControlLimitsModel, username) is None:
            return
    policy.forget(engine, username)
    if _ON_SIGN_OUT is not None:
        _ON_SIGN_OUT(username)


def _client(timeout: httpx.Timeout = _TIMEOUT) -> httpx.Client:
    """Return an HTTP client for the hosted API.

    Args:
        timeout: Per-phase limits for each request.

    Returns:
        A client bound to ``settings.hosted_api_url``.

    Raises:
        DomainError: 503 ``hosted_link.not_configured`` when the build has no hosted API URL.
    """
    if not settings.hosted_api_url:
        raise DomainError("hosted_link.not_configured", status=503)
    transport = _TRANSPORT
    # An explicit transport turns off httpx's proxy lookup, so a proxied Mac keeps
    # the default. Each client gets its own transport: closing a client closes it.
    if transport is None and not hosted_dns.proxy_configured():
        transport = hosted_dns.FallbackDnsTransport()
    return httpx.Client(base_url=settings.hosted_api_url, timeout=timeout, transport=transport)


def _challenge(verifier: str) -> str:
    """Return the PKCE S256 challenge of a verifier.

    Args:
        verifier: The PKCE code verifier.

    Returns:
        The unpadded urlsafe base64 SHA-256 digest.
    """
    return base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def app_callback_uri(stamp_file: Path = HOSTED_TARGET_STAMP) -> str:
    """Return the link callback of this Mac app, from its build stamp.

    Only the stamp decides, not ``SKYNET_HOSTED_TARGET``: the stamp marks the
    staging app, which alone registers ``skynet-staging://``. A dev build that
    an env value points at staging still handles only ``skynet://``. The rule
    matches ``useAppScheme`` in desktop/src/main/app-url.ts.

    Args:
        stamp_file: The hosted target stamp that the release build writes.

    Returns:
        ``skynet-staging://link/callback`` for a staging stamp, else ``skynet://link/callback``.
    """
    stamp = stamp_file.read_text(encoding="utf-8").strip().lower() if stamp_file.is_file() else ""
    return STAGING_APP_CALLBACK_URI if stamp == "staging" else APP_CALLBACK_URI


def start_link(
    username: str,
    *,
    device_name: str,
    device_hash: str | None = None,
    provider: str | None = None,
    remote: bool = False,
    account: str | None = None,
) -> str:
    """Begin a link and return the hosted consent URL to open in the browser.

    Args:
        username: The local user who will own the link.
        device_name: The Mac name shown on the hosted consent screen.
        device_hash: Hashed hardware id of this Mac; hosted keeps one link per hash.
        provider: ``"google"`` or ``"github"``: sign in with that provider.
        remote: Also ask for the scope of phone control, which the person approves in the browser.
        account: The account that is linked now, when only this one may answer. ``None`` lets any account in.

    Returns:
        The hosted URL with PKCE and an encrypted state: ``/desktop/link``, or
        ``/api/auth/desktop-link`` for a provider, which redirects to the
        provider's sign-in page at once (SKY-1223).

    Raises:
        DomainError: 503 when the build has no hosted URL or the vault has no key.
    """
    if not settings.hosted_api_url or not settings.hosted_app_url:
        raise DomainError("hosted_link.not_configured", status=503)
    verifier = secrets.token_urlsafe(64)
    redirect_uri = app_callback_uri()
    payload = {"t": _STATE_PURPOSE, "v": verifier, "n": secrets.token_urlsafe(16), "r": redirect_uri, "u": username}
    if account:
        payload["a"] = account
        _OTHER_ACCOUNT.discard(username)
    state = vault_cipher().encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
        "state": state,
        "scope": f"{SCOPES} {REMOTE_SCOPE}" if remote else SCOPES,
        "device_name": device_name,
    }
    if device_hash:
        params["device_hash"] = device_hash
    path = "/desktop/link"
    if provider:
        params["provider"] = provider
        path = "/api/auth/desktop-link"
    return f"{settings.hosted_app_url}{path}?{urlencode(params)}"


def _open_state(state: str) -> dict[str, str]:
    """Decrypt a link state, check its age and use its nonce once.

    Args:
        state: The opaque state from the callback.

    Returns:
        The state payload (``t``, ``v``, ``n``, ``r``, ``u``).

    Raises:
        DomainError: 400 ``hosted_link.state_invalid`` when the state is forged,
            expired, used before, or made by another flow.
    """
    try:
        payload = json.loads(vault_cipher().decrypt(state.encode("ascii"), ttl=STATE_TTL_SECONDS))
    except (InvalidToken, UnicodeError, ValueError) as exc:
        raise DomainError("hosted_link.state_invalid", status=400) from exc
    if (
        not isinstance(payload, dict)
        or payload.get("t") != _STATE_PURPOSE
        or not all(isinstance(payload.get(key), str) and payload[key] for key in _STATE_FIELDS)
    ):
        raise DomainError("hosted_link.state_invalid", status=400)
    now = time.time()
    with _USED_STATES_LOCK:
        for nonce, expiry in list(_USED_STATES.items()):
            if expiry < now:
                del _USED_STATES[nonce]
        if payload["n"] in _USED_STATES:
            raise DomainError("hosted_link.state_invalid", status=400)
        _USED_STATES[payload["n"]] = now + STATE_TTL_SECONDS
    return payload


def _hosted_code(response: httpx.Response) -> str:
    """Return the domain error code of a hosted error response.

    Args:
        response: A non-2xx hosted response.

    Returns:
        The ``code`` field, or an empty string when the body has none.
    """
    try:
        body = response.json()
    except ValueError:
        return ""
    return str(body.get("code", "")) if isinstance(body, dict) else ""


def _save_pair(engine: Engine, username: str, body: dict[str, Any]) -> ConnectorView:
    """Check a hosted token response and save the pair encrypted.

    Args:
        engine: Local database.
        username: Owner of the link.
        body: The hosted token response.

    Returns:
        The masked view of the saved link.

    Raises:
        DomainError: 502 ``hosted_link.failed`` when the response is not a desktop token pair.
    """
    access = body.get("access_token")
    refresh = body.get("refresh_token")
    expires_in = body.get("expires_in")
    if (
        not isinstance(access, str)
        or not access.startswith(_ACCESS_PREFIX)
        or not isinstance(refresh, str)
        or not refresh.startswith(_REFRESH_PREFIX)
        or not isinstance(expires_in, int)
    ):
        raise DomainError("hosted_link.failed", status=502)
    account = body.get("account")
    if not isinstance(account, dict):
        account = {}
    vault = ConnectorVault(engine)
    before = vault.get(username, PROVIDER)
    if before is not None and before.account_label != (str(account.get("email") or "") or None):
        # Before the new link is there, so that no phone of the old account meets it.
        _forget_phones(engine, username)
    return vault.save(
        username,
        PROVIDER,
        access_token=access,
        refresh_token=refresh,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
        scopes=str(body.get("scope") or ""),
        auth_method=AUTH_METHOD,
        account_label=str(account.get("email") or "") or None,
    )


def finish_link(engine: Engine, *, code: str, state: str) -> ConnectorView:
    """Trade the code from the browser callback for a token pair and save it.

    Args:
        engine: Local database.
        code: The single-use link code from hosted.
        state: The opaque state this Mac made in :func:`start_link`.

    Returns:
        The masked view of the saved link.

    Raises:
        DomainError: 400 on a bad state, 400 ``hosted_link.failed`` when hosted
            refuses the code, 503 when hosted is unreachable or not configured.
    """
    payload = _open_state(state)
    return _exchange_and_save(
        engine, payload["u"], code=code, verifier=payload["v"], redirect_uri=payload["r"], account=payload.get("a")
    )


def _revoke(token: str) -> bool:
    """Revoke the link of a token on hosted.

    Args:
        token: A refresh or access token of the link.

    Returns:
        Whether hosted confirmed it.
    """
    try:
        with _client() as client:
            return client.post("/desktop/link/revoke", json={"token": token}).status_code == 200
    except (httpx.HTTPError, DomainError):
        return False


def _exchange_and_save(
    engine: Engine, username: str, *, code: str, verifier: str, redirect_uri: str, account: str | None = None
) -> ConnectorView:
    """Trade a hosted link code for a token pair and save it for ``username``.

    Args:
        engine: Local database.
        username: The local user who will own the link.
        code: The single-use link code from hosted.
        verifier: The PKCE verifier whose challenge hosted holds.
        redirect_uri: The redirect the code was issued for.
        account: The only account that may answer, or ``None`` for any.

    Returns:
        The masked view of the saved link.

    Raises:
        DomainError: 400 ``hosted_link.failed`` when hosted refuses the code, or when another account answers,
            503 when hosted is unreachable or not configured.
    """
    request = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "client_id": CLIENT_ID,
    }
    # Hosted revokes the old link of this computer in the same step. The lock lets a call with the old token wait for
    # the new pair, see :func:`newer_token`.
    with _pair_lock(engine):
        try:
            with _client() as client:
                response = client.post("/desktop/link/token", json=request)
        except httpx.HTTPError as exc:
            raise DomainError("hosted_link.unreachable", status=503) from exc
        if response.status_code != 200:
            logger.info("Hosted refused the link code (status %s, %s)", response.status_code, _hosted_code(response))
            raise DomainError("hosted_link.failed", status=400)
        body = response.json()
        if account is not None and (body.get("account") or {}).get("email") != account:
            # The browser is signed in to another account. The present link stays, and with it the paired phones.
            _OTHER_ACCOUNT.add(username)
            revoked = _revoke(str(body.get("refresh_token")))
            logger.warning("Another account approved phone control (hosted revoke confirmed: %s)", revoked)
            raise DomainError("hosted_link.failed", status=400)
        view = _save_pair(engine, username, body)
    _OTHER_ACCOUNT.discard(username)
    logger.info("Linked the desktop app to a hosted account")
    if _ON_NEW_LINK is not None:
        _ON_NEW_LINK(username)
    return view


def _post_email_route(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """Post to a hosted email sign-in route and pass its refusal through.

    Args:
        path: The hosted route.
        body: The JSON body.

    Returns:
        The hosted JSON answer.

    Raises:
        DomainError: The hosted error code and status, so the Mac app can show
            the right step (wrong code, second factor, use the browser); 503
            when hosted is unreachable or not configured.
    """
    try:
        with _client() as client:
            response = client.post(path, json=body)
    except httpx.HTTPError as exc:
        raise DomainError("hosted_link.unreachable", status=503) from exc
    if response.status_code != 200:
        code = _hosted_code(response) or "hosted_link.failed"
        # The code names the step for the Mac app. A hosted 401 or 403 must not
        # reach the app as one, since there it means the local session ended.
        status = 429 if response.status_code == 429 else 400 if response.status_code < 500 else 502
        raise DomainError(code, status=status)
    answer = response.json()
    if not isinstance(answer, dict):
        raise DomainError("hosted_link.failed", status=502)
    return answer


def start_email_sign_in(email: str) -> int:
    """Ask hosted to email a one-time sign-in code.

    Args:
        email: The address to sign in with.

    Returns:
        The code lifetime in seconds.

    Raises:
        DomainError: See :func:`_post_email_route`.
    """
    answer = _post_email_route("/desktop/link/email/start", {"email": email})
    return int(answer.get("expires_in") or 0)


def verify_email_sign_in(
    engine: Engine,
    username: str,
    *,
    email: str,
    code: str,
    device_name: str,
    device_hash: str | None = None,
    totp_code: str = "",
    recovery_code: str = "",
) -> ConnectorView:
    """Sign the Mac in with an emailed code and save the hosted token pair.

    Args:
        engine: Local database.
        username: The local user who will own the link.
        email: The address the code went to.
        code: The emailed code.
        device_name: The Mac name shown in Linked Macs.
        device_hash: Hashed hardware id of this Mac; hosted keeps one link per hash.
        totp_code: Authenticator code, when hosted asked for one.
        recovery_code: Recovery code, used instead of ``totp_code``.

    Returns:
        The masked view of the saved link.

    Raises:
        DomainError: See :func:`_post_email_route` and :func:`_exchange_and_save`.
    """
    verifier = secrets.token_urlsafe(64)
    answer = _post_email_route(
        "/desktop/link/email/verify",
        {
            "email": email,
            "code": code,
            "totp_code": totp_code,
            "recovery_code": recovery_code,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
            "scope": SCOPES,
            "device_name": device_name,
            "device_hash": device_hash,
        },
    )
    link_code = answer.get("code")
    if not isinstance(link_code, str) or not link_code:
        raise DomainError("hosted_link.failed", status=502)
    # This path opens no URL; hosted issues the email code for the release callback.
    return _exchange_and_save(engine, username, code=link_code, verifier=verifier, redirect_uri=APP_CALLBACK_URI)


def link_status(engine: Engine, username: str) -> ConnectorView | None:
    """Return the masked view of the hosted link, if the Mac is linked.

    Args:
        engine: Local database.
        username: The local user.

    Returns:
        The view, or ``None`` when not linked.
    """
    return ConnectorVault(engine).get(username, PROVIDER)


def drop_old_mac_tokens(engine: Engine) -> int:
    """Delete the provider tokens that the Mac no longer uses.

    These are the tokens that the deleted connector relay copied to this Mac
    (SKY-1239), and every GitHub, GitLab or old Bitbucket token, because the Mac
    reads repositories only with its own git (SKY-1265), with the dataset
    connections that those tokens served. The local backend calls this once at start.

    Args:
        engine: Local database.

    Returns:
        The number of deleted connector tokens.
    """
    with Session(engine) as session:
        old = session.query(UserConnectorModel).filter(
            or_(
                UserConnectorModel.auth_method == _OLD_RELAY_METHOD,
                UserConnectorModel.provider.in_(_REPO_HOSTS + _RETIRED_REPO_HOSTS),
            )
        )
        pairs = {
            (row.username, row.provider)
            for row in old.with_entities(UserConnectorModel.username, UserConnectorModel.provider)
        }
        deleted = old.delete(synchronize_session=False)
        # A pasted token also made a dataset connection that serves nothing without it.
        # A remote connection that serves the provider is not a dataset row, so it stays.
        for username, provider in pairs:
            session.query(McpServerConnectionModel).filter(
                McpServerConnectionModel.username == username,
                McpServerConnectionModel.preset == provider,
                McpServerConnectionModel.kind == KIND_DATASET,
            ).delete(synchronize_session=False)
        session.commit()
    if deleted:
        logger.info("Deleted %d connector tokens that this Mac no longer uses", deleted)
    return deleted


def clear_link(engine: Engine, username: str) -> None:
    """Delete the hosted link, and remove the paired phones of its account.

    Local runs, datasets and settings stay (addendum 2.8).

    Args:
        engine: Local database.
        username: The local user.
    """
    _forget_phones(engine, username)
    with Session(engine) as session:
        session.query(UserConnectorModel).filter(
            UserConnectorModel.username == username,
            UserConnectorModel.provider == PROVIDER,
        ).delete(synchronize_session=False)
        session.commit()


def newer_token(engine: Engine, username: str, token: str) -> str | None:
    """Return the access token that replaced one that hosted dropped.

    A new approval of this computer revokes its old link. A call that ran with the old token must not clear the new
    link, because that also removes the paired phones.

    Args:
        engine: Local database.
        username: The local user.
        token: The access token that hosted refused.

    Returns:
        The current access token, or ``None`` when there is no other one.
    """
    with _pair_lock(engine):
        secret = ConnectorVault(engine).resolve(username, PROVIDER)
    return secret.access_token if secret is not None and secret.access_token != token else None


def _gone(engine: Engine, username: str) -> DomainError:
    """Clear the local link data after hosted said the link is gone.

    Args:
        engine: Local database.
        username: The local user.

    Returns:
        The 401 ``hosted_link.revoked`` error for the caller to raise.
    """
    clear_link(engine, username)
    logger.info("Hosted revoked the desktop link; cleared the local link data")
    return DomainError("hosted_link.revoked", status=401)


def _post_refresh(refresh_token: str) -> httpx.Response:
    """Send the refresh grant, and send it once more when the answer is lost.

    Hosted can rotate the pair and then lose the answer (timeout, broken
    connection). The client still holds only the old refresh token, and a later
    use of it after the 30 s grace revokes the link and emails the owner a
    false theft notice. So the client sends the same token once more while the
    grace is still open; hosted then answers with a new pair. The caller holds
    the refresh locks, so no other caller sends in between.

    Args:
        refresh_token: The stored refresh token.

    Returns:
        The hosted response.

    Raises:
        DomainError: 503 ``hosted_link.unreachable`` when no answer arrives.
    """
    body = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    sent_at: list[float] = []

    def mark_sent(event: str, _info: dict[str, Any]) -> None:
        """Record when the first request body has fully left the client.

        Args:
            event: The httpcore trace event name.
            _info: The event details (not used).
        """
        if event.endswith("send_request_body.complete"):
            sent_at.append(_clock())

    started = _clock()
    try:
        with _client(_REFRESH_TIMEOUT) as client:
            return client.post("/desktop/link/token", json=body, extensions={"trace": mark_sent})
    except _LOST_ANSWER_ERRORS as exc:
        # Hosted starts the grace only after it has the whole request, so a slow
        # connect must not use up the deadline. A body that never fully left
        # cannot have been committed, so the earlier start mark is safe there.
        if _clock() - (sent_at[0] if sent_at else started) > REFRESH_RESEND_DEADLINE:
            raise DomainError("hosted_link.unreachable", status=503) from exc
        logger.info("The hosted refresh answer was lost; sending the same refresh grant once more")
    except httpx.HTTPError as exc:
        raise DomainError("hosted_link.unreachable", status=503) from exc
    try:
        with _client(_RESEND_TIMEOUT) as client:
            return client.post("/desktop/link/token", json=body)
    except httpx.HTTPError as exc:
        raise DomainError("hosted_link.unreachable", status=503) from exc


def refresh_after(engine: Engine, username: str, *, stale_access_token: str) -> str:
    """Refresh the pair once, unless another caller did it while this one waited.

    The API and the worker share the pair, so the refresh runs under a
    process lock and, on Postgres, ``pg_advisory_xact_lock`` (addendum 2.7).

    Args:
        engine: Local database.
        username: The local user.
        stale_access_token: The access token the caller found too old.

    Returns:
        A current access token.

    Raises:
        DomainError: 409 when not linked, 401 when hosted revoked the link,
            502 on another hosted error, 503 when hosted is unreachable.
    """
    vault = ConnectorVault(engine)
    with _REFRESH_LOCK, engine.connect() as conn, conn.begin():
        if engine.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REFRESH_LOCK_KEY})
        secret = vault.resolve(username, PROVIDER)
        if secret is None or not secret.refresh_token:
            raise DomainError("hosted_link.not_linked", status=409)
        if secret.access_token != stale_access_token:
            return secret.access_token
        response = _post_refresh(secret.refresh_token)
        if response.status_code != 200:
            hosted_code = _hosted_code(response)
            if hosted_code in _GONE_CODES:
                raise _gone(engine, username)
            logger.warning("Hosted refused the token refresh (status %s, %s)", response.status_code, hosted_code)
            raise DomainError("hosted_link.failed", status=502)
        body = response.json()
        _save_pair(engine, username, body)
        return str(body["access_token"])


def access_token(engine: Engine, username: str) -> str:
    """Return a desktop access token with at least 5 minutes left.

    Args:
        engine: Local database.
        username: The local user.

    Returns:
        The access token.

    Raises:
        DomainError: 409 ``hosted_link.not_linked`` when the Mac is not linked,
            plus the refresh errors of :func:`refresh_after`.
    """
    secret = ConnectorVault(engine).resolve(username, PROVIDER)
    if secret is None:
        raise DomainError("hosted_link.not_linked", status=409)
    if secret.expires_at is not None and secret.expires_at - datetime.now(UTC) > REFRESH_MARGIN:
        return secret.access_token
    return refresh_after(engine, username, stale_access_token=secret.access_token)


def _send(
    method: str, path: str, token: str, body: Any = None, files: Sequence[tuple[str, bytes]] | None = None
) -> httpx.Response:
    """Send one authenticated request to the hosted desktop API.

    Args:
        method: The HTTP verb.
        path: The hosted path.
        token: The desktop access token.
        body: The JSON body, or ``None`` for none.
        files: The paths and bytes of an upload in the form of ``POST /agent/skills``, or ``None``.

    Returns:
        The hosted response.

    Raises:
        DomainError: 503 ``hosted_link.unreachable`` on a network error.
    """
    try:
        with _client() as client:
            return client.request(
                method,
                path,
                json=body,
                data=None if files is None else {"paths": json.dumps([name for name, _data in files])},
                files=None if files is None else [("files", ("file", data)) for _name, data in files],
                headers={"Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as exc:
        raise DomainError("hosted_link.unreachable", status=503) from exc


def hosted_request(
    engine: Engine,
    username: str,
    method: str,
    path: str,
    body: Any = None,
    *,
    absent_code: str | None = None,
    keep_client_status: bool = False,
    files: Sequence[tuple[str, bytes]] | None = None,
) -> Any:
    """Call a hosted route with the linked account.

    The route is a ``/desktop/v1`` route, or a route that the desktop ``sync``
    token may call, such as the provider key routes (SKY-1363).

    A 401 ``desktop.token_expired`` or ``auth.invalid_token`` refreshes once
    and retries once. An ``auth.invalid_token`` after that refresh means hosted
    dropped the link, so the local link data is cleared.

    Args:
        engine: Local database.
        username: The local user.
        method: The HTTP verb.
        path: The hosted path, such as ``/desktop/v1/whoami``.
        body: The JSON body, or ``None`` for none.
        absent_code: A hosted 404 error code that means "nothing there"; that
            answer returns ``None`` instead of raising.
        keep_client_status: Raise a hosted 4xx answer (not 401) with its own
            status, so the caller can tell a refusal from an outage. The
            error's ``hosted_code`` parameter then holds the hosted code.
        files: The paths and bytes of an upload, or ``None``.

    Returns:
        The JSON body, or ``None`` for an empty 2xx answer or an
        ``absent_code`` 404.

    Raises:
        DomainError: 409 when not linked, 401 when the link is revoked (local
            link data is then deleted), 502 on another hosted error, 503 when
            hosted is unreachable. The param ``hosted_code`` holds the code of
            another hosted error.
    """
    token = access_token(engine, username)
    response = _send(method, path, token, body, files)
    if response.status_code == 401 and _hosted_code(response) in _REFRESH_CODES:
        token = refresh_after(engine, username, stale_access_token=token)
        response = _send(method, path, token, body, files)
    while response.status_code == 401 and _hosted_code(response) in _DEAD_CODES:
        # Hosted revoked the link of this token, or does not know a token that it just gave. The link is dead, unless
        # another call saved a newer token.
        newer = newer_token(engine, username, token)
        if newer is None:
            raise _gone(engine, username)
        token = newer
        response = _send(method, path, token, body, files)
    if 200 <= response.status_code < 300:
        return response.json() if response.content else None
    hosted_code = _hosted_code(response)
    if absent_code is not None and response.status_code == 404 and hosted_code == absent_code:
        return None
    logger.warning("Hosted call %s %s failed (status %s, %s)", method, path, response.status_code, hosted_code)
    if keep_client_status and 400 <= response.status_code < 500 and response.status_code != 401:
        raise DomainError("hosted_link.failed", status=response.status_code, hosted_code=hosted_code)
    raise DomainError("hosted_link.failed", status=502, hosted_code=hosted_code)


def hosted_get(engine: Engine, username: str, path: str, *, absent_code: str | None = None) -> dict[str, Any]:
    """Call a hosted ``/desktop/v1`` read route that answers a JSON object.

    Args:
        engine: Local database.
        username: The local user.
        path: The hosted path, such as ``/desktop/v1/whoami``.
        absent_code: See :func:`hosted_request`.

    Returns:
        The JSON body, or ``{}`` when it is not an object or is absent.

    Raises:
        DomainError: The errors of :func:`hosted_request`.
    """
    body = hosted_request(engine, username, "GET", path, absent_code=absent_code)
    return body if isinstance(body, dict) else {}


def mcp_connections(engine: Engine, username: str) -> list[dict[str, Any]]:
    """List the linked account's MCP connections on hosted, without tokens (SKY-1236).

    Args:
        engine: Local database.
        username: The local user.

    Returns:
        One item for each connection, with its id, name, status, ``enabled``
        and ``tool_approvals``; items that are not objects are left out.

    Raises:
        DomainError: The errors of :func:`hosted_request`.
    """
    connections = hosted_get(engine, username, "/mcp/connections").get("connections")
    return [item for item in connections if isinstance(item, dict)] if isinstance(connections, list) else []


def mcp_proxy_url(connection_id: str) -> str:
    """Return the hosted MCP proxy URL of one connection.

    The Mac sends its runs' calls there with the desktop token, so the
    provider token stays on hosted.

    Args:
        connection_id: Hosted connection id.

    Returns:
        ``<hosted api>/v1/mcp/<connection id>``.

    Raises:
        DomainError: 503 ``hosted_link.not_configured`` when the build has no hosted API URL.
    """
    if not settings.hosted_api_url:
        raise DomainError("hosted_link.not_configured", status=503)
    return f"{settings.hosted_api_url.rstrip('/')}/v1/mcp/{quote(connection_id, safe='')}"


def unlink(engine: Engine, username: str) -> bool:
    """Revoke the link on hosted (best effort) and delete the local link data.

    Args:
        engine: Local database.
        username: The local user.

    Returns:
        Whether hosted confirmed the revoke. ``False`` means hosted was not told
        (offline or the stored link cannot be read), so the link stays on the
        account until the user removes it on the website or it idles out.
    """
    # The refresh locks keep a refresh in flight from saving a new pair after
    # the clear, which would show the Mac as linked again. The revoke call is
    # bounded by ``_TIMEOUT``, so a slow hosted holds the locks only that long.
    with _REFRESH_LOCK, engine.connect() as conn, conn.begin():
        if engine.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REFRESH_LOCK_KEY})
        try:
            secret = ConnectorVault(engine).resolve(username, PROVIDER)
            revoked = True
        except DomainError as exc:
            # A changed or missing vault key must not trap the user in a link
            # they cannot remove; hosted is not told, as when offline.
            logger.warning("Cannot read the stored hosted link, so hosted is not told of the unlink (%s)", exc.code)
            secret, revoked = None, False
        if secret is not None:
            revoked = _revoke(secret.refresh_token or secret.access_token)
        clear_link(engine, username)
    logger.info("Unlinked the desktop app (hosted revoke confirmed: %s)", revoked)
    return revoked
