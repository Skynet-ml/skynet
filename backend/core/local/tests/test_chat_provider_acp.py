"""Test the ACP chat providers against a fake ACP agent spoken to over stdio.

The fake agent replays the ACP wire format that T3 Code's ACP runtime and its
tests use: ``initialize``, ``session/new``, ``session/load``,
``session/resume``, ``session/set_config_option``, ``session/set_model``,
``session/prompt`` with ``session/update`` notifications,
``session/request_permission`` and ``session/cancel``. It logs every message
it receives, so the tests check the real requests, not a copy of the client.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import subprocess
import sys
import tarfile
import threading
from collections import OrderedDict
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock

import httpx
import pytest

from core.config import settings
from core.local import cli_commands, cli_settings
from core.local.chat_providers import acp, acp_registry, antigravity, copilot, kiro
from core.local.chat_providers.acp import (
    AcpChatProvider,
    AcpProviderFactory,
    acp_disposition,
    bridge_entry,
    changed_paths,
    http_entry,
    session_models,
    stays_in_workspace,
    tool_changes,
)
from core.local.chat_providers.base import (
    COMMAND_LIST_MISSING,
    COMMAND_NOTE_REFUSED,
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
    ProviderModel,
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
from core.platform_compat import IS_WINDOWS


class _PlainChatProvider(AcpChatProvider):
    """A generic ACP flavor with no session mode, for the tests of the shared ACP behavior."""

    provider_id = "plain-acp"
    binary = "plain-acp"


_PLAIN = AcpProviderFactory(_PlainChatProvider, "Plain ACP")

_FAKE_AGENT = r"""
import json, os, subprocess, sys, threading, time

log = open(os.environ["FAKE_LOG"], "a")
log.write(json.dumps({"argv": sys.argv[1:]}) + "\n")
log.flush()
caps = json.loads(os.environ.get("FAKE_CAPS", "{}"))
options = json.loads(os.environ.get("FAKE_OPTIONS", "[]"))
models = json.loads(os.environ.get("FAKE_MODELS", "null"))
late = json.loads(os.environ.get("FAKE_LATE_OPTIONS", "null"))
modes = json.loads(os.environ.get("FAKE_MODES", "null"))
info = json.loads(os.environ.get("FAKE_AGENT_INFO", "null"))
commands = json.loads(os.environ.get("FAKE_COMMANDS", "null"))
# The replies to "session/list" by cursor.
pages = json.loads(os.environ.get("FAKE_PAGES", "{}"))
history = json.loads(os.environ.get("FAKE_HISTORY", "[]"))
state = {}


def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def update(payload, meta=None):
    params = {"sessionId": "s1", "update": payload}
    if meta:
        params["_meta"] = meta
    send({"method": "session/update", "params": params})


def end_later():
    # The open command of "open-tool" ends when the test writes the file.
    while not os.path.exists(os.environ["FAKE_LOG"] + ".next"):
        time.sleep(0.02)
    if state.get("ask_late"):
        permission("execute", "Run rm", {"command": "rm x"})
        return
    update({"sessionUpdate": "tool_call_update", "toolCallId": "o1", "status": "completed",
            "rawOutput": {"exitCode": 0}})


def chunk(kind, text):
    update({"sessionUpdate": kind, "content": {"type": "text", "text": text}})


def permission(kind, title, raw, locations=None):
    tool = {"toolCallId": "t9", "kind": kind, "title": title, "rawInput": raw}
    if locations:
        tool["locations"] = [{"path": path} for path in locations]
    send({"id": "perm-1", "method": "session/request_permission", "params": {
        "sessionId": "s1",
        "toolCall": tool,
        "options": [
            {"optionId": "once", "name": "Allow", "kind": "allow_once"},
            {"optionId": "always", "name": "Always", "kind": "allow_always"},
            {"optionId": "no", "name": "Reject", "kind": "reject_once"},
        ],
    }})


