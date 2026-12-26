"""Tests for the process checks of ``command_groups``: the alive check, and the job objects of Windows."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.platform_compat import IS_WINDOWS, new_group_kwargs
from core.service_gateway.agents import command_groups

_real_windows = pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
_SLEEP = "import time; time.sleep(300)"
# Starts a child when it reads a line, tells its pid, and ends or stays.
_PARENT = f"""
import subprocess, sys, time
sys.stdin.readline()
print(subprocess.Popen([sys.executable, "-c", {_SLEEP!r}], stdout=subprocess.DEVNULL).pid, flush=True)
time.sleep(300 if sys.argv[1] == "stay" else 0)
"""


def _wait_until(done: Callable[[], bool]) -> None:
    """Wait for a condition.

    Args:
        done: The condition.
    """
    deadline = time.monotonic() + 30
    while not done():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.05)


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """Give a starter of Python processes, and end them after the test.

    Args:
        tmp_path: Holds the records.
        monkeypatch: Moves the records there.

    Yields:
        The starter.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(command_groups, "_own_folder", None)
    started: list[subprocess.Popen[str]] = []

    def run(code: str, *args: str) -> subprocess.Popen[str]:
        """Start one process.

        Args:
            code: Its Python code.
            args: Its arguments.

        Returns:
            The process.
        """
        process = subprocess.Popen(
            [sys.executable, "-c", code, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            **new_group_kwargs(),
        )
        started.append(process)
        return process

    yield run
    for process in started:
        process.kill()
        process.communicate()
    if command_groups._own_folder is not None:
        os.close(command_groups._own_folder[1])


def _start_child(parent: subprocess.Popen[str]) -> int:
    """Let a parent start its child.

    Args:
        parent: A process that runs ``_PARENT``.

    Returns:
        The child's pid.
    """
    assert parent.stdin is not None
    assert parent.stdout is not None
    parent.stdin.write("go\n")
    parent.stdin.flush()
    return int(parent.stdout.readline())


@pytest.mark.parametrize(
    "_system",
    [
        pytest.param("windows", marks=[pytest.mark.windows, _real_windows]),
        pytest.param("unix", marks=pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")),
    ],
)
def test_the_alive_check_does_not_disturb_the_process(
    _system: str, start: Callable[..., subprocess.Popen[str]]
) -> None:
    """A live process stays alive and uninterrupted, and a process that ended is not alive."""
    process = start("import sys; sys.stdin.readline(); print('unharmed', flush=True)")
    for _ in range(20):
        assert command_groups.process_alive(process.pid)
    assert process.communicate("go\n", timeout=30)[0].strip() == "unharmed"
    assert process.returncode == 0
    assert not command_groups.process_alive(process.pid)


class _Kernel32:
    """Stands in for the Windows library in the alive check."""

    def __init__(self, handle: int | None, waited: int) -> None:
        """Set the answers.

        Args:
            handle: What ``OpenProcess`` gives.
            waited: What ``WaitForSingleObject`` gives.
        """
        self.handle, self.waited, self.closed = handle, waited, 0

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int | None:  # noqa: N802
        """Open a process.

        Args:
            access: The rights.
            inherit: Whether children get the handle.
            pid: The process.

        Returns:
            The handle.
        """
        return self.handle

    def WaitForSingleObject(self, handle: int, milliseconds: int) -> int:  # noqa: N802
        """Look whether the process ended.

        Args:
            handle: The process.
            milliseconds: The wait.

        Returns:
            The answer.
        """
        return self.waited

    def CloseHandle(self, handle: int) -> int:  # noqa: N802
        """Close a handle.

        Args:
            handle: The handle.

        Returns:
            1, as Windows does.
        """
        self.closed += 1
        return 1


@pytest.mark.parametrize(
    ("handle", "waited", "error", "alive"),
    [(7, 0x102, 0, True), (7, 0, 0, False), (None, 0, 87, False), (None, 0, 5, True)],
    ids=["runs", "ended", "no such pid", "of another user"],
)
def test_the_alive_check_sends_no_signal_on_windows(
    handle: int | None, waited: int, error: int, alive: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows the check opens the process and never calls ``os.kill``, which would send Ctrl+C."""

    def refuse(*_args: Any) -> None:
        """Fail the test.

        Args:
            _args: The signal call.
        """
        raise AssertionError("os.kill on Windows")

    kernel32 = _Kernel32(handle, waited)
    monkeypatch.setattr(command_groups, "IS_WINDOWS", True)
    monkeypatch.setattr(command_groups, "_kernel32", kernel32)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)
    monkeypatch.setattr(os, "kill", refuse)
    assert command_groups.process_alive(4321) is alive
    assert kernel32.closed == (1 if handle else 0)


class _JobKernel32:
    """Stands in for the Windows library with one job for each remembered process."""

    def __init__(self) -> None:
        """Start with no job."""
        self.active: dict[int, int] = {}
        self.ended: list[int] = []

    def OpenProcess(self, *_args: Any) -> int:  # noqa: N802
        """Open a process.

        Args:
            _args: The rights and the process.

        Returns:
            The handle.
        """
        return 1

    def CreateJobObjectW(self, *_args: Any) -> int:  # noqa: N802
        """Make a job with one process.

        Args:
            _args: The security and the name.

        Returns:
            The handle: 101, 102 and so on.
        """
        job = 101 + len(self.active)
        self.active[job] = 1
        return job

    def SetInformationJobObject(self, *_args: Any) -> int:  # noqa: N802
        """Set the limits.

        Args:
            _args: The job and its limits.

        Returns:
            1, as Windows does.
        """
        return 1

    AssignProcessToJobObject = CloseHandle = SetInformationJobObject

    def QueryInformationJobObject(self, job: int, _kind: int, answer: Any, *_args: Any) -> int:  # noqa: N802
        """Count the processes of a job.

        Args:
            job: The job.
            _kind: What to read.
            answer: Gets the count.
            _args: The sizes.

        Returns:
            1, as Windows does.
        """
        answer._obj.active = self.active[job]
        return 1

    def TerminateJobObject(self, job: int, _code: int) -> int:  # noqa: N802
        """End a job.

        Args:
            job: The job.
            _code: The exit code.

        Returns:
            1, as Windows does.
        """
        self.ended.append(job)
        self.active[job] = 0
        return 1


@pytest.mark.parametrize("first_has_child", [False, True])
def test_a_stop_does_not_reach_a_new_process_with_the_same_pid(
    first_has_child: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows gives the pid of an ended CLI to another one; a stop of the first leaves the second alone."""
    kernel32 = _JobKernel32()
    monkeypatch.setattr(command_groups, "IS_WINDOWS", True)
    monkeypatch.setattr(command_groups, "_kernel32", kernel32)
    monkeypatch.setattr(command_groups, "_jobs", {})
    monkeypatch.setattr(command_groups, "_record_file", lambda pid: tmp_path / str(pid))
    first = command_groups.remember(4242)
    assert first is not None
    kernel32.active[first.handle] = int(first_has_child)
    second = command_groups.remember(4242)
    assert second is not None
    command_groups.end_session(4242, leader_reaped=True, job=first)
    assert kernel32.ended == []
    command_groups.end_session(4242, leader_reaped=True, job=second)
    assert kernel32.ended == [second.handle]


@pytest.mark.windows
@_real_windows
@pytest.mark.parametrize("parent_does", ["stay", "end"])
def test_the_end_of_a_session_ends_its_children_on_windows(
    parent_does: str, start: Callable[..., subprocess.Popen[str]]
) -> None:
    """The job finds the child also after its parent ended, and leaves another process alone."""
    other = start(_SLEEP)
    parent = start(_PARENT, parent_does)
    command_groups.remember(parent.pid)
    child = _start_child(parent)
    if parent_does == "end":
        parent.wait(timeout=30)
    assert command_groups.process_alive(child)
    assert command_groups.session_lives(parent.pid)
    command_groups.end_session(parent.pid, leader_reaped=parent_does == "end")
    _wait_until(lambda: not command_groups.process_alive(child))
    parent.wait(timeout=30)
    _wait_until(lambda: not command_groups.session_lives(parent.pid))
    assert command_groups.process_alive(other.pid)


@pytest.mark.windows
@_real_windows
def test_a_crash_of_the_backend_ends_its_commands_on_windows(start: Callable[..., subprocess.Popen[str]]) -> None:
    """Windows closes the job when the process that holds it dies, so the command ends too."""
    backend = start(
        "import subprocess, sys, time\n"
        "from core.service_gateway.agents import command_groups\n"
        f"command = subprocess.Popen([sys.executable, '-c', {_SLEEP!r}], stdout=subprocess.DEVNULL)\n"
        "command_groups.remember(command.pid)\n"
        "print(command.pid, flush=True)\n"
        "time.sleep(300)\n"
    )
    assert backend.stdout is not None
    command = int(backend.stdout.readline())
    assert command_groups.process_alive(command)
    backend.kill()
    _wait_until(lambda: not command_groups.process_alive(command))
