"""Tests for the local CLI subscription percent readers, with fake CLIs and a fake HTTP call."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from ...config import Settings
from .. import cli_quota
from ..cli_probe import read_cli_limits, write_cli_limit

# Shapes from real reads (codex-cli 0.163.0 and Claude's usage endpoint), with synthetic values.
CODEX_LIMITS = {
    "primary": {"usedPercent": 41, "windowDurationMins": 300, "resetsAt": 1893456000},
    "secondary": {"usedPercent": 7.5, "windowDurationMins": 10080, "resetsAt": None},
    "planType": "plus",
}
EMPTY = {"models": [], "products": [], "credits": None, "resets": None}
CLAUDE_USAGE = {
    "five_hour": {"utilization": 22.0, "resets_at": "2030-01-01T05:00:00+00:00"},
    "seven_day": {"utilization": 130.0, "resets_at": "2030-01-07T00:00:00+00:00"},
    "seven_day_opus": None,
}


@pytest.fixture(autouse=True)
def _no_cache():
    """Start and end every test with an empty quota cache."""
    cli_quota.clear_quota_cache()
    yield
    cli_quota.clear_quota_cache()


def _fake_codex(
    directory: Path,
    answer: dict[str, Any] | None,
    account: dict[str, Any] | None = None,
    *,
    limits_error: str | None = None,
) -> Settings:
    """Write a fake ``codex app-server`` that answers the rate-limit read.

    Args:
        directory: Where the script goes.
        answer: The ``result`` of request 2, or ``None`` to exit with no answer.
        account: The ``result`` of the account read (request 3), or ``None``
            to answer it with an error like an older codex. It comes after
            the rate-limit answer, as a real codex may send them.
        limits_error: When set, request 2 gets an error with this message
            in place of ``answer``.

    Returns:
        Settings whose ``codex_bin`` is the fake.
    """
    script = directory / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"answer = {json.dumps(answer)!r}\n"
        f"account = {json.dumps(account)!r}\n"
        f"limits_error = {limits_error!r}\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('id') == 1:\n"
        "        print(json.dumps({'id': 1, 'result': {}}), flush=True)\n"
        "    elif message.get('id') == 3:\n"
        "        late = {'id': 3, 'result': json.loads(account)} if json.loads(account) is not None"
        " else {'id': 3, 'error': {'code': -32601, 'message': 'unknown method'}}\n"
        "    elif message.get('id') == 2:\n"
        "        if json.loads(answer) is None:\n"
        "            sys.exit(1)\n"
        "        print('not json', flush=True)\n"
        "        reply = {'id': 2, 'error': {'code': -32600, 'message': limits_error}} if limits_error"
        " else {'id': 2, 'result': json.loads(answer)}\n"
        "        print(json.dumps(reply), flush=True)\n"
        "        print(json.dumps(late), flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(codex_bin=str(script))


def _credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oauth: dict[str, Any] | None) -> None:
    """Point Claude's config dir at a temp folder that holds ``oauth``.

    Args:
        tmp_path: The test folder.
        monkeypatch: Pytest monkeypatch.
        oauth: The ``claudeAiOauth`` object, or ``None`` for no sign-in file.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(cli_quota.sys, "platform", "linux")
    if oauth is not None:
        (tmp_path / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}), encoding="utf-8")


def _http(status: int, body: Any, seen: list[dict[str, Any]] | None = None):
    """Build a fake ``httpx.get`` that answers ``status`` and ``body``.

    Args:
        status: The HTTP status.
        body: The JSON body.
        seen: A list that collects each call's arguments.

    Returns:
        The fake GET function.
    """

    def get(url: str, **kwargs: Any) -> httpx.Response:
        """Record the call and answer."""
        if seen is not None:
            seen.append({"url": url, **kwargs})
        return httpx.Response(status, json=body, request=httpx.Request("GET", url))

    return get


def test_codex_reads_both_windows(tmp_path: Path) -> None:
    """The app server's primary and secondary windows map to 5h and 7d."""
    quota = cli_quota.read_codex_quota(_fake_codex(tmp_path, {"rateLimits": CODEX_LIMITS}))
    assert quota == {
        "status": "ok",
        "windows": [
            {"window": "5h", "used_percent": 41.0, "resets_at": "2030-01-01T00:00:00+00:00"},
            {"window": "7d", "used_percent": 7.5, "resets_at": None},
        ],
        "account": None,
        **EMPTY,
    }


def test_codex_without_an_answer_is_unavailable(tmp_path: Path) -> None:
    """A codex that exits, or is missing, gives ``unavailable``."""
    assert cli_quota.read_codex_quota(_fake_codex(tmp_path, None))["status"] == "unavailable"
    missing = Settings(codex_bin=str(tmp_path / "no-such-codex"))
    assert cli_quota.read_codex_quota(missing) == {"status": "unavailable", "windows": [], "account": None, **EMPTY}


def test_signed_out_codex_asks_to_reconnect_and_drops_the_last_good_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Codex with no account gives ``reconnect``, and the panel stops showing its old good quota."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    cli_quota._cached_quota("codex", lambda: _good_quota("2030-01-01T00:00:00+00:00"))
    assert "codex" in cli_quota._last_good
    signed_out = _fake_codex(tmp_path, {}, {"account": None, "requiresOpenaiAuth": True})
    quota = cli_quota._cached_quota("codex", lambda: cli_quota.read_codex_quota(signed_out))
    assert quota["status"] == "reconnect"
    assert "codex" not in cli_quota._last_good


