"""Tests for the BYOK run-path bridge: provider resolution + key injection.

Covers that ``inject_byok_connections`` stamps the user's vault key onto each
ModelConfig in a run or grid payload (with a custom ``api_base`` / ``params``),
that a missing connection fails the run with a clear message, and that the
submit-time gate rejects a BYOK run the account has no key for. An in-memory
SQLite engine backs the vault and ``httpx.get`` is patched so no network call is
made.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine

from core.api.errors import DomainError
from core.api.routers import submissions
from core.api.routers.submissions import _admit_byok_models, _enforce_byok_connections
from core.billing.byok_bridge import (
    BYOK_ROUTES_KEY,
    attach_byok_routes,
    inject_byok_connections,
    provider_slug_for_model,
)
from core.billing.byok_vault import ProviderKeyVault
from core.config import settings
from core.models.common import ModelConfig
from core.storage.models import Base


@pytest.mark.parametrize(
    ("provider", "base"),
    [
        ("openrouter", "https://openrouter.ai"),
        ("openrouter", "https://openrouter.ai/api/v1"),
        ("openai", "https://custom.example/v1"),
    ],
)
def test_submit_and_worker_agree_on_saved_base(provider, base, monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply the same prefix rule at submission and key injection."""
    view = SimpleNamespace(provider=provider, api_base=base, status="verified")
    resolved = SimpleNamespace(api_base=base, params={}, secret="fixture")
    vault = SimpleNamespace(
        has_verified_connection=lambda *_: True,
        run_keys=lambda *_, **__: [view],
        resolve_connection=lambda *_: resolved,
    )
    monkeypatch.setattr(submissions, "ProviderKeyVault", lambda **kwargs: vault)
    config = ModelConfig(name="openai/gpt-4o", token_source="byok", byok_provider=provider)
    payload = {"model_config": config.model_dump()}
    _enforce_byok_connections(SimpleNamespace(engine=object()), "user", [config])
    inject_byok_connections(payload, username="user", vault=vault)
    assert payload["model_config"]["base_url"] == base


