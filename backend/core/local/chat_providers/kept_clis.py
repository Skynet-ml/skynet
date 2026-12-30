"""The CLI processes that stay up after a chat turn, for every chat provider together.

An adapter keeps its CLI when that CLI's protocol reports the end of open work after the reply. This
module owns the rules that all of them share: one table, one cap over all CLIs, one time limit, and
one way to end a CLI and tell its chat why the work is lost. An adapter subclasses :class:`KeptCli`
for its own protocol.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import time
import weakref
from collections import Counter, OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from core.async_tasks import log_failure
from core.local.chat_providers.base import BackgroundEnded, Notice, SubagentOutcome
from core.platform_compat import IS_WINDOWS, kill_tree
from core.service_gateway.agents.command_groups import Job, forget, remember, remember_calls, started_groups
from core.service_gateway.agents.command_groups import end_session as end_session_processes
from core.service_gateway.agents.local_command_runner import LOST_APP_CLOSED

logger = logging.getLogger(__name__)

# Why background work was lost with its CLI. The panel has the words for each code.
LOST_CLI_CLOSED = "cli_closed"
LOST_TIME_LIMIT = "time_limit"
LOST_TOO_MANY = "too_many"
LOST_SIGNED_OUT = "signed_out"
LOST_SETTINGS_CHANGED = "settings_changed"
LOST_CHAT_REWOUND = "chat_rewound"
LOST_TURN_ENDED = "turn_ended"
LOST_NEXT_MESSAGE = "next_message"
LOST_ENDS_WITH_REPLY = "ends_with_reply"

# Claude Desktop keeps only the most recent few CLIs up between turns.
LIMIT = 4
# Claude Desktop closes an idle CLI after 15 min.
IDLE_SECONDS = 15 * 60.0
# How long a kept CLI with background tasks may wait for them; Claude Code keeps such a CLI up too.
TASK_SECONDS = 2 * 60 * 60.0
# How long a kept CLI counts as working after a task ended, while it did not begin its turn about that end.
# It need not begin one, as after a stop, so this wait has an end.
REPLY_SECONDS = 30.0
# How long a message with other settings or another account waits for a CLI that owes a reply to begin its turn.
BEGIN_SECONDS = 5.0

# The variable that points a CLI at the folder of an added account, by provider id.
_ACCOUNT_VARIABLES = {
    "claude-code": "CLAUDE_CONFIG_DIR",
    "codex-cli": "CODEX_HOME",
    "pi": "PI_CODING_AGENT_DIR",
    "opencode": "XDG_DATA_HOME",
    "fx": "FX_HOME",
    "antigravity": "GEMINI_HOME",
    "acp:factory-droid": "FACTORY_HOME_OVERRIDE",
}


def account_folder(provider_id: str, env: Mapping[str, str]) -> str:
    """Return the added account's folder that a turn sets, which names the account here.

    Args:
        provider_id: The provider.
        env: ``SessionConfig.env``, which holds no folder that the backend only inherited.

    Returns:
        The folder, or ``""`` for the first account and for a provider with one account.
    """
    return env.get(_ACCOUNT_VARIABLES.get(provider_id, ""), "")


# What happens to a CLI that a turn left up. This table is the one place that decides it.
#
# open:  a background task runs (``open_tasks``).
# owed:  a task ended, and the CLI began no turn since, for at most ``REPLY_SECONDS`` (``reply_until``).
#        The CLI's records do not show whether a running turn used the end. So an end inside a turn, used or
#        not, and an end after the turn are the same state, and the short limit covers an end that was used.
# begun: the CLI began a turn by itself (``woke``), and no turn streams it yet.
# idle:  all else: no task, the reply is done, or the limit passed. A late reply still wakes a turn.
# While a turn streams, the CLI is the turn's and is not in ``kept``.
#
# event                   open              owed                          begun                       idle
# message, same settings  reuse             reuse                         stream it, then reuse       reuse
# message, other settings stop, calls lost  wait up to 5 s for begun,     stream it, then stop        stop
#                                           else stop and notice
# message after a rewind  stop, calls lost  stop and notice               stop and notice             stop
# message, other account  stop, calls lost  wait up to 5 s for begun,     let its own turn end, then  stop
#                                           else stop and notice          stop (``begins_own_turn``)
# sign-out, removal       stop, calls lost  stop and notice               stop and notice             stop
# fork of the chat        keep              keep                          keep                        keep
# delete, app close       stop              stop                          stop                        stop
# update                  refuse            refuse                        refuse; keep if wake failed stop
# too many CLIs           stop last         stop last                     stop last                   stop first
# time limit              2 h, calls lost   15 min                        2 h                         15 min
#
# A prompt that the CLI scheduled for itself (``schedules``) is an open task with a later limit: the time after
# which it cannot come any more. It does not hold up an update, as such a CLI can run on beside the new one.
# A server that a command of the CLI started, and that still listens, starts each limit again: it ends with the CLI.
#
# Stop acts only on a turn that streams: it stops the CLI, and the open calls are lost.
# Cancel on an approval does the same, also in a turn that the CLI began by itself.
# No row stops a CLI without the ends of its open calls: the turn gives them in its stream, and ``tell_lost``
# between turns, with the notice when a reply was due. Only a deleted chat tells nobody, and an app close gives
# no notice. A crash of the app cannot tell, but the crash record then
# proves that the app closed (``crashed_calls``). With no end and no such proof, a chat reads its work as lost
# with its CLI: that is all it knows.
#
# Claude Code follows the whole table. Codex (``takes_turns`` is false) is only ever open, and differs so:
# - The end of its last task with a Stop stops it. Codex begins no turn about that end, so it has no owed or
#   idle state, and the end goes to the chat's next prompt. Work without a Stop, such as a command that a
#   subagent started after the reply, is lost then.
# - A turn that it begins by itself stops it, calls lost, so it has no begun state.
# - A message with the same settings stops it, calls lost: a new process resumes the thread.
# - OpenCode and Pi follow the table. OpenCode stays only for subagents and commands that it runs in the
#   background; Pi stays for tool calls with no end yet and for background subagent runs.


@dataclass(frozen=True)
class ScheduledPrompt:
    """A prompt that a CLI scheduled for itself. It lives in the CLI's process and ends with it."""

    id: str
    prompt: str
    # The one time it fires, in seconds since the epoch, or ``None`` when it repeats or the time is not known.
    fires_at: float | None
    recurring: bool
    # The rule as the CLI words it, or "" for a prompt with one time.
    schedule: str
    # After this time it cannot come any more, in seconds since the epoch.
    until: float


