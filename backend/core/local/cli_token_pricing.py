"""Price local CLI token usage with LiteLLM's public model price table.

Ported from T3 Code's ``usagePricing.ts`` (MIT License, Copyright (c) T3 Tools
Inc.). The table is
``model_prices_and_context_window.json`` from the LiteLLM repository. It holds
only public list prices, so a fetch sends no user data. The document is kept
on disk for 24 hours in the local state folder. With no network and no cached
copy, every record stays unpriced, and the usage page still shows its tokens.

Cost of one record, at the rates of its speed and context tier::

    uncached * input + cached * cache_read
    + (cache_write - one_hour) * cache_write + one_hour * cache_write_1h
    + output * output

Reasoning tokens are part of output, so they are never charged twice. When the
CLI itself reports a cost, that cost wins, and the list-price categories are
scaled to it.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PRICES_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
# As in T3 Code: some networks block the raw host but not the API host.
PRICES_API_URL = (
    "https://api.github.com/repos/BerriAI/litellm/contents/model_prices_and_context_window.json?ref=main"
)
CACHE_FILE = "usage-model-rates.json"
_TTL_MS = 24 * 3600 * 1000
_RETRY_MS = 60 * 1000
_TIMEOUT_SECONDS = 10.0

_FIRST_PARTY = frozenset({"anthropic", "deepseek", "gemini", "meta", "mistral", "openai", "xai"})
# Bare family names name no single model, so a price for them would be a guess.
_UNPRICEABLE = frozenset({"<synthetic>", "synthetic", "opus", "sonnet", "haiku", "fable"})
_TIER_KEY = re.compile(r"^input_cost_per_token_above_(\d{1,7})k_tokens(?:_priority|_ultrafast)?$")

# Tests flip this off (see core/conftest.py) so pricing never uses the network.
fetch_enabled = True


@dataclass(frozen=True)
class TokenRates:
    """USD per token for each billed channel of one model at one speed."""

    input: float
    output: float
    cache_read: float
    cache_write: float
    cache_write_1h: float


@dataclass(frozen=True)
class SpeedRates:
    """Rates at the standard speed, and at the fast and ultrafast tiers when listed."""

    standard: TokenRates
    fast: TokenRates | None = None
    ultrafast: TokenRates | None = None

    def at(self, speed: str) -> TokenRates | None:
        """Return the rates of ``speed``, or ``None`` when that tier has no listing.

        Args:
            speed: ``standard``, ``fast`` or ``ultrafast``.

        Returns:
            The matching rates or ``None``.
        """
        if speed == "fast":
            return self.fast
        if speed == "ultrafast":
            return self.ultrafast
        return self.standard


@dataclass(frozen=True)
class ModelRates:
    """All rates of one model: base rates plus long-context tiers, highest threshold first."""

    base: SpeedRates
    tiers: tuple[tuple[int, SpeedRates], ...] = ()


@dataclass(frozen=True)
class OwnPrices:
    """The user's own model prices, and the models that count as another model.

    Both are pairs in a tuple, so a report's cache key can hold them.
    """

    rates: tuple[tuple[str, ModelRates], ...] = ()
    names: tuple[tuple[str, str], ...] = ()

    def rates_of(self, model: str) -> ModelRates | None:
        """Return the user's price of a model.

        Args:
            model: The model name.

        Returns:
            The price, or ``None`` when the user set none.
        """
        return dict(self.rates).get(model.strip())

    def counted_as(self, model: str) -> str:
        """Return the model that a model counts as.

        Args:
            model: The model name that a CLI recorded.

        Returns:
            The last name of the chain, or ``model`` when the user set none, or the names go round in a circle.
        """
        names = dict(self.names)
        name, seen = model.strip(), set[str]()
        while name in names:
            if name in seen:
                return model
            seen.add(name)
            name = names[name]
        return name if seen else model


def own_prices(document: dict[str, Any]) -> OwnPrices:
    """Read the engine's document of the user's own prices.

    Args:
        document: ``{prices: [{model, input, output, cacheRead, cacheWrite}], names: [{model, countAs}]}``, in USD per
            million tokens. A cache price that is ``None`` is the input price.

    Returns:
        The prices, in USD per token.
    """
    rates = []
    for row in document["prices"]:
        read, write = (row["input"] if row[name] is None else row[name] for name in ("cacheRead", "cacheWrite"))
        per_token = TokenRates(*(value / 1e6 for value in (row["input"], row["output"], read, write, write)))
        rates.append((row["model"].strip(), ModelRates(SpeedRates(per_token))))
    return OwnPrices(tuple(rates), tuple((row["model"].strip(), row["countAs"].strip()) for row in document["names"]))


@dataclass(frozen=True)
class PricedRecord:
    """The cost split of one usage record."""

    cost_usd: float
    cache_savings_usd: float
    categories: dict[str, float] | None
    speed_premium_usd: float
    source: str


@dataclass
class RateTable:
    """A lookup table built from one LiteLLM price document, with its freshness."""

    rates: dict[str, ModelRates]
    status: str
    fetched_at_ms: int | None


def _number(value: Any) -> float | None:
    """Return a finite, non-negative number, or ``None``.

    Args:
        value: A JSON value.

    Returns:
        The value as a float, or ``None`` for anything else.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _read_token_rates(
    entry: dict[str, Any],
    suffix: str,
    standard: TokenRates | None = None,
    output_fallback: float | None = None,
) -> TokenRates | None:
    """Read one rate set from a LiteLLM entry.

    A cache rate missing from a suffixed set keeps the standard set's ratio to
    input, so a priority tier with only input and output still has sane cache rates.

    Args:
        entry: One model entry of the LiteLLM document.
        suffix: The key suffix, for example ``""``, ``"_priority"`` or ``"_above_200k_tokens"``.
        standard: The rates the suffixed set derives missing cache rates from.
        output_fallback: The output rate to use when the suffixed set lists none.

    Returns:
        The rates, or ``None`` when the input or output rate is missing.
    """
    input_rate = _number(entry.get(f"input_cost_per_token{suffix}"))
    output_rate = _number(entry.get(f"output_cost_per_token{suffix}"))
    if output_rate is None:
        output_rate = output_fallback
    if input_rate is None or output_rate is None:
        return None

    def cache(field: str, own: str) -> float:
        """Return one cache rate, derived when the entry omits it.

        Args:
            field: The ``TokenRates`` field name.
            own: The LiteLLM key without the suffix.

        Returns:
            The rate in USD per token.
        """
        value = _number(entry.get(f"{own}{suffix}"))
        if value is not None:
            return value
        if standard is not None and standard.input > 0:
            return getattr(standard, field) / standard.input * input_rate
        return input_rate

    cache_read = cache("cache_read", "cache_read_input_token_cost")
    cache_write = cache("cache_write", "cache_creation_input_token_cost")
    one_hour = _number(entry.get(f"cache_creation_input_token_cost_above_1hr{suffix}"))
    if one_hour is None:
        one_hour = (
            standard.cache_write_1h / standard.input * input_rate
            if standard is not None and standard.input > 0 and suffix
            else cache_write
        )
    return TokenRates(input_rate, output_rate, cache_read, cache_write, one_hour)


