"""Process-wide test speed-ups that do not change what a test checks.

``conftest.py`` imports this module before any product module, so that the
environment variable below is set before the first ``import litellm``.
"""

from __future__ import annotations

import gc
import os
import socketserver
import sqlite3
import sys
import threading
from functools import cached_property
from types import ModuleType
from typing import Any
from weakref import WeakKeyDictionary

# DSPy puts a lazy stand-in for numpy in ``sys.modules``. When it comes first, a later ``import pyarrow`` fails.
import numpy as np  # noqa: F401
from fastapi._compat.v2 import ModelField
from pydantic import TypeAdapter
from sqlalchemy import MetaData, Table, create_engine, event
from sqlalchemy.engine import Dialect, Engine
from sqlalchemy.engine.interfaces import CompiledCacheType
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.elements import ClauseElement
from sqlalchemy.util import LRUCache

# litellm downloads its price table from github.com at import. Each child process that imports it does this again, so a
# test waited for the network. The value makes litellm read the copy in the package.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

# ``shutdown()`` waits for the serve loop's next poll. The standard 0.5 s made each test with a server that slow to end.
_SERVER_POLL_SECONDS = 0.02

# An import makes many objects that all stay alive, so a collection in that time frees almost nothing. These values make
# it rare. It is not off, because an xdist controller never collects tests, and so it keeps these values.
_IMPORT_GC_THRESHOLD = (100_000, 50, 100)
_TEST_GC_THRESHOLD = gc.get_threshold()
gc.set_threshold(*_IMPORT_GC_THRESHOLD)

_real_create_all = MetaData.create_all
real_field_post_init = ModelField.__post_init__
_templates: WeakKeyDictionary[MetaData, dict[tuple[Any, ...], sqlite3.Connection]] = WeakKeyDictionary()
_lock = threading.Lock()
_field_lock = threading.Lock()

# A fixture changes these modules before each test. To import them costs about 3 s of CPU and 250 MB, because they need
# litellm and Stripe. Many test files and the xdist controller do not use them, so no conftest.py imports them.
_GUARDED_MODULES = frozenset(
    {
        "core.api.interview_model",
        "core.billing.openrouter_prices",
        "core.local.git_access",
    }
)


def guarded_module(name: str) -> ModuleType | None:
    """Return a guarded module when a test file already loaded it.

    Args:
        name: The full module name.

    Returns:
        The module, or ``None`` when no loaded code can reach it.

    Raises:
        KeyError: When the late-import check does not know the module.
    """
    if name not in _GUARDED_MODULES:
        raise KeyError(name)
    return sys.modules.get(name)


def unloaded_guarded_modules() -> set[str]:
    """Return the guarded modules that this process did not load yet.

    Returns:
        The names of the modules.
    """
    return {name for name in _GUARDED_MODULES if name not in sys.modules}


def _build_type_adapter(field: ModelField) -> TypeAdapter[Any]:
    """Build the validator of a FastAPI field at its first use.

    FastAPI makes about 8,500 fields for one ``create_app()`` and builds the validator of each at once. Only the
    OpenAPI schema and the requests use a validator, and they use about 1,500. FastAPI also refuses a field
    type here, and ``test_create_app_accepts_each_field_with_the_field_code_of_fastapi`` keeps that check.

    Args:
        field: The route parameter, body, response or model field.

    Returns:
        The validator.
    """
    # FastAPI changes the warning filters of the process here, and requests in two threads must not mix that.
    with _field_lock:
        if "_type_adapter" not in vars(field):
            real_field_post_init(field)
    return vars(field)["_type_adapter"]


_real_compile_w_cache = ClauseElement._compile_w_cache
# Every plain SQLite engine compiles with this dialect. It belongs to no test, so a cached statement keeps none alive.
_sqlite_dialect = create_engine("sqlite://").dialect
_compiled_statements: LRUCache[Any, Any] = LRUCache(2000)
# What ``create_engine`` can set. A dialect adds other names later, but it derives them from these and from its class.
# Each dialect also makes its own type compiler and identifier preparer, from the same settings.
_DIALECT_SETTINGS = vars(_sqlite_dialect).keys() - {"identifier_preparer", "type_compiler", "type_compiler_instance"}


def _schema_key(tables: list[Table]) -> tuple[Any, ...]:
    """Identify the tables to create, because a later import can add more.

    Args:
        tables: The tables to describe.

    Returns:
        A key that changes when a table, column, index or constraint is added or removed.
    """
    return tuple((table, len(table.columns), len(table.indexes), len(table.constraints)) for table in tables)


