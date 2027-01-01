"""Tests for the picked-folder check of the local folder routes (SKY-1007)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path, PureWindowsPath

import pytest

from core.config import settings
from core.local import picked_folders
from core.local.picked_folders import (
    MAX_PICKED_FOLDERS,
    PICKED_FOLDERS_FILE,
    folder_refusal,
    is_picked,
    record_chosen,
    record_picked,
)
from core.tests.windows_paths import make_junction, make_server_link, on_windows, short_name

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


def test_record_chosen_follows_a_link_and_keeps_the_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that the folder list of a paired browser can name a link, and opens no broad or relative folder.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.
    """
    home = (tmp_path / "home").resolve()
    project = home / "project"
    project.mkdir(parents=True)
    (home / ".ssh").mkdir()
    (home / "link").symlink_to(project)
    (home / "to-home").symlink_to(home)
    (home / "to-keys").symlink_to(home / ".ssh")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    state = str(tmp_path / "state")
    for path in ("project", str(home), str(home / "to-home"), str(home / "to-keys")):
        with pytest.raises(ValueError, match=r".+"):
            record_chosen(path, state)
    with pytest.raises(OSError, match="gone"):
        record_chosen(str(home / "gone"), state)
    assert not (tmp_path / "state" / PICKED_FOLDERS_FILE).exists()
    assert record_chosen(str(home / "link"), state) == project
    assert is_picked(str(project), state)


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


@pytest.fixture
def windows_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the folder checks the names of a usual Windows computer, without a look at the disk.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(picked_folders, "IS_WINDOWS", True)
    monkeypatch.setattr(picked_folders, "_canonical", lambda path: str(path).casefold())
    monkeypatch.setattr(Path, "home", lambda: PureWindowsPath("C:\\Users\\Dana"))
    for name in picked_folders._WINDOWS_CLOSED_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    monkeypatch.setenv("SystemRoot", "D:\\WinNT")
    monkeypatch.setenv("APPDATA", "E:\\Roaming")


@pytest.mark.parametrize(
    "path",
    [
        "C:\\",
        "c:\\",
        "Z:\\",
        "C:\\Users",
        "c:\\USERS",
        "C:\\Users\\Dana",
        "C:\\Users\\dana\\",
        "C:\\Users\\Other",
        "C:\\Windows",
        "C:\\Program Files",
        "C:\\Program Files (x86)",
        "C:\\ProgramData",
        "D:\\winnt",
        "E:\\roaming",
    ],
)
def test_a_broad_windows_folder_is_refused(windows_names: None, path: str) -> None:
    """Refuse each drive root, the profile folders and the system folders, in each case.

    Args:
        windows_names: The Windows names.
        path: The folder.
    """
    assert picked_folders.is_broad_root(path)


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\Dana\\.ssh",
        "C:\\Users\\Dana\\.SSH\\keys",
        "c:\\users\\dana\\.aws",
        "C:\\Users\\Dana\\appdata\\x",
        "C:\\Windows\\System32",
        "C:\\PROGRAM FILES\\Git",
        "D:\\WinNT\\Temp",
        "E:\\Roaming\\App",
    ],
)
def test_app_data_and_hidden_windows_folders_are_refused(windows_names: None, path: str) -> None:
    """Refuse the folders below the closed ones, in each case.

    Args:
        windows_names: The Windows names.
        path: The folder.
    """
    assert picked_folders._holds_app_data(path)


@pytest.mark.parametrize(
    "path", ["C:\\Users\\Dana\\code\\app", "C:\\Users\\Dana\\Library", "D:\\work", "C:\\WindowsApp"]
)
def test_a_windows_project_folder_may_be_offered(windows_names: None, path: str) -> None:
    """Accept a folder that only starts with the name of a closed one.

    Args:
        windows_names: The Windows names.
        path: The folder.
    """
    assert not picked_folders.is_broad_root(path)
    assert not picked_folders._holds_app_data(path)


