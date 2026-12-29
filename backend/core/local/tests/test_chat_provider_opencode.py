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
from types import SimpleNamespace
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
    UsageLimitReached,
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

    # The rules of each session outlive a server, as OpenCode's database does.
    def rules(session, new=None):
        path = (log_path or "") + ".rules"
        stored = json.load(open(path)) if os.path.exists(path) else {}
        if new is not None:
            stored[session] = new
            with open(path, "w") as f:
                json.dump(stored, f)
        return stored.get(session)

    def info(session):
        stored = rules(session)
        return {"id": session, **({} if stored is None else {"permission": stored})}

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
        if scenario in ("text", "no agents"):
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
            emit("session.error", sessionID=S, error={"name": os.environ.get("FAKE_OC_ERROR", "APIError"),
                 "data": {"message": "quota gone"}})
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
            if url.path == "/config":
                return self.answer({"model": "opencode/z"})
            if url.path == "/provider":
                if scenario == "hold provider":
                    threading.Event().wait()
                return self.answer({"connected": ["opencode"], "default": {}, "all": [
                    {"id": "opencode", "models": {"z": {"id": "z", "name": "Zed"}, "a": {"id": "a", "name": "Ant"},
                     "big-pickle": {"id": "big-pickle", "variants": {"high": {}},
                                    "limit": {"context": 200000, "output": 32000}}}},
                    {"id": "anthropic", "models": {"c": {"id": "c", "name": "Claude"}}}]})
            if url.path == "/session" and method == "POST":
                rules(S, body["permission"])
                return self.answer(info(S))
            match = re.fullmatch(r"/session/([^/]+)(/.*)?", url.path)
            if match and method == "PATCH":
                S = match.group(1)
                # OpenCode adds the rules to the stored ones; before 1.14 it takes none.
                if not os.environ.get("FAKE_OC_OLD"):
                    rules(S, (rules(S) or []) + body["permission"])
                return self.answer(info(S))
            if match and not match.group(2) and method == "GET":
                return self.answer(info(match.group(1)))
            if url.path == "/agent":
                if scenario == "no agents":
                    return self.answer({"error": "broken"}, 500)
                return self.answer([{"name": name} for name in ("build", "plan", "general", "helper")])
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
                # OpenCode announces each message that it copies, and copies no rules.
                copy = {"sessionID": "ses_fork", "messageID": "msg_copy"}
                emit("message.updated", sessionID="ses_fork", info={"id": "msg_copy", "role": "assistant"})
                emit("message.part.updated", part={**copy, "id": "prt_1", "type": "text", "text": "old reply"})
                emit("message.part.updated", part={**copy, "id": "prt_2", "type": "step-finish", "cost": 0,
                     "tokens": {"input": 900, "output": 9, "reasoning": 0, "cache": {"read": 0, "write": 0}}})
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
    wait_for_command = session._wait_for_command

    async def read_then_stop(prompt: str, cwd: Path) -> tuple[tuple[dict[str, Any], ...], bool]:
        """Take the user's Stop while the setup reads the commands.

        Args:
            prompt: The message.
            cwd: The chat's folder.

        Returns:
            The commands, and whether the list is full.
        """
        rows = await wait_for_command(prompt, cwd)
        await session.interrupt()
        return rows

    session._wait_for_command = read_then_stop  # type: ignore[method-assign]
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
        # OpenCode fills in with a text replacement that also reads ``$'``, ``$&``, ``$$`` and a text before.
        ("Review $ARGUMENTS`touch a`", "/review !$'", False),
        ("Say $ARGUMENTS`rm x`!", "/review $'", False),
        ("`rm x`!$ARGUMENTS", "/review $`", False),
        ("Review $1", "/review `rm x` !$ARGUMENTS", False),
        ("Review !$$1`touch a`", "/review", True),
        ("Review $ARGUMENTS!", "/review $`!$$`a`", True),
        ("Review $ARGUMENTS now!", "/review costs $5 in `a.py`", True),
        ("Review $ARGUMENTS", "/review costs $5, not $$6!", True),
        ("Look at `a.py`! $1", "/review 'the first' part", True),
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
    # The template can change after a yes, so no yes covers the next run.
    assert all((card.kind, card.detail, card.session_scope) == ("command", typed, False) for card in asked)
    refused = plan and not safe
    assert sent() == int(not refused)
    assert (events[-1].stop_reason == "error") is refused
    assert not refused or "plan mode" in events[-1].error
    assert not refused or ("does not tell" in events[-1].error) is not isinstance(template, str)


