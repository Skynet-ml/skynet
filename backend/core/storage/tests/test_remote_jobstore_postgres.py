"""Live-Postgres concurrency tests for ``RemoteDBJobStore.claim_next_job`` and the sandbox trial rows.

These tests verify that ``FOR UPDATE SKIP LOCKED`` actually serializes
concurrent claimers — something SQLite cannot exercise because it lacks
row-level locking. They are gated on ``APP_TEST_DB_URL`` — a dedicated
opt-in, **never** ``REMOTE_DB_URL``, because setup can drop a legacy schema
and the tests mutate job rows, while ``tests/conftest.py`` loads
``backend/.env`` into the environment: a developer's ordinary config must
not point these tests at their local database. Use a throwaway::

    APP_TEST_DB_URL=postgresql://skynet:skynet@localhost:5432/testdb \
        pytest backend/core/storage/tests/test_remote_jobstore_postgres.py

Without that env var the entire module is skipped, so unit-test CI is
unaffected.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import pickle
import random
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from gepa.core.state import GEPAState, ValsetEvaluation
from pydantic import SecretStr
from sqlalchemy import create_engine, event, make_url, text
from sqlalchemy.orm import Session

import core.storage.remote as remote_mod
from alembic import command
from core.billing.budgets import BudgetService
from core.config import app_env, settings
from core.constants import PROGRESS_BASELINE
from core.sandbox import ResourceRequest, SandboxEnvironment, SandboxSpec
from core.sandbox.pool import BoxOutcome, BoxWork, DurableTrials, SandboxPool, TrialFingerprintError, TrialStatus
from core.sandbox.tests.fake_provider import InMemorySandbox
from core.storage.models import MAX_PROGRESS_EVENT_KEY_LENGTH, PROGRESS_EVENT_KEY, BillingCustomerModel
from core.storage.remote import RemoteDBJobStore
from core.storage.tests.test_remote_jobstore import check_orphan_sweep_payload_shapes
from core.worker.checkpoint_compat import checkpoint_manifest
from load_tests.lib.local_database import foreign_database_targets

TEST_DB_URL = app_env("APP_TEST_DB_URL")
BACKEND_DIR = Path(__file__).resolve().parents[3]
# Shared by the job store and notification test modules, so their xdist workers migrate APP_TEST_DB_URL one at a time.
_MIGRATE_LOCK = Path(tempfile.gettempdir()) / "skynet-postgres-tests-migrate.lock"
# xdist runs the tests of this module on several workers at once, and claim_next_job claims any pending job.
_JOBS_TEST_LOCK = Path(tempfile.gettempdir()) / "skynet-postgres-tests-jobs.lock"

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="APP_TEST_DB_URL not set to a postgresql:// URL — skipping live-DB tests.",
)


def _reset_legacy_schema(db_url: str) -> None:
    """Drop ``public`` if the target DB holds pre-Alembic legacy tables.

    The baseline migration uses ``CREATE TABLE IF NOT EXISTS`` for idempotency
    on properly-versioned databases, but a target that was bootstrapped by
    hand for an earlier release leaves stale, schema-incompatible tables
    (e.g. an old ``job_logs`` keyed on ``job_id`` instead of
    ``optimization_id``) that the guard skips over. Detect that legacy state
    by the absence of ``alembic_version`` and a non-empty ``public`` schema,
    and reset it so the upgrade runs against a clean slate. Properly-migrated
    and empty databases are left untouched.

    Args:
        db_url: SQLAlchemy URL of the live Postgres test target.
    """
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            already_versioned = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = 'alembic_version'"
                )
            ).scalar()
            if already_versioned:
                return
            has_legacy_tables = conn.execute(
                text("SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' LIMIT 1")
            ).scalar()
            if not has_legacy_tables:
                return
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
            conn.commit()
    finally:
        engine.dispose()


def _upgrade_to_head(db_url: str) -> None:
    """Upgrade ``db_url`` to Alembic head, and never touch the ``REMOTE_DB_URL`` database.

    ``alembic/env.py`` replaces ``sqlalchemy.url`` with ``REMOTE_DB_URL`` when
    that variable is set, and ``tests/conftest.py`` loads a developer's
    ``backend/.env`` (which points it at the dev database). So the variable
    is set to the test URL for the length of the upgrade only (SKY-803).
    A call from code has no CLI options, so ``env.py`` also upgrades every
    ``STEP_LOG_SHARDS`` database that ``backend/.env`` names. The shard map is
    empty for the length of the upgrade (SKY-824).

    Args:
        db_url: SQLAlchemy URL of the live Postgres test target.
    """
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("REMOTE_DB_URL", db_url)
        mp.setattr(settings, "step_log_shards", {})
        command.upgrade(alembic_cfg, "head")


def migrate_test_db(db_url: str) -> None:
    """Reset a legacy schema in ``db_url`` and upgrade it to Alembic head, one xdist worker at a time.

    Args:
        db_url: SQLAlchemy URL of the live Postgres test target.

    Raises:
        RuntimeError: When the server is not local and not ``APP_TEST_DB_DISPOSABLE_HOST``.
    """
    foreign = foreign_database_targets(db_url, app_env("APP_TEST_DB_DISPOSABLE_HOST"))
    if foreign:
        raise RuntimeError(f"refusing to migrate a test database on a non-local server ({', '.join(foreign)})")
    # Each xdist worker migrates the same empty database from its own module fixture, and concurrent
    # CREATE TABLE races in pg_type. A Postgres advisory lock would deadlock with CREATE INDEX CONCURRENTLY,
    # which waits for the lock holder's open transaction, so a file lock lets one worker migrate at a time.
    with _MIGRATE_LOCK.open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        _reset_legacy_schema(db_url)
        _upgrade_to_head(db_url)


@contextlib.contextmanager
def own_database(db_url: str, label: str) -> Iterator[str]:
    """Create a new, empty database next to ``db_url`` for one test module, and drop it at the end.

    A test that wipes ``public`` or changes the migrated tables uses this database. So it never
    deletes the tables that other xdist workers use at the same time in ``APP_TEST_DB_URL`` (SKY-831).
    It skips the test on a server that is not local, so a stray URL never creates or wipes a database
    on a managed Postgres. The CI check names its own throwaway server in ``APP_TEST_DB_DISPOSABLE_HOST``.

    Args:
        db_url: SQLAlchemy URL of the live Postgres test target. The new database is on its server.
        label: A short name part that tells which module made the database.

    Yields:
        The SQLAlchemy URL of the new database.
    """
    foreign = foreign_database_targets(db_url, app_env("APP_TEST_DB_DISPOSABLE_HOST"))
    if foreign:
        pytest.skip(f"refusing to create a test database on a non-local server ({', '.join(foreign)})")
    url = make_url(db_url)
    # Postgres cuts names at 63 bytes, so the unique part comes first and a long base name is cut instead.
    name = f"{uuid.uuid4().hex[:8]}_{label}_{url.database}".encode()[:63].decode(errors="ignore")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield url.set(database=name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


def _open_store(db_url: str) -> RemoteDBJobStore:
    """Open a store on ``db_url`` with no step log shards.

    The store constructor runs Alembic on an adopted database, and that upgrade also migrates every
    ``STEP_LOG_SHARDS`` database. The store also keeps the shard map of the settings. So the shard
    map is empty while the store opens (SKY-831).

    Args:
        db_url: SQLAlchemy URL of the live Postgres test target.

    Returns:
        The store. The caller disposes its engine.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(settings, "step_log_shards", {})
        return RemoteDBJobStore(db_url)


