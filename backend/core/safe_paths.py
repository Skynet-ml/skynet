r"""Open, list, replace or delete a path below a root folder, and never leave the root.

Each folder on the way is opened from the open folder above it, and no part may be a link. So a folder that becomes a
link after a check cannot lead a read or a write out of the root.

On Unix this is ``dir_fd`` with ``O_NOFOLLOW``. Python has neither on Windows, so there the module calls ``NtCreateFile``,
which also opens a name from an open folder, and it adds the checks that only Windows needs:

- A name that Windows can read as another name, a stream or a device is refused (:func:`check_name`).
- A symbolic link, a junction and every other reparse point that stands for another path is refused, and so is one of
  an unknown kind. A user makes a junction without admin rights. A OneDrive file or folder is a reparse point too, but
  it stands for itself, so it passes.
- After each open, Windows gives the real path of the open file. It must be the asked name in the open folder. This
  refuses a short name such as ``GIT~1``, which is a second name for ``.git``.
- An open that follows no link may not give the content of a OneDrive file that is only in the cloud. So after the link
  check, a read opens the same file again from its handle, and Windows gives the content or an error.

A folder is an ``int`` descriptor on both systems, so ``os.close``, ``os.dup`` and ``os.fstat`` work on it. File modes
have no effect on Windows: there, the access list of the user's profile folder limits who can read a file.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import io
import ntpath
import os
import re
import shutil
import stat
import time
from collections.abc import Callable, Generator
from ctypes import wintypes
from functools import cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from .platform_compat import IS_WINDOWS, msvcrt

StrPath = str | os.PathLike[str]

_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)
_FOLDER_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NO_FOLLOW

# A virus scanner or an indexer can hold a new file for a moment, and Windows then refuses to rename it.
_REPLACE_WAITS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.4)

# Windows reads these as devices in every folder, also with an extension ("NUL.txt") or a space before it.
_DEVICE_NAME = re.compile(
    r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\..*)?", re.IGNORECASE | re.DOTALL
)
_BAD_CHARACTER = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_DRIVE_ROOT = re.compile(r"[A-Za-z]:\\")

# ``stat`` has this name only on Windows.
_REPARSE_POINT = 0x400
# Windows sets this bit in the tag of a reparse point that stands for another path. A cloud file does not have it.
_NAME_SURROGATE = 0x2000_0000
# The same limit as on Linux.
_LINKS_MAX = 40
# In UTF-16 units. Windows cannot hold a longer name.
_NAME_MAX = 255
# Values from the Windows headers (winnt.h, ntifs.h, winbase.h).
_DELETE = 0x0001_0000
_READ_ATTRIBUTES = 0x80
_SYNCHRONIZE = 0x0010_0000
_GENERIC_READ = 0x0012_0089
_GENERIC_WRITE = 0x0012_0116
_SHARE_READ_WRITE = 0x3
_SHARE_ALL = 0x7
_OPEN = 1
_CREATE = 2
_DIRECTORY = 0x1
_NOT_DIRECTORY = 0x40
_SYNCHRONOUS = 0x20
_BACKUP_INTENT = 0x4000
_OPEN_REPARSE_POINT = 0x0020_0000
_CASE_INSENSITIVE = 0x40
_NT_RENAME = 10
_DISPOSITION_INFO = 4
_DISPOSITION_INFO_EX = 21
# Delete now, free the name although another program holds the file, and also delete a read-only file.
_DELETE_NOW = 0x1 | 0x2 | 0x10
# A disk such as FAT, or an old Windows, gives one of these for ``_DISPOSITION_INFO_EX`` or its flags.
_NOT_SUPPORTED = (1, 50, 87)
_BASIC_INFO = 0
_ATTRIBUTE_TAG_INFO = 9
_FULL_DIRECTORY_INFO = 14
_FULL_DIRECTORY_RESTART_INFO = 15
_ERROR_NO_MORE_FILES = 18
_OPEN_EXISTING = 3
_FLAG_BACKUP_SEMANTICS = 0x0200_0000
_FLAG_OPEN_REPARSE_POINT = 0x0020_0000
_LIST_BUFFER = 64 * 1024
# In FILE_FULL_DIR_INFO, the length of the name is at byte 60 and the name starts at byte 68.
_NAME_LENGTH_AT = 60
_NAME_AT = 68


class _UnicodeString(ctypes.Structure):
    """``UNICODE_STRING``: a name, with its length in bytes."""

    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", wintypes.LPWSTR),
    ]


class _ObjectAttributes(ctypes.Structure):
    """``OBJECT_ATTRIBUTES``: a name and the open folder it starts from."""

    _fields_ = [
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IoStatusBlock(ctypes.Structure):
    """``IO_STATUS_BLOCK``: the result of a native call."""

    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_void_p)]


class _BasicInfo(ctypes.Structure):
    """``FILE_BASIC_INFO``: the times and the attributes of an open file."""

    _fields_ = [
        ("CreationTime", ctypes.c_int64),
        ("LastAccessTime", ctypes.c_int64),
        ("LastWriteTime", ctypes.c_int64),
        ("ChangeTime", ctypes.c_int64),
        ("FileAttributes", wintypes.DWORD),
    ]


class _TagInfo(ctypes.Structure):
    """``FILE_ATTRIBUTE_TAG_INFO``: the attributes and the reparse tag of an open file."""

    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


class _RenameHeader(ctypes.Structure):
    """``FILE_RENAME_INFORMATION`` up to its name, which follows ``FileNameLength`` with no gap."""

    _fields_ = [
        ("ReplaceIfExists", wintypes.BOOLEAN),
        ("RootDirectory", wintypes.HANDLE),
        ("FileNameLength", ctypes.c_uint32),
    ]


_RENAME_NAME_AT = _RenameHeader.FileNameLength.offset + ctypes.sizeof(ctypes.c_uint32)


def check_name(name: str) -> None:
    r"""Refuse a file or folder name that Windows can read as something else.

    On Unix every name is only a name, so this does nothing there.

    Args:
        name: One part of a path.

    Raises:
        OSError: On Windows, for ``.``, ``..``, an empty name, a separator, ``:`` (``file.txt:stream``), a character
            that Windows does not allow, a dot or a space at the end, a device such as ``NUL`` or ``COM1.txt``, and a
            name that is too long.
    """
    if not IS_WINDOWS:
        return
    if len(name.encode("utf-16-le", "surrogatepass")) > 2 * _NAME_MAX:
        raise OSError(errno.ENAMETOOLONG, "The name is too long for Windows", name)
    if not name or name[-1] in ". " or _BAD_CHARACTER.search(name) or _DEVICE_NAME.fullmatch(name):
        raise OSError(errno.EINVAL, "Windows can read this name as another path", name)


def check_root(root: StrPath) -> None:
    r"""Refuse a root folder path that is not a plain full path on a drive.

    On Unix this does nothing.

    Args:
        root: The path of the folder.

    Raises:
        OSError: On Windows, for a network path, a ``\\?\`` or ``\\.\`` path, a path from the current folder of a drive
            (``C:name``), a path with no drive, and a part that :func:`check_name` refuses.
    """
    if not IS_WINDOWS:
        return
    path = os.fspath(root).replace("/", "\\")
    if not _DRIVE_ROOT.match(path):
        raise OSError(errno.EINVAL, "Not a full path on a drive", path)
    for part in path[3:].removesuffix("\\").split("\\") if len(path) > 3 else ():
        check_name(part)


def check_names(root: StrPath, rel: str) -> None:
    """Refuse a path below a root that Windows reads as another path, such as ``GIT~1/config`` for ``.git/config``.

    A name such as ``git~1`` can also be a real one, so the disk decides. On Unix this does nothing.

    Args:
        root: The root folder.
        rel: The path below it, with ``/`` between the parts. It may be missing.

    Raises:
        OSError: On Windows, when :func:`check_name` refuses a part, or a part that exists is a second name, or a
            folder on the way is a link.
    """
    if not IS_WINDOWS:
        return
    for part in rel.split("/"):
        check_name(part)
    with contextlib.suppress(FileNotFoundError, NotADirectoryError), parent_of(root, rel) as (folder, name):
        entry_mode(folder, name)


def check_links(path: StrPath) -> None:
    """Refuse a path that a link leads to a server, before a program follows the path.

    Windows sends the user's login to a server as soon as a program looks at a path there. So this goes from the drive
    down, looks at each part without following it, and reads where a link leads. On Unix this does nothing.

    Args:
        path: The full path. It may be missing.

    Raises:
        OSError: On Windows, when :func:`check_root` refuses the path or the target of a link on it, or a link cannot
            be read.
    """
    if not IS_WINDOWS:
        return
    check_root(path)
    done, left = _split(os.fspath(path))
    links = 0
    while left:
        step = ntpath.join(done, left.pop(0))
        try:
            info = os.lstat(step)
        except (FileNotFoundError, NotADirectoryError):
            return
        if not _path_redirects(step, info):
            done = step
            continue
        links += 1
        if links > _LINKS_MAX:
            raise OSError(errno.ELOOP, "Too many links", step)
        try:
            # ``Path.readlink`` would change the text of the target.
            target = os.readlink(step)  # noqa: PTH115
        except ValueError as exc:
            raise OSError(errno.ELOOP, "The link has an unknown kind", step) from exc
        # Windows gives a target on a drive in this form. A server has "UNC" in the place of the drive.
        if target.startswith("\\\\?\\") and _DRIVE_ROOT.match(target[4:]):
            target = target[4:]
        target = ntpath.normpath(ntpath.join(done, target))
        check_root(target)
        done, below = _split(target)
        left = [*below, *left]


def _split(path: str) -> tuple[str, list[str]]:
    """Split a path that :func:`check_root` accepts.

    Args:
        path: The path.

    Returns:
        The root of the drive, and the parts below it.
    """
    path = path.replace("/", "\\")
    return path[:3], [part for part in path[3:].split("\\") if part]


def is_redirect(path: StrPath) -> bool:
    """Tell whether a path is a symbolic link or, on Windows, any reparse point that stands for another path.

    :func:`.platform_compat.is_link` answers only for symbolic links and junctions. This one is for a folder that a
    program may not leave, so it also answers yes for the other kinds, and when Windows does not tell the kind.

    Args:
        path: The path. The function does not follow it.

    Returns:
        False also when nothing is there.
    """
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return _path_redirects(path, info)


def stat_redirects(info: os.stat_result) -> bool:
    """Tell the same as :func:`is_redirect` from the entry of a folder listing.

    Args:
        info: The result of ``DirEntry.stat(follow_symlinks=False)``. ``lstat`` gives no tag for a cloud file, so this
            function takes such a result for a link. Use :func:`is_redirect` for a path.

    Returns:
        Whether the entry is a link, or a reparse point that stands for another path or has no known tag.
    """
    if stat.S_ISLNK(info.st_mode):
        return True
    is_reparse_point = bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)
    return is_reparse_point and _is_link_tag(getattr(info, "st_reparse_tag", 0))


def _path_redirects(path: StrPath, info: os.stat_result) -> bool:
    """Do the work of :func:`is_redirect` for a path with its ``lstat`` result.

    Args:
        path: The path.
        info: The result of ``lstat``.

    Returns:
        Whether the path is a link. True also when Windows does not tell the kind of a reparse point.
    """
    if not stat_redirects(info):
        return False
    if not IS_WINDOWS or stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0):
        return True
    # Python follows a cloud file in ``lstat`` and then gives the tag 0, so read the tag from the entry itself.
    try:
        descriptor = _open_path(os.fspath(path), _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL)
    except OSError:
        return True
    try:
        return _is_link(descriptor)
    except OSError:
        return True
    finally:
        os.close(descriptor)


def _is_link_tag(tag: int) -> bool:
    """Tell whether a reparse tag is of a link. This is the one rule of the module for all reparse points.

    Args:
        tag: The tag; 0 when Windows did not give it.

    Returns:
        True for a tag that stands for another path, and for no tag. False for a cloud file.
    """
    return not tag or bool(tag & _NAME_SURROGATE)


def _is_link(descriptor: int) -> bool:
    """Tell whether an open entry is a link.

    Args:
        descriptor: The entry, opened without following it.

    Returns:
        The answer of :func:`_is_link_tag` for a reparse point; False for another entry.

    Raises:
        OSError: When Windows cannot read the attributes or the tag.
    """
    return bool(_attributes(descriptor) & _REPARSE_POINT) and _is_link_tag(_tag(descriptor))


def open_root(root: StrPath) -> int:
    """Open a root folder for the other functions, and refuse a link at its last part.

    Args:
        root: The path of the folder.

    Returns:
        The descriptor of the open folder. The caller closes it. On Windows, no program can rename or delete the folder
        while it is open.

    Raises:
        OSError: When the folder is missing, is not a folder, is a link, or has a path that :func:`check_root` refuses.
    """
    if not IS_WINDOWS:
        return os.open(root, _FOLDER_FLAGS)
    check_root(root)
    descriptor = _checked(_open_path(os.path.normpath(root), _GENERIC_READ, _SHARE_READ_WRITE), folder=True)
    return _with_content(descriptor, _SHARE_READ_WRITE)


def open_folder(folder: int, name: str) -> int:
    """Open a folder that is directly in an open folder, and refuse a link.

    Args:
        folder: The open folder.
        name: The name in it.

    Returns:
        The descriptor of the open folder. The caller closes it.

    Raises:
        OSError: When ``name`` is missing, is a link or is not a folder.
    """
    if not IS_WINDOWS:
        return os.open(name, _FOLDER_FLAGS, dir_fd=folder)
    return _open_child(folder, name, _GENERIC_READ, _SHARE_READ_WRITE, options=_DIRECTORY, is_folder=True)


def open_file(folder: int, name: str) -> int:
    """Open a file that is directly in an open folder for reading, and refuse a link.

    The caller checks that the file is a regular file.

    Args:
        folder: The open folder.
        name: The name in it.

    Returns:
        The descriptor of the open file. The caller closes it.

    Raises:
        OSError: When ``name`` is missing or is a link.
    """
    if not IS_WINDOWS:
        # Without O_NONBLOCK, a pipe that replaced the file blocks the open until a writer comes.
        return os.open(name, os.O_RDONLY | _NO_FOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=folder)
    return _open_child(folder, name, _GENERIC_READ, _SHARE_ALL)


def create_file(folder: int, name: str, mode: int = 0o600) -> int:
    """Make a new file directly in an open folder and open it for writing.

    Args:
        folder: The open folder.
        name: The name of the new file.
        mode: The permission bits. They have no effect on Windows, where the profile folder limits access.

    Returns:
        The descriptor of the open file. The caller closes it.

    Raises:
        FileExistsError: When something has this name.
    """
    if not IS_WINDOWS:
        return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW, mode, dir_fd=folder)
    return _open_child(folder, name, _GENERIC_WRITE | _READ_ATTRIBUTES, _SHARE_ALL, _CREATE, _NOT_DIRECTORY)


def make_folder(folder: int, name: str, mode: int = 0o777) -> None:
    """Make a folder directly in an open folder.

    Args:
        folder: The open folder.
        name: The name of the new folder.
        mode: The permission bits. They have no effect on Windows.

    Raises:
        FileExistsError: When something has this name.
    """
    if not IS_WINDOWS:
        os.mkdir(name, mode, dir_fd=folder)
        return
    os.close(_open_child(folder, name, _GENERIC_READ, _SHARE_ALL, _CREATE, _DIRECTORY, is_folder=True))


def set_mode(descriptor: int, mode: int) -> None:
    """Set the permission bits of an open file. Do nothing on Windows, where the profile folder limits access.

    Args:
        descriptor: The open file.
        mode: The permission bits.
    """
    if not IS_WINDOWS:
        os.fchmod(descriptor, mode)


def entry_mode(folder: int, name: str) -> int:
    """Give the ``st_mode`` of an entry directly in an open folder, and do not follow a link.

    Args:
        folder: The open folder.
        name: The name in it.

    Returns:
        The mode. A junction, or another reparse point that stands for another path, has the mode of a symbolic link.

    Raises:
        FileNotFoundError: When nothing has this name.
    """
    if not IS_WINDOWS:
        return os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode
    check_name(name)
    return _listed_mode(folder, name)


def _listed_mode(folder: int, name: str) -> int:
    """Do the work of :func:`entry_mode` on Windows, also for a name that :func:`check_name` refuses.

    Args:
        folder: The open folder.
        name: A checked name, or a name that Windows listed.

    Returns:
        The mode.
    """
    descriptor = _open_at(folder, name, _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL, _OPEN, 0)
    try:
        _check_place(folder, name, descriptor)
        if _is_link(descriptor):
            return stat.S_IFLNK
        return os.fstat(descriptor).st_mode
    finally:
        os.close(descriptor)


def list_names(folder: int) -> list[str]:
    """List the names in an open folder.

    Args:
        folder: The open folder.

    Returns:
        The names, in the order of the disk, without ``.`` and ``..``.
    """
    if not IS_WINDOWS:
        return os.listdir(folder)
    return [name for name in _names(folder) if name not in (".", "..")]


def remove_file(folder: int, name: str) -> None:
    """Delete a file directly in an open folder. A link is deleted itself, not its target.

    Args:
        folder: The open folder.
        name: The name in it.

    Raises:
        OSError: When ``name`` is missing or is a folder.
    """
    if not IS_WINDOWS:
        os.unlink(name, dir_fd=folder)
        return
    check_name(name)
    _delete(folder, name, is_folder=False)


def remove_folder(folder: int, name: str) -> None:
    """Delete an empty folder directly in an open folder.

    Args:
        folder: The open folder.
        name: The name in it.

    Raises:
        OSError: When ``name`` is missing, is a link, is not a folder or is not empty.
    """
    if not IS_WINDOWS:
        os.rmdir(name, dir_fd=folder)
        return
    check_name(name)
    _delete(folder, name, is_folder=True)


def replace_name(folder: int, source: str, target: str) -> None:
    """Rename an entry in an open folder, in one step, over a file that has the new name.

    On Windows, a rename that another program blocks is tried again for less than a second.

    Args:
        folder: The open folder.
        source: The name now.
        target: The new name in the same folder.

    Raises:
        OSError: When the rename fails.
    """
    if not IS_WINDOWS:
        os.replace(source, target, src_dir_fd=folder, dst_dir_fd=folder)
        return
    check_name(target)

    def rename() -> None:
        """Open the entry and rename it once."""
        moved = _open_child(folder, source, _DELETE | _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL, is_folder=None)
        try:
            _rename(moved, folder, target)
        finally:
            os.close(moved)

    def stamp() -> tuple[int, ...] | None:
        """Identify what has the new name now.

        Returns:
            The file's identity, size and time; None when nothing can be opened there.
        """
        try:
            there = _open_child(folder, target, _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL, is_folder=None)
        except OSError:
            return None
        try:
            info = os.fstat(there)
        finally:
            os.close(there)
        return info.st_ino, info.st_size, info.st_mtime_ns

    _retry(rename, stamp)


def change_case(folder: int, name: str, new: str) -> None:
    """Give an entry in an open folder another case or Unicode form of its own name.

    Args:
        folder: The open folder.
        name: The name now.
        new: The new form.

    Raises:
        OSError: When the rename fails.
    """
    if IS_WINDOWS:
        replace_name(folder, name, new)
    else:
        os.rename(name, new, src_dir_fd=folder, dst_dir_fd=folder)


def move_in(source: StrPath, folder: int, name: str) -> None:
    """Move a folder of the app itself into an open folder, in one step, and never follow a link at the new name.

    Args:
        source: The path of the folder. Only the app can change it and the folders above it.
        folder: The open folder.
        name: The new name in it.

    Raises:
        OSError: When the move fails, also when a folder that is not empty has the name.
    """
    if not IS_WINDOWS:
        os.rename(source, name, dst_dir_fd=folder)
        return
    check_name(name)

    def move() -> None:
        """Open the folder and move it once."""
        moved = _open_path(os.fspath(source), _DELETE | _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL)
        try:
            _rename(moved, folder, name)
        finally:
            os.close(moved)

    _retry(move, lambda: None)


def replace_file(source: StrPath, target: StrPath) -> None:
    """Do ``os.replace`` for a file of the app itself, and try again on Windows when another program blocks it.

    Use :func:`replace_name` in a folder that another program can change.

    Args:
        source: The new file.
        target: The path that it takes.

    Raises:
        OSError: When the rename fails.
    """

    def stamp() -> tuple[int, ...] | None:
        """Identify the file that has the target path now.

        Returns:
            The file's identity, size and time; None when it cannot be read.
        """
        try:
            info = os.lstat(target)
        except OSError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns

    if IS_WINDOWS:
        _retry(lambda: Path(source).replace(target), stamp)
    else:
        Path(source).replace(target)


def _retry(rename: Callable[[], None], stamp: Callable[[], tuple[int, ...] | None]) -> None:
    """Run a rename again while Windows says that another program blocks it.

    Args:
        rename: Does the rename once.
        stamp: Identifies the target. A changed answer ends the retries, so a late retry does not undo the save of
            another program.

    Raises:
        PermissionError: When the rename is still blocked after the last try, or the target changed.
    """
    before = stamp()
    for wait in _REPLACE_WAITS:
        try:
            rename()
            return
        except PermissionError:
            time.sleep(wait)
            if stamp() != before:
                raise
    rename()


@contextlib.contextmanager
def parent_of(root: StrPath, rel: str, *, create: bool = False) -> Generator[tuple[int, str]]:
    """Open the folder that holds a path below a root, and never follow a link.

    Args:
        root: The root folder.
        rel: The path below it, with ``/`` between the parts.
        create: Make the folders that are missing.

    Yields:
        The open folder, and the last part of the path.

    Raises:
        OSError: When a part is ``..`` or a link or not a folder, or is missing and ``create`` is false.
    """
    *folders, name = rel.split("/")
    if not {"", ".", ".."}.isdisjoint((*folders, name)):
        raise OSError(errno.EINVAL, "The path is not a plain path below the folder", rel)
    check_name(name)
    folder = open_root(root)
    try:
        for part in folders:
            if create:
                with contextlib.suppress(FileExistsError):
                    make_folder(folder, part)
            below = open_folder(folder, part)
            os.close(folder)
            folder = below
        yield folder, name
    finally:
        os.close(folder)


def open_below(root: StrPath, rel: str) -> io.BufferedReader:
    """Open a regular file below a root for reading, and never follow a link.

    Args:
        root: The root folder. A link at its last part is refused.
        rel: The path below it, with ``/`` between the parts.

    Returns:
        The open file. The caller closes it.

    Raises:
        OSError: When a part cannot be opened or is a link, or the file is not a regular file.
    """
    with parent_of(root, rel) as (folder, name):
        handle = open_file(folder, name)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError(errno.EINVAL, "Not a regular file", rel)
        return os.fdopen(handle, "rb")
    except BaseException:
        os.close(handle)
        raise


def write_below(root: StrPath, rel: str, data: bytes, mode: int) -> None:
    """Write a file below a root in one step, make its folders, and never follow a link.

    The bytes go to a new file that then takes the name, so a hard link at the name is never written through.

    Args:
        root: The root folder.
        rel: The path below it, with ``/`` between the parts.
        data: The bytes of the file.
        mode: The permission bits. They have no effect on Windows.

    Raises:
        OSError: When a part is a link or not a folder, or a folder has the name.
    """
    with parent_of(root, rel, create=True) as (folder, name):
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISDIR(entry_mode(folder, name)):
                raise IsADirectoryError(errno.EISDIR, "A folder has this name", rel)
        temporary = f".{name}.{uuid4().hex}"
        out = create_file(folder, temporary)
        try:
            with os.fdopen(out, "wb") as handle:
                handle.write(data)
                set_mode(handle.fileno(), mode & 0o777)
            replace_name(folder, temporary, name)
        except OSError:
            with contextlib.suppress(OSError):
                remove_file(folder, temporary)
            raise


def remove_tree(folder: int, name: str) -> None:
    """Delete an entry in an open folder with everything below it, and never follow a link.

    Args:
        folder: The open folder.
        name: The name in it. A link is deleted itself, not its target.

    Raises:
        OSError: When an entry cannot be deleted.
    """
    if IS_WINDOWS:
        check_name(name)
        _remove_listed(folder, name)
    elif stat.S_ISDIR(entry_mode(folder, name)):
        shutil.rmtree(name, dir_fd=folder)
    else:
        remove_file(folder, name)


def _remove_listed(folder: int, name: str) -> None:
    """Do the work of :func:`remove_tree` on Windows.

    A program can make a name such as ``a.`` or ``NUL``. The disk listed it and ``NtCreateFile`` takes it as it is, so
    it leads to no other place, and a tree that holds it can go.

    Args:
        folder: The open folder.
        name: A checked name, or a name that Windows listed.
    """
    is_folder = stat.S_ISDIR(_listed_mode(folder, name))
    if is_folder:
        below = _open_child(
            folder, name, _GENERIC_READ, _SHARE_READ_WRITE, options=_DIRECTORY, is_folder=True, listed=True
        )
        try:
            for child in list_names(below):
                _remove_listed(below, child)
        finally:
            os.close(below)
    _delete(folder, name, is_folder=is_folder)


def _open_child(
    folder: int,
    name: str,
    access: int,
    share: int,
    disposition: int = _OPEN,
    options: int = 0,
    *,
    is_folder: bool | None = False,
    listed: bool = False,
) -> int:
    """Open or make an entry in an open folder on Windows, with every check of this module.

    Args:
        folder: The open folder.
        name: The name in it.
        access: The access mask.
        share: What other programs may do with the entry while it is open.
        disposition: ``_OPEN`` or ``_CREATE``.
        options: More create options.
        is_folder: True when the entry must be a folder. The caller checks the other kinds.
        listed: Whether Windows itself listed the name, so :func:`check_name` does not apply.

    Returns:
        The descriptor.

    Raises:
        OSError: When the name is refused, the entry is a link, or its real path is not ``name`` in ``folder``.
    """
    if not listed:
        check_name(name)
    descriptor = _checked(_open_at(folder, name, access, share, disposition, options), folder=bool(is_folder))
    if access == _GENERIC_READ:
        descriptor = _with_content(descriptor, share)
    try:
        _check_place(folder, name, descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _checked(descriptor: int, *, folder: bool) -> int:
    """Refuse an open entry that is a link, and close it.

    Args:
        descriptor: The open entry.
        folder: Whether the entry must be a folder.

    Returns:
        ``descriptor``.

    Raises:
        OSError: With ``ELOOP`` for a link, or ``ENOTDIR`` for an entry that must be a folder and is not.
    """
    try:
        if _is_link(descriptor):
            raise OSError(errno.ELOOP, "The path is a link")
        if folder and not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "Not a folder")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _with_content(descriptor: int, share: int) -> int:
    """Open a checked entry again, so that a read gives the content of a file that is only in the cloud.

    This is for every entry, because Windows can hide from a program that a file is in the cloud. The new open starts
    from the open entry and not from its name, so another entry cannot take its place.

    Args:
        descriptor: The entry, open for reading and not a link. It is closed.
        share: The share mode of the first open.

    Returns:
        The new descriptor.

    Raises:
        OSError: When Windows cannot open the content, or it is of another entry.
    """
    try:
        content = _reopen(descriptor, _GENERIC_READ, share)
        try:
            if not os.path.samestat(os.fstat(descriptor), os.fstat(content)):
                raise OSError(errno.ELOOP, "The path leads to another place")
        except BaseException:
            os.close(content)
            raise
    finally:
        os.close(descriptor)
    return content


def _check_place(folder: int, name: str, descriptor: int) -> None:
    """Check that the real path of an open entry is its name in the open folder.

    Args:
        folder: The open folder.
        name: The name that was opened.
        descriptor: The open entry.

    Raises:
        OSError: When Windows gives another path: a short name, or a move since the open.
    """
    wanted = ntpath.join(_final_path(folder), name)
    if ntpath.normcase(_final_path(descriptor)) != ntpath.normcase(wanted):
        raise OSError(errno.ELOOP, "The path leads to another place", name)


def _delete(folder: int, name: str, *, is_folder: bool) -> None:
    """Delete one entry in an open folder on Windows.

    Args:
        folder: The open folder.
        name: A checked name, or a name that Windows listed.
        is_folder: Whether to delete a folder. Else the entry is a file or a link, and a junction is a link.

    Raises:
        OSError: When the entry is missing or has the other kind, or a folder is not empty.
    """
    descriptor = _open_at(folder, name, _DELETE | _READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL, _OPEN, 0)
    try:
        _check_place(folder, name, descriptor)
        if is_folder != (stat.S_ISDIR(os.fstat(descriptor).st_mode) and not _is_link(descriptor)):
            raise OSError(errno.ENOTDIR if is_folder else errno.EISDIR, "The path has another kind", name)
        _mark_deleted(descriptor)
    finally:
        os.close(descriptor)


# Below this line each function is one Windows call. The tests on Unix replace these functions.


@cache
def _libraries() -> tuple[Any, Any]:
    """Load the two Windows libraries and declare the calls that take handles.

    Without the declarations, ``ctypes`` cuts a 64-bit handle to 32 bits.

    Returns:
        ``kernel32`` and ``ntdll``.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # ty: ignore[missing-attribute]
    ntdll = ctypes.WinDLL("ntdll")  # ty: ignore[missing-attribute]
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReOpenFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
    kernel32.ReOpenFile.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    for call in (kernel32.GetFileInformationByHandleEx, kernel32.SetFileInformationByHandle):
        call.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        call.restype = wintypes.BOOL
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
    ]
    ntdll.NtCreateFile.restype = ctypes.c_int32
    ntdll.NtSetInformationFile.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_IoStatusBlock),
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_int,
    ]
    ntdll.NtSetInformationFile.restype = ctypes.c_int32
    ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_int32]
    ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
    return kernel32, ntdll


