"""The chat route journals a CLI turn, and the app continues only the turn that a restart cut."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine

from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...service_gateway.agents.chat_stop import stop_turn
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE
from ...storage.models import Base
from ...worker import chat_restart
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import generalist_agent as agent_mod

_PICK = "claude-code/claude-haiku-5-5"


class _Store:
    """Job-store double exposing only the engine."""

    def __init__(self, engine: Any) -> None:
        """Store the engine.

        Args:
            engine: The SQLite engine.
        """
        self.engine = engine


@pytest.mark.parametrize("ending", ["cut", "limit", "stop"])
async def test_only_a_cut_turn_continues_and_only_once(
    ending: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A usage limit and a user stop end the work, so the app sends no message after its restart.

    Args:
        ending: How the first turn ends.
        tmp_path: The database and the state folder.
        monkeypatch: Turns the Mac app mode on and replaces the CLI turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    continuer = chat_restart.RestartContinuer(engine)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine), restart_continuer=continuer))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("alice@example.com", "user", ())
    messages: list[str] = []
    journal: list[tuple[Path, str]] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Run the CLI's part of a turn.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        messages.append(kwargs["user_message"])
        if len(messages) == 1:
            journal.extend((path, path.read_text()) for path in chat_restart._journal().glob("*.json"))
            if ending == "limit":
                yield {"event": "error", "data": {"error": "You have hit your usage limit."}}
                return
            if ending == "stop":
                assert stop_turn("alice@example.com", "steer-key-0001")
                await asyncio.sleep(1)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    # The chat engine takes the cut chats of its own CLIs. This is the path of a CLI that it does not have.
    monkeypatch.setattr(agent_mod, "open_backend_turn", AsyncMock(return_value=None))
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": "ask", "model": _PICK}
    body["steer_key"] = "steer-key-0001"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        await http.post("/optimizations/generalist-agent", json=body)
    [(path, entry)] = journal
    assert not path.exists()
    if ending == "cut":
        # A crash leaves the file behind.
        path.write_text(entry)
        noted = json.loads(entry)
        assert noted["options"]["trust_mode"] == "supervised"
        assert "hi" not in noted["options"].values()
        session = local_workspace(noted["conversation_id"]) / CLI_SESSION_FILE
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_text(json.dumps({"provider": "claude-code", "resume_id": "s1"}))
    for _ in range(2):
        continuer.start()
        if continuer._task is not None:
            await continuer._task
    assert messages == (["hi", chat_restart.CONTINUE_PROMPT] if ending == "cut" else ["hi"])
    engine.dispose()