@pytest.fixture(scope="module")
def store() -> Iterator[RemoteDBJobStore]:
    """Yield a single store backed by the real Postgres for the whole module.

    The live database is upgraded to Alembic head first so model changes
    such as new indexed columns are present before rows are inserted.
    The store is reused across tests to avoid repeating that setup work.
    """
    migrate_test_db(TEST_DB_URL or "")

    s = _open_store(TEST_DB_URL or "")
    try:
        yield s
    finally:
        s.engine.dispose()


@pytest.fixture(autouse=True)
def _one_jobs_test_at_a_time() -> Iterator[None]:
    """Run the tests of this module one at a time across xdist workers.

    A claim in one test can take a job that another test seeded, and a resume
    sets a claimed job back to pending, so the concurrent claimers saw foreign
    and duplicate claims about 1 run in 3 (SKY-824).

    Yields:
        Nothing. The lock is held for the length of the test and its fixtures.
    """
    with _JOBS_TEST_LOCK.open("w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield


def test_alembic_setup_uses_the_test_url_when_remote_db_url_points_elsewhere(
    store: RemoteDBJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrade the ``APP_TEST_DB_URL`` database even when ``REMOTE_DB_URL`` names another database.

    The ``store`` fixture runs first, so a legacy test database gets its reset before this upgrade.
    """
    other_url = make_url(TEST_DB_URL or "").set(database=f"sky803_missing_{uuid.uuid4().hex[:8]}")
    other = other_url.render_as_string(hide_password=False)
    monkeypatch.setenv("REMOTE_DB_URL", other)

    # The other database does not exist, so an upgrade that went to it would raise.
    _upgrade_to_head(TEST_DB_URL or "")

    engine = create_engine(TEST_DB_URL or "")
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    finally:
        engine.dispose()
    assert os.environ["REMOTE_DB_URL"] == other


def test_alembic_setup_skips_the_step_log_shards_from_the_settings(
    store: RemoteDBJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrade only the test database, even when ``STEP_LOG_SHARDS`` names another database.

    Args:
        store: Used only so that its fixture migrates the test database first.
        monkeypatch: Sets ``settings.step_log_shards`` for this test.
    """
    shard_url = make_url(TEST_DB_URL or "").set(database=f"sky824_missing_shard_{uuid.uuid4().hex[:8]}")
    shards = {"proof": SecretStr(shard_url.render_as_string(hide_password=False))}
    monkeypatch.setattr(settings, "step_log_shards", shards)

    # The shard database does not exist, so a shard upgrade would raise.
    _upgrade_to_head(TEST_DB_URL or "")

    assert settings.step_log_shards is shards


def test_the_store_opens_without_the_step_log_shards_from_the_settings(
    store: RemoteDBJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Open a store that neither migrates nor keeps a ``STEP_LOG_SHARDS`` database (SKY-831).

    Args:
        store: Used only so that its fixture migrates the test database first.
        monkeypatch: Sets ``settings.step_log_shards`` for this test.
    """
    shard_url = make_url(TEST_DB_URL or "").set(database=f"sky831_missing_shard_{uuid.uuid4().hex[:8]}")
    shards = {"proof": SecretStr(shard_url.render_as_string(hide_password=False))}
    monkeypatch.setattr(settings, "step_log_shards", shards)

    # The database is adopted, so the store runs an upgrade; a shard upgrade would raise.
    opened = _open_store(TEST_DB_URL or "")
    try:
        assert opened.step_log_shards.names() == ("main",)
    finally:
        opened.engine.dispose()
    assert settings.step_log_shards is shards


@pytest.fixture
def seeded_jobs(store: RemoteDBJobStore) -> Iterator[list[str]]:
    """Seed a uniquely-prefixed batch of pending jobs and clean them up after.

    Using a per-test UUID prefix keeps these tests safe to run against a
    shared Postgres without colliding with real data or with parallel
    test runs.
    """
    prefix = f"concurrency-test-{uuid.uuid4().hex[:8]}"
    ids = [f"{prefix}-{i:03d}" for i in range(20)]
    for oid in ids:
        store.create_job(oid)
        # A pending row is only claimable once its payload is written (see
        # claim_next_job's payload-presence guard), so seed one here.
        store.update_job(oid, payload={"ok": True})
    try:
        yield ids
    finally:
        store.delete_jobs(ids)


def test_concurrent_claimers_never_collide(store: RemoteDBJobStore, seeded_jobs: list[str]) -> None:
    """Twenty pending rows + ten concurrent claimers → every claim is unique.

    Each worker drains aggressively (stops only after several consecutive
    empty responses) because ``FOR UPDATE SKIP LOCKED`` can transiently
    return ``None`` while a peer transaction holds the row lock during
    commit — a single ``None`` does not mean the queue is empty. We assert
    (a) no two workers received the same ``optimization_id`` and (b) every
    seeded job was claimed exactly once.
    """
    expected_ids = set(seeded_jobs)
    worker_count = 10
    empty_streak_to_stop = 5

    def worker(worker_idx: int) -> list[str]:
        """Drain the pending queue from this worker until the streak threshold."""
        worker_id = f"pod-{worker_idx}"
        out: list[str] = []
        empty_streak = 0
        while empty_streak < empty_streak_to_stop:
            row = store.claim_next_job(worker_id, lease_seconds=60.0)
            if row is None:
                empty_streak += 1
                time.sleep(0.01)
                continue
            empty_streak = 0
            out.append(row["optimization_id"])
        return out

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        results = list(pool.map(worker, range(worker_count)))

    claimed: list[str] = [oid for batch in results for oid in batch]

    assert len(claimed) == len(set(claimed)), (
        f"Duplicate claim detected — FOR UPDATE SKIP LOCKED failed. "
        f"Got {len(claimed)} claims but only {len(set(claimed))} unique IDs."
    )
    assert set(claimed).issubset(expected_ids), "Claim returned an unexpected ID — test bled into other rows."
    assert len(claimed) == len(expected_ids), (
        f"Expected all {len(expected_ids)} seeded jobs to be claimed, got {len(claimed)}."
    )


def test_claim_records_owner_and_lease(store: RemoteDBJobStore, seeded_jobs: list[str]) -> None:
    """A successful claim must persist ``claimed_by`` and ``lease_expires_at``.

    This is the read-back path the orphan-recovery loop relies on; if
    the UPDATE silently dropped these columns the lease would never
    expire and stuck workers would never be reclaimed. The columns
    aren't in the public TypedDict, so we query them directly.
    """
    row = store.claim_next_job("pod-solo", lease_seconds=42.0)
    assert row is not None
    assert row["status"] == "validating"

    with store.engine.connect() as conn:
        result = conn.execute(
            text("SELECT claimed_by, claimed_at, lease_expires_at FROM jobs WHERE optimization_id = :oid"),
            {"oid": row["optimization_id"]},
        ).fetchone()

    assert result is not None
    claimed_by, claimed_at, lease_expires_at = result
    assert claimed_by == "pod-solo"
    assert claimed_at is not None
    assert lease_expires_at is not None
    assert lease_expires_at > claimed_at


def test_a_progress_writer_never_waits_for_the_open_write_of_another_job(store: RemoteDBJobStore) -> None:
    """Progress writers for distinct jobs avoid parent-row lock serialization.

    A real ``record_progress`` of one job stops before each of its two commits: the event row
    and the latest metrics. While each one is open, a batch of writes of another job must finish.
    A shared lock (a parent row, a table or an advisory lock) makes them wait for the open write.
    The test had a 2-second limit on two parallel writers before; under xdist load that limit
    measured the machine, not the locks (SKY-831). A blocked writer waits until the open write
    ends, so the 60-second limit only stops the test, and a slow but free writer still passes.
    """
    prefix = f"progress-test-{uuid.uuid4().hex[:8]}"
    held, free = f"{prefix}-a", f"{prefix}-b"
    for oid in (held, free):
        store.create_job(oid)

    def write_events(optimization_id: str) -> None:
        """Write a fixed batch of progress events for a job."""
        for i in range(100):
            store.record_progress(optimization_id, "optimizer_progress", {"i": i})

    # One (reached, go) pair for each commit of the held record_progress: the event row, then the metrics.
    open_writes = [(threading.Event(), threading.Event()) for _ in range(2)]
    pending = list(open_writes)
    holder = threading.Thread(target=store.record_progress, args=(held, "optimizer_progress", {"i": -1}))

    def hold_open(session: Session) -> None:
        """Keep the held job's transaction open, with its writes sent, until the test lets it commit.

        Args:
            session: The session that commits.
        """
        if threading.current_thread() is not holder or not pending:
            return
        reached, go = pending.pop(0)
        # before_commit runs before the commit flush, so the flush sends the event row now.
        session.flush()
        reached.set()
        go.wait(60)

    pool = ThreadPoolExecutor(max_workers=1)
    event.listen(store._session_factory, "before_commit", hold_open)
    try:
        holder.start()
        for reached, go in open_writes:
            assert reached.wait(60), "the held record_progress did not reach its commit"
            pool.submit(write_events, free).result(timeout=60)
            go.set()
        holder.join(60)

        assert store.get_progress_count(free) == 200
        assert store.get_progress_count(held) == 1
    finally:
        for _, go in open_writes:
            go.set()
        if holder.ident is not None:
            holder.join(60)
        event.remove(store._session_factory, "before_commit", hold_open)
        pool.shutdown(wait=True)
        store.delete_jobs([held, free])


def test_replayed_keyed_progress_events_add_one_row_each(
    store: RemoteDBJobStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A replay adds no rows for repeated keys and keeps the order of the others (SKY-808).

    ``record_progress`` logs an insert error and goes on, so the test checks
    the insert result and the log: a unique-index error must not stand in for the skip.
    """
    optimization_id = f"progress-key-{uuid.uuid4().hex[:8]}"
    store.create_job(optimization_id)
    key = PROGRESS_EVENT_KEY
    now = datetime.now(UTC)
    try:
        inserted = [
            store._insert_progress_event(optimization_id, "candidate", {key: f"candidate:{index}"}, now)
            for index in (0, 1, 0, 1, 2)
        ]
        assert inserted == [True, True, False, False, True]
        with caplog.at_level(logging.WARNING, logger=remote_mod.__name__):
            store.record_progress(optimization_id, "candidate", {key: "candidate:1"})
            store.record_progress(optimization_id, "tick", {})
            store.record_progress(optimization_id, "tick", {})
        assert "Failed to insert progress event" not in caplog.text

        events = store.get_progress_events(optimization_id)
        assert [e["metrics"].get(key) for e in events] == ["candidate:0", "candidate:1", "candidate:2", None, None]
    finally:
        store.delete_jobs([optimization_id])


def test_record_progress_for_generation_replayed_keyed_event_adds_no_row(store: RemoteDBJobStore) -> None:
    """The generation-fenced write also adds one row per key and still refreshes the metrics."""
    optimization_id = f"progress-key-gen-{uuid.uuid4().hex[:8]}"
    store.create_job(optimization_id)
    store.update_job(optimization_id, status="running", execution_generation=1)
    try:
        for score in (0.5, 0.7):
            assert store.record_progress_for_generation(
                optimization_id,
                "step",
                {PROGRESS_EVENT_KEY: "step:3", "score": score},
                source_optimization_id=optimization_id,
                generation=1,
            )
        assert store.get_progress_count(optimization_id) == 1
        assert store.get_job(optimization_id)["latest_metrics"]["score"] == 0.7
    finally:
        store.delete_jobs([optimization_id])


def test_concurrent_progress_events_keep_each_others_metrics(store: RemoteDBJobStore, running_job: str) -> None:
    """Two writers of one run merge into the latest metrics and lose no key."""
    barrier = threading.Barrier(2)

    def publish(writer: str) -> None:
        """Publish 25 events, each with its own metric key.

        Args:
            writer: Prefix of the writer's keys.
        """
        barrier.wait(timeout=10)
        for index in range(25):
            assert store.record_progress_for_generation(
                running_job, "tick", {f"{writer}{index}": index}, source_optimization_id=running_job, generation=1
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(publish, ("a", "b")))

    expected = {f"{writer}{index}": index for writer in ("a", "b") for index in range(25)}
    assert store.get_job(running_job)["latest_metrics"] == expected


def test_progress_event_that_waited_for_the_lock_sees_the_new_generation(
    store: RemoteDBJobStore, running_job: str
) -> None:
    """An event that waits while another worker takes the run is refused and stores nothing."""
    with ThreadPoolExecutor(max_workers=1) as pool, store.engine.connect() as owner:
        owner.execute(text("UPDATE jobs SET execution_generation = 2 WHERE optimization_id = :id"), {"id": running_job})
        owner_pid = owner.execute(text("SELECT pg_backend_pid()")).scalar()
        published = pool.submit(
            store.record_progress_for_generation,
            running_job,
            "tick",
            {"score": 1},
            source_optimization_id=running_job,
            generation=1,
        )
        deadline = time.monotonic() + 10
        waiting = 0
        with store.engine.connect() as watcher:
            while not waiting and time.monotonic() < deadline:
                waiting = watcher.execute(
                    text("SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))"),
                    {"pid": owner_pid},
                ).scalar()
        owner.commit()
        assert waiting == 1
        assert published.result(timeout=10) is False

    assert store.get_progress_count(running_job) == 0
    assert store.get_job(running_job)["latest_metrics"] == {}


def test_over_long_progress_event_key_counts_as_no_key(store: RemoteDBJobStore) -> None:
    """An over-long key adds a row each time; the index predicate and the code agree on the limit."""
    optimization_id = f"progress-key-long-{uuid.uuid4().hex[:8]}"
    store.create_job(optimization_id)
    metrics = {PROGRESS_EVENT_KEY: "k" * (MAX_PROGRESS_EVENT_KEY_LENGTH + 1)}
    try:
        store.record_progress(optimization_id, "step", metrics)
        store.record_progress(optimization_id, "step", metrics)
        assert store.get_progress_count(optimization_id) == 2
    finally:
        store.delete_jobs([optimization_id])


def test_concurrent_copies_of_a_keyed_progress_event_add_one_row(store: RemoteDBJobStore) -> None:
    """Writers that reach the insert at the same moment still add one row."""
    optimization_id = f"progress-key-race-{uuid.uuid4().hex[:8]}"
    store.create_job(optimization_id)
    metrics = {PROGRESS_EVENT_KEY: "step:7", "score": 0.5}
    writers = 4
    barrier = threading.Barrier(writers)

    def hold_progress_insert(*args: object) -> None:
        """Hold each progress insert until every writer reaches its own insert.

        Args:
            *args: The ``before_cursor_execute`` arguments; the third one is the SQL text.
        """
        statement = str(args[2])
        if statement.lstrip().upper().startswith("INSERT INTO JOB_PROGRESS_EVENTS"):
            # A writer that waits on a lock before its insert breaks the barrier; the others go on.
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait(timeout=2)

    event.listen(store.engine, "before_cursor_execute", hold_progress_insert)
    try:
        with ThreadPoolExecutor(max_workers=writers) as pool:
            inserted = list(
                pool.map(
                    lambda _: store._insert_progress_event(optimization_id, "step", metrics, datetime.now(UTC)),
                    range(writers),
                )
            )
        assert sorted(inserted) == [False] * (writers - 1) + [True]
        assert store.get_progress_count(optimization_id) == 1
    finally:
        event.remove(store.engine, "before_cursor_execute", hold_progress_insert)
        store.delete_jobs([optimization_id])


def test_progress_event_key_index_exists_after_migration(store: RemoteDBJobStore) -> None:
    """The migration builds the unique partial index that the keyed insert targets."""
    with store.engine.connect() as conn:
        indexdef = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ux_job_progress_events_event_key'")
        ).scalar()
    assert indexdef is not None
    assert indexdef.startswith("CREATE UNIQUE INDEX")
    assert "jsonb_typeof" in indexdef


def test_progress_trim_keeps_structural_events_while_keyed_events_cover_the_excess(
    store: RemoteDBJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kept keyed non-structural rows cover the excess, so the trim does not delete the baseline (SKY-808)."""
    monkeypatch.setattr(store, "_max_progress_events", 3)
    monkeypatch.setattr(remote_mod, "PROGRESS_TRIM_SAMPLE_RATE", 1)
    optimization_id = f"progress-trim-{uuid.uuid4().hex[:8]}"
    store.create_job(optimization_id)
    try:
        store.record_progress(optimization_id, PROGRESS_BASELINE, {"score": 0.1})
        for i in range(3):
            store.record_progress(optimization_id, "step", {PROGRESS_EVENT_KEY: f"step:{i}"})
        events = store.get_progress_events(optimization_id)
        assert [e["event"] for e in events] == [PROGRESS_BASELINE, "step", "step", "step"]
    finally:
        store.delete_jobs([optimization_id])


def test_claim_orders_by_user_in_flight_then_age(store: RemoteDBJobStore) -> None:
    """Live-SQL check of the fairness ordering: fewest-in-flight user first.

    Exercises the correlated ``ORDER BY`` subquery + ``FOR UPDATE SKIP
    LOCKED`` combination on the real dialect. Alice's burst is older, but
    once her first job is in flight, Bob's younger job must claim next;
    Alice's second job follows. Runs after the drain test so no stray
    pending rows can interleave with the exact-order assertions.
    """
    prefix = f"fairness-test-{uuid.uuid4().hex[:8]}"
    ids = [f"{prefix}-a1", f"{prefix}-a2", f"{prefix}-b1"]
    for oid, username in zip(ids, (f"{prefix}-alice", f"{prefix}-alice", f"{prefix}-bob"), strict=True):
        store.create_job(oid, username=username)
        store.update_job(oid, payload={"ok": True})

    try:
        claimed = []
        for _ in range(3):
            row = store.claim_next_job("pod-fair", lease_seconds=60.0)
            assert row is not None
            claimed.append(row["optimization_id"])

        assert claimed == [f"{prefix}-a1", f"{prefix}-b1", f"{prefix}-a2"]
    finally:
        store.delete_jobs(ids)


@pytest.mark.parametrize(
    ("payload", "username"),
    [
        ({"username": "alice", "dataset": [1]}, "alice"),
        ({"username": ' \u05d0lice "q" '}, ' \u05d0lice "q" '),
        ({"username": ""}, ""),
        ({"username": None}, None),
        ({"username": 7}, 7),
        ({}, None),
        (["username"], None),
        ("username", None),
        (None, None),
    ],
)
def test_payload_username_comes_without_the_payload(store: RemoteDBJobStore, payload: Any, username: Any) -> None:
    """PostgreSQL returns the exact owner value of the payload, and the payload stays in the database.

    Args:
        store: Live PostgreSQL job store.
        payload: The stored payload.
        username: The value a full read finds under ``username``.
    """
    identifier = f"narrow-{uuid.uuid4().hex[:20]}"
    store.create_job(identifier)
    try:
        store.update_job(identifier, payload=payload, result={"large": "x"})

        job, found = store.get_job_and_payload_username(identifier)
        assert (found, job["payload"], job["result"]) == (username, None, {"large": "x"})
        job, found = store.get_job_and_payload_username(identifier, include_result=False)
        assert (found, job["payload"], job["result"]) == (username, None, None)
    finally:
        store.delete_job(identifier)
    with pytest.raises(KeyError):
        store.get_job_and_payload_username(identifier)


def test_list_rows_read_the_repository_target_from_jsonb(store: RemoteDBJobStore) -> None:
    """The sidebar list reads ``payload.target.repo`` with JSONB path operators on Postgres.

    SQLite tests cover the same query with ``json_extract``. Here a missing key, a
    ``target: null``, a JSON ``null`` payload and a run with no payload update each read as no repo.

    Args:
        store: The live store.
    """
    username = f"repo-list-{uuid.uuid4().hex[:8]}"
    payloads: dict[str, Any] = {
        "hosted": {"target": {"kind": "repo", "repo": {"provider": "github", "repository": "acme/ranker"}}},
        "folder": {
            "target": {
                "kind": "repo",
                "repo": {"provider": "local", "repository": "local/ranker", "path": "/Users/me/ranker"},
            }
        },
        "other": {"target": {"kind": "other"}},
        "no_repo": {"target": {"kind": "repo"}},
        "null_target": {"target": None},
        "no_target": {"rows": [1]},
        "null_payload": None,
    }
    ids = {name: f"{username}-{name}" for name in [*payloads, "untouched"]}
    for name, oid in ids.items():
        store.create_job(oid, username=username)
        if name in payloads:
            store.update_job(oid, payload=payloads[name])
    try:
        rows = {row["optimization_id"]: row for row in store.list_jobs(username=username)}

        assert set(rows) == set(ids.values())
        assert all(row["payload"] is None for row in rows.values())
        assert rows[ids["hosted"]]["repo"] == {"provider": "github", "repository": "acme/ranker", "path": None}
        assert rows[ids["folder"]]["repo"] == {
            "provider": "local",
            "repository": "local/ranker",
            "path": "/Users/me/ranker",
        }
        assert rows[ids["no_repo"]]["repo"] == {"provider": None, "repository": None, "path": None}
        for name in ("other", "null_target", "no_target", "null_payload", "untouched"):
            assert rows[ids[name]]["repo"] is None, name
    finally:
        store.delete_jobs(list(ids.values()))


_ODD_JSON: tuple[str | None, ...] = (
    None,
    "null",
    "[]",
    "5",
    "true",
    '"text"',
    "{}",
    '{"target": null}',
    '{"target": [{"kind": "repo"}]}',
    '{"target": "repo"}',
    '{"target": {"kind": "repo"}}',
    '{"target": {"kind": "repo", "repo": null}}',
    '{"target": {"kind": "repo", "repo": ["provider"]}}',
    '{"target": {"kind": "repo", "repo": {"provider": 7, "repository": {"a": [1, 2]}, "path": true}}}',
    '{"target": {"kind": "repo", "repo": {"provider": "github", "repository": "שלום/é", "path": ""}}}',
    '{"target": {"kind": "repo", "repo": {"provider": "github", "draft_files": {"a.py": "x"}}}}',
    '{"target": {"kind": "text", "repo": {"provider": "github"}}}',
    '{"baseline_score": "0.5", "best_score": 0.10, "direction": "minimize", "runtime_seconds": 1e3}',
    '{"baseline_score": true, "best_score": null, "direction": {"a": 1}, "runtime_seconds": [1, "x"]}',
    '{"baseline_test_metric": 12345678901234567890, "optimized_test_metric": "é", "direction": 3}',
)


@pytest.fixture
def odd_jobs(store: RemoteDBJobStore) -> Iterator[str]:
    """Seed one run for each odd JSON value, in both blobs, shared with one member.

    Args:
        store: The live store.

    Yields:
        The owner's username; the member is ``<owner>-member``.
    """
    username = f"odd-{uuid.uuid4().hex[:8]}"
    ids = [f"{username}-{index}" for index in range(len(_ODD_JSON))]
    with store.engine.begin() as conn:
        for index, (oid, document) in enumerate(zip(ids, _ODD_JSON, strict=True)):
            conn.execute(
                text(
                    "INSERT INTO jobs (optimization_id, status, username, created_at, latest_metrics,"
                    " payload_overview, payload, result) VALUES (:oid, :status, :username,"
                    " now() - make_interval(mins => :age), '{}', '{}', CAST(:doc AS jsonb), CAST(:doc AS jsonb))"
                ),
                {
                    "oid": oid,
                    "status": "failed" if index % 3 else "success",
                    "username": username,
                    "age": index * 7 % len(ids),
                    "doc": document,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO optimization_share_grants (optimization_id, grantee_username, role, created_by,"
                    " created_at) VALUES (:oid, :member, 'viewer', :username, now())"
                ),
                {"oid": oid, "member": f"{username}-member", "username": username},
            )
    try:
        yield username
    finally:
        store.delete_jobs(ids)


@pytest.mark.parametrize(("limit", "offset"), [(100, 0), (6, 0), (6, 4), (0, 0), (5, 100)])
@pytest.mark.parametrize("status", [None, "failed"])
def test_list_pages_give_the_same_values_as_json_paths(
    store: RemoteDBJobStore, odd_jobs: str, status: str | None, limit: int, offset: int
) -> None:
    """Each list gives, for odd JSON too, the rows, order and values of plain ``#>>`` paths.

    Args:
        store: The live store.
        odd_jobs: Owner of the seeded runs.
        status: Status filter.
        limit: Page size.
        offset: Rows to skip.
    """
    result_keys = remote_mod._RESULT_SUMMARY_KEYS
    repo_paths = ("kind", "repo,provider", "repo,repository", "repo,path")
    result_sql = ", ".join(f"result #>> '{{{key}}}'" for key in result_keys)
    repo_sql = ", ".join(f"payload #>> '{{target,{path}}}'" for path in repo_paths)
    with store.engine.connect() as conn:
        plain = conn.execute(
            text(
                f"SELECT optimization_id, result IS NULL, {result_sql}, {repo_sql} FROM jobs WHERE username = :username"
                " AND (CAST(:status AS text) IS NULL OR status = :status)"
                " ORDER BY created_at DESC LIMIT :limit OFFSET :offset"
            ),
            {"username": odd_jobs, "status": status, "limit": limit, "offset": offset},
        ).all()
    split = 2 + len(result_keys)
    expected = [
        (row[0], remote_mod._assemble_result_summary(row[1:split]), remote_mod._assemble_repo_target(row[split:]))
        for row in plain
    ]
    page: dict[str, Any] = {"limit": limit, "offset": offset}

    def read(rows: list[Any]) -> list[tuple[Any, ...]]:
        """Reduce list rows to the compared fields.

        Args:
            rows: Rows of one list method.

        Returns:
            The id, the result scalars and the repository of each row.
        """
        return [(row["optimization_id"], row["result"], row["repo"]) for row in rows]

    assert read(store.list_jobs(username=odd_jobs, status=status, **page)) == expected
    assert read(store.list_jobs_visible_to(f"{odd_jobs}-member", status=status, **page)) == expected
    if status is None:
        assert read(store.list_jobs_shared_with(f"{odd_jobs}-member", **page)) == expected
    if offset == 0:
        scanned = store.scan_jobs_for_analytics(username=odd_jobs, status=status, limit=limit)
        assert [(row["optimization_id"], row["result"]) for row in scanned] == [row[:2] for row in expected]


@pytest.mark.parametrize("index_plan", [True, False])
def test_a_list_page_reads_each_json_blob_once_and_only_for_its_own_rows(
    store: RemoteDBJobStore, index_plan: bool
) -> None:
    """A page of 1 from 4 runs reads at most one payload and one result, with or without a sort.

    A read of the same blob for each JSON path, or for each matching run before the sort, fails here.

    Args:
        store: The live store.
        index_plan: Whether PostgreSQL may use an index for the order.
    """
    username = f"once-{uuid.uuid4().hex[:8]}"
    ids = [f"{username}-{index}" for index in range(4)]
    blob_bytes = 400_000
    blob_pages = blob_bytes // 8192
    for oid in ids:
        store.create_job(oid, username=username)
        noise = random.randbytes(blob_bytes // 2).hex()
        store.update_job(
            oid,
            payload={"target": {"kind": "repo", "repo": {"provider": "github"}}, "cases": noise},
            result={"best_score": 1, "versions": noise},
        )
    captured: list[tuple[str, Any]] = []

    def capture(connection, cursor, statement, parameters, context, executemany) -> None:
        """Record each statement on the ``jobs`` table.

        Args:
            connection: The connection.
            cursor: The DB-API cursor.
            statement: The SQL text.
            parameters: The statement parameters.
            context: The execution context.
            executemany: Whether the call is an executemany.
        """
        if "FROM jobs" in statement:
            captured.append((statement, parameters))

    def pages_read(*, with_result: bool = True, with_repo: bool = True) -> int:
        """List one run and count the pages that its statement reads.

        Args:
            with_result: Whether the list reads the result scores.
            with_repo: Whether the list reads the repository.

        Returns:
            The shared buffers of the list statement.
        """
        captured.clear()
        rows = store.list_jobs(
            username=username, limit=1, with_counts=False, with_result=with_result, with_repo=with_repo
        )
        assert len(rows) == 1
        [(statement, parameters)] = captured
        with store.engine.connect() as conn:
            if not index_plan:
                conn.exec_driver_sql("SET LOCAL enable_indexscan = off")
            # The first run on a new connection also reads about 40 catalog pages, and the pool can give one here.
            conn.exec_driver_sql(statement, parameters).all()
            [[[plan]]] = conn.exec_driver_sql(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}", parameters).all()
            return plan["Plan"]["Shared Hit Blocks"] + plan["Plan"]["Shared Read Blocks"]

    event.listen(store.engine, "before_cursor_execute", capture)
    try:
        assert pages_read(with_result=False, with_repo=False) < blob_pages
        assert blob_pages <= pages_read(with_result=False) < 2 * blob_pages
        assert blob_pages <= pages_read(with_repo=False) < 2 * blob_pages
        assert pages_read() < 3 * blob_pages
    finally:
        event.remove(store.engine, "before_cursor_execute", capture)
        store.delete_jobs(ids)


def test_recover_orphaned_jobs_finds_judge_sessions_without_the_payload() -> None:
    """The sweep on JSONB skips only the judge sessions and loads no payload.

    The sweep ends every orphan that it finds, so this test uses its own database.
    """
    with own_database(TEST_DB_URL or "", "orphan_sweep") as url:
        migrate_test_db(url)
        own_store = _open_store(url)
        try:
            check_orphan_sweep_payload_shapes(own_store)
        finally:
            own_store.engine.dispose()


@pytest.fixture
def trial_job(store: RemoteDBJobStore) -> Iterator[str]:
    """Create one job for trial rows and delete it, with its rows, after the test.

    Args:
        store: The live store.

    Yields:
        The job id.
    """
    job_id = f"trials-test-{uuid.uuid4().hex[:8]}"
    store.create_job(job_id)
    try:
        yield job_id
    finally:
        store.delete_jobs([job_id])


async def _keys(keys: list[str]) -> AsyncIterator[str]:
    """Yield the trial keys in order.

    Args:
        keys: The trial keys.

    Yields:
        The next key.
    """
    for key in keys:
        yield key


def _trial_work(ran: list[str]) -> BoxWork[str, str]:
    """Build box work that makes in-memory boxes and records each trial that runs.

    Args:
        ran: The list that gets each trial key that runs.

    Returns:
        The box work.
    """

    async def run(env: SandboxEnvironment, key: str) -> str:
        """Record the trial and return its result.

        Args:
            env: The box.
            key: The trial key.

        Returns:
            The result.
        """
        ran.append(key)
        return f"result-{key}"

    return BoxWork(
        create=lambda _key: InMemorySandbox(SandboxSpec(lifetime_seconds=60, resources=ResourceRequest(cpus=1))),
        run=run,
    )


async def _ignore(outcome: BoxOutcome[str, str]) -> None:
    """Drop the outcome.

    Args:
        outcome: The outcome of one box.
    """


def test_restart_runs_only_the_trials_that_are_not_done(store: RemoteDBJobStore, trial_job: str) -> None:
    """Register 6 trials, finish 3, then resume: the second run starts only the other 3."""
    keys = [f"trial-{i}" for i in range(6)]
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [(key, "fp-1") for key in keys])
    binding: DurableTrials[str, str] = DurableTrials(
        trials, trial_job, "worker-a", fingerprint=lambda _key: "fp-1", result_ref=lambda result: {"ref": result}
    )
    first: list[str] = []
    # The first run stops after 3 trials, as a worker crash would.
    asyncio.run(SandboxPool({"fake": 2}).run(_keys(keys[:3]), _trial_work(first), _ignore, key=str, trials=binding))
    trials.register_trials(trial_job, [(key, "fp-1") for key in keys])
    second: list[str] = []
    asyncio.run(SandboxPool({"fake": 2}).run(_keys(keys), _trial_work(second), _ignore, key=str, trials=binding))

    assert sorted(first) == keys[:3]
    assert sorted(second) == keys[3:]
    rows = trials.list_trials(trial_job)
    assert [(row["status"], row["attempt"]) for row in rows] == [(TrialStatus.SUCCEEDED.value, 1)] * 6
    assert rows[0]["result_ref"] == {"ref": "result-trial-0"}
    assert rows[0]["claimed_by"] == "worker-a"


def test_two_workers_claim_each_trial_exactly_once(store: RemoteDBJobStore, trial_job: str) -> None:
    """Let ten workers claim 30 trials in random orders: each trial gets exactly one claim."""
    keys = [f"trial-{i:02d}" for i in range(30)]
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [(key, "fp") for key in keys])

    def claim_all(worker: int) -> list[str]:
        """Try to claim every trial in a random order.

        Args:
            worker: The worker number.

        Returns:
            The keys that this worker claimed.
        """
        order = random.Random(worker).sample(keys, len(keys))
        return [key for key in order if trials.claim_trial(trial_job, key, "fp", f"worker-{worker}") is not None]

    with ThreadPoolExecutor(max_workers=10) as pool:
        claimed = [key for keys_of_worker in pool.map(claim_all, range(10)) for key in keys_of_worker]

    assert sorted(claimed) == keys
    assert {row["status"] for row in trials.list_trials(trial_job)} == {TrialStatus.RUNNING.value}


def test_fingerprint_mismatch_fails_loud(store: RemoteDBJobStore, trial_job: str) -> None:
    """Raise on register and on claim when a trial's config changes, and save no new rows."""
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [("trial-0", "fp-old")])

    with pytest.raises(TrialFingerprintError):
        trials.register_trials(trial_job, [("trial-0", "fp-new"), ("trial-1", "fp-new")])
    with pytest.raises(TrialFingerprintError):
        trials.claim_trial(trial_job, "trial-0", "fp-new", "worker-a")
    with pytest.raises(LookupError):
        trials.claim_trial(trial_job, "trial-9", "fp-new", "worker-a")

    rows = trials.list_trials(trial_job)
    assert [(row["trial_key"], row["status"], row["attempt"]) for row in rows] == [("trial-0", "pending", 0)]


def test_retryable_failed_trial_is_claimed_again_with_the_next_attempt(store: RemoteDBJobStore, trial_job: str) -> None:
    """Claim a retryable_failed row again with attempt 2, and never claim a failed or succeeded row."""
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [("retry", "fp"), ("failed", "fp"), ("done", "fp")])
    for key in ("retry", "failed", "done"):
        assert trials.claim_trial(trial_job, key, "fp", "worker-a").attempt == 1
    assert trials.finish_trial(trial_job, "retry", 1, TrialStatus.RETRYABLE_FAILED, error="flake")
    assert trials.finish_trial(trial_job, "failed", 1, TrialStatus.FAILED, error="broken")
    assert trials.finish_trial(trial_job, "done", 1, TrialStatus.SUCCEEDED, result_ref={"ref": "r"})
    # A late write from an old attempt must not change the row.
    assert not trials.finish_trial(trial_job, "done", 1, TrialStatus.FAILED, error="late")

    assert trials.claim_trial(trial_job, "retry", "fp", "worker-b").attempt == 2
    assert trials.claim_trial(trial_job, "failed", "fp", "worker-b") is None
    assert trials.claim_trial(trial_job, "done", "fp", "worker-b") is None
    rows = {row["trial_key"]: row for row in trials.list_trials(trial_job)}
    assert rows["done"]["status"] == "succeeded"
    assert rows["done"]["result_ref"] == {"ref": "r"}
    assert rows["failed"]["error"] == "broken"


def test_deleting_the_job_deletes_its_trial_rows(store: RemoteDBJobStore) -> None:
    """Delete the trial rows with their job."""
    job_id = f"trials-test-{uuid.uuid4().hex[:8]}"
    store.create_job(job_id)
    store.sandbox_trials.register_trials(job_id, [("trial-0", "fp")])
    store.delete_jobs([job_id])
    assert store.sandbox_trials.list_trials(job_id) == []


def test_cancel_mid_trial_returns_it_and_resume_runs_exactly_it(store: RemoteDBJobStore, trial_job: str) -> None:
    """Cancel a run while one trial runs: the row goes back to the queue and the resume runs only it."""
    keys = ["t0", "t1", "t2"]
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [(key, "fp") for key in keys])
    binding: DurableTrials[str, str] = DurableTrials(trials, trial_job, "worker-a", fingerprint=lambda _key: "fp")
    done: list[str] = []

    async def cancel_mid_trial() -> None:
        """Start the run, then cancel it once t0 and t2 are done and t1 runs."""
        t1_runs = asyncio.Event()
        others_done = asyncio.Event()

        async def hang_on_t1(env: SandboxEnvironment, key: str) -> str:
            """Return the result, and wait for ever on ``t1``.

            Args:
                env: The box.
                key: The trial key.

            Returns:
                The result.
            """
            if key == "t1":
                t1_runs.set()
                await asyncio.Event().wait()
            return f"result-{key}"

        async def record(outcome: BoxOutcome[str, str]) -> None:
            """Record a finished trial, and say when both other trials are done.

            Args:
                outcome: The outcome of one box.
            """
            done.append(outcome.candidate)
            if len(done) == 2:
                others_done.set()

        work = BoxWork(
            create=lambda _key: InMemorySandbox(SandboxSpec(lifetime_seconds=60, resources=ResourceRequest(cpus=1))),
            run=hang_on_t1,
        )
        run = asyncio.create_task(SandboxPool({"fake": 3}).run(_keys(keys), work, record, key=str, trials=binding))
        async with asyncio.timeout(10):
            await t1_runs.wait()
            await others_done.wait()
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run

    asyncio.run(cancel_mid_trial())
    assert sorted(done) == ["t0", "t2"]
    rows = {row["trial_key"]: row for row in trials.list_trials(trial_job)}
    assert (rows["t1"]["status"], rows["t1"]["attempt"], rows["t1"]["interrupted"]) == ("retryable_failed", 1, 1)

    second: list[str] = []
    asyncio.run(SandboxPool({"fake": 3}).run(_keys(keys), _trial_work(second), _ignore, key=str, trials=binding))
    assert second == ["t1"]
    rows = {row["trial_key"]: row for row in trials.list_trials(trial_job)}
    assert {key: (row["status"], row["attempt"]) for key, row in rows.items()} == {
        "t0": ("succeeded", 1),
        "t1": ("succeeded", 2),
        "t2": ("succeeded", 1),
    }


