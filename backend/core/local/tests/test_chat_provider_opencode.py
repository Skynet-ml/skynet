"""Tests for the ``opencode serve`` chat provider, against a fake server that speaks OpenCode's HTTP and SSE format."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sys
import textwrap
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.local.chat_providers import opencode
from core.local.chat_providers.base import (
    PROVIDER_CAPABILITIES,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    ChatMode,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    McpEndpoint,
    PlanStep,
    PlanUpdated,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    SignedOutModels,
    TextDelta,
    ToolFinished,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageUpdated,
    UserInputRequested,
)

# The fake replays the event shapes of a live opencode 1.18.31 server and its /doc
# OpenAPI: `data: {"id","type","properties"}` SSE lines, basic auth "opencode:<password>".
_FAKE = textwrap.dedent(
    """
    import base64, json, os, queue, re, sys, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    port = int(next(a for a in sys.argv if a.startswith("--port=")).split("=")[1])
    log_path = os.environ.get("FAKE_OC_LOG")
    scenario = os.environ.get("FAKE_OC_SCENARIO", "text")
    auth = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_SERVER_PASSWORD"]).encode()).decode()
    events = queue.Queue()
    S = "ses_new"

    def log(entry):
        if log_path:
            with open(log_path, "a") as f:
                f.write(json.dumps(entry) + "\\n")

    log({"argv": sys.argv[1:], "config": os.environ.get("OPENCODE_CONFIG_CONTENT"),
         "secret": os.environ.get("OPENAI_API_KEY"), "flags": os.environ.get("OPENCODE_FLAGS")})

    def emit(kind, **props):
        events.put({"id": "evt", "type": kind, "properties": props})

    def part(**fields):
        emit("message.part.updated", sessionID=S, part={"sessionID": S, **fields}, time=1)

    def tool(status, **state):
        part(id="prt_t", messageID="msg_a", type="tool", callID="call_1", tool="bash",
             state={"status": status, "input": {"command": "ls"}, **state})

    def run():
        emit("session.status", sessionID=S, status={"type": "busy"})
        emit("message.updated", sessionID=S, info={"id": "msg_u", "sessionID": S, "role": "user"})
        part(id="prt_u", messageID="msg_u", type="text", text="hi")
        emit("message.updated", sessionID=S, info={"id": "msg_a", "sessionID": S, "role": "assistant"})
        if scenario == "text":
            part(id="prt_r", messageID="msg_a", type="reasoning", text="")
            emit("message.part.delta", sessionID=S, messageID="msg_a", partID="prt_r", field="text", delta="think")
            part(id="prt_x", messageID="msg_a", type="text", text="Hel")
            emit("message.part.delta", sessionID=S, messageID="msg_a", partID="prt_x", field="text", delta="lo")
            part(id="prt_x", messageID="msg_a", type="text", text="Hello")
            tool("running", title="ls")
            tool("completed", title="ls", output="a.txt")
            emit("session.status", sessionID=S, status={"type": "idle"})
            emit("session.idle", sessionID=S)
        elif scenario == "approval":
            tool("pending")
            emit("permission.asked", id="per_1", sessionID=S, permission="bash", patterns=["rm x"],
                 metadata={}, always=["rm *"], tool={"messageID": "msg_a", "callID": "call_1"})
            emit("permission.asked", id="per_other", sessionID="ses_someone_else", permission="bash",
                 patterns=["x"], metadata={}, always=[])
        elif scenario == "script":
            def execute(status, calls, **state):
                part(id="prt_x", messageID="msg_a", type="tool", callID="call_x", tool="execute",
                     state={"status": status, "input": {"code": "await tools.bash()"},
                            "metadata": {"toolCalls": calls}, **state})
            bash = {"tool": "bash", "input": {"command": "ls", "description": "List files"}}
            write = {"tool": "write", "input": {"filePath": "/w/a.py"}}
            execute("running", [])
            execute("running", [{**bash, "status": "running"}])
            emit("permission.asked", id="per_1", sessionID=S, permission="edit", patterns=["/w/a.py"],
                 metadata={}, always=[], tool={"messageID": "msg_a", "callID": "call_x"})
        elif scenario == "features":
            emit("todo.updated", sessionID=S, todos=[
                {"content": "plan", "status": "completed", "priority": "high"},
                {"content": "build", "status": "in_progress", "priority": "high"},
                {"content": "drop", "status": "cancelled", "priority": "low"},
                {"content": "", "status": "pending", "priority": "low"}])
            part(id="prt_b", messageID="msg_a", type="tool", callID="call_b", tool="bash",
                 state={"status": "running", "input": {"command": "make"}, "metadata": {"output": "build"}})
            part(id="prt_b", messageID="msg_a", type="tool", callID="call_b", tool="bash",
                 state={"status": "running", "input": {"command": "make"}, "metadata": {"output": "build ok"}})
            part(id="prt_b", messageID="msg_a", type="tool", callID="call_b", tool="bash",
                 state={"status": "completed", "input": {"command": "make"}, "output": "build ok",
                        "title": "make", "metadata": {"output": "build ok", "exit": 2}})
            part(id="prt_e", messageID="msg_a", type="tool", callID="call_e", tool="edit",
                 state={"status": "completed", "input": {"filePath": "/w/a.py"}, "output": "", "title": "a.py",
                        "metadata": {"diff": "--- a\\n+++ b\\n"}})
            part(id="prt_k", messageID="msg_a", type="tool", callID="call_k", tool="task",
                 state={"status": "running", "input": {"prompt": "look"}, "title": "explore",
                        "metadata": {"sessionId": "ses_child"}})
            emit("message.updated", sessionID="ses_child", info={"id": "msg_c", "sessionID": "ses_child", "role": "assistant"})
            emit("message.part.updated", sessionID="ses_child", part={"id": "prt_c", "sessionID": "ses_child",
                 "messageID": "msg_c", "type": "text", "text": "child says"})
            emit("message.part.updated", sessionID="ses_child", part={"id": "prt_ct", "sessionID": "ses_child",
                 "messageID": "msg_c", "type": "tool", "callID": "call_c", "tool": "read",
                 "state": {"status": "running", "input": {"filePath": "x"}}})
            emit("session.status", sessionID="ses_child", status={"type": "idle"})
            emit("message.part.updated", sessionID="ses_other", part={"id": "prt_o", "sessionID": "ses_other",
                 "messageID": "msg_o", "type": "text", "text": "not mine"})
            part(id="prt_s", messageID="msg_a", type="step-finish", reason="stop", cost=0,
                 tokens={"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 30, "write": 10}})
            part(id="prt_s", messageID="msg_a", type="step-finish", reason="stop", cost=0,
                 tokens={"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 30, "write": 10}})
            emit("session.compacted", sessionID=S)
            emit("session.idle", sessionID=S)
        elif scenario == "question":
            emit("question.asked", id="que_1", sessionID=S, questions=[
                {"question": "Which db?", "header": "DB choice", "options": [
                    {"label": "pg", "description": "Postgres"}, {"label": "lite", "description": ""}],
                 "multiple": True},
                {"question": "", "header": "", "options": []}])
        elif scenario == "error":
            emit("session.error", sessionID=S, error={"name": "APIError", "data": {"message": "quota gone"}})
        elif scenario == "crash":
            os._exit(1)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def answer(self, body, code=200):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self, method):
            global S
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            log({"method": method, "path": url.path, "query": parse_qs(url.query), "body": body})
            if self.headers.get("Authorization") != auth:
                return self.answer({"error": "unauthorized"}, 401)
            if url.path == "/api/info" or (scenario == "page" and url.path == "/event"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html;charset=UTF-8")
                self.end_headers()
                self.wfile.write(b"<!doctype html><html></html>")
                return
            if url.path == "/event":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"type":"server.connected","properties":{}}\\n\\n')
                self.wfile.flush()
                while True:
                    self.wfile.write(("data: " + json.dumps(events.get()) + "\\n\\n").encode())
                    self.wfile.flush()
            if url.path == "/provider":
                return self.answer({"connected": ["opencode"], "default": {}, "all": [
                    {"id": "opencode", "models": {"z": {"id": "z", "name": "Zed"}, "a": {"id": "a", "name": "Ant"},
                     "big-pickle": {"id": "big-pickle", "variants": {"high": {}},
                                    "limit": {"context": 200000, "output": 32000}}}},
                    {"id": "anthropic", "models": {"c": {"id": "c", "name": "Claude"}}}]})
            if url.path == "/session" and method == "POST":
                return self.answer({"id": S})
            match = re.fullmatch(r"/session/([^/]+)(/.*)?", url.path)
            if match and method == "PATCH":
                S = match.group(1)
                return self.answer({"id": S})
            if match and match.group(2) == "/message" and method == "GET":
                return self.answer([
                    {"info": {"id": "msg_u1", "role": "user"}, "parts": []},
                    {"info": {"id": "msg_a1", "role": "assistant"}, "parts": []},
                    {"info": {"id": "msg_u2", "role": "user"}, "parts": [{"type": "text", "text": "go"}]},
                    {"info": {"id": "msg_a2", "role": "assistant"}, "parts": []},
                    {"info": {"id": "msg_c", "role": "user"}, "parts": [{"type": "compaction", "auto": True}]},
                    {"info": {"id": "msg_s", "role": "assistant", "summary": True}, "parts": []},
                    {"info": {"id": "msg_k", "role": "user"},
                     "parts": [{"type": "text", "text": "Continue", "synthetic": True}]},
                    {"info": {"id": "msg_a3", "role": "assistant"}, "parts": []}])
            if url.path == "/command":
                if (entry := os.environ.get("FAKE_OC_ENTRY")):
                    return self.answer([{"name": "check", "template": "Check", **json.loads(entry)}])
                if (template := os.environ.get("FAKE_OC_TEMPLATE")):
                    return self.answer([{"name": "review", "template": json.loads(template)}])
                return self.answer([{"name": "review", "template": "Review $ARGUMENTS"},
                                    {"name": "ship", "template": "Ship", "agent": "build"},
                                    {"name": "think", "template": "Think", "agent": "plan"}])
            if match and match.group(2) == "/command":
                threading.Thread(target=run).start()
                return self.answer({"info": {"id": "msg_cmd"}, "parts": []})
            if match and match.group(2) == "/fork":
                return self.answer({"id": "ses_fork"})
            if match and match.group(2) == "/prompt_async":
                self.send_response(204)
                self.end_headers()
                if (body["parts"][0]["text"]) != "steer":
                    threading.Thread(target=run).start()
                return
            if url.path == "/question/que_1/reply":
                emit("session.idle", sessionID=S)
                return self.answer(True)
            if match and match.group(2) == "/abort":
                emit("session.error", sessionID=S, error={"name": "MessageAbortedError", "data": {}})
                emit("session.status", sessionID=S, status={"type": "idle"})
                return self.answer(True)
            if url.path == "/permission/per_1/reply":
                if body["reply"] == "once":
                    tool("completed", title="rm", output="done")
                    emit("session.idle", sessionID=S)
                else:
                    tool("error", error="The user rejected permission")
                    emit("session.idle", sessionID=S)
                return self.answer(True)
            return self.answer(True)

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

        def do_PATCH(self):
            self.handle_any("PATCH")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print(f"opencode server listening on http://127.0.0.1:{port}", flush=True)
    server.serve_forever()
    """
)


@pytest.fixture
def fake_opencode(tmp_path: Path) -> Path:
    """Write the fake ``opencode`` executable.

    Args:
        tmp_path: The test's folder.

    Returns:
        The executable's path.
    """
    path = tmp_path / "opencode"
    path.write_text(f"#!{sys.executable}\n{_FAKE}")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _config(tmp_path: Path, scenario: str, mode: ChatMode = ChatMode.SUPERVISED, **extra: Any) -> SessionConfig:
    """Build a session config that points the fake at a scenario.

    Args:
        tmp_path: The test's folder.
        scenario: The fake's scenario.
        mode: The runtime mode.
        **extra: Other ``SessionConfig`` fields.

    Returns:
        The config.
    """
    return SessionConfig(
        model="opencode/big-pickle",
        cwd=tmp_path,
        mode=mode,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123"),
        env={"FAKE_OC_LOG": str(tmp_path / "log.jsonl"), "FAKE_OC_SCENARIO": scenario},
        **extra,
    )


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read what the fake received.

    Args:
        tmp_path: The test's folder.

    Returns:
        The logged entries.
    """
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]


def _request(tmp_path: Path, method: str, path: str) -> dict[str, Any]:
    """Return the first logged request for a route.

    Args:
        tmp_path: The test's folder.
        method: The HTTP method.
        path: The route.

    Returns:
        The logged request.
    """
    return next(e for e in _log(tmp_path) if e.get("method") == method and e.get("path") == path)


async def _collect(session: opencode.OpenCodeSession, config: SessionConfig, prompt: str = "hi") -> list[Any]:
    """Run one turn and collect its events.

    Args:
        session: The session.
        config: The session config.
        prompt: The user's message.

    Returns:
        The events.
    """
    return [event async for event in session.run_turn(config, prompt)]


async def test_text_turn_maps_parts_and_sends_the_t3_requests(fake_opencode: Path, tmp_path: Path) -> None:
    """Map text, reasoning and tool parts; add MCP, create the session, prompt with the system prompt.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    config = _config(tmp_path, "text", system_prompt="be brief")
    try:
        events = await _collect(session, config)
    finally:
        await session.close()
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta("Hel"), TextDelta("lo")]
    assert [e for e in events if isinstance(e, ReasoningDelta)] == [ReasoningDelta("think")]
    assert ToolStarted("call_1", "bash", "ls", {"command": "ls"}, "command") in events
    assert ToolFinished("call_1", "a.txt") in events
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert sum(isinstance(e, TurnCompleted) for e in events) == 1

    start = _log(tmp_path)[0]
    assert start["argv"][0] == "serve"
    assert start["argv"][1] == "--hostname=127.0.0.1"
    assert start["config"] == "{}"
    assert start["secret"] is None
    mcp = _request(tmp_path, "POST", "/mcp")
    assert mcp["body"] == {
        "name": "skynet",
        "config": {
            "type": "remote",
            "url": "http://127.0.0.1:9/mcp",
            "headers": {"Authorization": "Bearer tok-123"},
            "oauth": False,
        },
    }
    assert mcp["query"]["directory"] == [str(tmp_path)]
    assert _request(tmp_path, "POST", "/session")["body"] == {"permission": opencode.permission_rules(config.mode)}
    prompt = _request(tmp_path, "POST", "/session/ses_new/prompt_async")["body"]
    assert prompt == {
        "model": {"providerID": "opencode", "modelID": "big-pickle"},
        "parts": [{"type": "text", "text": "hi"}],
        "system": "be brief",
    }


async def test_a_command_note_never_reaches_the_command_template(fake_opencode: Path, tmp_path: Path) -> None:
    """OpenCode fills a template in and then runs its shell spans, so the note goes in a message of its own.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    note = "Use the `subagent` tool. First task: !`touch a` $(touch b); $1"
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "text", command_note=note), "/review main")
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    command = _request(tmp_path, "POST", "/session/ses_new/command")["body"]
    template = "!`git diff $ARGUMENTS`"
    assert template.replace("$ARGUMENTS", command["arguments"]) == "!`git diff main`"
    assert "touch" not in json.dumps(command)
    message = _request(tmp_path, "POST", "/session/ses_new/message")["body"]
    assert message["noReply"] is True
    [part] = message["parts"]
    # A synthetic text is no turn of the user, so a rewind does not count it.
    assert part["synthetic"] is True
    assert "/review" in part["text"]
    assert note in part["text"]
    paths = [entry.get("path") for entry in _log(tmp_path) if entry.get("method") == "POST"]
    assert paths.index("/session/ses_new/message") < paths.index("/session/ses_new/command")


