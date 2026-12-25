"""Tests for the artifact store (SKY-1046).

The store runs on in-memory SQLite with foreign keys off, as SQLite starts.
So the tests show that a delete removes every child row by itself, without
the Postgres cascade.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, Update, create_engine, event, func, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...api import account_data_service
from ...api.account_data_service import delete_account, export_account
from .. import artifacts as artifacts_module
from ..artifacts import (
    JOB_HEARTBEAT_TIMEOUT_SECONDS,
    JOB_NOTICE_TOOL,
    MAX_CONTENT_BYTES,
    MAX_JOB_OUTPUT_CHARS,
    MAX_JOBS_PER_ARTIFACT,
    MAX_JOBS_PER_USER,
    MAX_LIBRARY_ENTRIES,
    MAX_SHARES_PER_HOUR,
    MAX_STORAGE_ARTIFACT_BYTES,
    MAX_STORAGE_VALUE_BYTES,
    SETUP_PENDING,
    ArtifactBindingRecord,
    ArtifactChatNotFoundError,
    ArtifactContentTooLargeError,
    ArtifactEditMatchError,
    ArtifactHead,
    ArtifactJobLimitError,
    ArtifactJobNotFoundError,
    ArtifactJobStateError,
    ArtifactJobStore,
    ArtifactLibraryFullError,
    ArtifactLibraryStore,
    ArtifactNotFoundError,
    ArtifactNotShareableError,
    ArtifactSetupPendingError,
    ArtifactShareRateError,
    ArtifactStorageLimitError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    _lock_user_jobs,
    _lock_user_library,
    artifact_head,
    claim_runtime_build,
    delete_artifact_rows,
    find_runtime_job,
    make_storable,
    release_conversation_artifacts,
    save_runtime_job,
)
from ..models import (
    AgentConversationModel,
    AgentMessageModel,
    ArtifactConnectorGrantModel,
    ArtifactJobModel,
    ArtifactLibraryEntryModel,
    ArtifactLibraryShareGrantModel,
    ArtifactLibraryVersionModel,
    ArtifactModel,
    ArtifactShareModel,
    ArtifactStorageModel,
    ArtifactVersionModel,
    Base,
    ExecutionOperationModel,
    JobModel,
    UserModel,
)

_OWNER = "owner@example.test"
_OTHER = "other@example.test"
_RETRY = "artifacts.runtime.unavailable"
_CHILDREN = (
    ArtifactVersionModel,
    ArtifactStorageModel,
    ArtifactShareModel,
    ArtifactJobModel,
    ArtifactConnectorGrantModel,
)


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Yield an in-memory SQLite engine with the full schema and two chats.

    Yields:
        The engine.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner", username=_OWNER, title="t"))
        session.add(AgentConversationModel(id="chat-other", username=_OTHER, title="t"))
        session.commit()
    yield engine
    engine.dispose()


def _count(engine: Engine, model: type[Base]) -> int:
    """Count the rows of one table.

    Args:
        engine: The engine.
        model: The table's model.

    Returns:
        The row count.
    """
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _add_children(engine: Engine, artifact_id: str, username: str) -> None:
    """Add one row to each artifact child table except versions.

    Args:
        engine: The engine.
        artifact_id: The artifact the rows hang off.
        username: The account that owns the rows.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(ArtifactStorageModel(artifact_id=artifact_id, key="k", value={"a": 1}, updated_at=now))
        session.add(
            ArtifactShareModel(
                id=f"share-{artifact_id}",
                artifact_id=artifact_id,
                version_number=1,
                created_by=username,
                recipient_email="someone@example.test",
                kind="react",
                title="t",
                content="x",
                manifest={},
                created_at=now,
            )
        )
        session.add(ArtifactJobModel(id=f"job-{artifact_id}", artifact_id=artifact_id, username=username, request={}))
        session.add(
            ArtifactConnectorGrantModel(artifact_id=artifact_id, connector="github", username=username, allowed=True)
        )
        session.commit()


def test_create_writes_version_one(engine: Engine) -> None:
    """A new artifact starts at version 1 with its content and message id."""
    store = ArtifactStore(engine)
    record = store.create(
        _OWNER, conversation_id="chat-owner", kind="markdown", title="Notes", content="# hi", message_id="m1"
    )
    assert record.latest_version == 1
    assert record.content == "# hi"
    assert record.budget_cap_cents is None
    version = store.get_version(_OWNER, record.id, 1)
    assert (version.content, version.message_id) == ("# hi", "m1")


def test_create_in_another_accounts_chat_is_not_found(engine: Engine) -> None:
    """An artifact cannot go into a chat of another account."""
    with pytest.raises(ArtifactNotFoundError):
        ArtifactStore(engine).create(_OWNER, conversation_id="chat-other", kind="code", title="t", content="x")
    assert _count(engine, ArtifactModel) == 0


def test_rewrite_and_update_append_versions(engine: Engine) -> None:
    """Each write adds a version and leaves the older versions unchanged."""
    store = ArtifactStore(engine)
    created = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="a = 1")
    store.rewrite(_OWNER, created.id, content="a = 2\nb = 2", message_id="m2")
    updated = store.update(_OWNER, created.id, old_string="a = 2", new_string="a = 3", message_id="m3")
    assert updated.latest_version == 3
    assert updated.content == "a = 3\nb = 2"
    versions = store.list_versions(_OWNER, created.id)
    assert [(v.number, v.content, v.message_id) for v in versions] == [
        (1, "a = 1", None),
        (2, "a = 2\nb = 2", "m2"),
        (3, "a = 3\nb = 2", "m3"),
    ]


def test_writes_of_one_message_make_one_version(engine: Engine) -> None:
    """Writes from the message that made the newest version replace it, so one turn makes one version."""
    store = ArtifactStore(engine)
    created = store.create(
        _OWNER, conversation_id="chat-owner", kind="code", title="t", content="a = 1", message_id="turn-1"
    )
    store.rewrite(_OWNER, created.id, content="a = 2", message_id="turn-1")
    same = store.update(_OWNER, created.id, old_string="a = 2", new_string="a = 3", message_id="turn-1")
    later = store.rewrite(_OWNER, created.id, content="a = 4", message_id="turn-2")
    assert same.latest_version == 1
    assert same.content == "a = 3"
    assert later.latest_version == 2
    versions = store.list_versions(_OWNER, created.id)
    assert [(v.number, v.content, v.message_id) for v in versions] == [(1, "a = 3", "turn-1"), (2, "a = 4", "turn-2")]


def test_a_write_reads_no_code_to_compare_the_message(engine: Engine) -> None:
    """A write reads the message id of the newest version, and its code only when an update must edit it."""
    store = ArtifactStore(engine)
    page = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="a", message_id="m1")
    reads: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Record one read of the versions.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_rest: The parameters and the context.
        """
        if statement.startswith("SELECT") and "FROM artifact_versions" in statement:
            reads.append("code" if "artifact_versions.content" in statement else "id")

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        store.rewrite(_OWNER, page.id, content="b", message_id="m1")
        same = store.rewrite(_OWNER, page.id, content="b", message_id="m1")
        store.rewrite(_OWNER, page.id, content="c", message_id="m2")
        assert reads == ["id"] * 3
        reads.clear()
        store.update(_OWNER, page.id, old_string="c", new_string="d", message_id="m2")
        assert reads == ["code", "id"]
        reads.clear()
        store.rewrite(_OWNER, page.id, content="e")
        assert reads == []
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    assert (same.latest_version, same.content) == (1, "b")
    versions = store.list_versions(_OWNER, page.id)
    assert [(v.number, v.content, v.message_id) for v in versions] == [(1, "b", "m1"), (2, "d", "m2"), (3, "e", None)]


def test_bound_dataset_is_for_the_owner_only(engine: Engine) -> None:
    """The owner reads the binding, or None without one; another account gets the same error as for a missing id."""
    store = ArtifactStore(engine)
    page = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="a")
    assert store.bound_dataset(_OWNER, page.id) is None
    store.bind_dataset(_OWNER, page.id, "ds")
    assert store.bound_dataset(_OWNER, page.id) == "ds"
    for username, artifact_id in ((_OTHER, page.id), (_OWNER, "missing")):
        with pytest.raises(ArtifactNotFoundError):
            store.bound_dataset(username, artifact_id)


@pytest.mark.parametrize(
    ("content", "old_string", "count"), [("x", "a", 0), ("aa", "a", 2), ("aaaa", "a", 2), ("aaa", "aa", 2)]
)
def test_update_needs_exactly_one_match(engine: Engine, content: str, old_string: str, count: int) -> None:
    """An update refuses text that occurs 0 times or more than once, overlapping matches included."""
    store = ArtifactStore(engine)
    created = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content=content)
    with pytest.raises(ArtifactEditMatchError) as caught:
        store.update(_OWNER, created.id, old_string=old_string, new_string="b")
    assert caught.value.count == count
    assert store.get(_OWNER, created.id).latest_version == 1


def test_content_above_one_megabyte_is_refused(engine: Engine) -> None:
    """Content above 1 MB in UTF-8 is refused on create, rewrite and update."""
    store = ArtifactStore(engine)
    with pytest.raises(ArtifactContentTooLargeError):
        store.create(
            _OWNER, conversation_id="chat-owner", kind="code", title="t", content="x" * (MAX_CONTENT_BYTES + 1)
        )
    created = store.create(
        _OWNER, conversation_id="chat-owner", kind="code", title="t", content="x" * MAX_CONTENT_BYTES
    )
    with pytest.raises(ArtifactContentTooLargeError):
        store.rewrite(_OWNER, created.id, content="é" * (MAX_CONTENT_BYTES // 2 + 1))
    with pytest.raises(ArtifactContentTooLargeError):
        store.update(_OWNER, created.id, old_string="x" * MAX_CONTENT_BYTES, new_string="x" * (MAX_CONTENT_BYTES + 1))


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_unstorable_text_is_refused(engine: Engine, bad: str) -> None:
    """A NUL or a lone surrogate is refused before the write; an unstorable id is not found."""
    store = ArtifactStore(engine)
    base = {"conversation_id": "chat-owner", "kind": "code", "title": "t", "content": "x"}
    for field in ("title", "content", "dataset_id", "message_id"):
        with pytest.raises(ArtifactTextUnstorableError):
            store.create(_OWNER, **{**base, field: bad})
    created = store.create(_OWNER, **base)
    with pytest.raises(ArtifactTextUnstorableError):
        store.rewrite(_OWNER, created.id, content=bad)
    with pytest.raises(ArtifactTextUnstorableError):
        store.update(_OWNER, created.id, old_string="x", new_string=bad)
    with pytest.raises(ArtifactNotFoundError):
        store.get(_OWNER, bad)
    assert store.get(_OWNER, created.id).latest_version == 1


def test_another_account_cannot_read_or_change(engine: Engine) -> None:
    """Every read and write of another account's artifact is not found."""
    store = ArtifactStore(engine)
    created = store.create(_OWNER, conversation_id="chat-owner", kind="svg", title="t", content="<svg/>")
    for call in (
        lambda: store.get(_OTHER, created.id),
        lambda: store.rewrite(_OTHER, created.id, content="x"),
        lambda: store.update(_OTHER, created.id, old_string="svg", new_string="x"),
        lambda: store.list_versions(_OTHER, created.id),
        lambda: store.get_version(_OTHER, created.id, 1),
        lambda: store.delete(_OTHER, created.id),
    ):
        with pytest.raises(ArtifactNotFoundError):
            call()
    assert store.list_summaries(_OTHER) == []
    assert store.get(_OWNER, created.id).latest_version == 1


