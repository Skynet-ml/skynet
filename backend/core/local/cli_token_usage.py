"""Read token use and cost from the local CLIs' own transcripts and databases.

Ported from T3 Code's usage readers and ``usageAggregation.ts`` (MIT License,
Copyright (c) T3 Tools Inc.). Each CLI keeps a record of every model call on
this machine. This module reads only those local files and never sends them
anywhere:

* Claude Code: ``<CLAUDE_CONFIG_DIR or ~/.claude>/projects/**/*.jsonl``.
* Codex: ``<CODEX_HOME or ~/.codex>/{sessions,archived_sessions}/**/*.jsonl``.
* Pi: the Pi agent session folder (``PI_CODING_AGENT_SESSION_DIR`` and friends).
* Muse: ``<MUSE_HOME or ~/.muse>/sessions/**/session.jsonl``.
* Grok: ``<GROK_HOME or ~/.grok>/sessions/**/updates.jsonl``.
* OpenCode: its SQLite database, opened read-only, plus legacy JSON messages.

Antigravity keeps its token counts in an undocumented protobuf blob, and
Cursor keeps them on its servers, so neither is read here. Zstandard
compressed Claude transcripts (``*.jsonl.zst``) need a codec that the standard
library lacks, so they are skipped.

Records merge into buckets by (day or hour, provider, model). A call that
appears in more than one file counts once. Parsed files stay in memory, keyed
by size and modification time, so a page refresh rereads only changed files.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import cli_token_pricing as pricing

PROVIDERS: tuple[str, ...] = ("claude", "codex", "pi", "opencode", "muse", "grok")
ALLOWED_DAYS: tuple[int, ...] = (1, 7, 30, 90)
_HOUR_MS = 3600 * 1000
# A transcript can be written to for a day or more after its first record, so
# a file older than the window start by less than this can still hold records.
_MTIME_SLACK_MS = 36 * _HOUR_MS
_FORK_COPY_MAX_GAP_MS = 1000
_GROK_TICKS_PER_DOLLAR = 10_000_000_000
_OPENCODE_DB = re.compile(r"^opencode(?:-[A-Za-z0-9_-]+)?\.db$")
_OPENCODE_PREFIXES = {"opencode-go": "opencode_go"}
_OPENCODE_GATEWAYS = frozenset({"opencode", "opencode-go"})
_CODEX_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


@dataclass(frozen=True)
class UsageRecord:
    """One model call, or one turn's summed calls, as a CLI recorded it."""

    provider: str
    timestamp_ms: int
    model: str
    session_id: str
    uncached: int
    cached: int
    cache_creation: int
    output: int
    reasoning: int
    reported_cost_usd: float | None = None
    speed: str = "standard"
    rate_model: str | None = None
    cache_creation_1h: int = 0
    model_calls: int | None = None
    dedupe_key: str | None = None

    @property
    def total(self) -> int:
        """Return all processed tokens: input of every kind plus output.

        Returns:
            The token total.
        """
        return self.uncached + self.cached + self.cache_creation + self.output


class _Channels(TypedDict):
    """Token counts by channel, with the field names of ``UsageRecord``."""

    uncached: int
    cached: int
    cache_creation: int
    output: int
    reasoning: int


@dataclass
class _FileScan:
    """The records and malformed-record count parsed from one file; ``failed`` when it could not be read."""

    records: list[UsageRecord]
    malformed: int = 0
    failed: bool = False


@dataclass
class _SourceScan:
    """What one provider's scan found."""

    provider: str
    found: bool = False
    files: int = 0
    malformed: int = 0
    records: list[UsageRecord] = field(default_factory=list)


def _tokens(value: Any) -> int:
    """Return a token count: a finite positive number truncated, else 0.

    Args:
        value: A JSON value.

    Returns:
        The count.
    """
    number = _finite(value)
    return int(value) if number is not None and number > 0 else 0


def _text(value: Any) -> str:
    """Return ``value`` when it is a string, else an empty string.

    Args:
        value: A JSON value.

    Returns:
        The string.
    """
    return value if isinstance(value, str) else ""


def _obj(value: Any) -> dict[str, Any]:
    """Return ``value`` when it is a JSON object, else an empty dict.

    Args:
        value: A JSON value.

    Returns:
        The object.
    """
    return value if isinstance(value, dict) else {}


def _finite(value: Any) -> float | None:
    """Return a finite number, or ``None``.

    Args:
        value: A JSON value.

    Returns:
        The number as a float.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        # JSON allows integers too large for a float; one bad line must not stop the scan.
        return None
    return number if math.isfinite(number) else None


def _parse_ts(value: Any) -> int | None:
    """Parse an ISO 8601 timestamp string to epoch milliseconds.

    Args:
        value: The JSON value.

    Returns:
        Milliseconds, or ``None`` when it is not a parseable string.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


# Claude Code


def _claude_usage(usage: dict[str, Any]) -> _Channels:
    """Map a Claude ``usage`` object to token channels.

    Args:
        usage: The ``message.usage`` or advisor iteration object.

    Returns:
        Token counts by channel.
    """
    output = _tokens(usage.get("output_tokens"))
    return {
        "uncached": _tokens(usage.get("input_tokens")),
        "cached": _tokens(usage.get("cache_read_input_tokens")),
        "cache_creation": _tokens(usage.get("cache_creation_input_tokens")),
        "output": output,
        "reasoning": min(output, _tokens(_obj(usage.get("output_tokens_details")).get("thinking_tokens"))),
    }


def _parse_claude(entry: dict[str, Any], _state: dict[str, Any]) -> list[UsageRecord]:
    """Read the usage of one Claude Code transcript line.

    Args:
        entry: The parsed line.
        _state: Unused; Claude lines are independent.

    Returns:
        The line's records, plus one per advisor iteration.
    """
    if entry.get("type") != "assistant":
        return []
    message = _obj(entry.get("message"))
    usage = message.get("usage")
    model = _text(message.get("model"))
    timestamp = _parse_ts(entry.get("timestamp"))
    if not isinstance(usage, dict) or timestamp is None or not model or model == "<synthetic>":
        return []
    message_id, request_id = message.get("id"), entry.get("requestId")
    key = (
        None
        if message_id is None and request_id is None
        else f"{message_id if message_id is not None else ''}:{request_id if request_id is not None else ''}"
    )
    speed = "fast" if usage.get("speed") == "fast" else "standard"
    session = _text(entry.get("sessionId"))
    records = [
        UsageRecord(
            provider="claude",
            timestamp_ms=timestamp,
            model=model,
            session_id=session,
            **_claude_usage(usage),
            reported_cost_usd=_finite(entry.get("costUSD")),
            speed=speed,
            cache_creation_1h=_tokens(_obj(usage.get("cache_creation")).get("ephemeral_1h_input_tokens")),
            dedupe_key=key,
        )
    ]
    iterations = usage.get("iterations")
    for index, iteration in enumerate(iterations if isinstance(iterations, list) else []):
        iteration = _obj(iteration)
        advisor_model = _text(iteration.get("model"))
        if iteration.get("type") != "advisor_message" or not advisor_model or advisor_model == "<synthetic>":
            continue
        records.append(
            UsageRecord(
                provider="claude",
                timestamp_ms=timestamp,
                model=advisor_model,
                session_id=session,
                **_claude_usage(iteration),
                speed=speed,
                dedupe_key=None if key is None else f"{key}:advisor:{index}",
            )
        )
    return records


