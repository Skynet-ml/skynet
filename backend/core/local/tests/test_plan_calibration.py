"""Tests for the pre-run plan calibration: the rate, quiet mode, the gate, the schedule and the seeded meter.

Every test uses a fake process list, a fake killer and a fake or scripted
CLI. A real quiet mode stops every claude and codex session on the machine,
so no test here may use the real lister, killer or CLI.
"""

from __future__ import annotations

import itertools
import json
import math
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ...billing import cli_dispatch
from ...billing.cli_dispatch import CliDispatcher
from ...billing.tests.test_cli_runners import CLAUDE_SUCCESS, fake_cli, local_settings, printing
from ...config import Settings
from ...worker.continuous_schedule import ScheduleRule
from .. import calibration_state, cli_quota, plan_calibration, plan_share
from ..calibration_state import (
    IN_PROGRESS_KEY,
    blocks_work,
    calibrator_bypass,
    note_started,
    read_state,
    seeded_calibration,
    state_path,
    write_state,
)
from ..cli_sessions import CliSessions
from ..plan_calibration import (
    CalibrationBusyError,
    CalibrationDeps,
    CalibrationScheduler,
    PlanCalibrator,
    ProcessInfo,
    QuietMode,
    cli_rates,
    fit_kind_ratios,
    match_cli,
    measure_model,
    next_run_at,
    recover_stale,
    schedule_rule,
)
from .test_cli_sessions import CLAUDE_CHAT, fake_roots, write_claude_session

CLAUDE_MODEL = "anthropic/claude-sonnet-4.6"
_START = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _forget_started() -> Iterator[None]:
    """Clear the calibrator's process registry around each test."""
    calibration_state.forget_started()
    yield
    calibration_state.forget_started()


