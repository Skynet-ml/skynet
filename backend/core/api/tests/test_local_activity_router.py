"""Tests for the route that tells the desktop app whether an agent works."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...local.chat_providers import kept_clis
from ...storage.models import AgentConversationModel, Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_activity
from ..routers.local_activity import create_local_activity_router

_USER = "local@skynet.local"


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch):
    """Build a client over the router and an in-memory database, in local mode.

    Args:
        monkeypatch: pytest's ``MonkeyPatch`` fixture.

    Returns:
        ``(client, engine)``.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(kept_clis, "kept", {})
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(create_local_activity_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    return TestClient(app), engine


@pytest.mark.parametrize(
    ("activity", "age", "working"),
    [("working", 5, True), ("working", 600, False), ("approval", 5, False), ("question", 5, False), (None, 5, False)],
)
def test_only_a_live_turn_that_needs_no_user_is_work(harness, activity: str | None, age: int, working: bool) -> None:
    """A dead turn and a turn that waits for the user let the Mac sleep.

    Args:
        harness: The client and its engine.
        activity: The chat's stored activity.
        age: Seconds since its last mark.
        working: The expected answer.
    """
    client, engine = harness
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id="c1",
                username=_USER,
                title="t",
                activity=activity,
                activity_at=datetime.now(UTC) - timedelta(seconds=age),
            )
        )
        session.commit()
    assert client.get("/local/agent-activity").json() == {"working": working}


def test_background_work_of_an_idle_chat_is_work(harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI with open background work counts between two turns.

    Args:
        harness: The client and its engine.
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
    """
    client, _ = harness
    entry = SimpleNamespace(provider_id="claude", owes=False, open_tasks=set(), schedules={}, wake=None)
    monkeypatch.setitem(kept_clis.kept, "s1", entry)
    assert client.get("/local/agent-activity").json() == {"working": False}
    entry.open_tasks.add("task-1")
    assert client.get("/local/agent-activity").json() == {"working": True}


def test_the_route_is_404_outside_local_mode(harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted deployment does not have the route.

    Args:
        harness: The client and its engine.
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    assert harness[0].get("/local/agent-activity").status_code == 404


def test_a_working_chat_of_the_engine_is_work(harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac stays awake while a CLI works in the engine.

    Args:
        harness: The client and its engine.
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
    """
    monkeypatch.setattr(local_activity, "any_working", AsyncMock(return_value=True))
    assert harness[0].get("/local/agent-activity").json() == {"working": True}


def test_only_the_local_user_follows_the_cards(harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stream opens for the chat's user, and another account gets the answer of an unknown chat.

    Args:
        harness: The client and its engine.
        monkeypatch: pytest's ``MonkeyPatch`` fixture.
    """

    @asynccontextmanager
    async def events(chat_id: str, *, after: int | None = None) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        """Give one card."""

        async def read() -> AsyncIterator[dict[str, Any]]:
            """Return the card, and the call that ended after the client's time."""
            yield {"event": "pending_approval", "data": {"id": "card"}}
            if after is not None:
                yield {"event": "tool_end", "data": {"id": "call"}, "at": after + 1}

        yield read()

    monkeypatch.setattr(
        local_activity,
        "get_chat_tools",
        lambda: SimpleNamespace(events=events, open_cards=lambda _: ["card"], decides=AsyncMock(return_value=True)),
    )
    monkeypatch.setattr(local_activity, "chat_summary", AsyncMock(return_value={"id": "c1"}))
    monkeypatch.setattr(settings, "local_user_email", _USER)
    path = "/local/engine/chats/c1/tool-events"
    opened = ': open\n\nevent: open_cards\ndata: {"ids": ["card"]}\n\n'
    assert harness[0].get(path).text == f'{opened}event: pending_approval\ndata: {{"id": "card"}}\n\n'
    assert harness[0].get(f"{path}?after=7").text.endswith('event: tool_end\ndata: {"id": "call", "at": 8}\n\n')
    gate = "/local/engine/chats/c1/tool-gate"
    assert harness[0].post(gate, json={"tool": "x.y"}).json() == {"decides": True}
    monkeypatch.setattr(settings, "local_user_email", "other@example.test")
    assert harness[0].get(path).status_code == 404
    assert harness[0].post(gate, json={"tool": "x.y"}).status_code == 404
