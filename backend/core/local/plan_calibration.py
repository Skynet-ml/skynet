"""Measure what one CLI token costs in plan percent, before runs use plan shares.

The plan-share meter (:mod:`core.local.plan_share`) learns a run's rate from
the plan's used percent, which every session on the account raises. A
calibration measures the rate on a quiet machine instead:

1. Quiet mode cancels Skynet's active runs, stops the claude and codex CLI
   processes that the calibrator did not start, and keeps a watchdog on
   them. The run submit, the CLI dispatcher and the host agent refuse new
   work with ``calibration.in_progress`` (:mod:`core.local.calibration_state`).
2. For each signed-in CLI's default model, the calibrator makes real CLI
   calls through the CLI dispatcher (SKY-1140):

       plan percent = model scale * sum(kind ratio * tokens of that kind)

   The kinds are input, cache read, cache write and output (thinking counts
   as output). The ratios belong to the CLI, with output = 1; the scale
   belongs to the model. One output-heavy and one cache-heavy probe give two
   token mixes, and least squares fits the ratios and scales.

   Each tick of a reading is an edge: the true value crossed it inside a
   known token span. Two edges give the rise exactly and the tokens up to
   the two spans' widths, so the calibrator uses large batches while the
   next tick is far and single tiny calls near it. A probe ends when its
   edges bound the rate's error under :data:`TARGET_ERROR`, or the model's
   point cap (:data:`MAX_MODEL_RISE_POINTS`) or a nearly full 5-hour limit
   (:data:`MAX_FIVE_HOUR_PERCENT`) stops it with a wider bound.
   Readings come inline with each call (SKY-1139); a limit without an
   inline reading reads the quota endpoint at most once every
   :data:`READ_INTERVAL_SECONDS`.
3. Quiet mode ends on finish, cancel and failure. A ``running`` state that a
   restart finds becomes ``failed``, so the gate never stays closed.

Each measured rate is saved with its CLI, limit, model, error bound and
points spent; the ratios are saved per CLI. A new plan share starts with the
saved rate and ratios (:func:`core.local.calibration_state.seeded_calibration`).
A rate saved before SKY-1140 counts every token the same until its model is
calibrated again.

The process listing, the process killer, the clock, the CLI call and the
quota read are injectable. Tests must use fakes for all of them: a real quiet
mode stops every claude and codex CLI session on the machine.
"""

from __future__ import annotations

import contextvars
import ctypes
import json
import logging
import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import numpy as np

from ..billing.cli_dispatch import CliDispatcher
from ..config import Settings
from ..worker.continuous_schedule import ScheduleRule, drop_past_slots, next_runs
from . import calibration_state
from .calibration_state import (
    KINDS_METHOD,
    PRIOR_RATIOS,
    RUNNING,
    bounded_resets_at,
    calibrator_bypass,
    locked,
    read_state,
    state_path,
    write_state,
)
from .cli_catalog import CLI_MODELS
from .cli_probe import CLI_IDS, cli_binary, probe_clis
from .cli_quota import clear_quota_cache, read_cli_quotas
from .cli_sessions import CLAUDE, CliSessions
from .plan_share import KINDS, MODEL_LIMIT_PREFIX, WEEKLY_LIMIT, call_counts, limit_reading, usage_kinds

logger = logging.getLogger(__name__)

IDLE = "idle"
DONE = "done"
INCONCLUSIVE = "inconclusive"
FAILED = "failed"

