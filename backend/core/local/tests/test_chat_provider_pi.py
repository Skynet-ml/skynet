"""Tests for the ``pi --mode rpc`` chat provider, against a fake Pi that speaks Pi's RPC wire format."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from core.local.chat_providers import pi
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
    Notice,
    ReasoningDelta,
    SessionConfig,
    TextDelta,
    ToolFinished,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageUpdated,
    UserInputRequested,
)

# The fake replays pi 0.87.1's RPC lines (dist/modes/rpc/rpc-mode.js): `{type, id}` commands,
# `{type: "response", id, command, success}` answers, agent events and extension_ui_request dialogs.
_FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time

    log = open(os.environ["FAKE_PI_LOG"], "a")
    scenario = os.environ.get("FAKE_PI_SCENARIO", "text")
    argv = sys.argv[1:]
    extension = argv[argv.index("--extension") + 1] if "--extension" in argv else None
    prompt_file = argv[argv.index("--append-system-prompt") + 1] if "--append-system-prompt" in argv else None
    log.write(json.dumps({
        "argv": argv,
        "env": {key: os.environ.get(key) for key in (
            "SKYNET_MCP_URL", "SKYNET_MCP_BEARER_TOKEN", "SKYNET_MCP_NAME", "SKYNET_PI_RUNTIME_MODE",
            "SKYNET_PI_MCP_EXTENSION_PATH", "OPENAI_API_KEY")},
        "extension": open(extension).read() if extension else None,
        "system_prompt": open(prompt_file).read() if prompt_file else None,
    }) + "\\n")
    log.flush()
    SESSION = argv[argv.index("--session") + 1] if "--session" in argv else "/sessions/new.jsonl"
    if "--fork" in argv:
        SESSION = "/sessions/copy.jsonl"
    running = False
    ENTRIES = [
        {"id": "u1", "parentId": None, "type": "message", "message": {"role": "user"}},
        {"id": "a1", "parentId": "u1", "type": "message", "message": {"role": "assistant"}},
        {"id": "u2", "parentId": "a1", "type": "message", "message": {"role": "user"}},
        {"id": "a2", "parentId": "u2", "type": "message", "message": {"role": "assistant"}},
    ]

    def send(message):
        sys.stdout.write(json.dumps(message) + "\\n")
        sys.stdout.flush()

    def read():
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        message = json.loads(line)
        log.write(json.dumps(message) + "\\n")
        log.flush()
        return message

    def ok(message, data=None):
        send({"type": "response", "id": message["id"], "command": message["type"], "success": True,
              **({"data": data} if data is not None else {})})

    def delta(kind, text, index=0, **extra):
        send({"type": "message_update", "message": {"role": "assistant"},
              "assistantMessageEvent": {"type": kind, "contentIndex": index, "delta": text, **extra}})

    def end(stop="stop", error=None):
        send({"type": "message_end", "message": {"role": "assistant", "stopReason": stop,
              **({"errorMessage": error} if error else {})}})
        send({"type": "agent_end", "messages": []})
        send({"type": "agent_settled"})

    def ask(dialog_id, title, message):
        send({"type": "extension_ui_request", "id": dialog_id, "method": "confirm", "title": title,
              "message": message})
        answer = read()
        while answer["type"] != "extension_ui_response":
            handle(answer)
            answer = read()
        return answer

    def tool(phase, call_id, name, **extra):
        send({"type": "tool_execution_" + phase, "toolCallId": call_id, "toolName": name, **extra})

    def run_scenario():
        global running
        running = True
        send({"type": "agent_start"})
        send({"type": "message_start", "message": {"role": "user"}})
        send({"type": "message_end", "message": {"role": "user"}})
        if scenario == "text":
            delta("thinking_delta", "think")
            delta("text_delta", "Hel", 1)
            delta("text_delta", "lo", 1)
            send({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash", "args": {"command": "ls"}})
            send({"type": "tool_execution_end", "toolCallId": "c1", "toolName": "bash",
                  "result": {"content": [{"type": "text", "text": "a.txt"}], "details": {}}, "isError": False})
            send({"type": "tool_execution_start", "toolCallId": "t1", "toolName": "mcp__skynet__list_runs",
                  "args": {"limit": 1}})
            send({"type": "tool_execution_end", "toolCallId": "t1", "toolName": "mcp__skynet__list_runs",
                  "result": {"content": [{"type": "text", "text": "denied"}]}, "isError": True})
            end()
        elif scenario == "approval":
            for dialog_id in ("d1", "d2"):
                answer = ask(dialog_id, "Allow bash?", '{"command": "rm x"}')
                if answer.get("cancelled"):
                    return
            end()
        elif scenario == "kinds":
            ask("e1", "Allow edit?", '{"path": "a.txt"}')
            ask("m1", "Allow mcp__skynet__start_run?", "{}")
            end()
        elif scenario == "dialog":
            send({"type": "extension_ui_request", "id": "n1", "method": "notify", "message": "hello",
                  "notifyType": "warning"})
            send({"type": "extension_ui_request", "id": "s1", "method": "select", "title": "Pick",
                  "options": ["a", ""]})
            read()
            send({"type": "extension_ui_request", "id": "i1", "method": "input", "title": "Name",
                  "placeholder": "your name"})
            read()
            end()
        elif scenario == "steer":
            delta("text_delta", "working")
            steer = read()
            ok(steer)
            delta("text_delta", "got " + steer["message"])
            end()
        elif scenario == "steerhandled":
            delta("text_delta", "working")
            steer = read()
            end()
            ok(steer, {"disposition": "handled"})
        elif scenario == "steerstop":
            delta("text_delta", "working")
            steer = read()
            end()
            # Pi reads the Stop's clear_queue after the steer, which it then takes but runs no more.
            command = read()
            ok(steer)
            while command["type"] != "abort":
                handle(command)
                command = read()
            ok(command)
        elif scenario == "twosteer":
            delta("text_delta", "working")
            first = read()
            second = read()
            end()
            ok(first)
            # Pi is idle when the probe asks, but it has not answered the second steer yet.
            probe = read()
            ok(probe, {"sessionFile": SESSION, "isStreaming": False, "isCompacting": False, "pendingMessageCount": 0})
            # Skynet reads the probe's answer before the second steer's answer comes.
            time.sleep(0.2)
            ok(second)
            send({"type": "agent_start"})
            send({"type": "message_start", "message": {"role": "assistant"}})
            delta("text_delta", "got " + second["message"])
            end()
        elif scenario == "steercompact":
            delta("text_delta", "working")
            steer = read()
            end()
            ok(steer)
            # Pi compacts before the steer's run streams, so the settle probe must not end the turn.
            probe = read()
            ok(probe, {"sessionFile": SESSION, "isStreaming": False, "isCompacting": True})
            send({"type": "agent_start"})
            send({"type": "message_start", "message": {"role": "assistant"}})
            delta("text_delta", "got " + steer["message"])
            end()
        elif scenario == "steerlate":
            delta("text_delta", "working")
            steer = read()
            # Pi settled before it read the steer, so the steer starts a new run.
            end()
            ok(steer)
            send({"type": "agent_start"})
            send({"type": "message_start", "message": {"role": "assistant"}})
            delta("text_delta", "got " + steer["message"])
            end()
        elif scenario == "features":
            send({"type": "message_update", "message": {"role": "assistant"},
                  "assistantMessageEvent": {"type": "start"},
                  "usage": {"input": 10, "cacheRead": 5, "cacheWrite": 1, "output": 4, "totalTokens": 20}})
            send({"type": "message_update", "message": {"role": "assistant"},
                  "assistantMessageEvent": {"type": "start"}, "usage": {"totalTokens": 20}})
            tool("start", "b1", "bash", args={"command": "make"})
            tool("update", "b1", "bash", partialResult={"content": [{"type": "text", "text": "one"}]})
            tool("update", "b1", "bash", partialResult={"content": [{"type": "text", "text": "e\\ntwo"}],
                 "details": {"truncation": {"totalBytes": 7}}})
            tool("end", "b1", "bash", result={"content": [{"type": "text", "text": "one\\ntwo"}],
                 "details": {"exitCode": 2}}, isError=True)
            tool("start", "e1", "edit", args={"path": "@a.py"}, parentToolCallId="x1")
            tool("end", "e1", "edit", result={"content": [], "details": {"patch": "--- @a.py\\n+++ @a.py\\n@@"}})
            tool("start", "s1", "subagent", args={"tasks": []})
            tool("update", "s1", "subagent", partialResult={"details": {"results": [
                {"agent": "scout", "task": "look", "model": "m", "finished": False},
                {"agent": "fixer", "task": "fix", "step": 7, "finished": False}]}})
            tool("end", "s1", "subagent", result={"content": [{"type": "text", "text": "done"}], "details": {
                "results": [{"agent": "scout", "task": "look", "model": "m", "exitCode": 0, "messages": [
                    {"role": "assistant", "content": [{"type": "text", "text": "found"}]}]}]}})
            send({"type": "compaction_start", "reason": "manual"})
            send({"type": "compaction_end", "result": {"summary": "short"}, "aborted": False})
            send({"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "delayMs": 1500,
                  "errorMessage": "overloaded"})
            send({"type": "auto_retry_end", "success": False, "attempt": 3, "finalError": "gave up"})
            send({"type": "message_end", "message": {"role": "custom", "display": True,
                  "content": [{"type": "text", "text": "from extension"}]}})
            end()
        elif scenario == "stream":
            send({"type": "message_start", "message": {"role": "assistant"}})
            delta("thinking_delta", "plan")
            delta("thinking_end", "", content="plan.")
            delta("text_start", "", 1)
            delta("text_delta", "  ", 1)
            delta("text_delta", "Hel", 1)
            delta("text_start", "", 1)
            delta("text_delta", "Hi", 1)
            delta("text_delta", " there", 1)
            delta("text_end", "", 1, content="Hi there!")
            delta("text_delta", "late", 1)
            delta("text_delta", "\\n\\n", 2)
            delta("text_end", "", 2, content="")
            delta("text_delta", "x", 3)
            delta("text_start", "", 3)
            delta("text_end", "", 3)
            send({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                  "provider": "anthropic", "model": "claude-x"}})
            send({"type": "message_start", "message": {"role": "assistant"}})
            delta("text_delta", "next", 1)
            end()
        elif scenario == "unsolicited":
            end()
            send({"type": "agent_start"})
        elif scenario == "expiry":
            send({"type": "extension_ui_request", "id": "x1", "method": "select", "title": "Late",
                  "options": ["a"], "timeout": -1})
            read()
            ask("c1", "Allow bash?", "{}")
            end()
        elif scenario == "rpiv":
            questions = [{"question": "Color?", "header": "Pick", "options": [
                {"label": "Red", "description": "warm"},
                {"label": "Blue", "description": "cool", "preview": "BLUE"}]}]
            tool("start", "q1", "ask_user_question", args={"questions": json.dumps(questions)})
            lines = ["1. Red \\u2014 warm", "2. Blue \\u2014 cool"]
            send({"type": "extension_ui_request", "id": "s1", "method": "select",
                  "title": "[Pick] Color?\\n\\n--- 2. Blue preview ---\\nBLUE", "options": [*lines, "Type something."]})
            if read().get("value") == "Type something.":
                send({"type": "extension_ui_request", "id": "i1", "method": "input", "placeholder": "",
                      "title": "[Pick] Color?\\n\\n" + "\\n".join(lines) + "\\n\\nType your answer"})
                read()
            tool("end", "q1", "ask_user_question", result={"content": []})
            end()
        elif scenario == "extension_error":
            send({"type": "extension_error", "extensionPath": "/ext/lint/index.ts", "event": "tool_call",
                  "error": "  bad config  "})
            end()
            send({"type": "extension_error", "extensionPath": "/ext/notify.js", "error": "x" * 2100})
        elif scenario == "interrupt":
            delta("text_delta", "working")
        elif scenario == "error":
            end("error", "rate limited")
        elif scenario == "crash":
            sys.stderr.write("boom: sign-in expired\\n")
            sys.stderr.flush()
            sys.exit(3)
        elif scenario == "hang":
            child = subprocess.Popen(["sleep", "60"])
            log.write(json.dumps({"child": child.pid}) + "\\n")
            log.flush()
            delta("text_delta", "started")

    def handle(message):
        global SESSION, running
        kind = message.get("type")
        if kind == "prompt":
            if message["message"].startswith("/skynet-service-tier"):
                ok(message, {"disposition": "handled"})
                return
            if running:
                ok(message)
                return
            if scenario == "no_key":
                send({"type": "response", "id": message["id"], "command": "prompt", "success": False,
                      "error": "No API key found for anthropic"})
                return
            ok(message)
            run_scenario()
            running = False
        elif kind == "get_state":
            ok(message, {"sessionFile": SESSION, "sessionId": "s1", "isStreaming": False,
                         "model": {"provider": "anthropic", "id": "claude-x", "contextWindow": 1000}})
        elif kind == "get_entries":
            ok(message, {"leafId": "a2", "entries": ENTRIES})
        elif kind == "fork":
            SESSION = "/sessions/branch.jsonl"
            ok(message, {"text": "", "cancelled": False})
        elif kind == "set_thinking_level":
            ok(message)
        elif kind == "abort":
            end("aborted")
            ok(message)
        elif kind == "clear_queue":
            ok(message, {"steering": [], "followUp": []})
        elif kind == "set_model":
            ok(message, {"provider": message["provider"], "id": message["modelId"]})
        elif kind == "get_available_models":
            ok(message, {"models": [
                {"provider": "anthropic", "id": "claude-x", "name": "Claude X"},
                {"provider": "openai", "id": "gpt-y"},
                {"provider": "anthropic", "id": "claude-x", "name": "Claude X"}]})

    while True:
        handle(read())
    """
)


