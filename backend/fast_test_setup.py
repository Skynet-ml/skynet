"""Process-wide test speed-ups that do not change what a test checks.

``conftest.py`` imports this module before any product module, so that the
environment variable below is set before the first ``import litellm``.
"""

from __future__ import annotations

import os
import socketserver
import sqlite3
import threading
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import MetaData, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

# litellm downloads its price table from github.com at import. Each spawned validator and scorer child imports it
# again, so a test waited for the network. The value makes litellm read the copy in the package.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

# ``shutdown()`` waits for the serve loop's next poll. The standard 0.5 s made each test with a server that slow to end.
_SERVER_POLL_SECONDS = 0.02

_real_create_all = MetaData.create_all
_templates: WeakKeyDictionary[MetaData, tuple[Any, sqlite3.Connection]] = WeakKeyDictionary()
_lock = threading.Lock()


def _schema_key(metadata: MetaData) -> tuple[Any, ...]:
    """Identify the tables that ``metadata`` holds now, because a later import can add more.

    Args:
        metadata: The metadata to describe.

    Returns:
        A key that changes when a table, column, index or constraint is added or removed.
    """
    return tuple(
        (table, len(table.columns), len(table.indexes), len(table.constraints)) for table in metadata.tables.values()
    )


def _template(metadata: MetaData) -> sqlite3.Connection:
    """Return an in-memory database that the real ``create_all`` filled for ``metadata``.

    Args:
        metadata: The metadata whose tables the database holds.

    Returns:
        The template connection. The caller holds ``_lock``.
    """
    key = _schema_key(metadata)
    cached = _templates.get(metadata)
    if cached is not None and cached[0] == key:
        return cached[1]
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    engine = create_engine("sqlite://", creator=lambda: connection, poolclass=StaticPool)
    _real_create_all(metadata, engine)
    _templates[metadata] = (key, connection)
    return connection


def _create_all(self: MetaData, bind: Any, tables: Any = None, checkfirst: Any = True, **kwargs: Any) -> None:
    """Copy the template into an empty SQLite database, and run the real ``create_all`` in each other case.

    Args:
        self: The metadata to create.
        bind: The engine or connection to create the tables on.
        tables: A subset of tables, or ``None`` for all.
        checkfirst: Passed to the real function.
        **kwargs: Passed to the real function.
    """
    whole_schema = tables is None and checkfirst is True and not kwargs
    if whole_schema and isinstance(bind, Engine) and bind.dialect.name == "sqlite" and not bind.get_execution_options():
        with bind.connect() as connection:
            target = connection.connection.driver_connection
            if (
                isinstance(target, sqlite3.Connection)
                and not target.in_transaction
                and target.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
            ):
                with _lock:
                    _template(self).backup(target)
                return
    _real_create_all(self, bind, tables=tables, checkfirst=checkfirst, **kwargs)


def install() -> None:
    """Install the template database and the short server poll in this process."""
    MetaData.create_all = _create_all  # type: ignore[method-assign]
    socketserver.BaseServer.serve_forever.__defaults__ = (_SERVER_POLL_SECONDS,)
