"""The switches of the user's MCP servers for one chat and one folder."""

from __future__ import annotations

from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import dspy
import pytest

from ....service_gateway.agents import mcp_connector_tools
from ... import local_mcp
from .. import mcp_scope, turns
from .. import tools as tools_mod
from ..accounts import EngineAccount
from ..client import T3EngineError, T3InvalidError
from .test_mcp_servers import _server, _tools
from .test_mcp_servers import manager as manager
from .test_turns import CLAUDE
from .test_turns import engine as engine

_EMPTY = {"chat": {}, "folder": {}}


async def test_a_switch_of_the_chat_wins_over_the_settings(manager: local_mcp.LocalMcpManager, tmp_path: Path) -> None:
    """Off for one chat takes the tools away, and on gives a server that is off in the settings, and it works."""
    manager.add_server(_server(tmp_path, "notes"))
    added = await _tools()
    assert added
    assert await _tools(switches={"notes": False}) == set()
    assert await _tools(switches={"other": False}) == added
    manager.update_server("notes", {"enabled": False})
    assert await _tools() == set()
    assert await _tools(switches={"notes": True}) == added


async def test_a_server_that_is_on_only_for_the_chat_runs(manager: local_mcp.LocalMcpManager, tmp_path: Path) -> None:
    """The checks before a call know the switch of the chat, too."""
    manager.add_server(_server(tmp_path, "notes"))
    manager.update_server("notes", {"enabled": False})
    connection = mcp_connector_tools._local_servers([], switches={"notes": True})[0]
    mcp_connector_tools._check_local_mode(connection, "echo", {"notes__echo": "ask"})
    manager.remove_server("notes")
    with pytest.raises(RuntimeError):
        mcp_connector_tools._check_local_mode(connection, "echo", {"notes__echo": "ask"})


async def test_the_tool_server_reads_the_switches_of_the_chat_and_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project folder counts, not the worktree, and the chat's switch wins over the folder's."""
    chat = {
        "id": "one",
        "status": "running",
        "permissionMode": "approval-required",
        "folder": "/project",
        "worktreePath": "/worktree",
    }
    asked: list[Any] = []
    built: list[dict[str, bool]] = []

    async def call(group: str, method: str, *args: Any) -> Any:
        """Answer the reads of the engine."""
        if group == "mcpScope":
            asked.append((method, *args))
            return {"chat": {"notes": True}, "folder": {"notes": False, "files": False}}
        return [chat]

    async def build(made: tools_mod.ChatTools, _stack: AsyncExitStack) -> list[dspy.Tool]:
        """Note the switches."""
        built.append(dict(made.mcp_switches))
        return []

    monkeypatch.setattr(tools_mod, "sync", AsyncMock(return_value=[]))
    client: Any = SimpleNamespace(call=call)
    servers = tools_mod.ChatToolServers(str(tmp_path / "tokens"), client=lambda: client, build=build)
    await servers.server_for("one", "bob")
    try:
        await servers._tools("one", chat)
    finally:
        await servers.stop()
    assert asked == [("get", {"chatId": "one", "folder": "/project"})]
    assert built == [{"notes": True, "files": False}]


@pytest.fixture
def listing(manager: local_mcp.LocalMcpManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Give the list one server that is on and one that is off, and an engine with one chat.

    Args:
        manager: The Mac's list.
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        ``calls`` (each call of the engine) and ``accounts``.
    """
    manager.add_server(_server(tmp_path, "notes"))
    manager.add_server({**_server(tmp_path, "files"), "args": [str(tmp_path / "server.py"), "files"]})
    manager.update_server("notes", {"enabled": False})
    world = SimpleNamespace(calls=[], accounts=[CLAUDE])

    async def call(group: str, method: str, *args: Any) -> Any:
        """Answer the reads of the engine."""
        world.calls.append((group, method, *args))
        return [{"id": "c1", "worktreePath": None}] if group == "threads" else {"chat": {"notes": True}, "folder": {}}

    monkeypatch.setattr(mcp_scope, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call)))
    monkeypatch.setattr(mcp_scope, "sync", AsyncMock(side_effect=lambda _client: world.accounts))
    monkeypatch.setattr(mcp_connector_tools, "_connections", lambda engine, username: None)
    monkeypatch.setattr(mcp_scope, "account_env", lambda *_: {})
    return world


async def _listed(chat_id: str | None = "c1", engine_id: str = CLAUDE.engine_id) -> dict[str, Any]:
    """Read the list as the route does.

    Args:
        chat_id: The chat.
        engine_id: The account.

    Returns:
        The servers and the switches.
    """
    return await mcp_scope.chat_mcp_servers(
        "bob", chat_id=chat_id, engine_id=engine_id, permission_mode="full-access", folder="/project"
    )


async def test_the_list_has_each_server_and_its_switch_in_the_settings(listing: SimpleNamespace) -> None:
    """A server that is off is in the list, because the user can turn it on for this chat."""
    assert await _listed() == {
        "servers": [{"name": "files", "on": True}, {"name": "notes", "on": False}],
        "chat": {"notes": True},
        "folder": {},
    }
    assert listing.calls[-1] == ("mcpScope", "get", {"chatId": "c1", "folder": "/project"})


async def test_a_chat_that_the_engine_does_not_have_yet_has_only_a_folder(listing: SimpleNamespace) -> None:
    """The engine is not asked about a chat that its first message makes."""
    await _listed("new")
    assert listing.calls[-1] == ("mcpScope", "get", {"folder": "/project"})


async def test_a_cli_without_the_tool_server_is_unsupported(listing: SimpleNamespace) -> None:
    """Skynet gives this CLI no MCP server, so a switch would do nothing."""
    listing.accounts = [EngineAccount(**{**CLAUDE.__dict__, "provider_id": "pi"})]
    with pytest.raises(T3EngineError) as error:
        await _listed()
    assert error.value.code == "unsupported"


async def test_an_unknown_account_is_refused(listing: SimpleNamespace) -> None:
    """The list depends on the CLI, so a wrong account gets no list."""
    with pytest.raises(T3InvalidError):
        await _listed(engine_id="nobody")


async def test_an_unreadable_list_is_an_error_and_not_an_empty_list(
    listing: SimpleNamespace, manager: local_mcp.LocalMcpManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user must not read "no servers" when the list cannot be read."""
    monkeypatch.setattr(manager.store, "read", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        await _listed()


async def test_the_first_message_sets_the_switches_of_a_new_chat(
    engine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switches are there before the message starts the chat's tools."""
    order: list[Any] = []
    inner = engine.client.call

    async def call(group: str, method: str, *args: Any) -> Any:
        """Note the switches."""
        if group == "mcpScope":
            order.append((method, *args, len(engine.sent)))
        return await inner(group, method, *args)

    engine.client.call = call
    monkeypatch.setattr(turns, "create_chat", AsyncMock(return_value=False))
    # The real one listens until the app stops, so the next app in this process would wait for it.
    monkeypatch.setattr(turns, "tool_server_for", AsyncMock(return_value=None))
    turn = turns.EngineTurn(
        chat_id="new",
        message_id="m1",
        text="hello",
        title="hello",
        permission_mode="full-access",
        model={"account": CLAUDE.engine_id, "model": "opus"},
        folder="/project",
        mcp_servers={"notes": False},
    )
    await turns.open_turn("user", turn)
    assert order == [("setChat", "new", {"notes": False}, 0)]
    assert len(engine.sent) == 1