@pytest.fixture
def fake_pi(tmp_path: Path) -> Path:
    """Write the fake ``pi`` executable.

    Args:
        tmp_path: The test's folder.

    Returns:
        The executable's path.
    """
    path = tmp_path / "pi"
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
        model=extra.pop("model", "default"),
        cwd=tmp_path,
        mode=mode,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123"),
        env={"FAKE_PI_LOG": str(tmp_path / "log.jsonl"), "FAKE_PI_SCENARIO": scenario},
        **extra,
    )


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read what the fake received.

    Args:
        tmp_path: The test's folder.

    Returns:
        The logged lines.
    """
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]


def _commands(tmp_path: Path, kind: str) -> list[dict[str, Any]]:
    """Return every command of one type the fake received.

    Args:
        tmp_path: The test's folder.
        kind: The command type.

    Returns:
        The commands.
    """
    return [m for m in _log(tmp_path) if m.get("type") == kind]


async def _run(session: pi.PiChatSession, config: SessionConfig, decision: ApprovalDecision | None = None) -> list[Any]:
    """Run one turn and answer each approval with one decision.

    Args:
        session: The provider session.
        config: The session config.
        decision: The answer to every approval.

    Returns:
        The turn's events.
    """
    events = []
    async for event in session.run_turn(config, "hi"):
        events.append(event)
        if isinstance(event, ApprovalRequested) and decision is not None:
            await session.respond(event.request_id, decision)
    return events


@pytest.mark.parametrize(
    ("mode", "runtime"),
    [
        (ChatMode.SUPERVISED, "approval-required"),
        (ChatMode.AUTO_ACCEPT_EDITS, "auto-accept-edits"),
        (ChatMode.AUTO, "approval-required"),
        (ChatMode.FULL_ACCESS, "full-access"),
    ],
)
async def test_launch_per_mode(tmp_path: Path, fake_pi: Path, mode: ChatMode, runtime: str) -> None:
    """Each mode reaches the bridge as T3's runtime mode; the token is in the environment only.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        mode: The chat mode of the turn.
        runtime: The expected runtime mode of the bridge.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "text", mode, system_prompt="Be brief."))
        folder = Path(session._folder or "")
        assert await asyncio.to_thread(folder.is_dir)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("/sessions/new.jsonl")
    assert not await asyncio.to_thread(folder.exists)
    start = _log(tmp_path)[0]
    extension = str(folder / "skynet-pi-mcp-extension.ts")
    assert start["argv"] == [
        "--mode",
        "rpc",
        "--append-system-prompt",
        str(folder / "skynet-system-prompt.md"),
        "--extension",
        extension,
    ]
    assert start["env"] == {
        "SKYNET_MCP_URL": "http://127.0.0.1:9/mcp",
        "SKYNET_MCP_BEARER_TOKEN": "tok-123",
        "SKYNET_MCP_NAME": "skynet",
        "SKYNET_PI_RUNTIME_MODE": runtime,
        "SKYNET_PI_MCP_EXTENSION_PATH": extension,
        "OPENAI_API_KEY": None,
    }
    assert start["extension"] == pi.EXTENSION_SOURCE
    assert start["system_prompt"] == "Be brief."
    assert _commands(tmp_path, "prompt")[0]["message"] == "hi"
    assert not _commands(tmp_path, "set_model")


