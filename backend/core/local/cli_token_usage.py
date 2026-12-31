"""Read token use and cost from the local CLIs' own transcripts and databases.

Ported from T3 Code's usage readers and ``usageAggregation.ts`` (MIT License,
Copyright (c) T3 Tools Inc.). Each CLI keeps a record of every model call on
this machine. This module reads only those local files and never sends them
anywhere:

* Claude Code: ``<CLAUDE_CONFIG_DIR or ~/.claude>/projects/**/*.jsonl``.
* Codex: ``<CODEX_HOME or ~/.codex>/{sessions,archived_sessions}/**/*.jsonl``.
  Both CLIs can also compress an old transcript to ``*.jsonl.zst``.
* Pi: the Pi agent session folder (``PI_CODING_AGENT_SESSION_DIR`` and friends).
* Muse: ``<MUSE_SESSIONS_DIR or ~/.local/share/muse/sessions>/**/session.jsonl``.
* Grok Build: ``<GROK_HOME or ~/.grok>/sessions/**/updates.jsonl``.
* OpenCode: its SQLite database, opened read-only, plus legacy JSON messages.
* Antigravity: ``~/.gemini/{antigravity,antigravity-cli}/conversations/*.db``,
  opened read-only. The token counts are in an undocumented protobuf blob.

Cursor keeps its token counts on its servers, so they are not read here.

Records merge into buckets by (day or hour, provider, model). A call that
appears in more than one file counts once. Parsed files stay in memory, keyed
by size and modification time, so a page refresh rereads only changed files. A
transcript that only grew is read from where the last read stopped. The parsed
files are also saved in the local state folder, so a restart rereads only the
files that changed while the app was closed. With no saved cache yet, the first
signed-in request of a Mac app process starts :func:`warm_up_once`, which reads
the usage panel's default week in the background.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import math
import os
import pickle
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict, TypeGuard
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# dspy leaves a lazy numpy stand-in, and pyarrow fails on it unless a real numpy module loads first.
import numpy.version  # noqa: F401
import pyarrow as pa

from ..config import settings
from . import cli_settings, codex_turn_tiers
from . import cli_token_pricing as pricing
from .cli_accounts import FIRST, VENDORS, AccountError, added_folders
from .cli_accounts import accounts as cli_accounts
from .cli_accounts import folder as account_folder
from .cli_probe import cli_folder_env

logger = logging.getLogger(__name__)

PROVIDERS: tuple[str, ...] = ("claude", "codex", "antigravity", "pi", "opencode", "muse", "grok")
ALLOWED_DAYS: tuple[int, ...] = (1, 7, 30, 90)
_NO_OWN_PRICES = pricing.OwnPrices()
# A picked from/to range may span at most this many days, so one read stays bounded.
MAX_SPAN_DAYS = 366
_HOUR_MS = 3600 * 1000
# A transcript can be written to for a day or more after its first record, so
# a file older than the window start by less than this can still hold records.
_MTIME_SLACK_MS = 36 * _HOUR_MS
_FORK_COPY_MAX_GAP_MS = 1000
_GROK_TICKS_PER_DOLLAR = 10_000_000_000
_DISK_CACHE = "cli-token-usage-cache.pickle"
# A parser change makes every saved record stale, so the saved cache is keyed by this module's source.
_DISK_CACHE_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
# Each save writes every parsed record (about 100 MB for a heavy user), so saves wait until
# enough time passed or until a large read happened that a restart should not repeat.
_SAVE_EVERY_MS = 5 * 60 * 1000
_SAVE_AFTER_BYTES = 256 * 1024 * 1024
# The bytes just before the resume offset must match, so a rewritten file is read again from the start.
_TAIL_BYTES = 64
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
    # The vendor's id of the account that was signed in, when the transcript names it (Claude Code and Codex).
    owner: str = ""
    # The Codex turn whose speed the transcript does not tell. ``speed`` is then only the default.
    untold_turn: str = ""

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
class _JsonlCursor:
    """How far one JSONL transcript is parsed, so a grown file reads only its new lines."""

    identity: tuple[int, int]
    offset: int
    tail: bytes
    state: dict[str, Any]
    seen: dict[str, int]
    records: list[UsageRecord]


@dataclass
class _SourceScan:
    """What one provider's scan found."""

    provider: str
    found: bool = False
    files: int = 0
    malformed: int = 0
    records: list[UsageRecord] = field(default_factory=list)
    stamps: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)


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


def _parse_claude(entry: dict[str, Any], state: dict[str, Any]) -> list[UsageRecord]:
    """Read the usage of one Claude Code transcript line.

    Args:
        entry: The parsed line.
        state: Holds the account id that the last ``session-owner`` or ``bridge-session`` line names.

    Returns:
        The line's records, plus one per advisor iteration.
    """
    # Two line types name the signed-in account; a session can have either one.
    if entry.get("type") in ("session-owner", "bridge-session"):
        state["owner"] = _text(entry.get("accountUuid") or entry.get("ownerAccountUuid")) or state.get("owner", "")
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
    owner = state.get("owner", "")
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
            owner=owner,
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
                cache_creation_1h=_tokens(_obj(iteration.get("cache_creation")).get("ephemeral_1h_input_tokens")),
                dedupe_key=None if key is None else f"{key}:advisor:{index}",
                owner=owner,
            )
        )
    return records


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


def _is_number(value: Any) -> TypeGuard[int | float]:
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
        "owner": "",
        "model_provider": "",
        "turn_id": "",
        "saw_settings": False,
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
        attribution: What :func:`_codex_attribution` fixed when the request was read.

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
        owner=state["owner"],
        untold_turn=attribution["untold_turn"],
    )


def _codex_attribution(state: dict[str, Any], timestamp: int) -> dict[str, Any]:
    """Capture what a request bills as at the time it is read.

    Args:
        state: The scan state.
        timestamp: The request time in ms.

    Returns:
        The attribution dict.
    """
    # As in T3 Code: only OpenAI's own models have tiers, and one settings line tells the speed of all later turns.
    untold = not state["saw_settings"] and state["model_provider"] == "openai" and state["session_id"]
    return {
        "timestamp": timestamp,
        "model": state["model"],
        "speed": state["speed"],
        "untold_turn": state["turn_id"] if untold else "",
    }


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
        session = payload.get("session_id") if payload.get("id") is None else payload["id"]
        if isinstance(session, str):
            state["session_id"] = session
        state["owner"] = _text(payload.get("creator_account_id"))
        state["model_provider"] = _text(payload.get("model_provider"))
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
        # The model can carry over from an earlier turn, but a tier needs this turn's own one.
        state["turn_id"] = _text(payload.get("turn_id")) if _text(payload.get("model")) else ""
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
        thread_settings = payload.get("thread_settings")
        if isinstance(thread_settings, dict):
            state["speed"] = _codex_speed(thread_settings.get("service_tier"))
            state["saw_settings"] = True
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
    has_cumulative = info.get("total_token_usage") is not None
    # An event without counters reports no usage, so nothing was skipped.
    if info.get("last_token_usage") is None and not has_cumulative:
        return []
    last = _codex_usage(info.get("last_token_usage"))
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
    unchanged = cumulative is not None and cumulative == previous
    if cumulative is not None:
        _codex_rebase(state, cumulative, timestamp)
    # Codex repeats a snapshot on rate-limit refreshes; it still does not report the pending requests.
    if unchanged:
        state["pending"] = pending
    if last is None or (has_cumulative and cumulative is None):
        return _codex_malformed(state)
    # Zero counters report context size, not a request.
    if last["input_tokens"] + last["output_tokens"] == 0:
        state["last_signature"] = None
        return []
    if unchanged:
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
            if pending is not None:
                state["pending"] = pending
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


