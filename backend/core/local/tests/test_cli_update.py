"""Tests for the host CLI updates: install owner, version check and the update itself.

Every CLI here is a small script in a temporary HOME, and no test reaches the network.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ...api.tests.turn_ends import quiet_background
from ...config import settings
from ...platform_compat import IS_WINDOWS
from .. import cli_busy, cli_secrets, cli_settings, cli_update
from ..chat_providers import acp_registry, kept_clis, registry
from ..t3.client import T3DisconnectedError, T3EngineError, T3UnsupportedError

# The ``home`` fixture replaces both for the update tests.
_download_size = cli_update._download_size
_count_bytes = cli_update._count_bytes


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """Give each test an own HOME, empty caches and no network.

    Args:
        monkeypatch: Replaces the environment and the release checks.
        tmp_path: Holds the HOME.

    Yields:
        The HOME.
    """
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setattr(cli_update, "_latest", {})
    monkeypatch.setattr(cli_update, "_jobs", {})
    monkeypatch.setattr(cli_update, "_seen", {})
    monkeypatch.setattr(cli_update, "_download_size", lambda *_a: None)
    monkeypatch.setattr(cli_update, "_count_bytes", lambda *_a: None)

    def offline(*_args: Any, **_kwargs: Any) -> httpx.Response:
        """Fail like a Mac with no network.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            httpx.ConnectError: Always.
        """
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", offline)
    monkeypatch.setattr(httpx, "head", offline)
    yield folder
    assert cli_update._groups == set()


def _script(path: Path, body: str = "echo 1.0.0") -> Path:
    """Write an executable shell script.

    Args:
        path: Where.
        body: Its commands.

    Returns:
        The path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _find(monkeypatch: pytest.MonkeyPatch, **paths: Path) -> None:
    """Make :func:`find_cli` know only these commands.

    Args:
        monkeypatch: Replaces the lookup.
        **paths: The path of each binary name.
    """
    monkeypatch.setattr(
        cli_update, "find_cli", lambda name: str(paths[name]) if name in paths and paths[name].exists() else None
    )


def _newest(monkeypatch: pytest.MonkeyPatch, version: str | None) -> list[str]:
    """Give every release source one answer.

    Args:
        monkeypatch: Replaces the fetch.
        version: The answer; ``None`` is a failed check.

    Returns:
        The sources that were asked, in order.
    """
    asked: list[str] = []

    def fetch(source: str, _key: str | None) -> str | None:
        """Record the source.

        Args:
            source: The URL.
            _key: Unused.

        Returns:
            The answer.
        """
        asked.append(source)
        return version

    monkeypatch.setattr(cli_update, "_fetch_latest", fetch)
    return asked


async def _finish(provider_id: str) -> dict[str, Any]:
    """Wait for the running updates to end.

    Args:
        provider_id: The provider.

    Returns:
        The final progress.
    """
    await asyncio.gather(*cli_update._tasks)
    return cli_update.read_update(provider_id)


def test_every_built_in_cli_has_an_update() -> None:
    """A CLI added to the registry must also get its update here."""
    built_in = {name for name in registry.PROVIDERS if not name.startswith(acp_registry.PROVIDER_ID_PREFIX)}
    assert built_in == set(cli_update._CLIS)


@pytest.mark.parametrize(
    ("provider_id", "real", "args"),
    [
        ("claude-code", ".local/share/claude/versions/2.1.0", ["update"]),
        ("codex-cli", ".codex/packages/standalone/releases/0.1.0/bin/codex", ["update"]),
        ("antigravity", ".local/bin/agy", ["update"]),
        ("kiro", ".local/bin/kiro-cli", ["update"]),
        ("copilot", ".local/bin/copilot", ["update"]),
        ("opencode", ".opencode/bin/opencode", ["upgrade"]),
        ("pi", ".pi/agent/bin/pi", ["update", "--self"]),
        ("fx", ".local/bin/fx", ["upgrade"]),
    ],
)
def test_a_vendor_install_updates_with_its_own_command(
    provider_id: str, real: str, args: list[str], home: Path
) -> None:
    """The link on PATH runs the vendor's update command."""
    target = _script(home / real)
    link = home / "links" / registry.PROVIDERS[provider_id].binary
    link.parent.mkdir()
    link.symlink_to(target)
    plan = cli_update._plan(provider_id, str(link))
    assert plan.argv == (str(link), *args)
    assert plan.manual is None


def test_muse_updates_through_its_launcher_only(home: Path) -> None:
    """The launcher needs its variables; another program with the same name is not updated."""
    muse = _script(home / ".local/bin/muse", 'if [ -n "$MUSE_LAUNCHER_INSTALL" ]; then exit 0; fi')
    assert cli_update._plan("muse", str(muse)).argv is None
    (muse.parent / ".muse-version").write_text("1.5.1-R11278.1\n", encoding="utf-8")
    plan = cli_update._plan("muse", str(muse))
    assert plan.argv == (str(muse),)
    assert plan.env == {"MUSE_LAUNCHER_INSTALL": "1", "MUSE_LOGIN": "0"}
    assert cli_update._installed_version("muse", str(muse)) == "1.5.1-R11278.1"
    _script(muse, "echo other")
    assert cli_update._plan("muse", str(muse)).argv is None


@pytest.mark.parametrize(
    ("provider_id", "package", "flags"),
    [
        ("claude-code", "@anthropic-ai/claude-code", []),
        ("codex-cli", "@openai/codex", []),
        ("copilot", "@github/copilot", []),
        ("opencode", "opencode-ai", []),
        ("opencode", "@opencode/cli", []),
        ("pi", "@earendil-works/pi-coding-agent", ["--ignore-scripts"]),
    ],
)
def test_an_npm_install_updates_with_the_npm_of_its_prefix(
    provider_id: str, package: str, flags: list[str], tmp_path: Path
) -> None:
    """The owning npm installs the same package into the same prefix."""
    prefix = tmp_path / "node"
    npm = _script(prefix / "bin/npm")
    real = _script(prefix / "lib/node_modules" / package / "cli.js")
    plan = cli_update._plan(provider_id, str(real))
    root = os.path.realpath(prefix)
    assert plan.argv == (
        os.path.realpath(npm), "install", "-g", *flags, "--prefix", root, f"{package}@latest",
    )  # fmt: skip
    assert plan.source == f"https://registry.npmjs.org/{package}/latest"