@dataclass(kw_only=True, eq=False)
class KeptCli:
    """A chat's CLI that stays up after its turn.

    The table above gives the states. While :attr:`works` is true, the adapter's watcher reads the CLI or its
    wake turn starts.
    """

    provider_id: str
    # The added account's folder, or "" for the first account.
    account: str = ""
    # Whether the chat's next turn runs on this process; else :func:`end_before_turn` ends it first.
    takes_turns: bool = True
    proc: asyncio.subprocess.Process
    loop: asyncio.AbstractEventLoop
    # What a turn must share with this process to run on it, for a CLI with ``takes_turns``.
    key: tuple[Any, ...] = ()
    tmpdir: tempfile.TemporaryDirectory[str] | None = None
    timer: asyncio.TimerHandle | None = None
    # The seconds that ``timer`` started with.
    limit: float = 0.0
    # Background tasks that run on after the turn.
    open_tasks: set[str] = field(default_factory=set)
    # The call that started each task whose end no turn streamed yet, by task id.
    task_calls: dict[str, str] = field(default_factory=dict)
    # What each call runs, by call id, when the CLI does not tell its own model how the work ended.
    titles: dict[str, str] = field(default_factory=dict)
    # Reads stdout while the CLI is kept with open tasks.
    watcher: asyncio.Task[None] | None = None
    on_wake: Callable[[], asyncio.Task[None] | None] | None = None
    # The turn that ``on_wake`` started. When it is done and the CLI is still here, nobody is about to read it.
    wake: asyncio.Task[None] | None = None
    # Called when a task ends between turns, and when the CLI ends with work in ``task_calls``, except for a
    # deleted chat or a turn that takes it.
    on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = None
    # Lines that the last turn read and did not handle; they come before stdout.
    unread: deque[bytes] = field(default_factory=deque)
    # Whether the CLI began a turn by itself that no turn streams yet.
    woke: bool = False
    # The prompts that the CLI scheduled for itself, by id. Each id is also in ``open_tasks``.
    schedules: dict[str, ScheduledPrompt] = field(default_factory=dict)
    # Until when the CLI's turn about an ended task is expected, on the monotonic clock.
    reply_until: float = 0.0

    @property
    def owes(self) -> bool:
        """Whether a reply of the CLI's own is due: the states owed and begun."""
        return self.woke or time.monotonic() < self.reply_until

    @property
    def works(self) -> bool:
        """Whether the CLI is in any state but idle."""
        return bool(self.open_tasks) or self.owes

    def lost(self, reason: str) -> list[BackgroundEnded | Notice]:
        """Word what stops with this CLI when no turn takes it.

        Args:
            reason: Why the CLI ends.

        Returns:
            The ends of the open calls. An adapter whose CLI can owe a reply adds the notice about it.
        """
        return [*open_calls(self.task_calls, self.open_tasks, reason, self.titles)]

    async def shut(self) -> None:
        """Stop the CLI as a turn's close does. It runs on the CLI's own event loop."""
        raise NotImplementedError

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Stop one open task over the CLI's protocol.

        Args:
            task_id: The task.

        Returns:
            How the task ended, or ``None`` when no end came in time.
        """
        raise NotImplementedError


# The kept CLIs by session id, oldest use first.
kept: OrderedDict[str, KeptCli] = OrderedDict()
# The CLIs out of ``kept`` that still exit, or whose chat does not have the ends yet. Their work reads as open
# until then. A CLI is in here once for each of the two.
_ending: list[KeptCli] = []
# How often the user signed out of each account, by provider id and account folder, and how often each
# provider's CLI was updated. A turn that began before that keeps no CLI, since that CLI may still hold the
# old login or run the old binary.
sign_outs: Counter[tuple[str, str]] = Counter()
updates: Counter[str] = Counter()
# How a provider ends what it holds besides its kept CLIs, such as a prewarmed spare, by provider id. It takes
# the account's folder, or ``None`` for each account.
spare_stops: dict[str, Callable[[str | None], Awaitable[None]]] = {}
# Background closes of kept CLIs and waits for a recorded CLI's exit; the loop holds tasks only weakly.
closing: set[asyncio.Task[None]] = set()
_exits: set[asyncio.Task[None]] = set()
# The kills of :func:`_kill_off_loop` that run in a thread now.
_kills: set[asyncio.Future[None]] = set()
# The job of each recorded CLI on Windows, by the process itself: another process can get its pid.
_jobs: weakref.WeakKeyDictionary[asyncio.subprocess.Process, Job] = weakref.WeakKeyDictionary()


def login_count(provider_id: str, account: str = "") -> int:
    """Count the sign-outs of an account and the updates of its CLI.

    Args:
        provider_id: The provider.
        account: The added account's folder, or ``""`` for the first account.

    Returns:
        The count; a CLI that started at another count must not stay up.
    """
    return sign_outs[provider_id, account] + updates[provider_id]


def record_cli(proc: asyncio.subprocess.Process) -> None:
    """Put a started CLI in the crash record until it exits, so the next start of the app can end it.

    Args:
        proc: The CLI, the leader of its own process session.
    """

    async def gone() -> None:
        """Remove the record once the CLI's exit is seen."""
        await proc.wait()
        forget(proc.pid)

    job = remember(proc.pid)
    if job is not None:
        _jobs[proc] = job
    task = asyncio.get_running_loop().create_task(gone())
    _exits.add(task)
    task.add_done_callback(_exits.discard)
    task.add_done_callback(log_failure)


