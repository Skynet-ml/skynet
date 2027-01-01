"""Skynet's turns and tools against the real engine with its fake CLI. No vendor CLI runs.

The engine puts its server in a macOS sandbox, which cannot start inside another one. For a test process that is
in a sandbox itself, start the engine outside and name a file with ``{"port", "token", "folder"}`` in
``SKYNET_TEST_ENGINE_FILE``.
"""

import asyncio
import base64
import json
import os
import signal
import subprocess
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import httpx
import pytest
import pytest_asyncio

from core.config import settings
from core.local.chat_providers.base import USER_AWAY
from core.local.t3 import own_modes, tools, turns
from core.local.t3.accounts import EngineAccount
from core.local.t3.client import T3Client, T3RefusedError
from core.service_gateway.agents.generalist import (
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    get_approval_registry,
)

REPOSITORY = Path(__file__).resolve().parents[5]
ADAPTER = REPOSITORY / "local-engine"
WORKSPACE = REPOSITORY.parent / "t3-engine"
NODE = WORKSPACE / "node/node-v26.15.1-darwin-arm64/bin/node"
OPTIONS = (
    'import { makeBaseDir, sidecarOptions } from "./test/harness.ts";'
    "console.log(JSON.stringify(sidecarOptions(makeBaseDir())));"
)
MODEL = {"account": "skynet_fake", "model": "default"}

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(not NODE.exists(), reason="the engine's source and its Node are not here"),
]


def _env() -> dict[str, str]:
    """Return an environment without a vendor CLI.

    Returns:
        The variables.
    """
    home = WORKSPACE / "home"
    return {"HOME": str(home), "TMPDIR": str(home / "tmp"), "PATH": f"{NODE.parent}:/usr/bin:/bin", "SHELL": "/bin/sh"}


def _read(path: str) -> dict:
    """Read the address of an engine that runs outside.

    Args:
        path: The file.

    Returns:
        Its content.
    """
    return json.loads(Path(path).read_text())


def _in_sandbox() -> bool:
    """Tell whether this process cannot start a sandbox.

    Returns:
        The answer.
    """
    command = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"]
    return subprocess.run(command, capture_output=True, check=False).returncode != 0


def _project(base: str) -> str:
    """Make a project folder.

    Args:
        base: The engine's data folder.

    Returns:
        The folder.
    """
    project = Path(base) / "project"
    project.mkdir(exist_ok=True)
    return str(project)


