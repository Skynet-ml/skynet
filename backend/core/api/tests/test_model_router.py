"""Unit tests for the agent composers' model routing."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ...config import DEFAULT_AGENT_MODEL_ID
from ...local.cli_catalog import CLI_MODELS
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
        raise RuntimeError("gateway down")

    monkeypatch.setattr(mr, "get_catalog_cached", _boom)
    assert route_menu_model(None) is None
    assert route_agent_model(None).name == DEFAULT_AGENT_MODEL_ID


def test_route_menu_model_passes_catalog_id_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit catalog id is validated and returned as-is."""
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5"))
    assert route_menu_model("openai/gpt-5.5") == "openai/gpt-5.5"
    assert route_agent_model("openai/gpt-5.5").name == "openai/gpt-5.5"


def test_route_menu_model_routes_removed_model_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A withdrawn model id from a stale pref runs the default instead of raising."""
    monkeypatch.setattr(mr, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID))
    monkeypatch.setattr(
        model_catalog, "get_catalog_cached", lambda: _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID)
    )
    assert route_menu_model("openrouter/x-ai/grok-build") == _DEFAULT_ID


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
                reasoning_default_enabled=True,
            ),
            CatalogModel(
                value="deepseek/pro", label="pro", provider="test", available=True,
                reasoning_efforts=["low", "high", "max"], default_reasoning_effort="high",
                reasoning_default_enabled=False,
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


@pytest.mark.parametrize("effort", ["ultra", "ultracode"])
def test_effective_reasoning_effort_runs_a_retired_level_at_max_on_a_hosted_model(
    monkeypatch: pytest.MonkeyPatch, effort: str
) -> None:
    """An old pick of a retired level runs a hosted model at its top level, not a 422 or a crash."""
    monkeypatch.setattr(mr, "get_catalog_cached", _effort_catalog)
    assert effective_reasoning_effort("deepseek/flash", effort) == "max"
    assert effective_reasoning_effort(None, effort) == "max"


@pytest.mark.parametrize("effort", ["ultra", "ultracode"])
def test_effective_reasoning_effort_keeps_a_retired_level_for_a_cli_model(
    monkeypatch: pytest.MonkeyPatch, effort: str
) -> None:
    """A local CLI model keeps a retired level; the CLI dispatcher maps it to the model's top level."""
    monkeypatch.setattr(mr, "get_catalog_cached", _effort_catalog)
    assert effective_reasoning_effort("subscription/codex/openai/gpt-5.6-terra", effort) == effort


@pytest.mark.parametrize(
    ("model", "fast", "local", "expected"),
    [
        ("subscription/codex/openai/gpt-5.6-terra", True, True, ("codex", "openai/gpt-5.6-terra")),
        ("subscription/claude/anthropic/claude-opus-5.5", True, True, ("claude", "anthropic/claude-opus-5.5")),
        ("subscription/codex/openai/gpt-5.6-terra", False, True, None),
        ("subscription/codex/openai/gpt-5.6-terra", True, False, None),
        ("openrouter/anthropic/claude-opus-5.5", True, True, None),
        (None, True, True, None),
    ],
    ids=["codex", "claude", "fast_off", "hosted_mode", "hosted_model", "no_model"],
)
def test_cli_fast_config(
    monkeypatch: pytest.MonkeyPatch, model: str | None, fast: bool, local: bool, expected: tuple[str, str] | None
) -> None:
    """Build a fast-mode CLI config only for a local CLI model with fast mode on."""
    monkeypatch.setattr(mr.settings, "local_mode", local)
    config = mr.cli_fast_config(model, fast)
    if expected is None:
        assert config is None
        return
    assert config is not None
    assert (config.token_source, config.cli_provider, config.name) == ("subscription", *expected)
    assert config.extra == {"extra_body": {mr.CLI_FAST_KEY: True}}


def test_a_stored_pick_without_effort_control_runs_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved pick the menus no longer offer runs the default instead of a 422 on every turn."""
    plain = CatalogModel(value="openrouter/vendor/plain", label="plain", provider="test", available=True)
    catalog = _catalog_with("openai/gpt-5.5", default=_DEFAULT_ID)
    monkeypatch.setattr(
        model_catalog, "_cached_response", catalog.model_copy(update={"models": [*catalog.models, plain]})
    )
    monkeypatch.setattr(mr, "get_catalog_cached", lambda: catalog)
    assert route_menu_model("openrouter/vendor/plain") == _DEFAULT_ID


def test_a_stored_removed_cli_model_routes_to_the_cli_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored subscription id for a removed Claude slug runs on the CLI's default model."""
    monkeypatch.setattr(mr.settings, "local_mode", True)
    default = next(iter(CLI_MODELS["claude"]))
    assert route_menu_model("subscription/claude/anthropic/claude-sonnet-4.5") == f"subscription/claude/{default}"
    with pytest.raises(DomainError) as caught:
        route_menu_model("subscription/claude/anthropic/claude-unknown-1")
    assert caught.value.code == "billing.subscription_unmapped_model"


@pytest.mark.parametrize(
    ("key_left", "code"),
    [(True, "billing.byok_model_not_allowed"), (False, "billing.byok_missing_connection")],
    ids=["model_not_allowed", "key_gone"],
)
def test_local_byok_names_a_model_the_key_does_not_allow(
    monkeypatch: pytest.MonkeyPatch, key_left: bool, code: str
) -> None:
    """A saved key whose allowed models exclude the pick gets its own error, not a missing key (SKY-960).

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        key_left: Whether a verified key still exists when the model check fails.
        code: The expected error code.
    """
    checks: list[str | None] = []

    def has_verified_connection(username: str, provider: str, model: str | None = None) -> bool:
        """Report a key for any model, and none for the picked model.

        Args:
            username: The caller.
            provider: The provider slug.
            model: The model the key must allow, or None for any model.

        Returns:
            Whether a verified key matches.
        """
        checks.append(model)
        return model is None and (key_left or len(checks) == 1)

    monkeypatch.setattr(mr.settings, "local_mode", True)
    monkeypatch.setattr(
        mr, "ProviderKeyVault", lambda **kwargs: SimpleNamespace(has_verified_connection=has_verified_connection)
    )

    with pytest.raises(DomainError) as raised:
        mr.route_local_byok_model("openrouter/acme/thinker", job_store=SimpleNamespace(engine=object()), username="u")

    assert raised.value.code == code
    assert raised.value.status_code == 400