def _end_commands(proc: asyncio.subprocess.Process) -> None:
    """End what a CLI that ended left running.

    Args:
        proc: The CLI.
    """
    job = _jobs.get(proc)
    if job is not None or not IS_WINDOWS:
        end_session_processes(proc.pid, leader_reaped=True, job=job)


def _kill_windows(proc: asyncio.subprocess.Process) -> None:
    """Kill a CLI and what it started on Windows. It waits for ``taskkill``.

    Args:
        proc: The CLI.
    """
    kill_tree(proc)
    # The job of a recorded CLI also holds the processes whose parent ended.
    _end_commands(proc)


async def stop_cli(proc: asyncio.subprocess.Process, grace: float) -> None:
    """Ask a CLI's process group to stop, and kill it when it does not. Safe to call for a CLI that ended.

    Args:
        proc: The CLI, the leader of its own process group.
        grace: How long the CLI may take. Windows has no such request, so the CLI is killed at once there.
    """
    if IS_WINDOWS:
        await asyncio.to_thread(_kill_windows, proc)
        await proc.wait()
    elif proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the CLI's exit.
            async with asyncio.timeout(grace):
                await proc.wait()
        except TimeoutError:
            kill_tree(proc)
            await proc.wait()


async def kill_cli(proc: asyncio.subprocess.Process) -> None:
    """Kill a CLI's process group and read its exit code.

    Args:
        proc: The CLI, the leader of its own process group.
    """
    if IS_WINDOWS:
        # ``taskkill`` takes a moment, and the chats share this loop.
        await asyncio.to_thread(kill_tree, proc)
    else:
        kill_tree(proc)
    await proc.wait()


