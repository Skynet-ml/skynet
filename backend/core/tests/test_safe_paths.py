r"""Tests for the paths that stay below a root.

The simulated cases run the Windows branch on Unix. They replace only the functions that make one Windows call each, with
a small disk whose ``C:\`` is a scratch folder. The ``windows`` cases prove the same on real Windows.
"""

from __future__ import annotations

import ctypes
import errno
import ntpath
import os
import stat
import struct
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from core import safe_paths
from core.platform_compat import IS_WINDOWS
from core.tests.windows_paths import (
    cloud_folder,
    make_junction,
    make_server_link,
    on_windows,
    placeholder_mode,
    short_name,
)

_BAD_NAMES = [
    "",
    ".",
    "..",
    "..\\up",
    "a\\b",
    "a/b",
    "file.txt:stream",
    "file.txt::$DATA",
    "C:",
    "C:name",
    "name.",
    "name ",
    "name. .",
    ".git.",
    "NUL",
    "nul",
    "NUL.txt",
    "nul .txt",
    "CON",
    "PRN",
    "AUX.c",
    "COM1",
    "com9.log",
    "COM\u00b9",
    "LPT\u00b3.txt",
    "CONIN$",
    "CONOUT$",
    "a\x00b",
    "a\nb",
    "a?",
    "a*",
    "a|b",
    "<a>",
    'a"b',
]
_GOOD_NAMES = ["file.txt", ".git", ".env", "a b", "console", "nullable", "com10", "COM", "\u05e9\u05dc\u05d5\u05dd.txt"]
_BAD_ROOTS = [
    "\\\\server\\share\\work",
    "//server/share/work",
    "\\\\?\\C:\\work",
    "\\\\.\\C:\\work",
    "\\??\\C:\\work",
    "C:work",
    "C:",
    "\\work",
    "/work",
    "work",
    "",
    "C:\\work\\..\\other",
    "C:\\work\\.\\sub",
    "C:\\work\\\\sub",
    "C:\\work:stream",
    "C:\\work.",
    "C:\\work \\sub",
    "C:\\NUL",
]
_JUNCTION = 0xA000_0003
_CLOUD_TAGS = [0x9000_001A, 0x9000_101A, 0x9000_601A, 0x9000_F01A]
# A junction, a symbolic link, a link of WSL, an unknown kind that stands for another path, no tag, a failed read.
_LINK_TAGS = [_JUNCTION, 0xA000_000C, 0xA000_001D, 0x2000_0099, 0, None]
on_unix = pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")


