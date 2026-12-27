"""Tests for the guard that keeps throwaway databases off a remote PostgreSQL server (SKY-1437).

No test connects: the guard reads only the URL and the environment.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.storage.tests import test_remote_jobstore_postgres as postgres_tests
from load_tests.lib.local_database import foreign_database_targets

LOCAL = "postgresql+psycopg2://u:secret@localhost:5432/db"
LIBPQ_VARIABLES = ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
REFUSED: list[tuple[str, dict[str, str], str]] = [
    ("postgresql+psycopg2://u:secret@db.example.com/db", {}, "host='db.example.com'"),
    ("postgresql+psycopg2:///db?host=db.example.com", {}, "host='db.example.com'"),
    (f"{LOCAL}?host=db.example.com", {}, "host='db.example.com'"),
    ("postgresql+psycopg2://db.example.com/db?host=localhost", {}, "host='db.example.com'"),
    (f"{LOCAL}?hostaddr=192.0.2.1", {}, "hostaddr='192.0.2.1'"),
    ("postgresql+psycopg2:///db?host=/tmp&hostaddr=192.0.2.1", {}, "hostaddr='192.0.2.1'"),
    ("postgresql+psycopg2://localhost,db.example.com/db", {}, "host='db.example.com'"),
    ("postgresql+psycopg2:///db?host=localhost:5432&host=db.example.com:5432", {}, "host='db.example.com'"),
    (f"{LOCAL}?service=remote", {}, "query key 'service'"),
    (f"{LOCAL}?dsn=host%3Ddb.example.com", {}, "query key 'dsn'"),
    (f"{LOCAL}?dbname=other", {}, "query key 'dbname'"),
    ("postgresql+psycopg2:///db", {"PGHOST": "db.example.com"}, "PGHOST='db.example.com'"),
    ("postgresql+psycopg2:///db", {"PGHOST": "localhost,db.example.com"}, "PGHOST='db.example.com'"),
    (LOCAL, {"PGHOSTADDR": "192.0.2.1"}, "PGHOSTADDR='192.0.2.1'"),
    ("postgresql+psycopg2:///db", {"PGSERVICE": "remote"}, "PGSERVICE"),
    (LOCAL, {"PGSERVICE": "remote"}, "PGSERVICE"),
]


@pytest.fixture(autouse=True)
def _no_libpq_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the variables of this machine that change the server.

    Args:
        monkeypatch: Changes the environment.
    """
    for name in (*LIBPQ_VARIABLES, "APP_TEST_DB_DISPOSABLE_HOST"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(("url", "env", "reason"), REFUSED)
def test_a_target_that_is_not_local_is_refused_before_a_database_is_made(
    monkeypatch: pytest.MonkeyPatch, url: str, env: dict[str, str], reason: str
) -> None:
    """``own_database`` skips and ``migrate_test_db`` fails, with the refused part and no password.

    Args:
        monkeypatch: Sets the environment and makes a new engine fail the test.
        url: The database URL.
        env: The libpq variables to set.
        reason: The part that the guard must name.
    """

    def no_engine(*args: Any, **kwargs: Any) -> None:
        """Fail, because the guard let the URL pass.

        Args:
            args: The arguments of ``create_engine``.
            kwargs: The keyword arguments of ``create_engine``.
        """
        raise AssertionError("the guard let a remote server pass")

    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(postgres_tests, "create_engine", no_engine)

    assert foreign_database_targets(url) == [reason]
    with pytest.raises(pytest.skip.Exception) as skipped, postgres_tests.own_database(url, "guard"):
        pass
    with pytest.raises(RuntimeError, match="refusing to migrate") as failed:
        postgres_tests.migrate_test_db(url)
    for message in (str(skipped.value), str(failed.value)):
        assert reason in message
        assert "secret" not in message


@pytest.mark.parametrize(
    ("url", "env"),
    [
        (LOCAL, {}),
        ("postgresql://127.0.0.1/db?sslmode=disable&connect_timeout=5", {}),
        ("postgresql://[::1]:5432/db", {}),
        ("postgresql:///db", {}),
        ("postgresql:///db", {"PGHOST": "/var/run/postgresql"}),
        ("postgresql:///db?host=/var/run/postgresql", {}),
        ("postgresql:///db?host=localhost:5432&host=127.0.0.1:5433", {}),
        (LOCAL, {"PGHOST": "localhost", "PGHOSTADDR": "127.0.0.1"}),
    ],
)
def test_a_local_target_passes(monkeypatch: pytest.MonkeyPatch, url: str, env: dict[str, str]) -> None:
    """Loopback hosts and Unix sockets pass.

    Args:
        monkeypatch: Sets the environment.
        url: The database URL.
        env: The libpq variables to set.
    """
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert foreign_database_targets(url) == []


def test_only_the_named_disposable_host_passes() -> None:
    """The disposable host allows its own name, and no other host next to it."""
    assert foreign_database_targets("postgresql://postgres:5432/db", "postgres") == []
    assert foreign_database_targets("postgresql://postgres:5432/db") == ["host='postgres'"]
    assert foreign_database_targets("postgresql://postgres/db?hostaddr=192.0.2.1", "postgres") == [
        "hostaddr='192.0.2.1'"
    ]
    assert foreign_database_targets("postgresql://db.example.com/db", "postgres") == ["host='db.example.com'"]


def test_the_test_databases_accept_the_disposable_host_of_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """``own_database`` and ``migrate_test_db`` pass ``APP_TEST_DB_DISPOSABLE_HOST`` to the guard.

    Args:
        monkeypatch: Names the disposable host and stops at the first engine.
    """

    class EngineReachedError(Exception):
        """The guard let the URL pass."""

    def stop(*args: Any, **kwargs: Any) -> None:
        """Stop before a connection starts.

        Args:
            args: The arguments of ``create_engine``.
            kwargs: The keyword arguments of ``create_engine``.
        """
        raise EngineReachedError

    monkeypatch.setenv("APP_TEST_DB_DISPOSABLE_HOST", "postgres")
    monkeypatch.setattr(postgres_tests, "create_engine", stop)
    url = "postgresql+psycopg2://test:test@postgres:5432/main"

    # A refusal is a skip, which would skip this test too instead of failing it.
    with (
        pytest.raises((EngineReachedError, pytest.skip.Exception)) as stopped,
        postgres_tests.own_database(url, "guard"),
    ):
        pass
    assert stopped.type is EngineReachedError
    with pytest.raises(EngineReachedError):
        postgres_tests.migrate_test_db(url)