def test_codex_with_an_api_key_sign_in_is_unavailable_not_signed_out(tmp_path: Path) -> None:
    """An API-key sign-in has no ChatGPT rate limits, and that is no reason to ask for a new sign-in."""
    settings = _fake_codex(
        tmp_path,
        {},
        {"account": {"type": "apiKey"}, "requiresOpenaiAuth": False},
        limits_error="chatgpt authentication required to read rate limits",
    )
    assert cli_quota.read_codex_quota(settings)["status"] == "unavailable"


def test_codex_rate_limit_sign_in_error_asks_to_reconnect(tmp_path: Path) -> None:
    """The exact signed-out text from the rate-limit read gives ``reconnect``, also when the account read fails."""
    settings = _fake_codex(tmp_path, {}, limits_error="codex account authentication required to read rate limits")
    assert cli_quota.read_codex_quota(settings)["status"] == "reconnect"


def test_claude_reads_both_windows_and_sends_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The usage endpoint's windows map to 5h and 7d, with the percent kept in 0 to 100."""
    _credentials(tmp_path, monkeypatch, {"accessToken": "synthetic", "expiresAt": (time.time() + 3600) * 1000})
    seen: list[dict[str, Any]] = []
    quota = cli_quota.read_claude_quota(http_get=_http(200, CLAUDE_USAGE, seen))
    assert quota == {
        "status": "ok",
        "windows": [
            {"window": "5h", "used_percent": 22.0, "resets_at": "2030-01-01T05:00:00+00:00"},
            {"window": "7d", "used_percent": 100.0, "resets_at": "2030-01-07T00:00:00+00:00"},
        ],
        "account": None,
        **EMPTY,
    }
    assert seen[0]["url"] == cli_quota.CLAUDE_USAGE_URL
    assert seen[0]["headers"]["Authorization"] == "Bearer synthetic"
    assert "synthetic" not in json.dumps(quota)


@pytest.mark.parametrize(
    ("oauth", "status"),
    [
        (None, 200),
        ({"accessToken": "synthetic", "expiresAt": (time.time() - 60) * 1000}, 200),
        ({"accessToken": "synthetic"}, 401),
    ],
    ids=["no-sign-in", "expired", "refused"],
)
def test_claude_asks_to_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oauth: dict[str, Any] | None, status: int
) -> None:
    """No sign-in, an expired one, or a refused one gives ``reconnect`` when no refresh is given."""
    _credentials(tmp_path, monkeypatch, oauth)
    assert cli_quota.read_claude_quota(http_get=_http(status, {})) == {
        "status": "reconnect",
        "windows": [],
        "account": None,
        **EMPTY,
    }


def test_claude_refreshes_an_expired_sign_in_and_reads_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired sign-in starts one refresh, and the read uses the token that the refresh stores."""
    _credentials(tmp_path, monkeypatch, {"accessToken": "old", "expiresAt": (time.time() - 60) * 1000})

    def refresh() -> bool:
        """Store a fresh token, as Claude Code does."""
        _credentials(tmp_path, monkeypatch, {"accessToken": "new", "expiresAt": (time.time() + 3600) * 1000})
        return True

    seen: list[dict[str, Any]] = []
    quota = cli_quota.read_claude_quota(http_get=_http(200, CLAUDE_USAGE, seen), refresh=refresh)
    assert quota["status"] == "ok"
    assert [call["headers"]["Authorization"] for call in seen] == ["Bearer new"]


def test_claude_stays_reconnect_when_the_refresh_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused token with a failed refresh gives ``reconnect``, and a good read starts no refresh."""
    _credentials(tmp_path, monkeypatch, {"accessToken": "synthetic"})
    tries: list[int] = []
    quota = cli_quota.read_claude_quota(http_get=_http(401, {}), refresh=lambda: tries.append(1) is not None)
    assert quota == {"status": "reconnect", "windows": [], "account": None, **EMPTY}
    assert len(tries) == 1
    cli_quota.read_claude_quota(http_get=_http(200, CLAUDE_USAGE), refresh=lambda: tries.append(1) is not None)
    assert len(tries) == 1


def _fake_claude(directory: Path, exit_code: int) -> tuple[Settings, Path]:
    """Write a fake ``claude`` that logs its arguments and exits with ``exit_code``.

    Args:
        directory: Where the script and its log go.
        exit_code: The exit code.

    Returns:
        Settings whose ``claude_bin`` is the fake, and the log path.
    """
    log = directory / "claude.log"
    script = directory / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(claude_bin=str(script)), log


def test_refresh_runs_the_local_cost_command_once_per_period(tmp_path: Path) -> None:
    """The refresh runs ``claude -p /cost``, and a second try inside the retry period starts nothing."""
    settings, log = _fake_claude(tmp_path, 0)
    assert cli_quota.refresh_claude_sign_in(settings) is True
    assert cli_quota.refresh_claude_sign_in(settings) is False
    runs = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert runs == [["-p", "/cost", "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config"]]


def test_refresh_fails_when_claude_fails_or_is_missing(tmp_path: Path) -> None:
    """A non-zero exit or a missing binary is not a refresh."""
    settings, _log = _fake_claude(tmp_path, 1)
    assert cli_quota.refresh_claude_sign_in(settings) is False
    cli_quota.clear_quota_cache()
    assert cli_quota.refresh_claude_sign_in(Settings(claude_bin=str(tmp_path / "no-such-claude"))) is False


