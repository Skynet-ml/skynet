"""Measure what one CLI token costs in plan percent, before runs use plan shares.

The plan-share meter (:mod:`core.local.plan_share`) learns a run's rate from
the plan's used percent, which every session on the account raises. A
calibration measures the rate on a quiet machine instead:

1. Quiet mode cancels Skynet's active runs, stops the claude and codex CLI
   processes that the calibrator did not start, and keeps a watchdog on
   them. The run submit, the CLI dispatcher and the host agent refuse new
   work with ``calibration.in_progress`` (:mod:`core.local.calibration_state`).
2. For each signed-in CLI's default model, the calibrator makes real CLI
   calls through the CLI dispatcher. It spends until the plan's reading ticks
   once, then counts tokens until the reading ticks again:

       rate = rise between the two ticks / tokens between the two ticks

   Both ends of the count sit on a tick, so the unseen part of a percent
   point before the first tick does not enter the rate.
3. Quiet mode ends on finish, cancel and failure. A ``running`` state that a
   restart finds becomes ``failed``, so the gate never stays closed.

Each measured rate is saved with its CLI, limit and model. A new plan share
starts with the saved rate (:func:`core.local.calibration_state.seeded_rate`).

The process listing, the process killer, the clock, the CLI call and the
quota read are injectable. Tests must use fakes for all of them: a real quiet
mode stops every claude and codex CLI session on the machine.
"""

from __future__ import annotations

import contextvars
import ctypes
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from ..billing.cli_dispatch import CliDispatcher
from ..config import Settings
from ..worker.continuous_schedule import ScheduleRule, drop_past_slots, next_runs
from . import calibration_state
from .calibration_state import RUNNING, calibrator_bypass, locked, read_state, state_path, write_state
from .cli_catalog import CLI_MODELS
from .cli_probe import CLI_IDS, cli_binary, probe_clis
from .cli_quota import clear_quota_cache, read_cli_quotas
from .cli_sessions import CLAUDE, CliSessions
from .plan_share import MODEL_LIMIT_PREFIX, WEEKLY_LIMIT, call_counts, limit_reading

logger = logging.getLogger(__name__)

IDLE = "idle"
DONE = "done"
INCONCLUSIVE = "inconclusive"
FAILED = "failed"

# One pair may spend at most this many tokens. Two ticks of an integer
# percent reading cost up to 2 % of a weekly limit; 8M tokens covers that
# on the plans seen so far without letting one pair drain a plan.
MAX_PAIR_TOKENS = 8_000_000
# One pair may run at most this long. On 2026-12-04 two calls in flight spent
# about 0.4M tokens an hour on Codex and 0.7M on Claude, so the time bound
# usually ends a slow pair first.
MAX_PAIR_SECONDS = 45 * 60
# Codex Pro moved its whole-percent weekly reading about 1 point per 1.4M
# tokens on 2026-12-04, so two ticks need about two hours at 1.4M tokens an
# hour. The point budget still caps what the pair spends.
MAX_PAIR_SECONDS_BY_CLI = {"codex": 3 * 60 * 60}
# Calls run in parallel batches; the quota is read only between batches, so
# no call is in flight when a reading is taken. Two in flight moved Codex
# only 1 point in 45 minutes, too few for two ticks.
CALLS_IN_FLIGHT = 8
# Claude's usage endpoint answers 429 to bursts of reads.
READ_INTERVAL_SECONDS = 20.0
# Without readings no rate can come, so a pair stops after this many failed
# reads in a row instead of spending to the token or time bound.
MAX_FAILED_READS = 3
# A pair stops once any limit it counts against reads this many points above
# its start reading, so one calibration spends at most this much of a plan.
# Two ticks of an integer reading need 1-2 points, so 4 leaves room for one
# slower limit without draining the faster one.
MAX_PAIR_RISE_POINTS = 4.0
WATCHDOG_INTERVAL_SECONDS = 0.25
KILL_GRACE_SECONDS = 5.0
SCHEDULER_POLL_SECONDS = 60.0
_CALL_ROLE = "agent"
_PROMPT = (
    "Calibration request {nonce}. Write 300 numbered, distinct sentences about "
    "everyday objects. Do not use tools. Do not stop early."
)
# PROC_PIDPATHINFO_MAXSIZE in <libproc.h>.
_PROC_PIDPATHINFO_MAXSIZE = 4096
_LIBPROC: ctypes.CDLL | None = None
if sys.platform == "darwin":
    try:
        _LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib")
        _LIBPROC.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        _LIBPROC.proc_pidpath.restype = ctypes.c_int
    except (OSError, AttributeError):
        _LIBPROC = None


class CalibrationBusyError(Exception):
    """A calibration already runs."""


class CalibrationCancelledError(Exception):
    """The user cancelled the calibration."""


class CalibrationCallError(Exception):
    """A calibration CLI call did not succeed."""


@dataclass(frozen=True)
class ProcessInfo:
    """One process on the machine, as quiet mode sees it."""

    pid: int
    ppid: int
    exe: str
    args: tuple[str, ...] = ()


