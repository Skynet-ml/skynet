"""Tests of which Skynet tool calls need no card of the engine, because Skynet's own gate asks."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from functools import partial
from typing import Any

import dspy
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ....service_gateway.agents.generalist import (
    _never_ask,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    get_approval_registry,
)
from ....service_gateway.agents.secret_import import SAVE_SECRET_FROM_COMMAND_TOOL
from .. import tools


class _Client:
    """An engine with two chats."""

    def __init__(self) -> None:
        """Start in Supervised mode."""
        self.mode = "approval-required"

    async def call(self, _group: str, _method: str, *_args: Any) -> Any:
        """Return the chats, or no switch of an MCP server."""
        if _group == "mcpScope":
            return {"chat": {}, "folder": {}}
        return [{"id": chat, "status": "running", "permissionMode": self.mode} for chat in ("one", "two")]


async def _build(chat: tools.ChatTools, _stack: AsyncExitStack) -> list[dspy.Tool]:
    """Make one tool that asks in Supervised mode, one that never asks, and one with no gate."""
    flag = _TurnAuthoringFlag()
    flag.chat_allowed = chat.allowed
    wrap = partial(
        _wrap_tool_with_approval,
        trust_mode=chat.mode.value,
        registry=get_approval_registry(),
        emit=chat.emit,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=flag,
    )

    async def run() -> str:
        """Do the work."""
        return "done"

    return [
        wrap(dspy.Tool(run, name="ask"), needs_approval=lambda _name, mode: mode == "supervised"),
        wrap(dspy.Tool(run, name="quiet"), needs_approval=_never_ask),
        # Its hosts cannot be read here, so nobody can tell what the gate will do.
        wrap(dspy.Tool(run, name=SAVE_SECRET_FROM_COMMAND_TOOL)),
        dspy.Tool(run, name="bare"),
    ]


@pytest.fixture
def client() -> _Client:
    """Return the engine."""
    return _Client()


@pytest.fixture
async def servers(tmp_path, client, monkeypatch: pytest.MonkeyPatch):
    """Return the tool servers of the two chats."""

    async def no_accounts(_client: Any) -> list[Any]:
        """Return no account."""
        return []

    monkeypatch.setattr(tools, "sync", no_accounts)
    made = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: client)
    for chat in ("one", "two"):
        made._owners[chat] = {"token": "t", "username": "user"}
    yield made
    await made.stop()


@pytest.mark.parametrize("form", ["mcp__{}__{}", "{}.{}"])
async def test_only_a_tool_whose_gate_asks_needs_no_other_card(servers, form: str) -> None:
    """A gated tool is decided here. A tool without a question, without a gate or unknown is not."""
    name = tools.server_name("one")
    answers = {
        tool: await servers.decides("one", form.format(name, tool), {})
        for tool in ("ask", "quiet", "bare", SAVE_SECRET_FROM_COMMAND_TOOL, "none", "ask; rm -r x")
    }
    assert [tool for tool, decided in answers.items() if decided] == ["ask"]


async def test_a_call_through_the_proxy_is_the_call_of_its_tool(servers) -> None:
    """A CLI without its own tool search runs most tools through ``call_tool``."""
    name = f"{tools.server_name('one')}.call_tool"
    assert await servers.decides("one", name, {"name": "ask", "arguments": {}})
    assert not await servers.decides("one", name, {"name": "quiet", "arguments": {}})


async def test_a_late_reader_gets_the_calls_that_ended_after_its_time(servers) -> None:
    """Each ended call has its own rising time, and a reader with no time gets only new events."""

    async def read(after: int | None) -> list[dict[str, Any]]:
        """Read what waits for a new reader."""
        async with servers.events("one", after=after) as events:
            servers._emit(servers._chats["one"], {"event": "approval_expired", "data": {"id": "last"}})
            return [event async for event in _until_last(events)]

    async def _until_last(events: Any) -> Any:
        """Give the events before the marker."""
        async for event in events:
            if event["data"]["id"] == "last":
                return
            yield event

    async with servers.events("one"):
        for call in ("a", "b"):
            servers._emit(servers._chats["one"], {"event": "tool_end", "data": {"id": call, "result": {"tab": 1}}})
    first, second = await read(0)
    assert first["at"] < second["at"]
    assert (first["data"], await read(first["at"])) == ({"id": "a", "result": {"tab": 1}}, [second])
    assert await read(second["at"]) == await read(None) == []


async def test_the_events_of_a_call_have_the_id_that_the_cli_gave_it(servers) -> None:
    """A reader can match a call with the CLI's own row. A call with no id has events as before."""
    server = await servers._tools("one", {"permissionMode": "full-access"})
    seen: list[tuple[str, Any]] = []
    async with (
        servers.events("one") as events,
        create_connected_server_and_client_session(server._server) as cli,
    ):
        for name, args, meta in (
            ("quiet", {}, {"claudecode/toolUseId": "use1"}),
            (tools.CALL_TOOL, {"name": "quiet", "arguments": {}}, {"claudecode/toolUseId": "use2"}),
            ("quiet", {}, None),
            ("quiet", {}, {"claudecode/toolUseId": 7}),
        ):
            await cli.call_tool(name, args, meta=meta)
        async for event in events:
            if event["event"] in ("tool_start", "tool_end"):
                seen.append((event["event"], event["data"].get("native_id", "none")))
            if len(seen) == 8:
                break
    ids = ("use1", "use2", "none", "none")
    assert seen == [(name, call) for call in ids for name in ("tool_start", "tool_end")]