def test_extension_bridges_mcp_and_gates_tools() -> None:
    """The bridge keeps T3's MCP calls and permission gate, and reads Skynet's variables."""
    source = pi.EXTENSION_SOURCE
    for needle in (
        '"initialize"',
        '"notifications/initialized"',
        '"tools/list"',
        '"tools/call"',
        "ctx.ui.confirm(`Allow ${toolName}?`",
        "if (isBridgeTool(toolName)) return;",
        "bridgeTools.add(toolName);",
        "mcp__${SERVER_NAME}__${name}",
        pi.URL_ENV,
        pi.TOKEN_ENV,
        pi.MODE_ENV,
        pi.EXTENSION_PATH_ENV,
    ):
        assert needle in source


async def test_text_reasoning_and_tool_events(tmp_path: Path, fake_pi: Path) -> None:
    """Deltas and tool executions become chat events, in order.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "text"))
    finally:
        await session.close()
    assert events == [
        ReasoningDelta("think"),
        TextDelta("Hel"),
        TextDelta("lo"),
        ToolStarted("c1", "bash", "bash", {"command": "ls"}, "command"),
        ToolFinished("c1", "a.txt"),
        ToolStarted(
            "t1",
            "mcp__skynet__list_runs",
            "mcp__skynet__list_runs",
            {"limit": 1},
            "mcp_tool",
            mcp_server="skynet",
            mcp_tool="list_runs",
        ),
        ToolFinished("t1", "denied", True),
        TurnCompleted("/sessions/new.jsonl"),
    ]


@pytest.mark.parametrize(
    ("decision", "wire", "asked"),
    [
        (ApprovalDecision.ACCEPT, [{"confirmed": True}, {"confirmed": True}], 2),
        (ApprovalDecision.ACCEPT_FOR_SESSION, [{"confirmed": True}, {"confirmed": True}], 1),
        (ApprovalDecision.DECLINE, [{"confirmed": False}, {"confirmed": False}], 2),
        (ApprovalDecision.CANCEL, [{"cancelled": True}], 1),
    ],
)
async def test_approval_round_trip(
    tmp_path: Path, fake_pi: Path, decision: ApprovalDecision, wire: list[dict[str, Any]], asked: int
) -> None:
    """Each decision answers the confirm dialog as T3 does; accept-for-session answers the same ask; cancel aborts.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        decision: The user's decision.
        wire: The answers that Pi must get, in order.
        asked: The number of approvals that the user must see.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "approval"), decision)
    finally:
        await session.close()
    approvals = [event for event in events if isinstance(event, ApprovalRequested)]
    assert len(approvals) == asked
    assert approvals[0] == ApprovalRequested("d1", "command", "Allow bash?", '{"command": "rm x"}', {"command": "rm x"})
    answers = [
        {k: v for k, v in m.items() if k in ("confirmed", "cancelled")}
        for m in _commands(tmp_path, "extension_ui_response")
    ]
    assert answers == wire
    if decision is ApprovalDecision.CANCEL:
        assert [m["type"] for m in _log(tmp_path)[-3:]] == ["clear_queue", "abort", "get_state"]
        assert events[-1] == TurnCompleted("/sessions/new.jsonl", "interrupted")
    else:
        assert events[-1] == TurnCompleted("/sessions/new.jsonl")


