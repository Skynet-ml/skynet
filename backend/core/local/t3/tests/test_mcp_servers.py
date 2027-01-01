"""The user's MCP servers in the chats of the local engine: one list, and no server twice."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncGenerator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from ....config import settings
from ....service_gateway.agents import mcp_connector_tools
from ....service_gateway.agents.browser_tools import BROWSER_TOOLS, CONTROL_FILE, read_control
from ....service_gateway.agents.schedule_tools import SCHEDULE_TOOLS
from ....storage.models import Base
from ... import local_mcp
from ...chat_providers.base import ChatMode
from ...keychain import SecretStore
from ...tests.test_keychain import FakeSecurity
from ...tests.test_local_mcp import FAKE_SERVER
from .. import tools as tools_mod


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[local_mcp.LocalMcpManager]:
    """Give the engine's tools a Mac with a made-up home, Keychain and server list.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Yields:
        The manager.
    """

    @asynccontextmanager
    async def session(*_: Any, **__: Any) -> AsyncGenerator[Any]:
        """Stand in for Skynet's own MCP server, with no tool.

        Yields:
            The session.
        """

        async def list_tools() -> SimpleNamespace:
            """List no tool.

            Returns:
                The empty list.
            """
            return SimpleNamespace(tools=[])

        yield SimpleNamespace(list_tools=list_tools)

    async def no_skills(*_: Any) -> list[Any]:
        """Find no skill.

        Returns:
            The empty list.
        """
        return []

    state = tmp_path / "state"
    home = tmp_path / "home"
    home.mkdir()
    made = local_mcp.LocalMcpManager(
        state,
        secrets=SecretStore(state, runner=FakeSecurity()),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        open_browser=lambda url: None,
        environ={},
        cli_home=home,
    )
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setattr(local_mcp, "get_manager", lambda: made)
    monkeypatch.setattr(mcp_connector_tools, "_account", lambda engine, username: ([], frozenset()))
    monkeypatch.setattr(tools_mod, "_mcp_session", session)
    monkeypatch.setattr(tools_mod, "_skill_tools", no_skills)
    monkeypatch.setattr(tools_mod, "account_env", lambda *_: {})
    database = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(database)
    monkeypatch.setattr(tools_mod._Backend, "engine", database)
    monkeypatch.setattr(tools_mod._Backend, "authorization", lambda username: "")
    yield made
    made.close()


async def _all_tools(
    provider: str = "claude-code",
    folder: Path | None = None,
    engine_mode: str = "",
    switches: dict[str, bool] | None = None,
    wizard: dict[str, Any] | None = None,
) -> set[str]:
    """Build all the tools of one message, as the engine's tool server does.

    Args:
        provider: The CLI of the chat.
        folder: The chat's folder.
        engine_mode: The chat's permission mode in the engine.
        switches: The servers that are on or off for this chat.
        wizard: The wizard fields of the message.

    Returns:
        The names of the tools.
    """
    chat = tools_mod.ChatTools(
        chat_id="chat-1",
        username="bob",
        provider_id=provider,
        account_id="default",
        model="model",
        folder=str(folder) if folder else "",
        mode=ChatMode.SUPERVISED,
        away=False,
        allowed=set(),
        emit=lambda event: None,
        engine_mode=engine_mode,
        mcp_switches=switches or {},
        wizard_state=wizard or {},
    )
    async with AsyncExitStack() as stack:
        return {str(tool.name) for tool in await tools_mod.build_tools(chat, stack)}


async def _tools(*args: Any, **more: Any) -> set[str]:
    """Build the tools of the user's own MCP servers.

    Args:
        *args: As for :func:`_all_tools`.
        **more: As for :func:`_all_tools`.

    Returns:
        The names of the user's MCP tools.
    """
    return {name for name in await _all_tools(*args, **more) if "__" in name}


async def test_a_chat_of_the_engine_gets_no_second_browser_and_no_second_scheduler(
    manager: local_mcp.LocalMcpManager, tmp_path: Path
) -> None:
    """The engine brings its own tools for these, so Skynet's copies stay out, also with the desktop browser open."""
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    control = {"url": "http://127.0.0.1:1", "token": "made-up", "pid": os.getpid()}
    (state / CONTROL_FILE).write_text(json.dumps(control))
    assert read_control(str(state)) is not None
    names = await _all_tools()
    assert "find_chats" in names
    assert not names & (BROWSER_TOOLS | SCHEDULE_TOOLS)


def _server(folder: Path, name: str) -> dict[str, Any]:
    """Describe one stdio server.

    Args:
        folder: Where its script is.
        name: Its name.

    Returns:
        The settings of the server.
    """
    script = folder / "server.py"
    script.write_text(FAKE_SERVER)
    return {"name": name, "type": "stdio", "command": sys.executable, "args": [str(script)]}


async def test_a_change_in_the_settings_reaches_the_next_message(
    manager: local_mcp.LocalMcpManager, tmp_path: Path
) -> None:
    """Add, off, on and remove all work with no new chat."""
    assert await _tools() == set()
    manager.add_server(_server(tmp_path, "notes"))
    added = await _tools()
    assert added
    assert all(name.startswith("notes__") for name in added)
    manager.update_server("notes", {"enabled": False})
    assert await _tools() == set()
    manager.update_server("notes", {"enabled": True})
    assert await _tools() == added
    manager.remove_server("notes")
    assert await _tools() == set()


