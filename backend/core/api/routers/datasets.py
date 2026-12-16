"""Routes for dataset profiling, split-plan recommendations, and demo samples. [INTERNAL]

``POST /datasets/profile`` — inspect the uploaded rows and return a
``DatasetProfile`` plus a recommended ``SplitPlan``. Purely advisory:
the caller either accepts the plan's fractions on the subsequent
``/run`` or ``/grid-search`` submission, or overrides them manually.

``GET /datasets/samples`` / ``POST /datasets/samples/{id}/stage`` —
curated demo datasets the agent can stage into the wizard in one step
so non-technical users can try the product end-to-end with zero setup.

``POST /datasets/column-roles`` — validate a proposed column-role map
and return a ``wizard_state`` patch so the agent can configure column
roles on the user's behalf.

``GET /datasets/rows-for-agent`` — the first few rows of the staged or
saved library dataset, each value cut short, so the Metric screen's agent writes the metric from real values.

``POST /datasets/request-upload`` — agent-callable signal that the chat
UI should render an inline upload card so the user can attach a dataset
file. Stateless; the upload itself is handled client-side.

All endpoints are hidden from the public Scalar reference (none are in
``_SCALAR_PUBLIC_PATHS``) — they exist to support the in-app wizard.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...i18n import SAMPLE_DATASETS
from ...models import (
    MIN_PAIRS_FOR_HELD_OUT,
    ProfileDatasetRequest,
    ProfileDatasetResponse,
    ValidateDatasetRequest,
    ValidateDatasetResponse,
)
from ...service_gateway.datasets.planner import recommend_split
from ...service_gateway.datasets.profiler import profile_dataset
from ...service_gateway.datasets.split_counts import split_counts
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import ShareRole, require_role
from ..errors import DomainError

_SAMPLE_PREVIEW_ROWS = 3
# The agent needs a few real values to score, not the dataset: a long cell
# (an essay, an inline image) would fill the turn's context (SKY-752).
_AGENT_ROWS = 3
_AGENT_VALUE_CHARS = 300
# A wide table fills the context through its columns, not its cells, so the
# columns, their names and the whole answer have caps too.
_AGENT_COLUMNS = 30
_AGENT_COLUMN_NAME_CHARS = 80
_AGENT_TOTAL_CHARS = 12_000


class SampleDatasetSummary(BaseModel):
    """Metadata for one curated sample in the ``GET /datasets/samples`` list."""

    sample_id: str
    name: str
    description: str
    task_type: str
    row_count: int
    columns: list[str]


class SampleDatasetListResponse(BaseModel):
    """Envelope for ``GET /datasets/samples`` — the catalog of bundled samples."""

    samples: list[SampleDatasetSummary]


class SampleDatasetStageResponse(BaseModel):
    """Envelope for ``POST /datasets/samples/{id}/stage`` — rows + wizard patch."""

    sample_id: str
    name: str
    description: str
    row_count: int
    preview: list[dict[str, Any]]
    dataset_filename: str
    wizard_state: dict[str, Any]


class ColumnRolesRequest(BaseModel):
    """Request body for ``POST /datasets/column-roles``."""

    # No item cap: the upload parser has none, so a cap would refuse the
    # roles of every wider file (SKY-742).
    dataset_columns: list[str] = Field(min_length=1)
    column_roles: dict[str, str] = Field(
        description="Map of dataset column name → role: 'input', 'output', or 'ignore'.",
    )
    job_name: str | None = Field(default=None, max_length=200)


class ColumnRolesResponse(BaseModel):
    """Envelope for ``POST /datasets/column-roles`` — validated roles + wizard patch."""

    wizard_state: dict[str, Any]


class RequestUserDatasetRequest(BaseModel):
    """Request body for ``POST /datasets/request-upload``."""

    prompt: str = Field(
        default="",
        max_length=400,
        description="Short sentence, in the user's reply language, explaining why a dataset is needed.",
    )


class RequestUserDatasetResponse(BaseModel):
    """Envelope for ``POST /datasets/request-upload`` — UI-trigger marker."""

    awaiting_upload: bool
    prompt: str


class RequestLibraryDatasetResponse(BaseModel):
    """Envelope for ``POST /datasets/request-library-pick`` — UI-trigger marker."""

    awaiting_selection: bool
    prompt: str


class StageDatasetForAgentRequest(BaseModel):
    """Request body for ``POST /datasets/stage-for-agent``."""

    dataset: list[dict[str, Any]] = Field(min_length=1, max_length=200_000)
    dataset_filename: str = Field(min_length=1, max_length=255)


class StageDatasetForAgentResponse(BaseModel):
    """Envelope for ``POST /datasets/stage-for-agent`` — opaque staged id."""

    staged_dataset_id: str
    row_count: int


class StagedDatasetResponse(BaseModel):
    """Rehydration payload for ``GET /datasets/staged/{id}`` — rows + columns."""

    staged_dataset_id: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int


class DatasetRowsForAgentResponse(BaseModel):
    """A few rows of the staged or library dataset for the agent, each value cut to a safe length."""

    rows: list[dict[str, Any]]
    row_count: int = Field(description="Rows in the whole dataset.")
    column_count: int = Field(description="Columns in the dataset; each row shows at most the first 30.")


def _cut_text(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` characters.

    Args:
        text: The text to cut.
        limit: The most characters to keep.

    Returns:
        ``text``, with a trailing ``…`` when it was longer than ``limit``.
    """
    return text if len(text) <= limit else text[:limit] + "…"


