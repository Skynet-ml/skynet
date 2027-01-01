"""Tests of the copy of a Linux folder that a run reads, with a fake ``wsl.exe``."""

from __future__ import annotations

import json
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ...config import settings
from ...i18n_keys import I18nKey
from .. import wsl_engine, wsl_folder
from ..folder_tree import FolderTreeError, file_digest, folder_entries, folder_source_id, kept_paths, runs
from ..picked_folders import PICKED_FOLDERS_FILE
from .fake_wsl import DISTRO, PRELOAD, turn_on

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Give a picked folder in the fake Linux system.

    Args:
        monkeypatch: Pytest's patcher.
        tmp_path: Test directory.

    Returns:
        The folder, at its real path. Its name needs quotes in a shell.
    """
    linux, state = (tmp_path / "linux").resolve(), tmp_path / "state"
    linux.mkdir()
    state.mkdir()
    home = turn_on(monkeypatch, linux)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setattr(wsl_folder, "_homes", [])
    monkeypatch.setattr(wsl_folder, "_copies", {})
    monkeypatch.setattr(wsl_folder, "_retired", [])
    folder = home / "my 'app' $(touch pwned) `id`"
    folder.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([wsl_engine.windows_name(str(folder))]))
    return folder


def _fill(folder: Path) -> None:
    """Write files that each rule of the listing touches.

    Args:
        folder: The folder.
    """
    files = {
        "a.py": "a",
        "-C": "looks like an option",
        "@b": "looks like an archive",
        "שלום.txt": "text",
        "src/deep/b.txt": "b",
        "src/keep.log": "kept",
        "src/other.log": "left out",
        "src/.gitignore": "!keep.log\n.gitignore\n",
        ".gitignore": "*.log\nbuild/\n",
        "build/out.bin": "x",
        "build/.gitignore": "!*\n",
        "node_modules/p/i.js": "x",
        "env3/pyvenv.cfg": "",
        "env3/lib.py": "x",
        ".env": "KEY=secret",
        ".git/config": "x",
        "sub/.git": "gitdir: elsewhere",
        "sub/c.txt": "c",
    }
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    (folder / "empty").mkdir()
    (folder / "run.sh").write_text("#!/bin/sh\n")
    (folder / "run.sh").chmod(0o755)
    os.link(folder / "a.py", folder / "z-same.py")
    (folder / "link.txt").symlink_to("/etc/hosts")
    (folder / "linked").symlink_to("/etc")
    os.mkfifo(folder / "pipe")


@pytest.mark.parametrize("as_windows", [False, True])
def test_the_copy_has_the_same_files_and_id_as_the_folder(project: Path, tmp_path: Path, as_windows: bool) -> None:
    """The listing, the execute bits and the source id are those of the folder itself, for both forms of the path."""
    _fill(project)
    path = wsl_engine.windows_name(str(project)) if as_windows else str(project)
    target = tmp_path / "copy"

    wsl_folder.copy_to(path, target)

    assert folder_entries(target, None) == folder_entries(project, None)
    assert folder_source_id(target) == folder_source_id(project)
    on_disk = {file.relative_to(target).as_posix() for file in target.rglob("*") if file.is_file()}
    assert not {name for name in on_disk if ".env" in name or "node_modules" in name or "link" in name}
    assert not list(tmp_path.rglob("pwned"))
    wsl_folder.forget(target)
    assert not target.exists()


def test_the_execute_bits_come_from_linux_and_not_from_this_computer(project: Path, tmp_path: Path) -> None:
    """Windows has no execute bit, so the copy remembers which files have it."""
    _fill(project)
    target = tmp_path / "copy"
    wsl_folder.copy_to(str(project), target)
    (target / "run.sh").chmod(0o644)

    assert runs(target, "run.sh", 0o100644)
    assert not runs(target, "a.py", 0o100755)
    assert file_digest(target, "run.sh") == file_digest(project, "run.sh")
    wsl_folder.forget(target)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "relative/folder",
        "/home/../etc",
        "/home/./x",
        "/home//x",
        "/home/a\nb",
        "/home/a\\b",
        "/home/a\0b",
        f"\\\\wsl.localhost\\{DISTRO}",
        f"\\\\wsl.localhost\\{DISTRO}\\home\\..\\etc",
        "\\\\wsl.localhost\\Debian\\home\\x",
        "\\\\server\\share\\x",
        f"\\\\?\\UNC\\wsl.localhost\\{DISTRO}\\home",
        "C:\\Users\\x",
    ],
)
def test_a_path_that_can_lead_elsewhere_never_reaches_linux(project: Path, path: str) -> None:
    """A bad path, another system and a Windows path are refused without a question to Linux."""
    assert wsl_engine.linux_path(path) is None
    with pytest.raises(FolderTreeError, match="only a folder that you picked"):
        wsl_folder.checked(path)
    with pytest.raises(FolderTreeError, match="only a folder that you picked"):
        wsl_folder.local_copy(path)
    assert not (project.parents[1] / "calls").exists()


def test_each_name_of_the_engines_system_gives_the_same_linux_path(project: Path) -> None:
    """Both hosts and each letter case of the system count; the Linux part keeps its case."""
    for path in ("\\\\wsl$\\ubuntu\\home\\App\\", "//WSL.LOCALHOST/Ubuntu/home/App", "/home/App/"):
        assert wsl_engine.linux_path(path) == "/home/App"
    assert not wsl_engine.is_windows_name("\\\\server\\share")


def test_no_path_is_linux_while_the_engine_runs_on_windows(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an engine in WSL, no folder of WSL is read."""
    monkeypatch.setattr(settings, "engine_wsl_distro", "")
    assert wsl_engine.linux_path(wsl_engine.windows_name("/home/x")) is None
    with pytest.raises(FolderTreeError):
        wsl_folder.checked(str(project))