async def test_a_stop_before_the_command_leaves_no_note(fake_opencode: Path, tmp_path: Path) -> None:
    """A note with no command after it would give its tags to the next turn.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    command_rows = session._command_rows

    async def read_then_stop() -> tuple[dict[str, Any], ...]:
        """Take the user's Stop while the setup reads the commands.

        Returns:
            The commands.
        """
        rows = await command_rows()
        await session.interrupt()
        return rows

    session._command_rows = read_then_stop  # type: ignore[method-assign]
    try:
        events = await asyncio.wait_for(
            _collect(session, _config(tmp_path, "text", command_note="ask GPT"), "/review main"), 10
        )
    finally:
        await session.close()
    assert [event.stop_reason for event in events if isinstance(event, TurnCompleted)] == ["interrupted"]
    assert not [
        e
        for e in _log(tmp_path)
        if str(e.get("path", "")).endswith(("/message", "/command")) and e.get("method") == "POST"
    ]


async def test_a_rewind_drops_the_note_of_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """A note that stayed would give the tags to the next turn.

    Args:
        monkeypatch: Pytest's patch helper.
    """
    calls: list[Any] = []
    note = {"type": "text", "text": f"{opencode._NOTE_HEAD}/review.", "synthetic": True}
    history = [
        {"info": {"id": "a1", "role": "assistant"}, "parts": [{"type": "text", "text": "hi"}]},
        {"info": {"id": "note", "role": "user"}, "parts": [note]},
        {"info": {"id": "u2", "role": "user"}, "parts": [{"type": "text", "text": "Review"}]},
    ]

    async def call(_self: Any, method: str, path: str, body: Any = None, **_kwargs: Any) -> Any:
        """Answer as the OpenCode server.

        Args:
            _self: The session.
            method: The HTTP method.
            path: The request path.
            body: The request body.
            _kwargs: Unused.

        Returns:
            The answer.
        """
        calls.append((method, path, body))
        return history if method == "GET" else {"id": "fork"}

    monkeypatch.setattr(opencode.OpenCodeSession, "_call", call)
    assert await opencode.OpenCodeSession("opencode")._fork("s", 1) == "fork"
    assert calls[-1] == ("POST", "/session/s/fork", {"messageID": "note"})


@pytest.mark.parametrize(
    ("typed", "mode", "runs"),
    [
        ("/ship it", "plan", False),
        ("/ship it", "default", True),
        ("/think it", "plan", True),
        ("/review", "plan", True),
    ],
)
async def test_a_command_with_its_own_agent_does_not_leave_plan_mode(
    fake_opencode: Path, tmp_path: Path, typed: str, mode: str, runs: bool
) -> None:
    """OpenCode runs a command with the agent that its file names, whatever agent the request names.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        typed: The user's message.
        mode: The turn's interaction mode.
        runs: Whether the command may go out.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    config = _config(tmp_path, "text", interaction_mode=mode, command_note="Note")
    try:
        events = await _collect(session, config, typed)
    finally:
        await session.close()
    posts = [e for e in _log(tmp_path) if e.get("method") == "POST" and str(e.get("path", "")).endswith("/command")]
    assert len(posts) == int(runs)
    end = events[-1]
    assert isinstance(end, TurnCompleted)
    assert (end.stop_reason == "end_turn") is runs
    assert runs or "plan mode" in str(end.error)


