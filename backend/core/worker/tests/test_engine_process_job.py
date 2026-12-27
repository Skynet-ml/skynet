"""Unit tests for BackgroundWorker._process_job — error branches.

All subprocess/multiprocessing calls are mocked; no real child processes
are spawned.  FakeJobStore from conftest is used as the in-memory store.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import inspect
import io
import itertools
import json
import logging
import tarfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event as sql_event

from core.api.errors import DomainError
from core.billing.operation_pricing import UnpricedOperationError
from core.billing.vercel_usage import PROPOSER_REGISTRY_HOSTS
from core.connectors.github_repo import RepoSnapshot
from core.exceptions import DETERMINISTIC_FAILURE, INFRASTRUCTURE_INTERRUPTION, ServiceError
from core.i18n import CANCELLATION_REASON
from core.i18n_keys import I18nKey
from core.models.blackbox import BlackboxRunRequest
from core.sandbox.services import ComposeError, parse_compose
from core.service_gateway.optimization.blackbox.registry import ENGINES
from core.service_gateway.optimization.blackbox.repo_tree import REPO_SNAPSHOT_KEY
from core.storage.artifacts import is_storable
from core.storage.base import JobStore
from core.storage.tests.test_remote_jobstore import SQLiteJobStore

from .. import engine as engine_module
from .. import repo_gate, repo_staging
from ..checkpoint_compat import CheckpointCompatibilityError, checkpoint_manifest, validate_checkpoint
from ..constants import EVENT_ERROR, EVENT_RESULT, EVENT_TERMINAL
from ..engine import BackgroundWorker, WorkerShutdownError, reset_worker_for_tests
from .conftest import PINNED_STEP_ENGINES, FakeJobStore
from .mocks import (
    REAL_RUN_PAYLOAD,
    fake_mp_process,
    fake_mp_queue,
    make_mp_context,
    make_progress_event,
    make_result_event,
    protect_dispatch,
    stopped_box_event,
)
from .test_budget_lifecycle import _checkpoint
from .test_repo_staging import _BUILT_IMAGE, _FakeBudget, _ImageRuntime, _LocalBuilder, _tree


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
        num_workers=1,
        poll_interval=1.0,
    )


def test_process_job_raises_when_payload_is_none(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A ``None`` payload causes the job to be marked failed."""
    store.seed_job("opt-1", payload=None)
    worker.enqueue_job("opt-1")

    with patch("core.worker.engine.notify_job_completed"):
        worker._process_job("opt-1", 0)  # must not raise — error handled internally

    assert store._jobs["opt-1"]["status"] == "failed"


