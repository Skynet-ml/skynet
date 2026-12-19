"""Tests for the id-addressed BYOK key endpoints (SKY-958).

Runs the billing router against an in-memory SQLite engine with the vault's
verify probe patched at the :mod:`httpx` boundary. Covers many keys for one
provider, the add, patch, delete and reorder routes, the old
provider-addressed routes that old clients still call, and the run path that
uses the first enabled key. Every secret here is a fake test key.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from ...billing import byok_vault
from ...billing.byok_bridge import inject_byok_connections
from ...billing.byok_vault import ProviderKeyVault
from ...config import settings
from ...storage.models import Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.billing import create_billing_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())


@pytest.fixture
def engine() -> Iterator[Any]:
    """Yield an in-memory SQLite engine with the ORM tables created."""
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)


@pytest.fixture
def client(engine: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Mount the billing router authed as Alice, with a vault key and a passing probe."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode("ascii")))
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: _ALICE

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})

    ok = SimpleNamespace(status_code=200, is_success=True)
    # A custom endpoint is probed through a pinned client, so it needs its own stand-in.
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=ok),
        patch("core.billing.byok_vault.httpx.Client.get", return_value=ok),
    ):
        yield TestClient(app)


def _add(client: TestClient, secret: str, provider: str = "openai", **extra: Any) -> dict[str, Any]:
    """Add one key through the create route and return its masked view.

    Args:
        client: Test client with the billing router mounted.
        secret: Fake plaintext key.
        provider: Provider slug.
        **extra: More request fields, such as ``label`` or ``disabled``.

    Returns:
        The response body.
    """
    response = client.post("/billing/byok/keys", json={"provider": provider, "secret": secret, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def _listed(client: TestClient) -> list[dict[str, Any]]:
    """Return the caller's listed keys.

    Args:
        client: Test client with the billing router mounted.

    Returns:
        The listed keys, in key order.
    """
    response = client.get("/billing/byok/keys")
    assert response.status_code == 200
    return response.json()["keys"]


def _run_secret(engine: Any, provider: str = "openai") -> str | None:
    """Return the secret the run path injects for a BYOK model of a provider.

    Args:
        engine: The test engine.
        provider: Provider slug of the model.

    Returns:
        The injected ``api_key``.
    """
    payload = {"model_config": {"name": f"{provider}/gpt-4o", "token_source": "byok", "byok_provider": provider}}
    inject_byok_connections(payload, username=_ALICE.username, vault=ProviderKeyVault(engine=engine))
    return payload["model_config"]["extra"]["api_key"]


def test_two_keys_for_one_provider_are_saved_listed_and_reordered(client: TestClient, engine: Any) -> None:
    """Two keys for one provider are both listed, and a reorder changes the key runs use."""
    first = _add(client, "sk-test-aaaa1111", label="work")
    second = _add(client, "sk-test-bbbb2222")
    keys = _listed(client)
    assert [key["id"] for key in keys] == [first["id"], second["id"]]
    assert [(key["sort_order"], key["disabled"]) for key in keys] == [(0, False), (1, False)]
    assert keys[0]["label"] == "work"
    assert all("secret" not in key for key in keys)
    assert _run_secret(engine) == "sk-test-aaaa1111"

    response = client.post("/billing/byok/keys/reorder", json={"ids": [second["id"], first["id"]]})
    assert response.status_code == 200
    assert [key["id"] for key in response.json()["keys"]] == [second["id"], first["id"]]
    assert [key["id"] for key in _listed(client)] == [second["id"], first["id"]]
    assert _run_secret(engine) == "sk-test-bbbb2222"


def test_disabled_key_is_never_used(client: TestClient, engine: Any) -> None:
    """A patch turns a key off: it stays listed, and runs use the next enabled key."""
    first = _add(client, "sk-test-aaaa1111")
    _add(client, "sk-test-bbbb2222")
    response = client.patch(f"/billing/byok/keys/{first['id']}", json={"disabled": True})
    assert response.status_code == 200
    assert response.json()["disabled"] is True
    assert [key["disabled"] for key in _listed(client)] == [True, False]
    assert _run_secret(engine) == "sk-test-bbbb2222"


def test_added_disabled_key_is_never_used(client: TestClient, engine: Any) -> None:
    """A key added turned off is skipped even when it is first."""
    _add(client, "sk-test-aaaa1111", disabled=True)
    _add(client, "sk-test-bbbb2222")
    assert _run_secret(engine) == "sk-test-bbbb2222"


def test_deleted_key_is_never_listed(client: TestClient, engine: Any) -> None:
    """Delete by id removes only that key, and a second delete is a no-op."""
    first = _add(client, "sk-test-aaaa1111")
    second = _add(client, "sk-test-bbbb2222")
    response = client.delete(f"/billing/byok/keys/{first['id']}")
    assert response.status_code == 200
    assert [key["id"] for key in response.json()["keys"]] == [second["id"]]
    assert client.delete(f"/billing/byok/keys/{first['id']}").status_code == 200
    assert [key["id"] for key in _listed(client)] == [second["id"]]
    assert _run_secret(engine) == "sk-test-bbbb2222"
    assert client.patch(f"/billing/byok/keys/{first['id']}", json={"label": "x"}).status_code == 404


def test_patch_renames_and_rotates_a_key(client: TestClient) -> None:
    """A patch sets and clears the label, and a new secret changes the masked tail."""
    key = _add(client, "sk-test-aaaa1111")
    renamed = client.patch(f"/billing/byok/keys/{key['id']}", json={"label": "backup"}).json()
    assert renamed["label"] == "backup"
    cleared = client.patch(f"/billing/byok/keys/{key['id']}", json={"label": ""}).json()
    assert cleared["label"] is None
    rotated = client.patch(f"/billing/byok/keys/{key['id']}", json={"secret": "sk-test-cccc3333"}).json()
    assert (rotated["id"], rotated["last4"], rotated["status"]) == (key["id"], "3333", "verified")


def test_patch_rejects_endpoint_without_secret(client: TestClient) -> None:
    """A new endpoint without a new secret is refused."""
    key = _add(client, "sk-test-aaaa1111")
    response = client.patch(f"/billing/byok/keys/{key['id']}", json={"api_base": "https://llm.example.com/v1"})
    assert response.status_code == 400
    assert response.json()["code"] == "billing.byok_endpoint_needs_secret"


def test_unknown_ids_are_not_found(client: TestClient) -> None:
    """Patch, verify and reorder answer 404 for an id the caller does not own."""
    _add(client, "sk-test-aaaa1111")
    assert client.patch("/billing/byok/keys/nope", json={"disabled": True}).status_code == 404
    assert client.post("/billing/byok/keys/nope/verify").status_code == 404
    response = client.post("/billing/byok/keys/reorder", json={"ids": ["nope"]})
    assert response.status_code == 404
    assert response.json()["code"] == "billing.byok_key_not_found"


def test_verify_by_id_checks_that_key(client: TestClient) -> None:
    """Verify by id re-probes the addressed key, not the provider's first key."""
    _add(client, "sk-test-aaaa1111")
    second = _add(client, "sk-test-bbbb2222")
    response = client.post(f"/billing/byok/keys/{second['id']}/verify")
    assert response.status_code == 200
    assert response.json()["id"] == second["id"]


