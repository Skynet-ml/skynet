"""Find, end and remember the process sessions of the Mac app's shell commands.

A command runs as the leader of its own process session, so every process it
starts stays in that session, also in another process group (an interactive
``bash`` gives each background job its own group). A process that calls
``setsid`` leaves the session, and Skynet does not follow it.

The backend keeps one empty file per running command, named by the session's
id, in a folder that it holds locked. A backend that crashed holds no lock, so
the next start ends the commands that the crash left (:func:`sweep_crashed`)
and never touches the commands of a backend that still runs.

A second file names the chat's calls whose work the process runs. The sweep
keeps it: it proves that the app ended under that work (:func:`crashed_calls`).
It stays until no stored reply needs it (``background_calls.clear_crash_records``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

from ...config import settings
from ...platform_compat import IS_WINDOWS, lock_file

logger = logging.getLogger(__name__)

_FOLDER = "command-groups"
_LOCK_FILE = "lock"
# Far longer than a backend needs to make and rename its hidden folder.
_START_SECONDS = 60
_CALLS_SUFFIX = ".calls"
# In the folder of every backend's records. It has no lock file, so no sweep takes it for a backend's.
_CRASHED_FOLDER = "crashed-calls"
# The dead backend's folder name and the process's pid, so a pid that comes again makes another file.
_CRASHED_NAME = re.compile(r"[0-9a-f]{32}-[0-9]+\.calls")
# ``ps`` gives a start time in whole seconds.
_START_SLACK_SECONDS = 2.0
# How long the start sweep waits for a killed command to leave the process list.
_GONE_WAIT_SECONDS = 2.0

_own_folder: tuple[Path, int] | None = None
_own_lock = threading.Lock()
# The damaged crash records that the log names already. Each read of a chat reads all records.
_told_damaged: set[Path] = set()


def _process_table() -> list[tuple[int, int, float]] | None:
    """List every process.

    Returns:
        ``(pid, process group, start time)`` of each process, or None when ``ps`` fails.
    """
    try:
        listed = subprocess.run(
            ["/bin/ps", "-axo", "pid=,pgid=,lstart="],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={"LC_ALL": "C", **({"TZ": os.environ["TZ"]} if "TZ" in os.environ else {})},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode != 0:
        return None
    rows = []
    for line in listed.stdout.splitlines():
        pid, group, started = line.split(None, 2)
        try:
            at = time.mktime(time.strptime(started.strip(), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        rows.append((int(pid), int(group), at))
    return rows or None


def _members(session_id: int) -> list[tuple[int, int, float]] | None:
    """List the live processes of one process session.

    Args:
        session_id: The session, which is its leader's pid.

    Returns:
        The rows of :func:`_process_table` that are in the session, or None when ``ps`` fails.
    """
    table = _process_table()
    if table is None:
        return None
    members = []
    for row in table:
        with contextlib.suppress(OSError):
            if os.getsid(row[0]) == session_id:
                members.append(row)
    return members


def session_lives(session_id: int) -> bool:
    """Tell whether a process of a session still runs after its leader ended.

    Args:
        session_id: The session, which is its leader's pid.

    Returns:
        False only when no process of the session runs; True also when ``ps`` cannot tell.
    """
    # The kernel reuses no pid while its session or group has a process, so a new leader means that all ended.
    return not _pid_exists(session_id) and _members(session_id) != []


def end_session(session_id: int, *, leader_reaped: bool) -> None:
    """Kill every process of a command's session; :func:`session_lives` then tells whether all are gone.

    Args:
        session_id: The session, which is its leader's pid.
        leader_reaped: Whether the leader's exit code was read, so another process can have its pid now.
    """
    if leader_reaped and _pid_exists(session_id):
        return
    for group in {session_id, *(group for _, group, _ in _members(session_id) or [])}:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)


def started_groups(pid: int) -> set[int]:
    """Find the process groups of everything that a live process started, also in other sessions.

    Args:
        pid: The process.

    Returns:
        The groups, or none when ``ps`` fails.
    """
    try:
        listed = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    children: dict[int, list[tuple[int, int]]] = {}
    for line in listed.stdout.splitlines():
        child, parent, group = map(int, line.split())
        children.setdefault(parent, []).append((child, group))
    groups = set()
    waiting = [pid]
    while waiting:
        for child, group in children.pop(waiting.pop(), []):
            groups.add(group)
            waiting.append(child)
    return groups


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


def _lock_path(folder: Path, name: str) -> Path:
    """Return the lock file of a backend's folder.

    Args:
        folder: The folder.
        name: The folder's name, or the name that it gets later.

    Returns:
        The path. On Windows it is next to the folder, because Windows cannot rename or remove a folder that holds an
        open file.
    """
    return folder.with_name(f"{name}.{_LOCK_FILE}") if IS_WINDOWS else folder / _LOCK_FILE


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
            fd = os.open(_lock_path(new, name), os.O_RDWR | os.O_CREAT, 0o600)
            lock_file(fd, blocking=False)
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


def remember_calls(session_id: int, calls: Iterable[str]) -> None:
    """Record whose work a recorded process runs, in place of what was recorded for it before.

    Args:
        session_id: The process's session.
        calls: The ids of the chat's calls.
    """
    try:
        path = _record_file(session_id)
        if path is not None:
            # Not in the record itself: the time of that file must stay the time of the process's start.
            new = path.with_suffix(".new")
            new.write_bytes("".join(f"{call}\n" for call in calls).encode())
            # A crash in the middle of the write leaves the file from before.
            new.replace(path.with_suffix(_CALLS_SUFFIX))
    except OSError:
        logger.warning("Could not record the calls of a command", exc_info=True)


def crashed_calls() -> set[str]:
    """Read which calls had work in a process that was up when its backend ended without a word.

    Returns:
        The call ids, from every crash that a start of the app found.
    """
    return set().union(*crash_records().values())


def crash_records() -> dict[Path, set[str]]:
    """Read the crash records. A damaged one gives its good lines, and an unreadable one is left out.

    Returns:
        The call ids of each record.
    """
    root = _root()
    records: dict[Path, set[str]] = {}
    for file in (root / _CRASHED_FOLDER).glob("*") if root is not None else ():
        if _CRASHED_NAME.fullmatch(file.name) is None:
            continue
        damage: object = None
        try:
            *lines, rest = file.read_bytes().split(b"\n")
        except FileNotFoundError:
            # Another start of the app removed it.
            continue
        except OSError as error:
            damage = error
        else:
            calls = {line.decode(errors="replace") for line in lines}
            records[file] = {call for call in calls if "\ufffd" not in call}
            if rest or records[file] != calls:
                damage = "a line is not whole"
        if damage is not None and file not in _told_damaged:
            _told_damaged.add(file)
            logger.warning("Damaged crash record %s: %s", file.name, damage)
    return records


def forget(session_id: int) -> None:
    """Remove the record of a command that ended with every process it started.

    Args:
        session_id: The command's session.
    """
    with contextlib.suppress(OSError):
        path = _record_file(session_id)
        if path is not None:
            path.unlink(missing_ok=True)
            path.with_suffix(_CALLS_SUFFIX).unlink(missing_ok=True)


def sweep_crashed() -> None:
    """End the commands that a crashed backend left, and remove the records of those that are gone."""
    root = _root()
    if root is None or not root.is_dir():
        return
    for folder in root.iterdir():
        if IS_WINDOWS and folder.suffix == f".{_LOCK_FILE}":
            # A crash can leave the lock file without its folder, or with the empty hidden one.
            # A new backend makes its hidden folder first and renames it at once, so only an old one is left over.
            hidden = root / f".{folder.stem}"
            with contextlib.suppress(OSError):
                if time.time() - hidden.stat().st_mtime > _START_SECONDS:
                    hidden.rmdir()
            if not hidden.exists() and not (root / folder.stem).exists():
                with contextlib.suppress(OSError):
                    folder.unlink()
            continue
        lock = _lock_path(folder, folder.name)
        try:
            fd = os.open(lock, os.O_RDWR)
        except OSError:
            continue
        try:
            lock_file(fd, blocking=False)
            if not folder.exists():
                # Another start of the app swept it between the open and the lock.
                continue
            records = [record for record in folder.iterdir() if record.name.isdecimal()]
            for record in records:
                calls = record.with_suffix(_CALLS_SUFFIX)
                if calls.exists():
                    (root / _CRASHED_FOLDER).mkdir(exist_ok=True)
                    calls.rename(root / _CRASHED_FOLDER / f"{folder.name}-{calls.name}")
                if _end_left(int(record.name), record.stat().st_mtime):
                    record.unlink()
            # A record that stays lets the next start try again.
            if not any(record.exists() for record in records):
                shutil.rmtree(folder, ignore_errors=True)
        except BlockingIOError:
            # Its backend still runs.
            continue
        except OSError:
            logger.warning("Could not end the commands of a crashed app", exc_info=True)
        finally:
            os.close(fd)
            # Windows removes no open file, so the lock file next to a removed folder goes last.
            if IS_WINDOWS and not folder.exists():
                with contextlib.suppress(OSError):
                    lock.unlink()


def _end_left(session_id: int, recorded: float) -> bool:
    """End one command of a crashed backend, unless another process has its pid now.

    Args:
        session_id: The command's session.
        recorded: The wall time of its record, right after its start.

    Returns:
        Whether the command is known to be gone.
    """
    table = _process_table()
    booted = next((started for pid, _, started in table or [] if pid == 1), None)
    if booted is None:
        return False
    if booted > recorded:
        return True
    leader = next((started for pid, _, started in table or [] if pid == session_id), None)
    if leader is not None and abs(leader - recorded) > _START_SLACK_SECONDS:
        return True
    end_session(session_id, leader_reaped=False)
    deadline = time.monotonic() + _GONE_WAIT_SECONDS
    # A killed process stays in the list until its parent reads its exit code.
    while _members(session_id) != []:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True
