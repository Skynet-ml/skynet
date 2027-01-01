"""Tests for the local CLI token readers and their pricing.

Every fixture is a synthetic file in a temporary home folder; no test reads
the real transcripts of this machine or uses the network.
"""

from __future__ import annotations

import contextlib
import json
import os
import pickle
import sqlite3
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pytest

from core.config import settings
from core.local import cli_accounts, cli_settings, codex_turn_tiers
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


def test_the_users_own_price_and_name_change_the_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An own price wins over the list and the reported cost, and a renamed model is counted and priced as the other."""
    table = pricing.RateTable(pricing.build_rate_table(_PRICES), "fresh", 1)
    monkeypatch.setattr(pricing, "rate_table", lambda _state_dir: table)
    reported = {**_claude_line("m2", 5), "costUSD": 9.0}
    _write_jsonl(tmp_path / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5), reported])

    def read(own: pricing.OwnPrices) -> list[dict[str, Any]]:
        found = usage.read_token_usage(7, "UTC", state_dir="", now_ms=_NOW, env={}, home=tmp_path, own=own)
        return found["buckets"]

    price = {"input": 1, "output": 2, "cacheRead": None, "cacheWrite": 4}
    [listed] = read(pricing.OwnPrices())
    own = pricing.own_prices({"prices": [{"model": "claude-test", **price}], "names": []})
    [priced] = read(own)
    assert priced["cost_usd"] == pytest.approx(2 * (10 * 1 + 100 * 1 + 20 * 4 + 5 * 2) / 1e6)
    assert priced["cost_usd"] != listed["cost_usd"]
    named = pricing.own_prices(
        {
            "prices": [{"model": "mine", **price}],
            "names": [{"model": "claude-test", "countAs": "step"}, {"model": "step", "countAs": "mine"}],
        }
    )
    [renamed] = read(named)
    assert (renamed["model"], renamed["cost_usd"]) == ("mine", pytest.approx(priced["cost_usd"]))


def test_names_that_go_round_change_nothing() -> None:
    """Two models that count as each other keep their names."""
    names = [{"model": "a", "countAs": "b"}, {"model": "b", "countAs": "a"}]
    own = pricing.own_prices({"prices": [], "names": names})
    assert [own.counted_as(name) for name in ("a", "b", "c")] == ["a", "b", "c"]


def test_the_counts_add_up_every_account_of_a_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The transcripts of an added account count with those of the first account."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.folder("claude-code", cli_accounts.add("claude-code").id)
    _write_jsonl(tmp_path / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5)])
    _write_jsonl(work / "projects" / "b.jsonl", [_claude_line("m2", 9)])
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["totals"]["output_tokens"] == 14


def _owned(owner: str, session: str, *lines: dict[str, Any]) -> list[dict[str, Any]]:
    """Build a session transcript that names its account.

    Args:
        owner: Claude's id of the account.
        session: The session id.
        lines: The assistant lines.

    Returns:
        The entries.
    """
    head = {"type": "session-owner", "sessionId": session, "accountUuid": owner}
    return [head, *({**line, "sessionId": session} for line in lines)]


@pytest.fixture
def two_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path, Path]:
    """Sign the first Claude account in as ``owner-1`` and an added one as ``owner-2``.

    Args:
        tmp_path: The home folder.
        monkeypatch: The patcher.

    Returns:
        The id of the added account, and the transcript folders of both.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("claude-code").id
    folder = cli_accounts.folder("claude-code", work)
    (tmp_path / ".claude.json").write_text('{"oauthAccount": {"accountUuid": "owner-1"}}')
    (folder / ".claude.json").write_text('{"oauthAccount": {"accountUuid": "owner-2"}}')
    return work, tmp_path / ".claude" / "projects" / "p", folder / "projects" / "p"


def _output(home: Path, account: str | None = None, provider: str = "claude") -> int:
    """Sum the output tokens of one account, or of every one.

    Args:
        home: The home folder.
        account: The account id, or ``None`` for the total.
        provider: The CLI.

    Returns:
        The output tokens.
    """
    asked = None if account is None else (provider, account)
    report = usage.read_token_usage(7, "UTC", state_dir="", now_ms=_NOW, env={}, home=home, account=asked)
    return sum(bucket["totals"]["output_tokens"] for bucket in report["buckets"])


def test_claude_use_counts_for_the_owner_of_the_session(tmp_path: Path, two_accounts: tuple[str, Path, Path]) -> None:
    """The owner line decides, then the session's owner, then the folder; the parts add up to the total."""
    work, mine, added = two_accounts
    # The first folder was signed in to the added account for one session.
    _write_jsonl(mine / "a.jsonl", _owned("owner-1", "a", _claude_line("m1", 1)))
    _write_jsonl(mine / "b.jsonl", _owned("owner-2", "b", _claude_line("m2", 10)))
    # A subagent transcript has the session id and no owner line.
    _write_jsonl(mine / "b" / "subagents" / "agent-x.jsonl", [{**_claude_line("m3", 100), "sessionId": "b"}])
    # An older session names no owner at all.
    _write_jsonl(mine / "c.jsonl", [{**_claude_line("m4", 1000), "sessionId": "c"}])
    _write_jsonl(added / "d.jsonl", [{**_claude_line("m5", 10000), "sessionId": "d"}])
    assert _output(tmp_path, cli_accounts.FIRST) == 1001
    assert _output(tmp_path, work) == 10110
    assert _output(tmp_path) == 11111


def test_one_session_with_two_owners_is_split_at_the_owner_line(
    tmp_path: Path, two_accounts: tuple[str, Path, Path]
) -> None:
    """A sign-in in the middle of a session moves only the calls after it."""
    work, mine, _ = two_accounts
    before = _owned("owner-1", "a", _claude_line("m1", 3))
    after = [{"type": "bridge-session", "ownerAccountUuid": "owner-2"}, {**_claude_line("m2", 40), "sessionId": "a"}]
    _write_jsonl(mine / "a.jsonl", before + after)
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, work), _output(tmp_path)) == (3, 40, 43)


@pytest.mark.parametrize("owned_in", ["first", "added", "none"])
def test_a_transcript_copied_to_another_folder_counts_for_one_account(
    tmp_path: Path, two_accounts: tuple[str, Path, Path], owned_in: str
) -> None:
    """The copies of a call go to one account, and a copy that names the owner decides.

    Args:
        tmp_path: The home folder.
        two_accounts: The added account and both folders.
        owned_in: The folder whose copy names its account.
    """
    work, mine, added = two_accounts
    for place, folder, owner in (("first", mine, "owner-1"), ("added", added, "owner-2")):
        # The copies have different session ids, as a resumed session gets a new one.
        line = {**_claude_line("m1", 5), "sessionId": place}
        _write_jsonl(folder / "a.jsonl", _owned(owner, place, line) if owned_in == place else [line])
    expected = (0, 5) if owned_in == "added" else (5, 0)
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, work)) == expected
    assert _output(tmp_path) == 5
    cli_accounts.reorder("claude-code", [work, cli_accounts.FIRST])
    # When no copy names an owner, the account that is now on top gets the call.
    expected = (5, 0) if owned_in == "first" else (0, 5)
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, work)) == expected


@pytest.mark.parametrize("bad", ["missing", "symlink"])
def test_a_bad_account_folder_hides_only_its_own_use(
    tmp_path: Path, two_accounts: tuple[str, Path, Path], bad: str
) -> None:
    """The accounts after it on the list keep their use.

    Args:
        tmp_path: The home folder.
        two_accounts: The added account and both folders.
        bad: What is wrong with the folder.
    """
    work, mine, _ = two_accounts
    last = cli_accounts.add("claude-code").id
    (cli_accounts.folder("claude-code", last) / ".claude.json").write_text(
        '{"oauthAccount": {"accountUuid": "owner-3"}}'
    )
    folder = cli_accounts.folder("claude-code", work)
    folder.rename(tmp_path / "elsewhere")
    if bad == "symlink":
        folder.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    _write_jsonl(mine / "a.jsonl", _owned("owner-1", "a", _claude_line("m1", 1)))
    _write_jsonl(mine / "b.jsonl", _owned("owner-3", "b", _claude_line("m2", 10)))
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, last), _output(tmp_path)) == (1, 10, 11)