def test_list_summaries_holds_the_artifacts_of_every_chat(engine: Engine) -> None:
    """The workspace list holds the owner's artifacts from all chats, newest change first."""
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner-2", username=_OWNER, title="Second"))
        session.commit()
    store = ArtifactStore(engine)
    first = store.create(_OWNER, conversation_id="chat-owner", kind="markdown", title="a", content="1")
    second = store.create(_OWNER, conversation_id="chat-owner-2", kind="html", title="b", content="<p/>")
    store.create(_OTHER, conversation_id="chat-other", kind="code", title="c", content="x")
    store.rewrite(_OWNER, first.id, content="2")
    with Session(engine) as session:
        session.execute(
            update(ArtifactModel)
            .where(ArtifactModel.id == second.id)
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )
        session.commit()
    listed = store.list_summaries(_OWNER)
    assert [(r.id, r.conversation_id, r.conversation_title, r.kind, r.title, r.latest_version) for r in listed] == [
        (first.id, "chat-owner", "t", "markdown", "a", 2),
        (second.id, "chat-owner-2", "Second", "html", "b", 1),
    ]
    assert [r.id for r in store.list_summaries(_OWNER, limit=1)] == [first.id]


def test_delete_removes_every_child_row(engine: Engine) -> None:
    """Deleting an artifact deletes its rows in all six child tables."""
    store = ArtifactStore(engine)
    created = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="x")
    _add_children(engine, created.id, _OWNER)
    store.delete(_OWNER, created.id)
    assert _count(engine, ArtifactModel) == 0
    for model in _CHILDREN:
        assert _count(engine, model) == 0, model.__tablename__
    with pytest.raises(ArtifactNotFoundError):
        store.get_version(_OWNER, created.id, 1)


def test_release_conversation_artifacts_keeps_the_artifacts(engine: Engine) -> None:
    """A chat delete keeps its artifacts and their rows; only the chat link becomes empty."""
    store = ArtifactStore(engine)
    released = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="x")
    other = store.create(_OTHER, conversation_id="chat-other", kind="code", title="t", content="y")
    _add_children(engine, released.id, _OWNER)
    with Session(engine) as session:
        assert release_conversation_artifacts(session, ["chat-owner"]) == 1
        session.delete(session.get(AgentConversationModel, "chat-owner"))
        session.commit()
    assert store.get(_OWNER, released.id).conversation_id is None
    assert store.get(_OTHER, other.id).conversation_id == "chat-other"
    assert _count(engine, ArtifactStorageModel) == 1
    [summary] = store.list_summaries(_OWNER)
    assert (summary.id, summary.conversation_id, summary.conversation_title) == (released.id, None, None)
    store.rewrite(_OWNER, released.id, content="z")
    assert store.get(_OWNER, released.id).latest_version == 2