@asynccontextmanager
async def _started():
    """Run the engine, or use the one that runs outside.

    Yields:
        A client, and a project folder.
    """
    if outside := os.environ.get("SKYNET_TEST_ENGINE_FILE"):
        found = _read(outside)
        async with T3Client(f"http://127.0.0.1:{found['port']}", found["token"]) as client:
            yield client, found["folder"]
        return
    if _in_sandbox():
        pytest.skip("This process is in a sandbox. Set SKYNET_TEST_ENGINE_FILE.")
    options = await asyncio.create_subprocess_exec(
        str(NODE),
        "--input-type=module",
        "-e",
        OPTIONS,
        cwd=ADAPTER,
        stdout=asyncio.subprocess.PIPE,
        env=_env(),
    )
    out, _ = await asyncio.wait_for(options.communicate(), 60)
    t3 = json.loads(out)
    project = _project(t3["baseDir"])
    token = uuid.uuid4().hex
    process = await asyncio.create_subprocess_exec(
        str(NODE),
        str(ADAPTER / "src/main.ts"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_env(),
        start_new_session=True,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    try:
        process.stdin.write(json.dumps({"token": token, "t3": t3}).encode() + b"\n")
        await process.stdin.drain()
        ready = json.loads(await asyncio.wait_for(process.stdout.readline(), 60))
        async with T3Client(f"http://127.0.0.1:{ready['port']}", token) as client:
            yield client, project
    finally:
        if process.returncode is None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 30)
            except TimeoutError:
                os.killpg(process.pid, signal.SIGKILL)


async def _build(chat: tools.ChatTools, _stack) -> list[dspy.Tool]:
    """Make two tools that show which chat they belong to, and one of the platform with Skynet's gate.

    Args:
        chat: The chat.

    Returns:
        The tools.
    """

    def whoami() -> str:
        """Return the chat of this tool server."""
        chat.emit({"event": "tool_end", "data": {"id": "1", "tool": "whoami", "result": chat.chat_id}})
        return f"chat={chat.chat_id} away={chat.away}"

    def guarded() -> str:
        """Refuse because nobody is there."""
        chat.emit({"event": "tool_end", "data": {"id": "2", "tool": "guarded", "result": USER_AWAY}})
        return USER_AWAY

    async def start_optimization() -> dict[str, str]:
        """Start a run."""
        return {"optimization_id": "run-1"}

    gated = _wrap_tool_with_approval(
        dspy.Tool(start_optimization),
        trust_mode=chat.mode.value,
        registry=get_approval_registry(),
        emit=chat.emit,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=_TurnAuthoringFlag(),
    )
    return [dspy.Tool(whoami), dspy.Tool(guarded), gated]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def engine(tmp_path_factory):
    """Run the real engine, and give it to Skynet's modules."""
    state = str(tmp_path_factory.mktemp("state"))

    async def accounts(_client) -> list[EngineAccount]:
        """Return the fake CLI's account."""
        return [EngineAccount("fake", "first", "skynet_fake")]

    async with _started() as (client, project):
        servers = tools.ChatToolServers(state, build=_build, client=lambda: client)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(settings, "local_state_dir", state)
            patch.setattr(tools._Shared, "servers", servers)
            patch.setattr(tools, "sync", accounts)
            patch.setattr(turns, "sync", accounts)
            status = {"state": "ready", "message": None}
            patch.setattr(turns, "get_engine", lambda: SimpleNamespace(client=lambda: client, status=lambda: status))
            yield SimpleNamespace(client=client, project=project, servers=servers, state=state)
            await servers.stop()


@pytest.fixture(autouse=True)
def shared_servers(no_backend, engine, monkeypatch) -> None:
    """Give the servers of this file back to each test, because ``no_backend`` forgets them."""
    monkeypatch.setattr(tools._Shared, "servers", engine.servers)


def _turn(engine, text: str, **choices) -> turns.EngineTurn:
    """Make a message for the fake CLI.

    Args:
        engine: The fixture.
        text: The message.
        **choices: Other fields.

    Returns:
        The message.
    """
    fields: dict[str, Any] = {
        "chat_id": str(uuid.uuid4()),
        "message_id": str(uuid.uuid4()),
        "model": MODEL,
        "folder": engine.project,
        "permission_mode": "full-access",
    }
    return turns.EngineTurn(text=text, **{**fields, **choices})


async def _all(run: turns.EngineRun) -> list[dict]:
    """Read a turn to its end.

    Args:
        run: The turn.

    Returns:
        Its events.
    """

    async def read() -> list[dict]:
        """Collect the events."""
        return [event async for event in run.events()]

    return await asyncio.wait_for(read(), 60)


def _names(events: list[dict]) -> list[str]:
    """Return the names of events.

    Args:
        events: The events.

    Returns:
        The names.
    """
    return [event["event"] for event in events]


async def test_a_turn_streams_its_events_and_the_next_one_uses_the_same_chat(engine) -> None:
    """The events have Skynet's form, and a second turn shows only its own events."""
    first = _turn(engine, "[[say:hello one]]")
    seen: list[dict] = []
    events = await _all(await turns.open_turn("user", first, on_event=seen.append))
    assert events == seen
    assert events[0] == {"event": "conversation_meta", "data": {"conversation_id": first.chat_id}}
    assert "done" in _names(events)
    assert _names(events)[-1] == "turn_end"
    assert "hello one" in json.dumps(events)
    second = _turn(engine, "[[say:hello two]]", chat_id=first.chat_id)
    text = "".join([chunk async for chunk in (await turns.open_turn("user", second)).body_iterator])
    assert "hello two" in text
    assert "hello one" not in text
    chat = await turns.chat_summary(first.chat_id)
    assert chat is not None
    assert chat["title"] == "[[say:hello one]]"


async def test_two_chats_at_once_have_their_own_tools_and_tokens(engine) -> None:
    """Each CLI reaches only its own chat's tools, and a token of one chat fails for the other."""
    one, two = (_turn(engine, "[[mcp:whoami]]") for _ in range(2))
    results = await asyncio.gather(*[turns.open_turn("user", turn) for turn in (one, two)])
    texts = [json.dumps(events) for events in await asyncio.gather(*map(_all, results))]
    assert f"chat={one.chat_id}" in texts[0]
    assert f"chat={two.chat_id}" in texts[1]
    assert f"chat={two.chat_id}" not in texts[0]
    assert f"chat={one.chat_id}" not in texts[1]
    server_one = await engine.servers.server_for(one.chat_id, "user")
    server_two = await engine.servers.server_for(two.chat_id, "user")
    async with httpx.AsyncClient() as http:
        bad = await http.post(server_two["url"], headers={"Authorization": f"Bearer {server_one['token']}"}, json={})
        assert bad.status_code == 401
        await engine.client.call("threads", "delete", one.chat_id)
        await engine.servers.forget(one.chat_id)
        gone = await http.post(server_one["url"], headers={"Authorization": f"Bearer {server_one['token']}"}, json={})
        assert gone.status_code == 401


async def test_a_started_run_reaches_the_panel_as_an_object(engine) -> None:
    """The panel's stream gets the result one time, also a stream that opens late, with Skynet's own mark."""
    turn = _turn(engine, "[[mcp:start_optimization]]")
    events = await _all(await turns.open_turn("user", turn))
    assert "run-1" in json.dumps(events)
    async with engine.servers.events(turn.chat_id, after=0) as late:
        end = await asyncio.wait_for(anext(late), 5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(late), 0.5)
    assert end["event"] == "tool_end"
    data = end["data"]
    assert (data["tool"], data["status"], data["own"]) == ("start_optimization", "ok", True)
    assert data["result"] == {"optimization_id": "run-1"}
    async with engine.servers.events(turn.chat_id, after=end["at"]) as again:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(again), 0.5)