def _scaled(rates: TokenRates, factor: float) -> TokenRates:
    """Multiply every rate by ``factor``.

    Args:
        rates: The rates to scale.
        factor: The multiplier.

    Returns:
        The scaled rates.
    """
    return TokenRates(*(getattr(rates, name) * factor for name in TokenRates.__dataclass_fields__))


def _speed_rates(entry: dict[str, Any], suffix: str, standard: TokenRates, output_fallback: float) -> SpeedRates:
    """Read the standard, fast and ultrafast rates for one base or tier suffix.

    Args:
        entry: One model entry.
        suffix: ``""`` for the base rates, or a context tier suffix.
        standard: The rates the speed tiers derive missing cache rates from.
        output_fallback: The output rate when a speed tier lists none.

    Returns:
        The rates at each listed speed.
    """
    specific = entry.get("provider_specific_entry")
    multiplier = _number(specific.get("fast")) if isinstance(specific, dict) else None
    if multiplier is not None:
        return SpeedRates(standard, fast=_scaled(standard, multiplier))
    return SpeedRates(
        standard,
        fast=_read_token_rates(entry, f"{suffix}_priority", standard, output_fallback),
        ultrafast=_read_token_rates(entry, f"{suffix}_ultrafast", standard, output_fallback),
    )


def _model_rates(entry: dict[str, Any]) -> ModelRates | None:
    """Build the rates of one LiteLLM entry.

    Args:
        entry: One model entry.

    Returns:
        The rates, or ``None`` when the entry has no input or output price.
    """
    standard = _read_token_rates(entry, "")
    if standard is None:
        return None
    base = _speed_rates(entry, "", standard, standard.output)
    thresholds = sorted(
        {int(match.group(1)) for key in entry if (match := _TIER_KEY.match(key))},
        reverse=True,
    )
    tiers: list[tuple[int, SpeedRates]] = []
    for threshold in thresholds:
        suffix = f"_above_{threshold}k_tokens"
        tier_standard = _read_token_rates(entry, suffix, standard, standard.output)
        if tier_standard is not None:
            tiers.append((threshold * 1000, _speed_rates(entry, suffix, tier_standard, tier_standard.output)))
    return ModelRates(base, tuple(tiers))


