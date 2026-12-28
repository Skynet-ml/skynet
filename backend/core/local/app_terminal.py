"""The Mac app's Terminal tab: one real login shell for each chat, and more for extra tabs.

The user and the chat's agent share the same shell. The user types in the tab; the agent
types with the ``terminal_write`` tool, and the tab shows each key as the shell echoes it.
A shell that ended starts again on the next open or write.

The agent hands work to the user with ``terminal_run``: it types one checked command line
and presses Enter, and the user finishes a sign-in, a password or a long-running process in
the tab. Prompt marks (:mod:`core.local.shell_integration`) tell when the shell waits and
when a command runs. A shell with no marks falls back to asking ``ps``.

A paired phone gets shells of its own (:class:`PhoneTerminals`, SKY-1705). They are in another
table with another key, so nothing that takes a chat id, such as the agent's tools and the
routes of the tab, can find one. Each phone sees only the shells that it opened.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import logging
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from core.local.cli_accounts import AccountError, chat_env
from core.local.cli_login_folders import _ANSI
from core.local.shell_integration import MarkReader, launch, remove_folder
from core.local.terminal import TerminalSession, default_shell, shell_env
from core.platform_compat import IS_WINDOWS

logger = logging.getLogger(__name__)

PhoneEnd = Literal[
    "shell_ended", "ended_by_phone", "ended_by_desk", "idle", "phone_removed", "switched_off", "app_quit"
]
Phase = Literal["starting", "idle", "running", "exited"]
# What an escape sequence is, for the reader of the modes; empty is normal output.
Inside = Literal["", "escape", "control", "title", "device", "string", "note"]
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
# The limits of the shells that phones open.
PHONE_TERMINALS_MAX = 2
PHONE_INPUT_BYTES = 16 * 1024
# Input that the program did not read yet. It is in the memory of the backend.
PHONE_WAITING_BYTES = 256 * 1024
PHONE_OUTPUT_BYTES_PER_SECOND = 256 * 1024
PHONE_LOCK_SECONDS = 300.0
PHONE_END_SECONDS = 1800.0
# A phone that lost its connection can still read the last output and the reason for this long.
_PHONE_ENDED_SECONDS = 300.0
_PHONE_SWEEP_SECONDS = 15.0
_PHONE_COLUMNS = range(2, 501)
_PHONE_ROWS = range(2, 301)
# ``TerminalSession`` cuts its own output at a larger size. A smaller part never reaches that size.
_PHONE_FEED_BYTES = 64 * 1024
# Text, and the sequences without ``?`` or ``!``, such as colors. They set no mode, so a flood of them must cost little.
_NO_MODE = re.compile("(?:[^\\x1b\\x90\\x98\\x9b\\x9d-\\x9f]|\\x1b\\[[0-9;:]*[@-~])*+")
# The first input of a new shell waits until the shell reads single keys, but not longer than this.
_HOLD_SECONDS = 3.0
_HOLD_POLL_SECONDS = 0.05
# How an escape sequence ends, also with the one-character forms of the C1 controls.
_CONTROL_END = re.compile("[^\x00-\x3f\x7f]|[\x18\x1a\x1b]")
_STRING_END = re.compile("[\x07\x18\x1a\x1b\x80-\x9f]")
# A note is a string that a view mostly ignores (SOS, PM and APC). It has only ASCII, so any other letter ends it.
_NOTE_END = re.compile("[^\x00-\x06\x08-\x17\x19\x1c-\x7f]")
# A view starts these from each place, also in the middle of another sequence.
_C1_STARTS: dict[str, Inside] = {
    "\x9b": "control",
    "\x9d": "title",
    "\x90": "device",
    **dict.fromkeys("\x98\x9e\x9f", "note"),
}
# A device control has numbers and then one ASCII letter, and its string comes after that letter.
_DEVICE_END = re.compile("[^\x00-\x17\x19\x1c-\x3f\x7f]")
# What can come before that letter, after :func:`_short_device`. After another start, a view ignores all letters until
# the end of the string.
_DEVICE_START = re.compile("[<=>?]?0?[ ]?")
_ENDS = {
    "control": _CONTROL_END,
    "title": _STRING_END,
    "device": _DEVICE_END,
    "string": _STRING_END,
    "note": _NOTE_END,
}
# Longer parameters set no mode.
_PARAMETERS_MAX = 256
# Control characters that a terminal obeys also in a sequence, and what the text of a string can have. No part tries a
# match again from another place, so a hostile output costs no more time than another one.
_CONTROLS = r"[\x00-\x17\x19\x1c-\x1f\x7f]*+"
_NUMBERS = r"[\x00-\x17\x19\x1c-\x1f\x7f0-9;:]*+"
_STRING = r"[^\x18\x1a\x1b\x90\x98\x9b-\x9f]*"
_TITLE = r"[^\x07\x18\x1a\x1b\x90\x98\x9b-\x9f]*"
_PICTURE = r"(?:[^;\x18\x1a\x1b\x90\x98\x9b-\x9f]*,)?"
_STRING_STOP = r"(?:\x1b\\|[\x18\x1a\x9c]|(?=\x1b))"
# The sequences that a terminal answers as if the person typed: its state, size, colors, name and clipboard.
_QUERY = re.compile(
    r"\x05"
    rf"|(?:\x1b{_CONTROLS}Z|\x9a)"
    rf"|(?:\x1b{_CONTROLS}\[|\x9b){_CONTROLS}(?:"
    rf"\??{_NUMBERS}(?:n|\$p)"
    rf"|[>=?]?{_NUMBERS}c"
    rf"|>{_NUMBERS}q"
    rf"|\?{_NUMBERS}[uSg]"
    rf"|(?:1[1345689]|2[01])(?:;{_NUMBERS})?t"
    rf"|{_NUMBERS}(?:x|\*y|\$[uw]|&u|#\||'\||\"v)"
    r")"
    rf"|(?:\x1b{_CONTROLS}P|\x90){_NUMBERS}[$+]q{_STRING}+{_STRING_STOP}"
    # A picture command with a number gets an answer, but not with q=2.
    rf"|(?:\x1b{_CONTROLS}_|\x9f)G(?!{_PICTURE}q=2)(?={_PICTURE}(?:a=q|[iI]=)){_STRING}+{_STRING_STOP}"
    rf"|(?:\x1b{_CONTROLS}\]|\x9d)(?=1337;Re(?:port|quest)|{_TITLE}[;:=]\?(?:[;:\x07\x18\x1a\x1b\x9c]))"
    rf"{_TITLE}+(?:\x07|{_STRING_STOP})"
)
_ALTERNATE_SCREEN = ("47", "1047", "1049")
_MOUSE = ("1000", "1002", "1003")
# The order in which a view gets the modes. The screen comes first, because a view can keep modes for each screen.
_MODE_ORDER = ("screen", "1", "6", "7", "25", "mouse", "1004", "1006", "2004", "keypad")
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
            return found
        # The Terminal tab replaces an ended shell by itself, and the agent must still be able to stop it.
        if found is not None and found.opened_by == "agent" and not found.user_typed:
            opened_by = "agent"
        terminal = AppTerminal(opened_by)
        argv, env, nonce = launch(default_shell(), shell_env(chat_env(chat_folder, accounts)))
        if nonce is not None:
            terminal.marks = MarkReader(nonce)
        terminal.start(env, argv=argv)
        _TERMINALS[chat_id] = terminal
        if draft_owner is not None and draft not in _DRAFTS:
            _DRAFTS[draft] = _Draft(draft_owner, time.monotonic())
            _watch_draft(draft, _DRAFT_IDLE_SECONDS)
        return terminal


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


def _kill_all(shells: Iterable[TerminalSession]) -> None:
    """Stop shells at the same time, because each may need the whole grace time.

    Args:
        shells: The shells.
    """
    found = list(shells)
    if found:
        with ThreadPoolExecutor(max_workers=len(found)) as pool:
            list(pool.map(lambda shell: shell.kill(), found))


def _kill_soon(shells: list[PhoneTerminal]) -> None:
    """Stop shells in a thread, because the person who changed a limit waits for the answer.

    Args:
        shells: The shells. They take no input already.
    """
    if shells:
        threading.Thread(target=_kill_all, args=(shells,), daemon=True).start()


def close_all() -> None:
    """Stop every shell and refuse new ones, for the backend's exit. The shells of phones end too.

    The exit closes each pty, but that hangup does not end a job that ignores SIGHUP. The shells
    stop at the same time: each may need the whole grace time, and the Mac app waits only 15 s.
    """
    global _closed
    with _CLOSE_LOCK:
        with _LOCK:
            _closed = True
            found: list[TerminalSession] = list(_TERMINALS.values())
            _TERMINALS.clear()
            for draft in list(_DRAFTS):
                _forget_draft(draft)
        _kill_all([*found, *phone_terminals.quit()])
        remove_folder()


def reopen() -> None:
    """Allow new shells again, for an app that starts in a process where another one stopped."""
    global _closed
    with _LOCK:
        _closed = False
    phone_terminals.reopen()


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


PHONE_MESSAGES = {
    "app_quits": "The app stops.",
    "bad_input": "This text cannot be typed.",
    "bad_size": "This terminal size is not allowed.",
    "busy": "The program does not read its input. Try again later.",
    "ended": "This terminal ended.",
    "input_too_large": "This text is too long for one message.",
    "locked": "No input for 5 minutes. Open the terminal again.",
    "not_found": "This terminal is not there.",
    "not_allowed": "Terminals are off for this phone.",
    "not_started": "The shell did not start.",
    "other_shell": "This text is for a shell that ended. Look at the terminal again.",
    "too_many": "Two phone terminals are open. End one first.",
}


class PhoneTerminalError(RuntimeError):
    """A refused request of a phone, with a stable code."""

    def __init__(self, code: str) -> None:
        """Hold the code and its message.

        Args:
            code: A key of :data:`PHONE_MESSAGES`.
        """
        super().__init__(PHONE_MESSAGES[code])
        self.code = code


@dataclass(frozen=True)
class PhoneTerminalInfo:
    """What the phone, the desk and the log may know of a phone's shell. It has no input and no output.

    ``shell_id`` names the shell process. The input must name the same one.
    """

    id: str
    shell_id: str
    phone_id: str
    folder: Path
    columns: int
    rows: int
    locked: bool
    ended: PhoneEnd | None
    exit_code: int | None


@dataclass(frozen=True)
class PhoneOutput:
    """The output after a position.

    ``skipped`` counts the characters between the asked position and ``data`` that are gone. ``modes`` is
    then a control string for the view, to write before ``data``: it sets the modes that programs changed
    in the part that is gone.

    When ``retry_after`` is not 0, more output waits for the rate limit, and no new signal comes for it.
    """

    terminal: PhoneTerminalInfo
    data: str = field(repr=False)
    position: int
    skipped: int
    modes: str
    retry_after: float


def _awake_or_asleep() -> float:
    """Return a clock that also counts the time that the computer sleeps.

    ``time.monotonic`` stops during sleep on a Mac and on Linux. A terminal would then
    stay open for input after a night with a closed lid.

    Returns:
        The time in seconds.
    """
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    if sys.platform == "linux":
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def _short_device(start: str) -> str:
    """Shorten the start of a device control, so that a long one costs no time and no memory.

    Args:
        start: The characters before its letter.

    Returns:
        One ``0`` for a row of numbers and one space for a row of other signs. A wrong start is ``x``, also with
        more characters after it.
    """
    short = re.sub("[\x00-\x1f\x7f]+", "", start)
    short = re.sub("[ -/]+", " ", re.sub("[0-9:;]+", "0", short))
    return short if _DEVICE_START.fullmatch(short) else "x"


class _Modes:
    """Follow the terminal modes in an output, so that a view that missed a part can get them.

    It knows only the modes that the output changed. All others are as in a new view.
    """

    def __init__(self) -> None:
        """Start as a new view does."""
        self.found: dict[str, str] = {}
        # Where the last sequence starts in the text of the last :meth:`advance`; -1 when none starts there.
        self.begun = -1
        self._inside: Inside = ""
        self._text = ""

    @property
    def is_open(self) -> bool:
        """Tell whether the output ends in an escape sequence."""
        return bool(self._inside)

    def text(self) -> str:
        """Return the control string that gives a view these modes.

        Returns:
            At most some hundred characters. CAN comes first and ends a sequence that the view has only in part.
        """
        return "\x18" + "".join(self.found[name] for name in _MODE_ORDER if name in self.found)

    def advance(self, text: str, *, to_end: bool) -> int:
        """Read output.

        Args:
            text: The next output.
            to_end: Read all of it; else only the rest of an escape sequence that started before.

        Returns:
            How many characters were read.
        """
        at, self.begun = 0, -1
        while at < len(text) and (to_end or self._inside):
            if not self._inside:
                match = _NO_MODE.match(text, at)
                at = match.end() if match else at
                if at == len(text):
                    return at
                self._start("escape" if text[at] == "\x1b" else _C1_STARTS[text[at]])
                self.begun = at
                at += 1
            elif self._inside == "escape":
                self._mark(text[at], at)
                self._escape(text[at])
                at += 1
            else:
                match = _ENDS[self._inside].search(text, at)
                if self._inside == "device":
                    self._text = _short_device(self._text + text[at : match.start() if match else len(text)])
                if self._inside == "control" and len(self._text) < _PARAMETERS_MAX:
                    self._text += text[at : match.start() if match else len(text)]
                if match is None:
                    return len(text)
                self._mark(match[0], match.start())
                at = match.end()
                self._end(match[0])
        return at

    def _mark(self, char: str, at: int) -> None:
        """Keep the place where a sequence that started before this text ends, and the next one starts.

        Args:
            char: The character.
            at: Its place in the text.
        """
        if self.begun < 0 and (char == "\x1b" or char in _C1_STARTS):
            self.begun = at

    def _start(self, inside: Inside) -> None:
        """Go into a sequence, or out of one.

        Args:
            inside: The kind of the sequence; empty for normal output.
        """
        self._inside, self._text = inside, ""

    def _escape(self, char: str) -> None:
        """Read one character after ESC.

        Args:
            char: The character.
        """
        kinds: dict[str, Inside] = {"[": "control", "]": "title", "P": "device", **dict.fromkeys("X^_", "note")}
        if char == "\x1b":
            self._start("escape")
        elif char in _C1_STARTS:
            self._start(_C1_STARTS[char])
        elif char in "\x18\x1a":
            self._start("")
        elif char in kinds and not self._text:
            self._start(kinds[char])
        elif char < "0":
            # A control character acts at once; the others belong to the sequence, as in ``ESC ( B``.
            self._text += char if char >= " " and len(self._text) < _PARAMETERS_MAX else ""
        else:
            if not self._text and char in "=>":
                self.found["keypad"] = f"\x1b{char}"
            elif not self._text and char == "c":
                self._reset(_MODE_ORDER)
            self._start("")

    def _end(self, char: str) -> None:
        """Read the character that can end a control sequence or a string.

        Args:
            char: The character.
        """
        if char == "\x07" and self._inside in ("string", "note"):
            return
        if self._inside == "device" and (
            "@" <= char <= "~" or (char > "\x9f" and not _DEVICE_START.fullmatch(self._text))
        ):
            self._start("string")
            return
        if self._inside == "control":
            parameters = re.sub(r"[\x00-\x1f\x7f]", "", self._text)
            if char in "hl" and parameters.startswith("?"):
                for mode in parameters[1:].split(";"):
                    self._set(mode, char)
            elif (parameters, char) == ("!", "p"):
                self._reset(("1", "6", "7", "25", "keypad"))
        self._start("escape" if char == "\x1b" else _C1_STARTS.get(char, ""))

    def _set(self, mode: str, end: str) -> None:
        """Keep one mode.

        Args:
            mode: The number of the mode.
            end: ``h`` sets it and ``l`` resets it.
        """
        if mode in _ALTERNATE_SCREEN:
            # 1049 l also moves the cursor, which is wrong for a view that is on the normal screen.
            self.found["screen"] = f"\x1b[?{mode}h" if end == "h" else "\x1b[?1047l"
        elif mode in _MOUSE:
            # A view has only one of them at a time, and a reset of any one turns the mouse off.
            off = "".join(f"\x1b[?{one}l" for one in _MOUSE)
            self.found["mouse"] = f"\x1b[?{mode}h" if end == "h" else off
        elif mode in _MODE_ORDER:
            self.found[mode] = f"\x1b[?{mode}{end}"

    def _reset(self, names: Iterable[str]) -> None:
        """Give modes that the output changed the value of a new view.

        Args:
            names: The modes.
        """
        for name in self.found.keys() & set(names):
            if name == "keypad":
                self.found[name] = "\x1b>"
            else:
                number = {"screen": _ALTERNATE_SCREEN[0], "mouse": _MOUSE[0]}.get(name, name)
                self._set(number, "h" if name in ("7", "25") else "l")


class PhoneTerminal(TerminalSession):
    """A shell that one phone opened. It is not an :class:`AppTerminal`, so no code for chats takes it."""

    def __init__(
        self, phone_id: str, folder: Path, columns: int, rows: int, now: float, signal: Callable[[PhoneTerminal], None]
    ) -> None:
        """Set up the shell with a new id.

        Args:
            phone_id: The phone.
            folder: The start folder.
            columns: The width in cells.
            rows: The height in cells.
            now: The time of the opening.
            signal: Called from the read thread when there is new output to read.
        """
        super().__init__(columns, rows)
        self.id = uuid.uuid4().hex
        self.shell_id = uuid.uuid4().hex
        self.phone_id = phone_id
        self.folder = folder
        self.last_input = now
        self.unlocked_at = now
        self.ended: PhoneEnd | None = None
        self.ended_at = 0.0
        self.signal = signal
        self.signalled = False
        self.window = now
        self.sent = 0
        # The modes at the start of ``output``.
        self.modes = _Modes()
        # Output before this position is old for a view, so it must not ask the view anything.
        self.live_from = 0
        # The first input, which waits for the shell. ``None`` when nothing waits any more.
        self.held: bytearray | None = None

    def start(self, env: dict[str, str], cwd: Path | None = None, argv: list[str] | None = None) -> None:
        """Start the shell, and hold its first input for a short time.

        A new shell reads its first keys only after its setup. Until then the kernel collects lines, and on a Mac it
        drops the end of a line with more than 1,023 bytes, so another command would run.

        Args:
            env: The environment.
            cwd: The start folder.
            argv: The command line of the shell.
        """
        if not IS_WINDOWS:
            self.held = bytearray()
        super().start(env, cwd, argv)
        if not IS_WINDOWS:
            threading.Thread(target=self._wait_for_shell, daemon=True).start()

    def _wait_for_shell(self) -> None:
        """Send the held input when the shell reads single keys, or when the time is over."""
        end = time.monotonic() + _HOLD_SECONDS
        while self.held is not None and time.monotonic() < end and self.reads_lines():
            time.sleep(_HOLD_POLL_SECONDS)
        with self.write_lock:
            self._release()

    def _release(self) -> None:
        """Send the held input, and hold nothing any more. The caller holds ``write_lock``."""
        if self.held is not None:
            # A shell that ended keeps no input: it can be a password.
            if self.master is not None:
                self.pending += self.held
            self.held = None
            self._flush()

    def write(self, data: str) -> None:
        """Send keys to the shell, or keep them until it is ready. An interrupt drops what waits and goes first.

        A program such as an editor can turn the interrupts off or choose other keys. Then Ctrl+C is a normal key.

        Args:
            data: The keys.
        """
        if IS_WINDOWS or self.status != "running":
            super().write(data)
            return
        text = data.encode()
        after = max((text.rfind(key) for key in self.interrupt_keys()), default=-1) + 1
        with self.write_lock:
            if after and (self.held is not None or self.pending):
                self.drop_input()
                if self.held is not None:
                    self.held.clear()
                self.pending += text[after - 1 : after]
                text = text[after:]
            if self.held is None:
                self.pending += text
            else:
                self.held += text
                # The end of the input must not go before the input.
                if b"\x04" in text:
                    self._release()
            self._flush()

    def waiting_input(self) -> int:
        """Return how many bytes of input the running program did not take yet, with the held input."""
        return super().waiting_input() + len(self.held or b"")

    def feed(self, data: bytes) -> str:
        """Keep the last output, and signal once until the next read.

        Args:
            data: Bytes the shell wrote.

        Returns:
            The decoded text.
        """
        text = ""
        for start in range(0, len(data), _PHONE_FEED_BYTES):
            text += super().feed(data[start : start + _PHONE_FEED_BYTES])
            with self.lock:
                cut = max(len(self.output) - _READ_CHARS, 0)
                self.modes.advance(self.output[:cut], to_end=True)
                self.output = self.output[cut:]
                self.dropped += cut
        with self.lock:
            silent, self.signalled = self.signalled, True
        if not silent:
            self.signal(self)
        return text

    def take(self, since: int, now: float, *, replay: bool = False) -> tuple[str, int, int, str, float]:
        """Return the output after a position, as much as the rate limit allows now.

        Only a read counts against the limit. So a flood is skipped in the
        middle, and the last output of a command always arrives.

        New output is one stream, so a part can end in an escape sequence and the next part goes on with it. Old
        output, which comes in a replay and after a gap, starts and ends outside of a sequence. It has NUL characters,
        which a view ignores, in the place of each question to the view. So the count of the characters stays right.

        A sequence can still be open at the end of the old output. A view that has its first part goes on with it. For
        a view that missed its start, nothing comes before its end, and the position stays, so the next read skips it.

        Args:
            since: The position that the phone has.
            now: The time.
            replay: Whether a view loads the output again, so that all output until now is old.

        Returns:
            The text, the position after it, the skipped characters, the modes at the start of the text when
            characters were skipped, and the seconds to wait for the rest.
        """
        with self.lock:
            self.signalled = False
            end = self.dropped + len(self.output)
            if not 0 <= since <= end:
                since = 0
            start = max(since, self.dropped)
            modes = copy.deepcopy(self.modes)
            # After a gap, nobody knows whether the program that asked still waits.
            if replay or start > since:
                self.live_from = end
            is_old = start < self.live_from
            if is_old:
                modes.advance(self.output[: start - self.dropped], to_end=True)
            if is_old and (replay or start > since):
                after = copy.deepcopy(modes)
                rest = after.advance(self.output[start - self.dropped :], to_end=False)
                if not after.is_open:
                    start, modes = start + rest, after
                elif start > since:
                    return "", since, 0, "", 0.0
            if now - self.window >= 1:
                self.window, self.sent = now, 0
            data = self.output[start - self.dropped :].encode()
            part = data[: PHONE_OUTPUT_BYTES_PER_SECOND - self.sent]
            # The limit can cut a character in two; the next read sends it whole.
            text = part.decode(errors="ignore")
            if is_old:
                old, ends = self.live_from - start, copy.deepcopy(modes)
                ends.advance(text, to_end=True)
                # A sequence that the view already has in part goes on.
                text = text[: ends.begun] if ends.is_open and ends.begun >= 0 else text
                text = _QUERY.sub(lambda query: _blank(query, old), text)
            self.sent += len(text.encode())
            wait = max(self.window + 1 - now, 0.01) if len(part) < len(data) else 0.0
            if not text and wait:
                return "", since, 0, "", wait
            return text, start + len(text), start - since, modes.text() if start > since else "", wait


def _blank(query: re.Match[str], old: int) -> str:
    """Take a question to the view out of old output.

    Args:
        query: The sequence.
        old: How many characters are old.

    Returns:
        As many NUL characters, or the sequence itself in new output.
    """
    return "\x00" * len(query[0]) if query.start() < old else query[0]


class PhoneTerminals:
    """The shells of all phones on this computer, and their limits.

    The caller proves who the phone is, that the person allows terminals, and that the
    folder is approved. All methods are safe to call from each thread. ``on_output`` and
    ``on_end`` run in other threads and must return soon. A method that ends a shell can take
    some seconds.
    """

    def __init__(self, clock: Callable[[], float] = _awake_or_asleep) -> None:
        """Start with no shell.

        Args:
            clock: The time in seconds; tests give their own.
        """
        self.clock = clock
        # New output or an end waits: the owner calls :meth:`read`. It gets the phone and the terminal id.
        self.on_output: Callable[[str, str], None] = lambda _phone, _terminal: None
        # A shell ended; it is called one time for each shell, for the log.
        self.on_end: Callable[[PhoneTerminalInfo], None] = lambda _terminal: None
        # Tells if a phone may open a terminal now. ``open`` asks it under the lock that ``switch_off`` and
        # ``remove_phone`` take, so save the change first and then call them: no shell starts after that.
        self.is_allowed: Callable[[str], bool] = lambda _phone: False
        self._table: dict[str, PhoneTerminal] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._sweeping = False

    def open(self, phone_id: str, folder: Path, columns: int, rows: int) -> PhoneTerminalInfo:
        """Start a shell for a phone.

        Args:
            phone_id: The phone.
            folder: The start folder, approved for phones. The shell can leave it.
            columns: The width in cells.
            rows: The height in cells.

        Returns:
            The new terminal.

        Raises:
            PhoneTerminalError: When the phone or the size is not allowed, two terminals run, or the shell does not
                start.
        """
        _check_size(columns, rows)
        self.sweep()
        with self._lock:
            if self._closed:
                raise PhoneTerminalError("app_quits")
            if not self.is_allowed(phone_id):
                raise PhoneTerminalError("not_allowed")
            if sum(found.ended is None for found in self._table.values()) >= PHONE_TERMINALS_MAX:
                raise PhoneTerminalError("too_many")
            terminal = PhoneTerminal(phone_id, folder, columns, rows, self.clock(), self._signal)
            terminal.on_exit = lambda: self._shell_ended(terminal)
            try:
                argv, env, _ = launch(default_shell(), shell_env(chat_env(None)))
                terminal.start(env, cwd=folder, argv=argv)
            except (OSError, AccountError) as error:
                raise PhoneTerminalError("not_started") from error
            # The phone starts again, so it does not need its ended shells.
            for old in [found for found in self._table.values() if found.phone_id == phone_id and found.ended]:
                del self._table[old.id]
            self._table[terminal.id] = terminal
            if not self._sweeping:
                self._sweeping = True
                threading.Thread(target=self._watch, daemon=True).start()
            return self._info(terminal)

    def unlock(self, phone_id: str, terminal_id: str) -> PhoneTerminalInfo:
        """Allow input again after the quiet time.

        ``terminal.open`` with a terminal id is this and then :meth:`read`. The caller first checks the
        command key of the phone. No other method allows input again.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.

        Returns:
            The terminal.

        Raises:
            PhoneTerminalError: When the phone has no such terminal, or it ended.
        """
        self.sweep()
        with self._lock:
            terminal = self._running(phone_id, terminal_id)
            # Not input: the terminal still ends 30 minutes after the last input.
            terminal.unlocked_at = self.clock()
            return self._info(terminal)

    def input(self, phone_id: str, terminal_id: str, shell_id: str, data: str) -> None:
        """Type into a terminal.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.
            shell_id: The shell process that the person saw.
            data: The keys. No log may have them, because they can be a password.

        Raises:
            PhoneTerminalError: When the phone has no such terminal, it ended, another shell runs in it, it is
                locked, the text is too long, or too much input waits.
        """
        try:
            size = len(data.encode())
        except UnicodeEncodeError:
            # ``from None``: the first error holds the text.
            raise PhoneTerminalError("bad_input") from None
        if size > PHONE_INPUT_BYTES:
            raise PhoneTerminalError("input_too_large")
        with self._lock:
            terminal = self._running(phone_id, terminal_id)
            if terminal.shell_id != shell_id:
                raise PhoneTerminalError("other_shell")
            if self._locked(terminal):
                raise PhoneTerminalError("locked")
            # An interrupt frees the space, so it must always work.
            frees = data.encode() in [bytes([key]) for key in terminal.interrupt_keys()]
            if not frees and terminal.waiting_input() + size > PHONE_WAITING_BYTES:
                raise PhoneTerminalError("busy")
            # The view answers a program's questions by itself. That does not show that a person is there.
            if _TERMINAL_REPLY.sub("", data):
                terminal.last_input = self.clock()
            terminal.write(data)

    def resize(self, phone_id: str, terminal_id: str, columns: int, rows: int) -> None:
        """Give a terminal a new size. It does not count as input.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.
            columns: The width in cells.
            rows: The height in cells.

        Raises:
            PhoneTerminalError: When the phone has no such terminal, it ended, or the size is not allowed.
        """
        _check_size(columns, rows)
        with self._lock:
            self._running(phone_id, terminal_id).resize(columns, rows)

    def read(self, phone_id: str, terminal_id: str, since: int = 0, *, replay: bool = False) -> PhoneOutput:
        """Return the output after a position, without a wait.

        ``terminal.follow`` is this. It needs only the device key, so it does not count as input and does not
        unlock the terminal.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.
            since: The position that the phone has; 0 loads what is kept.
            replay: Whether a view loads the output again. Then nothing in it asks the view for an answer.

        Returns:
            The output, also of a shell that ended a short time ago.

        Raises:
            PhoneTerminalError: When the phone has no such terminal.
        """
        with self._lock:
            terminal = self._mine(phone_id, terminal_id)
            # Before the output: the last output comes before the end, so none is lost.
            info = self._info(terminal)
        return PhoneOutput(info, *terminal.take(since, self.clock(), replay=replay))

    def terminals(self, phone_id: str | None = None) -> list[PhoneTerminalInfo]:
        """List the terminals of one phone, or the running ones of all phones for the desk.

        Args:
            phone_id: The phone; ``None`` is only for the desk.

        Returns:
            The terminals, oldest first.
        """
        with self._lock:
            return [
                self._info(found)
                for found in self._table.values()
                if (found.phone_id == phone_id if phone_id is not None else found.ended is None)
            ]

    def end(self, phone_id: str, terminal_id: str) -> None:
        """End a terminal for its phone. A repeat does nothing.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.

        Raises:
            PhoneTerminalError: When the phone has no such terminal.
        """
        with self._lock:
            terminal = self._mine(phone_id, terminal_id)
        _kill_all(self._finish([terminal], "ended_by_phone"))

    def end_from_desk(self, terminal_id: str) -> None:
        """End a terminal for the person at the computer.

        Args:
            terminal_id: The terminal; one that is gone is no error.
        """
        with self._lock:
            found = [self._table[terminal_id]] if terminal_id in self._table else []
        _kill_all(self._finish(found, "ended_by_desk"))

    def remove_phone(self, phone_id: str) -> None:
        """End and forget all terminals of a phone that is not paired any more. It does not wait for the shells.

        Args:
            phone_id: The phone.
        """
        _kill_soon(self._forget("phone_removed", lambda terminal: terminal.phone_id == phone_id))

    def switch_off(self) -> None:
        """End and forget all terminals, because phones may not use them now. It does not wait for the shells."""
        _kill_soon(self._forget("switched_off"))

    def keep_folders(self, is_approved: Callable[[Path], bool]) -> None:
        """End and forget the terminals whose start folder is not approved now. It does not wait for the shells.

        Args:
            is_approved: Tells it for a start folder. It is called with no lock held.
        """
        refused = {info.id for info in self.terminals() if not is_approved(info.folder)}
        _kill_soon(self._forget("switched_off", lambda terminal: terminal.id in refused))

    def quit(self) -> list[PhoneTerminal]:
        """Refuse new terminals and forget all, for the exit of the app.

        Returns:
            The shells, for the caller to stop.
        """
        with self._lock:
            self._closed = True
        return self._forget("app_quit")

    def reopen(self) -> None:
        """Allow terminals again, for an app that starts in a process where another one stopped."""
        with self._lock:
            self._closed = False

    def sweep(self) -> None:
        """End the terminals with no input for a long time, and forget the ones that ended before."""
        now = self.clock()
        with self._lock:
            for old in list(self._table.values()):
                if old.ended is not None and now - old.ended_at >= _PHONE_ENDED_SECONDS:
                    del self._table[old.id]
            idle = [found for found in self._table.values() if now - found.last_input >= PHONE_END_SECONDS]
        _kill_all(self._finish(idle, "idle"))

    def _watch(self) -> None:
        """Sweep again and again until no terminal is left."""
        while True:
            time.sleep(_PHONE_SWEEP_SECONDS)
            self.sweep()
            with self._lock:
                if not self._table:
                    self._sweeping = False
                    return

    def _mine(self, phone_id: str, terminal_id: str) -> PhoneTerminal:
        """Return a terminal of a phone. Hold ``_lock`` while you call it.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.

        Returns:
            The terminal, running or ended.

        Raises:
            PhoneTerminalError: The same answer for a missing terminal and for one of another phone.
        """
        found = self._table.get(terminal_id)
        if found is None or found.phone_id != phone_id:
            raise PhoneTerminalError("not_found")
        return found

    def _running(self, phone_id: str, terminal_id: str) -> PhoneTerminal:
        """Return a terminal of a phone that did not end. Hold ``_lock`` while you call it.

        Args:
            phone_id: The phone.
            terminal_id: The terminal.

        Returns:
            The terminal.

        Raises:
            PhoneTerminalError: When the phone has no such terminal, or it ended.
        """
        found = self._mine(phone_id, terminal_id)
        if found.ended is not None:
            raise PhoneTerminalError("ended")
        return found

    def _locked(self, terminal: PhoneTerminal) -> bool:
        """Tell whether the quiet time is over.

        Args:
            terminal: The terminal.

        Returns:
            True until :meth:`unlock`, because a refused input does not count.
        """
        return self.clock() - max(terminal.last_input, terminal.unlocked_at) >= PHONE_LOCK_SECONDS

    def _info(self, terminal: PhoneTerminal) -> PhoneTerminalInfo:
        """Describe a terminal.

        Args:
            terminal: The terminal.

        Returns:
            Its state.
        """
        return PhoneTerminalInfo(
            id=terminal.id,
            shell_id=terminal.shell_id,
            phone_id=terminal.phone_id,
            folder=terminal.folder,
            columns=terminal.columns,
            rows=terminal.rows,
            locked=self._locked(terminal),
            ended=terminal.ended,
            exit_code=terminal.exit_code,
        )

    def _forget(
        self, reason: PhoneEnd, is_meant: Callable[[PhoneTerminal], bool] = lambda _terminal: True
    ) -> list[PhoneTerminal]:
        """Take terminals out of the table, so that no phone can read them again.

        Args:
            reason: Why they end.
            is_meant: Picks the terminals; without it, all.

        Returns:
            The shells that ran, for the caller to stop.
        """
        with self._lock:
            found = [one for one in self._table.values() if is_meant(one)]
            for one in found:
                del self._table[one.id]
        return self._finish(found, reason)

    def _finish(self, terminals: Iterable[PhoneTerminal], reason: PhoneEnd) -> list[PhoneTerminal]:
        """Record the end of terminals and tell the owner. The first reason stays.

        Args:
            terminals: The terminals.
            reason: Why they end.

        Returns:
            The ones that did not end before. They take no more input, and the caller stops their shells.
        """
        with self._lock:
            ending = [one for one in terminals if one.ended is None]
            for one in ending:
                one.ended, one.ended_at = reason, self.clock()
            infos = [self._info(one) for one in ending]
        for one, info in zip(ending, infos, strict=True):
            try:
                self.on_end(info)
            except Exception as error:
                logger.warning("The end of a phone terminal was not reported: %s", type(error).__name__)
            self._signal(one)
        return ending

    def _shell_ended(self, terminal: PhoneTerminal) -> None:
        """Record that a shell ended by itself; the read thread calls it after the last output.

        Args:
            terminal: The terminal.
        """
        self._finish([terminal], "shell_ended")

    def _signal(self, terminal: PhoneTerminal) -> None:
        """Tell the owner that a terminal has something to read.

        Args:
            terminal: The terminal.
        """
        try:
            self.on_output(terminal.phone_id, terminal.id)
        except Exception as error:
            # The read thread must go on, else the shell blocks. The text of the error can hold output.
            logger.warning("The output of a phone terminal was not reported: %s", type(error).__name__)


def _check_size(columns: int, rows: int) -> None:
    """Refuse a size that no screen has.

    Args:
        columns: The width in cells.
        rows: The height in cells.

    Raises:
        PhoneTerminalError: When the size is not allowed.
    """
    if columns not in _PHONE_COLUMNS or rows not in _PHONE_ROWS:
        raise PhoneTerminalError("bad_size")


phone_terminals = PhoneTerminals()
