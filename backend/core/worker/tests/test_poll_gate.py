"""Tests of the shared poll gate: idle threads share one claim, and work still starts at once."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest

from core.storage.base import JobStore

from .. import engine as engine_module
from ..engine import BackgroundWorker, _PollGate
from .conftest import FakeJobStore

# A test that must not wait for a poll uses this interval, so a missed wake-up times out.
NEVER = 600.0
SOON = 10.0


class QueueStore(FakeJobStore):
    """A store with an atomic claim that records when each claim ran."""

    def __init__(self, *waiting: str) -> None:
        """Queue some runs.

        Args:
            *waiting: The ids of the runs that wait.
        """
        super().__init__()
        self._lock = threading.Lock()
        self.waiting = list(waiting)
        self.claims: list[float] = []
        self.failures = 0
        self.claimed = threading.Condition()

    def claim_next_job(self, worker_id: str, lease_seconds: float) -> dict[str, Any] | None:
        """Give the oldest waiting run once.

        Args:
            worker_id: The claiming pod.
            lease_seconds: The lease window.

        Returns:
            The run, or None when nothing waits.

        Raises:
            RuntimeError: While ``failures`` is above zero.
        """
        with self._lock:
            found = self.waiting.pop(0) if self.waiting and not self.failures else None
            failed, self.failures = self.failures > 0, max(0, self.failures - 1)
        with self.claimed:
            self.claims.append(time.monotonic())
            self.claimed.notify_all()
        if failed:
            raise RuntimeError("database down")
        return None if found is None else {"optimization_id": found}

    def wait_for_claims(self, count: int) -> None:
        """Wait until a number of claims ran.

        Args:
            count: The number of claims.
        """
        with self.claimed:
            assert self.claimed.wait_for(lambda: len(self.claims) >= count, timeout=SOON)


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., BackgroundWorker]]:
    """Yield a function that starts a worker with a stub job; the fixture stops the workers.

    Args:
        monkeypatch: Pytest's patcher.

    Yields:
        The function: store, threads, poll interval and the job stub.
    """
    monkeypatch.setattr(engine_module, "sweep_lost_artifact_jobs", lambda *_args: [])
    monkeypatch.setattr(engine_module, "stop_artifact_jobs", lambda *_args: [])
    workers: list[BackgroundWorker] = []

    def _start(
        store: FakeJobStore, threads: int, poll: float, process: Callable[[str, int], None] = lambda *_args: None
    ) -> BackgroundWorker:
        """Start one worker.

        Args:
            store: The job store.
            threads: The number of worker threads.
            poll: The poll interval in seconds.
            process: Runs in place of a run.

        Returns:
            The started worker.
        """
        worker = BackgroundWorker(cast(JobStore, store), num_workers=threads, poll_interval=poll)
        monkeypatch.setattr(worker, "_process_job", process)
        workers.append(worker)
        worker.start()
        return worker

    yield _start
    for worker in workers:
        worker.stop(timeout=5.0)


@pytest.mark.parametrize(("threads", "per_interval"), [(4, 2), (2, 2), (1, 1)])
def test_idle_threads_share_the_claims(start: Any, threads: int, per_interval: int) -> None:
    """Any number of idle threads makes two claims in each poll interval, and one thread makes one."""
    store = QueueStore()
    began = time.monotonic()
    start(store, threads, 0.4)
    store.wait_for_claims(4)
    # The gate spaces the turns, so a slow machine can only lower the count.
    elapsed = store.claims[-1] - began
    assert len(store.claims) <= elapsed / 0.4 * per_interval + 1


def test_a_claim_wakes_the_idle_threads(start: Any) -> None:
    """A burst of four runs starts on four threads with no wait for the next poll."""
    all_run = threading.Barrier(5)
    store = QueueStore("a", "b", "c", "d")
    start(store, 4, NEVER, lambda *_args: all_run.wait(SOON) and None)
    all_run.wait(SOON)


def test_a_thread_that_ends_a_run_claims_at_once(start: Any) -> None:
    """A run that waits for a free thread starts when a thread gets free, not at the next poll."""
    done = threading.Event()
    store = QueueStore("first")

    def process(optimization_id: str, _worker_id: int) -> None:
        """Queue a second run while the first one runs, after the idle thread found nothing.

        Args:
            optimization_id: The run.
            _worker_id: The thread.
        """
        if optimization_id == "first":
            store.wait_for_claims(2)
            store.waiting.append("second")
        else:
            done.set()

    start(store, 2, NEVER, process)
    assert done.wait(SOON)


def test_a_local_hint_starts_the_run_at_once(start: Any) -> None:
    """``enqueue_job`` wakes an idle thread."""
    done = threading.Event()
    store = QueueStore()
    worker = start(store, 2, NEVER, lambda *_args: done.set())
    store.wait_for_claims(1)
    store.waiting.append("hinted")
    worker.enqueue_job("hinted")
    assert done.wait(SOON)


def test_a_claim_that_raises_does_not_close_the_gate(start: Any) -> None:
    """After a database error the next poll still comes."""
    done = threading.Event()
    store = QueueStore("a")
    store.failures = 2
    start(store, 2, 0.05, lambda *_args: done.set())
    assert done.wait(SOON)


def test_a_claim_that_hangs_does_not_stop_the_other_threads(start: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate does not wait for a claim that is still in the database."""
    hung, release, done = threading.Event(), threading.Event(), threading.Event()
    store = QueueStore("a")
    claim = store.claim_next_job

    def claim_or_hang(worker_id: str, lease_seconds: float) -> dict[str, Any] | None:
        """Hang the first claim until the test ends.

        Args:
            worker_id: The claiming pod.
            lease_seconds: The lease window.

        Returns:
            None for the first claim, then what the store gives.
        """
        if not hung.is_set():
            hung.set()
            release.wait(SOON)
            return None
        return claim(worker_id, lease_seconds)

    monkeypatch.setattr(store, "claim_next_job", claim_or_hang)
    start(store, 2, 0.05, lambda *_args: done.set())
    try:
        assert done.wait(SOON)
    finally:
        release.set()