# Codex


def _codex_usage(value: Any) -> dict[str, int] | None:
    """Validate a Codex token-usage object.

    Args:
        value: The JSON value.

    Returns:
        The six counters, or ``None`` when invalid.
    """
    if not isinstance(value, dict):
        return None
    raw = value
    input_tokens, output_tokens = raw.get("input_tokens"), raw.get("output_tokens")
    if not _is_number(input_tokens) or not _is_number(output_tokens):
        return None
    usage = {
        "input_tokens": input_tokens,
        "cached_input_tokens": raw.get("cached_input_tokens", 0),
        "cache_write_input_tokens": raw.get("cache_write_input_tokens", 0),
        "output_tokens": output_tokens,
        "reasoning_output_tokens": raw.get("reasoning_output_tokens", 0),
        "total_tokens": raw.get("total_tokens", input_tokens + output_tokens),
    }
    return _valid_codex(usage)


def _is_number(value: Any) -> bool:
    """Tell whether ``value`` is a JSON number (not a boolean).

    Args:
        value: The JSON value.

    Returns:
        ``True`` for an int or float.
    """
    return isinstance(value, int | float) and not isinstance(value, bool)


def _valid_codex(usage: dict[str, Any]) -> dict[str, int] | None:
    """Check that the counters are non-negative integers that add up.

    Args:
        usage: The six counters.

    Returns:
        The counters as ints, or ``None`` when they break a rule.
    """
    counts: dict[str, int] = {}
    for key in _CODEX_FIELDS:
        number = _finite(usage.get(key))
        if number is None or number < 0 or int(number) != number:
            return None
        counts[key] = int(number)
    if counts["cached_input_tokens"] + counts["cache_write_input_tokens"] > counts["input_tokens"]:
        return None
    if counts["reasoning_output_tokens"] > counts["output_tokens"]:
        return None
    if counts["total_tokens"] < counts["input_tokens"] + counts["output_tokens"]:
        return None
    return counts


def _codex_combine(a: dict[str, int] | None, b: dict[str, int], sign: int = 1) -> dict[str, int] | None:
    """Add (or subtract) counters field by field and validate the result.

    Args:
        a: The left counters; ``None`` counts as zero.
        b: The right counters.
        sign: ``1`` to add, ``-1`` to subtract ``b``.

    Returns:
        The valid result, or ``None``.
    """
    return _valid_codex({key: (a[key] if a else 0) + sign * b[key] for key in _CODEX_FIELDS})


def _codex_initial_state() -> dict[str, Any]:
    """Return a fresh Codex scan state.

    Returns:
        The state dict.
    """
    return {
        "model": "",
        "speed": "standard",
        "session_id": "",
        "last_signature": None,
        "last_cumulative": None,
        "sequence_start": None,
        "latest_at": None,
        "pending": None,
        "ledger": False,
        "malformed": 0,
        "saw_meta": False,
        "suppressing": False,
        "anchor_ms": 0,
    }


def _codex_date(state: dict[str, Any], timestamp: int) -> None:
    """Date the baseline, so an older snapshot re-emitted later is never a rewind.

    Args:
        state: The scan state.
        timestamp: The snapshot time in ms.
    """
    latest = state["latest_at"]
    state["latest_at"] = timestamp if latest is None else max(latest, timestamp)


def _codex_rebase(state: dict[str, Any], cumulative: dict[str, int], timestamp: int) -> None:
    """Move the baseline to a cumulative snapshot.

    Args:
        state: The scan state.
        cumulative: The snapshot's cumulative counters.
        timestamp: The snapshot time in ms.
    """
    state["last_cumulative"] = cumulative
    _codex_date(state, timestamp)
    state["pending"] = None
    # A zeroed baseline restarts the counters, so the sequence start measured against it is void.
    if cumulative["input_tokens"] + cumulative["output_tokens"] == 0:
        state["sequence_start"] = None


def _codex_fork_copy(state: dict[str, Any], timestamp: int) -> bool:
    """Tell whether a usage line is history a fork copied from its parent.

    Forks restamp the parent history in a burst with gaps under a second; the
    first line after a longer gap ends suppression for the rest of the file.

    Args:
        state: The scan state.
        timestamp: The line time in ms.

    Returns:
        ``True`` for a copied line.
    """
    if not state["suppressing"]:
        return False
    if timestamp - state["anchor_ms"] < _FORK_COPY_MAX_GAP_MS:
        state["anchor_ms"] = timestamp
        return True
    state["suppressing"] = False
    state["last_signature"] = None
    return False


def _codex_record(state: dict[str, Any], usage: dict[str, int], attribution: dict[str, Any]) -> UsageRecord:
    """Build a record from Codex counters.

    Args:
        state: The scan state, for the session id.
        usage: The request's counters.
        attribution: ``timestamp``, ``model`` and ``speed`` fixed when the request was read.

    Returns:
        The record. Codex counts cached input inside ``input_tokens``.
    """
    return UsageRecord(
        provider="codex",
        timestamp_ms=attribution["timestamp"],
        model=attribution["model"],
        session_id=state["session_id"],
        uncached=usage["input_tokens"] - usage["cached_input_tokens"] - usage["cache_write_input_tokens"],
        cached=usage["cached_input_tokens"],
        cache_creation=usage["cache_write_input_tokens"],
        output=usage["output_tokens"],
        reasoning=usage["reasoning_output_tokens"],
        speed=attribution["speed"],
    )


def _codex_attribution(state: dict[str, Any], timestamp: int) -> dict[str, Any]:
    """Capture what a request bills as at the time it is read.

    Args:
        state: The scan state.
        timestamp: The request time in ms.

    Returns:
        The attribution dict.
    """
    return {"timestamp": timestamp, "model": state["model"], "speed": state["speed"]}


