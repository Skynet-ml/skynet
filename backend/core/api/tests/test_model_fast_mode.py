"""Verify priority and Ultrafast discovery, composer routing, and the actual price reservation."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api import model_fast_mode as fast
from core.api.model_catalog import CatalogModel, ModelCatalogResponse
from core.api.routers import models as models_router
from core.api.routers.models import create_models_router
from core.api.tests.conftest import bypass_auth
from core.billing.openrouter_quotes import price_text_request
from core.billing.provider_routing import ProviderRoutingError
from core.billing.tests.test_openrouter_quotes import FAST_CATALOG, POLICY, REQUEST, ULTRAFAST_CATALOG
from core.models import ModelConfig
from core.models.common import ProviderRouting

MODEL = "openrouter/anthropic/claude-opus-5.5"


def test_discovery_lists_only_available_priority_tiers_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exclude default, flex, ultrafast, and unavailable endpoints from fast mode.

    Args:
        monkeypatch: Replace the public metadata transport.
    """
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        """Return representative public endpoint metadata."""
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": MODEL.removeprefix("openrouter/"),
                    "endpoints": [
                        {"tag": "anthropic", "service_tier": None},
                        {"tag": "anthropic/fast", "service_tier": "priority", "status": 0},
                        {"tag": "other/priority", "service_tier": "fast", "status": 0},
                        {"tag": "other/flex", "service_tier": "flex"},
                        {"tag": "other/ultrafast", "service_tier": "ultrafast"},
                        {"tag": "down/fast", "service_tier": "priority", "status": -1},
                        {"tag": "down/ultrafast", "service_tier": "ultrafast", "status": -1},
                    ],
                }
            },
        )

    factory = httpx.Client
    monkeypatch.setattr(
        fast.httpx, "Client", lambda **kwargs: factory(transport=httpx.MockTransport(respond), **kwargs)
    )
    fast._fetch_endpoints.cache_clear()
    try:
        assert fast.fast_providers(MODEL) == ("anthropic/fast", "other/priority")
        assert fast.fast_providers(MODEL) == ("anthropic/fast", "other/priority")
        assert fast.fast_providers("anthropic/claude-opus-5.5") == ()
        assert fast.fast_providers("openrouter/../models") == ()
        assert fast.ultrafast_providers(MODEL) == ("other/ultrafast",)
        assert fast.ultrafast_providers("openrouter/../models") == ()
        tags = [endpoint["tag"] for endpoint in fast.openrouter_endpoints(MODEL)]
        assert tags == [
            "anthropic",
            "anthropic/fast",
            "other/priority",
            "other/flex",
            "other/ultrafast",
            "down/fast",
            "down/ultrafast",
        ]
        assert fast.openrouter_endpoints("openrouter/../models") == ()
        assert len(seen) == 1
        assert "authorization" not in seen[0].headers
    finally:
        fast._fetch_endpoints.cache_clear()


