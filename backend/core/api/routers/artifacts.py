"""Routes that create, change, read and delete artifacts (SKY-1046). [INTERNAL]

An artifact is a page the agent builds. It is a workspace object: every chat
of its owner can list, open and change it, and it names the chat that made
it only as history. Every write stores a new immutable version with the full
content. The routes carry the ``agent``
tag, so the generalist calls them as tools.

Every route answers 404 for an artifact of another account.

Hidden from the public Scalar reference.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...storage.artifacts import (
    WORKSPACE_LIST_LIMIT,
    ArtifactContentTooLargeError,
    ArtifactEditMatchError,
    ArtifactKind,
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactStore,
    ArtifactTextUnstorableError,
    ArtifactVersionRecord,
    is_storable,
)
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import dataset_owner
from ..errors import DomainError
from ..sharing_access import _normalize_username
from .artifact_library import autosave_to_library

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# The body of ``POST /artifacts``.
class ArtifactCreateRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat that makes the artifact.")
    kind: ArtifactKind = Field(description="What the content is and how the page shows it.")
    title: str = Field(min_length=1, max_length=200, description="The title.")
    content: str = Field(description="The full content of version 1. At most 1 MB in UTF-8.")
    dataset_id: str | None = Field(default=None, max_length=36, description="The dataset the artifact binds to.")
    message_id: str | None = Field(default=None, max_length=64, description="The chat message that made it.")


# The body of ``PATCH /artifacts/{id}``.
class ArtifactRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="The new title.")


# The body of ``POST /artifacts/{id}/rewrite``.
class ArtifactRewriteRequest(BaseModel):
    content: str = Field(description="The full new content. At most 1 MB in UTF-8.")
    message_id: str | None = Field(default=None, max_length=64, description="The chat message that made it.")


# The body of ``POST /artifacts/{id}/update``.
class ArtifactUpdateRequest(BaseModel):
    old_string: str = Field(min_length=1, description="Text that occurs exactly once in the newest version.")
    new_string: str = Field(description="The text that replaces it.")
    message_id: str | None = Field(default=None, max_length=64, description="The chat message that made it.")


# An artifact with the content of its newest version.
class ArtifactResponse(BaseModel):
    id: str
    conversation_id: str | None = Field(description="The chat that made it. Null after that chat is deleted.")
    kind: str
    title: str
    dataset_id: str | None
    budget_cap_cents: int | None = Field(description="The spend cap in cents. Null until the user sets it.")
    latest_version: int
    content: str
    created_at: datetime
    updated_at: datetime


# One artifact in the workspace list, with no content.
class ArtifactSummaryResponse(BaseModel):
    id: str
    conversation_id: str | None = Field(description="The chat that made it. Null after that chat is deleted.")
    conversation_title: str | None = Field(description="The title of that chat.")
    kind: str
    title: str
    latest_version: int
    created_at: datetime
    updated_at: datetime


# One immutable version of an artifact.
class ArtifactVersionResponse(BaseModel):
    artifact_id: str
    number: int
    content: str
    message_id: str | None
    created_at: datetime


def _artifact(record: ArtifactRecord) -> ArtifactResponse:
    """Build the response for one artifact.

    Args:
        record: The stored artifact.

    Returns:
        The response.
    """
    return ArtifactResponse(
        id=record.id,
        conversation_id=record.conversation_id,
        kind=record.kind,
        title=record.title,
        dataset_id=record.dataset_id,
        budget_cap_cents=record.budget_cap_cents,
        latest_version=record.latest_version,
        content=record.content,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _version(record: ArtifactVersionRecord) -> ArtifactVersionResponse:
    """Build the response for one version.

    Args:
        record: The stored version.

    Returns:
        The response.
    """
    return ArtifactVersionResponse(
        artifact_id=record.artifact_id,
        number=record.number,
        content=record.content,
        message_id=record.message_id,
        created_at=record.created_at,
    )


def _not_found() -> DomainError:
    """Build the 404 that a missing or foreign artifact gets.

    Returns:
        The error.
    """
    return DomainError("artifacts.not_found", status=404)


def _too_large() -> DomainError:
    """Build the 413 for content above the 1 MB limit.

    Returns:
        The error.
    """
    return DomainError("artifacts.content_too_large", status=413)


def _unstorable() -> DomainError:
    """Build the 422 for text that holds a NUL or a lone surrogate.

    Returns:
        The error.
    """
    return DomainError("artifacts.text_unstorable", status=422)


def create_artifacts_router(*, job_store: Any) -> APIRouter:
    """Build the artifact routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.

    Returns:
        The router.
    """
    router = APIRouter()
    store = ArtifactStore(job_store.engine)

    def _require_own_dataset(dataset_id: str, user: AuthenticatedUser) -> None:
        """Refuse a dataset that does not exist or that the caller does not own.

        A later artifact change reads the rows of the bound dataset, so a
        shared or foreign dataset must not bind (SKY-1049). Admins get no
        exception: only the owner binds.

        Args:
            dataset_id: The dataset the artifact binds to.
            user: The caller.

        Raises:
            DomainError: 404 ``dataset.library.not_found`` when the dataset is
                missing or not the caller's.
        """
        if is_storable(dataset_id):
            with Session(job_store.engine) as session:
                if dataset_owner(session, dataset_id) == _normalize_username(user.username):
                    return
        raise DomainError("dataset.library.not_found", status=404)

    @router.post(
        "/artifacts",
        status_code=201,
        response_model=ArtifactResponse,
        operation_id="create_artifact",
        summary="Create an artifact in a chat, with its first version",
        tags=["agent"],
    )
    def create_artifact(body: ArtifactCreateRequest, user: AuthenticatedUserDep) -> ArtifactResponse:
        """Create an artifact in one of the caller's chats.

        Args:
            body: The chat, kind, title, content and optional dataset and message.
            user: The caller, who becomes the owner.

        Returns:
            The new artifact at version 1.

        Raises:
            DomainError: 404 when the chat or the dataset is not the caller's;
                422 when a text field holds a NUL or a lone surrogate; 413 above 1 MB.
        """
        if body.dataset_id is not None:
            _require_own_dataset(body.dataset_id, user)
        try:
            record = store.create(
                user.username,
                conversation_id=body.conversation_id,
                kind=body.kind,
                title=body.title,
                content=body.content,
                dataset_id=body.dataset_id,
                message_id=body.message_id,
            )
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactContentTooLargeError:
            raise _too_large() from None
        autosave_to_library(job_store.engine, user.username, record.id)
        return _artifact(record)

    @router.post(
        "/artifacts/{artifact_id}/rewrite",
        response_model=ArtifactResponse,
        operation_id="rewrite_artifact",
        summary="Write a new version of an artifact with its full content",
        tags=["agent"],
    )
    def rewrite_artifact(
        artifact_id: str, body: ArtifactRewriteRequest, user: AuthenticatedUserDep
    ) -> ArtifactResponse:
        """Write the next version with the full new content.

        Args:
            artifact_id: The artifact.
            body: The new content and optional message.
            user: The caller; must own the artifact.

        Returns:
            The artifact at its new version.

        Raises:
            DomainError: 404 when not found for the caller; 422 when the text
                holds a NUL or a lone surrogate; 413 above 1 MB.
        """
        try:
            record = store.rewrite(user.username, artifact_id, content=body.content, message_id=body.message_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactContentTooLargeError:
            raise _too_large() from None
        autosave_to_library(job_store.engine, user.username, record.id)
        return _artifact(record)

    @router.post(
        "/artifacts/{artifact_id}/update",
        response_model=ArtifactResponse,
        operation_id="update_artifact",
        summary="Write a new version of an artifact by replacing one exact string",
        tags=["agent"],
    )
    def update_artifact(artifact_id: str, body: ArtifactUpdateRequest, user: AuthenticatedUserDep) -> ArtifactResponse:
        """Write the next version by replacing text that occurs exactly once.

        Args:
            artifact_id: The artifact.
            body: The text to replace, its replacement and optional message.
            user: The caller; must own the artifact.

        Returns:
            The artifact at its new version.

        Raises:
            DomainError: 404 when not found for the caller; 422 when the text
                occurs 0 times or more than once, or when ``new_string`` holds a
                NUL or a lone surrogate; 413 when the result is above 1 MB.
        """
        try:
            record = store.update(
                user.username,
                artifact_id,
                old_string=body.old_string,
                new_string=body.new_string,
                message_id=body.message_id,
            )
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactEditMatchError as exc:
            code = "artifacts.update.no_match" if exc.count == 0 else "artifacts.update.multiple_matches"
            raise DomainError(code, status=422, count=exc.count) from None
        except ArtifactContentTooLargeError:
            raise _too_large() from None
        autosave_to_library(job_store.engine, user.username, record.id)
        return _artifact(record)

    @router.get(
        "/artifacts",
        response_model=list[ArtifactSummaryResponse],
        operation_id="list_artifacts",
        summary="List the artifacts of the workspace",
        description=(
            "List the caller's artifacts from every chat, newest change first, at most "
            f"{WORKSPACE_LIST_LIMIT}. The list has no content: call get_artifact to read one."
        ),
        tags=["agent"],
    )
    def list_artifacts(user: AuthenticatedUserDep) -> list[ArtifactSummaryResponse]:
        """List the caller's artifacts from every chat, newest change first.

        Args:
            user: The caller.

        Returns:
            The artifacts, without content.
        """
        return [ArtifactSummaryResponse(**asdict(record)) for record in store.list_summaries(user.username)]

    @router.get(
        "/artifacts/{artifact_id}",
        response_model=ArtifactResponse,
        operation_id="get_artifact",
        summary="Read an artifact with its newest content",
        tags=["agent"],
    )
    def get_artifact(artifact_id: str, user: AuthenticatedUserDep) -> ArtifactResponse:
        """Read one of the caller's artifacts.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.

        Returns:
            The artifact.

        Raises:
            DomainError: 404 when not found for the caller.
        """
        try:
            return _artifact(store.get(user.username, artifact_id))
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.get(
        "/artifacts/{artifact_id}/versions",
        response_model=list[ArtifactVersionResponse],
        operation_id="list_artifact_versions",
        summary="List every version of an artifact",
        tags=["agent"],
    )
    def list_artifact_versions(artifact_id: str, user: AuthenticatedUserDep) -> list[ArtifactVersionResponse]:
        """List the versions of one of the caller's artifacts, oldest first.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.

        Returns:
            The versions.

        Raises:
            DomainError: 404 when not found for the caller.
        """
        try:
            return [_version(record) for record in store.list_versions(user.username, artifact_id)]
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.get(
        "/artifacts/{artifact_id}/versions/{number}",
        response_model=ArtifactVersionResponse,
        operation_id="get_artifact_version",
        summary="Read one version of an artifact",
        tags=["agent"],
    )
    def get_artifact_version(artifact_id: str, number: int, user: AuthenticatedUserDep) -> ArtifactVersionResponse:
        """Read one version of one of the caller's artifacts.

        Args:
            artifact_id: The artifact.
            number: The version number, from 1.
            user: The caller; must own the artifact.

        Returns:
            The version.

        Raises:
            DomainError: 404 when the artifact or the version is not found for the caller.
        """
        try:
            return _version(store.get_version(user.username, artifact_id, number))
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.patch(
        "/artifacts/{artifact_id}",
        response_model=ArtifactResponse,
        operation_id="rename_artifact",
        summary="Rename an artifact",
        tags=["agent"],
    )
    def rename_artifact(artifact_id: str, body: ArtifactRenameRequest, user: AuthenticatedUserDep) -> ArtifactResponse:
        """Rename one of the caller's artifacts.

        Args:
            artifact_id: The artifact.
            body: The new title.
            user: The caller; must own the artifact.

        Returns:
            The artifact after the change.

        Raises:
            DomainError: 404 when not found for the caller; 422 when the title
                holds a NUL or a lone surrogate.
        """
        try:
            record = store.rename(user.username, artifact_id, body.title)
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        return _artifact(record)

    @router.delete(
        "/artifacts/{artifact_id}",
        status_code=204,
        operation_id="delete_artifact",
        summary="Delete an artifact and all its versions",
        tags=["agent"],
    )
    def delete_artifact(artifact_id: str, user: AuthenticatedUserDep) -> None:
        """Delete one of the caller's artifacts and every row that hangs off it.

        Args:
            artifact_id: The artifact.
            user: The caller; must own the artifact.

        Raises:
            DomainError: 404 when not found for the caller.
        """
        try:
            store.delete(user.username, artifact_id)
        except ArtifactNotFoundError:
            raise _not_found() from None

    return router