def test_use_of_an_account_that_is_not_listed_shows_under_no_other_one(
    tmp_path: Path, two_accounts: tuple[str, Path, Path]
) -> None:
    """The total has it; a folder takes it only while the folder's own account is unknown."""
    work, mine, _ = two_accounts
    _write_jsonl(mine / "a.jsonl", _owned("owner-3", "a", _claude_line("m1", 5)))
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, work), _output(tmp_path)) == (0, 0, 5)
    (tmp_path / ".claude.json").unlink()
    assert (_output(tmp_path, cli_accounts.FIRST), _output(tmp_path, work)) == (5, 0)


def test_codex_use_counts_for_the_account_of_its_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older Codex session names no account, so its folder decides."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("codex-cli").id
    for number, folder in enumerate((tmp_path / ".codex", cli_accounts.folder("codex-cli", work))):
        counts = _counts(10, 0, 5 + number)
        lines = _codex_lines((f"2026-03-10T10:0{number}:00Z", counts, counts))
        lines[0]["payload"]["id"] = f"session-{number}"
        _write_jsonl(folder / "sessions" / "2026" / "a.jsonl", lines)
    assert [_output(tmp_path, account, "codex") for account in (cli_accounts.FIRST, work)] == [5, 6]
    assert _output(tmp_path) == 11


def _codex_session(folder: Path, name: str, owner: str, output: int) -> None:
    """Write one Codex session that names the account that started it.

    Args:
        folder: The account's folder.
        name: The session id.
        owner: OpenAI's id of the account.
        output: The output tokens.
    """
    counts = _counts(10, 0, output)
    lines = _codex_lines(("2026-03-10T10:00:00Z", counts, counts))
    lines[0]["payload"] = {"id": name, "creator_account_id": owner}
    _write_jsonl(folder / "sessions" / "2026" / f"{name}.jsonl", lines)


def _keep_vendor_id(account: str, vendor_id: str) -> None:
    """Save the id that Codex gave for an account.

    Args:
        account: The account.
        vendor_id: OpenAI's id.
    """
    cli_accounts.keep_vendor_id("codex-cli", account, vendor_id, cli_accounts.sign_in_generation("codex-cli", account))


def test_codex_use_counts_for_the_account_that_the_session_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two accounts used one folder one after the other, and each one gets its own sessions."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add("codex-cli").id
    accounts = (cli_accounts.FIRST, work)
    mine, added = tmp_path / ".codex", cli_accounts.folder("codex-cli", work)
    _codex_session(mine, "a", "chatgpt-1", 1)
    _codex_session(mine, "b", "chatgpt-2", 10)
    _codex_session(mine, "c", "chatgpt-3", 100)
    _codex_session(added, "d", "chatgpt-2", 1000)
    # While no account is known, the folder decides.
    assert [_output(tmp_path, account, "codex") for account in accounts] == [111, 1000]
    _keep_vendor_id(cli_accounts.FIRST, "chatgpt-1")
    _keep_vendor_id(work, "chatgpt-2")
    # The third account is not in the list, so only the total has its use.
    assert [_output(tmp_path, account, "codex") for account in accounts] == [1, 1010]
    assert _output(tmp_path) == 1111
    # The list still finds the sessions of the first folder when the folder of the added account is gone.
    for path in sorted(added.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    added.rmdir()
    assert [_output(tmp_path, account, "codex") for account in accounts] == [1, 10]


def _pi_message(at: datetime, output: int) -> dict[str, Any]:
    """Build one Pi assistant message.

    Args:
        at: When Pi wrote it.
        output: The output tokens.

    Returns:
        The entry.
    """
    return {
        "type": "message",
        "id": f"m{output}",
        "timestamp": at.isoformat(),
        "message": {
            "role": "assistant",
            "model": "model-x",
            "provider": "acme",
            "timestamp": int(at.timestamp() * 1000),
            "usage": {"input": 1, "output": output, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0.1}},
        },
    }


