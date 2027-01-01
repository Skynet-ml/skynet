"""Tests for the local CLI subscription percent readers, with a fake helper VM read."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from ...config import Settings
from ...config import settings as app_settings
from ...sandbox import sync_bridge
from ...sandbox.environment import ExecResult
from .. import cli_accounts, cli_login_folders, cli_quota, cli_settings
from ..cli_catalog import CliProvider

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


class FakeRead:
    """Stand in for ``read_with_login``: record each read and answer it from a handler."""

    def __init__(self, handler: Callable[[str, str, dict[str, str]], ExecResult | None]) -> None:
        """Keep the handler.

        Args:
            handler: Gets the CLI, the command and the extra environment, and gives the VM's result.
        """
        self.handler = handler
        self.calls: list[tuple[str, str, float, dict[str, str]]] = []

    def __call__(
        self, cli: str, settings: Settings, command: str, *, seconds: float, env: dict[str, str] | None = None
    ) -> ExecResult | None:
        """Record the read and answer it.

        Args:
            cli: The vendor CLI.
            settings: The settings.
            command: The shell command.
            seconds: The time limit.
            env: The extra environment.

        Returns:
            The handler's result.
        """
        self.calls.append((cli, command, seconds, dict(env or {})))
        return self.handler(cli, command, dict(env or {}))


def _rpc(env: dict[str, str]) -> list[dict[str, Any]]:
    """Read the JSON-RPC messages that the codex read sends.

    Args:
        env: The read's extra environment.

    Returns:
        The messages, in order.
    """
    return [json.loads(line) for line in env["SKYNET_CODEX_RPC"].splitlines()]


def _fake_codex(
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, Any] | None,
    account: dict[str, Any] | None = None,
    *,
    limits_error: str | None = None,
) -> FakeRead:
    """Answer the codex read like ``codex app-server`` that answers the rate-limit read.

    Args:
        monkeypatch: The pytest monkeypatch.
        answer: The ``result`` of request 2, or ``None`` for a codex that gives no answer.
        account: The ``result`` of the account read (request 3), or ``None``
            to answer it with an error like an older codex. It comes after
            the rate-limit answer, as a real codex may send them.
        limits_error: When set, request 2 gets an error with this message
            in place of ``answer``.

    Returns:
        The fake read.
    """

    def handler(_cli: str, _command: str, env: dict[str, str]) -> ExecResult:
        """Answer the requests in the read's environment."""
        assert [message.get("id") for message in _rpc(env)][:2] == [1, None]
        if answer is None:
            return ExecResult(exit_code=1, stdout=json.dumps({"id": 1, "result": {}}) + "\n")
        late = (
            {"id": 3, "result": account}
            if account is not None
            else {"id": 3, "error": {"code": -32601, "message": "unknown method"}}
        )
        reply = (
            {"id": 2, "error": {"code": -32600, "message": limits_error}}
            if limits_error
            else {"id": 2, "result": answer}
        )
        lines = [json.dumps({"id": 1, "result": {}}), "not json", json.dumps(reply), json.dumps(late)]
        return ExecResult(exit_code=124, stdout="\n".join(lines) + "\n")

    fake = FakeRead(handler)
    monkeypatch.setattr(cli_quota, "read_with_login", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_host_codex(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own signed-in ``codex`` out of every read."""
    monkeypatch.setattr(cli_quota, "find_codex", lambda: None)


def _host_codex(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, account: dict[str, Any], limits: dict[str, Any]
) -> None:
    """Put a fake host ``codex`` in place that answers the account and rate-limit reads.

    Args:
        monkeypatch: Replaces the binary lookup.
        tmp_path: Holds the fake binary.
        account: The ``result`` of request 3.
        limits: The answer to request 2, without its id.
    """
    lines = [
        json.dumps({"id": 1, "result": {}}),
        json.dumps({"id": 2, **limits}),
        json.dumps({"id": 3, "result": account}),
    ]
    binary = tmp_path / "codex"
    # Like the real app server, it keeps running after its answers.
    body = "".join(f"printf '%s\\n' '{line}'\n" for line in lines)
    binary.write_text(f"#!/bin/sh\n{body}exec sleep 30\n")
    binary.chmod(0o755)
    monkeypatch.setattr(cli_quota, "find_codex", lambda: str(binary))


def test_a_signed_in_host_codex_shows_its_usage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With the login folder signed out, the usage and account come from the user's own codex, without a reset."""
    _fake_codex(monkeypatch, {}, {"account": None, "requiresOpenaiAuth": True})
    _host_codex(
        monkeypatch,
        tmp_path,
        {"account": {"email": "user@example.com", "planType": "pro"}},
        {"result": {"rateLimits": CODEX_LIMITS}},
    )
    started = time.monotonic()
    quota = cli_quota.read_codex_quota(Settings())
    assert time.monotonic() - started < cli_quota._TIMEOUT_SECONDS
    assert quota["status"] == "ok"
    assert quota["host"] is True
    assert quota["credits"] is None
    assert len(quota["windows"]) == 2
    assert quota["account"]["email"] == "user@example.com"


def test_a_signed_out_host_codex_still_asks_to_reconnect(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With neither sign-in, the usage tab asks to connect Codex."""
    _fake_codex(monkeypatch, {}, {"account": None, "requiresOpenaiAuth": True})
    _host_codex(
        monkeypatch,
        tmp_path,
        {"account": None, "requiresOpenaiAuth": True},
        {"error": {"message": "codex account authentication required to read rate limits"}},
    )
    assert cli_quota.read_codex_quota(Settings())["status"] == "reconnect"


def test_codex_reads_both_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app server's primary and secondary windows map to 5h and 7d."""
    fake = _fake_codex(monkeypatch, {"rateLimits": CODEX_LIMITS})
    quota = cli_quota.read_codex_quota(Settings())
    assert quota == {
        "status": "ok",
        "windows": [
            {"window": "5h", "used_percent": 41.0, "resets_at": "2030-01-01T00:00:00+00:00"},
            {"window": "7d", "used_percent": 7.5, "resets_at": None},
        ],
        "account": None,
        **EMPTY,
    }
    [(cli, command, _seconds, env)] = fake.calls
    assert cli == "codex"
    assert "codex app-server" in command
    assert [message.get("method") for message in _rpc(env)] == [
        "initialize",
        "initialized",
        "account/read",
        "account/rateLimits/read",
    ]


def test_codex_read_ends_once_codex_answers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The real read command closes codex's input once each request has an answer, not at the time limit."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # A codex that answers each request at once, then waits for end of input like the real app server.
    (bin_dir / "codex").write_text(
        "#!/bin/sh\n"
        "while IFS= read -r line; do\n"
        "  id=$(printf '%s' \"$line\" | sed -n 's/.*\"id\": *\\([0-9]*\\).*/\\1/p')\n"
        '  [ -n "$id" ] && printf \'{"id":%s,"result":{}}\\n\' "$id"\n'
        "done\n"
    )
    (bin_dir / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    for tool in ("codex", "timeout"):
        (bin_dir / tool).chmod(0o755)

    def run(_cli: str, _settings: Settings, command: str, *, seconds: float, env: dict[str, str]) -> ExecResult:
        """Run the read command in a local shell with the fake codex."""
        path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        done = subprocess.run(
            ["sh", "-c", command],
            check=False,
            capture_output=True,
            text=True,
            timeout=seconds,
            env={**env, "PATH": path},
        )
        return ExecResult(exit_code=done.returncode, stdout=done.stdout)

    monkeypatch.setattr(cli_quota, "read_with_login", run)
    started = time.monotonic()
    answers = cli_quota._codex_requests(
        Settings(), [{"id": 3, "method": "account/read"}, {"id": 2, "method": "account/rateLimits/read"}]
    )
    assert time.monotonic() - started < cli_quota._TIMEOUT_SECONDS / 2
    assert sorted(answers) == [2, 3]


def test_codex_without_an_answer_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A codex that exits, or a read that cannot run, gives ``unavailable``."""
    _fake_codex(monkeypatch, None)
    assert cli_quota.read_codex_quota(Settings())["status"] == "unavailable"
    monkeypatch.setattr(cli_quota, "read_with_login", FakeRead(lambda *_: None))
    assert cli_quota.read_codex_quota(Settings()) == {"status": "unavailable", "windows": [], "account": None, **EMPTY}


def test_signed_out_codex_asks_to_reconnect_and_drops_the_last_good_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Codex with no account gives ``reconnect``, and the panel stops showing its old good quota."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    cli_quota._cached_quota("codex", lambda: _good_quota("2030-01-01T00:00:00+00:00"))
    assert "codex" in cli_quota._last_good
    _fake_codex(monkeypatch, {}, {"account": None, "requiresOpenaiAuth": True})
    quota = cli_quota._cached_quota("codex", lambda: cli_quota.read_codex_quota(Settings()))
    assert quota["status"] == "reconnect"
    assert "codex" not in cli_quota._last_good


def test_codex_with_an_api_key_sign_in_is_unavailable_not_signed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """An API-key sign-in has no ChatGPT rate limits, and that is no reason to ask for a new sign-in."""
    _fake_codex(
        monkeypatch,
        {},
        {"account": {"type": "apiKey"}, "requiresOpenaiAuth": False},
        limits_error="chatgpt authentication required to read rate limits",
    )
    assert cli_quota.read_codex_quota(Settings())["status"] == "unavailable"


def test_codex_rate_limit_sign_in_error_asks_to_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exact signed-out text from the rate-limit read gives ``reconnect``, also when the account read fails."""
    _fake_codex(monkeypatch, {}, limits_error="codex account authentication required to read rate limits")
    assert cli_quota.read_codex_quota(Settings())["status"] == "reconnect"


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


def test_a_good_quota_stays_with_no_age_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed read keeps the good numbers for as long as their reset times are ahead."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    now = [1_000.0]
    monkeypatch.setattr(cli_quota.time, "monotonic", lambda: now[0])
    good = _good_quota("2999-01-01T00:00:00+00:00")
    cli_quota._cached_quota("claude", lambda: good)
    now[0] += 7 * 24 * 3600
    assert cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []}) == good


def test_a_failed_read_drops_only_the_limits_that_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 5-hour window ended, so its number is wrong, but the week's number is still true."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    week = {"window": "7d", "used_percent": 55.0, "resets_at": "2999-01-01T00:00:00+00:00"}
    good = _good_quota("2020-01-01T00:00:00+00:00")
    good["windows"].append(week)
    cli_quota._cached_quota("claude", lambda: good)
    later = cli_quota._cached_quota("claude", lambda: {"status": "unavailable", "windows": []})
    assert (later["status"], later["windows"]) == ("ok", [week])


def test_a_failed_read_of_another_account_drops_the_old_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user can change the Mac's sign-in outside Skynet, so the old account's numbers must go."""
    monkeypatch.setattr(cli_quota, "_CACHE_SECONDS", 0.0)
    old = {"account": {"email": "old@example.com", "plan": None}}
    new = {"account": {"email": "new@example.com", "plan": None}}
    cli_quota._cached_quota("claude", lambda: {**_good_quota(None), **old})
    failed = {"status": "unavailable", "windows": [], "models": []}
    assert cli_quota._cached_quota("claude", lambda: {**failed, **old})["status"] == "ok"
    assert cli_quota._cached_quota("claude", lambda: {**failed, **new})["status"] == "unavailable"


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


def test_a_reset_time_with_no_time_zone_does_not_break_the_check() -> None:
    """A reset time with no time zone counts as not passed, so it does not raise."""
    quota = {"status": "ok", "windows": [{"window": "5h", "used_percent": 1.0, "resets_at": "2020-01-01T00:00:00"}]}
    assert cli_quota._without_passed(quota) is quota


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
    first = threading.Thread(target=lambda: results.append(cli_quota.read_cli_quotas(Settings(), wait_seconds=5)))
    first.start()
    started.wait(timeout=5)
    results.append(cli_quota.read_cli_quotas(Settings(), wait_seconds=5))
    first.join(timeout=5)
    assert len(results) == 2
    assert results[0] == results[1]
    assert sorted(calls) == ["antigravity", "claude", "codex"]


def test_slow_read_answers_loading_at_once_then_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that runs past the wait gives ``loading`` at once, and a later request its answer."""
    release = threading.Event()
    calls: list[str] = []

    def held() -> dict[str, Any]:
        """Count the read, and hold it until the test releases it."""
        calls.append("claude")
        release.wait(timeout=5)
        return {"status": "ok", "windows": []}

    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda _s: held())
    monkeypatch.setattr(cli_quota, "read_codex_quota", lambda _s: {"status": "reconnect", "windows": []})
    monkeypatch.setattr(cli_quota, "read_antigravity_quota", lambda _s: {"status": "reconnect", "windows": []})
    started = time.monotonic()
    first = cli_quota.read_cli_quotas(Settings(), wait_seconds=0.05)
    second = cli_quota.read_cli_quotas(Settings(), wait_seconds=0.05)
    assert time.monotonic() - started < 1
    assert first["claude"]["status"] == "loading"
    assert first["claude"]["refreshing"] is True
    assert second["claude"]["status"] == "loading"
    assert first["codex"] == {"status": "reconnect", "windows": []}
    release.set()
    cli_quota._reads["claude"].result(timeout=5)
    assert cli_quota.read_cli_quotas(Settings(), wait_seconds=0.05)["claude"] == {"status": "ok", "windows": []}
    assert calls == ["claude"]


def test_expired_quota_shows_while_the_new_read_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired cached quota answers at once, marked ``refreshing``, while its new read runs."""
    release = threading.Event()
    old = {"status": "ok", "windows": [], "account": {"email": None}}
    with cli_quota._cache_lock:
        cli_quota._cache["claude"] = (time.monotonic() - cli_quota._CACHE_SECONDS - 1, old)
    monkeypatch.setattr(cli_quota, "read_claude_quota", lambda _s: (release.wait(timeout=5), old)[1])
    monkeypatch.setattr(cli_quota, "read_codex_quota", lambda _s: {"status": "reconnect", "windows": []})
    monkeypatch.setattr(cli_quota, "read_antigravity_quota", lambda _s: {"status": "reconnect", "windows": []})
    try:
        assert cli_quota.read_cli_quotas(Settings(), wait_seconds=0.05)["claude"] == {**old, "refreshing": True}
    finally:
        release.set()
        cli_quota._reads["claude"].result(timeout=5)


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


def test_codex_names_the_signed_in_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """The account read gives the email and plan; an older codex gives no account."""
    account = {"account": {"type": "chatgpt", "email": "user@example.com", "planType": "pro"}}
    _fake_codex(monkeypatch, {"rateLimits": CODEX_LIMITS}, account)
    quota = cli_quota.read_codex_quota(Settings())
    assert quota["account"] == {"email": "user@example.com", "plan": "Pro"}
    assert quota["status"] == "ok"
    _fake_codex(monkeypatch, {"rateLimits": CODEX_LIMITS})
    assert cli_quota.read_codex_quota(Settings())["account"] is None


def test_codex_shows_its_resets_but_no_model_limits_or_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in T3 Code, the limits of one model and the credit balance stay out; the resets stay."""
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
    _fake_codex(monkeypatch, answer)
    quota = cli_quota.read_codex_quota(Settings())
    assert quota["models"] == []
    assert quota["credits"] == {"resets_available": 2, "resets_expire_at": "2030-01-01T00:00:00+00:00"}
    assert "products" not in quota


def _fake_codex_reset(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Answer the codex read like ``codex app-server`` that answers the reset request, and log the requests.

    Args:
        monkeypatch: The pytest monkeypatch.
        answer: The whole answer to request 2 (``result`` or ``error``), or
            ``None`` for a codex that gives no answer.

    Returns:
        The log of requests it got.
    """
    log: list[dict[str, Any]] = []

    def handler(_cli: str, _command: str, env: dict[str, str]) -> ExecResult:
        """Log the requests and answer the reset."""
        log.extend(_rpc(env))
        lines = [json.dumps({"id": 1, "result": {}})]
        if answer is not None:
            lines.append(json.dumps({"id": 2, **answer}))
        return ExecResult(exit_code=124, stdout="\n".join(lines) + "\n")

    monkeypatch.setattr(cli_quota, "read_with_login", FakeRead(handler))
    return log


@pytest.mark.parametrize("outcome", ["reset", "nothingToReset", "noCredit", "alreadyRedeemed"])
def test_codex_reset_sends_one_consume_request(monkeypatch: pytest.MonkeyPatch, outcome: str) -> None:
    """The reset sends the consume method with a new idempotency key and gives Codex's outcome."""
    log = _fake_codex_reset(monkeypatch, {"result": {"outcome": outcome}})
    assert cli_quota.use_codex_reset(Settings()) == outcome
    consume = [request for request in log if request.get("id") == 2]
    assert len(consume) == 1
    assert consume[0]["method"] == "account/rateLimitResetCredit/consume"
    assert len(consume[0]["params"]["idempotencyKey"]) == 36
    assert "creditId" not in consume[0]["params"]


@pytest.mark.parametrize(
    "answer",
    [None, {"error": {"code": -32601, "message": "unknown method"}}, {"result": {"outcome": "surprise"}}],
)
def test_codex_reset_gives_error_without_a_clear_answer(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None
) -> None:
    """No answer, an error from an older codex or an unknown outcome all give ``error``."""
    _fake_codex_reset(monkeypatch, answer)
    assert cli_quota.use_codex_reset(Settings()) == "error"


@pytest.mark.parametrize("outcome", ["reset", "nothingToReset", "noCredit", "alreadyRedeemed", "surprise"])
def test_only_a_codex_reset_that_worked_clears_the_saved_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str
) -> None:
    """The reset is for the first account; the limit of an added account stays.

    Args:
        monkeypatch: The patcher.
        tmp_path: Holds the state folder.
        outcome: What Codex answers.
    """
    monkeypatch.setattr(app_settings, "local_state_dir", str(tmp_path))
    work = cli_accounts.add("codex-cli").id
    for account in (cli_accounts.FIRST, work):
        cli_accounts.mark_limited("codex-cli", account, None)
    _fake_codex_reset(monkeypatch, {"result": {"outcome": outcome}})
    cli_quota.use_cli_reset("codex", Settings())
    assert [row.limited for row in cli_accounts.accounts("codex-cli")] == [outcome != "reset", True]


def test_codex_reset_keeps_its_key_until_codex_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A try after no clear answer is the same request; a try after an answer is a new one."""
    keys: list[str] = []
    for answer in (None, {"result": {"outcome": "reset"}}, {"result": {"outcome": "reset"}}):
        log = _fake_codex_reset(monkeypatch, answer)
        cli_quota.use_codex_reset(Settings())
        keys += [request["params"]["idempotencyKey"] for request in log if request.get("id") == 2]
    assert keys[0] == keys[1] != keys[2]


def test_codex_reset_drops_the_cached_codex_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a reset the next read asks Codex again, so the panel shows the refilled limits."""
    cli_quota._cache["codex"] = (time.monotonic(), {"status": "ok"})
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "ok"})
    _fake_codex_reset(monkeypatch, {"result": {"outcome": "reset"}})
    cli_quota.use_codex_reset(Settings())
    assert "codex" not in cli_quota._cache
    assert "claude" in cli_quota._cache


