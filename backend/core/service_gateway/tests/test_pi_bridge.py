"""Tests for the shared Pi harness bridge: allow-list, endpoints, event translation and process control."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anyio
import httpx
import pytest
from starlette.requests import Request

from core.api.routers.artifacts import ArtifactCreateRequest, ArtifactRewriteRequest, ArtifactUpdateRequest
from core.api.tests.turn_ends import quiet_background
from core.billing.signals import TRAFFIC_USED, BudgetReached
from core.platform_compat import IS_WINDOWS, lock_file
from core.service_gateway.agents import code, generalist, pi_bridge
from core.service_gateway.agents.command_groups import Job
from core.service_gateway.agents.pi_bridge import (
    ALLOWED_EXTENSIONS,
    TOOL_BRIDGE_EXTENSION,
    PiBridgeError,
    PiEventTranslator,
    ToolOutcome,
    _BridgeApp,
    _pi_env,
    _write_agent_dir,
    pi_command,
    resolve_allowed,
    run_pi_turn,
)

_TOKEN = "turn-token"


class _BudgetStopError(Exception):
    """Stands in for a gateway budget error the relay must re-raise as itself."""


class _Handlers:
    """Scripted turn handlers that record what Pi asked for."""

    def __init__(self, *, fail: BaseException | None = None, tool_fail: BaseException | None = None) -> None:
        """Set up the script.

        Args:
            fail: An error the model relay raises, or ``None``.
            tool_fail: An error each tool call raises, or ``None``.
        """
        self.fail = fail
        self.tool_fail = tool_fail
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.bodies: list[dict[str, Any]] = []

    def tool_specs(self) -> list[dict[str, Any]]:
        """Return one tool and the reply tool."""
        schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        return [
            {"name": "get_x", "description": "Get x.", "parameters": schema},
            {"name": "submit", "description": "Submit.", "parameters": schema},
        ]

    async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        """Record the call and answer it.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            An error for ``broken``, a terminal result for ``submit``, else text.

        Raises:
            BaseException: The scripted failure.
        """
        self.calls.append((name, args))
        if self.tool_fail is not None:
            raise self.tool_fail
        if name == "broken":
            return ToolOutcome("Execution error in broken: boom", is_error=True)
        return ToolOutcome(f"x={args.get('q')}", terminate=name == "submit")

    async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
        """Answer a model call with one text chunk, or fail.

        Args:
            body: Pi's request.

        Yields:
            Stream chunks as JSON strings.

        Raises:
            Exception: The scripted failure.
        """
        self.bodies.append(body)
        if self.fail is not None:
            raise self.fail
        yield json.dumps({"choices": [{"index": 0, "delta": {"content": "hi"}}]})


def _client(app: _BridgeApp, token: str | None = _TOKEN) -> httpx.AsyncClient:
    """Return an HTTP client bound to the bridge endpoints.

    Args:
        app: The bridge.
        token: Bearer token to send, or ``None`` for none.

    Returns:
        The client.
    """
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="http://bridge", headers=headers)


def test_command_loads_only_allow_listed_add_ons() -> None:
    """Pi starts with every discovery and network feature off and only the tool bridge loaded."""
    argv = pi_command("pi")
    for flag in ("--no-session", "-nbt", "-ne", "-ns", "-np", "-nc", "--no-themes", "--offline"):
        assert flag in argv
    assert argv[argv.index("--mode") + 1] == "rpc"
    loaded = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-e"]
    assert loaded == [str(ALLOWED_EXTENSIONS[TOOL_BRIDGE_EXTENSION])]
    assert "--skill" not in argv
    assert Path(loaded[0]).is_file()


def test_unlisted_extension_or_skill_is_refused() -> None:
    """A name outside the allow-list never reaches Pi's command line."""
    with pytest.raises(PiBridgeError, match="not on Skynet's allow-list"):
        pi_command("pi", extensions=["evil"])
    with pytest.raises(PiBridgeError, match="skill 'web'"):
        pi_command("pi", skills=["web"])
    assert resolve_allowed([], {}, "skill") == []


def test_pi_environment_carries_no_backend_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pi sees the bridge URL and token, never the API process's keys."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    agent_dir = _write_agent_dir(tmp_path, "http://127.0.0.1:1/v1")
    env = _pi_env(tmp_path, agent_dir, "http://127.0.0.1:1", _TOKEN)
    assert "OPENAI_API_KEY" not in env
    assert env["HOME"] == str(tmp_path)
    assert env["PI_OFFLINE"] == "1"
    assert env["PI_TELEMETRY"] == "0"
    models = json.loads((agent_dir / "models.json").read_text())
    provider = models["providers"][pi_bridge.PI_PROVIDER]
    assert provider["baseUrl"] == "http://127.0.0.1:1/v1"
    # The key file names the variable; the token itself only lives in Pi's environment.
    assert provider["apiKey"] == "$SKYNET_BRIDGE_TOKEN"
    assert _TOKEN not in (agent_dir / "models.json").read_text()
    pi_settings = json.loads((agent_dir / "settings.json").read_text())
    assert pi_settings["retry"]["enabled"] is False
    assert pi_settings["compaction"]["enabled"] is False


def test_pi_environment_on_windows_has_the_system_and_only_private_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Node does not start without SYSTEMROOT, and Windows programs do not look at HOME."""
    user = {"USERPROFILE": "me", "APPDATA": "me", "LOCALAPPDATA": "me", "TEMP": "me", "TMP": "me", "USERNAME": "me"}
    system = {"SystemRoot": "win", "WINDIR": "win", "SYSTEMDRIVE": "C:", "ComSpec": "cmd.exe", "PATHEXT": ".EXE"}
    ours = {"PATH": "bin", "OPENAI_API_KEY": "sk-should-not-leak", "DATABASE_URL": "should-not-leak"}
    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(pi_bridge, "os", SimpleNamespace(environ=user | system | ours))

    env = _pi_env(tmp_path, tmp_path / "agent", "http://127.0.0.1:1", _TOKEN)

    folders = dict.fromkeys(["HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"], str(tmp_path))
    bridge = {name for name in env if name.startswith(("PI_", "SKYNET_BRIDGE_"))}
    assert {name: value for name, value in env.items() if name not in bridge} == system | folders | {"PATH": "bin"}


async def test_endpoints_refuse_a_wrong_token() -> None:
    """Every endpoint answers 401 without the turn's token."""
    app = _BridgeApp(_Handlers(), _TOKEN)
    async with _client(app, token="wrong") as client:
        assert (await client.get("/tools")).status_code == 401
        assert (await client.post("/call", json={"tool": "get_x", "args": {}})).status_code == 401
        assert (await client.post("/v1/chat/completions", json={})).status_code == 401
    async with _client(app, token=None) as client:
        assert (await client.get("/tools")).status_code == 401


async def test_tool_calls_route_to_the_handlers() -> None:
    """The extension's calls reach the backend handler and return its text, error or terminate flag."""
    handlers = _Handlers()
    app = _BridgeApp(handlers, _TOKEN)
    async with _client(app) as client:
        specs = (await client.get("/tools")).json()
        assert [spec["name"] for spec in specs] == ["get_x", "submit"]
        ok = json.loads((await client.post("/call", json={"tool": "get_x", "args": {"q": "a"}})).text)
        failed = json.loads((await client.post("/call", json={"tool": "broken", "args": {}})).text)
        done = json.loads((await client.post("/call", json={"tool": "submit", "args": {"q": "b"}})).text)
    assert ok == {"ok": True, "text": "x=a", "terminate": False}
    assert failed == {"ok": False, "error": "Execution error in broken: boom"}
    assert done["terminate"] is True
    assert handlers.calls == [("get_x", {"q": "a"}), ("broken", {}), ("submit", {"q": "b"})]
    assert app.failure is None


