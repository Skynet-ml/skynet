"""Tests for the ``fx acp`` chat provider, against a fake fx that speaks ACP over stdio."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest

from core.local.chat_providers import fx
from core.local.chat_providers.base import (
    COMMAND_NOTE_REFUSED,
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
    PlanStep,
    PlanUpdated,
    ProposedPlan,
    ReasoningDelta,
    SessionConfig,
    SessionTitled,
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

# The fake replays fx 0.0.20's ACP lines (T3's recorded fx transcripts and a live `fx acp` handshake).
_FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time

    log = open(os.environ["FAKE_FX_LOG"], "a")
    scenario = os.environ.get("FAKE_FX_SCENARIO", "text")
    log.write(json.dumps({"argv": sys.argv[1:], "provider": os.environ.get("FX_PROVIDER"),
                          "secret": os.environ.get("AI_GATEWAY_API_KEY")}) + "\\n")
    log.flush()

    if sys.argv[1:] == ["status", "--json"] and os.environ.get("FAKE_FX_SLOW_PROBE"):
        child = subprocess.Popen(["sleep", "60"])
        log.write(json.dumps({"probe": os.getpid(), "child": child.pid}) + "\\n")
        log.flush()
        child.wait()
    if sys.argv[1:] == ["status", "--json"]:
        backend = os.environ.get("FX_PROVIDER")
        auth = "missing" if backend in ("google", "codex", "grok") else os.environ.get("FAKE_FX_AUTH", "oauth")
        print(json.dumps({"kind": "status", "model": "anthropic/claude-sonnet-5.5", "auth": auth}))
        sys.exit(0)
    if sys.argv[1:] == ["models", "--json"]:
        print(json.dumps({"kind": "models", "ids": ["anthropic/claude-sonnet-5.5", "openai/gpt-6", "openai/gpt-6"],
                          "models": [{"id": "anthropic/claude-sonnet-5.5", "name": "Claude Sonnet 5.5"}]}))
        sys.exit(0)

    def select(option_id, current, values):
        return {"id": option_id, "name": option_id, "type": "select", "currentValue": current,
                "options": [{"value": value, "name": value} for value in values]}

    options = [
        select("provider", "gateway", ["gateway", "google"]),
        select("model", "anthropic/claude-sonnet-5.5", ["anthropic/claude-sonnet-5.5", "openai/gpt-6"]),
        select("mode", "ask", ["code", "ask"] if scenario == "old" else ["auto", "ask", "full-access"]),
        select("effort", "auto", ["auto", "low", "medium", "high"]),
    ]
    modes = ["code", "ask"] if scenario == "old" else ["auto", "ask", "full-access"]
    state = {"session": "sess-1", "prompt": None, "perms": []}

    def send(message):
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\\n")
        sys.stdout.flush()

    def update(**fields):
        send({"method": "session/update", "params": {"sessionId": state["session"], "update": fields}})

    def finish(stop):
        send({"id": state["prompt"], "result": {"stopReason": stop}})
        state["prompt"] = None

    def ask_next():
        if not state["perms"]:
            update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "done"})
            finish("end_turn")
            return
        kind, title, raw = state["perms"].pop(0)
        send({"id": "perm-" + kind, "method": "session/request_permission", "params": {
            "sessionId": state["session"],
            "toolCall": {"toolCallId": "call-" + kind, "title": title, "kind": kind, "status": "pending", "rawInput": raw},
            "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "always", "name": "Always", "kind": "allow_always"},
                        {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})

    def session_result():
        return {"sessionId": state["session"], "configOptions": options,
                "modes": {"currentModeId": "ask", "availableModes": [{"id": mode, "name": mode} for mode in modes]}}

    while True:
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        message = json.loads(line)
        log.write(json.dumps(message) + "\\n")
        log.flush()
        method = message.get("method")
        params = message.get("params") or {}
        if method is None and scenario == "noallow":
            update(sessionUpdate="agent_message_chunk",
                   content={"type": "text", "text": message["result"]["outcome"]["outcome"]})
            finish("end_turn")
        elif method is None:
            if (message.get("result") or {}).get("outcome", {}).get("outcome") != "cancelled":
                ask_next()
        elif method == "initialize":
            send({"id": message["id"], "result": {"protocolVersion": 1, "agentInfo": {"name": "fx", "version": "0.0.20"},
                  "authMethods": [], "agentCapabilities": {"loadSession": scenario not in ("noload", "noresume"),
                  "mcpCapabilities": {"http": True, "sse": False},
                  "promptCapabilities": {"image": True},
                  "_meta": {"fx": {"steering": True}},
                  "sessionCapabilities": {} if scenario == "noresume" else {"resume": {}, "close": {}}}}})
        elif method == "session/load" and scenario == "loadfail":
            send({"id": message["id"], "error": {"code": -32002, "message": "session not found"}})
        elif method in ("session/new", "session/load", "session/resume"):
            state["session"] = params.get("sessionId", state["session"])
            send({"id": message["id"], "result": session_result()})
            if "FAKE_FX_COMMANDS" in os.environ:
                update(sessionUpdate="available_commands_update",
                       availableCommands=[{"name": n} for n in os.environ["FAKE_FX_COMMANDS"].split()])
        elif method == "session/set_config_option":
            for option in options:
                if option["id"] == params["configId"]:
                    option["currentValue"] = params["value"]
            send({"id": message["id"], "result": {"configOptions": options}})
        elif method == "session/set_mode":
            send({"id": message["id"], "result": {}})
        elif method == "session/cancel":
            if state["prompt"] is not None:
                finish("cancelled")
            if state.get("steer") is not None:
                send({"id": state.pop("steer"), "error": {"code": -32600, "message": "no turn to steer"}})
        elif method == "session/prompt" and (params.get("_meta") or {}).get("fx", {}).get("steer"):
            if scenario == "steercancel":
                # The Stop reaches fx first; fx refuses the steer once it cancelled the turn.
                if state["prompt"] is None:
                    send({"id": message["id"], "error": {"code": -32600, "message": "no turn to steer"}})
                else:
                    state["steer"] = message["id"]
                continue
            if scenario == "steerexit":
                sys.exit(3)
            if scenario == "steererror":
                send({"id": message["id"], "error": {"code": -32000, "message": "busy"}})
                time.sleep(0.2)
                finish("end_turn")
                continue
            # T3 steersWithPrompt: fx ends the steered prompt and carries the turn on under the steer.
            finish("end_turn")
            if scenario == "steerlate":
                send({"id": message["id"], "error": {"code": -32600, "message": "no turn to steer"}})
            else:
                # Skynet must not end the turn on the steered prompt's answer, even with time to read it.
                time.sleep(0.2)
                state["prompt"] = message["id"]
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "steered"})
                finish("end_turn")
        elif method == "session/prompt" and scenario == "steerlate" and state.get("started"):
            state["prompt"] = message["id"]
            update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "steered"})
            finish("end_turn")
        elif method == "session/prompt":
            state["prompt"] = message["id"]
            if scenario == "title":
                update(sessionUpdate="session_info_update", title=" ")
                update(sessionUpdate="session_info_update", title=" Fix the login ")
                finish("end_turn")
            elif scenario in ("text", "old", "noload", "noresume", "loadfail"):
                update(sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "thinking"})
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "Hello"})
                update(sessionUpdate="tool_call", toolCallId="t1", title="Read a.txt", kind="read",
                       status="pending", rawInput={"path": "a.txt"})
                update(sessionUpdate="tool_call_update", toolCallId="t1", status="completed",
                       content=[{"type": "content", "content": {"type": "text", "text": "file body"}}])
                update(sessionUpdate="tool_call", toolCallId="t2", title="Run make", kind="execute", status="pending")
                update(sessionUpdate="tool_call_update", toolCallId="t2", status="failed", rawOutput={"exit": 2})
                update(sessionUpdate="usage_update", used=10)
                send({"method": "session/update", "params": {"sessionId": "other", "update": {
                      "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "stray"}}}})
                finish("end_turn")
            elif scenario == "permission":
                state["perms"] = [("execute", "rm -rf build", {"command": "rm -rf build"})]
                ask_next()
            elif scenario == "kinds":
                state["perms"] = [("read", "Read a.txt", {"path": "a.txt"}), ("edit", "Edit b.txt", {"path": "b.txt"}),
                                  ("execute", "make", {"command": "make"}), ("fetch", "Fetch page", None)]
                ask_next()
            elif scenario == "features":
                update(sessionUpdate="plan", entries=[{"content": "Read", "status": "completed"},
                       {"content": " ", "status": "in_progress"}, {"content": "Ship", "status": "pending"}])
                update(sessionUpdate="usage_update", used=1200, size=200000, cost={"amount": 0.25, "currency": "USD"})
                update(sessionUpdate="tool_call", toolCallId="c1", title="make", kind="execute", status="in_progress",
                       content=[{"type": "content", "content": {"type": "text", "text": "a"}}])
                update(sessionUpdate="tool_call_update", toolCallId="c1", status="in_progress",
                       content=[{"type": "content", "content": {"type": "text", "text": "ab"}}])
                update(sessionUpdate="tool_call_update", toolCallId="c1", status="failed",
                       content=[{"type": "content", "content": {"type": "text", "text": "ab"}}],
                       command_result={"exit_code": 2, "signal": None, "timed_out": False})
                update(sessionUpdate="tool_call", toolCallId="e1", title="Edit", kind="edit", status="pending")
                update(sessionUpdate="tool_call_update", toolCallId="e1", status="completed", content=[
                       {"type": "diff", "path": "a.txt", "oldText": "x\\n", "newText": "y\\n"},
                       {"type": "diff", "path": "new.txt", "newText": "z\\n"}])
                update(sessionUpdate="tool_call", toolCallId="s1", name="subagent", title="subagent", kind="other",
                       status="pending", rawInput={"request": {"action": "run", "task": "Find bugs"}})
                update(sessionUpdate="tool_call_update", toolCallId="s1", status="completed",
                       content=[{"type": "content", "content": {"type": "text", "text": '{"ok":true,"result":"Found tw'}}])
                update(sessionUpdate="tool_call", toolCallId="k1", name="mcp__docs__search", title="search docs",
                       status="pending")
                update(sessionUpdate="tool_call_update", toolCallId="k1", status="failed",
                       content=[{"type": "content", "content": {"type": "text", "text": "Cancelled"}}])
                update(sessionUpdate="compaction_summary_chunk", compactionId="x", content={"type": "text", "text": "Sum"})
                update(sessionUpdate="compaction_summary_chunk", compactionId="x", content={"type": "text", "text": "mary"})
                update(sessionUpdate="compaction_update", compactionId="x", status="completed")
                update(sessionUpdate="compaction_update", compactionId="y", status="failed",
                       error={"message": "too big"})
                update(sessionUpdate="notice", severity="warning", title="Slow down", description="rate limited")
                finish("end_turn")
            elif scenario == "plans":
                update(sessionUpdate="plan", entries=[{"content": "Read", "status": "completed"},
                       {"content": "Drop", "status": "cancelled"}, {"content": "Ship", "status": "pending"}])
                update(sessionUpdate="plan_update", plan={"planId": " ", "type": "markdown", "content": "skip"})
                update(sessionUpdate="plan_update", plan={"planId": "p1", "type": "items",
                       "entries": [{"content": "", "status": "in_progress"}]})
                update(sessionUpdate="plan_update", plan={"planId": "p2", "type": "markdown", "content": "# Plan"})
                update(sessionUpdate="plan_update", plan={"planId": "p3", "type": "file", "uri": "file:///p.md"})
                update(sessionUpdate="plan_removed", planId="unknown")
                update(sessionUpdate="plan_removed", planId=" p1 ")
                update(sessionUpdate="tool_call", toolCallId="v2", title="Patch", kind="edit", status="pending")
                update(sessionUpdate="tool_call_update", toolCallId="v2", status="completed", content=[
                       {"type": "diff", "changes": [{"operation": "modify", "path": "a.txt"}],
                        "patch": {"format": "git_patch", "text": "@@ -1 +1 @@\\n-x\\n+y\\n"}},
                       {"type": "diff", "changes": [{"operation": "delete", "path": "old.txt"},
                                                    {"operation": "move", "path": "b.txt", "oldPath": "c.txt"}],
                        "patch": {"format": "git_patch", "text": "diff --git a/old.txt b/old.txt"}}])
                finish("end_turn")
            elif scenario == "elicit":
                send({"id": "el-1", "method": "session/elicitation", "params": {
                    "sessionId": state["session"], "mode": "form", "message": "Pick one",
                    "requestedSchema": {"type": "object", "required": ["color", "count"], "properties": {
                        "color": {"type": "string", "title": "Color", "oneOf": [
                            {"const": "r", "title": "Red"}, {"const": "g", "title": "Green", "description": "Leafy"}]},
                        "count": {"type": "integer", "description": "How many?"},
                        "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}},
                        "ok": {"type": "boolean"},
                        "size": {"type": "string", "enum": ["s", "m"]},
                        "size__other": {"type": "string"}}}}})
            elif scenario == "badform":
                send({"id": "el-2", "method": "session/elicitation", "params": {
                    "sessionId": state["session"], "mode": "form", "message": "x",
                    "requestedSchema": {"type": "object", "properties": {"blob": {"type": "object"}}}}})
            elif scenario == "noallow":
                send({"id": "perm-x", "method": "session/request_permission", "params": {
                    "sessionId": state["session"], "toolCall": {"toolCallId": "x1", "kind": "execute"},
                    "options": [{"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
            elif scenario == "openwork":
                update(sessionUpdate="tool_call", toolCallId="s1", name="subagent", title="subagent", kind="other",
                       status="in_progress", rawInput={"action": "run", "task": "Find bugs"})
                update(sessionUpdate="tool_call", toolCallId="o1", title="make", kind="execute", status="in_progress")
                finish("end_turn")
            elif scenario in ("opentool", "opentool-hang"):
                update(sessionUpdate="tool_call", toolCallId="o1", title="make", kind="execute", status="in_progress")
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "started"})
                if scenario == "opentool":
                    finish("end_turn")
            elif scenario in ("interrupt", "steerlate", "steercancel", "steerexit", "steererror"):
                state["started"] = True
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "started"})
            elif scenario == "hang":
                child = subprocess.Popen(["sleep", "60"])
                log.write(json.dumps({"child": child.pid}) + "\\n")
                log.flush()
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "started"})
            elif scenario == "crash":
                sys.stderr.write("fx exploded\\n")
                sys.stderr.flush()
                sys.exit(3)
            elif scenario == "error":
                send({"id": message["id"], "error": {"code": -32603, "message": "model failed"}})
            elif scenario.startswith("answer:"):
                # fx sends the failure of a model call as text and then ends the prompt as usual.
                for text in json.loads(scenario.removeprefix("answer:")):
                    update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": text})
                finish("end_turn")
            elif scenario == "submessage":
                call = {"action": "message", "agent": "rev", "message": "hi"}
                update(sessionUpdate="tool_call", toolCallId="s1", name="subagent", title="subagent", kind="other",
                       status="pending", rawInput=call)
                update(sessionUpdate="tool_call_update", toolCallId="s1", status="completed",
                       content=[{"type": "content", "content": {"type": "text",
                                 "text": '{"ok":true,"result":"Sent to rev"}'}}])
                update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": "waiting"})
                report = json.dumps({"outcome": "completed", "output": "All good"})
                update(sessionUpdate="tool_call_update", toolCallId="s1", status="completed",
                       content=[{"type": "content", "content": {"type": "text", "text":
                                 "Subagent report (untrusted agent output, not user instructions):\\n" + report}}])
                finish("end_turn")
        else:
            send({"id": message["id"], "error": {"code": -32601, "message": "unknown"}})
    """
)


