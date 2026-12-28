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
from types import ModuleType, SimpleNamespace
from typing import Any
from weakref import WeakKeyDictionary

# DSPy puts a lazy stand-in for numpy in ``sys.modules``. When it comes first, a later ``import pyarrow`` fails.
import numpy as np  # noqa: F401
from fastapi._compat import v2 as fastapi_models
from sqlalchemy import MetaData, Table, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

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
real_flat_models_from_model = fastapi_models.get_flat_models_from_model
_templates: WeakKeyDictionary[MetaData, dict[tuple[Any, ...], sqlite3.Connection]] = WeakKeyDictionary()
_lock = threading.Lock()

# A fixture changes these modules before each test. To import them costs about 3 s of CPU and 250 MB, because they need
# litellm and Stripe. Many test files and the xdist controller do not use them, so no conftest.py imports them.
_GUARDED_MODULES = frozenset(
    {
        "core.api.interview_model",
        "core.billing.openrouter_prices",
        "core.local.git_access",
        "core.local.local_mcp",
        "core.storage.account_files",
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


def _flat_models_from_model(model: type[Any], known_models: set[Any] | None = None) -> set[Any]:
    """Find the models that a model's fields use, without FastAPI's validator for each field.

    FastAPI's own version builds about 4,700 validators for one ``create_app()`` and reads only the annotation of
    each field. That was a quarter of the CPU time of the call. The validators also refuse some field types, and
    ``test_create_app_accepts_each_model_with_the_model_search_of_fastapi`` keeps that check.

    Args:
        model: The Pydantic model to read.
        known_models: The models found so far. The function adds to this set.

    Returns:
        The set of models and enums.
    """
    known_models = known_models or set()
    fields: list[Any] = [SimpleNamespace(field_info=info) for info in model.model_fields.values()]
    return fastapi_models.get_flat_models_from_fields(fields, known_models=known_models)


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


def install() -> None:
    """Install the template database, the short model search and the short server poll in this process."""
    MetaData.create_all = _create_all  # type: ignore[method-assign]
    fastapi_models.get_flat_models_from_model = _flat_models_from_model  # ty: ignore[invalid-assignment]
    socketserver.BaseServer.serve_forever.__defaults__ = (_SERVER_POLL_SECONDS,)
