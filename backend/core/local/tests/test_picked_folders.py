"""Tests for the picked-folder check of the local folder routes (SKY-1007)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core.local.picked_folders import (
    MAX_PICKED_FOLDERS,
    PICKED_FOLDERS_FILE,
    folder_refusal,
    is_picked,
    record_picked,
)

# These roots exist only on a Mac; elsewhere the path is refused as not a folder.
_MAC_ROOTS = ("/Users", "/users/", "/Volumes", "/System", "/Library", "/private/etc")
on_mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS system folders")


def _pick(state_dir: Path, *folders: Path | str) -> str:
    """Write the picked-folder list as the desktop app does.

    Args:
        state_dir: The local state folder.
        folders: The picked folders.

    Returns:
        The state folder as a string, for :func:`is_picked`.
    """
    state_dir.mkdir(exist_ok=True)
    (state_dir / PICKED_FOLDERS_FILE).write_text(json.dumps([str(f) for f in folders]), encoding="utf-8")
    return str(state_dir)


@pytest.fixture
def picked(tmp_path: Path) -> Path:
    """Make a picked folder with a subfolder.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        The picked folder.
    """
    folder = tmp_path / "picked"
    (folder / "sub" / "deep").mkdir(parents=True)
    return folder


def test_a_picked_folder_and_any_folder_below_it_pass(tmp_path: Path, picked: Path) -> None:
    """Accept the entry itself and every folder below it."""
    state = _pick(tmp_path / "state", picked)
    assert is_picked(picked, state)
    assert is_picked(str(picked / "sub"), state)
    assert is_picked(picked / "sub" / "deep", state)


def test_a_folder_off_the_list_is_refused(tmp_path: Path, picked: Path) -> None:
    """Refuse a sibling, a parent, a name that only shares a prefix and a relative path."""
    (tmp_path / "other").mkdir()
    (tmp_path / "picked-2").mkdir()
    state = _pick(tmp_path / "state", picked)
    for path in (tmp_path / "other", tmp_path, tmp_path / "picked-2", Path("/"), "picked", "picked/sub"):
        assert not is_picked(path, state), path


def test_dot_dot_out_of_a_picked_folder_is_refused(tmp_path: Path, picked: Path) -> None:
    """Compare after ``resolve()``, so ``..`` cannot leave the entry."""
    (tmp_path / "other").mkdir()
    state = _pick(tmp_path / "state", picked)
    assert not is_picked(f"{picked}/sub/../../other", state)
    assert is_picked(f"{picked}/sub/../sub/deep", state)


def test_a_link_that_resolves_outside_a_picked_folder_is_refused(tmp_path: Path, picked: Path) -> None:
    """Refuse a link below the entry whose target is outside it, and accept one that stays inside."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (picked / "escape").symlink_to(outside)
    (picked / "inside").symlink_to(picked / "sub")
    state = _pick(tmp_path / "state", picked)
    assert not is_picked(picked / "escape", state)
    assert is_picked(picked / "inside", state)


def test_a_link_to_a_picked_folder_passes_because_it_resolves_inside(tmp_path: Path, picked: Path) -> None:
    """Resolve the entries too, so a link and its target compare equal."""
    alias = tmp_path / "alias"
    alias.symlink_to(picked)
    assert is_picked(alias / "sub", _pick(tmp_path / "state", picked))
    assert is_picked(picked / "sub", _pick(tmp_path / "state2", alias))


@pytest.mark.parametrize(
    "content",
    [None, "", "not json", '{"folders": []}', '[1, null, "relative"]', "[" * 100_000],
    ids=lambda c: "none" if c is None else f"len{len(c)}",
)
def test_a_missing_damaged_or_empty_list_refuses_every_path(tmp_path: Path, picked: Path, content: str | None) -> None:
    """Refuse every path when the list is missing, is not a list, or holds no usable entry."""
    state = tmp_path / "state"
    state.mkdir()
    if content is not None:
        (state / PICKED_FOLDERS_FILE).write_text(content, encoding="utf-8")
    assert not is_picked(picked, str(state))