ProcessLister = Callable[[], Sequence[ProcessInfo]]
ProcessKiller = Callable[[int, int], None]
Clock = Callable[[], datetime]
CliCaller = Callable[[str, str, str], int]
QuotaReader = Callable[[], Mapping[str, Mapping[str, Any]]]


class RunControl(Protocol):
    """List and cancel Skynet's active runs."""

    def list_active(self) -> list[dict[str, Any]]:
        """Return the active runs as ``{id, label}``."""
        ...

    def cancel(self, run_id: str) -> None:
        """Cancel one run through the normal cancel service."""
        ...


def _utc_now() -> datetime:
    """Return the current UTC time.

    Returns:
        An aware ``datetime``.
    """
    return datetime.now(UTC)


def schedule_rule(state: Mapping[str, Any]) -> ScheduleRule | None:
    """Read the stored repeat rule.

    A state saved before rules existed holds only ``interval_days``; it reads
    as a daily rule every that many days, at the UTC time of its stored
    ``next_run_at``, or the default time when there is none.

    Args:
        state: The calibration state.

    Returns:
        The rule, or ``None`` when the calibration does not repeat.
    """
    stored = state.get("schedule")
    if isinstance(stored, dict):
        return ScheduleRule.model_validate(stored)
    days = state.get("interval_days")
    if isinstance(days, int) and days > 0:
        due = state.get("next_run_at")
        # The old schedule's stored next run keeps its hour, so the rule shows the time it really runs at.
        at = datetime.fromisoformat(due).astimezone(UTC).strftime("%H:%M") if isinstance(due, str) else None
        return ScheduleRule(frequency="daily", every=min(days, 30), **({"time": at} if at else {}))
    return None


def next_run_at(state: Mapping[str, Any], after: datetime) -> str | None:
    """Return the next scheduled calibration strictly after ``after``, never on the last run's local days.

    Args:
        state: The calibration state with its rule and ``schedule_set_at``.
        after: Reference time.

    Returns:
        An ISO time, or ``None`` when the calibration does not repeat.
    """
    rule = schedule_rule(state)
    if rule is None:
        return None
    zone = ZoneInfo(rule.timezone)
    for key in ("started_at", "finished_at"):
        stamp = state.get(key)
        if isinstance(stamp, str):
            # A calibration covers its whole local days, so no run lands on the day the last one started or ended.
            day_end = datetime.combine(datetime.fromisoformat(stamp).astimezone(zone).date(), time.max, tzinfo=zone)
            after = max(after, day_end)
    set_at = state.get("schedule_set_at")
    # The rule counts "every N" from the day it was saved, as a rerun counts from its plan's start.
    anchor = datetime.fromisoformat(set_at) if isinstance(set_at, str) else after
    runs = next_runs(rule, after, anchor=anchor)
    return runs[0].isoformat() if runs else None


def _pid_path(pid: int) -> str | None:
    """Read a process's real executable path with libproc ``proc_pidpath``.

    Args:
        pid: The process id.

    Returns:
        The absolute executable path, or ``None`` without libproc or when the
        process is gone or not readable.
    """
    if _LIBPROC is None:
        return None
    buffer = ctypes.create_string_buffer(_PROC_PIDPATHINFO_MAXSIZE)
    size = _LIBPROC.proc_pidpath(pid, buffer, _PROC_PIDPATHINFO_MAXSIZE)
    return buffer.value.decode(errors="replace") if size > 0 else None


def _ps_processes() -> list[ProcessInfo]:
    """List processes with ``ps``, for macOS.

    ``ps`` reports the command as it was started, often a bare ``claude``, so
    the executable comes from :func:`_pid_path` when libproc answers.

    Returns:
        Every process ``ps`` shows, with its real executable path when known.
    """
    exes = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, check=False).stdout
    argv = subprocess.run(["ps", "-axww", "-o", "pid=,args="], capture_output=True, text=True, check=False).stdout
    args: dict[int, tuple[str, ...]] = {}
    for line in argv.splitlines():
        pid, _, rest = line.strip().partition(" ")
        if pid.isdigit():
            args[int(pid)] = tuple(rest.split())
    found: list[ProcessInfo] = []
    for line in exes.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            pid = int(parts[0])
            found.append(ProcessInfo(pid, int(parts[1]), _pid_path(pid) or parts[2], args.get(pid, ())))
    return found


def _proc_processes(root: Path) -> list[ProcessInfo]:
    """List processes from ``/proc``, for Linux.

    Args:
        root: The ``/proc`` directory.

    Returns:
        Every process this user may read; others are skipped.
    """
    found: list[ProcessInfo] = []
    for entry in root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            exe = str((entry / "exe").readlink())
            stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        # The command name in ``stat`` can hold spaces and parentheses, so the
        # fields after it start at the last ``)``.
        fields = stat[stat.rfind(")") + 2 :].split()
        args = tuple(part.decode(errors="replace") for part in cmdline.split(b"\0") if part)
        found.append(ProcessInfo(int(entry.name), int(fields[1]), exe, args))
    return found