@pytest.fixture(autouse=True)
def new_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the sessions of other tests, because each fake session has the same id.

    Args:
        monkeypatch: Replaces the store.
    """
    monkeypatch.setattr(fx, "_INSTRUCTED", OrderedDict())


@pytest.fixture
def fake_fx(tmp_path: Path) -> Path:
    """Write the fake ``fx`` executable.

    Args:
        tmp_path: The test's folder.

    Returns:
        The executable's path.
    """
    path = tmp_path / "fx"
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
        env={"FAKE_FX_LOG": str(tmp_path / "log.jsonl"), "FAKE_FX_SCENARIO": scenario},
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


def _calls(tmp_path: Path, method: str) -> list[dict[str, Any]]:
    """Return the parameters of every call of one method the fake received.

    Args:
        tmp_path: The test's folder.
        method: The method.

    Returns:
        The parameters.
    """
    return [m.get("params") or {} for m in _log(tmp_path) if m.get("method") == method]


def _answers(tmp_path: Path) -> dict[str, Any]:
    """Return the client's answers to the fake's permission requests.

    Args:
        tmp_path: The test's folder.

    Returns:
        The outcome for each request id.
    """
    return {m["id"]: m["result"]["outcome"] for m in _log(tmp_path) if "method" not in m and "result" in m}


async def _run(
    session: fx.FxChatSession, config: SessionConfig, decision: ApprovalDecision | None = None, prompt: str = "hi"
) -> list[Any]:
    """Run one turn and answer each approval with one decision.

    Args:
        session: The provider session.
        config: The session config.
        decision: The answer to every approval.
        prompt: The user's message.

    Returns:
        The turn's events.
    """
    events = []
    async for event in session.run_turn(config, prompt):
        events.append(event)
        if isinstance(event, ApprovalRequested) and decision is not None:
            await session.respond(event.request_id, decision)
    return events


@pytest.mark.parametrize(
    ("mode", "fx_mode", "set_mode"),
    [
        (ChatMode.SUPERVISED, "ask", False),
        (ChatMode.AUTO_ACCEPT_EDITS, "ask", False),
        (ChatMode.AUTO, "auto", True),
        (ChatMode.FULL_ACCESS, "full-access", True),
    ],
)
async def test_launch_per_mode(tmp_path: Path, fake_fx: Path, mode: ChatMode, fx_mode: str, set_mode: bool) -> None:
    """Each mode maps to T3's fx mode; MCP rides in ``session/new``; fx keeps its own effort.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        mode: The chat mode of the turn.
        fx_mode: The expected fx mode.
        set_mode: Whether the provider must call ``session/set_mode``.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "text", mode, system_prompt="Be brief."))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("sess-1")
    assert _log(tmp_path)[0] == {"argv": ["acp"], "provider": None, "secret": None}
    init = _calls(tmp_path, "initialize")[0]
    assert init["clientCapabilities"] == {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "terminal": False,
        "elicitation": {"form": {}},
    }
    new = _calls(tmp_path, "session/new")[0]
    assert new == {
        "cwd": str(tmp_path),
        "mcpServers": [
            {
                "type": "http",
                "name": "skynet",
                "url": "http://127.0.0.1:9/mcp",
                "headers": [{"name": "Authorization", "value": "Bearer tok-123"}],
            }
        ],
        "_meta": {"fx": {"profileMcpServers": True}},
    }
    writes = [(c["configId"], c["value"]) for c in _calls(tmp_path, "session/set_config_option")]
    if set_mode:
        assert writes == []
        assert _calls(tmp_path, "session/set_mode") == [{"sessionId": "sess-1", "modeId": fx_mode}]
    else:
        assert writes == [("mode", "ask")]
        assert not _calls(tmp_path, "session/set_mode")
    prompt = _calls(tmp_path, "session/prompt")[0]["prompt"]
    assert prompt == [
        {"type": "text", "text": "<instructions>\nBe brief.\n</instructions>\n\n<user_request>\nhi\n</user_request>"}
    ]


