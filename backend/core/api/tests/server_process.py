"""Start a test's backend script in its own process, without a new import of the app for each test.

On Linux, a clean template process imports the app one time, and each server is a fork of it with its own arguments,
environment, folder, pid and signals. The template starts without anything from the pytest process, and it ends when
pytest ends. macOS can crash a process that forks after it loaded system frameworks, so a server is a new process there.
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import subprocess
import sys
import tempfile
import threading
from multiprocessing import forkserver
from multiprocessing.connection import Connection
from pathlib import Path
from typing import IO, Protocol
from unittest.mock import patch

_BACKEND = Path(__file__).parents[3]
# These differ for each test. The import of the app does not keep them, except for the caches of libraries.
_PER_TEST = frozenset({"HOME", "TMPDIR", "SHELL", "PYTEST_CURRENT_TEST"})
_context = multiprocessing.get_context("forkserver")
_template_env: dict[str, str] = {}
_template_pid: int | None = None


class ServerProcess(Protocol):
    """The part of ``subprocess.Popen`` that the tests use."""

    @property
    def stdout(self) -> IO[str] | None:
        """Return the server's output, or ``None`` when the test did not ask for it."""

    def poll(self) -> int | None:
        """Return the exit code, or ``None`` while the server runs."""

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the exit.

        Args:
            timeout: The most seconds to wait, or ``None`` for no limit.

        Returns:
            The exit code, negative for a signal.
        """

    def send_signal(self, sig: int) -> None:
        """Send a signal to a server that runs.

        Args:
            sig: The signal.
        """

    def kill(self) -> None:
        """Send SIGKILL to a server that runs."""


def _end_with_pytest() -> None:
    """End this server when pytest died without its clean-up."""
    pytest_process = multiprocessing.parent_process()
    assert pytest_process is not None
    pytest_process.join()
    os.kill(os.getpid(), signal.SIGKILL)


def _serve(script: str, args: tuple[str, ...], env: dict[str, str], output: Connection | None) -> None:
    """Run a script in the forked process as ``python -c`` does.

    Args:
        script: The code.
        args: Its arguments.
        env: The whole environment.
        output: Replaces the standard output, when given.
    """
    os.environ.clear()
    os.environ.update(env)
    tempfile.tempdir = None
    os.chdir(_BACKEND)
    if output is not None:
        os.dup2(output.fileno(), 1)
        output.close()
    sys.argv = ["-c", *args]
    threading.Thread(target=_end_with_pytest, daemon=True).start()
    exec(compile(script, "<string>", "exec"), {"__name__": "__main__"})


class _ForkedServer:
    """A server that the template forked, with the interface of ``subprocess.Popen``."""

    def __init__(self, script: str, args: tuple[str, ...], env: dict[str, str], *, capture: bool) -> None:
        """Fork the server.

        Args:
            script: The code.
            args: Its arguments.
            env: The whole environment.
            capture: Whether the test reads the output.
        """
        self.stdout: IO[str] | None = None
        reader, writer = _context.Pipe(duplex=False) if capture else (None, None)
        self._process = _context.Process(target=_serve, args=(script, args, env, writer))
        self._process.start()
        if reader is not None and writer is not None:
            # The server has its own copy, and the output ends only when no copy of the writer is open.
            writer.close()
            self.stdout = os.fdopen(os.dup(reader.fileno()), encoding="utf-8")
            reader.close()

    def poll(self) -> int | None:
        """Return the exit code.

        Returns:
            The code, negative for a signal, or ``None`` while the server runs.
        """
        return self._process.exitcode

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the exit.

        Args:
            timeout: The most seconds to wait, or ``None`` for no limit.

        Returns:
            The exit code.

        Raises:
            subprocess.TimeoutExpired: The server still runs.
        """
        self._process.join(timeout)
        code = self._process.exitcode
        if code is None:
            raise subprocess.TimeoutExpired("server", timeout or 0)
        return code

    def send_signal(self, sig: int) -> None:
        """Send a signal, unless the server ended.

        Args:
            sig: The signal.
        """
        if self.poll() is None and self._process.pid is not None:
            os.kill(self._process.pid, sig)

    def kill(self) -> None:
        """Send SIGKILL, unless the server ended."""
        self.send_signal(signal.SIGKILL)


def _fork_server_pid() -> int | None:
    """Return the pid of this process's fork server.

    Returns:
        The pid, or ``None`` when no test started one.
    """
    return vars(forkserver._forkserver)["_forkserver_pid"]


def _template_fits(env: dict[str, str]) -> bool:
    """Start the template for the first server, and tell whether it loaded the app with the same settings.

    Args:
        env: The server's environment.

    Returns:
        ``True`` when a fork has the settings that a new process would read from ``env``.
    """
    global _template_pid
    fixed = {name: value for name, value in env.items() if name not in _PER_TEST}
    if not _template_env:
        _template_env.update(fixed)
        # Python has one fork server for each process. When another test started it, it did not load the app from here.
        if _fork_server_pid() is not None:
            return False
        _context.set_forkserver_preload([f"{__package__}.server_template"])
        # The app loads with the first test's empty home folder, not with the developer's.
        with patch.dict(os.environ, env, clear=True):
            forkserver.ensure_running()
        _template_pid = _fork_server_pid()
    return _template_pid is not None and _template_pid == _fork_server_pid() and fixed == _template_env


def start_server(
    script: str, *args: str, home: Path, capture: bool = False, fresh: bool = False, **variables: str
) -> ServerProcess:
    """Start a backend script in its own process.

    Args:
        script: The code. It must start the server itself.
        *args: The code's arguments.
        home: The empty folder for the home folder and temporary files.
        capture: Whether the test reads the output.
        fresh: Always start a new Python. A forked server ends without its ``atexit`` hooks, so a test of an exit that
            runs them needs this. SIGTERM ends both kinds without them.
        **variables: More environment variables.

    Returns:
        The running process.
    """
    env = {**os.environ, "HOME": str(home), "TMPDIR": str(home), "PYTHONPATH": str(_BACKEND), **variables}
    if sys.platform == "linux" and not fresh and _template_fits(env):
        return _ForkedServer(script, args, env, capture=capture)
    return subprocess.Popen(
        [sys.executable, "-c", script, *args],
        cwd=_BACKEND,
        env=env,
        stdout=subprocess.PIPE if capture else None,
        text=True,
    )
