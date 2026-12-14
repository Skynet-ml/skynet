"""Tests that a setup chat's repository checkout box is charged and shown in the turn cost (SKY-945)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from ...billing.byok_vault import ProviderKeyVault
from ...config import settings
from ...i18n_en import ENGLISH_MESSAGES
from ...models import ModelConfig
from ...storage.models import Base
from ..auth import AuthenticatedUser, get_authenticated_user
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
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username: None)
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda engine, username, conversation_id: (None, None))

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

    def charge(engine: Engine, username: str, runner: object, *, settlement_key: str) -> int:
        """Record one charge.

        Args:
            engine: The wallet engine.
            username: The chat's owner.
            runner: The runner that the turn used.
            settlement_key: The charge's idempotency key.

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
    monkeypatch.setattr(agent_mod, "chat_command_tools", lambda *_args: (files_runner, ["tool"]))
    _post(engine, {"repository": "acme/shop"})
    assert turn["opened"] == []
    assert turn["charged"] == [files_runner]


def test_a_byok_only_account_cannot_start_a_managed_chat_turn(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, turn: dict[str, list[Any]]
) -> None:
    """Check that BYOK only refuses a hosted managed turn before any runner, model or charge (SKY-960)."""
    config = ModelConfig(name="openrouter/acme/agent", token_source="managed")
    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda store, user, model: model)
    monkeypatch.setattr(agent_mod, "route_agent_model", lambda picked: config)
    ProviderKeyVault(engine=engine).set_account_byok_only(_USER, True)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    res = TestClient(app).post(
        "/optimizations/generalist-agent",
        json={"user_message": "look", "chat_history": [], "wizard_state": {"repository": "acme/shop"}},
    )
    assert res.status_code == 400, res.text
    assert res.json()["detail"] == ENGLISH_MESSAGES["billing.byok_only_managed_model"].format(
        model="openrouter/acme/agent"
    )
    assert turn["opened"] == []
    assert turn["charged"] == []