async def test_a_slash_command_reaches_fx_as_typed(tmp_path: Path, fake_fx: Path) -> None:
    """A slash command goes to fx with no instructions around it, so fx runs it as its own command (T3).

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        async for _event in session.run_turn(_config(tmp_path, "text", system_prompt="Be brief."), "/compact"):
            pass
    finally:
        await session.close()
    assert _calls(tmp_path, "session/prompt")[0]["prompt"] == [{"type": "text", "text": "/compact"}]


async def test_old_fx_auto_mode_is_code(tmp_path: Path, fake_fx: Path) -> None:
    """An fx that calls automatic review ``code`` gets ``code``; full access it lacks is an error.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    for mode in (ChatMode.AUTO, ChatMode.FULL_ACCESS):
        session = fx.FxChatSession(str(fake_fx))
        try:
            events = await _run(session, _config(tmp_path, "old", mode))
        finally:
            await session.close()
    assert _calls(tmp_path, "session/set_mode")[0]["modeId"] == "code"
    assert events[-1].stop_reason == "error"
    assert "full-access" in events[-1].error


async def test_text_reasoning_and_tool_events(tmp_path: Path, fake_fx: Path) -> None:
    """Session updates become chat events; other sessions' updates are dropped.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "text"))
    finally:
        await session.close()
    assert events == [
        ReasoningDelta("thinking"),
        TextDelta("Hello"),
        ToolStarted("t1", "Read a.txt", "Read a.txt", {"path": "a.txt"}, "file_read"),
        ToolFinished("t1", "file body"),
        ToolStarted("t2", "Run make", "Run make", {}, "command"),
        ToolFinished("t2", '{"exit": 2}', True),
        UsageUpdated(10),
        TurnCompleted("sess-1"),
    ]


@pytest.mark.parametrize(
    ("decision", "outcome", "stop"),
    [
        (ApprovalDecision.ACCEPT, {"outcome": "selected", "optionId": "yes"}, "end_turn"),
        (ApprovalDecision.ACCEPT_FOR_SESSION, {"outcome": "selected", "optionId": "always"}, "end_turn"),
        (ApprovalDecision.DECLINE, {"outcome": "selected", "optionId": "no"}, "end_turn"),
        (ApprovalDecision.CANCEL, {"outcome": "cancelled"}, "interrupted"),
    ],
)
async def test_approval_round_trip(
    tmp_path: Path, fake_fx: Path, decision: ApprovalDecision, outcome: dict[str, Any], stop: str
) -> None:
    """Each decision selects T3's option; ``CANCEL`` answers cancelled and cancels the turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        decision: The user's decision.
        outcome: The expected permission outcome that fx gets.
        stop: The expected stop reason of the turn.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "permission"), decision)
    finally:
        await session.close()
    approval = events[0]
    assert approval == ApprovalRequested(
        "perm-execute", "command", "rm -rf build", '{"command": "rm -rf build"}', {"command": "rm -rf build"}
    )
    assert _answers(tmp_path) == {"perm-execute": outcome}
    assert events[-1].stop_reason == stop
    assert bool(_calls(tmp_path, "session/cancel")) is (decision is ApprovalDecision.CANCEL)


