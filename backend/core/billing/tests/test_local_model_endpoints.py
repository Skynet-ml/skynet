"""Custom model endpoints on the user's own machine and network (SKY-1497).

The desktop app (``settings.local_mode``) accepts plain HTTP, private addresses
and a server without a key. The hosted app refuses all three. These tests check
both modes at each place that opens a custom endpoint: the vault save, the vault
probe, the model gateway, the loop host and the model discovery. A loopback
server stands in for the model server, so no call leaves the machine.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import socket
import threading
import urllib.error
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.errors import DomainError
from core.api.model_catalog import ModelCatalogResponse
from core.api.routers.billing import _invalidate_byok_user_catalog, byok_catalog_for_user, create_billing_router
from core.api.routers.models import _open_pinned, _validate_discover_url, discover_models_at_endpoint
from core.billing.budgets import BudgetService
from core.billing.byok_bridge import inject_byok_connections
from core.billing.byok_upstreams import (
    NO_KEY,
    UPSTREAMS,
    is_hosted_provider_base,
    resolve_upstream,
    validate_custom_base,
)
from core.billing.byok_vault import (
    KEY_SHOWN_MAX,
    STATUS_INVALID,
    STATUS_VERIFIED,
    ProviderKeyVault,
    _dialable_base,
    key_last4,
    key_shown_length,
)
from core.billing.model_gateway import ModelGateway
from core.billing.operation_pricing import ChargePolicy, UnpricedOperationError
from core.billing.runtime import BudgetRuntime
from core.config import settings
from core.models import ModelConfig
from core.service_gateway.language_models import build_language_model
from core.storage.models import Base, BillingCustomerModel
from core.worker.loop_host import LeaseModelClient

USER = "alice"
HOST = "models.home.test"
SECRET = "test-key-do-not-show-4242"
MESSAGES = [{"role": "user", "content": "hello"}]
METADATA_ADDRESSES = [
    "169.254.169.254",
    "169.254.170.2",
    "100.100.100.200",
    "fd00:ec2::254",
    "fd20:ce::254",
    "::ffff:169.254.169.254",
    "::169.254.169.254",
    "2002:a9fe:a9fe::1",
    "64:ff9b::a9fe:a9fe",
    "64:ff9b:1::a9fe:a9fe",
]
PRIVATE_ADDRESSES = ["127.0.0.1", "192.168.1.20", "10.0.0.5", "::1", "::10.0.0.5"]
# Private IPv4 addresses inside IPv6 that Python calls public.
PRIVATE_ADDRESSES += ["2002:a00:5::1", "2002:7f00:1::1", "64:ff9b::a00:5", "64:ff9b:1::a00:5"]
# Shared addresses, which Python calls neither private nor public, and multicast ones.
PRIVATE_ADDRESSES += ["100.64.0.1", "64:ff9b::6440:1", "224.0.0.251", "ff0e::1"]


@dataclass
class ModelServer:
    """A loopback model server that records what reaches it."""

    port: int
    requests: list[tuple[str, str, str | None]] = field(default_factory=list)
    redirect_to: str | None = None


@pytest.fixture
def model_server() -> Iterator[Callable[[], ModelServer]]:
    """Yield a function that starts a loopback model server.

    Yields:
        The function; each call starts one more server.
    """
    running: list[http.server.ThreadingHTTPServer] = []

    def start() -> ModelServer:
        """Start one server on a free port.

        Returns:
            The server's record.
        """

        class Handler(http.server.BaseHTTPRequestHandler):
            """Answer the model list and chat calls, or redirect them."""

            def _answer(self) -> None:
                """Record the request, then answer it."""
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                record.requests.append((self.path, self.headers["Host"], self.headers.get("Authorization")))
                body = json.dumps(
                    {
                        "data": [{"id": f"model-{record.port}"}],
                        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    }
                ).encode()
                self.send_response(307 if record.redirect_to else 200)
                if record.redirect_to:
                    self.send_header("Location", record.redirect_to)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _answer  # noqa: N815
            do_POST = _answer  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:
                """Keep the test output clean."""

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        record = ModelServer(port=server.server_address[1])
        running.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return record

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Yield an in-memory SQLite engine with the ORM tables created."""
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def vault(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> ProviderKeyVault:
    """Return a vault with a real encryption key."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode("ascii")))
    return ProviderKeyVault(engine=engine)


@pytest.fixture
def gateway(tmp_path: Path) -> Iterator[ModelGateway]:
    """Yield a gateway whose own client reaches no provider."""
    eng = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    with Session(eng) as session:
        session.add(
            BillingCustomerModel(username=USER, stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    ledger = BudgetService(engine=eng)
    budget = ledger.create(USER, 20, idempotency_key="fixture")
    made = ModelGateway(BudgetRuntime(ledger, username=USER, budget_id=budget.id, generation=0, phase="setup"))
    yield made
    made.close()
    eng.dispose()


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the test as the desktop app."""
    monkeypatch.setattr(settings, "local_mode", True)


def _resolve(monkeypatch: pytest.MonkeyPatch, *addresses: str, host: str = HOST) -> list[str]:
    """Make ``host`` resolve to ``addresses``, one per lookup, and record its lookups.

    Args:
        monkeypatch: The test's patcher.
        *addresses: The address of each lookup; the last one repeats.
        host: The hostname to answer for.

    Returns:
        The list that gets the host at each lookup.
    """
    real = socket.getaddrinfo
    lookups: list[str] = []

    def resolve(name: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        """Answer for the test host, and let address literals through."""
        if name != host:
            return real(name, port, *args, **kwargs)
        lookups.append(name)
        address = addresses[min(len(lookups), len(addresses)) - 1]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return lookups


def _loop_client(base: str, secret: str = SECRET) -> LeaseModelClient:
    """Return the loop host's client for a custom endpoint.

    Args:
        base: The endpoint.
        secret: The saved key.

    Returns:
        The client.
    """
    return LeaseModelClient(
        {"name": "openai/my-model", "token_source": "byok", "extra": {"api_key": secret, "api_base": base}},
        payload_token_source=None,
        managed_key="",
    )


def _register(gateway: ModelGateway, base: str, secret: str = SECRET) -> dict[str, Any]:
    """Register a custom endpoint route at the gateway.

    Args:
        gateway: The gateway under test.
        base: The endpoint.
        secret: The saved key.

    Returns:
        The guest route.
    """
    return gateway.register(
        model="openai/my-model",
        api_key=secret,
        role="task",
        policy=ChargePolicy("byok_model"),
        upstream=resolve_upstream({"name": "openai/my-model", "base_url": base}),
    )


def _refusals(vault: ProviderKeyVault, gateway: ModelGateway, base: str) -> dict[str, bool]:
    """Try an endpoint at every place that opens one, with no dial.

    Args:
        vault: The vault under test.
        gateway: The gateway under test.
        base: The endpoint.

    Returns:
        For each place, whether it refused the endpoint.
    """
    dialed: list[str] = []

    def answer(self: Any, request: httpx.Request) -> httpx.Response:
        """Record the dial and answer 200."""
        dialed.append(str(request.url))
        return httpx.Response(200, json={"data": []})

    refused: dict[str, bool] = {}
    with patch("core.billing.mcp_broker._PinnedTransport.handle_request", answer):
        try:
            vault._prepare_secret("custom", SECRET, base)
            code = None
        except DomainError as error:
            code = error.code
        assert code in {None, "billing.byok_invalid_endpoint"}
        refused["save"] = code is not None
        assert bool(dialed) is not refused["save"]
        refused["probe"] = vault._probe("custom", SECRET, base) == STATUS_INVALID
    try:
        _loop_client(base).close()
        refused["loop"] = False
    except ValueError:
        refused["loop"] = True
    try:
        _register(gateway, base)
        refused["gateway"] = False
    except UnpricedOperationError:
        refused["gateway"] = True
    refused["discover"] = _validate_discover_url(base)[2] is not None
    return refused


@pytest.mark.parametrize("address", PRIVATE_ADDRESSES)
def test_private_addresses_work_only_in_the_desktop_app(
    vault: ProviderKeyVault, gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """The hosted app refuses a private address at every place, and the desktop app accepts it."""
    _resolve(monkeypatch, address)
    base = f"https://{HOST}/v1"

    hosted = _refusals(vault, gateway, base)
    # Discovery always let loopback pass; that is older than this rule.
    loopback = address in {"127.0.0.1", "::1"}
    assert hosted == {"save": True, "probe": True, "loop": True, "gateway": True, "discover": not loopback}

    monkeypatch.setattr(settings, "local_mode", True)
    assert not any(_refusals(vault, gateway, base).values())


def test_plain_http_works_only_in_the_desktop_app(
    vault: ProviderKeyVault, gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hosted app refuses plain HTTP also for a public address, and the desktop app accepts it."""
    _resolve(monkeypatch, "8.8.8.8")
    base = f"http://{HOST}/v1"

    hosted = _refusals(vault, gateway, base)
    # Discovery always read plain HTTP listings; that is older than this rule.
    assert hosted == {"save": True, "probe": True, "loop": True, "gateway": True, "discover": False}

    monkeypatch.setattr(settings, "local_mode", True)
    assert not any(_refusals(vault, gateway, base).values())


@pytest.mark.parametrize("host", ["api.openai.com", "API.OpenAI.com.", "api.together.xyz"])
def test_plain_http_to_a_known_provider_is_refused_in_the_desktop_app(
    vault: ProviderKeyVault, gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, local: None, host: str
) -> None:
    """A wrong scheme must not send a real provider key in clear text."""
    _resolve(monkeypatch, "8.8.8.8")
    refused = _refusals(vault, gateway, f"http://{host}/v1")
    assert all(refused[place] for place in ("save", "probe", "loop", "gateway"))
    assert not any(_refusals(vault, gateway, f"https://{host}/v1").values())


@pytest.mark.parametrize("local_mode", [False, True])
@pytest.mark.parametrize("address", METADATA_ADDRESSES)
def test_metadata_addresses_are_refused_in_both_modes(
    vault: ProviderKeyVault, gateway: ModelGateway, monkeypatch: pytest.MonkeyPatch, address: str, local_mode: bool
) -> None:
    """No mode opens a cloud metadata address, also not as an IPv4 address inside IPv6."""
    monkeypatch.setattr(settings, "local_mode", local_mode)
    _resolve(monkeypatch, address)
    assert all(_refusals(vault, gateway, f"https://{HOST}/v1").values())


@pytest.mark.parametrize(
    "host", ["169.254.169.254", "[fd00:ec2::254]", "[::ffff:169.254.169.254]", "[64:ff9b::169.254.169.254]"]
)
def test_metadata_address_literals_are_refused_in_the_desktop_app(
    vault: ProviderKeyVault, gateway: ModelGateway, local: None, host: str
) -> None:
    """A metadata address typed as the host is refused too, over plain HTTP."""
    assert all(_refusals(vault, gateway, f"http://{host}/v1").values())


@pytest.mark.parametrize("local_mode", [False, True])
@pytest.mark.parametrize(
    "base", ["ftp://a.test/v1", "https://u:p@a.test/v1", "https://a.test/v1?k=1", "https://a.test/v1#f", "a.test/v1"]
)
def test_unsafe_endpoint_forms_are_refused_in_both_modes(
    monkeypatch: pytest.MonkeyPatch, base: str, local_mode: bool
) -> None:
    """The desktop app relaxes only the scheme, not the other endpoint rules."""
    monkeypatch.setattr(settings, "local_mode", local_mode)
    with pytest.raises(ValueError, match="without credentials"):
        validate_custom_base(base)


def test_each_dial_uses_the_checked_address(
    vault: ProviderKeyVault,
    gateway: ModelGateway,
    local: None,
    model_server: Callable[[], ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe, the gateway and the loop host look the name up once and dial that address."""
    server = model_server()
    base = f"http://{HOST}:{server.port}/v1"
    expected_host = f"{HOST}:{server.port}"
    body = {"model": "my-model", "messages": MESSAGES, "max_tokens": 10}

    def by_gateway() -> None:
        """Send one chat call through the gateway."""
        route = _register(gateway, base)
        assert gateway._routes[route["token"]].dispatch("/chat/completions", body).status == 200

    def by_loop() -> None:
        """Send one chat call through the loop host."""
        client = _loop_client(base)
        assert client(MESSAGES, None).text == "OK"
        client.close()

    def by_probe() -> None:
        """Probe the endpoint through the vault."""
        assert vault._probe("custom", SECRET, base) == STATUS_VERIFIED

    for call in (by_gateway, by_loop, by_probe):
        with monkeypatch.context() as patcher:
            # A second lookup would get an address that no server answers on.
            lookups = _resolve(patcher, "127.0.0.1", "192.0.2.1")
            server.requests.clear()
            call()
            assert lookups == [HOST]
            assert [(host, auth) for _, host, auth in server.requests] == [(expected_host, f"Bearer {SECRET}")]


def test_a_redirect_never_takes_the_key_to_another_host(
    vault: ProviderKeyVault, gateway: ModelGateway, local: None, model_server: Callable[[], ModelServer]
) -> None:
    """No place follows a redirect, so the second server gets no request."""
    first, second = model_server(), model_server()
    first.redirect_to = f"http://127.0.0.1:{second.port}/v1/models"
    base = f"http://127.0.0.1:{first.port}/v1"

    assert vault._probe("custom", SECRET, base) != STATUS_VERIFIED
    assert discover_models_at_endpoint(base, SECRET).models == []
    route = _register(gateway, base)
    result = gateway._routes[route["token"]].dispatch(
        "/chat/completions", {"model": "my-model", "messages": MESSAGES, "max_tokens": 10}
    )
    assert result.status != 200
    client = _loop_client(base)
    with pytest.raises(Exception) as error:
        client(MESSAGES, None)
    client.close()

    assert SECRET not in str(error.value)
    assert len(first.requests) >= 4
    assert second.requests == []


def test_discovery_reports_a_redirect_as_its_status(model_server: Callable[[], ModelServer]) -> None:
    """A redirect answer comes back as an HTTP error, not as a followed request."""
    server = model_server()
    server.redirect_to = "http://127.0.0.1:1/models"
    with pytest.raises(urllib.error.HTTPError) as error:
        _open_pinned(f"http://{HOST}:{server.port}/models", {"Authorization": "Bearer x"}, "127.0.0.1", 5)
    error.value.close()
    assert error.value.code == 307


def test_a_local_server_needs_no_key(
    vault: ProviderKeyVault, engine: Engine, local: None, model_server: Callable[[], ModelServer]
) -> None:
    """The desktop app saves a local server without a key and shows that it has none."""
    server = model_server()
    view = vault.add_key(USER, "custom", "  ", api_base=f"http://localhost:{server.port}/v1")
    assert (view.last4, view.status, view.api_base) == ("", STATUS_VERIFIED, f"http://127.0.0.1:{server.port}/v1")
    assert view.shown_length == 0
    assert server.requests[0][2] is None


@pytest.mark.parametrize(("secret", "header"), [(SECRET, f"Bearer {SECRET}"), (NO_KEY, None)])
def test_an_entry_without_a_key_sends_no_authorization_header(
    vault: ProviderKeyVault,
    gateway: ModelGateway,
    local: None,
    model_server: Callable[[], ModelServer],
    monkeypatch: pytest.MonkeyPatch,
    secret: str,
    header: str | None,
) -> None:
    """Every path sends a saved key as before, and sends no header at all when there is none."""
    # LiteLLM reads this key when it gets none.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-of-the-environment")
    server = model_server()
    base = f"http://127.0.0.1:{server.port}/v1"
    lm = build_language_model(
        ModelConfig(name="openai/my-model", base_url=base, extra={"api_key": secret, "extra_headers": {"X-Test": "1"}})
    )
    client = _loop_client(base, secret)
    route = gateway._routes[_register(gateway, base, secret)["token"]]
    body = {"model": "my-model", "messages": MESSAGES, "max_tokens": 10}
    calls: dict[str, Callable[[], object]] = {
        "probe": lambda: vault._probe("custom", secret, base),
        "discovery": lambda: discover_models_at_endpoint(base, secret),
        "gateway": lambda: route.dispatch("/chat/completions", body),
        "loop": lambda: client(MESSAGES, None),
        "language model": lambda: lm(f"sync {server.port}"),
        "async language model": lambda: asyncio.run(lm.acall(f"async {server.port}")),
    }

    sent = {}
    for name, call in calls.items():
        server.requests.clear()
        call()
        sent[name] = [authorization for _, _, authorization in server.requests]
    client.close()

    assert sent == {name: [header] for name in calls}


def test_the_hosted_app_refuses_an_empty_key(vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted app stores no custom endpoint without a key."""
    _resolve(monkeypatch, "8.8.8.8")
    with pytest.raises(DomainError) as error:
        vault.add_key(USER, "custom", "", api_base=f"https://{HOST}/v1")
    assert error.value.code == "billing.byok_empty_secret"
    assert vault.list_keys(USER).keys == []


@pytest.mark.parametrize(
    ("provider", "base"),
    [(slug, None) for slug in UPSTREAMS]
    + [("openai", "http://127.0.0.1:9/v1")]
    + [("custom", upstream.base_url) for upstream in UPSTREAMS.values()]
    + [("custom", "https://API.openai.com/other"), ("custom", "https://api.openai.com./v1")]
    + [("custom", "https://api.together.xyz/v1"), ("custom", "https://api.cohere.com/compatibility/v1")],
)
def test_a_hosted_provider_never_gets_the_no_key_value(
    vault: ProviderKeyVault, local: None, provider: str, base: str | None
) -> None:
    """A known provider needs a real key, also when its address is given as a custom endpoint."""
    with (
        patch.object(ProviderKeyVault, "_probe", side_effect=AssertionError("the endpoint got a call")),
        pytest.raises(DomainError) as error,
    ):
        vault.add_key(USER, provider, "", api_base=base)
    assert error.value.code == "billing.byok_empty_secret"
    assert vault.list_keys(USER).keys == []


def test_hosted_provider_hosts() -> None:
    """A known provider's host counts with any path, and a local host does not."""
    assert is_hosted_provider_base("https://api.openai.com/anything")
    assert not is_hosted_provider_base("http://127.0.0.1:11434/v1")
    assert not is_hosted_provider_base("https://api.openai.com.example.test/v1")


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("http://localhost:11434/v1", "http://127.0.0.1:11434/v1"),
        ("HTTP://LocalHost/v1", "HTTP://127.0.0.1/v1"),
        ("http://localhost", "http://127.0.0.1"),
        ("https://localhost:8443/v1", "https://localhost:8443/v1"),
        ("http://localhost.example.test/v1", "http://localhost.example.test/v1"),
        ("http://127.0.0.1:11434/localhost", "http://127.0.0.1:11434/localhost"),
        ("http://192.168.1.20:8000/v1", "http://192.168.1.20:8000/v1"),
    ],
)
def test_dialable_base_replaces_only_a_plain_localhost(base: str, expected: str) -> None:
    """Only a plain HTTP ``localhost`` host changes; HTTPS keeps the name for its certificate."""
    assert _dialable_base(base) == expected


@pytest.mark.parametrize(
    ("length", "shown"), [(1, 0), (15, 0), (16, 16), (31, 16), (32, 32), (47, 32), (48, 32), (164, 32), (4000, 32)]
)
def test_shown_length_is_rounded_and_capped(length: int, shown: int) -> None:
    """The shown length is a full block and at most the cap, so it never gives the exact length."""
    token = Fernet(Fernet.generate_key()).encrypt(b"k" * length)
    assert key_shown_length(token) == shown
    assert shown <= KEY_SHOWN_MAX


def test_shown_length_of_a_damaged_token_is_zero() -> None:
    """A stored value that is too short to be a token gives no length and no error."""
    assert key_shown_length(b"") == 0
    assert key_shown_length(b"broken") == 0


def test_last4_of_a_server_without_a_key_is_empty() -> None:
    """The placeholder value never shows as if it were a key."""
    assert key_last4(NO_KEY) == ""
    assert key_last4("abc") == "····"
    assert key_last4("sk-1234") == "1234"


@pytest.mark.parametrize("secret", ["sk-מפתח-סודי", "sk-“quoted”", "sk-line\nbreak-4242", "sk-tab\there-4242"])
@pytest.mark.parametrize("base", [None, f"https://{HOST}/v1"])
def test_a_key_that_no_header_can_carry_is_rejected(
    vault: ProviderKeyVault,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    secret: str,
    base: str | None,
) -> None:
    """Such a key gets the normal rejection, and its text appears in no error or log."""
    _resolve(monkeypatch, "8.8.8.8")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(DomainError) as error:
        vault.add_key(USER, "custom" if base else "openai", secret, api_base=base)
    assert error.value.code == "billing.byok_key_rejected"
    assert secret not in f"{error.value.detail}{caplog.text}"
    found = discover_models_at_endpoint(f"https://{HOST}/v1", secret)
    assert found.models == []
    assert found.error == "The API key has characters that an HTTP header cannot carry"
    assert vault.list_keys(USER).keys == []


def test_no_key_text_in_responses_or_logs(
    vault: ProviderKeyVault,
    engine: Engine,
    local: None,
    model_server: Callable[[], ModelServer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The API answers show the last four characters and the rounded length only."""
    server = model_server()
    caplog.set_level(logging.DEBUG)
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=USER, role="user", groups=())

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Any, exc: DomainError) -> JSONResponse:
        """Answer a domain error in the app's own shape."""
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})

    client = TestClient(app)
    body = {"provider": "custom", "secret": SECRET, "api_base": f"http://127.0.0.1:{server.port}/v1"}
    added = client.post("/billing/byok/keys", json=body)
    assert added.status_code == 201
    assert (added.json()["last4"], added.json()["shown_length"]) == (SECRET[-4:], 16)

    refused = [
        client.post("/billing/byok/keys", json={**body, "api_base": "http://169.254.169.254/v1"}),
        client.post("/billing/byok/keys", json={**body, "api_base": "ftp://a.test/v1"}),
        client.post("/billing/byok/keys", json={**body, "secret": f"{SECRET}é"}),
    ]
    assert [answer.status_code for answer in refused] == [400, 400, 400]
    listed = client.get("/billing/byok/keys")
    shown = "".join(answer.text for answer in [added, listed, *refused]) + caplog.text
    assert SECRET[:-4] not in shown


def test_runs_and_the_catalog_use_only_the_first_custom_endpoint(
    vault: ProviderKeyVault, local: None, model_server: Callable[[], ModelServer]
) -> None:
    """Two endpoints saved as ``custom`` are both listed, but only the first one serves models.

    The vault gives runs one key for each provider slug, and every custom
    endpoint has the same slug. The second one works after the first is off.
    """
    first, second = model_server(), model_server()
    bases = [f"http://127.0.0.1:{server.port}/v1" for server in (first, second)]
    views = [vault.add_key(USER, "custom", SECRET, api_base=base) for base in bases]
    assert [view.api_base for view in vault.list_keys(USER).keys] == bases

    def used() -> tuple[list[str], str]:
        """Return the catalog's models and the endpoint that a run gets."""
        _invalidate_byok_user_catalog()
        with patch(
            "core.api.routers.billing.get_byok_catalog_cached",
            return_value=ModelCatalogResponse(providers=[], models=[]),
        ):
            models = [model.label for model in byok_catalog_for_user(vault, USER).models]
        payload = {
            "model_config": {"name": "openai/my-model", "token_source": "byok", "byok_provider": "custom"},
        }
        inject_byok_connections(payload, username=USER, vault=vault)
        return models, payload["model_config"]["base_url"]

    assert used() == ([f"model-{first.port}"], bases[0])
    vault.update_key(USER, views[0].id, disabled=True)
    assert used() == ([f"model-{second.port}"], bases[1])
    _invalidate_byok_user_catalog()