_SHELL = "Fix !`npm run format` $ARGUMENTS"


@pytest.mark.parametrize(
    ("template", "typed", "safe"),
    [
        ("Review $ARGUMENTS", "/review main", True),
        ("Review the diff", "/review", True),
        ("Look at `a.py`, now!", "/review `b.py` too!", True),
        ("Compare $1 with $2", "/review `a` b!", True),
        (_SHELL, "/review", False),
        # An MCP prompt has an unread template, which OpenCode sends as an empty object.
        ({}, "/review", False),
        # The arguments go into the template first, so they can bring or complete a shell part.
        ("Review $ARGUMENTS", "/review !`touch a`", False),
        ("Review the diff", "/review !`touch a`", False),
        ("Review !$1", "/review `touch a`", False),
        ("Review $1`touch a`", "/review now!", False),
        ("Review !$1`touch a`", "/review", False),
        ("Review $1$2", "/review ! `touch`", False),
        # OpenCode fills in with a text replacement that also reads ``$'``.
        ("Review $ARGUMENTS`touch a`", "/review !$'", False),
    ],
)
@pytest.mark.parametrize("plan", [True, False])
async def test_a_shell_part_of_a_command_never_runs_without_approval(
    fake_opencode: Path, tmp_path: Path, template: Any, typed: str, safe: bool, plan: bool
) -> None:
    """OpenCode runs a template's shell parts with no permission check: plan mode refuses them, Supervised asks.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        template: The template that the server lists.
        typed: The user's message.
        safe: Whether the command can hold no shell part.
        plan: Whether the turn runs in plan mode.
    """
    config = _config(tmp_path, "text", interaction_mode="plan" if plan else "default")
    config = replace(config, env={**config.env, "FAKE_OC_TEMPLATE": json.dumps(template)})
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []

    def sent() -> int:
        """Count the commands that the server got.

        Returns:
            The count.
        """
        return sum(e.get("method") == "POST" and str(e.get("path")).endswith("/command") for e in _log(tmp_path))

    try:
        async for event in session.run_turn(config, typed):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                assert sent() == 0
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    asked = [event for event in events if isinstance(event, ApprovalRequested)]
    assert len(asked) == int(not safe and not plan)
    assert all((card.kind, card.detail) == ("command", typed) for card in asked)
    refused = plan and not safe
    assert sent() == int(not refused)
    assert (events[-1].stop_reason == "error") is refused
    assert not refused or "plan mode" in events[-1].error
    assert not refused or ("does not tell" in events[-1].error) is not isinstance(template, str)