def _codex_unreported(
    previous: dict[str, int] | None,
    cumulative: dict[str, int],
    last: dict[str, int],
    pending: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """Bill requests an interrupted turn never snapshotted, when they explain the whole gap.

    Args:
        previous: The baseline before this snapshot.
        cumulative: This snapshot's cumulative counters.
        last: This snapshot's last request.
        pending: Requests read since the baseline, each with its ``usage``.

    Returns:
        The requests to bill before ``last``, or ``None`` when they do not reconcile.
    """
    if previous is None or pending is None:
        return None
    for key in _CODEX_FIELDS:
        if cumulative[key] - previous[key] != sum(request["usage"][key] for request in pending):
            return None
    final = pending[-1]
    remainder = _codex_combine(final["usage"], last, -1)
    if remainder is None:
        return None
    bridged = [*pending[:-1], {**final, "usage": remainder}]
    return [request for request in bridged if request["usage"]["input_tokens"] + request["usage"]["output_tokens"] > 0]


def _codex_speed(tier: Any) -> str:
    """Map a Codex service tier to a billing speed.

    Args:
        tier: The ``service_tier`` value.

    Returns:
        ``fast``, ``ultrafast`` or ``standard``.
    """
    if tier in ("priority", "fast"):
        return "fast"
    if tier == "ultrafast":
        return "ultrafast"
    return "standard"


def _parse_codex(entry: dict[str, Any], state: dict[str, Any]) -> list[UsageRecord]:
    """Read one Codex rollout line, carrying model, tier and baselines in ``state``.

    ``token_count`` snapshots carry no model, so the model comes from the last
    ``turn_context``. Identified ``token_usage_record`` lines are authoritative;
    legacy snapshots must reconcile with the cumulative counters.

    Args:
        entry: The parsed line.
        state: The file's scan state.

    Returns:
        The records the line bills.
    """
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return []
    kind = entry.get("type")
    if kind == "session_meta":
        # Only the first meta names this session; copied ancestor metas would misattribute later lines.
        if state["saw_meta"]:
            return []
        state["saw_meta"] = True
        session = payload.get("id", payload.get("session_id"))
        if isinstance(session, str):
            state["session_id"] = session
        meta_at = _parse_ts(entry.get("timestamp"))
        spawn = _obj(_obj(_obj(payload.get("source")).get("subagent")).get("thread_spawn"))
        forked = isinstance(payload.get("forked_from_id"), str) or isinstance(spawn.get("parent_thread_id"), str)
        if meta_at is not None and forked:
            state["suppressing"] = True
            state["anchor_ms"] = meta_at
        return []
    if kind == "turn_context":
        state["ledger"] = False
        if isinstance(payload.get("model"), str):
            state["model"] = payload["model"]
        return []
    if kind == "token_usage_record":
        timestamp = _parse_ts(entry.get("timestamp"))
        usage = _codex_usage(payload.get("usage"))
        if timestamp is None or usage is None or not state["model"]:
            return []
        if _codex_fork_copy(state, timestamp):
            return []
        response_id = payload.get("response_id")
        if isinstance(response_id, str) and response_id:
            pending = state["pending"] or []
            state["ledger"] = True
            for request in pending:
                state["last_cumulative"] = _codex_combine(state["last_cumulative"], request["usage"])
            state["last_cumulative"] = _codex_combine(state["last_cumulative"], usage)
            _codex_date(state, timestamp)
            state["pending"] = None
            records = [_codex_record(state, request["usage"], request) for request in pending]
            records.append(
                replace(
                    _codex_record(state, usage, _codex_attribution(state, timestamp)),
                    dedupe_key=json.dumps(["codex", state["session_id"], response_id]),
                )
            )
            return records
        state["ledger"] = False
        state["pending"] = [*(state["pending"] or []), {**_codex_attribution(state, timestamp), "usage": usage}]
        return []
    if payload.get("type") == "thread_settings_applied":
        settings = payload.get("thread_settings")
        if isinstance(settings, dict):
            state["speed"] = _codex_speed(settings.get("service_tier"))
        return []
    if payload.get("type") != "token_count":
        return []
    return _parse_codex_snapshot(entry, payload, state)


def _codex_malformed(state: dict[str, Any], count: int = 1) -> list[UsageRecord]:
    """Count malformed records and bill nothing.

    Args:
        state: The scan state.
        count: How many records were malformed.

    Returns:
        An empty list.
    """
    state["malformed"] += count
    return []


def _parse_codex_snapshot(entry: dict[str, Any], payload: dict[str, Any], state: dict[str, Any]) -> list[UsageRecord]:
    """Read one Codex ``token_count`` snapshot.

    Args:
        entry: The parsed line.
        payload: Its payload.
        state: The file's scan state.

    Returns:
        The records the snapshot bills.
    """
    info = payload.get("info")
    timestamp = _parse_ts(entry.get("timestamp"))
    if not isinstance(info, dict) or timestamp is None or not state["model"]:
        return []
    last = _codex_usage(info.get("last_token_usage"))
    has_cumulative = info.get("total_token_usage") is not None
    cumulative = _codex_usage(info.get("total_token_usage")) if has_cumulative else None

    if _codex_fork_copy(state, timestamp):
        # Copied history is billed in the parent, but sets the child's baseline.
        signature = None if last is None else tuple(last.values())
        if cumulative is not None:
            _codex_rebase(state, cumulative, timestamp)
        elif not has_cumulative and last is not None and signature != state["last_signature"]:
            state["last_cumulative"] = _codex_combine(state["last_cumulative"], last)
            _codex_date(state, timestamp)
        state["last_signature"] = signature
        return []

    # Snapshots can rewind on resume; identified ledger requests already billed this turn.
    if state["ledger"]:
        if cumulative is not None:
            _codex_rebase(state, cumulative, timestamp)
        return []

    previous = state["last_cumulative"]
    latest_at = state["latest_at"]
    pending = state["pending"]
    if cumulative is not None:
        _codex_rebase(state, cumulative, timestamp)
    if last is None or (has_cumulative and cumulative is None):
        return _codex_malformed(state)
    # Zero counters report context size, not a request.
    if last["input_tokens"] + last["output_tokens"] == 0:
        state["last_signature"] = None
        return []
    if cumulative is not None and previous is not None and cumulative == previous:
        return []
    if last["total_tokens"] != last["input_tokens"] + last["output_tokens"]:
        return _codex_malformed(state)

    signature = tuple(last.values())
    unreported: list[dict[str, Any]] = []
    if cumulative is not None:
        # A session resumed in a new Codex process restarts its counters at this request.
        restarted = cumulative == last
        sequence_start = (timestamp, signature)
        if restarted and sequence_start == state["sequence_start"]:
            state["last_cumulative"] = previous
            if latest_at is None:
                state["latest_at"] = None
            return []
        lowered = previous is not None and any(cumulative[key] < previous[key] for key in _CODEX_FIELDS)
        rewound = lowered and latest_at is not None and timestamp > latest_at
        if previous is None or rewound:
            reconciled = _codex_combine(cumulative, last, -1) is not None
        else:
            reconciled = all(cumulative[key] - previous[key] == last[key] for key in _CODEX_FIELDS)
        if not restarted and not reconciled:
            bridged = _codex_unreported(previous, cumulative, last, pending)
            if bridged is None:
                # A rejected snapshot older than the baseline is a replay, not the next baseline.
                replayed = latest_at is not None and (
                    timestamp < latest_at
                    or (
                        timestamp == latest_at
                        and lowered
                        and cumulative["input_tokens"] + cumulative["output_tokens"] > 0
                    )
                )
                if replayed:
                    state["last_cumulative"] = previous
                    if pending is not None:
                        state["pending"] = pending
                return _codex_malformed(state)
            unreported = bridged
        elif not restarted and rewound:
            final = pending[-1] if pending else None
            if pending and final is not None:
                _codex_malformed(state, len(pending) - (1 if final["usage"] == last else 0))
        if restarted:
            state["sequence_start"] = sequence_start
    else:
        if signature == state["last_signature"]:
            return []
        advanced = _codex_combine(previous, last)
        if advanced is None:
            return _codex_malformed(state)
        state["last_cumulative"] = advanced
        _codex_date(state, timestamp)
    state["last_signature"] = signature
    records = [_codex_record(state, request["usage"], request) for request in unreported]
    records.append(_codex_record(state, last, _codex_attribution(state, timestamp)))
    return records


# Pi


def _parse_pi(entry: dict[str, Any], state: dict[str, Any]) -> list[UsageRecord]:
    """Read one Pi session line.

    Args:
        entry: The parsed line.
        state: The file's scan state, which carries the session id.

    Returns:
        The line's record, if it has usage.
    """
    kind = entry.get("type")
    if kind == "session":
        if isinstance(entry.get("id"), str):
            state["session_id"] = entry["id"]
        return []
    entry_id, stamp = _text(entry.get("id")), _text(entry.get("timestamp"))
    if not entry_id or not stamp:
        return []
    provider = model_name = response_model = ""
    if kind == "message":
        message = _obj(entry.get("message"))
        role = message.get("role")
        if role == "assistant":
            provider, model_name = _text(message.get("provider")), _text(message.get("model"))
            response_model = _text(message.get("responseModel"))
        elif role != "toolResult":
            return []
        usage = message.get("usage")
    elif kind == "usage":
        provider, model_name = _text(entry.get("provider")), _text(entry.get("model"))
        usage = entry.get("usage")
    elif kind in ("compaction", "branch_summary"):
        usage = entry.get("usage")
    else:
        return []
    timestamp = _parse_ts(stamp)
    if not isinstance(usage, dict) or timestamp is None:
        return []
    rate_model = response_model or model_name
    model = f"{provider}/{rate_model}" if provider and rate_model else "Tools/summaries"
    output = _tokens(usage.get("output"))
    cost = _finite(_obj(usage.get("cost")).get("total"))
    record = UsageRecord(
        provider="pi",
        timestamp_ms=timestamp,
        model=model,
        rate_model=rate_model if provider and rate_model else None,
        session_id=state.get("session_id", ""),
        uncached=_tokens(usage.get("input")),
        cached=_tokens(usage.get("cacheRead")),
        cache_creation=_tokens(usage.get("cacheWrite")),
        output=output,
        reasoning=min(output, _tokens(usage.get("reasoning"))),
        reported_cost_usd=cost if cost is not None and cost > 0 else None,
        dedupe_key=json.dumps(["pi", entry_id, stamp, model]),
    )
    if record.total == 0 and record.reported_cost_usd is None:
        return []
    return [record]


# Muse


def _parse_muse(entry: dict[str, Any], _state: dict[str, Any]) -> list[UsageRecord]:
    """Read one Muse session event.

    Args:
        entry: The parsed line.
        _state: Unused.

    Returns:
        The event's record, if it is a completed model call.
    """
    if entry.get("record_type") != "event" or entry.get("payload_type") != "runtime.session":
        return []
    payload = _obj(entry.get("payload"))
    event = _obj(payload.get("event"))
    recorded = entry.get("recorded_at")
    if event.get("kind") not in ("model_completed", "automated_review_completed"):
        return []
    if isinstance(recorded, bool) or not isinstance(recorded, int) or recorded < 0:
        return []
    model_ref = event.get("model")
    model = model_ref if isinstance(model_ref, str) else _text(_obj(model_ref).get("model_id"))
    usage = _obj(event.get("usage"))
    if not model or not usage:
        return []
    input_tokens = _tokens(usage.get("input_tokens"))
    read = next(
        (usage[key] for key in ("cache_read_tokens", "cached_input_tokens", "cached_tokens") if key in usage), 0
    )
    cached = min(input_tokens, _tokens(read))
    cache_creation = min(input_tokens - cached, _tokens(usage.get("cache_write_tokens")))
    output = _tokens(usage.get("output_tokens"))
    record = UsageRecord(
        provider="muse",
        # Muse records microseconds.
        timestamp_ms=recorded // 1000,
        model=model,
        session_id=_text(_obj(entry.get("stream")).get("id")),
        uncached=input_tokens - cached - cache_creation,
        cached=cached,
        cache_creation=cache_creation,
        output=output,
        reasoning=min(output, _tokens(usage.get("reasoning_tokens"))),
        dedupe_key=json.dumps(["muse", payload.get("source_run_record_id") or entry.get("id")]),
    )
    return [record] if record.total > 0 else []


# Grok


def _parse_grok(entry: dict[str, Any], _state: dict[str, Any]) -> list[UsageRecord]:
    """Read one Grok ``turn_completed`` update.

    Args:
        entry: The parsed line.
        _state: Unused.

    Returns:
        One record per model the turn used.
    """
    params = _obj(entry.get("params"))
    update = _obj(params.get("update"))
    usage = update.get("usage")
    if update.get("sessionUpdate") != "turn_completed" or not isinstance(usage, dict):
        return []
    stamp = _finite(_obj(params.get("_meta")).get("agentTimestampMs"))
    if stamp is None:
        raw = _finite(entry.get("timestamp"))
        stamp = None if raw is None else (raw if raw > 1e12 else raw * 1000)
    if stamp is None:
        return []
    timestamp = int(stamp)
    session, prompt = _text(params.get("sessionId")), _text(update.get("prompt_id"))

    def totals(source: dict[str, Any]) -> _Channels:
        """Map a Grok usage object to token channels.

        Args:
            source: The top-level usage or one ``modelUsage`` entry.

        Returns:
            Token counts by channel.
        """
        input_tokens, output = _tokens(source.get("inputTokens")), _tokens(source.get("outputTokens"))
        cached, created = _tokens(source.get("cachedReadTokens")), _tokens(source.get("cacheCreationTokens"))
        return {
            "uncached": max(0, input_tokens - cached - created),
            "cached": cached,
            "cache_creation": created,
            "output": output,
            "reasoning": min(output, _tokens(source.get("reasoningTokens"))),
        }

    def ticks(source: dict[str, Any]) -> float | None:
        """Return the reported USD cost from ``costUsdTicks``.

        Args:
            source: A usage object.

        Returns:
            USD, or ``None`` when absent or invalid.
        """
        value = _finite(source.get("costUsdTicks"))
        return None if value is None or value < 0 else value / _GROK_TICKS_PER_DOLLAR

    def key(model: str) -> str | None:
        """Build the dedupe key of one model's share of the turn.

        Args:
            model: The model name.

        Returns:
            The key, or ``None`` without a prompt id.
        """
        return f"{session}:{prompt}:{timestamp}:{model}" if prompt else None

    top_cost = ticks(usage)
    top_calls = _tokens(usage.get("modelCalls"))
    by_model = _obj(usage.get("modelUsage"))
    if not by_model:
        channel = totals(usage)
        if sum(channel[name] for name in ("uncached", "cached", "cache_creation", "output")) == 0:
            return []
        return [
            UsageRecord(
                provider="grok",
                timestamp_ms=timestamp,
                model="grok",
                session_id=session,
                **channel,
                reported_cost_usd=top_cost,
                model_calls=top_calls if top_calls > 1 else None,
                dedupe_key=key("grok"),
            )
        ]
    entries = [(model, _obj(value)) for model, value in by_model.items()]
    shares = {model: totals(value) for model, value in entries}
    ticked = {model: ticks(value) for model, value in entries}
    known = sum(cost for cost in ticked.values() if cost is not None)
    rest = max(0.0, top_cost - known) if top_cost is not None else None
    unticked_tokens = sum(
        sum(shares[model][name] for name in ("uncached", "cached", "cache_creation", "output"))
        for model, cost in ticked.items()
        if cost is None
    )
    records = []
    for model, value in entries:
        channel = shares[model]
        cost = ticked[model]
        if cost is None and rest is not None and unticked_tokens > 0:
            weight = sum(channel[name] for name in ("uncached", "cached", "cache_creation", "output"))
            cost = rest * weight / unticked_tokens
        calls = _tokens(value.get("modelCalls")) or (top_calls if len(entries) == 1 and top_calls else 1)
        records.append(
            UsageRecord(
                provider="grok",
                timestamp_ms=timestamp,
                model=model,
                session_id=session,
                **channel,
                reported_cost_usd=cost,
                model_calls=calls,
                dedupe_key=key(model),
            )
        )
    return records


# OpenCode


def _parse_opencode(
    source: str, fallback_id: str = "", fallback_session: str = "", fallback_ms: Any = None
) -> UsageRecord | None:
    """Read one OpenCode assistant message.

    OpenCode counts reasoning apart from output, so it is added to output here.

    Args:
        source: The message JSON.
        fallback_id: The row or file id.
        fallback_session: The row's session id.
        fallback_ms: The row's creation time.

    Returns:
        The record, or ``None`` when the message has no usage.
    """
    try:
        message = json.loads(source)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    if "role" in message and message["role"] != "assistant":
        return None
    usage = _obj(message.get("tokens"))
    cache = _obj(usage.get("cache"))
    ref = _obj(message.get("model"))
    model = _text(ref.get("id")) or _text(ref.get("modelID")) or _text(message.get("modelID"))
    provider_id = _text(ref.get("providerID")) or _text(message.get("providerID"))
    created = _obj(message.get("time")).get("created", fallback_ms)
    timestamp = _finite(created)
    if not model or timestamp is None:
        return None
    reasoning = _tokens(usage.get("reasoning"))
    entry_id = fallback_id or _text(message.get("id"))
    cost = _finite(message.get("cost"))
    free = provider_id in _OPENCODE_GATEWAYS and model.endswith("-free")
    prefix = _OPENCODE_PREFIXES.get(provider_id)
    record = UsageRecord(
        provider="opencode",
        timestamp_ms=int(timestamp),
        model=model,
        rate_model=f"{prefix}/{model}" if prefix and "/" not in model else None,
        session_id=fallback_session or _text(message.get("sessionID")),
        uncached=_tokens(usage.get("input")),
        cached=_tokens(cache.get("read")),
        cache_creation=_tokens(cache.get("write")),
        output=_tokens(usage.get("output")) + reasoning,
        reasoning=reasoning,
        # OpenCode records zero for unknown rates and subscriptions alike; only its free gateway models are free.
        reported_cost_usd=cost if cost is not None and (cost > 0 or (free and cost == 0)) else None,
        dedupe_key=f"opencode:{entry_id}" if entry_id else None,
    )
    return record if record.total > 0 else None


_OPENCODE_SELECT = """
SELECT id, session_id, {created} AS created, json_object(
  'tokens', data -> '$.tokens', 'cost', data -> '$.cost',
  'model', data -> '$.model', 'modelID', data -> '$.modelID',
  'providerID', data -> '$.providerID',
  'time', data -> '$.time', 'id', data -> '$.id', 'sessionID', data -> '$.sessionID'
) AS data
FROM {table}
WHERE {where} (CASE WHEN typeof(data) = 'text' AND json_valid(data)
  THEN json_type(data, '$.role') IS NULL OR data ->> '$.role' = 'assistant' END)
"""


def _read_opencode_db(path: Path, since_ms: int) -> _FileScan:
    """Read assistant messages from one OpenCode database, read-only.

    Args:
        path: The database file.
        since_ms: Skip rows created before this time.

    Returns:
        The parsed records; ``malformed`` is 1 when SQLite failed.
    """
    scan = _FileScan([])
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.1)
    except sqlite3.Error:
        return _FileScan([], 1, failed=True)
    try:
        connection.execute("PRAGMA busy_timeout = 100")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in ("message", "session_message"):
            if table not in tables:
                continue
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            predicates = ["type IN ('assistant', 'compaction')"] if table == "session_message" else []
            params: list[Any] = []
            if "time_created" in columns:
                predicates.append("time_created >= ?")
                params.append(since_ms)
            sql = _OPENCODE_SELECT.format(
                created="time_created" if "time_created" in columns else "NULL",
                table=table,
                where="".join(f"{predicate} AND " for predicate in predicates),
            )
            for row_id, session, created, data in connection.execute(sql, params):
                record = _parse_opencode(_text(data), _text(row_id), _text(session), created)
                if record is not None:
                    scan.records.append(record)
    except sqlite3.Error:
        scan.malformed += 1
        scan.failed = True
    finally:
        connection.close()
    return scan