def test_an_idle_worker_still_records_activity(start: Any) -> None:
    """The heartbeat comes after 150 poll intervals, so ``/health`` sees an idle worker as alive."""
    store = QueueStore()
    worker = start(store, 2, 0.002)
    store.wait_for_claims(1)
    began = time.monotonic()
    with worker._activity_lock:
        worker._last_activity.clear()
    while worker.seconds_since_last_activity() is None:
        assert time.monotonic() - began < SOON
        time.sleep(0.01)


def test_stop_wakes_the_waiting_threads(start: Any) -> None:
    """A stop ends idle run and artifact threads at once, not at the next poll."""
    store = QueueStore()
    worker = start(store, 4, NEVER)
    threads = list(worker._threads)
    store.wait_for_claims(1)
    began = time.monotonic()
    worker.stop(timeout=SOON)
    assert time.monotonic() - began < SOON
    assert not any(thread.is_alive() for thread in threads)


@pytest.mark.parametrize("name", ["run_next_artifact_job", "process_next_hardening_job"])
def test_an_artifact_or_hardening_claim_wakes_its_idle_threads(
    start: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Four waiting jobs start on four threads, and a fifth starts when one of them ends."""
    four_run, waiting, lock, fifth = threading.Barrier(5), list(range(5)), threading.Lock(), threading.Event()

    def run_next(*_args: Any, on_claim: Callable[[], None], **_kwargs: Any) -> bool:
        """Claim one job, tell the worker, and run it.

        Args:
            *_args: The engine and the settings.
            on_claim: The worker's callback.
            **_kwargs: The other options.

        Returns:
            Whether a job waited.
        """
        with lock:
            job = waiting.pop(0) if waiting else None
        if job is None:
            return False
        on_claim()
        if job == 4:
            fifth.set()
        else:
            four_run.wait(SOON)
        return True

    others = {"run_next_artifact_job", "process_next_hardening_job"} - {name}
    monkeypatch.setattr(engine_module, others.pop(), lambda *_args, **_kwargs: False)
    monkeypatch.setattr(engine_module, name, run_next)
    store = QueueStore()
    monkeypatch.setattr(store, "engine", object(), raising=False)
    worker = start(store, 4, NEVER)
    four_run.wait(SOON)
    assert fifth.wait(SOON)
    slots = [thread for thread in threading.enumerate() if thread.name.startswith("artifact-job-")]
    worker.stop(timeout=SOON)
    # ``stop`` does not join these daemon threads.
    for slot in slots:
        slot.join(timeout=SOON)
        assert not slot.is_alive()


def test_an_open_during_a_poll_makes_the_next_poll_due() -> None:
    """Work that arrives while a claim is in flight does not wait for the interval."""
    gate = _PollGate(NEVER)
    assert gate.wait(lambda: False)
    gate.open()
    assert gate.wait(lambda: False)
    assert not gate.wait(lambda: True)
