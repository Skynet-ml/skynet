"""Background worker for optimization jobs.

Threaded worker that claims pending jobs from a shared job store and processes
them with configurable concurrency. Multi-pod safety is delegated to the store:
:meth:`JobStore.claim_next_job` performs an atomic claim (Postgres uses
``SELECT ... FOR UPDATE SKIP LOCKED``) so two pods running side by side cannot
race on the same row.
"""

from __future__ import annotations

import contextlib
import json
import logging
import multiprocessing as mp
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from .. import run_log
from ..api.errors import DomainError, domain_service_error
from ..billing import (
    OpenRouterKeyProvisioner,
    ProviderKeyVault,
    StripeBillingService,
    inject_byok_connections,
    inject_provisioned_openrouter_key,
    payload_uses_token_source,
)
from ..billing.budgets import BudgetService
from ..billing.byok_bridge import provider_slug_for_model
from ..billing.byok_vault import byok_provider_for_litellm
from ..billing.data_policy import data_policy_for
from ..billing.model_gateway import ModelGateway, SandboxControl
from ..billing.protected_credentials import (
    ProtectedCredentialVault,
    has_exposed_execution_credentials,
    repo_secret_allowed_hosts,
    resolve_execution_credentials,
)
from ..billing.protected_execution import bind_protected_sandbox, protected_image
from ..billing.runtime import BudgetRuntime, UsagePendingError
from ..billing.signals import STOP_CAUSE
from ..billing.vercel_usage import PACKAGE_REGISTRY_HOSTS
from ..config import settings
from ..constants import (
    OPTIMIZATION_TYPE_BLACKBOX,
    PAYLOAD_OVERVIEW_MODEL_NAME,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_OPTIMIZER_NAME,
    PAYLOAD_OVERVIEW_TOKEN_SOURCE,
    PAYLOAD_OVERVIEW_USERNAME,
    TOKEN_SOURCE_BYOK,
    TOKEN_SOURCE_MANAGED,
    WORKER_RESTART_CAUSE,
)
from ..exceptions import INFRASTRUCTURE_INTERRUPTION, InfrastructureInterruptionError
from ..i18n import CANCELLATION_REASON, SAMPLE_DATASETS
from ..models import BlackboxRunRequest, ModelConfig, OptimizationStatus
from ..models.blackbox import (
    BLACKBOX_HARNESS_LOCAL_CLI,
    BLACKBOX_LOCAL_HARNESSES,
    BLACKBOX_TARGET_REPO,
    BOX_LOGIN_RETIRED,
    CLAUDE_CODE_LOCAL_ONLY,
    LOCAL_CLI_LOCAL_ONLY,
    STORED_PAYLOAD_CONTEXT,
    TARGET_RETIRED,
)
from ..models.results import TerminalOutcome, result_scores
from ..notifications import notify_job_completed
from ..notifications.run_watcher import RunNotificationWatcher
from ..sandbox.image_build import ImageBuildCancelledError
from ..sandbox.image_registry import image_registry
from ..sandbox.sweep import (
    remove_idle_sandbox_networks,
    remove_orphan_container_sandboxes,
    remove_orphan_docker_sandboxes,
    stop_job_sandboxes,
)
from ..service_gateway.embedding_pipeline import embed_finished_job
from ..service_gateway.optimization.blackbox import sandbox_log
from ..service_gateway.optimization.blackbox.loop_tools import runs_harness_step
from ..service_gateway.optimization.blackbox.repo_tree import REPO_SNAPSHOT_KEY
from ..service_gateway.optimization.blackbox.service import has_loop_route, validate_blackbox_payload
from ..service_gateway.optimization.trajectory import GEPA_STATE_FILENAME
from ..storage import JobStore
from ..storage.artifacts import make_storable
from ..storage.models import JobModel
from ..telemetry import record_server_event
from ..telemetry.run_outcome import completed_properties, failed_properties
from .artifact_job import run_next_artifact_job, stop_artifact_jobs, sweep_lost_artifact_jobs
from .budget_probe import (
    STOP_REASON_BUDGET_REACHED,
    budget_pace,
    calls_per_iteration,
    done_calls_from_progress,
    pace_metrics,
    planned_calls_from_progress,
)
from .checkpoint_compat import (
    checkpoint_manifest,
    evaluated_incumbent_from_progress,
    supports_checkpoint,
    validate_checkpoint,
)
from .constants import (
    EVENT_ERROR,
    EVENT_HEARTBEAT,
    EVENT_LOG,
    EVENT_PROGRESS,
    EVENT_RESULT,
    EVENT_TERMINAL,
)
from .hardening_runner import process_next_hardening_job
from .log_handler import route_sandbox_logs
from .loop_host import LOOP_HOST_KEY, run_loop_job
from .memory_guard import memory_usage_fraction
from .repo_gate import RepoGateError, check_repository, sandbox_place
from .repo_staging import (
    APT_PACKAGES_KEY,
    ENVIRONMENT_KEY,
    StagedRepository,
    add_run_record,
    bind_repo_scorer,
    harness_step_engine_names,
    image_builder,
    infer_repo_setup,
    is_repo_payload,
    prepare_apt_image,
    prepare_box_images,
    publish_improvement,
    stage_repository,
    with_apt_image,
)
from .step_recovery import park_run, still_owns_run
from .unified_aliases import alias_blackbox_metric_model

logger = logging.getLogger(__name__)

# Continues the 7421370000xx advisory-lock series (issuing_float uses ...06).
_SANDBOX_SWEEP_LOCK_KEY = 742137000007
_SANDBOX_SWEEP_INTERVAL_SECONDS = 300.0
# Each slot runs one artifact job at a time; a job mostly waits on its box.
ARTIFACT_JOB_SLOTS = 4
# Paused is included: pause kills the child like a cancel does, and resume
# resets the row to pending and starts new boxes, so no paused box is reused.
_SANDBOX_SWEEP_STATUSES = frozenset(
    {
        OptimizationStatus.success,
        OptimizationStatus.failed,
        OptimizationStatus.cancelled,
        OptimizationStatus.stopped,
        OptimizationStatus.paused,
    }
)


def _gepa_state_base(base: Path) -> Path:
    """Return where the run keeps ``gepa_state.bin`` under its worker-owned dir.

    Args:
        base: The worker-owned base directory.

    Returns:
        The ``gepa`` subdir the black-box engine writes its state to.
    """
    return base / "gepa"


class CancellationError(Exception):
    """Raised inside a job thread when the job is cancelled by the user."""


class OptimizerProcessError(RuntimeError):
    """Re-raise an optimizer-process failure in the worker, keeping its class name.

    Args:
        message: The child's error text, shown to the user as the job message.
        remote_error_class: The child exception's class name, for telemetry.
    """

    def __init__(self, message: str, remote_error_class: str | None = None) -> None:
        """Store the child's message and exception class name.

        Args:
            message: The child's error text.
            remote_error_class: The child exception's class name, if known.
        """
        super().__init__(message)
        self.remote_error_class = remote_error_class


class JobStalledError(InfrastructureInterruptionError):
    """Identify a bounded supervisor stall as a temporary infrastructure interruption."""


class WorkerShutdownError(InfrastructureInterruptionError):
    """Identify a worker shutdown that interrupted an already-running job."""


def _connector_notice(optimization_id: str, event: str, message: str, fields: dict[str, Any]) -> None:
    """Write one model-gateway connector notice into the run's own log (SKY-1236).

    Args:
        optimization_id: The run the notice belongs to.
        event: Stable event name, such as ``connector.approval_required``.
        message: English text for the user.
        fields: Token-free details, such as the reconnect URL.
    """
    sandbox_log.stream_logger.warning(
        "%s",
        message,
        extra=run_log.event_extra(source="host", event=event, fields=fields, sandbox_owner=optimization_id),
    )


def _raise_if_cancelled(cancel_event: threading.Event | None, optimization_id: str) -> None:
    """Raise ``CancellationError`` when the caller's cancel flag is set; ``None`` is treated as not cancelled.

    Args:
        cancel_event: The cooperative cancel flag (``None`` skips the check).
        optimization_id: ID embedded in the raised error message.

    Raises:
        CancellationError: When ``cancel_event`` is set.
    """
    if cancel_event and cancel_event.is_set():
        raise CancellationError(f"Optimization {optimization_id} cancelled by user")


def _reflection_api_bases(
    engine: Any, username: str, model: ModelConfig | None, token_source: str, novelty: bool
) -> dict[str, str | None]:
    """Resolve the saved reflection endpoint for novelty validation.

    Args:
        engine: The job store database engine, if available.
        username: The owner of the provider connection.
        model: The reflection model settings; ``None`` when the user's own CLI answers.
        token_source: The run's default token source.
        novelty: Whether novelty is enabled.

    Returns:
        The verified provider endpoint, if one is needed and available.
    """
    if engine is None or model is None or not novelty or (model.token_source or token_source) != TOKEN_SOURCE_BYOK:
        return {}
    prefix = provider_slug_for_model(model.name)
    provider = model.byok_provider or (byok_provider_for_litellm(prefix) if prefix else "")
    if not provider:
        return {}
    # The key must serve this model (SKY-960), so its endpoint is the one the run uses.
    connection = ProviderKeyVault(engine=engine).resolve_connection(
        username, provider, model.normalized_identifier(), verified_only=True
    )
    return {provider: connection.api_base} if connection is not None else {}


class _PollGate:
    """Let one idle thread of a pool poll the database for all of them.

    An empty queue then costs one claim in each interval, not one for each
    thread. The claim itself runs outside the gate, so a slow one does not
    hold up the next poll.
    """

    def __init__(self, interval: float) -> None:
        """Start open, so the first poll runs at once.

        Args:
            interval: Seconds between two polls while nothing opens the gate.
        """
        self._interval = interval
        self._turn = threading.Condition()
        self._next_poll = 0.0

    def wait(self, stopped: Callable[[], bool]) -> bool:
        """Block until this thread may poll or the worker stops.

        Args:
            stopped: Whether the worker stopped.

        Returns:
            ``True`` when this thread must poll now, ``False`` on a stop.
        """
        with self._turn:
            while not stopped():
                now = time.monotonic()
                if now >= self._next_poll:
                    self._next_poll = now + self._interval
                    return True
                self._turn.wait(self._next_poll - now)
        return False

    def open(self) -> None:
        """Make the next poll due now and wake the waiting threads."""
        with self._turn:
            self._next_poll = 0.0
            self._turn.notify_all()


