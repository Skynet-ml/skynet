"""Persistence for artifacts and their immutable versions (SKY-1046).

An artifact is a page the agent builds in a chat. It is a workspace object:
any chat of its owner can list, open and change it (SKY-1111). Each change
writes a new full copy of the content as the next version; no version is ever
changed.
Every read and write names the owner, so a caller never sees or changes an
artifact of another account: the store answers as if it did not exist.
"""

from __future__ import annotations

import hashlib
import json
import math
import secrets
from collections.abc import Callable, Collection, Hashable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import ColumnElement, Select, and_, case, delete, false, func, or_, select, text, update
from sqlalchemy.engine import CursorResult, Engine, Row
from sqlalchemy.orm import Session, defer

from ..billing.budget_amounts import ceil_cents
from ..constants import PAYLOAD_OVERVIEW_NAME
from .models import (
    AgentConversationModel,
    AgentMessageModel,
    ArtifactConnectorGrantModel,
    ArtifactJobModel,
    ArtifactLibraryEntryModel,
    ArtifactLibraryShareGrantModel,
    ArtifactLibraryShareLinkModel,
    ArtifactLibraryVersionModel,
    ArtifactModel,
    ArtifactShareModel,
    ArtifactStorageModel,
    ArtifactVersionModel,
    ExecutionOperationModel,
    JobModel,
    UserModel,
)

ArtifactKind = Literal["markdown", "code", "html", "svg", "diagram", "react", "component_view", "app"]
MAX_CONTENT_BYTES = 1024 * 1024
MAX_STORAGE_KEY_CHARS = 200
MAX_STORAGE_VALUE_BYTES = 256 * 1024
MAX_STORAGE_ARTIFACT_BYTES = 5 * 1024 * 1024
# The bridge's own limit. The response serializer fails far deeper, so a deeper value
# would save and then break every read of it.
MAX_JSON_DEPTH = 64
_HOUR = timedelta(hours=1)

# The tables that hang off one artifact. Postgres cascades them from the
# artifact row; they are deleted explicitly too, because SQLite runs with
# foreign keys off unless a connection turns them on.
_ARTIFACT_CHILDREN = (
    ArtifactVersionModel,
    ArtifactStorageModel,
    ArtifactShareModel,
    ArtifactJobModel,
    ArtifactConnectorGrantModel,
)


class ArtifactNotFoundError(LookupError):
    """The artifact, version or chat does not exist for this owner."""


class ArtifactContentTooLargeError(ValueError):
    """The content of a version is larger than :data:`MAX_CONTENT_BYTES`."""


class ArtifactTextUnstorableError(ValueError):
    """A text field holds a NUL or a lone surrogate, which PostgreSQL text cannot store."""


class ArtifactStorageLimitError(ValueError):
    """A storage write goes above the limit for one key or for the whole artifact."""

    def __init__(self, limit: Literal["key", "artifact"]) -> None:
        """Keep which limit the write broke.

        Args:
            limit: ``"key"`` for one value above 256 KB, ``"artifact"`` above 5 MB in total.
        """
        super().__init__(f"storage {limit} limit")
        self.limit = limit


class ArtifactEditMatchError(ValueError):
    """The text to replace does not occur exactly once in the newest version."""

    def __init__(self, count: int) -> None:
        """Keep how many times the text occurs.

        Args:
            count: The number of matches: 0, or 2 for two or more.
        """
        super().__init__(f"old_string matches {count} times")
        self.count = count


@dataclass(frozen=True)
class ArtifactRecord:
    """An artifact with the content of its newest version."""

    id: str
    username: str
    # The chat that made it; None after that chat is deleted.
    conversation_id: str | None
    kind: str
    title: str
    dataset_id: str | None
    budget_id: str | None
    budget_cap_cents: int | None
    latest_version: int
    content: str
    created_at: datetime
    updated_at: datetime
    # A shared UI's setup stage (SKY-1057); None for an artifact that did not come from a share.
    setup_state: str | None = None
    network_enabled: bool = False


@dataclass(frozen=True)
class ArtifactBindingRecord:
    """The dataset and the budget an artifact binds to, with no content."""

    dataset_id: str | None
    budget_id: str | None


# The most artifacts one workspace list returns.
WORKSPACE_LIST_LIMIT = 200


@dataclass(frozen=True)
class ArtifactSummaryRecord:
    """One artifact in the workspace list: no content, and the chat that made it."""

    id: str
    conversation_id: str | None
    conversation_title: str | None
    kind: str
    title: str
    latest_version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ArtifactVersionRecord:
    """One immutable version of an artifact."""

    artifact_id: str
    number: int
    content: str
    message_id: str | None
    created_at: datetime


def _check_size(content: str) -> None:
    """Refuse content larger than :data:`MAX_CONTENT_BYTES` in UTF-8.

    Args:
        content: The full content of a version.

    Raises:
        ArtifactContentTooLargeError: When the content is too large.
    """
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ArtifactContentTooLargeError


def is_storable(value: str | None) -> bool:
    """Tell whether a PostgreSQL text column can hold a value.

    Args:
        value: The text, or ``None``.

    Returns:
        False when the text holds a NUL or a lone surrogate, which UTF-8 cannot encode.
    """
    if value is None:
        return True
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def storable_text(text: str) -> str:
    """Return a text without what a PostgreSQL text column cannot hold.

    Args:
        text: The text, for example the output of a program.

    Returns:
        The text with no NUL, and with a question mark in place of each lone surrogate.
    """
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _check_storable(*values: str | None) -> None:
    """Refuse text that a PostgreSQL text column cannot hold.

    Args:
        values: The text fields of one write.

    Raises:
        ArtifactTextUnstorableError: When a value holds a NUL or a lone surrogate.
    """
    if not all(is_storable(value) for value in values):
        raise ArtifactTextUnstorableError


def _map_text(value: Any, change: Callable[[str], str]) -> Any:
    """Change each string of a JSON value.

    Args:
        value: A decoded JSON value.
        change: Makes the new string.

    Returns:
        The value with the new strings, keys included.
    """
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {_map_text(key, change): _map_text(item, change) for key, item in value.items()}
    if isinstance(value, list):
        return [_map_text(item, change) for item in value]
    return value


