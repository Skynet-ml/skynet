"""Unit tests for core.worker.engine — lifecycle methods skipped by the prior agent.

Methods tested (no real subprocesses, no real multiprocessing.Queue):
  BackgroundWorker._drain_subprocess_events — drain loop against a fixed-event fake queue
  BackgroundWorker._terminate_run_process   — cancel-flag path and hard-kill timeout path
  BackgroundWorker.submit_job               — payload stored, job enqueued
  BackgroundWorker.dump_thread_stacks       — returns a string without raising
  get_worker                                — singleton contract, pending IDs enqueued
  reset_worker_for_tests                    — clears the module-level singleton
  BackgroundWorker._process_job             — run_completed / run_failed telemetry facts
  BackgroundWorker._sandbox_sweep_loop      — a failed sweep does not end the sweeper
  BackgroundWorker.park_job                 — frees the claim; a stale generation keeps it

Methods intentionally NOT tested here:
  start() / _worker_loop()                  — require real threads + real mp.Process
"""

from __future__ import annotations

import itertools
import queue
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, call, patch

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy.orm import Session

import core.worker.engine as engine_module
from core.exceptions import INFRASTRUCTURE_INTERRUPTION
from core.storage.base import JobStore
from core.storage.models import JobModel
from core.worker.constants import (
    EVENT_ERROR,
    EVENT_LOG,
    EVENT_PROGRESS,
    EVENT_RESULT,
)
from core.worker.engine import BackgroundWorker, get_worker, reset_worker_for_tests

from .conftest import FakeJobStore
from .mocks import REAL_RUN_PAYLOAD, fake_mp_process, make_mp_context, protect_dispatch
from .test_step_recovery import RUN, StepJobStore, _claim, _funded_run, make_sqlite_store


@pytest.fixture(autouse=True)
def _reset_global_worker() -> Iterator[None]:
    """Reset the module-level singleton before and after each test."""
    reset_worker_for_tests()
    yield
    reset_worker_for_tests()


@pytest.fixture
def store() -> FakeJobStore:
    """Yield a fresh in-memory job store for a test."""
    return FakeJobStore()


@pytest.fixture
def worker(store: FakeJobStore) -> BackgroundWorker:
    """Build an unstarted BackgroundWorker bound to the test store."""
    return BackgroundWorker(
        job_store=cast(JobStore, store),
        num_workers=2,
        poll_interval=1.0,
    )


def _make_fake_queue(*events: dict) -> queue.Queue:
    """Build a real ``queue.Queue`` prefilled with the given events."""
    q: queue.Queue = queue.Queue()
    for event in events:
        q.put(event)
    return q


