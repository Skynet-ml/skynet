"""The differences between Unix and Windows that several backend modules need.

The hosted server runs on Linux, and the desktop app runs the same backend on macOS and Windows. ``core.config``
loads this module while it builds the settings, so it imports only the standard library.
"""

from __future__ import annotations

import contextlib
import errno
import ntpath
import os
import signal
import stat
import subprocess
import sys
import time
from typing import IO, TYPE_CHECKING, Any

if TYPE_CHECKING:
    from asyncio.subprocess import Process

# Each of these is ``None`` on a system that does not have it.
try:
    import fcntl
except ImportError:
    fcntl: Any = None
try:
    import msvcrt
except ImportError:
    msvcrt: Any = None
try:
    import pty
except ImportError:
    pty: Any = None
try:
    import resource
except ImportError:
    resource: Any = None
try:
    import termios
except ImportError:
    termios: Any = None

IS_WINDOWS = sys.platform == "win32"

# Windows locks a range of bytes, and no other handle can read or write a locked byte. So the lock is on one byte far
# after the end of each lock file. ``msvcrt.locking`` takes no offset above 2**31 - 1.
_LOCK_OFFSET = 0x7FFF_0000
_LOCK_POLL_SECONDS = 0.05
_TASKKILL_SECONDS = 10.0
# ``subprocess`` and ``stat`` have these names only on Windows.
_CREATE_NEW_PROCESS_GROUP = 0x0000_0200
_CREATE_NO_WINDOW = 0x0800_0000
_JUNCTION_TAG = 0xA000_0003


def lock_file(handle: int | IO[Any], *, blocking: bool = True) -> None:
    """Take the exclusive lock of an open file.

    The lock belongs to this open file: a second ``open`` of the same path does not have it, also in this process. It
    ends with :func:`unlock_file`, when the file closes, or when the process ends. Do not lock an open file again
    before you unlock it: on Windows it would wait for itself.

    Args:
        handle: The open file, or its descriptor.
        blocking: Whether to wait, with no time limit, for the holder of the lock.

    Raises:
        BlockingIOError: When another open file has the lock and ``blocking`` is false.
    """
    if not IS_WINDOWS:
        fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    # Not LK_LOCK, which looks once in a second and gives up after ten looks.
    while True:
        try:
            _lock_byte(handle, msvcrt.LK_NBLCK)
            return
        except PermissionError as error:
            if not blocking:
                raise BlockingIOError(errno.EWOULDBLOCK, "Another open file has the lock") from error
        time.sleep(_LOCK_POLL_SECONDS)


def unlock_file(handle: int | IO[Any]) -> None:
    """Give back the lock that :func:`lock_file` took on the same open file.

    Call it only while this open file has the lock: with no lock, Windows raises ``OSError`` and Unix does nothing.

    Args:
        handle: The open file, or its descriptor.
    """
    if IS_WINDOWS:
        _lock_byte(handle, msvcrt.LK_UNLCK)
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)


def _lock_byte(handle: int | IO[Any], mode: int) -> None:
    """Lock or unlock the lock byte of a file on Windows, and keep the file's position.

    Args:
        handle: The open file, or its descriptor.
        mode: The ``msvcrt`` mode.
    """
    descriptor = handle if isinstance(handle, int) else handle.fileno()
    position = os.lseek(descriptor, 0, os.SEEK_CUR)
    os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(descriptor, mode, 1)  # ty: ignore[missing-union-attribute]
    finally:
        os.lseek(descriptor, position, os.SEEK_SET)


def new_group_kwargs() -> dict[str, Any]:
    """Give the ``Popen`` arguments that let :func:`kill_tree` end a process with all that it starts.

    Returns:
        ``start_new_session`` on Unix. On Windows, ``creationflags`` for a new process group with no console window.
    """
    if IS_WINDOWS:
        return {"creationflags": _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW}
    return {"start_new_session": True}


def kill_tree(process: subprocess.Popen[Any] | Process) -> None:
    """Kill a process and the processes that it started. Do nothing when they are gone.

    Call it before the process ends: Windows finds the others only through a parent that still runs. So on
    Windows it does nothing after the process ended. The caller still waits for the process. On Windows this blocks
    while ``taskkill`` runs.

    Args:
        process: A process that started with :func:`new_group_kwargs`.
    """
    if not IS_WINDOWS:
        # macOS answers EPERM for a group that has only zombies left.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        return
    # Another process can have the pid now.
    if process.returncode is not None:
        return
    # The full path, so that no program with this name in the current folder or on PATH runs instead.
    taskkill = ntpath.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "taskkill.exe")
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            [taskkill, "/T", "/F", "/PID", str(process.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_TASKKILL_SECONDS,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    # When taskkill fails, a caller that waits for the process must not hang.
    with contextlib.suppress(OSError):
        process.kill()


def is_link(path: str | os.PathLike[str]) -> bool:
    """Tell whether a path is a symbolic link or a Windows junction.

    ``os.path.islink`` says no for a junction, and ``os.path.isjunction`` needs Python 3.12.

    Args:
        path: The path. The function does not follow it.

    Returns:
        False also when nothing is there.
    """
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == _JUNCTION_TAG
