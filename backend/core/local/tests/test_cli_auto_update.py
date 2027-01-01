"""Tests for the automatic CLI updates. No test starts an updater or a CLI."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ...config import settings
from .. import cli_auto_update, cli_update

_DAY = 24 * 3600


class _World:
    """The fake clock, versions and updater."""

    def __init__(self) -> None:
        """Start with one CLI that has a new version."""
        self.now = 1_000_000.0
        self.entry: dict[str, Any] = {"id": "fx", "latest": "1.1.0", "status": "available", "automatic": True}
        self.answer = "unchanged"
        self.started: list[str] = []


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _World:
    """Replace the clock and the updater, and turn the setting on.

    Args:
        monkeypatch: Replaces them.
        tmp_path: Holds the state file.

    Returns:
        The fakes.
    """
    world = _World()

    async def read_updates() -> list[dict[str, Any]]:
        """Return the one CLI.

        Returns:
            Its entry.
        """
        return [dict(world.entry)]

    async def start_update(provider_id: str) -> dict[str, Any]:
        """Record the start.

        Args:
            provider_id: The CLI.

        Returns:
            A running update, or a busy CLI.
        """
        world.started.append(provider_id)
        return {"status": "busy" if world.answer == "busy" else "running"}

    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_auto_update, "_POLL_SECONDS", 0)
    monkeypatch.setattr(cli_auto_update.time, "time", lambda: world.now)
    monkeypatch.setattr(cli_update, "read_updates", read_updates)
    monkeypatch.setattr(cli_update, "start_update", start_update)
    monkeypatch.setattr(cli_update, "read_update", lambda _id: {"status": world.answer})
    cli_auto_update.set_enabled(True)
    return world


async def test_a_version_waits_a_day_and_gets_two_tries(world: _World) -> None:
    """The first look only notes the version; a new version starts again."""
    await cli_auto_update.run_pass()
    world.now += _DAY - 1
    await cli_auto_update.run_pass()
    assert world.started == []
    world.now += 1
    await cli_auto_update.run_pass()
    await cli_auto_update.run_pass()
    assert world.started == ["fx"]
    for _ in range(3):
        world.now += _DAY
        await cli_auto_update.run_pass()
    assert world.started == ["fx", "fx"]
    world.entry["latest"] = "1.2.0"
    await cli_auto_update.run_pass()
    world.now += _DAY
    await cli_auto_update.run_pass()
    assert len(world.started) == 3


async def test_a_busy_cli_uses_no_try(world: _World) -> None:
    """A CLI that works in a chat gets its update at a later look."""
    await cli_auto_update.run_pass()
    world.now += _DAY
    world.answer = "busy"
    for _ in range(3):
        await cli_auto_update.run_pass()
    world.answer = "updated"
    await cli_auto_update.run_pass()
    assert len(world.started) == 4
    assert cli_auto_update._read()["clis"]["fx"]["tries"] == 1


@pytest.mark.parametrize("change", [{"status": "current"}, {"status": "unknown"}, {"automatic": False}])
async def test_only_a_trusted_newer_version_is_installed(change: dict[str, Any], world: _World) -> None:
    """A skipped version, a failed check and an install of another owner start nothing."""
    await cli_auto_update.run_pass()
    world.now += _DAY
    world.entry.update(change)
    await cli_auto_update.run_pass()
    assert world.started == []


async def test_the_setting_turns_it_off(world: _World) -> None:
    """With the setting off, no pass starts an update."""
    await cli_auto_update.run_pass()
    world.now += _DAY
    cli_auto_update.set_enabled(False)
    await cli_auto_update.run_pass()
    assert world.started == []
    cli_auto_update.set_enabled(True)
    await cli_auto_update.run_pass()
    assert world.started == ["fx"]


def test_the_default_applies_until_a_choice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A missing or a damaged file gives the default."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    assert cli_auto_update.enabled() is cli_auto_update.ENABLED_BY_DEFAULT
    (tmp_path / "cli-auto-update.json").write_text('{"enabled": 1, "clis": {"fx": 3}}', encoding="utf-8")
    assert cli_auto_update._read() == {"enabled": cli_auto_update.ENABLED_BY_DEFAULT, "clis": {}}


async def test_the_task_reads_versions_then_runs_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed pass does not end the task, and a stop does."""
    seen: list[str] = []
    done = asyncio.Event()

    async def run_pass() -> None:
        """Fail twice.

        Raises:
            RuntimeError: Always.
        """
        seen.append("pass")
        if len(seen) == 3:
            done.set()
        raise RuntimeError("no")

    for name in ("_VERSIONS_SECONDS", "_FIRST_PASS_SECONDS", "_PASS_SECONDS"):
        monkeypatch.setattr(cli_auto_update, name, 0)
    monkeypatch.setattr(cli_update, "read_versions", lambda: seen.append("versions"))
    monkeypatch.setattr(cli_auto_update, "run_pass", run_pass)
    updater = cli_auto_update.CliAutoUpdater()
    updater.start()
    await asyncio.wait_for(done.wait(), 5)
    updater.stop()
    assert seen[:3] == ["versions", "pass", "pass"]
    task = updater._task
    assert task is not None
    with pytest.raises(asyncio.CancelledError):
        await task