def _protobuf_fields(data: bytes) -> list[tuple[int, int | bytes]]:
    """Split one protobuf message into its top-level fields.

    Antigravity stores its records as protobuf with no published schema, so only
    varints and length-delimited fields are kept; fixed-width ones are skipped.

    Args:
        data: The encoded message.

    Returns:
        ``(field number, value)`` pairs: an int for a varint, bytes for a length-delimited field.

    Raises:
        ValueError: When the bytes are not a well-formed message.
    """

    def varint(at: int) -> tuple[int, int]:
        """Read one varint.

        Args:
            at: Its first byte's offset.

        Returns:
            The value and the offset after it.
        """
        value = shift = 0
        while True:
            if at >= len(data) or shift > 63:
                raise ValueError("truncated varint")
            byte = data[at]
            at += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value, at

    fields: list[tuple[int, int | bytes]] = []
    at = 0
    while at < len(data):
        key, at = varint(at)
        number, kind = key >> 3, key & 7
        if kind == 0:
            value, at = varint(at)
            fields.append((number, value))
        elif kind == 1:
            at += 8
        elif kind == 5:
            at += 4
        elif kind == 2:
            size, at = varint(at)
            if at + size > len(data):
                raise ValueError("truncated field")
            fields.append((number, data[at : at + size]))
            at += size
        else:
            raise ValueError("unsupported wire type")
    return fields


def _antigravity_model(connection: sqlite3.Connection) -> str:
    """Return the model name an Antigravity conversation last recorded.

    The tables hold no column that links a step to its ``gen_metadata`` row, and the
    blobs have no published schema. So every step of a conversation gets this one
    name. After a model switch, the earlier steps show the wrong model and price;
    their token counts stay correct.

    Args:
        connection: The open conversation database.

    Returns:
        The model name, or ``"antigravity"`` when none is recorded.
    """
    model = "antigravity"
    for (data,) in connection.execute("SELECT data FROM gen_metadata ORDER BY idx"):
        try:
            outer = dict(_protobuf_fields(data or b""))
            inner = outer.get(1)
            name = dict(_protobuf_fields(inner)).get(19) if isinstance(inner, bytes) else None
        except ValueError:
            continue
        if isinstance(name, bytes) and 0 < len(name) <= 64:
            model = name.decode("utf-8", "replace")
    return model


def _parse_antigravity_step(metadata: bytes, model: str, session: str, step: int) -> UsageRecord | None:
    """Read one Antigravity step's usage.

    A model-call step's metadata holds its start time in field 1 (seconds and
    nanoseconds) and its token counts in field 9: 2 is new input, 3 is output
    (thinking included), and 5 is input read from the cache.

    Args:
        metadata: The step's metadata blob.
        model: The conversation's last recorded model name (see ``_antigravity_model``).
        session: The conversation id.
        step: The step's index.

    Returns:
        The record, or ``None`` when the step made no model call.
    """
    outer = dict(_protobuf_fields(metadata))
    started, usage = outer.get(1), outer.get(9)
    if not isinstance(started, bytes) or not isinstance(usage, bytes):
        return None
    clock = dict(_protobuf_fields(started))
    counts = dict(_protobuf_fields(usage))
    seconds = clock.get(1)
    if not isinstance(seconds, int) or seconds <= 0:
        return None
    nanos = clock.get(2)
    record = UsageRecord(
        provider="antigravity",
        timestamp_ms=seconds * 1000 + (nanos // 1_000_000 if isinstance(nanos, int) else 0),
        model=model,
        session_id=session,
        uncached=_tokens(counts.get(2)),
        cached=_tokens(counts.get(5)),
        cache_creation=0,
        output=_tokens(counts.get(3)),
        reasoning=0,
        dedupe_key=f"antigravity:{session}:{step}",
    )
    return record if record.total > 0 else None


def _read_antigravity_db(path: Path) -> _FileScan:
    """Read the model-call steps of one Antigravity conversation database, read-only.

    Args:
        path: The database file.

    Returns:
        The parsed records; ``malformed`` counts steps that did not decode.
    """
    scan = _FileScan([])
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.1)
    except sqlite3.Error:
        return _FileScan([], 1, failed=True)
    try:
        connection.execute("PRAGMA busy_timeout = 100")
        model = _antigravity_model(connection)
        for step, metadata in connection.execute("SELECT idx, metadata FROM steps"):
            try:
                record = _parse_antigravity_step(metadata or b"", model, path.stem, int(step))
            except ValueError:
                scan.malformed += 1
                continue
            if record is not None:
                scan.records.append(record)
    except sqlite3.Error:
        scan.malformed += 1
        scan.failed = True
    finally:
        connection.close()
    return scan


# Pricing and summing the records of a transcript takes about as long as parsing this share of its bytes.
_SUM_SHARE = 0.1
# Records between two progress updates, so the count costs nothing next to the pricing.
_PROGRESS_STEP = 2000


@dataclass
class _ReadProgress:
    """How much of one :func:`read_token_usage` call is done, counted in transcript bytes."""

    started: float
    # The first pass only adds up the sizes: it walks the same files and reads none.
    planning: bool = True
    unread: int = 0
    held: int = 0
    read: int = 0
    summed: float = 0.0

    def count(self, size: int, new: int) -> None:
        """Count one file, in the plan or as read.

        Args:
            size: The size of the file.
            new: The bytes that no earlier read parsed.
        """
        if self.planning:
            self.held += size
            self.unread += new
        else:
            self.read = min(self.unread, self.read + new)

    def track(self, records: Iterable[UsageRecord], total: int, share: float) -> Iterator[UsageRecord]:
        """Pass records through and count them as summed.

        Args:
            records: The records.
            total: How many records the whole step has.
            share: The share of the summing that this step takes.

        Yields:
            The same records.
        """
        for index, record in enumerate(records, 1):
            yield record
            if index % _PROGRESS_STEP == 0:
                self.summed = min(1.0, self.summed + share * _PROGRESS_STEP / total)

    def to_dict(self) -> dict[str, int]:
        """Return the progress as the API document.

        Returns:
            ``done`` and ``total`` on one scale, and ``elapsed_ms``. ``total`` is 0 until the plan is ready.
        """
        sums = self.held * _SUM_SHARE
        return {
            "done": 0 if self.planning else int(self.read + sums * self.summed),
            "total": 0 if self.planning else int(self.unread + sums),
            "elapsed_ms": int((time.monotonic() - self.started) * 1000),
        }