def _join_halves(text: str) -> str:
    """Join each character that is split into its two halves, and replace each half that is alone.

    Args:
        text: The text.

    Returns:
        Text that UTF-8 can hold; correct text comes back unchanged.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        joined = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
        return joined.encode("utf-8", "replace").decode("utf-8")
    return text


def make_well_formed(value: Any) -> Any:
    """Join or replace each half character in a JSON value, for a client that sends the text on.

    Args:
        value: A decoded JSON value.

    Returns:
        The value with strings that UTF-8 can hold, keys included. A NUL stays, unlike in :func:`make_storable`.
    """
    return _map_text(value, _join_halves)


class HalfCharacterJoiner:
    """Make streamed text well-formed when a sender cuts a character between two parts.

    A first half at the end of a part waits for the next part of the same text.
    A half that is still alone when the text ends is dropped.
    """

    def __init__(self) -> None:
        """Start with no half that waits."""
        self._held: dict[Hashable, str] = {}

    def take(self, key: Hashable) -> str:
        """Forget the half that waits in one text.

        Args:
            key: Names the text.

        Returns:
            The half, or an empty string.
        """
        return self._held.pop(key, "")

    def join(self, key: Hashable, part: str) -> str:
        """Return the text to send for one part.

        Args:
            key: Names the text that the part belongs to.
            part: The new part.

        Returns:
            The text that is complete now.
        """
        if not part:
            return part
        text = self.take(key) + part
        if "\ud800" <= text[-1] <= "\udbff":
            self._held[key] = text[-1]
            text = text[:-1]
        return _join_halves(text)


def make_storable(value: Any) -> Any:
    """Drop each NUL and replace each lone surrogate in a JSON value, which PostgreSQL and UTF-8 cannot hold.

    Args:
        value: A decoded JSON value.

    Returns:
        The value with clean strings, keys included.
    """
    # A character split into its two halves reads back whole from a JSON column, so join it before the replace.
    return _map_text(value, lambda text: _join_halves(text.replace("\x00", "")))


def is_json_storable(value: Any) -> bool:
    """Tell whether a JSON value is storable: its strings, keys included, and its numbers.

    Args:
        value: A decoded JSON value.

    Returns:
        False when any string holds a NUL or a lone surrogate, any number is
        NaN or infinite, which Postgres JSON cannot hold, or the value nests
        deeper than :data:`MAX_JSON_DEPTH`.
    """
    # A loop, not recursion: a deeply nested value must give False, not a RecursionError.
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            return False
        if isinstance(item, str):
            if not is_storable(item):
                return False
        elif isinstance(item, float):
            if not math.isfinite(item):
                return False
        elif isinstance(item, dict):
            if not all(is_storable(str(key)) for key in item):
                return False
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
    return True


def _storage_key(username: str, key: str) -> str:
    """Build the stored key that keeps one user's values apart from another's.

    ``artifact_storage`` has no user column, so the user goes into the key.
    A hash keeps the key short and the address out of the row.

    Args:
        username: The user who owns the value.
        key: The key the page chose.

    Returns:
        The stored key.
    """
    return f"{hashlib.sha256(username.encode('utf-8')).hexdigest()[:16]}/{key}"


def _match_count(content: str, old_string: str) -> int:
    """Count the matches of ``old_string`` in ``content``, stopping at 2.

    Matches can overlap, because each one is a separate place to replace:
    ``"aa"`` occurs twice in ``"aaa"``, where ``str.count`` finds it once.

    Args:
        content: The newest content.
        old_string: The text to find; empty text matches nothing.

    Returns:
        0, 1, or 2 when the text occurs two or more times.
    """
    if not old_string:
        return 0
    first = content.find(old_string)
    if first == -1:
        return 0
    return 1 if content.find(old_string, first + 1) == -1 else 2


def _to_record(row: ArtifactModel, content: str) -> ArtifactRecord:
    """Project an artifact row and its newest content into a record.

    Args:
        row: The artifact row.
        content: The content of its newest version.

    Returns:
        The record.
    """
    return ArtifactRecord(
        id=row.id,
        username=row.username,
        conversation_id=row.conversation_id,
        kind=row.kind,
        title=row.title,
        dataset_id=row.dataset_id,
        budget_id=row.budget_id,
        budget_cap_cents=row.budget_cap_cents,
        latest_version=row.latest_version,
        content=content,
        created_at=row.created_at,
        updated_at=row.updated_at,
        setup_state=row.setup_state,
        network_enabled=row.network_enabled,
    )


def _to_version(row: ArtifactVersionModel) -> ArtifactVersionRecord:
    """Project a version row into a record.

    Args:
        row: The version row.

    Returns:
        The record.
    """
    return ArtifactVersionRecord(
        artifact_id=row.artifact_id,
        number=row.number,
        content=row.content,
        message_id=row.message_id,
        created_at=row.created_at,
    )


def delete_artifact_rows(session: Session, artifact_ids: list[str]) -> int:
    """Delete the artifacts and every row that hangs off them, in the caller's transaction.

    Args:
        session: An open session; the caller commits.
        artifact_ids: The artifacts to delete.

    Returns:
        The number of deleted rows.
    """
    if not artifact_ids:
        return 0
    # A bulk DELETE locks rows in physical order; lock the jobs in id order first,
    # as every query that locks many job rows does, so a chat delete cannot deadlock it.
    session.execute(
        select(ArtifactJobModel.id)
        .where(ArtifactJobModel.artifact_id.in_(artifact_ids))
        .order_by(ArtifactJobModel.id)
        .with_for_update()
    )
    deleted = 0
    for model in _ARTIFACT_CHILDREN:
        result = session.execute(
            delete(model).where(model.artifact_id.in_(artifact_ids)),
            execution_options={"synchronize_session": False},
        )
        deleted += result.rowcount or 0
    result = session.execute(
        delete(ArtifactModel).where(ArtifactModel.id.in_(artifact_ids)),
        execution_options={"synchronize_session": False},
    )
    return deleted + (result.rowcount or 0)


def owns_chat(engine: Engine, username: str, conversation_id: str) -> bool:
    """Tell whether a chat exists and belongs to a user.

    Args:
        engine: The database.
        username: The user.
        conversation_id: The chat.

    Returns:
        True when the chat is the user's.
    """
    if not is_storable(conversation_id):
        return False
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, conversation_id)
        return chat is not None and chat.username == username


def release_conversation_artifacts(session: Session, conversation_ids: list[str]) -> int:
    """Unlink the artifacts and jobs of chats about to be deleted, in the caller's transaction.

    An artifact is a workspace object, so a chat delete keeps it and only
    clears the chat that made it. A job that the chat started goes back to
    its artifact's chat. A job whose notice the chat already got counts as
    delivered, so the artifact's chat does not take a notice for a job it
    never started. The FKs clear the chat ids on Postgres too; these updates
    also cover a database that does not enforce them.

    Args:
        session: An open session; the caller commits.
        conversation_ids: The chats about to be deleted.

    Returns:
        The number of unlinked artifacts.
    """
    if not conversation_ids:
        return 0
    # Lock the jobs that report to these chats before the chats go: also the
    # jobs with no chat of their own, which report to their artifact's chat.
    # A worker that ends one of them then either commits its notice before the
    # delete, or waits and reads the cleared chat; it never inserts a notice
    # into a chat that the delete removes under it.
    # Every query that locks many job rows locks them in id order, so two of
    # them never wait on each other in a cycle.
    jobs = session.scalars(
        select(ArtifactJobModel)
        .join(ArtifactModel, ArtifactModel.id == ArtifactJobModel.artifact_id)
        .where(
            or_(
                ArtifactJobModel.conversation_id.in_(conversation_ids),
                ArtifactJobModel.conversation_id.is_(None) & ArtifactModel.conversation_id.in_(conversation_ids),
            )
        )
        .options(defer(ArtifactJobModel.request))
        .order_by(ArtifactJobModel.id)
        .with_for_update(of=ArtifactJobModel)
    )
    for job in jobs:
        if job.conversation_id is None:
            continue
        job.conversation_id = None
        result = job.result or {}
        if result.get("noticed"):
            job.result = {**result, "delivered": True}
    session.flush()
    result = session.execute(
        update(ArtifactModel).where(ArtifactModel.conversation_id.in_(conversation_ids)).values(conversation_id=None),
        execution_options={"synchronize_session": False},
    )
    return cast(CursorResult[Any], result).rowcount or 0


class ArtifactStore:
    """Owner-scoped reads and writes of artifacts and their versions."""

    def __init__(self, engine: Engine) -> None:
        """Bind the store to a database engine.

        Args:
            engine: The engine that holds the artifact tables.
        """
        self._engine = engine

    def _owned(self, session: Session, username: str, artifact_id: str, *, lock: bool = False) -> ArtifactModel:
        """Load one artifact of the owner.

        Args:
            session: An open session.
            username: The owner.
            artifact_id: The artifact.
            lock: Lock the row, so two writers number their versions in turn.

        Returns:
            The artifact row.

        Raises:
            ArtifactNotFoundError: When it does not exist or another account owns it.
        """
        if not is_storable(artifact_id):
            raise ArtifactNotFoundError
        query = select(ArtifactModel).where(ArtifactModel.id == artifact_id, ArtifactModel.username == username)
        if lock:
            query = query.with_for_update()
        row = session.scalar(query)
        if row is None:
            raise ArtifactNotFoundError
        return row

    @staticmethod
    def _content(session: Session, artifact_id: str, number: int) -> str:
        """Read the content of one version.

        Args:
            session: An open session.
            artifact_id: The artifact.
            number: The version number.

        Returns:
            The content, or an empty string when the version is missing.
        """
        row = session.get(ArtifactVersionModel, (artifact_id, number))
        return row.content if row is not None else ""

    def _append(self, session: Session, row: ArtifactModel, content: str, message_id: str | None) -> ArtifactRecord:
        """Write the next version of a locked artifact and commit.

        A write from the same message as the newest version replaces that
        version, so one agent turn makes one version, not one per edit.

        Args:
            session: The session that holds the lock.
            row: The artifact row.
            content: The full new content.
            message_id: The chat message that made the version.

        Returns:
            The artifact after the write.
        """
        now = datetime.now(UTC)
        row.updated_at = now
        latest = None
        if message_id is not None:
            # Only the message id is compared, and the code can be 1 MiB, so do not read it.
            latest = session.get(
                ArtifactVersionModel, (row.id, row.latest_version), options=[defer(ArtifactVersionModel.content)]
            )
        if latest is not None and latest.message_id == message_id:
            latest.content = content
            session.commit()
            session.refresh(row)
            return _to_record(row, content)
        row.latest_version += 1
        session.add(
            ArtifactVersionModel(
                artifact_id=row.id, number=row.latest_version, content=content, message_id=message_id, created_at=now
            )
        )
        session.commit()
        session.refresh(row)
        return _to_record(row, content)

    def create(
        self,
        username: str,
        *,
        conversation_id: str,
        kind: str,
        title: str,
        content: str,
        dataset_id: str | None = None,
        message_id: str | None = None,
        library_entry_id: str | None = None,
        setup_state: str | None = None,
    ) -> ArtifactRecord:
        """Create an artifact in one of the owner's chats, with its first version.

        Args:
            username: The owner.
            conversation_id: The owner's chat that makes the artifact.
            kind: One of :data:`ArtifactKind`.
            title: The title.
            content: The full content of version 1.
            dataset_id: The dataset the artifact binds to, if any.
            message_id: The chat message that made it.
            library_entry_id: The library entry it opens from, if any (SKY-1057).
            setup_state: ``pending`` for a shared UI that waits for its setup stage.

        Returns:
            The new artifact.

        Raises:
            ArtifactNotFoundError: When the chat does not exist for this owner.
            ArtifactTextUnstorableError: When a text field holds a NUL or a lone surrogate.
            ArtifactContentTooLargeError: When the content is too large.
        """
        _check_storable(conversation_id, title, content, dataset_id, message_id)
        _check_size(content)
        with Session(self._engine) as session:
            chat = session.get(AgentConversationModel, conversation_id)
            if chat is None or chat.username != username:
                raise ArtifactNotFoundError
            now = datetime.now(UTC)
            row = ArtifactModel(
                id=str(uuid4()),
                username=username,
                conversation_id=conversation_id,
                kind=kind,
                title=title,
                dataset_id=dataset_id,
                library_entry_id=library_entry_id,
                setup_state=setup_state,
                latest_version=0,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return self._append(session, row, content, message_id)

    def rewrite(
        self, username: str, artifact_id: str, *, content: str, message_id: str | None = None
    ) -> ArtifactRecord:
        """Write a new version with the full new content.

        Args:
            username: The owner.
            artifact_id: The artifact.
            content: The full new content.
            message_id: The chat message that made the version.

        Returns:
            The artifact after the write.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When the content or message id holds a NUL or a lone surrogate.
            ArtifactContentTooLargeError: When the content is too large.
        """
        _check_storable(content, message_id)
        _check_size(content)
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            return self._append(session, row, content, message_id)

    def update(
        self,
        username: str,
        artifact_id: str,
        *,
        old_string: str,
        new_string: str,
        message_id: str | None = None,
    ) -> ArtifactRecord:
        """Write a new version that replaces one exact match in the newest content.

        Args:
            username: The owner.
            artifact_id: The artifact.
            old_string: The text to replace; it must occur exactly once.
            new_string: The replacement text.
            message_id: The chat message that made the version.

        Returns:
            The artifact after the write.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When ``new_string`` or the message id holds a NUL or a lone surrogate.
            ArtifactEditMatchError: When ``old_string`` does not occur exactly once.
            ArtifactContentTooLargeError: When the result is too large.
        """
        # Stored content is always storable, so an unstorable old_string never
        # matches and gets the no-match answer.
        _check_storable(new_string, message_id)
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            current = self._content(session, row.id, row.latest_version)
            count = _match_count(current, old_string)
            if count != 1:
                raise ArtifactEditMatchError(count)
            content = current.replace(old_string, new_string, 1)
            _check_size(content)
            return self._append(session, row, content, message_id)

    def bound_dataset(self, username: str, artifact_id: str) -> str | None:
        """Read which dataset an artifact is bound to, without its content.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The dataset's id, or None when no dataset is bound.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            return self._owned(session, username, artifact_id).dataset_id

    def get(self, username: str, artifact_id: str) -> ArtifactRecord:
        """Read an artifact with its newest content.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The artifact.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id)
            return _to_record(row, self._content(session, row.id, row.latest_version))

    def bindings_after_setup(self, username: str, artifact_id: str) -> ArtifactBindingRecord:
        """Read what an artifact binds to, once it is not waiting for its setup stage.

        The bridge reads this on every call, so it leaves out the content.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The dataset and the budget.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner, or (as
                :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
        """
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id)
            if row.setup_state == SETUP_PENDING:
                raise ArtifactSetupPendingError
            return ArtifactBindingRecord(dataset_id=row.dataset_id, budget_id=row.budget_id)

    def require_setup_done(self, username: str, artifact_id: str) -> None:
        """Check that the artifact exists for this owner and is not waiting for its setup stage.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner, or (as
                :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
        """
        self.bindings_after_setup(username, artifact_id)

    def list_summaries(self, username: str, *, limit: int = WORKSPACE_LIST_LIMIT) -> list[ArtifactSummaryRecord]:
        """List the owner's artifacts from every chat, newest change first, with no content.

        Args:
            username: The owner.
            limit: The most artifacts to return.

        Returns:
            The artifacts.
        """
        with Session(self._engine) as session:
            rows = session.execute(
                select(
                    ArtifactModel.id,
                    ArtifactModel.conversation_id,
                    AgentConversationModel.title,
                    ArtifactModel.kind,
                    ArtifactModel.title,
                    ArtifactModel.latest_version,
                    ArtifactModel.created_at,
                    ArtifactModel.updated_at,
                )
                .outerjoin(AgentConversationModel, AgentConversationModel.id == ArtifactModel.conversation_id)
                .where(ArtifactModel.username == username)
                .order_by(ArtifactModel.updated_at.desc(), ArtifactModel.id)
                .limit(limit)
            ).all()
            return [ArtifactSummaryRecord(*row) for row in rows]

    def list_versions(self, username: str, artifact_id: str) -> list[ArtifactVersionRecord]:
        """List every version of an artifact, oldest first.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The versions.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id)
            rows = session.scalars(
                select(ArtifactVersionModel)
                .where(ArtifactVersionModel.artifact_id == artifact_id)
                .order_by(ArtifactVersionModel.number)
            ).all()
            return [_to_version(row) for row in rows]

    def get_version(self, username: str, artifact_id: str, number: int) -> ArtifactVersionRecord:
        """Read one version of an artifact.

        Args:
            username: The owner.
            artifact_id: The artifact.
            number: The version number.

        Returns:
            The version.

        Raises:
            ArtifactNotFoundError: When the artifact or the version does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id)
            row = session.get(ArtifactVersionModel, (artifact_id, number))
            if row is None:
                raise ArtifactNotFoundError
            return _to_version(row)

    def bind_dataset(self, username: str, artifact_id: str, dataset_id: str) -> ArtifactBindingRecord:
        """Bind the artifact to a dataset; the caller checks that the owner owns the dataset.

        Args:
            username: The owner.
            artifact_id: The artifact.
            dataset_id: The dataset the Data block reads and writes.

        Returns:
            The dataset and the budget after the change.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When the dataset id holds a NUL or a lone surrogate.
        """
        _check_storable(dataset_id)
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            row.dataset_id = dataset_id
            row.updated_at = datetime.now(UTC)
            bindings = ArtifactBindingRecord(dataset_id=row.dataset_id, budget_id=row.budget_id)
            session.commit()
            return bindings

    def rename(self, username: str, artifact_id: str, title: str) -> ArtifactRecord:
        """Rename an artifact. The content and the versions do not change.

        Args:
            username: The owner.
            artifact_id: The artifact.
            title: The new title.

        Returns:
            The artifact after the change.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When the title holds a NUL or a lone surrogate.
        """
        _check_storable(title)
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            row.title = title
            row.updated_at = datetime.now(UTC)
            session.commit()
            session.refresh(row)
            return _to_record(row, self._content(session, row.id, row.latest_version))

    def set_budget(self, username: str, artifact_id: str, budget_id: str, cap_cents: int) -> ArtifactRecord:
        """Keep the artifact's execution budget and the cap the user set (SKY-1050).

        Args:
            username: The owner.
            artifact_id: The artifact.
            budget_id: The owner's execution budget for the artifact's model calls.
            cap_cents: The cap, the total of that budget. The kept cap never
                falls, so a slower concurrent request cannot write an older cap.

        Returns:
            The artifact after the change.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            row.budget_id = budget_id
            row.budget_cap_cents = max(cap_cents, row.budget_cap_cents or 0)
            row.updated_at = datetime.now(UTC)
            session.commit()
            session.refresh(row)
            return _to_record(row, self._content(session, row.id, row.latest_version))

    def mark_label_write(self, username: str, artifact_id: str) -> None:
        """Record the first data write of the artifact, for the label-to-run rate.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id)
            if row.first_label_write_at is None:
                row.first_label_write_at = datetime.now(UTC)
                session.commit()

    def storage_get(self, username: str, artifact_id: str, key: str) -> tuple[bool, Any]:
        """Read one stored value of the artifact for this user.

        Args:
            username: The owner, who is also the user the value belongs to.
            artifact_id: The artifact.
            key: The key.

        Returns:
            Whether the key exists, and its value (``None`` when it does not).

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner, or (as
                :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
        """
        with Session(self._engine) as session:
            if self._owned(session, username, artifact_id).setup_state == SETUP_PENDING:
                raise ArtifactSetupPendingError
            if not is_storable(key):
                return False, None
            row = session.get(ArtifactStorageModel, (artifact_id, _storage_key(username, key)))
            return (True, row.value) if row is not None else (False, None)

    def storage_set(self, username: str, artifact_id: str, key: str, value: Any) -> int:
        """Store one JSON value of the artifact for this user; ``None`` deletes the key.

        Args:
            username: The owner, who is also the user the value belongs to.
            artifact_id: The artifact.
            key: The key, at most :data:`MAX_STORAGE_KEY_CHARS` characters.
            value: Any JSON value, or ``None`` to delete the key.

        Returns:
            The bytes that the artifact's storage uses after the write.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
            ArtifactTextUnstorableError: When the key or a string in the value holds a NUL or a lone surrogate.
            ArtifactStorageLimitError: When the value or the artifact's total goes above its limit.
        """
        if not (is_storable(key) and is_json_storable(value)):
            raise ArtifactTextUnstorableError
        size = len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if value is not None and size > MAX_STORAGE_VALUE_BYTES:
            raise ArtifactStorageLimitError("key")
        # The artifact's total counts the key too, so many small values with long keys
        # cannot pass the 5 MB limit.
        size += len(key.encode("utf-8"))
        stored_key = _storage_key(username, key)
        with Session(self._engine) as session:
            # The artifact row lock serializes writers, so two keys cannot pass
            # the 5 MB check together.
            self._owned(session, username, artifact_id, lock=True)
            existing = session.get(ArtifactStorageModel, (artifact_id, stored_key))
            if value is None:
                if existing is not None:
                    session.delete(existing)
            else:
                others = session.scalar(
                    select(func.coalesce(func.sum(ArtifactStorageModel.byte_size), 0)).where(
                        ArtifactStorageModel.artifact_id == artifact_id, ArtifactStorageModel.key != stored_key
                    )
                )
                if int(others) + size > MAX_STORAGE_ARTIFACT_BYTES:
                    raise ArtifactStorageLimitError("artifact")
                now = datetime.now(UTC)
                if existing is None:
                    session.add(
                        ArtifactStorageModel(
                            artifact_id=artifact_id, key=stored_key, value=value, byte_size=size, updated_at=now
                        )
                    )
                else:
                    existing.value = value
                    existing.byte_size = size
                    existing.updated_at = now
            session.flush()
            used = session.scalar(
                select(func.coalesce(func.sum(ArtifactStorageModel.byte_size), 0)).where(
                    ArtifactStorageModel.artifact_id == artifact_id
                )
            )
            session.commit()
            return int(used)

    def connector_granted(self, username: str, artifact_id: str, connector: str) -> bool:
        """Say whether the user allowed the artifact to use one of their connectors (SKY-1052).

        Args:
            username: The owner, who is also the user the grant belongs to.
            artifact_id: The artifact.
            connector: The connector's provider slug.

        Returns:
            True only for an allowed grant of this user; a grant of another user never counts.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id)
            row = session.get(ArtifactConnectorGrantModel, (artifact_id, connector))
            return row is not None and row.username == username and row.allowed

    def grant_connector(self, username: str, artifact_id: str, connector: str) -> None:
        """Keep the user's allow for the artifact to use one of their connectors.

        Args:
            username: The owner, who is also the user the grant belongs to.
            artifact_id: The artifact.
            connector: The connector's provider slug.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id, lock=True)
            row = session.get(ArtifactConnectorGrantModel, (artifact_id, connector))
            if row is None:
                session.add(
                    ArtifactConnectorGrantModel(
                        artifact_id=artifact_id,
                        connector=connector,
                        username=username,
                        allowed=True,
                        created_at=datetime.now(UTC),
                    )
                )
            else:
                row.username = username
                row.allowed = True
            session.commit()

    def delete(self, username: str, artifact_id: str) -> None:
        """Delete an artifact and every row that hangs off it.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id)
            # The job rows go too (SKY-1053): a running job's heartbeat finds its row
            # gone, and the worker closes the box.
            delete_artifact_rows(session, [artifact_id])
            session.commit()


