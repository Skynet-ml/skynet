"""Tests for the local CLI token readers and their pricing.

Every fixture is a synthetic file in a temporary home folder; no test reads
the real transcripts of this machine or uses the network.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.local import cli_token_pricing as pricing
from core.local import cli_token_usage as usage

_NOW = int(datetime(2026, 3, 10, 12, 0, tzinfo=UTC).timestamp() * 1000)
_PRICES = {
    "claude-test": {
        "input_cost_per_token": 3e-06,
        "output_cost_per_token": 1.5e-05,
        "cache_read_input_token_cost": 3e-07,
        "cache_creation_input_token_cost": 3.75e-06,
        "cache_creation_input_token_cost_above_1hr": 6e-06,
    },
}


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    """Forget files that an earlier test parsed."""
    usage.reset_cache()


def _write_jsonl(path: Path, lines: list[dict[str, Any]]) -> None:
    """Write JSON lines, creating the parent folders.

    Args:
        path: The file.
        lines: The entries.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")


def _report(home: Path, days: int = 7, tz: str = "UTC", env: dict[str, str] | None = None) -> dict[str, Any]:
    """Read the token usage of a synthetic home folder.

    Args:
        home: The home folder.
        days: The period.
        tz: The time zone.
        env: Extra environment variables.

    Returns:
        The report.
    """
    return usage.read_token_usage(days, tz, state_dir="", now_ms=_NOW, env=env or {}, home=home)


def _claude_line(message_id: str, output: int, *, at: str = "2026-03-10T10:00:00Z") -> dict[str, Any]:
    """Build one Claude assistant line.

    Args:
        message_id: The API message id.
        output: Output tokens.
        at: The ISO timestamp.

    Returns:
        The entry.
    """
    return {
        "type": "assistant",
        "timestamp": at,
        "requestId": "req",
        "sessionId": "s1",
        "message": {
            "id": message_id,
            "model": "claude-test",
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 20,
                "output_tokens": output,
            },
        },
    }


def test_claude_streamed_copies_count_once_with_the_largest_output(tmp_path: Path) -> None:
    """Copies of one message merge by channel maximum, also across files."""
    project = tmp_path / ".claude" / "projects" / "p"
    _write_jsonl(project / "a.jsonl", [_claude_line("m1", 5), _claude_line("m1", 40)])
    _write_jsonl(project / "b.jsonl", [_claude_line("m1", 30), _claude_line("m2", 7)])
    report = _report(tmp_path)
    [bucket] = [b for b in report["buckets"] if b["provider"] == "claude"]
    assert bucket["records"] == 2
    assert bucket["totals"]["output_tokens"] == 47
    assert bucket["totals"]["cached_input_tokens"] == 200
    assert bucket["sessions"] == 1
    claude = next(s for s in report["sources"] if s["provider"] == "claude")
    assert claude == {"provider": "claude", "status": "ok", "scanned_files": 2, "malformed_records": 0}


def test_claude_skips_synthetic_and_reads_config_dir(tmp_path: Path) -> None:
    """``<synthetic>`` messages bill nothing, and ``CLAUDE_CONFIG_DIR`` moves the root."""
    line = _claude_line("m1", 5)
    line["message"]["model"] = "<synthetic>"
    _write_jsonl(tmp_path / "custom" / "projects" / "x.jsonl", [line, _claude_line("m2", 9)])
    report = _report(tmp_path, env={"CLAUDE_CONFIG_DIR": str(tmp_path / "custom")})
    assert [b["totals"]["output_tokens"] for b in report["buckets"]] == [9]