async def test_slow_tool_call_sends_keepalive_whitespace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A call that waits (an approval) streams whitespace first; the reply still parses as JSON."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)

    class _Slow(_Handlers):
        """Handlers whose tool waits a little."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Wait, then answer.

            Args:
                name: The tool name.
                args: The call's arguments.

            Returns:
                The text result.
            """
            await pi_bridge.asyncio.sleep(0.1)
            return ToolOutcome("late")

    async with _client(_BridgeApp(_Slow(), _TOKEN)) as client:
        body = (await client.post("/call", json={"tool": "get_x", "args": {}})).text
    assert body.startswith(" ")
    assert json.loads(body) == {"ok": True, "text": "late", "terminate": False}


async def test_model_relay_streams_sse_and_keeps_a_failure() -> None:
    """The relay streams the handler's chunks as SSE; a failure is kept for the turn to raise."""
    handlers = _Handlers()
    app = _BridgeApp(handlers, _TOKEN)
    async with _client(app) as client:
        response = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "q"}]})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.splitlines()[0] == 'data: {"choices": [{"index": 0, "delta": {"content": "hi"}}]}'
    assert response.text.rstrip().endswith("data: [DONE]")
    assert handlers.bodies[0]["messages"][0]["content"] == "q"

    stop = _BudgetStopError("budget")
    failing = _BridgeApp(_Handlers(fail=stop), _TOKEN)
    async with _client(failing) as client:
        response = await client.post("/v1/chat/completions", json={})
    assert "[DONE]" not in response.text
    assert failing.failure is stop
    assert failing.failed.is_set()


async def test_slow_model_call_sends_sse_keepalive_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model call that waits (a slow provider, a retry) streams SSE comments, not a silent body.

    Pi's HTTP client cuts a body that stays silent for five minutes, and the
    turn then failed with ``PiBridgeError: terminated``.
    """
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)

    class _Slow(_Handlers):
        """Handlers whose model call waits a little before its first chunk."""

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Wait, then answer with one chunk.

            Args:
                body: Pi's request.

            Yields:
                Stream chunks as JSON strings.
            """
            await pi_bridge.asyncio.sleep(0.1)
            yield json.dumps({"choices": [{"index": 0, "delta": {"content": "late"}}]})

    async with _client(_BridgeApp(_Slow(), _TOKEN)) as client:
        lines = (await client.post("/v1/chat/completions", json={})).text.splitlines()
    assert lines[0] == ": keepalive"
    data = [line for line in lines if line.startswith("data: ")]
    assert data == ['data: {"choices": [{"index": 0, "delta": {"content": "late"}}]}', "data: [DONE]"]


async def test_dropped_model_stream_cancels_the_waiting_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """When the server stops during a model call that sends keepalives, the call is cancelled."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)
    started = pi_bridge.asyncio.Event()
    cancelled = pi_bridge.asyncio.Event()

    class _Stuck(_Handlers):
        """Handlers whose model call never sends a chunk on its own."""

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Wait until cancelled.

            Args:
                body: Pi's request.

            Yields:
                Nothing.

            Raises:
                asyncio.CancelledError: When the bridge cancels the call.
            """
            started.set()
            try:
                await pi_bridge.asyncio.sleep(3600)
            except pi_bridge.asyncio.CancelledError:
                cancelled.set()
                raise
            yield "never"

    app = _BridgeApp(_Stuck(), _TOKEN)
    async with pi_bridge._serve(app) as base_url:
        client = httpx.AsyncClient(base_url=base_url, headers={"authorization": f"Bearer {_TOKEN}"})
        request = pi_bridge.asyncio.ensure_future(client.post("/v1/chat/completions", json={}))
        await pi_bridge.asyncio.wait_for(started.wait(), timeout=5)
        await pi_bridge.asyncio.sleep(0.05)
    request.cancel()
    await pi_bridge.asyncio.gather(request, return_exceptions=True)
    await client.aclose()
    await pi_bridge.asyncio.wait_for(cancelled.wait(), timeout=5)