class BackgroundWorker:
    """Multi-threaded worker that polls a job store and runs optimization jobs.

    Each worker thread calls ``_worker_loop``, which polls ``_pending_jobs`` and
    dispatches work to ``_process_job``.  Jobs run inside a spawned child process
    that drives the managed sandbox; events
    (progress, logs, result, error) are streamed back through a ``mp.Queue``
    and persisted by ``_drain_subprocess_events``.  Cancellation is cooperative:
    each job has a ``threading.Event``; ``_raise_if_cancelled`` polls it between
    subprocess join timeouts so the child can be terminated promptly on request.
    """

    def __init__(
        self,
        job_store: JobStore,
        num_workers: int = 2,
        poll_interval: float = 2.0,
        pod_name: str | None = None,
        lease_seconds: float = 60.0,
    ) -> None:
        """Initialize the worker with a job store and concurrency settings.

        Args:
            job_store: Backend used to load and persist job state.
            num_workers: Number of worker threads to spawn on ``start``.
            poll_interval: Seconds between two empty-queue checks of one idle
                thread. Two or more threads share one check in each half of it.
            pod_name: Identifier written to ``jobs.claimed_by`` so claim
                ownership survives a process restart and is observable across
                the fleet. Defaults to ``$POD_NAME`` (set via the Kubernetes
                downward API in the Helm chart) or, failing that, the
                hostname.
            lease_seconds: Initial lease window granted by ``claim_next_job``.
                While a run's child process lives, ``_watch_run`` renews it
                after each sixth of the window; should comfortably exceed
                ``cancel_poll_interval × 6``.
        """
        self._job_store = job_store
        self._num_workers = num_workers
        self._poll_interval = poll_interval
        # Half the interval keeps the pickup as fast as separate polls. One
        # thread alone must not poll more often than the interval.
        self._run_gate = _PollGate(poll_interval / max(1, min(num_workers, 2)))
        self._artifact_gate = _PollGate(poll_interval / min(ARTIFACT_JOB_SLOTS, 2))
        self._running = False
        self._threads: list[threading.Thread] = []
        self._pod_name = pod_name or os.environ.get("POD_NAME") or socket.gethostname()
        self._lease_seconds = max(float(lease_seconds), 5.0)

        # In-memory queue is retained as a backwards-compat seam: tests and
        # any legacy single-pod callers can still call ``enqueue_job`` directly
        # and the worker loop will drain that list before falling back to the
        # shared ``claim_next_job`` queue.
        self._pending_jobs: list[str] = []
        self._processing_jobs: set[str] = set()
        self._claimed_jobs: set[str] = set()
        self._cancel_events: dict[str, threading.Event] = {}
        # (worker id, run id) for each run that its worker parked and has not yet marked done.
        self._parked_jobs: set[tuple[int, str]] = set()
        self._queue_lock = threading.Lock()
        poll_raw = str(settings.cancel_poll_interval)
        try:
            self._cancel_poll_interval = max(float(poll_raw), 0.05)
        except ValueError:
            logger.warning("Invalid CANCEL_POLL_INTERVAL=%r; using 1.0", poll_raw)
            self._cancel_poll_interval = 1.0

        self._last_activity: dict[int, float] = {}
        self._activity_lock = threading.Lock()
        # Worker id -> (run id, wall time) of the last lease renewal that succeeded.
        self._lease_renewals: dict[int, tuple[str, float]] = {}
        self._sweep_stop = threading.Event()
        # Background box stops that still run after their jobs ended.
        self._sandbox_stops: set[threading.Thread] = set()
        # Per-thread current job for lease heartbeats.
        self._thread_current_job: dict[int, str] = {}
        # Rate-limits the memory-pressure deferral warning across all threads.
        self._admission_last_log = 0.0

    def enqueue_job(self, optimization_id: str) -> None:
        """Register a cancel event for ``optimization_id`` and pre-stage it locally.

        With the DB-backed claim queue, the canonical hand-off is the row's
        ``status='pending'`` flag, which any pod can claim on its next poll
        tick. The local in-memory queue is kept only so tests and legacy
        single-pod callers continue to work — the worker loop drains it
        before falling back to ``claim_next_job``.

        Args:
            optimization_id: ID of the job to register.
        """
        with self._queue_lock:
            self._cancel_events.setdefault(optimization_id, threading.Event())
            if optimization_id not in self._pending_jobs and optimization_id not in self._processing_jobs:
                self._pending_jobs.append(optimization_id)
                logger.info("Optimization %s enqueued (local hint)", optimization_id)
        self._run_gate.open()

    def submit_job(
        self,
        optimization_id: str,
        payload: BlackboxRunRequest,
        payload_dump: dict[str, Any] | None = None,
    ) -> None:
        """Persist payload to the job store; rely on DB claim for pickup.

        Writes the payload onto the existing ``pending`` row and registers a
        cancel event; the next worker tick (on this pod or a peer) picks the
        job up via :meth:`JobStore.claim_next_job`. Latency-to-pickup is
        bounded by the worker poll interval.

        Args:
            optimization_id: ID of the job being submitted.
            payload: Pydantic model whose ``model_dump`` is stored on the job.
            payload_dump: Optional pre-built ``model_dump(mode="json",
                by_alias=True)`` of ``payload``. The submit routers already
                serialize it for the storage-quota gate; passing it here
                avoids a second full copy of the dataset per request.
        """
        if payload_dump is None:
            payload_dump = payload.model_dump(mode="json", by_alias=True)
        self._job_store.update_job(
            optimization_id,
            payload=payload_dump,
            code_version=settings.code_version,
        )
        with self._queue_lock:
            self._cancel_events[optimization_id] = threading.Event()
        logger.info("Optimization %s submitted (awaiting claim)", optimization_id)

    def _claim_job_from_store(self) -> str | None:
        """Try to claim a pending job from the shared store.

        Returns:
            The claimed optimization ID, or ``None`` when no work is available.
        """
        try:
            record = self._job_store.claim_next_job(self._pod_name, self._lease_seconds)
        except AttributeError:
            # Older JobStore implementation without claim support — fall back
            # to legacy in-memory only behaviour.
            return None
        except Exception:
            logger.exception("claim_next_job raised; backing off")
            return None
        if record is None:
            return None
        optimization_id = record.get("optimization_id") if isinstance(record, dict) else None
        if not optimization_id:
            return None
        with self._queue_lock:
            self._cancel_events.setdefault(optimization_id, threading.Event())
            self._processing_jobs.add(optimization_id)
            self._claimed_jobs.add(optimization_id)
        return optimization_id

    def _update_owned_job(self, optimization_id: str, generation: int | None, **fields: Any) -> None:
        """Advance an active job only while this worker owns its publication generation.

        Args:
            optimization_id: Claimed job identity.
            generation: Generation captured at claim time.
            **fields: Status and timing fields to update.

        Raises:
            CancellationError: When cancellation or another owner has already won.
        """
        cas = getattr(self._job_store, "update_job_if_status", None)
        if generation is not None and callable(cas):
            if not cas(optimization_id, ("pending", "validating", "running"), expected_generation=generation, **fields):
                raise CancellationError("The execution generation is no longer active.")
        else:
            self._job_store.update_job(optimization_id, **fields)

    def _persisted_status(self, optimization_id: str) -> str | None:
        """Read a job's stored status without materializing its payload or result.

        Prefers the store's skinny status projection; store doubles without it
        fall back to the full row read.

        Args:
            optimization_id: ID of the job to read.

        Returns:
            The persisted status string, or ``None`` when the row has none.

        Raises:
            KeyError: When the job no longer exists.
        """
        read_statuses = getattr(self._job_store, "get_jobs_status_by_ids", None)
        if callable(read_statuses):
            return read_statuses([optimization_id])[optimization_id]
        return self._job_store.get_job(optimization_id).get("status")

    def _raise_if_interrupted(
        self,
        cancel_event: threading.Event | None,
        optimization_id: str,
    ) -> None:
        """Distinguish user cancellation from shutdown of active worker execution.

        Args:
            cancel_event: Cooperative flag shared with cancellation and worker stop.
            optimization_id: Existing run identity.

        Raises:
            WorkerShutdownError: When worker shutdown interrupts an active job.
            CancellationError: When the user or another owner ended the run.
        """
        if cancel_event is None or not cancel_event.is_set():
            return
        status = None
        with contextlib.suppress(Exception):
            status = self._persisted_status(optimization_id)
        if not self._running and status in {"pending", "validating", "running"}:
            raise WorkerShutdownError("Optimization was interrupted by worker shutdown.")
        _raise_if_cancelled(cancel_event, optimization_id)

    def _get_next_job(self) -> str | None:
        """Return the next claimable job, picking up through the atomic claim.

        ``_pending_jobs`` is only a low-latency *hint* that work may exist
        (populated by the in-process ``enqueue_job`` path and the startup
        recovery backfill). It must never be the pickup itself: popping a hinted
        id and returning it directly skips the DB claim, so a second worker
        thread can re-claim the same still-``pending`` row via
        :meth:`JobStore.claim_next_job` and spawn the job twice — the boot-race
        double-spawn that hit any job left pending across a restart. When the
        store supports atomic claims we drain the hint only to skip the idle
        sleep and then pick up through ``claim_next_job`` (which owns the row
        exclusively via ``FOR UPDATE SKIP LOCKED``). A claim-less legacy/test
        store has no such path, so there we honour the hinted id directly —
        single-pod, no race.

        Returns:
            The optimization ID to process next, or ``None`` when idle.
        """
        if self._defer_for_memory_pressure():
            return None
        with self._queue_lock:
            hinted = self._pending_jobs.pop(0) if self._pending_jobs else None
        if hinted is not None and not hasattr(self._job_store, "claim_next_job"):
            with self._queue_lock:
                self._processing_jobs.add(hinted)
            return hinted
        return self._claim_job_from_store()

    def _defer_for_memory_pressure(self) -> bool:
        """Report whether claiming a new job should wait for memory headroom.

        Running jobs are never touched — this only keeps an idle worker thread
        from adding one more forked child to a pod already near its cgroup
        limit. The row waits in the shared queue for this pod (or a peer) to
        free up, instead of the whole container being OOM-killed mid-run.

        Returns:
            True when container memory usage exceeds the admission threshold.
        """
        threshold = settings.job_admission_max_memory_fraction
        if threshold <= 0:
            return False
        usage = memory_usage_fraction()
        if usage is None or usage < threshold:
            return False
        now = time.monotonic()
        with self._activity_lock:
            should_log = now - self._admission_last_log >= 60.0
            if should_log:
                self._admission_last_log = now
        if should_log:
            logger.warning(
                "Deferring job claim: container memory at %.0f%% of limit (threshold %.0f%%)",
                usage * 100,
                threshold * 100,
            )
        return True

    def _mark_job_done(self, optimization_id: str, worker_id: int | None = None) -> None:
        """Release the claim and clean up per-job worker state.

        Args:
            optimization_id: ID of the job that just finished.
            worker_id: The worker thread that processed the job, when known.
                When ``None``, the run counts as parked if any pair in
                ``_parked_jobs`` has this run id, so a caller with no worker
                id still honors a park.
        """
        was_claimed = False
        with self._queue_lock:
            if worker_id is None:
                parked = next((pair for pair in self._parked_jobs if pair[1] == optimization_id), None)
            else:
                parked = (worker_id, optimization_id)
            if parked is not None and parked in self._parked_jobs:
                # park_job already freed this worker's claim; the maps and the lease may belong to a later claim.
                self._parked_jobs.discard(parked)
                return
            self._processing_jobs.discard(optimization_id)
            self._cancel_events.pop(optimization_id, None)
            if optimization_id in self._claimed_jobs:
                self._claimed_jobs.discard(optimization_id)
                was_claimed = True
        if was_claimed:
            try:
                self._job_store.release_job(optimization_id, self._pod_name)
            except AttributeError:
                pass
            except Exception:
                logger.exception("release_job failed for %s", optimization_id)

    def park_job(self, worker_id: int, optimization_id: str, generation: int, wake_at: datetime) -> bool:
        """Put a waiting run in the wait state and free this worker's claim on it.

        The worker ``worker_id`` must be processing the run now. Its later
        ``_mark_job_done`` for the run then does nothing.

        A user can cancel a waiting run. The cancel clears ``wake_at`` and
        frees the run's unstarted budget holds (SKY-800).

        Args:
            worker_id: The worker thread that processes the run.
            optimization_id: The run that waits.
            generation: The execution generation this worker owns.
            wake_at: When the orphan sweep makes the run claimable again.

        Returns:
            ``True`` when the run left this worker, so the worker must stop
            work on it. That is a park that succeeds, and also a park that
            raises when this worker no longer owns the run or cannot read
            whether it does; it logs the error. It is also a park that fails
            while a later claim of the run on this pod holds the run; that
            claim keeps the maps and the lease. ``False`` when the worker
            does not process the run, when this worker already parked the
            run, or when another owner changed the run first; the worker
            state then comes back. If the worker finished the run during a
            failed park, the claim is released and no state comes back.

        Raises:
            Exception: The park's error, when the park raises and the run is
                still validating or running at ``generation``. The worker
                state then comes back.
        """
        pair = (worker_id, optimization_id)
        # The maps change before the park, so a thread that claims the woken run
        # adds it to the maps only after this pop. The activity lock keeps the
        # worker from finishing the run between the check and the pair.
        with self._queue_lock, self._activity_lock:
            # A second park of a parked run would fail and its undo would drop the pair.
            if self._thread_current_job.get(worker_id) != optimization_id or pair in self._parked_jobs:
                return False
            was_claimed = optimization_id in self._claimed_jobs
            was_processing = optimization_id in self._processing_jobs
            cancel = self._cancel_events.pop(optimization_id, None)
            # The run has no lease after the park: a heartbeat would find no claim and cancel the job as stolen.
            self._claimed_jobs.discard(optimization_id)
            self._processing_jobs.discard(optimization_id)
            self._parked_jobs.add(pair)
        parked = False
        try:
            # No lock is held here: a slow database must not block the other workers and their leases.
            # If the worker finishes the run now, its _mark_job_done takes the pair and does nothing:
            # the maps are already clear, and a park that succeeds clears the lease itself.
            parked = park_run(self._job_store.engine, optimization_id, expected_generation=generation, wake_at=wake_at)
        except Exception:
            # A park can commit and raise, and the run can then wake and be claimed again before
            # this read. Only a run still at this worker's generation gets its state back; in any
            # other case a restore would let this thread's _mark_job_done release a later claim's
            # lease. The pair stays, and a lease of this generation that nobody renews expires.
            try:
                owns: bool | None = still_owns_run(self._job_store.engine, optimization_id, generation)
            except Exception:
                logger.exception(
                    "park_run raised for %s and the ownership read failed; the run leaves this worker",
                    optimization_id,
                )
                owns = None
            if owns:
                raise
            parked = True
            if owns is False:
                logger.exception("park_run raised for %s and this worker no longer owns the run", optimization_id)
        finally:
            if not parked:
                parked = self._undo_park(pair, was_claimed=was_claimed, was_processing=was_processing, cancel=cancel)
        return parked

    def _undo_park(
        self, pair: tuple[int, str], *, was_claimed: bool, was_processing: bool, cancel: threading.Event | None
    ) -> bool:
        """Give a run that did not park its worker state back.

        If the worker finished the run during the park, its ``_mark_job_done``
        took the pair and skipped the release. The run is not parked, so this
        method then releases the claim in its place, and restores no state.

        If another claim of the run on this pod happened during the park, that
        claim owns the maps and the lease. This method then restores and
        releases nothing, and keeps the pair, so the old worker's
        ``_mark_job_done`` does nothing.

        Args:
            pair: The (worker id, run id) that ``park_job`` recorded.
            was_claimed: Whether this pod held the claim before the park.
            was_processing: Whether the run was in the processing set before the park.
            cancel: The run's cancel event before the park.

        Returns:
            ``True`` when a later claim holds the run, so the run left this worker.
        """
        optimization_id = pair[1]
        with self._queue_lock:
            finished = pair not in self._parked_jobs
            # park_job removed the run from the claims, so a claim here is a later one. release_job
            # matches only the pod, so a restore and a release would take that claim's lease.
            if optimization_id in self._claimed_jobs:
                return True
            self._parked_jobs.discard(pair)
            if not finished:
                if was_claimed:
                    self._claimed_jobs.add(optimization_id)
                if was_processing:
                    self._processing_jobs.add(optimization_id)
                # A claim made during the unlocked park owns the newer event; keep it so a cancel reaches that worker.
                if cancel is not None:
                    restored = self._cancel_events.setdefault(optimization_id, cancel)
                    # stop() clears _running before it sets the events under this lock, so a stop
                    # during the park either sets the restored event itself or leaves _running False.
                    # A user cancel in that window finds no event; the heartbeat's store poll
                    # (_raise_if_store_cancelled) still stops the run.
                    if not self._running:
                        restored.set()
        if finished and was_claimed:
            try:
                self._job_store.release_job(optimization_id, self._pod_name)
            except Exception:
                logger.exception("release_job failed for %s", optimization_id)
        return False

    def _worker_loop(self, worker_id: int) -> None:
        """Poll for jobs and process them until stopped.

        Args:
            worker_id: Index identifying this thread for logging.
        """
        logger.info("Worker %d started (pod=%s)", worker_id, self._pod_name)

        # Top-level guard: a fatal exception inside the loop must not let
        # the worker thread die silently — health checks would still report
        # the thread alive while no jobs got picked up.
        try:
            self._touch_activity(worker_id)
            last_beat = time.monotonic()
            while self._run_gate.wait(lambda: not self._running):
                optimization_id = self._get_next_job()

                if optimization_id is None:
                    if self._run_hardening_job(worker_id):
                        self._run_gate.open()
                        last_beat = time.monotonic()
                    # Heartbeat every ~5 min so observability dashboards
                    # can distinguish "idle but alive" from "stuck".
                    elif time.monotonic() - last_beat >= 150 * self._poll_interval:
                        logger.info("Worker %d heartbeat, idle", worker_id)
                        self._touch_activity(worker_id)
                        last_beat = time.monotonic()
                    continue

                # More runs can wait behind this one.
                self._run_gate.open()
                with self._activity_lock:
                    self._thread_current_job[worker_id] = optimization_id
                self._touch_activity(worker_id)
                try:
                    with route_sandbox_logs(optimization_id, self._job_store):
                        self._process_job(optimization_id, worker_id)
                except Exception:  # isolation boundary: one bad job must not kill the worker thread
                    logger.exception("Worker %d failed processing job %s", worker_id, optimization_id)
                finally:
                    with self._activity_lock:
                        self._thread_current_job.pop(worker_id, None)
                    self._mark_job_done(optimization_id, worker_id)
                    self._run_gate.open()
                    last_beat = time.monotonic()
        except Exception:
            logger.exception("Worker %d died unexpectedly", worker_id)

        logger.info("Worker %d stopped", worker_id)

    def _run_hardening_job(self, worker_id: int) -> bool:
        """Claim and advance one queued metric-hardening job when no run waits (SKY-369).

        Args:
            worker_id: Index of the worker thread, for logging.

        Returns:
            Whether a hardening job was claimed.
        """
        engine = getattr(self._job_store, "engine", None)
        if engine is None:
            return False
        try:
            ran = process_next_hardening_job(
                engine,
                pod=self._pod_name,
                lease_seconds=self._lease_seconds,
                local_mode=settings.local_mode,
                settings=settings,
                on_claim=self._run_gate.open,
                on_renew=lambda: self._touch_activity(worker_id),
            )
        except Exception:  # isolation boundary: a hardening failure must not kill the worker thread
            logger.exception("Worker %d failed a hardening job pass", worker_id)
            return False
        if ran:
            self._touch_activity(worker_id)
        return ran

    def _process_job(self, optimization_id: str, worker_id: int) -> None:
        """Run one optimization job to completion, handling all error and cancel paths.

        Loads the payload from the job store, validates its schema, dispatches it
        through the selected execution boundary, and drains the event queue until
        the child exits. The ``BaseException`` handler at the bottom covers cancellation,
        shutdown signals (``SystemExit``/``KeyboardInterrupt``), and ordinary errors —
        each path writes the correct terminal status and fires a notification.
        Shutdown signals are re-raised after cleanup so the process can exit;
        every other exception is translated into a ``failed``/``cancelled``
        terminal status instead of propagating.

        Args:
            optimization_id: ID of the job to process.
            worker_id: Index of the calling worker thread (for activity tracking).

        Raises:
            SystemExit: Propagated after status is written, to allow shutdown.
            KeyboardInterrupt: Propagated after status is written.
        """
        logger.info("Processing job %s", optimization_id)

        overview: dict[str, Any] = {}  # pre-init so BaseException handler has a defined value even if early error
        execution_generation: int | None = None
        execution_budget_snapshot: dict[str, Any] | None = None
        run_gateway: ModelGateway | None = None
        result_dict: dict[str, Any] | None = None
        # Where the run was when it failed, read by run_failed telemetry.
        run_phase = "preflight"

        with self._queue_lock:
            cancel_event = self._cancel_events.get(optimization_id)

        try:
            self._raise_if_interrupted(cancel_event, optimization_id)

            job_data = self._job_store.get_job(optimization_id)
            execution_generation = job_data.get("execution_generation")
            payload_dict = job_data.get("payload")

            if not payload_dict:
                raise ValueError(f"Optimization {optimization_id} has no payload")

            overview = job_data.get("payload_overview", {})
            if isinstance(overview, str):
                try:
                    overview = json.loads(overview)
                except (json.JSONDecodeError, TypeError):
                    overview = {}
            if not isinstance(overview, dict):
                overview = {}
            optimization_type = overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE, OPTIMIZATION_TYPE_BLACKBOX)

            if optimization_type != OPTIMIZATION_TYPE_BLACKBOX:
                raise ValueError(f"Optimization type {optimization_type!r} is no longer supported.")
            execution_payload = BlackboxRunRequest.model_validate(payload_dict, context=STORED_PAYLOAD_CONTEXT)
            # A stored text or agent run loads for its history, but it never runs again (SKY-834).
            if execution_payload.target.kind != BLACKBOX_TARGET_REPO:
                raise ValueError(TARGET_RETIRED)
            # A stored payload skips the Mac app check (the guest preflight needs that),
            # so an old cloud Claude Code run is refused here before any box starts (SKY-1218).
            proposer = execution_payload.proposer
            if proposer.harness in BLACKBOX_LOCAL_HARNESSES and not settings.local_mode:
                raise ValueError(
                    LOCAL_CLI_LOCAL_ONLY if proposer.harness == BLACKBOX_HARNESS_LOCAL_CLI else CLAUDE_CODE_LOCAL_ONLY
                )
            # A run stored when a box still held the user's sign-in cannot run again.
            if proposer.uses_box_login:
                raise ValueError(BOX_LOGIN_RETIRED)

            self._update_owned_job(
                optimization_id,
                execution_generation,
                status="validating",
                message="Validating payload",
            )

            # Renew the lease before the validate/restore phase: a slow validate
            # or checkpoint-restore must not let the claim expire and get the row
            # orphan-recovered + double-run by a peer pod.
            self._touch_activity(worker_id)

            protected_execution = job_data.get("execution_budget_id") is not None
            # Black-box scoring only runs in the managed Vercel sandbox, so a
            # job always requires a funded protected run.
            if not protected_execution:
                raise ValueError(
                    "This stored job predates protected execution. Submit it again to start a funded run in the cloud sandbox."
                )
            # A protected job's preflight already ran the scorer inside its
            # selected sandbox, so the host never executes authored scorer code.
            try:
                model = execution_payload.reflection_model_settings
                api_bases = _reflection_api_bases(
                    getattr(self._job_store, "engine", None),
                    execution_payload.username,
                    model,
                    execution_payload.token_source,
                    bool(execution_payload.shinka and execution_payload.shinka.novelty),
                )
                validate_blackbox_payload(
                    execution_payload,
                    verify_scorer=False,
                    api_bases=api_bases,
                )
            except DomainError as error:
                raise domain_service_error(error) from error

            self._touch_activity(worker_id)
            self._raise_if_interrupted(cancel_event, optimization_id)

            self._update_owned_job(
                optimization_id,
                execution_generation,
                status="running",
                message="Running optimization",
                started_at=datetime.now(UTC).isoformat(),
            )
            run_phase = "sandbox"

            budget_gateway: ModelGateway | None = None
            # The closed gateway and its detached broker: the worker stops the
            # boxes after the terminal write, so the run does not wait for them.
            detached_sandbox: tuple[ModelGateway, SandboxControl] | None = None
            run_process: mp.process.BaseProcess | None = None
            staged_repository: StagedRepository | None = None
            event_queue: Any | None = None
            result_dict = None
            subprocess_error: dict[str, Any] | None = None

            # Resume support: the worker owns a per-job base directory it seeds
            # from saved checkpoints (resume) and reads ``gepa_state.bin`` back
            # from to persist each iteration. ``None`` when the run is not
            # resumable (non-GEPA, or a store without checkpoint support),
            # keeping every other path unchanged.
            gepa_dir: Path | None = None
            checkpoint_tracker: dict[str, Any] = {
                "payload": dict(payload_dict),
                "code_version": job_data.get("code_version"),
                "generation": execution_generation,
            }
            if self._checkpoints_enabled(optimization_type) and supports_checkpoint(payload_dict):
                gepa_dir = self._prepare_gepa_dir(optimization_id)
                # Restoring checkpoint blobs from the DB can be slow; renew the
                # lease so the upcoming subprocess spawn starts with a full window.
                self._touch_activity(worker_id)

            try:
                # Inject job type so subprocess can dispatch without duck-typing.
                # Pydantic ignores this unknown key during model_validate.
                payload_dict["_optimization_type"] = optimization_type
                payload_dict["_job_id"] = optimization_id
                if gepa_dir is not None:
                    payload_dict["_gepa_log_dir"] = str(gepa_dir)

                run_watcher = RunNotificationWatcher.for_run(
                    optimization_id, overview.get(PAYLOAD_OVERVIEW_USERNAME), self._job_store
                )

                # BYOK bridge: for a run that bills the user's own provider key,
                # resolve each model's key from the vault and stamp it onto the
                # payload's ModelConfigs in memory — the only seam where the key
                # crosses into the run subprocess. Never persisted: the stored overview already dropped any
                # client-supplied key.
                token_source = overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCE) or TOKEN_SOURCE_MANAGED
                byok_engine = getattr(self._job_store, "engine", None)
                alias_blackbox_metric_model(payload_dict)
                if byok_engine is not None and payload_uses_token_source(
                    payload_dict,
                    TOKEN_SOURCE_BYOK,
                    default_token_source=token_source,
                ):
                    try:
                        inject_byok_connections(
                            payload_dict,
                            username=execution_payload.username,
                            vault=ProviderKeyVault(engine=byok_engine),
                            default_token_source=token_source,
                        )
                    except DomainError as error:
                        raise domain_service_error(error) from error
                # Managed-run mirror of the BYOK seam: when key provisioning is
                # configured, dispatch under a per-user OpenRouter runtime key
                # whose spend limit was just synced to the account's balance —
                # a provider-side backstop on top of the ledger clamp. Any
                # failure leaves the payload untouched and the run falls back
                # to the shared gateway key.
                if byok_engine is not None and payload_uses_token_source(
                    payload_dict,
                    TOKEN_SOURCE_MANAGED,
                    default_token_source=token_source,
                ):
                    provisioner = OpenRouterKeyProvisioner(engine=byok_engine)
                    if provisioner.enabled:
                        spendable = StripeBillingService(engine=byok_engine).spendable_cents(execution_payload.username)
                        runtime_key = provisioner.ensure_runtime_key(execution_payload.username, spendable)
                        if runtime_key is not None:
                            inject_provisioned_openrouter_key(
                                payload_dict,
                                api_key=runtime_key,
                                default_token_source=token_source,
                            )

                if byok_engine is None:
                    raise ValueError("Protected execution requires the authoritative ledger.")
                uses_managed_models = payload_uses_token_source(
                    payload_dict,
                    TOKEN_SOURCE_MANAGED,
                    default_token_source=token_source,
                )
                if uses_managed_models and settings.openrouter_api_key is None:
                    raise ValueError("Managed model roles require the configured provider route.")
                budget_gateway = ModelGateway(
                    BudgetRuntime(
                        BudgetService(engine=byok_engine),
                        username=execution_payload.username,
                        budget_id=job_data["execution_budget_id"],
                        generation=job_data["execution_budget_generation"],
                        phase="run",
                    )
                )
                run_gateway = budget_gateway
                budget_gateway.run_log = partial(_connector_notice, optimization_id)
                # The first run after an install can load the image into Docker for many minutes (SKY-1472).
                with self._renewing_lease(worker_id):
                    current_image = protected_image(settings)
                sandbox_image = (
                    self._job_store.pin_sandbox_image(optimization_id, current_image)
                    if current_image is not None
                    else None
                )
                bind_protected_sandbox(
                    budget_gateway,
                    settings,
                    owner_id=optimization_id,
                    image=sandbox_image,
                    provider=payload_dict.get("sandbox_provider"),
                    parent_hosts=(PACKAGE_REGISTRY_HOSTS if is_repo_payload(payload_dict) else ()),
                )
                checkpoint_tracker.update(sandbox_image=sandbox_image)
                parent_payload = resolve_execution_credentials(
                    payload_dict,
                    username=execution_payload.username,
                    binding_id=job_data["execution_budget_id"],
                    vault=ProtectedCredentialVault(engine=byok_engine),
                )
                try:
                    payload_dict = budget_gateway.protect_payload(
                        parent_payload,
                        managed_key=(
                            settings.openrouter_api_key.get_secret_value()
                            if settings.openrouter_api_key is not None
                            else ""
                        ),
                        allow_private_tools=settings.discover_allow_private,
                        # A repo run gets every enabled connector of the account (SKY-1236).
                        account_connectors=is_repo_payload(parent_payload),
                    )
                except DomainError as error:
                    raise domain_service_error(error) from error
                # The wizard leaves the ceiling unset for a budget without a
                # limit, while the guest's proposer still plans its spend
                # against one, so the parent hands it the ledger's allowance.
                if payload_dict.get("max_cost_cents") is None:
                    payload_dict["max_cost_cents"] = budget_gateway.cost_ceiling_cents()
                if is_repo_payload(payload_dict):
                    with self._renewing_lease(worker_id):
                        # Staging empties the secret list, so read the gate's inputs first.
                        secret_bindings = dict(payload_dict["target"]["repo"].get("secret_bindings") or {})
                        secret_allowed_hosts = repo_secret_allowed_hosts(payload_dict)
                        payload_dict, staged_repository = stage_repository(
                            payload_dict,
                            username=execution_payload.username,
                            binding_id=job_data["execution_budget_id"],
                            engine=byok_engine,
                            require_constraints=True,
                        )
                        self._record_repo_commit(optimization_id, payload_dict["target"]["repo"]["commit"])
                        # Before the setup model and the scorer box, so a refused run costs nothing.
                        gate_failures = check_repository(
                            staged_repository.snapshot.archive,
                            staged_repository.secrets,
                            place=sandbox_place(settings.local_mode),
                            bindings=secret_bindings,
                            allowed_hosts=secret_allowed_hosts,
                            require_version=staged_repository.require_version,
                        )
                        if gate_failures:
                            raise RepoGateError(gate_failures)
                        # The broker was bound before staging read ascent.toml, so the
                        # proposer's hosts are granted only now; with none it stays offline.
                        budget_gateway.allow_guest_hosts(
                            tuple(payload_dict[REPO_SNAPSHOT_KEY].get("proposer_hosts") or ())
                        )
                        # A user image from ascent.toml is checked before the paid setup model, so a bad
                        # image costs nothing. Only the generated [run] image waits for the model, which
                        # names its packages (SKY-967). A resume keeps the images it pinned (SKY-737).
                        is_staged = isinstance(staged_repository, StagedRepository)
                        stored_images = job_data.get("box_images")
                        check_first = is_staged and bool(staged_repository.box_sources) and not stored_images
                        if check_first:
                            staged_repository = self._prepare_images(
                                prepare_box_images,
                                staged_repository,
                                optimization_id,
                                execution_payload.username,
                                budget_gateway,
                                cancel_event,
                                None,
                            )
                        self._infer_setup(optimization_id, payload_dict, staged_repository, budget_gateway)
                        if is_staged:
                            staged_repository = with_apt_image(staged_repository, payload_dict)
                            if staged_repository.box_sources:
                                staged_repository = self._prepare_images(
                                    prepare_apt_image if check_first else prepare_box_images,
                                    staged_repository,
                                    optimization_id,
                                    execution_payload.username,
                                    budget_gateway,
                                    cancel_event,
                                    None if check_first else stored_images,
                                )
                        # Before the scorer box, so every box of the run uses the images pinned here.
                        if is_staged and staged_repository.box_sources:
                            pinned_images = self._job_store.pin_box_images(
                                optimization_id, dict(staged_repository.box_images)
                            )
                            # A parallel start of the same run pinned first, so every box uses its images.
                            if pinned_images != staged_repository.box_images:
                                staged_repository = prepare_box_images(
                                    staged_repository,
                                    owner_id=optimization_id,
                                    username=execution_payload.username,
                                    runtime=budget_gateway.parent_sandbox_runtime(),
                                    builder=None,
                                    store=self._job_store,
                                    registry=image_registry(settings),
                                    pinned=pinned_images,
                                )
                        bind_repo_scorer(
                            payload_dict,
                            staged_repository,
                            budget_gateway,
                            owner_id=optimization_id,
                            managed_key=(
                                settings.openrouter_api_key.get_secret_value()
                                if settings.openrouter_api_key is not None
                                else ""
                            ),
                        )
                        recorded = self._record_repo_environment(
                            optimization_id, payload_dict["target"]["repo"][ENVIRONMENT_KEY]
                        )
                        # Resume checks checkpoints against the stored payload,
                        # which now holds what staging recorded.
                        if recorded is not None:
                            checkpoint_tracker["payload"] = dict(recorded)
                if has_exposed_execution_credentials(
                    payload_dict,
                    allow_parent_model_routes=True,
                ):
                    raise ValueError(
                        "The stored job contains credentials outside the trusted relay; clone and test setup again."
                    )
                if not has_loop_route(execution_payload):
                    # Every engine has a loop route since the cutover (SKY-728); a stored job of an engine
                    # without one has no other place to run.
                    raise ValueError("The stored job names an engine that the worker engine loop does not run.")
                # Staging at each claim refuses this too. Only a harness step runs the file's command, and another
                # engine would ignore it in silence or fail at start after paid setup (SKY-1090).
                strategy = payload_dict.get("strategy") or {}
                step_engine = strategy.get("engine") if strategy.get("mode", "auto") == "single" else None
                if (payload_dict.get(REPO_SNAPSHOT_KEY) or {}).get("file_proposer") and not runs_harness_step(
                    step_engine
                ):
                    raise ValueError(
                        "The stored job runs the [proposer] entry command of ascent.toml, but its engine runs no"
                        f" harness step. Remove [proposer] entry, or choose {harness_step_engine_names()}, and start"
                        " the run again."
                    )
                # After the exposure check: the worker's own child runs this run, not a guest box, so it may
                # hold the proposer model's resolved key. The run and budget fields come from the claimed row.
                payload_dict[LOOP_HOST_KEY] = {
                    "run_id": optimization_id,
                    "username": execution_payload.username,
                    "budget_id": job_data["execution_budget_id"],
                    "budget_generation": job_data["execution_budget_generation"],
                    "execution_generation": execution_generation,
                    "worker_id": self._pod_name,
                    "reflection_model": dict(parent_payload.get("reflection_model_config") or {}),
                    "token_source": parent_payload.get("token_source"),
                    # The child has no database for the owner's setting, so the parent reads it.
                    "data_policy": data_policy_for(execution_payload.username),
                }

                execution_context = mp.get_context("spawn")
                event_queue = execution_context.Queue()
                budget_gateway.heartbeat = lambda: event_queue.put_nowait({"type": EVENT_HEARTBEAT})
                run_process = execution_context.Process(  # type: ignore[attr-defined]
                    target=run_loop_job,
                    args=(
                        payload_dict,
                        f"{optimization_id}-g{execution_generation}"
                        if execution_generation is not None
                        else optimization_id,
                        event_queue,
                        "spawn",
                    ),
                    name=f"dspy-run-{optimization_id[:8]}",
                    daemon=True,
                )
                assert run_process is not None
                run_process.start()
                run_phase = "optimize"

                # From here the child owns its copy of the payload. The
                # validated request model is a second full copy of the
                # dataset that would otherwise sit in this process for the
                # whole multi-hour run. ``payload_dict`` itself stays
                # pinned by ``run_process``'s args tuple; only ``attempts``
                # is read from ``job_data`` after this point.
                job_data = {
                    key: job_data.get(key)
                    for key in (
                        "attempts",
                        "execution_budget_id",
                        "execution_budget_generation",
                        "execution_generation",
                    )
                }
                execution_username = execution_payload.username
                execution_payload = None  # type: ignore[assignment]

                # Stall watchdog: the lease heartbeat (_watch_run) renews
                # regardless of progress, so a child wedged on a
                # timeout-less blocking call (e.g. a hung LLM socket read) would
                # otherwise be kept "running" forever. Track the last time the
                # child emitted any event and fail the run if it goes silent past
                # the configured window. The per-request LM timeout normally trips
                # first; this only catches genuine wedges that produce nothing.
                stall_timeout = settings.job_stall_timeout_seconds
                last_event_at = time.monotonic()
                while run_process.is_alive():
                    self._raise_if_interrupted(cancel_event, optimization_id)
                    self._watch_run(worker_id, optimization_id)
                    run_process.join(timeout=self._cancel_poll_interval)
                    drained_result, drained_error, drained_count = self._drain_subprocess_events(
                        optimization_id,
                        event_queue,
                        generation=execution_generation,
                        checkpoint_tracker=checkpoint_tracker,
                        run_watcher=run_watcher,
                        budget_gateway=budget_gateway,
                    )
                    if drained_result is not None:
                        result_dict = drained_result
                    if drained_error is not None:
                        subprocess_error = drained_error
                    if drained_count > 0:
                        last_event_at = time.monotonic()
                    elif stall_timeout > 0 and time.monotonic() - last_event_at > stall_timeout:
                        raise JobStalledError(
                            f"Optimization stalled: no progress for {stall_timeout:.0f}s. "
                            "The run was terminated; a model call or other operation likely "
                            "hung without making progress."
                        )
                    if gepa_dir is not None:
                        self._persist_gepa_checkpoint(optimization_id, gepa_dir, checkpoint_tracker)
                    if run_watcher is not None and run_watcher.spend_check_due():
                        self._observe_run_spend(optimization_id, run_watcher, budget_gateway)

                drained_result, drained_error, _ = self._drain_subprocess_events(
                    optimization_id,
                    event_queue,
                    generation=execution_generation,
                    checkpoint_tracker=checkpoint_tracker,
                    run_watcher=run_watcher,
                )
                if drained_result is not None:
                    result_dict = drained_result
                if drained_error is not None:
                    subprocess_error = drained_error
                if gepa_dir is not None:
                    self._persist_gepa_checkpoint(optimization_id, gepa_dir, checkpoint_tracker)

                if budget_gateway is not None:
                    closing_gateway, budget_gateway = budget_gateway, None
                    broker = closing_gateway.detach_sandbox()
                    if broker is not None:
                        detached_sandbox = (closing_gateway, broker)
                    with self._renewing_lease(worker_id):
                        execution_budget_snapshot, settlement_error = self._close_budget_gateway(
                            optimization_id, closing_gateway, execution_generation
                        )
                    if settlement_error is not None and subprocess_error is None:
                        raise settlement_error

                if subprocess_error:
                    traceback_text = subprocess_error.get("traceback")
                    if traceback_text:
                        logger.error("Optimization %s subprocess traceback:\n%s", optimization_id, traceback_text)
                        # Persist traceback so users can see it via GET /jobs/{id}/logs
                        with contextlib.suppress(Exception):
                            self._job_store.append_log(
                                optimization_id,
                                level="ERROR",
                                logger_name="dspy.subprocess",
                                message=traceback_text,
                            )
                    error_message = str(subprocess_error.get("error", "Unknown subprocess error"))
                    if subprocess_error.get("failure_kind") == INFRASTRUCTURE_INTERRUPTION:
                        raise InfrastructureInterruptionError(error_message)
                    raise OptimizerProcessError(error_message, subprocess_error.get("error_type") or None)

                if run_process.exitcode not in (0, None) and result_dict is None:
                    if run_process.exitcode == -9:
                        raise InfrastructureInterruptionError(
                            "The optimizer process was terminated by temporary infrastructure pressure."
                        )
                    raise RuntimeError(f"Optimization subprocess exited with code {run_process.exitcode}")

                terminal = None
                if isinstance(result_dict, dict) and "_terminal_outcome" in result_dict:
                    terminal = TerminalOutcome.model_validate(result_dict["_terminal_outcome"])
                    result_dict = terminal.result
                if result_dict is None and terminal is None:
                    raise RuntimeError("Optimization subprocess finished without a result payload")

                # Check cancel one last time: service.run() may have completed
                # during a long phase with no progress callbacks, after the
                # cancel endpoint already marked the job as cancelled.
                self._raise_if_interrupted(cancel_event, optimization_id)

                final_status = terminal.status if terminal is not None else "success"
                final_message = terminal.message if terminal is not None else "Optimization completed successfully"

                if staged_repository is not None and isinstance(result_dict, dict):
                    # Before the pull request, so its text shows the record (SKY-694).
                    add_run_record(result_dict, payload_dict, staged_repository, image=sandbox_image)
                    with self._renewing_lease(worker_id):
                        publish_improvement(
                            result_dict,
                            payload_dict,
                            staged_repository,
                            username=execution_username,
                            engine=byok_engine,
                            optimization_id=optimization_id,
                            app_url=settings.app_public_url,
                        )

                try:
                    if self._persisted_status(optimization_id) in ("cancelled", "paused"):
                        # Cancel/pause endpoint raced us past the last
                        # _raise_if_cancelled() and already wrote its terminal status
                        # to the DB. Stop cooperatively so we persist the checkpoint
                        # and never overwrite "cancelled"/"paused" with success/failed.
                        raise CancellationError()
                    # Compare-and-set the terminal write against the active
                    # statuses so a pause/cancel that landed after the status read
                    # just above isn't clobbered by this success/failed write; on a
                    # lost race we yield cooperatively. Stores without the CAS
                    # method keep last-writer-wins.
                    completion_fields: dict[str, Any] = {
                        "status": final_status,
                        "message": final_message,
                        "completed_at": datetime.now(UTC).isoformat(),
                        "result": result_dict,
                    }
                    if terminal is not None:
                        completion_fields.update(
                            stop_reason=terminal.stop_reason,
                            result_availability=terminal.result_availability,
                            terminal_evidence={
                                **terminal.evidence,
                                **(
                                    {"execution_budget": execution_budget_snapshot} if execution_budget_snapshot else {}
                                ),
                            },
                        )
                    cas = getattr(self._job_store, "update_job_if_status", None)
                    if cas is not None:
                        fence = {} if execution_generation is None else {"expected_generation": execution_generation}
                        if not cas(optimization_id, ("running", "validating"), **fence, **completion_fields):
                            raise CancellationError()
                    else:
                        self._job_store.update_job(optimization_id, **completion_fields)
                    logger.info("Optimization %s completed with status=%s", optimization_id, final_status)
                    # Success retires resume state and frees its bytes.
                    if gepa_dir is not None and final_status == "success":
                        with contextlib.suppress(Exception):
                            self._job_store.delete_gepa_checkpoint(optimization_id)
                    _username = overview.get(PAYLOAD_OVERVIEW_USERNAME, "")
                    _baseline, _optimized = (
                        result_scores(result_dict) if isinstance(result_dict, dict) else (None, None)
                    )
                    claimed = self._job_store.claim_completion_notification(optimization_id)
                    if claimed:
                        notify_job_completed(
                            optimization_id=optimization_id,
                            username=_username,
                            status=final_status,
                            message=final_message,
                            baseline_score=_baseline,
                            optimized_score=_optimized,
                            direction=result_dict.get("direction") if isinstance(result_dict, dict) else None,
                            stop_cause=terminal.evidence.get(STOP_CAUSE) if terminal is not None else None,
                        )
                        self._record_run_outcome(
                            optimization_id,
                            _username,
                            final_status,
                            overview,
                            result=result_dict,
                            payload=payload_dict,
                            phase=run_phase,
                        )
                    if final_status == "success":
                        self._schedule_embedding_indexing(optimization_id)
                except KeyError:
                    logger.info(
                        "Optimization %s was deleted during execution (likely cancelled), skipping result",
                        optimization_id,
                    )
            # cleanup-and-reraise: ensure the subprocess is killed on ANY exit
            # path (including shutdown signals) before the exception propagates.
            except BaseException:
                # Capture the last completed iteration's state before killing the
                # child, so a 504/stall/cancel leaves a resume point on disk.
                if gepa_dir is not None:
                    with contextlib.suppress(Exception):
                        self._persist_gepa_checkpoint(optimization_id, gepa_dir, checkpoint_tracker)
                if run_process is not None and run_process.is_alive():
                    self._terminate_run_process(run_process, optimization_id)
                    self._stop_blackbox_sandboxes(optimization_id)
                raise
            finally:
                if budget_gateway is not None:
                    broker = budget_gateway.detach_sandbox()
                    if broker is not None:
                        detached_sandbox = (budget_gateway, broker)
                if detached_sandbox is None and staged_repository is not None:
                    # The scoring box is closed through the gateway, so it goes first.
                    staged_repository.close_scorers()
                if budget_gateway is not None:
                    # Closing waits for in-flight usage and can outlast the lease.
                    # An expired lease lets the orphan sweep fence the run while
                    # this worker still settles it, so the restart release loses.
                    with self._renewing_lease(worker_id):
                        execution_budget_snapshot, settlement_error = self._close_budget_gateway(
                            optimization_id, budget_gateway, execution_generation
                        )
                    budget_gateway = None
                    if settlement_error is not None:
                        logger.error(
                            "Optimization %s runtime cleanup needs attention: %s", optimization_id, settlement_error
                        )
                if detached_sandbox is not None:
                    # This runs after the success write and after the gateway's own
                    # snapshot. On failure, _close_failed_budget also publishes, and
                    # this stop can publish an older copy after it. Only the job's
                    # fallback copy goes stale: the API serves the live budget row.
                    self._stop_sandbox_in_background(
                        optimization_id,
                        *detached_sandbox,
                        execution_generation,
                        staged_repository.close_scorers if staged_repository is not None else None,
                    )
                if staged_repository is not None:
                    staged_repository.cleanup()
                # The DB holds the checkpoint bytes for a resumable failure; the
                # local working copy is always removed.
                if gepa_dir is not None:
                    shutil.rmtree(gepa_dir, ignore_errors=True)
                if event_queue is not None:
                    with contextlib.suppress(Exception):
                        event_queue.close()
                    with contextlib.suppress(Exception):
                        event_queue.join_thread()

        # BaseException catches SystemExit/KeyboardInterrupt during graceful shutdown
        # so we still record a terminal status for the in-flight job before propagating.
        except BaseException as exc:
            is_shutdown = isinstance(exc, SystemExit | KeyboardInterrupt)
            is_cancelled = isinstance(exc, CancellationError)
            is_temporary = isinstance(exc, InfrastructureInterruptionError) or is_shutdown
            if isinstance(exc, WorkerShutdownError):
                self._release_for_restart(optimization_id, execution_generation)
                return
            if is_cancelled:
                final_status, error_message = "cancelled", CANCELLATION_REASON
                logger.info("Optimization %s cancelled", optimization_id)
            elif is_shutdown:
                final_status = "failed"
                error_message = f"Optimization interrupted by service shutdown: {exc}"
                logger.exception("Optimization %s failed: %s", optimization_id, error_message)
            else:
                final_status = "failed"
                # PostgreSQL refuses a NUL or a lone surrogate, and then the run keeps no final status.
                error_message = make_storable(str(exc))
                logger.exception("Optimization %s failed: %s", optimization_id, error_message)
            _username = overview.get(PAYLOAD_OVERVIEW_USERNAME, "") if isinstance(overview, dict) else ""
            if is_cancelled:
                # The cancel/pause endpoint already wrote the terminal status
                # ("cancelled" or "paused"); the worker adds no DB write here. A
                # pause is a suspend-to-resume, not a completion, so it skips the
                # finished-job notification that a real cancel sends.
                persisted_status = None
                with contextlib.suppress(Exception):
                    persisted_status = self._persisted_status(optimization_id)
                if persisted_status == "cancelled" and self._job_store.claim_completion_notification(optimization_id):
                    notify_job_completed(optimization_id=optimization_id, username=_username, status="cancelled")
                    self._record_run_outcome(
                        optimization_id, _username, "cancelled", overview if isinstance(overview, dict) else {}
                    )
            else:
                # Failed jobs are retained so users can inspect the error
                now = datetime.now(UTC).isoformat()
                try:
                    fields = {"status": final_status, "message": error_message, "completed_at": now}
                    if is_temporary:
                        fields["stop_reason"] = "interrupted"
                    cas = getattr(self._job_store, "update_job_if_status", None)
                    if cas is not None:
                        fence = {} if execution_generation is None else {"expected_generation": execution_generation}
                        if not cas(optimization_id, ("pending", "running", "validating"), **fence, **fields):
                            return
                    else:
                        self._job_store.update_job(optimization_id, **fields)
                except Exception:  # isolation boundary: a DB hiccup must not prevent the notification below
                    logger.exception("Optimization %s: failed to update status to %s", optimization_id, final_status)
                if run_gateway is not None:
                    self._close_failed_budget(optimization_id, run_gateway, execution_generation)
                if self._job_store.claim_completion_notification(optimization_id):
                    notify_job_completed(
                        optimization_id=optimization_id,
                        username=_username,
                        status=final_status,
                        message=error_message,
                    )
                    self._record_run_outcome(
                        optimization_id,
                        _username,
                        final_status,
                        overview if isinstance(overview, dict) else {},
                        error=exc,
                        phase=run_phase,
                    )
            if is_shutdown:
                raise

    def _release_for_restart(self, optimization_id: str, generation: int | None) -> None:
        """Hand a run that this worker's shutdown interrupted to the orphan sweep.

        The run stays active instead of failing. Clearing the claim stops this
        worker's heartbeat from extending the lease, so the next sweep on a live
        pod requeues the run to resume from its checkpoint.

        Args:
            optimization_id: The interrupted run.
            generation: Execution generation this worker owns, or ``None``.
        """
        fields = {
            "message": "Waiting for a live worker after a restart",
            "recovery": {
                "state": "recovering",
                "phase": "requeue",
                "cause": WORKER_RESTART_CAUSE,
                "reason": "The worker restarted. The run continues on another worker.",
            },
            "claimed_by": None,
            "claimed_at": None,
            "lease_expires_at": None,
        }
        try:
            cas = getattr(self._job_store, "update_job_if_status", None)
            if cas is None:
                self._job_store.update_job(optimization_id, **fields)
            else:
                fence = {} if generation is None else {"expected_generation": generation}
                if not cas(optimization_id, ("validating", "running"), **fence, **fields):
                    logger.warning(
                        "Optimization %s: the restart release lost its generation %s fence; "
                        "the orphan sweep or another owner already changed the run",
                        optimization_id,
                        generation,
                    )
                    return
        except Exception:  # a failed release still leaves the lease to expire into the same sweep
            logger.exception("Optimization %s: could not release the run for a restart", optimization_id)
            return
        logger.info("Optimization %s released for recovery after a worker shutdown", optimization_id)

    def _close_failed_budget(self, optimization_id: str, gateway: ModelGateway, generation: int | None) -> None:
        """Close a failed run's budget so unstarted work stops holding wallet money.

        The gateway close already settled the metered usage. Dispatched and
        pending work, such as a sandbox the background stop still settles,
        keeps its coverage until its usage is known.

        Args:
            optimization_id: Failed job owning the budget.
            gateway: The run's closed gateway, still holding its budget authority.
            generation: Worker epoch allowed to publish the closed snapshot.
        """
        runtime = gateway.runtime
        try:
            runtime.service.close_for_failed_job(
                runtime.budget_id, runtime.username, expected_generation=runtime.generation
            )
        except Exception:  # isolation boundary: the failure notification must still go out
            logger.exception("Optimization %s: could not close its run budget", optimization_id)
            return
        # The terminal evidence froze the budget before this close.
        self._publish_budget_snapshot(optimization_id, gateway, generation)

    def _close_budget_gateway(
        self, optimization_id: str, gateway: ModelGateway, generation: int | None
    ) -> tuple[dict[str, Any] | None, BaseException | None]:
        """Settle owned runtimes before terminal publication while retaining uncertain usage.

        Args:
            optimization_id: Stable job owning all covered work.
            gateway: Trusted parent transport and its cumulative budget.
            generation: Worker epoch allowed to publish the settlement snapshot.

        Returns:
            Authoritative snapshot and a genuine cleanup error, if one occurred.
        """
        error: BaseException | None = None
        try:
            gateway.close()
        except UsagePendingError:
            logger.info("Optimization %s finished with usage awaiting reconciliation", optimization_id)
        except BaseException as exc:
            error = exc
        return self._publish_budget_snapshot(optimization_id, gateway, generation), error

    def _stop_sandbox_in_background(
        self,
        optimization_id: str,
        gateway: ModelGateway,
        broker: SandboxControl,
        generation: int | None,
        close_scorers: Callable[[], None] | None,
    ) -> None:
        """Stop the run's boxes and settle their usage on a worker-owned thread.

        The thread is not a daemon, so the process keeps it until the stop
        ends, and ``stop`` waits for it. If the process dies first, the sandbox
        sweep stops the boxes of the terminal job and the usage reconciler
        settles the open operations.

        Args:
            optimization_id: Stable job owning the boxes.
            gateway: The closed gateway, still holding the run budget.
            broker: The broker taken out of ``gateway``.
            generation: Worker epoch allowed to publish the settled snapshot.
            close_scorers: Closes the parent's scoring boxes first, when the run has them.
        """
        thread = threading.Thread(
            target=self._finish_sandbox_stop,
            args=(optimization_id, gateway, broker, generation, close_scorers),
            name=f"sandbox-stop-{optimization_id}",
        )
        with self._queue_lock:
            self._sandbox_stops.add(thread)
        thread.start()

    def _finish_sandbox_stop(
        self,
        optimization_id: str,
        gateway: ModelGateway,
        broker: SandboxControl,
        generation: int | None,
        close_scorers: Callable[[], None] | None,
    ) -> None:
        """Stop the boxes, settle their usage and publish the settled budget.

        A failed stop leaves the budget operations open, so the budget stays
        Pending until the usage reconciler settles them.

        Args:
            optimization_id: Stable job owning the boxes.
            gateway: The closed gateway, still holding the run budget.
            broker: The broker taken out of ``gateway``.
            generation: Worker epoch allowed to publish the settled snapshot.
            close_scorers: Closes the parent's scoring boxes first, when the run has them.
        """
        try:
            if close_scorers is not None:
                close_scorers()
            broker.close()
        except UsagePendingError:
            logger.info("Optimization %s finished with usage awaiting reconciliation", optimization_id)
        except Exception:  # isolation boundary: the sweep and the reconciler finish a failed stop
            logger.exception("Optimization %s could not stop its sandbox boxes", optimization_id)
        finally:
            try:
                self._publish_budget_snapshot(optimization_id, gateway, generation)
            finally:
                with self._queue_lock:
                    self._sandbox_stops.discard(threading.current_thread())

    def _publish_budget_snapshot(
        self, optimization_id: str, gateway: ModelGateway, generation: int | None
    ) -> dict[str, Any] | None:
        """Store the run budget's current state in the job's terminal evidence.

        Args:
            optimization_id: Stable job owning all covered work.
            gateway: Trusted parent transport and its cumulative budget.
            generation: Worker epoch allowed to publish the snapshot.

        Returns:
            The published snapshot, or ``None`` when the budget could not be read.
        """
        snapshot: dict[str, Any] | None = None
        try:
            raw = gateway.runtime.service.get(gateway.runtime.budget_id, gateway.runtime.username).limit_view()
            raw.pop("username", None)
            raw.pop("account_available_cents", None)
            snapshot = json.loads(json.dumps(raw, default=str))
            job = self._job_store.get_job(optimization_id)
            evidence = {**(job.get("terminal_evidence") or {}), "execution_budget": snapshot}
            cas = getattr(self._job_store, "update_job_if_status", None)
            if cas is not None:
                kwargs = {} if generation is None else {"expected_generation": generation}
                cas(
                    optimization_id,
                    ("pending", "validating", "running", "success", "failed", "stopped", "paused", "cancelled"),
                    terminal_evidence=evidence,
                    **kwargs,
                )
            else:
                self._job_store.update_job(optimization_id, terminal_evidence=evidence)
        except Exception:
            logger.exception("Optimization %s could not publish its budget snapshot", optimization_id)
        return snapshot

    def start(self) -> None:
        """Start the background worker threads and begin polling.

        Idempotent: a second call while ``_running`` is true is a no-op.
        """
        if self._running:
            return

        self._running = True
        for i in range(self._num_workers):
            # Non-daemon: the SIGTERM handler joins these threads explicitly so
            # in-flight subprocesses get a chance to terminate cleanly.
            thread = threading.Thread(
                target=self._worker_loop,
                args=(i,),
                name=f"dspy-worker-{i}",
            )
            thread.start()
            self._threads.append(thread)
        # A fresh event per start, so a sweeper from an earlier start cannot miss its stop.
        self._sweep_stop = threading.Event()
        threading.Thread(
            target=self._sandbox_sweep_loop, args=(self._sweep_stop,), name="sandbox-sweeper", daemon=True
        ).start()
        if getattr(self._job_store, "engine", None) is not None:
            # Daemon threads: ``stop`` ends their jobs and closes the boxes. A
            # worker that dies writes no heartbeat, and a live worker's sweeper
            # thread fails its jobs as worker_lost and stops their boxes (SKY-1053).
            for i in range(ARTIFACT_JOB_SLOTS):
                threading.Thread(
                    target=self._artifact_job_loop, args=(self._sweep_stop,), name=f"artifact-job-{i}", daemon=True
                ).start()
            # Its own thread: the job slots can all run long jobs while another worker's jobs go stale.
            threading.Thread(
                target=self._artifact_job_sweep_loop, args=(self._sweep_stop,), name="artifact-job-sweeper", daemon=True
            ).start()

        logger.info("Started %d background workers", self._num_workers)

    def stop(self, timeout: float = 30.0) -> None:
        """Signal all workers to stop and wait for them to finish.

        Clears the pending queue, sets the cancel event for every tracked job so
        in-flight subprocesses terminate promptly, and joins each worker thread
        with a share of the total ``timeout``.

        Args:
            timeout: Total seconds shared across all worker thread joins.
        """
        if not self._running:
            return

        self._running = False
        self._sweep_stop.set()
        self._run_gate.open()
        self._artifact_gate.open()

        # Request cooperative cancellation for pending/running jobs so workers
        # can terminate subprocess execution promptly during shutdown.
        with self._queue_lock:
            self._pending_jobs.clear()
            for event in self._cancel_events.values():
                event.set()
        if getattr(self._job_store, "engine", None) is not None:
            # The job threads are daemons, so the boxes they run would bill after the process exits.
            try:
                stop_artifact_jobs(self._job_store.engine)
            except Exception:  # isolation boundary: shutdown must still join the worker threads
                logger.warning("Artifact jobs failed to stop", exc_info=True)

        if not self._threads:
            return
        # Worker threads run concurrently, so a single shared deadline lets any
        # one in-flight job use up to the full ``timeout`` to finish its current
        # model call — instead of a fixed ``timeout / N`` slice that reaps a
        # slow child early — while still bounding total shutdown to ``timeout``.
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        # The worker threads start these stops, so they are joined last.
        with self._queue_lock:
            sandbox_stops = list(self._sandbox_stops)
        for thread in sandbox_stops:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)

        self._threads.clear()
        logger.info("Stopped background workers")

    def _prepare_images(
        self,
        step: Callable[..., StagedRepository],
        staged: StagedRepository,
        optimization_id: str,
        username: str,
        gateway: Any,
        cancel_event: threading.Event | None,
        pinned: dict[str, Any] | None,
    ) -> StagedRepository:
        """Build and check the run's box images with one image step, or boot from the pinned ones.

        Args:
            step: :func:`prepare_box_images`, or :func:`prepare_apt_image` for only the generated image.
            staged: The staged repository.
            optimization_id: The repository run, which names the paid build and check.
            username: The run's owner.
            gateway: The run's model gateway, whose runtime pays for the build.
            cancel_event: The run's cancel flag.
            pinned: The images a resume pinned, or ``None``.

        Returns:
            ``staged`` with its box images.

        Raises:
            CancellationError: When a cancel or a worker shutdown stopped a build.
        """
        try:
            return step(
                staged,
                owner_id=optimization_id,
                username=username,
                runtime=gateway.parent_sandbox_runtime(),
                builder=image_builder(settings),
                store=self._job_store,
                budget=gateway.runtime,
                registry=image_registry(settings),
                pinned=pinned,
                cancelled=lambda: self._build_cancelled(cancel_event, optimization_id),
            )
        except ImageBuildCancelledError:
            # A stop for a worker shutdown releases the run for a restart; a user
            # cancel or pause keeps the status that the endpoint wrote.
            self._raise_if_interrupted(cancel_event, optimization_id)
            raise CancellationError() from None

    def _infer_setup(self, optimization_id: str, payload: dict[str, Any], staged: Any, gateway: Any) -> None:
        """Infer the repository setup when the run has none, and store what was inferred (SKY-967).

        Args:
            optimization_id: The repository run.
            payload: The run's protected payload, updated in place.
            staged: The staged repository.
            gateway: The run's model gateway.
        """
        plan = infer_repo_setup(payload, staged, gateway)
        if plan is not None and (plan.command or plan.apt_packages):
            self._record_setup_command(optimization_id, plan.command, plan.apt_packages)

    def _record_setup_command(
        self, optimization_id: str, command: str | None, apt_packages: tuple[str, ...] = ()
    ) -> None:
        """Store an inferred repository setup command and its Debian packages on the run's own payload.

        The run's configuration page then shows what was inferred, and a
        resumed run reuses it instead of asking again.

        Args:
            optimization_id: The repository run.
            command: The inferred setup command, or ``None``.
            apt_packages: The inferred Debian packages of the generated ``[run]`` image (SKY-967).
        """
        stored = self._job_store.get_job(optimization_id).get("payload")
        if isinstance(stored, dict) and isinstance(stored.get("target"), dict):
            stored["target"]["setup_command"] = command
            if apt_packages:
                stored["target"][APT_PACKAGES_KEY] = list(apt_packages)
            self._job_store.update_job(optimization_id, payload=stored)

    def _record_repo_environment(self, optimization_id: str, environment: dict[str, Any]) -> dict[str, Any] | None:
        """Store the environment a repository run is held to on the run's own payload.

        The run then shows what it could and could not do, and a resumed run
        is refused if it would arrive at different rules.

        Args:
            optimization_id: The repository run.
            environment: The effective environment worked out at staging.

        Returns:
            The run's stored payload after the update, or ``None`` when it
            is not a repository payload.
        """
        stored = self._job_store.get_job(optimization_id).get("payload")
        target = stored.get("target") if isinstance(stored, dict) else None
        repo = target.get("repo") if isinstance(target, dict) else None
        if not isinstance(repo, dict):
            return None
        if repo.get(ENVIRONMENT_KEY) != environment:
            repo[ENVIRONMENT_KEY] = environment
            self._job_store.update_job(optimization_id, payload=stored)
        return stored

    def _record_repo_commit(self, optimization_id: str, commit: str) -> None:
        """Store the commit a repository run was pinned to on the run's own payload.

        A run submitted on a branch is pinned at staging; recording it keeps a
        resumed run on the same tree and lets the run page read the files its
        versions patch.

        Args:
            optimization_id: The repository run.
            commit: The pinned 40-character commit id.
        """
        stored = self._job_store.get_job(optimization_id).get("payload")
        target = stored.get("target") if isinstance(stored, dict) else None
        repo = target.get("repo") if isinstance(target, dict) else None
        if isinstance(repo, dict) and repo.get("commit") != commit:
            repo["commit"] = commit
            self._job_store.update_job(optimization_id, payload=stored)

    @contextlib.contextmanager
    def _renewing_lease(self, worker_id: int) -> Iterator[None]:
        """Keep this worker's lease alive through a blocking step in the job thread.

        Repository staging and pull-request publishing run synchronously and can
        outlast the lease window; without renewal the orphan sweeper fails a run
        whose worker is still busy with it.

        Args:
            worker_id: Index of the worker thread that owns the current job.

        Yields:
            Nothing; the lease is renewed until the block exits.
        """
        done = threading.Event()

        def _renew() -> None:
            """Renew the lease every third of its window until the block exits."""
            while not done.wait(self._lease_seconds / 3):
                self._touch_activity(worker_id)

        renewer = threading.Thread(target=_renew, name=f"lease-renew-{worker_id}", daemon=True)
        self._touch_activity(worker_id)
        renewer.start()
        try:
            yield
        finally:
            done.set()
            renewer.join()
            self._touch_activity(worker_id)

    def _touch_activity(self, worker_id: int) -> None:
        """Record liveness and renew the lease on this worker's current job.

        Renewing the lease here keeps the lease window short (so a dead pod
        is reclaimed quickly) without us having to schedule a separate
        heartbeat thread — the same call sites that prove this thread is
        alive also prove that its claim is still valid.

        Args:
            worker_id: Index of the worker thread reporting liveness.
        """
        with self._activity_lock:
            self._last_activity[worker_id] = time.monotonic()
            current_job = self._thread_current_job.get(worker_id)
        if current_job is not None and current_job in self._claimed_jobs:
            started = time.time()
            try:
                still_owned = self._job_store.extend_lease(current_job, self._pod_name, self._lease_seconds)
                if still_owned:
                    self._lease_renewals[worker_id] = (current_job, started)
            except AttributeError:
                still_owned = True
            except Exception:
                logger.exception("extend_lease failed for %s", current_job)
                still_owned = True
            if not still_owned:
                # Another pod stole the lease (we hung past the window). Cancel
                # ourselves so we abandon the run instead of double-processing.
                logger.warning(
                    "Lease for %s was stolen from %s — cancelling local run",
                    current_job,
                    self._pod_name,
                )
                with self._queue_lock:
                    event = self._cancel_events.get(current_job)
                if event is not None:
                    event.set()

    def _watch_run(self, worker_id: int, optimization_id: str) -> None:
        """Do one tick of the watch on a run: renew its lease when due, and see a lost claim or a cancel.

        A renewal rewrites the row and all its indexes, so most ticks only
        read the status and the claim. A claim that is gone goes to the
        renewal at once, which cancels the run.

        Args:
            worker_id: Index of the worker thread that owns the run.
            optimization_id: The run whose child process lives.

        Raises:
            CancellationError: When the persisted status is cancelled/paused.
        """
        read_claim = getattr(self._job_store, "get_job_claim", None)
        if read_claim is None or self._lease_renewal_due(worker_id, optimization_id):
            self._touch_activity(worker_id)
            self._raise_if_store_cancelled(optimization_id)
            return
        with self._activity_lock:
            self._last_activity[worker_id] = time.monotonic()
        try:
            status, claimed_by = read_claim(optimization_id)
        except KeyError:
            status = claimed_by = None
        except Exception:
            # A transient read failure must not abort an otherwise-healthy run;
            # the next tick retries.
            return
        if claimed_by != self._pod_name:
            self._touch_activity(worker_id)
        if status in ("cancelled", "paused"):
            raise CancellationError()

    def _lease_renewal_due(self, worker_id: int, optimization_id: str) -> bool:
        """Tell whether a sixth of the lease window passed since the run's last renewal.

        Wall time, as in the stored lease: monotonic time stops while a Mac
        sleeps, so after the wake it would call an expired lease fresh.

        Args:
            worker_id: Index of the worker thread that owns the run.
            optimization_id: The run that holds the lease.

        Returns:
            ``True`` when a renewal is due, also when the clock moved back.
        """
        renewed_job, renewed_at = self._lease_renewals.get(worker_id, (None, 0.0))
        return renewed_job != optimization_id or not 0 <= time.time() - renewed_at < self._lease_seconds / 6

    def _pace_run_budget(
        self,
        optimization_id: str,
        gateway: ModelGateway,
        tracker: dict[str, Any],
        done_calls: int,
    ) -> dict[str, Any]:
        """Price the run's next round from its own spend and stop it when the budget cannot cover it.

        Called on each optimizer bar tick. Admission closes with
        ``budget_reached``, so the optimizer's next paid call is refused,
        it unwinds through ``BudgetReached`` and keeps its best version, and
        the run ends as a clean budget stop rather than a failure. A run without
        a spending limit is never stopped here; it draws on the account until
        the ledger cannot fund the next operation.

        Args:
            optimization_id: The running job.
            gateway: Trusted parent transport whose runtime owns the budget.
            tracker: Run cursor holding the planned count and the last saved
                state's iteration and metric calls.
            done_calls: Scorer runs completed so far.

        Returns:
            Live estimate fields for the progress event.
        """
        if done_calls == tracker.get("_paced_calls"):
            return tracker.get("_pace", {})
        runtime = gateway.runtime
        snapshot = runtime.service.get(runtime.budget_id, runtime.username)
        pace = budget_pace(
            snapshot,
            done_calls=done_calls,
            planned_calls=tracker.get("planned_calls"),
            iteration_calls=calls_per_iteration(tracker.get(-1)),
        )
        if pace.stop and snapshot.state == "attached" and not tracker.get("_budget_stopped"):
            logger.info(
                "Optimization %s: %s cents left cannot fund another %s-call round at %s cents per call; stopping",
                optimization_id,
                pace.left_cents,
                pace.calls_per_iteration,
                pace.cents_per_call,
            )
            runtime.service.stop_admission(runtime.budget_id, runtime.username, reason=STOP_REASON_BUDGET_REACHED)
            # Mark the stop only after it lands, so a failed write is retried on the next tick (SKY-1254).
            tracker["_budget_stopped"] = True
        tracker["_paced_calls"] = done_calls
        tracker["_pace"] = pace_metrics(pace)
        return tracker["_pace"]

    def _observe_run_spend(
        self, optimization_id: str, run_watcher: RunNotificationWatcher, gateway: ModelGateway
    ) -> None:
        """Feed the run's settled spend to its email watcher for the budget alert.

        Args:
            optimization_id: The running job.
            run_watcher: The run's in-run email watcher.
            gateway: Trusted parent transport whose runtime owns the budget.
        """
        runtime = gateway.runtime
        try:
            snapshot = runtime.service.get(runtime.budget_id, runtime.username)
        except Exception:
            # A ledger read hiccup only delays the alert to the next check.
            logger.warning("Optimization %s: spend read for budget alert failed", optimization_id, exc_info=True)
            return
        if snapshot.uncapped:
            return
        # Setup bills only the wallet, so only run spend counts against the limit, except for a
        # continuous-plan budget (SKY-925).
        run_watcher.observe_spend(float(snapshot.limit_spent_cents), snapshot.total_cents)

    def _build_cancelled(self, cancel_event: threading.Event | None, optimization_id: str) -> bool:
        """Tell an image build whether its run must stop (SKY-891).

        A cancel on another pod only changes the stored status, and the build
        blocks the job thread, so the build itself asks the store too.

        Args:
            cancel_event: The run's cooperative cancel flag, or ``None``.
            optimization_id: ID of the run that owns the build.

        Returns:
            True when the flag is set or the stored status is cancelled or paused.
        """
        if cancel_event is not None and cancel_event.is_set():
            return True
        try:
            self._raise_if_store_cancelled(optimization_id)
        except CancellationError:
            return True
        return False

    def _raise_if_store_cancelled(self, optimization_id: str) -> None:
        """Raise ``CancellationError`` when a peer pod has cancelled/paused the job.

        A cancel or pause that lands on a different replica only flips the DB
        status — it can't reach this pod's in-memory cancel event. Polling the
        lightweight status column on each lease-heartbeat tick makes cancellation
        cross-pod, so a running subprocess stops promptly instead of burning its
        full LLM budget to completion. A store without the lightweight read
        (legacy/in-memory) is a no-op.

        Args:
            optimization_id: ID of the job whose persisted status to check.

        Raises:
            CancellationError: When the persisted status is cancelled/paused.
        """
        read_statuses = getattr(self._job_store, "get_jobs_status_by_ids", None)
        if read_statuses is None:
            return
        try:
            status = read_statuses([optimization_id]).get(optimization_id)
        except Exception:
            # A transient read failure must not abort an otherwise-healthy run;
            # the next tick retries.
            return
        if status in ("cancelled", "paused"):
            raise CancellationError()

    def _schedule_embedding_indexing(self, optimization_id: str) -> None:
        """Fire-and-forget embed the finished job for the explore search index.

        Runs on a daemon thread so a slow LLM call or a missing pgvector
        extension can never block the worker's hot path. Failures are
        swallowed — the job itself is already marked success; the index
        is best-effort and the startup backfill heals any gaps.

        Args:
            optimization_id: ID of the just-finished job to index.
        """
        threading.Thread(
            target=self._embed_finished_job_best_effort,
            args=(optimization_id,),
            name=f"embed-{optimization_id[:8]}",
            daemon=True,
        ).start()

    def _embed_finished_job_best_effort(self, optimization_id: str) -> None:
        """Embed a finished job, swallowing failures so they never reach the worker.

        A missing pgvector extension or LLM credentials issue only surfaces
        on the indexing thread, never on the worker hot path.

        Args:
            optimization_id: ID of the finished job to embed.
        """
        try:
            embed_finished_job(optimization_id, job_store=self._job_store)
        except Exception as exc:  # isolation boundary: best-effort indexing must never impact job status
            logger.debug("Embedding indexing for %s failed: %s", optimization_id, exc)

    def _record_run_outcome(
        self,
        optimization_id: str,
        username: str,
        status: str,
        overview: dict[str, Any],
        *,
        result: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        error: BaseException | None = None,
        phase: str | None = None,
    ) -> None:
        """Emit the ``run_completed`` / ``run_failed`` / ``run_cancelled`` milestone.

        Called next to :func:`notify_job_completed` (inside the same exactly-once
        completion claim) so each run yields one outcome event, mirroring the
        browser's ``run_submitted``. Only structural descriptors are recorded —
        no error text, no run name — and a telemetry failure never touches the
        run's status. ``run_completed`` adds the score, held-out and sample-data
        facts; ``run_failed`` adds the failure stage and exception class.

        Args:
            optimization_id: Finished job id (logged only, never exported).
            username: Owner of the run.
            status: Terminal status (``success``, ``failed`` or ``cancelled``).
            overview: The job's ``payload_overview`` mapping.
            result: The stored result of a finished run, if any.
            payload: The stored job payload, read for its dataset rows.
            error: The exception that ended a failed run, if any.
            phase: The worker's phase when the run ended.
        """
        name = {"success": "run_completed", "cancelled": "run_cancelled", "stopped": "run_stopped"}.get(
            status, "run_failed"
        )
        try:
            properties: dict[str, Any] = {
                "status": status,
                "optimization_type": overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE),
                "optimizer": overview.get(PAYLOAD_OVERVIEW_OPTIMIZER_NAME),
                "model": overview.get(PAYLOAD_OVERVIEW_MODEL_NAME),
                "token_source": overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCE),
            }
            if name == "run_completed":
                properties.update(completed_properties(result, payload, SAMPLE_DATASETS))
            elif name == "run_failed":
                properties.update(failed_properties(error, phase))
            record_server_event(
                getattr(self._job_store, "engine", None),
                username=username or None,
                name=name,
                properties=properties,
            )
        except Exception:  # isolation boundary: telemetry must never affect a run outcome
            logger.debug("Optimization %s: run outcome telemetry failed", optimization_id, exc_info=True)

    def _terminate_run_process(self, run_process: mp.process.BaseProcess, optimization_id: str) -> None:
        """Terminate a still-running job subprocess, escalating to SIGKILL after a 3-second grace period.

        Sends SIGTERM, waits up to 3 s, then calls ``kill()`` if the process is
        still alive and the platform supports it.  A final 2-second join follows
        before logging the outcome.  Never raises regardless of process state.

        Args:
            run_process: The job subprocess to terminate.
            optimization_id: ID embedded in the resulting log lines.
        """
        run_process.terminate()
        run_process.join(timeout=3.0)
        if run_process.is_alive() and hasattr(run_process, "kill"):
            run_process.kill()
            run_process.join(timeout=2.0)
        if run_process.is_alive():
            logger.error("Optimization %s subprocess did not terminate cleanly", optimization_id)
        else:
            logger.info("Optimization %s subprocess terminated", optimization_id)

    def _artifact_job_loop(self, stop_event: threading.Event) -> None:
        """Claim and run artifact background jobs until the worker stops (SKY-1053).

        Args:
            stop_event: Set by ``stop`` to end this loop.
        """
        engine = self._job_store.engine
        while self._artifact_gate.wait(stop_event.is_set):
            try:
                if run_next_artifact_job(engine, settings, on_claim=self._artifact_gate.open):
                    self._artifact_gate.open()
            except Exception:  # isolation boundary: a failed pass must not end the job thread
                logger.warning("Artifact job pass failed", exc_info=True)

    def _artifact_job_sweep_loop(self, stop_event: threading.Event) -> None:
        """End the artifact jobs whose worker died and stop their boxes, every poll interval (SKY-1053).

        Args:
            stop_event: Set by ``stop`` to end this loop.
        """
        engine = self._job_store.engine
        while not stop_event.is_set():
            try:
                sweep_lost_artifact_jobs(engine, settings)
            except Exception:  # isolation boundary: a failed sweep must not end the sweeper
                logger.warning("Artifact job sweep failed", exc_info=True)
            stop_event.wait(self._poll_interval)

    def _sandbox_sweep_loop(self, stop_event: threading.Event) -> None:
        """Sweep the boxes of terminal jobs every interval until the worker stops.

        Args:
            stop_event: Set by ``stop`` to end this loop.
        """
        while not stop_event.wait(_SANDBOX_SWEEP_INTERVAL_SECONDS):
            try:
                self._sweep_terminal_job_sandboxes()
            except Exception:  # isolation boundary: a failed sweep must not end the sweeper
                logger.warning("Terminal job sandbox sweep failed", exc_info=True)

    def _sweep_terminal_job_sandboxes(self) -> int:
        """Stop the boxes that recently finished jobs still have running.

        Covers boxes that the per-job stop missed, for example when a worker
        died before it ran. Only jobs that ended within the box lifetime
        ceiling can still own a running box. The sweep stops boxes and never
        deletes snapshots.

        Returns:
            The number of jobs whose boxes the sweep tried to stop, or ``0``
            when the store has no engine or a peer holds the sweep lock.
        """
        engine = getattr(self._job_store, "engine", None)
        if engine is None:
            return 0
        cutoff = datetime.now(UTC) - timedelta(seconds=settings.vercel_sandbox_max_lifetime_seconds)
        swept = 0
        with engine.begin() as conn:
            if engine.dialect.name == "postgresql":
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": _SANDBOX_SWEEP_LOCK_KEY}
                ).scalar()
                if not acquired:
                    return 0
            job_ids = (
                conn.execute(
                    select(JobModel.optimization_id).where(
                        JobModel.status.in_([str(status) for status in _SANDBOX_SWEEP_STATUSES]),
                        JobModel.completed_at >= cutoff,
                    )
                )
                .scalars()
                .all()
            )
            for optimization_id in job_ids:
                # A failed, cancelled, stopped or paused run can resume in place after the query.
                try:
                    if self._persisted_status(optimization_id) not in _SANDBOX_SWEEP_STATUSES:
                        continue
                except KeyError:
                    continue
                self._stop_blackbox_sandboxes(optimization_id)
                swept += 1
        return swept

    def _stop_blackbox_sandboxes(self, optimization_id: str) -> None:
        """Stop the sandboxes a killed black-box job left running on Vercel or the local provider.

        The child closes its boxes on a normal exit, but a cancel, a stall or
        a shutdown kills it before its ``finally`` blocks run, and a scorer
        box would otherwise stay up until the lifetime ceiling. Never raises.

        Args:
            optimization_id: The job whose boxes to stop.
        """
        try:
            stopped = stop_job_sandboxes(
                optimization_id, local_mode=settings.local_mode, docker_bin=settings.docker_bin
            )
        except Exception as exc:  # isolation boundary: a failed sweep must not mask the job's outcome
            logger.warning("Optimization %s: sandbox sweep failed: %s", optimization_id, exc)
            return
        if not stopped:
            return
        logger.info("Optimization %s: stopped %d sandbox(es) the job left running", optimization_id, stopped)
        with contextlib.suppress(Exception):
            self._job_store.append_log(
                optimization_id,
                level="INFO",
                logger_name="core.worker",
                message=f"Stopped {stopped} sandbox(es) the job left running",
            )

    def _drain_subprocess_events(
        self,
        optimization_id: str,
        event_queue: Any,
        *,
        generation: int | None = None,
        checkpoint_tracker: dict[str, Any] | None = None,
        run_watcher: RunNotificationWatcher | None = None,
        budget_gateway: ModelGateway | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int]:
        """Drain all pending events from the subprocess queue, routing each by type.

        Handles the event types emitted by ``run_loop_job``:
        ``EVENT_PROGRESS`` → ``job_store.record_progress``; ``EVENT_LOG`` →
        ``job_store.append_log``; ``EVENT_RESULT`` → captured as the return
        value; ``EVENT_ERROR`` → captured as the error return value.  Store
        errors are swallowed so a DB hiccup cannot abort an otherwise-healthy
        optimization.

        Args:
            optimization_id: ID the events are persisted under.
            event_queue: The shared multiprocessing queue to drain.
            generation: Source worker publication epoch.
            checkpoint_tracker: Mutable checkpoint cursor that receives the best
                completed candidate for each GEPA pair.
            run_watcher: The run's in-run email watcher, fed each persisted
                progress event.
            budget_gateway: The run's trusted transport; when set, each
                optimizer bar tick is priced against the budget and carries
                the live estimate.

        Returns:
            ``(result_dict, error_dict, drained_count)`` — the first two may be
            ``None`` if the corresponding event was not present; ``drained_count``
            is the number of events consumed, used by the stall watchdog as the
            liveness signal (any event proves the child is still doing work).
        """
        result_payload: dict[str, Any] | None = None
        error_payload: dict[str, Any] | None = None
        drained_count = 0
        # One insert per drain tick instead of one per line: a sandbox run can
        # emit hundreds of events a second, and the drain already runs every tick.
        log_batch: list[dict[str, Any]] = []
        while True:
            try:
                event = event_queue.get_nowait()
            except queue.Empty:
                break
            except Exception:  # isolation boundary: a broken queue must not crash the job-processing loop
                logger.exception("Optimization %s: event queue read failed; stopping drain", optimization_id)
                break

            drained_count += 1
            event_type = event.get("type")
            if event_type == EVENT_PROGRESS:
                try:
                    metrics = event.get("metrics") or {}
                    if checkpoint_tracker is not None:
                        planned_calls = planned_calls_from_progress(metrics)
                        if planned_calls is not None:
                            checkpoint_tracker["planned_calls"] = planned_calls
                        done_calls = done_calls_from_progress(metrics)
                        if budget_gateway is not None and done_calls is not None:
                            try:
                                metrics = {
                                    **metrics,
                                    **self._pace_run_budget(
                                        optimization_id, budget_gateway, checkpoint_tracker, done_calls
                                    ),
                                }
                            except Exception:
                                logger.exception("Optimization %s: budget pace check failed", optimization_id)
                        incumbent = evaluated_incumbent_from_progress(
                            event.get("event"),
                            metrics,
                            checkpoint_tracker.get("payload", {}),
                        )
                        if incumbent is not None:
                            incumbents = checkpoint_tracker.setdefault("_incumbents", {})
                            previous = incumbents.get(-1)
                            # A minimize run's candidate events say so, and its lowest score is the incumbent (SKY-750).
                            sign = -1.0 if metrics.get("direction") == "minimize" else 1.0
                            if (
                                previous is None
                                or sign * incumbent["selection_score"] > sign * previous["selection_score"]
                            ):
                                incumbents[-1] = incumbent
                    fenced_progress = getattr(self._job_store, "record_progress_for_generation", None)
                    if generation is not None and callable(fenced_progress):
                        fenced_progress(
                            optimization_id,
                            event.get("event"),
                            metrics,
                            source_optimization_id=optimization_id,
                            generation=generation,
                        )
                    else:
                        self._job_store.record_progress(optimization_id, event.get("event"), metrics)
                    if run_watcher is not None:
                        run_watcher.observe_progress(event.get("event"), metrics)
                except Exception:
                    logger.exception("Optimization %s: failed to persist subprocess progress event", optimization_id)
            elif event_type == EVENT_LOG:
                timestamp = None
                timestamp_raw = event.get("timestamp")
                if isinstance(timestamp_raw, str):
                    try:
                        timestamp = datetime.fromisoformat(timestamp_raw)
                    except ValueError:
                        timestamp = None
                log_batch.append(
                    {
                        "level": str(event.get("level", "INFO")),
                        "logger": str(event.get("logger", "dspy")),
                        "message": str(event.get("message", "")),
                        "timestamp": timestamp,
                        **run_log.normalize(event),
                    }
                )
            elif event_type == EVENT_RESULT:
                payload = event.get("result")
                if isinstance(payload, dict):
                    result_payload = payload
            elif event_type == EVENT_TERMINAL:
                payload = event.get("outcome")
                if isinstance(payload, dict):
                    result_payload = {"_terminal_outcome": payload}
            elif event_type == EVENT_ERROR:
                payload = {
                    "error": str(event.get("error", "Unknown subprocess error")),
                    "traceback": str(event.get("traceback", "")),
                    "error_type": str(event.get("error_type", "")),
                    "failure_kind": str(event.get("failure_kind", "")),
                }
                error_payload = payload

        if log_batch:
            try:
                self._job_store.append_logs(optimization_id, log_batch)
            except Exception:
                logger.exception(
                    "Optimization %s: failed to persist %d subprocess log entries", optimization_id, len(log_batch)
                )
        return result_payload, error_payload, drained_count

    def _checkpoints_enabled(self, optimization_type: str) -> bool:
        """Return whether this job is a GEPA run on a checkpoint-capable store.

        A store without checkpoint support falls through to the existing
        restart path.

        Args:
            optimization_type: The job's optimization type.

        Returns:
            ``True`` when the run should persist and restore GEPA checkpoints.
        """
        return optimization_type == OPTIMIZATION_TYPE_BLACKBOX and hasattr(self._job_store, "save_gepa_checkpoint")

    def _prepare_gepa_dir(self, optimization_id: str) -> Path:
        """Allocate a clean worker-owned GEPA base dir, seeding a saved checkpoint for resume.

        The dir is wiped first so a stale state file from an earlier attempt of
        the same id can never trigger an unintended resume.

        Args:
            optimization_id: The job whose directory is prepared.

        Returns:
            The base path handed to the child as ``_gepa_log_dir``.

        Raises:
            ValueError: When a recovery was requested but its checkpoint is gone.
        """
        job = self._job_store.get_job(optimization_id)
        payload = job.get("payload") or {}
        base = Path(tempfile.gettempdir()) / "app-gepa" / f"{optimization_id}-g{job.get('execution_generation', 0)}"
        shutil.rmtree(base, ignore_errors=True)
        base.mkdir(parents=True, exist_ok=True)
        checkpoint = self._job_store.get_gepa_checkpoint(optimization_id)
        if checkpoint is None and (job.get("recovery") or {}).get("phase") == "resuming":
            raise ValueError("The checkpoint selected for recovery is no longer available.")
        if checkpoint is not None:
            validate_checkpoint(
                checkpoint.data,
                checkpoint.manifest,
                payload,
                job.get("code_version"),
                sandbox_image=job.get("sandbox_image"),
            )
            state_base = _gepa_state_base(base)
            state_base.mkdir(parents=True, exist_ok=True)
            (state_base / GEPA_STATE_FILENAME).write_bytes(checkpoint.data)
            logger.info(
                "Optimization %s: restored GEPA checkpoint (#%s, %d bytes) — resuming",
                optimization_id,
                checkpoint.iteration,
                checkpoint.stored_bytes,
            )
        return base

    def _persist_gepa_checkpoint(self, optimization_id: str, gepa_dir: Path, tracker: dict[str, Any]) -> None:
        """Persist the run's advanced GEPA state to the store.

        mtime-gated so the multi-MB blob is written only on genuinely new
        state. Failures are swallowed.

        Args:
            optimization_id: The running job.
            gepa_dir: The worker-owned base directory.
            tracker: Per-key cursor (``pair_index -> {"mtime","n"}``), carried
                across calls.
        """
        state_base = _gepa_state_base(gepa_dir)
        self._persist_one_checkpoint(optimization_id, state_base / GEPA_STATE_FILENAME, -1, tracker)

    def _persist_one_checkpoint(
        self, optimization_id: str, state_path: Path, pair_index: int, tracker: dict[str, Any]
    ) -> None:
        """Persist one run/pair's ``gepa_state.bin`` when its mtime has advanced.

        Args:
            optimization_id: The running job.
            state_path: Path to this run/pair's state file.
            pair_index: Always ``-1``; the store keys checkpoints by it.
            tracker: Shared cursor; this pair's ``{"mtime","n","metric_calls"}``
                sub-entry is created and updated in place.
        """
        try:
            mtime = state_path.stat().st_mtime
        except OSError:
            return
        cursor = tracker.setdefault(pair_index, {"mtime": None, "n": 0})
        if mtime == cursor.get("mtime"):
            return
        try:
            data = state_path.read_bytes()
        except OSError:
            return
        if not data:
            return
        try:
            manifest = checkpoint_manifest(
                data,
                tracker.get("payload", {}),
                tracker.get("code_version"),
                sandbox_image=tracker.get("sandbox_image"),
            )
            incumbent = tracker.get("_incumbents", {}).get(pair_index)
            if incumbent is not None:
                manifest["evaluated_incumbent"] = incumbent
            next_n = manifest["iteration"]
            self._job_store.save_gepa_checkpoint(
                optimization_id,
                data,
                next_n,
                pair_index,
                manifest=manifest,
                expected_generation=tracker.get("generation"),
            )
        except Exception:
            logger.exception("Optimization %s pair %s: failed to persist GEPA checkpoint", optimization_id, pair_index)
            return
        cursor["mtime"] = mtime
        cursor["n"] = next_n
        cursor["metric_calls"] = manifest["metric_calls"]

    def seconds_since_last_activity(self) -> float | None:
        """Return seconds since the most recent worker activity, or ``None`` if none recorded yet.

        Returns:
            Seconds since any worker last touched its activity timestamp.
        """
        with self._activity_lock:
            if not self._last_activity:
                return None
            latest = max(self._last_activity.values())
        return time.monotonic() - latest

    def dump_thread_stacks(self) -> str:
        """Return formatted stack traces of all worker threads, suitable for logging when diagnosing stuck workers.

        Returns:
            A multi-line string with the current frame of each worker thread.
        """
        frames = sys._current_frames()
        lines = []
        for thread in self._threads:
            frame = frames.get(thread.ident) if thread.ident is not None else None
            if frame:
                lines.append(f"--- {thread.name} (alive={thread.is_alive()}) ---")
                lines.extend(traceback.format_stack(frame))
            else:
                lines.append(f"--- {thread.name} (no frame, alive={thread.is_alive()}) ---")
        return "\n".join(lines)

    def threads_alive(self) -> bool:
        """Return True if the worker has at least one registered thread and every one is alive.

        Returns:
            ``True`` only when every spawned worker thread is still running.
        """
        if not self._threads:
            return False
        return all(t.is_alive() for t in self._threads)

    def cancel_job(self, optimization_id: str) -> bool:
        """Signal a job to stop. Returns True if the job was found (pending or currently running).

        Args:
            optimization_id: ID of the job to cancel.

        Returns:
            ``True`` if a pending or running job was found, ``False`` otherwise.
        """
        with self._queue_lock:
            event = self._cancel_events.get(optimization_id)
            if event:
                event.set()
            if optimization_id in self._pending_jobs:
                self._pending_jobs.remove(optimization_id)
                # Pending jobs never reach _mark_job_done; clean up event here.
                self._cancel_events.pop(optimization_id, None)
                return True
        return event is not None

    def queue_size(self) -> int:
        """Return the number of jobs waiting to be processed.

        Returns:
            Length of the pending queue at the moment the lock is held.
        """
        with self._queue_lock:
            return len(self._pending_jobs)

    def active_jobs(self) -> int:
        """Return the number of jobs currently being processed.

        Returns:
            Size of the processing set at the moment the lock is held.
        """
        with self._queue_lock:
            return len(self._processing_jobs)

    def thread_count(self) -> int:
        """Return the number of registered worker threads (alive or finished).

        Returns:
            Length of the internal thread list.
        """
        return len(self._threads)