async def test_each_tool_runs_through_the_proxy(servers) -> None:
    """A CLI that read its list before the screen changed finds and runs the new tools."""
    server = await servers._tools("one", {"permissionMode": "full-access"})
    async with create_connected_server_and_client_session(server._server) as cli:
        assert {tools.SEARCH_TOOL, tools.CALL_TOOL} <= {tool.name for tool in (await cli.list_tools()).tools}
        found = await cli.call_tool(tools.SEARCH_TOOL, {"query": "select:quiet"})
        assert "quiet" in str(found.content)
        ran = await cli.call_tool(tools.CALL_TOOL, {"name": "quiet", "arguments": {}})
    assert not ran.isError
    assert "done" in str(ran.content)


async def test_the_tools_follow_the_screen_of_the_message(servers, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new screen builds new tools. A message that waits changes them only when its own turn runs."""
    built: list[Any] = []

    async def build(chat: tools.ChatTools, stack: AsyncExitStack) -> list[dspy.Tool]:
        """Note the screen of each build."""
        built.append(chat.wizard_state.get("wizard_screen"))
        return await _build(chat, stack)

    monkeypatch.setattr(servers, "_build", build)
    engine: Any = _Turns()
    servers._client = lambda: engine
    chat = {"permissionMode": "approval-required"}
    plain = servers._url("one")
    servers.set_screen("one", "m1", {"wizard_screen": "artifact"}, "en", working=False)
    assert servers._url("one").startswith(f"{plain}?screen=")
    await servers._tools("one", chat)
    servers.set_screen("one", "m2", {"wizard_screen": "metric"}, "en", working=True)
    await servers._tools("one", chat)
    assert built == ["artifact"]
    engine.active = "t2"
    await servers._tools("one", chat)
    await servers._tools("one", chat)
    assert built == ["artifact", "metric"]


async def test_a_side_chat_gets_its_row_before_its_first_call(servers, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that a side chat starts needs Skynet's own row of the chat."""
    linked: list[tuple[str, str]] = []
    monkeypatch.setattr(tools, "_link_side_chat", lambda username, chat: linked.append((username, chat["id"])))
    engine: Any = _Turns()
    servers._client = lambda: engine
    listed = engine.call

    async def call(group: str, method: str, *args: Any) -> Any:
        """Make the first chat a side chat."""
        answer = await listed(group, method, *args)
        return [{**row, "sideChat": row["id"] == "one"} for row in answer] if isinstance(answer, list) else answer

    monkeypatch.setattr(engine, "call", call)
    for chat in ("one", "one", "two"):
        assert await servers._refusal(chat, {}) is None
    assert linked == [("user", "one")]


async def test_an_imported_chat_says_why_it_cannot_start_a_run() -> None:
    """Skynet's tables hold no id that long, so the agent gets the way out and not a bare error code."""

    def start() -> str:
        """Fail as the platform does for a chat without a row."""
        raise RuntimeError("chat_not_found")

    async def check() -> None:
        """Allow each call."""

    for chat_id, expected in (("i" * 40, tools._IMPORTED), ("short", "chat_not_found")):
        program = tools.AgentProgram("request -> answer", [dspy.Tool(start, name="start")])
        server = tools._ChatServer(program, "t", chat_id=chat_id, tool_search=False, check=check)
        async with create_connected_server_and_client_session(server._server) as cli:
            result = await cli.call_tool("start", {})
        assert result.isError
        assert expected in str(result.content)


async def test_another_server_is_never_skynets(servers) -> None:
    """A server that the user named ``skynet-x`` and the server of another chat keep the engine's card."""
    for server in ("skynet-x", tools.server_name("two"), tools.server_name("one") + "0"):
        assert not await servers.decides("one", f"mcp__{server}__ask", {})
        assert not await servers.decides("one", f"{server}.ask", {})


async def test_the_answer_follows_the_mode_and_the_rule_of_the_chat(servers, client) -> None:
    """Full access asks nothing, and a rule for the chat is the user's own answer."""
    name = f"{tools.server_name('one')}.ask"
    client.mode = "full-access"
    assert not await servers.decides("one", name, {})
    client.mode = "approval-required"
    servers._chats["one"].allowed.add("ask")
    assert await servers.decides("one", name, {})


async def test_the_open_cards_are_those_of_one_chat(servers) -> None:
    """A card of one chat is not in the list of the other, and an answer takes it out."""
    async with servers.events("one"), servers.events("two"):
        servers._emit(servers._chats["one"], {"event": "pending_approval", "data": {"id": "a"}})
        assert (servers.open_cards("one"), servers.open_cards("two")) == (["a"], [])
        servers._emit(servers._chats["one"], {"event": "approval_resolved", "data": {"id": "a"}})
        assert servers.open_cards("one") == []


class _Turns(_Client):
    """An engine whose chat has the messages of a schedule and of the user."""

    def __init__(self) -> None:
        """Start with the schedule's turn."""
        super().__init__()
        self.active = "t1"
        self.registered: list[Any] = []

    async def call(self, _group: str, _method: str, *_args: Any) -> Any:
        """Return the chat with its messages, and note each tool server."""
        if (_group, _method) == ("mcp", "register"):
            self.registered.append(_args)
        if (_group, _method) == ("threads", "get"):
            messages = [{"id": "m1", "turnId": "t1"}, {"id": "m2", "turnId": "t2"}]
            return {"messages": messages, "activeTurnId": self.active}
        return await super().call(_group, _method, *_args)


async def test_only_the_unattended_turn_itself_asks_nobody(tmp_path, servers) -> None:
    """A message of the user behind the schedule's turn gets its cards, also after a restart of the app."""
    engine: Any = _Turns()
    servers._client = lambda: engine
    await servers.renew("one", away="m1")
    again = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
    for made in (servers, again):
        engine.active = "t1"
        assert await made._away("one")
        engine.active = "t2"
        assert not await made._away("one")
        assert not await made._away("two")
    await servers.renew("one", away=None)
    engine.active = "t1"
    assert not await servers._away("one")


async def test_a_card_rule_follows_the_turn_of_now(servers) -> None:
    """The tool list outlives a turn, so each call sets again whether somebody can answer."""
    engine: Any = _Turns()
    servers._client = lambda: engine
    await servers.renew("one", away="m1")
    flag = _TurnAuthoringFlag()

    async def run() -> str:
        """Do the work."""
        return "done"

    gated = _wrap_tool_with_approval(
        dspy.Tool(run, name="ask"),
        trust_mode="supervised",
        registry=get_approval_registry(),
        emit=lambda _event: None,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=flag,
        needs_approval=lambda _name, _mode: True,
    )
    for engine.active, away in (("t1", True), ("t2", False)):
        assert await servers._refusal("one", {"ask": gated}) is None
        assert flag.away is away


@pytest.mark.parametrize("text", ["{", "[]", '{"port": 5}', '{"port": 5, "chats": 3}'])
async def test_a_chat_gets_a_new_token_after_a_damaged_file(tmp_path, monkeypatch: pytest.MonkeyPatch, text) -> None:
    """The next message gives the chat its tools back. A chat of an agent and a CLI without tools get none."""
    (tmp_path / tools.STATE_FILE).write_text(text)
    engine: Any = _Turns()
    made = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
    assert (made._port, made._owners) == (0, {})

    async def listen() -> None:
        """Open no port."""
        made._port = 7

    monkeypatch.setattr(made, "_listen", listen)
    await made.before_turn(engine, {"id": "one", "status": "idle"}, username=None)
    await made.before_turn(engine, {"id": "thread:mcp:1", "status": "idle"}, username="user")
    await made.before_turn(engine, {"id": "one", "status": "running"}, username="user")
    assert engine.registered == []
    await made.before_turn(engine, {"id": "one", "status": "idle"}, username="user")
    [(chat, server)] = engine.registered
    assert (chat, server["url"], made._owners[chat]["username"]) == ("one", "http://127.0.0.1:7/chats/one/mcp", "user")
    assert server["token"] == made._owners[chat]["token"]


async def test_a_chat_that_the_list_misses_keeps_its_token(servers, client, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine can list a new chat late, so the CLI can ask again."""
    monkeypatch.setattr(client, "call", _no_chats)
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        """Keep the answer."""
        sent.append(message)

    scope = {"type": "http", "path": "/chats/one/mcp", "headers": [(b"authorization", b"Bearer t")]}
    await servers.asgi(scope, None, send)
    assert sent[0]["status"] == 503
    assert servers.knows("one")


async def _no_chats(*_args: Any) -> list[Any]:
    """Return an empty list of chats."""
    return []


def _screens(made: tools.ChatToolServers) -> list[Any]:
    """Return the screen names of the first chat, the one of now first."""
    chat = made._chats["one"]
    return [screen.state.get("wizard_screen") for screen in (chat.screen, *chat.waiting)]


def test_a_message_that_was_not_sent_takes_its_screen_back(servers) -> None:
    """The undo of an older message never removes a newer screen."""
    servers.set_screen("one", "m1", {"wizard_screen": "artifact"}, "en", working=False)
    waits = servers.set_screen("one", "m2", {"wizard_screen": "metric"}, "en", working=True)
    older = servers.set_screen("one", "m3", {"wizard_screen": "data"}, "en", working=False)
    older()
    assert _screens(servers) == ["artifact", "metric"]
    waits()
    assert _screens(servers) == ["artifact"]
    older = servers.set_screen("one", "m4", {"wizard_screen": "data"}, "en", working=False)
    servers.set_screen("one", "m5", {"wizard_screen": "metric"}, "en", working=False)
    older()
    assert _screens(servers) == ["metric"]


async def test_a_program_that_took_the_port_of_the_last_time_holds_no_valid_token(servers, tmp_path, client) -> None:
    """The CLIs of before could send it the tokens, so the chats get new ones."""
    old = await servers.server_for("one", "user")
    made = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: client)
    try:
        new = await made.server_for("one", "user")
    finally:
        await made.stop()
    assert (new["url"] == old["url"], new["token"] == old["token"]) == (False, False)


def test_a_new_backend_knows_the_screen_and_stores_no_model_key(servers, tmp_path, client) -> None:
    """The engine can continue a turn after a restart, and its tools must be those of the same screen."""
    form = {"wizard_screen": "artifact", "model_config": {"name": "m", "extra": {"api_key": "made-up-key"}}}
    servers.set_screen("one", "m1", form, "he", working=False)
    undo = servers.set_screen("one", "m2", {"wizard_screen": "metric"}, "en", working=True)
    made = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: client)
    assert _screens(made) == ["artifact", "metric"]
    assert made._chats["one"].screen.locale == "he"
    assert made._url("one") == servers._url("one").replace(f":{servers._port}/", f":{made._port}/")
    assert "made-up-key" not in (tmp_path / tools.STATE_FILE).read_text()
    assert servers._chats["one"].screen.state is form
    undo()
    assert _screens(tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: client)) == ["artifact"]