async def test_a_stream_dropped_between_chunks_closes_the_model_call() -> None:
    """A response stream closed after a chunk closes the handler's stream at once, so its cleanup runs."""
    closed = pi_bridge.asyncio.Event()

    class _Two(_Handlers):
        """Handlers whose model call sends two chunks and records its cleanup."""

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Send two chunks.

            Args:
                body: Pi's request.

            Yields:
                Stream chunks.
            """
            try:
                yield "one"
                yield "two"
            finally:
                closed.set()

    async def receive() -> dict[str, Any]:
        """Return the request body in one message.

        Returns:
            The ASGI message.
        """
        return {"type": "http.request", "body": b"{}", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [(b"authorization", f"Bearer {_TOKEN}".encode())],
    }
    response = await _BridgeApp(_Two(), _TOKEN)._complete(Request(scope, receive))
    stream = cast(Any, response).body_iterator
    assert await anext(stream) == b"data: one\n\n"
    await stream.aclose()
    assert closed.is_set()


def _complete_stream(handlers: Any, app: _BridgeApp | None = None) -> Any:
    """Open the model relay's response stream for one request, with no server.

    Args:
        handlers: The turn handlers.
        app: The turn's endpoints, or None for new ones.

    Returns:
        The response body iterator.
    """

    async def receive() -> dict[str, Any]:
        """Return the request body in one message.

        Returns:
            The ASGI message.
        """
        return {"type": "http.request", "body": b"{}", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [(b"authorization", f"Bearer {_TOKEN}".encode())],
    }

    async def open_stream() -> Any:
        """Build the response and return its body.

        Returns:
            The body iterator.
        """
        response = await (app or _BridgeApp(handlers, _TOKEN))._complete(Request(scope, receive))
        return cast(Any, response).body_iterator

    return open_stream()


class _Chunks:
    """A model-call stream that the test scripts: its reads, its cancel answer and its close."""

    def __init__(self, chunks: list[str], *, read_wait: float = 0.0, on_cancel: str = "stop") -> None:
        """Set up the script.

        Args:
            chunks: The chunks to send, in order.
            read_wait: How long each read waits before its chunk.
            on_cancel: ``stop`` honors a cancel, ``fail`` raises another error, ``ignore`` keeps waiting.
        """
        self.chunks = list(chunks)
        self.read_wait = read_wait
        self.on_cancel = on_cancel
        self.closed = False
        self.close_error: Exception | None = None

    def __aiter__(self) -> _Chunks:
        """Return the stream itself.

        Returns:
            This stream.
        """
        return self

    async def __anext__(self) -> str:
        """Send the next chunk after the scripted wait.

        Returns:
            The chunk.

        Raises:
            StopAsyncIteration: After the last chunk.
            RuntimeError: For a cancel that the script fails.
        """
        try:
            await pi_bridge.asyncio.sleep(self.read_wait)
        except pi_bridge.asyncio.CancelledError:
            if self.on_cancel == "fail":
                raise RuntimeError("read failed on cancel") from None
            if self.on_cancel == "ignore":
                await pi_bridge.asyncio.sleep(0.5)
                return "late"
            raise
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def aclose(self) -> None:
        """Record the close, and fail when the script says so.

        Raises:
            Exception: The scripted close error.
        """
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _Scripted(_Handlers):
    """Handlers whose model call returns one scripted stream."""

    def __init__(self, chunks: _Chunks) -> None:
        """Keep the stream.

        Args:
            chunks: The stream that the model call returns.
        """
        super().__init__()
        self.chunks = chunks

    def complete(self, body: dict[str, Any]) -> Any:
        """Return the scripted stream.

        Args:
            body: Pi's request.

        Returns:
            The stream.
        """
        return self.chunks


async def test_a_close_failure_keeps_the_end_of_the_stream(caplog: pytest.LogCaptureFixture) -> None:
    """A handler close that fails after the last chunk is logged, and the stream still ends with [DONE]."""
    chunks = _Chunks(["one"])
    chunks.close_error = RuntimeError("close failed")
    stream = await _complete_stream(_Scripted(chunks))
    assert [part async for part in stream] == [b"data: one\n\n", b"data: [DONE]\n\n"]
    assert chunks.closed
    assert "failed to close" in caplog.text


async def test_a_dropped_stream_logs_a_read_that_fails_on_its_cancel(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A read that raises another error on its cancel is retrieved and logged, and the handler still closes."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)
    chunks = _Chunks(["one"], read_wait=3600, on_cancel="fail")
    stream = await _complete_stream(_Scripted(chunks))
    assert await anext(stream) == b": keepalive\n\n"
    await stream.aclose()
    assert "read failed on cancel" in caplog.text
    assert chunks.closed


async def test_a_dropped_stream_stops_waiting_for_a_read_that_ignores_its_cancel(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The cleanup waits a bounded time for a read that ignores its cancel, and then skips the close."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)
    monkeypatch.setattr(pi_bridge, "_CANCEL_WAIT_SECONDS", 0.05)
    chunks = _Chunks(["one"], read_wait=3600, on_cancel="ignore")
    stream = await _complete_stream(_Scripted(chunks))
    assert await anext(stream) == b": keepalive\n\n"
    await pi_bridge.asyncio.wait_for(stream.aclose(), timeout=0.4)
    assert "did not stop on its cancel" in caplog.text
    assert not chunks.closed


async def test_server_shutdown_cancels_running_tool_calls() -> None:
    """A tool call that still runs when the turn's server stops is cancelled and awaited."""
    started = pi_bridge.asyncio.Event()
    cancelled = pi_bridge.asyncio.Event()

    class _Stuck(_Handlers):
        """Handlers whose tool never finishes on its own."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Wait until cancelled.

            Args:
                name: The tool name.
                args: The call's arguments.

            Returns:
                Never returns.

            Raises:
                asyncio.CancelledError: When the bridge cancels the call.
            """
            started.set()
            try:
                await pi_bridge.asyncio.sleep(3600)
            except pi_bridge.asyncio.CancelledError:
                cancelled.set()
                raise
            return ToolOutcome("never")

    app = _BridgeApp(_Stuck(), _TOKEN)
    async with pi_bridge._serve(app) as base_url:
        client = httpx.AsyncClient(base_url=base_url, headers={"authorization": f"Bearer {_TOKEN}"})
        request = pi_bridge.asyncio.ensure_future(client.post("/call", json={"tool": "get_x", "args": {}}))
        await pi_bridge.asyncio.wait_for(started.wait(), timeout=5)
    request.cancel()
    await pi_bridge.asyncio.gather(request, return_exceptions=True)
    await client.aclose()
    assert cancelled.is_set()
    assert not app._tool_tasks


async def test_close_sets_the_stop_signal_for_tool_calls() -> None:
    """A tool call sees no stop while its turn runs, and the stop after the turn closes."""
    seen: list[bool] = []

    class _Recording(_Handlers):
        """Handlers whose tool records the stop signal."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Record whether the turn stopped.

            Args:
                name: The tool name.
                args: The call's arguments.

            Returns:
                A plain result.
            """
            seen.append(pi_bridge.turn_stopped())
            return ToolOutcome("ok")

    app = _BridgeApp(_Recording(), _TOKEN)
    async with _client(app) as client:
        await client.post("/call", json={"tool": "get_x", "args": {}})
    assert seen == [False]
    assert not pi_bridge.turn_stopped()
    await app.close()
    assert app.stop.is_set()
    token = pi_bridge._TURN_STOP.set(app._stops)
    try:
        assert pi_bridge.turn_stopped()
    finally:
        pi_bridge._TURN_STOP.reset(token)


async def test_nested_turn_starts_no_model_call_after_its_parent_stops() -> None:
    """A turn started inside a stopped turn's tool refuses the next model call and ends with an error."""
    parent = pi_bridge.threading.Event()
    token = pi_bridge._TURN_STOP.set((parent,))
    try:
        handlers = _Handlers()
        nested = _BridgeApp(handlers, _TOKEN)
    finally:
        pi_bridge._TURN_STOP.reset(token)
    async with _client(nested) as client:
        await client.post("/v1/chat/completions", json={})
        parent.set()
        response = await client.post("/v1/chat/completions", json={})
    assert len(handlers.bodies) == 1
    assert "[DONE]" not in response.text
    assert isinstance(nested.failure, PiBridgeError)


async def test_a_second_cancel_during_server_shutdown_still_stops_the_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel that lands while the server shuts down does not skip the tool shutdown."""
    started = pi_bridge.asyncio.Event()
    in_shutdown = pi_bridge.asyncio.Event()

    async def slow_shutdown(self: Any, sockets: Any = None) -> None:
        """Hold the server's shutdown open until cancelled.

        Args:
            self: The server.
            sockets: Ignored.
        """
        in_shutdown.set()
        await pi_bridge.asyncio.sleep(3600)

    monkeypatch.setattr(pi_bridge._LoopbackServer, "shutdown", slow_shutdown)
    app = _BridgeApp(_Handlers(), _TOKEN)

    async def hold() -> None:
        """Serve the bridge until cancelled."""
        async with pi_bridge._serve(app):
            started.set()
            await pi_bridge.asyncio.sleep(3600)

    holder = pi_bridge.asyncio.ensure_future(hold())
    await pi_bridge.asyncio.wait_for(started.wait(), timeout=5)
    holder.cancel()
    await pi_bridge.asyncio.wait_for(in_shutdown.wait(), timeout=5)
    holder.cancel()
    await pi_bridge.asyncio.gather(holder, return_exceptions=True)
    assert app.stop.is_set()


def _feed(translator: PiEventTranslator, *updates: dict[str, Any]) -> None:
    """Feed assistant-message updates to the translator.

    Args:
        translator: The translator.
        *updates: ``assistantMessageEvent`` payloads.
    """
    for update in updates:
        translator.feed({"type": "message_update", "assistantMessageEvent": update})


def _translator(events: list[dict]) -> PiEventTranslator:
    """Return a translator for the setup agent's reply tool.

    Args:
        events: Receives the emitted events.

    Returns:
        The translator.
    """
    return PiEventTranslator(
        events.append, reply_tool="submit", reply_arg="assistant_message", pending_skip=frozenset({"submit", "plan"})
    )


def test_translator_maps_thinking_tools_and_submit_reply() -> None:
    """Thinking, pending tool rows and the submit's reply argument become the chat's events."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "thinking_delta", "contentIndex": 0, "delta": "hmm"},
        {"type": "toolcall_start", "contentIndex": 1, "id": "a", "toolName": "list_models"},
        {"type": "toolcall_start", "contentIndex": 2, "id": "b", "toolName": "plan"},
    )
    translator.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse", "content": []}})
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "c", "toolName": "submit"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"assistant_message": "שלו'},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": 'ם"}'},
    )
    translator.feed({"type": "agent_settled"})
    assert events == [
        {"event": "tool_pending_clear", "data": {}},
        {"event": "reasoning_patch", "data": {"chunk": "hmm"}},
        {"event": "tool_pending", "data": {"index": 0, "tool": "list_models"}},
        {"event": "tool_pending_clear", "data": {}},
        {"event": "message_patch", "data": {"chunk": "שלו"}},
        {"event": "message_patch", "data": {"chunk": "ם"}},
    ]
    assert translator.settled


