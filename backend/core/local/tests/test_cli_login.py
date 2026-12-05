"""Tests for starting a local CLI's sign-in, with a fake CLI."""

from __future__ import annotations

import json
import os
import signal
import stat
import sys
import time
from pathlib import Path

import pytest

from ...config import Settings
from .. import cli_login, cli_quota


@pytest.fixture(autouse=True)
def _no_logins():
    """Start and end every test with no sign-in and no cached quota."""
    cli_login._logins.clear()
    cli_quota.clear_quota_cache()
    yield
    for process, _state in cli_login._logins.values():
        cli_login._signal_group(process, signal.SIGKILL)
    cli_login._logins.clear()


def _fake_cli(directory: Path, body: str) -> tuple[Settings, Path]:
    """Write a fake ``claude`` that logs its arguments, then runs ``body``.

    Args:
        directory: Where the script and its log go.
        body: Python lines that run after the log line.

    Returns:
        Settings whose ``claude_bin`` is the fake, and the log path.
    """
    log = directory / "claude.log"
    script = directory / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n" + body,
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(claude_bin=str(script)), log


def test_login_returns_the_printed_url_and_reuses_the_running_login(tmp_path: Path) -> None:
    """The sign-in runs ``claude auth login``, gives its URL, and a second click starts no second CLI."""
    settings, log = _fake_cli(
        tmp_path,
        "print('Opening browser to sign in', flush=True)\nprint('visit: https://example.test/a?b=1', flush=True)\ntime.sleep(30)\n",
    )
    first = cli_login.start_cli_login("claude", settings, url_wait=5)
    time.sleep(0.05)
    second = cli_login.start_cli_login("claude", settings, url_wait=5)
    assert first["status"] == second["status"] == "started"
    assert first["url"] == second["url"] == "https://example.test/a?b=1"
    # The second click gets the first sign-in's time left, not a new 600 s.
    assert cli_login._LOGIN_SECONDS - 5 < first["seconds_left"] <= cli_login._LOGIN_SECONDS
    assert second["seconds_left"] < first["seconds_left"]
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [["auth", "login"]]


def test_login_exit_clears_the_quota_cache(tmp_path: Path) -> None:
    """A finished sign-in drops the cached quotas, so the next read sees the new sign-in."""
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "reconnect", "windows": []})
    settings, _log = _fake_cli(tmp_path, "print('https://example.test/x', flush=True)\n")
    assert cli_login.start_cli_login("claude", settings, url_wait=5)["status"] == "started"
    deadline = time.monotonic() + 5
    while "claude" in cli_quota._cache and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "claude" not in cli_quota._cache


def test_timeout_stops_the_cli_and_the_child_that_shares_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sign-in that nobody finishes stops its child too, like the real binary under the npm Codex wrapper."""
    monkeypatch.setattr(cli_login, "_LOGIN_SECONDS", 0.5)
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "reconnect", "windows": []})
    pid_file = tmp_path / "child.pid"
    settings, _log = _fake_cli(
        tmp_path,
        "import subprocess\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "print('https://example.test/x', flush=True)\n"
        "time.sleep(60)\n",
    )
    assert cli_login.start_cli_login("claude", settings, url_wait=5)["status"] == "started"
    child = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(child, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    assert not alive
    while "claude" in cli_quota._cache and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "claude" not in cli_quota._cache


def test_login_fails_when_the_cli_is_missing_or_exits_with_an_error(tmp_path: Path) -> None:
    """A missing binary, or a CLI that fails before it prints a URL, gives ``error``."""
    missing = Settings(claude_bin=str(tmp_path / "no-such-claude"))
    assert cli_login.start_cli_login("claude", missing) == {"status": "error", "url": None, "seconds_left": None}
    settings, _log = _fake_cli(tmp_path, "sys.exit(2)\n")
    assert cli_login.start_cli_login("claude", settings, url_wait=5) == {
        "status": "error",
        "url": None,
        "seconds_left": None,
    }


def test_login_that_exits_cleanly_without_a_url_is_an_error(tmp_path: Path) -> None:
    """A CLI that exits with code 0 before it prints a URL gives ``error``, and still drops the cached quota."""
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "reconnect", "windows": []})
    settings, _log = _fake_cli(tmp_path, "sys.exit(0)\n")
    assert cli_login.start_cli_login("claude", settings, url_wait=5) == {
        "status": "error",
        "url": None,
        "seconds_left": None,
    }
    deadline = time.monotonic() + 5
    while "claude" in cli_quota._cache and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "claude" not in cli_quota._cache


def test_login_commands_are_a_fixed_allowlist() -> None:
    """Only the three known CLIs have a sign-in command, and each command has fixed arguments.

    agy has no login subcommand: plain ``agy`` starts its Google sign-in.
    """
    assert cli_login.LOGIN_ARGS == {"claude": ["auth", "login"], "codex": ["login"], "antigravity": []}


def test_codex_login_runs_codex_login_only(tmp_path: Path) -> None:
    """The Codex sign-in runs the configured ``codex`` binary with ``login`` and nothing else."""
    log = tmp_path / "codex.log"
    script = tmp_path / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('https://example.test/codex', flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    result = cli_login.start_cli_login("codex", Settings(codex_bin=str(script)), url_wait=5)
    assert (result["status"], result["url"]) == ("started", "https://example.test/codex")
    deadline = time.monotonic() + 5
    while not log.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [["login"]]


def test_antigravity_login_runs_plain_agy(tmp_path: Path) -> None:
    """The Antigravity sign-in runs the configured ``agy`` binary with no arguments."""
    log = tmp_path / "agy.log"
    script = tmp_path / "agy"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('https://example.test/google', flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    result = cli_login.start_cli_login("antigravity", Settings(antigravity_bin=str(script)), url_wait=10)
    assert (result["status"], result["url"]) == ("started", "https://example.test/google")
    deadline = time.monotonic() + 10
    while not log.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [[]]


def test_an_unknown_cli_starts_nothing(tmp_path: Path) -> None:
    """A CLI id outside the allowlist raises before any process starts."""
    with pytest.raises(KeyError):
        cli_login.start_cli_login("sh", Settings(), url_wait=0)  # type: ignore[arg-type]
    assert cli_login._logins == {}
