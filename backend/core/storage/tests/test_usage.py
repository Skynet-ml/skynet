"""Tests for unified per-user storage accounting (``core.storage.usage``).

Runs against an in-memory SQLite engine (the sibling job-store tests' pattern: a
``RemoteDBJobStore`` subclass that skips the pgvector bootstrap so
``Base.metadata.create_all`` stands up every table). Covers the compact-JSON
sizer, the empty-user fast path, and the ``jobs.stored_bytes`` write path that
the optimizations category sums.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from core.api.routers._helpers import enforce_storage_quota
from core.config import settings
from core.storage import remote as remote_store
from core.storage.models import (
    CHAT_OWNER_PREFIX,
    EMBEDDING_DIM,
    AccountSkillModel,
    AgentConversationModel,
    AgentMessageModel,
    AgentStagedDatasetModel,
    AgentStepModel,
    Base,
    BillingCustomerModel,
    BlackboxAgentRunModel,
    ChatMediaModel,
    ChatWorkspaceModel,
    ConversationEmbeddingModel,
    DatasetModel,
    GepaCheckpointModel,
    JobEmbeddingModel,
    JobModel,
    LogEntryModel,
    ProgressEventModel,
    RunCallModel,
    SetupDraftModel,
    StoragePackModel,
    TreeObjectModel,
)
from core.storage.remote import RemoteDBJobStore
from core.storage.shard_map import ShardMap
from core.storage.usage import (
    STORAGE_CATEGORIES,
    UNSENT_MEDIA_RETENTION,
    compute_user_storage,
    compute_user_storage_category_items,
    compute_user_storage_items,
    json_byte_size,
    purge_expired_staged_datasets,
)


class _SQLiteJobStore(RemoteDBJobStore):
    """RemoteDBJobStore on in-memory SQLite (skips the pgvector bootstrap)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


@pytest.fixture
def store() -> Iterator[_SQLiteJobStore]:
    """Yield a fresh SQLite-backed store and drop its tables afterwards."""
    s = _SQLiteJobStore()
    yield s
    Base.metadata.drop_all(s.engine)


def test_json_byte_size_none_is_zero() -> None:
    """``json_byte_size(None)`` is 0 — an absent JSON column costs nothing."""
    assert json_byte_size(None) == 0


def test_json_byte_size_matches_compact_utf8_length() -> None:
    """``json_byte_size`` measures the compact-JSON UTF-8 byte length."""
    value = {"q": "שלום", "a": 4}
    expected = len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"))
    assert json_byte_size(value) == expected


def test_compute_user_storage_empty_user_is_all_zero(store: _SQLiteJobStore) -> None:
    """A user with nothing stored totals zero with every category present."""
    usage = compute_user_storage(store.engine, "ghost")
    assert usage.total == 0
    assert set(usage.breakdown) == set(STORAGE_CATEGORIES)
    assert all(value == 0 for value in usage.breakdown.values())


def test_compute_user_storage_blank_username_short_circuits(store: _SQLiteJobStore) -> None:
    """A blank username returns the all-zero usage without scanning tables."""
    usage = compute_user_storage(store.engine, "   ")
    assert usage.total == 0


def test_stored_bytes_tracks_payload_and_result(store: _SQLiteJobStore) -> None:
    """Writing payload/result sets ``stored_bytes`` and feeds the optimizations total."""
    store.create_job("job-1", username="alice")
    payload = {"signature_code": "x", "rows": [{"q": "1", "a": "1"}]}
    result = {"score": 0.9}
    store.update_job("job-1", payload=payload, result=result)

    expected = json_byte_size(payload) + json_byte_size(result) + json_byte_size({})
    usage = compute_user_storage(store.engine, "alice")
    assert usage.breakdown["optimizations"] == expected
    assert usage.total == expected


