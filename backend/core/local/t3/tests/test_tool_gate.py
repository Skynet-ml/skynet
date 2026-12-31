"""Tests of which Skynet tool calls need no card of the engine, because Skynet's own gate asks."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from functools import partial
from typing import Any

import dspy
import pytest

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
