"""A real shell in a pseudo-terminal, as the Claude and Codex desktop apps run theirs.

The user's login shell (``$SHELL -l``, else zsh, bash or sh) starts in the home folder with
``TERM=xterm-256color`` and truecolor. A thread keeps its raw output with absolute offsets,
so an xterm.js view can stream it and draw the whole screen again after a reconnect. Keys
and size changes go to the shell as they are.

On Windows the shell is PowerShell, else ``cmd.exe``, in a pseudoconsole (ConPTY). The order of the
shells is the order of T3 Code.

The Add provider sign-in (``host_login``) and the Mac app's Terminal tab
(``app_terminal``) both use :class:`TerminalSession`.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import ntpath
import os
import queue
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

from core.local import cli_settings
from core.local.claude_code import GIT_BASH_KEY, WINDOWS_ENV_KEYS, search_path
from core.local.cli_probe import cli_env, cli_folder_env
from core.platform_compat import IS_WINDOWS, fcntl, kill_tree, pty, termios

# pywinpty is a dependency on Windows only.
try:
    import winpty  # ty: ignore[import-not-found]
except ImportError:
    winpty: Any = None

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
# Windows reports this exit code for a process that still runs, so pywinpty gives no code for it.
_STILL_ACTIVE = 259


def find_program(name: str, path: str) -> str | None:
    """Find a Windows program in the folders of a ``PATH``.

    ``shutil.which`` also looks in the current folder on Windows, where a repository can hold a
    program with the same name.

    Args:
        name: The file name, such as ``node.exe``.
        path: The ``PATH``.

    Returns:
        The full path, or ``None`` when no absolute folder has the program.
    """
    folders = (folder.strip('"') for folder in path.split(";"))
    programs = (ntpath.join(folder, name) for folder in folders if ntpath.isabs(folder))
    # ``Path.is_file`` raises for a folder that the user cannot read.
    return next((program for program in programs if os.path.isfile(program)), None)  # noqa: PTH113


def default_shell() -> str:
    """Pick the user's shell: ``$SHELL`` when it is there, else zsh, bash or sh.

    On Windows: PowerShell 7 when it is there, else Windows PowerShell, else ``cmd.exe``.

    Returns:
        The shell's path.
    """
    if IS_WINDOWS:
        system = ntpath.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32")
        return (
            find_program("pwsh.exe", search_path())
            or find_program("powershell.exe", ntpath.join(system, "WindowsPowerShell", "v1.0"))
            or ntpath.join(system, "cmd.exe")
        )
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
    env = {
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
    if not IS_WINDOWS:
        return env
    # Windows ignores the case of a name, so ``Path`` and ``PATH`` must not both be there.
    # ``windows_env`` also sets PYTHONUTF8, which would change how the user's own Python programs run here.
    system = {name: os.environ[name] for name in (*WINDOWS_ENV_KEYS, GIT_BASH_KEY) if name in os.environ}
    return {**system, **{name.upper(): value for name, value in env.items()}}


class _Console:
    """A program in a Windows pseudoconsole, with the parts of ``Popen`` that this module uses.

    It uses pywinpty's ``PTY``. The ``PtyProcess`` of pywinpty sends the output through a local
    socket, which another program could reach.
    """

    def __init__(self, argv: list[str], env: dict[str, str], cwd: str, columns: int, rows: int) -> None:
        """Start the program.

        Args:
            argv: The program's full path and its arguments.
            env: The environment.
            cwd: The start folder.
            columns: The width in cells.
            rows: The height in cells.

        Raises:
            OSError: When the program cannot start.
        """
        if winpty is None:
            raise OSError("pywinpty is not installed")
        block = "".join(f"{name}={value}\0" for name, value in env.items())
        try:
            self._pty: Any = winpty.PTY(columns, rows, backend=winpty.Backend.ConPTY)
            started = self._pty.spawn(argv[0], cmdline=subprocess.list2cmdline(argv[1:]) or None, cwd=cwd, env=block)
        except winpty.WinptyError as exc:
            raise OSError(str(exc)) from exc
        if not started:
            raise OSError(f"cannot start {argv[0]}")
        self.pid: int = self._pty.pid
        self.returncode: int | None = None
        # A write waits up to 10 seconds for a program that does not read its input, so a thread does it.
        self._keys: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        # The bytes that the program did not take yet.
        self.waiting = 0
        self._waiting_lock = threading.Lock()
        threading.Thread(target=self._send_keys, args=(self._pty,), daemon=True).start()

    def _send_keys(self, console: Any) -> None:
        """Send the waiting keys until :meth:`close`.

        Args:
            console: The pseudoconsole.
        """
        while (keys := self._keys.get()) is not None:
            with contextlib.suppress(winpty.WinptyError, UnicodeError):
                console.write(keys)
            self._count(keys, -1)

    def _count(self, keys: str, sign: int) -> None:
        """Count keys in or out.

        Args:
            keys: The keys.
            sign: 1 for in and -1 for out.
        """
        with self._waiting_lock:
            self.waiting += sign * len(keys.encode(errors="replace"))

    def write(self, keys: str) -> None:
        """Queue keys for the program.

        Args:
            keys: The keys.
        """
        self._count(keys, 1)
        self._keys.put(keys)

    def read(self) -> str | None:
        """Wait for output.

        Returns:
            The output, or ``None`` after the program ended and all its output was read.
        """
        try:
            while not (text := self._pty.read(blocking=True)):
                if self._pty.iseof():
                    return None
                time.sleep(_STREAM_TICK_SECONDS)
        except winpty.WinptyError:
            return None
        return text

    def resize(self, columns: int, rows: int) -> None:
        """Change the size.

        Args:
            columns: The width in cells.
            rows: The height in cells.
        """
        console = self._pty
        if console is not None:
            with contextlib.suppress(winpty.WinptyError):
                console.set_size(columns, rows)

    def poll(self) -> int | None:
        """Return the exit code, or ``None`` while the program runs.

        Returns:
            The exit code.
        """
        console = self._pty
        if self.returncode is None and console is not None and not console.isalive():
            code = console.get_exitstatus()
            self.returncode = _STILL_ACTIVE if code is None else code
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        """Wait for the program's end.

        Args:
            timeout: How long to wait, in seconds; ``None`` waits without a limit.

        Returns:
            The exit code.

        Raises:
            subprocess.TimeoutExpired: When the program still runs after the timeout.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while (code := self.poll()) is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("console", cast(float, timeout))
            time.sleep(_STREAM_TICK_SECONDS)
        return code

    def kill(self) -> None:
        """End the program itself; :func:`kill_tree` ends its children first."""
        if self.poll() is None:
            os.kill(self.pid, signal.SIGTERM)

    def close(self) -> None:
        """Close the pseudoconsole after the program ended. Windows then ends what is still in it."""
        self._keys.put(None)
        self._pty = None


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
        self.proc: subprocess.Popen[bytes] | _Console | None = None
        self.master: int | None = None
        self.slave_name = ""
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
            argv: The shell's command line; ``None`` is ``[default_shell(), "-l"]``, and
                ``[default_shell()]`` on Windows.

        Raises:
            OSError: When the shell cannot start.
        """
        if IS_WINDOWS:
            console = _Console(argv or [default_shell()], env, str(cwd or Path.home()), self.columns, self.rows)
            self.proc = console
            threading.Thread(target=self._pump_console, args=(console,), daemon=True).start()
            return
        master, slave = pty.openpty()
        self.slave_name = os.ttyname(slave)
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
        if not data or self.status != "running":
            return
        if isinstance(self.proc, _Console):
            self.proc.write(data)
        elif self.master is not None:
            with self.write_lock:
                self.pending += data.encode()
                self._flush()

    def waiting_input(self) -> int:
        """Return how many bytes of input the running program did not take yet."""
        return self.proc.waiting if isinstance(self.proc, _Console) else len(self.pending)

    def reads_lines(self) -> bool:
        """Tell whether the kernel collects whole lines now, because no program reads single keys.

        Returns:
            Always false on Windows and for a terminal that ended.
        """
        flags = self._flags()
        return bool(flags and flags[3] & termios.ICANON)

    def interrupt_keys(self) -> bytes:
        """Return the keys that the kernel turns into a signal now, and that drop the input which no program read.

        Returns:
            Most often Ctrl+C, Ctrl+\\ and Ctrl+Z. Empty while a program has the signals off or asks to keep the
            input (``stty noflsh``), and on Windows, where nothing drops the input.
        """
        flags = self._flags()
        if not flags or flags[3] & (termios.ISIG | termios.NOFLSH) != termios.ISIG:
            return b""
        keys = b"".join(flags[6][name] for name in (termios.VINTR, termios.VQUIT, termios.VSUSP))
        # Linux and macOS have these two values for no key.
        return keys.replace(b"\x00", b"").replace(b"\xff", b"")

    def _flags(self) -> list[Any]:
        """Read the settings of the terminal.

        Returns:
            As ``termios.tcgetattr``. Empty on Windows and for a terminal that ended.
        """
        with self.write_lock:
            if IS_WINDOWS or self.master is None:
                return []
            try:
                return termios.tcgetattr(self.master)
            except (OSError, termios.error):
                return []

    def drop_input(self) -> None:
        """Drop the keys that no program read. The caller holds ``write_lock``.

        When the kernel took no more keys, its own two queues are full too, and an interrupt could not pass them.
        """
        if not self.pending or self.master is None:
            return
        self.pending.clear()
        with contextlib.suppress(OSError, termios.error):
            termios.tcflush(self.master, termios.TCOFLUSH)
            slave = os.open(self.slave_name, os.O_RDWR | os.O_NOCTTY)
            try:
                termios.tcflush(slave, termios.TCIFLUSH)
            finally:
                os.close(slave)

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
        if isinstance(self.proc, _Console):
            self.proc.resize(columns, rows)
        elif self.master is not None:
            with contextlib.suppress(OSError):
                fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def kill(self) -> None:
        """Stop the shell's process group and the job in front of it. Safe to call twice.

        A shell with job control runs each command in its own process group, so the shell's
        group alone misses it. A job that outlives the hangup (a server that reloads on SIGHUP)
        is killed after the grace time. Windows has no hangup, so there the process tree ends at once.
        """
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        if isinstance(proc, _Console):
            kill_tree(cast(Any, proc))
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(_STOP_GRACE_SECONDS)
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
        self._record_exit(code)

    def _pump_console(self, console: _Console) -> None:
        """Keep the output of a Windows shell until it exits, then record how it ended.

        Args:
            console: The shell.
        """
        while (text := console.read()) is not None:
            self.feed(text.encode(errors="replace"))
        code = console.wait()
        console.close()
        self._record_exit(code)

    def _record_exit(self, code: int) -> None:
        """Record how the shell ended, and tell the owner.

        Args:
            code: The exit code.
        """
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