# One pair may spend at most this many output-equivalent tokens, weighted by
# the CLI's prior kind ratios: a cheap cache read counts as the small part of
# a token it costs, so the cache probe does not run out of tokens first. Two
# ticks of an integer percent reading cost up to 2 % of a weekly limit; 8M
# covers that on the plans seen so far without letting one pair drain a plan.
MAX_PAIR_TOKENS = 8_000_000
# One pair may run at most this long. On 2026-12-04 two calls in flight spent
# about 0.4M tokens an hour on Codex and 0.7M on Claude, so the time bound
# usually ends a slow pair first.
MAX_PAIR_SECONDS = 45 * 60
# Codex Pro moved its whole-percent weekly reading about 1 point per 1.4M
# tokens on 2026-12-04, so two ticks need about two hours at 1.4M tokens an
# hour. The point cap (:data:`MAX_MODEL_RISE_POINTS`) still caps what the pair spends.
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
# A model stops once any limit it counts against reads this many points above
# its start reading, so one model spends at most this much of a plan (SKY-1140).
MAX_MODEL_RISE_POINTS = 2.0
# A model also stops once the 5-hour limit reads this many percent, so the
# calibration never locks the user out of the CLI for the rest of the window.
MAX_FIVE_HOUR_PERCENT = 90.0
# A probe ends once its weekly edges bound the rate's error to this fraction.
TARGET_ERROR = 0.01
# The smallest step of each CLI's reading: Codex shows whole percents.
READING_STEP = {"codex": 1.0}
DEFAULT_READING_STEP = 0.01
# The points between a probe's two precise edges. A long chain makes the edge
# widths a small part of the tokens between them; Codex cannot see less than 1.
CHAIN_POINTS = {"codex": 1.0}
DEFAULT_CHAIN_POINTS = 0.25
# How strongly the fit pulls each ratio toward its prior: a change of 1/5 of
# the prior costs as much as one edge off by its error. The probes carry few
# input tokens, so a weaker pull lets the input ratio wander.
_RATIO_PULL = 5.0
# The inline plan reading's windows (SKY-1139). No share meters the
# five-hour limit; it helps the kind fit and stops a model near its end.
FIVE_HOUR_LIMIT = "5h"
_INLINE_LIMITS = {"seven_day": WEEKLY_LIMIT, "five_hour": FIVE_HOUR_LIMIT}
WATCHDOG_INTERVAL_SECONDS = 0.25
KILL_GRACE_SECONDS = 5.0
SCHEDULER_POLL_SECONDS = 60.0
_CALL_ROLE = "agent"
_PROMPT = (
    "Calibration request {nonce}. Write 300 numbered, distinct sentences about "
    "everyday objects. Do not use tools. Do not stop early."
)
# The same long context in every call, so most of its tokens are cache reads.
_CACHE_PROMPT = (
    "Calibration context: "
    + " ".join(f"note {i} of the fixed context." for i in range(4000))
    + "\nCalibration request {nonce}. Reply with the single word OK."
)
_TINY_PROMPT = "Calibration check {nonce}. Reply with the single word OK."
_PROMPTS = {"output": _PROMPT, "cache": _CACHE_PROMPT, "tiny": _TINY_PROMPT}
# One output-heavy and one cache-heavy probe give the fit two token mixes.
_PROBES = ("output", "cache")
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
CliCaller = Callable[[str, str, str], Mapping[str, Any]]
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


@dataclass(frozen=True)
class _Edge:
    """One crossing: the plan's true used percent passed ``value`` inside a known token span.

    ``position`` is the middle of the span and ``half`` its half width, both
    as cumulative token counts of each kind (:data:`KINDS` order).
    """

    value: float
    position: np.ndarray
    half: np.ndarray


class _LimitTrack:
    """Turn one limit's readings into edges, split at weekly resets."""

    def __init__(self, step: float, start: float | None = None) -> None:
        """Start a track with no reading.

        Args:
            step: The smallest change the limit's reading shows.
            start: The limit's reading before the first call, which the rise counts from.
        """
        self.step = step
        self._start = start
        # Inline and endpoint readings round differently, so one limit uses
        # one source: the first that gives it a reading.
        self.source: str | None = None
        self.segments: list[list[_Edge]] = [[]]
        self.resets_at: int | None = None
        self._prev: tuple[float, np.ndarray, np.ndarray] | None = None
        self._first = 0.0
        self._past_rise = 0.0

    @property
    def last_used(self) -> float | None:
        """Return the newest reading's used percent, or ``None`` before any reading."""
        return None if self._prev is None else self._prev[0]

    @property
    def last_high(self) -> np.ndarray:
        """Return the cumulative kind tokens by which the newest reading was surely taken."""
        return np.zeros(len(KINDS)) if self._prev is None else self._prev[2]

    def rise(self) -> float:
        """Return how far the reading rose since the track's first reading, across resets.

        Returns:
            The rise in percent points.
        """
        return 0.0 if self._prev is None else self._past_rise + self._prev[0] - self._first

    def switch(self, source: str) -> None:
        """Take later readings from another source, in a new segment so the two roundings never pair.

        The rise stays continuous: the first reading of the new source counts
        from the last reading of the old one, or from itself when lower.

        Args:
            source: ``inline`` or ``endpoint``.
        """
        if self._prev is not None and source != self.source:
            self._past_rise += self._prev[0] - self._first
            self._start = self._prev[0]
            self._prev = None
            self.segments.append([])
        self.source = source

    def observe(self, used: float, resets_at: int | None, low: np.ndarray, high: np.ndarray, source: str) -> None:
        """Fold one reading taken somewhere between two cumulative token counts.

        Args:
            used: The reading's used percent, a floor of the true value.
            resets_at: The window's reset time in Unix seconds, or ``None``.
            low: The cumulative kind tokens before the reading could be taken.
            high: The cumulative kind tokens after it was surely taken.
            source: ``inline`` or ``endpoint``.
        """
        if self.source is None:
            self.source = source
        elif source != self.source:
            return
        if self._prev is None:
            first = used if self._start is None else min(self._start, used)
            self._prev, self._first, self.resets_at = (used, low, high), first, resets_at
            return
        last, last_low, _ = self._prev
        moved = resets_at is not None and self.resets_at is not None and abs(resets_at - self.resets_at) >= 3600
        if last - used > 1.5 * self.step or moved:
            self._past_rise += last - self._first
            self.segments.append([])
            self._prev, self._first, self.resets_at = (used, low, high), used, resets_at
            return
        if self.resets_at is None:
            self.resets_at = resets_at
        if used > last:
            # The true value was below ``used`` when the last lower reading
            # could have been taken, and reached it before this one was.
            self.segments[-1].append(_Edge(used, (last_low + high) / 2, (high - last_low) / 2))
            self._prev = (used, low, high)
        elif used == last:
            self._prev = (used, low, high)
        # A small drop is a lagging reading; it moves nothing.


