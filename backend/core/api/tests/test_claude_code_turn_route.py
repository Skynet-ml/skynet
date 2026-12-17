"""Tests for the chat routes with a host CLI pick (SKY-1286).

A ``claude-code/<model>`` or ``codex-cli/<model>`` pick runs the turn on the
user's own CLI in the Mac app. It needs no Skynet balance, and the hosted app refuses it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from ...storage.models import Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers import local_runtime

_USER = "alice@example.com"
_PICK = "claude-code/claude-haiku-5-5"
_CODEX_PICK = "codex-cli/gpt-6.3-astra"


class _Store:
    """Job-store double exposing only the engine."""

    def __init__(self, engine: Engine) -> None:
        """Store the engine.

        Args:
            engine: The SQLite engine.
        """
        self.engine = engine


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Serve the chat router with a balance gate that always refuses.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Replaces the balance gate.

    Yields:
        The client.
    """

    def no_credit(job_store: object, username: str) -> None:
        """Refuse like an account with a zero balance.

        Args:
            job_store: Unused.
            username: Unused.

        Raises:
            DomainError: Always.
        """
        raise DomainError("billing.insufficient_funds", status=402)

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", no_credit)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    yield TestClient(app)
    engine.dispose()


def _turn(client: TestClient, pick: str = _PICK) -> Any:
    """Send one chat turn with a host CLI pick.

    Args:
        client: The test client.
        pick: The composer's model pick.

    Returns:
        The response.
    """
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": "ask", "model": pick}
    return client.post("/optimizations/generalist-agent", json=body)


@pytest.mark.parametrize("pick", [_PICK, _CODEX_PICK])
def test_the_hosted_app_refuses_a_host_cli_pick(client: TestClient, monkeypatch: pytest.MonkeyPatch, pick: str) -> None:
    """Outside the Mac app a ``claude-code/`` or ``codex-cli/`` pick is an unknown model.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode off.
        pick: The host CLI pick.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", False)
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username: None)
    response = _turn(client, pick)
    assert response.status_code == 422
    assert "unknown_model" in response.text


@pytest.mark.parametrize("pick", [_PICK, _CODEX_PICK])
def test_a_mac_app_turn_needs_no_balance_and_meters_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, pick: str
) -> None:
    """With a zero balance the turn still runs on the CLI pick, and nothing is metered.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on and records the turn.
        pick: The host CLI pick.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    seen: list[dict[str, Any]] = []
    metered: list[Any] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": pick}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    monkeypatch.setattr(agent_mod, "meter_llm_run", lambda engine, username, lms, **kwargs: metered.append(lms))
    response = _turn(client, pick)
    assert response.status_code == 200
    assert "insufficient_funds" not in response.text
    assert [call["model_config"].name for call in seen] == [pick]
    assert all(lm is None for lms in metered for lm in lms)


def test_compact_refuses_a_claude_code_pick(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """``/compact`` would be a Skynet model call, so a Claude Code chat cannot use it.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    response = client.post(
        "/optimizations/generalist-agent/compact",
        json={"chat_history": [{"role": "user", "content": "a"}], "model": _PICK},
    )
    assert response.status_code == 422


def test_the_host_cli_models_route_lists_the_signed_in_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app route returns the host CLI rows, and the hosted app has no such route.

    Args:
        monkeypatch: Sets the mode and the CLI rows.
    """
    rows = [{"value": _PICK, "label": "Haiku"}, {"value": _CODEX_PICK, "label": "GPT-6.3 Astra"}]
    monkeypatch.setattr(local_runtime.host_cli, "host_cli_models", lambda: rows)
    app = FastAPI()
    app.include_router(local_runtime.create_local_runtime_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    monkeypatch.setattr(local_runtime.settings, "local_mode", True)
    assert TestClient(app).get("/local/host-cli/models").json() == {"models": rows}
    monkeypatch.setattr(local_runtime.settings, "local_mode", False)
    assert TestClient(app).get("/local/host-cli/models").status_code == 404
