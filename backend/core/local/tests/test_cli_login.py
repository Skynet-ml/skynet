"""Tests for a local CLI's sign-in and sign-out, with a fake CLI."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from ...config import Settings
from .. import cli_login, cli_login_folders, cli_quota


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
    """Each CLI's sign-in command has fixed arguments; agy signs in through its ACP server."""
    assert cli_login.LOGIN_ARGS == {"claude": ["auth", "login"], "codex": ["login"], "antigravity": ["acp"]}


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


_OK = "reply({'jsonrpc': '2.0', 'id': request['id'], 'result': {}})"


def _fake_agy(directory: Path, answer: str, logout: str = _OK) -> tuple[Settings, Path]:
    """Write a fake ``agy acp`` that logs its arguments and requests, then answers them.

    Args:
        directory: Where the script and its log go.
        answer: Python lines that run when ``authenticate`` arrives, with
            ``reply(message)`` to print one JSON-RPC line.
        logout: Python lines that run when ``logout`` arrives.

    Returns:
        Settings whose ``antigravity_bin`` is the fake, and the log path.
    """
    log = directory / "agy.log"
    script = directory / "agy"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        f"log = open({str(log)!r}, 'a')\n"
        "log.write(json.dumps(sys.argv[1:]) + '\\n'); log.flush()\n"
        "def reply(message):\n"
        "    print(json.dumps(message), flush=True)\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    log.write(json.dumps([request['method'], request.get('params')]) + '\\n'); log.flush()\n"
        "    if request['method'] == 'initialize':\n"
        "        reply({'jsonrpc': '2.0', 'id': request['id'], 'result': {'link': 'https://example.test/docs'}})\n"
        "    elif request['method'] == 'authenticate':\n"
        + "".join(f"        {row}\n" for row in answer.splitlines())
        + "    elif request['method'] == 'logout':\n"
        + "".join(f"        {row}\n" for row in logout.splitlines()),
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return Settings(antigravity_bin=str(script)), log


def _wait_gone(cli: str) -> None:
    """Wait until the sign-in's CLI exited and dropped its cached quota.

    Args:
        cli: The CLI id.
    """
    deadline = time.monotonic() + 5
    while (cli in cli_quota._cache or cli_login._logins[cli][0].poll() is None) and time.monotonic() < deadline:
        time.sleep(0.02)


def test_agy_signs_in_through_acp_authenticate_and_stops(tmp_path: Path) -> None:
    """agy runs ``acp``, gets the Google sign-in request, and stops when it answers with a result."""
    cli_quota._cache["antigravity"] = (time.monotonic(), {"status": "reconnect", "windows": []})
    settings, log = _fake_agy(tmp_path, _OK + "\ntime.sleep(60)")
    result = cli_login.start_cli_login("antigravity", settings, url_wait=5)
    assert (result["status"], result["url"]) == ("started", None)
    _wait_gone("antigravity")
    assert cli_login._logins["antigravity"][0].poll() is not None
    assert "antigravity" not in cli_quota._cache
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [
        ["acp"],
        ["initialize", {"protocolVersion": 1, "clientCapabilities": {}}],
        ["authenticate", {"methodId": "oauth-personal"}],
    ]


_REFUSE = "reply({'jsonrpc': '2.0', 'id': request['id'], 'error': {'code': -32000, 'message': 'no'}})"
_IGNORE_SIGTERM = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"


def _pid_line(pid_file: Path) -> str:
    """Return a fake-agy line that writes agy's process id to ``pid_file``.

    Args:
        pid_file: Where the fake writes its process id.

    Returns:
        One Python line for the ``answer`` of ``_fake_agy``.
    """
    return f"import os; open({str(pid_file)!r}, 'a').write(str(os.getpid()) + '\\n')\n"