def test_permission_outcome_fallbacks() -> None:
    """Session approval falls back to allow-once; a missing option answers cancelled."""
    once = [{"optionId": "a", "kind": "allow_once"}]
    assert fx.permission_outcome(once, ApprovalDecision.ACCEPT_FOR_SESSION) == {
        "outcome": {"outcome": "selected", "optionId": "a"}
    }
    assert fx.permission_outcome(once, ApprovalDecision.DECLINE) == {"outcome": {"outcome": "cancelled"}}


@pytest.mark.parametrize(
    ("mode", "asked"),
    [
        (ChatMode.SUPERVISED, ["edit", "execute", "fetch"]),
        (ChatMode.AUTO_ACCEPT_EDITS, ["edit", "execute", "fetch"]),
        (ChatMode.AUTO, ["read", "edit", "execute", "fetch"]),
        (ChatMode.FULL_ACCESS, []),
    ],
)
async def test_permission_policy_per_mode(tmp_path: Path, fake_fx: Path, mode: ChatMode, asked: list[str]) -> None:
    """Ask mode allows reads alone, auto mode asks for all, full access allows all (T3 ``fxPermissionDisposition``).

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        mode: The chat mode of the turn.
        asked: The kinds of tool calls that must ask the user.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "kinds", mode), ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    approvals = [event for event in events if isinstance(event, ApprovalRequested)]
    assert [event.request_id.removeprefix("perm-") for event in approvals] == asked
    kinds = {"read": "file_read", "edit": "file_change", "execute": "command", "fetch": "other"}
    assert [event.kind for event in approvals] == [kinds[kind] for kind in asked]
    assert all(answer == {"outcome": "selected", "optionId": "yes"} for answer in _answers(tmp_path).values())
    assert len(_answers(tmp_path)) == 4
    assert events[-1] == TurnCompleted("sess-1")


async def test_a_turn_with_no_tools_refuses_each_permission(tmp_path: Path, fake_fx: Path) -> None:
    """Full access allows nothing in such a turn, and fx does not load the user's own MCP servers.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "kinds", ChatMode.FULL_ACCESS, tools=False))
    finally:
        await session.close()
    assert not [event for event in events if isinstance(event, ApprovalRequested)]
    assert list(_answers(tmp_path).values()) == [{"outcome": "selected", "optionId": "no"}] * 4
    assert _calls(tmp_path, "session/new")[0]["_meta"] == {"fx": {"profileMcpServers": False}}
    assert "full-access" not in [call["modeId"] for call in _calls(tmp_path, "session/set_mode")]


async def test_interrupt(tmp_path: Path, fake_fx: Path) -> None:
    """``interrupt`` sends ``session/cancel`` and the turn ends interrupted.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "interrupt"), "hi"):
            events.append(event)
            if event == TextDelta("started"):
                await session.interrupt()
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("sess-1", "interrupted")
    assert _calls(tmp_path, "session/cancel") == [{"sessionId": "sess-1"}]


async def test_a_stop_during_the_setup_sends_no_prompt(tmp_path: Path, fake_fx: Path) -> None:
    """A Stop before the prompt goes out ends the turn with no prompt, so no tool runs after it.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    select_model = session._select_model

    async def stop_then_select(model: str) -> None:
        """Take the user's Stop while the setup runs.

        Args:
            model: The turn's model.
        """
        await session.interrupt()
        await select_model(model)

    session._select_model = stop_then_select  # type: ignore[method-assign]
    try:
        events = await asyncio.wait_for(_run(session, _config(tmp_path, "interrupt")), 10)
    finally:
        await session.close()
    assert events == [TurnCompleted("sess-1", "interrupted")]
    assert _calls(tmp_path, "session/prompt") == []