def _cut_value(value: Any) -> Any:
    """Cut one cell to :data:`_AGENT_VALUE_CHARS` characters.

    Args:
        value: A cell of a dataset row.

    Returns:
        Numbers, booleans and ``None`` as they are; a dict or list as JSON
        text; anything else as text. Text is cut with a trailing ``…`` when it
        is longer than the limit.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = value if isinstance(value, str) else str(value)
    return _cut_text(text, _AGENT_VALUE_CHARS)


def _cut_names(keys: list[Any]) -> list[str]:
    """Cut column names to :data:`_AGENT_COLUMN_NAME_CHARS` and keep them unique.

    Args:
        keys: The column names of one row, in order.

    Returns:
        One name per key. A cut name that is already taken gets a
        ``#<position>`` suffix (1-based), so no column is lost in the row dict.
    """
    names: list[str] = []
    for position, key in enumerate(keys, start=1):
        name = _cut_text(str(key), _AGENT_COLUMN_NAME_CHARS)
        while name in names:
            name = f"{name}#{position}"
        names.append(name)
    return names


def _json_chars(shown: list[dict[str, Any]]) -> int:
    """Count the characters of ``shown`` as JSON text.

    Args:
        shown: The rows the agent gets.

    Returns:
        The length of the JSON text, without ASCII escapes.
    """
    return len(json.dumps(shown, ensure_ascii=False))


def _rows_for_agent(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cut the first dataset rows to the agent's row, column and size caps.

    Args:
        rows: Every row of the dataset.

    Returns:
        At most :data:`_AGENT_ROWS` rows of at most :data:`_AGENT_COLUMNS`
        columns, with names and values cut. Cut names that collide get a
        ``#<position>`` suffix. Trailing rows are dropped while the JSON text
        is over :data:`_AGENT_TOTAL_CHARS`; then trailing columns of the one
        row left are dropped until it fits, so one row with at least one
        column always stays.
    """
    shown = []
    for row in rows[:_AGENT_ROWS]:
        keys = list(row)[:_AGENT_COLUMNS]
        shown.append({name: _cut_value(row[key]) for name, key in zip(_cut_names(keys), keys, strict=True)})
    while len(shown) > 1 and _json_chars(shown) > _AGENT_TOTAL_CHARS:
        shown.pop()
    # JSON escapes can make one capped row several times the cap.
    while shown and len(shown[0]) > 1 and _json_chars(shown) > _AGENT_TOTAL_CHARS:
        shown[0].popitem()
    return shown


