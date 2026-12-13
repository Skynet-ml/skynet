"""Tests for email-code sign-in, provider account mirroring, and hashing.

The endpoint tests run against a shared in-memory SQLite engine (StaticPool so
the table and rows persist across sessions and the TestClient's worker thread)
and set a known ``BACKEND_AUTH_SECRET`` so the internal-auth gate is exercised
rather than bypassed. Outbound mail is captured in a list, never sent.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pyotp
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Table, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...storage.models import EmailVerificationAttemptModel, EmailVerificationCodeModel, UserIdentityModel, UserModel
from .. import rate_limit
from ..errors import DomainError
from ..passwords import hash_password, verify_password
from ..routers import accounts
from ..routers.accounts import create_accounts_router
from ..two_factor import generate_recovery_codes, hash_recovery_codes

_SECRET = "test-internal-secret"
_AUTH_HEADER = {"X-Internal-Auth": _SECRET}
Mailbox = list[tuple[str, str]]


def test_hash_password_round_trips() -> None:
    """A hashed password verifies, a wrong one does not, and salt randomizes."""
    encoded = hash_password("correct horse battery")
    assert verify_password("correct horse battery", encoded) is True
    assert verify_password("wrong password", encoded) is False
    assert encoded != hash_password("correct horse battery")
    assert encoded.startswith("scrypt$")


def test_verify_password_tolerates_malformed_hash() -> None:
    """A garbage stored value verifies as False instead of raising."""
    assert verify_password("anything", "not-a-real-hash") is False
    assert verify_password("anything", "") is False


class _Store:
    """Minimal store exposing only the SQLAlchemy engine the routes need."""

    def __init__(self, engine: Any) -> None:
        """Hold the engine the accounts router opens sessions on.

        Args:
            engine: A SQLAlchemy engine with the ``users`` table created.
        """
        self.engine = engine


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> Mailbox:
    """Capture the sign-in emails the router sends.

    Args:
        monkeypatch: Pytest fixture used to replace the mail relay.

    Returns:
        The list that collects ``(to, body)`` per sent email.
    """
    sent: Mailbox = []
    monkeypatch.setattr(accounts, "email_configured", lambda: True)
    monkeypatch.setattr(accounts, "send_email", lambda to, subject, body, *, html_body: sent.append((to, body)))
    return sent


@pytest.fixture
def accounts_client(monkeypatch: pytest.MonkeyPatch, mailbox: Mailbox) -> TestClient:
    """Build a client for the accounts router over in-memory SQLite.

    Args:
        monkeypatch: Pytest fixture used to set the shared internal secret.
        mailbox: The captured outbound mail.

    Returns:
        A ``TestClient`` whose app serves the account routes against a shared
        in-memory store holding the ``users`` and sign-in code tables.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    # No Redis in unit tests: the limiter fails open, so the per-email cap
    # never trips here. Pinned so an ambient REDIS_URL can't flip it.
    monkeypatch.setattr(rate_limit, "shared_redis_client", lambda: None)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UserModel.__table__.create(engine)
    UserIdentityModel.__table__.create(engine)
    cast(Table, EmailVerificationCodeModel.__table__).create(engine)
    cast(Table, EmailVerificationAttemptModel.__table__).create(engine)
    store = _Store(engine)
    app = FastAPI()
    app.state.job_store = store

    # The real app's problem-details handler attaches ``code`` + ``params``;
    # mirror just those fields so the assertions see the same envelope.
    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error with its code and params.

        Args:
            request: The failed request.
            exc: The raised domain error.

        Returns:
            The JSON error envelope.
        """
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    app.include_router(create_accounts_router(job_store=store))
    return TestClient(app)


def _start(client: TestClient, mailbox: Mailbox, email: str) -> str:
    """Ask for a sign-in code and return the code from the captured email.

    Args:
        client: Test client.
        mailbox: The captured outbound mail.
        email: Address to sign in with.

    Returns:
        The emailed 6-digit code.
    """
    response = client.post("/auth/email/start", json={"email": email}, headers=_AUTH_HEADER)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}
    match = re.search(r"\b(\d{6})\b", mailbox[-1][1])
    assert match is not None
    return match.group(1)


def _verify(client: TestClient, email: str, code: str, source: str = "203.0.113.7", **extra: str) -> Any:
    """Send an email sign-in code (and any second factor) for checking.

    Args:
        client: Test client.
        email: Address the code went to.
        code: The emailed code.
        source: Browser address that the frontend forwards.
        **extra: ``totp_code`` or ``recovery_code``.

    Returns:
        The response.
    """
    return client.post(
        "/auth/email/verify",
        json={"email": email, "code": code, **extra},
        headers={**_AUTH_HEADER, "X-Client-Address": source},
    )


def _wrong(code: str) -> str:
    """Return a 6-digit code that differs from ``code``."""
    return "000000" if code != "000000" else "111111"


def _add_account(client: TestClient, email: str, **fields: Any) -> None:
    """Insert an account row with the given extra columns.

    Args:
        client: Test client whose store holds the ``users`` table.
        email: Account email.
        **fields: Extra ``UserModel`` columns.
    """
    with Session(cast(FastAPI, client.app).state.job_store.engine) as session:
        session.add(UserModel(email=email, name=fields.pop("name", "Existing"), password_hash="", **fields))
        session.commit()


def test_email_code_creates_a_verified_account_without_a_password(
    accounts_client: TestClient, mailbox: Mailbox
) -> None:
    """A new address gets a verified, password-less account and a first sign-in."""
    code = _start(accounts_client, mailbox, " New@Example.com ")
    assert mailbox[-1][0] == "new@example.com"

    response = _verify(accounts_client, "new@example.com", code)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "email": "new@example.com",
        "name": "new@example.com",
        "role": "user",
        "first_login": True,
    }
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(UserModel, "new@example.com")
        assert row is not None
        assert (row.email_verified, row.password_hash) == (True, "")
        assert row.last_login_at is not None
        assert session.get(EmailVerificationCodeModel, "new@example.com") is None


def test_email_code_signs_in_an_existing_account(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """An existing account keeps its name and row, and the code works only once."""
    _add_account(accounts_client, "hal@example.com", name="Hal", email_verified=True, last_login_at=datetime.now(UTC))
    code = _start(accounts_client, mailbox, "hal@example.com")

    response = _verify(accounts_client, "HAL@example.com", code)

    assert response.status_code == 200, response.text
    assert response.json() == {"email": "hal@example.com", "name": "Hal", "role": "user", "first_login": False}
    again = _verify(accounts_client, "hal@example.com", code)
    assert (again.status_code, again.json()["code"]) == (400, "accounts.invalid_verification_code")


def test_email_code_clears_the_password_of_an_unverified_account(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A password set without proof of the address is cleared once the code proves it."""
    _add_account(accounts_client, "squat@example.com", email_verified=False)
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(UserModel, "squat@example.com")
        assert row is not None
        row.password_hash = hash_password("set-by-someone")
        session.commit()
    code = _start(accounts_client, mailbox, "squat@example.com")

    assert _verify(accounts_client, "squat@example.com", code).status_code == 200
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(UserModel, "squat@example.com")
        assert row is not None
        assert (row.email_verified, row.password_hash) == (True, "")