# File scanning


_cache_lock = threading.Lock()
_file_cache: dict[str, tuple[tuple[Any, ...], _FileScan]] = {}


def _cached_scan(path: Path, stamp: tuple[Any, ...], read: Callable[[], _FileScan]) -> _FileScan:
    """Return a file's parsed records, reparsing only when its stamp changed.

    Args:
        path: The file.
        stamp: Its size and modification time (and anything else that changes the result).
        read: Parses the file.

    Returns:
        The scan.
    """
    key = str(path)
    held = _file_cache.get(key)
    if held is not None and held[0] == stamp:
        return held[1]
    scan = read()
    # A permission change or a released lock leaves the stamp as it was, so a failed read is tried again.
    if not scan.failed:
        _file_cache[key] = (stamp, scan)
    return scan


def reset_cache() -> None:
    """Forget every parsed file."""
    with _cache_lock:
        _file_cache.clear()


def _read_jsonl(
    path: Path,
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
    state: dict[str, Any],
) -> _FileScan:
    """Parse the usage lines of one JSONL transcript.

    A byte marker check skips most lines before JSON parsing. Line content is
    never logged.

    Args:
        path: The transcript.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.
        state: The provider's per-file state.

    Returns:
        The records, plus the parser's malformed count.
    """
    records: list[UsageRecord] = []
    try:
        with path.open("rb") as handle:
            for line in handle:
                if not any(marker in line for marker in markers):
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    records.extend(parse(entry, state))
    except OSError:
        return _FileScan(records, 1, failed=True)
    return _FileScan(records, int(state.get("malformed", 0)))