_VALID_COLUMN_ROLES = {"input", "output", "ignore"}

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def create_datasets_router(*, job_store) -> APIRouter:
    """Build the datasets router.

    Args:
        job_store: Backend used by ``POST /datasets/stage-for-agent`` to persist
            wizard-parsed rows so the generalist agent can submit jobs without
            inlining the dataset into its tool arguments.

    Returns:
        A configured :class:`APIRouter` exposing the dataset profile, sample,
        and column-roles endpoints.
    """
    router = APIRouter()

    @router.post(
        "/datasets/profile",
        response_model=ProfileDatasetResponse,
        summary="Profile a dataset and recommend a split plan",
        tags=["agent"],
    )
    def profile(
        payload: ProfileDatasetRequest,
        current_user: AuthenticatedUserDep,
    ) -> ProfileDatasetResponse:
        """Return a ``DatasetProfile`` and a recommended ``SplitPlan``.

        The profiler walks the rows once to compute size, duplicate count,
        and primary-target stats. The planner then picks train/val/test
        fractions tuned to the size tier. Users can accept the plan or
        override ``split_fractions`` when submitting the actual optimization.

        Agent callers profiling a staged dataset pass ``staged_dataset_id``
        instead of inline rows (the rows are too large to ferry through tool
        arguments); the rows are rehydrated from staging here. Rehydration is
        read-only — unlike submit, profiling never evicts the staged dataset,
        so the user can profile it repeatedly before committing.

        Errors: 400 (empty dataset), 404 (unknown staged id), 422 (malformed body).

        Args:
            payload: Profiling request carrying either inline rows or a
                ``staged_dataset_id``, plus the column mapping and seed.
            current_user: Authenticated caller; staged rows are scoped to them.

        Returns:
            A :class:`ProfileDatasetResponse` containing the profile and the
            recommended split plan.

        Raises:
            DomainError: 404 when ``staged_dataset_id`` matches no staged
                dataset owned by this user.
        """
        rows = payload.dataset
        if payload.staged_dataset_id and not rows:
            rows = job_store.get_staged_dataset(payload.staged_dataset_id, current_user.username)
            if not rows:
                raise DomainError("dataset.staged.not_found", status=404)
        dataset_profile = profile_dataset(rows, payload.column_mapping)
        plan = recommend_split(dataset_profile, seed=payload.seed, engine=payload.engine)
        return ProfileDatasetResponse(profile=dataset_profile, plan=plan)

    @router.post(
        "/datasets/validate",
        response_model=ValidateDatasetResponse,
        summary="Pre-submit validation that the chosen split is runnable",
        tags=["agent"],
    )
    def validate(payload: ValidateDatasetRequest) -> ValidateDatasetResponse:
        """Check that a dataset and its split can run, and warn when nothing is held out.

        Mirrors ``POST /validate-code``: a small synchronous preflight the
        submit wizard runs before letting the user advance past the
        dataset step. Any split that sums to 1.0 is valid, also train
        only (SKY-1196). A split with no validation and no test rows only
        gets a warning: the final scores then use cases the optimizer saw.

        Args:
            payload: Request containing the dataset row count and the
                chosen train/val/test fractions.

        Returns:
            A :class:`ValidateDatasetResponse` with ``valid``, ``errors``,
            and ``warnings`` lists.
        """
        errors: list[str] = []
        warnings: list[str] = []
        total = payload.row_count
        if total <= 0:
            errors.append("Dataset is empty.")
        elif total < MIN_PAIRS_FOR_HELD_OUT:
            warnings.append(
                f"Fewer than {MIN_PAIRS_FOR_HELD_OUT} cases: none is held out. The final scores will use "
                "cases the optimizer saw, so they are not a held-out result."
            )
        else:
            # The run's own counts give every non-zero fraction at least one row,
            # so a small dataset at 70/15/15 still holds cases out. With no train
            # rows the run searches on validation, else on test (``split_cases``),
            # so 0/1/0 and 0/0/1 hold nothing out either.
            counts = split_counts(total, payload.fractions)
            held_out = counts.val + counts.test if counts.train else counts.test if counts.val else 0
            if held_out == 0:
                warnings.append(
                    "The split has 0 validation and 0 test rows. The optimizer selects and the final scores "
                    "use the train cases, so they are not a held-out result."
                )
        return ValidateDatasetResponse(valid=not errors, errors=errors, warnings=warnings)

    @router.get(
        "/datasets/samples",
        response_model=SampleDatasetListResponse,
        summary="List curated sample datasets the agent can stage",
        tags=["agent"],
    )
    def list_sample_datasets() -> SampleDatasetListResponse:
        """Return the catalog of bundled demo datasets without the rows.

        The catalog is small and static — suited for first-run demos where
        the user doesn't have a dataset of their own yet. Use
        ``POST /datasets/samples/{sample_id}/stage`` to prefill the wizard.

        Returns:
            A :class:`SampleDatasetListResponse` containing one summary per sample.
        """
        summaries = [
            SampleDatasetSummary(
                sample_id=sample_id,
                name=sample["name"],
                description=sample["description"],
                task_type=sample["task_type"],
                row_count=len(sample["rows"]),
                columns=list(sample["input_columns"]) + list(sample["output_columns"]),
            )
            for sample_id, sample in SAMPLE_DATASETS.items()
        ]
        return SampleDatasetListResponse(samples=summaries)

    @router.post(
        "/datasets/samples/{sample_id}/stage",
        response_model=SampleDatasetStageResponse,
        summary="Stage a sample dataset into the submit wizard",
        tags=["agent"],
    )
    def stage_sample_dataset(sample_id: str, current_user: AuthenticatedUserDep) -> SampleDatasetStageResponse:
        """Stage a sample's rows for the caller and return a ``wizard_state`` patch.

        Populates staged_dataset_id, dataset_ready, columns_configured,
        dataset_columns, column_roles, signature_code, metric_code, and a
        default job_name so a non-technical user can hit "run" without
        writing code. The rows are staged server-side and referenced by id:
        returning them inline would push the whole dataset through the
        agent's context, and the wizard rehydrates from the id anyway.

        Args:
            sample_id: Identifier of the bundled sample dataset.
            current_user: Authenticated caller; owns the staged rows.

        Returns:
            A :class:`SampleDatasetStageResponse` with a short row preview,
            the filename, and the wizard-state patch.

        Raises:
            DomainError: 404 when ``sample_id`` is unknown.
        """
        sample = SAMPLE_DATASETS.get(sample_id)
        if sample is None:
            raise DomainError(
                "dataset.sample_unknown",
                status=404,
                sample_id=sample_id,
            )

        columns = list(sample["input_columns"]) + list(sample["output_columns"])
        column_roles: dict[str, str] = {}
        for col in sample["input_columns"]:
            column_roles[col] = "input"
        for col in sample["output_columns"]:
            column_roles[col] = "output"

        staged_id = job_store.stage_dataset(
            username=current_user.username,
            dataset_filename=sample["dataset_filename"],
            rows=sample["rows"],
        )
        wizard_state: dict[str, Any] = {
            "staged_dataset_id": staged_id,
            "dataset_ready": True,
            "columns_configured": True,
            "dataset_columns": columns,
            "column_roles": column_roles,
            "signature_code": sample["signature_code"],
            "metric_code": sample["metric_code"],
            "job_name": sample["name"],
        }

        return SampleDatasetStageResponse(
            sample_id=sample_id,
            name=sample["name"],
            description=sample["description"],
            row_count=len(sample["rows"]),
            preview=sample["rows"][:_SAMPLE_PREVIEW_ROWS],
            dataset_filename=sample["dataset_filename"],
            wizard_state=wizard_state,
        )

    @router.post(
        "/datasets/column-roles",
        response_model=ColumnRolesResponse,
        summary="Validate a column-role map and project it into the wizard",
        tags=["agent"],
    )
    def set_column_roles(req: ColumnRolesRequest) -> ColumnRolesResponse:
        """Validate a proposed column-role map and return a ``wizard_state`` patch.

        Every column in ``column_roles`` must be listed in
        ``dataset_columns`` and have role ``input``, ``output``, or
        ``ignore``. At least one input and one output are required.
        On success the response contains a wizard_state patch with
        ``columns_configured`` set to true, the role map, and an
        optional ``job_name``.

        Args:
            req: Request body with the dataset columns, role map, and an
                optional job name.

        Returns:
            A :class:`ColumnRolesResponse` with the wizard-state patch.

        Raises:
            DomainError: 422 when a column is unknown, a role is invalid, or
                no input/output role is supplied.
        """
        columns_set = set(req.dataset_columns)
        unknown = [col for col in req.column_roles if col not in columns_set]
        if unknown:
            raise DomainError(
                "dataset.column_roles_unknown",
                status=422,
                unknown=sorted(unknown),
            )
        bad_roles = {col: role for col, role in req.column_roles.items() if role not in _VALID_COLUMN_ROLES}
        if bad_roles:
            raise DomainError(
                "dataset.column_roles_invalid",
                status=422,
                bad=bad_roles,
            )
        inputs = [col for col, role in req.column_roles.items() if role == "input"]
        outputs = [col for col, role in req.column_roles.items() if role == "output"]
        if not inputs:
            raise DomainError("dataset.column_roles_need_input", status=422)
        if not outputs:
            raise DomainError("dataset.column_roles_need_output", status=422)

        wizard_state: dict[str, Any] = {
            "dataset_columns": req.dataset_columns,
            "column_roles": dict(req.column_roles),
            "columns_configured": True,
        }
        if req.job_name is not None and req.job_name.strip():
            wizard_state["job_name"] = req.job_name.strip()

        return ColumnRolesResponse(wizard_state=wizard_state)

    @router.post(
        "/datasets/request-upload",
        response_model=RequestUserDatasetResponse,
        summary="Ask the user to upload a dataset; the chat panel renders an upload card",
        tags=["agent"],
    )
    def request_user_dataset(req: RequestUserDatasetRequest) -> RequestUserDatasetResponse:
        """Signal the chat UI to render an inline dataset-upload card.

        Stateless: the endpoint exists only so the agent can call a named
        tool that the frontend recognizes via its ``tool_start`` SSE event.
        The actual file parsing, role mapping, and wizard hydration happen
        client-side in the rendered card. The agent should call this once
        and then wait for the user to attach the file in the chat.

        Args:
            req: Optional prompt describing why the dataset is needed.

        Returns:
            A :class:`RequestUserDatasetResponse` carrying the prompt back
            so it can render inside the upload card.
        """
        return RequestUserDatasetResponse(
            awaiting_upload=True,
            prompt=req.prompt.strip(),
        )

    @router.post(
        "/datasets/request-library-pick",
        response_model=RequestLibraryDatasetResponse,
        summary="Ask the user to pick a saved dataset; the chat panel renders a library picker",
        operation_id="request_user_dataset_from_library",
        tags=["agent"],
    )
    def request_user_dataset_from_library(
        req: RequestUserDatasetRequest,
    ) -> RequestLibraryDatasetResponse:
        """Signal the chat UI to render an inline saved-dataset picker.

        Stateless twin of :func:`request_user_dataset` for the by-reference
        path: the agent calls this named tool so the frontend renders a picker
        over the caller's dataset library. The pick writes the dataset's
        ``source_dataset_id`` and columns into the wizard, but no rows. When
        the saved roles name an input and an output, it also writes
        ``input_fields`` and ``expected_field``; otherwise the agent sets the
        roles. The run submits the id by reference (durable) rather than a
        staged upload (evicted after the run). Submit checks that the caller
        can read the dataset, then loads its rows on the server and records
        the id on the run.

        Args:
            req: Optional prompt describing why the dataset is needed.

        Returns:
            A :class:`RequestLibraryDatasetResponse` echoing the prompt so it
            can render inside the picker card.
        """
        return RequestLibraryDatasetResponse(
            awaiting_selection=True,
            prompt=req.prompt.strip(),
        )

    @router.post(
        "/datasets/stage-for-agent",
        response_model=StageDatasetForAgentResponse,
        summary="Persist parsed wizard rows so the agent can submit by id",
        operation_id="stage_dataset_for_agent",
    )
    def stage_dataset_for_agent(
        req: StageDatasetForAgentRequest,
        current_user: AuthenticatedUserDep,
    ) -> StageDatasetForAgentResponse:
        """Persist a parsed dataset under the caller's identity and return an opaque id.

        The wizard calls this immediately after a successful upload+parse so a
        later ``POST /run`` from the generalist agent can pass
        ``staged_dataset_id`` instead of inlining the rows. Each staged row is
        scoped to the authenticated submitter and is evicted on first use.

        Args:
            req: The parsed dataset rows and original filename.
            current_user: Authenticated submitter resolved from the bearer token.

        Returns:
            A :class:`StageDatasetForAgentResponse` carrying the staged id and
            the number of rows persisted.
        """
        staged_id = job_store.stage_dataset(
            username=current_user.username,
            dataset_filename=req.dataset_filename,
            rows=req.dataset,
        )
        return StageDatasetForAgentResponse(
            staged_dataset_id=staged_id,
            row_count=len(req.dataset),
        )

    @router.get(
        "/datasets/rows-for-agent",
        response_model=DatasetRowsForAgentResponse,
        summary="Read the first rows of the staged or library dataset, each value cut short",
        operation_id="read_dataset_rows_for_agent",
        tags=["agent"],
    )
    def read_dataset_rows_for_agent(
        current_user: AuthenticatedUserDep,
        staged_dataset_id: str | None = None,
        source_dataset_id: str | None = None,
    ) -> DatasetRowsForAgentResponse:
        """Return the first dataset rows so the agent sees the real values it scores.

        The agent never passes rows: the chat fills ``staged_dataset_id``, or
        ``source_dataset_id`` for a saved library dataset, from the wizard.
        The library id is read only when no staged id is set. Reading never
        evicts the staged dataset.

        Args:
            current_user: Authenticated caller; the rows are scoped to them.
            staged_dataset_id: Id from ``POST /datasets/stage-for-agent``.
            source_dataset_id: Id of a library dataset the caller can view.

        Returns:
            A :class:`DatasetRowsForAgentResponse` with at most three rows.

        Raises:
            DomainError: 404 when no dataset matches the ids for this user.
        """
        rows = job_store.get_staged_dataset(staged_dataset_id, current_user.username) if staged_dataset_id else None
        # A staged id wins even when its rows expired: the wizard can keep a
        # library id from an earlier pick, so its rows can be another file's.
        if not staged_dataset_id and source_dataset_id:
            # Built here, not with the router: the store needs the job store's
            # engine, and routes that never read the library need none.
            with Session(job_store.engine) as session:
                require_role(session, source_dataset_id, current_user, ShareRole.viewer)
            library = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine))
            rows = library.get_rows(source_dataset_id)
            if not rows:
                raise DomainError("dataset.library.not_found", status=404)
        if not rows:
            raise DomainError("dataset.staged.not_found", status=404)
        return DatasetRowsForAgentResponse(
            rows=_rows_for_agent(rows),
            row_count=len(rows),
            column_count=len(rows[0]),
        )

    @router.get(
        "/datasets/staged/{staged_dataset_id}",
        response_model=StagedDatasetResponse,
        summary="Fetch staged dataset rows by id so the wizard can rehydrate",
        operation_id="get_staged_dataset",
    )
    def get_staged_dataset(
        staged_dataset_id: str,
        current_user: AuthenticatedUserDep,
    ) -> StagedDatasetResponse:
        """Return the rows a chat-side upload staged so the wizard can mirror it.

        The shared wizard state carries only the opaque ``staged_dataset_id``
        (the rows are too large to thread through it). When the wizard sees an
        id it isn't already showing — e.g. the user attached a file in the
        agent panel — it calls this to materialise the same dataset preview.
        Column order is derived from the first row so it matches what the user
        confirmed.

        Args:
            staged_dataset_id: Id previously returned by
                ``POST /datasets/stage-for-agent``.
            current_user: Authenticated caller; staged rows are scoped to them.

        Returns:
            A :class:`StagedDatasetResponse` with the rows, derived columns,
            and row count.

        Raises:
            DomainError: 404 when no staged dataset matches the id for this user.
        """
        rows = job_store.get_staged_dataset(staged_dataset_id, current_user.username)
        if rows is None:
            raise DomainError("dataset.staged.not_found", status=404)
        columns = list(rows[0].keys()) if rows else []
        return StagedDatasetResponse(
            staged_dataset_id=staged_dataset_id,
            columns=columns,
            rows=rows,
            row_count=len(rows),
        )

    return router
