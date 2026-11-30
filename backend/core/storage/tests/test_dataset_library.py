"""Tests for the column writes of the dataset library store (SKY-1049).

The artifact bridge writes labels into a dataset column by column. The store
checks each row's revision first, so a write never overwrites a row that
changed after the read.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool

from .. import dataset_library
from ..dataset_library import (
    DatasetBusyError,
    DatasetColumnLimitError,
    DatasetLibraryStore,
    DatasetRowConflictError,
    PostgresDatasetBlobStore,
    RowWrite,
    row_revision,
)
from ..models import Base

_OWNER = "owner@example.test"


@pytest.fixture
def store() -> Iterator[DatasetLibraryStore]:
    """Yield a library store on in-memory SQLite.

    Yields:
        The store.
    """
    engine: Engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield DatasetLibraryStore(engine, PostgresDatasetBlobStore(engine))
    engine.dispose()


def _save(store: DatasetLibraryStore, rows: list[dict], column_schema: dict | None = None) -> str:
    """Save rows as a new dataset of the owner.

    Args:
        store: The store.
        rows: The rows.
        column_schema: The column schema, empty when not given.

    Returns:
        The dataset id.
    """
    staged = store.stage(rows, column_schema or {})
    return store.commit_staged(owner_username=_OWNER, name="d", source="upload", staged=staged).id


def test_row_revision_changes_when_a_value_changes() -> None:
    """The revision depends on the values, not on the key order."""
    assert row_revision({"a": 1, "b": "x"}) == row_revision({"b": "x", "a": 1})
    assert row_revision({"a": 1}) != row_revision({"a": 2})
    assert row_revision({"a": 1, "b": None}) == row_revision({"a": 1})


def test_write_columns_sets_values_and_creates_a_missing_column(store: DatasetLibraryStore) -> None:
    """A write sets the values, adds a new column to every row and to the order."""
    dataset_id = _save(store, [{"text": "a"}, {"text": "b"}], {"column_order": ["text"]})
    rows = store.get_rows(dataset_id)
    result = store.write_columns(dataset_id, [RowWrite(row_id=1, rev=row_revision(rows[1]), values={"label": "spam"})])
    assert result is not None
    record, columns, created, revs = result
    assert columns == ["text", "label"]
    assert created == ["label"]
    assert revs == {1: row_revision({"text": "b", "label": "spam"})}
    assert record.column_schema["column_order"] == ["text", "label"]
    assert record.column_count == 2
    assert store.get_rows(dataset_id) == [{"text": "a", "label": None}, {"text": "b", "label": "spam"}]


def test_write_columns_keeps_every_row_and_column(store: DatasetLibraryStore) -> None:
    """A write changes only the named cells; it never removes a row or a column."""
    dataset_id = _save(store, [{"text": "a", "label": "x"}, {"text": "b", "label": "y"}])
    rows = store.get_rows(dataset_id)
    store.write_columns(dataset_id, [RowWrite(row_id=0, rev=row_revision(rows[0]), values={"label": "z"})])
    assert store.get_rows(dataset_id) == [{"text": "a", "label": "z"}, {"text": "b", "label": "y"}]
    assert store.get_dataset(dataset_id).row_count == 2


def test_write_columns_refuses_a_stale_revision_and_writes_nothing(store: DatasetLibraryStore) -> None:
    """A row that changed after the read fails the whole write with its current value."""
    dataset_id = _save(store, [{"text": "a"}, {"text": "b"}])
    rows = store.get_rows(dataset_id)
    stale = row_revision(rows[1])
    store.write_columns(dataset_id, [RowWrite(row_id=1, rev=stale, values={"text": "changed"})])
    with pytest.raises(DatasetRowConflictError) as exc:
        store.write_columns(
            dataset_id,
            [
                RowWrite(row_id=0, rev=row_revision(rows[0]), values={"label": "ok"}),
                RowWrite(row_id=1, rev=stale, values={"label": "late"}),
            ],
        )
    assert exc.value.row_id == 1
    assert exc.value.current == {"text": "changed"}
    assert exc.value.rev == row_revision({"text": "changed"})
    assert store.get_rows(dataset_id) == [{"text": "a"}, {"text": "changed"}]


def test_write_columns_treats_a_missing_row_as_a_conflict(store: DatasetLibraryStore) -> None:
    """A row id past the end is a conflict with no current value."""
    dataset_id = _save(store, [{"text": "a"}])
    with pytest.raises(DatasetRowConflictError) as exc:
        store.write_columns(dataset_id, [RowWrite(row_id=5, rev="0", values={"label": "x"})])
    assert exc.value.row_id == 5
    assert exc.value.current is None


def test_a_new_column_keeps_the_other_rows_revisions(store: DatasetLibraryStore) -> None:
    """A write that adds a column puts nulls in the other rows, but a write to them still passes."""
    dataset_id = _save(store, [{"text": "a"}, {"text": "b"}])
    rows = store.get_rows(dataset_id)
    store.write_columns(dataset_id, [RowWrite(row_id=0, rev=row_revision(rows[0]), values={"label": "x"})])
    result = store.write_columns(dataset_id, [RowWrite(row_id=1, rev=row_revision(rows[1]), values={"label": "y"})])
    assert result is not None
    assert store.get_rows(dataset_id) == [{"text": "a", "label": "x"}, {"text": "b", "label": "y"}]


def test_write_columns_stops_at_the_new_column_limit_and_writes_nothing(
    store: DatasetLibraryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More new columns than the limit fail before the rows are serialized; existing columns do not count."""
    dataset_id = _save(store, [{"text": "a"}])
    rev = row_revision(store.get_rows(dataset_id)[0])
    with monkeypatch.context() as patch:
        patch.setattr(dataset_library, "serialize_rows", lambda rows: pytest.fail("serialized before the limit"))
        with pytest.raises(DatasetColumnLimitError):
            store.write_columns(dataset_id, [RowWrite(row_id=0, rev=rev, values={"x": 1, "y": 2})], max_new_columns=1)
    assert store.get_rows(dataset_id) == [{"text": "a"}]
    write = RowWrite(row_id=0, rev=rev, values={"text": "b", "x": 1})
    assert store.write_columns(dataset_id, [write], max_new_columns=1) is not None


