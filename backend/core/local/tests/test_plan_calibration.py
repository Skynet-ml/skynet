"""Tests for the pre-run plan calibration: the rate, quiet mode, the gate, the schedule and the seeded meter.

Every test uses a fake process list, a fake killer and a fake or scripted
CLI. A real quiet mode stops every claude and codex session on the machine,
so no test here may use the real lister, killer or CLI.
"""

from __future__ import annotations

import json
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
    seeded_rate,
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
    match_cli,
    measure_pair,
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


class ScriptedPlan:
    """A CLI and its plan: each call spends tokens, and the plan shows whole percent points."""

    def __init__(self, *, tokens_per_call: int = 100, weekly: tuple[int, int, int] = (40, 10_000, 7_000)) -> None:
        """Set the plan's hidden arithmetic.

        Args:
            tokens_per_call: Tokens each call reports.
            weekly: ``(start percent, tokens per point, tokens already spent in the current point)``.
        """
        self.tokens_per_call = tokens_per_call
        self.weekly = weekly
        self.model: tuple[str, int, int, int] | None = None
        self.tokens = 0
        self.lock = threading.Lock()
        self.release = threading.Event()
        self.release.set()
        self.called = threading.Event()
        self.fail = False

    def call(self, cli: str, model: str, prompt: str) -> int:
        """Make one fake CLI call.

        Args:
            cli: The CLI.
            model: The model slug.
            prompt: The prompt.

        Returns:
            The call's tokens.

        Raises:
            RuntimeError: When the plan is set to fail.
        """
        del cli, model, prompt
        self.called.set()
        self.release.wait(5)
        if self.fail:
            raise RuntimeError("the CLI failed")
        with self.lock:
            self.tokens += self.tokens_per_call
        return self.tokens_per_call

    def quotas(self) -> dict[str, dict[str, Any]]:
        """Read the plan as whole percent points.

        Returns:
            ``{"claude": quota}`` in :func:`read_cli_quotas` shape.
        """
        start, per_point, spent = self.weekly
        with self.lock:
            tokens = self.tokens
        models = []
        if self.model is not None:
            name, m_start, m_per_point, m_spent = self.model
            models.append({"name": name, "used_percent": float(m_start + (m_spent + tokens) // m_per_point)})
        return {
            "claude": {
                "status": "ok",
                "windows": [{"window": "7d", "used_percent": float(start + (spent + tokens) // per_point)}],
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


def test_rate_counts_tokens_from_tick_to_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rate uses only the tokens between two ticks, so the hidden part of the first point is left out."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan()
    plan.model = ("Sonnet", 10, 4_000, 800)

    rates, conclusive = measure_pair(
        "claude",
        CLAUDE_MODEL,
        call=plan.call,
        read_quotas=plan.quotas,
        clock=FakeClock(),
        cancelled=threading.Event(),
    )

    assert conclusive is True
    by_limit = {rate["limit"]: rate for rate in rates}
    # 1 point per 10,000 tokens and per 4,000 tokens; a start-to-tick count
    # would give 1 point per 3,200 tokens for the weekly limit.
    assert by_limit["weekly"]["percent_per_million_tokens"] == pytest.approx(100.0)
    assert by_limit["model:Sonnet"]["percent_per_million_tokens"] == pytest.approx(250.0)
    assert {rate["cli"] for rate in rates} == {"claude"}
    assert {rate["model"] for rate in rates} == {CLAUDE_MODEL}


def test_a_reset_between_ticks_starts_the_count_again() -> None:
    """A drop in the reading is a weekly reset; the next two ticks give the rate."""
    edge = plan_calibration._Edge("weekly")
    edge.update(40.0, 0)
    edge.update(41.0, 1_000)
    edge.update(0.0, 2_000)
    edge.update(1.0, 5_000)
    edge.update(2.0, 15_000)

    assert edge.rate == pytest.approx(1 / 10_000)


def test_a_pair_that_hits_the_token_bound_is_inconclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reading that does not tick twice within the bound gives no rate."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(plan_calibration, "MAX_PAIR_TOKENS", 2_000)
    plan = ScriptedPlan(weekly=(40, 1_000_000, 0))

    rates, conclusive = measure_pair(
        "claude", CLAUDE_MODEL, call=plan.call, read_quotas=plan.quotas, clock=FakeClock(), cancelled=threading.Event()
    )

    assert (rates, conclusive) == ([], False)
    assert plan.tokens == 2_000


def test_a_pair_stops_when_any_limit_rises_by_the_point_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fast limit that reaches the budget ends the pair, even when a slow limit has no rate yet."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(weekly=(40, 1_000_000, 0))
    # One point per 100 tokens: one batch of four 100-token calls reads 4 points up.
    plan.model = ("Sonnet", 10, 100, 0)

    rates, conclusive = measure_pair(
        "claude", CLAUDE_MODEL, call=plan.call, read_quotas=plan.quotas, clock=FakeClock(), cancelled=threading.Event()
    )

    assert (rates, conclusive) == ([], False)
    assert plan.tokens == 400


def test_a_pair_that_hits_the_time_bound_is_inconclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    """The time bound ends a pair whose reading moves too slowly."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(weekly=(40, 1_000_000, 0))

    rates, conclusive = measure_pair(
        "claude",
        CLAUDE_MODEL,
        call=plan.call,
        read_quotas=plan.quotas,
        clock=FakeClock(step=600.0),
        cancelled=threading.Event(),
    )

    assert (rates, conclusive) == ([], False)


def test_a_codex_pair_runs_past_the_default_time_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex's slow whole-percent reading gets a longer time bound than other CLIs."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    spent: dict[str, int] = {}
    for cli in ("claude", "codex"):
        plan = ScriptedPlan(weekly=(40, 1_000_000_000, 0))

        rates, conclusive = measure_pair(
            cli,
            "openai/gpt-5.5" if cli == "codex" else CLAUDE_MODEL,
            call=plan.call,
            read_quotas=lambda plan=plan, cli=cli: {cli: plan.quotas()["claude"]},
            clock=FakeClock(step=60.0),
            cancelled=threading.Event(),
        )

        assert (rates, conclusive) == ([], False)
        spent[cli] = plan.tokens

    ratio = plan_calibration.MAX_PAIR_SECONDS_BY_CLI["codex"] / plan_calibration.MAX_PAIR_SECONDS
    assert spent["codex"] == pytest.approx(spent["claude"] * ratio, rel=0.1)


def test_a_pair_without_a_start_reading_spends_nothing() -> None:
    """A pair whose first quota read gives no reading ends inconclusive before any call."""
    plan = ScriptedPlan()

    rates, conclusive = measure_pair(
        "claude",
        CLAUDE_MODEL,
        call=plan.call,
        read_quotas=lambda: {"claude": {"status": "unavailable"}},
        clock=FakeClock(),
        cancelled=threading.Event(),
    )

    assert (rates, conclusive) == ([], False)
    assert plan.tokens == 0


def test_a_pair_ends_after_three_failed_reads_in_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the start reading, three failed quota reads in a row end the pair inconclusive."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan()
    reads = iter([plan.quotas()])

    rates, conclusive = measure_pair(
        "claude",
        CLAUDE_MODEL,
        call=plan.call,
        read_quotas=lambda: next(reads, {"claude": {"status": "unavailable"}}),
        clock=FakeClock(),
        cancelled=threading.Event(),
    )

    assert (rates, conclusive) == ([], False)
    assert plan.tokens == 3 * plan_calibration.CALLS_IN_FLIGHT * plan.tokens_per_call


def test_a_good_read_resets_the_failed_read_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed reads that are not in a row do not end the pair."""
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

    rates, conclusive = measure_pair(
        "claude", CLAUDE_MODEL, call=plan.call, read_quotas=read, clock=FakeClock(), cancelled=threading.Event()
    )

    assert conclusive is True
    assert [rate["limit"] for rate in rates] == ["weekly"]


def test_a_measured_limit_that_drops_out_of_the_reads_is_not_a_failed_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once a limit has its rate, its missing reading does not end the pair while another limit runs."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    plan = ScriptedPlan(weekly=(40, 1_000, 700))
    plan.model = ("Sonnet", 10, 4_000, 800)
    weekly_done = False

    def read() -> dict[str, dict[str, Any]]:
        """Leave the weekly window out of every read after the one that gives its rate.

        Returns:
            The plan's quotas.
        """
        nonlocal weekly_done
        quotas = plan.quotas()
        if weekly_done:
            quotas["claude"]["windows"] = []
        weekly_done = weekly_done or quotas["claude"]["windows"][0]["used_percent"] >= 42
        return quotas

    rates, conclusive = measure_pair(
        "claude", CLAUDE_MODEL, call=plan.call, read_quotas=read, clock=FakeClock(), cancelled=threading.Event()
    )

    assert conclusive is True
    assert {rate["limit"] for rate in rates} == {"weekly", "model:Sonnet"}


def test_inconclusive_calibration_keeps_the_old_rates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The final status is inconclusive and a pair without a new rate keeps its saved one."""
    monkeypatch.setattr(plan_calibration, "READ_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(plan_calibration, "MAX_PAIR_TOKENS", 2_000)
    settings = _settings(tmp_path)
    old = {"cli": "claude", "limit": "weekly", "model": CLAUDE_MODEL, "percent_per_million_tokens": 90.0}
    path = state_path(settings)
    path.parent.mkdir(parents=True)
    write_state(path, {"rates": [old]})
    calibrator = fake_calibrator(settings, plan=ScriptedPlan(weekly=(40, 1_000_000, 0)))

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
    assert [(rate["limit"], rate["percent_per_million_tokens"]) for rate in status["rates"]] == [("weekly", 100.0)]
    assert runs.cancelled == ["run-1"]
    assert not blocks_work(settings)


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

    assert recover_stale(settings, FakeClock()) is True

    assert read_state(path)["status"] == "failed"
    assert not blocks_work(settings)
    assert recover_stale(settings, FakeClock()) is False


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
    """The boot time is not when the run stopped, so recovery keeps the slot that start() set and it still runs."""
    settings = _settings(tmp_path)
    boot = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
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

    assert recover_stale(settings, FakeClock(boot, step=0.0)) is True

    state = read_state(path)
    assert state["status"] == "failed"
    assert state["next_run_at"] == stored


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
        tokens = plan_calibration._dispatch_caller(settings)("claude", CLAUDE_MODEL, "ping")

    assert tokens == 2 + 2275 + 649 + 4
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

    assert seeded_rate(settings, "claude", "weekly", ["anthropic/claude-sonnet-4.6"]) == pytest.approx(1e-4)
    assert seeded_rate(settings, "claude", "weekly", ["anthropic/claude-haiku-5.5"]) == pytest.approx(3e-4)
    assert seeded_rate(settings, "claude", "model:sonnet") == pytest.approx(2.5e-4)
    assert seeded_rate(settings, "codex", "weekly") is None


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

    assert plan_calibration._dispatch_caller(settings)("claude", CLAUDE_MODEL, "ping") == 7
    assert seen[0].cli_max_concurrency == plan_calibration.CALLS_IN_FLIGHT
    assert seen[0].cli_fallback_order == ""