def _error(code: int | None = None) -> OSError:
    """Build the Python error for a Windows error code.

    Args:
        code: The code; None for the last error of ``kernel32``.

    Returns:
        The ``OSError`` or its subclass, such as ``FileNotFoundError``.
    """
    return ctypes.WinError(ctypes.get_last_error() if code is None else code)  # ty: ignore[missing-attribute]


def _descriptor(handle: int, flags: int) -> int:
    """Turn a Windows handle into a descriptor that owns it.

    Args:
        handle: The handle. It is closed when this fails.
        flags: The ``os.O_*`` flags of the descriptor.

    Returns:
        The descriptor.
    """
    try:
        flags |= getattr(os, "O_NOINHERIT", 0)
        return msvcrt.open_osfhandle(handle, flags)  # ty: ignore[missing-union-attribute]
    except BaseException:
        _libraries()[0].CloseHandle(handle)
        raise


def _handle(descriptor: int) -> int:
    """Give the Windows handle of a descriptor, which still owns it.

    Args:
        descriptor: The open file or folder.

    Returns:
        The handle.
    """
    return msvcrt.get_osfhandle(descriptor)  # ty: ignore[missing-union-attribute]


def _open_path(path: str, access: int, share: int) -> int:
    """Open a file or folder by its full path, and do not follow a reparse point at the last part.

    Args:
        path: The path.
        access: The access mask.
        share: The share mode.

    Returns:
        The descriptor.

    Raises:
        OSError: When Windows cannot open it.
    """
    handle = _libraries()[0].CreateFileW(
        path,
        access,
        share,
        None,
        _OPEN_EXISTING,
        _FLAG_BACKUP_SEMANTICS | _FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise _error()
    return _descriptor(handle, os.O_RDONLY)


def _open_at(folder: int, name: str, access: int, share: int, disposition: int, options: int) -> int:
    """Open or make an entry from an open folder, and do not follow a reparse point.

    Args:
        folder: The open folder.
        name: The name in it, after :func:`check_name`, or a name that Windows listed.
        access: The access mask.
        share: The share mode.
        disposition: ``_OPEN`` or ``_CREATE``.
        options: More create options.

    Returns:
        The descriptor.

    Raises:
        OSError: When Windows cannot open or make it.
    """
    ntdll = _libraries()[1]
    size = len(name.encode("utf-16-le", "surrogatepass"))
    text = _UnicodeString(size, size, name)
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes),
        _handle(folder),
        ctypes.pointer(text),
        _CASE_INSENSITIVE,
        None,
        None,
    )
    handle = wintypes.HANDLE()
    status = ntdll.NtCreateFile(
        ctypes.byref(handle),
        access,
        ctypes.byref(attributes),
        ctypes.byref(_IoStatusBlock()),
        None,
        0,
        share,
        disposition,
        options | _SYNCHRONOUS | _BACKUP_INTENT | _OPEN_REPARSE_POINT,
        None,
        0,
    )
    if status < 0:
        raise _error(ntdll.RtlNtStatusToDosError(status))
    writes = access & _GENERIC_WRITE == _GENERIC_WRITE
    return _descriptor(handle.value or 0, os.O_WRONLY if writes else os.O_RDONLY)