@pytest.mark.parametrize(
    ("entry", "plan", "mode", "asks"),
    [
        ({"subtask": True}, True, ChatMode.SUPERVISED, True),
        ({"subtask": True}, True, ChatMode.FULL_ACCESS, True),
        ({"subtask": True, "agent": "plan"}, True, ChatMode.SUPERVISED, True),
        ({"subtask": True}, False, ChatMode.SUPERVISED, True),
        ({"subtask": True}, False, ChatMode.AUTO, True),
        ({"subtask": True}, False, ChatMode.FULL_ACCESS, False),
        # An agent of the user can be a subagent, which OpenCode starts in a child session by default.
        ({"agent": "helper"}, False, ChatMode.SUPERVISED, True),
        ({"agent": "helper", "subtask": False}, False, ChatMode.SUPERVISED, False),
        ({"agent": "build"}, False, ChatMode.SUPERVISED, False),
        ({}, True, ChatMode.SUPERVISED, False),
    ],
)
@pytest.mark.parametrize("answer", [ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE])
async def test_a_command_that_starts_a_subagent_asks_first(
    fake_opencode: Path,
    tmp_path: Path,
    entry: dict[str, Any],
    plan: bool,
    mode: ChatMode,
    asks: bool,
    answer: ApprovalDecision,
) -> None:
    """A child session takes no ask rule of its parent, so its shell commands never ask: the command itself does.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        entry: What the server lists for the command.
        plan: Whether the turn runs in plan mode.
        mode: The runtime mode.
        asks: Whether the user must approve the command.
        answer: The user's answer.
    """
    config = _config(tmp_path, "text", mode, interaction_mode="plan" if plan else "default")
    config = replace(config, env={**config.env, "FAKE_OC_ENTRY": json.dumps(entry)})
    session = opencode.OpenCodeSession(str(fake_opencode))
    cards = []
    try:
        async for event in session.run_turn(config, "/check"):
            if isinstance(event, ApprovalRequested):
                cards.append(event)
                await session.respond(event.request_id, answer)
    finally:
        await session.close()
    assert len(cards) == int(asks)
    assert all("subagent" in str(card.reason) for card in cards)
    sent = any(str(e.get("path")).endswith("/command") and e.get("method") == "POST" for e in _log(tmp_path))
    assert sent is (not asks or answer is ApprovalDecision.ACCEPT)