async def test_the_tools_work_after_a_restart_with_a_changed_port(engine, monkeypatch) -> None:
    """A new process at another port registers again before the next turn, with a new token.

    The program that has the old port can know the old token, so the old token no longer works.

    The engine stops with the backend, so no CLI session with the old address is open then. A chat without a turn
    has the same state.
    """
    turn = _turn(engine, "[[mcp:whoami]]")
    before = await engine.servers.server_for(turn.chat_id, "user")
    chat = {"id": turn.chat_id, "folder": engine.project, "title": "x", "permissionMode": "full-access"}
    model = {"account": "skynet_fake", "model": "default"}
    await engine.client.call("threads", "create", {**chat, "model": model, "toolServer": before})
    engine.servers.created(turn.chat_id)
    await engine.servers.stop()
    port = int(before["url"].split(":")[2].split("/")[0])
    holder = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", port)
    again = tools.ChatToolServers(engine.state, build=_build, client=lambda: engine.client)
    monkeypatch.setattr(tools._Shared, "servers", again)
    try:
        await again.resume()
        events = await _all(await turns.open_turn("user", turn))
        after = await again.server_for(turn.chat_id, "user")
        assert after["url"] != before["url"]
        assert after["token"] != before["token"]
        async with httpx.AsyncClient() as http:
            old = await http.post(after["url"], headers={"Authorization": f"Bearer {before['token']}"}, json={})
        assert old.status_code == 401
        assert f"chat={turn.chat_id}" in json.dumps(events)
    finally:
        await again.stop()
        holder.close()
        await engine.servers.resume()