def build_rate_table(document: dict[str, Any]) -> dict[str, ModelRates]:
    """Build the lookup table from a LiteLLM price document.

    A ``provider/model`` entry also registers its bare model name. A first-party
    provider wins a bare name; two equal claims with different rates drop it.

    Args:
        document: The parsed LiteLLM JSON document.

    Returns:
        Rates keyed by lowercased model name.
    """
    table: dict[str, ModelRates] = {}
    for key, entry in document.items():
        if not isinstance(entry, dict):
            continue
        rates = _model_rates(entry)
        if rates is not None:
            table[key.strip().lower()] = rates
    aliases: dict[str, tuple[int, ModelRates | None]] = {}
    for key, rates in table.items():
        if "/" in key:
            provider, bare = key.split("/", 1)[0], key.rsplit("/", 1)[1]
        elif key.startswith("anthropic."):
            provider, bare = "anthropic", key.removeprefix("anthropic.")
        else:
            continue
        if not bare or bare in table:
            continue
        priority = 1 if provider in _FIRST_PARTY else 0
        held = aliases.get(bare)
        if held is None or priority > held[0]:
            aliases[bare] = (priority, rates)
        elif priority == held[0] and held[1] != rates:
            aliases[bare] = (priority, None)
    for bare, (_, rates) in aliases.items():
        if rates is not None:
            table[bare] = rates
    return table


def lookup_rates(table: dict[str, ModelRates], model: str | None) -> ModelRates | None:
    """Find the rates of a model name.

    Args:
        table: The table from :func:`build_rate_table`.
        model: The model name a CLI recorded.

    Returns:
        The rates, or ``None`` for an unknown or unpriceable name.
    """
    if not model:
        return None
    key = model.split("[", 1)[0].strip().lower()
    if key.rsplit("/", 1)[-1] in _UNPRICEABLE:
        return None
    return table.get(key)


def _list_cost(rates: TokenRates, totals: dict[str, int], one_hour: int) -> dict[str, float]:
    """Return the list cost of each channel.

    Args:
        rates: The rates to charge.
        totals: Token counts with ``uncached``, ``cached``, ``cache_creation`` and ``output``.
        one_hour: Cache-write tokens kept for one hour.

    Returns:
        USD by ``input``, ``cache_read``, ``cache_write`` and ``output``.
    """
    return {
        "input": totals["uncached"] * rates.input,
        "cache_read": totals["cached"] * rates.cache_read,
        "cache_write": (totals["cache_creation"] - one_hour) * rates.cache_write + one_hour * rates.cache_write_1h,
        "output": totals["output"] * rates.output,
    }


