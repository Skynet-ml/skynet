"""Tests for the local ``/local/hosted-link/*`` routes against a fake hosted API."""

from __future__ import annotations

import hashlib
import subprocess
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...connectors import oauth
from ...connectors.vault import ConnectorVault
from ...local import hosted_link
from ...local.tests.fake_hosted import API_ORIGIN, APP_ORIGIN, FakeHosted
from ...storage.models import RemoteControlLimitsModel, UserConnectorModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import local_hosted_link
from ..routers.local_hosted_link import create_local_hosted_link_router

_USER = "local@skynet.local"


@pytest.fixture
def hosted(monkeypatch: pytest.MonkeyPatch) -> FakeHosted:
    """Turn on local mode and point the link client at a fake hosted API.

    Args:
        monkeypatch: Pytest fixture used to change settings and the transport.

    Returns:
        The fake server.
    """
    fake = FakeHosted()
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "api_host", "127.0.0.1")
    monkeypatch.setattr(settings, "port", 8110)
    monkeypatch.setattr(settings, "hosted_app_url", APP_ORIGIN)
    monkeypatch.setattr(settings, "hosted_api_url", API_ORIGIN)
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(hosted_link, "_TRANSPORT", fake.transport())
    monkeypatch.setattr(hosted_link, "_OTHER_ACCOUNT", set())
    hosted_link.clear_used_states()
    return fake


@pytest.fixture
def engine() -> Engine:
    """Return an in-memory database with the connector table.

    Returns:
        The engine.
    """
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UserConnectorModel.__table__.create(eng)
    for table in ("remote_control_limits", "remote_control_folders", "remote_control_chats", "remote_control_phones"):
        UserConnectorModel.metadata.tables[table].create(eng)
    return eng