async def test_a_child_chat_cannot_use_the_tools_of_its_parent(engine) -> None:
    """The first turn of a chat that an agent starts carries the parent's token, and Skynet refuses it."""
    title = f"child {uuid.uuid4()}"
    work = json.dumps({"threads": [{"title": title, "prompt": "[[servers]][[mcp:whoami]]"}]})
    encoded = base64.b64encode(work.encode()).decode()
    parent = _turn(engine, f"[[t3:create_threads {encoded}]]")
    await _all(await turns.open_turn("user", parent))
    text = ""
    for _ in range(200):
        chats = await engine.client.call("threads", "list")
        child = next((chat for chat in chats if chat["title"] == title), None)
        if child:
            text = json.dumps(await engine.client.call("threads", "get", child["id"]))
            if "turn_end" in text:
                break
        await asyncio.sleep(0.1)
    # The child has the parent's server and called it.
    assert tools.server_name(parent.chat_id) in text
    assert "whoami" in text
    assert f"chat={parent.chat_id}" not in text
    assert tools._LENT[:30] in text
    # The parent has its tools again.
    again = await _all(await turns.open_turn("user", _turn(engine, "[[mcp:whoami]]", chat_id=parent.chat_id)))
    assert f"chat={parent.chat_id}" in json.dumps(again)


async def test_an_unattended_turn_declines_and_reports_that_the_user_is_away(engine) -> None:
    """Nobody waits for a card, and the runner sees that the turn needed the user."""
    turn = _turn(engine, "[[tool:write]][[mcp:guarded]]", permission_mode="approval-required", unattended=True)
    events = await _all(await turns.open_turn("user", turn))
    assert "pending_approval" not in _names(events)
    assert any(event["event"] == "tool_end" and event["data"].get("result") == USER_AWAY for event in events)
    assert _names(events)[-1] == "turn_end"


async def test_the_chat_gets_its_own_mode_back_after_a_refused_try(engine) -> None:
    """The engine takes the arguments that Skynet sends, and a refusal does not stop the next try."""
    first = _turn(engine, "[[say:hi]]")
    await _all(await turns.open_turn("user", first))
    chat_id = first.chat_id

    async def mode() -> str:
        """Return the mode that the engine shows."""
        chat = await own_modes._chat(engine.client, chat_id)
        assert chat is not None
        return chat["permissionMode"]

    own_modes.remember(chat_id, "full-access", "approval-required", "m1")
    async with own_modes.changing(chat_id):
        await own_modes.limit(engine.client, chat_id, "approval-required", "full-access", "m1")
    assert await mode() == "approval-required"
    entry = {"own": "full-access", "given": "approval-required", "message_id": "m1"}
    assert own_modes._read()[chat_id] == entry

    async def until(working: bool) -> None:
        """Wait until the chat works, or until it is free."""
        for _ in range(100):
            chat = await own_modes._chat(engine.client, chat_id)
            if chat is not None and (chat["status"] in own_modes.WORKING) == working:
                return
            await asyncio.sleep(0.1)
        pytest.fail("the chat did not change its status")

    message = {"messageId": str(uuid.uuid4()), "text": "[[say:works]][[sleep:60000]]"}
    await engine.client.call("turns", "send", chat_id, message)
    await until(working=True)
    with pytest.raises(T3RefusedError):
        async with own_modes.changing(chat_id):
            await own_modes.set_newest(engine.client, chat_id, "full-access", "approval-required")
    assert own_modes._read()[chat_id] == entry
    await engine.client.call("turns", "stop", chat_id)
    await until(working=False)
    async with own_modes.lock(chat_id):
        assert await own_modes._pay(engine.client, chat_id, entry) is None
    assert await mode() == "full-access"
    assert chat_id not in own_modes._read()


async def test_close_stops_the_turn_and_a_waiting_turn_leaves_the_queue(engine) -> None:
    """The runners stop only their own turn."""
    first = _turn(engine, "[[sleep:20000]]")
    running = await turns.open_turn("user", first)
    waiting = await turns.open_turn("user", _turn(engine, "[[say:never]]", chat_id=first.chat_id))
    for _ in range(100):
        if waiting.turn_id and running.turn_id:
            break
        await asyncio.sleep(0.1)
    assert await turns.any_working()
    await waiting.close()
    snapshot = await engine.client.call("threads", "get", first.chat_id)
    assert snapshot["activeTurnId"] == running.turn_id
    assert snapshot["queued"] == []
    await running.close()
    assert running.finished
    for _ in range(50):
        chat = await turns.chat_summary(first.chat_id)
        assert chat is not None
        status = chat["status"]
        if status not in tools.WORKING:
            break
        await asyncio.sleep(0.1)
    assert status not in tools.WORKING
