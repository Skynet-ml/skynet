"""Logging and metrics setup for the API process.

Three concerns live here:

* :func:`configure_logging` switches between a human-readable formatter and
  a JSON formatter based on the ``LOG_FORMAT`` env var. JSON output is what
  shipping log aggregators (Loki, Splunk, Elastic) expect; the human format
  is what developers want during local runs. Pod identity and the per-
  request id (when known) are stamped on every record so logs collected
  from many replicas stay traceable.

* :func:`install_metrics` mounts a Prometheus-compatible ``/metrics``
  endpoint via ``prometheus-fastapi-instrumentator``. The dependency is
  imported lazily so the backend still boots in environments where the
  wheel isn't installed.

* :func:`install_request_id_middleware` adds a tiny ASGI middleware that
  reads the inbound ``X-Request-ID`` header (or generates a UUID4),
  publishes it on a :class:`contextvars.ContextVar`, and echoes it back in
  the response. The logging filter picks the contextvar up so log lines
  emitted while serving the request — including from the worker thread
  pool when it inherits the same context — share a single id.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any

from fastapi import FastAPI
from sqlalchemy import text
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..billing.budgets import BudgetService
from ..billing.model_reconciliation import OpenRouterUsageReconciler
from ..billing.operation_pricing import json_fingerprint
from ..billing.vercel_reconciliation import VercelSessionUsageClient, VercelUsageReconciler
from ..config import settings
from ..constants import (
    PAYLOAD_OVERVIEW_MODEL_NAME,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_OPTIMIZER_NAME,
    PAYLOAD_OVERVIEW_TOKEN_SOURCE,
)
from ..notifications import notify_job_completed
from ..remote_control.registry import purge_old_audit
from ..sandbox import sync_bridge
from ..sandbox.providers.vercel import VercelEnvironment
from ..service_gateway.agents.chat_box_hold import settle_lost_holds
from ..service_gateway.agents.chat_environment_setup import drop_old_copies
from ..service_gateway.agents.chat_storage_hold import settle_ended_storage
from ..service_gateway.agents.chat_workspace import VercelSnapshots
from ..service_gateway.agents.vendor_count_store import purge_old_counts
from ..storage.account_files import move_skill_archives, sweep_orphans
from ..storage.usage import purge_expired_staged_datasets
from ..telemetry import record_server_event
from ..telemetry.run_outcome import failed_properties
from .account_export_job import sweep_exports
from .alerts import install_alert_log_handler
from .routers.agent_history import purge_stale_conversations

# python-json-logger ships its formatter under two different names depending
# on the wheel version available in the local artifactory. Prefer the new
# location, fall back to the old one, and degrade to text logging when neither
# import resolves so the backend still boots.
try:
    from pythonjsonlogger.json import JsonFormatter as _JsonFormatter
except ImportError:
    try:
        from pythonjsonlogger.jsonlogger import JsonFormatter as _JsonFormatter  # type: ignore[no-redef]
    except ImportError:
        _JsonFormatter = None  # type: ignore[assignment]

# prometheus-fastapi-instrumentator is optional in environments where the wheel
# hasn't been mirrored — degrade ``/metrics`` to a no-op there.
try:
    from prometheus_fastapi_instrumentator import Instrumentator as _Instrumentator
except ImportError:
    _Instrumentator = None  # type: ignore[assignment]

try:
    from prometheus_client import REGISTRY as _REGISTRY
    from prometheus_client import Gauge as _Gauge
except ImportError:
    _Gauge = None  # type: ignore[assignment]
    _REGISTRY = None  # type: ignore[assignment]


def _make_gauge(name: str, documentation: str) -> Any:
    """Create a Prometheus gauge, reusing the live one when already registered.

    The module is reloaded in tests via ``importlib.reload``, which re-executes
    module-level statements. Prometheus's global registry rejects duplicate
    metric names, so a naive ``Gauge(...)`` call raises on the second import.
    This helper looks the collector up first and returns the existing one when
    present.

    Args:
        name: Prometheus metric name.
        documentation: Help text shown on ``/metrics``.

    Returns:
        The shared :class:`prometheus_client.Gauge` instance, or ``None`` when
        ``prometheus-client`` isn't installed.
    """
    if _Gauge is None:
        return None
    if _REGISTRY is not None:
        existing = _REGISTRY._names_to_collectors.get(name)
        if existing is not None:
            return existing
    return _Gauge(name, documentation)


logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
QUEUE_METRICS_REFRESH_SECONDS = 5.0
# Postgres pg_try_advisory_lock takes a bigint. Each constant is a stable,
# fleet-wide key for a specific cross-replica gate.
#
# ``ORPHAN_SWEEP`` — leader election for the periodic orphan-recovery sweeper.
# ``STARTUP_WORK`` — one-pod-only gate for idempotent startup tasks (schema
# touch-ups, embedding backfill/purge) so a rolling deploy of N replicas runs
# the work once, not N times.
ORPHAN_SWEEP_LOCK_KEY = 742137000001
STARTUP_WORK_LOCK_KEY = 742137000002
STALE_CONVERSATION_SWEEP_LOCK_KEY = 742137000003
STAGED_DATASET_SWEEP_LOCK_KEY = 742137000004
TOKENIZER_JOB_LOCK_KEY = 742137000011
# A hold that leaves the ledger without settling never sends the "settled"
# result that drops its entry, so the memory evicts on its own.
PENDING_REASON_MEMORY_LIMIT = 1000
_LITELLM_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")
_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

_jobs_pending_gauge = _make_gauge("skynet_jobs_pending", "Number of Skynet jobs waiting to be claimed")
_queue_age_gauge = _make_gauge("skynet_queue_age_seconds", "Age in seconds of the oldest pending Skynet job")


def _resolve_pod_name() -> str:
    """Return the best-effort pod identity used to enrich log records.

    Returns:
        The Kubernetes pod name from the ``POD_NAME`` env var when present,
        otherwise the OS hostname.
    """
    return os.environ.get("POD_NAME") or socket.gethostname()


_POD_NAME = _resolve_pod_name()


def get_request_id() -> str:
    """Return the request id bound to the current context.

    Returns:
        The id set by the middleware for the current request, or the
        sentinel ``"-"`` outside of any request (e.g. on startup).
    """
    return _request_id_ctx.get()


class _McpRequestLineFilter(logging.Filter):
    """Drop the line that the MCP library writes for each request."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Refuse the per-request line and keep every other record.

        The same logger also writes, at ``INFO``, the Python warnings that a
        tool call raises, so a higher level would hide them.

        Args:
            record: A record of the MCP low-level server logger.

        Returns:
            ``False`` for the per-request line, ``True`` for all other records.
        """
        return record.msg != "Processing request of type %s"


# One shared instance: ``addFilter`` skips a filter that the logger already has.
_mcp_request_line_filter = _McpRequestLineFilter()


class _ContextFilter(logging.Filter):
    """Inject pod name and current request id onto every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach ``record.pod`` and ``record.request_id`` so formatters can read them.

        Args:
            record: The log record about to be formatted.

        Returns:
            ``True`` so the record continues through the handler chain.
        """
        record.pod = _POD_NAME
        record.request_id = _request_id_ctx.get()
        return True


class _HealthProbeFilter(logging.Filter):
    """Drop the access lines of healthy ``/health`` probes."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Refuse a ``200`` answer on ``/health`` and keep every other record.

        Args:
            record: A ``uvicorn.access`` record; Uvicorn passes the client,
                method, path with query, HTTP version and status as arguments.

        Returns:
            ``False`` for a healthy probe, ``True`` for all other records.
        """
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        return not (args[4] == 200 and str(args[2]).partition("?")[0] == "/health")


# One shared instance: ``addFilter`` skips a filter that the logger already has.
_health_probe_filter = _HealthProbeFilter()


class _ExportTokenFilter(logging.Filter):
    """Keep the token of an account export link out of the access lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Remove the query from the line of an export download.

        Args:
            record: A ``uvicorn.access`` record, as :class:`_HealthProbeFilter` gets it.

        Returns:
            ``True``: the line stays, without its query.
        """
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            path = str(args[2]).partition("?")[0]
            if path.rstrip("/").endswith("/account/export/file"):
                record.args = (*args[:2], path, *args[3:])
        return True


_export_token_filter = _ExportTokenFilter()


def _build_text_handler() -> logging.Handler:
    """Build a stream handler that writes the human-readable text format.

    Returns:
        A :class:`logging.StreamHandler` with the context filter and the
        human-readable formatter installed.
    """
    handler = logging.StreamHandler()
    handler.addFilter(_ContextFilter())
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s pod=%(pod)s rid=%(request_id)s] %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    return handler


def _build_json_handler() -> logging.Handler:
    """Build a stream handler that writes JSON-formatted records.

    Falls back to :func:`_build_text_handler` after a single warning when
    ``python-json-logger`` is not installed.

    Returns:
        A :class:`logging.StreamHandler` whose formatter renders each record
        as a JSON object with stable ``timestamp``, ``level``, ``logger``,
        ``pod``, ``request_id`` and ``message`` keys.
    """
    if _JsonFormatter is None:
        logger.warning("python-json-logger not installed; falling back to text logs")
        return _build_text_handler()
    handler = logging.StreamHandler()
    handler.addFilter(_ContextFilter())
    handler.setFormatter(
        _JsonFormatter(
            "%(asctime)s %(levelname)s %(name)s %(pod)s %(request_id)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
            rename_fields={
                "asctime": "timestamp",
                "levelname": "level",
                "name": "logger",
            },
        )
    )
    return handler


def configure_logging() -> None:
    """Configure root logging for the FastAPI backend.

    Reads two env vars:

    * ``LOG_LEVEL`` — DEBUG/INFO/WARNING/ERROR/CRITICAL (default ``INFO``).
    * ``LOG_FORMAT`` — ``json`` or ``text`` (default ``text``).

    Unless ``LOG_LEVEL`` is ``DEBUG``, the LiteLLM lines for each model call
    and the MCP line for each request are dropped.

    Existing handlers (e.g. one installed by Uvicorn or pytest at import
    time) are removed so log output has a single, predictable shape. When
    ``ALERT_WEBHOOK_URL`` is set, an :class:`~core.api.alerts.AlertLogHandler`
    is also attached so records at or above ``ALERT_MIN_LEVEL`` are forwarded
    to the chat webhook. Access lines of healthy ``/health`` probes are dropped,
    and the line of an account export download loses its query, which holds a token.
    """
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    if level > logging.DEBUG:
        # LiteLLM writes its INFO lines for each model call. Only the level changes: its handlers must stay.
        for name in _LITELLM_LOGGERS:
            logging.getLogger(name).setLevel(max(level, logging.WARNING))
        logging.getLogger("mcp.server.lowlevel.server").addFilter(_mcp_request_line_filter)
    log_format = os.environ.get("LOG_FORMAT", "text").lower()

    handler = _build_json_handler() if log_format == "json" else _build_text_handler()

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    install_alert_log_handler(root)
    # On the logger, not a handler: Uvicorn replaces the handlers of this logger when it starts.
    logging.getLogger("uvicorn.access").addFilter(_health_probe_filter)
    logging.getLogger("uvicorn.access").addFilter(_export_token_filter)


def install_metrics(app: FastAPI) -> None:
    """Mount a Prometheus ``/metrics`` endpoint on ``app`` when the dep is present.

    Falls back to a single warning and leaves the app untouched when
    ``prometheus-fastapi-instrumentator`` is not installed, so the backend
    keeps booting in environments where the dep wheel hasn't been mirrored.

    Args:
        app: The FastAPI application to instrument. The ``/metrics`` route
            is registered in-place.
    """
    if _Instrumentator is None:
        logger.warning("prometheus-fastapi-instrumentator not installed; /metrics disabled")
        return
    _Instrumentator(
        should_group_status_codes=False,
        should_ignore_untemplated=True,
        excluded_handlers=["/health", "/metrics"],
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


class QueueMetricsRefresher:
    """Refresh cached queue-depth gauges from the job store."""

    def __init__(self, job_store: Any, interval_seconds: float = QUEUE_METRICS_REFRESH_SECONDS) -> None:
        """Initialize the refresher.

        Args:
            job_store: Store exposing ``get_queue_metrics()``.
            interval_seconds: Seconds between DB reads.
        """
        self._job_store = job_store
        self._interval_seconds = max(1.0, interval_seconds)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background refresh loop after one immediate refresh."""
        if _jobs_pending_gauge is None or _queue_age_gauge is None:
            logger.warning("prometheus-client not installed; queue gauges disabled")
            return
        self.refresh_once()
        self._thread = threading.Thread(target=self._run, name="queue-metrics-refresher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background refresh loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def refresh_once(self) -> None:
        """Read queue metrics once and update the cached gauges."""
        if _jobs_pending_gauge is None or _queue_age_gauge is None:
            return
        try:
            pending_count, queue_age_seconds = self._job_store.get_queue_metrics()
        except AttributeError:
            pending_count = int(self._job_store.count_jobs(status="pending"))
            queue_age_seconds = 0.0
        except Exception:
            logger.warning("Queue metrics refresh failed", exc_info=True)
            return
        _jobs_pending_gauge.set(pending_count)
        _queue_age_gauge.set(queue_age_seconds)

    def _run(self) -> None:
        """Run the refresh loop until stopped."""
        while not self._stop_event.wait(self._interval_seconds):
            self.refresh_once()


def start_queue_metrics_refresher(job_store: Any) -> QueueMetricsRefresher:
    """Start and return the queue metrics refresher for ``job_store``.

    Args:
        job_store: Store used to read pending queue metrics.

    Returns:
        The started refresher; callers should invoke ``stop()`` during shutdown.
    """
    refresher = QueueMetricsRefresher(job_store)
    refresher.start()
    return refresher


@contextmanager
def advisory_lock(engine: Any, key: int) -> Iterator[bool]:
    """Best-effort Postgres advisory lock for cross-replica work serialization.

    On PostgreSQL, attempts ``pg_try_advisory_lock(key)`` on a dedicated
    connection and yields whether the lock was acquired. The lock is released
    via ``pg_advisory_unlock`` on context exit. The caller is expected to gate
    its work on the yielded boolean — peer pods that lost the race should
    treat the leader's run as authoritative and skip.

    On non-PostgreSQL dialects (tests / SQLite) the function is a no-op that
    yields ``True`` so single-process callers run the work unconditionally.

    Args:
        engine: SQLAlchemy engine used to source the lock-holding connection.
        key: Stable ``bigint`` lock identifier; see the module-level constants.

    Yields:
        ``True`` when this replica won the lock (and should do the work),
        ``False`` when a peer already holds it.
    """
    if engine is None or engine.dialect.name != "postgresql":
        yield True
        return
    with engine.connect() as conn:
        acquired = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar())
        conn.commit()
        try:
            yield acquired
        finally:
            if acquired:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                conn.commit()