def test_old_provider_routes_act_on_first_active_key(client: TestClient) -> None:
    """Old clients: PUT rotates, and verify and delete by provider hit the first active key."""
    saved = client.put("/billing/byok/keys", json={"provider": "openai", "secret": "sk-test-aaaa1111"}).json()
    rotated = client.put("/billing/byok/keys", json={"provider": "openai", "secret": "sk-test-bbbb2222"}).json()
    assert rotated["id"] == saved["id"]
    assert [key["last4"] for key in _listed(client)] == ["2222"]

    second = _add(client, "sk-test-cccc3333")
    client.patch(f"/billing/byok/keys/{saved['id']}", json={"disabled": True})
    verified = client.post("/billing/byok/keys/openai/verify")
    assert verified.status_code == 200
    assert verified.json()["id"] == second["id"]
    remaining = client.delete("/billing/byok/keys/openai").json()["keys"]
    assert [key["id"] for key in remaining] == [saved["id"]]


def test_catalog_lists_one_entry_per_provider(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """With two keys for one provider, the BYOK catalog reads only the key runs use."""
    _add(client, "sk-test-aaaa1111")
    _add(client, "sk-test-bbbb2222")
    seen: list[str] = []

    def fake_index(view: Any, resolved: Any) -> None:
        """Record the secret each catalog listing would use.

        Args:
            view: Masked key view.
            resolved: Decrypted connection.
        """
        seen.append(resolved.secret)

    monkeypatch.setattr("core.api.routers.billing._live_model_index", fake_index)
    assert client.get("/billing/byok/models").status_code == 200
    assert seen == ["sk-test-aaaa1111"]


def test_another_accounts_key_id_is_not_found(client: TestClient) -> None:
    """Patch, verify and delete by another account's key id never touch that key."""
    alice_key = _add(client, "sk-test-aaaa1111")
    client.app.dependency_overrides[get_authenticated_user] = lambda: _BOB
    assert client.patch(f"/billing/byok/keys/{alice_key['id']}", json={"disabled": True}).status_code == 404
    assert client.post(f"/billing/byok/keys/{alice_key['id']}/verify").status_code == 404
    assert client.delete(f"/billing/byok/keys/{alice_key['id']}").json()["keys"] == []
    assert client.post("/billing/byok/keys/reorder", json={"ids": [alice_key["id"]]}).status_code == 404
    client.app.dependency_overrides[get_authenticated_user] = lambda: _ALICE
    assert [(key["id"], key["disabled"]) for key in _listed(client)] == [(alice_key["id"], False)]


def test_values_longer_than_their_columns_are_rejected(client: TestClient) -> None:
    """A label, endpoint, provider or key id longer than its column is a 422, not a database error."""
    key = _add(client, "sk-test-aaaa1111")
    long_base = "https://llm.example.com/" + "v" * 240
    assert client.patch(f"/billing/byok/keys/{key['id']}", json={"label": "x" * 121}).status_code == 422
    assert (
        client.patch(f"/billing/byok/keys/{key['id']}", json={"secret": "sk-test-b", "api_base": long_base}).status_code
        == 422
    )
    new_key = {"provider": "openai", "secret": "sk-test-cccc3333"}
    assert client.post("/billing/byok/keys", json={**new_key, "label": "x" * 121}).status_code == 422
    assert client.post("/billing/byok/keys", json={**new_key, "api_base": long_base}).status_code == 422
    assert client.post("/billing/byok/keys", json={**new_key, "provider": "p" * 33}).status_code == 422
    assert client.put("/billing/byok/keys", json={**new_key, "label": "x" * 121}).status_code == 422
    assert client.post("/billing/byok/keys/reorder", json={"ids": ["i" * 33]}).status_code == 422


def test_adding_past_the_key_limit_is_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """An account at the key limit cannot add another key until it removes one."""
    monkeypatch.setattr(byok_vault, "MAX_KEYS_PER_ACCOUNT", 2)
    first = _add(client, "sk-test-aaaa1111")
    _add(client, "sk-test-bbbb2222")
    response = client.post("/billing/byok/keys", json={"provider": "openai", "secret": "sk-test-cccc3333"})
    assert response.status_code == 400
    assert response.json()["code"] == "billing.byok_too_many_keys"
    client.delete(f"/billing/byok/keys/{first['id']}")
    _add(client, "sk-test-cccc3333")


@pytest.mark.parametrize(
    ("probe_status", "status", "code"),
    [(401, 400, "billing.byok_key_rejected"), (500, 502, "billing.byok_key_unverifiable")],
)
def test_a_key_the_probe_does_not_verify_is_not_stored(
    client: TestClient, probe_status: int, status: int, code: str
) -> None:
    """Add and replace refuse a key the provider rejects or cannot check, and store nothing.

    Args:
        client: Test client with the billing router mounted.
        probe_status: The HTTP status the verify probe returns.
        status: The HTTP status the route must return.
        code: The error code the route must return.
    """
    kept = _add(client, "sk-test-aaaa1111")
    with patch(
        "core.billing.byok_vault.httpx.get",
        return_value=SimpleNamespace(status_code=probe_status, is_success=False),
    ):
        added = client.post("/billing/byok/keys", json={"provider": "openai", "secret": "sk-test-bbbb2222"})
        replaced = client.patch(f"/billing/byok/keys/{kept['id']}", json={"secret": "sk-test-cccc3333"})
    for response in (added, replaced):
        assert response.status_code == status, response.text
        assert response.json()["code"] == code
    assert [(key["id"], key["last4"], key["status"]) for key in _listed(client)] == [(kept["id"], "1111", "verified")]


def test_patch_secret_alone_keeps_the_custom_endpoint(client: TestClient) -> None:
    """A new secret with no ``api_base`` keeps the key's custom endpoint; an explicit null clears it."""
    key = _add(client, "sk-test-aaaa1111", provider="custom", api_base="https://host.example/v1")
    rotated = client.patch(f"/billing/byok/keys/{key['id']}", json={"secret": "sk-test-bbbb2222"})
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["api_base"] == "https://host.example/v1"
    openai_key = _add(client, "sk-test-cccc3333", api_base="https://llm.example.com/v1")
    cleared = client.patch(
        f"/billing/byok/keys/{openai_key['id']}", json={"secret": "sk-test-dddd4444", "api_base": None}
    )
    assert cleared.json()["api_base"] is None


def test_patch_without_secret_on_custom_endpoint_key(client: TestClient) -> None:
    """A rename or toggle of a key with a custom endpoint keeps the endpoint and needs no secret."""
    key = _add(client, "sk-test-aaaa1111", provider="custom", api_base="https://host.example/v1")
    response = client.patch(f"/billing/byok/keys/{key['id']}", json={"label": "main", "disabled": True})
    assert response.status_code == 200, response.text
    assert (response.json()["label"], response.json()["api_base"]) == ("main", "https://host.example/v1")


def test_patch_explicit_nulls(client: TestClient) -> None:
    """A null label removes the label, and a null endpoint without a secret is refused."""
    key = _add(client, "sk-test-aaaa1111", label="main")
    cleared = client.patch(f"/billing/byok/keys/{key['id']}", json={"label": None})
    assert cleared.json()["label"] is None
    response = client.patch(f"/billing/byok/keys/{key['id']}", json={"api_base": None})
    assert response.status_code == 400
    assert response.json()["code"] == "billing.byok_endpoint_needs_secret"