@pytest.mark.parametrize(("status", "payload"), [(503, {}), (200, {"data": None}), (200, {"data": {"id": "wrong"}})])
def test_metadata_failure_disables_fast_mode(status: int, payload: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep unsupported or failed discovery off without blocking the menu.

    Args:
        status: Public API response code.
        payload: Public API response body.
        monkeypatch: Replace the public metadata transport.
    """
    factory = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=payload))
    monkeypatch.setattr(fast.httpx, "Client", lambda **kwargs: factory(transport=transport, **kwargs))
    fast._fetch_endpoints.cache_clear()
    try:
        assert fast.fast_providers(MODEL) == ()
        assert fast.ultrafast_providers(MODEL) == ()
    finally:
        fast._fetch_endpoints.cache_clear()


@pytest.mark.parametrize("token_source", ["managed", "byok"])
def test_priority_preserves_credentials_and_reserves_priority_prices(
    token_source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carry explicit priority routing into the same price quote used by dispatch.

    Args:
        token_source: The hosted or own-key route.
        monkeypatch: Supply verified priority metadata without a network call.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ("anthropic/fast",))
    original = ModelConfig(
        name=MODEL,
        token_source=token_source,
        byok_provider="openrouter",
        extra={
            "api_key": "synthetic",
            "reasoning_effort": "high",
            "extra_body": {"provider": {"zdr": True}},
        },
    )
    result = fast.with_fast_mode(original, True)
    assert result.extra["api_key"] == original.extra["api_key"]
    assert result.byok_provider == original.byok_provider
    assert result.token_source == token_source
    assert result.extra["reasoning_effort"] == "high"
    assert original.extra["extra_body"] == {"provider": {"zdr": True}}
    body = result.extra["extra_body"]
    assert body["provider"] == {"only": ["anthropic/fast"], "allow_fallbacks": False, "zdr": True}
    assert set(body) == {"provider"}
    priced = price_text_request({**REQUEST, **body}, FAST_CATALOG, POLICY)
    assert priced.body["provider"]["only"] == ["anthropic/fast"]
    assert priced.body["provider"]["max_price"]["prompt"] == 8


@pytest.mark.parametrize("provider", [{"only": ["other"]}, {"ignore": ["anthropic"]}])
def test_priority_respects_existing_provider_restrictions(provider: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse fast mode, before any call, when a provider restriction excludes every priority endpoint.

    Args:
        provider: An existing restriction that excludes the priority endpoint.
        monkeypatch: Supply priority metadata without a network call.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ("anthropic/fast",))
    config = ModelConfig(name=MODEL, extra={"extra_body": {"provider": provider}})
    with pytest.raises(ProviderRoutingError, match="fast mode"):
        fast.with_fast_mode(config, True)


def test_fast_mode_takes_the_intersection_with_provider_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send only the priority endpoints that the model's provider routing allows, and keep its sort.

    Args:
        monkeypatch: Supply priority metadata without a network call.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ("anthropic/fast", "google-vertex/fast"))
    routing = ProviderRouting(only=["anthropic"], sort="latency")
    result = fast.with_fast_mode(ModelConfig(name=MODEL, provider_routing=routing), True)
    assert result.extra["extra_body"]["provider"] == {
        "only": ["anthropic/fast"],
        "sort": "latency",
        "allow_fallbacks": False,
    }
    with pytest.raises(ProviderRoutingError, match="none of the fast mode providers"):
        fast.with_fast_mode(ModelConfig(name=MODEL, provider_routing=ProviderRouting(only=["together"])), True)


def test_off_and_unsupported_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the config unchanged when fast mode is off or the model has no priority endpoint.

    Args:
        monkeypatch: Make OpenRouter metadata unavailable.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ())
    monkeypatch.setattr(fast, "ultrafast_providers", lambda model: ())
    config = ModelConfig(name=MODEL)
    assert fast.with_fast_mode(config, False) is config
    assert fast.with_fast_mode(config, True) is config
    assert fast.with_fast_mode(config, False, True) is config


def test_ultrafast_routes_to_its_endpoint_and_reserves_its_price(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the Ultrafast endpoint over fast mode, and reserve its published price.

    Args:
        monkeypatch: Supply priority and Ultrafast metadata without a network call.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ("openai/fast",))
    monkeypatch.setattr(fast, "ultrafast_providers", lambda model: ("openai/ultrafast",))
    config = ModelConfig(name=MODEL, extra={"extra_body": {"provider": {"zdr": True}}})
    body = fast.with_fast_mode(config, True, True).extra["extra_body"]
    assert body["provider"] == {"only": ["openai/ultrafast"], "allow_fallbacks": False, "zdr": True}
    priced = price_text_request({**REQUEST, **body}, ULTRAFAST_CATALOG, POLICY)
    assert priced.body["provider"]["only"] == ["openai/ultrafast"]
    assert priced.body["provider"]["max_price"]["prompt"] == 12
    with pytest.raises(ProviderRoutingError, match="none of the ultrafast mode providers"):
        fast.with_fast_mode(ModelConfig(name=MODEL, provider_routing=ProviderRouting(only=["together"])), False, True)


def test_ultrafast_without_an_endpoint_runs_at_the_standard_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run a model with no Ultrafast endpoint at the standard tier, as Codex does, not at fast.

    Args:
        monkeypatch: Supply only priority metadata without a network call.
    """
    monkeypatch.setattr(fast, "fast_providers", lambda model: ("openai/fast",))
    monkeypatch.setattr(fast, "ultrafast_providers", lambda model: ())
    config = ModelConfig(name=MODEL)
    assert fast.with_fast_mode(config, True, True) is config


def test_capability_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose a signed-in caller's catalog model support; skip OpenRouter for other ids.

    Args:
        monkeypatch: Replace metadata discovery and the catalogs with known results.
    """
    fetched: list[str] = []

    def fetch(model: str, window: int, tiers: frozenset[str]) -> tuple[str, ...]:
        """Record each metadata fetch and report one priority tier and no Ultrafast tier."""
        fetched.append(model)
        return ("anthropic/fast",) if "priority" in tiers else ()

    catalog = ModelCatalogResponse(
        providers=[], models=[CatalogModel(value=MODEL, label="Opus", provider="openrouter", supports_thinking=True)]
    )
    monkeypatch.setattr(fast, "_fetch_tier_providers", fetch)
    monkeypatch.setattr(models_router, "tier_price_ranges", lambda model: {"fast": (2.0, 2.0), "ultrafast": None})
    monkeypatch.setattr(models_router, "get_catalog_cached", lambda: catalog)
    monkeypatch.setattr(models_router, "get_byok_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=[]))
    app = FastAPI()
    app.include_router(create_models_router())
    client = TestClient(app)
    assert client.get("/models/fast-mode", params={"model": MODEL}).status_code == 401
    bypass_auth(app)
    assert client.get("/models/fast-mode", params={"model": MODEL}).json() == {
        "supports_fast": True,
        "supports_ultrafast": False,
        "fast_price_range": [2.0, 2.0],
        "ultrafast_price_range": None,
    }
    unsupported = {
        "supports_fast": False,
        "supports_ultrafast": False,
        "fast_price_range": None,
        "ultrafast_price_range": None,
    }
    assert client.get("/models/fast-mode", params={"model": "openrouter/vendor/not-listed"}).json() == unsupported
    assert client.get("/models/fast-mode", params={"model": "anthropic/claude-opus-5.5"}).json() == unsupported
    assert fetched == [MODEL, MODEL]


def test_tier_price_ranges_compare_working_tiers_with_the_cheapest_standard_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each tier reports its lowest and highest blended price as a multiple of the cheapest standard endpoint.

    Args:
        monkeypatch: Replace the endpoint lookup with fixed prices.
    """

    def endpoint(tag: str, prompt: float, completion: float, tier: str | None = None, status: int = 0) -> dict:
        """Build one priced endpoint entry."""
        return {
            "tag": tag,
            "service_tier": tier,
            "status": status,
            "pricing": {"prompt": str(prompt), "completion": str(completion)},
        }

    endpoints = (
        endpoint("a", 1, 4),
        endpoint("b", 2, 8),
        endpoint("a/flex", 0.5, 2, "flex"),
        endpoint("a/fast", 2, 8, "priority"),
        endpoint("c/fast", 3, 12, "priority"),
        endpoint("d/fast", 0.1, 0.4, "priority", status=-5),
        endpoint("a/ultrafast", 3, 12, "ultrafast"),
    )
    monkeypatch.setattr(fast, "openrouter_endpoints", lambda model: endpoints)
    assert fast.tier_price_ranges(MODEL) == {"fast": (2.0, 3.0), "ultrafast": (3.0, 3.0)}
    monkeypatch.setattr(fast, "openrouter_endpoints", lambda model: endpoints[2:])
    assert fast.tier_price_ranges(MODEL) == {"fast": None, "ultrafast": None}