for line in sys.stdin:
    message = json.loads(line)
    log.write(json.dumps(message) + "\n")
    log.flush()
    method, params, rpc_id = message.get("method"), message.get("params", {}), message.get("id")
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": caps, "authMethods": []}
        if info is not None:
            result["agentInfo"] = info
        send({"id": rpc_id, "result": result})
    elif method == "authenticate":
        send({"id": rpc_id, "result": {}})
    elif method == "session/new" and "FAKE_NEW_ERROR" in os.environ:
        send({"id": rpc_id, "error": {"code": int(os.environ["FAKE_NEW_ERROR"]), "message": "no session"}})
    elif method == "session/new":
        result = {"sessionId": "s1", "configOptions": options}
        if models is not None:
            result["models"] = models
        if modes is not None:
            result["modes"] = modes
        send({"id": rpc_id, "result": result})
        if commands is not None:
            update({"sessionUpdate": "available_commands_update", "availableCommands": commands})
        if late is not None:
            options = options + late
            update({"sessionUpdate": "config_option_update", "configOptions": options})
    elif method in ("session/load", "session/resume") and os.environ.get("FAKE_LOAD_FAIL"):
        send({"id": rpc_id, "error": {"code": -32002, "message": "session not found"}})
    elif method in ("session/load", "session/resume"):
        if method == "session/load":
            chunk("agent_message_chunk", "old history")
            for kind, text in history:
                chunk(kind, text)
        loaded = {"configOptions": options}
        if modes is not None:
            loaded["modes"] = modes
        send({"id": rpc_id, "result": loaded})
        if commands is not None:
            update({"sessionUpdate": "available_commands_update", "availableCommands": commands})
    elif method == "session/set_config_option" and params["value"] == os.environ.get("FAKE_SILENT_VALUE"):
        pass
    elif method == "session/set_config_option":
        for option in options:
            if option["id"] == params["configId"]:
                option["currentValue"] = params["value"]
        send({"id": rpc_id, "result": {"configOptions": options}})
    elif method == "session/list":
        send({"id": rpc_id, "result": pages[params.get("cursor", "")]})
    elif method == "session/fork" and os.environ.get("FAKE_LOAD_FAIL"):
        send({"id": rpc_id, "error": {"code": -32002, "message": "session not found"}})
    elif method == "session/fork":
        send({"id": rpc_id, "result": {"sessionId": "s1", "configOptions": options}})
    elif method in ("session/set_model", "session/set_mode"):
        send({"id": rpc_id, "result": {}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        if "<user_request>\napprove " in text:
            text = text.split("<user_request>\n")[1].split("\n</user_request>")[0]
        state["prompt"] = rpc_id
        if text == "hello":
            chunk("agent_thought_chunk", "thinking")
            chunk("agent_message_chunk", "hi ")
            update({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "ls", "kind": "execute",
                    "status": "pending", "rawInput": {"command": "ls"}})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                    "content": [{"type": "content", "content": {"type": "text", "text": "a.txt"}}]})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "t2", "title": "edit", "kind": "edit",
                    "status": "failed", "rawOutput": {"error": "denied"}})
            update({"sessionUpdate": "plan", "entries": []})
            chunk("agent_message_chunk", "there")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text.startswith("script "):
            script = json.loads(text[len("script "):])
            state["script"] = True
            for session, payload in script["updates"]:
                send({"method": "session/update", "params": {"sessionId": session, "update": payload}})
            send({"id": "perm-1", "method": "session/request_permission", "params": {
                "sessionId": "s1", "toolCall": script["toolCall"], "options": script.get("options", [
                    {"optionId": "once", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "no", "name": "Reject", "kind": "reject_once"},
                ])}})
        elif text.startswith(("approve", "/approve")):
            _, kind, *paths = text.split()
            permission(kind, "Run ls" if kind == "execute" else "Edit", {"command": "ls"}, paths)
        elif text == "open-work":
            update({"sessionUpdate": "subagent_update", "sessionId": "c1", "title": "Explore",
                    "state": {"state": "running"}})
            update({"sessionUpdate": "tool_call", "toolCallId": "o1", "title": "ls", "kind": "execute",
                    "status": "in_progress", "rawInput": {"command": "ls"}})
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text.startswith("open-tool"):
            update({"sessionUpdate": "tool_call", "toolCallId": "o1", "title": "ls", "kind": "execute",
                    "status": "in_progress", "rawInput": {"command": "ls"}})
            if text == "open-tool-code":
                update({"sessionUpdate": "tool_call_update", "toolCallId": "o1", "rawOutput": {"exitCode": 3}})
            chunk("agent_message_chunk", "working")
            if text != "open-tool-hang":
                send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
            if text in ("open-tool", "open-tool-ask"):
                state["ask_late"] = text == "open-tool-ask"
                threading.Thread(target=end_later, daemon=True).start()
        elif text == "hang":
            child = subprocess.Popen(["sleep", "60"])
            log.write(json.dumps({"child": child.pid}) + "\n")
            log.flush()
            chunk("agent_message_chunk", "working")
        elif text == "kimi-fail":
            wire = os.path.join(os.environ["KIMI_CODE_HOME"], "sessions", "ws", "s1", "agents", "main", "wire.jsonl")
            os.makedirs(os.path.dirname(wire), exist_ok=True)
            with open(wire, "a") as out:
                out.write(json.dumps({"type": "turn.ended", "agentId": "main", "reason": "failed",
                                      "error": {"code": "provider.rate_limit", "message": "rate limited"}}) + "\n")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "devin":
            update({"sessionUpdate": "tool_call", "toolCallId": "d1", "title": "Tool", "kind": "search",
                    "status": "pending", "_meta": {"cognition.ai/inferenceToolName": "grep"}})
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "sub "},
                    "_meta": {"cognition.ai/subagent_context": {"parentAgentId": "child-1"}}})
            chunk("agent_message_chunk", "main")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text.startswith("devin-term"):
            state["create"] = lambda rpc: send({"id": rpc, "method": "terminal/create", "params": {
                "sessionId": "s1", "command": "echo hi | tr h H; sleep 0.1"}})
            state["ask"] = text == "devin-term ask"
            update({"sessionUpdate": "tool_call", "toolCallId": "d1", "title": "Run", "kind": "execute",
                    "status": "in_progress"})
            state["create"]("create-1")
        elif text == "features":
            update({"sessionUpdate": "plan_update", "plan": {"planId": "p1", "type": "items",
                    "entries": [{"content": "Read", "status": "completed"}, {"content": "", "status": "inProgress"}]}})
            update({"sessionUpdate": "usage_update", "used": 120, "size": 1000,
                    "cost": {"amount": 0.5, "currency": "usd"}})
            update({"sessionUpdate": "notice", "severity": "warning", "title": "Slow", "description": "retrying"})
            update({"sessionUpdate": "compaction_update", "status": "completed",
                    "summary": [{"type": "text", "text": "short"}]})
            update({"sessionUpdate": "subagent_update", "sessionId": "c1", "title": "Explore",
                    "description": "look", "state": {"state": "running"}})
            send({"method": "session/update", "params": {"sessionId": "c1", "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "child"}}}})
            update({"sessionUpdate": "subagent_update", "sessionId": "c1", "state": {"state": "completed",
                    "stopReason": "end_turn"}})
            update({"sessionUpdate": "tool_call", "toolCallId": "t3", "title": "sh", "kind": "execute",
                    "status": "in_progress", "content": [{"type": "content", "content": {"type": "text", "text": "a"}}]})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "t3", "content": [
                {"type": "content", "content": {"type": "text", "text": "a"}},
                {"type": "content", "content": {"type": "text", "text": "b"}}]})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "t3", "status": "completed",
                    "rawOutput": {"exitCode": 2}})
            update({"sessionUpdate": "tool_call", "toolCallId": "t4", "title": "write", "kind": "edit",
                    "status": "completed", "content": [{"type": "diff", "path": "n.txt", "oldText": None,
                                                        "newText": "x\n"}]})
            update({"sessionUpdate": "plan_update", "plan": {"planId": "p2", "type": "markdown", "content": "# P"}})
            update({"sessionUpdate": "plan_removed", "planId": "unknown"})
            update({"sessionUpdate": "plan_removed", "planId": " p1 "})
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "ask":
            send({"id": "elic-1", "method": "session/elicitation", "params": {
                "sessionId": "s1", "mode": "form", "message": "Pick",
                "requestedSchema": {"type": "object", "required": ["color"], "properties": {
                    "color": {"type": "string", "enum": ["red", "blue"]},
                    "count": {"type": "integer", "title": "Count"}}}}})
        elif "steer-first" in text:
            state["first"] = rpc_id
            chunk("agent_message_chunk", "started")
        elif text == "steer-exit":
            sys.exit(3)
        elif text == "steer-error":
            send({"id": rpc_id, "error": {"code": -32000, "message": "busy"}})
            time.sleep(0.2)
            send({"id": state.pop("first"), "result": {"stopReason": "end_turn"}})
        elif text == "steer-unread":
            state["second"] = rpc_id
        elif "steer-second" in text:
            send({"id": state.pop("first"), "result": {"stopReason": "end_turn"}})
            chunk("agent_message_chunk", "steered")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text.startswith(("<skynet_instructions>", "<conversation>", "hello\n\n", "/", "$style")):
            chunk("agent_message_chunk", "1. Do it")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "devin-sub":
            update({"sessionUpdate": "tool_call", "toolCallId": "d2", "title": "Task", "kind": "other",
                    "status": "in_progress", "_meta": {"cognition.ai/subagent_started": {"agentId": "a1"}}})
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "sub"},
                    "_meta": {"cognition.ai/subagent_context": {"parentAgentId": "a1"}}})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "d2", "status": "completed", "_meta": {
                "cognition.ai/subagent_completed": {"agentId": "a1", "success": False, "summary": "no"}}})
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "copilot-sub":
            def event(kind, data, agent=None):
                params = {"sessionId": "s1", "type": kind, "data": data}
                if agent:
                    params["agentId"] = agent
                send({"method": "github.com/copilot/sessionEvent", "params": params})
            update({"sessionUpdate": "tool_call", "toolCallId": "k1", "title": "task", "kind": "other",
                    "status": "in_progress", "rawInput": {"agent_type": "explore", "prompt": "look"}})
            event("subagent.started", {"toolCallId": "k1"}, "a1")
            event("assistant.message_delta", {"deltaContent": "sub"}, "a1")
            chunk("agent_message_chunk", "sub")
            update({"sessionUpdate": "tool_call", "toolCallId": "k2", "title": "ls", "kind": "execute",
                    "status": "completed", "_meta": {"github.com/copilot": {"agentId": "a1"}}})
            event("subagent.completed", {"toolCallId": "k1"}, "a1")
            # T3 finishSubagent ends the foreground task at subagent.completed, so this result is dropped.
            update({"sessionUpdate": "tool_call_update", "toolCallId": "k1", "status": "completed",
                    "rawOutput": {"content": "lost result"}})
            event("assistant.message_delta", {"deltaContent": "other"})
            chunk("agent_message_chunk", "main")
            send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "copilot-more":
            def event(kind, data, agent=None):
                params = {"sessionId": "s1", "type": kind, "data": data}
                if agent:
                    params["agentId"] = agent
                send({"method": "github.com/copilot/sessionEvent", "params": params})
            event("assistant.idle", {})
            event("assistant.turn_start", {})
            event("tool.execution_start", {"toolCallId": "m1", "mcpServerName": "github", "mcpToolName": "find"})
            update({"sessionUpdate": "tool_call", "toolCallId": "m1", "title": "github-find", "kind": "read",
                    "status": "completed"})
            event("tool.execution_start", {"toolCallId": "g1", "toolName": "grep"})
            update({"sessionUpdate": "tool_call", "toolCallId": "g1", "title": "grep", "kind": "read",
                    "status": "completed"})
            update({"sessionUpdate": "tool_call", "toolCallId": "b1", "title": "task", "kind": "other",
                    "status": "completed", "rawInput": {"agent_type": "explore", "prompt": "p", "mode": "background"},
                    "content": [{"type": "content", "content": {"type": "text", "text": "launched"}}]})
            event("session.compaction_complete", {"success": True}, "a1")
            event("session.compaction_complete", {"success": False})
            event("session.compaction_complete", {"success": True, "outcome": "applied"})
            event("subagent.failed", {"toolCallId": "b1", "error": "boom"}, "a2")
            chunk("agent_message_chunk", "done")
            # Copilot holds the prompt open while an attached async shell runs; the idle ends the turn.
            event("assistant.idle", {})
        elif text.startswith("fail "):
            failure = json.loads(text[5:])
            for data in failure.get("events", []):
                send({"method": "github.com/copilot/sessionEvent",
                      "params": {"sessionId": "s1", "type": "session.error", "data": data}})
            if "error" in failure:
                send({"id": rpc_id, "error": failure["error"]})
            else:
                send({"id": rpc_id, "result": {"stopReason": "end_turn"}})
        elif text == "vibe-limit":
            send({"method": "_session/retrying", "params": {"sessionId": "s1", "category": "rate_limited",
                                                            "detail": "backing off"}})
            send({"id": rpc_id, "error": {"code": -31001, "message": "Rate limited"}})
        elif text == "glm-usage":
            send({"id": rpc_id, "result": {"stopReason": "end_turn",
                                           "usage": {"inputTokens": 10, "cachedReadTokens": 4, "outputTokens": 5}}})
        elif text == "crash":
            sys.stderr.write("boom: agent failed\n")
            sys.stderr.flush()
            sys.exit(3)
    elif method == "_session/steer":
        steer = params["message"]
        if steer == "steer-refused":
            send({"id": rpc_id, "result": {"queued": False}})
            continue
        def info(kind):
            update({"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, "messageId": "steer-1"}}})
        if steer == "steer-early":
            info("steering_injected")
        send({"id": rpc_id, "result": {"queued": True, "messageId": "steer-1"}})
        if steer == "steer-exit":
            sys.exit(3)
        if steer == "steer-slow":
            continue
        if steer == "steer-read":
            info("steering_injected")
        if steer != "steer-late":
            for piece in ("a [ST", "OP] b", " [STEER", "ING steer-1: do", "ne] c"):
                chunk("agent_message_chunk", piece)
        send({"id": state.pop("first"), "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        for key in ("prompt", "second"):
            if key in state:
                send({"id": state.pop(key), "result": {"stopReason": "cancelled"}})
    elif method is None and rpc_id == "elic-1":
        chunk("agent_message_chunk", json.dumps(message["result"], sort_keys=True))
        # A cancelled question waits for ``session/cancel``, so the test sees the cancel before close().
        if message["result"].get("action") != "cancel":
            send({"id": state.pop("prompt"), "result": {"stopReason": "end_turn"}})
    elif method is None and str(rpc_id).startswith("create-"):
        if "error" in message:
            if state.pop("ask", False):
                permission("execute", "Run", {"command": "echo"})
            else:
                send({"id": state.pop("prompt"), "result": {"stopReason": "end_turn"}})
            continue
        terminal = {"sessionId": "s1", "terminalId": message["result"]["terminalId"]}
        update({"sessionUpdate": "tool_call_update", "toolCallId": "d1",
                "content": [{"type": "terminal", "terminalId": terminal["terminalId"]}]})
        send({"id": "wait", "method": "terminal/wait_for_exit", "params": terminal})
        state["terminal"] = terminal
    elif method is None and rpc_id == "wait":
        send({"id": "release", "method": "terminal/release", "params": state["terminal"]})
    elif method is None and rpc_id == "release":
        update({"sessionUpdate": "tool_call_update", "toolCallId": "d1", "status": "completed"})
        # One approval opens one command.
        state["create"]("create-2") if state.pop("again", False) else send(
            {"id": state.pop("prompt"), "result": {"stopReason": "end_turn"}})
    elif method is None and rpc_id == "perm-1" and "create" in state:
        state["again"] = True
        state["create"]("create-3")
    elif method is None and rpc_id == "perm-1":
        outcome = message["result"]["outcome"]
        if outcome["outcome"] == "selected":
            chunk("agent_message_chunk", "chose " + outcome["optionId"])
            if state.get("ask_late"):
                update({"sessionUpdate": "usage_update", "used": 5, "size": 10})
                continue
            send({"id": state.pop("prompt"), "result": {"stopReason": "end_turn"}})
        elif state.pop("script", False):
            chunk("agent_message_chunk", "chose nothing")
            send({"id": state.pop("prompt"), "result": {"stopReason": "end_turn"}})
"""

_MODE_OPTION = {
    "id": "mode",
    "name": "Mode",
    "category": "mode",
    "type": "select",
    "currentValue": "default",
    "options": [{"value": value, "name": value} for value in ("default", "accept-edits", "auto", "plan")],
}
_MODEL_OPTION = {
    "id": "model",
    "name": "Model",
    "category": "model",
    "type": "select",
    "currentValue": "m1",
    "options": [{"group": "g", "name": "G", "options": [{"value": "m1", "name": "M1"}, {"value": "m2", "name": "M2"}]}],
}
_AUTOPILOT_OPTION = {
    "id": "autopilot",
    "name": "Autopilot",
    "type": "select",
    "currentValue": "on",
    "options": [{"value": "on", "name": "On"}, {"value": "off", "name": "Off"}],
}


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the fake ACP agent and point its log and HOME into ``tmp_path``.

    Args:
        tmp_path: The test folder.
        monkeypatch: The pytest monkeypatch.

    Returns:
        The executable fake agent.
    """
    script = tmp_path / "fake-acp"
    script.write_text(f"#!{sys.executable}\n{_FAKE_AGENT}")
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(antigravity.settings, "local_state_dir", str(tmp_path / "state"))
    # launch_env passes only allow-listed variables, so the fake's settings travel in session env.
    return script


@pytest.fixture(autouse=True)
def _no_memories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the sessions of other tests, because each fake session has the same id.

    Args:
        monkeypatch: Replaces the records.
    """
    monkeypatch.setattr(acp, "_MEMORIES", OrderedDict())


@pytest.fixture
def no_command_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait for the command list, for a test whose fake agent sends none.

    Args:
        monkeypatch: Replaces the limit.
    """
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 0.0)


def _fake_env(**values: Any) -> dict[str, str]:
    """Build the session env that configures the fake agent.

    Args:
        **values: ``caps``, ``options``, ``models``, ``commands`` or ``late_options``.

    Returns:
        The env for ``SessionConfig.env``.
    """
    env = {"FAKE_LOG": os.environ["FAKE_LOG"]}
    for key, value in values.items():
        env[f"FAKE_{key.upper()}"] = json.dumps(value)
    return env


def _config(tmp_path: Path, mode: ChatMode = ChatMode.SUPERVISED, **kwargs: Any) -> SessionConfig:
    """Build a session config in ``tmp_path/work``.

    Args:
        tmp_path: The test folder.
        mode: The chat mode.
        **kwargs: Overrides, plus ``env`` for the fake agent.

    Returns:
        The config.
    """
    cwd = tmp_path / "work"
    cwd.mkdir(exist_ok=True)
    values: dict[str, Any] = {
        "model": "",
        "cwd": cwd,
        "mode": mode,
        "mcp": McpEndpoint("skynet", "http://127.0.0.1:9/mcp", "tok"),
    }
    values.update(kwargs)
    return SessionConfig(**values)


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read every message the fake agent received.

    Args:
        tmp_path: The test folder.

    Returns:
        The logged entries.
    """
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]


def _requests(tmp_path: Path, method: str) -> list[dict[str, Any]]:
    """Return the params of every logged message of a method.

    Args:
        tmp_path: The test folder.
        method: The method.

    Returns:
        The params.
    """
    return [entry.get("params", {}) for entry in _log(tmp_path) if entry.get("method") == method]


async def _turn(
    provider: AcpChatProvider, config: SessionConfig, prompt: str, answer: ApprovalDecision | None = None
) -> list[Any]:
    """Run one turn and collect its events, answering one approval.

    Args:
        provider: The provider.
        config: The session config.
        prompt: The prompt.
        answer: The answer to an ``ApprovalRequested`` event.

    Returns:
        The events.
    """
    events = []
    async for event in provider.run_turn(config, prompt):
        events.append(event)
        if isinstance(event, ApprovalRequested) and answer is not None:
            await provider.respond(event.request_id, answer)
    return events


@pytest.mark.parametrize(
    ("factory", "args"),
    [
        (antigravity.PROVIDER, ["acp", "--gemini-dir", None, "--app-data-dir", "antigravity-acp", "--log-file", None]),
        (kiro.PROVIDER, ["acp", "--agent-engine=v3", "--auth-method=cli"]),
        (copilot.PROVIDER, ["--acp"]),
    ],
)
async def test_launch_args_and_text_reasoning_tool_events(factory, args, agent: Path, tmp_path: Path) -> None:
    """Each flavor starts its CLI with T3's arguments and maps the session updates.

    Args:
        factory: The provider factory of the flavor.
        args: The expected CLI arguments; ``None`` matches any value.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = factory.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "hello")
    finally:
        await provider.close()
    argv = _log(tmp_path)[0]["argv"]
    assert [a for a, b in zip(argv, args, strict=True) if b is not None] == [b for b in args if b is not None]
    assert events == [
        ReasoningDelta("thinking"),
        TextDelta("hi "),
        ToolStarted("t1", "execute", "ls", {"command": "ls"}, kind="command"),
        ToolFinished("t1", "a.txt"),
        ToolStarted("t2", "edit", "edit", {}, kind="file_change"),
        ToolFinished("t2", '{"error": "denied"}', True),
        PlanUpdated(()),
        TextDelta("there"),
        TurnCompleted("s1"),
    ]
    initialize = _requests(tmp_path, "initialize")[0]
    assert initialize["clientCapabilities"]["fs"] == {"readTextFile": False, "writeTextFile": False}


async def test_antigravity_profile_auth_meta_and_http_mcp(agent: Path, tmp_path: Path) -> None:
    """agy runs on a private profile, signs in, appends the system prompt and gets HTTP MCP.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    gemini_home = tmp_path / "home" / ".gemini"
    gemini_home.mkdir(parents=True)
    (gemini_home / "GEMINI.md").write_text("rules")
    caps = {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    try:
        await _turn(provider, _config(tmp_path, system_prompt="be brief", env=_fake_env(caps=caps)), "hello")
    finally:
        await provider.close()
    profile = tmp_path / "state" / "chat-providers" / "antigravity"
    assert _log(tmp_path)[0]["argv"][2] == str(profile)
    assert (profile / "GEMINI.md").resolve() == (gemini_home / "GEMINI.md").resolve()
    assert oct(profile.stat().st_mode & 0o777) == "0o700"
    assert _requests(tmp_path, "authenticate") == [{"methodId": "oauth-personal"}]
    new = _requests(tmp_path, "session/new")[0]
    assert new["_meta"] == {"antigravity": {"systemPrompt": {"append": "be brief"}}}
    assert new["mcpServers"] == [
        {
            "type": "http",
            "name": "skynet",
            "url": "http://127.0.0.1:9/mcp",
            "headers": [{"name": "Authorization", "value": "Bearer tok"}],
        }
    ]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (ChatMode.SUPERVISED, []),
        (ChatMode.AUTO_ACCEPT_EDITS, []),
        (ChatMode.AUTO, ["auto"]),
        (ChatMode.FULL_ACCESS, []),
    ],
)
async def test_antigravity_mode_option(mode: ChatMode, expected: list[str], agent: Path, tmp_path: Path) -> None:
    """agy only takes ``auto``; every other mode stays ``default`` (T3 ``antigravityPermissionMode``).

    Args:
        mode: The chat mode of the turn.
        expected: The ``mode`` values that the provider must set.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    try:
        await _turn(provider, _config(tmp_path, mode, env=_fake_env(options=[_MODE_OPTION])), "hello")
    finally:
        await provider.close()
    sets = [p["value"] for p in _requests(tmp_path, "session/set_config_option") if p["configId"] == "mode"]
    assert sets == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (ChatMode.SUPERVISED, ["off"]),
        (ChatMode.AUTO_ACCEPT_EDITS, ["off"]),
        (ChatMode.AUTO, ["off"]),
        (ChatMode.FULL_ACCESS, []),
    ],
)
async def test_kiro_autopilot_hooks_late_model_and_bridge(
    mode: ChatMode, expected: list[str], agent: Path, tmp_path: Path
) -> None:
    """Kiro runs autopilot only in Full access, waits for its late model option and gets the stdio bridge.

    Args:
        mode: The chat mode of the turn.
        expected: The ``autopilot`` values that the provider must set.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    env = _fake_env(options=[_AUTOPILOT_OPTION], late_options=[_MODEL_OPTION])
    provider = kiro.PROVIDER.create()
    provider._binary = str(agent)
    try:
        await _turn(provider, _config(tmp_path, mode, model="m2", env=env), "hello")
    finally:
        await provider.close()
    sets = _requests(tmp_path, "session/set_config_option")
    assert [p["value"] for p in sets if p["configId"] == "autopilot"] == expected
    assert [p["value"] for p in sets if p["configId"] == "model"] == ["m2"]
    capabilities = _requests(tmp_path, "initialize")[0]["clientCapabilities"]
    assert capabilities["_meta"] == {"kiro": {"hooks": {"enabled": True, "v2": True}}}
    server = _requests(tmp_path, "session/new")[0]["mcpServers"][0]
    assert server["command"] == sys.executable
    assert server["args"][-2:] == ["core.local.chat_providers.acp", "mcp-bridge"]


async def test_copilot_always_sets_model_and_skips_unknown_model(agent: Path, tmp_path: Path) -> None:
    """Copilot sets an offered model even when it looks current; an unknown model is skipped.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    models = {"currentModelId": "gpt", "availableModels": [{"modelId": "gpt", "name": "GPT"}]}
    for model in ("gpt", "missing"):
        provider = copilot.PROVIDER.create()
        provider._binary = str(agent)
        try:
            events = await _turn(provider, _config(tmp_path, model=model, env=_fake_env(models=models)), "hello")
        finally:
            await provider.close()
        assert events[-1] == TurnCompleted("s1")
    assert _requests(tmp_path, "session/set_model") == [{"sessionId": "s1", "modelId": "gpt"}]
    assert _requests(tmp_path, "session/new")[0]["mcpServers"][0]["type"] == "http"


