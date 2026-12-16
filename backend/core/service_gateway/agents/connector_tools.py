"""Read and save a chat's dataset import in the user's library (SKY-1242).

Each connector provider that this process holds a credential for gives the
chat its ``dataset_browse``, ``dataset_preview`` and ``dataset_read`` tools and
one ``<provider>_import`` tool (:mod:`.mcp_connector_tools`). The import reads
the whole item once, with the reader of ``dataset_read``, and saves the rows
here, through the same size and storage quota gate as the import dialogs. Its
result carries a Data tab request, and the chat opens that dataset's Data tab
as a preview.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ...api.errors import DomainError
from ...api.routers.dataset_library import save_rows_gated
from ...connectors import huggingface as hf
from ...connectors import registry
from ...connectors.credentials import connector_secret
from ...connectors.dataset_mcp import (
    _RECONNECT_CODES,
    PROVIDERS,
    UNTRUSTED_NOTE,
    _check_ref,
    _hf_split,
    _hf_token,
    _mark_needs_auth,
)
from ...connectors.transport import label
from ...connectors.vault import ConnectorVault
from ...i18n import t_locale
from ...storage import JobStore, RemoteDBJobStore
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import UserConnectorModel
from ...storage.shard_map import ShardMap

logger = logging.getLogger(__name__)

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


def linked_providers(engine: Engine, username: str) -> frozenset[str]:
    """List the connector providers whose credential this process holds for a user.

    On hosted that is the account's vault; on the Mac it is the local
    ``user_connectors`` table, which holds a pasted key or a localhost database
    that hosted never sees.

    Args:
        engine: The database engine that holds ``user_connectors``.
        username: The user.

    Returns:
        The provider slugs that have dataset tools.
    """
    with Session(engine) as session:
        rows = session.scalars(select(UserConnectorModel.provider).where(UserConnectorModel.username == username))
        return frozenset(provider for provider in rows if provider in PROVIDERS)


def _read_item(engine: Engine, username: str, provider: str, ref: str) -> tuple[list[dict[str, Any]], dict, str]:
    """Read every row of one item once, with the provider reader of ``dataset_read``.

    Args:
        engine: The database engine that holds ``user_connectors``.
        username: The user.
        provider: The provider slug.
        ref: A file ref from ``dataset_browse``.

    Returns:
        The rows, the column schema and the provider's default dataset name.

    Raises:
        DomainError: The provider's typed failures, and 422 ``connectors.invalid_ref`` for a bad ref.
    """
    vault = ConnectorVault(engine)
    ref = _check_ref(ref)
    if provider == hf.PROVIDER:
        repo_id, config, split = _hf_split(ref)
        rows, column_schema = hf.import_split(_hf_token(vault, username), repo_id, config, split)
        return rows, column_schema, f"{repo_id} · {split}"
    return registry.get_provider(provider).import_ref(connector_secret(vault, username, provider), ref)


def import_item(engine: Engine, username: str, provider: str, ref: str, name: str) -> dict[str, Any]:
    """Read one item in process, in one unpaged read, and save it as a library dataset.

    One read keeps the rows of one version of the item, in one order, and
    keeps a row of any width, as the import dialogs do.

    Args:
        engine: The database engine that holds ``user_connectors`` and the dataset library.
        username: The user.
        provider: The provider slug.
        ref: A file ref from ``dataset_browse``.
        name: The dataset name; empty for the provider's default name.

    Returns:
        The queued result of :func:`save_import`, or a typed error. A dead
        credential also marks the dataset connection ``needs_auth``, as a
        dataset tool call does.
    """
    try:
        rows, column_schema, default_name = _read_item(engine, username, provider, ref)
    except DomainError as error:
        reconnect = error.code in _RECONNECT_CODES
        # The backend English table lacks most connector keys; the shared English catalog has them all.
        message = t_locale("en", error.code, **error.params)
        if reconnect:
            _mark_needs_auth(engine, username, provider)
            message = f"{message} Ask the user to reconnect {label(provider)} in Settings, Connectors."
        return import_error(provider, error.code, message, reconnect=reconnect)
    except Exception as error:
        # A provider refuses a bad ref with a DomainError, so any other error is
        # a provider fault. Its text can quote the credential, so only its type
        # goes to the log and the model gets the generic error.
        logger.warning("The %s chat import failed: %s", provider, type(error).__name__)
        fault = DomainError("connectors.unreachable", status=502, provider=label(provider))
        return import_error(provider, fault.code, t_locale("en", fault.code, **fault.params))
    return save_import(engine, username, provider, name or default_name, rows, column_schema)