def _reopen(descriptor: int, access: int, share: int) -> int:
    """Open an open file or folder again, in the normal way that gives the content of a cloud file.

    Args:
        descriptor: The open entry.
        access: The access mask.
        share: The share mode.

    Returns:
        The new descriptor.

    Raises:
        OSError: When Windows cannot open it.
    """
    handle = _libraries()[0].ReOpenFile(_handle(descriptor), access, share, _FLAG_BACKUP_SEMANTICS)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise _error()
    return _descriptor(handle, os.O_RDONLY)


def _tag(descriptor: int) -> int:
    """Read the reparse tag of an open file or folder.

    Args:
        descriptor: The entry, opened without following it.

    Returns:
        The tag; 0 when it is not a reparse point.

    Raises:
        OSError: When Windows cannot read it.
    """
    info = _TagInfo()
    if not _libraries()[0].GetFileInformationByHandleEx(
        _handle(descriptor), _ATTRIBUTE_TAG_INFO, ctypes.byref(info), ctypes.sizeof(info)
    ):
        raise _error()
    return info.ReparseTag


def _attributes(descriptor: int) -> int:
    """Read the Windows attributes of an open file or folder.

    Args:
        descriptor: The open entry.

    Returns:
        The attribute bits.

    Raises:
        OSError: When Windows cannot read them.
    """
    info = _BasicInfo()
    if not _libraries()[0].GetFileInformationByHandleEx(
        _handle(descriptor), _BASIC_INFO, ctypes.byref(info), ctypes.sizeof(info)
    ):
        raise _error()
    return info.FileAttributes


