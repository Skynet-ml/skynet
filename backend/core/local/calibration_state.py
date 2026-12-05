"""Hold the plan calibration's state file and the gate that refuses work while it runs.

The pre-run plan calibration (:mod:`core.local.plan_calibration`) measures
how many weekly-limit percent points one CLI token costs. While it runs, the
plan's used percent must move only for the calibrator's own calls, so the run
submit, the CLI dispatcher and the host agent refuse new work with
``calibration.in_progress``.

This module is a leaf: the dispatcher, the host agent, the CLI runners and
the plan-share meter import it, and it imports none of them. The state lives
in ``<local_state_dir>/plan_calibration.json``, so forked workers and the API
see the same status.

The calibrator's own calls pass the gate inside :func:`calibrator_bypass`, a
context variable that only code in this process can set. Each CLI process
that starts inside the bypass is noted, so quiet mode spares it.
"""

from __future__ import annotations

import contextlib
import contextvars
import fcntl
import json
import math
import os
import re
import tempfile
import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..config import Settings

CALIBRATION_FILENAME = "plan_calibration.json"
IN_PROGRESS_KEY = "calibration.in_progress"
RUNNING = "running"
# A rate entry with this method is a model scale over the CLI's kind ratios;
# an entry without it (saved before SKY-1140) counts every token the same.
KINDS_METHOD = "kinds"
# Starting kind ratios (output = 1), from each provider's list prices:
# Claude input 1/5 of output, cache reads 1/10 of input; OpenAI input 1/8 of
# output, cached input 1/10 of input. Skynet marks Claude prompts for the
# 1-hour cache (``cli_runners``), whose writes cost 2 times input, not the
# 5-minute 5/4. A seed weighs each kind at least at its prior, so the higher
# write price keeps a seed from metering cache writes low.
PRIOR_RATIOS = {
    "claude": {"input": 0.2, "cache_read": 0.02, "cache_write": 0.4, "output": 1.0},
    "codex": {"input": 0.125, "cache_read": 0.0125, "cache_write": 0.125, "output": 1.0},
}
# A weekly window resets at most seven days ahead; one day of slack covers clock skew.
MAX_RESET_AHEAD_SECONDS = 8 * 24 * 60 * 60


class CalibrationInProgressError(Exception):
    """A CLI spawn was refused because a plan calibration runs."""


_lock = threading.Lock()
_bypass: contextvars.ContextVar[bool] = contextvars.ContextVar("plan_calibration_bypass", default=False)
_started_lock = threading.Lock()
_started: set[int] = set()
# Held by each CLI spawn until its note_started and gate check, and by each
# quiet-mode sweep, so a sweep never sees a calibrator CLI before it is noted
# and no other CLI starts after a sweep without seeing the gate.
spawn_lock = threading.Lock()


