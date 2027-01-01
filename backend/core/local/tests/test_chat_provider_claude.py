"""Tests for the Claude Code chat provider against a fake ``claude`` that speaks stream-json."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from base64 import b64encode
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pypdf import PdfWriter

from core.local import claude_code, claude_messages, cli_update
from core.local.chat_providers import claude, kept_clis
from core.local.chat_providers.base import (
    USER_AWAY,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    ContextCompacted,
    ContextCompacting,
    FileChange,
    GoalUpdated,
    InputOption,
    InputQuestion,
    McpEndpoint,
    Notice,
    PlanStep,
    PlanUpdated,
    PromptSuggestions,
    ProposedPlan,
    ProviderEvent,
    ReasoningDelta,
    SessionConfig,
    SessionTitled,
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
    mcp_name,
)

# The fake replays the CLI's wire format. FAKE_SCENARIO picks the turn; it records
# argv, the MCP config and every stdin line to FAKE_LOG so tests can check them.
FAKE_CLI = r"""
import json, os, sys, time

log_path = os.environ["FAKE_LOG"]
scenario = os.environ.get("FAKE_SCENARIO", "text")
args = sys.argv[1:]
spare = "--await-claim" in args
mcp = None if spare else json.load(open(args[args.index("--mcp-config") + 1]))

def log(kind, value):
    with open(log_path, "a") as handle:
        handle.write(json.dumps({"kind": kind, "value": value}) + "\n")

def out(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    message = json.loads(line)
    if answer_mcp(message):
        return read()
    log("stdin", message)
    return message

def answer_mcp(message):
    # The session asks for the state of the MCP servers after its first prompt; the scenarios do not count it.
    if message.get("request", {}).get("subtype") != "mcp_status":
        return False
    out({"type": "control_response", "response": {"subtype": "success", "request_id": message["request_id"],
         "response": {"mcpServers": []}}})
    return True

log("argv", args)
log("pid", os.getpid())
log("env", dict(os.environ))
if spare:
    # A spare waits, parked, for claim_session; then the MCP servers come over stdin.
    claim = read()
    out({"type": "system", "subtype": "status", "status": "parked"})
    out({"type": "control_response", "response": {"subtype": "success", "request_id": claim["request_id"],
         "response": {"status": "ok", "cwd": claim["request"]["cwd"], "session_id": "sess-1"}}})
init = read()
out({"type": "control_response", "response": {"subtype": "success", "request_id": init["request_id"], "response": {}}})
if spare:
    servers = read()
    mcp = {"mcpServers": servers["request"]["servers"]}
    out({"type": "control_response", "response": {"subtype": "success", "request_id": servers["request_id"],
         "response": {}}})
log("mcp", mcp)
probe = read()
scoped = json.loads(os.environ.get("FAKE_MODEL_SCOPED", "[]"))
out({"type": "control_response", "response": {"subtype": "success", "request_id": probe["request_id"],
     "response": {"rate_limits_available": True, "rate_limits": {"model_scoped": scoped}}}})
_first_message = read()
init = {"type": "system", "subtype": "init", "session_id": "sess-1"}
if scenario == "text":
    init["tools"] = ["Read", "mcp__docs__search"]
out(init)

def delta(kind, key, text, parent=None):
    out({"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": parent,
         "event": {"type": "content_block_delta", "index": 0, "delta": {"type": kind, key: text}}})

spent = float(os.environ.get("FAKE_SPENT", 0))

def result(subtype="success", is_error=False, text="done", **extra):
    global spent
    if "FAKE_SPENT" in os.environ:
        # The real CLI reports the running total of its process, with a resumed session's spend in it.
        spent += 0.25
        extra = {"total_cost_usd": spent, "usage": {"input_tokens": 1, "output_tokens": 1}, **extra}
    out({"type": "result", "subtype": subtype, "is_error": is_error, "result": text, "session_id": "sess-1", **extra})

def answer_context(message):
    # The session asks for the context report after the result (SKY-1334); only FAKE_CONTEXT_REPORT gets one.
    report = {}
    if os.environ.get("FAKE_CONTEXT_REPORT"):
        report = {"totalTokens": 1200, "maxTokens": 200000, "autoCompactThreshold": 167000,
                  "categories": [{"name": "Messages", "tokens": 1200}, {"name": "Free space", "tokens": 165800}]}
        report |= json.loads(os.environ.get("FAKE_CONTEXT_PARTS", "{}"))
    out({"type": "control_response", "response": {"subtype": "success", "request_id": message["request_id"],
         "response": report}})

def finish():
    # The real CLI sends prompt_suggestion after its result and exits when stdin closes.
    out({"type": "prompt_suggestion", "suggestion": "  Run the tests  "})
    out({"type": "prompt_suggestion", "suggestion": "..."})
    out({"type": "prompt_suggestion", "suggestion": "Update on pull request #12: merged"})
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        message = json.loads(line)
        if message.get("request", {}).get("subtype") == "get_context_usage":
            answer_context(message)
    log("stdin_closed", True)

def assistant(content, parent=None):
    out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": parent,
         "message": {"role": "assistant", "content": content}})

def tool_result(call_id, text, parent=None, detail=None, is_error=False):
    record = {"type": "user", "session_id": "sess-1", "parent_tool_use_id": parent, "message": {"role": "user",
              "content": [{"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": is_error}]}}
    if detail is not None:
        record["tool_use_result"] = detail
    out(record)

def ask(tool, tool_input, call_id):
    assistant([{"type": "tool_use", "id": call_id, "name": tool, "input": tool_input}])
    ask_only(tool, tool_input, call_id)
    return read_answer()

def read_answer():
    while True:
        answer = read()
        if answer.get("type") == "control_response":
            return answer["response"]["response"]

def ask_only(tool, tool_input, call_id, **extra):
    # A script's own call: the CLI asks for it and never writes a line for it.
    out({"type": "control_request", "request_id": "req-" + call_id, "request": {
        "subtype": "can_use_tool", "tool_name": tool, "input": tool_input, "tool_use_id": call_id, **extra}})

def stopped(task_id):
    # A stopped subagent that waits for its own agents gets a "killed" update and no notification.
    task = {"type": "system", "session_id": "sess-1", "task_id": task_id}
    if not os.environ.get("FAKE_PAUSED"):
        out({**task, "subtype": "task_notification", "status": "stopped"})
        return
    out({**task, "subtype": "task_notification", "status": "completed", "waiting_on_agents": True})
    killed = {"status": "killed"}
    out({**task, "subtype": "task_updated", **(killed if os.environ["FAKE_PAUSED"] == "top" else {"patch": killed})})
    if os.environ["FAKE_PAUSED"] == "twice":
        out({**task, "subtype": "task_notification", "status": "stopped"})


if scenario == "text":
    delta("thinking_delta", "thinking", "hmm")
    delta("text_delta", "text", "Hel")
    delta("text_delta", "text", "ignored", parent="toolu_x")
    delta("text_delta", "text", "lo")
    result()
    finish()
elif scenario == "rich":
    usage = {"input_tokens": 10, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 1}
    out({"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None,
         "event": {"type": "message_start", "message": {"usage": usage}}})
    out({"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None,
         "event": {"type": "message_delta", "usage": {"output_tokens": 20}}})
    todos = [{"content": "Read", "status": "completed"}, {"content": "Fix", "status": "in_progress"},
             {"content": "Ship", "status": "pending"}, {"content": " ", "status": "pending"}]
    assistant([{"type": "tool_use", "id": "toolu_todo", "name": "TodoWrite", "input": {"todos": todos}}])
    assistant([{"type": "tool_use", "id": "toolu_agent", "name": "Agent", "input": {"prompt": "look"}}])
    assistant([{"type": "text", "text": "child says"},
               {"type": "tool_use", "id": "toolu_child", "name": "Read", "input": {"file_path": "a.py"}}],
              parent="toolu_agent")
    tool_result("toolu_child", "contents", parent="toolu_agent")
    tool_result("toolu_agent", "agent done")
    assistant([{"type": "tool_use", "id": "toolu_write", "name": "Write",
                "input": {"file_path": "/w/new.txt", "content": "a\nb\n"}}])
    tool_result("toolu_write", "created", detail={"type": "create", "filePath": "/w/new.txt",
                                                  "content": "a\nb\n", "structuredPatch": []})
    assistant([{"type": "tool_use", "id": "toolu_edit", "name": "Edit", "input": {"file_path": "/w/old.txt"}}])
    tool_result("toolu_edit", "edited", detail={"filePath": "/w/old.txt", "structuredPatch": [
        {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-x", "+y"]}]})
    assistant([{"type": "tool_use", "id": "toolu_bash", "name": "Bash", "input": {"command": "make"}}])
    tool_result("toolu_bash", "ignored", detail={"stdout": "built", "stderr": "warn", "interrupted": False})
    assistant([{"type": "tool_use", "id": "toolu_web", "name": "WebSearch", "input": {"query": "q"}}])
    out({"type": "system", "subtype": "status", "session_id": "sess-1", "status": "compacting"})
    out({"type": "system", "subtype": "compact_boundary", "session_id": "sess-1",
         "compact_metadata": {"trigger": "manual", "pre_tokens": 900, "post_tokens": 300}})
    out({"type": "system", "subtype": "status", "session_id": "sess-1", "status": None,
         "compact_result": "failed", "compact_error": "too big"})
    out({"type": "system", "subtype": "api_retry", "session_id": "sess-1", "attempt": 1, "max_retries": 10,
         "retry_delay_ms": 1500, "error": "rate_limit"})
    blocked = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 4102444800}
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": blocked})
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": blocked})
    out({"type": "rate_limit_event", "session_id": "sess-1",
         "rate_limit_info": {**blocked, "rateLimitType": "seven_day", "overageStatus": "allowed"}})
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": {
         "status": "allowed", "rateLimitType": "seven_day", "utilization": 0.5, "resetsAt": 4102444800}})
    out({"type": "rate_limit_event", "session_id": "sess-1",
         "rate_limit_info": {"status": "allowed", "rateLimitType": "seven_day_opus", "utilization": 0.9}})
    out({"type": "system", "subtype": "informational", "session_id": "sess-1", "level": "warning",
         "content": "Model is deprecated"})
    out({"type": "system", "subtype": "informational", "session_id": "sess-1", "level": "warning",
         "content": "Stop says: keep going"})
    result(total_cost_usd=0.25, modelUsage={"claude-opus-5-5": {"contextWindow": 200000}})
    finish()
elif scenario == "limit":
    after = os.environ["FAKE_AFTER"]
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": {
         "rateLimitType": "five_hour", "resetsAt": 4102444800, **json.loads(os.environ["FAKE_LIMIT"])}})
    if after == "wait":
        while read().get("request", {}).get("subtype") != "interrupt":
            pass
        time.sleep(30)
    if after == "exit":
        sys.exit(1)
    if after == "answer":
        delta("text_delta", "text", "hello")
    if after in ("answer", "slow"):
        time.sleep(1)
    result(is_error=after == "refuse", text={"empty": "", "refuse": "You have hit your limit"}.get(after, "done"))
    finish()
elif scenario == "overage":
    info = {"status": "allowed", "rateLimitType": "seven_day_overage_included", "utilization": 0.7,
            "resetsAt": 4102444800}
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": info})
    out({"type": "rate_limit_event", "session_id": "sess-1", "rate_limit_info": {**info, "status": "rejected"}})
    result()
    finish()
elif scenario == "ask":
    questions = [{"question": "Which db?", "header": "DB", "multiSelect": False,
                  "options": [{"label": "Postgres", "description": "Relational"}, {"label": "Mongo"}]},
                 {"question": "Extras?", "multiSelect": True, "options": [{"label": " "}]},
                 {"question": "  "}]
    body = ask("AskUserQuestion", {"questions": questions}, "toolu_q")
    log("answer", body)
    tool_result("toolu_q", "answered")
    result()
    finish()
elif scenario == "ask_interrupt":
    body = ask("AskUserQuestion", {"questions": [{"question": "Which db?"}]}, "toolu_q")
    log("answer", body)
    while read().get("request", {}).get("subtype") != "interrupt":
        pass
    result(subtype="error_during_execution", is_error=True, text="")
elif scenario == "plan":
    body = ask("ExitPlanMode", {"plan": "  # Plan\n1. Do it  "}, "toolu_plan")
    log("answer", body)
    tool_result("toolu_plan", body["message"], is_error=True)
    result()
    finish()
elif scenario == "steer":
    first = _first_message["uuid"]
    delta("text_delta", "text", "working")
    steer = read()
    result(user_message_uuids=[first])
    state = os.environ.get("FAKE_STEER_STATE", "started")
    out({"type": "command_lifecycle", "session_id": "sess-1", "command_uuid": steer["uuid"], "state": state})
    if state == "started":
        delta("text_delta", "text", "steered")
        result(user_message_uuids=[steer["uuid"]])
    finish()
elif scenario == "orphans":
    # CLI 2.1.353 ends a turn of its own for agents that its last process left unfinished.
    prompt = {"type": "command_lifecycle", "session_id": "sess-1", "command_uuid": _first_message["uuid"]}
    out({**prompt, "state": "queued"})
    result(text="", num_turns=0, origin={"kind": "task-notification"})
    state = os.environ["FAKE_PROMPT_STATE"]
    if state != "exit":
        out({**prompt, "state": state})
    if state == "started":
        delta("text_delta", "text", "They stopped.")
        result(user_message_uuids=[_first_message["uuid"]])
        finish()
elif scenario == "tail":
    assistant([{"type": "tool_use", "id": "toolu_b", "name": "Bash", "input": {"command": "make"}}])
    folder = os.path.join(os.environ["CLAUDE_CODE_TMPDIR"], "claude-%d" % os.getuid(), "proj", "sess-1", "tasks")
    os.makedirs(folder)
    out({"type": "system", "subtype": "task_started", "session_id": "sess-1", "task_id": "t1",
         "task_type": "local_bash", "tool_use_id": "toolu_b"})
    with open(os.path.join(folder, "t1.output"), "a") as handle:
        handle.write("line1\n")
    time.sleep(0.6)
    with open(os.path.join(folder, "t1.output"), "a") as handle:
        handle.write("line2\n")
    time.sleep(0.6)
    with open(os.path.join(folder, "t1.output"), "a") as handle:
        handle.write("line3\n")
    tool_result("toolu_b", "line1\nline2\nline3\n", detail={"stdout": "line1\nline2\nline3\n", "stderr": ""})
    result()
    finish()
elif scenario == "stop_task":
    assistant([{"type": "tool_use", "id": "toolu_agent", "name": "Agent", "input": {"prompt": "look"}}])
    out({"type": "system", "subtype": "task_started", "session_id": "sess-1", "task_id": "t9",
         "task_type": "local_agent", "tool_use_id": "toolu_agent"})
    delta("text_delta", "text", "running")
    while True:
        message = read()
        if message.get("request", {}).get("subtype") == "stop_task":
            break
    out({"type": "control_response", "response": {"subtype": "success",
         "request_id": message["request_id"], "response": {}}})
    stopped("t9")
    tool_result("toolu_agent", "stopped", is_error=True)
    result()
    finish()
elif scenario == "tool":
    tool_input = {"command": "ls -la"}
    out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": None, "message": {"role": "assistant",
         "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": tool_input}]}})
    out({"type": "control_request", "request_id": "perm-1", "request": {
        "subtype": "can_use_tool", "tool_name": "Bash", "input": tool_input, "tool_use_id": "toolu_1",
        "decision_reason": "Needs approval", **json.loads(os.environ.get("FAKE_ASK", "{}")),
        "permission_suggestions": [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "ls:*"}],
                                     "behavior": "allow", "destination": "localSettings"}]}})
    while True:
        answer = read()
        if answer.get("type") == "control_response":
            break
    body = answer["response"]["response"]
    if body["behavior"] == "allow":
        out({"type": "user", "session_id": "sess-1", "parent_tool_use_id": None, "message": {"role": "user",
             "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                          "content": [{"type": "text", "text": "file.txt"}]}]}})
    else:
        out({"type": "user", "session_id": "sess-1", "parent_tool_use_id": None, "message": {"role": "user",
             "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": body["message"],
                          "is_error": True}]}})
    if body.get("interrupt"):
        while read().get("request", {}).get("subtype") != "interrupt":
            pass
        result(subtype="error_during_execution", is_error=True, text="")
    else:
        result()
        finish()
elif scenario == "titled":
    # The title request waits in stdin until the reply ends, as a slow title would.
    out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": None,
         "message": {"id": "msg_hook_1", "role": "assistant", "content": [{"type": "text", "text": "hook"}]}})
    out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": None,
         "message": {"id": "msg_1", "model": "claude-opus-5-5", "role": "assistant",
                     "content": [{"type": "text", "text": "Hi"}]}})
    result()
    out({"type": "prompt_suggestion", "suggestion": "Run the tests"})
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        message = json.loads(line)
        if answer_mcp(message):
            continue
        log("stdin", message)
        if message.get("request", {}).get("subtype") == "get_context_usage":
            answer_context(message)
        elif message.get("type") == "control_request" and not os.environ.get("FAKE_NO_TITLE"):
            out({"type": "control_response", "response": {"subtype": "success", "request_id": message["request_id"],
                 "response": {"title": "  Greeting  chat "}}})
    log("stdin_closed", True)
    # The real CLI can exit at stdin close before it answers a title request.
    out({"type": "prompt_suggestion", "suggestion": "Check the logs"})
elif scenario == "hang":
    delta("text_delta", "text", "working")
    while True:
        message = read()
        if message.get("request", {}).get("subtype") == "interrupt":
            out({"type": "control_response", "response": {"subtype": "success",
                 "request_id": message["request_id"], "response": {}}})
            result(subtype="error_during_execution", is_error=True, text="")
            break
elif scenario == "multi":
    # A kept CLI: it answers each next message on the same stdin; a ".mute" file silences mcp_set_servers.
    turns = 1
    task = os.environ.get("FAKE_TASK")
    if os.environ.get("FAKE_BG_ROW"):
        assistant([{"type": "tool_use", "id": "toolu_bg", "name": "Agent", "input": {"prompt": "look"}}])
        tool_result("toolu_bg", "launched", detail={"status": "async_launched"})
    if task:
        out({"type": "system", "subtype": "task_started", "session_id": "sess-1", "task_id": "bg1",
             "task_type": "local_agent", **({} if os.environ.get("FAKE_NO_CALL") else {"tool_use_id": "toolu_bg"})})
    if task == "done":
        out({"type": "system", "subtype": "task_notification", "session_id": "sess-1", "task_id": "bg1",
             "status": "completed"})
    delta("text_delta", "text", "turn 1")
    result()
    out({"type": "prompt_suggestion", "suggestion": "Next"})
    if os.environ.get("FAKE_STALE"):
        # A turn that the CLI starts by itself after the last one ended, as a background task's end can.
        time.sleep(0.3)
        delta("text_delta", "text", "stale")
        result(text="stale")
    stale_after = bool(os.environ.get("FAKE_STALE_SYSTEM"))
    if stale_after:
        # A self-started turn whose only line before the next mcp_set_servers answer is its init.
        time.sleep(0.3)
        out({"type": "system", "subtype": "init", "session_id": "sess-1"})
    if os.environ.get("FAKE_LATE_STATUS"):
        # Lines that begin no turn: one while the turn ends, one once the CLI is kept.
        for wait in (0.3, 0.5):
            time.sleep(wait)
            out({"type": "system", "subtype": "status", "session_id": "sess-1", "status": None})
    # A self-started turn that comes only after the context answer, once the CLI is kept.
    stale_late = bool(os.environ.get("FAKE_STALE_LATE"))
    if task == "wake":
        # The background subagent works on, ends, and the CLI begins a turn by itself, as Claude Code does.
        time.sleep(0.5)
        out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": "toolu_bg",
             "message": {"id": "msg_sub", "role": "assistant", "content": [{"type": "text", "text": "sub"}]}})
        # When the subagent asks: "early" as the turn ends, "late" once the CLI is kept, "turn" in the CLI's own turn.
        ask = os.environ.get("FAKE_BG_ASK")
        if ask == "turn":
            out({"type": "system", "subtype": "init", "session_id": "sess-1"})
        if ask == "late":
            request = read()
            while request["request"]["subtype"] != "get_context_usage":
                request = read()
            out({"type": "control_response", "response": {"subtype": "success",
                 "request_id": request["request_id"], "response": {}}})
            time.sleep(0.5)
        if ask:
            out({**json.loads(os.environ.get("FAKE_BG_FIELDS") or "{}"),
                 "type": "control_request", "request_id": "perm-bg", "request": json.loads(
                os.environ.get("FAKE_BG_REQUEST") or json.dumps({"subtype": "can_use_tool",
                 "tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "toolu_sub"}))})
            answer = read()
            while answer.get("response", {}).get("request_id") != "perm-bg":
                if answer.get("type") == "control_request":
                    out({"type": "control_response", "response": {"subtype": "success",
                         "request_id": answer["request_id"], "response": {}}})
                answer = read()
        # With FAKE_BG_LONG the subagent works on for the rest of the test.
        if not os.environ.get("FAKE_BG_LONG"):
            for fields in json.loads(os.environ.get("FAKE_BG_ENDS") or "[{}]"):
                out({"type": "system", "subtype": "task_notification", "session_id": "sess-1", "task_id": "bg1",
                     "status": "completed", **fields})
            # With FAKE_WAKE_FILE the CLI's own turn begins only when that file exists.
            while os.environ.get("FAKE_WAKE_FILE") and not os.path.exists(os.environ["FAKE_WAKE_FILE"]):
                time.sleep(0.02)
            if ask != "turn":
                out({"type": "system", "subtype": "init", "session_id": "sess-1"})
            delta("text_delta", "text", "woke")
            result(text="woke")
    while True:
        message = read()
        if message.get("request", {}).get("subtype") == "stop_task":
            stopped(message["request"]["task_id"])
        if message.get("type") == "user":
            turns += 1
            if turns > 1 and os.environ.get("FAKE_BG_LATE"):
                # The subagent of an earlier turn works on while this turn answers.
                if os.environ["FAKE_BG_LATE"] == "ask":
                    out({"type": "control_request", "request_id": "perm-late", "request": {
                        "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"},
                        "tool_use_id": "toolu_late", "agent_id": "bg1"}})
                    while read().get("response", {}).get("request_id") != "perm-late":
                        pass
                out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": "toolu_bg",
                     "message": {"id": "msg_late", "role": "assistant", "content": [
                         {"type": "text", "text": "sub"},
                         {"type": "tool_use", "id": "toolu_late", "name": "Bash", "input": {"command": "ls"}}]}})
            delta("text_delta", "text", "turn %d" % turns)
            result()
            out({"type": "prompt_suggestion", "suggestion": "Next"})
        elif message.get("type") == "control_request":
            if message["request"]["subtype"] == "mcp_set_servers":
                if os.path.exists(log_path + ".mute"):
                    continue
                log("mcp", {"mcpServers": message["request"]["servers"]})
            out({"type": "control_response", "response": {"subtype": "success",
                 "request_id": message["request_id"], "response": {}}})
            if stale_after and message["request"]["subtype"] == "mcp_set_servers":
                stale_after = False
                delta("text_delta", "text", "stale")
                result(text="stale")
            if task == "late" and message["request"]["subtype"] == "get_context_usage":
                task = None
                time.sleep(0.3)
                out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": "toolu_bg",
                     "message": {"id": "msg_sub", "role": "assistant", "content": [{"type": "text", "text": "sub"}]}})
                for fields in json.loads(os.environ.get("FAKE_BG_ENDS") or '[{"status": "failed"}]'):
                    out({"type": "system", "subtype": "task_notification", "session_id": "sess-1", "task_id": "bg1",
                         "status": "completed", **fields})
            if stale_late and message["request"]["subtype"] == "get_context_usage":
                stale_late = False
                time.sleep(0.3)
                delta("text_delta", "text", "stale")
                result(text="stale")
elif scenario == "sleep":
    delta("text_delta", "text", "working")
    time.sleep(600)
elif scenario == "refuse_usage":
    result(subtype="error_during_execution", is_error=True, text="This session cannot continue here.",
           usage={"input_tokens": 0, "output_tokens": 0}, total_cost_usd=0)
    finish()
elif scenario in ("hook_block", "hook_late"):
    if scenario == "hook_late":
        out({"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None, "event": {
            "type": "message_start", "message": {"usage": {"input_tokens": 3, "output_tokens": 1}}}})
        delta("text_delta", "text", "ok")
    out({"type": "system", "subtype": "informational", "level": "warning", "session_id": "sess-1",
         "content": "UserPromptSubmit operation blocked by hook:\nno secrets\n\nOriginal prompt: hi"})
    result(text="", usage={"input_tokens": 0, "output_tokens": 0})
    finish()
elif scenario == "paid_error":
    assistant([{"type": "text", "text": "Working"}])
    result(subtype="error_during_execution", is_error=True, text="It broke.")
    finish()
elif scenario == "nested_only_auto":
    ask_only("Bash", {"command": "ls"}, "repl_1", permission_suggestions=[
        {"type": "setMode", "mode": "auto", "destination": "session"}])
    log("answer", read_answer())
    result()
    finish()
elif scenario == "nested_modes":
    ask_only("Bash", {"command": "ls"}, "repl_1", permission_suggestions=[
        {"type": "setMode", "mode": "auto", "destination": "session"},
        {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "allow", "destination": "session"}])
    log("answer", read_answer())
    result()
    finish()
elif scenario == "nested_auto":
    ask_only("Bash", {"command": "ls"}, "repl_1", permission_suggestions=[
        {"type": "setMode", "mode": "auto", "destination": "session"},
        {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "allow", "destination": "session"}])
    log("answer", read_answer())
    result()
    finish()
elif scenario.startswith("nested"):
    assistant([{"type": "tool_use", "id": "toolu_script", "name": "REPL", "input": {"code": "run()"}}])
    if scenario == "nested_two":
        assistant([{"type": "tool_use", "id": "toolu_script_2", "name": "REPL", "input": {"code": "run()"}}])
    ask_only("Bash", {"command": "ls"}, "repl_1")
    if scenario == "nested_stop":
        ask_only("Bash", {"command": "pwd"}, "repl_2")
        while read().get("request", {}).get("subtype") != "interrupt":
            pass
        result(subtype="error_during_execution", is_error=True, text="", terminal_reason="aborted_tools")
        finish()
    read_answer()
    if scenario == "nested_silent":
        read()
    tool_result("toolu_script", "ok")
    if scenario == "nested_two":
        tool_result("toolu_script_2", "ok")
    tool_result("repl_1", "late")
    delta("text_delta", "text", "Done")
    result()
    finish()
elif scenario == "refuse":
    message = "This session was started in code mode. Turn on code mode to resume it."
    if "--resume" not in sys.argv or "CODE_MODE" in sys.argv[sys.argv.index("--settings") + 1]:
        message = "Something else about code mode"
    print(message, file=sys.stderr)
    sys.exit(1)