async def test_a_run_stops_when_the_agent_does_not_offer_the_chosen_model(agent: Path, tmp_path: Path) -> None:
    """A turn of an optimization run never works with another model than the user chose.

    With no choice, the run sends the word ``default`` and the agent keeps its own model.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    models = {"currentModelId": "gpt", "availableModels": [{"modelId": "gpt", "name": "GPT"}]}
    for model, answered in (("gpt", True), ("default", True), ("missing", False)):
        provider = copilot.PROVIDER.create()
        config = _config(tmp_path, model=model, env=_fake_env(models=models), launcher=agent)
        try:
            events = await _turn(provider, config, "hello")
        finally:
            await provider.close()
        assert (events[-1] == TurnCompleted("s1")) is answered
    assert "does not offer the model missing" in str(events[-1])
    assert len(_requests(tmp_path, "session/prompt")) == 2


@pytest.mark.parametrize(
    ("decision", "text"),
    [
        (ApprovalDecision.ACCEPT, "chose once"),
        (ApprovalDecision.ACCEPT_FOR_SESSION, "chose always"),
        (ApprovalDecision.DECLINE, "chose no"),
    ],
)
async def test_approval_round_trip(decision: ApprovalDecision, text: str, agent: Path, tmp_path: Path) -> None:
    """A Supervised command approval reaches the user and the decision selects T3's option.

    Args:
        decision: The user's decision.
        text: The reply text that the fake agent gives for the chosen option.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "approve execute", decision)
    finally:
        await provider.close()
    assert events[0] == ApprovalRequested("perm-1", "command", "Run ls", "ls", {"command": "ls"})
    assert events[1:] == [TextDelta(text), TurnCompleted("s1")]


async def test_approval_cancel_interrupts_turn(agent: Path, tmp_path: Path) -> None:
    """CANCEL answers ``cancelled`` and sends ``session/cancel``.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "approve execute", ApprovalDecision.CANCEL)
    finally:
        await provider.close()
    assert events[-1] == TurnCompleted("s1", "interrupted")
    answers = [e for e in _log(tmp_path) if e.get("id") == "perm-1"]
    assert answers[0]["result"] == {"outcome": {"outcome": "cancelled"}}
    assert _requests(tmp_path, "session/cancel") == [{"sessionId": "s1"}]


async def test_auto_accept_edits_allows_workspace_edit(agent: Path, tmp_path: Path) -> None:
    """Auto-accept edits answers an edit inside the folder with ``allow_once`` and asks nobody.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    config = _config(tmp_path, ChatMode.AUTO_ACCEPT_EDITS, env=_fake_env())
    try:
        events = await _turn(provider, config, f"approve edit {config.cwd / 'a.py'}")
    finally:
        await provider.close()
    assert events == [TextDelta("chose once"), TurnCompleted("s1")]


def _gone(pid: int) -> bool:
    """Tell whether a process ended.

    Args:
        pid: The process id.

    Returns:
        True when no process has the id, or it is a zombie: a container whose PID 1 does not reap keeps one.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


async def test_interrupt_and_close_kill_process_group(agent: Path, tmp_path: Path) -> None:
    """interrupt() ends the turn as interrupted; close() kills the agent and its child.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    events = []
    async for event in provider.run_turn(_config(tmp_path, env=_fake_env()), "hang"):
        events.append(event)
        if event == TextDelta("working"):
            await provider.interrupt()
    assert events[-1] == TurnCompleted("s1", "interrupted")
    assert provider._proc is not None
    pid = provider._proc.pid
    child = next(e["child"] for e in _log(tmp_path) if "child" in e)
    await provider.close()
    await provider.close()
    await asyncio.sleep(0.2)
    assert _gone(pid)
    assert _gone(child)


@pytest.mark.parametrize(
    ("prompt", "closed", "stop"),
    [
        ("open-tool", [], "end_turn"),
        ("open-tool-code", [ToolFinished("o1", '{"exitCode": 3}', False, (), 3)], "end_turn"),
        ("open-tool-hang", [ToolFinished("o1", "", True)], "interrupted"),
    ],
)
async def test_prompt_end_closes_only_commands_that_ended(
    prompt: str, closed: list[ToolFinished], stop: Literal["end_turn", "interrupted"], agent: Path, tmp_path: Path
) -> None:
    """A normal prompt end proves no command's end, but an exit code or a Stop does.

    Args:
        prompt: The prompt that selects the fake scenario.
        closed: The expected ends of the open command.
        stop: The expected stop reason of the turn.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    events = []
    try:
        async for event in provider.run_turn(_config(tmp_path, env=_fake_env()), prompt):
            events.append(event)
            if event == TextDelta("working") and stop == "interrupted":
                await provider.interrupt()
    finally:
        await provider.close()
    assert [event for event in events if isinstance(event, ToolFinished)] == closed
    assert events[-1] == TurnCompleted("s1", stop)


async def test_crash_completes_turn_with_error(agent: Path, tmp_path: Path) -> None:
    """A CLI that exits mid-turn gives one TurnCompleted(error) with its stderr.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "crash")
    finally:
        await provider.close()
    assert len(events) == 1
    assert events[0].stop_reason == "error"
    assert "boom: agent failed" in events[0].error


async def test_missing_binary_completes_turn_with_error(tmp_path: Path) -> None:
    """A missing CLI gives TurnCompleted(error), not an exception.

    Args:
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(tmp_path / "nope")
    events = await _turn(provider, _config(tmp_path), "hello")
    assert events[-1].stop_reason == "error"


async def test_a_cancel_that_comes_with_the_answer_ends_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel in the same loop step as the answer still cancels the request.

    Args:
        monkeypatch: Replaces the write to the CLI.
    """
    provider = _PLAIN.create()
    sent = asyncio.Event()

    async def send(_message: dict[str, Any]) -> None:
        """Record that the request went out."""
        sent.set()

    monkeypatch.setattr(provider, "_send", send)
    request = asyncio.create_task(provider._request("initialize", {}))
    await sent.wait()
    (waiter,) = provider._waiters.values()
    waiter.set_result({})
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


@pytest.mark.parametrize(
    ("factory", "caps", "method"),
    [
        (_PLAIN, {"loadSession": True}, "session/load"),
        (antigravity.PROVIDER, {"loadSession": True, "sessionCapabilities": {"resume": {}}}, "session/resume"),
    ],
)
async def test_resume_id(factory, caps: dict[str, Any], method: str, agent: Path, tmp_path: Path) -> None:
    """A resume id loads or resumes the session as T3 does, and drops the replayed history.

    Args:
        factory: The provider factory of the flavor.
        caps: The agent capabilities that the fake agent reports.
        method: The method that must load or resume the session.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = factory.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, resume_id="s1", env=_fake_env(caps=caps)), "hello")
    finally:
        await provider.close()
    assert len(_requests(tmp_path, method)) == 1
    assert TextDelta("old history") not in events
    assert events[-1] == TurnCompleted("s1")


@pytest.mark.parametrize(
    ("caps", "fail", "method"),
    [({}, False, "session/new"), ({"loadSession": True}, True, "session/load")],
)
async def test_resume_failure_marks_resume_failed(
    caps: dict[str, Any], fail: bool, method: str, agent: Path, tmp_path: Path
) -> None:
    """No load or resume support, or a failed load, ends the turn with ``resume_failed`` (T3 ``AcpRequestError``).

    Args:
        caps: The agent capabilities that the fake agent reports.
        fail: Whether the fake agent fails the session load.
        method: The method that the provider must call once.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    env = _fake_env(caps=caps, **({"load_fail": True} if fail else {}))
    try:
        events = await _turn(provider, _config(tmp_path, resume_id="s1", env=env), "hello")
        retry = await _turn(provider, _config(tmp_path, env=env), "hello")
    finally:
        await provider.close()
    assert len(events) == 1
    assert (events[0].resume_id, events[0].stop_reason, events[0].resume_failed) == (None, "error", True)
    assert len(_requests(tmp_path, method)) == 1
    assert retry[-1] == TurnCompleted("s1")


def _script(updates: list[tuple[str, dict[str, Any]]], tool_call: dict[str, Any], **extra: Any) -> str:
    """Build a fake-agent prompt that sends updates, then one permission request.

    Args:
        updates: The ``(sessionId, update)`` pairs to send first.
        tool_call: The permission request's tool call.
        **extra: ``options`` for the request.

    Returns:
        The prompt.
    """
    return "script " + json.dumps({"updates": updates, "toolCall": tool_call, **extra})


def _edit(call_id: str, path: str, kind: str | None = "edit") -> dict[str, Any]:
    """Build a pending ``tool_call`` that edits one path.

    Args:
        call_id: The tool call id.
        path: The changed path.
        kind: The tool kind.

    Returns:
        The update.
    """
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": "Edit",
        "kind": kind,
        "status": "pending",
        "locations": [{"path": path}],
    }


async def test_permission_policy_reads_tracked_tool(agent: Path, tmp_path: Path) -> None:
    """Port of T3 withTrackedChangedPaths and the per-session tool lookup in handleRequestPermission.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    config = _config(tmp_path, ChatMode.AUTO_ACCEPT_EDITS, env=_fake_env())
    inside, outside = str(config.cwd / "a.py"), "/etc/x"
    child = {"sessionUpdate": "subagent_update", "sessionId": "c1", "title": "Explore", "state": {"state": "running"}}
    request = {"toolCallId": "t9", "kind": "edit", "locations": [{"path": inside}]}
    cases = [
        # The tracked call's paths join the request's: an edit outside the folder asks.
        ([("s1", _edit("t9", outside))], request, False),
        # A request with no kind takes the tracked call's kind.
        ([("s1", _edit("t9", inside))], {"toolCallId": "t9", "kind": None}, True),
        # Tool ids are unique only within a session: a child's t9 is not the root's t9.
        ([("s1", child), ("c1", _edit("t9", outside))], request, True),
    ]
    for updates, tool_call, allowed in cases:
        provider = _PLAIN.create()
        provider._binary = str(agent)
        try:
            events = await _turn(provider, config, _script(updates, tool_call), ApprovalDecision.ACCEPT)
        finally:
            await provider.close()
        assert any(isinstance(event, ApprovalRequested) for event in events) is not allowed, (updates, tool_call)
        assert TextDelta("chose once") in events


async def test_policy_allow_without_allow_option_cancels(agent: Path, tmp_path: Path) -> None:
    """Full access with no allow option answers cancelled, as T3 does, and asks nobody.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    options = [{"optionId": "no", "name": "Reject", "kind": "reject_once"}]
    prompt = _script([], {"toolCallId": "t9", "kind": "execute"}, options=options)
    try:
        events = await _turn(provider, _config(tmp_path, ChatMode.FULL_ACCESS, env=_fake_env()), prompt)
    finally:
        await provider.close()
    assert events == [TextDelta("chose nothing"), TurnCompleted("s1")]