def _is_dir(path: Path) -> bool:
    """Return whether ``path`` is a folder; one whose parent cannot be read counts as missing.

    Args:
        path: The path.

    Returns:
        Whether it is a folder.
    """
    try:
        return path.is_dir()
    except OSError:
        return False


def _walk(root: Path, accept: Callable[[str], bool], since_ms: int) -> Iterable[tuple[Path, os.stat_result]]:
    """List files under ``root`` that ``accept`` admits and that changed since ``since_ms``.

    Args:
        root: The folder to walk.
        accept: Tests a file name.
        since_ms: The earliest modification time to keep.

    Yields:
        ``(path, stat)`` pairs.
    """
    for folder, _dirs, names in os.walk(root):
        for name in names:
            if not accept(name):
                continue
            path = Path(folder) / name
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime * 1000 >= since_ms:
                yield path, stat


def _expand(value: str, home: Path) -> Path:
    """Expand a leading ``~`` against ``home``.

    Args:
        value: A path string.
        home: The user's home folder.

    Returns:
        The path.
    """
    if value == "~" or value.startswith("~/"):
        return home / value[2:]
    return Path(value)


def _transcript_roots(provider: str, env: Mapping[str, str], home: Path) -> list[Path]:
    """Return the folders that hold a provider's transcripts.

    Args:
        provider: A JSONL provider id.
        env: The environment variables.
        home: The user's home folder.

    Returns:
        The candidate folders, existing or not.
    """
    if provider == "claude":
        return [_expand(env.get("CLAUDE_CONFIG_DIR") or "~/.claude", home) / "projects"]
    if provider == "codex":
        codex_home = _expand(env.get("CODEX_HOME") or "~/.codex", home)
        return [codex_home / "sessions", codex_home / "archived_sessions"]
    if provider == "grok":
        return [_expand(env.get("GROK_HOME") or "~/.grok", home) / "sessions"]
    if provider == "muse":
        return [_expand(env.get("MUSE_HOME") or "~/.muse", home) / "sessions"]
    if provider == "pi":
        if env.get("PI_CODING_AGENT_SESSION_DIR"):
            return [_expand(env["PI_CODING_AGENT_SESSION_DIR"], home)]
        agent_dir = _expand(env.get("PI_CODING_AGENT_DIR") or "~/.pi/agent", home)
        try:
            configured = _text(_obj(json.loads((agent_dir / "settings.json").read_text("utf-8"))).get("sessionDir"))
        except (OSError, ValueError):
            configured = ""
        if configured and _expand(configured, home).is_absolute():
            return [_expand(configured, home)]
        return [agent_dir / "sessions"]
    return []