async def test_only_the_users_own_servers_count_as_outside_tools(
    manager: local_mcp.LocalMcpManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their results get no ``own`` mark, so the panel does not act on them."""
    wrap = tools_mod._wrap_tool_with_approval
    outside: set[str] = set()

    def record(tool: Any, *, external: bool = False, **more: Any) -> Any:
        """Note an outside tool.

        Args:
            tool: The tool.
            external: Whether it comes from outside.
            **more: The other settings.

        Returns:
            The wrapped tool.
        """
        if external:
            outside.add(str(tool.name))
        return wrap(tool, external=external, **more)

    monkeypatch.setattr(tools_mod, "_wrap_tool_with_approval", record)
    manager.add_server(_server(tmp_path, "notes"))
    names = await _all_tools()
    assert outside
    assert outside == {name for name in names if name.startswith("notes__")}


async def test_a_server_that_the_cli_loads_itself_does_not_come_twice(
    manager: local_mcp.LocalMcpManager, tmp_path: Path
) -> None:
    """The CLI's own file and the file of the chat's folder count, each only for the CLI that reads it."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    entry = {"command": server["command"], "args": server["args"]}
    project = tmp_path / "project"
    for file in (tmp_path / "home/.fx/mcp.json", project / ".cursor/mcp.json"):
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({"mcpServers": {"other-name": entry}}))
    assert await _tools("fx") == set()
    assert await _tools("acp:cursor", project, "full-access") == set()
    assert await _tools("acp:cursor", None, "full-access")
    assert await _tools("codex-cli", project)


def _cursor_file(folder: Path, server: dict[str, Any]) -> None:
    """Write one server to a folder's Cursor config.

    Args:
        folder: The home or the project.
        server: The settings of the server.
    """
    file = folder / ".cursor/mcp.json"
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({"mcpServers": {"other": {"command": server["command"], "args": server["args"]}}}))


@pytest.mark.parametrize("engine_mode", ["approval-required", "auto-accept-edits", "auto", "", "full-access"])
async def test_a_cursor_project_server_comes_from_skynet_when_the_engine_does_not_load_it(
    manager: local_mcp.LocalMcpManager, tmp_path: Path, engine_mode: str
) -> None:
    """The engine loads the project's file only with full access. Without a known mode, Skynet keeps its copy."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    _cursor_file(tmp_path / "project", server)
    assert bool(await _tools("acp:cursor", tmp_path / "project", engine_mode)) is (engine_mode != "full-access")


async def test_the_users_own_cursor_server_stays_out_in_each_mode(
    manager: local_mcp.LocalMcpManager, tmp_path: Path
) -> None:
    """The engine loads the user's own file also without full access."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    _cursor_file(tmp_path / "home", server)
    for engine_mode in ("approval-required", "full-access"):
        assert await _tools("acp:cursor", tmp_path / "project", engine_mode) == set()


