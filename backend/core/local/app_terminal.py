"""The Mac app's Terminal tab: one real login shell for each chat, and more for extra tabs.

The user and the chat's agent share the same shell. The user types in the tab; the agent
types with the ``terminal_write`` tool, and the tab shows each key as the shell echoes it.
A shell that ended starts again on the next open or write.

The agent hands work to the user with ``terminal_run``: it types one checked command line
and presses Enter, and the user finishes a sign-in, a password or a long-running process in
the tab. Prompt marks (:mod:`core.local.shell_integration`) tell when the shell waits and
when a command runs. A shell with no marks falls back to asking ``ps``.

A chat of the local engine has the engine's own shell in place of a shell of Skynet
(:mod:`core.local.t3.terminal`). Both kinds are in the same table, so the tab and the tools see the same one.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from core.local.cli_accounts import chat_env
from core.local.cli_login_folders import _ANSI
from core.local.shell_integration import MarkReader, launch, remove_folder
from core.local.terminal import TerminalSession, default_shell, shell_env
from core.platform_compat import IS_WINDOWS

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
# A draft whose chat is never saved ends after this long with no call from its tabs. A hidden tab
# stops its calls, so the time is long enough for a build that runs behind another tab.
_DRAFT_IDLE_SECONDS = 3600.0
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


def _ps(column: str, pid: int) -> str:
    """Read one column of ``ps`` for a process.

    Args:
        column: The ``ps`` keyword.
        pid: The process.

    Returns:
        The value; empty when the process is gone or ``ps`` fails.
    """
    try:
        return subprocess.run(
            ["ps", "-o", f"{column}=", "-p", str(pid)], capture_output=True, text=True, timeout=2, check=False
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


class AppTerminal(TerminalSession):
    """A chat's shell; ``id`` changes when the shell starts again, so a view resets its offset."""

    # Whether the local engine runs the shell.
    engine = False
    # Whether only the connection to the shell ended, and the shell can still run.
    lost = False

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

    def clear(self) -> None:
        """Drop the kept output. The offsets of the open views stay correct."""
        with self.lock:
            self.dropped += len(self.output)
            self.output = ""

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

    def leave(self) -> None:
        """Let the shell go when the backend stops. A shell of this process ends with it."""
        self.kill()

    def foreground_busy(self) -> bool:
        """Ask ``ps`` whether a command, not the shell, holds the terminal.

        ``tcgetpgrp`` on the pty master returns the shell on macOS even while a command runs,
        so the terminal's foreground group comes from ``ps``. Windows has no foreground group: only
        the prompt marks tell there, so a shell without marks counts as busy.

        Returns:
            ``True`` when another process group is in the foreground.
        """
        proc = self.proc
        if proc is None or self.status != "running":
            return False
        if IS_WINDOWS:
            return self.marks is None
        out = _ps("tpgid", proc.pid)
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

    def running_program(self) -> tuple[bool, str | None]:
        """Tell whether a program runs in the shell, for the question before the user closes it.

        Returns:
            Whether one runs, and its name; the name is ``None`` when the system does not tell it.
        """
        if self.phase() != "running":
            return False, None
        if self.proc is None or IS_WINDOWS:
            return True, None
        group = _ps("tpgid", self.proc.pid)
        # A shell builtin runs in the shell itself, whose own name would tell nothing.
        name = _ps("comm", int(group)) if group.isdigit() and int(group) not in (self.proc.pid, 0) else ""
        return True, Path(name).name or None


@dataclass
class _Draft:
    """The owner of a new chat's shells, and the timer that ends them when no tab uses them."""

    owner: str
    used: float
    timer: threading.Timer | None = None


_TERMINALS: dict[str, AppTerminal] = {}
# The drafts that have a shell. A draft has no saved chat to name its owner, so the user who
# started its first shell owns it.
_DRAFTS: dict[str, _Draft] = {}
# The drafts that a chat took, with the tab numbers that changed. A request that arrives late with
# the draft key must not start a shell that no tab shows.
_ADOPTED: dict[str, dict[int, int]] = {}
# The deleted chats. A request that checked the chat before its delete must not start a shell after it.
_DELETED: set[str] = set()
# ``open_terminal`` runs in the threadpool while the agent routes run on the event loop: without
# the lock, two callers can each start a shell and the second hides the first, which then runs on.
_LOCK = threading.Lock()
# The stop signal and the end of the lifespan both close every shell. The second waits here for
# the first, so the backend does not exit while a job still has its grace time.
_CLOSE_LOCK = threading.Lock()
_closed = False


def key(chat_id: str, tab: int = 0) -> str:
    """Return the shell key for one of a chat's Terminal tabs.

    Tab 0 is the chat's first shell, the one the agent types into; more tabs are the user's.

    Args:
        chat_id: The chat.
        tab: The tab number.

    Returns:
        The key in the shell table.
    """
    return chat_id if tab == 0 else f"{chat_id}#{tab}"


def get(chat_id: str) -> AppTerminal | None:
    """Return the chat's shell, running or ended.

    Args:
        chat_id: The chat.

    Returns:
        The shell, or ``None`` when the chat never opened one.
    """
    return _TERMINALS.get(chat_id)


