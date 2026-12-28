"""Tests for phone links: the closed route list, sign-in, refresh recovery and deletion (SKY-1709).

The first tests run the real app over in-memory SQLite and send a phone token
to each registered route. A new route fails nothing here: it is refused until
someone adds its line to ``PHONE_ROUTES``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, Request
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.byok_vault import ProviderKeyVault, SyncedKey
from ...billing.credential_safety import REDACTED_CREDENTIAL
from ...config import settings
from ...connectors import github
from ...connectors import oauth as provider_oauth
from ...connectors.vault import ConnectorVault, vault_cipher
from ...registry.core import ServiceRegistry
from ...service_gateway.agents.chat_stop import allow_detached_turns
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    AiConsentModel,
    Base,
    ChatEnvironmentModel,
    DesktopLinkCodeModel,
    DesktopLinkModel,
    DesktopTokenModel,
    EmailVerificationCodeModel,
    JobModel,
    OptimizationShareGrantModel,
    UserModel,
)
from ..account_data_service import AccountRunsActiveError, export_account
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user, is_admin, refuse_phone_off_list
from ..desktop_auth import link_client_kind
from ..errors import DomainError
from ..mcp_mount import AGENT_TAG, _fastmcp_openapi_components, mount_mcp_on_app
from ..passwords import hash_password
from ..phone_auth import (
    AI_CONSENT_ROUTES,
    AI_CONSENT_TEXT_VERSION,
    PHONE_FIXED_PARAMS,
    PHONE_ROUTES,
    PHONE_SCOPES,
    is_phone,
)
from ..remote_mcp_routes import session_token
from ..routers import account_data, billing, desktop_link
from ..routers.account_data import create_account_data_router
from ..routers.desktop_link import create_desktop_link_router
from ..routers.generalist_agent import create_generalist_agent_router
from ..routers.local_runtime import require_local_mode
from ..routers.optimizations import create_optimizations_router
from ..routers.optimizations import repository as repository_module
from ..routers.turn_events import create_turn_events_router
from .export_rig import download_export
from .test_cloud_chat_own_key import _KEY, _PICK, _PLATFORM_KEY, _completion, _event, world  # noqa: F401
from .test_desktop_link import _bearer, _code, _domain_error_json, _Store
from .test_optimization_repository import COMMIT, _FakeGithub
from .test_run_setup_chat import _MemStore

ALICE = "alice@example.test"
PHONE_REDIRECT = "skynet-ios://link/callback"
STAGING_REDIRECT = "skynet-ios-staging://link/callback"
MAC_REDIRECT = "skynet://link/callback"
PHONE_SCOPE_TEXT = " ".join(PHONE_SCOPES)
MAC_SCOPE_TEXT = "identity balance:read sync models connectors web"
_PROVIDER_SECRET = "sk-test-phone-never-0001"
REFUSED = (403, "auth.phone_route_not_allowed")
FORMS = ("link", "session")
BOB = "bob@example.test"
_HOST_TOKEN = "gho_test_phone_never_0002"
_RUN_READS = ("repository/tree", "repository/file?path=src/main.py", "chat")

# No issue may open these to a phone (SKY-1709).
_ALWAYS_REFUSED = re.compile(
    r"^/(desktop/v1/byok-keys|desktop/v1/connectors|desktop/link/authorize|admin|auth/security"
    r"|settings/api-token|settings/desktop-links|billing/(checkout|embedded-checkout|portal|payment-methods|webhook)"
    r"|billing/byok/(openrouter|keys/reorder|keys/\{key_id\}/routing)|account/byok-routing|secrets|oauth|v1/mcp)(/|$)"
)

# Each open route that writes and starts no model work, so a phone needs no consent to outside AI for it (SKY-1740).
# Read the route's code before you add a line: a route that calls a model, or that gives a turn or a run something to
# go on with, belongs in ``AI_CONSENT_ROUTES``.
_NO_MODEL_WORK = frozenset(
    {
        ("POST", "/desktop/link/email/start"),
        ("POST", "/desktop/link/email/verify"),
        ("POST", "/desktop/link/token"),
        ("POST", "/desktop/link/revoke"),
        # A decline must work without the consent, and the route is the same. The handler asks for it on an approval.
        ("POST", "/optimizations/generalist-agent/confirm"),
        ("POST", "/optimizations/generalist-agent/stop"),
        ("POST", "/optimizations/generalist-agent/subagent-stop"),
        # Takes back messages that the turn did not read.
        ("POST", "/optimizations/agent-steer/withdraw"),
        ("POST", "/optimizations/{optimization_id}/cancel"),
        ("POST", "/optimizations/{optimization_id}/pause"),
        # Title, pin, workspace and tabs. No model writes the title here.
        ("PATCH", "/agent/conversations/{conversation_id}"),
        ("DELETE", "/agent/conversations/{conversation_id}"),
        ("POST", "/agent/conversations/{conversation_id}/seen"),
        ("DELETE", "/agent/conversations/{conversation_id}/seen"),
        # Only stores the file. A model gets it with the next message, which needs the consent.
        ("POST", "/agent/media"),
        ("DELETE", "/agent/media/{media_id}"),
        ("POST", "/notifications/read-all"),
        ("POST", "/notifications/{notification_id}/read"),
        ("DELETE", "/notifications/{notification_id}"),
        ("DELETE", "/notifications"),
        # Registers the phone for push. A push carries no text of a chat to a model.
        ("PUT", "/notifications/push/devices"),
        ("DELETE", "/notifications/push/devices"),
        # Stores or removes a key. The check of a key reads the provider's key or model list and sends no prompt.
        ("POST", "/billing/byok/keys"),
        ("POST", "/billing/byok/keys/{key_id}/verify"),
        ("DELETE", "/billing/byok/keys/{key_id}"),
        # Stop and deny must work without the consent, and the route is the same. The relay asks for it by command type.
        ("POST", "/remote-control/computers/{computer_id}/commands"),
        # Ends a pairing.
        ("DELETE", "/remote-control/phones/{pairing_id}"),
        ("DELETE", "/remote-control/computers/{removal_id}"),
        ("PATCH", "/account/notification-preferences"),
        # Build a copy of the account and give a link to it.
        ("POST", "/account/export/link"),
        ("POST", "/account/export/start"),
        ("POST", "/account/delete"),
        # Store the setup and its edit lease. The update tool only checks fields and gives them back.
        ("PUT", "/wizard/setup-draft"),
        ("POST", "/wizard/setup-draft/lock"),
        ("POST", "/wizard/update"),
        # The sign-in to GitHub.
        ("POST", "/connectors/{provider}/oauth/start"),
        ("POST", "/connectors/{provider}/oauth/finish"),
        ("DELETE", "/connectors/{provider}"),
        ("PUT", "/ai-consent"),
        ("DELETE", "/ai-consent"),
        ("POST", "/content-reports"),
    }
)
_UserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def _engine() -> Engine:
    """Return an in-memory database with every table and Alice's account."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserModel(email=ALICE, name="Alice Example", password_hash="x"))
        session.commit()
    return engine


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Capture each mail of the link router as ``(to, subject, body)``."""
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(desktop_link, "email_configured", lambda: True)
    monkeypatch.setattr(
        desktop_link, "send_email", lambda to, subject, body, *, html_body: sent.append((to, subject, body))
    )
    return sent


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch, mailbox: list[Any]) -> tuple[TestClient, Engine]:
    """Serve the link and account data routers with the real token checks."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    engine = _engine()
    store = _Store(engine)
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    app.include_router(create_desktop_link_router(job_store=store))
    app.include_router(create_account_data_router(job_store=store))
    return TestClient(app), engine