@pytest.mark.parametrize("provider", ["claude", "codex", "pi", "opencode"])
def test_the_accounts_add_up_to_the_total_in_each_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """Two accounts in two folders share the use of 24 hours, 7, 30 and 90 days with nothing lost or doubled.

    Args:
        tmp_path: The home folder.
        monkeypatch: The patcher.
        provider: The CLI.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    provider_id = usage._ACCOUNT_PROVIDERS[provider]
    work = cli_accounts.add(provider_id).id
    added = cli_accounts.folder(provider_id, work)
    first = {
        "claude": tmp_path / ".claude",
        "codex": tmp_path / ".codex",
        "pi": tmp_path / ".pi" / "agent",
        "opencode": tmp_path / ".local" / "share",
    }[provider]
    output = 1
    for folder in (first, added):
        rows = []
        for hours in (2, 24 * 5, 24 * 20, 24 * 80):
            at = datetime.fromtimestamp(_NOW / 1000 - 3600 * hours, UTC)
            name = f"s{output}"
            if provider == "claude":
                line = {**_claude_line(name, output, at=at.isoformat()), "sessionId": name}
                _write_jsonl(folder / "projects" / "p" / f"{name}.jsonl", [line])
            elif provider == "codex":
                counts = _counts(10, 0, output)
                lines = _codex_lines((at.isoformat(), counts, counts))
                lines[0]["payload"]["id"] = name
                _write_jsonl(folder / "sessions" / f"{name}.jsonl", lines)
            elif provider == "pi":
                head = {"type": "session", "id": name, "timestamp": at.isoformat(), "cwd": "/w"}
                _write_jsonl(folder / "sessions" / "w" / f"{name}.jsonl", [head, _pi_message(at, output)])
            else:
                created = int(at.timestamp() * 1000)
                tokens = {"input": 1, "output": output, "reasoning": 0, "cache": {"read": 0, "write": 0}}
                message = {"role": "assistant", "modelID": "x", "providerID": "acme", "cost": 0.1, "tokens": tokens}
                rows.append((name, name, created, {**message, "time": {"created": created}}))
            output *= 10
        if rows:
            _opencode_db(folder / "opencode" / "opencode.db", rows)

    def read(days: int, account: str | None) -> int:
        """Sum the output tokens of a period.

        Args:
            days: The period.
            account: The account, or ``None`` for the total.

        Returns:
            The tokens.
        """
        asked = None if account is None else (provider, account)
        report = usage.read_token_usage(days, "UTC", state_dir="", now_ms=_NOW, env={}, home=tmp_path, account=asked)
        return sum(bucket["totals"]["output_tokens"] for bucket in report["buckets"])

    found = {days: [read(days, account) for account in (cli_accounts.FIRST, work, None)] for days in (1, 7, 30, 90)}
    assert found == {
        1: [1, 10000, 10001],
        7: [11, 110000, 110011],
        30: [111, 1110000, 1110111],
        90: [1111, 11110000, 11111111],
    }


@pytest.mark.parametrize("provider", ["pi", "opencode"])
def test_a_missing_folder_of_one_account_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """The use of the other accounts still counts, for each one and in the total."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    gone, work = cli_accounts.add(provider).id, cli_accounts.add(provider).id
    at = datetime.fromtimestamp(_NOW / 1000 - 3600, UTC)
    cli_accounts.folder(provider, gone).rmdir()
    folder = cli_accounts.folder(provider, work)
    if provider == "pi":
        head = {"type": "session", "id": "s", "timestamp": at.isoformat(), "cwd": "/w"}
        _write_jsonl(folder / "sessions" / "w" / "s.jsonl", [head, _pi_message(at, 7)])
    else:
        created = int(at.timestamp() * 1000)
        tokens = {"input": 1, "output": 7, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        message = {"role": "assistant", "modelID": "x", "providerID": "acme", "cost": 0.1, "tokens": tokens}
        _opencode_db(
            folder / "opencode" / "opencode.db", [("m", "s", created, {**message, "time": {"created": created}})]
        )
    assert [_output(tmp_path, account, provider) for account in (gone, work, None)] == [0, 7, 7]


def _fill_kept_cli(folder: Path, provider: str, ids: str = "") -> None:
    """Write one Pi or OpenCode call in each of the periods of 1, 7, 30 and 90 days.

    Args:
        folder: Pi's sessions folder, or OpenCode's data folder.
        provider: ``pi`` or ``opencode``.
        ids: A prefix for the ids of OpenCode's messages. A fork copies the messages with new ids.
    """
    rows = []
    for index, hours in enumerate((2, 24 * 5, 24 * 20, 24 * 80)):
        at, output = datetime.fromtimestamp(_NOW / 1000 - 3600 * hours, UTC), 10**index
        name = f"{ids}s{output}"
        if provider == "pi":
            head = {"type": "session", "id": name, "timestamp": at.isoformat(), "cwd": "/w"}
            _write_jsonl(folder / "w" / f"{name}.jsonl", [head, _pi_message(at, output)])
            continue
        created = int(at.timestamp() * 1000)
        tokens = {"input": 1, "output": output, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        message = {"role": "assistant", "modelID": "x", "providerID": "acme", "cost": 0.1, "tokens": tokens}
        rows.append((name, name, created, {**message, "time": {"created": created}}))
    if rows:
        _opencode_db(folder / "opencode" / "opencode.db", rows)


def _outputs(home: Path, provider: str, accounts: tuple[str | None, ...], env: dict[str, str] | None) -> dict:
    """Sum the output tokens of each account in each period.

    Args:
        home: The home folder.
        provider: The CLI.
        accounts: The accounts, with ``None`` for the CLI's total.
        env: The environment, or ``None`` for the app's own.

    Returns:
        The sums by period.
    """
    found = {}
    for days in (1, 7, 30, 90):
        reports = [
            usage.read_token_usage(
                days,
                "UTC",
                state_dir="",
                now_ms=_NOW,
                env=env,
                home=home,
                account=None if account is None else (provider, account),
            )
            for account in accounts
        ]
        found[days] = [sum(row["totals"]["output_tokens"] for row in report["buckets"]) for report in reports]
    return found


@pytest.mark.parametrize("case", ["pi copy", "pi shared", "opencode copy", "opencode fork"])
def test_a_call_in_two_account_folders_counts_for_one_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A copied, shared or forked session counts for the first account of the list, so the accounts add up."""
    provider, kind = case.split()
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work = cli_accounts.add(provider).id
    added = cli_accounts.folder(provider, work)
    first = tmp_path / (".pi/agent" if provider == "pi" else ".local/share")
    if kind == "shared":
        for folder in (first, added):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "settings.json").write_text(json.dumps({"sessionDir": str(tmp_path / "shared")}), "utf-8")
        _fill_kept_cli(tmp_path / "shared", provider)
    else:
        sessions = "sessions" if provider == "pi" else ""
        _fill_kept_cli(first / sessions, provider)
        _fill_kept_cli(added / sessions, provider, "fork-" if kind == "fork" else "")
    assert _outputs(tmp_path, provider, (cli_accounts.FIRST, work, None), {}) == {
        1: [1, 0, 1],
        7: [11, 0, 11],
        30: [111, 0, 111],
        90: [1111, 0, 1111],
    }


def test_a_shared_call_moves_to_the_other_added_account_after_a_reorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of the accounts decides who gets a call of a shared folder, so a new order needs a new report."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    top, other = cli_accounts.add("pi").id, cli_accounts.add("pi").id
    for account in (top, other):
        folder = cli_accounts.folder("pi", account)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "settings.json").write_text(json.dumps({"sessionDir": str(tmp_path / "shared")}), "utf-8")
    _fill_kept_cli(tmp_path / "shared", "pi")
    accounts = (top, other, None)
    cli_accounts.reorder("pi", [cli_accounts.FIRST, top, other])
    before = _outputs(tmp_path, "pi", accounts, {})
    cli_accounts.reorder("pi", [cli_accounts.FIRST, other, top])
    after = _outputs(tmp_path, "pi", accounts, {})
    assert before == {1: [1, 0, 1], 7: [11, 0, 11], 30: [111, 0, 111], 90: [1111, 0, 1111]}
    assert after == {1: [0, 1, 1], 7: [0, 11, 11], 30: [0, 111, 111], 90: [0, 1111, 1111]}


def test_a_shared_call_leaves_the_first_account_when_another_one_is_above_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's own account has no special place: the order of the list decides for it too."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    added = cli_accounts.add("pi").id
    for folder in (tmp_path / ".pi/agent", cli_accounts.folder("pi", added)):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "settings.json").write_text(json.dumps({"sessionDir": str(tmp_path / "shared")}), "utf-8")
    _fill_kept_cli(tmp_path / "shared", "pi")
    accounts = (cli_accounts.FIRST, added, None)
    before = _outputs(tmp_path, "pi", accounts, {})
    cli_accounts.reorder("pi", [added, cli_accounts.FIRST])
    after = _outputs(tmp_path, "pi", accounts, {})
    assert before == {1: [1, 0, 1], 7: [11, 0, 11], 30: [111, 0, 111], 90: [1111, 0, 1111]}
    assert after == {1: [0, 1, 1], 7: [0, 11, 11], 30: [0, 111, 111], 90: [0, 1111, 1111]}


@pytest.mark.parametrize(
    ("provider", "name"),
    [
        ("pi", "PI_CODING_AGENT_SESSION_DIR"),
        ("pi", "PI_CODING_AGENT_DIR"),
        ("opencode", "OPENCODE_DB"),
        ("opencode", "XDG_DATA_HOME"),
    ],
)
def test_the_count_follows_the_folder_saved_in_the_cli_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, name: str
) -> None:
    """Skynet starts the CLI with these variables, so the use is where they point, for this CLI only."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    for variable in ("PI_CODING_AGENT_SESSION_DIR", "PI_CODING_AGENT_DIR", "OPENCODE_DB", "XDG_DATA_HOME"):
        monkeypatch.delenv(variable, raising=False)
    moved = tmp_path / "moved"
    value = moved / "opencode" / "opencode.db" if name == "OPENCODE_DB" else moved
    monkeypatch.setattr(cli_settings, "known_env", lambda cli: {name: str(value)} if cli == provider else {})
    work = cli_accounts.add(provider).id
    _fill_kept_cli(moved / ("sessions" if name == "PI_CODING_AGENT_DIR" else ""), provider)
    _write_jsonl(
        moved / "muse" / "sessions" / "w" / "s.jsonl", [{"type": "session", "id": "s", "timestamp": "2026-03-10"}]
    )
    found = _outputs(tmp_path, provider, (cli_accounts.FIRST, work, None), None)
    assert found == {1: [1, 0, 1], 7: [11, 0, 11], 30: [111, 0, 111], 90: [1111, 0, 1111]}


@pytest.mark.parametrize(
    ("provider", "settings_id", "name", "sessions"),
    [
        ("muse", "muse", "MUSE_SESSIONS_DIR", ""),
        ("muse", "muse", "XDG_DATA_HOME", "muse/sessions"),
        ("grok", "acp:cursor", "GROK_HOME", "sessions"),
    ],
)
def test_the_muse_and_grok_counts_follow_the_folder_saved_in_the_cli_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, settings_id: str, name: str, sessions: str
) -> None:
    """Skynet starts these two CLIs with the saved variables also, and another CLI's settings move nothing."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    for variable in ("MUSE_SESSIONS_DIR", "XDG_DATA_HOME", "GROK_HOME"):
        monkeypatch.delenv(variable, raising=False)
    moved = tmp_path / "moved"
    cli_settings.save_settings(settings_id, {"env": {name: str(moved)}})
    row = {"type": "session", "id": "s", "timestamp": "2026-03-10"}
    _write_jsonl(moved / sessions / "s" / ("session.jsonl" if provider == "muse" else "updates.jsonl"), [row])
    report = usage.read_token_usage(30, "UTC", state_dir="", now_ms=_NOW, home=tmp_path)
    assert {source["provider"]: source["scanned_files"] for source in report["sources"]} == {
        cli: int(cli == provider) for cli in usage.PROVIDERS
    }


def test_muse_sessions_are_in_its_data_folder(tmp_path: Path) -> None:
    """Muse reads ``MUSE_SESSIONS_DIR`` and ``XDG_DATA_HOME``, and no ``MUSE_HOME``."""
    read = usage._transcript_roots
    assert read("muse", {"MUSE_HOME": "/other"}, tmp_path) == [tmp_path / ".local" / "share" / "muse" / "sessions"]
    assert read("muse", {"XDG_DATA_HOME": "/data"}, tmp_path) == [Path("/data/muse/sessions")]
    assert read("muse", {"MUSE_SESSIONS_DIR": "/mine"}, tmp_path) == [Path("/mine")]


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


def _compress(path: Path) -> Path:
    """Replace a transcript with its Zstandard archive, as Codex does with an old rollout.

    Args:
        path: The transcript.

    Returns:
        The archive.
    """
    archive = path.with_name(f"{path.name}.zst")
    with pa.output_stream(str(archive), compression="zstd") as stream:
        stream.write(path.read_bytes())
    path.unlink()
    return archive


def test_a_compressed_codex_rollout_counts_once(tmp_path: Path) -> None:
    """A rollout counts the same after its compression, also while the plain copy is still there."""
    counts = _counts(100, 60, 10, 4)
    rollout = _codex_lines(("2026-03-10T09:01:00Z", counts, counts))
    path = tmp_path / ".codex" / "sessions" / "2026" / "rollout.jsonl"
    _write_jsonl(path, rollout)
    plain = _report(tmp_path)["buckets"]

    _compress(path)
    assert _report(tmp_path)["buckets"] == plain

    _write_jsonl(path, rollout)
    assert _report(tmp_path)["buckets"] == plain
    assert plain[0]["totals"]["output_tokens"] == 10


def test_a_compressed_claude_transcript_counts(tmp_path: Path) -> None:
    """Claude Code compresses old transcripts too."""
    path = tmp_path / ".claude" / "projects" / "p" / "s.jsonl"
    _write_jsonl(path, [_claude_line("m1", 7)])
    _compress(path)

    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["totals"]["output_tokens"] == 7


@pytest.mark.parametrize("damage", ["zeros", "cut"])
def test_a_damaged_archive_hides_only_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str) -> None:
    """A zero-filled or cut archive counts as one skipped record, and it is not read again until it changes."""
    folder = tmp_path / ".codex" / "sessions"
    counts = _counts(100, 60, 10, 4)
    _write_jsonl(folder / "good.jsonl", _codex_lines(("2026-03-10T09:01:00Z", counts, counts)))
    _write_jsonl(folder / "bad.jsonl", _codex_lines(("2026-03-10T09:05:00Z", counts, counts)))
    archive = _compress(folder / "bad.jsonl")
    size = archive.stat().st_size
    archive.write_bytes(bytes(size) if damage == "zeros" else archive.read_bytes()[: size // 2])
    # A plain transcript can be zero-filled too, after a crash of the computer.
    (folder / "zeros.jsonl").write_bytes(bytes(4096))
    reads: list[Path] = []
    read = usage._read_compressed
    monkeypatch.setattr(usage, "_read_compressed", lambda path, *rest: reads.append(path) or read(path, *rest))

    for _ in range(2):
        report = _report(tmp_path)
        assert [bucket["totals"]["output_tokens"] for bucket in report["buckets"]] == [10]
        [codex] = [source for source in report["sources"] if source["provider"] == "codex"]
        assert (codex["status"], codex["malformed_records"]) == ("partial", 1)
    assert reads == [archive]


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


def test_claude_advisor_call_keeps_its_one_hour_cache_tokens() -> None:
    """An advisor call is its own record, with the cache tokens that cost more."""
    line = _claude_line("m1", 5)
    line["message"]["usage"]["iterations"] = [
        {
            "type": "advisor_message",
            "model": "claude-advisor",
            "input_tokens": 1,
            "output_tokens": 2,
            "cache_creation_input_tokens": 9,
            "cache_creation": {"ephemeral_1h_input_tokens": 7},
        }
    ]
    _, advisor = usage._parse_claude(line, {})
    assert (advisor.model, advisor.cache_creation, advisor.cache_creation_1h) == ("claude-advisor", 9, 7)


def _pending_request(at: str, counts: dict[str, int]) -> dict[str, Any]:
    """Build a Codex request line without a response id, which waits for the next snapshot.

    Args:
        at: The ISO timestamp.
        counts: The request's counters.

    Returns:
        The entry.
    """
    return {"timestamp": at, "type": "token_usage_record", "payload": {"usage": counts}}


def test_codex_repeated_snapshot_keeps_the_requests_that_wait() -> None:
    """A snapshot that Codex repeats does not drop requests that no snapshot reported yet."""
    first, second, third = _counts(100, 0, 10), _counts(50, 0, 5), _counts(30, 0, 3)
    *head, start, repeat, final = _codex_lines(
        ("2026-03-10T09:01:00Z", first, first),
        ("2026-03-10T09:02:30Z", first, first),
        ("2026-03-10T09:04:00Z", third, _counts(180, 0, 18)),
    )
    lines = [
        *head,
        start,
        _pending_request("2026-03-10T09:02:00Z", second),
        repeat,
        _pending_request("2026-03-10T09:03:00Z", third),
        final,
    ]
    state = usage._codex_initial_state()
    records = [record for line in lines for record in usage._parse_codex(line, state)]
    assert [record.output for record in records] == [10, 5, 3]
    assert state["malformed"] == 0


# One table for all reads: a new one would also give a new report, and hide a stale one.
_TIERED = pricing.RateTable(
    pricing.build_rate_table(
        {
            "gpt-test": {
                "input_cost_per_token": 1e-3,
                "output_cost_per_token": 1e-3,
                "input_cost_per_token_priority": 2e-3,
                "output_cost_per_token_priority": 2e-3,
            }
        }
    ),
    "fresh",
    1,
)


def _untold_rollout(home: Path, *, provider: str = "openai", settings_line: bool = False) -> None:
    """Write a Codex rollout with one request of turn ``t1`` in thread ``c1``.

    Args:
        home: The home folder.
        provider: The session's model provider.
        settings_line: Whether the rollout tells a standard service tier.
    """
    counts = _counts(100, 0, 10)
    meta, _context, _settings, event = _codex_lines(("2026-03-10T09:01:00Z", counts, counts))
    meta["payload"]["model_provider"] = provider
    at = meta["timestamp"]
    context = {"timestamp": at, "type": "turn_context", "payload": {"model": "gpt-test", "turn_id": "t1"}}
    told = {"type": "thread_settings_applied", "thread_settings": {"service_tier": None}}
    settings_lines = [{"timestamp": at, "type": "event_msg", "payload": told}] if settings_line else []
    _write_jsonl(home / ".codex" / "sessions" / "rollout.jsonl", [meta, context, *settings_lines, event])


def _codex_premium(home: Path, state: Path, monkeypatch: pytest.MonkeyPatch) -> float:
    """Read the extra cost of the fast tier for the Codex use.

    Args:
        home: The home folder.
        state: The local state folder.
        monkeypatch: Gives the model a price with a priority tier.

    Returns:
        The extra cost in dollars.
    """
    monkeypatch.setattr(pricing, "rate_table", lambda _state: _TIERED)
    [bucket] = usage.read_token_usage(7, "UTC", state_dir=str(state), now_ms=_NOW, env={}, home=home)["buckets"]
    return bucket["speed_premium_usd"]


@pytest.mark.parametrize(
    ("notes", "rollout", "fast"),
    [
        ([("c1", "t1", "gpt-test", "fast")], {}, True),
        ([("c1", "t1", "gpt-test", "priority")], {}, True),
        ([("c1", "t1", "gpt-test", None)], {}, False),
        ([("c1", "t1", "gpt-test", "new-tier")], {}, False),
        ([], {}, False),
        ([("c1", "t2", "gpt-test", "fast")], {}, False),
        ([("c2", "t1", "gpt-test", "fast")], {}, False),
        ([("c1", "t1", "gpt-other", "fast")], {}, False),
        ([("c1", "t1", "gpt-test", "fast")] * 2, {}, False),
        ([("c1", "t1", "gpt-test", "fast")], {"settings_line": True}, False),
        ([("c1", "t1", "gpt-test", "fast")], {"provider": "other"}, False),
    ],
    ids=[
        "fast",
        "priority",
        "standard",
        "unknown_tier",
        "no_record",
        "other_turn",
        "other_thread",
        "other_model",
        "ambiguous",
        "told_by_codex",
        "other_provider",
    ],
)
def test_codex_turn_with_no_tier_gets_the_one_that_skynet_asked_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notes: list[tuple[str, str, str, str | None]],
    rollout: dict[str, Any],
    fast: bool,
) -> None:
    """Only one exact match of thread, turn and model gives a turn its tier; every other turn stays standard."""
    state = tmp_path / "state"
    state.mkdir()
    for note in notes:
        codex_turn_tiers.note_turn(state, *note)
    _untold_rollout(tmp_path, **rollout)
    assert (_codex_premium(tmp_path, state, monkeypatch) > 0) is fast


def test_no_cache_keeps_a_codex_turn_without_its_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tier that is saved after a report counts in the next one, from the memory and from the disk cache."""
    state = tmp_path / "state"
    state.mkdir()
    _untold_rollout(tmp_path)
    assert _codex_premium(tmp_path, state, monkeypatch) == 0
    _join_save()
    codex_turn_tiers.note_turn(state, "c1", "t1", "gpt-test", "fast")
    assert _codex_premium(tmp_path, state, monkeypatch) > 0
    # The records in the memory cache stay untold.
    codex_turn_tiers.tiers_file(state).unlink()
    assert _codex_premium(tmp_path, state, monkeypatch) == 0
    codex_turn_tiers.note_turn(state, "c1", "t1", "gpt-test", "fast")
    _join_save()
    assert usage._disk_cache_valid(state / usage._DISK_CACHE)
    usage.reset_cache()
    assert _codex_premium(tmp_path, state, monkeypatch) > 0


def test_codex_tiers_file_is_private_and_skips_broken_lines(tmp_path: Path) -> None:
    """Only the user can read the file, and a broken line does not hide the others."""
    codex_turn_tiers.note_turn(tmp_path, "c1", "t1", "gpt-test", "fast")
    file = codex_turn_tiers.tiers_file(tmp_path)
    assert file.stat().st_mode & 0o777 == 0o600
    with file.open("a", encoding="utf-8") as lines:
        lines.write('[]\n{"thread": 1\n')
    codex_turn_tiers.note_turn(tmp_path, "c1", "t2", "gpt-test", None)
    assert codex_turn_tiers.read_tiers(tmp_path) == {
        ("c1", "t1", "gpt-test"): "fast",
        ("c1", "t2", "gpt-test"): None,
    }


def test_codex_event_without_counters_is_not_a_skipped_record() -> None:
    """An event with no counters reports no usage, so the source stays complete."""
    state = usage._codex_initial_state()
    lines = _codex_lines(("2026-03-10T09:01:00Z", None, None))
    assert [record for line in lines for record in usage._parse_codex(line, state)] == []
    assert state["malformed"] == 0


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


def test_opencode_counts_a_copied_session_once(tmp_path: Path) -> None:
    """A fork copies each message with new ids and the same time and cost, but the user paid once."""
    created = _NOW - 3600 * 1000

    def reply(at: int, output: int) -> dict[str, Any]:
        """Return an assistant message.

        Args:
            at: When OpenCode created it.
            output: Its output tokens.

        Returns:
            The message.
        """
        return {
            "role": "assistant",
            "modelID": "model-x",
            "providerID": "acme",
            "time": {"created": at},
            "cost": 0.25,
            "tokens": {"input": 10, "output": output, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        }

    _opencode_db(
        tmp_path / ".local" / "share" / "opencode" / "opencode.db",
        [
            ("a1", "s1", created, reply(created, 20)),
            ("a2", "s1", created + 1, reply(created + 1, 20)),
            ("b1", "s2", created, reply(created, 20)),
            ("b2", "s2", created + 1, reply(created + 1, 20)),
            ("b3", "s2", created + 2, reply(created + 2, 7)),
        ],
    )
    [bucket] = _report(tmp_path)["buckets"]
    assert bucket["totals"]["output_tokens"] == 47
    assert bucket["cost_usd"] == pytest.approx(0.75)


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


def test_a_picked_span_gives_its_own_days(tmp_path: Path) -> None:
    """A from/to span buckets by day, keeps only its own days and may be any length."""
    _write_jsonl(
        tmp_path / ".claude" / "projects" / "p.jsonl",
        [_claude_line("m1", 5, at="2026-03-10T10:30:00Z"), _claude_line("m2", 7, at="2026-03-05T10:00:00Z")],
    )
    span = (date(2026, 3, 4), date(2026, 3, 6))
    report = usage.read_token_usage(1, "UTC", state_dir="", span=span, now_ms=_NOW, env={}, home=tmp_path)
    assert report["resolution"] == "day"
    assert (report["days"], report["since_day"], report["until_day"]) == (3, "2026-03-04", "2026-03-06")
    assert [b["day"] for b in report["buckets"]] == ["2026-03-05"]
    for bad in ((date(2026, 3, 6), date(2026, 3, 4)), (date(2025, 1, 1), date(2026, 3, 1))):
        with pytest.raises(ValueError):
            usage.read_token_usage(7, "UTC", state_dir="", span=bad, now_ms=_NOW, env={}, home=tmp_path)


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


def test_a_reused_past_day_report_keeps_its_own_window(tmp_path: Path) -> None:
    """A repeat hourly read in the same minute keeps the first ``since`` and ``until``, so it spans 24 hours."""
    _write_jsonl(tmp_path / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5)])
    first = usage.read_token_usage(1, "UTC", state_dir="", now_ms=_NOW, env={}, home=tmp_path)
    again = usage.read_token_usage(1, "UTC", state_dir="", now_ms=_NOW + 30_000, env={}, home=tmp_path)
    window = ("2026-03-09T12:00:00.000Z", "2026-03-10T12:00:00.000Z")
    assert (first["since"], first["until"]) == window
    assert (again["since"], again["until"]) == window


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


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads every folder")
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