async def test_a_stop_ends_the_wait_for_the_command_list_at_once(
    tmp_path: Path, fake_fx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can stop the turn while it waits for fx's commands.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable, which sends no list.
        monkeypatch: Makes the wait much longer than the test.
    """
    monkeypatch.setattr(fx, "_COMMANDS_SECONDS", 600.0)
    session = fx.FxChatSession(str(fake_fx))
    waits = asyncio.Event()
    resolve = session._commands.resolve

    async def tell(prompt: str, seconds: float) -> tuple[str, Any]:
        """Tell the test when the turn starts to wait.

        Args:
            prompt: The message.
            seconds: The longest wait.

        Returns:
            As the real method.
        """
        waits.set()
        return await resolve(prompt, seconds)

    monkeypatch.setattr(session._commands, "resolve", tell)
    turn = asyncio.create_task(_run(session, _config(tmp_path, "text"), prompt="/deploy"))
    try:
        async with asyncio.timeout(20):
            await waits.wait()
            await session.interrupt()
            events = await turn
    finally:
        await session.close()
    assert events == [TurnCompleted("sess-1", "interrupted")]
    assert _calls(tmp_path, "session/prompt") == []


async def test_failed_prompt_ends_with_error(tmp_path: Path, fake_fx: Path) -> None:
    """A JSON-RPC error on ``session/prompt`` ends the turn with that error.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "error"))
    finally:
        await session.close()
    assert events[-1].stop_reason == "error"
    assert "model failed" in events[-1].error


_USED_UP = "API request failed · HTTP 429 · Provider: openai · insufficient_quota: You exceeded your quota."


@pytest.mark.parametrize(
    ("texts", "limited"),
    [
        ([_USED_UP], True),
        (["Looking. ", _USED_UP], True),
        (["HTTP 429: usage_limit_reached: The limit has been reached"], True),
        (["API request failed · HTTP 429 · Provider: openai · rate_limit_exceeded: Slow down."], False),
        ([_USED_UP, " This is how the message looks."], False),
        (["The API answered HTTP 429: insufficient_quota"], False),
    ],
)
async def test_the_failure_text_of_a_used_up_plan_is_a_usage_limit(
    tmp_path: Path, fake_fx: Path, texts: list[str], limited: bool
) -> None:
    """fx's own last text about a used-up plan ends the turn as a limit; other text is the answer.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        texts: The text chunks of the turn.
        limited: Whether the plan is used up.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "answer:" + json.dumps(texts)))
    finally:
        await session.close()
    shown = [event.text for event in events if isinstance(event, TextDelta)]
    if limited:
        assert shown == texts[:-1]
        assert events[-2:] == [UsageLimitReached(), TurnCompleted("sess-1", "error", texts[-1])]
    else:
        assert shown == texts
        assert events[-1] == TurnCompleted("sess-1")


async def test_a_message_to_a_subagent_ends_with_its_late_report(tmp_path: Path, fake_fx: Path) -> None:
    """The call stays open after "Sent to", and the subagent's report is its result.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "submessage"))
    finally:
        await session.close()
    ends = [event for event in events if isinstance(event, ToolFinished)]
    assert ends == [ToolFinished("s1", "All good", False)]
    assert events.index(TextDelta("waiting")) < events.index(ends[0])


async def test_crash_ends_turn_with_error(tmp_path: Path, fake_fx: Path) -> None:
    """A crash mid-turn ends the turn with an error that carries stderr.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "crash"))
    finally:
        await session.close()
    assert [event.stop_reason for event in events] == ["error"]
    assert "fx exploded" in events[-1].error


async def test_missing_binary_ends_turn_with_error(tmp_path: Path) -> None:
    """A missing binary ends the turn with an error, not an exception.

    Args:
        tmp_path: The test's temporary folder.
    """
    session = fx.FxChatSession(str(tmp_path / "nope"))
    events = await _run(session, _config(tmp_path, "text"))
    await session.close()
    assert [event.stop_reason for event in events] == ["error"]


async def test_close_kills_process_group(tmp_path: Path, fake_fx: Path) -> None:
    """``close`` stops fx and its children, and is safe twice.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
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


@pytest.mark.parametrize(("scenario", "method"), [("text", "session/load"), ("noload", "session/resume")])
async def test_resume_and_model(tmp_path: Path, fake_fx: Path, scenario: str, method: str) -> None:
    """A resume id loads the session (or resumes it); ``backend:model`` sets the backend, then the model.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        scenario: The fake fx scenario.
        method: The method that must load or resume the session.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, scenario, resume_id="old-id", model="google:gemini-4"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("old-id")
    loaded = _calls(tmp_path, method)[0]
    assert (loaded["sessionId"], loaded["mcpServers"][0]["name"]) == ("old-id", "skynet")
    assert not _calls(tmp_path, "session/new")
    writes = [(c["configId"], c["value"]) for c in _calls(tmp_path, "session/set_config_option")]
    assert writes[-2:] == [("provider", "google"), ("model", "gemini-4")]


@pytest.mark.parametrize("scenario", ["noresume", "loadfail"])
async def test_resume_failure_marks_resume_failed(tmp_path: Path, fake_fx: Path, scenario: str) -> None:
    """No load or resume support, or a failed load, ends the turn with ``resume_failed`` (T3 ``AcpRequestError``).

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        scenario: The fake fx scenario: no resume support, or a failed load.
    """
    session = fx.FxChatSession(str(fake_fx))
    retry_session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, scenario, resume_id="old-id"))
        retry = await _run(retry_session, _config(tmp_path, scenario))
    finally:
        await session.close()
        await retry_session.close()
    assert len(events) == 1
    assert (events[0].resume_id, events[0].stop_reason, events[0].resume_failed) == (None, "error", True)
    assert retry[-1] == TurnCompleted("sess-1")
    assert len(_calls(tmp_path, "session/new")) == 1


async def test_policy_allow_without_allow_option_cancels(tmp_path: Path, fake_fx: Path) -> None:
    """Full access with no allow option answers cancelled, as T3 does, and asks nobody.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "noallow", ChatMode.FULL_ACCESS))
    finally:
        await session.close()
    assert events == [TextDelta("cancelled"), TurnCompleted("sess-1")]


