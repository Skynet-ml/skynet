"""Routes that serve the bridge between an artifact page and Skynet (SKY-1049). [INTERNAL]

The page runs in a sandboxed frame with no token, no cookie and no API
origin. It posts a message to the host page, and the host calls these routes
for it. The Data block reads and writes the rows of the dataset the artifact
binds to. The Storage block keeps small JSON values for each artifact and
user.

Every route first checks that the caller owns the artifact, and answers 404
when not. The routes carry no ``agent`` tag: they serve the page, not the
generalist. The router has no routes while ``artifacts_enabled`` is off.

Hidden from the public Scalar reference.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ...config import settings
from ...storage.artifacts import (
    MAX_STORAGE_KEY_CHARS,
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactStorageLimitError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    is_json_storable,
    is_storable,
)
from ...storage.dataset_library import (
    DatasetBusyError,
    DatasetColumnLimitError,
    DatasetLibraryStore,
    DatasetRecord,
    DatasetRowConflictError,
    PostgresDatasetBlobStore,
    RowWrite,
    dataset_columns,
    row_revision,
)
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import dataset_owner, require_role
from ..errors import DomainError
from ..sharing_access import ShareRole, _normalize_username
from ._helpers import enforce_storage_quota

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
MAX_PAGE_ROWS = 500
# Each new column adds a null to every row, so one small call could grow a large
# dataset by many times; the file cap and the storage quota still apply after this.
MAX_NEW_COLUMNS = 20

ColumnName = Annotated[str, Field(min_length=1, max_length=255)]


# The body of ``POST /artifacts/{id}/bridge/data/read``.
class BridgeDataReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=100, ge=1, le=MAX_PAGE_ROWS, description="Rows in the page, at most 500.")
    offset: int = Field(default=0, ge=0, description="The index of the first row in the page.")


# One dataset row: its index, its revision and its values.
class BridgeRow(BaseModel):
    id: int = Field(description="The row index in the dataset.")
    rev: str = Field(description="The revision; send it back with a write to detect a conflict.")
    values: dict[str, Any]


# One page of the bound dataset.
class BridgeDataReadResponse(BaseModel):
    dataset_id: str
    columns: list[str]
    rows: list[BridgeRow]
    total: int
    offset: int
    limit: int


# New values for some columns of one row.
class BridgeRowWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=0, description="The row index in the dataset.")
    rev: str = Field(min_length=1, max_length=64, description="The revision the page read.")
    values: dict[ColumnName, Any] = Field(min_length=1, description="The column values to set.")


# The body of ``POST /artifacts/{id}/bridge/data/write_columns``.
class BridgeWriteColumnsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[BridgeRowWrite] = Field(min_length=1, max_length=MAX_PAGE_ROWS)


# The result of a column write.
class BridgeWriteColumnsResponse(BaseModel):
    written: int
    columns: list[str]
    created_columns: list[str]
    revs: dict[str, str] = Field(description="The new revision of each written row, by row index.")


# One stored value.
class BridgeStorageGetResponse(BaseModel):
    key: str
    found: bool
    value: Any = None


# The body of ``PUT /artifacts/{id}/bridge/storage``.
class BridgeStorageSetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=MAX_STORAGE_KEY_CHARS)
    value: Any = Field(default=None, description="Any JSON value. Null deletes the key.")


# The result of a storage write.
class BridgeStorageSetResponse(BaseModel):
    key: str
    bytes_used: int = Field(description="The bytes that the artifact's storage uses after the write.")


# The body and the result of ``PUT /artifacts/{id}/bridge/dataset``.
class BridgeDatasetBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(min_length=1, max_length=36)


def _not_found() -> DomainError:
    """Build the 404 that a missing or foreign artifact gets.

    Returns:
        The error.
    """
    return DomainError("artifacts.not_found", status=404)


def _unstorable() -> DomainError:
    """Build the 422 for text that holds a NUL or a lone surrogate.

    Returns:
        The error.
    """
    return DomainError("artifacts.text_unstorable", status=422)


def _dataset_not_found() -> DomainError:
    """Build the 404 for a dataset that does not exist for the caller.

    Returns:
        The error.
    """
    return DomainError("dataset.library.not_found", status=404)


def create_artifact_bridge_router(*, job_store: Any) -> APIRouter:
    """Build the bridge routes, or an empty router while ``artifacts_enabled`` is off.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact and dataset tables.

    Returns:
        The router.
    """
    router = APIRouter()
    if not settings.artifacts_enabled:
        return router
    artifacts = ArtifactStore(job_store.engine)
    datasets = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine))

    def _artifact(user: AuthenticatedUser, artifact_id: str) -> ArtifactRecord:
        """Load the caller's artifact.

        Args:
            user: The caller.
            artifact_id: The artifact.

        Returns:
            The artifact.

        Raises:
            DomainError: 404 when it does not exist for the caller.
        """
        try:
            return artifacts.get(user.username, artifact_id)
        except ArtifactNotFoundError:
            raise _not_found() from None

    def _bound_dataset(user: AuthenticatedUser, artifact_id: str, minimum: ShareRole) -> str:
        """Return the artifact's dataset after the caller's role on it passes.

        Args:
            user: The caller; must own the artifact.
            artifact_id: The artifact.
            minimum: The role the call needs on the dataset.

        Returns:
            The dataset id.

        Raises:
            DomainError: 404 for a foreign artifact; 409
                ``artifacts.bridge.no_dataset`` when none is bound or the bound
                dataset is gone or out of reach; 403 when the caller's role on
                the dataset is too low.
        """
        record = _artifact(user, artifact_id)
        if record.dataset_id is None:
            raise DomainError("artifacts.bridge.no_dataset", status=409)
        with Session(job_store.engine) as session:
            try:
                require_role(session, record.dataset_id, user, minimum)
            except DomainError as exc:
                # The binding has no foreign key, so a deleted dataset stays bound. As no
                # dataset, the chat asks for another one; as not found, nothing could.
                if exc.status_code != 404:
                    raise
                raise DomainError("artifacts.bridge.no_dataset", status=409) from None
        return record.dataset_id

    @router.post(
        "/artifacts/{artifact_id}/bridge/data/read",
        response_model=BridgeDataReadResponse,
        operation_id="artifact_bridge_data_read",
        summary="Read one page of the dataset an artifact binds to",
    )
    def data_read(artifact_id: str, body: BridgeDataReadRequest, user: AuthenticatedUserDep) -> BridgeDataReadResponse:
        """Read one page of rows of the bound dataset, with the column list.

        Args:
            artifact_id: The artifact.
            body: The limit and the offset.
            user: The caller; must own the artifact and be able to view the dataset.

        Returns:
            The page.

        Raises:
            DomainError: 404, 403 or 409 as :func:`_bound_dataset` says.
        """
        dataset_id = _bound_dataset(user, artifact_id, ShareRole.viewer)
        record = datasets.get_dataset(dataset_id)
        rows = datasets.get_rows(dataset_id)
        if record is None or rows is None:
            raise _dataset_not_found()
        page = rows[body.offset : body.offset + body.limit]
        return BridgeDataReadResponse(
            dataset_id=dataset_id,
            columns=dataset_columns(rows, record.column_schema),
            rows=[
                BridgeRow(id=body.offset + index, rev=row_revision(row), values=row) for index, row in enumerate(page)
            ],
            total=len(rows),
            offset=body.offset,
            limit=body.limit,
        )

    @router.post(
        "/artifacts/{artifact_id}/bridge/data/write_columns",
        response_model=BridgeWriteColumnsResponse,
        operation_id="artifact_bridge_data_write_columns",
        summary="Write columns of some rows of the dataset an artifact binds to",
    )
    def data_write_columns(
        artifact_id: str, body: BridgeWriteColumnsRequest, user: AuthenticatedUserDep
    ) -> BridgeWriteColumnsResponse:
        """Write one or more columns for a list of rows, all or nothing.

        Args:
            artifact_id: The artifact.
            body: The rows, each with its revision and new values.
            user: The caller; must own the artifact and the dataset.

        Returns:
            The written count, the columns, the new columns and the new revisions.

        Raises:
            DomainError: 404, 403 or 409 as :func:`_bound_dataset` says; 409
                ``artifacts.bridge.conflict`` with the row's current value
                when it changed after the read; 409 ``artifacts.bridge.busy``
                while another write holds the dataset; 422 for unstorable text.
        """
        dataset_id = _bound_dataset(user, artifact_id, ShareRole.owner)
        # Postgres JSON cannot hold a NUL or a lone surrogate, and the rows are saved
        # before the metadata, so such text must fail before the write.
        if not all(is_json_storable(row.values) for row in body.rows):
            raise _unstorable()
        writes = [RowWrite(row_id=row.id, rev=row.rev, values=row.values) for row in body.rows]

        def gate(record: DatasetRecord, byte_size: int, stored_bytes: int) -> None:
            """Refuse a write that takes the dataset over the file cap or its owner over the quota.

            Args:
                record: The dataset before the write.
                byte_size: The raw size after the write.
                stored_bytes: The stored size after the write.

            Raises:
                DomainError: 413 over the per-file cap; 409 over the storage budget.
            """
            if stored_bytes > settings.dataset_max_file_bytes:
                raise DomainError(
                    "dataset.library.too_large",
                    status=413,
                    max_mb=round(settings.dataset_max_file_bytes / (1024 * 1024), 1),
                )
            growth = byte_size - record.byte_size
            if growth > 0:
                enforce_storage_quota(job_store, record.owner_username, incoming_bytes=growth)

        try:
            result = datasets.write_columns(dataset_id, writes, gate, max_new_columns=MAX_NEW_COLUMNS)
        except DatasetBusyError:
            raise DomainError("artifacts.bridge.busy", status=409) from None
        except DatasetColumnLimitError:
            raise DomainError("artifacts.bridge.too_many_columns", status=422, max=MAX_NEW_COLUMNS) from None
        except DatasetRowConflictError as exc:
            raise DomainError(
                "artifacts.bridge.conflict", status=409, row_id=exc.row_id, current=exc.current, rev=exc.rev
            ) from None
        if result is None:
            raise _dataset_not_found()
        _, columns, created, revs = result
        try:
            artifacts.mark_label_write(user.username, artifact_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        return BridgeWriteColumnsResponse(
            written=len(writes),
            columns=columns,
            created_columns=created,
            revs={str(row_id): rev for row_id, rev in revs.items()},
        )

    @router.get(
        "/artifacts/{artifact_id}/bridge/storage",
        response_model=BridgeStorageGetResponse,
        operation_id="artifact_bridge_storage_get",
        summary="Read one stored value of an artifact",
    )
    def storage_get(
        artifact_id: str,
        user: AuthenticatedUserDep,
        key: Annotated[str, Query(min_length=1, max_length=MAX_STORAGE_KEY_CHARS)],
    ) -> BridgeStorageGetResponse:
        """Read one value that the page stored for the caller.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.
            key: The key.

        Returns:
            Whether the key exists, and its value.

        Raises:
            DomainError: 404 when the artifact is not the caller's.
        """
        try:
            found, value = artifacts.storage_get(user.username, artifact_id, key)
        except ArtifactNotFoundError:
            raise _not_found() from None
        return BridgeStorageGetResponse(key=key, found=found, value=value)

    @router.put(
        "/artifacts/{artifact_id}/bridge/storage",
        response_model=BridgeStorageSetResponse,
        operation_id="artifact_bridge_storage_set",
        summary="Store one JSON value of an artifact",
    )
    def storage_set(
        artifact_id: str, body: BridgeStorageSetRequest, user: AuthenticatedUserDep
    ) -> BridgeStorageSetResponse:
        """Store one JSON value for the caller; null deletes the key.

        Args:
            artifact_id: The artifact.
            body: The key and the value.
            user: The caller; must own the artifact.

        Returns:
            The key and the bytes that the artifact's storage uses.

        Raises:
            DomainError: 404 when the artifact is not the caller's; 413
                ``artifacts.bridge.storage_key_too_large`` above 256 KB or
                ``artifacts.bridge.storage_full`` above 5 MB; 422 for
                unstorable text.
        """
        try:
            used = artifacts.storage_set(user.username, artifact_id, body.key, body.value)
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactStorageLimitError as exc:
            code = "artifacts.bridge.storage_key_too_large" if exc.limit == "key" else "artifacts.bridge.storage_full"
            raise DomainError(code, status=413) from None
        return BridgeStorageSetResponse(key=body.key, bytes_used=used)

    @router.put(
        "/artifacts/{artifact_id}/bridge/dataset",
        response_model=BridgeDatasetBinding,
        operation_id="artifact_bridge_bind_dataset",
        summary="Bind an artifact to one of the caller's datasets",
    )
    def bind_dataset(artifact_id: str, body: BridgeDatasetBinding, user: AuthenticatedUserDep) -> BridgeDatasetBinding:
        """Bind the artifact to a dataset that the caller owns.

        Args:
            artifact_id: The artifact.
            body: The dataset.
            user: The caller; must own the artifact and the dataset.

        Returns:
            The bound dataset.

        Raises:
            DomainError: 404 when the artifact or the dataset is not the caller's.
        """
        _artifact(user, artifact_id)
        if not is_storable(body.dataset_id):
            raise _dataset_not_found()
        with Session(job_store.engine) as session:
            if dataset_owner(session, body.dataset_id) != _normalize_username(user.username):
                raise _dataset_not_found()
        try:
            record = artifacts.bind_dataset(user.username, artifact_id, body.dataset_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        return BridgeDatasetBinding(dataset_id=record.dataset_id or body.dataset_id)

    return router