def test_a_past_day_reuses_one_opencode_read_within_the_hour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database scan starts at the hour, so later minutes reuse it and still drop rows older than 24 hours."""
    rows = []
    for index, (hours, output) in enumerate([(1, 1), (23.9, 10), (24.5, 100), (30, 1000), (50, 10000)]):
        created = int(_NOW - hours * 3600 * 1000)
        data = {"role": "assistant", "modelID": "m", "time": {"created": created}, "tokens": {"output": output}}
        rows.append((f"a{index}", "s1", created, data))
    _opencode_db(tmp_path / ".local" / "share" / "opencode" / "opencode.db", rows)
    reads: list[int] = []
    read_db = usage._read_opencode_db

    def spy(path: Path, since_ms: int) -> Any:
        """Count the database reads.

        Args:
            path: The database file.
            since_ms: The scan start.

        Returns:
            The real scan.
        """
        reads.append(since_ms)
        return read_db(path, since_ms)

    monkeypatch.setattr(usage, "_read_opencode_db", spy)

    def past_day_output(minutes: int) -> int:
        """Read the past day at a time ``minutes`` after ``_NOW``.

        Args:
            minutes: The offset.

        Returns:
            The output tokens of all buckets.
        """
        report = usage.read_token_usage(1, "UTC", state_dir="", now_ms=_NOW + minutes * 60_000, env={}, home=tmp_path)
        return sum(bucket["totals"]["output_tokens"] for bucket in report["buckets"])

    assert [past_day_output(minutes) for minutes in (0, 7, 31)] == [11, 1, 1]
    assert len(reads) == 1
    assert sum(bucket["totals"]["output_tokens"] for bucket in _report(tmp_path)["buckets"]) == 11111


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads every file")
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


def _bump_mtime(path: Path, step: int) -> None:
    """Give a file a new modification time inside the window, so its stamp changes.

    Args:
        path: The file.
        step: Seconds to add to a fixed time near ``_NOW``.
    """
    at = _NOW / 1000 - 3600 + step
    os.utime(path, (at, at))


def _no_parse(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count how many lines the JSONL reader parses from now on.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        A list that gets the line count of each parse call.
    """
    calls: list[int] = []
    real = usage._parse_lines

    def counting(lines: Any, *args: Any) -> list[usage.UsageRecord]:
        """Record the line count and parse.

        Args:
            lines: The lines.
            args: The other parse arguments.

        Returns:
            The records.
        """
        lines = list(lines)
        calls.append(len(lines))
        return real(lines, *args)

    monkeypatch.setattr(usage, "_parse_lines", counting)
    return calls


