"""Tests for the caller-scoped model data-privacy preference endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...storage.models import Base, BillingProviderKeyModel, ModelPrivacyPreferenceModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.model_privacy import create_model_privacy_router

_USER = "oauth-user@example.com"


def _harness() -> tuple[TestClient, object]:
    """Build an authenticated preference client over an in-memory database.

    Returns:
        Client and shared SQLAlchemy engine.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(create_model_privacy_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    return TestClient(app), engine


def test_new_identity_reads_deny_without_creating_data() -> None:
    """Default to the privacy-preserving setting before the caller chooses one."""
    client, engine = _harness()
    response = client.get("/account/model-privacy")
    assert response.status_code == 200
    assert response.json() == {"data_policy": "deny"}
    with Session(engine) as session:
        assert session.get(ModelPrivacyPreferenceModel, _USER) is None


def test_put_persists_and_rejects_unknown_values() -> None:
    """Store a known setting and refuse anything outside the three OpenRouter modes."""
    client, engine = _harness()
    assert client.put("/account/model-privacy", json={"data_policy": "zdr"}).json() == {"data_policy": "zdr"}
    assert client.get("/account/model-privacy").json() == {"data_policy": "zdr"}
    assert client.put("/account/model-privacy", json={"data_policy": "train"}).status_code == 422
    with Session(engine) as session:
        assert session.get(ModelPrivacyPreferenceModel, _USER).data_policy == "zdr"


def _key(engine: object, **flags: object) -> str:
    """Store one OpenAI key for the caller, with no secret probe.

    Args:
        engine: The test database.
        **flags: Column values for the key.

    Returns:
        The new key id.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        row = BillingProviderKeyModel(
            username=_USER,
            provider="openai",
            secret_ciphertext=b"x",
            last4="1111",
            status="verified",
            created_at=now,
            updated_at=now,
            **flags,
        )
        session.add(row)
        session.commit()
        return row.id


def test_byok_routing_reads_and_sets_the_account_switch() -> None:
    """The BYOK only switch starts off, and a put stores it (SKY-960)."""
    client, engine = _harness()
    key_id = _key(engine, is_fallback=True)
    body = client.get("/account/byok-routing").json()
    assert body == {
        "byok_only": False,
        "keys": [{"id": key_id, "mode": "prefer", "is_fallback": True, "allowed_models": None}],
    }
    assert client.put("/account/byok-routing", json={"byok_only": True}).json()["byok_only"] is True
    assert client.get("/account/byok-routing").json()["byok_only"] is True
    with Session(engine) as session:
        assert session.get(ModelPrivacyPreferenceModel, _USER).data_policy == "deny"
    assert client.get("/account/model-privacy").json() == {"data_policy": "deny"}


def test_byok_routing_sets_a_key_mode_fallback_and_models() -> None:
    """A patch maps the mode to the key flags, and an explicit null lets the key serve every model."""
    client, engine = _harness()
    key_id = _key(engine)
    url = f"/billing/byok/keys/{key_id}/routing"
    response = client.patch(url, json={"mode": "exclusive", "allowed_models": [" openai/gpt-4o ", "openai/o3"]})
    assert response.status_code == 200
    assert response.json() == {
        "id": key_id,
        "mode": "exclusive",
        "is_fallback": False,
        "allowed_models": ["openai/gpt-4o", "openai/o3"],
    }
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert (row.is_required, row.is_byok_only, row.is_exclusive) == (False, False, True)
    assert client.patch(url, json={"mode": "required"}).json()["allowed_models"] == ["openai/gpt-4o", "openai/o3"]
    assert client.patch(url, json={"allowed_models": None}).json()["allowed_models"] is None
    assert client.patch(url, json={"mode": "prefer", "is_fallback": True}).json()["is_fallback"] is True


def test_byok_routing_refuses_bad_changes() -> None:
    """A fallback key cannot be BYOK only or exclusive, and the models list has limits."""
    client, engine = _harness()
    key_id = _key(engine, is_fallback=True)
    url = f"/billing/byok/keys/{key_id}/routing"
    assert client.patch(url, json={"mode": "byok_only"}).status_code == 422
    assert client.patch(url, json={"mode": "exclusive"}).status_code == 422
    for bad in ([], [" "], ["/"], [f"m{i}" for i in range(101)], ["x" * 256]):
        assert client.patch(url, json={"allowed_models": bad}).status_code == 422
    assert client.patch(url, json={"mode": "other"}).status_code == 422
    assert client.patch("/billing/byok/keys/missing/routing", json={"mode": "prefer"}).status_code == 404
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert (row.is_byok_only, row.allowed_models) == (False, None)
