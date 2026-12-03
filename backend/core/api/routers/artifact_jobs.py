"""Routes for the background jobs an artifact starts (SKY-1053). [INTERNAL]

A job is a script (a command and files) or an agent (a prompt, a tool list
and a model). The worker runs it in the sandbox and charges the artifact's
own budget. The start call only queues the job and returns its id at once.

The ``agent``-tagged routes are the generalist's job tools: ``job_start``,
``job_stop``, ``job_list``, ``job_output`` and ``job_message``. The chat job
card polls the untagged ``GET /artifact-jobs/{id}``. The artifact page starts
and stops jobs through the bridge, which shares :func:`start_job`.

The pane's background tab (SKY-1069) reads ``job_list`` with a chat filter
and the untagged ``GET /artifact-jobs/runs``, the optimization runs of the
same chat. Runs and jobs are separate objects with separate actions.

Hidden from the public Scalar reference.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine

from ...billing.artifact_budget import DEFAULT_CAP_CENTS, ModelRoute, has_funds
from ...billing.data_policy import data_policy_for
from ...billing.operation_pricing import ChargePolicy
from ...config import settings
from ...storage.artifacts import (
    MAX_JOB_SECONDS,
    ArtifactChatNotFoundError,
    ArtifactJobLimitError,
    ArtifactJobNotFoundError,
    ArtifactJobRecord,
    ArtifactJobStateError,
    ArtifactJobStore,
    ArtifactNotFoundError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    ChatRunRecord,
    is_storable,
    job_view,
    owns_chat,
)
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import require_known_model
from ..openrouter_byok import own_openrouter_key

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

JobTool = Literal["run_command", "read_file", "write_file"]
JOB_TOOLS: tuple[JobTool, ...] = ("run_command", "read_file", "write_file")
MAX_JOB_FILES = 50
MAX_JOB_FILE_CHARS = 256 * 1024
MAX_JOB_FILES_CHARS = 1024 * 1024
MAX_OUTPUT_READ = 16 * 1024


# What a job runs: the body of the bridge's ``jobs.start``, where the path names the artifact.
class ArtifactJobSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["script", "agent"] = Field(description="``script`` runs a command; ``agent`` runs a model loop.")
    title: str = Field(default="", max_length=200, description="A short name for the chat card.")
    command: str | None = Field(default=None, max_length=4000, description="The shell command of a script job.")
    files: dict[Annotated[str, Field(min_length=1, max_length=255)], str] = Field(
        default_factory=dict, description="Files to write in the work folder before the command, by relative path."
    )
    prompt: str | None = Field(default=None, max_length=20_000, description="The task of an agent job.")
    tools: list[JobTool] | None = Field(
        default=None, max_length=len(JOB_TOOLS), description="The sandbox tools of an agent job; all by default."
    )
    model: str | None = Field(default=None, max_length=200, description="The provider/model slug of an agent job.")
    network: bool = Field(default=False, description="Let the job reach the internet; off by default.")
    max_seconds: int = Field(default=3600, ge=10, description="The most run time, at most 6 hours (21600 s).")


# An artifact id is a UUID.
MAX_ARTIFACT_ID_CHARS = 36


# The body of ``POST /artifact-jobs``: the job and the artifact whose budget it uses.
class ArtifactJobStartRequest(ArtifactJobSpec):
    artifact_id: str = Field(
        min_length=1, max_length=MAX_ARTIFACT_ID_CHARS, description="The artifact whose budget the job uses."
    )
    conversation_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_ARTIFACT_ID_CHARS,
        description="The chat that starts the job and gets its notice; the artifact's chat when left out.",
    )


# The body of ``POST /artifact-jobs/{id}/messages``.
class ArtifactJobMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000, description="The message for the running agent job.")


# The last progress line of a job, with optional counts.
class ArtifactJobProgress(BaseModel):
    text: str
    done: int | None = None
    total: int | None = None


# One background job, without its output and its token.
class ArtifactJobResponse(BaseModel):
    id: str
    artifact_id: str
    kind: str
    title: str
    status: Literal["queued", "running", "completed", "failed", "stopped"]
    reason: str | None = Field(description="Why the job ended, such as ``cap_reached`` or ``worker_lost``.")
    network: bool
    max_seconds: int
    progress: ArtifactJobProgress | None
    summary: str | None
    cost_cents: int | None = Field(description="The job's own spend on the artifact's budget, in cents.")
    cost_final: bool = Field(description="True when the job ended and billing settled its spend; poll until then.")
    created_at: str
    updated_at: str


# A piece of a job's output.
class ArtifactJobOutputResponse(BaseModel):
    job_id: str
    status: str
    text: str
    offset: int = Field(description="Where the text starts; later than asked when the kept tail dropped that part.")
    next_offset: int = Field(description="Send it back as ``offset`` to read on.")
    total: int = Field(description="All output so far, in characters.")


# One optimization run that the chat started, for the pane's runs section.
class ChatRunResponse(BaseModel):
    id: str
    name: str
    status: str
    message: str | None = Field(description="The run's last status line.")
    created_at: str


def _run(record: ChatRunRecord) -> ChatRunResponse:
    """Build the response of one chat run.

    Args:
        record: The run.

    Returns:
        The response.
    """
    return ChatRunResponse(
        id=record.id,
        name=record.name,
        status=record.status,
        message=record.message,
        created_at=record.created_at.isoformat(),
    )


def _job(record: ArtifactJobRecord) -> ArtifactJobResponse:
    """Build the response of one job.

    Args:
        record: The job.

    Returns:
        The response.
    """
    return ArtifactJobResponse(**job_view(record))


def _artifact_not_found() -> DomainError:
    """Build the 404 for an artifact that is missing or not the caller's.

    Returns:
        The error.
    """
    return DomainError("artifacts.not_found", status=404)


def _job_not_found() -> DomainError:
    """Build the 404 for a job that is missing or not the caller's.

    Returns:
        The error.
    """
    return DomainError("artifacts.jobs.not_found", status=404)


def model_route(engine: Engine, username: str, model: str) -> tuple[str, ModelRoute]:
    """Pick the caller's key for a model call, as the other direct model routes do.

    Args:
        engine: The database with the caller's own keys.
        username: The caller.
        model: The model, with or without the ``openrouter/`` prefix.

    Returns:
        The exact model slug and the route.

    Raises:
        DomainError: 422 for a model outside the catalog; 400 when BYOK
            only is on and no own key serves the model; 503 when this
            server has no platform key and the caller has no own key.
    """
    slug = model.removeprefix("openrouter/")
    require_known_model(f"openrouter/{slug}")
    own_key = own_openrouter_key(engine, username, f"openrouter/{slug}")
    if own_key is not None:
        return slug, ModelRoute(api_key=own_key, policy=ChargePolicy("byok_model"), data_policy=None)
    if settings.local_mode or settings.openrouter_api_key is None:
        raise DomainError("artifacts.bridge.model_unavailable", status=503)
    return slug, ModelRoute(
        api_key=settings.openrouter_api_key.get_secret_value(),
        policy=ChargePolicy("managed_model"),
        data_policy=data_policy_for(username),
    )


def _check_files(files: dict[str, str]) -> None:
    """Refuse job files that leave the work folder or go above the size limits.

    Args:
        files: The files by relative path.

    Raises:
        DomainError: 422 ``artifacts.jobs.bad_files``.
    """
    total = 0
    for path, text in files.items():
        # The broker refuses an absolute path and any empty, ``.`` or ``..`` part, also one that
        # normalizes away, so refuse it here with a 422 and not as a failed job.
        parts = path.split("/")
        if {"", ".", ".."} & set(parts) or "\\" in path or len(text) > MAX_JOB_FILE_CHARS:
            raise DomainError("artifacts.jobs.bad_files", status=422)
        total += len(text)
    if len(files) > MAX_JOB_FILES or total > MAX_JOB_FILES_CHARS:
        raise DomainError("artifacts.jobs.bad_files", status=422)


def start_job(engine: Engine, user: AuthenticatedUser, body: ArtifactJobStartRequest) -> ArtifactJobRecord:
    """Check a start request and queue the job; the worker picks it up.

    Args:
        engine: The database.
        user: The caller; must own the artifact.
        body: The start request.

    Returns:
        The queued job.

    Raises:
        DomainError: 404 for a foreign artifact or chat; 422 ``artifacts.jobs.max_runtime``
            above 6 hours, ``artifacts.jobs.bad_request`` for a missing
            command, prompt or model, or ``artifacts.jobs.bad_files``; 422 or
            503 for the model as :func:`model_route` says; 402
            ``billing.insufficient_funds`` with an empty wallet; 409
            ``artifacts.bridge.budget_needed`` when the artifact has no
            budget; 429 ``artifacts.jobs.limit_artifact`` or
            ``artifacts.jobs.limit_user`` at a running-job limit.
    """
    if body.max_seconds > MAX_JOB_SECONDS:
        raise DomainError("artifacts.jobs.max_runtime", status=422, max=MAX_JOB_SECONDS)
    # Before the model route: a call on another user's artifact must not read the caller's model key.
    try:
        record = ArtifactStore(engine).get(user.username, body.artifact_id)
    except ArtifactNotFoundError:
        raise _artifact_not_found() from None
    # A bad chat is the first error, before the model and budget checks; the store checks it again under a lock.
    if body.conversation_id is not None and not owns_chat(engine, user.username, body.conversation_id):
        raise DomainError("agent.conversation.not_found", status=404)
    request: dict[str, Any] = {
        "kind": body.kind,
        "title": body.title,
        "network": body.network,
        "max_seconds": body.max_seconds,
    }
    # An agent job runs no files, but the limits hold for every request the route reads.
    _check_files(body.files)
    if body.kind == "script":
        if not (body.command or "").strip():
            raise DomainError("artifacts.jobs.bad_request", status=422)
        request |= {"command": body.command, "files": body.files}
    else:
        if not (body.prompt or "").strip() or not body.model:
            raise DomainError("artifacts.jobs.bad_request", status=422)
        slug, _route = model_route(engine, user.username, body.model)
        tools = JOB_TOOLS if body.tools is None else body.tools
        request |= {"prompt": body.prompt, "model": slug, "tools": list(dict.fromkeys(tools))}
    if record.budget_id is None:
        if not has_funds(engine, user.username):
            raise DomainError("billing.insufficient_funds", status=402)
        raise DomainError("artifacts.bridge.budget_needed", status=409, default_cap_cents=DEFAULT_CAP_CENTS)
    try:
        return ArtifactJobStore(engine).create(user.username, body.artifact_id, request, body.conversation_id)
    except ArtifactChatNotFoundError:
        raise DomainError("agent.conversation.not_found", status=404) from None
    except ArtifactNotFoundError:
        raise _artifact_not_found() from None
    except ArtifactTextUnstorableError:
        raise DomainError("artifacts.text_unstorable", status=422) from None
    except ArtifactJobLimitError as error:
        code = "artifacts.jobs.limit_artifact" if error.scope == "artifact" else "artifacts.jobs.limit_user"
        raise DomainError(code, status=429, max=error.limit) from None


def stop_job(engine: Engine, user: AuthenticatedUser, job_id: str, artifact_id: str | None = None) -> ArtifactJobRecord:
    """Stop one of the caller's jobs.

    Args:
        engine: The database.
        user: The caller; must own the job.
        job_id: The job.
        artifact_id: The artifact the job must belong to, or None for any.

    Returns:
        The job after the stop.

    Raises:
        DomainError: 404 when the job is not the caller's, or not the artifact's.
    """
    try:
        return ArtifactJobStore(engine).stop(user.username, job_id, artifact_id)
    except ArtifactJobNotFoundError:
        raise _job_not_found() from None


def list_jobs(
    engine: Engine, user: AuthenticatedUser, artifact_id: str | None, conversation_id: str | None = None
) -> list[ArtifactJobRecord]:
    """List the caller's jobs, newest first.

    Args:
        engine: The database.
        user: The caller.
        artifact_id: Only this artifact's jobs, or None for all.
        conversation_id: Only this chat's jobs, or None for all; another user's chat gives none.

    Returns:
        The jobs.

    Raises:
        DomainError: 404 when the artifact is given and is not the caller's.
    """
    if artifact_id is not None and not is_storable(artifact_id):
        raise _artifact_not_found()
    if conversation_id is not None and not is_storable(conversation_id):
        return []
    try:
        return ArtifactJobStore(engine).list_jobs(user.username, artifact_id, conversation_id=conversation_id)
    except ArtifactNotFoundError:
        raise _artifact_not_found() from None


def create_artifact_jobs_router(*, job_store: Any) -> APIRouter:
    """Build the artifact job routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.

    Returns:
        The router.
    """
    router = APIRouter()
    engine = job_store.engine
    jobs = ArtifactJobStore(engine)

    @router.post(
        "/artifact-jobs",
        status_code=202,
        response_model=ArtifactJobResponse,
        operation_id="job_start",
        summary="Start a background job of an artifact in the sandbox",
        tags=["agent"],
    )
    def job_start(body: ArtifactJobStartRequest, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Queue a script or agent job on the artifact's budget; returns at once.

        Args:
            body: The artifact, the kind and the kind's fields.
            user: The caller; must own the artifact.

        Returns:
            The queued job with its id.
        """
        return _job(start_job(engine, user, body))

    @router.get(
        "/artifact-jobs",
        response_model=list[ArtifactJobResponse],
        operation_id="job_list",
        summary="List the background jobs of the caller's artifacts",
        tags=["agent"],
    )
    def job_list(
        user: AuthenticatedUserDep,
        artifact_id: Annotated[str | None, Query(max_length=MAX_ARTIFACT_ID_CHARS)] = None,
        conversation_id: Annotated[str | None, Query(max_length=MAX_ARTIFACT_ID_CHARS)] = None,
    ) -> list[ArtifactJobResponse]:
        """List the caller's jobs, newest first.

        Args:
            user: The caller.
            artifact_id: Only this artifact's jobs.
            conversation_id: Only the jobs that this chat started, and the jobs with no
                starting chat whose artifact this chat made.

        Returns:
            The jobs.
        """
        return [_job(record) for record in list_jobs(engine, user, artifact_id, conversation_id)]

    # Before ``/artifact-jobs/{job_id}``, which would read ``runs`` as a job id.
    @router.get(
        "/artifact-jobs/runs",
        response_model=list[ChatRunResponse],
        operation_id="list_chat_runs",
        summary="List the optimization runs of one chat for the background tab",
    )
    def chat_runs(
        user: AuthenticatedUserDep,
        conversation_id: Annotated[str, Query(min_length=1, max_length=MAX_ARTIFACT_ID_CHARS)],
    ) -> list[ChatRunResponse]:
        """List the runs that the caller's chat started, newest first.

        Args:
            user: The caller.
            conversation_id: The chat.

        Returns:
            The runs; empty for another user's chat.
        """
        if not is_storable(conversation_id):
            return []
        return [_run(record) for record in jobs.list_chat_runs(user.username, conversation_id)]

    @router.get(
        "/artifact-jobs/{job_id}",
        response_model=ArtifactJobResponse,
        operation_id="get_artifact_job",
        summary="Read one background job for the chat card",
    )
    def get_job(job_id: str, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Read one of the caller's jobs.

        Args:
            job_id: The job.
            user: The caller.

        Returns:
            The job.

        Raises:
            DomainError: 404 when the job is not the caller's.
        """
        try:
            return _job(jobs.get(user.username, job_id))
        except ArtifactJobNotFoundError:
            raise _job_not_found() from None

    @router.post(
        "/artifact-jobs/{job_id}/stop",
        response_model=ArtifactJobResponse,
        operation_id="job_stop",
        summary="Stop a background job",
        tags=["agent"],
    )
    def job_stop(job_id: str, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Stop a queued or running job; a job that ended stays as it is.

        Args:
            job_id: The job.
            user: The caller; must own the job.

        Returns:
            The job after the call.
        """
        return _job(stop_job(engine, user, job_id))

    @router.get(
        "/artifact-jobs/{job_id}/output",
        response_model=ArtifactJobOutputResponse,
        operation_id="job_output",
        summary="Read the last output of a background job from an offset",
        tags=["agent"],
    )
    def job_output(
        job_id: str,
        user: AuthenticatedUserDep,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_OUTPUT_READ)] = 4000,
    ) -> ArtifactJobOutputResponse:
        """Read the job's output; the job keeps only its last 64K characters.

        Args:
            job_id: The job.
            user: The caller; must own the job.
            offset: The first character to read.
            limit: The most characters to read.

        Returns:
            The text and the offsets.

        Raises:
            DomainError: 404 when the job is not the caller's.
        """
        try:
            record = jobs.get(user.username, job_id)
            text, start, end, total = jobs.output(user.username, job_id, offset, limit)
        except ArtifactJobNotFoundError:
            raise _job_not_found() from None
        return ArtifactJobOutputResponse(
            job_id=job_id, status=record.status, text=text, offset=start, next_offset=end, total=total
        )

    @router.post(
        "/artifact-jobs/{job_id}/messages",
        response_model=ArtifactJobResponse,
        operation_id="job_message",
        summary="Send a message to a running agent job",
        tags=["agent"],
    )
    def job_message(job_id: str, body: ArtifactJobMessageRequest, user: AuthenticatedUserDep) -> ArtifactJobResponse:
        """Queue a message that the agent job reads before its next step.

        Args:
            job_id: The job.
            body: The message.
            user: The caller; must own the job.

        Returns:
            The job.

        Raises:
            DomainError: 404 when the job is not the caller's; 409
                ``artifacts.jobs.not_messageable`` for a script job, a job
                that ended, or a full message queue; 422 for unstorable text.
        """
        try:
            return _job(jobs.queue_message(user.username, job_id, body.text))
        except ArtifactJobNotFoundError:
            raise _job_not_found() from None
        except ArtifactJobStateError:
            raise DomainError("artifacts.jobs.not_messageable", status=409) from None
        except ArtifactTextUnstorableError:
            raise DomainError("artifacts.text_unstorable", status=422) from None

    return router