def _agy_usage(*groups: dict[str, Any]) -> str:
    """Write the answer of ``agy usage --json``.

    Args:
        groups: The model groups.

    Returns:
        agy's stdout.
    """
    return json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}) + "\n"


def _agy_bucket(bucket_id: str, window: str, left: Any, reset: str | None = None, name: str = "") -> dict[str, Any]:
    """Write one bucket of a model group.

    Args:
        bucket_id: The bucket's id.
        window: agy's window name.
        left: The fraction left.
        reset: The reset time.
        name: The bucket's shown name.

    Returns:
        The bucket.
    """
    return {"id": bucket_id, "name": name, "window": window, "remaining_fraction": left, "reset_time": reset}


# A reset at the Unix epoch means the window has no reset time.
AGY_USAGE = _agy_usage(
    {
        "name": "Gemini Models",
        "buckets": [
            _agy_bucket("gemini-weekly", "weekly", 0.59, "2026-12-09T04:56:36Z"),
            _agy_bucket("gemini-5h", "5h", 0.98, "2026-12-06T01:37:58Z"),
        ],
    },
    {
        "name": "Claude and GPT models",
        "buckets": [
            _agy_bucket("3p-weekly", "weekly", 0.5, "2026-12-06T06:01:00Z"),
            _agy_bucket("3p-5h", "5h", 1.0, "1970-01-01T00:00:00Z"),
        ],
    },
)


