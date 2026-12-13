"""Tests for the local CLI update check and update action, with fake CLIs and a fake HTTP call."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from ...config import Settings
from .. import cli_probe, cli_update
from ..cli_catalog import CliProvider


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch: pytest.MonkeyPatch):
    """Start and end every test with no cached version, probe or update, and no network.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """

    def offline(url: str, **_kwargs: Any) -> httpx.Response:
        """Fail like a machine with no network.

        Args:
            url: The requested URL.
            **_kwargs: The other request options, which the fake ignores.
        """
        raise httpx.ConnectError(f"offline: {url}")

    monkeypatch.setattr(cli_update.httpx, "get", offline)
    monkeypatch.setattr(cli_update.httpx, "head", offline)
    cli_update.clear_update_cache()
    cli_probe.clear_probe_cache()
    cli_update._jobs.clear()
    yield
    cli_update.clear_update_cache()
    cli_probe.clear_probe_cache()
    cli_update._jobs.clear()


def _fake_cli(directory: Path, name: str, version: str, exit_code: int = 0) -> Path:
    """Write a fake CLI that prints ``version`` and logs other calls.

    Args:
        directory: Where the script and its log go.
        name: The script's file name.
        version: What ``--version`` prints.
        exit_code: The exit code of every other call.

    Returns:
        The script path. Its calls go to ``<name>.log``.
    """
    log = directory / f"{name}.log"
    script = directory / name
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"if sys.argv[1:] == ['--version']:\n    print({version!r}); sys.exit(0)\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _calls(log: Path) -> list[str]:
    """Return the first argument of each call that a fake CLI logged.

    Args:
        log: The fake CLI's log. The probe's sign-in checks also land here.

    Returns:
        The first argument of each call; empty when the log does not exist.
    """
    if not log.exists():
        return []
    return [(json.loads(line) or [""])[0] for line in log.read_text(encoding="utf-8").splitlines()]


def _settings(tmp_path: Path, **bins: str) -> Settings:
    """Return settings whose CLIs are the given paths, and missing otherwise.

    Args:
        tmp_path: The test folder.
        **bins: ``claude_bin``, ``codex_bin`` or ``antigravity_bin`` overrides.

    Returns:
        Settings for the test.
    """
    missing = str(tmp_path / "missing")
    return Settings(
        local_state_dir=str(tmp_path / "state"),
        claude_bin=bins.get("claude_bin", missing),
        codex_bin=bins.get("codex_bin", missing),
        antigravity_bin=bins.get("antigravity_bin", missing),
    )


def _fake_http(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> list[str]:
    """Answer ``httpx.get`` and ``httpx.head`` from ``answers`` by URL, and record the URLs.

    Args:
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
        answers: URL to text, to a JSON document, to a size in bytes (for
            ``head``), or to an exception to raise. Other URLs fail like
            a machine with no network.

    Returns:
        The list that gets each requested URL.
    """
    urls: list[str] = []

    def get(url: str, **_kwargs: Any) -> httpx.Response:
        """Return the fake answer for ``url``.

        Args:
            url: The requested URL.
            **_kwargs: The other request options, which the fake ignores.
        """
        urls.append(url)
        answer = answers.get(url, httpx.ConnectError(f"offline: {url}"))
        if isinstance(answer, Exception):
            raise answer
        request = httpx.Request("GET", url)
        if isinstance(answer, int):
            return httpx.Response(200, headers={"content-length": str(answer)}, request=request)
        if isinstance(answer, str):
            return httpx.Response(200, text=answer, request=request)
        return httpx.Response(200, json=answer, request=request)

    monkeypatch.setattr(cli_update.httpx, "get", get)
    monkeypatch.setattr(cli_update.httpx, "head", get)
    return urls


def _finish(cli: CliProvider) -> dict[str, Any]:
    """Wait for the CLI's background update to end.

    Args:
        cli: The CLI.

    Returns:
        Its last progress from :func:`cli_update.read_update`.
    """
    deadline = time.monotonic() + 20
    while (progress := cli_update.read_update(cli))["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    return progress


def test_reports_an_update_only_when_a_newer_version_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A newer version gives ``{current, latest}``; the same or an older one gives ``None``.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    settings = _settings(
        tmp_path,
        claude_bin=str(_fake_cli(tmp_path, "claude", "2.1.332 (Claude Code)")),
        codex_bin=str(_fake_cli(tmp_path, "codex", "codex-cli 0.177.4")),
    )
    _fake_http(
        monkeypatch,
        {
            "https://downloads.claude.ai/claude-code-releases/latest": "2.1.346\n",
            "https://registry.npmjs.org/@openai/codex/latest": {"version": "0.177.4"},
        },
    )
    updates = cli_update.read_cli_updates(settings)
    assert updates == {"claude": {"current": "2.1.332", "latest": "2.1.346"}, "codex": None, "antigravity": None}


def test_claude_follows_its_release_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check reads the channel that ``claude update`` installs from.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    config = tmp_path / "claude-config"
    config.mkdir()
    (config / "settings.json").write_text(json.dumps({"autoUpdatesChannel": "stable"}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    settings = _settings(tmp_path, claude_bin=str(_fake_cli(tmp_path, "claude", "2.1.332 (Claude Code)")))
    urls = _fake_http(monkeypatch, {"https://downloads.claude.ai/claude-code-releases/stable": "2.1.332"})
    assert cli_update.read_cli_updates(settings)["claude"] is None
    assert urls == ["https://downloads.claude.ai/claude-code-releases/stable"]


def test_a_failed_check_shows_no_update_and_is_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A network error means no update, and the next read does not ask again at once.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    settings = _settings(tmp_path, codex_bin=str(_fake_cli(tmp_path, "codex", "codex-cli 0.1.0")))
    urls = _fake_http(
        monkeypatch,
        {"https://registry.npmjs.org/@openai/codex/latest": httpx.ConnectError("offline")},
    )
    assert cli_update.read_cli_updates(settings)["codex"] is None
    assert cli_update.read_cli_updates(settings)["codex"] is None
    assert len(urls) == 1


def test_homebrew_agy_reads_the_cask_and_upgrades_with_brew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """agy from the Homebrew cask compares with the cask version and updates through ``brew``.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    cask = tmp_path / "Caskroom" / "antigravity-cli" / "1.5.25,1"
    cask.mkdir(parents=True)
    agy = _fake_cli(cask, "agy", "1.5.25")
    brew = _fake_cli(tmp_path, "brew", "Homebrew 5.0.0")
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    settings = _settings(tmp_path, antigravity_bin=str(agy))
    _fake_http(monkeypatch, {"https://formulae.brew.sh/api/cask/antigravity-cli.json": {"version": "1.5.30,6546"}})
    assert cli_update.read_cli_updates(settings)["antigravity"] == {"current": "1.5.25", "latest": "1.5.30"}
    assert cli_update.start_update("antigravity", settings)["status"] == "running"
    assert _finish("antigravity")["status"] == "updated"
    assert (tmp_path / "brew.log").read_text(encoding="utf-8").splitlines() == [
        json.dumps(["upgrade", "--cask", "antigravity-cli"])
    ]
    assert brew.exists()
    assert "update" not in _calls(cask / "agy.log")