elif scenario.startswith("auth_"):
    # "auth_main" is the turn's own failure; the others are a subagent's, an older message's, another error's
    # and that of a turn which the CLI ends before it starts the prompt.
    prompt = {"type": "command_lifecycle", "session_id": "sess-1", "command_uuid": _first_message["uuid"]}
    if scenario == "auth_subagent":
        assistant([{"type": "tool_use", "id": "toolu_bg", "name": "Agent", "input": {"prompt": "look"}}])
    if scenario == "auth_queued":
        out({**prompt, "state": "queued"})
    for parent, error in {"auth_main": [(None, "authentication_failed")],
                          "auth_subagent": [("toolu_bg", "authentication_failed")],
                          "auth_earlier": [(None, "authentication_failed"), (None, None)],
                          "auth_queued": [(None, "authentication_failed")],
                          "auth_other": [(None, "server_error")]}[scenario]:
        out({"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": parent,
             "message": {"role": "assistant", "content": []}, **({"error": error} if error else {})})
    if scenario == "auth_queued":
        result(is_error=True, text="Please run /login")
        out({**prompt, "state": "started"})
    result(is_error=True, text="Please run /login")
    finish()
elif scenario == "crash":
    sys.stderr.write("fatal: boom\n")
    sys.stderr.flush()
    os._exit(3)
"""


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``claude`` and point the provider at it.

    Args:
        tmp_path: The test's temp folder.
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The log file the fake writes.
    """
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI)
    binary = tmp_path / "claude"
    binary.write_text(f'#!/bin/sh\nexec {sys.executable} {script} "$@"\n')
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log.jsonl"
    monkeypatch.setattr(claude, "find_claude", lambda: str(binary))
    # The test's own config folder, so no test reads the user's Claude Code sessions.
    env = {"PATH": os.environ["PATH"], "FAKE_LOG": str(log), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg")}
    monkeypatch.setattr(claude, "claude_env", lambda: env)
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path / "managed")
    return log


def _config(tmp_path: Path, scenario: str, **changes: Any) -> SessionConfig:
    """Build a session config for one fake scenario.

    Args:
        tmp_path: The working folder.
        scenario: The fake CLI's scenario.
        **changes: Fields to override.

    Returns:
        The config.
    """
    values: dict[str, Any] = {
        "model": "claude-opus-5-5",
        "cwd": tmp_path,
        "mode": ChatMode.SUPERVISED,
        "mcp": McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-secret"),
        "env": {"FAKE_SCENARIO": scenario},
        "prompt_suggestions": True,
    }
    values.update(changes)
    return SessionConfig(**values)


def _log(path: Path, kind: str) -> list[Any]:
    """Read the fake's log entries of one kind.

    Args:
        path: The log file.
        kind: ``argv``, ``mcp``, ``pid`` or ``stdin``.

    Returns:
        The logged values.
    """
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [row["value"] for row in rows if row["kind"] == kind]


def _stdin_if_logged(path: Path) -> list[Any]:
    """Read the fake's stdin entries, or none when the fake was killed before it wrote its log.

    Args:
        path: The log file.

    Returns:
        The logged stdin messages.
    """
    return _log(path, "stdin") if path.exists() else []


async def _collect(
    session: claude.ClaudeCodeSession, config: SessionConfig, on_approval: Any = None, prompt: str = "hi"
) -> list[Any]:
    """Run one turn and collect its events.

    Args:
        session: The session.
        config: The session config.
        on_approval: A coroutine function called with each approval request.
        prompt: The message.

    Returns:
        The events.
    """
    events = []
    async for event in session.run_turn(config, prompt):
        events.append(event)
        if isinstance(event, ApprovalRequested) and on_approval is not None:
            await on_approval(event)
    return events


@pytest.mark.parametrize(
    ("scenario", "signed_out"),
    [
        ("auth_main", True),
        ("auth_subagent", False),
        ("auth_earlier", False),
        ("auth_other", False),
        ("auth_queued", False),
    ],
)
async def test_only_the_turns_own_authentication_error_says_signed_out(
    tmp_path: Path, fake_cli: Path, scenario: str, signed_out: bool
) -> None:
    """The error kind of the turn's last own message decides; the text of the result never does.

    Args:
        tmp_path: The working folder.
        fake_cli: The fake CLI's log.
        scenario: Which message has which error kind.
        signed_out: Whether the turn's end says so.
    """
    events = await _collect(claude.ClaudeCodeSession(), _config(tmp_path, scenario))
    assert [event for event in events if isinstance(event, TurnCompleted)] == [
        TurnCompleted("sess-1", "error", "Please run /login", signed_out=signed_out)
    ]


@pytest.mark.parametrize(
    ("mode", "flag", "bypass"),
    [
        (ChatMode.SUPERVISED, "default", False),
        (ChatMode.AUTO_ACCEPT_EDITS, "acceptEdits", False),
        (ChatMode.AUTO, "auto", False),
        (ChatMode.FULL_ACCESS, "bypassPermissions", True),
    ],
)
async def test_launch_args_per_mode(fake_cli: Path, tmp_path: Path, mode: ChatMode, flag: str, bypass: bool) -> None:
    """Each mode maps to T3's permission mode, and the MCP token stays off argv.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        mode: The chat mode of the turn.
        flag: The expected ``--permission-mode`` value.
        bypass: Whether argv must allow the permission bypass.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text", mode=mode, system_prompt="Be brief."))
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--permission-mode") + 1] == flag
    assert ("--allow-dangerously-skip-permissions" in argv) is bypass
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[argv.index("--append-system-prompt") + 1] == "Be brief."
    assert argv[argv.index("--allowedTools") + 1] == "mcp__skynet__*"
    assert "--permission-prompt-tool=stdio" in argv
    assert "--include-partial-messages" in argv
    assert argv[argv.index("--prompt-suggestions") + 1] == "true"
    assert "--thinking=adaptive" in argv
    assert json.loads(argv[argv.index("--settings") + 1]) == {"showThinkingSummaries": True}
    assert "--effort" not in argv
    assert "--resume" not in argv
    assert not any("tok-secret" in arg for arg in argv)
    server = _log(fake_cli, "mcp")[0]["mcpServers"]["skynet"]
    assert server["type"] == "http"
    assert server["url"] == "http://127.0.0.1:9/mcp"
    assert server["headers"] == {"Authorization": "Bearer tok-secret"}
    assert server["alwaysLoad"] is True
    stdin = _log(fake_cli, "stdin")
    assert stdin[0]["request"] == {"subtype": "initialize"}
    assert stdin[1]["request"] == {"subtype": "get_usage", "skip_behaviors": True}
    assert stdin[2]["message"]["content"] == [{"type": "text", "text": "hi"}]
    assert stdin[2]["uuid"]
    assert isinstance(events[-1], TurnCompleted)


async def test_text_and_reasoning(fake_cli: Path, tmp_path: Path) -> None:
    """Root deltas stream as text and reasoning; subagent deltas are dropped.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text"))
    await session.close()
    assert events == [
        ToolsListed(("Read", "mcp__docs__search")),
        ReasoningDelta(text="hmm"),
        TextDelta(text="Hel"),
        TextDelta(text="lo"),
        PromptSuggestions(suggestions=("Run the tests",)),
        TurnCompleted(resume_id="sess-1", stop_reason="end_turn"),
    ]
    assert _log(fake_cli, "stdin_closed") == [True]


@pytest.mark.parametrize("decision", [ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_FOR_SESSION])
async def test_approval_accept(fake_cli: Path, tmp_path: Path, decision: ApprovalDecision) -> None:
    """An accepted tool runs, and accept-for-session adds session rules as T3 does.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        decision: The accept decision of the user.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "tool"), lambda event: session.respond(event.request_id, decision)
    )
    await session.close()
    started, approval, finished, _suggestions, done = events
    assert started == ToolStarted(
        call_id="toolu_1", name="Bash", title="ls -la", input={"command": "ls -la"}, kind="command"
    )
    assert approval == ApprovalRequested(
        request_id="perm-1",
        kind="command",
        title="",
        detail="ls -la",
        input={"command": "ls -la"},
        reason="Needs approval",
    )
    assert finished == ToolFinished(call_id="toolu_1", output="file.txt")
    assert done == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    response = _log(fake_cli, "stdin")[3]["response"]
    assert response["request_id"] == "perm-1"
    body = response["response"]
    assert body["behavior"] == "allow"
    assert body["updatedInput"] == {"command": "ls -la"}
    assert body["toolUseID"] == "toolu_1"
    if decision is ApprovalDecision.ACCEPT:
        assert body["decisionClassification"] == "user_temporary"
        assert "updatedPermissions" not in body
    else:
        assert body["decisionClassification"] == "user_permanent"
        assert body["updatedPermissions"] == [
            {
                "type": "addRules",
                "rules": [{"toolName": "Bash", "ruleContent": "ls:*"}],
                "behavior": "allow",
                "destination": "session",
            }
        ]


@pytest.mark.parametrize(
    ("ask", "changes"),
    [
        ({}, {}),
        ({"matched_ask_rule": {"rule": "Bash(ls:*)"}}, {}),
        ({"requires_user_interaction": True}, {}),
        ({"decision_reason_type": "safetyCheck"}, {}),
        ({}, {"interaction_mode": "plan"}),
    ],
)
async def test_full_access_asks_the_user_when_the_cli_asks(
    fake_cli: Path, tmp_path: Path, ask: dict[str, Any], changes: dict[str, Any]
) -> None:
    """The CLI answers what its bypass mode allows, so each request that it still sends gets a card.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        ask: Extra fields of the CLI's request.
        changes: Changes to the turn's config.
    """
    env = {"FAKE_SCENARIO": "tool", "FAKE_ASK": json.dumps(ask)}
    session = claude.PROVIDER.create()
    events = await _collect(
        session,
        _config(tmp_path, "tool", mode=ChatMode.FULL_ACCESS, env=env, **changes),
        lambda event: session.respond(event.request_id, ApprovalDecision.DECLINE),
    )
    await session.close()
    assert [event.request_id for event in events if isinstance(event, ApprovalRequested)] == ["perm-1"]


@pytest.mark.parametrize(
    ("mode", "reported", "asks"),
    [
        (ChatMode.FULL_ACCESS, [], False),
        (ChatMode.FULL_ACCESS, ["plan"], True),
        (ChatMode.FULL_ACCESS, ["plan", "bypassPermissions"], False),
        (ChatMode.SUPERVISED, [], True),
    ],
)
async def test_a_removal_is_denied_only_while_the_cli_is_in_bypass_mode(
    fed: _Fed, mode: ChatMode, reported: list[str], asks: bool
) -> None:
    """The mode that the CLI reports decides, not the mode of the chat.

    Args:
        fed: The chat.
        mode: The chat's mode.
        reported: The modes that the CLI reports after its start.
        asks: Whether the removal gets a card.
    """
    request = {
        "subtype": "can_use_tool",
        "tool_name": "Bash",
        "input": {"command": "rm -rf /"},
        "tool_use_id": "tu_rm",
        "decision_reason": "Dangerous rm operation",
    }
    session = claude.PROVIDER.create()

    async def decline(event: ApprovalRequested) -> None:
        """Decline a card.

        Args:
            event: The request.
        """
        await session.respond(event.request_id, ApprovalDecision.DECLINE)

    turn = asyncio.create_task(_collect(session, replace(fed.config, mode=mode), decline))
    await _until(lambda: fed.prompts() == 1)
    fed.feed(
        _INIT,
        *({"type": "system", "subtype": "status", "permissionMode": name} for name in reported),
        {"type": "control_request", "request_id": "perm-rm", "request": request},
        _RESULT,
        _SUGGESTION,
    )
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert bool([event for event in events if isinstance(event, ApprovalRequested)]) is asks
    (reply,) = [m["response"]["response"] for m in _log(fed.log, "stdin") if m.get("type") == "control_response"]
    assert reply["behavior"] == "deny"
    assert ("removal safety check" in reply["message"]) is not asks


_BASH_ASK = {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "toolu_sub"}
_QUESTION_ASK = {
    "subtype": "can_use_tool",
    "tool_name": "AskUserQuestion",
    "input": {"questions": [{"question": "Which?", "header": "Pick", "options": [{"label": "A"}, {"label": "B"}]}]},
    "tool_use_id": "toolu_sub",
}


@pytest.mark.parametrize("ask", ["early", "late"])
@pytest.mark.parametrize("mode", [ChatMode.SUPERVISED, ChatMode.FULL_ACCESS])
@pytest.mark.parametrize("decision", [ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE])
async def test_a_background_subagents_ask_between_turns_waits_for_the_user(
    fake_cli: Path, tmp_path: Path, no_live: None, ask: str, mode: ChatMode, decision: ApprovalDecision
) -> None:
    """The ask wakes the chat unanswered, its card gets the user's answer, and the CLI is kept while the work goes on.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        ask: When the subagent asks.
        mode: The chat's permission mode. The CLI asks in its bypass mode only for what that mode does not allow.
        decision: The user's answer.
    """

    def replies() -> list[dict[str, Any]]:
        """Read the host's answers from the fake CLI's log.

        Returns:
            The answers so far.
        """
        return [m["response"] for m in _log(fake_cli, "stdin") if m.get("type") == "control_response"]

    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_BG_ASK": ask, "FAKE_BG_LONG": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set, mode=mode))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    assert replies() == []

    async def answer(event: ApprovalRequested) -> None:
        """Answer the card after a wait, in which nothing else answers it.

        Args:
            event: The request.
        """
        await asyncio.sleep(0.3)
        assert replies() == []
        await session.respond(event.request_id, decision)

    session = claude.PROVIDER.create()
    config = _kept_config(tmp_path, env=env, resume_id="sess-1", wake=True, on_wake=woke.set, mode=mode)
    events = await asyncio.wait_for(_collect(session, config, answer), 5)
    await session.close()
    assert [e.request_id for e in events if isinstance(e, ApprovalRequested)] == ["perm-bg"]
    assert not [e for e in events if isinstance(e, ToolStarted)]
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == "end_turn"
    (sent,) = replies()
    assert sent["response"]["behavior"] == ("allow" if decision is ApprovalDecision.ACCEPT else "deny")
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", mode=mode))
    await session.close()
    assert TextDelta(text="turn 2") in events
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_background_subagents_question_shows_in_a_wake_turn(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """The answer reaches the subagent, and the turn goes on when the CLI begins its own.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    woke = asyncio.Event()
    env = {
        "FAKE_SCENARIO": "multi",
        "FAKE_TASK": "wake",
        "FAKE_BG_ASK": "late",
        "FAKE_BG_REQUEST": json.dumps(_QUESTION_ASK),
    }
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    session = claude.PROVIDER.create()
    asked: list[UserInputRequested] = []
    async for event in session.run_turn(_kept_config(tmp_path, env=env, resume_id="sess-1", wake=True), ""):
        if isinstance(event, UserInputRequested):
            asked.append(event)
            await session.respond_input(event.request_id, {event.questions[0].id: ["A"]})
    await session.close()
    assert len(asked) == 1
    (sent,) = [m["response"] for m in _log(fake_cli, "stdin") if m.get("type") == "control_response"]
    assert sent["response"]["behavior"] == "allow"


async def test_stop_ends_a_wake_turn_whose_card_waits(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """A stopped card is no approval.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_BG_ASK": "late", "FAKE_BG_LONG": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    session = claude.PROVIDER.create()
    config = _kept_config(tmp_path, env=env, resume_id="sess-1", wake=True)
    events = await asyncio.wait_for(_collect(session, config, lambda _event: session.interrupt()), 10)
    await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == "interrupted"
    answers = [m["response"] for m in _log(fake_cli, "stdin") if m.get("type") == "control_response"]
    assert all(sent["response"]["behavior"] == "deny" for sent in answers)


@pytest.mark.parametrize("full_access", [True, False])
@pytest.mark.parametrize("body", [_BASH_ASK, _QUESTION_ASK])
def test_an_ask_that_no_wake_turn_can_show_is_declined(full_access: bool, body: dict[str, Any]) -> None:
    """Without a wake turn nobody can answer, so the ask gets a denial and never an approval.

    Args:
        full_access: Whether the CLI is in its bypass mode.
        body: What the CLI asks.
    """
    line = json.dumps({"type": "control_request", "request_id": "r", "request": body}).encode()
    sent = claude._between_turns_answer(line, full_access, wakes=False)
    assert sent is not None
    assert sent["response"]["response"]["behavior"] == "deny"
    assert sent["response"]["response"]["message"] == USER_AWAY
    assert claude._between_turns_answer(line, full_access, wakes=True) is None


async def test_a_card_names_only_the_background_subagent_that_asks() -> None:
    """The main agent and a subagent that it waits for get no name."""
    session = claude.ClaudeCodeSession()
    for task in ("bg", "fg"):
        session._open_tasks.add(task)
        session._task_calls[task] = f"call-{task}"
        session._titles[task] = f"Look at {task}"
    session._started_tools |= {"call-bg", "call-fg"}
    session._finished_tools.add("call-bg")
    ask = {**_BASH_ASK, "decision_reason": "Needs a check"}
    reasons = [
        event.reason
        for agent in ("bg", "fg", None)
        for event in await session._control_request({"request_id": "r", "request": {**ask, "agent_id": agent}})
        if isinstance(event, ApprovalRequested)
    ]
    assert reasons == ["Look at bg\nNeeds a check", "Needs a check", "Needs a check"]
    headers = [
        event.questions[0].header
        for agent in ("bg", None)
        for event in await session._control_request(
            {"request_id": "q", "request": {**_QUESTION_ASK, "agent_id": agent}}
        )
        if isinstance(event, UserInputRequested)
    ]
    assert headers == ["Look at bg \u00b7 Pick", "Pick"]


@pytest.mark.parametrize("ask", ["early", "late"])
@pytest.mark.parametrize(
    ("request_body", "answer"),
    [
        ({"subtype": "elicitation"}, {"action": "cancel"}),
        ({"subtype": "other"}, None),
    ],
)
async def test_a_background_subagents_request_between_turns_holds_back_no_message(
    fake_cli: Path, tmp_path: Path, no_live: None, ask: str, request_body: dict[str, Any], answer: dict[str, Any] | None
) -> None:
    """A request that no card can show gets its answer at once with no wake turn, and a message runs while the work goes on.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        ask: When the subagent asks.
        request_body: What the CLI asks the host.
        answer: The host's answer, or ``None`` for an error.
    """
    woke = asyncio.Event()
    env = {
        "FAKE_SCENARIO": "multi",
        "FAKE_TASK": "wake",
        "FAKE_BG_ASK": ask,
        "FAKE_BG_LONG": "1",
        "FAKE_BG_REQUEST": json.dumps(request_body),
    }
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()

    def replies() -> list[dict[str, Any]]:
        """Read the host's answers from the fake CLI's log.

        Returns:
            The answers so far.
        """
        return [m["response"] for m in _log(fake_cli, "stdin") if m.get("type") == "control_response"]

    for _ in range(100):
        if replies() or woke.is_set():
            break
        await asyncio.sleep(0.05)
    assert not woke.is_set()
    (sent,) = replies()
    assert (sent["request_id"], sent.get("response")) == ("perm-bg", answer)
    assert sent["subtype"] == ("error" if answer is None else "success")
    assert kept_clis.open_background_calls() == {"toolu_bg"}
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", on_wake=woke.set))
    await session.close()
    assert TextDelta(text="turn 2") in events
    assert not [e for e in events if isinstance(e, BackgroundEnded)]
    assert len(_log(fake_cli, "argv")) == 1
    assert kept_clis.open_background_calls() == {"toolu_bg"}
    assert not woke.is_set()


async def test_approval_decline(fake_cli: Path, tmp_path: Path) -> None:
    """A declined tool gets T3's deny message and the turn continues.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "tool"), lambda event: session.respond(event.request_id, ApprovalDecision.DECLINE)
    )
    await session.close()
    assert events[2] == ToolFinished(call_id="toolu_1", output="User declined tool execution.", is_error=True)
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    body = _log(fake_cli, "stdin")[3]["response"]["response"]
    assert body == {
        "behavior": "deny",
        "message": "User declined tool execution.",
        "toolUseID": "toolu_1",
        "decisionClassification": "user_reject",
    }


async def test_approval_cancel_interrupts(fake_cli: Path, tmp_path: Path) -> None:
    """Cancel denies with interrupt and also sends the interrupt control request.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "tool"), lambda event: session.respond(event.request_id, ApprovalDecision.CANCEL)
    )
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="interrupted")
    stdin = _log(fake_cli, "stdin")
    assert stdin[3]["response"]["response"]["interrupt"] is True
    assert stdin[3]["response"]["response"]["message"] == "User cancelled tool execution."
    assert stdin[4]["request"] == {"subtype": "interrupt"}


async def test_interrupt(fake_cli: Path, tmp_path: Path) -> None:
    """interrupt() sends the SDK interrupt and the turn ends as interrupted.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = []
    async for event in session.run_turn(_config(tmp_path, "hang"), "hi"):
        events.append(event)
        if isinstance(event, TextDelta):
            await session.interrupt()
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="interrupted")
    assert _log(fake_cli, "stdin")[3]["request"] == {"subtype": "interrupt"}


async def test_a_stop_before_the_process_starts_sends_no_prompt(fake_cli: Path, tmp_path: Path) -> None:
    """A Stop before the CLI starts ends the turn with no user message, so no tool runs after it.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    await session.interrupt()
    try:
        events = [event async for event in session.run_turn(_config(tmp_path, "hang"), "hi")]
    finally:
        await session.close()
    assert events == [TurnCompleted(resume_id=None, stop_reason="interrupted")]
    assert not [row for row in _stdin_if_logged(fake_cli) if row.get("type") == "user"]


async def test_a_steer_waits_for_the_prompt_and_ends_with_a_stop(fake_cli: Path, tmp_path: Path) -> None:
    """A steer before the turn's own prompt, or after a Stop, is refused, so it stays for the next turn.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    send = session._send
    took: list[bool] = []

    async def steer_at_start(message: dict[str, Any]) -> bool:
        """Try a steer when the CLI starts, before the prompt goes out.

        Args:
            message: The line to write.

        Returns:
            Whether the CLI still ran to read it.
        """
        if message.get("request", {}).get("subtype") == "initialize":
            took.append(await session.steer("early"))
        return await send(message)

    session._send = steer_at_start  # type: ignore[method-assign]
    async for event in session.run_turn(_config(tmp_path, "hang"), "hi"):
        if isinstance(event, TextDelta):
            await session.interrupt()
            took.append(await session.steer("late"))
    await session.close()
    assert took == [False, False]


async def test_close_kills_process(fake_cli: Path, tmp_path: Path) -> None:
    """close() stops the CLI's process group, removes the MCP file and is safe to call twice.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    turn: Any = session.run_turn(_config(tmp_path, "sleep"), "hi")
    assert await anext(turn) == TextDelta(text="working")
    pid = _log(fake_cli, "pid")[0]
    argv = _log(fake_cli, "argv")[0]
    mcp_path = argv[argv.index("--mcp-config") + 1]
    assert await asyncio.to_thread(Path(mcp_path).exists)
    await session.close()
    await session.close()
    await turn.aclose()
    await asyncio.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not await asyncio.to_thread(Path(mcp_path).exists)


async def test_crash_gives_error(fake_cli: Path, tmp_path: Path) -> None:
    """A CLI that exits before its result ends the turn with an error and stderr.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "crash"))
    await session.close()
    assert len(events) == 1
    assert events[0].stop_reason == "error"
    assert "boom" in (events[0].error or "")


async def test_resume_id(fake_cli: Path, tmp_path: Path) -> None:
    """A resume id goes to --resume and the CLI's session id comes back.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text", resume_id="old-sess"))
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--resume") + 1] == "old-sess"
    assert events[-1].resume_id == "sess-1"


async def test_missing_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No installed CLI gives one error TurnCompleted.

    Args:
        monkeypatch: Replaces ``find_claude`` so that no CLI is found.
        tmp_path: The test's temporary folder.
    """
    monkeypatch.setattr(claude, "find_claude", lambda: None)
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text"))
    await session.close()
    assert [type(event) for event in events] == [TurnCompleted]
    assert events[0].stop_reason == "error"


async def test_list_models_match_host_cli_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Models use the Claude Code CLI ids that a ``claude-code/<model>`` composer pick names.

    Args:
        tmp_path: A config folder with no saved catalog.
        monkeypatch: Replaces ``find_claude`` so that no CLI is asked for its sign-in.
    """
    monkeypatch.setattr(claude, "find_claude", lambda: None)
    monkeypatch.setattr(claude, "_config_dir", lambda env: tmp_path)
    models = await claude.PROVIDER.list_models()
    assert models[0].id == "claude-opus-5-6"
    assert models[0].label == "Opus 5.6"
    assert models[0].efforts == ("low", "medium", "high", "xhigh", "max")
    by_id = {model.id: model for model in models}
    assert by_id["claude-opus-4-6"].efforts == ("low", "medium", "high", "max")
    assert (by_id["claude-opus-5-5"].fast, by_id["claude-opus-4-6"].fast) == (True, False)
    assert claude.PROVIDER.provider_id == "claude-code"


@pytest.mark.parametrize(
    ("body", "token", "signed_out"),
    [
        ("echo '{\"loggedIn\": false}'; exit 1", None, True),
        ("echo '{\"loggedIn\": true}'", None, False),
        ("echo '{\"loggedIn\": false}'; exit 1", "skynet-account", False),
        ("echo 'unknown command' >&2; exit 1", None, False),
        ("sleep 60", None, False),
    ],
)
async def test_list_models_says_when_nobody_is_signed_in(
    body: str, token: str | None, signed_out: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the CLI's clear answer counts, and only when Skynet has no account of its own for chats.

    Args:
        body: What the fake ``claude auth status`` does.
        token: The token of the account signed in to Skynet, if any.
        signed_out: Whether the models say that nobody is signed in.
        tmp_path: The test's temporary folder.
        monkeypatch: Installs the fake CLI and the account.
    """
    fake = tmp_path / "claude"
    fake.write_text(f'#!/bin/sh\n[ "$*" = "auth status --json" ] || exit 9\n{body}\n')
    fake.chmod(0o755)
    monkeypatch.setattr(claude, "find_claude", lambda: str(fake))
    monkeypatch.setattr(claude, "claude_login_token", lambda settings: token)
    monkeypatch.setattr(claude, "_config_dir", lambda env: tmp_path)
    # A slow shell start under load must not read as a silent CLI.
    monkeypatch.setattr(claude, "_AUTH_STATUS_SECONDS", 0.5 if "sleep" in body else 30.0)
    models = await claude.PROVIDER.list_models()
    assert isinstance(models, SignedOutModels) is signed_out
    assert models[0].id == "claude-opus-5-6"