AgyState = Literal["ok", "sign_in", "update", "failed"]


def _fake_agy(
    monkeypatch: pytest.MonkeyPatch, output: str, state: AgyState = "ok", *, email: str | None = None
) -> list[Path]:
    """Answer the agy read with a fixed result.

    Args:
        monkeypatch: The pytest monkeypatch.
        output: What agy prints on stdout.
        state: The state of the read.
        email: The account that the read names.

    Returns:
        The state folder of each read, filled as reads happen.
    """
    calls: list[Path] = []

    def read_usage(state_dir: Path) -> cli_quota.antigravity_usage.AntigravityUsage:
        """Note the call and answer it.

        Args:
            state_dir: The local state folder.

        Returns:
            The fixed result.
        """
        calls.append(state_dir)
        return cli_quota.antigravity_usage.AntigravityUsage(state, output, email)

    monkeypatch.setattr(cli_quota.antigravity_usage, "read_usage", read_usage)
    return calls


def _agy_rows(entries: list[dict[str, Any]], key: str) -> list[tuple[str, float]]:
    """List the name and the rounded use of each limit.

    Args:
        entries: The limits.
        key: The field with the name.

    Returns:
        The pairs.
    """
    return [(entry[key], round(entry["used_percent"], 3)) for entry in entries]


