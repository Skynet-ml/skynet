"""Tests for the saved vendor token counts and the limiter that all servers share (SKY-1456)."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, select, text

from core.config import app_env
from core.service_gateway.agents import vendor_count_store
from core.service_gateway.agents.vendor_count_store import (
    configure_vendor_counts,
    pause,
    purge_old_counts,
    reserve,
    save_counts,
    saved_counts,
)
from core.storage.models import Base, VendorCountLimitModel, VendorCountModel

_POSTGRES_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
_TABLES = [Base.metadata.tables[name] for name in ("vendor_count_cache", "vendor_count_limits")]


class _Clock:
    """The clock of the store.

    Attributes:
        now: The time that it shows.
    """

    def __init__(self) -> None:
        """Start in the middle of a minute."""
        self.now = datetime(2026, 12, 26, 9, 0, 30, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Give the store a clock that the test moves.

    Args:
        monkeypatch: Replaces the clock.

    Returns:
        The clock.
    """
    clock = _Clock()
    monkeypatch.setattr(vendor_count_store, "_now", lambda: clock.now)
    return clock


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    """Make the two tables in a new database, and connect the store to it.

    Args:
        request: Names the database.
        tmp_path: Holds the SQLite file.

    Yields:
        The engine.
    """
    if request.param == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'counts.db'}")
        Base.metadata.create_all(engine, tables=_TABLES)
        configure_vendor_counts(engine)
        yield engine
        configure_vendor_counts(None)
        engine.dispose()
        return
    if not _POSTGRES_URL.startswith("postgresql"):
        pytest.skip("Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.")
    schema = f"vendor_count_test_{uuid4().hex}"
    admin = create_engine(_POSTGRES_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_POSTGRES_URL, pool_size=20, connect_args={"options": f"-csearch_path={schema}"})
    try:
        Base.metadata.create_all(engine, tables=_TABLES)
        configure_vendor_counts(engine)
        yield engine
    finally:
        configure_vendor_counts(None)
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _used(engine: Engine) -> int:
    """Read the requests of the current minute.

    Args:
        engine: The database.

    Returns:
        The requests.
    """
    with engine.connect() as connection:
        return connection.execute(select(VendorCountLimitModel.used)).scalar_one()


def test_a_refusal_takes_nothing_and_a_new_minute_starts_again(engine: Engine, clock: _Clock) -> None:
    """All requests of a chat pass or none, also when a server's clock is slow.

    Args:
        engine: The database.
        clock: The store's clock.
    """
    assert reserve("openai", 10, [], 11) is None
    assert reserve("openai", 10, [], 7) == {}
    assert reserve("openai", 10, [], 4) is None
    assert _used(engine) == 7
    assert reserve("google", 10, [], 4) == {}

    clock.now += timedelta(minutes=1)
    assert reserve("openai", 10, [], 8) == {}
    clock.now -= timedelta(minutes=1)
    assert reserve("openai", 10, [], 4) is None
    assert reserve("openai", 10, [], 2) == {}


def test_only_the_missing_counts_take_requests(engine: Engine, clock: _Clock) -> None:
    """A saved count needs no request.

    Args:
        engine: The database.
        clock: The store's clock.
    """
    save_counts("openai", "gpt-5.5", {"a": 5, "b": 6})
    assert reserve("openai", 10, ["a", "b", "c"], 1) == {"a": 5, "b": 6}
    assert _used(engine) == 2


def test_the_warning_comes_once_in_each_minute(engine: Engine, clock: _Clock, caplog: pytest.LogCaptureFixture) -> None:
    """The alarm reads this line, so it must come at 80 percent, and not for each chat after it.

    Args:
        engine: The database.
        clock: The store's clock.
        caplog: The log.
    """
    for _ in range(9):
        reserve("openai", 10, [], 1)
    assert [record.getMessage() for record in caplog.records] == [
        "Vendor count limit: openai used 8 of 10 requests this minute"
    ]
    clock.now += timedelta(minutes=1)
    reserve("openai", 10, [], 9)
    assert len(caplog.records) == 2


def test_a_shorter_pause_does_not_end_a_longer_one(engine: Engine, clock: _Clock) -> None:
    """Two servers can get a 429 with different times.

    Args:
        engine: The database.
        clock: The store's clock.
    """
    pause("openai", 120)
    pause("openai", 10)
    clock.now += timedelta(seconds=119)
    assert reserve("openai", 10, [], 1) is None
    clock.now += timedelta(seconds=1)
    assert reserve("openai", 10, [], 1) == {}


def test_the_purge_deletes_only_the_counts_older_than_a_week(engine: Engine, clock: _Clock) -> None:
    """A count that is too old to use stays for the comparison with the next one.

    Args:
        engine: The database.
        clock: The store's clock.
    """
    save_counts("openai", "gpt-5.5", {"old": 1})
    clock.now += timedelta(days=2)
    save_counts("openai", "gpt-5.5", {"newer": 2})
    clock.now += timedelta(days=5, seconds=1)
    assert purge_old_counts(engine) == 1
    assert saved_counts(["old", "newer"]) == {}
    with engine.connect() as connection:
        assert connection.execute(select(VendorCountModel.key)).scalars().all() == ["newer"]


@pytest.mark.parametrize("engine", ["postgresql"], indirect=True)
def test_many_servers_together_never_pass_the_limit(engine: Engine, clock: _Clock) -> None:
    """Twenty chats at the same time with 7 requests each get exactly the 70 of the minute.

    Args:
        engine: The database.
        clock: The store's clock, which stays in one minute.
    """
    start = Barrier(20)

    def chat(_number: int) -> bool:
        """Reserve the requests of one chat at the same time as the others.

        Args:
            _number: Ignored.

        Returns:
            Whether the limiter let them pass.
        """
        start.wait(10)
        return reserve("openai", 70, [], 7) is not None

    with ThreadPoolExecutor(20) as pool:
        assert sum(pool.map(chat, range(20))) == 10
    assert _used(engine) == 70