async def test_list_models_come_from_the_installed_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI's answer is first, its saved catalog adds models, and an update reads the list again.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Installs the fake CLI and its config folder.
    """

    def install(model: str) -> None:
        """Write a fake CLI that names one model and counts its list reads.

        Args:
            model: The model id.
        """
        row = {"value": "default", "resolvedModel": model, "supportedEffortLevels": ["low", "max"]}
        answer = json.dumps({"type": "control_response", "response": {"response": {"models": [row]}}})
        fake.write_text(
            "#!/bin/sh\n"
            '[ "$1" = "auth" ] && exec echo \'{"loggedIn": true}\'\n'
            f"read -r line\necho \"$line\" >> '{tmp_path}/reads'\necho '{answer}'\nread -r more\n"
        )
        fake.chmod(0o755)

    fake = tmp_path / "claude"
    saved = [
        {"id": "claude-opus-6-1", "name": "Opus 6.1", "fast_mode": {"tier": 1}},
        {"id": "claude-fable-6", "name": "Fable 6", "runtime": {"effort_levels": ["high"]}},
        {"id": "claude-sonnet-4-6", "name": "Sonnet 4.6", "disabled": True},
    ]
    folder = tmp_path / "cache" / "model-catalog"
    folder.mkdir(parents=True)
    (folder / "org-cc.json").write_text(json.dumps({"catalog": {"config": {"models": saved}}}))
    monkeypatch.setattr(claude, "find_claude", lambda: str(fake))
    monkeypatch.setattr(claude, "claude_login_token", lambda settings: None)
    monkeypatch.setattr(claude, "_config_dir", lambda env: tmp_path)

    install("claude-opus-6-1[1m]")
    models = await claude.PROVIDER.list_models()
    assert [(m.id, m.label, m.efforts, m.fast) for m in models[:2]] == [
        ("claude-opus-6-1", "Opus 6.1", ("low", "max"), True),
        ("claude-fable-6", "Fable 6", ("high",), False),
    ]
    ids = [model.id for model in models]
    assert "claude-opus-5-5" in ids
    assert "claude-sonnet-4-6" not in ids
    await claude.PROVIDER.list_models()
    reads = (tmp_path / "reads").read_text().splitlines()
    assert [json.loads(line)["request"] for line in reads] == [{"subtype": "initialize"}]

    install("claude-opus-6-2")
    os.utime(fake, (1, 1))
    assert (await claude.PROVIDER.list_models())[0].id == "claude-opus-6-2"


@pytest.mark.parametrize("binary", [None, "gone"])
@pytest.mark.parametrize("added", [False, True])
async def test_a_claude_that_cannot_start_is_no_sign_out(
    binary: str | None, added: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing CLI says nothing about the sign-in, so the list must not ask for one.

    Args:
        binary: The name of the CLI's file, which does not exist, or ``None`` when no CLI is found.
        added: Whether an added account is asked, not the first one.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces the CLI and the account signed in to Skynet.
    """
    monkeypatch.setattr(claude, "find_claude", lambda: binary and str(tmp_path / binary))
    monkeypatch.setattr(claude, "claude_login_token", lambda settings: None)
    models = await claude.PROVIDER.list_account_models({"CLAUDE_CONFIG_DIR": str(tmp_path)} if added else {})
    assert models
    assert not isinstance(models, SignedOutModels)


async def test_an_added_accounts_list_uses_its_own_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI is asked in the account's folder, and the account signed in to Skynet says nothing about it.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Installs the fake CLI and the account signed in to Skynet.
    """
    fake = tmp_path / "claude"
    fake.write_text(
        '#!/bin/sh\n[ -z "$CLAUDE_CODE_OAUTH_TOKEN" ] || exit 9\n'
        'case "$CLAUDE_CONFIG_DIR" in */in) echo \'{"loggedIn": true}\';; '
        "*/out) echo '{\"loggedIn\": false}'; exit 1;; *) exit 9;; esac\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(claude, "find_claude", lambda: str(fake))
    monkeypatch.setattr(claude, "claude_login_token", lambda settings: "skynet-account")
    monkeypatch.setattr(claude, "_AUTH_STATUS_SECONDS", 30.0)
    for name, signed_out in (("in", False), ("out", True)):
        models = await claude.PROVIDER.list_account_models({"CLAUDE_CONFIG_DIR": str(tmp_path / name)})
        assert isinstance(models, SignedOutModels) is signed_out


async def test_an_added_account_lists_its_own_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each account gets its own answer and saved catalog, and an added one never gets Skynet's token.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Installs the fake CLI and the account signed in to Skynet.
    """
    fake = tmp_path / "claude"
    fake.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "auth" ] && exec echo \'{"loggedIn": true}\'\n'
        'name="${CLAUDE_CONFIG_DIR##*/}"\nread -r line\n'
        f"echo \"$name:$CLAUDE_CODE_OAUTH_TOKEN\" >> '{tmp_path}/reads'\n"
        'echo "{\\"type\\":\\"control_response\\",\\"response\\":{\\"response\\":{\\"models\\":'
        '[{\\"value\\":\\"default\\",\\"resolvedModel\\":\\"claude-$name-9-1\\"}]}}}"\nread -r more\n'
    )
    fake.chmod(0o755)
    for name in ("first", "added"):
        catalog = tmp_path / name / "cache" / "model-catalog"
        catalog.mkdir(parents=True)
        saved = [{"id": f"claude-{name}-8-1", "name": f"{name} 8.1"}]
        (catalog / "org-cc.json").write_text(json.dumps({"catalog": {"config": {"models": saved}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "first"))
    monkeypatch.setattr(claude, "find_claude", lambda: str(fake))
    monkeypatch.setattr(claude, "claude_login_token", lambda settings: "skynet-account")

    for _ in range(2):
        for name, folder in (("first", {}), ("added", {"CLAUDE_CONFIG_DIR": str(tmp_path / "added")})):
            models = await claude.PROVIDER.list_account_models(folder)
            assert [model.id for model in models[:2]] == [f"claude-{name}-9-1", f"claude-{name}-8-1"]
    assert (tmp_path / "reads").read_text().split() == ["first:skynet-account", "added:"]


def test_claude_env_leaves_the_tools_and_timeouts_to_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skynet sets no to-do switch and no global MCP timeout, and the user's own values reach the CLI.

    Args:
        monkeypatch: Sets the variables of the CLI settings.
    """
    names = ("ENABLE_TODO_TOOLS", "ENABLE_TASKS", "UPFRONT_TOOLS")
    own = {"MCP_TOOL_TIMEOUT": "5000", "CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"}
    monkeypatch.setattr(claude_code, "cli_env", dict)
    monkeypatch.setattr(claude_code.cli_settings, "user_env", lambda _provider: {})
    env = claude_code.claude_env()
    assert not {"MCP_TOOL_TIMEOUT", *(f"CLAUDE_CODE_{name}" for name in names)} & env.keys()
    assert env["DISABLE_AUTOUPDATER"] == "1"

    monkeypatch.setattr(claude_code.cli_settings, "user_env", lambda _provider: own)
    assert own.items() <= claude_code.claude_env().items()


def test_tool_classification() -> None:
    """Tool kinds follow T3's classification table."""
    assert claude.approval_kind("Write") == "file_change"
    assert claude.approval_kind("multi_edit") == "file_change"
    assert claude.approval_kind("Grep") == "file_read"
    assert claude.approval_kind("WebFetch") == "command"
    assert claude.approval_kind("mcp__skynet__runs") == "mcp_tool"


def test_a_tool_searchs_references_keep_their_tool_names() -> None:
    """A tool search answers with references, not text; its result lists their names."""
    found = [{"type": "tool_reference", "tool_name": "WebFetch"}, {"type": "tool_reference", "tool_name": "LSP"}]
    assert claude._tool_result_text(found) == "WebFetch\nLSP"
    assert claude._tool_result_text([{"type": "text", "text": "a"}, {"type": "image"}]) == "a"


@pytest.mark.usefixtures("fake_cli")
def test_capabilities_declared() -> None:
    """The factory declares every optional feature this adapter implements."""
    assert claude.PROVIDER.capabilities == frozenset(
        {
            "attachments",
            "auto_review",
            "background_work",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "own_skills",
            "plan_mode",
            "rollback",
            "steer",
            "stop_subagent",
            "todo_list",
            "tool_search",
            "user_input",
        }
    )


@pytest.mark.usefixtures("fake_cli")
@pytest.mark.parametrize(
    ("file", "text", "offered"),
    [
        ("cfg/settings.json", '{"disableAutoMode": "disable"}', False),
        ("cfg/settings.json", '{"permissions": {"disableAutoMode": "disable"}}', False),
        ("cfg/remote-settings.json", '{"disableAutoMode": "disable"}', False),
        ("managed/managed-settings.json", '{"permissions": {"disableAutoMode": "disable"}}', False),
        ("managed/managed-settings.d/10-auto.json", '{"disableAutoMode": "disable"}', False),
        ("cfg/settings.json", '{"permissions": {"defaultMode": "auto"}}', True),
        ("cfg/settings.json", "[]", True),
        ("cfg/settings.json", "not json", True),
    ],
)
def test_a_settings_file_can_turn_the_auto_review_off(tmp_path: Path, file: str, text: str, offered: bool) -> None:
    """``disableAutoMode`` in a user or organization file removes Auto-review, as in T3.

    Args:
        tmp_path: Holds the config folder and the organization's folder.
        file: The settings file to write.
        text: Its content.
        offered: Whether Claude still has its auto review.
    """
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    assert ("auto_review" in claude.PROVIDER.capabilities) is offered


@pytest.mark.parametrize(
    ("reason", "messages"),
    [
        ("too_few_groups", []),
        ("aborted", []),
        ("media_unstrippable", ["Context compaction failed"]),
        (None, ["Context compaction failed"]),
        ("The model is busy", ["The model is busy"]),
    ],
)
def test_a_failed_compaction_shows_no_raw_code(reason: str | None, messages: list[str]) -> None:
    """A skipped compaction shows nothing, and a failed one never shows Claude's internal code.

    Args:
        reason: Claude's ``compact_error``.
        messages: The error rows that the chat shows.
    """
    record = {"type": "system", "subtype": "status", "compact_result": "failed", "compact_error": reason}
    session = cast(claude.ClaudeCodeSession, SimpleNamespace(_interrupted=False))
    events = claude.ClaudeCodeSession._system(session, record)

    assert events[0] == ContextCompacting(active=False)
    assert events[1:] == [Notice(level="error", message=message) for message in messages]


async def test_turn_options_and_plan_argv(fake_cli: Path, tmp_path: Path) -> None:
    """Effort, fast mode and plan mode map to T3's flags and settings.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    options = TurnOptions(effort="xhigh", fast_mode=True)
    session = claude.PROVIDER.create()
    await _collect(
        session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS, options=options, interaction_mode="plan")
    )
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--effort") + 1] == "xhigh"
    assert json.loads(argv[argv.index("--settings") + 1]) == {
        "fastMode": True,
        "showThinkingSummaries": True,
    }
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert "--allow-dangerously-skip-permissions" not in argv


@pytest.mark.parametrize("typed", ["make a plan", "/think"])
@pytest.mark.parametrize(
    ("mode", "flag"),
    [
        (ChatMode.SUPERVISED, "default"),
        (ChatMode.AUTO_ACCEPT_EDITS, "acceptEdits"),
        (ChatMode.AUTO, "auto"),
        (ChatMode.FULL_ACCESS, "bypassPermissions"),
    ],
)
async def test_a_plan_turn_asks_the_user_and_the_next_turn_has_the_chats_mode(
    fake_cli: Path, tmp_path: Path, mode: ChatMode, flag: str, typed: str
) -> None:
    """In a plan turn each command needs the user, and no answer can take the CLI out of plan mode.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        mode: The chat's mode.
        flag: The permission mode of the chat's normal turn.
        typed: The message of the plan turn.
    """
    session = claude.PROVIDER.create()
    plan = _config(tmp_path, "nested_modes", mode=mode, interaction_mode="plan")
    events = await _collect(session, plan, _answer(session, ApprovalDecision.ACCEPT_FOR_SESSION), typed)
    await session.close()
    assert len([event for event in events if isinstance(event, ApprovalRequested)]) == 1
    [answer] = _log(fake_cli, "answer")
    assert [item["type"] for item in answer["updatedPermissions"]] == ["addRules"]

    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    normal = _config(tmp_path, "nested_auto", mode=mode, resume_id="old-sess")
    events = await _collect(session, normal, _answer(session, ApprovalDecision.ACCEPT))
    await session.close()
    asked = [event for event in events if isinstance(event, ApprovalRequested)]
    assert len(asked) == 1
    first, second = _log(fake_cli, "argv")
    assert [argv[argv.index("--permission-mode") + 1] for argv in (first, second)] == ["plan", flag]


@pytest.mark.parametrize("scoped", [[], [{"display_name": "Fable", "utilization": 40, "resets_at": None}]])
async def test_overage_included_window(fake_cli: Path, tmp_path: Path, scoped: list[dict[str, Any]]) -> None:
    """The 7-day model limit notice names the probed model, else says "model" (T3 ``claudeUsageLimits``).

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        scoped: The model-scoped limits that the fake CLI reports.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "overage", env={"FAKE_SCENARIO": "overage", "FAKE_MODEL_SCOPED": json.dumps(scoped)})
    )
    await session.close()
    notice = next(event for event in events if isinstance(event, Notice))
    if scoped:
        assert notice.message == "Claude 7-day Fable usage limit reached."
    else:
        assert notice.message == "Claude 7-day model usage limit reached."


async def test_rich_events(fake_cli: Path, tmp_path: Path) -> None:
    """Usage, to-dos, subagents, file changes, command output, compaction and notices map as T3 maps them.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "rich"))
    await session.close()
    assert events[0] == UsageUpdated(
        used_tokens=116, input_tokens=115, cached_input_tokens=100, output_tokens=1, cache_write_tokens=5
    )
    assert events[1] == UsageUpdated(
        used_tokens=135, input_tokens=115, cached_input_tokens=100, output_tokens=20, cache_write_tokens=5
    )
    assert (
        PlanUpdated(
            steps=(
                PlanStep(step="Read", status="completed"),
                PlanStep(step="Fix", status="in_progress"),
                PlanStep(step="Ship", status="pending"),
            )
        )
        in events
    )
    started = {event.call_id: event for event in events if isinstance(event, ToolStarted)}
    assert started["toolu_todo"].kind == "other"
    assert started["toolu_agent"].kind == "subagent"
    assert started["toolu_child"].kind == "file_read"
    assert started["toolu_child"].parent_call_id == "toolu_agent"
    assert started["toolu_write"].kind == "file_change"
    assert started["toolu_bash"].kind == "command"
    assert started["toolu_web"].kind == "web_search"
    assert TextDelta(text="child says", parent_call_id="toolu_agent") in events
    finished = {event.call_id: event for event in events if isinstance(event, ToolFinished)}
    assert finished["toolu_write"].changes == (
        FileChange(path="/w/new.txt", change="add", diff="--- /dev/null\n+++ b//w/new.txt\n@@ -0,0 +1,2 @@\n+a\n+b\n"),
    )
    assert finished["toolu_edit"].changes == (
        FileChange(
            path="/w/old.txt", change="modify", diff="--- a//w/old.txt\n+++ b//w/old.txt\n@@ -1,1 +1,1 @@\n-x\n+y\n"
        ),
    )
    assert finished["toolu_bash"].output == "built\nwarn"
    assert finished["toolu_bash"].exit_code is None
    compactions = [event for event in events if isinstance(event, ContextCompacting | ContextCompacted)]
    assert compactions == [
        ContextCompacting(),
        ContextCompacted(trigger="manual"),
        ContextCompacting(active=False),
    ]
    assert UsageUpdated(used_tokens=300) in events
    notices = [event for event in events if isinstance(event, Notice)]
    assert notices[0] == Notice(level="error", message="too big")
    assert notices[1] == Notice(
        level="warning", message="Claude API rate limit. Retry 1 of 10.", kind="retry", retry_in_s=1.5
    )
    assert notices[2].kind == "rate_limit"
    assert notices[2].message == "Claude 5-hour usage limit reached."
    assert [event for event in events if isinstance(event, UsageLimitReached)] == [
        UsageLimitReached(4102444800.0, window_label="5h")
    ]
    assert notices[3] == Notice(level="warning", message="Model is deprecated")
    assert len(notices) == 4
    assert events[-3] == UsageUpdated(
        used_tokens=135,
        context_window=200000,
        input_tokens=115,
        cached_input_tokens=100,
        output_tokens=20,
        cost_usd=0.25,
        cache_write_tokens=5,
    )
    assert events[-2] == PromptSuggestions(suggestions=("Run the tests",))
    assert events[-1] == TurnCompleted(resume_id="sess-1")


async def test_an_answer_for_an_ended_cli_reports_that_it_did_not_arrive() -> None:
    """The write to an ended CLI fails without an error, so the result must tell that the answer got lost."""
    session = claude.PROVIDER.create()
    session._inputs["q"] = {"input": {"questions": []}, "tool_use_id": "toolu_q"}
    assert not await session.respond_input("q", {"Which db?": ["Postgres"]})


async def test_user_input(fake_cli: Path, tmp_path: Path) -> None:
    """AskUserQuestion becomes a user-input request, and the answers go back as T3 sends them.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = []
    async for event in session.run_turn(_config(tmp_path, "ask"), "hi"):
        events.append(event)
        if isinstance(event, UserInputRequested):
            assert not await session.respond_input("unknown", {"x": ["y"]})
            answers = {"Which db?": ["Postgres"], "Extras?": ["a", "b"]}
            assert await session.respond_input(event.request_id, answers)
    await session.close()
    request = next(event for event in events if isinstance(event, UserInputRequested))
    assert request.request_id == "req-toolu_q"
    assert request.questions == (
        InputQuestion(
            id="Which db?",
            question="Which db?",
            header="DB",
            options=(
                InputOption(label="Postgres", description="Relational"),
                InputOption(label="Mongo", description="Mongo"),
            ),
        ),
        InputQuestion(id="Extras?", question="Extras?", header="", multi_select=True),
    )
    answer = _log(fake_cli, "answer")[0]
    assert answer["behavior"] == "allow"
    assert answer["toolUseID"] == "toolu_q"
    assert answer["updatedInput"]["answers"] == {"Which db?": "Postgres", "Extras?": "a, b"}
    assert len(answer["updatedInput"]["questions"]) == 3
    assert events[-1] == TurnCompleted(resume_id="sess-1")


async def test_user_input_interrupt(fake_cli: Path, tmp_path: Path) -> None:
    """An interrupt cancels an open question with T3's message.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = []
    async for event in session.run_turn(_config(tmp_path, "ask_interrupt"), "hi"):
        events.append(event)
        if isinstance(event, UserInputRequested):
            await session.interrupt()
    await session.close()
    assert _log(fake_cli, "answer")[0] == {
        "behavior": "deny",
        "message": "User cancelled tool execution.",
        "toolUseID": "toolu_q",
    }
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="interrupted")


async def test_plan_mode_proposed_plan(fake_cli: Path, tmp_path: Path) -> None:
    """ExitPlanMode gives the proposed plan and is denied with T3's message.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "plan", interaction_mode="plan"))
    await session.close()
    assert ProposedPlan(markdown="# Plan\n1. Do it") in events
    assert not any(isinstance(event, ApprovalRequested) for event in events)
    answer = _log(fake_cli, "answer")[0]
    assert answer["behavior"] == "deny"
    assert answer["message"].startswith("The client captured your proposed plan.")
    assert events[-1] == TurnCompleted(resume_id="sess-1")


@pytest.mark.parametrize("state", ["started", "discarded"])
async def test_steer(fake_cli: Path, tmp_path: Path, state: str) -> None:
    """A steer goes in with priority next; the turn ends after the CLI answers or drops it.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        state: What the fake CLI does with the steer: ``started`` or ``discarded``.
    """
    session = claude.PROVIDER.create()
    events = []
    config = _config(tmp_path, "steer", env={"FAKE_SCENARIO": "steer", "FAKE_STEER_STATE": state})
    async for event in session.run_turn(config, "hi"):
        events.append(event)
        if event == TextDelta(text="working"):
            assert await session.steer("more") is True
    assert await session.steer("late") is False
    await session.close()
    steer = _log(fake_cli, "stdin")[3]
    assert steer["priority"] == "next"
    assert steer["message"]["content"] == [{"type": "text", "text": "more"}]
    assert [type(event) for event in events].count(TurnCompleted) == 1
    assert events[-1] == TurnCompleted(resume_id="sess-1")
    assert (TextDelta(text="steered") in events) is (state == "started")


@pytest.mark.parametrize(
    ("state", "stop_reason", "text"),
    [("started", "end_turn", ["They stopped."]), ("refused", "error", []), ("exit", "error", [])],
)
async def test_resume_with_unfinished_agents_answers_the_prompt(
    fake_cli: Path, tmp_path: Path, state: str, stop_reason: str, text: list[str]
) -> None:
    """A result that comes while the prompt is queued does not end the turn.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        state: What the fake CLI does with the prompt after the other turn's result.
        stop_reason: How the turn must end.
        text: The reply text that must arrive.
    """
    config = _config(tmp_path, "orphans", env={"FAKE_SCENARIO": "orphans", "FAKE_PROMPT_STATE": state})
    session = claude.PROVIDER.create()
    events = await asyncio.wait_for(_collect(session, config), 20)
    await session.close()
    assert [event.text for event in events if isinstance(event, TextDelta)] == text
    assert [event.stop_reason for event in events if isinstance(event, TurnCompleted)] == [stop_reason]
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].joined is (stop_reason == "end_turn")


async def test_task_output_tail(fake_cli: Path, tmp_path: Path) -> None:
    """A foreground Bash task's output file streams as tool output, as T3's tail does.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    tmpdir = tmp_path / "ctmp"
    tmpdir.mkdir()
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "tail", env={"FAKE_SCENARIO": "tail", "CLAUDE_CODE_TMPDIR": str(tmpdir)})
    events = await _collect(session, config)
    await session.close()
    deltas = [event for event in events if isinstance(event, ToolOutputDelta)]
    assert len(deltas) >= 2
    assert all(delta.call_id == "toolu_b" for delta in deltas)
    assert "".join(delta.text for delta in deltas) == "line1\nline2\nline3\n"
    finished = next(event for event in events if isinstance(event, ToolFinished))
    assert events.index(deltas[-1]) < events.index(finished)


@pytest.mark.parametrize("paused", ["", "patch", "top", "twice"])
async def test_stop_subagent(fake_cli: Path, tmp_path: Path, paused: str) -> None:
    """A subagent stop sends T3's ``stop_task`` and returns the task's native outcome.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        paused: How a subagent that waits for its own agents ends: a ``killed`` update, with or without a
            notification after it (BG-a-7).
    """
    session = claude.PROVIDER.create()
    assert await session.stop_subagent("toolu_agent") is None
    stops, ends = [], []
    env = {"FAKE_SCENARIO": "stop_task", "FAKE_PAUSED": paused}
    async for event in session.run_turn(_config(tmp_path, "stop_task", env=env), "hi"):
        if event == TextDelta(text="running"):
            stops.append(asyncio.create_task(session.stop_subagent("toolu_agent")))
        if isinstance(event, BackgroundEnded):
            ends.append(event)
    assert await stops[0] == "cancelled"
    assert ends == [BackgroundEnded(call_id="toolu_agent", outcome="cancelled")]
    assert await session.stop_subagent("toolu_agent") == "cancelled"
    assert await session.stop_subagent("toolu_other") is None
    await session.close()
    sent = [m["request"] for m in _log(fake_cli, "stdin") if m.get("request", {}).get("subtype") == "stop_task"]
    assert sent == [{"subtype": "stop_task", "task_id": "t9"}]


async def test_attachments(fake_cli: Path, tmp_path: Path) -> None:
    """Images and PDFs go as base64 blocks, and every attachment's path goes in the text.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    png = tmp_path / "a.png"
    png.write_bytes(b"PNG")
    pdf = tmp_path / "b.pdf"
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(pdf)
    broken = tmp_path / "d.pdf"
    broken.write_bytes(b"PDF")
    txt = tmp_path / "c.txt"
    txt.write_text("text")
    attachments = (
        Attachment(path=png, name="a.png", mime_type="image/png"),
        Attachment(path=pdf, name="b.pdf", mime_type="application/pdf"),
        Attachment(path=txt, name="c.txt", mime_type="text/plain"),
        Attachment(path=broken, name="d.pdf", mime_type="application/pdf"),
    )
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text", attachments=attachments))
    await session.close()
    content = _log(fake_cli, "stdin")[2]["message"]["content"]
    assert content[0] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "UE5H"}}
    assert content[1] == {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf", "data": b64encode(pdf.read_bytes()).decode()},
    }
    assert content[2] == {
        "type": "text",
        "text": (
            f'hi\n\n[Attached image "a.png" is saved at: {png}]\n\n'
            f'[Attached file "b.pdf" is saved at: {pdf}]\n\n[Attached file "c.txt" is saved at: {txt}]'
            f'\n\n[Attached file "d.pdf" is saved at: {broken}]'
        ),
    }


def _transcript_row(uid: str, parent: str | None, kind: str, content: Any, **extra: Any) -> dict[str, Any]:
    """Build one transcript line.

    Args:
        uid: The message uuid.
        parent: The parent uuid.
        kind: ``user`` or ``assistant``.
        content: The message content.
        **extra: Extra row fields.

    Returns:
        The row.
    """
    return {"uuid": uid, "parentUuid": parent, "type": kind, "message": {"role": kind, "content": content}, **extra}


_TRANSCRIPT = [
    _transcript_row("u1", None, "user", "first"),
    _transcript_row("a1", "u1", "assistant", [{"type": "text", "text": "one"}]),
    _transcript_row("u2", "a1", "user", [{"type": "text", "text": "second"}]),
    _transcript_row("a2", "u2", "assistant", [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]),
    _transcript_row("r2", "a2", "user", [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]),
    _transcript_row("a3", "r2", "assistant", [{"type": "text", "text": "two"}]),
    _transcript_row("s1", "a3", "user", "side", isSidechain=True),
    _transcript_row("u3", "a3", "user", "third"),
    _transcript_row("a4", "u3", "assistant", [{"type": "text", "text": "three"}]),
]


def test_rollback_cursor() -> None:
    """The cursor is the last message before the Nth-from-last prompt, without trailing interrupt rows."""
    assert claude.rollback_cursor(_TRANSCRIPT, 1) == "a3"
    assert claude.rollback_cursor(_TRANSCRIPT, 2) == "a1"
    assert claude.rollback_cursor(_TRANSCRIPT, 3) is None
    assert claude.rollback_cursor(_TRANSCRIPT, 4) is None
    interrupted = [
        *_TRANSCRIPT[:4],
        _transcript_row("i1", "a2", "user", [{"type": "text", "text": "[Request interrupted by user]"}]),
        _transcript_row("u4", "i1", "user", "again"),
        _transcript_row("a5", "u4", "assistant", [{"type": "text", "text": "four"}]),
    ]
    assert claude.rollback_cursor(interrupted, 1) == "a2"


def _save_transcript(tmp_path: Path, folder: str) -> Path:
    """Write the ``old-sess`` transcript into one project folder of the test's config folder.

    Args:
        tmp_path: The test's temp folder; it holds the config folder.
        folder: The project folder's name.

    Returns:
        The transcript file.
    """
    project = tmp_path / "cfg" / "projects" / folder
    project.mkdir(parents=True)
    transcript = project / "old-sess.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in _TRANSCRIPT) + "\nnot json\n")
    return transcript