async def test_list_models_reads_model_option_then_available_models(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """list_models reads the model config option first, else ``models.availableModels``.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Sets the fake agent's model options and the provider's launch environment.
    """
    provider = _PlainChatProvider(str(agent))
    monkeypatch.setenv("FAKE_OPTIONS", json.dumps([_MODEL_OPTION]))
    monkeypatch.setattr(provider, "launch_env", lambda: dict(os.environ))
    models = await provider.list_models()
    assert [(m.id, m.label) for m in models] == [("m1", "M1"), ("m2", "M2")]
    assert provider._proc is None
    thought = {
        "id": "thought",
        "category": "thought_level",
        "type": "select",
        "currentValue": "low",
        "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}],
    }
    monkeypatch.setenv("FAKE_OPTIONS", json.dumps([_MODEL_OPTION, thought]))
    # The session reports the levels of its current model only.
    assert [m.efforts for m in await provider.list_models()] == [("low", "high"), ()]
    available = {"availableModels": [{"modelId": "x", "name": "X"}]}
    assert [(m.id, m.label) for m in session_models([], available)] == [("x", "X")]


async def test_list_models_returns_when_a_model_does_not_answer(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow level probe costs only the levels not read yet, and the first model is set again.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Sets the fake agent's options and a short probe limit.
    """
    provider = _PlainChatProvider(str(agent))
    model = {**_MODEL_OPTION, "options": [{"value": f"m{n}", "name": f"M{n}"} for n in (1, 2, 3)]}
    thought = {
        "id": "thought",
        "category": "thought_level",
        "type": "select",
        "currentValue": "low",
        "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}],
    }
    monkeypatch.setenv("FAKE_OPTIONS", json.dumps([model, thought]))
    monkeypatch.setenv("FAKE_SILENT_VALUE", "m3")
    monkeypatch.setattr(provider, "launch_env", lambda: dict(os.environ))
    monkeypatch.setattr(provider, "probes_model_efforts", True)
    monkeypatch.setattr(acp, "_EFFORT_PROBE_SECONDS", 1.0, raising=False)
    models = await asyncio.wait_for(provider.list_models(), 15.0)
    assert [m.efforts for m in models] == [("low", "high"), ("low", "high"), ()]
    assert [p["value"] for p in _requests(tmp_path, "session/set_config_option")] == ["m2", "m3", "m1"]


@pytest.mark.parametrize(("code", "signed_out"), [("-32000", True), ("-32603", False)])
async def test_list_models_says_when_nobody_is_signed_in(
    code: str, signed_out: bool, agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ACP error for "sign in first" tells it; another error says nothing.

    Args:
        code: The error code of the fake's ``session/new``.
        signed_out: Whether the models say that nobody is signed in.
        agent: The fake ACP agent executable.
        monkeypatch: Sets the fake's error and the provider's launch environment.
    """
    provider = _PlainChatProvider(str(agent))
    monkeypatch.setenv("FAKE_NEW_ERROR", code)
    monkeypatch.setattr(provider, "launch_env", lambda: dict(os.environ))
    models = await provider.list_models()
    assert (list(models), isinstance(models, SignedOutModels)) == ([], signed_out)


def test_every_acp_agent_rolls_back_by_replay() -> None:
    """T3's ACP capabilities declare ``canRollbackThread`` with no provider truncation, so a rollback replays."""
    for provider in (AcpChatProvider, antigravity.PROVIDER, copilot.PROVIDER, kiro.PROVIDER):
        assert "replay_rollback" in provider.capabilities
        assert "rollback" not in provider.capabilities


def test_changed_paths_and_workspace_policy(tmp_path: Path) -> None:
    """Port of T3 clientPolicy: unknown diff operations, escapes and symlinks fail closed.

    Args:
        tmp_path: The test's temporary folder.
    """
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "outside").mkdir()
    (work / "link").symlink_to(tmp_path / "outside")
    diff = {"type": "diff", "path": "a.py", "changes": [{"operation": "move", "oldPath": "b.py", "path": "c.py"}]}
    assert changed_paths({"content": [diff], "rawInput": {"file_path": "d.py"}}) == ["a.py", "b.py", "c.py", "d.py"]
    assert changed_paths({"content": [{"type": "diff", "path": "a", "changes": [{"operation": "chmod"}]}]}) is None
    assert changed_paths({"locations": [{"path": "~/x"}]}) is None
    assert changed_paths({"locations": [{"path": "file:///x"}]}) is None
    assert stays_in_workspace(work, ["a.py", str(work / "new" / "b.py")])
    assert not stays_in_workspace(work, ["../x"])
    assert not stays_in_workspace(work, ["link/x"])
    assert not stays_in_workspace(work, [])
    assert not stays_in_workspace(work, None)


@pytest.mark.parametrize(
    ("mode", "kind", "path", "expected"),
    [
        (ChatMode.SUPERVISED, "read", "x", "allow"),
        (ChatMode.SUPERVISED, "edit", "x", "ask"),
        (ChatMode.AUTO_ACCEPT_EDITS, "edit", "x", "allow"),
        (ChatMode.AUTO_ACCEPT_EDITS, "edit", "/etc/x", "ask"),
        (ChatMode.AUTO_ACCEPT_EDITS, "execute", "x", "ask"),
        (ChatMode.AUTO, "execute", "x", "ask"),
        (ChatMode.AUTO, "edit", "x", "ask"),
        (ChatMode.AUTO, "read", "x", "allow"),
        (ChatMode.FULL_ACCESS, "delete", "/etc/x", "allow"),
    ],
)
def test_acp_disposition(mode: ChatMode, kind: str, path: str, expected: str, tmp_path: Path) -> None:
    """The chat mode decides a request; Auto asks as Supervised does, because ACP has no review.

    Args:
        mode: The chat mode that decides.
        kind: The kind of the tool call.
        path: The path that the tool call touches.
        expected: The expected disposition: ``allow`` or ``ask``.
        tmp_path: The test's temporary folder.
    """
    params = {"toolCall": {"kind": kind, "locations": [{"path": path}]}}
    assert acp_disposition(mode, tmp_path, params) == expected


def test_flavor_dispositions(tmp_path: Path) -> None:
    """agy runs Skynet's proxied MCP tools in Auto and asks the rest; Kiro never auto-approves with allow_always only.

    A ``Run mcp_skynet_<tool>`` title is not surely Skynet's (a server ``skynet_x`` gives the same title), so it asks.

    Args:
        tmp_path: The test's temporary folder.
    """
    agy = antigravity.AntigravityChatProvider()
    agy._mcp_name = "skynet"
    mcp = {"toolCall": {"kind": "other", "title": "Run mcp_skynet_list_runs", "rawInput": {}}}
    proxied = {"toolCall": {"title": "MCP Tool run", "rawInput": {"ServerName": "skynet", "ToolName": "run"}}}
    other = {"toolCall": {"kind": "execute", "title": "Run mcp_skynet_x", "rawInput": {"CommandLine": "rm"}}}
    assert agy.disposition(ChatMode.AUTO, tmp_path, mcp) == "ask"
    assert agy.disposition(ChatMode.AUTO, tmp_path, proxied) == "allow"
    assert agy.disposition(ChatMode.AUTO_ACCEPT_EDITS, tmp_path, proxied) == "allow"
    assert agy.disposition(ChatMode.AUTO, tmp_path, other) == "ask"
    assert agy.disposition(ChatMode.FULL_ACCESS, tmp_path, other) == "allow"
    provider = kiro.KiroChatProvider()
    always_only = {"toolCall": {"kind": "execute"}, "options": [{"optionId": "a", "kind": "allow_always"}]}
    assert provider.disposition(ChatMode.FULL_ACCESS, tmp_path, always_only) == "ask"
    assert provider.disposition(ChatMode.AUTO, tmp_path, {"toolCall": {"kind": "execute"}}) == "ask"
    both = [{"optionId": "o", "kind": "allow_once"}, {"optionId": "a", "kind": "allow_always"}]
    assert provider.select_option(both, ApprovalDecision.ACCEPT_FOR_SESSION) == "o"


class _McpHandler(BaseHTTPRequestHandler):
    """A Streamable HTTP MCP endpoint that answers JSON, SSE and 202."""

    seen: list[dict[str, str]] = []

    def do_POST(self) -> None:
        """Answer one MCP message."""
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _McpHandler.seen.append(dict(self.headers))
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
        elif message["method"] == "initialize":
            body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"protocolVersion": "2025-06-18"}})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "mcp-1")
            self.end_headers()
            self.wfile.write(body.encode())
        else:
            event = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": []}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"event: message\ndata: {event}\n\n".encode())

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test output quiet.

        Args:
            format: The log format, named as in ``BaseHTTPRequestHandler``.
            *args: The log arguments.
        """


def test_mcp_bridge_relays_json_sse_and_notifications() -> None:
    """The stdio bridge relays MCP messages to Skynet's HTTP endpoint with the bearer token."""
    server = HTTPServer(("127.0.0.1", 0), _McpHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    mcp = McpEndpoint("skynet", f"http://127.0.0.1:{server.server_port}/mcp", "tok")
    entry = bridge_entry(mcp)
    env = {item["name"]: item["value"] for item in entry["env"]}
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    try:
        result = subprocess.run(
            [entry["command"], *entry["args"]],
            input="".join(json.dumps(line) + "\n" for line in lines),
            capture_output=True,
            text=True,
            env={"PATH": os.environ["PATH"], **env},
            timeout=30,
            check=True,
        )
    finally:
        server.shutdown()
    answers = [json.loads(line) for line in result.stdout.splitlines()]
    assert [a["id"] for a in answers] == [1, 2]
    assert answers[1]["result"] == {"tools": []}
    assert all(h["Authorization"] == "Bearer tok" for h in _McpHandler.seen)
    assert _McpHandler.seen[-1]["Mcp-Session-Id"] == "mcp-1"
    assert _McpHandler.seen[-1]["MCP-Protocol-Version"] == "2025-06-18"
    assert "tok" not in " ".join(entry["args"])
    assert http_entry(mcp)["headers"] == [{"name": "Authorization", "value": "Bearer tok"}]


def test_registry_finds_each_provider() -> None:
    """Each module exports the provider id the registry expects."""
    ids = [module.PROVIDER.provider_id for module in (antigravity, kiro, copilot)]
    assert ids == ["antigravity", "kiro", "copilot"]
    assert inspect.iscoroutinefunction(copilot.PROVIDER.list_models)


def _fake_agent_archive(tmp_path: Path, agent: Path) -> bytes:
    """Pack the fake ACP agent as ``bin/fake-acp`` in a tar.gz archive.

    Args:
        tmp_path: The test folder.
        agent: The fake agent script.

    Returns:
        The archive bytes.
    """
    source = tmp_path / "pack"
    (source / "bin").mkdir(parents=True)
    (source / "bin" / "fake-acp").write_bytes(agent.read_bytes())
    archive = tmp_path / "agent.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(source / "bin", arcname="bin")
    return archive.read_bytes()


def _registry(agents: list[Any]) -> bytes:
    """Encode a registry index.

    Args:
        agents: The agents.

    Returns:
        The ``registry.json`` bytes.
    """
    return json.dumps({"version": "1.0.0", "agents": agents}).encode()


def _binary_agent(agent_id: str, archive: bytes | None, sha256: str | None = None, **extra: Any) -> dict[str, Any]:
    """Build a registry agent with a darwin-aarch64 binary distribution.

    Args:
        agent_id: The id.
        archive: The archive whose hash to declare, or ``None``.
        sha256: A declared hash that overrides the archive's.
        **extra: Target overrides.

    Returns:
        The agent.
    """
    target = {"archive": f"https://example.test/{agent_id}.tar.gz", "cmd": "./bin/fake-acp", **extra}
    if sha256 is not None or archive is not None:
        target["sha256"] = sha256 or hashlib.sha256(archive or b"").hexdigest()
    return {
        "id": agent_id,
        "name": agent_id.title(),
        "version": "1.2.3",
        "description": "A fake agent.",
        "distribution": {"binary": {"darwin-aarch64": target}},
    }


def _catalog(tmp_path: Path, index: bytes, archive: bytes = b"") -> tuple[acp_registry.Catalog, list[str]]:
    """Build a catalog served by an in-process transport, with no network.

    Args:
        tmp_path: The test folder.
        index: The registry body.
        archive: The body of every archive URL.

    Returns:
        The catalog and the list of fetched URLs.
    """
    fetched: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        """Serve the registry and the archives.

        Args:
            request: The request.

        Returns:
            The response.
        """
        fetched.append(str(request.url))
        return httpx.Response(200, content=index if request.url.path.endswith("registry.json") else archive)

    catalog = acp_registry.Catalog(tmp_path / "state", transport=httpx.MockTransport(handle))
    catalog.target = "darwin-aarch64"
    return catalog, fetched


def test_registry_schema_drops_invalid_agents() -> None:
    """Agents that fail T3's schema are dropped; the others stay in order."""
    good = _binary_agent("good", b"x")
    bad_id = {**_binary_agent("x", b"x"), "id": "Bad Id"}
    http_archive = _binary_agent("plain", None)
    http_archive["distribution"]["binary"]["darwin-aarch64"]["archive"] = "http://example.test/a.tgz"
    bad_npx = {**_binary_agent("npm", None), "distribution": {"npx": {"package": "left-pad@latest"}}}
    npx = {**_binary_agent("npm-ok", None), "distribution": {"npx": {"package": "@scope/agent@1.0.0"}}}
    uvx = {**_binary_agent("uv-ok", None), "distribution": {"uvx": {"package": "fast-agent-acp==0.4.1"}}}
    agents = acp_registry.parse_registry(_registry([good, bad_id, http_archive, bad_npx, npx, uvx, "junk"]))
    assert [agent["id"] for agent in agents] == ["good", "npm-ok", "uv-ok"]
    with pytest.raises(acp_registry.RegistryError):
        acp_registry.parse_registry(b'{"agents": []}')


def test_platform_distribution_and_paths() -> None:
    """The host target, the distribution order and the path checks follow T3."""
    assert acp_registry.platform_target("darwin", "arm64") == "darwin-aarch64"
    assert acp_registry.platform_target("linux", "x86_64", musl=True) == "linux-x86_64-musl"
    assert acp_registry.platform_target("sunos5", "sparc") is None
    agent = _binary_agent("a", None)
    agent["distribution"]["npx"] = {"package": "a@1.0.0", "args": ["--acp"]}
    assert (acp_registry.resolve_distribution(agent, "darwin-aarch64") or {}).get("kind") == "binary"
    assert acp_registry.resolve_distribution(agent, "linux-x86_64") == {
        "kind": "npx",
        "args": ["--acp"],
        "env": {},
        "package": "a@1.0.0",
    }
    win = {**agent, "distribution": {"binary": {"windows-x86_64": agent["distribution"]["binary"]["darwin-aarch64"]}}}
    assert (acp_registry.resolve_distribution(win, "windows-aarch64") or {}).get("target") == "windows-x86_64"
    assert acp_registry.command_segments("./bin/agent") == ["bin", "agent"]
    for unsafe in ("../x", "/abs", "C:/x", "a/./b", "", "a/../../b"):
        assert acp_registry.command_segments(unsafe) is None
    assert acp_registry.safe_archive_entries("./\nbin/\nbin/agent\n")
    assert not acp_registry.safe_archive_entries("bin/agent\n../evil\n")
    assert [acp_registry.archive_kind(f"https://x.test/a{ext}?q=1") for ext in (".TGZ", ".tar.bz2", ".zip", "")] == [
        "tar_gz",
        "tar_bz2",
        "zip",
        "raw",
    ]


async def test_registry_dedup_and_cache(tmp_path: Path) -> None:
    """First-class and duplicate agents are hidden, and the index survives a failed fetch.

    Args:
        tmp_path: The test's temporary folder.
    """
    ids = ("cursor", "claude-acp", "opencode", "gemini", "github-copilot-cli", "kiro", "devin", "goose")
    index = _registry([_binary_agent(agent_id, b"x") for agent_id in ids])
    catalog, fetched = _catalog(tmp_path, index)
    assert acp_registry.providers(catalog) == []
    await catalog.refresh()
    assert [p.provider_id for p in acp_registry.providers(catalog)] == ["acp:cursor", "acp:devin", "acp:goose"]
    assert len(fetched) == 1
    await acp_registry.refresh_providers(catalog)
    assert len(fetched) == 1
    offline = acp_registry.Catalog(tmp_path / "state", transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    assert [agent["id"] for agent in await offline.refresh()] == list(ids)


async def test_binary_install_rejects_checksum_mismatch(agent: Path, tmp_path: Path) -> None:
    """A download that does not match its declared SHA-256 is never installed.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("goose", archive, sha256="0" * 64)]), archive)
    await catalog.refresh()
    with pytest.raises(acp_registry.RegistryError) as raised:
        await catalog.resolve("goose")
    assert raised.value.reason == "checksum_mismatch"
    assert not catalog.installed(catalog.agent("goose") or {})
    assert [path.name for path in (catalog.tools_dir / "goose" / "1.2.3").iterdir()] == []


async def test_a_download_never_leaves_https(agent: Path, tmp_path: Path) -> None:
    """The registry can leave the checksum out, so a redirect to plain HTTP is never asked.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        """Send the download to another address.

        Args:
            request: The request.

        Returns:
            The response.
        """
        asked.append(str(request.url))
        if request.url.path.endswith("registry.json"):
            return httpx.Response(200, content=_registry([_binary_agent("goose", None)]))
        if request.url.host == "example.test":
            return httpx.Response(302, headers={"Location": target})
        return httpx.Response(200, content=archive)

    for scheme, name in (("http", "plain"), ("https", "safe")):
        target = f"{scheme}://mirror.test/goose.tar.gz"
        catalog = acp_registry.Catalog(tmp_path / name, transport=httpx.MockTransport(handle))
        catalog.target = "darwin-aarch64"
        await catalog.refresh()
        if scheme == "https":
            await catalog.resolve("goose")
            assert target in asked
            continue
        with pytest.raises(acp_registry.RegistryError) as raised:
            await catalog.resolve("goose")
        assert raised.value.reason == "download_failed"
        assert target not in asked


async def test_binary_install_rejects_unsafe_archive(tmp_path: Path) -> None:
    """An archive entry that leaves the install folder stops the install.

    Args:
        tmp_path: The test's temporary folder.
    """
    archive = tmp_path / "evil.tar.gz"
    payload = tmp_path / "payload"
    payload.write_text("x")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(payload, arcname="../evil")
    body = archive.read_bytes()
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("goose", body)]), body)
    await catalog.refresh()
    with pytest.raises(acp_registry.RegistryError) as raised:
        await catalog.resolve("goose")
    assert raised.value.reason == "archive_invalid"
    assert not (tmp_path / "state" / "acp-tools" / "goose" / "evil").exists()


async def test_registry_agent_installs_and_chats(agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry agent installs from its verified archive on first use, then chats over ACP without the API keys of the environment.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Sets an API key in the environment for the test.
    """
    monkeypatch.setenv("SOME_AGENT_API_KEY", "k")
    archive = _fake_agent_archive(tmp_path, agent)
    entry = _binary_agent("goose", archive, args=["--acp"], env={"AGENT_FLAG": "1"})
    catalog, fetched = _catalog(tmp_path, _registry([entry]), archive)
    await catalog.refresh()
    [factory] = acp_registry.providers(catalog)
    assert factory.available()
    assert await factory.list_models() == [ProviderModel("default", "Default (installs on first use)")]
    assert len(fetched) == 1
    provider = factory.create()
    try:
        events = await _turn(provider, _config(tmp_path, model="default", env=_fake_env()), "hello")
    finally:
        await provider.close()
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["hi ", "there"]
    assert _log(tmp_path)[0] == {"argv": ["--acp"]}
    assert _requests(tmp_path, "initialize")[0]["clientCapabilities"]["plan"] == {}
    env = provider.launch_env()
    assert "SOME_AGENT_API_KEY" not in env
    assert env["AGENT_FLAG"] == "1"
    assert catalog.installed(entry)
    assert fetched[-1] == "https://example.test/goose.tar.gz"
    await catalog.resolve("goose")
    assert len(fetched) == 2


async def test_devin_quirks(agent: Path, tmp_path: Path) -> None:
    """Devin gets its capability meta, tool titles and subagent routing; ``plan_bypass`` is never answered.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("devin", archive)]), archive)
    await catalog.refresh()
    provider = acp_registry.providers(catalog)[0].create()
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "devin")
    finally:
        await provider.close()
    assert _requests(tmp_path, "initialize")[0]["clientCapabilities"]["_meta"] == {
        "cognition.ai/subagentSupport": True,
        "cognition.ai/messageGrouping": True,
    }
    assert [e.title for e in events if isinstance(e, ToolStarted)] == ["grep"]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["main"]
    options = [{"optionId": " plan_bypass ", "kind": "allow_once"}, {"optionId": "ok", "kind": "allow_once"}]
    assert acp_registry.devin_answerable_options(options) == [options[1]]