@pytest.fixture(autouse=True)
def _batch_of_four(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the batch size, since the token counts in these tests assume four calls a batch.

    Args:
        monkeypatch: Sets the batch size.
    """
    monkeypatch.setattr(plan_calibration, "CALLS_IN_FLIGHT", 4)


class FakeClock:
    """A clock that moves one second on each read, so loops end without sleeping."""

    def __init__(self, start: datetime = _START, step: float = 1.0) -> None:
        """Set the start time and the step.

        Args:
            start: The first time.
            step: Seconds added after each read.
        """
        self.now = start
        self.step = timedelta(seconds=step)

    def __call__(self) -> datetime:
        """Return the time, then move it on.

        Returns:
            The current fake time.
        """
        current = self.now
        self.now += self.step
        return current


class FakeProcesses:
    """A process table that the fake killer changes; no real process is touched."""

    def __init__(self, procs: list[ProcessInfo]) -> None:
        """Hold the table.

        Args:
            procs: The processes.
        """
        self.procs = list(procs)
        self.signals: list[tuple[int, int]] = []
        self.lock = threading.Lock()
        self.killed = threading.Event()

    def lister(self) -> list[ProcessInfo]:
        """Return a copy of the table.

        Returns:
            The processes.
        """
        with self.lock:
            return list(self.procs)

    def killer(self, pid: int, sig: int) -> None:
        """Record the signal; SIGKILL removes the process.

        Args:
            pid: The process id.
            sig: The signal number.
        """
        with self.lock:
            self.signals.append((pid, sig))
            if sig == signal.SIGKILL:
                self.procs = [proc for proc in self.procs if proc.pid != pid]
        self.killed.set()

    def add(self, proc: ProcessInfo) -> None:
        """Start a new process in the table.

        Args:
            proc: The process.
        """
        with self.lock:
            self.procs.append(proc)

    def signalled(self) -> set[int]:
        """Return the process ids that got any signal.

        Returns:
            The ids.
        """
        with self.lock:
            return {pid for pid, _ in self.signals}


class FakeRuns:
    """Active runs that record their cancels."""

    def __init__(self, runs: list[dict[str, Any]] | None = None) -> None:
        """Hold the runs.

        Args:
            runs: ``{id, label}`` entries.
        """
        self.runs = list(runs or [])
        self.cancelled: list[str] = []

    def list_active(self) -> list[dict[str, Any]]:
        """Return the runs not yet cancelled.

        Returns:
            ``{id, label}`` entries.
        """
        return [run for run in self.runs if run["id"] not in self.cancelled]

    def cancel(self, run_id: str) -> None:
        """Record a cancel.

        Args:
            run_id: The run id.
        """
        self.cancelled.append(run_id)


# Each probe's token counts per call, by kind (the calibrator picks the probe by its prompt).
CALL_KINDS = {
    "output": {"input": 100, "cache_read": 20_000, "cache_write": 0, "output": 3_000},
    "cache": {"input": 100, "cache_read": 40_000, "cache_write": 0, "output": 5},
    "tiny": {"input": 50, "cache_read": 2_000, "cache_write": 0, "output": 10},
}
# The plan's hidden kind ratios; they differ from the calibrator's priors on purpose.
TRUE_RATIOS = {"input": 0.2, "cache_read": 0.05, "cache_write": 0.25, "output": 1.0}
_RESETS_AT = int(datetime(2026, 12, 1, tzinfo=UTC).timestamp())


def _prompt_kind(prompt: str) -> str:
    """Tell which probe a calibration prompt belongs to.

    Args:
        prompt: The prompt.

    Returns:
        ``output``, ``cache`` or ``tiny``.
    """
    if prompt.startswith("Calibration check"):
        return "tiny"
    return "cache" if prompt.startswith("Calibration context") else "output"


class ScriptedPlan:
    """A CLI and its plan: plan percent = sum(kind ratio * tokens) / weighted tokens per point.

    Each reading is the true used percent floored to the reading step. With
    ``inline`` set, each call's usage carries the plan reading (SKY-1139).
    """

    def __init__(
        self,
        *,
        cli: str = "claude",
        per_point: float = 100_000.0,
        start: float = 40.3,
        inline: bool = False,
        five_hour_per_point: float | None = None,
    ) -> None:
        """Set the plan's hidden arithmetic.

        Args:
            cli: The CLI the plan belongs to.
            per_point: Weighted tokens per weekly percent point.
            start: The true weekly used percent before the first call.
            inline: Whether each call's usage carries the plan reading.
            five_hour_per_point: Weighted tokens per 5-hour point; ``None`` gives no 5-hour reading.
        """
        self.cli = cli
        self.per_point = per_point
        self.start = start
        self.step = plan_calibration.READING_STEP.get(cli, plan_calibration.DEFAULT_READING_STEP)
        self.inline = inline
        self.five_hour_per_point = five_hour_per_point
        # ``(name, start percent, weighted tokens per point)`` of a model limit.
        self.model: tuple[str, float, float] | None = None
        self.weighted = 0.0
        self.tokens = 0
        # ``(probe, true weekly percent before the call)`` for each call.
        self.calls: list[tuple[str, float]] = []
        self.lock = threading.Lock()
        self.release = threading.Event()
        self.release.set()
        self.called = threading.Event()
        self.fail = False

    def _floor(self, value: float) -> float:
        """Floor a true percent to the reading step.

        Args:
            value: The true percent.

        Returns:
            The reading.
        """
        return round(math.floor(value / self.step + 1e-9) * self.step, 6)

    def true_used(self) -> float:
        """Return the true weekly used percent.

        Returns:
            The percent.
        """
        return self.start + self.weighted / self.per_point

    def call(self, cli: str, model: str, prompt: str) -> dict[str, Any]:
        """Make one fake CLI call.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            The call's usage body.

        Raises:
            RuntimeError: When the plan is set to fail.
        """
        del cli, model
        self.called.set()
        self.release.wait(5)
        if self.fail:
            raise RuntimeError("the CLI failed")
        kind = _prompt_kind(prompt)
        counts = CALL_KINDS[kind]
        with self.lock:
            self.calls.append((kind, self.true_used()))
            self.weighted += sum(TRUE_RATIOS[name] * count for name, count in counts.items())
            self.tokens += sum(counts.values())
            reading = {"seven_day": {"used_percent": self._floor(self.true_used()), "resets_at": _RESETS_AT}}
            if self.five_hour_per_point is not None:
                used = self._floor(self.weighted / self.five_hour_per_point)
                reading["five_hour"] = {"used_percent": used, "resets_at": _RESETS_AT}
        usage: dict[str, Any] = {
            "prompt_tokens": counts["input"] + counts["cache_read"] + counts["cache_write"],
            "completion_tokens": counts["output"],
            "total_tokens": sum(counts.values()),
            "cache_read_tokens": counts["cache_read"],
            "cache_write_5m_tokens": counts["cache_write"],
        }
        if self.inline:
            usage["plan_reading"] = reading
        return usage

    def quotas(self) -> dict[str, dict[str, Any]]:
        """Read the plan as the quota endpoint does.

        Returns:
            ``{cli: quota}`` in :func:`read_cli_quotas` shape.
        """
        with self.lock:
            weekly = self._floor(self.true_used())
            weighted = self.weighted
        models = []
        if self.model is not None:
            name, m_start, m_per_point = self.model
            models.append({"name": name, "used_percent": self._floor(m_start + weighted / m_per_point)})
        resets_at = datetime.fromtimestamp(_RESETS_AT, UTC).isoformat()
        return {
            self.cli: {
                "status": "ok",
                "windows": [{"window": "7d", "used_percent": weekly, "resets_at": resets_at}],
                "models": models,
            }
        }


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Build local settings whose claude CLI is a file in a ``versions`` folder.

    Args:
        tmp_path: Pytest temporary directory.
        **overrides: More settings fields.

    Returns:
        Local-mode settings with a temporary state directory.
    """
    versions = tmp_path / "share" / "claude" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    claude = versions / "2.1.325"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    return Settings().model_copy(
        update={
            "local_mode": True,
            "local_state_dir": str(tmp_path / "state"),
            "claude_bin": str(claude),
            "codex_bin": str(tmp_path / "missing-codex"),
            **overrides,
        }
    )


def fake_calibrator(
    settings: Settings,
    *,
    plan: ScriptedPlan | None = None,
    procs: FakeProcesses | None = None,
    runs: FakeRuns | None = None,
    pairs: list[tuple[str, str]] | None = None,
    clock: FakeClock | None = None,
    sessions: CliSessions | None = None,
) -> PlanCalibrator:
    """Build a calibrator whose every seam is a fake.

    Args:
        settings: Local-mode settings.
        plan: The scripted CLI and plan.
        procs: The fake process table.
        runs: The fake active runs.
        pairs: The ``(cli, model)`` pairs to measure.
        clock: The fake clock.
        sessions: The CLI session finder, over fake home folders.

    Returns:
        The calibrator.
    """
    plan = plan or ScriptedPlan()
    procs = procs or FakeProcesses([])
    return PlanCalibrator(
        settings,
        CalibrationDeps(
            runs=runs or FakeRuns(),
            lister=procs.lister,
            killer=procs.killer,
            clock=clock or FakeClock(),
            call=plan.call,
            read_quotas=plan.quotas,
            pairs=lambda: list(pairs if pairs is not None else [("claude", CLAUDE_MODEL)]),
            own_pid=10,
            sessions=sessions,
        ),
    )


def _wait_for(predicate: Any, timeout: float = 5.0) -> bool:
    """Poll a condition until it holds.

    Args:
        predicate: A callable that returns a truth value.
        timeout: Seconds to wait.

    Returns:
        Whether the condition held in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _measure(plan: ScriptedPlan, model: str = CLAUDE_MODEL, **kwargs: Any) -> Any:
    """Measure one model against a scripted plan with the CLI's prior ratios.

    Args:
        plan: The scripted CLI and plan.
        model: The model slug.
        **kwargs: Overrides for :func:`measure_model`.

    Returns:
        The measurement, or ``None``.
    """
    options: dict[str, Any] = {
        "call": plan.call,
        "read_quotas": plan.quotas,
        "clock": FakeClock(),
        "cancelled": threading.Event(),
        "ratios": plan_calibration.PRIOR_RATIOS[plan.cli],
        **kwargs,
    }
    return measure_model(plan.cli, model, **options)


def _cost_error(entry: dict[str, Any], ratios: dict[str, float], per_point: float, kind: str) -> float:
    """Return the relative error of one probe call's predicted plan cost.

    Args:
        entry: A saved rate.
        ratios: The fitted kind ratios.
        per_point: The plan's true weighted tokens per point.
        kind: A key of :data:`CALL_KINDS`.

    Returns:
        ``predicted / true - 1``.
    """
    counts = CALL_KINDS[kind]
    predicted = entry["percent_per_million_tokens"] / 1e6 * sum(ratios[k] * n for k, n in counts.items())
    return predicted / (sum(TRUE_RATIOS[k] * n for k, n in counts.items()) / per_point) - 1


def test_the_fit_recovers_known_kind_ratios_and_scales() -> None:
    """Exact edges from two models with mixed calls give back the plan's hidden ratios."""
    rng = np.random.default_rng(7)
    true = plan_calibration._ratio_vector({"input": 0.3, "cache_read": 0.04, "cache_write": 0.5, "output": 1.0})
    edges = []
    for model, scale in (("a", 1e-5), ("b", 3e-5)):
        position = np.zeros(4)
        for _ in range(30):
            position = position + rng.integers(1, 20_000, size=4)
            edge = plan_calibration._Edge(20.0 + scale * float(true @ position), position, np.array([0, 0, 0, 0.5]))
            edges.append(((model, "weekly"), (model, "weekly", 0), edge))

    ratios = fit_kind_ratios(edges, plan_calibration.PRIOR_RATIOS["claude"])

    # The pull toward the prior leaves a small bias.
    assert ratios == pytest.approx({"input": 0.3, "cache_read": 0.04, "cache_write": 0.5, "output": 1.0}, rel=5e-3)


def test_the_fit_never_weighs_a_kind_above_output() -> None:
    """Edges that say input costs more than output still fit an input ratio of at most 1."""
    rng = np.random.default_rng(7)
    true = plan_calibration._ratio_vector({"input": 3.0, "cache_read": 0.04, "cache_write": 0.5, "output": 1.0})
    edges = []
    position = np.zeros(4)
    for _ in range(30):
        position = position + rng.integers(1, 20_000, size=4)
        edge = plan_calibration._Edge(20.0 + 1e-5 * float(true @ position), position, np.array([0, 0, 0, 0.5]))
        edges.append((("a", "weekly"), ("a", "weekly", 0), edge))

    ratios = fit_kind_ratios(edges, plan_calibration.PRIOR_RATIOS["claude"])

    assert ratios["input"] == pytest.approx(1.0)
    assert all(0.0 <= value <= 1.0 for value in ratios.values())


def test_the_fit_keeps_the_prior_without_two_edges_in_a_segment() -> None:
    """One edge says nothing about the ratios, so the prior stays."""
    edge = plan_calibration._Edge(41.0, np.array([1.0, 2.0, 3.0, 4.0]), np.zeros(4))

    ratios = fit_kind_ratios([(("m", "weekly"), ("m", "weekly", 0), edge)], plan_calibration.PRIOR_RATIOS["claude"])

    assert ratios == plan_calibration.PRIOR_RATIOS["claude"]


def test_the_best_pair_bound_is_the_edge_widths_over_the_tokens_between() -> None:
    """Two edges 10,000 weighted tokens apart with half widths 20 and 30 bound the rate to 0.5%."""
    weights = np.ones(4)
    first = plan_calibration._Edge(40.0, np.array([0, 0, 0, 1_000.0]), np.array([0, 0, 0, 20.0]))
    middle = plan_calibration._Edge(40.5, np.array([0, 0, 0, 6_000.0]), np.array([0, 0, 0, 2_000.0]))
    last = plan_calibration._Edge(41.0, np.array([0, 0, 0, 11_000.0]), np.array([0, 0, 0, 30.0]))

    pair = plan_calibration._best_pair([[first, middle, last]], weights)

    assert pair is not None
    rate, bound = pair

    assert rate == pytest.approx(1.0 / 10_000)
    assert bound == pytest.approx(0.005)


def test_a_model_reaches_one_percent_and_both_probes_cost_within_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Inline readings give a weekly rate within 1%, and the fitted ratios price both probes within 1%."""
    plan = ScriptedPlan(inline=True)

    measured = _measure(plan)
    rates, ratios, complete = cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])

    assert complete is True
    [entry] = rates
    assert entry["limit"] == "weekly"
    assert entry["method"] == "kinds"
    assert entry["error_bound"] <= plan_calibration.TARGET_ERROR
    assert entry["resets_at"] == _RESETS_AT
    assert ratios["cache_read"] == pytest.approx(TRUE_RATIOS["cache_read"], rel=0.05)
    for kind in ("output", "cache"):
        assert abs(_cost_error(entry, ratios, plan.per_point, kind)) <= plan_calibration.TARGET_ERROR
    assert entry["points_spent"] <= plan_calibration.MAX_MODEL_RISE_POINTS


def test_calls_switch_to_tiny_ones_only_near_the_needed_tick() -> None:
    """The first calls run as a batch; tiny calls come later, and only a small part of the tokens is theirs."""
    plan = ScriptedPlan(inline=True)

    _measure(plan)

    kinds = [kind for kind, _ in plan.calls]
    assert kinds[: plan_calibration.CALLS_IN_FLIGHT] == ["output"] * plan_calibration.CALLS_IN_FLIGHT
    assert "tiny" in kinds
    assert kinds.index("tiny") >= plan_calibration.CALLS_IN_FLIGHT
    tiny_tokens = kinds.count("tiny") * sum(CALL_KINDS["tiny"].values())
    assert tiny_tokens < 0.1 * plan.tokens


def test_a_fast_plan_stops_at_the_point_cap_and_keeps_a_wider_bound() -> None:
    """A plan that moves 2 points before the probes end keeps its rate, with a bound above 1%."""
    plan = ScriptedPlan(inline=True, per_point=30_000.0)

    measured = _measure(plan)
    rates, _, complete = cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])

    assert complete is True
    [entry] = rates
    assert entry["percent_per_million_tokens"] > 0
    assert entry["error_bound"] > plan_calibration.TARGET_ERROR
    batch = plan_calibration.CALLS_IN_FLIGHT * sum(TRUE_RATIOS[k] * n for k, n in CALL_KINDS["output"].items())
    assert plan.true_used() - plan.start < plan_calibration.MAX_MODEL_RISE_POINTS + batch / plan.per_point


@pytest.mark.parametrize("endpoint_reads", [True, False])
def test_an_inline_limit_whose_readings_stop_falls_back_to_the_endpoint(
    monkeypatch: pytest.MonkeyPatch, endpoint_reads: bool
) -> None:
    """When inline readings stop after the first batch, the point cap or the failed reads end the model.

    Args:
        monkeypatch: Lets each batch read the endpoint, as a real batch takes longer than the read interval.
        endpoint_reads: Whether the endpoint still reads the plan after the start reading.
    """
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(inline=True, per_point=30_000.0)
    calls = 0

    def call(cli: str, model: str, prompt: str) -> dict[str, Any]:
        """Make the call, and leave out its plan reading after the first batch.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            The call's usage body.
        """
        nonlocal calls
        calls += 1
        usage = plan.call(cli, model, prompt)
        if calls > plan_calibration.CALLS_IN_FLIGHT:
            usage.pop("plan_reading", None)
        return usage

    start = plan.quotas()
    reads = iter([start])

    def read() -> dict[str, dict[str, Any]]:
        """Read the plan, or fail every read after the start one.

        Returns:
            The plan's quotas, or a failed read.
        """
        return plan.quotas() if endpoint_reads else next(reads, {"claude": {"status": "unavailable"}})

    _measure(plan, call=call, read_quotas=read)

    batch = plan_calibration.CALLS_IN_FLIGHT * sum(TRUE_RATIOS[k] * n for k, n in CALL_KINDS["output"].items())
    assert plan.true_used() - plan.start < plan_calibration.MAX_MODEL_RISE_POINTS + batch / plan.per_point
    assert plan.tokens < plan_calibration.MAX_PAIR_TOKENS / 2


def test_an_inline_limit_whose_readings_miss_one_batch_still_ends_at_the_point_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When inline readings miss one batch and come back, the endpoint keeps the rise current.

    Args:
        monkeypatch: Lets each batch read the endpoint, as a real batch takes longer than the read interval.
    """
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(inline=True, per_point=30_000.0)
    calls = 0

    def call(cli: str, model: str, prompt: str) -> dict[str, Any]:
        """Make the call, and leave out its plan reading in the second batch only.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            The call's usage body.
        """
        nonlocal calls
        calls += 1
        usage = plan.call(cli, model, prompt)
        if plan_calibration.CALLS_IN_FLIGHT < calls <= 2 * plan_calibration.CALLS_IN_FLIGHT:
            usage.pop("plan_reading", None)
        return usage

    measured = _measure(plan, call=call, read_quotas=plan.quotas)

    batch = plan_calibration.CALLS_IN_FLIGHT * sum(TRUE_RATIOS[k] * n for k, n in CALL_KINDS["output"].items())
    assert measured.tracks["weekly"].source == "endpoint"
    assert plan.true_used() - plan.start < plan_calibration.MAX_MODEL_RISE_POINTS + batch / plan.per_point
    assert plan.tokens < plan_calibration.MAX_PAIR_TOKENS / 2


def test_a_model_limit_without_an_inline_reading_reads_the_endpoint_every_twenty_seconds() -> None:
    """Inline readings feed the weekly limit; the model limit falls back to the endpoint, 20 s apart at least."""
    plan = ScriptedPlan(inline=True)
    plan.model = ("Sonnet", 10.0, 300_000.0)
    clock = FakeClock()
    reads: list[datetime] = []

    def read() -> dict[str, dict[str, Any]]:
        """Record the read time.

        Returns:
            The plan's quotas.
        """
        reads.append(clock.now)
        return plan.quotas()

    measured = _measure(plan, read_quotas=read, clock=clock)
    rates, _, complete = cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])

    assert complete is True
    assert {entry["limit"] for entry in rates} == {"weekly", "model:Sonnet"}
    assert measured.tracks["weekly"].source == "inline"
    assert measured.tracks["model:Sonnet"].source == "endpoint"
    gaps = [(later - earlier).total_seconds() for earlier, later in itertools.pairwise(reads)]
    assert len(gaps) >= 2
    assert min(gaps) >= plan_calibration.READ_INTERVAL_SECONDS