def _codex_lines(*events: tuple[str, dict[str, Any] | None, dict[str, Any] | None]) -> list[dict[str, Any]]:
    """Build a Codex rollout with one model and a fast service tier.

    Args:
        events: ``(timestamp, last, total)`` token counts.

    Returns:
        The entries.
    """
    lines: list[dict[str, Any]] = [
        {"timestamp": "2026-03-10T09:00:00Z", "type": "session_meta", "payload": {"id": "c1"}},
        {"timestamp": "2026-03-10T09:00:00Z", "type": "turn_context", "payload": {"model": "gpt-test"}},
        {
            "timestamp": "2026-03-10T09:00:00Z",
            "type": "event_msg",
            "payload": {"type": "thread_settings_applied", "thread_settings": {"service_tier": "priority"}},
        },
    ]
    for at, last, total in events:
        info = {"last_token_usage": last, "total_token_usage": total}
        lines.append({"timestamp": at, "type": "event_msg", "payload": {"type": "token_count", "info": info}})
    return lines


def _counts(input_tokens: int, cached: int, output: int, reasoning: int = 0) -> dict[str, int]:
    """Build Codex token counters.

    Args:
        input_tokens: Input tokens, cached ones included.
        cached: Cached input tokens.
        output: Output tokens.
        reasoning: Reasoning tokens, part of output.

    Returns:
        The counters.
    """
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "output_tokens": output,
        "reasoning_output_tokens": reasoning,
        "total_tokens": input_tokens + output,
    }


def test_codex_bills_each_request_once_with_uncached_input(tmp_path: Path) -> None:
    """Repeated snapshots bill nothing; cached input leaves the uncached channel."""
    first, second = _counts(100, 60, 10, 4), _counts(50, 20, 5)
    rollout = _codex_lines(
        ("2026-03-10T09:01:00Z", first, first),
        ("2026-03-10T09:01:01Z", first, first),
        ("2026-03-10T09:02:00Z", second, _counts(150, 80, 15, 4)),
    )
    _write_jsonl(tmp_path / ".codex" / "sessions" / "2026" / "rollout.jsonl", rollout)
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["provider"] == "codex"
    assert bucket["records"] == 2
    assert bucket["totals"] == {
        "uncached_input_tokens": 70,
        "cached_input_tokens": 80,
        "cache_creation_tokens": 0,
        "output_tokens": 15,
        "reasoning_tokens": 4,
    }
    assert bucket["cost_source"] == "unpriced"
    assert bucket["unpriced_tokens"] == 165


def test_codex_snapshot_that_does_not_reconcile_is_malformed(tmp_path: Path) -> None:
    """A cumulative jump that the last request does not explain bills nothing."""
    first = _counts(100, 0, 10)
    rollout = _codex_lines(
        ("2026-03-10T09:01:00Z", first, first),
        ("2026-03-10T09:02:00Z", _counts(5, 0, 1), _counts(500, 0, 50)),
    )
    _write_jsonl(tmp_path / ".codex" / "sessions" / "rollout.jsonl", rollout)
    report = _report(tmp_path)
    assert [b["records"] for b in report["buckets"]] == [1]
    codex = next(s for s in report["sources"] if s["provider"] == "codex")
    assert codex["status"] == "partial"
    assert codex["malformed_records"] == 1


def test_codex_tier_is_standard_without_thread_settings() -> None:
    """Codex bills a request at the standard tier unless the thread asked for fast."""
    state = usage._codex_initial_state()
    usage._parse_codex({"type": "turn_context", "payload": {"model": "gpt-test"}}, state)
    counts = _counts(10, 0, 1)
    entry = {
        "timestamp": "2026-03-10T09:01:00Z",
        "type": "event_msg",
        "payload": {"type": "token_count", "info": {"last_token_usage": counts, "total_token_usage": counts}},
    }
    [record] = usage._parse_codex(entry, state)
    assert record.speed == "standard"
    usage._parse_codex(
        {
            "type": "event_msg",
            "payload": {"type": "thread_settings_applied", "thread_settings": {"service_tier": "fast"}},
        },
        state,
    )
    assert state["speed"] == "fast"