def _set_code(engine: Engine, code: str = "123456", email: str = ALICE) -> str:
    """Store a fresh emailed code for an address and return it."""
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        row = session.get(EmailVerificationCodeModel, email)
        if row is None:
            row = EmailVerificationCodeModel(email=email, attempts=0)
            session.add(row)
        row.code_hash = hash_password(code)
        row.sent_at = now
        row.expires_at = now + timedelta(minutes=30)
    return code


def _verify(client: TestClient, engine: Engine, **extra: Any) -> tuple[Any, str]:
    """Trade a fresh emailed code for a link code and return ``(response, verifier)``."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    body = {
        "email": ALICE,
        "code": _set_code(engine),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "scope": PHONE_SCOPE_TEXT,
        "device_name": "Alice's iPhone",
        "client_id": "skynet-mobile",
    }
    body.update(extra)
    return client.post(
        "/desktop/link/email/verify", json={key: value for key, value in body.items() if value is not None}
    ), verifier


def _exchange(
    client: TestClient, code: str, verifier: str, client_id: str = "skynet-mobile", redirect: str = PHONE_REDIRECT
) -> Any:
    """Exchange a link code at the token endpoint."""
    return client.post(
        "/desktop/link/token",
        json={
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect,
            "client_id": client_id,
        },
    )


def _phone(client: TestClient, engine: Engine, **extra: Any) -> dict[str, Any]:
    """Sign a phone in and return its token pair."""
    response, verifier = _verify(client, engine, **extra)
    assert response.status_code == 200, response.text
    pair = _exchange(client, response.json()["code"], verifier)
    assert pair.status_code == 200, pair.text
    return pair.json()


def _mac(client: TestClient, engine: Engine) -> dict[str, Any]:
    """Sign a Mac in with the request of an old Mac app and return its token pair."""
    response, verifier = _verify(client, engine, client_id=None, scope=MAC_SCOPE_TEXT, device_name="Mac")
    assert response.status_code == 200, response.text
    pair = _exchange(client, response.json()["code"], verifier, "skynet-desktop", MAC_REDIRECT)
    assert pair.status_code == 200, pair.text
    return pair.json()


def _refresh(client: TestClient, token: str, refresh_id: str | None = None) -> Any:
    """Call the refresh grant, with the refresh id of a phone when given."""
    body = {"grant_type": "refresh_token", "refresh_token": token}
    return client.post("/desktop/link/token", json=body | ({"refresh_id": refresh_id} if refresh_id else {}))


def _headers(form: str, pair: dict[str, Any], user: str = ALICE) -> dict[str, str]:
    """Return the bearer header of one token form of a user's link."""
    if form == "link":
        return _bearer(pair["access_token"])
    assert settings.backend_auth_secret is not None
    key = settings.backend_auth_secret.get_secret_value()
    return _bearer(session_token(user, key, link_id=pair["link_id"]))


def _age_rotation(engine: Engine, age: timedelta) -> None:
    """Move every use of a refresh token ``age`` into the past."""
    with Session(engine) as session, session.begin():
        session.execute(
            update(DesktopTokenModel)
            .where(DesktopTokenModel.kind == "refresh", DesktopTokenModel.used_at.is_not(None))
            .values(used_at=datetime.now(UTC) - age)
        )


def _kinds(engine: Engine) -> list[str]:
    """Return the client kind of each link."""
    with Session(engine) as session:
        return list(session.scalars(select(DesktopLinkModel.client_kind).order_by(DesktopLinkModel.created_at)))


# --- The closed list ---


@pytest.fixture(scope="module")
def full_app() -> Iterator[FastAPI]:
    """Build the production app over in-memory SQLite, without starting it."""
    store = MagicMock()
    store.engine = _engine()
    store.admit_monthly_active_user.return_value = True
    with (
        patch("core.api.app.get_job_store", return_value=store),
        patch("core.api.app.get_worker", return_value=MagicMock()),
    ):
        yield create_app(registry=ServiceRegistry())


@pytest.fixture
def walk(full_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, dict[str, Any]]]:
    """Return a client of the production app and the token pair of a new phone."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    client = TestClient(full_app, raise_server_exceptions=False)
    monkeypatch.setattr(desktop_link, "_send_notice", lambda *args: None)
    pair = _phone(client, full_app.state.job_store.engine)
    yield client, pair
    full_app.dependency_overrides.clear()


def _calls(app: FastAPI) -> list[tuple[str, str, APIRoute]]:
    """Return each ``(method, route template, route)`` that the app registers."""
    return [
        (method, route.path, route)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in sorted(route.methods)
    ]


def _dependencies(dependant: Any) -> Iterator[Callable[..., Any] | None]:
    """Yield each dependency of a route, at every depth."""
    for child in dependant.dependencies:
        yield child.call
        yield from _dependencies(child)


def _url(template: str, method: str = "") -> str:
    """Fill each path parameter of a route template, with the fixed value of a phone line if it has one."""
    fixed = PHONE_FIXED_PARAMS.get((method, template), {})
    return re.sub(r"\{([^}:]+)[^}]*\}", lambda match: fixed.get(match[1], "x"), template)


@pytest.mark.parametrize("form", FORMS)
def test_every_route_off_the_list_refuses_a_phone(walk: Any, full_app: FastAPI, form: str) -> None:
    """Each registered route that the list does not hold answers 403, also one without sign-in."""
    client, pair = walk
    calls = [(method, path) for method, path, _ in _calls(full_app) if (method, path) not in PHONE_ROUTES]
    assert len(calls) > 400
    answers = {}
    for method, path in calls:
        response = client.request(method, _url(path), headers=_headers(form, pair))
        # A HEAD answer has no body.
        code = REFUSED[1] if method == "HEAD" else _code(response)
        answers[method, path] = (response.status_code, code)
    assert {call: answer for call, answer in answers.items() if answer != REFUSED} == {}


@pytest.mark.parametrize("form", FORMS)
def test_the_token_checks_refuse_a_phone_without_the_app_guard(walk: Any, full_app: FastAPI, form: str) -> None:
    """Each sign-in dependency holds the list itself, so a router outside this app is closed too."""
    client, pair = walk
    full_app.dependency_overrides[refuse_phone_off_list] = lambda: None
    full_app.dependency_overrides[require_local_mode] = lambda: None
    signed_in = {"get_authenticated_user", "get_connectors_user", "get_bridge_user", "frame_user"}
    tested = 0
    for method, path, route in _calls(full_app):
        names = {getattr(call, "__qualname__", "") for call in _dependencies(route.dependant)}
        desktop_only = "get_desktop_principal.<locals>.dependency" in names
        if (method, path) in PHONE_ROUTES or not (names & signed_in or desktop_only):
            continue
        response = client.request(method, _url(path), headers=_headers(form, pair))
        # A desktop route takes no session token at all.
        expected = (401, "auth.invalid_token") if desktop_only and form == "session" else REFUSED
        assert (response.status_code, _code(response)) == expected, (method, path)
        tested += 1
    assert tested > 350


@pytest.mark.parametrize("form", FORMS)
async def test_an_agent_tool_call_keeps_the_phone_rules(
    harness: Any, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The in-process MCP server forwards the bearer of the turn, so its tool calls meet the same list."""
    client, engine = harness
    headers = _headers(form, _phone(client, engine))
    app = _stub_app(engine)

    @app.post("/wizard/closed", operation_id="closed_tool", tags=[AGENT_TAG])
    def closed() -> dict[str, bool]:
        """Stand in for an agent route without sign-in."""
        return {"ok": True}

    @app.get("/optimizations/{optimization_id}/summary-tool", operation_id="signed_tool", tags=[AGENT_TAG])
    def signed(user: _UserDep) -> dict[str, str]:
        """Stand in for an agent route with sign-in that the list does not hold."""
        return {"username": user.username}

    built: list[FastMCP] = []
    real = FastMCP.from_openapi

    def record(**kwargs: Any) -> FastMCP:
        """Keep the server that the mount builds."""
        built.append(real(**kwargs))
        return built[-1]

    monkeypatch.setattr(FastMCP, "from_openapi", record)
    monkeypatch.setattr(_fastmcp_openapi_components, "get_http_headers", lambda *args, **kwargs: headers)
    mount_mcp_on_app(app)
    async with Client(built[0]) as tools:
        for name, arguments in (("closed_tool", {}), ("signed_tool", {"optimization_id": "x"})):
            result = await tools.call_tool(name, arguments, raise_on_error=False)
            assert result.is_error
            assert "auth.phone_route_not_allowed" in str(result.content), result.content


