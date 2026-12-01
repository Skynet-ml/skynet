"""Tests for the artifact store (SKY-1046).

The store runs on in-memory SQLite with foreign keys off, as SQLite starts.
So the tests show that a delete removes every child row by itself, without
the Postgres cascade.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, Update, create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...api import account_data_service
from ...api.account_data_service import delete_account, export_account
from .. import artifacts as artifacts_module
from ..artifacts import (
    MAX_CONTENT_BYTES,
    MAX_STORAGE_ARTIFACT_BYTES,
    MAX_STORAGE_VALUE_BYTES,
    ArtifactContentTooLargeError,
    ArtifactEditMatchError,
    ArtifactHead,
    ArtifactNotFoundError,
    ArtifactStorageLimitError,
    ArtifactStore,
    ArtifactTextUnstorableError,
    artifact_head,
    claim_runtime_build,
    delete_conversation_artifacts,
    find_runtime_job,
    save_runtime_job,
)
from ..models import (
    AgentConversationModel,
    ArtifactConnectorGrantModel,
    ArtifactJobModel,
    ArtifactLibraryEntryModel,
    ArtifactModel,
    ArtifactShareModel,
    ArtifactStorageModel,
    ArtifactVersionModel,
    Base,
)

_OWNER = "owner@example.test"
_OTHER = "other@example.test"
_RETRY = "artifacts.runtime.unavailable"
_CHILDREN = (
    ArtifactVersionModel,
    ArtifactStorageModel,
    ArtifactLibraryEntryModel,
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
            ArtifactLibraryEntryModel(id=f"lib-{artifact_id}", username=username, artifact_id=artifact_id, title="t")
        )
        session.add(ArtifactShareModel(token=f"tok-{artifact_id}", artifact_id=artifact_id, created_by=username))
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
    assert store.list_for_conversation(_OWNER, bad) == []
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
    assert store.list_for_conversation(_OTHER, "chat-owner") == []
    assert store.get(_OWNER, created.id).latest_version == 1


def test_list_for_conversation_returns_newest_content(engine: Engine) -> None:
    """The list holds each artifact of the chat with its newest content."""
    store = ArtifactStore(engine)
    first = store.create(_OWNER, conversation_id="chat-owner", kind="markdown", title="a", content="1")
    store.rewrite(_OWNER, first.id, content="2")
    store.create(_OWNER, conversation_id="chat-owner", kind="html", title="b", content="<p/>")
    listed = store.list_for_conversation(_OWNER, "chat-owner")
    assert [(r.title, r.content, r.latest_version) for r in listed] == [("a", "2", 2), ("b", "<p/>", 1)]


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


def test_delete_conversation_artifacts_keeps_other_chats(engine: Engine) -> None:
    """Deleting a chat's artifacts leaves the artifacts of other chats."""
    store = ArtifactStore(engine)
    gone = store.create(_OWNER, conversation_id="chat-owner", kind="code", title="t", content="x")
    kept = store.create(_OTHER, conversation_id="chat-other", kind="code", title="t", content="y")
    _add_children(engine, gone.id, _OWNER)
    with Session(engine) as session:
        delete_conversation_artifacts(session, ["chat-owner"])
        session.commit()
    with Session(engine) as session:
        assert list(session.scalars(select(ArtifactModel.id))) == [kept.id]
        assert list(session.scalars(select(ArtifactVersionModel.artifact_id))) == [kept.id]
        assert session.scalar(select(func.count()).select_from(ArtifactStorageModel)) == 0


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
        session.add(ArtifactLibraryEntryModel(id="lib-x", username=_OWNER, artifact_id=kept.id, title="t"))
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
        assert list(session.scalars(select(ArtifactJobModel.username))) == [_OTHER]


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
