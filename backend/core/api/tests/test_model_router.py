"""Unit tests for the agent composers' model routing."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import DEFAULT_AGENT_MODEL_ID
from ...storage.models import Base, BillingProviderKeyModel
from .. import model_catalog
from .. import model_router as mr
from ..errors import DomainError
from ..model_catalog import CatalogModel, ModelCatalogResponse
from ..model_router import effective_reasoning_effort, route_agent_model, route_menu_model

_DEFAULT_ID = "openrouter/z-ai/glm-5.3-flash"


def _catalog_with(*model_ids: str, default: str | None = None) -> ModelCatalogResponse:
    """Build a minimal catalog response listing the given model ids plus the default."""
    ids = [*model_ids, default] if default else list(model_ids)
    return ModelCatalogResponse(
        providers=[],
        models=[
            CatalogModel(
                value=mid, label=mid, provider="test", available=True, supports_thinking=True, is_default=mid == default
            )
            for mid in ids
        ],
    )


@pytest.mark.parametrize(
    "model", [None, "", "  ", "auto:intelligent"], ids=["none", "empty", "whitespace", "retired_sentinel"]
)
def test_no_pick_runs_catalog_default(monkeypatch: pytest.MonkeyPatch, model: str | None) -> None:
    """No pick, and the retired Auto sentinel, run the catalog's flagged default."""
    monkeypatch.setattr(
        mr,
        "get_catalog_cached",
        lambda: _catalog_with("openrouter/anthropic/claude-sonnet-5", "openai/gpt-5.5", default=_DEFAULT_ID),
    )
    assert route_menu_model(model) == _DEFAULT_ID
    assert route_agent_model(model).name == _DEFAULT_ID


