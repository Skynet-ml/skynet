"""The paths of an engine that runs in a Linux system of WSL. A fake ``wsl.exe`` takes the place of the real one."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ...config import settings
from ...platform_compat import IS_WINDOWS
from .. import wsl_engine
from ..picked_folders import PICKED_FOLDERS_FILE, engine_path
from .fake_wsl import turn_on

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Turn WSL on, with the folder ``app`` of the home folder as the only picked folder.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The home folder in the Linux system.
    """
    folder = tmp_path.resolve() / "linux"
    folder.mkdir()
    home = turn_on(monkeypatch, folder)
    (home / "app" / "it's here").mkdir(parents=True)
    (home / "other").mkdir()
    _pick(tmp_path, wsl_engine.windows_name(str(home / "app")))
    return home


def _pick(state: Path, *folders: str) -> None:
    """Write the picked folders.

    Args:
        state: The state folder of the app.
        *folders: The folders, as the desktop app writes them.
    """
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps(folders))


def _git(folder: Path, *args: str) -> None:
    """Run Git.

    Args:
        folder: Where it runs.
        *args: Its arguments.
    """
    who = ["-c", "user.name=Ada", "-c", "user.email=ada@example.test"]
    subprocess.run(["git", "-C", str(folder), *who, *args], check=True, capture_output=True)


def test_only_a_picked_linux_folder_opens(home: Path, tmp_path: Path) -> None:
    """The Linux system follows the links, and the result must be the picked folder or below it."""
    (home / "link-in").symlink_to(home / "app")
    (home / "app" / "link-out").symlink_to(home / "other")
    (home / "app2").mkdir()
    state = str(tmp_path)
    assert engine_path(str(home / "app"), state) == str(home / "app")
    assert engine_path(str(home / "app" / "it's here"), state) == str(home / "app" / "it's here")
    assert engine_path(str(home / "link-in"), state) == str(home / "app")
    for refused in (
        str(home / "app" / "link-out"),
        str(home / "app" / ".." / "other"),
        str(home / "app2"),
        str(home / "app" / "missing"),
        str(home),
        "app",
        "/",
        "C:\\code\\app",
        wsl_engine.windows_name(str(home / "app")),
        f"{home}/app\n",
        f"{home}/app\0",
    ):
        assert engine_path(refused, state) is None, refused
    assert engine_path(str(home / "app"), "") is None


def test_a_folder_of_another_linux_system_or_of_windows_does_not_open(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same path in another Linux system is another folder, and a picked Windows path opens nothing in Linux."""
    app = str(home / "app")
    _pick(tmp_path, wsl_engine.windows_name(app).replace("Ubuntu", "Debian"), app)
    assert engine_path(app, str(tmp_path)) is None


def test_no_answer_is_a_refusal(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Linux system that fails, hangs or is gone opens no folder."""
    app, state = str(home / "app"), str(tmp_path)
    (home.parent / "broken").touch()
    assert engine_path(app, state) is None
    with pytest.raises(OSError, match="did not make"):
        wsl_engine.make_scratch("c1")
    (home.parent / "broken").unlink()
    monkeypatch.setattr(wsl_engine, "_SECONDS", 0.0)
    assert engine_path(app, state) is None
    monkeypatch.setattr(wsl_engine, "_SECONDS", 20.0)
    monkeypatch.setattr(settings, "engine_wsl_exe", str(home / "missing.exe"))
    assert engine_path(app, state) is None


def test_a_worktree_of_a_picked_project_opens_but_not_a_folder_that_only_its_list_names(
    home: Path, tmp_path: Path
) -> None:
    """An agent can write the list of worktrees in its project, so the folder must name the project too."""
    state = str(tmp_path)
    for name in ("app", "other"):
        _git(home / name, "init", "-q")
        _git(home / name, "commit", "-q", "--allow-empty", "-m", "first")
        _git(home / name, "worktree", "add", "-q", str(home / f"{name}-tree"))
    (home / "app-tree" / "below").mkdir()
    assert engine_path(str(home / "app-tree" / "below"), state) == str(home / "app-tree" / "below")
    assert engine_path(str(home / "other-tree"), state) is None
    for name in ("app", "other"):
        (home / f"{name}-tree" / "a b.txt").write_text("text")
    assert engine_path(str(home / "app-tree" / "a b.txt"), state) == str(home / "app-tree" / "a b.txt")
    assert engine_path(str(home / "other-tree" / "a b.txt"), state) is None
    listed = home / "app" / ".git" / "worktrees" / "app-tree" / "gitdir"
    listed.write_text(f"{home}/other/.git\n")
    assert engine_path(str(home / "other"), state) is None


def test_a_chat_without_a_project_gets_a_folder_in_the_linux_system(home: Path) -> None:
    """The id of a chat cannot name another folder."""
    folder = wsl_engine.make_scratch("c1")
    assert folder == str(home / ".skynet" / "engine" / "scratch" / "c1")
    assert Path(folder).is_dir()
    for bad in ("..", ".", "", "../x", "a\nb"):
        with pytest.raises(OSError, match="usable id"):
            wsl_engine.make_scratch(bad)


def test_a_project_key_names_the_linux_system(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two Linux systems and Windows can each have the same path."""
    assert wsl_engine.project_key("/home/ada/app") == "\\\\wsl.localhost\\Ubuntu\\home\\ada\\app"
    monkeypatch.setattr(settings, "engine_wsl_distro", "")
    assert wsl_engine.project_key(home) == str(home)


_T3 = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\T3Tools"


@pytest.mark.parametrize(
    ("keys", "managed"),
    [
        ({"Policies": ["HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies\\Other"]}, False),
        ({"Policies": [_T3], "T3Tools": [f"{_T3}\\Other"]}, False),
        ({"Policies": [_T3], "T3Tools": [f"{_T3}\\T3Code"], "T3Code": [f"{_T3}\\T3Code\\Clients"]}, False),
        ({"Policies": [_T3], "T3Tools": [f"{_T3}\\T3Code"], "T3Code": ["    Made    REG_SZ    up"]}, True),
        ({"Policies": [_T3], "T3Tools": [f"{_T3}\\T3Code"], "T3Code": [f"{_T3}\\T3Code\\Unknown"]}, True),
        # Windows lists the key but does not show it.
        ({"Policies": [_T3]}, True),
        ({}, True),
    ],
)
def test_a_policy_of_windows_or_no_answer_counts_as_managed(
    home: Path, keys: dict[str, list[str]], managed: bool
) -> None:
    """Only a clear list of the registry without a T3 value lets the engine start in the Linux system.

    Args:
        home: The home folder in the Linux system.
        keys: The lines that the registry shows for each key.
        managed: The expected answer.
    """
    registry = home.parent / "registry"
    (registry / "Policies").unlink()
    for name, lines in keys.items():
        (registry / name).write_bytes("\r\n".join(["", *lines, ""]).encode())
    assert wsl_engine.is_managed() is managed


def test_a_policy_file_counts_as_managed(home: Path) -> None:
    """The file of a policy is enough, whatever it holds."""
    assert not wsl_engine.is_managed()
    (home.parent / "policy.json").touch()
    assert wsl_engine.is_managed()