def list_processes() -> list[ProcessInfo]:
    """List the machine's processes.

    Returns:
        Every visible process with its parent, executable and arguments.
    """
    proc = Path("/proc")
    if (proc / "self" / "exe").exists():
        return _proc_processes(proc)
    return _ps_processes()


def kill_process(pid: int, sig: int) -> None:
    """Send one signal to one process; a gone process is not an error.

    Args:
        pid: The process id.
        sig: The signal number.
    """
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        return


def cli_targets(settings: Settings) -> dict[str, str]:
    """Return the real paths of the configured CLI executables.

    Args:
        settings: Settings with ``codex_bin`` and ``claude_bin``.

    Returns:
        ``{real executable path: cli id}`` for each CLI found on ``PATH``.
    """
    targets: dict[str, str] = {}
    for cli in CLI_IDS:
        found = shutil.which(cli_binary(cli, settings))
        if found:
            targets[os.path.realpath(found)] = cli
    return targets


def match_cli(proc: ProcessInfo, targets: Mapping[str, str], real: Callable[[str], str]) -> str | None:
    """Tell which CLI a process runs, by its executable, never by a name in its text.

    A process matches when its executable is a configured CLI executable, or
    another version beside it in the same ``versions`` folder (the Claude
    installer keeps one file per version there), or when it is ``node``
    running the CLI's script. Desktop apps, editors and this backend have
    other executables, so they do not match.

    Args:
        proc: The process.
        targets: ``{real executable path: cli id}`` from :func:`cli_targets`.
        real: Resolves a path to its real path.

    Returns:
        The CLI id, or ``None``.
    """
    # A bare name would resolve against this backend's working directory.
    exe = real(proc.exe) if Path(proc.exe).is_absolute() else ""
    if exe in targets:
        return targets[exe]
    parent = Path(exe).parent
    for target, cli in targets.items():
        target_parent = Path(target).parent
        if target_parent.name == "versions" and parent == target_parent:
            return cli
    if Path(exe).name.startswith("node") and len(proc.args) > 1:
        script = real(proc.args[1])
        if script in targets:
            return targets[script]
    return None


def _ancestors(by_pid: Mapping[int, ProcessInfo], pid: int) -> set[int]:
    """Return a process's parents, up to the root.

    Args:
        by_pid: ``{pid: process}``.
        pid: The process to start from.

    Returns:
        The parents' ids, without ``pid`` itself.
    """
    found: set[int] = set()
    current = by_pid.get(pid)
    while current is not None and current.ppid not in found and current.ppid != current.pid:
        found.add(current.ppid)
        current = by_pid.get(current.ppid)
    return found


def _descendants(procs: Iterable[ProcessInfo], roots: set[int]) -> set[int]:
    """Return the roots and every process below them.

    Args:
        procs: The process list.
        roots: The root process ids.

    Returns:
        The roots and all their children, grandchildren and so on.
    """
    children: dict[int, list[int]] = {}
    for proc in procs:
        children.setdefault(proc.ppid, []).append(proc.pid)
    found = set(roots)
    stack = list(roots)
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _family(procs: Iterable[ProcessInfo], pid: int) -> list[int]:
    """Return a process and then its children, which may hold its session file.

    Args:
        procs: The process list.
        pid: The process id.

    Returns:
        ``pid`` first, then every process below it in id order.
    """
    return [pid, *sorted(_descendants(procs, {pid}) - {pid})]


