"""Tests for the engine's terminal in the Terminal tab and in the agent's terminal tools."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from ....api.auth import get_authenticated_user
from ....api.routers import local_terminal
from ....api.routers.local_runtime import require_local_mode
from ....config import settings
from ....storage.models import Base
from ... import app_terminal
from .. import terminal as terminal_mod
from .. import turns as turns_mod
from ..client import T3DisconnectedError

_CHAT = "engine-chat"


class FakeEngine:
    """The engine and its client: one shell for each terminal, which repeats what it gets."""

    def __init__(self) -> None:
        """Start with no terminal."""
        self.state = "ready"
        self.history: dict[tuple[str, str], str] = {}
        self.views: dict[str, tuple[tuple[str, str], asyncio.Queue[dict[str, Any] | None]]] = {}
        self.opened: list[dict[str, Any]] = []
        self.calls: list[tuple[Any, ...]] = []

    def status(self) -> dict[str, str | None]:
        """Return the engine's state."""
        return {"state": self.state, "message": None}

    def client(self) -> FakeEngine:
        """Return the client.

        Returns:
            This object.

        Raises:
            T3DisconnectedError: The engine does not run.
        """
        if self.state != "ready":
            raise T3DisconnectedError("disconnected", "The engine is off.")
        return self

    async def call(self, group: str, method: str) -> list[dict[str, Any]]:
        """Answer the only plain call of these tests, the list of the chats.

        Args:
            group: ``threads``.
            method: ``list``.

        Returns:
            One chat that no record of Skynet names.
        """
        assert (group, method) == ("threads", "list")
        return [{"id": "imported"}]

    @asynccontextmanager
    async def open_session(
        self, group: str, method: str, options: dict[str, Any]
    ) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        """Open a terminal, or show the one that runs.

        Args:
            group: ``terminal``.
            method: ``open``.
            options: The target and the size.

        Yields:
            The lines of the answer.
        """
        assert (group, method) == ("terminal", "open")
        self.opened.append(options)
        target, session = (options["chatId"], options["terminalId"]), f"s-{len(self.opened)}"
        out: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.views[session] = (target, out)

        async def lines() -> AsyncIterator[dict[str, Any]]:
            """Yield the lines until the shell or the connection ends."""
            yield {"type": "session", "id": session}
            yield _data(self.history.setdefault(target, "$ "))
            while (line := await out.get()) is not None:
                yield line

        try:
            yield lines()
        finally:
            del self.views[session]

    async def call_session(self, session: str, method: str, *args: Any) -> None:
        """Do one call of an open terminal.

        Args:
            session: The open terminal.
            method: The call.
            *args: Its arguments.
        """
        self.calls.append((method, *args))
        target, _ = self.views[session]
        if method == "write":
            self.history[target] += args[0]
            self.show(target, _data(args[0]))
        elif method == "clear":
            self.history[target] = ""
        elif method == "close":
            del self.history[target]
            self.show(target, {"type": "value", "value": {"type": "exit", "code": None}})

    def show(self, target: tuple[str, str], line: dict[str, Any] | None) -> None:
        """Send a line to each view of a terminal.

        Args:
            target: The chat and the terminal.
            line: The line; ``None`` breaks the connection.
        """
        for shown, out in list(self.views.values()):
            if shown == target:
                out.put_nowait(line)


def _data(text: str) -> dict[str, Any]:
    """Build a line with output.

    Args:
        text: The output.

    Returns:
        The line.
    """
    return {"type": "value", "value": {"type": "data", "data": text}}


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeEngine:
    """Put a fake engine in the place of the real one; it has one chat with a record.

    Args:
        monkeypatch: Pytest's patcher.
        tmp_path: The state folder.

    Returns:
        The fake.
    """
    fake = FakeEngine()
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(terminal_mod, "get_engine", lambda: fake)
    monkeypatch.setattr(turns_mod, "get_engine", lambda: fake)
    monkeypatch.setattr(terminal_mod, "get_chat_tools", lambda: SimpleNamespace(knows=lambda chat: chat == _CHAT))
    monkeypatch.setattr(terminal_mod, "_ACTIVITY_SECONDS", 0.2)
    return fake


