"""Tests for the differences between Unix and Windows. The Windows CI job runs the ``windows`` cases."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from core import platform_compat
from core.platform_compat import IS_WINDOWS, is_link, kill_tree, lock_file, new_group_kwargs, unlock_file

_BACKEND = Path(__file__).parents[2]
# Takes the lock of a file, says so, and holds it until the process ends.
_HOLD = """
import sys, time
from pathlib import Path
from core.platform_compat import lock_file
file = open(sys.argv[1], "a")
lock_file(file)
Path(sys.argv[2]).touch()
time.sleep(300)
"""
_START_HOLDER = "import subprocess, sys, time; subprocess.Popen([sys.executable, *sys.argv[1:]]); time.sleep(300)"


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("unix", marks=pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")),
    ]
)
def real_system() -> None:
    """Run a test on the real system, and give the case for Windows the ``windows`` marker."""


def _wait_for(path: Path, process: subprocess.Popen[Any]) -> None:
    """Wait until a child made a file.

    Args:
        path: The file.
        process: The child, which must still run.
    """
    deadline = time.monotonic() + 60
    while not path.exists():
        assert process.poll() is None, "the child ended too early"
        assert time.monotonic() < deadline, "the child did not take the lock"
        time.sleep(0.05)


def _wait_for_lock(path: Path) -> None:
    """Wait until nobody holds the lock of a file.

    Args:
        path: The file.
    """
    deadline = time.monotonic() + 30
    with path.open("a") as file:
        while True:
            try:
                lock_file(file, blocking=False)
                return
            except BlockingIOError:
                assert time.monotonic() < deadline, "a process still holds the lock"
                time.sleep(0.05)


@pytest.mark.usefixtures("real_system")
def test_second_process_cannot_take_a_held_lock(tmp_path: Path) -> None:
    """Refuse the lock that another process holds, and give it when that process dies.

    Args:
        tmp_path: Holds the lock file.
    """
    path, ready = tmp_path / "lock", tmp_path / "ready"
    child = subprocess.Popen([sys.executable, "-c", _HOLD, str(path), str(ready)], cwd=_BACKEND)
    try:
        _wait_for(ready, child)
        with path.open("a") as file, pytest.raises(BlockingIOError):
            lock_file(file, blocking=False)
    finally:
        child.kill()
        child.wait()
    _wait_for_lock(path)


@pytest.mark.usefixtures("real_system")
def test_lock_leaves_the_content_and_the_position_alone(tmp_path: Path) -> None:
    """Read a locked file through another handle, and take the lock again after each way to give it back.

    Args:
        tmp_path: Holds the lock file.
    """
    path = tmp_path / "lock"
    path.write_bytes(b"content")
    with path.open("r+b", buffering=0) as first, path.open("r+b", buffering=0) as second:
        first.seek(3)
        lock_file(first)
        assert first.tell() == 3
        assert path.read_bytes() == b"content"
        with pytest.raises(BlockingIOError):
            lock_file(second.fileno(), blocking=False)
        unlock_file(first)
        assert first.tell() == 3
        lock_file(second.fileno(), blocking=False)
    _wait_for_lock(path)
    assert path.stat().st_size == len(b"content")


@pytest.mark.usefixtures("real_system")
def test_kill_tree_ends_the_child_and_the_grandchild(tmp_path: Path) -> None:
    """Kill a child that started a grandchild. The grandchild's lock shows whether it still runs.

    Args:
        tmp_path: Holds the lock file.
    """
    path, ready = tmp_path / "lock", tmp_path / "ready"
    child = subprocess.Popen(
        [sys.executable, "-c", _START_HOLDER, "-c", _HOLD, str(path), str(ready)], cwd=_BACKEND, **new_group_kwargs()
    )
    try:
        _wait_for(ready, child)
        with path.open("a") as file, pytest.raises(BlockingIOError):
            lock_file(file, blocking=False)
    finally:
        kill_tree(child)
    child.wait(timeout=30)
    _wait_for_lock(path)
    kill_tree(child)


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
def test_is_link_finds_a_junction(tmp_path: Path) -> None:
    """Find a junction, which every Windows user can make with no special right.

    Args:
        tmp_path: Holds the folder and the junction.
    """
    folder, junction = tmp_path / "folder", tmp_path / "junction"
    folder.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(folder)], check=True, stdout=subprocess.DEVNULL)

    assert is_link(junction)
    assert not is_link(folder)


@pytest.mark.skipif(IS_WINDOWS, reason="a symbolic link needs a special right on Windows")
def test_is_link_finds_a_symbolic_link(tmp_path: Path) -> None:
    """Find a link, also one with no target, and nothing else.

    Args:
        tmp_path: Holds the paths.
    """
    (tmp_path / "file").touch()
    (tmp_path / "link").symlink_to(tmp_path / "file")
    (tmp_path / "broken").symlink_to(tmp_path / "missing")

    found = {name for name in ("file", "link", "broken", "missing") if is_link(tmp_path / name)}

    assert found == {"link", "broken"}


def test_windows_lock_waits_and_uses_one_far_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the Windows path with a fake ``msvcrt``: each call is on the same byte, and a wait has no limit.

    Args:
        tmp_path: Holds the lock file.
        monkeypatch: Sets the fake.
    """
    calls: list[tuple[int, str, int]] = []
    refusals = 20

    def locking(descriptor: int, mode: str, count: int) -> None:
        """Record the call, and refuse the first locks as the real function does.

        Args:
            descriptor: The file.
            mode: The mode.
            count: The number of bytes.

        Raises:
            PermissionError: While another handle has the lock.
        """
        calls.append((os.lseek(descriptor, 0, os.SEEK_CUR), mode, count))
        if len(calls) <= refusals:
            raise PermissionError

    fake = SimpleNamespace(locking=locking, LK_NBLCK="lock", LK_UNLCK="unlock")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "msvcrt", fake)
    monkeypatch.setattr(platform_compat, "_LOCK_POLL_SECONDS", 0)
    with (tmp_path / "lock").open("w+b", buffering=0) as file:
        file.write(b"content")
        with pytest.raises(BlockingIOError):
            lock_file(file, blocking=False)
        lock_file(file)
        unlock_file(file.fileno())
        assert file.tell() == len(b"content")

    offset = platform_compat._LOCK_OFFSET
    assert calls == [(offset, "lock", 1)] * (refusals + 1) + [(offset, "unlock", 1)]


@pytest.mark.parametrize("failure", [None, FileNotFoundError(), subprocess.TimeoutExpired("taskkill", 1)])
def test_windows_kill_uses_the_system_taskkill(failure: Exception | None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start ``taskkill`` by its full path, and kill the process itself also when that fails.

    Args:
        failure: What the start of ``taskkill`` raises.
        monkeypatch: Sets the fakes.
    """
    commands: list[list[str]] = []
    killed: list[bool] = []

    def run(command: list[str], **_: object) -> None:
        """Record the command.

        Args:
            command: The command.

        Raises:
            Exception: The failure of this case.
        """
        commands.append(command)
        if failure is not None:
            raise failure

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat.subprocess, "run", run)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")

    kill_tree(cast(Any, SimpleNamespace(pid=42, kill=lambda: killed.append(True))))

    assert commands == [[r"D:\Win\System32\taskkill.exe", "/T", "/F", "/PID", "42"]]
    assert killed == [True]
    assert new_group_kwargs() == {"creationflags": 0x08000200}
