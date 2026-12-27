"""Find and kill every process of one CLI turn, also after the process that ran the turn was killed.

A child can leave its parent, its process group and its session, and it can clear its environment. It cannot leave
its ``sandbox-exec`` profile. So the profile of each turn allows the lookup of one random service name, and a process
belongs to the turn exactly when its profile allows that name. The kernel answers for any process of the user.

The module also runs as a program of its own, :func:`main`, which waits beside a turn. It uses only the standard
library, because it starts for each turn.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:
    # Windows does not have this module.
    fcntl: Any = None

_LIBPROC = "/usr/lib/libproc.dylib"
# ``SANDBOX_FILTER_GLOBAL_NAME | SANDBOX_CHECK_NO_REPORT`` of ``sandbox_check(3)``: a lookup in no log.
_GLOBAL_NAME = 2 | 0x40000000
# A process that forks and ends during one look is in no list, so only several empty looks in a row count.
_EMPTY_LOOKS = 3
_PAUSE_SECONDS = 0.01
_DONE = b"d"
_LEFT = b"l"
# How long the guard goes on: a launcher that had no profile yet at the first look has one after this time.
_GUARD_SECONDS = 2.0
# The folders that :mod:`core.worker.agent_step` makes, and the age after which one that nobody holds is a leftover.
_STEP_FOLDERS = "skynet-agent-*"
_OLD_SECONDS = 24 * 60 * 60


def marked(marker: str) -> list[int]:
    """List the processes whose profile holds a turn's marker.

    Args:
        marker: The service name that only this turn's profile allows.

    Returns:
        The process ids.

    Raises:
        OSError: When this macOS cannot answer.
    """
    try:
        check = ctypes.CDLL(None).sandbox_check
        list_pids = ctypes.CDLL(_LIBPROC).proc_listallpids
    except AttributeError as exc:
        raise OSError("this system cannot tell the profile of a process") from exc
    # The name is a variadic argument, so it stays out of ``argtypes``: arm64 passes it in another place.
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    pids = (ctypes.c_int * (max(list_pids(None, 0), 0) + 512))()
    count = list_pids(pids, ctypes.sizeof(pids))
    if count <= 0:
        raise OSError("this system gives no list of processes")

    def allows(pid: int, name: str) -> bool:
        """Tell whether a process may look up a service name.

        Args:
            pid: The process.
            name: The name.

        Returns:
            Whether it may.
        """
        return check(pid, b"mach-lookup", _GLOBAL_NAME, ctypes.c_char_p(name.encode())) == 0

    # A process with no profile allows every name, so the second name must be denied. It is asked first: a process
    # can enter a sandbox of its own between the two answers, and it can only lose rights.
    return [pid for pid in pids[:count] if pid > 0 and not allows(pid, f"{marker}.no") and allows(pid, marker)]


def sweep(marker: str, seconds: float) -> bool:
    """Kill the processes of a turn until none is left.

    Args:
        marker: The turn's marker.
        seconds: The longest time.

    Returns:
        Whether no process is left.
    """
    deadline = time.monotonic() + seconds
    empty = 0
    while empty < _EMPTY_LOOKS:
        found = marked(marker)
        empty = 0 if found else empty + 1
        for pid in found:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        if found and time.monotonic() >= deadline:
            return False
        time.sleep(_PAUSE_SECONDS)
    return True


class Guard:
    """A small process that ends a turn's processes when the process that runs the turn dies."""

    def __init__(self, marker: str, folders: Sequence[Path], discard: Sequence[Path] = ()) -> None:
        """Start the guard.

        Args:
            marker: The turn's marker.
            folders: The turn's private folders, which the guard also deletes.
            discard: Folders of the turn's caller. The guard deletes them only when this process dies.

        Raises:
            OSError: When this Mac cannot find a turn's processes, or the guard cannot start.
        """
        marked(marker)
        self._process = subprocess.Popen(
            [
                *(sys.executable, "-I", str(Path(__file__).resolve()), marker, str(len(folders))),
                *map(str, [*folders, *discard]),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd="/",
            # A signal for the job's process group must not end the guard too.
            start_new_session=True,
        )

    def release(self, *, clean: bool) -> None:
        """End the guard.

        Args:
            clean: Whether no process of the turn is left. If not, the guard goes on alone.
        """
        assert self._process.stdin is not None
        with contextlib.suppress(OSError):
            self._process.stdin.write(_DONE if clean else _LEFT)
            self._process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(1.0 if clean else 0.0)


def _open_folder(folder: Path) -> int:
    """Open a real folder, never the target of a link.

    Args:
        folder: The folder.

    Returns:
        The descriptor. A program that this process starts does not get it.

    Raises:
        OSError: When the path is no folder, or this user cannot read it.
    """
    return os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


@contextlib.contextmanager
def hold(folders: Sequence[Path]) -> Generator[None]:
    """Mark folders as in use during a turn. The kernel ends the mark when this process dies in any way.

    Args:
        folders: The folders of the turn's caller.

    Yields:
        Nothing.
    """
    held: list[int] = []
    try:
        for folder in folders:
            with contextlib.suppress(OSError):
                held.append(_open_folder(folder))
                fcntl.flock(held[-1], fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield
    finally:
        for descriptor in held:
            # The caller still reads the folder after a turn that was longer than the age of a leftover.
            with contextlib.suppress(OSError):
                os.utime(descriptor)
            os.close(descriptor)


def clear_old(parent: Path) -> None:
    """Delete the step folders that stayed when both the server and its guard were killed.

    Args:
        parent: The folder that holds the step folders.
    """
    for folder in parent.glob(_STEP_FOLDERS):
        with contextlib.suppress(OSError):
            descriptor = _open_folder(folder)
            try:
                about = os.fstat(descriptor)
                # The change time: a file archive can set the modification time to any date.
                if about.st_uid != os.getuid() or time.time() - about.st_ctime < _OLD_SECONDS:
                    continue
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(folder, ignore_errors=True)
            finally:
                os.close(descriptor)


def main(marker: str, folders: Sequence[str], discard: Sequence[str]) -> None:
    """Wait for the end of the turn, and clean up when the process that ran it died.

    Args:
        marker: The turn's marker.
        folders: The turn's private folders.
        discard: Folders of the turn's caller, which it still needs while it lives.
    """
    # The app can send these to all of its processes at once. The guard ends by itself when the turn's process ends.
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)
    answer = sys.stdin.buffer.read(1)
    if answer == _DONE:
        return
    if not answer:
        folders = [*folders, *discard]
    # First the folders: a launcher that starts now finds no profile, so it starts no CLI.
    end = time.monotonic() + _GUARD_SECONDS
    while time.monotonic() < end:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        sweep(marker, _GUARD_SECONDS)
        time.sleep(0.1)


if __name__ == "__main__":
    count = 3 + int(sys.argv[2])
    main(sys.argv[1], sys.argv[3:count], sys.argv[count:])