def open_calls(
    calls: Mapping[str, str], tasks: set[str], reason: str, titles: Mapping[str, str] = MappingProxyType({})
) -> list[BackgroundEnded]:
    """End the calls whose background tasks stop with their CLI.

    Args:
        calls: The call that started each task, by task id.
        tasks: The open task ids.
        reason: Why the CLI ends.
        titles: What each call runs, by call id.

    Returns:
        One ``BackgroundEnded`` for each call.
    """
    return [
        BackgroundEnded(call_id=call, outcome="lost", reason=reason, title=titles.get(call, ""))
        for task, call in calls.items()
        if task in tasks
    ]


def _cancel(entry: KeptCli) -> None:
    """Stop the timer and the watcher of a kept CLI.

    Args:
        entry: The kept CLI.
    """
    if entry.timer is not None:
        entry.timer.cancel()
    if entry.watcher is not None:
        # The loop of the CLI can be closed.
        with contextlib.suppress(RuntimeError):
            entry.watcher.cancel()


def kill(entry: KeptCli) -> None:
    """Kill a kept CLI and its commands at once and remove its folder.

    It does not raise, so a caller that stops several CLIs reaches each one. On Windows it waits for
    ``taskkill``, so a caller that must not hold its event loop uses :func:`_kill_off_loop`.

    Args:
        entry: The kept CLI.
    """
    _cancel(entry)
    _kill_now(entry)


def _kill_off_loop(entry: KeptCli) -> None:
    """Do :func:`kill`, on Windows in a thread. :func:`_killed` waits for it.

    Args:
        entry: The kept CLI.
    """
    if not IS_WINDOWS:
        kill(entry)
        return
    _cancel(entry)
    work = asyncio.get_running_loop().run_in_executor(None, _kill_now, entry)
    _kills.add(work)
    work.add_done_callback(_kills.discard)


async def _killed() -> None:
    """Wait for the kills that this event loop gave to a thread."""
    loop = asyncio.get_running_loop()
    if mine := {work for work in _kills if work.get_loop() is loop}:
        await asyncio.wait(mine)


def _kill_now(entry: KeptCli) -> None:
    """Kill a kept CLI whose tasks are stopped, and remove its folder.

    Args:
        entry: The kept CLI.
    """
    if IS_WINDOWS:
        _kill_windows(entry.proc)
    elif entry.proc.returncode is None:
        # A CLI can run a command in a process session of its own, which only its parent links to the CLI.
        for group in {entry.proc.pid, *started_groups(entry.proc.pid)}:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)
    if entry.tmpdir is not None:
        try:
            entry.tmpdir.cleanup()
        except OSError:
            logger.warning("Could not remove the folder of a kept CLI", exc_info=True)


async def end(entry: KeptCli) -> None:
    """Stop a kept CLI as a turn's close does; a CLI of another loop is killed at once.

    Args:
        entry: The kept CLI.
    """
    if entry.loop is not asyncio.get_running_loop():
        _kill_off_loop(entry)
        await _killed()
        return
    _cancel(entry)
    await entry.shut()
    if entry.proc.returncode is not None:
        # A CLI that died by itself leaves its commands running, and the chat hears that they are lost.
        await asyncio.to_thread(_end_commands, entry.proc)