def test_only_a_picked_folder_is_read(project: Path) -> None:
    """A folder beside the picked one, a link out of it and a private part below it are refused."""
    other = project.parent / "other"
    other.mkdir()
    (project / "out").symlink_to(other)
    (project / ".git").mkdir()
    (project / "src").mkdir()
    (project.parent / "way-in").symlink_to(project)
    for path in (other, project / "out", project / ".git", project / "missing"):
        with pytest.raises(FolderTreeError, match="only a folder that you picked"):
            wsl_folder.checked(str(path))
    assert wsl_folder.checked(str(project / "src")) == str(project / "src")
    assert wsl_folder.checked(str(project.parent / "way-in")) == str(project)


def test_a_folder_that_becomes_a_link_after_the_check_is_refused(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing opens the checked folder itself."""
    other = project.parent / "other"
    other.mkdir()
    (other / "secret").write_text("x")
    real = str(project)
    project.rmdir()
    project.symlink_to(other)
    monkeypatch.setattr(wsl_folder, "checked", lambda path: real)
    with pytest.raises(FolderTreeError, match="did not give"):
        wsl_folder.copy_to(real, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("name", ["a:b", "a\\b", "line\nend", "ends.", "nul.txt", "a*", "tab\t"])
def test_a_name_that_windows_cannot_hold_stops_the_run_unless_it_is_ignored(
    project: Path, tmp_path: Path, name: str
) -> None:
    """A run never starts from a copy with a missing file."""
    (project / "bad").mkdir()
    (project / "bad" / name).write_text("x")
    with pytest.raises(FolderTreeError, match="Windows cannot use the name"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()

    (project / ".gitignore").write_text("bad/\n")
    wsl_folder.copy_to(str(project), tmp_path / "copy")
    wsl_folder.forget(tmp_path / "copy")


def test_names_that_differ_only_by_case_stop_the_run(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One of the two files would replace the other on Windows."""
    found = {"V": [], "D": [], "F": ["readme.md", "README.md"], "X": []}
    monkeypatch.setattr(wsl_folder, "_list", lambda real: found)
    with pytest.raises(FolderTreeError, match="Windows cannot tell"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")


def test_a_silent_linux_gives_a_reason_and_no_copy(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Linux system that does not start, or stops after the check, gives no partial copy."""
    (project.parents[1] / "broken").touch()
    with pytest.raises(FolderTreeError, match="did not give"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    monkeypatch.setattr(wsl_folder, "checked", lambda path: str(project))
    with pytest.raises(FolderTreeError, match="did not give"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_a_time_limit_ends_a_slow_linux(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Linux system that hangs does not hold the run."""
    monkeypatch.setattr(wsl_folder, "checked", lambda path: str(project))
    monkeypatch.setattr(wsl_engine, "script_command", lambda: ["/bin/sleep", "30"])
    monkeypatch.setattr(wsl_folder, "_LIST_SECONDS", 0.2)
    with pytest.raises(FolderTreeError, match="did not give"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")


@pytest.mark.parametrize("limit", ["_LIST_SECONDS", "_FETCH_SECONDS"])
def test_a_folder_that_takes_too_long_has_a_reason_of_its_own(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Linux answers, but not in the time for this folder. The user can make the folder smaller."""
    (project / "a.txt").write_text("a")
    monkeypatch.setattr(wsl_folder, limit, 0.001)
    with pytest.raises(wsl_folder.WslFolderError, match="took too long") as error:
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert error.value.code == I18nKey.LOCAL_WSL_FOLDER_SLOW
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("limit", ["_LIST_BYTES", "_FETCH_BYTES"])
def test_a_folder_over_the_limit_is_refused(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A cut list or a cut pack is never used."""
    for index in range(20):
        (project / f"file-{index}").write_text("x" * 100)
    monkeypatch.setattr(wsl_folder, limit, 60)
    with pytest.raises(FolderTreeError, match="too large"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("over", [False, True])
def test_only_what_a_run_keeps_counts_for_the_number_of_entries(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: bool
) -> None:
    """Empty files and folders have no bytes, so their number has its own limit, which ignored files do not use."""
    monkeypatch.setattr(wsl_folder, "_MOST_ENTRIES", 6)
    (project / ".gitignore").write_text("*.log\n")
    for index in range(20):
        (project / f"{index}.log").touch()
    # A rule file that leaves itself out is copied too, so it counts.
    (project / "sub").mkdir()
    (project / "sub/.gitignore").write_text(".gitignore\n")
    (project / "empty").mkdir()
    for index in range(3 if over else 2):
        (project / f"{index}.py").touch()
    target = tmp_path / "copy"
    if not over:
        wsl_folder.copy_to(str(project), target)
        assert folder_entries(target, None) == folder_entries(project, None)
        wsl_folder.forget(target)
        return
    fetched: list[list[str]] = []
    real = wsl_folder._fetch
    monkeypatch.setattr(wsl_folder, "_fetch", lambda *args: (fetched.append(sorted(args[1])), real(*args))[1])
    with pytest.raises(FolderTreeError, match="too large"):
        wsl_folder.copy_to(str(project), target)
    assert fetched == [[".gitignore", "sub/.gitignore"]], "only the rules are read"
    assert not target.exists()


def test_too_many_rule_files_are_not_read(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule files are copied before the rules are known, so their number has the same limit."""
    monkeypatch.setattr(wsl_folder, "_MOST_ENTRIES", 3)
    (project / ".gitignore").write_text("*\n")
    for index in range(3):
        (project / str(index)).mkdir()
        (project / str(index) / ".gitignore").touch()
    monkeypatch.setattr(wsl_folder, "_fetch", lambda *args: pytest.fail("no file may be read"))
    with pytest.raises(FolderTreeError, match="too large"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_large_rule_files_are_not_read_into_memory(project: Path, tmp_path: Path) -> None:
    """All ``.gitignore`` files together have a small limit, far below that of the folder."""
    (project / "sub").mkdir()
    for name in (".gitignore", "sub/.gitignore"):
        (project / name).write_text("#" * (wsl_folder._IGNORE_BYTES // 2 + 1))
    with pytest.raises(FolderTreeError, match=r"gitignore files in the folder .* are too large"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("change", ["gone", "link", "folder", "pipe", "parent"])
def test_a_file_that_changes_between_the_list_and_the_pack_stops_the_run(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Only the listed regular files, at their own places, may be in the pack."""
    (project / "a.txt").write_text("a")
    (project / "b.txt").write_text("b")
    (project / "src").mkdir()
    (project / "src" / "c.txt").write_text("c")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "c.txt").write_text("secret")
    listing = wsl_folder._list

    def change_after(real: str) -> dict[str, list[str]]:
        """List the folder, then change a file.

        Args:
            real: The folder.

        Returns:
            The list from before the change.
        """
        found = listing(real)
        if change == "parent":
            (project / "src").rename(tmp_path / "src")
            (project / "src").symlink_to(outside)
            return found
        (project / "b.txt").unlink()
        if change == "pipe":
            os.mkfifo(project / "b.txt")
        if change == "link":
            (project / "b.txt").symlink_to("/etc/hosts")
        if change == "folder":
            (project / "b.txt").mkdir()
            (project / "b.txt" / "c").write_text("c")
        return found

    monkeypatch.setattr(wsl_folder, "_list", change_after)
    with pytest.raises(FolderTreeError, match="changed during the read"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_a_parent_that_is_a_link_only_for_a_moment_stops_the_run(project: Path, tmp_path: Path) -> None:
    """The open file itself tells where it is, so a folder that comes back at once hides nothing."""
    (project / "src").mkdir()
    (project / "src" / "c.txt").write_text("c")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "c.txt").write_text("secret")
    folder, link, aside = (json.dumps(str(path)) for path in (project / "src", outside, tmp_path / "aside"))
    with (Path(settings.engine_wsl_root) / PRELOAD).open("a") as preload:
        preload.write(
            "const swapped = fs.openSync;\n"
            "fs.openSync = (path, ...rest) => {\n"
            f"  fs.renameSync({folder}, {aside}); fs.symlinkSync({link}, {folder});\n"
            "  try { return swapped(path, ...rest); }\n"
            f"  finally {{ fs.unlinkSync({folder}); fs.renameSync({aside}, {folder}); }}\n"
            "};\n"
        )
    with pytest.raises(FolderTreeError, match="changed during the read"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert (project / "src" / "c.txt").read_text() == "c"
    assert not (tmp_path / "copy").exists()


@pytest.mark.parametrize("grows", [True, False])
def test_a_file_that_changes_its_size_during_the_read(project: Path, tmp_path: Path, grows: bool) -> None:
    """A file that grows is cut at its first size, as in a folder of this computer. A shorter one stops the run."""
    (project / "a.txt").write_text("first")
    (project / "b.txt").write_text("next")
    change = 'fs.appendFileSync(file, "more")' if grows else "fs.truncateSync(file, 2)"
    with (Path(settings.engine_wsl_root) / PRELOAD).open("a") as preload:
        preload.write(
            f"const file = {json.dumps(str(project / 'a.txt'))}, {{ fstatSync }} = fs;\n"
            f"fs.fstatSync = (...args) => {{ const stat = fstatSync(...args); {change}; return stat; }};\n"
        )
    target = tmp_path / "copy"
    if grows:
        wsl_folder.copy_to(str(project), target)
        assert (project / "a.txt").read_text().startswith("firstmore")
        assert [(target / name).read_text() for name in ("a.txt", "b.txt")] == ["first", "next"]
    else:
        with pytest.raises(FolderTreeError, match="changed during the read"):
            wsl_folder.copy_to(str(project), target)
        assert not target.exists()


def test_more_names_of_one_file_count_for_the_limit(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each name needs its own room on this computer."""
    (project / "name-0").write_text("x" * 10_000)
    for index in range(1, 20):
        os.link(project / "name-0", project / f"name-{index}")
    monkeypatch.setattr(wsl_folder, "_FETCH_BYTES", 100_000)
    with pytest.raises(FolderTreeError, match="too large"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_no_node_in_the_runtime_folder_stops_the_run(project: Path, tmp_path: Path) -> None:
    """Only the engine's own Node reads the files."""
    (project / "a.txt").write_text("a")
    (Path(settings.engine_wsl_root) / "node").unlink()
    with pytest.raises(FolderTreeError, match="did not give the files"):
        wsl_folder.copy_to(str(project), tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_pages_share_a_copy_until_the_folder_changes(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh copy needs no question, an equal one stays, and a change gives a new copy."""
    (project / "a.txt").write_text("one")
    first = wsl_folder.local_copy(str(project))
    calls = project.parents[1] / "calls"
    asked = calls.read_text()
    assert wsl_folder.local_copy(wsl_engine.windows_name(str(project))) == first
    assert calls.read_text() == asked

    monkeypatch.setattr(wsl_folder, "_FRESH_SECONDS", 0.0)
    assert wsl_folder.local_copy(str(project)) == first
    (project / "a.txt").chmod(0o755)
    second = wsl_folder.local_copy(str(project))
    assert second != first
    # A page that started before the change can end its read.
    assert (first / "a.txt").read_text() == "one"
    monkeypatch.setattr(wsl_folder, "_GRACE_SECONDS", 0.0)
    (project / "a.txt").write_text("two")
    third = wsl_folder.local_copy(str(project))
    assert (third / "a.txt").read_text() == "two"
    assert not first.exists()
    wsl_folder.local_copy(str(project))
    assert len(list(wsl_folder._homes[0].iterdir())) == 1


def test_a_copy_stays_while_a_turn_reads_it(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long turn does not lose its files when the folder changes; the copy goes away after the turn."""

    class Reader:
        """Stand for the browser of a turn."""

    monkeypatch.setattr(wsl_folder, "_FRESH_SECONDS", 0.0)
    monkeypatch.setattr(wsl_folder, "_GRACE_SECONDS", 0.0)
    (project / "a.txt").write_text("one")
    first, reader = wsl_folder.local_copy(str(project)), Reader()
    wsl_folder.hold(first, reader)
    (project / "a.txt").write_text("two")
    wsl_folder.local_copy(str(project))
    wsl_folder.local_copy(str(project))
    assert (first / "a.txt").read_text() == "one"
    del reader
    wsl_folder.local_copy(str(project))
    assert not first.exists()


def test_a_failed_refresh_gives_no_old_copy(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When Linux stops, a page gets the reason and not files from before."""
    (project / "a.txt").write_text("one")
    wsl_folder.local_copy(str(project))
    monkeypatch.setattr(wsl_folder, "_FRESH_SECONDS", 0.0)
    (project.parents[1] / "broken").touch()
    with pytest.raises(FolderTreeError):
        wsl_folder.local_copy(str(project))
    with pytest.raises(FolderTreeError):
        wsl_folder.local_copy(str(project))


def test_a_slow_copy_does_not_hold_another_folder(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each folder waits only for its own copy, and two pages of one folder share it."""
    for name in ("slow", "quick"):
        (project / name).mkdir()
    started, go_on, copies = threading.Event(), threading.Event(), []
    real = wsl_folder.copy_to

    def copy_to(path: str, target: Path) -> str:
        """Hold the copy of one folder.

        Args:
            path: The folder.
            target: The copy.

        Returns:
            The version.
        """
        copies.append(path)
        if path.endswith("slow"):
            started.set()
            assert go_on.wait(20)
        return real(path, target)

    monkeypatch.setattr(wsl_folder, "copy_to", copy_to)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(wsl_folder.local_copy, str(project / "slow"))
        assert started.wait(20)
        second = pool.submit(wsl_folder.local_copy, str(project / "slow"))
        try:
            quick = pool.submit(wsl_folder.local_copy, str(project / "quick")).result(10)
            wsl_folder.hold(quick, started)
            assert not first.done()
        finally:
            go_on.set()
        assert first.result(20) == second.result(20)
    assert len(copies) == 2


def test_only_the_newest_copies_stay(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The copies do not fill the disk."""
    monkeypatch.setattr(wsl_folder, "_GRACE_SECONDS", 0.0)
    for index in range(wsl_folder._COPIES + 2):
        (project / f"p{index}").mkdir()
        wsl_folder.local_copy(str(project / f"p{index}"))
    wsl_folder.local_copy(str(project / f"p{index}"))
    assert len(list(wsl_folder._homes[0].iterdir())) == wsl_folder._COPIES


def test_kept_paths_applies_rules_of_a_folder_only_below_it() -> None:
    """A deeper file wins, and nothing below an ignored folder comes back."""
    folders = ["a", "b", "b/c"]
    files = ["x.log", "a/x.log", "b/c/keep.log"]
    ignores = {"": b"\xef\xbb\xbf*.log\nb/\n", "a": b"!x.log\n", "b": b"!*\n"}
    assert kept_paths(folders, files, (), ignores) == (["a"], ["a/x.log"])