def _submit_deltas(raw: str, size: int) -> list[dict[str, Any]]:
    """Return the updates of one streamed ``submit`` call.

    Args:
        raw: The call's JSON arguments, whole or cut off.
        size: Characters in each streamed delta.

    Returns:
        The start of the call and its deltas.
    """
    return [
        {"type": "toolcall_start", "contentIndex": 0, "id": "c", "toolName": "submit"},
        *(
            {"type": "toolcall_delta", "contentIndex": 0, "delta": raw[at : at + size]}
            for at in range(0, len(raw), size)
        ),
    ]


def _chunks(events: list[dict]) -> str:
    """Return the reply text that the events stream.

    Args:
        events: The emitted events.

    Returns:
        The joined text.
    """
    return "".join(event["data"]["chunk"] for event in events if event["event"] == "message_patch")


@pytest.mark.parametrize("size", [1, 3, 7, 10_000])
@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("reply_at", [0, 1, 4])
def test_submit_reply_streams_whole_at_any_chunk_size(size: int, ascii_only: bool, reply_at: int) -> None:
    """Escapes, emoji and look-alike keys split across deltas still give the exact reply, in any key order.

    Args:
        size: Characters in each streamed delta.
        ascii_only: Whether the JSON escapes text outside ASCII.
        reply_at: The reply's place among the arguments.
    """
    reply = 'שלום 😀 "assistant_message": "no" \\ \\u00e9 \t\n{"a": 1}'
    arguments: list[tuple[str, Any]] = [
        ("note", 'x "assistant_message": "decoy" \\'),
        ("inner", {"assistant_message": "nested", "list": [1, {"assistant_message": "deep"}, "]}"]}),
        ('a "quoted" key 😀', "assistant_message"),
        ("last", None),
    ]
    arguments.insert(reply_at, ("assistant_message", reply))
    events: list[dict] = []
    _feed(_translator(events), *_submit_deltas(json.dumps(dict(arguments), ensure_ascii=ascii_only), size))
    assert _chunks(events) == reply


@pytest.mark.parametrize("size", [1, 5])
@pytest.mark.parametrize(
    ("raw", "streamed"),
    [
        (r'{"note": 1 "assistant_message": "hi"}', ""),
        (r'{"note": nope, "assistant_message": "hi"}', ""),
        (r'{"note": "\x", "assistant_message": "hi"}', ""),
        (r'{} {"assistant_message": "hi"}', ""),
        (r'[{"assistant_message": "hi"}]', ""),
        (r'{"assistant_message": null, "note": "hi"}', ""),
        (r'{"assistant\u005fmessage": "hi"}', "hi"),
        (r'{"assistant_message": "good 1234\ud83d and more text after it"}', "good 1234"),
        (r'{"assistant_message": "good 1234\u12 and more text after it"}', "good 1234"),
    ],
)
def test_submit_reply_stops_at_damaged_json(raw: str, streamed: str, size: int) -> None:
    """Damaged arguments stream only the text before the damage, and never another value.

    Args:
        raw: The call's JSON arguments.
        streamed: The text that may stream.
        size: Characters in each streamed delta.
    """
    events: list[dict] = []
    _feed(_translator(events), *_submit_deltas(raw, size))
    assert _chunks(events) == streamed


@pytest.mark.parametrize("cut", [r'{"note": "half ', r'{"note": 1, "assis', r'{"assistant_message": "Half \ud83d\ud'])
def test_submit_reply_restarts_clean_after_a_dropped_stream(cut: str) -> None:
    """A stream that drops inside a key, a value or an escape leaves nothing behind for the next one.

    Args:
        cut: The arguments received before the drop.
    """
    events: list[dict] = []
    translator = _translator(events)
    _feed(translator, *_submit_deltas(cut, 4))
    dropped = _chunks(events)
    assert dropped == ("Half " if "Half" in cut else "")
    events.clear()
    translator.feed({"type": "turn_start"})
    _feed(translator, *_submit_deltas(json.dumps({"note": "n", "assistant_message": "Whole 😀"}), 4))
    assert _chunks(events) == "Whole 😀"
    assert [event["event"] for event in events].count("message_reset") == bool(dropped)


@pytest.mark.parametrize(
    ("raw", "reply"),
    [
        (json.dumps({"assistant_message": "word " * 4000}), "word " * 4000),
        (json.dumps({"note": "word " * 4000, "assistant_message": "hi"}), "hi"),
        (json.dumps({"note": '"assistant_message": "' * 800, "assistant_message": "hi"}), "hi"),
        (json.dumps({"rows": [{"assistant_message": "x"}] * 600, "assistant_message": "hi"}), "hi"),
        (json.dumps({"word " * 4000: 1, "assistant_message": "hi"}), "hi"),
        ('{"assistant_message: ' + "word " * 4000, ""),
        ('{"assistant_message: ' + r"a\n\u00e9" * 2000, ""),
    ],
    ids=["reply", "argument", "decoys", "rows", "long key", "open key", "open key with escapes"],
)
def test_submit_arguments_are_not_read_again_from_their_start(
    monkeypatch: pytest.MonkeyPatch, raw: str, reply: str
) -> None:
    """The extractor reads each part of long arguments once, so the cost stays linear.

    Args:
        monkeypatch: Counts the text that reaches the JSON parser and the patterns.
        raw: The call's JSON arguments.
        reply: The text that streams.
    """
    parsed_bytes = 0
    scanned = 0
    parse = code.jiter.from_json

    def counted(data: bytes, **options: Any) -> Any:
        """Count one parse.

        Args:
            data: The JSON bytes.
            **options: The parser options.

        Returns:
            The parsed value.
        """
        nonlocal parsed_bytes
        parsed_bytes += len(data)
        return parse(data, **options)

    def counting(find: Callable[..., re.Match[str] | None]) -> Callable[..., re.Match[str] | None]:
        """Wrap a pattern's method so that it counts the characters it reads.

        Args:
            find: The pattern's ``match`` or ``search``.

        Returns:
            The counted method.
        """

        def run(text: str, at: int = 0) -> re.Match[str] | None:
            """Count one scan.

            Args:
                text: The text to scan.
                at: Where the scan starts.

            Returns:
                The match.
            """
            nonlocal scanned
            found = find(text, at)
            scanned += (found.end() if found else len(text)) - at
            return found

        return run

    monkeypatch.setattr(code, "jiter", SimpleNamespace(from_json=counted))
    for name in ("_JSON_STRING_BODY", "_JSON_STRING_SKIP", "_JSON_MARK"):
        pattern = getattr(code, name)
        monkeypatch.setattr(code, name, SimpleNamespace(match=counting(pattern.match), search=counting(pattern.search)))
    events: list[dict] = []
    _feed(_translator(events), *_submit_deltas(raw, 4))
    assert _chunks(events) == reply
    assert parsed_bytes < 3 * len(raw)
    assert scanned <= len(raw)