def state_path(settings: Settings) -> Path | None:
    """Return the state file path, or ``None`` without a state directory.

    Args:
        settings: Settings with ``local_state_dir``.

    Returns:
        ``<local_state_dir>/plan_calibration.json``, or ``None``.
    """
    if not settings.local_state_dir:
        return None
    return Path(settings.local_state_dir) / CALIBRATION_FILENAME


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the state file's lock, across threads and processes.

    Args:
        path: The state file path.

    Yields:
        Nothing; the lock is held while the block runs.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.with_suffix(".lock").open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_state(path: Path) -> dict[str, Any]:
    """Read the calibration state from the file.

    Args:
        path: The state file path.

    Returns:
        The state; a missing or bad file gives ``{}``. Rate entries and
        per-CLI ratios that are not objects are dropped, so every reader can
        call ``.get`` on them.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    if "rates" in payload:
        rates = payload["rates"]
        payload["rates"] = [entry for entry in rates if isinstance(entry, dict)] if isinstance(rates, list) else []
    if "kind_ratios" in payload:
        ratios = payload["kind_ratios"]
        payload["kind_ratios"] = (
            {cli: value for cli, value in ratios.items() if isinstance(value, dict)} if isinstance(ratios, dict) else {}
        )
    return payload


def write_state(path: Path, state: Mapping[str, Any]) -> None:
    """Replace the state file atomically, so a reader never sees half of it.

    Args:
        path: The state file path.
        state: The whole calibration state.
    """
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".plan_calibration.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
        Path(tmp_name).replace(path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def calibration_running(settings: Settings) -> bool:
    """Tell whether a calibration runs now, in this process or another.

    Args:
        settings: Settings with ``local_mode`` and ``local_state_dir``.

    Returns:
        ``True`` in local mode when the state file says ``running``.
    """
    path = state_path(settings)
    if not settings.local_mode or path is None:
        return False
    return read_state(path).get("status") == RUNNING


def blocks_work(settings: Settings) -> bool:
    """Tell whether new CLI work must wait for the calibration.

    Args:
        settings: Settings with ``local_mode`` and ``local_state_dir``.

    Returns:
        ``True`` while a calibration runs, except for the calibrator's own calls.
    """
    return not _bypass.get() and calibration_running(settings)


@contextlib.contextmanager
def calibrator_bypass() -> Iterator[None]:
    """Let the calibrator's own calls pass the gate in this context.

    Worker threads get the bypass only through a copied context
    (``contextvars.copy_context().run``).

    Yields:
        Nothing; the bypass holds while the block runs.
    """
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)


def bypass_active() -> bool:
    """Tell whether the current context is the calibrator's.

    Returns:
        ``True`` inside :func:`calibrator_bypass`.
    """
    return _bypass.get()


@contextlib.contextmanager
def spawn_guard(settings: Settings) -> Iterator[None]:
    """Hold :data:`spawn_lock` around a CLI spawn and its :func:`note_started`, and check the gate again.

    A call can pass the gate just before a calibration starts. Under the lock
    a spawn either sees the ``running`` state and stops, or starts before the
    next sweep, which then stops it. A sweep holds the lock only for one
    process listing and its signals, so a spawn never waits long.

    Args:
        settings: Settings with ``local_mode`` and ``local_state_dir``.

    Yields:
        Nothing; the lock holds while the block runs.

    Raises:
        CalibrationInProgressError: When a calibration runs and this is not the calibrator's call.
    """
    with spawn_lock:
        if blocks_work(settings):
            raise CalibrationInProgressError
        yield


def note_started(pid: int) -> None:
    """Record a CLI process that the calibrator started, so quiet mode spares it.

    Outside the bypass this does nothing, so other callers' processes stay
    unknown and quiet mode stops them.

    Args:
        pid: The new process id.
    """
    if not _bypass.get():
        return
    with _started_lock:
        _started.add(int(pid))


def started_pids() -> set[int]:
    """Return the CLI processes the calibrator started.

    Returns:
        A copy of the recorded process ids.
    """
    with _started_lock:
        return set(_started)


def forget_started() -> None:
    """Forget the recorded calibrator processes, when a calibration ends."""
    with _started_lock:
        _started.clear()


def _normalized(text: str) -> str:
    """Keep only the lowercase letters and digits of a model name.

    Args:
        text: A model slug or a limit's display name.

    Returns:
        The normalized text.
    """
    return re.sub(r"[^a-z0-9]", "", text.lower())


def bounded_resets_at(value: Any, now: float) -> int | None:
    """Keep a reset time only when it is a plausible epoch second.

    A CLI can report garbage here; a stored value far in the future would
    hide every later weekly reset.

    Args:
        value: The reported reset time, in Unix seconds.
        now: The current time, in Unix seconds.

    Returns:
        The reset time, or ``None`` when it is not a number, is negative, or
        lies more than eight days after ``now``.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= now + MAX_RESET_AHEAD_SECONDS:
        return None
    return int(value)


