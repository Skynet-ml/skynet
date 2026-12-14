"""Tests for the local CLI subscription percent readers, with fake CLIs."""

from __future__ import annotations

import json
import stat
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ...config import Settings
from .. import cli_quota

# Shapes from real reads (codex-cli 0.163.0), with synthetic values.
CODEX_LIMITS = {
    "primary": {"usedPercent": 41, "windowDurationMins": 300, "resetsAt": 1893456000},
    "secondary": {"usedPercent": 7.5, "windowDurationMins": 10080, "resetsAt": None},
    "planType": "plus",
}
EMPTY = {"models": [], "credits": None}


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
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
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


def test_quotas_are_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second read inside the cache time asks no CLI again."""
    calls: list[str] = []
    monkeypatch.setattr(
        cli_quota, "read_claude_quota", lambda _s: calls.append("claude") or {"status": "ok", "windows": []}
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
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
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
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
    cli_quota._cached_quota("claude", lambda: _good_quota("2020-01-01T00:00:00+00:00"))
    later = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})
    assert later["status"] == "unavailable"


def test_an_unavailable_read_drops_a_good_quota_older_than_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A good quota older than the age limit is stale, so the failed read shows ``unavailable``."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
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
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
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
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
    good = _good_quota("2030-01-01T00:00:00+00:00")
    cli_quota._cached_quota("claude", lambda: good)
    assert cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []}) == good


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

    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda _s: slow("claude"))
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

    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda _s: meet())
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
    assert "products" not in quota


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


# Real ``claude -p /usage`` stdout from Claude Code 2.1.346 on 2026-12-14, with
# the usage breakdown shortened. A session line comes from the same release's
# format; this account printed none at the time.
CLAUDE_USAGE_OUTPUT = (
    "You are currently using your subscription to power your Claude Code usage\n"
    "\n"
    "Current session: 12% used · resets 3pm (America/New_York)\n"
    "Current week (all models): 73% used · day 4 of 7 · resets Dec 17 at 10am (America/New_York)\n"
    "Current week (Fable): 18% used · resets Dec 17 at 10am (America/New_York)\n"
    "\n"
    "What's contributing to your usage?\n"
    "Approximate · sessions on this machine only · shares overlap\n"
    "\n"
    "Last 24h · 10022 requests · 3 sessions\n"
    "  79%  Review sessions active over many hours\n"
)
CLAUDE_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _fake_claude(directory: Path, output: str, exit_code: int = 0) -> Settings:
    """Write a fake ``claude`` that prints ``output`` and logs its arguments.

    Args:
        directory: Where the script and its log go.
        output: What the fake prints on stdout.
        exit_code: The fake's exit code.

    Returns:
        Settings whose ``claude_bin`` is the fake.
    """
    script = directory / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open({str(directory / 'claude.log')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        f"sys.stdout.write({output!r})\n"
        f"sys.exit({exit_code})\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(claude_bin=str(script))


def test_claude_usage_gives_windows_and_a_model_limit() -> None:
    """The session and all-models week lines are the windows; another week line is a model limit."""
    parsed = cli_quota.parse_claude_usage(CLAUDE_USAGE_OUTPUT, now=CLAUDE_NOW)
    assert parsed["status"] == "ok"
    assert parsed["windows"] == [
        # 3pm in New York on 2026-12-14 is 20:00 UTC, still ahead of noon UTC.
        {"window": "5h", "used_percent": 12.0, "resets_at": "2026-12-14T20:00:00+00:00"},
        {"window": "7d", "used_percent": 73.0, "resets_at": "2026-12-17T15:00:00+00:00"},
    ]
    assert parsed["models"] == [{"name": "Fable", "used_percent": 18.0, "resets_at": "2026-12-17T15:00:00+00:00"}]


def test_claude_usage_reset_times_roll_forward() -> None:
    """A clock that already passed today is tomorrow; a date well in the past is next year."""
    text = (
        "Current session: 5% used · resets 9am (UTC)\nCurrent week (all models): 1% used · resets Jan 2 at 1:30pm (UTC)"
    )
    parsed = cli_quota.parse_claude_usage(text, now=CLAUDE_NOW)
    assert [item["resets_at"] for item in parsed["windows"]] == [
        "2026-12-15T09:00:00+00:00",
        "2027-01-02T13:30:00+00:00",
    ]


def test_claude_usage_reads_mixed_case_lines() -> None:
    """A capitalized line kind and reset word still give the right window and reset time."""
    text = (
        "Current Session: 5% used · Resets 9am (UTC)\nCURRENT WEEK (All Models): 1% used · RESETS Dec 17 at 3pm (UTC)"
    )
    parsed = cli_quota.parse_claude_usage(text, now=CLAUDE_NOW)
    assert parsed["windows"] == [
        {"window": "5h", "used_percent": 5.0, "resets_at": "2026-12-15T09:00:00+00:00"},
        {"window": "7d", "used_percent": 1.0, "resets_at": "2026-12-17T15:00:00+00:00"},
    ]


@pytest.mark.parametrize(
    "reset",
    ["resets soon", "resets Dec 17 at 10am (Mars/Olympus_Mons)", "resets Smarch 40 at 10am (UTC)", ""],
)
def test_claude_usage_unknown_reset_keeps_the_percent(reset: str) -> None:
    """A reset time of another shape gives no reset time, never an error."""
    parsed = cli_quota.parse_claude_usage(f"Current week (all models): 40% used · {reset}", now=CLAUDE_NOW)
    assert parsed["windows"] == [{"window": "7d", "used_percent": 40.0, "resets_at": None}]


@pytest.mark.parametrize(
    "text",
    [
        "Not logged in · Please run /login\n",
        "Invalid API key · Please run /login\n",
    ],
)
def test_signed_out_claude_usage_asks_to_reconnect(text: str) -> None:
    """A signed-out Claude Code prints a sign-in hint and no usage line."""
    assert cli_quota.parse_claude_usage(text) == {"status": "reconnect", "windows": [], "models": []}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "/usage is only available for subscription plans.\n",
        "Current week: lots used\n",
        "\x00\xff garbage \u202e\n" * 50,
        "Current week (all models: 50% used\n",
    ],
)
def test_claude_usage_of_another_format_is_unknown(text: str) -> None:
    """Output this parser does not know gives ``unknown`` and never raises."""
    assert cli_quota.parse_claude_usage(text)["status"] == "unknown"


def test_claude_reads_usage_with_the_local_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The read runs ``claude -p /usage`` and names the account from Claude Code's config file."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"emailAddress": "user@example.com", "planDisplayName": "Max"}}),
        encoding="utf-8",
    )
    quota = cli_quota.read_claude_quota(_fake_claude(tmp_path, CLAUDE_USAGE_OUTPUT))
    assert quota["status"] == "ok"
    assert [item["window"] for item in quota["windows"]] == ["5h", "7d"]
    assert quota["models"][0]["name"] == "Fable"
    assert quota["account"] == {"email": "user@example.com", "plan": "Max"}
    assert (tmp_path / "claude.log").read_text(encoding="utf-8").startswith("-p /usage --no-session-persistence")


def test_claude_read_is_reconnect_unknown_or_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out CLI asks to reconnect, odd output is unknown, and a missing CLI is unavailable."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    signed_out = cli_quota.read_claude_quota(_fake_claude(tmp_path, "Not logged in · Please run /login\n", 1))
    assert signed_out == {"status": "reconnect", "windows": [], "account": None, **EMPTY}
    assert cli_quota.read_claude_quota(_fake_claude(tmp_path, "something new\n"))["status"] == "unknown"
    missing = Settings(claude_bin=str(tmp_path / "no-such-claude"))
    assert cli_quota.read_claude_quota(missing)["status"] == "unavailable"


def test_claude_account_ignores_a_broken_config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A config file that is not JSON gives no account."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / ".claude.json").write_text("not json", encoding="utf-8")
    assert cli_quota.claude_account() is None


def test_an_unknown_read_keeps_the_last_good_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude read in a format the parser does not know shows the last good quota."""
    monkeypatch.setattr(cli_quota, "_CLAUDE_CACHE_SECONDS", 0.0)
    good = {"status": "ok", "windows": [{"window": "7d", "used_percent": 10.0, "resets_at": None}], "models": []}
    cli_quota._cached_quota("claude", lambda: good)
    assert cli_quota._cached_quota("claude", lambda: {"status": "unknown", "windows": []}) == good