def _ratio_vector(ratios: Mapping[str, float]) -> np.ndarray:
    """Turn kind ratios into a vector in :data:`KINDS` order.

    Args:
        ratios: ``{kind: ratio}``; a missing kind weighs 1, like output.

    Returns:
        The ratios as a vector.
    """
    return np.array([float(ratios.get(kind, 1.0)) for kind in KINDS])


def _kind_vector(usage: Mapping[str, Any]) -> np.ndarray:
    """Turn a call's usage body into its token counts in :data:`KINDS` order.

    Args:
        usage: The call's usage body.

    Returns:
        The counts as a vector.
    """
    kinds = usage_kinds(usage)
    return np.array([float(kinds[kind]) for kind in KINDS])


def _best_pair(segments: Sequence[Sequence[_Edge]], weights: np.ndarray) -> tuple[float, float] | None:
    """Find the pair of edges whose rate has the smallest relative error bound.

    Between two edges of one segment the rise is known exactly, and the
    tokens are known up to the two edges' half widths, so the bound is
    ``(half_i + half_j) / tokens between``.

    Args:
        segments: Edge lists that a weekly reset separates; a pair never crosses one.
        weights: The kind ratios as a vector.

    Returns:
        ``(percent points per weighted token, error bound)``, or ``None``
        without two edges in one segment.
    """
    best: tuple[float, float] | None = None
    for edges in segments:
        if len(edges) < 2:
            continue
        values = np.array([edge.value for edge in edges])
        positions = np.array([edge.position @ weights for edge in edges])
        halves = np.array([edge.half @ weights for edge in edges])
        spans = positions[None, :] - positions[:, None]
        usable = np.triu(spans > 0, k=1)
        if not usable.any():
            continue
        bounds = np.full(spans.shape, np.inf)
        bounds[usable] = (halves[:, None] + halves[None, :])[usable] / spans[usable]
        i, j = np.unravel_index(int(np.argmin(bounds)), bounds.shape)
        if best is None or bounds[i, j] < best[1]:
            best = ((values[j] - values[i]) / spans[i, j], float(bounds[i, j]))
    return best