def _wait_pid_gone(pid: int, seconds: float = 10) -> bool:
    """Wait until the process ``pid`` exited and its parent reaped it.

    Args:
        pid: The process id.
        seconds: How long to wait.

    Returns:
        ``True`` when the process is gone in time.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_agy_sign_in_that_agy_refuses_is_an_error(tmp_path: Path) -> None:
    """An error answer to ``authenticate`` gives ``error``, stops agy, and leaves no running sign-in."""
    pid_file = tmp_path / "agy.pid"
    settings, _log = _fake_agy(tmp_path, _pid_line(pid_file) + _REFUSE + "\ntime.sleep(60)")
    assert cli_login.start_cli_login("antigravity", settings, url_wait=5) == {
        "status": "error",
        "url": None,
        "seconds_left": None,
    }
    assert "antigravity" not in cli_login._logins
    assert _wait_pid_gone(int(pid_file.read_text(encoding="utf-8")))


def test_agy_sign_in_that_agy_refuses_is_an_error_when_agy_exits_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error answer to ``authenticate`` gives ``error`` also when agy ignores SIGTERM, and SIGKILL stops agy."""
    monkeypatch.setattr(cli_login, "_STOP_GRACE_SECONDS", 0.3)
    pid_file = tmp_path / "agy.pid"
    settings, _log = _fake_agy(tmp_path, _IGNORE_SIGTERM + _pid_line(pid_file) + _REFUSE + "\ntime.sleep(60)")
    assert cli_login.start_cli_login("antigravity", settings, url_wait=5) == {
        "status": "error",
        "url": None,
        "seconds_left": None,
    }
    assert "antigravity" not in cli_login._logins
    assert _wait_pid_gone(int(pid_file.read_text(encoding="utf-8")))


def test_agy_sign_in_after_a_refusal_starts_a_new_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second click while the refused agy still exits starts a new agy, not the dead sign-in."""
    monkeypatch.setattr(cli_login, "_STOP_GRACE_SECONDS", 0.3)
    pid_file = tmp_path / "agy.pid"
    settings, log = _fake_agy(tmp_path, _IGNORE_SIGTERM + _pid_line(pid_file) + _REFUSE + "\ntime.sleep(60)")
    first = cli_login.start_cli_login("antigravity", settings, url_wait=5)
    second = cli_login.start_cli_login("antigravity", settings, url_wait=5)
    assert first == second == {"status": "error", "url": None, "seconds_left": None}
    pids = [int(row) for row in pid_file.read_text(encoding="utf-8").split()]
    assert len(set(pids)) == 2
    assert all(_wait_pid_gone(pid) for pid in pids)
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()].count(["acp"]) == 2


def test_agy_sign_in_after_a_late_refusal_starts_a_new_sign_in(tmp_path: Path) -> None:
    """A click after agy refused later than the URL wait starts a new agy, not the refused sign-in."""
    settings, log = _fake_agy(tmp_path, _IGNORE_SIGTERM + "time.sleep(1)\n" + _REFUSE + "\ntime.sleep(60)")
    assert cli_login.start_cli_login("antigravity", settings, url_wait=0.2)["status"] == "started"
    refused = cli_login._logins["antigravity"]
    try:
        deadline = time.monotonic() + 10
        while refused[1]["signed_in"] is not False and time.monotonic() < deadline:
            time.sleep(0.02)
        assert refused[1]["signed_in"] is False
        assert refused[0].poll() is None
        cli_login.start_cli_login("antigravity", settings, url_wait=0.2)
        assert cli_login._logins["antigravity"][0] is not refused[0]
        starts = 0
        while starts < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
            starts = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()].count(["acp"])
        assert starts == 2
    finally:
        # The new sign-in replaced it in ``_logins``, so the fixture no longer stops it.
        cli_login._signal_group(refused[0], signal.SIGKILL)


def test_agy_sign_in_gives_a_printed_url_but_not_links_in_json_rpc(tmp_path: Path) -> None:
    """A sign-in URL that agy prints as text is the link; links inside JSON-RPC answers are not."""
    settings, _log = _fake_agy(
        tmp_path,
        "print('Open https://example.test/google-sign-in to sign in', file=sys.stderr, flush=True)\ntime.sleep(60)",
    )
    result = cli_login.start_cli_login("antigravity", settings, url_wait=5)
    assert (result["status"], result["url"]) == ("started", "https://example.test/google-sign-in")


def test_a_cli_outside_the_allowlist_starts_nothing() -> None:
    """A CLI id outside the allowlist gets an error before any process starts."""
    unknown: Any = "sh"
    error = {"status": "error", "url": None, "seconds_left": None}
    assert cli_login.start_cli_login(unknown, Settings(), url_wait=0) == error
    assert cli_login._logins == {}


def test_sign_out_commands_are_a_fixed_allowlist() -> None:
    """Each CLI's sign-out has fixed arguments; agy signs out through its ACP server."""
    assert cli_login.LOGOUT_ARGS == {"claude": ["auth", "logout"], "codex": ["logout"], "antigravity": ["acp"]}