def test_without_catalog_default_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no flagged default, the engine's configured default runs."""
    monkeypatch.setattr(model_catalog, "_cached_response", None)
    monkeypatch.setattr(mr, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5"))
    assert route_menu_model(None) is None
    assert route_agent_model(None).name == DEFAULT_AGENT_MODEL_ID


def test_route_survives_catalog_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway outage routes to the server default instead of raising."""
    monkeypatch.setattr(model_catalog, "_cached_response", None)

    def _boom() -> ModelCatalogResponse:
        """Fail as a gateway outage does."""
        raise RuntimeError("gateway down")

    monkeypatch.setattr(mr, "get_catalog_cached", _boom)
    assert route_menu_model(None) is None
    assert route_agent_model(None).name == DEFAULT_AGENT_MODEL_ID


def test_route_menu_model_passes_catalog_id_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit catalog id is validated and returned as-is."""
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5"))
    assert route_menu_model("openai/gpt-5.5") == "openai/gpt-5.5"
    assert route_agent_model("openai/gpt-5.5").name == "openai/gpt-5.5"


def test_route_menu_model_rejects_unknown_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-catalog id is refused before any LLM spend."""
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5"))
    with pytest.raises(DomainError) as err:
        route_menu_model("openai/not-a-model")
    assert err.value.status_code == 422


def _effort_catalog() -> ModelCatalogResponse:
    """Build a catalog with one default-on thinker and one opt-in thinker."""
    return ModelCatalogResponse(
        providers=[],
        models=[
            CatalogModel(
                value="deepseek/flash", label="flash", provider="test", available=True,
                reasoning_efforts=["low", "high", "max"], default_reasoning_effort="high",
                reasoning_default_enabled=True, supports_thinking=True,
            ),
            CatalogModel(
                value="deepseek/pro", label="pro", provider="test", available=True,
                reasoning_efforts=["low", "high", "max"], default_reasoning_effort="high",
                reasoning_default_enabled=False, supports_thinking=True,
            ),
        ],
    )  # fmt: skip


@pytest.mark.parametrize(
    ("model", "requested", "expected"),
    [
        ("deepseek/flash", None, "high"),
        ("deepseek/pro", None, "low"),
        ("deepseek/flash", "max", "max"),
        ("deepseek/flash", "medium", "high"),
        ("deepseek/flash", "minimal", "low"),
        ("deepseek/flash", "xhigh", "max"),
        ("unknown/model", "medium", "medium"),
        (None, "medium", "medium"),
    ],
)
def test_effective_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch, model: str | None, requested: str | None, expected: str | None
) -> None:
    """Default resolves to the catalog default, or low for an opt-in thinker; picks snap onto the ladder."""
    monkeypatch.setattr(mr, "get_catalog_cached", _effort_catalog)
    assert effective_reasoning_effort(model, requested) == expected


def test_agent_model_id_prefers_configured_then_cached_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """An operator id wins; else the built catalog's default; else the static fallback."""
    monkeypatch.setattr(model_catalog, "_cached_response", None)
    assert model_catalog.agent_model_id("") == DEFAULT_AGENT_MODEL_ID
    monkeypatch.setattr(model_catalog, "_cached_response", _catalog_with("openai/gpt-5.5", default="openai/o-best"))
    assert model_catalog.agent_model_id("") == "openai/o-best"
    assert model_catalog.agent_model_id(" openai/gpt-5.5 ") == "openai/gpt-5.5"


@pytest.mark.parametrize("effort", ["ultra", "ultrathink", "ultracode"])
def test_effective_reasoning_effort_runs_a_retired_level_at_max_on_a_hosted_model(
    monkeypatch: pytest.MonkeyPatch, effort: str
) -> None:
    """An old pick of a retired level runs a hosted model at its top level, not a 422 or a crash."""
    monkeypatch.setattr(mr, "get_catalog_cached", _effort_catalog)
    assert effective_reasoning_effort("deepseek/flash", effort) == "max"
    assert effective_reasoning_effort(None, effort) == "max"


def test_a_pick_without_effort_control_runs_as_picked_with_no_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model with no effort control runs as picked, and a stale effort level never reaches it."""
    plain = CatalogModel(value="openrouter/vendor/plain", label="plain", provider="test", available=True)
    catalog = _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID)
    catalog = catalog.model_copy(update={"models": [*catalog.models, plain]})
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: catalog)
    monkeypatch.setattr(model_catalog, "_cached_response", catalog)
    monkeypatch.setattr(mr, "get_catalog_cached", lambda: catalog)
    assert route_menu_model("openrouter/vendor/plain") == "openrouter/vendor/plain"
    assert effective_reasoning_effort("openrouter/vendor/plain", "high") is None


def test_local_byok_reports_a_key_gone_after_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key that is deleted after the verified-key check gives the missing-key error.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    checks: list[str | None] = []

    def has_verified_connection(username: str, provider: str, model: str | None = None) -> bool:
        """Report a key on the first check only.

        Args:
            username: The caller.
            provider: The provider slug.
            model: Ignored; every key serves every model.

        Returns:
            Whether a verified key exists.
        """
        checks.append(model)
        return len(checks) == 1

    monkeypatch.setattr(mr.settings, "local_mode", True)
    monkeypatch.setattr(
        mr, "ProviderKeyVault", lambda **kwargs: SimpleNamespace(has_verified_connection=has_verified_connection)
    )
    # No account link, so a plain id runs on the key (SKY-1361).
    monkeypatch.setattr(mr, "hosted_model_config", lambda *args: None)

    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model("openrouter/acme/thinker", job_store=SimpleNamespace(engine=object()), username="u")

    assert raised.value.code == "billing.byok_missing_connection"
    assert raised.value.status_code == 400


_TERRA_SUBSCRIPTION_IDS = [
    "subscription/codex/openai/gpt-5.6-terra",
    "Subscription/Codex/openai/gpt-5.6-terra",
    "/subscription/codex/openai/gpt-5.6-terra",
]


@pytest.mark.parametrize("local_mode", [True, False], ids=["local", "hosted"])
@pytest.mark.parametrize("name", _TERRA_SUBSCRIPTION_IDS)
def test_subscription_id_is_refused_not_run_on_the_default(
    monkeypatch: pytest.MonkeyPatch, name: str, local_mode: bool
) -> None:
    """A subscription id gets a 422, also when the removed-model pattern matches its slug (SKY-1208).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        name: The subscription model id.
        local_mode: Whether the app runs in local mode.
    """
    monkeypatch.setattr(mr.settings, "local_mode", local_mode)
    monkeypatch.setattr(mr, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID))
    monkeypatch.setattr(
        model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID)
    )

    with pytest.raises(DomainError) as raised:
        mr.route_menu_model(name)

    assert raised.value.code == "models.unknown_model"
    assert raised.value.status_code == 422


@pytest.mark.parametrize("key_saved", [True, False], ids=["saved_key", "account_link"])
@pytest.mark.parametrize("name", _TERRA_SUBSCRIPTION_IDS)
def test_local_byok_refuses_a_subscription_id(monkeypatch: pytest.MonkeyPatch, name: str, key_saved: bool) -> None:
    """The Mac BYOK router refuses a subscription id with a 422, with or without a saved key (SKY-1208).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        name: The subscription model id.
        key_saved: Whether a verified OpenRouter key exists.
    """
    monkeypatch.setattr(mr.settings, "local_mode", True)
    monkeypatch.setattr(
        mr,
        "ProviderKeyVault",
        lambda **kwargs: SimpleNamespace(has_verified_connection=lambda *args, **kw: key_saved),
    )
    monkeypatch.setattr(mr, "hosted_model_config", lambda *args: pytest.fail("ran the hosted default"))

    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model(name, job_store=SimpleNamespace(engine=object()), username="u")

    assert raised.value.code == "models.unknown_model"
    assert raised.value.status_code == 422


@pytest.fixture
def hosted_vault(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Serve the hosted router over an encrypted vault, with a DNS answer that a test can change.

    Returns:
        ``store``, ``save`` (a key of ``alice``) and ``address``.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(mr.settings, "local_mode", False)
    vault_key = Fernet.generate_key()
    monkeypatch.setattr(mr.settings, "byok_vault_key", SecretStr(vault_key.decode()))
    state = SimpleNamespace(store=SimpleNamespace(engine=engine), address="93.184.216.34")

    def save(provider: str, **fields: Any) -> None:
        """Store a verified key.

        Args:
            provider: The provider slug.
            **fields: Other columns.
        """
        secret = Fernet(vault_key).encrypt(b"sk-own")
        row = {"username": "alice", "provider": provider, "secret_ciphertext": secret, "last4": "-own"}
        with Session(engine) as session:
            session.add(BillingProviderKeyModel(**{**row, "status": "verified", "params": {}, **fields}))
            session.commit()

    def resolve(*_args: Any, **_kwargs: Any) -> list[Any]:
        """Answer DNS, or fail when the test sets no address."""
        if not state.address:
            raise socket.gaierror
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (state.address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    state.save = save
    return state


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai", "openai/gpt-4o"),
        ("google", "gemini/gemini-2.5-flash"),
        ("together", "together_ai/meta/llama"),
        ("openrouter", "openrouter/acme/large"),
    ],
)
def test_a_hosted_keyed_pick_runs_on_the_callers_key(hosted_vault: SimpleNamespace, provider: str, model: str) -> None:
    """The slug names the key and the provider's own model prefix stays (SKY-1708)."""
    hosted_vault.save(provider)
    config = mr.route_local_byok_model(f"{provider}::{model}", job_store=hosted_vault.store, username="alice")
    assert config is not None
    assert (config.name, config.byok_provider, config.base_url) == (model, provider, None)
    assert mr.metering_token_source(config) == "byok"
    assert config.extra == {"api_key": "sk-own", mr.OWN_KEY_CALL: True}
    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model(f"{provider}::{model}", job_store=hosted_vault.store, username="bob")
    assert raised.value.code == "billing.byok_missing_connection"


def test_a_hosted_plain_pick_never_reads_a_key(hosted_vault: SimpleNamespace) -> None:
    """A pick without a slug stays on credit, also when a saved key serves the model (SKY-1708)."""
    hosted_vault.save("openai")
    for pick in (None, "", "openai/gpt-4o"):
        assert mr.route_local_byok_model(pick, job_store=hosted_vault.store, username="alice") is None


def test_a_hosted_openrouter_pick_needs_an_openrouter_id(hosted_vault: SimpleNamespace) -> None:
    """The shape check of the Mac app holds for the hosted app too (SKY-1708)."""
    hosted_vault.save("openrouter")
    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model("openrouter::openrouter/gpt", job_store=hosted_vault.store, username="alice")
    assert raised.value.code == "models.unknown_model"


@pytest.mark.parametrize(
    ("address", "code"),
    [
        ("93.184.216.34", None),
        ("10.0.0.7", "billing.byok_invalid_endpoint"),
        ("169.254.169.254", "billing.byok_invalid_endpoint"),
        ("", "billing.byok_key_unverifiable"),
    ],
)
def test_a_hosted_endpoint_pick_checks_the_address(
    hosted_vault: SimpleNamespace, address: str, code: str | None
) -> None:
    """A name that resolves to a private address, or to none, is refused (SKY-1708)."""
    hosted_vault.save("home", api_base="https://models.example.com/v1")
    hosted_vault.address = address
    if code is None:
        config = mr.route_local_byok_model("home::openai/m", job_store=hosted_vault.store, username="alice")
        assert config is not None
        assert config.base_url == "https://models.example.com/v1"
        return
    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model("home::openai/m", job_store=hosted_vault.store, username="alice")
    assert (raised.value.code, raised.value.params) == (code, {"provider": "home"})