@pytest.fixture
def windows_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Move the home folder out of the real one, because the temporary folder of Windows is in ``AppData``.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The home folder, with a project, ``.ssh`` and ``AppData``.
    """
    home = tmp_path / "Dana"
    for name in ("code/app", ".ssh", "AppData/Roaming", "AppData/Local"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    return home


@on_windows
@pytest.mark.parametrize(
    "path",
    [
        "C:\\",
        "%USERPROFILE%",
        "%USERPROFILE%\\.ssh",
        "%USERPROFILE%\\.SSH",
        "%APPDATA%",
        "%LOCALAPPDATA%",
        "%SystemRoot%",
        "%SystemRoot%\\System32",
        "%ProgramFiles%",
        "%ProgramData%",
        "C:\\Users",
        "C:\\Users\\Public",
        "\\\\localhost\\C$\\Windows",
        "\\\\?\\%USERPROFILE%\\code\\app",
        "%USERPROFILE%\\code\\..\\.ssh",
    ],
)
def test_real_windows_refuses_a_closed_folder(windows_home: Path, tmp_path: Path, path: str) -> None:
    """Refuse the grant and leave the picked list alone.

    Args:
        windows_home: The home folder.
        tmp_path: Pytest's temporary directory.
        path: The folder, with Windows variables.
    """
    folder = os.path.expandvars(path)
    assert "%" not in folder
    assert folder_refusal(folder)
    with pytest.raises(ValueError):
        record_picked(folder, str(tmp_path / "state"))
    assert not (tmp_path / "state").exists()


@on_windows
def test_real_windows_refuses_the_short_name_of_a_closed_folder(windows_home: Path, tmp_path: Path) -> None:
    """Compare the full path, so ``SSH~1`` is no way around the check.

    Args:
        windows_home: The home folder.
        tmp_path: Pytest's temporary directory.
    """
    short = windows_home / short_name(windows_home / ".ssh")
    assert folder_refusal(str(short))
    with pytest.raises(ValueError):
        record_picked(short, str(tmp_path / "state"))


@on_windows
def test_real_windows_refuses_a_junction_and_grants_a_project(windows_home: Path, tmp_path: Path) -> None:
    """Refuse a junction to ``.ssh``, also below a picked folder, and accept a normal project in each case.

    Args:
        windows_home: The home folder.
        tmp_path: Pytest's temporary directory.
    """
    project, state = windows_home / "code" / "app", str(tmp_path / "state")
    make_junction(project / "keys", windows_home / ".ssh")
    assert folder_refusal(str(project / "keys"))
    assert folder_refusal(str(project)) is None
    assert folder_refusal(str(project).upper()) is None
    record_picked(project, state)
    assert is_picked(str(project).upper(), state)
    assert not is_picked(project / "keys", state)


@pytest.mark.windows
def test_a_link_to_a_server_gets_no_grant_and_no_look(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse the grant, and skip such a folder in the picked list.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """
    state = _pick(tmp_path / "state", tmp_path / "door", tmp_path / "door" / "app")
    make_server_link(monkeypatch, tmp_path / "door", picked_folders)
    for path in (tmp_path / "door", tmp_path / "door" / "app"):
        assert folder_refusal(str(path)) == "The path is not a folder."
        assert not is_picked(path, state)


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make an engine data folder with a chat's own folder in its scratch folder.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Points the engine setting at the data folder.

    Returns:
        The scratch folder.
    """
    folder = tmp_path / "app" / "engine" / "scratch"
    (folder / "2027-01-01-chat").mkdir(parents=True)
    monkeypatch.setattr(settings, "engine_data_dir", str(folder.parent))
    return folder


def test_the_scratch_folder_of_the_engine_passes_without_a_pick(tmp_path: Path, scratch: Path) -> None:
    """Accept the folder for chats without a project, and each chat's folder in it."""
    state = _pick(tmp_path / "state")
    assert is_picked(scratch, state)
    assert is_picked(scratch / "2027-01-01-chat", state)
    # A local mode without a state folder still refuses every path.
    assert not is_picked(scratch, "")


def test_the_scratch_folder_opens_nothing_beside_it(tmp_path: Path, scratch: Path) -> None:
    """Refuse the engine's data, a name that only starts the same, and a way out with ``..``."""
    state = _pick(tmp_path / "state")
    data = scratch.parent
    for name in ("userdata", "scratch-other", "worktrees"):
        (data / name).mkdir()
        assert not is_picked(data / name, state)
    assert not is_picked(data, state)
    assert not is_picked(data.parent, state)
    assert not is_picked(scratch / ".." / "userdata", state)


def test_a_link_in_or_at_the_scratch_folder_opens_nothing(tmp_path: Path, scratch: Path) -> None:
    """Refuse a folder that a link in the scratch folder leads to, and a scratch folder that is itself a link."""
    state = _pick(tmp_path / "state")
    private = tmp_path / "private"
    private.mkdir()
    (scratch / "out").symlink_to(private)
    assert not is_picked(scratch / "out", state)
    scratch.rename(tmp_path / "moved")
    scratch.symlink_to(private)
    assert not is_picked(scratch, state)
    assert not is_picked(private, state)


@pytest.mark.parametrize("data", ["", "engine"])
def test_no_full_engine_folder_opens_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: str) -> None:
    """Refuse a ``scratch`` folder in the working folder when the engine's folder is not set or not absolute."""
    (tmp_path / data / "scratch").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "engine_data_dir", data)
    assert not is_picked(tmp_path / data / "scratch", _pick(tmp_path / "state"))