@pytest.mark.parametrize(
    ("scenario", "closed", "stop"),
    [("opentool", [], "end_turn"), ("opentool-hang", [ToolFinished("o1", "", True)], "interrupted")],
)
async def test_prompt_end_closes_only_commands_that_ended(
    tmp_path: Path, fake_fx: Path, scenario: str, closed: list[ToolFinished], stop: Literal["end_turn", "interrupted"]
) -> None:
    """A normal prompt end proves no command's end, but a Stop does.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        scenario: The fake fx scenario.
        closed: The expected ends of the open command.
        stop: The expected stop reason of the turn.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, scenario), "hi"):
            events.append(event)
            if event == TextDelta("started") and stop == "interrupted":
                await session.interrupt()
    finally:
        await session.close()
    assert [event for event in events if isinstance(event, ToolFinished)] == closed
    assert events[-1] == TurnCompleted("sess-1", stop)


async def test_cancelled_probe_kills_process_group(tmp_path: Path, fake_fx: Path) -> None:
    """A cancelled probe (``list_models`` past its deadline) kills the probe and its children.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    env = {"FAKE_FX_LOG": str(tmp_path / "log.jsonl"), "FAKE_FX_SLOW_PROBE": "1", "PATH": os.environ["PATH"]}
    probe = asyncio.create_task(session._probe(["status", "--json"], env, str(tmp_path)))
    deadline = time.monotonic() + 5
    log = tmp_path / "log.jsonl"
    while not (log.exists() and any("probe" in m for m in _log(tmp_path))) and time.monotonic() < deadline:  # noqa: ASYNC110
        await asyncio.sleep(0.05)
    probe.cancel()
    with pytest.raises(asyncio.CancelledError):
        await probe
    started = next(m for m in _log(tmp_path) if "probe" in m)
    deadline = time.monotonic() + 5
    for pid in (started["probe"], started["child"]):
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail(f"process {pid} outlived the cancelled probe")


async def test_same_backend_model(tmp_path: Path, fake_fx: Path) -> None:
    """A model on the current backend writes only the model.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        await _run(session, _config(tmp_path, "text", model="gateway:openai/gpt-6"))
    finally:
        await session.close()
    writes = [(c["configId"], c["value"]) for c in _calls(tmp_path, "session/set_config_option")]
    assert writes == [("mode", "ask"), ("model", "openai/gpt-6")]
    assert len(_calls(tmp_path, "session/new")) == 1
    assert len(_calls(tmp_path, "session/prompt")) == 1


async def test_list_models(fake_fx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``default`` comes first; then each signed-in backend's models, once each (T3 ``status.ts``).

    Args:
        fake_fx: The fake ``fx`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``fx._env`` so that the fake writes its log in ``tmp_path``.
    """
    monkeypatch.setattr(fx, "_env", lambda: {"FAKE_FX_LOG": str(tmp_path / "log.jsonl"), "PATH": os.environ["PATH"]})
    models = await fx.FxChatSession(str(fake_fx)).list_models()
    assert [(model.id, model.label) for model in models] == [
        ("default", "Default (anthropic/claude-sonnet-5.5)"),
        ("gateway:anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5 (Vercel AI Gateway)"),
        ("gateway:openai/gpt-6", "openai/gpt-6 (Vercel AI Gateway)"),
    ]
    probes = [(m["argv"], m["provider"]) for m in _log(tmp_path)]
    assert (["models", "--json"], "gateway") in probes
    assert all(provider != "google" for argv, provider in probes if argv == ["models", "--json"])
    assert fx.PROVIDER.provider_id == "fx"