def test_claude_quota_is_cached_longer_than_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude read starts a full Claude Code process, so it stays cached past the 30 s period."""
    now = [1_000.0]
    monkeypatch.setattr(cli_quota.time, "monotonic", lambda: now[0])
    calls: list[str] = []
    cli_quota._cached_quota("claude", lambda: calls.append("claude") or {"status": "ok", "windows": []})
    cli_quota._cached_quota("codex", lambda: calls.append("codex") or {"status": "ok", "windows": []})
    now[0] += cli_quota._CACHE_SECONDS + 1
    cli_quota._cached_quota("claude", lambda: calls.append("claude") or {"status": "ok", "windows": []})
    cli_quota._cached_quota("codex", lambda: calls.append("codex") or {"status": "ok", "windows": []})
    assert calls == ["claude", "codex", "codex"]


@pytest.mark.parametrize("cli", ["claude", "antigravity"])
def test_cli_reset_is_unsupported_without_a_codex_call(cli: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only Codex has a reset; the other CLIs answer ``unsupported`` and start nothing."""
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _s: pytest.fail("codex ran"))
    assert cli_quota.use_cli_reset(cli, Settings()) == "unsupported"


@pytest.mark.parametrize(("outcome", "ends_cap"), [("reset", True), ("alreadyRedeemed", True), ("noCredit", False)])
def test_codex_cli_reset_ends_the_saved_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, ends_cap: bool
) -> None:
    """A Codex reset that refilled the limits ends the saved cap, so the host proposer runs again."""
    settings = Settings(local_state_dir=str(tmp_path))
    cli_quota.write_cli_limit(settings, "codex", datetime(2030, 1, 1, tzinfo=UTC), "capped")
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _s: outcome)
    assert cli_quota.use_cli_reset("codex", settings) == outcome
    reset_at = datetime.fromisoformat(cli_quota.read_cli_limits(settings)["codex"]["reset_at"])
    assert (reset_at < datetime(2030, 1, 1, tzinfo=UTC)) is ends_cap