async def test_approval_kinds(tmp_path: Path, fake_pi: Path) -> None:
    """Edit and write are file changes; ``mcp__`` tools are MCP tools.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "kinds"), ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert [event.kind for event in events if isinstance(event, ApprovalRequested)] == ["file_change", "mcp_tool"]


async def test_dialogs_become_questions_and_notices(tmp_path: Path, fake_pi: Path) -> None:
    """Select and input dialogs ask the user as T3 does; notify is a notice and gets no answer.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "dialog"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested) and event.request_id == "s1":
                await session.respond_input("s1", {"s1": ["Empty value"]})
            elif isinstance(event, UserInputRequested):
                await session.respond_input("unknown", {})
                await session.respond_input(event.request_id, {})
    finally:
        await session.close()
    assert events == [
        Notice("warning", "hello"),
        UserInputRequested(
            "s1",
            (InputQuestion("s1", "Pick", "", (InputOption("a", "a"), InputOption("Empty value", "Empty value"))),),
        ),
        UserInputRequested(
            "i1",
            (
                InputQuestion(
                    "i1",
                    "your name",
                    "Name",
                    (InputOption("Submit empty value", "Send an empty string to the extension."),),
                ),
            ),
        ),
        TurnCompleted("/sessions/new.jsonl"),
    ]
    assert _commands(tmp_path, "extension_ui_response") == [
        {"type": "extension_ui_response", "id": "s1", "value": ""},
        {"type": "extension_ui_response", "id": "i1", "cancelled": True},
    ]


