"""PostgreSQL database backend for job storage.

Provides RemoteDBJobStore for persisting job state to a PostgreSQL database.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import logging
import threading
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from urllib.parse import urlparse
from uuid import uuid4

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Text,
    TextClause,
    and_,
    case,
    column,
    create_engine,
    func,
    literal,
    null,
    or_,
    select,
    text,
    true,
)
from sqlalchemy import cast as cast_column
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Query, Session, aliased, defer, load_only, sessionmaker

from .. import run_log
from ..billing.budgets import (
    USER_STOP_REASONS,
    BudgetConflictError,
    BudgetError,
    BudgetInFlightError,
    BudgetService,
)
from ..billing.signals import STOP_CAUSE
from ..config import settings
from ..constants import (
    PAYLOAD_OVERVIEW_DATASET_ROWS,
    PAYLOAD_OVERVIEW_MODEL_NAME,
    PAYLOAD_OVERVIEW_NAME,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_OPTIMIZER_NAME,
    PAYLOAD_OVERVIEW_SOURCE_DATASET_ID,
    PROGRESS_CANDIDATE,
    PROGRESS_LANE_STARTED,
    PROGRESS_REJECTED,
    STRUCTURAL_PROGRESS_EVENTS,
    TQDM_KEY_PREFIX,
    WORKER_RESTART_CAUSE,
)
from ..i18n import CANCELLATION_REASON, PAUSE_REASON
from ..sandbox.pool import CLAIMABLE_TRIAL_STATUSES, TrialClaim, TrialFingerprintError, TrialStatus
from ..worker.checkpoint_compat import (
    CheckpointCompatibilityError,
    configuration_hash,
    supports_checkpoint,
    validate_checkpoint,
    validate_checkpoint_hashes,
    worker_runtime,
)
from .agent_run_store import PostgresAgentRunStore
from .artifacts import make_storable
from .base import JobRecord, LogEntryRecord, ProgressEventRecord
from .checkpoint_store import GepaCheckpoint, PostgresCheckpointBlobStore
from .log_quota import LogQuotaGate
from .migrate import stamp_if_unadopted, upgrade_if_adopted
from .models import (
    EMBEDDING_DIM,
    ENDED_WHILE_INTERRUPTED,
    PROGRESS_EVENT_KEY_SQL,
    AgentStagedDatasetModel,
    AgentStepModel,
    Base,
    BlackboxAgentRunModel,
    ConversationEmbeddingModel,
    GepaCheckpointModel,
    ImageBuildModel,
    JobEmbeddingModel,
    JobModel,
    LogEntryModel,
    MonthlyActiveUserModel,
    OptimizationShareGrantModel,
    ProgressEventModel,
    RunCallModel,
    RunCandidateModel,
    SandboxTrialModel,
    UserModel,
    UserQuotaAuditModel,
    UserQuotaOverrideModel,
    UserStorageQuotaOverrideModel,
    progress_event_key,
)
from .run_call_store import (
    PROGRAM_EVENT_KEY,
    PostgresRunCallStore,
    close_run_candidates,
    event_candidate_key,
    reopen_run_candidates,
)
from .schema_lock import schema_bootstrap_lock
from .shard_map import MAIN, ShardMap, UnroutableRunError
from .tree_purge import delete_run_rows, mark_run_packs, purge_run_shards
from .usage import (
    StorageItem,
    StorageUsage,
    compute_user_storage,
    compute_user_storage_category_items,
    compute_user_storage_items,
    imported_job_extra_bytes,
    json_byte_size,
)

# configuration_hash of a stored payload, by the SHA-256 that PostgreSQL computes of the payload text.
# The key names the exact content, so an entry is never stale and holds no account data.
_CONFIGURATION_HASHES: dict[str, str | None] = {}
_CONFIGURATION_HASHES_MAX = 4096


def _mark_resume_budget_stop(job: JobModel) -> None:
    """Stop a resume that the remaining authorized budget cannot fund.

    The run's work ended when it lost its worker, not at this ``completed_at``.
    ``ENDED_WHILE_INTERRUPTED`` keeps that apart from a live run that used its
    whole budget, which has the same stop reason.

    Args:
        job: Locked run row to terminate.
    """
    job.status = "stopped"
    job.stop_reason = "budget_reached"
    job.result_availability = "none"
    job.terminal_evidence = {
        # The budget stops the run now, so the cause of an earlier traffic stop is no longer true.
        **{key: value for key, value in (job.terminal_evidence or {}).items() if key != STOP_CAUSE},
        "candidate_origin": None,
        "final_evaluation_completed": False,
        "final_evaluation_reason": "budget_reached",
        ENDED_WHILE_INTERRUPTED: True,
    }
    job.completed_at = datetime.now(UTC)
    job.message = "The remaining authorized budget cannot cover resuming this run."
    job.recovery = None


def _interrupted_recovery(recovery: Any, generation: Any = None) -> dict[str, Any] | None:
    """Build the marker of a run that a requeue gave up, so a later manual resume waives its crash.

    Skynet pays for the crash (SKY-406 D3): a manual resume waives the
    interrupted generation, and a run with no checkpoint restarts fresh.

    Args:
        recovery: The run's recovery marker as the requeue read it.
        generation: The interrupted budget generation that the requeue waived;
            ``None`` takes the generation of ``recovery``.

    Returns:
        The ``interrupted`` marker, or ``None`` when no interrupted generation is known.
    """
    previous = recovery if isinstance(recovery, dict) else {}
    if generation is None:
        generation = previous.get("interrupted_budget_generation")
    if generation is None:
        return None
    cause = previous.get("cause")
    return {
        "state": "interrupted",
        "interrupted_budget_generation": int(generation),
        **({"cause": cause} if cause else {}),
    }


def _leave_sweep_recovery(
    session: Session, optimization_id: str, generation: int, recovery: dict[str, Any] | None
) -> None:
    """Replace the ``recovering`` marker of a run that a requeue gave up, and commit.

    On SQLite, a status write can land between the requeue's reads and its
    claim. A write that does not pass ``ends_recovery``, such as a worker's,
    leaves the sweep's ``recovering`` marker, and the UI hides the status of a
    run whose marker says ``recovering`` (SKY-814).

    Args:
        session: The requeue's session.
        optimization_id: The run that the requeue gave up.
        generation: The generation that the requeue fenced; a run past it
            belongs to another writer, which keeps its marker.
        recovery: The marker the run keeps, from ``_interrupted_recovery``.
    """
    session.query(JobModel).filter(
        JobModel.optimization_id == optimization_id,
        JobModel.execution_generation == generation,
    ).update({JobModel.recovery: recovery}, synchronize_session=False)
    session.commit()


def _end_user_stopped_requeue(
    session: Session, optimization_id: str, generation: int, recovery: dict[str, Any] | None, reason: str
) -> None:
    """Give up a requeue to the user's cancel or pause, write the user's status, and commit.

    The route closes admission before its status write, and the API can stop
    between the two, so the sweep writes the user's status itself. When the
    route's write landed first, the compare-and-set misses and only the
    sweep's ``recovering`` marker ends (SKY-814).

    Args:
        session: The requeue's session, with no write of the requeue pending.
        optimization_id: The run that the user stopped.
        generation: The execution generation that the requeue holds.
        recovery: The marker the run keeps, from ``_interrupted_recovery``.
        reason: The user's stop reason on the closed budget.
    """
    status = "paused" if reason == "user_paused" else "cancelled"
    now = datetime.now(UTC)
    ended = (
        session.query(JobModel)
        .filter(
            JobModel.optimization_id == optimization_id,
            JobModel.status.in_(("running", "validating")),
            JobModel.execution_generation == generation,
        )
        .update(
            {
                JobModel.status: status,
                JobModel.message: PAUSE_REASON if status == "paused" else CANCELLATION_REASON,
                JobModel.completed_at: now,
                JobModel.recovery: recovery,
                JobModel.claimed_by: None,
                JobModel.claimed_at: None,
                JobModel.lease_expires_at: None,
            },
            synchronize_session=False,
        )
    )
    if not ended:
        _leave_sweep_recovery(session, optimization_id, generation, recovery)
        return
    close_run_candidates(session, optimization_id, status, now)
    session.commit()


logger = logging.getLogger(__name__)


def _add_progress_event(
    session: Session,
    optimization_id: str,
    message: str | None,
    metrics: dict[str, Any],
    timestamp: datetime,
) -> bool:
    """Add one progress event row in the session's transaction.

    An event with a string of 1 to ``MAX_PROGRESS_EVENT_KEY_LENGTH``
    characters under ``PROGRESS_EVENT_KEY`` goes through
    ``ON CONFLICT DO NOTHING`` on the unique key index, so a replayed event
    whose key the job already stores adds no row (SKY-808). The index also
    holds back a concurrent copy until the first one commits.

    Args:
        session: Open database session.
        optimization_id: ID of the job emitting the event.
        message: Human-readable event marker, or ``None``.
        metrics: Metric payload to persist with the event.
        timestamp: Timestamp assigned to the event row.

    Returns:
        Whether a row was added.
    """
    if progress_event_key(metrics) is None:
        session.add(
            ProgressEventModel(optimization_id=optimization_id, timestamp=timestamp, event=message, metrics=metrics)
        )
        return True
    dialect = session.get_bind().dialect.name
    key_sql, where_sql = PROGRESS_EVENT_KEY_SQL[dialect]
    insert = postgresql_insert if dialect == "postgresql" else sqlite_insert
    statement = (
        insert(ProgressEventModel)
        .values(optimization_id=optimization_id, timestamp=timestamp, event=message, metrics=metrics)
        .on_conflict_do_nothing(
            index_elements=[ProgressEventModel.optimization_id, text(key_sql)], index_where=text(where_sql)
        )
    )
    return cast(CursorResult[Any], session.execute(statement)).rowcount == 1


def _usage_wait_start(recovery: dict[str, Any]) -> datetime | None:
    """Read when a run's current usage wait window started.

    Args:
        recovery: The run's ``waiting_for_usage`` recovery state.

    Returns:
        The aware start time, or ``None`` when it is missing or invalid.
    """
    try:
        since = datetime.fromisoformat(str(recovery["waiting_since"]))
    except (KeyError, ValueError):
        return None
    return since if since.tzinfo is not None else None


def _usage_wait_expired(recovery: Any, now: datetime) -> bool:
    """Tell whether an orphaned run waited too long for its in-flight usage.

    Args:
        recovery: The run's stored recovery state.
        now: Time of the current sweep.

    Returns:
        Whether the run's usage made no settlement progress for
        ``ORPHANED_USAGE_WAIT``. A wait with no valid ``waiting_since`` is not
        expired; the next requeue attempt records the start of its window.
    """
    if not isinstance(recovery, dict) or recovery.get("phase") != "waiting_for_usage":
        return False
    since = _usage_wait_start(recovery)
    return since is not None and now - since >= ORPHANED_USAGE_WAIT


def _track_usage_wait(recovery: dict[str, Any], budget: Any) -> dict[str, Any] | None:
    """Record the in-flight usage a waiting run still has, and restart its window on progress.

    Args:
        recovery: The run's ``waiting_for_usage`` recovery state.
        budget: Current snapshot of the run's budget.

    Returns:
        The updated recovery state, or ``None`` when nothing changed.
    """
    observed = [int(budget.pending_operations or 0), int(budget.reserved_cents or 0)]
    previous = recovery.get("pending_usage")
    progressed = (
        isinstance(previous, list)
        and len(previous) == 2
        and any(now_value < before for now_value, before in zip(observed, previous, strict=True))
    )
    updated = {**recovery, "pending_usage": observed}
    if progressed or _usage_wait_start(recovery) is None:
        updated["waiting_since"] = datetime.now(UTC).isoformat()
    return None if updated == recovery else updated


MAX_PROGRESS_EVENTS = 5000
# The normal trim keeps keyed rows, so a replay cannot add them again (SKY-808).
# A user subprocess can set any key, so this multiple of the cap still bounds
# all rows of a job: past it the trim deletes the oldest rows, keyed or not.
# A replay of a key deleted here adds it again, acceptable only past this hard cap.
PROGRESS_EVENTS_HARD_CAP_FACTOR = 2
ORPHANED_RUN_MESSAGE = "The run stopped because its worker went away. Resume, retry or clone it to continue."
ORPHANED_RUN_RECOVERY_FAILED_MESSAGE = (
    "The run stopped because its worker went away, and it cannot continue by itself. Retry or clone it."
)
# Usage that makes no settlement progress in this window may never settle, and
# the run must not stay "running" with no worker while it waits. The window
# restarts each time the run's pending usage shrinks. The stopped run keeps the
# interrupted budget generation. A manual resume of it waits for that usage, then
# waives the work the resume repeats, as the automatic requeue does: the work
# after the earliest checkpoint, or all of that generation when a top-level run
# with no checkpoint starts again. Only a stop that a worker restart caused is
# exempt from the attempt count and cap; a crash stop still counts.
ORPHANED_USAGE_WAIT = timedelta(minutes=15)
# A run with step log rows continues from its last committed step (SKY-711).
# It gets this many automatic resumes after a crash; the next one fails it.
MAX_AUTOMATIC_RESUMES = 4
# The recovery phase of a paused run that waits for its ``wake_at``.
WAITING_PHASE = "waiting"
# Guards each store's in-memory list of runs the orphan sweep ended; test
# stores skip ``__init__``, so the list is created on first use.
_ENDED_ORPHANS_LOCK = threading.Lock()
PROGRESS_TRIM_SAMPLE_RATE = 100
# Auto's composition phases; a single-engine run's lane reports phase "single".
AUTO_LANE_PHASES = frozenset({"explore", "continue"})
_IMMUTABLE_JOB_COLUMNS = frozenset({"optimization_id", "notified_at", "notification_claims", "idempotency_key"})
# The JSON columns whose serialized size dominates a job's storage footprint and
# therefore make up ``jobs.stored_bytes``. ``latest_metrics`` / ``message`` are
# tiny and intentionally excluded to keep the recompute read narrow.
_STORED_BYTES_JSON_COLUMNS = ("payload", "result", "payload_overview")
# The recompute also reads the two columns an imported run counts (SKY-117).
_STORED_BYTES_EXTRA_COLUMNS = ("latest_metrics", "terminal_evidence")
_STORED_BYTES_READ_COLUMNS = tuple(
    getattr(JobModel, col) for col in (*_STORED_BYTES_JSON_COLUMNS, *_STORED_BYTES_EXTRA_COLUMNS)
)


def _recomputed_stored_bytes(stored_row: Any, update_values: dict[str, Any]) -> int:
    """Return a job's ``stored_bytes`` after an update, from its stored row and the new values.

    Args:
        stored_row: The row read with ``_STORED_BYTES_READ_COLUMNS``, in that order.
        update_values: Column values the update writes.

    Returns:
        The size of the main JSON columns, plus the metrics and terminal evidence
        of a run imported from the desktop.
    """
    current = dict(zip((*_STORED_BYTES_JSON_COLUMNS, *_STORED_BYTES_EXTRA_COLUMNS), stored_row, strict=True))
    current.update({col: value for col, value in update_values.items() if col in current})
    return sum(json_byte_size(current[col]) for col in _STORED_BYTES_JSON_COLUMNS) + imported_job_extra_bytes(
        current["payload_overview"], current["latest_metrics"], current["terminal_evidence"]
    )


def _log_record(log: LogEntryModel) -> LogEntryRecord:
    """Shape one ``job_logs`` row as the record the API and the live stream serve.

    Args:
        log: The stored row.

    Returns:
        The row's fields, with a pre-structured row's missing source read as ``host``.
    """
    return cast(
        LogEntryRecord,
        {
            "id": log.id,
            "timestamp": log.timestamp.isoformat() if log.timestamp else None,
            "level": log.level,
            "logger": log.logger,
            "message": log.message,
            "source": log.source or "host",
            "event": log.event,
            "fields": log.fields,
            "candidate": log.candidate,
            "case": log.case_id,
        },
    )


def _build_connect_args(db_url: str) -> dict[str, Any]:
    """Build DBAPI connection args for the configured SQLAlchemy driver.

    Args:
        db_url: SQLAlchemy database URL used to infer the selected driver.

    Returns:
        Keyword arguments passed through SQLAlchemy to the DBAPI connect call.
    """
    connect_args: dict[str, Any] = {"options": "-c timezone=UTC"}
    driver = make_url(db_url).drivername
    # libpq-based drivers honour TCP keepalive params so a connection silently
    # dropped by a load balancer / NAT idle timeout is detected and recycled
    # instead of surfacing as a stall on the next checkout from the pool.
    if driver in {"postgresql", "postgresql+psycopg2", "postgresql+psycopg", "postgresql+psycopg3"}:
        connect_args.update(
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5,
        )

    if not settings.db_pgbouncer_transaction_mode:
        return connect_args

    if driver in {"postgresql+psycopg", "postgresql+psycopg3"}:
        connect_args["prepare_threshold"] = None
    elif driver == "postgresql+asyncpg":
        connect_args["prepared_statement_cache_size"] = 0
    return connect_args


def _build_engine_kwargs(db_url: str) -> dict[str, Any]:
    """Return SQLAlchemy engine options sourced from settings.

    Args:
        db_url: SQLAlchemy database URL used for driver-specific connect args.

    Returns:
        Engine keyword arguments for :func:`sqlalchemy.create_engine`.
    """
    return {
        "echo": False,
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_pool_max_overflow,
        "pool_recycle": settings.db_pool_recycle_seconds,
        "pool_timeout": settings.db_pool_timeout_seconds,
        "connect_args": _build_connect_args(db_url),
    }


def _json_int(value: Any) -> int | None:
    """Coerce one extracted JSON scalar to ``int``, or ``None`` when it isn't one.

    Extraction returns text on PostgreSQL (``->>``) and native affinity values
    on SQLite, so both forms must coerce; junk degrades to ``None``, mirroring
    the ``isinstance`` guards the analytics aggregations always applied.

    Args:
        value: The extracted JSON scalar.

    Returns:
        The integer, or ``None`` when the value is not one.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _json_float(value: Any) -> float | None:
    """Coerce one extracted JSON scalar to ``float``, or ``None`` when it isn't one.

    Args:
        value: The extracted JSON scalar.

    Returns:
        The float, or ``None`` when the value is not one.
    """
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# The only ``result`` members any list surface reads: dashboard cards
# (``build_summary``) and the KPI rollups. Everything else in the blob
# (per-example outputs, program artifacts, demos — the multi-MB part) is only
# ever read off a single-job fetch.
_RESULT_SUMMARY_KEYS = (
    "baseline_test_metric",
    "optimized_test_metric",
    "runtime_seconds",
    "baseline_score",
    "best_score",
    "direction",
)


def _join_record(query: Query, name: str, document: Any, columns: Sequence[Any]) -> tuple[Query, Any]:
    """Join the members of one JSONB object to its row, read from the object once.

    PostgreSQL only. Each JSON path expression reads the whole out-of-line
    value again, so several paths into a multi-MB blob multiply its reads.
    ``jsonb_to_record`` reads it once, and gives the same text as ``->>``.

    Args:
        query: The query to join to.
        name: Alias of the joined record.
        document: The JSONB object expression, or SQL NULL.
        columns: The typed members to return.

    Returns:
        The joined query and the record's columns.
    """
    record = (
        func.jsonb_to_record(document)
        .table_valued(*columns, name=name)
        .render_derived(name=name, with_types=True)
        .lateral(name)
    )
    return query.outerjoin(record, true()), record.c


def _with_result_summary(query: Query, job: Any, *, postgres: bool) -> tuple[Query, tuple[Any, ...]]:
    """Add the ``result`` scalars that list rows carry to a page query.

    The blob stays in the database. Positional order of the expressions is
    the contract with :func:`_assemble_result_summary`.

    Args:
        query: The page query from :meth:`RemoteDBJobStore._newest_page`.
        job: The page's job entity.
        postgres: Whether the store runs on PostgreSQL, not SQLite.

    Returns:
        The query, and a ``result IS NULL`` flag followed by the extracted scalars.
    """
    if not postgres:
        return query, (job.result.is_(None), *(job.result[key].as_string() for key in _RESULT_SUMMARY_KEYS))
    # jsonb_to_record raises on an array or a scalar, where ``->>`` gives NULL.
    # A jsonb_typeof guard would read the whole blob a second time.
    document = func.jsonb_path_query_first(job.result, literal('strict $ ? (@.type() == "object")', JSONPATH))
    query, members = _join_record(
        query, "result_summary", document, [column(key, Text) for key in _RESULT_SUMMARY_KEYS]
    )
    return query, (job.result.is_(None), *(members[key] for key in _RESULT_SUMMARY_KEYS))


def _with_repo_target(query: Query, job: Any, *, postgres: bool) -> tuple[Query, tuple[Any, ...]]:
    """Add the ``payload.target`` repository fields that sidebar rows carry to a page query.

    The sidebar groups runs by their repository or folder. The rest of
    ``target`` can hold the draft files, so only these scalars leave the
    database. Positional order of the expressions is the contract with
    :func:`_assemble_repo_target`.

    Args:
        query: The page query from :meth:`RemoteDBJobStore._newest_page`.
        job: The page's job entity.
        postgres: Whether the store runs on PostgreSQL, not SQLite.

    Returns:
        The query, and the target kind followed by the repository's provider,
        ``owner/name`` and folder path.
    """
    if postgres:
        document = func.jsonb_build_object("target", job.payload["target"])
        query, members = _join_record(query, "repo_target", document, [column("target", JSONB)])
        target, prefix = members["target"], ()
    else:
        target, prefix = job.payload, ("target",)
    paths = (("kind",), ("repo", "provider"), ("repo", "repository"), ("repo", "path"))
    return query, tuple(target[(*prefix, *path)].as_string() for path in paths)


def _assemble_repo_target(values: Any) -> dict[str, Any] | None:
    """Rebuild a pruned ``target.repo`` dict from :func:`_with_repo_target` scalars.

    Args:
        values: The positional scalars, in :func:`_with_repo_target` order.

    Returns:
        The repository's ``provider``, ``repository`` and ``path``, or ``None``
        when the run's target is not a repository.
    """
    kind, provider, repository, path = values
    if kind != "repo":
        return None
    return {"provider": provider, "repository": repository, "path": path}


