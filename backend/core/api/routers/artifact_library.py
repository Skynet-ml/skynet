"""Routes for the UI library of an account, UI shares and the setup stage (SKY-1057). [INTERNAL]

A library entry keeps its own code and versions, so it outlives the chat and
the artifact it came from. The four ``agent`` routes are the generalist's
``ui_library_*`` tools. A share copies the code and the manifest of one
version to another Skynet account; an accepted share becomes a library entry
of the receiver, and its first open runs the setup stage before any render.

Every route answers 404 for an entry, artifact or share of another account.

Hidden from the public Scalar reference.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ...storage.artifacts import (
    MAX_LIBRARY_ENTRIES,
    ArtifactContentTooLargeError,
    ArtifactLibraryFullError,
    ArtifactLibraryStore,
    ArtifactNotFoundError,
    ArtifactNotShareableError,
    ArtifactRecord,
    ArtifactShareRateError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    LibraryEntryRecord,
    SetupRecord,
    ShareRecord,
    is_storable,
    normalize_username,
)
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore, dataset_columns
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import dataset_owner
from ..errors import DomainError

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_QUOTED = re.compile(r"""["'`]([^"'`\n]{1,200})["'`]""")
_CONNECTOR = re.compile(r"""connector\s*:\s*["'`]([A-Za-z0-9_.-]{1,64})["'`]""")
_NETWORK = re.compile(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|https?://")
# Code that builds its calls at run time hides them from the scan: eval, the
# Function constructor, a dynamic import, or a computed name on the bridge object.
_DYNAMIC = re.compile(
    r"""\beval\s*\(|\bFunction\s*\(|\bimport\s*\(|\bskynet(?:\s*\.\s*\w+)*\s*\[|\[\s*["'`]skynet["'`]\s*\]"""
)


# One entry of the UI library.
class LibraryEntryResponse(BaseModel):
    id: str
    kind: str
    title: str
    latest_version: int
    shared_by: str | None = Field(description="The account that shared it, or null for the caller's own UI.")
    columns: list[str] = Field(description="The dataset columns the newest version expects.")
    role: str = Field(default="owner", description="The caller's tier on the entry: owner, editor or viewer.")
    created_at: datetime
    updated_at: datetime


# The body of ``POST /artifact-library``.
class LibrarySaveRequest(BaseModel):
    artifact_id: str = Field(min_length=1, max_length=36, description="The artifact whose newest version to save.")
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="The entry name. A new entry takes the artifact title if empty; an existing entry keeps its name if empty.",
    )
    columns: list[str] | None = Field(
        default=None,
        max_length=200,
        description="The dataset columns the UI expects. Empty: the bound dataset's columns that the code names.",
    )


# The body of ``POST /artifact-library/{entry_id}/versions``.
class LibraryUpdateRequest(BaseModel):
    artifact_id: str = Field(min_length=1, max_length=36, description="The artifact whose newest version to add.")
    columns: list[str] | None = Field(
        default=None,
        max_length=200,
        description="The dataset columns the UI expects. Empty: the bound dataset's columns that the code names.",
    )


# The result of a save or an update. ``library_full`` saves nothing.
class LibrarySaveResponse(BaseModel):
    result: Literal["saved", "library_full"]
    entry: LibraryEntryResponse | None = None
    limit: int = Field(description="The most entries one account can have.")


# The body of ``PATCH /artifact-library/{entry_id}``.
class LibraryRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="The new name.")


# The body of ``POST /artifact-library/{entry_id}/open``.
class LibraryOpenRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36, description="The chat that makes the new artifact.")
    dataset_id: str | None = Field(default=None, max_length=36, description="The dataset to open the UI on.")


# What the code of a UI does, from a static read of it.
class SetupReport(BaseModel):
    reads_data: bool = Field(description="It reads rows of the bound dataset.")
    writes_data: bool = Field(description="It writes columns of the bound dataset.")
    columns: list[str] = Field(description="The dataset columns it expects.")
    storage: bool = Field(description="It keeps values in its own storage.")
    model_calls: bool = Field(description="It calls models, which spend the budget.")
    jobs: bool = Field(description="It starts background jobs, which spend the budget.")
    network: bool = Field(description="Its code names network access.")
    connectors: list[str] = Field(description="The connectors it calls.")
    dynamic: bool = Field(description="Its code builds calls at run time, so it may use any capability.")