def test_inline_readings_alone_need_no_endpoint_read_after_the_start() -> None:
    """With every limit read inline, the endpoint gives only the start reading."""
    plan = ScriptedPlan(inline=True)
    reads = 0

    def read() -> dict[str, dict[str, Any]]:
        """Count the reads.

        Returns:
            The plan's quotas.
        """
        nonlocal reads
        reads += 1
        return plan.quotas()

    _measure(plan, read_quotas=read)

    assert reads == 1


def test_codex_whole_percent_readings_spend_the_point_cap_and_give_no_seed(tmp_path: Path) -> None:
    """Codex shows whole percents, so its 2-point cap fits only the output probe's two edges.

    The rise counts from the start reading, so edges at +1 and +2 use the whole
    cap and the cache probe never runs. The rate keeps a bound of 1, which
    allows any true rate, so it seeds no share.

    Args:
        tmp_path: Pytest temporary directory.
    """
    plan = ScriptedPlan(cli="codex", inline=True, per_point=300_000.0, start=40.0)

    measured = _measure(plan, model="openai/gpt-5.5")
    rates, _, complete = cli_rates("codex", [measured], plan_calibration.PRIOR_RATIOS["codex"])

    assert complete is False
    [entry] = rates
    assert [edge.value for edge in measured.tracks["weekly"].segments[-1]] == [41.0, 42.0]
    assert measured.tracks["weekly"].rise() == plan_calibration.MAX_MODEL_RISE_POINTS
    assert "cache" not in {kind for kind, _ in plan.calls}
    assert measured.probe_bound == 1.0
    assert entry["error_bound"] == 1.0
    settings = _settings(tmp_path)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": rates})
    assert seeded_calibration(settings, "codex", "weekly", ["openai/gpt-5.5"]) is None


def test_a_rate_with_no_bound_does_not_replace_a_bounded_one() -> None:
    """A bound of 1 or more allows any true rate, so a saved bounded rate stays; with none saved, it is kept."""
    precise = {"cli": "claude", "limit": "weekly", "model": "m", "percent_per_million_tokens": 0.5, "error_bound": 0.01}
    loose = {**precise, "percent_per_million_tokens": 0.9, "error_bound": 1.0}
    other = {**loose, "model": "n"}
    total = {"cli": "claude", "limit": "weekly", "model": "t", "percent_per_million_tokens": 0.4}

    merged = plan_calibration._merge_rates([precise, total], [loose, other, {**total, "error_bound": math.inf}])

    assert merged == [precise, total, other]
    assert plan_calibration._merge_rates([loose], [precise]) == [precise]


def test_a_rate_with_a_bound_that_is_not_a_number_is_replaced() -> None:
    """A corrupt saved bound bounds nothing, so the merge replaces that rate and does not raise."""
    corrupt = {
        "cli": "claude",
        "limit": "weekly",
        "model": "m",
        "percent_per_million_tokens": 0.5,
        "error_bound": "0.1",
    }
    fresh = {**corrupt, "percent_per_million_tokens": 0.6, "error_bound": 0.02}

    assert plan_calibration._merge_rates([corrupt], [fresh]) == [fresh]


def test_a_calibration_ends_over_a_badly_shaped_state_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Saved rates and ratios that are not objects do not stop the calibration from writing its end."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": ["x", 3], "kind_ratios": ["x"]})
    calibrator = fake_calibrator(settings)

    calibrator.start()
    calibrator.join(5)

    state = read_state(path)
    assert state["status"] == "done"
    assert set(state["kind_ratios"]) == {"claude"}


def test_a_saved_zero_ratio_does_not_stick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved fit with a 0 ratio does not pin the next fit at 0: the pull is toward the fixed prior."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    stuck = {**plan_calibration.PRIOR_RATIOS["claude"], "cache_read": 0.0}
    write_state(path, {"kind_ratios": {"claude": stuck}})
    calibrator = fake_calibrator(settings)

    calibrator.start()
    calibrator.join(5)

    state = read_state(path)
    assert state["status"] == "done"
    assert state["kind_ratios"]["claude"]["cache_read"] == pytest.approx(TRUE_RATIOS["cache_read"], rel=0.5)


def test_the_size_counts_the_tokens_since_the_last_reading_once() -> None:
    """With 200 tokens after the last reading, the value lies in [11.2, 11.3], so the tick is 750 tokens away.

    One probe call of 700 weighted tokens fits before it; counting the 200
    tokens twice would put the estimate at 11.35 and pick a tiny call.
    """
    track = plan_calibration._LimitTrack(1.0)
    output = np.array([0.0, 0.0, 0.0, 1.0])
    track.segments = [[plan_calibration._Edge(11.0, 50 * output, 50 * output)]]
    track._prev = (11.0, 0 * output, 100 * output)

    size = plan_calibration._next_size(
        track,
        [],
        weights=output,
        cum=300 * output,
        chain=1.0,
        call_weight=700.0,
        prior_rate=1e-3,
    )

    assert size == "single"


def test_the_cache_probe_starts_at_the_output_probes_last_edge() -> None:
    """The cache probe pairs from the output probe's last edge, so it needs no new first edge."""
    plan = ScriptedPlan(inline=True)

    measured = _measure(plan)

    first_cache = next(used for kind, used in plan.calls if kind == "cache")
    chain = plan_calibration.DEFAULT_CHAIN_POINTS
    assert measured.probe_bound <= plan_calibration.TARGET_ERROR
    # Readings floor the true percent; the output probe ended at the reading before the first cache call.
    output_rise = math.floor(first_cache / plan.step + 1e-9) * plan.step - plan.start
    assert measured.tracks["weekly"].rise() <= output_rise + 2 * chain + 1e-6