class OrphanRecoverySweeper:
    """Periodically requeue or fail jobs whose worker lease expired.

    The startup-only sweep in :func:`backend.core.api.app.lifespan` only fires
    once. If a worker dies mid-job after the fleet has booted, the lease ticks
    down but nothing scans for the dropped row until the next restart. This
    sweeper closes that gap by running ``recover_orphaned_jobs`` on a schedule
    in every backend replica. Leader election uses a Postgres advisory lock so
    only one replica per tick actually performs the work — peers fall through
    cheaply when ``pg_try_advisory_lock`` returns false.

    On non-PostgreSQL dialects (tests / SQLite) the lock check is skipped and
    the sweep runs unconditionally; tests run single-threaded so there is no
    race to mediate.
    """

    def __init__(self, job_store: Any, interval_seconds: float | None = None) -> None:
        """Initialize the sweeper.

        Args:
            job_store: Store exposing ``recover_orphaned_jobs()`` and ``engine``.
            interval_seconds: Override for the polling interval; defaults to
                ``settings.orphan_sweep_interval_seconds``.
        """
        self._job_store = job_store
        resolved = interval_seconds if interval_seconds is not None else settings.orphan_sweep_interval_seconds
        self._interval_seconds = max(5.0, float(resolved))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._vercel_reconciliation_cursor: str | None = None
        self._model_reconciliation_cursor: str | None = None
        self._logged_pending_reasons: dict[str, str] = {}

    def start(self) -> None:
        """Start the background sweep loop."""
        self._thread = threading.Thread(target=self._run, name="orphan-recovery-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweep loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def sweep_once(self) -> int:
        """Run one orphan-recovery pass, then tell owners about the runs it ended.

        The notifications also cover runs that the boot-time sweep ended in
        this process, so they go out even when a peer wins the lock.

        Returns:
            The number of orphans handled by the sweep, or ``0`` if this
            replica did not win the advisory lock (peer is sweeping).
        """
        try:
            return self._recover_orphans()
        finally:
            self._notify_ended_orphans()

    def _recover_orphans(self) -> int:
        """Acquire the leader-election lock and run one orphan-recovery pass.

        Returns:
            The number of orphans handled by the sweep, or ``0`` if this
            replica did not win the advisory lock (peer is sweeping).
        """
        engine = getattr(self._job_store, "engine", None)
        if engine is None or engine.dialect.name != "postgresql":
            try:
                recovered = int(self._job_store.recover_orphaned_jobs())
                self._reconcile_sandbox_usage(engine)
                return recovered
            except Exception:
                logger.warning("Orphan recovery sweep failed", exc_info=True)
                return 0
        try:
            with engine.begin() as conn:
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"),
                    {"k": ORPHAN_SWEEP_LOCK_KEY},
                ).scalar()
                if not acquired:
                    return 0
                recovered = int(self._job_store.recover_orphaned_jobs())
                self._reconcile_sandbox_usage(engine)
                return recovered
        except Exception:
            logger.warning("Orphan recovery sweep failed", exc_info=True)
            return 0

    def _notify_ended_orphans(self) -> None:
        """Send the failure or stop notification and outcome event for each run a sweep ended.

        A worker that stops a run itself sends these; a run that the sweep
        ends has no worker left to do it.
        """
        take = getattr(self._job_store, "take_ended_orphans", None)
        if take is None:
            return
        for optimization_id, generation in take():
            try:
                # The owner can resume a stopped run before this pass; the
                # fence leaves its notification to the worker that runs it.
                job = self._job_store.claim_ended_orphan_notification(optimization_id, generation)
                if job is None:
                    continue
                username = job.get("username") or ""
                status = job.get("status") or "failed"
                notify_job_completed(optimization_id, username, status, message=job.get("message"))
                overview = job.get("payload_overview") or {}
                properties: dict[str, Any] = {
                    "status": status,
                    "optimization_type": overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE),
                    "optimizer": overview.get(PAYLOAD_OVERVIEW_OPTIMIZER_NAME),
                    "model": overview.get(PAYLOAD_OVERVIEW_MODEL_NAME),
                    "token_source": overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCE),
                }
                if status == "failed":
                    properties.update(failed_properties(None, None))
                record_server_event(
                    getattr(self._job_store, "engine", None),
                    username=username or None,
                    name="run_stopped" if status == "stopped" else "run_failed",
                    properties=properties,
                )
            except Exception:
                logger.warning("Could not notify the owner of ended orphan %s", optimization_id, exc_info=True)

    def _reconcile_sandbox_usage(self, engine: Any) -> None:
        """Reconcile a bounded page under the existing recovery leader's lease.

        Args:
            engine: Shared ledger database, absent for local stores without billing.
        """
        if engine is None:
            return
        self._reconcile_model_usage(engine)
        try:
            images = VercelSnapshots() if settings.vercel_token and settings.vercel_team_id else None
            if ended := settle_lost_holds(engine, images=images):
                logger.info("Ended the wallet holds of %d lost chat sandbox(es)", ended)
        except Exception as error:
            logger.warning("Lost chat sandbox holds were not ended: %s", type(error).__name__)
        try:
            if ended := settle_ended_storage(engine):
                logger.info("Settled the storage of %d ended chat sandbox image(s)", ended)
        except Exception as error:
            logger.warning("Ended chat sandbox images were not settled: %s", type(error).__name__)
        if not settings.vercel_token or not settings.vercel_team_id:
            return
        try:
            if dropped := drop_old_copies(engine):
                logger.info("Deleted %d old saved chat environment(s)", dropped)
        except Exception as error:
            logger.warning("Old saved chat environments were not deleted: %s", type(error).__name__)
        try:
            reader = VercelSessionUsageClient(settings.vercel_token.get_secret_value(), str(settings.vercel_team_id))
            page = VercelUsageReconciler(
                BudgetService(engine=engine), reader, partial(sync_bridge.run, VercelEnvironment.end_snapshot)
            ).sweep(limit=4, after_id=self._vercel_reconciliation_cursor)
            self._vercel_reconciliation_cursor = page.next_cursor
            self._log_pending_reasons("Vercel", page.results)
            settled = sum(result.state == "settled" for result in page.results)
            if settled:
                logger.info("Reconciled final usage for %d covered Vercel session(s)", settled)
        except Exception:
            logger.warning("Vercel usage reconciliation failed; coverage remains held", exc_info=True)

    def _reconcile_model_usage(self, engine: Any) -> None:
        """Resolve managed model usage only under its original credential identity.

        Args:
            engine: Shared ledger database.
        """

        def resolve_key(username: str, digest: str) -> str | None:
            """Return the current managed credential only when its original digest matches.

            Args:
                username: Ledger owner; BYOK lookup is not enabled here.
                digest: Original admission credential fingerprint.

            Returns:
                Matching managed credential, or None after rotation or for another key.
            """
            key = settings.openrouter_api_key.get_secret_value() if settings.openrouter_api_key else None
            return key if key is not None and json_fingerprint(key) == digest else None

        try:
            page = OpenRouterUsageReconciler(BudgetService(engine=engine), resolve_key).sweep(
                limit=4, after_id=self._model_reconciliation_cursor
            )
            self._model_reconciliation_cursor = page.next_cursor
            self._log_pending_reasons("Model", page.results)
            settled = sum(result.state == "settled" for result in page.results)
            if settled:
                logger.info("Reconciled final usage for %d covered model request(s)", settled)
        except Exception:
            logger.warning("Model usage reconciliation failed; coverage remains held", exc_info=True)

    def _log_pending_reasons(self, kind: str, results: Any) -> None:
        """Log why each unsettled hold stays pending, once per operation and reason.

        Args:
            kind: Label that starts the log line, for example "Vercel" or "Model".
            results: Reconciliation results from one sweep page.
        """
        for result in results:
            if result.state == "settled":
                self._logged_pending_reasons.pop(result.operation_id, None)
                continue
            if not result.reason or self._logged_pending_reasons.get(result.operation_id) == result.reason:
                continue
            logger.info("%s usage for operation %s stays pending: %s", kind, result.operation_id, result.reason)
            self._logged_pending_reasons.pop(result.operation_id, None)
            self._logged_pending_reasons[result.operation_id] = result.reason
            if len(self._logged_pending_reasons) > PENDING_REASON_MEMORY_LIMIT:
                del self._logged_pending_reasons[next(iter(self._logged_pending_reasons))]

    def _run(self) -> None:
        """Run the sweep loop until stopped."""
        while not self._stop_event.wait(self._interval_seconds):
            self.sweep_once()


