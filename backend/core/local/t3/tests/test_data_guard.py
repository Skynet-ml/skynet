"""An engine start with data of the same, an older and a newer version."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ....config import settings
from ....platform_compat import IS_WINDOWS
from ... import wsl_engine
from ...tests.fake_wsl import turn_on
from .. import data_guard
from ..engine import T3Engine

Noted = Callable[[str], list[dict[str, Any]]]
Ship = Callable[[str, str], None]

OLD = ("a" * 40, "2026-01-01T00:00:00.000Z")
NEW = ("b" * 40, "2026-02-01T00:00:00.000Z")
NEWEST = ("c" * 40, "2026-03-01T00:00:00.000Z")


@pytest.fixture
def ship(engine_data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ship:
    """Put the fake engine in a bundle folder.

    Args:
        engine_data: The data folder of the engine.
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        A function that sets the version of the bundle.
    """
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    entry = shutil.copy(settings.engine_entry, bundle / "engine.mjs")
    monkeypatch.setattr(settings, "engine_entry", str(entry))

    def write(commit: str, date: str) -> None:
        """Write the version.

        Args:
            commit: The commit of the chat server.
            date: The time of the commit.
        """
        (bundle / "engine.json").write_text(json.dumps({"t3Commit": commit, "t3CommitDate": date}))

    return write


async def _run(expected: str = "ready") -> str | None:
    """Start the engine, wait for a state and stop it.

    Args:
        expected: The state.

    Returns:
        The message of that state.
    """
    engine = T3Engine()
    await engine.start()
    try:
        async with asyncio.timeout(20):
            while engine.status()["state"] != expected:  # noqa: ASYNC110 -- the state has no event
                await asyncio.sleep(0.01)
        message = engine.status()["message"]
        if expected == "ready":
            # The record follows the state.
            async with asyncio.timeout(20):
                while not _record(Path(settings.engine_data_dir)).get("ready"):  # noqa: ASYNC110 -- a file
                    await asyncio.sleep(0.01)
        return message
    finally:
        await engine.stop()


def _record(folder: Path) -> dict[str, Any]:
    """Read the version of a data folder.

    Args:
        folder: The folder.

    Returns:
        The record.
    """
    return json.loads((folder / "skynet-version.json").read_text())


async def test_the_first_and_the_same_version_start_without_a_copy(engine_data: Path, ship: Ship, noted: Noted) -> None:
    """An empty folder needs no copy, and the same version changes nothing."""
    ship(*OLD)
    await _run()
    assert _record(engine_data) == {"t3Commit": OLD[0], "t3CommitDate": OLD[1], "ready": True}
    await _run()
    assert len(noted("starts")) == 2
    assert not engine_data.with_name("engine-backup").exists()


async def test_a_newer_bundle_copies_the_data_first_and_keeps_one_copy(engine_data: Path, ship: Ship) -> None:
    """The copy holds the data and the version from before the update."""
    backup = engine_data.with_name("engine-backup")
    ship(*OLD)
    await _run()
    (engine_data / "worktrees").mkdir()
    (engine_data / "db").write_text("old")
    ship(*NEW)
    await _run()
    assert (backup / "db").read_text() == "old"
    assert _record(backup)["t3Commit"] == OLD[0]
    assert len((backup / "starts").read_text().splitlines()) == 1
    assert not (backup / "worktrees").exists()
    assert _record(engine_data)["t3Commit"] == NEW[0]
    (engine_data / "db").write_text("new")
    ship(*NEWEST)
    await _run()
    assert (backup / "db").read_text() == "new"
    assert sorted(path.name for path in engine_data.parent.iterdir()) == ["bundle", "engine", "engine-backup"]


async def test_data_without_a_version_gets_a_copy(engine_data: Path, ship: Ship) -> None:
    """Nobody knows which version wrote it."""
    (engine_data / "db").write_text("old")
    ship(*OLD)
    await _run()
    assert (engine_data.with_name("engine-backup") / "db").read_text() == "old"


async def test_newer_data_does_not_start(engine_data: Path, ship: Ship, noted: Noted) -> None:
    """The older engine never sees the data, and the state says what to do."""
    ship(*NEW)
    await _run()
    ship(*OLD)
    assert "Update the app" in str(await _run("failed"))
    assert len(noted("starts")) == 1
    assert _record(engine_data)["t3Commit"] == NEW[0]
    assert not engine_data.with_name("engine-backup").exists()


async def test_an_update_that_never_became_ready_still_protects_the_data(engine_data: Path, ship: Ship) -> None:
    """The data can be half converted: the old app must not open it, and a later update must not replace the copy."""
    ship(*OLD)
    await _run()
    (engine_data / "db").write_text("old")
    (engine_data / "exit-code").write_text("76")
    ship(*NEW)
    await _run("failed")
    (engine_data / "db").write_text("half converted")
    ship(*OLD)
    assert "Update the app" in str(await _run("failed"))
    (engine_data / "exit-code").unlink()
    ship(*NEWEST)
    await _run()
    assert (engine_data.with_name("engine-backup") / "db").read_text() == "old"


async def test_a_failed_copy_does_not_start(
    engine_data: Path, ship: Ship, noted: Noted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a copy the update has no way back, so the version from before stays recorded."""
    ship(*OLD)
    await _run()

    def full(*_args: object, **_kwargs: object) -> None:
        """Fail like a full disk."""
        raise OSError("No space left on device")

    monkeypatch.setattr(data_guard.shutil, "copytree", full)
    ship(*NEW)
    assert "disk space" in str(await _run("failed"))
    assert len(noted("starts")) == 1
    assert _record(engine_data)["t3Commit"] == OLD[0]