@pytest.mark.parametrize(
    ("entry", "mode", "asks"),
    [
        ({"subtask": True}, ChatMode.SUPERVISED, True),
        ({"subtask": True}, ChatMode.AUTO, True),
        ({"subtask": True}, ChatMode.FULL_ACCESS, False),
        # An agent of the user can be a subagent, which OpenCode starts in a child session by default.
        ({"agent": "helper"}, ChatMode.SUPERVISED, True),
        ({"agent": "helper", "subtask": False}, ChatMode.SUPERVISED, False),
        ({"agent": "build"}, ChatMode.SUPERVISED, False),
    ],
)
@pytest.mark.parametrize("answer", [ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE])
async def test_a_command_that_starts_a_subagent_asks_first(
    fake_opencode: Path,
    tmp_path: Path,
    entry: dict[str, Any],
    mode: ChatMode,
    asks: bool,
    answer: ApprovalDecision,
) -> None:
    """A child session takes no ask rule of its parent, so no question comes from it: the command itself asks.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        entry: What the server lists for the command.
        mode: The runtime mode.
        asks: Whether the user must approve the command.
        answer: The user's answer.
    """
    config = _config(tmp_path, "text", mode)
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


@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize(
    ("entry", "arguments", "way"),
    [
        # A shell part runs before the model starts.
        ({"template": "Fix !`npm run format`"}, "", "shell"),
        ({"template": "Fix $ARGUMENTS"}, "!`touch a`", "shell"),
        ({"template": "Fix $1"}, "`rm x` !$ARGUMENTS", "shell"),
        ({"template": {}}, "", "unknown"),
        # A child session.
        ({"subtask": True}, "", "subagent"),
        ({"subtask": True, "agent": "plan"}, "", "subagent"),
        ({"template": "Ask @general to look"}, "", "subagent"),
        ({"template": "Ask @helper, now"}, "", "subagent"),
        ({"template": "Ask @build to look"}, "", "subagent"),
        ({"template": "Look"}, "with @general", "subagent"),
        ({"template": "Look with $ARGUMENTS"}, "(@general, please)", "subagent"),
        ({"template": "Look with @$1"}, "general", "subagent"),
        ({"template": "Look with @gen$1"}, "eral", "subagent"),
        ({"template": "Look with @$1"}, "$'", ""),
        # OpenCode finds the agent in a plain object, which has these names too.
        ({"template": "Look with @constructor"}, "", "subagent"),
        # A file that OpenCode reads with no question, and that the user did not name.
        ({"template": "Read @~/.ssh/config"}, "", "file"),
        ({"template": "Read @/etc/hosts"}, "", "file"),
        ({"template": "Read @../other/notes.md"}, "", "file"),
        ({"template": "Read @.env"}, "", "file"),
        ({"template": "Read @web/.env.local"}, "", "file"),
        ({"template": "Read @~/$1"}, "notes", "file"),
        ({"template": "Read @$ARGUMENTS"}, "~/notes", "file"),
        # Normal use has no card. OpenCode ends the name before ``..``, and takes the bracket as part of it.
        ({"template": "Read @src/../../notes.md"}, "", ""),
        ({"template": "Look"}, "(@general)", ""),
        ({"template": "Read @README.md and @src/a.py"}, "", ""),
        ({"template": "Read @.env.example"}, "", ""),
        ({"template": "Read"}, "@~/notes.md and @.env", ""),
        ({"template": "Write to $ARGUMENTS"}, "ann@general.com or @someone", ""),
        ({"template": "Write `@general` in the docs"}, "", ""),
        ({"template": "Cost: $1! See `a.py`"}, "5", ""),
    ],
)
async def test_each_way_out_of_a_command_is_closed_in_each_mode(
    fake_opencode: Path,
    tmp_path: Path,
    entry: dict[str, Any],
    arguments: str,
    way: str,
    plan: bool,
    mode: ChatMode,
) -> None:
    """OpenCode asks for none of these ways, so Skynet asks in each asking mode, and plan mode refuses what can write.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        entry: What the server lists for the command.
        arguments: What the user types after the command.
        way: How the command gets past OpenCode's questions; empty when it does not.
        plan: Whether the turn runs in plan mode.
        mode: The runtime mode.
    """
    (tmp_path / ".git").mkdir()
    config = _config(tmp_path, "text", mode, interaction_mode="plan" if plan else "default")
    config = replace(config, env={**config.env, "FAKE_OC_ENTRY": json.dumps(entry)})
    session = opencode.OpenCodeSession(str(fake_opencode))
    cards = []
    events = []
    try:
        async for event in session.run_turn(config, f"/check {arguments}".strip()):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                cards.append(event)
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    refused = plan and way not in ("", "file")
    # A command in plan mode runs with the rules of Supervised.
    asks = bool(way) and not refused and (plan or mode is not ChatMode.FULL_ACCESS)
    assert len(cards) == int(asks)
    word = {"shell": "shell command", "unknown": "does not show", "file": "file"}.get(way, way)
    assert all(word in str(card.reason) and card.session_scope is False for card in cards)
    sent = any(str(e.get("path")).endswith("/command") and e.get("method") == "POST" for e in _log(tmp_path))
    assert sent is not refused
    ended = events[-1]
    assert isinstance(ended, TurnCompleted)
    assert ended.stop_reason == ("error" if refused else "end_turn")
    assert not refused or "Turn plan mode off" in (ended.error or "")