def test_set_payload_overview_folds_overview_into_stored_bytes(store: _SQLiteJobStore) -> None:
    """``set_payload_overview`` recomputes ``stored_bytes`` to include the overview."""
    store.create_job("job-2", username="alice")
    store.update_job("job-2", payload={"a": 1})
    overview = {"name": "My run"}
    store.set_payload_overview("job-2", overview)

    expected = json_byte_size({"a": 1}) + json_byte_size(None) + json_byte_size(overview)
    assert compute_user_storage(store.engine, "alice").breakdown["optimizations"] == expected


def test_compute_user_storage_is_owner_scoped(store: _SQLiteJobStore) -> None:
    """One user's job bytes never leak into another user's total."""
    store.create_job("job-a", username="alice")
    store.update_job("job-a", payload={"owner": "alice"})
    store.create_job("job-b", username="bob")
    store.update_job("job-b", payload={"owner": "bob"})

    alice = compute_user_storage(store.engine, "alice")
    expected = json_byte_size({"owner": "alice"}) + json_byte_size({})
    assert alice.breakdown["optimizations"] == expected
    assert alice.total == alice.breakdown["optimizations"]


def test_byproducts_fold_into_optimization_footprint(store: _SQLiteJobStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Logs and embeddings count toward the owning optimization, not a category of their own."""
    # job_embeddings exists (and thus has rows to count) only on the semantic
    # backend; usage accounting now skips it when embeddings are disabled, so
    # pin the flag on for the embedding-bytes assertion below. The SQLite test
    # store creates every table regardless, which is why this must be explicit.
    monkeypatch.setattr(settings, "embeddings_enabled", True)
    store.create_job("job-1", username="alice")
    store.update_job("job-1", payload={"a": 1})

    base = compute_user_storage(store.engine, "alice").breakdown["optimizations"]
    base_item = compute_user_storage_category_items(store.engine, "alice", "optimizations")[0]
    assert base_item.bytes == base

    message = "x" * 100
    with store._session_factory() as session:
        session.add(LogEntryModel(optimization_id="job-1", level="INFO", logger="t", message=message))
        session.add(JobEmbeddingModel(optimization_id="job-1", user_id="alice"))
        session.commit()

    embedding_bytes = EMBEDDING_DIM * 4 * 3
    usage = compute_user_storage(store.engine, "alice")
    assert set(usage.breakdown) == set(STORAGE_CATEGORIES)
    assert usage.breakdown["optimizations"] == base + len(message) + embedding_bytes
    assert usage.total == usage.breakdown["optimizations"]

    item = compute_user_storage_category_items(store.engine, "alice", "optimizations")[0]
    assert item.bytes == usage.breakdown["optimizations"]


def test_run_calls_fold_into_optimization_footprint(store: _SQLiteJobStore) -> None:
    """Stored relay-call text counts toward the owning optimization; other users' calls do not."""
    store.create_job("job-1", username="alice")
    store.update_job("job-1", payload={"a": 1})
    store.create_job("job-2", username="bob")

    base = compute_user_storage(store.engine, "alice").breakdown["optimizations"]

    request, response, target, failure = "q" * 300, "r" * 200, "https://api.example.test/v1", "timeout"
    with store._session_factory() as session:
        session.add(
            RunCallModel(
                optimization_id="job-1",
                candidate_id="c1",
                seq=1,
                kind="model",
                target=target,
                started_at=datetime.now(UTC),
                status="failed",
                failure_reason=failure,
                request=request,
                request_bytes=10_000,
                response=response,
                response_bytes=10_000,
            )
        )
        session.add(
            RunCallModel(
                optimization_id="job-1",
                candidate_id="c1",
                seq=2,
                kind="model",
                started_at=datetime.now(UTC),
                status="ok",
                request="a" * 50,
            )
        )
        session.add(
            RunCallModel(
                optimization_id="job-2",
                candidate_id="c1",
                seq=1,
                kind="model",
                started_at=datetime.now(UTC),
                status="ok",
                request="b" * 999,
            )
        )
        session.commit()

    expected = base + len(request) + len(response) + len(target) + len(failure) + 50
    usage = compute_user_storage(store.engine, "alice")
    assert usage.breakdown["optimizations"] == expected
    assert usage.total == expected

    item = compute_user_storage_category_items(store.engine, "alice", "optimizations")[0]
    assert item.bytes == expected


def _add_row_in_every_storage_table(engine: Engine, username: str, unit: int) -> None:
    """Store rows in each table the storage total reads, each with its own size.

    The fixed size of row number ``n`` is ``unit << n``, so a sum that is
    missing, counted twice or put in another category changes the figure.

    Args:
        engine: The database that holds the rows.
        username: The owner, also the prefix of each id.
        unit: The size of the smallest row.
    """
    now = datetime.now(UTC)
    job, chat = f"{username}-job", f"{username}-chat"
    pack = {"pack_key": "p", "pack_offset": 0, "pack_length": 1}
    with Session(engine) as session:
        session.add(JobModel(optimization_id=job, username=username, status="success", stored_bytes=unit))
        session.add_all(AgentConversationModel(id=f"{chat}{n}", username=username, title="t") for n in range(3))
        session.flush()
        session.add_all(
            [
                DatasetModel(
                    id=f"{username}-ds",
                    owner_username=username,
                    name="d",
                    row_count=1,
                    column_count=1,
                    byte_size=unit << 1,
                    stored_bytes=1,
                    content_hash="h",
                ),
                GepaCheckpointModel(optimization_id=job, data=b"", stored_bytes=unit << 2),
                BlackboxAgentRunModel(optimization_id=job, run_id=1, phase="p", status="s", stored_bytes=unit << 3),
                TreeObjectModel(username=username, object_id="a", byte_size=unit << 4, **pack),
                ChatWorkspaceModel(
                    id=f"{username}-ws", conversation_id=f"{chat}0", repository="o/r", ref="main", commit="c"
                ),
                TreeObjectModel(
                    username=f"{CHAT_OWNER_PREFIX}{username}-ws", object_id="b", byte_size=unit << 5, **pack
                ),
                ChatMediaModel(
                    id=f"{username}-media",
                    username=username,
                    filename="f",
                    kind="image",
                    mime_type="image/png",
                    byte_size=unit << 6,
                    data=b"",
                ),
                AccountSkillModel(
                    id=f"{username}-skill",
                    username=username,
                    name="s",
                    name_key="s",
                    instructions="",
                    archive=b"",
                    digest="d",
                    byte_size=unit << 7,
                    file_count=1,
                ),
                JobEmbeddingModel(optimization_id=job, user_id=username),
                ConversationEmbeddingModel(conversation_id=f"{chat}0", username=username),
                LogEntryModel(optimization_id=job, level="INFO", logger="t", message="l" * (unit << 8)),
                ProgressEventModel(optimization_id=job, metrics={"p": "p" * (unit << 9)}),
                RunCallModel(
                    optimization_id=job,
                    candidate_id="c",
                    seq=1,
                    kind="model",
                    started_at=now,
                    status="ok",
                    request="r" * (unit << 10),
                ),
                AgentStagedDatasetModel(
                    id=f"{username}-staged",
                    username=username,
                    dataset_filename="f",
                    rows=[{"q": "s" * (unit << 11)}],
                    row_count=1,
                ),
                SetupDraftModel(
                    username=username,
                    conversation_id=f"{chat}0",
                    left_at=0,
                    draft_values={"v": "v" * (unit << 12)},
                ),
            ]
        )
        # Two messages in one chat and one in another: 2 chats, and a third with no message.
        session.add_all(
            AgentMessageModel(conversation_id=f"{chat}{n}", role="user", content="m" * (unit << 13)) for n in (0, 0, 1)
        )
        session.commit()


@pytest.mark.parametrize("embeddings", [True, False])
def test_storage_total_reads_every_table_in_few_statements(
    store: _SQLiteJobStore, monkeypatch: pytest.MonkeyPatch, embeddings: bool
) -> None:
    """The total covers each table exactly once, for one owner, with one sweep and six reads.

    Args:
        store: SQLite-backed store.
        monkeypatch: Pytest fixture that patches the settings.
        embeddings: Whether the embedding tables exist and count.
    """
    monkeypatch.setattr(settings, "embeddings_enabled", embeddings)
    _add_row_in_every_storage_table(store.engine, "alice", 1)
    _add_row_in_every_storage_table(store.engine, "bob", 3)
    if not embeddings:
        Base.metadata.tables["job_embeddings"].drop(store.engine)
        Base.metadata.tables["conversation_embeddings"].drop(store.engine)
    statements: list[str] = []
    event.listen(store.engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: statements.append(sql))

    usage = compute_user_storage(store.engine, "alice")

    vector = EMBEDDING_DIM * 4 if embeddings else 0
    assert usage.breakdown == {
        "optimizations": 1 + 4 + 8 + 16 + 256 + len(json.dumps({"p": "p" * 512})) + 1024 + 3 * vector,
        "datasets": 2,
        "agent_chats": 32 + 64 + 128 + 3 * 8192 + vector,
        "staged_uploads": len(json.dumps([{"q": "s" * 2048}])) + len(json.dumps({"v": "v" * 4096})),
    }
    assert usage.total == sum(usage.breakdown.values())
    assert usage.counts == {"optimizations": 1, "datasets": 1, "agent_chats": 2, "staged_uploads": 1}
    assert [sql.split()[0] for sql in statements] == ["DELETE"] + ["SELECT"] * 6


def _insert_dataset(store: _SQLiteJobStore, *, dataset_id: str, owner: str, name: str, byte_size: int) -> None:
    """Insert a minimal dataset row directly for storage-items ranking tests.

    Args:
        store: The job store.
        dataset_id: The dataset id.
        owner: The owner username.
        name: The dataset name.
        byte_size: The stored size in bytes.
    """
    with store._session_factory() as session:
        session.add(
            DatasetModel(
                id=dataset_id,
                owner_username=owner,
                name=name,
                source="upload",
                row_count=1,
                column_count=1,
                byte_size=byte_size,
                stored_bytes=byte_size,
                content_hash=dataset_id,
                column_schema={},
            )
        )
        session.commit()


def test_storage_items_empty_user_is_empty(store: _SQLiteJobStore) -> None:
    """A user with nothing stored ranks to an empty list."""
    assert compute_user_storage_items(store.engine, "ghost") == []


def test_storage_items_blank_username_short_circuits(store: _SQLiteJobStore) -> None:
    """A blank username returns no items without scanning tables."""
    assert compute_user_storage_items(store.engine, "   ") == []


def test_storage_items_rank_across_types_by_size(store: _SQLiteJobStore) -> None:
    """Optimizations and datasets merge into one list ordered by descending size."""
    store.create_job("job-small", username="alice")
    store.update_job("job-small", payload={"a": 1})
    store.set_payload_overview("job-small", {"name": "Small run"})
    store.create_job("job-big", username="alice")
    store.update_job("job-big", payload={"rows": list(range(50))})
    store.set_payload_overview("job-big", {"name": "Big run"})
    _insert_dataset(store, dataset_id="ds-1", owner="alice", name="Mid dataset", byte_size=200)

    items = compute_user_storage_items(store.engine, "alice")
    assert [item.bytes for item in items] == sorted((item.bytes for item in items), reverse=True)
    by_id = {item.id: item for item in items}
    assert by_id["job-big"].type == "optimization"
    assert by_id["job-big"].name == "Big run"
    assert by_id["ds-1"].type == "dataset"
    assert by_id["ds-1"].bytes == 200


def test_storage_items_are_owner_scoped(store: _SQLiteJobStore) -> None:
    """One user's items never surface in another user's ranking."""
    _insert_dataset(store, dataset_id="ds-alice", owner="alice", name="Alice set", byte_size=100)
    _insert_dataset(store, dataset_id="ds-bob", owner="bob", name="Bob set", byte_size=999)

    alice_ids = {item.id for item in compute_user_storage_items(store.engine, "alice")}
    assert alice_ids == {"ds-alice"}


def test_storage_items_honours_limit(store: _SQLiteJobStore) -> None:
    """The merged ranking is capped at ``limit`` items."""
    for index in range(5):
        _insert_dataset(store, dataset_id=f"ds-{index}", owner="alice", name=f"Set {index}", byte_size=(index + 1) * 10)

    items = compute_user_storage_items(store.engine, "alice", limit=2)
    assert len(items) == 2
    assert [item.bytes for item in items] == [50, 40]


def _insert_staged(store: _SQLiteJobStore, *, staged_id: str, username: str, filename: str, rows: list) -> None:
    """Insert a staged (pending) upload row directly for category-listing tests.

    Args:
        store: The job store.
        staged_id: The staged upload id.
        username: The owner username.
        filename: The uploaded file name.
        rows: The staged rows.
    """
    with store._session_factory() as session:
        session.add(
            AgentStagedDatasetModel(
                id=staged_id,
                username=username,
                dataset_filename=filename,
                rows=rows,
                row_count=len(rows),
            )
        )
        session.commit()


def test_purge_expired_staged_datasets_drops_only_rows_past_ttl(store: _SQLiteJobStore) -> None:
    """The TTL sweep deletes staged rows older than the cutoff and spares fresh ones."""
    now = datetime.now(UTC)
    with store._session_factory() as session:
        session.add(
            AgentStagedDatasetModel(
                id="stale",
                username="alice",
                dataset_filename="old.csv",
                rows=[{"q": "a"}],
                row_count=1,
                created_at=now - timedelta(minutes=20),
            )
        )
        session.add(
            AgentStagedDatasetModel(
                id="fresh",
                username="alice",
                dataset_filename="new.csv",
                rows=[{"q": "b"}],
                row_count=1,
                created_at=now - timedelta(minutes=2),
            )
        )
        session.commit()

    deleted = purge_expired_staged_datasets(store.engine, max_age_seconds=600)

    assert deleted == 1
    with store._session_factory() as session:
        surviving = {row.id for row in session.query(AgentStagedDatasetModel).all()}
    assert surviving == {"fresh"}


def test_category_items_blank_username_is_empty(store: _SQLiteJobStore) -> None:
    """A blank username returns no items without scanning tables."""
    assert compute_user_storage_category_items(store.engine, "  ", "datasets") == []


def test_category_items_non_deletable_category_is_empty(store: _SQLiteJobStore) -> None:
    """A byproduct category (no standalone artifact) yields an empty list."""
    store.create_job("job-x", username="alice")
    store.update_job("job-x", payload={"a": 1})
    assert compute_user_storage_category_items(store.engine, "alice", "embeddings") == []
    assert compute_user_storage_category_items(store.engine, "alice", "bogus") == []


def test_category_items_lists_all_datasets_largest_first(store: _SQLiteJobStore) -> None:
    """The datasets category returns every dataset, ordered by descending size."""
    _insert_dataset(store, dataset_id="ds-small", owner="alice", name="Small", byte_size=10)
    _insert_dataset(store, dataset_id="ds-big", owner="alice", name="Big", byte_size=900)
    _insert_dataset(store, dataset_id="ds-mid", owner="alice", name="Mid", byte_size=100)

    items = compute_user_storage_category_items(store.engine, "alice", "datasets")
    assert [item.id for item in items] == ["ds-big", "ds-mid", "ds-small"]
    assert all(item.type == "dataset" for item in items)


def test_category_items_lists_optimizations(store: _SQLiteJobStore) -> None:
    """The optimizations category returns the user's jobs by stored bytes."""
    store.create_job("job-1", username="alice")
    store.update_job("job-1", payload={"rows": list(range(20))})
    store.set_payload_overview("job-1", {"name": "My run"})

    items = compute_user_storage_category_items(store.engine, "alice", "optimizations")
    assert len(items) == 1
    assert items[0].id == "job-1"
    assert items[0].type == "optimization"
    assert items[0].name == "My run"
    assert items[0].bytes > 0


def test_category_items_lists_staged_uploads(store: _SQLiteJobStore) -> None:
    """The staged_uploads category returns pending uploads named by filename."""
    _insert_staged(store, staged_id="st-1", username="alice", filename="data.csv", rows=[{"q": "1"}])

    items = compute_user_storage_category_items(store.engine, "alice", "staged_uploads")
    assert len(items) == 1
    assert items[0].id == "st-1"
    assert items[0].type == "staged_upload"
    assert items[0].name == "data.csv"
    assert items[0].bytes > 0


def test_chat_media_counts_toward_agent_chats(store: _SQLiteJobStore) -> None:
    """Unsent chat media bytes land in the owner's chat category and total, with no cleanup item."""
    with store._session_factory() as session:
        session.add(
            ChatMediaModel(
                id="m-1",
                username="alice",
                filename="shot.png",
                kind="image",
                mime_type="image/png",
                byte_size=1234,
                data=b"x" * 1234,
            )
        )
        session.commit()

    usage = compute_user_storage(store.engine, "Alice")
    assert usage.breakdown["agent_chats"] == 1234
    assert usage.total == 1234
    assert usage.counts["agent_chats"] == 0
    assert compute_user_storage(store.engine, "bob").breakdown["agent_chats"] == 0


def test_sent_chat_media_folds_into_its_chat_item(store: _SQLiteJobStore) -> None:
    """A file that a chat sent adds its bytes to that chat's cleanup item in both lists."""
    with store._session_factory() as session:
        session.add(AgentConversationModel(id="c-1", username="alice", title="Chat"))
        session.flush()
        session.add(AgentMessageModel(conversation_id="c-1", role="user", content="look"))
        session.add(
            ChatMediaModel(
                id="m-1",
                username="alice",
                filename="shot.png",
                kind="image",
                mime_type="image/png",
                byte_size=1000,
                data=b"x" * 1000,
                conversation_id="c-1",
            )
        )
        session.commit()

    usage = compute_user_storage(store.engine, "alice")
    (drawer_item,) = compute_user_storage_category_items(store.engine, "alice", "agent_chats")
    (top_item,) = compute_user_storage_items(store.engine, "alice")
    assert drawer_item.id == top_item.id == "c-1"
    assert drawer_item.bytes == top_item.bytes == usage.breakdown["agent_chats"]
    assert drawer_item.bytes > 1000


def test_storage_measure_sweeps_stale_unsent_chat_media(store: _SQLiteJobStore) -> None:
    """The meter deletes and stops counting unsent files past the retention time, and keeps recent ones."""
    now = datetime.now(UTC)
    with store._session_factory() as session:
        session.add_all(
            ChatMediaModel(
                id=media_id,
                username="alice",
                filename="clip.mp4",
                kind="video",
                mime_type="video/mp4",
                byte_size=1000,
                data=b"x" * 1000,
                created_at=created_at,
            )
            for media_id, created_at in (
                ("stale", now - UNSENT_MEDIA_RETENTION - timedelta(hours=1)),
                ("recent", now),
            )
        )
        session.commit()

    usage = compute_user_storage(store.engine, "alice")

    with store._session_factory() as session:
        assert [row.id for row in session.query(ChatMediaModel)] == ["recent"]
    assert usage.total == 1000


def test_storage_counts_cover_every_category(store: _SQLiteJobStore) -> None:
    """Item counts are reported for every category, matching what was stored."""
    _insert_dataset(store, dataset_id="ds-1", owner="alice", name="Set", byte_size=10)
    _insert_staged(store, staged_id="st-1", username="alice", filename="a.csv", rows=[{"q": "1"}])

    counts = compute_user_storage(store.engine, "alice").counts
    assert set(counts) == set(STORAGE_CATEGORIES)
    assert counts["datasets"] == 1
    assert counts["staged_uploads"] == 1
    assert counts["optimizations"] == 0


def test_category_items_are_owner_scoped(store: _SQLiteJobStore) -> None:
    """One user's category items never surface in another user's listing."""
    _insert_dataset(store, dataset_id="ds-alice", owner="alice", name="Alice set", byte_size=100)
    _insert_dataset(store, dataset_id="ds-bob", owner="bob", name="Bob set", byte_size=999)

    alice_ids = {item.id for item in compute_user_storage_category_items(store.engine, "alice", "datasets")}
    assert alice_ids == {"ds-alice"}


def test_storage_quota_override_absent_returns_none(store: _SQLiteJobStore) -> None:
    """A user with no override row resolves to ``None``."""
    assert store.get_user_storage_quota_override("alice") is None


def test_effective_storage_quota_falls_back_to_default(store: _SQLiteJobStore) -> None:
    """Without an override the effective budget is the global default."""
    assert store.get_effective_user_storage_quota("alice") == settings.user_storage_quota_bytes


def test_local_mode_has_no_storage_budget(store: _SQLiteJobStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app ignores the web budget and admin overrides (SKY-1187)."""
    monkeypatch.setattr(settings, "local_mode", True)
    store.set_user_storage_quota_override("alice", 1, updated_by="admin")
    _insert_dataset(store, dataset_id="ds-1", owner="alice", name="Set", byte_size=600 * 1024 * 1024)

    assert store.get_effective_user_storage_quota("alice") == remote_store.LOCAL_MODE_STORAGE_BUDGET


def test_local_mode_gate_never_blocks_a_write(store: _SQLiteJobStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A local save far past the 500 MB web budget passes the storage gate."""
    monkeypatch.setattr(settings, "local_mode", True)
    _insert_dataset(store, dataset_id="ds-1", owner="alice", name="Set", byte_size=600 * 1024 * 1024)

    enforce_storage_quota(store, "alice", incoming_bytes=1024**4)


def test_storage_quota_override_replaces_default(store: _SQLiteJobStore) -> None:
    """An override becomes the user's effective budget, case-insensitively."""
    five_gb = 5 * 1024 * 1024 * 1024
    store.set_user_storage_quota_override("Alice", five_gb, updated_by="admin")

    assert store.get_user_storage_quota_override("alice") == five_gb
    assert store.get_effective_user_storage_quota("alice") == five_gb

    rows = store.list_user_storage_quota_overrides()
    assert rows == [
        {"username": "alice", "quota_bytes": five_gb, "updated_at": rows[0]["updated_at"], "updated_by": "admin"}
    ]
    assert rows[0]["updated_at"] is not None


def test_storage_quota_override_can_go_below_default(store: _SQLiteJobStore) -> None:
    """An override may set a ceiling below the global default."""
    store.set_user_storage_quota_override("alice", 1024)
    assert store.get_effective_user_storage_quota("alice") == 1024


def test_storage_quota_override_rejects_non_positive(store: _SQLiteJobStore) -> None:
    """A byte budget below one is rejected at the store seam."""
    with pytest.raises(ValueError):
        store.set_user_storage_quota_override("alice", 0)


def test_delete_storage_quota_override_restores_default(store: _SQLiteJobStore) -> None:
    """Deleting an override restores the global default budget."""
    store.set_user_storage_quota_override("alice", 4096)
    assert store.delete_user_storage_quota_override("alice") is True
    assert store.get_user_storage_quota_override("alice") is None
    assert store.get_effective_user_storage_quota("alice") == settings.user_storage_quota_bytes
    assert store.delete_user_storage_quota_override("alice") is False


def _set_subscription_status(
    store: _SQLiteJobStore,
    username: str,
    status: str | None,
    past_due_since: datetime | None = None,
) -> None:
    """Seed a billing row whose mirrored subscription has ``status``.

    Args:
        store: SQLite-backed store.
        username: Account to seed.
        status: Mirrored Stripe subscription status.
        past_due_since: When the subscription went past due, if it did.
    """
    with store._get_session() as session:
        session.add(
            BillingCustomerModel(
                username=username,
                stripe_customer_id=f"cus_{username}",
                balance_cents=0,
                subscription_status=status,
                subscription_past_due_since=past_due_since,
            )
        )
        session.commit()


@pytest.mark.parametrize("status", [None, "active", "trialing", "past_due", "canceled"])
def test_historical_subscription_uses_common_limits(store: _SQLiteJobStore, status: str | None) -> None:
    """Apply the same storage and job limits regardless of historical subscription status.

    Args:
        store: SQLite-backed store.
        status: Archived subscription status.
    """
    _set_subscription_status(store, "alice", status)
    assert store.get_effective_user_storage_quota("alice") == settings.user_storage_quota_bytes
    assert store.get_effective_user_quota("alice") == settings.max_jobs_per_user


def test_admin_overrides_remain_effective_with_historical_subscription(store: _SQLiteJobStore) -> None:
    """Honor explicit storage and job overrides without consulting historical subscriptions.

    Args:
        store: SQLite-backed store.
    """
    _set_subscription_status(store, "alice", "active")
    store.set_user_storage_quota_override("alice", 4096)
    store.set_user_quota_override("alice", 12)
    assert store.get_effective_user_storage_quota("alice") == 4096
    assert store.get_effective_user_quota("alice") == 12
    store.set_user_quota_override("alice", None)
    assert store.get_effective_user_quota("alice") is None


def _add_tree(engine: Engine, username: str, object_id: str, byte_size: int) -> None:
    """Store one tree object row for an account.

    Args:
        engine: The database that holds the row.
        username: The owner.
        object_id: The object id.
        byte_size: The object size.
    """
    with Session(engine) as session:
        session.add(
            TreeObjectModel(
                username=username,
                object_id=object_id,
                byte_size=byte_size,
                pack_key="packs/w1/p.pack",
                pack_offset=0,
                pack_length=byte_size,
            )
        )
        session.commit()


def test_tree_objects_on_every_step_log_shard_count_toward_the_owner(store: _SQLiteJobStore, tmp_path: Path) -> None:
    """The trees on another shard count, so a sharded account cannot store trees for free (SKY-731).

    Args:
        store: SQLite-backed store.
        tmp_path: Pytest's temporary folder.
    """
    shard = create_engine(f"sqlite:///{tmp_path / 's2.sqlite'}")
    Base.metadata.create_all(
        shard, tables=[AgentStepModel.__table__, TreeObjectModel.__table__, StoragePackModel.__table__]
    )
    store._step_log_shards = ShardMap(store.engine, {"s2": shard})
    _add_tree(store.engine, "alice", "a" * 64, 100)
    _add_tree(shard, "alice", "b" * 64, 40)
    _add_tree(shard, "bob", "c" * 64, 7)

    usage = store.compute_user_storage("alice")

    assert usage.total == 140
    assert usage.breakdown["optimizations"] == 140
    shard.dispose()


def test_storage_with_no_shard_map_refuses_a_shard_config(store: _SQLiteJobStore, monkeypatch) -> None:
    """With shards configured, a sum of the main database alone fails instead of leaving out their trees.

    Args:
        store: SQLite-backed store.
        monkeypatch: Pytest fixture that patches the settings.
    """
    monkeypatch.setattr(settings, "step_log_shards", {"s2": SecretStr("sqlite://")})

    with pytest.raises(ValueError, match="shard map"):
        compute_user_storage(store.engine, "alice")


def test_a_step_log_shard_that_does_not_answer_is_left_out_of_the_storage_count(
    store: _SQLiteJobStore, tmp_path: Path
) -> None:
    """A down shard does not fail the count: the quota is a soft limit, so the other shards still count (SKY-731).

    Args:
        store: SQLite-backed store.
        tmp_path: Pytest's temporary folder.
    """
    shard = create_engine(f"sqlite:///{tmp_path / 's2.sqlite'}")
    Base.metadata.create_all(shard, tables=[TreeObjectModel.__table__])
    # SQLite cannot open a file in a folder that does not exist, so each query on this shard fails.
    down = create_engine(f"sqlite:///{tmp_path / 'missing' / 's3.sqlite'}")
    store._step_log_shards = ShardMap(store.engine, {"s2": shard, "s3": down})
    _add_tree(store.engine, "alice", "a" * 64, 100)
    _add_tree(shard, "alice", "b" * 64, 40)

    usage = store.compute_user_storage("alice")

    assert usage.total == 140
    shard.dispose()
    down.dispose()