def fit_kind_ratios(
    edges: Sequence[tuple[Any, Any, _Edge]],
    prior: Mapping[str, float],
    iterations: int = 30,
) -> dict[str, float]:
    """Fit one CLI's kind ratios and a scale per group by weighted least squares.

    Each edge says ``value = start[segment] + scale[group] * (ratios . position)``,
    with the position known up to ``ratios . half``. Edges, not the spans
    between them, are the rows: two spans that share an edge share its error,
    and a least squares over them would count it twice. Each step solves the
    scales and starts exactly for the current ratios, then takes one
    Gauss-Newton step in every parameter and keeps the ratio part. Output
    stays 1. A pull toward the prior, in relative terms, keeps a ratio that
    the edges cannot see near its prior value.

    Args:
        edges: ``(group key, segment key, edge)``; a group is one model and
            limit, a segment one reset window of it.
        prior: The ratios to start from and pull toward.
        iterations: The most Gauss-Newton steps.

    Returns:
        The fitted ``{kind: ratio}``.
    """
    ratios = _ratio_vector(prior)
    pulled = ratios[:3].copy()
    counts = Counter(str(segment) for _, segment, _ in edges)
    rows = [(str(group), str(segment), edge) for group, segment, edge in edges if counts[str(segment)] >= 2]
    if not rows:
        return {kind: float(value) for kind, value in zip(KINDS, ratios, strict=True)}
    groups = sorted({group for group, _, _ in rows})
    segments = sorted({segment for _, segment, _ in rows})
    group = np.array([groups.index(row[0]) for row in rows])
    segment = np.array([segments.index(row[1]) for row in rows])
    owner = np.zeros(len(segments), dtype=int)
    owner[segment] = group
    value = np.array([row[2].value for row in rows])
    position = np.array([row[2].position for row in rows])
    half = np.array([row[2].half for row in rows])
    pull = _RATIO_PULL / np.maximum(pulled, 1e-6)
    for _ in range(iterations):
        x = position @ ratios
        # The floor keeps an edge read at an exact token count from taking all the weight.
        tokens_error = half @ ratios + 1e-4 * x
        w = 1.0 / tokens_error**2
        x_mean = np.bincount(segment, w * x) / np.bincount(segment, w)
        v_mean = np.bincount(segment, w * value) / np.bincount(segment, w)
        dx, dv = x - x_mean[segment], value - v_mean[segment]
        top = np.bincount(group, w * dx * dv, minlength=len(groups))
        bottom = np.bincount(group, w * dx * dx, minlength=len(groups))
        if np.any(bottom <= 0) or np.any(top <= 0):
            break
        scales = top / bottom
        starts = v_mean - scales[owner] * x_mean
        sigma = scales[group] * tokens_error
        residual = (value - starts[segment] - scales[group] * x) / sigma
        jacobian = np.hstack(
            [
                np.eye(len(segments))[segment] / sigma[:, None],
                np.eye(len(groups))[group] * (x / sigma)[:, None],
                position[:, :3] * (scales[group] / sigma)[:, None],
            ]
        )
        prior_rows = np.hstack([np.zeros((3, len(segments) + len(groups))), np.diag(pull)])
        step = np.linalg.lstsq(
            np.vstack([jacobian, prior_rows]),
            np.concatenate([residual, pull * (pulled - ratios[:3])]),
            rcond=None,
        )[0][-3:]
        # No kind costs more than output: a ratio above 1 is edge noise.
        ratios = np.append(np.clip(ratios[:3] + step, 0.0, 1.0), 1.0)
        if np.all(np.abs(step) <= 1e-6 * np.maximum(ratios[:3], 1e-3)):
            break
    return {kind: float(value) for kind, value in zip(KINDS, ratios, strict=True)}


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


def _calls(call: CliCaller, cli: str, model: str, prompt: str, count: int) -> list[Mapping[str, Any]]:
    """Run ``count`` calls in parallel, in the calibrator's context.

    Args:
        call: Makes one CLI call and returns its usage body.
        cli: The CLI.
        model: The model slug.
        prompt: The prompt name, a key of :data:`_PROMPTS`.
        count: The number of calls.

    Returns:
        Each call's usage body.
    """
    if count == 1:
        return [call(cli, model, _PROMPTS[prompt].format(nonce=uuid.uuid4().hex))]
    with ThreadPoolExecutor(max_workers=count, thread_name_prefix="plan-calibration") as pool:
        futures = [
            pool.submit(
                contextvars.copy_context().run, call, cli, model, _PROMPTS[prompt].format(nonce=uuid.uuid4().hex)
            )
            for _ in range(count)
        ]
        return [future.result() for future in futures]


def _epoch(value: Any) -> float | None:
    """Read a reset time as Unix seconds.

    Args:
        value: Unix seconds, or an ISO time as the quota endpoint gives it.

    Returns:
        The seconds, or ``None`` for a missing or bad value.
    """
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _inline_readings(usages: Sequence[Mapping[str, Any]], now: float) -> dict[str, tuple[float, int | None]]:
    """Take the highest reading of each limit that the calls reported inline (SKY-1139).

    Args:
        usages: The calls' usage bodies.
        now: The current time in Unix seconds, for the reset time bound.

    Returns:
        ``{limit: (used percent, reset time)}``.
    """
    found: dict[str, tuple[float, int | None]] = {}
    for usage in usages:
        reading = usage.get("plan_reading")
        if not isinstance(reading, Mapping):
            continue
        for key, limit in _INLINE_LIMITS.items():
            item = reading.get(key)
            used = item.get("used_percent") if isinstance(item, Mapping) else None
            if isinstance(used, bool) or not isinstance(used, int | float):
                continue
            if limit not in found or used > found[limit][0]:
                found[limit] = (float(used), bounded_resets_at(_epoch(item.get("resets_at")), now))
    return found


def _estimated_rate(track: _LimitTrack, weights: np.ndarray, cum: np.ndarray, prior_rate: float | None) -> float | None:
    """Estimate the weekly limit's percent points per weighted token, for the call size.

    Args:
        track: The weekly track.
        weights: The kind ratios as a vector.
        cum: The model's cumulative kind tokens.
        prior_rate: The saved rate of this model, or ``None``.

    Returns:
        The rate, or ``None`` with nothing to go on.
    """
    found = _best_pair([track.segments[-1]], weights)
    if found is not None and found[0] > 0:
        return found[0]
    if prior_rate:
        return prior_rate
    spent = float(cum @ weights)
    return track.rise() / spent if track.rise() > 0 and spent > 0 else None