def end_soon(entry: KeptCli) -> None:
    """Stop a kept CLI in the background, so the caller does not wait for its exit.

    Args:
        entry: The kept CLI.
    """
    task = entry.loop.create_task(end(entry))
    _ending.append(entry)
    task.add_done_callback(lambda _done: _ending.remove(entry))
    closing.add(task)
    task.add_done_callback(closing.discard)
    task.add_done_callback(log_failure)


def tell_lost(entry: KeptCli, reason: str) -> None:
    """Tell the chat of a kept CLI that its background work, and a reply that was due, ended with the CLI.

    The caller takes the CLI out of ``kept`` first, so a chat read that follows the ends finds no open work.

    Args:
        entry: The kept CLI that ends.
        reason: Why it ends.
    """
    lost = entry.lost(reason)
    on_background_end = entry.on_background_end
    if on_background_end is None or not lost:
        return

    def tell() -> None:
        """Give the chat the ends, on the CLI's event loop."""
        try:
            on_background_end(lost)
        finally:
            _ending.remove(entry)

    _ending.append(entry)
    try:
        entry.loop.call_soon_threadsafe(tell)
    except RuntimeError:
        _ending.remove(entry)


def lose(session_id: str, entry: KeptCli, reason: str) -> None:
    """Stop a kept CLI that no turn takes, and tell its chat; one that a turn took or replaced stays.

    Args:
        session_id: The CLI's session id.
        entry: The kept CLI.
        reason: Why it ends.
    """
    if kept.get(session_id) is entry:
        del kept[session_id]
        end_soon(entry)
        tell_lost(entry, reason)


async def end_before_turn(session_id: str, reason: str = LOST_NEXT_MESSAGE, *, resumes: bool = True) -> None:
    """End the kept CLI of a chat whose next turn needs a new process, and tell the chat.

    Args:
        session_id: The CLI's session id.
        reason: Why it ends.
        resumes: Whether the turn continues this session.
    """
    entry = kept.get(session_id)
    if entry is None or (resumes and entry.takes_turns):
        return
    del kept[session_id]
    lost = entry.lost(reason)
    _ending.append(entry)
    try:
        await end(entry)
        if entry.loop is not asyncio.get_running_loop():
            tell_lost(entry, reason)
        elif entry.on_background_end is not None and lost:
            # Told at once, so the turn that waits for this can put the ends in its prompt.
            entry.on_background_end(lost)
    finally:
        _ending.remove(entry)


def full_of_work(session_id: str) -> bool:
    """Tell whether other chats' working CLIs fill the cap, so an idle CLI would end next.

    Args:
        session_id: The session that asks.

    Returns:
        Whether an idle CLI has no place.
    """
    others = [entry for sid, entry in list(kept.items()) if sid != session_id]
    return len(others) >= LIMIT and all(entry.works for entry in others)


def set_limit(session_id: str, entry: KeptCli) -> None:
    """Start the time limit of a kept CLI's state again when it changed.

    Args:
        session_id: The CLI's session id.
        entry: The kept CLI.
    """
    limit = TASK_SECONDS if entry.open_tasks or entry.woke else IDLE_SECONDS
    if entry.schedules:
        limit = max(limit, max(prompt.until for prompt in entry.schedules.values()) - time.time())
    if entry.timer is not None:
        if entry.limit == limit:
            return
        entry.timer.cancel()
    entry.limit = limit
    entry.timer = entry.loop.call_later(limit, _expire, session_id, entry)


