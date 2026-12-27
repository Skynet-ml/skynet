"""Hosted side of the Mac account link (SKY-124 PR 1). [INTERNAL]

The flow is OAuth 2.0 authorization code with PKCE for a native app
(RFC 8252). A signed-in browser user approves a link on the hosted consent
page, which calls ``/desktop/link/authorize`` with the session JWT. The Mac
exchanges the single-use code for a ``skyl_`` token pair, refreshes it with
rotation and reuse detection, and can revoke it. The account owner lists and
removes linked Macs under ``/settings/desktop-links``.

A phone links through the same routes with the client id ``skynet-mobile``
(SKY-1709). The client id sets the client kind of the code and of its link, and
the stored kind decides every later rule.

Codes and tokens are stored only as SHA-256 hashes.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, NamedTuple

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ...billing.byok_vault import ProviderKeyVault
from ...billing.service import StripeBillingService
from ...notifications.email_render import EmailContent, absolute_url, render_account_email, render_email_html
from ...storage.models import (
    DesktopLinkCodeModel,
    DesktopLinkModel,
    DesktopTokenModel,
    MobileDeviceModel,
    UserModel,
)
from ..auth import AuthenticatedUser, get_authenticated_user, hash_api_token
from ..desktop_auth import (
    ACCESS_TOKEN_TTL,
    DESKTOP_SCOPES,
    LINK_ABSOLUTE_TTL,
    REFRESH_TOKEN_IDLE_TTL,
    REMOTE_SCOPE,
    TOKEN_KIND_ACCESS,
    TOKEN_KIND_REFRESH,
    DesktopPrincipal,
    as_utc,
    generate_desktop_token,
    get_desktop_principal,
    has_live_refresh_token,
    link_is_live,
)
from ..email_sender import email_configured, send_email
from ..email_verification import VERIFY_CODE_TTL, issue_verification_code, verification_code_on_cooldown
from ..errors import DomainError
from ..phone_auth import CLIENT_KIND_DESKTOP, CLIENT_KIND_PHONE, PHONE_SCOPE, PHONE_SCOPES, is_phone
from ..rate_limit import RateLimiter, shared_redis_client
from .accounts import _EMAIL_RE, SIGN_IN_CODE_MINUTES, _normalise_email, complete_email_sign_in

logger = logging.getLogger(__name__)
# Width of ``users.image_url``; a longer picture URL is dropped, not rejected.
_IMAGE_URL_MAX_LENGTH = 2048

DESKTOP_CLIENT_ID = "skynet-desktop"
PHONE_CLIENT_ID = "skynet-mobile"
ClientId = Literal["skynet-desktop", "skynet-mobile"]
LINK_CODE_TTL = timedelta(seconds=60)
# A retried refresh inside this window (lost response) gets a fresh pair
# instead of tripping reuse detection. The pair it replaces is superseded, so a
# later use of that pair's refresh token is still a theft signal.
REFRESH_REUSE_GRACE = timedelta(seconds=30)
# A phone can lose the answer and sleep. It proves the retry with the same
# refresh id instead, and only while nobody used the lost pair (SKY-1709).
PHONE_REFRESH_RECOVERY = timedelta(hours=24)
# Matches LOW_BALANCE_USD in frontend/src/features/billing/lib/wallet.ts.
LOW_BALANCE_CENTS = 50

APP_REDIRECT = "skynet://link/callback"
# The staging Mac app has its own URL scheme, so a link goes back to the app
# that asked for it when both apps are installed (SKY-1303).
APP_REDIRECTS = frozenset({APP_REDIRECT, "skynet-staging://link/callback"})
PHONE_REDIRECT = "skynet-ios://link/callback"


class LinkClient(NamedTuple):
    """What the server accepts from one client id."""

    kind: str
    redirects: frozenset[str]
    default_redirect: str
    scopes: tuple[str, ...]


LINK_CLIENTS: dict[str, LinkClient] = {
    DESKTOP_CLIENT_ID: LinkClient(CLIENT_KIND_DESKTOP, APP_REDIRECTS, APP_REDIRECT, DESKTOP_SCOPES),
    PHONE_CLIENT_ID: LinkClient(
        CLIENT_KIND_PHONE,
        frozenset({PHONE_REDIRECT, "skynet-ios-staging://link/callback"}),
        PHONE_REDIRECT,
        PHONE_SCOPES,
    ),
}
_CLIENT_ID_DOC = "The app that asks for the link. It sets the kind of the link."

# SHA-256 hex of the Mac's hardware id (SKY-1302). Older Mac apps send none.
_DEVICE_HASH_PATTERN = r"^[0-9a-f]{64}$"
_DEVICE_HASH_DOC = "Hashed hardware id of the computer; a new link from the same computer replaces its old one."

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
IdentityDep = Annotated[DesktopPrincipal, Depends(get_desktop_principal("identity"))]
BalanceDep = Annotated[DesktopPrincipal, Depends(get_desktop_principal("balance:read"))]
SyncDep = Annotated[DesktopPrincipal, Depends(get_desktop_principal("sync"))]


# Consent-page request; sent with the browser session JWT.
class LinkAuthorizeRequest(BaseModel):
    redirect_uri: str = Field(max_length=255, description="The desktop app's skynet:// or skynet-staging:// callback.")
    code_challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", description="PKCE S256 challenge.")
    code_challenge_method: Literal["S256"] = Field(description="Only S256 is accepted.")
    scope: str = Field(max_length=255, description="Space-separated desktop scopes.")
    device_name: str = Field(
        min_length=1, max_length=128, description="Computer name shown in the list of linked computers."
    )
    device_hash: str | None = Field(default=None, pattern=_DEVICE_HASH_PATTERN, description=_DEVICE_HASH_DOC)
    image: str = Field(default="", description="Profile picture URL of the browser session, if any.")
    client_id: ClientId = Field(default=DESKTOP_CLIENT_ID, description=_CLIENT_ID_DOC)


class LinkAuthorizeResponse(BaseModel):
    code: str = Field(description="Single-use link code.")
    expires_in: int = Field(description="Code lifetime in seconds.")


class EmailCodeStartRequest(BaseModel):
    email: str = Field(max_length=320, description="Account email the desktop app signs in with.")


class EmailCodeStartResponse(BaseModel):
    expires_in: int = Field(description="Lifetime of the emailed code in seconds.")


class EmailCodeVerifyRequest(BaseModel):
    email: str = Field(max_length=320, description="Account email the code was sent to.")
    code: str = Field(min_length=6, max_length=12, description="The emailed one-time code.")
    totp_code: str = Field(default="", max_length=12, description="Authenticator code, when the account has one.")
    recovery_code: str = Field(
        default="", max_length=64, description="Recovery code instead of the authenticator code."
    )
    code_challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", description="PKCE S256 challenge.")
    code_challenge_method: Literal["S256"] = Field(description="Only S256 is accepted.")
    scope: str = Field(max_length=255, description="Space-separated desktop scopes.")
    device_name: str = Field(
        min_length=1, max_length=128, description="Computer name shown in the list of linked computers."
    )
    device_hash: str | None = Field(default=None, pattern=_DEVICE_HASH_PATTERN, description=_DEVICE_HASH_DOC)
    client_id: ClientId = Field(default=DESKTOP_CLIENT_ID, description=_CLIENT_ID_DOC)
    redirect_uri: str | None = Field(
        default=None, max_length=255, description="The app's link callback. Default: the client's production callback."
    )


class CodeGrantRequest(BaseModel):
    grant_type: Literal["authorization_code"]
    code: str = Field(max_length=128)
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")
    redirect_uri: str = Field(max_length=255)
    client_id: str = Field(max_length=64)


class RefreshGrantRequest(BaseModel):
    grant_type: Literal["refresh_token"]
    refresh_token: str = Field(max_length=128)
    refresh_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{16,128}$",
        description="Random id of this refresh, from a phone. A retry with the same token and id replaces a lost pair.",
    )


class LinkAccount(BaseModel):
    email: str
    name: str


class LinkTokenResponse(BaseModel):
    token_type: Literal["Bearer"] = "Bearer"
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_expires_in: int
    scope: str
    link_id: str
    account: LinkAccount


class LinkRevokeRequest(BaseModel):
    token: str = Field(max_length=128)


class DesktopWhoami(BaseModel):
    email: str
    name: str
    image: str | None = None
    link_id: str
    scopes: list[str]
    device_name: str


class DesktopBalance(BaseModel):
    available_cents: int
    currency: Literal["usd"] = "usd"
    low_balance: bool


# One provider key of the linked account, with its plaintext secret, for the
# Mac app's key sync (SKY-1363). Only a desktop token reads it.
class DesktopProviderKey(BaseModel):
    id: str
    provider: str
    label: str | None = None
    api_base: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    secret: str | None = None
    status: str
    disabled: bool


class DesktopProviderKeys(BaseModel):
    account: str
    keys: list[DesktopProviderKey]


# One row of the linked Macs list in Settings > Security.
class DesktopLinkInfo(BaseModel):
    link_id: str
    device_name: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    client_kind: Literal["desktop", "phone"]


def _canonical_scopes(raw: str, client: LinkClient) -> str:
    """Validate a space-separated scope string and return it in canonical order.

    Args:
        raw: Scope string from the request.
        client: The client that asks; it gets only its own scopes.

    Returns:
        The scopes in the client's order, space-separated.

    Raises:
        DomainError: 400 ``desktop.invalid_scope`` for an empty, unknown or
            badly spaced scope.
    """
    requested = raw.split(" ")
    if not raw or any(scope not in client.scopes for scope in requested):
        raise DomainError("desktop.invalid_scope", status=400)
    return " ".join(scope for scope in client.scopes if scope in requested)


def _check_redirect(redirect_uri: str, client: LinkClient) -> None:
    """Accept only a link callback of the client's own app.

    Args:
        redirect_uri: Redirect URI from the request.
        client: The client that asks.

    Raises:
        DomainError: 400 ``desktop.invalid_redirect`` for any other value.
    """
    if redirect_uri not in client.redirects:
        raise DomainError("desktop.invalid_redirect", status=400)


def _require_session(request: Request) -> None:
    """Refuse a personal access token on a browser-session route.

    Args:
        request: Incoming request, after ``get_authenticated_user`` ran.

    Raises:
        DomainError: 403 ``desktop.session_required`` for a ``skyd_`` caller.
    """
    if getattr(request.state, "auth_channel", None) == "api_token":
        raise DomainError("desktop.session_required", status=403)


def _s256(verifier: str) -> str:
    """Return the PKCE S256 challenge for ``verifier``."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _client_address(request: Request) -> str:
    """Return the caller address for the code-exchange rate limit.

    The last ``X-Forwarded-For`` hop is the one the hosting proxy appended, so
    a client cannot pick its own bucket by sending the header.

    Args:
        request: Incoming request.

    Returns:
        The address, or ``"unknown"`` when none is available.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    if hops:
        return hops[-1]
    return request.client.host if request.client else "unknown"


def _limit(key: str, *, limit: int, window_seconds: int) -> None:
    """Apply the shared Redis rate limiter to ``key``.

    Args:
        key: Caller-scoped limiter key.
        limit: Maximum hits in the window.
        window_seconds: Window length in seconds.

    Raises:
        DomainError: 429 ``rate_limit.exceeded`` over the limit.
    """
    RateLimiter(shared_redis_client()).enforce(key, limit=limit, window_seconds=window_seconds)


def _revoke_link(session: Session, link_id: str, now: datetime) -> None:
    """Mark a link revoked so every token of it fails on the next call, and forget its phone.

    Token rows stay, so a later call with one of them reports
    ``desktop.link_revoked`` instead of an unknown token.

    Args:
        session: Open ORM session; the caller commits.
        link_id: Link to revoke.
        now: Current UTC time.
    """
    session.execute(
        update(DesktopLinkModel)
        .where(DesktopLinkModel.id == link_id, DesktopLinkModel.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    # After the link: a registration holds the link lock, so its device is visible here.
    session.execute(delete(MobileDeviceModel).where(MobileDeviceModel.link_id == link_id))


def _revoke_same_mac_links(session: Session, link: DesktopLinkModel, now: datetime) -> None:
    """Revoke the user's other live links from the Mac of ``link``.

    Each Mac keeps at most one live link (SKY-1302). Links of other users and
    links without a hash are never touched, and a phone never replaces a Mac.

    Args:
        session: Open ORM session; the caller commits.
        link: The new link; it needs a ``device_hash``.
        now: Current UTC time.
    """
    old_ids = session.scalars(
        select(DesktopLinkModel.id).where(
            DesktopLinkModel.username == link.username,
            DesktopLinkModel.device_hash == link.device_hash,
            DesktopLinkModel.client_kind == link.client_kind,
            DesktopLinkModel.id != link.id,
            DesktopLinkModel.revoked_at.is_(None),
        )
    ).all()
    for old_id in old_ids:
        _revoke_link(session, old_id, now)


def _revoke_for_reuse(session: Session, link: DesktopLinkModel, now: datetime) -> None:
    """Revoke ``link`` for refresh-token reuse, email the owner, and refuse the call.

    Args:
        session: Open ORM session; committed here.
        link: Link whose refresh token was reused.
        now: Current UTC time.

    Raises:
        DomainError: Always, 401 ``desktop.link_revoked``.
    """
    _revoke_link(session, link.id, now)
    session.commit()
    # Sent inline: background tasks do not run when the route raises.
    _send_notice(*_link_reuse_notice(link))
    raise DomainError("desktop.link_revoked", status=401)


# Settings > Security lists the linked Macs and removes them.
_SECURITY_SETTINGS_PATH = "/?settings=security"


class LinkNotice(NamedTuple):
    """A link security notice, unpackable as ``to, subject, body, html``."""

    to: str
    subject: str
    body: str
    html: str


def _send_notice(to: str, subject: str, body: str, html_body: str) -> None:
    """Email the account owner a link security notice, best effort.

    A notice must never fail or change the token call that caused it.

    Args:
        to: Account email.
        subject: Subject line.
        body: Plain-text body.
        html_body: HTML alternative on the shared email layout.
    """
    if not email_configured():
        return
    try:
        send_email(to, subject, body, html_body=html_body)
    except Exception:  # A failed notice must not fail the token call.
        logger.warning("desktop link notice was not sent", exc_info=True)


def _notice_html(subject: str, detail: str, tone: Literal["warn", "bad"], button: tuple[str, str] | None) -> str:
    """Render a link notice on the shared email layout.

    Args:
        subject: Subject line, also the headline.
        detail: The notice text, as in the plain-text body.
        tone: Status color of the "Security" label.
        button: Optional ``(label, url)`` call to action.

    Returns:
        The HTML alternative of the notice.
    """
    return render_email_html(
        EmailContent(
            locale="en",
            subject=subject,
            headline=subject,
            status=("Security", tone),
            detail=detail,
            button=button,
        )
    )


def _link_created_notice(link: DesktopLinkModel) -> LinkNotice:
    """Build the notice for a new link.

    Args:
        link: The new link.

    Returns:
        The ``(to, subject, body, html)`` of the notice.
    """
    device, subject = (
        ("iPhone", "An iPhone was linked to your Skynet account")
        if is_phone(link.client_kind)
        else ("computer", "A computer was linked to your Skynet account")
    )
    linked = f'The {device} "{link.device_name}" is now linked to your Skynet account.'
    action = f"If you did not link this {device}, open Settings > Security on the Skynet website and remove it."
    button = ("Open Settings", absolute_url(_SECURITY_SETTINGS_PATH))
    html_body = _notice_html(subject, f"{linked} {action}", "warn", button)
    return LinkNotice(link.username, subject, f"{linked}\n\n{action}", html_body)


def _link_reuse_notice(link: DesktopLinkModel) -> LinkNotice:
    """Build the notice for a link revoked for refresh-token reuse.

    Args:
        link: The revoked link.

    Returns:
        The ``(to, subject, body, html)`` of the notice.
    """
    device = "iPhone" if is_phone(link.client_kind) else "computer"
    removed = (
        f'Skynet removed the link to the {device} "{link.device_name}". '
        f"An old sign-in token of this {device} was used again. Someone can have a copy of it."
    )
    action = f"To continue, link the {device} again from the Skynet app."
    subject = f"Skynet removed a linked {device}"
    # No button: the Mac links again from the Mac app, not from a web page.
    html_body = _notice_html(subject, f"{removed} {action}", "bad", None)
    return LinkNotice(link.username, subject, f"{removed}\n\n{action}", html_body)


def _account(session: Session, username: str) -> LinkAccount:
    """Return the account email and display name for ``username``.

    Args:
        session: Open ORM session.
        username: Account identity (lowercased email).

    Returns:
        The account, with the email as name when no user row exists.
    """
    user = session.get(UserModel, username)
    return LinkAccount(email=username, name=user.name if user is not None and user.name else username)


def _mint_pair(session: Session, link: DesktopLinkModel, parent_hash: str | None, now: datetime) -> LinkTokenResponse:
    """Create an access and a refresh token for ``link``.

    Args:
        session: Open ORM session; the caller commits.
        link: Live link that owns the tokens.
        parent_hash: Hash of the refresh token this pair replaces, if any.
        now: Current UTC time.

    Returns:
        The token response with the plaintext tokens.
    """
    access = generate_desktop_token(TOKEN_KIND_ACCESS)
    refresh = generate_desktop_token(TOKEN_KIND_REFRESH)
    for token, kind, ttl in (
        (access, TOKEN_KIND_ACCESS, ACCESS_TOKEN_TTL),
        (refresh, TOKEN_KIND_REFRESH, REFRESH_TOKEN_IDLE_TTL),
    ):
        session.add(
            DesktopTokenModel(
                token_hash=hash_api_token(token),
                link_id=link.id,
                kind=kind,
                parent_hash=parent_hash,
                created_at=now,
                expires_at=now + ttl,
            )
        )
    return LinkTokenResponse(
        access_token=access,
        expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
        refresh_token=refresh,
        refresh_expires_in=int(REFRESH_TOKEN_IDLE_TTL.total_seconds()),
        scope=link.scopes,
        link_id=link.id,
        account=_account(session, link.username),
    )


def _link_info(link: DesktopLinkModel) -> DesktopLinkInfo:
    """Convert a link row to its Settings representation."""
    return DesktopLinkInfo(
        link_id=link.id,
        device_name=link.device_name,
        scopes=link.scopes.split(),
        created_at=as_utc(link.created_at),
        last_used_at=as_utc(link.last_used_at) if link.last_used_at is not None else None,
        client_kind=CLIENT_KIND_PHONE if is_phone(link.client_kind) else CLIENT_KIND_DESKTOP,
    )


def _refresh_retry_allowed(
    session: Session, link: DesktopLinkModel, row: DesktopTokenModel, refresh_id: str | None, age: timedelta
) -> bool:
    """Return whether a used refresh token may replace the pair it minted.

    The caller holds the link lock, so no other refresh changes the answer.

    Args:
        session: Open ORM session.
        link: The locked link.
        row: The presented refresh token, already rotated.
        refresh_id: The refresh id of this call, if any.
        age: Time since the token was rotated.

    Returns:
        True inside the grace window when the new refresh token is unused, for
        a Mac and for a phone that sent no refresh id both times. True for a
        phone with the same refresh id inside the recovery window, when no
        token of the new pair is used.
    """
    used = select(func.count()).where(
        DesktopTokenModel.parent_hash == row.token_hash, DesktopTokenModel.used_at.is_not(None)
    )
    if is_phone(link.client_kind) and (refresh_id is not None or row.refresh_id_hash is not None):
        same_id = (
            refresh_id is not None
            and row.refresh_id_hash is not None
            and secrets.compare_digest(hash_api_token(refresh_id), row.refresh_id_hash)
        )
        return same_id and age <= PHONE_REFRESH_RECOVERY and not session.scalar(used)
    successor_used = session.scalar(used.where(DesktopTokenModel.kind == TOKEN_KIND_REFRESH))
    return not successor_used and age <= REFRESH_REUSE_GRACE


def _add_link_code(
    session: Session,
    username: str,
    *,
    code_challenge: str,
    redirect_uri: str,
    scopes: str,
    device_name: str,
    device_hash: str | None,
    client_kind: str,
    now: datetime,
) -> str:
    """Add a single-use link code for ``username`` and return it.

    Args:
        session: Open ORM session (caller commits).
        username: Account that the link will belong to.
        code_challenge: PKCE S256 challenge of the Mac.
        redirect_uri: Checked callback of the Mac app.
        scopes: Canonical scope string.
        device_name: Mac name shown in Linked Macs.
        device_hash: Hashed hardware id of the Mac, if the Mac sent one.
        client_kind: Kind of the client that asked; the link gets it.
        now: Current UTC time.

    Returns:
        The plaintext link code; only its hash is stored.
    """
    code = secrets.token_urlsafe(32)
    session.add(
        DesktopLinkCodeModel(
            code_hash=hash_api_token(code),
            username=username,
            code_challenge=code_challenge,
            redirect_uri=redirect_uri,
            scopes=scopes,
            device_name=device_name,
            device_hash=device_hash,
            client_kind=client_kind,
            created_at=now,
            expires_at=now + LINK_CODE_TTL,
        )
    )
    return code


def create_desktop_link_router(*, job_store) -> APIRouter:
    """Build the hosted desktop link router.

    Args:
        job_store: Job-store instance whose ORM engine backs the routes.

    Returns:
        A FastAPI ``APIRouter`` with the link, token, revoke, whoami,
        balance, provider key export and Linked Macs routes.
    """
    router = APIRouter()
    billing = StripeBillingService(engine=job_store.engine)
    vault = ProviderKeyVault(engine=job_store.engine)

    def exchange_code(body: CodeGrantRequest, request: Request, tasks: BackgroundTasks) -> LinkTokenResponse:
        """Exchange a link code and PKCE verifier for a new link and token pair.

        Args:
            body: Code grant.
            request: Incoming request, for the per-address limit.
            tasks: Response background tasks; the link notice goes there.

        Returns:
            The new token pair.

        Raises:
            DomainError: 400 ``desktop.invalid_grant``, 401
                ``auth.invalid_token`` when the account is gone, or 429.
        """
        _limit(f"desktop-link-code:{_client_address(request)}", limit=30, window_seconds=60)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            code = session.get(DesktopLinkCodeModel, hash_api_token(body.code))
            if code is None:
                raise DomainError("desktop.invalid_grant", status=400)
            # User row, then code: the account deletion takes the user lock
            # first, so the opposite order deadlocks. After a deletion this
            # finds no user and the re-read finds no code (R782E-1).
            owner = session.get(UserModel, code.username, with_for_update=True)
            code = session.get(
                DesktopLinkCodeModel, hash_api_token(body.code), with_for_update=True, populate_existing=True
            )
            if code is None:
                raise DomainError("desktop.invalid_grant", status=400)
            if code.used_at is not None:
                # A replayed code means someone else holds it: end what it made.
                if code.link_id is not None:
                    _revoke_link(session, code.link_id, now)
                    session.commit()
                raise DomainError("desktop.invalid_grant", status=400)
            client = LINK_CLIENTS.get(body.client_id)
            matches = (
                client is not None
                and client.kind == code.client_kind
                and body.redirect_uri == code.redirect_uri
                and secrets.compare_digest(_s256(body.code_verifier), code.code_challenge)
            )
            # Any wrong attempt spends the code, so a verifier cannot be guessed.
            code.used_at = now
            if not matches or as_utc(code.expires_at) <= now:
                session.commit()
                raise DomainError("desktop.invalid_grant", status=400)
            # An orphan code, such as one left by an older release, never links.
            if owner is None:
                session.commit()
                raise DomainError("auth.invalid_token", status=401)
            link = DesktopLinkModel(
                id=f"dl_{uuid.uuid4()}",
                username=code.username,
                device_name=code.device_name,
                scopes=code.scopes,
                created_at=now,
                absolute_expires_at=now + LINK_ABSOLUTE_TTL,
                device_hash=code.device_hash,
                client_kind=code.client_kind,
            )
            session.add(link)
            if link.device_hash is not None:
                _revoke_same_mac_links(session, link, now)
            code.link_id = link.id
            response = _mint_pair(session, link, None, now)
            session.commit()
            tasks.add_task(_send_notice, *_link_created_notice(link))
        return response

    def refresh_pair(body: RefreshGrantRequest) -> LinkTokenResponse:
        """Rotate a refresh token, with reuse detection.

        Args:
            body: Refresh grant.

        Returns:
            The new token pair.

        Raises:
            DomainError: 400 ``desktop.invalid_grant`` for an unknown, expired
                or non-refresh token; 401 ``desktop.link_revoked`` for a dead
                link, a superseded refresh token, or a reuse that
                :func:`_refresh_retry_allowed` refuses; 429.
        """
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            token_hash = hash_api_token(body.refresh_token)
            row = session.get(DesktopTokenModel, token_hash)
            if row is None or row.kind != TOKEN_KIND_REFRESH:
                raise DomainError("desktop.invalid_grant", status=400)
            # Lock the link before the token, so every refresh of one link runs
            # in turn. Locking only the presented token let a replayed older
            # token miss a concurrent rotation of its successor (READ COMMITTED)
            # and fork the link into two live pairs.
            link = session.get(DesktopLinkModel, row.link_id, with_for_update=True)
            row = session.get(DesktopTokenModel, token_hash, with_for_update=True, populate_existing=True)
            # The idle rule of link_is_live is left out on purpose: the
            # presented token decides it below, and an idle-expired token keeps
            # its 400 desktop.invalid_grant answer.
            if link is None or row is None or link.revoked_at is not None or as_utc(link.absolute_expires_at) <= now:
                raise DomainError("desktop.link_revoked", status=401)
            _limit(f"desktop-link-refresh:{link.id}", limit=60, window_seconds=3600)
            if row.superseded_at is not None:
                # A grace retry replaced this pair, so the honest Mac never holds it.
                _revoke_for_reuse(session, link, now)
            if row.used_at is not None:
                if not _refresh_retry_allowed(session, link, row, body.refresh_id, now - as_utc(row.used_at)):
                    _revoke_for_reuse(session, link, now)
                # The caller cannot be told from a thief here. Kill the access
                # token of the replaced pair, and keep its refresh row as a
                # superseded marker: whoever holds the other pair is caught
                # at its next refresh.
                children = session.scalars(
                    select(DesktopTokenModel).where(
                        DesktopTokenModel.parent_hash == token_hash, DesktopTokenModel.superseded_at.is_(None)
                    )
                ).all()
                for child in children:
                    if child.kind == TOKEN_KIND_REFRESH:
                        child.superseded_at = now
                    else:
                        session.delete(child)
            elif as_utc(row.expires_at) <= now:
                raise DomainError("desktop.invalid_grant", status=400)
            else:
                row.used_at = now
                if body.refresh_id is not None and is_phone(link.client_kind):
                    row.refresh_id_hash = hash_api_token(body.refresh_id)
            response = _mint_pair(session, link, token_hash, now)
            session.commit()
        return response

    @router.post(
        "/desktop/link/authorize",
        response_model=LinkAuthorizeResponse,
        summary="Approve a computer link and issue a single-use link code",
    )
    def authorize_link(
        body: LinkAuthorizeRequest, request: Request, user: AuthenticatedUserDep
    ) -> LinkAuthorizeResponse:
        """Issue a 60 s single-use link code for the signed-in browser user.

        Args:
            body: Consent request from the hosted consent page.
            request: Incoming request; tells a session JWT from a PAT.
            user: Signed-in user who approves the link.

        Returns:
            The link code and its lifetime.

        Raises:
            DomainError: 403 ``desktop.session_required`` for a PAT caller, or
                for a link that asks for the ``remote`` scope,
                400 ``desktop.invalid_redirect`` or ``desktop.invalid_scope``,
                401 ``auth.invalid_token`` when the account is gone, or 429.
        """
        _require_session(request)
        _limit(f"desktop-link-authorize:{user.username}", limit=10, window_seconds=3600)
        client = LINK_CLIENTS[body.client_id]
        _check_redirect(body.redirect_uri, client)
        scopes = _canonical_scopes(body.scope, client)
        # The session token of a chat on a linked Mac is no person in a browser.
        if REMOTE_SCOPE in scopes.split() and user.desktop:
            raise DomainError("desktop.session_required", status=403)
        device_name = body.device_name.strip()
        if not device_name:
            raise DomainError("desktop.invalid_device_name", status=400)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            # A session JWT outlives an account deletion until it expires. The
            # lock waits for an open deletion, so no code outlives it (R782E-1).
            account = session.get(UserModel, user.username, with_for_update=True)
            if account is None:
                raise DomainError("auth.invalid_token", status=401)
            # An account whose last provider sign-in predates the picture column
            # has no image_url, so the Mac app showed initials (SKY-249). Same
            # rule as /auth/oauth/provision; anything else is ignored, not rejected.
            if body.image.startswith("https://") and len(body.image) <= _IMAGE_URL_MAX_LENGTH:
                account.image_url = body.image
            code = _add_link_code(
                session,
                user.username,
                code_challenge=body.code_challenge,
                redirect_uri=body.redirect_uri,
                scopes=scopes,
                device_name=device_name,
                device_hash=body.device_hash,
                client_kind=client.kind,
                now=now,
            )
            session.commit()
        return LinkAuthorizeResponse(code=code, expires_in=int(LINK_CODE_TTL.total_seconds()))

    @router.post(
        "/desktop/link/email/start",
        response_model=EmailCodeStartResponse,
        summary="Email a one-time sign-in code to the desktop app user",
    )
    def start_email_sign_in(body: EmailCodeStartRequest, request: Request) -> EmailCodeStartResponse:
        """Email a 6-digit code that signs the desktop app in to this address.

        The answer is the same whether or not an account exists, so the route
        does not reveal which emails have accounts. A repeat request inside the
        resend cooldown sends nothing.

        Args:
            body: The email to sign in with.
            request: Incoming request, for the per-address limit.

        Returns:
            The code lifetime.

        Raises:
            DomainError: 422 ``accounts.invalid_email``, 503
                ``desktop.email_unavailable`` without a mail relay, 502
                ``accounts.email_send_failed`` when the send fails, or 429.
        """
        _limit(f"desktop-email-start:{_client_address(request)}", limit=20, window_seconds=3600)
        email = _normalise_email(body.email)
        if not _EMAIL_RE.match(email):
            raise DomainError("accounts.invalid_email", status=422)
        if not email_configured():
            raise DomainError("desktop.email_unavailable", status=503)
        _limit(f"desktop-email-start:{email}", limit=5, window_seconds=3600)
        with Session(job_store.engine) as session:
            if verification_code_on_cooldown(session, email):
                return EmailCodeStartResponse(expires_in=int(VERIFY_CODE_TTL.total_seconds()))
            code = issue_verification_code(session, email)
            session.commit()
        subject, html, text = render_account_email("sign_in", code, minutes=SIGN_IN_CODE_MINUTES)
        try:
            send_email(email, subject, text, html_body=html)
        except (OSError, RuntimeError) as exc:
            raise DomainError("accounts.email_send_failed", status=502) from exc
        return EmailCodeStartResponse(expires_in=int(VERIFY_CODE_TTL.total_seconds()))

    @router.post(
        "/desktop/link/email/verify",
        response_model=LinkAuthorizeResponse,
        summary="Trade an emailed code for a single-use computer link code",
    )
    def verify_email_sign_in(body: EmailCodeVerifyRequest, request: Request) -> LinkAuthorizeResponse:
        """Check the emailed code and the second factor, then issue a link code.

        The web email sign-in shares the code and account logic through
        :func:`complete_email_sign_in`, so a missing account is created
        verified and without a password, and the code is used up only when the
        whole sign-in succeeds.

        Args:
            body: The email, its code, any second factor and the PKCE request.
            request: Incoming request, for the per-address limit.

        Returns:
            A single-use link code for ``/desktop/link/token`` with the
            requested redirect, or the client's production redirect.

        Raises:
            DomainError: 400 ``desktop.invalid_code``, ``desktop.invalid_scope``,
                ``desktop.invalid_redirect`` or ``desktop.invalid_device_name``; 403
                ``desktop.browser_approval_required`` for the ``remote`` scope; 401
                ``desktop.two_factor_required`` or
                ``accounts.invalid_second_factor``; 429; 503 when sign-ups or monthly users are at their cap.
        """
        _limit(f"desktop-email-verify:{_client_address(request)}", limit=30, window_seconds=3600)
        email = _normalise_email(body.email)
        _limit(f"desktop-email-verify:{email}", limit=10, window_seconds=3600)
        client = LINK_CLIENTS[body.client_id]
        redirect_uri = client.default_redirect if body.redirect_uri is None else body.redirect_uri
        _check_redirect(redirect_uri, client)
        scopes = _canonical_scopes(body.scope, client)
        # This route has no approval page, and access to a mailbox must not open a computer.
        if REMOTE_SCOPE in scopes.split():
            raise DomainError("desktop.browser_approval_required", status=403)
        device_name = body.device_name.strip()
        if not device_name:
            raise DomainError("desktop.invalid_device_name", status=400)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            complete_email_sign_in(
                session,
                job_store,
                email=email,
                code=body.code,
                totp_code=body.totp_code,
                recovery_code=body.recovery_code,
                source=_client_address(request),
                now=now,
                invalid_code="desktop.invalid_code",
                two_factor_required="desktop.two_factor_required",
            )
            code = _add_link_code(
                session,
                email,
                code_challenge=body.code_challenge,
                redirect_uri=redirect_uri,
                scopes=scopes,
                device_name=device_name,
                device_hash=body.device_hash,
                client_kind=client.kind,
                now=now,
            )
            session.commit()
        return LinkAuthorizeResponse(code=code, expires_in=int(LINK_CODE_TTL.total_seconds()))

    @router.post(
        "/desktop/link/token",
        response_model=LinkTokenResponse,
        summary="Exchange a link code, or rotate a refresh token",
    )
    def link_token(
        body: Annotated[CodeGrantRequest | RefreshGrantRequest, Body(discriminator="grant_type")],
        request: Request,
        tasks: BackgroundTasks,
    ) -> LinkTokenResponse:
        """Run the ``authorization_code`` or ``refresh_token`` grant.

        Args:
            body: The grant.
            request: Incoming request.
            tasks: Response background tasks.

        Returns:
            A new token pair.
        """
        if isinstance(body, CodeGrantRequest):
            return exchange_code(body, request, tasks)
        return refresh_pair(body)

    @router.post("/desktop/link/revoke", summary="Revoke the link that owns a desktop token")
    def revoke_link(body: LinkRevokeRequest) -> dict[str, bool]:
        """Revoke the link of an access or refresh token; always 200 (RFC 7009).

        Args:
            body: The token to revoke.

        Returns:
            ``{"ok": true}`` whether or not the token was known.
        """
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            row = session.get(DesktopTokenModel, hash_api_token(body.token))
            if row is not None:
                _revoke_link(session, row.link_id, now)
                session.commit()
        return {"ok": True}

    @router.get("/desktop/v1/whoami", response_model=DesktopWhoami, summary="Linked account of this computer")
    def whoami(principal: IdentityDep) -> DesktopWhoami:
        """Return the account and link behind the desktop token.

        Args:
            principal: Desktop principal with the ``identity`` scope.

        Returns:
            The account email, name, profile picture, link id, scopes and computer name.
        """
        with Session(job_store.engine) as session:
            account = _account(session, principal.username)
            user = session.get(UserModel, principal.username)
            image = user.image_url if user is not None else None
        return DesktopWhoami(
            email=account.email,
            name=account.name,
            image=image,
            link_id=principal.link_id,
            scopes=[scope for scope in (*DESKTOP_SCOPES, PHONE_SCOPE) if scope in principal.scopes],
            device_name=principal.device_name,
        )

    @router.get("/desktop/v1/balance", response_model=DesktopBalance, summary="Spendable hosted balance")
    def balance(principal: BalanceDep) -> DesktopBalance:
        """Return the hosted spendable balance (grant plus paid, less holds).

        Args:
            principal: Desktop principal with the ``balance:read`` scope.

        Returns:
            Spendable cents and the low-balance flag.
        """
        available = billing.spendable_cents(principal.username)
        return DesktopBalance(available_cents=available, low_balance=available < LOW_BALANCE_CENTS)

    @router.get(
        "/desktop/v1/byok-keys",
        response_model=DesktopProviderKeys,
        summary="Provider keys of the linked account, for the desktop app's key sync",
    )
    def byok_keys(principal: SyncDep, response: Response) -> DesktopProviderKeys:
        """Return the account's provider keys with their plaintext secrets.

        Only a desktop token with the ``sync`` scope reaches this route, so a
        web session never reads a stored secret. A key that the vault key
        cannot decrypt comes without a secret. Nothing here logs a secret.

        Args:
            principal: Desktop principal with the ``sync`` scope.
            response: The answer, marked as not cacheable.

        Returns:
            The account id, so the computer can tell one linked account from
            another, and the keys in key order. The id holds the user row's
            creation time: an account deleted and made again with the same
            email is another account, so the computer reads none of its old pairs
            as deletes.
        """
        response.headers["Cache-Control"] = "no-store"
        with Session(job_store.engine) as session:
            user = session.get(UserModel, principal.username)
            account = principal.username if user is None else f"{principal.username}|{user.created_at.isoformat()}"
        return DesktopProviderKeys(
            account=account,
            keys=[
                DesktopProviderKey(
                    id=key.id,
                    provider=key.provider,
                    label=key.label,
                    api_base=key.api_base,
                    params=key.params,
                    secret=key.secret,
                    status=key.status,
                    disabled=key.disabled,
                )
                for key in vault.export_keys(principal.username)
            ],
        )

    @router.get(
        "/settings/desktop-links",
        response_model=list[DesktopLinkInfo],
        summary="List the caller's linked computers",
    )
    def list_links(request: Request, user: AuthenticatedUserDep) -> list[DesktopLinkInfo]:
        """List the caller's live links, newest first.

        Args:
            request: Incoming request; tells a session JWT from a PAT.
            user: Authenticated caller.

        Returns:
            One row per live link.

        Raises:
            DomainError: 403 ``desktop.session_required`` for a PAT caller.
        """
        _require_session(request)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            links = session.scalars(
                select(DesktopLinkModel)
                .where(
                    DesktopLinkModel.username == user.username,
                    DesktopLinkModel.revoked_at.is_(None),
                    DesktopLinkModel.absolute_expires_at > now,
                    has_live_refresh_token(DesktopLinkModel.id, now),
                )
                .order_by(DesktopLinkModel.created_at.desc())
            ).all()
            return [_link_info(link) for link in links]

    @router.delete(
        "/settings/desktop-links/{link_id}",
        status_code=204,
        summary="Remove a linked computer",
    )
    def remove_link(link_id: str, request: Request, user: AuthenticatedUserDep) -> None:
        """Revoke one of the caller's links and all its tokens at once.

        Args:
            link_id: Link to remove.
            request: Incoming request; tells a session JWT from a PAT.
            user: Authenticated caller; must own the link.

        Raises:
            DomainError: 403 ``desktop.session_required`` for a PAT caller;
                404 ``desktop.link_not_found`` when the caller has no such
                live link.
        """
        _require_session(request)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            link = session.get(DesktopLinkModel, link_id)
            if link is None or link.username != user.username or not link_is_live(session, link, now):
                raise DomainError("desktop.link_not_found", status=404)
            _revoke_link(session, link.id, now)
            session.commit()

    return router
