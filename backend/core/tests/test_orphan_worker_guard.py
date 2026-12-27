"""Tests that an xdist worker and its programs end when the controller is killed."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import orphan_worker_guard

_BACKEND = Path(orphan_worker_guard.__file__).parent
# With STUCK, execnet alone never ends this worker, because Python waits for the thread at exit.
_SUITE = """
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

@pytest.fixture
def resource():
    yield
    Path("cleaned").touch()

def test_blocked(resource):
    child = subprocess.Popen(["sleep", "300"], start_new_session=True)
    if STUCK:
        threading.Thread(target=time.sleep, args=(300,)).start()
    ready = Path("ready.tmp")
    ready.write_text(f"{os.getpid()} {child.pid}")
    ready.rename("ready")
    time.sleep(300)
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


@pytest.mark.skipif(sys.platform == "win32", reason="the guard does nothing on Windows")
@pytest.mark.parametrize(("stop", "stuck"), [("SIGKILL", True), ("SIGTERM", False)], ids=["stuck thread", "clean stop"])
def test_worker_and_its_program_end_after_the_controller(tmp_path: Path, stop: str, stuck: bool) -> None:
    """Kill only the controller while a test blocks. The fixture cleans up, and the worker and its program end.

    Args:
        tmp_path: Holds the temporary suite.
        stop: The name of the signal that ends the controller.
        stuck: Whether a thread of the test keeps the worker alive.
    """
    (tmp_path / "test_suite.py").write_text(f"STUCK = {stuck}\n{_SUITE}")
    # Not the backend's conftest.py, whose product imports take seconds. The short limit is still after execnet's stop.
    (tmp_path / "conftest.py").write_text(
        "import orphan_worker_guard\n"
        "orphan_worker_guard._TEARDOWN_SECONDS = 9.0\n"
        "pytest_configure = orphan_worker_guard.install\n"
    )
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

        controller.send_signal(signal.Signals[stop])
        controller.wait(timeout=30)

        deadline = time.monotonic() + 60
        while any(_alive(pid) for pid in pids):
            assert time.monotonic() < deadline, "the worker or its program outlived the controller"
            time.sleep(0.1)
        assert (tmp_path / "cleaned").exists(), "the guard ended the worker before the fixture cleaned up"
    finally:
        controller.kill()
        controller.wait()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)


def test_install_does_nothing_without_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start no guard in a worker on Windows, which has no SIGKILL.

    Args:
        monkeypatch: Takes the signal away and records the threads.
    """
    started: list[object] = []
    monkeypatch.setattr(orphan_worker_guard, "SIGKILL", None)
    monkeypatch.setattr(
        orphan_worker_guard, "threading", SimpleNamespace(Thread=lambda **kwargs: started.append(kwargs))
    )

    orphan_worker_guard.install(cast(Any, SimpleNamespace(workerinput={})))

    assert started == []