def test_no_state_folder_or_a_bad_path_refuses(tmp_path: Path, picked: Path) -> None:
    """Refuse every path without a state folder, and a path that cannot resolve."""
    assert not is_picked(picked, "")
    state = _pick(tmp_path / "state", picked)
    assert not is_picked(f"{picked}/a\x00b", state)


def test_record_picked_adds_the_folder_once_and_keeps_the_newest(tmp_path: Path) -> None:
    """Check that record_picked resolves, deduplicates and caps the list, newest last."""
    state = tmp_path / "state"
    state.mkdir()
    folders = [tmp_path / f"f{i}" for i in range(MAX_PICKED_FOLDERS + 1)]
    for folder in folders:
        folder.mkdir()
        record_picked(str(folder), str(state))
    record_picked(str(folders[1]), str(state))
    stored = json.loads((state / PICKED_FOLDERS_FILE).read_text(encoding="utf-8"))
    assert len(stored) == MAX_PICKED_FOLDERS
    assert stored[-1] == str(folders[1].resolve())
    assert stored.count(str(folders[1].resolve())) == 1
    assert str(folders[0].resolve()) not in stored
    assert is_picked(folders[1], str(state))


@pytest.mark.parametrize("path", ["relative/path", "/no/such/folder"])
def test_record_picked_refuses_a_bad_path(tmp_path: Path, path: str) -> None:
    """Check that record_picked refuses a relative path or a missing folder.

    Args:
        tmp_path: Pytest's temporary directory.
        path: The bad path.
    """
    with pytest.raises(ValueError):
        record_picked(path, str(tmp_path))


@pytest.mark.parametrize(
    "path",
    ["/", "/etc", *(pytest.param(root, marks=on_mac) for root in _MAC_ROOTS)],
)
def test_record_picked_refuses_a_system_root(tmp_path: Path, path: str) -> None:
    """Check that record_picked refuses a root that holds every folder of the user's, in any case or alias.

    Args:
        tmp_path: Pytest's temporary directory.
        path: The broad root.
    """
    with pytest.raises(ValueError, match="too broad"):
        record_picked(path, str(tmp_path))
    assert not (tmp_path / PICKED_FOLDERS_FILE).exists()


def test_record_picked_refuses_the_home_folder_but_not_a_folder_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that record_picked refuses the home folder, also by its data-volume alias, and keeps a project in it.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.
    """
    home = tmp_path / "home"
    project = home / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    state = tmp_path / "state"
    aliases = [f"/System/Volumes/Data{home.resolve()}"] if sys.platform == "darwin" else []
    for path in (home, *aliases):
        with pytest.raises(ValueError, match="too broad"):
            record_picked(str(path), str(state))
    assert record_picked(str(project), str(state)) == project.resolve()


def test_folder_refusal_refuses_a_path_that_a_link_or_dot_dot_moves(tmp_path: Path, picked: Path) -> None:
    """Check that a path whose resolved folder differs from the given text is refused, and the real path passes.

    Args:
        tmp_path: Pytest's temporary directory.
        picked: A real folder.
    """
    link = tmp_path / "link"
    link.symlink_to(picked)
    assert folder_refusal(str(picked)) is None
    assert folder_refusal(f"{picked}/") is None
    for moved in (str(link), f"{picked}/sub/..", f"{picked}/./sub"):
        refusal = folder_refusal(moved)
        assert refusal is not None, moved
        assert "link or '..'" in refusal, moved
    with pytest.raises(ValueError, match="link or"):
        record_picked(str(link), str(tmp_path / "state"))
    assert not (tmp_path / "state" / PICKED_FOLDERS_FILE).exists()


def test_folder_refusal_refuses_library_and_hidden_home_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check that ~/Library and hidden home folders (and folders in them) are refused, in any case.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.
    """
    home = tmp_path / "home"
    for name in ("Library/Keychains", ".ssh", ".config/gh", "code/.hidden-ok"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for path in ("Library", "Library/Keychains", ".ssh", ".config/gh"):
        refusal = folder_refusal(str(home / path))
        assert refusal is not None, path
        assert "hidden setup" in refusal, path
    assert folder_refusal(str(home / "code" / ".hidden-ok")) is None