_JSONL_FORMATS: dict[str, tuple[Callable[[str], bool], tuple[bytes, ...], Callable[..., list[UsageRecord]]]] = {
    "claude": (lambda name: name.endswith(".jsonl"), (b'"usage"',), _parse_claude),
    "codex": (
        lambda name: name.endswith(".jsonl"),
        (b'"token_count"', b'"token_usage_record"', b'"turn_context"', b'"thread_settings_applied"', b'"session_meta"'),
        _parse_codex,
    ),
    "pi": (lambda name: name.endswith(".jsonl"), (b'"usage"', b'"session"'), _parse_pi),
    "muse": (
        lambda name: name == "session.jsonl",
        (b'"model_completed"', b'"automated_review_completed"'),
        _parse_muse,
    ),
    "grok": (lambda name: name == "updates.jsonl", (b'"turn_completed"',), _parse_grok),
}


def _codex_cross_file_keys(records: list[UsageRecord]) -> list[UsageRecord]:
    """Key unkeyed Codex records so a rollout that moved folders counts once.

    Args:
        records: One file's records.

    Returns:
        The records, each with a dedupe key.
    """
    seen: dict[str, int] = {}
    keyed = []
    for record in records:
        if record.dedupe_key is not None:
            keyed.append(record)
            continue
        base = json.dumps(
            [
                "codex",
                record.session_id,
                record.timestamp_ms,
                record.model,
                [record.uncached, record.cached, record.cache_creation, record.output, record.reasoning],
            ]
        )
        count = seen.get(base, 0)
        seen[base] = count + 1
        keyed.append(replace(record, dedupe_key=f"{base}#{count}"))
    return keyed


def _scan_jsonl_provider(provider: str, env: Mapping[str, str], home: Path, since_ms: int) -> _SourceScan:
    """Scan one JSONL provider's transcripts.

    Args:
        provider: The provider id.
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest file modification time to read.

    Returns:
        The provider's scan.
    """
    accept, markers, parse = _JSONL_FORMATS[provider]
    source = _SourceScan(provider)
    for root in _transcript_roots(provider, env, home):
        if not _is_dir(root):
            continue
        source.found = True
        for path, stat in _walk(root, accept, since_ms):

            def read(path: Path = path) -> _FileScan:
                """Parse this file with a fresh state.

                Args:
                    path: The file.

                Returns:
                    The scan.
                """
                state = _codex_initial_state() if provider == "codex" else {}
                scan = _read_jsonl(path, markers, parse, state)
                if provider == "codex":
                    scan.records = _codex_cross_file_keys(scan.records)
                return scan

            scan = _cached_scan(path, (stat.st_size, stat.st_mtime_ns), read)
            source.files += 1
            source.malformed += scan.malformed
            source.records.extend(scan.records)
    return source