def _fund_checkpoint(store: RemoteDBJobStore, job_id: str, monkeypatch: pytest.MonkeyPatch) -> BudgetService:
    """Attach a funded budget and a real checkpoint to a job, so a resume admits it.

    Args:
        store: The live store.
        job_id: The job to make recoverable.
        monkeypatch: Binds the current sandbox profile.

    Returns:
        The budget service for the resume.
    """
    monkeypatch.setattr(remote_mod.settings, "vercel_sandbox_max_lifetime_seconds", 60.0)
    username = f"trials-owner-{uuid.uuid4().hex[:8]}"
    with Session(store.engine) as session:
        session.add(
            BillingCustomerModel(
                username=username, stripe_customer_id=f"local-{username}", balance_cents=50, grant_remaining=0
            )
        )
        session.commit()
    service = BudgetService(engine=store.engine)
    budget = service.create(username, 20, idempotency_key=job_id)
    service.attach_to_job(budget.id, username, job_id, expected_revision=budget.revision)
    payload = {
        "optimizer_name": "GEPA",
        "strategy": {"mode": "single", "engine": "gepa"},
        "dataset": [{"x": "sample"}],
        "execution_runtime": "vercel",
        "execution_budget_id": budget.id,
        "execution_budget_generation": 0,
    }
    store.update_job(
        job_id, username=username, payload=payload, execution_budget_id=budget.id, execution_budget_generation=0
    )
    state = GEPAState({"predict": "seed"}, ValsetEvaluation({0: "answer"}, {0: 0.5}))
    state.i = 3
    state.total_num_evals = 12
    data = pickle.dumps(state.__dict__)
    manifest = checkpoint_manifest(data, payload, store.get_job(job_id)["code_version"])
    store.save_gepa_checkpoint(job_id, data, 3, manifest=manifest)
    return service