def test_a_grown_transcript_reads_only_its_new_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An appended file resumes at the last whole line; an unfinished line counts once it ends."""
    path = tmp_path / ".claude" / "projects" / "p.jsonl"
    _write_jsonl(path, [_claude_line("m1", 5), _claude_line("m2", 7)])
    _bump_mtime(path, 1)
    assert _report(tmp_path)["buckets"][0]["totals"]["output_tokens"] == 12
    calls = _no_parse(monkeypatch)
    third = json.dumps(_claude_line("m3", 11)).encode()
    with path.open("ab") as handle:
        handle.write(third[:20])
    _bump_mtime(path, 2)
    assert _report(tmp_path)["buckets"][0]["totals"]["output_tokens"] == 12
    with path.open("ab") as handle:
        handle.write(third[20:] + b"\n")
    _bump_mtime(path, 3)
    assert _report(tmp_path)["buckets"][0]["totals"]["output_tokens"] == 23
    assert sum(calls) == 2, "only the unfinished line, then the ended line, were parsed"


def test_a_repeat_read_reuses_the_sum_until_a_file_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A period switch with no file change does not sum again; a new file does."""
    _write_jsonl(tmp_path / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5)])
    real = usage.aggregate
    sums: list[int] = []

    def counting(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Count each sum.

        Args:
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            The real report.
        """
        sums.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(usage, "aggregate", counting)
    first = _report(tmp_path)
    assert _report(tmp_path, days=30)["buckets"] == first["buckets"]
    assert _report(tmp_path)["buckets"] == first["buckets"]
    assert len(sums) == 2, "the second 7-day read reused its sum"
    _write_jsonl(tmp_path / ".claude" / "projects" / "b.jsonl", [_claude_line("m2", 7)])
    assert _report(tmp_path)["buckets"][0]["totals"]["output_tokens"] == 12
    assert len(sums) == 3


def test_a_rewritten_transcript_is_read_again_from_the_start(tmp_path: Path) -> None:
    """A file whose old bytes changed, or that shrank, gives only its new content."""
    path = tmp_path / ".claude" / "projects" / "p.jsonl"
    _write_jsonl(path, [_claude_line("m1", 5), _claude_line("m2", 7)])
    _bump_mtime(path, 1)
    assert _report(tmp_path)["buckets"][0]["records"] == 2
    _write_jsonl(path, [_claude_line("m9", 50), _claude_line("m8", 70), _claude_line("m7", 1)])
    _bump_mtime(path, 2)
    bucket = _report(tmp_path)["buckets"][0]
    assert (bucket["records"], bucket["totals"]["output_tokens"]) == (3, 121)
    _write_jsonl(path, [_claude_line("m6", 4)])
    _bump_mtime(path, 3)
    assert _report(tmp_path)["buckets"][0]["totals"]["output_tokens"] == 4


def test_codex_read_in_parts_matches_one_read(tmp_path: Path) -> None:
    """A Codex rollout read across appends bills the same as one full read."""
    first, second = _counts(100, 60, 10, 4), _counts(50, 20, 5)
    rollout = _codex_lines(
        ("2026-03-10T09:01:00Z", first, first),
        ("2026-03-10T09:01:01Z", first, first),
        ("2026-03-10T09:02:00Z", second, _counts(150, 80, 15, 4)),
    )
    path = tmp_path / ".codex" / "sessions" / "rollout.jsonl"
    _write_jsonl(path, rollout)
    whole = _report(tmp_path)["buckets"]
    usage.reset_cache()
    _write_jsonl(path, rollout[:4])
    _bump_mtime(path, 1)
    _report(tmp_path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(line) + "\n" for line in rollout[4:]))
    _bump_mtime(path, 2)
    assert _report(tmp_path)["buckets"] == whole


def test_parsed_files_survive_a_restart_through_the_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new process reads the saved cache, and rereads only a file that changed since."""
    home, state = tmp_path / "home", tmp_path / "state"
    state.mkdir()
    project = home / ".claude" / "projects"
    _write_jsonl(project / "a.jsonl", [_claude_line("m1", 5)])
    _write_jsonl(project / "b.jsonl", [_claude_line("m2", 7)])

    def read() -> dict[str, Any]:
        """Read with the state folder.

        Returns:
            The report.
        """
        return usage.read_token_usage(7, "UTC", state_dir=str(state), now_ms=_NOW, env={}, home=home)

    first = read()
    assert usage._saver is not None
    usage._saver.join()
    assert (state / usage._DISK_CACHE).is_file()
    usage.reset_cache()
    calls = _no_parse(monkeypatch)
    assert read()["buckets"] == first["buckets"]
    assert calls == []
    _write_jsonl(project / "b.jsonl", [_claude_line("m2", 9)])
    assert read()["buckets"][0]["totals"]["output_tokens"] == 14
    assert sum(calls) == 1


def test_a_saved_cache_from_other_code_is_ignored(tmp_path: Path) -> None:
    """A cache file with another version, or a broken one, gives a full read."""
    home, state = tmp_path / "home", tmp_path / "state"
    state.mkdir()
    _write_jsonl(home / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5)])
    cache = state / usage._DISK_CACHE
    for content in (b"not a pickle", pickle.dumps({"version": "old", "files": {"x": 1}})):
        if usage._saver is not None:
            usage._saver.join()
        usage.reset_cache()
        cache.write_bytes(content)
        report = usage.read_token_usage(7, "UTC", state_dir=str(state), now_ms=_NOW, env={}, home=home)
        assert report["buckets"][0]["totals"]["output_tokens"] == 5