def price_record(
    rates: ModelRates | None,
    totals: dict[str, int],
    *,
    speed: str = "standard",
    reported_cost_usd: float | None = None,
    cache_creation_1h: int = 0,
    model_calls: int | None = None,
) -> PricedRecord:
    """Price one usage record.

    The long-context tier applies to all tokens of the record when the average
    prompt per model call is above its threshold.

    Args:
        rates: The model's rates, or ``None`` when the table has no price.
        totals: Token counts with ``uncached``, ``cached``, ``cache_creation`` and ``output``.
        speed: ``standard``, ``fast`` or ``ultrafast``.
        reported_cost_usd: The cost the CLI recorded, if any.
        cache_creation_1h: Cache-write tokens kept for one hour.
        model_calls: Model calls folded into this record, for the tier average.

    Returns:
        The priced record.
    """
    if rates is None:
        if reported_cost_usd is not None:
            return PricedRecord(reported_cost_usd, 0.0, None, 0.0, "providerReported")
        return PricedRecord(0.0, 0.0, None, 0.0, "unpriced")
    prompt = (totals["uncached"] + totals["cached"] + totals["cache_creation"]) / max(1, model_calls or 1)
    speed_rates = rates.base
    for threshold, tier in rates.tiers:
        if prompt > threshold:
            speed_rates = tier
            break
    standard = speed_rates.standard
    charged = standard
    if speed != "standard":
        charged = speed_rates.at(speed) or rates.base.at(speed) or standard
    one_hour = min(cache_creation_1h, totals["cache_creation"])
    categories = _list_cost(charged, totals, one_hour)
    list_cost = sum(categories.values())
    savings = totals["cached"] * (charged.input - charged.cache_read)
    if reported_cost_usd is not None and list_cost <= 0:
        return PricedRecord(reported_cost_usd, savings, None, 0.0, "providerReported")
    premium = list_cost - sum(_list_cost(standard, totals, one_hour).values()) if speed != "standard" else 0.0
    if reported_cost_usd is not None:
        scale = reported_cost_usd / list_cost
        categories = {name: value * scale for name, value in categories.items()}
        return PricedRecord(reported_cost_usd, savings * scale, categories, premium * scale, "providerReported")
    return PricedRecord(list_cost, savings, categories, premium, "modelPriced")


_lock = threading.Lock()
_table: RateTable | None = None
_failed_at_ms = 0


def reset() -> None:
    """Forget the in-memory table, so the next call reads the disk cache again."""
    global _table, _failed_at_ms
    with _lock:
        _table = None
        _failed_at_ms = 0


def _now_ms() -> int:
    """Return the current time in epoch milliseconds.

    Returns:
        Milliseconds since the epoch.
    """
    return int(time.time() * 1000)


def _read_cache(path: Path | None) -> tuple[int, dict[str, Any]] | None:
    """Read the cached price document from disk.

    Args:
        path: The cache file, or ``None`` with no state folder.

    Returns:
        ``(fetched_at_ms, document)``, or ``None`` when absent or unreadable.
    """
    if path is None:
        return None
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cached, dict) or not isinstance(cached.get("document"), dict):
        return None
    fetched = cached.get("fetchedAtMs")
    return (int(fetched), cached["document"]) if isinstance(fetched, int | float) else None


