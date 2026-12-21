"""The Mac app's Terminal tab: one real login shell for each chat.

The user and the chat's agent share the same shell. The user types in the tab; the agent
types with the ``terminal_write`` tool, and the tab shows each key as the shell echoes it.
A shell that ended starts again on the next open or write.

The agent hands work to the user with ``terminal_run``: it types one checked command line
and presses Enter, and the user finishes a sign-in, a password or a long-running process in
the tab. Prompt marks (:mod:`core.local.shell_integration`) tell when the shell waits and
when a command runs. A shell with no marks falls back to asking ``ps``.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from typing import Literal

from core.local.cli_login_folders import _ANSI
from core.local.shell_integration import MarkReader, launch
from core.local.terminal import TerminalSession, default_shell, shell_env

Phase = Literal["starting", "idle", "running", "exited"]
RunOutcome = Literal["typed", "unfinished", "busy", "in_use", "not_ready", "shell_gone"]

# The agent reads the end of the screen, not the whole history.
_TAIL_CHARS = 6000
_READ_CHARS = 40_000
# The agent's write returns once the shell's output stays quiet this long.
_QUIET_SECONDS = 0.6
_TICK_SECONDS = 0.05
_READY_SECONDS = 15.0
# A typed line that does not start a command in this time is unfinished (an open quote, say).
_START_SECONDS = 2.0
_BUSY_RETRIES = 2
_BUSY_RETRY_SECONDS = 1.5
_STOP_SECONDS = 3.0
_PARSE_SECONDS = 5.0
# Shells whose -n flag parses without running. In nushell -n skips the config and runs.
_PARSE_SHELLS = frozenset({"sh", "bash", "zsh", "ksh", "dash", "fish"})
_MAX_LINE = 4000
# A trailing single ``&`` sends the command to the background; the tab would not show it.
_BACKGROUND = re.compile(r"(?<!&)&\s*$")
# What the tab sends on its own, not the user: cursor position, focus, device attribute,
# mode, status, OSC and DCS replies. Every other key, arrows and Delete too, edits the shell's line.
_TERMINAL_REPLY = re.compile(
    r"\x1b\[\d+;\d+R|\x1b\[[IO]|\x1b\[[?>][\d;]*c|\x1b\[\??[\d;]*\$y"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\"
    r"|\x1b\[\d*n|\x1b\[\?\d+;\d+R"
)


class AppTerminal(TerminalSession):
    """A chat's shell; ``id`` changes when the shell starts again, so a view resets its offset."""

    def __init__(self, opened_by: Literal["agent", "user"] = "user") -> None:
        """Set up the shell with a new id.

        Args:
            opened_by: Who started the shell; the agent may stop only a shell it started.
        """
        super().__init__()
        self.id = uuid.uuid4().hex
        self.opened_by = opened_by
        self.marks: MarkReader | None = None
        self.prompts = 0
        self.commands = 0
        self.running_command = False
        self.last_exit: int | None = None
        self.user_typed = False
        self.typed_since_prompt = False

    def feed(self, data: bytes) -> str:
        """Keep the output, and follow the prompt marks in it.

        Args:
            data: Bytes the shell wrote.

        Returns:
            The decoded text.
        """
        text = super().feed(data)
        if self.marks is not None:
            for kind, code in self.marks.scan(text):
                if kind == "P":
                    self.prompts += 1
                    self.running_command = False
                    self.typed_since_prompt = False
                    self.last_exit = code
                else:
                    self.commands += 1
                    self.running_command = True
        return text

    def user_input(self, data: str) -> None:
        """Send the user's keys, and note that the user typed.

        Terminal replies (cursor reports, focus events) do not count; arrow keys do.

        Args:
            data: The keys from the tab.
        """
        if _TERMINAL_REPLY.sub("", data):
            self.user_typed = True
            # With no prompt marks, nothing else ends the half line: Enter, Ctrl+C or Ctrl+U do.
            self.typed_since_prompt = self.marks is not None or data[-1] not in "\r\x03\x15"
        self.write(data)

    def foreground_busy(self) -> bool:
        """Ask ``ps`` whether a command, not the shell, holds the terminal.

        ``tcgetpgrp`` on the pty master returns the shell on macOS even while a command runs,
        so the terminal's foreground group comes from ``ps``.

        Returns:
            ``True`` when another process group is in the foreground.
        """
        proc = self.proc
        if proc is None or self.status != "running":
            return False
        try:
            out = subprocess.run(
                ["ps", "-o", "tpgid=", "-p", str(proc.pid)], capture_output=True, text=True, timeout=2, check=False
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return False
        return out.isdigit() and int(out) not in (proc.pid, 0)

    def phase(self) -> Phase:
        """Return what the shell does now.

        Returns:
            ``starting`` before the first prompt, ``idle`` at a prompt, ``running`` while a
            command runs, ``exited`` after the shell ended.
        """
        if self.status != "running":
            return "exited"
        if self.marks is not None:
            if self.prompts == 0:
                return "starting"
            if self.running_command:
                return "running"
        return "running" if self.foreground_busy() else "idle"


_TERMINALS: dict[str, AppTerminal] = {}
# ``open_terminal`` runs in the threadpool while the agent routes run on the event loop: without
# the lock, two callers can each start a shell and the second hides the first, which then runs on.
_LOCK = threading.Lock()


def get(chat_id: str) -> AppTerminal | None:
    """Return the chat's shell, running or ended.

    Args:
        chat_id: The chat.

    Returns:
        The shell, or ``None`` when the chat never opened one.
    """
    return _TERMINALS.get(chat_id)


def ensure(chat_id: str, opened_by: Literal["agent", "user"] = "user") -> AppTerminal:
    """Return the chat's running shell, and start one when there is none.

    Args:
        chat_id: The chat.
        opened_by: Who starts the shell, when a new one starts.

    Returns:
        The running shell.

    Raises:
        OSError: When the shell cannot start.
    """
    with _LOCK:
        found = _TERMINALS.get(chat_id)
        if found is not None and found.status == "running":
            return found
        terminal = AppTerminal(opened_by)
        argv, env, nonce = launch(default_shell(), shell_env())
        if nonce is not None:
            terminal.marks = MarkReader(nonce)
        terminal.start(env, argv=argv)
        _TERMINALS[chat_id] = terminal
        return terminal


def end(chat_id: str) -> None:
    """Stop the chat's shell and keep it, so an open tab sees it ended and offers Restart.

    Args:
        chat_id: The chat.
    """
    found = get(chat_id)
    if found is not None:
        found.kill()


def close(chat_id: str) -> None:
    """Stop the chat's shell and forget it.

    Args:
        chat_id: The chat.
    """
    with _LOCK:
        found = _TERMINALS.pop(chat_id, None)
    if found is not None:
        found.kill()


def state(terminal: AppTerminal) -> dict[str, object]:
    """Return what a view needs to know about the shell.

    Args:
        terminal: The shell.

    Returns:
        ``{id, status, exit_code}``.
    """
    return {"id": terminal.id, "status": terminal.status, "exit_code": terminal.exit_code}


def screen_text(terminal: AppTerminal, lines: int | None = None) -> str:
    """Return the end of the shell's output as plain text for the agent.

    Args:
        terminal: The shell.
        lines: How many lines to return; ``None`` returns the last 6000 characters.

    Returns:
        The last output without colors or cursor moves.
    """
    limit = _TAIL_CHARS if lines is None else _READ_CHARS
    text, _ = terminal.read(0)
    clean = _ANSI.sub("", text[-limit * 4 :]).replace("\r\n", "\n").replace("\r", "\n")
    if lines is not None:
        clean = "\n".join(clean.rstrip("\n").split("\n")[-lines:])
    return clean[-limit:]


async def settle(terminal: AppTerminal, wait: float) -> None:
    """Wait until the shell's output goes quiet, the shell ends, or the time runs out.

    Args:
        terminal: The shell.
        wait: The longest wait, in seconds.
    """
    deadline = time.monotonic() + wait
    start = time.monotonic()
    while time.monotonic() < deadline and terminal.status == "running":
        last = max(terminal.last_output, start)
        if time.monotonic() - last >= _QUIET_SECONDS:
            return
        await asyncio.sleep(_TICK_SECONDS)


async def wait_for_output(terminal: AppTerminal, wait: float) -> None:
    """Wait until the shell writes something new, then until it goes quiet.

    Args:
        terminal: The shell.
        wait: The longest wait, in seconds.
    """
    deadline = time.monotonic() + wait
    _, offset = terminal.read(0)
    data, _ = await terminal.wait_output(offset, wait)
    if data:
        await settle(terminal, max(deadline - time.monotonic(), 0.0))


def check_line(command: str) -> str | None:
    """Check that a command is one printable line before it is typed.

    Args:
        command: The command.

    Returns:
        ``None`` when the line is fine, else the reason it is refused.
    """
    if not command.strip():
        return "The command is empty."
    if len(command) > _MAX_LINE:
        return f"The command is longer than {_MAX_LINE} characters."
    if any(not " " <= ch <= "~" for ch in command):
        return "Use one line of printable ASCII: no newlines, tabs, control or non-ASCII characters."
    if _BACKGROUND.search(command):
        return "Do not end the command with &: run it in the foreground, so the tab shows it."
    return None


async def parse_error(command: str) -> str | None:
    """Ask the user's shell to parse the line without running it.

    Args:
        command: The command line.

    Returns:
        ``None`` when it parses or the shell has no safe parse-only flag, else the
        shell's error.
    """
    shell = default_shell()
    if shell.rsplit("/", 1)[-1] not in _PARSE_SHELLS:
        return None
    # -f: zsh reads no startup file. The small PATH and the root folder keep the check
    # away from the user's files; -n runs nothing.
    argv = [shell, *(["-f"] if shell.endswith("zsh") else []), "-n", "-c", command]
    try:
        done = await asyncio.to_thread(
            subprocess.run,
            argv,
            capture_output=True,
            text=True,
            timeout=_PARSE_SECONDS,
            env={"PATH": "/usr/bin:/bin"},
            cwd="/",
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode == 0:
        return None
    return (str(done.stderr).strip() or "The shell could not parse the command.")[-500:]


async def _until(check: Callable[[], bool], wait: float) -> bool:
    """Wait until a check passes or the time runs out.

    Args:
        check: The check.
        wait: The longest wait, in seconds.

    Returns:
        Whether the check passed.
    """
    deadline = time.monotonic() + wait
    while True:
        if check():
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_TICK_SECONDS)


async def run_line(terminal: AppTerminal, command: str) -> RunOutcome:
    """Type a checked command line into the shell and press Enter, when the shell waits for one.

    Args:
        terminal: The shell.
        command: A line that passed :func:`check_line` and :func:`parse_error`.

    Returns:
        ``typed`` when the command started; ``unfinished`` when the shell did not start it (the
        line was taken back with Ctrl+C); ``busy`` when a command runs; ``in_use`` when the user
        has a half-typed line; ``not_ready`` when no prompt showed; ``shell_gone`` when it ended.
    """
    if terminal.marks is not None:
        if not await _until(lambda: terminal.prompts > 0 or terminal.status != "running", _READY_SECONDS):
            return "not_ready"
    else:
        await settle(terminal, _READY_SECONDS)
    for attempt in range(_BUSY_RETRIES + 1):
        phase = terminal.phase()
        if phase == "exited":
            return "shell_gone"
        if phase == "idle":
            break
        if attempt == _BUSY_RETRIES:
            return "busy"
        await asyncio.sleep(_BUSY_RETRY_SECONDS)
    if terminal.typed_since_prompt:
        return "in_use"
    started = terminal.commands
    terminal.write(command + "\r")
    if terminal.marks is None:
        return "typed"
    if await _until(lambda: terminal.commands > started or terminal.status != "running", _START_SECONDS):
        return "typed" if terminal.commands > started else "shell_gone"
    terminal.write("\x03")
    return "unfinished"


async def wait_for_end(terminal: AppTerminal, wait: float) -> None:
    """Wait until the running command ends, or the time runs out.

    Args:
        terminal: The shell.
        wait: The longest wait, in seconds.
    """
    if terminal.marks is None:
        await settle(terminal, wait)
        return
    await _until(lambda: terminal.phase() != "running", wait)


async def stop(terminal: AppTerminal) -> Phase:
    """Press Ctrl+C in the shell and wait a short time for the prompt.

    Args:
        terminal: The shell.

    Returns:
        The shell's phase after the wait.
    """
    if terminal.phase() == "running":
        terminal.write("\x03")
        await _until(lambda: terminal.phase() != "running", _STOP_SECONDS)
    return terminal.phase()