def ensure(
    chat_id: str,
    opened_by: Literal["agent", "user"] = "user",
    draft_owner: str | None = None,
    chat_folder: Path | None = None,
    accounts: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    engine: Callable[[Literal["agent", "user"]], AppTerminal] | None = None,
    argv: list[str] | None = None,
) -> AppTerminal:
    """Return the chat's running shell, and start one when there is none.

    Args:
        chat_id: The chat.
        opened_by: Who starts the shell, when a new one starts. The replacement of an
            agent's shell that the user never typed in stays the agent's.
        draft_owner: The caller, when the chat is a draft; it owns the draft from its first shell on.
        chat_folder: The folder that keeps the chat's CLI accounts, or ``None`` for a draft. A shell
            that already runs keeps the accounts it started with.
        accounts: The CLI accounts that the user picked and did not send yet, by provider id.
        cwd: The folder that a new shell starts in; ``None`` is the home folder.
        engine: Opens the engine's shell, for a chat of the engine; it takes who starts the shell. The accounts
            and the folder then come from the engine.
        argv: Starts the shell of another system, which has its own accounts and its own home folder.

    Returns:
        The running shell.

    Raises:
        OSError: When the shell cannot start, the backend stops, the chat is deleted, a chat took
            the draft, or another user owns it.
        AccountError: When a CLI account of the chat cannot be used. The shell never starts on another one, but
            OpenCode always uses its first account here (see ``chat_env``).
    """
    with _LOCK:
        if _closed:
            raise OSError("The app stops.")
        draft = _draft_of(chat_id)
        if draft in _ADOPTED:
            raise OSError("A chat took the draft.")
        if draft in _DELETED:
            raise OSError("The chat is deleted.")
        if draft_owner is not None and draft in _DRAFTS and _DRAFTS[draft].owner != draft_owner:
            raise PermissionError("Another user owns the draft.")
        found = _TERMINALS.get(chat_id)
        # ``status`` changes a moment after the shell's end, so a new shell must not wait for it.
        if found is not None and found.status == "running" and (found.proc is None or found.proc.poll() is None):
            if engine is None or found.engine or _tab_of(chat_id) != 0 or not _unused(found):
                return found
            # The new chat's own shell, from before the engine knew the chat. ``kill`` can wait for some seconds.
            threading.Thread(target=found.kill, daemon=True).start()
        # The Terminal tab replaces an ended shell by itself, and the agent must still be able to stop it.
        if found is not None and found.opened_by == "agent" and not found.user_typed:
            opened_by = "agent"
        if engine is not None:
            terminal = engine(opened_by)
            if found is not None and found.lost:
                # The same shell goes on, so the user's work in it stays the user's.
                terminal.opened_by, terminal.user_typed = found.opened_by, found.user_typed
                terminal.typed_since_prompt = found.typed_since_prompt
        elif argv is not None:
            terminal = AppTerminal(opened_by)
            terminal.start(shell_env({}), argv=argv)
        else:
            terminal = AppTerminal(opened_by)
            argv, env, nonce = launch(default_shell(), shell_env(chat_env(chat_folder, accounts)))
            if nonce is not None:
                terminal.marks = MarkReader(nonce)
            terminal.start(env, cwd=cwd, argv=argv)
        _TERMINALS[chat_id] = terminal
        if draft_owner is not None and draft not in _DRAFTS:
            _DRAFTS[draft] = _Draft(draft_owner, time.monotonic())
            _watch_draft(draft, _DRAFT_IDLE_SECONDS)
        return terminal


def _unused(terminal: AppTerminal) -> bool:
    """Tell whether the engine's shell can take the place of a shell of Skynet.

    Args:
        terminal: The running shell.

    Returns:
        ``True`` at a prompt, when the user did nothing in the shell that a new one would lose.
    """
    return not terminal.user_typed and terminal.phase() == "idle"


def _draft_of(chat_id: str) -> str:
    """Return the draft key of a shell key.

    Args:
        chat_id: The shell's key (:func:`key`).

    Returns:
        The key without the tab number.
    """
    return chat_id.split("#", 1)[0]


def use_draft(draft: str, username: str) -> bool:
    """Note that a tab uses the draft, and tell whether the caller may.

    Args:
        draft: The draft key.
        username: The caller.

    Returns:
        ``False`` when another user owns the draft. A draft with no shell has no owner.
    """
    with _LOCK:
        found = _DRAFTS.get(_draft_of(draft))
        if found is None:
            return True
        if found.owner != username:
            return False
        found.used = time.monotonic()
        return True


def _watch_draft(draft: str, wait: float) -> None:
    """Look at the draft again after a time. Hold ``_LOCK`` while you call it.

    Args:
        draft: The draft key.
        wait: The time, in seconds.
    """
    entry = _DRAFTS[draft]
    entry.timer = threading.Timer(wait, _end_idle_draft, (draft, entry))
    # A waiting timer must not hold the backend open.
    entry.timer.daemon = True
    entry.timer.start()