def test_update_runs_the_cli_updater_and_clears_the_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``start_update`` runs ``<cli> update`` and the next read checks again.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    codex = _fake_cli(tmp_path, "codex", "codex-cli 0.1.0")
    settings = _settings(tmp_path, codex_bin=str(codex))
    urls = _fake_http(monkeypatch, {"https://registry.npmjs.org/@openai/codex/latest": {"version": "0.2.0"}})
    assert cli_update.read_update("codex") == {"status": "idle", "bytes": None, "total": None}
    assert cli_update.read_cli_updates(settings)["codex"] == {"current": "0.1.0", "latest": "0.2.0"}
    cli_probe._listed_cache[("codex", str(codex), "0.1.0")] = (time.monotonic(), {})
    cli_update.start_update("codex", settings)
    assert _finish("codex")["status"] == "updated"
    assert _calls(tmp_path / "codex.log").count("update") == 1
    assert cli_probe._listed_cache == {}
    cli_update.read_cli_updates(settings)
    assert len([url for url in urls if "npmjs" in url]) == 2


def test_progress_reports_the_counted_bytes_and_the_release_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The progress carries the bytes the counter saw and the size of the release download.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    settings = _settings(tmp_path, codex_bin=str(_fake_cli(tmp_path, "codex", "codex-cli 0.1.0")))
    monkeypatch.setattr(cli_update, "_download_size", lambda *_a: 1000)

    def count(job: dict[str, Any], root: int, done: Any) -> None:
        """Count a fixed download for the updater process.

        Args:
            job: The update job to write the bytes into.
            root: Process id of the updater.
            done: Event that the update sets when it ends.
        """
        assert root > 0
        with cli_update._lock:
            job["bytes"] = 400

    monkeypatch.setattr(cli_update, "_count_bytes", count)
    cli_update.start_update("codex", settings)
    assert _finish("codex") == {"status": "updated", "bytes": 400, "total": 1000}