def _opencode_db(path: Path, rows: list[tuple[str, str, int, dict[str, Any]]]) -> None:
    """Create an OpenCode database with a ``message`` table.

    Args:
        path: The database file.
        rows: ``(id, session_id, time_created, data)`` rows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)"
    )
    connection.executemany(
        "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
        [(row_id, session, created, created, json.dumps(data)) for row_id, session, created, data in rows],
    )
    connection.commit()
    connection.close()


def test_opencode_adds_reasoning_to_output(tmp_path: Path) -> None:
    """OpenCode counts reasoning apart, so output includes it; user messages bill nothing."""
    created = _NOW - 3600 * 1000
    assistant = {
        "role": "assistant",
        "modelID": "model-x",
        "providerID": "acme",
        "time": {"created": created},
        "cost": 0.25,
        "tokens": {"input": 10, "output": 20, "reasoning": 5, "cache": {"read": 3, "write": 2}},
    }
    _opencode_db(
        tmp_path / ".local" / "share" / "opencode" / "opencode.db",
        [("a1", "s1", created, assistant), ("u1", "s1", created, {"role": "user", "tokens": {"input": 9}})],
    )
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["provider"] == "opencode"
    assert bucket["totals"]["output_tokens"] == 25
    assert bucket["totals"]["reasoning_tokens"] == 5
    assert bucket["totals"]["cached_input_tokens"] == 3
    assert bucket["totals"]["cache_creation_tokens"] == 2
    assert bucket["cost_usd"] == pytest.approx(0.25)
    assert bucket["cost_source"] == "providerReported"


def test_price_formula_with_cache_read_and_one_hour_write() -> None:
    """List cost uses each cache rate; savings are cached tokens times the read discount."""
    rates = pricing.lookup_rates(pricing.build_rate_table(_PRICES), "claude-test")
    priced = pricing.price_record(
        rates,
        {"uncached": 1000, "cached": 10_000, "cache_creation": 2000, "output": 500},
        cache_creation_1h=500,
    )
    assert priced.source == "modelPriced"
    assert priced.categories == pytest.approx(
        {"input": 0.003, "cache_read": 0.003, "cache_write": 1500 * 3.75e-06 + 500 * 6e-06, "output": 0.0075}
    )
    assert priced.cost_usd == pytest.approx(0.003 + 0.003 + 0.008625 + 0.0075)
    assert priced.cache_savings_usd == pytest.approx(10_000 * (3e-06 - 3e-07))


def test_reported_cost_scales_categories_and_unknown_model_is_unpriced() -> None:
    """A CLI-reported cost wins and keeps the category split; an unknown model has no price."""
    rates = pricing.lookup_rates(pricing.build_rate_table(_PRICES), "Claude-Test[1m]")
    totals = {"uncached": 1000, "cached": 0, "cache_creation": 0, "output": 0}
    priced = pricing.price_record(rates, totals, reported_cost_usd=0.006)
    assert priced.source == "providerReported"
    assert priced.categories == pytest.approx({"input": 0.006, "cache_read": 0, "cache_write": 0, "output": 0})
    assert pricing.price_record(None, totals).source == "unpriced"
    assert pricing.lookup_rates(pricing.build_rate_table(_PRICES), "sonnet") is None


def test_bare_alias_prefers_first_party_provider() -> None:
    """``openai/x`` names the bare ``x`` before a reseller's copy."""
    reseller = {"input_cost_per_token": 9e-06, "output_cost_per_token": 9e-06}
    table = pricing.build_rate_table({"reseller/x": reseller, "openai/x": _PRICES["claude-test"]})
    rates = pricing.lookup_rates(table, "x")
    assert rates is not None
    assert rates.base.standard.input == 3e-06