# The setup stage of one artifact. ``state`` is null when it has none.
class SetupResponse(BaseModel):
    artifact_id: str
    state: Literal["pending", "confirmed"] | None
    network_enabled: bool
    report: SetupReport


# The artifact that an open made.
class OpenedArtifact(BaseModel):
    id: str
    conversation_id: str | None
    kind: str
    title: str
    dataset_id: str | None
    latest_version: int


# The result of an open. ``columns_do_not_fit`` opens nothing.
class LibraryOpenResponse(BaseModel):
    result: Literal["opened", "columns_do_not_fit"]
    missing_columns: list[str] = Field(description="The expected columns that the dataset does not have.")
    artifact: OpenedArtifact | None = None
    setup: SetupResponse | None = Field(default=None, description="The setup stage, when the UI came from a share.")


# The body of ``POST /artifact-library/shares``.
class ShareCreateRequest(BaseModel):
    artifact_id: str = Field(min_length=1, max_length=36, description="The artifact whose newest version to share.")
    email: str = Field(min_length=3, max_length=255, description="The email of the receiver's Skynet account.")


# The answer to a share. It is the same for an unknown email.
class ShareCreateResponse(BaseModel):
    result: Literal["sent"]


# One share as its owner sees it.
class SentShareResponse(BaseModel):
    id: str
    recipient_email: str
    version_number: int
    status: str
    created_at: datetime
    responded_at: datetime | None


# One share that waits for the receiver's answer.
class ReceivedShareResponse(BaseModel):
    id: str
    shared_by: str
    kind: str
    title: str
    version_number: int
    update: bool = Field(description="The receiver already has this UI; an accept adds the version and reruns setup.")
    created_at: datetime


# The body of ``POST /artifacts/{artifact_id}/setup/confirm``.
class SetupConfirmRequest(BaseModel):
    network: bool = Field(default=False, description="Let the UI's jobs use the network.")


def _asks_network(content: str) -> bool:
    """Tell whether an app's manifest asks for the build network.

    Args:
        content: The artifact's content. Only an app's content is a manifest and files.

    Returns:
        True when the content is an app whose manifest sets ``"network": true``.
    """
    try:
        data = json.loads(content)
    except ValueError:
        return False
    manifest = data.get("manifest") if isinstance(data, dict) else None
    return isinstance(manifest, dict) and manifest.get("network") is True


def setup_report(content: str, columns: list[str]) -> SetupReport:
    """Read what a UI's code does, for the receiver's setup stage.

    The read is a best-effort static scan and errs toward reporting: code
    that names a call reports it, even when it never runs. It is not a
    consent boundary. Code that builds its calls at run time reports
    ``dynamic``.

    Args:
        content: The UI code.
        columns: The dataset columns the UI expects.

    Returns:
        The report.
    """
    return SetupReport(
        reads_data="data.read" in content,
        writes_data="data.writeColumns" in content,
        columns=columns,
        storage="storage.set" in content or "storage.get" in content,
        model_calls="model.call" in content,
        jobs="jobs.start" in content,
        network=_NETWORK.search(content) is not None or _asks_network(content),
        connectors=sorted(set(_CONNECTOR.findall(content))),
        dynamic=_DYNAMIC.search(content) is not None,
    )