# The reads that a page watches, by the id that the page gave them.
_watched: dict[str, _ReadProgress] = {}
# The watched read that holds ``_cache_lock``.
_reading: _ReadProgress | None = None
_cache_lock = threading.Lock()
# Entries are never changed in place after they are stored, so a saver may pickle a shallow copy.
_file_cache: dict[str, tuple[tuple[Any, ...], _FileScan, _JsonlCursor | None]] = {}
_disk_loaded_from: str | None = None
_disk_dirty_bytes = 0
_disk_saved_at_ms = 0
_saver: threading.Thread | None = None
_warm_lock = threading.Lock()
_warm_started = False
# Summing a 90-day window reprices every record, which takes seconds; a period switch with no file change reuses it.
_REPORTS_KEPT = 16
_report_cache: dict[tuple[Any, ...], dict[str, Any]] = {}


def _cached_scan(path: Path, stamp: tuple[Any, ...], size: int, read: Callable[[], _FileScan]) -> _FileScan:
    """Return a file's parsed records, reparsing only when its stamp changed.

    Args:
        path: The file.
        stamp: Its size and modification time (and anything else that changes the result).
        size: Its size, for the progress of a watched read.
        read: Parses the file.

    Returns:
        The scan.
    """
    global _disk_dirty_bytes
    key = str(path)
    held = _file_cache.get(key)
    current = held is not None and held[0] == stamp
    if _reading is not None and _reading.planning:
        _reading.count(size, 0 if current else size)
        return _FileScan([])
    if held is not None and current:
        return held[1]
    scan = read()
    if _reading is not None:
        _reading.count(size, size)
    # A permission change or a released lock leaves the stamp as it was, so a failed read is tried again.
    if not scan.failed:
        _file_cache[key] = (stamp, scan, None)
        # A whole-file parse counts as one byte, not its size, so only the save timer (not the
        # byte threshold) writes it to disk.
        _disk_dirty_bytes += 1
    return scan


def _stamped_size(stamps: Iterable[tuple[int, int] | None]) -> int:
    """Add up the size of a database and its log.

    Args:
        stamps: The ``(size, modification time)`` of each file, or ``None`` for a missing one.

    Returns:
        The bytes.
    """
    return sum(stamp[0] for stamp in stamps if stamp)


def reset_cache() -> None:
    """Forget every parsed file, the saved cache's load and save marks, and the warm-up mark."""
    global _disk_loaded_from, _disk_dirty_bytes, _disk_saved_at_ms, _warm_started
    with _cache_lock:
        _file_cache.clear()
        _report_cache.clear()
        _disk_loaded_from = None
        _disk_dirty_bytes = 0
        _disk_saved_at_ms = 0
    with _warm_lock:
        _warm_started = False


def _load_disk_cache(path: Path) -> None:
    """Add the parsed files saved by an earlier run to the memory cache.

    The file lives in the user's own local state folder, which only the app
    writes, so unpickling it trusts no one the code does not already trust.

    Args:
        path: The saved cache file.
    """
    try:
        with path.open("rb") as handle:
            if handle.readline() != _cache_header():
                return
            files = pickle.load(handle)
    # A missing or cut file only costs one full read.
    except Exception:
        return
    if isinstance(files, dict):
        for key, entry in files.items():
            _file_cache.setdefault(key, entry)


def _cache_header() -> bytes:
    """Return the first line of a saved cache, so a version check never unpickles a large file.

    Returns:
        The header line.
    """
    return f"skynet-cli-token-usage {_DISK_CACHE_VERSION}\n".encode()


def _disk_cache_valid(path: Path) -> bool:
    """Tell whether a saved cache of this code version exists.

    Args:
        path: The cache file.

    Returns:
        ``True`` when the file starts with this version's header.
    """
    try:
        with path.open("rb") as handle:
            return handle.readline() == _cache_header()
    except OSError:
        return False


def _save_disk_cache(path: Path, files: dict[str, tuple[tuple[Any, ...], _FileScan, _JsonlCursor | None]]) -> None:
    """Write the parsed files to the local state folder, replacing the old copy whole.

    Args:
        path: The cache file.
        files: A snapshot of the memory cache.
    """
    if not path.parent.is_dir():
        return
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(_cache_header())
            pickle.dump(files, handle, protocol=pickle.HIGHEST_PROTOCOL)
        temporary.replace(path)
    except OSError:
        logger.info("Could not save the CLI token usage cache")


def _parse_lines(
    lines: Iterable[bytes],
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
    state: dict[str, Any],
) -> list[UsageRecord]:
    """Parse the usage lines among some JSONL lines.

    A byte marker check skips most lines before JSON parsing. Line content is
    never logged.

    Args:
        lines: The raw lines.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.
        state: The provider's per-file state; parsing updates it.

    Returns:
        The records.
    """
    records: list[UsageRecord] = []
    for line in lines:
        if not any(marker in line for marker in markers):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            records.extend(parse(entry, state))
    return records


def _read_compressed(
    path: Path,
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
    state: dict[str, Any],
    keyed: bool,
) -> _FileScan:
    """Parse one Zstandard compressed transcript whole.

    Args:
        path: The transcript.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.
        state: The provider's initial per-file state; parsing updates it.
        keyed: Whether to give each record a cross-file dedupe key (Codex).

    Returns:
        The scan; a damaged archive has no records and counts as one malformed record.
    """
    try:
        with path.open("rb") as raw, pa.input_stream(raw, compression="zstd") as stream:
            records = _parse_lines(io.BufferedReader(stream), markers, parse, state)
    except OSError as error:
        # Only the system sets ``errno``. A codec error, such as for a zero-filled file, stays until the file
        # changes, so it is kept and not read again on each refresh.
        return _FileScan([], 1, failed=error.errno is not None)
    return _FileScan(_codex_cross_file_keys(records, {}) if keyed else records, int(state.get("malformed", 0)))