def test_antigravity_usage_gives_windows_and_a_row_for_each_other_limit() -> None:
    """Read the Gemini windows, and each Claude and GPT window as its own row, the session first."""
    parsed = cli_quota.parse_antigravity_usage(AGY_USAGE)
    assert parsed is not None
    assert _agy_rows(parsed["windows"], "window") == [("5h", 2.0), ("7d", 41.0)]
    assert [entry["resets_at"] is not None for entry in parsed["windows"]] == [True, True]
    assert _agy_rows(parsed["models"], "name") == [("Claude and GPT session", 0.0), ("Claude and GPT weekly", 50.0)]
    assert [entry["resets_at"] is not None for entry in parsed["models"]] == [False, True]


def test_antigravity_names_a_group_without_a_name_by_its_bucket() -> None:
    """The bucket id tells the family, and a window that is not known keeps agy's own name."""
    parsed = cli_quota.parse_antigravity_usage(
        _agy_usage(
            {
                "buckets": [
                    _agy_bucket("new-1", "daily", 0.9, name="Daily Limit"),
                    _agy_bucket("new-2", "daily", 0.8),
                    _agy_bucket("3p-5h", "5h", 0.7),
                    _agy_bucket("gemini-5h", "5h", 0.6),
                    _agy_bucket("gemini-weekly", "weekly", None),
                ]
            }
        )
    )
    assert parsed is not None
    assert _agy_rows(parsed["windows"], "window") == [("5h", 40.0)]
    assert _agy_rows(parsed["models"], "name") == [
        ("Claude and GPT session", 30.0),
        ("Antigravity Daily Limit", 10.0),
        ("Antigravity quota", 20.0),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Usage is not available for this plan.",
        json.dumps({"status": "ERROR", "command": {"name": "usage", "data": {"groups": []}}}),
        json.dumps({"status": "SUCCESS", "command": {"name": "models", "data": {"groups": []}}}),
        json.dumps({"status": "SUCCESS", "command": None}),
        _agy_usage(),
        _agy_usage({"name": "Gemini Models", "buckets": [_agy_bucket("gemini-5h", "5h", float("nan"))]}),
    ],
    ids=["empty", "prose", "error", "other_command", "no_command", "no_groups", "no_number"],
)
def test_antigravity_usage_without_a_limit_is_none(text: str) -> None:
    """An answer with no usable limit must not look like no use."""
    assert cli_quota.parse_antigravity_usage(text) is None


def test_antigravity_reads_the_quota_of_its_chat_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the usage of the chats' profile, and give the windows and the other limits."""
    calls = _fake_agy(monkeypatch, AGY_USAGE)
    quota = cli_quota.read_antigravity_quota(Settings(local_state_dir=str(tmp_path)))
    assert quota["status"] == "ok"
    assert [entry["window"] for entry in quota["windows"]] == ["5h", "7d"]
    assert [entry["name"] for entry in quota["models"]] == ["Claude and GPT session", "Claude and GPT weekly"]
    assert calls == [tmp_path]
    assert quota["account"] is None


def test_antigravity_managed_account_has_no_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Google does not report the limits of a managed account, so the read is good but has no rows."""
    text = "Please contact your administrator for usage details."
    _fake_agy(monkeypatch, _agy_usage({"name": "Gemini Models", "description": text, "buckets": []}))
    quota = cli_quota.read_antigravity_quota(Settings(local_state_dir=str(tmp_path)))
    assert (quota["status"], quota["windows"], quota["models"]) == ("ok", [], [])


@pytest.mark.parametrize(
    ("sign_in", "status"),
    [(None, "ok"), ("oauth-personal", "ok"), ("oauth-business", "ok"), ("api-key", "unavailable")],
)
def test_antigravity_reads_limits_only_for_a_google_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sign_in: str | None, status: str
) -> None:
    """An API key has no account limits, so agy does not run."""
    calls = _fake_agy(monkeypatch, AGY_USAGE)
    monkeypatch.setattr(cli_quota.cli_settings, "value_for", lambda *_args: sign_in)
    assert cli_quota.read_antigravity_quota(Settings(local_state_dir=str(tmp_path)))["status"] == status
    assert len(calls) == (status == "ok")


@pytest.mark.parametrize(
    ("usage", "status"), [(AGY_USAGE, "ok"), ("", "unavailable")], ids=["with_windows", "without_windows"]
)
def test_antigravity_gives_the_account_of_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, usage: str, status: str
) -> None:
    """Give the signed-in email, also when no plan use shows."""
    _fake_agy(monkeypatch, usage, email="user@example.test")
    quota = cli_quota.read_antigravity_quota(Settings(local_state_dir=str(tmp_path)))
    assert quota["status"] == status
    assert quota["account"] == {"email": "user@example.test", "plan": None}


@pytest.mark.parametrize(
    ("output", "state", "status"),
    [
        ("", "sign_in", "reconnect"),
        ("Usage is not available for this plan.\n", "ok", "unavailable"),
        ("", "failed", "unavailable"),
        ("", "update", "unknown"),
    ],
    ids=["signed_out", "no_rows", "failed", "too_old"],
)
def test_antigravity_without_windows_tells_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, state: AgyState, status: str
) -> None:
    """Ask to reconnect when agy needs a sign-in, and tell an old agy from a failed one."""
    _fake_agy(monkeypatch, output, state)
    assert cli_quota.read_antigravity_quota(Settings(local_state_dir=str(tmp_path)))["status"] == status


def test_antigravity_without_a_state_folder_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backend with no local state has no chat sign-in, so nothing runs."""
    calls = _fake_agy(monkeypatch, AGY_USAGE)
    assert cli_quota.read_antigravity_quota(Settings(local_state_dir=""))["status"] == "unavailable"
    assert calls == []


# The event that the one-word Haiku call prints, with synthetic values.
CLAUDE_USAGE_OUTPUT = json.dumps(
    {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "allowed",
            "unifiedWindows": {
                "five_hour": {"utilization": 0.12, "resetsAt": 1797519600},
                "seven_day": {"utilization": 0.73, "resetsAt": 1797519600},
                "seven_day_fable": {"utilization": 0.18, "resetsAt": 1797519600},
            },
        },
    }
)


def _fake_claude(monkeypatch: pytest.MonkeyPatch, output: str, exit_code: int = 0) -> FakeRead:
    """Answer the Claude read with fixed output.

    Args:
        monkeypatch: The pytest monkeypatch.
        output: What Claude Code prints on stdout.
        exit_code: Claude Code's exit code.

    Returns:
        The fake read.
    """
    fake = FakeRead(lambda *_: ExecResult(exit_code=exit_code, stdout=output))
    monkeypatch.setattr(cli_quota, "read_with_login", fake)
    return fake