def test_a_failed_or_missing_updater_is_an_error(tmp_path: Path) -> None:
    """A non-zero exit or a missing CLI gives ``error``.

    Args:
        tmp_path: Temporary directory for the test files.
    """
    settings = _settings(tmp_path, claude_bin=str(_fake_cli(tmp_path, "claude", "2.1.0", exit_code=1)))
    cli_update.start_update("claude", settings)
    assert _finish("claude")["status"] == "error"
    assert cli_update.start_update("codex", settings)["status"] == "error"


def test_a_second_update_while_one_runs_starts_nothing(tmp_path: Path) -> None:
    """Only one update of a CLI runs at a time; a second start returns the running one.

    Args:
        tmp_path: Temporary directory for the test files.
    """
    settings = _settings(tmp_path, codex_bin=str(_fake_cli(tmp_path, "codex", "codex-cli 0.1.0")))
    running = {"status": "running", "bytes": 10, "total": 100}
    cli_update._jobs["codex"] = dict(running)
    assert cli_update.start_update("codex", settings) == running
    time.sleep(0.3)
    assert "update" not in _calls(tmp_path / "codex.log")


def test_download_sizes_come_from_the_release_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude reads its release manifest; a standalone Codex and the agy cask read the file size.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(cli_update.sys, "platform", "darwin")
    monkeypatch.setattr(cli_update.platform, "machine", lambda: "arm64")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    standalone = tmp_path / ".codex" / "packages" / "standalone"
    standalone.mkdir(parents=True)
    agy_file = "https://storage.googleapis.com/antigravity-public/cli_mac_arm64.tar.gz"
    _fake_http(
        monkeypatch,
        {
            "https://downloads.claude.ai/claude-code-releases/latest": "2.1.346",
            "https://downloads.claude.ai/claude-code-releases/2.1.346/manifest.json": {
                "platforms": {"darwin-arm64": {"size": 319535184}}
            },
            "https://registry.npmjs.org/@openai/codex/latest": {"version": "0.177.4"},
            "https://github.com/openai/codex/releases/download/rust-v0.177.4/codex-package-aarch64-apple-darwin.tar.gz": 170807262,
            "https://formulae.brew.sh/api/cask/antigravity-cli.json": {"version": "1.5.30,1", "url": agy_file},
            agy_file: 97826582,
        },
    )
    assert cli_update._download_size("claude", ["/bin/claude", "update"]) == 319535184
    assert cli_update._download_size("codex", [str(standalone / "codex"), "update"]) == 170807262
    assert cli_update._download_size("codex", ["/usr/local/bin/codex", "update"]) is None
    assert cli_update._download_size("antigravity", ["/opt/homebrew/bin/brew", "upgrade", "--cask"]) == 97826582
    assert cli_update._download_size("antigravity", ["/bin/agy", "update"]) is None


def test_the_byte_counter_reads_nettop_lines_and_the_process_tree() -> None:
    """A ``nettop`` line gives the pid and its bytes, and the tree holds the updater's children."""
    assert cli_update._nettop_bytes("21:17:10.196379,curl.29064,10185066,\r") == (29064, 10185066)
    assert cli_update._nettop_bytes(",bytes_in,") is None
    assert cli_update._nettop_bytes("21:17:10.1,Google Chrome H.12,") is None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        assert {os.getpid(), child.pid} <= cli_update._process_tree(os.getpid())
    finally:
        child.kill()
        child.wait()


def test_a_timed_out_update_kills_its_process_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An updater that runs too long is killed with its whole group, and the update is an error.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    codex = tmp_path / "codex"
    child_pid = tmp_path / "child.pid"
    codex.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys, time\n"
        "if sys.argv[1:] == ['--version']:\n    print('codex-cli 0.1.0'); sys.exit(0)\n"
        "child = subprocess.Popen(['sleep', '30'])\n"
        f"open({str(child_pid)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    codex.chmod(codex.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(cli_update, "_UPDATE_SECONDS", 0.5)
    killed: list[int] = []
    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        """Record the group, then kill it.

        Args:
            pgid: The process group to kill.
            sig: The signal to send.
        """
        killed.append(pgid)
        real_killpg(pgid, sig)

    monkeypatch.setattr(cli_update.os, "killpg", killpg)
    cli_update.start_update("codex", _settings(tmp_path, codex_bin=str(codex)))

    assert _finish("codex")["status"] == "error"
    assert len(killed) == 1
    with pytest.raises(ProcessLookupError):
        real_killpg(killed[0], 0)
    # The updater's own child dies with the group; only its zombie may stay until init reaps it.
    pid = int(child_pid.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        if (
            subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], check=False, capture_output=True, text=True)
            .stdout.strip()
            .startswith("Z")
        ):
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"child {pid} of the updater still runs")
