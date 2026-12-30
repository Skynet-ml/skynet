"""Tests for the routes that archive a chat and write its title again.

The title model is a fake; the routes, the ownership check and the database are real.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...constants import WAKE_MARK
from ...storage.models import AgentConversationModel, AgentMessageModel, Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers.chat_row_actions import _latest_talk, create_chat_row_actions_router

_SENT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def engine() -> Engine:
    """Return a database with one chat of Alice and one of Bob.

    Returns:
        The engine.
    """
    made = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(made)
    with Session(made) as session:
        session.add_all(
            AgentConversationModel(id=chat, username=user, title="old", updated_at=_SENT)
            for chat, user in (("mine", "alice"), ("other", "bob"))
        )
        session.flush()
        session.add_all(
            AgentMessageModel(conversation_id="mine", role=role, content=content, model=model)
            for role, content, model in (
                ("user", "fix the login", None),
                ("assistant", "done", "the/model"),
                ("user", WAKE_MARK, None),
                ("user", "now write the release notes", None),
            )
        )
        session.commit()
    return made


@pytest.fixture
def client(engine: Engine) -> TestClient:
    """Serve the routes to Alice.

    Args:
        engine: The database.

    Returns:
        The client.
    """
    app = FastAPI()
    app.include_router(create_chat_row_actions_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Any, exc: DomainError) -> JSONResponse:
        """Answer with the error's status, as the app does."""
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    return TestClient(app)


def _chat(engine: Engine, chat: str) -> AgentConversationModel:
    """Read a chat's row.

    Args:
        engine: The database.
        chat: The chat.

    Returns:
        The row, detached.
    """
    with Session(engine) as session:
        row = session.get(AgentConversationModel, chat)
        assert row is not None
        return row


def test_an_archived_chat_keeps_its_place_and_comes_back(client: TestClient, engine: Engine) -> None:
    """The archive time is after the last change, which does not move."""
    answer = client.put("/agent/conversations/mine/archive")
    assert answer.status_code == 200
    row = _chat(engine, "mine")
    assert row.archived_at is not None
    assert row.archived_at > row.updated_at
    assert row.updated_at.replace(tzinfo=UTC) == _SENT
    assert client.delete("/agent/conversations/mine/archive").json() == {"archived_at": None}
    assert _chat(engine, "mine").archived_at is None


@pytest.mark.parametrize(
    ("method", "path"),
    [("PUT", "archive"), ("DELETE", "archive"), ("POST", "title")],
)
def test_only_the_owner_reaches_a_chat(client: TestClient, engine: Engine, method: str, path: str) -> None:
    """A chat of somebody else and a missing chat change nothing."""
    assert client.request(method, f"/agent/conversations/other/{path}").status_code == 403
    assert client.request(method, f"/agent/conversations/gone/{path}").status_code == 404
    other = _chat(engine, "other")
    assert (other.archived_at, other.title) == (None, "old")


def test_a_new_title_comes_from_the_latest_messages(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model reads the talk in order, without the turn that Skynet started by itself."""
    asked: list[Any] = []
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda *_: None)
    monkeypatch.setattr(agent_mod, "meter_llm_run", lambda *_, **__: None)
    monkeypatch.setattr(agent_mod, "_next_prompt_lm", lambda _store, _user, model: (asked.append(model), None))
    monkeypatch.setattr(agent_mod, "write_chat_title", lambda _lm, text: asked.append(text) or "Release notes")
    # The fake above answers ``(None, None)``: a chat whose model has no small one keeps its title.
    assert client.post("/agent/conversations/mine/title").json() == {"title": ""}
    monkeypatch.setattr(agent_mod, "_next_prompt_lm", lambda _store, _user, model: (object(), None))
    assert client.post("/agent/conversations/mine/title").json() == {"title": "Release notes"}
    assert asked == ["the/model", "user: fix the login assistant: done user: now write the release notes"]
    row = _chat(engine, "mine")
    assert row.title == "Release notes"
    assert row.updated_at.replace(tzinfo=UTC) == _SENT


def test_the_latest_messages_win_when_not_all_fit() -> None:
    """Old messages drop out first, and each message is cut."""
    text = _latest_talk([("user", "new " * 300), *[("assistant", f"m{index} " + "x" * 390) for index in range(9)]])
    assert text.rstrip().endswith("new")
    assert "m0" in text
    assert "m8" not in text
    assert len(text) <= 1500