def test_claude_keychain_prefers_the_user_account_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Keychain read asks for the user's account first, so an MCP-only item does not hide the sign-in."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(cli_quota.sys, "platform", "darwin")
    monkeypatch.setattr(cli_quota.getpass, "getuser", lambda: "someone")
    items = {
        "someone": json.dumps({"claudeAiOauth": {"accessToken": "synthetic"}}),
        None: json.dumps({"mcpOAuth": {}}),
    }
    calls: list[list[str]] = []

    def run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Answer like ``security``: with ``-a`` the named item, without it the MCP-only item."""
        calls.append(args)
        account = args[args.index("-a") + 1] if "-a" in args else None
        return subprocess.CompletedProcess(args, 0, stdout=items[account], stderr="")

    monkeypatch.setattr(cli_quota.subprocess, "run", run)
    assert cli_quota._claude_credentials() == {"accessToken": "synthetic"}
    assert calls[0][calls[0].index("-a") + 1] == "someone"

    items["someone"] = ""
    calls.clear()
    assert cli_quota._claude_credentials() is None
    assert len(calls) == 2
    assert "-a" not in calls[1]


def test_claude_server_error_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server error or a network error gives ``unavailable``."""
    _credentials(tmp_path, monkeypatch, {"accessToken": "synthetic"})
    assert cli_quota.read_claude_quota(http_get=_http(500, {}))["status"] == "unavailable"

    def broken(url: str, **kwargs: Any) -> httpx.Response:
        """Fail like a dropped connection."""
        raise httpx.ConnectError("down")

    assert cli_quota.read_claude_quota(http_get=broken)["status"] == "unavailable"


def test_quotas_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second read inside the cache time asks no CLI again."""
    calls: list[str] = []
    monkeypatch.setattr(
        cli_quota, "read_claude_quota", lambda **_k: calls.append("claude") or {"status": "ok", "windows": []}
    )
    monkeypatch.setattr(
        cli_quota, "read_codex_quota", lambda _s: calls.append("codex") or {"status": "ok", "windows": []}
    )
    monkeypatch.setattr(
        cli_quota,
        "read_antigravity_quota",
        lambda _s: calls.append("antigravity") or {"status": "ok", "windows": []},
    )
    first = cli_quota.read_cli_quotas(Settings())
    second = cli_quota.read_cli_quotas(Settings())
    assert first == second
    assert set(first) == {"claude", "codex", "antigravity"}
    assert sorted(calls) == ["antigravity", "claude", "codex"]


def test_an_unavailable_read_keeps_the_last_good_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rate-limited read after a good one shows the good one, and a read with no good one stays unavailable."""
    good = {"status": "ok", "windows": [{"window": "5h", "used_percent": 10.0, "resets_at": None}]}
    answers = [good, {"status": "unavailable", "windows": []}]
    assert cli_quota._cached_quota("claude", lambda: answers.pop(0)) == good
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    assert cli_quota._cached_quota("claude", lambda: answers.pop(0)) == good
    assert cli_quota._cached_quota("codex", lambda: {"status": "unavailable", "windows": []})["status"] == "unavailable"


def _good_quota(resets_at: str | None) -> dict[str, Any]:
    """Build a good quota with one window.

    Args:
        resets_at: The window's reset time.

    Returns:
        An ``ok`` quota document.
    """
    return {"status": "ok", "windows": [{"window": "5h", "used_percent": 10.0, "resets_at": resets_at}], "models": []}


def test_an_unavailable_read_drops_a_good_quota_whose_reset_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A good quota whose window reset already passed is stale, so the failed read shows ``unavailable``."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    cli_quota._cached_quota("claude", lambda: _good_quota("2020-01-01T00:00:00+00:00"))
    later = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})
    assert later["status"] == "unavailable"


def test_an_unavailable_read_drops_a_good_quota_older_than_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A good quota older than the age limit is stale, so the failed read shows ``unavailable``."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    now = [1_000.0]
    monkeypatch.setattr(cli_quota.time, "monotonic", lambda: now[0])
    good = _good_quota("2030-01-01T00:00:00+00:00")
    cli_quota._cached_quota("claude", lambda: good)
    now[0] += cli_quota._GOOD_QUOTA_SECONDS - 1
    assert cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []}) == good
    # The reuse above does not renew the good read's age.
    now[0] += 2
    later = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})
    assert later["status"] == "unavailable"


def test_quota_age_counts_from_the_good_read_not_from_its_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    """A good quota served again after a failed read keeps the age of its own read."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    now = [1_000.0]
    monkeypatch.setattr(cli_quota.time, "monotonic", lambda: now[0])
    good = _good_quota("2030-01-01T00:00:00+00:00")
    served = cli_quota._cached_quota("claude", lambda: good)
    assert cli_quota.quota_age("claude", served) == 0.0

    now[0] += 90
    served = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})

    assert served == good
    assert cli_quota.quota_age("claude", served) == 90.0
    assert cli_quota.quota_age("codex", served) is None
    assert cli_quota.quota_age("claude", _good_quota(None)) is None


def test_an_unavailable_read_keeps_a_fresh_good_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """A recent good quota whose reset is still ahead stays on screen after a failed read."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    good = _good_quota("2030-01-01T00:00:00+00:00")
    cli_quota._cached_quota("claude", lambda: good)
    assert cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []}) == good


def _restart() -> None:
    """Empty the memory caches only, as a backend restart does, and keep the disk copy."""
    cli_quota._cache.clear()
    cli_quota._last_good.clear()