# The kinds that can be a labeling UI, so the only kinds a share takes (SKY-1057).
SHAREABLE_KINDS = frozenset({"component_view", "html", "react", "app"})
MAX_LIBRARY_ENTRIES = 200
MAX_SHARES_PER_HOUR = 20
SETUP_PENDING = "pending"
SETUP_CONFIRMED = "confirmed"


class ArtifactLibraryFullError(Exception):
    """The account already has :data:`MAX_LIBRARY_ENTRIES` library entries."""


class ArtifactShareRateError(Exception):
    """The account sent :data:`MAX_SHARES_PER_HOUR` shares in the last hour."""

    def __init__(self, retry_after: int) -> None:
        """Keep the wait until the oldest share in the window leaves it.

        Args:
            retry_after: The seconds until the next share can go, at least 1.
        """
        super().__init__(retry_after)
        self.retry_after = retry_after


class ArtifactNotShareableError(ValueError):
    """The artifact's kind cannot be a labeling UI, so no share takes it."""


class ArtifactSetupPendingError(ArtifactNotFoundError):
    """The shared UI waits for its setup stage, so it starts no job.

    It is a not-found error, so a route that knows nothing of the setup stage
    answers 404 and runs nothing.
    """


class ArtifactChatNotFoundError(ArtifactNotFoundError):
    """The chat that a job start names does not exist for this owner.

    It is a not-found error, so a caller that only knows artifacts still
    answers 404; the job route names the chat in its error code.
    """


@dataclass(frozen=True)
class LibraryEntryRecord:
    """One entry of an account's UI library, with the manifest of its newest version."""

    id: str
    username: str
    source_artifact_id: str | None
    shared_by: str | None
    kind: str
    title: str
    latest_version: int
    columns: list[str]
    created_at: datetime
    updated_at: datetime
    role: str = "owner"
    author: str | None = None


@dataclass(frozen=True)
class ShareRecord:
    """One share of a UI, as its owner or its receiver sees it.

    ``update`` is true when the receiver already has an entry from the same
    owner and artifact, so an accept adds a version to it.
    """

    id: str
    artifact_id: str
    version_number: int
    created_by: str
    recipient_email: str
    kind: str
    title: str
    columns: list[str]
    status: str
    update: bool
    created_at: datetime
    responded_at: datetime | None


@dataclass(frozen=True)
class SetupRecord:
    """The setup stage of one artifact: its state, network choice and code."""

    artifact_id: str
    library_entry_id: str | None
    state: str | None
    network_enabled: bool
    kind: str
    content: str


def _manifest(columns: list[str]) -> dict[str, Any]:
    """Build the manifest of a UI version.

    Args:
        columns: The dataset columns the UI expects.

    Returns:
        The manifest.
    """
    return {"columns": list(dict.fromkeys(columns))}


# The tiers of a library entry, in the order of ``core.api.sharing_access.role_rank``.
ENTRY_ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}


def _manifest_author(manifest: Mapping[str, Any] | None) -> str | None:
    """Read who saved a version from its manifest.

    Args:
        manifest: A stored manifest, or None.

    Returns:
        The username, or None for versions saved before entries had members.
    """
    author = (manifest or {}).get("author")
    return author if isinstance(author, str) else None


def _manifest_columns(manifest: Mapping[str, Any] | None) -> list[str]:
    """Read the expected columns from a manifest.

    Args:
        manifest: A stored manifest, or None.

    Returns:
        The column names.
    """
    columns = (manifest or {}).get("columns")
    return [str(name) for name in columns] if isinstance(columns, list) else []


def normalize_username(username: str) -> str:
    """Normalize an account username or a typed email as account usernames store it.

    The artifact library and its routes use this one helper, so a share and its
    receiver compare the same form.

    Args:
        username: The username, or the address the owner typed.

    Returns:
        The trimmed, lowercased value.
    """
    return username.strip().lower()


