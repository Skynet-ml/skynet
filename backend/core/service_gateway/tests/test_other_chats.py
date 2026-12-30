"""Tests of the tools that reach the user's other chats."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...constants import WAKE_MARK
from ...storage.models import AgentConversationModel, AgentMessageModel, Base
from ..agents import generalist, other_chats

_DAY = datetime(2026, 5, 1, tzinfo=UTC)


@pytest.fixture
def engine() -> Engine:
    """Build a database with two chats of Alice and one of Bob.

    Returns:
        The database.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for index, (chat, owner, title) in enumerate(
            [("a1", "alice", "Parser"), ("a2", "alice", "Release"), ("b1", "bob", "Parser of Bob")]
        ):
            at = _DAY + timedelta(hours=index)
            session.add(AgentConversationModel(id=chat, username=owner, title=title, created_at=at, updated_at=at))
        session.flush()
        for text in ("one", "two", WAKE_MARK, "three 100%"):
            session.add(AgentMessageModel(conversation_id="a1", role="user", content=text, created_at=_DAY))
        session.add(AgentMessageModel(conversation_id="b1", role="user", content="three of Bob", created_at=_DAY))
        session.commit()
    return engine


def test_find_lists_only_the_users_chats(engine: Engine) -> None:
    """The newest chat comes first, a search reads titles and messages, and Bob's chat never shows."""
    assert [chat["id"] for chat in other_chats.find_chats(engine, "alice")] == ["a2", "a1"]
    assert [chat["id"] for chat in other_chats.find_chats(engine, "alice", "parser")] == ["a1"]
    assert [chat["id"] for chat in other_chats.find_chats(engine, "alice", "THREE")] == ["a1"]
    assert other_chats.find_chats(engine, "alice", "%o%") == []
    assert len(other_chats.find_chats(engine, "alice", limit=0)) == 1


def test_read_pages_back_and_hides_other_users(engine: Engine) -> None:
    """A page holds the newest messages in order, and another user's chat reads as unknown."""
    page = other_chats.read_chat(engine, "alice", "a1", limit=2)
    assert ([row["text"] for row in page["messages"]], page["has_more"]) == (["two", "three 100%"], True)
    older = other_chats.read_chat(engine, "alice", "a1", before_id=page["messages"][0]["id"])
    assert ([row["text"] for row in older["messages"]], older["has_more"]) == (["one"], False)
    assert other_chats.read_chat(engine, "alice", "b1") == other_chats.read_chat(engine, "alice", "none")


def test_read_cuts_a_long_message(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """One page stays inside its size.

    Args:
        engine: The database.
        monkeypatch: Makes the page small.
    """
    monkeypatch.setattr(other_chats, "PAGE_CHARS", 5)
    page = other_chats.read_chat(engine, "alice", "a1")
    assert [(row["text"], row["cut"]) for row in page["messages"]] == [("three", True)]
    assert page["has_more"] is True


async def test_update_changes_only_the_users_chat(engine: Engine) -> None:
    """Rename, pin and archive work on an own chat; a rename keeps it archived; Bob's chat stays."""
    change = next(
        tool
        for tool in other_chats.other_chat_tools(engine, "alice", "a2")
        if tool.name == other_chats.UPDATE_CHAT_TOOL
    )
    changed = await change.acall(chat_id="a1", title=" New \n name ", pinned=True, archived=True)
    assert (changed["title"], changed["pinned"], changed["archived"]) == ("New name", True, True)
    assert (await change.acall(chat_id="a1", title="Again"))["archived"] is True
    assert (await change.acall(chat_id="a1", archived=False))["archived"] is False
    assert (await change.acall(title="This one"))["id"] == "a2"
    assert "error" in await change.acall(archived=True)
    assert "error" in await change.acall(chat_id="b1", title="Mine")
    assert [chat["title"] for chat in other_chats.find_chats(engine, "bob")] == ["Parser of Bob"]


def test_the_change_asks_in_supervised_and_no_subagent_gets_it() -> None:
    """The reads ask in no mode and work in plan mode; the change asks and stays with the parent."""
    reads = {other_chats.FIND_CHATS_TOOL, other_chats.READ_CHAT_TOOL}
    assert reads <= generalist._PLAN_READ_TOOLS
    assert not reads & (generalist._SAFE_MUTATIONS | generalist._DESTRUCTIVE_TOOLS)
    assert other_chats.UPDATE_CHAT_TOOL in generalist._SAFE_MUTATIONS
    assert other_chats.UPDATE_CHAT_TOOL in generalist.SUBAGENT_EXCLUDED_TOOLS
    assert other_chats.UPDATE_CHAT_TOOL not in generalist._PLAN_READ_TOOLS
