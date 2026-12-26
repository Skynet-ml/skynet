"""End what a pytest-xdist worker leaves behind when its controller is gone.

execnet ends a worker with SIGINT 5 seconds after the controller's pipe closes, and the fixtures of the stopped test
clean up. The worker then stays alive for as long as a non-daemon thread of a test runs, and the programs that the
test started stay alive too. So stopped test runs left workers behind, with several hundred megabytes each.
"""

from __future__ import annotations

import atexit
import threading

# Tests replace attributes of os, subprocess and time. These names keep the real functions for the guard thread.
from os import _exit, getpid, getppid, kill
from subprocess import DEVNULL, PIPE, Popen
from time import sleep
from typing import Any

import pytest

try:
    from signal import SIGKILL
except ImportError:
    # Windows does not have this signal.
    SIGKILL: Any = None

_POLL_SECONDS = 1.0
# The 5 seconds of execnet, and time for the fixtures, which drop database schemas and containers.
_TEARDOWN_SECONDS = 15.0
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


def _kill_programs() -> None:
    """Kill the processes below this worker."""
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


def _at_exit(worker: int, controller: int) -> None:
    """Kill the programs of a worker that ends by itself after its controller is gone.

    Args:
        worker: The process id of the worker. A forked child has this exit hook too, and must do nothing.
        controller: The process id of the controller.
    """
    if getpid() == worker and getppid() != controller:
        _kill_programs()


def _watch(controller: int) -> None:
    """Wait until the system gives this process a new parent, and end it when it does not end by itself.

    Args:
        controller: The process id of the parent at the start. In a container it can be 1.
    """
    while getppid() == controller:
        sleep(_POLL_SECONDS)
    sleep(_TEARDOWN_SECONDS)
    try:
        _kill_programs()
    finally:
        # sys.exit() would wait for the threads of the test.
        _exit(1)


def install(config: pytest.Config) -> None:
    """Start the guard in an xdist worker, and do nothing in each other process.

    It does nothing on Windows. A process there keeps the id of its parent after the parent ends, so the guard could
    not see that the controller is gone.

    Args:
        config: The pytest configuration. Only a worker's has ``workerinput``.
    """
    if SIGKILL is not None and hasattr(config, "workerinput"):
        controller = getppid()
        atexit.register(_at_exit, getpid(), controller)
        threading.Thread(target=_watch, args=(controller,), name="orphan-worker-guard", daemon=True).start()
