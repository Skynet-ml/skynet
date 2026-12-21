"""Discover and select OpenRouter speed-tier endpoints without changing model identity."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Any
from urllib.parse import quote

import httpx

from ..billing.provider_routing import narrow_provider, provider_body
from ..models import ModelConfig

_MODEL_ID = re.compile(r"openrouter/[A-Za-z0-9_-]+/[A-Za-z0-9_.:-]+")


def fast_providers(model: str) -> tuple[str, ...]:
    """Return verified priority endpoint tags for an OpenRouter model.

    Args:
        model: The fully qualified model id.

    Returns:
        Priority tags, or an empty tuple for unsupported or unavailable models.
    """
    if not _MODEL_ID.fullmatch(model):
        return ()
    return _fetch_fast_providers(model, int(time.monotonic() // 300))


def ultrafast_providers(model: str) -> tuple[str, ...]:
    """Return verified Ultrafast endpoint tags for an OpenRouter model.

    Args:
        model: The fully qualified model id.

    Returns:
        Ultrafast tags, or an empty tuple for unsupported or unavailable models.
    """
    if not _MODEL_ID.fullmatch(model):
        return ()
    return _fetch_tier_providers(model, int(time.monotonic() // 300), frozenset({"ultrafast"}))


def tier_price_ranges(model: str) -> dict[str, tuple[float, float] | None]:
    """Price the Fast and Ultrafast tiers against the model's cheapest standard endpoint.

    Each working tier endpoint gets the ratio of its blended price (three input
    tokens to one output token, as the picker ranks prices) to the cheapest
    working standard endpoint. Providers price tiers differently, so a tier
    reports the lowest and highest ratio.

    Args:
        model: The fully qualified model id.

    Returns:
        ``fast`` and ``ultrafast`` map to a ``(low, high)`` ratio, or ``None``
        when the tier or a standard price is missing.
    """
    endpoints = [e for e in openrouter_endpoints(model) if e.get("status", 0) == 0]
    standard = [
        price
        for e in endpoints
        if e.get("service_tier") in {None, "default", "standard"}
        and e["tag"].rsplit("/", 1)[-1] not in {"fast", "ultrafast"}
        and (price := _blended_price(e)) is not None
    ]
    base = min(standard, default=None)
    ranges: dict[str, tuple[float, float] | None] = {}
    for name, tiers in (("fast", {"priority", "fast"}), ("ultrafast", {"ultrafast"})):
        ratios = [
            price / base
            for e in endpoints
            if base and e.get("service_tier") in tiers and (price := _blended_price(e)) is not None
        ]
        ranges[name] = (min(ratios), max(ratios)) if ratios else None
    return ranges


def _blended_price(endpoint: Mapping[str, Any]) -> float | None:
    """Return an endpoint's blended per-token price.

    Args:
        endpoint: One OpenRouter endpoint entry.

    Returns:
        ``(3 * prompt + completion) / 4``, or ``None`` when a price is missing.
    """
    pricing = endpoint.get("pricing")
    if not isinstance(pricing, Mapping):
        return None
    try:
        prompt, completion = float(pricing["prompt"]), float(pricing["completion"])
    except (KeyError, TypeError, ValueError):
        return None
    return (3 * prompt + completion) / 4


def _fetch_fast_providers(model: str, window: int) -> tuple[str, ...]:
    """Pick the working priority endpoints from the model's cached endpoint list.

    Args:
        model: A validated OpenRouter model id.
        window: The five-minute cache window.

    Returns:
        Explicit priority endpoint tags; failures disable the control temporarily.
    """
    return _fetch_tier_providers(model, window, frozenset({"priority", "fast"}))


def _fetch_tier_providers(model: str, window: int, tiers: frozenset[str]) -> tuple[str, ...]:
    """Pick the working endpoints of the given service tiers from the cached endpoint list.

    Args:
        model: A validated OpenRouter model id.
        window: The five-minute cache window.
        tiers: The OpenRouter ``service_tier`` values to keep.

    Returns:
        Explicit endpoint tags; failures disable the control temporarily.
    """
    return tuple(
        dict.fromkeys(
            endpoint["tag"]
            for endpoint in _fetch_endpoints(model, window)
            if endpoint.get("service_tier") in tiers and endpoint.get("status", 0) == 0
        )
    )


def openrouter_endpoints(model: str) -> tuple[Mapping[str, Any], ...]:
    """Return the public endpoint metadata OpenRouter lists for a model.

    Args:
        model: The fully qualified ``openrouter/...`` model id.

    Returns:
        Read-only endpoints that carry a tag, or an empty tuple for unsupported
        ids and failed lookups.
    """
    if not _MODEL_ID.fullmatch(model):
        return ()
    return _fetch_endpoints(model, int(time.monotonic() // 300))


@lru_cache(maxsize=256)
def _fetch_endpoints(model: str, window: int) -> tuple[Mapping[str, Any], ...]:
    """Cache public endpoint metadata for five minutes without invoking a model.

    Args:
        model: A validated OpenRouter model id.
        window: The five-minute cache window.

    Returns:
        Read-only endpoints that carry a tag; a failed lookup returns none.
    """
    slug = model.removeprefix("openrouter/")
    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            response = client.get(f"https://openrouter.ai/api/v1/models/{quote(slug, safe='/')}/endpoints")
            response.raise_for_status()
            data = response.json().get("data")
        if not isinstance(data, dict) or data.get("id") != slug:
            return ()
        return tuple(
            MappingProxyType(endpoint)
            for endpoint in data.get("endpoints", [])
            if isinstance(endpoint, dict) and isinstance(endpoint.get("tag"), str) and endpoint["tag"]
        )
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return ()


def with_fast_mode(config: ModelConfig, enabled: bool, ultrafast: bool = False) -> ModelConfig:
    """Apply the chosen speed tier while preserving credentials and existing routing restrictions.

    Args:
        config: The resolved managed or BYOK model config.
        enabled: Whether the user enabled fast mode.
        ultrafast: Whether the user chose the Ultrafast tier; it wins over fast mode.

    Returns:
        A copied config for supported models, otherwise the original config.

    Raises:
        ProviderRoutingError: When the model's provider routing excludes every
            endpoint of the chosen tier, before any call is made or charged.
    """
    # Codex resets an unsupported Fast or Ultrafast choice to the standard tier, never to a
    # slower premium tier, so a model with no Ultrafast endpoint runs at standard here too.
    if ultrafast:
        tags, label = ultrafast_providers(config.name), "ultrafast mode"
    elif enabled:
        tags, label = fast_providers(config.name), "fast mode"
    else:
        return config
    if not tags:
        return config
    body = dict(config.extra.get("extra_body") or {})
    provider = {**(body.get("provider") or {}), **provider_body(config.provider_routing)}
    # Explicit tier tags let the existing billing quote reserve their actual prices.
    body["provider"] = narrow_provider(provider, tags, label=label)
    return config.model_copy(update={"extra": {**config.extra, "extra_body": body}})