def _next_size(
    track: _LimitTrack,
    probe_edges: Sequence[_Edge],
    *,
    weights: np.ndarray,
    cum: np.ndarray,
    chain: float,
    call_weight: float | None,
    prior_rate: float | None,
) -> str:
    """Pick the next call size: a batch while the needed tick is far, smaller calls near it.

    A probe needs two precise edges ``chain`` points apart. An edge is
    precise when its half width is at most half the target error of the
    chain's tokens. Before the first precise edge the needed tick is the next
    one; after it, the next multiple of ``chain`` above it.

    Args:
        track: The weekly track.
        probe_edges: The current probe's edges in the current segment.
        weights: The kind ratios as a vector.
        cum: The model's cumulative kind tokens.
        chain: The points between a probe's two precise edges.
        call_weight: The weighted tokens of one probe call, or ``None`` before one ran.
        prior_rate: The saved rate of this model, or ``None``.

    Returns:
        ``batch``, ``single`` (one probe call) or ``tiny`` (one tiny call).
    """
    edges = track.segments[-1]
    rate = _estimated_rate(track, weights, cum, prior_rate)
    last_used = track.last_used
    if call_weight is None or not edges or rate is None or rate <= 0 or last_used is None:
        return "batch"
    precise = [edge for edge in probe_edges if edge.half @ weights <= TARGET_ERROR / 2 * chain / rate]
    if precise:
        start = min(precise, key=lambda edge: float(edge.half @ weights))
        need = start.value + (math.floor((last_used - start.value) / chain + 1e-9) + 1) * chain
    else:
        need = last_used + track.step
    # The true value now lies both in the newest reading's step and where
    # the last edge's span puts it; the middle of the overlap is the estimate.
    since_reading = rate * float((cum - track.last_high) @ weights)
    last = edges[-1]
    after_edge = float((cum - last.position) @ weights)
    low = max(last_used + since_reading, last.value + rate * (after_edge - float(last.half @ weights)))
    high = min(last_used + track.step, last.value + rate * (after_edge + float(last.half @ weights))) + since_reading
    if low > high:
        # The tick is late, so the rate is too high to place it; probe calls
        # keep the next edge narrow without a long run of tiny calls.
        return "single"
    remaining = (need - (low + high) / 2) / rate
    if remaining < call_weight:
        return "tiny"
    return "single" if remaining < CALLS_IN_FLIGHT * call_weight else "batch"


@dataclass
class _Measured:
    """What one model's measurement saw: its limits' tracks, and how precise its probes got.

    ``probe_bound`` is the largest weekly error bound of the two probes, 1
    for a probe without two edges. A probe that did not reach the target
    leaves the kind ratios unsure, so every rate of the model keeps at least
    this bound.
    """

    model: str
    limits: list[str]
    tracks: dict[str, _LimitTrack]
    measured_at: str
    probe_bound: float