@pytest.mark.parametrize("factory", [antigravity.PROVIDER, kiro.PROVIDER, copilot.PROVIDER])
@pytest.mark.parametrize("kind", ["read", "edit", "execute"])
async def test_a_turn_with_no_tools_refuses_each_permission(factory, kind: str, agent: Path, tmp_path: Path) -> None:
    """The full access mode allows nothing in such a turn, and nobody gets a question.

    Args:
        factory: The provider factory of the flavor.
        kind: The ACP tool kind.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = factory.create()
    provider._binary = str(agent)
    config = _config(tmp_path, ChatMode.FULL_ACCESS, env=_fake_env(options=[_AUTOPILOT_OPTION]), tools=False)
    try:
        events = await _turn(provider, config, f"approve {kind}")
    finally:
        await provider.close()
    assert not [e for e in events if isinstance(e, ApprovalRequested)]
    outcome = next(m["result"]["outcome"] for m in _log(tmp_path) if m.get("id") == "perm-1")
    assert outcome == {"outcome": "selected", "optionId": "no"}
    sets = _requests(tmp_path, "session/set_config_option")
    assert "on" not in [p["value"] for p in sets if p["configId"] == "autopilot"]


async def test_a_plan_turn_with_no_tools_gets_no_plan_text(agent: Path, tmp_path: Path) -> None:
    """The next plan turn with tools still gets the text.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = copilot.PROVIDER.create()
    provider._binary = str(agent)
    config = _config(tmp_path, env=_fake_env(), interaction_mode="plan", tools=False)
    try:
        await _turn(provider, config, "hello")
        await _turn(provider, replace(config, tools=True), "hello")
    finally:
        await provider.close()
    texts = [json.dumps(params["prompt"]) for params in _requests(tmp_path, "session/prompt")]
    assert ["interaction mode: Plan" in text for text in texts] == [False, True]


async def test_a_devin_turn_with_no_tools_runs_no_command(agent: Path, tmp_path: Path) -> None:
    """Devin sees no terminal, and a command that it still sends does not run.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("devin", archive)]), archive)
    await catalog.refresh()
    provider = acp_registry.providers(catalog)[0].create()
    try:
        await _turn(provider, _config(tmp_path, ChatMode.FULL_ACCESS, env=_fake_env(), tools=False), "devin-term")
    finally:
        await provider.close()
    assert _requests(tmp_path, "initialize")[0]["clientCapabilities"]["terminal"] is False
    assert "error" in next(m for m in _log(tmp_path) if m.get("id") == "create-1")


async def test_a_local_acp_command_of_the_user(agent: Path, tmp_path: Path) -> None:
    """The user's own command runs with its literal arguments, with no install and no registry.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    catalog = acp_registry.Catalog(tmp_path / "catalog")
    assert catalog.add_local_agent(" My Agent ", str(agent), ["$HOME", "a b"]) == "acp:local-my-agent"
    assert catalog.add_local_agent("My agent", str(agent), []) == "acp:local-my-agent-2"
    for name, command, args, reason in (
        ("x", str(tmp_path / "missing"), [], "local_command"),
        ("x", "./agent", [], "local_command"),
        ("", str(agent), [], "local_agent"),
        ("x", str(agent), ["a\0b"], "local_agent"),
    ):
        with pytest.raises(acp_registry.RegistryError) as refused:
            catalog.add_local_agent(name, command, args)
        assert refused.value.reason == reason
    factory = acp_registry.providers(catalog)[0]
    assert (factory.label, factory.available(), factory.installed_any_version()) == ("My Agent", True, True)
    provider = factory.create()
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "devin")
    finally:
        await provider.close()
    assert isinstance(events[-1], TurnCompleted)
    assert provider.launch_args() == ["$HOME", "a b"]
    assert catalog.remove_local_agent("local-my-agent")
    assert not catalog.remove_local_agent("local-my-agent")
    assert [f.provider_id for f in acp_registry.providers(catalog)] == ["acp:local-my-agent-2"]
    assert not factory.available()


@pytest.mark.skipif(IS_WINDOWS, reason="Windows has no shell for Devin's commands")
@pytest.mark.parametrize(
    ("mode", "prompt", "answer", "refused"),
    [
        (ChatMode.FULL_ACCESS, "devin-term", None, []),
        (ChatMode.SUPERVISED, "devin-term", None, ["create-1"]),
        (ChatMode.SUPERVISED, "devin-term ask", ApprovalDecision.ACCEPT, ["create-1", "create-2"]),
        (ChatMode.SUPERVISED, "devin-term ask", ApprovalDecision.DECLINE, ["create-1", "create-3"]),
    ],
)
async def test_devin_runs_its_commands_through_the_chat(
    agent: Path, tmp_path: Path, mode: ChatMode, prompt: str, answer: ApprovalDecision | None, refused: list[str]
) -> None:
    """A command needs the approval that the chat mode asks for, and its output shows in the tool.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        mode: The chat mode.
        prompt: The prompt; ``ask`` makes the agent ask after the refusal.
        answer: The user's answer.
        refused: The ``terminal/create`` requests that Skynet refuses.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("devin", archive)]), archive)
    await catalog.refresh()
    provider = acp_registry.providers(catalog)[0].create()
    try:
        events = await _turn(provider, _config(tmp_path, mode, env=_fake_env()), prompt, answer)
    finally:
        await provider.close()
    assert _requests(tmp_path, "initialize")[0]["clientCapabilities"]["terminal"] is True
    errors = {m["id"]: m["error"]["message"] for m in _log(tmp_path) if "error" in m}
    assert list(errors) == refused
    assert all("requires approval for terminal/create" in message for message in errors.values())
    ran = answer is ApprovalDecision.ACCEPT or mode is ChatMode.FULL_ACCESS
    assert [e.output for e in events if isinstance(e, ToolFinished)] == (["Hi\n"] if ran else [])
    assert isinstance(events[-1], TurnCompleted)


async def test_kimi_failed_turn_from_session_log(agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kimi Code's ``end_turn`` becomes an error when its session log records a failed turn.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Points the settings at the test's folder.
    """
    # The app's own variable does not reach the agent, so only the user's setting names its folder.
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path / "elsewhere"))
    cli_settings.save_settings("acp:kimi-code", {"env": {"KIMI_CODE_HOME": str(tmp_path / "kimi")}})
    archive = _fake_agent_archive(tmp_path, agent)
    catalog, _ = _catalog(tmp_path, _registry([_binary_agent("kimi-code", archive)]), archive)
    await catalog.refresh()
    provider = acp_registry.providers(catalog)[0].create()
    env = {**_fake_env(), "KIMI_CODE_HOME": str(tmp_path / "kimi")}
    try:
        events = await _turn(provider, _config(tmp_path, env=env), "kimi-fail")
        assert events[-2:] == [
            Notice("error", "rate limited", "rate_limit"),
            TurnCompleted("s1", "error", "rate limited"),
        ]
        assert _events_ok(await _turn(provider, _config(tmp_path, env=env), "hello"))
    finally:
        await provider.close()


def _events_ok(events: list[Any]) -> bool:
    """Tell whether a turn ended without an error.

    Args:
        events: The turn's events.

    Returns:
        Whether the last event is a clean ``TurnCompleted``.
    """
    return isinstance(events[-1], TurnCompleted) and events[-1].error is None


async def test_session_updates_follow_t3_runtime_model(agent: Path, tmp_path: Path) -> None:
    """Plan, plan removal, usage, notice, compaction, subagent, tool output and diffs map as T3's runtime model does.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "features")
    finally:
        await provider.close()
    diff = "--- /dev/null\n+++ b/n.txt\n@@ -0,0 +1 @@\n+x\n"
    assert events == [
        PlanUpdated((PlanStep("Read", "completed"), PlanStep("Step 2", "in_progress"))),
        UsageUpdated(120, 1000, cost_usd=0.5),
        Notice("warning", "Slow\nretrying"),
        ContextCompacted(summary="short"),
        ToolStarted("c1", "subagent", "Explore", {"description": "look"}, kind="subagent"),
        TextDelta("child", parent_call_id="c1"),
        ToolFinished("c1", ""),
        ToolStarted("t3", "execute", "sh", {}, kind="command"),
        ToolOutputDelta("t3", "a"),
        ToolOutputDelta("t3", "\nb"),
        ToolFinished("t3", "a\nb", exit_code=2),
        ToolStarted("t4", "edit", "write", {}, kind="file_change"),
        ToolFinished("t4", "Edited n.txt", changes=(FileChange("n.txt", "add", diff),)),
        ProposedPlan("# P"),
        PlanUpdated((PlanStep("Read", "completed"), PlanStep("Step 2", "in_progress")), status="superseded"),
        TurnCompleted("s1"),
    ]
    assert _requests(tmp_path, "initialize")[0]["clientCapabilities"]["elicitation"] == {"form": {}}


async def test_elicitation_form_round_trip(agent: Path, tmp_path: Path) -> None:
    """A form elicitation becomes questions, and the answers go back typed (T3 elicitationForm.ts).

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    events = []
    try:
        async for event in provider.run_turn(_config(tmp_path, env=_fake_env()), "ask"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert not await provider.respond_input("unknown", {})
                assert await provider.respond_input(event.request_id, {"color": ["blue"], "count": ["3"]})
    finally:
        await provider.close()
    assert events[0] == UserInputRequested(
        "elic-1",
        (
            InputQuestion("color", "Pick", "", (InputOption("red"), InputOption("blue"))),
            InputQuestion("count", "Pick", "Count"),
        ),
    )
    assert events[1:] == [
        TextDelta(json.dumps({"action": "accept", "content": {"color": "blue", "count": 3}}, sort_keys=True)),
        TurnCompleted("s1"),
    ]


async def test_interrupt_cancels_open_elicitation(agent: Path, tmp_path: Path) -> None:
    """interrupt() answers an open question with ``cancel`` before ``session/cancel``.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN.create()
    provider._binary = str(agent)
    events = []
    try:
        async for event in provider.run_turn(_config(tmp_path, env=_fake_env()), "ask"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                await provider.interrupt()
    finally:
        await provider.close()
    assert events[-1] == TurnCompleted("s1", "interrupted")
    assert [e["result"] for e in _log(tmp_path) if e.get("id") == "elic-1"] == [{"action": "cancel"}]
    assert _requests(tmp_path, "session/cancel") == [{"sessionId": "s1"}]


@pytest.mark.parametrize("offers_plan", [True, False])
async def test_a_required_plan_mode_that_the_agent_does_not_offer_stops_the_turn(
    agent: Path, tmp_path: Path, offers_plan: bool
) -> None:
    """A subagent of a planning chat gets no prompt on an agent that could only be asked not to write.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        offers_plan: Whether the agent has a plan mode.
    """
    modes = {"currentModeId": "default", "availableModes": [{"id": "default"}, *([{"id": "plan"}] * offers_plan)]}
    provider = _PLAIN.create()
    provider._binary = str(agent)
    config = _config(tmp_path, env=_fake_env(modes=modes), interaction_mode="plan", plan_required=True)
    try:
        events = await _turn(provider, config, "hi")
    finally:
        await provider.close()
    assert len(_requests(tmp_path, "session/prompt")) == int(offers_plan)
    end = events[-1]
    assert isinstance(end, TurnCompleted)
    assert (end.stop_reason == "end_turn") is offers_plan
    assert offers_plan or "no plan mode" in str(end.error)


@pytest.mark.parametrize("factory", [antigravity.PROVIDER, kiro.PROVIDER, copilot.PROVIDER, _PLAIN])
@pytest.mark.parametrize("offered", ["none", "unknown", "mode", "option"])
@pytest.mark.parametrize(
    ("typed", "sent"),
    [("/deploy now", "/deploy now"), ("/$style a.py", "$style a.py"), ("/tmp/a.py fix it", None), ("fix it", None)],
)
async def test_a_command_goes_to_a_planning_agent_only_in_an_enforced_plan_mode(
    factory: AcpProviderFactory, offered: str, typed: str, sent: str | None, agent: Path, tmp_path: Path
) -> None:
    """A command carries no plan instructions, so without a plan mode it never reaches the agent.

    Args:
        factory: The provider.
        offered: How the agent offers its plan mode, if it does.
        typed: The user's message.
        sent: The command's text, or ``None`` for a message that carries the instructions.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    planner = {"unknown": [{"id": "special_planner"}], "mode": [{"id": "plan"}]}.get(offered, [])
    modes = {"currentModeId": "default", "availableModes": [{"id": "default"}, *planner]}
    values = [{"value": "build", "name": "Build"}, {"value": "plan", "name": "Plan"}]
    option = {"id": "how", "category": "mode", "type": "select", "currentValue": "build", "options": values}
    commands = [{"name": "deploy"}, {"name": "$style"}]
    env = _fake_env(modes=modes, commands=commands, options=[option] * (offered == "option"))
    provider = factory._session_class(str(agent))
    try:
        events = await asyncio.wait_for(_turn(provider, _config(tmp_path, env=env, interaction_mode="plan"), typed), 20)
    finally:
        await provider.close()
    texts = [prompt["prompt"][0]["text"] for prompt in _requests(tmp_path, "session/prompt")]
    end = events[-1]
    assert isinstance(end, TurnCompleted)
    if sent is None:
        assert len(texts) == 1
        assert acp._PLAN_INSTRUCTIONS in texts[0]
        assert typed in texts[0]
    elif offered in ("mode", "option"):
        assert texts == [sent]
    else:
        assert texts == []
        assert end.stop_reason == "error"
        assert "no plan mode" in str(end.error)


@pytest.mark.parametrize("factory", [antigravity.PROVIDER, kiro.PROVIDER, copilot.PROVIDER, _PLAIN])
@pytest.mark.parametrize("mode", list(ChatMode))
@pytest.mark.parametrize("typed", ["approve execute", "/approve execute"])
async def test_a_plan_turn_asks_before_a_tool_and_the_next_turn_has_the_chats_mode(
    factory: AcpProviderFactory, mode: ChatMode, typed: str, agent: Path, tmp_path: Path
) -> None:
    """The chat's own mode must not answer the questions of a plan turn, and it answers again after that turn.

    Args:
        factory: The provider.
        mode: The chat's mode.
        typed: The message of the plan turn.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    caps = {"loadSession": True, "sessionCapabilities": {"resume": {}}}
    modes = {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "plan"}]}
    # agy has its modes only in an option, which each turn sets for the chat's mode.
    agy_option = {
        "id": "mode",
        "category": "mode",
        "type": "select",
        "options": [{"value": value} for value in ("default", "auto", "plan")],
    }
    asked = []
    for interaction_mode, resume_id in (("default", None), ("plan", "s1"), ("default", "s1")):
        current = "plan" if len(asked) == 2 else "default"
        if factory is antigravity.PROVIDER:
            offers = {"options": [{**agy_option, "currentValue": current}]}
        else:
            offers = {"modes": {**modes, "currentModeId": current}, "options": [_AUTOPILOT_OPTION]}
        env = _fake_env(commands=[{"name": "approve"}], caps=caps, **offers)
        provider = factory._session_class(str(agent))
        config = _config(tmp_path, mode, env=env, interaction_mode=interaction_mode, resume_id=resume_id)
        try:
            events = await asyncio.wait_for(_turn(provider, config, typed, ApprovalDecision.DECLINE), 20)
        finally:
            await provider.close()
        asked.append(any(isinstance(event, ApprovalRequested) for event in events))
    before, plan, after = asked
    assert plan
    assert after is before
    if mode is ChatMode.FULL_ACCESS:
        assert not after
    # The fake starts with autopilot on, and only Kiro's own sessions know the option.
    autopilot = [r["value"] for r in _requests(tmp_path, "session/set_config_option") if r["configId"] == "autopilot"]
    own = [] if mode is ChatMode.FULL_ACCESS else ["off"]
    assert autopilot == ([*own, "off", *own] if factory is kiro.PROVIDER else [])
    if factory is antigravity.PROVIDER:
        chosen = [r["value"] for r in _requests(tmp_path, "session/set_config_option") if r["configId"] == "mode"]
        own = ["auto"] if mode is ChatMode.AUTO else []
        assert chosen == [*own, "plan", *(own or ["default"])]
    else:
        assert [r["modeId"] for r in _requests(tmp_path, "session/set_mode")] == ["plan", "default"]


async def test_a_planning_agent_with_no_command_list_gets_no_command(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command that no list could check is still a command, so it needs an enforced plan mode too."""
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 0.0)
    provider = kiro.PROVIDER._session_class(str(agent))
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env(), interaction_mode="plan"), "/gone x")
    finally:
        await provider.close()
    assert _requests(tmp_path, "session/prompt") == []
    assert "no plan mode" in str(events[-1].error)