class QuietMode:
    """Stop the CLI processes that the calibrator did not start, and keep them stopped."""

    def __init__(
        self,
        settings: Settings,
        *,
        lister: ProcessLister,
        killer: ProcessKiller,
        clock: Clock,
        own_pid: int | None = None,
        interval: float = WATCHDOG_INTERVAL_SECONDS,
        grace: float = KILL_GRACE_SECONDS,
    ) -> None:
        """Prepare quiet mode; nothing is stopped until :meth:`start`.

        Args:
            settings: Settings that name the CLI executables.
            lister: Lists the machine's processes.
            killer: Sends one signal to one process.
            clock: The current time.
            own_pid: This backend's process id; it and its parents are never stopped.
            interval: Seconds between watchdog passes.
            grace: Seconds between SIGTERM and SIGKILL.
        """
        self._targets = cli_targets(settings)
        self._lister = lister
        self._killer = killer
        self._clock = clock
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._interval = interval
        self._grace = timedelta(seconds=grace)
        self._real: dict[str, str] = {}
        self._signalled: dict[int, datetime] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # A cancel can call stop() before the calibration thread reaches
        # start(); the lock makes that start a no-op instead of a late sweep.
        self._lock = threading.Lock()

    def _realpath(self, path: str) -> str:
        """Resolve a path once and remember it, since the watchdog asks every 250 ms.

        Args:
            path: A path.

        Returns:
            Its real path.
        """
        if path not in self._real:
            self._real[path] = os.path.realpath(path)
        return self._real[path]

    def victims(self, procs: Sequence[ProcessInfo]) -> list[tuple[ProcessInfo, str]]:
        """Pick the CLI processes quiet mode stops.

        Args:
            procs: The process list.

        Returns:
            ``(process, cli id)`` for each CLI process that is not the
            calibrator's, this backend or one of its parents.
        """
        by_pid = {proc.pid: proc for proc in procs}
        spared = _descendants(procs, calibration_state.started_pids())
        spared |= {self._own_pid} | _ancestors(by_pid, self._own_pid)
        found = []
        for proc in procs:
            if proc.pid in spared:
                continue
            cli = match_cli(proc, self._targets, self._realpath)
            if cli is not None:
                found.append((proc, cli))
        return found

    def sweep(self) -> None:
        """Run one pass: SIGTERM new CLI processes, SIGKILL those past the grace period."""
        with calibration_state.spawn_lock:
            self._sweep()

    def _sweep(self) -> None:
        """Run one pass while no calibrator CLI is between its spawn and its note."""
        procs = self._lister()
        alive = {proc.pid for proc in procs}
        for pid in [pid for pid in self._signalled if pid not in alive]:
            del self._signalled[pid]
        now = self._clock()
        for proc, cli in self.victims(procs):
            sent = self._signalled.get(proc.pid)
            if sent is None:
                logger.info("Plan calibration: stopping %s process %s", cli, proc.pid)
                self._killer(proc.pid, signal.SIGTERM)
                self._signalled[proc.pid] = now
            elif now - sent >= self._grace:
                self._killer(proc.pid, signal.SIGKILL)
                self._signalled[proc.pid] = now

    def _watch(self) -> None:
        """Sweep until :meth:`stop`; one failed pass does not end the watchdog."""
        while not self._stop.wait(self._interval):
            try:
                self.sweep()
            except Exception:
                logger.warning("Plan calibration: a watchdog pass failed", exc_info=True)

    def start(self) -> None:
        """Stop the current CLI processes, then start the watchdog thread; after :meth:`stop` do nothing."""
        with self._lock:
            if self._stop.is_set():
                return
            self.sweep()
            self._thread = threading.Thread(target=self._watch, name="plan-calibration-watchdog", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """End the watchdog; already stopped processes stay stopped."""
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)


@dataclass
class _Edge:
    """Track one limit's reading from tick to tick."""

    limit: str
    last: float | None = None
    tick_used: float | None = None
    tick_tokens: int = 0
    rate: float | None = None

    def update(self, used: float, tokens: int) -> None:
        """Fold one reading taken after ``tokens`` calibration tokens.

        Args:
            used: The limit's used percent.
            tokens: The pair's tokens so far.
        """
        if self.rate is not None:
            return
        if self.last is None or used < self.last:
            # A drop is a weekly reset; the count starts again from the next tick.
            self.last, self.tick_used = used, None
            return
        if used > self.last:
            if self.tick_used is None:
                self.tick_used, self.tick_tokens = used, tokens
            elif tokens > self.tick_tokens:
                self.rate = (used - self.tick_used) / (tokens - self.tick_tokens)
            self.last = used


def _once_a_day(rule: ScheduleRule, now: datetime) -> ScheduleRule:
    """Put every single-check change at the rule's own time, so a date holds at most one calibration.

    A calendar click adds or skips a slot at the time the rule had then. A
    later time change would leave that slot beside the repeat's run, and a
    second quiet mode on the same day stops the user's CLI sessions again.

    Args:
        rule: A rule that is not hourly.
        now: Current time; slots before it are dropped.

    Returns:
        The rule with past slots dropped and every slot at ``rule.time``.
    """
    moved = rule.model_copy(
        update={
            "skip": sorted({f"{slot[:10]}T{rule.time}" for slot in rule.skip}),
            "extra": sorted({f"{slot[:10]}T{rule.time}" for slot in rule.extra}),
        }
    )
    return drop_past_slots(moved, now)


def _model_limits(quota: Mapping[str, Any] | None, cli: str, model: str) -> list[str]:
    """Return the limits one model's calls count against.

    Args:
        quota: The CLI's quota document.
        cli: The CLI.
        model: The model slug.

    Returns:
        ``weekly``, then each ``model:<name>`` limit whose name is in the model.
    """
    limits = [WEEKLY_LIMIT]
    for item in (quota or {}).get("models") or []:
        limit = f"{MODEL_LIMIT_PREFIX}{item.get('name', '')}"
        if call_counts({"cli": cli, "limit": limit}, cli, model):
            limits.append(limit)
    return limits