def measure_model(
    cli: str,
    model: str,
    *,
    call: CliCaller,
    read_quotas: QuotaReader,
    clock: Clock,
    cancelled: threading.Event,
    ratios: Mapping[str, float],
    prior_rate: float | None = None,
) -> _Measured | None:
    """Run one model's output-heavy and cache-heavy probes and track every limit's edges.

    Each call's inline plan reading (SKY-1139) feeds the weekly and 5-hour
    tracks. A limit without an inline reading, such as a model limit, reads
    the quota endpoint at most once every :data:`READ_INTERVAL_SECONDS`. A
    probe ends when its weekly edges give a rate within :data:`TARGET_ERROR`.
    The model ends early at the point cap, at the token or time bound, or
    when the 5-hour limit reads :data:`MAX_FIVE_HOUR_PERCENT`.

    Args:
        cli: The CLI.
        model: The model slug.
        call: Makes one CLI call and returns its usage body.
        read_quotas: Reads fresh quotas, past the cache.
        clock: The current time.
        cancelled: Set when the user cancels.
        ratios: The CLI's fixed prior kind ratios, which size the calls.
        prior_rate: The model's saved rate, which sizes the calls before two edges.

    Returns:
        The tracks, or ``None`` without a start reading; then nothing is spent.

    Raises:
        CalibrationCancelledError: When ``cancelled`` is set.
    """
    quota = read_quotas().get(cli)
    if limit_reading(quota, WEEKLY_LIMIT) is None:
        logger.info("Plan calibration: %s %s has no start reading", cli, model)
        return None
    limits = _model_limits(quota, cli, model)
    step = READING_STEP.get(cli, DEFAULT_READING_STEP)
    chain = CHAIN_POINTS.get(cli, DEFAULT_CHAIN_POINTS)
    tracks = {}
    for limit in limits:
        reading = limit_reading(quota, limit)
        tracks[limit] = _LimitTrack(step, None if reading is None else reading["used_percent"])
    weekly = tracks[WEEKLY_LIMIT]
    weights = _ratio_vector(ratios)
    prior_weights = _ratio_vector(PRIOR_RATIOS.get(cli, ratios))
    cum = np.zeros(len(KINDS))
    call_weights: dict[str, float] = {}
    failed_reads = 0
    heard: dict[str, datetime] = {}
    max_seconds = MAX_PAIR_SECONDS_BY_CLI.get(cli, MAX_PAIR_SECONDS)
    started = last_read = clock()
    probes = list(_PROBES)
    probe_bounds: list[float] = []
    # A probe's edges start at the previous probe's last edge, in the same
    # segment: the pair from it spans only the new probe's calls, and sharing
    # it saves one chain of points per model.
    probe_from = (0, 0)

    def probe_edges() -> list[_Edge]:
        """Return the current probe's edges in the current segment."""
        segment, first = probe_from
        return weekly.segments[-1][first:] if segment == len(weekly.segments) - 1 else weekly.segments[-1]

    while probes:
        if cancelled.is_set():
            raise CalibrationCancelledError
        if cum @ prior_weights >= MAX_PAIR_TOKENS or (clock() - started).total_seconds() >= max_seconds:
            break
        if any(tracks[limit].rise() >= MAX_MODEL_RISE_POINTS for limit in limits):
            logger.info("Plan calibration: %s %s reached the %s point cap", cli, model, MAX_MODEL_RISE_POINTS)
            break
        five_hour = tracks.get(FIVE_HOUR_LIMIT)
        if five_hour is not None and (five_hour.last_used or 0.0) >= MAX_FIVE_HOUR_PERCENT:
            logger.info("Plan calibration: %s %s reached %s%% of the 5-hour limit", cli, model, MAX_FIVE_HOUR_PERCENT)
            break
        size = _next_size(
            weekly,
            probe_edges(),
            weights=weights,
            cum=cum,
            chain=chain,
            call_weight=call_weights.get(probes[0]),
            prior_rate=prior_rate,
        )
        prompt = "tiny" if size == "tiny" else probes[0]
        usages = _calls(call, cli, model, prompt, CALLS_IN_FLIGHT if size == "batch" else 1)
        low = cum.copy()
        for usage in usages:
            kinds = _kind_vector(usage)
            call_weights[prompt] = float(kinds @ weights)
            cum = cum + kinds
        inline = _inline_readings(usages, clock().timestamp())
        for limit, (used, resets_at) in inline.items():
            tracks.setdefault(limit, _LimitTrack(step)).observe(used, resets_at, low, cum, "inline")
            heard[limit] = clock()
        # An inline limit whose readings stop falls back to the endpoint, so a
        # missing reading counts as a failed read and its rise still caps the model.
        # It stays on the endpoint after that: the track drops inline readings.
        needed = [
            limit
            for limit in limits
            if tracks[limit].source == "endpoint"
            or (
                limit not in inline
                and (
                    tracks[limit].source != "inline"
                    or (clock() - heard[limit]).total_seconds() >= READ_INTERVAL_SECONDS
                )
            )
        ]
        if needed and (clock() - last_read).total_seconds() >= READ_INTERVAL_SECONDS:
            quota = read_quotas().get(cli)
            last_read = clock()
            readings = {limit: limit_reading(quota, limit) for limit in needed}
            # A limit with two edges may drop out of the output; only a failed
            # read or an open limit's miss counts (SKY-1142).
            missed = any(readings[limit] is None and len(tracks[limit].segments[-1]) < 2 for limit in needed)
            unread = not quota or quota.get("status") != "ok"
            failed_reads = failed_reads + 1 if unread or missed else 0
            if failed_reads >= MAX_FAILED_READS:
                break
            now = last_read.timestamp()
            for limit, reading in readings.items():
                if reading is not None:
                    resets_at = bounded_resets_at(_epoch(reading.get("resets_at")), now)
                    tracks[limit].switch("endpoint")
                    tracks[limit].observe(reading["used_percent"], resets_at, cum, cum, "endpoint")
        found = _best_pair([probe_edges()], weights)
        if found is not None and found[1] <= TARGET_ERROR:
            probes.pop(0)
            probe_bounds.append(found[1])
            probe_from = (len(weekly.segments) - 1, len(weekly.segments[-1]) - 1)
    if probes:
        logger.info("Plan calibration: %s %s ended before its probes after %s tokens", cli, model, int(cum.sum()))
        found = _best_pair([probe_edges()], weights)
        probe_bounds += [1.0 if found is None else min(found[1], 1.0)] + [1.0] * (len(probes) - 1)
    return _Measured(model, limits, tracks, clock().isoformat(), max(probe_bounds))


