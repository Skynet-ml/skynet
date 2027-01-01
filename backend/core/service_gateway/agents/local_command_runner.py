"""Run the agent chat's shell commands on the Mac app, plus the parts both runners share.

The chat agent reads attached files with two tools shaped like Codex's
unified exec: ``exec_command`` starts a command and waits a short time for
its output, and ``write_stdin`` sends input to a command that still runs or
reads its newer output. The web app runs the commands in a Vercel Sandbox
(:mod:`.attachment_sandbox`). The Mac app runs them here, on the user's own
machine, under a ``sandbox-exec`` profile: writes only in the chat's workspace, no
network, no reads in the home folder outside the workspace and the Python
install, and a clean environment without the backend's keys.

A setup session gives the runner a started
:class:`~.local_egress_proxy.LocalEgressProxy`. Its commands may then connect
to the proxy's loopback port, and to nothing else, and their environment gets
the proxy, its CA file and the session's secrets, with a placeholder for each
secret that has hosts. The chat's commands keep no network.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import contextvars
import itertools
import logging
import ntpath
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast

from ...platform_compat import IS_WINDOWS, new_group_kwargs
from .command_groups import end_session, forget, remember, remember_calls, session_lives
from .tool_output import tool_stream

if TYPE_CHECKING:
    from .local_egress_proxy import LocalEgressProxy

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

DEFAULT_YIELD_MS = 10_000
MAX_YIELD_MS = 30_000
DEFAULT_MAX_OUTPUT_TOKENS = 10_000
# Codex counts about four bytes of output as one token.
CHARS_PER_TOKEN = 4
# The most output one session holds between two reads, at each end.
KEEP_CHARS = 200_000
MAX_SESSIONS = 64
# Codex never ends the most recently used sessions to make room for a new one.
PROTECTED_SESSIONS = 8
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
_SHELL = "/bin/bash"
# A command that does not read its input must not hold the turn, as a Mac command has no time limit.
STDIN_WAIT_SECONDS = 10
# How often the runner looks for the processes that a command left after its shell ended.
_LEFT_POLL_SECONDS = 1.0
# How long Windows may take to end the hidden console (conhost.exe) of a shell that ended.
_CONSOLE_END_SECONDS = 2.0
# The most input that one write on Windows holds, so little can still go out after the wait ends.
_WINDOWS_INPUT_BYTES = 512
# The PC's code page for programs that do not use UTF-8. Python has this codec only on Windows.
_OLD_CODE_PAGE = "oem"
# How often a command that a web worker left running looks for a Stop that reached another worker.
_STOP_POLL_SECONDS = 1.0
# How long a stopped command's output may take to close.
_END_GRACE_SECONDS = 2.0
# How long a Stop waits for the end; it is longer than the grace above, after which every local command counts as ended.
_STOP_WAIT_SECONDS = _END_GRACE_SECONDS + 3.0
# The exit code of a command that was stopped before it had a process, as a shell reports a SIGTERM.
_STOPPED_EXIT_CODE = 143
# The newest output that a command's end keeps for the user and for the agent's notice.
END_OUTPUT_CHARS = 2_000

# Why a command ended before its own end. The user or the agent stops it; every other reason is a loss.
STOPPED_BY_USER = "user"
STOPPED_BY_AGENT = "agent"
LOST_APP_CLOSED = "app_closed"
LOST_CHAT_CLOSED = "chat_closed"
LOST_CONNECTION = "connection_lost"
LOST_FOLDER_CHANGED = "folder_changed"
LOST_TOO_MANY = "too_many"
LOST_TIME_LIMIT = "time_limit"
LOST_WORKSPACE_CLOSED = "workspace_closed"

# Set while the app quits, so a command that starts then ends at once.
_quitting = threading.Event()
# The stop of each running local command of this process, by its shell's pid.
_running: dict[int, Callable[[str], None]] = {}
# The chats that this process deleted. The server makes every chat id once, so none comes back.
_deleted_chats: set[str] = set()


def mark_chat_deleted(conversation_id: str) -> None:
    """Note a deleted chat, so a turn of it that still runs makes no new workspace, folder copy or shell.

    Args:
        conversation_id: The chat.
    """
    _deleted_chats.add(conversation_id)


def chat_deleted(conversation_id: str) -> bool:
    """Tell whether this process deleted a chat.

    Args:
        conversation_id: The chat.

    Returns:
        Whether the chat is deleted.
    """
    return conversation_id in _deleted_chats


def clamp_yield_ms(yield_time_ms: int | None) -> int:
    """Return the wait for a command's output, in milliseconds.

    Args:
        yield_time_ms: The wait the model asked for, or None for the default.

    Returns:
        The wait, from 0 to ``MAX_YIELD_MS``.
    """
    if yield_time_ms is None:
        return DEFAULT_YIELD_MS
    return max(0, min(int(yield_time_ms), MAX_YIELD_MS))


def cut_output(text: str, *, max_output_tokens: int | None) -> tuple[str, int | None]:
    """Cut long output to its start and its end, as Codex does.

    Args:
        text: The command output.
        max_output_tokens: The token budget; None uses the default.

    Returns:
        The kept text, and the original token count when the text was cut.
    """
    budget = max(1, max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS) * CHARS_PER_TOKEN
    if len(text) <= budget:
        return text, None
    half = budget // 2
    cut = len(text) - 2 * half
    return f"{text[:half]}\n…{cut} chars cut…\n{text[-half:]}", -(-len(text) // CHARS_PER_TOKEN)


def format_result(
    *,
    wall_seconds: float,
    exit_code: int | None,
    session_id: int | None,
    output: str,
    max_output_tokens: int | None,
    shell_exit_code: int | None = None,
) -> str:
    """Write a command result in the shape of a Codex unified exec result.

    Args:
        wall_seconds: The time the call waited.
        exit_code: The exit code, or None while the command runs.
        session_id: The session to pass to ``write_stdin`` while it runs.
        output: The output since the last read.
        max_output_tokens: The token budget of the output.
        shell_exit_code: The shell's exit code when only the processes it started still run.

    Returns:
        The result text for the model.
    """
    text, original_tokens = cut_output(output, max_output_tokens=max_output_tokens)
    lines = [f"Wall time: {wall_seconds:.3f} seconds"]
    if exit_code is None:
        lines.append(f"Process running with session ID {session_id}")
        if shell_exit_code is not None:
            lines.append(f"The shell exited with code {shell_exit_code}, and a process that it started still runs")
    else:
        lines.append(f"Process exited with code {exit_code}")
    if original_tokens is not None:
        lines.append(f"Original token count: {original_tokens}")
    return "\n".join(lines) + "\nOutput:\n" + text


class CommandSession:
    """Hold the output of one command between the reads of the model."""

    def __init__(self, session_id: int, *, keep_chars: int = KEEP_CHARS) -> None:
        """Start an empty session.

        Args:
            session_id: The id the model passes to ``write_stdin``.
            keep_chars: The most unread output kept at each end.
        """
        self.id = session_id
        self.last_used = time.monotonic()
        self.exit_code: int | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self._keep = keep_chars
        self._head = ""
        self._tail = ""
        self._dropped = 0
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._listener: Callable[[str], None] | None = None
        stream = tool_stream.get()
        # The chat's tool call that started the command, and the command itself.
        self.call_id = stream.call_id if stream is not None else None
        self.cmd = ""
        self.started_at = int(time.time() * 1000)
        self.ended_at: int | None = None
        # Why Skynet ended the command; None when it ended by itself.
        self.reason: str | None = None
        # Whether a result told the agent that the command still runs.
        self.left_running = False
        # Whether a thread looks for a Stop that another web worker stored.
        self.stop_watched = False
        # Whether a notice told the agent about the end.
        self.noticed = False
        # The shell's exit code while only the processes that it started run.
        self.shell_exit_code: int | None = None
        self.on_end: Callable[[CommandSession], None] | None = None
        self._last = ""
        self._shell_ended = False
        # Held on Windows while a thread writes input, also after the call gave up on it.
        self.input_lock = threading.Lock()

    @property
    def done(self) -> bool:
        """Tell whether the command ended."""
        return self._done.is_set()

    def append(self, text: str) -> None:
        """Add new output.

        Args:
            text: The output chunk.
        """
        with self._changed:
            self._last = (self._last + text)[-END_OUTPUT_CHARS:]
            # Under the lock, so a listener sees the chunks in order and none after it detaches.
            if self._listener is not None and text:
                self._listener(text)
            room = self._keep - len(self._head)
            if room > 0:
                self._head += text[:room]
                text = text[room:]
            if text:
                self._tail += text
                if len(self._tail) > self._keep:
                    self._dropped += len(self._tail) - self._keep
                    self._tail = self._tail[-self._keep :]
            self._changed.notify_all()

    def listen(self, listener: Callable[[str], None] | None) -> None:
        """Send new output to a listener too, or stop with None.

        A new listener first gets the output that no read took yet, as
        ``write_stdin`` reads it.

        Args:
            listener: Gets each chunk under the session lock, so it must not
                block or take the session's lock; None detaches it.
        """
        with self._changed:
            self._listener = listener
            if listener is not None and (self._head or self._tail):
                listener(self._head + (f"\n…{self._dropped} chars cut…\n" if self._dropped else "") + self._tail)

    def finish(self, exit_code: int) -> None:
        """Mark the command as ended.

        Args:
            exit_code: The command's exit code.
        """
        with self._changed:
            if self._done.is_set():
                return
            self.exit_code = exit_code
            self.ended_at = int(time.time() * 1000)
            self._done.set()
            self._changed.notify_all()
            left_running = self.left_running
        if left_running and self.on_end is not None:
            self.on_end(self)

    def shell_ended(self, exit_code: int) -> None:
        """Note that the shell ended while a process that it started still runs, and wake the reader.

        Args:
            exit_code: The shell's exit code.
        """
        with self._changed:
            self.shell_exit_code = exit_code
            self._shell_ended = True
            self._changed.notify_all()

    def wait_end(self, seconds: float) -> bool:
        """Wait until the command ended, without taking its output.

        Args:
            seconds: The longest wait.

        Returns:
            Whether the command ended.
        """
        return self._done.wait(seconds)

    def last_output(self) -> str:
        """Return the newest output, also when a read took it.

        Returns:
            At most ``END_OUTPUT_CHARS`` characters.
        """
        with self._lock:
            return self._last

    def end(self) -> dict[str, Any]:
        """Describe the end of an ended command, as the chat stores it on the call that started it.

        Returns:
            The payload keys of the end.
        """
        if self.reason in (STOPPED_BY_USER, STOPPED_BY_AGENT):
            outcome = "cancelled"
        elif self.reason is not None:
            outcome = "lost"
        else:
            outcome = "failed" if self.exit_code else "completed"
        end: dict[str, Any] = {"backgroundEnd": outcome, "backgroundEndedAt": self.ended_at}
        if self.reason is not None:
            end["backgroundReason"] = self.reason
        else:
            end["backgroundExitCode"] = self.exit_code
        if output := self.last_output():
            end["backgroundOutput"] = output
        return end

    def read(self, yield_ms: int) -> tuple[str, int | None]:
        """Wait until the command or its shell ends or the wait runs out, then take the new output.

        Args:
            yield_ms: The longest wait in milliseconds.

        Returns:
            The output since the last read, and the exit code once the command ended.
        """
        deadline = time.monotonic() + yield_ms / 1000
        with self._changed:
            while not self._done.is_set() and not self._shell_ended:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._changed.wait(left)
            # The shell's end returns one read early; the next read waits for the processes it left.
            self._shell_ended = False
            if not self._done.is_set():
                self.left_running = True
            text = self._head
            if self._dropped:
                text += f"\n…{self._dropped} chars cut…\n"
            text += self._tail
            self._head, self._tail, self._dropped = "", "", 0
            return text, self.exit_code if self._done.is_set() else None


def _untold(session: CommandSession) -> bool:
    """Tell whether the agent still has to learn the end of a command.

    Args:
        session: The command.

    Returns:
        False when its call returned the end, or a notice told it.
    """
    return not session.noticed and (session.left_running or not session.done)


class SessionTable:
    """Keep a chat's command sessions and their ids, as Codex does."""

    def __init__(self) -> None:
        """Start with no sessions."""
        self._sessions: dict[int, CommandSession] = {}
        self._ids = itertools.count(1)
        # Reentrant, because the methods that hold it also call :meth:`held`.
        self._lock = threading.RLock()
        # Stores the end of a command that outlived its tool call; the chat turn sets it.
        self.save_end: Callable[[str, dict[str, Any]], bool] | None = None
        # Tells a new Stop that another web worker stored for a call; None where one process runs everything.
        self.stop_asked: Callable[[str], bool] | None = None
        # Tells that worker that the Stop ended the command.
        self.stop_taken: Callable[[str], bool] | None = None
        # The ends that no stored reply has yet, by the id of the call that started the command.
        self._unsaved: dict[str, dict[str, Any]] = {}
        # Commands that left the table, or the chat's old folder, before the agent knew their end.
        self._past: deque[CommandSession] = deque(maxlen=MAX_SESSIONS)

    def open(self) -> CommandSession:
        """Make a new session, ending an old one when the table is full.

        Returns:
            The new session.
        """
        with self._lock:
            victim = self._prune()
            session = CommandSession(next(self._ids))
            session.on_end = self._ended
            self._sessions[session.id] = session
        if victim is not None:
            # A stop can take seconds, so it must not hold the lock that the event loop takes.
            self.stop(victim, LOST_TOO_MANY)
        call = _command_call.get()
        if call is not None:
            call.bind(lambda: self.stop(session, STOPPED_BY_USER))
        return session

    def _ended(self, session: CommandSession) -> None:
        """Store the end of a command that outlived its tool call.

        Args:
            session: The ended command.
        """
        if session.call_id is None:
            return
        with self._lock:
            self._unsaved[session.call_id] = session.end()
        # A web command's end can come on the sandbox's event loop, which must not wait for the database.
        threading.Thread(target=self.save_ends, name="command-end", daemon=True).start()

    def _watch_stop(self, session: CommandSession) -> None:
        """Watch for a Stop of a command that a result left running, when it reached another web worker.

        Args:
            session: The running command.
        """
        with self._lock:
            if self.stop_asked is None or session.call_id is None or session.stop_watched:
                return
            session.stop_watched = True
        threading.Thread(
            target=self._poll_stop,
            args=(session, session.call_id, self.stop_asked, self.stop_taken),
            name="command-stop",
            daemon=True,
        ).start()

    def _poll_stop(
        self,
        session: CommandSession,
        call_id: str,
        asked: Callable[[str], bool],
        taken: Callable[[str], bool] | None,
    ) -> None:
        """Look for stored Stops until the command ends, and take one only when it ended the command.

        Args:
            session: The running command.
            call_id: The call that started it.
            asked: Tells a new stored Stop of the call.
            taken: Takes the stored Stop.
        """
        while not session.wait_end(_STOP_POLL_SECONDS):
            if asked(call_id):
                self.stop(session, STOPPED_BY_USER)
        if taken is not None and session.end()["backgroundEnd"] == "cancelled":
            taken(call_id)

    def save_ends(self) -> None:
        """Store the ends that no stored reply has yet; an end stays while its reply is not stored."""
        with self._lock:
            unsaved = dict(self._unsaved)
        for call_id, end in unsaved.items():
            try:
                saved = self.save_end is not None and self.save_end(call_id, end)
            except Exception:
                logger.exception("The end of a command was not saved")
                continue
            if saved:
                with self._lock:
                    self._unsaved.pop(call_id, None)

    def held(self) -> list[CommandSession]:
        """List the sessions without a use of them, with those that left the table.

        Returns:
            The sessions, oldest first.
        """
        with self._lock:
            return [*self._past, *self._sessions.values()]

    def take_over(self, old: SessionTable) -> None:
        """Take the commands whose end the agent does not know yet from the table that this one replaces.

        Args:
            old: The replaced table; its commands get their stop after this.
        """
        with old._lock:
            # One shared record, so an end that the old table still gets is stored with the reply too.
            self._unsaved = old._unsaved
            self._past.extend(session for session in old.held() if _untold(session))

    def find_call(self, call_id: str) -> CommandSession | None:
        """Find the running command that a tool call started.

        Args:
            call_id: The call's ``tool_start`` id.

        Returns:
            The session, or None when no running command has this call.
        """
        return next((session for session in self.held() if session.call_id == call_id and not session.done), None)

    def stop(self, session: CommandSession, reason: str) -> None:
        """End a session's command and every process it started.

        Args:
            session: The session to stop.
            reason: Why it ends; a command that already ended keeps its own end.
        """
        if not session.done:
            session.reason = session.reason or reason
            self._end(session)

    def stop_and_wait(self, session: CommandSession, reason: str) -> bool:
        """End a session's command as :meth:`stop` does, then wait until the end is known.

        Args:
            session: The session to stop.
            reason: Why it ends.

        Returns:
            Whether the command ended in time.
        """
        self.stop(session, reason)
        return session.wait_end(_STOP_WAIT_SECONDS)

    def stop_all(self, reason: str) -> None:
        """End every command and keep its session, so its last output stays readable.

        Args:
            reason: Why the commands end.
        """
        for session in self.held():
            self.stop(session, reason)

    def take_ended(self) -> list[CommandSession]:
        """Take the commands that ended after their tool call and whose end the agent did not read.

        Returns:
            The sessions, oldest first; each one comes once.
        """
        with self._lock:
            ended = self.untold_ends()
            self.mark_told(ended)
        return ended

    def untold_ends(self) -> list[CommandSession]:
        """List the sessions of :meth:`take_ended` and do not take them.

        Returns:
            The sessions, oldest first.
        """
        with self._lock:
            return [session for session in self.held() if session.done and _untold(session)]

    def mark_told(self, sessions: list[CommandSession]) -> None:
        """Note that the agent knows the end of these commands.

        Args:
            sessions: The sessions of :meth:`untold_ends`.
        """
        with self._lock:
            for session in sessions:
                # The session stays, so ``write_stdin`` can still read the rest of its output.
                session.noticed = True
            self._past = deque((session for session in self._past if _untold(session)), maxlen=MAX_SESSIONS)

    def get(self, session_id: int) -> CommandSession | None:
        """Find a session by id.

        Args:
            session_id: The id the model passed.

        Returns:
            The session, or None when it is unknown or ended and read.
        """
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                session.last_used = time.monotonic()
            return session

    def peek(self, session_id: int) -> CommandSession | None:
        """Find a session without a use of it, so a chat read does not keep it from :meth:`_prune`.

        Args:
            session_id: The id the model got.

        Returns:
            The session, or None when it is unknown or ended and read.
        """
        with self._lock:
            return self._sessions.get(session_id)

    def collect(self, session: CommandSession, *, started: float, yield_ms: int, max_output_tokens: int | None) -> str:
        """Read a session's new output and write the result text.

        An ended session leaves the table once its last output is read. While
        a chat tool call waits here, its new output also streams to the chat
        (:mod:`.tool_output`).

        Args:
            session: The session to read.
            started: ``time.monotonic()`` when the tool call started.
            yield_ms: The longest wait in milliseconds.
            max_output_tokens: The token budget of the output.

        Returns:
            The result text for the model.
        """
        stream = tool_stream.get()
        if stream is not None:
            session.listen(stream.write)
        try:
            output, exit_code = session.read(yield_ms)
        finally:
            if stream is not None:
                session.listen(None)
                stream.flush()
        if exit_code is not None:
            with self._lock:
                self._sessions.pop(session.id, None)
        else:
            self._watch_stop(session)
        return format_result(
            wall_seconds=time.monotonic() - started,
            exit_code=exit_code,
            session_id=session.id,
            output=output,
            max_output_tokens=max_output_tokens,
            shell_exit_code=session.shell_exit_code,
        )

    def drop(self, session: CommandSession) -> None:
        """Take one session out of the table.

        Args:
            session: The session.
        """
        with self._lock:
            self._sessions.pop(session.id, None)

    def all(self) -> list[CommandSession]:
        """Take every session out of the table.

        Returns:
            The sessions.
        """
        with self._lock:
            sessions = self.held()
            self._sessions.clear()
            self._past.clear()
            return sessions

    def _prune(self) -> CommandSession | None:
        """Remove the least recently used session outside the most recently used ones when the table is full.

        Returns:
            The removed session, for the caller to stop without the lock; None when the table has room.
        """
        if len(self._sessions) < MAX_SESSIONS:
            return None
        by_use = sorted(self._sessions.values(), key=lambda session: session.last_used)
        protected = {session.id for session in by_use[-PROTECTED_SESSIONS:]}
        finished = [session for session in by_use if session.done and session.id not in protected]
        victim = (finished or [session for session in by_use if session.id not in protected])[0]
        self._sessions.pop(victim.id, None)
        if _untold(victim):
            self._past.append(victim)
        return victim

    def _end(self, session: CommandSession) -> None:
        """Stop a session's command.

        Args:
            session: The session to stop.
        """