def _assemble_result_summary(values: Any) -> dict[str, Any] | None:
    """Rebuild a pruned ``result`` dict from :func:`_with_result_summary` scalars.

    Keeps the shapes the readers rely on: a NULL ``result`` stays ``None``
    (the ``if not result_data`` guards), and absent or non-scalar keys stay
    absent (``.get`` → ``None``, as on the full blob).

    Args:
        values: The positional scalars, in :func:`_with_result_summary` order.

    Returns:
        The pruned ``result`` dict, or ``None`` for a result-less row.
    """
    (
        result_null,
        r_baseline,
        r_optimized,
        r_runtime,
        r_baseline_score,
        r_best_score,
        r_direction,
    ) = values
    if result_null:
        return None
    result_pairs = (
        ("baseline_test_metric", _json_float(r_baseline)),
        ("optimized_test_metric", _json_float(r_optimized)),
        ("runtime_seconds", _json_float(r_runtime)),
        ("baseline_score", _json_float(r_baseline_score)),
        ("best_score", _json_float(r_best_score)),
        # The readers recompute metric_improvement; a minimize run needs its direction (SKY-750).
        ("direction", r_direction if r_direction in ("maximize", "minimize") else None),
    )
    return {key: value for key, value in result_pairs if value is not None}


def _assemble_analytics_row(row: Any) -> JobRecord:
    """Rebuild one skinny analytics job dict from its extracted JSON scalars.

    Keeps the shapes the aggregations rely on: absent overview keys stay
    absent (``.get`` → ``None``); ``result`` is rebuilt by
    :func:`_assemble_result_summary` from the trailing scalars.

    Args:
        row: The SELECT tuple from :meth:`RemoteDBJobStore.scan_jobs_for_analytics`.

    Returns:
        A ``JobRecord``-shaped dict with pruned ``payload_overview``/``result``.
    """
    optimization_id, job_status, ov_optimizer, ov_model, ov_type, ov_rows = row[:6]
    overview_pairs = (
        (PAYLOAD_OVERVIEW_OPTIMIZER_NAME, ov_optimizer),
        (PAYLOAD_OVERVIEW_MODEL_NAME, ov_model),
        (PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE, ov_type),
        (PAYLOAD_OVERVIEW_DATASET_ROWS, _json_int(ov_rows)),
    )
    return {
        "optimization_id": optimization_id,
        "status": job_status,
        "payload_overview": {key: value for key, value in overview_pairs if value is not None},
        "result": _assemble_result_summary(row[6:]),
    }


# The Mac app keeps its data on the user's own disk, so local mode has no
# storage budget (SKY-1187). The value is the largest integer JavaScript holds
# exactly, because the usage endpoints send the budget to the frontend.
LOCAL_MODE_STORAGE_BUDGET = 2**53 - 1


class PostgresSandboxTrialStore:
    """Store the durable sandbox trial rows of each job (SKY-420).

    It implements the sandbox pool's ``TrialStore``. A resume calls
    ``register_trials`` first, so a changed trial config fails before any
    paid box starts.
    """

    def __init__(self, engine: Engine) -> None:
        """Keep the engine that the store opens its sessions on.

        Args:
            engine: The job store's SQLAlchemy engine.
        """
        self._engine = engine
        self._session_factory = sessionmaker(bind=engine)

    def register_trials(self, job_id: str, trials: Sequence[tuple[str, str]]) -> None:
        """Add a pending row for each new trial and check the fingerprints of saved ones.

        The inserts and the check share one transaction, so a mismatch saves
        no new rows.

        Args:
            job_id: The job that owns the trials.
            trials: ``(trial_key, fingerprint)`` pairs.

        Raises:
            TrialFingerprintError: A saved row has another fingerprint.
        """
        if not trials:
            return
        now = datetime.now(UTC)
        wanted = dict(trials)
        with self._session_factory() as session, session.begin():
            session.execute(
                text(
                    "INSERT INTO sandbox_trials "
                    "(optimization_id, trial_key, fingerprint, status, attempt, created_at, updated_at) "
                    "VALUES (:job, :key, :fingerprint, :status, 0, :now, :now) "
                    "ON CONFLICT (optimization_id, trial_key) DO NOTHING"
                ),
                [
                    {"job": job_id, "key": key, "fingerprint": fp, "status": TrialStatus.PENDING.value, "now": now}
                    for key, fp in wanted.items()
                ],
            )
            saved = session.query(SandboxTrialModel.trial_key, SandboxTrialModel.fingerprint).filter(
                SandboxTrialModel.optimization_id == job_id, SandboxTrialModel.trial_key.in_(list(wanted))
            )
            changed = sorted(key for key, fp in saved if fp != wanted[key])
            if changed:
                raise TrialFingerprintError(
                    f"job {job_id}: the config of trials {changed} differs from the saved config"
                )

    def claim_trial(self, job_id: str, trial_key: str, fingerprint: str, worker_id: str) -> TrialClaim | None:
        """Claim a pending or retryable_failed row and count one more attempt.

        Args:
            job_id: The job that owns the trial.
            trial_key: The trial's operation key.
            fingerprint: The fingerprint of the trial's current config.
            worker_id: The worker that claims the row.

        Returns:
            The new attempt number and the row's count of interrupted
            attempts, or None when the row is not claimable.

        Raises:
            TrialFingerprintError: The saved fingerprint differs.
            LookupError: The job has no row for the key.
        """
        match = (
            "optimization_id = :job AND trial_key = :key AND fingerprint = :fingerprint "
            "AND status IN (:pending, :retryable)"
        )
        if self._engine.dialect.name == "postgresql":
            # SKIP LOCKED lets a second worker pass a row that the first one
            # claims at the same time, instead of waiting for its lock.
            match = (
                "optimization_id = :job AND trial_key = "
                f"(SELECT trial_key FROM sandbox_trials WHERE {match} FOR UPDATE SKIP LOCKED)"
            )
        pending, retryable = CLAIMABLE_TRIAL_STATUSES
        params = {
            "job": job_id,
            "key": trial_key,
            "fingerprint": fingerprint,
            "pending": pending.value,
            "retryable": retryable.value,
            "running": TrialStatus.RUNNING.value,
            "worker": worker_id,
            "now": datetime.now(UTC),
        }
        with self._session_factory() as session, session.begin():
            claimed = session.execute(
                text(
                    "UPDATE sandbox_trials SET status = :running, attempt = attempt + 1, "
                    f"claimed_by = :worker, updated_at = :now WHERE {match} RETURNING attempt, interrupted"
                ),
                params,
            ).one_or_none()
            if claimed is not None:
                return TrialClaim(attempt=int(claimed.attempt), interrupted=int(claimed.interrupted))
            saved_fingerprint = session.execute(
                text("SELECT fingerprint FROM sandbox_trials WHERE optimization_id = :job AND trial_key = :key"),
                params,
            ).scalar_one_or_none()
        if saved_fingerprint is None:
            raise LookupError(f"job {job_id} has no sandbox trial {trial_key!r}; register it first")
        if saved_fingerprint != fingerprint:
            raise TrialFingerprintError(
                f"job {job_id}: the config of trial {trial_key!r} differs from the saved config"
            )
        return None

    def finish_trial(
        self,
        job_id: str,
        trial_key: str,
        attempt: int,
        status: TrialStatus,
        *,
        result_ref: Any = None,
        error: str | None = None,
        interrupted: bool = False,
    ) -> bool:
        """Write the end state of a running attempt.

        Args:
            job_id: The job that owns the trial.
            trial_key: The trial's operation key.
            attempt: The attempt number that the claim gave.
            status: ``succeeded``, ``retryable_failed`` or ``failed``.
            result_ref: A JSON value that points to the result.
            error: The error text of a failed attempt.
            interrupted: Whether a cancel ended the attempt; the row then
                counts one more interrupted attempt.

        Returns:
            True when the row was running this attempt and now has the status.
        """
        values: dict[Any, Any] = {
            SandboxTrialModel.status: TrialStatus(status).value,
            SandboxTrialModel.result_ref: result_ref,
            SandboxTrialModel.error: error,
            SandboxTrialModel.updated_at: datetime.now(UTC),
        }
        if interrupted:
            values[SandboxTrialModel.interrupted] = SandboxTrialModel.interrupted + 1
        with self._session_factory() as session, session.begin():
            updated = (
                session.query(SandboxTrialModel)
                .filter(
                    SandboxTrialModel.optimization_id == job_id,
                    SandboxTrialModel.trial_key == trial_key,
                    SandboxTrialModel.attempt == attempt,
                    SandboxTrialModel.status == TrialStatus.RUNNING.value,
                )
                .update(values, synchronize_session=False)
            )
        return updated == 1

    def list_trials(self, job_id: str) -> list[dict[str, Any]]:
        """Return the trial rows of a job, so a resume can read the saved results.

        Args:
            job_id: The job that owns the trials.

        Returns:
            One dict for each row, ordered by trial key.
        """
        with self._session_factory() as session:
            rows = (
                session.query(SandboxTrialModel)
                .filter(SandboxTrialModel.optimization_id == job_id)
                .order_by(SandboxTrialModel.trial_key)
                .all()
            )
            return [
                {
                    "trial_key": row.trial_key,
                    "fingerprint": row.fingerprint,
                    "status": row.status,
                    "attempt": row.attempt,
                    "interrupted": row.interrupted,
                    "result_ref": row.result_ref,
                    "error": row.error,
                    "claimed_by": row.claimed_by,
                }
                for row in rows
            ]


def _step_resume_at(session: Session, run_id: str) -> datetime | None:
    """Return the oldest of the run's newest committed step times, one for each agent.

    Args:
        session: A session on the run's step log shard.
        run_id: The job id.

    Returns:
        The time, or ``None`` when the run committed no step.
    """
    newest_per_agent = (
        session.query(func.max(AgentStepModel.created_at).label("newest"))
        .filter(AgentStepModel.run_id == run_id)
        .group_by(AgentStepModel.agent_id)
        .subquery()
    )
    return session.query(func.min(newest_per_agent.c.newest)).scalar()


def _stored_step_ids(session: Session, run_id: str) -> set[str]:
    """Return the ids of the run's stored steps, which a resume replays.

    Args:
        session: A session on the run's step log shard.
        run_id: The job id.

    Returns:
        The step ids.
    """
    return {step_id for (step_id,) in session.query(AgentStepModel.step_id).filter(AgentStepModel.run_id == run_id)}


class ImageBuildStore:
    """Store the builds of users' Dockerfiles, for runs and for chat sandboxes."""

    def __init__(self, engine: Engine) -> None:
        """Keep the engine that the store opens its sessions on.

        Args:
            engine: The SQLAlchemy engine.
        """
        self._session_factory = sessionmaker(bind=engine)

    def _get_session(self) -> Session:
        """Open a session.

        Returns:
            The session; the caller closes it.
        """
        return self._session_factory()

    def find_image_build(self, username: str, input_hash: str) -> dict[str, Any] | None:
        """Return the newest finished build of a user's Dockerfile with this input hash.

        Args:
            username: The run's owner; a build is never reused for another user.
            input_hash: The ``sha256:`` hash of the build inputs.

        Returns:
            ``{"id", "image", "builder", "size_bytes"}``, or None when no finished build matches.
        """
        session = self._get_session()
        try:
            row = (
                session.query(ImageBuildModel)
                .filter(
                    ImageBuildModel.username == username,
                    ImageBuildModel.input_hash == input_hash,
                    ImageBuildModel.image.isnot(None),
                )
                .order_by(ImageBuildModel.created_at.desc())
                .first()
            )
            if row is None:
                return None
            return {"id": row.id, "image": row.image, "builder": row.builder, "size_bytes": row.size_bytes}
        finally:
            session.close()

    def start_image_build(self, username: str, input_hash: str, *, builder: str, codebuild_id: str) -> str:
        """Store a build of a user's Dockerfile that CodeBuild started, with no result yet (SKY-896).

        Account deletion stops the build by its id when the worker dies before it records the result.

        Args:
            username: The run's owner.
            input_hash: The ``sha256:`` hash of the build inputs.
            builder: The builder kind, for example ``codebuild``.
            codebuild_id: The CodeBuild build id.

        Returns:
            The row id, which :meth:`save_image_build` takes to record the result.
        """
        session = self._get_session()
        try:
            row = ImageBuildModel(
                username=username, input_hash=input_hash, builder=builder, log="", codebuild_id=codebuild_id
            )
            session.add(row)
            session.commit()
            return str(row.id)
        finally:
            session.close()

    def save_image_build(
        self,
        username: str,
        input_hash: str,
        *,
        builder: str,
        image: str | None,
        size_bytes: int | None,
        log: str,
        row_id: str | None = None,
    ) -> str:
        """Store one build of a user's Dockerfile and its full log.

        Args:
            username: The run's owner.
            input_hash: The ``sha256:`` hash of the build inputs.
            builder: The builder kind, for example ``codebuild``.
            image: The pinned image, or None for a failed build.
            size_bytes: The image size, or None for a failed build.
            log: The full build log.
            row_id: The row of :meth:`start_image_build` to complete, or None for a new row.
                A built image clears the row's CodeBuild id; a failed build keeps it.
                A row that an account deletion removed stays removed.

        Returns:
            The row id, which the run record names as the build log reference.
        """
        session = self._get_session()
        try:
            row = session.get(ImageBuildModel, row_id) if row_id is not None else None
            if row is None:
                if row_id is not None:
                    return row_id
                row = ImageBuildModel(username=username, input_hash=input_hash, builder=builder)
                session.add(row)
            row.image = image
            row.size_bytes = size_bytes
            # A build prints any bytes, and PostgreSQL refuses a NUL and half a character.
            row.log = make_storable(log)
            # A failure can come from a wait that ended before CodeBuild did, so keep the id to stop it.
            if image is not None:
                row.codebuild_id = None
            session.commit()
            return str(row.id)
        finally:
            session.close()