def test_process_job_raises_when_payload_is_empty_dict(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """An empty-dict payload causes the job to be marked failed."""
    store.seed_job("opt-1", payload={})
    worker.enqueue_job("opt-1")

    with patch("core.worker.engine.notify_job_completed"):
        worker._process_job("opt-1", 0)  # must not raise — error handled internally

    assert store._jobs["opt-1"]["status"] == "failed"


def test_process_job_parses_json_string_payload_overview(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A JSON-string ``payload_overview`` is parsed and the job runs to success."""
    overview_str = json.dumps({"optimization_type": "blackbox", "username": "alice"})
    store.seed_job(
        "opt-2",
        payload=REAL_RUN_PAYLOAD,
        payload_overview=overview_str,
    )
    worker.enqueue_job("opt-2")

    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-2", 0)

    # If the JSON-string branch worked, job succeeded (not failed due to bad overview).
    assert store._jobs["opt-2"]["status"] == "success"


def test_process_job_runs_a_stored_payload_with_the_retired_stop_score(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A run stored with ``budget.stop_at_score`` still starts and finishes, as on a resume or restart (SKY-691)."""
    payload = copy.deepcopy(REAL_RUN_PAYLOAD)
    payload["budget"] = {**payload.get("budget", {}), "stop_at_score": 0.9}
    store.seed_job("opt-stop", payload=payload)
    worker.enqueue_job("opt-stop")
    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-stop", 0)

    assert store._jobs["opt-stop"]["status"] == "success"


def test_process_job_handles_invalid_json_string_payload_overview_gracefully(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """An unparseable ``payload_overview`` does not break the run."""
    store.seed_job(
        "opt-3",
        payload=REAL_RUN_PAYLOAD,
        payload_overview="not-json-at-all",
    )
    worker.enqueue_job("opt-3")

    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-3", 0)

    assert store._jobs["opt-3"]["status"] == "success"


def test_process_job_handles_non_dict_json_payload_overview_gracefully(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A JSON payload overview that is not an object falls back to defaults."""
    store.seed_job(
        "opt-3b",
        payload=REAL_RUN_PAYLOAD,
        payload_overview="[]",
    )
    worker.enqueue_job("opt-3b")

    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-3b", 0)

    assert store._jobs["opt-3b"]["status"] == "success"


def test_process_job_sets_status_failed_on_nonzero_exit_without_result(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A non-zero subprocess exit code without a result marks the job failed."""
    store.seed_job("opt-4", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-4")

    # Exit code 1, no result events → RuntimeError caught by BaseException handler
    ctx, _proc = make_mp_context(exitcode=1, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-4", 0)  # must not raise — error handled internally

    assert store._jobs["opt-4"]["status"] == "failed"


def test_process_job_stores_the_final_status_when_the_error_holds_unstorable_text(
    worker: BackgroundWorker,
    store: FakeJobStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A NUL or a lone surrogate from a user's compose file does not reach the stored failure text."""
    # pytest-xdist cannot send a captured traceback that holds a lone surrogate.
    caplog.set_level(logging.CRITICAL)
    store.seed_job("opt-text", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-text")
    with pytest.raises(ComposeError) as caught:
        parse_compose(r'services: {a: {command: x, depends_on: ["b\0", "c\ud800"]}}')
    assert not is_storable(str(caught.value))
    ctx, _proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed") as notify,
        patch.object(engine_module, "validate_blackbox_payload", side_effect=caught.value),
    ):
        worker._process_job("opt-text", 0)

    job = store._jobs["opt-text"]
    assert job["status"] == "failed"
    assert "b, c?" in job["message"]
    assert is_storable(job["message"])
    assert notify.call_args.kwargs["message"] == job["message"]


def test_process_job_sigkill_fails_without_restart(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A SIGKILL leaves the run failed for the user to resume, retry or clone."""
    store.seed_job("opt-oom", payload=REAL_RUN_PAYLOAD, attempts=0)
    store.engine = MagicMock()
    worker.enqueue_job("opt-oom")

    ctx, _proc = make_mp_context(exitcode=-9, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-oom", 0)

    assert store._jobs["opt-oom"]["status"] == "failed"
    assert store._jobs["opt-oom"]["stop_reason"] == "interrupted"
    assert store._jobs["opt-oom"]["attempts"] == 0
    assert store.requeue_calls == []


def test_process_job_fails_classified_infrastructure_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Fail a sandbox/provider transport interruption instead of requeueing it."""
    store.seed_job("opt-transient", payload=REAL_RUN_PAYLOAD, attempts=0)
    store.engine = MagicMock()
    worker.enqueue_job("opt-transient")
    ctx, _proc = make_mp_context(
        exitcode=1,
        result_events=[
            {
                "type": EVENT_ERROR,
                "error": "sandbox transport interrupted",
                "error_type": "InfrastructureInterruptionError",
                "failure_kind": INFRASTRUCTURE_INTERRUPTION,
            }
        ],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-transient", 0)

    assert store._jobs["opt-transient"]["status"] == "failed"
    assert store._jobs["opt-transient"]["stop_reason"] == "interrupted"
    assert store.requeue_calls == []


@pytest.mark.parametrize(
    ("elapsed", "stop_reason"),
    [(181, "interrupted"), (120, None)],
)
def test_process_job_gives_a_guest_box_deadline_stop_the_interrupted_stop_reason(
    worker: BackgroundWorker,
    store: FakeJobStore,
    monkeypatch: pytest.MonkeyPatch,
    elapsed: float,
    stop_reason: str | None,
) -> None:
    """A guest box that stops at its 180 s deadline ends the run interrupted; an earlier stop stays failed (SKY-586)."""
    event = stopped_box_event(monkeypatch, lifetime=180, elapsed=elapsed)
    store.seed_job("opt-deadline", payload=REAL_RUN_PAYLOAD, attempts=0)
    store.engine = MagicMock()
    worker.enqueue_job("opt-deadline")
    ctx, _proc = make_mp_context(exitcode=0, result_events=[event])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-deadline", 0)

    job = store._jobs["opt-deadline"]
    assert job["status"] == "failed"
    assert job.get("stop_reason") == stop_reason
    assert job["attempts"] == 0
    assert job.get("recovery") is None
    assert store.requeue_calls == []


def test_process_job_does_not_recover_deterministic_failure_event(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Keep user, configuration, and provider HTTP errors terminal."""
    store.seed_job("opt-deterministic", payload=REAL_RUN_PAYLOAD, attempts=0)
    store.engine = MagicMock()
    worker.enqueue_job("opt-deterministic")
    ctx, _proc = make_mp_context(
        exitcode=1,
        result_events=[
            {
                "type": EVENT_ERROR,
                "error": "provider rejected the request with 400",
                "error_type": "ValueError",
                "failure_kind": DETERMINISTIC_FAILURE,
            }
        ],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-deterministic", 0)

    assert store._jobs["opt-deterministic"]["status"] == "failed"
    assert store.requeue_calls == []


def test_worker_shutdown_flag_is_temporary_only_for_active_job(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Distinguish service shutdown from an explicit persisted cancel."""
    event = threading.Event()
    event.set()
    store.seed_job("opt-shutdown", status="running")
    worker._running = False
    with pytest.raises(WorkerShutdownError):
        worker._raise_if_interrupted(event, "opt-shutdown")
    store.update_job("opt-shutdown", status="cancelled")
    with pytest.raises(engine_module.CancellationError):
        worker._raise_if_interrupted(event, "opt-shutdown")


def test_process_job_releases_run_when_worker_shuts_down_during_validating(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A shutdown while validating hands the run to the orphan sweep instead of failing it."""
    store.seed_job(
        "opt-stop-validating",
        payload=REAL_RUN_PAYLOAD,
        status="validating",
        claimed_by="w1",
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("opt-stop-validating")

    def _shutdown(*_args: object, **_kwargs: object) -> None:
        """Stop the worker while the payload is validated."""
        worker._running = False
        raise WorkerShutdownError("Optimization was interrupted by worker shutdown.")

    with (
        patch("core.worker.engine.notify_job_completed") as notify,
        patch.object(engine_module, "validate_blackbox_payload") as validate,
    ):
        validate.side_effect = _shutdown
        worker._process_job("opt-stop-validating", 0)

    job = store._jobs["opt-stop-validating"]
    assert job["status"] == "validating"
    assert job["claimed_by"] is None
    assert job["lease_expires_at"] is None
    assert job["recovery"]["cause"] == engine_module.WORKER_RESTART_CAUSE
    assert "completed_at" not in job
    notify.assert_not_called()


def test_release_for_restart_logs_a_lost_generation_fence(
    worker: BackgroundWorker,
    store: FakeJobStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A release that loses its generation fence says so instead of claiming the run was released.

    Args:
        worker: Worker under test.
        store: Fake store whose fenced update loses, as after an orphan sweep fence.
        caplog: Pytest fixture that captures the worker logs.
    """
    store.seed_job("opt-lost-release", status="running", execution_generation=3)
    store.update_job_if_status = MagicMock(return_value=False)  # type: ignore[attr-defined]
    caplog.set_level("INFO", logger=engine_module.__name__)

    worker._release_for_restart("opt-lost-release", 2)

    store.update_job_if_status.assert_called_once()  # type: ignore[attr-defined]
    assert "lost its generation 2 fence" in caplog.text
    assert "released for recovery" not in caplog.text


def test_process_job_releases_run_when_worker_shuts_down_during_running(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A shutdown while the optimizer runs leaves the run active for a live worker to resume."""
    store.seed_job("opt-stop-running", payload=REAL_RUN_PAYLOAD, claimed_by="w1")
    worker.enqueue_job("opt-stop-running")
    worker._running = True
    ctx, proc = make_mp_context(exitcode=0, result_events=[])
    proc.is_alive.return_value = True

    def _shutdown() -> None:
        """Stop the worker once the optimizer subprocess starts."""
        assert store._jobs["opt-stop-running"]["status"] == "running"
        worker._running = False
        for event in worker._cancel_events.values():
            event.set()

    proc.start.side_effect = _shutdown
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed") as notify,
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-stop-running", 0)

    job = store._jobs["opt-stop-running"]
    assert job["status"] == "running"
    assert job["claimed_by"] is None
    assert job["recovery"]["cause"] == engine_module.WORKER_RESTART_CAUSE
    assert job["message"] == "Waiting for a live worker after a restart"
    notify.assert_not_called()


def test_process_job_sets_status_failed_when_subprocess_sends_no_result(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A clean subprocess exit with no result event still marks the job failed."""
    store.seed_job("opt-5", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-5")

    # Exit code 0 but queue is empty → no result_dict → RuntimeError caught internally
    ctx, _proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-5", 0)  # must not raise — error handled internally

    assert store._jobs["opt-5"]["status"] == "failed"


def test_process_job_handles_key_error_when_job_deleted_mid_run(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """When get_job raises KeyError (job deleted), _process_job must log and return cleanly."""
    store.seed_job("opt-8", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-8")

    good_result = {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}
    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": good_result}],
    )
    protect_dispatch(store, ctx)

    original_get_job = store.get_job
    call_count = {"n": 0}

    def _get_job_side_effect(opt_id: str):
        """Return the row on first call; raise ``KeyError`` on subsequent calls."""
        call_count["n"] += 1
        # First call (load payload): return normally.
        # Second call (post-result status check): raise KeyError.
        if call_count["n"] >= 2:
            raise KeyError(opt_id)
        return original_get_job(opt_id)

    store.get_job = _get_job_side_effect  # type: ignore[method-assign,assignment]

    # Must NOT raise even though get_job raises KeyError on the second call.
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-8", 0)  # must not raise


def _run_with_status_reads(
    worker: BackgroundWorker, store: FakeJobStore, read: Callable[[int], dict[str, str]]
) -> tuple[MagicMock, int]:
    """Run ``opt-peer`` with a child that lives for three poll ticks and then returns a result.

    Args:
        worker: Worker under test.
        store: In-memory job store.
        read: Returns the store's status map; its argument counts the reads from 1.

    Returns:
        The child process mock and the number of status reads.
    """
    store.seed_job("opt-peer", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-peer")
    ctx, proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    proc.is_alive.side_effect = itertools.chain([True] * 3, itertools.repeat(False))
    protect_dispatch(store, ctx)
    reads = itertools.count(1)
    calls: list[int] = []

    def status_by_ids(optimization_ids: list[str]) -> dict[str, str]:
        """Answer one status read.

        Args:
            optimization_ids: The ids the worker asked for.

        Returns:
            What ``read`` gives for this call.
        """
        assert optimization_ids == ["opt-peer"]
        calls.append(next(reads))
        return read(calls[-1])

    with (
        patch.object(store, "get_jobs_status_by_ids", status_by_ids, create=True),
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-peer", 0)
    return proc, len(calls)


@pytest.mark.parametrize("persisted", ["cancelled", "paused"])
def test_a_stop_stored_by_another_pod_stops_the_running_child(
    worker: BackgroundWorker, store: FakeJobStore, persisted: str
) -> None:
    """A cancel or pause that only changes the stored status ends the run at the next tick.

    Args:
        worker: Worker under test.
        store: In-memory job store.
        persisted: Status the other pod wrote.
    """

    def stop_on_second_read(number: int) -> dict[str, str]:
        """Store the other pod's status at the second read.

        Args:
            number: Count of this read.

        Returns:
            The stored status by id.
        """
        if number == 2:
            store.update_job("opt-peer", status=persisted)
        return {"opt-peer": store._jobs["opt-peer"]["status"]}

    proc, _reads = _run_with_status_reads(worker, store, stop_on_second_read)

    # One tick before the stop; the tick that reads the stop does not wait for the child again.
    assert [call for call in proc.join.call_args_list if call.kwargs == {"timeout": worker._cancel_poll_interval}] == [
        proc.join.call_args_list[0]
    ]
    proc.terminate.assert_called()
    assert store._jobs["opt-peer"]["status"] == persisted
    assert "result" not in store._jobs["opt-peer"]


def test_a_failed_status_read_does_not_stop_the_running_child(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Database errors in the three cancel checks leave the run alone, and it succeeds."""

    def fail_while_running(number: int) -> dict[str, str]:
        """Fail each read that a cancel check makes.

        Args:
            number: Count of this read.

        Returns:
            The stored status by id.

        Raises:
            ConnectionError: For the first three reads.
        """
        if number <= 3:
            raise ConnectionError("database restarts")
        return {"opt-peer": store._jobs["opt-peer"]["status"]}

    _proc, reads = _run_with_status_reads(worker, store, fail_while_running)

    assert reads == 4
    assert store._jobs["opt-peer"]["status"] == "success"


def test_a_row_deleted_during_the_run_takes_the_deleted_path(
    worker: BackgroundWorker, store: FakeJobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A status map without the run is no cancel while the child runs, and a deleted run at the end."""
    with caplog.at_level(logging.INFO, logger=engine_module.__name__):
        _proc, reads = _run_with_status_reads(worker, store, lambda _number: {})

    assert reads == 4
    assert "Optimization opt-peer was deleted during execution" in caplog.text
    assert store._jobs["opt-peer"]["status"] == "running"


def test_the_cancel_check_reads_only_the_status() -> None:
    """Each check is one SELECT without the metrics, which can hold megabytes of scorer images."""
    sql_store = SQLiteJobStore()
    sql_store.create_job("opt-sql")
    sql_worker = BackgroundWorker(job_store=sql_store, num_workers=1)
    selects: list[str] = []
    sql_event.listen(sql_store.engine, "before_cursor_execute", lambda *args: selects.append(args[2]))

    sql_worker._raise_if_store_cancelled("opt-sql")
    assert sql_worker._persisted_status("opt-sql") == "pending"

    assert len(selects) == 2
    for statement in selects:
        assert statement.split("FROM")[0].split() == [
            "SELECT",
            "jobs.optimization_id",
            "AS",
            "jobs_optimization_id,",
            "jobs.status",
            "AS",
            "jobs_status",
        ]
    with pytest.raises(KeyError):
        sql_worker._persisted_status("gone")


def test_process_job_cancellation_error_notifies_cancelled(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """CancellationError fired *after* overview is assigned → notify called with status='cancelled'.

    We trigger cancel at the second _check_cancel() (after validation) by setting the event
    inside validate_payload, which is called after overview is assigned.
    """
    store.seed_job("opt-9", payload=REAL_RUN_PAYLOAD, execution_budget_id="budget", execution_budget_generation=0)
    worker.enqueue_job("opt-9")

    notify_mock = MagicMock()

    def _set_cancel_then_validate(*args, **kwargs):
        """Side effect that sets the cancel event from inside validation."""
        store.update_job("opt-9", status="cancelled")
        worker._cancel_events["opt-9"].set()

    with (
        patch("core.worker.engine.notify_job_completed", notify_mock),
        patch.object(engine_module, "validate_blackbox_payload") as validate,
    ):
        validate.side_effect = _set_cancel_then_validate
        worker._process_job("opt-9", 0)

    # notify_job_completed must have been called with status='cancelled'.
    call_kwargs = notify_mock.call_args_list
    assert any(kw.get("status") == "cancelled" for _, kw in call_kwargs)


def test_process_job_cancellation_error_uses_hebrew_message(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """The Hebrew cancellation message must appear in the engine code path."""
    source = inspect.getsource(engine_module)
    assert "CANCELLATION_REASON" in source
    assert CANCELLATION_REASON == "בוטלה על ידי המשתמש"


def test_process_job_generic_exception_sets_status_failed(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A generic exception during validation marks the job failed."""
    store.seed_job("opt-10", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-10")

    ctx, _proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload") as validate,
    ):
        # validate_payload raises a generic exception (after overview is assigned)
        validate.side_effect = RuntimeError("boom")
        worker._process_job("opt-10", 0)  # must not raise — error handled internally

    assert store._jobs["opt-10"]["status"] == "failed"


def test_process_job_system_exit_sets_status_failed_and_reraises(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """SystemExit must set status='failed' and then re-raise (is_shutdown=True path)."""
    store.seed_job("opt-11", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-11")

    ctx, _proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload") as validate,
    ):
        validate.side_effect = SystemExit(1)
        with pytest.raises(SystemExit):
            worker._process_job("opt-11", 0)

    assert store._jobs["opt-11"]["status"] == "failed"


def test_process_job_keyboard_interrupt_sets_status_failed_and_reraises(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """KeyboardInterrupt (is_shutdown=True) must set status='failed' and re-raise."""
    store.seed_job("opt-12", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-12")

    ctx, _proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload") as validate,
    ):
        validate.side_effect = KeyboardInterrupt()
        with pytest.raises(KeyboardInterrupt):
            worker._process_job("opt-12", 0)

    assert store._jobs["opt-12"]["status"] == "failed"


def _stall_ctx() -> tuple[MagicMock, MagicMock]:
    """Build an mp context whose child stays alive and emits no events.

    Returns:
        ``(ctx, proc)`` where ``proc.is_alive()`` always returns ``True`` and
        the queue is empty — the shape that should trip the stall watchdog.
    """
    proc = fake_mp_process(exitcode=0, is_alive=True)
    mq = fake_mp_queue()
    ctx = MagicMock()
    ctx.Queue.return_value = mq
    ctx.Process.return_value = proc
    ctx.get_start_method.return_value = "spawn"
    return ctx, proc


def test_process_job_watchdog_fails_run_that_emits_no_events(
    worker: BackgroundWorker,
    store: FakeJobStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A live child that emits nothing past the stall window is failed and terminated."""
    store.seed_job("opt-stall", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-stall")

    ctx, proc = _stall_ctx()
    protect_dispatch(store, ctx)
    monkeypatch.setattr(engine_module.settings, "job_stall_timeout_seconds", 1.0)

    # A monotonic clock that jumps far past the 1s window on every read forces
    # the watchdog to trip on the first event-less iteration, deterministically.
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
        patch.object(engine_module.time, "monotonic", side_effect=itertools.count(0.0, 100_000.0)),
    ):
        worker._process_job("opt-stall", 0)  # must not raise — handled internally

    assert store._jobs["opt-stall"]["status"] == "failed"
    assert "stall" in store._jobs["opt-stall"]["message"].lower()
    assert proc.terminate.called


def test_process_job_watchdog_disabled_when_timeout_zero(
    worker: BackgroundWorker,
    store: FakeJobStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A zero stall timeout disables the watchdog: an event-less child is not stall-failed."""
    store.seed_job("opt-nowatch", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-nowatch")

    # Child stays alive for two iterations then exits cleanly with a result, so
    # the run completes normally — the watchdog must never look at the clock.
    proc = fake_mp_process(exitcode=0, is_alive=[True, True, False, False])
    mq = fake_mp_queue(make_result_event())
    ctx = MagicMock()
    ctx.Queue.return_value = mq
    ctx.Process.return_value = proc
    ctx.get_start_method.return_value = "spawn"
    protect_dispatch(store, ctx)
    monkeypatch.setattr(engine_module.settings, "job_stall_timeout_seconds", 0.0)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-nowatch", 0)

    assert store._jobs["opt-nowatch"]["status"] == "success"
    assert not proc.terminate.called


def test_process_job_watchdog_does_not_fire_while_events_flow(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """Draining events each iteration keeps the stall timer reset so the run completes."""
    store.seed_job("opt-live", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-live")

    proc = fake_mp_process(exitcode=0, is_alive=[True, True, False, False])
    mq = fake_mp_queue(make_progress_event(), make_result_event())
    ctx = MagicMock()
    ctx.Queue.return_value = mq
    ctx.Process.return_value = proc
    ctx.get_start_method.return_value = "spawn"
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-live", 0)

    assert store._jobs["opt-live"]["status"] == "success"
    assert not proc.terminate.called


@pytest.mark.parametrize("evidence", [{"stop_cause": "sandbox_traffic"}, {}])
def test_a_traffic_stop_keeps_its_cause_in_the_run_and_the_notification(
    worker: BackgroundWorker, store: FakeJobStore, evidence: dict[str, str]
) -> None:
    """The run page and the message both read the cause of the stop (SKY-1408)."""
    store.seed_job("opt-traffic", payload=REAL_RUN_PAYLOAD)
    worker.enqueue_job("opt-traffic")
    outcome = {"result_availability": "none", "result": None, "message": "stopped", "evidence": evidence}
    ctx, _proc = make_mp_context(exitcode=0, result_events=[{"type": EVENT_TERMINAL, "outcome": outcome}])
    protect_dispatch(store, ctx)
    with (
        patch("core.worker.engine.notify_job_completed") as notify,
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-traffic", 0)

    job = store._jobs["opt-traffic"]
    assert job["status"] == "stopped"
    assert job["terminal_evidence"].get("stop_cause") == evidence.get("stop_cause")
    assert notify.call_args.kwargs["stop_cause"] == evidence.get("stop_cause")


def test_process_job_records_run_completed_milestone(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A successful run emits one ``run_completed`` telemetry milestone with structural props only."""
    store.seed_job(
        "opt-tel",
        payload=REAL_RUN_PAYLOAD,
        payload_overview={
            "optimization_type": "blackbox",
            "username": "alice",
            "optimizer_name": "gepa",
            "model_name": "openai/gpt-4o-mini",
            "token_source": "managed",
            "name": "secret run name",
        },
    )
    worker.enqueue_job("opt-tel")

    ctx, _proc = make_mp_context(
        exitcode=0,
        result_events=[{"type": EVENT_RESULT, "result": {"baseline_test_metric": 0.5, "optimized_test_metric": 0.7}}],
    )
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event") as record,
        patch.object(engine_module, "validate_blackbox_payload"),
    ):
        worker._process_job("opt-tel", 0)

    assert store._jobs["opt-tel"]["status"] == "success"
    record.assert_called_once()
    kwargs = record.call_args.kwargs
    assert kwargs["username"] == "alice"
    assert kwargs["name"] == "run_completed"
    assert kwargs["properties"] == {
        "status": "success",
        "optimization_type": "blackbox",
        "optimizer": "gepa",
        "model": "openai/gpt-4o-mini",
        "token_source": "managed",
        "baseline": 0.5,
        "optimized": 0.7,
        "lift": pytest.approx(0.2),
        "held_out": False,
        "held_out_rows": None,
        "from_sample": False,
    }


def test_process_job_records_run_failed_milestone(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A failed run emits ``run_failed`` and a telemetry error never changes the outcome."""
    store.seed_job("opt-bad", payload=None, payload_overview={"username": "alice", "optimization_type": "run"})
    worker.enqueue_job("opt-bad")

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event", side_effect=RuntimeError("telemetry down")) as record,
    ):
        worker._process_job("opt-bad", 0)

    assert store._jobs["opt-bad"]["status"] == "failed"
    record.assert_called_once()
    assert record.call_args.kwargs["name"] == "run_failed"
    assert record.call_args.kwargs["properties"]["status"] == "failed"


_BLACKBOX_PAYLOAD: dict = {
    "name": "bb",
    "username": "alice",
    "seed_candidate": "hello world",
    "objective": "more vowels",
    "scorer": {"kind": "python", "metric_code": "def score(candidate, case=None): return 1.0"},
    "reflection_model_config": {"name": "gpt-4o"},
    "target": {"kind": "repo", "repo": {"repository": "acme/app", "editable_paths": ["src"]}},
}

_BLACKBOX_OVERVIEW: dict = {
    "optimization_type": "blackbox",
    "username": "alice",
    "optimizer_name": "auto",
    "model_name": "gpt-4o",
    "token_source": "managed",
}


@pytest.mark.parametrize(
    "target", [{"kind": "text"}, {"kind": "agent", "harness": "custom", "model": "openai/task", "run_command": "run"}]
)
def test_a_stored_text_or_agent_run_never_runs_again(
    worker: BackgroundWorker, store: FakeJobStore, target: dict[str, str]
) -> None:
    """A stored text or agent run fails before any setup, because every run optimizes a repository (SKY-834)."""
    payload = {**_BLACKBOX_PAYLOAD, "target": target}
    store.seed_job("retired", payload=payload, payload_overview=_BLACKBOX_OVERVIEW, execution_budget_id="budget")
    worker.enqueue_job("retired")
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.ModelGateway") as gateway,
    ):
        worker._process_job("retired", 0)
    assert store._jobs["retired"]["status"] == "failed"
    assert "Every run optimizes a repository" in store._jobs["retired"]["message"]
    gateway.assert_not_called()


def test_a_stored_claude_code_run_never_runs_outside_the_mac_app(
    worker: BackgroundWorker, store: FakeJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored cloud run with the Claude Code proposer fails before any setup (SKY-1218).

    Args:
        worker: The background worker under test.
        store: The fake job store.
        monkeypatch: Pytest fixture for the server mode.
    """
    monkeypatch.setattr(engine_module.settings, "local_mode", False)
    payload = {**_BLACKBOX_PAYLOAD, "proposer": {"harness": "claude_code"}}
    store.seed_job("claude", payload=payload, payload_overview=_BLACKBOX_OVERVIEW, execution_budget_id="budget")
    worker.enqueue_job("claude")
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.ModelGateway") as gateway,
    ):
        worker._process_job("claude", 0)
    assert store._jobs["claude"]["status"] == "failed"
    assert "runs only in the desktop app" in store._jobs["claude"]["message"]
    gateway.assert_not_called()


def test_protected_blackbox_novelty_failure_has_plain_detail(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Store the domain detail without an HTTP status prefix on legacy jobs."""
    payload = {
        **_BLACKBOX_PAYLOAD,
        "reflection_model_config": {"name": "anthropic/claude-sonnet-4", "token_source": "byok"},
        "strategy": {"mode": "single", "engine": "shinka_evolve"},
        "shinka": {"novelty": True},
    }
    store.seed_job("novelty", payload=payload, payload_overview=_BLACKBOX_OVERVIEW, execution_budget_id="budget")
    worker.enqueue_job("novelty")
    with patch("core.worker.engine.notify_job_completed"):
        worker._process_job("novelty", 0)
    assert store._jobs["novelty"]["status"] == "failed"
    assert store._jobs["novelty"]["message"] == DomainError("submission.byok_novelty_unsupported").detail


@pytest.mark.parametrize("source", ["explicit", "inherited"])
def test_protected_blackbox_custom_novelty_fails_in_worker(
    worker: BackgroundWorker, store: FakeJobStore, source: str
) -> None:
    """Validate the saved custom reflection base before running a protected job."""
    payload = {
        **_BLACKBOX_PAYLOAD,
        "reflection_model_config": {
            "name": "openai/gpt-4o",
            "token_source": "byok" if source == "explicit" else None,
            "byok_provider": "openai",
        },
        "token_source": "byok",
        "strategy": {"mode": "single", "engine": "shinka_evolve"},
        "shinka": {"novelty": True},
        "max_cost_cents": 100,
    }
    store.engine = MagicMock()
    store.seed_job("custom-novelty", payload=payload, payload_overview=_BLACKBOX_OVERVIEW, execution_budget_id="budget")
    worker.enqueue_job("custom-novelty")
    vault = MagicMock()
    vault.resolve_connection.return_value = MagicMock(api_base="https://custom.example/v1")
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event"),
        patch("core.worker.engine.ProviderKeyVault", return_value=vault),
    ):
        worker._process_job("custom-novelty", 0)
    assert store._jobs["custom-novelty"]["status"] == "failed"
    assert store._jobs["custom-novelty"]["message"] == DomainError("submission.byok_novelty_unsupported").detail
    # The endpoint comes from the key that serves the reflection model (SKY-960).
    vault.resolve_connection.assert_called_once_with(payload["username"], "openai", "openai/gpt-4o", verified_only=True)


def test_gateway_domain_failure_has_plain_detail(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Convert a gateway DomainError before recording a protected worker failure."""
    store.engine = MagicMock()
    store.seed_job(
        "gateway-domain",
        payload=_BLACKBOX_PAYLOAD,
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("gateway-domain")
    gateway = MagicMock()
    gateway.protect_payload.side_effect = DomainError("submission.byok_novelty_unsupported")
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event"),
        patch("core.worker.engine.validate_blackbox_payload"),
        patch("core.worker.engine.payload_uses_token_source", return_value=False),
        patch("core.worker.engine.ModelGateway", return_value=gateway),
        patch("core.worker.engine.BudgetService"),
        patch("core.worker.engine.BudgetRuntime"),
        patch("core.worker.engine.bind_protected_sandbox"),
        patch("core.worker.engine.protected_image", return_value=None),
        patch("core.worker.engine.resolve_execution_credentials", side_effect=lambda payload, **kwargs: payload),
        patch.object(worker, "_close_budget_gateway", return_value=(None, None)),
    ):
        worker._process_job("gateway-domain", 0)
    gateway.protect_payload.assert_called_once()
    assert store._jobs["gateway-domain"]["message"] == DomainError("submission.byok_novelty_unsupported").detail


def test_a_long_image_load_keeps_the_lease(
    worker: BackgroundWorker, store: FakeJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renew the run's lease while Docker loads the sandbox image for longer than the lease (SKY-1472)."""
    store.engine = MagicMock()
    store.seed_job(
        "slow-image",
        payload=_BLACKBOX_PAYLOAD,
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("slow-image")
    worker._claimed_jobs.add("slow-image")
    worker._thread_current_job[0] = "slow-image"
    monkeypatch.setattr(worker, "_lease_seconds", 0.3)
    renewed = threading.Event()
    loading = threading.Event()

    def extend(job_id: str, _pod: str, _seconds: float) -> bool:
        """Record a renewal that another thread makes during the load.

        Args:
            job_id: The run.
            _pod: The worker's name.
            _seconds: The lease window.

        Returns:
            ``True``: the worker still owns the run.
        """
        if job_id == "slow-image" and loading.is_set() and threading.current_thread().name.startswith("lease-renew-"):
            renewed.set()
        return True

    def load(_settings: Any) -> None:
        """Hold the image load until the lease is renewed, then fail the run.

        Args:
            _settings: The settings.

        Raises:
            UnpricedOperationError: Always, so the test starts no run.
        """
        loading.set()
        kept.append(renewed.wait(5))
        loading.clear()
        raise UnpricedOperationError("Docker could not load the sandbox image.")

    kept: list[bool] = []
    monkeypatch.setattr(store, "extend_lease", extend, raising=False)
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event"),
        patch("core.worker.engine.validate_blackbox_payload"),
        patch("core.worker.engine.payload_uses_token_source", return_value=False),
        patch("core.worker.engine.ModelGateway"),
        patch("core.worker.engine.BudgetService"),
        patch("core.worker.engine.BudgetRuntime"),
        patch("core.worker.engine.protected_image", side_effect=load),
        patch.object(worker, "_close_budget_gateway", return_value=(None, None)),
    ):
        worker._process_job("slow-image", 0)
    assert kept == [True]
    assert store._jobs["slow-image"]["status"] == "failed"


def _fail_protected_run(
    worker: BackgroundWorker, store: FakeJobStore, failure: Callable[[MagicMock], None]
) -> tuple[MagicMock, MagicMock, list[str]]:
    """Run a protected blackbox job whose payload protection fails, with the budget gateway mocked.

    Args:
        worker: Worker under test.
        store: In-memory job store.
        failure: Runs in place of payload protection with the gateway, and raises the run's error.

    Returns:
        The mocked gateway, the completion notification mock, and the order of budget calls.
    """
    store.engine = MagicMock()
    store.seed_job(
        "failed-budget",
        payload=_BLACKBOX_PAYLOAD,
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("failed-budget")
    gateway = MagicMock()
    gateway.runtime.generation = 0
    # No sandbox to stop, so the failure close is the only budget publication.
    gateway.detach_sandbox.return_value = None
    gateway.protect_payload.side_effect = lambda *args, **kwargs: failure(gateway)
    calls: list[str] = []
    gateway.runtime.service.close_for_failed_job.side_effect = lambda *args, **kwargs: calls.append("close")
    with (
        patch("core.worker.engine.notify_job_completed") as notify,
        patch("core.worker.engine.record_server_event"),
        patch("core.worker.engine.validate_blackbox_payload"),
        patch("core.worker.engine.payload_uses_token_source", return_value=False),
        patch("core.worker.engine.ModelGateway", return_value=gateway),
        patch("core.worker.engine.BudgetService"),
        patch("core.worker.engine.BudgetRuntime"),
        patch("core.worker.engine.bind_protected_sandbox"),
        patch("core.worker.engine.protected_image", return_value=None),
        patch("core.worker.engine.resolve_execution_credentials", side_effect=lambda payload, **kwargs: payload),
        patch.object(worker, "_close_budget_gateway", return_value=(None, None)),
        patch.object(worker, "_publish_budget_snapshot", side_effect=lambda *args: calls.append("publish")),
    ):
        worker._process_job("failed-budget", 0)
    return gateway, notify, calls


def _stall(gateway: MagicMock) -> None:
    """Fail the run with a generic error.

    Args:
        gateway: The run's mocked gateway, unused.

    Raises:
        RuntimeError: Always, as a stalled run does.
    """
    raise RuntimeError("stalled")


def test_failed_protected_run_closes_its_budget(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """A failed protected run closes its own epoch's budget, then republishes it (SKY-529)."""
    gateway, notify, calls = _fail_protected_run(worker, store, _stall)

    assert store._jobs["failed-budget"]["status"] == "failed"
    gateway.runtime.service.close_for_failed_job.assert_called_once_with(
        gateway.runtime.budget_id, gateway.runtime.username, expected_generation=0
    )
    assert calls == ["close", "publish"]
    notify.assert_called_once()


def test_failed_budget_close_error_still_notifies(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """A budget close that fails publishes nothing new and still sends the failure notification."""

    def stall_with_broken_close(gateway: MagicMock) -> None:
        """Make the coming budget close fail, then fail the run.

        Args:
            gateway: The run's mocked gateway.

        Raises:
            RuntimeError: Always, as a stalled run does.
        """
        gateway.runtime.service.close_for_failed_job.side_effect = RuntimeError("database down")
        raise RuntimeError("stalled")

    gateway, notify, calls = _fail_protected_run(worker, store, stall_with_broken_close)

    assert store._jobs["failed-budget"]["status"] == "failed"
    gateway.runtime.service.close_for_failed_job.assert_called_once()
    assert calls == []
    notify.assert_called_once()


@pytest.mark.parametrize("persisted", ["cancelled", "paused"])
def test_cancelled_or_paused_protected_run_keeps_its_budget(
    worker: BackgroundWorker, store: FakeJobStore, persisted: str
) -> None:
    """A cancel or pause leaves the budget to its own endpoint, so the failure close never runs.

    Args:
        worker: Worker under test.
        store: In-memory job store.
        persisted: Terminal status the cancel or pause endpoint wrote.
    """

    def stop_from_endpoint(gateway: MagicMock) -> None:
        """Write the endpoint's terminal status, then stop the run cooperatively.

        Args:
            gateway: The run's mocked gateway, unused.

        Raises:
            CancellationError: Always, as the cancel watcher does.
        """
        store.update_job("failed-budget", status=persisted)
        raise engine_module.CancellationError("stopped")

    gateway, _notify, calls = _fail_protected_run(worker, store, stop_from_endpoint)

    assert store._jobs["failed-budget"]["status"] == persisted
    gateway.runtime.service.close_for_failed_job.assert_not_called()
    assert calls == []


def test_lost_failure_write_keeps_the_budget(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """A failure write that loses its generation fence leaves the new owner's budget alone."""
    store.update_job_if_status = MagicMock(return_value=False)  # type: ignore[attr-defined]

    gateway, notify, calls = _fail_protected_run(worker, store, _stall)

    store.update_job_if_status.assert_called_once()  # type: ignore[attr-defined]
    gateway.runtime.service.close_for_failed_job.assert_not_called()
    assert calls == []
    notify.assert_not_called()


def _run_repository_job(
    worker: BackgroundWorker,
    store: FakeJobStore,
    snapshot: dict,
    *,
    patched: dict[str, Any] | None = None,
    proposer: dict[str, Any] | None = None,
    staged: Any = None,
    sandbox_runtime: Any = None,
    seed: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
) -> tuple[MagicMock, MagicMock, Any]:
    """Run one stored repository job with staging that leaves ``snapshot`` on the payload.

    Args:
        worker: The worker under test.
        store: Its job store.
        snapshot: What staging records under the repository snapshot key.
        patched: Engine names mapped to the stand-ins that replace them,
            applied after the defaults.
        proposer: The stored ``proposer`` settings, or ``None`` to keep the
            request's own.
        staged: What staging returns, or ``None`` for a mock.
        sandbox_runtime: The parent's sandbox runtime, which also gets a
            budget that runs each paid call at once; ``None`` keeps the mock.
        seed: Extra fields on the stored job row.
        target: Extra fields on the stored payload's target.

    Returns:
        The budget gateway, the publish step and the staged repository.
    """
    request = BlackboxRunRequest(
        username="alice",
        recipe="repo",
        scorer={"kind": "python", "metric_code": "def score(candidate, case=None): return 1.0"},
        target={"kind": "repo", "repo": {"repository": "acme/app", "editable_paths": ["src"]}},
        reflection_model_config={"name": "gpt-4o"},
        hardening_job_id="hardening-1",
    )
    payload = request.model_dump(mode="json", by_alias=True)
    if proposer is not None:
        payload["proposer"] = proposer
    payload["target"].update(target or {})
    store.engine = MagicMock()
    store.seed_job(
        "repo-hardened",
        payload=payload,
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
        **(seed or {}),
    )
    worker.enqueue_job("repo-hardened")
    gateway = MagicMock()
    gateway.protect_payload.side_effect = lambda payload, **kwargs: payload
    gateway.cost_ceiling_cents.return_value = 100
    if sandbox_runtime is not None:
        gateway.parent_sandbox_runtime.return_value = sandbox_runtime
        gateway.runtime = _FakeBudget()
    if staged is None:
        staged = MagicMock()

    def stage(payload: dict, **kwargs: object) -> tuple[dict, MagicMock]:
        """Stage the repository the way the real step leaves the payload."""
        payload["target"]["repo"][engine_module.ENVIRONMENT_KEY] = {}
        payload[REPO_SNAPSHOT_KEY] = snapshot
        return payload, staged

    ctx, _proc = make_mp_context(exitcode=0, result_events=[make_result_event()])
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("core.worker.engine.notify_job_completed"))
        stack.enter_context(patch("core.worker.engine.record_server_event"))
        stack.enter_context(patch("core.worker.engine.validate_blackbox_payload"))
        stack.enter_context(patch("core.worker.engine.payload_uses_token_source", return_value=False))
        stack.enter_context(patch("core.worker.engine.ModelGateway", return_value=gateway))
        stack.enter_context(patch("core.worker.engine.BudgetService"))
        stack.enter_context(patch("core.worker.engine.BudgetRuntime"))
        stack.enter_context(patch("core.worker.engine.bind_protected_sandbox"))
        stack.enter_context(patch("core.worker.engine.protected_image", return_value=None))
        stack.enter_context(
            patch("core.worker.engine.resolve_execution_credentials", side_effect=lambda payload, **kwargs: payload)
        )
        stack.enter_context(patch("core.worker.engine.stage_repository", side_effect=stage))
        stack.enter_context(patch("core.worker.engine.check_repository", return_value=[]))
        stack.enter_context(patch("core.worker.engine.infer_repo_setup", return_value=None))
        stack.enter_context(patch("core.worker.engine.bind_repo_scorer"))
        stack.enter_context(patch("core.worker.engine.has_exposed_execution_credentials", return_value=False))
        stack.enter_context(patch("core.worker.engine.mp.get_context", return_value=ctx))
        publish = stack.enter_context(patch("core.worker.engine.publish_improvement"))
        stack.enter_context(patch.object(worker, "_record_repo_commit"))
        stack.enter_context(patch.object(worker, "_record_repo_environment", return_value=None))
        stack.enter_context(patch.object(worker, "_close_budget_gateway", return_value=(None, None)))
        for name, replacement in (patched or {}).items():
            stack.enter_context(patch(f"core.worker.engine.{name}", replacement))
        worker._process_job("repo-hardened", 0)
    return gateway, publish, staged


@pytest.mark.parametrize(
    ("engine", "runs"), [("gepa", False), ("best_of_n", False), ("auto", False), ("autoresearch", True)]
)
@pytest.mark.usefixtures("pinned_step_engines")
def test_a_stored_job_with_a_files_proposer_runs_only_on_an_engine_with_a_harness_step(
    engine: str, runs: bool, worker: BackgroundWorker, store: FakeJobStore
) -> None:
    """A stored job with ``[proposer] entry`` fails before the loop when its engine runs no harness step (SKY-1090).

    Args:
        engine: The single run's engine, or ``auto`` for an Auto run, which the pinned set leaves without a harness step.
        runs: Whether the engine runs the file's command as its harness step.
        worker: The worker under test.
        store: The fake job store that holds the run.
    """
    staged = MagicMock()

    def stage(payload: dict, **kwargs: object) -> tuple[dict, MagicMock]:
        """Stage a single run whose file has ``[proposer] entry``, the way a job stored before the check is left.

        Args:
            payload: The run payload.
            **kwargs: The staging options.

        Returns:
            The staged payload and repository.
        """
        payload["target"]["repo"][engine_module.ENVIRONMENT_KEY] = {}
        payload[REPO_SNAPSHOT_KEY] = {"file_proposer": True}
        payload["strategy"] = {"mode": "auto"} if engine == "auto" else {"mode": "single", "engine": engine}
        return payload, staged

    _gateway, publish, _staged = _run_repository_job(
        worker, store, {}, patched={"stage_repository": MagicMock(side_effect=stage)}
    )

    job = store._jobs["repo-hardened"]
    if runs:
        publish.assert_called_once()
    else:
        assert job["status"] == "failed"
        assert "its engine runs no harness step" in job["message"]
        names = " or ".join(ENGINES[step].label for step in sorted(PINNED_STEP_ENGINES))
        assert f"choose {names}, and start the run again" in job["message"]
        publish.assert_not_called()


def test_repository_run_hands_its_hardening_job_id_to_the_publish(
    worker: BackgroundWorker, store: FakeJobStore
) -> None:
    """The setup's hardening job id goes from the stored run request to the PR publish (SKY-356)."""
    _gateway, publish, staged = _run_repository_job(worker, store, {})

    publish.assert_called_once()
    published_payload = publish.call_args.args[1]
    assert published_payload["hardening_job_id"] == "hardening-1"
    assert publish.call_args.args[2] is staged
    assert publish.call_args.kwargs["username"] == "alice"


def test_repository_run_adds_its_record_before_the_publish(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """The run end adds the run record with the pinned image before the PR text is made (SKY-694)."""
    order: list[str] = []
    record = MagicMock(side_effect=lambda *args, **kwargs: order.append("record"))
    publish = MagicMock(side_effect=lambda *args, **kwargs: order.append("publish"))

    _gateway, _publish, staged = _run_repository_job(
        worker, store, {}, patched={"add_run_record": record, "publish_improvement": publish}
    )

    assert order == ["record", "publish"]
    assert record.call_args.args[0] is publish.call_args.args[0]
    assert record.call_args.args[2] is staged
    assert record.call_args.kwargs == {"image": None}


def test_a_repository_run_asks_the_gateway_for_the_account_connectors(
    worker: BackgroundWorker, store: FakeJobStore
) -> None:
    """A repository run protects its payload with every enabled connector of the account (SKY-1236)."""
    gateway, _publish, _staged = _run_repository_job(worker, store, {})

    gateway.protect_payload.assert_called_once()
    assert gateway.protect_payload.call_args.kwargs["account_connectors"] is True


def _box_staged(tmp_path: Path, source: tuple[str, str], role: str = "run") -> repo_staging.StagedRepository:
    """Stage a tree whose ``[run]`` or ``[metric]`` box uses one user image source (SKY-737).

    Args:
        tmp_path: Pytest temporary folder.
        source: The box source as ``(kind, value)``: ``image`` or ``dockerfile``.
        role: The box that uses the source.

    Returns:
        A staged repository with that box source and no hidden paths.
    """
    files = {"box/Dockerfile": "FROM python:3.12-slim\n", "src/app.py": "x = 1\n"}
    return repo_staging.StagedRepository(
        snapshot=RepoSnapshot(commit="c" * 40, archive=_tree(tmp_path, files), readonly_paths=(), size_bytes=1),
        secrets={},
        workdir=tmp_path,
        box_sources={role: source},
    )


@pytest.fixture
def _non_root_local_images(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each image outside a registry a non-root USER, so the tests need no local Docker (SKY-891).

    Args:
        monkeypatch: Restores the local USER read after the test.
    """
    monkeypatch.setattr(repo_staging, "_local_image_user", lambda image: ("1000",))


@pytest.mark.usefixtures("_non_root_local_images")
@pytest.mark.parametrize(("held", "builds"), [(True, 1), (False, 2)], ids=["held", "pruned"])
def test_a_repository_run_builds_again_when_its_reused_local_image_is_gone(
    worker: BackgroundWorker,
    store: FakeJobStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: bool,
    builds: int,
) -> None:
    """A second run reuses the first run's local build only while Docker still holds it (SKY-737).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
        held: Whether ``docker image inspect`` still finds the image.
        builds: How many builds the two runs make.
    """
    monkeypatch.setattr(repo_staging, "_local_image_exists", lambda image: held)
    builder = _LocalBuilder()
    published: list[Any] = []
    for attempt in range(2):
        workdir = tmp_path / str(attempt)
        workdir.mkdir()
        _gateway, publish, _staged = _run_repository_job(
            worker,
            store,
            {},
            staged=_box_staged(workdir, ("dockerfile", "box/Dockerfile")),
            sandbox_runtime=_ImageRuntime(),
            patched={"image_builder": lambda settings: builder, "add_run_record": MagicMock()},
        )
        published.append(publish.call_args.args[2])

    assert len(builder.requests) == builds
    assert len(store.image_builds) == builds
    assert [staged.box_images["run"]["image"] for staged in published] == [_BUILT_IMAGE, _BUILT_IMAGE]
    assert store.get_job("repo-hardened")["box_images"] == published[-1].box_images


@pytest.mark.usefixtures("_non_root_local_images")
def test_a_cancel_during_the_image_build_stops_the_build_and_keeps_the_run_cancelled(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """A cancel that lands while the build runs reaches the builder, and the run ends cancelled (SKY-891).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
    """
    seen: list[bool] = []

    class _CancelledMidBuild(_LocalBuilder):
        """Take the user's cancel while the build runs."""

        def build(self, request: Any, *, cancelled: Any = None, on_start: Any = None) -> Any:
            """Cancel the run, then build as the fake does.

            Args:
                request: The build request.
                cancelled: The engine's cancel check.
                on_start: Not used: the fake starts no remote build.

            Returns:
                What the fake builder returns.
            """
            store.update_job("repo-hardened", status="cancelled")
            worker._cancel_events["repo-hardened"].set()
            seen.append(cancelled())
            return super().build(request, cancelled=cancelled)

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile")),
        sandbox_runtime=_ImageRuntime(),
        patched={"image_builder": lambda settings: _CancelledMidBuild(), "add_run_record": MagicMock()},
    )

    assert seen == [True]
    publish.assert_not_called()
    assert store.get_job("repo-hardened")["status"] == "cancelled"
    assert store.image_builds == []


@pytest.mark.usefixtures("_non_root_local_images")
def test_a_cancel_stored_by_another_pod_stops_the_image_build(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel that only changes the stored status, with no cancel flag in this worker, stops the build (SKY-891).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    seen: list[tuple[bool, bool]] = []
    # The real store's narrow status read, which the cross-pod cancel check polls.
    monkeypatch.setattr(
        store,
        "get_jobs_status_by_ids",
        lambda optimization_ids: {job_id: store.get_job(job_id)["status"] for job_id in optimization_ids},
        raising=False,
    )

    class _CancelledByPeer(_LocalBuilder):
        """Take a cancel that another pod stored while the build runs."""

        def build(self, request: Any, *, cancelled: Any = None, on_start: Any = None) -> Any:
            """Store the cancel, then build as the fake does.

            Args:
                request: The build request.
                cancelled: The engine's cancel check.
                on_start: Not used: the fake starts no remote build.

            Returns:
                What the fake builder returns.
            """
            store.update_job("repo-hardened", status="cancelled")
            seen.append((worker._cancel_events["repo-hardened"].is_set(), cancelled()))
            return super().build(request, cancelled=cancelled)

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile")),
        sandbox_runtime=_ImageRuntime(),
        patched={"image_builder": lambda settings: _CancelledByPeer(), "add_run_record": MagicMock()},
    )

    assert seen == [(False, True)]
    publish.assert_not_called()
    assert store.get_job("repo-hardened")["status"] == "cancelled"
    assert store.image_builds == []


@pytest.mark.usefixtures("_non_root_local_images")
def test_a_worker_shutdown_during_the_image_build_releases_the_run_for_a_restart(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """A build stopped by a worker shutdown releases the run for a restart; it does not cancel it (SKY-891).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
    """

    class _StoppedByShutdown(_LocalBuilder):
        """Take a worker shutdown while the build runs."""

        def build(self, request: Any, *, cancelled: Any = None, on_start: Any = None) -> Any:
            """Stop the worker, then build as the fake does.

            Args:
                request: The build request.
                cancelled: The engine's cancel check.
                on_start: Not used: the fake starts no remote build.

            Returns:
                What the fake builder returns.
            """
            worker._running = False
            worker._cancel_events["repo-hardened"].set()
            return super().build(request, cancelled=cancelled)

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile")),
        sandbox_runtime=_ImageRuntime(),
        patched={"image_builder": lambda settings: _StoppedByShutdown(), "add_run_record": MagicMock()},
    )

    job = store.get_job("repo-hardened")
    publish.assert_not_called()
    assert job["status"] != "cancelled"
    assert job["claimed_by"] is None
    assert job["recovery"]["cause"] == engine_module.WORKER_RESTART_CAUSE
    assert store.image_builds == []


def test_a_resumed_repository_run_boots_from_its_pinned_box_images(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """A resume uses the images on the job row and builds, checks and pins nothing new (SKY-737).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
    """
    pinned = {"run": {"image": _BUILT_IMAGE, "digest": "sha256:" + "b" * 64, "source": "dockerfile"}}
    runtime, builder = _ImageRuntime(), _LocalBuilder()

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile")),
        sandbox_runtime=runtime,
        seed={"box_images": pinned},
        patched={"image_builder": lambda settings: builder, "add_run_record": MagicMock()},
    )

    assert publish.call_args.args[2].box_images == pinned
    assert store.get_job("repo-hardened")["box_images"] == pinned
    assert builder.requests == []
    assert runtime.specs == []


@pytest.mark.usefixtures("_non_root_local_images")
def test_a_parallel_start_that_pinned_first_gives_its_box_images(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """When another start of the same run pinned first, this start uses that start's images (SKY-737).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
    """
    first = {"run": {"image": "registry.example/first@sha256:" + "d" * 64, "digest": "sha256:" + "d" * 64}}
    store.pin_box_images = MagicMock(return_value=first)  # type: ignore[method-assign]
    image = "registry.example/u@sha256:" + "e" * 64

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("image", image)),
        sandbox_runtime=_ImageRuntime(),
        patched={"add_run_record": MagicMock()},
    )

    assert store.pin_box_images.call_args.args[1]["run"]["image"] == image
    assert publish.call_args.args[2].box_images == first


_APT_BASE = "skynet-default@sha256:" + "d" * 64


def _apt_stage(staged: repo_staging.StagedRepository) -> Callable[..., tuple[dict, repo_staging.StagedRepository]]:
    """Return a staging step that also gives the payload Skynet's default image (SKY-967).

    Args:
        staged: What staging returns.

    Returns:
        A stand-in for ``stage_repository``.
    """

    def stage(payload: dict, **kwargs: object) -> tuple[dict, repo_staging.StagedRepository]:
        """Stage the repository the way the real step leaves the payload, with the default image.

        Args:
            payload: The run's protected payload.
            **kwargs: Not used.

        Returns:
            The payload and the staged repository.
        """
        payload["target"]["repo"][engine_module.ENVIRONMENT_KEY] = {}
        payload[REPO_SNAPSHOT_KEY] = {}
        payload["_budget_gateway_descriptor"] = {"image": _APT_BASE}
        return payload, staged

    return stage


def _count_setup_model(monkeypatch: pytest.MonkeyPatch, packages: tuple[str, ...]) -> list[Path]:
    """Make the setup model name ``packages`` and record each time it is asked (SKY-967).

    Args:
        monkeypatch: Restores the setup model after the test.
        packages: The Debian packages that the model names.

    Returns:
        The trees the model was asked about, in order.
    """
    asked: list[Path] = []

    def infer(archive: Path, *, ask: Any) -> repo_staging.SetupPlan:
        """Answer as a setup model that names only Debian packages.

        Args:
            archive: The fetched tree.
            ask: Not used.

        Returns:
            A plan with no command and ``packages``.
        """
        asked.append(archive)
        return repo_staging.SetupPlan(None, packages)

    monkeypatch.setattr(repo_staging, "infer_setup_command", infer)
    return asked


@pytest.mark.usefixtures("_non_root_local_images")
def test_the_setup_model_names_packages_that_the_run_builds_into_its_run_image(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no [run] image, setup goes first, its packages are stored, and the apt image is built and pinned (SKY-967).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    asked = _count_setup_model(monkeypatch, ("gcc",))
    staged = dataclasses.replace(_box_staged(tmp_path, ("image", "unused")), box_sources={})
    builder = _LocalBuilder()

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=staged,
        sandbox_runtime=_ImageRuntime(),
        patched={
            "image_builder": lambda settings: builder,
            "add_run_record": MagicMock(),
            "infer_repo_setup": repo_staging.infer_repo_setup,
            "stage_repository": _apt_stage(staged),
        },
    )

    job = store.get_job("repo-hardened")
    assert len(asked) == 1
    assert job["payload"]["target"][repo_staging.APT_PACKAGES_KEY] == ["gcc"]
    assert len(builder.requests) == 1
    assert publish.call_args.args[2].box_sources["run"] == ("apt", repo_staging.apt_dockerfile(_APT_BASE, ("gcc",)))
    assert job["box_images"]["run"]["source"] == "apt"
    assert job["box_images"]["run"]["image"] == _BUILT_IMAGE
    assert publish.call_args.args[2].box_images == job["box_images"]


def test_a_resumed_run_reuses_its_packages_and_pinned_apt_image_without_the_setup_model(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resume reads its stored packages, asks the setup model nothing, and boots from the pinned image (SKY-967).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    asked = _count_setup_model(monkeypatch, ("make",))
    pinned = {"run": {"image": _BUILT_IMAGE, "digest": "sha256:" + "b" * 64, "source": "apt", "input_hash": "h"}}
    staged = dataclasses.replace(_box_staged(tmp_path, ("image", "unused")), box_sources={})
    runtime, builder = _ImageRuntime(), _LocalBuilder()

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=staged,
        sandbox_runtime=runtime,
        seed={"box_images": pinned},
        target={"setup_command": None, repo_staging.APT_PACKAGES_KEY: ["gcc"]},
        patched={
            "image_builder": lambda settings: builder,
            "add_run_record": MagicMock(),
            "infer_repo_setup": repo_staging.infer_repo_setup,
            "stage_repository": _apt_stage(staged),
        },
    )

    assert asked == []
    assert builder.requests == []
    assert runtime.specs == []
    assert store.get_job("repo-hardened")["box_images"] == pinned
    assert publish.call_args.args[2].box_images == pinned
    assert publish.call_args.args[2].box_sources["run"][0] == "apt"


@pytest.mark.parametrize("role", ["run", "metric"])
def test_a_bad_user_dockerfile_stops_the_run_before_the_setup_model(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, role: str
) -> None:
    """A [run] or [metric] dockerfile that this deployment cannot build fails the run before the setup model (SKY-967).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        role: The box whose dockerfile ascent.toml names.
    """
    setup = MagicMock(return_value=None)

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile"), role),
        sandbox_runtime=_ImageRuntime(),
        patched={"image_builder": lambda settings: None, "infer_repo_setup": setup},
    )

    setup.assert_not_called()
    publish.assert_not_called()
    assert store.get_job("repo-hardened")["status"] == "failed"


@pytest.mark.usefixtures("_non_root_local_images")
@pytest.mark.parametrize("role", ["run", "metric"])
def test_a_user_dockerfile_is_built_and_checked_before_the_setup_model(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, role: str
) -> None:
    """With a [run] or [metric] dockerfile, the setup model runs only after the image passed its check (SKY-967).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        role: The box whose dockerfile ascent.toml names.
    """
    builder, runtime = _LocalBuilder(), _ImageRuntime()
    seen_at_setup: list[tuple[int, int]] = []
    setup = MagicMock(
        side_effect=lambda payload, staged, gateway: seen_at_setup.append((len(builder.requests), len(runtime.checks)))
    )

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=_box_staged(tmp_path, ("dockerfile", "box/Dockerfile"), role),
        sandbox_runtime=runtime,
        patched={"image_builder": lambda settings: builder, "add_run_record": MagicMock(), "infer_repo_setup": setup},
    )

    assert seen_at_setup == [(1, 1)]
    assert store.get_job("repo-hardened")["box_images"][role]["source"] == "dockerfile"
    publish.assert_called_once()


@pytest.mark.usefixtures("_non_root_local_images")
def test_a_metric_dockerfile_is_checked_before_the_setup_model_and_the_apt_image_after_it(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With only a [metric] dockerfile, its image is checked first; the generated [run] image waits for setup (SKY-967).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: Pytest temporary folder.
        monkeypatch: Pytest monkeypatch.
    """
    builder, runtime = _LocalBuilder(), _ImageRuntime()
    seen_at_setup: list[tuple[int, int]] = []

    def infer(archive: Path, *, ask: Any) -> repo_staging.SetupPlan:
        """Record the builds and checks so far, then name one Debian package.

        Args:
            archive: The fetched tree.
            ask: Not used.

        Returns:
            A plan with no command and ``gcc``.
        """
        seen_at_setup.append((len(builder.requests), len(runtime.checks)))
        return repo_staging.SetupPlan(None, ("gcc",))

    monkeypatch.setattr(repo_staging, "infer_setup_command", infer)
    staged = _box_staged(tmp_path, ("dockerfile", "box/Dockerfile"), "metric")

    _gateway, publish, _staged = _run_repository_job(
        worker,
        store,
        {},
        staged=staged,
        sandbox_runtime=runtime,
        patched={
            "image_builder": lambda settings: builder,
            "add_run_record": MagicMock(),
            "infer_repo_setup": repo_staging.infer_repo_setup,
            "stage_repository": _apt_stage(staged),
        },
    )

    pinned = store.get_job("repo-hardened")["box_images"]
    assert seen_at_setup == [(1, 1)]
    assert len(builder.requests) == 2
    assert {role: record["source"] for role, record in pinned.items()} == {"metric": "dockerfile", "run": "apt"}
    assert publish.call_args.args[2].box_images == pinned


_MAPS_TOML = (
    b'version = 1\n[run]\nentry = "run.py:main"\n[services.maps]\nurl = "https://mapstools.googleapis.com/mcp"\n'
    b'headers = { Authorization = "Bearer ${GOOGLE_MAPS_KEY}" }\n'
)
_MAPS_SECRET = {"name": "GOOGLE_MAPS_KEY", "credential_ref": "ref-maps", "credential_revision": 1}


@pytest.mark.parametrize(
    ("repo_fields", "secrets", "expected"),
    [
        ({"secret_bindings": {"GOOGLE_MAPS_KEY": "managed"}}, {}, I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE),
        (
            {"secrets": [{**_MAPS_SECRET, "allowed_hosts": []}]},
            {"GOOGLE_MAPS_KEY": "fixture-only"},
            I18nKey.REPO_GATE_SECRET_HOST_UNLISTED,
        ),
        (
            {"secrets": [{**_MAPS_SECRET, "allowed_hosts": ["api.example.com"]}]},
            {"GOOGLE_MAPS_KEY": "fixture-only"},
            I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED,
        ),
    ],
)
def test_the_run_gate_reads_secret_bindings_and_allowed_hosts_before_staging(
    worker: BackgroundWorker,
    store: FakeJobStore,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    repo_fields: dict,
    secrets: dict[str, str],
    expected: I18nKey,
) -> None:
    """The run gate gets the bindings and allowed hosts that staging removes from the payload (E50, E52)."""
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        info = tarfile.TarInfo("ascent.toml")
        info.size = len(_MAPS_TOML)
        packed.addfile(info, io.BytesIO(_MAPS_TOML))
    request = BlackboxRunRequest(
        username="alice",
        recipe="repo",
        scorer={"kind": "python", "metric_code": "def score(candidate, case=None): return 1.0"},
        target={"kind": "repo", "repo": {"repository": "acme/app", "editable_paths": ["src"], **repo_fields}},
        reflection_model_config={"name": "gpt-4o"},
    )
    store.engine = MagicMock()
    store.seed_job(
        "repo-gated",
        payload=request.model_dump(mode="json", by_alias=True),
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("repo-gated")
    gateway = MagicMock()
    gateway.protect_payload.side_effect = lambda payload, **kwargs: payload
    gateway.cost_ceiling_cents.return_value = 100
    staged = MagicMock()
    staged.snapshot.archive = archive
    staged.secrets = secrets

    def stage(payload: dict, **kwargs: object) -> tuple[dict, MagicMock]:
        """Empty the secret list the way the real step does."""
        payload["target"]["repo"]["secrets"] = []
        return payload, staged

    found: list[list[repo_gate.GateFailure]] = []

    def gate(*args: object, **kwargs: object) -> list[repo_gate.GateFailure]:
        """Run the real gate and keep what it found."""
        found.append(repo_gate.check_repository(*args, **kwargs))  # type: ignore[arg-type]
        return found[-1]

    monkeypatch.setattr(repo_gate, "managed_key_host", lambda host: False)
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("core.worker.engine.notify_job_completed"))
        stack.enter_context(patch("core.worker.engine.record_server_event"))
        stack.enter_context(patch("core.worker.engine.validate_blackbox_payload"))
        stack.enter_context(patch("core.worker.engine.payload_uses_token_source", return_value=False))
        stack.enter_context(patch("core.worker.engine.ModelGateway", return_value=gateway))
        stack.enter_context(patch("core.worker.engine.BudgetService"))
        stack.enter_context(patch("core.worker.engine.BudgetRuntime"))
        stack.enter_context(patch("core.worker.engine.bind_protected_sandbox"))
        stack.enter_context(patch("core.worker.engine.protected_image", return_value=None))
        stack.enter_context(
            patch("core.worker.engine.resolve_execution_credentials", side_effect=lambda payload, **kwargs: payload)
        )
        stack.enter_context(patch("core.worker.engine.stage_repository", side_effect=stage))
        stack.enter_context(patch("core.worker.engine.check_repository", side_effect=gate))
        setup = stack.enter_context(patch("core.worker.engine.infer_repo_setup", return_value=None))
        stack.enter_context(patch.object(worker, "_record_repo_commit"))
        stack.enter_context(patch.object(worker, "_close_budget_gateway", return_value=(None, None)))
        worker._process_job("repo-gated", 0)
    [failures] = found
    assert expected in [failure.code for failure in failures]
    setup.assert_not_called()
    assert store._jobs["repo-gated"]["status"] == "failed"


def test_the_run_gate_reads_a_started_run_file_with_no_version(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """The run gate reads the tree with the staging's version rule, so a started run passes it (SKY-690).

    Args:
        worker: The worker under test.
        store: Its job store.
        tmp_path: The folder for the packed tree.
    """
    raw = b"[paths]\neditable = ['src']\n[run]\nentry = 'run.py:main'\n"
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        info = tarfile.TarInfo("ascent.toml")
        info.size = len(raw)
        packed.addfile(info, io.BytesIO(raw))
    request = BlackboxRunRequest(
        username="alice",
        recipe="repo",
        scorer={"kind": "python", "metric_code": "def score(candidate, case=None): return 1.0"},
        target={"kind": "repo", "repo": {"repository": "acme/app", "editable_paths": ["src"]}},
        reflection_model_config={"name": "gpt-4o"},
    )
    store.engine = MagicMock()
    store.seed_job(
        "repo-started",
        payload=request.model_dump(mode="json", by_alias=True),
        payload_overview=_BLACKBOX_OVERVIEW,
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("repo-started")
    gateway = MagicMock()
    gateway.protect_payload.side_effect = lambda payload, **kwargs: payload
    gateway.cost_ceiling_cents.return_value = 100
    staged = MagicMock()
    staged.snapshot.archive = archive
    staged.secrets = {}
    staged.require_version = False

    def stage(payload: dict, **kwargs: object) -> tuple[dict, MagicMock]:
        """Stage the repository the way the real step leaves the payload."""
        payload[REPO_SNAPSHOT_KEY] = {}
        return payload, staged

    found: list[list[repo_gate.GateFailure]] = []

    def gate(*args: object, **kwargs: object) -> list[repo_gate.GateFailure]:
        """Run the real gate and keep what it found."""
        found.append(repo_gate.check_repository(*args, **kwargs))  # type: ignore[arg-type]
        return found[-1]

    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("core.worker.engine.notify_job_completed"))
        stack.enter_context(patch("core.worker.engine.record_server_event"))
        stack.enter_context(patch("core.worker.engine.validate_blackbox_payload"))
        stack.enter_context(patch("core.worker.engine.payload_uses_token_source", return_value=False))
        stack.enter_context(patch("core.worker.engine.ModelGateway", return_value=gateway))
        stack.enter_context(patch("core.worker.engine.BudgetService"))
        stack.enter_context(patch("core.worker.engine.BudgetRuntime"))
        stack.enter_context(patch("core.worker.engine.bind_protected_sandbox"))
        stack.enter_context(patch("core.worker.engine.protected_image", return_value=None))
        stack.enter_context(
            patch("core.worker.engine.resolve_execution_credentials", side_effect=lambda payload, **kwargs: payload)
        )
        stack.enter_context(patch("core.worker.engine.stage_repository", side_effect=stage))
        stack.enter_context(patch("core.worker.engine.check_repository", side_effect=gate))
        # The run stops at the next step: this test covers only the gate.
        setup = stack.enter_context(
            patch("core.worker.engine.infer_repo_setup", side_effect=RuntimeError("past the gate"))
        )
        stack.enter_context(patch.object(worker, "_record_repo_commit"))
        stack.enter_context(patch.object(worker, "_close_budget_gateway", return_value=(None, None)))
        worker._process_job("repo-started", 0)
    assert found == [[]]
    setup.assert_called_once()


@pytest.mark.parametrize(
    ("snapshot", "granted"),
    [
        ({"proposer_hosts": list(PROPOSER_REGISTRY_HOSTS)}, PROPOSER_REGISTRY_HOSTS),
        ({"proposer_hosts": []}, ()),
        ({}, ()),
    ],
)
def test_repository_run_grants_the_staged_proposer_hosts(
    snapshot: dict, granted: tuple[str, ...], worker: BackgroundWorker, store: FakeJobStore
) -> None:
    """The guest's boxes get the hosts staging worked out, and none when it names none (E57)."""
    gateway, _publish, _staged = _run_repository_job(worker, store, snapshot)

    gateway.allow_guest_hosts.assert_called_once_with(granted)


def test_a_gate_refused_run_skips_the_paid_setup(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """A run the repository gate refuses fails before the paid setup step (SKY-395)."""
    failure = repo_gate.GateFailure(
        key="secrets.K",
        place=repo_gate.sandbox_place(False),
        reason="The secret is not available.",
        code=I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE,
    )
    setup = MagicMock(return_value=None)
    _run_repository_job(
        worker,
        store,
        {},
        patched={"check_repository": MagicMock(return_value=[failure]), "infer_repo_setup": setup},
    )

    setup.assert_not_called()
    assert store._jobs["repo-hardened"]["status"] == "failed"


def test_byok_injection_domain_error_before_sandbox(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Record a plain domain error when the BYOK bridge rejects a model."""
    name = "openrouter/anthropic/claude-sonnet-4"
    payload = copy.deepcopy(REAL_RUN_PAYLOAD)
    payload["reflection_model_config"] = {"name": name, "token_source": "byok", "byok_provider": "anthropic"}
    payload["token_source"] = "byok"
    store.engine = MagicMock()
    store.seed_job(
        "byok-inject",
        payload=payload,
        payload_overview={"optimization_type": "blackbox", "username": payload["username"], "token_source": "byok"},
        execution_budget_id="budget",
        execution_budget_generation=0,
    )
    worker.enqueue_job("byok-inject")
    vault = MagicMock()
    vault.resolve_connection.return_value = MagicMock(api_base=None, secret="fixture", params={})
    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.record_server_event"),
        patch("core.worker.engine.validate_blackbox_payload"),
        patch("core.worker.engine.ProviderKeyVault", return_value=vault),
        patch("core.worker.engine.bind_protected_sandbox") as bind,
    ):
        worker._process_job("byok-inject", 0)
    vault.resolve_connection.assert_called_with(payload["username"], "anthropic", name)
    bind.assert_not_called()
    assert store._jobs["byok-inject"]["status"] == "failed"
    assert (
        store._jobs["byok-inject"]["message"]
        == DomainError("billing.byok_model_not_served", status=400, model=name, provider="anthropic").detail
    )


def test_process_job_blackbox_without_budget_requires_vercel(store: FakeJobStore) -> None:
    """A black-box job without a protected budget fails: scoring only runs in the Vercel sandbox.

    Only a worker built with the test escape hatch dispatches a local
    subprocess, so a production worker fails the job at the gate before any
    validation or child process starts.
    """
    worker = BackgroundWorker(job_store=cast(JobStore, store), num_workers=1, poll_interval=1.0)
    store.seed_job("opt-bb", payload=_BLACKBOX_PAYLOAD, payload_overview=_BLACKBOX_OVERVIEW)
    worker.enqueue_job("opt-bb")

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch("core.worker.engine.validate_blackbox_payload") as validate_bb,
    ):
        worker._process_job("opt-bb", 0)

    assert store._jobs["opt-bb"]["status"] == "failed"
    assert "cloud sandbox" in store._jobs["opt-bb"]["message"]
    assert "Vercel" not in store._jobs["opt-bb"]["message"]
    validate_bb.assert_not_called()


def test_process_job_blackbox_validation_failure_marks_job_failed(
    worker: BackgroundWorker,
    store: FakeJobStore,
) -> None:
    """A black-box validation error fails the job before any child process starts."""
    store.seed_job("opt-bb-bad", payload=_BLACKBOX_PAYLOAD, payload_overview=_BLACKBOX_OVERVIEW)
    worker.enqueue_job("opt-bb-bad")

    ctx, proc = make_mp_context(exitcode=0, result_events=[])
    protect_dispatch(store, ctx)

    with (
        patch("core.worker.engine.notify_job_completed"),
        patch(
            "core.worker.engine.validate_blackbox_payload", side_effect=ServiceError("Engine 'nope' is not available")
        ),
    ):
        worker._process_job("opt-bb-bad", 0)

    assert store._jobs["opt-bb-bad"]["status"] == "failed"
    proc.start.assert_not_called()


def test_an_inferred_setup_command_is_stored_on_the_run(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """The run's own payload keeps the inferred command, so its config page shows it."""
    store.seed_job("opt-repo", payload={"target": {"kind": "repo", "repo": {"repository": "acme/app"}}})

    worker._record_setup_command("opt-repo", "uv sync --frozen")

    assert store._jobs["opt-repo"]["payload"]["target"] == {
        "kind": "repo",
        "repo": {"repository": "acme/app"},
        "setup_command": "uv sync --frozen",
    }


def test_the_pinned_commit_is_stored_on_the_run(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """A run submitted on a branch keeps the commit staging pinned it to."""
    store.seed_job("opt-repo", payload={"target": {"kind": "repo", "repo": {"repository": "acme/app"}}})

    worker._record_repo_commit("opt-repo", "a" * 40)

    assert store._jobs["opt-repo"]["payload"]["target"]["repo"] == {"repository": "acme/app", "commit": "a" * 40}


def test_checkpoints_taken_after_the_environment_is_recorded_stay_resumable(
    worker: BackgroundWorker, store: FakeJobStore, tmp_path: Path
) -> None:
    """Hand back the stored payload, so checkpoints hash what resume validates against."""
    staged = {
        "strategy": {"mode": "single", "engine": "gepa"},
        "target": {"kind": "repo", "repo": {"repository": "acme/app", "commit": "a" * 40}},
    }
    store.seed_job("opt-repo", payload=copy.deepcopy(staged))
    data = _checkpoint(tmp_path)

    recorded = worker._record_repo_environment("opt-repo", {"services": []})

    stored = store._jobs["opt-repo"]["payload"]
    assert recorded == stored
    assert stored["target"]["repo"]["environment"] == {"services": []}
    validate_checkpoint(data, checkpoint_manifest(data, dict(recorded), "fixture-v1"), stored, "fixture-v1")
    with pytest.raises(CheckpointCompatibilityError, match="configuration_sha256"):
        validate_checkpoint(data, checkpoint_manifest(data, staged, "fixture-v1"), stored, "fixture-v1")


def test_a_payload_without_a_repository_records_no_environment(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Leave a payload without a repository untouched and report nothing to sync."""
    store.seed_job("opt-plain", payload={"optimizer_name": "GEPA"})

    assert worker._record_repo_environment("opt-plain", {"services": []}) is None
    assert store._jobs["opt-plain"]["payload"] == {"optimizer_name": "GEPA"}


def test_a_store_without_an_engine_runs_no_hardening_job(worker: BackgroundWorker) -> None:
    """Skip the hardening poll when the job store has no SQL engine."""
    with patch.object(engine_module, "process_next_hardening_job") as process:
        assert worker._run_hardening_job(0) is False
    process.assert_not_called()


def test_the_idle_worker_runs_a_hardening_job_with_its_pod_lease(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Pass the engine, pod name and lease to the hardening pass, and record liveness at start and on each renewal."""
    store.engine = MagicMock()  # type: ignore[attr-defined]
    with (
        patch.object(engine_module, "process_next_hardening_job", return_value=True) as process,
        patch.object(worker, "_touch_activity") as touch,
    ):
        assert worker._run_hardening_job(0) is True
        touch.assert_called_once_with(0)
        process.call_args.kwargs["on_renew"]()
        assert touch.call_count == 2
        touch.assert_called_with(0)
    process.assert_called_once()
    assert process.call_args.args == (store.engine,)  # type: ignore[attr-defined]
    assert process.call_args.kwargs["pod"] == worker._pod_name
    assert process.call_args.kwargs["lease_seconds"] == worker._lease_seconds


def test_a_failing_hardening_pass_does_not_stop_the_worker(worker: BackgroundWorker, store: FakeJobStore) -> None:
    """Report no job when the hardening pass raises, so the loop keeps polling."""
    store.engine = MagicMock()  # type: ignore[attr-defined]
    with patch.object(engine_module, "process_next_hardening_job", side_effect=RuntimeError("boom")):
        assert worker._run_hardening_job(0) is False