def test_the_app_guard_ignores_other_callers(walk: Any) -> None:
    """A public route answers as before with no token, with a broken one, and with a Mac token."""
    client, _ = walk
    mac = _mac(client, client.app.state.job_store.engine)
    callers = [_bearer("junk"), _bearer("a.b.c"), *(_headers(form, mac) for form in FORMS)]
    plain = client.get("/health").status_code
    assert [client.get("/health", headers=headers).status_code for headers in callers] == [plain] * len(callers)


def test_the_list_holds_only_live_routes_and_no_closed_one(full_app: FastAPI) -> None:
    """Each line names a served route, and none is on the list of routes that stay closed."""
    live = {(method, path) for method, path, _ in _calls(full_app)}
    assert live >= PHONE_ROUTES
    assert [call for call in PHONE_ROUTES if _ALWAYS_REFUSED.match(call[1])] == []
    assert {call for call in PHONE_ROUTES if "{provider}" in call[1]} == set(PHONE_FIXED_PARAMS)
    # Only these key routes are open (SKY-1735). Their answers are in test_phone_provider_keys.py.
    assert {call for call in PHONE_ROUTES if "byok" in call[1]} == {
        ("GET", "/billing/byok/keys"),
        ("GET", "/billing/byok/models"),
        ("POST", "/billing/byok/keys"),
        ("POST", "/billing/byok/keys/{key_id}/verify"),
        ("DELETE", "/billing/byok/keys/{key_id}"),
    }


def test_each_call_of_the_app_contract_is_open(full_app: FastAPI) -> None:
    """A changed route fails here until ``PhoneContract.swift`` follows it. No other check compares the two."""
    swift = Path(__file__).resolve().parents[4] / "ios/Packages/SkynetCore/Sources/SkynetCore/Session/PhoneContract.swift"
    text = swift.read_text(encoding="utf-8")
    calls = {("POST", path) for path in re.findall(r'post\("(/[^"?]+)', text)}
    calls |= set(re.findall(r'method: "([A-Z]+)", path: "(/[^"?]+)', text))
    assert len(calls) >= 10
    assert calls <= {(method, path) for method, path, _ in _calls(full_app)}
    signed_out = {call for call in calls if call[1].startswith("/desktop/link/")} | {("GET", "/mobile/config")}
    assert calls - signed_out <= PHONE_ROUTES


def test_phone_control_opens_only_the_list_the_relay_and_the_removals(full_app: FastAPI) -> None:
    """The routes of the computer and of the web stay closed to a phone, and its scopes hold no ``remote`` (SKY-1736)."""
    served = {(method, path) for method, path, _ in _calls(full_app) if path.startswith("/remote-control/")}
    assert len(served) == 18
    assert served & PHONE_ROUTES == {
        ("GET", "/remote-control/computers"),
        # The relay (SKY-1700). The same paths with the other method belong to the computer.
        ("GET", "/remote-control/pairing"),
        ("GET", "/remote-control/computers/{computer_id}/events"),
        ("POST", "/remote-control/computers/{computer_id}/commands"),
        ("DELETE", "/remote-control/phones/{pairing_id}"),
        ("DELETE", "/remote-control/computers/{removal_id}"),
    }
    assert "remote" not in PHONE_SCOPES


def test_each_open_route_that_writes_needs_the_consent_or_is_named_as_no_model_work() -> None:
    """A new phone route fails here until someone decides if it starts model work (SKY-1740)."""
    writes = {call for call in PHONE_ROUTES if call[0] != "GET"}
    assert set() == AI_CONSENT_ROUTES & _NO_MODEL_WORK
    assert writes - AI_CONSENT_ROUTES == _NO_MODEL_WORK
    assert writes >= AI_CONSENT_ROUTES


def test_the_template_decides_and_not_the_url(walk: Any) -> None:
    """A URL that looks like an open route does not open a closed one."""
    client, pair = walk
    headers = _headers("link", pair)
    for url in (
        "/optimizations/sidebar",
        "/optimizations/x/payload",
        "/optimizations/x/usage/../payload",
        "/connectors/huggingface/datasets/optimizations/preview",
        "/local/hosted/optimizations",
    ):
        response = client.get(url, headers=headers)
        assert (response.status_code, _code(response)) == REFUSED, url


def _stub_app(engine: Engine) -> FastAPI:
    """Serve a stub with the real token check on each route of the list."""
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = _Store(engine)
    app.add_exception_handler(DomainError, _domain_error_json)

    def as_user(user: _UserDep) -> dict[str, Any]:
        """Return who called."""
        return {"username": user.username, "phone": user.phone, "admin": is_admin(user)}

    # Literal templates first, as each router of the app orders them.
    for method, path in sorted(PHONE_ROUTES, key=lambda call: ("{" in call[1], call[1])):
        app.add_api_route(path, as_user, methods=[method])
    return app