def test_translator_takes_back_text_written_beside_a_tool_call() -> None:
    """Text that turns out to precede a tool call is reset; a final text answer is kept as the reply."""
    events: list[dict] = []
    translator = _translator(events)
    _feed(translator, {"type": "text_delta", "contentIndex": 0, "delta": "Let me check."})
    translator.feed({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse", "content": []}})
    _feed(translator, {"type": "text_delta", "contentIndex": 0, "delta": "Here it is."})
    final = {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "Here it is."}]}
    translator.feed({"type": "message_end", "message": final})
    assert [event["event"] for event in events] == ["message_patch", "message_reset", "message_patch"]
    assert translator.text_reply == "Here it is."
    assert translator.error is None


def test_translator_resets_text_when_the_submit_starts_and_on_retract() -> None:
    """Text before a submit in the same message is not the reply; a refused submit is taken back."""
    events: list[dict] = []
    translator = _translator(events)
    _feed(
        translator,
        {"type": "text_delta", "contentIndex": 0, "delta": "Draft"},
        {"type": "toolcall_start", "contentIndex": 1, "id": "s", "toolName": "submit"},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '{"assistant_message": "Final'},
        {"type": "text_delta", "contentIndex": 0, "delta": "ignored"},
    )
    translator.retract()
    translator.retract()
    assert [event["event"] for event in events] == ["message_patch", "message_reset", "message_patch", "message_reset"]


class _Clock:
    """A ``time.monotonic`` stand-in that the test moves by hand."""

    def __init__(self, step: float) -> None:
        """Start the clock at zero.

        Args:
            step: Seconds the clock moves on each read.
        """
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        """Move the time by one step, then return it."""
        self.now += self.step
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Give the translator a clock that moves a full second on each read.

    Args:
        monkeypatch: Pytest's patcher.

    Returns:
        The clock; a test sets ``step`` to 0 to hold it still.
    """
    fake = _Clock(1.0)
    monkeypatch.setattr(pi_bridge, "monotonic", fake)
    return fake


def test_streamed_tools_are_the_artifact_tools_that_write_full_content() -> None:
    """The streamed names match the agent's artifact tools, so a rename cannot stop the stream silently."""
    assert pi_bridge.STREAMED_CONTENT_TOOLS < generalist._ARTIFACT_TOOLS
    for body in (ArtifactCreateRequest, ArtifactRewriteRequest):
        assert pi_bridge._STREAMED_ARG in body.model_fields
    assert pi_bridge._STREAMED_ARG not in ArtifactUpdateRequest.model_fields


def test_translator_streams_artifact_content_in_order_with_escapes_decoded(clock: _Clock) -> None:
    """An artifact write call's ``content`` deltas come out as ``tool_args_patch``, keyed like its pending row."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "a", "toolName": "list_models"},
        {"type": "toolcall_start", "contentIndex": 1, "id": "b", "toolName": "create_artifact"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"q": "ignored"}'},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '{"title": "Labels", "content": "<p>שלו'},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": 'ם\\n\\"x\\" \\u00e9'},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '</p>", "kind": "html"}'},
    )
    patches = [event for event in events if event["event"] == "tool_args_patch"]
    assert patches == [
        {"event": "tool_args_patch", "data": {"index": 1, "tool": "create_artifact", "chunk": "<p>שלו"}},
        {"event": "tool_args_patch", "data": {"index": 1, "tool": "create_artifact", "chunk": 'ם\n"x" é'}},
        {"event": "tool_args_patch", "data": {"index": 1, "tool": "create_artifact", "chunk": "</p>"}},
    ]
    assert events.index(patches[0]) > events.index(
        {"event": "tool_pending", "data": {"index": 1, "tool": "create_artifact"}}
    )


def test_translator_streams_two_artifact_calls_apart_and_restarts_each_model_call(clock: _Clock) -> None:
    """Two calls in one message keep their own text; a new model call starts each extractor again."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "a", "toolName": "create_artifact"},
        {"type": "toolcall_start", "contentIndex": 1, "id": "b", "toolName": "rewrite_artifact"},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '{"artifact_id": "x", "content": "B'},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "A'},
    )
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "stale'},
        {"type": "toolcall_start", "contentIndex": 0, "id": "c", "toolName": "create_artifact"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "C"}'},
    )
    assert [event["data"] for event in events if event["event"] == "tool_args_patch"] == [
        {"index": 1, "tool": "rewrite_artifact", "chunk": "B"},
        {"index": 0, "tool": "create_artifact", "chunk": "A"},
        {"index": 0, "tool": "create_artifact", "chunk": "C"},
    ]


def test_translator_parses_artifact_content_at_most_once_per_interval(clock: _Clock) -> None:
    """Deltas inside one interval wait and go out as one chunk; the call's end sends what is left."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    clock.step = 0.0
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "a", "toolName": "create_artifact"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "a'},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": "b"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": "c"},
    )
    clock.now += 1.0
    _feed(translator, {"type": "toolcall_delta", "contentIndex": 0, "delta": "d"})
    _feed(
        translator,
        {"type": "toolcall_delta", "contentIndex": 0, "delta": 'e"}'},
        {"type": "toolcall_end", "contentIndex": 0},
    )
    assert [event["data"]["chunk"] for event in events if event["event"] == "tool_args_patch"] == ["a", "bcd", "e"]


def test_translator_streams_no_args_for_other_tools_and_keeps_the_reply_stream() -> None:
    """Only the artifact write tools stream; ``update_artifact``, other tools and the reply stay as before."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "a", "toolName": "update_artifact"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "x", "find": "a"}'},
        {"type": "toolcall_start", "contentIndex": 1, "id": "b", "toolName": "write_file"},
        {"type": "toolcall_delta", "contentIndex": 1, "delta": '{"content": "y"}'},
        {"type": "toolcall_start", "contentIndex": 2, "id": "c", "toolName": "submit"},
        {"type": "toolcall_delta", "contentIndex": 2, "delta": '{"assistant_message": "Done", "content": "z"}'},
    )
    assert events == [
        {"event": "tool_pending_clear", "data": {}},
        {"event": "tool_pending", "data": {"index": 0, "tool": "update_artifact"}},
        {"event": "tool_pending", "data": {"index": 1, "tool": "write_file"}},
        {"event": "message_patch", "data": {"chunk": "Done"}},
    ]


def test_translator_streams_nothing_when_no_artifact_tool_is_called() -> None:
    """With the artifacts setting off the agent has no artifact tools, so no call and no patch comes out."""
    events: list[dict] = []
    translator = _translator(events)
    translator.feed({"type": "turn_start"})
    _feed(
        translator,
        {"type": "toolcall_start", "contentIndex": 0, "id": "a", "toolName": "list_models"},
        {"type": "toolcall_delta", "contentIndex": 0, "delta": '{"content": "x"}'},
    )
    assert not [event for event in events if event["event"] == "tool_args_patch"]


def test_translator_records_a_model_error() -> None:
    """A message that ends in error marks the turn failed."""
    translator = _translator([])
    failed = {"role": "assistant", "stopReason": "error", "errorMessage": "502 from relay", "content": []}
    translator.feed({"type": "message_end", "message": failed})
    translator.feed({"type": "message_end", "message": {"role": "user", "content": []}})
    assert translator.error == "502 from relay"