def _end_idle_draft(draft: str, entry: _Draft) -> None:
    """End a draft that no tab used for the idle time, else wait for the rest of it.

    Args:
        draft: The draft key.
        entry: The draft the timer watches; a newer one under the same key has its own timer.
    """
    with _LOCK:
        if _DRAFTS.get(draft) is not entry:
            return
        left = entry.used + _DRAFT_IDLE_SECONDS - time.monotonic()
        if left > 0:
            _watch_draft(draft, left)
            return
        found = _take(draft)
    for shell in found:
        shell.kill()


def _forget_draft(draft: str) -> None:
    """Drop a draft's owner and its timer. Hold ``_LOCK`` while you call it.

    Args:
        draft: The draft key; a saved chat has no entry.
    """
    entry = _DRAFTS.pop(draft, None)
    if entry is not None and entry.timer is not None:
        entry.timer.cancel()


def _take(chat_id: str) -> list[AppTerminal]:
    """Take every shell of a chat out of the table. Hold ``_LOCK`` while you call it.

    Args:
        chat_id: The chat, or a draft key.

    Returns:
        The shells, for the caller to stop after it lets the lock go.
    """
    _forget_draft(chat_id)
    return [_TERMINALS.pop(k) for k in _keys(chat_id)]


def end(chat_id: str) -> None:
    """Stop the chat's shell and keep it, so an open tab sees it ended and offers Restart.

    Args:
        chat_id: The chat.
    """
    found = get(chat_id)
    if found is not None:
        found.kill()


def adopt(draft: str, chat_id: str) -> dict[int, int]:
    """Give a new chat's draft shells to the chat that its first message saved.

    The agent can start the chat's shell before this call. Then both shells run on, and the
    draft's shell, which can hold the user's job, gets a free tab number.

    Args:
        draft: The draft key the Terminal tab used before the chat had an id.
        chat_id: The saved chat.

    Returns:
        The new tab number of each draft tab whose number was taken. A repeated call returns
        the same numbers, so a client that lost the first reply can ask again.
    """
    with _LOCK:
        if draft in _ADOPTED:
            return _ADOPTED[draft]
        shells = {_tab_of(k): _TERMINALS.pop(k) for k in _keys(draft)}
        taken = {_tab_of(k) for k in _keys(chat_id)}
        moved: dict[int, int] = {}
        for tab, shell in shells.items():
            to = tab
            if tab in taken:
                to = moved[tab] = next(n for n in itertools.count(1) if n not in taken and n not in shells)
            taken.add(to)
            _TERMINALS[key(chat_id, to)] = shell
        _forget_draft(draft)
        _ADOPTED[draft] = moved
        deleted = chat_id in _DELETED
    if deleted:
        close(chat_id)
    return moved


def _tab_of(shell_key: str) -> int:
    """Return the tab number of a shell key.

    Args:
        shell_key: The shell's key (:func:`key`).

    Returns:
        The tab number.
    """
    return int(shell_key.partition("#")[2] or 0)


def _keys(chat_id: str) -> list[str]:
    """Return the keys of every shell a chat has. Hold ``_LOCK`` while you call it.

    Args:
        chat_id: The chat, or a draft key.

    Returns:
        The keys in the shell table.
    """
    return [k for k in _TERMINALS if k == chat_id or k.startswith(f"{chat_id}#")]


def close(chat_id: str) -> None:
    """Stop every shell of a deleted chat, forget them, and refuse new ones.

    A deleted chat or account calls this, so no extra tab's shell outlives its chat.

    Args:
        chat_id: The chat.
    """
    with _LOCK:
        _DELETED.add(chat_id)
        found = _take(chat_id)
    for shell in found:
        shell.kill()


def close_drafts(owner: str) -> None:
    """Stop the shells of every draft that a user owns, for a deleted account.

    Args:
        owner: The user.
    """
    with _LOCK:
        found = [shell for draft in [d for d, e in _DRAFTS.items() if e.owner == owner] for shell in _take(draft)]
    for shell in found:
        shell.kill()


def close_all() -> None:
    """Stop every shell and refuse new ones, for the backend's exit.

    The exit closes each pty, but that hangup does not end a job that ignores SIGHUP. The shells
    stop at the same time: each may need the whole grace time, and the Mac app waits only 15 s.
    """
    global _closed
    with _CLOSE_LOCK:
        with _LOCK:
            _closed = True
            found = list(_TERMINALS.values())
            _TERMINALS.clear()
            for draft in list(_DRAFTS):
                _forget_draft(draft)
        if found:
            with ThreadPoolExecutor(max_workers=len(found)) as pool:
                list(pool.map(lambda shell: shell.leave(), found))
        remove_folder()


def reopen() -> None:
    """Allow new shells again, for an app that starts in a process where another one stopped."""
    global _closed
    with _LOCK:
        _closed = False


def close_tab(chat_id: str, tab: int) -> None:
    """Stop the shell of one Terminal tab and forget it; the chat's other shells run on.

    Args:
        chat_id: The chat.
        tab: The tab number.
    """
    with _LOCK:
        found = _TERMINALS.pop(key(chat_id, tab), None)
        if not _keys(chat_id):
            _forget_draft(chat_id)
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
    if terminal.marks is None and not terminal.engine:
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