@pytest.mark.parametrize("name", ["openai/gpt-4o", "anthropic/claude-sonnet-4", "google/gemini", "mistral/model"])
@pytest.mark.parametrize("base", [None, "https://openrouter.ai", "https://openrouter.ai/api/v1"])
@pytest.mark.parametrize("boundary", ["submit", "bridge"])
def test_openrouter_native_namespaces_are_routable(
    name: str, base: str | None, boundary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accept OpenRouter-native model IDs with explicit OpenRouter credentials."""
    view = SimpleNamespace(provider="openrouter", api_base=base, status="verified")
    resolved = SimpleNamespace(api_base=base, params={}, secret="fixture")
    vault = SimpleNamespace(
        has_verified_connection=lambda *_: True,
        run_keys=lambda *_, **__: [view],
        resolve_connection=lambda *_: resolved,
    )
    monkeypatch.setattr(submissions, "ProviderKeyVault", lambda **kwargs: vault)
    config = ModelConfig(name=name, token_source="byok", byok_provider="openrouter")
    if boundary == "submit":
        _enforce_byok_connections(SimpleNamespace(engine=object()), "user", [config])
    else:
        payload = {"model_config": config.model_dump()}
        inject_byok_connections(payload, username="user", vault=vault)
        assert payload["model_config"]["name"] == name
        assert payload["model_config"]["extra"]["api_key"] == "fixture"


@pytest.mark.parametrize(
    "name", ["meta-llama/Llama-3.3-70B-Instruct-Turbo", "together_ai/meta-llama/Llama-3.3-70B-Instruct-Turbo"]
)
def test_together_slash_model_at_submit_and_worker(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept a native slash model with or without its LiteLLM provider prefix."""
    view = SimpleNamespace(provider="together", api_base=None, status="verified")
    resolved = SimpleNamespace(api_base=None, params={}, secret="fixture")
    vault = SimpleNamespace(
        has_verified_connection=lambda *_: True,
        run_keys=lambda *_, **__: [view],
        resolve_connection=lambda *_: resolved,
    )
    monkeypatch.setattr(submissions, "ProviderKeyVault", lambda **kwargs: vault)
    config = ModelConfig(name=name, token_source="byok", byok_provider="together")
    _enforce_byok_connections(SimpleNamespace(engine=object()), "user", [config])
    payload = {"model_config": config.model_dump()}
    inject_byok_connections(payload, username="user", vault=vault)
    assert payload["model_config"]["name"] == name
    assert payload["model_config"]["extra"]["api_key"] == "fixture"


@pytest.mark.parametrize(
    ("provider", "name"),
    [
        ("groq", "openai/gpt-oss-120b"),
        ("together", "google/gemma-3-27b-it"),
        ("novita", "deepseek/deepseek-r1"),
    ],
)
def test_foreign_namespace_is_native_at_submit_and_worker(
    provider: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep foreign-looking namespaces in explicit native provider IDs."""
    view = SimpleNamespace(provider=provider, api_base=None, status="verified")
    resolved = SimpleNamespace(api_base=None, params={}, secret="fixture")
    vault = SimpleNamespace(
        has_verified_connection=lambda *_: True,
        run_keys=lambda *_, **__: [view],
        resolve_connection=lambda *_: resolved,
    )
    monkeypatch.setattr(submissions, "ProviderKeyVault", lambda **kwargs: vault)
    config = ModelConfig(name=name, token_source="byok", byok_provider=provider)
    _enforce_byok_connections(SimpleNamespace(engine=object()), "user", [config])
    payload = {"model_config": config.model_dump()}
    inject_byok_connections(payload, username="user", vault=vault)
    assert payload["model_config"]["extra"]["api_key"] == "fixture"


def test_inject_reports_unresolvable_saved_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the bridge when a native provider has a noncanonical endpoint."""
    resolved = SimpleNamespace(api_base="https://gateway.example/v1", params={}, secret="fixture")
    vault = SimpleNamespace(resolve_connection=lambda *_: resolved)
    payload = {"model_config": {"name": "gemini/gemini-2.5-flash", "token_source": "byok", "byok_provider": "google"}}
    with pytest.raises(DomainError) as error:
        inject_byok_connections(payload, username="user", vault=vault)
    assert error.value.code == "submission.byok_provider_unsupported"


@pytest.fixture
def engine() -> Iterator[object]:
    """Yield an in-memory SQLite engine with the billing tables created."""
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)


@pytest.fixture
def vault(engine: object, monkeypatch: pytest.MonkeyPatch) -> ProviderKeyVault:
    """A vault bound to the test engine with a real Fernet key configured."""
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(key))
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    monkeypatch.setattr(httpx.Client, "get", lambda self, *args, **kwargs: _ok_response())
    return ProviderKeyVault(engine=engine)


def _ok_response() -> object:
    """Return a stand-in 200 probe response so a saved key verifies."""
    return SimpleNamespace(status_code=200, is_success=True)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("openai/gpt-4o", "openai"),
        ("anthropic/claude-3-5-sonnet", "anthropic"),
        ("openrouter/minimax/minimax-01", "openrouter"),
        ("gpt-4o", None),
        ("", None),
        ("/openai/gpt-4o", "openai"),
    ],
)
def test_provider_slug_for_model(name: str, expected: str | None) -> None:
    """The provider slug is the first path segment of a LiteLLM model string."""
    assert provider_slug_for_model(name) == expected


def test_inject_stamps_run_model_configs(vault: ProviderKeyVault) -> None:
    """A run payload's student + reflection configs each get the user's key."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openrouter", "sk-or-1111")
    payload = {
        "model_config": {"name": "openrouter/openai/gpt-4o", "extra": {}},
        "reflection_model_config": {"name": "openrouter/anthropic/claude-3-5-sonnet", "extra": {}},
    }
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert payload["model_config"]["extra"]["api_key"] == "sk-or-1111"
    assert payload["reflection_model_config"]["extra"]["api_key"] == "sk-or-1111"


def test_inject_applies_custom_api_base_and_params(vault: ProviderKeyVault) -> None:
    """A custom-endpoint connection injects its api_base and extra params too."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-custom-3333",
            api_base="https://host.example/v1",
            params={"organization": "org-1"},
        )
    payload = {"model_config": {"name": "openai/my-model", "byok_provider": "custom", "extra": {}}}
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    cfg = payload["model_config"]
    assert cfg["extra"]["api_key"] == "sk-custom-3333"
    assert cfg["base_url"] == "https://host.example/v1"
    assert cfg["extra"]["organization"] == "org-1"