_FAKE_PI = r"""
import json, os, sys, urllib.request

url, token = os.environ["SKYNET_BRIDGE_URL"], os.environ["SKYNET_BRIDGE_TOKEN"]
headers = {"authorization": "Bearer " + token, "content-type": "application/json"}


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url + path, data=data, headers=headers, method="GET" if data is None else "POST")
    try:
        return urllib.request.urlopen(request).read().decode()
    except Exception as error:
        return str(error)


def out(record):
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


with open(__RECORD__, "w") as handle:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, handle)
command = json.loads(sys.stdin.readline())
out({"type": "response", "command": "prompt", "success": __PROMPT_OK__, "error": "no model"})
specs = json.loads(call("/tools"))
out({"type": "turn_start"})
call("/v1/chat/completions", {"messages": [{"role": "user", "content": command["message"]}]})
call("/call", {"tool": specs[0]["name"], "args": {"q": "a"}})
if __SETTLE__:
    out({"type": "agent_settled"})
sys.stdin.read()
"""


def _fake_pi(tmp_path: Path, *, prompt_ok: bool = True, settle: bool = True) -> tuple[str, Path]:
    """Write an executable stand-in for ``pi`` that speaks the RPC protocol.

    Args:
        tmp_path: Directory for the script and its record.
        prompt_ok: Whether it accepts the prompt command.
        settle: Whether it emits ``agent_settled``; else it exits early.

    Returns:
        The executable path and the file it records its argv and env in.
    """
    record = tmp_path / "record.json"
    body = (
        _FAKE_PI.replace("__RECORD__", repr(str(record)))
        .replace("__PROMPT_OK__", repr(prompt_ok))
        .replace("__SETTLE__", repr(settle))
    )
    if not settle:
        body = body.replace("sys.stdin.read()", "sys.exit(3)")
    script = tmp_path / "pi"
    script.write_text(f"#!{sys.executable}\n{body}")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script), record


async def test_run_turn_drives_pi_and_stops_it(tmp_path: Path) -> None:
    """A turn starts Pi with the allow-listed command, serves its calls and ends when Pi settles."""
    binary, record = _fake_pi(tmp_path)
    handlers = _Handlers()
    events: list[dict] = []
    await run_pi_turn(binary=binary, handlers=handlers, translator=_translator(events), prompt="hello")
    seen = json.loads(record.read_text())
    assert seen["argv"] == pi_command(binary)[1:]
    assert set(seen["env"]) <= {
        "PATH", "HOME", "PI_CODING_AGENT_DIR", "PI_OFFLINE", "PI_SKIP_VERSION_CHECK", "PI_TELEMETRY",
        "SKYNET_BRIDGE_URL", "SKYNET_BRIDGE_TOKEN", "__CF_USER_TEXT_ENCODING", "LC_CTYPE",
    }  # fmt: skip
    assert seen["env"]["SKYNET_BRIDGE_URL"].startswith("http://127.0.0.1:")
    assert handlers.bodies[0]["messages"] == [{"role": "user", "content": "hello"}]
    assert handlers.calls == [("get_x", {"q": "a"})]
    assert events == [{"event": "tool_pending_clear", "data": {}}]
    # The private agent directory is removed with the turn.
    assert not await anyio.Path(seen["env"]["HOME"]).exists()


# The lock shows whether this process still runs, and Windows does not delete a folder that a process works in.
_HOLD_A_LOCK = """
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, __BACKEND__)
from core.platform_compat import lock_file
held = open(__LOCK__, "a")
lock_file(held)
"""


def _launched_pi(tmp_path: Path) -> tuple[str, Path, Path]:
    """Write a launcher that starts the scripted Pi as its child, as ``pi.cmd`` of the Windows app does.

    Args:
        tmp_path: Directory for the scripts.

    Returns:
        The launcher, the file that Pi records its env in, and the file that Pi locks while it runs.
    """
    script, record = _fake_pi(tmp_path)
    lock = tmp_path / "lock"
    hold = _HOLD_A_LOCK.replace("__BACKEND__", repr(str(Path(__file__).parents[3]))).replace(
        "__LOCK__", repr(str(lock))
    )
    child = tmp_path / "child.py"
    # Pi on Windows does not end with its launcher, so this one does not end with its input.
    child.write_text(hold + Path(script).read_text().replace("sys.stdin.read()", "import time; time.sleep(60)"))
    if IS_WINDOWS:
        launcher = tmp_path / "launcher.cmd"
        chcp = r"%SystemRoot%\System32\chcp.com"
        launcher.write_text(f'@echo off\n"{chcp}" 65001 >nul\n"{sys.executable}" "{child}" %*\nexit /b %errorlevel%\n')
    else:
        launcher = tmp_path / "launcher"
        launcher.write_text(f'#!/bin/sh\n"{sys.executable}" "{child}" "$@"\nexit $?\n')
        launcher.chmod(0o755)
    return str(launcher), record, lock


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("patched", marks=pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")),
    ]
)
def windows_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the Windows path of the bridge, on real Windows and on Unix.

    Args:
        monkeypatch: Sets the platform flag.
    """
    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)


@pytest.mark.usefixtures("windows_bridge")
@pytest.mark.parametrize("end", ["settled", "error", "client left", "task cancelled"])
async def test_a_windows_turn_ends_the_launcher_and_pi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, end: str
) -> None:
    """No process and no folder stays after a turn, whatever ends it, and the turn's own result reaches the caller."""
    binary, record, lock = _launched_pi(tmp_path)
    in_tool = asyncio.Event()

    class _Waiting(_Handlers):
        """Handlers whose tool runs until the turn stops."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Wait for the stop.

            Args:
                name: The tool name.
                args: The call's arguments.

            Returns:
                Never.
            """
            in_tool.set()
            await anyio.sleep(60)
            raise AssertionError("the turn did not stop")

    stop = _BudgetStopError("budget reached")
    handlers = _Handlers(fail=stop if end == "error" else None) if end in {"settled", "error"} else _Waiting()
    turn = run_pi_turn(binary=binary, handlers=handlers, translator=_translator([]), prompt="q")
    if end == "settled":
        await turn
    elif end == "error":
        with pytest.raises(_BudgetStopError):
            await turn
    elif end == "client left":
        async with anyio.create_task_group() as group:
            group.start_soon(lambda: turn)
            await in_tool.wait()
            group.cancel_scope.cancel()
    else:
        task = asyncio.ensure_future(turn)
        await in_tool.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with lock.open("a") as file:
        lock_file(file, blocking=False)
    folder = Path(json.loads(record.read_text())["env"]["HOME"])
    assert not folder.exists()  # noqa: ASYNC240 - one stat of a local folder
    assert "Pi" not in caplog.text


