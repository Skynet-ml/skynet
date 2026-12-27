"""Tests for the trash: nothing that the user deletes is lost."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from .. import trash


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Use a computer that is not a Mac, with an own data folder for the app.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The data folder.
    """
    monkeypatch.setattr(trash.sys, "platform", "linux")
    monkeypatch.setattr(trash.settings, "local_state_dir", str(tmp_path / "state"))
    return tmp_path / "state"


def _folder(path: Path) -> Path:
    """Make a folder with one file.

    Args:
        path: The folder.

    Returns:
        The folder.
    """
    path.mkdir(parents=True)
    (path / "a.txt").write_text(str(path), encoding="utf-8")
    return path


def test_the_app_trash_keeps_everything(state: Path, tmp_path: Path) -> None:
    """Two folders with one name both stay whole, and only the user can read them."""
    folders = [_folder(tmp_path / "one" / "tidy"), _folder(tmp_path / "two" / "tidy")]

    trash.move_to_trash(folders)

    assert not any(folder.exists() for folder in folders)
    kept = sorted(path.read_text(encoding="utf-8") for path in (state / "trash").glob("tidy-*/a.txt"))
    assert kept == sorted(map(str, folders))
    assert stat.S_IMODE((state / "trash").stat().st_mode) == 0o700


def test_a_linked_app_trash_is_refused(state: Path, tmp_path: Path) -> None:
    """The user's files never go to a folder that a link names."""
    folder = _folder(tmp_path / "tidy")
    state.mkdir()
    (state / "trash").symlink_to(_folder(tmp_path / "other"))

    with pytest.raises(OSError):
        trash.move_to_trash([folder])
    assert (folder / "a.txt").is_file()
    assert [path.name for path in (tmp_path / "other").iterdir()] == ["a.txt"]


def test_a_folder_that_cannot_move_stays_whole(state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A move to another drive fails; it is never a copy and a delete."""
    folder = _folder(tmp_path / "tidy")

    def other_drive(source: Path, target: Path) -> None:
        """Refuse the move as the system does between two drives.

        Args:
            source: The folder.
            target: Its new place.

        Raises:
            OSError: Always.
        """
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(Path, "rename", other_drive)
    with pytest.raises(OSError):
        trash.move_to_trash([folder])
    assert (folder / "a.txt").is_file()


def test_a_mac_uses_its_trash_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The command gets each path; a path that stays in its place is a failure."""
    calls: list[list[str]] = []

    def run(args: list[str], **options: Any) -> None:
        """Stand in for the command, which moves only the first folder.

        Args:
            args: The command.
            **options: Not used.
        """
        calls.append(args)
        if len(calls) == 1:
            Path(args[1]).rename(tmp_path / "trashed")

    command = tmp_path / "trash-command"
    command.touch()
    monkeypatch.setattr(trash.sys, "platform", "darwin")
    monkeypatch.setattr(trash, "_TRASH", str(command))
    monkeypatch.setattr(trash.subprocess, "run", run)
    one, two = _folder(tmp_path / "one"), _folder(tmp_path / "two")

    with pytest.raises(OSError):
        trash.move_to_trash([one, two])
    assert calls == [[str(command), str(one)], [str(command), str(two)]]
    assert (two / "a.txt").is_file()

    def hang(args: list[str], **options: Any) -> None:
        """Take too long.

        Args:
            args: The command.
            **options: Not used.

        Raises:
            subprocess.TimeoutExpired: Always.
        """
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(trash.subprocess, "run", hang)
    with pytest.raises(OSError):
        trash.move_to_trash([two])


def test_an_old_mac_moves_to_the_trash_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no command, the folder goes to the user's Trash folder."""
    (tmp_path / ".Trash").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(trash.sys, "platform", "darwin")
    monkeypatch.setattr(trash, "_TRASH", str(tmp_path / "none"))
    folder = _folder(tmp_path / "tidy")

    trash.move_to_trash([folder])

    assert not folder.exists()
    assert len(list((tmp_path / ".Trash").glob("tidy */a.txt"))) == 1
