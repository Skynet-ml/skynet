"""Read the token use and cost of the local CLIs from the chat engine.

T3 Code reads the history folders of the accounts that the user allowed, prices them, and applies the user's own
prices, model names and model filter. This module only asks for the page's period and gives the answer the shape of
:func:`core.local.cli_token_usage.read_token_usage`, which the page shows when the engine does not run.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .client import T3Client

_DAY_MS = 24 * 3_600_000
# T3 lists the kinds of a category's cost with these names.
_CATEGORIES = {"input": "input", "cacheRead": "cache_read", "cacheWrite": "cache_write", "output": "output"}
_TOTALS = {
    "uncachedInputTokens": "uncached_input_tokens",
    "cachedInputTokens": "cached_input_tokens",
    "cacheCreationTokens": "cache_creation_tokens",
    "outputTokens": "output_tokens",
    "reasoningTokens": "reasoning_tokens",
}
_FIELDS = {
    "costUsd": "cost_usd",
    "cacheSavingsUsd": "cache_savings_usd",
    "fastCostUsd": "fast_cost_usd",
    "ultrafastCostUsd": "ultrafast_cost_usd",
    "speedPremiumUsd": "speed_premium_usd",
    "costSource": "cost_source",
    "records": "records",
    "unpricedRecords": "unpriced_records",
    "unpricedTokens": "unpriced_tokens",
    "sessions": "sessions",
}


def _iso(ms: int) -> str:
    """Format epoch milliseconds like JavaScript's ``toISOString``.

    Args:
        ms: Milliseconds since the epoch.

    Returns:
        ``YYYY-MM-DDTHH:MM:SS.mmmZ``.
    """
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def to_pricing(pricing: dict[str, Any]) -> dict[str, Any]:
    """Give T3's price status the page's shape.

    Args:
        pricing: The status from the engine.

    Returns:
        ``status``, ``fetched_at`` and ``known_models``.
    """
    return {
        "status": pricing["status"],
        "fetched_at": pricing["fetchedAt"],
        "known_models": pricing["knownModels"],
    }


def _bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    """Give one of T3's buckets the page's shape.

    Args:
        bucket: The bucket from the engine.

    Returns:
        The bucket with the page's names.
    """
    categories = bucket["categoryCostUsd"]
    return {
        "day": bucket["day"],
        "hour_start": bucket["hourStart"],
        "provider": bucket["provider"],
        "model": bucket["model"],
        "totals": {name: bucket["totals"][key] for key, name in _TOTALS.items()},
        "category_cost_usd": categories and {name: categories[key] for key, name in _CATEGORIES.items()},
        **{name: bucket[key] for key, name in _FIELDS.items()},
    }


async def read_engine_usage(
    client: T3Client, days: int, time_zone: str, span: tuple[date, date] | None = None, now_ms: int | None = None
) -> dict[str, Any]:
    """Ask the engine for a period or a picked range.

    Args:
        client: The client of the running engine.
        days: 1 (hourly, the past 24 hours), 7, 30 or 90. A ``span`` overrides it.
        time_zone: The viewer's IANA zone. An unknown zone counts as UTC.
        span: The first and last day of a picked range.
        now_ms: The current time; tests pin it.

    Returns:
        The document of ``read_token_usage``, and ``access_requests``: the accounts whose history the engine does not
        read before the user answers.
    """
    now = int(time.time() * 1000) if now_ms is None else now_ms
    try:
        zone = ZoneInfo(time_zone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    hourly = days == 1 and span is None
    today = datetime.fromtimestamp(now / 1000, zone).date()
    if span is not None:
        first, last = span
        days = (last - first).days + 1
    elif hourly:
        first, last = datetime.fromtimestamp((now - _DAY_MS) / 1000, zone).date(), today
    else:
        first, last = today - timedelta(days=days - 1), today
    times = {"since": _iso(now - _DAY_MS), "until": _iso(now)} if hourly else {}
    request = {
        "sinceDay": first.isoformat(),
        "untilDay": last.isoformat(),
        "timeZone": zone.key,
        "resolution": "hour" if hourly else "day",
    }
    if hourly:
        request |= {"sinceTime": times["since"], "untilTime": times["until"]}
    summary = await client.call("usage", "summary", request)
    sessions: dict[str, int] = {}
    for source in summary["sources"]:
        # A session spans buckets, so only the count of its folder is exact.
        sessions[source["provider"]] = sessions.get(source["provider"], 0) + source["sessions"]
    return {
        "days": days,
        "time_zone": zone.key,
        "resolution": request["resolution"],
        "since_day": request["sinceDay"],
        "until_day": request["untilDay"],
        **times,
        "buckets": [_bucket(bucket) for bucket in summary["buckets"]],
        "sessions": {provider: count for provider, count in sorted(sessions.items()) if count},
        "sources": [
            {
                "provider": source["provider"],
                "status": "partial" if source["status"] == "failed" else source["status"],
                "scanned_files": source["scannedFiles"],
                "malformed_records": source["malformedRecords"],
            }
            for source in summary["sources"]
        ],
        "pricing": to_pricing(summary["pricing"]),
        "access_requests": summary["accessRequests"],
    }
