"""Persistence for artifacts and their immutable versions (SKY-1046).

An artifact is a page the agent builds next to one chat. Each change writes a
new full copy of the content as the next version; no version is ever changed.
Every read and write names the owner, so a caller never sees or changes an
artifact of another account: the store answers as if it did not exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .models import (
    AgentConversationModel,
    ArtifactConnectorGrantModel,
    ArtifactJobModel,
    ArtifactLibraryEntryModel,
    ArtifactModel,
    ArtifactShareModel,
    ArtifactStorageModel,
    ArtifactVersionModel,
)

ArtifactKind = Literal["markdown", "code", "html", "svg", "diagram", "react", "component_view", "app"]
MAX_CONTENT_BYTES = 1024 * 1024

# The tables that hang off one artifact. Postgres cascades them from the
# artifact row; they are deleted explicitly too, because SQLite runs with
# foreign keys off unless a connection turns them on.
_ARTIFACT_CHILDREN = (
    ArtifactVersionModel,
    ArtifactStorageModel,
    ArtifactLibraryEntryModel,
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
    conversation_id: str
    kind: str
    title: str
    dataset_id: str | None
    budget_cap_cents: int | None
    latest_version: int
    content: str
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


def _check_storable(*values: str | None) -> None:
    """Refuse text that a PostgreSQL text column cannot hold.

    Args:
        values: The text fields of one write.

    Raises:
        ArtifactTextUnstorableError: When a value holds a NUL or a lone surrogate.
    """
    if not all(is_storable(value) for value in values):
        raise ArtifactTextUnstorableError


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
        budget_cap_cents=row.budget_cap_cents,
        latest_version=row.latest_version,
        content=content,
        created_at=row.created_at,
        updated_at=row.updated_at,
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


def delete_conversation_artifacts(session: Session, conversation_ids: list[str]) -> int:
    """Delete the artifacts of the given chats, in the caller's transaction.

    Args:
        session: An open session; the caller commits.
        conversation_ids: The chats whose artifacts go.

    Returns:
        The number of deleted rows.
    """
    if not conversation_ids:
        return 0
    artifact_ids = list(
        session.scalars(select(ArtifactModel.id).where(ArtifactModel.conversation_id.in_(conversation_ids)))
    )
    return delete_artifact_rows(session, artifact_ids)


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

        Args:
            session: The session that holds the lock.
            row: The artifact row.
            content: The full new content.
            message_id: The chat message that made the version.

        Returns:
            The artifact after the write.
        """
        now = datetime.now(UTC)
        row.latest_version += 1
        row.updated_at = now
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
    ) -> ArtifactRecord:
        """Create an artifact in one of the owner's chats, with its first version.

        Args:
            username: The owner.
            conversation_id: The owner's chat that the artifact belongs to.
            kind: One of :data:`ArtifactKind`.
            title: The title.
            content: The full content of version 1.
            dataset_id: The dataset the artifact binds to, if any.
            message_id: The chat message that made it.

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

    def list_for_conversation(self, username: str, conversation_id: str) -> list[ArtifactRecord]:
        """List the owner's artifacts in one chat, oldest first.

        Args:
            username: The owner.
            conversation_id: The chat.

        Returns:
            The artifacts with their newest content; empty for another account's chat.
        """
        if not is_storable(conversation_id):
            return []
        with Session(self._engine) as session:
            rows = session.execute(
                select(ArtifactModel, ArtifactVersionModel.content)
                .outerjoin(
                    ArtifactVersionModel,
                    (ArtifactVersionModel.artifact_id == ArtifactModel.id)
                    & (ArtifactVersionModel.number == ArtifactModel.latest_version),
                )
                .where(ArtifactModel.username == username, ArtifactModel.conversation_id == conversation_id)
                .order_by(ArtifactModel.created_at, ArtifactModel.id)
            ).all()
            return [_to_record(row, content or "") for row, content in rows]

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
            delete_artifact_rows(session, [artifact_id])
            session.commit()
