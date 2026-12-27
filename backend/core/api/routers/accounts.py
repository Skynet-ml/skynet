"""Email-code sign-in and provider account mirroring. [INTERNAL]

Backs the email path on the login screen: Skynet emails a 6-digit code, and
the code signs the user in. A new address gets a verified account with no
password. There is no separate sign-up and no password sign-in. These are the
only unauthenticated routes in the API — they bootstrap a session before any
token exists. To keep them from being a public abuse vector they are gated by
the shared ``BACKEND_AUTH_SECRET``: only the Skynet frontend, which holds that
secret, may call them (server-side, from its NextAuth credentials provider).
OAuth (Google/GitHub) and SSO sign-ins authenticate at the provider; the
frontend then mirrors that identity here through ``/auth/oauth/provision`` so
it has the same ``users`` row and first-sign-in signal as an email sign-in.
The Mac app's email sign-in uses the same code check through
:func:`complete_email_sign_in`.
"""

from __future__ import annotations

import hmac
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ...config import settings
from ...notifications.email_render import render_account_email
from ...storage.models import EmailVerificationCodeModel, UserIdentityModel, UserModel
from ..desktop_auth import as_utc
from ..email_sender import email_configured, send_email
from ..email_verification import (
    VERIFY_CODE_MAX_EMAIL_ATTEMPTS,
    VERIFY_CODE_TTL,
    clear_failed_guesses,
    issue_verification_code,
    record_failed_guess,
    source_locked,
    verification_code_on_cooldown,
)
from ..errors import DomainError
from ..monthly_active_users import enforce_monthly_active_user_limit
from ..passwords import verify_password
from ..rate_limit import enforce_account_rate
from ..two_factor import consume_recovery_code, second_factor_methods, verify_totp
from .experience import new_account_intake_completed_at

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SIGN_IN_CODE_MINUTES = int(VERIFY_CODE_TTL.total_seconds() // 60)
# Width of ``users.image_url``; a longer picture URL is dropped, not rejected.
_IMAGE_URL_MAX_LENGTH = 2048


# Email that asks for a sign-in code (email sign-in step one).
class EmailSignInStartRequest(BaseModel):
    email: str = Field(max_length=320, description="Email to send a one-time sign-in code to.")


# Emailed code, plus the authenticator or recovery code when the account has
# one (email sign-in step two). TOTP wins when both codes arrive.
class EmailSignInVerifyRequest(BaseModel):
    email: str = Field(max_length=320, description="Email the code was sent to.")
    code: str = Field(min_length=6, max_length=12, description="The emailed one-time code.")
    totp_code: str = Field(default="", max_length=12, description="Authenticator code, when the account has one.")
    recovery_code: str = Field(
        default="", max_length=64, description="Recovery code instead of the authenticator code."
    )


# Identity the frontend has already authenticated with an external provider
# (Google, GitHub, SSO) and now mirrors into ``users``.
class OAuthProvisionRequest(BaseModel):
    email: str = Field(description="Provider-asserted email; also the cross-app identity.")
    name: str = Field(default="", description="Display name from the provider profile.")
    other_emails: list[str] = Field(
        default_factory=list,
        max_length=50,
        description=(
            "Other provider-verified emails on the same identity; an existing account "
            "under one of them is reused when none exists under ``email``."
        ),
    )
    provider: str = Field(default="", max_length=32, description="Provider id, such as 'google' or 'github'.")
    provider_account_id: str = Field(
        default="",
        max_length=255,
        description="The provider's stable account id; a linked one decides the account before any email does.",
    )
    # No max_length: a picture is cosmetic, so an oversized one must not fail the sign-in.
    image: str = Field(default="", description="Profile picture URL from the provider profile.")


# Provider picture of a session that provision never saw: the web session
# started before ``users.image_url`` existed, or before the picture changed.
class OAuthPictureRequest(BaseModel):
    email: str = Field(description="The signed-in account.")
    image: str = Field(default="", description="Profile picture URL from the provider profile.")


# Links a provider account to the signed-in account from Settings.
class OAuthLinkRequest(BaseModel):
    username: str = Field(description="The signed-in account the provider account joins.")
    provider: str = Field(min_length=1, max_length=32, description="Provider id, such as 'google' or 'github'.")
    provider_account_id: str = Field(min_length=1, max_length=255, description="The provider's stable account id.")
    provider_email: str = Field(default="", max_length=255, description="The provider account's email, for display.")


# The resolved account the frontend turns into a session — never carries a secret.
class AccountInfo(BaseModel):
    email: str = Field(description="Lowercased account email, which is the identity.")
    name: str = Field(description="Display name.")
    role: str = Field(description="Authorization role: 'admin' or 'user'.")
    first_login: bool = Field(default=False, description="Whether this sign-in is the account's first.")


# Simple acknowledgement for state-changing auth calls. Lives here (not in the
# account-security router) because that router imports from this leaf module, so
# a shared response model can only flow in this direction without a cycle.
class OkResponse(BaseModel):
    ok: bool = Field(default=True, description="Always true on success.")


def _normalise_email(raw: str) -> str:
    """Lowercase and trim an email for use as the stable identity.

    Args:
        raw: Email as supplied by the client.

    Returns:
        The normalized email.
    """
    return raw.strip().lower()


def _existing_account(session: Session, emails: list[str]) -> UserModel | None:
    """Return the first account registered under one of the given emails.

    Args:
        session: Open database session.
        emails: Provider-verified emails, in the provider's order.

    Returns:
        The matching account row, or None when no email has one.
    """
    for raw in emails:
        candidate = _normalise_email(raw)
        if not _EMAIL_RE.match(candidate):
            continue
        row = session.get(UserModel, candidate)
        if row is not None:
            return row
    return None


def _linked_account(session: Session, provider: str, provider_account_id: str) -> UserModel | None:
    """Return the account a provider account was linked to, if any.

    Args:
        session: Open database session.
        provider: Provider id.
        provider_account_id: The provider's stable account id.

    Returns:
        The linked account row, or None when the provider account is unlinked.
    """
    if not provider or not provider_account_id:
        return None
    identity = session.get(UserIdentityModel, (provider, provider_account_id))
    if identity is None:
        return None
    return session.get(UserModel, str(identity.username))


def _role_for(email: str) -> str:
    """Resolve the authorization role for an account email.

    Args:
        email: Normalized account email.

    Returns:
        ``"admin"`` when the email is in the admin allowlist, else ``"user"``.
    """
    return "admin" if email in settings.admin_usernames_set else "user"


def _require_internal_auth(header_value: str | None) -> None:
    """Authorize a call from the trusted frontend via the shared secret.

    Args:
        header_value: Value of the ``X-Internal-Auth`` request header.

    Raises:
        DomainError: 500 when no shared secret is configured (the deployment is
            half-wired); 403 when the header is missing or does not match.
    """
    secret = settings.backend_auth_secret
    if secret is None:
        raise DomainError("auth.not_configured", status=500)
    if not header_value or not hmac.compare_digest(header_value, secret.get_secret_value()):
        raise DomainError("auth.missing_token", status=403)


def _enforce_signup_cap(job_store) -> None:
    """Refuse new accounts at either the account or monthly-active cap.

    The registered-account ceiling bounds sign-up spam while the monthly-active
    ceiling controls actual application demand. Both are independently
    optional. Counts run outside the insert transaction, so simultaneous
    registrations can overshoot the account ceiling by a few rows; monthly
    admission itself remains atomic.

    Args:
        job_store: Job-store instance exposing the applicable counters.

    Raises:
        DomainError: 503 ``accounts.signups_closed`` when either cap is full.
    """
    account_cap = settings.max_total_users
    account_counter = getattr(job_store, "count_users", None)
    if account_cap > 0 and callable(account_counter) and account_counter() >= account_cap:
        raise DomainError("accounts.signups_closed", status=503)
    monthly_cap = settings.max_monthly_active_users
    monthly_counter = getattr(job_store, "count_monthly_active_users", None)
    if monthly_cap <= 0 or not callable(monthly_counter):
        return
    now = datetime.now(UTC)
    month_start = now.date().replace(day=1)
    if monthly_counter(month_start) >= monthly_cap:
        raise DomainError("accounts.signups_closed", status=503)


def _check_email_code(
    session: Session, *, email: str, code: str, source: str, now: datetime, invalid_code: str
) -> EmailVerificationCodeModel:
    """Lock the emailed code of an address and check it. A wrong code counts as a guess.

    Args:
        session: Open ORM session.
        email: Normalized account email.
        code: The emailed one-time code.
        source: Client address of the request, already cut to its column width.
        now: Current UTC time.
        invalid_code: Error code for a missing, wrong, expired or spent code, or
            when the address or the email used up its guesses.

    Returns:
        The locked code row. The caller deletes it when the whole action succeeds.

    Raises:
        DomainError: 400 ``invalid_code``.
    """
    # The lock stops two requests from using one code twice.
    pending = session.get(EmailVerificationCodeModel, email, with_for_update=True)
    if pending is None:
        raise DomainError(invalid_code, status=400)
    if as_utc(pending.expires_at) < now:
        session.delete(pending)
        clear_failed_guesses(session, email)
        session.commit()
        raise DomainError(invalid_code, status=400)
    # A lock keeps the code row until it expires: deleting the row would let
    # a resend start a fresh count (SKY-1195).
    if int(pending.attempts) >= VERIFY_CODE_MAX_EMAIL_ATTEMPTS or source_locked(session, email, source, now):
        raise DomainError(invalid_code, status=400)
    if not verify_password(code.strip(), str(pending.code_hash)):
        record_failed_guess(session, pending, source, now)
        session.commit()
        raise DomainError(invalid_code, status=400)
    return pending


def _check_second_factor(
    session: Session,
    pending: EmailVerificationCodeModel,
    account: UserModel,
    *,
    totp_code: str,
    recovery_code: str,
    source: str,
    now: datetime,
    two_factor_required: str,
) -> None:
    """Check the second factor of an account that has one. A wrong one counts as a guess.

    Args:
        session: Open ORM session.
        pending: The locked code row, which holds the guess count.
        account: The account row. A recovery code is removed from it.
        totp_code: Authenticator code ("" when absent).
        recovery_code: Recovery code ("" when absent).
        source: Client address of the request, already cut to its column width.
        now: Current UTC time.
        two_factor_required: Error code when the account needs a second factor.

    Raises:
        DomainError: 401 ``two_factor_required`` (with a ``methods`` param) or
            ``accounts.invalid_second_factor``.
    """
    methods = second_factor_methods(account)
    if not methods:
        return
    if not totp_code.strip() and not recovery_code.strip():
        raise DomainError(two_factor_required, status=401, methods=" ".join(methods))
    if totp_code.strip():
        passed = verify_totp(str(account.totp_secret), totp_code)
    else:
        passed = consume_recovery_code(account, recovery_code)
    if not passed:
        record_failed_guess(session, pending, source, now)
        session.commit()
        raise DomainError("accounts.invalid_second_factor", status=401)


def prove_account_owner(
    session: Session, *, email: str, code: str, totp_code: str, recovery_code: str, source: str, now: datetime
) -> None:
    """Prove the account owner with a fresh email code and any second factor, before an account deletion.

    The code row stays locked and is deleted in the caller's transaction, so
    the code works one time. A deletion that rolls back keeps the code and
    the recovery code. The user row is read without a lock and never written:
    the deletion must lock the jobs and the wallet before it (SKY-1455).

    Args:
        session: Open ORM session. The caller commits the deletion.
        email: The account's identity, its normalized email.
        code: The emailed one-time code ("" when absent).
        totp_code: Authenticator code ("" when absent).
        recovery_code: Recovery code ("" when absent).
        source: Client address of the request.
        now: Current UTC time.

    Raises:
        DomainError: 400 ``accounts.invalid_verification_code``; 401
            ``accounts.two_factor_required`` or
            ``accounts.invalid_second_factor``; 401
            ``auth.account_not_found`` when the account is gone.
    """
    invalid_code = "accounts.invalid_verification_code"
    if not code.strip():
        # No code is a client that did not ask the person yet, not a guess.
        raise DomainError(invalid_code, status=400)
    source = source[:64]
    pending = _check_email_code(session, email=email, code=code, source=source, now=now, invalid_code=invalid_code)
    account = session.get(UserModel, email)
    if account is None:
        raise DomainError("auth.account_not_found", status=401)
    session.expunge(account)
    _check_second_factor(
        session,
        pending,
        account,
        totp_code=totp_code,
        recovery_code=recovery_code,
        source=source,
        now=now,
        two_factor_required="accounts.two_factor_required",
    )
    session.delete(pending)


def complete_email_sign_in(
    session: Session,
    job_store,
    *,
    email: str,
    code: str,
    totp_code: str,
    recovery_code: str,
    source: str,
    now: datetime,
    invalid_code: str,
    two_factor_required: str,
) -> tuple[UserModel, bool]:
    """Check an emailed sign-in code and any second factor, then sign the account in.

    Shared by the web and the Mac app email sign-in. The emailed code proves
    control of the address, so a missing account is created verified and
    without a password, the way a provider sign-in creates it. The code is
    used up only when the whole sign-in succeeds, so the second-factor step can
    retry with the same code. Every failed code or second factor counts
    against the client address's guess limit and the email's ceiling.

    Args:
        session: Open ORM session. The caller commits on success.
        job_store: Job-store instance exposing the account and monthly-active counters.
        email: Normalized account email.
        code: The emailed one-time code.
        totp_code: Authenticator code ("" when absent).
        recovery_code: Recovery code ("" when absent).
        source: Client address of the sign-in request.
        now: Current UTC time.
        invalid_code: Error code for a missing, wrong, expired or spent code, or
            when the address or the email used up its guesses.
        two_factor_required: Error code when the account needs a second factor.

    Returns:
        The signed-in account row and whether this is its first sign-in.

    Raises:
        DomainError: 400 ``invalid_code``; 401 ``two_factor_required`` (with a
            ``methods`` param) or ``accounts.invalid_second_factor``; 503 when
            sign-ups or monthly users are at their cap.
    """
    source = source[:64]
    pending = _check_email_code(session, email=email, code=code, source=source, now=now, invalid_code=invalid_code)
    account = session.get(UserModel, email, with_for_update=True)
    if account is not None:
        _check_second_factor(
            session,
            pending,
            account,
            totp_code=totp_code,
            recovery_code=recovery_code,
            source=source,
            now=now,
            two_factor_required=two_factor_required,
        )
    if account is None:
        _enforce_signup_cap(job_store)
        account = UserModel(
            email=email,
            name=email,
            password_hash="",
            created_at=now,
            email_verified=True,
            intake_completed_at=new_account_intake_completed_at(),
        )
        session.add(account)
    elif not bool(account.email_verified):
        # Whoever set this password never proved the address. The code just
        # proved it, so that password must not stay a way in.
        account.password_hash = ""
        account.email_verified = True
    enforce_monthly_active_user_limit(job_store, email, exempt=_role_for(email) == "admin")
    first_login = account.last_login_at is None
    account.last_login_at = now
    session.delete(pending)
    clear_failed_guesses(session, email)
    return account, first_login


def create_accounts_router(*, job_store) -> APIRouter:
    """Build the account router: email-code sign-in and provider mirroring.

    Args:
        job_store: Job-store instance whose ORM engine backs the routes.

    Returns:
        A FastAPI ``APIRouter`` exposing the internal sign-in routes.
    """
    router = APIRouter()

    @router.post(
        "/auth/email/start",
        response_model=OkResponse,
        summary="Email a one-time sign-in code (internal)",
    )
    def start_email_sign_in(
        body: EmailSignInStartRequest,
        x_internal_auth: Annotated[str | None, Header()] = None,
    ) -> OkResponse:
        """Email a 6-digit code that signs the browser in to this address.

        The answer is the same whether or not an account exists, so the route
        does not reveal which emails have accounts. A repeat request inside the
        resend cooldown sends nothing.

        Args:
            body: The email to sign in with.
            x_internal_auth: Shared-secret header proving the trusted frontend.

        Returns:
            Acknowledgement (identical for known and unknown emails).

        Raises:
            DomainError: 403 on a bad internal secret; 422
                ``accounts.invalid_email`` or ``accounts.email_delivery_unavailable``
                when the deployment has no SMTP relay; 429 over the per-email
                limit; 502 when the relay rejects the send.
        """
        _require_internal_auth(x_internal_auth)
        email = _normalise_email(body.email)
        if not _EMAIL_RE.match(email):
            raise DomainError("accounts.invalid_email", status=422)
        if not email_configured():
            raise DomainError("accounts.email_delivery_unavailable", status=422)
        enforce_account_rate(email, "sign-in-start")
        with Session(job_store.engine) as session:
            if verification_code_on_cooldown(session, email):
                return OkResponse()
            code = issue_verification_code(session, email)
            session.commit()
        subject, html, text = render_account_email("sign_in", code, minutes=SIGN_IN_CODE_MINUTES)
        try:
            send_email(email, subject, text, html_body=html)
        except (OSError, RuntimeError) as exc:
            raise DomainError("accounts.email_send_failed", status=502) from exc
        return OkResponse()

    @router.post(
        "/auth/email/verify",
        response_model=AccountInfo,
        summary="Sign in with an emailed one-time code (internal)",
    )
    def verify_email_sign_in(
        body: EmailSignInVerifyRequest,
        x_internal_auth: Annotated[str | None, Header()] = None,
        x_client_address: Annotated[str | None, Header()] = None,
    ) -> AccountInfo:
        """Check the emailed code and any second factor, then return the account.

        Args:
            body: The email, its code and any authenticator or recovery code.
            x_internal_auth: Shared-secret header proving the trusted frontend.
            x_client_address: The browser's address, as the frontend saw it.
                The internal secret makes it trusted.

        Returns:
            The account (email, display name, role) and whether this is its
            first successful sign-in.

        Raises:
            DomainError: 403 on a bad internal secret; 400
                ``accounts.invalid_verification_code``; 401
                ``accounts.two_factor_required`` (with a ``methods`` param) or
                ``accounts.invalid_second_factor``; 429 over the per-email
                limit; 503 when sign-ups or monthly users are at their cap.
        """
        _require_internal_auth(x_internal_auth)
        email = _normalise_email(body.email)
        enforce_account_rate(email, "sign-in-verify")
        with Session(job_store.engine) as session:
            account, first_login = complete_email_sign_in(
                session,
                job_store,
                email=email,
                code=body.code,
                totp_code=body.totp_code,
                recovery_code=body.recovery_code,
                source=x_client_address or "unknown",
                now=datetime.now(UTC),
                invalid_code="accounts.invalid_verification_code",
                two_factor_required="accounts.two_factor_required",
            )
            name = str(account.name)
            session.commit()
        return AccountInfo(email=email, name=name, role=_role_for(email), first_login=first_login)

    @router.post(
        "/auth/oauth/provision",
        response_model=AccountInfo,
        summary="Record a sign-in through an external identity provider",
    )
    def provision_oauth(
        body: OAuthProvisionRequest,
        x_internal_auth: Annotated[str | None, Header()] = None,
    ) -> AccountInfo:
        """Mirror a provider-authenticated identity into ``users`` and return it.

        The frontend has already authenticated the user with Google, GitHub, or
        the SSO IdP; nothing is verified here beyond the internal secret. The
        first sign-in creates a row with no password, and later sign-ins only
        stamp ``last_login_at``. An account with the same email is reused
        untouched, so one person
        stays one identity however they sign in. When no account exists under
        the email, an account under one of the provider's other verified emails
        is reused instead. An existing account whose email was never confirmed
        loses its password, since the provider is the first proof of ownership.

        Args:
            body: Provider-asserted email, display name, other verified emails
                and profile picture URL (kept only when it is ``https``).
            x_internal_auth: Shared-secret header proving the caller is the
                trusted frontend.

        Returns:
            The account (email, display name, role) and whether this is its
            first successful sign-in.

        Raises:
            DomainError: 403 on a bad internal secret; 422 on an invalid email.
        """
        _require_internal_auth(x_internal_auth)
        email = _normalise_email(body.email)
        if not _EMAIL_RE.match(email):
            raise DomainError("accounts.invalid_email", status=422)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            row = _linked_account(session, body.provider, body.provider_account_id)
            linked = row is not None
            if row is None:
                row = session.get(UserModel, email)
            if row is None:
                row = _existing_account(session, body.other_emails)
            if row is not None and not linked and not bool(row.email_verified):
                # The password was set by whoever registered the address without
                # ever proving it; the provider just proved it, so that password
                # must not keep a way into the owner's account.
                row.password_hash = ""
                row.email_verified = True
            if row is None:
                # The provider already vouched for the email, so the row starts
                # verified; sign-in never uses a password.
                row = UserModel(
                    email=email,
                    name=body.name.strip() or email,
                    password_hash="",
                    created_at=now,
                    email_verified=True,
                    intake_completed_at=new_account_intake_completed_at(),
                )
                session.add(row)
            if not linked and body.provider and body.provider_account_id:
                session.merge(
                    UserIdentityModel(
                        provider=body.provider,
                        provider_account_id=body.provider_account_id,
                        username=str(row.email),
                        provider_email=email,
                        created_at=now,
                    )
                )
            if body.image.startswith("https://") and len(body.image) <= _IMAGE_URL_MAX_LENGTH:
                row.image_url = body.image
            first_login = row.last_login_at is None
            row.last_login_at = now
            email = str(row.email)
            name = str(row.name)
            session.commit()
        return AccountInfo(email=email, name=name, role=_role_for(email), first_login=first_login)

    @router.post("/auth/local/session", response_model=AccountInfo, include_in_schema=False)
    def local_session(x_internal_auth: Annotated[str | None, Header()] = None) -> AccountInfo:
        """Sign in the single local-mode user, creating it on first use.

        Only the desktop app's own frontend holds the internal secret, and the
        hosted-safety check keeps local mode off any network-reachable
        deployment, so no password is needed. The row has an empty hash.

        Args:
            x_internal_auth: Shared-secret header proving the caller is the
                trusted frontend.

        Returns:
            The local account and whether this is its first sign-in.

        Raises:
            DomainError: 404 outside local mode; 403 on a bad internal secret.
        """
        if not settings.local_mode:
            raise DomainError("local.not_available", status=404)
        _require_internal_auth(x_internal_auth)
        email = _normalise_email(settings.local_user_email)
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            row = session.get(UserModel, email)
            if row is None:
                row = UserModel(
                    email=email,
                    name=email,
                    password_hash="",
                    created_at=now,
                    email_verified=True,
                    intake_completed_at=new_account_intake_completed_at(),
                )
                session.add(row)
            first_login = row.last_login_at is None
            row.last_login_at = now
            name = str(row.name)
            session.commit()
        return AccountInfo(email=email, name=name, role=_role_for(email), first_login=first_login)

    @router.post("/auth/oauth/picture", include_in_schema=False)
    def save_oauth_picture(
        body: OAuthPictureRequest,
        x_internal_auth: Annotated[str | None, Header()] = None,
    ) -> dict[str, bool]:
        """Save the provider picture of a signed-in session on its account.

        Hosted whoami gives the desktop app ``users.image_url``, but the web app
        shows the session picture. The frontend calls this once per session
        so the two agree without a new sign-in or a new computer link. Like
        provision, only an https URL that fits the column is kept.

        Args:
            body: The account email and its session picture URL.
            x_internal_auth: Shared-secret header proving the caller is the
                trusted frontend.

        Returns:
            ``{"ok": True}``, also when there is no account or the URL is ignored.
        """
        _require_internal_auth(x_internal_auth)
        if not (body.image.startswith("https://") and len(body.image) <= _IMAGE_URL_MAX_LENGTH):
            return {"ok": True}
        with Session(job_store.engine) as session:
            row = session.get(UserModel, _normalise_email(body.email))
            if row is not None and row.image_url != body.image:
                row.image_url = body.image
                session.commit()
        return {"ok": True}

    @router.post(
        "/auth/oauth/link",
        response_model=AccountInfo,
        summary="Link a provider account to a signed-in account",
    )
    def link_oauth(
        body: OAuthLinkRequest,
        x_internal_auth: Annotated[str | None, Header()] = None,
    ) -> AccountInfo:
        """Make a Google or GitHub account sign in to an existing account.

        The frontend calls this after the user, already signed in, finishes
        the provider's consent screen from Settings. Linking goes by the
        provider's account id, so the provider's emails never have to match.
        Each account keeps one link per provider; a new one replaces the old.

        Args:
            body: The signed-in account and the provider account joining it.
            x_internal_auth: Shared-secret header proving the caller is the
                trusted frontend.

        Returns:
            The signed-in account, which the session keeps.

        Raises:
            DomainError: 403 on a bad internal secret; 404 when the account
                does not exist; 409 when the provider account already signs in
                to a different account.
        """
        _require_internal_auth(x_internal_auth)
        username = _normalise_email(body.username)
        with Session(job_store.engine) as session:
            row = session.get(UserModel, username, with_for_update=True)
            if row is None:
                raise DomainError("accounts.not_found", status=404)
            existing = session.get(UserIdentityModel, (body.provider, body.provider_account_id))
            if existing is not None and str(existing.username) != username:
                raise DomainError("accounts.identity_in_use", status=409)
            if existing is None:
                session.execute(
                    delete(UserIdentityModel).where(
                        UserIdentityModel.username == username, UserIdentityModel.provider == body.provider
                    )
                )
                session.add(
                    UserIdentityModel(
                        provider=body.provider,
                        provider_account_id=body.provider_account_id,
                        username=username,
                        provider_email=_normalise_email(body.provider_email),
                        created_at=datetime.now(UTC),
                    )
                )
            session.commit()
            return AccountInfo(email=username, name=str(row.name), role=_role_for(username))

    return router
