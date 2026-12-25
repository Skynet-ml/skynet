"""Tests that an xdist worker and its programs end when the controller is killed."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import orphan_worker_guard

_BACKEND = Path(orphan_worker_guard.__file__).parent
# execnet alone never ends this worker, because Python waits for the thread at exit.
_SUITE = """
import os
import subprocess
import threading
import time
from pathlib import Path

def test_blocked():
    child = subprocess.Popen(["sleep", "300"], start_new_session=True)
    thread = threading.Thread(target=time.sleep, args=(300,))
    thread.start()
    ready = Path("ready.tmp")
    ready.write_text(f"{os.getpid()} {child.pid}")
    ready.rename("ready")
    thread.join()
"""


def _alive(pid: int) -> bool:
    """Tell if a process still runs.

    Args:
        pid: The process id.

    Returns:
        ``False`` when the process ended, also when no parent collected it yet.
    """
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout
    return bool(state.strip()) and not state.strip().startswith("Z")


def test_descendants_leaves_other_processes_out() -> None:
    """Only children, and their children, are in the list."""
    listing = "  1 0\n 10 1\n 11 10\n 12 11\n 20 1\n 21 20\n"

    assert orphan_worker_guard._descendants(listing, 10) == [11, 12]


@pytest.mark.parametrize("stop", [signal.SIGKILL, signal.SIGTERM])
def test_worker_and_its_program_end_after_the_controller(tmp_path: Path, stop: signal.Signals) -> None:
    """Kill only the controller while a test blocks, and wait for the worker and its program to end.

    Args:
        tmp_path: Holds the temporary suite.
        stop: The signal that ends the controller.
    """
    (tmp_path / "test_suite.py").write_text(_SUITE)
    # Not the backend's conftest.py, whose product imports take seconds.
    (tmp_path / "conftest.py").write_text("from orphan_worker_guard import install as pytest_configure  # noqa: F401\n")
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    controller = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "-n", "1", "-p", "no:cacheprovider", "test_suite.py"],
        cwd=tmp_path,
        env={**environment, "PYTHONPATH": str(_BACKEND)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pids: list[int] = []
    try:
        ready = tmp_path / "ready"
        deadline = time.monotonic() + 60
        while not ready.exists():
            assert controller.poll() is None, "the controller ended before the test started"
            assert time.monotonic() < deadline, "the worker did not start the test"
            time.sleep(0.05)
        pids = [int(pid) for pid in ready.read_text().split()]
        assert all(_alive(pid) for pid in pids)

        controller.send_signal(stop)
        controller.wait(timeout=30)

        deadline = time.monotonic() + 30
        while any(_alive(pid) for pid in pids):
            assert time.monotonic() < deadline, "the worker or its program outlived the controller"
            time.sleep(0.1)
    finally:
        controller.kill()
        controller.wait()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