def test_claude_setup_token_output_gives_windows_from_the_rate_limit_event() -> None:
    """A setup-token ``/usage`` prints a cost summary; the plan windows come from the call after it."""
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "rejected",
            "unifiedWindows": {
                "seven_day": {"utilization": 1, "resetsAt": 1797519600},
                "five_hour": {"utilization": 0.18, "resetsAt": 1797519600},
                "seven_day_opus": {"utilization": 0.4, "resetsAt": 1797519600},
            },
        },
    }
    text = "Estimated cost: $0.0000\nTotal duration (API):  0s\n" + json.dumps(event) + "\n"
    parsed = cli_quota.parse_claude_usage(text)
    assert parsed["status"] == "ok"
    assert [(w["window"], w["used_percent"]) for w in parsed["windows"]] == [("5h", 18.0), ("7d", 100.0)]
    assert [(m["name"], m["used_percent"]) for m in parsed["models"]] == [("Opus", 40.0)]


def _usage(**limits: Any) -> dict[str, Any]:
    """Build a ``get_usage`` answer of a sign-in with plan limits.

    Args:
        **limits: The ``rate_limits``.

    Returns:
        The answer's ``response``.
    """
    return {"rate_limits_available": True, "rate_limits": limits}


def test_claude_get_usage_gives_the_windows_the_model_limits_and_the_spend() -> None:
    """The percents need no scaling, and each kind of limit has its own row."""
    quota = cli_quota.parse_claude_limits(
        _usage(
            five_hour={"utilization": 52, "resets_at": "2030-01-01T05:00:00Z"},
            seven_day={"utilization": 130.5, "resets_at": None},
            seven_day_opus={"utilization": 9},
            model_scoped=[{"display_name": "Fable", "utilization": 18, "resets_at": "2030-01-02T00:00:00Z"}, None],
            extra_usage={"is_enabled": True, "used_credits": 25, "monthly_limit": 100, "utilization": 99},
        )
    )
    assert quota["status"] == "ok"
    assert quota["windows"] == [
        {"window": "5h", "used_percent": 52.0, "resets_at": "2030-01-01T05:00:00+00:00"},
        {"window": "7d", "used_percent": 100.0, "resets_at": None},
    ]
    assert quota["models"] == [
        {"name": "Fable", "used_percent": 18.0, "resets_at": "2030-01-02T00:00:00+00:00"},
        {"name": cli_quota.MONTHLY_SPEND, "used_percent": 25.0, "resets_at": None},
    ]


@pytest.mark.parametrize(
    ("limits", "used"),
    [
        (
            {
                "spend": {
                    "enabled": True,
                    "used": {"amount_minor": 500, "currency": "USD", "exponent": 2},
                    "limit": {"amount_minor": 2000, "currency": "USD", "exponent": 2},
                }
            },
            25.0,
        ),
        (
            {
                "spend": {
                    "enabled": True,
                    "used": {"amount_minor": 500, "currency": "USD", "exponent": 2},
                    "limit": {"amount_minor": 2000, "currency": "EUR", "exponent": 2},
                },
                "extra_usage": {"is_enabled": True, "utilization": 40},
            },
            40.0,
        ),
        ({"extra_usage": {"is_enabled": False, "utilization": 40}}, None),
        ({"extra_usage": {"is_enabled": True, "utilization": None}}, None),
        ({}, None),
    ],
    ids=["spend", "other_currency", "off", "no_number", "none"],
)
def test_claude_monthly_spend(limits: dict[str, Any], used: float | None) -> None:
    """The spend row needs a limit in the same money, else the extra usage gives the percent."""
    models = cli_quota.parse_claude_limits(_usage(**limits))["models"]
    assert [item["used_percent"] for item in models] == ([] if used is None else [used])


@pytest.mark.parametrize(
    ("usage", "status"),
    [
        (None, "unavailable"),
        ({"rate_limits_available": True, "rate_limits": None}, "unavailable"),
        ({"rate_limits_available": False}, "ok"),
        ({"rate_limits_available": True, "rate_limits": {"five_hour": {"utilization": True}, "seven_day": 3}}, "ok"),
    ],
)
def test_claude_get_usage_with_no_numbers(usage: Any, status: str) -> None:
    """A failed plan read is ``unavailable``; a sign-in with no plan limits is ``ok`` with no rows."""
    quota = cli_quota.parse_claude_limits(usage)
    assert (quota["status"], quota["windows"], quota["models"]) == (status, [], [])


def test_a_chat_event_updates_the_claude_bars_at_once() -> None:
    """An event changes its own window, keeps a known reset time, and leaves the other windows."""
    reset = "2999-01-01T00:00:00+00:00"
    first = {**_good_quota(reset), "models": []}
    cli_quota._cached_quota("claude", lambda: first)
    cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "five_hour", "utilization": 0.5}, None)
    cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "seven_day", "utilization": 0.25}, None)
    cli_quota.note_claude_limit(
        cli_accounts.FIRST, {"rateLimitType": "seven_day_overage_included", "utilization": 0.1}, "Fable"
    )
    # These have no number, no known window, or no known model.
    cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "five_hour"}, None)
    cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "overage", "utilization": 0.9}, None)
    cli_quota.note_claude_limit(
        cli_accounts.FIRST, {"rateLimitType": "seven_day_overage_included", "utilization": 0.9}, None
    )
    shown = cli_quota._cached_quota("claude", lambda: pytest.fail("read again"))
    assert shown["windows"] == [
        {"window": "5h", "used_percent": 50.0, "resets_at": reset},
        {"window": "7d", "used_percent": 25.0, "resets_at": None},
    ]
    assert [(item["name"], item["used_percent"]) for item in shown["models"]] == [("Fable", 10.0)]


def test_a_chat_usage_answer_updates_only_its_own_account() -> None:
    """The full answer of a chat goes to the bars of the account that the chat uses."""
    cli_quota._cached_quota("claude", lambda: _good_quota(None))
    cli_quota._cached_quota("claude-code@work", lambda: _good_quota(None))
    cli_quota.note_claude_usage("work", _usage(five_hour={"utilization": 80}))
    used = {
        cli: cli_quota._cached_quota(cli, lambda: pytest.fail("read again"))["windows"][0]["used_percent"]
        for cli in ("claude", "claude-code@work")
    }
    assert used == {"claude": 10.0, "claude-code@work": 80.0}


def test_a_chat_event_during_a_read_wins_over_that_read() -> None:
    """The read began before the event, so its number for that window is older."""

    def reader() -> dict[str, Any]:
        """Report a chat event while the read runs, then give the older number."""
        cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "five_hour", "utilization": 0.6}, None)
        return _good_quota(None)

    assert cli_quota._cached_quota("claude", reader)["windows"][0]["used_percent"] == 60.0


def test_a_sign_in_with_no_plan_limits_ignores_chat_events() -> None:
    """An API key has no plan windows, so an event adds none."""
    cli_quota._cached_quota("claude", lambda: cli_quota._quota("ok"))
    cli_quota.note_claude_limit(cli_accounts.FIRST, {"rateLimitType": "five_hour", "utilization": 0.6}, None)
    assert cli_quota._cached_quota("claude", lambda: pytest.fail("read again"))["windows"] == []


