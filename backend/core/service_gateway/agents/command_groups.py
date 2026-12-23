"""Find, end and remember the process sessions of the Mac app's shell commands.

A command runs as the leader of its own process session, so every process it
starts stays in that session, also in another process group (an interactive
``bash`` gives each background job its own group). A process that calls
``setsid`` leaves the session, and Skynet does not follow it.

The backend keeps one empty file per running command, named by the session's
id, in a folder that it holds locked. A backend that crashed holds no lock, so
the next start ends the commands that the crash left (:func:`sweep_crashed`)
and never touches the commands of a backend that still runs.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from ...config import settings

logger = logging.getLogger(__name__)

_FOLDER = "command-groups"
_LOCK_FILE = "lock"
# ``ps`` gives a start time in whole seconds.
_START_SLACK_SECONDS = 2.0

_own_folder: tuple[Path, int] | None = None
_own_lock = threading.Lock()


def _process_table() -> list[tuple[int, int, float]]:
    """List every process.

    Returns:
        ``(pid, process group, start time)`` of each process; empty when ``ps`` fails.
    """
    try:
        listed = subprocess.run(
            ["/bin/ps", "-axo", "pid=,pgid=,lstart="],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={"LC_ALL": "C", **({"TZ": os.environ["TZ"]} if "TZ" in os.environ else {})},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in listed.splitlines():
        pid, group, started = line.split(None, 2)
        try:
            at = time.mktime(time.strptime(started.strip(), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        rows.append((int(pid), int(group), at))
    return rows


def _members(session_id: int) -> list[tuple[int, int, float]]:
    """List the live processes of one process session.

    Args:
        session_id: The session, which is its leader's pid.

    Returns:
        The rows of :func:`_process_table` that are in the session.
    """
    members = []
    for row in _process_table():
        with contextlib.suppress(OSError):
            if os.getsid(row[0]) == session_id:
                members.append(row)
    return members


def session_lives(session_id: int) -> bool:
    """Tell whether a process of a session still runs after its leader ended.

    Args:
        session_id: The session, which is its leader's pid.

    Returns:
        True while a process of the session runs.
    """
    # The kernel reuses no pid while its session or group has a process, so a new leader means that all ended.
    return not _pid_exists(session_id) and bool(_members(session_id))


def end_session(session_id: int, *, leader_reaped: bool) -> None:
    """Kill every process of a command's session.

    Args:
        session_id: The session, which is its leader's pid.
        leader_reaped: Whether the leader's exit code was read, so another process can have its pid now.
    """
    if leader_reaped and _pid_exists(session_id):
        return
    for group in {session_id, *(group for _, group, _ in _members(session_id))}:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


def _pid_exists(pid: int) -> bool:
    """Tell whether a process has a pid.

    Args:
        pid: The pid.

    Returns:
        True when a process has it, also another user's.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _root() -> Path | None:
    """Return the folder of every backend's records.

    Returns:
        The folder, or None outside the Mac app, where no command runs on this machine.
    """
    if not settings.local_mode or not settings.local_state_dir:
        return None
    return Path(settings.local_state_dir) / _FOLDER


def _record_file(session_id: int) -> Path | None:
    """Return a command's record in this backend's locked folder, which the first call makes.

    Args:
        session_id: The command's session.

    Returns:
        The file's path, or None when no records are kept.
    """
    global _own_folder
    root = _root()
    if root is None:
        return None
    with _own_lock:
        if _own_folder is None or _own_folder[0].parent != root:
            name = uuid.uuid4().hex
            # The folder gets its real name only with its lock held, so no other start can sweep it before.
            new = root / f".{name}"
            new.mkdir(parents=True)
            fd = os.open(new / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            new.rename(root / name)
            _own_folder = (root / name, fd)
        return _own_folder[0] / str(session_id)


def remember(session_id: int) -> None:
    """Record a started command, so the next start can end it after a crash.

    Args:
        session_id: The command's session.
    """
    try:
        path = _record_file(session_id)
        if path is not None:
            path.touch()
    except OSError:
        logger.warning("Could not record a started command", exc_info=True)


def forget(session_id: int) -> None:
    """Remove the record of a command that ended with every process it started.

    Args:
        session_id: The command's session.
    """
    with contextlib.suppress(OSError):
        path = _record_file(session_id)
        if path is not None:
            path.unlink(missing_ok=True)


def sweep_crashed() -> None:
    """End the commands that a crashed backend left, and remove its records."""
    root = _root()
    if root is None or not root.is_dir():
        return
    for folder in root.iterdir():
        try:
            fd = os.open(folder / _LOCK_FILE, os.O_RDWR)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for record in folder.iterdir():
                if record.name.isdecimal():
                    _end_left(int(record.name), record.stat().st_mtime)
            shutil.rmtree(folder, ignore_errors=True)
        except BlockingIOError:
            # Its backend still runs.
            continue
        except OSError:
            logger.warning("Could not end the commands of a crashed app", exc_info=True)
        finally:
            os.close(fd)


def _end_left(session_id: int, recorded: float) -> None:
    """End one command of a crashed backend, unless another process has its pid now.

    Args:
        session_id: The command's session.
        recorded: The wall time of its record, right after its start.
    """
    table = _process_table()
    booted = next((started for pid, _, started in table if pid == 1), None)
    if booted is None or booted > recorded:
        return
    leader = next((started for pid, _, started in table if pid == session_id), None)
    if leader is not None and abs(leader - recorded) > _START_SLACK_SECONDS:
        return
    end_session(session_id, leader_reaped=False)
