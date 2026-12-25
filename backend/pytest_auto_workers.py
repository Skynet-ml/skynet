"""Bound the xdist worker count of ``-n auto`` by the CPUs and the memory that are free now.

By default, xdist starts one worker for each CPU. Test runs in parallel worktrees
then start many times more workers than the machine can run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path

import pytest

_GIB = 1024**3
WORKER_BYTES = _GIB
_MEMINFO = Path("/proc/meminfo")


def bounded_workers(default: int, cpus: int, load: float, available: int | None) -> int:
    """Return the number of workers that the free CPUs and the free memory can hold.

    Args:
        default: The count that xdist selects. It respects the CPU affinity.
        cpus: All CPUs of the machine, because the load average counts all its processes.
        load: The 1-minute load average.
        available: The available memory in bytes, or ``None`` when it is not known.

    Returns:
        A count from 1 to ``default``.
    """
    bounds = [default, round(cpus - load)]
    if available is not None:
        bounds.append(available // WORKER_BYTES)
    return max(1, min(bounds))


def meminfo_available(text: str) -> int | None:
    """Read the available memory from Linux ``/proc/meminfo``.

    Args:
        text: The content of the file.

    Returns:
        The available bytes, or ``None`` when the text does not hold them.
    """
    match = re.search(r"^MemAvailable:\s+(\d+) kB", text, re.MULTILINE)
    return int(match[1]) * 1024 if match else None


def vm_stat_available(text: str) -> int | None:
    """Read the available memory from the output of macOS ``vm_stat``.

    Args:
        text: The output of the command.

    Returns:
        The approximate available bytes, or ``None`` when the text does not hold them. The value can be too high,
        because macOS may have to compress or write out inactive pages before it can use them again.
    """
    size = re.search(r"page size of (\d+) bytes", text)
    pages = re.findall(r"^Pages (?:free|inactive|speculative):\s+(\d+)\.", text, re.MULTILINE)
    return int(size[1]) * sum(map(int, pages)) if size and pages else None


def available_memory() -> int | None:
    """Measure the available memory without psutil, which is not a development dependency.

    Returns:
        The available bytes, or ``None`` when this machine does not tell them.
    """
    try:
        if sys.platform == "darwin":
            result = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=5, check=True)
            return vm_stat_available(result.stdout)
        return meminfo_available(_MEMINFO.read_text())
    except (OSError, subprocess.SubprocessError):
        return None


def _has_explicit_count() -> bool:
    """Tell whether the environment gives xdist a worker count.

    Returns:
        Whether the value is an integer. xdist ignores each other value.
    """
    try:
        int(os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS", ""))
    except ValueError:
        return False
    return True


# ``optionalhook``: the hook is unknown when a run turns xdist off with ``-p no:xdist``.
@pytest.hookimpl(wrapper=True, optionalhook=True)
def pytest_xdist_auto_num_workers() -> Generator[None, int, int]:
    """Lower the count that xdist selects for ``-n auto``. xdist does not call this for ``-n 4``.

    Yields:
        Nothing.

    Returns:
        The worker count.
    """
    default = yield
    # One CI job owns its runner, and the load of its own setup steps must not lower the count.
    if os.environ.get("CI") or _has_explicit_count():
        return default
    try:
        load = os.getloadavg()[0]
    except OSError:
        return default
    return bounded_workers(default, os.cpu_count() or default, load, available_memory())