@pytest.mark.parametrize(("host", "shown"), [("unavailable", "unavailable"), ("reconnect", "ok")])
def test_an_unanswered_sign_in_check_reads_the_macs_own_claude_first(
    monkeypatch: pytest.MonkeyPatch, host: str, shown: str
) -> None:
    """Skynet's token can belong to another account, so only a clear sign-out of the Mac uses it."""
    monkeypatch.setattr(cli_quota, "mac_signed_in", lambda: False)
    monkeypatch.setattr(cli_quota, "sign_in_unanswered", lambda: True)
    monkeypatch.setattr(cli_quota, "_read_claude_host", lambda: cli_quota._quota(host))
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: None)
    _fake_claude(monkeypatch, CLAUDE_USAGE_OUTPUT)
    quota = cli_quota.read_claude_quota(Settings().model_copy(update={"local_mode": True}))
    assert quota["status"] == shown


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


def test_claude_reads_usage_with_one_haiku_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The read makes one Haiku call, with no ``/usage`` run first, and names the account from the config file."""
    config = json.dumps({"oauthAccount": {"emailAddress": "user@example.com", "planDisplayName": "Max"}})
    monkeypatch.setattr(
        cli_quota,
        "read_login_file",
        lambda cli, _settings, relative: config if (cli, relative) == ("claude", ".claude.json") else None,
    )
    fake = _fake_claude(monkeypatch, CLAUDE_USAGE_OUTPUT)
    quota = cli_quota.read_claude_quota(Settings())
    assert quota["status"] == "ok"
    assert [item["window"] for item in quota["windows"]] == ["5h", "7d"]
    assert quota["models"][0]["name"] == "Fable"
    assert quota["account"] == {"email": "user@example.com", "plan": "Max"}
    [(cli, command, _seconds, env)] = fake.calls
    assert (cli, env) == ("claude", {})
    assert command.count("claude -p") == 1
    assert "claude -p ok --model haiku" in command


def test_claude_read_is_reconnect_unknown_or_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A signed-out CLI asks to reconnect, odd output is unknown, and a read that cannot run is unavailable."""
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: None)
    _fake_claude(monkeypatch, "Not logged in · Please run /login\n", 1)
    signed_out = cli_quota.read_claude_quota(Settings())
    assert signed_out == {"status": "reconnect", "windows": [], "account": None, **EMPTY}
    _fake_claude(monkeypatch, "something new\n")
    assert cli_quota.read_claude_quota(Settings())["status"] == "unknown"
    monkeypatch.setattr(cli_quota, "read_with_login", FakeRead(lambda *_: None))
    assert cli_quota.read_claude_quota(Settings())["status"] == "unavailable"


def test_claude_with_no_token_asks_to_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude login folder with no setup-token gives ``reconnect``."""

    def no_token(*_args: Any, **_kwargs: Any) -> ExecResult:
        """Fail like a login folder with no token."""
        raise cli_login_folders.LoginFolderError("no token")

    monkeypatch.setattr(cli_quota, "read_with_login", no_token)
    assert cli_quota.read_claude_quota(Settings())["status"] == "reconnect"


def test_claude_account_ignores_a_broken_config_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A config file that is not JSON gives no account."""
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: "not json")
    assert cli_quota.claude_account(Settings()) is None


def test_an_unknown_read_keeps_the_last_good_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude read in a format the parser does not know shows the last good quota."""
    good = {"status": "ok", "windows": [{"window": "7d", "used_percent": 10.0, "resets_at": None}], "models": []}
    cli_quota._cached_quota("claude", lambda: good)
    assert cli_quota._cached_quota("claude", lambda: {"status": "unknown", "windows": []}) == good


def test_every_quota_is_cached_for_the_vm_period(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each read boots a helper VM, so no CLI is read again inside the cache period."""
    now = [1_000.0]
    monkeypatch.setattr(cli_quota.time, "monotonic", lambda: now[0])
    calls: list[str] = []
    for _ in range(2):
        for cli in ("claude", "codex"):
            cli_quota._cached_quota(cli, lambda cli=cli: calls.append(cli) or {"status": "ok", "windows": []})
        now[0] += cli_quota._CACHE_SECONDS - 1
    assert calls == ["claude", "codex"]
    assert cli_quota._CACHE_SECONDS >= 180.0


def test_a_login_change_clears_the_quota_cache() -> None:
    """A sign-in, sign-out or refresh in a login folder makes the next read ask the CLI again."""
    cli_quota._cache["codex"] = (time.monotonic(), {"status": "ok", "windows": []})
    cli_login_folders._login_changed()
    assert "codex" not in cli_quota._cache


