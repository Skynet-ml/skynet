"""Tests that a chat's repository box is charged and shown in the turn cost (SKY-945, SKY-1403)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, Mock

import dspy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...config import settings
from ...models import ModelConfig
from ...service_gateway.agents import generalist, pi_react, web_skills
from ...service_gateway.tests.test_pi_react import _simulated_pi
from ...service_gateway.tests.test_workspace_tools import _FakeSession, _mcp_tool, _ScriptedLM
from ...storage.models import AgentConversationModel, Base, ChatShareGrantModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod

_USER = "alice@example.com"
_RUNNER = object()


class _Store:
    """Job-store double exposing only the engine."""

    def __init__(self, engine: Engine) -> None:
        """Store the engine.

        Args:
            engine: The SQLite engine.
        """
        self.engine = engine


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Build a file-backed SQLite engine with the app tables.

    Args:
        tmp_path: Pytest per-test temporary directory.

    Yields:
        The engine.
    """
    db = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(db)
    yield db
    db.dispose()


@pytest.fixture
def turn(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Run each turn as one reply, and record the runners made and the charges.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The ``opened`` runner requests and the ``charged`` runners.
    """
    seen: dict[str, list[Any]] = {"opened": [], "charged": []}
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username, **_: None)
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda *_args, **_options: (None, None))

    def chat_runner(engine: Engine, username: str, conversation_id: str) -> object:
        """Record the request and give the stand-in runner.

        Args:
            engine: The wallet engine.
            username: The chat's owner.
            conversation_id: The chat.

        Returns:
            The stand-in runner.
        """
        seen["opened"].append((username, conversation_id))
        return _RUNNER

    def charge(runner: object) -> int:
        """Record one charge.

        Args:
            runner: The runner that the turn used.

        Returns:
            Seven cents.
        """
        seen["charged"].append(runner)
        return 7

    async def reply(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Give a one-reply turn.

        Args:
            **_kwargs: The agent's arguments.

        Yields:
            The turn's events.
        """
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    monkeypatch.setattr(agent_mod, "chat_runner", chat_runner)
    monkeypatch.setattr(agent_mod, "charge_chat_sandbox", charge)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", reply)
    return seen


def _post(engine: Engine, wizard_state: dict[str, Any]) -> list[str]:
    """Send one turn of a new setup chat.

    A plain chat drops the browser's repository and uses its stored binding,
    so the turn names a setup screen to keep the repository it sends.

    Args:
        engine: The SQLite engine behind the store.
        wizard_state: The turn's wizard state, without its screen.

    Returns:
        The response's event blocks.
    """
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    res = TestClient(app).post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "look",
            "chat_history": [],
            "wizard_state": {"wizard_screen": "brief", **wizard_state},
            "trust_mode": "ask",
        },
    )
    assert res.status_code == 200, res.text
    return [block for block in res.text.split("\n\n") if block.startswith("event: ")]


def _data(block: str) -> dict[str, Any]:
    """Parse one event block's data.

    Args:
        block: The event block.

    Returns:
        The parsed data.
    """
    return json.loads(block.split("data: ", 1)[1])


def test_a_repository_chat_charges_its_box_and_shows_the_cost(engine: Engine, turn: dict[str, list[Any]]) -> None:
    """Check that a chat with only a repository opens its runner, charges it once, and shows the cents."""
    events = _post(engine, {"repository": "acme/shop"})
    conversation_id = _data(next(b for b in events if b.startswith("event: conversation_meta")))["conversation_id"]
    assert turn["opened"] == [(_USER, conversation_id)]
    assert turn["charged"] == [_RUNNER]
    done = _data(next(b for b in events if b.startswith("event: done")))
    assert events[-1].startswith("event: turn_stats")
    assert _data(events[-1])["stats"]["cents"] == (done["stats"].get("cents") or 0) + 7


@pytest.mark.parametrize("wizard_state", [{}, {"repository": "acme/shop", "repo_provider": "gitlab"}])
def test_a_chat_with_no_github_repository_opens_no_box(
    engine: Engine, turn: dict[str, list[Any]], wizard_state: dict[str, Any]
) -> None:
    """Check that a chat with no GitHub repository and no file makes no runner and pays nothing."""
    _post(engine, wizard_state)
    assert turn["opened"] == []
    assert turn["charged"] == []