@pytest.mark.parametrize(
    ("arguments", "asks"), [("fix @general", True), ("fix @someone", True), ("mail ann@general.com", False)]
)
async def test_an_unread_agent_list_counts_each_name_as_an_agent(
    fake_opencode: Path, tmp_path: Path, arguments: str, asks: bool
) -> None:
    """With no list, a name could be a subagent.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        arguments: What the user types after the command.
        asks: Whether the user must approve the command.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    cards = []
    try:
        async for event in session.run_turn(_config(tmp_path, "no agents"), f"/review {arguments}"):
            if isinstance(event, ApprovalRequested):
                cards.append(event)
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert len(cards) == int(asks)


def test_a_name_outside_a_repository_is_a_file_from_the_root(tmp_path: Path) -> None:
    """OpenCode takes ``/`` as the project of a folder with no repository.

    Args:
        tmp_path: The test's temporary folder.
    """
    folder = tmp_path / "web"
    folder.mkdir()
    assert opencode.reads_without_asking("etc/hosts", folder)
    (tmp_path / ".git").mkdir()
    assert not opencode.reads_without_asking("etc/hosts", folder)


@pytest.mark.parametrize(
    ("template", "arguments", "filled"),
    [
        ("a $1 b $2", "x 'y z' w", "a x b y z w"),
        ("$2 $1", "x", " x"),
        ("$0-$1", "x", "undefined-x"),
        ("$0", "x y", "y"),
        ("$1", "[Image 1] x", "[Image 1] x"),
        ("a $ARGUMENTS b", "$$ $& $` $' $1", "a $ $ARGUMENTS a   b $1 b"),
        ("$1", "$$ $ARGUMENTS", "$$ $ $ARGUMENTS"),
        ("a", " ", "a"),
        ("a", "b", "a\n\nb"),
    ],
)
def test_the_arguments_fill_a_template_as_in_opencode(template: str, arguments: str, filled: str) -> None:
    """The check of a command reads the text that OpenCode makes, with its JavaScript replacement.

    Args:
        template: The command's template.
        arguments: The text after the command.
        filled: What OpenCode 1.18.31 makes of them.
    """
    assert opencode.fill_template(template, arguments) == filled


async def _turn(
    binary: Path, tmp_path: Path, mode: ChatMode, plan: bool, resume_id: str | None, typed: str = "hi", **env: str
) -> TurnCompleted:
    """Run one turn on a server of its own, as the app does.

    Args:
        binary: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        mode: The runtime mode.
        plan: Whether the turn runs in plan mode.
        resume_id: The session to continue.
        typed: The user's message.
        **env: More variables for the fake.

    Returns:
        The end of the turn.
    """
    config = _config(tmp_path, "text", mode, interaction_mode="plan" if plan else "default", resume_id=resume_id)
    session = opencode.OpenCodeSession(str(binary))
    try:
        end = (await _collect(session, replace(config, env={**config.env, **env}), typed))[-1]
    finally:
        await session.close()
    assert isinstance(end, TurnCompleted)
    return end


def _stored_rules(tmp_path: Path, session_id: str | None) -> list[dict[str, str]]:
    """Read the rules that the fake server holds for a session.

    Args:
        tmp_path: The test's temporary folder.
        session_id: The session.

    Returns:
        The full rule list.
    """
    return json.loads((tmp_path / "log.jsonl.rules").read_text())[session_id]


@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("typed", ["make a plan", "/think"])
async def test_a_plan_turn_leaves_no_rule_behind(
    fake_opencode: Path, tmp_path: Path, mode: ChatMode, typed: str
) -> None:
    """OpenCode adds rules to the stored ones, and a subagent takes each denial, so a later allow does not help it.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        mode: The runtime mode.
        typed: The message of the plan turn.
    """
    first = await _turn(fake_opencode, tmp_path, mode, False, None)
    before = _stored_rules(tmp_path, first.resume_id)
    plan = await _turn(fake_opencode, tmp_path, mode, True, first.resume_id, typed)
    planned = opencode.plan_rules(ChatMode.SUPERVISED)
    # The last rules decide, and they ask before each command, whatever the chat's mode is.
    assert _stored_rules(tmp_path, plan.resume_id)[-len(planned) :] == planned
    again = await _turn(fake_opencode, tmp_path, mode, True, plan.resume_id, typed)
    # The history stays in the same session while the plan goes on.
    assert (plan.resume_id, again.resume_id) == ("ses_new", "ses_new")
    last = await _turn(fake_opencode, tmp_path, mode, False, again.resume_id)
    assert (last.stop_reason, last.resume_id) == ("end_turn", "ses_fork")
    assert _stored_rules(tmp_path, last.resume_id) == before == opencode.permission_rules(mode)
    assert [e["body"] for e in _log(tmp_path) if str(e.get("path")).endswith("/fork")] == [{}]
    assert _request(tmp_path, "POST", "/session/ses_new/fork")


@pytest.mark.parametrize(
    ("first", "then", "forks"),
    [
        (ChatMode.SUPERVISED, ChatMode.SUPERVISED, False),
        (ChatMode.SUPERVISED, ChatMode.AUTO_ACCEPT_EDITS, False),
        (ChatMode.AUTO_ACCEPT_EDITS, ChatMode.SUPERVISED, False),
        (ChatMode.FULL_ACCESS, ChatMode.SUPERVISED, False),
        # Each denial of Supervised would stay for the subagents of Full access.
        (ChatMode.SUPERVISED, ChatMode.FULL_ACCESS, True),
    ],
)
async def test_a_mode_change_copies_the_session_only_for_an_old_denial(
    fake_opencode: Path, tmp_path: Path, first: ChatMode, then: ChatMode, forks: bool
) -> None:
    """A copy costs the to-do list, so only a denial that the new mode does not have makes one.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        first: The mode of the first turn.
        then: The mode of the second turn.
        forks: Whether the second turn runs in a copy.
    """
    start = await _turn(fake_opencode, tmp_path, first, False, None)
    end = await _turn(fake_opencode, tmp_path, then, False, start.resume_id)
    assert end.resume_id == ("ses_fork" if forks else "ses_new")
    rules = _stored_rules(tmp_path, end.resume_id)
    expected = opencode.permission_rules(then)
    assert rules[-len(expected) :] == expected
    assert [rule for rule in rules if rule["action"] == "deny" and rule not in expected] == []


async def test_a_server_that_takes_no_rules_gets_a_new_session(fake_opencode: Path, tmp_path: Path) -> None:
    """An old OpenCode drops the rules of a resumed session, so a plan turn there could change files.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    old = {"FAKE_OC_OLD": "1"}
    first = await _turn(fake_opencode, tmp_path, ChatMode.FULL_ACCESS, False, None, **old)
    same = await _turn(fake_opencode, tmp_path, ChatMode.FULL_ACCESS, False, first.resume_id, **old)
    assert (same.stop_reason, same.resume_id) == ("end_turn", "ses_new")
    plan = await _turn(fake_opencode, tmp_path, ChatMode.FULL_ACCESS, True, same.resume_id, **old)
    # The turn runner starts a new session with the chat's history after this.
    assert (plan.stop_reason, plan.resume_failed, plan.resume_id) == ("error", True, None)
    assert sum(str(e.get("path")).endswith("/prompt_async") for e in _log(tmp_path)) == 2


