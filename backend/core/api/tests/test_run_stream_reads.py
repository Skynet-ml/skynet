"""Tests of the run page streams on a real store: what each poll reads, and that no row is lost.

Each test runs on SQLite. It also runs on PostgreSQL when CI provides a
disposable database through ``APP_BUDGET_TEST_DB_URL``, because only there a
lower row id can commit after a higher one that the stream already sent.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, create_engine, event, insert, text

from ...storage.models import LogEntryModel
from ...storage.remote import RemoteDBJobStore
from ...storage.tests.test_remote_jobstore import SQLiteJobStore
from ..routers.optimizations import _local, log_stream
from .test_run_sync_postgres import TEST_DB_URL, _SchemaJobStore

_ON_POSTGRES = bool(TEST_DB_URL and TEST_DB_URL.startswith("postgresql"))
_needs_postgres = pytest.mark.skipif(
    not _ON_POSTGRES, reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database."
)


@pytest.fixture
def postgres_store() -> Iterator[RemoteDBJobStore]:
    """Yield a job store in a fresh PostgreSQL schema, dropped after the test."""
    assert TEST_DB_URL is not None
    schema = f"run_stream_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, pool_size=30, connect_args={"options": f"-csearch_path={schema}"})
    try:
        yield _SchemaJobStore(engine)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=_needs_postgres)])
def store(request: pytest.FixtureRequest) -> RemoteDBJobStore:
    """Return a real job store on each supported database."""
    return SQLiteJobStore() if request.param == "sqlite" else request.getfixturevalue("postgres_store")


@pytest.fixture
def on_sleep(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    """Replace the wait between polls by the next queued action."""
    actions: list[Callable[[], None]] = []

    async def sleep(_seconds: float) -> None:
        """Run one action instead of waiting."""
        actions.pop(0)()

    monkeypatch.setattr(log_stream.asyncio, "sleep", sleep)
    return actions


def _write(connection: Connection, ids: list[int]) -> None:
    """Insert log rows with these ids for the run."""
    connection.execute(
        insert(LogEntryModel),
        [
            {
                "id": i,
                "optimization_id": "run",
                "timestamp": datetime.now(UTC),
                "level": "INFO",
                "logger": "l",
                "message": f"m{i}",
            }
            for i in ids
        ],
    )


def _add(store: RemoteDBJobStore, *ids: int) -> None:
    """Commit log rows with these ids for the run."""
    with store.engine.begin() as connection:
        _write(connection, list(ids))


def _finish(store: RemoteDBJobStore) -> None:
    """Mark the run as successful."""
    store.update_job("run", status="success")


def _record_reads(store: RemoteDBJobStore) -> list[str]:
    """Return a list that collects each statement the store sends from now on."""
    statements: list[str] = []
    event.listen(store.engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: statements.append(sql))
    return statements


async def _log_ids(store: RemoteDBJobStore, after_id: int | None = None) -> list[int]:
    """Run the log stream to its ``done`` event and return the sent row ids in order."""
    events = [item async for item in log_stream.stream_job_logs(store, "run", after_id)]
    assert events[-1] == {"event": "done", "data": {"status": "success"}}
    return [row["id"] for item in events[:-1] for row in item["data"]["entries"]]


async def test_idle_log_poll_reads_no_row_back(
    store: RemoteDBJobStore, on_sleep: list[Callable[[], None]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poll with nothing new gets no log row from the database."""
    store.create_job("run")
    store.update_job("run", status="running")
    _add(store, *range(1, 401))
    rows_read: list[int] = []
    get_logs = store.get_logs

    def counted(*args: Any, **kwargs: Any) -> Any:
        """Record how many rows one read returns."""
        rows = get_logs(*args, **kwargs)
        rows_read.append(len(rows))
        return rows

    monkeypatch.setattr(store, "get_logs", counted)
    on_sleep.extend([lambda: None, lambda: _finish(store)])

    assert await _log_ids(store) == list(range(1, 401))
    assert rows_read == [400, 0, 0]


async def test_late_rows_after_an_idle_poll_and_a_full_batch(
    store: RemoteDBJobStore, on_sleep: list[Callable[[], None]]
) -> None:
    """Rows below the cursor still arrive once, after an idle poll and after a full batch."""
    store.create_job("run")
    store.update_job("run", status="running")
    first = [i for i in range(1, log_stream.LOG_STREAM_BATCH + 3) if i not in (300, 450)]
    assert len(first) == log_stream.LOG_STREAM_BATCH
    _add(store, *first)
    on_sleep.extend([lambda: _add(store, 450), lambda: None, lambda: _add(store, 300), lambda: _finish(store)])

    assert await _log_ids(store) == [*first, 450, 300]


async def test_reconnect_gets_only_rows_past_its_cursor(
    store: RemoteDBJobStore, on_sleep: list[Callable[[], None]]
) -> None:
    """A stream opened with ``after_id`` never sends a row at or below it."""
    store.create_job("run")
    store.update_job("run", status="running")
    _add(store, *(i for i in range(1, 21) if i not in (5, 15)))
    on_sleep.extend([lambda: _add(store, 5, 15), lambda: _finish(store)])

    assert await _log_ids(store, after_id=10) == [11, 12, 13, 14, 16, 17, 18, 19, 20, 15]


@_needs_postgres
@pytest.mark.parametrize("seed", range(4))
async def test_transactions_that_commit_out_of_order_lose_and_repeat_no_row(
    postgres_store: RemoteDBJobStore, on_sleep: list[Callable[[], None]], seed: int
) -> None:
    """Open transactions that commit in a shuffled order inside the look-back all arrive once."""
    store = postgres_store
    store.create_job("run")
    store.update_job("run", status="running")
    ids = list(range(1, log_stream.LOG_STREAM_LOOKBACK_IDS + 1))
    rnd = random.Random(seed)
    rnd.shuffle(ids)
    batches = [sorted(ids[start : start + 15]) for start in range(0, len(ids), 15)]
    connections = []
    for batch in batches:
        connection = store.engine.connect()
        _write(connection, batch)
        connections.append(connection)

    def commit(connection: Connection) -> None:
        """Make one writer's rows visible."""
        connection.commit()
        connection.close()

    on_sleep.extend([lambda c=connection: commit(c) for connection in connections])
    on_sleep.append(lambda: _finish(store))

    assert await _log_ids(store) == [i for batch in batches for i in batch]


async def test_job_stream_reads_status_and_counts_in_one_statement(store: RemoteDBJobStore) -> None:
    """One tick sends one statement, and counts only this run's rows."""
    for run in ("run", "other"):
        store.create_job(run)
        store.record_progress(run, "step", {"n": 1})
    store.record_progress("run", "step", {"n": 2})
    _add(store, 1, 2, 3)
    _finish(store)
    statements = _record_reads(store)

    tick, done = [item async for item in _local.stream_job_updates(store, "run")]

    assert done["event"] == "done"
    assert (tick["data"]["log_count"], tick["data"]["progress_count"]) == (3, 2)
    assert len(statements) == 1


async def test_job_stream_ends_with_error_for_a_deleted_run(store: RemoteDBJobStore) -> None:
    """A run without a row ends the stream with one error event."""
    events = [item async for item in _local.stream_job_updates(store, "gone")]

    assert events == [{"event": "error", "data": {"error": "Optimization not found"}}]