@pytest.fixture
def ship_wsl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ship:
    """Put the engine in the stand-in Linux system.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        A function that sets the version of the engine there.
    """
    turn_on(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    # The helper that waits for the end of a start reads the record here.
    monkeypatch.setattr(settings, "engine_data_dir", settings.engine_wsl_data)

    def write(commit: str, date: str) -> None:
        """Write the version.

        Args:
            commit: The commit of the chat server.
            date: The time of the commit.
        """
        version = {"t3Commit": commit, "t3CommitDate": date}
        Path(settings.engine_wsl_root, "engine.json").write_text(json.dumps(version))

    return write


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_an_update_in_wsl_copies_the_data_and_an_older_app_goes_back_to_windows(
    ship_wsl: Ship, tmp_path: Path
) -> None:
    """The data in Linux has the same protection as the data on this computer."""
    data = Path(settings.engine_wsl_data)
    ship_wsl(*OLD)
    await _run()
    assert _record(data) == {"t3Commit": OLD[0], "t3CommitDate": OLD[1], "ready": True}
    assert not data.with_name("engine-backup").exists()
    (data / "db file").write_text("old")
    (data / ".hidden").write_text("old")
    (data / "scratch").mkdir(exist_ok=True)
    ship_wsl(*NEW)
    await _run()
    backup = data.with_name("engine-backup")
    assert [(backup / name).read_text() for name in ("db file", ".hidden")] == ["old", "old"]
    assert _record(backup)["t3Commit"] == OLD[0]
    assert not (backup / "scratch").exists()
    (data / "db file").write_text("new")
    ship_wsl(*NEWEST)
    await _run()
    assert (backup / "db file").read_text() == "new"
    starts = (data / "starts").read_text()
    ship_wsl(*OLD)
    assert "Update the app" in str(await _run("failed"))
    assert (data / "starts").read_text() == starts
    assert _record(data)["t3Commit"] == NEWEST[0]
    assert json.loads((tmp_path / "wsl-engine-failed.json").read_text()) == {"distro": "Ubuntu"}


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_an_update_in_wsl_that_never_became_ready_keeps_the_good_copy(ship_wsl: Ship) -> None:
    """The data can be half converted, so a later update must not replace the copy."""
    data = Path(settings.engine_wsl_data)
    ship_wsl(*OLD)
    await _run()
    (data / "db").write_text("old")
    (data / "exit-code").write_text("76")
    ship_wsl(*NEW)
    await _run("failed")
    (data / "db").write_text("half converted")
    (data / "exit-code").unlink()
    ship_wsl(*NEWEST)
    await _run()
    assert (data.with_name("engine-backup") / "db").read_text() == "old"


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_linux_system_that_does_not_answer_gives_no_permission(ship_wsl: Ship, tmp_path: Path) -> None:
    """A record that nobody could read is not a missing record."""
    ship_wsl(*NEW)
    (tmp_path / "broken").touch()
    with pytest.raises(OSError, match="did not read"):
        data_guard.prepare_wsl()


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_failed_copy_in_wsl_keeps_the_version_from_before(ship_wsl: Ship) -> None:
    """Without a copy the update has no way back."""
    data = Path(settings.engine_wsl_data)
    ship_wsl(*OLD)
    data_guard.prepare_wsl()
    record = json.dumps({"t3Commit": OLD[0], "t3CommitDate": OLD[1], "ready": True})
    (data / "skynet-version.json").write_text(record)
    (data / "db").write_text("old")
    (data / "db").chmod(0)
    ship_wsl(*NEW)
    with pytest.raises(data_guard.DataGuardError, match="disk space"):
        data_guard.prepare_wsl()
    assert (data / "skynet-version.json").read_text() == record
    assert not data.with_name("engine-backup").exists()


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_copy_in_wsl_follows_a_link_in_place_of_the_folder(ship_wsl: Ship, tmp_path: Path) -> None:
    """The user can keep the data on another disk. An empty copy must not replace the good one."""
    data = Path(settings.engine_wsl_data)
    disk = tmp_path / "disk"
    disk.mkdir()
    (disk / "db").write_text("old")
    shutil.rmtree(data)
    data.symlink_to(disk)
    backup = data.with_name("engine-backup")
    wsl_engine.back_up(str(data), str(backup), set(), replace=True)
    assert (backup / "db").read_text() == "old"