@pytest.mark.parametrize(
    ("real", "command"),
    [
        (
            r"C:\Users\a\AppData\Roaming\npm\node_modules\@openai\codex\bin\codex.js",
            r"npm install -g --prefix C:\Users\a\AppData\Roaming\npm @openai/codex@latest",
        ),
        (
            r"C:\Program Files\nodejs\node_modules\@openai\codex\bin\codex.js",
            r'npm install -g --prefix "C:\Program Files\nodejs" @openai/codex@latest',
        ),
        (
            r"C:\Users\R&D\npm\node_modules\@openai\codex\bin\codex.js",
            r'npm install -g --prefix "C:\Users\R&D\npm" @openai/codex@latest',
        ),
        (r"C:\Users\a\AppData\Local\pnpm\codex.CMD", "pnpm add -g @openai/codex@latest"),
        (r"C:\Users\a\.bun\bin\codex.exe", "bun add -g @openai/codex@latest"),
        (r"C:\work\node_modules\.bin\codex.cmd", None),
        (r"C:\tools\codex.cmd", None),
    ],
)
def test_a_windows_node_install_shows_its_command(
    monkeypatch: pytest.MonkeyPatch, real: str, command: str | None
) -> None:
    """Windows has backslashes and no ``lib`` folder, and its shells need double quotes."""
    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    plan = cli_update._node_plan(cli_update._CLIS["codex-cli"], real)
    assert (plan and plan.manual) == command
    assert plan is None or plan.argv is None


def test_a_windows_npm_cmd_file_names_the_package_beside_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The ``.cmd`` file on PATH is not in the package, so the ``node_modules`` folder beside it shows the owner."""
    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    (tmp_path / "node_modules/opencode-ai").mkdir(parents=True)
    plan = cli_update._node_plan(cli_update._CLIS["opencode"], str(tmp_path / "opencode.CMD"))
    assert plan is not None
    assert plan.source == "https://registry.npmjs.org/opencode-ai/latest"
    assert plan.manual is not None
    assert plan.manual.replace('"', "") == f"npm install -g --prefix {tmp_path} opencode-ai@latest"


def test_an_npm_install_without_npm_shows_the_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No npm on this Mac leaves the exact command for the user."""
    _find(monkeypatch)
    real = _script(tmp_path / "node/lib/node_modules/@openai/codex/bin/codex.js")
    plan = cli_update._plan("codex-cli", str(real))
    assert plan.argv is None
    assert plan.manual == f"npm install -g --prefix {os.path.realpath(tmp_path / 'node')} @openai/codex@latest"


@pytest.mark.parametrize(
    ("path", "command"),
    [
        ("Library/pnpm/codex", "pnpm add -g @openai/codex@latest"),
        (".bun/install/global/node_modules/@openai/codex/bin/codex.js", "bun add -g @openai/codex@latest"),
    ],
)
def test_other_package_managers_show_their_command(path: str, command: str, home: Path) -> None:
    """Skynet does not run pnpm or Bun, and does not change the install's owner."""
    plan = cli_update._plan("codex-cli", str(_script(home / path)))
    assert (plan.argv, plan.manual) == (None, command)


@pytest.mark.parametrize(
    ("provider_id", "cask"),
    [
        ("claude-code", "claude-code"),
        ("claude-code", "claude-code@latest"),
        ("codex-cli", "codex"),
        ("antigravity", "antigravity-cli"),
        ("copilot", "copilot-cli"),
        ("kiro", "kiro-cli"),
    ],
)
def test_a_cask_updates_with_homebrew(provider_id: str, cask: str, tmp_path: Path) -> None:
    """Homebrew upgrades the cask that is installed, and its version comes from Homebrew."""
    real = _script(tmp_path / "Caskroom" / cask / "1.0.0,5/bin/tool")
    root = os.path.realpath(tmp_path)
    plan = cli_update._plan(provider_id, str(real))
    assert (plan.argv, plan.manual) == (None, f"brew upgrade --cask {cask}")
    _script(tmp_path / "bin/brew")
    plan = cli_update._plan(provider_id, str(real))
    assert plan.argv == (f"{root}/bin/brew", "upgrade", "--cask", cask)
    assert plan.env == {"HOMEBREW_NO_ASK": "1"}
    assert plan.source == f"https://formulae.brew.sh/api/cask/{cask}.json"


def test_only_homebrews_own_formula_updates(tmp_path: Path) -> None:
    """A formula of another tap gets no command, also with npm files inside its folder."""
    keg = tmp_path / "Cellar/pi-coding-agent/1.0.0"
    real = _script(keg / "libexec/lib/node_modules/@earendil-works/pi-coding-agent/cli.js")
    _script(tmp_path / "bin/brew")
    receipt = keg / "INSTALL_RECEIPT.json"
    receipt.write_text(json.dumps({"source": {"tap": "someone/tap"}}), encoding="utf-8")
    plan = cli_update._plan("pi", str(real))
    assert (plan.argv, plan.manual) == (None, None)
    receipt.write_text(json.dumps({"source": {"tap": "homebrew/core"}}), encoding="utf-8")
    plan = cli_update._plan("pi", str(real))
    assert plan.argv == (f"{os.path.realpath(tmp_path)}/bin/brew", "upgrade", "--formula", "pi-coding-agent")
    assert plan.source_key == "versions.stable"


def test_an_unknown_install_gets_no_command(tmp_path: Path) -> None:
    """A binary with no known owner is never updated, and no command is guessed."""
    plan = cli_update._plan("codex-cli", str(_script(tmp_path / "somewhere/codex")))
    assert (plan.argv, plan.manual) == (None, None)


