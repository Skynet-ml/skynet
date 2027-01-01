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
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from core.local.chat_providers import pi
from core.local.chat_providers.base import (
    PROVIDER_CAPABILITIES,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    FileChange,
    InputOption,
    InputQuestion,
    McpEndpoint,
    Notice,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SignedOutModels,
    TextDelta,
    ToolFinished,
    ToolOutputDelta,
    ToolsListed,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
)

# The fake replays pi 1.10.0's RPC lines (dist/modes/rpc/rpc-mode.js): `{type, id}` commands,
# `{type: "response", id, command, success}` answers, agent events and extension_ui_request dialogs.
_FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, threading, time

    log = open(os.environ["FAKE_PI_LOG"], "a")
    scenario = os.environ.get("FAKE_PI_SCENARIO", "text")
    argv = sys.argv[1:]
    # A subagent's Pi is launched with --exclude-tools, and plays its own scenario.
    if "--exclude-tools" in argv:
        scenario = os.environ.get("FAKE_PI_CHILD_SCENARIO", "text")
    extension = argv[argv.index("--extension") + 1] if "--extension" in argv else None
    prompt_file = argv[argv.index("--append-system-prompt") + 1] if "--append-system-prompt" in argv else None
    log.write(json.dumps({
        "pid": os.getpid(),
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
    opened = False
    writing = threading.Lock()
    ENTRIES = [
        {"id": "u1", "parentId": None, "type": "message", "message": {"role": "user"}},
        {"id": "a1", "parentId": "u1", "type": "message", "message": {"role": "assistant"}},
        {"id": "u2", "parentId": "a1", "type": "message", "message": {"role": "user"}},
        {"id": "a2", "parentId": "u2", "type": "message", "message": {"role": "assistant"}},
    ]

    def send(message):
        with writing:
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

    def runs(state):
        steps = [{"id": "run_1:0", "kind": "step", "agent": "scout", "state": state}]
        snapshot = {"kind": "pi-subagents.async-status-snapshot", "version": 1, "generatedAt": 1, "runs": [
            {"id": "run_1", "kind": "run", "label": "scout", "state": state, "children": steps}]}
        send({"type": "extension_ui_request", "id": "w1", "method": "setWidget", "widgetKey": "subagent-async",
              "widgetLines": ["PI_SUBAGENT_ASYNC_JSON:" + json.dumps(snapshot)]})

    def later():
        # What Pi does after the reply, one word at a time from the test.
        global running
        trigger = os.environ["FAKE_PI_LOG"] + ".next"
        while True:
            while not os.path.exists(trigger):
                time.sleep(0.02)
            word = open(trigger).read()
            os.remove(trigger)
            if word == "die":
                os._exit(1)
            elif word == "ask":
                send({"type": "extension_ui_request", "id": "k1", "method": "confirm", "title": "Allow bash?",
                      "message": "{}"})
            elif word in ("turn", "start"):
                running = word == "start"
                send({"type": "agent_start"})
                send({"type": "message_start", "message": {"role": "assistant"}})
                delta("text_delta", "by itself")
                if word == "turn":
                    end()
            elif word == "finish":
                delta("text_delta", " and more")
                running = False
                end()
            elif scenario == "asyncrun":
                runs("complete" if word == "0" else "failed")
            else:
                tool("end", "o1", "bash", isError=word != "0", result={
                    "content": [{"type": "text", "text": "done"}], "details": {"exitCode": int(word)}})

    def run_scenario():
        global running, opened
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
            send({"type": "extension_ui_request", "id": "t1", "method": "setStatus", "statusKey": "skynet-tools",
                  "statusText": '["read", "mcp__docs__search"]'})
            send({"type": "extension_ui_request", "id": "t2", "method": "setStatus", "statusKey": "other",
                  "statusText": "busy"})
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
        elif scenario == "context":
            send({"type": "extension_ui_request", "id": "c1", "method": "setStatus", "statusKey": "skynet-context",
                  "statusText": os.environ["FAKE_PI_CONTEXT"]})
            for total in (5000, 10):
                send({"type": "message_update", "message": {"role": "assistant"},
                      "assistantMessageEvent": {"type": "start"}, "usage": {"totalTokens": total}})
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
        elif scenario == "answer":
            delta("thinking_delta", "hmm")
            tool("start", "c1", "bash", args={"command": "ls"})
            tool("end", "c1", "bash", result={"content": [{"type": "text", "text": "a.txt"}]})
            delta("text_delta", "found ", 1)
            delta("text_delta", "it", 1)
            end()
        elif scenario == "delegate":
            calls = json.loads(os.environ.get("FAKE_PI_SUBAGENTS", '[{"task": "look"}]'))
            for index, args in enumerate(calls):
                call_id = "s%d" % index
                tool("start", call_id, "skynet_subagent", args=args)
                send({"type": "extension_ui_request", "id": "sd%d" % index, "method": "input",
                      "title": "skynet-subagent:" + call_id, "placeholder": ""})
                answer = read()
                while answer["type"] != "extension_ui_response":
                    handle(answer)
                    answer = read()
                result = json.loads(answer["value"]) if "value" in answer else {"report": "", "isError": True}
                tool("end", call_id, "skynet_subagent", result={"content": [{"type": "text", "text": result["report"]}]},
                     isError=result["isError"])
            end()
        elif scenario == "opentool" and not opened:
            opened = True
            tool("start", "o1", "bash", args={"command": "npm run dev"})
            end()
            threading.Thread(target=later, daemon=True).start()
        elif scenario in ("asyncrun", "asyncearly") and not opened:
            opened = True
            tool("start", "o1", "subagent", args={"agent": "scout", "task": "look", "async": True})
            runs("running" if scenario == "asyncrun" else "complete")
            tool("end", "o1", "subagent", isError=False, result={
                "content": [{"type": "text", "text": "started run_1"}], "details": {"asyncId": "run_1"}})
            end()
            threading.Thread(target=later, daemon=True).start()
        elif opened:
            delta("text_delta", "again")
            end()
        elif scenario == "error":
            end("error", os.environ.get("FAKE_PI_ERROR", "rate limited"))
        elif scenario == "retry_limit":
            send({"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "delayMs": 1500,
                  "errorMessage": os.environ["FAKE_PI_ERROR"]})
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
            if message["message"].startswith("/skynet-subagents"):
                ok(message, {"disposition": os.environ.get("FAKE_PI_OFFER_DISPOSITION", "handled")})
                return
            if message["message"].startswith(("/skynet-service-tier", "/skynet-mcp")):
                ok(message, {"disposition": "handled"})
                return
            if running:
                ok(message)
                return
            if message["message"].startswith("/ext"):
                ok(message, {"disposition": "handled"})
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
        elif kind == "compact" and scenario == "nocompact":
            send({"type": "response", "id": message["id"], "command": "compact", "success": False,
                  "error": "Nothing to compact"})
        elif kind == "compact":
            ok(message, {"summary": "s"})
        elif kind == "set_thinking_level":
            ok(message)
        elif kind == "abort":
            end("aborted")
            ok(message)
        elif kind == "clear_queue":
            ok(message, {"steering": [], "followUp": []})
        elif kind == "set_model":
            ok(message, {"provider": message["provider"], "id": message["modelId"]})
        elif kind == "get_commands":
            names = ["skynet-service-tier", "skynet-subagents", "skynet-mcp"]
            default = [{"name": name, "source": "extension"} for name in names]
            ok(message, {"commands": json.loads(os.environ.get("FAKE_PI_COMMANDS", json.dumps(default)))})
        elif kind == "get_available_models" and os.environ.get("FAKE_PI_NO_MODELS"):
            ok(message, {"models": []})
        elif kind == "get_available_models":
            ok(message, {"models": [
                {"provider": "anthropic", "id": "claude-x", "name": "Claude X", "reasoning": True,
                 "thinkingLevelMap": {"minimal": None, "xhigh": "xhigh"}},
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


def _raw_log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read everything the fake received.

    Args:
        tmp_path: The test's folder.

    Returns:
        The logged lines.
    """
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]


def _is_offer(message: dict[str, Any]) -> bool:
    """Return whether a command is part of the subagent tool's offer before each turn.

    Args:
        message: A logged line.

    Returns:
        Whether it is ``get_commands``, ``get_available_models`` or the ``/skynet-subagents`` command.
    """
    if message.get("type") in {"get_commands", "get_available_models"}:
        return True
    return message.get("type") == "prompt" and message["message"].startswith(f"/{pi.SUBAGENT_COMMAND} ")


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read what the fake received, without the subagent offer that the subagent tests check.

    Args:
        tmp_path: The test's folder.

    Returns:
        The logged lines.
    """
    return [message for message in _raw_log(tmp_path) if not _is_offer(message)]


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
        "if (toolName === SUBAGENT_TOOL && isOwnTool(toolName)) return;",
        "pi.registerCommand(SUBAGENT_COMMAND, {",
        "ctx.ui.input(SUBAGENT_DIALOG + toolCallId",
        f'const SUBAGENT_TOOL = "{pi.SUBAGENT_TOOL}";',
        f'const SUBAGENT_COMMAND = "{pi.SUBAGENT_COMMAND}";',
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
                assert await session.respond_input("s1", {"s1": ["Empty value"]})
            elif isinstance(event, UserInputRequested):
                assert not await session.respond_input("unknown", {})
                await session.respond_input(event.request_id, {})
    finally:
        await session.close()
    assert events == [
        ToolsListed(("read", "mcp__docs__search")),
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
        UsageUpdated(20, 1000, 16, 5, 4, cache_write_tokens=1),
        ToolStarted("b1", "bash", "bash", {"command": "make"}, "command"),
        ToolOutputDelta("b1", "one"),
        ToolOutputDelta("b1", "\ntwo"),
        ToolFinished("b1", "one\ntwo", True, (), 2),
        ToolStarted("e1", "edit", "edit", {"path": "@a.py"}, "file_change", "x1"),
        ToolFinished("e1", "", False, (FileChange("a.py", "modify", "--- a.py\n+++ a.py\n@@"),)),
        ToolStarted("s1", "subagent", "subagent", {"tasks": []}, "other"),
        ToolStarted(
            "s1:subagent:0", "scout", "scout", {"task": "look", "model": "m"}, "subagent", "s1", stoppable=False
        ),
        ToolStarted(
            "s1:subagent:7", "fixer", "fixer", {"task": "fix", "model": None}, "subagent", "s1", stoppable=False
        ),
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

    async def fake_request(command: dict[str, Any], wait: float | None = 0, steer: bool = False) -> Any:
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

    async def fake_request(command: dict[str, Any], wait: float | None = 0, steer: bool = False) -> Any:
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
        {
            "attachments",
            "background_work",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "rollback",
            "steer",
            "stop_subagent",
            "user_input",
        }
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


@pytest.mark.parametrize(
    ("error", "minutes"),
    [
        ("You have hit your ChatGPT usage limit (plus plan). Try again in ~90 min.", 90),
        ("Monthly usage limit reached", None),
        ('{"type": "GoUsageLimitError", "message": "x"}', None),
        ("429 insufficient_quota", None),
    ],
)
@pytest.mark.parametrize(("model", "window"), [("default", None), ("openai/gpt-5.5", "openai")])
async def test_a_used_up_plan_is_a_usage_limit(
    tmp_path: Path, fake_pi: Path, error: str, minutes: int | None, model: str, window: str | None
) -> None:
    """The limit comes before the end of the turn, with a reset time only when Pi gives one.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        error: The error of the turn.
        minutes: The minutes until the reset.
        model: The model of the turn.
        window: The model provider that the limit stops, or ``None`` for the whole account.
    """
    config = _config(tmp_path, "error")
    session = pi.PiChatSession(str(fake_pi))
    try:
        limit, end = await _run(session, replace(config, model=model, env={**config.env, "FAKE_PI_ERROR": error}))
    finally:
        await session.close()
    assert isinstance(limit, UsageLimitReached)
    expected = None if minutes is None else pytest.approx(time.time() + 60 * minutes, abs=60)
    assert (limit.resets_at, limit.window) == (expected, window)
    assert end == TurnCompleted("/sessions/new.jsonl", "error", error)


async def test_a_retried_plan_limit_ends_the_turn(tmp_path: Path, fake_pi: Path) -> None:
    """Pi does not wait for the plan: the retry stops, and the turn ends with Pi's own text.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    error = "You have hit your ChatGPT usage limit (plus plan). Try again in ~90 min."
    config = _config(tmp_path, "retry_limit")
    session = pi.PiChatSession(str(fake_pi))
    try:
        limit, end = await _run(session, replace(config, env={**config.env, "FAKE_PI_ERROR": error}))
    finally:
        await session.close()
    assert isinstance(limit, UsageLimitReached)
    assert end == TurnCompleted("/sessions/new.jsonl", "error", error)
    assert "abort" in [message.get("type") for message in _log(tmp_path)]


@pytest.mark.parametrize(
    "error",
    [
        "429 Too many requests",
        "rate_limit_exceeded",
        "overloaded_error",
        "You have hit your ChatGPT usage limit.",
        "check your billing details",
        '{"code": 13080}',
    ],
)
def test_a_short_limit_or_another_error_is_no_usage_limit(error: str) -> None:
    """These pass after a short time, or do not tell that the plan is used up."""
    assert pi._usage_limit(error, "openai/gpt-5.5") is None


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
    assert [model.efforts for model in models[1:]] == [("low", "medium", "high", "xhigh"), ()]
    assert all(ChatMode.AUTO not in model.modes for model in models)
    assert _log(tmp_path)[0]["argv"] == ["--mode", "rpc", "--no-session", "--offline"]
    assert pi.PROVIDER.provider_id == "pi"


@pytest.mark.parametrize(("empty", "signed_out"), [(True, True), (False, False)])
async def test_list_models_says_when_nobody_is_signed_in(
    empty: bool, signed_out: bool, fake_pi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pi lists only models it can use, so no model means no sign-in. A Pi that fails says nothing.

    Args:
        empty: Whether the fake lists no model.
        signed_out: Whether the models say that nobody is signed in.
        fake_pi: The fake ``pi`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``pi._env``.
    """
    env = {"FAKE_PI_LOG": str(tmp_path / "log.jsonl")} | ({"FAKE_PI_NO_MODELS": "1"} if empty else {})
    monkeypatch.setattr(pi, "_env", lambda: env)
    assert isinstance(await pi.PiChatSession(str(fake_pi)).list_models(), SignedOutModels) is signed_out
    assert not isinstance(await pi.PiChatSession(str(tmp_path / "none")).list_models(), SignedOutModels)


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

    async def fail(command: dict[str, Any], wait: float | None = 0, steer: bool = False) -> Any:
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


def _delegate(tmp_path: Path, child: str, calls: list[dict[str, Any]], **extra: Any) -> SessionConfig:
    """Build a config where the parent's Pi calls ``skynet_subagent`` and each subagent plays a scenario.

    Args:
        tmp_path: The test's folder.
        child: The subagents' scenario.
        calls: The arguments of each ``skynet_subagent`` call.
        **extra: Other ``SessionConfig`` fields.

    Returns:
        The config.
    """
    config = _config(tmp_path, "delegate", **extra)
    env = {**config.env, "FAKE_PI_CHILD_SCENARIO": child, "FAKE_PI_SUBAGENTS": json.dumps(calls)}
    return replace(config, env=env)


def _starts(tmp_path: Path) -> list[dict[str, Any]]:
    """Return the launch line of each Pi process, the parent's first.

    Args:
        tmp_path: The test's folder.

    Returns:
        The launch lines.
    """
    return [m for m in _raw_log(tmp_path) if "argv" in m]


def _offered_catalog() -> pi.SubagentCatalog:
    """Build the catalogue that the fake's model list gives with the default model.

    Returns:
        The catalogue, through the shared remote code.
    """
    rows = [
        {
            "provider": "anthropic",
            "id": "claude-x",
            "name": "Claude X",
            "reasoning": True,
            "thinkingLevelMap": {"minimal": None, "xhigh": "xhigh"},
        },
        {"provider": "openai", "id": "gpt-y"},
    ]
    return pi.build_catalog(pi.catalog_models(rows), "default", None)


@pytest.mark.parametrize("mode", list(ChatMode))
async def test_subagent_inherits_the_parent_mode_and_gate(tmp_path: Path, fake_pi: Path, mode: ChatMode) -> None:
    """A subagent's Pi gets the parent's mode, MCP gate and extension, with no session and no subagent tools.

    Its MCP URL is the parent's under the subagent's path, so the turn's tool server knows which subagent calls.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        mode: The parent chat's mode.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _delegate(tmp_path, "answer", [{"task": "look"}], mode=mode))
    finally:
        await session.close()
    parent, child = _starts(tmp_path)
    # Each Pi writes the same extension into its own temporary folder.
    own = {pi.EXTENSION_PATH_ENV: None, pi.URL_ENV: None}
    assert {**child["env"], **own} == {**parent["env"], **own}
    assert child["env"][pi.URL_ENV] == "http://127.0.0.1:9/mcp/subagent/s0"
    assert child["env"][pi.MODE_ENV] == parent["env"][pi.MODE_ENV]
    assert child["extension"] == parent["extension"] == pi.EXTENSION_SOURCE
    argv = child["argv"]
    assert argv[argv.index("--exclude-tools") + 1] == "subagent,skynet_subagent"
    assert "--no-session" in argv
    assert "--session" not in argv
    assert "--exclude-tools" not in parent["argv"]
    finished = [e for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert [(e.output, e.is_error) for e in finished] == [("found it", False)]


async def test_subagent_gets_the_subagent_prompt_not_the_parents(tmp_path: Path, fake_pi: Path) -> None:
    """A subagent's Pi gets the subagent instructions, which name no parent-only tool, as a remote subagent does.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _delegate(
        tmp_path, "answer", [{"task": "look"}], system_prompt="Call use_folder.", subagent_prompt="Report back."
    )
    session = pi.PiChatSession(str(fake_pi))
    try:
        await _run(session, config)
    finally:
        await session.close()
    parent, child = _starts(tmp_path)
    assert parent["system_prompt"] == "Call use_folder."
    assert child["system_prompt"] == "Report back."


async def test_subagent_rows_nest_under_the_tool_call(tmp_path: Path, fake_pi: Path) -> None:
    """A subagent's tools, text and thinking show inside the ``skynet_subagent`` row, with ids that cannot clash.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _delegate(tmp_path, "answer", [{"task": "look"}]))
    finally:
        await session.close()
    started = [e for e in events if isinstance(e, ToolStarted)]
    assert [(e.call_id, e.kind, e.parent_call_id) for e in started] == [
        ("s0", "subagent", None),
        ("s0/c1", "command", "s0"),
    ]
    assert any(isinstance(e, ToolFinished) and e.call_id == "s0/c1" for e in events)
    nested = [e.text for e in events if isinstance(e, TextDelta) and e.parent_call_id == "s0"]
    assert "".join(nested) == "found it"
    assert [e.text for e in events if isinstance(e, ReasoningDelta) and e.parent_call_id == "s0"] == ["hmm"]


async def test_subagent_approval_goes_through_the_parent(tmp_path: Path, fake_pi: Path) -> None:
    """A subagent's tool call asks through its gate; the parent shows the ask and routes the answer back.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _delegate(tmp_path, "approval", [{"task": "rm"}]), ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    asks = [e.request_id for e in events if isinstance(e, ApprovalRequested)]
    assert asks == ["s0/d1", "s0/d2"]
    answers = [m for m in _raw_log(tmp_path) if m.get("type") == "extension_ui_response" and m["id"] in ("d1", "d2")]
    assert [(m["id"], m.get("confirmed")) for m in answers] == [("d1", True), ("d2", True)]


async def test_subagent_session_approval_is_shared(tmp_path: Path, fake_pi: Path) -> None:
    """An approval for the session in a subagent also covers the parent and the other subagents.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(
            session,
            _delegate(tmp_path, "approval", [{"task": "a"}, {"task": "b"}]),
            ApprovalDecision.ACCEPT_FOR_SESSION,
        )
    finally:
        await session.close()
    assert [e.request_id for e in events if isinstance(e, ApprovalRequested)] == ["s0/d1"]


async def test_subagent_refuses_a_pick_outside_the_catalogue(tmp_path: Path, fake_pi: Path) -> None:
    """A model or effort outside this Mac's catalogue is refused with remote's words, and no Pi starts.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    calls = [
        {"task": "a", "model": "nope/model-z"},
        {"task": "b", "model": "openai/gpt-y", "effort": "high"},
        {"task": "c", "model": "anthropic/claude-x", "effort": "minimal"},
        {"task": ""},
    ]
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _delegate(tmp_path, "answer", calls))
    finally:
        await session.close()
    assert len(_starts(tmp_path)) == 1
    catalog = _offered_catalog()
    expected = []
    for call in calls[:3]:
        with pytest.raises(pi.SubagentPickError) as refused:
            pi.resolve_pick(catalog, call.get("model"), call.get("effort"))
        expected.append((str(refused.value), True))
    expected.append(("Give the subagent its task.", True))
    finished = [(e.output, e.is_error) for e in events if isinstance(e, ToolFinished)]
    assert finished == expected
    assert "is not in this chat's model catalogue" in finished[0][0]


async def test_subagent_runs_the_picked_model_and_effort(tmp_path: Path, fake_pi: Path) -> None:
    """A pick from the catalogue starts the subagent on that model and effort.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        await _run(
            session, _delegate(tmp_path, "answer", [{"task": "a", "model": "anthropic/claude-x", "effort": "xhigh"}])
        )
    finally:
        await session.close()
    assert [(m["provider"], m["modelId"]) for m in _commands(tmp_path, "set_model")] == [("anthropic", "claude-x")]
    assert [m["level"] for m in _commands(tmp_path, "set_thinking_level")] == ["xhigh"]


async def test_subagent_offer_matches_the_remote_schema(tmp_path: Path, fake_pi: Path) -> None:
    """The tool's schema is the remote chat's schema for this Mac's models; subagents get no offer.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        await _run(session, _delegate(tmp_path, "answer", [{"task": "a"}]))
    finally:
        await session.close()
    offers = [m["message"] for m in _raw_log(tmp_path) if _is_offer(m) and m["type"] == "prompt"]
    assert len(offers) == 1
    offer = json.loads(offers[0].removeprefix(f"/{pi.SUBAGENT_COMMAND} "))
    catalog = _offered_catalog()
    assert offer["parameters"]["properties"] == pi.tool_parameters(catalog)
    assert offer["parameters"]["required"] == ["task"]
    assert catalog.efforts == {
        "anthropic/claude-x": ("low", "medium", "high", "xhigh"),
        "openai/gpt-y": (),
        "default": (),
    }


async def test_a_turn_has_no_subagent_limit(tmp_path: Path, fake_pi: Path) -> None:
    """A turn runs every subagent the model asks for, as in the remote chat (SKY-1348).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    calls = [{"task": f"t{index}"} for index in range(12)]
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, _delegate(tmp_path, "answer", calls))
    finally:
        await session.close()
    assert len(_starts(tmp_path)) == 1 + 12
    assert not [e for e in events if isinstance(e, ToolFinished) and e.is_error]


def _wait_dead(pid: int) -> None:
    """Fail unless a process ends within five seconds.

    Args:
        pid: The process.
    """
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail(f"process {pid} outlived its parent turn")


@pytest.mark.parametrize("stop", ["interrupt", "close"])
async def test_stopping_the_parent_kills_the_subagents(tmp_path: Path, fake_pi: Path, stop: str) -> None:
    """A Stop or a close of the parent leaves no subagent Pi and no process it started.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        stop: How the parent stops.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        async for event in session.run_turn(_delegate(tmp_path, "hang", [{"task": "a"}]), "hi"):
            events.append(event)
            if event == TextDelta("started", parent_call_id="s0"):
                if stop == "close":
                    break
                await session.interrupt()
    finally:
        await session.close()
    child_pid = _starts(tmp_path)[1]["pid"]
    grandchild = next(m["child"] for m in _raw_log(tmp_path) if "child" in m)
    _wait_dead(child_pid)
    _wait_dead(grandchild)
    if stop == "interrupt":
        assert events[-1] == TurnCompleted("/sessions/new.jsonl", "interrupted")


async def test_stopping_one_subagent_lets_the_parent_go_on(tmp_path: Path, fake_pi: Path) -> None:
    """A Stop of one subagent gives the parent a stopped report, and the parent starts its next subagent.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    outcomes = []
    try:
        config = _delegate(tmp_path, "interrupt", [{"task": "a"}, {"task": "b"}])
        async for event in session.run_turn(config, "hi"):
            events.append(event)
            if isinstance(event, TextDelta) and event.parent_call_id is not None:
                outcomes.append(await session.stop_subagent(event.parent_call_id))
    finally:
        await session.close()
    assert outcomes == ["cancelled", "cancelled"]
    finished = [(e.call_id, e.output, e.is_error) for e in events if isinstance(e, ToolFinished)]
    assert finished == [("s0", pi.STOPPED_REPORT, False), ("s1", pi.STOPPED_REPORT, False)]
    assert events[-1] == TurnCompleted("/sessions/new.jsonl", "end_turn")


async def test_stopping_a_subagent_withdraws_its_open_approval(tmp_path: Path, fake_pi: Path) -> None:
    """A Stop of a subagent that waits on an approval withdraws the parent's card for it.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    events = []
    try:
        async for event in session.run_turn(_delegate(tmp_path, "approval", [{"task": "rm"}]), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                assert await session.stop_subagent("s0") == "cancelled"
    finally:
        await session.close()
    assert [e.request_id for e in events if isinstance(e, RequestWithdrawn)] == ["s0/d1"]
    finished = [(e.call_id, e.output) for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert finished == [("s0", pi.STOPPED_REPORT)]


async def test_stopping_an_ended_subagent_reports_it_completed(fake_pi: Path) -> None:
    """A Stop for a subagent that ended changes nothing and says so, so the panel does not stop the turn.

    Args:
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    assert await session.stop_subagent("s9") == "completed"
    assert session._stopped == set()


async def test_a_subagent_stopped_before_its_dialog_reports_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Stop of one subagent before its dialog comes is confirmed, and the subagent never starts.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    # No real Pi can start, also when the check regresses.
    session = pi.PiChatSession(str(tmp_path / "no-pi"))
    replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(dialog_id: str, answer: dict[str, Any]) -> None:
        """Record a dialog answer.

        Args:
            dialog_id: The dialog id.
            answer: The answer.
        """
        replies.append((dialog_id, answer))

    monkeypatch.setattr(session, "_reply", reply)
    session._in_turn = True
    session._catalog = _offered_catalog()
    session._config = _config(tmp_path, "text", ChatMode.FULL_ACCESS)
    session._subagent_calls.add("s0")
    session._turn_args["s0"] = {"task": "edit files"}

    assert await session.stop_subagent("s0") == "cancelled"
    await session._start_subagent("sd0", "s0")

    assert (session._children, session._stopped) == ({}, set())
    assert [(dialog, json.loads(answer["value"])) for dialog, answer in replies] == [
        ("sd0", {"report": pi.STOPPED_REPORT, "isError": False})
    ]


async def test_a_stop_before_the_subagent_dialog_starts_no_subagent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Stop that lands before the ``skynet_subagent`` dialog refuses the call, and no subagent Pi starts.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    # No real Pi can start, also when the check regresses.
    session = pi.PiChatSession(str(tmp_path / "no-pi"))
    replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(dialog_id: str, answer: dict[str, Any]) -> None:
        """Record a dialog answer.

        Args:
            dialog_id: The dialog id.
            answer: The answer.
        """
        replies.append((dialog_id, answer))

    monkeypatch.setattr(session, "_reply", reply)
    session._in_turn = True
    session._catalog = _offered_catalog()
    session._config = _config(tmp_path, "text", ChatMode.FULL_ACCESS)
    session._subagent_calls.add("s0")
    session._turn_args["s0"] = {"task": "edit files"}
    await session.interrupt()

    await session._start_subagent("sd0", "s0")

    assert (session._children, session._subagent_runs) == ({}, set())
    assert [(dialog, json.loads(answer["value"])) for dialog, answer in replies] == [
        ("sd0", {"report": "Subagents are not available in this turn.", "isError": True})
    ]


async def test_an_unhandled_offer_leaves_subagents_off(tmp_path: Path, fake_pi: Path) -> None:
    """When no extension handles ``/skynet-subagents``, the turn has no catalogue and the tool refuses.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _delegate(tmp_path, "answer", [{"task": "a"}])
    config = replace(config, env={**config.env, "FAKE_PI_OFFER_DISPOSITION": "prompt"})
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, config)
        catalog = session._catalog
    finally:
        await session.close()
    assert catalog is None
    assert len(_starts(tmp_path)) == 1
    finished = [(e.output, e.is_error) for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert finished == [("Subagents are not available in this turn.", True)]


@pytest.mark.parametrize(
    "commands",
    [
        [{"name": "skynet-service-tier", "source": "extension"}],
        [{"name": "skynet-service-tier", "source": "extension"}, {"name": "skynet-subagents", "source": "prompt"}],
    ],
)
async def test_no_offer_when_the_extension_did_not_register_the_command(
    tmp_path: Path, fake_pi: Path, commands: list[dict[str, str]]
) -> None:
    """Without the extension's ``skynet-subagents`` command, no offer goes to Pi, which would send it to the model.

    A prompt template of the same name does not count: Pi would expand it into a user prompt.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
        commands: The commands the fake's Pi lists.
    """
    config = _delegate(tmp_path, "answer", [{"task": "a"}])
    config = replace(config, env={**config.env, "FAKE_PI_COMMANDS": json.dumps(commands)})
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, config)
        catalog = session._catalog
    finally:
        await session.close()
    assert catalog is None
    assert [m for m in _raw_log(tmp_path) if _is_offer(m) and m["type"] == "prompt"] == []
    assert len(_starts(tmp_path)) == 1
    finished = [(e.output, e.is_error) for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert finished == [("Subagents are not available in this turn.", True)]


async def test_the_offer_follows_the_registered_command(tmp_path: Path, fake_pi: Path) -> None:
    """With the extension's command registered, Pi gets the command check, then the offer.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    session = pi.PiChatSession(str(fake_pi))
    try:
        await _run(session, _delegate(tmp_path, "answer", [{"task": "a"}]))
    finally:
        await session.close()
    offer = [m["type"] for m in _raw_log(tmp_path) if _is_offer(m)]
    assert offer[0] == "get_commands"
    assert offer.count("prompt") == 1
    assert len(_starts(tmp_path)) == 2


async def test_a_plain_subagent_on_a_model_with_no_effort_control_runs(tmp_path: Path, fake_pi: Path) -> None:
    """``subagent(task)`` runs when the parent's model has no thinking levels but the composer sent an effort.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _delegate(tmp_path, "answer", [{"task": "a"}], model="openai/gpt-y", options=TurnOptions(effort="medium"))
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, config)
    finally:
        await session.close()
    assert len(_starts(tmp_path)) == 2
    finished = [(e.output, e.is_error) for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert [is_error for _, is_error in finished] == [False]
    # Only the parent sets the effort; the subagent runs its model's default.
    assert [m["level"] for m in _commands(tmp_path, "set_thinking_level")] == ["medium"]


async def test_a_plain_subagent_runs_at_the_default_level(tmp_path: Path, fake_pi: Path) -> None:
    """``subagent(task)`` on the parent's model copies no level from the parent, also not thinking off.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _delegate(
        tmp_path, "answer", [{"task": "a"}], model="anthropic/claude-x", options=TurnOptions(effort="off")
    )
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, config)
    finally:
        await session.close()
    finished = [(e.output, e.is_error) for e in events if isinstance(e, ToolFinished) and e.call_id == "s0"]
    assert [is_error for _, is_error in finished] == [False]
    assert [m["level"] for m in _commands(tmp_path, "set_thinking_level")] == ["off"]


class _FakeChild:
    """A subagent session that asks once for approval and once for input, then ends its turn."""

    def __init__(self) -> None:
        """Start with no answers."""
        self.approvals: list[tuple[str, ApprovalDecision]] = []
        self.inputs: list[tuple[str, dict[str, list[str]]]] = []
        self.closed = False

    async def run_turn(self, config: SessionConfig, task: str) -> Any:
        """Ask, then end the turn.

        Args:
            config: The subagent's config.
            task: The subagent's task.

        Yields:
            The subagent's events.
        """
        yield ApprovalRequested("d1", "command", "bash", "rm -rf x", {})
        yield UserInputRequested("q1", (InputQuestion(id="q1", question="Which?"),))
        yield TextDelta("done")
        yield TurnCompleted(None, "end_turn")

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Record an approval answer.

        Args:
            request_id: The request id.
            decision: The answer.
        """
        self.approvals.append((request_id, decision))

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Record an input answer.

        Args:
            request_id: The request id.
            answers: The answers.

        Returns:
            ``True``.
        """
        self.inputs.append((request_id, answers))
        return True

    async def close(self) -> None:
        """Record the close."""
        self.closed = True


async def test_a_subagent_request_after_the_parent_turn_is_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent's ask after the parent's turn ended is not shown or kept, and is denied at once.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    session = pi.PiChatSession(str(tmp_path / "no-pi"))
    replies: list[dict[str, Any]] = []

    async def reply(dialog_id: str, answer: dict[str, Any]) -> None:
        """Record a dialog answer.

        Args:
            dialog_id: The dialog id.
            answer: The answer.
        """
        replies.append(answer)

    monkeypatch.setattr(session, "_reply", reply)
    child = _FakeChild()
    config = _config(tmp_path, "text")

    await session._run_subagent("sd0", "s0", cast(pi.PiChatSession, child), config, "task")

    assert session._child_requests == {}
    assert session._events.empty()
    assert child.approvals == [("d1", ApprovalDecision.DECLINE)]
    assert child.inputs == [("q1", {})]
    assert child.closed
    assert [json.loads(answer["value"]) for answer in replies] == [{"report": "done", "isError": False}]


class _BrokenChild(_FakeChild):
    """A subagent session whose turn fails with an unexpected error."""

    async def run_turn(self, config: SessionConfig, task: str) -> Any:
        """Fail after one line of text.

        Args:
            config: The subagent's config.
            task: The subagent's task.

        Yields:
            The subagent's events.

        Raises:
            RuntimeError: Always, after the first event.
        """
        yield TextDelta("partial")
        raise RuntimeError("pi exploded")


async def test_a_failed_subagent_still_answers_the_dialog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unexpected error in a subagent answers the parent's dialog as a failure, so the parent does not wait.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    session = pi.PiChatSession(str(tmp_path / "no-pi"))
    replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(dialog_id: str, answer: dict[str, Any]) -> None:
        """Record a dialog answer.

        Args:
            dialog_id: The dialog id.
            answer: The answer.
        """
        replies.append((dialog_id, answer))

    monkeypatch.setattr(session, "_reply", reply)
    child = _BrokenChild()

    await session._run_subagent("sd0", "s0", cast(pi.PiChatSession, child), _config(tmp_path, "text"), "task")

    assert child.closed
    assert [(dialog_id, json.loads(answer["value"])) for dialog_id, answer in replies] == [
        ("sd0", {"report": "The subagent failed: pi exploded", "isError": True})
    ]


async def test_a_subagent_does_not_inherit_fast_mode(tmp_path: Path, fake_pi: Path) -> None:
    """By design a subagent runs at the standard tier, as a remote subagent does; only the parent asks for fast.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _delegate(tmp_path, "answer", [{"task": "a"}], options=TurnOptions(effort="high", fast_mode=True))
    session = pi.PiChatSession(str(fake_pi))
    try:
        await _run(session, config)
    finally:
        await session.close()
    assert len(_starts(tmp_path)) == 2
    tiers = [m["message"] for m in _commands(tmp_path, "prompt") if m["message"].startswith("/skynet-service-tier")]
    assert tiers == [f"/{pi.SERVICE_TIER_COMMAND} fast"]
    assert [m["level"] for m in _commands(tmp_path, "set_thinking_level")] == ["high"]


async def test_the_parts_of_pis_request_split_its_total(tmp_path: Path, fake_pi: Path) -> None:
    """The prompt parts from the extension become rows, and the rows never pass Pi's total (SKY-1456).

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    rules = "Always run the tests. " * 20
    context = {
        "prompt": f"You are Pi.\n{rules}\n<available_skills>\n<skill>\n<name>a&amp;b</name>\n"
        "<description>Ships it.</description>\n</skill>\n</available_skills>",
        "files": [
            {"path": str(tmp_path / "AGENTS.md"), "content": rules},
            {"path": str(tmp_path / "OLD.md"), "content": "not in the prompt"},
        ],
        "tools": [
            {"name": "read", "text": '{"name": "read"}'},
            {"name": "mcp__docs__search", "text": '{"name": "mcp__docs__search"}'},
        ],
    }
    config = _config(tmp_path, "context")
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, replace(config, env={**config.env, "FAKE_PI_CONTEXT": json.dumps(context)}))
    finally:
        await session.close()
    large, small = [event for event in events if isinstance(event, UsageUpdated)]
    rows = dict(large.rows)
    assert list(rows) == ["system_prompt", "builtin_tools", "connector_tools", "skills", "memory_files", "messages"]
    assert sum(rows.values()) == 5000
    assert 80 <= rows["memory_files"] <= 120
    assert rows["system_prompt"] < 40
    assert {row: [(item.name, item.source) for item in items] for row, items in large.row_items} == {
        "builtin_tools": [("read", "")],
        "connector_tools": [("search", "docs")],
        "skills": [("a&b", "")],
        "memory_files": [("AGENTS.md", "")],
    }
    assert large.count_method == small.count_method == "estimate"
    assert sum(tokens for _, tokens in small.rows) == 10
    assert all(sum(item.tokens for item in items) <= dict(small.rows)[row] for row, items in small.row_items)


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
            {"choices": [], "usage": {"prompt_tokens": 9000, "completion_tokens": 1, "total_tokens": 9001}},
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
async def test_real_pi_takes_the_subagent_offer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real Pi lists the extension's ``skynet-subagents`` command, and the next prompt offers the tool.

    A scratch HOME stands in for the user's home, and a local scripted server stands in for
    the model, so the test reads no real ``~/.pi`` and calls no model.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    _ScriptedModel.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = pi.PiChatSession(_REAL_PI)
    answers: list[tuple[dict[str, Any], Any]] = []
    request = session._request

    async def spy(command: dict[str, Any], *args: Any) -> Any:
        """Record each RPC command and Pi's answer.

        Args:
            command: The RPC command.
            *args: The timeout, when given.

        Returns:
            Pi's answer.
        """
        answer = await request(command, *args)
        answers.append((command, answer))
        return answer

    monkeypatch.setattr(session, "_request", spy)
    try:
        home = tmp_path / "home"
        agent_dir = home / ".pi" / "agent"
        agent_dir.mkdir(parents=True)
        provider = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions",
            "apiKey": "sk-scripted",
            "models": [{"id": "scripted"}],
        }
        (agent_dir / "models.json").write_text(json.dumps({"providers": {"scripted": provider}}))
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
        await session.close()
        server.shutdown()
        server.server_close()
    assert isinstance(events[-1], TurnCompleted)
    assert (events[-1].stop_reason, events[-1].error) == ("end_turn", None)
    listed = next(answer for command, answer in answers if command["type"] == "get_commands")
    assert {"name": pi.SUBAGENT_COMMAND, "source": "extension"}.items() <= next(
        command for command in listed["commands"] if command.get("name") == pi.SUBAGENT_COMMAND
    ).items()
    assert session._catalog is not None
    assert "scripted/scripted" in session._catalog.efforts
    # The offer is handled by the extension, so the model sees only the user's prompt, once.
    assert [r["path"] for r in _ScriptedModel.requests] == ["/v1/chat/completions"]
    tools = {tool["function"]["name"]: tool["function"] for tool in _ScriptedModel.requests[0]["body"]["tools"]}
    assert pi.SUBAGENT_TOOL in tools
    assert tools[pi.SUBAGENT_TOOL]["parameters"]["required"] == ["task"]
    assert "scripted/scripted" in str(tools[pi.SUBAGENT_TOOL]["parameters"]["properties"]["model"])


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
        (work / "AGENTS.md").write_text("Always run the tests. " * 20)
        skill = agent_dir / "skills" / "deploy"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: Ships the app.\n---\nShip it.\n")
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
    usage = [event for event in events if isinstance(event, UsageUpdated)][-1]
    assert (usage.used_tokens, sum(tokens for _, tokens in usage.rows)) == (9001, 9001)
    items = {row: [item.name for item in items] for row, items in usage.row_items}
    assert items["memory_files"] == ["AGENTS.md"]
    assert items["skills"] == ["deploy"]
    assert {"read", "bash"} <= set(items["builtin_tools"])
    # Pi's real request holds the skill's list entry and the file, and both left the system prompt's row.
    assert dict(usage.rows)["system_prompt"] > 100


def test_pi_starts_with_a_supported_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Node-script ``pi`` runs under the newest supported ``node``, not the first one on PATH."""
    script = tmp_path / "pi"
    script.write_text("#!/usr/bin/env node\n")
    versions = {"/old/node": (20, 15, 1), "/new/node": (24, 21, 0), "/mid/node": (22, 23, 4)}
    monkeypatch.setattr(pi, "search_path", lambda: "/old:/new:/mid")
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi.os, "access", lambda path, mode: path in versions or path == str(script))
    monkeypatch.setattr(pi, "_node_version", versions.get)
    monkeypatch.setattr(pi, "_found_node", {})
    assert pi._pi_command(str(script)) == ["/new/node", str(script)]
    native = tmp_path / "pi-native"
    native.write_bytes(b"\xcf\xfa\xed\xfe")
    assert pi._pi_command(str(native)) == [str(native)]


@pytest.mark.parametrize(
    ("first_line", "runs_node"),
    [
        (b"#!/usr/bin/env node\n", True),
        (b"#!/usr/bin/env -S node\n", True),
        (b"#!/usr/bin/env -S node --no-warnings\n", False),
        (b"#!/opt/node/bin/node\n", True),
        (b"#!/opt/node/bin/node --flag\n", False),
        (b"#!/home/node/.venv/bin/python\n", False),
        (b"#!/usr/bin/env python3\n", False),
        (b"\xcf\xfa\xed\xfe", False),
    ],
)
def test_pi_runs_node_reads_the_shebang_program(first_line: bytes, runs_node: bool) -> None:
    """Only a shebang whose program is ``node`` counts, not a path that contains the word."""
    assert pi._runs_node(first_line) is runs_node


def test_pi_node_does_not_cache_a_missing_node(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``node`` that the user installs after a failed start counts on the next start."""
    installed: dict[str, tuple[int, ...]] = {}
    monkeypatch.setattr(pi, "search_path", lambda: "/new")
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi.os, "access", lambda path, mode: path in installed)
    monkeypatch.setattr(pi, "_node_version", installed.get)
    monkeypatch.setattr(pi, "_found_node", {})
    assert pi._pi_node() is None
    installed["/new/node"] = (24, 21, 0)
    assert pi._pi_node() == "/new/node"


def test_pi_node_finds_again_when_the_cached_node_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cached ``node`` that the user uninstalls gives way to another supported ``node``."""
    installed: dict[str, tuple[int, ...]] = {"/a/node": (22, 20, 0)}
    monkeypatch.setattr(pi, "search_path", lambda: os.pathsep.join(["/a", "/b"]))
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi.os, "access", lambda path, mode: path in installed)
    monkeypatch.setattr(pi, "_node_version", installed.get)
    monkeypatch.setattr(pi, "_found_node", {})
    assert pi._pi_node() == "/a/node"
    del installed["/a/node"]
    installed["/b/node"] = (24, 1, 0)
    assert pi._pi_node() == "/b/node"


def test_pi_node_skips_a_volta_shim(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A Volta shim's version follows the project's pin, so the probe does not pick it."""
    shim = tmp_path / "volta-shim"
    shim.write_text("")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "node").symlink_to(shim)
    versions = {str(tmp_path / "bin" / "node"): (24, 0, 0)}
    monkeypatch.setattr(pi, "search_path", lambda: str(tmp_path / "bin"))
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi.os, "access", lambda path, mode: True)
    monkeypatch.setattr(pi, "_node_version", versions.get)
    monkeypatch.setattr(pi, "_found_node", {})
    assert pi._pi_node() is None


def test_pi_node_skips_a_shims_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An asdf, nodenv or mise shim reads the project's pin, so a real ``node`` wins even when older.

    Args:
        monkeypatch: Replaces the PATH, the version probe and the cache.
        tmp_path: Holds the fake ``shims`` and ``bin`` folders.
    """
    for folder in ("shims", "bin"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "node").write_text("")
    real = str(tmp_path / "bin" / "node")
    versions = {str(tmp_path / "shims" / "node"): (24, 0, 0), real: (22, 20, 0)}
    monkeypatch.setattr(pi, "search_path", lambda: os.pathsep.join([str(tmp_path / "shims"), str(tmp_path / "bin")]))
    monkeypatch.setattr(pi, "_NODE_FOLDERS", ())
    monkeypatch.setattr(pi.os, "access", lambda path, mode: True)
    monkeypatch.setattr(pi, "_node_version", versions.get)
    monkeypatch.setattr(pi, "_found_node", {})
    assert pi._pi_node() == real


# Runs the real bridge in Node against a stand-in for Pi's extension API: `argv[2]` is the case as
# JSON, and the last line of the output is what the bridge did.
_BRIDGE_HARNESS = """
import { pathToFileURL } from "node:url";
const test = JSON.parse(process.argv[3]);
const handlers = {};
let active = test.active ?? ["read", "bash", "edit", "write"];
const entries = test.entries ?? [];
const set = [];
const asked = [];
const pi = {
  on: (name, handler) => (handlers[name] ??= []).push(handler),
  registerCommand() {},
  registerTool() {},
  getAllTools: () => test.tools,
  getActiveTools: () => active,
  setActiveTools: (names) => { active = names; set.push(names); },
  appendEntry: (customType, data) => entries.push({ type: "custom", customType, data }),
  getSettings: () => ({ defaultTools: test.defaultTools }),
};
if (test.old) { delete pi.setActiveTools; delete pi.getActiveTools; delete pi.getSettings; }
const ctx = {
  cwd: process.cwd(),
  sessionManager: { getBranch: () => entries },
  ui: { notify() {}, confirm: async (title) => { asked.push(title); return test.approve === true; } },
};
await (await import(pathToFileURL(process.argv[2]).href)).default(pi);
for (const handler of handlers.session_start) await handler({ type: "session_start" }, ctx);
const results = [];
for (const call of test.calls ?? []) {
  let result = null;
  for (const handler of handlers.tool_call) result = (await handler(call, ctx)) ?? result;
  results.push(result);
}
console.log(JSON.stringify({ active, set, entries, asked, results }));
"""


def _builtin(*names: str) -> list[dict[str, Any]]:
    """List tools as Pi lists its own.

    Args:
        *names: The tool names.

    Returns:
        The tools.
    """
    return [{"name": name, "sourceInfo": {"source": "builtin", "path": f"builtin:{name}"}} for name in names]


_PI_TOOLS = _builtin("read", "bash", "edit", "write", "codemode")
_SKYNET_ON = {"type": "custom", "customType": "skynet-code-mode", "data": {"on": True}}
_SKYNET_OFF = {"type": "custom", "customType": "skynet-code-mode", "data": {"on": False}}
_WITH_CODE_MODE = ["read", "bash", "edit", "write", "codemode"]


async def _bridge(tmp_path: Path, *, switch: bool, mode: str = "approval-required", **case: Any) -> dict[str, Any]:
    """Load the real bridge in Node, start a session and send it tool calls.

    Args:
        tmp_path: The test's temporary folder; it is also the HOME of the process.
        switch: Skynet's Code mode switch.
        mode: The runtime mode.
        **case: The state of the stand-in Pi and the tool calls.

    Returns:
        What the bridge did.
    """
    node = await asyncio.to_thread(pi._pi_node)
    if node is None:
        pytest.skip("no Node.js that Pi supports")
    for package, source in (("typebox", "export const Type = {};"), ("@earendil-works/pi-coding-agent", "")):
        folder = tmp_path / "node_modules" / package
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "package.json").write_text('{"type": "module", "exports": "./index.js"}')
        (folder / "index.js").write_text(source)
    bridge = tmp_path / "bridge.ts"
    bridge.write_text(pi.EXTENSION_SOURCE)
    harness = tmp_path / "harness.mjs"
    harness.write_text(_BRIDGE_HARNESS)
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], pi.MODE_ENV: mode, "NODE_NO_WARNINGS": "1"}
    if switch:
        env[pi.CODE_MODE_ENV] = "1"
    process = await asyncio.create_subprocess_exec(
        node,
        str(harness),
        str(bridge),
        json.dumps({"tools": _PI_TOOLS, **case}),
        cwd=tmp_path,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 30)
    assert process.returncode == 0, err.decode()
    return json.loads(out)


async def test_the_code_mode_switch_adds_only_one_variable(tmp_path: Path) -> None:
    """The switch adds one variable and no argument, and off gives the start of today.

    Args:
        tmp_path: The test's temporary folder.
    """
    off = _config(tmp_path, "text")
    on = replace(off, code_mode=True)
    for child in (False, True):
        assert pi.launch_args(on, tmp_path, None, child=child) == pi.launch_args(off, tmp_path, None, child=child)
    assert "SKYNET_PI_CODE_MODE" not in pi.launch_env(off, tmp_path)
    assert pi.launch_env(on, tmp_path) == {**pi.launch_env(off, tmp_path), "SKYNET_PI_CODE_MODE": "1"}


async def test_the_switch_adds_code_mode_to_the_active_tools(tmp_path: Path) -> None:
    """The present tools stay, and the session remembers that Skynet added the tool.

    Args:
        tmp_path: The test's temporary folder.
    """
    done = await _bridge(tmp_path, switch=True)
    assert done["set"] == [_WITH_CODE_MODE]
    assert done["entries"] == [_SKYNET_ON]


@pytest.mark.parametrize(
    "case",
    [
        {"tools": _builtin("read", "bash", "edit", "write")},
        {"tools": [], "old": True},
        {"tools": _PI_TOOLS, "old": True},
        {"tools": [{"name": "codemode", "sourceInfo": {"source": "extension", "path": "/x/codemode.ts"}}]},
        {"active": _WITH_CODE_MODE},
    ],
    ids=["no-tool", "unknown-version", "no-tool-switch", "foreign-tool", "already-on"],
)
async def test_the_switch_changes_nothing_in_a_pi_that_cannot_take_it(tmp_path: Path, case: dict[str, Any]) -> None:
    """Without Pi's own inactive tool, the switch leaves the tools and the session file alone.

    Args:
        tmp_path: The test's temporary folder.
        case: The state of the stand-in Pi.
    """
    done = await _bridge(tmp_path, switch=True, **case)
    assert (done["set"], done["entries"]) == ([], [])


@pytest.mark.parametrize(
    ("case", "changed"),
    [
        ({}, []),
        ({"active": _WITH_CODE_MODE}, []),
        ({"active": _WITH_CODE_MODE, "entries": [_SKYNET_ON, _SKYNET_OFF]}, []),
        ({"active": _WITH_CODE_MODE, "entries": [_SKYNET_ON], "defaultTools": ["+codemode"]}, []),
        ({"active": _WITH_CODE_MODE, "entries": [_SKYNET_ON]}, [["read", "bash", "edit", "write"]]),
    ],
    ids=["never-on", "on-by-the-user", "on-again-by-the-user", "on-in-the-settings", "on-by-skynet"],
)
async def test_the_switch_off_takes_back_only_what_skynet_added(
    tmp_path: Path, case: dict[str, Any], changed: list[list[str]]
) -> None:
    """A resumed session restores its tools, so off removes the tool that Skynet turned on and no other.

    Args:
        tmp_path: The test's temporary folder.
        case: The state of the stand-in Pi.
        changed: The expected changes of the active tools.
    """
    assert (await _bridge(tmp_path, switch=False, **case))["set"] == changed


@pytest.mark.parametrize("approve", [False, True])
async def test_a_script_is_not_asked_but_each_of_its_calls_is(tmp_path: Path, approve: bool) -> None:
    """The gate of a supervised turn asks for a script's writes and commands, and a refusal blocks them.

    Args:
        tmp_path: The test's temporary folder.
        approve: The user's answer.
    """
    calls = [
        {"toolName": "codemode", "toolCallId": "c", "input": {"code": "x"}},
        {"toolName": "write", "toolCallId": "c/1", "parentToolCallId": "c", "input": {"path": "a", "content": "b"}},
        {"toolName": "bash", "toolCallId": "c/2", "parentToolCallId": "c", "input": {"command": "rm a"}},
        {"toolName": "read", "toolCallId": "c/3", "parentToolCallId": "c", "input": {"path": "a"}},
    ]
    done = await _bridge(tmp_path, switch=True, calls=calls, approve=approve)
    assert done["asked"] == ["Allow write?", "Allow bash?"]
    blocked = [bool(result and result["block"]) for result in done["results"]]
    assert blocked == [False, not approve, not approve, False]


async def test_a_foreign_tool_with_the_code_mode_name_is_asked(tmp_path: Path) -> None:
    """Only Pi's own tool skips the question.

    Args:
        tmp_path: The test's temporary folder.
    """
    foreign = [{"name": "codemode", "sourceInfo": {"source": "extension", "path": "/x/codemode.ts"}}]
    done = await _bridge(tmp_path, switch=True, tools=foreign, calls=[{"toolName": "codemode", "input": {}}])
    assert done["asked"] == ["Allow codemode?"]
    assert done["results"][0]["block"] is True


@pytest.mark.parametrize(
    ("mode", "asked"),
    [
        ("approval-required", ["Allow codemode?", "Allow bash?"]),
        ("auto-accept-edits", ["Allow codemode?", "Allow bash?"]),
        ("full-access", []),
    ],
)
@pytest.mark.parametrize("approve", [False, True])
@pytest.mark.parametrize("own", [False, True])
async def test_with_the_switch_off_a_pi_chat_is_the_same_as_before_the_switch(
    tmp_path: Path, mode: str, asked: list[str], approve: bool, own: bool
) -> None:
    """The expected values are those of the bridge before Skynet had the switch.

    Args:
        tmp_path: The test's temporary folder.
        mode: The runtime mode.
        asked: The expected approvals.
        approve: The user's answer.
        own: Whether the user turned code mode on in Pi's own settings.
    """
    calls = [
        {"toolName": "codemode", "toolCallId": "c", "input": {"code": "x"}},
        {"toolName": "bash", "toolCallId": "b", "input": {"command": "rm x"}},
        {"toolName": "read", "toolCallId": "r", "input": {"path": "a"}},
    ]
    active = _WITH_CODE_MODE if own else ["read", "bash", "edit", "write"]
    settings = {"defaultTools": ["+codemode"]} if own else {}
    done = await _bridge(tmp_path, switch=False, mode=mode, active=active, approve=approve, calls=calls, **settings)
    assert (done["active"], done["set"], done["entries"]) == (active, [], [])
    assert done["asked"] == asked
    blocked = [bool(result and result.get("block")) for result in done["results"]]
    assert blocked == ([True, True, False] if asked and not approve else [False] * 3)


async def test_with_the_switch_off_pi_starts_and_shows_rows_as_before_the_switch(tmp_path: Path, fake_pi: Path) -> None:
    """The expected values are those of the adapter before Skynet had the switch.

    Args:
        tmp_path: The test's temporary folder.
        fake_pi: The fake ``pi`` executable.
    """
    config = _config(tmp_path, "text")
    extension = str(tmp_path / "skynet-pi-mcp-extension.ts")
    assert pi.launch_args(config, tmp_path, None) == ["--mode", "rpc", "--extension", extension]
    assert pi.launch_env(config, tmp_path) == {
        **pi._env(),
        "SKYNET_PI_MCP_EXTENSION_PATH": extension,
        "SKYNET_PI_RUNTIME_MODE": "approval-required",
        "SKYNET_MCP_URL": "http://127.0.0.1:9/mcp",
        "SKYNET_MCP_BEARER_TOKEN": "tok-123",
        "SKYNET_MCP_NAME": "skynet",
        **config.env,
    }
    session = pi.PiChatSession(str(fake_pi))
    try:
        events = await _run(session, config)
    finally:
        await session.close()
    assert [event for event in events if isinstance(event, (ToolStarted, ToolFinished))] == [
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
        ToolFinished("t1", "denied", is_error=True),
    ]


async def _typed(session: pi.PiChatSession, config: SessionConfig, prompt: str) -> list[Any]:
    """Run one turn with a typed command.

    Args:
        session: The provider session.
        config: The session config.
        prompt: The user's message.

    Returns:
        The turn's events.
    """

    async def collect() -> list[Any]:
        """Collect the turn's events.

        Returns:
            The events.
        """
        return [event async for event in session.run_turn(config, prompt)]

    return await asyncio.wait_for(collect(), 30)


async def test_typed_commands_of_pi(tmp_path: Path, fake_pi: Path) -> None:
    """A template runs with its arguments, a handled extension command ends the turn, Pi decides about an unknown name."""
    session = pi.PiChatSession(str(fake_pi))
    config = _config(tmp_path, "text")
    rows = [
        {"name": "deploy", "description": "Ship", "source": "prompt"},
        {"name": "ext", "source": "extension"},
        {"name": pi.SUBAGENT_COMMAND, "source": "extension"},
        {"name": pi.SERVICE_TIER_COMMAND, "source": "extension"},
        {"name": pi.MCP_COMMAND, "source": "extension"},
    ]
    config.env["FAKE_PI_COMMANDS"] = json.dumps(rows)
    try:
        events = await _typed(session, config, "/deploy prod now")
        listed = next(event for event in events if isinstance(event, CommandsListed))
        assert [row["name"] for row in listed.rows] == ["compact", "deploy", "ext"]
        assert (await _typed(session, config, "/ext on"))[-1].stop_reason != "error"
        for prompt in ("/gone x", f"/{pi.SUBAGENT_COMMAND} x"):
            end = (await _typed(session, config, prompt))[-1]
            assert (end.stop_reason, end.unknown_command) == ("end_turn", "")
        assert (await _typed(session, config, "/compact keep the names"))[-1].stop_reason != "error"
    finally:
        await session.close()
    sent = [m["message"] for m in _commands(tmp_path, "prompt") if "skynet-" not in m["message"]]
    assert sent == ["/deploy prod now", "/ext on", "/gone x"]
    assert [m.get("customInstructions") for m in _commands(tmp_path, "compact")] == ["keep the names"]


async def test_pi_says_why_it_did_not_compact(tmp_path: Path, fake_pi: Path) -> None:
    """A refused ``compact`` request ends the turn with Pi's reason."""
    session = pi.PiChatSession(str(fake_pi))
    try:
        end = (await _typed(session, _config(tmp_path, "nocompact"), "/compact"))[-1]
    finally:
        await session.close()
    assert end.stop_reason == "error"
    assert "Nothing to compact" in end.error


async def test_a_child_task_is_never_a_command(tmp_path: Path, fake_pi: Path) -> None:
    """A model wrote the subagent's task, so a leading slash is text for Pi (SKY-1424)."""
    session = pi.PiChatSession(str(fake_pi))
    session._child = True
    try:
        await _typed(session, _config(tmp_path, "text"), "/deploy prod")
    finally:
        await session.close()
    assert [m["message"] for m in _commands(tmp_path, "prompt")][-1] == " /deploy prod"


async def test_a_cancel_that_comes_with_the_answer_ends_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel in the same loop step as the answer still cancels the request.

    Args:
        monkeypatch: Replaces the write to the CLI.
    """
    session = pi.PiChatSession()
    monkeypatch.setattr(session, "_send", AsyncMock())
    request = asyncio.create_task(session._request({"type": "get_state"}))
    await asyncio.sleep(0)
    (waiter,) = session._waiters.values()
    waiter.set_result({})
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