def test_account_deletion_removes_the_accounts_artifacts(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Account deletion removes the account's artifacts and its rows on other artifacts."""
    monkeypatch.setattr(account_data_service, "delete_copies", lambda _owner: None)
    store = ArtifactStore(engine)
    owned = store.create(_OWNER, conversation_id="chat-owner", kind="react", title="t", content="x")
    kept = store.create(_OTHER, conversation_id="chat-other", kind="react", title="t", content="y")
    _add_children(engine, owned.id, _OWNER)
    _add_children(engine, kept.id, _OTHER)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for entry_id, entry_owner in (("lib-owner", _OWNER), ("lib-other", _OTHER)):
            session.add(
                ArtifactLibraryEntryModel(
                    id=entry_id,
                    username=entry_owner,
                    source_artifact_id=kept.id,
                    kind="react",
                    title="t",
                    latest_version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(ArtifactLibraryVersionModel(entry_id=entry_id, number=1, content="y", created_at=now))
        session.add(
            ArtifactShareModel(
                id="share-to-owner",
                artifact_id=kept.id,
                version_number=1,
                created_by=_OTHER,
                recipient_email=_OWNER,
                recipient_username=_OWNER,
                kind="react",
                title="t",
                content="y",
                manifest={},
                created_at=now,
            )
        )
        session.add(ArtifactJobModel(id="job-x", artifact_id=kept.id, username=_OWNER, request={}, created_at=now))
        session.commit()
    with Session(engine) as session:
        delete_account(session, _OWNER)
        session.commit()
    with Session(engine) as session:
        assert list(session.scalars(select(ArtifactModel.id))) == [kept.id]
        for model in _CHILDREN:
            assert set(session.scalars(select(model.artifact_id))) == {kept.id}, model.__tablename__
        assert list(session.scalars(select(ArtifactLibraryEntryModel.username))) == [_OTHER]
        assert list(session.scalars(select(ArtifactLibraryVersionModel.entry_id))) == ["lib-other"]
        assert list(session.scalars(select(ArtifactShareModel.id))) == [f"share-{kept.id}"]
        assert list(session.scalars(select(ArtifactJobModel.username))) == [_OTHER]


def test_account_deletion_clears_the_sender_on_the_receivers_entries(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receiver keeps a UI the deleted account shared, with no address and still with its setup stage."""
    monkeypatch.setattr(account_data_service, "delete_copies", lambda _owner: None)
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="v1")
    share = library.share(_OWNER, page.id, email=_OTHER, columns=[])
    entry = library.accept(_OTHER, share.id)
    with Session(engine) as session:
        delete_account(session, _OWNER)
        session.commit()
    [kept] = library.list_entries(_OTHER)
    assert (kept.id, kept.shared_by) == (entry.id, "")
    opened, _ = library.open(_OTHER, entry.id, conversation_id="chat-other", dataset_id=None)
    assert library.setup(_OTHER, opened.id).state == "pending"


def test_account_export_lists_the_accounts_artifacts_with_versions(engine: Engine) -> None:
    """The account export holds the account's artifacts with every version, and no other account's."""
    store = ArtifactStore(engine)
    owned = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="a = 1")
    store.rewrite(_OWNER, owned.id, content="a = 2", message_id="m2")
    store.create(_OTHER, conversation_id="chat-other", kind="code", title="t", content="y")
    with Session(engine) as session:
        bundle = export_account(session, _OWNER)
    [artifact] = bundle["artifacts"]
    assert artifact["id"] == owned.id
    assert artifact["conversation_id"] == "chat-owner"
    assert artifact["latest_version"] == 2
    assert [(v["number"], v["content"], v["message_id"]) for v in artifact["versions"]] == [
        (1, "a = 1", None),
        (2, "a = 2", "m2"),
    ]


def test_account_export_holds_the_library_and_the_sent_and_received_shares(engine: Engine) -> None:
    """The export holds the library with its versions, and both share sides; a decline reads as pending."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="Labeler", content="v1")
    library.save(_OWNER, page.id, columns=["text"])
    sent = library.share(_OWNER, page.id, email=_OTHER, columns=["text"])
    library.decline(_OTHER, sent.id)
    with Session(engine) as session:
        session.add(UserModel(email=_OWNER, name="w", password_hash="x"))
        session.commit()
    theirs = artifacts.create(_OTHER, conversation_id="chat-other", kind="react", title="Theirs", content="t1")
    received = library.share(_OTHER, theirs.id, email=_OWNER, columns=[])
    with Session(engine) as session:
        owner = export_account(session, _OWNER)
        other = export_account(session, _OTHER)
    [entry] = owner["artifact_library"]
    assert (entry["title"], entry["shared_by"], [v["content"] for v in entry["versions"]]) == ("Labeler", None, ["v1"])
    [out] = owner["artifact_shares"]["sent"]
    assert (out["id"], out["recipient_email"], out["content"], out["status"], out["responded_at"]) == (
        sent.id,
        _OTHER,
        "v1",
        "pending",
        None,
    )
    [into] = owner["artifact_shares"]["received"]
    assert (into["id"], into["shared_by"], into["content"], into["status"]) == (received.id, _OTHER, "t1", "pending")
    assert [(s["status"], s["content"], s["manifest"]) for s in other["artifact_shares"]["received"]] == [
        ("declined", None, None)
    ]
    assert [s["id"] for s in other["artifact_shares"]["sent"]] == [received.id]


def test_account_export_leaves_out_stopped_shares_and_shares_sent_before_the_account(engine: Engine) -> None:
    """The receiver's export holds no code of a stopped share or of a share sent before the account existed."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    early = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="Early", content="early-code")
    library.share(_OWNER, early.id, email=_OTHER, columns=[])
    _receiver(engine)
    late = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="Late", content="stopped-code")
    stopped = library.share(_OWNER, late.id, email=_OTHER, columns=[])
    library.stop(_OWNER, stopped.id)
    with Session(engine) as session:
        other = export_account(session, _OTHER)
    assert other["artifact_shares"]["received"] == []
    assert "early-code" not in repr(other)
    assert "stopped-code" not in repr(other)


def test_account_export_lists_the_connector_grants_of_each_artifact(engine: Engine) -> None:
    """The account export lists the connector grants of the account's artifacts (SKY-1052)."""
    store = ArtifactStore(engine)
    owned = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    other = store.create(_OTHER, conversation_id="chat-other", kind="html", title="t", content="<p>")
    store.grant_connector(_OWNER, owned.id, "github")
    store.grant_connector(_OTHER, other.id, "notion")
    with Session(engine) as session:
        bundle = export_account(session, _OWNER)
    [artifact] = bundle["artifacts"]
    assert [(g["connector"], g["allowed"]) for g in artifact["connector_grants"]] == [("github", True)]
    assert artifact["connector_grants"][0]["created_at"]


def test_grant_connector_belongs_to_one_user_and_one_artifact(engine: Engine) -> None:
    """A grant allows one connector on one artifact for its owner only (SKY-1052)."""
    store = ArtifactStore(engine)
    first = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    second = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    assert not store.connector_granted(_OWNER, first.id, "github")
    store.grant_connector(_OWNER, first.id, "github")
    store.grant_connector(_OWNER, first.id, "github")
    assert store.connector_granted(_OWNER, first.id, "github")
    assert not store.connector_granted(_OWNER, first.id, "notion")
    assert not store.connector_granted(_OWNER, second.id, "github")
    with pytest.raises(ArtifactNotFoundError):
        store.connector_granted(_OTHER, first.id, "github")
    with pytest.raises(ArtifactNotFoundError):
        store.grant_connector(_OTHER, first.id, "notion")
    assert _count(engine, ArtifactConnectorGrantModel) == 1


def test_a_new_version_keeps_the_connector_grant(engine: Engine) -> None:
    """A rewrite adds a version and keeps the artifact's grants (SKY-1052)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    store.grant_connector(_OWNER, record.id, "github")
    store.rewrite(_OWNER, record.id, content="<p>2", message_id="m2")
    assert store.connector_granted(_OWNER, record.id, "github")


def test_a_denied_grant_row_does_not_allow(engine: Engine) -> None:
    """A stored row with ``allowed`` false does not allow the connector (SKY-1052)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    with Session(engine) as session:
        session.add(
            ArtifactConnectorGrantModel(artifact_id=record.id, connector="github", username=_OWNER, allowed=False)
        )
        session.commit()
    assert not store.connector_granted(_OWNER, record.id, "github")
    store.grant_connector(_OWNER, record.id, "github")
    assert store.connector_granted(_OWNER, record.id, "github")


def test_bind_dataset_sets_the_dataset_for_the_owner_only(engine: Engine) -> None:
    """The owner binds a dataset; another account gets not found and changes nothing (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    assert store.bind_dataset(_OWNER, record.id, "ds-1").dataset_id == "ds-1"
    with pytest.raises(ArtifactNotFoundError):
        store.bind_dataset(_OTHER, record.id, "ds-2")
    assert store.get(_OWNER, record.id).dataset_id == "ds-1"


def test_set_budget_keeps_the_budget_and_the_cap_for_the_owner_only(engine: Engine) -> None:
    """A new artifact has no budget; the owner keeps one, another account changes nothing (SKY-1050)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    assert (record.budget_id, record.budget_cap_cents) == (None, None)
    changed = store.set_budget(_OWNER, record.id, "budget-1", 500)
    assert (changed.budget_id, changed.budget_cap_cents) == ("budget-1", 500)
    with pytest.raises(ArtifactNotFoundError):
        store.set_budget(_OTHER, record.id, "budget-2", 900)
    kept = store.get(_OWNER, record.id)
    assert (kept.budget_id, kept.budget_cap_cents) == ("budget-1", 500)


def test_set_budget_never_lowers_the_kept_cap(engine: Engine) -> None:
    """A slower request that writes an older, lower cap keeps the higher cap (SKY-1050)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    store.set_budget(_OWNER, record.id, "budget-1", 1000)
    assert store.set_budget(_OWNER, record.id, "budget-1", 500).budget_cap_cents == 1000


def test_bindings_are_for_the_owner_only(engine: Engine) -> None:
    """The owner reads the bindings; another account, a missing id and an unstorable id get not found."""
    store = ArtifactStore(engine)
    artifact_id = _artifact(engine)
    assert store.bindings_after_setup(_OWNER, artifact_id) == ArtifactBindingRecord(None, None)
    store.bind_dataset(_OWNER, artifact_id, "ds-1")
    store.set_budget(_OWNER, artifact_id, "budget-1", 500)
    assert store.bindings_after_setup(_OWNER, artifact_id) == ArtifactBindingRecord("ds-1", "budget-1")
    for username, wanted in ((_OTHER, artifact_id), (_OWNER, "missing"), (_OWNER, "bad\x00id")):
        with pytest.raises(ArtifactNotFoundError):
            store.bindings_after_setup(username, wanted)


@pytest.mark.parametrize(("state", "ready"), [(None, True), ("confirmed", True), (SETUP_PENDING, False)])
def test_bindings_wait_for_the_setup_stage(engine: Engine, state: str | None, ready: bool) -> None:
    """Only a pending setup stage refuses the owner; another account never learns that it is pending."""
    store = ArtifactStore(engine)
    artifact_id = _artifact(engine)
    with Session(engine) as session:
        session.execute(update(ArtifactModel).where(ArtifactModel.id == artifact_id).values(setup_state=state))
        session.commit()
    if ready:
        assert store.bindings_after_setup(_OWNER, artifact_id) == ArtifactBindingRecord(None, None)
        store.require_setup_done(_OWNER, artifact_id)
    else:
        for read in (store.bindings_after_setup, store.require_setup_done):
            with pytest.raises(ArtifactSetupPendingError):
                read(_OWNER, artifact_id)
        with pytest.raises(ArtifactSetupPendingError):
            store.storage_get(_OWNER, artifact_id, "k")
    with pytest.raises(ArtifactNotFoundError) as foreign:
        store.bindings_after_setup(_OTHER, artifact_id)
    assert not isinstance(foreign.value, ArtifactSetupPendingError)


def test_mark_label_write_keeps_the_first_time(engine: Engine) -> None:
    """The first data write sets ``first_label_write_at``; a later write keeps it (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    store.mark_label_write(_OWNER, record.id)
    with Session(engine) as session:
        first = session.get(ArtifactModel, record.id).first_label_write_at
    assert first is not None
    store.mark_label_write(_OWNER, record.id)
    with Session(engine) as session:
        assert session.get(ArtifactModel, record.id).first_label_write_at == first


def test_storage_keeps_a_json_value_for_each_artifact_and_user(engine: Engine) -> None:
    """A value set by one user is read back by that user only (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    assert store.storage_get(_OWNER, record.id, "k") == (False, None)
    store.storage_set(_OWNER, record.id, "k", {"done": [1, 2], "note": "שלום"})
    assert store.storage_get(_OWNER, record.id, "k") == (True, {"done": [1, 2], "note": "שלום"})
    with pytest.raises(ArtifactNotFoundError):
        store.storage_get(_OTHER, record.id, "k")
    with Session(engine) as session:
        [row] = session.scalars(select(ArtifactStorageModel)).all()
    # The stored key names the user, so a later share grant gets its own values.
    assert row.key != "k"
    assert row.key.endswith("/k")


def test_storage_set_with_null_deletes_the_key(engine: Engine) -> None:
    """Setting a key to null removes it and gives its bytes back (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    store.storage_set(_OWNER, record.id, "k", [1])
    assert store.storage_set(_OWNER, record.id, "k", None) == 0
    assert store.storage_get(_OWNER, record.id, "k") == (False, None)
    assert _count(engine, ArtifactStorageModel) == 0


def test_storage_refuses_a_value_above_the_key_limit(engine: Engine) -> None:
    """A value above 256 KB gets the key limit error and is not stored (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    with pytest.raises(ArtifactStorageLimitError) as exc:
        store.storage_set(_OWNER, record.id, "k", "x" * MAX_STORAGE_VALUE_BYTES)
    assert exc.value.limit == "key"
    assert _count(engine, ArtifactStorageModel) == 0


def test_storage_refuses_a_write_above_the_artifact_limit(engine: Engine) -> None:
    """The artifact's keys together stay at or below 5 MB; a replace counts the new size only (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    value = "x" * (MAX_STORAGE_VALUE_BYTES - 10)
    keys = MAX_STORAGE_ARTIFACT_BYTES // (MAX_STORAGE_VALUE_BYTES - 8)
    for index in range(keys):
        store.storage_set(_OWNER, record.id, f"k{index}", value)
    # Replacing a key with a value of the same size fits.
    store.storage_set(_OWNER, record.id, "k0", value)
    with pytest.raises(ArtifactStorageLimitError) as exc:
        store.storage_set(_OWNER, record.id, "one-more", value)
    assert exc.value.limit == "artifact"
    assert store.storage_get(_OWNER, record.id, "one-more") == (False, None)


def test_storage_counts_the_key_bytes_in_the_artifact_total(engine: Engine) -> None:
    """The 5 MB total counts each key's UTF-8 bytes, so long keys with small values fill it too (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    # The value 0 is one byte; the key is three characters of three bytes each.
    assert store.storage_set(_OWNER, record.id, "日本語", 0) == 10


def test_storage_refuses_text_that_postgres_cannot_hold(engine: Engine) -> None:
    """A NUL in a key or in a nested value is refused before the write (SKY-1049)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    with pytest.raises(ArtifactTextUnstorableError):
        store.storage_set(_OWNER, record.id, "k", {"a": ["ok", "bad\x00"]})
    with pytest.raises(ArtifactTextUnstorableError):
        store.storage_set(_OWNER, record.id, "k", {"bad\x00": 1})
    assert _count(engine, ArtifactStorageModel) == 0


_SCRIPT = {"kind": "script", "title": "t", "network": False, "max_seconds": 60, "command": "echo hi", "files": {}}
_AGENT = {"kind": "agent", "title": "t", "network": False, "max_seconds": 60, "prompt": "p", "tools": [], "model": "m"}


def _artifact(engine: Engine, username: str = _OWNER, chat: str = "chat-owner") -> str:
    """Create one artifact for a job test.

    Args:
        engine: The engine.
        username: The owner.
        chat: The owner's chat.

    Returns:
        The artifact id.
    """
    return ArtifactStore(engine).create(username, conversation_id=chat, kind="app", title="t", content="x").id


def _notices(engine: Engine) -> list[AgentMessageModel]:
    """Read the job notice messages.

    Args:
        engine: The engine.

    Returns:
        The notice rows.
    """
    with Session(engine) as session:
        rows = session.scalars(select(AgentMessageModel)).all()
        return [row for row in rows if (row.tool_calls or [{}])[0].get("tool") == JOB_NOTICE_TOOL]


def test_job_goes_queued_running_completed_with_one_notice(engine: Engine) -> None:
    """A job moves queued, running, completed, and its end writes one chat notice."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    assert job.status == "queued"
    claimed = jobs.claim()
    assert claimed is not None
    running, token = claimed
    assert running.status == "running"
    assert token.startswith("skyj_")
    assert jobs.claim() is None
    jobs.progress(job.id, "half", 1, 2)
    assert jobs.get(_OWNER, job.id).progress == {"text": "half", "done": 1, "total": 2}
    done = jobs.finish(job.id, "completed", summary="ok", cost_cents=3)
    assert done is not None
    assert (done.status, done.summary, done.cost_cents) == ("completed", "ok", 3)
    jobs.finish(job.id, "failed")
    assert jobs.get(_OWNER, job.id).status == "completed"
    notices = _notices(engine)
    assert len(notices) == 1
    assert (notices[0].role, notices[0].conversation_id) == ("assistant", "chat-owner")
    assert notices[0].tool_calls[0]["payload"]["result"]["status"] == "completed"


def test_a_job_notice_ends_the_chats_question(engine: Engine) -> None:
    """A notice becomes the chat's last message, so the chat no longer waits on a question."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    with Session(engine) as session:
        session.execute(update(AgentConversationModel).values(activity="question"))
        session.commit()
    jobs.claim()
    jobs.finish(job.id, "completed")
    with Session(engine) as session:
        states = {row.id: row.activity for row in session.scalars(select(AgentConversationModel))}
    assert states == {"chat-owner": None, "chat-other": "question"}


def test_job_fails_with_a_reason(engine: Engine) -> None:
    """A failed job keeps its reason."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    jobs.finish(job.id, "failed", reason="exit_code")
    assert (jobs.get(_OWNER, job.id).status, jobs.get(_OWNER, job.id).reason) == ("failed", "exit_code")


def test_stop_ends_the_job_and_a_late_finish_keeps_the_stop(engine: Engine) -> None:
    """A stop ends the job at once; the worker's later finish only adds the cost."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    stopped = jobs.stop(_OWNER, job.id)
    assert (stopped.status, stopped.reason) == ("stopped", "stopped_by_user")
    assert jobs.heartbeat(job.id) == "stopped"
    jobs.finish(job.id, "completed", cost_cents=7)
    after = jobs.get(_OWNER, job.id)
    assert (after.status, after.cost_cents) == ("stopped", 7)
    assert len(_notices(engine)) == 1


def test_stop_of_a_queued_job_never_runs_it(engine: Engine) -> None:
    """A stopped queued job is never claimed."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.stop(_OWNER, job.id)
    assert jobs.claim() is None


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_an_unstorable_artifact_id_finds_no_job(engine: Engine, bad: str) -> None:
    """A NUL or a lone surrogate in the artifact id is not found, and never reaches the driver."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    for call in (lambda: jobs.get(_OWNER, job.id, bad), lambda: jobs.stop(_OWNER, job.id, bad)):
        with pytest.raises(ArtifactJobNotFoundError):
            call()


def test_another_account_cannot_see_or_stop_a_job(engine: Engine) -> None:
    """Every call on another account's job is not found."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    for call in (
        lambda: jobs.get(_OTHER, job.id),
        lambda: jobs.stop(_OTHER, job.id),
        lambda: jobs.output(_OTHER, job.id, 0, 10),
        lambda: jobs.queue_message(_OTHER, job.id, "x"),
    ):
        with pytest.raises(ArtifactJobNotFoundError):
            call()
    with pytest.raises(ArtifactNotFoundError):
        jobs.create(_OTHER, job.artifact_id, _SCRIPT)
    assert jobs.list_jobs(_OTHER) == []


def test_artifact_limit_refuses_the_fourth_active_job(engine: Engine) -> None:
    """An artifact runs at most three active jobs; an ended job frees a place."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    created = [jobs.create(_OWNER, artifact_id, _SCRIPT) for _ in range(MAX_JOBS_PER_ARTIFACT)]
    with pytest.raises(ArtifactJobLimitError) as caught:
        jobs.create(_OWNER, artifact_id, _SCRIPT)
    assert (caught.value.scope, caught.value.limit) == ("artifact", 3)
    jobs.stop(_OWNER, created[0].id)
    jobs.create(_OWNER, artifact_id, _SCRIPT)


def test_user_limit_refuses_the_eleventh_active_job(engine: Engine) -> None:
    """A user runs at most ten active jobs across artifacts."""
    jobs = ArtifactJobStore(engine)
    for _ in range(MAX_JOBS_PER_USER // 2):
        artifact_id = _artifact(engine)
        jobs.create(_OWNER, artifact_id, _SCRIPT)
        jobs.create(_OWNER, artifact_id, _SCRIPT)
    with pytest.raises(ArtifactJobLimitError) as caught:
        jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    assert (caught.value.scope, caught.value.limit) == ("user", 10)
    jobs.create(_OTHER, _artifact(engine, _OTHER, "chat-other"), _SCRIPT)


def test_a_start_on_postgres_takes_the_users_job_lock() -> None:
    """Two starts of one user on two artifacts wait for each other, so both cannot pass the user limit."""
    statements: list[tuple[str, dict[str, str]]] = []

    class FakeSession:
        """A Postgres session that records its statements."""

        def get_bind(self) -> object:
            """Give a Postgres bind."""
            return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

        def execute(self, statement: object, params: dict[str, str]) -> None:
            """Record the statement."""
            statements.append((str(statement), params))

    _lock_user_jobs(FakeSession(), _OWNER)  # type: ignore[arg-type]
    assert statements == [
        ("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))", {"key": f"artifact-jobs:{_OWNER}"})
    ]


def test_a_start_on_sqlite_takes_no_advisory_lock(engine: Engine) -> None:
    """SQLite has no advisory locks; its single writer already serializes the starts."""
    with Session(engine) as session:
        _lock_user_jobs(session, _OWNER)


def test_token_belongs_to_one_running_job_and_expires_with_it(engine: Engine) -> None:
    """The token finds its job only while it runs and only with the right secret."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    claimed = jobs.claim()
    assert claimed is not None
    _, token = claimed
    found = jobs.for_token(token)
    assert found is not None
    assert found.id == job.id
    assert jobs.for_token(token + "x") is None
    assert jobs.for_token(f"skyj_{job.id}.wrong") is None
    assert jobs.for_token("skyl_abc") is None
    jobs.finish(job.id, "completed")
    assert jobs.for_token(token) is None


def test_heartbeat_loss_fails_the_job_as_worker_lost(engine: Engine) -> None:
    """A running job with no heartbeat for five minutes fails as worker_lost, and nothing reruns it."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    assert jobs.sweep_stale(datetime.now(UTC) + timedelta(seconds=JOB_HEARTBEAT_TIMEOUT_SECONDS - 30)) == []
    assert jobs.sweep_stale(datetime.now(UTC) + timedelta(seconds=JOB_HEARTBEAT_TIMEOUT_SECONDS + 30)) == [job.id]
    after = jobs.get(_OWNER, job.id)
    assert (after.status, after.reason) == ("failed", "worker_lost")
    assert jobs.claim() is None
    assert len(_notices(engine)) == 1


def _operation(engine: Engine, operation_id: str, cents: int, state: str = "settled") -> None:
    """Write one usage record on the shared budget.

    Args:
        engine: The engine.
        operation_id: The record id.
        cents: The record's actual spend.
        state: The billing state.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.merge(
            ExecutionOperationModel(
                id=operation_id,
                budget_id="budget-1",
                operation_key=operation_id,
                attempt=0,
                generation=0,
                phase="setup",
                cost_kind="sandbox",
                request_fingerprint="f",
                admission_fingerprint="f",
                price_snapshot={},
                state=state,
                max_units=10 * 10**9,
                max_wallet_units=10 * 10**9,
                actual_units=cents * 10**9,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()


def test_two_jobs_on_one_budget_each_show_only_their_own_cost(engine: Engine) -> None:
    """Each job's cost is the sum of its own usage records, not the budget's spend."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    first = jobs.create(_OWNER, artifact_id, _SCRIPT)
    second = jobs.create(_OWNER, artifact_id, _SCRIPT)
    jobs.claim()
    jobs.claim()
    _operation(engine, "op-a", 3)
    _operation(engine, "op-b", 5)
    jobs.record_operation(first.id, "op-a")
    jobs.record_operation(first.id, "op-a")
    jobs.record_operation(second.id, "op-b")
    assert (jobs.cost(first.id), jobs.cost(second.id)) == (3, 5)
    # The worker passes the budget-wide spend; the job's own records replace it.
    jobs.finish(first.id, "completed", cost_cents=8)
    jobs.finish(second.id, "completed", cost_cents=8)
    assert (jobs.get(_OWNER, first.id).cost_cents, jobs.get(_OWNER, second.id).cost_cents) == (3, 5)


def test_a_stop_then_the_workers_end_writes_the_final_cost_into_the_one_notice(engine: Engine) -> None:
    """The stop's notice shows a cost that can still change; the worker's end writes the final cost into it."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    _operation(engine, "op-a", 2, state="dispatched")
    jobs.record_operation(job.id, "op-a")
    stopped = jobs.stop(_OWNER, job.id)
    assert (stopped.cost_cents, stopped.cost_final) == (2, False)
    [notice] = _notices(engine)
    assert notice.tool_calls[0]["payload"]["result"]["cost_final"] is False
    _operation(engine, "op-a", 6)
    jobs.finish(job.id, "completed")
    after = jobs.get(_OWNER, job.id)
    assert (after.status, after.cost_cents, after.cost_final) == ("stopped", 6, True)
    [notice] = _notices(engine)
    view = notice.tool_calls[0]["payload"]["result"]
    assert (view["status"], view["cost_cents"], view["cost_final"]) == ("stopped", 6, True)


def test_a_lost_job_gets_its_settled_cost_after_the_sweep(engine: Engine) -> None:
    """Usage still open at the sweep keeps the cost open; the next cost pass writes the final cost."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    _operation(engine, "op-a", 1, state="dispatched")
    jobs.record_operation(job.id, "op-a")
    late = datetime.now(UTC) + timedelta(seconds=JOB_HEARTBEAT_TIMEOUT_SECONDS + 30)
    assert jobs.sweep_stale(late) == [job.id]
    assert (jobs.get(_OWNER, job.id).cost_cents, jobs.get(_OWNER, job.id).cost_final) == (1, False)
    assert jobs.settle_costs(late) == []
    _operation(engine, "op-a", 9)
    assert jobs.settle_costs(late) == [job.id]
    after = jobs.get(_OWNER, job.id)
    assert (after.cost_cents, after.cost_final) == (9, True)
    [notice] = _notices(engine)
    assert notice.tool_calls[0]["payload"]["result"]["cost_cents"] == 9
    assert notice.tool_calls[0]["payload"]["result"]["cost_final"] is True
    assert jobs.settle_costs(late) == []


def test_a_stopped_job_whose_worker_died_is_swept_and_its_cost_ends(engine: Engine) -> None:
    """A job stopped while it ran, with no worker end, is swept so its box closes and its cost ends."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    jobs.stop(_OWNER, job.id)
    late = datetime.now(UTC) + timedelta(seconds=JOB_HEARTBEAT_TIMEOUT_SECONDS + 30)
    assert jobs.sweep_stale(late) == [job.id]
    after = jobs.get(_OWNER, job.id)
    assert (after.status, after.reason, after.cost_final) == ("stopped", "stopped_by_user", True)
    assert jobs.sweep_stale(late) == []
    assert len(_notices(engine)) == 1


def test_usage_that_billing_never_settles_counts_as_final_after_an_hour(engine: Engine) -> None:
    """The cards stop asking for a cost that billing does not settle within an hour of the job's end."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.claim()
    _operation(engine, "op-a", 1, state="pending")
    jobs.record_operation(job.id, "op-a")
    jobs.finish(job.id, "completed")
    assert jobs.get(_OWNER, job.id).cost_final is False
    assert jobs.settle_costs(datetime.now(UTC) + timedelta(hours=2)) == [job.id]
    assert jobs.get(_OWNER, job.id).cost_final is True


def test_output_keeps_the_tail_with_absolute_offsets(engine: Engine) -> None:
    """The output keeps its last part, and a reader behind the tail starts at the tail."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.append_output(job.id, "a" * MAX_JOB_OUTPUT_CHARS)
    jobs.append_output(job.id, "bcd")
    text, start, end, total = jobs.output(_OWNER, job.id, 0, 5)
    assert (text, start, end, total) == ("aaaaa", 3, 8, MAX_JOB_OUTPUT_CHARS + 3)
    text, start, end, total = jobs.output(_OWNER, job.id, total - 3, 100)
    assert (text, end) == ("bcd", total)


def test_messages_reach_a_running_agent_job_once(engine: Engine) -> None:
    """A message goes to an active agent job once; a script job refuses it."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    agent = jobs.create(_OWNER, artifact_id, _AGENT)
    script = jobs.create(_OWNER, artifact_id, _SCRIPT)
    jobs.queue_message(_OWNER, agent.id, "hello")
    assert jobs.take_messages(agent.id) == ["hello"]
    assert jobs.take_messages(agent.id) == []
    with pytest.raises(ArtifactJobStateError):
        jobs.queue_message(_OWNER, script.id, "x")
    jobs.stop(_OWNER, agent.id)
    with pytest.raises(ArtifactJobStateError):
        jobs.queue_message(_OWNER, agent.id, "x")


def test_notices_reach_the_agent_once(engine: Engine) -> None:
    """The agent reads each ended job of its chat once, and never a running one."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    ended = jobs.create(_OWNER, artifact_id, _SCRIPT)
    jobs.create(_OWNER, artifact_id, _SCRIPT)
    jobs.stop(_OWNER, ended.id)
    assert [job.id for job in jobs.take_notices(_OWNER, "chat-owner")] == [ended.id]
    assert jobs.take_notices(_OWNER, "chat-owner") == []
    assert jobs.take_notices(_OTHER, "chat-owner") == []


@contextmanager
def _loaded_outputs(rows: list[bool], column: str = "result") -> Iterator[None]:
    """Record, for each job row the store loads, whether it loaded the output too.

    Args:
        rows: The list that gets one entry for each loaded row.
        column: The column to check; the output is in ``result``.

    Yields:
        Nothing; the listener runs until the block ends.
    """

    def on_load(target: ArtifactJobModel, _context: object) -> None:
        """Record one loaded row.

        Args:
            target: The loaded row.
            _context: The query context.
        """
        rows.append(column in target.__dict__)

    event.listen(ArtifactJobModel, "load", on_load)
    try:
        yield
    finally:
        event.remove(ArtifactJobModel, "load", on_load)


def test_job_lists_and_notices_read_no_output(engine: Engine) -> None:
    """A list, a read and a notice pass load no output, and a delivered notice loads no row."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    job = jobs.create(_OWNER, artifact_id, _SCRIPT)
    assert jobs.claim() is not None
    jobs.append_output(job.id, "x" * 1000)
    jobs.progress(job.id, "half", 1, 2)
    jobs.finish(job.id, "completed", summary="ok")
    assert [record.id for record in jobs.take_notices(_OWNER, "chat-owner")] == [job.id]
    rows: list[bool] = []
    with _loaded_outputs(rows):
        listed = jobs.list_jobs(_OWNER, artifact_id)
        read = jobs.get(_OWNER, job.id)
        assert jobs.take_notices(_OWNER, "chat-owner") == []
    assert rows == [False, False]
    assert (listed[0].progress, listed[0].summary) == ({"text": "half", "done": 1, "total": 2}, "ok")
    assert (read.progress, read.summary) == ({"text": "half", "done": 1, "total": 2}, "ok")


def test_app_build_rows_are_not_background_jobs(engine: Engine) -> None:
    """An app build shares the job table (SKY-1055), but no job list, read or stop sees it."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    job = jobs.create(_OWNER, artifact_id, _SCRIPT)
    build = save_runtime_job(
        engine,
        artifact_id=artifact_id,
        username=_OWNER,
        request={"runtime": "build", "version": 1},
        status="build_failed",
    )
    assert [record.id for record in jobs.list_jobs(_OWNER)] == [job.id]
    assert [record.id for record in jobs.list_jobs(_OWNER, artifact_id)] == [job.id]
    with pytest.raises(ArtifactJobNotFoundError):
        jobs.get(_OWNER, build)
    with pytest.raises(ArtifactJobNotFoundError):
        jobs.stop(_OWNER, build)


def test_job_lists_and_notices_read_no_files(engine: Engine) -> None:
    """A list, a read and a notice pass load no request, which can hold 1 MB of files."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    job = jobs.create(_OWNER, artifact_id, {**_SCRIPT, "network": True, "files": {"a.sh": "x" * 1000}})
    assert jobs.claim() is not None
    jobs.finish(job.id, "completed", summary="ok")
    rows: list[bool] = []
    with _loaded_outputs(rows, "request"):
        listed = jobs.list_jobs(_OWNER, artifact_id)
        read = jobs.get(_OWNER, job.id)
        taken = jobs.take_notices(_OWNER, "chat-owner")
    assert rows == [False, False, False]
    for record in (*listed, read, *taken):
        assert (record.kind, record.title, record.network, record.max_seconds) == ("script", "t", True, 60)


def test_job_calls_of_a_running_job_read_no_files(engine: Engine) -> None:
    """The token check, the heartbeat, output, progress and messages never read the request's files."""
    jobs = ArtifactJobStore(engine)
    job = jobs.create(_OWNER, _artifact(engine), {**_AGENT, "tools": ["read_file"]})
    claimed = jobs.claim()
    assert claimed is not None
    statements: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        """Keep one statement.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL.
            *_args: The parameters, the context and the many flag.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        record = jobs.for_token(claimed[1])
        jobs.heartbeat(job.id)
        jobs.append_output(job.id, "x")
        jobs.progress(job.id, "half")
        jobs.queue_message(_OWNER, job.id, "hi")
        jobs.take_messages(job.id)
        jobs.output(_OWNER, job.id, 0, 10)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    # A whole-column read names the column alone; a key read passes it to a JSON function.
    assert [s for s in statements if re.search(r"artifact_jobs\.request(?!, \?)", s)] == []
    assert record is not None
    assert (record.kind, record.title, record.network, record.max_seconds) == ("agent", "t", False, 60)


def test_deleting_the_artifact_deletes_its_jobs(engine: Engine) -> None:
    """A deleted artifact takes its job rows, so the worker's heartbeat sees no job."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    job = jobs.create(_OWNER, artifact_id, _SCRIPT)
    jobs.claim()
    ArtifactStore(engine).delete(_OWNER, artifact_id)
    assert jobs.heartbeat(job.id) is None
    assert jobs.finish(job.id, "completed") is None
    assert _count(engine, ArtifactJobModel) == 0


def test_the_chat_filter_lists_only_that_chats_jobs_and_keeps_ended_ones(engine: Engine) -> None:
    """The chat filter lists the owner's jobs of one chat, newest first, with ended jobs kept (SKY-1069)."""
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner-2", username=_OWNER, title="t"))
        session.commit()
    jobs = ArtifactJobStore(engine)
    first = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.stop(_OWNER, first.id)
    second = jobs.create(_OWNER, _artifact(engine), _SCRIPT)
    jobs.create(_OWNER, _artifact(engine, chat="chat-owner-2"), _SCRIPT)
    with Session(engine) as session:
        session.get(ArtifactJobModel, first.id).created_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    listed = jobs.list_jobs(_OWNER, conversation_id="chat-owner")
    assert [(job.id, job.status) for job in listed] == [(second.id, "queued"), (first.id, "stopped")]
    assert jobs.list_jobs(_OTHER, conversation_id="chat-owner") == []
    assert jobs.list_jobs(_OWNER, conversation_id="chat-other") == []


def test_a_job_that_another_chat_starts_reports_to_that_chat(engine: Engine) -> None:
    """A job started from another chat lists and notices there; after that chat's delete, in the artifact's chat.

    A notice that the deleted chat already got never reaches the artifact's chat.
    """
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner-2", username=_OWNER, title="t"))
        session.commit()
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    with pytest.raises(ArtifactChatNotFoundError):
        jobs.create(_OWNER, artifact_id, _SCRIPT, "chat-other")
    with pytest.raises(ArtifactChatNotFoundError):
        jobs.create(_OWNER, artifact_id, _SCRIPT, "bad\x00id")
    started = jobs.create(_OWNER, artifact_id, _SCRIPT, "chat-owner-2")
    assert [job.id for job in jobs.list_jobs(_OWNER, conversation_id="chat-owner-2")] == [started.id]
    assert jobs.list_jobs(_OWNER, conversation_id="chat-owner") == []
    jobs.stop(_OWNER, started.id)
    assert [notice.conversation_id for notice in _notices(engine)] == ["chat-owner-2"]
    assert jobs.take_notices(_OWNER, "chat-owner") == []
    assert [job.id for job in jobs.take_notices(_OWNER, "chat-owner-2")] == [started.id]

    unread = jobs.create(_OWNER, artifact_id, _SCRIPT, "chat-owner-2")
    jobs.stop(_OWNER, unread.id)
    moved = jobs.create(_OWNER, artifact_id, _SCRIPT, "chat-owner-2")
    with Session(engine) as session:
        release_conversation_artifacts(session, ["chat-owner-2"])
        session.delete(session.get(AgentConversationModel, "chat-owner-2"))
        session.commit()
    assert {job.id for job in jobs.list_jobs(_OWNER, conversation_id="chat-owner")} == {
        moved.id,
        started.id,
        unread.id,
    }
    jobs.stop(_OWNER, moved.id)
    assert [job.id for job in jobs.take_notices(_OWNER, "chat-owner")] == [moved.id]


def test_a_frame_job_of_an_artifact_with_no_chat_writes_no_notice(engine: Engine) -> None:
    """A frame start after the artifact's chat is deleted ends with no notice, and only its artifact lists it."""
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    started = jobs.create(_OWNER, artifact_id, _SCRIPT)
    with Session(engine) as session:
        release_conversation_artifacts(session, ["chat-owner"])
        session.delete(session.get(AgentConversationModel, "chat-owner"))
        session.commit()
    jobs.stop(_OWNER, started.id)
    assert _notices(engine) == []
    assert jobs.take_notices(_OWNER, "chat-owner") == []
    assert jobs.list_jobs(_OWNER, conversation_id="chat-owner") == []
    assert [(job.id, job.status) for job in jobs.list_jobs(_OWNER, artifact_id)] == [(started.id, "stopped")]


def test_a_start_from_another_chat_holds_off_its_delete(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A start reads the chat it names with a key-share lock, so a chat delete cannot remove it mid-start.

    SQLite drops row locks, so the test checks the lock that the read asks for; a
    Postgres run showed that the delete waits and the start then succeeds.
    """
    locks: list[object] = []
    get = Session.get

    def recording_get(self: Session, entity: Any, ident: Any, **kwargs: Any) -> Any:
        """Record the lock of each chat read.

        Args:
            self: The session.
            entity: The model.
            ident: The primary key.
            **kwargs: The read options.

        Returns:
            The row.
        """
        if entity is AgentConversationModel:
            locks.append(kwargs.get("with_for_update"))
        return get(self, entity, ident, **kwargs)

    artifact = _artifact(engine)
    monkeypatch.setattr(Session, "get", recording_get)
    ArtifactJobStore(engine).create(_OWNER, artifact, _SCRIPT, "chat-owner")
    assert locks == [{"read": True, "key_share": True}]


def test_a_chat_delete_locks_the_jobs_that_report_to_the_chat(engine: Engine) -> None:
    """A chat delete locks its own jobs and its artifacts' frame jobs, and no job of another chat.

    The lock query loads exactly the rows it locks, so the loaded ids are the locked set.
    """
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner-2", username=_OWNER, title="t"))
        session.commit()
    jobs = ArtifactJobStore(engine)
    artifact_id = _artifact(engine)
    frame = jobs.create(_OWNER, artifact_id, _SCRIPT)
    started = jobs.create(_OWNER, _artifact(engine, chat="chat-owner-2"), _SCRIPT, "chat-owner")
    jobs.create(_OWNER, artifact_id, _SCRIPT, "chat-owner-2")
    jobs.create(_OWNER, _artifact(engine, chat="chat-owner-2"), _SCRIPT)
    loaded: list[str] = []

    def on_load(target: ArtifactJobModel, _context: object) -> None:
        """Record one loaded job.

        Args:
            target: The loaded row.
            _context: The query context.
        """
        loaded.append(target.id)

    event.listen(ArtifactJobModel, "load", on_load)
    try:
        with Session(engine) as session:
            release_conversation_artifacts(session, ["chat-owner"])
            session.rollback()
    finally:
        event.remove(ArtifactJobModel, "load", on_load)
    assert sorted(loaded) == sorted([frame.id, started.id])


def test_an_artifact_delete_locks_its_jobs_in_id_order(engine: Engine) -> None:
    """An artifact delete locks its job rows in id order before the bulk delete, like a chat delete."""
    artifact_id = _artifact(engine)
    ArtifactJobStore(engine).create(_OWNER, artifact_id, _SCRIPT)
    statements: list[str] = []

    def on_execute(state: Any) -> None:
        """Record each ORM statement as Postgres would run it.

        Args:
            state: The execute state.
        """
        statements.append(str(state.statement.compile(dialect=postgresql.dialect())))

    with Session(engine) as session:
        event.listen(session, "do_orm_execute", on_execute)
        delete_artifact_rows(session, [artifact_id])
        session.rollback()
    assert statements[0].endswith("ORDER BY artifact_jobs.id FOR UPDATE")


def _chat_run(engine: Engine, run_id: str, username: str, chat: str, *, minutes_ago: int = 0) -> None:
    """Write one optimization run row that a chat started.

    Args:
        engine: The engine.
        run_id: The run id.
        username: The run owner.
        chat: The chat that started the run.
        minutes_ago: How long ago the run started.
    """
    with Session(engine) as session:
        session.add(
            JobModel(
                optimization_id=run_id,
                status="running",
                username=username,
                conversation_id=chat,
                message="step 2",
                payload_overview={"name": f"run {run_id}"},
                created_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            )
        )
        session.commit()


def test_chat_runs_list_only_the_owners_runs_of_that_chat(engine: Engine) -> None:
    """The runs of a chat come newest first; another user's chat or run is not listed (SKY-1069)."""
    _chat_run(engine, "run-old", _OWNER, "chat-owner", minutes_ago=5)
    _chat_run(engine, "run-new", _OWNER, "chat-owner")
    _chat_run(engine, "run-other", _OTHER, "chat-other")
    # A run of the owner's chat that now belongs to another user, as after a transfer.
    _chat_run(engine, "run-moved", _OTHER, "chat-owner")
    jobs = ArtifactJobStore(engine)
    runs = jobs.list_chat_runs(_OWNER, "chat-owner")
    assert [(run.id, run.name, run.status, run.message) for run in runs] == [
        ("run-new", "run run-new", "running", "step 2"),
        ("run-old", "run run-old", "running", "step 2"),
    ]
    assert jobs.list_chat_runs(_OWNER, "chat-other") == []
    assert jobs.list_chat_runs(_OTHER, "chat-owner") == []


def _receiver(engine: Engine) -> None:
    """Add the other account as a Skynet user, so a share to its email reaches it.

    Args:
        engine: The engine.
    """
    with Session(engine) as session:
        session.add(UserModel(email=_OTHER, name="o", password_hash="x"))
        session.commit()


def test_library_save_adds_a_version_and_outlives_the_artifact(engine: Engine) -> None:
    """A second save adds a version to the same entry, and the entry stays after the artifact goes."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    artifact = artifacts.create(_OWNER, conversation_id="chat-owner", kind="react", title="Labeler", content="v1")
    first = library.save(_OWNER, artifact.id, columns=["text"], title="Mine")
    artifacts.rewrite(_OWNER, artifact.id, content="v2")
    second = library.save(_OWNER, artifact.id, columns=["text", "label"])
    assert (first.id, first.latest_version, first.title) == (second.id, 1, "Mine")
    assert (second.latest_version, second.columns) == (2, ["text", "label"])
    artifacts.delete(_OWNER, artifact.id)
    record, content = library.get(_OWNER, second.id)
    assert (record.latest_version, content) == (2, "v2")
    with pytest.raises(ArtifactNotFoundError):
        library.get(_OTHER, second.id)


def test_library_save_with_a_name_renames_the_existing_entry(engine: Engine) -> None:
    """A later save with a name renames the entry; a save without one keeps the name."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    artifact = artifacts.create(_OWNER, conversation_id="chat-owner", kind="react", title="Labeler", content="v1")
    first = library.save(_OWNER, artifact.id, columns=[])
    renamed = library.save(_OWNER, artifact.id, columns=[], title="Renamed")
    kept = library.save(_OWNER, artifact.id, columns=[])
    named = library.save(_OWNER, artifact.id, columns=[], title="Named", entry_id=first.id)
    assert (first.title, renamed.id, renamed.title, kept.title) == ("Labeler", first.id, "Renamed", "Renamed")
    assert (named.id, named.title, named.latest_version) == (first.id, "Named", 4)


def test_library_list_reads_every_manifest_in_one_query_without_the_code(engine: Engine) -> None:
    """The list keeps the order, roles and authors, and an entry with no version stays in it."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    own = artifacts.create(_OWNER, conversation_id="chat-owner", kind="react", title="Own", content="v1")
    foreign = artifacts.create(_OTHER, conversation_id="chat-other", kind="react", title="Foreign", content="v1")
    library.save(_OWNER, own.id, columns=["old"])
    saved = library.save(_OWNER, own.id, columns=["text"])
    shared = library.save(_OTHER, foreign.id, columns=["label"])
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            ArtifactLibraryShareGrantModel(
                entry_id=shared.id, grantee_username=_OWNER, role="viewer", created_by=_OTHER
            )
        )
        session.add(
            ArtifactLibraryEntryModel(
                id="empty", username=_OWNER, kind="html", title="Empty", updated_at=now + timedelta(hours=1)
            )
        )
        for entry_id, minutes in ((saved.id, 2), (shared.id, 1)):
            session.execute(
                update(ArtifactLibraryEntryModel)
                .where(ArtifactLibraryEntryModel.id == entry_id)
                .values(updated_at=now + timedelta(minutes=minutes))
            )
        session.commit()
    statements: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Record one statement.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_rest: The parameters and the context.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    entries = library.list_entries(_OWNER)
    event.remove(engine, "before_cursor_execute", on_execute)
    assert [(entry.id, entry.latest_version, entry.columns, entry.role, entry.shared_by) for entry in entries] == [
        ("empty", 0, [], "owner", None),
        (saved.id, 2, ["text"], "owner", None),
        (shared.id, 1, ["label"], "viewer", _OTHER),
    ]
    assert [entry.author for entry in entries] == [None, saved.author, shared.author]
    assert len(statements) == 2
    assert not any("artifact_library_versions.content" in statement for statement in statements)


def test_library_writes_and_the_entry_read_leave_the_stored_code_in_the_database(engine: Engine) -> None:
    """A save, a same-message save, a rename, an accept and an entry read give the stored record, not its code."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(
        _OWNER, conversation_id="chat-owner", kind="html", title="t", content="v1", message_id="turn-1"
    )
    statements: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Record one statement.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_rest: The parameters and the context.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        library.save(_OWNER, page.id, columns=["old"], title="Mine")
        artifacts.rewrite(_OWNER, page.id, content="v2", message_id="turn-1")
        saved = library.save(_OWNER, page.id, columns=["text"])
        read = library.entry(_OWNER, saved.id)
        renamed = library.rename(_OWNER, saved.id, "New")
        share = library.share(_OWNER, page.id, email=_OTHER, columns=["label"])
        accepted = library.accept(_OTHER, share.id)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    reads = [statement for statement in statements if statement.startswith("SELECT")]
    assert not any("artifact_library_versions.content" in statement for statement in reads)
    for record in (saved, read, renamed):
        assert (record.latest_version, record.columns, record.author, record.role) == (1, ["text"], _OWNER, "owner")
    assert (saved.id, saved.title, renamed.title) == (read.id, "Mine", "New")
    assert library.get(_OWNER, saved.id) == (renamed, "v2")
    stored, content = library.get(_OTHER, accepted.id)
    assert (accepted.latest_version, accepted.columns, accepted.shared_by) == (1, ["label"], _OWNER)
    assert (stored.latest_version, stored.columns, stored.shared_by, content) == (1, ["label"], _OWNER, "v2")
    with pytest.raises(ArtifactNotFoundError):
        library.entry(_OTHER, saved.id)


def test_library_open_starts_with_empty_storage_and_no_budget(engine: Engine) -> None:
    """An open makes a new artifact with the entry's code, no storage, no budget and no setup stage."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    source = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="<p>")
    artifacts.storage_set(_OWNER, source.id, "k", 1)
    entry = library.save(_OWNER, source.id, columns=[])
    opened, _ = library.open(_OWNER, entry.id, conversation_id="chat-owner", dataset_id=None)
    assert opened.id != source.id
    assert (opened.content, opened.budget_id, opened.budget_cap_cents) == ("<p>", None, None)
    assert artifacts.storage_get(_OWNER, opened.id, "k") == (False, None)
    assert library.setup(_OWNER, opened.id).state is None


def test_library_holds_at_most_the_limit(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new entry above the limit raises; a new version of an existing entry still saves."""
    monkeypatch.setattr("core.storage.artifacts.MAX_LIBRARY_ENTRIES", 1)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    one = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="a")
    two = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="b")
    entry = library.save(_OWNER, one.id, columns=[])
    with pytest.raises(ArtifactLibraryFullError):
        library.save(_OWNER, two.id, columns=[])
    assert library.save(_OWNER, one.id, columns=[]).latest_version == 2
    assert library.save(_OWNER, two.id, columns=[], entry_id=entry.id).latest_version == 3
    assert MAX_LIBRARY_ENTRIES == 200


def test_save_to_a_named_entry_refuses_another_kind(engine: Engine) -> None:
    """A version of another kind is not found for the entry; a version of its own kind saves."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    app = artifacts.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    notes = artifacts.create(_OWNER, conversation_id="chat-owner", kind="markdown", title="t", content="# x")
    other_app = artifacts.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{2}")
    entry = library.save(_OWNER, app.id, columns=[])
    with pytest.raises(ArtifactNotFoundError):
        library.save(_OWNER, notes.id, columns=[], entry_id=entry.id)
    record, content = library.get(_OWNER, entry.id)
    assert (record.latest_version, content) == (1, "{}")
    saved = library.save(_OWNER, other_app.id, columns=[], entry_id=entry.id)
    assert (saved.id, saved.kind, saved.latest_version) == (entry.id, "app", 2)
    assert library.get(_OWNER, entry.id)[1] == "{2}"


def test_a_library_add_and_a_share_take_the_users_lock_before_they_count(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two adds or two shares at once wait for each other, so both cannot pass a limit."""
    order: list[str] = []
    monkeypatch.setattr(artifacts_module, "_lock_user_library", lambda _session, user: order.append(f"lock {user}"))

    @event.listens_for(engine, "before_cursor_execute")
    def _count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        """Record each count of entries or shares."""
        if statement.lstrip().upper().startswith("SELECT COUNT"):
            order.append("count")

    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    library.save(_OWNER, page.id, columns=[])
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    event.remove(engine, "before_cursor_execute", _count)
    assert order == [f"lock {_OWNER}", "count", f"lock {_OWNER}", "count"]

    statements: list[tuple[str, dict[str, str]]] = []

    class FakeSession:
        """A Postgres session that records its statements."""

        def get_bind(self) -> object:
            """Give a Postgres bind."""
            return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()

        def execute(self, statement: object, params: dict[str, str]) -> None:
            """Record the statement."""
            statements.append((str(statement), params))

    _lock_user_library(FakeSession(), _OWNER)  # type: ignore[arg-type]
    assert statements == [
        ("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))", {"key": f"artifact-library:{_OWNER}"})
    ]


def test_share_copies_one_version_and_accept_makes_an_entry(engine: Engine) -> None:
    """A share copies the code at one version; the accept makes an entry with no chat and a setup stage."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    artifact = artifacts.create(_OWNER, conversation_id="chat-owner", kind="app", title="Labeler", content="v1")
    library.share(_OWNER, artifact.id, email=" Other@Example.test ", columns=["text"])
    artifacts.rewrite(_OWNER, artifact.id, content="v2")
    [notice] = library.received(_OTHER)
    assert (notice.created_by, notice.title, notice.version_number, notice.update) == (_OWNER, "Labeler", 1, False)
    entry = library.accept(_OTHER, notice.id)
    assert (entry.shared_by, entry.columns) == (_OWNER, ["text"])
    assert library.get(_OTHER, entry.id)[1] == "v1"
    assert library.received(_OTHER) == []
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(AgentConversationModel)) == 2
    opened, _ = library.open(_OTHER, entry.id, conversation_id="chat-other", dataset_id=None)
    assert library.setup(_OTHER, opened.id).state == "pending"


def test_accept_takes_the_users_lock_before_it_looks_for_the_entry(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two accepts of two shares of one UI wait for each other, so both cannot add an entry."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    artifact = artifacts.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="v1")
    library.share(_OWNER, artifact.id, email=_OTHER, columns=[])
    [notice] = library.received(_OTHER)
    order: list[str] = []
    monkeypatch.setattr(artifacts_module, "_lock_user_library", lambda _session, user: order.append(f"lock {user}"))

    @event.listens_for(engine, "before_cursor_execute")
    def _lookup(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        """Record each look for the entry that an accept updates."""
        if "artifact_library_entries.shared_by =" in statement:
            order.append("lookup")

    library.accept(_OTHER, notice.id)
    event.remove(engine, "before_cursor_execute", _lookup)
    assert order[:2] == [f"lock {_OTHER}", "lookup"]


def test_a_later_share_offers_an_update_that_adds_a_version(engine: Engine) -> None:
    """A second share of the same UI is an update; its accept adds a version to the same entry."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    artifact = artifacts.create(_OWNER, conversation_id="chat-owner", kind="react", title="t", content="v1")
    library.share(_OWNER, artifact.id, email=_OTHER, columns=[])
    entry = library.accept(_OTHER, library.received(_OTHER)[0].id)
    artifacts.rewrite(_OWNER, artifact.id, content="v2")
    library.share(_OWNER, artifact.id, email=_OTHER, columns=[])
    [notice] = library.received(_OTHER)
    assert notice.update is True
    updated = library.accept(_OTHER, notice.id)
    assert (updated.id, updated.latest_version) == (entry.id, 2)
    assert library.get(_OTHER, entry.id)[1] == "v2"


def test_share_refuses_a_kind_that_is_not_a_ui_and_a_foreign_artifact(engine: Engine) -> None:
    """Only the four UI kinds can be shared, and only by their owner."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    code = artifacts.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="x")
    with pytest.raises(ArtifactNotShareableError):
        library.share(_OWNER, code.id, email=_OTHER, columns=[])
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    with pytest.raises(ArtifactNotFoundError):
        library.share(_OTHER, page.id, email=_OWNER, columns=[])


def test_share_rate_limit_and_unknown_email(engine: Engine) -> None:
    """An unknown email stores a share that reaches nobody; the 21st share in an hour raises."""
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    for index in range(MAX_SHARES_PER_HOUR):
        library.share(_OWNER, page.id, email=f"nobody{index}@example.test", columns=[])
    with Session(engine) as session:
        oldest = session.scalars(select(ArtifactShareModel).order_by(ArtifactShareModel.created_at)).first()
        oldest.created_at = datetime.now(UTC) - timedelta(minutes=40)
        session.commit()
    with pytest.raises(ArtifactShareRateError) as refused:
        library.share(_OWNER, page.id, email=_OTHER, columns=[])
    # The wait ends when the oldest share in the hour leaves it, in about 20 minutes.
    assert 1190 <= refused.value.retry_after <= 1200
    assert library.received(_OTHER) == []
    assert len(library.sent(_OWNER, page.id)) == MAX_SHARES_PER_HOUR


def test_stop_and_decline_end_a_pending_share(engine: Engine) -> None:
    """The owner stops a pending share, the receiver declines one, and neither works twice."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    first, second = library.received(_OTHER)
    with pytest.raises(ArtifactNotFoundError):
        library.stop(_OTHER, first.id)
    assert library.stop(_OWNER, first.id).status == "stopped"
    library.decline(_OTHER, second.id)
    assert library.received(_OTHER) == []
    with pytest.raises(ArtifactNotFoundError):
        library.accept(_OTHER, first.id)
    assert library.stop(_OWNER, second.id).status == "stopped"
    with pytest.raises(ArtifactNotFoundError):
        library.stop(_OWNER, second.id)


def test_share_lists_do_not_load_the_code_and_accept_still_copies_it(engine: Engine) -> None:
    """The sent and received lists leave the code in the database; an accept reads it."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="code")
    share = library.share(_OWNER, page.id, email=_OTHER, columns=["text"])
    loaded: list[bool] = []

    def on_load(target: ArtifactShareModel, _context: object) -> None:
        """Record whether one loaded share holds its code.

        Args:
            target: The loaded row.
            _context: The query context.
        """
        loaded.append("content" in target.__dict__)

    event.listen(ArtifactShareModel, "load", on_load)
    try:
        [sent] = library.sent(_OWNER, page.id)
        [received] = library.received(_OTHER)
    finally:
        event.remove(ArtifactShareModel, "load", on_load)
    assert loaded == [False, False]
    assert (sent.id, sent.columns, received.id, received.columns) == (share.id, ["text"], share.id, ["text"])
    entry = library.accept(_OTHER, share.id)
    assert library.get(_OTHER, entry.id)[1] == "code"


def test_the_received_list_marks_each_update_in_one_query(engine: Engine) -> None:
    """Only the receiver's own entry from the same owner and artifact marks a share as an update."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    pages = [
        artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title=name, content="v1")
        for name in ("mine", "own save", "new")
    ]
    for page in pages:
        library.share(_OWNER, page.id, email=_OTHER, columns=[])
    entries = (
        # Two entries match the first share, which must stay one row.
        ("mine-1", _OTHER, _OWNER, pages[0].id),
        ("mine-2", _OTHER, _OWNER, pages[0].id),
        ("not-shared", _OTHER, None, pages[1].id),
        ("other-sharer", _OTHER, "third@example.test", pages[1].id),
        ("other-receiver", "third@example.test", _OWNER, pages[2].id),
    )
    with Session(engine) as session:
        for entry_id, username, shared_by, source in entries:
            session.add(
                ArtifactLibraryEntryModel(
                    id=entry_id,
                    username=username,
                    shared_by=shared_by,
                    source_artifact_id=source,
                    kind="html",
                    title="t",
                )
            )
        session.commit()
    statements: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Record one statement.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_rest: The parameters and the context.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        received = library.received(_OTHER)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    assert [(share.title, share.update) for share in received] == [("mine", True), ("own save", False), ("new", False)]
    assert len(statements) == 1


def test_a_share_a_stop_and_a_decline_do_not_read_the_shared_code(engine: Engine) -> None:
    """The owner's answers hold the stored share, and only an accept reads its code."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="code")
    statements: list[str] = []

    def on_execute(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        """Record one statement.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The SQL text.
            *_rest: The parameters and the context.
        """
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        first = library.share(_OWNER, page.id, email=_OTHER, columns=["text"])
        [listed] = library.sent(_OWNER, page.id)
        stopped = library.stop(_OWNER, first.id)
        second = library.share(_OWNER, page.id, email=_OTHER, columns=[])
        library.decline(_OTHER, second.id)
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    reads = [statement for statement in statements if statement.startswith("SELECT")]
    assert not any("artifact_shares.content" in statement for statement in reads)
    assert (first.id, first.columns, first.status, first.responded_at) == (listed.id, ["text"], "pending", None)
    assert (stopped.id, stopped.columns, stopped.status) == (first.id, ["text"], "stopped")
    assert stopped.responded_at is not None
    with Session(engine) as session:
        assert session.scalars(select(ArtifactShareModel.content)).all() == ["code", "code"]


def test_the_owner_sees_a_decline_as_an_unknown_email(engine: Engine) -> None:
    """A declined share and a share to an unknown email both show as pending to the owner."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    library.share(_OWNER, page.id, email="nobody@example.test", columns=[])
    library.decline(_OTHER, library.received(_OTHER)[0].id)
    declined, unknown = (
        {key: value for key, value in vars(share).items() if key not in ("id", "recipient_email", "created_at")}
        for share in library.sent(_OWNER, page.id)
    )
    assert declined == unknown
    assert (declined["status"], declined["responded_at"]) == ("pending", None)


def test_a_save_of_shared_code_keeps_its_sharer(engine: Engine) -> None:
    """Shared code saves and shares only after its setup, and every entry it reaches opens with the setup stage."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="html", title="t", content="x")
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    shared = library.accept(_OTHER, library.received(_OTHER)[0].id)
    opened, _ = library.open(_OTHER, shared.id, conversation_id="chat-other", dataset_id=None)
    with pytest.raises(ArtifactSetupPendingError):
        library.save(_OTHER, opened.id, columns=[])
    with pytest.raises(ArtifactSetupPendingError):
        library.share(_OTHER, opened.id, email=_OWNER, columns=[])
    library.confirm_setup(_OTHER, opened.id, network=False)
    assert library.share(_OTHER, opened.id, email=_OWNER, columns=[]).status == "pending"
    own = artifacts.create(_OTHER, conversation_id="chat-other", kind="html", title="mine", content="y")
    own_entry = library.save(_OTHER, own.id, columns=[])
    assert own_entry.shared_by is None
    assert library.save(_OTHER, opened.id, columns=[], entry_id=own_entry.id).shared_by == _OWNER
    reopened, _ = library.open(_OTHER, own_entry.id, conversation_id="chat-other", dataset_id=None)
    assert library.setup(_OTHER, reopened.id).state == "pending"
    library.delete(_OTHER, shared.id)
    library.delete(_OTHER, own_entry.id)
    with pytest.raises(ArtifactNotFoundError):
        library.save(_OTHER, opened.id, columns=[])


def test_a_pending_setup_starts_no_job_and_the_network_stays_off(engine: Engine) -> None:
    """A shared UI starts no job before its setup, and its jobs get the network only when the receiver allows it."""
    _receiver(engine)
    artifacts = ArtifactStore(engine)
    library = ArtifactLibraryStore(engine)
    jobs = ArtifactJobStore(engine)
    page = artifacts.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="x")
    library.share(_OWNER, page.id, email=_OTHER, columns=[])
    entry = library.accept(_OTHER, library.received(_OTHER)[0].id)
    opened, _ = library.open(_OTHER, entry.id, conversation_id="chat-other", dataset_id=None)
    with pytest.raises(ArtifactSetupPendingError):
        jobs.create(_OTHER, opened.id, {**_SCRIPT, "network": True})
    confirmed = library.confirm_setup(_OTHER, opened.id, network=False)
    assert (confirmed.state, confirmed.network_enabled) == ("confirmed", False)
    assert jobs.create(_OTHER, opened.id, {**_SCRIPT, "network": True}).network is False
    library.confirm_setup(_OTHER, opened.id, network=True)
    assert jobs.create(_OTHER, opened.id, {**_SCRIPT, "network": True}).network is True


def test_runtime_rows_find_the_newest_row_of_a_version(engine: Engine) -> None:
    """A runtime row is found by its kind and version, and a change keeps its id (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    build = {"runtime": "build", "version": 1}
    first = save_runtime_job(engine, artifact_id=record.id, username=_OWNER, request=build, status="building")
    assert find_runtime_job(engine, record.id, "build", 2) is None
    assert find_runtime_job(engine, record.id, "server", 1) is None
    changed = save_runtime_job(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        request=build,
        status="build_failed",
        job_id=first,
        result={"log_tail": "boom"},
        error_code="artifacts.runtime.build_failed",
    )
    assert changed == first
    row = find_runtime_job(engine, record.id, "build", 1)
    assert row is not None
    assert (row.id, row.status, row.result, row.error_code) == (
        first,
        "build_failed",
        {"log_tail": "boom"},
        "artifacts.runtime.build_failed",
    )
    assert row.updated_at.tzinfo is not None


def test_a_second_claim_of_a_fresh_build_gets_none(engine: Engine) -> None:
    """The first opener builds; a second opener of the same version gets None and adds no row (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    fresh = datetime.now(UTC) - timedelta(hours=1)
    first = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
    )
    assert first is not None
    assert (
        claim_runtime_build(
            engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
        )
        is None
    )
    assert _count(engine, ArtifactJobModel) == 1
    other = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=2, fresh_after=fresh, retry_codes={_RETRY}
    )
    assert other not in (None, first)
    save_runtime_job(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        request={"runtime": "build", "version": 1},
        status="built",
        job_id=first,
    )
    assert (
        claim_runtime_build(
            engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
        )
        is None
    )
    assert _count(engine, ArtifactJobModel) == 2


@pytest.mark.parametrize(("code", "builds"), [(_RETRY, True), ("artifacts.runtime.build_failed", False)])
def test_only_a_transient_failure_lets_the_next_claim_build(engine: Engine, code: str, builds: bool) -> None:
    """A transient failure builds again; a kept failure, as a built row, refuses a late opener (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    fresh = datetime.now(UTC) - timedelta(hours=1)
    first = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
    )
    save_runtime_job(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        request={"runtime": "build", "version": 1},
        status="build_failed",
        job_id=first,
        error_code=code,
    )
    again = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
    )
    assert (again is not None) == builds


def test_a_legacy_failed_build_without_network_stays_kept(engine: Engine) -> None:
    """A kept failure from before SKY-1057 has no network key and refuses a network claim (SKY-1057)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    fresh = datetime.now(UTC) - timedelta(hours=1)
    save_runtime_job(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        request={"runtime": "build", "version": 1},
        status="build_failed",
        error_code="artifacts.runtime.build_failed",
    )
    again = claim_runtime_build(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        version=1,
        fresh_after=fresh,
        retry_codes={_RETRY},
        network=True,
    )
    assert again is None
    assert _count(engine, ArtifactJobModel) == 1


def test_a_change_survives_a_delete_after_any_read(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row that the artifact's delete removes during the change raises no error (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    build = {"runtime": "build", "version": 1}
    job = save_runtime_job(engine, artifact_id=record.id, username=_OWNER, request=build, status="building")
    dropped: list[int] = []

    def drop() -> None:
        """Delete the artifact once, as a delete that commits in another request."""
        if not dropped:
            dropped.append(1)
            store.delete(_OWNER, record.id)

    class _Racing(Session):
        """A session whose artifact the delete removes after its first read."""

        def get(self, *args: Any, **kwargs: Any) -> Any:
            """Read the row, then let the delete commit.

            Args:
                *args: The get arguments.
                **kwargs: The get options.

            Returns:
                The row as it was read.
            """
            found = super().get(*args, **kwargs)
            drop()
            return found

        def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
            """Let the delete commit before a change, then run the statement.

            Args:
                statement: The statement.
                *args: The parameters.
                **kwargs: The execute options.

            Returns:
                The statement's result.
            """
            if isinstance(statement, Update):
                drop()
            return super().execute(statement, *args, **kwargs)

    monkeypatch.setattr(artifacts_module, "Session", _Racing)
    again = save_runtime_job(engine, artifact_id=record.id, username=_OWNER, request=build, status="built", job_id=job)
    assert (again, dropped, _count(engine, ArtifactJobModel)) == (job, [1], 0)


def test_the_first_committed_claim_wins_when_its_clock_is_later(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claim that commits first wins, also with a later timestamp than the second claim (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    base = datetime.now(UTC)
    times = iter([base + timedelta(minutes=5), base])

    class _Clock(datetime):
        """Return the next scripted time."""

        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            """Return the next scripted time.

            Args:
                tz: The zone (unused; the times are UTC).

            Returns:
                The time.
            """
            return next(times)

    monkeypatch.setattr(artifacts_module, "datetime", _Clock)
    fresh = base - timedelta(hours=1)
    first = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
    )
    second = claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
    )
    assert first is not None
    assert second is None
    assert _count(engine, ArtifactJobModel) == 1


def test_a_state_read_leaves_out_the_bundle_of_a_built_row(engine: Engine) -> None:
    """A built row's result holds the whole bundle, so only a read that asks for it loads it (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    build = {"runtime": "build", "version": 1}
    save_runtime_job(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        request=build,
        status="built",
        result={"files": {"index.html": "aGk="}},
    )
    state = find_runtime_job(engine, record.id, "build", 1)
    assert state is not None
    assert (state.status, state.result) == ("built", None)
    full = find_runtime_job(engine, record.id, "build", 1, with_result=True)
    assert full is not None
    assert full.result == {"files": {"index.html": "aGk="}}


def test_a_stale_build_row_does_not_block_the_claim(engine: Engine) -> None:
    """A "building" row older than the cutoff belongs to a stopped process, so a new build wins (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    old = claim_runtime_build(
        engine,
        artifact_id=record.id,
        username=_OWNER,
        version=1,
        fresh_after=datetime.now(UTC) - timedelta(hours=1),
        retry_codes={_RETRY},
    )
    with Session(engine) as session:
        session.execute(
            ArtifactJobModel.__table__.update()
            .where(ArtifactJobModel.id == old)
            .values(created_at=datetime(2020, 1, 1, tzinfo=UTC), updated_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        session.commit()
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    assert claim_runtime_build(
        engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=cutoff, retry_codes={_RETRY}
    )


def test_a_change_to_a_deleted_row_is_kept_out(engine: Engine) -> None:
    """A change to a row the artifact's delete removed adds nothing, and the claim builds nothing (SKY-1055)."""
    store = ArtifactStore(engine)
    record = store.create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="{}")
    build = {"runtime": "build", "version": 1}
    job = save_runtime_job(engine, artifact_id=record.id, username=_OWNER, request=build, status="building")
    assert artifact_head(engine, record.id) == ArtifactHead(_OWNER, "app", record.latest_version)
    store.delete(_OWNER, record.id)
    assert artifact_head(engine, record.id) is None
    assert artifact_head(engine, "bad\x00") is None
    again = save_runtime_job(engine, artifact_id=record.id, username=_OWNER, request=build, status="built", job_id=job)
    assert again == job
    assert _count(engine, ArtifactJobModel) == 0
    fresh = datetime.now(UTC) - timedelta(hours=1)
    assert (
        claim_runtime_build(
            engine, artifact_id=record.id, username=_OWNER, version=1, fresh_after=fresh, retry_codes={_RETRY}
        )
        is None
    )
    assert _count(engine, ArtifactJobModel) == 0


@pytest.mark.parametrize(
    "value",
    ["", "plain", "שלום עולם", "emoji 😀 é", "tab\t line\n \x1b[0m", {"k": ["ü", 1, 2.5, None, True, {"n": "日本"}]}],
)
def test_make_storable_keeps_normal_text(value: Any) -> None:
    """Normal text of any language stays the same, byte for byte.

    Args:
        value: A JSON value.
    """
    assert json.dumps(make_storable(value)) == json.dumps(value)


def test_make_storable_cleans_only_what_no_store_can_hold() -> None:
    """A NUL goes and half a character becomes a question mark, in keys and at any depth."""
    dirty = {"a\x00": ["שלום\ud83d", {"\udc00": "x\x00y 😀"}], "n": 1}
    assert make_storable(dirty) == {"a": ["שלום?", {"?": "xy 😀"}], "n": 1}


def test_make_storable_joins_a_split_pair() -> None:
    """Two halves of one character, which a JSON column reads back as that character, do not become question marks."""
    assert make_storable({"k": "a\ud83d\ude00b"}) == {"k": "a😀b"}
    assert make_storable("\ud83d\ude00\x00\ud83d שלום") == "😀? שלום"
