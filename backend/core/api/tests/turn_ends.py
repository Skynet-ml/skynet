"""Shared check that no end of a chat turn leaves a task that nobody awaits, cancels or reads.

``quiet_background`` checks any code. ``install_waiting_turn`` makes the real
``run_generalist_agent`` run a turn on a fake Pi process or on a fake host CLI.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import os
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED
from ...local.chat_providers import registry
from ...local.chat_providers.base import ProviderEvent, SessionConfig, TextDelta, TurnCompleted
from ...models import ModelConfig
from ...service_gateway.agents import command_groups, generalist, pi_bridge
from ...service_gateway.agents.cli_turn import run_host_cli_turn
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.agent_history import create_agent_history_router

TURN_KINDS = ("managed", "byok", "cli")
TURN_ERROR = "the fake model failed"

# It ends the turn as the ``end`` file says. Until then it is silent after its first text, or it talks.
_FAKE_PI = """
import json, pathlib, sys, time
end = pathlib.Path(sys.argv[1])
sys.stdin.readline()
print(json.dumps({"type": "text"}), flush=True)
while not end.exists():
    time.sleep(0.02)
    if sys.argv[3] == "talks":
        print(json.dumps({"type": "text"}), flush=True)
if end.read_text() == "error":
    print(json.dumps({"type": "response", "success": False, "command": "prompt", "error": sys.argv[2]}), flush=True)
else:
    print(json.dumps({"type": "settled"}), flush=True)