def test_inject_custom_provider_uses_explicit_connection_slug(vault: ProviderKeyVault) -> None:
    """A discovered OpenAI-compatible model resolves the selected custom connection."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-custom-3333",
            api_base="https://host.example/v1",
        )
    payload = {
        "model_config": {
            "name": "openai/private-model",
            "token_source": "byok",
            "byok_provider": "custom",
            "base_url": "https://untrusted.example/v1",
            "extra": {"api_key": "inline-secret", "base_url": "https://also-untrusted.example"},
        }
    }

    inject_byok_connections(payload, username="u@x.com", vault=vault)

    cfg = payload["model_config"]
    assert cfg["name"] == "openai/private-model"
    assert cfg["base_url"] == "https://host.example/v1"
    assert cfg["extra"]["api_key"] == "sk-custom-3333"
    assert "base_url" not in cfg["extra"]


def test_inject_stamps_grid_model_lists(vault: ProviderKeyVault) -> None:
    """A grid payload's generation + reflection lists each get the user's key."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openrouter", "sk-or-4444")
    payload = {
        "generation_models": [{"name": "openrouter/openai/gpt-4o", "extra": {}}],
        "reflection_models": [{"name": "openrouter/openai/gpt-4o-mini", "extra": {}}],
    }
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert payload["generation_models"][0]["extra"]["api_key"] == "sk-or-4444"
    assert payload["reflection_models"][0]["extra"]["api_key"] == "sk-or-4444"


def test_inject_skips_managed_configs_in_mixed_payload(vault: ProviderKeyVault) -> None:
    """Only the BYOK side of a mixed payload receives a vault connection."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openrouter", "sk-or-4444")
    payload = {
        "model_config": {
            "name": "openrouter/openai/gpt-4o",
            "token_source": "byok",
            "extra": {},
        },
        "reflection_model_config": {
            "name": "openrouter/anthropic/claude-3-5-sonnet",
            "token_source": "managed",
            "extra": {},
        },
    }

    inject_byok_connections(
        payload,
        username="u@x.com",
        vault=vault,
        default_token_source="managed",
    )

    assert payload["model_config"]["extra"]["api_key"] == "sk-or-4444"
    assert "api_key" not in payload["reflection_model_config"]["extra"]


def test_inject_missing_connection_raises(vault: ProviderKeyVault) -> None:
    """A model whose provider has no saved connection fails the run with a clear error."""
    payload = {"model_config": {"name": "openai/gpt-4o", "extra": {}}}
    with pytest.raises(ValueError, match="openai"):
        inject_byok_connections(payload, username="u@x.com", vault=vault)


def test_inject_skips_providerless_model(vault: ProviderKeyVault) -> None:
    """A bare model name with no provider prefix is left untouched (nothing to resolve)."""
    payload = {"model_config": {"name": "gpt-4o", "extra": {}}}
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert "api_key" not in payload["model_config"]["extra"]


def test_enforce_byok_connections_blocks_missing(vault: ProviderKeyVault, engine: object) -> None:
    """The submit gate rejects a BYOK run the account has no key for."""
    job_store = SimpleNamespace(engine=engine)
    with pytest.raises(DomainError) as exc:
        _enforce_byok_connections(
            job_store,
            "u@x.com",
            [ModelConfig(name="openai/gpt-4o", token_source="byok")],
        )
    assert exc.value.status_code == 400


def test_enforce_byok_connections_passes_when_present(vault: ProviderKeyVault, engine: object) -> None:
    """The submit gate lets a BYOK run through once the key is saved."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openrouter", "sk-or-5555")
    job_store = SimpleNamespace(engine=engine)
    _enforce_byok_connections(
        job_store,
        "u@x.com",
        [ModelConfig(name="openrouter/openai/gpt-4o", token_source="byok")],
    )


def test_enforce_byok_connections_managed_is_noop(engine: object) -> None:
    """Managed runs skip the BYOK gate entirely — no vault access, no raise."""
    job_store = SimpleNamespace(engine=engine)
    _enforce_byok_connections(
        job_store,
        "u@x.com",
        [ModelConfig(name="openai/gpt-4o", token_source="managed")],
    )


