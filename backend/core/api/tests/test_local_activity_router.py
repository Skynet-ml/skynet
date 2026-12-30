"""Tests for the route that tells the desktop app whether an agent works."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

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