class ArtifactLibraryStore:
    """Owner-scoped reads and writes of the UI library, its shares and the setup stage (SKY-1057)."""

    def __init__(self, engine: Engine) -> None:
        """Bind the store to a database engine.

        Args:
            engine: The engine that holds the artifact tables.
        """
        self._engine = engine
        self._artifacts = ArtifactStore(engine)

    @staticmethod
    def _owned_entry(session: Session, username: str, entry_id: str) -> ArtifactLibraryEntryModel:
        """Load one library entry of the owner.

        Args:
            session: An open session.
            username: The owner.
            entry_id: The entry.

        Returns:
            The entry row.

        Raises:
            ArtifactNotFoundError: When it does not exist or another account owns it.
        """
        if not is_storable(entry_id):
            raise ArtifactNotFoundError
        row = session.scalar(
            select(ArtifactLibraryEntryModel).where(
                ArtifactLibraryEntryModel.id == entry_id, ArtifactLibraryEntryModel.username == username
            )
        )
        if row is None:
            raise ArtifactNotFoundError
        return row

    @staticmethod
    def entry_role(session: Session, username: str, row: ArtifactLibraryEntryModel) -> str | None:
        """Resolve an account's tier on one entry: its owner, or a member grant.

        Args:
            session: An open session.
            username: The account.
            row: The entry row.

        Returns:
            ``owner``, ``editor`` or ``viewer``, or None without access.
        """
        name = normalize_username(username)
        if normalize_username(row.username) == name:
            return "owner"
        grant = session.get(ArtifactLibraryShareGrantModel, (row.id, name))
        if grant is not None and grant.role in ("viewer", "editor"):
            return grant.role
        return None

    def _entry(
        self, session: Session, username: str, entry_id: str, minimum: str
    ) -> tuple[ArtifactLibraryEntryModel, str]:
        """Load one entry that the account reaches with at least ``minimum``.

        Args:
            session: An open session.
            username: The account.
            entry_id: The entry.
            minimum: The lowest tier the action needs.

        Returns:
            The entry row and the account's tier.

        Raises:
            ArtifactNotFoundError: When it does not exist or the tier is too low.
        """
        if not is_storable(entry_id):
            raise ArtifactNotFoundError
        row = session.get(ArtifactLibraryEntryModel, entry_id)
        role = self.entry_role(session, username, row) if row is not None else None
        if row is None or role is None or ENTRY_ROLE_RANK[role] < ENTRY_ROLE_RANK[minimum]:
            raise ArtifactNotFoundError
        return row, role

    @staticmethod
    def _latest(session: Session, row: ArtifactLibraryEntryModel) -> ArtifactLibraryVersionModel | None:
        """Read the newest version of an entry.

        Args:
            session: An open session.
            row: The entry row.

        Returns:
            The version row, or None when the entry has none.
        """
        return session.get(ArtifactLibraryVersionModel, (row.id, row.latest_version))

    @staticmethod
    def _latest_manifest(session: Session, row: ArtifactLibraryEntryModel) -> dict[str, Any] | None:
        """Read the manifest of an entry's newest version, and not its code, which can be 1 MiB.

        Args:
            session: An open session.
            row: The entry row.

        Returns:
            The manifest, or None when the entry has no version.
        """
        return session.scalar(
            select(ArtifactLibraryVersionModel.manifest).where(
                ArtifactLibraryVersionModel.entry_id == row.id,
                ArtifactLibraryVersionModel.number == row.latest_version,
            )
        )

    @staticmethod
    def _record(
        row: ArtifactLibraryEntryModel, manifest: Mapping[str, Any] | None, role: str = "owner"
    ) -> LibraryEntryRecord:
        """Project an entry row and its newest manifest into a record.

        Args:
            row: The entry row.
            manifest: The newest version's manifest; None when the entry has no version.
            role: The reader's tier; a member sees the owner as the sharer.

        Returns:
            The record.
        """
        return LibraryEntryRecord(
            id=row.id,
            username=row.username,
            source_artifact_id=row.source_artifact_id,
            shared_by=row.shared_by if role == "owner" else row.username,
            kind=row.kind,
            title=row.title,
            latest_version=row.latest_version,
            columns=_manifest_columns(manifest),
            created_at=row.created_at,
            updated_at=row.updated_at,
            role=role,
            author=_manifest_author(manifest),
        )

    @staticmethod
    def _add_version(session: Session, row: ArtifactLibraryEntryModel, content: str, manifest: dict[str, Any]) -> None:
        """Write the next version of an entry; the caller commits.

        A save of the same artifact from the same chat message as the newest
        version replaces that version, so one agent turn makes one library
        version, as :meth:`ArtifactStore._append` makes one artifact version.

        Args:
            session: An open session.
            row: The entry row.
            content: The UI code.
            manifest: The version's manifest. Its ``artifact_id`` and
                ``message_id`` name the artifact write it saves, if any.
        """
        now = datetime.now(UTC)
        row.updated_at = now
        # Two saves to one shared entry (two members' autosaves) would both
        # read one number and both insert it, so read the number under a lock.
        row.latest_version = session.scalars(
            select(ArtifactLibraryEntryModel.latest_version)
            .where(ArtifactLibraryEntryModel.id == row.id)
            .with_for_update()
        ).one()
        if manifest.get("message_id") is not None:
            # A match replaces the stored code, so do not read it.
            latest = session.get(
                ArtifactLibraryVersionModel,
                (row.id, row.latest_version),
                options=[defer(ArtifactLibraryVersionModel.content)],
            )
            if (
                latest is not None
                and (latest.manifest or {}).get("artifact_id") == manifest.get("artifact_id")
                and (latest.manifest or {}).get("message_id") == manifest["message_id"]
            ):
                latest.content = content
                latest.manifest = manifest
                return
        row.latest_version += 1
        session.add(
            ArtifactLibraryVersionModel(
                entry_id=row.id, number=row.latest_version, content=content, manifest=manifest, created_at=now
            )
        )

    @staticmethod
    def _new_entry(
        session: Session,
        username: str,
        *,
        kind: str,
        title: str,
        source_artifact_id: str | None,
        shared_by: str | None,
    ) -> ArtifactLibraryEntryModel:
        """Add an empty entry after the library limit passes; the caller adds its first version.

        Args:
            session: An open session.
            username: The owner.
            kind: The UI's kind.
            title: The entry's name.
            source_artifact_id: The artifact it came from.
            shared_by: The owner of an accepted share, or None.

        Returns:
            The new entry row.

        Raises:
            ArtifactLibraryFullError: When the owner already has the most entries.
        """
        _lock_user_library(session, username)
        count = session.scalar(
            select(func.count())
            .select_from(ArtifactLibraryEntryModel)
            .where(ArtifactLibraryEntryModel.username == username)
        )
        if (count or 0) >= MAX_LIBRARY_ENTRIES:
            raise ArtifactLibraryFullError
        now = datetime.now(UTC)
        row = ArtifactLibraryEntryModel(
            id=str(uuid4()),
            username=username,
            source_artifact_id=source_artifact_id,
            shared_by=shared_by,
            kind=kind,
            title=title,
            latest_version=0,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.flush()
        return row

    def list_entries(self, username: str) -> list[LibraryEntryRecord]:
        """List the account's library and the entries shared with it, the newest change first.

        Args:
            username: The account.

        Returns:
            The entries.
        """
        with Session(self._engine) as session:
            granted = {
                grant.entry_id: grant.role
                for grant in session.scalars(
                    select(ArtifactLibraryShareGrantModel).where(
                        ArtifactLibraryShareGrantModel.grantee_username == normalize_username(username),
                        ArtifactLibraryShareGrantModel.hidden_at.is_(None),
                        ArtifactLibraryShareGrantModel.role.in_(("viewer", "editor")),
                    )
                )
            }
            # The version's code can be 1 MiB, so read only its manifest.
            rows = session.execute(
                select(ArtifactLibraryEntryModel, ArtifactLibraryVersionModel.manifest)
                .outerjoin(
                    ArtifactLibraryVersionModel,
                    and_(
                        ArtifactLibraryVersionModel.entry_id == ArtifactLibraryEntryModel.id,
                        ArtifactLibraryVersionModel.number == ArtifactLibraryEntryModel.latest_version,
                    ),
                )
                .where(
                    or_(
                        ArtifactLibraryEntryModel.username == username,
                        ArtifactLibraryEntryModel.id.in_(list(granted)),
                    )
                )
                .order_by(ArtifactLibraryEntryModel.updated_at.desc(), ArtifactLibraryEntryModel.id)
            )
            return [
                self._record(row, manifest, "owner" if row.username == username else granted[row.id])
                for row, manifest in rows
            ]

    def entry(self, username: str, entry_id: str) -> LibraryEntryRecord:
        """Read one entry without its code.

        Args:
            username: The account.
            entry_id: The entry.

        Returns:
            The entry.

        Raises:
            ArtifactNotFoundError: When it does not exist for this account, owned or shared.
        """
        with Session(self._engine) as session:
            row, role = self._entry(session, username, entry_id, "viewer")
            return self._record(row, self._latest_manifest(session, row), role)

    def get(self, username: str, entry_id: str) -> tuple[LibraryEntryRecord, str]:
        """Read one entry with the code of its newest version.

        Args:
            username: The owner.
            entry_id: The entry.

        Returns:
            The entry and its newest code.

        Raises:
            ArtifactNotFoundError: When it does not exist for this account, owned or shared.
        """
        with Session(self._engine) as session:
            row, role = self._entry(session, username, entry_id, "viewer")
            latest = self._latest(session, row)
            return self._record(row, latest.manifest if latest else None, role), latest.content if latest else ""

    def save(
        self,
        username: str,
        artifact_id: str,
        *,
        columns: list[str],
        title: str | None = None,
        entry_id: str | None = None,
    ) -> LibraryEntryRecord:
        """Save the artifact's newest version to the library.

        The version goes to ``entry_id`` when given; else to the entry the
        artifact opened from or saved to before; else to a new entry. Code
        from an accepted share marks the entry with its sharer, so every open
        of that entry runs the setup stage.

        Args:
            username: The owner of the artifact and the entry.
            artifact_id: The artifact.
            columns: The dataset columns the UI expects, for the manifest.
            title: The entry name. A new entry takes the artifact's title when None;
                an existing entry keeps its name when None.
            entry_id: The entry that gets the version, if any.

        Returns:
            The entry after the save.

        Raises:
            ArtifactNotFoundError: When the artifact or the entry does not exist for this owner,
                when the entry has another kind than the artifact,
                when the artifact holds shared code whose entry is gone, or (as
                :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
            ArtifactLibraryFullError: When a new entry goes above the limit.
            ArtifactTextUnstorableError: When the title holds a NUL or a lone surrogate.
        """
        _check_storable(title, *columns)
        with Session(self._engine) as session:
            artifact = self._artifacts._owned(session, username, artifact_id, lock=True)
            if artifact.setup_state == SETUP_PENDING:
                raise ArtifactSetupPendingError
            written = session.get(ArtifactVersionModel, (artifact.id, artifact.latest_version))
            content = written.content if written is not None else ""
            source = None
            source_role = None
            if artifact.library_entry_id is not None:
                source = session.get(ArtifactLibraryEntryModel, artifact.library_entry_id)
                source_role = self.entry_role(session, username, source) if source is not None else None
                if source_role is None:
                    source = None
            shared_by = None
            if source is not None:
                shared_by = source.shared_by if source_role == "owner" else source.username
            # Shared code keeps its sharer in every entry it reaches, so each open
            # runs the setup stage again. With its entry gone, nothing names the sharer.
            if artifact.setup_state is not None and source is None:
                raise ArtifactNotFoundError
            row: ArtifactLibraryEntryModel | None
            if entry_id is not None:
                row, _ = self._entry(session, username, entry_id, "editor")
                # An entry opens with the renderer of its kind, so a version of
                # another kind would render wrong on the next open.
                if row.kind != artifact.kind:
                    raise ArtifactNotFoundError
            else:
                # A viewer cannot write to the shared entry, so the save makes a copy.
                row = source if source_role in ("owner", "editor") else None
                if row is None:
                    row = self._new_entry(
                        session,
                        username,
                        kind=artifact.kind,
                        title=title or artifact.title,
                        source_artifact_id=artifact.id,
                        shared_by=None,
                    )
            role = self.entry_role(session, username, row) or "owner"
            if title is not None:
                row.title = title
            if row.shared_by is None and role == "owner":
                row.shared_by = shared_by
            manifest = {
                **_manifest(columns),
                # The author makes the owner's next open run the setup stage when a member wrote the code.
                "author": normalize_username(username),
                "artifact_id": artifact.id,
                "message_id": written.message_id if written is not None else None,
            }
            self._add_version(session, row, content, manifest)
            artifact.library_entry_id = row.id
            # The commit expires the rows, so a record built after it reads them back.
            record = self._record(row, manifest, role)
            session.commit()
            return record

    def rename(self, username: str, entry_id: str, title: str) -> LibraryEntryRecord:
        """Rename one entry.

        Args:
            username: The owner.
            entry_id: The entry.
            title: The new name.

        Returns:
            The entry after the change.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When the title holds a NUL or a lone surrogate.
        """
        _check_storable(title)
        with Session(self._engine) as session:
            row = self._owned_entry(session, username, entry_id)
            row.title = title
            row.updated_at = datetime.now(UTC)
            session.commit()
            return self._record(row, self._latest_manifest(session, row))

    def delete(self, username: str, entry_id: str) -> None:
        """Delete one entry and its versions. Artifacts opened from it stay.

        A member only removes the entry from their own library; access stays.

        Args:
            username: The owner, or a member.
            entry_id: The entry.

        Raises:
            ArtifactNotFoundError: When it does not exist for this account.
        """
        with Session(self._engine) as session:
            row, role = self._entry(session, username, entry_id, "viewer")
            if role != "owner":
                grant = session.get(ArtifactLibraryShareGrantModel, (row.id, normalize_username(username)))
                if grant is not None:
                    grant.hidden_at = datetime.now(UTC)
                session.commit()
                return
            # These rows cascade from their entry in Postgres; SQLite runs with foreign keys off.
            for model in (ArtifactLibraryVersionModel, ArtifactLibraryShareGrantModel, ArtifactLibraryShareLinkModel):
                session.execute(delete(model).where(model.entry_id == row.id))
            session.delete(row)
            session.commit()

    def open(
        self, username: str, entry_id: str, *, conversation_id: str, dataset_id: str | None
    ) -> tuple[ArtifactRecord, LibraryEntryRecord]:
        """Open an entry as a new artifact in one of the owner's chats.

        The artifact starts with empty storage and no budget. An entry from
        an accepted share, an entry of another owner, and code that another
        account saved open with the setup stage pending.

        Args:
            username: The owner.
            entry_id: The entry.
            conversation_id: The owner's chat.
            dataset_id: The dataset the artifact binds to, if any; the caller checks it.

        Returns:
            The new artifact and the entry.

        Raises:
            ArtifactNotFoundError: When the entry or the chat does not exist for this owner.
        """
        record, content = self.get(username, entry_id)
        artifact = self._artifacts.create(
            username,
            conversation_id=conversation_id,
            kind=record.kind,
            title=record.title,
            content=content,
            dataset_id=dataset_id,
            library_entry_id=record.id,
            setup_state=SETUP_PENDING
            if record.shared_by is not None or record.author not in (None, normalize_username(username))
            else None,
        )
        return artifact, record

    @staticmethod
    def _updates(share: ArtifactShareModel | type[ArtifactShareModel], username: str) -> ColumnElement[bool]:
        """Match the receiver's entries that an accept of a share updates.

        Args:
            share: One share, or the model to match each share of a query.
            username: The receiver.

        Returns:
            The condition: the entry comes from the same owner and artifact.
        """
        return and_(
            ArtifactLibraryEntryModel.username == username,
            ArtifactLibraryEntryModel.shared_by == share.created_by,
            ArtifactLibraryEntryModel.source_artifact_id == share.artifact_id,
        )

    def _update_target(
        self, session: Session, share: ArtifactShareModel, username: str
    ) -> ArtifactLibraryEntryModel | None:
        """Find the receiver's entry that an accept of this share updates.

        Args:
            session: An open session.
            share: The share.
            username: The receiver.

        Returns:
            The entry from the same owner and artifact, or None.
        """
        return session.scalar(
            select(ArtifactLibraryEntryModel)
            .where(self._updates(share, username))
            .order_by(ArtifactLibraryEntryModel.created_at)
            .limit(1)
        )

    @staticmethod
    def _share_record(row: ArtifactShareModel, update: bool | None = None) -> ShareRecord:
        """Project a share row into a record.

        Args:
            row: The share row.
            update: For the receiver, whether an accept updates an entry; None for the owner's view.

        Returns:
            The record.
        """
        # The owner sees a decline as a share that waits, the same as a share to an
        # unknown email, so neither the status nor the answer time tells that an account exists.
        masked = update is None and row.status == "declined"
        return ShareRecord(
            id=row.id,
            artifact_id=row.artifact_id,
            version_number=row.version_number,
            created_by=row.created_by,
            recipient_email=row.recipient_email,
            kind=row.kind,
            title=row.title,
            columns=_manifest_columns(row.manifest),
            status="pending" if masked else row.status,
            update=bool(update),
            created_at=row.created_at,
            responded_at=None if masked else row.responded_at,
        )

    def share(self, username: str, artifact_id: str, *, email: str, columns: list[str]) -> ShareRecord:
        """Share the artifact's newest version with a Skynet account by email.

        The share copies the code and the manifest only. A share to an
        unknown email is stored the same way and reaches nobody, so the
        caller cannot tell the two apart.

        Args:
            username: The owner.
            artifact_id: The artifact.
            email: The receiver's email.
            columns: The dataset columns the UI expects, for the manifest.

        Returns:
            The share.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner,
                or (as :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
            ArtifactNotShareableError: When the artifact's kind cannot be a labeling UI.
            ArtifactShareRateError: When the owner sent the most shares in the last hour.
            ArtifactTextUnstorableError: When the email holds a NUL or a lone surrogate.
        """
        address = normalize_username(email)
        _check_storable(address, *columns)
        with Session(self._engine) as session:
            artifact = self._artifacts._owned(session, username, artifact_id)
            # A receiver passes code on only after the setup stage, as a save does.
            if artifact.setup_state == SETUP_PENDING:
                raise ArtifactSetupPendingError
            if artifact.kind not in SHAREABLE_KINDS:
                raise ArtifactNotShareableError
            _lock_user_library(session, username)
            now = datetime.now(UTC)
            sent, oldest = session.execute(
                select(func.count(), func.min(ArtifactShareModel.created_at)).where(
                    ArtifactShareModel.created_by == username, ArtifactShareModel.created_at > now - _HOUR
                )
            ).one()
            if (sent or 0) >= MAX_SHARES_PER_HOUR:
                oldest = oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC)
                raise ArtifactShareRateError(max(1, math.ceil((oldest + _HOUR - now).total_seconds())))
            known = session.scalar(select(UserModel.email).where(UserModel.email == address)) is not None
            row = ArtifactShareModel(
                id=str(uuid4()),
                artifact_id=artifact.id,
                version_number=artifact.latest_version,
                created_by=username,
                recipient_email=address,
                recipient_username=address if known else None,
                kind=artifact.kind,
                title=artifact.title,
                content=ArtifactStore._content(session, artifact.id, artifact.latest_version),
                manifest=_manifest(columns),
                status="pending",
                created_at=now,
            )
            session.add(row)
            # The commit expires the row, so a record built after it reads the code back.
            record = self._share_record(row)
            session.commit()
            return record

    def sent(self, username: str, artifact_id: str) -> list[ShareRecord]:
        """List the owner's shares of one artifact, newest first.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The shares.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._artifacts._owned(session, username, artifact_id)
            rows = session.scalars(
                select(ArtifactShareModel)
                .options(defer(ArtifactShareModel.content))
                .where(ArtifactShareModel.artifact_id == artifact_id, ArtifactShareModel.created_by == username)
                .order_by(ArtifactShareModel.created_at.desc())
            )
            return [self._share_record(row) for row in rows]

    def received(self, username: str) -> list[ShareRecord]:
        """List the pending shares sent to the account, oldest first.

        Args:
            username: The receiver.

        Returns:
            The shares that wait for an answer.
        """
        with Session(self._engine) as session:
            updates_entry = (
                select(ArtifactLibraryEntryModel.id).where(self._updates(ArtifactShareModel, username)).exists()
            )
            rows = session.execute(
                select(ArtifactShareModel, updates_entry)
                .options(defer(ArtifactShareModel.content))
                .where(
                    ArtifactShareModel.recipient_username == normalize_username(username),
                    ArtifactShareModel.status == "pending",
                )
                .order_by(ArtifactShareModel.created_at)
            )
            return [self._share_record(row, updates) for row, updates in rows]

    @staticmethod
    def _pending_share(
        session: Session, share_id: str, *, states: tuple[str, ...] = ("pending",), code: bool = False, **owner: str
    ) -> ArtifactShareModel:
        """Load one pending share of the receiver or the owner, locked.

        Args:
            session: An open session.
            share_id: The share.
            states: The stored states that count as pending.
            code: Load the code too, which can be 1 MiB; only an accept needs it.
            **owner: ``recipient_username`` or ``created_by``, with the account.

        Returns:
            The share row.

        Raises:
            ArtifactNotFoundError: When no pending share matches.
        """
        if not is_storable(share_id):
            raise ArtifactNotFoundError
        query = select(ArtifactShareModel).where(
            ArtifactShareModel.id == share_id, ArtifactShareModel.status.in_(states)
        )
        if not code:
            query = query.options(defer(ArtifactShareModel.content))
        for column, account in owner.items():
            query = query.where(getattr(ArtifactShareModel, column) == account)
        row = session.scalar(query.with_for_update())
        if row is None:
            raise ArtifactNotFoundError
        return row

    def accept(self, username: str, share_id: str) -> LibraryEntryRecord:
        """Accept a share into the receiver's library. No chat is made.

        An entry from the same owner and artifact gets the share as a new
        version; else a new entry holds it. Either opens with the setup stage.

        Args:
            username: The receiver.
            share_id: The share.

        Returns:
            The receiver's entry.

        Raises:
            ArtifactNotFoundError: When no pending share to this account matches.
            ArtifactLibraryFullError: When a new entry goes above the limit.
        """
        with Session(self._engine) as session:
            share = self._pending_share(session, share_id, code=True, recipient_username=normalize_username(username))
            # Two accepts of two shares of one artifact must not both miss the
            # target and both add an entry. The lock is re-entrant in one transaction.
            _lock_user_library(session, username)
            row = self._update_target(session, share, username)
            if row is None:
                row = self._new_entry(
                    session,
                    username,
                    kind=share.kind,
                    title=share.title,
                    source_artifact_id=share.artifact_id,
                    shared_by=share.created_by,
                )
            manifest = dict(share.manifest or {})
            self._add_version(session, row, share.content, manifest)
            share.status = "accepted"
            share.entry_id = row.id
            share.responded_at = datetime.now(UTC)
            # The commit expires the rows, so a record built after it reads them back.
            record = self._record(row, manifest)
            session.commit()
            return record

    def decline(self, username: str, share_id: str) -> None:
        """Decline a share; its notice goes away.

        Args:
            username: The receiver.
            share_id: The share.

        Raises:
            ArtifactNotFoundError: When no pending share to this account matches.
        """
        with Session(self._engine) as session:
            share = self._pending_share(session, share_id, recipient_username=normalize_username(username))
            share.status = "declined"
            share.responded_at = datetime.now(UTC)
            session.commit()

    def stop(self, username: str, share_id: str) -> ShareRecord:
        """Stop a share that the receiver did not accept yet. An accepted copy stays.

        A declined share stops too, because its owner sees it as pending.

        Args:
            username: The owner.
            share_id: The share.

        Returns:
            The share after the stop.

        Raises:
            ArtifactNotFoundError: When no pending share of this owner matches.
        """
        with Session(self._engine) as session:
            share = self._pending_share(session, share_id, states=("pending", "declined"), created_by=username)
            share.status = "stopped"
            share.responded_at = datetime.now(UTC)
            # The commit expires the row, so a record built after it reads it back.
            record = self._share_record(share)
            session.commit()
            return record

    def setup(self, username: str, artifact_id: str) -> SetupRecord:
        """Read the setup stage of one artifact.

        Args:
            username: The owner.
            artifact_id: The artifact.

        Returns:
            The state, the network choice and the newest code.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            row = self._artifacts._owned(session, username, artifact_id)
            return SetupRecord(
                artifact_id=row.id,
                library_entry_id=row.library_entry_id,
                state=row.setup_state,
                network_enabled=row.network_enabled,
                kind=row.kind,
                content=ArtifactStore._content(session, row.id, row.latest_version),
            )

    def confirm_setup(self, username: str, artifact_id: str, *, network: bool) -> SetupRecord:
        """Confirm the setup stage of a shared UI, with the receiver's network choice.

        An artifact with no setup stage stays as it is.

        Args:
            username: The owner.
            artifact_id: The artifact.
            network: Whether the UI's jobs may use the network.

        Returns:
            The setup stage after the change.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            row = self._artifacts._owned(session, username, artifact_id, lock=True)
            if row.setup_state is not None:
                row.setup_state = SETUP_CONFIRMED
                row.network_enabled = network
                session.commit()
        return self.setup(username, artifact_id)


JobStatus = Literal["queued", "running", "completed", "failed", "stopped"]
ACTIVE_JOB_STATES = ("queued", "running")
TERMINAL_JOB_STATES = frozenset({"completed", "failed", "stopped"})
MAX_JOBS_PER_ARTIFACT = 3
MAX_JOBS_PER_USER = 10
MAX_JOB_SECONDS = 6 * 3600
JOB_HEARTBEAT_TIMEOUT_SECONDS = 5 * 60
# The request keys that the public job view shows; lists read only these, not the files.
_VIEW_REQUEST_KEYS = ("kind", "title", "network", "max_seconds")
# The job keeps only the tail of its output; the offsets stay absolute, so a
# reader that falls behind the tail learns how much it lost.
MAX_JOB_OUTPUT_CHARS = 64 * 1024
MAX_JOB_MESSAGES = 20
MAX_JOB_SUMMARY_CHARS = 2000
MAX_PROGRESS_TEXT_CHARS = 500
JOB_TOKEN_PREFIX = "skyj_"
JOB_NOTICE_TOOL = "artifact_job_notice"
# Billing states of a usage record that can still change its amount.
_OPEN_OPERATION_STATES = ("reserved", "dispatched", "pending")
# Usage that billing has not settled this long after the job's end counts as final,
# so the chat cards stop asking for it.
JOB_COST_SETTLE_SECONDS = 60 * 60
# App builds (SKY-1055) share the job table; their request names a ``runtime``.
_BACKGROUND_JOB = ArtifactJobModel.request["runtime"].as_string().is_(None)


def _in_job_chat(conversation_id: str) -> ColumnElement[bool]:
    """Match the jobs of a chat: the chat that started a job, else its artifact's chat.

    Args:
        conversation_id: The chat.

    Returns:
        The condition; the query must join ``ArtifactModel``.
    """
    return func.coalesce(ArtifactJobModel.conversation_id, ArtifactModel.conversation_id) == conversation_id


class ArtifactJobNotFoundError(LookupError):
    """The job does not exist for this owner, or not for this artifact."""


def _lock_user_jobs(session: Session, username: str) -> None:
    """Serialize the job starts of one user until the transaction ends.

    The artifact lock covers one artifact only, so two starts on two artifacts
    could both pass the per-user limit. SQLite writes one at a time already.

    Args:
        session: The open transaction of the start.
        username: The owner whose starts to serialize.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"artifact-jobs:{username}"}
        )