def _serves(pid: int) -> bool:
    """Tell whether a command that a CLI started listens on a TCP port, as a dev server does.

    A command has a process group of its own. The CLI and its MCP servers share one, so they do not count.

    Args:
        pid: The CLI.

    Returns:
        Whether one does. ``False`` when the system does not tell, as on Windows.
    """
    groups = started_groups(pid) - {pid}
    if not groups:
        return False
    try:
        listed = subprocess.run(
            [
                shutil.which("lsof") or "/usr/sbin/lsof",
                "-a",
                "-nP",
                "-iTCP",
                "-sTCP:LISTEN",
                "-t",
                "-g",
                ",".join(map(str, groups)),
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(listed.stdout.strip())


def _expire(session_id: str, entry: KeptCli) -> None:
    """End a kept CLI at its time limit, or start the limit again while a server of its commands listens.

    Args:
        session_id: The CLI's session id.
        entry: The kept CLI.
    """
    timer = entry.timer

    async def check() -> None:
        """Look for the server off the event loop; a change of state in that time has its own limit."""
        serves = await asyncio.to_thread(_serves, entry.proc.pid)
        if kept.get(session_id) is not entry or entry.timer is not timer:
            return
        if serves:
            entry.timer = None
            set_limit(session_id, entry)
        else:
            lose(session_id, entry, LOST_TIME_LIMIT)

    task = entry.loop.create_task(check())
    closing.add(task)
    task.add_done_callback(closing.discard)
    task.add_done_callback(log_failure)


def park(session_id: str, entry: KeptCli) -> None:
    """Keep a CLI up, and close the oldest kept CLI over the cap.

    Args:
        session_id: The CLI's session id.
        entry: The CLI.
    """
    set_limit(session_id, entry)
    old = kept.get(session_id)
    if old is not None:
        lose(session_id, old, LOST_CLI_CLOSED)
    kept[session_id] = entry
    remember_calls(entry.proc.pid, entry.task_calls.values())
    while len(kept) > LIMIT:
        # A CLI that still works goes last, so its tasks and its reply are not cut off.
        # Another thread can take a CLI out of ``kept`` at any time (``end_session``).
        now = list(kept.items())
        victim, over = next(((sid, other) for sid, other in now if not other.works), now[0])
        lose(victim, over, LOST_TOO_MANY)


def release(entry: KeptCli) -> None:
    """Stop the timer and the watcher of a kept CLI that a turn takes.

    Args:
        entry: The kept CLI, out of ``kept``.
    """
    _cancel(entry)
    entry.watcher = None


def kill_all() -> None:
    """Kill every kept CLI at interpreter exit, so none outlives the backend."""
    while kept:
        kill(kept.popitem()[1])


atexit.register(kill_all)


def quit_all() -> None:
    """Kill every kept CLI when the app quits, and tell the chats while they can still store it."""
    for session_id in list(kept):
        entry = kept.pop(session_id, None)
        if entry is not None:
            kill(entry)
            tell_lost(entry, LOST_APP_CLOSED)


async def stop_provider(provider_id: str, account: str = "") -> None:
    """Kill the kept CLIs and the spare of one account, so none keeps a login that the user ended or replaced.

    A turn that runs now stops its CLI at its end, and a prewarm that runs now parks no spare. The other
    accounts keep their CLIs.

    Args:
        provider_id: The provider.
        account: The added account's folder, or ``""`` for the first account.
    """
    sign_outs[provider_id, account] += 1
    for session_id, entry in list(kept.items()):
        if (entry.provider_id, entry.account) == (provider_id, account) and kept.pop(session_id, None) is not None:
            _kill_off_loop(entry)
            tell_lost(entry, LOST_SIGNED_OUT)
    await _killed()
    if provider_id in spare_stops:
        await spare_stops[provider_id](account)


async def retire_provider(provider_id: str) -> None:
    """Let no later message run on a CLI of one provider, of any account, that started before an update.

    An idle CLI stops now. One that works stays until a turn streamed its reply: a task can end while the
    update runs, and an update does not wait for a CLI whose wake turn failed. A prewarm that runs now parks
    no spare.

    Args:
        provider_id: The provider.
    """
    updates[provider_id] += 1
    if provider_id in spare_stops:
        await spare_stops[provider_id](None)
    for session_id, entry in list(kept.items()):
        if entry.provider_id != provider_id:
            continue
        if entry.works:
            # No message's key equals this one, so the chat's next message starts a new CLI.
            entry.key = (*entry.key, "retired")
        elif kept.pop(session_id, None) is not None:
            _kill_off_loop(entry)
    await _killed()


def woken(session_id: str) -> bool:
    """Tell whether a chat's kept CLI began a turn by itself that no turn streams yet.

    Args:
        session_id: The CLI's session id.

    Returns:
        Whether a wake turn can stream it.
    """
    entry = kept.get(session_id)
    return entry is not None and entry.woke


async def begins_own_turn(session_id: str) -> bool:
    """Tell whether a kept CLI's own reply comes in a wake turn, after a short wait for a reply that is due.

    Args:
        session_id: The CLI's session id.

    Returns:
        Whether a wake turn is about to stream it. ``False`` also when that wake turn failed.
    """
    entry = kept.get(session_id)
    if entry is None or entry.loop is not asyncio.get_running_loop():
        return False
    if entry.owes and not entry.woke and entry.watcher is not None:
        # The watcher ends when the CLI begins its turn, and also when the CLI ends.
        due = min(entry.reply_until - time.monotonic(), BEGIN_SECONDS)
        await asyncio.wait({entry.watcher}, timeout=due)
    return kept.get(session_id) is entry and entry.woke and entry.wake is not None and not entry.wake.done()


def open_background_calls() -> set[str]:
    """Return the tool calls whose background work still runs in a kept CLI.

    Returns:
        The call ids. A call whose end no turn streamed yet counts as open, and so does the work of a CLI
        in ``_ending``.
    """
    return {call for entry in [*kept.values(), *_ending] for call in list(entry.task_calls.values())}


def works(provider_id: str) -> bool:
    """Tell whether a kept CLI has something unanswered that a chat still waits for (:attr:`KeptCli.works`).

    It leaves out a CLI that only waits for a prompt that it scheduled for itself, which can take days.
    It leaves out a CLI whose wake turn ended and did not take it. Nobody reads that CLI, so its state
    cannot change before the chat's next message, and it would count as work until its time limit.

    Args:
        provider_id: The provider whose CLIs count.

    Returns:
        Whether one does.
    """
    return any(
        (entry.owes or entry.open_tasks - entry.schedules.keys()) and not (entry.wake is not None and entry.wake.done())
        for entry in list(kept.values())
        if entry.provider_id == provider_id
    )


def running_background_calls(session_id: str) -> set[str]:
    """Return the tool calls whose background work still runs in one kept CLI.

    Args:
        session_id: The CLI's session id.

    Returns:
        The call ids. Unlike :func:`open_background_calls`, it leaves out work that ended since the last turn.
    """
    entry = kept.get(session_id)
    return {call for task, call in list(entry.task_calls.items()) if task in entry.open_tasks} if entry else set()


def scheduled_prompts(session_id: str) -> list[ScheduledPrompt]:
    """Return the prompts that a kept CLI scheduled for itself and that can still come.

    Args:
        session_id: The CLI's session id.

    Returns:
        The prompts, in the order in which the CLI set them.
    """
    entry = kept.get(session_id)
    return [prompt for prompt in list(entry.schedules.values()) if prompt.until > time.time()] if entry else []


async def stop_background_call(session_id: str, call_id: str) -> SubagentOutcome | None:
    """Stop one background task of a kept CLI, on the event loop that keeps it.

    The CLI's watcher reads the task's end and reports it as any other end.

    Args:
        session_id: The CLI's session id.
        call_id: The call that started the task.

    Returns:
        How the task ended, or ``None`` when the kept CLI does not run it or no end comes in time.
    """
    entry = kept.get(session_id)
    if entry is None:
        return None
    task_id = next((task for task, call in entry.task_calls.items() if call == call_id), None)
    if task_id is None or task_id not in entry.open_tasks:
        return None
    return await entry.stop_task(task_id)


def _end_and_tell(entry: KeptCli, reason: str) -> None:
    """Stop a CLI that is out of ``kept``, and tell its chat.

    Args:
        entry: The CLI.
        reason: Why it ends.
    """
    end_soon(entry)
    tell_lost(entry, reason)


def end_session(session_id: str, reason: str | None = None) -> None:
    """Stop the kept CLI of a chat that leaves its session, and its background work.

    Safe to call from any thread.

    Args:
        session_id: The CLI's session id.
        reason: Why the work ends, for a chat that stays; ``None`` tells nobody, as for a deleted chat.
    """
    entry = kept.pop(session_id, None)
    if entry is not None:
        try:
            if reason is None:
                entry.loop.call_soon_threadsafe(end_soon, entry)
            else:
                entry.loop.call_soon_threadsafe(_end_and_tell, entry, reason)
        except RuntimeError:
            # The loop is closed, so nothing else reads this CLI.
            kill(entry)