class RemoteDBJobStore(ImageBuildStore):
    """PostgreSQL-backed job storage using SQLAlchemy.

    No threading lock needed — PostgreSQL handles concurrent access natively.
    """

    def __init__(self, db_url: str) -> None:
        """Build the SQLAlchemy engine and create tables.

        Pool sizing is controlled by ``DB_POOL_SIZE`` and
        ``DB_POOL_MAX_OVERFLOW`` so Kubernetes deployments can keep total
        Postgres connection budgets below the server cap.

        pgvector bootstrap and the embedding tables are created only when
        ``settings.embeddings_enabled`` is true *and* the pgvector extension is
        available. If embeddings are disabled or the extension can't be created,
        the rest of the schema is bootstrapped without the ``Vector`` columns so
        a plain PostgreSQL without pgvector still boots (vector search stays off).

        Args:
            db_url: PostgreSQL DSN to connect to.
        """
        self.vector_search_enabled = False
        # Set after the schema exists: BM25 lexical ranking via pg_search when
        # available, else explore search uses ILIKE substring matching.
        self.bm25_search_enabled = False
        self._max_progress_events = settings.progress_events_per_job_cap
        self._code_version = settings.code_version
        self._progress_event_counters: defaultdict[str, int] = defaultdict(int)
        self._progress_counter_lock = threading.Lock()
        self._log_quota = LogQuotaGate(
            lambda username: self.compute_user_storage(username).total, self.get_effective_user_storage_quota
        )
        # Force every connection's session timezone to UTC so TZ-aware writes
        # into TIMESTAMPTZ columns round-trip without offset rotation, and any
        # naive value that slipped into legacy rows is interpreted as UTC.
        self._engine = create_engine(
            db_url,
            **_build_engine_kwargs(db_url),
        )
        self._step_log_shards = ShardMap.from_settings(self._engine)
        if settings.embeddings_enabled and settings.embeddings_dim != EMBEDDING_DIM:
            # The embedding columns are a fixed-width vector(EMBEDDING_DIM). A
            # mismatched EMBEDDINGS_DIM boots fine but pgvector then rejects every
            # mismatched-length insert on the daemon embed thread (warn-and-drop),
            # so explore search silently degrades to lexical. Fail loudly instead.
            raise RuntimeError(
                f"EMBEDDINGS_DIM={settings.embeddings_dim} does not match the "
                f"vector({EMBEDDING_DIM}) schema column; embedding writes would be "
                f"silently rejected. Set EMBEDDINGS_DIM={EMBEDDING_DIM}, disable "
                "embeddings, or run a migration to change the column width."
            )
        # Migrations first, so a migration that creates or renames a table doesn't
        # collide with the empty table create_all would make from the new models.
        upgrade_if_adopted(self._engine)
        if settings.embeddings_enabled and self._bootstrap_pgvector():
            with schema_bootstrap_lock(self._engine) as conn:
                Base.metadata.create_all(conn if conn is not None else self._engine)
            self.vector_search_enabled = self._bootstrap_vector_indexes()
        else:
            # Embeddings disabled, or pgvector is unavailable on this database
            # (managed/plain Postgres without CREATE EXTENSION privilege). Create
            # the full schema minus the Vector(512) tables so the app still boots;
            # otherwise CREATE TABLE job_embeddings raises UndefinedObject and
            # propagates unguarded out of create_app(). Vector search stays off.
            embedding_tables = {
                JobEmbeddingModel.__table__,
                ConversationEmbeddingModel.__table__,
            }
            non_embedding_tables = [table for table in Base.metadata.sorted_tables if table not in embedding_tables]
            with schema_bootstrap_lock(self._engine) as conn:
                Base.metadata.create_all(
                    conn if conn is not None else self._engine,
                    tables=non_embedding_tables,
                )
        # A database Alembic never tracked now holds the head schema; adopt it.
        stamp_if_unadopted(self._engine)
        # Lexical search ranking. Independent of pgvector/embeddings: BM25
        # serves the default (embeddings-off) explore search when pg_search is
        # installed, otherwise the ILIKE fallback handles it.
        self.bm25_search_enabled = settings.search_bm25_enabled and self._bootstrap_bm25()
        self._session_factory = sessionmaker(bind=self._engine)
        self._checkpoints = PostgresCheckpointBlobStore(self._engine)
        self._agent_runs = PostgresAgentRunStore(self._engine)
        self._run_calls = PostgresRunCallStore(self._engine)
        self.sandbox_trials = PostgresSandboxTrialStore(self._engine)
        parsed_url = urlparse(db_url)
        db_location = parsed_url.hostname or "<masked>"
        if parsed_url.port:
            db_location = f"{db_location}:{parsed_url.port}"
        logger.info("Initialized PostgreSQL database at %s", db_location)

    @property
    def _progress_events_cap(self) -> int:
        """Return the per-job progress-event retention cap."""
        return getattr(self, "_max_progress_events", MAX_PROGRESS_EVENTS)

    @property
    def _current_code_version(self) -> str:
        """Return the cached worker code version for this store."""
        return getattr(self, "_code_version", settings.code_version)

    def _bootstrap_pgvector(self) -> bool:
        """Ensure the pgvector extension exists before creating Vector columns.

        Safe to call repeatedly. If the database role lacks the privilege
        to install the extension, the log line below is the operator's
        hint to run ``CREATE EXTENSION vector`` once out-of-band.

        Returns:
            True when the extension exists, False when its install failed.
        """
        try:
            with self._engine.connect() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                conn.commit()
            return True
        except SQLAlchemyError as exc:
            logger.warning(
                "pgvector extension bootstrap failed (%s). "
                "Recommendation service will be unavailable until an admin runs "
                "'CREATE EXTENSION vector' on the database.",
                exc,
            )
            return False

    def _bootstrap_vector_indexes(self) -> bool:
        """Create HNSW cosine indexes on the job_embeddings vector columns.

        SQLAlchemy's create_all can't express HNSW, and we don't want to
        pay for a reindex on every restart — the IF NOT EXISTS guard
        makes the call free on warm databases.

        Returns:
            True when the indexes exist, False when their creation failed.
        """
        statements = [
            (
                "CREATE INDEX IF NOT EXISTS idx_job_embeddings_summary_hnsw "
                "ON job_embeddings USING hnsw (embedding_summary vector_cosine_ops)"
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_job_embeddings_code_hnsw "
                "ON job_embeddings USING hnsw (embedding_code vector_cosine_ops)"
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_job_embeddings_schema_hnsw "
                "ON job_embeddings USING hnsw (embedding_schema vector_cosine_ops)"
            ),
            (
                "CREATE INDEX IF NOT EXISTS idx_conversation_embeddings_summary_hnsw "
                "ON conversation_embeddings USING hnsw (embedding_summary vector_cosine_ops)"
            ),
        ]
        try:
            with self._engine.connect() as conn:
                for stmt in statements:
                    conn.execute(text(stmt))
                conn.commit()
            return True
        except SQLAlchemyError as exc:
            logger.warning("HNSW index bootstrap skipped: %s", exc)
            return False

    def _bootstrap_bm25(self) -> bool:
        """Best-effort: enable BM25 lexical ranking via the pg_search extension.

        Creates the ``pg_search`` extension and a BM25 index over the ``jobs``
        ``payload_overview`` corpus (task name/description/optimizer/model/module
        — the text that exists when embeddings are off) so explore search ranks
        lexically with real relevance scores. Entirely optional: when pg_search
        is absent (the common case on a plain/managed Postgres without it) or the
        role can't create it, this logs and returns False and search falls back
        to ILIKE substring matching. Safe to call repeatedly; the
        ``IF NOT EXISTS`` guards make it free on warm databases.

        Returns:
            True when pg_search and the BM25 index are in place, else False.
        """
        try:
            with self._engine.connect() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_search"))
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS idx_jobs_bm25 ON jobs "
                        "USING bm25 (optimization_id, payload_overview) "
                        "WITH (key_field='optimization_id')"
                    )
                )
                conn.commit()
            logger.info("BM25 lexical search enabled (pg_search).")
            return True
        except SQLAlchemyError as exc:
            logger.info(
                "BM25 search unavailable (%s); explore search uses ILIKE lexical "
                "matching. Install the pg_search extension to enable BM25 ranking.",
                exc,
            )
            return False

    @property
    def engine(self) -> Engine:
        """Return the SQLAlchemy engine backing this store.

        Exposed so callers can run shared table operations (direct
        DDL, joined queries) outside the ORM session factory.

        Returns:
            The configured SQLAlchemy engine.
        """
        return self._engine

    def _get_session(self) -> Session:
        """Create and return a new SQLAlchemy session.

        Returns:
            A new session; the caller is responsible for closing it.
        """
        return self._session_factory()

    def _job_to_dict(self, job: JobModel, *, include_payload: bool = True, include_result: bool = True) -> JobRecord:
        """Convert a JobModel ORM instance to its TypedDict representation.

        Args:
            job: SQLAlchemy ORM row to serialize.
            include_payload: When ``False``, the (potentially multi-MB) ``payload``
                JSONB is reported as ``None`` instead of being read off the row.
                List/SSE paths pass ``False`` so the column is never materialized;
                callers that defer it on the query (see :meth:`_list_page`)
                avoid the DB read entirely.
            include_result: When ``False``, ``result`` is likewise reported as
                ``None`` instead of being read; the list paths defer the column
                and splice in the pruned summary from
                :func:`_assemble_result_summary` instead.

        Returns:
            A ``JobRecord`` with ISO-formatted timestamps and JSON columns
            normalized to plain dicts.
        """
        return cast(
            JobRecord,
            {
                "optimization_id": job.optimization_id,
                "status": job.status,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "started_at": job.started_at.isoformat() if job.started_at else None,
                "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                "estimated_remaining_seconds": job.estimated_remaining_seconds,
                "message": job.message,
                "latest_metrics": job.latest_metrics or {},
                "result": job.result if include_result else None,
                "payload_overview": job.payload_overview or {},
                "payload": job.payload if include_payload else None,
                "username": job.username,
                "optimization_type": job.optimization_type,
                "attempts": job.attempts,
                "execution_generation": job.execution_generation,
                "execution_budget_id": job.execution_budget_id,
                "execution_budget_generation": job.execution_budget_generation,
                "stop_reason": job.stop_reason,
                "result_availability": job.result_availability,
                "terminal_evidence": job.terminal_evidence,
                "recovery": job.recovery,
                "code_version": job.code_version,
                "sandbox_image": job.sandbox_image,
                "box_images": job.box_images,
                "stored_bytes": job.stored_bytes or 0,
                "accumulated_runtime_seconds": job.accumulated_runtime_seconds or 0.0,
            },
        )

    def create_job(
        self,
        optimization_id: str,
        estimated_remaining_seconds: float | None = None,
        *,
        username: str | None = None,
        idempotency_key: str | None = None,
        execution_budget_id: str | None = None,
        execution_budget_revision: int | None = None,
        budget_service: Any = None,
        preflight_id: str | None = None,
        preflight_fingerprint: str | None = None,
        preflight_payload: dict[str, Any] | None = None,
        preflight_workflow: str | None = None,
        preflight_store: Any = None,
    ) -> JobRecord:
        """Create a new job record in the database.

        Args:
            optimization_id: Unique identifier for the new job.
            estimated_remaining_seconds: Initial ETA, or ``None`` if unknown.
            username: Submitter recorded on the row up-front so the partial
                unique index on ``(username, idempotency_key)`` can guard
                against duplicate POSTs before ``set_payload_overview`` runs.
            idempotency_key: Optional client-supplied dedup key; pairs with
                ``username`` for the uniqueness check.
            execution_budget_id: Setup/run budget to attach atomically.
            execution_budget_revision: Revision the user authorized for submission.
            budget_service: Injected authoritative budget service, avoiding a storage/billing import cycle.
            preflight_id: Completed execution-check identity.
            preflight_fingerprint: Configuration digest approved by those checks.
            preflight_payload: Canonical current request before runtime mutations.
            preflight_workflow: Exact request family.
            preflight_store: Injected verification authority sharing the attachment transaction.

        Returns:
            The newly inserted row as a ``JobRecord``.
        """
        now = datetime.now(UTC)
        job = JobModel(
            optimization_id=optimization_id,
            status="pending",
            created_at=now,
            estimated_remaining_seconds=estimated_remaining_seconds,
            latest_metrics={},
            payload_overview={},
            attempts=0,
            code_version=self._current_code_version,
            username=username,
            idempotency_key=idempotency_key,
        )
        session = self._get_session()
        try:
            session.add(job)
            if execution_budget_id is not None:
                if budget_service is None or username is None or execution_budget_revision is None:
                    raise ValueError("Budget attachment requires an owner, revision, and budget service.")
                if preflight_store is None or preflight_payload is None or preflight_workflow is None:
                    raise ValueError("Protected attachment requires current setup verification.")
                preflight_store.require_current(
                    username=username,
                    budget_id=execution_budget_id,
                    identity=preflight_id,
                    fingerprint=preflight_fingerprint,
                    workflow=preflight_workflow,
                    payload=preflight_payload,
                    session=session,
                )
                budget = budget_service.attach_to_job(
                    execution_budget_id,
                    username,
                    optimization_id,
                    expected_revision=execution_budget_revision,
                    session=session,
                )
                job.execution_budget_id = budget.id
                job.execution_budget_generation = budget.generation
            session.commit()
            session.refresh(job)
            return self._job_to_dict(job)
        finally:
            session.close()

    def find_job_by_idempotency_key(self, username: str, idempotency_key: str) -> str | None:
        """Return the ``optimization_id`` previously submitted under this key.

        Args:
            username: Submitter to scope the lookup to.
            idempotency_key: Client-supplied dedup key from the request header.

        Returns:
            The matching job id, or ``None`` when no prior submission used the key.
        """
        if not username or not idempotency_key:
            return None
        session = self._get_session()
        try:
            row = (
                session.query(JobModel.optimization_id)
                .filter(JobModel.username == username)
                .filter(JobModel.idempotency_key == idempotency_key)
                .first()
            )
            return row[0] if row else None
        finally:
            session.close()

    def claim_completion_notification(self, optimization_id: str) -> bool:
        """Atomically claim the right to send the completion notification.

        Multiple paths can converge on a single job's completion: the worker
        that finished it, a peer that orphan-recovered it after a lease
        expiry, and the cancellation handler. Each one calls
        ``notify_job_completed`` which would otherwise re-send the message
        once per attempt. This method does a single ``UPDATE ... WHERE
        notified_at IS NULL`` and reports whether the caller won the CAS;
        only the winner should send the notification.

        Args:
            optimization_id: ID of the job whose notification is being sent.

        Returns:
            ``True`` if the caller won the race and should send the message,
            ``False`` when a prior attempt already notified (or the job is
            missing — there is nothing to notify about).
        """
        now = datetime.now(UTC)
        session = self._get_session()
        try:
            rows = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .filter(JobModel.notified_at.is_(None))
                .update({JobModel.notified_at: now}, synchronize_session=False)
            )
            session.commit()
            return rows > 0
        finally:
            session.close()

    def claim_ended_orphan_notification(self, optimization_id: str, generation: int) -> JobRecord | None:
        """Claim the notification of a run that a sweep ended and read it in the same transaction.

        The read happens before the commit, while the claim's row lock is
        held, so an owner resume cannot change the run between the claim and
        the snapshot that the notification describes.

        Args:
            optimization_id: ID of the run that the sweep failed or stopped.
            generation: Execution generation that the sweep ended.

        Returns:
            The run as it was when the claim matched, without its payload, or
            ``None`` when a prior attempt already notified, the run left the
            ``failed``/``stopped`` state or the generation, or it is missing.
        """
        session = self._get_session()
        try:
            rows = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .filter(JobModel.notified_at.is_(None))
                .filter(JobModel.status.in_(("failed", "stopped")))
                .filter(JobModel.execution_generation == generation)
                .update({JobModel.notified_at: datetime.now(UTC)}, synchronize_session=False)
            )
            if rows == 0:
                session.rollback()
                return None
            job = (
                session.query(JobModel)
                .options(defer(JobModel.payload))
                .filter(JobModel.optimization_id == optimization_id)
                .one()
            )
            snapshot = self._job_to_dict(job, include_payload=False)
            session.commit()
            return snapshot
        finally:
            session.close()

    def claim_job_notification(
        self,
        optimization_id: str,
        claim: str,
        *,
        cap_prefix: str | None = None,
        cap: int | None = None,
    ) -> bool:
        """Atomically claim the right to send one in-run email for a job.

        The in-run counterpart of :meth:`claim_completion_notification`: each
        email kind (``new_best``, ``stage:baseline``, ``digest:<window>`` ...)
        is recorded on the job row under a row lock, so a resumed run, an
        orphan-recovered run writing to one job
        sends it once. ``cap_prefix``/``cap`` bound how many claims sharing a
        prefix a run may hold (the per-run progress-email cap).

        Args:
            optimization_id: Job the email is about.
            claim: Stable identifier of the email kind for this run.
            cap_prefix: Prefix of the claims counted against ``cap``.
            cap: Maximum number of claims starting with ``cap_prefix``.

        Returns:
            ``True`` when the caller won the claim and should send the email,
            ``False`` when it was already claimed, the cap is reached, or the
            job is missing.
        """
        session = self._get_session()
        try:
            job = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .with_for_update()
                .one_or_none()
            )
            if job is None:
                return False
            claims = list(job.notification_claims or [])
            if claim in claims:
                return False
            if (
                cap_prefix is not None
                and cap is not None
                and sum(1 for existing in claims if existing.startswith(cap_prefix)) >= cap
            ):
                return False
            job.notification_claims = [*claims, claim]  # type: ignore[assignment]
            session.commit()
            return True
        finally:
            session.close()

    def update_job(self, optimization_id: str, **kwargs: Any) -> None:
        """Update fields on an existing job.

        Datetime string values are automatically parsed from ISO format;
        ``latest_metrics`` is merged into the existing mapping rather
        than replacing it. The write is a non-locking ``UPDATE`` —
        ``SELECT ... FOR UPDATE`` would serialise concurrent writers on
        this row, which becomes a contention hotspot at scale and is
        unnecessary because each optimization has a single worker writer
        in flight (lifecycle cancellation is the only realistic peer and
        last-writer-wins is acceptable for ``status``/``message``).

        Args:
            optimization_id: ID of the job to update.
            **kwargs: Column values to overwrite.

        Raises:
            KeyError: When the job does not exist.
            ValueError: When ``kwargs`` contains a column name absent from ``JobModel``.
        """
        datetime_fields = {"created_at", "started_at", "completed_at"}
        mutable_columns = set(JobModel.__table__.columns.keys()) - _IMMUTABLE_JOB_COLUMNS
        invalid_fields = sorted(set(kwargs) - mutable_columns)
        if invalid_fields:
            raise ValueError(f"Unknown field '{invalid_fields[0]}' on JobModel")

        merging_metrics = "latest_metrics" in kwargs
        recompute_stored = bool(set(_STORED_BYTES_JSON_COLUMNS) & set(kwargs))
        update_values: dict[str, Any] = {}
        # A result holds text of the metric and the models, and one bad character would lose the whole result.
        for key, value in make_storable(kwargs).items():
            if key in datetime_fields and isinstance(value, str):
                value = datetime.fromisoformat(value)
            update_values[key] = value

        session = self._get_session()
        try:
            if merging_metrics:
                existing = (
                    session.query(JobModel.latest_metrics).filter(JobModel.optimization_id == optimization_id).first()
                )
                if existing is None:
                    raise KeyError(f"Job '{optimization_id}' not found")
                current_metrics = existing[0] or {}
                merged = dict(current_metrics)
                merged.update(update_values["latest_metrics"])
                update_values["latest_metrics"] = merged

            if recompute_stored:
                stored_row = (
                    session.query(*_STORED_BYTES_READ_COLUMNS)
                    .filter(JobModel.optimization_id == optimization_id)
                    .first()
                )
                if stored_row is None:
                    raise KeyError(f"Job '{optimization_id}' not found")
                update_values["stored_bytes"] = _recomputed_stored_bytes(stored_row, update_values)

            rows = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .update(update_values, synchronize_session=False)
            )
            if rows == 0:
                raise KeyError(f"Job '{optimization_id}' not found")
            close_run_candidates(
                session, optimization_id, update_values.get("status", ""), update_values.get("completed_at")
            )
            session.commit()
        finally:
            session.close()

    def update_job_if_status(
        self,
        optimization_id: str,
        expected: tuple[str, ...],
        *,
        expected_generation: int | None = None,
        ends_recovery: bool = False,
        **kwargs: Any,
    ) -> bool:
        """Update a job only while its status is one of ``expected`` (compare-and-set).

        The conditional ``WHERE status IN (...)`` closes the last-writer-wins
        race on the worker-completion and pause/cancel paths: a terminal write
        can't clobber a status another writer already moved the row to. Datetime
        strings are parsed and ``stored_bytes`` is recomputed exactly as
        :meth:`update_job` does; ``latest_metrics`` merging is not supported.

        Args:
            optimization_id: ID of the job to update.
            expected: Status values the row must currently hold for the write to
                apply.
            expected_generation: Execution fence required for worker-owned writes.
            ends_recovery: Whether a user's stop writes the status. Then a
                ``recovering`` marker becomes ``interrupted``, or ``None`` when
                no interrupted generation is known, in the same transaction.
                Any other marker stays.
            **kwargs: Column values to overwrite.

        Returns:
            ``True`` when the row matched and was updated; ``False`` when the
            status no longer matched (the caller should treat the write as lost).

        Raises:
            ValueError: When ``kwargs`` names a column absent from ``JobModel``.
        """
        mutable_columns = set(JobModel.__table__.columns.keys()) - _IMMUTABLE_JOB_COLUMNS
        invalid_fields = sorted(set(kwargs) - mutable_columns)
        if invalid_fields:
            raise ValueError(f"Unknown field '{invalid_fields[0]}' on JobModel")
        datetime_fields = {"created_at", "started_at", "completed_at"}
        update_values: dict[str, Any] = {}
        # A result holds text of the metric and the models, and one bad character would lose the whole result.
        for key, value in make_storable(kwargs).items():
            if key in datetime_fields and isinstance(value, str):
                value = datetime.fromisoformat(value)
            update_values[key] = value

        session = self._get_session()
        try:
            if set(_STORED_BYTES_JSON_COLUMNS) & set(update_values):
                stored_row = (
                    session.query(*_STORED_BYTES_READ_COLUMNS)
                    .filter(JobModel.optimization_id == optimization_id)
                    .first()
                )
                if stored_row is not None:
                    update_values["stored_bytes"] = _recomputed_stored_bytes(stored_row, update_values)
            query = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .filter(JobModel.status.in_(expected))
            )
            if expected_generation is not None:
                query = query.filter(JobModel.execution_generation == expected_generation)
            rows = query.update(update_values, synchronize_session=False)
            if rows and ends_recovery:
                # Sweeps skip a stopped run, so a sweep's recovering marker would stay
                # and hide the user's status in the UI. The interrupted marker keeps the
                # crash waivable for a later manual resume (SKY-814).
                recovery = session.query(JobModel.recovery).filter(JobModel.optimization_id == optimization_id).scalar()
                if isinstance(recovery, dict) and recovery.get("state") == "recovering":
                    session.query(JobModel).filter(JobModel.optimization_id == optimization_id).update(
                        {JobModel.recovery: _interrupted_recovery(recovery)}, synchronize_session=False
                    )
            if rows:
                close_run_candidates(
                    session, optimization_id, update_values.get("status", ""), update_values.get("completed_at")
                )
            session.commit()
            return rows > 0
        finally:
            session.close()

    def get_job(self, optimization_id: str, *, include_payload: bool = True) -> JobRecord:
        """Retrieve a job by its ID.

        Args:
            optimization_id: ID of the job to fetch.
            include_payload: When ``False``, the (potentially multi-MB)
                ``payload`` JSONB is deferred on the query and reported as
                ``None`` — hot polling paths that never read the training
                dataset pass ``False`` to skip transferring it.

        Returns:
            The matching ``JobRecord``.

        Raises:
            KeyError: When the job does not exist.
        """
        session = self._get_session()
        try:
            q = session.query(JobModel)
            if not include_payload:
                q = q.options(defer(JobModel.payload))
            job = q.filter(JobModel.optimization_id == optimization_id).first()
            if not job:
                raise KeyError(f"Job '{optimization_id}' not found")
            return self._job_to_dict(job, include_payload=include_payload)
        finally:
            session.close()

    def get_job_and_payload_username(
        self, optimization_id: str, *, include_result: bool = True
    ) -> tuple[JobRecord, Any]:
        """Retrieve a job without its payload, plus the one payload member the access rules read.

        Args:
            optimization_id: ID of the job to fetch.
            include_result: When ``False``, the (potentially multi-MB)
                ``result`` also stays in the database and is reported as ``None``.

        Returns:
            The ``JobRecord`` with ``payload`` as ``None``, and the decoded
            ``payload["username"]``, or ``None`` when the payload has none.

        Raises:
            KeyError: When the job does not exist.
        """
        session = self._get_session()
        try:
            deferred = (
                [defer(JobModel.payload)] if include_result else [defer(JobModel.payload), defer(JobModel.result)]
            )
            row = (
                session.query(JobModel, JobModel.payload["username"])
                .options(*deferred)
                .filter(JobModel.optimization_id == optimization_id)
                .first()
            )
            if row is None:
                raise KeyError(f"Job '{optimization_id}' not found")
            return self._job_to_dict(row[0], include_payload=False, include_result=include_result), row[1]
        finally:
            session.close()

    def get_job_status_fields(self, optimization_id: str, *, with_counts: bool = False) -> JobRecord:
        """Retrieve only the live-polling fields for a job.

        Selects the status columns plus the budget id and owner directly so the
        per-job SSE loop can poll every few seconds without re-reading the
        ``payload`` JSONB that :meth:`get_job` materializes.

        Args:
            optimization_id: ID of the job to read.
            with_counts: Also count the job's log entries and progress events
                in the same statement.

        Returns:
            A partial ``JobRecord`` with ``status``, ``message`` and
            ``latest_metrics``, plus ``log_count`` and ``progress_count``
            when ``with_counts``.

        Raises:
            KeyError: When the job does not exist.
        """
        counts = (
            [
                select(func.count())
                .select_from(model)
                .where(model.optimization_id == optimization_id)
                .scalar_subquery()
                .label(label)
                for model, label in ((LogEntryModel, "log_count"), (ProgressEventModel, "progress_count"))
            ]
            if with_counts
            else []
        )
        session = self._get_session()
        try:
            row = (
                session.query(
                    JobModel.status,
                    JobModel.message,
                    JobModel.latest_metrics,
                    JobModel.recovery,
                    JobModel.terminal_evidence,
                    JobModel.stop_reason,
                    JobModel.result_availability,
                    JobModel.execution_budget_id,
                    JobModel.username,
                    *counts,
                )
                .filter(JobModel.optimization_id == optimization_id)
                .first()
            )
            if row is None:
                raise KeyError(f"Job '{optimization_id}' not found")
            return cast(
                JobRecord,
                {
                    "status": row[0],
                    "message": row[1],
                    "latest_metrics": row[2] or {},
                    "recovery": row[3],
                    "terminal_evidence": row[4],
                    "stop_reason": row[5],
                    "result_availability": row[6],
                    "execution_budget_id": row[7],
                    "username": row[8],
                    **({"log_count": row[9], "progress_count": row[10]} if with_counts else {}),
                },
            )
        finally:
            session.close()

    def job_exists(self, optimization_id: str) -> bool:
        """Return ``True`` if the job exists in the database.

        Args:
            optimization_id: ID to check.

        Returns:
            Whether the row is present.
        """
        session = self._get_session()
        try:
            return (
                session.query(JobModel.optimization_id).filter(JobModel.optimization_id == optimization_id).first()
                is not None
            )
        finally:
            session.close()

    def delete_job(self, optimization_id: str) -> None:
        """Delete a job and all its associated logs and progress events.

        Missing IDs are a silent no-op.

        Args:
            optimization_id: ID of the job to remove.

        Raises:
            TreePurgeError: When a step log shard fails, or the run records a shard that the map does not
                have; the job stays.
        """
        session = self._get_session()
        try:
            delete_run_rows(session, [optimization_id], self._job_embeddings([optimization_id]))
            # The job cascade drops the steps, so their packs are marked first, or their bytes in shared
            # packs stay forever (SKY-733).
            mark_run_packs(session, [optimization_id], self.step_log_shards)
            session.query(JobModel).filter(JobModel.optimization_id == optimization_id).delete()
            # The cascade stops at the main database, so the other step log shards delete the steps, as
            # the last step before the main commit. The databases have no two-phase commit: a main
            # commit that still fails leaves the shard steps deleted and the job in place.
            purge_run_shards([optimization_id], self.step_log_shards)
            session.commit()
        finally:
            session.close()
        self._evict_job_counters([optimization_id])

    def _job_embeddings(self, optimization_ids: list[str]) -> ColumnElement[bool] | None:
        """Select the embedding rows that a job delete removes.

        Args:
            optimization_ids: Job ids being deleted.

        Returns:
            The rows of these jobs, or ``None`` when embeddings are off.
        """
        if not settings.embeddings_enabled:
            return None
        return JobEmbeddingModel.optimization_id.in_(optimization_ids)

    def _evict_job_counters(self, optimization_ids: list[str]) -> None:
        """Drop the per-job in-memory bookkeeping for deleted jobs.

        The sticky-tqdm map and the sampled trim counters are keyed by
        optimization id and otherwise live for the process lifetime — without
        eviction a long-lived store grows one entry per job ever processed.

        Args:
            optimization_ids: IDs whose in-memory entries should be dropped.
        """
        if hasattr(self, "_tqdm_sticky"):
            with self._tqdm_sticky_lock:
                for oid in optimization_ids:
                    self._tqdm_sticky.pop(oid, None)
        if hasattr(self, "_progress_event_counters"):
            with self._progress_counter_lock:
                for oid in optimization_ids:
                    self._progress_event_counters.pop(oid, None)
        if hasattr(self, "_log_append_counters"):
            with self._log_counter_lock:
                for oid in optimization_ids:
                    self._log_append_counters.pop(oid, None)

    def get_jobs_status_by_ids(self, optimization_ids: list[str]) -> dict[str, str]:
        """Return a ``{id: status}`` map for the requested IDs.

        Runs a single ``SELECT ... WHERE optimization_id IN (...)``
        so batch existence + status checks cost one round trip
        regardless of how many IDs are supplied.

        Args:
            optimization_ids: IDs to look up.

        Returns:
            Mapping of present IDs to their status strings; missing IDs
            are simply absent from the result.
        """
        if not optimization_ids:
            return {}
        session = self._get_session()
        try:
            rows = (
                session.query(JobModel.optimization_id, JobModel.status)
                .filter(JobModel.optimization_id.in_(optimization_ids))
                .all()
            )
            return {r[0]: r[1] for r in rows}
        finally:
            session.close()

    def delete_jobs(self, optimization_ids: list[str]) -> int:
        """Hard-delete a batch of jobs in a single transaction.

        Drops the associated log, progress-event, embedding and checkpoint rows
        first then commits once, so the round-trip cost is bounded regardless of
        batch size.

        Args:
            optimization_ids: IDs to remove. Duplicates and missing IDs are tolerated.

        Returns:
            The number of job rows actually deleted.

        Raises:
            TreePurgeError: When a step log shard fails, or a run records a shard that the map does not
                have; the jobs stay.
        """
        if not optimization_ids:
            return 0
        session = self._get_session()
        try:
            delete_run_rows(session, optimization_ids, self._job_embeddings(optimization_ids))
            # The job cascade drops the steps, so their packs are marked first, or their bytes in shared
            # packs stay forever (SKY-733).
            mark_run_packs(session, optimization_ids, self.step_log_shards)
            deleted = (
                session.query(JobModel)
                .filter(JobModel.optimization_id.in_(optimization_ids))
                .delete(synchronize_session=False)
            )
            # As in delete_job: the other shards delete the steps last, right before the main commit.
            purge_run_shards(optimization_ids, self.step_log_shards)
            session.commit()
        finally:
            session.close()
        self._evict_job_counters(optimization_ids)
        return int(deleted or 0)

    def get_agent_run(self, optimization_id: str, run_id: int) -> dict[str, Any] | None:
        """Return one sandboxed agent run's record, or ``None``.

        Args:
            optimization_id: Owning job id.
            run_id: The run's ordinal within the job.

        Returns:
            The record, or ``None`` when no row exists.
        """
        return self._agent_runs.get(optimization_id, run_id)

    def list_run_calls(
        self, optimization_id: str, candidate_id: str, *, since: int = 0, limit: int = 100
    ) -> list[dict]:
        """Return a candidate's relay calls after the ``since`` cursor, oldest first.

        Args:
            optimization_id: Owning job id.
            candidate_id: The candidate within the run.
            since: The last call ``seq`` the caller holds.
            limit: The most calls to return.

        Returns:
            The call records.
        """
        return self._run_calls.list_calls(optimization_id, candidate_id, since=since, limit=limit)

    def get_run_candidate(self, optimization_id: str, candidate_id: str) -> dict | None:
        """Return one candidate's summary, or ``None`` when the run has no such candidate.

        Args:
            optimization_id: Owning job id.
            candidate_id: The candidate within the run.

        Returns:
            The candidate summary, or ``None``.
        """
        return self._run_calls.get_candidate(optimization_id, candidate_id)

    def list_run_candidates(self, optimization_id: str, *, limit: int = 100, offset: int = 0) -> list[dict]:
        """Return one page of the run's candidates with role, state, call count and cost so far.

        Args:
            optimization_id: Owning job id.
            limit: The most candidates to return.
            offset: The number of candidates to skip, in start order.

        Returns:
            One summary for each candidate on the page.
        """
        return self._run_calls.list_candidates(optimization_id, limit=limit, offset=offset)

    def save_gepa_checkpoint(
        self,
        optimization_id: str,
        data: bytes,
        iteration: int,
        pair_index: int = -1,
        *,
        manifest: dict[str, Any] | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        """Persist (or replace) the latest GEPA state blob for one run.

        Args:
            optimization_id: Owning job id.
            data: Raw ``gepa_state.bin`` bytes for the latest iteration.
            iteration: The iteration index the state was saved at.
            pair_index: Checkpoint key; ``-1`` for a run.
            manifest: Exact engine and task evidence for compatible restoration.
            expected_generation: Current worker epoch authorizing publication.

        Returns:
            Whether the checkpoint was accepted.
        """
        return self._checkpoints.put(
            optimization_id,
            data=data,
            iteration=iteration,
            pair_index=pair_index,
            manifest=manifest,
            expected_generation=expected_generation,
        )

    def get_gepa_checkpoint(self, optimization_id: str, pair_index: int = -1) -> GepaCheckpoint | None:
        """Return the saved GEPA checkpoint for one run/pair, or ``None``.

        Args:
            optimization_id: Job whose checkpoint is read.
            pair_index: Checkpoint key; ``-1`` for a run.

        Returns:
            The :class:`GepaCheckpoint` (state bytes plus iteration), or ``None``.
        """
        return self._checkpoints.get(optimization_id, pair_index)

    def delete_gepa_checkpoint(self, optimization_id: str, pair_index: int = -1) -> None:
        """Drop one run/pair's GEPA checkpoint (no-op when absent).

        Args:
            optimization_id: Owning job id.
            pair_index: Checkpoint key; ``-1`` for a run.
        """
        self._checkpoints.delete(optimization_id, pair_index)

    def payload_targets(self, optimization_ids: list[str]) -> dict[str, dict[str, Any] | None]:
        """Read only the ``target`` and ``judge`` members of each payload, in one query.

        The list rows load without the payload. This read gives the retired-target
        check what it needs, without the multi-MB training set (SKY-834).

        Args:
            optimization_ids: Jobs to read.

        Returns:
            For each id found, a payload that holds only its ``target`` and ``judge``
            members, or ``None`` when the job has no payload. A SQL ``NULL`` and a
            JSON ``null`` payload both give ``None``, as the full row reads them.
        """
        if not optimization_ids:
            return {}
        # The type function reads the JSON kind without serializing the multi-MB payload.
        json_type = func.jsonb_typeof if self._engine.dialect.name == "postgresql" else func.json_type
        session = self._get_session()
        try:
            rows = (
                session.query(
                    JobModel.optimization_id,
                    json_type(JobModel.payload),
                    JobModel.payload["target"],
                    JobModel.payload["judge"],
                )
                .filter(JobModel.optimization_id.in_(optimization_ids))
                .all()
            )
        finally:
            session.close()
        return {
            oid: None
            if kind in (None, "null")
            else {key: value for key, value in (("target", target), ("judge", judge)) if value is not None}
            for oid, kind, target, judge in rows
        }

    def has_gepa_checkpoint(self, optimization_id: str) -> bool:
        """Return whether any resumable GEPA checkpoint exists for ``optimization_id``.

        Cheap key-only existence check used to gate
        the per-job ``resumable`` flag on the list/detail read paths.

        Args:
            optimization_id: Job to test.

        Returns:
            ``True`` when at least one checkpoint row exists.
        """
        return self._checkpoints.has_any(optimization_id)

    def has_compatible_gepa_checkpoint(self, optimization_id: str) -> bool:
        """Expose recovery only after source, task, runtime, and integrity checks pass.

        Args:
            optimization_id: Job whose checkpoint evidence is inspected.

        Returns:
            Whether the current worker can restore every saved state blob.
        """
        return bool(self._compatible_checkpoint_ids([optimization_id]))

    def resumable_state_ids(self, optimization_ids: list[str]) -> set[str]:
        """Return only jobs with fully compatible persisted recovery evidence.

        Args:
            optimization_ids: Candidate job ids after cheap status checks.

        Returns:
            The subset with a supported, intact checkpoint for this runtime.
        """
        return self._compatible_checkpoint_ids(optimization_ids)

    def _compatible_checkpoint_ids(self, optimization_ids: list[str]) -> set[str]:
        """Return the jobs whose every saved checkpoint this worker can restore.

        Args:
            optimization_ids: Candidate job ids; an unknown id is left out.

        Returns:
            The subset that passes the source, task, runtime, and integrity checks.
        """
        if not optimization_ids:
            return set()
        # PostgreSQL hashes the multi-MB columns itself, so only the hashes travel. SQLite has no sha256.
        hashes = self._engine.dialect.name == "postgresql"
        payload_key = func.encode(func.sha256(func.convert_to(cast_column(JobModel.payload, Text), "UTF8")), "hex")
        state_hash = func.encode(func.sha256(GepaCheckpointModel.data), "hex")
        session = self._get_session()
        try:
            rows = (
                session.query(
                    JobModel.optimization_id,
                    JobModel.code_version,
                    JobModel.sandbox_image,
                    (payload_key if hashes else null()).label("payload_key"),
                    GepaCheckpointModel.manifest,
                    (state_hash if hashes else GepaCheckpointModel.data).label("state"),
                )
                .join(GepaCheckpointModel, GepaCheckpointModel.optimization_id == JobModel.optimization_id)
                .filter(
                    JobModel.optimization_id.in_(optimization_ids),
                    JobModel.execution_budget_id.is_not(None),
                    # A run pinned to a sandbox image resumes on any worker version: its
                    # optimizer, code included, lives in that image, not in the worker.
                    or_(JobModel.sandbox_image.is_not(None), JobModel.code_version == self._current_code_version),
                )
                .all()
            )
            configurations: dict[str, str | None] = {}
            for row in rows:
                identifier = row.optimization_id
                if identifier in configurations:
                    continue
                # One lookup with a default: another thread can clear the memo between a test and a read.
                known = _CONFIGURATION_HASHES.get(row.payload_key, "")
                if known != "":
                    configurations[identifier] = known
                    continue
                # The key comes with the payload it names, because the row can change after the first query.
                loaded = (
                    session.query(JobModel.payload, (payload_key if hashes else null()).label("payload_key"))
                    .filter(JobModel.optimization_id == identifier)
                    .first()
                )
                payload = (loaded.payload if loaded is not None else None) or {}
                configurations[identifier] = configuration_hash(payload) if supports_checkpoint(payload) else None
                if loaded is not None and loaded.payload_key is not None:
                    if len(_CONFIGURATION_HASHES) >= _CONFIGURATION_HASHES_MAX:
                        _CONFIGURATION_HASHES.clear()
                    _CONFIGURATION_HASHES[loaded.payload_key] = configurations[identifier]
        finally:
            session.close()
        runtime = functools.cache(worker_runtime)
        compatible = set(configurations)
        for row in rows:
            try:
                validate_checkpoint_hashes(
                    row.state if hashes else hashlib.sha256(row.state).hexdigest(),
                    row.manifest,
                    configurations[row.optimization_id],
                    row.code_version,
                    sandbox_image=row.sandbox_image,
                    runtime=runtime,
                )
            except CheckpointCompatibilityError:
                compatible.discard(row.optimization_id)
        return compatible

    def requeue_for_resume(
        self,
        optimization_id: str,
        *,
        bump_attempts: bool = True,
        expected_generation: int | None = None,
        budget_service: Any = None,
        automatic: bool = False,
    ) -> int | None:
        """Re-queue a terminal job in place so a worker resumes it from its checkpoint.

        Flips the existing row back to ``pending`` — same id, payload, seed and
        budget — and clears the prior claim/lease. A resume increments
        ``attempts`` against the ``job_max_attempts`` cap unless the caller
        passes ``bump_attempts=False``. The caller owns the resumability preconditions.

        The finished leg's wall-clock duration is folded into
        ``accumulated_runtime_seconds`` before ``started_at``/``completed_at`` are
        cleared, so the resumed run's elapsed timer measures net active compute
        across all legs and excludes the paused gap between them.

        An ``automatic`` requeue recovers a run whose worker went away: it takes
        a still-active row instead of a terminal one, and a top-level run with
        no checkpoint yet starts again from the beginning. A manual resume of a
        run the orphan sweep stopped as interrupted may start again the same way.

        A run with step log rows resumes from its committed steps, with or
        without a checkpoint (SKY-711). Its automatic resumes count against
        ``MAX_AUTOMATIC_RESUMES`` instead of ``job_max_attempts``; 4 is above
        the default ``job_max_attempts`` of 3, so a step log run gets more tries.
        Only an automatic requeue adds 1 to ``automatic_resumes``, so a manual
        resume does not use up the cap (SKY-801). ``attempts`` counts both.

        Args:
            optimization_id: The job to resume.
            bump_attempts: Whether to count this re-queue against the attempt cap.
            expected_generation: Fenced publication generation observed by the caller.
            budget_service: Authoritative funding and dispatch fence for a protected job.
            automatic: Whether the orphan sweep recovers an interrupted active run.

        Returns:
            The new attempt count, or ``None`` when the job row is missing, was
            changed concurrently, waits for in-flight usage, hit its budget, or
            lost the last automatic resume to another sweep.
        """
        session = self._get_session()
        try:
            job = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .with_for_update()
                .one_or_none()
            )
            if job is None:
                return None
            allowed = (
                {"running", "validating"} if automatic else {"failed", "cancelled", "paused", "success", "stopped"}
            )
            if job.status not in allowed or (
                expected_generation is not None and job.execution_generation != expected_generation
            ):
                return None
            checkpoints = self._checkpoints.list_for_optimization(optimization_id)
            # A run the orphan sweep stopped keeps its interrupted generation, so a
            # manual resume of it may start again like the automatic requeue.
            resumes_interrupted = (
                not automatic
                and isinstance(job.recovery, dict)
                and job.recovery.get("interrupted_budget_generation") is not None
            )
            # Each agent keeps its steps up to its own newest one, so the agent whose
            # newest step is the oldest bounds the work that the run keeps. An agent's
            # lease names its steps, so the waiver matches it by step id. The other
            # operations carry no agent id, so the bound is the same for all agents:
            # - An agent with no committed step is not seen. Its work before the
            #   bound stays billed, though it runs again.
            # - An agent that stopped early moves the bound back. Later work of the
            #   other agents is waived, though they keep it.
            # A per-agent waiver needs the agent id on execution operations; add it
            # before an engine with more than one agent writes the step log.
            # created_at is the time the pack was applied, not the commit time, so
            # the bound can be a flush window late (SKY-711 follow-up).
            # The jobs row lock stays held while the shard answers, as in a step log flush, so no step lands in between.
            shard = job.step_log_shard or MAIN
            if shard not in self.step_log_shards.names():
                raise UnroutableRunError(
                    f"run {optimization_id} records step log shard {shard!r}, which this pod does not have"
                )
            if shard == MAIN:
                step_resume_at = _step_resume_at(session, optimization_id)
                kept_steps = _stored_step_ids(session, optimization_id)
            else:
                with Session(self.step_log_shards.engine(shard)) as shard_session:
                    step_resume_at = _step_resume_at(shard_session, optimization_id)
                    kept_steps = _stored_step_ids(shard_session, optimization_id)
            fresh_restart = (automatic or resumes_interrupted) and not checkpoints and step_resume_at is None
            if not checkpoints and step_resume_at is None and not fresh_restart:
                raise CheckpointCompatibilityError("No completed compatible checkpoint is available.")
            for checkpoint in checkpoints:
                validate_checkpoint(
                    checkpoint.data,
                    checkpoint.manifest,
                    job.payload or {},
                    job.code_version,
                    sandbox_image=job.sandbox_image,
                )
            if checkpoints and job.sandbox_image is None and job.code_version != self._current_code_version:
                raise CheckpointCompatibilityError("No compatible worker version is available for this checkpoint.")
            if job.execution_budget_id is None:
                raise CheckpointCompatibilityError(
                    "This run has no verified cumulative execution budget; authorize a new run instead."
                )
            current_attempt = int(job.attempts or 0)
            # attempts counts automatic resumes too, so they use up the manual limit
            # of job_max_attempts; SKY-801 keeps this, and only the automatic cap
            # ignores manual resumes.
            step_capped = automatic and step_resume_at is not None
            if step_capped:
                if bump_attempts and int(job.automatic_resumes or 0) >= MAX_AUTOMATIC_RESUMES:
                    raise CheckpointCompatibilityError(
                        f"This run reached its limit of {MAX_AUTOMATIC_RESUMES} automatic resumes."
                    )
            elif bump_attempts and current_attempt + 1 >= settings.job_max_attempts:
                raise CheckpointCompatibilityError("This run has reached its resume attempt limit.")
            if job.execution_budget_id is not None:
                if budget_service is None:
                    raise CheckpointCompatibilityError("Recovery requires the authoritative budget service.")
                waiting_for_usage = (
                    isinstance(job.recovery, dict)
                    and job.recovery.get("state") == "recovering"
                    and job.recovery.get("phase") == "waiting_for_usage"
                )
                if not waiting_for_usage:
                    fenced = budget_service.fence_generation(
                        job.execution_budget_id,
                        job.username,
                        expected_generation=job.execution_budget_generation,
                        session=session,
                    )
                    job.execution_budget_generation = fenced.generation
                    job.execution_generation = int(job.execution_generation or 0) + 1
                    job.payload = {**(job.payload or {}), "execution_budget_generation": fenced.generation}
                    previous = job.recovery if isinstance(job.recovery, dict) else {}
                    cause = previous.get("cause")
                    # A manual resume of a run the orphan sweep stopped carries the
                    # sweep's interrupted generation, not the one it fences now.
                    interrupted = (
                        int(fenced.generation) - 1 if automatic else previous.get("interrupted_budget_generation")
                    )
                    job.recovery = {
                        "state": "recovering",
                        "phase": "waiting_for_usage",
                        "reason": "Reconciling interrupted requests before resuming.",
                        "execution_generation": int(job.execution_generation or 0) + 1,
                        "waiting_since": datetime.now(UTC).isoformat(),
                        **({"cause": cause} if cause else {}),
                        **({"interrupted_budget_generation": interrupted} if interrupted is not None else {}),
                    }
                    fenced_generation = job.execution_generation
                    previous_status = job.status
                    fenced_recovery = job.recovery
                    session.commit()
                    job = (
                        session.query(JobModel)
                        .filter(
                            JobModel.optimization_id == optimization_id,
                            JobModel.execution_generation == fenced_generation,
                            JobModel.status == previous_status,
                        )
                        .populate_existing()
                        .with_for_update()
                        .one_or_none()
                    )
                    if job is None:
                        _leave_sweep_recovery(
                            session, optimization_id, fenced_generation, _interrupted_recovery(fenced_recovery)
                        )
                        return None
                budget = budget_service.get(job.execution_budget_id, job.username)
                if budget.pending_operations or budget.reserved_cents:
                    tracked = _track_usage_wait(job.recovery, budget) if isinstance(job.recovery, dict) else None
                    if tracked is not None:
                        job.recovery = tracked
                        session.commit()
                    return None
                interrupted = (
                    job.recovery.get("interrupted_budget_generation") if isinstance(job.recovery, dict) else None
                )
                if automatic or interrupted is not None:
                    # The earliest pair checkpoint bounds what every pair keeps;
                    # work that settled after it runs again and is not charged twice.
                    # A step log run keeps its committed steps; with checkpoints too,
                    # the earlier of the two bounds what the run keeps.
                    bounds = [] if fresh_restart else [step_resume_at]
                    if checkpoints and not fresh_restart:
                        bounds.append(
                            session.query(func.min(GepaCheckpointModel.updated_at))
                            .filter(GepaCheckpointModel.optimization_id == optimization_id)
                            .scalar()
                        )
                    known = [bound for bound in bounds if bound is not None]
                    resumed_from = min(known) if known else None
                    interrupted = (
                        int(interrupted) if interrupted is not None else int(job.execution_budget_generation or 0) - 1
                    )
                    budget_service.waive_interrupted_work(
                        job.execution_budget_id,
                        job.username,
                        generation=interrupted,
                        settled_after=resumed_from,
                        kept_steps=kept_steps,
                    )
                    budget = budget_service.get(job.execution_budget_id, job.username)
                if budget.state == "closed" and budget.available_cents > 0:
                    budget = budget_service.resume_admission(
                        job.execution_budget_id,
                        job.username,
                        expected_generation=job.execution_budget_generation,
                        automatic=automatic,
                    )
                if budget.available_cents <= 0 or budget.blocked_reason is not None:
                    if automatic:
                        # A user's stop can close admission after the reads above, and it
                        # wins over the budget stop (SKY-814). This read holds the budget
                        # row lock until the commit below.
                        budget = budget_service.get(job.execution_budget_id, job.username, session=session)
                        if budget.blocked_reason in USER_STOP_REASONS:
                            _end_user_stopped_requeue(
                                session,
                                optimization_id,
                                int(job.execution_generation or 0),
                                _interrupted_recovery(job.recovery, interrupted),
                                budget.blocked_reason,
                            )
                            return None
                    if budget.blocked_reason is None:
                        budget_service.stop_admission(
                            job.execution_budget_id,
                            job.username,
                            reason="budget_reached",
                            session=session,
                        )
                    # The rows that the previous end closed get this end's time, so a later resume finds them.
                    reopen_run_candidates(session, optimization_id, job.completed_at)
                    _mark_resume_budget_stop(job)
                    close_run_candidates(session, optimization_id, job.status, job.completed_at)
                    ended_generation = int(job.execution_generation or 0)
                    session.commit()
                    if automatic:
                        self._note_ended_orphan(optimization_id, ended_generation)
                    return None
                if automatic:
                    # A user's stop can close admission after the reads above. This
                    # read holds the budget row lock until the requeue commits, so a
                    # later stop waits and then finds the run pending (SKY-814).
                    budget = budget_service.get(job.execution_budget_id, job.username, session=session)
                    if budget.blocked_reason in USER_STOP_REASONS:
                        _end_user_stopped_requeue(
                            session,
                            optimization_id,
                            int(job.execution_generation or 0),
                            _interrupted_recovery(job.recovery, interrupted),
                            budget.blocked_reason,
                        )
                        return None
                    kept_recovery = _interrupted_recovery(job.recovery, interrupted)
            held_generation = int(job.execution_generation or 0)
            # SQLite has no row lock, so a user's cancel or pause can land after the
            # reads above. This compare-and-set requeues only the row as it was read,
            # so the user's status write is never lost (SKY-814). A user stop closed
            # admission before its status write, so the budget stays closed.
            claimed = (
                session.query(JobModel)
                .filter(
                    JobModel.optimization_id == optimization_id,
                    JobModel.status == job.status,
                    JobModel.execution_generation == held_generation,
                )
                .update({JobModel.execution_generation: held_generation + 1}, synchronize_session=False)
            )
            if not claimed:
                recovery = _interrupted_recovery(job.recovery)
                session.rollback()
                _leave_sweep_recovery(session, optimization_id, held_generation, recovery)
                return None
            job.execution_generation = held_generation + 1
            job.stop_reason = None
            job.recovery = None
            current = int(job.attempts or 0)
            next_attempt = current + 1 if bump_attempts else current
            job.attempts = next_attempt  # type: ignore[assignment]
            # Neither a step log resume nor a fresh restart has a checkpoint tied to one worker version.
            if not checkpoints or (automatic and job.sandbox_image is not None):
                # The sweep or the API can run on a pod of the version a deploy is
                # replacing; an unversioned row stays claimable by the workers that remain.
                job.code_version = None  # type: ignore[assignment]
            elif job.sandbox_image is not None:
                # Workers claim only their own version's jobs; a pinned image carries
                # the optimizer, so the current workers can run it.
                job.code_version = self._current_code_version  # type: ignore[assignment]
            # A hard crash leaves its trials running, and a claim takes only
            # pending and retryable_failed rows, so the resume would skip them.
            # This reset is safe here: the job is terminal or its lease expired,
            # the budget generation is fenced, and no reserved or pending budget
            # usage is left, so no worker of the old generation still runs paid
            # work. A late write of an old attempt cannot land, because
            # finish_trial matches the attempt number and the running status.
            # Skynet pays for the crash (SKY-406 D3), so the attempt counts as
            # interrupted and does not use a retry of the policy.
            session.query(SandboxTrialModel).filter(
                SandboxTrialModel.optimization_id == optimization_id,
                SandboxTrialModel.status == TrialStatus.RUNNING.value,
            ).update(
                {
                    SandboxTrialModel.status: TrialStatus.RETRYABLE_FAILED.value,
                    SandboxTrialModel.interrupted: SandboxTrialModel.interrupted + 1,
                    SandboxTrialModel.error: "interrupted: the worker stopped before the attempt ended",
                    SandboxTrialModel.updated_at: datetime.now(UTC),
                },
                synchronize_session=False,
            )
            reopen_run_candidates(session, optimization_id, job.completed_at)
            job.status = "pending"  # type: ignore[assignment]
            job.claimed_by = None  # type: ignore[assignment]
            job.claimed_at = None  # type: ignore[assignment]
            job.lease_expires_at = None  # type: ignore[assignment]
            # Fold the just-finished leg's exact duration into the running total
            # before the timestamps are cleared, so the resumed run's elapsed timer
            # reflects net active compute across legs and never the paused gap.
            if job.started_at is not None:
                leg_start = job.started_at if job.started_at.tzinfo else job.started_at.replace(tzinfo=UTC)
                leg_end_raw = job.completed_at or datetime.now(UTC)
                leg_end = leg_end_raw if leg_end_raw.tzinfo else leg_end_raw.replace(tzinfo=UTC)
                job.accumulated_runtime_seconds = float(  # type: ignore[assignment]
                    job.accumulated_runtime_seconds or 0.0
                ) + max(0.0, (leg_end - leg_start).total_seconds())
            job.completed_at = None  # type: ignore[assignment]
            job.started_at = None  # type: ignore[assignment]
            if fresh_restart:
                job.message = "Starting again after a worker restart"  # type: ignore[assignment]
            elif automatic:
                job.message = "Resuming after a worker restart"  # type: ignore[assignment]
            else:
                job.message = "Resuming"  # type: ignore[assignment]
            if automatic and bump_attempts:
                # On PostgreSQL the row lock above serializes two sweeps. The cap in
                # this UPDATE keeps MAX_AUTOMATIC_RESUMES where there is no row lock.
                counted = (
                    session.query(JobModel)
                    .filter(
                        JobModel.optimization_id == optimization_id,
                        *([JobModel.automatic_resumes < MAX_AUTOMATIC_RESUMES] if step_capped else []),
                    )
                    .update(
                        {JobModel.automatic_resumes: JobModel.automatic_resumes + 1},
                        synchronize_session=False,
                    )
                )
                if not counted:
                    budget_id, username = job.execution_budget_id, job.username
                    session.rollback()
                    now = datetime.now(UTC)
                    # After the rollback this sweep may not end the run: it can see a
                    # moved generation, or a usage wait that has not expired, and the
                    # run would stay running until the next sweep. End it now with the
                    # cap error, and close the admission that the resume reopened. When
                    # the wait has expired, this write runs first, so the run keeps the
                    # cap error, not the sweep's interrupted end. The guard on the
                    # generation and the status leaves alone a run that another sweep
                    # requeued or a worker claimed since.
                    ended = (
                        session.query(JobModel)
                        .filter(
                            JobModel.optimization_id == optimization_id,
                            JobModel.execution_generation == held_generation,
                            JobModel.status.in_(("running", "validating")),
                        )
                        .update(
                            {
                                JobModel.status: "failed",
                                JobModel.stop_reason: "interrupted",
                                JobModel.completed_at: now,
                                JobModel.message: (
                                    f"{ORPHANED_RUN_RECOVERY_FAILED_MESSAGE} "
                                    f"This run reached its limit of {MAX_AUTOMATIC_RESUMES} automatic resumes."
                                ),
                                JobModel.recovery: None,
                                JobModel.claimed_by: None,
                                JobModel.claimed_at: None,
                                JobModel.lease_expires_at: None,
                            },
                            synchronize_session=False,
                        )
                    )
                    if not ended:
                        session.rollback()
                        return None
                    # The rollback ended the budget row lock, so a user's stop can
                    # close admission since. The user's stop wins over the failure,
                    # and the run must not fail or notify (SKY-814).
                    budget = budget_service.get(budget_id, username, session=session)
                    if budget.blocked_reason in USER_STOP_REASONS:
                        session.rollback()
                        _end_user_stopped_requeue(
                            session, optimization_id, held_generation, kept_recovery, budget.blocked_reason
                        )
                        return None
                    # The resume above can reopen admission. Close it in the same
                    # transaction as the failure, so a run that another sweep
                    # requeued keeps its admission open.
                    budget_service.stop_admission(budget_id, username, reason="job_failed", session=session)
                    close_run_candidates(session, optimization_id, "failed", now)
                    session.commit()
                    self._note_ended_orphan(optimization_id, held_generation)
                    return None
            session.commit()
            return next_attempt
        finally:
            session.close()

    def pin_sandbox_image(self, optimization_id: str, image: str) -> str:
        """Record the image a protected run executes in, keeping any earlier pin.

        Args:
            optimization_id: The run about to open its sandbox.
            image: The deployment's current image, used only when none is pinned.

        Returns:
            The image every sandbox of this run must boot from.

        Raises:
            KeyError: When the job row does not exist.
        """
        session = self._get_session()
        try:
            job = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .with_for_update()
                .one_or_none()
            )
            if job is None:
                raise KeyError(optimization_id)
            if job.sandbox_image is None:
                job.sandbox_image = image  # type: ignore[assignment]
                session.commit()
            return str(job.sandbox_image)
        finally:
            session.close()

    def pin_box_images(self, optimization_id: str, images: dict[str, Any]) -> dict[str, Any]:
        """Record the user image of each box of a run, keeping any earlier pin (SKY-737).

        Args:
            optimization_id: The run about to open its boxes.
            images: The box image facts by role (``run``, ``metric``), used only when none is pinned.

        Returns:
            The box images every box of this run must boot from.

        Raises:
            KeyError: When the job row does not exist.
        """
        session = self._get_session()
        try:
            job = (
                session.query(JobModel)
                .filter(JobModel.optimization_id == optimization_id)
                .with_for_update()
                .one_or_none()
            )
            if job is None:
                raise KeyError(optimization_id)
            if job.box_images is None:
                job.box_images = images  # type: ignore[assignment]
                session.commit()
            return dict(job.box_images or {})
        finally:
            session.close()

    def requeue_for_rerun(self, optimization_id: str) -> bool:
        """Reset a terminal job in place for a clean from-scratch re-run.

        Unlike :meth:`requeue_for_resume`, which keeps the checkpoint and
        continues GEPA where it stopped, this discards every artefact of the
        previous attempt — logs, progress events, the search embedding, GEPA
        checkpoints — and zeroes the row's runtime,
        result and attempt bookkeeping. Only the immutable identity (id, name,
        owner, payload) survives, so a worker re-runs the same configuration
        from iteration zero under the same id. The child-row deletes mirror
        :meth:`delete_job`, minus the ``JobModel`` row itself.

        Args:
            optimization_id: The job to reset and re-queue.

        Returns:
            ``True`` when the row existed and was reset, ``False`` when missing.
        """
        session = self._get_session()
        try:
            job = session.get(JobModel, optimization_id)
            if job is None:
                return False
            session.query(LogEntryModel).filter(LogEntryModel.optimization_id == optimization_id).delete()
            session.query(ProgressEventModel).filter(ProgressEventModel.optimization_id == optimization_id).delete()
            if settings.embeddings_enabled:
                session.query(JobEmbeddingModel).filter(JobEmbeddingModel.optimization_id == optimization_id).delete()
            session.query(GepaCheckpointModel).filter(GepaCheckpointModel.optimization_id == optimization_id).delete()
            session.query(SandboxTrialModel).filter(SandboxTrialModel.optimization_id == optimization_id).delete()
            session.query(BlackboxAgentRunModel).filter(
                BlackboxAgentRunModel.optimization_id == optimization_id
            ).delete()
            session.query(RunCallModel).filter(RunCallModel.optimization_id == optimization_id).delete()
            session.query(RunCandidateModel).filter(RunCandidateModel.optimization_id == optimization_id).delete()
            job.status = "pending"  # type: ignore[assignment]
            job.started_at = None  # type: ignore[assignment]
            job.completed_at = None  # type: ignore[assignment]
            job.estimated_remaining_seconds = None  # type: ignore[assignment]
            job.message = None  # type: ignore[assignment]
            job.latest_metrics = {}  # type: ignore[assignment]
            job.result = None  # type: ignore[assignment]
            job.attempts = 0  # type: ignore[assignment]
            job.automatic_resumes = 0  # type: ignore[assignment]
            job.sandbox_image = None  # type: ignore[assignment]
            job.box_images = None  # type: ignore[assignment]
            job.claimed_by = None  # type: ignore[assignment]
            job.claimed_at = None  # type: ignore[assignment]
            job.lease_expires_at = None  # type: ignore[assignment]
            # Cleared so the fresh run is free to emit its own completion
            # notification — the flag is a single-shot guard set per finished run.
            job.notified_at = None  # type: ignore[assignment]
            job.notification_claims = None  # type: ignore[assignment]
            job.accumulated_runtime_seconds = 0.0  # type: ignore[assignment]
            # The result is gone, so the footprint shrinks to payload + overview.
            job.stored_bytes = sum(  # type: ignore[assignment]
                json_byte_size(getattr(job, col)) for col in _STORED_BYTES_JSON_COLUMNS
            )
            session.commit()
            return True
        finally:
            session.close()

    def get_user_quota_override(self, username: str) -> tuple[bool, int | None]:
        """Return the live quota override row for ``username`` if present.

        Args:
            username: User identifier to resolve case-insensitively.

        Returns:
            ``(False, None)`` when no row exists, otherwise ``(True, quota)``.
            A present ``None`` quota means unlimited.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            return False, None
        session = self._get_session()
        try:
            row = session.get(UserQuotaOverrideModel, normalized_username)
            if row is None:
                return False, None
            return True, row.quota
        finally:
            session.close()

    def get_effective_user_quota(self, username: str) -> int | None:
        """Resolve a user's quota from live DB override, then static config.

        Args:
            username: User identifier to resolve.

        Returns:
            The numeric quota, or ``None`` for unlimited.
        """
        has_override, quota = self.get_user_quota_override(username)
        if has_override:
            return quota
        return settings.get_user_quota(username)

    def get_effective_user_storage_quota(self, username: str, connection: Connection | None = None) -> int:
        """Return the unified storage budget in bytes the user is held to.

        In local mode (the Mac app) there is no budget: it returns
        :data:`LOCAL_MODE_STORAGE_BUDGET`, so no gate ever trips. Otherwise it
        resolves an admin per-user override first (a live DB row that replaces
        the default ceiling for that user), falling back to the static
        ``settings.user_storage_quota_bytes`` default.
        Staying a method keeps the save/run gate, the usage meter, and the
        quota modal resolving the budget through one seam that tests can stub.

        Args:
            username: Owner whose effective byte budget is resolved.
            connection: An open connection to read on, instead of a new one.

        Returns:
            The byte budget the user's total storage is checked against.
        """
        if settings.local_mode:
            return LOCAL_MODE_STORAGE_BUDGET
        override = self.get_user_storage_quota_override(username, connection)
        if override is not None:
            return override
        return settings.user_storage_quota_bytes

    @property
    def step_log_shards(self) -> ShardMap:
        """Return the step log shard map over this store's engine."""
        # A test store that skips ``__init__`` builds the map on its first use.
        shards = getattr(self, "_step_log_shards", None)
        if shards is None:
            shards = self._step_log_shards = ShardMap.from_settings(self._engine)
        return shards

    def compute_user_storage(self, username: str, connection: Connection | None = None) -> StorageUsage:
        """Return the user's unified storage usage across every owned table.

        Args:
            username: Owner whose footprint is summed.
            connection: An open connection to read on, instead of a new one.

        Returns:
            The :class:`StorageUsage` total and per-category breakdown.
        """
        return compute_user_storage(self._engine if connection is None else connection, username, self.step_log_shards)

    def compute_user_storage_items(self, username: str, limit: int = 20) -> list[StorageItem]:
        """Return the user's largest individual items for the cleanup list.

        Args:
            username: Owner whose items are ranked.
            limit: Maximum number of items to return.

        Returns:
            Up to ``limit`` :class:`StorageItem` rows ordered by descending size.
        """
        return compute_user_storage_items(self._engine, username, limit)

    def compute_user_storage_category_items(self, username: str, category: str, limit: int = 1000) -> list[StorageItem]:
        """List every deletable item the user owns in one storage category.

        Args:
            username: Owner whose items are listed.
            category: One of the deletable storage categories; any other value
                yields an empty list.
            limit: Defensive upper bound on rows returned for the category.

        Returns:
            The category's :class:`StorageItem` rows ordered by descending size.
        """
        return compute_user_storage_category_items(self._engine, username, category, limit)

    def get_user_storage_quota_override(self, username: str, connection: Connection | None = None) -> int | None:
        """Return the per-user storage-budget override in bytes, if present.

        Args:
            username: User identifier to resolve case-insensitively.
            connection: An open connection to read on, instead of a new one.

        Returns:
            The override byte budget, or ``None`` when no override row exists.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            return None
        session = self._get_session() if connection is None else Session(connection)
        try:
            row = session.get(UserStorageQuotaOverrideModel, normalized_username)
            return row.quota_bytes if row is not None else None
        finally:
            session.close()

    def set_user_storage_quota_override(self, username: str, quota_bytes: int, updated_by: str | None = None) -> None:
        """Create or update a per-user storage-budget override.

        Args:
            username: User identifier to store case-insensitively.
            quota_bytes: Byte ceiling that replaces the default for this user.
            updated_by: Optional operator identifier for accountability.

        Raises:
            ValueError: When ``username`` is blank or ``quota_bytes`` is below one.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            raise ValueError("username must not be blank")
        if quota_bytes < 1:
            raise ValueError("quota_bytes must be at least 1")
        session = self._get_session()
        try:
            row = session.get(UserStorageQuotaOverrideModel, normalized_username)
            if row is None:
                row = UserStorageQuotaOverrideModel(username=normalized_username)
                session.add(row)
            row.quota_bytes = quota_bytes
            row.updated_at = datetime.now(UTC)
            row.updated_by = updated_by
            session.commit()
        finally:
            session.close()

    def delete_user_storage_quota_override(self, username: str) -> bool:
        """Delete a storage-budget override so the default budget applies again.

        Args:
            username: User identifier to clear case-insensitively.

        Returns:
            Whether a row was deleted.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            return False
        session = self._get_session()
        try:
            deleted = (
                session.query(UserStorageQuotaOverrideModel)
                .filter(UserStorageQuotaOverrideModel.username == normalized_username)
                .delete()
            )
            session.commit()
            return bool(deleted)
        finally:
            session.close()

    def list_user_storage_quota_overrides(self) -> list[dict[str, Any]]:
        """Return all storage-budget overrides ordered by username.

        Returns:
            Override rows with ISO-formatted ``updated_at`` values.
        """
        session = self._get_session()
        try:
            rows = (
                session.query(UserStorageQuotaOverrideModel)
                .order_by(UserStorageQuotaOverrideModel.username.asc())
                .all()
            )
            return [
                {
                    "username": row.username,
                    "quota_bytes": row.quota_bytes,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                    "updated_by": row.updated_by,
                }
                for row in rows
            ]
        finally:
            session.close()

    def set_user_quota_override(self, username: str, quota: int | None, updated_by: str | None = None) -> None:
        """Create or update the live quota override for a user.

        Args:
            username: User identifier to store case-insensitively.
            quota: Numeric quota, or ``None`` for unlimited.
            updated_by: Optional operator identifier for audit context.

        Raises:
            ValueError: When ``username`` is blank or ``quota`` is below one.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            raise ValueError("username must not be blank")
        if quota is not None and quota < 1:
            raise ValueError("quota must be at least 1")
        session = self._get_session()
        try:
            row = session.get(UserQuotaOverrideModel, normalized_username)
            if row is None:
                row = UserQuotaOverrideModel(username=normalized_username)
                session.add(row)
            row.quota = quota
            row.updated_at = datetime.now(UTC)
            row.updated_by = updated_by
            session.commit()
        finally:
            session.close()

    def delete_user_quota_override(self, username: str) -> bool:
        """Delete a live quota override so config fallback applies again.

        Args:
            username: User identifier to clear case-insensitively.

        Returns:
            Whether a row was deleted.
        """
        normalized_username = username.strip().lower()
        if not normalized_username:
            return False
        session = self._get_session()
        try:
            deleted = (
                session.query(UserQuotaOverrideModel)
                .filter(UserQuotaOverrideModel.username == normalized_username)
                .delete()
            )
            session.commit()
            return bool(deleted)
        finally:
            session.close()

    def list_user_quota_overrides(self) -> list[dict[str, Any]]:
        """Return all live quota overrides ordered by username.

        Returns:
            A list of override rows with ISO-formatted ``updated_at`` values.
        """
        session = self._get_session()
        try:
            rows = session.query(UserQuotaOverrideModel).order_by(UserQuotaOverrideModel.username.asc()).all()
            return [
                {
                    "username": row.username,
                    "quota": row.quota,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                    "updated_by": row.updated_by,
                }
                for row in rows
            ]
        finally:
            session.close()

    def search_usernames(self, query: str, *, limit: int = 10) -> list[str]:
        """Return distinct usernames known to the DB matching ``query``.

        Searches both job submissions (``jobs.username``) and existing quota
        overrides so admins can autocomplete previously-seen users without
        an external directory lookup.

        Args:
            query: Case-insensitive substring to match.
            limit: Maximum number of distinct usernames to return.

        Returns:
            Distinct lowercased usernames sorted alphabetically.
        """
        normalized = query.strip().lower()
        if not normalized:
            return []
        pattern = f"%{normalized}%"
        session = self._get_session()
        try:
            job_rows = (
                session.query(JobModel.username)
                .filter(JobModel.username.isnot(None))
                .filter(func.lower(JobModel.username).like(pattern))
                .distinct()
                .all()
            )
            override_rows = (
                session.query(UserQuotaOverrideModel.username)
                .filter(func.lower(UserQuotaOverrideModel.username).like(pattern))
                .all()
            )
            seen: set[str] = set()
            for (username,) in (*job_rows, *override_rows):
                if username:
                    seen.add(username.strip().lower())
            return sorted(seen)[: max(0, limit)]
        finally:
            session.close()

    def record_user_quota_audit(
        self,
        *,
        actor: str,
        target_username: str,
        action: str,
        old_quota: int | None,
        new_quota: int | None,
    ) -> None:
        """Record a quota administration audit event.

        Args:
            actor: Admin user who made the change.
            target_username: User whose quota changed.
            action: Operation name such as ``set`` or ``delete``.
            old_quota: Previous live quota, or ``None`` for unlimited/no row.
            new_quota: New live quota, or ``None`` for unlimited/default fallback.
        """
        session = self._get_session()
        try:
            session.add(
                UserQuotaAuditModel(
                    actor=actor.strip().lower(),
                    target_username=target_username.strip().lower(),
                    action=action,
                    old_quota=old_quota,
                    new_quota=new_quota,
                    created_at=datetime.now(UTC),
                )
            )
            session.commit()
        finally:
            session.close()

    def list_user_quota_audit_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent quota administration audit events.

        Args:
            limit: Maximum number of recent events to return.

        Returns:
            Recent audit events ordered newest-first.
        """
        session = self._get_session()
        try:
            rows = (
                session.query(UserQuotaAuditModel)
                .order_by(UserQuotaAuditModel.created_at.desc(), UserQuotaAuditModel.id.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "id": row.id,
                    "actor": row.actor,
                    "target_username": row.target_username,
                    "action": row.action,
                    "old_quota": row.old_quota,
                    "new_quota": row.new_quota,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ]
        finally:
            session.close()

    def recover_orphaned_jobs(self) -> int:
        """Requeue runs whose worker went away, and fail the ones that cannot go on.

        A funded top-level run resumes from its checkpoint, or starts again when
        it has none, on any live worker. A graceful worker restart does not count
        against the attempt cap; an expired lease does, so a run that crashes
        its worker cannot loop forever. A run that waits for in-flight usage to
        settle stays active until a later sweep. When that usage makes no
        settlement progress for ``ORPHANED_USAGE_WAIT``, the run stops as
        interrupted and keeps its interrupted budget generation for a manual
        resume. A run that the sweep fails or stops waits in
        :meth:`take_ended_orphans` for its notification. First, the sweep
        wakes each waiting run whose ``wake_at`` passed.

        Returns:
            Number of orphaned jobs requeued or marked failed.
        """
        try:
            self._wake_waiting_runs()
        except Exception:
            # A failed wake must not stop the orphan recovery; the next sweep wakes again.
            logger.exception("Could not wake waiting runs; orphan recovery continues")
        session = self._get_session()
        try:
            now = datetime.now(UTC)
            # A judge session (SKY-696) runs on no worker and holds no lease, so
            # a requeue would waive its budget; only its budget or stop_run ends it.
            # The type function sees a JSON ``null`` member too, and it gives SQL
            # ``NULL`` for a payload that is absent or is not an object.
            judge_type = (
                func.jsonb_typeof(JobModel.payload["judge"])
                if self._engine.dialect.name == "postgresql"
                else func.json_type(JobModel.payload, "$.judge")
            )
            candidates = [
                (
                    job.optimization_id,
                    int(job.execution_generation or 0),
                    job.execution_budget_id is not None,
                    isinstance(job.recovery, dict) and job.recovery.get("cause") == WORKER_RESTART_CAUSE,
                )
                for job in session.query(
                    JobModel.optimization_id,
                    JobModel.execution_generation,
                    JobModel.execution_budget_id,
                    JobModel.recovery,
                ).filter(
                    JobModel.status.in_(["running", "validating"]),
                    (JobModel.lease_expires_at.is_(None)) | (JobModel.lease_expires_at < now),
                    judge_type.is_(None),
                )
            ]
        finally:
            session.close()
        handled = 0
        for identifier, generation, funded, worker_restart in candidates:
            message = ORPHANED_RUN_MESSAGE
            ended_recovery: dict[str, Any] | None = None
            if funded:
                try:
                    attempt = self.requeue_for_resume(
                        identifier,
                        automatic=True,
                        bump_attempts=not worker_restart,
                        expected_generation=generation,
                        budget_service=BudgetService(engine=self._engine),
                    )
                except (CheckpointCompatibilityError, BudgetError) as exc:
                    if isinstance(exc, BudgetConflictError | BudgetInFlightError):
                        logger.info("Orphaned run %s waits for its budget to settle: %s", identifier, exc)
                        continue
                    message = f"{ORPHANED_RUN_RECOVERY_FAILED_MESSAGE} {exc}"
                except Exception:
                    logger.exception("Could not recover orphaned run %s; the next sweep retries", identifier)
                    continue
                else:
                    if attempt is not None:
                        handled += 1
                        continue
                    # The requeue attempt can restart the wait window, so the
                    # decision reads the row it left behind.
                    try:
                        waiting = self.get_job(identifier, include_payload=False)
                    except KeyError:
                        continue
                    usage_wait = waiting.get("recovery")
                    if waiting.get("execution_generation") != generation or not _usage_wait_expired(
                        usage_wait, datetime.now(UTC)
                    ):
                        logger.info(
                            "Orphaned run %s is not requeued yet; it waits for in-flight usage or changed state",
                            identifier,
                        )
                        continue
                    interrupted = usage_wait.get("interrupted_budget_generation")
                    if interrupted is None:
                        interrupted = int(waiting.get("execution_budget_generation") or 0) - 1
                    # The cause decides whether a later resume counts an attempt.
                    cause = usage_wait.get("cause")
                    ended_recovery = {
                        "state": "interrupted",
                        "interrupted_budget_generation": int(interrupted),
                        **({"cause": cause} if cause else {}),
                    }
            if self._fail_orphan(identifier, generation, message, ended_recovery, now):
                if ended_recovery is not None:
                    logger.warning(
                        "Orphaned run %s had no usage settlement progress for %s; it stopped as interrupted",
                        identifier,
                        ORPHANED_USAGE_WAIT,
                    )
                self._note_ended_orphan(identifier, generation)
                handled += 1
        return handled

    def _fail_orphan(
        self, optimization_id: str, generation: int, message: str, recovery: dict[str, Any] | None, now: datetime
    ) -> bool:
        """Fail an orphaned run that the sweep cannot recover, unless the user stopped it.

        The user's cancel or pause closes admission before its status write,
        and the API can stop between the two. The user's stop wins over the
        sweep, so the sweep then writes the user's status and does not fail the
        run (SKY-814). The job row lock, then the budget row lock, keep a later
        stop from landing between the check and the failure.

        Args:
            optimization_id: The orphaned run.
            generation: The execution generation that the sweep read.
            message: The failure message.
            recovery: The marker that the failed run keeps.
            now: Time of the current sweep.

        Returns:
            Whether the sweep failed the run.
        """
        session = self._get_session()
        try:
            job = (
                session.query(JobModel)
                .filter(
                    JobModel.optimization_id == optimization_id,
                    JobModel.status.in_(("running", "validating")),
                    JobModel.execution_generation == generation,
                )
                .with_for_update()
                .one_or_none()
            )
            if job is None:
                return False
            if job.execution_budget_id is not None:
                try:
                    budget = BudgetService(engine=self._engine).get(
                        job.execution_budget_id, job.username, session=session
                    )
                except BudgetError:
                    # The requeue can fail on the same budget error; the run still fails.
                    budget = None
                if budget is not None and budget.blocked_reason in USER_STOP_REASONS:
                    _end_user_stopped_requeue(
                        session,
                        optimization_id,
                        generation,
                        recovery if recovery is not None else _interrupted_recovery(job.recovery),
                        budget.blocked_reason,
                    )
                    return False
            ended = (
                session.query(JobModel)
                .filter(
                    JobModel.optimization_id == optimization_id,
                    JobModel.status.in_(("running", "validating")),
                    JobModel.execution_generation == generation,
                )
                .update(
                    {
                        JobModel.status: "failed",
                        JobModel.stop_reason: "interrupted",
                        JobModel.completed_at: now,
                        JobModel.message: message,
                        JobModel.recovery: recovery,
                        JobModel.claimed_by: None,
                        JobModel.claimed_at: None,
                        JobModel.lease_expires_at: None,
                    },
                    synchronize_session=False,
                )
            )
            if ended:
                close_run_candidates(session, optimization_id, "failed", now)
            session.commit()
            return ended > 0
        finally:
            session.close()

    def _wake_waiting_runs(self) -> int:
        """Move each paused run whose ``wake_at`` passed back to ``pending``, so a worker claims it.

        Each move is a compare-and-set on the status and the generation, and
        it bumps the generation, so two sweeps wake a run once. A run whose
        checkpoint pins a worker version other than this pod's version fails
        instead. This is the same rule as ``requeue_for_resume``. The check
        uses this pod's version only, so during a rollout an old pod can fail
        a run that a new pod could claim.

        Returns:
            The number of runs woken.
        """
        now = datetime.now(UTC)
        due = self._due_waiting_runs(now)
        session = self._get_session()
        try:
            woken = 0
            for identifier, generation in due:
                current = (JobModel.optimization_id == identifier, JobModel.status == "paused")
                row = (
                    session.query(JobModel.sandbox_image, JobModel.code_version)
                    .filter(*current, JobModel.execution_generation == generation)
                    .one_or_none()
                )
                if row is None:
                    continue
                has_checkpoint = (
                    session.query(GepaCheckpointModel.optimization_id)
                    .filter(GepaCheckpointModel.optimization_id == identifier)
                    .first()
                    is not None
                )
                # Same rule as requeue_for_resume: only a checkpoint without a pinned
                # sandbox image ties the run to one worker version. The check compares
                # with this pod's version, so a rollout can fail a run that a newer pod
                # could claim; the orphan requeue accepts the same risk.
                pinned = has_checkpoint and row.sandbox_image is None
                if pinned and row.code_version != self._current_code_version:
                    reason = "No compatible worker version is available for this checkpoint."
                    ended = (
                        session.query(JobModel)
                        .filter(*current, JobModel.execution_generation == generation)
                        .update(
                            {
                                JobModel.status: "failed",
                                JobModel.stop_reason: "interrupted",
                                JobModel.completed_at: now,
                                JobModel.message: f"{ORPHANED_RUN_RECOVERY_FAILED_MESSAGE} {reason}",
                                JobModel.recovery: None,
                            },
                            synchronize_session=False,
                        )
                    )
                    if ended:
                        close_run_candidates(session, identifier, "failed", now)
                    session.commit()
                    if ended:
                        self._note_ended_orphan(identifier, generation)
                    continue
                values = {
                    JobModel.status: "pending",
                    JobModel.execution_generation: generation + 1,
                    JobModel.recovery: None,
                    JobModel.message: "Continuing after its wait",
                }
                if not pinned:
                    values[JobModel.code_version] = None
                woken += (
                    session.query(JobModel)
                    .filter(*current, JobModel.execution_generation == generation)
                    .update(values, synchronize_session=False)
                )
                session.commit()
            return woken
        finally:
            session.close()

    def _due_waiting_runs(self, now: datetime) -> list[tuple[str, int]]:
        """Return the id and generation of each waiting run whose ``wake_at`` passed.

        A row whose ``wake_at`` does not parse, or has no time zone, is logged
        and skipped, so one bad row cannot fail every sweep.

        Args:
            now: The aware time to compare ``wake_at`` with.

        Returns:
            The due runs, read before any of them is woken.
        """
        session = self._get_session()
        try:
            rows = (
                session.query(JobModel.optimization_id, JobModel.execution_generation, JobModel.recovery)
                .filter(JobModel.status == "paused", JobModel.recovery["phase"].as_string() == WAITING_PHASE)
                .all()
            )
        finally:
            session.close()
        due: list[tuple[str, int]] = []
        # The SQL filter skips user-paused runs; ``wake_at`` is a string in the
        # JSON, so the parse and the time check run here.
        for identifier, generation, recovery in rows:
            if not isinstance(recovery, dict) or recovery.get("phase") != WAITING_PHASE:
                continue
            try:
                wake_at = datetime.fromisoformat(str(recovery.get("wake_at")))
            except ValueError:
                wake_at = None
            if wake_at is None or wake_at.tzinfo is None:
                logger.warning(
                    "Waiting run %s has a bad wake_at %r; it stays paused", identifier, recovery.get("wake_at")
                )
                continue
            if wake_at <= now:
                due.append((identifier, int(generation or 0)))
        return due

    def _note_ended_orphan(self, optimization_id: str, generation: int) -> None:
        """Remember a run that the orphan sweep ended, so its owner hears about it.

        Args:
            optimization_id: The run that the sweep failed or stopped.
            generation: Execution generation the run ended in.
        """
        with _ENDED_ORPHANS_LOCK:
            vars(self).setdefault("_ended_orphans", []).append((optimization_id, generation))

    def take_ended_orphans(self) -> list[tuple[str, int]]:
        """Return and forget the runs that orphan sweeps ended since the last call.

        The store cannot send notifications itself (the notification package
        imports the storage package), so the periodic sweeper sends them.

        Returns:
            ``(id, generation)`` of each run that a sweep failed or stopped,
            oldest first.
        """
        with _ENDED_ORPHANS_LOCK:
            return vars(self).pop("_ended_orphans", [])

    def claim_next_job(
        self,
        worker_id: str,
        lease_seconds: float,
    ) -> JobRecord | None:
        """Atomically claim the next pending job using FOR UPDATE SKIP LOCKED.

        Two pods running this method concurrently are guaranteed to see
        disjoint result sets — Postgres' ``SKIP LOCKED`` causes each session
        to silently jump over rows the other has already row-locked. The
        outer ``UPDATE`` then writes the lease metadata, completing the claim
        in one round trip.

        Ordering is fair across users, not plain FIFO: pending jobs are
        ranked by how many jobs their owner already has in flight
        (``validating``/``running``), then by age. One user submitting a
        burst can no longer monopolize every worker slot while a second
        user's single job waits behind the whole burst. The scheme is
        work-conserving — with only one user queued, their jobs still fill
        every slot in FIFO order — and starvation-free, because a job's
        rank only ever improves as its owner's running jobs finish.

        Only rows whose ``payload`` has been written are eligible. A submission
        inserts the row as ``pending`` (``create_job``) *before* the worker
        writes the payload (``submit_job``); without the ``payload IS NOT NULL``
        guard a poll tick landing in that window would claim a payload-less row
        and fail it with "has no payload". A NULL-payload row simply waits to be
        claimed until the payload lands a few milliseconds later.

        On non-PostgreSQL dialects (eg. SQLite in tests) the query falls back
        to a non-locking SELECT-then-UPDATE; that is racy but tests run
        single-threaded so it is sufficient.

        Args:
            worker_id: Identifier of the calling worker (typically pod name).
            lease_seconds: Lease duration; the worker must call
                :meth:`extend_lease` before it expires.

        Returns:
            The claimed ``JobRecord`` or ``None`` if no job was available.
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")

        dialect = self._engine.dialect.name
        if dialect == "postgresql":
            return self._claim_next_job_postgres(worker_id, lease_seconds)
        return self._claim_next_job_fallback(worker_id, lease_seconds)

    def _claim_next_job_postgres(self, worker_id: str, lease_seconds: float) -> JobRecord | None:
        """PostgreSQL fast path using ``FOR UPDATE SKIP LOCKED``.

        Args:
            worker_id: The id of the worker that claims the job.
            lease_seconds: The lease length of the claim.

        Returns:
            The claimed job, or ``None`` when no job is ready.
        """
        sql = text(
            """
            UPDATE jobs
            SET status = 'validating',
                execution_generation = execution_generation + 1,
                claimed_by = :worker_id,
                claimed_at = :now,
                lease_expires_at = :lease_until
            WHERE optimization_id = (
                SELECT optimization_id FROM jobs
                WHERE status = 'pending'
                  AND payload IS NOT NULL
                  AND (code_version IS NULL OR code_version = :code_version)
                ORDER BY (
                    SELECT COUNT(*) FROM jobs r
                    WHERE r.status IN ('validating', 'running')
                      AND r.username IS NOT DISTINCT FROM jobs.username
                ) ASC, created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING optimization_id
            """
        )
        now = datetime.now(UTC)
        lease_until = now + timedelta(seconds=lease_seconds)
        with self._engine.begin() as conn:
            result = conn.execute(
                sql,
                {
                    "worker_id": worker_id,
                    "now": now,
                    "lease_until": lease_until,
                    "code_version": self._current_code_version,
                },
            )
            row = result.fetchone()
            if row is None:
                return None
            optimization_id = row[0]

        # Re-load the row through the ORM so the returned dict matches the
        # shape of the rest of the API. The worker only reads the id off a
        # claim and fetches the payload separately once it starts the job.
        return self.get_job(optimization_id, include_payload=False)

    def _claim_next_job_fallback(self, worker_id: str, lease_seconds: float) -> JobRecord | None:
        """Best-effort claim for non-Postgres backends (tests).

        Holds an exclusive transaction so concurrent claims are serialized at
        the engine level. Not race-safe across processes but adequate for
        single-process test runs.

        Args:
            worker_id: The id of the worker that claims the job.
            lease_seconds: The lease length of the claim.

        Returns:
            The claimed job, or ``None`` when no job is ready.
        """
        session = self._get_session()
        try:
            now = datetime.now(UTC)
            lease_until = now + timedelta(seconds=lease_seconds)
            candidates = (
                session.query(JobModel)
                .filter(JobModel.status == "pending")
                .filter(JobModel.payload.isnot(None))
                .filter(or_(JobModel.code_version.is_(None), JobModel.code_version == self._current_code_version))
                .order_by(JobModel.created_at.asc())
                .all()
            )
            if not candidates:
                return None
            # Same least-in-flight-per-user ordering as the Postgres path;
            # min() is stable, so ties keep FIFO order within a user.
            in_flight: dict[str | None, int] = dict(
                session.query(JobModel.username, func.count())
                .filter(JobModel.status.in_(["validating", "running"]))
                .group_by(JobModel.username)
                .all()
            )
            job = min(candidates, key=lambda row: in_flight.get(row.username, 0))
            job.status = "validating"  # type: ignore[assignment]
            job.execution_generation = int(job.execution_generation or 0) + 1
            job.claimed_by = worker_id  # type: ignore[assignment]
            job.claimed_at = now  # type: ignore[assignment]
            job.lease_expires_at = lease_until  # type: ignore[assignment]
            session.commit()
            session.refresh(job)
            return self._job_to_dict(job, include_payload=False)
        finally:
            session.close()

    def get_job_claim(self, optimization_id: str) -> tuple[str, str | None]:
        """Read a job's status and the worker that holds its claim.

        Args:
            optimization_id: ID of the job to read.

        Returns:
            The status, and the claiming worker's identity or ``None``.

        Raises:
            KeyError: When the job does not exist.
        """
        session = self._get_session()
        try:
            row = (
                session.query(JobModel.status, JobModel.claimed_by)
                .filter(JobModel.optimization_id == optimization_id)
                .first()
            )
            if row is None:
                raise KeyError(f"Job '{optimization_id}' not found")
            return row.status, row.claimed_by
        finally:
            session.close()

    def extend_lease(
        self,
        optimization_id: str,
        worker_id: str,
        lease_seconds: float,
    ) -> bool:
        """Extend the lease iff this worker still owns the claim.

        Args:
            optimization_id: ID of the job whose lease to extend.
            worker_id: Worker identity that originally claimed the job.
            lease_seconds: New lease duration measured from now.

        Returns:
            ``True`` when the lease was extended; ``False`` when the row no
            longer belongs to this worker (caller should abort processing).
        """
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        sql = text(
            """
            UPDATE jobs
            SET lease_expires_at = :lease_until
            WHERE optimization_id = :oid
              AND claimed_by = :worker_id
            """
        )
        lease_until = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with self._engine.begin() as conn:
            result = conn.execute(
                sql,
                {"oid": optimization_id, "worker_id": worker_id, "lease_until": lease_until},
            )
            return (result.rowcount or 0) > 0

    def release_job(self, optimization_id: str, worker_id: str) -> bool:
        """Clear claim metadata for a job, only if this worker owns it.

        Args:
            optimization_id: ID of the job to release.
            worker_id: Worker identity that claimed it.

        Returns:
            Whether claim metadata was actually cleared.
        """
        sql = text(
            """
            UPDATE jobs
            SET claimed_by = NULL,
                claimed_at = NULL,
                lease_expires_at = NULL
            WHERE optimization_id = :oid
              AND claimed_by = :worker_id
            """
        )
        with self._engine.begin() as conn:
            result = conn.execute(sql, {"oid": optimization_id, "worker_id": worker_id})
            return (result.rowcount or 0) > 0

    def recover_pending_jobs(self) -> list[str]:
        """Return IDs of still-pending jobs ordered oldest first.

        Returns:
            Pending job IDs in FIFO order so the scheduler can
            re-enqueue them on boot.
        """
        session = self._get_session()
        try:
            rows = (
                session.query(JobModel.optimization_id)
                .filter(JobModel.status == "pending")
                .filter(or_(JobModel.code_version.is_(None), JobModel.code_version == self._current_code_version))
                .order_by(JobModel.created_at.asc())
                .all()
            )
            return [str(row[0]) for row in rows]
        finally:
            session.close()

    def set_payload_overview(self, optimization_id: str, overview: dict[str, Any]) -> None:
        """Store a summary overview of the job payload.

        The ``username`` field, if present in ``overview``, is hoisted
        to the job row so list queries don't need to parse JSON.
        Missing IDs are a silent no-op.

        Args:
            optimization_id: ID of the job to update.
            overview: Summary fields to persist.
        """
        # A name can hold a NUL or half a character, which PostgreSQL refuses.
        overview = make_storable(overview or {})
        session = self._get_session()
        try:
            job = session.query(JobModel).filter(JobModel.optimization_id == optimization_id).first()
            if job:
                job.payload_overview = overview  # type: ignore[assignment]
                if "username" in overview:
                    job.username = overview.get("username")  # type: ignore[assignment]
                if "optimization_type" in overview:
                    job.optimization_type = overview.get("optimization_type")  # type: ignore[assignment]
                if "composition" in overview:
                    job.composition = overview.get("composition")  # type: ignore[assignment]
                job.stored_bytes = (  # type: ignore[assignment]
                    json_byte_size(job.payload)
                    + json_byte_size(job.result)
                    + json_byte_size(overview)
                    + imported_job_extra_bytes(overview, job.latest_metrics, job.terminal_evidence)
                )
                session.commit()
        finally:
            session.close()

    def record_progress_for_generation(
        self,
        optimization_id: str,
        message: str | None,
        metrics: dict[str, Any],
        *,
        source_optimization_id: str,
        generation: int,
    ) -> bool:
        """Publish progress only while its source worker owns the active generation.

        A keyed event that the job already stores adds no row; it still
        refreshes the latest metrics.

        Args:
            optimization_id: Job receiving the event.
            message: Event name.
            metrics: Completed progress evidence from the child.
            source_optimization_id: Actual leased job that emitted the event.
            generation: Publication epoch captured when the worker claimed it.

        Returns:
            Whether this still-current event was published.
        """
        message, metrics = make_storable([message, metrics])
        session = self._get_session()
        try:
            # Both jobs lock in key order, as a run or account delete locks its jobs (SKY-733).
            jobs = {
                job.optimization_id: job
                for job in session.query(JobModel)
                # A payload can hold megabytes, and each scored case comes here.
                .options(
                    load_only(JobModel.execution_generation, JobModel.status, JobModel.latest_metrics, raiseload=True)
                )
                .filter(JobModel.optimization_id.in_(sorted({source_optimization_id, optimization_id})))
                .order_by(JobModel.optimization_id)
                .with_for_update()
            }
            source = jobs.get(source_optimization_id)
            if (
                source is None
                or source.execution_generation != generation
                or source.status not in {"running", "validating"}
            ):
                return False
            target = jobs.get(optimization_id)
            if target is None or target.status not in {"running", "validating"}:
                return False
            _add_progress_event(session, optimization_id, message, metrics, datetime.now(UTC))
            target.latest_metrics = {**(target.latest_metrics or {}), **metrics}
            session.commit()
        finally:
            session.close()
        self._finish_scored_candidate(source_optimization_id, message, metrics)
        return True

    def record_progress(self, optimization_id: str, message: str | None, metrics: dict[str, Any]) -> None:
        """Record a progress event and refresh the job's latest metrics.

        Event insertion and ``latest_metrics`` update are separate transactions
        so a transient insert failure does not roll back the UI's latest metric
        snapshot. Retention trimming runs on a sampled path to avoid counting
        rows for every high-frequency progress event.

        Args:
            optimization_id: ID of the job emitting the event.
            message: Human-readable event marker, or ``None``.
            metrics: Metric snapshot to store as ``latest_metrics``.
        """
        message, metrics = make_storable([message, metrics])
        now = datetime.now(UTC)
        inserted = False
        try:
            inserted = self._insert_progress_event(optimization_id, message, metrics or {}, now)
        except SQLAlchemyError:
            logger.warning("Failed to insert progress event for %s", optimization_id, exc_info=True)

        if inserted and self._should_trim_progress_events(optimization_id):
            try:
                self._trim_progress_events(optimization_id)
            except SQLAlchemyError:
                logger.warning("Failed to trim progress events for %s", optimization_id, exc_info=True)

        if metrics:
            self._replace_latest_metrics(
                optimization_id,
                self._latest_metrics_with_sticky_tqdm(optimization_id, metrics),
            )
        self._finish_scored_candidate(optimization_id, message, metrics)

    def _finish_scored_candidate(self, optimization_id: str, message: str | None, metrics: dict[str, Any]) -> None:
        """Mark a scored version ``done``, or ``failed`` for a crashed case, in the run record.

        The worker writes this state: the engine that scores the version runs
        in another process, which cannot reach the run's call recorder.

        Args:
            optimization_id: Job that recorded the version's calls.
            message: Event name; ``candidate`` events and GEPA program
                ``rejected`` events change a state.
            metrics: The event's payload, with ``candidate_id`` and ``score``.
        """
        metrics = metrics or {}
        program_rejection = message == PROGRESS_REJECTED and metrics.get(PROGRAM_EVENT_KEY)
        if message != PROGRESS_CANDIDATE and not program_rejection:
            return
        key = event_candidate_key(metrics)
        if key is None:
            return
        # A version with a crashed case leaves final selection (SKY-350), so its score is None.
        state = "done" if program_rejection or metrics.get("score") is not None else "failed"
        try:
            self._run_calls.finish_candidate(optimization_id, key, state)
        except SQLAlchemyError:
            logger.warning("Failed to set a candidate state for %s", optimization_id, exc_info=True)

    def _insert_progress_event(
        self,
        optimization_id: str,
        message: str | None,
        metrics: dict[str, Any],
        timestamp: datetime,
    ) -> bool:
        """Insert one progress event if the parent job still exists.

        A keyed event whose key the job already stores adds no row.

        Args:
            optimization_id: ID of the job emitting the event.
            message: Human-readable event marker, or ``None``.
            metrics: Metric payload to persist with the event.
            timestamp: Timestamp assigned to the event row.

        Returns:
            Whether an event row was inserted.
        """
        session = self._get_session()
        try:
            exists = session.query(JobModel.optimization_id).filter(JobModel.optimization_id == optimization_id).first()
            if exists is None:
                return False
            inserted = _add_progress_event(session, optimization_id, message, metrics, timestamp)
            session.commit()
            return inserted
        finally:
            session.close()

    def _replace_latest_metrics(self, optimization_id: str, metrics: dict[str, Any]) -> None:
        """Replace the job's latest metrics snapshot without taking a row lock.

        Args:
            optimization_id: ID of the job to update.
            metrics: Latest metric snapshot from the subprocess.
        """
        session = self._get_session()
        try:
            session.query(JobModel).filter(JobModel.optimization_id == optimization_id).update(
                {JobModel.latest_metrics: metrics},
                synchronize_session=False,
            )
            session.commit()
        finally:
            session.close()

    def _latest_metrics_with_sticky_tqdm(self, optimization_id: str, metrics: dict[str, Any]) -> dict[str, Any]:
        """Splice the last-seen optimizer tqdm progress into a metric snapshot.

        ``latest_metrics`` is replaced wholesale on every progress event, but
        tqdm-driven optimizers (e.g. GEPA) tick their ``tqdm_*`` rollout bar only
        on ``optimizer_progress`` events while emitting many interleaved
        ``minibatch_feedback``/candidate events that carry no ``tqdm_*`` keys.
        Without carry-forward those interleaved events erase the progress bar and
        its stat cards between ticks. Remember the last-seen ``tqdm_*`` family per
        job and splice it back in so the bar persists for the life of the run.

        Args:
            optimization_id: ID of the job whose tqdm state is tracked.
            metrics: The incoming event's metric snapshot.

        Returns:
            ``metrics`` unchanged when it already carries ``tqdm_*`` keys (the
            sticky cache is refreshed in that case) or when no tqdm state has been
            seen yet; otherwise a new dict with the last-seen ``tqdm_*`` keys
            spliced beneath the incoming fields.
        """
        if not hasattr(self, "_tqdm_sticky"):
            self._tqdm_sticky = {}
            self._tqdm_sticky_lock = threading.Lock()
        incoming_tqdm = {key: value for key, value in metrics.items() if key.startswith(TQDM_KEY_PREFIX)}
        with self._tqdm_sticky_lock:
            if incoming_tqdm:
                self._tqdm_sticky[optimization_id] = incoming_tqdm
                return metrics
            carried = self._tqdm_sticky.get(optimization_id)
        if not carried:
            return metrics
        return {**carried, **metrics}

    def _should_trim_progress_events(self, optimization_id: str) -> bool:
        """Return whether this event should trigger a sampled retention trim.

        Args:
            optimization_id: ID of the job whose in-memory event counter is advanced.

        Returns:
            ``True`` every ``PROGRESS_TRIM_SAMPLE_RATE`` events for a job.
        """
        if not hasattr(self, "_progress_event_counters"):
            self._progress_event_counters = defaultdict(int)
            self._progress_counter_lock = threading.Lock()
        with self._progress_counter_lock:
            self._progress_event_counters[optimization_id] += 1
            return self._progress_event_counters[optimization_id] % PROGRESS_TRIM_SAMPLE_RATE == 0

    def _trim_progress_events(self, optimization_id: str) -> None:
        """Delete the oldest excess progress events for a job in one batch.

        The trim deletes only unkeyed rows down to the cap: a replay of a
        deleted key would add it again (SKY-808). It deletes a structural row
        only for the excess that all non-structural rows, keyed ones included,
        cannot cover. Past the hard cap of ``PROGRESS_EVENTS_HARD_CAP_FACTOR``
        times the cap, it also deletes the oldest keyed rows.

        Args:
            optimization_id: ID of the job whose retained progress rows should
                be brought back down to the configured cap.
        """
        session = self._get_session()
        try:
            event_count = (
                session.query(ProgressEventModel).filter(ProgressEventModel.optimization_id == optimization_id).count()
            )
            cap = self._progress_events_cap
            if event_count <= cap or self._is_auto_run(session, optimization_id):
                return

            _, keyed_sql = PROGRESS_EVENT_KEY_SQL[session.get_bind().dialect.name]
            keyed = text(f"CASE WHEN {keyed_sql} THEN 1 ELSE 0 END = 1")
            unkeyed = text(f"CASE WHEN {keyed_sql} THEN 1 ELSE 0 END = 0")
            non_structural = or_(
                ProgressEventModel.event.is_(None), ProgressEventModel.event.not_in(STRUCTURAL_PROGRESS_EVENTS)
            )
            event_count -= self._delete_oldest_progress_events(
                session, optimization_id, event_count - cap, and_(unkeyed, non_structural)
            )
            if event_count > cap:
                # Kept keyed non-structural rows still count against the excess, so a
                # structural row goes only when non-structural rows cannot cover it.
                keyed_non_structural = (
                    session.query(ProgressEventModel)
                    .filter(ProgressEventModel.optimization_id == optimization_id, keyed, non_structural)
                    .count()
                )
                structural_excess = event_count - cap - keyed_non_structural
                if structural_excess > 0:
                    event_count -= self._delete_oldest_progress_events(
                        session, optimization_id, structural_excess, unkeyed
                    )
            hard_excess = event_count - cap * PROGRESS_EVENTS_HARD_CAP_FACTOR
            if hard_excess > 0:
                self._delete_oldest_progress_events(session, optimization_id, hard_excess, true())
            session.commit()
        finally:
            session.close()

    @staticmethod
    def _delete_oldest_progress_events(
        session: Session, optimization_id: str, limit: int, condition: ColumnElement[bool] | TextClause
    ) -> int:
        """Delete up to ``limit`` of a job's oldest progress rows that match a condition.

        Args:
            session: Open database session.
            optimization_id: ID of the job whose rows are trimmed.
            limit: Largest number of rows to delete.
            condition: Extra filter on the rows that the trim may delete.

        Returns:
            The number of deleted rows.
        """
        # Structural rows sort last, so a filter that admits them deletes non-structural rows first.
        structural_last = case(
            (ProgressEventModel.event.in_(STRUCTURAL_PROGRESS_EVENTS), 1),
            else_=0,
        )
        old_ids = (
            session.query(ProgressEventModel.id)
            .filter(ProgressEventModel.optimization_id == optimization_id, condition)
            .order_by(structural_last.asc(), ProgressEventModel.timestamp.asc(), ProgressEventModel.id.asc())
            .limit(limit)
        )
        return (
            session.query(ProgressEventModel)
            .filter(ProgressEventModel.id.in_(old_ids.scalar_subquery()))
            .delete(synchronize_session=False)
        )

    @staticmethod
    def _is_auto_run(session: Session, optimization_id: str) -> bool:
        """Return whether a job ran Auto lanes, whose full timing is kept for engine analysis.

        The lane-started markers decide it rather than the payload because legacy
        and unified submissions store the strategy in different shapes, and the
        markers are structural, so they outlive every other row a trim could drop.

        Args:
            session: Open database session.
            optimization_id: ID of the job being trimmed.

        Returns:
            ``True`` once the job has recorded an explore or continue lane.
        """
        lane_metrics = (
            session.query(ProgressEventModel.metrics)
            .filter(
                ProgressEventModel.optimization_id == optimization_id,
                ProgressEventModel.event == PROGRESS_LANE_STARTED,
            )
            .all()
        )
        return any(
            isinstance(metrics, dict) and metrics.get("phase") in AUTO_LANE_PHASES for (metrics,) in lane_metrics
        )

    def get_progress_events(self, optimization_id: str, *, since: int = 0) -> list[ProgressEventRecord]:
        """Retrieve progress events for a job in chronological order.

        Args:
            optimization_id: ID of the job to inspect.
            since: Number of leading events to skip, for tail (delta) fetches;
                ``0`` returns the full history.

        Returns:
            Events ordered oldest-first, starting at offset ``since``.
        """
        session = self._get_session()
        try:
            query = (
                session.query(ProgressEventModel)
                .filter(ProgressEventModel.optimization_id == optimization_id)
                .order_by(ProgressEventModel.timestamp.asc(), ProgressEventModel.id.asc())
            )
            if since > 0:
                query = query.offset(since)
            events = query.all()
            return [
                cast(
                    ProgressEventRecord,
                    {
                        "timestamp": e.timestamp.isoformat() if e.timestamp else None,
                        "event": e.event,
                        "metrics": e.metrics or {},
                    },
                )
                for e in events
            ]
        finally:
            session.close()

    def get_progress_count(self, optimization_id: str) -> int:
        """Return the number of progress events recorded for a job.

        Args:
            optimization_id: ID of the job to inspect.

        Returns:
            Number of stored events.
        """
        session = self._get_session()
        try:
            return (
                session.query(ProgressEventModel).filter(ProgressEventModel.optimization_id == optimization_id).count()
            )
        finally:
            session.close()

    def append_log(
        self,
        optimization_id: str,
        *,
        level: str,
        logger_name: str,
        message: str,
        timestamp: datetime | None = None,
        source: str | None = None,
        event: str | None = None,
        fields: dict[str, Any] | None = None,
        candidate: str | None = None,
        case: str | None = None,
    ) -> None:
        """Append a log entry for a job.

        Silently discards the entry if the job no longer exists (a late log
        from a cleaned-up run is not an error). A run's log is never trimmed:
        its rows count against the owner's storage budget instead.

        Args:
            optimization_id: ID of the job emitting the log.
            level: Log level string (``INFO``, ``ERROR``, ...).
            logger_name: Originating logger name.
            message: Log line content.
            timestamp: Optional override for the entry timestamp; defaults to ``now``.
            source: Where the line came from, see :data:`core.run_log.SOURCES`.
            event: Typed event name, if the line is an event.
            fields: The event's JSON payload.
            candidate: Candidate the line belongs to.
            case: Case the line belongs to.
        """
        self.append_logs(
            optimization_id,
            [
                {
                    "level": level,
                    "logger": logger_name,
                    "message": message,
                    "timestamp": timestamp,
                    "source": source,
                    "event": event,
                    "fields": fields,
                    "candidate": candidate,
                    "case": case,
                }
            ],
        )

    def append_logs(self, optimization_id: str, entries: list[dict[str, Any]]) -> None:
        """Append several log entries for a job in one transaction.

        Takes the keys :meth:`append_log` takes as keyword arguments, with
        ``logger`` in place of ``logger_name``. Text bound for a fixed-width
        column is cut to fit and ends with ``...``. Once the owner's storage
        is full the run stores one notice and drops every later entry, see
        :mod:`core.storage.log_quota`.

        Args:
            optimization_id: ID of the job emitting the logs.
            entries: The entries, oldest first.
        """
        if not entries:
            return
        # Sandbox output can hold text that PostgreSQL refuses, and one such line would lose the whole batch.
        entries = make_storable(entries)
        admitted: list[dict[str, Any]] = []
        now = datetime.now(UTC)
        session = self._get_session()
        try:
            # An existence probe, not a critical section: appends are independent
            # inserts, so a per-job row lock would only serialize writers and
            # starve the connection pool under concurrent log bursts.
            owner = session.query(JobModel.username).filter(JobModel.optimization_id == optimization_id).first()
            if owner is None:
                logger.warning("Discarding %d log entries for missing job %s", len(entries), optimization_id)
                return
            if owner.username:
                # Fail open: a usage lookup that errors must not lose the run's
                # log, and logging the failure here would re-enter this method.
                with contextlib.suppress(Exception):
                    entries = admitted = self._log_quota.admit(optimization_id, owner.username, entries)
            if not entries:
                return
            session.add_all(
                LogEntryModel(
                    optimization_id=optimization_id,
                    timestamp=entry.get("timestamp") or now,
                    level=run_log.fit(str(entry.get("level") or "INFO"), run_log.LEVEL_CHARS),
                    logger=run_log.fit(str(entry.get("logger") or ""), run_log.LOGGER_CHARS),
                    message=str(entry.get("message") or ""),
                    source=run_log.fit(entry.get("source"), run_log.SOURCE_CHARS),
                    event=run_log.fit(entry.get("event"), run_log.EVENT_CHARS),
                    fields=entry.get("fields"),
                    candidate=run_log.fit(entry.get("candidate"), run_log.CANDIDATE_CHARS),
                    case_id=run_log.fit(entry.get("case"), run_log.CASE_CHARS),
                )
                for entry in entries
            )
            session.commit()
        except Exception:
            # The caller can store the same lines again, so the refused ones must not count twice.
            self._log_quota.refund(optimization_id, admitted)
            raise
        finally:
            session.close()

    def get_logs(
        self,
        optimization_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        level: str | None = None,
        after_id: int | None = None,
        exclude_ids: Sequence[int] = (),
    ) -> list[LogEntryRecord]:
        """Retrieve log entries for a job, ordered ascending.

        Args:
            optimization_id: ID of the job to inspect.
            limit: Maximum number of entries to return; ``None`` means no cap.
            offset: Number of entries to skip.
            level: When set, restricts results to the given level.
            after_id: When set, returns only entries written after the entry with this id,
                in write order, which is what a live reader resumes from.
            exclude_ids: Ids of entries to leave out; keep it short, each one is a bound parameter.

        Returns:
            Matching log entries in chronological order.
        """
        session = self._get_session()
        try:
            q = session.query(LogEntryModel).filter(LogEntryModel.optimization_id == optimization_id)
            if level:
                q = q.filter(LogEntryModel.level == level)
            if exclude_ids:
                q = q.filter(LogEntryModel.id.not_in(exclude_ids))
            if after_id is not None:
                q = q.filter(LogEntryModel.id > after_id).order_by(LogEntryModel.id.asc())
            else:
                q = q.order_by(LogEntryModel.timestamp.asc(), LogEntryModel.id.asc())
            if offset:
                q = q.offset(offset)
            if limit is not None:
                q = q.limit(limit)
            return [_log_record(log) for log in q.all()]
        finally:
            session.close()

    def get_log_count(self, optimization_id: str, *, level: str | None = None) -> int:
        """Return the number of log entries for a job, optionally filtered by level.

        Args:
            optimization_id: ID of the job to inspect.
            level: When set, counts only entries at this level.

        Returns:
            Number of matching log entries.
        """
        session = self._get_session()
        try:
            q = session.query(LogEntryModel).filter(LogEntryModel.optimization_id == optimization_id)
            if level:
                q = q.filter(LogEntryModel.level == level)
            return q.count()
        finally:
            session.close()

    def list_jobs_by_status(
        self, statuses: Sequence[str], *, username: str | None = None, limit_per_status: int = 100
    ) -> list[dict[str, Any]]:
        """List the runs in some statuses with the few fields the dashboard stream sends.

        One statement gives one view of all statuses, so a run that changes
        status during the read is not missed or listed twice. It never reads
        ``payload`` or ``result``.

        Args:
            statuses: Statuses to list; the rows follow this order.
            username: Restrict to jobs owned by this user when set.
            limit_per_status: Maximum number of rows for each status.

        Returns:
            ``optimization_id``, ``status``, ``payload_overview``,
            ``latest_metrics``, ``progress_count`` and ``log_count`` of each
            run, by status and then newest first.
        """
        session = self._get_session()
        try:
            newest = func.row_number().over(partition_by=JobModel.status, order_by=JobModel.created_at.desc())
            ranked = session.query(
                JobModel.optimization_id,
                JobModel.status,
                JobModel.payload_overview,
                JobModel.latest_metrics,
                newest.label("place"),
            ).filter(JobModel.status.in_(statuses))
            if username:
                ranked = ranked.filter(JobModel.username == username)
            job = ranked.subquery("ranked").c
            progress_count, log_count = (
                session.query(func.count()).filter(model.optimization_id == job.optimization_id).scalar_subquery()
                for model in (ProgressEventModel, LogEntryModel)
            )
            rows = (
                session.query(
                    job.optimization_id, job.status, job.payload_overview, job.latest_metrics, progress_count, log_count
                )
                .filter(job.place <= limit_per_status)
                .order_by(case({name: place for place, name in enumerate(statuses)}, value=job.status), job.place)
                .all()
            )
        finally:
            session.close()
        return [
            {
                "optimization_id": optimization_id,
                "status": status,
                "payload_overview": overview or {},
                "latest_metrics": metrics or {},
                "progress_count": progress,
                "log_count": logs,
            }
            for optimization_id, status, overview, metrics, progress, logs in rows
        ]

    def scan_jobs_for_analytics(
        self,
        *,
        status: str | None = None,
        username: str | None = None,
        limit: int = 10000,
    ) -> list[JobRecord]:
        """Skinny newest-first job scan for the analytics KPI rollups.

        Rows are shaped like :meth:`list_jobs` output but carry only the
        fields the aggregations read: ``status`` plus pruned
        ``payload_overview`` and ``result`` dicts. The pruning happens in the
        SELECT itself — the full ``result`` blob (per-example outputs,
        often multi-MB) never leaves the database, which is what
        keeps a 10k-row scan from spiking the API process.

        Args:
            status: Restrict to jobs with this status when set.
            username: Restrict to jobs owned by this user when set.
            limit: Maximum number of rows to scan, newest first.

        Returns:
            Skinny job rows in newest-first order.
        """
        session = self._get_session()
        try:
            q = session.query(JobModel)
            if status:
                q = q.filter(JobModel.status == status)
            if username:
                q = q.filter(JobModel.username == username)
            job, page = self._newest_page(session, q, limit=limit)
            page, result_summary = _with_result_summary(page, job, postgres=self._is_postgres)
            overview = job.payload_overview
            rows = page.with_entities(
                job.optimization_id,
                job.status,
                overview[PAYLOAD_OVERVIEW_OPTIMIZER_NAME].as_string(),
                overview[PAYLOAD_OVERVIEW_MODEL_NAME].as_string(),
                overview[PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE].as_string(),
                overview[PAYLOAD_OVERVIEW_DATASET_ROWS].as_string(),
                *result_summary,
            ).all()
        finally:
            session.close()
        return [_assemble_analytics_row(row) for row in rows]

    @property
    def _is_postgres(self) -> bool:
        """Return whether the store runs on PostgreSQL, not SQLite."""
        return self._engine.dialect.name == "postgresql"

    def _newest_page(self, session: Session, query: Query, *, limit: int, offset: int = 0) -> tuple[Any, Query]:
        """Cut a filtered jobs query to one page, newest first, before any JSON is read.

        PostgreSQL computes the SELECT expressions of every matching row before
        a sort, so JSON reads next to the LIMIT cover far more rows than the
        page. A subquery cuts the page first. SQLite keeps the plain query.

        Args:
            session: The open session to build the query on.
            query: The filtered ``JobModel`` query.
            limit: Maximum number of rows to return.
            offset: Number of rows to skip from the start.

        Returns:
            The job entity to select from, and the page query on it.
        """
        page = query.order_by(JobModel.created_at.desc()).offset(offset).limit(limit)
        if not self._is_postgres:
            return JobModel, page
        job = aliased(JobModel, page.subquery("page"))
        return job, session.query(job).order_by(job.created_at.desc())

    def _list_page(
        self,
        session: Session,
        query: Query,
        *,
        limit: int,
        offset: int,
        with_counts: bool,
        with_result: bool,
        with_repo: bool,
    ) -> list[JobRecord]:
        """Load one page of list rows; shared by every list surface.

        A row carries every ``jobs`` column except the two JSON blobs, which
        never leave the database.

        Args:
            session: The open session ``query`` was built on.
            query: The filtered ``JobModel`` query.
            limit: Maximum number of rows to return.
            offset: Number of rows to skip from the start.
            with_counts: Fold in the counts and summary text (see :meth:`_rows_with_counts`).
            with_result: Read the ``result`` scalars; ``result`` is ``None`` without them.
            with_repo: Read the repository target; the row has no ``repo`` key without it.

        Returns:
            The page's rows, newest first.
        """
        job, page = self._newest_page(session, query, limit=limit, offset=offset)
        result_summary: tuple[Any, ...] = ()
        repo_target: tuple[Any, ...] = ()
        if with_result:
            page, result_summary = _with_result_summary(page, job, postgres=self._is_postgres)
        if with_repo:
            page, repo_target = _with_repo_target(page, job, postgres=self._is_postgres)
        rows = (
            page.with_entities(job, *result_summary, *repo_target)
            .only_return_tuples(True)
            .options(defer(job.payload), defer(job.result))
            .all()
        )
        records: list[JobRecord] = []
        for model, *scalars in rows:
            record = self._job_to_dict(model, include_payload=False, include_result=False)
            if with_result:
                record["result"] = _assemble_result_summary(scalars[: len(result_summary)])
            if with_repo:
                record["repo"] = _assemble_repo_target(scalars[len(result_summary) :])
            records.append(record)
        return self._rows_with_counts(session, records) if with_counts else records

    def list_jobs(
        self,
        *,
        status: str | None = None,
        username: str | None = None,
        optimization_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
        with_counts: bool = True,
        with_result: bool = True,
        with_repo: bool = True,
    ) -> list[JobRecord]:
        """List jobs with optional filtering and pagination, newest first.

        Progress and log counts are folded in via two aggregate
        queries so each returned row includes ``progress_count`` and
        ``log_count`` without N extra round trips.

        Args:
            status: Restrict to jobs with this status when set.
            username: Restrict to jobs owned by this user when set.
            optimization_type: Restrict to a particular run type when set.
            limit: Maximum number of rows to return.
            offset: Number of rows to skip from the start.
            with_counts: When ``False``, skip the progress/log/summary
                aggregate folding entirely — analytics rollups scan up to 10k
                rows and never read those fields, so the aggregates would run
                a 10k-element ``IN (...)`` scan for nothing.
            with_result: When ``False``, skip the ``result`` scalars; each row
                then reports ``result`` as ``None``.
            with_repo: When ``False``, skip the repository target; the rows
                then have no ``repo`` key.

        Returns:
            Matching ``JobRecord`` rows in newest-first order, with
            ``progress_count`` / ``log_count`` populated when ``with_counts``.
            ``result`` carries only its summary scalars (see
            :func:`_assemble_result_summary`); :meth:`get_job` returns the
            full blob.
        """
        session = self._get_session()
        try:
            q = session.query(JobModel)
            if status:
                q = q.filter(JobModel.status == status)
            if username:
                q = q.filter(JobModel.username == username)
            if optimization_type:
                q = q.filter(JobModel.optimization_type == optimization_type)
            return self._list_page(
                session,
                q,
                limit=limit,
                offset=offset,
                with_counts=with_counts,
                with_result=with_result,
                with_repo=with_repo,
            )
        finally:
            session.close()

    def _rows_with_counts(self, session: Session, records: list[JobRecord]) -> list[JobRecord]:
        """Fold progress/log counts and summary text into list rows.

        Two aggregate queries (plus the embedding lookup) keyed on the page's
        ``optimization_ids`` so each row carries ``progress_count`` /
        ``log_count`` / ``summary_text`` without an N-per-row round trip. Shared
        by :meth:`list_jobs`, :meth:`list_jobs_shared_with` and
        :meth:`list_jobs_visible_to`.

        Args:
            session: The open session the ``records`` were loaded on.
            records: The page of :meth:`_list_page` rows to enrich in place.

        Returns:
            The same rows with the folded counts.
        """
        optimization_ids = [str(record["optimization_id"]) for record in records]
        progress_counts: dict[str, int] = (
            {
                row[0]: row[1]
                for row in session.query(ProgressEventModel.optimization_id, func.count())
                .filter(ProgressEventModel.optimization_id.in_(optimization_ids))
                .group_by(ProgressEventModel.optimization_id)
                .all()
            }
            if optimization_ids
            else {}
        )
        log_counts: dict[str, int] = (
            {
                row[0]: row[1]
                for row in session.query(LogEntryModel.optimization_id, func.count())
                .filter(LogEntryModel.optimization_id.in_(optimization_ids))
                .group_by(LogEntryModel.optimization_id)
                .all()
            }
            if optimization_ids
            else {}
        )
        # summary_text lives in job_embeddings, which only exists on the
        # semantic backend; skip the lookup entirely on the lexical backend so
        # the join target isn't a missing relation (callers fall back to None).
        summary_texts: dict[str, str | None] = (
            {
                row[0]: row[1]
                for row in session.query(
                    JobEmbeddingModel.optimization_id,
                    JobEmbeddingModel.summary_text,
                )
                .filter(JobEmbeddingModel.optimization_id.in_(optimization_ids))
                .all()
            }
            if optimization_ids and settings.embeddings_enabled
            else {}
        )
        for record in records:
            oid = str(record["optimization_id"])
            record["progress_count"] = progress_counts.get(oid, 0)
            record["log_count"] = log_counts.get(oid, 0)
            record["summary_text"] = summary_texts.get(oid)
        return records

    def list_jobs_shared_with(
        self,
        username: str,
        *,
        limit: int = 50,
        offset: int = 0,
        with_counts: bool = True,
        with_result: bool = True,
        with_repo: bool = True,
    ) -> list[JobRecord]:
        """List jobs shared with ``username`` via a member grant, newest first.

        Joins ``optimization_share_grants`` on ``grantee_username`` so a member
        sees runs they were invited to but do not own. Grants the member hid
        from their own view are skipped. The same count-folding as
        :meth:`list_jobs` is applied; the grant role is not attached here (the
        caller resolves roles for the page via
        :func:`core.api.sharing_access.list_grants_for_user`).

        Args:
            username: Grantee username (compared case-insensitively).
            limit: Maximum number of rows to return.
            offset: Number of rows to skip from the start.
            with_counts: When ``False``, skip the progress/log/summary
                aggregate folding, as in :meth:`list_jobs`.
            with_result: When ``False``, skip the ``result`` scalars; each row
                then reports ``result`` as ``None``.
            with_repo: When ``False``, skip the repository target; the rows
                then have no ``repo`` key.

        Returns:
            Matching ``JobRecord`` rows in newest-first order, with ``result``
            pruned to its summary scalars as in :meth:`list_jobs`.
        """
        normalized = username.strip().lower()
        session = self._get_session()
        try:
            q = (
                session.query(JobModel)
                .join(
                    OptimizationShareGrantModel,
                    OptimizationShareGrantModel.optimization_id == JobModel.optimization_id,
                )
                .filter(OptimizationShareGrantModel.grantee_username == normalized)
                .filter(OptimizationShareGrantModel.hidden_at.is_(None))
            )
            return self._list_page(
                session,
                q,
                limit=limit,
                offset=offset,
                with_counts=with_counts,
                with_result=with_result,
                with_repo=with_repo,
            )
        finally:
            session.close()

    def count_jobs_shared_with(self, username: str) -> int:
        """Count jobs shared with ``username`` via a member grant.

        Args:
            username: Grantee username (compared case-insensitively).

        Returns:
            Number of optimizations the user holds a grant on.
        """
        normalized = username.strip().lower()
        session = self._get_session()
        try:
            return (
                session.query(func.count(OptimizationShareGrantModel.optimization_id))
                .join(
                    JobModel,
                    OptimizationShareGrantModel.optimization_id == JobModel.optimization_id,
                )
                .filter(OptimizationShareGrantModel.grantee_username == normalized)
                .filter(OptimizationShareGrantModel.hidden_at.is_(None))
                .scalar()
                or 0
            )
        finally:
            session.close()

    def list_jobs_visible_to(
        self,
        username: str,
        *,
        status: str | None = None,
        optimization_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
        with_counts: bool = True,
        with_result: bool = True,
        with_repo: bool = True,
    ) -> list[JobRecord]:
        """List jobs the caller owns or was granted access to, newest first.

        Unions the caller's own jobs with jobs shared to them via a member
        grant (Drive-style sharing), de-duplicated, ordered newest-first and
        paginated as a single set. Powers the unified control panel, where a
        collaborator sees their own runs and runs shared with them together.

        Args:
            username: The caller. Owned rows match exactly (mirroring
                :meth:`list_jobs`); grant rows match case-insensitively
                because grants store a lowercased grantee.
            status: Restrict to jobs with this status when set.
            optimization_type: Restrict to a particular run type when set.
            limit: Maximum number of rows to return.
            offset: Number of rows to skip from the start.
            with_counts: When ``False``, skip the progress/log/summary
                aggregate folding, as in :meth:`list_jobs` — the dashboard
                analytics scan never reads those fields.
            with_result: When ``False``, skip the ``result`` scalars; each row
                then reports ``result`` as ``None``.
            with_repo: When ``False``, skip the repository target; the rows
                then have no ``repo`` key.

        Returns:
            Matching ``JobRecord`` rows in newest-first order with
            ``progress_count`` / ``log_count`` / ``summary_text`` folded in
            when ``with_counts``, and ``result`` pruned to its summary
            scalars as in :meth:`list_jobs`.
        """
        normalized = username.strip().lower()
        session = self._get_session()
        try:
            grant_ids = session.query(OptimizationShareGrantModel.optimization_id).filter(
                OptimizationShareGrantModel.grantee_username == normalized,
                OptimizationShareGrantModel.hidden_at.is_(None),
            )
            q = session.query(JobModel).filter(
                or_(JobModel.username == username, JobModel.optimization_id.in_(grant_ids))
            )
            if status:
                q = q.filter(JobModel.status == status)
            if optimization_type:
                q = q.filter(JobModel.optimization_type == optimization_type)
            return self._list_page(
                session,
                q,
                limit=limit,
                offset=offset,
                with_counts=with_counts,
                with_result=with_result,
                with_repo=with_repo,
            )
        finally:
            session.close()

    def list_dataset_runs(self, username: str, dataset_id: str, *, limit: int) -> list[dict[str, Any]]:
        """List the visible runs that a user submitted from one library dataset, newest first.

        The match runs in the database and reads only the named fields. The
        list SELECT of :meth:`list_jobs_visible_to` also opens the large
        ``payload`` and ``result`` of every run.

        Args:
            username: The caller; the visibility rule is that of
                :meth:`list_jobs_visible_to`.
            dataset_id: The dataset that the runs recorded at submit time.
            limit: Maximum number of runs to return.

        Returns:
            The id, name, status, type, owner and ISO creation time of each run.
        """
        overview = JobModel.payload_overview
        session = self._get_session()
        try:
            grant_ids = session.query(OptimizationShareGrantModel.optimization_id).filter(
                OptimizationShareGrantModel.grantee_username == username.strip().lower(),
                OptimizationShareGrantModel.hidden_at.is_(None),
            )
            rows = (
                session.query(
                    JobModel.optimization_id,
                    overview[PAYLOAD_OVERVIEW_NAME].as_string(),
                    JobModel.status,
                    overview[PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE].as_string(),
                    JobModel.username,
                    JobModel.created_at,
                )
                .filter(or_(JobModel.username == username, JobModel.optimization_id.in_(grant_ids)))
                .filter(overview[PAYLOAD_OVERVIEW_SOURCE_DATASET_ID].as_string() == dataset_id)
                .order_by(JobModel.created_at.desc())
                .limit(limit)
            )
            return [
                {
                    "optimization_id": run_id,
                    "name": name,
                    "status": status,
                    "optimization_type": kind,
                    "username": owner,
                    "created_at": created_at.isoformat(),
                }
                for run_id, name, status, kind, owner, created_at in rows
            ]
        finally:
            session.close()

    def count_jobs_visible_to(
        self, username: str, *, status: str | None = None, optimization_type: str | None = None
    ) -> int:
        """Count jobs the caller owns or was granted access to.

        The union counterpart of :meth:`list_jobs_visible_to`; matching rules
        are identical.

        Args:
            username: The caller (owned exact, grants case-insensitive).
            status: Restrict count to this status when set.
            optimization_type: Restrict count to this run type when set.

        Returns:
            Number of optimizations visible to the caller under the filters.
        """
        normalized = username.strip().lower()
        session = self._get_session()
        try:
            grant_ids = session.query(OptimizationShareGrantModel.optimization_id).filter(
                OptimizationShareGrantModel.grantee_username == normalized,
                OptimizationShareGrantModel.hidden_at.is_(None),
            )
            q = session.query(func.count(JobModel.optimization_id)).filter(
                or_(JobModel.username == username, JobModel.optimization_id.in_(grant_ids))
            )
            if status:
                q = q.filter(JobModel.status == status)
            if optimization_type:
                q = q.filter(JobModel.optimization_type == optimization_type)
            return q.scalar() or 0
        finally:
            session.close()

    def count_users(self) -> int:
        """Count total registered accounts.

        Backs the sign-up cap (:data:`core.config.settings.max_total_users`): the
        registration path refuses new accounts once this reaches the cap. The
        count is advisory — it runs outside the insert's transaction, so a small
        overshoot at the boundary under concurrent sign-ups is acceptable.

        Returns:
            The number of rows in the ``users`` table.
        """
        session = self._get_session()
        try:
            return session.query(func.count(UserModel.email)).scalar() or 0
        finally:
            session.close()

    def count_monthly_active_users(self, month_start: date) -> int:
        """Count identities admitted during one UTC calendar month.

        Args:
            month_start: First UTC date of the month to count.

        Returns:
            Number of distinct admitted identities for the month.
        """
        session = self._get_session()
        try:
            return (
                session.query(func.count(MonthlyActiveUserModel.username))
                .filter(MonthlyActiveUserModel.month_start == month_start)
                .scalar()
                or 0
            )
        finally:
            session.close()

    def admit_monthly_active_user(self, username: str, month_start: date, limit: int) -> bool:
        """Atomically admit one identity if monthly capacity remains.

        A transaction-scoped advisory lock serializes only first-seen monthly
        identities across API replicas. Returning users hit the composite key
        fast path, while PgBouncer transaction mode safely releases the lock at
        commit.

        Args:
            username: Normalized authenticated identity.
            month_start: First UTC date of the month being admitted.
            limit: Maximum distinct identities allowed for the month.

        Returns:
            ``True`` for an existing or newly admitted identity; ``False`` when
            the month is already at capacity.
        """
        session = self._get_session()
        try:
            if session.bind is not None and session.bind.dialect.name == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 742137000004})
            key = (month_start, username)
            if session.get(MonthlyActiveUserModel, key) is not None:
                session.commit()
                return True
            count = (
                session.query(func.count(MonthlyActiveUserModel.username))
                .filter(MonthlyActiveUserModel.month_start == month_start)
                .scalar()
                or 0
            )
            if count >= limit:
                session.rollback()
                return False
            session.add(MonthlyActiveUserModel(month_start=month_start, username=username))
            session.commit()
            return True
        finally:
            session.close()

    def count_jobs_by_status(self, *, username: str | None = None) -> dict[str, int]:
        """Count jobs per status in a single ``GROUP BY`` query.

        One round trip replaces the per-status ``count_jobs`` fan-out on the
        dashboard stat-card path; bucket values are identical.

        Args:
            username: Restrict counts to this owner when set.

        Returns:
            Mapping of status name to row count (statuses with no rows are
            simply absent).
        """
        session = self._get_session()
        try:
            q = session.query(JobModel.status, func.count(JobModel.optimization_id))
            if username:
                q = q.filter(JobModel.username == username)
            return dict(q.group_by(JobModel.status).all())
        finally:
            session.close()

    def count_jobs_by_status_visible_to(self, username: str) -> dict[str, int]:
        """Count jobs per status among rows the caller owns or holds a grant on.

        The single-round-trip union counterpart of :meth:`count_jobs_by_status`;
        matching rules mirror :meth:`count_jobs_visible_to`.

        Args:
            username: The caller (owned exact, grants case-insensitive).

        Returns:
            Mapping of status name to visible-row count.
        """
        normalized = username.strip().lower()
        session = self._get_session()
        try:
            grant_ids = session.query(OptimizationShareGrantModel.optimization_id).filter(
                OptimizationShareGrantModel.grantee_username == normalized,
                OptimizationShareGrantModel.hidden_at.is_(None),
            )
            q = session.query(JobModel.status, func.count(JobModel.optimization_id)).filter(
                or_(JobModel.username == username, JobModel.optimization_id.in_(grant_ids)),
            )
            return dict(q.group_by(JobModel.status).all())
        finally:
            session.close()

    def count_jobs(
        self, *, status: str | None = None, username: str | None = None, optimization_type: str | None = None
    ) -> int:
        """Count jobs matching the given filters.

        Args:
            status: Restrict count to this status when set.
            username: Restrict count to this owner when set.
            optimization_type: Restrict count to this run type when set.

        Returns:
            Number of matching rows.
        """
        session = self._get_session()
        try:
            q = session.query(func.count(JobModel.optimization_id))
            if status:
                q = q.filter(JobModel.status == status)
            if username:
                q = q.filter(JobModel.username == username)
            if optimization_type:
                q = q.filter(JobModel.optimization_type == optimization_type)
            return q.scalar() or 0
        finally:
            session.close()

    def get_queue_metrics(self) -> tuple[int, float]:
        """Return pending-job depth and oldest pending-job age in seconds.

        Returns:
            ``(pending_count, queue_age_seconds)`` with age set to ``0.0`` when
            no jobs are pending.
        """
        if self._engine.dialect.name == "postgresql":
            with self._engine.connect() as conn:
                row = conn.execute(
                    text(
                        """
                        SELECT
                            count(*)::int AS pending_count,
                            COALESCE(EXTRACT(EPOCH FROM (now() - min(created_at))), 0) AS queue_age_seconds
                        FROM jobs
                        WHERE status = 'pending'
                        """
                    )
                ).one()
            return int(row[0] or 0), float(row[1] or 0.0)

        session = self._get_session()
        try:
            pending_count, oldest_created_at = (
                session.query(func.count(JobModel.optimization_id), func.min(JobModel.created_at))
                .filter(JobModel.status == "pending")
                .one()
            )
            if oldest_created_at is None:
                return int(pending_count or 0), 0.0
            if oldest_created_at.tzinfo is None:
                oldest_created_at = oldest_created_at.replace(tzinfo=UTC)
            age_seconds = max(0.0, (datetime.now(UTC) - oldest_created_at).total_seconds())
            return int(pending_count or 0), age_seconds
        finally:
            session.close()

    def stage_dataset(self, username: str, dataset_filename: str, rows: list[dict[str, Any]]) -> str:
        """Persist wizard-parsed dataset rows for an agent-driven submit.

        Args:
            username: Submitter who owns the staged copy.
            dataset_filename: Original filename for diagnostics.
            rows: Parsed dataset rows; must be non-empty.

        Returns:
            The opaque staged-dataset id used by ``/run``.

        Raises:
            ValueError: When ``rows`` is empty.
        """
        if not rows:
            raise ValueError("staged dataset rows must be non-empty")
        staged_id = uuid4().hex
        session = self._get_session()
        try:
            session.add(
                AgentStagedDatasetModel(
                    id=staged_id,
                    username=username,
                    # PostgreSQL refuses a NUL and half a character.
                    dataset_filename=make_storable(dataset_filename),
                    rows=make_storable(rows),
                    row_count=len(rows),
                )
            )
            session.commit()
            return staged_id
        except SQLAlchemyError:
            session.rollback()
            raise
        finally:
            session.close()

    def get_staged_dataset(self, staged_dataset_id: str, username: str) -> list[dict[str, Any]] | None:
        """Fetch staged rows by id, scoped to the calling user.

        Args:
            staged_dataset_id: Id previously returned by ``stage_dataset``.
            username: Authenticated caller — scope guards against cross-user reads.

        Returns:
            The persisted rows, or ``None`` when the row is missing or owned
            by another user.
        """
        session = self._get_session()
        try:
            row = (
                session.query(AgentStagedDatasetModel)
                .filter(
                    AgentStagedDatasetModel.id == staged_dataset_id,
                    AgentStagedDatasetModel.username == username,
                )
                .one_or_none()
            )
            if row is None:
                return None
            return list(row.rows)
        finally:
            session.close()

    def delete_staged_dataset(self, staged_dataset_id: str, username: str) -> bool:
        """Drop a staged dataset once it has been consumed.

        Args:
            staged_dataset_id: Id to evict.
            username: Authenticated caller — scope guards against cross-user deletes.

        Returns:
            ``True`` when a row was deleted, ``False`` when none matched.
        """
        session = self._get_session()
        try:
            deleted = (
                session.query(AgentStagedDatasetModel)
                .filter(
                    AgentStagedDatasetModel.id == staged_dataset_id,
                    AgentStagedDatasetModel.username == username,
                )
                .delete(synchronize_session=False)
            )
            session.commit()
            return bool(deleted)
        except SQLAlchemyError:
            session.rollback()
            raise
        finally:
            session.close()