async def test_plan_mode_switches_and_restores_session_mode(agent: Path, tmp_path: Path) -> None:
    """A plan turn sets the plan mode; a resumed default turn leaves plan mode and says so (T3).

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    modes = {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "plan"}]}
    thought = {
        "id": "thought",
        "category": "thought_level",
        "type": "select",
        "currentValue": "low",
        "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}],
    }
    still_plan = {**modes, "currentModeId": "plan"}
    turns = (
        (_fake_env(modes=modes, options=[thought]), "plan", TurnOptions(effort="high"), None),
        (_fake_env(modes=still_plan, options=[thought], caps={"loadSession": True}), "default", TurnOptions(), "s1"),
    )
    results = []
    for env, interaction_mode, options, resume_id in turns:
        provider = _PLAIN.create()
        provider._binary = str(agent)
        try:
            results.append(
                await _turn(
                    provider,
                    _config(tmp_path, env=env, interaction_mode=interaction_mode, options=options, resume_id=resume_id),
                    "hi",
                )
            )
        finally:
            await provider.close()
    assert results[0] == [TextDelta("1. Do it"), ProposedPlan("1. Do it"), TurnCompleted("s1")]
    assert results[1] == [TextDelta("1. Do it"), TurnCompleted("s1")]
    assert [p["modeId"] for p in _requests(tmp_path, "session/set_mode")] == ["plan", "default"]
    sets = _requests(tmp_path, "session/set_config_option")
    assert [(p["configId"], p["value"]) for p in sets] == [("thought", "high")]
    prompts = [p["prompt"][0]["text"] for p in _requests(tmp_path, "session/prompt")]
    assert "interaction mode: Plan" in prompts[0]
    assert "<user_request>\nhi\n</user_request>" in prompts[0]
    assert "interaction mode: Default" in prompts[1]


@pytest.mark.usefixtures("no_command_list")
@pytest.mark.parametrize("resume_id", [None, "s1"])
@pytest.mark.parametrize("factory", [antigravity.PROVIDER, kiro.PROVIDER, copilot.PROVIDER, _PLAIN])
async def test_a_command_note_never_joins_the_command(
    factory, resume_id: str | None, agent: Path, tmp_path: Path
) -> None:
    """An agent can run the command's text in a shell, so the user sees that the note did not go.

    Args:
        factory: The provider factory of the flavor.
        resume_id: The earlier session, if any.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = factory.create()
    provider._binary = str(agent)
    config = _config(
        tmp_path,
        env=_fake_env(caps={"loadSession": True, "sessionCapabilities": {"resume": {}}}),
        resume_id=resume_id,
        system_prompt="rules",
        command_note="ask GPT",
    )
    try:
        events = await _turn(provider, config, "/review")
    finally:
        await provider.close()
    [prompt] = _requests(tmp_path, "session/prompt")
    assert prompt["prompt"][0]["text"] == "/review"
    assert COMMAND_NOTE_REFUSED in events


@pytest.mark.usefixtures("no_command_list")
@pytest.mark.parametrize("resume_id", [None, "s1"])
async def test_agy_reads_the_command_note_in_the_instructions_of_a_new_session(
    resume_id: str | None, agent: Path, tmp_path: Path
) -> None:
    """The user gets the notice only when agy did not get the note.

    Args:
        resume_id: The earlier session, if any.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    caps = {"loadSession": True, "sessionCapabilities": {"resume": {}}}
    caps["_meta"] = {"antigravity": {"systemPrompt": {"append": True}}}
    env = _fake_env(caps=caps)
    config = _config(tmp_path, env=env, resume_id=resume_id, system_prompt="ask GPT", command_note="ask GPT")
    try:
        events = await _turn(provider, config, "/review")
    finally:
        await provider.close()
    metas = [params.get("_meta") for params in _requests(tmp_path, "session/new")]
    assert metas == ([] if resume_id else [{"antigravity": {"systemPrompt": {"append": "ask GPT"}}}])
    assert (COMMAND_NOTE_REFUSED in events) == bool(resume_id)


async def test_attachments_follow_prompt_capabilities(agent: Path, tmp_path: Path) -> None:
    """Paths go in the text; an image goes as an image block only when the agent takes images.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    caps = {"promptCapabilities": {"image": True}}
    provider = _PLAIN.create()
    provider._binary = str(agent)
    try:
        await _turn(
            provider,
            _config(tmp_path, env=_fake_env(caps=caps), attachments=(Attachment(image, "a.png", "image/png"),)),
            "hello",
        )
    finally:
        await provider.close()
    blocks = _requests(tmp_path, "session/prompt")[0]["prompt"]
    assert blocks == [
        {"type": "text", "text": f'hello\n\nAttached image "a.png": "{image}"'},
        {"type": "image", "data": "cG5n", "mimeType": "image/png"},
    ]


@pytest.mark.parametrize(("version", "steers"), [("1.5.0", True), ("1.4.9", False)])
async def test_antigravity_steers_with_a_second_prompt(version: str, steers: bool, agent: Path, tmp_path: Path) -> None:
    """agy 1.5.0 and later take a steer as another prompt that carries the turn on (T3 ``steersWithPrompt``).

    Args:
        version: The agy version that the fake agent reports.
        steers: Whether that version takes a steer.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    events = []
    env = _fake_env(agent_info={"name": "agy", "version": version})
    try:
        async for event in provider.run_turn(_config(tmp_path, env=env), "steer-first"):
            events.append(event)
            if event == TextDelta("started"):
                assert await provider.steer("steer-second") is steers
                if not steers:
                    await provider.interrupt()
    finally:
        await provider.close()
    if steers:
        assert events == [TextDelta("started"), TextDelta("steered"), TurnCompleted("s1")]
    else:
        assert events[-1] == TurnCompleted("s1", "interrupted")


@pytest.mark.parametrize(
    ("message", "taken"),
    [
        ("steer-read", True),
        ("steer-early", True),
        ("steer-slow", False),
        ("steer-exit", False),
        ("steer-late", False),
        ("steer-refused", False),
    ],
)
async def test_kiro_steers_the_running_turn(message: str, taken: bool, agent: Path, tmp_path: Path) -> None:
    """A steer counts only once Kiro reads it, so one that it drops goes to the next turn; its note stays hidden.

    Args:
        message: The steer, which picks what the fake agent does with it.
        taken: Whether the running turn took it.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = kiro.PROVIDER.create()
    provider._binary = str(agent)
    assert "steer" in kiro.PROVIDER.capabilities
    assert await provider.steer(message) is False
    steers: list[asyncio.Task[bool]] = []
    events = []
    try:
        async for event in provider.run_turn(_config(tmp_path, env=_fake_env()), "steer-first"):
            events.append(event)
            if event == TextDelta("started"):
                steers.append(asyncio.create_task(provider.steer(message)))
                if message == "steer-refused":
                    assert await steers[0] is taken
                if message == "steer-slow":
                    assert not (await asyncio.wait(steers, timeout=0.2))[0]
                if message in ("steer-slow", "steer-refused"):
                    await provider.interrupt()
        assert await steers[0] is taken
    finally:
        await provider.close()
    assert _requests(tmp_path, "_session/steer") == [{"sessionId": "s1", "message": message}]
    if message in ("steer-read", "steer-early"):
        text = "".join(event.text for event in events if isinstance(event, TextDelta))
        assert text == "starteda [STOP] b  c"


@pytest.mark.parametrize(
    ("message", "stop_reason"),
    [("steer-exit", "error"), ("steer-error", "end_turn"), ("steer-unread", "interrupted")],
)
async def test_a_prompt_steer_that_the_agent_drops_goes_to_the_next_turn(
    message: str, stop_reason: str, agent: Path, tmp_path: Path
) -> None:
    """An exit, a refusal and a Stop before agy takes the steer give ``False``; a refusal does not end the turn.

    Args:
        message: The steer, which picks what the fake agent does with it.
        stop_reason: How the turn ends.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    steers: list[asyncio.Task[bool]] = []
    events = []
    env = _fake_env(agent_info={"name": "agy", "version": "1.5.0"})
    try:
        async for event in provider.run_turn(_config(tmp_path, env=env), "steer-first"):
            events.append(event)
            if event == TextDelta("started"):
                steers.append(asyncio.create_task(provider.steer(message)))
                if message == "steer-unread":
                    assert not (await asyncio.wait(steers, timeout=0.2))[0]
                    await provider.interrupt()
                if message == "steer-error":
                    assert await steers[0] is False
                    # The next poll offers the message again; the turn sends no second prompt for it.
                    assert await provider.steer(message) is False
        assert await steers[0] is False
    finally:
        await provider.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == stop_reason
    assert len(_requests(tmp_path, "session/prompt")) == 2


@pytest.mark.parametrize("factory", [copilot.PROVIDER, _PLAIN])
def test_an_acp_agent_with_no_steer_method_does_not_offer_it(factory: Any) -> None:
    """The frontend stops the turn and sends a new one when the flag is missing.

    Args:
        factory: The provider.
    """
    assert "steer" not in factory.capabilities


@pytest.mark.parametrize("planning", [True, False])
async def test_a_steer_into_a_planning_turn_carries_the_plan_instructions(
    planning: bool, agent: Path, tmp_path: Path
) -> None:
    """A steer is a prompt of its own, so a ``$name`` skill in it must not go to the agent alone.

    Args:
        planning: Whether the turn runs in plan mode.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = antigravity.PROVIDER.create()
    provider._binary = str(agent)
    env = _fake_env(agent_info={"name": "agy", "version": "1.5.0"}, commands=[{"name": "$style"}])
    config = _config(tmp_path, env=env, interaction_mode="plan" if planning else "default")
    try:
        async for event in provider.run_turn(config, "steer-first"):
            if event == TextDelta("started"):
                assert await provider.steer("$style steer-second") is True
    finally:
        await provider.close()
    steered = _requests(tmp_path, "session/prompt")[1]["prompt"][0]["text"]
    assert "$style steer-second" in steered
    assert (acp._PLAN_INSTRUCTIONS in steered) is planning


async def test_registry_flavor_failures_usage_and_subagents(agent: Path, tmp_path: Path) -> None:
    """Vibe's rate limit and retry notice, GLM's prompt usage and Devin's subagent item follow T3.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    archive = _fake_agent_archive(tmp_path, agent)
    agents = [_binary_agent(agent_id, archive) for agent_id in ("mistral-vibe", "glm-acp-agent", "devin")]
    catalog, _ = _catalog(tmp_path, _registry(agents), archive)
    await catalog.refresh()
    by_id = {factory.provider_id.removeprefix("acp:"): factory for factory in acp_registry.providers(catalog)}
    assert all(factory.capabilities == AcpChatProvider.capabilities for factory in by_id.values())
    results = {}
    for agent_id, prompt in (("mistral-vibe", "vibe-limit"), ("glm-acp-agent", "glm-usage"), ("devin", "devin-sub")):
        provider = by_id[agent_id].create()
        try:
            results[agent_id] = await _turn(provider, _config(tmp_path, env=_fake_env()), prompt)
        finally:
            await provider.close()
    assert results["mistral-vibe"][:2] == [
        Notice("warning", "backing off", "rate_limit"),
        Notice("error", "Rate limited", "rate_limit"),
    ]
    assert results["mistral-vibe"][-1].stop_reason == "error"
    assert results["glm-acp-agent"] == [
        UsageUpdated(15, input_tokens=10, cached_input_tokens=4, output_tokens=5, reasoning_tokens=0, turn_total=True),
        TurnCompleted("s1"),
    ]
    assert results["devin"] == [
        ToolStarted("d2", "other", "Task", {}, kind="subagent"),
        TextDelta("sub", parent_call_id="d2"),
        ToolFinished("d2", "no", True),
        TurnCompleted("s1"),
    ]


def test_kiro_copilot_hooks() -> None:
    """Kiro offers Always allow only without a one-time choice; Copilot's task tool is a subagent item."""
    once = {"optionId": "o", "kind": "allow_once"}
    always = {"optionId": "a", "kind": "allow_always"}
    provider = kiro.PROVIDER.create()
    assert provider.session_scope([once, always]) is False
    assert provider.session_scope([always]) is True
    task = {"kind": "other", "title": "task", "rawInput": {"agent_type": "explore", "prompt": "look"}}
    assert copilot.PROVIDER.create().tool_kind(task) == "subagent"
    assert copilot.PROVIDER.create().tool_kind({"kind": "execute", "title": "ls"}) == "command"