class CommandCall:
    """The command that one waiting tool call started, so a cancelled call can end it."""

    def __init__(self) -> None:
        """Start with no command."""
        self._lock = threading.Lock()
        self._end: Callable[[], None] | None = None
        self._cancelled = False

    def bind(self, end: Callable[[], None]) -> None:
        """Take the command that the call opens, and end it at once when the call was cancelled before.

        Args:
            end: Ends the command.
        """
        with self._lock:
            self._end = end
            cancelled = self._cancelled
        if cancelled:
            end()

    def cancel(self) -> None:
        """End the call's command, also when it opens later."""
        with self._lock:
            self._cancelled = True
            end = self._end
        if end is not None:
            end()


_command_call: contextvars.ContextVar[CommandCall | None] = contextvars.ContextVar("command_call", default=None)


async def run_command_call(work: Callable[[], _T]) -> _T:
    """Run a blocking command tool on a thread, and end its command when the turn stops.

    A command that already returned a session ID to the agent is not this
    call's any more, so a later stop of the turn leaves it running.

    Args:
        work: Starts the command and waits for its first output.

    Returns:
        The result for the model.
    """
    call = CommandCall()
    token = _command_call.set(call)
    try:
        return await asyncio.to_thread(work)
    except asyncio.CancelledError:
        # The kill lists the processes, which must not hold the event loop.
        threading.Thread(target=call.cancel, name="command-cancel", daemon=True).start()
        raise
    finally:
        _command_call.reset(token)