def test_a_restart_keeps_the_last_good_quota_on_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """After a restart, a rate-limited read shows the good quota from the disk copy, with its age.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
        tmp_path: Temporary directory for the test files.
    """
    monkeypatch.setattr(cli_quota, "_last_good_path", tmp_path / cli_quota.LAST_GOOD_FILENAME)
    wall = [5_000.0]
    monkeypatch.setattr(cli_quota.time, "time", lambda: wall[0])
    good = _good_quota("2030-01-01T00:00:00+00:00")
    cli_quota._cached_quota("claude", lambda: good)

    _restart()
    wall[0] += 60
    served = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})

    assert served == good
    age = cli_quota.quota_age("claude", served)
    assert age is not None
    assert 59 < age < 61
    # The reuse does not write the quota again with a new read time.
    stored = json.loads((tmp_path / cli_quota.LAST_GOOD_FILENAME).read_text(encoding="utf-8"))
    assert stored["claude"]["read_at"] == 5_000.0


def test_an_old_disk_copy_is_not_shown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A disk copy older than the age limit gives ``unavailable`` after a restart.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
        tmp_path: Temporary directory for the test files.
    """
    monkeypatch.setattr(cli_quota, "_last_good_path", tmp_path / cli_quota.LAST_GOOD_FILENAME)
    wall = [5_000.0]
    monkeypatch.setattr(cli_quota.time, "time", lambda: wall[0])
    cli_quota._cached_quota("claude", lambda: _good_quota("2030-01-01T00:00:00+00:00"))

    _restart()
    wall[0] += cli_quota._GOOD_QUOTA_SECONDS + 1

    assert (
        cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})["status"] == "unavailable"
    )


def test_a_reconnect_or_a_clear_drops_the_disk_copy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A ``reconnect`` read drops that CLI's disk entry, and a clear, as on sign-out, deletes the file.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
        tmp_path: Temporary directory for the test files.
    """
    path = tmp_path / cli_quota.LAST_GOOD_FILENAME
    monkeypatch.setattr(cli_quota, "_last_good_path", path)
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    cli_quota._cached_quota("claude", lambda: _good_quota("2030-01-01T00:00:00+00:00"))
    cli_quota._cached_quota("codex", lambda: _good_quota("2030-01-01T00:00:00+00:00"))

    cli_quota._cached_quota("claude", lambda: {"status": "reconnect", "windows": []})
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"codex"}

    cli_quota.clear_quota_cache()
    assert not path.exists()
    _restart()
    assert cli_quota._cached_quota("codex", lambda: {"status": "unavailable", "windows": []})["status"] == "unavailable"


def test_read_cli_quotas_keeps_the_disk_copy_in_the_state_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``read_cli_quotas`` puts the disk copy in ``local_state_dir``.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
        tmp_path: Temporary directory for the test files.
    """
    good = _good_quota("2030-01-01T00:00:00+00:00")
    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda refresh=None: good)
    monkeypatch.setattr(cli_quota, "read_codex_quota", lambda settings: {"status": "unavailable", "windows": []})
    monkeypatch.setattr(cli_quota, "read_antigravity_quota", lambda settings: {"status": "unavailable", "windows": []})

    cli_quota.read_cli_quotas(Settings(local_state_dir=str(tmp_path)))

    stored = json.loads((tmp_path / cli_quota.LAST_GOOD_FILENAME).read_text(encoding="utf-8"))
    assert stored["claude"]["quota"] == good
    assert set(stored) == {"claude"}


def test_a_reset_time_with_no_time_zone_does_not_break_the_check() -> None:
    """A reset time with no time zone counts as not passed, so it does not raise."""
    quota = {"status": "ok", "windows": [{"window": "5h", "used_percent": 1.0, "resets_at": "2020-01-01T00:00:00"}]}
    assert cli_quota._reset_passed({**quota, "models": []}) is False


def test_a_read_that_spans_a_clear_does_not_store_its_old_answer() -> None:
    """A sign-in that ends while a read runs keeps that read's old ``reconnect`` out of the cache."""
    cli_quota.clear_quota_cache()
    release = threading.Event()
    started = threading.Event()

    def reader() -> dict[str, Any]:
        """Block until the test releases the read, then answer signed out."""
        started.set()
        release.wait(5)
        return {"status": "reconnect", "windows": []}

    thread = threading.Thread(target=cli_quota._cached_quota, args=("codex", reader))
    thread.start()
    assert started.wait(5)
    cli_quota.clear_quota_cache()
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert "codex" not in cli_quota._cache


def test_a_read_that_spans_a_codex_reset_does_not_store_its_old_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Codex limit reset while a read runs keeps that read's old quota out of the cache."""
    cli_quota.clear_quota_cache()
    monkeypatch.setattr(cli_quota, "_codex_requests", lambda _s, _r: {2: {"result": {"outcome": "reset"}}})
    release = threading.Event()
    started = threading.Event()

    def reader() -> dict[str, Any]:
        """Block until the test releases the read, then answer the quota from before the reset."""
        started.set()
        release.wait(5)
        return {"status": "ok", "windows": [{"window": "5h", "used_percent": 100.0, "resets_at": None}]}

    thread = threading.Thread(target=cli_quota._cached_quota, args=("codex", reader))
    thread.start()
    assert started.wait(5)
    assert cli_quota.use_codex_reset(Settings()) == "reset"
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert "codex" not in cli_quota._cache


