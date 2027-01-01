"""The terminal routes keep their database reads off the event loop."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...local import app_terminal
from ...local.tests import fake_wsl
from ...platform_compat import IS_WINDOWS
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


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_a_new_chats_shell_is_in_linux_while_the_engine_is_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A shell of Windows would not have the chat's folder or its CLIs."""
    fake_wsl.turn_on(monkeypatch, tmp_path)
    (tmp_path / "wsl.exe").write_text('#!/bin/sh\necho "linux shell: $*"\nexec cat\n')
    key = "draft-made-up"
    try:
        shell = await local_terminal._shell(key, "user", "user")
        async with asyncio.timeout(5):
            while "linux shell" not in app_terminal.screen_text(shell):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert "linux shell: -d Ubuntu --cd ~" in app_terminal.screen_text(shell)
    finally:
        await asyncio.to_thread(app_terminal.close, key)
