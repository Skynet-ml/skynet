"""Unit tests for the model catalog DTOs and ``get_catalog`` helper."""

from __future__ import annotations

import time
from unittest.mock import patch

import litellm
import pytest

from ...config import settings
from ...service_gateway.agents import stored_tokenizers
from .. import model_catalog as mc
from ..errors import DomainError
from ..model_catalog import (  # type: ignore[attr-defined]
    CatalogModel,
    ModelCatalogResponse,
    _make_label,
    _provider_data_centers,
    get_catalog,
)


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("gpt-4o-mini", "gpt-4o-mini"),
        ("openai/gpt-4o-mini", "gpt-4o-mini"),
        ("together_ai/mistral-7b-instruct-v0.1", "mistral-7b-instruct-v0.1"),
        ("anthropic/claude-3-5-haiku-20241022", "claude-3-5-haiku-20241022"),
    ],
    ids=["no_prefix", "openai_prefix", "together_ai_prefix", "anthropic_prefix"],
)
def test_make_label_strips_provider_prefix(model_id: str, expected: str) -> None:
    """``_make_label`` strips known provider prefixes from a model id."""
    assert _make_label(model_id) == expected


def test_make_label_leaves_id_without_slash_untouched() -> None:
    """An id with no provider prefix is returned unchanged."""
    assert _make_label("gpt-4o") == "gpt-4o"