def test_the_pair_token_bound_counts_prior_weighted_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cheap cache reads count at their prior ratio, so a slow plan's cache probe ends past 8M raw tokens."""
    plan = ScriptedPlan(inline=True, per_point=3_000_000.0)

    measured = _measure(plan)

    prior = plan_calibration._ratio_vector(plan_calibration.PRIOR_RATIOS["claude"])
    weighted = sum(float(plan_calibration._kind_vector(_usage_of(kind)) @ prior) for kind, _ in plan.calls)
    assert plan.tokens > plan_calibration.MAX_PAIR_TOKENS
    assert weighted < plan_calibration.MAX_PAIR_TOKENS
    assert measured.probe_bound <= plan_calibration.TARGET_ERROR


def _usage_of(kind: str) -> dict[str, int]:
    """Build the usage body of one scripted call kind.

    Args:
        kind: A key of :data:`CALL_KINDS`.

    Returns:
        The usage fields that :func:`plan_share.usage_kinds` reads.
    """
    counts = CALL_KINDS[kind]
    return {
        "prompt_tokens": counts["input"] + counts["cache_read"] + counts["cache_write"],
        "completion_tokens": counts["output"],
        "cache_read_tokens": counts["cache_read"],
        "cache_write_5m_tokens": counts["cache_write"],
    }


def test_a_model_stops_once_the_five_hour_limit_reads_ninety_percent() -> None:
    """A nearly full 5-hour window ends the model and keeps its edges, so the user can still use the CLI."""
    per_point = 1_000.0
    plan = ScriptedPlan(inline=True, five_hour_per_point=per_point)

    measured = _measure(plan)
    rates, _, _ = cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])

    five_hour = measured.tracks[plan_calibration.FIVE_HOUR_LIMIT]
    assert five_hour.last_used is not None
    assert five_hour.last_used >= plan_calibration.MAX_FIVE_HOUR_PERCENT
    batch = plan_calibration.CALLS_IN_FLIGHT * sum(TRUE_RATIOS[k] * n for k, n in CALL_KINDS["output"].items())
    assert plan.weighted < plan_calibration.MAX_FIVE_HOUR_PERCENT * per_point + batch
    assert [entry["limit"] for entry in rates if entry["limit"] == "weekly"] == ["weekly"]


def test_a_reset_starts_a_new_segment_and_the_rise_counts_across_it() -> None:
    """A drop in the reading, or a reset time that moves, starts a new segment; no pair crosses it."""
    track = plan_calibration._LimitTrack(0.01, start=40.0)
    zero = np.zeros(4)
    for used, tokens in ((40.0, 0), (40.5, 1_000), (0.2, 2_000), (0.5, 5_000), (1.0, 15_000)):
        position = np.array([0, 0, 0, float(tokens)])
        track.observe(used, _RESETS_AT, position, position, "endpoint")
    track.observe(1.2, _RESETS_AT + 7 * 24 * 3600, zero + 16_000, zero + 16_000, "endpoint")

    assert [len(segment) for segment in track.segments] == [1, 2, 0]
    assert track.rise() == pytest.approx(0.5 + 0.8)
    pair = plan_calibration._best_pair(track.segments, np.ones(4))
    assert pair is not None
    rate, _ = pair
    # The 0.5 edge lies between 2,000 and 5,000 tokens, the 1.0 edge between 5,000 and 15,000.
    assert rate == pytest.approx(0.5 / (10_000 - 3_500))


def test_reset_times_out_of_bounds_are_dropped() -> None:
    """A negative reset time, or one more than eight days ahead, reads as unknown."""
    now = float(_RESETS_AT - 3600)
    usage = {"plan_reading": {"seven_day": {"used_percent": 41.0, "resets_at": -5}}}
    far = {"plan_reading": {"seven_day": {"used_percent": 41.0, "resets_at": now + 9 * 24 * 3600}}}
    good = {"plan_reading": {"seven_day": {"used_percent": 41.0, "resets_at": _RESETS_AT}}}

    assert plan_calibration._inline_readings([usage], now) == {"weekly": (41.0, None)}
    assert plan_calibration._inline_readings([far], now) == {"weekly": (41.0, None)}
    assert plan_calibration._inline_readings([good], now) == {"weekly": (41.0, _RESETS_AT)}
    assert calibration_state.bounded_resets_at(True, now) is None
    assert calibration_state.bounded_resets_at("soon", now) is None


def test_a_measurement_that_hits_the_token_bound_gives_no_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reading that does not tick twice within the token bound gives no rate."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(plan_calibration, "MAX_PAIR_TOKENS", 2_000)
    plan = ScriptedPlan(per_point=1e9)

    measured = _measure(plan)

    assert cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])[0] == []
    assert len(plan.calls) == plan_calibration.CALLS_IN_FLIGHT


def test_a_measurement_that_hits_the_time_bound_gives_no_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The time bound ends a model whose reading moves too slowly."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(per_point=1e9)

    measured = _measure(plan, clock=FakeClock(step=600.0))

    assert cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])[0] == []


def test_a_codex_model_runs_past_the_default_time_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex's slow whole-percent reading gets a longer time bound than other CLIs."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    spent: dict[str, int] = {}
    for cli in ("claude", "codex"):
        plan = ScriptedPlan(cli=cli, per_point=1e12)

        _measure(plan, model="openai/gpt-5.5" if cli == "codex" else CLAUDE_MODEL, clock=FakeClock(step=60.0))

        spent[cli] = plan.tokens

    ratio = plan_calibration.MAX_PAIR_SECONDS_BY_CLI["codex"] / plan_calibration.MAX_PAIR_SECONDS
    assert spent["codex"] == pytest.approx(spent["claude"] * ratio, rel=0.1)


def test_a_model_without_a_start_reading_spends_nothing() -> None:
    """A first quota read without a reading ends the model before any call."""
    plan = ScriptedPlan()

    measured = _measure(plan, read_quotas=lambda: {"claude": {"status": "unavailable"}})

    assert measured is None
    assert plan.tokens == 0


def test_a_model_ends_after_three_failed_reads_in_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the start reading, three failed endpoint reads in a row end the model."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan()
    reads = iter([plan.quotas()])

    measured = _measure(plan, read_quotas=lambda: next(reads, {"claude": {"status": "unavailable"}}))

    assert cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])[0] == []
    assert len(plan.calls) == 3 * plan_calibration.CALLS_IN_FLIGHT


def test_a_good_read_resets_the_failed_read_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed reads that are not in a row do not end the model."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan()
    count = 0

    def read() -> dict[str, dict[str, Any]]:
        """Fail every other read after the start reading.

        Returns:
            The plan's quotas, or a failed read.
        """
        nonlocal count
        count += 1
        return {"claude": {"status": "unavailable"}} if count % 2 == 0 else plan.quotas()

    measured = _measure(plan, read_quotas=read)

    assert [entry["limit"] for entry in cli_rates("claude", [measured], {})[0]] == ["weekly"]


def test_a_measured_limit_that_drops_out_of_the_reads_is_not_a_failed_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once a limit has two edges, its missing reading does not end the model before the cache probe."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(inline=True)
    plan.model = ("Sonnet", 10.0, 150_000.0)
    seen: set[float] = set()
    dropped = 0

    def read() -> dict[str, dict[str, Any]]:
        """Leave the model limit out of every read after three rises, which give it two edges.

        Returns:
            The plan's quotas.
        """
        nonlocal dropped
        quotas = plan.quotas()
        if len(seen) >= 4:
            quotas["claude"]["models"] = []
            dropped += 1
        else:
            seen.add(quotas["claude"]["models"][0]["used_percent"])
        return quotas

    measured = _measure(plan, read_quotas=read)
    rates, _, complete = cli_rates("claude", [measured], plan_calibration.PRIOR_RATIOS["claude"])

    assert dropped > plan_calibration.MAX_FAILED_READS
    assert len(measured.tracks["model:Sonnet"].segments[-1]) >= 2
    assert "cache" in {kind for kind, _ in plan.calls}
    assert complete is True
    assert {entry["limit"] for entry in rates} == {"weekly", "model:Sonnet"}


def test_inconclusive_calibration_keeps_the_old_rates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The final status is inconclusive and a pair without a new rate keeps its saved one."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(plan_calibration, "MAX_PAIR_TOKENS", 2_000)
    settings = _settings(tmp_path)
    old = {"cli": "claude", "limit": "weekly", "model": CLAUDE_MODEL, "percent_per_million_tokens": 90.0}
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": [old]})
    calibrator = fake_calibrator(settings, plan=ScriptedPlan(per_point=1e9))

    calibrator.start()
    calibrator.join(5)

    state = read_state(path)
    assert state["status"] == "inconclusive"
    assert state["rates"] == [old]
    assert not blocks_work(settings)