def _read_jsonl(
    path: Path,
    stat: os.stat_result,
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
    fresh: Callable[[], dict[str, Any]],
    keyed: bool,
    cursor: _JsonlCursor | None,
) -> tuple[_FileScan, _JsonlCursor | None]:
    """Parse one JSONL transcript, from the cursor when the file only grew.

    Only whole lines move the cursor. An unfinished last line still counts, but
    it is read again once the CLI ends it.

    Args:
        path: The transcript.
        stat: Its stat from the folder walk.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.
        fresh: Returns the provider's initial per-file state.
        keyed: Whether to give each record a cross-file dedupe key (Codex).
        cursor: Where the last read stopped, or ``None``.

    Returns:
        The scan, and the new cursor (``None`` after a read error).
    """
    identity = (stat.st_dev, stat.st_ino)
    try:
        with path.open("rb") as handle:
            if cursor is not None and cursor.identity == identity and stat.st_size >= cursor.offset:
                handle.seek(cursor.offset - len(cursor.tail))
                if handle.read(len(cursor.tail)) != cursor.tail:
                    cursor = None
            else:
                cursor = None
            if cursor is None:
                cursor = _JsonlCursor(identity, 0, b"", fresh(), {}, [])
            state = copy.deepcopy(cursor.state)
            seen = dict(cursor.seen)
            offset = cursor.offset
            handle.seek(offset)
            whole: list[bytes] = []
            unfinished: list[bytes] = []
            for line in handle:
                if line.endswith(b"\n"):
                    whole.append(line)
                    offset += len(line)
                else:
                    unfinished.append(line)
                # Parse in slices, so a large file never sits in memory whole.
                if len(whole) >= 1000:
                    cursor = _advance(cursor, whole, markers, parse, state, seen, keyed, offset)
                    whole = []
            cursor = _advance(cursor, whole, markers, parse, state, seen, keyed, offset)
            handle.seek(offset - min(offset, _TAIL_BYTES))
            cursor = replace(cursor, tail=handle.read(min(offset, _TAIL_BYTES)))
    except OSError:
        return _FileScan([], 1, failed=True), None
    records = cursor.records
    malformed_state = cursor.state
    if unfinished:
        malformed_state = copy.deepcopy(cursor.state)
        extra = _parse_lines(unfinished, markers, parse, malformed_state)
        records = records + (_codex_cross_file_keys(extra, dict(cursor.seen)) if keyed else extra)
    return _FileScan(records, int(malformed_state.get("malformed", 0))), cursor


def _advance(
    cursor: _JsonlCursor,
    lines: list[bytes],
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
    state: dict[str, Any],
    seen: dict[str, int],
    keyed: bool,
    offset: int,
) -> _JsonlCursor:
    """Parse whole lines and return a new cursor after them.

    Args:
        cursor: The cursor before these lines; it is left unchanged.
        lines: Whole lines that follow the cursor.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.
        state: The working per-file state; parsing updates it.
        seen: The working Codex dedupe key counts; keying updates it.
        keyed: Whether to give each record a cross-file dedupe key.
        offset: The byte offset after ``lines``.

    Returns:
        The new cursor, with copies of ``state`` and ``seen``.
    """
    added = _parse_lines(lines, markers, parse, state)
    if keyed:
        added = _codex_cross_file_keys(added, seen)
    return replace(
        cursor,
        offset=offset,
        state=copy.deepcopy(state),
        seen=dict(seen),
        records=cursor.records + added if added else cursor.records,
    )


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


def _xdg_data(env: Mapping[str, str], home: Path) -> Path:
    """Return the folder that holds each program's data.

    Args:
        env: The environment variables.
        home: The user's home folder.

    Returns:
        The folder. A relative ``XDG_DATA_HOME`` does not count.
    """
    xdg = env.get("XDG_DATA_HOME", "")
    return Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "share"


