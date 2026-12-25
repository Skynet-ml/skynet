"""Routes that serve the bridge between an artifact page and Skynet (SKY-1049). [INTERNAL]

The page runs in a sandboxed frame with no token, no cookie and no API
origin. It posts a message to the host page, and the host calls these routes
for it. The Data block reads and writes the rows of the dataset the artifact
binds to. The Storage block keeps small JSON values for each artifact and
user. The Model block (SKY-1050) runs paid model calls on the artifact's own
budget, which the user caps in the chat, and estimates their cost for free.

Every route first checks that the caller owns the artifact, and answers 404
when not. The routes carry no ``agent`` tag: they serve the page, not the
generalist.

A background job of the artifact (SKY-1053) calls the Data, Storage and
Model routes with its own scoped token, ``skyj_…``. The token works only for
its own artifact, and only while the job runs. The page starts, stops and
lists the artifact's jobs through the ``jobs`` routes.

The Connectors block (SKY-1052) runs a read tool of a connector that the
user connected, with the credential the broker loads here; the page never
sees it. The first call for each connector answers ``connector_grant_needed``
until the user allows that connector for the artifact in the chat. On the
Mac the tool runs on hosted, through the hosted MCP proxy (SKY-1240).

Hidden from the public Scalar reference.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from ...billing.artifact_budget import (
    DEFAULT_CAP_CENTS,
    CapReachedError,
    ModelRoute,
    call_model,
    estimate,
    has_funds,
    set_cap,
)
from ...billing.budget_amounts import MAX_CENTS
from ...billing.budgets import AccountFundsError, BudgetError, BudgetService, OperationSnapshot
from ...billing.operation_pricing import UnpricedOperationError
from ...billing.runtime import UsagePendingError
from ...config import settings
from ...connectors import registry
from ...connectors.dataset_mcp import PREVIEW_TOOL
from ...connectors.pruning import browse_importable
from ...connectors.transport import label
from ...connectors.vault import ConnectorVault
from ...storage.artifacts import (
    JOB_TOKEN_PREFIX,
    MAX_STORAGE_KEY_CHARS,
    ArtifactBindingRecord,
    ArtifactJobStore,
    ArtifactNotFoundError,
    ArtifactStorageLimitError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    is_json_storable,
    is_storable,
    job_view,
    make_storable,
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
from ..auth import AuthenticatedUser, get_authenticated_user, require_account
from ..dataset_access import dataset_owner, require_role
from ..errors import DomainError
from ..sharing_access import ShareRole, _normalize_username
from ._helpers import enforce_storage_quota
from .artifact_jobs import (
    MAX_ARTIFACT_ID_CHARS,
    ArtifactJobResponse,
    ArtifactJobSpec,
    ArtifactJobStartRequest,
    list_jobs,
    model_route,
    start_job,
    stop_job,
)
from .connectors import HubPreviewResponse, connector_secret, hosted_browse, hosted_connection, hosted_dataset_tool
from .execution_budgets import budget_http_error

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def get_bridge_user(
    request: Request, artifact_id: str, authorization: str | None = Header(default=None)
) -> AuthenticatedUser:
    """Authenticate a bridge call: a running job's scoped token, or the normal sign-in.

    Args:
        request: The request; its app holds the job store.
        artifact_id: The artifact in the route's path.
        authorization: The HTTP Authorization header.

    Returns:
        The job's owner for a job token, else the signed-in user.

    Raises:
        DomainError: 401 ``artifacts.jobs.token_invalid`` for a job token
            that is wrong or whose job ended; 403 ``artifacts.jobs.token_scope``
            when the job belongs to another artifact; 401
            ``auth.account_not_found`` when the job's owner has no account;
            else as :func:`get_authenticated_user` says.
    """
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not (authorization or "").startswith("Bearer ") or not token.startswith(JOB_TOKEN_PREFIX):
        return get_authenticated_user(request, authorization)
    job = ArtifactJobStore(request.app.state.job_store.engine).for_token(token)
    if job is None:
        raise DomainError("artifacts.jobs.token_invalid", status=401)
    if job.artifact_id != artifact_id:
        raise DomainError("artifacts.jobs.token_scope", status=403)
    # A job outlives the sign-in that started it; a deleted account must lose its jobs' access too.
    require_account(request, job.username)
    # No monthly-active-user check: the owner passed it to start the job, and a job
    # lives at most MAX_JOB_SECONDS, so a full month must not stop it halfway.
    request.state.auth_channel = "artifact_job"
    request.state.artifact_job_id = job.id
    return AuthenticatedUser(username=job.username, role="user", groups=())


BridgeUserDep = Annotated[AuthenticatedUser, Depends(get_bridge_user)]
logger = logging.getLogger(__name__)


class _JobBudgetService(BudgetService):
    """A budget ledger that keeps each usage record it reserves on one job (SKY-1053).

    A job's cost is the sum of its own records, so a model call that the job
    makes through the bridge must add its record too.
    """

    def __init__(self, *, engine: Any, job_id: str) -> None:
        """Bind the ledger to the job.

        Args:
            engine: The database.
            job_id: The job that makes the calls.
        """
        super().__init__(engine=engine)
        self._job_id = job_id

    def reserve(self, *args: Any, **kwargs: Any) -> OperationSnapshot:
        """Reserve one operation and keep its record on the job.

        Args:
            *args: The arguments of :meth:`BudgetService.reserve`.
            **kwargs: The arguments of :meth:`BudgetService.reserve`.

        Returns:
            The reserved operation.
        """
        operation = super().reserve(*args, **kwargs)
        try:
            ArtifactJobStore(self.engine).record_operation(self._job_id, operation.id)
        except Exception:  # isolation boundary: a missed record only lowers the shown cost; the call is paid
            logger.warning("Artifact job %s could not keep usage record %s", self._job_id, operation.id, exc_info=True)
        return operation


MAX_PAGE_ROWS = 500
# Each new column adds a null to every row, so one small call could grow a large
# dataset by many times; the file cap and the storage quota still apply after this.
MAX_NEW_COLUMNS = 20

ColumnName = Annotated[str, Field(min_length=1, max_length=255)]
# Bounds of one Model block call: the prompt size and the output limit also
# bound the reservation the protected dispatch makes for it.
MAX_PROMPT_CHARS = 100_000
MAX_OUTPUT_TOKENS = 4096
MAX_ESTIMATE_ROWS = 100_000
ModelName = Annotated[str, Field(min_length=1, max_length=200, description="The exact provider/model slug.")]
ConnectorSlug = Annotated[str, Field(min_length=1, max_length=64, description="The connector's provider slug.")]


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


# The body of ``POST /artifacts/{id}/bridge/model/call``.
class BridgeModelCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: ModelName
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS, description="The user message.")
    max_tokens: int = Field(default=1024, ge=1, le=MAX_OUTPUT_TOKENS, description="The output limit of the call.")


# The answer of one model call and the budget after it.
class BridgeModelCallResponse(BaseModel):
    text: str
    spent_cents: int = Field(description="The spend against the artifact's cap, in cents.")
    cap_cents: int


# The body of ``POST /artifacts/{id}/bridge/model/estimate``.
class BridgeModelEstimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: ModelName
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS, description="The prompt of one row.")
    rows: int = Field(default=1, ge=1, le=MAX_ESTIMATE_ROWS, description="The number of calls.")
    max_tokens: int = Field(default=1024, ge=1, le=MAX_OUTPUT_TOKENS, description="The output limit of one call.")


# A cost range for a number of calls.
class BridgeModelEstimateResponse(BaseModel):
    low_cents: int
    high_cents: int = Field(description="The most the calls can cost.")
    byok: bool = Field(description="True when the calls run on the caller's own key, with no Skynet model fee.")


# The body of ``PUT /artifacts/{id}/bridge/budget``.
class BridgeBudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cap_cents: int = Field(ge=1, le=MAX_CENTS, description="The most the artifact's model calls may spend.")


# The cap of an artifact's budget and the spend against it.
class BridgeBudgetResponse(BaseModel):
    cap_cents: int
    spent_cents: int


# The body of ``POST /artifacts/{id}/bridge/connectors/call``. Only the read tools of
# the connector contract are open to a page; the import and write paths are not.
class BridgeConnectorCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector: ConnectorSlug
    tool: Literal["browse", "preview"]
    args: dict[str, Any] = Field(default_factory=dict, description="The tool's arguments.")


# The arguments of the ``browse`` tool.
class BridgeBrowseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: str = Field(default="", max_length=2048)
    search: str = Field(default="", max_length=200)


# The arguments of the ``preview`` tool.
class BridgePreviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str = Field(min_length=1, max_length=2048)


# The result of one connector tool call.
class BridgeConnectorCallResponse(BaseModel):
    result: Any


# The body and the result of ``PUT /artifacts/{id}/bridge/connectors/grant``.
class BridgeConnectorGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connector: ConnectorSlug


# The free price catalog read answers fast; a slow catalog must not hold a request thread for minutes.
CATALOG_TIMEOUT_SECONDS = 10.0
# The catalog reader assumes the catalog's shape, so a body that is not JSON or
# has the wrong shape fails with one of these; each is a catalog failure.
CATALOG_ERRORS = (httpx.HTTPError, json.JSONDecodeError, AttributeError, TypeError)


def _client(timeout: float | None = None) -> httpx.Client:
    """Build the transport for the provider and its price catalog.

    Args:
        timeout: The timeout in seconds, or None for the model call timeout.

    Returns:
        A client that ignores proxy settings.
    """
    return httpx.Client(timeout=settings.lm_request_timeout_seconds if timeout is None else timeout, trust_env=False)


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
    """Build the bridge routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact and dataset tables.

    Returns:
        The router.
    """
    router = APIRouter()
    artifacts = ArtifactStore(job_store.engine)
    datasets = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine))
    vault = ConnectorVault(job_store.engine)

    def _artifact(user: AuthenticatedUser, artifact_id: str) -> ArtifactBindingRecord:
        """Load what the caller's artifact binds to once its setup stage, if any, is confirmed.

        Args:
            user: The caller.
            artifact_id: The artifact.

        Returns:
            The dataset and the budget of the artifact.

        Raises:
            DomainError: 404 when it does not exist for the caller, or while
                the setup stage of a shared UI is pending.
        """
        try:
            return artifacts.bindings_after_setup(user.username, artifact_id)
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
    def data_read(artifact_id: str, body: BridgeDataReadRequest, user: BridgeUserDep) -> BridgeDataReadResponse:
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
        artifact_id: str, body: BridgeWriteColumnsRequest, user: BridgeUserDep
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
        user: BridgeUserDep,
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
            DomainError: 404 when the artifact is not the caller's, or while
                its setup stage is pending.
        """
        try:
            artifacts.require_setup_done(user.username, artifact_id)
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
    def storage_set(artifact_id: str, body: BridgeStorageSetRequest, user: BridgeUserDep) -> BridgeStorageSetResponse:
        """Store one JSON value for the caller; null deletes the key.

        Args:
            artifact_id: The artifact.
            body: The key and the value.
            user: The caller; must own the artifact.

        Returns:
            The key and the bytes that the artifact's storage uses.

        Raises:
            DomainError: 404 when the artifact is not the caller's, or while
                its setup stage is pending; 413
                ``artifacts.bridge.storage_key_too_large`` above 256 KB or
                ``artifacts.bridge.storage_full`` above 5 MB; 422 for
                unstorable text.
        """
        try:
            artifacts.require_setup_done(user.username, artifact_id)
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

    def _route(user: AuthenticatedUser, model: str) -> tuple[str, ModelRoute]:
        """Pick the caller's key for a model call, as the other direct model routes do.

        Args:
            user: The caller.
            model: The model the page asks for.

        Returns:
            The exact model slug and the route.
        """
        return model_route(job_store.engine, user.username, model)

    def _estimate_or_none(route: ModelRoute, model: str, prompt: str, max_tokens: int) -> dict[str, Any] | None:
        """Estimate one call for the budget question, or None when the price is unknown.

        Args:
            route: The caller's route.
            model: The exact model slug.
            prompt: The prompt.
            max_tokens: The output limit.

        Returns:
            The range, or None; the question still shows without it.
        """
        try:
            with _client(CATALOG_TIMEOUT_SECONDS) as client:
                result = estimate(route=route, model=model, prompt=prompt, max_tokens=max_tokens, rows=1, client=client)
        except (UnpricedOperationError, *CATALOG_ERRORS):
            return None
        return {"low_cents": result.low_cents, "high_cents": result.high_cents, "byok": result.byok}

    @router.post(
        "/artifacts/{artifact_id}/bridge/model/call",
        response_model=BridgeModelCallResponse,
        operation_id="artifact_bridge_model_call",
        summary="Run one paid model call on the artifact's budget",
    )
    def model_call(
        artifact_id: str, body: BridgeModelCallRequest, request: Request, user: BridgeUserDep
    ) -> BridgeModelCallResponse:
        """Reserve, send and settle one model call on the artifact's budget.

        Args:
            artifact_id: The artifact.
            body: The model, the prompt and the output limit.
            request: The request; it names the job when a job token makes the call.
            user: The caller; must own the artifact. The budget is the caller's.

        Returns:
            The answer text and the budget after the call.

        Raises:
            DomainError: 404 for a foreign artifact; 409
                ``artifacts.bridge.budget_needed`` with the default cap and an
                estimate when the artifact has no budget; 402
                ``artifacts.bridge.cap_reached`` with the spend and the cap
                when the call does not fit; 402 ``billing.insufficient_funds``
                with an empty wallet; 422 for an unknown or unpriced model;
                424 while usage awaits settlement; 502 on a provider failure.
        """
        record = _artifact(user, artifact_id)
        model, route = _route(user, body.model)
        if record.budget_id is None:
            if not has_funds(job_store.engine, user.username):
                raise DomainError("billing.insufficient_funds", status=402)
            raise DomainError(
                "artifacts.bridge.budget_needed",
                status=409,
                default_cap_cents=DEFAULT_CAP_CENTS,
                estimate=_estimate_or_none(route, model, body.prompt, body.max_tokens),
            )
        job_id = getattr(request.state, "artifact_job_id", None)
        service = (
            BudgetService(engine=job_store.engine)
            if job_id is None
            else _JobBudgetService(engine=job_store.engine, job_id=job_id)
        )
        try:
            with _client() as client:
                answer = call_model(
                    service,
                    username=user.username,
                    budget_id=record.budget_id,
                    route=route,
                    model=model,
                    prompt=body.prompt,
                    max_tokens=body.max_tokens,
                    client=client,
                )
        except CapReachedError as error:
            raise DomainError(
                "artifacts.bridge.cap_reached", status=402, spent_cents=error.spent_cents, cap_cents=error.cap_cents
            ) from None
        except AccountFundsError:
            raise DomainError("billing.insufficient_funds", status=402) from None
        except BudgetError as error:
            raise budget_http_error(error) from error
        except UnpricedOperationError:
            raise DomainError("artifacts.bridge.model_unpriced", status=422) from None
        except CATALOG_ERRORS:
            # The dispatch reads the price catalog before it reserves; a malformed catalog fails there.
            raise DomainError("artifacts.bridge.model_failed", status=502) from None
        except UsagePendingError:
            raise DomainError("artifacts.bridge.model_pending", status=424) from None
        if answer.result.status in {402, 403}:
            raise DomainError("artifacts.bridge.model_refused", status=502)
        if answer.result.status >= 400:
            raise DomainError("artifacts.bridge.model_failed", status=502)
        return BridgeModelCallResponse(
            text=make_storable(answer.text), spent_cents=answer.state.spent_cents, cap_cents=answer.state.cap_cents
        )

    @router.post(
        "/artifacts/{artifact_id}/bridge/model/estimate",
        response_model=BridgeModelEstimateResponse,
        operation_id="artifact_bridge_model_estimate",
        summary="Estimate the cost of model calls with no paid call",
    )
    def model_estimate(
        artifact_id: str, body: BridgeModelEstimateRequest, user: BridgeUserDep
    ) -> BridgeModelEstimateResponse:
        """Estimate the cost of one call for each of a number of rows.

        Args:
            artifact_id: The artifact.
            body: The model, the prompt of one row, the rows and the output limit.
            user: The caller; must own the artifact.

        Returns:
            The cost range in cents.

        Raises:
            DomainError: 404 for a foreign artifact; 422 for an unknown or
                unpriced model; 502 when the price catalog is unavailable.
        """
        _artifact(user, artifact_id)
        model, route = _route(user, body.model)
        try:
            with _client(CATALOG_TIMEOUT_SECONDS) as client:
                result = estimate(
                    route=route,
                    model=model,
                    prompt=body.prompt,
                    max_tokens=body.max_tokens,
                    rows=body.rows,
                    client=client,
                )
        except UnpricedOperationError:
            raise DomainError("artifacts.bridge.model_unpriced", status=422) from None
        except CATALOG_ERRORS:
            raise DomainError("artifacts.bridge.model_failed", status=502) from None
        return BridgeModelEstimateResponse(low_cents=result.low_cents, high_cents=result.high_cents, byok=result.byok)

    @router.put(
        "/artifacts/{artifact_id}/bridge/budget",
        response_model=BridgeBudgetResponse,
        operation_id="artifact_bridge_set_budget",
        summary="Set or raise the budget cap of an artifact",
    )
    def set_budget(artifact_id: str, body: BridgeBudgetRequest, user: AuthenticatedUserDep) -> BridgeBudgetResponse:
        """Create the artifact's budget with a cap, or change its cap.

        The chat card calls this when the user answers the budget question
        or raises the cap. The page cannot: the frame bridge has no method
        for it, so a page never sets or raises its own cap.

        Args:
            artifact_id: The artifact.
            body: The cap.
            user: The caller; must own the artifact. The budget is the caller's.

        Returns:
            The cap and the spend against it.

        Raises:
            DomainError: 404 for a foreign artifact; 402
                ``billing.insufficient_funds`` with an empty wallet; 409 when
                the budget changed at the same time.
        """
        _artifact(user, artifact_id)
        try:
            state = set_cap(
                BudgetService(engine=job_store.engine), artifacts, user.username, artifact_id, body.cap_cents
            )
        except ArtifactNotFoundError:
            raise _not_found() from None
        except AccountFundsError:
            raise DomainError("billing.insufficient_funds", status=402) from None
        except BudgetError as error:
            raise budget_http_error(error) from error
        return BridgeBudgetResponse(cap_cents=state.cap_cents, spent_cents=state.spent_cents)

    @router.post(
        "/artifacts/{artifact_id}/bridge/connectors/call",
        response_model=BridgeConnectorCallResponse,
        operation_id="artifact_bridge_connector_call",
        summary="Run one read tool of a connector the user allowed for the artifact",
    )
    def connector_call(
        artifact_id: str, body: BridgeConnectorCallRequest, user: AuthenticatedUserDep
    ) -> BridgeConnectorCallResponse:
        """Run one read tool of the caller's connector, with the caller's stored credential.

        Args:
            artifact_id: The artifact.
            body: The connector, the tool and its arguments.
            user: The caller; must own the artifact. The connector and the grant are the caller's.

        Returns:
            The tool's result: the listing for ``browse``, the first rows for ``preview``.

        Raises:
            DomainError: 404 for a foreign artifact or an unknown connector;
                422 ``artifacts.bridge.connector_bad_args`` for bad arguments;
                409 ``artifacts.bridge.connector_grant_needed`` with the
                connector name and the tool until the caller allows the
                connector for this artifact, connected or not; then 409
                ``connectors.not_connected`` with the connector name when the
                caller has not connected it. A provider failure keeps its
                connector code.
        """
        _artifact(user, artifact_id)
        module = registry.get_provider(body.connector)
        try:
            args = (BridgeBrowseArgs if body.tool == "browse" else BridgePreviewArgs).model_validate(body.args)
        except ValidationError:
            raise DomainError("artifacts.bridge.connector_bad_args", status=422, tool=body.tool) from None
        # The grant comes before the credential: a page with no grant must not learn which
        # connectors the user connected, and must not make the vault refresh a token.
        try:
            granted = artifacts.connector_granted(user.username, artifact_id, body.connector)
        except ArtifactNotFoundError:
            raise _not_found() from None
        if not granted:
            raise DomainError(
                "artifacts.bridge.connector_grant_needed",
                status=409,
                connector=body.connector,
                connector_name=label(body.connector),
                tool=body.tool,
            )
        connection = hosted_connection(job_store.engine, user.username, body.connector)
        if connection is not None:
            # A Mac without its own credential for the provider (SKY-1240): hosted runs the tool.
            if isinstance(args, BridgeBrowseArgs):
                arguments = {"path": args.location, "query": args.search}
                rows, truncated, _ = hosted_browse(
                    job_store.engine, user.username, connection, body.connector, arguments
                )
                return BridgeConnectorCallResponse(result={"entries": rows, "truncated": truncated})
            payload = hosted_dataset_tool(
                job_store.engine, user.username, connection, body.connector, PREVIEW_TOOL, {"ref": args.ref}
            )
            return BridgeConnectorCallResponse(result=HubPreviewResponse.model_validate(payload).model_dump())
        secret = connector_secret(vault, user.username, body.connector)
        if isinstance(args, BridgeBrowseArgs):
            entries = browse_importable(module, secret, args.location, args.search)
            return BridgeConnectorCallResponse(result={"entries": [vars(entry) for entry in entries]})
        # Only the preview contract's fields reach the page, as on the connectors hub.
        preview = HubPreviewResponse.model_validate(module.preview(secret, args.ref))
        return BridgeConnectorCallResponse(result=preview.model_dump())

    @router.put(
        "/artifacts/{artifact_id}/bridge/connectors/grant",
        response_model=BridgeConnectorGrant,
        operation_id="artifact_bridge_grant_connector",
        summary="Allow an artifact to use one of the caller's connectors",
    )
    def grant_connector(
        artifact_id: str, body: BridgeConnectorGrant, user: AuthenticatedUserDep
    ) -> BridgeConnectorGrant:
        """Keep the caller's allow for the artifact to use one connector.

        The chat card calls this when the user allows the connector. The page
        cannot: the frame bridge has no method for it, so a page never grants
        itself a connector.

        Args:
            artifact_id: The artifact.
            body: The connector.
            user: The caller; must own the artifact. The grant is the caller's.

        Returns:
            The allowed connector.

        Raises:
            DomainError: 404 for a foreign artifact or an unknown connector.
        """
        _artifact(user, artifact_id)
        registry.get_provider(body.connector)
        try:
            artifacts.grant_connector(user.username, artifact_id, body.connector)
        except ArtifactNotFoundError:
            raise _not_found() from None
        return BridgeConnectorGrant(connector=body.connector)

    @router.post(
        "/artifacts/{artifact_id}/bridge/jobs",
        status_code=202,
        response_model=ArtifactJobResponse,
        operation_id="artifact_bridge_job_start",
        summary="Start a background job of the artifact",
    )
    def bridge_job_start(artifact_id: str, body: ArtifactJobSpec, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Queue a job of this artifact and return its id at once.

        A frame start names no chat, so the job's notice goes to the chat that
        made the artifact (SKY-1111). When that chat is deleted, the job writes
        no notice; the artifact's own job list still shows it.

        Args:
            artifact_id: The artifact; the job always belongs to it.
            body: The kind and the kind's fields.
            user: The caller; must own the artifact.

        Returns:
            The queued job.
        """
        # A path id longer than the request field allows would fail validation as a 500;
        # no artifact has such an id.
        if len(artifact_id) > MAX_ARTIFACT_ID_CHARS:
            raise _not_found()
        request = ArtifactJobStartRequest(artifact_id=artifact_id, **body.model_dump())
        return ArtifactJobResponse(**job_view(start_job(job_store.engine, user, request)))

    @router.get(
        "/artifacts/{artifact_id}/bridge/jobs",
        response_model=list[ArtifactJobResponse],
        operation_id="artifact_bridge_job_list",
        summary="List the background jobs of the artifact",
    )
    def bridge_job_list(artifact_id: str, user: AuthenticatedUserDep) -> list[ArtifactJobResponse]:
        """List this artifact's jobs, newest first.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.

        Returns:
            The jobs.
        """
        return [ArtifactJobResponse(**job_view(record)) for record in list_jobs(job_store.engine, user, artifact_id)]

    @router.post(
        "/artifacts/{artifact_id}/bridge/jobs/{job_id}/stop",
        response_model=ArtifactJobResponse,
        operation_id="artifact_bridge_job_stop",
        summary="Stop a background job of the artifact",
    )
    def bridge_job_stop(artifact_id: str, job_id: str, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Stop one of this artifact's jobs; a job of another artifact is not found.

        Args:
            artifact_id: The artifact.
            job_id: The job.
            user: The caller; must own the job.

        Returns:
            The job after the call.
        """
        return ArtifactJobResponse(**job_view(stop_job(job_store.engine, user, job_id, artifact_id)))

    return router