def test_resume_claims_a_trial_that_a_crash_left_running(
    store: RemoteDBJobStore, trial_job: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reset a row that a hard crash left running, so the resume runs exactly that trial again."""
    keys = ["t0", "t1", "t2"]
    trials = store.sandbox_trials
    trials.register_trials(trial_job, [(key, "fp") for key in keys])
    for key in keys:
        assert trials.claim_trial(trial_job, key, "fp", "worker-old").attempt == 1
    assert trials.finish_trial(trial_job, "t0", 1, TrialStatus.SUCCEEDED)
    assert trials.finish_trial(trial_job, "t2", 1, TrialStatus.SUCCEEDED)
    # The worker dies here: t1 stays running and no cancel handler writes it back.
    service = _fund_checkpoint(store, trial_job, monkeypatch)
    store.update_job(trial_job, status="failed")

    assert store.requeue_for_resume(trial_job, budget_service=service) is not None
    rows = {row["trial_key"]: row for row in trials.list_trials(trial_job)}
    assert (rows["t1"]["status"], rows["t1"]["attempt"], rows["t1"]["interrupted"]) == ("retryable_failed", 1, 1)
    assert rows["t0"]["status"] == rows["t2"]["status"] == "succeeded"
    # A late write of the old attempt cannot land after the reset.
    assert not trials.finish_trial(trial_job, "t1", 1, TrialStatus.SUCCEEDED)

    binding: DurableTrials[str, str] = DurableTrials(trials, trial_job, "worker-new", fingerprint=lambda _key: "fp")
    ran: list[str] = []
    asyncio.run(SandboxPool({"fake": 3}).run(_keys(keys), _trial_work(ran), _ignore, key=str, trials=binding))
    assert ran == ["t1"]
    row = {row["trial_key"]: row for row in trials.list_trials(trial_job)}["t1"]
    assert (row["status"], row["attempt"], row["claimed_by"]) == ("succeeded", 2, "worker-new")


# What an untrusted program can print: normal text, a NUL, half a character and a whole character in two halves.
_DIRTY_TEXT = "שלום 😀\x00 \ud83d end \ud83d\ude00"
_CLEAN_TEXT = "שלום 😀 ? end 😀"


@pytest.fixture
def running_job(store: RemoteDBJobStore) -> Iterator[str]:
    """Yield a running job at generation 1.

    Args:
        store: The live store.

    Yields:
        The job id.
    """
    job_id = str(uuid.uuid4())
    store.create_job(job_id)
    store.update_job(job_id, status="running", execution_generation=1)
    try:
        yield job_id
    finally:
        store.delete_jobs([job_id])


@pytest.mark.parametrize("compare_and_set", [True, False])
def test_a_result_with_text_that_postgres_refuses_is_stored(
    store: RemoteDBJobStore, running_job: str, compare_and_set: bool
) -> None:
    """A NUL or half a character in the metric's feedback does not cost the user the finished run's result."""
    fields: dict[str, Any] = {
        "status": "success",
        "message": _DIRTY_TEXT,
        "completed_at": datetime.now(UTC).isoformat(),
        "result": {"best_feedback": _DIRTY_TEXT, "best_score": 0.5, "cases": [{"תשובה": "😀"}]},
    }
    if compare_and_set:
        assert store.update_job_if_status(running_job, ("running",), expected_generation=1, **fields)
    else:
        store.update_job(running_job, **fields)

    job = store.get_job(running_job)
    assert (job["status"], job["message"]) == ("success", _CLEAN_TEXT)
    assert job["result"] == {"best_feedback": _CLEAN_TEXT, "best_score": 0.5, "cases": [{"תשובה": "😀"}]}


@pytest.mark.parametrize("field", ["message", "logger", "candidate", "fields"])
def test_one_dirty_log_line_does_not_lose_its_batch(store: RemoteDBJobStore, running_job: str, field: str) -> None:
    """A line whose text PostgreSQL refuses is stored clean, and its neighbours stay as they are."""
    dirty: dict[str, Any] = {"message": "middle", field: {"k": _DIRTY_TEXT} if field == "fields" else _DIRTY_TEXT}
    store.append_logs(running_job, [{"message": "before שלום 😀"}, dirty, {"message": "after"}])

    logs = store.get_logs(running_job)
    middle = _CLEAN_TEXT if field == "message" else "middle"
    assert [entry["message"] for entry in logs] == ["before שלום 😀", middle, "after"]
    if field != "message":
        assert dict(logs[1])[field] == ({"k": _CLEAN_TEXT} if field == "fields" else _CLEAN_TEXT)


@pytest.mark.parametrize("fenced", [True, False])
def test_progress_with_text_that_postgres_refuses_is_stored(
    store: RemoteDBJobStore, running_job: str, fenced: bool
) -> None:
    """A scored candidate's event reaches the run page also when its feedback holds a NUL or half a character."""
    metrics = {"score": 0.5, "feedback": _DIRTY_TEXT}
    if fenced:
        assert store.record_progress_for_generation(
            running_job, "step", metrics, source_optimization_id=running_job, generation=1
        )
    else:
        store.record_progress(running_job, "step", metrics)

    [stored] = store.get_progress_events(running_job)
    assert stored["metrics"]["feedback"] == _CLEAN_TEXT
    assert store.get_job(running_job)["latest_metrics"]["feedback"] == _CLEAN_TEXT


def test_resumable_check_leaves_the_payload_and_the_state_in_the_database(
    store: RemoteDBJobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL hashes the payload and the state, and a payload loads one time for each content.

    Args:
        store: Live PostgreSQL job store.
        monkeypatch: Pytest fixture that isolates the memo of configuration hashes.
    """
    monkeypatch.setattr(remote_mod, "_CONFIGURATION_HASHES", {})
    identifier = f"resumable-{uuid.uuid4().hex[:20]}"
    payload: dict[str, Any] = {
        "username": "alice",
        "strategy": {"mode": "single", "engine": "gepa"},
        # Unicode, key order and number forms that JSONB may store in another way.
        "dataset": [{"z": "\u05e9\u05dc\u05d5\u05dd \U0001f600 \\n", "a": 1.50, "n": None, "big": 1e20, "small": 1e-7}],
    }
    state = GEPAState({"predict": "seed"}, ValsetEvaluation({0: "answer"}, {0: 0.5}))
    data = pickle.dumps(state.__dict__)
    store.create_job(identifier)
    try:
        store.update_job(identifier, payload=payload, execution_budget_id="b")
        job = store.get_job(identifier)
        manifest = checkpoint_manifest(data, job["payload"] or {}, job["code_version"])
        store.save_gepa_checkpoint(identifier, data, 1, manifest=manifest)
        sent: list[str] = []

        def record(_c: Any, _cur: Any, sql: str, *_rest: Any) -> None:
            """Record one statement.

            Args:
                sql: The statement about to run.
            """
            sent.append(sql)

        event.listen(store.engine, "before_cursor_execute", record)
        try:
            assert store.resumable_state_ids([identifier]) == {identifier}
            assert len(sent) == 2
            sent.clear()
            assert store.resumable_state_ids([identifier]) == {identifier}
            assert len(sent) == 1
            assert "jobs.payload AS jobs_payload" not in sent[0]
            assert "gepa_checkpoints.data AS" not in sent[0]
        finally:
            event.remove(store.engine, "before_cursor_execute", record)

        # A new funding generation is not part of the task; a new task is.
        store.update_job(identifier, payload={**payload, "execution_budget_generation": 1})
        assert store.has_compatible_gepa_checkpoint(identifier) is True
        store.update_job(identifier, payload={**payload, "dataset": []})
        assert store.has_compatible_gepa_checkpoint(identifier) is False
        store.update_job(identifier, payload=payload)
        assert store.has_compatible_gepa_checkpoint(identifier) is True

        store.save_gepa_checkpoint(identifier, b"damaged", 1, manifest=manifest)
        assert store.has_compatible_gepa_checkpoint(identifier) is False
        store.save_gepa_checkpoint(identifier, data, 1, manifest=manifest)
        assert store.has_compatible_gepa_checkpoint(identifier) is True

        monkeypatch.setattr(remote_mod, "_CONFIGURATION_HASHES_MAX", 1)
        remote_mod._CONFIGURATION_HASHES.clear()
        remote_mod._CONFIGURATION_HASHES["other"] = "x"
        assert store.has_compatible_gepa_checkpoint(identifier) is True
        assert "other" not in remote_mod._CONFIGURATION_HASHES
    finally:
        store.delete_job(identifier)