def _lock_user_library(session: Session, username: str) -> None:
    """Serialize one user's library adds and shares until the transaction ends.

    Each limit counts rows and then inserts one, so two requests at once could
    both pass the count. SQLite writes one at a time already.

    Args:
        session: The open transaction of the add or the share.
        username: The user whose adds and shares to serialize.
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"artifact-library:{username}"}
        )


class ArtifactJobLimitError(Exception):
    """A start goes above the running-job limit of the artifact or of the user."""

    def __init__(self, scope: Literal["artifact", "user"], limit: int) -> None:
        """Keep which limit the start broke.

        Args:
            scope: ``"artifact"`` for the limit of one artifact, ``"user"`` for the account's.
            limit: The limit.
        """
        super().__init__(f"job limit of the {scope}")
        self.scope = scope
        self.limit = limit


class ArtifactJobStateError(Exception):
    """The job is not in a state that allows the call, such as a message to a script job."""


@dataclass(frozen=True)
class ArtifactJobRecord:
    """One background job of an artifact, without its output or its token.

    A record from a list, a read or a notice pass holds in ``request`` only
    the keys of the public view; the worker's claim holds the full request.
    """

    id: str
    artifact_id: str
    username: str
    kind: str
    title: str
    status: str
    reason: str | None
    network: bool
    max_seconds: int
    progress: dict[str, Any] | None
    summary: str | None
    cost_cents: int | None
    request: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    cost_final: bool = False


def _as_utc(value: datetime) -> datetime:
    """Read a stored time as UTC; SQLite returns it with no zone.

    Args:
        value: The stored time.

    Returns:
        The time with the UTC zone.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _job_record(
    row: ArtifactJobModel,
    result: Mapping[str, Any] | None = None,
    request: Mapping[str, Any] | None = None,
) -> ArtifactJobRecord:
    """Project a job row into a record.

    Args:
        row: The job row.
        result: The row's progress and summary, read apart from a row loaded
            without its result; None reads the row's result.
        request: The request keys of the public view, read apart from a row
            loaded without its request; None reads the row's request.

    Returns:
        The record.
    """
    request = dict(row.request or {}) if request is None else dict(request)
    result = (row.result or {}) if result is None else result
    # A job that ended before costs were settled has no flag; its cost then counts as final.
    final = row.status in TERMINAL_JOB_STATES and result.get("cost_final") is not False
    return ArtifactJobRecord(
        id=row.id,
        artifact_id=row.artifact_id,
        username=row.username,
        kind=str(request.get("kind") or "script"),
        title=str(request.get("title") or ""),
        status=row.status,
        reason=row.error_code,
        network=bool(request.get("network")),
        max_seconds=int(request.get("max_seconds") or MAX_JOB_SECONDS),
        progress=result.get("progress"),
        summary=result.get("summary"),
        cost_cents=row.cost_cents,
        request=request,
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
        cost_final=final,
    )