def _final_path(descriptor: int) -> str:
    """Ask Windows for the real path of an open file or folder.

    Args:
        descriptor: The open entry.

    Returns:
        The path, with long names, such as ``\\\\?\\C:\\work\\file.txt``.

    Raises:
        OSError: When Windows does not know the path.
    """
    handle = _handle(descriptor)
    size = 1024
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        length = _libraries()[0].GetFinalPathNameByHandleW(handle, buffer, size, 0)
        if not length:
            raise _error()
        if length < size:
            return buffer.value
        size = length + 1


def _names(folder: int) -> list[str]:
    """List an open folder.

    Args:
        folder: The open folder.

    Returns:
        The names, with ``.`` and ``..``.

    Raises:
        OSError: When Windows cannot list it.
    """
    found: list[str] = []
    buffer = ctypes.create_string_buffer(_LIST_BUFFER)
    kind = _FULL_DIRECTORY_RESTART_INFO
    while _libraries()[0].GetFileInformationByHandleEx(_handle(folder), kind, buffer, ctypes.sizeof(buffer)):
        found.extend(_parse_names(buffer.raw))
        kind = _FULL_DIRECTORY_INFO
    if (code := ctypes.get_last_error()) != _ERROR_NO_MORE_FILES:  # ty: ignore[missing-attribute]
        raise _error(code)
    return found