def test_done_calibration_saves_the_rates_and_cancels_the_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full calibration cancels the active runs, saves each rate and opens the gate."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    runs = FakeRuns([{"id": "run-1", "label": "My run"}])
    calibrator = fake_calibrator(settings, runs=runs)

    calibrator.start()
    calibrator.join(5)

    status = calibrator.status()
    assert status["status"] == "done"
    assert status["finished_at"] is not None
    [rate] = status["rates"]
    assert (rate["limit"], rate["method"]) == ("weekly", "kinds")
    assert rate["error_bound"] <= plan_calibration.TARGET_ERROR
    path = state_path(settings)
    assert path is not None
    assert set(read_state(path)["kind_ratios"]["claude"]) == set(plan_share.KINDS)
    assert runs.cancelled == ["run-1"]
    assert not blocks_work(settings)


def test_every_listed_model_is_measured_and_old_total_rates_stay_until_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each listed model of a CLI is measured; a model left out keeps its old total-token rate."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    old = {
        "cli": "claude",
        "limit": "weekly",
        "model": "anthropic/claude-haiku-4.5",
        "percent_per_million_tokens": 90.0,
    }
    path = state_path(settings)
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": [old]})
    plan = ScriptedPlan()
    calibrator = fake_calibrator(
        settings, plan=plan, pairs=[("claude", CLAUDE_MODEL), ("claude", "anthropic/claude-opus-4.6")]
    )

    calibrator.start()
    calibrator.join(5)

    state = read_state(path)
    assert state["status"] == "done"
    assert old in state["rates"]
    assert {rate["model"] for rate in state["rates"] if rate.get("method") == "kinds"} == {
        CLAUDE_MODEL,
        "anthropic/claude-opus-4.6",
    }