async def test_copilot_groups_subagent_events_under_task(agent: Path, tmp_path: Path) -> None:
    """Copilot's raw events put a subagent's text and tools under its task, and end the task (T3 ``copilotAcp``).

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = copilot.PROVIDER.create()
    provider._binary = str(agent)
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "copilot-sub")
    finally:
        await provider.close()
    meta = _requests(tmp_path, "initialize")[0]["clientCapabilities"]["_meta"]["github.com/copilot"]
    assert "subagent.started" in meta["events"]
    assert events == [
        ToolStarted("k1", "other", "task", {"agent_type": "explore", "prompt": "look"}, kind="subagent"),
        TextDelta("sub", parent_call_id="k1"),
        ToolStarted("k2", "execute", "ls", {}, kind="command", parent_call_id="k1"),
        ToolFinished("k2", "", False, (), None),
        ToolFinished("k1", "", False, (), None),
        TextDelta("main"),
        TurnCompleted("s1"),
    ]


async def test_copilot_tool_identity_background_task_compaction_and_idle(agent: Path, tmp_path: Path) -> None:
    """Copilot names MCP and search tools, ends background tasks, compacts and ends at idle (T3 ``copilotAcp``).

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = copilot.PROVIDER.create()
    provider._binary = str(agent)
    try:
        events = await asyncio.wait_for(_turn(provider, _config(tmp_path, env=_fake_env()), "copilot-more"), 10)
    finally:
        await provider.close()
    task_input = {"agent_type": "explore", "prompt": "p", "mode": "background"}
    assert events == [
        ToolStarted("m1", "github.find", "github-find", {}, kind="mcp_tool", mcp_server="github", mcp_tool="find"),
        ToolFinished("m1", "", False, (), None),
        ToolStarted("g1", "search", "grep", {}, kind="web_search"),
        ToolFinished("g1", "", False, (), None),
        ToolStarted("b1", "other", "task", task_input, kind="subagent"),
        ToolOutputDelta("b1", "launched"),
        ContextCompacted(),
        ToolFinished("b1", "boom", True),
        TextDelta("done"),
        TurnCompleted("s1"),
    ]


def test_tool_changes_reads_v2_changes_and_patch() -> None:
    """ACP v2 ``changes`` give one change per entry, and a single change carries its patch (T3 runtimeModel)."""
    hunk = "@@ -1 +1 @@\n-a\n+b\n"
    single = {
        "type": "diff",
        "changes": [{"operation": "rename", "path": "new.py", "oldPath": "old.py"}],
        "patch": {"format": "git_patch", "text": hunk},
    }
    many = {
        "type": "diff",
        "changes": [
            {"operation": "copy", "path": "c.py", "oldPath": " src.py "},
            {"operation": "move", "path": "m.py", "oldPath": "was.py"},
            {"operation": "delete", "path": "d.py"},
            {"operation": "", "path": "skip.py"},
        ],
    }
    patch = f'diff --git "a/old.py" "b/new.py"\n--- "a/old.py"\n+++ "b/new.py"\n{hunk}'
    assert tool_changes({"content": [single, many]}) == (
        FileChange("new.py", "modify", patch, "old.py"),
        FileChange("c.py", "copy", old_path="src.py"),
        FileChange("m.py", "move", old_path="was.py"),
        FileChange("d.py", "delete"),
    )
    omitted = {**single, "patch": {"format": "omitted"}}
    assert tool_changes({"content": [single, omitted]}) == (FileChange("new.py", "modify", old_path="old.py"),) * 2


async def test_a_steer_after_the_turn_end_is_queued_is_refused() -> None:
    """A steer between the queued turn end and its read is refused, as T3 refuses a finalized turn."""
    provider = AcpChatProvider("agent")
    provider._prompting = True
    provider._queue_end(TurnCompleted("s1"))
    assert await provider.steer_with_prompt("late") is False
    assert provider._prompt_tasks == []


@pytest.mark.parametrize(
    ("model", "levels"),
    [
        ("claude-opus-4.6", ("low", "medium", "high", "max")),
        ("claude-opus-5.6", ("low", "medium", "high", "xhigh", "max")),
        ("claude-nova-6", ("low", "medium", "high", "xhigh", "max")),
        ("claude-haiku-4.5", ()),
        ("gpt-6.1-sol", ("none", "low", "medium", "high", "xhigh", "max")),
        ("gpt-5.4", ()),
        ("auto", ()),
        ("deepseek-9", ()),
    ],
)
def test_kiro_gives_a_new_model_the_levels_of_its_family(model: str, levels: tuple[str, ...]) -> None:
    """A Claude or GPT model that is newer than the table keeps its effort slider.

    Args:
        model: The model id that Kiro lists.
        levels: The expected levels.
    """
    assert kiro.model_efforts(model) == levels


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("factory", [antigravity.PROVIDER, kiro.PROVIDER, copilot.PROVIDER])
async def test_a_listed_command_goes_out_alone(
    factory: AcpProviderFactory, resumed: bool, agent: Path, tmp_path: Path
) -> None:
    """The agent's own list reaches the chat, and a command of it is the whole first text, also in a resumed session."""
    commands = [{"name": "deploy", "description": "Ship it", "input": {"hint": "target"}}, {"name": "$style"}]
    env = _fake_env(commands=commands, caps={"loadSession": True, "sessionCapabilities": {"resume": {}}})
    for typed, sent in (("/deploy prod now", "/deploy prod now"), ("/$style a.py", "$style a.py")):
        provider = factory._session_class(str(agent))
        config = _config(tmp_path, env=env, resume_id="s1" if resumed else None, command_note="Note")
        events = await asyncio.wait_for(_turn(provider, config, typed), 20)
        await provider.close()
        listed = next(event for event in events if isinstance(event, CommandsListed))
        assert [row["name"] for row in listed.rows] == ["deploy", "$style"]
        assert _requests(tmp_path, "session/prompt")[-1]["prompt"][0]["text"] == sent


async def test_the_list_of_an_agent_that_ended_is_not_full(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quiet time after the agent's process ended says nothing about the list, so a later read tries again."""
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 1.0)
    env = {**os.environ, **_fake_env(commands=[{"name": "deploy"}])}
    monkeypatch.setattr(_PlainChatProvider, "launch_env", lambda _self: env)
    for ends in (False, True):
        session = _PlainChatProvider(str(agent))
        seen = []
        async for rows, full in session.list_commands(tmp_path):
            seen.append(([row.name for row in rows], full))
            if ends and not full and session._proc is not None:
                session._proc.kill()
        assert seen[0] == (["deploy"], False)
        assert any(full for _, full in seen) is not ends


async def test_an_agent_decides_what_an_unlisted_command_means(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name outside the list goes out as it is, with the plan text in plan mode; no list gives a notice."""
    provider = kiro.PROVIDER._session_class(str(agent))
    config = _config(tmp_path, env=_fake_env(commands=[{"name": "deploy"}]))
    events = await asyncio.wait_for(_turn(provider, config, "/gone x"), 20)
    assert events[-1] == TurnCompleted("s1")
    # This fake has no plan mode of its own, so only the text asks for a plan.
    await asyncio.wait_for(_turn(provider, replace(config, interaction_mode="plan"), "/gone x"), 20)
    plain, planned = (call["prompt"][0]["text"] for call in _requests(tmp_path, "session/prompt"))
    assert plain == "/gone x"
    assert acp._PLAN_INSTRUCTIONS in planned
    await _turn(provider, config, "/usr/bin is a path")
    assert "/usr/bin is a path" in _requests(tmp_path, "session/prompt")[-1]["prompt"][0]["text"]
    await provider.close()
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 0.0)
    silent = kiro.PROVIDER._session_class(str(agent))
    events = await asyncio.wait_for(_turn(silent, _config(tmp_path, env=_fake_env()), "/gone x"), 20)
    await silent.close()
    assert COMMAND_LIST_MISSING in events
    assert _requests(tmp_path, "session/prompt")[-1]["prompt"][0]["text"] == "/gone x"


@pytest.mark.parametrize("mode", ["default", "plan"])
async def test_a_stop_ends_the_wait_for_the_command_list_at_once(
    mode: str, agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can stop the turn during the wait, and then the command gives no error, also in plan mode."""
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 600.0)
    provider = kiro.PROVIDER._session_class(str(agent))
    waits = asyncio.Event()
    resolve = provider._commands.resolve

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

    monkeypatch.setattr(provider._commands, "resolve", tell)
    config = _config(tmp_path, env=_fake_env(), interaction_mode=mode)
    turn = asyncio.create_task(_turn(provider, config, "/deploy"))
    try:
        async with asyncio.timeout(20):
            await waits.wait()
            await provider.interrupt()
            events = await turn
    finally:
        await provider.close()
    assert events[-1] == TurnCompleted("s1", "interrupted")
    assert _requests(tmp_path, "session/prompt") == []