def test_concurrent_reads_share_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two requests at the same time read each CLI once, and both get the answer."""
    calls: list[str] = []
    started = threading.Event()

    def slow(cli: str) -> dict[str, Any]:
        """Count the read, and hold it until the second request waits."""
        calls.append(cli)
        started.set()
        time.sleep(0.2)
        return {"status": "ok", "windows": []}

    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda **_k: slow("claude"))
    monkeypatch.setattr(cli_quota, "read_codex_quota", lambda _s: slow("codex"))
    monkeypatch.setattr(cli_quota, "read_antigravity_quota", lambda _s: slow("antigravity"))
    results: list[dict[str, Any]] = []
    first = threading.Thread(target=lambda: results.append(cli_quota.read_cli_quotas(Settings())))
    first.start()
    started.wait(timeout=5)
    results.append(cli_quota.read_cli_quotas(Settings()))
    first.join(timeout=5)
    assert len(results) == 2
    assert results[0] == results[1]
    assert sorted(calls) == ["antigravity", "claude", "codex"]


def test_clis_are_read_in_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each reader waits for the other, which only passes when both run at once."""
    barrier = threading.Barrier(3, timeout=5)

    def meet() -> dict[str, Any]:
        """Wait at the barrier for the other CLIs' reads."""
        barrier.wait()
        return {"status": "ok", "windows": []}

    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda **_k: meet())
    monkeypatch.setattr(cli_quota, "read_codex_quota", lambda _s: meet())
    monkeypatch.setattr(cli_quota, "read_antigravity_quota", lambda _s: meet())
    assert set(cli_quota.read_cli_quotas(Settings())) == {"claude", "codex", "antigravity"}


def test_codex_names_the_signed_in_account(tmp_path: Path) -> None:
    """The account read gives the email and plan; an older codex gives no account."""
    account = {"account": {"type": "chatgpt", "email": "user@example.com", "planType": "pro"}}
    quota = cli_quota.read_codex_quota(_fake_codex(tmp_path, {"rateLimits": CODEX_LIMITS}, account))
    assert quota["account"] == {"email": "user@example.com", "plan": "pro"}
    assert quota["status"] == "ok"
    assert cli_quota.read_codex_quota(_fake_codex(tmp_path, {"rateLimits": CODEX_LIMITS}))["account"] is None


def test_claude_names_the_signed_in_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code's config file gives the email and plan, also when the read needs a sign-in."""
    _credentials(tmp_path, monkeypatch, None)
    assert cli_quota.read_claude_quota(http_get=_http(200, {}))["account"] is None
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "user@example.com", "planDisplayName": "Max"}}),
        encoding="utf-8",
    )
    quota = cli_quota.read_claude_quota(http_get=_http(200, {}))
    assert quota == {
        "status": "reconnect",
        "windows": [],
        "account": {"email": "user@example.com", "plan": "Max"},
        **EMPTY,
    }
    (tmp_path / ".claude.json").write_text("not json", encoding="utf-8")
    assert cli_quota.claude_account() is None