@pytest.mark.parametrize("status", ["idle", "running"])
async def test_a_new_mode_changes_the_cursor_servers_from_the_next_message(
    manager: local_mcp.LocalMcpManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """The list follows the mode, also when the message with the new mode waits behind a running turn."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    _cursor_file(tmp_path / "project", server)
    chat = {
        "id": "chat-1",
        "status": status,
        "permissionMode": "full-access",
        "interactionMode": "plan",
        "folder": str(tmp_path / "project"),
        "model": {"account": "cursor", "model": "model"},
    }

    async def accounts(_client: Any) -> list[Any]:
        """Return one account of Cursor.

        Args:
            _client: The engine's client.

        Returns:
            The account.
        """
        return [SimpleNamespace(engine_id="cursor", provider_id="acp:cursor", account_id="default")]

    async def call(*_: Any) -> dict[str, Any]:
        """Take a call to the engine, and tell that no switch of a server is set."""
        return {"chat": {}, "folder": {}}

    monkeypatch.setattr(tools_mod, "sync", accounts)
    client: Any = SimpleNamespace(call=call)
    servers = tools_mod.ChatToolServers(str(tmp_path / "tokens"), client=lambda: client)
    await servers.server_for("chat-1", "bob")

    async def names() -> list[str]:
        """Return the user's MCP tools of the chat's present list.

        Returns:
            The names.
        """
        return [name for name in (await servers._tools("chat-1", chat)).names if name.startswith("notes__")]

    try:
        assert await names() == []
        chat["permissionMode"] = "approval-required"
        await servers.before_turn(client, chat)
        assert await names()
        chat["permissionMode"] = "full-access"
        built = await servers._tools("chat-1", chat)
        assert not [name for name in built.names if name.startswith("notes__")]
        # A call that runs keeps its list until it ends.
        chat["permissionMode"] = "auto"
        built._requests["", 1] = cast(Any, object())
        assert await names() == []
        built._requests.clear()
        assert await names()
    finally:
        await servers.stop()


async def test_a_project_server_of_claude_code_comes_once(manager: local_mcp.LocalMcpManager, tmp_path: Path) -> None:
    """Claude Code loads the shared file and the user's private list, but not a server that the user rejected."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    entry = {"other-name": {"command": server["command"], "args": server["args"]}}
    project = (tmp_path / "project").resolve()
    (project / ".claude").mkdir(parents=True)
    shared = project / ".mcp.json"
    shared.write_text(json.dumps({"mcpServers": entry}))
    assert await _tools("claude-code", project) == set()
    assert await _tools("claude-code")
    assert await _tools("copilot", project)
    rejected = project / ".claude/settings.local.json"
    rejected.write_text(json.dumps({"disabledMcpjsonServers": ["other-name"]}))
    assert await _tools("claude-code", project)
    shared.unlink()
    state = tmp_path / "home/.claude.json"
    state.write_text(json.dumps({"projects": {str(project): {"mcpServers": entry}}}))
    assert await _tools("claude-code", project) == set()
    off = {"mcpServers": entry, "disabledMcpServers": ["other-name"]}
    state.write_text(json.dumps({"projects": {str(project): off}}))
    assert await _tools("claude-code", project)


async def test_a_project_server_of_codex_comes_once_only_in_a_trusted_project(
    manager: local_mcp.LocalMcpManager, tmp_path: Path
) -> None:
    """Codex reads the files from the repository's root down to the folder, and none without trust."""
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    root = (tmp_path / "project").resolve()
    folder = root / "app"
    for made in (root / ".git", root / ".codex", folder, tmp_path / "home/.codex"):
        made.mkdir(parents=True)
    table = f"[mcp_servers.other]\ncommand = {json.dumps(server['command'])}\nargs = {json.dumps(server['args'])}\n"
    (root / ".codex/config.toml").write_text(table)
    assert await _tools("codex-cli", folder)
    user = tmp_path / "home/.codex/config.toml"
    trusted = f'[projects.{json.dumps(str(root))}]\ntrust_level = "trusted"\n'
    user.write_text(trusted)
    assert await _tools("codex-cli", folder) == set()
    user.write_text(f'{trusted}[projects.{json.dumps(str(folder))}]\ntrust_level = "untrusted"\n')
    assert await _tools("codex-cli", folder)
    user.write_text(trusted)
    (root / ".codex/config.toml").write_text(f"{table}enabled = false\n")
    assert await _tools("codex-cli", folder)


@pytest.mark.parametrize(
    ("provider", "file"),
    [
        ("acp:factory-droid", ".factory/mcp.json"),
        ("kiro", ".kiro/settings/mcp.json"),
        ("opencode", "opencode.json"),
        ("opencode", ".opencode/opencode.jsonc"),
    ],
)
async def test_a_project_server_of_another_cli_comes_once(
    manager: local_mcp.LocalMcpManager, tmp_path: Path, provider: str, file: str
) -> None:
    """A server that is on in the project's file stays out; one that is off there comes from Skynet.

    Args:
        manager: The manager.
        tmp_path: The test's folder.
        provider: The CLI of the chat.
        file: The project file that it loads.
    """
    server = _server(tmp_path, "notes")
    manager.add_server(server)
    path = tmp_path / "project" / file
    path.parent.mkdir(parents=True)

    def write(**more: Any) -> None:
        """Write the project's file with one server.

        Args:
            more: More fields of the server.
        """
        if provider == "opencode":
            entry = {"type": "local", "command": [server["command"], *server["args"]], **more}
            path.write_text(json.dumps({"mcp": {"servers": {"other": entry}}}))
        else:
            entry = {"command": server["command"], "args": server["args"], **more}
            path.write_text(json.dumps({"mcpServers": {"other": entry}}))

    write()
    assert await _tools(provider, tmp_path / "project") == set()
    assert await _tools(provider)
    write(disabled=True)
    assert await _tools(provider, tmp_path / "project")


async def test_a_setup_screen_has_the_tools_that_move_it(manager: local_mcp.LocalMcpManager) -> None:
    """The setup chat asks, moves the screen and reads the run's repository, and a plain chat does not."""
    moves = {"continue_to_next_screen", "remember_for_later"}
    screen = await _all_tools(wizard={"wizard_screen": "artifact", "repo_provider": "github", "repository": "acme/app"})
    plain = await _all_tools()
    assert moves <= screen
    assert not moves & plain
    assert "ask_user" in screen & plain
    assert not screen & tools_mod.DATASET_IMPORT_TOOLS


async def test_the_tools_of_a_chat_in_wsl_read_no_folder_of_this_computer(
    manager: local_mcp.LocalMcpManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Linux path would name another folder on the Windows disk."""
    real, seen = tools_mod.account_connector_tools, []

    async def connectors(*args: Any, **more: Any) -> Any:
        """Note the folder, then build the tools."""
        seen.append(more["project"])
        return await real(*args, **more)

    monkeypatch.setattr(tools_mod, "account_connector_tools", connectors)
    await _all_tools(folder=tmp_path)
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    await _all_tools(folder=tmp_path)
    assert seen == [tmp_path, None]