async def test_antigravity_keeps_the_commands_of_a_model_listing(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``agy`` never starts for its commands; the model listing that the user started supplies them."""
    monkeypatch.setattr(cli_commands, "_lists", type(cli_commands._lists)())
    fake = tmp_path / "agy-with-commands"
    commands = json.dumps([{"name": "goal"}])
    fake.write_text(
        f"#!/bin/sh\nexport FAKE_LOG={tmp_path}/log.jsonl FAKE_COMMANDS='{commands}'\nexec {agent} \"$@\"\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(fake))
    assert await cli_commands.listing(antigravity.PROVIDER, None, {}) == ([], False)
    assert not (tmp_path / "log.jsonl").exists()
    await antigravity.PROVIDER.list_models()
    assert [row["name"] for row in (await cli_commands.listing(antigravity.PROVIDER, None, {}))[0]] == ["goal"]
    assert _requests(tmp_path, "session/prompt") == []


_LONG_LIMIT = "The monthly usage limit has been reached"
_QUOTA = {"errorType": "quota", "message": "x"}


@pytest.mark.parametrize(
    ("factory", "failure", "limited"),
    [
        (kiro.PROVIDER, {"error": {"code": -32000, "message": _LONG_LIMIT}}, True),
        (kiro.PROVIDER, {"error": {"code": -32603, "message": "Internal error", "data": _LONG_LIMIT}}, True),
        (kiro.PROVIDER, {"error": {"code": -32000, "message": "Too many requests have been sent recently"}}, False),
        (antigravity.PROVIDER, {"error": {"code": -32603, "message": "QUOTA_EXHAUSTED"}}, True),
        (antigravity.PROVIDER, {"error": {"code": -32603, "message": "Individual quota reached."}}, True),
        (antigravity.PROVIDER, {"error": {"code": -32603, "message": "RATE_LIMIT_EXCEEDED"}}, False),
        (antigravity.PROVIDER, {"error": {"code": -32603, "message": "MODEL_CAPACITY_EXHAUSTED"}}, False),
        (copilot.PROVIDER, {"events": [_QUOTA], "error": {"code": -32603, "message": "x"}}, True),
        (
            copilot.PROVIDER,
            {"events": [{"errorCode": "free_quota_exceeded"}], "error": {"code": -32603, "message": "x"}},
            True,
        ),
        (
            copilot.PROVIDER,
            {
                "events": [{"errorType": "rate_limit", "errorCode": "user_weekly_rate_limited"}, {"errorCode": {}}],
                "error": {"code": -32603, "message": "x"},
            },
            True,
        ),
        (
            copilot.PROVIDER,
            {
                "events": [{"errorType": "rate_limit", "errorCode": "rate_limited"}],
                "error": {"code": -32603, "message": "x"},
            },
            False,
        ),
        (copilot.PROVIDER, {"error": {"code": -32603, "message": "quota"}}, False),
    ],
)
async def test_only_the_agents_own_words_for_a_used_up_plan_are_a_usage_limit(
    agent: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    factory: AcpProviderFactory,
    failure: dict[str, Any],
    limited: bool,
) -> None:
    """The limit comes before the end of the turn; a short rate limit and another error give none.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
        factory: The CLI's factory.
        failure: The raw events and the error of the prompt.
        limited: Whether the plan is used up.
    """
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(agent))
    provider = factory.create()
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "fail " + json.dumps(failure))
    finally:
        await provider.close()
    assert [event for event in events if isinstance(event, UsageLimitReached)] == [UsageLimitReached()] * limited
    assert events[-1].stop_reason == "error"


@pytest.mark.parametrize("ending", [{"error": {"code": -32603, "message": "Internal error"}}, {}])
async def test_the_error_of_a_copilot_session_is_the_error_of_the_turn(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: dict[str, Any]
) -> None:
    """The chat shows Copilot's own words, also when the prompt itself ends as usual.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
        ending: How the prompt ends.
    """
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(agent))
    words = "You have used all your premium requests for this month."
    failure = {"events": [{"errorType": "quota", "message": words}], **ending}
    provider = copilot.PROVIDER.create()
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), "fail " + json.dumps(failure))
        after = await _turn(provider, _config(tmp_path, env=_fake_env()), "hello")
    finally:
        await provider.close()
    assert events == [UsageLimitReached(), TurnCompleted("s1", "error", words)]
    assert after[-1] == TurnCompleted("s1")


@pytest.mark.parametrize("option", [True, False])
async def test_a_model_the_user_added_goes_out_although_the_cli_does_not_list_it(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: bool
) -> None:
    """An added model reaches the CLI; a model that nobody listed or added does not.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
        option: Whether the agent sets its model by a config option.
    """
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(agent))
    monkeypatch.setattr(acp.cli_settings, "value_for", lambda _cli, key: ["mine"] if key == "customModels" else None)
    models = {"currentModelId": "m1", "availableModels": [{"modelId": "m1", "name": "M1"}]}
    env = _fake_env(options=[_MODEL_OPTION]) if option else _fake_env(models=models)
    for model in ("mine", "other"):
        provider = _PLAIN.create()
        try:
            events = await _turn(provider, _config(tmp_path, env=env, model=model), "hello")
        finally:
            await provider.close()
        assert events[-1] == TurnCompleted("s1")
    sent = [params["value"] for params in _requests(tmp_path, "session/set_config_option")]
    sent += [params["modelId"] for params in _requests(tmp_path, "session/set_model")]
    assert sent == ["mine"]


async def test_a_zero_usage_never_replaces_the_context_report(agent: Path, tmp_path: Path) -> None:
    """The end of a turn keeps the context size that the CLI reported, and adds the counts of the prompt."""
    assert acp.prompt_usage({"usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}}) is None
    usage = acp.prompt_usage({"usage": {"inputTokens": 10, "outputTokens": 5}})
    assert usage is not None
    total = acp.add_usage(usage, usage)
    assert (total.input_tokens, total.output_tokens) == (20, 10)


def _session_env(monkeypatch: pytest.MonkeyPatch, agent: Path, **values: Any) -> None:
    """Configure the fake agent of a provider that starts with no session config.

    Args:
        monkeypatch: The patcher.
        agent: The fake ACP agent executable.
        **values: The values for :func:`_fake_env`.
    """
    env = _fake_env(**values)
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(agent))
    monkeypatch.setattr(_PlainChatProvider, "launch_env", lambda _self: env)


async def test_the_agent_lists_its_sessions_of_a_folder(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page is read once, and a session of another folder is left out.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
    """
    pages = {
        "": {
            "sessions": [
                {"sessionId": "a", "cwd": str(tmp_path), "title": " One ", "updatedAt": "2026-01-02T00:00:00Z"},
                {"sessionId": "b", "cwd": "/elsewhere", "title": "Two"},
                {"sessionId": 3},
            ],
            "nextCursor": "p2",
        },
        "p2": {"sessions": [{"sessionId": "c"}], "nextCursor": "p2"},
    }
    _session_env(monkeypatch, agent, caps={"sessionCapabilities": {"list": {}}}, pages=pages)
    assert await _PLAIN.create().list_sessions(tmp_path, 10) == [
        acp.AcpSession("a", "One", "2026-01-02T00:00:00Z"),
        acp.AcpSession("c", "", None),
    ]
    assert _requests(tmp_path, "session/list") == [
        {"cwd": str(tmp_path)},
        {"cwd": str(tmp_path), "cursor": "p2"},
    ]
    assert len(await _PLAIN.create().list_sessions(tmp_path, 1)) == 1


async def test_an_agent_without_a_session_list_says_so(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No request goes to an agent that does not offer the list.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
    """
    _session_env(monkeypatch, agent)
    with pytest.raises(acp.AcpError, match="session/list"):
        await _PLAIN.create().list_sessions(tmp_path, 10)
    assert _requests(tmp_path, "session/list") == []


async def test_the_history_of_a_session_comes_from_its_replay(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chunks of one speaker join, and no prompt goes out.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
    """
    history = [
        ("user_message_chunk", "ques"),
        ("user_message_chunk", "tion"),
        ("agent_thought_chunk", "hm"),
        ("agent_message_chunk", "answer"),
    ]
    _session_env(monkeypatch, agent, caps={"loadSession": True}, history=history)
    assert await _PLAIN.create().read_history(tmp_path, "s1") == [
        ("assistant", "old history"),
        ("user", "question"),
        ("assistant", "answer"),
    ]
    assert _requests(tmp_path, "session/prompt") == []


async def test_a_fork_uses_the_agents_own_copy_of_the_session(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fork leaves the source alone; without support the turn fails as a resume, so the chat replays.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(acp, "find_cli", lambda _name: str(agent))
    assert "fork" in kiro.PROVIDER.capabilities
    results = []
    for caps in ({"loadSession": True, "sessionCapabilities": {"fork": {}}}, {"loadSession": True}):
        provider = kiro.PROVIDER.create()
        config = _config(tmp_path, env=_fake_env(caps=caps), resume_id="old", fork=True)
        try:
            results.append((await _turn(provider, config, "hello"))[-1])
        finally:
            await provider.close()
    assert [call["sessionId"] for call in _requests(tmp_path, "session/fork")] == ["old"]
    assert _requests(tmp_path, "session/load") == []
    assert results[0].stop_reason == "end_turn"
    assert results[0].resume_id == "s1"
    assert results[1].resume_failed


@pytest.mark.parametrize("steps", range(4))
@pytest.mark.parametrize("wait", ["apply", "list"])
async def test_a_cancel_that_comes_with_the_late_model_option_ends_the_wait(
    wait: str, steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel ends the wait for Kiro's late model option, also when the option arrives with it.

    Args:
        wait: Whether a turn or the model list waits.
        steps: The loop steps between the option and the cancel.
        monkeypatch: Replaces the CLI, and the work that follows the wait.
    """
    provider = kiro.PROVIDER.create()
    after = asyncio.Event()
    monkeypatch.setattr(provider, "_start", AsyncMock())
    monkeypatch.setattr(provider, "_request", AsyncMock(return_value={"sessionId": "s1"}))
    monkeypatch.setattr(provider, "_with_efforts", lambda *_: after.wait())
    monkeypatch.setattr(provider, "_set_config", lambda *_: after.wait())
    waiting = asyncio.create_task(provider._apply_model("m1") if wait == "apply" else provider.list_models())
    await asyncio.sleep(0.01)
    provider._config_options = [
        {"id": "model", "category": "model", "type": "select", "currentValue": "m0", "options": [{"value": "m1"}]}
    ]
    provider._options_changed.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting}, timeout=0.2)
    ended = waiting.cancelled()
    waiting.cancel()
    assert ended


@pytest.mark.parametrize("steps", range(4))
async def test_a_cancel_that_comes_with_the_end_of_an_install_ends_the_turn(
    steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel ends the turn, also when the program that installs the agent ends at the same moment.

    Args:
        steps: The loop steps between the program's end and the cancel.
        monkeypatch: Replaces the program.
    """
    asked = asyncio.Event()
    ended = asyncio.Event()

    async def communicate() -> tuple[bytes, bytes]:
        """Hold the output until the test ends the program.

        Returns:
            The empty output.
        """
        asked.set()
        await ended.wait()
        return b"", b""

    program = SimpleNamespace(communicate=communicate, returncode=0)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=program))
    monkeypatch.setattr(acp_registry, "kill_cli", AsyncMock())

    async def turn() -> None:
        """Install the agent, and then go on with the turn."""
        await acp_registry._run("npm", [], {})
        await asyncio.Event().wait()

    waiting = asyncio.create_task(turn())
    async with asyncio.timeout(5):
        await asked.wait()
    ended.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.wait({waiting}, timeout=0.2)
    stopped = waiting.cancelled()
    waiting.cancel()
    assert stopped


async def _texts(
    factory: AcpProviderFactory, agent: Path, tmp_path: Path, turns: list[tuple[str, dict[str, Any]]], **env: Any
) -> list[str]:
    """Run turns of one session, each in its own process as a chat does, and return the texts that the agent got.

    Args:
        factory: The provider.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        turns: The message and the config fields of each turn.
        **env: The fake agent's settings.

    Returns:
        The prompt texts.
    """
    caps = {"loadSession": True}
    resume_id = None
    for prompt, fields in turns:
        provider = factory._session_class(str(agent))
        values: dict[str, Any] = {"system_prompt": "be brief", "resume_id": resume_id, **fields}
        try:
            config = _config(tmp_path, env=_fake_env(caps=caps, **env), **values)
            await asyncio.wait_for(_turn(provider, config, prompt), 20)
        finally:
            await provider.close()
        resume_id = "s1"
    return [call["prompt"][0]["text"] for call in _requests(tmp_path, "session/prompt")]


@pytest.mark.usefixtures("no_command_list")
@pytest.mark.parametrize("factory", [kiro.PROVIDER, copilot.PROVIDER, _PLAIN])
async def test_a_session_gets_skynets_note_once(factory: AcpProviderFactory, agent: Path, tmp_path: Path) -> None:
    """The first message brings the note, the next ones do not, and a changed note goes out again.

    Args:
        factory: The provider.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    turns = [("hello", {}), ("hello", {}), ("hello", {"system_prompt": "be long"})]
    first, second, third = await _texts(factory, agent, tmp_path, turns)
    assert "be brief" in first
    assert first.endswith("<user_request>\nhello\n</user_request>")
    assert acp._DEFAULT_INSTRUCTIONS not in first
    assert second == "hello"
    assert "be long" in third


async def test_the_default_text_goes_out_only_after_a_plan_turn(agent: Path, tmp_path: Path) -> None:
    """Each mode text goes out when the mode changes, not in each turn.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    plan = {"interaction_mode": "plan"}
    turns = [("hello", {}), ("hello", plan), ("hello", plan), ("hello", {}), ("hello", {})]
    texts = await _texts(_PLAIN, agent, tmp_path, turns)
    assert [acp._PLAN_INSTRUCTIONS in text for text in texts] == [False, True, False, False, False]
    assert [acp._DEFAULT_INSTRUCTIONS in text for text in texts] == [False, False, False, True, False]
    assert ["be brief" in text for text in texts] == [True, False, False, False, False]


@pytest.mark.parametrize("between", ["features", 'fail {"error": {"code": -32000, "message": "busy"}}'])
async def test_the_note_goes_out_again_when_the_session_may_not_hold_it(
    between: str, agent: Path, tmp_path: Path
) -> None:
    """A compaction can drop the note, and a refused message did not bring it.

    Args:
        between: The message that compacts the session, or that the agent refuses.
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    # The fake reads the bare message, so the turn that compacts or fails has no note of its own.
    refused = between.startswith("fail")
    before = [("/hold", {"system_prompt": ""})] if refused else [("hello", {})]
    session = {"system_prompt": ""} if refused else {}
    texts = await _texts(_PLAIN, agent, tmp_path, [*before, (between, session), ("hello", {})])
    assert texts[1] == between
    assert "be brief" in texts[2]


@pytest.mark.usefixtures("no_command_list")
async def test_a_refused_message_does_not_count_as_the_note(agent: Path, tmp_path: Path) -> None:
    """The record goes back to what the session held before the message.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    provider = _PLAIN._session_class(str(agent))
    provider._session_id = "s1"
    provider._memory().mode = "default"
    provider._before_prompt = ("", "default")
    assert "be brief" in provider._wrap_prompt("hi", "default", "be brief")
    assert provider._wrap_prompt("hi", "default", "be brief") == "hi"
    provider._request = AsyncMock(side_effect=acp.AcpError("busy"))
    assert await provider._prompt([]) is False
    assert "be brief" in provider._wrap_prompt("hi", "default", "be brief")


async def test_the_turn_after_a_plan_gets_the_mode_that_the_plan_replaced(agent: Path, tmp_path: Path) -> None:
    """The session goes back to the user's mode and option, not to the first ones of the list.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    listed = [{"id": "ask"}, {"id": "code"}, {"id": "plan"}]
    option = {
        "id": "how",
        "category": "mode",
        "type": "select",
        "options": [{"value": value} for value in ("slow", "fast", "plan")],
    }
    for current, value, interaction_mode, resume_id in (
        ("code", "fast", "plan", None),
        ("plan", "plan", "default", "s1"),
    ):
        env = _fake_env(
            modes={"currentModeId": current, "availableModes": listed},
            options=[{**option, "currentValue": value}],
            caps={"loadSession": True},
        )
        provider = _PLAIN._session_class(str(agent))
        try:
            config = _config(tmp_path, env=env, interaction_mode=interaction_mode, resume_id=resume_id)
            await _turn(provider, config, "hello")
        finally:
            await provider.close()
    assert [call["modeId"] for call in _requests(tmp_path, "session/set_mode")] == ["plan", "code"]
    assert [call["value"] for call in _requests(tmp_path, "session/set_config_option")] == ["plan", "fast"]


async def test_the_agents_title_names_the_chat(agent: Path, tmp_path: Path) -> None:
    """A title that the agent cut from Skynet's instructions, or an empty one, names nothing.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
    """
    titles = [" Fix the login ", "", "<skynet_instructions> be b", None]
    updates = [["s1", {"sessionUpdate": "session_info_update", "title": title}] for title in titles]
    script = "script " + json.dumps({"updates": updates, "toolCall": {"toolCallId": "t1", "kind": "execute"}})
    provider = _PLAIN._session_class(str(agent))
    try:
        events = await _turn(provider, _config(tmp_path, env=_fake_env()), script, ApprovalDecision.ACCEPT)
    finally:
        await provider.close()
    assert [event for event in events if isinstance(event, SessionTitled)] == [SessionTitled("Fix the login")]


def test_a_free_text_companion_replaces_the_agents_other_row() -> None:
    """The chat has its own free-text row; without a companion field the agent's row stays."""
    choice = {"type": "string", "oneOf": [{"const": "red", "title": "Red"}, {"const": "other", "title": "Other"}]}
    companion = f"color{acp._COMPANION_SUFFIXES[0]}"
    form = acp.elicitation_form({"requestedSchema": {"properties": {"color": choice, companion: {"type": "string"}}}})
    assert form is not None
    assert [row.label for row in form.questions[0].options] == ["Red"]
    typed = form.respond({"color": ["teal"]})
    assert typed == {"action": "accept", "content": {"color": "other", companion: "teal"}}
    alone = acp.elicitation_form({"requestedSchema": {"properties": {"color": choice}}})
    assert alone is not None
    assert [row.label for row in alone.questions[0].options] == ["Red", "Other"]


@pytest.mark.parametrize("required", [False, True])
def test_a_form_never_goes_with_too_many_choices(required: bool) -> None:
    """A multiple choice above ``maxItems`` cancels the form, also when the field is optional.

    Args:
        required: Whether the form requires the field.
    """
    tags = {"type": "array", "maxItems": 2, "items": {"enum": ["a", "b", "c"]}}
    schema = {"properties": {"tags": tags, "name": {"type": "string"}}, "required": ["tags"] if required else []}
    form = acp.elicitation_form({"requestedSchema": schema})
    assert form is not None
    assert [question.max_selections for question in form.questions] == [2, None]
    assert form.respond({"tags": ["a", "b", "c"], "name": ["x"]}) == {"action": "cancel"}
    assert form.respond({"tags": ["a", "b"], "name": ["x"]}) == {
        "action": "accept",
        "content": {"tags": ["a", "b"], "name": "x"},
    }


def test_a_long_answer_in_one_piece_keeps_its_end() -> None:
    """An answer that comes as one long chunk stays whole (T3 cut it at 64,000 characters)."""
    provider = AcpChatProvider()
    text = "x" * 70_000 + "end"
    update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    provider._on_update({"update": update})
    assert provider._events.get_nowait() == TextDelta(text)


_EXTRA_OPTIONS = [
    {
        "id": "context",
        "name": "Context",
        "category": "model_config",
        "type": "select",
        "currentValue": "200k",
        "options": [{"value": "200k", "name": "200K"}, {"value": "1m", "name": "1M"}],
    },
    {"id": "web", "name": "Web", "category": "model_config", "type": "boolean", "currentValue": False},
    {"id": "yolo", "name": "Yolo", "category": "mode", "type": "boolean", "currentValue": False},
]


async def test_model_options_are_listed_and_set_but_a_mode_never_is(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The menu gets the current model's own options. A pick that the CLI does not offer, or a mode, stays unsent.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Sets the fake agent's options.
    """
    provider = _PlainChatProvider(str(agent))
    monkeypatch.setenv("FAKE_OPTIONS", json.dumps([_MODEL_OPTION, *_EXTRA_OPTIONS]))
    monkeypatch.setattr(provider, "launch_env", lambda: dict(os.environ))
    first, second = await provider.list_models()
    assert [option.row()["type"] for option in first.options] == ["select", "boolean"]
    assert first.options[0].default == "200k"
    assert second.options == ()
    picks = (("context", "1m"), ("web", True), ("yolo", True), ("gone", "x"))
    options = TurnOptions(model_options=picks)
    chat = _PLAIN.create()
    chat._binary = str(agent)
    try:
        await _turn(chat, _config(tmp_path, env=_fake_env(options=_EXTRA_OPTIONS), options=options), "hello")
    finally:
        await chat.close()
    sent = [(p["configId"], p["value"], p.get("type")) for p in _requests(tmp_path, "session/set_config_option")]
    assert sent == [("context", "1m", None), ("web", True, "boolean")]


async def test_a_kiro_agent_never_brings_its_own_autopilot(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch goes out before the model and the chat mode is written again; plan mode keeps its own agent.

    Args:
        agent: The fake ACP agent executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces the requests of the session.
    """
    chat = kiro.PROVIDER.create()
    chat._mode = ChatMode.SUPERVISED
    names = [{"value": "default", "name": "Default"}, {"value": "mine", "name": "Mine"}]
    onoff = [{"value": "on", "name": "On"}, {"value": "off", "name": "Off"}]
    chat._config_options = [
        {"id": "mode", "category": "mode", "type": "select", "currentValue": "default", "options": names},
        {"id": "autopilot", "type": "select", "currentValue": "off", "options": onoff},
    ]
    (model,) = await chat._with_efforts([ProviderModel("m", "M")])
    assert [(o.id, [c.id for c in o.choices], o.default) for o in model.options] == [
        ("agent", ["default", "mine"], "default")
    ]
    sent: list[tuple[str, Any]] = []

    async def write(config_id: str, value: Any) -> None:
        """Note a write.

        Args:
            config_id: The option id.
            value: The value.
        """
        sent.append((config_id, value))

    monkeypatch.setattr(chat, "_set_config", write)
    await chat._apply_agent(TurnOptions(model_options=(("agent", "gone"),)))
    await chat._apply_agent(TurnOptions())
    assert sent == []
    await chat._apply_agent(TurnOptions(model_options=(("agent", "mine"),)))
    assert sent == [("mode", "mine"), ("autopilot", "off")]