@pytest.mark.parametrize(
    ("cli", "account", "outcome"),
    [("antigravity", cli_accounts.FIRST, "unsupported"), ("codex", "added", "noCredit")],
)
def test_cli_reset_starts_nothing_where_the_panel_offers_none(
    cli: str, account: str, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI without resets, and an added Codex account, start no Codex call."""
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _s: pytest.fail("codex ran"))
    assert cli_quota.use_cli_reset(cli, Settings(), account) == {"outcome": outcome}


class FakeVm:
    """Stand in for the Apple container environment of a helper VM: record the spec and each command."""

    instances: list[FakeVm] = []
    answer = ExecResult(exit_code=0, stdout=CLAUDE_USAGE_OUTPUT)

    def __init__(self, spec: Any, **_options: Any) -> None:
        """Keep the spec.

        Args:
            spec: The sandbox spec.
            **_options: The image and container CLI.
        """
        self.spec = spec
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.stopped = False
        FakeVm.instances.append(self)

    async def start(self) -> None:
        """Start the VM."""

    async def stop(self) -> None:
        """Stop the VM."""
        self.stopped = True

    async def exec(self, command: str, **options: Any) -> ExecResult:
        """Record the command and give the fixed answer.

        Args:
            command: The shell command.
            **options: ``cwd``, ``env``, ``timeout_sec`` and ``sudo``.

        Returns:
            The fixed answer.
        """
        self.commands.append((command, options))
        return FakeVm.answer


def _login_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: CliProvider) -> tuple[Settings, Path]:
    """Make Mac app settings whose login folder for ``cli`` has the CLI installed, and use the fake VM.

    Args:
        tmp_path: The test folder.
        monkeypatch: The pytest monkeypatch.
        cli: The vendor CLI.

    Returns:
        The settings and the master folder.
    """
    FakeVm.instances = []
    monkeypatch.setattr(cli_login_folders, "environment_factory", FakeVm)
    cli_login_folders._locks.clear()
    settings = Settings(
        local_state_dir=str(tmp_path / "state"),
        local_sandbox_provider="apple_container",
        local_sandbox_image="skynet-local-sandbox:test",
        container_bin="/fake/container",
    )
    home = cli_login_folders.master_dir(cli, settings)
    binary = home / ".local" / "bin" / cli_login_folders.VENDORS[cli].binary
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    return settings, home


def _wait_until(done: Callable[[], bool]) -> None:
    """Wait up to 30 s for a background step, such as a read's VM removal, to end.

    A read removes its VM in a background task after it returns, so a busy CI
    machine can run that task after the read's caller checks it (SKY-1351).

    Args:
        done: Return ``True`` once the step ended.
    """
    deadline = time.monotonic() + 30
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_claude_usage_runs_in_a_helper_vm_with_the_token_only_in_its_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Claude read mounts the master, reaches only the sign-in hosts, and never puts the token in a command."""
    settings, home = _login_folder(tmp_path, monkeypatch, "claude")
    token = "fake-setup-token-value"
    (home / cli_login_folders.CLAUDE_TOKEN_FILE).parent.mkdir(parents=True, exist_ok=True)
    (home / cli_login_folders.CLAUDE_TOKEN_FILE).write_text(token, encoding="utf-8")
    quota = cli_quota.read_claude_quota(settings)
    assert quota["status"] == "ok"
    [vm] = FakeVm.instances
    _wait_until(lambda: vm.stopped)
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["claude"].login_hosts
    assert [(mount.host_path, mount.guest_path) for mount in vm.spec.mounts] == [
        (str(home), cli_login_folders.GUEST_HOME)
    ]
    [(command, options)] = vm.commands
    assert token not in command
    assert options["env"] == {"CLAUDE_CODE_OAUTH_TOKEN": token}


def test_claude_with_no_token_file_starts_no_vm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Claude login folder with no token asks to reconnect and boots no helper VM."""
    settings, _home = _login_folder(tmp_path, monkeypatch, "claude")
    assert cli_quota.read_claude_quota(settings)["status"] == "reconnect"
    assert FakeVm.instances == []


def test_a_cli_outside_its_login_folder_is_unavailable_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no CLI in its login folder, the read boots no VM and runs no host CLI."""
    settings, _home = _login_folder(tmp_path, monkeypatch, "claude")
    assert cli_quota.read_codex_quota(settings)["status"] == "unavailable"
    assert cli_quota.read_antigravity_quota(settings)["status"] == "reconnect"
    assert cli_quota.read_codex_quota(Settings())["status"] == "unavailable"
    assert FakeVm.instances == []


def test_codex_read_sends_its_requests_on_stdin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The codex requests go in the command's environment, and the answers come back from its stdout."""
    settings, _home = _login_folder(tmp_path, monkeypatch, "codex")
    reply = {"id": 2, "result": {"rateLimits": CODEX_LIMITS}}
    monkeypatch.setattr(FakeVm, "answer", ExecResult(exit_code=124, stdout=json.dumps(reply) + "\n"))
    assert cli_quota.read_codex_quota(settings)["status"] == "ok"
    [vm] = FakeVm.instances
    assert vm.spec.allowed_hosts == cli_login_folders.VENDORS["codex"].login_hosts
    [(command, options)] = vm.commands
    assert "SKYNET_CODEX_RPC" in command
    assert "account/rateLimits/read" not in command
    assert "account/rateLimits/read" in options["env"]["SKYNET_CODEX_RPC"]


def test_a_read_while_a_sign_in_holds_the_lock_does_not_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sign-in can hold the vendor lock for minutes, so the usage read gives up at once."""
    settings, _home = _login_folder(tmp_path, monkeypatch, "codex")

    async def hold() -> None:
        """Take the vendor lock on the bridge loop and keep it."""
        await cli_login_folders._lock("codex").acquire()

    async def release() -> None:
        """Give the vendor lock back."""
        cli_login_folders._lock("codex").release()

    sync_bridge.run(hold)
    try:
        assert cli_quota.read_codex_quota(settings)["status"] == "unavailable"
    finally:
        sync_bridge.run(release)
    assert FakeVm.instances == []


@pytest.mark.parametrize(("local_mode", "found"), [(True, True), (False, False)], ids=["mac_app", "server"])
def test_claude_account_falls_back_to_the_mac_config_only_in_local_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, local_mode: bool, found: bool
) -> None:
    """Name the Mac's Claude Code account when the login folder names none, in local mode only."""
    (tmp_path / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "user@example.test", "planDisplayName": "Max"}}', encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: None)
    account = cli_quota.claude_account(Settings().model_copy(update={"local_mode": local_mode}))
    assert account == ({"email": "user@example.test", "plan": "Max"} if found else None)


def test_claude_account_reads_the_config_folder_that_the_user_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The file in HOME can name another account than the folder that the chats use."""
    for folder, email in ((tmp_path, "home@example.test"), (tmp_path / "set", "set@example.test")):
        folder.mkdir(exist_ok=True)
        (folder / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": email}}), encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "set"))
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: None)
    account = cli_quota.claude_account(Settings().model_copy(update={"local_mode": True}))
    assert account is not None
    assert account["email"] == "set@example.test"


def test_claude_account_does_not_name_the_mac_account_for_the_skynet_sign_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Mac's config file can name another account than the token signed in to Skynet."""
    (tmp_path / ".claude.json").write_text(
        '{"oauthAccount": {"emailAddress": "user@example.test", "planDisplayName": "Max"}}', encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli_quota, "read_login_file", lambda *_: None)
    monkeypatch.setattr(cli_quota, "uses_login_folder", lambda *_: True)
    assert cli_quota.claude_account(Settings().model_copy(update={"local_mode": True})) is None


def test_a_codex_launcher_that_never_answers_ends_at_the_time_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The npm ``codex`` is a launcher: its child holds stdout, so the time limit must end the child too.

    Args:
        monkeypatch: Shortens the time limit.
        tmp_path: Holds the fake launcher.
    """
    launcher = tmp_path / "codex"
    launcher.write_text("#!/bin/sh\n/bin/sleep 30\ntrue\n")
    launcher.chmod(0o755)
    monkeypatch.setattr(cli_quota, "_TIMEOUT_SECONDS", 0.5)
    started = time.monotonic()
    assert cli_quota._host_codex_requests(str(launcher), [{"id": 2, "method": "account/read"}]) == {}
    assert time.monotonic() - started < 10


def test_a_host_codex_of_another_account_wins_over_the_login_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Chats use the Mac's own codex, so its account shows and not the one signed in to Skynet."""
    _fake_codex(monkeypatch, {"rateLimits": CODEX_LIMITS}, {"account": {"email": "old@example.com"}})
    limits = {"primary": {"usedPercent": 63, "windowDurationMins": 300}}
    _host_codex(monkeypatch, tmp_path, {"account": {"email": "new@example.com"}}, {"result": {"rateLimits": limits}})
    quota = cli_quota.read_codex_quota(Settings())
    assert (quota["account"]["email"], quota["host"]) == ("new@example.com", True)
    assert [item["used_percent"] for item in quota["windows"]] == [63]


def test_the_same_codex_account_keeps_its_credits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With one account in both places, the login folder's read stays, because the reset button needs it."""
    account = {"account": {"email": "user@example.com", "planType": "plus"}}
    _fake_codex(monkeypatch, {"rateLimits": CODEX_LIMITS}, account)
    _host_codex(monkeypatch, tmp_path, account, {"result": {"rateLimits": CODEX_LIMITS}})
    quota = cli_quota.read_codex_quota(Settings())
    assert quota["status"] == "ok"
    assert "host" not in quota


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"rateLimits": {"primary": {"usedPercent": 55, "windowDurationMins": 43200}}}, [("month", 55)]),
        ({"rateLimits": {"planType": "free", "primary": {"usedPercent": 55}}}, [("month", 55)]),
        ({"rateLimits": {"planType": "plus", "primary": {"usedPercent": 55}}}, [("5h", 55)]),
        ({"rateLimits": {"secondary": {"usedPercent": 55}}}, [("7d", 55)]),
        (
            {
                "rateLimits": {"limitId": "small", "primary": {"usedPercent": 0, "windowDurationMins": 300}},
                "rateLimitsByLimitId": {
                    "codex": {"limitId": "codex", "primary": {"usedPercent": 55, "windowDurationMins": 300}}
                },
            },
            [("5h", 55)],
        ),
    ],
    ids=["monthly", "free_no_length", "plus_no_length", "weekly_no_length", "plan_snapshot"],
)
def test_codex_windows_of_every_plan_show(
    monkeypatch: pytest.MonkeyPatch, result: dict[str, Any], expected: list[tuple[str, float]]
) -> None:
    """A window with another length, or with none, still shows its use."""
    _fake_codex(monkeypatch, result)
    quota = cli_quota.read_codex_quota(Settings())
    assert quota["status"] == "ok"
    assert [(item["window"], item["used_percent"]) for item in quota["windows"]] == expected