@pytest.mark.parametrize("form", FORMS)
def test_each_line_of_the_list_opens_its_route(harness: Any, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    """Both token forms reach each listed route as the account, and never as an admin."""
    client, engine = harness
    headers = _headers(form, _phone(client, engine))
    monkeypatch.setattr(settings, "admin_usernames", ALICE)
    with Session(engine) as session, session.begin():
        session.add(AiConsentModel(username=ALICE, text_version=AI_CONSENT_TEXT_VERSION, accepted_at=datetime.now(UTC)))
    stubs = TestClient(_stub_app(engine))
    for method, path in PHONE_ROUTES:
        response = stubs.request(method, _url(path, method), headers=headers)
        assert (response.status_code, response.json()) == (
            200,
            {"username": ALICE, "phone": True, "admin": False},
        ), (method, path)


def _kind_reads(engine: Engine, call: Callable[[], Any]) -> tuple[Any, int]:
    """Make one call and count the times it reads a link row.

    Args:
        engine: The database of the app.
        call: The call to make.

    Returns:
        The answer, and the number of SELECT statements that return a client kind.
    """
    reads: list[str] = []

    def count(_connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        """Keep each statement that reads a client kind."""
        if statement.startswith("SELECT") and "client_kind" in statement.partition("FROM")[0]:
            reads.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        return call(), len(reads)
    finally:
        event.remove(engine, "before_cursor_execute", count)


@pytest.mark.parametrize(
    ("kind", "path", "status", "reads"),
    [
        # The principal check reads the link row one time. The app guard adds one read off the phone list.
        ("desktop", "/optimizations", 200, 1),
        ("desktop", "/datasets/samples", 200, 2),
        ("desktop", "/admin/quotas", 401, 1),
        ("phone", "/optimizations", 200, 1),
        ("phone", "/account/export/status", 200, 2),
        ("phone", "/datasets/samples", 403, 1),
    ],
)
def test_a_request_adds_at_most_one_read_of_the_kind(
    harness: Any, kind: str, path: str, status: int, reads: int
) -> None:
    """The guard and the token check share one read, so a Mac poll costs little more than before."""
    client, engine = harness
    pair = (_phone if kind == "phone" else _mac)(client, engine)
    app = _stub_app(engine)

    @app.get("/datasets/samples")
    @app.get("/admin/quotas")
    def off_the_list(user: _UserDep) -> dict[str, str]:
        """Stand in for a session route that the phone list does not hold."""
        return {"username": user.username}

    stubs = TestClient(app)
    response, seen = _kind_reads(engine, lambda: stubs.get(path, headers=_headers("link", pair)))
    assert (response.status_code, seen) == (status, reads)


def test_the_kind_of_one_token_is_not_used_for_another(harness: Any) -> None:
    """The kept kind belongs to its token, so a second token of the same request gets its own read."""
    client, engine = harness
    mac, phone = _mac(client, engine), _phone(client, engine)
    request = Request({"type": "http", "app": client.app, "headers": []})
    tokens = [pair["access_token"] for pair in (mac, phone, mac)]
    assert [link_client_kind(request, token=token) for token in tokens] == ["desktop", "phone", "desktop"]


def test_a_phone_needs_the_phone_scope(harness: Any) -> None:
    """A phone link without the ``phone`` scope opens no session route."""
    client, engine = harness
    headers = _bearer(_phone(client, engine, scope="identity")["access_token"])
    assert client.get("/desktop/v1/whoami", headers=headers).json()["scopes"] == ["identity"]
    response = client.get("/account/export/status", headers=headers)
    assert (response.status_code, _code(response)) == (403, "desktop.scope_missing")


def test_an_unknown_kind_gets_the_closed_list(harness: Any) -> None:
    """A kind that this server does not know gets the phone rules, not the Mac's."""
    assert (is_phone("watch"), is_phone("phone"), is_phone("desktop"), is_phone(None)) == (True, True, False, False)
    client, engine = harness
    pair = _mac(client, engine)
    with Session(engine) as session, session.begin():
        session.execute(update(DesktopLinkModel).values(client_kind="watch"))
    response = client.get("/desktop/v1/byok-keys", headers=_bearer(pair["access_token"]))
    assert (response.status_code, _code(response)) == REFUSED


@pytest.mark.parametrize("form", FORMS)
def test_a_dead_phone_link_stops_both_forms(harness: Any, form: str) -> None:
    """After a revoke, a listed session route refuses both token forms."""
    client, engine = harness
    pair = _phone(client, engine)
    headers = _headers(form, pair)
    assert client.get("/account/export/status", headers=headers).status_code == 200
    assert client.post("/desktop/link/revoke", json={"token": pair["access_token"]}).json() == {"ok": True}
    response = client.get("/account/export/status", headers=headers)
    assert (response.status_code, _code(response)) == (401, "desktop.link_revoked")


def test_no_allowed_answer_holds_a_raw_provider_key(walk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The read routes that know the account's keys never return a secret, a cipher text or a token hash."""
    client, pair = walk
    engine = client.app.state.job_store.engine
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    # The key model route asks the provider for its models.
    monkeypatch.setattr(billing, "probe_byok_provider_models", lambda prefix, secret: None)
    key = SyncedKey(
        id="",
        provider="openai",
        label="Work",
        api_base=None,
        params={},
        secret=_PROVIDER_SECRET,
        status="verified",
        disabled=False,
    )
    ProviderKeyVault(engine=engine).store_synced_key(
        ALICE, key, key_id=None, hosted_key_id="h", digest="d", hosted_account="a"
    )
    headers = _headers("link", pair)
    export = download_export(client, headers=headers)
    assert export.json()["provider_keys"][0]["last4"] == _PROVIDER_SECRET[-4:]
    streams = {path for _, path in PHONE_ROUTES if path.endswith("/stream")}
    answered = 0
    for method, path in PHONE_ROUTES:
        if method != "GET" or path in streams:
            continue
        response = client.get(_url(path), headers=headers)
        answered += response.status_code == 200
        assert _PROVIDER_SECRET not in response.text, path
    assert answered >= 5
    with Session(engine) as session, session.begin():
        chat = AgentConversationModel(id="reported", username=ALICE, title="t")
        answer = AgentMessageModel(conversation_id="reported", role="assistant", content="wrong")
        session.add_all([chat, answer])
        session.flush()
        message_id = answer.id
    for method, path, body, status in (
        ("PUT", "/ai-consent", {"text_version": AI_CONSENT_TEXT_VERSION}, 200),
        ("DELETE", "/ai-consent", None, 200),
        ("POST", "/content-reports", {"message_id": message_id, "reason": "other"}, 204),
    ):
        response = client.request(method, path, json=body, headers=headers)
        assert (response.status_code, _PROVIDER_SECRET in response.text) == (status, False), path


# --- A turn that goes on without the phone (SKY-1699) ---


@pytest.fixture
def turns(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    mailbox: list[Any],
) -> tuple[TestClient, Any]:
    """Serve the chat turn and its events to phones. Alice allowed AI and has a chat and a key. Bob has an account."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    with Session(world.engine) as session, session.begin():
        session.add_all(UserModel(email=email, name=email, password_hash="x") for email in (ALICE, BOB))
        session.add(AgentConversationModel(id="c-phone", username=ALICE, title="one"))
        session.add(AiConsentModel(username=ALICE, text_version=AI_CONSENT_TEXT_VERSION, accepted_at=datetime.now(UTC)))
    world.save_key(ALICE, "openai", _KEY)
    # Another test of this process can stop a server.
    allow_detached_turns()
    store = _Store(world.engine)
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    for create in (create_desktop_link_router, create_generalist_agent_router, create_turn_events_router):
        app.include_router(create(job_store=store))
    return TestClient(app), world


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("fails", [False, True])
def test_a_phone_follows_only_its_own_turn_and_gets_no_key(turns: Any, form: str, fails: bool) -> None:
    """The sender reads the turn again, another account's phone does not find it, and no frame holds a key.

    Args:
        turns: The served chat with fake providers.
        form: The token form.
        fails: Whether the provider refuses the key. Both answers quote the key.
    """
    client, fakes = turns
    quote = f"Incorrect API key provided: {_KEY}."
    refusal = httpx.Response(401, json={"error": {"message": quote, "code": "invalid_api_key"}})
    fakes.answer = lambda _request: refusal if fails else _completion(quote)
    alice = _headers(form, _phone(client, fakes.engine))
    bob = _headers(form, _phone(client, fakes.engine, email=BOB, code=_set_code(fakes.engine, email=BOB)), BOB)

    body = {"user_message": "hello", "model": _PICK, "conversation_id": "c-phone", "detach": True, "steer_key": "k1"}
    sent = client.post("/optimizations/generalist-agent", json=body, headers=alice)
    assert sent.status_code == 200, sent.text
    route = f"/optimizations/generalist-agent/turns/{_event(sent.text, 'conversation_meta')['turn_id']}/events"
    followed = client.get(route, headers=alice)
    last = re.findall(r"^id: .+:(\d+)$", sent.text, re.MULTILINE)[-1]
    replay = f'event: turn_replay\ndata: {{"last": {last}}}\n\n'
    assert (followed.status_code, followed.text) == (200, replay + sent.text)
    assert _event(followed.text, "error" if fails else "done")
    assert followed.text.endswith("event: turn_end\ndata: {}\n\n")

    first = re.findall(r"^id: (.+)$", sent.text, re.MULTILINE)[0]
    rest = client.get(route, headers={**alice, "Last-Event-ID": first})
    assert rest.text == sent.text.partition("\n\n")[2]

    refused = client.get(route, headers=bob)
    assert (refused.status_code, _code(refused)) == (404, "agent.conversation.not_found")

    # The provider got the key and quoted it, so the text above shows that the server took it out.
    assert fakes.keys_sent() == {_KEY}
    for answer in (sent, followed, rest, refused):
        assert REDACTED_CREDENTIAL in answer.text or answer is refused
        for secret in (_KEY, _PLATFORM_KEY):
            assert secret not in answer.text + str(answer.headers)


# --- The files and the setup chat of a run (SKY-1698) ---


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch, mailbox: list[Any]) -> Iterator[tuple[TestClient, _MemStore, _FakeGithub]]:
    """Serve the real run routes over a run of Alice, one of Bob, and one of Bob that he shares with Alice.

    Yields:
        The client, the store, and the fake GitHub behind the owner's connection.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(secrets.token_hex(16)))
    monkeypatch.setattr(repository_module, "github_token", lambda engine, owner: _HOST_TOKEN)
    store = _MemStore()
    now = datetime.now(UTC)
    with Session(store.engine) as session, session.begin():
        session.add(UserModel(email=ALICE, name="Alice Example", password_hash="x"))
        for run, owner in (("own", ALICE), ("other", BOB), ("shared", BOB)):
            repo = {"repository": "acme/app", "commit": COMMIT, "editable_paths": ["."]}
            session.add(AgentConversationModel(id=f"c-{run}", username=owner, title=run))
            session.flush()
            session.add(
                AgentMessageModel(
                    conversation_id=f"c-{run}",
                    role="user",
                    created_at=now - timedelta(minutes=1),
                    content=f"set up {run}",
                )
            )
            session.add(
                JobModel(
                    optimization_id=run,
                    status="success",
                    created_at=now,
                    latest_metrics={},
                    payload_overview={"optimization_type": "blackbox", "username": owner},
                    payload={"username": owner, "target": {"kind": "repo", "repo": repo}},
                    username=owner,
                    conversation_id=f"c-{run}",
                )
            )
        session.flush()
        session.add(
            OptimizationShareGrantModel(
                optimization_id="shared", grantee_username=ALICE, role="viewer", created_by=BOB, created_at=now
            )
        )
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    app.include_router(create_desktop_link_router(job_store=store))
    app.include_router(create_optimizations_router(job_store=store, get_worker_ref=lambda: None))
    github = _FakeGithub()
    for cache in (repository_module._trees, repository_module._files):
        cache.clear()
    with patch("core.connectors.transport.CLIENT.request", side_effect=github):
        yield TestClient(app), store, github
    for cache in (repository_module._trees, repository_module._files):
        cache.clear()


def _web() -> dict[str, str]:
    """Return the bearer header of Alice's web session."""
    assert settings.backend_auth_secret is not None
    return _bearer(session_token(ALICE, settings.backend_auth_secret.get_secret_value()))


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_reads_the_files_and_the_chat_of_its_own_run(runs: Any, form: str) -> None:
    """The phone gets the answers of the web, and none holds the token that reads the repository."""
    client, store, github = runs
    headers = _headers(form, _phone(client, store.engine))
    answers = {read: client.get(f"/optimizations/own/{read}", headers=headers) for read in _RUN_READS}
    assert [answer.status_code for answer in answers.values()] == [200] * 3
    tree, file, chat = (answer.json() for answer in answers.values())
    assert [entry["path"] for entry in tree["entries"]] == ["README.md", "src", "src/main.py"]
    assert file["content"] == "print('hi')\n"
    assert [message["content"] for message in chat["messages"]] == ["set up own"]

    # The server read the private repository with the owner's token, and kept it.
    assert {auth for _, _, auth in github.calls} == {f"Bearer {_HOST_TOKEN}"}
    for read, answer in answers.items():
        assert _HOST_TOKEN not in answer.text + str(answer.headers), read
        assert answer.json() == client.get(f"/optimizations/own/{read}", headers=_web()).json(), read


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_never_reads_the_files_or_the_chat_of_another_run(
    runs: Any, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """Another person's run is not found, also for an administrator, whose web session can open it."""
    client, store, github = runs
    headers = _headers(form, _phone(client, store.engine))
    monkeypatch.setattr(settings, "admin_usernames", ALICE)
    for read in _RUN_READS:
        for run in ("other", "missing"):
            response = client.get(f"/optimizations/{run}/{read}", headers=headers)
            assert (response.status_code, _code(response)) == (404, "optimization.not_found"), (run, read)
    assert github.calls == []


def test_a_shared_run_opens_on_a_phone_as_on_the_web(runs: Any) -> None:
    """A viewer grant opens the files, and the setup chat stays with its own user."""
    client, store, _ = runs
    headers = _headers("link", _phone(client, store.engine))
    for read, status in zip(_RUN_READS, (200, 200, 404), strict=True):
        phone, web = (client.get(f"/optimizations/shared/{read}", headers=caller) for caller in (headers, _web()))
        assert (phone.status_code, phone.json()) == (web.status_code, web.json()), read
        assert phone.status_code == status, read


def test_a_repository_that_does_not_open_gives_no_token_away(runs: Any) -> None:
    """The refusal of the repository host reaches the phone without the token of the owner."""
    client, store, _ = runs
    headers = _headers("link", _phone(client, store.engine))
    with Session(store.engine) as session, session.begin():
        run = session.get_one(JobModel, "own")
        repo = {"repository": "acme/secret", "commit": COMMIT}
        run.payload = {"username": ALICE, "target": {"kind": "repo", "repo": repo}}
    tree = client.get("/optimizations/own/repository/tree", headers=headers)
    assert (tree.status_code, _code(tree)) == (404, "connectors.not_found")
    file = client.get("/optimizations/own/repository/file?path=.env", headers=headers)
    assert (file.status_code, file.json()["missing"], file.json()["content"]) == (200, True, None)
    assert _HOST_TOKEN not in tree.text + file.text


# --- Sign-in ---


def test_the_client_id_sets_the_kind(harness: Any, mailbox: list[Any]) -> None:
    """``skynet-mobile`` gives a phone link, and the request of an old Mac app a desktop link."""
    client, engine = harness
    phone = _phone(client, engine)
    assert _kinds(engine) == ["phone"]
    assert phone["scope"] == PHONE_SCOPE_TEXT
    who = client.get("/desktop/v1/whoami", headers=_bearer(phone["access_token"])).json()
    assert (who["email"], who["scopes"], who["device_name"]) == (ALICE, list(PHONE_SCOPES), "Alice's iPhone")
    _, subject, body = mailbox[-1]
    assert subject == "An iPhone was linked to your Skynet account"
    assert 'The iPhone "Alice\'s iPhone" is now linked' in body
    assert "computer" not in body

    _mac(client, engine)
    assert _kinds(engine) == ["phone", "desktop"]
    assert mailbox[-1][1] == "A computer was linked to your Skynet account"


@pytest.mark.parametrize(
    ("extra", "status", "code"),
    [
        ({"redirect_uri": MAC_REDIRECT}, 400, "desktop.invalid_redirect"),
        ({"redirect_uri": "skynet-ios://other"}, 400, "desktop.invalid_redirect"),
        ({"redirect_uri": ""}, 400, "desktop.invalid_redirect"),
        ({"client_id": None, "scope": "identity", "redirect_uri": PHONE_REDIRECT}, 400, "desktop.invalid_redirect"),
        ({"scope": "identity sync"}, 400, "desktop.invalid_scope"),
        ({"scope": "connectors"}, 400, "desktop.invalid_scope"),
        ({"scope": "models"}, 400, "desktop.invalid_scope"),
        ({"client_id": None, "scope": "phone"}, 400, "desktop.invalid_scope"),
    ],
)
def test_a_client_gets_only_its_own_redirects_and_scopes(
    harness: Any, extra: dict[str, Any], status: int, code: str
) -> None:
    """No client can ask for the redirect or the scope of the other."""
    client, engine = harness
    response, _ = _verify(client, engine, **extra)
    assert (response.status_code, _code(response)) == (status, code)


def test_an_unknown_client_id_is_refused(harness: Any) -> None:
    """Only the two known apps get a code."""
    client, engine = harness
    assert _verify(client, engine, client_id="other")[0].status_code == 422


def test_the_staging_app_uses_its_own_redirect(harness: Any) -> None:
    """A code for the staging redirect needs the same redirect at the exchange."""
    client, engine = harness
    for redirect, status in ((STAGING_REDIRECT, 200), (PHONE_REDIRECT, 400)):
        response, verifier = _verify(client, engine, redirect_uri=STAGING_REDIRECT)
        assert _exchange(client, response.json()["code"], verifier, redirect=redirect).status_code == status


@pytest.mark.parametrize("redirect", [PHONE_REDIRECT, MAC_REDIRECT])
def test_a_code_of_one_kind_makes_no_token_of_the_other(harness: Any, redirect: str) -> None:
    """The other client id spends the code and makes no link."""
    client, engine = harness
    phone, phone_verifier = _verify(client, engine)
    mac, mac_verifier = _verify(client, engine, client_id=None, scope=MAC_SCOPE_TEXT)
    for response, verifier, wrong in (
        (phone, phone_verifier, "skynet-desktop"),
        (mac, mac_verifier, "skynet-mobile"),
    ):
        code = response.json()["code"]
        refused = _exchange(client, code, verifier, wrong, redirect)
        assert (refused.status_code, _code(refused)) == (400, "desktop.invalid_grant")
    assert _kinds(engine) == []
    with Session(engine) as session:
        assert all(row.used_at is not None for row in session.scalars(select(DesktopLinkCodeModel)))


def test_the_web_approval_takes_the_client_id(harness: Any) -> None:
    """The authorize route makes a phone code for a web session, and no phone can call it."""
    client, engine = harness
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    body = {
        "redirect_uri": PHONE_REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "scope": PHONE_SCOPE_TEXT,
        "device_name": "Alice's iPhone",
        "client_id": "skynet-mobile",
    }
    refused = client.post("/desktop/link/authorize", json=body, headers=_headers("session", _phone(client, engine)))
    assert (refused.status_code, _code(refused)) == REFUSED

    client.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(ALICE, "user", ())
    code = client.post("/desktop/link/authorize", json=body).json()["code"]
    assert _exchange(client, code, verifier).status_code == 200
    assert _kinds(engine) == ["phone", "phone"]
    without_client = client.post("/desktop/link/authorize", json={**body, "client_id": "skynet-desktop"})
    assert _code(without_client) == "desktop.invalid_redirect"


def test_a_phone_sign_in_replaces_only_a_phone_link(harness: Any) -> None:
    """The same hardware hash never lets a phone end a Mac link."""
    client, engine = harness
    device = "a" * 64
    old = _phone(client, engine, device_hash=device)
    mac = _mac(client, engine)
    with Session(engine) as session, session.begin():
        session.get_one(DesktopLinkModel, mac["link_id"]).device_hash = device
    _phone(client, engine, device_hash=device)
    with Session(engine) as session:
        assert session.get_one(DesktopLinkModel, old["link_id"]).revoked_at is not None
        assert session.get_one(DesktopLinkModel, mac["link_id"]).revoked_at is None


def test_settings_and_export_name_the_kind(harness: Any) -> None:
    """The web list and the export name the kind, and the owner removes the phone there."""
    client, engine = harness
    phone, mac = _phone(client, engine), _mac(client, engine)
    client.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(ALICE, "user", ())
    kinds = {phone["link_id"]: "phone", mac["link_id"]: "desktop"}
    assert {row["link_id"]: row["client_kind"] for row in client.get("/settings/desktop-links").json()} == kinds
    with Session(engine) as session:
        assert {row["id"]: row["client_kind"] for row in export_account(session, ALICE)["desktop_links"]} == kinds
    assert client.delete(f"/settings/desktop-links/{phone['link_id']}").status_code == 204
    assert _code(_refresh(client, phone["refresh_token"], "r" * 16)) == "desktop.link_revoked"
    assert _refresh(client, mac["refresh_token"]).status_code == 200


# --- Refresh recovery ---


@pytest.mark.parametrize("age", [timedelta(0), timedelta(minutes=10), timedelta(hours=23, minutes=59)])
def test_a_lost_refresh_is_recovered_with_the_same_id(harness: Any, mailbox: list[Any], age: timedelta) -> None:
    """The same old token and refresh id give a new pair and no mail, and the lost pair stops."""
    client, engine = harness
    pair = _phone(client, engine)
    refresh_id = secrets.token_urlsafe(24)
    lost = _refresh(client, pair["refresh_token"], refresh_id).json()
    mails = len(mailbox)
    _age_rotation(engine, age)

    recovered = _refresh(client, pair["refresh_token"], refresh_id)

    assert recovered.status_code == 200, recovered.text
    assert len(mailbox) == mails
    assert client.get("/desktop/v1/whoami", headers=_bearer(recovered.json()["access_token"])).status_code == 200
    stopped = client.get("/desktop/v1/whoami", headers=_bearer(lost["access_token"]))
    assert (stopped.status_code, _code(stopped)) == (401, "auth.invalid_token")
    following = _refresh(client, recovered.json()["refresh_token"], secrets.token_urlsafe(24))
    assert following.status_code == 200
    # Whoever holds the lost refresh token is caught.
    assert _code(_refresh(client, lost["refresh_token"], refresh_id)) == "desktop.link_revoked"
    assert mailbox[-1][1] == "Skynet removed a linked iPhone"
    assert "computer" not in mailbox[-1][2]


def test_a_second_lost_answer_is_recovered_too(harness: Any) -> None:
    """A phone can lose more than one answer to the same refresh."""
    client, engine = harness
    pair = _phone(client, engine)
    refresh_id = secrets.token_urlsafe(24)
    answers = [_refresh(client, pair["refresh_token"], refresh_id) for _ in range(4)]
    assert [answer.status_code for answer in answers] == [200] * 4
    working = [
        client.get("/desktop/v1/whoami", headers=_bearer(answer.json()["access_token"])).status_code
        for answer in answers
    ]
    assert working == [401, 401, 401, 200]


@pytest.mark.parametrize("case", ["other id", "no id", "first call without id", "too late", "access used", "rotated"])
def test_any_other_reuse_ends_the_phone_link(harness: Any, mailbox: list[Any], case: str) -> None:
    """Reuse that is not a proven retry of an unused pair revokes the link and mails the owner."""
    client, engine = harness
    pair = _phone(client, engine)
    refresh_id = secrets.token_urlsafe(24)
    first_id = None if case == "first call without id" else refresh_id
    new = _refresh(client, pair["refresh_token"], first_id).json()
    if case == "access used":
        assert client.get("/desktop/v1/whoami", headers=_bearer(new["access_token"])).status_code == 200
    if case == "rotated":
        assert _refresh(client, new["refresh_token"], secrets.token_urlsafe(24)).status_code == 200
    if case == "too late":
        _age_rotation(engine, timedelta(hours=24, seconds=5))
    mails = len(mailbox)
    second_id = {"other id": secrets.token_urlsafe(24), "no id": None}.get(case, refresh_id)

    reuse = _refresh(client, pair["refresh_token"], second_id)

    assert (reuse.status_code, _code(reuse)) == (401, "desktop.link_revoked")
    assert [mail[1] for mail in mailbox[mails:]] == ["Skynet removed a linked iPhone"]
    assert _code(_refresh(client, new["refresh_token"], refresh_id)) == "desktop.link_revoked"


def test_a_refresh_with_no_id_keeps_the_grace_of_the_mac(harness: Any, mailbox: list[Any]) -> None:
    """A phone that sends no id at all gets the 30 seconds of a Mac, and no more."""
    client, engine = harness
    pair = _phone(client, engine)
    _refresh(client, pair["refresh_token"])
    mails = len(mailbox)
    _age_rotation(engine, timedelta(seconds=25))
    retry = _refresh(client, pair["refresh_token"])
    assert retry.status_code == 200, retry.text
    assert len(mailbox) == mails
    assert client.get("/desktop/v1/whoami", headers=_bearer(retry.json()["access_token"])).status_code == 200

    _age_rotation(engine, timedelta(seconds=31))
    assert _code(_refresh(client, pair["refresh_token"])) == "desktop.link_revoked"
    assert mailbox[-1][1] == "Skynet removed a linked iPhone"


def test_the_database_holds_only_the_hash_of_the_refresh_id(harness: Any) -> None:
    """The refresh id proves a retry, so the server stores only its hash."""
    client, engine = harness
    refresh_id = secrets.token_urlsafe(24)
    _refresh(client, _phone(client, engine)["refresh_token"], refresh_id)
    with Session(engine) as session:
        stored = [row.refresh_id_hash for row in session.scalars(select(DesktopTokenModel)) if row.refresh_id_hash]
    assert stored == [hashlib.sha256(refresh_id.encode()).hexdigest()]


def test_a_refresh_id_gives_a_mac_no_longer_window(harness: Any) -> None:
    """A Mac keeps its 30 seconds, whatever id a caller sends."""
    client, engine = harness
    pair = _mac(client, engine)
    refresh_id = secrets.token_urlsafe(24)
    _refresh(client, pair["refresh_token"], refresh_id)
    assert _refresh(client, pair["refresh_token"], refresh_id).status_code == 200
    _age_rotation(engine, timedelta(seconds=31))
    assert _code(_refresh(client, pair["refresh_token"], refresh_id)) == "desktop.link_revoked"


@pytest.mark.parametrize("bad", ["short", "x" * 129, "with space in the id"])
def test_a_weak_refresh_id_is_refused(harness: Any, bad: str) -> None:
    """A short or malformed id is no proof, and the token stays usable."""
    client, engine = harness
    pair = _phone(client, engine)
    assert _refresh(client, pair["refresh_token"], bad).status_code == 422
    assert _refresh(client, pair["refresh_token"], secrets.token_urlsafe(24)).status_code == 200


# --- Account deletion ---


def _delete(client: TestClient, headers: dict[str, str], **proof: str) -> Any:
    """Ask for the account deletion with the given proof, or with no body."""
    return client.post("/account/delete", headers=headers, json=proof or None)


def _account_exists(engine: Engine) -> bool:
    """Return whether Alice's account row is there."""
    with Session(engine) as session:
        return session.get(UserModel, ALICE) is not None


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_deletes_the_account_only_with_a_fresh_code(harness: Any, form: str) -> None:
    """No code, a wrong code and an expired code change nothing. The right code removes the account."""
    client, engine = harness
    pair = _phone(client, engine)
    mac = _mac(client, engine)
    headers = _headers(form, pair)
    invalid = (400, "accounts.invalid_verification_code")
    no_code = _delete(client, headers)
    assert (no_code.status_code, _code(no_code)) == invalid
    # The sign-in used its code up.
    used = _delete(client, headers, code="123456")
    assert (used.status_code, _code(used)) == invalid
    code = _set_code(engine)
    wrong = _delete(client, headers, code="654321")
    assert (wrong.status_code, _code(wrong)) == invalid
    with Session(engine) as session, session.begin():
        row = session.get_one(EmailVerificationCodeModel, ALICE)
        assert row.attempts == 1
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    expired = _delete(client, headers, code=code)
    assert (expired.status_code, _code(expired)) == invalid
    assert _account_exists(engine)

    _set_code(engine, "222222")
    done = _delete(client, headers, code="222222")
    assert done.status_code == 200, done.text
    assert not _account_exists(engine)
    assert _kinds(engine) == []
    with Session(engine) as session:
        assert session.scalars(select(DesktopTokenModel)).all() == []
        assert session.scalars(select(EmailVerificationCodeModel)).all() == []
    for token in (pair["access_token"], mac["access_token"]):
        assert client.get("/desktop/v1/whoami", headers=_bearer(token)).status_code == 401


def test_the_public_email_route_sends_the_deletion_code(harness: Any, mailbox: list[Any]) -> None:
    """The phone asks for the code with its bearer attached and deletes with it."""
    client, engine = harness
    headers = _headers("link", _phone(client, engine))
    assert client.post("/desktop/link/email/start", json={"email": ALICE}, headers=headers).status_code == 200
    found = re.search(r"\b(\d{6})\b", mailbox[-1][2])
    assert found is not None
    assert _delete(client, headers, code=found.group(1)).status_code == 200
    assert not _account_exists(engine)


def test_the_code_of_another_account_deletes_nothing(harness: Any) -> None:
    """The code must belong to the account of the token."""
    client, engine = harness
    headers = _headers("link", _phone(client, engine))
    _set_code(engine, "333333", "mallory@example.test")
    assert _delete(client, headers, code="333333").status_code == 400
    assert _account_exists(engine)


def test_wrong_deletion_codes_lock_the_caller(harness: Any) -> None:
    """After five wrong codes the right one does not work from the same address."""
    client, engine = harness
    headers = _headers("link", _phone(client, engine))
    code = _set_code(engine)
    for _ in range(5):
        assert _delete(client, headers, code="000000").status_code == 400
    assert _delete(client, headers, code=code).status_code == 400
    assert _account_exists(engine)


def test_deletion_needs_the_second_factor(harness: Any) -> None:
    """An account with an authenticator needs its code too, and a wrong one counts as a guess."""
    client, engine = harness
    headers = _headers("link", _phone(client, engine))
    secret = pyotp.random_base32()
    with Session(engine) as session, session.begin():
        session.get_one(UserModel, ALICE).totp_secret = secret
    code = _set_code(engine)

    missing = _delete(client, headers, code=code)
    assert (missing.status_code, _code(missing)) == (401, "accounts.two_factor_required")
    assert missing.json()["params"] == {"methods": "totp"}
    for proof in ({"totp_code": "000000"}, {"recovery_code": "nope-nope"}):
        wrong = _delete(client, headers, code=code, **proof)
        assert (wrong.status_code, _code(wrong)) == (401, "accounts.invalid_second_factor")
    with Session(engine) as session:
        assert session.get_one(EmailVerificationCodeModel, ALICE).attempts == 2
    assert _account_exists(engine)
    assert _delete(client, headers, code=code, totp_code=pyotp.TOTP(secret).now()).status_code == 200
    assert not _account_exists(engine)


def test_a_refused_deletion_keeps_the_proof(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 409 for an active run spends neither the email code nor the recovery code."""
    client, engine = harness
    headers = _headers("link", _phone(client, engine))
    with Session(engine) as session, session.begin():
        account = session.get_one(UserModel, ALICE)
        account.totp_secret = pyotp.random_base32()
        account.recovery_codes = json.dumps([hash_password("ABCDE12345")])
    proof = {"code": _set_code(engine), "recovery_code": "ABCDE12345"}

    with monkeypatch.context() as active:
        active.setattr(account_data, "delete_account", MagicMock(side_effect=AccountRunsActiveError))
        busy = _delete(client, headers, **proof)
    assert (busy.status_code, _code(busy)) == (409, "accounts.deletion_runs_active")
    assert _account_exists(engine)

    done = _delete(client, headers, **proof)
    assert done.status_code == 200, done.text
    assert not _account_exists(engine)


def test_a_mac_token_still_cannot_delete(harness: Any) -> None:
    """A valid code does not open the deletion to a Mac token, and a web session needs none."""
    client, engine = harness
    mac = _mac(client, engine)
    refused = _delete(client, _bearer(mac["access_token"]), code=_set_code(engine))
    assert (refused.status_code, _code(refused)) == (401, "auth.desktop_token_not_allowed")
    assert _account_exists(engine)
    assert settings.backend_auth_secret is not None
    web = _bearer(session_token(ALICE, settings.backend_auth_secret.get_secret_value()))
    assert _delete(client, web).status_code == 200
    assert not _account_exists(engine)


# --- GitHub and chat environments (SKY-1704) ---

_MARKER = "never-to-a-phone"


@pytest.fixture
def github_app(walk: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, dict[str, Any], Engine]]:
    """Serve the production app as staging with a GitHub OAuth app, and link other providers and another person."""
    client, pair = walk
    engine = client.app.state.job_store.engine
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(settings, "app_environment", "staging")
    monkeypatch.setattr(settings, "github_app_client_id", None)
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr(_MARKER))
    vault = ConnectorVault(engine)
    for owner, provider in ((ALICE, "notion"), ("bob@example.test", "github")):
        vault.save(owner, provider, access_token=_MARKER, auth_method="oauth", account_label=f"label-{provider}")
    yield client, pair, engine
    for owner, provider in ((ALICE, "notion"), (ALICE, "github"), ("bob@example.test", "github")):
        vault.remove(owner, provider)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("app_guard", [True, False])
def test_a_phone_opens_no_provider_but_github(github_app: Any, form: str, app_guard: bool) -> None:
    """Each ``{provider}`` line refuses another value before the handler, in the app guard and in the token check."""
    client, pair, engine = github_app
    if not app_guard:
        client.app.dependency_overrides[refuse_phone_off_list] = lambda: None
    for method, path in PHONE_FIXED_PARAMS:
        for provider in ("notion", "gitlab", "huggingface", "langfuse", "GitHub", "github%20", "x"):
            response = client.request(
                method, path.replace("{provider}", provider), headers=_headers(form, pair), json={}
            )
            assert (response.status_code, _code(response)) == REFUSED, (method, path, provider)
    assert ConnectorVault(engine).get(ALICE, "notion") is not None


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_connects_lists_and_disconnects_its_own_github(
    github_app: Any, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The whole flow works with a phone token, shows GitHub only, and gives no token."""
    client, pair, engine = github_app
    headers = _headers(form, pair)
    tokens = provider_oauth.TokenSet(_MARKER, _MARKER, datetime.now(UTC) + timedelta(hours=8), "repo")
    monkeypatch.setattr(provider_oauth, "exchange_code", lambda *_args: tokens)
    monkeypatch.setattr(github, "fetch_account_label", lambda _token: "octo")
    repo = {"full_name": "octo/app", "private": True, "clone_url": _MARKER, "temp_clone_token": _MARKER}
    monkeypatch.setattr(github, "get_json", lambda *_args, **_kwargs: [repo])
    monkeypatch.setattr(github, "list_branches", lambda *_args: {"default_branch": "main", "branches": ["main"]})

    start = client.post("/connectors/github/oauth/start", headers=headers, json={"client": "ios-staging"})
    assert start.status_code == 200, start.text
    state = parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
    body = {"state": state, "code": "c-1"}
    finish = client.post("/connectors/github/oauth/finish", headers=headers, json=body)
    again = client.post("/connectors/github/oauth/finish", headers=headers, json=body)
    listed = client.get("/connectors", headers=headers)
    repos = client.get("/connectors/github/repos", headers=headers)
    branches = client.get("/connectors/github/branches", headers=headers, params={"repo": "octo/app"})
    removed = client.delete("/connectors/github", headers=headers)

    answers = (start, finish, again, listed, repos, branches, removed)
    assert [answer.status_code for answer in answers] == [200, 200, 400, 200, 200, 200, 200]
    for answer in answers:
        assert _MARKER not in answer.text
        assert "label-" not in answer.text
    for answer, connected in ((finish, True), (listed, True), (removed, False)):
        assert [(e["provider"], e["connected"]) for e in answer.json()["connectors"]] == [("github", connected)]
    assert repos.json()["repositories"][0]["full_name"] == "octo/app"
    vault = ConnectorVault(engine)
    assert vault.get(ALICE, "github") is None
    assert vault.get("bob@example.test", "github") is not None

    web = client.get("/connectors", headers=_headers("link", _mac(client, engine)))
    assert len(web.json()["connectors"]) > 1


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_must_name_its_app(github_app: Any, form: str) -> None:
    """A phone cannot start a sign-in that ends in the web app, and cannot finish one."""
    client, pair, _ = github_app
    headers = _headers(form, pair)
    for sent in ({}, {"json": {}}, {"json": {"client": None}}, {"json": {"client": "ios"}}):
        start = client.post("/connectors/github/oauth/start", headers=headers, **sent)
        assert (start.status_code, _code(start)) == (400, "connectors.phone_client_refused")
    url = provider_oauth.build_authorize_url(github.oauth_app(), ALICE, "https://api.example/callback")
    web_state = parse_qs(urlparse(url).query)["state"][0]
    finish = client.post("/connectors/github/oauth/finish", headers=headers, json={"state": web_state, "code": "c-1"})
    assert (finish.status_code, _code(finish)) == (400, "connectors.oauth_state_invalid")


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_sees_no_secret_of_a_chat_environment(github_app: Any, form: str) -> None:
    """A phone gets a short view of an environment; the web app still gets each value."""
    client, pair, engine = github_app
    key = settings.backend_auth_secret
    assert key is not None
    now = datetime.now(UTC)
    row_id = secrets.token_hex(16)
    with Session(engine) as session, session.begin():
        session.add(
            ChatEnvironmentModel(
                id=row_id,
                username=ALICE,
                name="Work",
                setup_script=f"echo {_MARKER}",
                variables=vault_cipher().encrypt(f"KEY={_MARKER}".encode()).decode(),
                allowed_hosts=[f"{_MARKER}.example"],
                network_level="limited",
                allow_package_managers=True,
                image=f"registry.example/{_MARKER}",
                dockerfile=f"ENV KEY={_MARKER}",
                saved_copy={"created_at": now.isoformat(), "image": _MARKER},
                setup={"state": "failed", "reason": _MARKER, "output": _MARKER, "at": now.isoformat()},
                repository_config={"hooks": True},
            )
        )
    try:
        phone = client.get("/agent/environments", headers=_headers(form, pair))
        web = client.get("/agent/environments", headers=_bearer(session_token(ALICE, key.get_secret_value())))
    finally:
        with Session(engine) as session, session.begin():
            session.delete(session.get_one(ChatEnvironmentModel, row_id))

    assert phone.status_code == 200, phone.text
    assert _MARKER not in phone.text
    seen = next(entry for entry in phone.json()["environments"] if entry["id"] == row_id)
    full = next(entry for entry in web.json()["environments"] if entry["id"] == row_id)
    assert {name: value for name, value in seen.items() if value not in (None, "", [])} == {
        "id": row_id,
        "name": "Work",
        "is_default": False,
        "network_level": "limited",
        "saved_at": full["saved_at"],
        "setup": {"state": "failed", "reason": None, "output": "", "at": full["setup"]["at"]},
    }
    assert (full["variables"], full["setup"]["output"]) == (f"KEY={_MARKER}", _MARKER)
    assert full["repository_config"]["hooks"] is True