def test_days_bucket_by_viewer_time_zone(tmp_path: Path) -> None:
    """The same instant falls on the viewer's local day."""
    _write_jsonl(tmp_path / ".claude" / "projects" / "p.jsonl", [_claude_line("m1", 5, at="2026-03-09T23:30:00Z")])
    assert [b["day"] for b in _report(tmp_path, tz="UTC")["buckets"]] == ["2026-03-09"]
    usage.reset_cache()
    report = _report(tmp_path, tz="Asia/Jerusalem")
    assert [b["day"] for b in report["buckets"]] == ["2026-03-10"]
    assert report["time_zone"] == "Asia/Jerusalem"
    assert report["since_day"] == "2026-03-04"
    assert report["until_day"] == "2026-03-10"
    assert _report(tmp_path, tz="Not/AZone")["time_zone"] == "UTC"


def test_past_day_uses_hourly_buckets_and_drops_older_records(tmp_path: Path) -> None:
    """One day gives hour buckets of the past 24 hours; older records fall out."""
    _write_jsonl(
        tmp_path / ".claude" / "projects" / "p.jsonl",
        [_claude_line("m1", 5, at="2026-03-10T10:30:00Z"), _claude_line("m2", 5, at="2026-03-09T10:00:00Z")],
    )
    report = _report(tmp_path, days=1)
    assert report["resolution"] == "hour"
    assert report["since"] == "2026-03-09T12:00:00.000Z"
    assert [b["hour_start"] for b in report["buckets"]] == ["2026-03-10T10:00:00.000Z"]


def test_old_files_are_not_read(tmp_path: Path) -> None:
    """A transcript last changed before the window minus the slack is skipped."""
    path = tmp_path / ".claude" / "projects" / "old.jsonl"
    _write_jsonl(path, [_claude_line("m1", 5, at="2026-03-10T10:00:00Z")])
    old = (_NOW - 9 * 24 * 3600 * 1000) / 1000
    os.utime(path, (old, old))
    claude = next(s for s in _report(tmp_path)["sources"] if s["provider"] == "claude")
    assert claude["scanned_files"] == 0


def test_missing_sources_and_bad_period(tmp_path: Path) -> None:
    """Absent CLIs report ``missing``; an unknown period is refused."""
    report = _report(tmp_path)
    assert {s["status"] for s in report["sources"]} == {"missing"}
    assert report["buckets"] == []
    with pytest.raises(ValueError):
        _report(tmp_path, days=3)


def test_grok_reads_turns_and_splits_unticked_cost(tmp_path: Path) -> None:
    """Grok turns bill per model; a model without its own cost shares the rest."""
    update = {
        "sessionUpdate": "turn_completed",
        "prompt_id": "p1",
        "usage": {
            "inputTokens": 100,
            "outputTokens": 10,
            "costUsdTicks": 30_000_000_000,
            "modelUsage": {
                "grok-a": {"inputTokens": 50, "outputTokens": 5, "costUsdTicks": 10_000_000_000},
                "grok-b": {"inputTokens": 50, "outputTokens": 5},
            },
        },
    }
    line = {"params": {"sessionId": "g1", "_meta": {"agentTimestampMs": _NOW - 60_000}, "update": update}}
    _write_jsonl(tmp_path / ".grok" / "sessions" / "g1" / "updates.jsonl", [line, line])
    buckets = {b["model"]: b for b in _report(tmp_path)["buckets"]}
    assert buckets["grok-a"]["cost_usd"] == pytest.approx(1.0)
    assert buckets["grok-b"]["cost_usd"] == pytest.approx(2.0)
    assert buckets["grok-a"]["records"] == 1


def test_past_day_has_at_most_24_hours_at_any_second(tmp_path: Path) -> None:
    """A time that is not on a minute gives 24 hour buckets, and a record at ``now`` joins the last one."""
    now = _NOW + 59_999
    _write_jsonl(
        tmp_path / ".claude" / "projects" / "a.jsonl",
        [
            _claude_line("first", 1, at="2026-03-09T12:00:59.999Z"),
            _claude_line("last", 2, at="2026-03-10T12:00:59.999Z"),
        ],
    )
    report = usage.read_token_usage(1, "UTC", state_dir="", now_ms=now, env={}, home=tmp_path)
    assert [bucket["hour_start"] for bucket in report["buckets"]] == [
        "2026-03-09T12:00:59.999Z",
        "2026-03-10T11:00:59.999Z",
    ]


