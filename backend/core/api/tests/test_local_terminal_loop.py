"""The terminal routes keep their database reads off the event loop."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ..auth import get_authenticated_user
from ..routers import local_terminal
from ..routers.local_terminal import require_local_mode


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/local/terminal/chat-1", None),
        ("GET", "/local/terminal/chat-1/output", None),
        ("POST", "/local/terminal/chat-1/run", {"command": "true"}),
        ("POST", "/agent/terminal/write", {"conversation_id": "chat-1", "data": "x"}),
        ("POST", "/agent/terminal/read", {"conversation_id": "chat-1"}),
        ("POST", "/agent/terminal/run", {"conversation_id": "chat-1", "command": "true"}),
        ("POST", "/agent/terminal/stop", {"conversation_id": "chat-1"}),
    ],
)
def test_the_owner_check_does_not_block_the_loop(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: dict[str, Any] | None
) -> None:
    """Each async route reads the chat's owner in a thread, so a slow database stops no other request."""
    on_loop: list[bool] = []

    def owns_chat(*_: Any) -> bool:
        """Note the thread, and refuse the chat so that no shell starts."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        return False

    monkeypatch.setattr(local_terminal, "owns_chat", owns_chat)
    app = FastAPI()
    app.include_router(local_terminal.create_local_terminal_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: SimpleNamespace(username="u")
    app.dependency_overrides[require_local_mode] = lambda: None
    with TestClient(app) as client:
        client.request(method, path, json=body)
    assert on_loop == [False]