def _batch(call: CliCaller, cli: str, model: str) -> int:
    """Run one batch of calls in parallel, in the calibrator's context.

    Args:
        call: Makes one CLI call and returns its tokens.
        cli: The CLI.
        model: The model slug.

    Returns:
        The batch's total tokens.
    """
    with ThreadPoolExecutor(max_workers=CALLS_IN_FLIGHT, thread_name_prefix="plan-calibration") as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, call, cli, model, _PROMPT.format(nonce=uuid.uuid4().hex))
            for _ in range(CALLS_IN_FLIGHT)
        ]
        return sum(int(future.result()) for future in futures)


def measure_pair(
    cli: str,
    model: str,
    *,
    call: CliCaller,
    read_quotas: QuotaReader,
    clock: Clock,
    cancelled: threading.Event,
) -> tuple[list[dict[str, Any]], bool]:
    """Measure one CLI model's rate on each limit it counts against.

    Args:
        cli: The CLI.
        model: The model slug.
        call: Makes one CLI call and returns its prompt plus completion tokens.
        read_quotas: Reads fresh quotas, past the cache.
        clock: The current time.
        cancelled: Set when the user cancels.

    Returns:
        The measured rates, and ``True`` when every limit got a rate. A pair
        without a start reading, or with :data:`MAX_FAILED_READS` failed
        reads in a row, ends inconclusive.

    Raises:
        CalibrationCancelledError: When ``cancelled`` is set.
    """
    quota = read_quotas().get(cli)
    edges = [_Edge(limit) for limit in _model_limits(quota, cli, model)]
    start_used: dict[str, float] = {}
    for edge in edges:
        reading = limit_reading(quota, edge.limit)
        if reading is None:
            logger.info("Plan calibration: %s %s has no start reading for %s", cli, model, edge.limit)
            return [], False
        start_used[edge.limit] = reading["used_percent"]
        edge.update(reading["used_percent"], 0)
    tokens = 0
    failed_reads = 0
    max_seconds = MAX_PAIR_SECONDS_BY_CLI.get(cli, MAX_PAIR_SECONDS)
    started = last_read = clock()
    while not all(edge.rate is not None for edge in edges):
        if cancelled.is_set():
            raise CalibrationCancelledError
        if tokens >= MAX_PAIR_TOKENS or (clock() - started).total_seconds() >= max_seconds:
            break
        tokens += _batch(call, cli, model)
        if (clock() - last_read).total_seconds() < READ_INTERVAL_SECONDS:
            continue
        quota = read_quotas().get(cli)
        last_read = clock()
        readings = {edge.limit: limit_reading(quota, edge.limit) for edge in edges}
        # A limit that already has its rate may drop out of the output; only an open limit's miss is a failed read.
        missed = any(readings[edge.limit] is None for edge in edges if edge.rate is None)
        failed_reads = failed_reads + 1 if missed else 0
        if failed_reads >= MAX_FAILED_READS:
            break
        for edge in edges:
            reading = readings.get(edge.limit)
            if reading is not None:
                edge.update(reading["used_percent"], tokens)
        if any(
            reading is not None and reading["used_percent"] - start_used[limit] >= MAX_PAIR_RISE_POINTS
            for limit, reading in readings.items()
        ):
            logger.info("Plan calibration: %s %s reached the %s point budget", cli, model, MAX_PAIR_RISE_POINTS)
            break
    measured_at = clock().isoformat()
    rates = [
        {
            "cli": cli,
            "limit": edge.limit,
            "model": model,
            "percent_per_million_tokens": round(edge.rate * 1_000_000, 6),
            "measured_at": measured_at,
        }
        for edge in edges
        if edge.rate is not None
    ]
    if len(rates) < len(edges):
        logger.info("Plan calibration: %s %s ended without every rate after %s tokens", cli, model, tokens)
    return rates, len(rates) == len(edges)


def _dispatch_caller(settings: Settings) -> CliCaller:
    """Build the real CLI call, through the local CLI dispatcher.

    The dispatcher must not fall back to another CLI, or the tokens would
    count against the wrong plan.

    Args:
        settings: Local-mode settings.

    Returns:
        A caller that returns the call's ``total_tokens``.
    """

    def call(cli: str, model: str, prompt: str) -> int:
        """Make one chat call on ``cli`` and return its tokens.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            Prompt plus completion tokens, as the plan-share meter counts them.

        Raises:
            CalibrationCallError: When the CLI does not answer 200.
        """
        # The user's CLI pool (``cli_max_concurrency``, 2 by default) would run
        # only part of each batch at once.
        pinned = settings.model_copy(update={"cli_fallback_order": "", "cli_max_concurrency": CALLS_IN_FLIGHT})
        dispatcher = CliDispatcher(None, cli, model, _CALL_ROLE, pinned)  # type: ignore[arg-type]
        result = dispatcher.dispatch(
            "/chat/completions", {"model": model, "messages": [{"role": "user", "content": prompt}]}
        )
        if result.status != 200:
            raise CalibrationCallError(f"{cli} answered {result.status}")
        usage = json.loads(result.body).get("usage") or {}
        return int(usage.get("total_tokens") or 0)

    return call