def test_claude_reads_model_limits_and_product_share(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scoped weekly limits and the product breakdown become models and products; the spend stays out."""
    _credentials(tmp_path, monkeypatch, {"accessToken": "synthetic", "rateLimitTier": "default_claude_max_20x"})
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "user@example.com", "planDisplayName": "Max"}}),
        encoding="utf-8",
    )
    body = {
        **CLAUDE_USAGE,
        "limits": [
            {"kind": "weekly_all", "percent": 100, "resets_at": "2030-01-07T00:00:00+00:00"},
            {
                "kind": "weekly_scoped",
                "percent": 12,
                "resets_at": "2030-01-07T00:00:00+00:00",
                "scope": {"model": {"id": None, "display_name": "Opus"}, "surface": None},
            },
            {"kind": "weekly_scoped", "percent": 5, "scope": None},
        ],
        "seven_day_breakdown": {
            "rows": [
                {"key": "claude_code", "display_name": "Claude Code", "percent": 99},
                {"key": "cowork", "display_name": "Cowork", "percent": 1},
                {"key": "bad", "percent": 3},
            ]
        },
        "spend": {
            "used": {"amount_minor": 250, "currency": "USD", "exponent": 2},
            "limit": {"amount_minor": 1000, "currency": "USD", "exponent": 2},
            "enabled": False,
            "balance": None,
        },
    }
    quota = cli_quota.read_claude_quota(http_get=_http(200, body))
    assert quota["models"] == [{"name": "Opus", "used_percent": 12.0, "resets_at": "2030-01-07T00:00:00+00:00"}]
    assert quota["products"] == [{"name": "Claude Code", "percent": 99.0}, {"name": "Cowork", "percent": 1.0}]
    assert quota["credits"] is None
    assert quota["account"] == {"email": "user@example.com", "plan": "Max · Max 20x"}
    assert "tier" not in quota


@pytest.mark.parametrize(
    ("plan", "tier", "expected"),
    [
        ("Max", "default_claude_max_20x", "Max · Max 20x"),
        ("Pro", "default_claude_pro", "Pro"),
        (None, "default_claude_max_5x", "Max 5x"),
        ("Max", None, "Max"),
        ("Max", "something_else", "Max"),
    ],
)
def test_tier_plan(plan: str | None, tier: str | None, expected: str | None) -> None:
    """The rate-limit tier adds the multiplier only when the plan name lacks it."""
    assert cli_quota._tier_plan(plan, tier) == expected


def test_codex_reads_model_limits_and_credits(tmp_path: Path) -> None:
    """Other limit ids become model limits; the balance and limit resets become credits."""
    answer = {
        "rateLimits": {
            **CODEX_LIMITS,
            "limitId": "codex",
            "credits": {"hasCredits": True, "unlimited": False, "balance": "12.5"},
        },
        "rateLimitsByLimitId": {
            "codex": {"limitId": "codex", **CODEX_LIMITS},
            "mini": {
                "limitId": "mini",
                "limitName": "GPT Mini",
                "primary": {"usedPercent": 30, "windowDurationMins": 300, "resetsAt": None},
                "secondary": {"usedPercent": 60, "windowDurationMins": 10080, "resetsAt": 1893456000},
            },
        },
        "rateLimitResetCredits": {
            "availableCount": 2,
            "credits": [
                {"status": "available", "expiresAt": 1893542400},
                {"status": "used", "expiresAt": 1800000000},
                {"status": "available", "expiresAt": 1893456000},
            ],
        },
    }
    quota = cli_quota.read_codex_quota(_fake_codex(tmp_path, answer))
    assert quota["models"] == [{"name": "GPT Mini", "used_percent": 60.0, "resets_at": "2030-01-01T00:00:00+00:00"}]
    assert quota["credits"] == {"balance": 12.5, "resets_available": 2, "resets_expire_at": "2030-01-01T00:00:00+00:00"}
    assert quota["products"] == []
    assert quota["resets"] == {"left": 2, "expires_at": "2030-01-01T00:00:00+00:00", "can_use": True}


def _fake_codex_reset(directory: Path, answer: dict[str, Any] | None) -> tuple[Settings, Path]:
    """Write a fake ``codex app-server`` that answers the reset request and logs it.

    Args:
        directory: Where the script and its log go.
        answer: The whole answer to request 2 (``result`` or ``error``), or
            ``None`` to exit with no answer.

    Returns:
        Settings whose ``codex_bin`` is the fake, and the log of requests it got.
    """
    log = directory / "requests.jsonl"
    script = directory / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"answer = json.loads({json.dumps(answer)!r})\n"
        f"log = open({str(log)!r}, 'a')\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    log.write(line); log.flush()\n"
        "    if message.get('id') == 1:\n"
        "        print(json.dumps({'id': 1, 'result': {}}), flush=True)\n"
        "    elif message.get('id') == 2:\n"
        "        if answer is None:\n"
        "            sys.exit(1)\n"
        "        print(json.dumps({'id': 2, **answer}), flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(codex_bin=str(script)), log


@pytest.mark.parametrize("outcome", ["reset", "nothingToReset", "noCredit", "alreadyRedeemed"])
def test_codex_reset_sends_one_consume_request(tmp_path: Path, outcome: str) -> None:
    """The reset sends the consume method with a new idempotency key and gives Codex's outcome."""
    settings, log = _fake_codex_reset(tmp_path, {"result": {"outcome": outcome}})
    assert cli_quota.use_codex_reset(settings) == outcome
    requests = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    consume = [request for request in requests if request.get("id") == 2]
    assert len(consume) == 1
    assert consume[0]["method"] == "account/rateLimitResetCredit/consume"
    assert len(consume[0]["params"]["idempotencyKey"]) == 36
    assert "creditId" not in consume[0]["params"]


@pytest.mark.parametrize(
    "answer",
    [None, {"error": {"code": -32601, "message": "unknown method"}}, {"result": {"outcome": "surprise"}}],
)
def test_codex_reset_gives_error_without_a_clear_answer(tmp_path: Path, answer: dict[str, Any] | None) -> None:
    """No answer, an error from an older codex or an unknown outcome all give ``error``."""
    settings, _log = _fake_codex_reset(tmp_path, answer)
    assert cli_quota.use_codex_reset(settings) == "error"


def test_codex_reset_drops_the_cached_codex_quota(tmp_path: Path) -> None:
    """After a reset the next read asks Codex again, so the panel shows the refilled limits."""
    cli_quota._cache["codex"] = (time.monotonic(), {"status": "ok"})
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "ok"})
    settings, _log = _fake_codex_reset(tmp_path, {"result": {"outcome": "reset"}})
    cli_quota.use_codex_reset(settings)
    assert "codex" not in cli_quota._cache
    assert "claude" in cli_quota._cache


# The ``cedar_ember`` block of Claude's usage answer, in the shape Claude Code 2.1.332 reads, with synthetic values.
CLAUDE_GRANT = {
    "id": "grant_1",
    "resets_left": 2,
    "ends_at": "2030-02-01T00:00:00+00:00",
    "usable_now": True,
    "paused": False,
}


def _cedar(**grant: Any) -> dict[str, Any]:
    """Build a Claude usage answer with one reset grant.

    Args:
        **grant: Fields that replace those of ``CLAUDE_GRANT``.

    Returns:
        The usage body.
    """
    return {
        **CLAUDE_USAGE,
        "cedar_ember": {"eligible": True, "grants": [{**CLAUDE_GRANT, **grant}], "next_grant_id": "grant_1"},
    }


