"""Warn before this Mac runs out of disk space or memory.

The limits come from T3 Code (MIT License, Copyright (c) 2026 T3 Tools Inc.). The app asks for the warnings while a
window shows them, so this module measures only then. Each warning has the time when it began: the app hides one
warning by that time, and a new one shows again.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..config import settings

_GIB = 1024**3
_DISK_BYTES = 5 * _GIB
_DISK_SHARE = 0.05
# A warning ends only well above its limit, so that it does not come and go at the limit.
_DISK_EXIT = 1.25
_MEMORY_BYTES = 8 * _GIB
# The memory pressure of macOS: 1 is normal, 2 is a warning, 4 is critical.
_PRESSURE_WARNING = 2
_PRESSURE_CRITICAL = 4
_NORMAL_LOOKS = 2
# A browser asks only once a minute for a hidden window, and that is still the same warning.
_GAP_SECONDS = 150.0

_LIBPROC = "/usr/lib/libproc.dylib"
# ``struct rusage_info_v0``: 16 bytes of UUID, then ten 64-bit numbers. The eighth is ``ri_phys_footprint``.
_FOOTPRINT = 7

_lock = threading.Lock()
_open: dict[str, dict[str, Any]] = {}
_asked_at = 0.0


class _Usage(ctypes.Structure):
    """The answer of ``proc_pid_rusage``."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("numbers", ctypes.c_uint64 * 10)]


def _disk() -> tuple[int, int] | None:
    """Measure the fullest disk that Skynet or the CLIs write to.

    Returns:
        Its free and total bytes, or ``None`` when no disk can be read.
    """
    found = []
    for folder in {Path(settings.local_state_dir or Path.home()), Path.home()}:
        try:
            usage = shutil.disk_usage(folder)
        except OSError:
            continue
        found.append((usage.free, usage.total))
    return min(found, key=lambda disk: disk[0] / _disk_limit(disk[1]), default=None)


def _disk_limit(total: int) -> float:
    """Return the free space below which agents soon fail.

    Args:
        total: The size of the disk.

    Returns:
        The limit in bytes.
    """
    return max(1.0, min(_DISK_BYTES, total * _DISK_SHARE))


def _pressure() -> int:
    """Read the memory pressure of macOS.

    It uses no ``sysctl`` process, because a new process can fail to start when memory is low.

    Returns:
        The level, or 0 when this system does not tell it.
    """
    if sys.platform != "darwin":
        return 0
    level = ctypes.c_int(0)
    size = ctypes.c_size_t(ctypes.sizeof(level))
    failed = ctypes.CDLL(None).sysctlbyname(
        b"kern.memorystatus_vm_pressure_level", ctypes.byref(level), ctypes.byref(size), None, ctypes.c_size_t(0)
    )
    return 0 if failed else level.value


def _used_memory(root: int) -> int:
    """Add up the memory of a process and everything it started.

    Args:
        root: The process id.

    Returns:
        The bytes, as the Activity Monitor counts them.
    """
    libproc = ctypes.CDLL(_LIBPROC)
    total, seen, waiting = 0, {root}, [root]
    while waiting:
        pid = waiting.pop()
        usage = _Usage()
        if libproc.proc_pid_rusage(pid, 0, ctypes.byref(usage)) == 0:
            total += usage.numbers[_FOOTPRINT]
        children = (ctypes.c_int * 4096)()
        count = libproc.proc_listchildpids(pid, children, ctypes.sizeof(children))
        new = {child for child in children[: max(count, 0)] if child > 0} - seen
        seen |= new
        waiting.extend(new)
    return total


def _look_at_disk(now: float) -> None:
    """Open, keep or end the disk warning.

    Args:
        now: The time.
    """
    disk = _disk()
    if disk is None:
        return
    free, total = disk
    limit = _disk_limit(total) * (_DISK_EXIT if "disk" in _open else 1)
    if free >= limit:
        _open.pop("disk", None)
        return
    _open.setdefault("disk", {"since": now})["bytes"] = free


def _look_at_memory(now: float) -> None:
    """Open, keep or end the memory warning.

    Args:
        now: The time.
    """
    pressure = _pressure()
    used = _used_memory(os.getpid()) if pressure >= _PRESSURE_WARNING else 0
    entry = _open.get("memory")
    if used <= _MEMORY_BYTES:
        if entry is not None:
            entry["normal"] += 1
            if entry["normal"] >= _NORMAL_LOOKS:
                del _open["memory"]
        return
    critical = pressure >= _PRESSURE_CRITICAL
    # Critical pressure is a new warning: the user can have hidden the first one.
    if entry is None or (critical and not entry["critical"]):
        entry = _open["memory"] = {"since": now, "critical": critical}
    entry.update(bytes=used, normal=0)


def read_warnings() -> list[dict[str, Any]]:
    """Measure this Mac and return what the user must know.

    Returns:
        ``{kind, since, bytes}`` for each warning, memory first. ``kind`` is ``memory`` or ``disk``, ``since`` is
        the Unix time when the warning began, and ``bytes`` is the memory in use or the free disk space.
    """
    global _asked_at
    with _lock:
        now = time.time()
        if now - _asked_at > _GAP_SECONDS:
            _open.clear()
        _asked_at = now
        _look_at_memory(now)
        _look_at_disk(now)
        return [
            {"kind": kind, "since": _open[kind]["since"], "bytes": _open[kind]["bytes"]}
            for kind in ("memory", "disk")
            if kind in _open
        ]
