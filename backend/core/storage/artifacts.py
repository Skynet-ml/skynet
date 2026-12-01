"""Persistence for artifacts and their immutable versions (SKY-1046).

An artifact is a page the agent builds next to one chat. Each change writes a
new full copy of the content as the next version; no version is ever changed.
Every read and write names the owner, so a caller never sees or changes an
artifact of another account: the store answers as if it did not exist.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import delete, func, select, update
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
MAX_STORAGE_KEY_CHARS = 200
MAX_STORAGE_VALUE_BYTES = 256 * 1024
MAX_STORAGE_ARTIFACT_BYTES = 5 * 1024 * 1024
# The bridge's own limit. The response serializer fails far deeper, so a deeper value
# would save and then break every read of it.
MAX_JSON_DEPTH = 64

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
    conversation_id: str
    kind: str
    title: str
    dataset_id: str | None
    budget_id: str | None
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

    def bind_dataset(self, username: str, artifact_id: str, dataset_id: str) -> ArtifactRecord:
        """Bind the artifact to a dataset; the caller checks that the owner owns the dataset.

        Args:
            username: The owner.
            artifact_id: The artifact.
            dataset_id: The dataset the Data block reads and writes.

        Returns:
            The artifact after the change.

        Raises:
            ArtifactNotFoundError: When it does not exist for this owner.
            ArtifactTextUnstorableError: When the dataset id holds a NUL or a lone surrogate.
        """
        _check_storable(dataset_id)
        with Session(self._engine) as session:
            row = self._owned(session, username, artifact_id, lock=True)
            row.dataset_id = dataset_id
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
            ArtifactNotFoundError: When the artifact does not exist for this owner.
        """
        with Session(self._engine) as session:
            self._owned(session, username, artifact_id)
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
            delete_artifact_rows(session, [artifact_id])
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
    """The owner, kind and newest version of an artifact, with no content."""

    username: str
    kind: str
    latest_version: int


def artifact_head(engine: Engine, artifact_id: str) -> ArtifactHead | None:
    """Return the owner, kind and newest version of an artifact, for a route that has no session to name one.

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
            select(ArtifactModel.username, ArtifactModel.kind, ArtifactModel.latest_version).where(
                ArtifactModel.id == artifact_id
            )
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
            kept = newest and status != "building" and error_code not in retry_codes
            if kept or (status == "building" and updated >= fresh_after):
                session.rollback()
                return None
            newest = False
        now = datetime.now(UTC)
        row = ArtifactJobModel(
            artifact_id=artifact_id,
            username=username,
            request={"runtime": "build", "version": version},
            status="building",
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.commit()
        return row.id