def start_orphan_recovery_sweeper(job_store: Any) -> OrphanRecoverySweeper:
    """Start and return the orphan-recovery sweeper for ``job_store``.

    Args:
        job_store: Store used to recover orphaned jobs.

    Returns:
        The started sweeper; callers should invoke ``stop()`` during shutdown.
    """
    sweeper = OrphanRecoverySweeper(job_store)
    sweeper.start()
    return sweeper


class StaleConversationSweeper:
    """Periodically delete unpinned agent conversations past the staleness threshold.

    The thread polls at ``settings.stale_conversation_sweep_interval_seconds``
    (default 24 h). The actual purge is a small bounded ``DELETE`` so a long
    interval is fine — the goal is "users don't have to manage stale threads",
    not "react in seconds." Leader election uses a Postgres advisory lock so
    only one replica per tick actually deletes; peers fall through cheaply.

    On non-PostgreSQL dialects (tests / SQLite) the lock check is skipped and
    the sweep runs unconditionally.
    """

    def __init__(self, engine: Any, interval_seconds: float | None = None) -> None:
        """Initialize the sweeper.

        Args:
            engine: SQLAlchemy engine the conversations table is bound to.
            interval_seconds: Override for the polling interval; defaults to
                ``settings.stale_conversation_sweep_interval_seconds``.
        """
        self._engine = engine
        resolved = (
            interval_seconds if interval_seconds is not None else settings.stale_conversation_sweep_interval_seconds
        )
        self._interval_seconds = max(60.0, float(resolved))
        self._threshold_days = int(settings.stale_conversation_threshold_days)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background sweep loop."""
        self._thread = threading.Thread(target=self._run, name="stale-conversation-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweep loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def sweep_once(self) -> int:
        """Acquire the leader-election lock and run one stale-conversation pass.

        Returns:
            The number of conversations deleted by the sweep, or ``0`` if this
            replica did not win the advisory lock (peer is sweeping).
        """
        if self._engine is None:
            return 0
        if self._engine.dialect.name != "postgresql":
            try:
                return purge_stale_conversations(self._engine, threshold_days=self._threshold_days)
            except Exception:
                logger.warning("Stale conversation sweep failed", exc_info=True)
                return 0
        try:
            with self._engine.begin() as conn:
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"),
                    {"k": STALE_CONVERSATION_SWEEP_LOCK_KEY},
                ).scalar()
                if not acquired:
                    return 0
            return purge_stale_conversations(self._engine, threshold_days=self._threshold_days)
        except Exception:
            logger.warning("Stale conversation sweep failed", exc_info=True)
            return 0

    def _run(self) -> None:
        """Run the sweep loop until stopped."""
        # Run once immediately so a fresh process drains accumulated staleness
        # without waiting a full interval (default 24 h is too long for that).
        self.sweep_once()
        while not self._stop_event.wait(self._interval_seconds):
            self.sweep_once()


def start_stale_conversation_sweeper(engine: Any) -> StaleConversationSweeper:
    """Start and return the stale-conversation sweeper bound to ``engine``.

    Args:
        engine: SQLAlchemy engine the conversations table is bound to.

    Returns:
        The started sweeper; callers should invoke ``stop()`` during shutdown.
    """
    sweeper = StaleConversationSweeper(engine)
    sweeper.start()
    return sweeper


class StagedDatasetSweeper:
    """Periodically delete abandoned wizard staged-dataset rows past their TTL.

    A staged row parks a wizard upload server-side; a successful submit evicts
    it, but a wizard abandoned before submit leaves the row orphaned. The thread
    polls at ``settings.staged_dataset_sweep_interval_seconds`` (default 5 min)
    and deletes rows older than ``settings.staged_dataset_ttl_seconds`` (default
    10 min). The human submit posts rows inline and an agent submit-by-id
    consumes a row within seconds of staging, so the TTL never races a live
    submit. Leader election uses a Postgres advisory lock so only one replica
    per tick deletes; peers fall through cheaply.

    On non-PostgreSQL dialects (tests / SQLite) the lock check is skipped and
    the sweep runs unconditionally.

    Each later pass also moves skill archives out of the database and deletes
    account files that no row needs (SKY-1756). The first pass does not: a
    server of the older release can still run then, and it reads an archive
    only from its row.
    """

    def __init__(self, engine: Any, interval_seconds: float | None = None) -> None:
        """Initialize the sweeper.

        Args:
            engine: SQLAlchemy engine the ``agent_staged_datasets`` table is on.
            interval_seconds: Override for the polling interval; defaults to
                ``settings.staged_dataset_sweep_interval_seconds``.
        """
        self._engine = engine
        resolved = interval_seconds if interval_seconds is not None else settings.staged_dataset_sweep_interval_seconds
        self._interval_seconds = max(60.0, float(resolved))
        self._ttl_seconds = int(settings.staged_dataset_ttl_seconds)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background sweep loop."""
        self._thread = threading.Thread(target=self._run, name="staged-dataset-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweep loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def sweep_once(self) -> int:
        """Acquire the leader-election lock, run one staged-dataset TTL pass, and delete old token counts and audit rows.

        Returns:
            The number of staged rows deleted by the sweep, or ``0`` if this
            replica did not win the advisory lock (peer is sweeping).
        """
        if self._engine is None:
            return 0
        if self._engine.dialect.name != "postgresql":
            try:
                purged = purge_expired_staged_datasets(self._engine, max_age_seconds=self._ttl_seconds)
                purge_old_counts(self._engine)
                purge_old_audit(self._engine)
                return purged
            except Exception:
                logger.warning("Staged dataset sweep failed", exc_info=True)
                return 0
        try:
            with self._engine.begin() as conn:
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"),
                    {"k": STAGED_DATASET_SWEEP_LOCK_KEY},
                ).scalar()
                if not acquired:
                    return 0
            purged = purge_expired_staged_datasets(self._engine, max_age_seconds=self._ttl_seconds)
            purge_old_counts(self._engine)
            purge_old_audit(self._engine)
            return purged
        except Exception:
            logger.warning("Staged dataset sweep failed", exc_info=True)
            return 0

    def sweep_account_files(self) -> None:
        """Move skill archives to the object store, and delete old exports and objects without a row.

        Two servers can do this at the same time, because each step checks its row again.
        """
        if self._engine is None:
            return
        for step in (move_skill_archives, sweep_exports, sweep_orphans):
            try:
                step(self._engine)
            except Exception:
                logger.warning("Account file sweep failed", exc_info=True)

    def _run(self) -> None:
        """Run the sweep loop until stopped."""
        # Run once immediately so a fresh process drains rows abandoned while it
        # was down without waiting a full interval.
        self.sweep_once()
        while not self._stop_event.wait(self._interval_seconds):
            self.sweep_once()
            self.sweep_account_files()