def _fresh_quotas(settings: Settings) -> QuotaReader:
    """Build the real quota read, which skips the 30 second cache.

    Args:
        settings: Local-mode settings.

    Returns:
        A reader of ``{cli: quota}``.
    """

    def read() -> Mapping[str, Mapping[str, Any]]:
        """Clear the quota cache and read every CLI's quota.

        Returns:
            ``{cli: quota}``.
        """
        clear_quota_cache()
        return read_cli_quotas(settings)

    return read


def _default_pairs(settings: Settings) -> list[tuple[str, str]]:
    """Return each signed-in CLI with its default model, the one runs use first.

    Args:
        settings: Local-mode settings.

    Returns:
        ``(cli, model slug)`` pairs.
    """
    return [(status.id, next(iter(CLI_MODELS[status.id]))) for status in probe_clis(settings) if status.logged_in]


@dataclass
class CalibrationDeps:
    """The seams of a calibration; tests replace every one."""

    runs: RunControl
    lister: ProcessLister = list_processes
    killer: ProcessKiller = kill_process
    clock: Clock = _utc_now
    call: CliCaller | None = None
    read_quotas: QuotaReader | None = None
    pairs: Callable[[], list[tuple[str, str]]] | None = None
    own_pid: int | None = None
    # Without a finder, the preview shows no session summaries and no chat.
    sessions: CliSessions | None = None


def recover_stale(settings: Settings, clock: Clock = _utc_now) -> bool:
    """Mark a calibration that a restart interrupted as failed, which opens the gate.

    Args:
        settings: Settings with ``local_state_dir``.
        clock: The current time.

    Returns:
        ``True`` when a stale ``running`` state was found.
    """
    path = state_path(settings)
    if path is None:
        return False
    with locked(path):
        state = read_state(path)
        if state.get("status") != RUNNING:
            return False
        state.update(status=FAILED, finished_at=clock().isoformat())
        write_state(path, state)
    logger.warning("Plan calibration: a restart interrupted a calibration; it is marked failed")
    return True


