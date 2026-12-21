"""Verify selectable models require reasoning effort controls."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ...local.cli_catalog import CLI_MODELS, cli_model_arg
from .. import interview_model, model_catalog, model_router
from ..model_catalog import CatalogModel, ModelCatalogResponse


def _model(name: str = "openrouter/acme/thinker", **kwargs: object) -> CatalogModel:
    """Build a selectable model with optional metadata overrides.

    Args:
        name: The model's catalog id.
        kwargs: Fields to override.

    Returns:
        A catalog model.
    """
    return CatalogModel(
        **{
            "value": name,
            "label": name,
            "provider": "openrouter",
            "available": True,
            "supports_thinking": True,
            "reasoning_efforts": ["low", "high"],
            **kwargs,
        }
    )


@pytest.mark.parametrize(
    ("thinking", "levels", "expected"),
    [
        (False, None, False),
        (False, ["high"], False),
        (True, None, True),
        (True, [], False),
        (True, ["none"], False),
        (True, ["unknown"], False),
        (True, ["none", "low"], True),
    ],
)
def test_effort_eligibility(thinking: bool, levels: list[str] | None, expected: bool) -> None:
    """Keep only supported thinking with a usable ladder or the existing unknown-ladder fallback.

    Args:
        thinking: Whether the model advertises reasoning.
        levels: Declared effort levels.
        expected: Expected eligibility.
    """
    assert (
        model_catalog.supports_effort_control(_model(supports_thinking=thinking, reasoning_efforts=levels)) is expected
    )


def test_catalog_keeps_models_without_effort_control(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a model without effort control, and its default flags, in the served catalog.

    Args:
        monkeypatch: Replace the provider cache.
    """
    plain = _model("openrouter/acme/fixed", reasoning_efforts=[], is_default=True, is_strongest=True)
    kept = _model()
    raw = ModelCatalogResponse(providers=[], models=[plain, kept])
    monkeypatch.setattr(model_catalog, "_cached_response", raw)
    shown = model_catalog.catalog_snapshot()
    assert shown is not None
    assert [model.value for model in shown.models] == [plain.value, kept.value]
    assert model_catalog.agent_model_id() == plain.value
    twin = _model("acme/fixed", reasoning_efforts=None)
    assert model_catalog.with_platform_reasoning([twin])[0].reasoning_efforts == []


def test_managed_pick_without_effort_runs_as_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run a saved managed pick that has no effort control as it is.

    Args:
        monkeypatch: Supply a catalog with a model without a usable effort ladder.
    """
    plain = _model(reasoning_efforts=[])
    kept = _model("openrouter/acme/current", is_default=True)
    shown = ModelCatalogResponse(providers=[], models=[plain, kept])
    monkeypatch.setattr(model_catalog, "_cached_response", shown)
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: shown)
    monkeypatch.setattr(model_router, "get_catalog_cached", lambda: shown)
    monkeypatch.setattr(model_catalog, "_hidden_model_values", frozenset())
    monkeypatch.setattr(model_router.settings, "local_mode", False)
    assert model_router.route_menu_model(plain.value) == plain.value


@pytest.mark.parametrize("slug", ["anthropic/claude-haiku-4.5", "anthropic/claude-sonnet-4.5"])
def test_removed_cli_model_runs_the_cli_default(slug: str) -> None:
    """Run a stored removed CLI selection on the CLI default.

    Args:
        slug: Removed Claude model.
    """
    assert slug not in CLI_MODELS["claude"]
    default = next(iter(CLI_MODELS["claude"]))
    assert cli_model_arg("claude", slug) == CLI_MODELS["claude"][default]


@pytest.mark.parametrize("levels", [[], ["none"], ["low", "high"]])
def test_live_byok_metadata_checks_stale_and_new_picks(levels: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Route a model discovered after the bundled registry, with or without effort levels.

    Args:
        levels: Live provider effort levels.
        monkeypatch: Replace vault access and the metadata request.
    """
    name = "openrouter/acme/new-thinker"
    monkeypatch.setattr(model_router.settings, "local_mode", True)
    vault = SimpleNamespace(has_verified_connection=lambda *args: True)
    monkeypatch.setattr(model_router, "ProviderKeyVault", lambda **kwargs: vault)
    # No account link, so a plain id runs on the key (SKY-1361).
    monkeypatch.setattr(model_router, "hosted_model_config", lambda *args: None)
    monkeypatch.setattr(model_router, "resolve_byok_model_config", lambda config, **kwargs: config)
    monkeypatch.setattr(model_router, "get_byok_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=[]))
    probe = Mock(
        return_value={
            "acme/new-thinker": {
                "type": "chat",
                "supported_parameters": ["reasoning"],
                "reasoning": {"supported_efforts": levels},
            }
        }
    )
    monkeypatch.setattr(model_router, "probe_byok_provider_models", probe)
    routed = model_router.route_local_byok_model(name, job_store=SimpleNamespace(engine=object()), username="test")
    assert routed is not None
    assert routed.name == name
    probe.assert_called_once()


def test_interview_drops_stale_no_effort_pick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exclude an old measured pick after its effort metadata removes support.

    Args:
        monkeypatch: Replace the cached pick and prevent background requests.
    """
    old = _model(reasoning_efforts=[], featured=True, input_cost_per_token=1, output_cost_per_token=1)
    catalog = ModelCatalogResponse(providers=[], models=[old])
    monkeypatch.setattr(interview_model, "catalog_snapshot", lambda: catalog)
    monkeypatch.setattr(interview_model, "_pick", old.value)
    monkeypatch.setattr(interview_model, "_kick_refresh", lambda: None)
    monkeypatch.setattr(interview_model.settings, "interview_agent_model", "")
    monkeypatch.setattr(interview_model, "agent_model_id", lambda configured: "fallback")
    assert interview_model.small_candidates(catalog) == []
    assert interview_model.interview_model_id() == "fallback"
