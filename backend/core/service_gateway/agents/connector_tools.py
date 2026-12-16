"""Save the rows of a chat's dataset import in the user's library (SKY-1242).

The account's dataset connections give the chat their ``dataset_browse``,
``dataset_preview`` and ``dataset_read`` tools through MCP
(:mod:`.mcp_connector_tools`). Each also gives one ``<provider>_import`` tool:
it reads the item's rows with ``dataset_read`` and saves them here, through
the same size and storage quota gate as the import dialogs. Its result
carries a Data tab request, and the chat opens that dataset's Data tab as a
preview.
"""

from __future__ import annotations

import threading
from typing import Any

from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from ...api.errors import DomainError
from ...api.routers.dataset_library import save_rows_gated
from ...connectors.dataset_mcp import PROVIDERS, UNTRUSTED_NOTE
from ...connectors.transport import label
from ...i18n import t_locale
from ...storage import JobStore, RemoteDBJobStore
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.shard_map import ShardMap

IMPORT_SUFFIX = "_import"
# Import saves a dataset, so it asks in Ask mode, like a safe mutation. The
# frontend opens the Data tab for the result of each of these names.
DATASET_IMPORT_TOOLS: frozenset[str] = frozenset(provider + IMPORT_SUFFIX for provider in PROVIDERS)
# The library keeps a dataset name in a 255-character column.
NAME_MAX_CHARS = 255


class _QuotaReader(RemoteDBJobStore):
    """Read the storage quota and usage on the chat's engine.

    The full store's ``__init__`` builds a new engine and pool and runs the
    schema bootstrap. A chat turn must not do that, and the quota check needs
    only the engine, a session factory and the step log shard map.

    Cost: when ``STEP_LOG_SHARDS`` names extra shards, the reader's shard map
    opens one more connection pool for each shard, once per app engine.
    """

    def __init__(self, engine: Engine) -> None:
        """Bind the engine.

        Args:
            engine: The app database engine.
        """
        # It skips ``super().__init__`` on purpose: see the class docstring.
        self._engine = engine
        self._session_factory = sessionmaker(bind=engine)
        # The lazy build in ``step_log_shards`` has no lock, so two parallel imports could each open shard pools.
        self._step_log_shards = ShardMap.from_settings(engine)


_READERS: dict[Engine, _QuotaReader] = {}
_READERS_LOCK = threading.Lock()


def _quota_reader(engine: Engine) -> JobStore:
    """Return the one quota reader of an engine, so its shard pools open once.

    The app has one engine, so the map holds one reader for the process.

    Args:
        engine: The app database engine.

    Returns:
        The quota reader.
    """
    with _READERS_LOCK:
        reader = _READERS.get(engine)
        if reader is None:
            reader = _READERS[engine] = _QuotaReader(engine)
        return reader


def import_error(provider: str, code: str, message: str, *, reconnect: bool = False) -> dict[str, Any]:
    """Build the typed result of an import that saved nothing.

    Args:
        provider: The provider slug.
        code: The error code.
        message: English text for the agent.
        reconnect: Whether the user must reconnect the connector.

    Returns:
        ``{"status": "error", "code", "provider", "message", "reconnect"}``.
    """
    return {"status": "error", "code": code, "provider": label(provider), "message": message, "reconnect": reconnect}


def save_import(
    engine: Engine,
    username: str,
    provider: str,
    name: str,
    rows: list[dict[str, Any]],
    column_schema: dict[str, Any],
    quota_store: JobStore | None = None,
) -> dict[str, Any]:
    """Save the rows that a chat import read as a library dataset.

    Args:
        engine: The app database engine.
        username: The user.
        provider: The provider slug, recorded as the dataset's source.
        name: The dataset name; cut to the library's bound.
        rows: The rows.
        column_schema: The column schema of the read.
        quota_store: The job store that the storage quota check reads; by default a reader on ``engine``.

    Returns:
        ``{"status": "queued", "tab", "dataset_id", "name", "provider", "row_count", "deduplicated",
        "untrusted"}``, or the typed error of the size or quota gate.
    """
    library = DatasetLibraryStore(engine, PostgresDatasetBlobStore(engine))
    try:
        record, deduped = save_rows_gated(
            quota_store if quota_store is not None else _quota_reader(engine),
            library,
            owner=username,
            name=name[:NAME_MAX_CHARS],
            source=provider,
            rows=rows,
            column_schema=column_schema,
        )
    except DomainError as error:
        # The backend English table lacks most dataset keys; the shared English catalog has them all.
        return import_error(provider, error.code, t_locale("en", error.code, **error.params))
    return {
        "status": "queued",
        "tab": {"kind": "data", "ref": record.id, "preview": True},
        "dataset_id": record.id,
        "name": record.name,
        "provider": label(provider),
        "row_count": record.row_count,
        "deduplicated": deduped,
        "untrusted": UNTRUSTED_NOTE,
    }