def test_the_mac_app_opens_no_box_for_the_checkout(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, turn: dict[str, list[Any]]
) -> None:
    """Check that the Mac app's turn makes no runner up front, so no workspace opens for a charge it never takes."""
    monkeypatch.setattr(settings, "local_mode", True)
    # Without this pin the route depends on the saved keys, and a machine with none gets a managed model that local mode refuses.
    config = ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5", token_source="byok", byok_provider="openrouter")
    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda store, user, model: model)
    monkeypatch.setattr(agent_mod, "route_local_byok_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_mod, "route_agent_model", lambda picked: config)
    _post(engine, {"repository": "acme/shop"})
    assert turn["opened"] == []


def test_a_chat_with_files_keeps_its_own_runner(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, turn: dict[str, list[Any]]
) -> None:
    """Check that a chat with attached files charges the files' runner and asks for no second one."""
    files_runner = object()
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda *_args, **_options: (files_runner, ["tool"]))
    _post(engine, {"repository": "acme/shop"})
    assert turn["opened"] == []
    assert turn["charged"] == [files_runner]


@pytest.mark.parametrize("source", ["managed", "byok"])
@pytest.mark.parametrize("failed", [False, True])
def test_a_plain_repository_chat_charges_its_box_once(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    turn: dict[str, list[Any]],
    source: Literal["managed", "byok"],
    failed: bool,
) -> None:
    """Check that a plain chat pays its box once a turn, on its stored repository, with both model sources and after a failure."""
    config = ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5", token_source=source, byok_provider="openrouter")
    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda store, user, model: model)
    monkeypatch.setattr(agent_mod, "route_local_byok_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_mod, "route_agent_model", lambda picked: config)
    states: list[dict[str, Any]] = []

    async def reply(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the environment, then answer or fail.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The turn's events.

        Raises:
            RuntimeError: When the turn fails.
        """
        states.append(kwargs["wizard_state"])
        if failed:
            raise RuntimeError("the model stopped")
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", reply)
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id="chat-1", username=_USER, repo_provider="github", repository="acme/shop", repo_branch="dev"
            )
        )
        session.commit()
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    TestClient(app, raise_server_exceptions=False).post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "run the tests",
            "chat_history": [],
            "conversation_id": "chat-1",
            # The browser cannot pick a repository that the chat did not store.
            "wizard_state": {"repository": "other/private"},
            "trust_mode": "ask",
        },
    )
    assert [(s["repository"], s["repo_branch"]) for s in states] == [("acme/shop", "dev")]
    assert turn["opened"] == [(_USER, "chat-1")]
    assert turn["charged"] == [_RUNNER]


@pytest.mark.parametrize("cause", ["connectors.unreachable", "connectors.rejected"])
def test_an_outage_of_the_token_refresh_is_not_a_missing_link(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, turn: dict[str, list[Any]], cause: str
) -> None:
    """Check that the agent sees GitHub's outage, and a dead link only when GitHub refused the refresh."""
    seen: list[str | None] = []

    def expired(*_args: Any) -> None:
        """Fail as a stale link does.

        Raises:
            DomainError: Always.
        """
        failed = DomainError(cause, status=502, provider="GitHub")
        raise DomainError("connectors.expired", status=409, provider="GitHub") from failed

    async def reply(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record what the agent gets for the token.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The turn's events.
        """
        try:
            seen.append(kwargs["github_token"]())
        except DomainError as error:
            seen.append(error.code)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "test-model"}}

    monkeypatch.setattr(agent_mod, "connector_secret", expired)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", reply)
    _post(engine, {"repository": "acme/shop"})
    assert seen == [cause if cause == "connectors.unreachable" else "connectors.expired"]


def _plain_turn(engine: Engine, wizard_state: dict[str, Any] | None = None, conversation_id: str | None = None) -> str:
    """Send one turn of a plain chat.

    Args:
        engine: The SQLite engine behind the store.
        wizard_state: The turn's wizard state.
        conversation_id: The chat, or None for a new one.

    Returns:
        The event stream.
    """
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    res = TestClient(app).post(
        "/optimizations/generalist-agent",
        json={
            "user_message": "hi",
            "chat_history": [],
            "wizard_state": wizard_state or {},
            "trust_mode": "ask",
            "conversation_id": conversation_id,
        },
    )
    assert res.status_code == 200, res.text
    return res.text


def _store_skill(engine: Engine, username: str, *, script: bool) -> None:
    """Store the skill ``greet``.

    Args:
        engine: The SQLite engine.
        username: Its account.
        script: Whether it has a script.
    """
    files = [("greet/SKILL.md", b"---\ndescription: Greets people\n---\nSay hello to the crew.")]
    files += [("greet/hi.sh", b"echo hi\n")] if script else []
    web_skills.store_skill(engine, username, web_skills.read_upload(files), written_by="web")


@pytest.mark.parametrize(
    ("username", "script", "wizard_state", "charged"),
    [
        (_USER, True, {}, [_RUNNER]),
        (_USER, False, {}, []),
        ("bob@example.com", True, {}, []),
        (_USER, True, {"wizard_screen": "brief"}, []),
    ],
    ids=["own script", "one file", "another account", "setup chat"],
)
def test_a_chat_charges_its_box_when_only_a_skill_needs_it(
    engine: Engine,
    turn: dict[str, list[Any]],
    username: str,
    script: bool,
    wizard_state: dict[str, Any],
    charged: list[object],
) -> None:
    """Check that only a skill with files of the chat's owner gives a plain chat its runner (SKY-1404)."""
    _store_skill(engine, username, script=script)
    _plain_turn(engine, wizard_state)
    assert turn["charged"] == charged


def test_a_guests_turn_opens_no_box_for_the_owners_skill(engine: Engine, turn: dict[str, list[Any]]) -> None:
    """Check an editor in a shared chat whose owner has a skill with a script (SKY-1404)."""
    _store_skill(engine, "bob@example.com", script=True)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-1", username="bob@example.com", title="Shared"))
        session.flush()
        session.add(
            ChatShareGrantModel(
                conversation_id="chat-1", grantee_username=_USER, role="editor", created_by="bob@example.com"
            )
        )
        session.commit()
    _plain_turn(engine, conversation_id="chat-1")
    assert turn == {"opened": [], "charged": []}


@pytest.mark.parametrize("source", ["managed", "byok"])
def test_an_account_skill_loads_with_both_model_sources(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    turn: dict[str, list[Any]],
    source: Literal["managed", "byok"],
) -> None:
    """Check a whole turn, from the route to the model: the skill is listed, and the tool gives its text (SKY-1404)."""
    config = ModelConfig(name="openrouter/anthropic/claude-sonnet-4.5", token_source=source, byok_provider="openrouter")
    lm = _ScriptedLM([("Skill", {"skill": "greet"}), ("submit", {"assistant_message": "Hello, crew."})])
    built: list[str | None] = []
    summaries = Mock(next_label=AsyncMock(return_value=False))

    def build(given: ModelConfig) -> _ScriptedLM:
        """Give the scripted model.

        Args:
            given: The turn's model.

        Returns:
            The model.
        """
        built.append(given.token_source)
        return lm

    @asynccontextmanager
    async def session(_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_FakeSession]:
        """Stand in for the Skynet MCP server.

        Args:
            auth_header: Ignored.

        Yields:
            A session with one tool.
        """
        yield _FakeSession(["update_wizard_state"])

    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda store, user, model: model)
    monkeypatch.setattr(agent_mod, "route_local_byok_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_mod, "route_agent_model", lambda picked: config)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", generalist.run_generalist_agent)
    monkeypatch.setattr(generalist, "build_turn_lm", build)
    monkeypatch.setattr(generalist, "_thinking_summaries", lambda *_args: summaries)
    monkeypatch.setattr(generalist, "_mcp_session", session)
    monkeypatch.setattr(dspy.Tool, "from_mcp_tool", staticmethod(_mcp_tool))
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    _store_skill(engine, _USER, script=False)
    events = _plain_turn(engine)
    assert "Hello, crew." in events
    assert built == [source]
    assert "- greet: Greets people" in str(lm.requests[0]["messages"])
    assert "Say hello to the crew." in str(lm.requests[1]["messages"])