def seeded_calibration(
    settings: Settings, cli: str, limit: str, models: Sequence[str] = ()
) -> tuple[float, dict[str, float] | None] | None:
    """Find a share's starting rate, and its token-kind ratios, in the saved calibration.

    A rate for one of the run's models wins. When none of them has one, the
    highest saved rate for the CLI and limit is used: a high rate stops the
    run early, never late. For the same reason each saved rate counts at the
    worst true rate its ``error_bound`` allows. The bound is the edge widths
    over the measured tokens, ``e = (half_i + half_j) / span``, and the true
    tokens can be as few as ``span * (1 - e)``, so the seed is
    ``rate / (1 - error_bound)``. A bound of 1 or more allows any true rate,
    so such a rate in the chosen pool gives no seed: the meter then learns
    the rate from the plan's readings, as without a calibration.

    A rate saved with the ``kinds`` method is a model scale in percent points
    per output-equivalent token, so it comes with the kind ratios it was
    fitted with: its own, or the CLI's for a rate saved before rates kept
    their own. The probes see few input and cache-write tokens, so each
    ratio counts at least at the CLI's prior (:data:`PRIOR_RATIOS`). A rate
    saved before kind ratios existed counts every token the same, so it
    comes with ``None``. When the chosen rates mix methods or ratios, the
    result is a rate for raw tokens at least as high as each saved one on
    any token split.

    Args:
        settings: Settings with ``local_state_dir``.
        cli: The share's CLI.
        limit: The share's limit, ``weekly`` or ``model:<name>``; case is ignored.
        models: The run's model ids on this CLI; empty when not known.

    Returns:
        ``(percent points per token, kind ratios or None)``, or ``None`` with no saved rate.
    """
    path = state_path(settings)
    if path is None:
        return None
    state = read_state(path)
    wanted = limit.strip().lower()
    candidates = [
        entry
        for entry in state.get("rates") or []
        if isinstance(entry, dict)
        and entry.get("cli") == cli
        and str(entry.get("limit", "")).strip().lower() == wanted
        and isinstance(entry.get("percent_per_million_tokens"), int | float)
        and entry["percent_per_million_tokens"] > 0
    ]
    if not candidates:
        return None
    run_models = [_normalized(model) for model in models if model]
    matching = [
        entry
        for entry in candidates
        if _normalized(str(entry.get("model", ""))) and any(_normalized(str(entry["model"])) in m for m in run_models)
    ]
    cli_ratios = (state.get("kind_ratios") or {}).get(cli)
    pool = matching or candidates
    bounds = [_error_bound(entry) for entry in pool]
    if any(bound >= 1 for bound in bounds):
        return None
    seeds = [
        (
            float(entry["percent_per_million_tokens"]) / 1_000_000 / (1 - bound),
            _entry_ratios(entry, cli_ratios, PRIOR_RATIOS.get(cli, {})),
        )
        for entry, bound in zip(pool, bounds, strict=True)
    ]
    if len({None if ratios is None else tuple(sorted(ratios.items())) for _, ratios in seeds}) > 1:
        # A kinds rate counts output-equivalent tokens and a total rate counts
        # raw tokens, and scales fitted under other ratios count other units,
        # so they do not compare. A kinds rate times its heaviest ratio
        # (output weighs 1) draws at least as much on any token split.
        return max(rate * max([1.0, *ratios.values()]) if ratios else rate for rate, ratios in seeds), None
    return max(seeds, key=lambda seed: seed[0])


def _error_bound(entry: Mapping[str, Any]) -> float:
    """Return a saved rate's relative error bound.

    Args:
        entry: The saved rate.

    Returns:
        The bound; 0 for a rate saved with no bound (a total rate) or a
        negative one, and infinity for a NaN, an infinite one or one that is
        not a number, which bounds nothing.
    """
    bound = entry.get("error_bound")
    if bound is None:
        return 0.0
    if isinstance(bound, bool) or not isinstance(bound, int | float) or not math.isfinite(bound):
        return math.inf
    return max(float(bound), 0.0)


def _entry_ratios(entry: Mapping[str, Any], cli_ratios: object, prior: Mapping[str, float]) -> dict[str, float] | None:
    """Return the kind ratios a saved rate meters with: the fitted ones, each at least its prior.

    Args:
        entry: The saved rate.
        cli_ratios: The CLI's saved kind ratios, for a rate saved without its own.
        prior: The CLI's prior kind ratios.

    Returns:
        The ratios of a ``kinds`` rate, or ``None`` for a rate that counts every
        token the same. A saved ratio that is not a finite number counts as 1,
        the heaviest a kind weighs, so a bad file can only meter high.
    """
    if entry.get("method") != KINDS_METHOD:
        return None
    own = entry.get("kind_ratios")
    saved = own if isinstance(own, dict) else cli_ratios
    if not isinstance(saved, dict):
        return None
    return {
        key: max(float(value), float(prior.get(key, 0.0)))
        if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        else 1.0
        for key, value in saved.items()
    }
