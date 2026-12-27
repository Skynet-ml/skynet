"""Prove that a model's provider routing reaches OpenRouter and that Skynet's constraints only narrow it (SKY-961)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from core.api.errors import DomainError
from core.api.model_billing import normalize_model_token_sources
from core.billing.byok_upstreams import UPSTREAMS
from core.billing.model_dispatch import OpenRouterDispatcher
from core.billing.model_gateway import ROUTE_KEY, ModelGateway
from core.billing.openrouter_quotes import price_text_request
from core.billing.operation_pricing import ChargePolicy, UnpricedOperationError
from core.billing.provider_routing import ProviderRoutingError, narrow_provider, provider_body, without_provider
from core.billing.tests.test_openrouter_quotes import POLICY, REQUEST
from core.billing.tests.test_protected_dispatch import _runtime, database  # noqa: F401
from core.models import BlackboxRunRequest
from core.models.common import ModelConfig, ProviderRouting
from core.service_gateway.optimization.blackbox import service as blackbox_service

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


def _provider(sent: list[dict[str, Any]]) -> httpx.MockTransport:
    """Serve the fixture catalog and record each model request body, answered with a 404.

    Args:
        sent: Receives each POST body.

    Returns:
        The mock OpenRouter transport.
    """

    def handle(request: httpx.Request) -> httpx.Response:
        """Answer one catalog read or model call."""
        if request.method == "GET":
            return httpx.Response(200, json={"data": CATALOG})
        sent.append(json.loads(request.content))
        return httpx.Response(404, json={"error": {"message": "fixture"}})

    return httpx.MockTransport(handle)


def test_normalize_keeps_routing_on_the_config_and_out_of_extra() -> None:
    """Keep the routing in ``provider_routing``; the gateway route, not ``extra``, sends it."""
    request = _request({"name": "fixture/text", "token_source": "managed", "provider_routing": {"only": ["together"]}})
    normalize_model_token_sources(request)
    settings = request.reflection_model_settings
    assert settings is not None
    assert "extra_body" not in settings.extra
    assert provider_body(settings.provider_routing) == {"only": ["together"]}


def test_routed_models_pass_run_validation_after_normalize(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run with routing on the main and extra models passes the native proposer checks."""
    monkeypatch.setattr(blackbox_service, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)
    routed = {"token_source": "managed", "provider_routing": {"only": ["together"], "sort": "price"}}
    request = BlackboxRunRequest.model_validate(
        {
            "objective": "optimize",
            "target": {"kind": "repo", "repo": {"repository": "o/r", "editable_paths": ["src"]}},
            "scorer": {
                "kind": "python",
                "metric_code": "def score(output, expected):\n    return 1.0\n",
                "model": {"name": "fixture/judge", **routed},
            },
            "strategy": {"mode": "single", "engine": "shinka_evolve"},
            "max_cost_cents": 100,
            "reflection_model_config": {"name": "fixture/text", **routed},
            "extra_reflection_model_configs": [{"name": "fixture/other", **routed}],
        }
    )
    normalize_model_token_sources(request)
    blackbox_service.validate_blackbox_payload(request)


def test_route_forces_the_routing_under_the_data_policy_and_quote(database: Engine) -> None:  # noqa: F811
    """Replace the guest's provider field with the owner's routing, then add the data policy and the quote."""
    sent: list[dict[str, Any]] = []
    with httpx.Client(transport=_provider(sent)) as client:
        dispatcher = OpenRouterDispatcher(
            _runtime(database),
            api_key="private",
            model="fixture/text",
            role="optimization",
            policy=ChargePolicy("managed_model"),
            client=client,
            data_policy="zdr",
            provider_routing={"only": ["together"]},
        )
        dispatcher.dispatch("/chat/completions", {**REQUEST, "provider": {"only": ["deepinfra"]}})
    provider = sent[0]["provider"]
    assert provider["only"] == ["together"]
    assert provider["data_collection"] == "deny"
    assert provider["zdr"] is True
    assert provider["allow_fallbacks"] is False


def test_routing_off_openrouter_or_on_embeddings_is_refused_by_the_route(database: Engine) -> None:  # noqa: F811
    """A route cannot carry routing to a host or protocol that does not read it."""
    with httpx.Client() as client:
        common = {"api_key": "private", "model": "fixture/text", "role": "task", "client": client}
        with pytest.raises(UnpricedOperationError) as off_openrouter:
            OpenRouterDispatcher(
                _runtime(database),
                **common,
                policy=ChargePolicy("byok_model"),
                upstream=UPSTREAMS["anthropic"],
                provider_routing={"only": ["x"]},
            )
        with pytest.raises(UnpricedOperationError) as on_embeddings:
            OpenRouterDispatcher(
                _runtime(database),
                **common,
                policy=ChargePolicy("managed_model"),
                embeddings=True,
                provider_routing={"only": ["x"]},
            )
    assert off_openrouter.value.code == "submission.byok_route_unsupported"
    assert on_embeddings.value.code == "submission.byok_route_unsupported"