@pytest.fixture
def mac_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Point the default home at a temporary folder with one Claude transcript.

    Args:
        tmp_path: The pytest temporary folder.
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The home folder and an existing state folder.
    """
    home, state = tmp_path / "home", tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in (
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "GROK_HOME",
        "MUSE_SESSIONS_DIR",
        "OPENCODE_DATA_DIR",
        "XDG_DATA_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("PI_CODING_AGENT_SESSION_DIR", raising=False)
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    monkeypatch.setattr(pricing, "fetch_enabled", False)
    _write_jsonl(home / ".claude" / "projects" / "a.jsonl", [_claude_line("m1", 5), _claude_line("m2", 7)])
    return home, state


def _join_save() -> None:
    """Wait for a background save, if one runs."""
    if usage._saver is not None:
        usage._saver.join()


def test_warm_up_runs_only_in_local_mode_with_a_state_folder(mac_home: tuple[Path, Path]) -> None:
    """A hosted backend, or one with no state folder, never starts the warm-up."""
    _home, state = mac_home
    assert usage.warm_up_once(local_mode=False, state_dir=str(state)) is None
    assert usage.warm_up_once(local_mode=True, state_dir="") is None
    assert not (state / usage._DISK_CACHE).exists()


def test_warm_up_starts_once_and_not_with_a_saved_cache(mac_home: tuple[Path, Path]) -> None:
    """The first call reads and saves the week; later calls, and a new process with a cache, do nothing."""
    _home, state = mac_home
    thread = usage.warm_up_once(local_mode=True, state_dir=str(state))
    assert thread is not None
    assert usage.warm_up_once(local_mode=True, state_dir=str(state)) is None
    thread.join()
    _join_save()
    assert usage._disk_cache_valid(state / usage._DISK_CACHE)
    usage.reset_cache()
    assert usage.warm_up_once(local_mode=True, state_dir=str(state)) is None


def test_a_request_during_warm_up_does_not_parse_again(
    mac_home: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A panel read that comes while the warm-up parses waits for it and reuses its files."""
    _home, state = mac_home
    parsing, release = threading.Event(), threading.Event()
    parsed: list[int] = []
    real = usage._parse_lines

    def slow(lines: Any, *args: Any) -> list[usage.UsageRecord]:
        """Count the lines, and hold the first parse until the test releases it.

        Args:
            lines: The lines.
            args: The other parse arguments.

        Returns:
            The records.
        """
        lines = list(lines)
        parsed.append(len(lines))
        if not parsing.is_set():
            parsing.set()
            release.wait(5)
        return real(lines, *args)

    monkeypatch.setattr(usage, "_parse_lines", slow)
    warm = usage.warm_up_once(local_mode=True, state_dir=str(state))
    assert warm is not None
    assert parsing.wait(5)
    reports: list[dict[str, Any]] = []
    panel = threading.Thread(target=lambda: reports.append(usage.read_token_usage(7, "UTC", state_dir=str(state))))
    panel.start()
    # Give the panel read time to reach the cache lock that the warm-up holds.
    time.sleep(0.2)
    release.set()
    warm.join(5)
    panel.join(5)
    _join_save()
    assert sum(parsed) == 2
    assert len(reports) == 1
    assert reports[0]["sources"][0]["scanned_files"] == 1


