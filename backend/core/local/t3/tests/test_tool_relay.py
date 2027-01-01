"""Tests of Skynet's own tools for an engine in WSL. A fake client takes the place of the engine."""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from types import SimpleNamespace
from typing import Any

import dspy
import pytest

from ....config import settings
from .. import tools
from ..client import T3DisconnectedError, T3NotFoundError
from ..tool_relay import relay

_MCP = [["content-type", "application/json"], ["accept", "application/json, text/event-stream"]]
_START = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "cli", "version": "1"},
    },
}


class _Engine:
    """An engine with one chat, whose Linux system has the address of the tools."""

    def __init__(self) -> None:
        """Start with no open relay."""
        self.wanted: list[int] = []
        self.parts: dict[str, list[dict[str, Any]]] = {}
        self.ended = asyncio.Event()
        self.over = False
        self.taken = -1
        self.allowed: set[str] = set()
        self.calls: list[tuple[Any, ...]] = []
        self.lines: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Return the chats, or no switch of an MCP server. Keep each address that the engine gets."""
        if (group, method) == ("mcp", "register"):
            self.calls.append(("register", *args))
            return None
        if group == "mcpScope":
            return {"chat": {}, "folder": {}}
        return [{"id": "one", "status": "running", "permissionMode": "full-access"}]

    @asynccontextmanager
    async def open_session(self, group: str, method: str, options: dict[str, int]) -> AsyncGenerator[Any]:
        """Open the address, and give what the CLIs send. ``None`` in the queue is the end of the engine."""
        assert (group, method) == ("toolRelay", "open")
        self.wanted.append(options["port"])
        port = 4343 if options["port"] == self.taken else options["port"] or 4242

        async def lines() -> AsyncGenerator[dict[str, Any]]:
            """Give the lines."""
            yield {"type": "session", "id": "s1"}
            yield {"type": "value", "value": {"type": "listening", "port": port}}
            while (line := await self.lines.get()) is not None:
                yield {"type": "value", "value": line}
            raise T3DisconnectedError("disconnected", "gone")

        yield lines()

    async def call_session(self, session_id: str, method: str, part: Any) -> None:
        """Keep the valid tokens, or a part of an answer."""
        assert session_id == "s1"
        if method == "allow":
            self.allowed = set(part)
            self.calls.append(("allow",))
            return
        assert method == "answer"
        if self.over:
            raise T3NotFoundError("not_found", "over")
        self.parts.setdefault(part["id"], []).append(part)
        if part.get("end"):
            self.ended.set()

    async def ask(self, name: str, path: str, headers: list[list[str]], body: bytes = b"") -> tuple[int, bytes]:
        """Send one request as a CLI, and wait for its whole answer."""
        self.ended.clear()
        self.send(name, path, headers, body)
        await asyncio.wait_for(self.ended.wait(), 20)
        confirmed, *parts = self.parts[name]
        assert confirmed == {"id": name}
        return parts[0]["status"], b"".join(b64decode(part.get("data", "")) for part in parts)

    def send(self, name: str, path: str, headers: list[list[str]], body: bytes = b"") -> None:
        """Send one request as a CLI."""
        request = {"type": "request", "id": name, "method": "POST", "path": path, "headers": headers}
        self.lines.put_nowait({**request, "body": b64encode(body).decode()})


async def _build(_chat: tools.ChatTools, _stack: AsyncExitStack) -> list[dspy.Tool]:
    """Make one tool."""

    async def run() -> str:
        """Do the work."""
        return "done"

    return [dspy.Tool(run, name="bare")]


def _hash(token: str) -> str:
    """Return what the engine gets in place of a token."""
    return hashlib.sha256(token.encode()).hexdigest()


@pytest.fixture
def engine() -> _Engine:
    """Return the engine."""
    return _Engine()


@pytest.fixture
async def servers(tmp_path, engine, monkeypatch: pytest.MonkeyPatch):
    """Return the tool servers for an engine in WSL. A socket on Windows is an error."""

    async def no_accounts(_client: Any) -> list[Any]:
        """Return no account."""
        return []

    def no_socket(*_args: Any) -> None:
        """Refuse a listener on Windows."""
        raise AssertionError("The tools must not listen on Windows.")

    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(tools, "sync", no_accounts)
    monkeypatch.setattr(tools, "_RELAY_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(tools.socket.socket, "bind", no_socket)
    made = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
    yield made
    await made.stop()


async def test_a_cli_in_wsl_gets_the_tools_with_its_token_only(servers, engine) -> None:
    """The address is the one of the Linux system, and the token is checked as on Windows."""
    server = await servers.server_for("one", "user")
    assert server["url"] == "http://127.0.0.1:4242/chats/one/mcp"
    assert engine.allowed == {_hash(server["token"])}
    second = await servers.server_for("two", "user")
    assert engine.allowed == {_hash(server["token"]), _hash(second["token"])}
    good = [["authorization", f"Bearer {server['token']}"], *_MCP]
    body = json.dumps(_START).encode()
    for name, path, headers in (
        ("no token", "/chats/one/mcp", _MCP),
        ("wrong token", "/chats/one/mcp", [["authorization", "Bearer x"], *_MCP]),
        ("other chat", "/chats/two/mcp", good),
        ("other path", "/", good),
    ):
        assert await engine.ask(name, path, headers, body) == (401, b""), name
    status, answer = await engine.ask("good", "/chats/one/mcp", good, body)
    assert (status, b'"serverInfo"' in answer) == (200, True)


async def test_the_start_of_the_app_does_not_wait_for_the_engine(servers, engine, monkeypatch) -> None:
    """The address opens when the engine is ready, and again with the same port after the engine ends."""
    ready = False

    def client() -> _Engine:
        """Give the engine when it runs."""
        if not ready:
            raise T3DisconnectedError("disconnected", "starting")
        return engine

    monkeypatch.setattr(servers, "_client", client)
    monkeypatch.setattr(tools, "_RELAY_SECONDS", 0.05)
    servers._owners["one"] = {"token": "t", "username": "user"}
    await servers.resume()
    with pytest.raises(T3DisconnectedError):
        await servers.server_for("one", "user")
    ready = True
    monkeypatch.setattr(tools, "_RELAY_SECONDS", 10.0)
    first = await servers.server_for("one", "user")
    engine.lines.put_nowait(None)
    while len(engine.wanted) < 2:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    assert await servers.server_for("one", "user") == first
    assert engine.wanted == [0, 4242]


async def test_a_program_that_took_the_port_holds_no_valid_token(servers, engine) -> None:
    """The tokens change, and the engine knows the new address before it lets a request through."""
    old = await servers.server_for("one", "user")
    engine.calls.clear()
    engine.taken = 4242
    engine.lines.put_nowait(None)
    while ("allow",) not in engine.calls:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    new = await servers.server_for("one", "user")
    assert (new["url"], new["token"] == old["token"]) == ("http://127.0.0.1:4343/chats/one/mcp", False)
    assert engine.calls == [("register", "one", new), ("allow",)]
    assert engine.allowed == {_hash(new["token"])}
    stored = json.loads(servers._file.read_text())
    assert (stored["port"], stored["chats"]["one"]["token"]) == (4343, new["token"])


async def test_a_start_gives_new_tokens_and_another_port_does_not_change_them(servers, engine) -> None:
    """T3 continues a cut turn with these tokens, so a later change would end its tools. An old token ends at once."""
    assert await servers.starting() == {}
    old = await servers.server_for("one", "user")
    sent = (await servers.starting())["toolRelay"]
    token = sent["chats"]["one"]["token"]
    assert sent == {"port": 4242, "chats": {"one": {"path": "/chats/one/mcp", "token": token}}}
    assert token != old["token"]
    engine.calls.clear()
    engine.taken = 4242
    engine.lines.put_nowait(None)
    while ("allow",) not in engine.calls:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    assert engine.calls == [("allow",)]
    assert engine.allowed == {_hash(token)}
    assert await servers.server_for("one", "user") == {"url": "http://127.0.0.1:4343/chats/one/mcp", "token": token}


async def test_the_engine_keeps_the_newest_tokens_when_two_chats_open_together(servers, engine, monkeypatch) -> None:
    """An older list that arrives late does not take the access of a newer chat away."""
    await servers.server_for("one", "user")
    send, first = engine.call_session, True

    async def slow(session_id: str, method: str, part: Any) -> None:
        """Let the first list arrive after the second one."""
        nonlocal first
        late, first = first, False
        await asyncio.sleep(0.05 if late else 0)
        await send(session_id, method, part)

    monkeypatch.setattr(engine, "call_session", slow)
    for name in ("two", "three"):
        servers._owners[name] = {"token": name, "username": "user"}
        if name == "two":
            older = asyncio.create_task(servers._let_through())
            await asyncio.sleep(0)
    await servers._let_through()
    await older
    assert {_hash("two"), _hash("three")} <= engine.allowed


async def test_a_chat_that_goes_away_during_a_new_start_does_not_end_the_relay(servers, engine, monkeypatch) -> None:
    """The other chats keep their tools."""
    for name in ("one", "two", "three"):
        await servers.server_for(name, "user")
    call = engine.call

    async def forgetting(group: str, method: str, *args: Any) -> Any:
        """Delete this chat and the next one while the engine takes the address."""
        if (group, method, args[:1]) == ("mcp", "register", ("one",)):
            await servers.forget("one")
            await servers.forget("two")
        return await call(group, method, *args)

    monkeypatch.setattr(engine, "call", forgetting)
    engine.calls.clear()
    engine.taken = 4242
    engine.lines.put_nowait(None)
    async with asyncio.timeout(5):
        while ("allow",) not in engine.calls:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    assert [call[1] for call in engine.calls if call[0] == "register"] == ["one", "three"]
    assert engine.allowed == {_hash(servers._owners["three"]["token"])}


async def test_no_answer_goes_to_a_cli_that_went_away(engine) -> None:
    """The application hears of it, and a big answer goes in parts that the engine takes."""
    heard: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        """Answer one request, wait for the end of another one, and fail at the third."""
        assert (await receive())["body"] == b"hi"
        if scope["path"] == "/fails":
            raise RuntimeError("no")
        if scope["path"] == "/waits":
            heard.append((await receive())["type"])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"x", b"y")]})
        await send({"type": "http.response.body", "body": b"a" * 1_200_000})

    async def listening(port: int, _allow: Any) -> None:
        """Take the port."""
        assert port == 4242

    task = asyncio.create_task(relay(engine, app, 0, listening))
    status, body = await engine.ask("big", "/big?x=1", [], b"hi")
    assert (status, len(body), len(engine.parts["big"])) == (200, 1_200_000, 5)
    engine.send("left", "/waits", [], b"hi")
    engine.lines.put_nowait({"type": "gone", "id": "left"})
    assert await engine.ask("bad", "/fails", [], b"hi") == (500, b"")
    assert (heard, engine.parts["left"]) == (["http.disconnect"], [{"id": "left"}])
    engine.lines.put_nowait(None)
    with pytest.raises(T3DisconnectedError):
        await task


async def test_a_start_moves_the_chats_when_another_program_has_the_old_port(tmp_path, engine) -> None:
    """T3 gets the new address with a new token before it continues a cut turn. Without a move it gets nothing."""
    first = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
    old = await first.server_for("one", "user")
    first.created("one")
    await first.stop()
    port = int(old["url"].split(":")[2].split("/")[0])
    same = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
    await same.resume()
    assert await same.starting() == {}
    await same.stop()
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        moved = tools.ChatToolServers(str(tmp_path), build=_build, client=lambda: engine)
        await moved.resume()
        sent = (await moved.starting())["toolServers"]["one"]
        await moved.stop()
    assert sent["url"] != old["url"]
    assert sent["token"] != old["token"]


async def test_the_engine_starts_after_the_tools(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine reads the addresses at its start, so they must be there before it."""
    steps: list[str] = []

    async def resume() -> None:
        """Note the step."""
        await asyncio.sleep(0)
        steps.append("tools")

    async def start() -> None:
        """Note the step, and that the engine can ask for the addresses."""
        steps.append("engine" if chat_engine.tool_servers is servers.starting else "engine without tools")

    servers = SimpleNamespace(resume=resume, starting=object())
    chat_engine = SimpleNamespace(tool_servers=None, start=start)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(tools, "get_chat_tools", lambda: servers)
    monkeypatch.setattr(tools, "get_engine", lambda: chat_engine)
    await tools.start_engine()
    assert steps == ["tools", "engine"]