@pytest.fixture
def client(engine: Engine) -> TestClient:
    """Return a client for an app with only the hosted-link router.

    Args:
        engine: Local database.

    Returns:
        The test client, signed in as the local user.
    """
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: object, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``.

        Args:
            _request: The request (unused).
            exc: The raised error.

        Returns:
            The JSON error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    app.include_router(create_local_hosted_link_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(_USER, "user", ())
    return TestClient(app, raise_server_exceptions=False)


def _link(client: TestClient, hosted: FakeHosted) -> None:
    """Run start, the hosted sign-in and finish through the routes.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    url = client.post("/local/hosted-link/start", json={"device_name": "Test Mac"}).json()["authorize_url"]
    _redirect, code, state = hosted.authorize(url)
    response = client.post("/local/hosted-link/finish", json={"code": code, "state": state})
    assert response.status_code == 200


def test_routes_are_hidden_outside_local_mode(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments answer 404 on every hosted-link route.

    Args:
        client: The test client.
        monkeypatch: Pytest fixture used to turn local mode off.
    """
    monkeypatch.setattr(settings, "local_mode", False)

    assert client.post("/local/hosted-link/start", json={}).status_code == 404
    assert client.post("/local/hosted-link/finish", json={"code": "c", "state": "s"}).status_code == 404
    assert client.get("/local/hosted-link/status").status_code == 404
    assert client.post("/local/hosted-link/unlink").status_code == 404
    assert client.post("/local/hosted-link/connectors/github").status_code == 404


def test_link_status_whoami_balance_unlink(client: TestClient, hosted: FakeHosted) -> None:
    """The full flow through the routes, with no token in any response.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    assert client.get("/local/hosted-link/status").json() == {"linked": False}

    _link(client, hosted)

    status = client.get("/local/hosted-link/status")
    assert status.json()["linked"] is True
    assert status.json()["account_email"] == "dana@example.test"
    who = client.get("/local/hosted-link/whoami")
    assert who.json()["email"] == "dana@example.test"
    assert who.json()["image"] == "https://lh3.googleusercontent.com/a/dana"
    balance = client.get("/local/hosted-link/balance")
    assert balance.json() == {"available_cents": 1234, "currency": "usd", "low_balance": False}
    for body in (status.text, who.text, balance.text):
        assert "skyl_" not in body
    unlink = client.post("/local/hosted-link/unlink")
    assert unlink.json() == {"hosted_revoked": True}
    assert client.get("/local/hosted-link/status").json() == {"linked": False}


def test_revoked_link_answers_401(client: TestClient, hosted: FakeHosted) -> None:
    """After a website Remove, the Mac gets 401 ``hosted_link.revoked`` and is unlinked.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    _link(client, hosted)
    hosted.revoked = True

    response = client.get("/local/hosted-link/balance")

    assert response.status_code == 401
    assert response.json()["code"] == "hosted_link.revoked"
    assert client.get("/local/hosted-link/status").json() == {"linked": False}


def test_connector_state_is_refused_at_finish(client: TestClient, hosted: FakeHosted) -> None:
    """A connector OAuth state sent to the finish route gives 400, not a 500.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    app = oauth.OAuthApp(
        provider="google_drive",
        authorize_url="https://accounts.example.test/authorize",
        token_url="https://accounts.example.test/token",
        scopes="drive.readonly",
        client_id="client-id",
        client_secret=None,
        extra_authorize_params={},
    )
    url = oauth.build_authorize_url(app, _USER, "http://127.0.0.1:8110/connectors/callback")
    state = parse_qs(urlsplit(url).query)["state"][0]

    response = client.post("/local/hosted-link/finish", json={"code": "c", "state": state})

    assert response.status_code == 400
    assert response.json()["code"] == "hosted_link.state_invalid"
    assert hosted.calls == []


def test_link_finishes_through_the_finish_route(client: TestClient, hosted: FakeHosted) -> None:
    """The link returns to the skynet:// callback, and the app posts the code and state it receives.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    url = client.post("/local/hosted-link/start", json={"device_name": "Test Mac"}).json()["authorize_url"]
    redirect, code, state = hosted.authorize(url)
    assert redirect == hosted_link.APP_CALLBACK_URI == "skynet://link/callback"

    response = client.post("/local/hosted-link/finish", json={"code": code, "state": state})

    assert response.status_code == 200
    assert response.json() == {"linked": True, "account_email": "dana@example.test"}
    assert "skyl_" not in response.text
    assert client.get("/local/hosted-link/status").json()["linked"] is True
    replay = client.post("/local/hosted-link/finish", json={"code": code, "state": state})
    assert replay.status_code == 400
    assert replay.json()["code"] == "hosted_link.state_invalid"


def test_finish_refuses_a_forged_state(client: TestClient, hosted: FakeHosted) -> None:
    """A skynet:// URL with a state this Mac did not make never reaches hosted.

    Args:
        client: The test client.
        hosted: The fake hosted server.
    """
    response = client.post("/local/hosted-link/finish", json={"code": "c", "state": "forged"})

    assert response.status_code == 400
    assert response.json()["code"] == "hosted_link.state_invalid"
    assert hosted.calls == []
    assert client.get("/local/hosted-link/status").json() == {"linked": False}


def _consent_device_name(client: TestClient) -> str:
    """Start a link without a Mac name and return the name the consent URL carries.

    Args:
        client: The test client.

    Returns:
        The ``device_name`` query value.
    """
    url = client.post("/local/hosted-link/start", json={}).json()["authorize_url"]
    return parse_qs(urlsplit(url).query)["device_name"][0]


def test_start_names_the_mac_by_its_computer_name(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The consent screen shows the Computer Name, not the network host name.

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``scutil`` and the host name.
    """
    monkeypatch.setattr(local_hosted_link.platform, "node", lambda: "Gilads-MacBook-Pro.local")
    monkeypatch.setattr(
        local_hosted_link.subprocess,
        "run",
        lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, stdout="Gilad’s MacBook Pro\n"),
    )

    assert _consent_device_name(client) == "Gilad’s MacBook Pro"


def test_start_reads_a_non_ascii_computer_name_under_an_ascii_locale(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A curly apostrophe in the name still decodes when the login shell sets an ASCII locale.

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``scutil``.
    """

    def scutil(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Decode ``scutil``'s UTF-8 bytes the way ``subprocess.run`` does under ``LANG=en_US.US-ASCII``.

        Args:
            args: The command.
            **kwargs: ``subprocess.run`` options; ``encoding`` and ``errors`` decide the decoding.

        Returns:
            The finished process with the decoded output.
        """
        raw = "Gilad’s MacBook Pro\n".encode()
        stdout = raw.decode(str(kwargs.get("encoding") or "ascii"), str(kwargs.get("errors") or "strict"))
        return subprocess.CompletedProcess(args, 0, stdout=stdout)

    monkeypatch.setattr(local_hosted_link.subprocess, "run", scutil)
    assert _consent_device_name(client) == "Gilad’s MacBook Pro"


def test_start_falls_back_to_the_host_name_then_computer(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without ``scutil``, the host name without ``.local`` is used, then ``Computer``.

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``scutil`` and the host name.
    """

    def missing_scutil(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """Fail like a system without ``scutil``.

        Args:
            args: The command.
            **_kwargs: Ignored ``subprocess.run`` options.

        Raises:
            FileNotFoundError: Always.
        """
        raise FileNotFoundError(args[0])

    monkeypatch.setattr(local_hosted_link.subprocess, "run", missing_scutil)
    monkeypatch.setattr(local_hosted_link.platform, "node", lambda: "build-host.local")
    assert _consent_device_name(client) == "build-host"

    monkeypatch.setattr(local_hosted_link.platform, "node", lambda: "")
    assert _consent_device_name(client) == "Computer"


_PLATFORM_UUID = "0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9"
_IOREG_OUT = f'''+-o J316sAP  <class IOPlatformExpertDevice>
    {{
      "IOPlatformSerialNumber" = "SERIAL"
      "IOPlatformUUID" = "{_PLATFORM_UUID}"
    }}
'''


def _fake_ioreg(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
    """Answer ``ioreg`` with a fixed platform UUID and ``scutil`` with a name.

    Args:
        args: The command.
        **_kwargs: Ignored ``subprocess.run`` options.

    Returns:
        The finished process.
    """
    stdout = _IOREG_OUT if args[0].endswith("ioreg") else "Test Mac\n"
    return subprocess.CompletedProcess(args, 0, stdout=stdout)


def test_start_sends_the_hashed_hardware_id(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The consent URL carries the salted SHA-256 of the platform UUID, never the UUID (SKY-1302).

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``ioreg``.
    """
    monkeypatch.setattr(local_hosted_link.subprocess, "run", _fake_ioreg)
    url = client.post("/local/hosted-link/start", json={}).json()["authorize_url"]

    expected = hashlib.sha256(f"skynet-desktop:{_PLATFORM_UUID}".encode()).hexdigest()
    assert parse_qs(urlsplit(url).query)["device_hash"] == [expected]
    assert _PLATFORM_UUID not in url
    assert _PLATFORM_UUID.lower() not in url


def test_start_sends_no_hash_without_ioreg(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off macOS, or when ``ioreg`` fails or prints no UUID, the URL has no hash.

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``ioreg``.
    """

    def missing(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """Fail like a system without the tool.

        Args:
            args: The command.
            **_kwargs: Ignored ``subprocess.run`` options.

        Raises:
            FileNotFoundError: Always.
        """
        raise FileNotFoundError(args[0])

    for run in (missing, lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, stdout="no uuid here\n")):
        monkeypatch.setattr(local_hosted_link.subprocess, "run", run)
        url = client.post("/local/hosted-link/start", json={}).json()["authorize_url"]
        assert "device_hash" not in parse_qs(urlsplit(url).query)


def test_email_verify_sends_the_hashed_hardware_id(
    client: TestClient, hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The email-code sign-in sends the same hash to hosted (SKY-1302).

    Args:
        client: The test client.
        hosted: The fake hosted server.
        monkeypatch: Pytest fixture used to fake ``ioreg``.
    """
    monkeypatch.setattr(local_hosted_link.subprocess, "run", _fake_ioreg)
    response = client.post("/local/hosted-link/email/verify", json={"email": "dana@example.test", "code": "424242"})

    assert response.status_code == 200, response.text
    body = hosted.email_verify_bodies[-1]
    assert body["device_hash"] == hashlib.sha256(f"skynet-desktop:{_PLATFORM_UUID}".encode()).hexdigest()
    assert body["device_name"] == "Test Mac"


def test_deleted_relay_route_answers_404(client: TestClient, engine: Engine, hosted: FakeHosted) -> None:
    """The Mac has no route that copies a hosted provider token any more (SKY-1239).

    Args:
        client: The test client.
        engine: Local database.
        hosted: The fake hosted server.
    """
    _link(client, hosted)
    calls = len(hosted.calls)

    response = client.post("/local/hosted-link/connectors/github")

    assert response.status_code == 404
    assert len(hosted.calls) == calls
    assert ConnectorVault(engine).resolve(_USER, "github") is None


@pytest.mark.parametrize("local_mode", [True, False])
def test_router_start_drops_old_mac_tokens_only_on_the_mac(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, local_mode: bool
) -> None:
    """Building the router at start deletes the old Mac tokens in local mode only (SKY-1239, SKY-1265).

    Args:
        engine: Local database.
        monkeypatch: Pytest fixture used to set local mode and record the cleanup.
        local_mode: Whether the backend runs on the Mac.
    """
    cleaned: list[Engine] = []
    monkeypatch.setattr(settings, "local_mode", local_mode)
    monkeypatch.setattr(hosted_link, "drop_old_mac_tokens", cleaned.append)

    create_local_hosted_link_router(job_store=SimpleNamespace(engine=engine))

    assert cleaned == ([engine] if local_mode else [])


def test_start_asks_for_phone_control_only_when_it_is_on(
    client: TestClient, engine: Engine, hosted: FakeHosted
) -> None:
    """The scope ``remote`` comes only with the turn-on, or with a new sign-in while phone control is on (SKY-1706).

    Args:
        client: The client of the local app.
        engine: The database.
        hosted: The fake server.
    """
    assert hosted.reachable

    def scopes(body: dict[str, Any]) -> list[str]:
        """Start a link.

        Args:
            body: The request.

        Returns:
            The scopes that the browser page asks for.
        """
        url = client.post("/local/hosted-link/start", json=body).json()["authorize_url"]
        return parse_qs(urlsplit(url).query)["scope"][0].split()

    assert "remote" not in scopes({})
    assert "remote" in scopes({"remote": True})
    # An approval while a link is there takes only the same account.
    finish = "/local/hosted-link/finish"
    for body, email, status in (({}, "a@example.test", 200), ({"remote": True}, "b@example.test", 400)):
        hosted.email = email
        url = client.post("/local/hosted-link/start", json=body).json()["authorize_url"]
        _redirect, code, state = hosted.authorize(url)
        assert client.post(finish, json={"code": code, "state": state}).status_code == status
        assert client.get("/local/hosted-link/status").json()["account_email"] == "a@example.test"
    with Session(engine) as session, session.begin():
        session.add(RemoteControlLimitsModel(username=_USER, enabled=True))
    assert "remote" in scopes({})