def test_claude_follows_its_release_channel(home: Path) -> None:
    """The offered version is the one of the channel that ``claude update`` installs."""
    path = str(_script(home / ".local/share/claude/versions/2.1.0"))
    assert cli_update._plan("claude-code", path).source.endswith("/latest")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"autoUpdatesChannel": "stable"}), encoding="utf-8")
    assert cli_update._plan("claude-code", path).source.endswith("/stable")


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("1.9.9", "1.10.0"),
        ("1.0.0-beta.1", "1.0.0"),
        ("1.5.1-R11278.1", "1.5.4-R11531.1"),
        ("1.5.4-R9999.1", "1.5.4-R11531.1"),
    ],
)
def test_versions_sort_by_number(older: str, newer: str) -> None:
    """Numbers compare as numbers, and a full release is newer than its preview."""
    assert cli_update._order(newer) > cli_update._order(older)


@pytest.mark.parametrize(
    ("body", "key", "version"),
    [
        ("v0.0.21\n", None, "0.0.21"),
        ('{"version": "1.6.2,123"}', "version", "1.6.2"),
        ('{"versions": {"stable": "2.5.1"}}', "versions.stable", "2.5.1"),
        ('{"tag_name": "v1.0.129"}', "tag_name", "1.0.129"),
        ('{"error": "none"}', "version", None),
        ("<html>sign in</html>", "version", None),
    ],
)
def test_release_answers(body: str, key: str | None, version: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each source's shape gives its version, and any other answer is a failed check."""
    request = httpx.Request("GET", "https://example.test")
    monkeypatch.setattr(httpx, "get", lambda *_a, **_k: httpx.Response(200, text=body, request=request))
    assert cli_update._fetch_latest("https://example.test", key) == version


@pytest.mark.parametrize(
    ("newest", "status"), [("1.1.0", "available"), ("1.0.0", "current"), ("0.9.0", "current"), (None, "unknown")]
)
async def test_status_of_an_installed_cli(
    newest: str | None, status: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Newer, same, older and failed checks each have their own status; missing CLIs are left out."""
    _find(monkeypatch, fx=_script(home / ".local/bin/fx"))
    _newest(monkeypatch, newest)
    assert await cli_update.read_updates() == [
        {
            "id": "fx",
            "current": "1.0.0",
            "latest": newest,
            "status": status,
            "automatic": True,
            "manual": None,
            "compatibility": None,
        }
    ]


async def test_a_bad_newest_version_is_not_offered(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The entry warns about the installed version, and an update never moves to an unsupported one."""
    _find(monkeypatch, fx=_script(home / ".local/bin/fx", "echo 0.0.10"))
    _newest(monkeypatch, "0.0.12")
    [entry] = await cli_update.read_updates()
    assert entry["status"] == "current"
    assert entry["compatibility"] == {"status": "unsupported", "recommended": "0.0.13"}
    monkeypatch.setattr(cli_update, "_latest", {})
    _newest(monkeypatch, "0.0.13")
    [entry] = await cli_update.read_updates()
    assert entry["status"] == "available"


def test_a_broken_version_is_refused_until_the_user_updates(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal names both versions, starts no CLI before a version is known, and ends with the update."""
    pi = _script(home / ".local/bin/pi", "echo 0.80.0")
    _find(monkeypatch, pi=pi)
    assert cli_update.broken_problem("pi") is None
    cli_update.read_versions()
    message = cli_update.broken_problem("pi")
    assert message is not None
    assert "0.80.0 does not work with this version of Skynet." in message
    assert "to 1.0.0 or later" in message
    _script(pi, "echo 1.0.0")
    assert cli_update.broken_problem("pi") is None


async def test_offline_is_unknown_and_retries_soon(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no network the CLI is not "current", and the failed check does not stay for hours."""
    _find(monkeypatch, fx=_script(home / ".local/bin/fx"))
    [entry] = await cli_update.read_updates()
    assert (entry["current"], entry["latest"], entry["status"]) == ("1.0.0", None, "unknown")
    asked = _newest(monkeypatch, "1.1.0")
    [entry] = await cli_update.read_updates()
    assert (entry["status"], asked) == ("unknown", [])
    source, (_at, answer) = next(iter(cli_update._latest.items()))
    cli_update._latest[source] = (time.monotonic() - cli_update._FAILED_CACHE_SECONDS - 1, answer)
    [entry] = await cli_update.read_updates()
    assert entry["status"] == "available"
    await cli_update.read_updates()
    assert len(asked) == 1


@pytest.mark.parametrize("body", ["echo broken", "echo 1.0.0; exit 1", "echo '0.0.16-57eadd6 [dev]'"])
async def test_an_unreadable_version_is_unknown(body: str, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI that does not give its version, or a development build, gets no update offer."""
    _find(monkeypatch, fx=_script(home / ".local/bin/fx", body))
    _newest(monkeypatch, "9.0.0")
    [entry] = await cli_update.read_updates()
    assert (entry["current"], entry["status"]) == (None, "unknown")


def _fx(home: Path, update: str) -> Path:
    """Write a fake fx whose version is in a file.

    Args:
        home: The HOME.
        update: The commands of ``fx upgrade``; ``$V`` is the version file.

    Returns:
        The binary.
    """
    version = home / "version"
    version.write_text("1.0.0", encoding="utf-8")
    return _script(home / ".local/bin/fx", f'V="{version}"\nif [ "$1" = upgrade ]; then\n{update}\nelse cat "$V"; fi')


async def test_an_update_installs_and_reads_the_new_version(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The update ends as ``updated`` with the new version, gets no provider key, and frees the CLI."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
    _find(monkeypatch, fx=_fx(home, f'env > "{home}/env"; printf 1.1.0 > "$V"'))
    _newest(monkeypatch, "1.1.0")
    first = await cli_update.start_update("fx")
    again = await cli_update.start_update("fx")
    assert first["status"] == again["status"] == "running"
    assert len(cli_update._tasks) == 1
    result = await _finish("fx")
    assert (result["status"], result["version"], result["reason"]) == ("updated", "1.1.0", None)
    assert "sk-secret-value" not in (home / "env").read_text(encoding="utf-8")
    assert not cli_busy.is_updating("fx")


async def test_no_value_of_the_password_manager_reaches_a_version_read_or_an_update(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither signs in, so a value that Skynet already knows stays out. A variable from the settings is there."""
    monkeypatch.setattr(settings, "local_state_dir", str(home / "state"))
    place = {"provider": "work", "reference": "op://Work/api/key"}
    cli_settings.save_settings("fx", {"env": {"PLAIN": "1", "FX_KEY": place}})
    version = home / "version"
    version.write_text("1.0.0", encoding="utf-8")
    body = (
        f'if [ "$1" = upgrade ]; then env > "{home}/update"; printf 1.1.0 > "{version}"\n'
        f'else env > "{home}/read"; cat "{version}"; fi'
    )
    _find(monkeypatch, fx=_script(home / ".local/bin/fx", body))
    _newest(monkeypatch, "1.1.0")
    cli_secrets.connect(lambda references, _fresh: ["made-up-value-7731"] * len(references))
    try:
        assert (await asyncio.to_thread(cli_settings.user_env, "fx"))["FX_KEY"] == "made-up-value-7731"
        await cli_update.start_update("fx")
        assert (await _finish("fx"))["status"] == "updated"
        assert cli_settings.known_env("fx")["FX_KEY"] == "made-up-value-7731"
    finally:
        cli_secrets.connect(None)
    for name in ("read", "update"):
        lines = (home / name).read_text(encoding="utf-8").splitlines()
        assert "PLAIN=1" in lines
        assert not [line for line in lines if "FX_KEY" in line or "made-up-value-7731" in line]


async def test_a_failed_update_gives_a_reason_without_secrets(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The end of the output is the reason; keys and the home folder do not show."""
    body = (
        "echo start; echo 'npm_token=abc123secret' >&2; echo 'https://me:pw@host.test/x ghp_abcdefghijkl'; "
        f"printf '\\033[31mno space in {home}/x\\033[0m\\n'; exit 3"
    )
    _find(monkeypatch, fx=_fx(home, body))
    _newest(monkeypatch, "1.1.0")
    await cli_update.start_update("fx")
    result = await _finish("fx")
    assert (result["status"], result["version"]) == ("error", "1.0.0")
    assert result["reason"] == "npm_token=*** https://***@host.test/x *** no space in ~/x"


@pytest.mark.parametrize("broken", ["_download_size", "_plan"])
async def test_an_unexpected_failure_is_logged_once(
    broken: str, home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed update is one error and frees the CLI; a failed size read is a warning and the update goes on."""

    def fail(*_args: Any) -> None:
        """Fail in a way that the module does not handle."""
        raise RuntimeError("unexpected")

    _find(monkeypatch, fx=_fx(home, 'sleep 0.3; printf 1.1.0 > "$V"'))
    _newest(monkeypatch, "1.1.0")
    monkeypatch.setattr(cli_update, broken, fail)
    lost = "A task that nobody waits for any more failed"
    async with quiet_background(caplog) as expected:
        expected += [lost] if broken == "_plan" else []
        await cli_update.start_update("fx")
        await _until(lambda: not cli_busy.is_updating("fx"))
    assert cli_update.read_update("fx")["status"] == ("error" if broken == "_plan" else "updated")
    assert [record.message for record in caplog.records].count(lost) == 1


async def test_an_update_that_changes_nothing_is_not_a_success(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exit code 0 with the old version is ``unchanged``, and the updater's words explain it."""
    _find(monkeypatch, fx=_fx(home, "echo updates are off"))
    _newest(monkeypatch, "1.1.0")
    await cli_update.start_update("fx")
    result = await _finish("fx")
    assert (result["status"], result["version"], result["reason"]) == ("unchanged", "1.0.0", "updates are off")


async def test_a_cli_that_updated_itself_first_is_updated(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI's own updater can win the race; the newest version is then already there."""
    _find(monkeypatch, fx=_fx(home, "true"))
    _newest(monkeypatch, "1.0.0")
    await cli_update.start_update("fx")
    assert (await _finish("fx"))["status"] == "updated"


@pytest.mark.parametrize(("new", "stops"), [("2.1.0", 1), ("2.0.0", 0)])
async def test_a_claude_update_stops_the_kept_processes(
    new: str, stops: int, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a version change no kept process runs the old binary; with no change they stay."""
    version = home / "version"
    version.write_text("2.0.0", encoding="utf-8")
    body = f'if [ "$1" = update ]; then printf {new} > "{version}"; else cat "{version}"; fi'
    _find(monkeypatch, claude=_script(home / ".local/share/claude/versions/claude", body))
    _newest(monkeypatch, "2.1.0")
    stopped: list[tuple[str, str]] = []

    async def stop(provider_id: str) -> None:
        """Record the provider and the version that is installed at the stop.

        Args:
            provider_id: The provider whose kept CLIs stop.
        """
        stopped.append((provider_id, version.read_text(encoding="utf-8")))

    monkeypatch.setattr(kept_clis, "retire_provider", stop)
    await cli_update.start_update("claude-code")
    assert (await _finish("claude-code"))["version"] == new
    assert stopped == [("claude-code", new)] * stops


def _alive(pid: int) -> bool:
    """Tell whether a process exists.

    Args:
        pid: Its id.

    Returns:
        Whether it does.
    """
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, 0)
        return True
    return False


async def _until(ready: Callable[[], bool]) -> None:
    """Wait for a condition for at most five seconds.

    Args:
        ready: The condition.
    """
    for _ in range(250):
        if ready():
            return
        await asyncio.sleep(0.02)
    pytest.fail("the condition never became true")


async def test_a_slow_update_ends_with_all_its_processes(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the time limit, a child that ignores TERM ends too."""
    child = home / "child"
    _find(monkeypatch, fx=_fx(home, f"(trap '' TERM; while :; do sleep 0.1; done) & echo $! > '{child}'; wait"))
    _newest(monkeypatch, "1.1.0")
    monkeypatch.setattr(cli_update, "_UPDATE_SECONDS", 0.7)
    monkeypatch.setattr(cli_update, "_STOP_SECONDS", 0.2)
    await cli_update.start_update("fx")
    assert (await _finish("fx"))["status"] == "timeout"
    pid = int(child.read_text(encoding="utf-8"))
    await _until(lambda: not _alive(pid))


async def test_app_close_ends_a_running_update(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app leaves no updater behind."""
    child = home / "child"
    _find(monkeypatch, fx=_fx(home, f"echo $$ > '{child}'; exec sleep 30"))
    _newest(monkeypatch, "1.1.0")
    await cli_update.start_update("fx")
    await _until(lambda: child.exists() and child.read_text(encoding="utf-8").strip() != "")
    await asyncio.to_thread(cli_update.stop_updates)
    assert (await _finish("fx"))["status"] == "error"
    assert not _alive(int(child.read_text(encoding="utf-8")))


async def test_a_busy_cli_is_not_updated(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat turn, or background work of the CLI, refuses the update and starts nothing."""
    _find(monkeypatch, fx=_fx(home, "touch ran"))
    with cli_busy.turn("fx"):
        assert (await cli_update.start_update("fx"))["status"] == "busy"
    monkeypatch.setattr(kept_clis, "works", lambda provider_id: provider_id == "claude-code")
    assert (await cli_update.start_update("claude-code"))["status"] == "busy"
    assert cli_update._tasks == set()
    assert cli_update.read_update("fx")["status"] == "idle"


def test_a_turn_waits_out_no_update() -> None:
    """A turn that starts during an update gets an error, not a half-replaced binary."""
    assert cli_busy.begin_update("fx")
    try:
        assert not cli_busy.begin_update("fx")
        with pytest.raises(cli_busy.CliUpdatingError), cli_busy.turn("fx"):
            pytest.fail("the turn started")
    finally:
        cli_busy.end_update("fx")


class _Agent(acp_registry.RegistryProviderFactory):
    """An installed ACP agent with an old version."""

    def __init__(self, *, fresh: bool = True, error: bool = False) -> None:
        """Bind the fake.

        Args:
            fresh: Whether the index is recent.
            error: Whether the install fails.
        """
        super().__init__(acp_registry.Catalog(Path("unused")), {"id": "demo", "name": "Demo"})
        self.is_new, self.fresh, self.error = False, fresh, error

    def agent(self) -> dict[str, Any]:
        """Return the index entry.

        Returns:
            Version 2.0.0.
        """
        return {"id": "demo", "version": "2.0.0"}

    def installed(self) -> bool:
        """Tell whether version 2.0.0 is installed.

        Returns:
            Whether the update ran.
        """
        return self.is_new

    def installed_any_version(self) -> bool:
        """Tell whether some version is installed.

        Returns:
            Always ``True``.
        """
        return True

    def installed_versions(self) -> set[str]:
        """Return the older versions.

        Returns:
            Two versions that a text sort puts in the wrong order, and one that is not a version.
        """
        return {"1.9.0", "1.10.0", "nightly"}

    def index_is_fresh(self) -> bool:
        """Tell whether the index is recent.

        Returns:
            The fake's setting.
        """
        return self.fresh

    async def install(self) -> None:
        """Install 2.0.0, or fail.

        Raises:
            RegistryError: When the fake is set to fail.
        """
        if self.error:
            raise acp_registry.RegistryError("checksum_mismatch", "The checksum is wrong.")
        self.is_new = True


async def _no_refresh() -> list[Any]:
    """Skip the registry fetch.

    Returns:
        Nothing.
    """
    return []


async def test_a_registry_agent_updates_through_skynets_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet owns these installs; an old index says "unknown", not "current"."""
    _find(monkeypatch)
    monkeypatch.setattr(acp_registry, "refresh_providers", _no_refresh)
    agent = _Agent()
    monkeypatch.setitem(registry.PROVIDERS, "acp:demo", agent)
    [entry] = await cli_update.read_updates()
    assert (entry["id"], entry["latest"], entry["status"]) == ("acp:demo", "2.0.0", "available")
    assert entry["current"] == "1.10.0"
    agent.fresh = False
    [entry] = await cli_update.read_updates()
    assert (entry["current"], entry["latest"], entry["status"]) == ("1.10.0", None, "unknown")
    agent.fresh = True
    await cli_update.start_update("acp:demo")
    result = await _finish("acp:demo")
    assert (result["status"], result["version"]) == ("updated", "2.0.0")
    [entry] = await cli_update.read_updates()
    assert (entry["current"], entry["status"]) == ("2.0.0", "current")
    agent.fresh = False
    [entry] = await cli_update.read_updates()
    assert (entry["current"], entry["status"]) == ("2.0.0", "unknown")
    monkeypatch.setitem(registry.PROVIDERS, "acp:demo", _Agent(error=True))
    await cli_update.start_update("acp:demo")
    result = await _finish("acp:demo")
    assert (result["status"], result["reason"]) == ("error", "The checksum is wrong.")


@pytest.mark.parametrize(("installed", "error", "stops"), [(False, False, 1), (True, False, 0), (False, True, 0)])
async def test_a_registry_agent_update_stops_the_kept_processes(
    installed: bool, error: bool, stops: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An open chat must not keep the old version of an agent; a failed or needless update stops nothing."""
    agent = _Agent(error=error)
    agent.is_new = installed
    stopped: list[tuple[str, bool]] = []

    async def stop(provider_id: str) -> None:
        """Record the provider, and whether its new version is installed at the stop.

        Args:
            provider_id: The provider whose kept CLIs stop.
        """
        stopped.append((provider_id, agent.is_new))

    monkeypatch.setattr(kept_clis, "retire_provider", stop)
    await cli_update._update_acp(agent)
    assert stopped == [("acp:demo", True)] * stops


@pytest.mark.parametrize(
    ("line", "found"),
    [("21:17:10.196379,curl.29064,10185066,", (29064, 10185066)), ("time,,bytes_in,", None), ("", None)],
)
def test_nettop_lines(line: str, found: tuple[int, int] | None) -> None:
    """The process name can hold dots, and headers give nothing."""
    assert cli_update._nettop_bytes(line) == found


def test_download_sizes_come_from_the_release_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude reads its release manifest; a standalone Codex and a cask read the file size."""
    monkeypatch.setattr(cli_update.sys, "platform", "darwin")
    monkeypatch.setattr(cli_update.platform, "machine", lambda: "arm64")
    claude = "https://downloads.claude.ai/claude-code-releases/2.1.346/manifest.json"
    codex = "https://github.com/openai/codex/releases/download/rust-v0.177.4/codex-package-aarch64-apple-darwin.tar.gz"
    cask = "https://formulae.brew.sh/api/cask/antigravity-cli.json"
    agy = "https://storage.googleapis.com/antigravity-public/cli_mac_arm64.tar.gz"
    bodies = {claude: {"platforms": {"darwin-arm64": {"size": 319535184}}}, cask: {"url": agy}}
    sizes = {codex: "170807262", agy: "97826582"}

    def plan(source: str, *argv: str) -> cli_update._Plan:
        """Build an update whose command is ``argv``."""
        return cli_update._Plan(source=source, source_key="version", argv=argv)

    claude_update = plan("claude", "/bin/claude", "update")
    codex_update = plan("codex", "/bin/codex", "update")
    cask_update = plan(cask, "/opt/homebrew/bin/brew", "upgrade", "--cask", "antigravity-cli")
    monkeypatch.setattr(
        cli_update, "_cached_latest", lambda source, _key: {"claude": "2.1.346", "codex": "0.177.4"}.get(source)
    )
    # The fixture is offline: no size, and no error.
    assert [
        _download_size("claude-code", claude_update),
        _download_size("codex-cli", codex_update),
        _download_size("agy", cask_update),
    ] == [None, None, None]

    def get(url: str, **_kwargs: Any) -> httpx.Response:
        """Answer with a release file's JSON."""
        return httpx.Response(200, json=bodies[url], request=httpx.Request("GET", url))

    def head(url: str, **_kwargs: Any) -> httpx.Response:
        """Answer with a download's size."""
        return httpx.Response(200, headers={"content-length": sizes[url]}, request=httpx.Request("HEAD", url))

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "head", head)
    assert _download_size("claude-code", claude_update) == 319535184
    assert _download_size("codex-cli", codex_update) == 170807262
    assert _download_size("agy", cask_update) == 97826582
    assert _download_size("codex-cli", plan("codex", "/bin/npm", "install", "-g", "@openai/codex")) is None
    assert _download_size("agy", plan("codex", "/bin/agy", "update")) is None
    assert _download_size("claude-code", plan("no answer", "/bin/claude", "update")) is None


async def test_the_byte_count_covers_the_updater_and_its_children(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count adds the newest bytes of the updater's processes only, and leaves no watcher."""
    updater = await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", "sleep 30 & echo $!; wait", stdout=asyncio.subprocess.PIPE
    )
    assert updater.stdout is not None
    child = int(await updater.stdout.readline())
    lines = [
        "time,,bytes_in,",
        f"21:17:10.1,claude.{updater.pid},100,",
        f"21:17:10.1,curl.{child},2000,",
        f"21:17:10.1,Google Chrome.{os.getpid()},50000,",
        f"21:17:11.1,curl.{child},3000,",
    ]
    nettop = _script(home / "nettop", "\n".join([*(f"echo '{line}'" for line in lines), "exec sleep 30"]))
    monkeypatch.setattr(cli_update.shutil, "which", lambda *_a, **_k: str(nettop))
    job: dict[str, Any] = {}
    done = threading.Event()
    counter = threading.Thread(target=_count_bytes, args=(job, updater.pid, done), daemon=True)
    try:
        counter.start()
        await _until(lambda: job.get("bytes") == 3100)
        assert len(cli_update._watchers) == 1
    finally:
        done.set()
        await asyncio.to_thread(counter.join, 5)
        os.kill(child, 9)
        await updater.wait()
    assert not counter.is_alive()
    assert job["bytes"] == 3100
    assert cli_update._watchers == set()


@pytest.mark.parametrize("provider_id", ["fx", "acp:demo"])
async def test_windows_says_that_it_cannot_update_and_starts_nothing(
    provider_id: str, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user gets the reason and the manual command, and no updater, download or stop begins."""

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Fail when an update begins."""
        raise AssertionError("an update began on Windows")

    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    monkeypatch.setattr(acp_registry, "refresh_providers", _no_refresh)
    monkeypatch.setitem(registry.PROVIDERS, "acp:demo", _Agent())
    _find(monkeypatch, fx=_fx(home, f'touch "{home}/ran"'))
    _newest(monkeypatch, "1.1.0")
    entries = {entry["id"]: entry for entry in await cli_update.read_updates()}
    # Skynet installed the ACP agent, so the app has no command to show and must not ask the user to update it.
    assert "acp:demo" not in entries
    assert (entries["fx"]["status"], entries["fx"]["automatic"]) == ("available", False)
    monkeypatch.setattr(cli_busy, "begin_update", refuse)
    result = await cli_update.start_update(provider_id)
    assert (result["status"], result["version"]) == ("error", None)
    assert "Windows" in result["reason"]
    assert cli_update.read_update(provider_id) == result
    assert not cli_update._tasks
    assert not cli_busy.is_updating(provider_id)
    assert not (home / "ran").exists()


def test_windows_reads_a_version_with_the_system_variables(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Windows program needs the variables to start; a key of the app stays out."""
    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("APP_SECRET_KEY", "not-for-the-cli")
    tool = _script(home / "tool", 'echo "$SystemRoot" > "$0.root"\necho "$APP_SECRET_KEY" > "$0.key"\necho 1.2.3')
    assert cli_update._installed_version("codex-cli", str(tool)) == "1.2.3"
    assert (home / "tool.root").read_text(encoding="utf-8") == "C:\\Windows\n"
    assert (home / "tool.key").read_text(encoding="utf-8") == "\n"


# Writes to a file until it is stopped, as a CLI that hangs behind its ``.cmd`` file.
_BEATS = """import sys, time
for _ in range(600):
    with open(sys.argv[1], "a") as file:
        file.write("x")
    time.sleep(0.1)
"""


def _slow_version_ends_whole(shim: Path, beats: Path) -> None:
    """Check that a version read over its time limit ends together with the program that it started.

    Args:
        shim: The command, which starts the program that writes to ``beats``.
        beats: The file.
    """
    start = time.monotonic()
    assert cli_update._installed_version("codex-cli", str(shim)) is None
    assert time.monotonic() - start < 30
    size = beats.stat().st_size
    assert size > 0
    time.sleep(1)
    assert beats.stat().st_size == size


def test_windows_ends_a_slow_version_read_with_its_child(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time limit ends the program behind the command, which holds the output open."""
    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_update, "_VERSION_SECONDS", 2.0)
    script, beats = tmp_path / "slow.py", tmp_path / "beats"
    script.write_text(_BEATS, encoding="utf-8")
    _slow_version_ends_whole(_script(home / "codex", f'"{sys.executable}" "{script}" "{beats}"\nexit 0'), beats)


_real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")


@pytest.mark.windows
@_real_windows
def test_real_cmd_file_gives_its_version(tmp_path: Path) -> None:
    """A ``.cmd`` file starts a program that can use the network library and find the user's folders."""
    script, shim = tmp_path / "version.py", tmp_path / "codex.cmd"
    script.write_text(
        "import os, socket\n"
        "socket.socket().close()\n"
        "assert all(os.environ[name] for name in ('APPDATA', 'COMSPEC', 'PATHEXT', 'SYSTEMROOT', 'USERPROFILE'))\n"
        "print('codex-cli 1.2.3')\n",
        encoding="utf-8",
    )
    shim.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    assert cli_update._installed_version("codex-cli", str(shim)) == "1.2.3"


@pytest.mark.windows
@_real_windows
def test_real_slow_version_read_ends_with_its_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``cmd.exe`` is the direct child, and the program behind it ends too at the time limit."""
    monkeypatch.setattr(cli_update, "_VERSION_SECONDS", 4.0)
    script, beats, shim = tmp_path / "slow.py", tmp_path / "beats", tmp_path / "codex.cmd"
    script.write_text(_BEATS, encoding="utf-8")
    shim.write_text(f'@echo off\n"{sys.executable}" "{script}" "{beats}"\n', encoding="utf-8")
    _slow_version_ends_whole(shim, beats)


class _FakeEngine:
    """A running chat engine that answers the update calls from a script of states."""

    def __init__(self, *states: dict[str, Any] | T3EngineError) -> None:
        """Store the script.

        Args:
            *states: The answer or error of each call, in order.
        """
        self._states = list(states)
        self.calls: list[tuple[str, ...]] = []
        self.on_state: Callable[[str], object] = lambda _status: None

    def client(self) -> _FakeEngine:
        """Return the client, which is this object."""
        return self

    async def call(self, *args: str) -> dict[str, Any]:
        """Give the next answer.

        Args:
            *args: The group, the method and the account.

        Returns:
            The update state.

        Raises:
            T3EngineError: When the script has an error here.
        """
        self.calls.append(args)
        state = self._states.pop(0)
        if isinstance(state, T3EngineError):
            raise state
        self.on_state(state["status"])
        return state


def _engine(monkeypatch: pytest.MonkeyPatch, *states: dict[str, Any] | T3EngineError) -> _FakeEngine:
    """Run a fake engine with short polls.

    Args:
        monkeypatch: Replaces the engine.
        *states: See :class:`_FakeEngine`.

    Returns:
        The engine.
    """
    engine = _FakeEngine(*states)
    monkeypatch.setattr(cli_update, "get_engine", lambda: engine)
    monkeypatch.setattr(cli_update, "_POLL_SECONDS", 0.001)
    return engine


_RUNNING = {"status": "running", "message": None}


async def test_the_engine_tells_the_newest_version(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet asks the release source only for a CLI whose newest version the engine does not know."""
    _find(monkeypatch, fx=_fx(home, "true"))
    asked = _newest(monkeypatch, "1.3.0")
    row = {"account": "fx", "latestVersion": "1.2.0"}

    async def call(*_args: str) -> list[dict[str, Any]]:
        """Give the engine's accounts."""
        return [row]

    monkeypatch.setattr(cli_update, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call)))
    [entry] = await cli_update.read_updates()
    assert (entry["latest"], entry["status"], asked) == ("1.2.0", "available", [])
    row["latestVersion"] = None
    [entry] = await cli_update.read_updates()
    assert (entry["latest"], len(asked)) == ("1.3.0", 1)


async def test_the_engine_updates_a_cli_that_it_knows(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine does the whole update, and Skynet's own command does not run."""
    _find(monkeypatch, fx=_fx(home, f'touch "{home}/own"'))
    _newest(monkeypatch, "1.1.0")
    engine = _engine(monkeypatch, _RUNNING, _RUNNING, {"status": "updated", "message": "Provider updated."})
    engine.on_state = lambda status: (
        (home / "version").write_text("1.1.0", encoding="utf-8") if status == "updated" else None
    )
    await cli_update.start_update("fx")
    result = await _finish("fx")
    assert (result["status"], result["version"], result["reason"]) == ("updated", "1.1.0", None)
    assert engine.calls == [("providers", "startUpdate", "fx"), *[("providers", "updateState", "fx")] * 2]
    assert not (home / "own").exists()
    assert not cli_busy.is_updating("fx")


@pytest.mark.parametrize(
    ("states", "status", "reason"),
    [
        ([{"status": "failed", "message": "no space"}], "error", "no space"),
        ([_RUNNING, {"status": "busy", "message": "Active turns"}], "busy", None),
        ([_RUNNING, T3DisconnectedError("disconnected", "The engine stopped.")], "error", "The engine stopped."),
        ([T3DisconnectedError("disconnected", "No answer.")], "error", "No answer."),
    ],
)
async def test_a_bad_engine_update_starts_no_second_updater(
    states: list[Any], status: str, reason: str | None, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the engine got the update, Skynet's own command must not run beside it."""
    _find(monkeypatch, fx=_fx(home, f'touch "{home}/own"'))
    _newest(monkeypatch, "1.1.0")
    _engine(monkeypatch, *states)
    await cli_update.start_update("fx")
    result = await _finish("fx")
    assert (result["status"], result["reason"]) == (status, reason)
    assert not (home / "own").exists()
    assert not cli_busy.is_updating("fx")


async def test_a_cli_that_the_engine_cannot_update_keeps_its_own_path(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``unsupported`` starts nothing in the engine, so Skynet's own command runs."""
    _find(monkeypatch, fx=_fx(home, 'printf 1.1.0 > "$V"'))
    _newest(monkeypatch, "1.1.0")
    engine = _engine(monkeypatch, T3UnsupportedError("unsupported", "No update."))
    await cli_update.start_update("fx")
    assert (await _finish("fx"))["status"] == "updated"
    assert len(engine.calls) == 1


@pytest.mark.parametrize(
    ("ended", "status", "reason"),
    [
        (T3UnsupportedError("unsupported", "no registry agent"), "updated", None),
        ({"status": "updated", "message": None}, "updated", None),
        ({"status": "failed", "message": "no space left"}, "error", "no space left"),
    ],
)
async def test_the_engine_updates_its_own_copy_of_a_registry_agent(
    monkeypatch: pytest.MonkeyPatch, ended: dict[str, Any] | T3EngineError, status: str, reason: str | None
) -> None:
    """Skynet's install and the engine's are two copies, and a failure of the engine's copy shows.

    Args:
        monkeypatch: The patcher.
        ended: The engine's last answer.
        status: The status of the update.
        reason: The reason of a failure.
    """
    _find(monkeypatch)
    monkeypatch.setattr(acp_registry, "refresh_providers", _no_refresh)
    monkeypatch.setitem(registry.PROVIDERS, "acp:demo", _Agent())
    engine = _engine(monkeypatch, *([] if isinstance(ended, T3EngineError) else [_RUNNING]), ended)
    await cli_update.start_update("acp:demo")
    result = await _finish("acp:demo")
    assert (result["status"], result["version"], result.get("reason")) == (status, "2.0.0", reason)
    assert engine.calls[0] == ("providers", "startUpdate", "acp-demo")


class _LinuxEngine:
    """The engine in WSL, with Codex, a broken Claude Code and a CLI that is not there."""

    def __init__(self, ends: str) -> None:
        """Store the answers.

        Args:
            ends: How an update ends.
        """
        self.ends = ends
        self.calls: list[tuple[str, ...]] = []
        row = {"installed": True, "latestVersion": "1.2.0", "canUpdate": True, "updateCommand": "npm i -g codex"}
        self.codex: dict[str, Any] = {**row, "account": "codex", "installedVersion": "1.0.0"}
        self.rows = [
            self.codex,
            {**row, "account": "claudeAgent", "installedVersion": None, "canUpdate": False, "updateCommand": "by hand"},
            {**row, "account": "opencode", "installedVersion": None, "installed": False},
        ]

    def client(self) -> _LinuxEngine:
        """Return the client, which is this object."""
        return self

    async def call(self, *args: str) -> Any:
        """Answer a call; an update that works changes the version.

        Args:
            *args: The group, the method and its arguments.

        Returns:
            The accounts for a list, else the update state.
        """
        if args[1] == "list":
            return self.rows
        self.calls.append(args)
        if self.ends == "updated":
            self.codex["installedVersion"] = "1.2.0"
        return {"status": self.ends, "message": "what it said"}


@pytest.mark.parametrize(
    ("ends", "status", "version", "reason"),
    [
        ("updated", "updated", "1.2.0", None),
        ("unchanged", "unchanged", "1.0.0", "what it said"),
        ("failed", "error", "1.0.0", "what it said"),
        ("busy", "busy", None, None),
    ],
)
async def test_an_engine_in_wsl_tells_and_updates_the_clis_of_linux(
    ends: str, status: str, version: str | None, reason: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The versions and the update come from the engine, also on Windows, and no CLI of Windows is asked."""
    engine = _LinuxEngine(ends)
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(cli_update, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_update, "get_engine", lambda: engine)
    monkeypatch.setattr(cli_update, "find_cli", lambda *_a: pytest.fail("Windows was asked"))
    updates = {entry["id"]: entry for entry in await cli_update.read_updates()}
    assert set(updates) == {"codex-cli", "claude-code"}
    keys = ("current", "latest", "status", "automatic", "manual")
    assert [updates["codex-cli"][key] for key in keys] == ["1.0.0", "1.2.0", "available", True, None]
    assert [updates["claude-code"][key] for key in keys] == [None, "1.2.0", "unknown", False, "by hand"]
    await cli_update.start_update("codex-cli")
    result = await _finish("codex-cli")
    assert (result["status"], result["version"], result["reason"]) == (status, version, reason)
    assert engine.calls == [("providers", "startUpdate", "codex")]
    assert not cli_busy.is_updating("codex-cli")


async def test_an_engine_in_wsl_that_does_not_answer_gives_no_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The list is empty and an update fails; the CLI of Windows never takes the place of that of Linux."""
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    _engine(monkeypatch, *[T3DisconnectedError("disconnected", "The engine stopped.") for _ in range(3)])
    monkeypatch.setattr(cli_update, "find_cli", lambda *_a: pytest.fail("Windows was asked"))
    assert await cli_update.read_updates() == []
    await cli_update.start_update("fx")
    assert (await _finish("fx"))["status"] == "error"