def test_drain_returns_none_result_and_none_error_for_empty_queue(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """An empty queue yields ``(None, None, 0)``."""
    store.seed_job("opt-1")
    q = _make_fake_queue()

    result, error, drained = worker._drain_subprocess_events("opt-1", q)

    assert result is None
    assert error is None
    assert drained == 0


def test_drain_routes_progress_event_to_record_progress(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A progress event is forwarded to ``record_progress``."""
    store.seed_job("opt-1")
    q = _make_fake_queue({"type": EVENT_PROGRESS, "event": "iter_done", "metrics": {"score": 0.8}})

    worker._drain_subprocess_events("opt-1", q)

    assert len(store.record_progress_calls) == 1
    opt_id, evt_name, metrics = store.record_progress_calls[0]
    assert opt_id == "opt-1"
    assert evt_name == "iter_done"
    assert metrics == {"score": 0.8}


def test_drain_routes_log_event_to_append_log(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A log event is forwarded to ``append_log`` with parsed fields."""
    store.seed_job("opt-1")
    q = _make_fake_queue(
        {
            "type": EVENT_LOG,
            "timestamp": "2024-06-01T12:00:00+00:00",
            "level": "WARNING",
            "logger": "dspy.core",
            "message": "something happened",
        }
    )

    worker._drain_subprocess_events("opt-1", q)

    assert len(store.append_log_calls) == 1
    entry = store.append_log_calls[0]
    assert entry["level"] == "WARNING"
    assert entry["logger_name"] == "dspy.core"
    assert entry["message"] == "something happened"
    assert entry["timestamp"] is not None


def test_drain_parses_log_timestamp_to_datetime(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """ISO timestamp strings are parsed to UTC-aware ``datetime`` values."""
    store.seed_job("opt-1")
    q = _make_fake_queue(
        {
            "type": EVENT_LOG,
            "timestamp": "2024-01-01T00:00:00+00:00",
            "level": "INFO",
            "logger": "dspy",
            "message": "ts test",
        }
    )

    worker._drain_subprocess_events("opt-1", q)

    ts = store.append_log_calls[0]["timestamp"]
    assert isinstance(ts, datetime)
    assert ts.tzinfo is not None
    assert ts == datetime(2024, 1, 1, 0, 0, 0, tzinfo=UTC)


def test_drain_sets_log_timestamp_to_none_on_invalid_timestamp_string(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """An unparseable timestamp string falls back to ``None``."""
    store.seed_job("opt-1")
    q = _make_fake_queue(
        {
            "type": EVENT_LOG,
            "timestamp": "not-a-date",
            "level": "INFO",
            "logger": "dspy",
            "message": "bad ts",
        }
    )

    worker._drain_subprocess_events("opt-1", q)

    assert store.append_log_calls[0]["timestamp"] is None


def test_drain_returns_result_payload_from_result_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A ``result`` event surfaces its payload from the drain call."""
    store.seed_job("opt-1")
    payload = {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}
    q = _make_fake_queue({"type": EVENT_RESULT, "result": payload})

    result, error, _ = worker._drain_subprocess_events("opt-1", q)

    assert result == payload
    assert error is None


def test_drain_ignores_result_event_when_result_is_not_dict(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A non-dict ``result`` payload is ignored."""
    store.seed_job("opt-1")
    q = _make_fake_queue({"type": EVENT_RESULT, "result": "not-a-dict"})

    result, _error, _ = worker._drain_subprocess_events("opt-1", q)

    assert result is None


def test_drain_returns_error_payload_from_error_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """An ``error`` event surfaces its payload from the drain call."""
    store.seed_job("opt-1")
    q = _make_fake_queue({"type": EVENT_ERROR, "error": "boom", "traceback": "Traceback..."})

    result, error, _ = worker._drain_subprocess_events("opt-1", q)

    assert result is None
    assert error is not None
    assert error["error"] == "boom"
    assert error["traceback"] == "Traceback..."


def test_drain_processes_all_events_in_a_mixed_sequence(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Drain handles a mixed sequence of progress/log/result events."""
    store.seed_job("opt-1")
    q = _make_fake_queue(
        {"type": EVENT_PROGRESS, "event": "step_a", "metrics": {}},
        {"type": EVENT_LOG, "timestamp": None, "level": "INFO", "logger": "dspy", "message": "log line"},
        {"type": EVENT_RESULT, "result": {"val": 99}},
    )

    result, error, drained = worker._drain_subprocess_events("opt-1", q)

    assert result == {"val": 99}
    assert error is None
    assert drained == 3
    assert len(store.record_progress_calls) == 1
    assert len(store.append_log_calls) == 1


def test_drain_last_result_event_wins_when_multiple_present(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """The most recently seen result payload is the one returned."""
    store.seed_job("opt-1")
    q = _make_fake_queue(
        {"type": EVENT_RESULT, "result": {"val": 1}},
        {"type": EVENT_RESULT, "result": {"val": 2}},
    )

    result, _, _ = worker._drain_subprocess_events("opt-1", q)

    assert result == {"val": 2}


def test_drain_silently_ignores_unknown_event_types(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Drain silently ignores events of unknown ``type``."""
    store.seed_job("opt-1")
    q = _make_fake_queue({"type": "totally_unknown", "data": "ignored"})

    result, error, _ = worker._drain_subprocess_events("opt-1", q)

    assert result is None
    assert error is None
    assert store.record_progress_calls == []
    assert store.append_log_calls == []


def test_drain_swallows_record_progress_store_error(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Drain does not propagate exceptions from ``record_progress``."""
    store.seed_job("opt-1")
    store.record_progress = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("DB error"))  # type: ignore[method-assign]
    q = _make_fake_queue({"type": EVENT_PROGRESS, "event": "e", "metrics": {}})

    # Must not raise.
    worker._drain_subprocess_events("opt-1", q)


def test_drain_swallows_append_log_store_error(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Drain does not propagate exceptions from ``append_log``."""
    store.seed_job("opt-1")
    store.append_log = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("DB error"))  # type: ignore[method-assign]
    q = _make_fake_queue({"type": EVENT_LOG, "timestamp": None, "level": "INFO", "logger": "dspy", "message": "hi"})

    # Must not raise.
    worker._drain_subprocess_events("opt-1", q)


def test_terminate_run_process_calls_terminate_then_join(
    worker: BackgroundWorker,
) -> None:
    """``_terminate_run_process`` issues terminate + join on a graceful exit."""
    # is_alive() is called twice: once before kill check, once for final log.
    # Return False on first call → skip kill; False on second call → log "terminated".
    proc = fake_mp_process(is_alive=[False, False])

    worker._terminate_run_process(proc, "opt-1")

    proc.terminate.assert_called_once()
    assert any(c == call(timeout=3.0) for c in proc.join.call_args_list)


def test_terminate_run_process_calls_kill_when_process_survives_terminate(
    worker: BackgroundWorker,
) -> None:
    """``_terminate_run_process`` escalates to ``kill`` if the process is still alive."""
    # Still alive at first is_alive() check (before kill); dead after kill's join.
    proc = fake_mp_process(is_alive=[True, False])

    worker._terminate_run_process(proc, "opt-1")

    proc.kill.assert_called_once()


def test_terminate_run_process_does_not_call_kill_when_terminate_succeeds(
    worker: BackgroundWorker,
) -> None:
    """``_terminate_run_process`` skips ``kill`` when terminate succeeds."""
    # Return False on the first is_alive() — process already dead after terminate+join.
    proc = fake_mp_process(is_alive=[False, False])

    worker._terminate_run_process(proc, "opt-1")

    proc.kill.assert_not_called()


def test_terminate_run_process_does_not_raise_when_stuck_process_never_dies(
    worker: BackgroundWorker,
) -> None:
    """``_terminate_run_process`` does not raise when the process never dies."""
    proc = fake_mp_process(is_alive=True)

    # Should not raise.
    worker._terminate_run_process(proc, "opt-stuck")

    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()


def test_terminate_run_process_skips_kill_when_process_has_no_kill_method(
    worker: BackgroundWorker,
) -> None:
    """``_terminate_run_process`` skips ``kill`` when the process lacks the method."""
    proc = MagicMock(spec=["terminate", "join", "is_alive"])
    # still alive after terminate
    proc.is_alive.side_effect = [True, True, False]

    # MagicMock with spec= won't have 'kill', so hasattr returns False.
    # _terminate_run_process uses hasattr(run_process, 'kill'), so no kill call.
    worker._terminate_run_process(proc, "opt-1")

    assert not hasattr(proc, "kill")


def test_submit_job_stores_payload_in_job_store(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """``submit_job`` writes the dumped payload onto the job row."""
    store.seed_job("opt-1")
    payload = MagicMock()
    payload.model_dump.return_value = {"key": "value"}

    worker.submit_job("opt-1", payload)

    assert store._jobs["opt-1"]["payload"] == {"key": "value"}


def test_submit_job_calls_model_dump_with_json_mode_and_alias(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """``submit_job`` serialises with ``mode="json"`` and ``by_alias=True``."""
    store.seed_job("opt-1")
    payload = MagicMock()
    payload.model_dump.return_value = {}

    worker.submit_job("opt-1", payload)

    payload.model_dump.assert_called_once_with(mode="json", by_alias=True)


def test_submit_job_leaves_row_pending_for_db_claim(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """``submit_job`` leaves the row pending so any pod's worker can claim it.

    The DB-backed claim queue replaces the old in-memory enqueue: the next
    worker tick — on this pod or a peer — picks the job up via
    ``claim_next_job``.
    """
    store.seed_job("opt-1")
    payload = MagicMock()
    payload.model_dump.return_value = {}

    pre_status = store._jobs["opt-1"]["status"]

    worker.submit_job("opt-1", payload)

    # Status is unchanged: ``submit_job`` only writes the payload — it does
    # not transition to ``running``/``validating``. Pickup happens later on
    # the next worker tick via ``claim_next_job``.
    assert store._jobs["opt-1"]["status"] == pre_status
    # The local hint queue is intentionally not used by ``submit_job`` so two
    # pods can balance load via ``claim_next_job``.
    assert "opt-1" not in worker._pending_jobs


def test_submit_job_creates_cancel_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """``submit_job`` registers a ``threading.Event`` as the cancel signal."""
    store.seed_job("opt-1")
    payload = MagicMock()
    payload.model_dump.return_value = {}

    worker.submit_job("opt-1", payload)

    assert "opt-1" in worker._cancel_events
    assert isinstance(worker._cancel_events["opt-1"], threading.Event)


def test_dump_thread_stacks_returns_string_without_raising(
    worker: BackgroundWorker,
) -> None:
    """``dump_thread_stacks`` returns a string and never raises."""
    result = worker.dump_thread_stacks()

    assert isinstance(result, str)


def test_dump_thread_stacks_returns_empty_string_when_no_threads_started(
    worker: BackgroundWorker,
) -> None:
    """An unstarted worker produces an empty thread dump."""
    result = worker.dump_thread_stacks()

    assert result == ""


def test_dump_thread_stacks_includes_thread_name_when_threads_are_running() -> None:
    """A running worker includes its thread names in the dump."""
    store = FakeJobStore()
    w = BackgroundWorker(
        job_store=cast(JobStore, store),
        num_workers=1,
        poll_interval=0.05,
    )
    w.start()
    try:
        result = w.dump_thread_stacks()
        assert "dspy-worker-0" in result
    finally:
        w.stop(timeout=2.0)


def test_get_worker_returns_a_background_worker_instance(
    store: FakeJobStore,
) -> None:
    """``get_worker`` returns a ``BackgroundWorker`` singleton."""
    w = get_worker(cast(JobStore, store))

    assert isinstance(w, BackgroundWorker)
    w.stop(timeout=2.0)


def test_get_worker_returns_same_instance_on_repeated_calls(
    store: FakeJobStore,
) -> None:
    """Repeated ``get_worker`` calls return the same singleton."""
    w1 = get_worker(cast(JobStore, store))
    w2 = get_worker(cast(JobStore, store))

    assert w1 is w2
    w1.stop(timeout=2.0)


def test_get_worker_enqueues_pending_optimization_ids(
    store: FakeJobStore,
) -> None:
    """``get_worker`` re-enqueues IDs passed via ``pending_optimization_ids``."""
    w = get_worker(cast(JobStore, store), pending_optimization_ids=["opt-a", "opt-b"])

    assert "opt-a" in w._pending_jobs or "opt-a" in w._processing_jobs or "opt-a" in w._cancel_events
    w.stop(timeout=2.0)


def test_reset_worker_for_tests_clears_module_global(
    store: FakeJobStore,
) -> None:
    """``reset_worker_for_tests`` clears the module-level singleton."""
    get_worker(cast(JobStore, store))

    reset_worker_for_tests()

    assert engine_module._worker is None


def test_reset_worker_for_tests_is_idempotent_when_no_worker_exists() -> None:
    """Calling ``reset_worker_for_tests`` twice does not raise."""
    reset_worker_for_tests()
    reset_worker_for_tests()  # second call — still should not raise


def test_get_worker_creates_new_instance_after_reset(
    store: FakeJobStore,
) -> None:
    """``get_worker`` returns a fresh instance after a reset."""
    w1 = get_worker(cast(JobStore, store))
    w1.stop(timeout=2.0)
    reset_worker_for_tests()

    w2 = get_worker(cast(JobStore, store))

    assert w2 is not w1
    w2.stop(timeout=2.0)


def test_init_falls_back_to_1_0_when_cancel_poll_interval_is_not_a_float(
    store: FakeJobStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Init falls back to ``1.0`` when ``cancel_poll_interval`` cannot be parsed."""

    # Patch settings on the engine module so ``str(settings.cancel_poll_interval)``
    # returns a value that ``float()`` cannot parse — exercising the
    # ``except ValueError`` fallback in ``BackgroundWorker.__init__``.
    class _FakeSettings:
        cancel_poll_interval = "not-a-float"

    monkeypatch.setattr(engine_module, "settings", _FakeSettings())

    # Must not raise; must use 1.0 as the fallback.
    w = BackgroundWorker(
        job_store=cast(JobStore, store),
        num_workers=1,
        poll_interval=1.0,
    )
    assert w._cancel_poll_interval == 1.0


def test_stop_sets_all_cancel_events(store: FakeJobStore) -> None:
    """stop() must set every cancel event so running jobs can detect shutdown promptly."""
    w = BackgroundWorker(
        job_store=cast(JobStore, store),
        num_workers=1,
        poll_interval=0.05,
    )
    w.start()
    try:
        # Register several cancel events manually (as submit_job / enqueue_job would).
        event_a = threading.Event()
        event_b = threading.Event()
        event_c = threading.Event()
        with w._queue_lock:
            w._cancel_events["job-a"] = event_a
            w._cancel_events["job-b"] = event_b
            w._cancel_events["job-c"] = event_c

        w.stop(timeout=2.0)

        assert event_a.is_set(), "event_a must be set after stop()"
        assert event_b.is_set(), "event_b must be set after stop()"
        assert event_c.is_set(), "event_c must be set after stop()"
    except Exception:
        w.stop(timeout=1.0)
        raise


def test_a_failed_sweep_does_not_end_the_sweeper(worker: BackgroundWorker, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweeper logs a sweep error, sweeps again on the next tick, and ends only on stop."""
    calls: list[int] = []
    swept_again = threading.Event()

    def _sweep() -> int:
        """Fail on the first tick and signal the second."""
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database down")
        swept_again.set()
        return 0

    monkeypatch.setattr(engine_module, "_SANDBOX_SWEEP_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(worker, "_sweep_terminal_job_sandboxes", _sweep)
    stop_event = threading.Event()
    sweeper = threading.Thread(target=worker._sandbox_sweep_loop, args=(stop_event,), daemon=True)
    sweeper.start()
    try:
        assert swept_again.wait(5.0)
        assert sweeper.is_alive()
    finally:
        stop_event.set()
        sweeper.join(timeout=5.0)
    assert not sweeper.is_alive()
    assert len(calls) >= 2


def test_renewing_lease_touches_activity_while_a_blocking_step_runs(
    worker: BackgroundWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step that outlasts the lease window keeps renewing the lease until it exits."""
    touches: list[tuple[int, str]] = []
    monkeypatch.setattr(worker, "_lease_seconds", 0.06)
    monkeypatch.setattr(
        worker, "_touch_activity", lambda worker_id: touches.append((worker_id, threading.current_thread().name))
    )

    with worker._renewing_lease(1):
        threading.Event().wait(0.2)

    # The renewer can tick between any read inside the block and ``done.set()``,
    # so count its touches by thread name instead of by a snapshot.
    job_thread = threading.current_thread().name
    assert [name for _, name in touches if name != "lease-renew-1"] == [job_thread, job_thread]
    assert touches[-1][1] == job_thread
    assert sum(name == "lease-renew-1" for _, name in touches) >= 3
    assert {worker_id for worker_id, _ in touches} == {1}


def _claimed_worker(tmp_path: Path) -> tuple[BackgroundWorker, StepJobStore, int, threading.Event]:
    """Build a worker on a real store whose thread 0 holds the claim on a running run.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The worker, its store, the claimed generation, and the run's cancel event.
    """
    job_store = make_sqlite_store(tmp_path)
    _funded_run(job_store)
    w = BackgroundWorker(job_store=cast(JobStore, job_store), num_workers=1, poll_interval=1.0, pod_name="pod-a")
    generation = _claim(job_store, "pod-a")
    cancel = threading.Event()
    w._claimed_jobs.add(RUN)
    w._cancel_events[RUN] = cancel
    w._thread_current_job[0] = RUN
    # A running worker, so a failed park restores the cancel event unset, as in production.
    w._running = True
    return w, job_store, generation, cancel


class _WatchClock:
    """A stand-in for the engine's ``time`` module whose wall time the test sets."""

    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)

    def __init__(self) -> None:
        """Start at a fixed wall time."""
        self.now = 1_000_000.0

    def time(self) -> float:
        """Return the wall time.

        Returns:
            Seconds since the epoch.
        """
        return self.now


@pytest.fixture
def watched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[BackgroundWorker, StepJobStore, threading.Event, _WatchClock, list[str]]:
    """Build a claimed run that was renewed just now, with a wall clock and a list of its SQL.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The worker, its store, the run's cancel event, the clock, and the statement verbs.
    """
    w, job_store, _generation, cancel = _claimed_worker(tmp_path)
    clock = _WatchClock()
    monkeypatch.setattr(engine_module, "time", clock)
    w._touch_activity(0)
    statements: list[str] = []
    sql_event.listen(job_store.engine, "before_cursor_execute", lambda *args: statements.append(args[2].split()[0]))
    return w, job_store, cancel, clock, statements


def test_the_watch_renews_the_lease_each_sixth_of_its_window(watched: Any) -> None:
    """Ten one-second ticks make one UPDATE, and each other tick is one SELECT that still records activity."""
    w, _job_store, cancel, clock, statements = watched

    for _ in range(9):
        clock.now += 1
        w._last_activity.clear()
        w._watch_run(0, RUN)
        assert w.seconds_since_last_activity() is not None
    assert statements == ["SELECT"] * 9

    clock.now += 1
    w._watch_run(0, RUN)
    assert statements == ["SELECT"] * 9 + ["UPDATE", "SELECT"]
    assert not cancel.is_set()


def test_a_failed_renewal_runs_again_at_the_next_tick(watched: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A renewal that raises does not count, so the next tick renews."""
    w, job_store, cancel, clock, statements = watched
    extend = job_store.extend_lease
    monkeypatch.setattr(job_store, "extend_lease", MagicMock(side_effect=RuntimeError("database down")))
    clock.now += 10
    w._watch_run(0, RUN)
    assert "UPDATE" not in statements

    monkeypatch.setattr(job_store, "extend_lease", extend)
    clock.now += 1
    w._watch_run(0, RUN)
    assert statements.count("UPDATE") == 1
    assert not cancel.is_set()


@pytest.mark.parametrize("jump", [3600.0, -3600.0], ids=["after-a-sleep", "clock-moved-back"])
def test_a_wall_clock_jump_renews_at_once(watched: Any, jump: float) -> None:
    """After a Mac sleeps, monotonic time shows no gap, but the stored lease is out of date."""
    w, _job_store, _cancel, clock, statements = watched
    clock.now += jump
    w._watch_run(0, RUN)
    assert statements[0] == "UPDATE"


@pytest.mark.parametrize("claimed_by", [None, "pod-b"], ids=["released", "stolen"])
def test_a_lost_claim_cancels_the_run_at_the_next_tick(watched: Any, claimed_by: str | None) -> None:
    """A pause and quick resume, or a peer's claim, stops this worker although no renewal is due."""
    w, job_store, cancel, clock, _statements = watched
    with Session(job_store.engine) as session:
        session.query(JobModel).filter_by(optimization_id=RUN).update({"claimed_by": claimed_by})
        session.commit()
    clock.now += 1
    w._watch_run(0, RUN)
    assert cancel.is_set()


def test_a_deleted_run_is_cancelled_at_the_next_tick(watched: Any) -> None:
    """A run whose row is gone stops although no renewal is due."""
    w, job_store, cancel, clock, _statements = watched
    job_store.delete_job(RUN)
    clock.now += 1
    w._watch_run(0, RUN)
    assert cancel.is_set()


@pytest.mark.parametrize("status", ["cancelled", "paused"])
@pytest.mark.parametrize("seconds", [1, 10], ids=["read-tick", "renewal-tick"])
def test_a_stored_stop_ends_the_run_at_the_next_tick(watched: Any, status: str, seconds: int) -> None:
    """A cancel or a pause from another process stops the run, with and without a renewal."""
    w, job_store, _cancel, clock, _statements = watched
    job_store.update_job(RUN, status=status)
    clock.now += seconds
    with pytest.raises(engine_module.CancellationError):
        w._watch_run(0, RUN)


def test_a_failed_claim_read_leaves_the_run_alone(watched: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database error in the read is not a lost claim."""
    w, job_store, cancel, clock, statements = watched
    monkeypatch.setattr(job_store, "get_job_claim", MagicMock(side_effect=RuntimeError("database down")))
    clock.now += 1
    w._watch_run(0, RUN)
    assert not cancel.is_set()
    assert statements == []


def test_a_run_reads_its_claim_on_each_tick_of_its_child(
    worker: BackgroundWorker, store: FakeJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child that lives for five ticks costs five claim reads and no renewal of its own."""
    store.seed_job("opt-watch", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-watch")
    worker._claimed_jobs.add("opt-watch")
    worker._thread_current_job[0] = "opt-watch"
    ctx, proc = make_mp_context(exitcode=0, result_events=[{"type": EVENT_RESULT, "result": {}}])
    proc.is_alive.side_effect = itertools.chain([True] * 5, itertools.repeat(False))
    protect_dispatch(store, ctx)
    calls: list[str] = []

    def renew(*_args: Any) -> bool:
        """Record one renewal.

        Args:
            *_args: The run, the pod and the window.

        Returns:
            True: the worker holds the claim.
        """
        calls.append("renew")
        return True

    def read(_optimization_id: str) -> tuple[str, str]:
        """Record one claim read.

        Args:
            _optimization_id: The run.

        Returns:
            A running status and this worker's claim.
        """
        calls.append("read")
        return "running", worker._pod_name

    monkeypatch.setattr(store, "extend_lease", renew, raising=False)
    monkeypatch.setattr(store, "get_job_claim", read, raising=False)
    with patch("core.worker.engine.notify_job_completed"), patch.object(engine_module, "validate_blackbox_payload"):
        worker._process_job("opt-watch", 0)

    assert calls.count("read") == 5
    first = calls.index("read")
    assert calls[first : first + 5] == ["read"] * 5


def test_the_steps_before_the_child_starts_always_renew(watched: Any) -> None:
    """The renewals around validation, restore and publishing do not wait for the watch interval."""
    w, _job_store, _cancel, _clock, statements = watched
    w._touch_activity(0)
    w._touch_activity(0)
    assert statements == ["UPDATE", "UPDATE"]


def test_park_job_frees_the_claim_so_the_heartbeat_does_not_cancel_the_run(tmp_path: Path) -> None:
    """A parked run leaves the worker's claims, and the next heartbeat does not treat it as stolen."""
    w, job_store, generation, cancel = _claimed_worker(tmp_path)

    assert w.park_job(0, RUN, generation, datetime.now(UTC) + timedelta(hours=1))
    assert RUN not in w._claimed_jobs
    w._touch_activity(0)
    assert not cancel.is_set()
    assert job_store.get_job(RUN)["status"] == "paused"


def test_park_job_on_a_stale_generation_keeps_the_claim(tmp_path: Path) -> None:
    """A worker that lost the generation does not park the run and keeps its claim for the heartbeat."""
    w, job_store, generation, cancel = _claimed_worker(tmp_path)

    w._processing_jobs.add(RUN)

    assert not w.park_job(0, RUN, generation - 1, datetime.now(UTC))
    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert w._cancel_events[RUN] is cancel
    assert not cancel.is_set()
    assert not w._parked_jobs
    assert job_store.get_job(RUN)["status"] == "running"


def test_a_park_that_raises_gives_the_worker_state_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the park raises, the run is back in the three maps with its own cancel event, and no pair stays."""
    w, job_store, generation, cancel = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)

    def broken_park(*args: Any, **kwargs: Any) -> bool:
        """Fail as a park with a lost database connection would.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database gone")

    monkeypatch.setattr(engine_module, "park_run", broken_park)

    with pytest.raises(RuntimeError):
        w.park_job(0, RUN, generation, datetime.now(UTC))
    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert w._cancel_events[RUN] is cancel
    assert not cancel.is_set()
    assert not w._parked_jobs
    assert job_store.get_job(RUN)["status"] == "running"


def test_a_park_that_commits_then_raises_counts_as_parked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the park commits and then raises, the maps stay clear and the pair stays, so no later lease is released."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    real_park = engine_module.park_run

    def commit_then_raise(*args: Any, **kwargs: Any) -> bool:
        """Park for real, then fail as a connection that drops after the commit would.

        Args:
            *args: Passed to the real park.
            **kwargs: Passed to the real park.

        Raises:
            RuntimeError: Always, after the real park commits.
        """
        assert real_park(*args, **kwargs)
        raise RuntimeError("connection dropped after commit")

    monkeypatch.setattr(engine_module, "park_run", commit_then_raise)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert RUN not in w._claimed_jobs
    assert RUN not in w._processing_jobs
    assert RUN not in w._cancel_events
    assert w._parked_jobs == {(0, RUN)}
    assert job_store.get_job(RUN)["status"] == "paused"


def test_a_park_that_commits_and_raises_after_a_reclaim_keeps_the_new_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A park that commits, then sees a wake and a reclaim on this pod, then raises, leaves the new claim alone."""
    w, job_store, generation, old_cancel = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    real_park = engine_module.park_run
    claimed: list[str | None] = []

    def commit_reclaim_then_raise(*args: Any, **kwargs: Any) -> bool:
        """Park for real, let the sweep wake the run and another worker claim it, then fail.

        Args:
            *args: Passed to the real park.
            **kwargs: Passed to the real park.

        Raises:
            RuntimeError: Always, after the reclaim.
        """
        assert real_park(*args, **kwargs)
        assert job_store._wake_waiting_runs() == 1
        other = threading.Thread(target=lambda: claimed.append(w._claim_job_from_store()))
        other.start()
        other.join()
        raise RuntimeError("connection dropped after commit")

    monkeypatch.setattr(engine_module, "park_run", commit_reclaim_then_raise)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert claimed == [RUN]
    new_cancel = w._cancel_events[RUN]
    assert new_cancel is not old_cancel

    w._mark_job_done(RUN, 0)

    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert w._cancel_events[RUN] is new_cancel
    assert not new_cancel.is_set()
    assert not w._parked_jobs
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.status == "validating"
        assert row.claimed_by == "pod-a"
        assert row.lease_expires_at is not None


def test_a_park_that_raises_before_its_commit_with_a_failed_read_leaves_the_lease_to_expire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the park and the read both failing, the run leaves the worker, no release runs, and the sweep requeues it."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    released: list[str] = []

    def raise_before_commit(*args: Any, **kwargs: Any) -> bool:
        """Fail as a park that loses its connection before the commit would.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("connection dropped before commit")

    def broken_read(*args: Any, **kwargs: Any) -> bool:
        """Fail as the ownership read on a lost connection would.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database gone")

    monkeypatch.setattr(engine_module, "park_run", raise_before_commit)
    monkeypatch.setattr(engine_module, "still_owns_run", broken_read)
    monkeypatch.setattr(job_store, "release_job", lambda optimization_id, pod: released.append(optimization_id))

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    w._mark_job_done(RUN, 0)

    assert released == []
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.status == "running"
        assert row.claimed_by == "pod-a"
        assert row.lease_expires_at is not None
        row.lease_expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    assert job_store.recover_orphaned_jobs() == 1
    assert job_store.get_job(RUN)["status"] == "pending"


def test_a_park_whose_ownership_read_fails_restores_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the park commits and raises and the ownership read also fails, the worker state does not come back."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    real_park = engine_module.park_run

    def commit_then_raise(*args: Any, **kwargs: Any) -> bool:
        """Park for real, then fail as a connection that drops after the commit would.

        Args:
            *args: Passed to the real park.
            **kwargs: Passed to the real park.

        Raises:
            RuntimeError: Always, after the real park commits.
        """
        assert real_park(*args, **kwargs)
        raise RuntimeError("connection dropped after commit")

    def broken_read(*args: Any, **kwargs: Any) -> bool:
        """Fail as the ownership read on a lost connection would.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database gone")

    monkeypatch.setattr(engine_module, "park_run", commit_then_raise)
    monkeypatch.setattr(engine_module, "still_owns_run", broken_read)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert RUN not in w._claimed_jobs
    assert RUN not in w._processing_jobs
    assert RUN not in w._cancel_events
    assert w._parked_jobs == {(0, RUN)}
    assert job_store.get_job(RUN)["status"] == "paused"


def test_a_slow_park_holds_no_worker_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the park waits on the database, other threads take the queue and activity locks."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    real_park = engine_module.park_run

    def slow_park(*args: Any, **kwargs: Any) -> bool:
        """Wait inside the park until the test lets it go, then park for real.

        Args:
            *args: Passed to the real park.
            **kwargs: Passed to the real park.

        Returns:
            The real park's result.
        """
        entered.set()
        assert release.wait(5.0)
        return real_park(*args, **kwargs)

    monkeypatch.setattr(engine_module, "park_run", slow_park)
    parked: list[bool] = []
    parker = threading.Thread(target=lambda: parked.append(w.park_job(0, RUN, generation, datetime.now(UTC))))
    parker.start()
    assert entered.wait(5.0)
    try:
        assert w._queue_lock.acquire(timeout=1.0)
        w._queue_lock.release()
        assert w._activity_lock.acquire(timeout=1.0)
        w._activity_lock.release()
    finally:
        release.set()
        parker.join()
    assert parked == [True]
    assert job_store.get_job(RUN)["status"] == "paused"


def test_park_job_refuses_a_worker_that_does_not_process_the_run(tmp_path: Path) -> None:
    """A park for a worker that does not process the run leaves the run, the claim and the lease as they are."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)

    assert not w.park_job(1, RUN, generation, datetime.now(UTC))
    assert RUN in w._claimed_jobs
    assert not w._parked_jobs
    assert job_store.get_job(RUN)["status"] == "running"


def test_parked_thread_cleanup_keeps_a_later_claim_of_the_woken_run(tmp_path: Path) -> None:
    """A park from a helper thread still makes the worker's ``_mark_job_done`` leave a later claim and lease."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    parked: list[bool] = []

    def park_on_helper_thread() -> None:
        """Park the run for worker 0 from a thread that is not the worker's own."""
        parked.append(w.park_job(0, RUN, generation, datetime.now(UTC)))

    helper = threading.Thread(target=park_on_helper_thread)
    helper.start()
    helper.join()
    assert parked == [True]
    assert job_store._wake_waiting_runs() == 1
    claimed: list[str | None] = []

    def claim_on_other_thread() -> None:
        """Claim the woken run the way another worker thread does."""
        claimed.append(w._claim_job_from_store())

    other = threading.Thread(target=claim_on_other_thread)
    other.start()
    other.join()
    assert claimed == [RUN]

    w._mark_job_done(RUN, 0)

    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert RUN in w._cancel_events
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.claimed_by == "pod-a"
        assert row.lease_expires_at is not None
    assert not w._parked_jobs


def test_a_second_park_keeps_the_pair_so_a_later_claim_survives(tmp_path: Path) -> None:
    """A second park of a parked run does nothing, so the worker's cleanup still leaves a later claim."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert not w.park_job(0, RUN, generation + 1, datetime.now(UTC))
    assert w._parked_jobs == {(0, RUN)}
    assert job_store._wake_waiting_runs() == 1
    assert w._claim_job_from_store() == RUN

    w._mark_job_done(RUN, 0)

    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert RUN in w._cancel_events
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.claimed_by == "pod-a"
    assert not w._parked_jobs


def test_a_stop_during_a_failing_park_leaves_the_restored_event_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that runs while the park is out of the maps still cancels the run once the undo restores it."""
    w, _, generation, cancel = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)

    def stop_then_fail(*args: Any, **kwargs: Any) -> bool:
        """Stop the worker during the park, then report that the park failed.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            Always ``False``.
        """
        w.stop(timeout=0.1)
        return False

    monkeypatch.setattr(engine_module, "park_run", stop_then_fail)

    assert not w.park_job(0, RUN, generation, datetime.now(UTC))
    assert w._cancel_events[RUN] is cancel
    assert cancel.is_set()


def test_mark_job_done_with_no_worker_id_honors_a_park(tmp_path: Path) -> None:
    """A cleanup with no worker id still treats a parked run as parked and leaves a later claim."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert job_store._wake_waiting_runs() == 1
    assert w._claim_job_from_store() == RUN

    w._mark_job_done(RUN)

    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert RUN in w._cancel_events
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.claimed_by == "pod-a"
    assert not w._parked_jobs


def test_a_park_that_fails_after_the_worker_finished_releases_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the worker finishes during a park that then fails, the undo releases the claim and restores nothing."""
    w, job_store, generation, _ = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)

    def finish_then_fail(*args: Any, **kwargs: Any) -> bool:
        """Let the worker finish the run during the park, then report that the park failed.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            Always ``False``.
        """
        w._mark_job_done(RUN, 0)
        return False

    monkeypatch.setattr(engine_module, "park_run", finish_then_fail)

    assert not w.park_job(0, RUN, generation, datetime.now(UTC))
    assert RUN not in w._claimed_jobs
    assert RUN not in w._processing_jobs
    assert RUN not in w._cancel_events
    assert not w._parked_jobs
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.claimed_by is None


def test_a_failed_park_keeps_the_cancel_event_of_a_claim_made_during_the_park(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When another thread claims the requeued run during a failed park, the undo keeps that claim's cancel event."""
    w, job_store, generation, old_cancel = _claimed_worker(tmp_path)
    w._processing_jobs.add(RUN)
    claimed: list[str | None] = []

    def requeue_claim_then_fail(*args: Any, **kwargs: Any) -> bool:
        """Requeue the run as the lease sweep does, claim it on a second thread, then report a failed park.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Returns:
            Always ``False``.
        """
        with Session(job_store.engine) as session:
            row = session.get(JobModel, RUN)
            assert row is not None
            row.status = "pending"
            row.claimed_by = None
            row.lease_expires_at = None
            session.commit()
        other = threading.Thread(target=lambda: claimed.append(w._claim_job_from_store()))
        other.start()
        other.join()
        return False

    monkeypatch.setattr(engine_module, "park_run", requeue_claim_then_fail)

    assert w.park_job(0, RUN, generation, datetime.now(UTC))
    assert claimed == [RUN]
    new_cancel = w._cancel_events[RUN]
    assert new_cancel is not old_cancel
    assert not new_cancel.is_set()
    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert w._parked_jobs == {(0, RUN)}

    # The old worker's next fenced commit fails, and its cleanup must leave the later claim and its lease.
    w._mark_job_done(RUN, 0)

    assert RUN in w._claimed_jobs
    assert RUN in w._processing_jobs
    assert w._cancel_events[RUN] is new_cancel
    assert not w._parked_jobs
    with Session(job_store.engine) as session:
        row = session.get(JobModel, RUN)
        assert row is not None
        assert row.claimed_by == "pod-a"
        assert row.lease_expires_at is not None


_SAMPLE_ROWS = [{"question": "Capital of France?", "answer": "Paris"}, {"question": "2 + 2?", "answer": "4"}]
_OUTCOME_OVERVIEW = {"optimization_type": "blackbox", "username": "alice", "optimizer_name": "gepa"}


def _run_outcome_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
    events: list[dict[str, Any]],
    *,
    dataset: list[dict[str, Any]] | None = None,
    job_id: str = "opt-outcome",
) -> tuple[str, dict[str, Any]]:
    """Run one mocked job and return its outcome event's name and properties.

    Args:
        worker: Worker under test.
        store: In-memory store the job is seeded into.
        events: Events the fake optimizer process emits.
        dataset: Case rows for the stored payload; none otherwise.
        job_id: Id of the seeded job.

    Returns:
        The recorded event name and its properties.
    """
    payload = {**REAL_RUN_PAYLOAD, "cases": dataset or []}
    store.seed_job(job_id, payload=payload, payload_overview=_OUTCOME_OVERVIEW)
    worker.enqueue_job(job_id)
    ctx, _proc = make_mp_context(exitcode=0, result_events=events)
    protect_dispatch(store, ctx)
    with (
        patch.object(engine_module, "SAMPLE_DATASETS", {"qa": {"rows": _SAMPLE_ROWS}}),
        patch.object(engine_module, "validate_blackbox_payload"),
        patch.object(engine_module, "notify_job_completed"),
        patch.object(engine_module, "record_server_event") as record,
    ):
        worker._process_job(job_id, 0)
    record.assert_called_once()
    return record.call_args.kwargs["name"], record.call_args.kwargs["properties"]


def test_run_completed_carries_lift_held_out_and_sample_flag(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A finished run on a bundled sample reports its scores, held-out facts and from_sample."""
    result = {
        "baseline_test_metric": 0.5,
        "optimized_test_metric": 0.8,
        "split_counts": {"train": 10, "val": 5, "test": 24, "held_out": True},
    }
    name, props = _run_outcome_event(worker, store, [{"type": EVENT_RESULT, "result": result}], dataset=_SAMPLE_ROWS)

    assert name == "run_completed"
    assert props["baseline"] == 0.5
    assert props["optimized"] == 0.8
    assert props["lift"] == pytest.approx(0.3)
    assert props["held_out"] is True
    assert props["held_out_rows"] == 24
    assert props["from_sample"] is True


def test_run_completed_from_upload_without_scores(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A user upload is not a sample, and a result without scores reports a null lift."""
    name, props = _run_outcome_event(worker, store, [{"type": EVENT_RESULT, "result": {"module_name": "m"}}])

    assert name == "run_completed"
    assert props["from_sample"] is False
    assert props["lift"] is None


def test_run_failed_separates_sandbox_and_optimizer_errors(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Sandbox and optimizer failures get different stages and a class name, never the error text."""
    _, sandbox = _run_outcome_event(
        worker,
        store,
        [
            {
                "type": EVENT_ERROR,
                "error": "sandbox lost secret-path",
                "error_type": "SandboxGone",
                "failure_kind": INFRASTRUCTURE_INTERRUPTION,
            }
        ],
    )
    _, optimizer = _run_outcome_event(
        worker,
        store,
        [{"type": EVENT_ERROR, "error": "metric blew up on private-row", "error_type": "ZeroDivisionError"}],
        job_id="opt-optimizer-error",
    )

    assert sandbox["failure_stage"] == "sandbox"
    assert sandbox["error_class"] == "InfrastructureInterruptionError"
    assert optimizer["failure_stage"] == "optimize"
    assert optimizer["error_class"] == "ZeroDivisionError"
    for props in (sandbox, optimizer):
        assert not any("secret" in str(value) or "private" in str(value) for value in props.values())


def test_run_failed_before_dispatch_is_preflight(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A job that fails before reaching the sandbox reports the preflight stage."""
    store.seed_job("opt-empty", payload=None, payload_overview=_OUTCOME_OVERVIEW)
    worker.enqueue_job("opt-empty")
    with (
        patch.object(engine_module, "notify_job_completed"),
        patch.object(engine_module, "record_server_event") as record,
    ):
        worker._process_job("opt-empty", 0)

    assert record.call_args.kwargs["properties"]["failure_stage"] == "preflight"
    assert record.call_args.kwargs["properties"]["error_class"] == "ValueError"


def test_outcome_helper_raising_never_changes_job_status(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A crash in the run-outcome helper is swallowed and the run still succeeds."""
    store.seed_job("opt-helper", payload=dict(REAL_RUN_PAYLOAD), payload_overview=_OUTCOME_OVERVIEW)
    worker.enqueue_job("opt-helper")
    ctx, _proc = make_mp_context(exitcode=0, result_events=[{"type": EVENT_RESULT, "result": {"best_score": 1}}])
    protect_dispatch(store, ctx)
    with (
        patch.object(engine_module, "completed_properties", side_effect=RuntimeError("helper bug")),
        patch.object(engine_module, "validate_blackbox_payload"),
        patch.object(engine_module, "notify_job_completed"),
        patch.object(engine_module, "record_server_event") as record,
    ):
        worker._process_job("opt-helper", 0)

    assert store._jobs["opt-helper"]["status"] == "success"
    record.assert_not_called()