def _transcript_roots(provider: str, env: Mapping[str, str], home: Path) -> list[Path]:
    """Return the folders that hold a provider's transcripts.

    Args:
        provider: A JSONL provider id, or ``opencode``.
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
        if env.get("MUSE_SESSIONS_DIR"):
            return [_expand(env["MUSE_SESSIONS_DIR"], home)]
        return [_xdg_data(env, home) / "muse" / "sessions"]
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
    if provider == "opencode":
        return _opencode_roots(env, home)
    return []


# The CLIs that can have several accounts, by the name of their transcripts here.
_ACCOUNT_PROVIDERS = {"claude": "claude-code", "codex": "codex-cli", "pi": "pi", "opencode": "opencode"}
# The CLIs whose saved variables can move their transcripts, with the provider id of their settings.
_SETTINGS_IDS = {"pi": "pi", "opencode": "opencode", "muse": "muse", "grok": "acp:cursor"}

_JSONL_FORMATS: dict[str, tuple[Callable[[str], bool], tuple[bytes, ...], Callable[..., list[UsageRecord]]]] = {
    "claude": (
        lambda name: name.endswith((".jsonl", ".jsonl.zst")),
        (b'"usage"', b'"session-owner"', b'"ownerAccountUuid"'),
        _parse_claude,
    ),
    "codex": (
        lambda name: name.endswith((".jsonl", ".jsonl.zst")),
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


def _codex_cross_file_keys(records: list[UsageRecord], seen: dict[str, int]) -> list[UsageRecord]:
    """Key unkeyed Codex records so a rollout that moved folders counts once.

    Args:
        records: One file's records, in file order.
        seen: The file's key counts so far; keying updates it.

    Returns:
        The records, each with a dedupe key.
    """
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


def _jsonl_scan(
    provider: str,
    path: Path,
    stat: os.stat_result,
    markers: tuple[bytes, ...],
    parse: Callable[[dict[str, Any], dict[str, Any]], list[UsageRecord]],
) -> _FileScan:
    """Return a transcript's records from the cache, reading only what changed.

    Args:
        provider: The provider id.
        path: The transcript.
        stat: Its stat from the folder walk.
        markers: A line must hold one of these to be parsed.
        parse: The provider's line parser.

    Returns:
        The scan.
    """
    global _disk_dirty_bytes
    key = str(path)
    stamp = (stat.st_size, stat.st_mtime_ns)
    held = _file_cache.get(key)
    current = held is not None and held[0] == stamp
    # A transcript that only grew is read from where the last read stopped.
    unread = 0 if current else max(1, stat.st_size - (held[0][0] if held else 0))
    if _reading is not None and _reading.planning:
        _reading.count(stat.st_size, unread)
        return _FileScan([])
    if held is not None and current:
        return held[1]
    codex = provider == "codex"
    fresh = _codex_initial_state if codex else dict
    if path.suffix == ".zst":
        scan, cursor = _read_compressed(path, markers, parse, fresh(), codex), None
    else:
        scan, cursor = _read_jsonl(path, stat, markers, parse, fresh, codex, held[2] if held else None)
    if _reading is not None:
        _reading.count(stat.st_size, unread)
    if scan.failed:
        return scan
    _file_cache[key] = (stamp, scan, cursor)
    _disk_dirty_bytes += unread
    return scan


def _account_roots(provider: str, env: Mapping[str, str], home: Path, account: str | None) -> list[Path]:
    """Return the transcript folders of every account of a CLI, or of one account.

    Args:
        provider: The provider id.
        env: The environment variables.
        home: The user's home folder.
        account: The account id, or ``None`` for every account.

    Returns:
        The folders. An added account that is gone has none.
    """
    roots = _transcript_roots(provider, env, home) if account in (None, FIRST) else []
    provider_id = _ACCOUNT_PROVIDERS.get(provider, "")
    if account is None:
        added = added_folders(provider_id)
    elif account == FIRST:
        added = []
    else:
        try:
            added = [account_folder(provider_id, account)]
        except AccountError:
            added = []
    # The user's ``PI_CODING_AGENT_SESSION_DIR`` holds the sessions of every Pi account. The first account's
    # roots have that folder already, and an added account's own folder can still hold older sessions.
    for path in added:
        roots += _transcript_roots(provider, {VENDORS[provider_id].folder_variable: str(path)}, home)
    return roots


def _claude_owner(config: Path) -> str:
    """Read which account a Claude Code config file is signed in to.

    Args:
        config: The ``.claude.json``.

    Returns:
        Claude's id of the account, or an empty string.
    """
    try:
        return _text(_obj(_obj(json.loads(config.read_text("utf-8"))).get("oauthAccount")).get("accountUuid"))
    except (OSError, ValueError):
        return ""


def _scan_claude_account(env: Mapping[str, str], home: Path, since_ms: int, account: str) -> _SourceScan:
    """Scan the Claude Code use of one account, in whichever folder it happened.

    A person signs one folder in to several accounts over time, so the folder does not tell whose use it
    holds. The owner line of the transcript does. Subagent transcripts have none and take the owner
    of their session. Use with no known owner counts for the account of its folder.

    Args:
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest file modification time to read.
        account: The account id.

    Returns:
        The account's scan.
    """
    own = env.get("CLAUDE_CONFIG_DIR")
    try:
        listed = [row.id for row in cli_accounts("claude-code")]
    except AccountError:
        # The first account still counts.
        logger.warning("CLI accounts could not be read for the usage panel")
        listed = [FIRST]
    signed_in = {}
    for listed_id in listed:
        if listed_id == FIRST:
            signed_in[FIRST] = _claude_owner((_expand(own, home) if own else home) / ".claude.json")
            continue
        try:
            signed_in[listed_id] = _claude_owner(account_folder("claude-code", listed_id) / ".claude.json")
        except AccountError:
            # A folder that is gone holds no use, and the other accounts still count.
            logger.warning("The folder of a CLI account could not be read for the usage panel")
    return _scan_owned("claude", env, home, since_ms, account, signed_in)


def _scan_listed_account(provider: str, env: Mapping[str, str], home: Path, since_ms: int, account: str) -> _SourceScan:
    """Scan the use of one Codex, Pi or OpenCode account.

    A Codex session names the account that started it. Codex tells Skynet the id of an account when the app
    checks its sign-in, and Skynet saves it with the account. Pi and OpenCode files name no account, so the
    folder decides, and a call that several folders hold counts for the first of their accounts in the list.

    Args:
        provider: The provider id.
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest file modification time to read.
        account: The account id.

    Returns:
        The account's scan.
    """
    try:
        signed_in = {row.id: row.vendor_id for row in cli_accounts(_ACCOUNT_PROVIDERS[provider])}
    except AccountError:
        # The first account still counts.
        logger.warning("CLI accounts could not be read for the usage panel")
        signed_in = {FIRST: ""}
    return _scan_owned(provider, env, home, since_ms, account, signed_in)


def _opencode_call(record: UsageRecord) -> tuple[Any, ...]:
    """Name an OpenCode call by its content.

    A fork copies the earlier messages with new ids but the same time, tokens and cost, and the user paid once.

    Args:
        record: The record.

    Returns:
        The key that all copies of the call share.
    """
    tokens = (record.uncached, record.cached, record.cache_creation, record.output)
    return (record.timestamp_ms, record.model, *tokens, record.reported_cost_usd)


def _opencode_calls(records: list[UsageRecord]) -> list[UsageRecord]:
    """Keep the first copy of each OpenCode call.

    Args:
        records: The records.

    Returns:
        One record for each call.
    """
    calls: dict[tuple[Any, ...], UsageRecord] = {}
    for record in records:
        calls.setdefault(_opencode_call(record), record)
    return list(calls.values())


def _scan_owned(
    provider: str, env: Mapping[str, str], home: Path, since_ms: int, account: str, signed_in: Mapping[str, str]
) -> _SourceScan:
    """Share the use of a CLI among its accounts, by the account that each transcript names.

    The rule for use with no known account, for every CLI: use that names no account counts for the account
    of its folder. So does use of an account that is not in the list, while the folder's present account is not
    known. When the folder's present account is known and is another one, the use counts for no account. It is
    in the total of the CLI only, so the accounts plus this rest always add up to the total.

    Args:
        provider: The provider id.
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest file modification time to read.
        account: The account id.
        signed_in: The vendor's id of the account that each account's folder is signed in to, or an empty string.

    Returns:
        The account's scan.
    """
    by_owner: dict[str, str] = {}
    for account_id, owner in signed_in.items():
        if owner:
            by_owner.setdefault(owner, account_id)
    is_opencode = provider == "opencode"
    scans = {
        account_id: _scan_opencode(env, home, since_ms, account_id)
        if is_opencode
        else _scan_jsonl_provider(provider, env, home, since_ms, account_id)
        for account_id in signed_in
    }
    sessions = {
        record.session_id: record.owner
        for scan in scans.values()
        for record in scan.records
        if record.owner and record.session_id
    }
    result = _SourceScan(provider)
    placed: list[tuple[str, Any, UsageRecord]] = []
    # A copied transcript can be in two folders, and the total counts each call once: one account gets
    # every copy of a call, and a copy with an owner line decides before a copy without one.
    named: dict[Any, str] = {}
    unnamed: dict[Any, str] = {}
    for account_id, scan in scans.items():
        result.found = result.found or scan.found
        result.files += scan.files
        result.malformed += scan.malformed
        result.stamps += scan.stamps
        for record in scan.records:
            owner = record.owner or sessions.get(record.session_id, "")
            if not owner or owner == signed_in[account_id]:
                used_by = account_id
            else:
                # An unlisted owner counts for its folder only while that folder's own account is unknown.
                used_by = by_owner.get(owner) or ("" if signed_in[account_id] else account_id)
            key = _opencode_call(record) if is_opencode else record.dedupe_key
            placed.append((used_by, key, record))
            if key is not None:
                (named if owner else unnamed).setdefault(key, used_by)
    claims = {**unnamed, **named}
    result.records = [record for used_by, key, record in placed if claims.get(key, used_by) == account]
    if is_opencode:
        # The report merges copies by their id only, and a fork in another folder has another id.
        result.records = _opencode_calls(result.records)
    # The same files give each account another report, so the report key must name the account.
    # It keeps the order of the accounts: the first one gets a call that more than one account has.
    result.stamps.append((f"account:{account}", tuple(signed_in.items())))
    return result


def _scan_jsonl_provider(
    provider: str, env: Mapping[str, str], home: Path, since_ms: int, account: str | None = None
) -> _SourceScan:
    """Scan one JSONL provider's transcripts.

    Args:
        provider: The provider id.
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest file modification time to read.
        account: The one account to read, or ``None`` for every account of the CLI on this Mac.

    Returns:
        The provider's scan.
    """
    accept, markers, parse = _JSONL_FORMATS[provider]
    source = _SourceScan(provider)
    for root in _account_roots(provider, env, home, account):
        if not _is_dir(root):
            continue
        source.found = True
        for path, stat in _walk(root, accept, since_ms):
            scan = _jsonl_scan(provider, path, stat, markers, parse)
            # A failed read is not cached, so its file stays out of the report key and the next read sums again.
            if not scan.failed:
                source.stamps.append((str(path), (stat.st_size, stat.st_mtime_ns)))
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
    return [_xdg_data(env, home) / "opencode"]


def _opencode_moved_db(env: Mapping[str, str], home: Path) -> Path | None:
    """Return the database that ``OPENCODE_DB`` names.

    Args:
        env: The environment variables.
        home: The user's home folder.

    Returns:
        The file, or ``None`` when the variable names no file. OpenCode reads a relative path from its data folder.
    """
    value = env.get("OPENCODE_DB")
    path = _xdg_data(env, home) / "opencode" / value if value else None
    return path if path is not None and path.is_file() else None


def _scan_opencode(env: Mapping[str, str], home: Path, since_ms: int, account: str | None = None) -> _SourceScan:
    """Scan OpenCode's databases and legacy JSON messages.

    Args:
        env: The environment variables.
        home: The user's home folder.
        since_ms: The earliest message time to read.
        account: The one account to read, or ``None`` for every account of the CLI on this Mac.

    Returns:
        The provider's scan.
    """
    source = _SourceScan("opencode")
    # The 1-day window moves every request. An hour-aligned query start keeps the database scan
    # cached; aggregation drops the extra rows outside the window.
    db_since = since_ms - since_ms % _HOUR_MS
    moved = _opencode_moved_db(env, home) if account in (None, FIRST) else None
    for index, root in enumerate(_account_roots("opencode", env, home, account)):
        # The first root is the first account's, the only one that follows the user's ``OPENCODE_DB``.
        databases = [moved] if moved and index == 0 else []
        is_dir = _is_dir(root)
        if not is_dir and not databases:
            continue
        source.found = True
        seen: set[str] = set()
        try:
            children = [child.name for child in root.iterdir()] if is_dir else []
        except OSError:
            source.malformed += 1
            children = []
        names = sorted(filter(_OPENCODE_DB.match, children), key=lambda name: name != "opencode.db")
        databases += [root / name for name in names if root / name != moved]
        for path in databases:
            stamps = []
            for suffix in ("", "-wal"):
                try:
                    stat = Path(f"{path}{suffix}").stat()
                    stamps.append((stat.st_size, stat.st_mtime_ns))
                except OSError:
                    stamps.append(None)
            scan = _cached_scan(
                path, (*stamps, db_since), _stamped_size(stamps), lambda path=path: _read_opencode_db(path, db_since)
            )
            if not scan.failed:
                source.stamps.append((str(path), (*stamps, db_since)))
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

            scan = _cached_scan(path, (stat.st_size, stat.st_mtime_ns), stat.st_size, read)
            if not scan.failed:
                source.stamps.append((str(path), (stat.st_size, stat.st_mtime_ns)))
            source.files += 1
            source.malformed += scan.malformed
            source.records.extend(scan.records)
    source.records = _opencode_calls(source.records)
    return source


def _scan_antigravity(home: Path, since_ms: int) -> _SourceScan:
    """Scan the Antigravity app's and CLI's conversation databases.

    Args:
        home: The user's home folder.
        since_ms: Skip databases not written since this time.

    Returns:
        The provider's scan.
    """
    source = _SourceScan("antigravity")
    for root in (
        home / ".gemini" / "antigravity" / "conversations",
        home / ".gemini" / "antigravity-cli" / "conversations",
    ):
        if not _is_dir(root):
            continue
        source.found = True
        try:
            names = sorted(child.name for child in root.iterdir() if child.name.endswith(".db"))
        except OSError:
            source.malformed += 1
            continue
        for name in names:
            path = root / name
            stamps: list[tuple[int, int] | None] = []
            for suffix in ("", "-wal"):
                try:
                    stat = Path(f"{path}{suffix}").stat()
                    stamps.append((stat.st_size, stat.st_mtime_ns))
                except OSError:
                    stamps.append(None)
            newest = max((stamp[1] for stamp in stamps if stamp), default=0) // 1_000_000
            if not stamps[0] or newest < since_ms:
                continue
            scan = _cached_scan(
                path, tuple(stamps), _stamped_size(stamps), lambda path=path: _read_antigravity_db(path)
            )
            if not scan.failed:
                source.stamps.append((str(path), tuple(stamps)))
            source.files += 1
            source.malformed += scan.malformed
            source.records.extend(scan.records)
    return source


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

    # A direct call, not dataclasses.replace: a long period merges hundreds of thousands of copies.
    return UsageRecord(
        first.provider,
        first.timestamp_ms,
        first.model,
        first.session_id,
        pick(first.uncached, other.uncached),
        pick(first.cached, other.cached),
        pick(first.cache_creation, other.cache_creation),
        pick(first.output, other.output),
        pick(first.reasoning, other.reasoning),
        optional(first.reported_cost_usd, other.reported_cost_usd),
        first.speed,
        first.rate_model,
        pick(first.cache_creation_1h, other.cache_creation_1h),
        optional(first.model_calls, other.model_calls),
        first.dedupe_key,
        first.owner,
        first.untold_turn,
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
    span: tuple[date, date] | None = None,
    progress: _ReadProgress | None = None,
    own: pricing.OwnPrices = _NO_OWN_PRICES,
) -> dict[str, Any]:
    """Price records and sum them into buckets.

    One day gives 24 hourly buckets that end now. Longer periods give calendar
    days in ``time_zone`` that end today; a ``span`` gives its own days. Keyed copies merge after the scan;
    the first copy picks the bucket, and a copy outside the window still claims
    its key so a later copy inside it is not counted.

    Args:
        sources: The provider scans.
        table: The price table.
        days: 1, 7, 30 or 90, or the day count of ``span``.
        time_zone: An IANA zone name.
        now_ms: The current time.
        span: The first and last day of a picked range, or ``None`` for a period.
        progress: The progress of a watched read.
        own: The user's own prices and model names.

    Returns:
        The window fields, the sorted ``buckets`` list, and the distinct
        ``sessions`` count of each provider.
    """
    zone = _zone(time_zone)
    hourly = days == 1 and span is None
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    since_ms = now_ms - 24 * _HOUR_MS
    since_day = datetime.fromtimestamp(since_ms / 1000, zone).date() if hourly else today - timedelta(days=days - 1)
    if span is not None:
        since_day, today = span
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
        set_by_user = own.rates_of(record.model)
        rates = (
            set_by_user or pricing.lookup_rates(table, record.rate_model) or pricing.lookup_rates(table, record.model)
        )
        priced = pricing.price_record(
            rates,
            {
                "uncached": record.uncached,
                "cached": record.cached,
                "cache_creation": record.cache_creation,
                "output": record.output,
            },
            # As in T3 Code: the user's price is the full price, so it also wins over the cost that the CLI reports.
            speed="standard" if set_by_user else record.speed,
            reported_cost_usd=None if set_by_user else record.reported_cost_usd,
            cache_creation_1h=record.cache_creation_1h,
            model_calls=record.model_calls,
        )
        bucket = buckets.get(key)
        if bucket is None:
            bucket = buckets[key] = _Bucket(*key)
        bucket.add(record, priced)

    sources = list(sources)
    total = sum(len(source.records) for source in sources)
    for source in sources:
        for record in source.records if progress is None else progress.track(source.records, total, 0.5):
            if own.names and (name := own.counted_as(record.model)) != record.model:
                record = replace(record, model=name, rate_model=name)
            if record.dedupe_key is None:
                key = bucket_of(record)
                if key is not None:
                    add(key, record)
                continue
            claim = (record.provider, record.dedupe_key)
            held = keyed.get(claim)
            if held is None:
                keyed[claim] = [bucket_of(record), record]
            elif held[0] is not None:
                # A first copy outside the window only claims its key, so its merged counts are never used.
                held[1] = _merge(record.provider, held[1], record)
    for index, (key, record) in enumerate(keyed.values(), 1):
        if key is not None:
            add(key, record)
        if progress is not None and index % _PROGRESS_STEP == 0:
            progress.summed = 0.5 + 0.5 * index / len(keyed)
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


def _use_disk_cache(disk: Path | None, now_ms: int) -> None:
    """Load the saved cache once per state folder. The caller holds ``_cache_lock``.

    Args:
        disk: The saved cache file, or ``None`` with no state folder.
        now_ms: The current time; a fresh load counts as a save at this time.
    """
    global _disk_loaded_from, _disk_saved_at_ms
    if disk is None or _disk_loaded_from == str(disk):
        return
    _disk_loaded_from = str(disk)
    _load_disk_cache(disk)
    _disk_saved_at_ms = now_ms if _disk_cache_valid(disk) else 0


def _schedule_save(disk: Path | None, now_ms: int) -> None:
    """Save changed parsed files in the background once enough time passed or enough was read.

    The caller holds ``_cache_lock``. The save runs on its own thread, so the
    report never waits for the write.

    Args:
        disk: The cache file, or ``None`` with no state folder.
        now_ms: The current time.
    """
    global _disk_dirty_bytes, _disk_saved_at_ms, _saver
    if disk is None or not _disk_dirty_bytes:
        return
    if now_ms - _disk_saved_at_ms < _SAVE_EVERY_MS and _disk_dirty_bytes < _SAVE_AFTER_BYTES:
        return
    if _saver is not None and _saver.is_alive():
        return
    _disk_dirty_bytes = 0
    _disk_saved_at_ms = now_ms
    _saver = threading.Thread(
        target=_save_disk_cache, args=(disk, dict(_file_cache)), name="cli-token-usage-save", daemon=True
    )
    _saver.start()


def warm_up_once(*, local_mode: bool, state_dir: str) -> threading.Thread | None:
    """Read the default week once in the background when the Mac app has no saved cache yet.

    The first read of a heavy user's transcripts takes tens of seconds, so it
    runs right after sign-in instead of when the user opens the usage panel. A
    panel request during the warm-up waits on ``_cache_lock`` and then reuses
    the parsed files, so no file is parsed twice. Only the first call of a
    process can start it.

    Args:
        local_mode: Whether this backend serves the Mac app; hosted backends never warm up.
        state_dir: The local state folder that holds the saved cache.

    Returns:
        The started thread, or ``None`` when nothing started.
    """
    global _warm_started
    if not local_mode or not state_dir:
        return None
    with _warm_lock:
        if _warm_started:
            return None
        _warm_started = True
    if _disk_cache_valid(Path(state_dir) / _DISK_CACHE):
        return None
    thread = threading.Thread(target=_warm_up, args=(state_dir,), name="cli-token-usage-warm-up", daemon=True)
    thread.start()
    return thread


def _warm_up(state_dir: str) -> None:
    """Read the usage panel's default 7-day period, so the cache fills and is saved.

    Args:
        state_dir: The local state folder.
    """
    try:
        # Any zone works: the walk keeps files changed since the window start minus 36 hours.
        read_token_usage(7, "UTC", state_dir=state_dir)
    # A failed warm-up only leaves the first panel read slow, so it must never reach the app.
    except Exception:
        logger.warning("CLI token usage warm-up failed", exc_info=True)


def _aggregate_once(
    scans: list[_SourceScan],
    table: pricing.RateTable,
    *,
    days: int,
    time_zone: str,
    now_ms: int,
    span: tuple[date, date] | None,
    progress: _ReadProgress | None,
    own: pricing.OwnPrices,
) -> dict[str, Any]:
    """Return :func:`aggregate`'s report, reusing it while its inputs are the same.

    The key holds every read file with its stamp, the price table, and the
    window: the day for daily buckets, or the minute for hourly ones. Any file
    change, new price table or new day or minute misses, so a reused report
    is the one a fresh sum would give.

    Args:
        scans: The provider scans.
        table: The price table.
        days: The day count of the window.
        time_zone: An IANA zone name.
        now_ms: The current time.
        span: The first and last day of a picked range, or ``None`` for a period.
        progress: The progress of a watched read.
        own: The user's own prices and model names.

    Returns:
        A new report dict. A reused hourly report keeps its first ``since`` and ``until``.
    """
    zone = _zone(time_zone)
    hourly = days == 1 and span is None
    moment = now_ms // 60_000 if hourly else datetime.fromtimestamp(now_ms / 1000, zone).date()
    files = tuple((scan.provider, tuple(scan.stamps)) for scan in scans)
    # A table is replaced only with a new fetch time, so its id names its prices; every empty table prices alike.
    prices = (table.status, table.fetched_at_ms, id(table.rates) if table.rates else None)
    key = (days, span, getattr(zone, "key", "UTC"), moment, prices, own, files)
    with _cache_lock:
        held = _report_cache.get(key)
    if held is None:
        held = aggregate(
            scans, table.rates, days=days, time_zone=time_zone, now_ms=now_ms, span=span, progress=progress, own=own
        )
        with _cache_lock:
            while len(_report_cache) >= _REPORTS_KEPT:
                del _report_cache[next(iter(_report_cache))]
            _report_cache[key] = held
    # A reused hourly report keeps its own ``until``: a later one with the old ``since`` spans over 24 hours.
    return dict(held)


def _stamp_tiers(scan: _SourceScan, path: Path) -> bool:
    """Add the state of a file with speed tiers to a scan.

    Args:
        scan: The Codex scan.
        path: The file.

    Returns:
        Whether the file is there.
    """
    try:
        stat = path.stat()
    except OSError:
        return False
    scan.stamps.append((path.name, (stat.st_size, stat.st_mtime_ns)))
    return True


def _tell_codex_speeds(scan: _SourceScan, state_dir: str) -> None:
    """Give the Codex turns with no speed in their transcript the speed that Skynet or its chat engine asked for.

    The scanned files keep their records as they are in the caches, so a tier that is saved later still counts.

    Args:
        scan: The Codex scan. Its list gets new records, and its stamps the one of the tiers.
        state_dir: The local state folder that holds the tiers.
    """
    untold = {record.untold_turn for record in scan.records if record.untold_turn}
    if not untold:
        return
    engine_dir = settings.engine_data_dir
    database = codex_turn_tiers.engine_database(engine_dir) if engine_dir else None
    # Before the read: a turn saved between the two makes the next report miss, not this one stale.
    noted = bool(state_dir) and _stamp_tiers(scan, codex_turn_tiers.tiers_file(state_dir))
    saved = database is not None and _stamp_tiers(scan, database)
    if database is not None:
        _stamp_tiers(scan, database.with_name(f"{database.name}-wal"))
    if not noted and not saved:
        return
    tiers = codex_turn_tiers.read_tiers(state_dir) if noted else {}
    if engine_dir and saved:
        tiers |= codex_turn_tiers.read_engine_tiers(engine_dir, untold)
    for index, record in enumerate(scan.records):
        if not record.untold_turn:
            continue
        speed = _codex_speed(tiers.get((record.session_id, record.untold_turn, record.model)))
        if speed != record.speed:
            scan.records[index] = replace(record, speed=speed)


def read_token_usage(
    days: int,
    time_zone: str,
    *,
    state_dir: str,
    span: tuple[date, date] | None = None,
    account: tuple[str, str] | None = None,
    now_ms: int | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    read_id: str | None = None,
    own: pricing.OwnPrices = _NO_OWN_PRICES,
) -> dict[str, Any]:
    """Read, price and sum the local CLIs' token use for a period or a picked range.

    Args:
        days: 1 (hourly, the past 24 hours), 7, 30 or 90. A ``span`` overrides it.
        time_zone: The viewer's IANA zone, for day boundaries.
        state_dir: The local state folder that holds the price cache.
        span: The first and last day of a picked range, in daily buckets.
        account: One provider and its account id, to report only that account.
        now_ms: The current time; tests pin it.
        env: The environment variables; defaults to ``os.environ``.
        home: The home folder; defaults to ``Path.home()``.
        read_id: The caller's id for this read, to follow it with :func:`read_progress`.
        own: The user's own prices and model names.

    Returns:
        The window, ``buckets``, a ``sources`` entry per CLI, and the ``pricing`` status.

    Raises:
        ValueError: When ``days`` is not one of :data:`ALLOWED_DAYS`, or ``span``
            is reversed or longer than :data:`MAX_SPAN_DAYS`.
    """
    global _reading
    if span is not None:
        days = (span[1] - span[0]).days + 1
        if not 1 <= days <= MAX_SPAN_DAYS:
            raise ValueError(f"span must be 1 to {MAX_SPAN_DAYS} days, first day first")
    elif days not in ALLOWED_DAYS:
        raise ValueError(f"days must be one of {ALLOWED_DAYS}")
    now = int(time.time() * 1000) if now_ms is None else now_ms
    environ = {**os.environ, **cli_folder_env("CLAUDE_CONFIG_DIR", "CODEX_HOME")} if env is None else env
    # Skynet starts each of these CLIs with the variables that the user saved for it, and only for it.
    own_env = {
        provider: {**environ, **cli_settings.user_env(settings_id)} if env is None else environ
        for provider, settings_id in _SETTINGS_IDS.items()
    }
    user_home = Path.home() if home is None else home
    zone = _zone(time_zone)
    if span is None and days == 1:
        window_start = now - 24 * _HOUR_MS
    else:
        first = (
            span[0] if span is not None else datetime.fromtimestamp(now / 1000, zone).date() - timedelta(days=days - 1)
        )
        window_start = int(datetime.combine(first, datetime.min.time(), UTC).timestamp() * 1000)
    since_ms = window_start - _MTIME_SLACK_MS
    disk = Path(state_dir) / _DISK_CACHE if state_dir else None

    def scan_all() -> list[_SourceScan]:
        """Scan every provider of the report.

        Returns:
            The provider scans.
        """
        return [
            _scan_listed_account(provider, own_env.get(provider, environ), user_home, since_ms, account[1])
            if account is not None and provider in ("codex", "pi", "opencode")
            else _scan_opencode(own_env[provider], user_home, since_ms)
            if provider == "opencode"
            else _scan_antigravity(user_home, since_ms)
            if provider == "antigravity"
            else _scan_claude_account(environ, user_home, since_ms, account[1])
            if account is not None and provider == "claude"
            else _scan_jsonl_provider(
                provider, own_env.get(provider, environ), user_home, since_ms, account[1] if account else None
            )
            for provider in (PROVIDERS if account is None else (account[0],))
        ]

    progress = None
    if read_id is not None:
        progress = _watched[read_id] = _ReadProgress(time.monotonic())
    try:
        with _cache_lock:
            _use_disk_cache(disk, now)
            _reading = progress
            try:
                if progress is not None:
                    # The wait for another read is over, and the rate of this one counts from here.
                    progress.started = time.monotonic()
                    scan_all()
                    progress.planning = False
                scans = scan_all()
            finally:
                _reading = None
            _schedule_save(disk, now)
        if progress is not None:
            # A file that went away after the plan leaves a gap.
            progress.read = progress.unread
        for scan in scans:
            if scan.provider == "codex":
                _tell_codex_speeds(scan, state_dir)
        table = pricing.rate_table(state_dir)
        report = _aggregate_once(
            scans, table, days=days, time_zone=time_zone, now_ms=now, span=span, progress=progress, own=own
        )
    finally:
        if read_id is not None:
            _watched.pop(read_id, None)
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


def read_progress(read_id: str) -> dict[str, int] | None:
    """Return how far a running :func:`read_token_usage` call is.

    Args:
        read_id: The id that the caller gave the read.

    Returns:
        The progress, or ``None`` when no read with the id runs.
    """
    progress = _watched.get(read_id)
    return None if progress is None else progress.to_dict()