def test_email_code_asks_for_the_authenticator_code(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """An account with TOTP needs its code, and keeps the email code until then."""
    secret = pyotp.random_base32()
    _add_account(accounts_client, "tia@example.com", email_verified=True, totp_secret=secret)
    code = _start(accounts_client, mailbox, "tia@example.com")

    missing = _verify(accounts_client, "tia@example.com", code)
    assert (missing.status_code, missing.json()["code"]) == (401, "accounts.two_factor_required")
    assert missing.json()["params"]["methods"] == "totp"
    wrong = _verify(accounts_client, "tia@example.com", code, totp_code=_wrong(pyotp.TOTP(secret).now()))
    assert (wrong.status_code, wrong.json()["code"]) == (401, "accounts.invalid_second_factor")
    right = _verify(accounts_client, "tia@example.com", code, totp_code=pyotp.TOTP(secret).now())
    assert right.status_code == 200, right.text


def test_email_code_accepts_a_recovery_code_once(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A recovery code stands in for the authenticator code, and only once."""
    recovery = generate_recovery_codes()
    _add_account(
        accounts_client,
        "rex@example.com",
        email_verified=True,
        totp_secret=pyotp.random_base32(),
        recovery_codes=hash_recovery_codes(recovery),
    )
    code = _start(accounts_client, mailbox, "rex@example.com")
    assert _verify(accounts_client, "rex@example.com", code, recovery_code=recovery[0]).status_code == 200

    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        session.query(EmailVerificationCodeModel).delete()
        session.commit()
    code = _start(accounts_client, mailbox, "rex@example.com")
    reused = _verify(accounts_client, "rex@example.com", code, recovery_code=recovery[0])
    assert (reused.status_code, reused.json()["code"]) == (401, "accounts.invalid_second_factor")


def test_wrong_email_codes_lock_the_client_address(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """Five wrong codes lock the client address, so the right code no longer works from it."""
    code = _start(accounts_client, mailbox, "amy@example.com")
    for _ in range(5):
        response = _verify(accounts_client, "amy@example.com", _wrong(code))
        assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")

    response = _verify(accounts_client, "amy@example.com", code)
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.get(UserModel, "amy@example.com") is None


def test_wrong_authenticator_codes_lock_the_client_address(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """Wrong second factors count against the same address limit as wrong email codes."""
    secret = pyotp.random_base32()
    _add_account(accounts_client, "tom@example.com", email_verified=True, totp_secret=secret)
    code = _start(accounts_client, mailbox, "tom@example.com")
    for _ in range(5):
        _verify(accounts_client, "tom@example.com", code, totp_code=_wrong(pyotp.TOTP(secret).now()))

    response = _verify(accounts_client, "tom@example.com", code, totp_code=pyotp.TOTP(secret).now())
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")


def _end_cooldown(client: TestClient, email: str) -> None:
    """Move the last send back past the resend cooldown, so a new code goes out.

    Args:
        client: Test client.
        email: Address the code went to.
    """
    with Session(cast(FastAPI, client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, email)
        assert row is not None
        row.sent_at = datetime.now(UTC) - timedelta(minutes=2)
        session.commit()


def test_a_new_code_keeps_the_failed_guesses(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A resend inside the code lifetime gives no new guesses, so 5 in total lock this client address (SKY-1195)."""
    code = _start(accounts_client, mailbox, "eve@example.com")
    for _ in range(3):
        _verify(accounts_client, "eve@example.com", _wrong(code))
    _end_cooldown(accounts_client, "eve@example.com")
    code = _start(accounts_client, mailbox, "eve@example.com")
    for _ in range(2):
        _verify(accounts_client, "eve@example.com", _wrong(code))
    _end_cooldown(accounts_client, "eve@example.com")
    code = _start(accounts_client, mailbox, "eve@example.com")

    response = _verify(accounts_client, "eve@example.com", code)
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.get(UserModel, "eve@example.com") is None


def test_a_verify_from_a_locked_address_keeps_the_lock(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A sixth guess keeps the code row and its count, so the next resend gives the address no guesses."""
    code = _start(accounts_client, mailbox, "liz@example.com")
    for _ in range(5):
        _verify(accounts_client, "liz@example.com", _wrong(code))
    sixth = _verify(accounts_client, "liz@example.com", code)
    assert (sixth.status_code, sixth.json()["code"]) == (400, "accounts.invalid_verification_code")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, "liz@example.com")
        assert row is not None
        assert row.attempts == 5
    _end_cooldown(accounts_client, "liz@example.com")
    code = _start(accounts_client, mailbox, "liz@example.com")

    response = _verify(accounts_client, "liz@example.com", code)
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")


def test_a_locked_address_guesses_again_after_its_lifetime(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A resend does not extend an address's lock; once its lifetime ends, the address signs in."""
    code = _start(accounts_client, mailbox, "ned@example.com")
    for _ in range(5):
        _verify(accounts_client, "ned@example.com", _wrong(code))
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationAttemptModel, ("ned@example.com", "203.0.113.7"))
        assert row is not None
        locked_until = row.expires_at
    _end_cooldown(accounts_client, "ned@example.com")
    code = _start(accounts_client, mailbox, "ned@example.com")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationAttemptModel, ("ned@example.com", "203.0.113.7"))
        assert row is not None
        assert row.expires_at == locked_until
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    assert _verify(accounts_client, "ned@example.com", code).status_code == 200
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.query(EmailVerificationAttemptModel).count() == 0


def test_a_new_code_after_the_lifetime_unlocks_the_address(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A resend of an expired code starts the address count again, as a verify on it does (SKY-1195)."""
    code = _start(accounts_client, mailbox, "late@example.com")
    for _ in range(5):
        _verify(accounts_client, "late@example.com", _wrong(code))
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, "late@example.com")
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        row.sent_at = datetime.now(UTC) - timedelta(minutes=31)
        session.commit()

    code = _start(accounts_client, mailbox, "late@example.com")

    assert _verify(accounts_client, "late@example.com", code).status_code == 200


def test_a_failed_guess_deletes_expired_counts_of_other_emails(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """Expired counts do not keep client addresses after their lock ends (SKY-1195)."""
    code = _start(accounts_client, mailbox, "old@example.com")
    _verify(accounts_client, "old@example.com", _wrong(code), source="192.0.2.10")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationAttemptModel, ("old@example.com", "192.0.2.10"))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    code = _start(accounts_client, mailbox, "new@example.com")
    _verify(accounts_client, "new@example.com", _wrong(code))

    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.get(EmailVerificationAttemptModel, ("old@example.com", "192.0.2.10")) is None
        assert session.query(EmailVerificationAttemptModel).filter_by(email="new@example.com").count() == 1


def test_a_locked_address_does_not_lock_the_owner(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """Five wrong guesses from one address leave the code usable from another address (SKY-1195)."""
    code = _start(accounts_client, mailbox, "own@example.com")
    for _ in range(5):
        _verify(accounts_client, "own@example.com", _wrong(code), source="198.51.100.9")
    refused = _verify(accounts_client, "own@example.com", code, source="198.51.100.9")
    assert (refused.status_code, refused.json()["code"]) == (400, "accounts.invalid_verification_code")

    assert _verify(accounts_client, "own@example.com", code).status_code == 200


def test_the_email_ceiling_stops_guesses_from_many_addresses(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """25 wrong guesses over 5 addresses lock the email for all addresses until the code lifetime ends."""
    code = _start(accounts_client, mailbox, "max@example.com")
    for host in range(5):
        for _ in range(5):
            _verify(accounts_client, "max@example.com", _wrong(code), source=f"198.51.100.{host}")
    refused = _verify(accounts_client, "max@example.com", code)
    assert (refused.status_code, refused.json()["code"]) == (400, "accounts.invalid_verification_code")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, "max@example.com")
        assert row is not None
        assert row.attempts == 25
        locked_until = row.expires_at
    _end_cooldown(accounts_client, "max@example.com")
    _start(accounts_client, mailbox, "max@example.com")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, "max@example.com")
        assert row is not None
        assert row.expires_at == locked_until
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        row.sent_at = datetime.now(UTC) - timedelta(minutes=2)
        session.commit()

    code = _start(accounts_client, mailbox, "max@example.com")
    assert _verify(accounts_client, "max@example.com", code).status_code == 200


def test_expired_email_code_is_refused(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A code past its lifetime no longer signs in."""
    code = _start(accounts_client, mailbox, "old@example.com")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(EmailVerificationCodeModel, "old@example.com")
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()

    response = _verify(accounts_client, "old@example.com", code)
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")


def test_verify_without_a_code_request_is_refused(accounts_client: TestClient) -> None:
    """No code was sent, so any code is wrong and no account is created."""
    response = _verify(accounts_client, "ghost@example.com", "123456")
    assert (response.status_code, response.json()["code"]) == (400, "accounts.invalid_verification_code")
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.get(UserModel, "ghost@example.com") is None


def test_email_start_answers_the_same_for_known_and_unknown_emails(
    accounts_client: TestClient, mailbox: Mailbox
) -> None:
    """The start route does not reveal which emails have accounts."""
    _add_account(accounts_client, "known@example.com", email_verified=True)
    known = accounts_client.post("/auth/email/start", json={"email": "known@example.com"}, headers=_AUTH_HEADER)
    unknown = accounts_client.post("/auth/email/start", json={"email": "unknown@example.com"}, headers=_AUTH_HEADER)

    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert [to for to, _ in mailbox] == ["known@example.com", "unknown@example.com"]


def test_email_start_sends_once_per_cooldown(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A second request inside the cooldown answers the same and sends nothing."""
    first = _start(accounts_client, mailbox, "cal@example.com")

    again = accounts_client.post("/auth/email/start", json={"email": "cal@example.com"}, headers=_AUTH_HEADER)

    assert (again.status_code, again.json()) == (200, {"ok": True})
    assert len(mailbox) == 1
    assert _verify(accounts_client, "cal@example.com", first).status_code == 200


def test_email_start_needs_a_relay_and_a_valid_email(
    accounts_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bad address is refused first; without a relay the route says so."""
    bad = accounts_client.post("/auth/email/start", json={"email": "not-an-email"}, headers=_AUTH_HEADER)
    monkeypatch.setattr(accounts, "email_configured", lambda: False)
    off = accounts_client.post("/auth/email/start", json={"email": "dee@example.com"}, headers=_AUTH_HEADER)

    assert (bad.status_code, bad.json()["code"]) == (422, "accounts.invalid_email")
    assert (off.status_code, off.json()["code"]) == (422, "accounts.email_delivery_unavailable")


def test_email_start_reports_a_failed_send(accounts_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A relay that rejects the send is a 502, not a silent success."""

    def _fail(*_args: Any, **_kwargs: Any) -> None:
        """Reject the send like an unreachable relay."""
        raise OSError("relay down")

    monkeypatch.setattr(accounts, "send_email", _fail)
    response = accounts_client.post("/auth/email/start", json={"email": "eli@example.com"}, headers=_AUTH_HEADER)
    assert (response.status_code, response.json()["code"]) == (502, "accounts.email_send_failed")


def test_email_routes_are_rate_limited_per_email(accounts_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both routes apply the per-email account limit under their own keys."""
    keys: list[str] = []
    monkeypatch.setattr(accounts, "enforce_account_rate", lambda email, action: keys.append(f"{action}:{email}"))

    accounts_client.post("/auth/email/start", json={"email": "Fay@example.com"}, headers=_AUTH_HEADER)
    _verify(accounts_client, "Fay@example.com", "123456")

    assert keys == ["sign-in-start:fay@example.com", "sign-in-verify:fay@example.com"]


def test_endpoints_require_internal_secret(accounts_client: TestClient) -> None:
    """Calls without the shared internal secret are forbidden."""
    no_secret = accounts_client.post("/auth/email/start", json={"email": "eve@example.com"})
    assert no_secret.status_code == 403
    wrong_secret = accounts_client.post(
        "/auth/email/verify",
        json={"email": "eve@example.com", "code": "123456"},
        headers={"X-Internal-Auth": "nope"},
    )
    assert wrong_secret.status_code == 403


@pytest.mark.parametrize(
    ("environment_name", "skipped"), [("staging", False), ("production", False), ("skynet-pr-662", True)]
)
@pytest.mark.parametrize("route", ["/auth/email/verify", "/auth/oauth/provision"])
def test_new_account_skips_intake_only_in_preview_environments(
    accounts_client: TestClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    environment_name: str,
    skipped: bool,
) -> None:
    """A new account starts with the setup intake done only in a PR preview environment."""
    monkeypatch.setattr(settings, "app_environment", environment_name)
    if route == "/auth/email/verify":
        created = _verify(accounts_client, "ivy@example.com", _start(accounts_client, mailbox, "ivy@example.com"))
    else:
        created = accounts_client.post(route, json={"email": "ivy@example.com", "name": "Ivy"}, headers=_AUTH_HEADER)
    assert created.status_code == 200
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        row = session.get(UserModel, "ivy@example.com")
        assert row is not None
        assert (row.intake_completed_at is not None) is skipped
        assert row.intake_profile is None


def test_oauth_provision_creates_passwordless_account(accounts_client: TestClient) -> None:
    """A provider identity gets a verified, password-less row and a one-shot first_login."""
    first = accounts_client.post(
        "/auth/oauth/provision",
        json={"email": "Gina@Example.com", "name": "Gina"},
        headers=_AUTH_HEADER,
    )
    assert first.status_code == 200
    assert first.json() == {
        "email": "gina@example.com",
        "name": "Gina",
        "role": "user",
        "first_login": True,
    }
    engine = cast(FastAPI, accounts_client.app).state.job_store.engine
    with Session(engine) as session:
        row = session.get(UserModel, "gina@example.com")
        assert row is not None
        assert row.password_hash == ""
        assert bool(row.email_verified)
        assert row.last_login_at is not None

    again = accounts_client.post(
        "/auth/oauth/provision",
        json={"email": "gina@example.com", "name": "Gina"},
        headers=_AUTH_HEADER,
    )
    assert again.status_code == 200
    assert again.json()["first_login"] is False


def test_oauth_provision_keeps_only_an_https_picture(accounts_client: TestClient) -> None:
    """Each provider sign-in refreshes an https picture; other values leave it as is."""
    engine = cast(FastAPI, accounts_client.app).state.job_store.engine

    def picture() -> str | None:
        """Return the saved picture of the test account."""
        with Session(engine) as session:
            row = session.get(UserModel, "pia@example.com")
            assert row is not None
            return row.image_url

    def sign_in(image: str) -> None:
        """Provision the test account with ``image`` as its provider picture."""
        response = accounts_client.post(
            "/auth/oauth/provision",
            json={"email": "pia@example.com", "name": "Pia", "image": image},
            headers=_AUTH_HEADER,
        )
        assert response.status_code == 200

    sign_in("")
    assert picture() is None
    sign_in("https://lh3.googleusercontent.com/a/pia")
    assert picture() == "https://lh3.googleusercontent.com/a/pia"
    sign_in("javascript:alert(1)")
    sign_in("")
    assert picture() == "https://lh3.googleusercontent.com/a/pia"
    sign_in("https://avatars.githubusercontent.com/u/1")
    assert picture() == "https://avatars.githubusercontent.com/u/1"
    # A picture URL longer than the column must not fail the sign-in.
    sign_in("https://lh3.googleusercontent.com/a/" + "x" * 2100)
    assert picture() == "https://avatars.githubusercontent.com/u/1"


def test_oauth_picture_fills_a_session_picture(accounts_client: TestClient) -> None:
    """A session picture reaches an account that has none, so the Mac app shows it.

    A web session from before ``users.image_url`` existed shows the provider
    picture, but provision never saved it, so hosted whoami had none.
    """
    engine = cast(FastAPI, accounts_client.app).state.job_store.engine
    accounts_client.post(
        "/auth/oauth/provision",
        json={"email": "quinn@example.com", "name": "Quinn"},
        headers=_AUTH_HEADER,
    )

    def picture() -> str | None:
        """Return the saved picture of the test account."""
        with Session(engine) as session:
            row = session.get(UserModel, "quinn@example.com")
            assert row is not None
            return row.image_url

    def sync(image: str) -> int:
        """Send ``image`` as the session picture and return the status code."""
        return accounts_client.post(
            "/auth/oauth/picture",
            json={"email": "Quinn@Example.com", "image": image},
            headers=_AUTH_HEADER,
        ).status_code

    assert picture() is None
    assert sync("https://lh3.googleusercontent.com/a/quinn") == 200
    assert picture() == "https://lh3.googleusercontent.com/a/quinn"
    for unsafe in ("http://example.test/a.png", "javascript:alert(1)", "https://x.test/" + "a" * 2048):
        assert sync(unsafe) == 200
    assert picture() == "https://lh3.googleusercontent.com/a/quinn"


def test_oauth_picture_needs_the_secret_and_an_account(accounts_client: TestClient) -> None:
    """The picture call needs the internal secret and never creates an account."""
    body = {"email": "nobody@example.com", "image": "https://lh3.googleusercontent.com/a/x"}
    assert accounts_client.post("/auth/oauth/picture", json=body).status_code == 403
    assert accounts_client.post("/auth/oauth/picture", json=body, headers=_AUTH_HEADER).status_code == 200
    engine = cast(FastAPI, accounts_client.app).state.job_store.engine
    with Session(engine) as session:
        assert session.get(UserModel, "nobody@example.com") is None


def test_oauth_provision_reuses_local_account(accounts_client: TestClient, mailbox: Mailbox) -> None:
    """A provider sign-in with an existing email reuses that row, name intact."""
    _add_account(accounts_client, "hal@example.com", name="Hal", email_verified=True)
    provisioned = accounts_client.post(
        "/auth/oauth/provision",
        json={"email": "HAL@example.com", "name": "Hal From Google"},
        headers=_AUTH_HEADER,
    )
    assert provisioned.status_code == 200
    assert provisioned.json()["name"] == "Hal"
    assert provisioned.json()["first_login"] is True

    # The first sign-in is consumed whichever path it came through.
    login = _verify(accounts_client, "hal@example.com", _start(accounts_client, mailbox, "hal@example.com"))
    assert login.status_code == 200
    assert login.json()["first_login"] is False


def test_oauth_provision_requires_secret_and_valid_email(accounts_client: TestClient) -> None:
    """Provisioning is gated by the internal secret and rejects a malformed email."""
    no_secret = accounts_client.post("/auth/oauth/provision", json={"email": "ivy@example.com"})
    assert no_secret.status_code == 403
    bad_email = accounts_client.post("/auth/oauth/provision", json={"email": "not-an-email"}, headers=_AUTH_HEADER)
    assert bad_email.status_code == 422


def test_oauth_provision_links_by_another_verified_email(accounts_client: TestClient) -> None:
    """A provider identity with no account under its main email joins one under another."""
    accounts_client.post("/auth/oauth/provision", json={"email": "jo@gmail.com", "name": "Jo"}, headers=_AUTH_HEADER)
    linked = accounts_client.post(
        "/auth/oauth/provision",
        json={"email": "jo@work.edu", "name": "Jo", "other_emails": ["x@nowhere.com", "JO@gmail.com"]},
        headers=_AUTH_HEADER,
    )
    assert linked.status_code == 200
    assert linked.json()["email"] == "jo@gmail.com"
    assert linked.json()["first_login"] is False
    with Session(cast(FastAPI, accounts_client.app).state.job_store.engine) as session:
        assert session.get(UserModel, "jo@work.edu") is None


def test_oauth_provision_drops_an_unconfirmed_password(accounts_client: TestClient) -> None:
    """A password set on an address nobody confirmed stops working once a provider proves it."""
    engine = cast(FastAPI, accounts_client.app).state.job_store.engine
    with Session(engine) as session:
        session.add(
            UserModel(
                email="kim@example.com",
                name="Kim",
                password_hash=hash_password("attackerpass1"),
                created_at=datetime.now(UTC),
                email_verified=False,
            )
        )
        session.commit()
    provisioned = accounts_client.post("/auth/oauth/provision", json={"email": "kim@example.com"}, headers=_AUTH_HEADER)
    assert provisioned.status_code == 200
    with Session(engine) as session:
        row = session.get(UserModel, "kim@example.com")
        assert row is not None
        assert row.password_hash == ""
        assert bool(row.email_verified)