def _opencode_roots(env: Mapping[str, str], home: Path) -> list[Path]:
    """Return OpenCode's data folders.

    Args:
        env: The environment variables.
        home: The user's home folder.

    Returns:
        The folders.
    """
    if env.get("OPENCODE_DATA_DIR"):
        return [_expand(part.strip(), home) for part in env["OPENCODE_DATA_DIR"].split(",") if part.strip()]
    xdg = env.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "share"
    return [base / "opencode"]


def _scan_opencode(env: Mapping[str, str], home: Path, since_ms: int) -> _SourceScan:
    """Scan OpenCode's databases and legacy JSON messages.

    Args:
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest message time to read.

    Returns:
        The provider's scan.
    """
    source = _SourceScan("opencode")
    for root in _opencode_roots(env, home):
        if not _is_dir(root):
            continue
        source.found = True
        seen: set[str] = set()
        try:
            children = [child.name for child in root.iterdir()]
        except OSError:
            source.malformed += 1
            continue
        names = sorted(filter(_OPENCODE_DB.match, children), key=lambda name: name != "opencode.db")
        for name in names:
            path = root / name
            stamps = []
            for suffix in ("", "-wal"):
                try:
                    stat = Path(f"{path}{suffix}").stat()
                    stamps.append((stat.st_size, stat.st_mtime_ns))
                except OSError:
                    stamps.append(None)
            scan = _cached_scan(path, (*stamps, since_ms), lambda path=path: _read_opencode_db(path, since_ms))
            source.files += 1
            source.malformed += scan.malformed
            source.records.extend(scan.records)
            seen.update(record.dedupe_key or "" for record in scan.records)
        legacy = root / "storage" / "message"
        if not _is_dir(legacy):
            continue
        for path, stat in _walk(legacy, lambda name: name.endswith(".json"), since_ms):
            if f"opencode:{path.stem}" in seen:
                continue

            def read(path: Path = path) -> _FileScan:
                """Parse one legacy message file.

                Args:
                    path: The file.

                Returns:
                    The scan.
                """
                try:
                    record = _parse_opencode(path.read_text("utf-8"), path.stem)
                except OSError:
                    return _FileScan([], 1, failed=True)
                except UnicodeDecodeError:
                    return _FileScan([], 1)
                return _FileScan([record] if record else [])

            scan = _cached_scan(path, (stat.st_size, stat.st_mtime_ns), read)
            source.files += 1
            source.malformed += scan.malformed
            source.records.extend(scan.records)
    return source


# Aggregation


def _merge(provider: str, first: UsageRecord, other: UsageRecord) -> UsageRecord:
    """Merge two copies of one call.

    Claude streams copies that grow, so the largest count of each channel wins.
    Grok copies can carry a summed retry, so the smallest wins. The first copy
    keeps its time, model and bucket.

    Args:
        provider: The provider id.
        first: The copy read first.
        other: A later copy.

    Returns:
        The merged record.
    """
    pick = min if provider == "grok" else max

    def optional(a: Any, b: Any) -> Any:
        """Pick between two optional values.

        Args:
            a: The first value.
            b: The second value.

        Returns:
            The chosen value, or the one that is set.
        """
        if a is None or b is None:
            return a if b is None else b
        return pick(a, b)

    return replace(
        first,
        uncached=pick(first.uncached, other.uncached),
        cached=pick(first.cached, other.cached),
        cache_creation=pick(first.cache_creation, other.cache_creation),
        output=pick(first.output, other.output),
        reasoning=pick(first.reasoning, other.reasoning),
        reported_cost_usd=optional(first.reported_cost_usd, other.reported_cost_usd),
        cache_creation_1h=pick(first.cache_creation_1h, other.cache_creation_1h),
        model_calls=optional(first.model_calls, other.model_calls),
    )


def _zone(name: str) -> ZoneInfo | Any:
    """Resolve an IANA time zone, falling back to UTC.

    Args:
        name: The zone name.

    Returns:
        The zone.
    """
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def _iso(ms: int) -> str:
    """Format epoch milliseconds like JavaScript's ``toISOString``.

    Args:
        ms: Milliseconds since the epoch.

    Returns:
        ``YYYY-MM-DDTHH:MM:SS.mmmZ``.
    """
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


@dataclass
class _Bucket:
    """Running totals of one (day or hour, provider, model) bucket."""

    day: str
    hour_start: str | None
    provider: str
    model: str
    uncached: int = 0
    cached: int = 0
    cache_creation: int = 0
    output: int = 0
    reasoning: int = 0
    cost_usd: float = 0.0
    cache_savings_usd: float = 0.0
    categories: dict[str, float] | None = None
    fast_cost_usd: float = 0.0
    ultrafast_cost_usd: float = 0.0
    speed_premium_usd: float = 0.0
    records: int = 0
    reported_records: int = 0
    unpriced_records: int = 0
    unpriced_tokens: int = 0
    sessions: set[str] = field(default_factory=set)

    def add(self, record: UsageRecord, priced: pricing.PricedRecord) -> None:
        """Add one priced record.

        Args:
            record: The record.
            priced: Its price.
        """
        self.uncached += record.uncached
        self.cached += record.cached
        self.cache_creation += record.cache_creation
        self.output += record.output
        self.reasoning += record.reasoning
        self.cost_usd += priced.cost_usd
        self.cache_savings_usd += priced.cache_savings_usd
        if priced.categories is not None:
            held = self.categories or {"input": 0.0, "cache_read": 0.0, "cache_write": 0.0, "output": 0.0}
            self.categories = {name: held[name] + priced.categories[name] for name in held}
        if record.speed == "fast":
            self.fast_cost_usd += priced.cost_usd
        elif record.speed == "ultrafast":
            self.ultrafast_cost_usd += priced.cost_usd
        self.speed_premium_usd += priced.speed_premium_usd
        self.records += 1
        if priced.source == "providerReported":
            self.reported_records += 1
        if priced.source == "unpriced":
            self.unpriced_records += 1
            self.unpriced_tokens += record.total
        if record.session_id:
            self.sessions.add(record.session_id)

    def to_dict(self) -> dict[str, Any]:
        """Return the bucket as the API document.

        Returns:
            The bucket, with costs in USD.
        """
        if self.unpriced_records == self.records:
            source = "unpriced"
        elif self.reported_records == self.records:
            source = "providerReported"
        else:
            source = "modelPriced"
        bucket: dict[str, Any] = {
            "day": self.day,
            "provider": self.provider,
            "model": self.model,
            "totals": {
                "uncached_input_tokens": self.uncached,
                "cached_input_tokens": self.cached,
                "cache_creation_tokens": self.cache_creation,
                "output_tokens": self.output,
                "reasoning_tokens": self.reasoning,
            },
            "cost_usd": self.cost_usd,
            "cache_savings_usd": self.cache_savings_usd,
            "category_cost_usd": (
                None if self.categories is None else {name: round(v, 6) for name, v in self.categories.items()}
            ),
            "fast_cost_usd": round(self.fast_cost_usd, 6),
            "ultrafast_cost_usd": round(self.ultrafast_cost_usd, 6),
            "speed_premium_usd": round(self.speed_premium_usd, 6),
            "cost_source": source,
            "records": self.records,
            "unpriced_records": self.unpriced_records,
            "unpriced_tokens": self.unpriced_tokens,
            "sessions": len(self.sessions),
        }
        if self.hour_start is not None:
            bucket["hour_start"] = self.hour_start
        return bucket