def test_get_catalog_returns_correct_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """``get_catalog`` returns a structured response of providers and models.

    Monkeypatches ``litellm.get_valid_models`` to avoid API keys and to make
    results deterministic. Asserts only structural invariants -- specific
    models change as LiteLLM updates its registry.
    """
    fake_cost: dict = dict(litellm.model_cost)
    fake_cost["fakeprovider-model-a"] = {
        "mode": "chat",
        "litellm_provider": "openrouter",
        "supports_reasoning": False,
        "max_input_tokens": 4096,
        "input_cost_per_token": 0,
        "output_cost_per_token": 0,
    }

    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["fakeprovider-model-a"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    assert isinstance(result, ModelCatalogResponse)
    assert isinstance(result.providers, list)
    assert isinstance(result.models, list)
    # The injected model should be available and visible
    values = [m.value for m in result.models]
    assert any("fakeprovider-model-a" in v for v in values)


def test_get_catalog_surfaces_per_token_costs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Positive LiteLLM per-token costs ride onto the catalog; zero/absent → None."""
    fake_cost: dict = {
        "priced-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "max_input_tokens": 4096,
            "input_cost_per_token": 1.5e-7,
            "output_cost_per_token": 6e-7,
        },
        "freebie-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "max_input_tokens": 4096,
            "input_cost_per_token": 0,  # zero/absent must surface as None, not free
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["priced-model", "freebie-model"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    by_value = {m.value: m for m in get_catalog().models}
    priced = by_value["openrouter/priced-model"]
    assert priced.input_cost_per_token == 1.5e-7
    assert priced.output_cost_per_token == 6e-7
    freebie = by_value["openrouter/freebie-model"]
    assert freebie.input_cost_per_token is None
    assert freebie.output_cost_per_token is None


def test_get_catalog_only_returns_available_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Models that aren't reported by ``get_valid_models`` are filtered out."""
    fake_cost: dict = {
        "only-in-registry": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 4096,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        }
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", list)
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    assert result.models == []


def test_get_catalog_deduplicates_dated_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dated variants are dropped when the base model id is also present.

    A dated variant (``gpt-4o-2024-08-06``) is excluded when the base name
    (``gpt-4o``) exists in the cost table.
    """
    fake_cost: dict = {
        "gpt-4o": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
        "gpt-4o-2024-08-06": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["gpt-4o", "gpt-4o-2024-08-06"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    values = [m.value for m in result.models]
    # Dated variant must not appear
    assert not any("2024-08-06" in v for v in values)
    # Base must appear
    assert any(v.endswith("gpt-4o") for v in values)


def test_get_catalog_filters_out_non_chat_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only chat-mode entries are relevant for DSPy LMs; others are filtered."""
    fake_cost: dict = {
        "text-embedding-ada-002": {
            "mode": "embedding",
            "litellm_provider": "openrouter",
            "max_input_tokens": 8192,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["text-embedding-ada-002"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    assert result.models == []


def test_get_catalog_propagates_supports_vision_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """``supports_vision`` is propagated from the cost table to the catalog."""
    fake_cost: dict = {
        "vision-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "supports_vision": True,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
        "text-only-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 8192,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["vision-model", "text-only-model"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    by_value = {m.value: m for m in result.models}
    assert by_value["openrouter/vision-model"].supports_vision is True
    assert by_value["openrouter/text-only-model"].supports_vision is False


def test_get_catalog_handles_valid_models_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure inside ``get_valid_models`` is swallowed into an empty list.

    If ``get_valid_models`` raises, the catalog returns an empty models list
    rather than propagating the exception.
    """
    fake_cost: dict = {
        "gpt-4o": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: (_ for _ in ()).throw(RuntimeError("API error")))
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    # Should not raise
    result = get_catalog()
    assert isinstance(result, ModelCatalogResponse)
    # model is not in valid_set so it's unavailable → filtered out
    assert result.models == []


def test_single_endpoint_provider_has_none_data_center(monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider with one endpoint emits exactly one entry, ``data_center=None``.

    Preserves the historical single-DC wire shape so existing clients keep
    working.
    """
    centers = _provider_data_centers("openrouter")
    assert len(centers) == 1
    assert centers[0].label is None

    fake_cost: dict = {
        "openrouter/vendor/chat-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        }
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["openrouter/vendor/chat-model"])
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    entries = [m for m in result.models if m.provider == "openrouter"]
    assert len(entries) == 1
    assert entries[0].data_center is None
    providers = [p for p in result.providers if p.slug == "openrouter"]
    assert len(providers) == 1
    assert providers[0].data_center is None


def test_platform_catalog_is_openrouter_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-OpenRouter providers never reach the hosted catalog.

    Other providers' keys may exist for non-LLM features (OpenAI powers
    Whisper dictation) and agent or embedding gateways may be configured —
    none may leak chat models into the platform-billed menu.
    """
    monkeypatch.setattr(settings, "generalist_agent_base_url", "https://llm.internal/v1")
    monkeypatch.setattr(settings, "embeddings_base_url", "https://embed.internal/v1")

    fake_cost: dict = {
        "gpt-4o": {
            "mode": "chat",
            "litellm_provider": "openai",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
        "claude-3-5-haiku": {
            "mode": "chat",
            "litellm_provider": "anthropic",
            "supports_reasoning": False,
            "max_input_tokens": 200000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
        "openrouter/vendor/chat-model": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 128000,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(
        litellm,
        "get_valid_models",
        lambda: ["gpt-4o", "claude-3-5-haiku", "openrouter/vendor/chat-model"],
    )
    monkeypatch.setattr(mc, "_probe_all_providers", dict)

    result = get_catalog()

    assert {m.provider for m in result.models} == {"openrouter"}
    assert {p.slug for p in result.providers} == {"openrouter"}


def test_configured_gateways_add_no_data_center(monkeypatch: pytest.MonkeyPatch) -> None:
    """Agent and embedding base URLs never surface as an extra provider endpoint."""
    monkeypatch.setattr(settings, "generalist_agent_base_url", "https://llm.internal/v1")
    monkeypatch.setattr(settings, "embeddings_base_url", "https://embed.internal/v1")

    centers = _provider_data_centers("openai")
    assert [(c.label, c.base_url) for c in centers] == [(None, "https://api.openai.com/v1")]


def test_get_catalog_adds_probe_only_models_with_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """Probe-reported models absent from LiteLLM's registry are added with metadata.

    Simulates an OpenRouter ``/models`` probe that returns two MiniMax models
    LiteLLM never listed: a vision/reasoning one and a text-only one. Both must
    appear in the catalog, provider-prefixed, with vision/thinking flags and the
    context window derived defensively from the raw probe item.
    """
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)

    probe = {
        ("openrouter", None): {
            "minimax/minimax-m3": {
                "id": "minimax/minimax-m3",
                "architecture": {
                    "input_modalities": ["text", "image", "video"],
                    "output_modalities": ["text"],
                },
                "supported_parameters": ["reasoning", "temperature"],
                "context_length": 200000,
            },
            "minimax/minimax-m2.7": {
                "id": "minimax/minimax-m2.7",
                "architecture": {
                    "input_modalities": ["text"],
                    "output_modalities": ["text"],
                },
                "supported_parameters": ["temperature"],
                "context_length": 100000,
            },
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    result = get_catalog()

    by_value = {m.value: m for m in result.models}
    assert "openrouter/minimax/minimax-m3" in by_value
    assert "openrouter/minimax/minimax-m2.7" in by_value

    m3 = by_value["openrouter/minimax/minimax-m3"]
    assert m3.supports_vision is True
    assert m3.supports_thinking is True
    assert m3.available is True
    assert m3.max_input_tokens == 200000
    assert m3.provider == "openrouter"
    assert m3.label == "minimax-m3"

    m27 = by_value["openrouter/minimax/minimax-m2.7"]
    assert m27.supports_vision is False
    assert m27.supports_thinking is False

    assert any(p.slug == "openrouter" for p in result.providers)


def test_get_catalog_carries_output_limit_and_default_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probed model carries its output limit, temperature support and recommended temperature."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    text_only = {"input_modalities": ["text"], "output_modalities": ["text"]}
    probe = {
        ("openrouter", None): {
            "moonshotai/kimi-k3": {
                "id": "moonshotai/kimi-k3",
                "architecture": text_only,
                "top_provider": {"max_completion_tokens": 65536},
                "default_parameters": {"temperature": 0.6},
                "supported_parameters": ["tools", "temperature"],
            },
            "acme/plain": {"id": "acme/plain", "architecture": text_only, "default_parameters": {}},
            "openai/reasoner": {
                "id": "openai/reasoner",
                "architecture": text_only,
                "supported_parameters": ["tools", "reasoning"],
            },
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    by_value = {m.value: m for m in get_catalog().models}

    kimi = by_value["openrouter/moonshotai/kimi-k3"]
    assert (kimi.max_output_tokens, kimi.default_temperature, kimi.takes_temperature) == (65536, 0.6, True)
    plain = by_value["openrouter/acme/plain"]
    assert (plain.max_output_tokens, plain.default_temperature, plain.takes_temperature) == (None, None, None)
    assert by_value["openrouter/openai/reasoner"].takes_temperature is False


@pytest.mark.parametrize(
    ("item", "tokens", "temperature"),
    [
        ({"top_provider": {"max_completion_tokens": 0}, "default_parameters": {"temperature": 3}}, None, None),
        ({"top_provider": {"max_completion_tokens": True}, "default_parameters": {"temperature": True}}, None, None),
        ({"max_output_tokens": 8192, "default_parameters": {"temperature": 1}}, 8192, 1.0),
        ({"top_provider": None, "default_parameters": None}, None, None),
    ],
)
def test_probe_item_output_limit_and_temperature_reject_bad_values(
    item: dict, tokens: int | None, temperature: float | None
) -> None:
    """Keep only a positive int limit and a 0-2 temperature; booleans and out-of-range values read as None."""
    assert mc._probe_item_max_output_tokens(item) == tokens
    assert mc._probe_item_default_temperature(item) == temperature


def test_get_catalog_surfaces_per_model_reasoning_efforts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each model carries the effort levels and default its probe item declares.

    Levels come back weakest first whatever order the provider lists them in,
    unknown levels are dropped, a reasoning model with no effort control gets
    an empty list, and a registry model the probe lists inherits its levels.
    """
    fake_cost: dict = {
        "openrouter/z-ai/glm-5.3": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
        }
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", list)

    probe = {
        ("openrouter", None): {
            "z-ai/glm-5.3": {
                "id": "z-ai/glm-5.3",
                "reasoning": {"supported_efforts": ["max", "high", "low"], "default_effort": "max"},
            },
            "anthropic/claude-haiku-4.5": {
                "id": "anthropic/claude-haiku-4.5",
                "supported_parameters": ["reasoning"],
                "reasoning": {"mandatory": True},
            },
            "openai/gpt-6-sol": {
                "id": "openai/gpt-6-sol",
                "supported_parameters": ["reasoning", "reasoning_effort"],
                "reasoning": {
                    "supported_efforts": ["max", "xhigh", "high", "medium", "low", "none", "ultra"],
                    "default_effort": "medium",
                    "default_enabled": True,
                },
            },
            "minimax/minimax-m3": {"id": "minimax/minimax-m3", "supported_parameters": ["reasoning"]},
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    by_value = {m.value: m for m in get_catalog().models}

    glm = by_value["openrouter/z-ai/glm-5.3"]
    assert glm.reasoning_efforts == ["low", "high", "max"]
    assert glm.default_reasoning_effort == "max"
    assert glm.supports_thinking is True

    sol = by_value["openrouter/openai/gpt-6-sol"]
    assert sol.reasoning_efforts == ["none", "low", "medium", "high", "xhigh", "max"]
    assert sol.default_reasoning_effort == "medium"
    assert sol.reasoning_mandatory is False
    assert sol.reasoning_default_enabled is True

    minimax = by_value["openrouter/minimax/minimax-m3"]
    assert minimax.supports_thinking is True
    assert minimax.reasoning_efforts == []
    assert minimax.default_reasoning_effort is None
    assert minimax.reasoning_mandatory is False
    assert minimax.reasoning_default_enabled is False

    haiku = by_value["openrouter/anthropic/claude-haiku-4.5"]
    assert haiku.reasoning_efforts == []
    assert haiku.reasoning_mandatory is True
    assert haiku.reasoning_default_enabled is True


def test_probe_item_reasoning_is_unknown_without_probe_data() -> None:
    """A model the probe never described reports unknown controls, not an empty ladder."""
    assert set(mc._probe_item_reasoning({}).values()) == {None}


def test_get_catalog_trusts_the_probe_over_the_registry_reasoning_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry model the probe lists without reasoning is not offered thinking."""
    fake_cost: dict = {
        "openrouter/acme/chat-1": {"mode": "chat", "litellm_provider": "openrouter", "supports_reasoning": True}
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", list)
    probe = {("openrouter", None): {"acme/chat-1": {"id": "acme/chat-1", "supported_parameters": ["tools"]}}}
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    model = next(m for m in get_catalog().models if m.value == "openrouter/acme/chat-1")
    assert model.supports_thinking is False
    assert model.reasoning_efforts == []


def test_get_catalog_skips_non_text_probe_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe item whose output modalities lack ``"text"`` is skipped.

    An embedding/image model (output_modalities without ``"text"``) must not
    leak into the chat catalog, while an item with no modality info defaults
    to being included.
    """
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)

    probe = {
        ("openrouter", None): {
            "vendor/image-gen": {
                "id": "vendor/image-gen",
                "architecture": {"input_modalities": ["text"], "output_modalities": ["image"]},
            },
            "vendor/bare-chat": {"id": "vendor/bare-chat"},
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    result = get_catalog()

    values = {m.value for m in result.models}
    assert "openrouter/vendor/image-gen" not in values
    assert "openrouter/vendor/bare-chat" in values


def test_get_catalog_does_not_duplicate_registry_models_from_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model present in both the registry and the probe is emitted only once."""
    fake_cost: dict = {
        "openrouter/vendor/known": {
            "mode": "chat",
            "litellm_provider": "openrouter",
            "supports_reasoning": False,
            "max_input_tokens": 8192,
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        }
    }
    monkeypatch.setattr(litellm, "model_cost", fake_cost)
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["openrouter/vendor/known"])

    probe = {
        ("openrouter", None): {
            "vendor/known": {"id": "vendor/known", "context_length": 999999},
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    result = get_catalog()

    matches = [m for m in result.models if m.value == "openrouter/vendor/known"]
    assert len(matches) == 1


def test_background_refresh_clears_flag_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed background refresh releases the in-flight guard so it can re-trigger.

    Regression: the guard was only cleared on the success path, so one transient
    failure wedged ``_refresh_in_flight`` True and disabled background refresh for
    the rest of the process's life.
    """

    def boom() -> mc.ModelCatalogResponse:
        """Fail as an unreachable catalog source does."""
        raise RuntimeError("catalog source unreachable")

    monkeypatch.setattr(mc, "get_catalog", boom)
    monkeypatch.setattr(mc, "_refresh_in_flight", True, raising=False)
    mc._refresh_catalog_in_background()
    assert mc._refresh_in_flight is False


def test_background_refresh_swaps_cache_and_clears_flag_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful refresh swaps the fresh snapshot in and releases the guard."""
    fresh = mc.ModelCatalogResponse(providers=[], models=[])
    prev = mc._cached_response
    monkeypatch.setattr(mc, "get_catalog", lambda: fresh)
    monkeypatch.setattr(mc, "_refresh_in_flight", True, raising=False)
    try:
        mc._refresh_catalog_in_background()
        assert mc._cached_response is fresh
        assert mc._refresh_in_flight is False
    finally:
        mc._cached_response = prev


def test_probe_byok_provider_models_uses_native_listing_with_user_key() -> None:
    """A user's own key is presented to the provider's native ``/models`` URL."""
    with patch.object(mc, "_fetch_models_index", return_value={"gpt-4o": {}}) as fetch:
        assert mc.probe_byok_provider_models("openai", "sk-user") == {"gpt-4o": {}}
    fetch.assert_called_once_with("openai", "https://api.openai.com/v1/models", "sk-user")


def test_probe_byok_provider_models_skips_unknown_providers() -> None:
    """An unknown provider returns ``None`` so the static list stands."""
    with patch.object(mc, "_fetch_json") as fetch:
        assert mc.probe_byok_provider_models("not-a-provider", "sk-user") is None
    fetch.assert_not_called()


def test_probe_byok_anthropic_uses_native_listing() -> None:
    """Anthropic's own listing is read with its key header and every model counts as chat."""
    body = {"data": [{"id": "claude-opus-5-5", "type": "model"}]}
    with patch.object(mc, "_fetch_json", return_value=body) as fetch:
        assert mc.probe_byok_provider_models("anthropic", "sk-ant") == {"claude-opus-5-5": {"type": "chat"}}
    assert fetch.call_args.args[2]["x-api-key"] == "sk-ant"


def test_probe_byok_gemini_keeps_only_chat_models() -> None:
    """Gemini's listing drops embedders, image and speech models, and strips the ``models/`` prefix."""
    body = {
        "models": [
            {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"], "thinking": True},
            {"name": "models/gemini-3.8-flash-image", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-embedding-2", "supportedGenerationMethods": ["embedContent"]},
        ]
    }
    with patch.object(mc, "_fetch_json", return_value=body):
        index = mc.probe_byok_provider_models("gemini", "g-key")
    assert index is not None
    assert list(index) == ["gemini-3.8-flash"]
    assert index["gemini-3.8-flash"]["supports_reasoning"] is True


def test_probe_byok_native_listing_failure_returns_none() -> None:
    """A failed native listing falls back to the static registry."""
    with patch.object(mc, "_fetch_json", return_value=None):
        assert mc.probe_byok_provider_models("cohere_chat", "co-key") is None


_DAY = 24 * 3600
_NOW = 1_800_000_000


def _listed(created: int, *, score: float | None = None, **extra: object) -> dict:
    """Build an OpenRouter-shaped listing item for the featured heuristic.

    Args:
        created: Release time as a unix timestamp.
        score: Artificial Analysis intelligence index, when benchmarked.
        **extra: Fields that override the defaults.

    Returns:
        A probe item that passes every featured filter unless overridden.
    """
    item: dict = {
        "created": created,
        "architecture": {"output_modalities": ["text"]},
        "supported_parameters": ["tools", "reasoning"],
        "pricing": {"prompt": "0.000001", "completion": "0.000004"},
    }
    if score is not None:
        item["benchmarks"] = {"artificial_analysis": {"intelligence_index": score}}
    item.update(extra)
    return item


def test_featured_picks_newest_release_of_each_model_line() -> None:
    """Each line contributes its newest release; older versions and variants drop."""
    listing = {
        "acme/opus-5.5": _listed(_NOW, score=60),
        "acme/opus-5": _listed(_NOW - 60 * _DAY, score=55),
        "acme/haiku-4.5": _listed(_NOW - 300 * _DAY, score=40, pricing={"prompt": "0.0000002"}),
        "acme/opus-5.5-pro": _listed(_NOW),
        "acme/opus-5.5:free": _listed(_NOW, score=60),
        "acme/relic-1": _listed(_NOW - 400 * _DAY, score=30),
        "acme/painter-2": _listed(_NOW, score=50, architecture={"output_modalities": ["image", "text"]}),
        "acme/open-27b": _listed(_NOW, score=45),
    }
    assert mc._featured_probe_ids(listing) == {"acme/opus-5.5", "acme/haiku-4.5"}


def test_featured_skips_models_far_behind_the_frontier() -> None:
    """A model scoring under the bar's share of the best benchmark is not featured."""
    listing = {
        "lead/big-2": _listed(_NOW, score=60),
        "tail/small-1": _listed(_NOW, score=20),
    }
    assert mc._featured_probe_ids(listing) == {"lead/big-2"}


def test_featured_is_empty_without_benchmarks() -> None:
    """A listing without release dates or benchmarks features nothing."""
    assert mc._featured_probe_ids({"gw/model": {"id": "gw/model"}}) == set()


def test_featured_caps_each_lab() -> None:
    """A lab with many live lines contributes at most the cap, newest first."""
    listing = {f"acme/line{chr(97 + i)}-1": _listed(_NOW - i * _DAY, score=50) for i in range(6)}
    assert mc._featured_probe_ids(listing) == {f"acme/line{chr(97 + i)}-1" for i in range(mc._FEATURED_PER_LAB)}


def test_get_catalog_flags_featured_and_prices_probe_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Probe-only models carry the featured flag and their listed prices."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    probe = {
        ("openrouter", None): {
            "acme/opus-5.5": _listed(_NOW, score=60),
            "acme/haiku-4": _listed(_NOW - _DAY, score=20),
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    by_value = {m.value: m for m in get_catalog().models}
    assert by_value["openrouter/acme/opus-5.5"].featured is True
    assert by_value["openrouter/acme/haiku-4"].featured is False
    assert by_value["openrouter/acme/opus-5.5"].input_cost_per_token == pytest.approx(1e-6)
    assert by_value["openrouter/acme/opus-5.5"].output_cost_per_token == pytest.approx(4e-6)


def test_byok_models_borrow_reasoning_from_their_openrouter_twin(monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry id with dashes and a date matches the dotted OpenRouter id."""
    twin = CatalogModel(
        value="openrouter/anthropic/claude-opus-4.5",
        label="anthropic/claude-opus-4.5",
        provider="openrouter",
        supports_thinking=True,
        reasoning_efforts=["low", "medium", "high"],
        default_reasoning_effort="high",
        reasoning_mandatory=True,
        reasoning_default_enabled=True,
        available=True,
    )
    monkeypatch.setattr(mc, "_cached_response", ModelCatalogResponse(providers=[], models=[twin]))
    byok = CatalogModel(
        value="anthropic/claude-opus-4-5-20251101",
        label="claude-opus-4-5-20251101",
        provider="anthropic",
        available=True,
    )
    unknown = CatalogModel(value="anthropic/claude-mystery", label="claude-mystery", provider="anthropic")

    enriched, untouched = mc.with_platform_reasoning([byok, unknown])
    assert enriched.supports_thinking is True
    assert enriched.reasoning_efforts == ["low", "medium", "high"]
    assert enriched.default_reasoning_effort == "high"
    assert enriched.reasoning_mandatory is True
    assert untouched is unknown


def test_featured_drops_models_beaten_on_score_and_price() -> None:
    """A lab's model that another of its models beats on score and price is redundant."""
    listing = {
        "acme/ultra-2": _listed(_NOW, score=60, pricing={"prompt": "0.000004"}),
        "acme/max-1": _listed(_NOW, score=55, pricing={"prompt": "0.00001"}),
        "acme/flash-3": _listed(_NOW, score=45, pricing={"prompt": "0.0000003"}),
    }
    assert mc._featured_probe_ids(listing) == {"acme/ultra-2", "acme/flash-3"}


def test_featured_new_release_inherits_its_lines_score() -> None:
    """An unbenchmarked new release replaces its benchmarked predecessor on release day."""
    listing = {
        "acme/spark-1.2": _listed(_NOW - 30 * _DAY, score=50),
        "acme/spark-1.3": _listed(_NOW),
        "acme/novel-1": _listed(_NOW),
    }
    assert mc._featured_probe_ids(listing) == {"acme/spark-1.3"}


def test_best_value_default_prefers_score_per_dollar_among_default_thinkers() -> None:
    """The default is the featured default-on thinker with the best score per input dollar."""
    thinks = {"reasoning": {"default_enabled": True}}
    listing = {
        "acme/ultra-2": _listed(_NOW, score=60, pricing={"prompt": "0.000004"}, **thinks),
        "acme/flash-3": _listed(_NOW, score=45, pricing={"prompt": "0.0000003"}, **thinks),
        "beta/cheap-1": _listed(_NOW, score=44, pricing={"prompt": "0.0000001"}),
        "beta/mid-2": _listed(_NOW, score=50, pricing={"prompt": "0.000001"}, **thinks),
    }
    featured = mc._featured_probe_ids(listing)
    assert "beta/cheap-1" in featured
    winner = mc._best_value_probe_id(listing, featured)
    assert winner is not None
    assert winner[0] == "acme/flash-3"


def test_lab_tier_ranks_top_labs_first_and_chinese_labs_last() -> None:
    """The tier reads the vendor out of catalog values, probe ids and direct-provider ids alike."""
    assert mc.lab_tier("openrouter/anthropic/claude-haiku-5.5") == 0
    assert mc.lab_tier("openai/gpt-6-luna") == 0
    assert mc.lab_tier("openrouter/google/gemini-3.8-flash") == 0
    assert mc.lab_tier("openrouter/x-ai/grok-4.7") == 1
    assert mc.lab_tier("openrouter/meta/muse-spark-1.3") == 1
    assert mc.lab_tier("openrouter/z-ai/glm-5.3-flash") == 2
    assert mc.lab_tier("deepseek/deepseek-v4.1-flash") == 2
    assert mc.lab_tier("openrouter/moonshotai/kimi-k3") == 2
    assert mc.lab_tier("openrouter/qwen/qwen3.8-max-0902") == 2


def test_best_value_prefers_a_top_lab_over_a_cheaper_chinese_lab() -> None:
    """Lab tier ranks before score per dollar, so a far cheaper Chinese model loses to a top lab's."""
    thinks = {"reasoning": {"default_enabled": True}}
    listing = {
        "z-ai/glm-flash": _listed(_NOW, score=42, pricing={"prompt": "0.00000003"}, **thinks),
        "acme/mid-1": _listed(_NOW, score=46, pricing={"prompt": "0.0000002"}, **thinks),
        "openai/luna": _listed(_NOW, score=38, pricing={"prompt": "0.0000001"}, **thinks),
        "openai/sol": _listed(_NOW, score=52, pricing={"prompt": "0.000002"}, **thinks),
    }
    featured = mc._featured_probe_ids(listing)
    assert {"z-ai/glm-flash", "acme/mid-1", "openai/luna"} <= featured
    winner = mc._best_value_probe_id(listing, featured)
    assert winner is not None
    assert winner[0] == "openai/luna"

    without_top = {k: v for k, v in listing.items() if not k.startswith("openai/")}
    winner = mc._best_value_probe_id(without_top, mc._featured_probe_ids(without_top))
    assert winner is not None
    assert winner[0] == "acme/mid-1"


def test_best_value_default_on_the_current_listing_is_claude_haiku() -> None:
    """On today's featured models the default leaves GLM 5.3 Flash for Claude Haiku 5.5.

    Haiku only thinks on request, but it can reason, and an unpicked effort
    sends it low (see ``default_effort_for``), so it qualifies and wins the
    top labs on score per dollar.
    """
    thinks = {"reasoning": {"default_enabled": True}}
    opt_in = {"reasoning": {"supported_efforts": ["low", "medium", "high"]}}
    listing = {
        "anthropic/claude-haiku-5.5": _listed(_NOW, score=43.4, pricing={"prompt": "0.0000001"}, **opt_in),
        "anthropic/claude-sonnet-5.5": _listed(_NOW, score=56.0, pricing={"prompt": "0.000002"}, **thinks),
        "openai/gpt-6-luna": _listed(_NOW, score=38.1, pricing={"prompt": "0.0000001"}, **thinks),
        "openai/gpt-6.1-sol": _listed(_NOW, score=51.8, pricing={"prompt": "0.000002"}, **thinks),
        "google/gemini-3.8-flash": _listed(_NOW, score=40.9, pricing={"prompt": "0.00000075"}, **thinks),
        "z-ai/glm-5.3-flash": _listed(_NOW, score=41.8, pricing={"prompt": "0.0000000261"}, **thinks),
        "deepseek/deepseek-v4.1-flash": _listed(_NOW, score=39.5, pricing={"prompt": "0.00000015"}, **thinks),
    }
    winner = mc._best_value_probe_id(listing, set(listing))
    assert winner is not None
    assert winner[0] == "anthropic/claude-haiku-5.5"


def test_best_value_default_is_none_without_default_thinkers() -> None:
    """No featured model can reason, so no default is flagged."""
    listing = {"acme/ultra-2": _listed(_NOW, score=60)}
    assert mc._best_value_probe_id(listing, mc._featured_probe_ids(listing)) is None


def test_strongest_is_the_highest_index_default_thinker() -> None:
    """Strongest skips featured models that do not think by default, however high they score."""
    thinks = {"reasoning": {"default_enabled": True}}
    listing = {
        "acme/ultra-2": _listed(_NOW, score=60, pricing={"prompt": "0.000004"}, **thinks),
        "acme/flash-3": _listed(_NOW, score=45, pricing={"prompt": "0.0000003"}, **thinks),
        "beta/genius-1": _listed(_NOW, score=70),
    }
    featured = mc._featured_probe_ids(listing)
    assert "beta/genius-1" in featured
    assert mc._strongest_probe_id(listing, featured) == ("acme/ultra-2", 60)


def test_strongest_new_release_inherits_its_predecessors_score() -> None:
    """An unbenchmarked new release carries its line's score and takes strongest on release day."""
    thinks = {"reasoning": {"default_enabled": True}}
    listing = {
        "acme/ultra-2": _listed(_NOW - 30 * _DAY, score=60, **thinks),
        "acme/ultra-3": _listed(_NOW, **thinks),
        "beta/mid-2": _listed(_NOW, score=55, **thinks),
    }
    featured = mc._featured_probe_ids(listing)
    assert mc._intelligence_by_probe_id(listing)["acme/ultra-3"] == 60
    assert mc._strongest_probe_id(listing, featured) == ("acme/ultra-3", 60)


def test_strongest_is_none_without_default_thinkers() -> None:
    """No featured model reasons by default, so nothing is strongest."""
    listing = {"acme/ultra-2": _listed(_NOW, score=60)}
    assert mc._strongest_probe_id(listing, mc._featured_probe_ids(listing)) is None


def test_get_catalog_flags_one_strongest_and_carries_indexes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exactly one model is strongest, and an inherited score reaches the catalog entry."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    thinks = {"reasoning": {"default_enabled": True}}
    probe = {
        ("openrouter", None): {
            "acme/ultra-2": _listed(_NOW - 30 * _DAY, score=60, **thinks),
            "acme/ultra-3": _listed(_NOW, **thinks),
            "beta/mid-2": _listed(_NOW, score=55, pricing={"prompt": "0.0000002"}, **thinks),
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    by_value = {m.value: m for m in get_catalog().models}
    assert [v for v, m in by_value.items() if m.is_strongest] == ["openrouter/acme/ultra-3"]
    assert by_value["openrouter/acme/ultra-3"].intelligence_index == 60
    assert by_value["openrouter/beta/mid-2"].intelligence_index == 55
    assert by_value["openrouter/beta/mid-2"].is_default is True
    assert all(m.artificial_analysis_url is None for m in by_value.values())


def test_practical_keeps_recent_usable_models_with_or_without_a_benchmark() -> None:
    """Recent usable chat models stay, benchmarked or not; old, tool-less, media and free twins drop."""
    listing = {
        "acme/opus-5.5": _listed(_NOW, score=60),
        "acme/opus-5.6": _listed(_NOW),
        "acme/opus-5": _listed(_NOW - 60 * _DAY),
        "hobby/finetune-7": _listed(_NOW),
        "acme/lyria-3": _listed(_NOW, architecture={"output_modalities": ["text", "audio"]}),
        "acme/notools-1": _listed(_NOW, score=50, supported_parameters=["reasoning"]),
        "acme/ancient-1": _listed(_NOW - 800 * _DAY, score=40),
        "acme/opus-5.5:free": _listed(_NOW, score=60),
    }
    assert mc._practical_probe_ids(listing) == {"acme/opus-5.5", "acme/opus-5.6", "acme/opus-5", "hobby/finetune-7"}


def test_practical_keeps_everything_without_release_dates() -> None:
    """A gateway listing that carries no release dates is not filtered at all."""
    undated = {key: value for key, value in _listed(_NOW).items() if key != "created"}
    assert mc._practical_probe_ids({"gw/model": undated}) is None


def test_get_catalog_hides_impractical_models_but_keeps_listed_ones_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide an old listed model from the menus, but keep a stored pick of it valid."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    probe = {
        ("openrouter", None): {
            "acme/opus-5.5": _listed(_NOW, score=60),
            "hobby/finetune-7": _listed(_NOW - 800 * _DAY),
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    catalog = get_catalog()
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: catalog)

    assert [m.value for m in catalog.models] == ["openrouter/acme/opus-5.5"]
    mc.require_known_model("openrouter/hobby/finetune-7")
    with pytest.raises(DomainError):
        mc.require_known_model("openrouter/hobby/never-listed")


def test_a_model_without_effort_control_stays_in_the_menus(monkeypatch: pytest.MonkeyPatch) -> None:
    """A listed model without an effort control stays in the menus and passes validation."""
    plain = CatalogModel(value="openrouter/vendor/plain", label="plain", provider="openrouter", available=True)
    thinker = CatalogModel(
        value="openrouter/vendor/thinker",
        label="thinker",
        provider="openrouter",
        available=True,
        supports_thinking=True,
    )
    monkeypatch.setattr(mc, "_cached_response", ModelCatalogResponse(providers=[], models=[plain, thinker]))
    monkeypatch.setattr(mc, "_cached_at_monotonic", float("inf"))

    assert [m.value for m in mc.get_catalog_cached().models] == ["openrouter/vendor/plain", "openrouter/vendor/thinker"]
    mc.require_known_model("openrouter/vendor/plain")
    mc.require_known_model("openrouter/vendor/plain", role="judge")


def test_the_lowest_effort_from_low_is_shared_by_the_unpicked_effort() -> None:
    """Below-``low`` efforts are skipped, and a model that thinks by default still gets its catalog default."""

    def row(**reasoning: object) -> CatalogModel:
        """Build one catalog row with the given reasoning fields.

        Args:
            **reasoning: Reasoning fields of the row.

        Returns:
            The row.
        """
        return CatalogModel(value="openrouter/vendor/m", label="m", provider="openrouter", **reasoning)

    on_request = row(reasoning_efforts=["minimal", "low", "high"], reasoning_default_enabled=False)
    assert mc.lowest_effort_from_low(on_request) == "low"
    assert mc.unpicked_effort(on_request) == "low"
    assert mc.lowest_effort_from_low(row(reasoning_efforts=["minimal"])) is None
    assert mc.lowest_effort_from_low(row()) is None
    by_default = row(
        reasoning_efforts=["minimal", "low", "high"], reasoning_default_enabled=True, default_reasoning_effort="high"
    )
    assert mc.lowest_effort_from_low(by_default) == "low"
    assert mc.unpicked_effort(by_default) == "high"


_JEV = "openrouter/typesafe/jev-router"


@pytest.mark.parametrize("role", ["hook", "judge"])
def test_jev_is_selectable_for_the_classifier_roles(monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    """TypeSafe Jev passes validation for the hook and judge roles."""
    kept = CatalogModel(value="openrouter/acme/opus-5.5", label="opus-5.5", provider="openrouter", available=True)
    catalog = ModelCatalogResponse(providers=[], models=[kept])
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: catalog)

    mc.require_known_model(_JEV, role=role)


@pytest.mark.parametrize("role", [None, "agent", "optimizer", "metric"])
def test_jev_stays_hidden_for_every_other_role(monkeypatch: pytest.MonkeyPatch, role: str | None) -> None:
    """Every other role, and a call that names no role, refuses Jev."""
    kept = CatalogModel(value="openrouter/acme/opus-5.5", label="opus-5.5", provider="openrouter", available=True)
    catalog = ModelCatalogResponse(providers=[], models=[kept])
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: catalog)

    with pytest.raises(mc.DomainError):
        mc.require_known_model(_JEV, role=role)


def test_the_auto_review_decision_model_passes_only_for_its_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """The auto-review role accepts its decision model; no other role does, and it accepts no other model."""
    kept = CatalogModel(value="openrouter/acme/opus-5.5", label="opus-5.5", provider="openrouter", available=True)
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=[kept]))

    mc.require_known_model(mc.AUTO_REVIEW_MODEL, role=mc.AUTO_REVIEW_ROLE)

    for role in (None, "agent", "hook", "judge"):
        with pytest.raises(mc.DomainError):
            mc.require_known_model(mc.AUTO_REVIEW_MODEL, role=role)
    for other in (_JEV, "openrouter/typesafe/jev-1.13"):
        with pytest.raises(mc.DomainError):
            mc.require_known_model(other, role=mc.AUTO_REVIEW_ROLE)


def test_classifier_roles_do_not_unlock_other_routers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The classifier exception names Jev only; other routers stay refused for the judge."""
    empty = ModelCatalogResponse(providers=[], models=[])
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: empty)

    with pytest.raises(mc.DomainError):
        mc.require_known_model("openrouter/other/some-router", role="judge")


def test_unpriced_routers_never_reach_the_menu_or_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Routers that list no price stay out of the menu and fail validation for normal roles."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    probe = {
        ("openrouter", None): {
            "acme/opus-5.5": _listed(_NOW, score=60),
            "openrouter/auto": _listed(_NOW, pricing={"prompt": "-1", "completion": "-1"}),
            "typesafe/jev-router": _listed(_NOW, pricing={"prompt": "0", "completion": "0"}),
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    catalog = get_catalog()
    monkeypatch.setattr(mc, "get_catalog_cached", lambda: catalog)

    assert [m.value for m in catalog.models] == ["openrouter/acme/opus-5.5"]
    for router in ("openrouter/openrouter/auto", _JEV):
        assert not mc.is_hidden_model(router)
        with pytest.raises(DomainError):
            mc.require_known_model(router)
    mc.require_known_model(_JEV, role="judge")


def test_free_list_holds_runnable_openrouter_free_models_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The free list names usable :free models, never runs them on the platform, and skips the rest."""
    monkeypatch.setattr(litellm, "model_cost", {})
    monkeypatch.setattr(litellm, "get_valid_models", list)
    probe = {
        ("openrouter", None): {
            "acme/opus-5.5": _listed(_NOW, score=60),
            "acme/opus-5.5:free": _listed(_NOW, score=60, name="Acme: Opus 5.5 (free)"),
            "acme/chat-1:free": _listed(_NOW, supported_parameters=["tools"]),
            "acme/notools:free": _listed(_NOW, supported_parameters=["reasoning"]),
            "acme/painter:free": _listed(_NOW, architecture={"output_modalities": ["image", "text"]}),
            "~acme/opus-latest:free": _listed(_NOW),
        }
    }
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: probe)

    catalog = get_catalog()

    # chat-1 has no effort control; it still lists, after the scored model.
    assert [m.value for m in catalog.free] == ["openrouter/acme/opus-5.5:free", "openrouter/acme/chat-1:free"]
    assert catalog.free[0].available is False
    assert catalog.free[0].byok_provider == "openrouter"
    assert catalog.free[0].intelligence_index == 60
    assert [m.value for m in catalog.models] == ["openrouter/acme/opus-5.5"]


_REGISTRY_ENTRY = {
    "mode": "chat",
    "litellm_provider": "openrouter",
    "max_input_tokens": 8192,
    "input_cost_per_token": 1e-6,
    "output_cost_per_token": 1e-6,
}


@pytest.fixture
def listed_models(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Serve one live OpenRouter listing, with ``maker/gone`` also in LiteLLM's registry.

    Returns:
        The listing, for the test to change.
    """
    listing = {
        "maker/gone": _listed(_NOW, score=60, hugging_face_id="Maker/Gone"),
        "maker/gone:free": _listed(_NOW, hugging_face_id="Maker/Gone"),
        "maker/open": _listed(_NOW, score=60, hugging_face_id="Maker/Open"),
        "maker/closed": _listed(_NOW, score=60, hugging_face_id=""),
    }
    monkeypatch.setattr(litellm, "model_cost", {"openrouter/maker/gone": _REGISTRY_ENTRY})
    monkeypatch.setattr(litellm, "get_valid_models", lambda: ["openrouter/maker/gone"])
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: {("openrouter", None): dict(listing)})
    monkeypatch.setattr(mc, "_cached_response", None)
    monkeypatch.setattr(mc, "_byok_cached", None)
    monkeypatch.setattr(mc, "_byok_enriched", None)
    monkeypatch.setattr(stored_tokenizers, "_hidden", {})
    return listing


def test_a_model_with_no_usable_tokenizer_is_in_no_list(
    listed_models: dict[str, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The picker, the own-key lists and the check of a request all leave it out, and it comes back by itself."""
    own_key = patch.object(mc, "_fetch_models_index", side_effect=lambda *_args: dict(listed_models))
    stored_tokenizers.hide_models({"maker/gone": "Maker/Gone", "maker/closed": "Maker/Closed"})
    hidden = get_catalog()
    assert {model.value for model in hidden.models} == {"openrouter/maker/open", "openrouter/maker/closed"}
    assert hidden.free == []
    with own_key:
        assert set(mc.probe_byok_provider_models("openrouter", "sk-user") or {}) == {"maker/open", "maker/closed"}
    assert mc.get_byok_catalog_cached().models == []
    monkeypatch.setattr(mc, "_cached_response", hidden)
    monkeypatch.setattr(mc, "_cached_at_monotonic", time.monotonic())
    with pytest.raises(DomainError) as refused:
        mc.require_known_model("openrouter/maker/gone")
    assert (refused.value.code, refused.value.status_code) == ("models.unknown_model", 422)

    stored_tokenizers.hide_models({})
    refreshes: list[bool] = []
    monkeypatch.setattr(mc, "_refresh_in_flight", False)
    monkeypatch.setattr(mc, "_refresh_catalog_in_background", lambda: refreshes.append(True))
    mc.get_catalog_cached()
    for _ in range(100):
        if refreshes:
            break
        time.sleep(0.01)
    assert refreshes == [True]
    assert "openrouter/maker/gone" in {model.value for model in get_catalog().models}
    with own_key:
        assert "maker/gone" in (mc.probe_byok_provider_models("openrouter", "sk-user") or {})
    assert [model.value for model in mc.get_byok_catalog_cached().models] == ["openrouter/maker/gone"]


def test_a_hidden_model_stays_out_while_openrouter_does_not_answer(
    listed_models: dict[str, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a live listing the registry fills the list, and it holds the model too."""
    monkeypatch.setattr(mc, "_probe_all_providers", lambda: {("openrouter", None): None})
    assert [model.value for model in get_catalog().models] == ["openrouter/maker/gone"]
    stored_tokenizers.hide_models({"maker/gone": "Maker/Gone"})
    assert get_catalog().models == []


def test_a_model_that_moved_to_another_repository_is_listed(listed_models: dict[str, dict]) -> None:
    """Nobody looked at the new repository yet."""
    stored_tokenizers.hide_models({"maker/gone": "Maker/Gone"})
    listed_models["maker/gone"]["hugging_face_id"] = "Maker/New"
    assert "openrouter/maker/gone" in {model.value for model in get_catalog().models}


def test_the_mac_app_takes_the_hidden_models_of_the_hosted_app(
    listed_models: dict[str, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Mac app has no table of its own. A hosted app that does not answer changes nothing."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.example.test")
    monkeypatch.setattr(mc, "_fetch_models_index", lambda *_args: dict(listed_models))
    answers = iter([{"without_tokenizer": {"maker/gone": "Maker/Gone"}}, None, {"models": []}])
    asked: list[tuple] = []

    def answer(*args: object) -> object:
        """Give the hosted app's next answer.

        Args:
            *args: The request.

        Returns:
            The answer.
        """
        asked.append(args)
        return next(answers)

    monkeypatch.setattr(mc, "_fetch_json", answer)
    for _ in range(3):
        assert set(mc.probe_byok_provider_models("openrouter", "sk-user") or {}) == {"maker/open", "maker/closed"}
    # The user's key never goes to the hosted app.
    assert asked == [("skynet", "https://api.example.test/models", {})] * 3