def start_staged_dataset_sweeper(engine: Any) -> StagedDatasetSweeper:
    """Start and return the staged-dataset TTL sweeper bound to ``engine``.

    Args:
        engine: SQLAlchemy engine the ``agent_staged_datasets`` table is on.

    Returns:
        The started sweeper; callers should invoke ``stop()`` during shutdown.
    """
    sweeper = StagedDatasetSweeper(engine)
    sweeper.start()
    return sweeper


class EventLoopLagMonitor:
    """Diagnostic: measure asyncio event-loop scheduling lag.

    A coroutine that ``await``\\s only on IO returns control to the loop
    promptly; a coroutine that runs sync CPU between awaits holds the loop and
    delays every other task. This monitor schedules itself every
    ``interval_seconds`` and records the gap between when the next tick was
    scheduled and when it actually fired. Sustained gaps above
    ``threshold_ms`` indicate blocking — the kind that multi-worker uvicorn
    would parallelize at the cost of breaking in-process MCP sessions.

    Gated by ``settings.event_loop_lag_monitor_enabled``; off by default so
    prod pods don't run the extra task. Intended as a short diagnostic run,
    not a permanent metric.
    """

    def __init__(
        self,
        interval_seconds: float = 0.05,
        threshold_ms: float | None = None,
    ) -> None:
        """Initialize the monitor.

        Args:
            interval_seconds: How often to wake and sample. 50 ms is short
                enough to catch sub-second blocks without measurable cost.
            threshold_ms: Override for the warn threshold; defaults to
                ``settings.event_loop_lag_threshold_ms``.
        """
        self._interval = float(interval_seconds)
        resolved = threshold_ms if threshold_ms is not None else settings.event_loop_lag_threshold_ms
        self._threshold = float(resolved) / 1000.0
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Schedule the monitor task on the current running loop."""
        self._task = asyncio.create_task(self._run(), name="event-loop-lag-monitor")

    def stop(self) -> None:
        """Cancel the monitor task; safe to call when not running."""
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def _run(self) -> None:
        """Sample loop lag forever; warn when a sample exceeds the threshold."""
        loop = asyncio.get_running_loop()
        expected = loop.time() + self._interval
        try:
            while True:
                await asyncio.sleep(self._interval)
                now = loop.time()
                lag = now - expected
                if lag > self._threshold:
                    logger.warning(
                        "event loop lag: %.0fms (a handler is doing sync CPU work)",
                        lag * 1000,
                    )
                expected = now + self._interval
        except asyncio.CancelledError:
            return


def start_event_loop_lag_monitor() -> EventLoopLagMonitor:
    """Start and return an event-loop lag monitor on the current loop.

    Returns:
        The started monitor; callers should invoke ``stop()`` during shutdown.
    """
    monitor = EventLoopLagMonitor()
    monitor.start()
    return monitor


class RequestIDMiddleware:
    """Bind a stable request id to every request for log correlation.

    Pure ASGI (not ``BaseHTTPMiddleware``) so it never buffers the response
    body. ``BaseHTTPMiddleware`` re-emits responses through an internal memory
    stream, which corrupts long-lived ``StreamingResponse``/SSE framing when the
    client disconnects — uvicorn/h11 then raises ``Too much data for declared
    Content-Length``. Header-only work belongs in pure ASGI middleware.
    """

    def __init__(self, app: ASGIApp, header_name: str = REQUEST_ID_HEADER) -> None:
        """Wrap ``app`` so each request has a request id bound on a ContextVar.

        Args:
            app: The downstream ASGI application.
            header_name: Inbound and outbound header name carrying the id.
        """
        self.app = app
        self._header_name = header_name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Mint/propagate the request id and stamp it on the response start.

        Non-HTTP scopes (lifespan, websocket) pass straight through unstamped.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = Headers(scope=scope).get(self._header_name)
        request_id = incoming or uuid.uuid4().hex
        token = _request_id_ctx.set(request_id)

        async def send_with_id(message: Message) -> None:
            """Attach this request's identifier before forwarding the ASGI message."""
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[self._header_name] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            _request_id_ctx.reset(token)


def install_request_id_middleware(app: FastAPI) -> None:
    """Install :class:`RequestIDMiddleware` on ``app``.

    Args:
        app: The FastAPI application to instrument.
    """
    app.add_middleware(RequestIDMiddleware)
