"""Tests for the account-scoped BYOK model catalog.

The catalog must list only models the account's verified keys can actually
serve: a provider's static registry entries narrowed to its live ``/models``
listing, a custom endpoint's own discovery, and nothing at all for providers
the account holds no verified key for.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.model_catalog import CatalogModel, CatalogProvider, ModelCatalogResponse
from core.api.routers.billing import _invalidate_byok_user_catalog, byok_catalog_for_user, create_billing_router
from core.api.routers.models import DiscoverModelsResponse
from core.billing.byok_vault import ProviderKeyVault
from core.config import settings
from core.storage.models import Base, BillingProviderKeyModel

ALICE = "alice@example.com"


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Iterator[ProviderKeyVault]:
    """Yield a configured vault backed by an isolated in-memory database.

    Args:
        monkeypatch: Pytest helper used to configure the encryption key.

    Yields:
        A provider-key vault whose tables exist for the test.
    """
    _invalidate_byok_user_catalog()
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        settings,
        "byok_vault_key",
        SecretStr(Fernet.generate_key().decode("utf-8")),
    )
    yield ProviderKeyVault(engine=engine)
    Base.metadata.drop_all(engine)
    _invalidate_byok_user_catalog()


def _static_catalog() -> ModelCatalogResponse:
    """Return a two-provider stand-in for the bundled BYOK registry."""
    return ModelCatalogResponse(
        providers=[
            CatalogProvider(slug="openai", label="OpenAI"),
            CatalogProvider(slug="openrouter", label="OpenRouter"),
        ],
        models=[
            CatalogModel(
                value="openai/gpt-4o", label="gpt-4o", provider="openai", available=True, supports_thinking=True
            ),
            CatalogModel(
                value="openai/gpt-4.1", label="gpt-4.1", provider="openai", available=True, supports_thinking=True
            ),
            CatalogModel(
                value="openrouter/anthropic/claude-3-haiku",
                label="anthropic/claude-3-haiku",
                provider="openrouter",
                available=True,
                supports_thinking=True,
            ),
        ],
    )


def _save_verified(
    vault: ProviderKeyVault,
    provider: str,
    secret: str,
    *,
    label: str | None = None,
    api_base: str | None = None,
) -> None:
    """Save a key that verifies without touching the network.

    Args:
        vault: The vault that stores the key.
        provider: The provider slug.
        secret: The API key.
        label: Optional connection label.
        api_base: Optional custom endpoint URL.
    """
    with patch.object(ProviderKeyVault, "_probe", return_value="verified"):
        vault.save_key(ALICE, provider, secret, label=label, api_base=api_base)


def test_custom_catalog_fetches_models_with_stored_secret(vault: ProviderKeyVault) -> None:
    """A verified custom connection discovers models without exposing its key.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(
        vault,
        "custom",
        "private-secret",
        label="Private inference",
        api_base="https://inference.example/v1",
    )
    discovered = DiscoverModelsResponse(
        models=["private-chat", "openai/second-chat"],
        base_url="https://inference.example/v1",
    )
    with (
        patch(
            "core.api.routers.billing.get_byok_catalog_cached",
            return_value=ModelCatalogResponse(providers=[], models=[]),
        ),
        patch(
            "core.api.routers.billing.discover_models_at_endpoint",
            return_value=discovered,
        ) as discover,
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    discover.assert_called_once_with("https://inference.example/v1", "private-secret", limit=None)
    assert catalog.providers == []
    assert catalog.models == []
    assert "private-secret" not in catalog.model_dump_json()


def test_mac_app_catalog_keeps_custom_endpoint_models(vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app lists a custom endpoint's models next to the effort-rule rows; a non-thinker gets no ladder.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _save_verified(vault, "silk", "private-secret", label="Silk", api_base="https://inference.example/v1")
    _save_verified(vault, "openai", "sk-openai")
    discovered = DiscoverModelsResponse(models=["silk-large"], base_url="https://inference.example/v1")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.discover_models_at_endpoint", return_value=discovered),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    custom = [model for model in catalog.models if model.byok_provider == "silk"]
    assert [(m.value, m.reasoning_efforts, m.supports_thinking) for m in custom] == [
        ("silk::openai/silk-large", [], False)
    ]
    assert {m.value for m in catalog.models} - {"silk::openai/silk-large"} == {
        m.value for m in _static_catalog().models if m.provider == "openai"
    }
    [provider] = [p for p in catalog.providers if p.slug == "silk"]
    assert (provider.label, provider.default_base_url, provider.data_center) == (
        "Silk",
        "https://inference.example/v1",
        None,
    )
    assert "private-secret" not in catalog.model_dump_json()


def test_mac_app_custom_endpoint_model_shows_a_slider_only_when_declared(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a model whose endpoint declares reasoning gets a ladder; a familiar name is not evidence.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode and sets the platform snapshot.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    twin = CatalogModel(
        value="openrouter/z-ai/glm-5.3",
        label="GLM 5.3",
        provider="openrouter",
        available=True,
        supports_thinking=True,
        reasoning_efforts=["low", "high"],
        default_reasoning_effort="high",
    )
    monkeypatch.setattr("core.api.model_catalog._cached_response", ModelCatalogResponse(providers=[], models=[twin]))
    _save_verified(vault, "openai", "private-secret", api_base="https://inference.example/v1")
    discovered = DiscoverModelsResponse(
        models=["glm-5.3", "declared-thinker"],
        base_url="https://inference.example/v1",
        reasoning_models=["declared-thinker"],
    )
    with (
        patch(
            "core.api.routers.billing.get_byok_catalog_cached",
            return_value=ModelCatalogResponse(providers=[], models=[]),
        ),
        patch("core.api.routers.billing.discover_models_at_endpoint", return_value=discovered),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    rows = {m.value: (m.supports_thinking, m.reasoning_efforts) for m in catalog.models}
    assert rows == {
        "openai::openai/glm-5.3": (False, []),
        "openai::openai/declared-thinker": (True, ["low", "medium", "high"]),
    }


@pytest.mark.parametrize("groq_base", ["https://b.example/v1", "https://api.groq.com/openai/v1"])
@pytest.mark.parametrize("groq_first", [False, True])
def test_mac_app_catalog_lists_only_endpoints_a_run_can_use(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch, groq_base: str, groq_first: bool
) -> None:
    """Only the OpenAI slot runs a custom URL, so a URL in another slot adds no Mac model.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode.
        groq_base: The URL saved with the Groq key: a foreign one or Groq's own.
        groq_first: Whether the Groq key is saved first.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    keys = [("openai", "https://a.example/v1"), ("groq", groq_base)]
    for provider, base in reversed(keys) if groq_first else keys:
        _save_verified(vault, provider, f"sk-{provider}", api_base=base)
    served = {"https://a.example/v1": ["a-model"], groq_base: ["b-model"]}
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch(
            "core.api.routers.billing.discover_models_at_endpoint",
            side_effect=lambda base, *_, **__: DiscoverModelsResponse(models=served[base], base_url=base),
        ),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert [(m.value, m.byok_provider) for m in catalog.models] == [("openai::openai/a-model", "openai")]
    assert [p.slug for p in catalog.providers] == ["openai"]


def test_mac_app_catalog_adds_nothing_while_a_custom_endpoint_is_down(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed listing shows no registry models as the endpoint's own, and is not cached.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _save_verified(vault, "openai", "sk-gw", api_base="https://gateway.example/v1")
    discovered = DiscoverModelsResponse(models=["silk"], base_url="https://gateway.example/v1")
    down = DiscoverModelsResponse(models=[], base_url="https://gateway.example/v1", error="timeout")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.discover_models_at_endpoint", side_effect=[down, discovered]),
    ):
        outage = byok_catalog_for_user(vault, ALICE)
        recovered = byok_catalog_for_user(vault, ALICE)

    assert (outage.models, outage.providers) == ([], [])
    assert [model.value for model in recovered.models] == ["openai::openai/silk"]


def test_mac_app_catalog_ignores_a_stored_allowed_models_list(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old allowed models list on a custom key does not narrow the endpoint's listing.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    with patch.object(ProviderKeyVault, "_probe", return_value="verified"):
        view = vault.add_key(ALICE, "openai", "sk-gw", api_base="https://gateway.example/v1")
    with Session(vault._engine) as session:
        row = session.get(BillingProviderKeyModel, view.id)
        assert row is not None
        row.allowed_models = ["openai/ok"]
        session.commit()
    discovered = DiscoverModelsResponse(models=["ok", "no"], base_url="https://gateway.example/v1")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.discover_models_at_endpoint", return_value=discovered),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert [model.value for model in catalog.models] == ["openai::openai/ok", "openai::openai/no"]


def test_mac_app_catalog_keeps_one_row_for_each_key_that_lists_a_model(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id that a direct OpenAI key and two endpoints list shows once for each key, each row named by its key.

    Args:
        vault: The provider-key vault.
        monkeypatch: Turns on local mode.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _save_verified(vault, "openai", "sk-openai")
    _save_verified(vault, "silk", "sk-silk", api_base="https://silk.example/v1")
    _save_verified(vault, "custom", "sk-custom", api_base="https://custom.example/v1")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch(
            "core.api.routers.billing.discover_models_at_endpoint",
            side_effect=lambda base, *_, **__: DiscoverModelsResponse(models=["gpt-4o"], base_url=base),
        ),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert sorted((m.value, m.byok_provider) for m in catalog.models) == [
        ("custom::openai/gpt-4o", "custom"),
        ("openai/gpt-4.1", "openai"),
        ("openai/gpt-4o", "openai"),
        ("silk::openai/gpt-4o", "silk"),
    ]


def test_custom_catalog_is_scoped_to_the_authenticated_account(
    vault: ProviderKeyVault,
) -> None:
    """Another account cannot see models discovered through someone else's connection.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "custom", "private-secret", api_base="https://inference.example/v1")
    with patch(
        "core.api.routers.billing.get_byok_catalog_cached",
        return_value=ModelCatalogResponse(providers=[], models=[]),
    ):
        catalog = byok_catalog_for_user(vault, "bob@example.com")

    assert catalog.providers == []
    assert catalog.models == []


def test_only_providers_with_a_verified_key_are_listed(vault: ProviderKeyVault) -> None:
    """A direct OpenAI key surfaces OpenAI models only — never OpenRouter's.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openai", "sk-openai")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert [provider.slug for provider in catalog.providers] == ["openai"]
    assert {model.value for model in catalog.models} == {"openai/gpt-4o", "openai/gpt-4.1"}
    assert all(model.byok_provider == "openai" for model in catalog.models)


def test_unverified_key_contributes_nothing(vault: ProviderKeyVault) -> None:
    """A legacy key stored as invalid does not unlock its provider's models.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openai", "sk-bad")
    with Session(vault._engine) as session:
        session.query(BillingProviderKeyModel).filter_by(username=ALICE).update({"status": "invalid"})
        session.commit()
    with patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert catalog.providers == []
    assert catalog.models == []


def test_live_listing_narrows_static_models_and_adds_declared_chat_models(vault: ProviderKeyVault) -> None:
    """Only models the key's ``/models`` listing reports survive; new chat models join.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openrouter", "sk-or")
    deployed = {
        "anthropic/claude-3-haiku": {"architecture": {"output_modalities": ["text"]}},
        "openai/gpt-5-preview": {
            "architecture": {"output_modalities": ["text"], "input_modalities": ["text", "image"]},
            "context_length": 400000,
            "supports_reasoning": True,
            "reasoning": {"supported_efforts": ["low", "high"]},
        },
        "openai/text-embedding-3-small": {"architecture": {"output_modalities": ["embeddings"]}},
        "mystery/model": {},
    }
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=deployed) as probe,
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    probe.assert_called_once_with("openrouter", "sk-or")
    assert [provider.slug for provider in catalog.providers] == ["openrouter"]
    by_value = {model.value: model for model in catalog.models}
    assert set(by_value) == {"openrouter/anthropic/claude-3-haiku", "openrouter/openai/gpt-5-preview"}
    added = by_value["openrouter/openai/gpt-5-preview"]
    assert added.supports_vision is True
    assert added.max_input_tokens == 400000
    assert added.byok_provider == "openrouter"


def test_probe_failure_falls_back_to_static_models(vault: ProviderKeyVault) -> None:
    """When the provider cannot be listed, its static registry models stand in.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openrouter", "sk-or")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None),
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    assert {model.value for model in catalog.models} == {"openrouter/anthropic/claude-3-haiku"}


def test_custom_endpoint_replaces_the_provider_static_models(vault: ProviderKeyVault) -> None:
    """An OpenAI key pointed at a custom gateway lists that gateway's models, not the registry.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openai", "sk-gw", api_base="https://gateway.example/v1")
    discovered = DiscoverModelsResponse(models=["gateway-chat"], base_url="https://gateway.example/v1")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.discover_models_at_endpoint", return_value=discovered),
        patch("core.api.routers.billing.probe_byok_provider_models") as probe,
    ):
        catalog = byok_catalog_for_user(vault, ALICE)

    probe.assert_not_called()
    assert catalog.providers == []
    assert catalog.models == []


def test_catalog_is_cached_per_account_until_keys_change(vault: ProviderKeyVault) -> None:
    """Repeated reads reuse the live listing; a key change refetches.

    Args:
        vault: Isolated provider-key vault.
    """
    _save_verified(vault, "openai", "sk-openai")
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None) as probe,
    ):
        first = byok_catalog_for_user(vault, ALICE)
        second = byok_catalog_for_user(vault, ALICE)
        assert second is first
        assert probe.call_count == 1

        _save_verified(vault, "openrouter", "sk-or")
        third = byok_catalog_for_user(vault, ALICE)

    assert probe.call_count == 3
    assert [provider.slug for provider in third.providers] == ["openai", "openrouter"]


def test_only_the_chat_menu_lists_a_custom_endpoints_models(
    vault: ProviderKeyVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run picker keeps its list whichever menu asks first, and a deleted key leaves both lists (SKY-1708).

    Args:
        vault: Isolated provider-key vault.
        monkeypatch: Turns off local mode.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    # The route reads the keys in another thread than the test.
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    vault = ProviderKeyVault(engine=engine)
    _save_verified(vault, "openai", "sk-openai")
    _save_verified(vault, "silk", "private-secret", label="Silk", api_base="https://inference.example/v1")
    discovered = DiscoverModelsResponse(models=["silk-large"], base_url="https://inference.example/v1")
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(ALICE, "user", ())
    client = TestClient(app)

    def values(query: str) -> set[str]:
        """Return the listed model ids of one request.

        Args:
            query: The query string.
        """
        body = client.get(f"/billing/byok/models{query}").json()
        assert "private-secret" not in str(body)
        return {model["value"] for model in body["models"]}

    run_models = {"openai/gpt-4o", "openai/gpt-4.1"}
    with (
        patch("core.api.routers.billing.get_byok_catalog_cached", return_value=_static_catalog()),
        patch("core.api.routers.billing.discover_models_at_endpoint", return_value=discovered) as discover,
        patch("core.api.routers.billing.probe_byok_provider_models", return_value=None),
    ):
        for _ in range(2):
            assert values("?chat=true") == {*run_models, "silk::openai/silk-large"}
            assert values("") == run_models
        # Each list has its own cache entry.
        assert discover.call_count == 2
        [silk] = [key.id for key in vault.list_keys(ALICE).keys if key.provider == "silk"]
        assert client.delete(f"/billing/byok/keys/{silk}").status_code in (200, 204)
        assert values("?chat=true") == values("") == run_models
