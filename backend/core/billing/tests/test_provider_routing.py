"""Prove that a model's provider routing reaches OpenRouter and that Skynet's constraints only narrow it (SKY-961)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.api.errors import DomainError
from core.api.model_billing import normalize_model_token_sources
from core.billing.data_policy import apply_data_policy
from core.billing.openrouter_quotes import price_text_request
from core.billing.provider_routing import ProviderRoutingError, narrow_provider, provider_body, routed_extra
from core.billing.tests.test_openrouter_quotes import POLICY, REQUEST
from core.models import BlackboxRunRequest
from core.models.common import ModelConfig, ProviderRouting

CATALOG = {
    "id": "fixture/text",
    "endpoints": [
        {
            "tag": "deepinfra/fp8",
            "provider_name": "DeepInfra",
            "context_length": 1000,
            "pricing": {"prompt": "0.000001", "completion": "0.000002"},
        },
        {
            "tag": "together",
            "provider_name": "Together",
            "context_length": 1000,
            "pricing": {"prompt": "0.000002", "completion": "0.000004"},
        },
    ],
}


def _request(reflection: dict[str, Any]) -> BlackboxRunRequest:
    """Validate a repository run request with one reflection model.

    Args:
        reflection: The reflection model config.

    Returns:
        The validated request.
    """
    return BlackboxRunRequest.model_validate(
        {
            "objective": "optimize",
            "target": {"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}},
            "reflection_model_config": reflection,
            "scorer": {"kind": "python", "metric_code": "def score(output, expected):\n    return 1.0\n"},
        }
    )


def test_provider_body_sends_only_the_fields_the_user_set() -> None:
    """Send nothing for no routing, and only the non-default fields otherwise."""
    assert provider_body(None) == {}
    assert provider_body(ProviderRouting(only=["deepinfra"])) == {"only": ["deepinfra"]}
    routing = ProviderRouting(order=["a", "b"], ignore=["c"], allow_fallbacks=False, sort="price")
    assert provider_body(routing) == {"order": ["a", "b"], "ignore": ["c"], "allow_fallbacks": False, "sort": "price"}


def test_routing_rejects_unknown_sort_and_fields() -> None:
    """Refuse a sort OpenRouter does not have, and a field the object does not have."""
    with pytest.raises(ValidationError, match="'price', 'throughput' or 'latency'"):
        ProviderRouting.model_validate({"sort": "cheapest"})
    with pytest.raises(ValidationError):
        ProviderRouting.model_validate({"data_collection": "allow"})


def test_only_reaches_openrouter_with_the_data_policy() -> None:
    """Send ``provider.only=[x]`` for ``provider_routing.only=[x]``, with the owner's data policy on top."""
    request = _request({"name": "fixture/text", "token_source": "managed", "provider_routing": {"only": ["together"]}})
    normalize_model_token_sources(request)
    provider = request.reflection_model_settings.extra["extra_body"]["provider"]
    assert provider == {"only": ["together"]}
    routed = apply_data_policy({**REQUEST, "provider": provider}, "zdr")
    assert routed["provider"] == {"only": ["together"], "data_collection": "deny", "zdr": True}
    priced = price_text_request(routed, CATALOG, POLICY)
    assert priced.body["provider"]["only"] == ["together"]
    assert priced.body["provider"]["allow_fallbacks"] is False


def test_quote_keeps_order_and_sort_and_narrows_only() -> None:
    """The quote pins the endpoints the user allows and keeps the user's order and sort."""
    provider = provider_body(ProviderRouting(only=["deepinfra"], order=["deepinfra"], sort="throughput"))
    priced = price_text_request({**REQUEST, "provider": provider}, CATALOG, POLICY)
    assert priced.body["provider"]["only"] == ["deepinfra/fp8"]
    assert priced.body["provider"]["order"] == ["deepinfra"]
    assert priced.body["provider"]["sort"] == "throughput"


def test_no_routing_sends_the_same_request_and_drops_a_raw_provider() -> None:
    """A model with no routing sends no provider field, even when ``extra_body`` carried one."""
    plain = _request({"name": "fixture/text", "token_source": "managed", "extra": {"reasoning_effort": "high"}})
    normalize_model_token_sources(plain)
    assert plain.reflection_model_settings.extra == {"reasoning_effort": "high"}
    raw = _request(
        {
            "name": "fixture/text",
            "token_source": "managed",
            "extra": {"extra_body": {"provider": {"only": ["x"], "data_collection": "allow"}, "keep": 1}},
        }
    )
    normalize_model_token_sources(raw)
    assert raw.reflection_model_settings.extra == {"extra_body": {"keep": 1}}


@pytest.mark.parametrize(
    "config",
    [
        {"name": "anthropic/claude-x", "token_source": "byok", "byok_provider": "anthropic"},
        {"name": "subscription/claude/claude-x", "token_source": "subscription", "cli_provider": "claude"},
    ],
)
def test_routing_off_openrouter_is_refused(config: dict[str, Any]) -> None:
    """Refuse routing on a model whose calls do not go to OpenRouter, before any charge."""
    request = _request({**config, "provider_routing": {"only": ["x"]}})
    with pytest.raises(DomainError) as error:
        normalize_model_token_sources(request)
    assert error.value.code == "submission.byok_route_unsupported"


def test_byok_openrouter_key_keeps_routing() -> None:
    """Carry the routing for a model on the user's own OpenRouter key."""
    request = _request(
        {
            "name": "deepseek/deepseek-v4",
            "token_source": "byok",
            "byok_provider": "openrouter",
            "provider_routing": {"ignore": ["together"], "allow_fallbacks": False},
        }
    )
    normalize_model_token_sources(request)
    assert request.reflection_model_settings.extra["extra_body"]["provider"] == {
        "ignore": ["together"],
        "allow_fallbacks": False,
    }


def test_routed_extra_keeps_other_body_fields() -> None:
    """Replace only the provider field and keep the rest of ``extra_body``."""
    extra = {"extra_body": {"provider": {"only": ["a"]}, "reasoning": {"effort": "low"}}, "timeout": 5}
    result = routed_extra(extra, ProviderRouting(only=["b"]))
    assert result == {"extra_body": {"reasoning": {"effort": "low"}, "provider": {"only": ["b"]}}, "timeout": 5}
    assert extra["extra_body"]["provider"] == {"only": ["a"]}


def test_narrow_takes_the_intersection_and_keeps_no_fallbacks() -> None:
    """Keep the constraint's tags that the user's lists allow, and turn fallbacks off."""
    routing = {"only": ["anthropic", "groq"], "ignore": ["groq/fast"], "sort": "latency", "allow_fallbacks": True}
    narrowed = narrow_provider(routing, ("anthropic/fast", "groq/fast", "other/fast"), label="fast mode")
    assert narrowed == {
        "only": ["anthropic/fast"],
        "ignore": ["groq/fast"],
        "sort": "latency",
        "allow_fallbacks": False,
    }
    with pytest.raises(ProviderRoutingError, match="fast mode"):
        narrow_provider({"only": ["together"]}, ("anthropic/fast",), label="fast mode")


def test_model_config_without_routing_has_none() -> None:
    """Keep the old shape: a model config names no routing unless the user sets one."""
    assert ModelConfig(name="x").provider_routing is None