def quit_commands() -> None:
    """End every local command, and each one that starts later, because the app quits.

    The chats' workspaces stay: a CLI resumes its session from files there.
    """
    _quitting.set()
    for stop in list(_running.values()):
        stop(LOST_APP_CLOSED)


def allow_commands() -> None:
    """Let commands start again, after a new start of the app in this process."""
    _quitting.clear()


def _real(path: Path | str) -> str:
    """Return the real path, as Seatbelt compares real paths only.

    Args:
        path: Any path.

    Returns:
        The absolute path with every link resolved.
    """
    return os.path.realpath(path)


def _python_root(path: str, home: str, workspace: str) -> str:
    """Return a Python folder the command may read, or the workspace when it is unsafe.

    Args:
        path: A real Python install or venv folder.
        home: The user's real home folder.
        workspace: The chat's real workspace.

    Returns:
        ``path``, or ``workspace`` when ``path`` is the home, holds it, or is a
        folder directly in it (``~/.cargo`` holds ``credentials.toml``).
    """
    common = os.path.commonpath([path, home])
    if common == path or (common == home and len(Path(path).relative_to(home).parts) < 2):
        return workspace
    return path


def seatbelt_profile(proxy_port: int | None = None) -> str:
    """Return the ``sandbox-exec`` profile of a chat or setup command.

    Later rules win, so each allow opens a hole in the denies above it. The
    command may read the system and the Python install, and read and write
    only its workspace in the hidden folders.

    Args:
        proxy_port: The setup session's egress proxy port, the only place the
            command may connect to; None keeps all network closed.

    Returns:
        The profile; ``WORKSPACE``, ``HOME_DIR``, ``TEMP_DIR``, ``PYTHON``
        and ``VENV`` are its parameters.
    """
    return "\n".join(
        [
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            *([f'(allow network-outbound (remote tcp "localhost:{int(proxy_port)}"))'] if proxy_port else []),
            "(deny file-write*)",
            '(deny file-read-data file-read-xattr (subpath (param "HOME_DIR")) (subpath (param "TEMP_DIR")))',
            '(allow file-write* (subpath "/dev"))',
            '(deny process-exec (literal "/bin/launchctl"))',
            # `open` asks LaunchServices to start an app outside this sandbox.
            '(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd")'
            ' (global-name "com.apple.coreservices.quarantine-resolver"))',
            "(deny job-creation)",
            "(deny appleevent-send)",
            '(allow file-read-data file-read-xattr (subpath (param "PYTHON")) (subpath (param "VENV")))',
            '(allow file-read-data file-read-xattr file-write* (subpath (param "WORKSPACE")))',
        ]
    )