async def test_a_launcher_that_ended_first_still_ends_its_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pi can outlive its launcher on Windows, and then only the job leads to it."""
    job = Job(7)
    calls: list[tuple] = []
    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(pi_bridge, "remember", lambda _pid: job)
    monkeypatch.setattr(pi_bridge, "end_session", lambda pid, **kwargs: calls.append((pid, kwargs)))
    monkeypatch.setattr(pi_bridge, "forget", lambda pid: calls.append((pid, "forget")))
    launcher = await pi_bridge._PiProcess.start([sys.executable, "-c", ""], dict(os.environ), tmp_path)
    await launcher._proc.wait()

    await launcher.stop()

    pid = launcher._proc.pid
    assert calls == [(pid, {"leader_reaped": True, "job": job}), (pid, "forget")]


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
async def test_pi_ends_when_only_its_launcher_was_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another program can end ``pi.cmd`` alone, and the turn still leaves no process and no folder."""
    binary, record, lock = _launched_pi(tmp_path)
    in_tool = asyncio.Event()
    started: list[asyncio.subprocess.Process] = []
    start = asyncio.create_subprocess_exec

    async def kept_start(*argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
        """Start the process and keep it for the test.

        Args:
            *argv: The command line.
            **kwargs: The options.

        Returns:
            The process.
        """
        started.append(await start(*argv, **kwargs))
        return started[-1]

    class _Waiting(_Handlers):
        """Handlers whose tool runs until the turn stops."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Wait for the stop.

            Args:
                name: The tool name.
                args: The call's arguments.

            Returns:
                Never.
            """
            in_tool.set()
            await anyio.sleep(60)
            raise AssertionError("the turn did not stop")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", kept_start)
    turn = run_pi_turn(binary=binary, handlers=_Waiting(), translator=_translator([]), prompt="q")
    task = asyncio.ensure_future(turn)
    await in_tool.wait()
    started[0].kill()
    with anyio.fail_after(10):
        # Some Python versions end wait() only when Pi, too, closes the pipes.
        while started[0].returncode is None:  # noqa: ASYNC110 - see above
            await anyio.sleep(0.05)
    with lock.open("a") as file, pytest.raises(OSError):
        lock_file(file, blocking=False)

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, PiBridgeError):
        await task

    with lock.open("a") as file:
        lock_file(file, blocking=False)
    folder = Path(json.loads(record.read_text())["env"]["HOME"])
    assert not folder.exists()  # noqa: ASYNC240 - one stat of a local folder


async def test_a_folder_that_windows_still_holds_is_deleted_a_moment_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """A killed process can hold its files for a moment."""
    tries: list[Path] = []

    def held_twice(folder: Path) -> None:
        """Delete the folder on the third try only.

        Args:
            folder: The folder.
        """
        tries.append(folder)
        if len(tries) == 3:
            shutil.rmtree(folder)

    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(pi_bridge, "remove_tree", held_twice)
    async with pi_bridge._turn_folder() as root:
        pass
    assert not root.exists()
    assert tries == [root] * 3


async def test_a_client_that_leaves_does_not_stop_the_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """The folder still goes when the cancel of the turn lands in the wait between two tries."""
    ready = asyncio.Event()

    def held_until_ready(folder: Path) -> None:
        """Delete the folder only after the cancel.

        Args:
            folder: The folder.
        """
        if ready.is_set():
            shutil.rmtree(folder)

    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(pi_bridge, "remove_tree", held_until_ready)
    with anyio.CancelScope() as client:
        async with pi_bridge._turn_folder() as root:
            client.cancel()
            asyncio.get_running_loop().call_soon(ready.set)
    gone = not root.exists()
    shutil.rmtree(root, ignore_errors=True)
    assert gone


@pytest.mark.skipif(IS_WINDOWS, reason="needs real Unix")
async def test_a_read_only_subfolder_goes_with_the_turn_on_unix() -> None:
    """The delete on Mac and Linux opens a folder that forbids changes."""
    async with pi_bridge._turn_folder() as root:
        locked = root / "locked"
        locked.mkdir()
        (locked / "file").touch()
        locked.chmod(0o500)
    gone = not root.exists()
    if not gone:
        locked.chmod(0o700)
        shutil.rmtree(root)
    assert gone