def _template(metadata: MetaData, tables: list[Table] | None) -> sqlite3.Connection:
    """Return an in-memory database that the real ``create_all`` filled.

    Args:
        metadata: The metadata that owns the tables.
        tables: The tables that the database holds, or ``None`` for all.

    Returns:
        The template connection. The caller holds ``_lock``.
    """
    key = _schema_key(list(metadata.tables.values()) if tables is None else tables)
    known = _templates.setdefault(metadata, {})
    if key in known:
        return known[key]
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    engine = create_engine("sqlite://", creator=lambda: connection, poolclass=StaticPool)
    _real_create_all(metadata, engine, tables=tables)
    known[key] = connection
    return connection


def _create_all(self: MetaData, bind: Any, tables: Any = None, checkfirst: Any = True, **kwargs: Any) -> None:
    """Copy the template into an empty SQLite database, and run the real ``create_all`` in each other case.

    Args:
        self: The metadata to create.
        bind: The engine or connection to create the tables on.
        tables: A subset of tables, or ``None`` for all.
        checkfirst: Passed to the real function. Both values give the same tables in an empty database.
        **kwargs: Passed to the real function.
    """
    if (
        isinstance(checkfirst, bool)
        and not kwargs
        and isinstance(bind, Engine)
        and bind.dialect.name == "sqlite"
        and not bind.get_execution_options()
    ):
        with bind.connect() as connection:
            target = connection.connection.driver_connection
            if (
                isinstance(target, sqlite3.Connection)
                and not target.in_transaction
                and target.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
            ):
                with _lock:
                    _template(self, None if tables is None else list(tables)).backup(target)
                return
    _real_create_all(self, bind, tables=tables, checkfirst=checkfirst, **kwargs)


def pytest_collection_finish() -> None:
    """Take the imported modules out of each later garbage collection.

    They live until the process ends. Without this, each ``gc.collect()`` in a
    test reads them all again. Objects that a test makes are collected as before.
    """
    gc.collect()
    gc.freeze()
    gc.set_threshold(*_TEST_GC_THRESHOLD)
    # The app's start-up freezes the heap for its forked children. Here that keeps each test's app, about 30 MB, until
    # the process ends.
    gc.freeze = lambda: None  # ty: ignore[invalid-assignment]


def _is_plain_sqlite(dialect: Dialect) -> bool:
    """Tell whether a dialect writes the same SQL as the shared one.

    Args:
        dialect: The dialect of an engine.

    Returns:
        Whether it has the same class and the same settings.
    """
    own, shared = vars(dialect), vars(_sqlite_dialect)
    return type(dialect) is type(_sqlite_dialect) and all(own[name] == shared[name] for name in _DIALECT_SETTINGS)


def _compile_w_cache(
    self: ClauseElement, dialect: Dialect, *, compiled_cache: CompiledCacheType | None, **kwargs: Any
) -> Any:
    """Compile a statement once for all plain SQLite engines of this process.

    SQLAlchemy keys its caches by dialect object, and each test makes a new engine with a new one. So each test
    compiled the same statements again. The rest of SQLAlchemy's key stays as it is.

    Args:
        self: The statement.
        dialect: The dialect of the engine. One with other settings keeps its own cache.
        compiled_cache: The cache of the engine or the mapper. ``None`` or a cache of the caller is not replaced.
        **kwargs: Passed to the real function.

    Returns:
        What the real function returns.
    """
    if type(compiled_cache) is LRUCache and _is_plain_sqlite(dialect):
        dialect, compiled_cache = _sqlite_dialect, _compiled_statements
    return _real_compile_w_cache(self, dialect, compiled_cache=compiled_cache, **kwargs)


def _skip_disk_wait(connection: Any, _record: Any) -> None:
    """Let a commit return before the disk has the data.

    Only a crash of the operating system can lose such a commit. Another connection or process sees it at once, also
    after a test kills the process that wrote it.

    Args:
        connection: The new database connection.
        _record: The pool's record of the connection.
    """
    if isinstance(connection, sqlite3.Connection) and not connection.in_transaction:
        connection.execute("PRAGMA synchronous=OFF").close()


def install() -> None:
    """Install the template database, the late field validators, the shared SQL and the short waits in this process."""
    MetaData.create_all = _create_all  # type: ignore[method-assign]
    adapter = cached_property(_build_type_adapter)
    adapter.__set_name__(ModelField, "_type_adapter")
    ModelField._type_adapter = adapter  # ty: ignore[invalid-attribute-access]
    ModelField.__post_init__ = lambda self: None  # type: ignore[method-assign]
    ClauseElement._compile_w_cache = _compile_w_cache  # type: ignore[method-assign]
    event.listen(Engine, "connect", _skip_disk_wait)
    socketserver.BaseServer.serve_forever.__defaults__ = (_SERVER_POLL_SECONDS,)