class _LockSession:
    """A session that keeps the lock statement and answers it as Postgres would."""

    def __init__(self, pgcode: str | None) -> None:
        """Keep the error code the lock answers with.

        Args:
            pgcode: The Postgres error code to raise, or ``None`` to lock at once.
        """
        self.pgcode = pgcode
        self.statement = None

    def scalars(self, statement: object) -> object:
        """Keep the statement, then raise the configured lock error or lock.

        Args:
            statement: The lock statement.

        Returns:
            A result with no row.

        Raises:
            OperationalError: When an error code was set.
        """
        self.statement = statement
        if self.pgcode is not None:
            orig = type("PgError", (Exception,), {"pgcode": self.pgcode})()
            raise OperationalError("SELECT", {}, orig)
        return type("Result", (), {"one_or_none": lambda _self: None})()


def test_the_dataset_lock_does_not_wait_for_another_writer() -> None:
    """A writer that waited for the lock would hold a pool connection the holder may need."""
    session = _LockSession(None)
    assert dataset_library._lock_dataset(session, "d") is None  # type: ignore[arg-type]
    sql = str(session.statement.compile(dialect=postgresql.dialect()))
    assert sql.endswith("FOR NO KEY UPDATE NOWAIT")


def test_a_held_dataset_lock_is_busy_and_other_errors_pass() -> None:
    """Postgres's lock_not_available becomes the typed busy error; any other error is raised as is."""
    with pytest.raises(DatasetBusyError):
        dataset_library._lock_dataset(_LockSession("55P03"), "d")  # type: ignore[arg-type]
    with pytest.raises(OperationalError):
        dataset_library._lock_dataset(_LockSession("57014"), "d")  # type: ignore[arg-type]


def test_write_columns_on_an_unknown_dataset_returns_none(store: DatasetLibraryStore) -> None:
    """An unknown dataset gives None, as the other store methods do."""
    assert store.write_columns("missing", [RowWrite(row_id=0, rev="0", values={"a": 1})]) is None