async def test_a_folder_that_stays_goes_to_the_log_and_not_to_the_chat(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The turn ended well, so a cleanup failure on Windows must not turn it into an error."""
    monkeypatch.setattr(pi_bridge, "IS_WINDOWS", True)
    monkeypatch.setattr(pi_bridge, "_FOLDER_REMOVE_SECONDS", 0.2)
    monkeypatch.setattr(pi_bridge, "remove_tree", lambda _folder: None)
    async with pi_bridge._turn_folder() as root:
        pass
    shutil.rmtree(root)
    assert str(root) in caplog.text


async def test_run_turn_re_raises_a_relay_failure_as_itself(tmp_path: Path) -> None:
    """A budget stop in the model relay ends the turn with that same exception."""
    binary, _ = _fake_pi(tmp_path)
    stop = _BudgetStopError("budget reached")
    with pytest.raises(_BudgetStopError) as caught:
        await run_pi_turn(binary=binary, handlers=_Handlers(fail=stop), translator=_translator([]), prompt="q")
    assert caught.value is stop


@pytest.mark.parametrize("cause", [TRAFFIC_USED, None])
@pytest.mark.parametrize("place", ["model", "tool"])
async def test_run_turn_re_raises_a_stop_and_does_no_more_work(tmp_path: Path, place: str, cause: str | None) -> None:
    """A stop is no ``Exception``, and it must still end the turn with its cause."""
    binary, _ = _fake_pi(tmp_path)
    stop = BudgetReached("stopped", cause)
    handlers = _Handlers(fail=stop) if place == "model" else _Handlers(tool_fail=stop)
    with pytest.raises(BudgetReached) as caught:
        await run_pi_turn(binary=binary, handlers=handlers, translator=_translator([]), prompt="q")
    assert caught.value is stop
    assert (len(handlers.bodies), len(handlers.calls)) in ({(1, 0), (1, 1)} if place == "model" else {(1, 1)})


async def test_a_stop_goes_before_an_earlier_failure() -> None:
    """The caller must hear the stop, because an ordinary failure lets it go on with paid work."""
    app = _BridgeApp(_Handlers(fail=RuntimeError("provider down")), _TOKEN)
    stop = BudgetReached("stopped", TRAFFIC_USED)
    async with _client(app) as client:
        await client.post("/v1/chat/completions", json={})
        app._handlers = _Handlers(tool_fail=stop)
        reply = await client.post("/call", json={"tool": "get_x", "args": {}})
        app._handlers = _Handlers(tool_fail=RuntimeError("boom"))
        await client.post("/call", json={"tool": "get_x", "args": {}})
    assert reply.json()["ok"] is False
    assert app.failure is stop


def _leave_during_the_call(script: Path) -> None:
    """Make the scripted Pi exit one second after it starts its tool call.

    Args:
        script: The scripted Pi.
    """
    leave = 'import threading; threading.Timer(1.0, os._exit, (3,)).start()\ncall("/call"'
    script.write_text(script.read_text().replace('call("/call"', leave))


async def test_a_stop_of_a_tool_that_the_turn_leaves_is_kept(tmp_path: Path) -> None:
    """Pi can exit while a tool runs, and the stop that the tool raises then still ends the turn."""
    binary, _ = _fake_pi(tmp_path)
    _leave_during_the_call(Path(binary))
    stop = BudgetReached("stopped", TRAFFIC_USED)

    class _Slow(_Handlers):
        """Handlers whose tool stops only when the turn cancels it."""

        async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            """Wait for the cancel, then stop.

            Args:
                name: The tool name.
                args: The call's arguments.

            Raises:
                BudgetReached: Always.
            """
            try:
                await anyio.sleep(60)
            finally:
                raise stop

    with pytest.raises(BudgetReached) as caught:
        await run_pi_turn(binary=binary, handlers=_Slow(), translator=_translator([]), prompt="q")
    assert caught.value is stop


async def test_a_dropped_model_stream_keeps_a_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that stops on its cancel ends the turn, although nobody reads the stream any more."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)
    stop = BudgetReached("stopped", TRAFFIC_USED)

    class _Stopping(_Handlers):
        """Handlers whose model call stops only when it is cancelled."""

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Wait for the cancel, then stop.

            Args:
                body: Pi's request.

            Yields:
                Nothing.

            Raises:
                BudgetReached: Always.
            """
            try:
                await anyio.sleep(60)
                yield ""
            finally:
                raise stop

    app = _BridgeApp(_Stopping(), _TOKEN)
    stream = await _complete_stream(app._handlers, app)
    assert await anext(stream) == b": keepalive\n\n"
    await stream.aclose()
    assert app.failure is stop


async def test_run_turn_reports_a_rejected_prompt_and_an_early_exit(tmp_path: Path) -> None:
    """Pi refusing the prompt, or exiting before it settles, fails the turn with a bridge error."""
    binary, _ = _fake_pi(tmp_path, prompt_ok=False)
    with pytest.raises(PiBridgeError, match="rejected prompt: no model"):
        await run_pi_turn(binary=binary, handlers=_Handlers(), translator=_translator([]), prompt="q")
    other = tmp_path / "early"
    other.mkdir()
    binary, _ = _fake_pi(other, settle=False)
    with pytest.raises(PiBridgeError, match="exited before the turn finished"):
        await run_pi_turn(binary=binary, handlers=_Handlers(), translator=_translator([]), prompt="q")


def test_pi_available_checks_the_path(tmp_path: Path) -> None:
    """The check finds an executable by path and reports a missing one."""
    binary, _ = _fake_pi(tmp_path)
    assert pi_bridge.pi_available(binary)
    assert not pi_bridge.pi_available(str(tmp_path / "missing-pi"))


async def test_run_turn_without_pi_fails_with_a_clear_error(tmp_path: Path) -> None:
    """A missing ``pi`` executable fails the turn before any model call; there is no other harness."""
    handlers = _Handlers()
    with pytest.raises(PiBridgeError, match=r"install Pi 1\.10\.0"):
        await run_pi_turn(
            binary=str(tmp_path / "missing-pi"), handlers=handlers, translator=_translator([]), prompt="q"
        )


_REAL_PI = os.environ.get("PI_BINARY") or shutil.which("pi")


@pytest.mark.skipif(not _REAL_PI, reason="needs the pinned pi binary (set PI_BINARY)")
async def test_real_pi_loads_the_tool_bridge_and_calls_a_tool() -> None:
    """The pinned Pi loads only the tool-bridge extension and runs a tool call through it."""
    calls = iter(
        [
            {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "get_x", "arguments": '{"q": "a"}'}}]},
            {"content": "done"},
        ]
    )  # fmt: skip

    class _Scripted(_Handlers):
        """Answers one tool call, then a text reply."""

        async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
            """Stream the next scripted message.

            Args:
                body: Pi's request.

            Yields:
                Stream chunks as JSON strings.
            """
            self.bodies.append(body)
            delta = next(calls)
            finish = "tool_calls" if "tool_calls" in delta else "stop"
            yield json.dumps({"id": "r", "object": "chat.completion.chunk", "model": "m", "choices": [{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": finish}]})  # fmt: skip

    handlers = _Scripted()
    events: list[dict] = []
    translator = _translator(events)
    await run_pi_turn(binary=str(_REAL_PI), handlers=handlers, translator=translator, prompt="go")
    assert handlers.calls == [("get_x", {"q": "a"})]
    assert translator.text_reply == "done"
    tools = {tool["function"]["name"] for tool in handlers.bodies[0]["tools"]}
    assert tools == {"get_x", "submit"}
    assert handlers.bodies[1]["messages"][-1] == {"role": "tool", "content": "x=a", "tool_call_id": "c1"}


async def test_a_script_step_past_the_body_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge stops reading a too large body, says why, and never runs the step.

    Args:
        monkeypatch: Lowers the limit.
    """
    steps: list[dict[str, Any]] = []

    class _Scripts(_Handlers):
        """Handlers of a turn with code mode."""

        async def code_step(self, body: dict[str, Any]) -> dict[str, Any]:
            """Note the step.

            Args:
                body: The step.

            Returns:
                An empty answer.
            """
            steps.append(body)
            return {"ok": True}

    monkeypatch.setattr(pi_bridge, "MAX_CODE_BODY_BYTES", 100)
    async with _client(_BridgeApp(_Scripts(), _TOKEN)) as client:
        assert (await client.post("/code", json={"step": "a"})).json() == {"ok": True}
        refused = await client.post("/code", json={"step": "b", "text": "x" * 200})
    assert refused.status_code == 413
    assert "too much data" in refused.json()["error"]
    assert steps == [{"step": "a"}]


async def test_a_tool_call_whose_reply_stream_was_dropped_is_not_lost(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The server drops the reply stream at a stop, so nobody reads a tool that fails after it."""
    monkeypatch.setattr(pi_bridge, "_KEEPALIVE_SECONDS", 0.01)
    release = asyncio.Event()

    async def tool(_name: str, _args: dict[str, Any]) -> ToolOutcome:
        """Fail after the stop."""
        await release.wait()
        raise RuntimeError("the tool failed")

    app = _BridgeApp(cast(Any, _Handlers()), _TOKEN)
    monkeypatch.setattr(app, "_run_tool", tool)

    async def body() -> dict[str, Any]:
        """Return the call."""
        return {"tool": "get_x", "args": {}}

    request: Any = SimpleNamespace(headers={"authorization": f"Bearer {_TOKEN}"}, json=body)
    async with quiet_background(caplog):
        response: Any = await app._call(request)
        assert await anext(response.body_iterator) == b" "
        await response.body_iterator.aclose()
        release.set()
    assert [record.levelname for record in caplog.records] == ["WARNING"]


async def test_a_turn_waits_for_its_last_read_of_pi_to_stop(caplog: pytest.LogCaptureFixture) -> None:
    """A tool failure ends the turn while a read of Pi waits; a read that fails on its cancel is logged once."""
    app = _BridgeApp(cast(Any, _Handlers()), _TOKEN)
    stopped: list[bool] = []

    async def records() -> AsyncIterator[dict[str, Any]]:
        """Wait for a record, and fail slowly on the cancel."""
        try:
            app.failed.set()
            await asyncio.Event().wait()
            yield {}
        finally:
            await asyncio.sleep(0.02)
            stopped.append(True)
            raise RuntimeError("the read broke")

    async def send(_record: dict[str, Any]) -> None:
        """Take a command.

        Args:
            _record: Unused.
        """

    pi: Any = SimpleNamespace(send=send, records=records, stderr_tail=lambda: "")
    async with quiet_background(caplog) as expected:
        await pi_bridge._drive(pi, app, _translator([]), "go")
        assert stopped == [True]
        expected.append("A task that nobody waits for any more failed")


async def test_a_tool_gets_no_half_character_from_the_model() -> None:
    """Pi sends half a character of the model's arguments as an ASCII escape, which reads back as a half (SM-i-2)."""
    handlers = _Handlers()
    args = {"q": "a \ud83d", "k\ud83d": ["\ud83d\ude00"]}
    async with _client(_BridgeApp(handlers, _TOKEN)) as client:
        body = json.dumps({"tool": "get_x", "args": args})
        assert (await client.post("/call", content=body)).status_code == 200
    assert handlers.calls == [("get_x", {"q": "a ?", "k?": ["😀"]})]
