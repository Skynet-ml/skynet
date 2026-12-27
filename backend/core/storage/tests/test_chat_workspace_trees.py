"""Tests for the tree objects of a chat workspace: who owns, counts and deletes them (SKY-1403)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql import ClauseElement

from core.storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    AgentStepModel,
    Base,
    ChatPullRequestModel,
    ChatWorkspaceModel,
    ConversationEmbeddingModel,
    JobEmbeddingModel,
    StoragePackModel,
    TreeObjectModel,
    chat_owner,
)
from core.storage.object_store import LocalObjectStore
from core.storage.step_log_store import StepFenceError, StepLogStore
from core.storage.tree_purge import drop_unused_objects, purge_chats, purge_user
from core.storage.tree_store import TreeEntry, TreeStore
from core.storage.usage import compute_user_storage, compute_user_storage_items


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Return a database with two chats of ``ada`` that each have one workspace.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The engine.
    """
    eng = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    embedding = {JobEmbeddingModel.__table__, ConversationEmbeddingModel.__table__}
    Base.metadata.create_all(eng, tables=[table for table in Base.metadata.sorted_tables if table not in embedding])
    with Session(eng) as session:
        for name in ("one", "two"):
            session.add(AgentConversationModel(id=f"chat-{name}", username="ada", title=name))
            session.flush()
            session.add(AgentMessageModel(conversation_id=f"chat-{name}", role="user", content="hi"))
            session.add(
                ChatWorkspaceModel(
                    id=f"ws-{name}", conversation_id=f"chat-{name}", repository="ada/app", ref="main", commit="c" * 40
                )
            )
        session.commit()
    return eng


@pytest.fixture
def packs(tmp_path: Path) -> LocalObjectStore:
    """Return the pack store.

    Args:
        tmp_path: Pytest's temporary folder.

    Returns:
        The store.
    """
    return LocalObjectStore(tmp_path / "objects")


def _save(engine: Engine, packs: LocalObjectStore, workspace_id: str, data: bytes) -> set[str]:
    """Save a tree with one file in a workspace.

    Args:
        engine: The database.
        packs: The pack store.
        workspace_id: The workspace.
        data: The file's bytes.

    Returns:
        The ids of the saved objects.
    """
    log = StepLogStore(engine, packs, "chat-test")
    trees = TreeStore(log)
    blob = trees.put_blob(workspace_id, data)
    tree = trees.put_tree(workspace_id, [TreeEntry("a.txt", "file", blob)])
    log.close()
    return {blob, tree}


def _owned(engine: Engine, workspace_id: str) -> set[str]:
    """Return the ids of the objects that a workspace owns.

    Args:
        engine: The database.
        workspace_id: The workspace.

    Returns:
        The object ids.
    """
    with Session(engine) as session:
        return set(
            session.scalars(
                select(TreeObjectModel.object_id).where(TreeObjectModel.username == chat_owner(workspace_id))
            )
        )


def test_only_the_workspace_reads_its_objects(engine: Engine, packs: LocalObjectStore) -> None:
    """Keep the files of one chat away from another chat of the same user.

    Args:
        engine: The database.
        packs: The pack store.
    """
    ids = _save(engine, packs, "ws-one", b"mine")
    assert _owned(engine, "ws-one") == ids
    log = StepLogStore(engine, packs, "chat-reader")
    try:
        assert all(log.get_object("ws-one", object_id) for object_id in ids)
        assert not any(log.get_object("ws-two", object_id) for object_id in ids)
        assert not any(log.get_object("ws-gone", object_id) for object_id in ids)
    finally:
        log.close()


def test_a_batch_read_gives_a_workspace_only_its_own_objects(engine: Engine, packs: LocalObjectStore) -> None:
    """Keep the files of one chat away from another chat of the same user when one read names both.

    Args:
        engine: The database.
        packs: The pack store.
    """
    one, two = _save(engine, packs, "ws-one", b"mine"), _save(engine, packs, "ws-two", b"other")
    log = StepLogStore(engine, packs, "chat-reader")
    try:
        for workspace_id, own in (("ws-one", one), ("ws-two", two), ("ws-gone", set())):
            read = dict(log.get_objects(workspace_id, [*one, *two]))
            assert {object_id for object_id, stored in read.items() if stored is not None} == own
    finally:
        log.close()


def test_a_chat_workspace_has_no_steps(engine: Engine, packs: LocalObjectStore) -> None:
    """Refuse a step that names a chat workspace as its run.

    Args:
        engine: The database.
        packs: The pack store.
    """
    log = StepLogStore(engine, packs, "chat-test")
    try:
        step_id = log.commit(
            run_id="ws-one", agent_id="agent", seq=0, kind="model", execution_generation=0, grant_list_id="g", body={}
        )
        log.flush()
        with pytest.raises(StepFenceError):
            log.durable(step_id, 0, timeout=5)
    finally:
        log.close()
    with Session(engine) as session:
        assert session.scalars(select(AgentStepModel)).all() == []