async def test_rich_items_usage_compaction_and_notices(tmp_path: Path, fake_pi: Path) -> None:
    """Tool items, subagent tasks, usage, compaction, retries and custom messages follow T3's Pi adapter.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "features"))
    finally:
        await session.close()
    assert events == [
        UsageUpdated(20, 1000, 16, 5, 4),
        ToolStarted("b1", "bash", "bash", {"command": "make"}, "command"),
        ToolOutputDelta("b1", "one"),
        ToolOutputDelta("b1", "\ntwo"),
        ToolFinished("b1", "one\ntwo", True, (), 2),
        ToolStarted("e1", "edit", "edit", {"path": "@a.py"}, "file_change", "x1"),
        ToolFinished("e1", "", False, (FileChange("a.py", "modify", "--- a.py\n+++ a.py\n@@"),)),
        ToolStarted("s1", "subagent", "subagent", {"tasks": []}, "other"),
        ToolStarted("s1:subagent:0", "scout", "scout", {"task": "look", "model": "m"}, "subagent", "s1"),
        ToolStarted("s1:subagent:7", "fixer", "fixer", {"task": "fix", "model": None}, "subagent", "s1"),
        ToolFinished("s1:subagent:0", "found"),
        ToolFinished("s1:subagent:7", ""),
        ToolFinished("s1", "done"),
        ContextCompacted("manual", "short"),
        Notice("warning", "overloaded", "retry", 1.5),
        Notice("error", "gave up"),
        Notice("info", "from extension"),
        TurnCompleted("/sessions/new.jsonl"),
    ]


async def test_steer_joins_the_running_turn(tmp_path: Path, fake_pi: Path) -> None:
    """``steer`` sends a prompt with ``streamingBehavior: steer`` only while a turn runs.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        assert await session.steer("early") is False
        async for event in session.run_turn(_config(tmp_path, "steer"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                assert await session.steer("also this") is True
    finally:
        await session.close()
    assert events[-2:] == [TextDelta("got also this"), TurnCompleted("/sessions/new.jsonl")]
    assert [(m["message"], m["streamingBehavior"]) for m in _commands(tmp_path, "prompt")] == [
        ("hi", "steer"),
        ("also this", "steer"),
    ]


async def test_a_steer_that_pi_reads_after_it_settled_runs_in_the_same_turn(tmp_path: Path, fake_pi: Path) -> None:
    """An ``agent_settled`` while a steer waits for its answer does not end the turn (T3 settle generation).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "steerlate"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                assert await session.steer("also this") is True
        assert session._proc is not None
        assert session._proc.returncode is None
    finally:
        await session.close()
    assert events[-2:] == [TextDelta("got also this"), TurnCompleted("/sessions/new.jsonl")]


async def test_a_settle_probe_while_pi_compacts_keeps_the_turn(tmp_path: Path, fake_pi: Path) -> None:
    """A probe answer with ``isCompacting`` does not end the turn; the steer's run ends it (T3 settle probe).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []

    async def run() -> None:
        """Run the turn and steer it once Pi works."""
        async for event in session.run_turn(_config(tmp_path, "steercompact"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                assert await session.steer("also this") is True

    try:
        await asyncio.wait_for(run(), 10)
        assert session._proc is not None
        assert session._proc.returncode is None
    finally:
        await session.close()
    assert events[-2:] == [TextDelta("got also this"), TurnCompleted("/sessions/new.jsonl")]


async def test_a_settle_probe_waits_for_an_open_steer(tmp_path: Path, fake_pi: Path) -> None:
    """An idle probe answer while a second steer waits for its answer does not end the turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    steers: list[asyncio.Task[bool]] = []

    async def run() -> None:
        """Run the turn and send two steers once Pi works."""
        async for event in session.run_turn(_config(tmp_path, "twosteer"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                steers.append(asyncio.create_task(session.steer("one")))
                await asyncio.sleep(0)
                steers.append(asyncio.create_task(session.steer("two")))

    try:
        await asyncio.wait_for(run(), 10)
        assert await asyncio.gather(*steers) == [True, True]
        assert session._proc is not None
        assert session._proc.returncode is None
    finally:
        await session.close()
    assert events[-2:] == [TextDelta("got two"), TurnCompleted("/sessions/new.jsonl")]


async def test_a_refused_steer_does_not_end_a_turn_that_still_streams() -> None:
    """A steer refused while a taken steer's run streams does not end the turn; that run's settle ends it."""
    session = pi.PiChatSession("pi")
    session._in_turn = True
    session._open_steers.add("A")
    session._on_event("agent_settled", {"type": "agent_settled"})
    probes = []

    async def fake_request(command: dict[str, Any], wait: float = 0, steer: bool = False) -> Any:
        """Answer get_state with a streaming Pi; the user sends steer B while the probe waits.

        Args:
            command: The command.
            wait: Unused.
            steer: Unused.

        Returns:
            Pi's state.
        """
        probes.append(command["type"])
        session._open_steers.add("B")
        return {"isStreaming": True, "isCompacting": False, "pendingMessageCount": 0}

    session._request = fake_request  # type: ignore[method-assign]
    # Pi takes A after its settle, and A's run starts before the probe task runs.
    await session._route({"type": "response", "id": "A", "command": "prompt", "success": True})
    await session._route({"type": "agent_start"})
    await asyncio.gather(*session._tasks, *session._probes)
    await session._route({"type": "response", "id": "B", "command": "prompt", "success": False, "error": "x"})
    await asyncio.gather(*session._tasks, *session._probes)
    assert session._in_turn
    assert session._events.empty()
    assert probes == ["get_state"]


async def test_a_compaction_after_a_held_settle_ends_the_turn_when_it_ends() -> None:
    """A steer refused while Pi compacts after its settle ends the turn once the compaction ends."""
    session = pi.PiChatSession("pi")
    session._in_turn = True
    session._open_steers.add("A")
    session._on_event("agent_settled", {"type": "agent_settled"})
    probes = []

    async def fake_request(command: dict[str, Any], wait: float = 0, steer: bool = False) -> Any:
        """Answer get_state with an idle Pi.

        Args:
            command: The command.
            wait: Unused.
            steer: Unused.

        Returns:
            Pi's state.
        """
        probes.append(command["type"])
        return {"isStreaming": False, "isCompacting": False, "pendingMessageCount": 0}

    session._request = fake_request  # type: ignore[method-assign]
    await session._route({"type": "compaction_start"})
    await session._route({"type": "response", "id": "A", "command": "prompt", "success": False, "error": "x"})
    await asyncio.gather(*session._tasks, *session._probes)
    assert session._in_turn
    await session._route({"type": "compaction_end"})
    await asyncio.gather(*session._tasks, *session._probes)
    assert not session._in_turn
    assert probes == ["get_state", "get_state"]


async def test_a_handled_steer_after_the_settle_ends_the_turn(tmp_path: Path, fake_pi: Path) -> None:
    """A steer that Pi handles as an extension command after it settled starts no run, so the turn ends.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []

    async def run() -> None:
        """Run the turn and steer it once Pi works."""
        async for event in session.run_turn(_config(tmp_path, "steerhandled"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                assert await session.steer("/skynet-service-tier fast") is True

    try:
        await asyncio.wait_for(run(), 10)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("/sessions/new.jsonl")


async def test_a_stop_while_the_settle_waits_for_a_steer_ends_the_turn(tmp_path: Path, fake_pi: Path) -> None:
    """A Stop while a steer holds Pi's settle ends the turn there (T3 ends an interrupted turn at its settle).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []

    async def run() -> None:
        """Run the turn, steer it, and stop it while Pi's settle waits for the steer."""
        async for event in session.run_turn(_config(tmp_path, "steerstop"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                steer = asyncio.create_task(session.steer("also this"))
                # Pi sends its settle once it read the steer; the hold has no event to wait on.
                for _ in range(500):
                    if session._settle_held:
                        break
                    await asyncio.sleep(0.01)
                assert session._settle_held
                await session.interrupt()
                await steer

    try:
        await asyncio.wait_for(run(), 10)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("/sessions/new.jsonl", "interrupted")


async def test_options_and_attachments(tmp_path: Path, fake_pi: Path) -> None:
    """Effort sets Pi's thinking level, fast mode sets the tier, and images go as base64 with their paths.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    image = tmp_path / "shot.png"
    image.write_bytes(b"png")
    notes = tmp_path / "notes.txt"
    notes.write_text("n")
    attachments = (Attachment(image, "shot.png", "image/png"), Attachment(notes, "notes.txt", "text/plain"))
    for options, files in (
        (TurnOptions(effort="high", fast_mode=True), attachments),
        (TurnOptions(effort="ultra"), ()),
    ):
        session = pi.PiChatSession(str(fake_pi))
        try:
            await _run(session, _config(tmp_path, "text", options=options, attachments=files))
        finally:
            await session.close()
    assert [m["level"] for m in _commands(tmp_path, "set_thinking_level")] == ["high"]
    prompts = _commands(tmp_path, "prompt")
    assert [m["message"] for m in prompts if m["message"].startswith("/")] == ["/skynet-service-tier fast"]
    first = next(m for m in prompts if not m["message"].startswith("/"))
    assert first["message"] == (
        f'hi\n\n[Attached image "shot.png" is saved at: {image}]\n\n[Attached file "notes.txt" is saved at: {notes}]'
    )
    assert first["images"] == [{"type": "image", "data": "cG5n", "mimeType": "image/png"}]
    assert "pi.registerCommand(SERVICE_TIER_COMMAND" in pi.EXTENSION_SOURCE
    assert f'"{pi.SERVICE_TIER_COMMAND}"' in pi.EXTENSION_SOURCE


@pytest.mark.parametrize(
    ("extra", "forks"),
    [({"fork": True}, []), ({"rollback_turns": 1}, ["u2"]), ({"rollback_turns": 2}, ["u1"])],
)
async def test_fork_and_rollback(tmp_path: Path, fake_pi: Path, extra: dict[str, Any], forks: list[str]) -> None:
    """A short-lived ``pi --fork`` copies the session; rollback forks before the Nth newest user message.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        extra: The fork or rollback turn options.
        forks: The expected entry ids of the ``fork`` commands.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "text", resume_id="/sessions/old.jsonl", **extra))
    finally:
        await session.close()
    starts = [m["argv"] for m in _log(tmp_path) if "argv" in m]
    assert starts[0] == ["--mode", "rpc", "--fork", "/sessions/old.jsonl", "--offline", "--no-extensions", "--no-tools"]
    branch = "/sessions/branch.jsonl" if forks else "/sessions/copy.jsonl"
    assert starts[1][starts[1].index("--session") + 1] == branch
    assert [m["entryId"] for m in _commands(tmp_path, "fork")] == forks
    assert events[-1] == TurnCompleted(branch)


async def test_rollback_past_history_is_an_error(tmp_path: Path, fake_pi: Path) -> None:
    """Rolling back more turns than the session has, or with no session, ends the turn with an error.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "text", resume_id="/sessions/old.jsonl", rollback_turns=3))
        fresh = await _run(session, _config(tmp_path, "text", rollback_turns=1))
    finally:
        await session.close()
    assert [(e.stop_reason, e.resume_failed, e.resume_id) for e in events] == [("error", True, None)]
    assert [e.stop_reason for e in fresh] == ["error"]
    assert not _commands(tmp_path, "prompt")


def test_capabilities() -> None:
    """Pi declares the T3 features it ports, and no plan mode."""
    assert pi.PROVIDER.capabilities == frozenset(
        {"attachments", "effort", "fast_mode", "fork", "interrupt", "rollback", "steer", "user_input"}
    )
    assert pi.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


async def test_interrupt(tmp_path: Path, fake_pi: Path) -> None:
    """``interrupt`` clears the queue, then aborts, and the turn ends interrupted.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "interrupt"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                await session.interrupt()
    finally:
        await session.close()
    assert events == [TextDelta("working"), TurnCompleted("/sessions/new.jsonl", "interrupted")]
    assert [m["type"] for m in _log(tmp_path)[1:]] == ["get_state", "prompt", "clear_queue", "abort", "get_state"]


async def test_model_error_ends_turn_with_error(tmp_path: Path, fake_pi: Path) -> None:
    """An assistant message that stops with an error ends the turn with its message.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "error"))
    finally:
        await session.close()
    assert events == [TurnCompleted("/sessions/new.jsonl", "error", "rate limited")]


async def test_rejected_prompt_ends_turn_with_error(tmp_path: Path, fake_pi: Path) -> None:
    """A prompt Pi rejects before the agent starts is a turn error.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "no_key"))
    finally:
        await session.close()
    assert [(e.stop_reason, e.error) for e in events] == [("error", "No API key found for anthropic")]


async def test_crash_ends_turn_with_error(tmp_path: Path, fake_pi: Path) -> None:
    """A CLI that dies mid-turn ends the turn with an error and its stderr.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "crash"))
    finally:
        await session.close()
    assert events[-1].stop_reason == "error"
    assert "sign-in expired" in (events[-1].error or "")


async def test_missing_binary_ends_turn_with_error(tmp_path: Path) -> None:
    """A missing binary is a turn error, not an exception.

    Args:
        tmp_path: The test's temporary folder.
    """
    session = pi.PiChatSession(str(tmp_path / "nope"))
    events = await _run(session, _config(tmp_path, "text"))
    await session.close()
    assert [event.stop_reason for event in events] == ["error"]


async def test_close_kills_process_group(tmp_path: Path, fake_pi: Path) -> None:
    """``close`` stops Pi and its children, and is safe twice.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    async for event in session.run_turn(_config(tmp_path, "hang"), "hi"):
        if event == TextDelta("started"):
            break
    child = next(m["child"] for m in _log(tmp_path) if "child" in m)
    await session.close()
    await session.close()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        pytest.fail("the child process outlived close()")


async def test_resume_id_and_model(tmp_path: Path, fake_pi: Path) -> None:
    """A resume id opens the old session file; a ``provider/model`` id selects the model.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(
            session, _config(tmp_path, "text", resume_id="/sessions/old.jsonl", model="anthropic/claude-x")
        )
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("/sessions/old.jsonl")
    argv = _log(tmp_path)[0]["argv"]
    assert argv[argv.index("--session") + 1] == "/sessions/old.jsonl"
    assert _commands(tmp_path, "set_model")[0] | {"id": None} == {
        "type": "set_model",
        "provider": "anthropic",
        "modelId": "claude-x",
        "id": None,
    }


async def test_extension_errors_become_error_notices(tmp_path: Path, fake_pi: Path) -> None:
    """An ``extension_error`` in the turn is an error notice, as in T3.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "extension_error"))
    finally:
        await session.close()
    assert [e for e in events if isinstance(e, Notice)] == [
        Notice("error", "lint failed during tool_call.\n\nbad config")
    ]


def test_extension_error_without_path_names_pi_extension() -> None:
    """A missing extension path falls back to T3's ``Pi extension`` name."""
    assert pi.extension_error_notice({"error": ""}) == Notice("error", "Pi extension failed.")


async def test_list_models(fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``get_available_models`` rows become ``provider/id`` models after Pi's default, without duplicates.

    Args:
        fake_pi: The fake ``pi`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``pi._env`` so that the fake writes its log in ``tmp_path``.
    """
    monkeypatch.setattr(pi, "_env", lambda: {"FAKE_PI_LOG": str(tmp_path / "log.jsonl")})
    models = await pi.PiChatSession(str(fake_pi)).list_models()
    assert [(model.id, model.label) for model in models] == [
        ("default", "Pi default"),
        ("anthropic/claude-x", "Claude X"),
        ("openai/gpt-y", "openai/gpt-y"),
    ]
    assert _log(tmp_path)[0]["argv"] == ["--mode", "rpc", "--no-session", "--offline"]
    assert pi.PROVIDER.provider_id == "pi"


async def test_stream_items_restart_and_end_replace_their_text(tmp_path: Path, fake_pi: Path) -> None:
    """A restarted block drops its earlier text, and ``*_end`` replaces it, as T3's Pi stream items do.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "stream"))
    finally:
        await session.close()
    assert events == [
        ReasoningDelta("plan"),
        ReasoningDelta("."),
        TextDelta("  Hel"),
        TextDelta("Hi", replaces="  Hel"),
        TextDelta(" there"),
        TextDelta("!"),
        TextDelta("x"),
        TextDelta("", replaces="x"),
        TextDelta("next"),
        TurnCompleted("/sessions/new.jsonl"),
    ]


async def test_unsolicited_agent_start_stops_pi(tmp_path: Path, fake_pi: Path) -> None:
    """Agent work outside a turn stops Pi, so no tool runs unseen (T3 ``unsolicitedActivityDetected``).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _config(tmp_path, "unsolicited"))
        assert session._proc is not None
        assert await asyncio.wait_for(session._proc.wait(), 5) != 0
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert (events[-1].stop_reason, events[-1].error) == ("end_turn", None)


async def test_expired_dialog_gets_no_late_answer(tmp_path: Path, fake_pi: Path) -> None:
    """A dialog past its ``timeout`` is cancelled and takes no late answer, as T3 expires it.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        async for event in session.run_turn(_config(tmp_path, "expiry"), "hi"):
            if isinstance(event, UserInputRequested):
                await session.respond_input("x1", {"x1": ["a"]})
            elif isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert _commands(tmp_path, "extension_ui_response") == [
        {"type": "extension_ui_response", "id": "x1", "cancelled": True},
        {"type": "extension_ui_response", "id": "c1", "confirmed": True},
    ]


def test_dialog_deadline() -> None:
    """Pi treats a zero or missing timeout as none, and a negative one as already expired."""
    assert pi.dialog_deadline({}, 100.0) is None
    assert pi.dialog_deadline({"timeout": 0}, 100.0) is None
    assert pi.dialog_deadline({"timeout": -5}, 100.0) == 100.0
    assert pi.dialog_deadline({"timeout": 1500}, 100.0) == 101.5


async def test_rpiv_question_and_custom_answer(tmp_path: Path, fake_pi: Path) -> None:
    """The rpiv select becomes its tool's question; a typed answer picks "Type something." and fills the follow-up.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    asked = []
    try:
        async for event in session.run_turn(_config(tmp_path, "rpiv"), "hi"):
            if isinstance(event, UserInputRequested):
                asked.append(event)
                await session.respond_input(event.request_id, {event.request_id: ["Green"]})
    finally:
        await session.close()
    body = "Color?\n\n--- 2. Blue preview ---\nBLUE"
    assert asked == [
        UserInputRequested(
            "s1", (InputQuestion("s1", body, "Pick", (InputOption("Red", "warm"), InputOption("Blue", "cool"))),)
        )
    ]
    assert _commands(tmp_path, "extension_ui_response") == [
        {"type": "extension_ui_response", "id": "s1", "value": "Type something."},
        {"type": "extension_ui_response", "id": "i1", "value": "Green"},
    ]


def test_rpiv_option_answers_with_its_line() -> None:
    """An rpiv option answers with its original line; a select that does not match its tool is plain."""
    args = {"q": {"questions": [{"question": "Go?", "options": [{"label": "Yes", "description": "do it"}]}]}}
    event = {"options": ["1. Yes \u2014 do it", "Type something."]}
    found = pi.rpiv_question("s1", "Go?", event, args)
    assert found is not None
    asked, values, route = found
    assert asked == InputQuestion("s1", "Go?", "", (InputOption("Yes", "do it"),))
    assert values == {"Yes": "1. Yes \u2014 do it"}
    assert route == pi.CustomAnswerRoute(("1. Yes \u2014 do it",), "Type something.", "Go?\n\n1. Yes \u2014 do it\n\n")
    assert pi.rpiv_question("s1", "Stop?", event, args) is None


async def test_a_failed_probe_holds_the_settle_for_an_open_steer() -> None:
    """A get_state probe that fails while a steer is open holds the settle; the steer's answer decides."""
    session = pi.PiChatSession("pi")
    session._in_turn = True
    session._settled_once = True
    session._open_steers.add("B")

    async def fail(command: dict[str, Any], wait: float = 0, steer: bool = False) -> Any:
        """Fail the probe.

        Args:
            command: Unused.
            wait: Unused.
            steer: Unused.

        Raises:
            PiRpcError: Always.
        """
        raise pi.PiRpcError("get_state timed out")

    session._request = fail  # type: ignore[method-assign]
    await session._probe_settle()
    assert session._in_turn
    assert session._settle_held
    assert session._events.empty()


async def test_a_stop_during_the_fork_sends_no_prompt(tmp_path: Path, fake_pi: Path) -> None:
    """A Stop while the turn forks the session ends the turn with no prompt, so no tool runs after it.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    forking = asyncio.Event()

    async def slow_branch(config: SessionConfig) -> None:
        """Wait in the fork step until the Stop comes.

        Args:
            config: Unused.
        """
        forking.set()
        await asyncio.sleep(0.2)

    session._branch = slow_branch  # type: ignore[method-assign]

    async def stop() -> None:
        """Stop the turn while it forks."""
        await forking.wait()
        await session.interrupt()

    stopper = asyncio.create_task(stop())
    try:
        events = await asyncio.wait_for(
            _run(session, _config(tmp_path, "text", resume_id="/s/old.jsonl", fork=True)), 10
        )
    finally:
        await stopper
        await session.close()
    assert events == [TurnCompleted("/s/old.jsonl", "interrupted")]
    assert _commands(tmp_path, "prompt") == []


# Pi starts in the chat folder, so a relative PI_BINARY must resolve against the test's folder first.
_REAL_PI = str(Path(os.environ["PI_BINARY"]).resolve()) if os.environ.get("PI_BINARY") else None


class _ScriptedModel(BaseHTTPRequestHandler):
    """Answer each OpenAI chat-completions request with one streamed ``done`` reply.

    The real Pi talks to this server instead of a model provider, so the test calls no model.
    """

    requests: list[dict[str, Any]] = []

    def do_POST(self) -> None:
        """Record the request and stream a fixed reply."""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
        chunks = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "done"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            base = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "scripted"}
            self.wfile.write(f"data: {json.dumps(base | chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test output quiet.

        Args:
            format: Unused.
            *args: Unused.
        """


@pytest.mark.skipif(not _REAL_PI, reason="needs the pinned pi binary (set PI_BINARY)")
async def test_real_pi_runs_a_turn_with_the_users_pi_config(tmp_path: Path) -> None:
    """The real Pi reads the model setup and the sign-in from ``~/.pi`` and runs one turn through the provider.

    A scratch HOME stands in for the user's home, and a local scripted server stands in for
    the model, so the test reads no real ``~/.pi`` and calls no model.

    Args:
        tmp_path: The test's temporary folder.
    """
    _ScriptedModel.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = None
    try:
        session = pi.PiChatSession(_REAL_PI)
        home = tmp_path / "home"
        agent_dir = home / ".pi" / "agent"
        agent_dir.mkdir(parents=True)
        provider = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions",
            "models": [{"id": "scripted"}],
        }
        (agent_dir / "models.json").write_text(json.dumps({"providers": {"scripted": provider}}))
        # The key sits where Pi's /login stores the user's sign-in, not in models.json.
        (agent_dir / "auth.json").write_text(json.dumps({"scripted": {"type": "api_key", "key": "sk-from-auth-json"}}))
        work = tmp_path / "work"
        work.mkdir()
        config = SessionConfig(
            model="scripted/scripted",
            cwd=work,
            mode=ChatMode.SUPERVISED,
            mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123"),
            env={"HOME": str(home), "PI_OFFLINE": "1"},
        )
        events = await asyncio.wait_for(_run(session, config), 60)
    finally:
        if session is not None:
            await session.close()
        server.shutdown()
        server.server_close()
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "done"
    assert isinstance(events[-1], TurnCompleted)
    assert (events[-1].stop_reason, events[-1].error) == ("end_turn", None)
    assert [r["path"] for r in _ScriptedModel.requests] == ["/v1/chat/completions"]
    assert _ScriptedModel.requests[0]["body"]["model"] == "scripted"
    assert _ScriptedModel.requests[0]["auth"] == "Bearer sk-from-auth-json"
