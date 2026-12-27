"""Tests for the write of a dataset's bytes: one upsert that never reads the old file.

Each test runs on SQLite, as the Mac app does, and on PostgreSQL when
``APP_TEST_DB_URL`` names a disposable database. The tests that need two
connections or an enforced foreign key run on PostgreSQL only.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, Table, create_engine, event, select, text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import app_env
from ..dataset_library import (
    DatasetBlob,
    DatasetLibraryStore,
    PostgresDatasetBlobStore,
    RowWrite,
    row_revision,
)
from ..models import DatasetBlobModel, DatasetModel

_PG_URL = app_env("APP_TEST_DB_URL") or ""
_TABLES = [cast(Table, DatasetModel.__table__), cast(Table, DatasetBlobModel.__table__)]


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Yield an engine on a new PostgreSQL schema that holds only the dataset tables.

    Yields:
        The engine; a lock wait longer than five seconds fails the statement.
    """
    if not _PG_URL.startswith("postgresql"):
        pytest.skip("Set APP_TEST_DB_URL to a disposable PostgreSQL database.")
    schema = f"dataset_blob_test_{uuid4().hex}"
    admin = create_engine(_PG_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, connect_args={"options": f"-csearch_path={schema} -clock_timeout=5000"})
    try:
        DatasetModel.metadata.create_all(engine, tables=_TABLES)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """Yield an engine of each dialect with the dataset tables.

    Args:
        request: Names the dialect.

    Yields:
        The engine.
    """
    if request.param == "postgresql":
        yield request.getfixturevalue("postgres")
        return
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    DatasetModel.metadata.create_all(engine, tables=_TABLES)
    yield engine
    engine.dispose()


def _save(engine: Engine, rows: list[dict]) -> tuple[DatasetLibraryStore, str]:
    """Save rows as a new dataset.

    Args:
        engine: The database.
        rows: The rows.

    Returns:
        The store and the dataset id.
    """
    store = DatasetLibraryStore(engine, PostgresDatasetBlobStore(engine))
    staged = store.stage(rows, {})
    return store, store.commit_staged(owner_username="owner", name="d", source="upload", staged=staged).id


def _blob(data: bytes) -> DatasetBlob:
    """Build a blob with the given bytes.

    Args:
        data: The bytes.

    Returns:
        The blob.
    """
    return DatasetBlob(content_type="csv", compression="none", data=data)


def _wait_for_lock_wait(engine: Engine) -> None:
    """Return when a blob statement of another connection waits for a lock.

    Args:
        engine: The database.

    Raises:
        AssertionError: When no connection waits within five seconds.
    """
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND wait_event_type = 'Lock' AND query LIKE '%dataset_blobs%'"
    )
    end = time.monotonic() + 5
    while time.monotonic() < end:
        with engine.connect() as connection:
            if connection.scalar(waiting):
                return
        time.sleep(0.02)
    raise AssertionError("no blob write waits for the lock")


def test_a_put_replaces_the_file_in_one_statement_that_reads_nothing(engine: Engine) -> None:
    """A new file and a replaced file each take one insert, and only the encoded bytes change."""
    _, dataset_id = _save(engine, [{"a": 1}])
    blobs = PostgresDatasetBlobStore(engine)
    with Session(engine) as session:
        created_at = session.scalar(select(DatasetBlobModel.created_at))
    assert created_at is not None
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))

    blobs.put(dataset_id, _blob(b"new"))

    assert len(statements) == 1
    assert statements[0].startswith("INSERT INTO dataset_blobs")
    assert "RETURNING" not in statements[0]
    assert blobs.get(dataset_id) == _blob(b"new")
    with Session(engine) as session:
        assert session.scalars(select(DatasetBlobModel.created_at)).all() == [created_at]


def test_a_put_leaves_the_files_of_other_datasets(engine: Engine) -> None:
    """A replace changes only the file of the dataset it names."""
    store, first = _save(engine, [{"a": 1}])
    _, second = _save(engine, [{"a": 2}])
    store.update_rows(second, rows=[{"a": 3}])
    assert store.get_rows(first) == [{"a": 1}]
    assert store.get_rows(second) == [{"a": 3}]


def test_a_put_for_a_deleted_dataset_is_refused(postgres: Engine) -> None:
    """The foreign key refuses the file of a dataset that does not exist any more."""
    store, dataset_id = _save(postgres, [{"a": 1}])
    assert store.delete_dataset(dataset_id)
    with pytest.raises(IntegrityError):
        PostgresDatasetBlobStore(postgres).put(dataset_id, _blob(b"late"))


def test_a_column_write_does_not_wait_for_its_own_dataset_lock(postgres: Engine) -> None:
    """The put runs on a second connection while the column write holds the dataset row."""
    store, dataset_id = _save(postgres, [{"a": 1}])
    write = RowWrite(row_id=0, rev=row_revision({"a": 1}), values={"b": 2})
    assert store.write_columns(dataset_id, [write]) is not None
    assert store.get_rows(dataset_id) == [{"a": 1, "b": 2}]


@pytest.mark.parametrize("first_file", [False, True], ids=["replace", "first-file"])
def test_the_later_of_two_concurrent_puts_wins(postgres: Engine, first_file: bool) -> None:
    """A put waits for an open write of the same file, then its whole file stays."""
    _, dataset_id = _save(postgres, [{"a": 1}])
    blobs = PostgresDatasetBlobStore(postgres)
    if first_file:
        blobs.delete(dataset_id)
    values = {"dataset_id": dataset_id, "content_type": "json", "compression": "gzip", "data": b"one"}
    later = threading.Thread(target=blobs.put, args=(dataset_id, _blob(b"two")))
    with Session(postgres) as session:
        session.execute(
            postgres_insert(DatasetBlobModel)
            .values(values)
            .on_conflict_do_update(index_elements=["dataset_id"], set_=values)
        )
        later.start()
        _wait_for_lock_wait(postgres)
        session.commit()
    later.join(timeout=10)
    assert not later.is_alive()
    assert blobs.get(dataset_id) == _blob(b"two")


def test_a_put_that_waits_for_a_delete_is_refused_and_leaves_no_file(postgres: Engine) -> None:
    """A put that meets an open delete of its dataset fails after the delete commits."""
    _, dataset_id = _save(postgres, [{"a": 1}])
    blobs = PostgresDatasetBlobStore(postgres)
    errors: list[Exception] = []

    def put() -> None:
        """Write the file and keep the error."""
        try:
            blobs.put(dataset_id, _blob(b"late"))
        except IntegrityError as error:
            errors.append(error)

    later = threading.Thread(target=put)
    with Session(postgres) as session:
        session.execute(text("DELETE FROM dataset_blobs"))
        session.execute(text("DELETE FROM datasets"))
        later.start()
        _wait_for_lock_wait(postgres)
        session.commit()
    later.join(timeout=10)
    assert len(errors) == 1
    assert blobs.get(dataset_id) is None
