"""Tests for the chat tools that delete artifacts."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import Engine

from core.service_gateway.agents.artifact_manage import (
    DELETE_ARTIFACTS_TOOL,
    MAX_BATCH_DELETE,
    delete_artifacts_tool,
)
from core.service_gateway.agents.generalist import _ARTIFACT_TOOLS, _needs_approval
from core.storage.artifacts import ArtifactNotFoundError, ArtifactStore
from core.storage.tests.test_artifacts_store import _OTHER, _OWNER, engine  # noqa: F401 - fixture re-export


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


def test_batch_delete_reports_each_id(engine: Engine) -> None:  # noqa: F811 - fixture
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


def test_batch_delete_refuses_empty_and_too_many(engine: Engine) -> None:  # noqa: F811 - fixture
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
        assert _needs_approval(name, "ask")
        assert _needs_approval(name, "auto_safe")
        assert not _needs_approval(name, "yolo")