def test_sign_out_runs_claude_auth_logout_and_clears_the_quota(tmp_path: Path) -> None:
    """``claude auth logout`` that exits with 0 is ``signed_out``, and the cached quota goes."""
    cli_quota._cache["claude"] = (time.monotonic(), {"status": "ok", "windows": []})
    settings, log = _fake_cli(tmp_path, "sys.exit(0)\n")
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [["auth", "logout"]]
    assert "claude" not in cli_quota._cache


def test_sign_out_that_fails_or_has_no_cli_is_an_error(tmp_path: Path) -> None:
    """A sign-out command that fails, or a missing binary, gives ``error``."""
    settings, _log = _fake_cli(tmp_path, "sys.exit(1)\n")
    assert cli_login.sign_out_cli("claude", settings) == {"status": "error"}
    assert cli_login.sign_out_cli("claude", Settings(claude_bin=str(tmp_path / "none"))) == {"status": "error"}
    unknown: Any = "sh"
    assert cli_login.sign_out_cli(unknown, Settings()) == {"status": "error"}


def test_sign_out_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sign-out command that never exits is stopped and gives ``error``."""
    monkeypatch.setattr(cli_login, "_LOGOUT_SECONDS", 0.3)
    settings, _log = _fake_cli(tmp_path, "time.sleep(60)\n")
    started = time.monotonic()
    assert cli_login.sign_out_cli("claude", settings) == {"status": "error"}
    assert time.monotonic() - started < 5


def test_sign_out_stops_a_running_sign_in(tmp_path: Path) -> None:
    """Sign-out stops a sign-in of the same CLI that still waits for the browser."""
    settings, _log = _fake_cli(
        tmp_path,
        "if sys.argv[1:] == ['auth', 'login']:\n    print('https://example.test/x', flush=True)\n    time.sleep(60)\n",
    )
    assert cli_login.start_cli_login("claude", settings, url_wait=5)["status"] == "started"
    login = cli_login._logins["claude"][0]
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    assert login.wait(timeout=5) is not None
    assert "claude" not in cli_login._logins


def test_sign_out_kills_a_sign_in_that_ignores_sigterm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sign-in that ignores SIGTERM is killed before the sign-out command runs."""
    monkeypatch.setattr(cli_login, "_STOP_GRACE_SECONDS", 0.3)
    settings, log = _fake_cli(
        tmp_path,
        "import signal\n"
        "if sys.argv[1:] == ['auth', 'login']:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    print('https://example.test/x', flush=True)\n"
        "    time.sleep(60)\n",
    )
    assert cli_login.start_cli_login("claude", settings, url_wait=5)["status"] == "started"
    login = cli_login._logins["claude"][0]
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    # The old sign-in is gone before sign_out_cli returns, not later.
    assert login.poll() == -signal.SIGKILL
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [
        ["auth", "login"],
        ["auth", "logout"],
    ]


def test_no_sign_in_starts_while_a_sign_out_runs(tmp_path: Path) -> None:
    """A sign-in or a second sign-out of the same CLI is refused during a sign-out."""
    settings, log = _fake_cli(tmp_path, "")
    cli_login._signing_out.add("claude")
    try:
        assert cli_login.start_cli_login("claude", settings, url_wait=5)["status"] == "error"
        assert cli_login.sign_out_cli("claude", settings) == {"status": "error"}
    finally:
        cli_login._signing_out.discard("claude")
    assert not log.exists()
    # A finished sign-out frees the CLI again.
    assert cli_login.sign_out_cli("claude", settings) == {"status": "signed_out"}
    assert "claude" not in cli_login._signing_out


