"""Tests for the chat tools that delete artifacts."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.service_gateway.agents.artifact_manage import (
    DELETE_ARTIFACTS_TOOL,
    MAX_BATCH_DELETE,
    delete_artifacts_tool,
)
from core.service_gateway.agents.generalist import _ARTIFACT_TOOLS, _needs_approval
from core.storage.artifacts import ArtifactNotFoundError, ArtifactStore
from core.storage.models import AgentConversationModel, Base
from core.storage.tests.test_artifacts_store import _OTHER, _OWNER


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Yield a file SQLite engine with the full schema and two chats.

    The batch delete runs its deletes in parallel threads. The shared in-memory
    engine gives them one connection, which fails at random, so each thread here
    gets its own connection.

    Args:
        tmp_path: Pytest's temporary directory.

    Yields:
        The engine.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'artifacts.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner", username=_OWNER, title="t"))
        session.add(AgentConversationModel(id="chat-other", username=_OTHER, title="t"))
        session.commit()
    yield engine
    engine.dispose()


def make(store: ArtifactStore, username: str, conversation_id: str) -> str:
    """Create one artifact.

    Args:
        store: The store.
        username: The owner.
        conversation_id: The owner's chat.

    Returns:
        The artifact id.
    """
    return store.create(username, conversation_id=conversation_id, kind="markdown", title="t", content="x").id


def call(store: ArtifactStore, ids: list[str], username: str = _OWNER) -> Any:
    """Run the batch delete tool once.

    Args:
        store: The store.
        ids: The ids to delete.
        username: The chat's user.

    Returns:
        The tool result.
    """
    return asyncio.run(delete_artifacts_tool(store, username).acall(artifact_ids=ids))


def test_batch_delete_reports_each_id(engine: Engine) -> None:
    """The batch deletes the user's artifacts and reports a missing or foreign id as not found."""
    store = ArtifactStore(engine)
    first, second = make(store, _OWNER, "chat-owner"), make(store, _OWNER, "chat-owner")
    foreign = make(store, _OTHER, "chat-other")

    result = call(store, [first, second, first, foreign, "missing"])

    assert result == [
        {"id": first, "status": "deleted"},
        {"id": second, "status": "deleted"},
        {"id": foreign, "status": "not_found"},
        {"id": "missing", "status": "not_found"},
    ]
    for gone in (first, second):
        with pytest.raises(ArtifactNotFoundError):
            store.get(_OWNER, gone)
    assert store.get(_OTHER, foreign).id == foreign


def test_batch_delete_refuses_empty_and_too_many(engine: Engine) -> None:
    """An empty list or a list over the limit deletes nothing."""
    store = ArtifactStore(engine)
    kept = make(store, _OWNER, "chat-owner")

    assert call(store, ["  "]).startswith("Error")
    assert call(store, [kept] + [f"id-{n}" for n in range(MAX_BATCH_DELETE)]).startswith("Error")
    assert store.get(_OWNER, kept).id == kept


def test_deletes_are_artifact_tools_and_destructive() -> None:
    """The single delete is an artifact route; both deletes ask outside Yolo."""
    assert "delete_artifact" in _ARTIFACT_TOOLS
    for name in ("delete_artifact", DELETE_ARTIFACTS_TOOL):
        assert _needs_approval(name, "supervised")
        assert _needs_approval(name, "auto")
        assert not _needs_approval(name, "full_access")