@pytest.mark.parametrize(("turns", "fork", "resume_at"), [(1, False, "a3"), (2, True, "a1")])
async def test_rollback_and_fork_argv(
    fake_cli: Path, tmp_path: Path, turns: int, fork: bool, resume_at: str | None
) -> None:
    """Rollback resumes at the cursor from the CLI's transcript.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        turns: The number of turns to roll back.
        fork: Whether the turn forks the session.
        resume_at: The expected ``--resume-session-at`` value, or ``None``.
    """
    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    config = _config(tmp_path, "text", resume_id="old-sess", rollback_turns=turns, fork=fork)
    session = claude.PROVIDER.create()
    await _collect(session, config)
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--resume") + 1] == "old-sess"
    assert (argv[argv.index("--resume-session-at") + 1] if "--resume-session-at" in argv else None) == resume_at
    assert ("--fork-session" in argv) is fork


@pytest.mark.parametrize(
    ("saved", "turns"), [(True, 3), (True, 4), (False, 0)], ids=["every-turn", "past-history", "no-transcript"]
)
async def test_a_session_that_cannot_resume_fails_before_the_cli_starts(
    fake_cli: Path, tmp_path: Path, saved: bool, turns: int
) -> None:
    """A missing transcript, or a rollback with nothing left, ends the turn as a failed resume.

    Args:
        fake_cli: The fake CLI's log.
        tmp_path: The chat's folder.
        saved: Whether the transcript exists.
        turns: How many turns to roll back.
    """
    if saved:
        _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text", resume_id="old-sess", rollback_turns=turns))
    await session.close()
    assert [type(event) for event in events] == [TurnCompleted]
    assert (events[0].stop_reason, events[0].resume_failed, events[0].resume_id) == ("error", True, None)
    # The fake CLI writes its log only when it starts.
    with pytest.raises(FileNotFoundError):
        _log(fake_cli, "argv")


async def test_a_fork_in_another_folder_copies_the_transcript_into_its_own_project(
    fake_cli: Path, tmp_path: Path
) -> None:
    """A fork that runs in its own folder resumes a copy there; the source's transcript stays as it is.

    Args:
        fake_cli: The fake CLI's log.
        tmp_path: The fork's folder.
    """
    source = _save_transcript(tmp_path, "-parent-shell")
    before = source.read_bytes()
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text", resume_id="old-sess", rollback_turns=1, fork=True))
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--resume") + 1] == "old-sess"
    assert argv[argv.index("--resume-session-at") + 1] == "a3"
    assert "--fork-session" in argv
    copy = tmp_path / "cfg" / "projects" / claude.project_folder_name(tmp_path) / "old-sess.jsonl"
    assert copy.read_bytes() == before
    assert source.read_bytes() == before
    assert events[-1].resume_id == "sess-1"


async def test_fork_argv(fake_cli: Path, tmp_path: Path) -> None:
    """Fork adds --fork-session next to --resume.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text", resume_id="old-sess", fork=True))
    await session.close()
    argv = _log(fake_cli, "argv")[0]
    assert argv[argv.index("--resume") + 1] == "old-sess"
    assert "--fork-session" in argv
    assert "--resume-session-at" not in argv


@pytest.mark.parametrize("keep_alive", [False, True])
async def test_the_setting_off_asks_claude_for_no_suggestion(
    tmp_path: Path, fake_cli: Path, no_live: None, monkeypatch: pytest.MonkeyPatch, keep_alive: bool
) -> None:
    """With the setting off, the CLI gets no flag, so it makes no extra call, and a kept CLI holds no turn.

    Args:
        tmp_path: The working folder.
        fake_cli: The fake CLI's log.
        no_live: Stops a kept CLI.
        monkeypatch: Makes a wait for a suggestion longer than the test allows.
        keep_alive: Whether the CLI stays up after the turn.
    """
    monkeypatch.setattr(claude, "_LIVE_SUGGESTION_SECONDS", 60.0)
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "multi" if keep_alive else "text", keep_alive=keep_alive, prompt_suggestions=False)
    try:
        async with asyncio.timeout(20):
            events = await _collect(session, config)
    finally:
        await session.close()
    assert events[-1].stop_reason == "end_turn"
    assert "--prompt-suggestions" not in _log(fake_cli, "argv")[0]


def test_offerable_suggestion() -> None:
    """Suggestions follow T3's filter."""
    assert claude.offerable_suggestion(" Ship it ", "hi", False) == "Ship it"
    assert claude.offerable_suggestion("—", "hi", False) is None
    assert claude.offerable_suggestion("Delegated task done", "hi", False) is None
    assert claude.offerable_suggestion("update on pull request #3 (x)", "hi", False) is None
    assert claude.offerable_suggestion("hi", "hi", True) is None


@pytest.mark.parametrize(
    ("kind", "window"),
    [
        ("seven_day_opus", "seven_day_opus"),
        ("seven_day_sonnet", "seven_day_sonnet"),
        ("seven_day_overage_included", "seven_day_overage_included"),
        ("five_hour", None),
        ("seven_day", None),
        ("overage", None),
        ("new_window", None),
        (None, None),
    ],
)
async def test_a_limit_names_its_window_only_when_it_stops_one_model(kind: str | None, window: str | None) -> None:
    """A window that Skynet does not know counts for the whole account.

    Args:
        kind: The window that the CLI names.
        window: The window in the event.
    """
    session = claude.PROVIDER.create()
    reached = session._limit_notice({"status": "rejected", "rateLimitType": kind, "resetsAt": 4102444800})
    label = {"five_hour": "5h", "seven_day": "7d"}.get(str(kind))
    assert reached[1:] == [UsageLimitReached(4102444800.0, window, label)]


def test_usage_limit_notice() -> None:
    """The text names the limit and its reset, and never says that the turn waits."""
    info = {"rateLimitType": "seven_day", "resetsAt": 1000 + 2 * 3600 + 5 * 60}
    assert claude._usage_limit_notice(info, 1000) == "Claude 7-day usage limit reached. It resets in 2h 5m."
    assert claude._usage_limit_notice({}, 1000) == "Claude usage limit reached."


@pytest.mark.parametrize(
    ("last", "after", "error"),
    [
        ({"status": "rejected"}, "wait", "Claude 5-hour usage limit reached."),
        ({"status": "rejected"}, "exit", "Claude 5-hour usage limit reached."),
        ({"status": "rejected"}, "empty", "Claude 5-hour usage limit reached."),
        ({"status": "rejected"}, "refuse", "You have hit your limit"),
        ({"status": "rejected"}, "answer", None),
        ({"status": "allowed_warning"}, "slow", None),
        ({"status": "rejected", "overageStatus": "allowed"}, "slow", None),
        ({"status": "rejected", "isUsingOverage": True}, "slow", None),
    ],
)
async def test_a_usage_limit_ends_the_turn_with_its_error(
    fake_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    last: dict[str, Any],
    after: str,
    error: str | None,
) -> None:
    """A CLI that waits for the reset is stopped. A warning, credits or a model that answers end nothing.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        monkeypatch: Shortens the time that the CLI has to end by itself.
        last: The limit event's state.
        after: What the CLI does after the event.
        error: The turn's error, or ``None`` when it ends well.
    """
    monkeypatch.setattr(claude, "_USAGE_LIMIT_GRACE_SECONDS", 0.3)
    env = {"FAKE_SCENARIO": "limit", "FAKE_LIMIT": json.dumps(last), "FAKE_AFTER": after}
    session = claude.PROVIDER.create()
    events = await asyncio.wait_for(_collect(session, _config(tmp_path, "limit", env=env)), 15)
    await session.close()
    done = events[-1]
    assert isinstance(done, TurnCompleted)
    assert (done.stop_reason, done.error) == ("error" if error else "end_turn", error)
    reached = [event for event in events if isinstance(event, UsageLimitReached)]
    assert reached == ([UsageLimitReached(4102444800.0, window_label="5h")] if last == {"status": "rejected"} else [])


@pytest.mark.parametrize(
    ("name", "identity"),
    [
        ("mcp__skynet__list_jobs", ("skynet", "list_jobs")),
        ("mcp__other__list_jobs", ("other", "list_jobs")),
        ("list_jobs", ("", "")),
        ("mcp__skynet", ("", "")),
        ("skynet__list_jobs", ("", "")),
    ],
)
def test_an_mcp_tool_name_splits_into_its_server_and_tool(name: str, identity: tuple[str, str]) -> None:
    """Claude Code's ``mcp__<server>__<tool>`` name gives the server; any other form gives none.

    Args:
        name: The CLI's tool name.
        identity: The expected server and tool.
    """
    assert mcp_name(name) == identity


async def test_an_effort_claude_does_not_take_is_left_out(fake_cli: Path, tmp_path: Path) -> None:
    """A saved effort that ``claude --effort`` does not name, such as ``ultracode``, is not sent.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text", options=TurnOptions(effort="ultracode")))
    await session.close()
    assert "--effort" not in _log(fake_cli, "argv")[0]


async def test_new_session_asks_the_cli_for_a_title(fake_cli: Path, tmp_path: Path) -> None:
    """A new chat asks ``generate_session_title`` once, right after its first prompt.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    message = "  " + "a" * 1999 + "\U0001f600 rest"
    events = await _collect(session, _config(tmp_path, "titled", title_message=message))
    await session.close()
    asks = [line for line in _log(fake_cli, "stdin") if line.get("type") == "control_request"][2:]
    assert [ask["request"] for ask in asks] == [
        {"subtype": "generate_session_title", "description": "a" * 1999, "persist": False},
        {"subtype": "get_context_usage"},
    ]
    assert events[-3:] == [
        SessionTitled(title="Greeting  chat"),
        PromptSuggestions(suggestions=("Run the tests", "Check the logs")),
        TurnCompleted(resume_id="sess-1", stop_reason="end_turn"),
    ]
    assert _log(fake_cli, "stdin_closed") == [True]


async def test_resumed_session_asks_no_title(fake_cli: Path, tmp_path: Path) -> None:
    """Without a first message the session asks the CLI for no title.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "titled"))
    await session.close()
    asks = [line for line in _log(fake_cli, "stdin") if line.get("type") == "control_request"]
    assert [ask["request"]["subtype"] for ask in asks] == ["initialize", "get_usage", "get_context_usage"]
    assert not any(isinstance(event, SessionTitled) for event in events)


async def test_the_cli_context_report_after_the_result_becomes_the_last_usage(fake_cli: Path, tmp_path: Path) -> None:
    """The ``get_context_usage`` answer gives the turn's total, window, threshold and rows; free space is no row.

    Args:
        fake_cli: Installs the fake ``claude``.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "text", env={"FAKE_SCENARIO": "text", "FAKE_CONTEXT_REPORT": "1"})
    events = await _collect(session, config)
    await session.close()
    usage = [event for event in events if isinstance(event, UsageUpdated)][-1]
    assert (usage.used_tokens, usage.context_window, usage.auto_compact_threshold) == (1200, 200000, 167000)
    assert usage.rows == (("messages", 1200),)
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")


@pytest.mark.parametrize("with_ids", [True, False])
async def test_the_cli_context_report_names_the_parts_of_each_row(
    fake_cli: Path, tmp_path: Path, with_ids: bool
) -> None:
    """Each row gets the parts that Claude Code counted, with and without category ids (SKY-1456).

    Args:
        fake_cli: Installs the fake ``claude``.
        tmp_path: The test's temporary folder.
        with_ids: Whether the CLI is new enough to send category ids.
    """
    categories = [
        ("system_prompt", "System prompt", 100),
        ("system_tools", "System tools", 200),
        ("mcp_tools", "MCP tools", 90),
        ("mcp_tools_deferred", "MCP tools (deferred)", 999),
        ("mcp_instructions", "MCP server instructions", 20),
        ("custom_agents", "Custom agents", 30),
        ("memory_files", "Memory files", 70),
        ("skills", "Skills", 40),
        ("messages", "Messages", 650),
        ("autocompact_buffer", "Autocompact buffer", 33000),
        ("free_space", "Free space", 165800),
    ]
    home = Path.home()
    encoded = str(home).replace("/", "-").replace(".", "-").replace("_", "-")
    parts = {
        "categories": [
            {"name": name, "tokens": tokens, "isDeferred": key.endswith("_deferred")}
            | ({"id": key} if with_ids else {})
            for key, name, tokens in categories
        ],
        "systemTools": [{"name": "Read", "tokens": 50}, {"name": "Bash", "tokens": 120}],
        "deferredBuiltinTools": [
            {"name": "WebFetch", "tokens": 30, "isLoaded": True},
            {"name": "Monitor", "tokens": 80, "isLoaded": False},
        ],
        "mcpTools": [
            {"name": "mcp__docs__search", "serverName": "docs", "tokens": 90, "isLoaded": True},
            {"name": "mcp__docs__write", "serverName": "docs", "tokens": 400, "isLoaded": False},
        ],
        "mcpInstructions": [{"serverName": "docs", "tokens": 20}],
        "agents": [{"agentType": "reviewer", "source": "projectSettings", "tokens": 30}],
        "memoryFiles": [
            {"path": str(tmp_path / "CLAUDE.md"), "type": "Project", "tokens": 10},
            {"path": str(home / ".claude" / "CLAUDE.md"), "type": "User", "tokens": 40},
            {"path": f"{home}/.claude/projects/{encoded}-app/memory/MEMORY.md", "type": "AutoMem", "tokens": 15},
            {"path": "/elsewhere/person/CLAUDE.md", "type": "Managed", "tokens": 5},
        ],
        "skills": {"skillFrontmatter": [{"name": "deploy", "source": "userSettings", "tokens": 40}]},
        "messageBreakdown": {
            "userMessageTokens": 100,
            "assistantMessageTokens": 200,
            "toolCallTokens": 50,
            "toolResultTokens": 300,
            "attachmentTokens": 0,
            "toolCallsByType": [],
        },
    }
    session = claude.PROVIDER.create()
    env = {"FAKE_SCENARIO": "text", "FAKE_CONTEXT_REPORT": "1", "FAKE_CONTEXT_PARTS": json.dumps(parts)}
    events = await _collect(session, _config(tmp_path, "text", env=env))
    await session.close()
    usage = [event for event in events if isinstance(event, UsageUpdated)][-1]
    assert (usage.count_method, usage.buffer_tokens) == ("cli", 33000)
    assert usage.rows == (
        ("system_prompt", 100),
        ("builtin_tools", 200),
        ("connector_tools", 90),
        ("connector_instructions", 20),
        ("custom_agents", 30),
        ("memory_files", 70),
        ("skills", 40),
        ("messages", 650),
    )
    assert dict(usage.row_items) == {
        "builtin_tools": (("Bash", 120, ""), ("Read", 50, ""), ("WebFetch", 30, "")),
        "connector_tools": (("search", 90, "docs"),),
        "connector_instructions": (("docs", 20, ""),),
        "custom_agents": (("reviewer", 30, ""),),
        "memory_files": (
            ("~/.claude/CLAUDE.md", 40, ""),
            ("~/.claude/projects/-app/memory/MEMORY.md", 15, ""),
            ("CLAUDE.md", 10, ""),
            ("CLAUDE.md", 5, ""),
        ),
        "skills": (("deploy", 40, ""),),
        "messages": (("tool_results", 300, ""), ("assistant", 250, ""), ("user", 100, "")),
    }


async def test_the_context_report_keeps_the_last_calls_cache_writes(fake_cli: Path, tmp_path: Path) -> None:
    """The ``get_context_usage`` snapshot keeps the cache writes of the turn's last call (SKY-1353).

    Args:
        fake_cli: Installs the fake ``claude``.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "rich", env={"FAKE_SCENARIO": "rich", "FAKE_CONTEXT_REPORT": "1"})
    events = await _collect(session, config)
    await session.close()
    usage = [event for event in events if isinstance(event, UsageUpdated)][-1]
    assert (usage.used_tokens, usage.input_tokens, usage.cache_write_tokens) == (1200, 115, 5)


def test_title_input_keeps_2000_utf16_units() -> None:
    """The title input is trimmed and cut to 2000 UTF-16 units without a half surrogate pair."""
    assert claude.title_input("  hi  ") == "hi"
    assert claude.title_input("   ") == ""
    assert claude.title_input("\U0001f600" * 1001) == "\U0001f600" * 1000
    assert claude.title_input("a" + "\U0001f600" * 1000) == "a" + "\U0001f600" * 999


async def test_an_unanswered_title_request_ends_after_its_wait(
    fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI that never answers the title request still gets stdin closed when the wait ends.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        monkeypatch: Shortens the title wait.
    """
    monkeypatch.setattr(claude, "_TITLE_WAIT_SECONDS", 0.2)
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "titled", title_message="hi", env={"FAKE_SCENARIO": "titled", "FAKE_NO_TITLE": "1"})
    events = await _collect(session, config)
    await session.close()
    asks = [line for line in _log(fake_cli, "stdin") if line.get("type") == "control_request"]
    assert [ask["request"]["subtype"] for ask in asks[-2:]] == ["generate_session_title", "get_context_usage"]
    assert not any(isinstance(event, SessionTitled) for event in events)
    assert events[-2:] == [
        PromptSuggestions(suggestions=("Run the tests", "Check the logs")),
        TurnCompleted(resume_id="sess-1", stop_reason="end_turn"),
    ]
    assert _log(fake_cli, "stdin_closed") == [True]