def test_codex_sign_out_runs_codex_logout(tmp_path: Path) -> None:
    """The Codex sign-out runs the configured ``codex`` binary with ``logout`` only."""
    log = tmp_path / "codex.log"
    script = tmp_path / "codex"
    script.write_text(
        f"#!{sys.executable}\nimport json, sys\nopen({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    assert cli_login.sign_out_cli("codex", Settings(codex_bin=str(script))) == {"status": "signed_out"}
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [["logout"]]


def test_agy_signs_out_through_acp_logout(tmp_path: Path) -> None:
    """agy runs ``acp``, gets ``initialize`` and ``logout``, and a result is ``signed_out``."""
    cli_quota._cache["antigravity"] = (time.monotonic(), {"status": "ok", "windows": []})
    settings, log = _fake_agy(tmp_path, _OK)
    assert cli_login.sign_out_cli("antigravity", settings) == {"status": "signed_out"}
    assert [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] == [
        ["acp"],
        ["initialize", {"protocolVersion": 1, "clientCapabilities": {}}],
        ["logout", {}],
    ]
    assert "antigravity" not in cli_quota._cache


def test_agy_sign_out_that_agy_refuses_or_ignores_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error answer, or no answer in time, to ``logout`` gives ``error``."""
    monkeypatch.setattr(cli_login, "_LOGOUT_SECONDS", 0.5)
    refuses, _log = _fake_agy(
        tmp_path, _OK, "reply({'jsonrpc': '2.0', 'id': request['id'], 'error': {'code': -32601, 'message': 'no'}})"
    )
    assert cli_login.sign_out_cli("antigravity", refuses) == {"status": "error"}
    ignores, _log = _fake_agy(tmp_path, _OK, "time.sleep(60)")
    assert cli_login.sign_out_cli("antigravity", ignores) == {"status": "error"}


def test_agy_sign_out_returns_when_a_detached_child_keeps_its_output_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child of agy outside its process group keeps stdout open; the sign-out still ends."""
    # Long enough for the fake agy to start its detached child, so the test covers the open pipe.
    monkeypatch.setattr(cli_login, "_LOGOUT_SECONDS", 1.5)
    monkeypatch.setattr(cli_login, "_STOP_GRACE_SECONDS", 0.3)
    pid_file = tmp_path / "child.pid"
    settings, _log = _fake_agy(
        tmp_path,
        _OK,
        "import subprocess\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)",
    )
    result: dict[str, str] = {}
    worker = threading.Thread(target=lambda: result.update(cli_login.sign_out_cli("antigravity", settings)))
    worker.start()
    worker.join(10)
    try:
        assert pid_file.exists(), "the detached child did not start"
        assert not worker.is_alive(), "the sign-out blocked on agy's output"
        assert result == {"status": "error"}
    finally:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_apple_container_mode_signs_in_and_out_in_a_helper_vm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With Apple container VMs and the CLI in its login folder, sign-in and sign-out use the helper VM (SKY-1215)."""
    settings = Settings(
        local_sandbox_provider="apple_container",
        local_sandbox_image="skynet-local-sandbox:test",
        local_state_dir=str(tmp_path),
    )
    for cli, binary in (("claude", "claude"), ("codex", "codex")):
        path = tmp_path / "cli-logins" / cli / ".local" / "bin" / binary
        path.parent.mkdir(parents=True)
        path.write_text("", encoding="utf-8")
    calls: list[tuple[Any, ...]] = []
    started = {"status": "started", "url": "https://claude.ai/x", "user_code": None, "seconds_left": 600}
    monkeypatch.setattr(
        cli_login_folders, "start_login", lambda cli, _s, url_wait: calls.append(("in", cli, url_wait)) or started
    )
    monkeypatch.setattr(
        cli_login_folders, "sign_out", lambda cli, _s: calls.append(("out", cli)) or {"status": "signed_out"}
    )
    assert cli_login.start_cli_login("claude", settings, url_wait=3) == started
    assert cli_login.sign_out_cli("codex", settings) == {"status": "signed_out"}
    assert calls == [("in", "claude", 3), ("out", "codex")]
    assert cli_login._logins == {}


def test_apple_container_mode_signs_in_on_the_mac_until_the_login_folder_has_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI not yet installed in its login folder still signs in on the host, so the Mac app keeps working."""
    settings, _ = _fake_cli(tmp_path, "print('visit: https://example.test/login', flush=True)\ntime.sleep(30)\n")
    settings = settings.model_copy(
        update={"local_sandbox_provider": "apple_container", "local_state_dir": str(tmp_path / "state")}
    )
    monkeypatch.setattr(cli_login_folders, "start_login", lambda *_a, **_k: pytest.fail("helper VM used"))
    result = cli_login.start_cli_login("claude", settings, url_wait=5)
    assert (result["status"], result["url"]) == ("started", "https://example.test/login")