def test_objects_that_the_saved_tree_does_not_use_go(engine: Engine, packs: LocalObjectStore) -> None:
    """Delete the old objects and mark their pack, and leave another chat alone.

    Args:
        engine: The database.
        packs: The pack store.
    """
    _save(engine, packs, "ws-one", b"old")
    other = _save(engine, packs, "ws-two", b"old")
    new = _save(engine, packs, "ws-one", b"new")
    with Session(engine) as session:
        drop_unused_objects(session, "ws-one", new)
        session.commit()
        assert sum(session.scalars(select(StoragePackModel.needs_rewrite))) == 1
    assert _owned(engine, "ws-one") == new
    assert _owned(engine, "ws-two") == other


def test_a_deleted_chat_takes_its_saved_files_with_it(engine: Engine, packs: LocalObjectStore) -> None:
    """Delete the workspace and its objects, and list the pack that nothing uses now.

    Args:
        engine: The database.
        packs: The pack store.
    """
    _save(engine, packs, "ws-one", b"one")
    kept = _save(engine, packs, "ws-two", b"two")
    with Session(engine) as session:
        session.get_one(ChatWorkspaceModel, "ws-one").snapshot = {"id": "snap-one"}
        session.get_one(ChatWorkspaceModel, "ws-two").snapshot = {"id": "snap-two"}
        for chat in ("chat-one", "chat-two"):
            session.add(
                ChatPullRequestModel(
                    id=f"pull-{chat}",
                    conversation_id=chat,
                    repository="acme/shop",
                    ref="dev",
                    commit="a" * 40,
                    number=1,
                    url="https://github.com/acme/shop/pull/1",
                    branch="skynet/fix",
                    base="dev",
                    head_sha="b" * 40,
                )
            )
        session.commit()
        rows, unused, snapshots = purge_chats(session, ["chat-one", "chat-gone"], grace_seconds=0)
        session.commit()
        assert session.scalars(select(ChatWorkspaceModel.id)).all() == ["ws-two"]
        assert session.scalars(select(ChatPullRequestModel.conversation_id)).all() == ["chat-two"]
    assert (rows, len(unused)) == (3, 1)
    assert snapshots == [{"id": "snap-one"}]
    assert _owned(engine, "ws-one") == set()
    assert _owned(engine, "ws-two") == kept
    # A save that was under way when the chat went finds no workspace, so it stores nothing.
    _save(engine, packs, "ws-one", b"late")
    assert _owned(engine, "ws-one") == set()


def test_an_account_deletion_takes_the_saved_files_with_it(engine: Engine, packs: LocalObjectStore) -> None:
    """Delete the objects of every chat of the account, and list their packs.

    Args:
        engine: The database.
        packs: The pack store.
    """
    _save(engine, packs, "ws-one", b"one")
    _save(engine, packs, "ws-two", b"two")
    with Session(engine) as session:
        session.get_one(ChatWorkspaceModel, "ws-two").snapshot = {"id": "snap-two"}
        session.commit()
        summary = purge_user(session, "ada", [], delete_objects=lambda keys: None, grace_seconds=0)
        session.commit()
        assert session.scalars(select(TreeObjectModel)).all() == []
        assert session.scalars(select(ChatWorkspaceModel)).all() == []
    assert len(summary.unused_packs) == 2
    assert summary.snapshots == [{"id": "snap-two"}]


def test_the_purge_locks_the_chats_before_it_reads_the_images(engine: Engine) -> None:
    """Keep a sandbox from adding an image between the read of the images and the chat's delete.

    Args:
        engine: The database; the statements are compiled for PostgreSQL, because SQLite has no row locks.
    """
    locked: list[str] = []
    with Session(engine) as session:

        @event.listens_for(session, "do_orm_execute")
        def record(state: ORMExecuteState) -> None:
            """Keep the statement when it locks rows.

            Args:
                state: The statement that runs now.
            """
            text = str(cast(ClauseElement, state.statement).compile(dialect=postgresql.dialect()))
            if "FOR UPDATE" in text:
                locked.append(text.partition("FROM ")[2].split()[0] + (" snapshot" if ".snapshot" in text else ""))

        purge_chats(session, ["chat-one"], grace_seconds=0)
    assert locked[:2] == ["agent_conversations", "chat_workspaces snapshot"]


def test_saved_files_count_in_the_storage_of_the_chat(engine: Engine, packs: LocalObjectStore) -> None:
    """Count a chat's saved files in the account's total and in the chat's own item.

    Args:
        engine: The database.
        packs: The pack store.
    """
    before = compute_user_storage(engine, "ada")
    _save(engine, packs, "ws-one", b"x" * 5000)
    with Session(engine) as session:
        saved = sum(session.scalars(select(TreeObjectModel.byte_size)))
    after = compute_user_storage(engine, "ada")
    assert after.breakdown["agent_chats"] - before.breakdown["agent_chats"] == saved > 5000
    sizes = {item.id: item.bytes for item in compute_user_storage_items(engine, "ada")}
    assert sizes["chat-one"] - sizes["chat-two"] == saved