@pytest.fixture
def client(engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    """Serve the terminal routes to a user who owns every chat but ``other``.

    Args:
        engine: The fake engine.
        monkeypatch: Pytest's patcher.
        tmp_path: The temp ``HOME``.

    Yields:
        The test client.
    """
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(local_terminal, "owns_chat", lambda _db, _user, chat: chat != "other")
    monkeypatch.setattr(local_terminal, "local_workspace", lambda _chat: None)

    async def no_folder(_chat: str) -> None:
        """Name no worktree."""

    monkeypatch.setattr(local_terminal, "open_worktree", no_folder)
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(database)
    app_terminal.reopen()
    app = FastAPI()
    app.include_router(local_terminal.create_local_terminal_router(job_store=SimpleNamespace(engine=database)))
    app.dependency_overrides[get_authenticated_user] = lambda: SimpleNamespace(username="u")
    app.dependency_overrides[require_local_mode] = lambda: None
    with TestClient(app) as test_client:
        yield test_client
        app_terminal.close_all()
        app_terminal.reopen()


def _wait(check: Callable[[], bool]) -> None:
    """Wait until a check passes.

    Args:
        check: The check.
    """
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end
        time.sleep(0.02)


def _screen(client: TestClient, chat: str = _CHAT) -> str:
    """Return all output that the Terminal tab gets.

    Args:
        client: The test client.
        chat: The chat.

    Returns:
        The output.
    """
    return str(client.get(f"/local/terminal/{chat}/output").json()["data"])


def test_the_tab_and_the_tools_show_one_terminal(client: TestClient, engine: FakeEngine) -> None:
    """A tool's command shows in the tab, and the user's keys show in the tool's read."""
    ran = client.post("/agent/terminal/run", json={"conversation_id": _CHAT, "command": "echo tool", "wait_seconds": 1})
    assert ran.json()["terminal"]["outcome"] == "typed"
    assert "echo tool" in _screen(client)
    opened = client.post(f"/local/terminal/{_CHAT}").json()
    assert opened["status"] == "running"
    client.post(f"/local/terminal/{_CHAT}/input", json={"data": "echo user\r"})
    _wait(lambda: "echo user" in _screen(client))
    read = client.post("/agent/terminal/read", json={"conversation_id": _CHAT}).json()
    assert "echo user" in read["terminal"]["screen"]
    assert [(o["chatId"], o["terminalId"]) for o in engine.opened] == [(_CHAT, "term-1")]


def test_a_project_action_runs_in_the_engines_terminal(client: TestClient, engine: FakeEngine) -> None:
    """The Actions menu types the action's line in the terminal that the tab shows."""
    ran = client.post(f"/local/terminal/{_CHAT}/run", json={"command": "npm run dev"}).json()
    assert ran["outcome"] == "typed"
    _wait(lambda: "npm run dev" in _screen(client))
    assert [(o["chatId"], o["terminalId"]) for o in engine.opened] == [(_CHAT, "term-1")]


def test_an_action_has_its_own_terminal_that_stops_with_the_chat(client: TestClient, engine: FakeEngine) -> None:
    """The line runs in the tab that the app names, and the engine learns that this terminal ends with the chat."""
    body = {"command": "npm run dev", "stop_on_settle": True}
    assert client.post(f"/local/terminal/{_CHAT}/run?tab=2", json=body).json()["outcome"] == "typed"
    assert client.post(f"/local/terminal/{_CHAT}/run?tab=3", json={"command": "ls"}).json()["outcome"] == "typed"
    assert [(o["terminalId"], o.get("stopOnSettle")) for o in engine.opened] == [("term-3", True), ("term-4", None)]
    assert client.post(f"/local/terminal/{_CHAT}/run?tab=100", json=body).status_code == 422


def test_a_running_command_keeps_the_next_one_out(
    client: TestClient, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine tells that a command runs, and the tool then types nothing."""
    monkeypatch.setattr(app_terminal, "_BUSY_RETRY_SECONDS", 0.05)
    client.post(f"/local/terminal/{_CHAT}")
    engine_line = {"type": "value", "value": {"type": "activity", "running": True}}
    assert client.portal is not None
    client.portal.call(engine.show, (_CHAT, "term-1"), engine_line)
    shell = app_terminal.get(_CHAT)
    assert shell is not None
    time.sleep(0.3)
    assert shell.phase() == "running"
    ran = client.post("/agent/terminal/run", json={"conversation_id": _CHAT, "command": "echo no"}).json()
    assert ran["terminal"]["outcome"] == "busy"
    assert "echo no" not in _screen(client)


def test_the_close_question_gets_the_running_program_from_the_engine(client: TestClient, engine: FakeEngine) -> None:
    """A shell that just opened is not busy, and the name goes away when the program ends."""
    path = f"/local/terminal/{_CHAT}/activity"
    assert client.get(path).json() == {"running": False, "command": None}
    client.post(f"/local/terminal/{_CHAT}")
    assert client.get(path).json() == {"running": False, "command": None}
    assert client.portal is not None
    for value, answer in (
        ({"running": True, "command": "npm"}, {"running": True, "command": "npm"}),
        ({"running": True}, {"running": True, "command": None}),
        ({"running": False}, {"running": False, "command": None}),
    ):
        line = {"type": "value", "value": {"type": "activity", **value}}
        client.portal.call(engine.show, (_CHAT, "term-1"), line)
        time.sleep(0.3)
        assert client.get(path).json() == answer


def test_an_engine_that_is_off_gives_an_error_and_no_shell(client: TestClient, engine: FakeEngine) -> None:
    """Each way in names the engine, and Skynet starts no shell in its place."""
    engine.state = "stopped"
    body = {"conversation_id": _CHAT}
    off = {"status": "error", "code": "engine_off"}
    assert client.post("/agent/terminal/run", json={**body, "command": "true"}).json() == off
    assert client.post("/agent/terminal/write", json={**body, "data": "x"}).json() == off
    assert client.post(f"/local/terminal/{_CHAT}").status_code == 503
    assert client.post(f"/local/terminal/{_CHAT}/run", json={"command": "true"}).json()["outcome"] == "engine_off"
    assert app_terminal.get(_CHAT) is None


def test_a_view_that_lost_the_engine_shows_the_old_output_again(client: TestClient, engine: FakeEngine) -> None:
    """The read opens a new view of the same terminal, and the user's shell stays the user's."""
    client.post(f"/local/terminal/{_CHAT}")
    client.post(f"/local/terminal/{_CHAT}/input", json={"data": "echo before\r"})
    _wait(lambda: "echo before" in _screen(client))
    assert client.portal is not None
    client.portal.call(engine.show, (_CHAT, "term-1"), None)
    lost = app_terminal.get(_CHAT)
    assert lost is not None
    _wait(lambda: lost.status != "running")
    engine.state = "stopped"
    read = {"conversation_id": _CHAT}
    assert client.post("/agent/terminal/read", json=read).json()["code"] == "engine_off"
    engine.state = "ready"
    assert "echo before" in client.post("/agent/terminal/read", json=read).json()["terminal"]["screen"]
    assert client.post("/agent/terminal/stop", json=read).json()["code"] == "not_yours"


def test_a_cleared_terminal_stays_empty_for_each_new_view(client: TestClient, engine: FakeEngine) -> None:
    """The old output does not come back after a lost connection, and the same shell takes new keys."""
    client.post(f"/local/terminal/{_CHAT}")
    client.post(f"/local/terminal/{_CHAT}/input", json={"data": "echo before\r"})
    _wait(lambda: "echo before" in _screen(client))
    assert client.post(f"/local/terminal/{_CHAT}/clear").json()["status"] == "running"
    assert ("clear",) in engine.calls
    assert "echo before" not in client.get(f"/local/terminal/{_CHAT}/output").text
    assert client.portal is not None
    client.portal.call(engine.show, (_CHAT, "term-1"), None)
    lost = app_terminal.get(_CHAT)
    assert lost is not None
    _wait(lambda: lost.status != "running")
    client.post(f"/local/terminal/{_CHAT}")
    client.post(f"/local/terminal/{_CHAT}/input", json={"data": "echo after\r"})
    _wait(lambda: "echo after" in _screen(client))
    assert "echo before" not in _screen(client)
    assert not [call for call in engine.calls if call[0] == "close"]


def test_only_the_owner_clears_a_terminal(client: TestClient, engine: FakeEngine) -> None:
    """Another user's chat and a chat without a shell get a 404."""
    assert client.post("/local/terminal/other/clear").status_code == 404
    assert client.post(f"/local/terminal/{_CHAT}/clear").status_code == 404
    assert engine.calls == []


def test_a_chat_reaches_only_its_own_terminal(client: TestClient, engine: FakeEngine) -> None:
    """Another user's chat gets nothing, and two chats have two terminals."""
    assert client.post("/local/terminal/other").status_code == 404
    refused = client.post("/agent/terminal/write", json={"conversation_id": "other", "data": "x"}).json()
    assert refused["code"] == "chat_not_found"
    assert engine.opened == []
    client.post(f"/local/terminal/{_CHAT}")
    client.post("/local/terminal/imported")
    client.post("/agent/terminal/write", json={"conversation_id": "imported", "data": "secret\r"})
    _wait(lambda: "secret" in _screen(client, "imported"))
    assert "secret" not in _screen(client)


def test_closing_a_tab_ends_the_shell_but_the_end_of_the_backend_only_leaves_it(
    client: TestClient, engine: FakeEngine
) -> None:
    """The engine ends its own shells, so the exit must not delete their output."""
    client.post(f"/local/terminal/{_CHAT}")
    client.post(f"/local/terminal/{_CHAT}?tab=1")
    client.delete(f"/local/terminal/{_CHAT}?tab=1")
    assert ("close",) in engine.calls
    assert list(engine.history) == [(_CHAT, "term-1")]
    app_terminal.close_all()
    _wait(lambda: not engine.views)
    assert engine.calls.count(("close",)) == 1


def test_other_chats_keep_the_shell_of_skynet(client: TestClient, engine: FakeEngine) -> None:
    """A chat that the engine does not know gets no terminal of the engine."""
    ran = client.post("/agent/terminal/run", json={"conversation_id": "plain", "command": "echo $((40+2))"}).json()
    assert ran["terminal"]["outcome"] == "typed"
    _wait(lambda: "42" in _screen(client, "plain"))
    assert engine.opened == []


@pytest.mark.parametrize("typed", [False, True])
def test_a_shell_from_before_the_chat_gives_way_when_the_user_did_not_use_it(
    client: TestClient, engine: FakeEngine, typed: bool
) -> None:
    """The first message gives a draft's shell to the chat; the engine's shell replaces an unused one."""
    draft = f"draft-{typed}"
    app_terminal._ADOPTED.pop(draft, None)
    client.post(f"/local/terminal/{draft}")
    old = app_terminal.get(draft)
    assert old is not None
    _wait(lambda: old.phase() == "idle")
    if typed:
        client.post(f"/local/terminal/{draft}/input", json={"data": "cd /\r"})
    client.post(f"/local/terminal/{draft}/adopt?chat={_CHAT}")
    client.post(f"/local/terminal/{_CHAT}")
    now = app_terminal.get(_CHAT)
    assert now is not None
    assert now.engine is not typed
    if not typed:
        _wait(lambda: old.status != "running")
