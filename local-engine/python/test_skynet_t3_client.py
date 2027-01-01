"""Tests of the client against the real engine process, a real T3 server and the fake CLI.

They need the linked workspace and its environment, so no user CLI starts: see ``README.md``.
"""

import asyncio
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from skynet_t3_client import (
    T3AuthError,
    T3Client,
    T3DisconnectedError,
    T3EngineError,
    T3InvalidError,
    T3NotFoundError,
    T3RefusedError,
)

ADAPTER = Path(__file__).resolve().parent.parent
TOKEN = "p" * 40
# The Node harness makes the settings, so Python and Node tests use the same sandbox.
SETTINGS_SCRIPT = """
import { makeBaseDir, sidecarOptions } from "./test/harness.ts";
console.log(JSON.stringify(sidecarOptions(makeBaseDir())));
"""
# The fake CLI has no reply suggestions, so this API serves a stand-in.
SUGGESTIONS_SCRIPT = """
import { startHeadless } from "./src/headless.ts";
const suggestions = { watch: (chatId, onChange) => {
  onChange(null);
  onChange({ turnId: "t1", text: `next for ${chatId}` });
  return () => {};
} };
const api = await startHeadless({ chat: { suggestions }, token: "TOKEN" });
console.log(api.url);
process.stdin.on("end", () => api.close()).resume();
"""

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def engine() -> AsyncIterator[dict[str, Any]]:
    """Start one engine process for all tests.

    Yields:
        The address, the process and the project folder.
    """
    node = shutil.which("node")
    assert node, "Use run_clean from env.sh"
    script = await asyncio.create_subprocess_exec(
        node, "--input-type=module", "-e", SETTINGS_SCRIPT, cwd=ADAPTER, stdout=asyncio.subprocess.PIPE
    )
    t3 = json.loads((await script.communicate())[0])
    folder = Path(t3["baseDir"]) / "project"
    folder.mkdir()
    process = await asyncio.create_subprocess_exec(
        node,
        str(ADAPTER / "src/main.ts"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env={"PATH": os.environ["PATH"]},
    )
    assert process.stdin
    assert process.stdout
    process.stdin.write(json.dumps({"token": TOKEN, "t3": t3}).encode() + b"\n")
    try:
        ready = json.loads(await asyncio.wait_for(process.stdout.readline(), 60))
        yield {"url": f"http://127.0.0.1:{ready['port']}", "process": process, "folder": str(folder)}
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 30)


@pytest_asyncio.fixture(loop_scope="module")
async def client(engine: dict[str, Any]) -> AsyncIterator[T3Client]:
    """Give one client for one test.

    Args:
        engine: The running engine.

    Yields:
        The open client.
    """
    async with T3Client(engine["url"], TOKEN) as value:
        yield value


def chat_input(engine: dict[str, Any], chat_id: str) -> dict[str, Any]:
    """Build the input of ``threads.create``.

    Args:
        engine: The running engine.
        chat_id: The id of the new chat.

    Returns:
        The input object.
    """
    return {
        "id": chat_id,
        "folder": engine["folder"],
        "title": "Python",
        "model": {"account": "skynet_fake", "model": "default"},
        "permissionMode": "approval-required",
    }


async def drain(
    stream: AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]], on_line: Callable[[], None] = lambda: None
) -> None:
    """Read a stream to its end.

    Args:
        stream: The stream to open.
        on_line: Called after each line.
    """
    async with asyncio.timeout(30), stream as lines:
        async for _ in lines:
            on_line()


async def test_chat_from_start_to_end(engine: dict[str, Any], client: T3Client) -> None:
    """A chat id with odd characters, an approval and the final reply.

    Args:
        engine: The running engine.
        client: The open client.
    """
    chat_id = "py /?#é"
    created = await client.call("threads", "create", chat_input(engine, chat_id))
    assert created["id"] == chat_id
    text = ""
    async with asyncio.timeout(30), client.stream(chat_id) as updates:
        async for update in updates:
            assert update["type"] != "heartbeat"
            if update["type"] == "snapshot":
                message = {"messageId": "m1", "text": "[[say:one two]][[tool:ls]]"}
                assert await client.call("turns", "send", chat_id, message) is None
            if update["type"] != "frame":
                continue
            frame = update["frame"]
            if frame["event"] == "message_patch":
                text += frame["data"]["chunk"]
            if frame["event"] == "pending_approval":
                answer = {"requestId": frame["data"]["id"], "decision": "accept"}
                await client.call("approvals", "answerApproval", chat_id, answer)
            if frame["event"] == "turn_end":
                break
    assert "one two" in text
    assert "ran ls" in text


