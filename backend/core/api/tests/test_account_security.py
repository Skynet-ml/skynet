"""Tests for two-factor auth and passkey endpoints.

Runs the accounts + account-security routers against a shared in-memory
SQLite engine. TOTP and recovery flows are exercised end-to-end with real
``pyotp`` codes; the WebAuthn signature checks are monkeypatched (attestation
requires a hardware authenticator) while the challenge lifecycle, storage,
and ownership checks around them run for real.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pyotp
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from webauthn.helpers import bytes_to_base64url

from ...brand import APP_NAME
from ...config import settings
from ...storage.models import (
    ApiTokenModel,
    EmailVerificationAttemptModel,
    EmailVerificationCodeModel,
    UserIdentityModel,
    UserModel,
    WebAuthnChallengeModel,
    WebAuthnCredentialModel,
)
from ..auth import AuthenticatedUser, generate_api_token, get_authenticated_user, hash_api_token, token_last4
from ..email_verification import issue_verification_code
from ..errors import DomainError
from ..remote_mcp_routes import session_token
from ..routers import account_security as security_module
from ..routers.account_security import create_account_security_router
from ..routers.accounts import create_accounts_router
from ..routers.api_tokens import create_api_tokens_router

_SECRET = "test-internal-secret"
_AUTH_HEADER = {"X-Internal-Auth": _SECRET}
_EMAIL = "user@example.com"
# These run before a session exists, behind the internal secret, so no bearer credential reaches them.
_INTERNAL_ROUTES = {("POST", "/auth/webauthn/options"), ("POST", "/auth/webauthn/verify")}


class _Store:
    """Minimal store exposing only the SQLAlchemy engine the routes need."""

    def __init__(self, engine: Any) -> None:
        """Hold the engine the routers open sessions on.

        Args:
            engine: A SQLAlchemy engine with the auth tables created.
        """
        self.engine = engine


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a client serving both auth routers over in-memory SQLite.

    The bearer dependency is overridden to the registered test user, so the
    settings-facing routes act on a fixed identity without minting JWTs.

    Args:
        monkeypatch: Pytest fixture used to set the shared internal secret.

    Returns:
        A ``TestClient`` with one provisioned account.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (
        ApiTokenModel,
        UserModel,
        WebAuthnCredentialModel,
        WebAuthnChallengeModel,
        EmailVerificationCodeModel,
        EmailVerificationAttemptModel,
        UserIdentityModel,
    ):
        model.__table__.create(engine)
    store = _Store(engine)
    app = FastAPI()
    app.state.job_store = store

    # The real app's problem-details handler attaches ``code`` + ``params``;
    # mirror just those fields so the assertions see the same envelope.
    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    app.include_router(create_accounts_router(job_store=store))
    app.include_router(create_account_security_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_EMAIL, role="user", groups=()
    )
    test_client = TestClient(app)
    resp = test_client.post(
        "/auth/oauth/provision",
        json={"email": _EMAIL},
        headers=_AUTH_HEADER,
    )
    assert resp.status_code == 200
    return test_client


def _login(client: TestClient, **codes: str):
    """Sign in to the test account with a fresh emailed code and optional 2FA codes.

    Args:
        client: The fixture client.
        **codes: Optional ``totp_code`` / ``recovery_code``.

    Returns:
        The raw response.
    """
    with Session(cast(FastAPI, client.app).state.job_store.engine) as session:
        code = issue_verification_code(session, _EMAIL)
        session.commit()
    return client.post(
        "/auth/email/verify",
        json={"email": _EMAIL, "code": code, **codes},
        headers=_AUTH_HEADER,
    )


def _enable_totp(client: TestClient) -> tuple[str, list[str]]:
    """Run the full TOTP enrollment and return the secret + recovery codes.

    Args:
        client: The fixture client.

    Returns:
        The base32 secret and the one-time recovery codes.
    """
    setup = client.post("/auth/security/totp/setup").json()
    code = pyotp.TOTP(setup["secret"]).now()
    enable = client.post("/auth/security/totp/enable", json={"code": code})
    assert enable.status_code == 200
    return setup["secret"], enable.json()["recovery_codes"]


def test_security_status_defaults(client: TestClient) -> None:
    """A fresh account has no 2FA and no passkeys."""
    status = client.get("/auth/security").json()
    assert status == {
        "totp_enabled": False,
        "passkeys": [],
        "identities": [],
    }


def test_totp_setup_needs_an_account_row(client: TestClient) -> None:
    """An identity with no ``users`` row cannot enroll in 2FA."""
    client.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="ghost@example.com", role="user", groups=()
    )
    setup = client.post("/auth/security/totp/setup")
    assert setup.status_code == 422
    assert setup.json()["code"] == "accounts.two_factor_unavailable"


def test_totp_enable_requires_setup_and_valid_code(client: TestClient) -> None:
    """Enable without setup 422s; a wrong first code 401s and stays pending."""
    resp = client.post("/auth/security/totp/enable", json={"code": "000000"})
    assert resp.status_code == 422
    assert resp.json()["code"] == "accounts.totp_setup_required"
    client.post("/auth/security/totp/setup")
    resp = client.post("/auth/security/totp/enable", json={"code": "000000"})
    assert resp.status_code == 401
    assert client.get("/auth/security").json()["totp_enabled"] is False


def test_totp_gates_login_and_recovery_codes_burn(client: TestClient) -> None:
    """TOTP-enabled login demands a code; recovery codes work exactly once."""
    secret, recovery = _enable_totp(client)
    assert len(recovery) == 8

    bare = _login(client)
    assert bare.status_code == 401
    body = bare.json()
    assert body["code"] == "accounts.two_factor_required"
    assert body["params"]["methods"] == "totp"

    assert _login(client, totp_code="000000").status_code == 401
    assert _login(client, totp_code=pyotp.TOTP(secret).now()).status_code == 200

    assert _login(client, recovery_code=recovery[0]).status_code == 200
    replay = _login(client, recovery_code=recovery[0])
    assert replay.status_code == 401
    assert replay.json()["code"] == "accounts.invalid_second_factor"


def test_totp_disable_restores_plain_login(client: TestClient) -> None:
    """Disabling with a live code clears the factor and the login gate."""
    secret, _ = _enable_totp(client)
    resp = client.post("/auth/security/totp/disable", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 200
    assert client.get("/auth/security").json()["totp_enabled"] is False
    assert _login(client).status_code == 200


def _fake_credential(challenge_b64: str, raw_id: bytes = b"cred-1") -> dict[str, Any]:
    """Build the minimal browser-credential JSON the endpoints inspect.

    Args:
        challenge_b64: The base64url challenge echoed in clientDataJSON.
        raw_id: Raw credential id bytes.

    Returns:
        A credential dict whose signature checks are monkeypatched in tests.
    """
    client_data = json.dumps({"type": "webauthn.create", "challenge": challenge_b64}).encode()
    return {
        "id": bytes_to_base64url(raw_id),
        "rawId": bytes_to_base64url(raw_id),
        "response": {"clientDataJSON": bytes_to_base64url(client_data), "transports": ["internal"]},
        "type": "public-key",
    }


def test_passkey_register_list_delete(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Registration verifies against the stored challenge, then lists/deletes."""
    options = client.post("/auth/security/passkeys/options").json()
    assert options["rp"]["name"] == APP_NAME
    challenge = options["challenge"]

    monkeypatch.setattr(
        security_module,
        "verify_registration_response",
        lambda **kwargs: SimpleNamespace(credential_id=b"cred-1", credential_public_key=b"pubkey", sign_count=0),
    )
    created = client.post(
        "/auth/security/passkeys",
        json={"credential": _fake_credential(challenge), "nickname": "MacBook Touch ID"},
    )
    assert created.status_code == 201
    assert created.json()["nickname"] == "MacBook Touch ID"
    credential_id = created.json()["credential_id"]

    renamed = client.patch(
        f"/auth/security/passkeys/{credential_id}",
        json={"nickname": "Work laptop"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["nickname"] == "Work laptop"

    replay = client.post(
        "/auth/security/passkeys",
        json={"credential": _fake_credential(challenge)},
    )
    assert replay.status_code == 401
    assert replay.json()["code"] == "webauthn.challenge_expired"

    status = client.get("/auth/security").json()
    assert [p["credential_id"] for p in status["passkeys"]] == [credential_id]
    assert status["passkeys"][0]["nickname"] == "Work laptop"

    assert client.delete(f"/auth/security/passkeys/{credential_id}").status_code == 200
    assert client.get("/auth/security").json()["passkeys"] == []
    assert client.delete(f"/auth/security/passkeys/{credential_id}").status_code == 404


def test_passkey_signin_resolves_identity(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A verified assertion signs the credential's owner in and bumps counters."""
    reg_challenge = client.post("/auth/security/passkeys/options").json()["challenge"]
    monkeypatch.setattr(
        security_module,
        "verify_registration_response",
        lambda **kwargs: SimpleNamespace(credential_id=b"cred-1", credential_public_key=b"pubkey", sign_count=0),
    )
    assert (
        client.post("/auth/security/passkeys", json={"credential": _fake_credential(reg_challenge)}).status_code == 201
    )

    options = client.post("/auth/webauthn/options", headers=_AUTH_HEADER).json()
    monkeypatch.setattr(
        security_module,
        "verify_authentication_response",
        lambda **kwargs: SimpleNamespace(new_sign_count=7),
    )
    resp = client.post(
        "/auth/webauthn/verify",
        json={"credential": _fake_credential(options["challenge"])},
        headers=_AUTH_HEADER,
    )
    assert resp.status_code == 200
    assert resp.json()["email"] == _EMAIL
    # The fixture's provision call was the account's first sign-in.
    assert resp.json()["first_login"] is False

    store: _Store = cast(FastAPI, client.app).state.job_store
    with Session(store.engine) as session:
        row = session.query(WebAuthnCredentialModel).one()
        assert int(row.sign_count) == 7
        assert row.last_used_at is not None


def test_passkey_signin_rejects_unknown_credential(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """An assertion for an unregistered credential fails closed."""
    options = client.post("/auth/webauthn/options", headers=_AUTH_HEADER).json()
    resp = client.post(
        "/auth/webauthn/verify",
        json={"credential": _fake_credential(options["challenge"], raw_id=b"nobody")},
        headers=_AUTH_HEADER,
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "webauthn.invalid_credential"


def test_internal_routes_reject_bad_secret(client: TestClient) -> None:
    """The pre-session routes stay closed without the shared secret."""
    assert client.post("/auth/webauthn/options").status_code == 403
    assert client.post("/auth/email/verify", json={"email": _EMAIL, "code": "000000"}).status_code == 403


def _act_as(client: TestClient, email: str) -> None:
    """Make the settings-facing routes act on another identity.

    Args:
        client: The fixture client.
        email: The identity the bearer dependency resolves to.
    """
    client.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=email, role="user", groups=()
    )


def _link(client: TestClient, username: str, account_id: str = "gh-1", email: str = "gh@work.edu"):
    """POST the internal link call for a GitHub account.

    Args:
        client: The fixture client.
        username: The signed-in account the GitHub account joins.
        account_id: GitHub's stable account id.
        email: The GitHub account's email.

    Returns:
        The raw response.
    """
    return client.post(
        "/auth/oauth/link",
        json={
            "username": username,
            "provider": "github",
            "provider_account_id": account_id,
            "provider_email": email,
        },
        headers=_AUTH_HEADER,
    )


def test_linked_provider_account_signs_in_to_its_account(client: TestClient) -> None:
    """A linked GitHub account reaches its account even when no email matches."""
    linked = _link(client, _EMAIL)
    assert linked.status_code == 200
    assert linked.json()["email"] == _EMAIL
    signed_in = client.post(
        "/auth/oauth/provision",
        json={"email": "gh@work.edu", "provider": "github", "provider_account_id": "gh-1"},
        headers=_AUTH_HEADER,
    )
    assert signed_in.status_code == 200
    assert signed_in.json()["email"] == _EMAIL
    with Session(cast(FastAPI, client.app).state.job_store.engine) as session:
        assert session.get(UserModel, "gh@work.edu") is None
    identities = client.get("/auth/security").json()["identities"]
    assert [(i["provider"], i["email"]) for i in identities] == [("github", "gh@work.edu")]


def test_link_refuses_a_provider_account_another_account_uses(client: TestClient) -> None:
    """One GitHub account can't sign in to two Skynet accounts."""
    client.post(
        "/auth/oauth/provision",
        json={"email": "other@example.com", "provider": "github", "provider_account_id": "gh-1"},
        headers=_AUTH_HEADER,
    )
    refused = _link(client, _EMAIL)
    assert refused.status_code == 409
    assert refused.json()["code"] == "accounts.identity_in_use"


def test_link_replaces_the_previous_account_for_that_provider(client: TestClient) -> None:
    """Linking a second GitHub account swaps out the first."""
    _link(client, _EMAIL, "gh-1", "one@work.edu")
    _link(client, _EMAIL, "gh-2", "two@work.edu")
    identities = client.get("/auth/security").json()["identities"]
    assert [i["email"] for i in identities] == ["two@work.edu"]


def test_provision_remembers_the_provider_account(client: TestClient) -> None:
    """A provider account that signed in once keeps its account after its email changes."""
    client.post(
        "/auth/oauth/provision",
        json={"email": "sam@gmail.com", "provider": "google", "provider_account_id": "g-9"},
        headers=_AUTH_HEADER,
    )
    renamed = client.post(
        "/auth/oauth/provision",
        json={"email": "sam@newmail.com", "provider": "google", "provider_account_id": "g-9"},
        headers=_AUTH_HEADER,
    )
    assert renamed.json()["email"] == "sam@gmail.com"


def test_unlink_always_leaves_email_sign_in(client: TestClient) -> None:
    """An account can unlink its last provider, because an emailed code still signs it in."""
    client.post(
        "/auth/oauth/provision",
        json={"email": "solo@gmail.com", "provider": "google", "provider_account_id": "g-1"},
        headers=_AUTH_HEADER,
    )
    _act_as(client, "solo@gmail.com")
    assert client.delete("/auth/security/identities/google").status_code == 200

    _act_as(client, _EMAIL)
    _link(client, _EMAIL)
    assert client.delete("/auth/security/identities/github").status_code == 200
    assert client.get("/auth/security").json()["identities"] == []
    missing = client.delete("/auth/security/identities/github")
    assert missing.status_code == 404
    assert missing.json()["code"] == "accounts.identity_not_found"


def test_link_requires_an_existing_account(client: TestClient) -> None:
    """Linking to an account that doesn't exist is a 404."""
    missing = _link(client, "ghost@example.com")
    assert missing.status_code == 404
    assert missing.json()["code"] == "accounts.not_found"


def _use_real_auth(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    """Drop the auth bypass and issue one API token and one web session for the test account.

    Args:
        client: The fixture client.

    Returns:
        The API token's headers and the web session's headers.
    """
    app = cast(FastAPI, client.app)
    app.dependency_overrides.clear()
    engine = app.state.job_store.engine
    token = generate_api_token()
    with Session(engine) as session:
        session.add(ApiTokenModel(username=_EMAIL, token_hash=hash_api_token(token), last4=token_last4(token)))
        session.commit()
    return {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {session_token(_EMAIL, _SECRET)}"}


def test_api_token_is_refused_on_every_signed_in_write_route(client: TestClient) -> None:
    """Every write route of both routers refuses an API token, so a new unguarded route fails here."""
    api_token, _ = _use_real_auth(client)
    store = cast(FastAPI, client.app).state.job_store
    tokens_router = create_api_tokens_router(job_store=store)
    cast(FastAPI, client.app).include_router(tokens_router)
    writes = {
        (method, route.path)
        for router in (create_account_security_router(job_store=store), tokens_router)
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods - {"GET", "HEAD", "OPTIONS"}
    }
    assert writes > _INTERNAL_ROUTES

    accepted = {}
    for method, path in sorted(writes - _INTERNAL_ROUTES):
        response = client.request(method, path, headers=api_token)
        if response.status_code != 403 or response.json()["code"] != "accounts.session_required":
            accepted[(method, path)] = response.status_code
    assert accepted == {}


def test_api_token_reads_security_and_web_session_still_writes(client: TestClient) -> None:
    """An API token changes nothing but still reads the status; a web session still enrolls."""
    api_token, web_session = _use_real_auth(client)

    assert client.post("/auth/security/totp/setup", headers=api_token).status_code == 403
    with Session(cast(FastAPI, client.app).state.job_store.engine) as session:
        account = session.get(UserModel, _EMAIL)
        assert account is not None
        assert account.totp_pending_secret is None
    assert client.get("/auth/security", headers=api_token).status_code == 200

    assert client.post("/auth/security/totp/setup", headers=web_session).status_code == 200
    assert client.post("/auth/security/passkeys/options", headers=web_session).status_code == 200
