"""Check that the shared SQL and the quick commits of ``fast_test_setup.py`` change no result of a SQLite engine."""

from __future__ import annotations

import gc
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import JSON, Column, Engine, Integer, MetaData, Select, Table, create_engine, insert, select, text
from sqlalchemy.orm import Session, registry

import fast_test_setup

_ITEMS = Table("items", MetaData(), Column("id", Integer, primary_key=True), Column("data", JSON))


class _Item:
    """A mapped row of ``_ITEMS``."""


registry().map_imperatively(_Item, _ITEMS)


@pytest.fixture(autouse=True)
def _empty_cache() -> None:
    """Forget the statements of other tests, so that each test sees its own compiles."""
    fast_test_setup._compiled_statements.clear()


def _engine(data: Any, url: str = "sqlite://", **options: Any) -> Engine:
    """Make a database with one row.

    Args:
        data: The value of the row.
        url: The database.
        **options: Passed to ``create_engine``.

    Returns:
        The engine.
    """
    engine = create_engine(url, **options)
    _ITEMS.create(engine)
    with engine.begin() as connection:
        connection.execute(insert(_ITEMS).values(data=data))
    return engine


def _read(engine: Engine, statement: Select[Any] | None = None) -> Any:
    """Return the first value that a statement gives.

    Args:
        engine: The database.
        statement: The statement, or ``None`` for the stored value.

    Returns:
        The value.
    """
    with engine.connect() as connection:
        return connection.execute(select(_ITEMS.c.data) if statement is None else statement).scalars().first()


def test_a_second_engine_compiles_nothing_and_reads_its_own_rows(tmp_path: Path) -> None:
    """The Core and the ORM statements of one engine serve the next one, in memory and in a file.

    Args:
        tmp_path: Holds the database file of the second engine.
    """

    def use(url: str, data: str) -> list[Any]:
        """Write and read with a new engine.

        Args:
            url: The database.
            data: The value to store.

        Returns:
            The values in the database.
        """
        engine = _engine(data, url)
        with Session(engine) as session:
            item = _Item()
            item.data = f"{data} orm"  # ty: ignore[missing-attribute]
            session.add(item)
            session.commit()
            return list(session.scalars(select(_ITEMS.c.data).order_by(_ITEMS.c.id)))

    assert use("sqlite://", "one") == ["one", "one orm"]
    compiled = {id(sql) for sql in fast_test_setup._compiled_statements.values()}
    assert compiled
    assert use(f"sqlite:///{tmp_path / 'items.db'}", "two") == ["two", "two orm"]
    assert {id(sql) for sql in fast_test_setup._compiled_statements.values()} == compiled


def test_an_engine_with_other_settings_does_not_share() -> None:
    """The settings of a dialect are not in SQLAlchemy's key, so such an engine keeps its own cache."""
    _read(_engine("plain"))
    shared = len(fast_test_setup._compiled_statements)
    other = _engine("stored", json_serializer=lambda _value: '"written"', json_deserializer=lambda raw: f"read {raw}")
    assert _read(other) == 'read "written"'
    assert _read(_engine("short", label_length=6)) == "short"
    assert len(fast_test_setup._compiled_statements) == shared
    assert _read(_engine("plain again")) == "plain again"


def test_engines_with_other_schema_maps_read_their_own_schema() -> None:
    """The schema map is applied when a statement runs, not when it compiles."""
    engines = []
    for schema in ("left", "right"):
        engine = _engine("main")
        mapped = engine.execution_options(schema_translate_map={None: schema})
        with engine.begin() as connection:
            connection.execute(text(f'ATTACH ":memory:" AS "{schema}"'))
        _ITEMS.create(mapped)
        with mapped.begin() as connection:
            connection.execute(insert(_ITEMS).values(data=schema))
        engines += [engine, mapped]
    assert [_read(engine) for engine in engines] == ["main", "left", "main", "right"]


def test_a_cache_that_the_caller_picks_stays_in_use() -> None:
    """The ``compiled_cache`` option turns the cache off or names another one."""
    engine = _engine("one")
    before = len(fast_test_setup._compiled_statements)
    own: dict[Any, Any] = {}
    statement = select(_ITEMS.c.id, _ITEMS.c.data)
    assert _read(engine.execution_options(compiled_cache=None), statement) == 1
    with engine.connect() as connection:
        assert connection.execution_options(compiled_cache=own).execute(statement).scalar() == 1
    assert len(own) == 1
    assert len(fast_test_setup._compiled_statements) == before


def test_the_shared_statements_keep_no_engine_alive_and_have_a_limit() -> None:
    """A test's engine, its listeners and its database go away with the test."""
    engine = _engine("one")
    _read(engine)
    gone = [weakref.ref(engine), weakref.ref(engine.dialect), weakref.ref(engine.pool)]
    del engine
    gc.collect()
    assert [ref() for ref in gone] == [None, None, None]

    cache = fast_test_setup._compiled_statements
    for number in range(int(cache.size_threshold) + 10):
        cache[number] = None
    assert len(cache) <= cache.size_threshold


def test_threads_with_their_own_engines_share_statements() -> None:
    """Each thread reads the rows of its own database while others compile the same statements."""

    def use(number: int) -> list[int]:
        """Read one database many times.

        Args:
            number: The value in the database.

        Returns:
            The values that the reads gave.
        """
        engine = _engine(number)
        return [_read(engine, select(_ITEMS.c.data).limit(limit)) for limit in range(1, 30)]

    with ThreadPoolExecutor(8) as threads:
        assert list(threads.map(use, range(40))) == [[number] * 29 for number in range(40)]


def test_a_commit_is_visible_to_another_connection_at_once(tmp_path: Path) -> None:
    """The quick commit writes to the file; only the wait for the disk is gone.

    Args:
        tmp_path: Holds the database file.
    """
    url = f"sqlite:///{tmp_path / 'items.db'}"
    writer, reader = create_engine(url), create_engine(url)
    _ITEMS.create(writer)
    with writer.begin() as connection:
        connection.execute(insert(_ITEMS).values(data="stored"))
        assert connection.scalar(text("PRAGMA synchronous")) == 0
    assert _read(reader) == "stored"