def _parse_names(data: bytes) -> list[str]:
    """Read the names from one ``FILE_FULL_DIR_INFO`` buffer.

    Args:
        data: The buffer.

    Returns:
        The names in it.
    """
    names = []
    start = 0
    while True:
        length = int.from_bytes(data[start + _NAME_LENGTH_AT : start + _NAME_LENGTH_AT + 4], "little")
        name = data[start + _NAME_AT : start + _NAME_AT + length]
        names.append(name.decode("utf-16-le", "surrogatepass"))
        step = int.from_bytes(data[start : start + 4], "little")
        if not step:
            return names
        start += step


def _rename(descriptor: int, folder: int, target: str) -> None:
    """Rename an open entry to a name in an open folder, over a file that has the name.

    Args:
        descriptor: The entry, open with the delete right.
        folder: The open folder.
        target: The new name, after :func:`check_name`.

    Raises:
        OSError: When Windows refuses the rename.
    """
    ntdll = _libraries()[1]
    name = target.encode("utf-16-le", "surrogatepass")
    # Windows also wants the size of the whole structure, and a short name does not fill it.
    buffer = ctypes.create_string_buffer(max(_RENAME_NAME_AT + len(name), ctypes.sizeof(_RenameHeader)))
    header = _RenameHeader.from_buffer(buffer)
    header.ReplaceIfExists = 1
    header.RootDirectory = _handle(folder)
    header.FileNameLength = len(name)
    ctypes.memmove(ctypes.addressof(buffer) + _RENAME_NAME_AT, name, len(name))
    status = ntdll.NtSetInformationFile(
        _handle(descriptor),
        ctypes.byref(_IoStatusBlock()),
        buffer,
        ctypes.sizeof(buffer),
        _NT_RENAME,
    )
    if status < 0:
        raise _error(ntdll.RtlNtStatusToDosError(status))


def _mark_deleted(descriptor: int) -> None:
    """Delete an open entry, so its name is free when this descriptor closes.

    Args:
        descriptor: The entry, open with the delete right.

    Raises:
        OSError: When Windows refuses the delete, as for a folder that is not empty.
    """
    flags = wintypes.DWORD(_DELETE_NOW)
    if _libraries()[0].SetFileInformationByHandle(
        _handle(descriptor), _DISPOSITION_INFO_EX, ctypes.byref(flags), ctypes.sizeof(flags)
    ):
        return
    if (code := ctypes.get_last_error()) not in _NOT_SUPPORTED:  # ty: ignore[missing-attribute]
        raise _error(code)
    delete = ctypes.c_ubyte(1)
    if not _libraries()[0].SetFileInformationByHandle(
        _handle(descriptor), _DISPOSITION_INFO, ctypes.byref(delete), ctypes.sizeof(delete)
    ):
        raise _error()