def _rate_entries(cli: str, measured: _Measured, ratios: Mapping[str, float]) -> list[dict[str, Any]]:
    """Build the saved rates of one measured model, each with the CLI's fitted ratios.

    Args:
        cli: The CLI.
        measured: The model's tracks.
        ratios: The CLI's fitted kind ratios.

    Returns:
        One entry for each weekly or model limit with two edges in one segment.
    """
    weights = _ratio_vector(ratios)
    points = max(measured.tracks[limit].rise() for limit in measured.limits)
    entries = []
    for limit in measured.limits:
        found = _best_pair(measured.tracks[limit].segments, weights)
        if found is None or found[0] <= 0:
            continue
        entries.append(
            {
                "cli": cli,
                "limit": limit,
                "model": measured.model,
                "percent_per_million_tokens": round(found[0] * 1_000_000, 6),
                "measured_at": measured.measured_at,
                "method": KINDS_METHOD,
                # The scale counts output-equivalent tokens under these ratios;
                # a later calibration may refit the CLI's ratios without this model.
                "kind_ratios": dict(ratios),
                "error_bound": round(max(found[1], measured.probe_bound), 6),
                "points_spent": round(points, 4),
                "resets_at": measured.tracks[limit].resets_at,
            }
        )
    return entries


def cli_rates(
    cli: str, measured: Sequence[_Measured], prior: Mapping[str, float]
) -> tuple[list[dict[str, Any]], dict[str, float], bool]:
    """Fit one CLI's kind ratios over its measured models, then each model's scale.

    Args:
        cli: The CLI.
        measured: Each measured model's tracks.
        prior: The CLI's fixed prior kind ratios, which the fit pulls toward.

    Returns:
        The rates, the fitted ratios, and ``True`` when every limit of every
        measured model got a rate with an error bound below 1.
    """
    edges = [
        ((item.model, limit), (item.model, limit, index), edge)
        for item in measured
        for limit, track in item.tracks.items()
        for index, segment in enumerate(track.segments)
        for edge in segment
    ]
    ratios = fit_kind_ratios(edges, prior)
    rates: list[dict[str, Any]] = []
    complete = True
    for item in measured:
        entries = _rate_entries(cli, item, ratios)
        complete = complete and sum(map(_bounded, entries)) == len(item.limits)
        rates += entries
    return rates, ratios, complete


def _dispatch_caller(settings: Settings) -> CliCaller:
    """Build the real CLI call, through the local CLI dispatcher.

    The dispatcher must not fall back to another CLI, or the tokens would
    count against the wrong plan.

    Args:
        settings: Local-mode settings.

    Returns:
        A caller that returns the call's usage body.
    """

    def call(cli: str, model: str, prompt: str) -> Mapping[str, Any]:
        """Make one chat call on ``cli`` and return its usage body.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            The usage body: token counts by kind, and the inline plan reading when the CLI gives one.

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
        return json.loads(result.body).get("usage") or {}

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


def _end_run(state: dict[str, Any], status: str, now: datetime) -> None:
    """Mark a calibration ended and move the next scheduled run past the day it ended.

    Args:
        state: The calibration state, changed in place.
        status: The final status.
        now: The finish time.
    """
    state.update(status=status, finished_at=now.isoformat())
    if schedule_rule(state) is not None:
        state["next_run_at"] = next_run_at(state, now)


def recover_stale(settings: Settings) -> bool:
    """Mark a calibration that a restart interrupted as failed, which opens the gate.

    Args:
        settings: Settings with ``local_state_dir``.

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
        # No one knows when the run stopped, so it gets no finish time and the next run that start() set stays.
        state["status"] = FAILED
        write_state(path, state)
    logger.warning("Plan calibration: a restart interrupted a calibration; it is marked failed")
    return True


def _bounded(rate: Mapping[str, Any]) -> bool:
    """Tell whether a rate's error bound excludes some true rates.

    Args:
        rate: A saved or new rate entry.

    Returns:
        ``True`` for a finite bound below 1, or no bound (a total rate).
        A bound that is not a number bounds nothing.
    """
    bound = rate.get("error_bound")
    if bound is None:
        return True
    if isinstance(bound, bool) or not isinstance(bound, int | float):
        return False
    return math.isfinite(bound) and bound < 1


