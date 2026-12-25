"""End a pytest-xdist worker soon after its controller is gone.

execnet ends a worker with SIGINT 5 seconds after the controller's pipe closes. The worker then stays alive for as
long as a non-daemon thread of a test runs, and the programs that the test started stay alive too. So stopped test
runs left workers behind, with several hundred megabytes each.
"""

from __future__ import annotations

import threading

# Tests replace attributes of os, subprocess and time. These names keep the real functions for the guard thread.
from os import _exit, getpid, getppid, kill
from signal import SIGKILL
from subprocess import DEVNULL, PIPE, Popen
from time import sleep

import pytest

_POLL_SECONDS = 1.0
_PS_TIMEOUT_SECONDS = 5.0


def _descendants(ps_output: str, root: int) -> list[int]:
    """Find each process below one process.

    Args:
        ps_output: Lines with a process id and its parent's id.
        root: The process to start from.

    Returns:
        The ids of its children, their children and so on, without ``root``.
    """
    children: dict[int, list[int]] = {}
    for line in ps_output.splitlines():
        pid, parent = map(int, line.split())
        children.setdefault(parent, []).append(pid)
    found = [root]
    for pid in found:
        found.extend(children.get(pid, []))
    return found[1:]


def _end_worker() -> None:
    """Kill the programs that this worker started, and then the worker."""
    try:
        # Not in a ``with`` block, which would wait without a limit for a ps that hangs. A test can change PATH.
        ps = Popen(["/bin/ps", "-axo", "pid=,ppid="], stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, text=True)
        output, _ = ps.communicate(timeout=_PS_TIMEOUT_SECONDS)
        for pid in _descendants(output, getpid()):
            # The list has ps itself, which ended.
            if pid != ps.pid:
                try:
                    kill(pid, SIGKILL)
                except OSError:
                    continue
    finally:
        # sys.exit() would wait for the threads of the test.
        _exit(1)


def _watch(controller: int) -> None:
    """Wait until the system gives this process a new parent, and then end it.

    Args:
        controller: The process id of the parent at the start. In a container it can be 1.
    """
    while getppid() == controller:
        sleep(_POLL_SECONDS)
    _end_worker()


def install(config: pytest.Config) -> None:
    """Start the guard thread in an xdist worker, and do nothing in each other process.

    Args:
        config: The pytest configuration. Only a worker's has ``workerinput``.
    """
    if hasattr(config, "workerinput"):
        threading.Thread(target=_watch, args=(getppid(),), name="orphan-worker-guard", daemon=True).start()
