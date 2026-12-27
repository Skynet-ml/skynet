"""Tests for the caller-scoped agent-instructions endpoints."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...storage.models import Base, UserModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.agent_instructions import (
    AGENT_INSTRUCTIONS_MAX,
    create_agent_instructions_router,
    load_agent_instructions,
)

_USER = "writer@example.com"
_PATH = "/account/agent-instructions"


def _harness(*, with_row: bool = True) -> tuple[TestClient, Engine]:
    """Build an authenticated client over an in-memory database.

    Args:
        with_row: Whether the caller already has an account row.

    Returns:
        Client and shared SQLAlchemy engine.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    if with_row:
        with Session(engine) as session:
            session.add(UserModel(email=_USER, name="Writer", password_hash="x"))
            session.add(UserModel(email="other@example.com", name="Other", password_hash="x"))
            session.commit()
    app = FastAPI()
    app.include_router(create_agent_instructions_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_USER,
        role="user",
        groups=(),
    )
    return TestClient(app), engine


def test_default_is_empty_and_a_read_writes_nothing() -> None:
    """An identity without a row reads the empty text and gets no row."""
    client, engine = _harness(with_row=False)

    assert client.get(_PATH).json() == {"instructions": ""}
    with Session(engine) as session:
        assert session.get(UserModel, _USER) is None


def test_put_stores_the_trimmed_text_for_the_caller_only() -> None:
    """A write trims the text and leaves the other accounts alone."""
    client, engine = _harness()

    assert client.put(_PATH, json={"instructions": "  Answer in short.\n"}).json() == {
        "instructions": "Answer in short."
    }
    assert client.get(_PATH).json() == {"instructions": "Answer in short."}
    assert load_agent_instructions(engine, _USER) == "Answer in short."
    assert load_agent_instructions(engine, "other@example.com") == ""


def test_put_creates_the_row_and_an_empty_text_clears_it() -> None:
    """A first write creates the row; a blank write stores NULL."""
    client, engine = _harness(with_row=False)

    assert client.put(_PATH, json={"instructions": "Use tabs."}).status_code == 200
    assert client.put(_PATH, json={"instructions": "   "}).json() == {"instructions": ""}
    with Session(engine) as session:
        user = session.get(UserModel, _USER)
        assert user is not None
        assert user.agent_instructions is None


def test_put_refuses_a_text_over_the_limit() -> None:
    """The limit counts the trimmed text."""
    client, _ = _harness()

    fits = "x" * AGENT_INSTRUCTIONS_MAX
    assert client.put(_PATH, json={"instructions": f" {fits} "}).status_code == 200
    assert client.put(_PATH, json={"instructions": fits + "x"}).status_code == 422
    assert client.get(_PATH).json() == {"instructions": fits}