def _view_request(query: Select[Any]) -> Select[Any]:
    """Load job rows without their request, which can hold 1 MB of files.

    Args:
        query: A select of job rows.

    Returns:
        The select, without the request, with one column for each request key of the public view.
    """
    return query.add_columns(*(ArtifactJobModel.request[key] for key in _VIEW_REQUEST_KEYS)).options(
        defer(ArtifactJobModel.request)
    )


def _job_rows(query: Select[tuple[ArtifactJobModel]]) -> Select[Any]:
    """Load job rows without their output, which can be 64K characters each, or their files.

    Args:
        query: A select of job rows.

    Returns:
        The select of each row, without its result and request, with the
        progress, the summary, the cost flag and the request keys of the public view.
    """
    return _view_request(
        query.add_columns(
            ArtifactJobModel.result["progress"],
            ArtifactJobModel.result["summary"],
            ArtifactJobModel.result["cost_final"],
        ).options(defer(ArtifactJobModel.result))
    )


def _row_record(found: Row[Any]) -> ArtifactJobRecord:
    """Project one row of :func:`_job_rows` into a record.

    Args:
        found: The row, its progress, summary and cost flag, and its request keys.

    Returns:
        The record.
    """
    row, progress, summary, cost_final, *keys = found
    result = {"progress": progress, "summary": summary}
    if cost_final is not None:
        # SQLite reads a JSON false as 0.
        result["cost_final"] = bool(cost_final)
    return _job_record(row, result, dict(zip(_VIEW_REQUEST_KEYS, keys, strict=True)))


def _view_keys(session: Session, job_id: str) -> dict[str, Any]:
    """Read the request keys of the public view of one job, without its files.

    Args:
        session: An open session.
        job_id: The job.

    Returns:
        The request keys of the public view.
    """
    keys = session.execute(
        select(*(ArtifactJobModel.request[key] for key in _VIEW_REQUEST_KEYS)).where(ArtifactJobModel.id == job_id)
    ).one()
    return dict(zip(_VIEW_REQUEST_KEYS, keys, strict=True))


def _token_hash(secret: str) -> str:
    """Hash the secret part of a job token for storage.

    Args:
        secret: The random part of the token.

    Returns:
        The hex SHA-256 of it.
    """
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _job_cost(session: Session, operations: list[str]) -> tuple[int, bool]:
    """Sum the job's own usage records, so other work on the same budget never counts.

    Args:
        session: An open session.
        operations: The ids of the usage records that the job's box and model calls reserved.

    Returns:
        The spend in cents, rounded up, and whether a record can still change.
    """
    if not operations:
        return 0, False
    units, open_count = session.execute(
        select(
            func.coalesce(func.sum(ExecutionOperationModel.actual_units), 0),
            func.coalesce(func.sum(case((ExecutionOperationModel.state.in_(_OPEN_OPERATION_STATES), 1), else_=0)), 0),
        ).where(ExecutionOperationModel.id.in_(operations))
    ).one()
    return ceil_cents(int(units)), bool(open_count)


def _settle_cost(session: Session, row: ArtifactJobModel, now: datetime, *, ended: bool) -> None:
    """Read the job's cost from its usage records and mark it final when nothing can change it.

    Args:
        session: The session that holds the job row; the caller commits.
        row: The job row, in an end state.
        now: The current time.
        ended: True when the worker no longer acts on the job: it finished it, or it was lost.
    """
    result = dict(row.result or {})
    if ended and "ended_at" not in result:
        result["ended_at"] = now.isoformat()
    operations = [str(operation) for operation in result.get("operations") or []]
    cents, still_open = _job_cost(session, operations)
    if operations:
        row.cost_cents = cents
    if "ended_at" in result:
        late = now.timestamp() - datetime.fromisoformat(result["ended_at"]).timestamp() > JOB_COST_SETTLE_SECONDS
        result["cost_final"] = not still_open or late
    else:
        # A stop of a running job: the worker still closes the box and adds its usage.
        result["cost_final"] = False
    row.result = result


def _notice(session: Session, row: ArtifactJobModel) -> None:
    """Write the chat notice of a job that ended, or bring its cost up to date.

    The notice is an assistant message with one finished tool call, so the
    chat shows the job card in its end state. The agent reads it on its next
    turn through :meth:`ArtifactJobStore.take_notices`; the job never wakes it.
    A stop writes the notice at once; the worker's end and the cost pass then
    write the settled cost into the same message.

    Args:
        session: The session that holds the job row; the caller commits.
        row: The job row, in an end state.
    """
    result = dict(row.result or {})
    record = _job_record(row, request=_view_keys(session, row.id))
    payload = {"result": job_view(record)}
    if result.get("notice_id") is not None:
        message = session.get(AgentMessageModel, result["notice_id"])
        if message is not None and message.tool_calls:
            message.tool_calls = [{**message.tool_calls[0], "payload": payload}]
        return
    if result.get("noticed"):
        return
    conversation_id = row.conversation_id or session.scalar(
        select(ArtifactModel.conversation_id).where(ArtifactModel.id == row.artifact_id)
    )
    result["noticed"] = True
    if conversation_id is not None:
        # A turn's end write reads the chat's newest message under this row
        # lock, so it waits for the notice and then sees it.
        session.execute(
            select(AgentConversationModel.id)
            .where(AgentConversationModel.id == conversation_id)
            .with_for_update(key_share=True)
        )
        millis = int(datetime.now(UTC).timestamp() * 1000)
        message = AgentMessageModel(
            conversation_id=conversation_id,
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": f"job-notice-{row.id}",
                    "tool": JOB_NOTICE_TOOL,
                    "reason": "",
                    "status": "done",
                    "startedAt": millis,
                    "endedAt": millis,
                    "payload": payload,
                }
            ],
            router_metadata={"artifact_job_notice": {"job_id": row.id, "status": row.status}},
        )
        session.add(message)
        session.flush()
        result["notice_id"] = message.id
        # The app shows a question only while the asking reply is the chat's
        # last message, and the notice is now the last one.
        session.execute(
            update(AgentConversationModel)
            .where(AgentConversationModel.id == conversation_id, AgentConversationModel.activity == "question")
            .values(activity=None)
        )
    row.result = result