time.sleep(60)
"""


def crash_app(*pids: int) -> None:
    """Leave the crash record as a backend that dies now does, and start the app again.

    Args:
        pids: Processes that the backend started and that the test kept out of the record.
    """
    for pid in pids:
        command_groups.remember(pid)
    assert command_groups._own_folder is not None
    # The kernel drops a dead process's lock.
    os.close(command_groups._own_folder[1])
    command_groups._own_folder = None
    command_groups.sweep_crashed()


def fork_chat(engine: Engine, chat: str, user_turns: int = 1) -> str:
    """Fork a chat through the real route, as its owner.

    Args:
        engine: The chat database.
        chat: The chat.
        user_turns: How many of its user turns the fork keeps.

    Returns:
        The fork's id.
    """
    with Session(engine) as session:
        owner = session.get_one(AgentConversationModel, chat).username
    app = FastAPI()
    app.include_router(create_agent_history_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=owner, role="user", groups=())
    reply = TestClient(app).post(f"/agent/conversations/{chat}/fork", json={"user_turns": user_turns})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


@contextlib.asynccontextmanager
async def quiet_background(caplog: pytest.LogCaptureFixture) -> AsyncGenerator[list[str]]:
    """Fail when the block leaves a lost task, or logs an ERROR that the test does not expect.

    asyncio reports a lost task ("Task exception was never retrieved", "Task was
    destroyed but it is pending!") only when Python collects it, so this collects.

    Args:
        caplog: Records the logs.

    Yields:
        The list of ERROR messages that the block must log. The test fills it.
    """
    loop = asyncio.get_running_loop()
    lost: list[str] = []
    before = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: lost.append(f"{context['message']}: {context}"))
    caplog.clear()
    expected: list[str] = []
    try:
        yield expected
        for _ in range(3):
            await asyncio.sleep(0.05)
            gc.collect()
    finally:
        loop.set_exception_handler(before)
    assert lost == []
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == expected


class _Translator:
    """Reads the fake Pi's records."""

    settled = False
    error = None

    def __init__(self, emit: Callable[[dict[str, Any]], None]) -> None:
        """Bind the translator to the turn's stream.

        Args:
            emit: The SSE emitter.
        """
        self._emit = emit

    def feed(self, record: dict[str, Any]) -> None:
        """Turn one record into an event.

        Args:
            record: The record.
        """
        if record["type"] == "settled":
            self.settled = True
        else:
            self._emit({"event": "message_patch", "data": {"chunk": "partial"}})


class _Cli:
    """A host CLI, as its own factory and session."""

    provider_id = "fake"
    label = "Fake CLI"
    binary = "fake"
    capabilities: frozenset[str] = frozenset()

    def __init__(self, end: Path, talks: bool) -> None:
        """Bind the CLI to the file that ends its turn.

        Args:
            end: The file.
            talks: Whether it goes on after its first text.
        """
        self._end = end
        self._talks = talks

    def available(self) -> bool:
        """Report the CLI as installed.

        Returns:
            True.
        """
        return True

    def create(self) -> _Cli:
        """Start a session.

        Returns:
            The session.
        """
        return self

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Answer until the turn's end.

        Args:
            config: The session config.
            prompt: The user message.

        Yields:
            The events.
        """
        yield TextDelta("partial ")
        while not self._end.exists():
            await asyncio.sleep(0.02)
            if self._talks:
                yield TextDelta("partial ")
        failed = self._end.read_text() == "error"
        yield TurnCompleted(None, "error" if failed else "end_turn", TURN_ERROR if failed else None)

    async def interrupt(self) -> None:
        """Do nothing: the cancel ends the turn."""

    async def close(self) -> None:
        """Do nothing: the session has no process."""


def install_waiting_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, on_text: Callable[[], None], *, talks: bool
) -> tuple[Callable[..., AsyncIterator[dict[str, Any]]], Callable[[str], object]]:
    """Fake only the model side of ``run_generalist_agent``.

    Args:
        monkeypatch: Replaces the model side.
        tmp_path: Holds the fake's files.
        kind: One of ``TURN_KINDS``.
        on_text: Runs at each part of the reply.
        talks: Whether the reply goes on after its first part.

    Returns:
        ``run_generalist_agent`` for a turn of this kind, and a function that
        ends the turn from the model side, with "normal" or "error".
    """
    end = tmp_path / "end"
    script = tmp_path / "fake_pi.py"
    script.write_text(_FAKE_PI)
    handlers: Any = SimpleNamespace(tool_specs=list)

    async def drive(*, emit: Callable[[dict[str, Any]], None], **_kwargs: Any) -> str:
        """Run the turn's process.

        Args:
            emit: The SSE emitter.
            **_kwargs: Unused.

        Returns:
            The reply.
        """

        def send(event: dict[str, Any]) -> None:
            """Emit one event.

            Args:
                event: The event.
            """
            emit(event)
            if event["event"] == "message_patch":
                on_text()

        if kind != "cli":
            translator: Any = _Translator(send)
            await pi_bridge.run_pi_turn(binary="pi", handlers=handlers, translator=translator, prompt="hi")
            return "reply"
        signature: Any = SimpleNamespace(tools={}, owed=None)
        approve: Any = None
        return await run_host_cli_turn(
            signature,
            model="fake/m1",
            cwd=tmp_path,
            mode=generalist.ChatMode.FULL_ACCESS,
            system_prompt="",
            history=[],
            fields={"user_message": "hi"},
            state_file=None,
            emit=send,
            approve=approve,
        )

    source = TOKEN_SOURCE_BYOK if kind == "byok" else TOKEN_SOURCE_MANAGED
    config = ModelConfig(name="fake/m1") if kind == "cli" else ModelConfig(name="openai/m1", token_source=source)
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": _Cli(end, talks)} if kind == "cli" else {})
    monkeypatch.setattr(pi_bridge, "pi_available", lambda _binary: True)
    monkeypatch.setattr(
        pi_bridge,
        "pi_command",
        lambda *_args, **_kwargs: [sys.executable, str(script), str(end), TURN_ERROR, "talks" if talks else ""],
    )
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    monkeypatch.setattr(generalist, "build_turn_lm", lambda _config: SimpleNamespace(token_source=source))
    real = generalist.run_generalist_agent

    def run(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Start the turn on the fake model.

        Args:
            **kwargs: The caller's arguments.

        Returns:
            The turn's events.
        """
        arguments: dict[str, Any] = {**kwargs, "model_config": config}
        return real(**arguments)

    return run, end.write_text