def aggregate(
    sources: Iterable[_SourceScan],
    table: dict[str, pricing.ModelRates],
    *,
    days: int,
    time_zone: str,
    now_ms: int,
) -> dict[str, Any]:
    """Price records and sum them into buckets.

    One day gives 24 hourly buckets that end now. Longer periods give calendar
    days in ``time_zone`` that end today. Keyed copies merge after the scan;
    the first copy picks the bucket, and a copy outside the window still claims
    its key so a later copy inside it is not counted.

    Args:
        sources: The provider scans.
        table: The price table.
        days: 1, 7, 30 or 90.
        time_zone: An IANA zone name.
        now_ms: The current time.

    Returns:
        The window fields, the sorted ``buckets`` list, and the distinct
        ``sessions`` count of each provider.
    """
    zone = _zone(time_zone)
    hourly = days == 1
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    since_ms = now_ms - 24 * _HOUR_MS
    since_day = datetime.fromtimestamp(since_ms / 1000, zone).date() if hourly else today - timedelta(days=days - 1)
    buckets: dict[tuple[str, str | None, str, str], _Bucket] = {}
    keyed: dict[tuple[str, str], list[Any]] = {}

    def bucket_of(record: UsageRecord) -> tuple[str, str | None, str, str] | None:
        """Return the bucket key of a record, or ``None`` outside the window.

        Args:
            record: The record.

        Returns:
            The key.
        """
        try:
            day = datetime.fromtimestamp(record.timestamp_ms / 1000, zone).date()
        except (OverflowError, ValueError, OSError):
            return None
        if hourly:
            if not since_ms <= record.timestamp_ms <= now_ms:
                return None
            index = min(23, (record.timestamp_ms - since_ms) // _HOUR_MS)
            return (day.isoformat(), _iso(since_ms + index * _HOUR_MS), record.provider, record.model)
        if not since_day <= day <= today:
            return None
        return (day.isoformat(), None, record.provider, record.model)

    def add(key: tuple[str, str | None, str, str], record: UsageRecord) -> None:
        """Price a record and add it to its bucket.

        Args:
            key: The bucket key.
            record: The record.
        """
        rates = pricing.lookup_rates(table, record.rate_model) or pricing.lookup_rates(table, record.model)
        priced = pricing.price_record(
            rates,
            {
                "uncached": record.uncached,
                "cached": record.cached,
                "cache_creation": record.cache_creation,
                "output": record.output,
            },
            speed=record.speed,
            reported_cost_usd=record.reported_cost_usd,
            cache_creation_1h=record.cache_creation_1h,
            model_calls=record.model_calls,
        )
        bucket = buckets.get(key)
        if bucket is None:
            bucket = buckets[key] = _Bucket(*key)
        bucket.add(record, priced)

    for source in sources:
        for record in source.records:
            if record.dedupe_key is None:
                key = bucket_of(record)
                if key is not None:
                    add(key, record)
                continue
            claim = (record.provider, record.dedupe_key)
            held = keyed.get(claim)
            if held is None:
                keyed[claim] = [bucket_of(record), record]
            else:
                held[1] = _merge(record.provider, held[1], record)
    for key, record in keyed.values():
        if key is not None:
            add(key, record)
    ordered = sorted(buckets.values(), key=lambda b: (b.day, b.hour_start or "", b.provider, b.model))
    # A session spans buckets, so the page cannot sum the bucket counts; it gets each provider's own.
    sessions: dict[str, set[str]] = {}
    for bucket in ordered:
        sessions.setdefault(bucket.provider, set()).update(bucket.sessions)
    window: dict[str, Any] = {
        "days": days,
        "time_zone": getattr(zone, "key", "UTC"),
        "resolution": "hour" if hourly else "day",
        "since_day": since_day.isoformat(),
        "until_day": today.isoformat(),
        "buckets": [bucket.to_dict() for bucket in ordered],
        "sessions": {provider: len(ids) for provider, ids in sorted(sessions.items())},
    }
    if hourly:
        window["since"] = _iso(since_ms)
        window["until"] = _iso(now_ms)
    return window


def read_token_usage(
    days: int,
    time_zone: str,
    *,
    state_dir: str,
    now_ms: int | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Read, price and sum the local CLIs' token use for a period.

    Args:
        days: 1 (hourly, the past 24 hours), 7, 30 or 90.
        time_zone: The viewer's IANA zone, for day boundaries.
        state_dir: The local state folder that holds the price cache.
        now_ms: The current time; tests pin it.
        env: The environment variables; defaults to ``os.environ``.
        home: The home folder; defaults to ``Path.home()``.

    Returns:
        The window, ``buckets``, a ``sources`` entry per CLI, and the ``pricing`` status.

    Raises:
        ValueError: When ``days`` is not one of :data:`ALLOWED_DAYS`.
    """
    if days not in ALLOWED_DAYS:
        raise ValueError(f"days must be one of {ALLOWED_DAYS}")
    now = int(time.time() * 1000) if now_ms is None else now_ms
    environ = os.environ if env is None else env
    user_home = Path.home() if home is None else home
    zone = _zone(time_zone)
    if days == 1:
        window_start = now - 24 * _HOUR_MS
    else:
        first = datetime.fromtimestamp(now / 1000, zone).date() - timedelta(days=days - 1)
        window_start = int(datetime.combine(first, datetime.min.time(), UTC).timestamp() * 1000)
    since_ms = window_start - _MTIME_SLACK_MS
    with _cache_lock:
        scans = [
            _scan_opencode(environ, user_home, since_ms)
            if provider == "opencode"
            else _scan_jsonl_provider(provider, environ, user_home, since_ms)
            for provider in PROVIDERS
        ]
    table = pricing.rate_table(state_dir)
    report = aggregate(scans, table.rates, days=days, time_zone=time_zone, now_ms=now)
    report["sources"] = [
        {
            "provider": scan.provider,
            "status": "missing" if not scan.found else ("partial" if scan.malformed else "ok"),
            "scanned_files": scan.files,
            "malformed_records": scan.malformed,
        }
        for scan in scans
    ]
    report["pricing"] = {
        "status": table.status,
        "fetched_at": None if table.fetched_at_ms is None else _iso(table.fetched_at_ms),
        "known_models": len(table.rates),
    }
    return report