def _merge_rates(old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Replace old rates with new ones of the same CLI, limit and model.

    Args:
        old: The saved rates.
        new: The rates this calibration measured.

    Returns:
        The merged rates; a pair without a new rate keeps its old one.
    """
    keys = {(rate["cli"], rate["limit"], rate["model"]) for rate in new}
    kept = [dict(rate) for rate in old if (rate.get("cli"), rate.get("limit"), rate.get("model")) not in keys]
    return kept + [dict(rate) for rate in new]


class PlanCalibrator:
    """Run one calibration at a time and keep its state file."""

    def __init__(self, settings: Settings, deps: CalibrationDeps) -> None:
        """Bind the calibrator to its settings and seams.

        Args:
            settings: Local-mode settings with ``local_state_dir``.
            deps: The run control, process, clock, call and quota seams.
        """
        self._settings = settings
        self._deps = deps
        self._call = deps.call or _dispatch_caller(settings)
        self._read_quotas = deps.read_quotas or _fresh_quotas(settings)
        self._pairs = deps.pairs or (lambda: _default_pairs(settings))
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._quiet: QuietMode | None = None
        self._thread: threading.Thread | None = None

    def _path(self) -> Path:
        """Return the state file path.

        Returns:
            The path.

        Raises:
            ValueError: When ``local_state_dir`` is unset.
        """
        path = state_path(self._settings)
        if path is None:
            raise ValueError("local_state_dir is not set")
        return path

    def _quiet_mode(self) -> QuietMode:
        """Build quiet mode with the injected seams.

        Returns:
            A quiet mode that has not started.
        """
        return QuietMode(
            self._settings,
            lister=self._deps.lister,
            killer=self._deps.killer,
            clock=self._deps.clock,
            own_pid=self._deps.own_pid,
        )

    def would_stop(self) -> list[dict[str, Any]]:
        """Preview what quiet mode stops if a calibration starts now.

        Returns:
            ``{kind, label, pid, session}`` for each active run, then each CLI
            process. ``session`` is the CLI chat's summary, or ``None``.
        """
        items: list[dict[str, Any]] = [
            {"kind": "skynet_run", "label": run["label"], "pid": None, "session": None}
            for run in self._deps.runs.list_active()
        ]
        procs = self._deps.lister()
        sessions = self._deps.sessions
        for proc, cli in self._user_stops(procs):
            summary = sessions.summary(cli, _family(procs, proc.pid)) if sessions is not None else None
            items.append({"kind": "cli_process", "label": cli, "pid": proc.pid, "session": summary})
        if sessions is not None:
            # Each scan holds up to MAX_CHAT_MESSAGES messages; keep only the live sessions' scans.
            sessions.retain(item["session"]["path"] for item in items if item["session"] is not None)
        return items

    def _user_stops(self, procs: Sequence[ProcessInfo]) -> list[tuple[ProcessInfo, str]]:
        """List the user's CLI processes that quiet mode would stop.

        This backend's own CLI children are quota probes or the active runs'
        calls, not user sessions: the preview and the chat routes leave them
        out, and the sweep still stops them.

        Args:
            procs: The current process list.

        Returns:
            ``(process, cli)`` for each stop that is not this backend's own child.
        """
        own_pid = os.getpid() if self._deps.own_pid is None else self._deps.own_pid
        own = _descendants(procs, {own_pid})
        return [(proc, cli) for proc, cli in self._quiet_mode().victims(procs) if proc.pid not in own]

    def session_chat(self, pid: int) -> dict[str, Any] | None:
        """Read the full chat of one CLI process that quiet mode would stop.

        The pid must be in the current preview, so a client can read only
        the chat of a session that a start would stop.

        Args:
            pid: The CLI process id from :meth:`would_stop`.

        Returns:
            The chat from :meth:`CliSessions.chat`, or ``None`` when the pid
            is not a stop, has no chat file or no finder is set.
        """
        sessions = self._deps.sessions
        if sessions is None:
            return None
        procs = self._deps.lister()
        for proc, cli in self._user_stops(procs):
            if proc.pid == pid:
                return sessions.chat(cli, _family(procs, pid))
        return None

    def claude_session_id(self, pid: int) -> str | None:
        """Find the Claude session id of one CLI process that quiet mode would stop.

        Args:
            pid: The CLI process id from :meth:`would_stop`.

        Returns:
            The session id, or ``None`` when the pid is not a Claude stop,
            has no session or no finder is set.
        """
        sessions = self._deps.sessions
        if sessions is None:
            return None
        procs = self._deps.lister()
        for proc, cli in self._user_stops(procs):
            if proc.pid == pid and cli == CLAUDE:
                session = sessions.locate(cli, _family(procs, pid))
                return session.session_id if session is not None else None
        return None

    def status(self) -> dict[str, Any]:
        """Build the status view.

        Returns:
            The ``GET /local/plan-calibration`` document.
        """
        state = read_state(self._path())
        return {
            "status": state.get("status") or IDLE,
            "started_at": state.get("started_at"),
            "finished_at": state.get("finished_at"),
            "schedule": None if (rule := schedule_rule(state)) is None else rule.model_dump(),
            "next_run_at": state.get("next_run_at"),
            "rates": list(state.get("rates") or []),
            "would_stop": self.would_stop(),
        }

    def start(self) -> None:
        """Close the gate and start a calibration in a background thread.

        Raises:
            CalibrationBusyError: When a calibration already runs.
        """
        path = self._path()
        now = self._deps.clock()
        run_id = uuid.uuid4().hex
        with self._lock:
            # A cancel opens the state at once, but its thread can still hold
            # quiet mode and a CLI call; a new start would run beside it.
            if self._thread is not None and self._thread.is_alive():
                raise CalibrationBusyError
            with locked(path):
                state = read_state(path)
                if state.get("status") == RUNNING:
                    raise CalibrationBusyError
                state.update(status=RUNNING, run_id=run_id, started_at=now.isoformat(), finished_at=None)
                if schedule_rule(state) is not None:
                    state["next_run_at"] = next_run_at(state, now)
                write_state(path, state)
            self._cancel = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(run_id, self._cancel), name="plan-calibration", daemon=True
            )
            self._thread.start()

    def cancel(self) -> None:
        """Stop the calibration now and open the gate; calls in flight end on their own."""
        with self._lock:
            self._cancel.set()
            quiet, self._quiet = self._quiet, None
        if quiet is not None:
            quiet.stop()
        path = self._path()
        with locked(path):
            state = read_state(path)
            if state.get("status") == RUNNING:
                state.update(status=IDLE, finished_at=self._deps.clock().isoformat())
                write_state(path, state)

    def set_schedule(self, rule: ScheduleRule | None) -> None:
        """Store the repeat rule; the first scheduled run is the rule's next time after now.

        Args:
            rule: The same rule a scheduled optimization rerun uses, or ``None`` to stop repeating.
        """
        path = self._path()
        now = self._deps.clock()
        with locked(path):
            state = read_state(path)
            state.pop("interval_days", None)
            state["schedule"] = None if rule is None else _once_a_day(rule, now).model_dump()
            state["schedule_set_at"] = now.isoformat()
            state["next_run_at"] = next_run_at(state, now)
            write_state(path, state)

    def stop(self) -> None:
        """Release quiet mode at shutdown when this process runs a calibration."""
        thread = self._thread
        if thread is not None and thread.is_alive():
            self.cancel()

    def join(self, timeout: float | None = None) -> None:
        """Wait for the calibration thread; for tests and shutdown.

        Args:
            timeout: Seconds to wait, or ``None`` to wait until it ends.
        """
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _finish(self, run_id: str, status: str, rates: Sequence[Mapping[str, Any]]) -> None:
        """Write the final status, unless a cancel or a newer calibration owns the state.

        Args:
            run_id: This calibration's id.
            status: ``done``, ``inconclusive`` or ``failed``.
            rates: The rates this calibration measured.
        """
        path = self._path()
        with locked(path):
            state = read_state(path)
            if state.get("status") != RUNNING or state.get("run_id") != run_id:
                return
            state.update(
                status=status,
                finished_at=self._deps.clock().isoformat(),
                rates=_merge_rates(state.get("rates") or [], rates),
            )
            write_state(path, state)

    def _cancel_runs(self, cancelled: threading.Event) -> None:
        """Cancel every active Skynet run; one failed cancel does not stop the others.

        Args:
            cancelled: Set when the user cancels the calibration.

        Raises:
            CalibrationCancelledError: The user cancelled, so the remaining runs are theirs to keep.
        """
        for run in self._deps.runs.list_active():
            if cancelled.is_set():
                raise CalibrationCancelledError
            try:
                self._deps.runs.cancel(run["id"])
            except Exception:
                logger.warning("Plan calibration: could not cancel run %s", run["id"], exc_info=True)

    def _run(self, run_id: str, cancelled: threading.Event) -> None:
        """Run quiet mode and the measurements, then release quiet mode in every case.

        Args:
            run_id: This calibration's id.
            cancelled: Set when the user cancels.
        """
        status, rates = FAILED, []
        try:
            with calibrator_bypass():
                # With nothing to measure, quiet mode would stop the user's
                # sessions and cancel runs for no rate.
                pairs = self._pairs()
                if not pairs:
                    raise CalibrationCallError("no signed-in CLI to calibrate")
                # The CLI probe takes seconds; a cancel in that time must
                # leave every run alone.
                if cancelled.is_set():
                    raise CalibrationCancelledError
                self._cancel_runs(cancelled)
                quiet = self._quiet_mode()
                with self._lock:
                    if cancelled.is_set():
                        raise CalibrationCancelledError
                    self._quiet = quiet
                try:
                    quiet.start()
                    conclusive = True
                    for cli, model in pairs:
                        # A pair can end normally after a cancel; a run listed
                        # now is the user's, started after that cancel.
                        if cancelled.is_set():
                            raise CalibrationCancelledError
                        # A submit can pass the gate just before it closes and
                        # create its run after the first list.
                        self._cancel_runs(cancelled)
                        found, complete = measure_pair(
                            cli,
                            model,
                            call=self._call,
                            read_quotas=self._read_quotas,
                            clock=self._deps.clock,
                            cancelled=cancelled,
                        )
                        rates += found
                        conclusive = conclusive and complete
                    status = DONE if conclusive else INCONCLUSIVE
                finally:
                    quiet.stop()
                    with self._lock:
                        if self._quiet is quiet:
                            self._quiet = None
        except CalibrationCancelledError:
            return
        except Exception:
            logger.exception("Plan calibration failed")
            status = FAILED
        finally:
            calibration_state.forget_started()
        self._finish(run_id, status, rates)


class CalibrationScheduler:
    """Start a calibration when the stored schedule falls due."""

    def __init__(
        self,
        settings: Settings,
        calibrator: PlanCalibrator,
        *,
        clock: Clock = _utc_now,
        poll: float = SCHEDULER_POLL_SECONDS,
    ) -> None:
        """Bind the scheduler; it does nothing until :meth:`start`.

        Args:
            settings: Settings with ``local_state_dir``.
            calibrator: The calibrator to start.
            clock: The current time.
            poll: Seconds between checks.
        """
        self._settings = settings
        self._calibrator = calibrator
        self._clock = clock
        self._poll = poll
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> bool:
        """Start a calibration when ``next_run_at`` has passed.

        Setting the schedule is the user's consent in advance, so no prompt
        comes before a scheduled calibration.

        Returns:
            ``True`` when this check started a calibration.
        """
        path = state_path(self._settings)
        if path is None:
            return False
        state = read_state(path)
        due = state.get("next_run_at")
        if schedule_rule(state) is None or not isinstance(due, str) or state.get("status") == RUNNING:
            return False
        now = self._clock()
        try:
            if datetime.fromisoformat(due) > now:
                return False
            finished = state.get("finished_at")
            overdue = isinstance(finished, str) and datetime.fromisoformat(due) <= datetime.fromisoformat(finished)
        except (TypeError, ValueError):
            return False
        if overdue:
            # The slot passed while a calibration ran; it counts as that run, so only the next slot moves on.
            with locked(path):
                state = read_state(path)
                state["next_run_at"] = next_run_at(state, now)
                write_state(path, state)
            return False
        try:
            self._calibrator.start()
        except CalibrationBusyError:
            return False
        logger.info("Plan calibration: the scheduled calibration started")
        return True

    def _loop(self) -> None:
        """Check the schedule until :meth:`stop`."""
        while not self._stop.wait(self._poll):
            try:
                self.tick()
            except Exception:
                logger.warning("Plan calibration: a schedule check failed", exc_info=True)

    def start(self) -> None:
        """Start the scheduler thread."""
        self._thread = threading.Thread(target=self._loop, name="plan-calibration-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the scheduler thread."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
