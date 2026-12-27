"""Tests for the provider key routes that a phone may call (SKY-1735).

The tests run the real app over in-memory SQLite. A fake stands in for each
provider call. Every secret here is a fake test key.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from ...billing import byok_vault
from ...billing.byok_vault import ProviderKeyVault, SyncedKey
from ...config import settings
from ...storage.models import BillingProviderKeyModel, UserModel
from ..phone_auth import PHONE_ROUTES
from ..remote_mcp_routes import session_token
from ..routers import billing
from .test_desktop_link import _bearer, _code
from .test_phone_auth import ALICE, FORMS, REFUSED, _calls, _headers, _mac, full_app, mailbox, walk

__all__ = ["full_app", "mailbox", "walk"]

BOB = "bob@example.test"
MARKER = "sk-test-marker-only-0001"
KEYS = "/billing/byok/keys"
CLOSED = [
    ("PUT", KEYS),
    ("PATCH", f"{KEYS}/{{key_id}}"),
    ("POST", f"{KEYS}/reorder"),
    ("PATCH", f"{KEYS}/{{key_id}}/routing"),
    ("GET", "/account/byok-routing"),
    ("POST", "/billing/byok/openrouter/oauth/start"),
    ("GET", "/billing/byok/openrouter/oauth/callback"),
    ("POST", "/billing/byok/openrouter/oauth/finish"),
    ("GET", "/desktop/v1/byok-keys"),
    ("POST", "/billing/checkout"),
    ("POST", "/billing/embedded-checkout"),
    ("POST", "/billing/portal"),
    ("GET", "/billing/profile"),
    ("PATCH", "/billing/payment-methods/{payment_method_id}"),
    ("DELETE", "/billing/payment-methods/{payment_method_id}"),
    ("GET", "/settings/api-token"),
    ("POST", "/settings/api-token"),
    ("DELETE", "/settings/api-token"),
]


class _Provider:
    """Stand in for every provider: keep each probe and answer with one status."""

    def __init__(self) -> None:
        """Start with a provider that accepts each key."""
        self.status: int | None = 200
        self.urls: list[str] = []

    def get(self, url: str, **_: Any) -> SimpleNamespace:
        """Answer one probe, or fail as an unreachable provider does.

        Args:
            url: The address that the probe calls.
            **_: The headers and the timeout.

        Returns:
            The part of an answer that the probe reads.

        Raises:
            httpx.ConnectError: When ``status`` is ``None``.
        """
        self.urls.append(url)
        if self.status is None:
            raise httpx.ConnectError("unreachable")
        return SimpleNamespace(status_code=self.status, is_success=self.status == 200)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    """Put the fake in place of each provider call that a key route makes.

    Args:
        monkeypatch: Restores the real calls after the test.

    Returns:
        The fake provider.
    """
    fake = _Provider()
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(byok_vault.httpx, "get", fake.get)
    monkeypatch.setattr(billing, "probe_byok_provider_models", lambda prefix, secret: None)
    return fake


@pytest.fixture
def server(walk: Any, provider: _Provider) -> tuple[TestClient, dict[str, Any], Engine]:
    """Prepare a database with no key and a second person.

    Args:
        walk: The client of the real app and the token pair of a phone.
        provider: The fake provider, so that no key route makes a live call.

    Returns:
        The client, the token pair of the phone and the database.
    """
    client, pair = walk
    engine = client.app.state.job_store.engine
    with Session(engine) as session, session.begin():
        session.execute(delete(BillingProviderKeyModel))
        if session.get(UserModel, BOB) is None:
            session.add(UserModel(email=BOB, name="Bob Example", password_hash="x"))
    billing._invalidate_byok_user_catalog()
    return client, pair, engine


def _add(client: TestClient, headers: dict[str, str], **extra: Any) -> Any:
    """Send the add request of the phone.

    Args:
        client: Client of the real app.
        headers: The bearer header of the caller.
        **extra: More fields, or other values for the normal ones.

    Returns:
        The answer of the add route.
    """
    return client.post(KEYS, headers=headers, json={"provider": "openai", "secret": MARKER, "label": "Work"} | extra)


def _rows(engine: Engine) -> list[BillingProviderKeyModel]:
    """Return each stored key row, also a deleted one.

    Args:
        engine: The database of the app.

    Returns:
        The rows of every account.
    """
    with Session(engine, expire_on_commit=False) as session:
        return list(session.scalars(select(BillingProviderKeyModel)))


def _store(engine: Engine, username: str, api_base: str | None = None) -> str:
    """Store a verified key for an account with no provider call.

    Args:
        engine: The database of the app.
        username: The account that gets the key.
        api_base: The custom endpoint of the key, when it has one.

    Returns:
        The id of the new key.
    """
    key = SyncedKey(
        id="",
        provider="openai",
        label="Stored",
        api_base=api_base,
        params={},
        secret=MARKER,
        status="verified",
        disabled=False,
    )
    vault = ProviderKeyVault(engine=engine)
    vault.store_synced_key(username, key, key_id=None, hosted_key_id="h", digest="d", hosted_account="a")
    return vault.list_keys(username).keys[-1].id


@pytest.mark.parametrize("form", FORMS)
def test_each_closed_route_refuses_a_phone(server: Any, provider: _Provider, form: str) -> None:
    """Replace, order, routing, the OpenRouter sign-in, payment, API tokens and plain keys stay closed."""
    client, pair, engine = server
    key_id = _store(engine, ALICE)
    live = {(method, path) for method, path, _ in _calls(client.app)}
    key_routes = {call for call in live if "byok" in call[1]} - PHONE_ROUTES
    assert live >= set(CLOSED)
    for method, path in sorted(key_routes | set(CLOSED)):
        response = client.request(
            method, path.replace("{key_id}", key_id), headers=_headers(form, pair), json={"provider": "openai"}
        )
        assert (response.status_code, _code(response)) == REFUSED, (method, path)
        assert MARKER not in response.text
    (row,) = _rows(engine)
    assert (row.label, row.deleted_at, provider.urls) == ("Stored", None, [])


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_adds_lists_tests_and_deletes_a_key(
    server: Any, provider: _Provider, caplog: pytest.LogCaptureFixture, form: str
) -> None:
    """Both token forms reach the five routes, and no answer or log line holds the key."""
    client, pair, engine = server
    headers = _headers(form, pair)
    caplog.set_level("DEBUG")
    added = _add(client, headers)
    assert added.status_code == 201, added.text
    key_id = added.json()["id"]
    assert (added.json()["last4"], added.json()["status"]) == (MARKER[-4:], "verified")
    listed = client.get(KEYS, headers=headers)
    assert [key["id"] for key in listed.json()["keys"]] == [key_id]
    # The chat of the phone asks also for the models of custom endpoints.
    models = client.get("/billing/byok/models", headers=headers, params={"chat": "true"})
    assert {model["byok_provider"] for model in models.json()["models"]} == {"openai"}
    tested = client.post(f"{KEYS}/{key_id}/verify", headers=headers)
    assert (tested.status_code, tested.json()["status"]) == (200, "verified")
    provider.status = 401
    failed = client.post(f"{KEYS}/{key_id}/verify", headers=headers)
    assert (failed.status_code, failed.json()["status"]) == (200, "invalid")
    deleted = client.delete(f"{KEYS}/{key_id}", headers=headers)
    assert (deleted.status_code, deleted.json()["keys"]) == (200, [])
    assert client.get("/billing/byok/models", headers=headers).json()["models"] == []
    (row,) = _rows(engine)
    assert row.secret_ciphertext == b""
    assert provider.urls == ["https://api.openai.com/v1/models"] * 3
    for response in (added, listed, models, tested, failed, deleted):
        assert MARKER not in response.text
        assert "ciphertext" not in response.text
    assert MARKER not in caplog.text


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize(
    "extra",
    [
        {"api_base": "https://models.example.test/v1"},
        {"api_base": None},
        {"params": {"timeout": 1}},
        {"disabled": True},
        {"is_required": True},
        {"sort_order": 0},
    ],
)
def test_an_add_with_a_closed_field_is_refused(
    server: Any, provider: _Provider, form: str, extra: dict[str, Any]
) -> None:
    """The add route does not take a custom endpoint, parameters or another setting from a phone."""
    client, pair, engine = server
    response = _add(client, _headers(form, pair), **extra)
    assert (response.status_code, _code(response)) == REFUSED
    assert MARKER not in response.text
    assert (_rows(engine), provider.urls) == ([], [])


def test_an_add_never_replaces_a_key(server: Any) -> None:
    """A second key of one provider goes after the first, which keeps its secret and its place."""
    client, pair, engine = server
    first = _store(engine, ALICE)
    before = {row.id: row.secret_ciphertext for row in _rows(engine)}
    added = _add(client, _headers("link", pair))
    assert added.status_code == 201
    rows = {row.id: row for row in _rows(engine)}
    assert (len(rows), rows[first].secret_ciphertext, rows[first].sort_order) == (2, before[first], 0)
    assert added.json()["sort_order"] == 1


@pytest.mark.parametrize(
    ("status", "answer"),
    [
        (401, (400, "billing.byok_key_rejected")),
        (500, (502, "billing.byok_key_unverifiable")),
        (None, (502, "billing.byok_key_unverifiable")),
    ],
)
def test_a_refused_key_leaves_no_row(
    server: Any, provider: _Provider, status: int | None, answer: tuple[int, str]
) -> None:
    """A key that the provider rejects or cannot check is not stored, and the error does not repeat it."""
    client, pair, engine = server
    provider.status = status
    response = _add(client, _headers("link", pair))
    assert (response.status_code, _code(response)) == answer
    assert MARKER not in response.text
    assert _rows(engine) == []


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"json": {"provider": "openai", "secret": [MARKER]}}, 422),
        ({"json": {"secret": MARKER}}, 422),
        ({"json": {"provider": "openai", "secret": MARKER, "label": "x" * 121}}, 422),
        ({"json": {"provider": "unknown", "secret": MARKER}}, 400),
        ({"json": [MARKER]}, 422),
        ({"content": f'{{"secret": "{MARKER}"', "headers": {"content-type": "application/json"}}, 422),
        ({"content": f'{{"secret": "{MARKER}"', "headers": {"content-type": "text/plain"}}, 422),
        ({"content": b"\xff" + MARKER.encode(), "headers": {"content-type": "text/plain"}}, 422),
        ({}, 422),
    ],
)
def test_a_bad_add_does_not_repeat_the_key(server: Any, provider: _Provider, body: dict[str, Any], status: int) -> None:
    """A malformed request gets the normal error of the route, without the key in it."""
    client, pair, engine = server
    headers = _headers("link", pair) | body.get("headers", {})
    response = client.post(KEYS, **(body | {"headers": headers}))
    assert response.status_code == status, response.text
    assert MARKER not in response.text
    assert (_rows(engine), provider.urls) == ([], [])


@pytest.mark.parametrize("form", FORMS)
def test_the_key_of_another_person_is_not_reachable(server: Any, provider: _Provider, form: str) -> None:
    """A phone neither sees, tests nor deletes a key of another account."""
    client, pair, engine = server
    headers = _headers(form, pair)
    key_id = _store(engine, BOB)
    tested = client.post(f"{KEYS}/{key_id}/verify", headers=headers)
    assert (tested.status_code, _code(tested)) == (404, "billing.byok_key_not_found")
    assert client.get(KEYS, headers=headers).json()["keys"] == []
    assert client.get("/billing/byok/models", headers=headers).json()["models"] == []
    # The delete route is idempotent for each client: an id that the account does not hold changes nothing.
    assert client.delete(f"{KEYS}/{key_id}", headers=headers).json()["keys"] == []
    (row,) = _rows(engine)
    assert (row.username, row.deleted_at, row.status, provider.urls) == (BOB, None, "verified", [])


@pytest.mark.parametrize("caller", ["mac", "mac session", "web"])
def test_the_mac_and_the_web_keep_every_field(server: Any, provider: _Provider, caller: str) -> None:
    """Another caller still adds a key with each field, and still replaces and orders keys."""
    client, _, engine = server
    if caller == "web":
        assert settings.backend_auth_secret is not None
        headers = _bearer(session_token(ALICE, settings.backend_auth_secret.get_secret_value()))
    else:
        headers = _headers("link" if caller == "mac" else "session", _mac(client, engine))
    base = "https://openrouter.ai/api/v1"
    added = _add(client, headers, provider="openrouter", api_base=base, params={"timeout": 1}, disabled=True)
    assert added.status_code == 201, added.text
    assert (added.json()["api_base"], added.json()["disabled"]) == (base, True)
    assert _rows(engine)[0].params == {"timeout": 1}
    replaced = client.put(KEYS, headers=headers, json={"provider": "openrouter", "secret": "sk-test-other-0002"})
    assert (replaced.status_code, replaced.json()["id"]) == (200, added.json()["id"])
    order = client.post(f"{KEYS}/reorder", headers=headers, json={"ids": [added.json()["id"]]})
    assert order.status_code == 200


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_tests_and_deletes_a_custom_endpoint_key(
    server: Any, provider: _Provider, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """A key with a custom endpoint from another client keeps its endpoint when a phone tests it."""
    client, pair, engine = server
    headers = _headers(form, pair)
    base = "https://models.example.test/v1"
    monkeypatch.setattr(byok_vault, "_pinned_address", lambda *args, **kwargs: "8.8.8.8")
    monkeypatch.setattr(byok_vault.httpx.Client, "get", lambda self, url, **kwargs: provider.get(url))
    key_id = _store(engine, ALICE, api_base=base)
    (listed,) = client.get(KEYS, headers=headers).json()["keys"]
    assert (listed["id"], listed["api_base"]) == (key_id, base)
    tested = client.post(f"{KEYS}/{key_id}/verify", headers=headers)
    assert (tested.status_code, tested.json()["api_base"], provider.urls) == (200, base, [f"{base}/models"])
    assert MARKER not in tested.text
    assert client.delete(f"{KEYS}/{key_id}", headers=headers).json()["keys"] == []