class LocalCommandRunner(SessionTable):
    """Run one chat's commands on this Mac, inside its workspace."""

    def __init__(self, workspace: Path, egress: LocalEgressProxy | None = None) -> None:
        """Make the workspace folder.

        Args:
            workspace: The chat's folder; attached files go to ``attachments/`` in it.
            egress: A started egress proxy for a setup session; None keeps the network closed.
        """
        super().__init__()
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / ".tmp").mkdir(exist_ok=True)
        self.workspace = workspace.resolve()
        self.egress = egress
        self._egress_env: dict[str, str] = {}
        if egress is not None:
            if egress.port is None:
                raise ValueError("Start the egress proxy before the runner uses it.")
            # A command can read its workspace, and the proxy's keys must stay out of its reach.
            if egress.state_dir.resolve().is_relative_to(self.workspace):
                raise ValueError("The egress proxy's state folder must be outside the workspace.")
            ca_bundle = self.workspace / ".skynet" / "egress-ca.pem"
            egress.write_ca_bundle(ca_bundle)
            self._egress_env = egress.command_env(ca_bundle)

    def command_env(self) -> dict[str, str]:
        """Return the clean environment of a command, without the backend's keys.

        Returns:
            The environment; the backend's Python comes first on ``PATH``. In a
            setup session it also has the proxy, CA and secret variables.
        """
        return {
            # A secret named like a core variable must not replace it, so these come last.
            **self._egress_env,
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(self.workspace),
            "TMPDIR": str(self.workspace / ".tmp"),
            "LANG": "en_US.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def unavailable(self) -> str | None:
        """Return why commands cannot run on this machine, or None.

        Returns:
            The error text on Windows or when macOS ``sandbox-exec`` is missing; None otherwise.
        """
        if IS_WINDOWS:
            return (
                "Error: the command did not run. On Windows, commands run only in a folder that the user picks for "
                "the chat."
            )
        if sys.platform != "darwin" or not SANDBOX_EXEC.exists():
            return "Error: commands need macOS sandbox-exec, and this machine has none."
        return None

    def _argv(self, cmd: str) -> list[str]:
        """Wrap a shell command in the chat's ``sandbox-exec`` profile.

        Args:
            cmd: The shell command.

        Returns:
            The command line to start.
        """
        workspace = _real(self.workspace)
        home = _real(Path.home())
        params = {
            "WORKSPACE": workspace,
            "HOME_DIR": home,
            "TEMP_DIR": _real(tempfile.gettempdir()),
            "PYTHON": _python_root(_real(sys.base_prefix), home, workspace),
            # The Mac app's venv is in the home folder, and Python needs its ``pyvenv.cfg``.
            "VENV": _python_root(_real(sys.prefix), home, workspace),
        }
        defines = [item for key, value in params.items() for item in ("-D", f"{key}={value}")]
        profile = seatbelt_profile(self.egress.port if self.egress is not None else None)
        return [str(SANDBOX_EXEC), "-p", profile, *defines, _SHELL, "-c", cmd]

    def _workdir(self, workdir: str | None) -> Path | None:
        """Resolve a working directory inside the workspace.

        Args:
            workdir: A path relative to the workspace, or None for the workspace.

        Returns:
            The directory, or None when it leaves the workspace.
        """
        path = (self.workspace / (workdir or ".")).resolve()
        return path if path == self.workspace or self.workspace in path.parents else None

    def exec_command(
        self,
        cmd: str,
        workdir: str | None = None,
        yield_time_ms: int | None = None,
        max_output_tokens: int | None = None,
        wrap: Callable[[list[str]], list[str]] | None = None,
    ) -> str:
        """Start a command and wait a short time for its output.

        Args:
            cmd: The shell command.
            workdir: The directory to run in, relative to the workspace.
            yield_time_ms: The longest wait for output.
            max_output_tokens: The token budget of the output.
            wrap: Changes the command line before it starts, for example to put it in a sandbox.

        Returns:
            The result text for the model.
        """
        started = time.monotonic()
        session = self.start(cmd, workdir, wrap)
        if isinstance(session, str):
            return session
        return self.collect(
            session, started=started, yield_ms=clamp_yield_ms(yield_time_ms), max_output_tokens=max_output_tokens
        )

    def start(
        self, cmd: str, workdir: str | None = None, wrap: Callable[[list[str]], list[str]] | None = None
    ) -> CommandSession | str:
        """Start a command in its own sandbox, and do not wait for it.

        Args:
            cmd: The shell command.
            workdir: The directory to run in, relative to the workspace.
            wrap: Changes the command line before it starts, for example to put it in a sandbox.

        Returns:
            The command's session, or the error text when it cannot start.
        """
        if (problem := self.unavailable()) is not None:
            return problem
        cwd = self._workdir(workdir)
        if cwd is None or not cwd.is_dir():
            return "Error: the workdir must stay inside the workspace and exist."
        session = self.open()
        session.cmd = cmd
        try:
            argv = self._argv(cmd)
            if wrap is not None:
                argv = wrap(argv)
            process = self.spawn(session, argv, cwd, subprocess.PIPE, subprocess.PIPE, subprocess.STDOUT)
        except Exception as exc:  # Also a bug in wrap must end the session, which nothing else can end.
            session.finish(127)
            session.append(f"Could not start the command: {exc}")
        else:
            if process is None:
                session.append("The command was stopped before it started.")
                session.finish(_STOPPED_EXIT_CODE)
            else:
                threading.Thread(target=self._pump, args=(session,), daemon=True).start()
        return session

    def spawn(
        self,
        session: CommandSession,
        argv: list[str],
        cwd: Path,
        stdin: int,
        stdout: int,
        stderr: int,
        pass_fds: tuple[int, ...] = (),
    ) -> subprocess.Popen[bytes] | None:
        """Start the process of an open session, so that every stop of the session ends it.

        The caller calls :meth:`end_process` once the process ended.

        Args:
            session: The open session.
            argv: The command line.
            cwd: The directory to run in.
            stdin: The process's input, as ``Popen`` takes it.
            stdout: The process's output.
            stderr: The process's error output.
            pass_fds: The other open files that the process gets.

        Returns:
            The process, or None when the session was stopped before it.
        """
        if _quitting.is_set():
            self.stop(session, LOST_APP_CLOSED)
        if session.reason is not None:
            return None
        started = subprocess.Popen(
            _windows_command_line(argv) if IS_WINDOWS else argv,
            cwd=cwd,
            env=self.command_env(),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            pass_fds=pass_fds,
            **new_group_kwargs(),
        )
        # The unpacked arguments hide from the type checker that the streams are bytes.
        process = session.process = cast("subprocess.Popen[bytes]", started)
        remember(process.pid)
        if session.call_id is not None:
            remember_calls(process.pid, [session.call_id])
        _running[process.pid] = partial(self.stop, session)
        # A stop that came before the process had a pid could not end it.
        if session.reason is not None:
            self._end(session)
        elif _quitting.is_set():
            self.stop(session, LOST_APP_CLOSED)
        return process

    def end_process(self, session: CommandSession, exit_code: int) -> None:
        """Mark a session as ended once no process of it is left.

        Args:
            session: The session.
            exit_code: The command's exit code.
        """
        if session.process is not None:
            _running.pop(session.process.pid, None)
            forget(session.process.pid)
        session.finish(exit_code)

    def write_stdin(
        self,
        session_id: int,
        chars: str | None = None,
        yield_time_ms: int | None = None,
        max_output_tokens: int | None = None,
    ) -> str:
        """Send input to a running command, or read its newer output.

        Args:
            session_id: The session id from an earlier result.
            chars: The input to send; empty only reads the output.
            yield_time_ms: The longest wait for output.
            max_output_tokens: The token budget of the output.

        Returns:
            The result text for the model.
        """
        started = time.monotonic()
        session = self.get(session_id)
        if session is None:
            return f"Error: Unknown session {session_id}. It ended, or it never existed."
        if chars and session.process is not None and session.process.stdin is not None and not session.done:
            fd = session.process.stdin.fileno()
            if not IS_WINDOWS:
                left = _send_input(fd, chars.encode())
            elif session.input_lock.acquire(blocking=False):
                left = _send_input_on_thread(fd, chars.encode(), session.input_lock)
            else:
                # A second writer could put this input before the bytes that still wait.
                return (
                    "Error: the command does not read its input. Earlier input still waits, so nothing of this "
                    "input was sent. Read its output with empty chars, or end it."
                )
            if left:
                late = f" Up to {_WINDOWS_INPUT_BYTES} of them can still arrive." if IS_WINDOWS else ""
                return (
                    f"Error: the command did not read its input within {STDIN_WAIT_SECONDS} seconds, "
                    f"so {left} bytes were not sent.{late} Read its output with empty chars, or end it."
                )
        return self.collect(
            session, started=started, yield_ms=clamp_yield_ms(yield_time_ms), max_output_tokens=max_output_tokens
        )

    def close(self) -> None:
        """Stop every command of the chat."""
        for session in self.all():
            self.stop(session, LOST_CHAT_CLOSED)

    def _pump(self, session: CommandSession) -> None:
        """Copy a command's output into its session until it ends.

        Args:
            session: The session of the started command.
        """
        process = session.process
        assert process is not None
        assert process.stdout is not None
        stdout = process.stdout.fileno()
        decoder = _decoder()
        for chunk in iter(lambda: os.read(stdout, 65536), b""):
            session.append(decoder.decode(chunk))
        session.append(decoder.decode(b"", final=True))
        exit_code = process.wait()
        if IS_WINDOWS:
            # The job also holds the shell's console process, which ends a moment after the shell.
            deadline = time.monotonic() + _CONSOLE_END_SECONDS
            while session_lives(process.pid) and time.monotonic() < deadline:
                time.sleep(0.02)
        if session_lives(process.pid):
            # A redirected background child does not hold the output, so it outlives the shell and the pipe.
            session.shell_ended(exit_code)
            while session_lives(process.pid):
                time.sleep(_LEFT_POLL_SECONDS)
        self.end_process(session, exit_code)

    def _end(self, session: CommandSession) -> None:
        """Stop a session's command and every process it started.

        Args:
            session: The session to stop.
        """
        process = session.process
        if process is not None:
            end_session(process.pid, leader_reaped=process.returncode is not None)
            if IS_WINDOWS:
                # Windows can refuse the job, and taskkill can fail; the shell must end also then.
                with contextlib.suppress(OSError):
                    process.kill()
            timer = threading.Timer(_END_GRACE_SECONDS, self._after_kill, args=(session, process))
            timer.daemon = True
            timer.start()

    def _after_kill(self, session: CommandSession, process: subprocess.Popen[bytes]) -> None:
        """End a stopped command's row once every process of it is gone, or else try the kill again.

        Args:
            session: The stopped session.
            process: The session's shell.
        """
        exit_code = process.wait()
        if session.done:
            return
        if session_lives(process.pid):
            self._end(session)
            return
        # A process that left the session can hold the output open for ever, but the command is over.
        session.finish(exit_code)


def _decode_old_code_page(error: UnicodeError) -> tuple[str, int]:
    """Read bytes that are not UTF-8 in the PC's old code page, which Windows PowerShell uses for a syntax error.

    Args:
        error: The decoding error.

    Returns:
        The text of the bytes, and the position after them.
    """
    assert isinstance(error, UnicodeDecodeError)
    return error.object[error.start : error.end].decode(_OLD_CODE_PAGE, "replace"), error.end


codecs.register_error("skynet-old-code-page", _decode_old_code_page)


def _decoder() -> codecs.IncrementalDecoder:
    """Return a UTF-8 decoder that keeps a character split across two chunks.

    Returns:
        The incremental decoder.
    """
    return codecs.getincrementaldecoder("utf-8")(errors="skynet-old-code-page" if IS_WINDOWS else "replace")


def _send_input(fd: int, data: bytes) -> int:
    """Write input to a command's stdin, and give up when it stops reading.

    Args:
        fd: The command's stdin.
        data: The input.

    Returns:
        The bytes that were not sent; 0 when all were sent or the command closed its stdin.
    """
    # A blocking write to a full pipe would wait forever.
    os.set_blocking(fd, False)
    deadline = time.monotonic() + STDIN_WAIT_SECONDS
    while data:
        try:
            data = data[os.write(fd, data) :]
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return len(data)
            time.sleep(0.01)
        except OSError:
            return 0
    return 0


def _send_input_on_thread(fd: int, data: bytes, lock: threading.Lock) -> int:
    """Do the work of :func:`_send_input` on Windows, where Python 3.11 cannot make a pipe non-blocking.

    Args:
        fd: The command's stdin.
        data: The input.
        lock: The session's input lock, which the caller took. The thread releases it when its last write ends.

    Returns:
        The bytes that were not sent; 0 when all were sent or the command closed its stdin.
    """
    left = data
    stopped = threading.Event()

    def send() -> None:
        """Write the input in small pieces until the wait ends."""
        nonlocal left
        try:
            while left and not stopped.is_set():
                left = left[os.write(fd, left[:_WINDOWS_INPUT_BYTES]) :]
        except OSError:
            left = b""
        finally:
            lock.release()

    writer = threading.Thread(target=send, name="command-input", daemon=True)
    writer.start()
    writer.join(STDIN_WAIT_SECONDS)
    stopped.set()
    return len(left)


def _windows_command_line(argv: list[str]) -> list[str] | str:
    """Give ``cmd.exe`` its command as it is, because it does not read the quotes that ``Popen`` writes.

    Args:
        argv: The command line.

    Returns:
        One string for ``cmd.exe /s /c``, with quotes around the command that ``/s`` takes off; else ``argv``.
    """
    if ntpath.basename(argv[0]).lower() != "cmd.exe":
        return argv
    return f'{subprocess.list2cmdline(argv[:-1])} "{argv[-1]}"'