def _entry(record: LibraryEntryRecord) -> LibraryEntryResponse:
    """Build the response for one library entry.

    Args:
        record: The stored entry.

    Returns:
        The response.
    """
    return LibraryEntryResponse(
        id=record.id,
        kind=record.kind,
        title=record.title,
        latest_version=record.latest_version,
        shared_by=record.shared_by,
        columns=record.columns,
        role=record.role,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _sent(record: ShareRecord) -> SentShareResponse:
    """Build the owner's view of one share.

    Args:
        record: The stored share.

    Returns:
        The response.
    """
    return SentShareResponse(
        id=record.id,
        recipient_email=record.recipient_email,
        version_number=record.version_number,
        status=record.status,
        created_at=record.created_at,
        responded_at=record.responded_at,
    )


def _received(record: ShareRecord) -> ReceivedShareResponse:
    """Build the receiver's view of one share.

    Args:
        record: The stored share.

    Returns:
        The response.
    """
    return ReceivedShareResponse(
        id=record.id,
        shared_by=record.created_by,
        kind=record.kind,
        title=record.title,
        version_number=record.version_number,
        update=record.update,
        created_at=record.created_at,
    )


def _not_found() -> DomainError:
    """Build the 404 that a missing or foreign entry, artifact or share gets.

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


def named_dataset_columns(engine: Engine, username: str, record: ArtifactRecord) -> list[str]:
    """Pick the bound dataset's columns that the artifact's code names in quotes.

    Args:
        engine: The engine that holds the artifact and dataset tables.
        username: The artifact's owner.
        record: The artifact.

    Returns:
        The named columns; empty when no dataset of the owner is bound.
    """
    dataset_id = record.dataset_id
    if dataset_id is None or not is_storable(dataset_id):
        return []
    with Session(engine) as session:
        if dataset_owner(session, dataset_id) != normalize_username(username):
            return []
    datasets = DatasetLibraryStore(engine, PostgresDatasetBlobStore(engine))
    dataset = datasets.get_dataset(dataset_id)
    rows = datasets.get_rows(dataset_id) if dataset is not None else None
    if dataset is None or rows is None:
        return []
    named = set(_QUOTED.findall(record.content))
    return [name for name in dataset_columns(rows, dataset.column_schema) if name in named]


def autosave_to_library(engine: Engine, username: str, artifact_id: str) -> None:
    """Save the artifact's newest version to its owner's UI library.

    Every artifact goes to the library without a user action. The first save
    makes the entry; later saves add a version to the same entry. A full
    library, a pending setup stage or an unstorable title skips the save, so
    the artifact write itself never fails because of the library.

    Args:
        engine: The engine that holds the artifact tables.
        username: The artifact's owner.
        artifact_id: The artifact.
    """
    try:
        artifacts = ArtifactStore(engine)
        columns: list[str] = []
        # Only a bound dataset needs the code, which can be 1 MiB. Read it now, not from the write's own
        # result: a later write can commit before this save, and the save takes the newest code.
        if artifacts.bound_dataset(username, artifact_id) is not None:
            columns = named_dataset_columns(engine, username, artifacts.get(username, artifact_id))
        ArtifactLibraryStore(engine).save(username, artifact_id, columns=columns)
    except (ArtifactNotFoundError, ArtifactLibraryFullError, ArtifactTextUnstorableError):
        return
    except SQLAlchemyError:
        # The artifact write committed before this save; a database failure of
        # the library (such as a version race on a shared entry) must not fail it.
        logger.exception("Failed to save an artifact to the library")


def create_artifact_library_router(*, job_store: Any) -> APIRouter:
    """Build the UI library, share and setup routes.

    Args:
        job_store: Storage backend whose ``engine`` holds the artifact tables.

    Returns:
        The router.
    """
    router = APIRouter()
    library = ArtifactLibraryStore(job_store.engine)
    artifacts = ArtifactStore(job_store.engine)
    datasets = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine))

    def _own_dataset_columns(dataset_id: str, user: AuthenticatedUser) -> list[str]:
        """Read the columns of a dataset the caller owns.

        Args:
            dataset_id: The dataset.
            user: The caller.

        Returns:
            The column names.

        Raises:
            DomainError: 404 ``dataset.library.not_found`` when the dataset is
                missing or not the caller's.
        """
        if is_storable(dataset_id):
            with Session(job_store.engine) as session:
                owned = dataset_owner(session, dataset_id) == normalize_username(user.username)
            record = datasets.get_dataset(dataset_id) if owned else None
            rows = datasets.get_rows(dataset_id) if record is not None else None
            if record is not None and rows is not None:
                return dataset_columns(rows, record.column_schema)
        raise DomainError("dataset.library.not_found", status=404)

    def _columns(user: AuthenticatedUser, artifact_id: str, given: list[str] | None) -> list[str]:
        """Pick the manifest columns of a saved or shared version.

        Args:
            user: The caller.
            artifact_id: The artifact.
            given: The columns the caller named, if any.

        Returns:
            The given columns; else the bound dataset's columns that the code names in quotes.

        Raises:
            DomainError: 404 when the artifact is not the caller's.
        """
        if given is not None:
            return given
        try:
            record = artifacts.get(user.username, artifact_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        return named_dataset_columns(job_store.engine, user.username, record)

    def _setup(record: SetupRecord, library_columns: list[str]) -> SetupResponse:
        """Build the setup stage response.

        Args:
            record: The stored setup stage.
            library_columns: The columns the entry's newest version expects.

        Returns:
            The response.
        """
        return SetupResponse(
            artifact_id=record.artifact_id,
            state=record.state,  # type: ignore[arg-type]
            network_enabled=record.network_enabled,
            report=setup_report(record.content, library_columns),
        )

    def _save(
        user: AuthenticatedUser, artifact_id: str, columns: list[str] | None, **target: Any
    ) -> LibrarySaveResponse:
        """Save the artifact's newest version to the library.

        Args:
            user: The caller.
            artifact_id: The artifact.
            columns: The columns the caller named, if any.
            **target: ``title`` or ``entry_id`` for the store.

        Returns:
            The saved entry, or ``library_full``.

        Raises:
            DomainError: 404 when the artifact or the entry is not the caller's,
                or the entry has another kind; 422 when a text field holds a NUL
                or a lone surrogate.
        """
        manifest_columns = _columns(user, artifact_id, columns)
        try:
            record = library.save(user.username, artifact_id, columns=manifest_columns, **target)
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactLibraryFullError:
            return LibrarySaveResponse(result="library_full", limit=MAX_LIBRARY_ENTRIES)
        return LibrarySaveResponse(result="saved", entry=_entry(record), limit=MAX_LIBRARY_ENTRIES)

    @router.get(
        "/artifact-library",
        response_model=list[LibraryEntryResponse],
        operation_id="ui_library_list",
        summary="List the saved UIs of the caller's library, the newest change first",
        tags=["agent"],
    )
    def list_library(user: AuthenticatedUserDep) -> list[LibraryEntryResponse]:
        """List the caller's UI library.

        Args:
            user: The caller.

        Returns:
            The entries.
        """
        return [_entry(record) for record in library.list_entries(user.username)]

    @router.post(
        "/artifact-library",
        response_model=LibrarySaveResponse,
        operation_id="ui_library_save",
        summary="Save an artifact's newest version to the UI library",
        tags=["agent"],
    )
    def save_to_library(body: LibrarySaveRequest, user: AuthenticatedUserDep) -> LibrarySaveResponse:
        """Save an artifact's newest version, as a new entry or the next version of its entry.

        Args:
            body: The artifact, an optional name and the expected columns.
            user: The caller.

        Returns:
            The entry, or ``library_full`` at the limit.
        """
        return _save(user, body.artifact_id, body.columns, title=body.title)

    @router.post(
        "/artifact-library/{entry_id}/versions",
        response_model=LibrarySaveResponse,
        operation_id="ui_library_update",
        summary="Add an artifact's newest version to an existing UI library entry",
        tags=["agent"],
    )
    def update_library_entry(
        entry_id: str, body: LibraryUpdateRequest, user: AuthenticatedUserDep
    ) -> LibrarySaveResponse:
        """Add an artifact's newest version to one entry.

        Args:
            entry_id: The entry.
            body: The artifact and the expected columns.
            user: The caller.

        Returns:
            The entry after the update.
        """
        return _save(user, body.artifact_id, body.columns, entry_id=entry_id)

    @router.post(
        "/artifact-library/{entry_id}/open",
        response_model=LibraryOpenResponse,
        operation_id="ui_library_open",
        summary="Open a saved UI as a new artifact in a chat, optionally on a named dataset",
        tags=["agent"],
    )
    def open_library_entry(entry_id: str, body: LibraryOpenRequest, user: AuthenticatedUserDep) -> LibraryOpenResponse:
        """Open an entry as a new artifact with empty storage and no budget.

        Args:
            entry_id: The entry.
            body: The chat and the optional dataset.
            user: The caller.

        Returns:
            The artifact and its setup stage; or ``columns_do_not_fit`` with
            the expected columns that the dataset does not have.

        Raises:
            DomainError: 404 when the entry, the chat or the dataset is not the
                caller's; 413 when the code is above the content limit.
        """
        try:
            record, _content = library.get(user.username, entry_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        if body.dataset_id is not None:
            present = set(_own_dataset_columns(body.dataset_id, user))
            missing = [name for name in record.columns if name not in present]
            if missing:
                return LibraryOpenResponse(result="columns_do_not_fit", missing_columns=missing)
        try:
            artifact, entry = library.open(
                user.username, entry_id, conversation_id=body.conversation_id, dataset_id=body.dataset_id
            )
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactContentTooLargeError:
            raise DomainError("artifacts.content_too_large", status=413) from None
        setup = None
        if artifact.setup_state is not None:
            setup = _setup(library.setup(user.username, artifact.id), entry.columns)
        return LibraryOpenResponse(result="opened", missing_columns=[], artifact=_opened(artifact), setup=setup)

    @router.patch("/artifact-library/{entry_id}", response_model=LibraryEntryResponse, summary="Rename a saved UI")
    def rename_library_entry(
        entry_id: str, body: LibraryRenameRequest, user: AuthenticatedUserDep
    ) -> LibraryEntryResponse:
        """Rename one entry.

        Args:
            entry_id: The entry.
            body: The new name.
            user: The caller.

        Returns:
            The entry after the change.

        Raises:
            DomainError: 404 when not the caller's; 422 for a NUL or a lone surrogate.
        """
        try:
            return _entry(library.rename(user.username, entry_id, body.title))
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None

    @router.delete("/artifact-library/{entry_id}", status_code=204, summary="Delete a saved UI and its versions")
    def delete_library_entry(entry_id: str, user: AuthenticatedUserDep) -> None:
        """Delete one entry. Artifacts opened from it stay.

        Args:
            entry_id: The entry.
            user: The caller.

        Raises:
            DomainError: 404 when not the caller's.
        """
        try:
            library.delete(user.username, entry_id)
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.post(
        "/artifact-library/shares", response_model=ShareCreateResponse, summary="Share a UI with a Skynet account"
    )
    def create_share(body: ShareCreateRequest, user: AuthenticatedUserDep) -> ShareCreateResponse:
        """Share an artifact's newest code and manifest by email.

        The answer is the same whether the email has a Skynet account or not.

        Args:
            body: The artifact and the receiver's email.
            user: The owner.

        Returns:
            ``sent``.

        Raises:
            DomainError: 404 when the artifact is not the caller's or its kind
                cannot be shared; 429 above 20 shares in an hour; 422 for a NUL
                or a lone surrogate.
        """
        columns = _columns(user, body.artifact_id, None)
        try:
            library.share(user.username, body.artifact_id, email=body.email, columns=columns)
        except (ArtifactNotFoundError, ArtifactNotShareableError):
            raise _not_found() from None
        except ArtifactTextUnstorableError:
            raise _unstorable() from None
        except ArtifactShareRateError as error:
            raise DomainError("rate_limit.exceeded", status=429, params={"retry_after": error.retry_after}) from None
        return ShareCreateResponse(result="sent")

    @router.get(
        "/artifact-library/shares/sent", response_model=list[SentShareResponse], summary="List the shares of one UI"
    )
    def list_sent_shares(
        user: AuthenticatedUserDep, artifact_id: Annotated[str, Query(min_length=1, max_length=36)]
    ) -> list[SentShareResponse]:
        """List the owner's shares of one artifact.

        Args:
            user: The owner.
            artifact_id: The artifact.

        Returns:
            The shares, newest first.

        Raises:
            DomainError: 404 when the artifact is not the caller's.
        """
        try:
            return [_sent(record) for record in library.sent(user.username, artifact_id)]
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.post(
        "/artifact-library/shares/{share_id}/stop",
        response_model=SentShareResponse,
        summary="Stop a share that the receiver did not accept",
    )
    def stop_share(share_id: str, user: AuthenticatedUserDep) -> SentShareResponse:
        """Stop one pending share.

        Args:
            share_id: The share.
            user: The owner.

        Returns:
            The share after the stop.

        Raises:
            DomainError: 404 when no pending share of the caller matches.
        """
        try:
            return _sent(library.stop(user.username, share_id))
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.get(
        "/artifact-library/shares/received",
        response_model=list[ReceivedShareResponse],
        summary="List the UI shares that wait for the caller's answer",
    )
    def list_received_shares(user: AuthenticatedUserDep) -> list[ReceivedShareResponse]:
        """List the pending shares to the caller.

        Args:
            user: The receiver.

        Returns:
            The shares, oldest first.
        """
        return [_received(record) for record in library.received(user.username)]

    @router.post(
        "/artifact-library/shares/{share_id}/accept",
        response_model=LibrarySaveResponse,
        summary="Accept a UI share into the caller's library",
    )
    def accept_share(share_id: str, user: AuthenticatedUserDep) -> LibrarySaveResponse:
        """Accept one share. It becomes a library entry, or a new version of one; no chat is made.

        Args:
            share_id: The share.
            user: The receiver.

        Returns:
            The entry, or ``library_full`` at the limit.

        Raises:
            DomainError: 404 when no pending share to the caller matches.
        """
        try:
            record = library.accept(user.username, share_id)
        except ArtifactNotFoundError:
            raise _not_found() from None
        except ArtifactLibraryFullError:
            return LibrarySaveResponse(result="library_full", limit=MAX_LIBRARY_ENTRIES)
        return LibrarySaveResponse(result="saved", entry=_entry(record), limit=MAX_LIBRARY_ENTRIES)

    @router.post("/artifact-library/shares/{share_id}/decline", status_code=204, summary="Decline a UI share")
    def decline_share(share_id: str, user: AuthenticatedUserDep) -> None:
        """Decline one share; its notice goes away.

        Args:
            share_id: The share.
            user: The receiver.

        Raises:
            DomainError: 404 when no pending share to the caller matches.
        """
        try:
            library.decline(user.username, share_id)
        except ArtifactNotFoundError:
            raise _not_found() from None

    def _setup_for(user: AuthenticatedUser, record: SetupRecord) -> SetupResponse:
        """Build the setup stage response with the columns of the artifact's library entry.

        Args:
            user: The caller.
            record: The stored setup stage.

        Returns:
            The response.
        """
        columns: list[str] = []
        if record.library_entry_id is not None:
            try:
                columns = library.get(user.username, record.library_entry_id)[0].columns
            except ArtifactNotFoundError:
                columns = []
        return _setup(record, columns)

    @router.get(
        "/artifacts/{artifact_id}/setup",
        response_model=SetupResponse,
        summary="Read the setup stage of an artifact opened from a shared UI",
    )
    def get_setup(artifact_id: str, user: AuthenticatedUserDep) -> SetupResponse:
        """Read one artifact's setup stage and what its code does.

        Args:
            artifact_id: The artifact.
            user: The owner.

        Returns:
            The setup stage.

        Raises:
            DomainError: 404 when the artifact is not the caller's.
        """
        try:
            return _setup_for(user, library.setup(user.username, artifact_id))
        except ArtifactNotFoundError:
            raise _not_found() from None

    @router.post(
        "/artifacts/{artifact_id}/setup/confirm",
        response_model=SetupResponse,
        summary="Confirm the setup stage of a shared UI",
    )
    def confirm_setup(artifact_id: str, body: SetupConfirmRequest, user: AuthenticatedUserDep) -> SetupResponse:
        """Confirm one artifact's setup stage with the receiver's network choice.

        Args:
            artifact_id: The artifact.
            body: Whether the UI's jobs may use the network.
            user: The owner.

        Returns:
            The setup stage after the change.

        Raises:
            DomainError: 404 when the artifact is not the caller's.
        """
        try:
            return _setup_for(user, library.confirm_setup(user.username, artifact_id, network=body.network))
        except ArtifactNotFoundError:
            raise _not_found() from None

    return router


def _opened(record: ArtifactRecord) -> OpenedArtifact:
    """Build the summary of the artifact that an open made.

    Args:
        record: The new artifact.

    Returns:
        The summary.
    """
    return OpenedArtifact(
        id=record.id,
        conversation_id=record.conversation_id,
        kind=record.kind,
        title=record.title,
        dataset_id=record.dataset_id,
        latest_version=record.latest_version,
    )