def _claude_org(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sign Claude in with a token and an organization in a temp config dir.

    Args:
        tmp_path: The test folder.
        monkeypatch: Pytest monkeypatch.
    """
    _credentials(tmp_path, monkeypatch, {"accessToken": "tok", "expiresAt": None})
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"organizationUuid": "org-1", "emailAddress": "a@example.com"}}),
        encoding="utf-8",
    )


def _post(status: int, body: Any, seen: list[dict[str, Any]]):
    """Build a fake ``httpx.post`` that answers ``status`` and ``body``.

    Args:
        status: The HTTP status.
        body: The JSON body.
        seen: A list that collects each call's arguments.

    Returns:
        The fake POST function.
    """

    def post(url: str, **kwargs: Any) -> httpx.Response:
        """Record the call and answer.

        Args:
            url: The requested URL.
            **kwargs: The other request options.
        """
        seen.append({"url": url, **kwargs})
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    return post


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_cedar(), {"left": 2, "expires_at": "2030-02-01T00:00:00+00:00", "can_use": True}),
        (_cedar(usable_now=False), {"left": 2, "expires_at": "2030-02-01T00:00:00+00:00", "can_use": False}),
        (_cedar(resets_left=0), None),
        (_cedar(paused=True), None),
        (_cedar(ends_at="2020-01-01T00:00:00+00:00"), None),
        ({**_cedar(), "cedar_ember": {"eligible": False, "grants": [CLAUDE_GRANT]}}, None),
        (CLAUDE_USAGE, None),
    ],
    ids=["usable", "not-usable-now", "none-left", "paused", "ended", "not-eligible", "no-block"],
)
def test_claude_reads_its_limit_resets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any], expected: dict[str, Any] | None
) -> None:
    """Claude's resets count only grants with a reset left that are not paused or ended.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        body: The JSON body the fake API returns.
        expected: The resets the test expects, or ``None``.
    """
    _credentials(tmp_path, monkeypatch, {"accessToken": "tok", "expiresAt": None})
    assert cli_quota.read_claude_quota(http_get=_http(200, body))["resets"] == expected


@pytest.mark.parametrize("next_grant_id", [["grant_1"], {"id": "grant_1"}, 7])
def test_claude_grants_ignore_a_next_grant_id_of_another_type(next_grant_id: object) -> None:
    """A next grant id that is not a string reads as a missing one, not an error.

    Args:
        next_grant_id: A next grant id that is not a string.
    """
    body, missing = _cedar(), _cedar()
    body["cedar_ember"]["next_grant_id"] = next_grant_id
    del missing["cedar_ember"]["next_grant_id"]
    assert cli_quota._claude_grants(body)[2] == cli_quota._claude_grants(missing)[2]


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        ("reset", "reset"),
        ("not_limited", "nothingToReset"),
        ("already_used", "alreadyRedeemed"),
        ("cooldown", "error"),
        (None, "error"),
    ],
)
def test_claude_reset_claims_the_next_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str | None, outcome: str
) -> None:
    """The reset posts the grant Claude names as next, with a new request id, and maps Claude's result.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        result: The reset result the fake API returns.
        outcome: The reset outcome the test expects.
    """
    _claude_org(tmp_path, monkeypatch)
    seen: list[dict[str, Any]] = []
    got = cli_quota.use_claude_reset(http_get=_http(200, _cedar()), http_post=_post(200, {"result": result}, seen))
    assert got == outcome
    assert len(seen) == 1
    assert seen[0]["url"] == "https://api.anthropic.com/api/organizations/org-1/reset_rate_limits"
    assert seen[0]["headers"]["Authorization"] == "Bearer tok"
    assert seen[0]["headers"]["anthropic-beta"] == "oauth-2025-04-20"
    assert seen[0]["json"]["program"] == "cedar_ember"
    assert seen[0]["json"]["grant_id"] == "grant_1"
    assert len(seen[0]["json"]["request_id"]) == 36


@pytest.mark.parametrize(
    "body",
    [_cedar(resets_left=0), {"cedar_ember": {"eligible": True, "grants": [{**CLAUDE_GRANT, "usable_now": False}]}}],
    ids=["none-left", "none-usable"],
)
def test_claude_reset_without_a_usable_grant_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    """With no grant to claim the reset gives ``noCredit`` and posts nothing.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        body: The JSON body the fake API returns.
    """
    _claude_org(tmp_path, monkeypatch)
    seen: list[dict[str, Any]] = []
    assert cli_quota.use_claude_reset(http_get=_http(200, body), http_post=_post(200, {}, seen)) == "noCredit"
    assert seen == []


@pytest.mark.parametrize("grant_id", ["Bad/ID", "x" * 41])
def test_claude_reset_refuses_a_grant_id_of_another_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grant_id: str
) -> None:
    """A grant id outside Claude Code's own shape never goes into the claim.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        grant_id: A grant id of the wrong shape.
    """
    _claude_org(tmp_path, monkeypatch)
    body = {"cedar_ember": {"eligible": True, "grants": [{**CLAUDE_GRANT, "id": grant_id}], "next_grant_id": grant_id}}
    seen: list[dict[str, Any]] = []
    assert cli_quota.use_claude_reset(http_get=_http(200, body), http_post=_post(200, {}, seen)) == "error"
    assert seen == []


def test_claude_reset_without_an_organization_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the account's organization the claim has no address, so nothing is sent.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    _credentials(tmp_path, monkeypatch, {"accessToken": "tok", "expiresAt": None})
    seen: list[dict[str, Any]] = []
    assert cli_quota.use_claude_reset(http_get=_http(200, _cedar()), http_post=_post(200, {}, seen)) == "error"
    assert seen == []


@pytest.mark.parametrize("status", [401, 429, 500])
def test_claude_reset_refused_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """A refused claim gives ``error``.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        status: The HTTP status the fake API returns.
    """
    _claude_org(tmp_path, monkeypatch)
    post = _post(status, {"result": "reset"}, [])
    assert cli_quota.use_claude_reset(http_get=_http(200, _cedar()), http_post=post) == "error"


def test_claude_reset_drops_the_cached_claude_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a claim the next read asks Claude again.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    _claude_org(tmp_path, monkeypatch)
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "ok"})
    cli_quota._cache["codex"] = (time.monotonic(), {"status": "ok"})
    cli_quota.use_claude_reset(http_get=_http(200, _cedar()), http_post=_post(200, {"result": "reset"}, []))
    assert "claude" not in cli_quota._cache
    assert "codex" in cli_quota._cache


def test_cli_reset_sends_each_cli_to_its_own_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude and Codex use their own resets; Antigravity has none this module can use.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(cli_quota, "use_claude_reset", lambda: "reset")
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda settings: "noCredit")
    assert cli_quota.use_cli_reset("claude", Settings()) == "reset"
    assert cli_quota.use_cli_reset("codex", Settings()) == "noCredit"
    assert cli_quota.use_cli_reset("antigravity", Settings()) == "error"


@pytest.mark.parametrize(
    ("outcome", "cleared"), [("reset", True), ("alreadyRedeemed", True), ("nothingToReset", False)]
)
def test_cli_reset_ends_the_saved_cap_only_after_a_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, cleared: bool
) -> None:
    """A used or already used reset ends the saved cap, so the retried turn runs on that CLI.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
        outcome: The reset outcome the test expects.
        cleared: Whether the reset must end the saved cap.
    """
    settings = Settings(local_state_dir=str(tmp_path))
    write_cli_limit(settings, "claude", datetime(2030, 1, 1, tzinfo=UTC), "capped")
    monkeypatch.setattr(cli_quota, "use_claude_reset", lambda: outcome)
    assert cli_quota.use_cli_reset("claude", settings) == outcome
    reset_at = datetime.fromisoformat(read_cli_limits(settings)["claude"]["reset_at"])
    assert (reset_at <= datetime.now(UTC)) is cleared


# The real ``agy usage`` output (agy 1.5.25): group, window, percent left, reset.
# A reset at the Unix epoch means the window has no reset time.
AGY_USAGE = (
    "Gemini Models\tWeekly Limit Remaining\t59%\t2026-12-09T04:56:36Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t98%\t2026-12-06T01:37:58Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t50%\t2026-12-06T06:01:00Z\n"
    "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
)
AGY_SIGNED_OUT = "Error: Please sign in to view account usage. Launch the CLI without arguments to sign in.\n"


def _fake_agy(directory: Path, output: str, exit_code: int = 0, *, stderr: str = "") -> Settings:
    """Write a fake ``agy`` that prints ``output`` and logs its HOME and arguments.

    Args:
        directory: Where the script and its log go.
        output: What the fake prints on stdout.
        exit_code: The fake's exit code.
        stderr: What the fake prints on stderr.

    Returns:
        Settings whose ``antigravity_bin`` is the fake.
    """
    script = directory / "agy"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"open({str(directory / 'agy.log')!r}, 'w').write(os.environ['HOME'] + '\\n' + ' '.join(sys.argv[1:]))\n"
        f"sys.stdout.write({output!r})\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({exit_code})\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(antigravity_bin=str(script))


def test_antigravity_usage_gives_windows_and_a_model_limit() -> None:
    """Read the Gemini windows, and the Claude and GPT group as a model limit at its tightest window."""
    parsed = cli_quota.parse_antigravity_usage(AGY_USAGE)
    assert [(entry["window"], entry["used_percent"]) for entry in parsed["windows"]] == [("5h", 2.0), ("7d", 41.0)]
    assert [entry["resets_at"] is not None for entry in parsed["windows"]] == [True, True]
    [model] = parsed["models"]
    assert (model["name"], model["used_percent"]) == ("Claude and GPT models", 50.0)
    assert model["resets_at"] is not None


def test_antigravity_epoch_reset_means_no_reset() -> None:
    """Give no reset time for a window that agy shows with the Unix epoch."""
    parsed = cli_quota.parse_antigravity_usage("Gemini Models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z")
    assert parsed["windows"] == [{"window": "5h", "used_percent": 0.0, "resets_at": None}]


@pytest.mark.parametrize(
    "text",
    ["", "Usage is not available for this plan.", "Gemini Models\tDaily Limit Remaining\t50%\tx", "a\tb\tc"],
    ids=["empty", "prose", "unknown_window", "short_row"],
)
def test_antigravity_usage_skips_rows_of_another_shape(text: str) -> None:
    """Skip every row that is not a known window with a percent."""
    assert cli_quota.parse_antigravity_usage(text) == {"windows": [], "models": []}


def test_antigravity_reads_its_quota_in_a_private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run ``agy usage`` in a temporary HOME, and give the windows and the model limit."""
    monkeypatch.setenv("HOME", str(tmp_path / "real-home"))
    quota = cli_quota.read_antigravity_quota(_fake_agy(tmp_path, AGY_USAGE))
    assert quota["status"] == "ok"
    assert [entry["window"] for entry in quota["windows"]] == ["5h", "7d"]
    assert [entry["name"] for entry in quota["models"]] == ["Claude and GPT models"]
    home, args = (tmp_path / "agy.log").read_text().split("\n")
    assert args == "usage"
    assert home != str(tmp_path / "real-home")
    assert not Path(home).exists()


@pytest.mark.parametrize(
    ("output", "stderr", "exit_code", "status"),
    [
        ("", AGY_SIGNED_OUT, 1, "reconnect"),
        ("Usage is not available for this plan.\n", "", 0, "unavailable"),
        (AGY_USAGE, "", 3, "unavailable"),
    ],
    ids=["signed_out", "no_rows", "failed"],
)
def test_antigravity_without_windows_is_reconnect_or_unavailable(
    tmp_path: Path, output: str, stderr: str, exit_code: int, status: str
) -> None:
    """Ask to reconnect when agy needs a sign-in, and say unavailable when it shows no window."""
    settings = _fake_agy(tmp_path, output, exit_code, stderr=stderr)
    assert cli_quota.read_antigravity_quota(settings)["status"] == status


def test_missing_antigravity_is_unavailable(tmp_path: Path) -> None:
    """Say unavailable when agy is not installed."""
    settings = Settings(antigravity_bin=str(tmp_path / "no-such-agy"))
    assert cli_quota.read_antigravity_quota(settings)["status"] == "unavailable"
