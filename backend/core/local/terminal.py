"""A real shell in a pseudo-terminal, as the Claude and Codex desktop apps run theirs.

The user's login shell (``$SHELL -l``, else zsh, bash or sh) starts in the home folder with
``TERM=xterm-256color`` and truecolor. A thread keeps its raw output with absolute offsets,
so an xterm.js view can stream it and draw the whole screen again after a reconnect. Keys
and size changes go to the shell as they are.

The Add provider sign-in (``host_login``) and the Mac app's Terminal tab
(``app_terminal``) both use :class:`TerminalSession`.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from core.local import cli_settings
from core.local.claude_code import search_path
from core.local.cli_probe import cli_env, cli_folder_env
from core.platform_compat import fcntl, pty, termios

Status = Literal["running", "done", "failed"]

COLUMNS = 100
ROWS = 30
# The terminal keeps this much output, so a reconnect can draw the screen again.
_OUTPUT_LIMIT = 512_000
_STOP_GRACE_SECONDS = 2.0
_EXIT_POLL_SECONDS = 0.5
_STREAM_TICK_SECONDS = 0.03
# The shells to try, in order, when ``$SHELL`` is not set or not there.
_SHELLS = ("/bin/zsh", "/bin/bash", "/bin/sh")
# The new session's leader takes the pty as its controlling terminal, then becomes the shell.
# Without it Ctrl+C reaches no process and ``ps`` cannot tell which command holds the terminal.
# A helper does it because ``preexec_fn`` is not safe in a server with threads.
# It also restores SIGINT and SIGQUIT: a server started in the background ignores them, bash
# inherits that, and then Ctrl+C stops nothing.
_TAKE_TERMINAL = (
    "import fcntl,os,signal,sys,termios;"
    "signal.signal(signal.SIGINT,signal.SIG_DFL);signal.signal(signal.SIGQUIT,signal.SIG_DFL);"
    "fcntl.ioctl(0,termios.TIOCSCTTY,0);os.execv(sys.argv[1],sys.argv[1:])"
)


def default_shell() -> str:
    """Pick the user's shell: ``$SHELL`` when it is there, else zsh, bash or sh.

    Returns:
        The shell's path.
    """
    shell = os.environ.get("SHELL", "")
    if shell.startswith("/") and os.access(shell, os.X_OK):
        return shell
    return next((path for path in _SHELLS if os.access(path, os.X_OK)), "/bin/sh")


def shell_env(
    extra: dict[str, str] | None = None, path: str | None = None, provider_id: str | None = None
) -> dict[str, str]:
    """Build the shell's environment.

    Args:
        extra: Variables a caller sets.
        path: The ``PATH`` to use; ``None`` uses the host CLI search path.
        provider_id: The CLI that the terminal runs, for the user's variables of that CLI.

    Returns:
        The environment, with the terminal type that xterm.js draws.
    """
    return {
        **cli_env(),
        **(cli_settings.user_env(provider_id) if provider_id else {}),
        # A ``claude`` or ``codex`` that the user types here must use the sign-in that the chats use.
        **cli_folder_env("CLAUDE_CONFIG_DIR", "CODEX_HOME"),
        "PATH": path or search_path(),
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "TERM_PROGRAM": "Skynet",
        **(extra or {}),
    }


class TerminalSession:
    """One login shell in a pseudo-terminal, and the output it wrote."""

    def __init__(self, columns: int = COLUMNS, rows: int = ROWS) -> None:
        """Set up a terminal that has not started yet.

        Args:
            columns: The width in cells.
            rows: The height in cells.
        """
        self.columns = columns
        self.rows = rows
        self.status: Status = "running"
        self.exit_code: int | None = None
        self.started = time.monotonic()
        self.last_output = 0.0
        self.output = ""
        self.dropped = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.proc: subprocess.Popen[bytes] | None = None
        self.master: int | None = None
        self.lock = threading.Lock()
        # Keys the pty did not take yet; the read thread sends them when it can.
        self.pending = bytearray()
        self.write_lock = threading.Lock()
        self.on_exit: Callable[[], None] = lambda: None

    def start(self, env: dict[str, str], cwd: Path | None = None, argv: list[str] | None = None) -> None:
        """Start the login shell and read its output in a thread.

        Args:
            env: The environment, usually from :func:`shell_env`.
            cwd: The start folder; ``None`` is the home folder.
            argv: The shell's command line; ``None`` is ``[default_shell(), "-l"]``.

        Raises:
            OSError: When the shell cannot start.
        """
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.columns, 0, 0))
        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-c", _TAKE_TERMINAL, *(argv or [default_shell(), "-l"])],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                cwd=str(cwd or Path.home()),
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            os.close(master)
            raise
        finally:
            os.close(slave)
        # A program that does not read its input fills the pty; a blocking write would then
        # stop the caller, often the server's event loop. ``_pump`` sends what is left.
        os.set_blocking(master, False)
        self.proc, self.master = proc, master
        threading.Thread(target=self._pump, daemon=True).start()

    def feed(self, data: bytes) -> str:
        """Keep output the shell wrote.

        Args:
            data: The bytes.

        Returns:
            The decoded text.
        """
        text = self.decoder.decode(data)
        with self.lock:
            self.last_output = time.monotonic()
            self.output += text
            if len(self.output) > _OUTPUT_LIMIT:
                cut = len(self.output) - _OUTPUT_LIMIT
                self.output = self.output[cut:]
                self.dropped += cut
        return text

    def read(self, since: int) -> tuple[str, int]:
        """Return the output after an offset.

        Args:
            since: The offset the reader has; older output that is gone is skipped.

        Returns:
            The new output and the offset after it.
        """
        with self.lock:
            end = self.dropped + len(self.output)
            return self.output[max(since - self.dropped, 0) :], end

    async def wait_output(self, since: int, wait: float) -> tuple[str, int]:
        """Return the output after an offset, waiting a short time for new output or an end.

        Args:
            since: The offset the reader has.
            wait: How long to wait, in seconds.

        Returns:
            The new output (maybe empty) and the offset after it.
        """
        deadline = time.monotonic() + wait
        while True:
            # The status first: the shell's last output comes before its end, so none is lost.
            ended = self.status != "running"
            data, offset = self.read(since)
            # An offset past the end comes from a reader of the shell before this one: answer now,
            # so the reader sees the new shell's id at once.
            if data or ended or since > offset or time.monotonic() >= deadline:
                return data, offset
            await asyncio.sleep(_STREAM_TICK_SECONDS)

    def write(self, data: str) -> None:
        """Send keys to the shell while it runs.

        Args:
            data: The keys, for example ``"ls\\r"`` or an arrow key's escape sequence.
        """
        if data and self.status == "running" and self.master is not None:
            with self.write_lock:
                self.pending += data.encode()
                self._flush()

    def _flush(self) -> None:
        """Send the waiting keys that the pty takes now, and keep the rest.

        The caller holds ``write_lock``, so ``_pump`` cannot close the pty during the write.
        """
        while self.pending and self.master is not None:
            try:
                sent = os.write(self.master, self.pending)
            except BlockingIOError:
                return
            except OSError:
                self.pending.clear()
                return
            del self.pending[:sent]

    def resize(self, columns: int, rows: int) -> None:
        """Give the shell a new size; the kernel tells the running command.

        Args:
            columns: The width in cells.
            rows: The height in cells.
        """
        self.columns, self.rows = columns, rows
        if self.master is not None:
            with contextlib.suppress(OSError):
                fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def kill(self) -> None:
        """Stop the shell's process group and the job in front of it. Safe to call twice.

        A shell with job control runs each command in its own process group, so the shell's
        group alone misses it. A job that outlives the hangup (a server that reloads on SIGHUP)
        is killed after the grace time.
        """
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        groups = {proc.pid}
        master = self.master
        if master is not None:
            # Before the shell owns the pty, the foreground group can be this process's own.
            # Only a group inside the shell's session is the shell's job.
            with contextlib.suppress(OSError):
                front = os.tcgetpgrp(master)
                if front > 0 and os.getsid(front) == proc.pid:
                    groups.add(front)
        for group in groups:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGHUP)
        deadline = time.monotonic() + _STOP_GRACE_SECONDS
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(_STOP_GRACE_SECONDS)
        for group in groups - {proc.pid}:
            while time.monotonic() < deadline and _group_alive(group):
                time.sleep(0.05)
        for group in groups:
            if group == proc.pid and proc.poll() is not None:
                continue
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)
        # A caller such as the backend's exit takes the return as the shell's end.
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(_STOP_GRACE_SECONDS)

    def _pump(self) -> None:
        """Keep the shell's output until it exits, then record how it ended."""
        assert self.master is not None
        assert self.proc is not None
        while True:
            # A process that left the shell can hold the pty open for good, so the shell's own
            # end also ends the read; otherwise the session would show "running" forever.
            waiting = [self.master] if self.pending else []
            ready, writable, _ = select.select([self.master], waiting, [], _EXIT_POLL_SECONDS)
            if writable:
                with self.write_lock:
                    self._flush()
            if not ready:
                if self.proc.poll() is not None:
                    break
                continue
            try:
                data = os.read(self.master, 65536)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not data:
                break
            self.feed(data)
        code = self.proc.wait()
        with self.write_lock:
            with contextlib.suppress(OSError):
                os.close(self.master)
            self.master = None
            self.pending.clear()
        if self.status == "running":
            self.exit_code = code
            self.status = "done" if code == 0 else "failed"
        self.on_exit()


def _group_alive(group: int) -> bool:
    """Return whether a process group still has a process.

    Args:
        group: The process group id.

    Returns:
        ``True`` while a process of the group runs.
    """
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