def test_inject_stamps_the_blackbox_scorer_model(vault: ProviderKeyVault) -> None:
    """A black-box payload's scorer ``llm()`` model gets the user's key like the reflection model."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openrouter", "sk-or-1111")
    payload = {
        "reflection_model_config": {"name": "openrouter/anthropic/claude-3-5-sonnet", "extra": {}},
        "scorer": {
            "kind": "python",
            "metric_code": "def score(c): return 1.0",
            "model": {"name": "openrouter/openai/gpt-4o", "extra": {}},
        },
    }
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert payload["reflection_model_config"]["extra"]["api_key"] == "sk-or-1111"
    assert payload["scorer"]["model"]["extra"]["api_key"] == "sk-or-1111"


def test_inject_rejects_model_the_connection_cannot_route(vault: ProviderKeyVault) -> None:
    """An OpenRouter-prefixed model cannot ride a direct OpenAI key."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openai", "sk-openai-6666")
    payload = {
        "model_config": {
            "name": "openrouter/openai/gpt-4o",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {},
        }
    }
    with pytest.raises(DomainError) as exc:
        inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert exc.value.status_code == 400
    assert exc.value.code == "billing.byok_model_not_served"
    assert "api_key" not in payload["model_config"]["extra"]


def test_inject_rejects_non_openai_custom_endpoint(vault: ProviderKeyVault, engine: object) -> None:
    """Reject a noncanonical native provider base at submit and injection."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "google", "sk-gw-7777", api_base="https://gateway.example/v1")
    payload = {
        "model_config": {
            "name": "openai/private-gemini",
            "token_source": "byok",
            "byok_provider": "google",
            "extra": {},
        }
    }
    with pytest.raises(DomainError):
        _enforce_byok_connections(
            SimpleNamespace(engine=engine), "u@x.com", [ModelConfig.model_validate(payload["model_config"])]
        )
    with pytest.raises(DomainError) as error:
        inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert error.value.code == "submission.byok_provider_unsupported"
    assert "api_key" not in payload["model_config"]["extra"]


def test_enforce_byok_connections_blocks_unroutable_model(vault: ProviderKeyVault, engine: object) -> None:
    """Reject an OpenRouter-prefixed model with a native provider key."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.save_key("u@x.com", "openai", "sk-openai-8888")
    job_store = SimpleNamespace(engine=engine)
    with pytest.raises(DomainError) as exc:
        _enforce_byok_connections(
            job_store,
            "u@x.com",
            [ModelConfig(name="openrouter/openai/gpt-4o", token_source="byok", byok_provider="openai")],
        )
    assert exc.value.code == "billing.byok_model_not_served"


def _limited_keys(vault: ProviderKeyVault) -> None:
    """Save an OpenAI key limited to ``openai/gpt-4o`` and a second key for every model."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.add_key("u@x.com", "openai", "sk-test-aaaa1111", allowed_models=["openai/gpt-4o"])
        vault.add_key("u@x.com", "openai", "sk-test-bbbb2222")


def test_inject_never_uses_a_key_limited_to_another_model(vault: ProviderKeyVault) -> None:
    """A key with ``allowed_models=[a]`` is neither the key nor a route for model b (SKY-960)."""
    _limited_keys(vault)
    payload = {"model_config": {"name": "openai/gpt-4o-mini", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    extra = payload["model_config"]["extra"]
    assert extra["api_key"] == "sk-test-bbbb2222"
    assert "sk-test-aaaa1111" not in str(extra.get(BYOK_ROUTES_KEY))
    payload = {"model_config": {"name": "openai/gpt-4o", "token_source": "byok", "extra": {}}}
    inject_byok_connections(payload, username="u@x.com", vault=vault)
    assert payload["model_config"]["extra"]["api_key"] == "sk-test-aaaa1111"


def test_attach_never_adds_a_key_limited_to_another_model(vault: ProviderKeyVault) -> None:
    """The protected setup routes for model b skip the key limited to model a."""
    _limited_keys(vault)
    payload = {
        "model_config": {
            "name": "openai/gpt-4o-mini",
            "token_source": "byok",
            "byok_provider": "openai",
            "extra": {"api_key": "sk-test-bbbb2222"},
        }
    }
    attach_byok_routes(payload, username="u@x.com", vault=vault)
    assert "sk-test-aaaa1111" not in str(payload["model_config"]["extra"].get(BYOK_ROUTES_KEY))


def test_enforce_refuses_a_model_that_no_key_serves(vault: ProviderKeyVault, engine: object) -> None:
    """A model outside every key's allowed models fails at submit, before any charge."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        vault.add_key("u@x.com", "openai", "sk-test-aaaa1111", allowed_models=["openai/gpt-4o"])
    job_store = SimpleNamespace(engine=engine)
    assert _enforce_byok_connections(
        job_store, "u@x.com", [ModelConfig(name="openai/gpt-4o", token_source="byok")]
    ) == {"openai": None}
    with pytest.raises(DomainError) as exc:
        _enforce_byok_connections(job_store, "u@x.com", [ModelConfig(name="openai/o3", token_source="byok")])
    assert exc.value.code == "billing.byok_model_not_allowed"


