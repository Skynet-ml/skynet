"""Claims by several worker processes on one PostgreSQL queue.

Gated on ``APP_TEST_DB_URL``, as ``core/storage/tests/test_remote_jobstore_postgres.py``.
The test makes its own database on that server.
"""

from __future__ import annotations

import multiprocessing as mp
import time
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.config import app_env
from core.storage.models import JobModel
from core.storage.remote import RemoteDBJobStore
from core.storage.tests.test_remote_jobstore_postgres import migrate_test_db, own_database

from .. import engine as engine_module
from ..engine import BackgroundWorker

TEST_DB_URL = app_env("APP_TEST_DB_URL")
PROCESSES, THREADS, BURSTS, BURST = 3, 4, 6, 10

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="APP_TEST_DB_URL not set to a postgresql:// URL — skipping live-DB tests.",
)


def _run_worker(db_url: str, pod: str, ready: Any, stop: Any, claims: Any) -> None:
    """Run one worker process that ends each run at once and reports its claims.

    Args:
        db_url: The queue's database.
        pod: The pod name.
        ready: Released when the worker polls.
        stop: Set when the test ends.
        claims: Receives the list of claimed run ids.
    """
    store = RemoteDBJobStore(db_url)
    claimed: list[str] = []

    class _Worker(BackgroundWorker):
        """A worker whose runs only take a short time."""

        def _process_job(self, optimization_id: str, worker_id: int) -> None:
            """Record the claim and end the run.

            Args:
                optimization_id: The run.
                worker_id: The thread.
            """
            claimed.append(optimization_id)
            time.sleep(0.02)
            store.update_job(optimization_id, status="success")

    # A spawned process has no fixture; this patch ends with the process.
    pytest.MonkeyPatch().setattr(engine_module, "sweep_lost_artifact_jobs", lambda *_args: [])
    worker = _Worker(store, num_workers=THREADS, poll_interval=1.0, pod_name=pod)
    worker.start()
    ready.release()
    stop.wait(120)
    worker.stop(timeout=10)
    claims.put(claimed)


def test_worker_processes_claim_each_run_once() -> None:
    """Bursts of runs reach three processes with four threads each, and every run has one claim."""
    with own_database(TEST_DB_URL or "", "claims") as db_url:
        migrate_test_db(db_url)
        store = RemoteDBJobStore(db_url)
        context = mp.get_context("spawn")
        ready, stop, claims = context.Semaphore(0), context.Event(), context.Queue()
        workers = [
            context.Process(target=_run_worker, args=(db_url, f"pod-{index}", ready, stop, claims), daemon=True)
            for index in range(PROCESSES)
        ]
        try:
            for worker in workers:
                worker.start()
            for _ in workers:
                assert ready.acquire(timeout=90)
            ids = [f"run-{number}" for number in range(BURSTS * BURST)]
            for number, optimization_id in enumerate(ids):
                store.create_job(optimization_id)
                store.update_job(optimization_id, payload={"ok": True})
                if number % BURST == BURST - 1:
                    time.sleep(0.2)
            deadline = time.monotonic() + 60
            with Session(store.engine) as session:
                while session.scalar(select(func.count()).where(JobModel.status != "success")):
                    assert time.monotonic() < deadline
                    session.rollback()
                    time.sleep(0.1)
                assert set(session.scalars(select(JobModel.execution_generation))) == {1}
            stop.set()
            claimed = [optimization_id for _ in workers for optimization_id in claims.get(timeout=30)]
            assert sorted(claimed) == sorted(ids)
        finally:
            stop.set()
            for worker in workers:
                worker.join(timeout=20)
                if worker.is_alive():
                    worker.kill()
            store.engine.dispose()