@pytest.mark.parametrize(
    ("mode", "asks"),
    [
        (ChatMode.SUPERVISED, True),
        (ChatMode.AUTO_ACCEPT_EDITS, True),
        (ChatMode.AUTO, True),
        (ChatMode.FULL_ACCESS, False),
    ],
)
@pytest.mark.parametrize("answer", [ApprovalDecision.DECLINE, ApprovalDecision.CANCEL, None])
async def test_a_refused_shell_part_sends_no_command(
    fake_opencode: Path, tmp_path: Path, mode: ChatMode, asks: bool, answer: ApprovalDecision | None
) -> None:
    """Each mode that asks for approval waits, and a No or a Stop leaves neither the command nor its note.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        mode: The runtime mode.
        asks: Whether the mode asks for approval.
        answer: The user's answer; ``None`` is a Stop.
    """
    config = _config(tmp_path, "text", mode, command_note="Note")
    config = replace(config, env={**config.env, "FAKE_OC_TEMPLATE": json.dumps(_SHELL)})
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []

    async def run() -> None:
        """Run the turn and answer its card."""
        async for event in session.run_turn(config, "/review"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                # A steer now would start a run before the user's answer.
                assert await session.steer("steer") is False
                await (session.respond(event.request_id, answer) if answer else session.interrupt())

    try:
        await asyncio.wait_for(run(), 10)
    finally:
        await session.close()
    assert any(isinstance(event, ApprovalRequested) for event in events) is asks
    assert events[-1] == TurnCompleted("ses_new", "interrupted" if asks else "end_turn")
    posts = [str(e["path"]) for e in _log(tmp_path) if e.get("method") == "POST"]
    assert any(path.endswith(("/command", "/message", "/prompt_async")) for path in posts) is not asks


async def test_a_known_slash_command_runs_as_an_opencode_command(fake_opencode: Path, tmp_path: Path) -> None:
    """Send a known ``/name args`` through ``/command``; an unknown one never becomes a prompt.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    config = _config(tmp_path, "text")
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, config, "/review the diff\nplease")
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert _request(tmp_path, "POST", "/session/ses_new/command")["body"] == {
        "command": "review",
        "arguments": "the diff\nplease",
        "model": "opencode/big-pickle",
        "parts": [],
    }
    assert not [e for e in _log(tmp_path) if str(e.get("path", "")).endswith("/prompt_async")]

    other = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(other, _config(tmp_path, "text"), "/unknown x")
    finally:
        await other.close()
    assert events[-1] == TurnCompleted("ses_new", "error", unknown_command="unknown")
    assert not [e for e in _log(tmp_path) if str(e.get("path", "")).endswith("/prompt_async")]


def test_permission_rules_follow_the_t3_runtime_policy() -> None:
    """Ask for restricted tools unless full access; auto-accept-edits allows edits last."""
    supervised = opencode.permission_rules(ChatMode.SUPERVISED)
    assert supervised == opencode.permission_rules(ChatMode.AUTO)
    assert supervised[0] == {"permission": "*", "pattern": "*", "action": "deny"}
    assert {"permission": "bash", "pattern": "*", "action": "ask"} in supervised
    assert {"permission": "read", "pattern": "*", "action": "allow"} in supervised
    assert supervised[-1] == {"permission": "read", "pattern": "*.env.example", "action": "allow"}
    assert opencode.permission_rules(ChatMode.AUTO_ACCEPT_EDITS)[-1] == {
        "permission": "edit",
        "pattern": "*",
        "action": "allow",
    }
    assert opencode.permission_rules(ChatMode.FULL_ACCESS) == [
        {"permission": "*", "pattern": "*", "action": "allow"},
        {"permission": "external_directory", "pattern": "*", "action": "allow"},
    ]


@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("resume_id", [None, "ses_old"])
@pytest.mark.parametrize("typed", ["hi", "/think"])
async def test_plan_mode_denies_edits_in_each_mode(
    fake_opencode: Path, tmp_path: Path, mode: ChatMode, resume_id: str | None, typed: str
) -> None:
    """The session's rules win over the plan agent's own, so an allow of the mode would let it edit files.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        mode: The runtime mode.
        resume_id: The session to continue.
        typed: The user's message. A command can bring its own task, so it also asks for each shell command.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    config = _config(tmp_path, "text", mode, interaction_mode="plan", resume_id=resume_id)
    try:
        async for _ in session.run_turn(config, typed):
            pass
    finally:
        await session.close()
    method, path = ("PATCH", "/session/ses_old") if resume_id else ("POST", "/session")
    rules = _request(tmp_path, method, path)["body"]["permission"]
    asks = ChatMode.SUPERVISED if typed.startswith("/") else mode
    assert rules[:-2] == opencode.permission_rules(asks)
    assert rules[-2:] == [
        {"permission": "edit", "pattern": "*", "action": "deny"},
        {"permission": "task", "pattern": "general", "action": "deny"},
    ]


def test_approval_kind_matches_t3() -> None:
    """Classify edits, reads and commands as T3 does."""
    assert opencode.approval_kind("edit") == "file_change"
    assert opencode.approval_kind("external_directory") == "file_read"
    assert opencode.approval_kind("other", "codesearch") == "file_read"
    assert opencode.approval_kind("bash", "bash") == "command"


@pytest.mark.parametrize(
    ("decision", "reply", "finished"),
    [
        (ApprovalDecision.ACCEPT, "once", ToolFinished("call_1", "done")),
        (ApprovalDecision.ACCEPT_FOR_SESSION, "once", ToolFinished("call_1", "done")),
        (ApprovalDecision.DECLINE, "reject", ToolFinished("call_1", "The user rejected permission", is_error=True)),
    ],
)
async def test_approval_round_trip(
    fake_opencode: Path, tmp_path: Path, decision: ApprovalDecision, reply: str, finished: ToolFinished
) -> None:
    """Raise one approval for this session only and send T3's reply for each decision.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        decision: The user's decision.
        reply: The expected reply that OpenCode gets.
        finished: The expected tool result event.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(_config(tmp_path, "approval"), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, decision)
    finally:
        await session.close()
    approvals = [e for e in events if isinstance(e, ApprovalRequested)]
    assert approvals == [
        ApprovalRequested(
            "per_1", "command", "bash", "rm x", {"permission": "bash", "patterns": ["rm x"], "metadata": {}}
        )
    ]
    assert _request(tmp_path, "POST", "/permission/per_1/reply")["body"] == {"reply": reply}
    assert finished in events
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


async def test_cancel_rejects_and_aborts(fake_opencode: Path, tmp_path: Path) -> None:
    """Reject the request and abort the session, ending the turn as interrupted.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(_config(tmp_path, "approval"), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.CANCEL)
    finally:
        await session.close()
    assert _request(tmp_path, "POST", "/permission/per_1/reply")["body"] == {"reply": "reject"}
    assert _request(tmp_path, "POST", "/session/ses_new/abort")
    assert events[-1] == TurnCompleted("ses_new", "interrupted")


async def test_a_stop_during_the_setup_sends_no_prompt(fake_opencode: Path, tmp_path: Path) -> None:
    """A Stop before ``prompt_async`` ends the turn with no prompt, so no tool runs after it.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    prompt_options = session._prompt_options

    async def stop_then_options(config: SessionConfig, model: dict[str, str]) -> dict[str, Any]:
        """Take the user's Stop while the setup runs.

        Args:
            config: The session config.
            model: The split model.

        Returns:
            The prompt options.
        """
        await session.interrupt()
        return await prompt_options(config, model)

    session._prompt_options = stop_then_options  # type: ignore[method-assign]
    try:
        events = await asyncio.wait_for(_collect(session, _config(tmp_path, "text")), 10)
    finally:
        await session.close()
    assert [event.stop_reason for event in events] == ["interrupted"]
    assert not [e for e in _log(tmp_path) if str(e.get("path", "")).endswith("/prompt_async")]


async def test_interrupt_aborts_the_session(fake_opencode: Path, tmp_path: Path) -> None:
    """End a waiting turn as interrupted after ``POST /session/{id}/abort``.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(_config(tmp_path, "approval"), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.interrupt()
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "interrupted")


async def test_resume_patches_the_session_permission(fake_opencode: Path, tmp_path: Path) -> None:
    """Reuse the resume id and update its rules instead of creating a session.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "text", ChatMode.FULL_ACCESS, resume_id="ses_old"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_old", "end_turn")
    assert _request(tmp_path, "PATCH", "/session/ses_old")["body"] == {
        "permission": opencode.permission_rules(ChatMode.FULL_ACCESS)
    }
    assert not any(e.get("method") == "POST" and e.get("path") == "/session" for e in _log(tmp_path))


async def test_session_error_ends_the_turn_with_the_message(fake_opencode: Path, tmp_path: Path) -> None:
    """Turn ``session.error`` into an error with OpenCode's message.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "error"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "error", "quota gone")


async def test_a_web_page_in_place_of_events_ends_the_turn_with_a_clear_error(
    fake_opencode: Path, tmp_path: Path
) -> None:
    """A server that knows neither event route answers with its web page, which must not hang the turn.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await asyncio.wait_for(_collect(session, _config(tmp_path, "page")), 10)
    finally:
        await session.close()
    assert [type(event) for event in events] == [TurnCompleted]
    assert events[0].stop_reason == "error"
    assert "OpenCode answered /event with a web page" in events[0].error


async def test_server_crash_ends_the_turn_with_an_error(fake_opencode: Path, tmp_path: Path) -> None:
    """End the turn with an error when the server dies mid-turn.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await asyncio.wait_for(_collect(session, _config(tmp_path, "crash")), 10)
    finally:
        await session.close()
    assert len(events) == 1
    assert events[0].stop_reason == "error"


async def test_missing_binary_and_bad_model_fail_cleanly(tmp_path: Path) -> None:
    """Report a failed start as one error event, never an exception.

    Args:
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(tmp_path / "missing"))
    events = await _collect(session, _config(tmp_path, "text"))
    await session.close()
    assert len(events) == 1
    assert events[0].stop_reason == "error"
    bad = SessionConfig(
        model="no-slash",
        cwd=tmp_path,
        mode=ChatMode.SUPERVISED,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t"),
    )
    events = await _collect(opencode.OpenCodeSession(str(tmp_path / "missing")), bad)
    assert events[0].stop_reason == "error"
    assert "providerID/modelID" in (events[0].error or "")


async def test_close_kills_the_server_and_is_safe_twice(fake_opencode: Path, tmp_path: Path) -> None:
    """Kill the server's process group on close.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    turn = session.run_turn(_config(tmp_path, "approval"), "hi")
    async for event in turn:
        if isinstance(event, ApprovalRequested):
            break
    assert session._proc is not None
    pid = session._proc.pid
    assert isinstance(turn, AsyncGenerator)
    await turn.aclose()
    await session.close()
    await session.close()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_list_models_uses_connected_providers(fake_opencode: Path) -> None:
    """List only connected providers' models as ``providerID/modelID``, sorted by name.

    Args:
        fake_opencode: The fake ``opencode`` executable.
    """
    models = await opencode.OpenCodeSession(str(fake_opencode)).list_models()
    assert models == [ProviderModel("opencode/a", "Ant"), ProviderModel("opencode/z", "Zed")]


@pytest.mark.parametrize(("listing", "signed_out"), [({"connected": [], "all": []}, True), ({}, False)])
async def test_list_models_says_when_nobody_is_signed_in(
    listing: dict[str, Any], signed_out: bool, fake_opencode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answer with no connected provider means no sign-in; an answer without the list says nothing.

    Args:
        listing: What ``GET /provider`` answers.
        signed_out: Whether the models say that nobody is signed in.
        fake_opencode: The fake ``opencode`` executable.
        monkeypatch: Replaces the server call.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    monkeypatch.setattr(session, "_call", AsyncMock(return_value=listing))
    assert isinstance(await session.list_models(), SignedOutModels) is signed_out


async def test_features_map_todo_usage_compaction_subagents_and_rich_tools(fake_opencode: Path, tmp_path: Path) -> None:
    """Map to-dos, step usage, compaction, a ``task`` subagent's child session, command output and diffs.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "features"))
    finally:
        await session.close()
    assert (
        PlanUpdated((PlanStep("plan", "completed"), PlanStep("build", "in_progress"), PlanStep("Todo 4", "pending")))
        in events
    )
    assert ToolStarted("call_b", "bash", "bash", {"command": "make"}, "command") in events
    assert [e for e in events if isinstance(e, ToolOutputDelta)] == [
        ToolOutputDelta("call_b", "build"),
        ToolOutputDelta("call_b", " ok"),
    ]
    assert ToolFinished("call_b", "build ok", True, (), 2) in events
    assert ToolFinished("call_e", "", changes=(FileChange("/w/a.py", "modify", "--- a\n+++ b\n"),)) in events
    assert ToolStarted("call_k", "task", "explore", {"prompt": "look"}, "subagent") in events
    assert TextDelta("child says", parent_call_id="call_k") in events
    assert ToolStarted("call_c", "read", "read", {"filePath": "x"}, "file_read", "call_k") in events
    assert TextDelta("not mine") not in events
    assert [e for e in events if isinstance(e, UsageUpdated)] == [
        UsageUpdated(160, 200000, 140, 30, 20, 5, cache_write_tokens=10)
    ]
    assert ContextCompacted("auto") in events
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


async def test_plan_mode_effort_and_attachments_shape_the_prompt(fake_opencode: Path, tmp_path: Path) -> None:
    """Send T3's ``plan`` agent, the effort as a known variant and native file parts only.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    image = tmp_path / "shot.png"
    image.write_bytes(b"png")
    sheet = tmp_path / "data.csv"
    sheet.write_text("a,b")
    config = _config(
        tmp_path,
        "text",
        interaction_mode="plan",
        options=TurnOptions(effort="high"),
        attachments=(Attachment(image, "shot.png", "image/png"), Attachment(sheet, "data.csv", "text/csv")),
    )
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        await _collect(session, config)
    finally:
        await session.close()
    prompt = _request(tmp_path, "POST", "/session/ses_new/prompt_async")["body"]
    assert prompt["agent"] == "plan"
    assert prompt["variant"] == "high"
    assert prompt["parts"][1:] == [{"type": "file", "mime": "image/png", "filename": "shot.png", "url": image.as_uri()}]


async def test_unknown_variant_is_dropped(fake_opencode: Path, tmp_path: Path) -> None:
    """Drop an effort the catalog says the model lacks, as T3 ``resolveOpenCodeVariant`` does.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        await _collect(session, _config(tmp_path, "text", options=TurnOptions(effort="max")))
    finally:
        await session.close()
    assert "variant" not in _request(tmp_path, "POST", "/session/ses_new/prompt_async")["body"]


@pytest.mark.parametrize(("rollback", "fork", "body"), [(1, False, {"messageID": "msg_u2"}), (0, True, {})])
async def test_rollback_and_fork_copy_the_session(
    fake_opencode: Path, tmp_path: Path, rollback: int, fork: bool, body: dict[str, str]
) -> None:
    """Fork the old session, at the boundary user message for a rollback, and continue in the copy.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        rollback: The number of turns to roll back.
        fork: Whether the turn forks the session.
        body: The expected body of the fork request.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    config = _config(tmp_path, "text", resume_id="ses_old", rollback_turns=rollback, fork=fork)
    try:
        events = await _collect(session, config)
    finally:
        await session.close()
    assert _request(tmp_path, "POST", "/session/ses_old/fork")["body"] == body
    assert _request(tmp_path, "PATCH", "/session/ses_fork")
    assert events[-1] == TurnCompleted("ses_fork", "end_turn")


async def test_rollback_past_the_history_fails(fake_opencode: Path, tmp_path: Path) -> None:
    """End with an error when the boundary is gone.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "text", resume_id="ses_old", rollback_turns=5))
    finally:
        await session.close()
    assert (events[-1].stop_reason, events[-1].resume_failed, events[-1].resume_id) == ("error", True, None)
    assert not any(e.get("path", "").endswith("/prompt_async") for e in _log(tmp_path))


async def test_question_round_trip_and_steer(fake_opencode: Path, tmp_path: Path) -> None:
    """Ask T3's questions, steer with another prompt, and reply with answers in question order.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(_config(tmp_path, "question", interaction_mode="plan"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert await session.steer("steer")
                assert not await session.respond_input("unknown", {})
                assert await session.respond_input(event.request_id, {"question-0-db-choice": ["pg", "lite"]})
    finally:
        await session.close()
    assert [e for e in events if isinstance(e, UserInputRequested)] == [
        UserInputRequested(
            "que_1",
            (
                InputQuestion(
                    "question-0-db-choice",
                    "Which db?",
                    "DB choice",
                    (InputOption("pg", "Postgres"), InputOption("lite", "lite")),
                    True,
                ),
                InputQuestion("question-1", "", ""),
            ),
        )
    ]
    assert _request(tmp_path, "POST", "/question/que_1/reply")["body"] == {"answers": [["pg", "lite"], []]}
    prompts = [e for e in _log(tmp_path) if e.get("path") == "/session/ses_new/prompt_async"]
    assert prompts[1]["body"]["parts"] == [{"type": "text", "text": "steer"}]
    assert prompts[1]["body"]["agent"] == "plan"
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


def test_patch_move_reports_new_path_and_old_path() -> None:
    """A moved file in patch metadata reports its new path and its source, as T3 ``patchChanges`` does."""
    metadata = {
        "files": [
            {"type": "move", "filePath": "/w/a.py", "movePath": "/w/b.py", "patch": "@@"},
            {"type": "update", "filePath": "/w/c.py"},
        ]
    }
    assert opencode.file_changes("apply_patch", {}, metadata) == (
        FileChange("/w/b.py", "move", "@@", old_path="/w/a.py"),
        FileChange("/w/c.py", "modify", ""),
    )


def test_capabilities_are_known() -> None:
    """Declare only known capabilities."""
    assert opencode.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


async def test_a_steer_after_the_turn_ended_is_refused(tmp_path: Path) -> None:
    """A steer after the session went idle is refused, as T3 ``steerTurn`` refuses a finalized turn.

    Args:
        tmp_path: The test's folder.
    """
    session = opencode.OpenCodeSession("opencode")
    posts = []

    async def start(cwd: Path, extra_env: dict[str, str], *, code_mode: bool = False) -> None:
        """Skip the server start.

        Args:
            cwd: Unused.
            extra_env: Unused.
            code_mode: Unused.
        """

    async def open_session(config: SessionConfig) -> None:
        """Use a fixed session id.

        Args:
            config: Unused.
        """
        session._session_id = "ses1"

    async def prompt_options(config: SessionConfig, model: dict[str, str]) -> dict[str, Any]:
        """Return a prompt body.

        Args:
            config: Unused.
            model: Unused.

        Returns:
            The prompt options.
        """
        return {"model": {"providerID": "opencode", "modelID": "big-pickle"}}

    async def read_events(connected: asyncio.Future[None]) -> None:
        """Connect at once.

        Args:
            connected: Set when the event stream is open.
        """
        connected.set_result(None)

    async def call(
        method: str, path: str, body: Any = None, *, wait: bool = False, query: dict[str, Any] | None = None
    ) -> Any:
        """Record each request path.

        Args:
            method: Unused.
            path: The request path.
            body: Unused.
            wait: Unused.
            query: Unused.

        Returns:
            Nothing.
        """
        posts.append(path)

    session._start = start  # type: ignore[method-assign]
    session._open_session = open_session  # type: ignore[method-assign]
    session._prompt_options = prompt_options  # type: ignore[method-assign]
    session._read_events = read_events  # type: ignore[method-assign]
    session._call = call  # type: ignore[method-assign]
    session._events.put_nowait(
        {"type": "session.status", "properties": {"sessionID": "ses1", "status": {"type": "busy"}}}
    )
    session._events.put_nowait({"type": "session.idle", "properties": {"sessionID": "ses1"}})
    events = [event async for event in session.run_turn(_config(tmp_path, "plain"), "hi")]
    assert events[-1] == TurnCompleted("ses1")
    assert await session.steer("late") is False
    assert posts == ["/session/ses1/prompt_async"]


@pytest.mark.parametrize(
    ("code_mode", "present", "flags"),
    [
        (False, None, None),
        (False, "other", "other"),
        (True, None, "full_codemode"),
        (True, "other,more", "other,more,full_codemode"),
        (True, "full_codemode,other", "full_codemode,other"),
    ],
)
async def test_the_code_mode_switch_reaches_only_the_flags_of_the_server(
    fake_opencode: Path, tmp_path: Path, code_mode: bool, present: str | None, flags: str | None
) -> None:
    """The switch adds one flag, keeps the present flags, and changes nothing when it is off.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        code_mode: The switch.
        present: The flags that the environment already has.
        flags: The expected flags of the server.
    """
    config = _config(tmp_path, "text", code_mode=code_mode)
    if present:
        config.env["OPENCODE_FLAGS"] = present
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        await _collect(session, config)
    finally:
        await session.close()
    start = _log(tmp_path)[0]
    assert start["flags"] == flags
    assert start["argv"][0] == "serve"
    assert not any("code" in arg for arg in start["argv"])
    assert "code" not in str(json.loads(start["config"]))


@pytest.mark.parametrize("own", [None, "full_codemode"])
async def test_with_the_switch_off_an_opencode_chat_is_the_same_as_before_the_switch(
    fake_opencode: Path, tmp_path: Path, own: str | None
) -> None:
    """OpenCode runs scripts by itself too; the expected values are those of the adapter before the switch.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        own: The flags of the user's own environment.
    """
    config = _config(tmp_path, "script")
    if own:
        config.env["OPENCODE_FLAGS"] = own
    base = {**opencode.cli_env(), "PATH": opencode.search_path(), **config.env}
    assert opencode.opencode_env("pw", config.env) == {
        **base,
        "OPENCODE_SERVER_PASSWORD": "pw",
        "OPENCODE_CONFIG_CONTENT": "{}",
    }
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(config, "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    start = _log(tmp_path)[0]
    assert [re.sub(r"--port=\d+", "--port=N", arg) for arg in start["argv"]] == [
        "serve",
        "--hostname=127.0.0.1",
        "--port=N",
    ]
    assert (start["config"], start["flags"]) == ("{}", own)
    assert _request(tmp_path, "POST", "/permission/per_1/reply")["body"] == {"reply": "once"}
    assert [event for event in events if isinstance(event, (ToolStarted, ToolFinished, ApprovalRequested))] == [
        ToolStarted("call_x", "execute", "execute", {"code": "await tools.bash()"}),
        ApprovalRequested(
            "per_1", "file_change", "edit", "/w/a.py", {"permission": "edit", "patterns": ["/w/a.py"], "metadata": {}}
        ),
        ToolStarted("call_1", "bash", "rm", {"command": "ls"}, "command"),
        ToolFinished("call_1", "done"),
    ]


async def test_a_nested_write_of_a_script_is_asked_and_its_refusal_reaches_opencode(
    fake_opencode: Path, tmp_path: Path
) -> None:
    """A script's write asks with the write's own permission, and a refusal goes back as a reject.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    events: list[Any] = []
    try:
        async for event in session.run_turn(_config(tmp_path, "script", code_mode=True, interaction_mode="plan"), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.DECLINE)
    finally:
        await session.close()
    [asked] = [event for event in events if isinstance(event, ApprovalRequested)]
    assert (asked.kind, asked.title, asked.detail) == ("file_change", "edit", "/w/a.py")
    assert _request(tmp_path, "POST", "/permission/per_1/reply")["body"] == {"reply": "reject"}
    assert (
        ToolStarted(
            "call_x/0", "bash", "List files", {"command": "ls", "description": "List files"}, "command", "call_x"
        )
        in events
    )


def _script(status: str, *calls: dict[str, Any]) -> dict[str, Any]:
    """Build one update of an ``execute`` tool part.

    Args:
        status: The script's status.
        *calls: The calls that the script made so far.

    Returns:
        The tool part.
    """
    state = {"status": status, "input": {"code": "x"}, "metadata": {"toolCalls": list(calls)}, "output": "ok"}
    return {"callID": "x", "tool": "execute", "state": state}


def test_the_calls_of_a_script_show_as_rows_with_one_start_and_one_end() -> None:
    """Each nested call gets its own row under the script, also when the script ends first."""
    session = opencode.OpenCodeSession("opencode")
    session._code_mode = True
    bash = {"tool": "bash", "input": {"command": "ls"}}
    write = {"tool": "write", "input": {"filePath": "/w/a.py"}}
    events = [
        *session._on_tool(_script("running", {**bash, "status": "running"}), None),
        *session._on_tool(_script("running", {**bash, "status": "completed"}, {**write, "status": "running"}), None),
        *session._on_tool(
            _script(
                "running",
                {**bash, "status": "completed"},
                {**write, "status": "error"},
                {"tool": "read", "status": "running"},
            ),
            None,
        ),
        *session._on_tool(
            _script(
                "completed",
                {**bash, "status": "completed"},
                {**write, "status": "error"},
                {"tool": "read", "status": "running"},
                {"tool": "grep", "status": "interrupted"},
            ),
            None,
        ),
    ]
    started = {event.call_id: event for event in events if isinstance(event, ToolStarted)}
    assert [event.call_id for event in events if isinstance(event, ToolStarted)] == ["x", "x/0", "x/1", "x/2", "x/3"]
    assert [started[f"x/{index}"].name for index in range(4)] == ["bash", "write", "read", "grep"]
    assert {started[f"x/{index}"].parent_call_id for index in range(4)} == {"x"}
    ended = [(event.call_id, event.is_error) for event in events if isinstance(event, ToolFinished)]
    assert ended == [("x/0", False), ("x/1", True), ("x/3", True), ("x/2", False), ("x", False)]


@pytest.mark.parametrize("calls", [None, "text", [None, 3]])
def test_a_script_with_unknown_call_data_keeps_its_plain_row(calls: Any) -> None:
    """Call data that Skynet cannot read adds no rows and breaks nothing.

    Args:
        calls: The unreadable ``toolCalls`` value.
    """
    session = opencode.OpenCodeSession("opencode")
    session._code_mode = True
    part = _script("completed")
    part["state"]["metadata"]["toolCalls"] = calls
    events = session._on_tool(part, None)
    assert [event.call_id for event in events if isinstance(event, (ToolStarted, ToolFinished))] == ["x", "x"]