def _varint(value: int) -> bytes:
    """Encode a protobuf varint.

    Args:
        value: A non-negative integer.

    Returns:
        The encoded bytes.
    """
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _message(*fields: tuple[int, int | bytes]) -> bytes:
    """Encode protobuf fields: an int is a varint, bytes are length-delimited.

    Args:
        fields: ``(field number, value)`` pairs.

    Returns:
        The encoded message.
    """
    out = b""
    for number, value in fields:
        if isinstance(value, bytes):
            out += _varint(number << 3 | 2) + _varint(len(value)) + value
        else:
            out += _varint(number << 3) + _varint(value)
    return out


def _antigravity_db(path: Path, steps: list[tuple[int, bytes]], model: bytes | None = b"gemini-test") -> None:
    """Create an Antigravity conversation database.

    Args:
        path: The database file.
        steps: ``(idx, metadata)`` rows.
        model: The model name gen_metadata records, or ``None`` for no row.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE steps (idx INTEGER, step_type INTEGER, metadata BLOB)")
    connection.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB, size INTEGER)")
    connection.executemany("INSERT INTO steps VALUES (?, 15, ?)", steps)
    if model is not None:
        connection.execute("INSERT INTO gen_metadata VALUES (0, ?, 0)", (_message((1, _message((19, model)))),))
    connection.commit()
    connection.close()


def _antigravity_step(at_ms: int, uncached: int, output: int, cached: int | None = None) -> bytes:
    """Encode one Antigravity model-call step's metadata.

    Args:
        at_ms: The start time.
        uncached: New input tokens.
        output: Output tokens.
        cached: Cache-read tokens, or ``None`` when the field is absent.

    Returns:
        The metadata blob.
    """
    counts: list[tuple[int, int | bytes]] = [(1, 1535), (2, uncached), (3, output), (6, 24)]
    if cached is not None:
        counts.append((5, cached))
    clock = _message((1, at_ms // 1000), (2, at_ms % 1000 * 1_000_000))
    return _message((1, clock), (9, _message(*counts)))


def test_antigravity_reads_model_calls_from_both_folders(tmp_path: Path) -> None:
    """App and CLI conversations both count; steps with no usage and zero-token calls do not."""
    at = _NOW - 3600 * 1000
    _antigravity_db(
        tmp_path / ".gemini" / "antigravity-cli" / "conversations" / "c1.db",
        [(1, _antigravity_step(at, 100, 40)), (2, _antigravity_step(at, 10, 5, cached=90)), (3, _message((1, b"")))],
    )
    _antigravity_db(
        tmp_path / ".gemini" / "antigravity" / "conversations" / "c2.db",
        [(1, _antigravity_step(at, 7, 3)), (2, _antigravity_step(at, 0, 0))],
        model=None,
    )
    report = _report(tmp_path)
    buckets = {bucket["model"]: bucket for bucket in report["buckets"] if bucket["provider"] == "antigravity"}
    assert set(buckets) == {"gemini-test", "antigravity"}
    totals = buckets["gemini-test"]["totals"]
    assert totals["output_tokens"] == 45
    assert totals["cached_input_tokens"] == 90
    assert buckets["gemini-test"]["records"] == 2
    assert buckets["gemini-test"]["sessions"] == 1
    assert buckets["antigravity"]["totals"]["output_tokens"] == 3
    [source] = [source for source in report["sources"] if source["provider"] == "antigravity"]
    assert source == {"provider": "antigravity", "status": "ok", "scanned_files": 2, "malformed_records": 0}


def test_antigravity_counts_a_corrupt_step_as_malformed(tmp_path: Path) -> None:
    """A step whose bytes do not decode is skipped and reported; the good step still counts."""
    at = _NOW - 3600 * 1000
    _antigravity_db(
        tmp_path / ".gemini" / "antigravity" / "conversations" / "c.db",
        [(1, _antigravity_step(at, 4, 6)), (2, b"\x0a\xff")],
    )
    report = _report(tmp_path)
    [bucket] = [bucket for bucket in report["buckets"] if bucket["provider"] == "antigravity"]
    assert bucket["totals"]["output_tokens"] == 6
    [source] = [source for source in report["sources"] if source["provider"] == "antigravity"]
    assert source["status"] == "partial"
    assert source["malformed_records"] == 1


def test_antigravity_without_conversations_is_missing(tmp_path: Path) -> None:
    """No Antigravity folder reports the source as missing, so the panel shows its empty state."""
    [source] = [source for source in _report(tmp_path)["sources"] if source["provider"] == "antigravity"]
    assert source["status"] == "missing"


def test_a_watched_read_reports_its_real_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The progress counts the bytes that must be read, grows to the total, and ends with the read."""
    folder = tmp_path / ".claude" / "projects" / "p"
    sizes = {}
    for index in range(3):
        path = folder / f"s{index}.jsonl"
        _write_jsonl(path, [_claude_line(f"m{index}-{line}", 5) for line in range(10)])
        os.utime(path, (_NOW / 1000, _NOW / 1000))
        sizes[path.name] = path.stat().st_size
    size = sum(sizes.values())
    monkeypatch.setattr(usage, "_PROGRESS_STEP", 5)
    seen: list[dict[str, int]] = []

    def look() -> None:
        """Keep the progress of the read as a page sees it."""
        step = usage.read_progress("page")
        assert step is not None
        seen.append(step)

    real_read, real_price = usage._read_jsonl, pricing.price_record
    monkeypatch.setattr(usage, "_read_jsonl", lambda *args: (look(), real_read(*args))[1])
    monkeypatch.setattr(pricing, "price_record", lambda *args, **kwargs: (look(), real_price(*args, **kwargs))[1])

    def read(read_id: str | None) -> dict[str, Any]:
        """Read the usage of the test home.

        Args:
            read_id: The id of the read.

        Returns:
            The report.
        """
        return usage.read_token_usage(7, "UTC", state_dir="", now_ms=_NOW, env={}, home=tmp_path, read_id=read_id)

    report = read("page")
    done = [step["done"] for step in seen]
    assert {step["total"] for step in seen} == {int(size * (1 + usage._SUM_SHARE))}
    # Before the first file nothing is done, and before the last one the other two are.
    assert done[0] == 0
    assert done[2] in {size - one for one in sizes.values()}
    assert done == sorted(done)
    assert size < done[-1] < seen[-1]["total"]
    assert usage.read_progress("page") is None

    # Only a transcript that grew is read again, so only its new bytes count.
    seen.clear()
    grown = folder / "s0.jsonl"
    with grown.open("a", encoding="utf-8") as file:
        file.write(json.dumps(_claude_line("m-new", 5)) + "\n")
    os.utime(grown, (_NOW / 1000 + 1, _NOW / 1000 + 1))
    new = grown.stat().st_size - sizes[grown.name]
    read("page")
    assert seen[0]["total"] == int(new + (size + new) * usage._SUM_SHARE)

    # Watching a read changes nothing in its report.
    usage.reset_cache()
    monkeypatch.setattr(usage, "_read_jsonl", real_read)
    monkeypatch.setattr(pricing, "price_record", real_price)
    grown.write_text("".join(line for line in grown.read_text("utf-8").splitlines(True)[:-1]), "utf-8")
    os.utime(grown, (_NOW / 1000, _NOW / 1000))
    assert read(None) == report