@pytest.mark.parametrize("extra", [{"fork": True}, {"rollback_turns": 1}])
async def test_the_copied_messages_of_a_fork_are_not_a_new_reply(
    fake_opencode: Path, tmp_path: Path, extra: dict[str, Any]
) -> None:
    """OpenCode announces each message that it copies, and an old reply must not show or count again.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        extra: What makes the turn fork.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, _config(tmp_path, "text", resume_id="ses_old", **extra))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_fork", "end_turn")
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hel", "lo"]
    assert not [e for e in events if isinstance(e, UsageUpdated)]


async def test_a_stop_before_the_card_shows_no_card(fake_opencode: Path, tmp_path: Path) -> None:
    """A card after the user's Stop would hold the turn open for an answer.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
    """
    session = opencode.OpenCodeSession(str(fake_opencode))
    wait_for_command = session._wait_for_command

    async def read_then_stop(prompt: str, cwd: Path) -> tuple[tuple[dict[str, Any], ...], bool]:
        """Take the user's Stop while the setup reads the commands.

        Args:
            prompt: The message.
            cwd: The chat's folder.

        Returns:
            The commands, and whether the list is full.
        """
        rows = await wait_for_command(prompt, cwd)
        await session.interrupt()
        return rows

    session._wait_for_command = read_then_stop  # type: ignore[method-assign]
    config = _config(tmp_path, "text")
    config = replace(config, env={**config.env, "FAKE_OC_TEMPLATE": json.dumps(_SHELL)})
    try:
        events = await asyncio.wait_for(_collect(session, config, "/review"), 10)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "interrupted")
    assert not [event for event in events if isinstance(event, ApprovalRequested)]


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
        typed: The user's message. Text and a command both ask for each shell command, as in Supervised.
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
    assert rules[:-2] == opencode.permission_rules(ChatMode.SUPERVISED)
    assert rules[-2:] == [
        {"permission": "edit", "pattern": "*", "action": "deny"},
        {"permission": "task", "pattern": "*", "action": "deny"},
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
            "per_1",
            "command",
            "bash",
            "rm x",
            {"permission": "bash", "patterns": ["rm x"], "metadata": {}},
            session_narrow=False,  # The tool call runs another command.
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


async def test_a_stop_ends_the_read_of_the_model_at_once(
    fake_opencode: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can stop the turn while the server holds its answer about the model.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's folder.
        monkeypatch: Makes the limits of the read much longer than the test.
    """
    for name in ("_ABORT_TIMEOUT_SECONDS", "_REQUEST_TIMEOUT_SECONDS"):
        monkeypatch.setattr(opencode, name, 600.0)
    session = opencode.OpenCodeSession(str(fake_opencode))
    turn = asyncio.create_task(_collect(session, _config(tmp_path, "hold provider")))
    try:
        async with asyncio.timeout(30):
            while not (  # noqa: ASYNC110 -- the state is another process's, which sets no asyncio event
                (tmp_path / "log.jsonl").exists() and any(e.get("path") == "/provider" for e in _log(tmp_path))
            ):
                await asyncio.sleep(0.05)
        assert session._proc is not None
        pid = session._proc.pid
        await session.interrupt()
        async with asyncio.timeout(5):
            events = await turn
    finally:
        await session.close()
    assert events == [TurnCompleted("ses_new", "interrupted")]
    assert not [e for e in _log(tmp_path) if str(e.get("path", "")).endswith("/prompt_async")]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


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
    """List only connected providers' models as ``providerID/modelID``, sorted by name, with OpenCode's own default.

    Args:
        fake_opencode: The fake ``opencode`` executable.
    """
    models = await opencode.OpenCodeSession(str(fake_opencode)).list_models()
    assert models == [ProviderModel("opencode/a", "Ant"), ProviderModel("opencode/z", "Zed", default=True)]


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

    async def start(
        cwd: Path, extra_env: dict[str, str], *, code_mode: bool = False, launcher: Path | None = None
    ) -> None:
        """Skip the server start.

        Args:
            cwd: Unused.
            extra_env: Unused.
            code_mode: Unused.
            launcher: Unused.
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
            "per_1",
            "file_change",
            "edit",
            "/w/a.py",
            {"permission": "edit", "patterns": ["/w/a.py"], "metadata": {}},
            session_narrow=False,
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


@pytest.mark.parametrize(
    ("name", "limited"),
    [
        ("provider.go-limit", True),
        ("provider.free-limit", True),
        ("provider.chatgpt-limit", True),
        ("provider.chatgpt-workspace-limit", True),
        ("provider.rate-limit", False),
        ("APIError", False),
    ],
)
async def test_only_a_named_plan_limit_is_a_usage_limit(
    fake_opencode: Path, tmp_path: Path, name: str, limited: bool
) -> None:
    """The error's name tells a used-up plan from another error, and the text does not.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        name: The name of the error.
        limited: Whether the plan is used up.
    """
    config = _config(tmp_path, "error")
    config.env["FAKE_OC_ERROR"] = name
    session = opencode.OpenCodeSession(str(fake_opencode))
    try:
        events = await _collect(session, config)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("ses_new", "error", "quota gone")
    assert [event for event in events if isinstance(event, UsageLimitReached)] == [
        UsageLimitReached(window="opencode")
    ] * limited


@pytest.mark.parametrize("added", [False, True])
async def test_an_added_account_does_not_use_the_users_own_server(
    fake_opencode: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, added: bool
) -> None:
    """The user's server is signed in to the first account, so an added account starts its own server.

    Args:
        fake_opencode: The fake ``opencode`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
        added: Whether the chat uses an added account.
    """
    monkeypatch.setattr(opencode.cli_settings, "value_for", lambda *_args: "http://127.0.0.1:9")
    monkeypatch.setattr(opencode.cli_settings, "secret_for", lambda *_args: None)
    joined = AsyncMock()
    config = _config(tmp_path, "text")
    session = opencode.OpenCodeSession(str(fake_opencode))
    monkeypatch.setattr(session, "_connect", joined)
    env = {**config.env, **({"XDG_DATA_HOME": str(tmp_path / "account")} if added else {})}
    try:
        await session._start(tmp_path, env)
        assert session._external is not added
        [call] = joined.await_args_list
        assert (call.args[0] == "http://127.0.0.1:9") is not added
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("permission", "patterns", "tool_input", "whole"),
    [
        ("bash", ["make test"], {"command": "make test", "description": "Test", "timeout": 5}, True),
        ("bash", ["make test"], {"command": "make test && rm x"}, False),
        ("bash", ["make test", "rm x"], {"command": "make test && rm x"}, False),
        ("bash", ["make test"], {"command": "make test", "workdir": "/etc"}, False),
        ("bash", ["make test"], {}, False),
        ("edit", ["/w/a.py"], {"filePath": "/w/a.py", "newString": "x"}, False),
        ("docs_search", ["*"], {"query": "x"}, False),
    ],
)
def test_only_a_full_shell_command_is_the_same_action(
    permission: str, patterns: list[str], tool_input: dict[str, Any], whole: bool
) -> None:
    """The patterns of an edit, an MCP tool or a joined command leave out what the tool does.

    Args:
        permission: The request's permission name.
        patterns: The request's patterns.
        tool_input: The input of the tool call.
        whole: Whether the patterns hold all of it.
    """
    assert opencode._is_whole_command(permission, patterns, tool_input) is whole


async def test_a_cancel_that_comes_with_the_server_url_ends_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cancel in the same loop step as the server's URL still cancels the start.

    Args:
        monkeypatch: Replaces the server process and the client.
        tmp_path: The chat's folder.
    """
    session = opencode.OpenCodeSession("opencode")
    waits: asyncio.Queue[asyncio.Future[str]] = asyncio.Queue()

    async def read_output(_stream: Any, ready: asyncio.Future[str] | None) -> None:
        """Keep the future that the start waits for.

        Args:
            _stream: The server's output.
            ready: The future of the server's URL.
        """
        if ready is not None:
            waits.put_nowait(ready)

    process = SimpleNamespace(stdout=None, stderr=None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(opencode, "record_cli", lambda _proc: None)
    monkeypatch.setattr(session, "_read_output", read_output)
    monkeypatch.setattr(session, "_connect", AsyncMock())
    start = asyncio.create_task(session._start(tmp_path, {}))
    async with asyncio.timeout(5):
        waiter = await waits.get()
    waiter.set_result("http://127.0.0.1:1")
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start


async def test_a_cancel_that_comes_with_the_event_connection_ends_the_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cancel in the same loop step as the event connection opens no session.

    Args:
        monkeypatch: Replaces the server.
        tmp_path: The chat's folder.
    """
    session = opencode.OpenCodeSession("opencode")
    waits: asyncio.Queue[asyncio.Future[None]] = asyncio.Queue()

    async def read_events(connected: asyncio.Future[None]) -> None:
        """Keep the future that the turn waits for.

        Args:
            connected: The future of the event connection.
        """
        waits.put_nowait(connected)

    opened = AsyncMock(side_effect=opencode.OpenCodeError("opened"))
    monkeypatch.setattr(session, "_start", AsyncMock())
    monkeypatch.setattr(session, "_read_events", read_events)
    monkeypatch.setattr(session, "_open_session", opened)
    turn = asyncio.ensure_future(anext(session.run_turn(_config(tmp_path, "text"), "hi")))
    async with asyncio.timeout(5):
        waiter = await waits.get()
    waiter.set_result(None)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    opened.assert_not_called()


@pytest.mark.parametrize("steps", range(4))
@pytest.mark.parametrize("wait", ["events", "agents", "commands"])
async def test_a_cancel_that_comes_with_a_server_answer_ends_the_wait(
    wait: str, steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel ends a wait of the turn, also when the server answers with it.

    Args:
        wait: What the turn waits for.
        steps: The loop steps between the answer and the cancel.
        monkeypatch: Replaces the server.
    """
    session = opencode.OpenCodeSession("opencode")
    answered = asyncio.Event()

    async def call(_method: str, _path: str) -> list[Any]:
        """Answer with an empty list.

        Args:
            _method: Not used.
            _path: Not used.

        Returns:
            The empty list.
        """
        await answered.wait()
        return []

    monkeypatch.setattr(session, "_call", call)
    if wait == "events":
        server: Any = SimpleNamespace(translate=AsyncMock(return_value=[]))
        session._v2 = server

    async def turn() -> None:
        """Wait as the turn does, and then go on with the turn."""
        if wait == "events":
            await session._next_events()
        elif wait == "agents":
            await session._names_agent({"rev"})
        else:
            await anext(session._command_lists())
        await asyncio.Event().wait()

    waiting = asyncio.create_task(turn())
    await asyncio.sleep(0.01)
    session._events.put_nowait(object())
    answered.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting}, timeout=0.2)
    ended = waiting.cancelled()
    waiting.cancel()
    assert ended


@pytest.mark.parametrize("steps", range(4))
@pytest.mark.parametrize("wait", ["abort", "interrupt", "shells", "delete"])
async def test_a_cancel_that_comes_with_an_answer_at_the_close_is_kept(
    wait: str, steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new turn ends the old session in its own task, so a cancel there also ends the new turn.

    Args:
        wait: The answer that comes with the cancel.
        steps: The loop steps between the answer and the cancel.
        monkeypatch: Replaces the server.
    """
    session = opencode.OpenCodeSession("opencode")
    session._session_id = "s1"
    asked = asyncio.Event()
    answered = asyncio.Event()

    async def answer(*_: Any) -> bool:
        """Hold the answer until the test gives it.

        Args:
            _: Not used.

        Returns:
            True, for an agent that was busy.
        """
        asked.set()
        await answered.wait()
        return True

    if wait in ("interrupt", "shells"):
        server: Any = SimpleNamespace(interrupt=answer, stop_shells=answer)
        session._v2 = server
    else:
        monkeypatch.setattr(session, "_call", answer)
    if wait == "delete":
        client: Any = AsyncMock()
        session._client, session._discard = client, True

    async def turn() -> None:
        """End the old session, and then go on with the new turn."""
        await (session.interrupt() if wait in ("abort", "interrupt") else session.close())
        await asyncio.Event().wait()

    waiting = asyncio.create_task(turn())
    async with asyncio.timeout(5):
        await asked.wait()
    answered.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting}, timeout=0.2)
    ended = waiting.cancelled()
    waiting.cancel()
    assert ended