def _rate_key(rate: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    """Return the ``(cli, limit, model)`` a rate entry belongs to.

    Args:
        rate: A saved or new rate entry.

    Returns:
        The key that a newer rate of the same pair replaces.
    """
    return rate.get("cli"), rate.get("limit"), rate.get("model")


def _merge_rates(old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Replace old rates with new ones of the same CLI, limit and model.

    Args:
        old: The saved rates.
        new: The rates this calibration measured.

    Returns:
        The merged rates; a pair without a new rate keeps its old one, and
        so does a bounded old rate against a new one with no bound.
    """
    keep = {_rate_key(rate) for rate in old if _bounded(rate)}
    fresh = [dict(rate) for rate in new if _bounded(rate) or _rate_key(rate) not in keep]
    keys = {_rate_key(rate) for rate in fresh}
    return [dict(rate) for rate in old if _rate_key(rate) not in keys] + fresh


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
                _end_run(state, IDLE, self._deps.clock())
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

    def _finish(
        self,
        run_id: str,
        status: str,
        rates: Sequence[Mapping[str, Any]],
        ratios: Mapping[str, Mapping[str, float]],
    ) -> None:
        """Write the final status, unless a cancel or a newer calibration owns the state.

        Args:
            run_id: This calibration's id.
            status: ``done``, ``inconclusive`` or ``failed``.
            rates: The rates this calibration measured.
            ratios: ``{cli: kind ratios}`` this calibration fitted.
        """
        path = self._path()
        with locked(path):
            state = read_state(path)
            if state.get("status") != RUNNING or state.get("run_id") != run_id:
                return
            state["rates"] = _merge_rates(state.get("rates") or [], rates)
            state["kind_ratios"] = {**(state.get("kind_ratios") or {}), **{cli: dict(r) for cli, r in ratios.items()}}
            _end_run(state, status, self._deps.clock())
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
        status: str = FAILED
        rates: list[dict[str, Any]] = []
        ratios: dict[str, dict[str, float]] = {}
        try:
            with calibrator_bypass():
                # With nothing to measure, quiet mode would stop the user's
                # sessions and cancel runs for no rate.
                pairs = self._pairs()
                if not pairs:
                    raise CalibrationCallError("no signed-in CLI to calibrate")
                models: dict[str, list[str]] = {}
                for cli, model in pairs:
                    if model not in models.setdefault(cli, []):
                        models[cli].append(model)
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
                    saved = read_state(self._path())
                    for cli, cli_models in models.items():
                        # Pull toward the fixed prior, not the last fit: a ratio that
                        # one noisy fit set to 0 would get an endless pull and stay 0.
                        prior = PRIOR_RATIOS.get(cli) or (saved.get("kind_ratios") or {}).get(cli) or {}
                        prior_rates = _saved_rates(saved, cli)
                        measured: list[_Measured] = []
                        for model in cli_models:
                            # A model can end normally after a cancel; a run
                            # listed now is the user's, started after that cancel.
                            if cancelled.is_set():
                                raise CalibrationCancelledError
                            # A submit can pass the gate just before it closes
                            # and create its run after the first list.
                            self._cancel_runs(cancelled)
                            found = measure_model(
                                cli,
                                model,
                                call=self._call,
                                read_quotas=self._read_quotas,
                                clock=self._deps.clock,
                                cancelled=cancelled,
                                ratios=prior,
                                prior_rate=prior_rates.get(model),
                            )
                            conclusive = conclusive and found is not None
                            if found is not None:
                                measured.append(found)
                        if measured:
                            found_rates, ratios[cli], complete = cli_rates(cli, measured, prior)
                            rates += found_rates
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
        self._finish(run_id, status, rates, ratios)


def _saved_rates(state: Mapping[str, Any], cli: str) -> dict[str, float]:
    """Read the saved weekly kind-ratio rates of one CLI's models, to size the first calls.

    Args:
        state: The calibration state.
        cli: The CLI.

    Returns:
        ``{model: percent points per token}``.
    """
    return {
        str(entry.get("model")): float(entry["percent_per_million_tokens"]) / 1_000_000
        for entry in state.get("rates") or []
        if isinstance(entry, dict)
        and entry.get("cli") == cli
        and entry.get("limit") == WEEKLY_LIMIT
        # A total-token rate counts cheap cache reads in full, so it would size calls wrong.
        and entry.get("method") == KINDS_METHOD
        and isinstance(entry.get("percent_per_million_tokens"), int | float)
        and entry["percent_per_million_tokens"] > 0
    }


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
        try:
            if datetime.fromisoformat(due) > self._clock():
                return False
        except (TypeError, ValueError):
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