def test_codex_monthly_credit_limit_is_its_own_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """The credit limit of a team member is not a plan window. A reset time of 0 means none."""
    own = {"individualLimit": {"remainingPercent": 30, "resetsAt": 0}}
    _fake_codex(monkeypatch, {"rateLimits": own})
    quota = cli_quota.read_codex_quota(Settings())
    assert (quota["status"], quota["windows"]) == ("ok", [])
    assert [(item["name"], item["used_percent"], item["resets_at"]) for item in quota["models"]] == [
        ("Monthly credit limit", 70, None)
    ]


def test_the_limit_of_one_codex_model_is_not_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """An answer with only a model's own limit gives no plan window."""
    _fake_codex(
        monkeypatch, {"rateLimits": {"limitId": "small", "primary": {"usedPercent": 90, "windowDurationMins": 300}}}
    )
    assert cli_quota.read_codex_quota(Settings())["windows"] == []


@pytest.mark.parametrize("percent", [None, "55", True, float("nan"), float("inf")])
def test_a_limit_without_a_finite_number_gives_no_window(percent: Any) -> None:
    """A value that is no number must not show as a use."""
    assert cli_quota._window("5h", percent, None) is None


def _codex_five_hours(used: float) -> dict[str, Any]:
    """Write a live Codex snapshot with only the five-hour limit.

    Args:
        used: The used percent.

    Returns:
        The snapshot.
    """
    return {"limitId": "codex", "primary": {"usedPercent": used, "windowDurationMins": 300}}


def test_a_live_codex_snapshot_merges_into_the_one_before() -> None:
    """A partial snapshot keeps the other limits, and a model's own limit changes nothing."""
    first = cli_quota.merge_codex_limits(None, {**CODEX_LIMITS, "limitId": "codex"})
    assert first is not None
    merged = cli_quota.merge_codex_limits(first, _codex_five_hours(60))
    assert merged is not None
    assert merged["primary"]["usedPercent"] == 60
    assert merged["secondary"] == CODEX_LIMITS["secondary"]
    assert cli_quota.merge_codex_limits(merged, {**_codex_five_hours(99), "limitId": "small"}) is merged


def test_a_codex_chat_updates_the_bars_of_its_own_account() -> None:
    """Only the limit that changed replaces the number of the last read."""
    for key in ("codex", "codex-cli@work"):
        cli_quota._cached_quota(key, lambda: _good_quota(None))
    before = {**_codex_five_hours(20), "secondary": {"usedPercent": 90, "windowDurationMins": 10080}}
    after = cli_quota.merge_codex_limits(before, _codex_five_hours(60))
    assert after is not None
    cli_quota.note_codex_limits("work", after, before)
    windows = {
        key: {item["window"]: item["used_percent"] for item in cli_quota._cached_quota(key, dict)["windows"]}
        for key in ("codex", "codex-cli@work")
    }
    assert windows["codex"]["5h"] == 10.0
    assert windows["codex-cli@work"]["5h"] == 60
    assert windows["codex-cli@work"].get("7d") != 90


def test_codex_limits_in_an_unknown_format_are_no_empty_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """Limits that cannot be read must not look like no use."""
    _fake_codex(monkeypatch, {"rateLimits": {"primary": {"percent": 55}}})
    assert cli_quota.read_codex_quota(Settings())["status"] == "unknown"


def test_a_claude_event_with_one_window_shows_it() -> None:
    """An event without the full window list names one window."""
    info = {"rateLimitType": "five_hour", "utilization": 0.55, "resetsAt": 1893456000}
    output = json.dumps({"type": "rate_limit_event", "rate_limit_info": info})
    parsed = cli_quota._parse_claude_rate_limits(output)
    assert parsed is not None
    assert [(item["window"], item["used_percent"]) for item in parsed["windows"]] == [("5h", 55)]


def test_a_failed_read_does_not_show_another_accounts_last_numbers() -> None:
    """After a sign-in to another account, the old account's good read is not served."""
    old = {"email": "old@example.com", "plan": None}
    new = {"email": "new@example.com", "plan": None}
    window = [{"window": "5h", "used_percent": 0, "resets_at": None}]
    answers = iter([cli_quota._quota("ok", window, old), cli_quota._quota("unavailable", account=new)])
    cli_quota._cached_quota("claude", lambda: next(answers))
    cli_quota._cache.clear()
    assert cli_quota._cached_quota("claude", lambda: next(answers))["status"] == "unavailable"


@pytest.mark.parametrize(("saved", "refreshed"), [("old@example.com", True), ("new@example.com", False), ("", False)])
def test_a_codex_sign_in_made_outside_skynet_updates_the_saved_account(
    monkeypatch: pytest.MonkeyPatch, saved: str, refreshed: bool
) -> None:
    """The token history counts by the saved id, so another email asks codex for the new id once."""
    asked: list[str] = []
    account = SimpleNamespace(id=cli_quota.cli_accounts.FIRST, email=saved, vendor_id="")
    monkeypatch.setattr(cli_quota.cli_accounts, "find", lambda *_args: account)
    monkeypatch.setattr(cli_quota, "keep_codex_email", lambda row: asked.append(row.id))
    cli_quota._refresh_codex_account("new@example.com")
    assert bool(asked) is refreshed


def test_a_variable_in_the_password_manager_hides_the_limits_and_the_resets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A read without the variable could show another sign-in's limits, also from an older read in the cache."""
    monkeypatch.setattr(app_settings, "local_state_dir", str(tmp_path))
    place = {"ANTHROPIC_AUTH_TOKEN": {"provider": "1password", "reference": "op://Work/Claude/token"}}
    monkeypatch.setattr(cli_settings, "env_references", lambda provider: place if provider == "claude-code" else {})
    shown = cli_quota._quota("ok", [{"window": "weekly", "used_percent": 10}])
    readers: dict[str, Callable[[], dict[str, Any]]] = {
        key: lambda: shown for key in ("claude", "claude-code@work", "codex", "codex-cli@work", "antigravity")
    }
    cli_quota._cache["claude"] = (time.monotonic(), shown)
    quotas = cli_quota._read_all(readers, 5)
    assert {key: quota["status"] for key, quota in quotas.items()} == {
        "claude": "unavailable",
        "claude-code@work": "unavailable",
        "codex": "ok",
        "codex-cli@work": "ok",
        "antigravity": "ok",
    }
    monkeypatch.setattr(cli_quota, "_use_claude_reset", lambda *_args: pytest.fail("a reset ran"))
    assert cli_quota.use_cli_reset("claude", Settings()) == {"outcome": "noCredit"}