def test_a_failed_read_leaves_no_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that raises is not watched any more, and the next read is not counted as its plan."""
    monkeypatch.setattr(usage, "_aggregate_once", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no")))
    with pytest.raises(RuntimeError):
        usage.read_token_usage(7, "UTC", state_dir="", now_ms=_NOW, env={}, home=tmp_path, read_id="page")
    assert usage.read_progress("page") is None
    assert usage._reading is None


def _engine_turn(data: Path, *, attempt: str = "a1", tier: str | None = "fast") -> None:
    """Write one Codex turn as the chat engine saves it.

    Args:
        data: The engine's data folder.
        attempt: The id of the attempt.
        tier: The speed tier that the chat asked for.
    """
    file = codex_turn_tiers.engine_database(data)
    file.parent.mkdir(parents=True, exist_ok=True)
    native = {"nativeTurnRef": {"driver": "codex", "nativeId": "t1"}}
    options = [{"id": "serviceTier", "value": tier}] if tier else []
    run = {"id": "r1", "activeAttemptId": attempt, "status": "running"}
    chosen = {**run, "modelSelection": {"model": "gpt-test", "options": options}}
    # The user changes the speed for the next turn while this one runs.
    later = {**run, "modelSelection": {"model": "gpt-test", "options": []}}
    with contextlib.closing(sqlite3.connect(file)) as database:
        database.executescript(
            "CREATE TABLE IF NOT EXISTS orchestration_v2_projection_provider_turns"
            " (run_attempt_id, thread_id, provider_thread_id, payload_json);"
            "CREATE TABLE IF NOT EXISTS orchestration_v2_projection_run_attempts"
            " (attempt_id, thread_id, run_id, provider_thread_id, payload_json);"
            "CREATE TABLE IF NOT EXISTS orchestration_events (sequence INTEGER PRIMARY KEY, aggregate_kind,"
            " stream_id, application_event_version, event_type, payload_json);"
        )
        turns = "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?, 'chat', 'p1', ?)"
        database.execute(turns, (attempt, json.dumps(native)))
        attempts = "INSERT INTO orchestration_v2_projection_run_attempts VALUES (?, 'chat', 'r1', 'p1', ?)"
        database.execute(attempts, (attempt, json.dumps({"nativeThreadId": "c1"})))
        events = "INSERT INTO orchestration_events VALUES (NULL, 'thread', 'chat', 2, 'run.updated', ?)"
        database.executemany(events, [(json.dumps(chosen),), (json.dumps(later),)])
        database.commit()


def test_a_codex_turn_of_the_chat_engine_has_its_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine saves the tier, not Skynet, and a turn with two rows is not certain."""
    data, state = tmp_path / "engine", tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(settings, "engine_data_dir", str(data))
    _untold_rollout(tmp_path)
    assert _codex_premium(tmp_path, state, monkeypatch) == 0
    _engine_turn(data)
    assert codex_turn_tiers.read_engine_tiers(data, ["t1", "t2"]) == {("c1", "t1", "gpt-test"): "fast"}
    assert _codex_premium(tmp_path, state, monkeypatch) > 0
    _engine_turn(data, attempt="a2")
    assert codex_turn_tiers.read_engine_tiers(data, ["t1"]) == {}


def test_a_codex_turn_of_the_chat_engine_at_the_standard_price(tmp_path: Path) -> None:
    """A choice without a tier is standard, and a broken database gives no tiers."""
    _engine_turn(tmp_path, tier=None)
    assert codex_turn_tiers.read_engine_tiers(tmp_path, ["t1"]) == {("c1", "t1", "gpt-test"): None}
    codex_turn_tiers.engine_database(tmp_path).write_text("not a database")
    assert codex_turn_tiers.read_engine_tiers(tmp_path, ["t1"]) == {}


def test_new_prices_come_on_request_and_from_the_second_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request reads prices older than a minute again, and a failed read keeps the old prices and says so."""
    asked: list[str] = []
    now = [_NOW]
    online = [True]

    def get(url: str, **_kwargs: Any) -> httpx.Response:
        """Answer only on the second address, and only while online."""
        asked.append(url)
        ok = online[0] and url == pricing.PRICES_API_URL
        return httpx.Response(200 if ok else 503, json=_PRICES, request=httpx.Request("GET", url))

    monkeypatch.setattr(pricing, "fetch_enabled", True)
    monkeypatch.setattr(pricing, "_now_ms", lambda: now[0])
    monkeypatch.setattr(pricing.httpx, "get", get)
    both = [pricing.PRICES_URL, pricing.PRICES_API_URL]
    state = str(tmp_path)
    first = pricing.pricing_status(pricing.rate_table(state))
    assert first == {"status": "fresh", "fetched_at": "2026-03-10T12:00:00Z", "known_models": 1}
    assert asked == both

    pricing.rate_table(state, refresh=True)
    now[0] += 3_600_000
    pricing.rate_table(state)
    assert asked == both, "a second request in the same minute and a normal read use the kept prices"
    assert pricing.pricing_status(pricing.rate_table(state, refresh=True))["fetched_at"] == "2026-03-10T13:00:00Z"
    assert asked == both * 2

    online[0] = False
    now[0] += 3_600_000
    kept = pricing.pricing_status(pricing.rate_table(state, refresh=True))
    assert kept == {"status": "cached", "fetched_at": "2026-03-10T13:00:00Z", "known_models": 1}