def job_view(record: ArtifactJobRecord) -> dict[str, Any]:
    """Build the public view of a job, the same for the routes and the chat notice.

    Args:
        record: The job.

    Returns:
        A JSON object with no token and no output.
    """
    return {
        "id": record.id,
        "artifact_id": record.artifact_id,
        "kind": record.kind,
        "title": record.title,
        "status": record.status,
        "reason": record.reason,
        "network": record.network,
        "max_seconds": record.max_seconds,
        "progress": record.progress,
        "summary": record.summary,
        "cost_cents": record.cost_cents,
        "cost_final": record.cost_final,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


@dataclass(frozen=True)
class ChatRunRecord:
    """One optimization run that a chat started, for the pane's runs section (SKY-1069)."""

    id: str
    name: str
    status: str
    message: str | None
    created_at: datetime


class ArtifactJobStore:
    """Rows of ``artifact_jobs``: owner-scoped calls for the routes, job-scoped calls for the worker (SKY-1053)."""

    def __init__(self, engine: Engine) -> None:
        """Bind the store to a database engine.

        Args:
            engine: The engine that holds the artifact tables.
        """
        self._engine = engine
        self._artifacts = ArtifactStore(engine)

    def _owned_job(
        self, session: Session, username: str, job_id: str, artifact_id: str | None = None, *, lock: bool = False
    ) -> ArtifactJobModel:
        """Load one job of the owner, and of one artifact when given.

        Args:
            session: An open session.
            username: The owner.
            job_id: The job.
            artifact_id: The artifact the job must belong to, or None for any.
            lock: Lock the row.

        Returns:
            The job row.

        Raises:
            ArtifactJobNotFoundError: When the job does not exist for this owner or artifact.
        """
        if not is_storable(job_id) or (artifact_id is not None and not is_storable(artifact_id)):
            raise ArtifactJobNotFoundError
        query = select(ArtifactJobModel).where(
            ArtifactJobModel.id == job_id, ArtifactJobModel.username == username, _BACKGROUND_JOB
        )
        if artifact_id is not None:
            query = query.where(ArtifactJobModel.artifact_id == artifact_id)
        if lock:
            query = query.with_for_update()
        # The request can hold 1 MB of files; a caller that needs it loads it on use.
        row = session.scalar(query.options(defer(ArtifactJobModel.request)))
        if row is None:
            raise ArtifactJobNotFoundError
        return row

    def create(
        self, username: str, artifact_id: str, request: dict[str, Any], conversation_id: str | None = None
    ) -> ArtifactJobRecord:
        """Queue a job of the owner's artifact after both running-job limits pass.

        Args:
            username: The owner.
            artifact_id: The artifact.
            request: The checked start request: kind, title, network, max_seconds and the kind's fields.
            conversation_id: The owner's chat that starts the job; its notice goes there.
                None sends the notice to the artifact's chat.

        Returns:
            The queued job.

        Raises:
            ArtifactNotFoundError: When the artifact does not exist for this owner, (as
                :class:`ArtifactChatNotFoundError`) when the chat does not, or (as
                :class:`ArtifactSetupPendingError`) when its setup stage is not confirmed.
            ArtifactJobLimitError: When the artifact or the user already has the most active jobs.
            ArtifactTextUnstorableError: When a text in the request holds a NUL or a lone surrogate.
        """
        if not is_json_storable(request):
            raise ArtifactTextUnstorableError
        with Session(self._engine) as session:
            # The artifact lock serializes starts of one artifact, so two cannot pass its limit together.
            artifact = self._artifacts._owned(session, username, artifact_id, lock=True)
            if artifact.setup_state == SETUP_PENDING:
                raise ArtifactSetupPendingError
            if conversation_id is not None:
                # A key-share lock holds off a concurrent chat delete until this job is in;
                # the FK then clears the job's chat, as for a job that the chat started before.
                chat = (
                    session.get(
                        AgentConversationModel, conversation_id, with_for_update={"read": True, "key_share": True}
                    )
                    if is_storable(conversation_id)
                    else None
                )
                if chat is None or chat.username != username:
                    raise ArtifactChatNotFoundError
            # A shared UI gets the network only after the receiver turns it on (SKY-1057).
            if artifact.setup_state is not None and not artifact.network_enabled:
                request = {**request, "network": False}
            _lock_user_jobs(session, username)
            active = (
                select(func.count()).select_from(ArtifactJobModel).where(ArtifactJobModel.status.in_(ACTIVE_JOB_STATES))
            )
            if session.scalar(active.where(ArtifactJobModel.artifact_id == artifact_id)) >= MAX_JOBS_PER_ARTIFACT:
                raise ArtifactJobLimitError("artifact", MAX_JOBS_PER_ARTIFACT)
            if session.scalar(active.where(ArtifactJobModel.username == username)) >= MAX_JOBS_PER_USER:
                raise ArtifactJobLimitError("user", MAX_JOBS_PER_USER)
            now = datetime.now(UTC)
            row = ArtifactJobModel(
                id=str(uuid4()),
                artifact_id=artifact_id,
                username=username,
                conversation_id=conversation_id,
                status="queued",
                request=request,
                result={},
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return _job_record(row)

    def list_jobs(
        self,
        username: str,
        artifact_id: str | None = None,
        *,
        conversation_id: str | None = None,
        limit: int = 50,
    ) -> list[ArtifactJobRecord]:
        """List the owner's jobs, newest first.

        Args:
            username: The owner.
            artifact_id: Only this artifact's jobs, or None for every artifact of the owner.
            conversation_id: Only the jobs that this chat started, and the jobs with no starting chat
                whose artifact this chat made; None for every chat. Another user's chat gives an empty list,
                because the owner filter holds too.
            limit: The most jobs to return.

        Returns:
            The jobs.

        Raises:
            ArtifactNotFoundError: When the artifact is given and does not exist for this owner.
        """
        with Session(self._engine) as session:
            query = select(ArtifactJobModel).where(ArtifactJobModel.username == username, _BACKGROUND_JOB)
            if artifact_id is not None:
                self._artifacts._owned(session, username, artifact_id)
                query = query.where(ArtifactJobModel.artifact_id == artifact_id)
            if conversation_id is not None:
                query = query.join(ArtifactModel, ArtifactModel.id == ArtifactJobModel.artifact_id).where(
                    _in_job_chat(conversation_id), ArtifactModel.username == username
                )
            rows = session.execute(_job_rows(query.order_by(ArtifactJobModel.created_at.desc()).limit(limit)))
            return [_row_record(found) for found in rows]

    def list_chat_runs(self, username: str, conversation_id: str, *, limit: int = 50) -> list[ChatRunRecord]:
        """List the optimization runs that the owner's chat started, newest first.

        Args:
            username: The owner of the chat and of the runs.
            conversation_id: The chat.
            limit: The most runs to return.

        Returns:
            The runs; empty for another user's chat.
        """
        with Session(self._engine) as session:
            rows = session.execute(
                select(
                    JobModel.optimization_id,
                    JobModel.payload_overview[PAYLOAD_OVERVIEW_NAME],
                    JobModel.status,
                    JobModel.message,
                    JobModel.created_at,
                )
                .join(AgentConversationModel, AgentConversationModel.id == JobModel.conversation_id)
                # A transferred run keeps its chat link, so the run owner must match too.
                .where(
                    JobModel.conversation_id == conversation_id,
                    AgentConversationModel.username == username,
                    JobModel.username == username,
                )
                .order_by(JobModel.created_at.desc())
                .limit(limit)
            ).all()
            return [
                ChatRunRecord(
                    id=run_id,
                    name=name if isinstance(name, str) else "",
                    status=status,
                    message=message,
                    created_at=created_at,
                )
                for run_id, name, status, message, created_at in rows
            ]

    def get(self, username: str, job_id: str, artifact_id: str | None = None) -> ArtifactJobRecord:
        """Read one job of the owner.

        Args:
            username: The owner.
            job_id: The job.
            artifact_id: The artifact the job must belong to, or None for any.

        Returns:
            The job.

        Raises:
            ArtifactJobNotFoundError: When the job does not exist for this owner or artifact.
        """
        if not is_storable(job_id) or (artifact_id is not None and not is_storable(artifact_id)):
            raise ArtifactJobNotFoundError
        query = select(ArtifactJobModel).where(
            ArtifactJobModel.id == job_id, ArtifactJobModel.username == username, _BACKGROUND_JOB
        )
        if artifact_id is not None:
            query = query.where(ArtifactJobModel.artifact_id == artifact_id)
        with Session(self._engine) as session:
            found = session.execute(_job_rows(query)).first()
            if found is None:
                raise ArtifactJobNotFoundError
            return _row_record(found)

    def stop(self, username: str, job_id: str, artifact_id: str | None = None) -> ArtifactJobRecord:
        """Stop a queued or running job of the owner; a job that ended stays as it is.

        The chat notice goes out at once. The worker sees the stop on its next
        heartbeat, closes the box and writes the final cost into the notice.

        Args:
            username: The owner.
            job_id: The job.
            artifact_id: The artifact the job must belong to, or None for any.

        Returns:
            The job after the call.

        Raises:
            ArtifactJobNotFoundError: When the job does not exist for this owner or artifact.
        """
        with Session(self._engine) as session:
            row = self._owned_job(session, username, job_id, artifact_id, lock=True)
            if row.status in ACTIVE_JOB_STATES:
                # A queued job has no worker, so its cost is final now.
                queued = row.status == "queued"
                now = datetime.now(UTC)
                row.status = "stopped"
                row.error_code = "stopped_by_user"
                row.updated_at = now
                _settle_cost(session, row, now, ended=queued)
                _notice(session, row)
                record = _job_record(row, request=_view_keys(session, row.id))
                session.commit()
                return record
            return _job_record(row, request=_view_keys(session, row.id))

    def output(self, username: str, job_id: str, offset: int, limit: int) -> tuple[str, int, int, int]:
        """Read the job's output from an absolute offset.

        Args:
            username: The owner.
            job_id: The job.
            offset: The first character to read, counted from the start of all output.
            limit: The most characters to read.

        Returns:
            The text, the offset it really starts at (later when the tail
            dropped the asked part), the offset after it and the total length.

        Raises:
            ArtifactJobNotFoundError: When the job does not exist for this owner.
        """
        with Session(self._engine) as session:
            result = self._owned_job(session, username, job_id).result or {}
        text = str(result.get("output") or "")
        start = int(result.get("output_start") or 0)
        total = start + len(text)
        begin = min(max(offset, start), total)
        piece = text[begin - start : begin - start + limit]
        return piece, begin, begin + len(piece), total

    def queue_message(self, username: str, job_id: str, text: str) -> ArtifactJobRecord:
        """Queue a message for a running agent job; the job reads it before its next model step.

        Args:
            username: The owner.
            job_id: The job.
            text: The message.

        Returns:
            The job.

        Raises:
            ArtifactJobNotFoundError: When the job does not exist for this owner.
            ArtifactJobStateError: When the job is not an agent job, has ended, or holds too many messages.
            ArtifactTextUnstorableError: When the text holds a NUL or a lone surrogate.
        """
        _check_storable(text)
        with Session(self._engine) as session:
            row = self._owned_job(session, username, job_id, lock=True)
            request = _view_keys(session, job_id)
            result = dict(row.result or {})
            messages = list(result.get("messages") or [])
            if request.get("kind") != "agent" or row.status not in ACTIVE_JOB_STATES:
                raise ArtifactJobStateError
            if len(messages) >= MAX_JOB_MESSAGES:
                raise ArtifactJobStateError
            result["messages"] = [*messages, text]
            row.result = result
            record = _job_record(row, request=request)
            session.commit()
            return record

    def for_token(self, token: str) -> ArtifactJobRecord | None:
        """Find the running job that a scoped job token belongs to.

        Args:
            token: The bearer token, ``skyj_<job id>.<secret>``.

        Returns:
            The job while it runs and the secret matches, else None: the token
            expires when the job ends.
        """
        job_id, _, secret = token.removeprefix(JOB_TOKEN_PREFIX).partition(".")
        if not (token.startswith(JOB_TOKEN_PREFIX) and job_id and secret and is_storable(token)):
            return None
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, options=[defer(ArtifactJobModel.request)])
            if row is None or row.status != "running":
                return None
            expected = str((row.result or {}).get("token_sha256") or "")
            if not expected or not secrets.compare_digest(expected, _token_hash(secret)):
                return None
            return _job_record(row, request=_view_keys(session, job_id))

    def claim(self) -> tuple[ArtifactJobRecord, str] | None:
        """Claim the oldest queued job for this worker and give it a fresh scoped token.

        Returns:
            The running job and its token, or None when no job waits.
        """
        with Session(self._engine) as session:
            candidates = session.scalars(
                select(ArtifactJobModel.id)
                .where(ArtifactJobModel.status == "queued")
                .order_by(ArtifactJobModel.created_at)
                .limit(5)
            ).all()
            for job_id in candidates:
                # A guarded update, so two workers never claim one job on any database.
                now = datetime.now(UTC)
                claimed = session.execute(
                    update(ArtifactJobModel)
                    .where(ArtifactJobModel.id == job_id, ArtifactJobModel.status == "queued")
                    .values(status="running", updated_at=now),
                    execution_options={"synchronize_session": False},
                )
                if not claimed.rowcount:
                    continue
                row = session.get(ArtifactJobModel, job_id)
                assert row is not None
                secret = secrets.token_urlsafe(32)
                result = dict(row.result or {})
                result["token_sha256"] = _token_hash(secret)
                result["started_at"] = now.isoformat()
                row.result = result
                session.commit()
                return _job_record(row), f"{JOB_TOKEN_PREFIX}{job_id}.{secret}"
            return None

    def heartbeat(self, job_id: str, cost_cents: int | None = None) -> str | None:
        """Mark a running job alive, keep its cost so far and read its state.

        Args:
            job_id: The job.
            cost_cents: The spend so far, for the chat card; None keeps the stored one.

        Returns:
            The job's status, or None when the row is gone (its artifact was deleted).
        """
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None:
                return None
            status = row.status
            if status == "running":
                row.updated_at = datetime.now(UTC)
                if cost_cents is not None:
                    row.cost_cents = cost_cents
                # A read after the commit would load the row again, with its files.
                session.commit()
            return status

    def progress(self, job_id: str, text: str, done: int | None = None, total: int | None = None) -> None:
        """Keep the job's last progress line and its optional counts.

        Args:
            job_id: The job.
            text: The progress line.
            done: The items done, if the job counts them.
            total: The items in all, if the job counts them.
        """
        line = text[:MAX_PROGRESS_TEXT_CHARS]
        if not is_storable(line):
            return
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None or row.status != "running":
                return
            result = dict(row.result or {})
            result["progress"] = {"text": line, "done": done, "total": total}
            row.result = result
            row.updated_at = datetime.now(UTC)
            session.commit()

    def append_output(self, job_id: str, text: str) -> None:
        """Add text to the job's output and keep only the last :data:`MAX_JOB_OUTPUT_CHARS`.

        Args:
            job_id: The job.
            text: The new output.
        """
        clean = storable_text(text)
        if not clean:
            return
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None:
                return
            result = dict(row.result or {})
            output = str(result.get("output") or "") + clean
            start = int(result.get("output_start") or 0)
            if len(output) > MAX_JOB_OUTPUT_CHARS:
                cut = len(output) - MAX_JOB_OUTPUT_CHARS
                output = output[cut:]
                start += cut
            result["output"] = output
            result["output_start"] = start
            row.result = result
            session.commit()

    def take_messages(self, job_id: str) -> list[str]:
        """Take the messages queued for a job, so each one reaches it once.

        Args:
            job_id: The job.

        Returns:
            The messages, oldest first.
        """
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None:
                return []
            result = dict(row.result or {})
            messages = [str(message) for message in result.get("messages") or []]
            if messages:
                result["messages"] = []
                row.result = result
                session.commit()
            return messages

    def finish(
        self,
        job_id: str,
        status: JobStatus,
        *,
        reason: str | None = None,
        summary: str | None = None,
        cost_cents: int | None = None,
    ) -> ArtifactJobRecord | None:
        """End a running job and send its chat notice; a job that a stop ended keeps its state.

        Args:
            job_id: The job.
            status: ``completed``, ``failed`` or ``stopped``.
            reason: The end reason, such as ``cap_reached``.
            summary: A short result for the notice.
            cost_cents: The job's spend on the artifact's budget; the job's own
                usage records replace it when the job has any.

        Returns:
            The job after the call, or None when the row is gone.
        """
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None:
                return None
            if cost_cents is not None:
                row.cost_cents = cost_cents
            if row.status in ACTIVE_JOB_STATES:
                row.status = status
                row.error_code = reason
                result = dict(row.result or {})
                if summary:
                    clean = storable_text(summary)
                    result["summary"] = clean[:MAX_JOB_SUMMARY_CHARS]
                row.result = result
            now = datetime.now(UTC)
            row.updated_at = now
            _settle_cost(session, row, now, ended=True)
            _notice(session, row)
            record = _job_record(row, request=_view_keys(session, row.id))
            session.commit()
            return record

    def has_sweep_work(self) -> bool:
        """Tell in one read whether :meth:`sweep_stale` or :meth:`settle_costs` can find a job.

        Both select a subset of these rows: the running jobs, and the ended
        jobs whose cost is not final.

        Returns:
            Whether a job runs or waits for its final cost.
        """
        with Session(self._engine) as session:
            open_job = session.scalar(
                select(ArtifactJobModel.id)
                .where(
                    or_(
                        ArtifactJobModel.status == "running",
                        ArtifactJobModel.status.in_(TERMINAL_JOB_STATES)
                        & (ArtifactJobModel.result["cost_final"].as_boolean() == false()),
                    )
                )
                .limit(1)
            )
            return open_job is not None

    def sweep_stale(self, now: datetime | None = None) -> list[str]:
        """End the jobs whose worker died, so the caller can close their boxes.

        A running job with no heartbeat for :data:`JOB_HEARTBEAT_TIMEOUT_SECONDS`
        fails with ``worker_lost``; nothing runs it again. A job stopped while
        it ran, whose worker did not end it in that time, keeps its stop.

        Args:
            now: The current time; the clock when None.

        Returns:
            The ids of the lost jobs.
        """
        now = now or datetime.now(UTC)
        cutoff = now.timestamp() - JOB_HEARTBEAT_TIMEOUT_SECONDS
        lost: list[str] = []
        with Session(self._engine) as session:
            # Find the stale rows without a lock, then lock only those: a lock on every
            # running row would make each live job's heartbeat wait for the sweep.
            stale = [
                job_id
                for job_id, updated_at in session.execute(
                    select(ArtifactJobModel.id, ArtifactJobModel.updated_at).where(
                        or_(
                            ArtifactJobModel.status == "running",
                            # A stop leaves the box to the worker; the worker's end adds ``ended_at``.
                            (ArtifactJobModel.status == "stopped")
                            & (ArtifactJobModel.result["cost_final"].as_boolean() == false())
                            & ArtifactJobModel.result["ended_at"].as_string().is_(None),
                        )
                    )
                )
                if _as_utc(updated_at).timestamp() < cutoff
            ]
            if not stale:
                return lost
            rows = session.scalars(
                select(ArtifactJobModel)
                .where(ArtifactJobModel.id.in_(stale), ArtifactJobModel.status.in_(("running", "stopped")))
                .options(defer(ArtifactJobModel.request))
                .order_by(ArtifactJobModel.id)
                .with_for_update()
            ).all()
            for row in rows:
                # A heartbeat or the worker's end can land between the two reads.
                if _as_utc(row.updated_at).timestamp() >= cutoff or "ended_at" in (row.result or {}):
                    continue
                if row.status == "running":
                    row.status = "failed"
                    row.error_code = "worker_lost"
                    row.updated_at = now
                _settle_cost(session, row, now, ended=True)
                _notice(session, row)
                lost.append(row.id)
            session.commit()
        return lost

    def settle_costs(self, now: datetime | None = None) -> list[str]:
        """Write the settled cost of ended jobs whose usage was still open at their end.

        Billing settles a box's usage after it closes, and a lost worker's
        usage later still. Each pass reads the jobs' usage records again and
        brings the cost in the job and in its chat notice up to date.

        Args:
            now: The current time; the clock when None.

        Returns:
            The ids of the jobs whose cost changed or became final.
        """
        now = now or datetime.now(UTC)
        changed: list[str] = []
        with Session(self._engine) as session:
            rows = session.scalars(
                select(ArtifactJobModel)
                .where(
                    ArtifactJobModel.status.in_(TERMINAL_JOB_STATES),
                    ArtifactJobModel.result["cost_final"].as_boolean() == false(),
                    ArtifactJobModel.result["ended_at"].as_string().is_not(None),
                )
                .options(defer(ArtifactJobModel.request))
                .order_by(ArtifactJobModel.id)
                .with_for_update()
            ).all()
            for row in rows:
                before = row.cost_cents
                _settle_cost(session, row, now, ended=True)
                if row.cost_cents == before and not (row.result or {}).get("cost_final"):
                    continue
                _notice(session, row)
                changed.append(row.id)
            session.commit()
        return changed

    def record_operation(self, job_id: str, operation_id: str) -> None:
        """Keep one usage record of the job, so its cost counts only its own work.

        Args:
            job_id: The job.
            operation_id: The usage record that the job's box or model call reserved.
        """
        with Session(self._engine) as session:
            row = session.get(ArtifactJobModel, job_id, with_for_update=True, options=[defer(ArtifactJobModel.request)])
            if row is None:
                return
            result = dict(row.result or {})
            operations = list(result.get("operations") or [])
            if operation_id in operations:
                return
            result["operations"] = [*operations, operation_id]
            row.result = result
            session.commit()

    def cost(self, job_id: str) -> int:
        """Read the job's own spend so far from its usage records.

        Args:
            job_id: The job.

        Returns:
            The spend in cents, rounded up; 0 for a job with no usage yet.
        """
        with Session(self._engine) as session:
            operations = session.scalar(
                select(ArtifactJobModel.result["operations"]).where(ArtifactJobModel.id == job_id)
            )
            return _job_cost(session, [str(operation) for operation in operations or []])[0]

    def take_notices(self, username: str, conversation_id: str, *, deliver: bool = True) -> list[ArtifactJobRecord]:
        """Take the ended jobs of a chat that the agent has not read yet.

        Args:
            username: The owner of the chat.
            conversation_id: The chat.
            deliver: False only reads the jobs; :meth:`deliver_notices` takes them later.

        Returns:
            The jobs, oldest first; each one comes back once after its delivery.
        """
        with Session(self._engine) as session:
            rows = session.execute(
                _view_request(select(ArtifactJobModel))
                .join(ArtifactModel, ArtifactModel.id == ArtifactJobModel.artifact_id)
                .where(
                    _in_job_chat(conversation_id),
                    ArtifactJobModel.username == username,
                    ArtifactJobModel.status.in_(TERMINAL_JOB_STATES),
                    ArtifactJobModel.result["noticed"].as_boolean(),
                    # A long chat keeps every delivered job; only the new ones may load.
                    or_(
                        ArtifactJobModel.result["delivered"].as_boolean().is_(None),
                        ArtifactJobModel.result["delivered"].as_boolean() == false(),
                    ),
                )
                .order_by(ArtifactJobModel.id)
                # Lock only the job rows; the chat's artifacts stay free for other writers.
                .with_for_update(of=ArtifactJobModel)
            ).all()
            taken: list[ArtifactJobRecord] = []
            for row, *keys in rows:
                if deliver:
                    row.result = {**(row.result or {}), "delivered": True}
                taken.append(_job_record(row, request=dict(zip(_VIEW_REQUEST_KEYS, keys, strict=True))))
            if taken and deliver:
                session.commit()
            return sorted(taken, key=lambda job: job.updated_at)

    def deliver_notices(self, job_ids: list[str]) -> None:
        """Note that the agent has the notices of these jobs.

        Args:
            job_ids: The jobs of :meth:`take_notices`.
        """
        with Session(self._engine) as session:
            query = select(ArtifactJobModel).where(ArtifactJobModel.id.in_(job_ids)).order_by(ArtifactJobModel.id)
            for row in session.scalars(query.options(defer(ArtifactJobModel.request)).with_for_update()):
                row.result = {**(row.result or {}), "delivered": True}
            session.commit()


# The app runtime (SKY-1055) keeps its builds as ``artifact_jobs`` rows. Each
# row's request names its ``runtime``, so the background jobs of other issues
# can share the table. Its statuses never use ``queued`` or ``running``, which
# those jobs use.


@dataclass(frozen=True)
class RuntimeJobRecord:
    """One build of an app artifact."""

    id: str
    artifact_id: str
    username: str
    status: str
    request: dict[str, Any]
    result: dict[str, Any] | None
    error_code: str | None
    updated_at: datetime


@dataclass(frozen=True)
class ArtifactHead:
    """The owner, kind, newest version and setup state of an artifact, with no content."""

    username: str
    kind: str
    latest_version: int
    setup_state: str | None = None


def artifact_head(engine: Engine, artifact_id: str) -> ArtifactHead | None:
    """Return the owner, kind, newest version and setup state of an artifact, for a route with no session.

    The frame route reads this on every file request, so it leaves out the content.

    Args:
        engine: The engine that holds the artifact tables.
        artifact_id: The artifact.

    Returns:
        The head, or None when the artifact does not exist.
    """
    if not is_storable(artifact_id):
        return None
    with Session(engine) as session:
        row = session.execute(
            select(
                ArtifactModel.username, ArtifactModel.kind, ArtifactModel.latest_version, ArtifactModel.setup_state
            ).where(ArtifactModel.id == artifact_id)
        ).first()
    return None if row is None else ArtifactHead(*row)


def find_runtime_job(
    engine: Engine, artifact_id: str, runtime: str, version: int, *, with_result: bool = False
) -> RuntimeJobRecord | None:
    """Return the newest runtime row of one kind for one version of an artifact.

    Args:
        engine: The engine that holds the artifact tables.
        artifact_id: The artifact.
        runtime: The row kind; ``build`` for a build.
        version: The version number.
        with_result: Load the result of a built row too. It holds the whole
            packed bundle, so a state read leaves it out.

    Returns:
        The newest matching row, or None. A built row read without
        ``with_result`` has no result.
    """
    with Session(engine) as session:
        rows = session.execute(
            select(
                ArtifactJobModel.id,
                ArtifactJobModel.username,
                ArtifactJobModel.status,
                ArtifactJobModel.request,
                ArtifactJobModel.error_code,
                ArtifactJobModel.updated_at,
            )
            .where(ArtifactJobModel.artifact_id == artifact_id)
            .order_by(ArtifactJobModel.created_at.desc())
        ).all()
        for job_id, username, status, request, error_code, updated in rows:
            if (request or {}).get("runtime") != runtime or (request or {}).get("version") != version:
                continue
            result = None
            if with_result or status != "built":
                result = session.scalar(select(ArtifactJobModel.result).where(ArtifactJobModel.id == job_id))
            return RuntimeJobRecord(
                id=job_id,
                artifact_id=artifact_id,
                username=username,
                status=status,
                request=dict(request or {}),
                result=result,
                error_code=error_code,
                updated_at=updated if updated.tzinfo else updated.replace(tzinfo=UTC),
            )
    return None


def save_runtime_job(
    engine: Engine,
    *,
    artifact_id: str,
    username: str,
    request: dict[str, Any],
    status: str,
    job_id: str | None = None,
    result: dict[str, Any] | None = None,
    error_code: str | None = None,
) -> str:
    """Insert a runtime row, or change the status, result and error of one.

    A change is one UPDATE with no read first, so a row that the artifact's
    delete removed in the meantime changes nothing and raises no error.

    Args:
        engine: The engine that holds the artifact tables.
        artifact_id: The artifact.
        username: The artifact's owner.
        request: The row's request; it names the ``runtime`` and the ``version``.
        status: The new status.
        job_id: The row to change; None inserts a new row.
        result: The new result.
        error_code: The new error code, or None.

    Returns:
        The row id. A changed row that the artifact's delete removed returns its id too.
    """
    result = make_storable(result)
    now = datetime.now(UTC)
    with Session(engine) as session:
        if job_id is not None:
            session.execute(
                update(ArtifactJobModel)
                .where(ArtifactJobModel.id == job_id)
                .values(status=status, result=result, error_code=error_code, updated_at=now)
            )
            session.commit()
            return job_id
        row = ArtifactJobModel(
            artifact_id=artifact_id,
            username=username,
            request=request,
            status=status,
            result=result,
            error_code=error_code,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.commit()
        return row.id


def claim_runtime_build(
    engine: Engine,
    *,
    artifact_id: str,
    username: str,
    version: int,
    fresh_after: datetime,
    retry_codes: Collection[str],
    network: bool = False,
) -> str | None:
    """Claim the build of one version, so two opens in any processes start one paid build.

    One transaction locks the artifact row and reads the version's rows. It
    inserts a new "building" row only when no fresh build runs and the newest
    row is not a kept result: a "built" row, or a failure with a code other
    than the ``retry_codes``. The lock makes a second opener wait for the first
    one's commit, so the second sees the first's row, also when the first
    already finished. No clock decides the winner.

    Args:
        engine: The engine that holds the artifact tables.
        artifact_id: The artifact.
        username: The artifact's owner.
        version: The version number.
        fresh_after: A "building" row older than this belongs to a stopped process.
        retry_codes: The error codes of failures that the next open builds again.
        network: Whether this build has the network. A failure kept with the
            other network setting is not kept for this build (SKY-1057).

    Returns:
        The new row id when this opener builds, or None when another build
        runs, the version has a kept result, or the artifact is gone.
    """
    with Session(engine) as session:
        # A no-op write takes the row lock on PostgreSQL and the write lock on SQLite.
        locked = session.execute(
            update(ArtifactModel)
            .where(ArtifactModel.id == artifact_id)
            .values(latest_version=ArtifactModel.latest_version)
        )
        if locked.rowcount == 0:
            session.rollback()
            return None
        rows = session.execute(
            select(
                ArtifactJobModel.request,
                ArtifactJobModel.status,
                ArtifactJobModel.error_code,
                ArtifactJobModel.updated_at,
            )
            .where(ArtifactJobModel.artifact_id == artifact_id)
            .order_by(ArtifactJobModel.created_at.desc())
        ).all()
        newest = True
        for row_request, status, error_code, updated in rows:
            request = row_request or {}
            if request.get("runtime") != "build" or request.get("version") != version:
                continue
            updated = updated if updated.tzinfo else updated.replace(tzinfo=UTC)
            # A row from before SKY-1057 has no network key and counts as a match.
            other_network = status != "built" and "network" in request and bool(request["network"]) != network
            kept = newest and status != "building" and error_code not in retry_codes and not other_network
            if kept or (status == "building" and updated >= fresh_after):
                session.rollback()
                return None
            newest = False
        now = datetime.now(UTC)
        row = ArtifactJobModel(
            artifact_id=artifact_id,
            username=username,
            request={"runtime": "build", "version": version, "network": network},
            status="building",
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.commit()
        return row.id