def test_a_model_left_out_of_a_later_calibration_seeds_with_its_own_ratios(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later calibration refits the CLI's ratios; a model it did not measure keeps the ratios of its scale."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    path = state_path(settings)
    assert path is not None
    other = "anthropic/claude-opus-4.6"
    first = fake_calibrator(settings, pairs=[("claude", other)])
    first.start()
    first.join(5)
    [saved] = read_state(path)["rates"]
    assert saved["model"] == other

    monkeypatch.setitem(TRUE_RATIOS, "cache_read", 0.2)
    second = fake_calibrator(settings)
    second.start()
    second.join(5)

    state = read_state(path)
    assert state["status"] == "done"
    # The refit pulls toward the fixed prior, not the last fit, so it moves only part of the way.
    assert state["kind_ratios"]["claude"]["cache_read"] > saved["kind_ratios"]["cache_read"] * 1.2
    assert saved in state["rates"]
    assert calibration_state.seeded_calibration(settings, "claude", "weekly", [other]) == (
        pytest.approx(saved["percent_per_million_tokens"] / 1_000_000 / (1 - saved["error_bound"])),
        {
            kind: max(value, plan_calibration.PRIOR_RATIOS["claude"][kind])
            for kind, value in saved["kind_ratios"].items()
        },
    )


def test_a_run_created_after_the_first_list_is_cancelled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A submit that passed the gate before it closed creates its run late; the calibrator lists runs again."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    runs = FakeRuns()
    first_list = runs.list_active

    def list_active() -> list[dict[str, Any]]:
        """Return the runs, then let a late run appear after the first list.

        Returns:
            ``{id, label}`` entries.
        """
        found = first_list()
        if not any(run["id"] == "late" for run in runs.runs):
            runs.runs.append({"id": "late", "label": "Late run"})
        return found

    runs.list_active = list_active  # type: ignore[method-assign]
    calibrator = fake_calibrator(settings, runs=runs)

    calibrator.start()
    calibrator.join(5)

    assert calibrator.status()["status"] == "done"
    assert runs.cancelled == ["late"]


def test_a_second_start_is_refused_while_one_runs(tmp_path: Path) -> None:
    """Only one calibration runs at a time."""
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    plan.release.clear()
    calibrator = fake_calibrator(settings, plan=plan)

    calibrator.start()
    try:
        with pytest.raises(CalibrationBusyError):
            calibrator.start()
    finally:
        calibrator.cancel()
        plan.release.set()
        calibrator.join(5)


def test_a_start_is_refused_until_a_cancelled_calibration_thread_ends(tmp_path: Path) -> None:
    """A cancel opens the gate, but a new calibration waits until the old thread has ended."""
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    plan.release.clear()
    calibrator = fake_calibrator(settings, plan=plan)

    calibrator.start()
    assert plan.called.wait(5)
    calibrator.cancel()
    try:
        with pytest.raises(CalibrationBusyError):
            calibrator.start()
    finally:
        plan.release.set()
        calibrator.join(5)

    plan.release.clear()
    calibrator.start()
    try:
        assert plan.called.wait(5)
        assert calibrator.status()["status"] == "running"
    finally:
        calibrator.cancel()
        plan.release.set()
        calibrator.join(5)


def test_no_pair_to_measure_fails_before_quiet_mode(tmp_path: Path) -> None:
    """Without a signed-in CLI the calibration fails, keeps the old rates and stops nothing."""
    settings = _settings(tmp_path)
    old = {"cli": "claude", "limit": "weekly", "model": CLAUDE_MODEL, "percent_per_million_tokens": 90.0}
    path = state_path(settings)
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": [old]})
    procs = FakeProcesses([_cli(20, settings.claude_bin)])
    runs = FakeRuns([{"id": "run-1", "label": "My run"}])
    calibrator = fake_calibrator(settings, procs=procs, runs=runs, pairs=[])

    calibrator.start()
    calibrator.join(5)

    state = read_state(path)
    assert state["status"] == "failed"
    assert state["rates"] == [old]
    assert procs.signals == []
    assert runs.cancelled == []
    assert not blocks_work(settings)


def _cli(pid: int, exe: str, ppid: int = 1, args: tuple[str, ...] = ()) -> ProcessInfo:
    """Build one fake process.

    Args:
        pid: The process id.
        exe: The executable path.
        ppid: The parent id.
        args: The arguments.

    Returns:
        The process.
    """
    return ProcessInfo(pid=pid, ppid=ppid, exe=exe, args=args)


def test_quiet_mode_matches_cli_executables_only(tmp_path: Path) -> None:
    """Quiet mode stops CLI executables and spares the desktop app, editors, this backend and its parents."""
    settings = _settings(tmp_path)
    claude = settings.claude_bin
    older = str(Path(claude).with_name("2.1.300"))
    procs = FakeProcesses(
        [
            _cli(9, claude),  # The CLI session that started this backend.
            _cli(10, "/usr/bin/python3", ppid=9),  # This backend.
            _cli(20, claude),
            _cli(21, older),
            _cli(22, "/usr/local/bin/node", args=("node", claude, "--print")),
            _cli(30, "/Applications/Claude.app/Contents/MacOS/Claude"),
            _cli(31, "/Applications/Visual Studio Code.app/Contents/MacOS/Electron", args=("code", "claude")),
            _cli(32, "/usr/local/bin/node", args=("node", "/tmp/claude-helper.js")),
            _cli(33, str(tmp_path / "other" / "claude")),
        ]
    )
    quiet = QuietMode(settings, lister=procs.lister, killer=procs.killer, clock=FakeClock(), own_pid=10)

    victims = {proc.pid: cli for proc, cli in quiet.victims(procs.lister())}

    assert victims == {20: "claude", 21: "claude", 22: "claude"}


def test_match_cli_uses_the_real_path_when_argv_zero_is_a_bare_name(tmp_path: Path) -> None:
    """A CLI started as a bare ``claude`` matches by its real path; a bare name alone matches nothing."""
    settings = _settings(tmp_path)
    targets = {settings.claude_bin: "claude"}

    found = match_cli(_cli(20, settings.claude_bin, args=("claude", "--print")), targets, os.path.realpath)
    bare = match_cli(_cli(21, "claude", args=("claude", "--print")), targets, lambda path: settings.claude_bin)

    assert (found, bare) == ("claude", None)


def test_ps_listing_takes_the_libproc_path_and_falls_back_to_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``ps`` lister uses the libproc path when it answers, else the command ``ps`` reports."""
    outputs = {
        "pid=,ppid=,comm=": " 20     1 claude\n 21     1 /usr/bin/python3\n",
        "pid=,args=": " 20 claude --print\n 21 /usr/bin/python3 main.py\n",
    }

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        """Answer one fake ``ps`` call.

        Args:
            argv: The ``ps`` command.
            **_: Ignored ``subprocess.run`` options.

        Returns:
            The canned output.
        """
        return subprocess.CompletedProcess(argv, 0, stdout=outputs[argv[-1]])

    monkeypatch.setattr(plan_calibration.subprocess, "run", fake_run)
    monkeypatch.setattr(plan_calibration, "_pid_path", {20: "/opt/claude/versions/2.1.325"}.get)

    procs = plan_calibration._ps_processes()

    assert procs == [
        ProcessInfo(20, 1, "/opt/claude/versions/2.1.325", ("claude", "--print")),
        ProcessInfo(21, 1, "/usr/bin/python3", ("/usr/bin/python3", "main.py")),
    ]


@pytest.mark.skipif(plan_calibration._LIBPROC is None, reason="libproc is macOS only")
def test_pid_path_reads_the_real_executable_of_an_own_child() -> None:
    """``proc_pidpath`` gives the absolute executable of a harmless child this test starts."""
    child = subprocess.Popen(["sleep", "30"])
    try:
        path = plan_calibration._pid_path(child.pid)
    finally:
        child.terminate()
        child.wait(5)

    assert path is not None
    assert os.path.realpath(path) == os.path.realpath(shutil.which("sleep") or "")


def test_a_sweep_waits_for_a_calibrator_spawn_to_be_noted(tmp_path: Path) -> None:
    """A sweep that runs while a calibrator CLI starts sees it only after it is noted, so it spares it."""
    settings = _settings(tmp_path)
    procs = FakeProcesses([])
    quiet = QuietMode(settings, lister=procs.lister, killer=procs.killer, clock=FakeClock(), own_pid=10)
    spawned = threading.Event()
    noted = threading.Event()

    def spawn() -> None:
        """Start a fake calibrator CLI, let a sweep try to run, then note it."""
        with calibrator_bypass(), calibration_state.spawn_guard(settings):
            procs.add(_cli(500, settings.claude_bin))
            spawned.set()
            time.sleep(0.1)
            note_started(500)
            noted.set()

    spawner = threading.Thread(target=spawn)
    spawner.start()
    assert spawned.wait(5)
    quiet.sweep()
    spawner.join(5)

    assert noted.is_set()
    assert procs.signals == []


def test_spawn_guard_holds_the_lock_and_refuses_other_spawns_while_a_calibration_runs(tmp_path: Path) -> None:
    """Every spawn holds the lock; while a calibration runs only the calibrator's spawn passes."""
    settings = _settings(tmp_path)
    with calibration_state.spawn_guard(settings):
        assert calibration_state.spawn_lock.locked()
    _running(settings)

    with pytest.raises(calibration_state.CalibrationInProgressError), calibration_state.spawn_guard(settings):
        pytest.fail("a spawn outside the bypass ran while a calibration runs")
    assert not calibration_state.spawn_lock.locked()
    with calibrator_bypass(), calibration_state.spawn_guard(settings):
        assert calibration_state.spawn_lock.locked()


def test_a_spawn_that_waits_for_a_sweep_sees_the_calibration_start(tmp_path: Path) -> None:
    """A call that passed the gate before the calibration started is refused when its spawn gets the lock."""
    settings = _settings(tmp_path)
    outcome: list[str] = []

    def spawn() -> None:
        """Try a spawn outside the bypass."""
        try:
            with calibration_state.spawn_guard(settings):
                outcome.append("spawned")
        except calibration_state.CalibrationInProgressError:
            outcome.append("refused")

    with calibration_state.spawn_lock:
        spawner = threading.Thread(target=spawn)
        spawner.start()
        time.sleep(0.05)
        _running(settings)
    spawner.join(5)

    assert outcome == ["refused"]


def test_watchdog_stops_a_late_process_and_spares_calibrator_children(tmp_path: Path) -> None:
    """A CLI that starts during quiet mode is stopped; the calibrator's own CLI and its children are not."""
    settings = _settings(tmp_path)
    claude = settings.claude_bin
    procs = FakeProcesses([_cli(20, claude)])
    clock = FakeClock(step=0.0)
    quiet = QuietMode(
        settings, lister=procs.lister, killer=procs.killer, clock=clock, own_pid=10, interval=0.01, grace=5.0
    )
    with calibrator_bypass():
        note_started(500)
    procs.add(_cli(500, claude))
    procs.add(_cli(501, claude, ppid=500))

    quiet.start()
    try:
        assert procs.signals == [(20, signal.SIGTERM)]
        procs.killed.clear()
        procs.add(_cli(700, claude))
        assert procs.killed.wait(5)
        assert _wait_for(lambda: (700, signal.SIGTERM) in procs.signals)
        clock.now += timedelta(seconds=6)
        assert _wait_for(lambda: {(20, signal.SIGKILL), (700, signal.SIGKILL)} <= set(procs.signals))
    finally:
        quiet.stop()
    assert procs.signalled() == {20, 700}


def test_a_stop_before_the_start_stops_nothing(tmp_path: Path) -> None:
    """A cancel that lands before quiet mode starts leaves the user's CLI sessions alone."""
    settings = _settings(tmp_path)
    procs = FakeProcesses([_cli(20, settings.claude_bin)])
    quiet = QuietMode(settings, lister=procs.lister, killer=procs.killer, clock=FakeClock(), own_pid=10, interval=0.01)

    quiet.stop()
    quiet.start()
    time.sleep(0.1)

    assert procs.signals == []


def test_note_started_records_only_inside_the_bypass() -> None:
    """Other callers' CLI processes stay unknown, so quiet mode stops them."""
    note_started(1)
    with calibrator_bypass():
        note_started(2)

    assert calibration_state.started_pids() == {2}


def test_failure_releases_quiet_mode(tmp_path: Path) -> None:
    """A failed CLI call marks the calibration failed, stops the watchdog and opens the gate."""
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    plan.fail = True
    procs = FakeProcesses([])
    calibrator = fake_calibrator(settings, plan=plan, procs=procs)

    calibrator.start()
    calibrator.join(5)

    assert calibrator.status()["status"] == "failed"
    assert not blocks_work(settings)
    procs.add(_cli(800, settings.claude_bin))
    time.sleep(0.4)
    assert procs.signals == []
    assert calibration_state.started_pids() == set()


def test_cancel_releases_quiet_mode(tmp_path: Path) -> None:
    """A cancel opens the gate at once and the ending calibration does not close it again."""
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    plan.release.clear()
    procs = FakeProcesses([])
    calibrator = fake_calibrator(settings, plan=plan, procs=procs)

    calibrator.start()
    assert plan.called.wait(5)
    assert blocks_work(settings)

    calibrator.cancel()
    assert not blocks_work(settings)
    plan.release.set()
    calibrator.join(5)

    assert calibrator.status()["status"] == "idle"
    procs.add(_cli(800, settings.claude_bin))
    time.sleep(0.4)
    assert procs.signals == []


def test_a_cancel_in_the_last_batch_of_a_pair_cancels_no_later_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pair that ends normally after a cancel starts no next pair, so a run the user starts later stays."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    good = plan.quotas
    runs = FakeRuns()
    reads = 0

    def read() -> dict[str, dict[str, Any]]:
        """Give the start reading, then fail; the last failed read of the pair cancels and starts a user run.

        Returns:
            The plan's quotas, or a failed read.
        """
        nonlocal reads
        reads += 1
        if reads == 1:
            return good()
        if reads == 1 + plan_calibration.MAX_FAILED_READS:
            calibrator.cancel()
            runs.runs.append({"id": "after-cancel", "label": "Started after the cancel"})
        return {"claude": {"status": "unavailable"}}

    plan.quotas = read  # type: ignore[method-assign]
    calibrator = fake_calibrator(
        settings, plan=plan, runs=runs, pairs=[("claude", CLAUDE_MODEL), ("claude", "anthropic/claude-opus-4.6")]
    )

    calibrator.start()
    calibrator.join(5)

    assert runs.cancelled == []
    status = calibrator.status()
    assert status["status"] == "idle"
    assert status["rates"] == []


def test_a_cancel_before_the_first_run_cancel_cancels_no_run(tmp_path: Path) -> None:
    """A cancel during the CLI probe ends the calibration before it cancels any run."""
    settings = _settings(tmp_path)
    plan = ScriptedPlan()
    procs = FakeProcesses([])
    runs = FakeRuns()
    runs.runs.append({"id": "user-run", "label": "kept"})
    box: dict[str, PlanCalibrator] = {}

    def pairs() -> list[tuple[str, str]]:
        """Cancel the calibration, as a user does while the probe runs.

        Returns:
            One pair to measure.
        """
        box["calibrator"].cancel()
        return [("claude", CLAUDE_MODEL)]

    calibrator = PlanCalibrator(
        settings,
        CalibrationDeps(
            runs=runs,
            lister=procs.lister,
            killer=procs.killer,
            clock=FakeClock(),
            call=plan.call,
            read_quotas=plan.quotas,
            pairs=pairs,
            own_pid=10,
        ),
    )
    box["calibrator"] = calibrator

    calibrator.start()
    calibrator.join(5)

    assert calibrator.status()["status"] == "idle"
    assert runs.cancelled == []
    assert procs.signals == []


def test_stale_running_state_at_startup_becomes_failed(tmp_path: Path) -> None:
    """A restart that finds ``running`` marks it failed, so the gate does not stay closed."""
    settings = _settings(tmp_path)
    path = state_path(settings)
    path.parent.mkdir(parents=True)
    write_state(path, {"status": "running", "started_at": _START.isoformat()})
    assert blocks_work(settings)

    assert recover_stale(settings) is True

    assert read_state(path)["status"] == "failed"
    assert not blocks_work(settings)
    assert recover_stale(settings) is False


def test_schedule_starts_a_calibration_when_due(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler starts a calibration once ``next_run_at`` passes, and moves it on."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    clock = FakeClock(step=0.0)
    calibrator = fake_calibrator(settings, clock=clock)
    scheduler = CalibrationScheduler(settings, calibrator, clock=clock)

    # The rule that scheduled optimization reruns use: every 3 days at 09:00 UTC, counted from today.
    calibrator.set_schedule(ScheduleRule(frequency="daily", every=3, time="09:00", timezone="UTC"))
    first = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    assert read_state(state_path(settings))["next_run_at"] == first.isoformat()
    assert scheduler.tick() is False

    clock.now = first + timedelta(seconds=1)
    assert scheduler.tick() is True
    calibrator.join(5)

    state = read_state(state_path(settings))
    assert state["status"] == "done"
    assert state["next_run_at"] == datetime(2026, 12, 4, 9, 0, tzinfo=UTC).isoformat()
    assert scheduler.tick() is False


def test_a_manual_start_before_the_days_slot_moves_the_next_run_to_the_next_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A calibration started by hand before the day's slot leaves no second run on that day."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    clock = FakeClock(step=0.0)
    calibrator = fake_calibrator(settings, clock=clock)
    calibrator.set_schedule(ScheduleRule(frequency="daily", time="09:00", timezone="UTC"))

    clock.now = datetime(2026, 12, 4, 8, 30, tzinfo=UTC)
    calibrator.start()
    calibrator.join(5)

    path = state_path(settings)
    assert path is not None
    assert read_state(path)["next_run_at"] == datetime(2026, 12, 5, 9, 0, tzinfo=UTC).isoformat()


def test_a_schedule_saved_after_a_manual_start_skips_the_rest_of_that_day(tmp_path: Path) -> None:
    """Saving a later time on the day of a manual start does not add a second calibration that day."""
    settings = _settings(tmp_path)
    clock = FakeClock(step=0.0)
    calibrator = fake_calibrator(settings, clock=clock)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    write_state(path, {"status": "done", "started_at": datetime(2026, 12, 4, 8, 0, tzinfo=UTC).isoformat()})

    clock.now = datetime(2026, 12, 4, 8, 10, tzinfo=UTC)
    calibrator.set_schedule(ScheduleRule(frequency="daily", time="10:00", timezone="UTC"))

    assert read_state(path)["next_run_at"] == datetime(2026, 12, 5, 10, 0, tzinfo=UTC).isoformat()


def test_a_run_that_ends_after_midnight_moves_the_next_run_past_its_finish_day(tmp_path: Path) -> None:
    """A run that crosses midnight leaves no scheduled run on the day it ended."""
    settings = _settings(tmp_path)
    clock = FakeClock(datetime(2026, 12, 2, 2, 0, tzinfo=UTC), step=0.0)
    calibrator = fake_calibrator(settings, clock=clock)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    write_state(
        path,
        {
            "status": "running",
            "schedule": ScheduleRule(frequency="daily", time="09:00", timezone="UTC").model_dump(),
            "started_at": datetime(2026, 12, 1, 22, 0, tzinfo=UTC).isoformat(),
            "next_run_at": datetime(2026, 12, 2, 9, 0, tzinfo=UTC).isoformat(),
        },
    )

    calibrator.cancel()

    assert read_state(path)["next_run_at"] == datetime(2026, 12, 3, 9, 0, tzinfo=UTC).isoformat()


def test_a_restart_days_after_a_stopped_run_keeps_the_stored_next_run(tmp_path: Path) -> None:
    """No one knows when the stopped run ended, so recovery sets no finish time and keeps the slot that start() set."""
    settings = _settings(tmp_path)
    path = state_path(settings)
    assert path is not None
    path.parent.mkdir(parents=True)
    stored = datetime(2026, 12, 2, 9, 0, tzinfo=UTC).isoformat()
    write_state(
        path,
        {
            "status": "running",
            "schedule": ScheduleRule(frequency="daily", time="09:00", timezone="UTC").model_dump(),
            "started_at": datetime(2026, 12, 1, 9, 0, tzinfo=UTC).isoformat(),
            "next_run_at": stored,
        },
    )

    assert recover_stale(settings) is True

    state = read_state(path)
    assert state["status"] == "failed"
    assert state["next_run_at"] == stored
    assert state.get("finished_at") is None


def test_a_stored_schedule_holds_at_most_one_calibration_a_day(tmp_path: Path) -> None:
    """Single-check changes move to the rule's time, and past ones are dropped, so no date runs twice."""
    settings = _settings(tmp_path)
    calibrator = fake_calibrator(settings, clock=FakeClock(step=0.0))

    calibrator.set_schedule(
        ScheduleRule(
            frequency="daily",
            time="09:00",
            timezone="UTC",
            extra=["2026-12-05T10:00", "2026-12-05T11:00", "2026-11-01T10:00"],
            skip=["2026-12-06T08:00"],
        )
    )

    path = state_path(settings)
    assert path is not None
    stored = read_state(path)["schedule"]
    assert stored["extra"] == ["2026-12-05T09:00"]
    assert stored["skip"] == ["2026-12-06T09:00"]


def test_a_saved_interval_reads_as_a_daily_rule() -> None:
    """A state saved before rules existed keeps its repeat as a daily rule."""
    rule = schedule_rule({"interval_days": 7})

    assert rule == ScheduleRule(frequency="daily", every=7)
    assert schedule_rule({"interval_days": 7, "next_run_at": "2026-12-05T14:30:00+00:00"}) == ScheduleRule(
        frequency="daily", every=7, time="14:30"
    )
    assert schedule_rule({"interval_days": None}) is None
    assert (
        next_run_at({"interval_days": 7, "schedule_set_at": _START.isoformat()}, _START)
        == datetime(2026, 12, 5, 9, 0, tzinfo=UTC).isoformat()
    )


def test_no_schedule_never_starts(tmp_path: Path) -> None:
    """A cleared schedule starts nothing."""
    settings = _settings(tmp_path)
    clock = FakeClock(step=0.0)
    calibrator = fake_calibrator(settings, pairs=[], clock=clock)
    calibrator.set_schedule(ScheduleRule(frequency="daily"))
    calibrator.set_schedule(None)
    clock.now = _START + timedelta(days=10)

    assert CalibrationScheduler(settings, calibrator, clock=clock).tick() is False
    assert read_state(state_path(settings))["next_run_at"] is None


def test_would_stop_previews_runs_and_cli_processes(tmp_path: Path) -> None:
    """The status lists what quiet mode would stop, without stopping it."""
    settings = _settings(tmp_path)
    procs = FakeProcesses([_cli(20, settings.claude_bin), _cli(30, "/Applications/Claude.app/Contents/MacOS/Claude")])
    calibrator = fake_calibrator(settings, procs=procs, runs=FakeRuns([{"id": "run-1", "label": "My run"}]))

    status = calibrator.status()

    assert status["status"] == "idle"
    assert status["would_stop"] == [
        {"kind": "skynet_run", "label": "My run", "pid": None, "session": None},
        {"kind": "cli_process", "label": "claude", "pid": 20, "session": None},
    ]
    assert procs.signals == []


def test_would_stop_leaves_out_this_backends_own_cli_children(tmp_path: Path) -> None:
    """A quota probe or a run's call that this backend started is not a user session in the preview."""
    settings = _settings(tmp_path)
    procs = FakeProcesses(
        [
            _cli(10, "/usr/bin/python3"),  # This backend.
            _cli(11, "/usr/bin/python3", ppid=10),  # Its reload worker.
            _cli(12, settings.claude_bin, ppid=11),  # A probe the worker started.
            _cli(20, settings.claude_bin),
        ]
    )
    calibrator = fake_calibrator(settings, procs=procs)

    assert calibrator.status()["would_stop"] == [
        {"kind": "cli_process", "label": "claude", "pid": 20, "session": None},
    ]


def test_would_stop_summarizes_each_cli_session_and_reads_only_their_chats(tmp_path: Path) -> None:
    """A CLI stop carries its chat summary, and only a listed stop's chat can be read."""
    settings = _settings(tmp_path)
    roots = fake_roots(tmp_path / "home")
    write_claude_session(roots, 20, CLAUDE_CHAT)
    (roots.claude / "sessions" / "30.json").write_text((roots.claude / "sessions" / "20.json").read_text())
    procs = FakeProcesses([_cli(20, settings.claude_bin), _cli(30, "/Applications/Claude.app/Contents/MacOS/Claude")])
    sessions = CliSessions(roots, open_files=lambda pid: [])
    calibrator = fake_calibrator(settings, procs=procs, sessions=sessions)

    (stop,) = calibrator.status()["would_stop"]

    assert stop["pid"] == 20
    assert stop["session"]["title"] == "Fix the bug"
    assert stop["session"]["message_count"] == 6
    chat = calibrator.session_chat(20)
    assert chat is not None
    assert chat["total"] == 6
    assert calibrator.session_chat(30) is None
    assert calibrator.session_chat(99) is None
    assert calibrator.claude_session_id(20) == "11111111-2222-3333-4444-555555555555"
    assert calibrator.claude_session_id(30) is None
    assert calibrator.claude_session_id(99) is None
    assert procs.signals == []


def test_session_routes_refuse_this_backends_own_cli_children(tmp_path: Path) -> None:
    """A probe this backend started has no readable chat and no session id to open."""
    settings = _settings(tmp_path)
    roots = fake_roots(tmp_path / "home")
    write_claude_session(roots, 12, CLAUDE_CHAT)
    procs = FakeProcesses(
        [
            _cli(10, "/usr/bin/python3"),  # This backend.
            _cli(12, settings.claude_bin, ppid=10),  # A probe it started.
        ]
    )
    sessions = CliSessions(roots, open_files=lambda pid: [])
    calibrator = fake_calibrator(settings, procs=procs, sessions=sessions)

    assert calibrator.session_chat(12) is None
    assert calibrator.claude_session_id(12) is None


def test_would_stop_keeps_only_the_scans_of_current_cli_sessions(tmp_path: Path) -> None:
    """A status call drops the chat scan of a CLI process that is gone."""
    settings = _settings(tmp_path)
    roots = fake_roots(tmp_path / "home")
    first = write_claude_session(roots, 20, CLAUDE_CHAT)
    record = json.loads((roots.claude / "sessions" / "20.json").read_text())
    other = "66666666-7777-8888-9999-000000000000"
    (roots.claude / "sessions" / "30.json").write_text(json.dumps({**record, "pid": 30, "sessionId": other}))
    second = first.with_name(f"{other}.jsonl")
    second.write_bytes(first.read_bytes())
    procs = FakeProcesses([_cli(20, settings.claude_bin), _cli(30, settings.claude_bin)])
    sessions = CliSessions(roots, open_files=lambda pid: [])
    calibrator = fake_calibrator(settings, procs=procs, sessions=sessions)

    assert len(calibrator.status()["would_stop"]) == 2
    assert set(sessions._scans) == {first, second}
    procs.procs = [_cli(30, settings.claude_bin)]

    assert len(calibrator.status()["would_stop"]) == 1
    assert set(sessions._scans) == {second}


def _running(settings: Settings) -> None:
    """Write a ``running`` calibration state.

    Args:
        settings: Settings with ``local_state_dir``.
    """
    path = state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_state(path, {"status": "running"})


def test_dispatch_is_refused_while_a_calibration_runs(tmp_path: Path) -> None:
    """The CLI dispatcher answers 409 ``calibration.in_progress`` and runs no CLI."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    settings = local_settings(tmp_path)
    _running(settings)

    result = CliDispatcher(None, "claude", CLAUDE_MODEL, "agent", settings).dispatch(
        "/chat/completions", {"model": CLAUDE_MODEL, "messages": [{"role": "user", "content": "ping"}]}
    )

    assert result.status == 409
    assert IN_PROGRESS_KEY in result.body.decode()
    assert not (tmp_path / "claude.log").exists()


def test_a_dispatch_that_passed_the_gate_is_refused_at_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that passed the dispatch gate just before a calibration started gets the same 409 and runs no CLI."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    settings = local_settings(tmp_path)
    _running(settings)
    monkeypatch.setattr(cli_dispatch, "blocks_work", lambda _settings: False)

    result = CliDispatcher(None, "claude", CLAUDE_MODEL, "agent", settings).dispatch(
        "/chat/completions", {"model": CLAUDE_MODEL, "messages": [{"role": "user", "content": "ping"}]}
    )

    assert result.status == 409
    assert json.loads(result.body)["error"]["code"] == IN_PROGRESS_KEY
    assert not (tmp_path / "claude.log").exists()


def test_quota_spawns_are_refused_while_a_calibration_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The claude sign-in refresh and the codex quota session start no CLI outside the bypass."""
    settings = _settings(tmp_path)
    _running(settings)
    cli_quota.clear_quota_cache()

    def no_spawn(*args: Any, **kwargs: Any) -> None:
        """Fail the test if a CLI would start.

        Args:
            *args: Popen arguments.
            **kwargs: Popen keyword arguments.
        """
        del args, kwargs
        pytest.fail("a quota CLI started while a calibration runs")

    monkeypatch.setattr(cli_quota.subprocess, "Popen", no_spawn)
    try:
        assert cli_quota.refresh_claude_sign_in(settings) is False
        assert cli_quota._codex_requests(settings, [{"id": 2, "method": "account/rateLimits/read"}]) == {}
    finally:
        cli_quota.clear_quota_cache()


def test_calibrator_calls_pass_the_gate_and_are_noted(tmp_path: Path) -> None:
    """Inside the bypass the calibrator's real call path runs the (fake) CLI and notes its process."""
    fake_cli(tmp_path, "claude", printing(CLAUDE_SUCCESS))
    settings = local_settings(tmp_path)
    _running(settings)

    with calibrator_bypass():
        usage = plan_calibration._dispatch_caller(settings)("claude", CLAUDE_MODEL, "ping")

    assert sum(plan_share.usage_kinds(usage).values()) == 2 + 2275 + 649 + 4
    assert len(calibration_state.started_pids()) == 1
    assert (tmp_path / "claude.log").exists()


def test_the_gate_is_open_outside_local_mode(tmp_path: Path) -> None:
    """Hosted deployments never read the calibration state."""
    settings = _settings(tmp_path, local_mode=False)
    _running(settings)

    assert not blocks_work(settings)


def _rates(settings: Settings, *rates: tuple[str, str, str, float]) -> None:
    """Save calibration rates.

    Args:
        settings: Settings with ``local_state_dir``.
        *rates: ``(cli, limit, model, percent per million tokens)`` entries.
    """
    path = state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_state(
        path,
        {
            "status": "done",
            "rates": [
                {"cli": cli, "limit": limit, "model": model, "percent_per_million_tokens": rate}
                for cli, limit, model, rate in rates
            ],
        },
    )


def test_seeded_rate_prefers_the_runs_model_and_falls_back_to_the_highest(tmp_path: Path) -> None:
    """A run's own model wins; another model's run gets the highest rate for the CLI and limit."""
    settings = _settings(tmp_path)
    _rates(
        settings,
        ("claude", "weekly", "anthropic/claude-sonnet-4.6", 100.0),
        ("claude", "weekly", "anthropic/claude-opus-4.6", 300.0),
        ("claude", "model:Sonnet", "anthropic/claude-sonnet-4.6", 250.0),
    )

    assert seeded_calibration(settings, "claude", "weekly", ["anthropic/claude-sonnet-4.6"]) == (
        pytest.approx(1e-4),
        None,
    )
    assert seeded_calibration(settings, "claude", "weekly", ["anthropic/claude-haiku-5.5"]) == (
        pytest.approx(3e-4),
        None,
    )
    assert seeded_calibration(settings, "claude", "model:sonnet") == (pytest.approx(2.5e-4), None)
    assert seeded_calibration(settings, "codex", "weekly") is None


def test_seeded_share_draws_from_the_first_token_and_keeps_the_lower_rate(tmp_path: Path) -> None:
    """A seeded share counts its draw before the plan moves; a lower learned rate then wins."""
    settings = _settings(tmp_path)
    _rates(settings, ("claude", "weekly", CLAUDE_MODEL, 100.0))
    quotas = {"claude": {"status": "ok", "windows": [{"window": "7d", "used_percent": 40.0}], "models": []}}

    plan_share.register_run(
        settings, "budget-1", [{"cli": "claude", "limit": "weekly", "percent": 5.0}], quotas, [("claude", CLAUDE_MODEL)]
    )
    [state] = plan_share.read_run(settings, "budget-1")["shares"]
    assert state["seeded_rate"] == pytest.approx(1e-4)

    state["tokens"] = 1_000
    assert plan_share.draw_percent(state) == pytest.approx(0.1)

    state["tokens"] = 20_000
    plan_share.observe(state, {"used_percent": 41.0})
    state["tokens"] = 40_000
    plan_share.observe(state, {"used_percent": 42.0})
    assert state["min_rate"] == pytest.approx(5e-5)
    assert plan_share.draw_percent(state) == pytest.approx(2.0)


def test_a_share_without_calibration_is_not_seeded(tmp_path: Path) -> None:
    """With no saved rate the meter starts as before: no draw until the plan moves."""
    settings = _settings(tmp_path)
    quotas = {"claude": {"status": "ok", "windows": [{"window": "7d", "used_percent": 40.0}], "models": []}}

    plan_share.register_run(settings, "budget-1", [{"cli": "claude", "limit": "weekly", "percent": 5.0}], quotas)
    [state] = plan_share.read_run(settings, "budget-1")["shares"]
    state["tokens"] = 1_000

    assert state["seeded_rate"] is None
    assert plan_share.draw_percent(state) == 0.0


def test_state_file_is_json(tmp_path: Path) -> None:
    """The state file is plain JSON that the Mac app and a second process can read."""
    settings = _settings(tmp_path)
    fake_calibrator(settings).set_schedule(ScheduleRule(frequency="weekly", weekdays=[2]))

    document = json.loads(state_path(settings).read_text(encoding="utf-8"))

    assert document["schedule"]["weekdays"] == [2]


def test_the_calibration_caller_runs_a_whole_batch_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real caller lifts the CLI pool to one batch and turns off fallback."""
    seen: list[Settings] = []

    class _Result:
        """A 200 answer with usage."""

        status = 200
        body = json.dumps({"usage": {"total_tokens": 7}}).encode()

    class _Dispatcher:
        """Records the settings it gets."""

        def __init__(self, _db: object, _cli: str, _model: str, _role: str, settings: Settings) -> None:
            """Keep the settings.

            Args:
                _db: Unused.
                _cli: Unused.
                _model: Unused.
                _role: Unused.
                settings: The settings to record.
            """
            seen.append(settings)

        def dispatch(self, _path: str, _body: dict[str, Any]) -> _Result:
            """Answer 200.

            Args:
                _path: Unused.
                _body: Unused.

            Returns:
                The 200 answer.
            """
            return _Result()

    monkeypatch.setattr(plan_calibration, "CliDispatcher", _Dispatcher)
    settings = local_settings(tmp_path).model_copy(update={"cli_max_concurrency": 2, "cli_fallback_order": "codex"})

    assert plan_calibration._dispatch_caller(settings)("claude", CLAUDE_MODEL, "ping") == {"total_tokens": 7}
    assert seen[0].cli_max_concurrency == plan_calibration.CALLS_IN_FLIGHT
    assert seen[0].cli_fallback_order == ""