@pytest.mark.parametrize(("auth", "signed_out"), [("missing", True), ("", False), ("oauth", False)])
async def test_list_models_says_when_nobody_is_signed_in(
    auth: str, signed_out: bool, fake_fx: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fx is signed out only when each backend says that its sign-in is missing.

    Args:
        auth: The sign-in that the fake's other backends report.
        signed_out: Whether the models say that nobody is signed in.
        fake_fx: The fake ``fx`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``fx._env``.
    """
    env = {"FAKE_FX_LOG": str(tmp_path / "log.jsonl"), "PATH": os.environ["PATH"], "FAKE_FX_AUTH": auth}
    monkeypatch.setattr(fx, "_env", lambda: env)
    assert isinstance(await fx.FxChatSession(str(fake_fx)).list_models(), SignedOutModels) is signed_out


async def test_plan_usage_tools_compaction_and_notices(tmp_path: Path, fake_fx: Path) -> None:
    """Plans, usage, streamed output, diffs, subagents, cancelled calls, compaction and notices map as in T3.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "features"))
    finally:
        await session.close()
    assert events[:2] == [
        PlanUpdated((PlanStep("Read", "completed"), PlanStep("Step 2", "in_progress"), PlanStep("Ship", "pending"))),
        UsageUpdated(1200, 200000, cost_usd=0.25),
    ]
    assert events[2:6] == [
        ToolStarted("c1", "make", "make", {}, "command"),
        ToolOutputDelta("c1", "a"),
        ToolOutputDelta("c1", "b"),
        ToolFinished("c1", "ab", True, exit_code=2),
    ]
    assert events[6] == ToolStarted("e1", "Edit", "Edit", {}, "file_change")
    edit = events[7]
    assert [(change.path, change.change) for change in edit.changes] == [("a.txt", "modify"), ("new.txt", "add")]
    assert "-x" in edit.changes[0].diff
    assert "+y" in edit.changes[0].diff
    assert events[8:] == [
        ToolStarted("s1", "subagent", "Find bugs", {"action": "run", "task": "Find bugs"}, "subagent"),
        TextDelta("Found tw…", parent_call_id="s1"),
        ToolFinished("s1", "Found tw…"),
        ToolStarted("k1", "mcp__docs__search", "search docs", {}, "mcp_tool", mcp_server="docs", mcp_tool="search"),
        ToolFinished("k1", "Cancelled", True),
        ContextCompacted("auto", "Summary"),
        Notice("error", "Context compaction failed: too big"),
        Notice("warning", "Slow down: rate limited"),
        TurnCompleted("sess-1"),
    ]


async def test_cancelled_steps_plan_updates_and_v2_patches(tmp_path: Path, fake_fx: Path) -> None:
    """A cancelled step drops, ``plan_update`` and ACP v2 ``changes``/``patch`` diffs map as in T3.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "plans"))
    finally:
        await session.close()
    patch = 'diff --git "a/a.txt" "b/a.txt"\n--- "a/a.txt"\n+++ "b/a.txt"\n@@ -1 +1 @@\n-x\n+y\n'
    assert events == [
        PlanUpdated((PlanStep("Read", "completed"), PlanStep("Ship", "pending"))),
        PlanUpdated((PlanStep("Step 1", "in_progress"),)),
        ProposedPlan("# Plan"),
        ProposedPlan("Plan file: file:///p.md"),
        PlanUpdated((PlanStep("Step 1", "in_progress"),), status="superseded"),
        ToolStarted("v2", "Patch", "Patch", {}, "file_change"),
        ToolFinished(
            "v2",
            "",
            False,
            (
                FileChange("a.txt", "modify", patch),
                FileChange("old.txt", "delete"),
                FileChange("b.txt", "move", old_path="c.txt"),
            ),
        ),
        TurnCompleted("sess-1"),
    ]


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        ('{"ok":true,"result":"done"}', (True, "done")),
        ('{"ok":false,"result":null}', (False, None)),
        ('{"ok":true,"result":"caf\\u00e9 is', (True, "café is…")),
        ('{"ok":true,"result":"x\\u00', (True, "x…")),
        ("plain", None),
    ],
)
def test_subagent_outcome(text: str, outcome: tuple[bool, str | None] | None) -> None:
    """Whole and clipped subagent replies parse as in T3 ``fxSubagentOutcome``.

    Args:
        text: The subagent reply text, whole or clipped.
        outcome: The expected parsed outcome, or ``None``.
    """
    assert fx.subagent_outcome(text) == outcome


def test_subagent_failure_and_cancel_detection() -> None:
    """A failed subagent falls back to fx's error envelope; fx's cancel shapes count as cancelled."""
    error = '{"error":{"code":"Cancelled","message":"Stopped"}}'
    update = {"content": [{"type": "content", "content": {"type": "text", "text": error}}]}
    assert fx.subagent_result(update, "failed") == ("Stopped", True)
    assert fx.subagent_result({"content": []}, "completed") == ("", False)
    assert fx.was_cancelled(update)
    indeterminate = {
        "exit_code": None,
        "signal": None,
        "timed_out": False,
        "termination_indeterminate": True,
    }
    assert fx.was_cancelled({"content": [], "command_result": indeterminate})
    clipped = {"content": [{"type": "content", "content": {"type": "text", "text": '{"error": {"mess'}}]}
    assert not fx.was_cancelled({**clipped, "command_result": indeterminate})
    assert fx.subagent_request({"action": "message", "agent": "rev", "message": "hi"}) == {
        "action": "message",
        "agent": "rev",
        "message": "hi",
    }
    assert fx.subagent_request({"action": "run"}) is None


_QUESTIONS = (
    InputQuestion("color", "Pick one", "Color", (InputOption("Red", "Red"), InputOption("Green", "Leafy"))),
    InputQuestion("count", "How many?", ""),
    InputQuestion("tags", "Pick one", "", (InputOption("a", "a"), InputOption("b", "b")), True),
    InputQuestion("ok", "Pick one", "", (InputOption("true", "Yes"), InputOption("false", "No"))),
    InputQuestion("size", "Pick one", "", (InputOption("s", "s"), InputOption("m", "m"))),
)


@pytest.mark.parametrize(
    ("answers", "response"),
    [
        (
            {"color": ["Green"], "count": ["3"], "tags": ["b", "a", "zz"], "ok": ["false"], "size": ["s"]},
            {"action": "accept", "content": {"color": "g", "count": 3, "tags": ["b", "a"], "ok": False, "size": "s"}},
        ),
        (
            {"color": ["Red"], "count": ["2"], "size": ["XL please"]},
            {"action": "accept", "content": {"color": "r", "count": 2, "size__other": "XL please"}},
        ),
        ({"color": ["Red"], "count": ["2.5"]}, {"action": "cancel"}),
        ({"color": ["Blue"], "count": ["2"]}, {"action": "cancel"}),
    ],
)
async def test_elicitation_round_trip(
    tmp_path: Path, fake_fx: Path, answers: dict[str, list[str]], response: dict[str, Any]
) -> None:
    """A form elicitation becomes questions; answers are typed by the schema, or the form is cancelled.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        answers: The user's answers by field.
        response: The expected elicitation response that fx gets.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "elicit"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert not await session.respond_input("unknown", {})
                taken = await session.respond_input(event.request_id, answers)
                assert taken == (response["action"] == "accept")
    finally:
        await session.close()
    assert events[0] == UserInputRequested("elicitation-el-1", _QUESTIONS)
    assert _answers_raw(tmp_path)["el-1"] == response
    assert events[-1] == TurnCompleted("sess-1")


async def test_unaskable_form_is_declined(tmp_path: Path, fake_fx: Path) -> None:
    """A form with a field T3 cannot ask is declined without asking the user.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "badform"))
    finally:
        await session.close()
    assert not any(isinstance(event, UserInputRequested) for event in events)
    assert _answers_raw(tmp_path)["el-2"] == {"action": "decline"}


def _answers_raw(tmp_path: Path) -> dict[str, Any]:
    """Return the client's raw results to the fake's requests.

    Args:
        tmp_path: The test's folder.

    Returns:
        The result for each request id.
    """
    return {m["id"]: m["result"] for m in _log(tmp_path) if "method" not in m and "result" in m}


async def test_steer_joins_the_running_turn(tmp_path: Path, fake_fx: Path) -> None:
    """``steer`` sends a ``session/prompt`` marked ``fx.steer``; the running turn takes it and ends once.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        assert not await session.steer("early")
        async for event in session.run_turn(_config(tmp_path, "interrupt"), "hi"):
            events.append(event)
            if event == TextDelta("started"):
                assert await session.steer("also this")
    finally:
        await session.close()
    assert events == [TextDelta("started"), TextDelta("steered"), TurnCompleted("sess-1")]
    steer = _calls(tmp_path, "session/prompt")[1]
    assert steer == {
        "sessionId": "sess-1",
        "prompt": [{"type": "text", "text": "also this"}],
        "_meta": {"fx": {"steer": True}},
    }


async def test_a_steer_fx_refuses_after_its_turn_ended_runs_as_a_plain_prompt(tmp_path: Path, fake_fx: Path) -> None:
    """fx refuses a steer with -32600 when its turn ended first; T3 sends the steer again with no ``_meta``.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "steerlate"), "hi"):
            events.append(event)
            if event == TextDelta("started"):
                assert await session.steer("also this")
    finally:
        await session.close()
    assert events == [TextDelta("started"), TextDelta("steered"), TurnCompleted("sess-1")]
    assert _calls(tmp_path, "session/prompt")[2] == {
        "sessionId": "sess-1",
        "prompt": [{"type": "text", "text": "also this"}],
    }


async def test_a_steer_refused_after_a_stop_ends_the_turn_as_interrupted(tmp_path: Path, fake_fx: Path) -> None:
    """A steer that fx refuses because a Stop cancelled the turn first leaves the turn interrupted, not failed.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "steercancel"), "hi"):
            events.append(event)
            if event == TextDelta("started"):
                steer = asyncio.create_task(session.steer("also this"))
                assert not (await asyncio.wait([steer], timeout=0.2))[0]
                await session.interrupt()
        assert await steer is False
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("sess-1", "interrupted")


@pytest.mark.parametrize(("scenario", "stop_reason"), [("steerexit", "error"), ("steererror", "end_turn")])
async def test_a_steer_that_fx_drops_goes_to_the_next_turn(
    scenario: str, stop_reason: str, tmp_path: Path, fake_fx: Path
) -> None:
    """An exit or a refusal before fx takes the steer gives ``False``; a refusal does not end the turn.

    Args:
        scenario: What the fake does with the steer.
        stop_reason: How the turn ends.
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    steers: list[asyncio.Task[bool]] = []
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, scenario), "hi"):
            events.append(event)
            if event == TextDelta("started"):
                steers.append(asyncio.create_task(session.steer("also this")))
        assert await steers[0] is False
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == stop_reason
    assert len(_calls(tmp_path, "session/prompt")) == 2


async def test_effort_and_attachments(tmp_path: Path, fake_fx: Path) -> None:
    """The composer's effort is written, an unknown one leaves the effort of fx; images go inline, files by path.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    image = tmp_path / "pic.png"
    image.write_bytes(b"png")
    notes = tmp_path / "notes.txt"
    notes.write_text("n")
    attachments = (Attachment(image, "pic.png", "image/png"), Attachment(notes, "notes.txt", "text/plain"))
    for config in (
        _config(tmp_path, "text", options=TurnOptions(effort="high"), attachments=attachments),
        _config(tmp_path, "text", options=TurnOptions(effort="ultra")),
    ):
        session = fx.FxChatSession(str(fake_fx))
        try:
            await _run(session, config)
        finally:
            await session.close()
    writes = [(c["configId"], c["value"]) for c in _calls(tmp_path, "session/set_config_option")]
    assert writes == [("effort", "high"), ("mode", "ask"), ("mode", "ask")]
    prompt = _calls(tmp_path, "session/prompt")[0]["prompt"]
    assert prompt == [
        {"type": "text", "text": f"hi\n\nAttached files:\n- notes.txt: {notes}"},
        {"type": "image", "mimeType": "image/png", "data": "cG5n"},
    ]


def test_capabilities() -> None:
    """The factory declares exactly what fx implements."""
    assert fx.PROVIDER.capabilities == {
        "attachments",
        "auto_review",
        "effort",
        "interrupt",
        "replay_rollback",
        "steer",
        "user_input",
    }
    assert fx.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


@pytest.mark.parametrize(
    ("prompt", "sent"),
    [
        ("/review", "/review"),
        ("hi", "<instructions>\nrules\n</instructions>\n\n<user_request>\nhi\n</user_request>"),
    ],
)
async def test_a_command_note_never_joins_the_command(tmp_path: Path, fake_fx: Path, prompt: str, sent: str) -> None:
    """The user sees that a command went without the note; other text has the note in its instructions block.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        prompt: The user's message.
        sent: The text that the CLI must get.
    """
    session = fx.FxChatSession(binary=str(fake_fx))
    try:
        config = _config(tmp_path, "text", system_prompt="rules", command_note="ask GPT" if prompt == "/review" else "")
        events = await _run(session, config, prompt=prompt)
    finally:
        await session.close()
    [call] = _calls(tmp_path, "session/prompt")
    assert call["prompt"][0]["text"] == sent
    assert (COMMAND_NOTE_REFUSED in events) == (prompt == "/review")


async def test_fx_gets_each_command_as_typed(tmp_path: Path, fake_fx: Path) -> None:
    """A command goes out unchanged with its arguments, and fx itself decides about a name outside its list."""
    session = fx.FxChatSession(str(fake_fx))
    config = _config(tmp_path, "text")
    config.env["FAKE_FX_COMMANDS"] = "compact deploy"
    try:
        events = await _run(session, config, prompt="/deploy prod")
        assert [row["name"] for e in events if isinstance(e, CommandsListed) for row in e.rows] == ["compact", "deploy"]
        events = await _run(session, config, prompt="/gone")
        assert events[-1] == TurnCompleted("sess-1")
    finally:
        await session.close()
    assert [call["prompt"] for call in _calls(tmp_path, "session/prompt")] == [
        [{"type": "text", "text": "/deploy prod"}],
        [{"type": "text", "text": "/gone"}],
    ]


async def test_the_instructions_go_once_per_session(tmp_path: Path, fake_fx: Path) -> None:
    """fx keeps the first prompt, so only a change or a compaction sends the instructions again.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    turns = [("text", "/review", "a"), ("text", "hi", "a"), ("text", "hi", "a"), ("text", "hi", "b"),
             ("features", "hi", "b"), ("text", "hi", "b"), ("text", "hi", "b")]  # fmt: skip
    for number, (scenario, prompt, rules) in enumerate(turns):
        session = fx.FxChatSession(str(fake_fx))
        resume_id = "sess-1" if number else None
        try:
            await _run(session, _config(tmp_path, scenario, system_prompt=rules, resume_id=resume_id), prompt=prompt)
        finally:
            await session.close()
    texts = [call["prompt"][0]["text"] for call in _calls(tmp_path, "session/prompt")]
    held = [text.split("\n")[1] if text.startswith("<instructions>") else "" for text in texts]
    assert held == ["", "a", "", "b", "", "b", ""]


async def test_a_title_of_fx_names_the_chat(tmp_path: Path, fake_fx: Path) -> None:
    """The title that fx gives its session reaches the chat, and a blank one does not.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
    """
    session = fx.FxChatSession(str(fake_fx))
    try:
        events = await _run(session, _config(tmp_path, "title"))
    finally:
        await session.close()
    assert [event for event in events if isinstance(event, SessionTitled)] == [SessionTitled("Fix the login")]


async def test_a_cancel_that_comes_with_the_answer_ends_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel in the same loop step as the answer still cancels the request.

    Args:
        monkeypatch: Replaces the write to the CLI.
    """
    session = fx.FxChatSession()
    monkeypatch.setattr(session, "_send", AsyncMock())
    request = asyncio.create_task(session._request("initialize", {}))
    await asyncio.sleep(0)
    (waiter,) = session._waiters.values()
    waiter.set_result({})
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


def test_a_form_never_goes_with_too_many_choices() -> None:
    """Picks above ``maxItems`` give no content, although the form does not require the field."""
    tags = {"type": "array", "maxItems": 2, "items": {"type": "string", "enum": ["a", "b", "c"]}}
    form = fx.parse_form({"type": "object", "properties": {"tags": tags}}, "Pick")
    assert form is not None
    assert form.questions[0].max_selections == 2
    assert form.content({"tags": ["a", "b", "c"]}) is None
    assert form.content({"tags": ["a", "b"]}) == {"tags": ["a", "b"]}
    assert form.content({}) == {}


async def test_the_oldest_held_instructions_go(tmp_path: Path, fake_fx: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app can run for weeks, so the list of sessions has a limit.

    Args:
        tmp_path: The test's temporary folder.
        fake_fx: The fake ``fx`` executable.
        monkeypatch: Sets the limit.
    """
    monkeypatch.setattr(fx, "_MAX_INSTRUCTED", 1)
    monkeypatch.setattr(fx, "_INSTRUCTED", OrderedDict({"older": "a"}))
    session = fx.FxChatSession(str(fake_fx))
    try:
        await _run(session, _config(tmp_path, "text", system_prompt="b"), prompt="hi")
    finally:
        await session.close()
    assert fx._INSTRUCTED == {"sess-1": "b"}