_worker: BackgroundWorker | None = None
_worker_lock = threading.Lock()


def get_worker(
    job_store: JobStore,
    pending_optimization_ids: list | None = None,
) -> BackgroundWorker:
    """Return the module-level singleton ``BackgroundWorker``, creating it if needed.

    If the current singleton is missing or its threads have died a new worker is
    constructed from ``settings.worker_threads`` / ``settings.worker_poll_interval``
    and started. With the DB-backed claim queue, ``pending_optimization_ids``
    is no longer required — pending rows are picked up automatically by the
    next claim — but the parameter is preserved (and used as a local hint) so
    callers don't have to coordinate the upgrade.

    Args:
        job_store: Backend used by the worker to persist job state.
        pending_optimization_ids: Optional local hint for jobs already known
            to be pending (eg. recovered on the same pod's restart).

    Returns:
        The module-level worker singleton.
    """
    global _worker

    with _worker_lock:
        if _worker is None or not _worker.threads_alive():
            num_workers = settings.worker_threads
            poll_interval = settings.worker_poll_interval
            if settings.local_mode and settings.local_sandbox_provider == "apple_container":
                # Only the first worker of the process runs before any box opens; a
                # killed backend leaves its job VMs holding memory and CPU (SKY-1128).
                if _worker is None:
                    remove_orphan_container_sandboxes(settings.container_bin)
            elif settings.local_mode:
                # The same for Docker on Windows; without it they run until their lifetime ends (SKY-1472).
                if _worker is None:
                    remove_orphan_docker_sandboxes(settings.docker_bin)
                # A killed backend leaves setup networks behind; each holds a /16
                # of Docker's small pool, so clear idle ones before any box opens.
                remove_idle_sandbox_networks(settings.docker_bin)
            _worker = BackgroundWorker(
                job_store=job_store,
                num_workers=num_workers,
                poll_interval=poll_interval,
            )
            _worker.start()
            for optimization_id in pending_optimization_ids or []:
                _worker.enqueue_job(optimization_id)

    return _worker


def reset_worker_for_tests(timeout: float = 5.0) -> None:
    """Stop and clear the module-level worker singleton (test-only helper).

    Calls ``stop`` on the existing singleton (swallowing any shutdown error so
    the next test is not blocked) and then resets the module-level reference to
    ``None`` so the next ``get_worker`` call constructs a fresh instance.

    Args:
        timeout: Seconds shared across worker thread joins during shutdown.
    """
    global _worker
    with _worker_lock:
        if _worker is not None:
            try:
                _worker.stop(timeout=timeout)
            except Exception:  # isolation boundary: a failing shutdown must not block subsequent tests
                logger.exception("Failed to stop global worker during test reset")
        _worker = None