def test_out_of_range_numbers_do_not_stop_the_report(tmp_path: Path) -> None:
    """A huge token count reads as zero, and a time no calendar holds falls outside the window."""
    huge = _claude_line("huge", 3)
    huge["message"]["usage"]["input_tokens"] = 10**400
    _write_jsonl(tmp_path / ".claude" / "projects" / "a.jsonl", [huge])
    far = {
        "role": "assistant",
        "modelID": "m",
        "providerID": "p",
        "time": {"created": 10**17},
        "tokens": {"input": 1, "output": 1},
    }
    _opencode_db(tmp_path / ".local" / "share" / "opencode" / "opencode.db", [("a", "s", 10**17, far)])
    for days in (1, 7):
        [bucket] = _report(tmp_path, days=days)["buckets"]
        assert bucket["totals"]["uncached_input_tokens"] == 0
        assert bucket["totals"]["output_tokens"] == 3


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("locked", [".local/share/opencode", ".local/share", ".claude"])
def test_an_unreadable_folder_does_not_stop_the_report(tmp_path: Path, locked: str) -> None:
    """A folder with no read permission loses only its own CLI."""
    _write_jsonl(
        tmp_path / ".codex" / "sessions" / "r.jsonl",
        _codex_lines(
            ("2026-03-10T09:01:00Z", _counts(100, 40, 10), _counts(100, 40, 10)),
        ),
    )
    (tmp_path / ".local" / "share" / "opencode").mkdir(parents=True)
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    folder = tmp_path / locked
    folder.chmod(0)
    try:
        report = _report(tmp_path)
    finally:
        folder.chmod(0o700)
    assert [bucket["provider"] for bucket in report["buckets"]] == ["codex"]
    if locked.endswith("opencode"):
        opencode = next(source for source in report["sources"] if source["provider"] == "opencode")
        assert opencode["malformed_records"] == 1


def test_an_unreadable_legacy_opencode_message_is_malformed(tmp_path: Path) -> None:
    """A legacy message that is not UTF-8 makes the OpenCode totals partial."""
    message = tmp_path / ".local" / "share" / "opencode" / "storage" / "message" / "s1" / "a1.json"
    message.parent.mkdir(parents=True)
    message.write_bytes(b"\xff\xfe")
    opencode = next(source for source in _report(tmp_path)["sources"] if source["provider"] == "opencode")
    assert opencode == {"provider": "opencode", "status": "partial", "scanned_files": 1, "malformed_records": 1}


def test_a_locked_opencode_database_is_read_again_after_the_lock(tmp_path: Path) -> None:
    """A failed database read is not cached, because a released lock does not change the file."""
    created = _NOW - 3600 * 1000
    data = {"role": "assistant", "modelID": "m", "time": {"created": created}, "tokens": {"input": 1, "output": 2}}
    path = tmp_path / ".local" / "share" / "opencode" / "opencode.db"
    _opencode_db(path, [("a1", "s1", created, data)])
    lock = sqlite3.connect(path)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        assert _report(tmp_path)["buckets"] == []
        lock.rollback()
    finally:
        lock.close()
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["totals"]["output_tokens"] == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_an_unreadable_transcript_is_read_again_after_a_permission_change(tmp_path: Path) -> None:
    """A failed file read is not cached, because a permission change does not change the stamp."""
    path = tmp_path / ".claude" / "projects" / "p" / "a.jsonl"
    _write_jsonl(path, [_claude_line("m1", 5)])
    path.chmod(0)
    try:
        assert _report(tmp_path)["buckets"] == []
    finally:
        path.chmod(0o600)
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["totals"]["output_tokens"] == 5