async def test_watch_shows_the_list(engine: dict[str, Any], client: T3Client) -> None:
    """The threads watch gives the full list again. A title with a line separator does not break a line.

    Args:
        engine: The running engine.
        client: The open client.
    """
    async with asyncio.timeout(30), client.watch("threads") as lines:
        await client.call("threads", "create", chat_input(engine, "watched") | {"title": "one\u2028two"})
        async for line in lines:
            if any(chat["title"] == "one\u2028two" for chat in line["value"]):
                break


async def test_watch_suggestions() -> None:
    """A reply suggestion of one chat arrives, and ``None`` means that there is none."""
    node = shutil.which("node")
    assert node, "Use run_clean from env.sh"
    script = SUGGESTIONS_SCRIPT.replace("TOKEN", TOKEN)
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(
        node, "--input-type=module", "-e", script, cwd=ADAPTER, stdin=pipe, stdout=pipe
    )
    assert process.stdin
    assert process.stdout
    try:
        url = (await asyncio.wait_for(process.stdout.readline(), 30)).decode().strip()
        async with asyncio.timeout(30), T3Client(url, TOKEN) as client, client.watch("suggestions", "a/b") as lines:
            assert (await anext(lines))["value"] is None
            assert (await anext(lines))["value"] == {"turnId": "t1", "text": "next for a/b"}
    finally:
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 30)


async def test_attachment_bytes_reach_the_engine(engine: dict[str, Any], client: T3Client) -> None:
    """Bytes pass as base64: the engine reads them, and only then looks for the chat.

    Args:
        engine: The running engine.
        client: The open client.
    """
    file = {"name": "a.txt", "mimeType": "text/plain", "data": b"\x00\xff"}
    message = {"messageId": "m", "text": "x", "attachments": [file]}
    with pytest.raises(T3EngineError) as caught:
        await client.call("turns", "send", "no-chat", message)
    assert "base64" not in caught.value.message
    assert caught.value.code != "internal"


async def test_typed_errors(engine: dict[str, Any], client: T3Client) -> None:
    """Each code gives its class, for calls and for streams.

    Args:
        engine: The running engine.
        client: The open client.
    """
    with pytest.raises(T3NotFoundError):
        await client.call("threads", "get", "no-chat")
    with pytest.raises(T3NotFoundError):
        await client.call("threads", "constructor")
    with pytest.raises(T3InvalidError):
        await client.call("threads", "get")
    with pytest.raises(T3NotFoundError):
        await client.call_session("none", "reply", {})
    with pytest.raises(T3NotFoundError):
        await drain(client.watch("nothing"))
    with pytest.raises(T3EngineError):
        await drain(client.stream("no-chat"))
    with pytest.raises(T3RefusedError) as refused:
        await client.call("worktrees", "info", f"{engine['folder']}/nowhere")
    assert refused.value.reason == "not_a_worktree"
    async with T3Client(engine["url"], "wrong") as stranger:
        with pytest.raises(T3AuthError):
            await stranger.call("threads", "list")


async def test_an_error_answer_that_breaks_off_is_disconnected() -> None:
    """A connection that ends inside an error answer gives the disconnected error."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Send half of an error answer.

        Args:
            reader: The request.
            writer: The answer.
        """
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 500 Error\r\ncontent-length: 100\r\n\r\n{")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server, T3Client(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", TOKEN) as client:
        with pytest.raises(T3DisconnectedError):
            await drain(client.stream("chat"))


async def test_a_stopped_engine_is_disconnected(engine: dict[str, Any], client: T3Client) -> None:
    """An open stream and a new call both fail with the disconnected error. This test must be the last.

    Args:
        engine: The running engine.
        client: The open client.
    """
    with pytest.raises(T3DisconnectedError):
        await drain(client.watch("connection"), engine["process"].terminate)
    assert await engine["process"].wait() == 0
    with pytest.raises(T3DisconnectedError):
        await client.call("threads", "list")