def test_enforce_refuses_a_managed_model_when_byok_only_is_on(vault: ProviderKeyVault, engine: object) -> None:
    """With the account's BYOK only switch on, a managed model fails at submit, before any charge."""
    job_store = SimpleNamespace(engine=engine)
    managed = [ModelConfig(name="openai/gpt-4o", token_source="managed")]
    assert _enforce_byok_connections(job_store, "u@x.com", managed) == {}
    vault.set_account_byok_only("u@x.com", True)
    with pytest.raises(DomainError) as exc:
        _enforce_byok_connections(job_store, "u@x.com", managed)
    assert exc.value.code == "billing.byok_only_managed_model"


@pytest.mark.parametrize(
    ("provider", "reflection", "embedding"),
    [
        ("openai", "openai/gpt-4o", "openai/text-embedding-3-small"),
        ("openrouter", "openrouter/openai/gpt-4o", "openrouter/openai/text-embedding-3-small"),
    ],
)
def test_novelty_needs_a_reflection_key_that_serves_the_embedding_model(
    vault: ProviderKeyVault, engine: object, provider: str, reflection: str, embedding: str
) -> None:
    """Novelty embeddings ride the reflection key, so that key must allow the embedding model (SKY-960)."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        view = vault.add_key("u@x.com", provider, "sk-test-aaaa1111", allowed_models=[reflection])
    job_store = SimpleNamespace(engine=engine)
    model = ModelConfig(name=reflection, token_source="byok")
    with pytest.raises(DomainError) as exc:
        _admit_byok_models(job_store, "u@x.com", [model], model, True)
    assert exc.value.code == "billing.byok_novelty_model_not_allowed"
    assert exc.value.params == {"model": embedding, "provider": provider}
    assert _admit_byok_models(job_store, "u@x.com", [model], model, False) == {provider: None}
    vault.update_key("u@x.com", view.id, allowed_models=[reflection, embedding])
    assert _admit_byok_models(job_store, "u@x.com", [model], model, True) == {provider: None}


@pytest.mark.parametrize("order", ["limited_first", "limited_last"])
def test_novelty_reads_the_endpoint_of_the_reflection_models_own_key(
    vault: ProviderKeyVault, engine: object, order: str
) -> None:
    """A custom endpoint on a key that does not serve the reflection model never blocks novelty (SKY-960)."""
    proxy = {"api_base": "https://proxy.example.com/v1", "allowed_models": ["openai/o3"]}
    with patch("core.billing.byok_vault.httpx.get", return_value=_ok_response()):
        if order == "limited_first":
            vault.add_key("u@x.com", "openai", "sk-test-aaaa1111", **proxy)
        vault.add_key("u@x.com", "openai", "sk-test-bbbb2222")
        if order == "limited_last":
            vault.add_key("u@x.com", "openai", "sk-test-aaaa1111", **proxy)
    job_store = SimpleNamespace(engine=engine)
    model = ModelConfig(name="openai/gpt-4o", token_source="byok")
    assert _admit_byok_models(job_store, "u@x.com", [model], model, True) == {"openai": None}