def test_scorer_model_route_sends_the_routing(database: Engine) -> None:  # noqa: F811
    """The scorer's model reaches OpenRouter through its gateway route, so the route sends its routing."""
    sent: list[dict[str, Any]] = []
    gateway = ModelGateway(_runtime(database))
    try:
        gateway._client.close()
        gateway._client = httpx.Client(transport=_provider(sent))
        scorer_model = {
            "name": "fixture/text",
            "token_source": "byok",
            "byok_provider": "openrouter",
            "extra": {"api_key": "private"},
            "provider_routing": {"ignore": ["deepinfra"], "allow_fallbacks": False},
        }
        payload = {
            "scorer": {"kind": "python", "metric_code": "def score(o, e):\n    return 1.0\n", "model": scorer_model}
        }
        protected = gateway.protect_payload(payload, managed_key="")
        route = protected["scorer"]["model"]["extra"][ROUTE_KEY]
        gateway._routes[route["token"]].dispatch(
            "/chat/completions", {**REQUEST, "model": route["model"], "provider": {"sort": "price"}}
        )
    finally:
        gateway.close()
    assert sent[0]["provider"] == {"ignore": ["deepinfra"], "allow_fallbacks": False}


def test_stored_subscription_route_is_refused(database: Engine) -> None:  # noqa: F811
    """Refuse a stored model on the removed CLI subscription source (SKY-1208)."""
    gateway = ModelGateway(_runtime(database))
    try:
        payload = {
            "model_config": {
                "name": "anthropic/claude-x",
                "token_source": "subscription",
                "provider_routing": {"only": ["anthropic"]},
            }
        }
        with pytest.raises(UnpricedOperationError, match="Unknown token source"):
            gateway.protect_payload(payload, managed_key="")
    finally:
        gateway.close()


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
    assert plain.reflection_model_settings is not None
    assert plain.reflection_model_settings.extra == {"reasoning_effort": "high"}
    raw = _request(
        {
            "name": "fixture/text",
            "token_source": "managed",
            "extra": {"extra_body": {"provider": {"only": ["x"], "data_collection": "allow"}, "keep": 1}},
        }
    )
    normalize_model_token_sources(raw)
    assert raw.reflection_model_settings is not None
    assert raw.reflection_model_settings.extra == {"extra_body": {"keep": 1}}


@pytest.mark.parametrize(
    "config",
    [
        {"name": "anthropic/claude-x", "token_source": "byok", "byok_provider": "anthropic"},
    ],
)
def test_routing_off_openrouter_is_refused(config: dict[str, Any]) -> None:
    """Refuse routing on a model whose calls do not go to OpenRouter, before any charge."""
    request = _request({**config, "provider_routing": {"only": ["x"]}})
    with pytest.raises(DomainError) as error:
        normalize_model_token_sources(request)
    assert error.value.code == "submission.byok_route_unsupported"


def test_byok_openrouter_key_keeps_routing() -> None:
    """Accept routing for a model on the user's own OpenRouter key, and keep it on the config."""
    request = _request(
        {
            "name": "deepseek/deepseek-v4",
            "token_source": "byok",
            "byok_provider": "openrouter",
            "provider_routing": {"ignore": ["together"], "allow_fallbacks": False},
        }
    )
    normalize_model_token_sources(request)
    settings = request.reflection_model_settings
    assert settings is not None
    assert "extra_body" not in settings.extra
    assert provider_body(settings.provider_routing) == {"ignore": ["together"], "allow_fallbacks": False}


def test_defaults_only_routing_is_not_refused_off_openrouter() -> None:
    """A routing object with only default fields routes nothing, so a BYOK model off OpenRouter keeps working."""
    request = _request(
        {"name": "anthropic/claude-x", "token_source": "byok", "byok_provider": "anthropic", "provider_routing": {}}
    )
    normalize_model_token_sources(request)


def test_without_provider_keeps_other_body_fields() -> None:
    """Drop only the provider field and keep the rest of ``extra_body``."""
    extra = {"extra_body": {"provider": {"only": ["a"]}, "reasoning": {"effort": "low"}}, "timeout": 5}
    assert without_provider(extra) == {"extra_body": {"reasoning": {"effort": "low"}}, "timeout": 5}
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