@pytest.fixture
def no_spare(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Start each test with no parked spare and no recorded misses, and drop what it leaves.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Yields:
        Nothing.
    """
    monkeypatch.setattr(claude, "_spare", None)
    monkeypatch.setattr(claude, "_spare_misses", claude.deque())
    yield
    left = claude._spare
    if left is not None:
        os.killpg(left.proc.pid, 9)
        left.home.cleanup()


async def test_a_prewarmed_spare_runs_the_first_turn(fake_cli: Path, tmp_path: Path, no_spare: None) -> None:
    """A turn claims the parked spare: the folder, system prompt and MCP servers go over stdin.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
    """
    config = _config(tmp_path, "text", system_prompt="Be brief.")
    assert await claude.prewarm(config)
    session = claude.PROVIDER.create()
    events = await _collect(session, config)
    await session.close()
    assert claude._spare is None
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    [argv] = _log(fake_cli, "argv")
    assert "--await-claim" in argv
    assert "--mcp-config" not in argv
    assert "--append-system-prompt" not in argv
    stdin = _log(fake_cli, "stdin")
    assert [m["request"]["subtype"] for m in stdin[:3]] == ["claim_session", "initialize", "mcp_set_servers"]
    assert stdin[0]["request"]["cwd"] == str(tmp_path)
    # CLI 2.1.353 drops a claim's prompt, so only the initialize after the claim sends it.
    assert stdin[0]["request"] == {"subtype": "claim_session", "cwd": str(tmp_path)}
    assert stdin[1]["request"] == {"subtype": "initialize", "appendSystemPrompt": "Be brief."}
    assert sum("appendSystemPrompt" in m.get("request", {}) for m in stdin) == 1
    [mcp] = _log(fake_cli, "mcp")
    assert mcp["mcpServers"]["skynet"]["headers"]["Authorization"] == "Bearer tok-secret"


async def test_a_spare_with_other_options_stays_parked(fake_cli: Path, tmp_path: Path, no_spare: None) -> None:
    """A turn whose start options differ from the spare's starts cold and leaves the spare.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
    """
    assert await claude.prewarm(_config(tmp_path, "text", model="claude-sonnet-5-5"))
    spare = claude._spare
    assert spare is not None
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text"))
    await session.close()
    assert claude._spare is spare
    cold = [argv for argv in _log(fake_cli, "argv") if "--mcp-config" in argv]
    assert len(cold) == 1
    await claude._drop_spare(spare)
    claude._spare = None


@pytest.fixture
async def no_live() -> Any:
    """Start each test with no kept CLI, and stop what it leaves before its loop closes.

    Yields:
        Nothing.
    """
    kept_clis.kept.clear()
    yield
    while kept_clis.kept:
        await kept_clis.end(kept_clis.kept.popitem()[1])
    await asyncio.gather(*kept_clis.closing)


def _kept_config(tmp_path: Path, **changes: Any) -> SessionConfig:
    """Build the config of a stored chat's turn, whose CLI stays up after the turn.

    Args:
        tmp_path: The working folder.
        **changes: Fields to override.

    Returns:
        The config.
    """
    return _config(tmp_path, "multi", keep_alive=True, **changes)


def _save_session(tmp_path: Path) -> None:
    """Write a ``sess-1`` transcript, so a cold turn can resume the session.

    Args:
        tmp_path: The test's temp folder; it holds the config folder.
    """
    project = tmp_path / "cfg" / "projects" / claude.project_folder_name(tmp_path)
    project.mkdir(parents=True, exist_ok=True)
    (project / "sess-1.jsonl").write_text("\n".join(json.dumps(row) for row in _TRANSCRIPT) + "\n")


async def _gone(pid: int) -> bool:
    """Wait a moment for a process to end.

    Args:
        pid: The process id.

    Returns:
        Whether the process is gone.
    """
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.05)
    return False


async def _first_turn(tmp_path: Path) -> int:
    """Run a new chat's first turn, which keeps its CLI up.

    Args:
        tmp_path: The test's temporary folder.

    Returns:
        The kept CLI's process id.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path))
    await session.close()
    assert events[-2:] == [
        PromptSuggestions(suggestions=("Next",)),
        TurnCompleted(resume_id="sess-1", stop_reason="end_turn"),
    ]
    assert list(kept_clis.kept) == ["sess-1"]
    return kept_clis.kept["sess-1"].proc.pid


async def test_a_kept_cli_runs_the_next_turn(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """The chat's next turn reuses the kept CLI: no new start, and the new MCP server goes over stdin.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    pid = await _first_turn(tmp_path)
    mcp = McpEndpoint(name="skynet", url="http://127.0.0.1:10/mcp", token="tok-2")
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", mcp=mcp))
    await session.close()
    assert TextDelta(text="turn 2") in events
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert len(_log(fake_cli, "argv")) == 1
    assert kept_clis.kept["sess-1"].proc.pid == pid
    subtypes = [m["request"]["subtype"] for m in _log(fake_cli, "stdin") if m.get("type") == "control_request"]
    assert subtypes == [
        "initialize",
        "get_usage",
        "get_context_usage",
        "mcp_set_servers",
        "get_usage",
        "get_context_usage",
    ]
    assert _log(fake_cli, "mcp")[-1]["mcpServers"]["skynet"]["headers"] == {"Authorization": "Bearer tok-2"}
    assert _log(fake_cli, "stdin_closed") == []


def _last_cost(events: list[Any]) -> float | None:
    """Return the cost that a turn's last usage carries.

    Args:
        events: The turn's events.

    Returns:
        The cost in USD, or ``None`` when the turn does not know it.
    """
    return [event.cost_usd for event in events if isinstance(event, UsageUpdated)][-1]


async def test_each_turn_of_a_kept_cli_reports_only_its_own_cost(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """The CLI's total grows over the turns of its process; a turn reports what it added.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_SPENT": "0"}
    for resume_id in (None, "sess-1", "sess-1"):
        session = claude.PROVIDER.create()
        events = await _collect(session, _kept_config(tmp_path, env=env, resume_id=resume_id))
        await session.close()
        assert _last_cost(events) == pytest.approx(0.25)
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_resumed_session_knows_its_cost_from_the_second_turn(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A resumed process counts the session's earlier spend too, so its first turn has no known cost.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    env = {"FAKE_SCENARIO": "multi", "FAKE_SPENT": "7"}
    costs = []
    for _ in range(2):
        session = claude.PROVIDER.create()
        costs.append(_last_cost(await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1"))))
        await session.close()
    assert costs == [None, pytest.approx(0.25)]
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_turn_with_other_options_starts_cold(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """A changed system prompt stops the kept CLI and resumes the session in a new one.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    pid = await _first_turn(tmp_path)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", system_prompt="Be brief."))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    first, second = _log(fake_cli, "argv")
    assert "--resume" not in first
    assert second[second.index("--resume") + 1] == "sess-1"
    assert await _gone(pid)


@pytest.mark.parametrize("failure", ["died", "silent"])
async def test_a_failed_kept_cli_falls_back_to_a_cold_start(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A kept CLI that died, or does not answer, gives way to a cold ``--resume``; the turn still ends well.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Shortens the reuse wait.
        failure: How the kept CLI fails.
    """
    _save_session(tmp_path)
    pid = await _first_turn(tmp_path)
    if failure == "died":
        proc = kept_clis.kept["sess-1"].proc
        proc.kill()
        await proc.wait()
    else:
        monkeypatch.setattr(claude, "_LIVE_REUSE_SECONDS", 0.3)
        await asyncio.to_thread(Path(f"{fake_cli}.mute").touch)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1"))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert len(_log(fake_cli, "argv")) == 2
    assert await _gone(pid)


async def test_an_idle_kept_cli_closes(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kept CLI that no turn takes closes after its idle time.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Shortens the idle time.
    """
    monkeypatch.setattr(kept_clis, "IDLE_SECONDS", 0.1)
    pid = await _first_turn(tmp_path)
    assert await _gone(pid)
    assert not kept_clis.kept


async def test_the_oldest_kept_cli_closes_over_the_cap(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the cap, the least recently used kept CLI closes.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Sets the cap to one.
    """
    monkeypatch.setattr(kept_clis, "LIMIT", 1)
    old = await _first_turn(tmp_path)
    # The fake names every session sess-1; the first chat moves aside under another id.
    kept_clis.kept["other"] = kept_clis.kept.pop("sess-1")
    new = await _first_turn(tmp_path)
    assert await _gone(old)
    assert list(kept_clis.kept) == ["sess-1"]
    assert kept_clis.kept["sess-1"].proc.pid == new


def _name_lost(names: list[str], name: str, _ends: list[BackgroundEnded]) -> None:
    """Record which kept CLI told its chat of lost work.

    Args:
        names: The record.
        name: The CLI's name.
        _ends: Unused.
    """
    names.append(name)


async def test_an_idle_cli_is_not_kept_when_every_kept_cli_has_open_work(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At a full cap of busy CLIs, the idle one stops with its turn, and its chat's next turn resumes cold.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Sets the cap to two.
    """
    monkeypatch.setattr(kept_clis, "LIMIT", 2)
    lost: list[str] = []
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open"}
    for name in ("busy-1", "busy-2"):
        session = claude.PROVIDER.create()
        config = _kept_config(
            tmp_path, env=env, on_wake=lambda: None, on_background_end=partial(_name_lost, lost, name)
        )
        await _collect(session, config)
        await session.close()
        # The fake names every session sess-1; the chat moves aside under another id.
        kept_clis.kept[name] = kept_clis.kept.pop("sess-1")
    busy = [entry.proc for entry in kept_clis.kept.values()]
    _save_session(tmp_path)
    for resume_id in (None, "sess-1"):
        session = claude.PROVIDER.create()
        events = await _collect(session, _kept_config(tmp_path, resume_id=resume_id, on_wake=lambda: None))
        proc = session._proc
        assert proc is not None
        await session.close()
        assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
        # The next turn resumes the same session, so this CLI must be gone when the turn ends.
        assert proc.returncode is not None
    assert "--resume" in _log(fake_cli, "argv")[-1]
    assert list(kept_clis.kept) == ["busy-1", "busy-2"]
    assert [kept.returncode for kept in busy] == [None, None]
    assert lost == []


async def test_a_cli_that_owes_a_reply_counts_as_working_at_the_cap(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its task ended and its own turn did not begin yet: an idle CLI goes first, and none comes when only it stays.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Sets the cap.
    """
    monkeypatch.setattr(kept_clis, "LIMIT", 2)
    for name in ("owes", "idle", "sess-1"):
        session = claude.PROVIDER.create()
        await _collect(session, _kept_config(tmp_path))
        if name == "sess-1":
            kept_clis.kept["owes"].reply_until = time.monotonic() + 60
        await session.close()
        # The fake names every session sess-1; the chat moves aside under another id.
        kept_clis.kept[name] = kept_clis.kept.pop("sess-1")
    assert list(kept_clis.kept) == ["owes", "sess-1"]
    monkeypatch.setattr(kept_clis, "LIMIT", 1)
    assert not kept_clis.full_of_work("owes")
    assert kept_clis.full_of_work("sess-1")


async def test_an_update_waits_after_a_task_ended_between_turns(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher reads the task's end, and the CLI can still begin its turn about it, so no update runs yet.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    entry = kept_clis.kept["sess-1"]
    assert entry.proc.stdin is not None
    stop = {"type": "control_request", "request_id": "stop", "request": {"subtype": "stop_task", "task_id": "bg1"}}
    entry.proc.stdin.write(json.dumps(stop).encode() + b"\n")
    await _until(lambda: not entry.open_tasks)
    assert await _update(monkeypatch) == "busy"
    entry.reply_until = 0.0
    assert await _update(monkeypatch) == "updated"


async def test_a_stopped_turn_does_not_keep_its_cli(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """An interrupted turn stops its CLI, as a turn with no keep-alive does.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    session = claude.PROVIDER.create()
    turn: Any = session.run_turn(_config(tmp_path, "hang", keep_alive=True), "hi")
    assert await anext(turn) == TextDelta(text="working")
    await session.interrupt()
    events = [event async for event in turn]
    await session.close()
    assert events[-1].stop_reason == "interrupted"
    assert not kept_clis.kept
    assert await _gone(_log(fake_cli, "pid")[0])


async def test_a_spare_that_no_turn_takes_stops_at_its_time_limit(
    fake_cli: Path, tmp_path: Path, no_spare: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unclaimed spare stops after ``_SPARE_TTL_SECONDS``, so no idle ``claude`` stays up.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        monkeypatch: Shortens the time limit.
    """
    monkeypatch.setattr(claude, "_SPARE_TTL_SECONDS", 0.1)
    assert await claude.prewarm(_config(tmp_path, "text"))
    spare = claude._spare
    assert spare is not None
    await asyncio.sleep(0.3)
    assert claude._spare is None
    assert await _gone(spare.proc.pid)


async def test_a_claude_sign_out_stops_the_spare_and_the_kept_clis(
    fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """``stop_provider`` (the sign-out route) stops the spare and every kept CLI.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    kept = await _first_turn(tmp_path)
    assert await claude.prewarm(_config(tmp_path, "text", model="claude-sonnet-5-5"))
    spare = claude._spare
    assert spare is not None
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    assert claude._spare is None
    assert not kept_clis.kept
    assert await _gone(spare.proc.pid)
    assert await _gone(kept)


async def test_a_sign_out_of_one_account_leaves_the_clis_of_the_others(
    fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """A sign-out of an added account stops its own CLIs only; the first account's stay, and the other way round.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    kept = await _first_turn(tmp_path)
    added = str(tmp_path / "added")
    env = {"FAKE_SCENARIO": "text", "CLAUDE_CONFIG_DIR": added}
    assert await claude.prewarm(_config(tmp_path, "text", env=env))
    spare = claude._spare
    assert spare is not None
    await kept_clis.stop_provider(claude.PROVIDER_ID, added)
    assert claude._spare is None
    assert await _gone(spare.proc.pid)
    assert kept_clis.kept["sess-1"].proc.pid == kept
    assert await claude.prewarm(_config(tmp_path, "text", env=env))
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    assert await _gone(kept)
    assert claude._spare is not None


@pytest.mark.parametrize("spare_added", [True, False], ids=["added_spare", "first_spare"])
async def test_an_update_stops_the_clis_of_every_account(
    spare_added: bool, fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """An update of ``claude`` stops the kept CLI of one account and the spare of another one.

    Args:
        spare_added: Whether the added account has the spare and the first one the kept CLI, or the other way round.
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    added_env = {"FAKE_SCENARIO": "text", "CLAUDE_CONFIG_DIR": str(tmp_path / "added")}
    first_env = {"FAKE_SCENARIO": "text"}
    kept_env, spare_env = (first_env, added_env) if spare_added else (added_env, first_env)
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text", keep_alive=True, env=kept_env))
    await session.close()
    [kept] = kept_clis.kept.values()
    assert await claude.prewarm(_config(tmp_path, "text", model="claude-sonnet-5-5", env=spare_env))
    spare = claude._spare
    assert spare is not None
    assert spare.account != kept.account
    before = [claude.login_generation(account) for account in (kept.account, spare.account)]
    await kept_clis.retire_provider(claude.PROVIDER_ID)
    assert claude._spare is None
    assert not kept_clis.kept
    assert await _gone(spare.proc.pid)
    assert await _gone(kept.proc.pid)
    # A turn or a prewarm that started before the update keeps no CLI either.
    assert [claude.login_generation(account) for account in (kept.account, spare.account)] == [n + 1 for n in before]


async def test_the_app_exit_kills_the_spare_and_the_kept_clis(
    fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """The ``atexit`` hooks kill the spare and every kept CLI when the backend process ends.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    kept = await _first_turn(tmp_path)
    assert await claude.prewarm(_config(tmp_path, "text", model="claude-sonnet-5-5"))
    spare = claude._spare
    assert spare is not None
    kept_clis.kill_all()
    claude._kill_spare()
    # The hook runs at exit and leaves the spare's slot; the test clears it for the fixture.
    claude._spare = None
    spare.home.cleanup()
    assert not kept_clis.kept
    assert await _gone(spare.proc.pid)
    assert await _gone(kept)


async def test_a_cli_that_wrote_a_turn_after_the_last_one_starts_cold(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """Turn output that the CLI writes after its result stops it, not kept; the next turn starts cold.

    The output comes while the session waits for the context report, so the CLI is never kept.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    env = {"FAKE_SCENARIO": "multi", "FAKE_STALE": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env))
    await session.close()
    assert "sess-1" not in kept_clis.kept
    pid = _log(fake_cli, "pid")[0]
    # The stale delta and result reach the pipe before the next turn starts.
    await asyncio.sleep(0.6)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", env=env))
    await session.close()
    assert TextDelta(text="stale") not in events
    assert TextDelta(text="turn 1") in events
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    _, second = _log(fake_cli, "argv")
    assert second[second.index("--resume") + 1] == "sess-1"
    assert await _gone(pid)


async def test_a_kept_cli_that_wrote_a_turn_after_the_context_answer_ends_it_before_the_next_prompt(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A turn of the CLI's own that comes after the context answer reaches the chat before the next prompt goes out.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_STALE_LATE": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env))
    await session.close()
    assert "sess-1" in kept_clis.kept
    # The stale delta and result reach the pipe before the next turn starts.
    await asyncio.sleep(0.6)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", env=env))
    await session.close()
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert texts == ["stale", "\n\n", "turn 2"]
    assert [event for event in events if isinstance(event, TurnCompleted)] == [
        TurnCompleted(resume_id="sess-1", stop_reason="end_turn", joined=True)
    ]
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_kept_cli_with_a_system_line_before_the_answer_starts_cold(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A ``system`` line after the result stops the CLI, not kept; its later output is not shown.

    The line comes while the session waits for the context report, so the CLI is never kept.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    env = {"FAKE_SCENARIO": "multi", "FAKE_STALE_SYSTEM": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env))
    await session.close()
    assert "sess-1" not in kept_clis.kept
    pid = _log(fake_cli, "pid")[0]
    # The init line reaches the pipe before the next turn starts.
    await asyncio.sleep(0.6)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", env=env))
    await session.close()
    assert TextDelta(text="stale") not in events
    assert TextDelta(text="turn 1") in events
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    _, second = _log(fake_cli, "argv")
    assert second[second.index("--resume") + 1] == "sess-1"
    assert await _gone(pid)


async def test_a_turn_and_a_prewarm_that_read_the_token_before_a_sign_out_keep_no_cli(
    fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """A turn or prewarm whose sign-out count is older than the current one keeps no CLI.

    The caller reads the count before the login token; a sign-out between the two reads raises
    the count, so the CLI that got the old token does not stay up.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    before = claude.login_generation()
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    assert not await claude.prewarm(_config(tmp_path, "text", login_generation=before))
    assert claude._spare is None
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, login_generation=before))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert not kept_clis.kept
    assert await _gone(_log(fake_cli, "pid")[0])


@pytest.mark.parametrize(("task", "kept"), [("open", False), ("done", True)])
async def test_a_turn_with_an_open_task_does_not_keep_its_cli(
    fake_cli: Path, tmp_path: Path, no_live: None, task: str, kept: bool
) -> None:
    """A background task with no ``task_notification`` can start a turn later, so its CLI stops.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        task: Whether the turn's task is still open or done at the turn's end.
        kept: Whether the CLI must stay up.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env={"FAKE_SCENARIO": "multi", "FAKE_TASK": task}))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert (list(kept_clis.kept) == ["sess-1"]) is kept
    if not kept:
        assert await _gone(_log(fake_cli, "pid")[0])


async def test_a_turn_that_runs_during_a_sign_out_does_not_keep_its_cli(
    fake_cli: Path, tmp_path: Path, no_spare: None, no_live: None
) -> None:
    """A turn that runs when the user signs out of Claude Code stops its CLI at its end.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        no_live: Clears the kept CLIs.
    """
    session = claude.PROVIDER.create()
    turn: Any = session.run_turn(_kept_config(tmp_path), "hi")
    assert await anext(turn) == TextDelta(text="turn 1")
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    events = [event async for event in turn]
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert not kept_clis.kept
    assert await _gone(_log(fake_cli, "pid")[0])


async def test_a_prewarm_that_races_a_sign_out_parks_no_spare(
    fake_cli: Path, tmp_path: Path, no_spare: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prewarm that began before a Claude Code sign-out starts no spare.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
        monkeypatch: Holds the prewarm in its ``claude`` lookup.
    """
    binary = claude.find_claude()
    gate = threading.Event()

    def held_find() -> str | None:
        """Wait for the sign-out, then find the fake ``claude``.

        Returns:
            The fake binary.
        """
        gate.wait(5)
        return binary

    monkeypatch.setattr(claude, "find_claude", held_find)
    prewarm = asyncio.create_task(claude.prewarm(_config(tmp_path, "text")))
    await asyncio.sleep(0.05)
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    gate.set()
    assert not await prewarm
    assert claude._spare is None
    assert not _stdin_if_logged(fake_cli)


async def test_a_background_task_keeps_its_cli_and_its_end_wakes_a_new_turn(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """The turn ends while its subagent runs; the CLI's own next turn calls ``on_wake`` and streams in a wake turn.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    pid = _log(fake_cli, "pid")[0]
    assert list(kept_clis.kept) == ["sess-1"]
    await asyncio.wait_for(woke.wait(), 5)
    assert kept_clis.woken("sess-1")
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", wake=True))
    await session.close()
    assert TextDelta(text="woke") in events
    assert TextDelta(text="sub") not in events
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert len([m for m in _log(fake_cli, "stdin") if m.get("type") == "user"]) == 1
    assert len(_log(fake_cli, "argv")) == 1
    assert kept_clis.kept["sess-1"].proc.pid == pid


async def _until(ready: Callable[[], bool]) -> None:
    """Wait for a condition for at most five seconds.

    Args:
        ready: The condition.
    """
    for _ in range(250):
        if ready():
            return
        await asyncio.sleep(0.02)
    pytest.fail("the condition never became true")


async def _update(monkeypatch: pytest.MonkeyPatch, during: Callable[[], Awaitable[None]] | None = None) -> str:
    """Update Claude Code with a fake updater that installs a new version.

    Args:
        monkeypatch: Replaces the updater.
        during: Runs while the updater works.

    Returns:
        The update's last status.
    """
    versions = iter(["1.0.0", "2.0.0"])

    async def run(*_args: Any) -> tuple[int, str]:
        """Run the updater.

        Args:
            *_args: Unused.

        Returns:
            Its exit code and output.
        """
        if during is not None:
            await during()
        return 0, ""

    plan = SimpleNamespace(argv=["update"], source="", source_key=None)
    with monkeypatch.context() as patch:
        patch.setattr(cli_update, "_jobs", {})
        patch.setattr(cli_update, "find_cli", lambda _name: "claude")
        patch.setattr(cli_update, "_plan", lambda *_args: plan)
        patch.setattr(cli_update, "_installed_version", lambda *_args: next(versions))
        patch.setattr(cli_update, "_cached_latest", lambda *_args: None)
        patch.setattr(cli_update, "_run_command", run)
        status = (await cli_update.start_update("claude-code"))["status"]
        await asyncio.gather(*cli_update._tasks)
        return status if status == "busy" else cli_update.read_update("claude-code")["status"]


async def test_an_update_waits_for_the_turn_that_the_cli_began(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The update is refused until a wake turn streamed the reply, then it works and stops the idle CLI.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_NO_CALL": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    await _until(lambda: kept_clis.woken("sess-1"))
    assert await _update(monkeypatch) == "busy"
    session = claude.PROVIDER.create()
    config = _kept_config(tmp_path, env=env, resume_id="sess-1", wake=True, on_wake=lambda: None)
    assert TextDelta(text="woke") in await _collect(session, config)
    await session.close()
    assert list(kept_clis.kept) == ["sess-1"]
    assert await _update(monkeypatch) == "updated"
    assert not kept_clis.kept
    assert await _gone(_log(fake_cli, "pid")[0])


async def test_an_update_waits_for_a_task_that_names_no_call(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The update is refused while the task runs. It works soon after the task's end, also when no turn follows it.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater and makes the wait for the CLI's own turn short.
    """
    monkeypatch.setattr(kept_clis, "REPLY_SECONDS", 0.2)
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open", "FAKE_NO_CALL": "1"}
    config = _kept_config(tmp_path, env=env, on_wake=lambda: None)
    session = claude.PROVIDER.create()
    await _collect(session, config)
    await session.close()
    assert await _update(monkeypatch) == "busy"
    entry = kept_clis.kept["sess-1"]
    assert entry.proc.stdin is not None
    stop = {"type": "control_request", "request_id": "stop", "request": {"subtype": "stop_task", "task_id": "bg1"}}
    entry.proc.stdin.write(json.dumps(stop).encode() + b"\n")
    await _until(lambda: not entry.open_tasks)
    await _until(lambda: not entry.works)
    assert await _update(monkeypatch) == "updated"
    _save_session(tmp_path)
    session = claude.PROVIDER.create()
    await _collect(session, replace(config, resume_id="sess-1"))
    await session.close()
    # The next message runs on the new version.
    assert len(_log(fake_cli, "argv")) == 2
    assert await _gone(entry.proc.pid)


@pytest.mark.parametrize("added_works", [True, False], ids=["added_works", "first_works"])
async def test_an_update_covers_the_kept_clis_of_every_account(
    added_works: bool, fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Work on one account blocks the update; then the update stops the other account's CLI and retires this one.

    Args:
        added_works: Whether the added account has the background work, or the first one.
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater and makes the wait for the CLI's own turn short.
    """
    monkeypatch.setattr(kept_clis, "REPLY_SECONDS", 0.2)
    _save_session(tmp_path)
    shutil.copytree(tmp_path / "cfg", tmp_path / "added")
    first = {"FAKE_SCENARIO": "multi"}
    added = {**first, "CLAUDE_CONFIG_DIR": str(tmp_path / "added")}
    idle_env, work_env = (first, added) if added_works else (added, first)
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=idle_env))
    await session.close()
    # The fake gives every chat the same session id.
    idle = kept_clis.kept["sess-2"] = kept_clis.kept.pop("sess-1")
    config = _kept_config(tmp_path, env={**work_env, "FAKE_TASK": "open"}, on_wake=lambda: None)
    session = claude.PROVIDER.create()
    await _collect(session, config)
    await session.close()
    work = kept_clis.kept["sess-1"]
    assert idle.account != work.account
    assert await _update(monkeypatch) == "busy"
    assert list(kept_clis.kept) == ["sess-2", "sess-1"]
    assert work.proc.stdin is not None
    stop = {"type": "control_request", "request_id": "stop", "request": {"subtype": "stop_task", "task_id": "bg1"}}
    work.proc.stdin.write(json.dumps(stop).encode() + b"\n")
    await _until(lambda: not work.works)

    async def owe() -> None:
        """Let the working CLI owe a reply again while the updater runs, as after the end of a second task."""
        work.reply_until = time.monotonic() + 30

    assert await _update(monkeypatch, owe) == "updated"
    assert await _gone(idle.proc.pid)
    assert list(kept_clis.kept) == ["sess-1"]
    work.reply_until = 0.0
    session = claude.PROVIDER.create()
    await _collect(session, replace(config, resume_id="sess-1"))
    await session.close()
    # The next message runs on the new version, on the same account.
    assert await _gone(work.proc.pid)
    assert len(_log(fake_cli, "argv")) == 3
    assert kept_clis.kept["sess-1"].account == work.account


async def test_an_update_does_not_wait_for_a_wake_turn_that_failed(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody reads that CLI before the next message, so it blocks no update, and that message still streams the reply.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater.
    """
    wakes: list[asyncio.Task[None]] = []
    release = asyncio.Event()

    async def fail() -> None:
        """End without the CLI."""
        await release.wait()

    def on_wake() -> asyncio.Task[None]:
        """Start the wake turn.

        Returns:
            Its task.
        """
        wakes.append(asyncio.create_task(fail()))
        return wakes[0]

    config = _kept_config(tmp_path, env={"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}, on_wake=on_wake)
    session = claude.PROVIDER.create()
    await _collect(session, config)
    await session.close()
    await _until(lambda: bool(wakes))
    assert await _update(monkeypatch) == "busy"
    release.set()
    await wakes[0]
    assert await _update(monkeypatch) == "updated"
    _save_session(tmp_path)
    session = claude.PROVIDER.create()
    events = await _collect(session, replace(config, resume_id="sess-1"))
    await session.close()
    assert TextDelta(text="woke") in events
    assert len(_log(fake_cli, "argv")) == 2


async def test_a_turn_that_the_cli_begins_during_an_update_is_not_lost(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's own turn begins so late after the task's end that an update runs; a wake turn still streams it.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater and ends the wait for the CLI's own turn at once.
    """
    monkeypatch.setattr(kept_clis, "REPLY_SECONDS", 0)
    begin = tmp_path / "begin"
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_NO_CALL": "1", "FAKE_WAKE_FILE": str(begin)}
    session = claude.PROVIDER.create()
    # The fake answers nothing before its own turn, so the turn does not wait for the context report.
    monkeypatch.setattr(claude, "_context_silenced", lambda _binary: True)
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    await _until(lambda: not kept_clis.kept["sess-1"].open_tasks)

    async def during() -> None:
        """Let the CLI begin its turn."""
        begin.touch()
        await _until(lambda: kept_clis.woken("sess-1"))

    assert await _update(monkeypatch, during) == "updated"
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", wake=True))
    await session.close()
    assert TextDelta(text="woke") in events
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_task_that_ends_after_the_result_still_wakes_a_turn(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message turn reads the task's end and stops before the CLI's own turn; no update runs until its reply came.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Replaces the updater.
    """
    begin = tmp_path / "begin"
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake", "FAKE_WAKE_FILE": str(begin)}
    wakes: list[int] = []
    config = _kept_config(tmp_path, env=env, on_wake=lambda: wakes.append(1))
    session = claude.PROVIDER.create()
    events = await _collect(session, config)
    await session.close()
    # The turn itself read the end, so the kept CLI does not send it again.
    assert BackgroundEnded(call_id="toolu_bg", outcome="completed", report="sub") in events
    assert not wakes
    assert await _update(monkeypatch) == "busy"
    begin.touch()
    await _until(lambda: bool(wakes))
    assert await _update(monkeypatch) == "busy"
    session = claude.PROVIDER.create()
    events = await _collect(session, replace(config, resume_id="sess-1", wake=True))
    await session.close()
    assert TextDelta(text="woke") in events
    assert await _update(monkeypatch) == "updated"
    assert wakes == [1]
    assert not kept_clis.kept


@pytest.mark.parametrize(
    ("order", "due"),
    [
        (["call", "end", "result"], False),
        (["call", "result", "end"], True),
        (["end"], True),
        (["call", "result", "end", "init"], False),
    ],
)
async def test_a_background_tasks_end_in_a_turn_can_still_bring_a_reply(order: list[str], due: bool) -> None:
    """Only a background task's end does: a foreground call gives its end to the turn with its result.

    Args:
        order: The CLI's messages.
        due: Whether the CLI can still begin a turn about the end.
    """
    task = {"type": "system", "session_id": "sess-1", "task_id": "bg1"}
    call = {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "ls"}}
    records = {
        "call": {"type": "assistant", "message": {"content": [call]}},
        "result": {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c1"}]}},
        "end": {**task, "subtype": "task_notification", "status": "completed"},
        "init": {"type": "system", "subtype": "init"},
    }
    session = claude.ClaudeCodeSession()
    await session._handle({**task, "subtype": "task_started", "tool_use_id": "c1"})
    for name in order:
        await session._handle(records[name])
    assert session._reply_due is due


@pytest.mark.parametrize("behind", ["turn", "task end"])
async def test_a_wake_turn_keeps_the_lines_that_it_read_ahead(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch, behind: str
) -> None:
    """A late wake turn reads the CLI's own turn and what follows it at once, and loses none of it.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Turns the context report off, as for a CLI that does not answer it, and replaces the updater.
        behind: What follows the turn.
    """
    wakes: list[int] = []
    monkeypatch.setattr(claude, "_context_silenced", lambda _binary: True)
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open"}
    config = _kept_config(tmp_path, env=env, resume_id="sess-1", on_wake=lambda: wakes.append(1))
    session = claude.PROVIDER.create()
    await _collect(session, replace(config, resume_id=None))
    await session.close()
    entry = claude._live("sess-1")
    assert entry is not None
    watcher, entry.watcher, entry.woke = entry.watcher, None, True
    assert watcher is not None
    watcher.cancel()

    def text(value: str) -> dict[str, Any]:
        """Build a text line.

        Args:
            value: The text.

        Returns:
            The record.
        """
        content = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": value}}
        return {"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None, "event": content}

    begin = {"type": "system", "subtype": "init", "session_id": "sess-1"}
    end = {"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": "sess-1"}
    task_end = {"type": "system", "subtype": "task_notification", "session_id": "sess-1", "task_id": "bg1"}
    ahead = {
        "turn": [begin, text("two"), end],
        "task end": [{"type": "prompt_suggestion", "suggestion": "Next"}, {**task_end, "status": "completed"}],
    }
    lines = [begin, text("one"), end, *ahead[behind]]
    entry.buffer.extend(json.dumps(line).encode() + b"\n" for line in lines)
    session = claude.PROVIDER.create()
    assert TextDelta(text="one") in await asyncio.wait_for(_collect(session, replace(config, wake=True)), 10)
    await session.close()
    if behind == "task end":
        kept = kept_clis.kept["sess-1"]
        await _until(lambda: not kept.open_tasks)
        assert await _update(monkeypatch) == "busy"
        # The fake answers this line as the CLI's own turn about the task's end.
        assert kept.proc.stdin is not None
        kept.proc.stdin.write(
            json.dumps({"type": "user", "message": {"role": "user", "content": "x"}}).encode() + b"\n"
        )
    await _until(lambda: bool(wakes))
    session = claude.PROVIDER.create()
    own = TextDelta(text="two" if behind == "turn" else "turn 2")
    assert own in await asyncio.wait_for(_collect(session, replace(config, wake=True)), 10)
    await session.close()
    assert wakes == [1]


async def test_a_deleted_chat_ends_its_kept_cli(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """The CLI stops with its open background task, and the delete can come from another thread.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    proc = kept_clis.kept["sess-1"].proc
    await asyncio.to_thread(kept_clis.end_session, "another")
    assert proc.returncode is None
    await asyncio.to_thread(kept_clis.end_session, "sess-1")
    await asyncio.wait_for(proc.wait(), 5)
    assert not kept_clis.kept
    assert kept_clis.open_background_calls() == set()


@pytest.mark.parametrize("how", ["exit", "expire", "cap", "sign-out", "delete", "no work"])
async def test_a_kept_cli_that_ends_with_background_work_tells_its_chat(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Each end between turns calls ``on_background_end`` once the work reads as gone; a deleted chat has nobody to tell.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Sets the cap.
        how: What ends the CLI.
    """
    lost: list[tuple[bool, list[BackgroundEnded]]] = []
    # An open task that never ends in the test's time.
    env = {"FAKE_SCENARIO": "multi"} if how == "no work" else {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open"}
    session = claude.PROVIDER.create()
    config = _kept_config(
        tmp_path,
        env=env,
        on_wake=lambda: None,
        on_background_end=lambda ends: lost.append((entry in kept_clis.kept.values(), ends)),
    )
    await _collect(session, config)
    await session.close()
    entry = kept_clis.kept["sess-1"]
    if how == "exit":
        os.killpg(entry.proc.pid, signal.SIGKILL)
    elif how in ("expire", "no work"):
        kept_clis.lose("sess-1", entry, kept_clis.LOST_TIME_LIMIT)
    elif how == "cap":
        # The fake names every session sess-1; the first chat moves aside under another id.
        kept_clis.kept["other"] = kept_clis.kept.pop("sess-1")
        monkeypatch.setattr(kept_clis, "LIMIT", 1)
        # The cap ends an idle CLI first, so the newer chat has open work too.
        newer = claude.PROVIDER.create()
        await _collect(newer, _kept_config(tmp_path, env=env, on_wake=lambda: None))
        await newer.close()
    elif how == "sign-out":
        await kept_clis.stop_provider(claude.PROVIDER_ID)
    else:
        kept_clis.end_session("sess-1")
    await asyncio.wait_for(entry.proc.wait(), 5)
    await asyncio.sleep(0.1)
    reasons = {"exit": "cli_closed", "expire": "time_limit", "cap": "too_many", "sign-out": "signed_out"}
    ends = [BackgroundEnded(call_id="toolu_bg", outcome="lost", reason=reasons.get(how))]
    assert lost == ([] if how in ("delete", "no work") else [(False, ends)])


@pytest.mark.parametrize(
    ("session_id", "paused"), [("sess-1", ""), ("another", ""), ("sess-1", "patch"), ("sess-1", "twice")]
)
async def test_a_user_stops_one_task_of_a_kept_cli(
    fake_cli: Path, tmp_path: Path, no_live: None, session_id: str, paused: str
) -> None:
    """A stop between turns ends one task and keeps the CLI; the chat hears of the end (B-3).

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        session_id: The session that the stop names; another chat's session stops nothing.
        paused: How a subagent that waits for its own agents ends (BG-a-7).
    """
    ends: list[BackgroundEnded] = []
    session = claude.PROVIDER.create()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "open", "FAKE_PAUSED": paused}
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None, on_background_end=ends.extend))
    await session.close()
    own = session_id == "sess-1"
    assert await kept_clis.stop_background_call("sess-1", "nobody") is None
    assert await kept_clis.stop_background_call(session_id, "toolu_bg") == ("cancelled" if own else None)
    assert ends == ([BackgroundEnded(call_id="toolu_bg", outcome="cancelled")] if own else [])
    assert kept_clis.kept["sess-1"].open_tasks == (set() if own else {"bg1"})
    assert kept_clis.kept["sess-1"].proc.returncode is None
    if paused:
        await asyncio.sleep(0.1)
        assert len(ends) == 1
        session = claude.PROVIDER.create()
        later = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1"))
        await session.close()
        assert [event.outcome for event in later if isinstance(event, BackgroundEnded)] == ["cancelled"]


def test_a_killed_update_of_a_task_that_does_not_wait_ends_nothing() -> None:
    """Only a paused subagent ends with a ``killed`` update; any other task gets its notification (BG-a-7)."""
    started = {"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": "c1"}
    killed = {"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"status": "killed"}}
    tasks: set[str] = set()
    paused: set[str] = set()
    assert [claude._note_task(json.dumps(line).encode(), tasks, paused, {}) for line in (started, killed)] == [None] * 2
    assert tasks == {"t1"}


@pytest.mark.parametrize(
    ("status", "summary", "outcome", "code"),
    [
        ("completed", 'Background command "npm test" completed (exit code 0)', "completed", 0),
        ("failed", 'Background command "npm test" failed with exit code 3', "failed", 3),
        ("stopped", 'Background command "npm run dev" was stopped', "cancelled", None),
    ],
)
def test_a_shells_end_carries_its_exit_code_and_last_output(
    tmp_path: Path, status: str, summary: str, outcome: str, code: int | None
) -> None:
    """A task notification gives the exit code and the end of the output file, inside the CLI's folder only.

    Args:
        tmp_path: The folder that holds the CLI's output files.
        status: The notification's status.
        summary: The CLI's sentence.
        outcome: The expected outcome.
        code: The expected exit code.
    """
    root = tmp_path / "root"
    root.mkdir()
    (root / "b1.output").write_text("last line\n", encoding="utf-8")
    (tmp_path / "secret").write_text("secret", encoding="utf-8")
    record = {"task_id": "b1", "status": status, "summary": summary, "output_file": str(root / "b1.output")}
    end = claude._task_end(record, "c1", root)
    assert (end.call_id, end.outcome, end.exit_code, end.output.strip()) == ("c1", outcome, code, "last line")
    outside = claude._task_end({**record, "output_file": str(root / ".." / "secret")}, "c1", root)
    assert outside.output == ""


@pytest.mark.parametrize("changed", [False, True])
async def test_a_user_turn_that_meets_the_clis_own_turn_loses_no_reply(
    fake_cli: Path, tmp_path: Path, no_live: None, changed: bool
) -> None:
    """The CLI ends the turn it began by itself, and only then gets the user's message.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        changed: Whether the user's turn has other settings, so it needs a new CLI for its own message.
    """
    _save_session(tmp_path)
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}
    session = claude.PROVIDER.create()
    first = await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    later = {"FAKE_SCENARIO": "multi", "FAKE_OTHER": "1"} if changed else env
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=later, resume_id="sess-1", on_wake=woke.set))
    await session.close()
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert texts == ["woke", "\n\n", "turn 1" if changed else "turn 2"]
    assert [event for event in first + events if isinstance(event, BackgroundEnded)] == [
        BackgroundEnded(call_id="toolu_bg", outcome="completed", report="sub")
    ]
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn", joined=True)
    assert len(_log(fake_cli, "argv")) == (2 if changed else 1)
    assert kept_clis.open_background_calls() == set()


async def test_a_session_to_leave_gives_its_own_reply_first(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """The CLI's own reply streams, then the CLI stops with no message sent and the turn asks for a new session.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    woke = asyncio.Event()
    config = partial(_kept_config, tmp_path, env={"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}, on_wake=woke.set)
    session = claude.PROVIDER.create()
    await _collect(session, config(code_mode=True))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    session = claude.PROVIDER.create()
    events = await _collect(session, config(resume_id="sess-1", leave_session=True))
    await session.close()
    assert next(event.text for event in events if isinstance(event, TextDelta)) == "woke"
    assert events[-1].resume_failed
    assert len(_log(fake_cli, "argv")) == 1
    assert kept_clis.kept == {}


_REPORT = {"summary": "The report.", "summary_is_report": True}


@pytest.mark.parametrize(
    ("ends", "report"),
    [
        pytest.param([{"summary": 'Agent "x" finished'}], "sub", id="last-text"),
        pytest.param([_REPORT], "The report.", id="summary"),
        pytest.param([{**_REPORT, "summary": "Background command report"}], "Background command report", id="as-shell"),
        pytest.param([{**_REPORT, "summary": "x" * 50_000}], "x" * 40_000, id="bounded"),
        pytest.param([{"handback": "send", "handback_report": {"text": "Handed."}}], "Handed.", id="handback"),
        pytest.param([{"handback": "withheld", "summary": "A note"}], "", id="withheld"),
        pytest.param([{**_REPORT, "status": "failed"}], "", id="failed"),
        pytest.param([{"waiting_on_agents": True, "summary": "Not yet"}, _REPORT], "The report.", id="waits-first"),
    ],
)
@pytest.mark.parametrize("task", ["wake", "late"])
async def test_a_background_subagents_report_comes_with_its_end(
    fake_cli: Path,
    tmp_path: Path,
    no_live: None,
    task: str,
    ends: list[dict[str, Any]],
    report: str,
) -> None:
    """The report comes once, wherever the end is read; a pause of the subagent is not its end.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        task: Whether the subagent ends as the turn ends or once the CLI is kept.
        ends: The fields of each ``task_notification``.
        report: The report to expect.
    """
    _save_session(tmp_path)
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": task, "FAKE_BG_ENDS": json.dumps(ends)}
    config = partial(_kept_config, tmp_path, env=env, on_wake=lambda: None)
    session = claude.PROVIDER.create()
    events = await _collect(session, config())
    await session.close()
    await asyncio.sleep(1)
    session = claude.PROVIDER.create()
    events += await _collect(session, config(resume_id="sess-1"))
    await session.close()
    found = [event for event in events if isinstance(event, BackgroundEnded)]
    assert [event.report for event in found] == [report]


async def test_a_user_turn_that_cannot_take_the_woken_cli_still_reports_the_clis_own_turn(
    fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI wrote its own turn to the session, so a new CLI that resumes it has that prompt too.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Makes the kept CLI too slow to take.
    """
    _save_session(tmp_path)
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    monkeypatch.setattr(claude, "_LIVE_REUSE_SECONDS", 0)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", on_wake=woke.set))
    await session.close()
    assert len(_log(fake_cli, "argv")) == 2
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn", joined=True)


async def test_a_task_that_ends_in_a_kept_cli_reaches_the_next_turn(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """The end of a background task that comes between two turns streams in the next turn.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "late"}
    session = claude.PROVIDER.create()
    first = await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    assert not [event for event in first if isinstance(event, BackgroundEnded)]
    assert kept_clis.open_background_calls() == {"toolu_bg"}
    await asyncio.sleep(0.6)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", on_wake=lambda: None))
    await session.close()
    assert BackgroundEnded(call_id="toolu_bg", outcome="failed") in events
    assert TextDelta(text="turn 2") in events
    assert kept_clis.open_background_calls() == set()


@pytest.mark.parametrize("on", [True, False])
async def test_the_suggestion_setting_waits_for_background_work(
    fake_cli: Path, tmp_path: Path, no_live: None, on: bool
) -> None:
    """A changed setting does not stop a kept CLI with background work, and starts a new CLI when that work ended.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        on: Whether the setting was on when the CLI started.
    """
    _save_session(tmp_path)
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "1"}

    async def turn(suggest: bool, **changes: Any) -> list[ProviderEvent]:
        """Run one turn of the chat.

        Args:
            suggest: The setting.
            **changes: Other fields of the config.

        Returns:
            The events.
        """
        session = claude.PROVIDER.create()
        config = _kept_config(tmp_path, env=env, on_wake=lambda: None, prompt_suggestions=suggest, **changes)
        events = await _collect(session, config)
        await session.close()
        return events

    await turn(on)
    events = await turn(not on, resume_id="sess-1")
    # The fake suggests with and without the flag, so only the setting of this turn can hide it.
    hidden = BackgroundEnded | PromptSuggestions if on else BackgroundEnded
    assert not [event for event in events if isinstance(event, hidden)]
    assert len(_log(fake_cli, "argv")) == 1
    kept_clis.kept["sess-1"].open_tasks.clear()
    await turn(not on, resume_id="sess-1")
    assert len(_log(fake_cli, "argv")) == 2


async def test_background_work_that_stops_with_its_cli_ends_as_lost(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A turn with other settings stops the kept CLI, and the chat hears that its background work ended.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    session = claude.PROVIDER.create()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "1"}
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=lambda: None))
    await session.close()
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", on_wake=lambda: None))
    await session.close()
    assert events[0] == BackgroundEnded(call_id="toolu_bg", outcome="lost", reason="settings_changed")
    assert TextDelta(text="turn 1") in events
    assert kept_clis.open_background_calls() == set()


@pytest.mark.parametrize("late", ["line", "ask"])
async def test_an_earlier_turns_subagent_adds_only_its_ask_to_a_later_turn(
    fake_cli: Path, tmp_path: Path, no_live: None, late: str
) -> None:
    """A background subagent's own work has no row in a later turn, but its permission request gets a card there.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        late: What the subagent sends: only its line, or a permission request first.
    """
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "1", "FAKE_BG_LATE": late}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, mode=ChatMode.FULL_ACCESS, on_wake=lambda: None))
    await session.close()
    session = claude.PROVIDER.create()
    config = _kept_config(tmp_path, env=env, resume_id="sess-1", mode=ChatMode.FULL_ACCESS, on_wake=lambda: None)
    events = await _collect(session, config, _answer(session, ApprovalDecision.ACCEPT))
    await session.close()
    assert len(_log(fake_cli, "argv")) == 1
    assert TextDelta(text="turn 2") in events
    asked = ["perm-late"] if late == "ask" else []
    assert [e.request_id for e in events if isinstance(e, ApprovalRequested)] == asked
    assert len([e for e in events if isinstance(e, ToolStarted)]) == len(asked)
    assert not [e for e in events if isinstance(e, TextDelta) and e.parent_call_id]


async def test_a_late_status_line_wakes_no_turn_and_keeps_the_cli(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A line that begins no turn neither calls ``on_wake`` nor drops the kept CLI.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_LATE_STATUS": "1"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.sleep(1)
    assert not woke.is_set()
    assert not kept_clis.woken("sess-1")
    assert list(kept_clis.kept) == ["sess-1"]
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, env=env, resume_id="sess-1", on_wake=woke.set))
    await session.close()
    assert TextDelta(text="turn 2") in events
    assert len(_log(fake_cli, "argv")) == 1


async def test_a_wake_turn_uses_the_woken_cli_after_a_setting_changed(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A setting that changed since the turn does not lose the reply the kept CLI began.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    woke = asyncio.Event()
    env = {"FAKE_SCENARIO": "multi", "FAKE_TASK": "wake"}
    session = claude.PROVIDER.create()
    await _collect(session, _kept_config(tmp_path, env=env, on_wake=woke.set))
    await session.close()
    await asyncio.wait_for(woke.wait(), 5)
    session = claude.PROVIDER.create()
    changed = _kept_config(tmp_path, env={**env, "FAKE_OTHER": "1"}, resume_id="sess-1", wake=True)
    events = await _collect(session, changed)
    await session.close()
    assert TextDelta(text="woke") in events
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    assert len(_log(fake_cli, "argv")) == 1


@pytest.mark.parametrize(
    ("tool", "tool_input", "title"),
    [
        ("TodoWrite", {"todos": [{"content": "a"}]}, ""),
        ("TaskCreate", {"subject": "Fix it", "description": "A long text"}, "Fix it"),
        ("Bash", {"command": "ls -la", "description": "List files"}, "List files"),
        ("Bash", {"command": "ls -la"}, "ls -la"),
        ("Read", {"file_path": "/a/b.py"}, "/a/b.py"),
        ("Custom", {"count": 3}, ""),
        ("Custom", None, ""),
    ],
)
def test_a_row_title_is_the_short_detail_only(tool: str, tool_input: Any, title: str) -> None:
    """A row title holds no tool name and no raw JSON.

    Args:
        tool: The tool's name.
        tool_input: The tool's input.
        title: The expected title.
    """
    assert claude._row_title(tool, tool_input) == title


async def test_a_wake_turn_with_no_woken_cli_fails_without_a_start(
    fake_cli: Path, tmp_path: Path, no_live: None
) -> None:
    """A wake turn whose CLI did not begin a turn starts nothing and says the resume failed.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", wake=True))
    await session.close()
    assert events[-1].stop_reason == "error"
    assert events[-1].resume_failed
    assert not await asyncio.to_thread(fake_cli.exists)


_CODE_MODE_SETTINGS = {
    "showThinkingSummaries": True,
    "env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"},
}


async def test_the_code_mode_switch_goes_only_to_the_settings_of_the_started_cli(
    fake_cli: Path, tmp_path: Path
) -> None:
    """The switch changes one argument, and off starts the CLI with the arguments of today.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    for code_mode in (False, True):
        session = claude.PROVIDER.create()
        await _collect(session, _config(tmp_path, "text", code_mode=code_mode))
        await session.close()
    off, on = _log(fake_cli, "argv")
    place = off.index("--settings") + 1
    assert json.loads(off[place]) == {"showThinkingSummaries": True}
    assert json.loads(on[place]) == _CODE_MODE_SETTINGS
    assert claude.claude_settings(_config(tmp_path, "text")) == {"showThinkingSummaries": True}


async def test_a_changed_code_mode_switch_replaces_the_kept_cli(fake_cli: Path, tmp_path: Path, no_live: None) -> None:
    """The next message after a switch change resumes the session in a new CLI with the new value.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
    """
    _save_session(tmp_path)
    pid = await _first_turn(tmp_path)
    session = claude.PROVIDER.create()
    events = await _collect(session, _kept_config(tmp_path, resume_id="sess-1", code_mode=True))
    await session.close()
    assert events[-1] == TurnCompleted(resume_id="sess-1", stop_reason="end_turn")
    first, second = _log(fake_cli, "argv")
    assert json.loads(first[first.index("--settings") + 1]) == {"showThinkingSummaries": True}
    assert json.loads(second[second.index("--settings") + 1]) == _CODE_MODE_SETTINGS
    assert second[second.index("--resume") + 1] == "sess-1"
    assert await _gone(pid)


async def test_a_spare_with_the_other_code_mode_stays_parked(fake_cli: Path, tmp_path: Path, no_spare: None) -> None:
    """A turn never takes a prewarmed CLI that has the other switch value.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_spare: Clears the parked spare.
    """
    assert await claude.prewarm(_config(tmp_path, "text"))
    spare = claude._spare
    assert spare is not None
    session = claude.PROVIDER.create()
    await _collect(session, _config(tmp_path, "text", code_mode=True))
    await session.close()
    assert claude._spare is spare
    await claude._drop_spare(spare)
    claude._spare = None


@pytest.mark.parametrize(
    ("scenario", "end", "error", "notices"),
    [
        ("hook_block", "error", "UserPromptSubmit operation blocked by hook: no secrets", []),
        ("hook_late", "end_turn", None, ["UserPromptSubmit operation blocked by hook:\nno secrets"]),
    ],
)
async def test_a_blocked_prompt_is_not_an_empty_success(
    fake_cli: Path, tmp_path: Path, scenario: str, end: str, error: str | None, notices: list[str]
) -> None:
    """The CLI calls a turn good whose prompt a hook blocked, so the hook's reason ends it; an answered turn stays good.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        scenario: Whether the turn already had an answer.
        end: How the turn ends.
        error: The turn's error.
        notices: The notices beside it.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, scenario))
    await session.close()
    [done] = [event for event in events if isinstance(event, TurnCompleted)]
    assert (done.stop_reason, done.error) == (end, error)
    assert [event.message for event in events if isinstance(event, Notice)] == notices


@pytest.mark.parametrize("code_mode", [False, True])
@pytest.mark.parametrize(
    ("scenario", "resume_id"),
    [("refuse", "old-sess"), ("refuse_usage", "old-sess"), ("paid_error", "old-sess"), ("refuse", None)],
)
async def test_an_error_of_a_started_cli_is_not_a_failed_resume(
    fake_cli: Path, tmp_path: Path, scenario: str, resume_id: str | None, code_mode: bool
) -> None:
    """A CLI that got the prompt may have run a part of it, so the turn never runs again.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        scenario: How the turn fails.
        resume_id: The session to resume, if any.
        code_mode: The switch.
    """
    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, scenario, resume_id=resume_id, code_mode=code_mode))
    await session.close()
    [done] = [event for event in events if isinstance(event, TurnCompleted)]
    assert (done.stop_reason, done.resume_failed) == ("error", False)
    assert done.error


async def test_a_session_to_leave_starts_no_cli(fake_cli: Path, tmp_path: Path) -> None:
    """The adapter reports the failed resume before a CLI starts, so nothing can run twice.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    _save_transcript(tmp_path, claude.project_folder_name(tmp_path))
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "text", resume_id="old-sess", leave_session=True))
    await session.close()
    assert events[-1].resume_failed
    assert not _stdin_if_logged(fake_cli)


@pytest.mark.parametrize("interaction_mode", ["default", "plan"])
def test_auto_mode_never_turns_code_mode_on(tmp_path: Path, interaction_mode: str) -> None:
    """Auto mode reviews a script and not its calls, so an Auto chat keeps the settings of today.

    Args:
        tmp_path: The test's temporary folder.
        interaction_mode: Build or plan.
    """
    for mode in ChatMode:
        settings = claude.claude_settings(
            _config(tmp_path, "text", code_mode=True, mode=mode, interaction_mode=interaction_mode)
        )
        # A plan turn is Supervised, so it asks for each call. ``cli_turn`` sends no code mode for an Auto chat's one.
        off = mode is ChatMode.AUTO and interaction_mode == "default"
        assert settings == ({"showThinkingSummaries": True} if off else _CODE_MODE_SETTINGS)


def _answer(session: claude.ClaudeCodeSession, decision: ApprovalDecision) -> Any:
    """Build an approval handler that gives each request the same answer.

    Args:
        session: The session to answer.
        decision: The answer.

    Returns:
        A handler for ``_collect``.
    """

    async def answer(event: ApprovalRequested) -> None:
        """Answer one request.

        Args:
            event: The request.
        """
        await session.respond(event.request_id, decision)

    return answer


@pytest.mark.parametrize("code_mode", [False, True])
async def test_allow_for_the_chat_never_puts_a_code_mode_session_in_auto_mode(
    fake_cli: Path, tmp_path: Path, code_mode: bool
) -> None:
    """A suggestion that changes the CLI to auto mode is not sent back while code mode is on.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        code_mode: The switch.
    """
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "nested_auto", code_mode=code_mode)
    await _collect(session, config, _answer(session, ApprovalDecision.ACCEPT_FOR_SESSION))
    await session.close()
    [answer] = _log(fake_cli, "answer")
    modes = [item.get("mode") for item in answer["updatedPermissions"] if item["type"] == "setMode"]
    assert modes == ([] if code_mode else ["auto"])


async def test_an_approval_with_only_a_switch_to_auto_mode_counts_once_in_code_mode(
    fake_cli: Path, tmp_path: Path
) -> None:
    """With no suggestion left, the card offers no session answer, and such an answer allows this call only.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    config = _config(tmp_path, "nested_only_auto", code_mode=True)
    events = await _collect(session, config, _answer(session, ApprovalDecision.ACCEPT_FOR_SESSION))
    await session.close()
    assert [event.session_scope for event in events if isinstance(event, ApprovalRequested)] == [False]
    [answer] = _log(fake_cli, "answer")
    assert answer["behavior"] == "allow"
    assert answer["decisionClassification"] == "user_temporary"
    assert "updatedPermissions" not in answer


@pytest.mark.parametrize(("decision", "is_error"), [(ApprovalDecision.ACCEPT, False), (ApprovalDecision.DECLINE, True)])
async def test_a_nested_approval_row_sits_under_its_script_and_ends_before_the_reply(
    fake_cli: Path, tmp_path: Path, decision: ApprovalDecision, is_error: bool
) -> None:
    """The CLI writes no line for the call, so the answer or the script's end closes its row, once.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        decision: The user's answer.
        is_error: Whether the row must end as failed.
    """
    session = claude.PROVIDER.create()
    events = await _collect(session, _config(tmp_path, "nested", code_mode=True), _answer(session, decision))
    await session.close()
    [row] = [event for event in events if isinstance(event, ToolStarted) and event.call_id == "repl_1"]
    assert row.parent_call_id == "toolu_script"
    ends = [event for event in events if isinstance(event, ToolFinished)]
    assert [(end.call_id, end.is_error) for end in ends] == [("repl_1", is_error), ("toolu_script", False)]
    last_text = max(index for index, event in enumerate(events) if isinstance(event, TextDelta))
    assert events.index(ends[-1]) < last_text


async def test_a_denied_nested_row_ends_while_the_script_still_runs(fake_cli: Path, tmp_path: Path) -> None:
    """The deny closes the row at once, although the CLI writes nothing more.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    seen: list[Any] = []

    async def run() -> None:
        """Deny the call, and stop reading when its row ends."""
        async for event in session.run_turn(_config(tmp_path, "nested_silent", code_mode=True), "go"):
            seen.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.DECLINE)
            if isinstance(event, ToolFinished):
                return

    await asyncio.wait_for(run(), 10)
    await session.close()
    assert (seen[-1].call_id, seen[-1].is_error) == ("repl_1", True)


async def test_stop_ends_an_open_nested_row(fake_cli: Path, tmp_path: Path) -> None:
    """A Stop with an allowed call open closes its row as failed before the turn ends.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "nested_stop", code_mode=True), _answer(session, ApprovalDecision.CANCEL)
    )
    await session.close()
    assert events[-1].stop_reason == "interrupted"
    ends = [event for event in events if isinstance(event, ToolFinished)]
    assert {end.call_id for end in ends} == {"repl_1", "repl_2"}
    assert all(end.is_error for end in ends)


async def test_a_nested_row_has_no_parent_when_two_scripts_run(fake_cli: Path, tmp_path: Path) -> None:
    """With two open scripts the row stays at the top level and ends with the last one.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
    """
    session = claude.PROVIDER.create()
    events = await _collect(
        session, _config(tmp_path, "nested_two", code_mode=True), _answer(session, ApprovalDecision.ACCEPT)
    )
    await session.close()
    [row] = [event for event in events if isinstance(event, ToolStarted) and event.call_id == "repl_1"]
    assert row.parent_call_id is None
    ends = [event.call_id for event in events if isinstance(event, ToolFinished)]
    assert ends == ["toolu_script", "repl_1", "toolu_script_2"]


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    ("scenario", "rows", "updates"),
    [
        (
            "nested",
            [("toolu_script", None), ("repl_1", None), ("toolu_script", "ok", False), ("repl_1", "late", False)],
            [],
        ),
        (
            "nested_two",
            [
                ("toolu_script", None),
                ("toolu_script_2", None),
                ("repl_1", None),
                ("toolu_script", "ok", False),
                ("toolu_script_2", "ok", False),
                ("repl_1", "late", False),
            ],
            [],
        ),
        (
            "nested_auto",
            [("repl_1", None)],
            [
                [
                    {"type": "setMode", "mode": "auto", "destination": "session"},
                    {
                        "type": "addRules",
                        "rules": [{"toolName": "Bash"}],
                        "behavior": "allow",
                        "destination": "session",
                    },
                ]
            ],
        ),
        ("nested_only_auto", [("repl_1", None)], [[{"type": "setMode", "mode": "auto", "destination": "session"}]]),
    ],
)
async def test_with_the_switch_off_a_claude_chat_is_the_same_as_before_the_switch(
    fake_cli: Path, tmp_path: Path, own: bool, scenario: str, rows: list[Any], updates: list[Any]
) -> None:
    """The expected values are those of the adapter before Skynet had the switch.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        own: Whether the user turned code mode on in Claude Code's own environment.
        scenario: The fake CLI's scenario.
        rows: The expected starts and ends of rows.
        updates: The permission changes that go back to the CLI.
    """
    env = {"FAKE_SCENARIO": scenario, **({"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"} if own else {})}
    session = claude.PROVIDER.create()
    config = _config(tmp_path, scenario, env=env)
    events = await _collect(session, config, _answer(session, ApprovalDecision.ACCEPT_FOR_SESSION))
    await session.close()
    [argv] = _log(fake_cli, "argv")
    argv[argv.index("--mcp-config") + 1] = "mcp.json"
    assert argv == [
        "-p",
        *("--output-format", "stream-json", "--verbose", "--input-format", "stream-json"),
        *("--thinking=adaptive", "--thinking-display", "summarized"),
        *("--settings", '{"showThinkingSummaries": true}', "--model", "claude-opus-5-5"),
        *("--permission-prompt-tool=stdio", "--allowedTools", "mcp__skynet__*", "--mcp-config", "mcp.json"),
        *("--permission-mode", "default", "--include-partial-messages", "--prompt-suggestions", "true"),
    ]
    [child] = _log(fake_cli, "env")
    assert {name: value for name, value in child.items() if "CODE_MODE" in name} == (
        {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"} if own else {}
    )
    # The shell and Python of the fake add these by themselves.
    added = {"_", "PWD", "SHLVL", "OLDPWD", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert set(child) - set(env) - added == {"PATH", "FAKE_LOG", "CLAUDE_CONFIG_DIR", *claude.FILE_CHECKPOINTS}
    assert child["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"] == "true"
    assert [
        (event.call_id, event.parent_call_id)
        if isinstance(event, ToolStarted)
        else (event.call_id, event.output, event.is_error)
        for event in events
        if isinstance(event, (ToolStarted, ToolFinished))
    ] == rows
    assert [event.session_scope for event in events if isinstance(event, ApprovalRequested)] == [True]
    assert [answer.get("updatedPermissions") for answer in _log(fake_cli, "answer")] == updates


# A fake CLI that writes exactly the lines that the test puts into its own feed file.
_FED_CLI = """
import json, os, sys, threading, time
lock = threading.Lock()
def log(kind, value):
    with open(os.environ["FAKE_LOG"], "a") as handle:
        handle.write(json.dumps({"kind": kind, "value": value}) + "\\n")
def out(line):
    with lock:
        sys.stdout.write(line + "\\n")
        sys.stdout.flush()
def tail():
    feed, seen = f"{os.environ['FAKE_LOG']}.{os.getpid()}", 0
    while True:
        lines = open(feed).read().split("\\n")[:-1] if os.path.exists(feed) else []
        for line in lines[seen:]:
            out(line)
        seen = len(lines)
        time.sleep(0.01)
threading.Thread(target=tail, daemon=True).start()
log("argv", sys.argv[1:])
log("pid", os.getpid())
for line in sys.stdin:
    message = json.loads(line)
    log("stdin", message)
    if message.get("type") == "control_request":
        answer = {"subtype": "success", "request_id": message["request_id"], "response": {}}
        out(json.dumps({"type": "control_response", "response": answer}))
"""
_INIT = {"type": "system", "subtype": "init", "session_id": "sess-1"}
_RESULT = {"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": "sess-1"}
_FAILED = {**_RESULT, "is_error": True, "result": "It failed."}
_SAID_NOTHING = {"type": "assistant", "session_id": "sess-1", "message": {"role": "assistant", "content": []}}
_SUGGESTION = {"type": "prompt_suggestion", "suggestion": "Next"}
_REPLY_LOST = "Claude Code may not have replied to a background task that ended."


def _said(text: str) -> dict[str, Any]:
    """Build a text line of the main thread.

    Args:
        text: The text.

    Returns:
        The record.
    """
    delta = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}
    return {"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None, "event": delta}


def _task_line(subtype: str, task: str = "a") -> dict[str, Any]:
    """Build a background task's start or end.

    Args:
        subtype: The message's subtype.
        task: The task id; its call is ``tu_<task>``.

    Returns:
        The record.
    """
    record = {"type": "system", "subtype": subtype, "task_id": task, "tool_use_id": f"tu_{task}"}
    return {**record, "status": "completed", "session_id": "sess-1"}


class _Fed:
    """A chat whose CLI writes what the test feeds it."""

    def __init__(self, folder: Path, log: Path) -> None:
        """Install the fake CLI.

        Args:
            folder: The working folder.
            log: The log file that the fake writes.
        """
        (folder / "fake_claude.py").write_text(_FED_CLI)
        _save_session(folder)
        self.log = log
        self.wakes: list[int] = []
        self.ends: list[BackgroundEnded | Notice] = []
        self.config = _kept_config(
            folder, env={}, on_wake=lambda: self.wakes.append(1), on_background_end=self.ends.extend
        )

    def pids(self) -> list[int]:
        """Return the ids of the started CLIs.

        Returns:
            The process ids, oldest first.
        """
        return _log(self.log, "pid") if self.log.exists() else []

    def feed(self, *records: dict[str, Any], cli: int = -1) -> None:
        """Let a CLI write lines.

        Args:
            *records: The lines.
            cli: The CLI's place in the order of the starts; the newest one when it is left out.
        """
        with Path(f"{self.log}.{self.pids()[cli]}").open("a") as handle:
            handle.write("".join(json.dumps(record) + "\n" for record in records))

    def prompts(self) -> int:
        """Count the prompts that the CLIs got.

        Returns:
            The count.
        """
        return sum(m.get("type") == "user" for m in _log(self.log, "stdin")) if self.log.exists() else 0

    async def turn(self, *records: dict[str, Any], **changes: Any) -> list[Any]:
        """Run a turn whose CLI writes the lines once it has the prompt.

        Args:
            *records: The lines.
            **changes: Fields of the config to override.

        Returns:
            The turn's events.
        """
        before = self.prompts()
        session = claude.PROVIDER.create()
        turn = asyncio.create_task(_collect(session, replace(self.config, **changes)))
        if not changes.get("wake"):
            await _until(lambda: self.prompts() > before)
        self.feed(*records)
        events = await asyncio.wait_for(turn, 10)
        await session.close()
        return events

    async def reach(self, state: str) -> claude._Live:
        """Bring the chat's kept CLI into a state of the table above ``kept_clis.KeptCli``.

        Args:
            state: The state. ``used`` is an owed one whose end came inside the turn, and ``late`` an idle one
                whose limit passed.

        Returns:
            The kept CLI.
        """
        inside = [_task_line("task_notification"), _said("used")] if state == "used" else []
        task = [] if state == "idle" else [_task_line("task_started"), *inside]
        await self.turn(_INIT, *task, _said("first"), _RESULT, _SUGGESTION)
        entry = kept_clis.kept["sess-1"]
        assert isinstance(entry, claude._Live)
        if state in ("owed", "begun", "late"):
            self.feed(_task_line("task_notification"))
            await _until(lambda: bool(self.ends))
        if state == "begun":
            self.feed(_INIT)
            await _until(lambda: bool(self.wakes))
        if state == "late":
            entry.reply_until = 0.0
        return entry


@pytest.fixture
def fed(fake_cli: Path, tmp_path: Path, no_live: None, monkeypatch: pytest.MonkeyPatch) -> _Fed:
    """Build a chat on the fed fake CLI.

    Args:
        fake_cli: The log file that the fake ``claude`` writes.
        tmp_path: The test's temporary folder.
        no_live: Clears the kept CLIs.
        monkeypatch: Turns the context report off, so a turn ends with its suggestion.

    Returns:
        The chat.
    """
    monkeypatch.setattr(claude, "_context_silenced", lambda _binary: True)
    return _Fed(tmp_path, fake_cli)


@pytest.mark.parametrize(
    ("state", "limit", "update"),
    [
        ("open", kept_clis.TASK_SECONDS, "busy"),
        ("owed", kept_clis.IDLE_SECONDS, "busy"),
        ("used", kept_clis.IDLE_SECONDS, "busy"),
        ("begun", kept_clis.TASK_SECONDS, "busy"),
        ("late", kept_clis.IDLE_SECONDS, "updated"),
        ("idle", kept_clis.IDLE_SECONDS, "updated"),
    ],
)
async def test_the_state_of_a_kept_cli_sets_its_time_limit_and_the_update(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, state: str, limit: float, update: str
) -> None:
    """Only a CLI with an open task or a begun turn stays two hours, and an update stops only an idle one.

    Args:
        fed: The chat.
        monkeypatch: Replaces the updater.
        state: The kept CLI's state.
        limit: Its time limit in seconds.
        update: The update's status.
    """
    entry = await fed.reach(state)
    assert entry.timer is not None
    assert entry.timer.when() - entry.loop.time() == pytest.approx(limit, abs=30)
    assert await _update(monkeypatch) == update
    assert list(kept_clis.kept) == (["sess-1"] if update == "busy" else [])
    if update == "updated":
        assert await _gone(entry.proc.pid)


async def test_a_prompt_that_a_hook_blocks_does_not_end_an_open_task(fed: _Fed) -> None:
    """The turn reports the hook's reason, and the CLI with the open background task stays.

    Args:
        fed: The chat.
    """
    entry = await fed.reach("open")
    blocked = {
        "type": "system",
        "subtype": "informational",
        "level": "warning",
        "session_id": "sess-1",
        "content": "UserPromptSubmit operation blocked by hook:\nno secrets\n\nOriginal prompt: hi",
    }
    events = await fed.turn(_INIT, blocked, _RESULT, _SUGGESTION, resume_id="sess-1")
    [final] = [event for event in events if isinstance(event, TurnCompleted)]
    assert final.error is not None
    assert "no secrets" in final.error
    assert kept_clis.kept["sess-1"].proc.pid == entry.proc.pid


async def test_an_end_that_the_turn_used_blocks_an_update_only_for_the_short_limit(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI does not show that it used the end, so the update waits for the limit and then stops the CLI.

    Args:
        fed: The chat.
        monkeypatch: Replaces the updater and makes the limit short.
    """
    monkeypatch.setattr(kept_clis, "REPLY_SECONDS", 0.3)
    entry = await fed.reach("used")
    await _until(lambda: not entry.works)
    assert await _update(monkeypatch) == "updated"
    assert not kept_clis.kept
    assert await _gone(entry.proc.pid)


async def test_a_reply_after_the_limit_still_wakes_a_turn(fed: _Fed) -> None:
    """The limit ends the wait and not the reading, and the begun turn gets the long time limit again.

    Args:
        fed: The chat.
    """
    entry = await fed.reach("late")
    fed.feed(_INIT, _said("own"), _RESULT, _SUGGESTION)
    await _until(lambda: bool(fed.wakes))
    assert entry.limit == kept_clis.TASK_SECONDS
    assert TextDelta(text="own") in await fed.turn(resume_id="sess-1", wake=True)


async def test_a_turn_that_the_cli_begins_with_no_known_task_wakes_a_turn(fed: _Fed) -> None:
    """The message turn reads the first line of the CLI's own turn, and a wake turn streams it.

    Args:
        fed: The chat.
    """
    await fed.turn(_INIT, _said("first"), _RESULT, _INIT, _said("own"), _RESULT, _SUGGESTION)
    await _until(lambda: bool(fed.wakes))
    assert TextDelta(text="own") in await fed.turn(resume_id="sess-1", wake=True)
    assert fed.wakes == [1]


async def test_the_cap_stops_an_idle_cli_before_one_that_owes_a_reply(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older CLI has no open task, and its reply still saves it.

    Args:
        fed: The chat.
        monkeypatch: Sets the cap.
    """
    monkeypatch.setattr(kept_clis, "LIMIT", 2)
    kept_clis.kept["owed"] = await fed.reach("owed")
    del kept_clis.kept["sess-1"]
    for name in ("idle", "newest"):
        await fed.turn(_INIT, _said("first"), _RESULT, _SUGGESTION)
        kept_clis.kept[name] = kept_clis.kept.pop("sess-1")
        if name == "idle":
            assert list(kept_clis.kept) == ["owed", "idle"]
    # The third CLI was over the cap when its turn ended.
    assert list(kept_clis.kept) == ["owed", "newest"]


async def test_a_sign_out_in_the_clis_own_turn_says_nothing_about_the_message_after_it(fed: _Fed) -> None:
    """The kept CLI's own turn meets the sign-out, and the message then fails for another reason.

    Args:
        fed: The chat.
    """
    await fed.reach("begun")
    session = claude.PROVIDER.create()
    turn = asyncio.create_task(_collect(session, replace(fed.config, resume_id="sess-1")))
    fed.feed({**_SAID_NOTHING, "error": "authentication_failed"}, _FAILED)
    await _until(lambda: fed.prompts() == 2)
    fed.feed(_INIT, _FAILED)
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert events[-1] == TurnCompleted("sess-1", "error", "It failed.")


async def test_a_wake_turn_that_fails_with_no_message_is_no_sign_out(fed: _Fed) -> None:
    """A wake turn sends no prompt, so it starts with nothing known about the sign-in.

    Args:
        fed: The chat.
    """
    await fed.reach("begun")
    events = await fed.turn(_FAILED, resume_id="sess-1", wake=True)
    assert events[-1] == TurnCompleted("sess-1", "error", "It failed.")


@pytest.mark.parametrize("state", ["owed", "used", "begun"])
async def test_a_message_with_other_settings_streams_the_due_reply_first(fed: _Fed, state: str) -> None:
    """The old CLI gives its own turn, stops, and a new CLI answers the message; nothing else starts.

    Args:
        fed: The chat.
        state: The kept CLI's state when the message comes.
    """
    entry = await fed.reach(state)
    session = claude.PROVIDER.create()
    config = replace(fed.config, resume_id="sess-1", mode=ChatMode.FULL_ACCESS)
    turn = asyncio.create_task(_collect(session, config))
    await _until(lambda: kept_clis.kept.get("sess-1") is not entry)
    fed.feed(*([] if state == "begun" else [_INIT]), _said("own"), _RESULT)
    await _until(lambda: fed.prompts() == 2)
    fed.feed(_INIT, _said("answer"), _RESULT, _SUGGESTION)
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert texts == ["own", "\n\n", "answer"]
    assert not [event for event in events if isinstance(event, Notice)]
    assert events[-1].joined
    assert len(fed.pids()) == 2
    assert await _gone(entry.proc.pid)


@pytest.mark.parametrize(
    ("state", "reply", "calls"),
    [("open", False, ["tu_a"]), ("owed", True, []), ("used", True, []), ("late", False, []), ("idle", False, [])],
)
async def test_a_message_with_other_settings_says_what_it_lost(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, state: str, reply: bool, calls: list[str]
) -> None:
    """A due reply that does not begin in time ends with a notice, and an open task as a lost call.

    Args:
        fed: The chat.
        monkeypatch: Makes the wait for the reply short.
        state: The kept CLI's state when the message comes.
        reply: Whether the turn tells that a reply may be lost.
        calls: The calls that end as lost.
    """
    monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 0.3)
    entry = await fed.reach(state)
    events = await fed.turn(_INIT, _said("answer"), _RESULT, _SUGGESTION, resume_id="sess-1", mode=ChatMode.FULL_ACCESS)
    message = f"The settings changed. {_REPLY_LOST}"
    assert [e.message for e in events if isinstance(e, Notice)] == ([message] if reply else [])
    lost = [BackgroundEnded(call_id=call, outcome="lost", reason="settings_changed") for call in calls]
    assert [e for e in events if isinstance(e, BackgroundEnded)] == lost
    assert TextDelta(text="answer") in events
    assert not fed.wakes
    assert await _gone(entry.proc.pid)


async def test_a_task_that_ends_while_a_message_waits_for_the_reply_keeps_its_real_end(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second task ends in the wait, so the turn tells its outcome and not that it was lost.

    Args:
        fed: The chat.
        monkeypatch: Sets the wait for the reply.
    """
    monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 1)
    started = [_task_line("task_started"), _task_line("task_started", "b")]
    await fed.turn(_INIT, *started, _said("first"), _RESULT, _SUGGESTION)
    entry = kept_clis.kept["sess-1"]
    fed.feed(_task_line("task_notification"))
    await _until(lambda: bool(fed.ends))
    session = claude.PROVIDER.create()
    config = replace(fed.config, resume_id="sess-1", mode=ChatMode.FULL_ACCESS)
    turn = asyncio.create_task(_collect(session, config))
    await _until(lambda: kept_clis.kept.get("sess-1") is not entry)
    fed.feed(_task_line("task_notification", "b"))
    await _until(lambda: fed.prompts() == 2)
    fed.feed(_INIT, _said("answer"), _RESULT, _SUGGESTION)
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert [(e.call_id, e.outcome) for e in events if isinstance(e, BackgroundEnded)] == [("tu_b", "completed")]
    assert len([e for e in events if isinstance(e, Notice)]) == 1


async def test_a_stop_ends_the_wait_for_the_reply(fed: _Fed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user does not wait for the CLI's own turn after Stop, and the message is not sent.

    Args:
        fed: The chat.
        monkeypatch: Makes the wait for the reply long.
    """
    monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 60)
    entry = await fed.reach("owed")
    session = claude.PROVIDER.create()
    config = replace(fed.config, resume_id="sess-1", mode=ChatMode.FULL_ACCESS)
    turn = asyncio.create_task(_collect(session, config))
    await _until(lambda: kept_clis.kept.get("sess-1") is not entry and session._proc is entry.proc)
    await session.interrupt()
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert events[-1].stop_reason == "interrupted"
    assert fed.prompts() == 1


@pytest.mark.parametrize(("state", "reply"), [("open", False), ("owed", True), ("begun", True), ("idle", False)])
async def test_a_rewind_stops_the_kept_cli_and_says_what_it_lost(fed: _Fed, state: str, reply: bool) -> None:
    """The reply belongs to the part of the chat that the user left, so the turn does not wait for it.

    Args:
        fed: The chat.
        state: The kept CLI's state when the edited message comes.
        reply: Whether the turn tells that a reply may be lost.
    """
    entry = await fed.reach(state)
    events = await fed.turn(_INIT, _said("answer"), _RESULT, _SUGGESTION, resume_id="sess-1", rollback_turns=1)
    message = f"The chat went back. {_REPLY_LOST}"
    assert [e.message for e in events if isinstance(e, Notice)] == ([message] if reply else [])
    lost = [BackgroundEnded(call_id="tu_a", outcome="lost", reason="chat_rewound")] if state == "open" else []
    assert [e for e in events if isinstance(e, BackgroundEnded)] == lost
    assert TextDelta(text="answer") in events
    assert await _gone(entry.proc.pid)


@pytest.mark.parametrize("state", ["open", "owed", "begun", "idle"])
async def test_a_fork_leaves_the_source_chats_cli_alone(fed: _Fed, state: str) -> None:
    """The fork runs on its own CLI, and the source chat still gets the reply of its CLI.

    Args:
        fed: The chat.
        state: The source chat's CLI state when the fork starts.
    """
    entry = await fed.reach(state)
    lines = [{**line, "session_id": "sess-2"} for line in (_INIT, _said("fork"), _RESULT)]
    events = await fed.turn(*lines, _SUGGESTION, resume_id="sess-1", fork=True)
    assert [e for e in events if isinstance(e, Notice | BackgroundEnded)] == []
    assert events[-1].resume_id == "sess-2"
    assert kept_clis.kept["sess-1"] is entry
    assert list(kept_clis.kept) == ["sess-1", "sess-2"]
    if state == "idle":
        return
    own = [_task_line("task_notification")] if state == "open" else []
    own += [] if state == "begun" else [_INIT]
    fed.feed(*own, _said("own"), _RESULT, _SUGGESTION, cli=0)
    await _until(lambda: bool(fed.wakes))
    session = claude.PROVIDER.create()
    events = await asyncio.wait_for(_collect(session, replace(fed.config, resume_id="sess-1", wake=True)), 10)
    await session.close()
    assert TextDelta(text="own") in events


@pytest.mark.parametrize("state", ["open", "owed", "begun", "idle"])
async def test_a_deleted_chat_stops_its_cli_in_each_state(fed: _Fed, state: str) -> None:
    """Nobody hears of the end, because the chat is gone.

    Args:
        fed: The chat.
        state: The kept CLI's state at the delete.
    """
    entry = await fed.reach(state)
    ends = list(fed.ends)
    kept_clis.end_session("sess-1")
    assert not kept_clis.kept
    assert await _gone(entry.proc.pid)
    assert fed.ends == ends


_TWO_TASKS = (_task_line("task_started"), _task_line("task_started", "b"))


def _lost(events: list[Any]) -> list[tuple[str, str | None]]:
    """Return the lost calls among a turn's events.

    Args:
        events: The events.

    Returns:
        Each lost call with its reason.
    """
    return [(e.call_id, e.reason) for e in events if isinstance(e, BackgroundEnded) and e.outcome == "lost"]


async def test_a_cancel_in_the_clis_own_turn_ends_the_other_open_tasks(fed: _Fed) -> None:
    """The message joins the CLI's own turn, and Cancel on its approval stops the CLI with task b.

    Args:
        fed: The chat.
    """
    await fed.turn(_INIT, *_TWO_TASKS, _said("first"), _RESULT, _SUGGESTION)
    fed.feed(_task_line("task_notification"), _INIT)
    await _until(lambda: bool(fed.wakes))
    tool = {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "tu_x"}
    fed.feed({"type": "control_request", "request_id": "r1", "request": tool})
    session = claude.PROVIDER.create()
    events: list[Any] = []

    async def run() -> None:
        """Cancel the approval that the turn asks for."""
        async for event in session.run_turn(replace(fed.config, resume_id="sess-1"), "next"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                await session.respond(event.request_id, ApprovalDecision.CANCEL)
                fed.feed({**_RESULT, "subtype": "error_during_execution", "is_error": True})

    await asyncio.wait_for(run(), 10)
    await session.close()
    assert _lost(events) == [("tu_b", "turn_ended")]
    assert events[-1].stop_reason == "interrupted"
    assert await _gone(fed.pids()[0])


async def test_a_stop_during_the_setup_ends_the_open_tasks(fed: _Fed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn took the kept CLI and stops before its prompt, so the CLI's open task is lost.

    Args:
        fed: The chat.
        monkeypatch: Stops the turn once it has the CLI.
    """
    await fed.reach("open")
    session = claude.PROVIDER.create()
    reuse = session._reuse

    async def stopped(entry: claude._Live, config: SessionConfig) -> bool:
        """Take the CLI, then stop the turn.

        Args:
            entry: The kept CLI.
            config: The turn's config.

        Returns:
            Whether the turn has the CLI.
        """
        taken = await reuse(entry, config)
        await session.interrupt()
        return taken

    monkeypatch.setattr(session, "_reuse", stopped)
    events = await asyncio.wait_for(_collect(session, replace(fed.config, resume_id="sess-1")), 10)
    await session.close()
    assert events[-1].stop_reason == "interrupted"
    assert _lost(events) == [("tu_a", "turn_ended")]


async def test_a_wake_turn_that_finds_its_cli_gone_ends_the_open_tasks(fed: _Fed) -> None:
    """The CLI ends after it began its own turn, so no watcher reads it and the wake turn tells of task b.

    Args:
        fed: The chat.
    """
    await fed.turn(_INIT, *_TWO_TASKS, _said("first"), _RESULT, _SUGGESTION)
    entry = kept_clis.kept["sess-1"]
    fed.feed(_task_line("task_notification"), _INIT)
    await _until(lambda: bool(fed.wakes))
    entry.proc.kill()
    await asyncio.wait_for(entry.proc.wait(), 10)
    session = claude.PROVIDER.create()
    events = await asyncio.wait_for(_collect(session, replace(fed.config, resume_id="sess-1", wake=True)), 10)
    await session.close()
    assert events[-1].resume_failed
    assert _lost(events) == [("tu_b", "cli_closed")]


@pytest.mark.parametrize("late", [False, True])
async def test_a_sign_out_during_a_turn_ends_its_open_tasks(fed: _Fed, late: bool) -> None:
    """The turn cannot keep its CLI, so its stream tells the end, and the chat's record does after the last event.

    Args:
        fed: The chat.
        late: Whether the sign-out comes after the turn's last event.
    """
    session = claude.PROVIDER.create()
    events: list[Any] = []

    async def run() -> None:
        """Sign out when the text comes, or after the last event."""
        async for event in session.run_turn(fed.config, "hi"):
            events.append(event)
            if isinstance(event, TextDelta) and not late:
                kept_clis.sign_outs[claude.PROVIDER_ID, ""] += 1
        if late:
            kept_clis.sign_outs[claude.PROVIDER_ID, ""] += 1

    turn = asyncio.create_task(run())
    await _until(lambda: fed.prompts() == 1)
    fed.feed(_INIT, _task_line("task_started"), _said("first"), _RESULT, _SUGGESTION)
    await asyncio.wait_for(turn, 10)
    await session.close()
    assert not kept_clis.kept
    told = [("tu_a", "cli_closed")]
    assert _lost(events) == ([] if late else told)
    assert _lost(fed.ends) == (told if late else [])


@pytest.mark.parametrize("signed_out", ["added", "first"])
async def test_a_sign_out_ends_the_open_tasks_of_its_own_account_only(
    fed: _Fed, tmp_path: Path, signed_out: str
) -> None:
    """The chat of the account gets the end of its task, and the task of the other account's chat stays open.

    Args:
        fed: The chat.
        tmp_path: The test's temporary folder.
        signed_out: The account that signs out.
    """
    folders = {"added": str(tmp_path / "added"), "first": ""}
    ends: dict[str, list[Any]] = {name: [] for name in folders}
    entries = {}
    for name, folder in folders.items():
        env = {"CLAUDE_CONFIG_DIR": folder} if folder else {}
        records = (_INIT, _task_line("task_started", name), _said("first"), _RESULT, _SUGGESTION)
        await fed.turn(*records, env=env, on_background_end=ends[name].extend)
        # The fake gives every chat the same session id.
        entries[name] = kept_clis.kept[name] = kept_clis.kept.pop("sess-1")
    [other] = set(folders) - {signed_out}
    await kept_clis.stop_provider(claude.PROVIDER_ID, folders[signed_out])
    await _until(lambda: bool(ends[signed_out]))
    assert _lost(ends[signed_out]) == [(f"tu_{signed_out}", "signed_out")]
    assert await _gone(entries[signed_out].proc.pid)
    assert ends[other] == []
    assert kept_clis.open_background_calls() == {f"tu_{other}"}


@pytest.mark.parametrize("reason", [claude.LOST_SETTINGS_CHANGED, None])
async def test_only_an_ended_session_with_a_reason_tells_its_chat(fed: _Fed, reason: str | None) -> None:
    """A chat that changes its account gets the end of its task; a deleted chat has nobody to tell.

    Args:
        fed: The chat.
        reason: Why the session ends, or ``None`` for a deleted chat.
    """
    entry = await fed.reach("open")
    await asyncio.to_thread(kept_clis.end_session, "sess-1", reason)
    assert await _gone(entry.proc.pid)
    assert _lost(fed.ends) == ([("tu_a", reason)] if reason else [])
    await _until(lambda: not kept_clis.open_background_calls())


@pytest.mark.parametrize(
    ("state", "calls", "notice"),
    [("open", ["tu_a"], False), ("owed", [], True), ("begun", [], True), ("late", [], False), ("idle", [], False)],
)
@pytest.mark.parametrize("way", ["sign_out", "session", "too_many", "time_limit"])
async def test_a_kept_cli_that_stops_between_turns_tells_what_it_lost(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, way: str, state: str, calls: list[str], notice: bool
) -> None:
    """The chat gets the end of an open task, and a notice about a reply that was due; an idle CLI lost nothing.

    Args:
        fed: The chat.
        monkeypatch: Allows no kept CLI.
        way: What stops the CLI.
        state: The kept CLI's state.
        calls: The calls that end as lost.
        notice: Whether the chat gets the notice.
    """
    entry = await fed.reach(state)
    fed.ends.clear()
    if way == "sign_out":
        reason, text = "signed_out", "The account was signed out."
        await kept_clis.stop_provider(claude.PROVIDER_ID)
    elif way == "session":
        reason, text = "settings_changed", "The settings changed."
        await asyncio.to_thread(kept_clis.end_session, "sess-1", reason)
    elif way == "time_limit":
        reason, text = "time_limit", "Claude Code reached its time limit."
        kept_clis.lose("sess-1", entry, reason)
    else:
        reason, text = "too_many", "Too many chats kept Claude Code open."
        kept_clis.lose("sess-1", entry, reason)
    assert await _gone(entry.proc.pid)
    await asyncio.sleep(0)
    assert _lost(fed.ends) == [(call, reason) for call in calls]
    assert [e.message for e in fed.ends if isinstance(e, Notice)] == ([f"{text} {_REPLY_LOST}"] if notice else [])


async def _three_kept(fed: _Fed) -> dict[str, kept_clis.KeptCli]:
    """Keep the CLIs of three chats.

    Args:
        fed: The chat that starts them.

    Returns:
        The kept CLIs by session id.
    """
    entries = {}
    for name in "abc":
        await fed.turn(_INIT, _said("first"), _RESULT, _SUGGESTION)
        # The fake gives every chat the same session id.
        entries[name] = kept_clis.kept[name] = kept_clis.kept.pop("sess-1")
    return entries


@pytest.mark.parametrize("stop", ["sign_out", "update", "exit"])
async def test_one_failing_stop_leaves_no_other_cli_up(fed: _Fed, monkeypatch: pytest.MonkeyPatch, stop: str) -> None:
    """The folder of one CLI cannot be removed, and the CLIs after it stop all the same.

    Args:
        fed: The chat.
        monkeypatch: Breaks the removal of one folder.
        stop: What stops the CLIs.
    """
    entries = await _three_kept(fed)
    folder = tempfile.TemporaryDirectory()
    remove = folder.cleanup

    def fail() -> None:
        """Fail as a folder in use does.

        Raises:
            OSError: Always.
        """
        raise OSError("in use")

    monkeypatch.setattr(folder, "cleanup", fail)
    entries["a"].tmpdir = folder
    if stop == "sign_out":
        await kept_clis.stop_provider(claude.PROVIDER_ID)
    elif stop == "update":
        await kept_clis.retire_provider(claude.PROVIDER_ID)
    else:
        kept_clis.kill_all()
    remove()
    for entry in entries.values():
        assert await _gone(entry.proc.pid)
    assert not kept_clis.kept


@pytest.mark.parametrize("stop", [kept_clis.stop_provider, kept_clis.retire_provider])
async def test_a_chat_that_leaves_during_a_stop_of_all_clis_keeps_none_up(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, stop: Any
) -> None:
    """Chat b ends its session in a thread while chat a's CLI stops, and chat c's CLI stops all the same.

    Args:
        fed: The chat.
        monkeypatch: Ends chat b's session at the first stop.
        stop: What stops the CLIs.
    """
    entries = await _three_kept(fed)
    kill = kept_clis.kill

    def leave(entry: kept_clis.KeptCli) -> None:
        """Stop a CLI, and end chat b's session with the first one.

        Args:
            entry: The CLI.
        """
        if entry is entries["a"]:
            thread = threading.Thread(target=kept_clis.end_session, args=("b", "settings_changed"))
            thread.start()
            thread.join()
        kill(entry)

    monkeypatch.setattr(kept_clis, "kill", leave)
    await stop(claude.PROVIDER_ID)
    for entry in entries.values():
        assert await _gone(entry.proc.pid)
    assert not kept_clis.kept


@pytest.mark.parametrize("begins", [True, False])
async def test_a_leaving_chat_waits_for_a_due_reply_to_begin(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, begins: bool
) -> None:
    """The CLI's own turn counts once it begins, and a reply that does not come ends the wait.

    Args:
        fed: The chat.
        monkeypatch: Makes the wait short for the reply that does not come.
        begins: Whether the reply comes.
    """
    if not begins:
        monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 0.3)
    entry = await fed.reach("owed")
    wake = asyncio.create_task(asyncio.sleep(60))
    entry.on_wake = lambda: wake
    waiting = asyncio.create_task(kept_clis.begins_own_turn("sess-1"))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    if begins:
        fed.feed(_INIT)
    assert await asyncio.wait_for(waiting, 5) is begins
    # The wake turn that failed to start takes nothing more, so the chat does not wait for it.
    wake.cancel()
    await asyncio.gather(wake, return_exceptions=True)
    assert not await kept_clis.begins_own_turn("sess-1")


@pytest.mark.parametrize("state", ["open", "idle", "late", "none"])
async def test_a_leaving_chat_does_not_wait_when_no_reply_is_due(fed: _Fed, state: str) -> None:
    """A CLI that owes nothing gives no wait.

    Args:
        fed: The chat.
        state: The kept CLI's state, or ``none`` for a chat with no kept CLI.
    """
    if state != "none":
        await fed.reach(state)
    assert not await asyncio.wait_for(kept_clis.begins_own_turn("sess-1"), 0.2)


async def test_a_sign_out_ends_the_wait_for_a_due_reply(fed: _Fed) -> None:
    """The stopped CLI begins no turn, so the chat goes on at once.

    Args:
        fed: The chat.
    """
    await fed.reach("owed")
    waiting = asyncio.create_task(kept_clis.begins_own_turn("sess-1"))
    await asyncio.sleep(0.05)
    await kept_clis.stop_provider(claude.PROVIDER_ID)
    assert await asyncio.wait_for(waiting, 2) is False


async def test_a_cli_that_another_one_replaces_ends_its_open_tasks(fed: _Fed) -> None:
    """A second CLI of the same session takes the place of the first one, whose task is lost.

    Args:
        fed: The chat.
    """
    entry = await fed.reach("open")
    await fed.turn(_INIT, _said("second"), _RESULT, _SUGGESTION)
    await _until(lambda: bool(fed.ends))
    assert _lost(fed.ends) == [("tu_a", "cli_closed")]
    assert await _gone(entry.proc.pid)


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("wake", [False, True])
async def test_the_clis_own_turn_follows_the_code_mode_of_that_cli(fed: _Fed, started: bool, wake: bool) -> None:
    """A changed switch does not change a CLI that still runs, so its approvals follow the value it started with.

    Args:
        fed: The chat.
        started: The switch when the CLI started; the turn that reads its approval has the other value.
        wake: Whether the CLI's own turn runs as a wake turn, or before the user's next prompt.
    """
    fed.config = replace(fed.config, code_mode=started)
    await fed.reach("begun")
    ask = {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "tu_b"}
    auto = {"type": "setMode", "mode": "auto", "destination": "session"}
    fed.feed(
        {"type": "control_request", "request_id": "ask", "request": {**ask, "permission_suggestions": [auto]}},
        _said("own"),
        _RESULT,
        _SUGGESTION,
    )
    session = claude.PROVIDER.create()
    config = replace(fed.config, code_mode=not started, resume_id="sess-1", wake=wake)
    scopes: list[bool] = []
    async for event in session.run_turn(config, "hi"):
        if isinstance(event, ApprovalRequested):
            scopes.append(event.session_scope)
            await session.respond(event.request_id, ApprovalDecision.ACCEPT_FOR_SESSION)
            await _until(lambda: any(m.get("type") == "control_response" for m in _log(fed.log, "stdin")))
            if not wake:
                break
    code_mode = session._code_mode
    await session.close()
    assert scopes == [not started]
    assert code_mode is started
    [answer] = [m["response"]["response"] for m in _log(fed.log, "stdin") if m.get("type") == "control_response"]
    assert ("updatedPermissions" in answer) is not started


async def test_a_new_cli_after_the_old_ones_own_turn_uses_the_new_code_mode(fed: _Fed) -> None:
    """The old CLI's value ends with it, so the next CLI follows the changed switch.

    Args:
        fed: The chat.
    """
    await fed.reach("begun")
    fed.feed(_said("own"), _RESULT, _SUGGESTION)
    session = claude.PROVIDER.create()
    turn = asyncio.create_task(_collect(session, replace(fed.config, code_mode=True, resume_id="sess-1")))
    await _until(lambda: len(fed.pids()) == 2)
    await _until(lambda: fed.prompts() == 2)
    assert session._code_mode
    fed.feed(_INIT, _said("new"), _RESULT, _SUGGESTION)
    await asyncio.wait_for(turn, 10)
    await session.close()


async def test_a_background_command_of_a_script_still_owes_a_reply_when_it_ends() -> None:
    """The row of such a call ended with its script, so its task's end comes after the result, as for other calls."""
    session = claude.PROVIDER.create()
    session._started_tools.add("tu_a")
    session._asked["tu_a"] = None
    await session._handle(_task_line("task_started"))
    session._end_asked(["tu_a"], "", is_error=False)
    await session._handle(_task_line("task_notification"))
    assert session._reply_due


def _task_call(call: str, tool: str, tool_input: dict[str, Any], text: str, detail: Any = None) -> list[dict[str, Any]]:
    """Build the lines of one call of a task tool.

    Args:
        call: The call's id.
        tool: The tool.
        tool_input: The call's input.
        text: The result's text; one that starts with ``Error`` is a failed call.
        detail: The CLI's ``tool_use_result``, if any.

    Returns:
        The call's line and its result's line.
    """
    use = {"type": "tool_use", "id": call, "name": tool, "input": tool_input}
    done = {"type": "tool_result", "tool_use_id": call, "content": text, "is_error": text.startswith("Error")}
    result = {"type": "user", "session_id": "sess-1", "message": {"role": "user", "content": [done]}}
    return [
        {"type": "assistant", "session_id": "sess-1", "message": {"role": "assistant", "content": [use]}},
        result if detail is None else {**result, "tool_use_result": detail},
    ]


async def test_the_task_tools_fill_the_to_do_list(fed: _Fed) -> None:
    """Each ``TaskCreate`` and ``TaskUpdate`` that worked sends the whole list, and other calls send none.

    Args:
        fed: The chat.
    """
    events = await fed.turn(
        _INIT,
        *_task_call(
            "c1",
            "TaskCreate",
            {"subject": "Read", "activeForm": "Reading"},
            "ok",
            {"task": {"id": "1", "subject": "Read"}},
        ),
        *_task_call("c2", "TaskCreate", {"subject": "Fix"}, "Task #2 created successfully: Fix"),
        *_task_call("c3", "TaskCreate", {"subject": "No"}, "Error: no"),
        *_task_call("u1", "TaskUpdate", {"taskId": "1", "status": "in_progress"}, "Updated task #1 status"),
        *_task_call("u2", "TaskUpdate", {"taskId": "2", "status": "completed"}, "", {"success": False, "taskId": "2"}),
        *_task_call("u3", "TaskUpdate", {"taskId": "9", "status": "completed"}, "Updated task #9 status"),
        *_task_call("u4", "TaskUpdate", {"taskId": "2", "status": "deleted"}, "", {"success": True, "taskId": "2"}),
        *_task_call("l1", "TaskList", {}, "#1 Read"),
        _RESULT,
        _SUGGESTION,
    )
    read, fix = PlanStep("Read", "pending", "Reading"), PlanStep("Fix", "pending")
    reading = PlanStep("Read", "in_progress", "Reading")
    assert [event.steps for event in events if isinstance(event, PlanUpdated)] == [
        (read,),
        (read, fix),
        (reading, fix),
        (reading,),
    ]


async def test_a_later_turn_updates_the_tasks_of_an_earlier_one(fed: _Fed, tmp_path: Path) -> None:
    """A turn that only updates a task still sends the whole list, which the CLI keeps in its folder.

    Args:
        fed: The chat.
        tmp_path: Holds the CLI's folder.
    """
    folder = tmp_path / "cfg/tasks/sess-1"
    folder.mkdir(parents=True)
    rows = {
        "10": {"id": "10", "subject": "Ship", "status": "pending"},
        "2": {"id": "2", "subject": "Fix", "status": "in_progress", "activeForm": "Fixing"},
        "3": {"id": "3", "subject": "Hidden", "status": "pending", "metadata": {"_internal": True}},
    }
    for name, row in rows.items():
        (folder / f"{name}.json").write_text(json.dumps(row))
    (folder / "4.json").write_text("{")
    call = _task_call("u1", "TaskUpdate", {"taskId": "2", "status": "completed"}, "Updated task #2 status")
    events = await fed.turn(_INIT, *call, _RESULT, _SUGGESTION)
    (plan,) = [event for event in events if isinstance(event, PlanUpdated)]
    assert plan.steps == (PlanStep("Fix", "completed", "Fixing"), PlanStep("Ship", "pending"))


def _root(kind: str, *blocks: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """Build a whole message of the main thread.

    Args:
        kind: ``assistant`` or ``user``.
        *blocks: The content blocks.
        **fields: Other fields of the record.

    Returns:
        The record.
    """
    message = {"role": kind, "id": "msg_1", "content": list(blocks)}
    return {"type": kind, "session_id": "sess-1", "parent_tool_use_id": None, "message": message, **fields}


def _requests(fed: _Fed, subtype: str) -> list[dict[str, Any]]:
    """List the control requests of one kind that the CLIs got.

    Args:
        fed: The chat.
        subtype: The kind.

    Returns:
        The requests, oldest first.
    """
    sent = [message.get("request") or {} for message in _log(fed.log, "stdin")]
    return [request for request in sent if request.get("subtype") == subtype]


def _notices(events: list[Any]) -> list[str]:
    """List the texts of a turn's notices.

    Args:
        events: The turn's events.

    Returns:
        The texts.
    """
    return [event.message for event in events if isinstance(event, Notice)]


async def test_a_refused_call_gives_one_notice_with_the_subagent_name(fed: _Fed) -> None:
    """A call that Claude Code refuses by itself is told once, also between turns, with its subagent's name.

    Args:
        fed: The chat.
    """
    denied = {
        "type": "system",
        "subtype": "permission_denied",
        "tool_name": "Bash",
        "agent_id": "a",
        "decision_reason": "Rule Bash(rm:*)",
    }
    started = {**_task_line("task_started"), "description": "Check the docs"}
    text = 'Claude Code blocked Bash in subagent "Check the docs": Rule Bash(rm:*)'
    events = await fed.turn(_INIT, started, denied, denied, _said("first"), _RESULT, _SUGGESTION)
    assert _notices(events) == [text]
    nested = {**_task_line("task_started", "b"), "description": "Read the code"}
    fed.feed(nested, {**denied, "agent_id": "b"}, {**denied, "agent_id": "b"})
    await _until(lambda: bool(fed.ends))
    assert _notices(fed.ends) == ['Claude Code blocked Bash in subagent "Read the code": Rule Bash(rm:*)']


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"terminal_reason": "prompt_too_long"}, claude_messages._CONTEXT_FULL),
        ({"is_error": True, "api_error_status": 529, "result": "x"}, claude_messages._OVERLOADED),
        ({"is_error": True, "result": "", "errors": ["[ede_diagnostic] x", "It broke."]}, "It broke."),
        ({"terminal_reason": "completed"}, None),
    ],
)
async def test_a_result_that_failed_says_why(fed: _Fed, fields: dict[str, Any], error: str | None) -> None:
    """A result that says success but did no work is an error, and the CLI's debug lines stay out of it.

    Args:
        fed: The chat.
        fields: The result's fields.
        error: The turn's error.
    """
    events = await fed.turn(_INIT, _said("a"), {**_RESULT, **fields}, _SUGGESTION)
    [done] = [event for event in events if isinstance(event, TurnCompleted)]
    assert done.error == error


async def test_a_standard_speed_reply_to_a_fast_turn_is_told_once(fed: _Fed) -> None:
    """A turn that asked for fast mode and got standard speed says why, once in a session.

    Args:
        fed: The chat.
    """
    claude._told.clear()
    usage = {"input_tokens": 1, "output_tokens": 1, "speed": "standard"}
    reply = _root("assistant", {"type": "text", "text": "a"})
    reply["message"]["usage"] = usage
    result = {**_RESULT, "fast_mode_state": "cooldown"}
    fast = TurnOptions(fast_mode=True)
    start = {"type": "message_start", "message": {"usage": usage}}
    stream = {"type": "stream_event", "session_id": "sess-1", "parent_tool_use_id": None, "event": start}
    first = await fed.turn(_INIT, stream, reply, result, _SUGGESTION, options=fast)
    second = await fed.turn(_INIT, stream, reply, result, _SUGGESTION, options=fast, resume_id="sess-1")
    assert _notices(first) == ["Fast mode is cooling down after a rate limit. Claude is answering at standard speed."]
    assert _notices(second) == []


async def test_a_goal_is_followed_until_it_is_met(fed: _Fed) -> None:
    """A set goal is active, stays so in the next turn, and is met when Claude ends that turn by itself.

    Args:
        fed: The chat.
    """
    said = _root("assistant", {"type": "text", "text": "Goal set: All tests pass"})
    said["message"]["model"] = "<synthetic>"
    first = await fed.turn(_INIT, said, _RESULT, _SUGGESTION)
    work = _root("assistant", {"type": "text", "text": "Done."})
    second = await fed.turn(_INIT, work, {**_RESULT, "terminal_reason": "completed"}, _SUGGESTION, resume_id="sess-1")
    goals = [[event for event in events if isinstance(event, GoalUpdated)] for events in (first, second)]
    assert goals == [
        [GoalUpdated(objective="All tests pass", status="active")],
        [GoalUpdated(objective="All tests pass", status="complete")],
    ]


async def test_a_silent_model_api_ends_the_turn(fed: _Fed, monkeypatch: pytest.MonkeyPatch) -> None:
    """A request that gets nothing ends the turn with an error; a running command does not count as silence.

    Args:
        fed: The chat.
        monkeypatch: Shortens the wait.
    """
    monkeypatch.setattr(claude, "_API_SILENCE_SECONDS", 0.3)
    requesting = {"type": "system", "subtype": "status", "status": "requesting"}
    events = await fed.turn(_INIT, requesting)
    assert isinstance(events[-1], TurnCompleted)
    assert (events[-1].error or "").startswith("Claude sent nothing for 10 minutes.")
    await _until(lambda: bool(_requests(fed, "interrupt")))
    call = _root("assistant", {"type": "tool_use", "id": "tu_1", "name": "Bash", "input": {"command": "sleep 1"}})
    session = claude.PROVIDER.create()
    before = fed.prompts()
    turn = asyncio.create_task(_collect(session, replace(fed.config, resume_id="sess-1")))
    await _until(lambda: fed.prompts() > before)
    fed.feed(_INIT, requesting, call)
    await asyncio.sleep(0.6)
    assert not turn.done()
    fed.feed(_RESULT, _SUGGESTION)
    events = await asyncio.wait_for(turn, 10)
    await session.close()
    assert events[-1].error is None


@pytest.mark.parametrize("in_background", [False, True])
async def test_a_steer_moves_the_running_command_to_the_background(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, in_background: bool
) -> None:
    """A message of the user moves the running command to the background once, unless it runs there already.

    Args:
        fed: The chat.
        monkeypatch: Shortens the wait.
        in_background: Whether the command started in the background.
    """
    monkeypatch.setattr(claude, "_MOVE_AFTER_SECONDS", 0.1)
    given = {"command": "sleep 100", "run_in_background": in_background}
    call = _root("assistant", {"type": "tool_use", "id": "tu_1", "name": "Bash", "input": given})
    session = claude.PROVIDER.create()
    turn = asyncio.create_task(_collect(session, fed.config))
    await _until(lambda: fed.prompts() == 1)
    fed.feed(_INIT, call)
    await _until(lambda: bool(session._running_calls))
    await asyncio.sleep(0.4)
    assert _requests(fed, "background_tasks") == []
    await session.steer("Also check the docs.")
    if in_background:
        await asyncio.sleep(0.5)
    else:
        await _until(lambda: bool(_requests(fed, "background_tasks")))
        await asyncio.sleep(0.5)
    moved = [{"subtype": "background_tasks", "tool_use_id": "tu_1"}]
    assert _requests(fed, "background_tasks") == ([] if in_background else moved)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await session.close()


async def test_a_kept_cli_changes_its_model_and_effort(fed: _Fed) -> None:
    """The next turn's model, effort and fast mode reach the kept CLI; the way back to a default starts cold.

    Args:
        fed: The chat.
    """
    await fed.turn(_INIT, _RESULT, _SUGGESTION, options=TurnOptions(effort="low"))
    turn = partial(fed.turn, _INIT, _RESULT, _SUGGESTION, resume_id="sess-1", model="claude-sonnet-5-5")
    await turn(options=TurnOptions(effort="high", fast_mode=True))
    await turn(options=TurnOptions(effort="high", fast_mode=True))
    assert len(fed.pids()) == 1
    assert _requests(fed, "set_model") == [{"subtype": "set_model", "model": "claude-sonnet-5-5"}]
    assert _requests(fed, "apply_flag_settings") == [
        {"subtype": "apply_flag_settings", "settings": {"effortLevel": "high", "fastMode": True}}
    ]
    await turn()
    assert len(fed.pids()) == 2


async def test_a_session_that_the_terminal_continued_starts_cold(fed: _Fed, tmp_path: Path) -> None:
    """A kept CLI does not answer without the messages that another process added to its session.

    Args:
        fed: The chat.
        tmp_path: The test's temporary folder.
    """
    reply = _root("assistant", {"type": "text", "text": "Hi"}, uuid="u-reply")
    await fed.turn(_INIT, reply, _RESULT, _SUGGESTION)
    path = tmp_path / "cfg" / "projects" / claude.project_folder_name(tmp_path) / "sess-1.jsonl"

    def add(row: dict[str, Any]) -> None:
        """Add a row to the transcript.

        Args:
            row: The row.
        """
        with path.open("a") as handle:
            handle.write(json.dumps(row) + "\n")

    add(reply)
    await fed.turn(_INIT, _RESULT, _SUGGESTION, resume_id="sess-1")
    assert len(fed.pids()) == 1
    add(_root("user", {"type": "text", "text": "From the terminal"}, uuid="u-other"))
    await fed.turn(_INIT, _RESULT, _SUGGESTION, resume_id="sess-1")
    assert len(fed.pids()) == 2


async def test_a_schedule_keeps_the_cli_and_its_loss_is_told(fed: _Fed) -> None:
    """A prompt that Claude scheduled keeps its CLI up as work does, and the chat hears when it is lost.

    Args:
        fed: The chat.
    """
    call = _root("assistant", {"type": "tool_use", "id": "tu_1", "name": "CronCreate", "input": {}})
    done = _root(
        "user",
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"},
        tool_use_result={"id": "c1", "recurring": True},
    )
    await fed.turn(_INIT, call, done, _RESULT, _SUGGESTION)
    entry = kept_clis.kept["sess-1"]
    assert entry.works
    await fed.turn(_INIT, _RESULT, _SUGGESTION, resume_id="sess-1")
    assert kept_clis.kept["sess-1"].works
    events = await fed.turn(_INIT, _RESULT, _SUGGESTION, resume_id="sess-1", system_prompt="Be brief.")
    assert any("scheduled for itself will not run" in text for text in _notices(events))
    assert not kept_clis.kept["sess-1"].works


async def test_a_scheduled_prompt_holds_the_cli_and_can_be_cancelled(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI stays until its scheduled prompt cannot come any more, and does not hold up an update.

    Args:
        fed: The chat.
        monkeypatch: Replaces the updater.
    """
    fires_at = time.time() + 5 * 3600
    call = _root(
        "assistant",
        {"type": "tool_use", "id": "tu_1", "name": "ScheduleWakeup", "input": {"prompt": "Look again", "reason": "r"}},
    )
    done = _root(
        "user",
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"},
        tool_use_result={"scheduledFor": fires_at * 1000},
    )
    await fed.turn(_INIT, call, done, _RESULT, _SUGGESTION)
    entry = kept_clis.kept["sess-1"]
    [prompt] = kept_clis.scheduled_prompts("sess-1")
    assert (prompt.id, prompt.prompt, prompt.recurring) == ("wakeup", "Look again", False)
    assert prompt.fires_at == pytest.approx(fires_at)
    assert entry.limit == pytest.approx(5 * 3600 + claude._SCHEDULE_LATE_SECONDS, abs=30)
    assert not kept_clis.works(claude.PROVIDER_ID)
    kept_clis.end_session("sess-1", "user")
    assert not kept_clis.scheduled_prompts("sess-1")
    assert await _gone(entry.proc.pid)


@pytest.mark.parametrize("serves", [True, False])
async def test_a_cli_whose_command_serves_a_port_stays_past_its_time_limit(
    fed: _Fed, monkeypatch: pytest.MonkeyPatch, serves: bool
) -> None:
    """A server that a command started holds the CLI, and without one the time limit ends it.

    Args:
        fed: The chat.
        monkeypatch: Replaces the look at the system's ports.
        serves: Whether a server listens.
    """
    monkeypatch.setattr(kept_clis, "_serves", lambda _pid: serves)
    entry = await fed.reach("open")
    assert entry.timer is not None
    first = entry.timer
    first.cancel()
    kept_clis._expire("sess-1", entry)
    if serves:
        await _until(lambda: entry.timer is not first)
        assert kept_clis.kept["sess-1"] is entry
        assert entry.limit == kept_clis.TASK_SECONDS
    else:
        assert await _gone(entry.proc.pid)
        assert not kept_clis.kept


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no process groups")
def test_only_a_listening_command_with_its_own_group_counts_as_a_server() -> None:
    """A command's server is found under the CLI, and a server in the CLI's own group is not."""
    serve = "import socket,time; s=socket.create_server(('127.0.0.1',0)); print('up',flush=True); time.sleep(60)"
    cli = (
        "import subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,'-c',sys.argv[1]],start_new_session=sys.argv[2]=='own'); time.sleep(60)"
    )
    for group, found in (("own", True), ("shared", False)):
        proc = subprocess.Popen(
            [sys.executable, "-c", cli, serve, group], stdout=subprocess.PIPE, start_new_session=True
        )
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline() == b"up\n"
            if group == "own" and not kept_clis.started_groups(proc.pid):
                pytest.skip("this sandbox refuses ps")
            assert kept_clis._serves(proc.pid) is found
        finally:
            for started in kept_clis.started_groups(proc.pid) | {proc.pid}:
                os.killpg(started, signal.SIGKILL)
            proc.communicate()


async def test_a_broken_mcp_server_is_told_once(fed: _Fed) -> None:
    """The first turn asks for the state of the MCP servers, and tells of one that does not work.

    Args:
        fed: The chat.
    """
    claude._told.clear()
    session = claude.PROVIDER.create()
    session._session_id, session._mcp_name = "sess-1", "skynet"
    servers = [
        {"name": "skynet", "status": "failed"},
        {"name": "docs", "status": "failed", "error": "refused"},
        {"name": "mail", "status": "needs-auth", "scope": "claudeai"},
        {"name": "slow", "status": "pending"},
    ]
    told = []
    for _ in range(2):
        session._mcp_request = "r1"
        answer = {"response": {"request_id": "r1", "response": {"mcpServers": servers}}}
        told.append(_notices(session._mcp_response(answer)))
        assert not session._mcp_checked
    assert told == [['MCP server "docs" did not connect: refused'], []]
    await fed.turn(_INIT, _RESULT, _SUGGESTION)
    await fed.turn(_INIT, _RESULT, _SUGGESTION, resume_id="sess-1")
    assert len(_requests(fed, "mcp_status")) == 1


def test_files_that_do_not_fit_stay_out_of_the_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files of one request stay under the API's size and page limits.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Lowers the limits.
    """
    files = []
    for name in ("a.pdf", "b.pdf"):
        writer = PdfWriter()
        for _ in range(2):
            writer.add_blank_page(100, 100)
        writer.write(tmp_path / name)
        files.append(Attachment(path=tmp_path / name, name=name, mime_type="application/pdf"))
    monkeypatch.setattr(claude, "_PDF_MAX_PAGES", 3)
    assert [block["type"] for block in claude.prompt_content("hi", tuple(files))] == ["document", "text"]
    monkeypatch.setattr(claude, "_FILES_MAX_BYTES", 100)
    assert [block["type"] for block in claude.prompt_content("hi", tuple(files))] == ["text"]


def test_thinking_can_be_off_only_on_a_model_that_works_without_it(tmp_path: Path) -> None:
    """Haiku 4.5 starts with no thinking, and a kept CLI that thinks does not serve the turn.

    Args:
        tmp_path: The chat's folder.
    """
    off = TurnOptions(model_options=(("thinking", False),))
    haiku = replace(_config(tmp_path, "text"), model="claude-haiku-4-5-20251001")
    opus = replace(haiku, model="claude-opus-5-6")
    argv = claude.claude_argv("claude", replace(haiku, options=off), None)
    assert "--thinking=adaptive" not in argv
    assert "--thinking-display" not in argv
    assert claude.claude_settings(replace(haiku, options=off))["alwaysThinkingEnabled"] is False
    for config in (haiku, opus, replace(opus, options=off)):
        assert "--thinking=adaptive" in claude.claude_argv("claude", config, None)
        assert "alwaysThinkingEnabled" not in claude.claude_settings(config)
    assert claude._live_key("claude", replace(haiku, options=off), {}) != claude._live_key("claude", haiku, {})
    assert claude._live_key("claude", replace(opus, options=off), {}) == claude._live_key("claude", haiku, {})