def _fetch() -> dict[str, Any] | None:
    """Download the LiteLLM price document, from its second address when the first one fails.

    Returns:
        The parsed document, or ``None`` when no address gives one with prices.
    """
    for url, accept in ((PRICES_URL, "application/json"), (PRICES_API_URL, "application/vnd.github.raw+json")):
        try:
            response = httpx.get(url, headers={"Accept": accept}, timeout=_TIMEOUT_SECONDS)
            response.raise_for_status()
            document = response.json()
        except (httpx.HTTPError, ValueError) as error:
            logger.info("LiteLLM price table is out of reach: %s", type(error).__name__)
            continue
        if isinstance(document, dict) and build_rate_table(document):
            return document
    return None


def rate_table(state_dir: str, *, refresh: bool = False) -> RateTable:
    """Return the price table, refreshed once it is older than 24 hours.

    A failed fetch is retried at most once a minute, so an offline machine never
    waits on the network for every page load.

    Args:
        state_dir: The local state folder that holds the cache file; empty for no disk cache.
        refresh: Whether the user asked for new prices, so a table older than a minute is read again.

    Returns:
        The table with status ``fresh``, ``cached`` or ``unavailable``.
    """
    global _table, _failed_at_ms
    path = Path(state_dir) / CACHE_FILE if state_dir else None
    with _lock:
        now = _now_ms()
        if _table is None:
            cached = _read_cache(path)
            if cached is not None:
                fetched_at, document = cached
                status = "fresh" if now - fetched_at < _TTL_MS else "cached"
                _table = RateTable(build_rate_table(document), status, fetched_at)
        max_age = _RETRY_MS if refresh else _TTL_MS
        stale = _table is None or _table.fetched_at_ms is None or now - _table.fetched_at_ms >= max_age
        if stale and fetch_enabled and now - _failed_at_ms >= _RETRY_MS:
            document = _fetch()
            if document is None:
                _failed_at_ms = now
                if _table is not None:
                    _table = replace(_table, status="cached")
            else:
                _table = RateTable(build_rate_table(document), "fresh", now)
                if path is not None:
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps({"fetchedAtMs": now, "document": document}), encoding="utf-8")
                    except OSError:
                        logger.info("Could not write the LiteLLM price cache")
        if _table is None:
            return RateTable({}, "unavailable", None)
        if _table.status == "fresh" and _table.fetched_at_ms is not None and now - _table.fetched_at_ms >= _TTL_MS:
            _table = replace(_table, status="cached")
        return _table


def pricing_status(table: RateTable) -> dict[str, Any]:
    """Describe a price table for the usage page.

    Args:
        table: The table from :func:`rate_table`.

    Returns:
        Its ``status``, the time of the prices in ``fetched_at``, and the number of ``known_models``.
    """
    fetched = table.fetched_at_ms
    return {
        "status": table.status,
        "fetched_at": None if fetched is None else f"{datetime.fromtimestamp(fetched // 1000, UTC):%Y-%m-%dT%H:%M:%S}Z",
        "known_models": len(table.rates),
    }


def estimate_cost_usd(
    table: dict[str, ModelRates],
    model: str,
    *,
    input_tokens: int,
    cached_input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
    speed: str = "standard",
) -> float | None:
    """Estimate one model call's cost at list price, as the local Usage tab prices it (SKY-1353).

    Args:
        table: The rates from :func:`rate_table`.
        model: The CLI's model name.
        input_tokens: Input tokens, the cache reads and writes included.
        cached_input_tokens: The cache reads in ``input_tokens``.
        output_tokens: Output tokens, reasoning included.
        cache_write_tokens: The cache writes in ``input_tokens``.
        speed: ``standard``, ``fast`` or ``ultrafast``.

    Returns:
        The cost in USD, or ``None`` when the table has no price for ``model``.
    """
    rates = lookup_rates(table, model)
    if rates is None:
        return None
    cached = min(max(0, cached_input_tokens), max(0, input_tokens))
    writes = min(max(0, cache_write_tokens), max(0, input_tokens) - cached)
    totals = {
        "uncached": max(0, input_tokens) - cached - writes,
        "cached": cached,
        "cache_creation": writes,
        "output": output_tokens,
    }
    return price_record(rates, totals, speed=speed).cost_usd