class _Disk:
    r"""A small Windows disk for the tests on Unix, whose ``C:\`` is a scratch folder.

    A symbolic link on the scratch folder is a junction on this disk. Names compare without case, and ``short`` holds
    the short names. ``before_open`` runs once before a name is opened, so a test can change the disk at that moment.
    ``tags`` makes an entry a reparse point with this tag; None is a tag that cannot be read. A file whose name is in
    ``offline`` is only in the cloud, and the cloud program does not run.

    The first open of a file gives no content, because Windows does not promise it there for a cloud file.
    """

    def __init__(self, base: Path) -> None:
        """Make an empty disk.

        Args:
            base: The scratch folder.
        """
        self.base = base
        self.opened: dict[int, Path] = {}
        self.short: dict[str, str] = {}
        self.before_open: dict[str, Callable[[], object]] = {}
        self.blocked = 0
        self.tags: dict[str, int | None] = {}
        self.offline: set[str] = set()

    def _open(self, path: Path) -> int:
        """Open a real path, and a link as itself.

        Args:
            path: The real path.

        Returns:
            The descriptor.
        """
        flags = os.O_WRONLY if path.is_file() else os.O_RDONLY
        descriptor = os.open(os.devnull if path.is_symlink() else path, flags)
        self.opened[descriptor] = path
        return descriptor

    def open_path(self, path: str, access: int = 0, share: int = 0) -> int:
        """Stand in for ``_open_path``.

        Args:
            path: The Windows path.
            access: Ignored.
            share: Ignored.

        Returns:
            The descriptor.
        """
        return self._open(self.base.joinpath(*path[3:].split("\\")))

    def open_at(self, folder: int, name: str, access: int, share: int, disposition: int, options: int) -> int:
        """Stand in for ``_open_at``.

        Args:
            folder: The open folder.
            name: The name.
            access: Tells if the new file is for writing.
            share: Ignored.
            disposition: Open or make.
            options: Tells if a new entry is a folder.

        Returns:
            The descriptor.
        """
        if change := self.before_open.pop(name, None):
            change()
        parent = self.opened[folder]
        wanted = self.short.get(name, name).casefold()
        found = next((entry.name for entry in parent.iterdir() if entry.name.casefold() == wanted), None)
        if disposition == safe_paths._OPEN:
            if found is None:
                raise FileNotFoundError(errno.ENOENT, "Not found", name)
            return self._open(parent / found)
        if found is not None:
            raise FileExistsError(errno.EEXIST, "File exists", name)
        if options & safe_paths._DIRECTORY:
            (parent / name).mkdir()
            return self._open(parent / name)
        descriptor = os.open(parent / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        self.opened[descriptor] = parent / name
        return descriptor

    def reopen(self, descriptor: int, access: int, share: int) -> int:
        """Stand in for ``_reopen``.

        Args:
            descriptor: The open entry.
            access: Ignored.
            share: Ignored.

        Returns:
            The descriptor that gives the content.

        Raises:
            OSError: For a file that is only in the cloud.
        """
        path = self.opened[descriptor]
        if path.name in self.offline:
            raise OSError(errno.EIO, "The cloud file provider is not running")
        content = os.open(path, os.O_RDONLY)
        self.opened[content] = path
        return content

    def attributes(self, descriptor: int) -> int:
        """Stand in for ``_attributes``.

        Args:
            descriptor: The open entry.

        Returns:
            The reparse bit for a link and for an entry with a tag.
        """
        path = self.opened[descriptor]
        return safe_paths._REPARSE_POINT if path.is_symlink() or path.name in self.tags else 0

    def tag(self, descriptor: int) -> int:
        """Stand in for ``_tag``.

        Args:
            descriptor: The open entry.

        Returns:
            The tag.

        Raises:
            OSError: When the tag cannot be read.
        """
        tag = self.tags.get(self.opened[descriptor].name, _JUNCTION)
        if tag is None:
            raise OSError(errno.EIO, "The tag cannot be read")
        return tag

    def final_path(self, descriptor: int) -> str:
        """Stand in for ``_final_path``.

        Args:
            descriptor: The open entry.

        Returns:
            The Windows path.
        """
        return ntpath.join("\\\\?\\C:\\", *self.opened[descriptor].relative_to(self.base).parts)

    def names(self, folder: int) -> list[str]:
        """Stand in for ``_names``.

        Args:
            folder: The open folder.

        Returns:
            The names, with the two that Windows adds.
        """
        return [".", "..", *(entry.name for entry in self.opened[folder].iterdir())]

    def rename(self, descriptor: int, folder: int, target: str) -> None:
        """Stand in for ``_rename``, and refuse it ``blocked`` times as a virus scanner does.

        Args:
            descriptor: The open entry.
            folder: The open folder.
            target: The new name.

        Raises:
            PermissionError: While the disk is blocked.
        """
        if self.blocked:
            self.blocked -= 1
            raise PermissionError(errno.EACCES, "Access is denied")
        self.opened[descriptor].replace(self.opened[folder] / target)

    def mark_deleted(self, descriptor: int) -> None:
        """Stand in for ``_mark_deleted``.

        Args:
            descriptor: The open entry.
        """
        path = self.opened[descriptor]
        if path.is_dir() and not path.is_symlink():
            path.rmdir()
        else:
            path.unlink()


def _simulate(monkeypatch: pytest.MonkeyPatch, base: Path) -> _Disk:
    """Run the Windows branch of the module on a small disk.

    Args:
        monkeypatch: Pytest's patcher.
        base: The scratch folder that is the drive.

    Returns:
        The disk.
    """
    disk = _Disk(base)
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(safe_paths, "_REPLACE_WAITS", (0, 0, 0))
    calls = ("open_path", "open_at", "reopen", "attributes", "tag", "final_path", "names", "rename", "mark_deleted")
    for name in calls:
        monkeypatch.setattr(safe_paths, f"_{name}", getattr(disk, name))
    return disk


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Disk:
    r"""Give a simulated drive with ``C:\work`` and ``C:\outside``.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The disk.
    """
    (tmp_path / "work").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("secret")
    return _simulate(monkeypatch, tmp_path)


@pytest.fixture(params=[pytest.param("simulated", marks=on_unix), pytest.param("windows", marks=pytest.mark.windows)])
def place(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    """Give one folder for the simulated and the real Windows.

    Args:
        request: Holds the case.
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The folder for the test, and the root for the module. ``outside`` is next to it.
    """
    if request.param == "windows" and not IS_WINDOWS:
        pytest.skip("needs real Windows")
    (tmp_path / "work").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("secret")
    if request.param == "simulated":
        _simulate(monkeypatch, tmp_path)
        return tmp_path / "work", "C:\\work"
    return tmp_path / "work", str(tmp_path / "work")


def _link(link: Path, folder: Path) -> None:
    """Make a junction on Windows, and the link that stands for one elsewhere.

    Args:
        link: The path of the link.
        folder: Its target.
    """
    if IS_WINDOWS:
        make_junction(link, folder)
    else:
        link.symlink_to(folder)


def _read(root: str, rel: str) -> bytes:
    """Read a file below a root.

    Args:
        root: The root folder.
        rel: The path below it.

    Returns:
        The bytes.
    """
    with safe_paths.open_below(root, rel) as file:
        return file.read()


@pytest.mark.parametrize("name", _BAD_NAMES)
def test_a_name_that_windows_reads_as_another_path_is_refused(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Refuse parent parts, separators, streams, devices, and a dot or a space at the end.

    Args:
        monkeypatch: Pytest's patcher.
        name: The bad name.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    with pytest.raises(OSError, match="another path"):
        safe_paths.check_name(name)


@pytest.mark.parametrize("name", _GOOD_NAMES)
def test_a_plain_name_passes(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Keep names that only look like a refused one, and Hebrew names.

    Args:
        monkeypatch: Pytest's patcher.
        name: The good name.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    safe_paths.check_name(name)


@on_unix
def test_unix_keeps_every_name_and_root() -> None:
    """Do not refuse a file on Unix because Windows could not keep it."""
    for name in _BAD_NAMES:
        safe_paths.check_name(name)
    for root in _BAD_ROOTS:
        safe_paths.check_root(root)


@pytest.mark.parametrize("root", _BAD_ROOTS)
def test_a_root_that_is_not_a_plain_full_path_is_refused(monkeypatch: pytest.MonkeyPatch, root: str) -> None:
    """Refuse network, device and drive-relative roots, and refuse them before the disk is touched.

    Args:
        monkeypatch: Pytest's patcher.
        root: The bad root.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(safe_paths, "_open_path", lambda *_: pytest.fail("the disk was touched"))
    with pytest.raises(OSError):
        safe_paths.check_root(root)
    with pytest.raises(OSError):
        safe_paths.open_root(root)


@pytest.mark.parametrize("root", ["C:\\", "C:\\work", "c:/work/sub", "D:\\work\\"])
def test_a_full_path_on_a_drive_passes(monkeypatch: pytest.MonkeyPatch, root: str) -> None:
    """Accept both separators and one separator at the end.

    Args:
        monkeypatch: Pytest's patcher.
        root: The good root.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    safe_paths.check_root(root)


def test_read_write_rename_list_and_delete_work_with_hebrew_names(place: tuple[Path, str]) -> None:
    """Do the normal work below a root.

    Args:
        place: The folder and its root.
    """
    work, root = place
    name = "\u05e9\u05dc\u05d5\u05dd.txt"
    safe_paths.write_below(root, f"\u05ea\u05d9\u05e7\u05d9\u05d4/{name}", b"one", 0o644)
    safe_paths.write_below(root, f"\u05ea\u05d9\u05e7\u05d9\u05d4/{name}", b"two", 0o644)
    assert _read(root, f"\u05ea\u05d9\u05e7\u05d9\u05d4/{name}") == b"two"
    with safe_paths.parent_of(root, f"\u05ea\u05d9\u05e7\u05d9\u05d4/{name}") as (folder, last):
        assert safe_paths.list_names(folder) == [name]
        assert stat.S_ISREG(safe_paths.entry_mode(folder, last))
        safe_paths.replace_name(folder, last, "new.txt")
        assert safe_paths.list_names(folder) == ["new.txt"]
        safe_paths.remove_file(folder, "new.txt")
        assert safe_paths.list_names(folder) == []
    with safe_paths.parent_of(root, "\u05ea\u05d9\u05e7\u05d9\u05d4") as (folder, last):
        safe_paths.remove_folder(folder, last)
    assert list(work.iterdir()) == []


def test_a_folder_with_many_names_is_listed_whole(place: tuple[Path, str]) -> None:
    """List more names than one answer of Windows holds.

    Args:
        place: The folder and its root.
    """
    work, root = place
    names = {f"{number:04}-{'x' * 100}" for number in range(600)}
    for name in names:
        (work / name).touch()
    folder = safe_paths.open_root(root)
    try:
        assert set(safe_paths.list_names(folder)) == names
    finally:
        os.close(folder)


@pytest.mark.parametrize("rel", ["../outside/secret.txt", "sub/../../outside/secret.txt", "..", "", "sub//x", "./x"])
def test_a_path_with_parent_or_empty_parts_is_refused(place: tuple[Path, str], rel: str) -> None:
    """Refuse a path that climbs, on each system.

    Args:
        place: The folder and its root.
        rel: The bad path.
    """
    work, root = place
    (work / "sub").mkdir()
    with pytest.raises(OSError):
        _read(root, rel)
    with pytest.raises(OSError):
        safe_paths.write_below(root, rel, b"x", 0o644)


@pytest.mark.parametrize("rel", ["file.txt:stream", "file.txt::$DATA", "..\\outside\\secret.txt", "NUL", "file.txt."])
def test_windows_refuses_a_read_and_a_write_of_a_trick_name(place: tuple[Path, str], rel: str) -> None:
    r"""Refuse a stream, ``..\``, a device and a dot at the end, and change nothing.

    Args:
        place: The folder and its root.
        rel: The bad path.
    """
    work, root = place
    (work / "file.txt").write_text("kept")
    with pytest.raises(OSError):
        _read(root, rel)
    with pytest.raises(OSError):
        safe_paths.write_below(root, rel, b"x", 0o644)
    assert [entry.name for entry in work.iterdir()] == ["file.txt"]
    assert (work / "file.txt").read_text() == "kept"


def test_no_read_write_or_delete_goes_through_a_junction(place: tuple[Path, str]) -> None:
    """Refuse a junction on the way and as the root, and delete a junction without its target.

    Args:
        place: The folder and its root.
    """
    work, root = place
    outside = work.parent / "outside"
    _link(work / "door", outside)
    with pytest.raises(OSError):
        _read(root, "door/secret.txt")
    with pytest.raises(OSError):
        safe_paths.write_below(root, "door/new.txt", b"x", 0o644)
    with pytest.raises(OSError):
        os.close(safe_paths.open_root(root + "\\door"))
    with safe_paths.parent_of(root, "door") as (folder, name):
        assert stat.S_ISLNK(safe_paths.entry_mode(folder, name))
        with pytest.raises(OSError):
            safe_paths.remove_folder(folder, name)
    assert safe_paths.is_redirect(work / "door")
    (work / "tree").mkdir()
    _link(work / "tree" / "door", outside)
    with safe_paths.parent_of(root, "tree") as (folder, name):
        safe_paths.remove_tree(folder, name)
    assert not (work / "tree").exists()
    assert [entry.name for entry in outside.iterdir()] == ["secret.txt"]


def test_a_folder_that_becomes_a_junction_after_the_check_is_refused(
    place: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Swap a folder for a junction at the last moment before its open.

    Args:
        place: The folder and its root.
        monkeypatch: Pytest's patcher.
    """
    work, root = place
    (work / "sub").mkdir()
    (work / "sub" / "secret.txt").write_text("inside")
    assert _read(root, "sub/secret.txt") == b"inside"
    real = safe_paths._open_at

    def swap_first(folder: int, name: str, *rest: int, **options: bool) -> int:
        """Swap the folder, then open the name.

        Args:
            folder: The open folder.
            name: The name.
            *rest: The other arguments.
            **options: The keyword arguments.

        Returns:
            The descriptor.
        """
        if name == "sub" and not (work / "old").exists():
            (work / "sub").rename(work / "old")
            _link(work / "sub", work.parent / "outside")
        return real(folder, name, *rest, **options)

    monkeypatch.setattr(safe_paths, "_open_at", swap_first)
    with pytest.raises(OSError) as caught:
        _read(root, "sub/secret.txt")
    assert caught.value.errno == errno.ELOOP
    with pytest.raises(OSError):
        safe_paths.write_below(root, "sub/new.txt", b"x", 0o644)
    assert [entry.name for entry in (work.parent / "outside").iterdir()] == ["secret.txt"]


@on_unix
def test_a_short_name_is_refused(disk: _Disk) -> None:
    """Refuse the second name that Windows gives to a folder such as ``.git``.

    Args:
        disk: The simulated drive.
    """
    (disk.base / "work" / ".git").mkdir()
    (disk.base / "work" / ".git" / "config").write_text("x")
    disk.short["GIT~1"] = ".git"
    assert _read("C:\\work", ".git/config") == b"x"
    assert _read("C:\\work", ".GIT/CONFIG") == b"x"
    with pytest.raises(OSError, match="another place"):
        _read("C:\\work", "GIT~1/config")


@on_unix
@pytest.mark.parametrize("tag", _LINK_TAGS)
def test_a_reparse_point_that_can_be_a_link_is_refused(disk: _Disk, tag: int | None) -> None:
    """Refuse a file, a folder and a root whose tag stands for another path or is unknown.

    Args:
        disk: The simulated drive.
        tag: The tag.
    """
    work = disk.base / "work"
    (work / "door").mkdir()
    (work / "door" / "a.txt").write_text("a")
    (work / "file.txt").write_text("kept")
    disk.tags = {"door": tag, "file.txt": tag}
    for rel in ("door/a.txt", "file.txt"):
        with pytest.raises(OSError):
            _read("C:\\work", rel)
    with pytest.raises(OSError):
        safe_paths.write_below("C:\\work", "door/new.txt", b"x", 0o644)
    with pytest.raises(OSError):
        safe_paths.open_root("C:\\work\\door")
    with safe_paths.parent_of("C:\\work", "door") as (folder, name), pytest.raises(OSError):
        safe_paths.remove_folder(folder, name)
    assert [entry.name for entry in (work / "door").iterdir()] == ["a.txt"]


@on_unix
@pytest.mark.parametrize("tag", _CLOUD_TAGS)
def test_a_cloud_folder_works_as_a_normal_folder(disk: _Disk, tag: int) -> None:
    """Read, list, replace and delete in a OneDrive folder.

    Args:
        disk: The simulated drive.
        tag: The tag.
    """
    documents = disk.base / "work" / "Documents"
    documents.mkdir()
    (documents / "a.txt").write_text("cloud")
    disk.tags = {"work": tag, "Documents": tag, "a.txt": tag}
    assert _read("C:\\work", "Documents/a.txt") == b"cloud"
    assert _read("C:\\work\\Documents", "a.txt") == b"cloud"
    with safe_paths.parent_of("C:\\work", "Documents/a.txt") as (folder, name):
        assert safe_paths.list_names(folder) == ["a.txt"]
        assert stat.S_ISREG(safe_paths.entry_mode(folder, name))
    safe_paths.write_below("C:\\work", "Documents/a.txt", b"new", 0o644)
    assert (documents / "a.txt").read_bytes() == b"new"
    with safe_paths.parent_of("C:\\work", "Documents") as (folder, name):
        assert stat.S_ISDIR(safe_paths.entry_mode(folder, name))
        safe_paths.remove_tree(folder, name)
    assert not documents.exists()


@on_unix
def test_a_file_that_the_cloud_does_not_give_is_an_error(disk: _Disk) -> None:
    """Raise for a file that is only in the cloud, and never give empty content.

    Args:
        disk: The simulated drive.
    """
    (disk.base / "work" / "a.txt").write_text("cloud")
    disk.tags = {"a.txt": _CLOUD_TAGS[0]}
    disk.offline = {"a.txt"}
    with pytest.raises(OSError, match="provider is not running"):
        _read("C:\\work", "a.txt")
    assert (disk.base / "work" / "a.txt").read_text() == "cloud"


@on_unix
def test_the_second_open_must_give_the_same_file(disk: _Disk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a read when the open for the content gives another file.

    Args:
        disk: The simulated drive.
        monkeypatch: Pytest's patcher.
    """
    (disk.base / "work" / "a.txt").write_text("a")
    with safe_paths.parent_of("C:\\work", "a.txt") as (folder, name):
        secret = disk.base / "outside" / "secret.txt"
        monkeypatch.setattr(safe_paths, "_reopen", lambda *_rest: os.open(secret, os.O_RDONLY))
        with pytest.raises(OSError, match="another place"):
            safe_paths.open_file(folder, name)


@on_unix
@pytest.mark.parametrize(
    ("listed", "real", "linked"),
    [
        *((tag, tag, True) for tag in _LINK_TAGS if tag),
        *((tag, tag, False) for tag in _CLOUD_TAGS),
        # Python gives the tag 0 for a cloud file, so the entry itself decides.
        *((0, tag, True) for tag in _LINK_TAGS),
        *((0, tag, False) for tag in _CLOUD_TAGS),
    ],
)
def test_a_look_at_a_path_takes_only_a_link_for_a_link(
    disk: _Disk, monkeypatch: pytest.MonkeyPatch, listed: int, real: int | None, linked: bool
) -> None:
    """Tell a junction from a cloud folder for a path, a listed entry and the walk to a path.

    Args:
        disk: The simulated drive.
        monkeypatch: Pytest's patcher.
        listed: The tag in the result of ``lstat``.
        real: The tag that the entry itself gives.
        linked: Whether the entry is a link.
    """
    (disk.base / "work" / "door").mkdir()
    disk.tags = {"door": real}
    door = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x410, st_reparse_tag=listed)
    plain = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x10, st_reparse_tag=0)

    def readlink(path: str) -> str:
        """Fail as Windows does for a kind that it cannot read.

        Args:
            path: The path.

        Raises:
            ValueError: Always.
        """
        raise ValueError(path)

    fake = {**vars(os), "lstat": lambda path: door if path.endswith("door") else plain, "readlink": readlink}
    monkeypatch.setattr(safe_paths, "os", SimpleNamespace(**fake))
    assert safe_paths.is_redirect("C:\\work\\door") is linked
    # A listing always gives the real tag. Without a tag the entry counts as a link.
    assert safe_paths.stat_redirects(cast(os.stat_result, door)) is (linked or not listed)
    if linked:
        with pytest.raises(OSError, match="unknown kind"):
            safe_paths.check_links("C:\\work\\door\\a.txt")
    else:
        safe_paths.check_links("C:\\work\\door\\a.txt")


@on_unix
def test_a_path_whose_kind_cannot_be_read_counts_as_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stay closed when Windows does not open the entry for its tag.

    Args:
        monkeypatch: Pytest's patcher.
    """

    def refuse(*_rest: object) -> int:
        """Fail as a locked entry does.

        Args:
            *_rest: Ignored.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError(errno.EACCES, "Access is denied")

    door = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x410, st_reparse_tag=0)
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(safe_paths, "_open_path", refuse)
    monkeypatch.setattr(safe_paths, "os", SimpleNamespace(**{**vars(os), "lstat": lambda _path: door}))
    assert safe_paths.is_redirect("C:\\work\\door")


@on_windows
@pytest.mark.parametrize("mode", [1, 2], ids=["hidden", "shown"])
def test_windows_uses_a_real_cloud_folder(tmp_path: Path, mode: int) -> None:
    """Use a real cloud folder, and get an error for a file whose content is only in the cloud.

    Args:
        tmp_path: The scratch folder.
        mode: Whether Windows hides from Python that an entry is in the cloud.
    """
    root = tmp_path / "OneDrive"
    documents = root / "Documents"
    documents.mkdir(parents=True)
    data = b"cloud\r\n" * 20_000
    here, away = documents / "here.txt", documents / "away.txt"
    here.write_bytes(data)
    away.write_bytes(data)
    with cloud_folder(root, [here, documents], [away]), placeholder_mode(mode):
        if mode == 2:
            for path in (documents, here, away):
                opened = safe_paths._open_path(str(path), safe_paths._READ_ATTRIBUTES, safe_paths._SHARE_ALL)
                try:
                    assert safe_paths._attributes(opened) & safe_paths._REPARSE_POINT
                    assert safe_paths._tag(opened) & 0xFFFF_0FFF == 0x9000_001A
                finally:
                    os.close(opened)
        for path in (root, documents, here, away):
            assert not safe_paths.is_redirect(path)
            safe_paths.check_links(path)
        with os.scandir(documents) as entries:
            assert not any(safe_paths.stat_redirects(entry.stat(follow_symlinks=False)) for entry in entries)
        assert _read(str(root), "Documents/here.txt") == data
        assert _read(str(documents), "here.txt") == data
        with pytest.raises(OSError):
            _read(str(root), "Documents/away.txt")
        with safe_paths.parent_of(root, "Documents/here.txt") as (folder, name):
            assert sorted(safe_paths.list_names(folder)) == ["away.txt", "here.txt"]
            assert stat.S_ISREG(safe_paths.entry_mode(folder, name))
        safe_paths.write_below(root, "Documents/here.txt", b"new", 0o644)
        assert _read(str(root), "Documents/here.txt") == b"new"
        with safe_paths.parent_of(root, "Documents") as (folder, name):
            safe_paths.remove_tree(folder, name)
        assert not documents.exists()


@on_unix
def test_a_blocked_replace_is_tried_again(disk: _Disk) -> None:
    """Finish the replace when the other program lets go, and leave no file when it does not.

    Args:
        disk: The simulated drive.
    """
    disk.blocked = 2
    safe_paths.write_below("C:\\work", "a.txt", b"new", 0o644)
    assert (disk.base / "work" / "a.txt").read_bytes() == b"new"
    disk.blocked = 99
    with pytest.raises(PermissionError):
        safe_paths.write_below("C:\\work", "a.txt", b"late", 0o644)
    assert [entry.name for entry in (disk.base / "work").iterdir()] == ["a.txt"]
    assert (disk.base / "work" / "a.txt").read_bytes() == b"new"


def test_a_retry_stops_when_another_program_saved_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not undo a save that came between two tries.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(safe_paths, "_REPLACE_WAITS", (0, 0, 0))
    source, target = tmp_path / "new", tmp_path / "file"
    source.write_text("mine")
    target.write_text("old")
    tries = []

    def blocked(self: Path, _target: Path) -> Path:
        """Save as another program, then refuse the rename.

        Args:
            self: The source.
            _target: The target.

        Raises:
            PermissionError: Always.
        """
        tries.append(self)
        target.write_text("saved by another program")
        raise PermissionError(errno.EACCES, "Access is denied")

    monkeypatch.setattr(Path, "replace", blocked)
    with pytest.raises(PermissionError):
        safe_paths.replace_file(source, target)
    assert len(tries) == 1
    assert target.read_text() == "saved by another program"


def test_the_list_answer_and_the_rename_header_have_the_windows_layout() -> None:
    """Read a two-entry answer, and pin the offsets of the 64-bit structures."""
    first, second = "a.txt".encode("utf-16-le"), "\u05e9".encode("utf-16-le")
    entry = struct.pack("<I", 80) + bytes(56) + struct.pack("<II", len(first), 0) + first
    last = struct.pack("<I", 0) + bytes(56) + struct.pack("<II", len(second), 0) + second
    assert safe_paths._parse_names(entry.ljust(80, b"\0") + last) == ["a.txt", "\u05e9"]
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert safe_paths._RenameHeader.RootDirectory.offset == 8
        assert safe_paths._RENAME_NAME_AT == 20
        assert ctypes.sizeof(safe_paths._ObjectAttributes) == 48


@on_windows
def test_windows_refuses_a_real_short_name(tmp_path: Path) -> None:
    """Refuse the short name that the disk gave to a folder.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "long folder name").mkdir()
    (tmp_path / "long folder name" / "a.txt").write_text("x")
    short = short_name(tmp_path / "long folder name")
    with pytest.raises(OSError, match="another place"):
        _read(str(tmp_path), f"{short}/a.txt")


@on_windows
def test_windows_keeps_an_open_folder_in_its_place(tmp_path: Path) -> None:
    """Refuse a rename of a folder on the way while the module holds it.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "sub").mkdir()
    with safe_paths.parent_of(tmp_path, "sub/a.txt"), pytest.raises(PermissionError):
        (tmp_path / "sub").rename(tmp_path / "moved")


@on_windows
def test_windows_moves_a_folder_in_and_changes_the_case_of_a_name(tmp_path: Path) -> None:
    """Move a folder of the app into an open folder, then give it another case.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "work").mkdir()
    (tmp_path / "ready").mkdir()
    (tmp_path / "ready" / "a.txt").write_text("x")
    folder = safe_paths.open_root(tmp_path / "work")
    try:
        safe_paths.move_in(tmp_path / "ready", folder, "repo")
        safe_paths.change_case(folder, "repo", "Repo")
        assert safe_paths.list_names(folder) == ["Repo"]
    finally:
        os.close(folder)
    assert (tmp_path / "work" / "Repo" / "a.txt").read_text() == "x"


@on_unix
def test_a_short_name_is_refused_before_a_write_and_a_real_one_passes(disk: _Disk) -> None:
    """Refuse ``GIT~1`` when it stands for ``.git``, and keep it as a plain name when it does not.

    Args:
        disk: The simulated disk.
    """
    root = "C:\\work"
    safe_paths.check_names(root, "GIT~1/config")
    (disk.base / "work" / ".git").mkdir()
    (disk.base / "work" / "git~2").mkdir()
    disk.short["GIT~1"] = ".git"
    for rel in ("GIT~1/config", "GIT~1", "GIT~1/hooks/pre-commit", ".git/config:stream", "new/NUL"):
        with pytest.raises(OSError):
            safe_paths.check_names(root, rel)
    for rel in (".git/config", "git~2/a.txt", "new/a.txt"):
        safe_paths.check_names(root, rel)


def _links(monkeypatch: pytest.MonkeyPatch, links: dict[str, str]) -> list[str]:
    """Run ``check_links`` on made-up Windows links.

    Args:
        monkeypatch: Pytest's patcher.
        links: The full path of each link to its target. A path with ``missing`` in it does not exist.

    Returns:
        The paths that the module looks at, in order.
    """
    seen: list[str] = []

    def lstat(path: str) -> SimpleNamespace:
        """Show a link or a folder.

        Args:
            path: The path.

        Returns:
            The part of the result that the module reads.
        """
        seen.append(path)
        if "missing" in path:
            raise FileNotFoundError(path)
        if "cloud" in path:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x410, st_reparse_tag=0x9000_001A)
        if path in links:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x410, st_reparse_tag=0xA000_0003)
        return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x10, st_reparse_tag=0)

    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(
        safe_paths, "os", SimpleNamespace(fspath=os.fspath, lstat=lstat, readlink=lambda path: links[path])
    )
    return seen


@pytest.mark.parametrize(
    "target",
    [
        "\\\\server\\share",
        "//server/share",
        "\\\\?\\UNC\\server\\share",
        "\\??\\UNC\\server\\share",
        "\\\\.\\pipe\\a",
        "\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\",
        "D:\\hop",
        "..\\hop",
        "C:\\work\\door",
    ],
)
def test_a_link_to_a_server_is_refused_before_a_look_below_it(monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    """Refuse a link that leads to a server, also over a second link, and a link to itself.

    Args:
        monkeypatch: Pytest's patcher.
        target: Where the link leads.
    """
    server = "\\\\server\\share"
    seen = _links(monkeypatch, {"C:\\work\\door": target, "D:\\hop": server, "C:\\hop": server})
    with pytest.raises(OSError):
        safe_paths.check_links("C:\\work\\door\\a.png")
    assert not [path for path in seen if path.startswith("\\") or "a.png" in path]


def test_a_link_to_a_place_on_a_drive_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept a local link, a cloud folder and a missing path, and look at the place that a link names.

    Args:
        monkeypatch: Pytest's patcher.
    """
    seen = _links(monkeypatch, {"C:\\work\\door": "\\\\?\\D:\\data", "C:\\work\\near": "..\\other"})
    for path in ("C:\\work\\door\\a.png", "C:/work/near/b.png", "C:\\cloud\\c.png", "C:\\missing\\d.png"):
        safe_paths.check_links(path)
    assert {"D:\\data\\a.png", "C:\\other\\b.png", "C:\\cloud\\c.png"} <= set(seen)
    assert "C:\\missing\\d.png" not in seen


@on_windows
def test_windows_refuses_a_real_link_to_a_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a real link to a server, and accept a junction to a local folder.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """
    (tmp_path / "real").mkdir()
    make_junction(tmp_path / "near", tmp_path / "real")
    make_server_link(monkeypatch, tmp_path / "door")
    make_junction(tmp_path / "hop", tmp_path / "door")
    safe_paths.check_links(tmp_path / "near" / "a.txt")
    for path in (tmp_path / "door", tmp_path / "door" / "a.txt", tmp_path / "hop" / "a.txt"):
        with pytest.raises(OSError, match="full path on a drive"):
            safe_paths.check_links(path)


def test_a_name_that_windows_cannot_hold_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count UTF-16 units, as Windows does, so no name wraps to a short one.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    safe_paths.check_name("a" * 255)
    for name in ("a" * 256, "\U0001f600" * 128, "a" * 65_537):
        with pytest.raises(OSError, match="too long"):
            safe_paths.check_name(name)


def test_a_tree_with_names_that_only_windows_can_open_is_deleted(place: tuple[Path, str]) -> None:
    r"""Delete ``a.`` and ``NUL``, which a program makes with a ``\\?\`` path, and keep the target of a link.

    Args:
        place: The folder and its root.
    """
    work, root = place
    tree = Path(f"\\\\?\\{work}\\tree") if IS_WINDOWS else work / "tree"
    (tree / "a.").mkdir(parents=True)
    (tree / "a." / "NUL").write_text("x")
    _link(work / "tree" / "door", work.parent / "outside")
    with safe_paths.parent_of(root, "tree") as (folder, name):
        with pytest.raises(OSError, match="another path"):
            safe_paths.remove_tree(folder, "a.")
        safe_paths.remove_tree(folder, name)
    assert list(work.iterdir()) == []
    assert (work.parent / "outside" / "secret.txt").read_text() == "secret"


@pytest.mark.parametrize(("code", "calls"), [(0, [21]), (87, [21, 4]), (50, [21, 4]), (1, [21, 4]), (5, [21])])
def test_the_delete_falls_back_only_when_the_disk_cannot_free_the_name(
    monkeypatch: pytest.MonkeyPatch, code: int, calls: list[int]
) -> None:
    """Ask for the delete that frees the name, and use the classic one only on a disk that lacks it.

    Args:
        monkeypatch: Pytest's patcher.
        code: The Windows error of the first call; 0 for none.
        calls: The kinds of call that the module makes.
    """
    seen: list[int] = []

    def set_information(_handle: int, kind: int, _data: object, _size: int) -> bool:
        """Stand in for the Windows call.

        Args:
            _handle: Ignored.
            kind: The kind of information.
            _data: Ignored.
            _size: Ignored.

        Returns:
            Whether the call works.
        """
        seen.append(kind)
        return not code or kind == 4

    kernel32 = SimpleNamespace(SetFileInformationByHandle=set_information)
    monkeypatch.setattr(safe_paths, "_libraries", lambda: (kernel32, None))
    monkeypatch.setattr(safe_paths, "_handle", lambda descriptor: descriptor)
    monkeypatch.setattr(safe_paths, "_error", lambda _code=None: PermissionError(errno.EACCES, "Access is denied"))
    monkeypatch.setattr(ctypes, "get_last_error", lambda: code, raising=False)
    if code == 5:
        with pytest.raises(PermissionError):
            safe_paths._mark_deleted(3)
    else:
        safe_paths._mark_deleted(3)
    assert seen == calls


@on_windows
def test_windows_deletes_a_tree_with_a_read_only_file(tmp_path: Path) -> None:
    """Delete a tree such as a git repository, whose objects are read-only.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "repo" / "objects").mkdir(parents=True)
    (tmp_path / "repo" / "objects" / "one").write_text("x")
    (tmp_path / "repo" / "objects" / "one").chmod(stat.S_IREAD)
    with safe_paths.parent_of(tmp_path, "repo") as (folder, name):
        safe_paths.remove_tree(folder, name)
    assert list(tmp_path.iterdir()) == []


@on_windows
def test_windows_frees_a_deleted_name_while_a_program_holds_the_file(tmp_path: Path) -> None:
    """Make a new file at once with the name of a deleted file that a virus scanner still reads.

    Args:
        tmp_path: The scratch folder.
    """
    (tmp_path / "a.txt").write_text("old")
    with safe_paths.open_below(tmp_path, "a.txt") as held, safe_paths.parent_of(tmp_path, "a.txt") as (folder, name):
        safe_paths.remove_file(folder, name)
        os.close(safe_paths.create_file(folder, name))
        assert held.read() == b"old"
    assert (tmp_path / "a.txt").read_bytes() == b""
