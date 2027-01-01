"""Tests for the ``codex app-server`` chat provider, against a fake app-server that speaks Codex's wire format."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import stat
import sys
import textwrap
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from core.api.model_catalog import REASONING_EFFORTS
from core.config import settings
from core.local import cli_accounts, codex_turn_tiers
from core.local.chat_providers import codex, context_split, kept_clis
from core.local.chat_providers.base import (
    PROVIDER_CAPABILITIES,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    ContextCompacted,
    FileChange,
    GoalUpdated,
    InputOption,
    InputQuestion,
    McpEndpoint,
    Notice,
    PlanStep,
    PlanUpdated,
    ProposedPlan,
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
from core.local.cli_commands import CliHook
from core.local.tests import fake_wsl
from core.local.tests.test_cli_accounts import pause

# The fake replays the app-server's JSON lines as T3's generated schema and a live
# codex-cli 0.177.4 session show them: no "jsonrpc" field, integer ids.
_FAKE = textwrap.dedent(
    """
    import contextlib, io, json, os, subprocess, sys, threading, time

    log = open(os.environ["FAKE_CODEX_LOG"], "a")
    scenario = os.environ.get("FAKE_CODEX_SCENARIO", "text")
    log.write(json.dumps({"argv": sys.argv[1:], "token": os.environ.get("SKYNET_MCP_TOKEN"),
                          "secret": os.environ.get("OPENAI_API_KEY"), "names": sorted(os.environ)}) + "\\n")
    log.flush()
    T, U = "thr_1", "turn_1"
    # The thread goal outlives each process, as Codex keeps it with the thread.
    GOAL_FILE = os.environ["FAKE_CODEX_LOG"] + ".goal"
    GOAL = json.load(open(GOAL_FILE)) if os.path.exists(GOAL_FILE) else None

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

    def note(method, **params):
        send({"method": method, "params": {"threadId": T, "turnId": U, **params}, "emittedAtMs": 1})

    def done(status="completed", error=None, turn=None, thread=None):
        send({"method": "turn/completed", "params": {"threadId": thread or T,
              "turn": {"id": turn or U, "status": status, "items": [], "error": error}}})

    def ask(rpc_id, method, **params):
        send({"id": rpc_id, "method": method, "params": {"threadId": T, "turnId": U, "startedAtMs": 0, **params}})
        answer = read()
        while "method" in answer:
            handle(answer)
            answer = read()
        return answer

    def run_scenario():
        if scenario == "text":
            note("item/agentMessage/delta", itemId="m1", delta="Hel")
            note("item/agentMessage/delta", itemId="m1", delta="lo")
            note("item/reasoning/summaryTextDelta", itemId="r1", delta="think", summaryIndex=0)
            command = {"id": "c1", "type": "commandExecution", "command": "ls", "cwd": "/w",
                       "commandActions": [], "status": "inProgress"}
            note("item/started", item=command)
            note("item/completed", item={**command, "status": "completed", "aggregatedOutput": "a.txt", "exitCode": 0})
            tool = {"id": "t1", "type": "mcpToolCall", "server": "skynet", "tool": "list_runs",
                    "arguments": {"limit": 1}, "status": "inProgress"}
            note("item/started", item=tool)
            note("item/completed", item={**tool, "status": "completed",
                                         "result": {"content": [{"type": "text", "text": "no runs"}]}})
            note("item/started", item={"id": "m1", "type": "agentMessage", "text": ""})
            done()
        elif scenario == "goal_stop":
            note("thread/goal/updated", goal={"objective": "Ship", "status": "active"})
            note("item/agentMessage/delta", itemId="m1", delta="working")
        elif scenario == "goal_late":
            note("item/agentMessage/delta", itemId="m1", delta="working")
        elif scenario.startswith("held"):
            done()
        elif scenario.startswith("async_question"):
            message = {"id": "m1", "type": "agentMessage", "delivery": "async", "text": "Which?",
                       "questions": [{"title": "Which color?", "options": ["Red", "Blue"]}]}
            note("item/started", item={**message, "text": ""})
            note("item/completed", item=message)
            if scenario == "async_question_open":
                done()
        elif scenario == "closed":
            command = {"id": "c1", "type": "commandExecution", "command": "ls", "cwd": "/w", "processId": "7",
                       "commandActions": [], "status": "inProgress"}
            note("item/started", item=command)
            note("item/commandExecution/outputDelta", itemId="c1", delta="half")
            send({"method": "thread/closed", "params": {"threadId": T}})
            note("item/completed", item={**command, "status": "completed", "aggregatedOutput": "late", "exitCode": 0})
            done()
        elif scenario.startswith("capacity"):
            # The first turn has the prompt. An empty turn is Codex's go-on after a failure.
            starts = globals().setdefault("STARTS", [])
            starts.append(1)
            if len(starts) == 1 or scenario == "capacity_always":
                done("failed", error={"message": "Busy.", "codexErrorInfo": "serverOverloaded"})
            else:
                note("item/agentMessage/delta", itemId="m1", delta="ok")
                done()
        elif scenario == "late_interrupt":
            note("item/completed", item={"id": "u1", "type": "userMessage", "content": []})
            text = json.dumps({"type": "error", "status": 400, "error": {
                "type": "invalid_request_error",
                "message": "no active upstream websocket for response.interrupt"}})
            done("failed", error={"message": text, "codexErrorInfo": "other"})
        elif scenario == "limit_text":
            done("failed", error={"message": "Limit. Try again at Mar 3rd, 2099 4:05 PM.",
                                  "codexErrorInfo": "usageLimitExceeded"})
        elif scenario == "limit_short":
            done("failed", error={"message": "slow down", "codexErrorInfo": "rateLimitExceeded"})
        elif scenario == "limits":
            for used in (40, 55):
                note("account/rateLimits/updated",
                     rateLimits={"limitId": "codex", "primary": {"usedPercent": used, "windowDurationMins": 300}})
            done()
        elif scenario == "approval":
            for rpc_id in (100, 101):
                answer = ask(rpc_id, "item/commandExecution/requestApproval", itemId="c1", command="rm x",
                             cwd="/w", reason="clean up")
                if answer["result"]["decision"] == "cancel":
                    return
            done()
        elif scenario == "file_change":
            ask(102, "item/fileChange/requestApproval", itemId="f1", reason="edit")
            ask(103, "applyPatchApproval", conversationId=T, callId="p1", fileChanges={})
            done()
        elif scenario == "elicitation":
            ask(200, "mcpServer/elicitation/request", serverName="skynet", message="Allow list_runs?",
                mode="form", requestedSchema={"type": "object", "properties": {}, "required": []},
                _meta={"codex_approval_kind": "mcp_tool_call", "tool_name": "list_runs", "persist": ["session"]})
            done()
        elif scenario == "items":
            commentary = {"id": "m0", "type": "agentMessage", "text": "", "phase": "commentary"}
            note("item/started", item=commentary)
            note("item/agentMessage/delta", itemId="m0", delta="Looking")
            note("item/completed", item={**commentary, "text": "Looking"})
            note("turn/plan/updated", explanation="why",
                 plan=[{"step": "Read", "status": "completed"}, {"step": " ", "status": "inProgress"}])
            note("item/commandExecution/outputDelta", itemId="c1", delta="out")
            note("thread/tokenUsage/updated", tokenUsage={"modelContextWindow": 1000, "total": {}, "last": {
                "totalTokens": int(os.environ.get("FAKE_CODEX_TOTAL", 10)), "inputTokens": 6, "cachedInputTokens": 2, "outputTokens": 4,
                "reasoningOutputTokens": 1}})
            note("item/completed", item={"id": "k1", "type": "contextCompaction"})
            note("error", willRetry=True, error={"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
            note("error", willRetry=True, error={"message": "Reconnecting", "additionalDetails": " 1/5 "})
            note("hook/completed", run={"eventName": "Stop", "source": "user", "status": "completed",
                 "entries": [{"kind": "warning", "text": "\u001b[31mslow\u001b[0m"}, {"kind": "context", "text": "x"}]})
            note("mcpServer/startupStatus/updated", name="github", status="failed", error="bad")
            note("mcpServer/startupStatus/updated", name="skynet", status="failed", error="bad")
            note("mcpServer/startupStatus/updated", name="github", status="failed", error="bad")
            send({"method": "mcpServer/startupStatus/updated", "params": {"name": "gitlab", "status": "failed"}})
            note("thread/goal/updated", goal={"objective": " Ship ", "status": "budgetLimited"})
            note("thread/goal/updated", goal={"objective": "Ship", "status": "budgetLimited"})
            note("thread/goal/cleared")
            note("item/plan/delta", itemId="p1", delta="# Plan")
            note("item/completed", item={"id": "p1", "type": "plan", "text": ""})
            final = {"id": "m1", "type": "agentMessage", "text": "", "phase": "final_answer"}
            note("item/started", item=final)
            note("item/agentMessage/delta", itemId="m1", delta="Do")
            note("item/completed", item={**final, "text": "Done"})
            retry = {"id": "m2", "type": "agentMessage", "text": "", "phase": "final_answer"}
            note("item/started", item=retry)
            note("item/agentMessage/delta", itemId="m2", delta="Done")
            note("item/completed", item={**retry, "text": "Done"})
            done()
        elif scenario == "cut":
            note("item/started", item={"id": "m1", "type": "agentMessage", "text": ""})
            for delta in ("ok \\ud83d", "\\ude00"):
                note("item/agentMessage/delta", itemId="m1", delta=delta)
            note("item/completed", item={"id": "m1", "type": "agentMessage", "text": "ok \\U0001f600 the rest"})
            done()
        elif scenario in ("hook_block", "hook_late", "hook_tool"):
            if scenario == "hook_late":
                note("item/started", item={"id": "m1", "type": "agentMessage", "text": ""})
                note("item/agentMessage/delta", itemId="m1", delta="ok")
            name = "preToolUse" if scenario == "hook_tool" else "userPromptSubmit"
            note("hook/completed", run={"eventName": name, "source": "user", "status": "blocked",
                 "entries": [{"kind": "feedback", "text": "\\u001b[31mno secrets\\u001b[0m"}]})
            if scenario == "hook_tool":
                note("item/started", item={"id": "m1", "type": "agentMessage", "text": ""})
                note("item/agentMessage/delta", itemId="m1", delta="ok")
            done()
        elif scenario == "failed":
            note("error", willRetry=False, error={"message": "stream closed", "additionalDetails": " quota "})
            done("failed")
        elif scenario == "limit_error":
            note("error", willRetry=False, error={"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
            done("failed")
        elif scenario == "limit_turn":
            done("failed", error={"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
        elif scenario == "auth_error":
            note("error", willRetry=False, error={"message": "no login", "codexErrorInfo": "unauthorized"})
            done("failed")
        elif scenario == "auth_turn":
            done("failed", error={"message": "no login", "codexErrorInfo": "unauthorized"})
        elif scenario == "other_turn":
            done("failed", error={"message": "no login", "codexErrorInfo": "badRequest"})
        elif scenario == "subagent":
            spawn = {"id": "s1", "type": "collabAgentToolCall", "tool": "spawnAgent", "prompt": "check tests",
                     "model": "gpt-a", "status": "inProgress", "receiverThreadIds": []}
            note("item/started", item=spawn)
            note("item/completed", item={**spawn, "status": "completed", "receiverThreadIds": ["thr_child"]})
            note("item/agentMessage/delta", threadId="thr_child", turnId="ct", itemId="cm", delta="child says")
            note("item/reasoning/textDelta", threadId="thr_child", turnId="ct", itemId="cr", delta="hidden")
            note("item/started", threadId="thr_child", turnId="ct",
                 item={"id": "cc", "type": "commandExecution", "command": "pytest", "cwd": "/w"})
            note("item/agentMessage/delta", threadId="thr_stranger", itemId="x", delta="dropped")
            done(thread="thr_child", turn="ct")
            activity = {"id": "a1", "type": "subAgentActivity", "kind": "started", "agentThreadId": "thr_2",
                        "agentPath": "/root/worker"}
            note("item/started", item=activity)
            note("item/completed", item={**activity, "id": "a2", "kind": "interrupted"})
            done()
        elif scenario == "file_diff":
            changes = [{"path": "a.txt", "kind": {"type": "add"}, "diff": "x\\ny\\n"},
                       {"path": "b.py", "kind": {"type": "update", "move_path": "c.py"},
                        "diff": "--- a/b.py\\n+++ b/c.py\\n@@ -1 +1 @@\\n-a\\n+b\\n"}]
            change = {"id": "f1", "type": "fileChange", "changes": changes, "status": "inProgress"}
            note("item/started", item=change)
            ask(104, "item/fileChange/requestApproval", itemId="f1", grantRoot="/w", reason="edit")
            note("item/completed", item={**change, "status": "completed"})
            note("item/autoApprovalReview/completed", targetItemId="c9",
                 review={"status": "denied", "rationale": " risky "})
            command = {"id": "c9", "type": "commandExecution", "command": "rm -rf /", "cwd": "/w"}
            note("item/started", item=command)
            note("item/completed", item={**command, "status": "declined", "exitCode": None})
            done()
        elif scenario == "permissions":
            ask(105, "item/permissions/requestApproval", itemId="x", reason="need", permissions={
                "fileSystem": {"read": ["/r"], "entries": [
                    {"access": "write", "path": {"type": "special", "value": {"kind": "tmpdir"}}},
                    {"access": "read", "path": {"type": "glob_pattern", "pattern": "*.md"}}]},
                "network": {"enabled": True}})
            ask(106, "item/commandExecution/requestApproval", itemId="c1", command="curl x", cwd=" ",
                networkApprovalContext={"protocol": "https", "host": "x.com"})
            done()
        elif scenario == "user_input":
            answer = ask(300, "item/tool/requestUserInput", itemId="u1", questions=[
                {"id": "q1", "header": "", "question": "Pick one", "isOther": False, "isSecret": False,
                 "options": [{"label": "A", "description": ""}, {"label": " ", "description": "second"}]},
                {"id": "", "header": "Name", "question": "", "isOther": True, "isSecret": False, "options": None}])
            note("item/agentMessage/delta", itemId="m1", delta=json.dumps(answer["result"]))
            done()
        elif scenario == "steer":
            note("item/agentMessage/delta", itemId="m1", delta="working")
        elif scenario == "interrupt":
            note("item/agentMessage/delta", itemId="m1", delta="working")
        elif scenario == "crash":
            sys.stderr.write("boom: sign-in expired\\n")
            sys.stderr.flush()
            sys.exit(3)
        elif scenario == "hang":
            child = subprocess.Popen(["sleep", "60"])
            log.write(json.dumps({"child": child.pid}) + "\\n")
            log.flush()
            note("item/agentMessage/delta", itemId="m1", delta="started")
        elif scenario.startswith("background"):
            if scenario.startswith("background_agent"):
                spawn = {"id": "s1", "type": "collabAgentToolCall", "tool": "spawnAgent", "prompt": "check tests",
                         "model": "gpt-a", "status": "inProgress", "receiverThreadIds": []}
                note("item/started", item=spawn)
                child_turn("ct")
                if scenario == "background_agent_early":
                    child_command()
                note("item/completed", item={**spawn, "status": "completed", "receiverThreadIds": ["thr_child"]})
                if scenario == "background_agent_no_process":
                    child_command(processId=None)
                elif scenario.startswith("background_agent_resumed"):
                    child_answer("first answer")
                    # Codex reads the state just after the input, so it can still be the one of the first task.
                    child_input({"background_agent_resumed_old_state": "completed",
                                 "background_agent_resumed_closed": "shutdown"}.get(scenario, "running"))
            elif scenario == "background_known_agent":
                child_input()
            elif scenario != "background_late":
                # Codex runs a command with a terminal in a process session of its own.
                sleeper = subprocess.Popen(["sleep", "60"], start_new_session=scenario == "background_session")
                log.write(json.dumps({"child": sleeper.pid}) + "\\n")
                log.flush()
                note("item/started", item=TERMINAL)
                note("item/commandExecution/outputDelta", itemId="c1", delta="one\\n")
            if scenario == "background_in_turn":
                end_terminal(0)
            elif scenario == "background_goal":
                note("thread/goal/updated", goal={"objective": "Ship", "status": "active"})
            threading.Thread(target=after_turn, daemon=True).start()
            if scenario.startswith(("background_agent_late", "background_late")):
                # One write, so the client reads the reply's end and what follows it together.
                with one_write():
                    done()
                    if scenario == "background_late":
                        note("item/started", item=TERMINAL)
                    else:
                        child_command()
                    if scenario == "background_agent_late_end":
                        end_child_command(0)
            elif scenario != "background_open":
                done()

    @contextlib.contextmanager
    def one_write():
        out, sys.stdout = sys.stdout, io.StringIO()
        try:
            yield
        finally:
            text, sys.stdout = sys.stdout.getvalue(), out
            out.write(text)
            out.flush()

    CHILD_COMMAND = {"id": "cc", "type": "commandExecution", "command": "pytest", "cwd": "/w", "processId": "9"}

    def child_command(**extra):
        note("item/started", threadId="thr_child", turnId="ct", item={**CHILD_COMMAND, **extra})

    def end_child_command(code):
        note("item/completed", threadId="thr_child", turnId="ct",
             item={**CHILD_COMMAND, "status": "completed", "aggregatedOutput": "ok", "exitCode": code})

    def child_turn(turn):
        send({"method": "turn/started", "params": {"threadId": "thr_child", "turn": {"id": turn}}})

    def child_answer(text, turn="ct"):
        note("item/completed", threadId="thr_child", turnId=turn,
             item={"id": "cm", "type": "agentMessage", "text": text})
        done(thread="thr_child", turn=turn)

    def child_input(state="running"):
        item = {"id": "i1", "type": "collabAgentToolCall", "tool": "sendInput", "prompt": "now fix it",
                "status": "inProgress", "receiverThreadIds": ["thr_child"]}
        note("item/started", item=item)
        child_turn("ct2")
        note("item/completed", item={**item, "status": "completed", "agentsStates": {"thr_child": {"status": state}}})

    TERMINAL = {"id": "c1", "type": "commandExecution", "command": "npm run dev", "cwd": "/w", "commandActions": [],
                "status": "inProgress", "processId": "7"}

    def end_terminal(code):
        note("item/completed", item={**TERMINAL, "status": "completed" if code == 0 else "failed",
                                     "aggregatedOutput": "one\\ntwo\\n", "exitCode": code})

    def after_turn():
        # The test writes this file when the reply is over; the word in it says what Codex does next.
        trigger = os.environ["FAKE_CODEX_LOG"] + ".next"
        while not os.path.exists(trigger):
            time.sleep(0.02)
        word = open(trigger).read()
        if word == "die":
            os._exit(1)
        elif word == "turn":
            send({"method": "turn/started", "params": {"threadId": T, "turn": {"id": "turn_2"}}})
        elif word == "ask":
            send({"id": 400, "method": "item/commandExecution/requestApproval",
                  "params": {"threadId": T, "turnId": U, "itemId": "c1", "command": "rm x", "cwd": "/w"}})
        elif word == "command":
            child_command()
            child_answer("server is up")
        elif word == "short command":
            child_command()
            end_child_command(0)
            child_answer("all green")
        elif "agent" in scenario:
            child_answer("all green")
        else:
            end_terminal(int(word))

    def handle(message):
        global T, GOAL
        method, rpc_id = message.get("method"), message.get("id")
        if method == "initialize":
            version = os.environ.get("FAKE_CODEX_VERSION", "0.177.4")
            send({"id": rpc_id, "result": {"userAgent": f"fake/{version} (Mac OS)", "platformOs": "macos"}})
        elif method == "config/read":
            config = json.loads(os.environ.get("FAKE_CODEX_CONFIG", "{}"))
            if config is None:
                send({"id": rpc_id, "error": {"code": -32600, "message": "bad config"}})
            else:
                send({"id": rpc_id, "result": {"config": config, "origins": {}}})
        elif method == "account/read" and "FAKE_CODEX_ACCOUNT" in os.environ:
            send({"id": rpc_id, "result": json.loads(os.environ["FAKE_CODEX_ACCOUNT"])})
        elif method == "account/read":
            send({"id": rpc_id, "error": {"code": -32601, "message": "unknown method"}})
        elif method == "model/list":
            if message["params"].get("cursor"):
                send({"id": rpc_id, "result": {"data": [
                    {"id": "b", "model": "gpt-b", "displayName": "GPT B", "hidden": False, "isDefault": False}],
                    "nextCursor": None}})
            else:
                send({"id": rpc_id, "result": {"data": [
                    {"id": "a", "model": "gpt-a", "displayName": "GPT A", "hidden": False, "isDefault": True,
                     "defaultReasoningEffort": "high",
                     "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}, {}]}],
                    "nextCursor": "page-2"}})
        elif method == "thread/fork":
            T = "thr_fork"
            send({"id": rpc_id, "result": {"thread": {"id": T}, "model": "gpt-a"}})
        elif method == "thread/turns/list":
            if scenario == "loop":
                send({"id": rpc_id, "result": {"data": [], "nextCursor": "same"}})
            elif message["params"]["cursor"] is None:
                send({"id": rpc_id, "result": {"data": [{"id": "t3"}, {"id": "t2"}], "nextCursor": "c2"}})
            else:
                send({"id": rpc_id, "result": {"data": [{"id": "t1"}, {"id": "t0"}], "nextCursor": None}})
        elif method in ("thread/revert", "thread/read"):
            send({"id": rpc_id, "result": {"thread": {"id": T}}})
        elif method == "thread/compact/start":
            send({"id": rpc_id, "result": {}})
            send({"method": "turn/started", "params": {"threadId": T, "turn": {"id": "turn_c", "status": "inProgress"}}})
            send({"method": "item/completed", "params": {"threadId": T, "turnId": "turn_c",
                  "item": {"id": "k1", "type": "contextCompaction"}}})
            done(turn="turn_c")
        elif method == "skills/list":
            names = os.environ.get("FAKE_CODEX_SKILLS", "").split()
            skills = [{"name": name, "description": f"Long text of {name}", "shortDescription": f"Runs {name}",
                       "enabled": name != "off", "path": f"/skills/{name}/SKILL.md"} for name in names]
            send({"id": rpc_id, "result": {"data": [{"cwd": message["params"]["cwds"][0], "errors": [],
                                                     "skills": skills}]}})
        elif method == "hooks/list":
            hooks = json.loads(os.environ.get("FAKE_CODEX_HOOKS", "null"))
            if hooks is None:
                send({"id": rpc_id, "error": {"code": -32601, "message": "unknown method"}})
            else:
                send({"id": rpc_id, "result": {"data": [{"cwd": message["params"]["cwds"][0], "hooks": hooks,
                                                         "warnings": [],
                                                         "errors": json.loads(os.environ.get("FAKE_CODEX_HOOK_ERRORS", "[]"))}]}})
        elif method == "review/start":
            send({"id": rpc_id, "result": {"reviewThreadId": T, "turn": {"id": U, "status": "inProgress"}}})
            note("item/completed", item={"id": "v1", "type": "exitedReviewMode", "review": "Two bugs."})
            note("item/completed", item={"id": "v2", "type": "agentMessage", "text": "Two bugs."})
            done()
        elif method == "thread/goal/get":
            send({"id": rpc_id, "result": {"goal": GOAL}})
        elif method == "thread/goal/set":
            GOAL = {**(GOAL or {}), **{k: v for k, v in message["params"].items() if k != "threadId"}}
            json.dump(GOAL, open(GOAL_FILE, "w"))
            send({"id": rpc_id, "result": {"goal": GOAL}})
        elif method == "thread/goal/clear":
            cleared = GOAL is not None
            GOAL = None
            json.dump(GOAL, open(GOAL_FILE, "w"))
            send({"id": rpc_id, "result": {"cleared": cleared}})
        elif method == "account/rateLimits/read":
            send({"id": rpc_id, "result": {"rateLimits": json.loads(os.environ.get("FAKE_CODEX_LIMITS", "{}"))}})
        elif method == "turn/steer":
            if scenario in ("steer", "async_question"):
                send({"id": rpc_id, "result": {"turnId": U}})
                done()
            else:
                send({"id": rpc_id, "error": {"code": -32600, "message": "no active turn"}})
        elif method == "plugin/installed":
            remote = scenario == "remote_skills"
            plugins = [{"installed": True, "enabled": True, "source": {"type": "remote"}}] if remote else []
            send({"id": rpc_id, "result": {"marketplaces": [{"plugins": plugins}]}})
            if remote:
                send({"method": "skills/changed", "params": {}})
        elif method == "thread/unarchive":
            globals()["HELD"] = True
            send({"id": rpc_id, "result": {}})
        elif method == "thread/resume" and scenario.startswith("held") and "HELD" not in globals():
            text = {"held_busy": "thread t already has an active writer", "held_archive": "session t is archived",
                    "held_closing": "thread t is closing"}[scenario]
            if scenario == "held_closing":
                globals()["HELD"] = True
            send({"id": rpc_id, "error": {"code": -32600, "message": text}})
        elif method in ("thread/start", "thread/resume"):
            T = message["params"].get("threadId", T)
            sources = json.loads(os.environ.get("FAKE_CODEX_SOURCES", "[]"))
            send({"id": rpc_id, "result": {"thread": {"id": T}, "model": "gpt-a", "instructionSources": sources}})
        elif method == "turn/start":
            send({"id": rpc_id, "result": {"turn": {"id": U, "status": "inProgress", "items": []}}})
            run_scenario()
        elif method == "turn/interrupt" and scenario == "goal_late":
            send({"id": rpc_id, "result": {}})
            note("thread/goal/updated", goal={"objective": "Ship", "status": "active"})
            message = read()
            assert message["method"] == "thread/goal/set", message
            handle(message)
            done("interrupted")
        elif method == "turn/interrupt":
            send({"id": rpc_id, "result": {}})
            if message["params"]["threadId"] == "thr_child":
                done("interrupted", thread="thr_child", turn="ct")
            else:
                done("interrupted")
        elif method == "thread/backgroundTerminals/terminate":
            # The end comes before the answer, the order that is harder for the client.
            known = scenario != "background_refuses" and message["params"]["processId"] == "7"
            if known:
                end_terminal(-1)
            elif message["params"]["processId"] == "9":
                known = True
                end_child_command(-1)
            send({"id": rpc_id, "result": {"terminated": known}})
        elif method == "thread/backgroundTerminals/clean":
            send({"id": rpc_id, "result": {}})

    while True:
        handle(read())
    """
)


@pytest.fixture
def fake_codex(tmp_path: Path) -> Path:
    """Write the fake ``codex`` executable.

    Args:
        tmp_path: The test's folder.

    Returns:
        The executable's path.
    """
    path = tmp_path / "codex"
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
        model="gpt-a",
        cwd=tmp_path,
        mode=mode,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123"),
        env={"FAKE_CODEX_LOG": str(tmp_path / "log.jsonl"), "FAKE_CODEX_SCENARIO": scenario},
        **extra,
    )


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    """Read what the fake received.

    Args:
        tmp_path: The test's folder.

    Returns:
        The logged messages.
    """
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]


def _sent(tmp_path: Path, method: str) -> dict[str, Any]:
    """Return the params of the first request with a method.

    Args:
        tmp_path: The test's folder.
        method: The method.

    Returns:
        The params.
    """
    return next(m["params"] for m in _log(tmp_path) if m.get("method") == method)


def _answers(tmp_path: Path) -> dict[int, Any]:
    """Return the provider's answers to the fake's server requests.

    Args:
        tmp_path: The test's folder.

    Returns:
        Each result by request id.
    """
    return {m["id"]: m["result"] for m in _log(tmp_path) if "result" in m}


async def _run(
    session: codex.CodexChatSession,
    config: SessionConfig,
    decision: ApprovalDecision | None = None,
    prompt: str = "hi",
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


async def test_limits_that_codex_reports_during_a_turn_go_to_the_usage_bars(
    tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each live update reaches the bars of the account in use, with the limits before it.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: Replaces the write to the usage bars.
    """
    noted = Mock()
    monkeypatch.setattr(codex.cli_quota, "note_codex_limits", noted)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "limits"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    first, second = (call.args for call in noted.call_args_list)
    assert (first[0], first[1]["primary"]["usedPercent"], first[2]) == (codex.cli_accounts.FIRST, 40, None)
    assert (second[1]["primary"]["usedPercent"], second[2]) == (55, first[1])


@pytest.mark.parametrize(
    ("mode", "policy", "reviewer", "sandbox"),
    [
        (ChatMode.SUPERVISED, "untrusted", "user", "readOnly"),
        (ChatMode.AUTO_ACCEPT_EDITS, "on-request", "user", "workspaceWrite"),
        (ChatMode.AUTO, "on-request", "auto_review", "workspaceWrite"),
        (
            ChatMode.FULL_ACCESS,
            {
                "granular": {
                    "mcp_elicitations": True,
                    "request_permissions": False,
                    "rules": False,
                    "sandbox_approval": False,
                    "skill_approval": False,
                }
            },
            "user",
            "dangerFullAccess",
        ),
    ],
)
async def test_launch_and_turn_permissions_per_mode(
    tmp_path: Path, fake_codex: Path, mode: ChatMode, policy: Any, reviewer: str, sandbox: str
) -> None:
    """Each mode sends T3's approval policy, reviewer and sandbox; the MCP token stays out of argv and config.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        mode: The chat mode of the turn.
        policy: The expected approval policy.
        reviewer: The expected approvals reviewer.
        sandbox: The expected sandbox policy type.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text", mode, system_prompt="Be brief."))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    start = _log(tmp_path)[0]
    assert start["argv"] == ["app-server", "-c", "thread_unload_delay_secs=0"]
    assert start["token"] == "tok-123"
    assert start["secret"] is None
    turn = _sent(tmp_path, "turn/start")
    assert (turn["approvalPolicy"], turn["approvalsReviewer"], turn["sandboxPolicy"]) == (
        policy,
        reviewer,
        {"type": sandbox},
    )
    assert turn["input"] == [{"type": "text", "text": "hi", "text_elements": []}]
    assert "summary" not in turn
    assert turn["additionalContext"] == {"skynet_instructions": {"kind": "application", "value": "Be brief."}}
    assert turn["collaborationMode"] == {"mode": "default", "settings": {"model": "gpt-a"}}
    assert "effort" not in turn
    assert "serviceTier" not in turn
    thread = _sent(tmp_path, "thread/start")
    assert thread["config"]["mcp_servers.skynet"] == {
        "url": "http://127.0.0.1:9/mcp",
        "bearer_token_env_var": "SKYNET_MCP_TOKEN",
        "tool_timeout_sec": 3900,
    }
    assert "developerInstructions" not in thread
    assert "tok-123" not in json.dumps(thread)
    assert _sent(tmp_path, "initialize")["capabilities"] == {"experimentalApi": True}


async def test_a_stop_during_the_setup_sends_no_prompt(tmp_path: Path, fake_codex: Path) -> None:
    """A Stop before ``turn/start`` ends the turn with no prompt, so no tool runs after it.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    ensure_thread = session._ensure_thread

    async def stop_after_thread(config: SessionConfig, review: bool = False) -> None:
        """Take the user's Stop while the setup runs.

        Args:
            config: The session config.
            review: Whether the turn is a review.
        """
        await ensure_thread(config, review)
        await session.interrupt()

    session._ensure_thread = stop_after_thread  # type: ignore[method-assign]
    try:
        events = await asyncio.wait_for(_run(session, _config(tmp_path, "text")), 10)
    finally:
        await session.close()
    assert events == [TurnCompleted("thr_1", "interrupted")]
    assert "turn/start" not in [message.get("method") for message in _log(tmp_path)]


async def test_text_reasoning_and_tool_events(tmp_path: Path, fake_codex: Path) -> None:
    """Deltas and tool items become chat events, in order.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text"))
    finally:
        await session.close()
    assert events == [
        TextDelta("Hel", "final"),
        TextDelta("lo", "final"),
        ReasoningDelta("think"),
        ToolStarted("c1", "commandExecution", "ls", {"command": "ls", "cwd": "/w"}, "command"),
        ToolFinished("c1", "a.txt", exit_code=0),
        ToolStarted(
            "t1", "list_runs", "skynet: list_runs", {"limit": 1}, "mcp_tool", mcp_server="skynet", mcp_tool="list_runs"
        ),
        ToolFinished("t1", "no runs"),
        TurnCompleted("thr_1"),
    ]


async def test_the_rest_of_a_text_follows_a_cut_character(tmp_path: Path, fake_codex: Path) -> None:
    """An emoji in two deltas is still the start of the final text, so the rest is sent (SM-j-3).

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "cut"))
    finally:
        await session.close()
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert ascii(texts) == ascii(["ok \ud83d", "\ude00", " the rest"])


@pytest.mark.parametrize(
    ("decision", "wire", "asked"),
    [
        (ApprovalDecision.ACCEPT, ["accept", "accept"], 2),
        (ApprovalDecision.ACCEPT_FOR_SESSION, ["acceptForSession", "acceptForSession"], 2),
        (ApprovalDecision.DECLINE, ["decline", "decline"], 2),
        (ApprovalDecision.CANCEL, ["cancel"], 1),
    ],
)
async def test_command_approval_round_trip(
    tmp_path: Path, fake_codex: Path, decision: ApprovalDecision, wire: list[str], asked: int
) -> None:
    """Each decision reaches Codex as T3 sends it. Codex alone knows what a session acceptance covers.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        decision: The user's decision.
        wire: The decisions that Codex must get, in order.
        asked: The number of approvals that the user must see.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "approval"), decision)
    finally:
        await session.close()
    approvals = [event for event in events if isinstance(event, ApprovalRequested)]
    assert len(approvals) == asked
    first = approvals[0]
    assert (first.kind, first.request_id, first.detail, first.reason) == ("command", "100", "rm x\ncwd /w", "clean up")
    answers = _answers(tmp_path)
    assert [answers[rpc_id]["decision"] for rpc_id in sorted(answers)] == wire
    if decision is ApprovalDecision.CANCEL:
        assert _sent(tmp_path, "turn/interrupt") == {"threadId": "thr_1", "turnId": "turn_1"}
        assert events[-1] == TurnCompleted("thr_1", "interrupted")
    else:
        assert events[-1] == TurnCompleted("thr_1")


async def test_full_access_accepts_commands_without_asking(tmp_path: Path, fake_codex: Path) -> None:
    """T3 accepts a non-network command approval itself in Full access.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "approval", ChatMode.FULL_ACCESS))
    finally:
        await session.close()
    assert not [event for event in events if isinstance(event, ApprovalRequested)]
    assert _answers(tmp_path) == {100: {"decision": "accept"}, 101: {"decision": "accept"}}


async def test_file_change_and_legacy_patch_approvals(tmp_path: Path, fake_codex: Path) -> None:
    """A v2 file change takes the v2 decision; the legacy patch request takes T3's review decision.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "file_change"), ApprovalDecision.DECLINE)
    finally:
        await session.close()
    assert [event.kind for event in events if isinstance(event, ApprovalRequested)] == ["file_change", "file_change"]
    assert _answers(tmp_path) == {
        102: {"decision": "decline"},
        103: {"decision": {"denied": {"rejection": "User declined the request."}}},
    }


@pytest.mark.parametrize(
    ("decision", "answer"),
    [
        (ApprovalDecision.ACCEPT, {"action": "accept", "content": {}}),
        (ApprovalDecision.ACCEPT_FOR_SESSION, {"action": "accept", "_meta": {"persist": "session"}, "content": {}}),
        (ApprovalDecision.DECLINE, {"action": "decline"}),
    ],
)
async def test_mcp_elicitation(tmp_path: Path, fake_codex: Path, decision: ApprovalDecision, answer: Any) -> None:
    """An MCP tool approval asks the user and answers as T3's ``toMcpElicitationResponse``.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        decision: The user's decision.
        answer: The expected elicitation response that Codex gets.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "elicitation"), decision)
    finally:
        await session.close()
    (approval,) = [event for event in events if isinstance(event, ApprovalRequested)]
    assert (approval.kind, approval.detail) == ("mcp_tool", "Allow list_runs?")
    assert _answers(tmp_path) == {200: answer}


def test_elicitation_form_answers() -> None:
    """Form fields get T3's answer: the once option, a false persistence switch, defaults, and cancel for gaps."""
    params = {
        "mode": "form",
        "requestedSchema": {
            "properties": {
                "choice": {"type": "string", "enum": ["deny", "allow_once", "allow_session"]},
                "remember": {"type": "boolean", "title": "Always allow"},
                "note": {"type": "string", "default": "ok"},
            },
            "required": ["choice"],
        },
    }
    assert codex.elicitation_response(params, ApprovalDecision.ACCEPT) == {
        "action": "accept",
        "content": {"choice": "allow_once", "remember": False, "note": "ok"},
    }
    assert codex.elicitation_response(params, ApprovalDecision.ACCEPT_FOR_SESSION)["content"]["choice"] == (
        "allow_session"
    )
    assert codex.elicitation_response({"mode": "url"}, ApprovalDecision.ACCEPT) == {"action": "cancel"}
    missing = {"mode": "form", "requestedSchema": {"properties": {"x": {"type": "string"}}, "required": ["x"]}}
    assert codex.elicitation_response(missing, ApprovalDecision.ACCEPT) == {"action": "cancel"}


@pytest.mark.parametrize(
    ("params", "offered"),
    [
        ({"_meta": {"persist": "session"}}, "session"),
        ({"_meta": {"persist": ["always", "session"]}}, "session always"),
        ({"_meta": {"persist": ["always"]}}, "always"),
        ({"_meta": {"allowPersistentApproval": True}}, "always"),
        ({"_meta": None}, ""),
        ({"requestedSchema": {"properties": {"c": {"enum": ["allow_once", "allow_session"]}}}}, "session"),
        ({"requestedSchema": {"properties": {"c": {"oneOf": [{"const": "once"}, {"const": "always"}]}}}}, "always"),
        ({"requestedSchema": {"properties": {"c": {"type": "boolean", "title": "Always allow"}}}}, "always"),
        ({"mode": "url", "_meta": {"persist": ["session", "always"]}}, ""),
    ],
)
def test_an_elicitation_offers_a_lasting_answer_only_when_the_request_does(
    params: dict[str, Any], offered: str
) -> None:
    """The card has the answer for the session, or for always, only when the MCP request takes it.

    Args:
        params: The elicitation params.
        offered: The lasting answers on the card.
    """
    names = {ApprovalDecision.ACCEPT_FOR_SESSION: "session", ApprovalDecision.ACCEPT_ALWAYS: "always"}
    answers = codex._elicitation_answers(params)
    assert " ".join(names[answer] for answer in answers if answer in names) == offered


def test_an_always_answer_reaches_codex() -> None:
    """Codex keeps the permission only from the ``always`` answer, never from a plain yes."""
    params = {
        "_meta": {"persist": ["session", "always"]},
        "requestedSchema": {"properties": {"remember": {"type": "boolean", "title": "Always allow"}}},
    }
    assert codex.elicitation_response(params, ApprovalDecision.ACCEPT_ALWAYS) == {
        "action": "accept",
        "_meta": {"persist": "always"},
        "content": {"remember": True},
    }
    assert codex.elicitation_response(params, ApprovalDecision.ACCEPT) == {
        "action": "accept",
        "content": {"remember": False},
    }


async def test_interrupt(tmp_path: Path, fake_codex: Path) -> None:
    """``interrupt`` sends ``turn/interrupt`` and the turn ends interrupted.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "interrupt"), "hi"):
            events.append(event)
            if event == TextDelta("working", "final"):
                await session.interrupt()
    finally:
        await session.close()
    assert events == [TextDelta("working", "final"), TurnCompleted("thr_1", "interrupted")]
    assert _sent(tmp_path, "turn/interrupt") == {"threadId": "thr_1", "turnId": "turn_1"}


@pytest.mark.parametrize("scenario", ["goal_stop", "goal_late"])
async def test_a_stop_pauses_an_active_goal(tmp_path: Path, fake_codex: Path, scenario: str) -> None:
    """Codex starts paid turns for an active goal, so a Stop pauses it, also one that turns active late.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        scenario: Whether the goal is active before or after the Stop.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, scenario), "hi"):
            events.append(event)
            if event == TextDelta("working", "final"):
                await session.interrupt()
    finally:
        await session.close()
    assert _sent(tmp_path, "thread/goal/set") == {"threadId": "thr_1", "status": "paused"}
    methods = [message.get("method") for message in _log(tmp_path)]
    assert methods.count("turn/interrupt") == 1
    if scenario == "goal_stop":
        assert methods.index("thread/goal/set") < methods.index("turn/interrupt")
    assert events[-1] == TurnCompleted("thr_1", "interrupted")


async def test_a_busy_model_is_tried_again(tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model without capacity gets the turn again, with no second copy of the prompt.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(codex, "_RETRY_BASE_SECONDS", 0.01)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "capacity"))
    finally:
        await session.close()
    assert events == [
        Notice("warning", "Busy.", "retry", 0.01),
        TextDelta("ok", "final"),
        TurnCompleted("thr_1"),
    ]
    starts = [m["params"] for m in _log(tmp_path) if m.get("method") == "turn/start"]
    assert [bool(start["input"]) for start in starts] == [True, False]
    assert {**starts[0], "input": []} == starts[1]


@pytest.mark.parametrize(("scenario", "retries"), [("capacity_always", 5), ("late_interrupt", 1)])
async def test_retries_end(
    tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, retries: int
) -> None:
    """A failure that stays ends the turn with its error.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: The pytest monkeypatch fixture.
        scenario: The failure.
        retries: How many times Codex goes on.
    """
    monkeypatch.setattr(codex, "_RETRY_BASE_SECONDS", 0.001)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, scenario))
    finally:
        await session.close()
    assert [type(event) for event in events] == [Notice] * retries + [TurnCompleted]
    assert events[-1].stop_reason == "error"


async def test_a_stop_ends_the_wait_for_a_retry(tmp_path: Path, fake_codex: Path) -> None:
    """A Stop between two tries starts no more turns.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "capacity"), "hi"):
            events.append(event)
            if isinstance(event, Notice):
                await session.interrupt()
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1", "interrupted")
    assert [m.get("method") for m in _log(tmp_path)].count("turn/start") == 1


async def test_a_limit_tells_when_it_resets(tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reset comes from the last full window, else from the message; a short rate limit is no account limit.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: The pytest monkeypatch fixture.
    """
    monkeypatch.setattr(codex.cli_quota, "note_codex_limits", lambda *args: None)

    async def reached(scenario: str, limits: dict[str, Any]) -> list[UsageLimitReached]:
        """Run one turn that a limit stops.

        Args:
            scenario: The fake's scenario.
            limits: What Codex reads as the account's limits.

        Returns:
            The limit events.
        """
        config = _config(tmp_path, scenario)
        config = replace(config, env={**config.env, "FAKE_CODEX_LIMITS": json.dumps(limits)})
        session = codex.CodexChatSession(str(fake_codex))
        try:
            events = await _run(session, config)
            # The turn ends once, with Codex's own text and no retry.
            assert events[-1].stop_reason == "error"
            assert events[-1].error not in (None, "", "the turn failed")
            assert not any(isinstance(event, Notice) and event.kind == "retry" for event in events)
            assert [message.get("method") for message in _log(tmp_path)].count("turn/start") == 1
            (tmp_path / "log.jsonl").unlink()
            return [event for event in events if isinstance(event, UsageLimitReached)]
        finally:
            await session.close()

    week = {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 4_000_000_000}
    full = {"limitId": "codex", "primary": {**week, "windowDurationMins": 300, "resetsAt": 3_900_000_000}}
    assert await reached("limit_turn", {**full, "secondary": week}) == [
        UsageLimitReached(4_000_000_000, window_label="7d")
    ]
    text = await reached("limit_text", {})
    assert text == [UsageLimitReached(datetime(2099, 3, 3, 16, 5).timestamp())]
    assert await reached("limit_short", {}) == []
    assert await reached("limit_short", full) == [UsageLimitReached(3_900_000_000, window_label="5h")]


async def test_a_question_that_codex_does_not_wait_for(tmp_path: Path, fake_codex: Path) -> None:
    """The question is a card and no text, and its answer goes into the running turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "async_question"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert await session.respond_input(event.request_id, {"0": ["Blue"]})
    finally:
        await session.close()
    options = (InputOption("Red", ""), InputOption("Blue", ""))
    question = InputQuestion("0", "Which color?", "Question", options)
    assert events == [UserInputRequested("async:m1", (question,)), TurnCompleted("thr_1")]
    assert _sent(tmp_path, "turn/steer")["input"][0]["text"] == "Which color?\nBlue"


async def test_an_open_question_stays_as_text(tmp_path: Path, fake_codex: Path) -> None:
    """The card closes with the turn, so a question with no answer goes into the chat.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "async_question_open"))
    finally:
        await session.close()
    assert events[1:] == [TextDelta("\n\nWhich color?\n- Red\n- Blue", "final"), TurnCompleted("thr_1")]


async def test_a_closed_thread_ends_its_commands_once(tmp_path: Path, fake_codex: Path) -> None:
    """A result that comes after the thread closed does not end the command again.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "closed"))
    finally:
        await session.close()
    assert [event for event in events if isinstance(event, ToolFinished)] == [ToolFinished("c1", "half", True)]


@pytest.mark.parametrize("scenario", ["held_archive", "held_closing", "held_busy"])
async def test_a_thread_that_codex_holds(tmp_path: Path, fake_codex: Path, scenario: str) -> None:
    """An archived or closing thread loads on the second try. One that another client writes keeps its id.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        scenario: Why Codex refuses the first resume.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, scenario, resume_id="thr_9"))
    finally:
        await session.close()
    methods = [message.get("method") for message in _log(tmp_path)]
    assert methods.count("thread/unarchive") == (scenario == "held_archive")
    if scenario == "held_busy":
        assert events == [TurnCompleted("thr_9", "error", codex._THREAD_BUSY)]
        assert methods.count("thread/resume") == 1
    else:
        assert methods.count("thread/resume") == 2
        assert "turn/start" in methods


@pytest.mark.parametrize(
    ("text", "sent", "names"),
    [
        ("use $deploy now", "use $deploy now", ["deploy"]),
        ("use **\u20acdeploy**, then \u20aateam:ship.", "use **$deploy**, then $team:ship.", ["deploy", "team:ship"]),
        ("\u05d4\u05e4\u05e2\u05dc $deploy\u061f", "\u05d4\u05e4\u05e2\u05dc $deploy\u061f", ["deploy"]),
        ("pay $20k or \u20ac5m for $unknown", "pay $20k or \u20ac5m for $unknown", []),
        ("echo a$deploy $deploy/x", "echo a$deploy $deploy/x", []),
    ],
)
def test_skill_mentions(text: str, sent: str, names: list[str]) -> None:
    """A message names a skill anywhere and with any currency sign, and an amount is no skill.

    Args:
        text: The user's message.
        sent: The text for Codex.
        names: The skills that Codex gets.
    """
    skills = [{"name": name, "path": f"/s/{name}"} for name in ("deploy", "team:ship", "20k")]
    items = [{"type": "skill", "name": name, "path": f"/s/{name}"} for name in names]
    assert codex._skill_mentions(text, skills) == (sent, items)


async def test_a_codex_turn_asks_for_no_suggestion(tmp_path: Path, fake_codex: Path) -> None:
    """The end of a turn makes no more model call; ``cli_suggestion`` asks later, when the setting is on.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "held"))
    finally:
        await session.close()
    assert "thread/sample" not in [message.get("method") for message in _log(tmp_path)]
    assert events[-1] == TurnCompleted("thr_1")


@pytest.mark.parametrize(
    ("model", "level", "pick", "sent"),
    [
        ("gpt-a", "xhigh", None, "high"),
        ("gpt-a", "low", None, None),
        ("gpt-a", None, None, None),
        ("gpt-a", "xhigh", "low", "low"),
        ("gpt-6-astra", None, None, "medium"),
    ],
)
async def test_an_effort_that_the_model_rejects(
    tmp_path: Path, fake_codex: Path, model: str, level: str | None, pick: str | None, sent: str | None
) -> None:
    """Without a pick, a level of config.toml that the model does not take gives the model's default.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        model: The model.
        level: The level in config.toml.
        pick: The user's pick.
        sent: The effort that Codex gets.
    """
    config = replace(_config(tmp_path, "held", options=TurnOptions(effort=pick)), model=model)
    settings = json.dumps({"model_reasoning_effort": level} if level else {})
    config = replace(config, env={**config.env, "FAKE_CODEX_CONFIG": settings})
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, config)
    finally:
        await session.close()
    assert _sent(tmp_path, "turn/start").get("effort") == sent


async def test_a_message_waits_for_remote_skills(tmp_path: Path, fake_codex: Path) -> None:
    """The first skill list comes after Codex loaded its remote plugins, and a message in the middle names one.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    config = _config(tmp_path, "remote_skills")
    config = replace(config, env={**config.env, "FAKE_CODEX_SKILLS": "deploy"})
    session = codex.CodexChatSession(str(fake_codex))

    async def turn() -> None:
        """Run the turn until its input is there."""
        await session._ensure_thread(config)
        items = await session._message_input("please $deploy")
        assert items[1] == {"type": "skill", "name": "deploy", "path": "/skills/deploy/SKILL.md"}

    try:
        await asyncio.wait_for(turn(), 1.5)
    finally:
        await session.close()
    methods = [message.get("method") for message in _log(tmp_path)]
    assert methods.index("plugin/installed") < methods.index("skills/list")


async def test_crash_ends_turn_with_error(tmp_path: Path, fake_codex: Path) -> None:
    """A CLI that dies mid-turn ends the turn with an error and its stderr.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "crash"))
    finally:
        await session.close()
    assert events[-1].stop_reason == "error"
    assert events[-1].error is not None
    assert "sign-in expired" in events[-1].error


async def test_missing_binary_ends_turn_with_error(tmp_path: Path) -> None:
    """A missing binary is a turn error, not an exception.

    Args:
        tmp_path: The test's temporary folder.
    """
    session = codex.CodexChatSession(str(tmp_path / "nope"))
    events = await _run(session, _config(tmp_path, "text"))
    await session.close()
    assert [event.stop_reason for event in events] == ["error"]


async def test_close_kills_process_group(tmp_path: Path, fake_codex: Path) -> None:
    """``close`` stops the app-server and its children, and is safe twice.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    async for event in session.run_turn(_config(tmp_path, "hang"), "hi"):
        if event == TextDelta("started", "final"):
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


async def test_resume_id(tmp_path: Path, fake_codex: Path) -> None:
    """A resume id opens the old thread with T3's load permissions.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text", ChatMode.AUTO, resume_id="thr_old"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_old")
    resume = _sent(tmp_path, "thread/resume")
    assert (resume["threadId"], resume["sandbox"], resume["approvalsReviewer"]) == (
        "thr_old",
        "read-only",
        "auto_review",
    )
    assert _sent(tmp_path, "turn/start")["threadId"] == "thr_old"
    assert not [m for m in _log(tmp_path) if m.get("method") == "thread/start"]


def _with_codex(config: SessionConfig, settings: dict[str, Any] | None, version: str = "0.177.4") -> SessionConfig:
    """Set the config.toml and the version of the fake Codex.

    Args:
        config: The session config.
        settings: The effective config, or ``None`` when Codex cannot read it.
        version: The version that Codex reports.

    Returns:
        The config for the fake.
    """
    env = {**config.env, "FAKE_CODEX_CONFIG": json.dumps(settings), "FAKE_CODEX_VERSION": version}
    return dataclasses.replace(config, env=env)


@pytest.mark.parametrize(
    ("version", "prompt", "text", "in_turn"),
    [
        ("0.171.0", "hi", "rules", True),
        ("0.170.9", "hi", "rules", False),
        ("0.0.0", "hi", "rules", False),
        ("0.177.4", "/review", "rules", False),
        ("0.177.4", "hi", "\u05d0" * 20_000, True),
        ("0.177.4", "hi", "\u05d0" * 20_001, False),
    ],
    ids=["new", "old", "dev", "review", "fits", "too-long"],
)
async def test_the_users_own_developer_instructions_stay(
    tmp_path: Path, fake_codex: Path, version: str, prompt: str, text: str, in_turn: bool
) -> None:
    """Skynet's text goes with the turn, and joins the user's text where Codex cannot take it there.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        version: The version of Codex.
        prompt: The user's message.
        text: Skynet's instructions.
        in_turn: Whether the instructions go with the turn.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _with_codex(_config(tmp_path, "text", system_prompt=text), {"developer_instructions": "Mine."}, version)
    try:
        await _run(session, config, prompt=prompt)
    finally:
        await session.close()
    thread = _sent(tmp_path, "thread/start")
    if in_turn:
        assert "developerInstructions" not in thread
        assert _sent(tmp_path, "turn/start")["additionalContext"]["skynet_instructions"]["value"] == text
    else:
        assert thread["developerInstructions"] == f"Mine.\n\n{text}"
        assert all("additionalContext" not in m.get("params", {}) for m in _log(tmp_path))


@pytest.mark.parametrize(("version", "status"), [("0.177.4", "end_turn"), ("0.150.0", "error")])
async def test_an_unreadable_config_never_drops_the_users_instructions(
    tmp_path: Path, fake_codex: Path, version: str, status: str
) -> None:
    """A Codex that needs the merged text fails the turn; a newer one needs no merge and runs.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        version: The version of Codex.
        status: The expected end of the turn.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _with_codex(_config(tmp_path, "text", system_prompt="rules"), None, version))
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == status
    assert ("thread/start" in [m.get("method") for m in _log(tmp_path)]) is (status == "end_turn")


@pytest.mark.parametrize(
    ("mode", "policy"),
    [
        (ChatMode.SUPERVISED, {"type": "readOnly"}),
        (
            ChatMode.AUTO_ACCEPT_EDITS,
            {"type": "workspaceWrite", "writableRoots": ["/data"], "networkAccess": True, "excludeSlashTmp": True},
        ),
    ],
)
async def test_the_workspace_sandbox_keeps_the_users_settings(
    tmp_path: Path, fake_codex: Path, mode: ChatMode, policy: dict[str, Any]
) -> None:
    """The turn's policy repeats config.toml's sandbox settings, and only where the workspace is writable.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        mode: The chat mode.
        policy: The expected sandbox policy.
    """
    own = {
        "writable_roots": ["/data"],
        "network_access": True,
        "exclude_slash_tmp": True,
        "exclude_tmpdir_env_var": False,
    }
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _with_codex(_config(tmp_path, "text", mode), {"sandbox_workspace_write": own}))
    finally:
        await session.close()
    assert _sent(tmp_path, "turn/start")["sandboxPolicy"] == policy


async def test_without_a_pick_the_model_of_the_config_runs(tmp_path: Path, fake_codex: Path) -> None:
    """No request names a model, and the collaboration mode repeats the one that Codex chose.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, dataclasses.replace(_config(tmp_path, "text"), model=""))
    finally:
        await session.close()
    turn = _sent(tmp_path, "turn/start")
    assert "model" not in _sent(tmp_path, "thread/start")
    assert "model" not in turn
    assert turn["collaborationMode"]["settings"]["model"] == "gpt-a"


@pytest.mark.parametrize(
    ("own", "ids"),
    [("gpt-b", ["gpt-b", "gpt-a"]), ("my-model", ["my-model", "gpt-a", "gpt-b"])],
)
async def test_the_model_of_the_config_is_the_default(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: str, ids: list[str]
) -> None:
    """The menu picks its first row, so config.toml's model comes first, also when Codex does not list it.

    Args:
        fake_codex: The fake ``codex`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``codex_env`` with the fake's environment.
        own: The config's model.
        ids: The expected rows.
    """
    env = {"FAKE_CODEX_LOG": str(tmp_path / "log.jsonl"), "FAKE_CODEX_CONFIG": json.dumps({"model": own})}
    monkeypatch.setattr(codex, "codex_env", lambda: env)
    models = await codex.CodexChatSession(str(fake_codex)).list_models()
    assert [model.id for model in models] == ids
    assert [model.id for model in models if model.default] == [own]


async def test_list_models_pages(fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``model/list`` pages become ``ProviderModel`` rows with the bare slug as id and the model's efforts.

    Args:
        fake_codex: The fake ``codex`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``codex_env`` so that the fake writes its log in ``tmp_path``.
    """
    monkeypatch.setattr(codex, "codex_env", lambda: {"FAKE_CODEX_LOG": str(tmp_path / "log.jsonl")})
    models = await codex.CodexChatSession(str(fake_codex)).list_models()
    assert [(model.id, model.label) for model in models] == [("gpt-a", "GPT A"), ("gpt-b", "GPT B")]
    assert [model.efforts for model in models] == [("low", "high"), ()]
    assert codex.PROVIDER.provider_id == "codex-cli"


async def test_the_model_list_follows_the_chats_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The list starts on the account; an unusable one gives the default's list, and no usable default gives none.

    Args:
        tmp_path: Holds the state folder.
        monkeypatch: Records the environment of each start and starts nothing.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work, team = (cli_accounts.add("codex-cli").id for _ in range(2))
    cli_accounts.reorder("codex-cli", [team, cli_accounts.FIRST, work])
    homes: list[str] = []

    async def start(_session: codex.CodexChatSession, _cwd: Path, env: dict[str, str]) -> None:
        """Record the account's folder and fail.

        Args:
            _session: Unused.
            _cwd: Unused.
            env: The CLI's environment.

        Raises:
            OSError: Always, so that no process starts.
        """
        homes.append(Path(env["CODEX_HOME"]).name)
        raise OSError

    monkeypatch.setattr(codex.CodexChatSession, "_start", start)
    assert await codex.PROVIDER.list_account_models(work) == []
    await codex.PROVIDER.list_account_models("0" * 32)
    await codex.PROVIDER.list_models()
    assert homes == [work, team, team]
    cli_accounts.folder("codex-cli", team).rmdir()
    assert await codex.PROVIDER.list_models() == []
    assert len(homes) == 3


@pytest.mark.parametrize(
    ("account", "signed_out"),
    [
        ({"account": None, "requiresOpenaiAuth": True}, True),
        ({"account": None, "requiresOpenaiAuth": False}, False),
        ({"account": {"type": "apiKey"}, "requiresOpenaiAuth": True}, False),
        (None, False),
    ],
)
async def test_list_models_says_when_nobody_is_signed_in(
    account: dict[str, Any] | None, signed_out: bool, fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``account/read`` tells it; a CLI too old for that request keeps its models and is not called signed out.

    Args:
        account: The fake's answer, or ``None`` for an error.
        signed_out: Whether the models say that nobody is signed in.
        fake_codex: The fake ``codex`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``codex_env``.
    """
    env = {"FAKE_CODEX_LOG": str(tmp_path / "log.jsonl")}
    if account is not None:
        env["FAKE_CODEX_ACCOUNT"] = json.dumps(account)
    monkeypatch.setattr(codex, "codex_env", lambda: env)
    models = await codex.CodexChatSession(str(fake_codex)).list_models()
    assert isinstance(models, SignedOutModels) is signed_out
    assert len(models) == 2


@pytest.mark.parametrize(("fast", "tier"), [(True, "fast"), (False, None)])
async def test_a_turn_saves_its_tier_for_the_token_use(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast: bool, tier: str | None
) -> None:
    """Codex can leave the tier out of its own file, so each accepted turn saves it."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text", options=TurnOptions(fast_mode=fast)))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    [((thread, _turn, model), saved)] = codex_turn_tiers.read_tiers(tmp_path).items()
    assert (thread, model, saved) == ("thr_1", "gpt-a", tier)


async def test_a_tier_that_cannot_be_saved_does_not_stop_the_turn(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tier is only for the cost shown, so the chat goes on without it."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "missing"))
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")


def test_capabilities() -> None:
    """The factory declares every optional feature this module implements, and only known ones."""
    assert codex.PROVIDER.capabilities == {
        "attachments",
        "auto_review",
        "effort",
        "fast_mode",
        "fork",
        "interrupt",
        "plan_mode",
        "rollback",
        "background_work",
        "steer",
        "stop_subagent",
        "todo_list",
        "tool_search",
        "user_input",
    }
    assert codex.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


@pytest.mark.parametrize(("project_bytes", "split"), [(400, True), (40_000, False)])
async def test_the_instruction_files_that_codex_loaded_become_a_row(
    tmp_path: Path, fake_codex: Path, project_bytes: int, split: bool
) -> None:
    """Codex's ``instructionSources`` are counted; files past Codex's own size limit give no split (SKY-1456).

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        project_bytes: The size of the project's file.
        split: Whether the usage gets rows.
    """
    home = tmp_path / "codex-home"
    home.mkdir()
    # Codex does not cut its home file, so its size never stops the split.
    (home / "AGENTS.md").write_text("word " * 8_000)
    (tmp_path / "AGENTS.md").write_text("word " * (project_bytes // 5))
    sources = json.dumps([str(home / "AGENTS.md"), str(tmp_path / "AGENTS.md")])
    config = _config(tmp_path, "items")
    env = {**config.env, "CODEX_HOME": str(home), "FAKE_CODEX_SOURCES": sources, "FAKE_CODEX_TOTAL": "50000"}
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, replace(config, env=env))
    finally:
        await session.close()
    usage = next(event for event in events if isinstance(event, UsageUpdated))
    assert usage.used_tokens == 50_000
    if not split:
        assert (usage.rows, usage.row_items, usage.count_method) == ((), (), None)
        return
    items = dict(usage.row_items)["memory_files"]
    assert [item.name for item in items] == ["codex-home/AGENTS.md", "AGENTS.md"]
    counted = sum(item.tokens for item in items)
    assert usage.rows == (("memory_files", counted), ("messages", 50_000 - counted))
    assert 8_000 <= counted <= 8_200
    assert usage.count_method == "estimate"


async def test_a_stalled_instruction_file_does_not_hold_the_turn(
    tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn ends with totals only while the read of an instruction file does not return (SKY-1456).

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: Holds the read of the instruction file.
    """
    rules = tmp_path / "AGENTS.md"
    rules.write_text("Run the tests.")
    released, read_bytes = threading.Event(), Path.read_bytes

    def stalled(path: Path) -> bytes:
        """Hold the read of the instruction file until the test ends.

        Args:
            path: The file.

        Returns:
            The file's bytes.
        """
        if path == rules:
            released.wait()
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", stalled)
    monkeypatch.setattr(context_split, "_COUNT_SECONDS", 0.1)
    config = _config(tmp_path, "items")
    session = codex.CodexChatSession(str(fake_codex))
    try:
        env = {**config.env, "FAKE_CODEX_SOURCES": json.dumps([str(rules)])}
        events = await asyncio.wait_for(_run(session, replace(config, env=env)), 20)
    finally:
        released.set()
        await session.close()
    usage = next(event for event in events if isinstance(event, UsageUpdated))
    assert (usage.used_tokens, usage.rows, usage.count_method) == (10, (), None)
    assert isinstance(events[-1], TurnCompleted)


@pytest.mark.parametrize(
    ("sources", "counted"),
    [
        (["home/AGENTS.md", "project/AGENTS.md"], True),
        (["project/linked.md"], False),
        (["home/big.md", "home/big.md"], False),
    ],
    ids=["linked user file has no limit", "project link into the home has it", "home as the project has it"],
)
def test_an_instruction_file_counts_to_the_limit_where_codex_found_it(
    tmp_path: Path, sources: list[str], counted: bool
) -> None:
    """Codex limits every file but the user's own, and never looks where a link points (SKY-1456).

    Args:
        tmp_path: The test's temporary folder.
        sources: The files that Codex reports.
        counted: Whether the files become a row.
    """
    for folder in ("home", "project", "dotfiles"):
        (tmp_path / folder).mkdir()
    (tmp_path / "dotfiles" / "AGENTS.md").write_text("x" * 40_000)
    (tmp_path / "home" / "AGENTS.md").symlink_to(tmp_path / "dotfiles" / "AGENTS.md")
    (tmp_path / "home" / "big.md").write_text("x" * 40_000)
    (tmp_path / "project" / "linked.md").symlink_to(tmp_path / "home" / "big.md")
    (tmp_path / "project" / "AGENTS.md").write_text("Run the tests.")
    paths = [str(tmp_path / source) for source in sources]
    parts = codex.instruction_parts(paths, tmp_path / "home", tmp_path, lambda texts: 1)
    assert [item.name for item in parts.get("memory_files", [])] == (sources if counted else [])


async def test_item_events(tmp_path: Path, fake_codex: Path) -> None:
    """Phases, plans, output, usage, compaction, notices, goals and retried answers map as in T3.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "items"))
    finally:
        await session.close()
    assert events == [
        TextDelta("Looking", "commentary"),
        PlanUpdated((PlanStep("Read", "completed"), PlanStep("Step 2", "in_progress")), "why"),
        ToolOutputDelta("c1", "out"),
        UsageUpdated(10, 1000, 6, 2, 4, 1),
        ContextCompacted("auto"),
        Notice("warning", "limit", "rate_limit"),
        Notice("warning", "1/5", "retry"),
        Notice("warning", "Stop hook (user): slow"),
        Notice("warning", "MCP server github failed to start: bad"),
        GoalUpdated("Ship", "budget_limited"),
        GoalUpdated("", "cleared"),
        ProposedPlan("# Plan"),
        TextDelta("Do", "final"),
        TextDelta("ne", "final"),
        TurnCompleted("thr_1"),
    ]


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (
            "hook_block",
            [TurnCompleted("thr_1", "error", "The userPromptSubmit hook (user) blocked the message: no secrets")],
        ),
        (
            "hook_late",
            [
                TextDelta("ok", "final"),
                Notice("warning", "The userPromptSubmit hook (user) blocked the message: no secrets"),
                TurnCompleted("thr_1"),
            ],
        ),
        ("hook_tool", [TextDelta("ok", "final"), TurnCompleted("thr_1")]),
    ],
)
async def test_a_blocked_prompt_is_not_an_empty_success(
    tmp_path: Path, fake_codex: Path, scenario: str, expected: list[Any]
) -> None:
    """Codex calls a turn good whose prompt a hook blocked, so the hook's reason ends it; a turn with work stays good.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        scenario: What the hook blocked.
        expected: The turn's events.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, scenario))
    finally:
        await session.close()
    assert events == expected


async def test_failed_turn_uses_error_details(tmp_path: Path, fake_codex: Path) -> None:
    """A final ``error`` gives the failed turn its message, details first.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "failed"))
    finally:
        await session.close()
    assert events == [TurnCompleted("thr_1", "error", "quota")]


@pytest.mark.parametrize("scenario", ["limit_error", "limit_turn"])
async def test_a_turn_that_ends_at_the_plan_limit_says_so(tmp_path: Path, fake_codex: Path, scenario: str) -> None:
    """The limit code of the error or of the turn becomes one limit event before the failed end.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        scenario: Where Codex puts the code.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, scenario))
    finally:
        await session.close()
    assert events == [UsageLimitReached(), TurnCompleted("thr_1", "error", "limit")]


@pytest.mark.parametrize(("scenario", "signed_out"), [("auth_error", True), ("auth_turn", True), ("other_turn", False)])
async def test_only_the_unauthorized_code_says_signed_out(
    tmp_path: Path, fake_codex: Path, scenario: str, signed_out: bool
) -> None:
    """The code decides, in the error or in the turn; the same text with another code does not.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        scenario: Where Codex puts the code.
        signed_out: Whether the turn's end says so.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, scenario))
    finally:
        await session.close()
    assert events == [TurnCompleted("thr_1", "error", "no login", signed_out=signed_out)]


async def test_subagents(tmp_path: Path, fake_codex: Path) -> None:
    """Child-thread text, thinking and tools carry the spawning call; each subagent finishes once; strangers are dropped.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "subagent"))
    finally:
        await session.close()
    assert events == [
        ToolStarted("s1", "spawnAgent", "check tests", {"prompt": "check tests", "model": "gpt-a"}, "subagent"),
        TextDelta("child says", "final", "s1"),
        ReasoningDelta("hidden", parent_call_id="s1"),
        ToolStarted("cc", "commandExecution", "pytest", {"command": "pytest", "cwd": "/w"}, "command", "s1"),
        ToolFinished("s1", ""),
        ToolStarted("a1", "subAgent", "/root/worker", {"agentPath": "/root/worker"}, "subagent"),
        ToolFinished("a1", "", True),
        TurnCompleted("thr_1"),
    ]


async def test_file_changes_and_auto_review_denial(tmp_path: Path, fake_codex: Path) -> None:
    """File approvals list the changes; finished changes carry Git patches; a denial explains the decline.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "file_diff"), ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    (approval,) = [event for event in events if isinstance(event, ApprovalRequested)]
    assert (approval.detail, approval.reason) == ("add a.txt\nupdate b.py -> c.py\nwrite /w", "edit")
    finished = [event for event in events if isinstance(event, ToolFinished)]
    assert finished[0].changes == (
        FileChange(
            "a.txt",
            "add",
            'diff --git "a/a.txt" "b/a.txt"\nnew file mode 100644\n--- /dev/null\n+++ "b/a.txt"\n@@ -0,0 +1,2 @@\n+x\n+y\n',
        ),
        FileChange(
            "c.py",
            "modify",
            'diff --git "a/b.py" "b/c.py"\nsimilarity index 0%\nrename from b.py\nrename to c.py\n'
            "--- a/b.py\n+++ b/c.py\n@@ -1 +1 @@\n-a\n+b\n",
            "b.py",
        ),
    )
    assert finished[1] == ToolFinished("c9", "Auto-review denied this command: risky", True)


def test_file_change_patch_quoting_and_no_final_newline() -> None:
    """Paths with control characters are quoted as Git does; a missing final newline is marked."""
    patch = codex.file_change_patch('a"\tb', {"type": "delete"}, "gone")
    assert patch == (
        'diff --git "a/a\\"\\tb" "b/a\\"\\tb"\ndeleted file mode 100644\n--- "a/a\\"\\tb"\n+++ /dev/null\n'
        "@@ -1,1 +0,0 @@\n-gone\n\\ No newline at end of file\n"
    )
    assert codex.file_change_patch("x", {"type": "update"}, "diff --git a/x b/x") == "diff --git a/x b/x\n"


async def test_permissions_and_network_prompts(tmp_path: Path, fake_codex: Path) -> None:
    """Permission and network approvals describe what Codex asks for, with the reason apart.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "permissions"), ApprovalDecision.DECLINE)
    finally:
        await session.close()
    permissions, command = [event for event in events if isinstance(event, ApprovalRequested)]
    assert (permissions.kind, permissions.detail, permissions.reason) == (
        "file_change",
        "read /r\nwrite temporary directory\nread *.md\nnetwork",
        "need",
    )
    assert command.detail == "curl x\nnetwork https x.com"


async def test_user_input_round_trip(tmp_path: Path, fake_codex: Path) -> None:
    """Questions with no header or text leave the panel to word them; answers go back under Codex's own question ids.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "user_input"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert not await session.respond_input("nope", {"q1": ["A"]})
                answers = {"q1": ["A"], "question-2": ["Bo"], "zz": ["x"]}
                assert await session.respond_input(event.request_id, answers)
    finally:
        await session.close()
    assert events[0] == UserInputRequested(
        "300",
        (
            InputQuestion("q1", "Pick one", "", (InputOption("A", "A"), InputOption("Option 2", "second"))),
            InputQuestion("question-2", "", "Name"),
        ),
    )
    assert isinstance(events[1], TextDelta)
    assert json.loads(events[1].text) == {"answers": {"q1": {"answers": ["A"]}, "": {"answers": ["Bo"]}}}


async def test_steer(tmp_path: Path, fake_codex: Path) -> None:
    """``steer`` sends ``turn/steer`` for the live turn; with no turn it returns False.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    events = []
    try:
        assert await session.steer("early") is False
        async for event in session.run_turn(_config(tmp_path, "steer"), "hi"):
            events.append(event)
            if event == TextDelta("working", "final"):
                assert await session.steer("also check docs") is True
        assert await session.steer("late") is False
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    steer = _sent(tmp_path, "turn/steer")
    assert (steer["threadId"], steer["expectedTurnId"], steer["input"]) == (
        "thr_1",
        "turn_1",
        [{"type": "text", "text": "also check docs", "text_elements": []}],
    )
    assert steer["clientUserMessageId"]


async def test_turn_options_and_attachments(tmp_path: Path, fake_codex: Path) -> None:
    """Effort, fast mode, plan mode and attachments reach ``turn/start`` as T3 sends them.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    image = tmp_path / "shot.png"
    image.write_bytes(b"png")
    notes = tmp_path / "notes.txt"
    notes.write_text("n")
    config = _config(
        tmp_path,
        "text",
        options=TurnOptions(effort="high", fast_mode=True),
        interaction_mode="plan",
        attachments=(Attachment(image, "shot.png", "image/png"), Attachment(notes, "notes.txt", "text/plain")),
    )
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, config)
    finally:
        await session.close()
    turn = _sent(tmp_path, "turn/start")
    assert (turn["effort"], turn["serviceTier"]) == ("high", "fast")
    assert turn["collaborationMode"] == {"mode": "plan", "settings": {"model": "gpt-a", "reasoning_effort": "high"}}
    assert turn["input"] == [
        {
            "type": "text",
            "text": f'hi\n\n[Attached image "shot.png" is saved at: {image}]\n\n'
            f'[Attached file "notes.txt" is saved at: {notes}]',
            "text_elements": [],
        },
        {"type": "image", "url": "data:image/png;base64,cG5n"},
    ]


async def test_manual_compaction(tmp_path: Path, fake_codex: Path) -> None:
    """``/compact`` compacts the thread instead of starting a turn, and adopts Codex's turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text"), prompt=" /COMPACT ")
    finally:
        await session.close()
    assert events == [ContextCompacted("manual"), TurnCompleted("thr_1")]
    assert _sent(tmp_path, "thread/compact/start") == {"threadId": "thr_1"}
    assert not [m for m in _log(tmp_path) if m.get("method") == "turn/start"]


async def test_goal_commands(tmp_path: Path, fake_codex: Path) -> None:
    """``/goal`` shows, sets, pauses and clears the thread goal as T3's ``runGoalCommand``.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """

    async def turn(prompt: str, resume_id: str | None = "thr_1") -> list[Any]:
        """Run one goal command in a new session on the chat's thread, as each chat turn does.

        Args:
            prompt: The command.
            resume_id: The thread to resume.

        Returns:
            The turn's events.
        """
        session = codex.CodexChatSession(str(fake_codex))
        try:
            return await _run(session, _config(tmp_path, "text", resume_id=resume_id), prompt=prompt)
        finally:
            await session.close()

    empty = await turn("/goal", None)
    started = await turn("/goal Ship it")
    shown = await turn("/goal edit")
    paused = await turn("/goal pause")
    cleared = await turn("/goal clear")
    none = await turn("/goal resume")
    assert empty == [TextDelta("No goal is set.", "final"), TurnCompleted("thr_1")]
    assert started[:3] == [
        GoalUpdated("Ship it", "paused"),
        GoalUpdated("Ship it", "active"),
        TextDelta("Hel", "final"),
    ]
    goal_sets = [m["params"] for m in _log(tmp_path) if m.get("method") == "thread/goal/set"]
    assert goal_sets[:2] == [
        {"threadId": "thr_1", "objective": "Ship it", "status": "paused"},
        {"threadId": "thr_1", "status": "active"},
    ]
    start = _sent(tmp_path, "turn/start")
    assert start["input"][0]["text"] == (
        "This thread's goal is already set. Do not call create_goal. Start working on it now: Ship it"
    )
    # A resumed thread first shows its stored goal, as T3 reads it on resume.
    assert shown == [
        GoalUpdated("Ship it", "active"),
        TextDelta("Goal active: Ship it", "final"),
        TurnCompleted("thr_1"),
    ]
    assert paused == [GoalUpdated("Ship it", "active"), GoalUpdated("Ship it", "paused"), TurnCompleted("thr_1")]
    assert cleared == [GoalUpdated("Ship it", "paused"), GoalUpdated("", "cleared"), TurnCompleted("thr_1")]
    assert none == [TextDelta("No goal is set.", "final"), TurnCompleted("thr_1")]


def _skills_config(tmp_path: Path, names: str, **extra: Any) -> SessionConfig:
    """Build a session config whose fake has skills.

    Args:
        tmp_path: The test's folder.
        names: The names of the skills, with spaces between them.
        **extra: Other ``SessionConfig`` fields.

    Returns:
        The config.
    """
    config = _config(tmp_path, "text", **extra)
    return dataclasses.replace(config, env={**config.env, "FAKE_CODEX_SKILLS": names})


async def test_the_command_list_has_the_built_ins_and_the_skills(tmp_path: Path, fake_codex: Path) -> None:
    """The app-server lists skills only, so Skynet adds the built-ins it runs, and starts no thread for the list.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    env = _skills_config(tmp_path, "deploy off review").env
    commands = await codex.CodexChatSession(str(fake_codex)).list_commands(tmp_path, env)
    assert [(c.name, c.description) for c in commands] == [
        ("compact", ""),
        ("goal", ""),
        ("review", ""),
        ("init", ""),
        ("deploy", "Runs deploy"),
        ("$review", "Runs review"),
    ]
    assert _sent(tmp_path, "skills/list")["cwds"] == [str(tmp_path)]
    methods = [m.get("method") for m in _log(tmp_path)]
    assert "thread/start" not in methods
    assert "turn/start" not in methods


async def test_the_hooks_are_listed_as_text_and_none_starts(tmp_path: Path, fake_codex: Path) -> None:
    """``hooks/list`` gives the folder's hooks. Codex starts outside the folder, with no thread that runs them.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    project = tmp_path / "project"
    project.mkdir()
    ran = tmp_path / "ran"
    listed = [
        {
            "eventName": "preToolUse",
            "matcher": "shell",
            "handlerType": "command",
            "command": f"touch {ran}\u202e\n  now",
            "enabled": True,
            "sourcePath": "/project/.codex/hooks.json",
        },
        {"eventName": "stop", "handlerType": "mcpTool", "server": "docs", "tool": "sync", "enabled": False},
        {"eventName": "stop", "handlerType": "prompt", "matcher": None, "command": 7},
        "no row",
    ]
    config = _config(tmp_path, "text")
    env = {**config.env, "FAKE_CODEX_HOOKS": json.dumps(listed)}
    hooks = await codex.CodexChatSession(str(fake_codex)).list_hooks(project, env)
    assert hooks == [
        CliHook("preToolUse", "shell", f"touch {ran} now", "/project/.codex/hooks.json", True),
        CliHook("stop", "", "docs: sync", "", False),
        CliHook("stop", "", "prompt", "", True),
    ]
    assert _sent(tmp_path, "hooks/list") == {"cwds": [str(project)]}
    assert not {"thread/start", "thread/resume", "turn/start"} & {m.get("method") for m in _log(tmp_path)}
    assert not ran.exists()
    with pytest.raises(codex.CodexRpcError):
        await codex.CodexChatSession(str(fake_codex)).list_hooks(project, config.env)


@pytest.mark.skipif(sys.platform == "win32", reason="The fake wsl.exe is a shell script")
async def test_the_hooks_come_from_the_linux_system_of_the_engine(
    tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex of Linux lists them, for the folder there. No name is a command, and nothing of it stays.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable, which is only on the search path of the Linux system.
        monkeypatch: Pytest's patcher.
    """
    linux, temp = tmp_path / "linux", tmp_path / "temp"
    linux.mkdir()
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    home = fake_wsl.turn_on(monkeypatch, linux)
    monkeypatch.setattr(settings, "engine_wsl_path", f"{fake_codex.parent}:/usr/bin:/bin")
    ran = tmp_path / "ran"
    odd = f"/home/person/it's $(touch {ran}) `touch {ran}`"
    row = {"eventName": "stop", "handlerType": "command", "command": "lint", "enabled": True}
    env = {**_config(tmp_path, "text").env, "FAKE_CODEX_HOOKS": json.dumps([row]), "CODEX_HOME": odd}

    hooks = await codex.CodexChatSession("codex-of-windows").list_hooks(PurePosixPath(odd), env)

    assert hooks == [CliHook("stop", "", "lint", "", True)]
    assert _sent(tmp_path, "hooks/list") == {"cwds": [odd]}
    assert not {"thread/start", "thread/resume", "turn/start"} & {m.get("method") for m in _log(tmp_path)}
    assert not ran.exists()
    assert list(temp.iterdir()) == []
    assert list(home.iterdir()) == [home / ".skynet"]
    assert odd not in (linux / "calls").read_text()

    monkeypatch.setattr(settings, "engine_wsl_path", "/usr/bin:/bin")
    with pytest.raises(codex.CodexRpcError):
        await codex.CodexChatSession().list_hooks(PurePosixPath(odd), env)
    (linux / "broken").touch()
    with pytest.raises(codex.CodexRpcError):
        await codex.CodexChatSession().list_hooks(PurePosixPath(odd), env)


@pytest.mark.skipif(sys.platform == "win32", reason="The fake wsl.exe is a shell script")
async def test_the_variables_of_the_user_are_in_no_process_list(
    tmp_path: Path, fake_codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each user of the Linux system can read the arguments of a process, and a variable can hold a password.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        monkeypatch: Pytest's patcher.
    """
    linux, shims, programs = tmp_path / "linux", tmp_path / "shims", tmp_path / "programs"
    for folder in (linux, shims, programs):
        folder.mkdir()
    for path, text in (
        (shims / "env", f'printf "%s\\n" "$*" >> {tmp_path}/arguments\nexec /usr/bin/env "$@"\n'),
        (
            programs / "codex",
            f'printf "%s" "$DATABASE_URL" > {tmp_path}/got\nprintf "%s\\n" "$*" >> {tmp_path}/arguments\n'
            f'exec {fake_codex} "$@"\n',
        ),
    ):
        path.write_text(f"#!/bin/sh\n{text}")
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    fake_wsl.turn_on(monkeypatch, linux)
    monkeypatch.setattr(settings, "engine_wsl_path", f"{programs}:/usr/bin:/bin")
    secret = f'postgres://me:it\'s "$(touch {tmp_path}/ran)"@host/db'
    monkeypatch.setattr(codex.cli_settings, "user_env", lambda _: {"DATABASE_URL": secret})
    env = {**_config(tmp_path, "text").env, "FAKE_CODEX_HOOKS": "[]"}

    assert await codex.CodexChatSession().list_hooks(PurePosixPath("/home/person/app"), env) == []

    assert (tmp_path / "got").read_text() == secret
    assert "postgres" not in (tmp_path / "arguments").read_text()
    assert not (tmp_path / "ran").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="The fake wsl.exe is a shell script")
async def test_a_linux_system_that_says_nothing_ends_the_hook_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list has a time limit, and its process ends with it.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Pytest's patcher.
    """
    linux = tmp_path / "linux"
    linux.mkdir()
    fake_wsl.turn_on(monkeypatch, linux)
    (linux / "wsl.exe").write_text("#!/bin/sh\nexec sleep 60\n")
    monkeypatch.setattr(codex, "_INITIALIZE_TIMEOUT_SECONDS", 0.2)
    session = codex.CodexChatSession()
    with pytest.raises(codex.CodexRpcError):
        await session.list_hooks(PurePosixPath("/home/person/app"), {})
    assert session._proc is None or session._proc.returncode is not None


async def test_a_hook_that_codex_does_not_trust_is_listed_as_not_enabled(tmp_path: Path, fake_codex: Path) -> None:
    """Codex skips an ``untrusted`` or ``modified`` hook, also when its ``enabled`` is true.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    project = tmp_path / "project"
    project.mkdir()
    states = [("managed", True), ("trusted", True), ("untrusted", True), ("modified", True), ("trusted", False)]
    row = {"eventName": "stop", "handlerType": "command"}
    listed = [{**row, "command": trust, "enabled": enabled, "trustStatus": trust} for trust, enabled in states]
    listed.append({**row, "command": "older Codex", "enabled": True})
    env = {**_config(tmp_path, "text").env, "FAKE_CODEX_HOOKS": json.dumps(listed)}
    hooks = await codex.CodexChatSession(str(fake_codex)).list_hooks(project, env)
    assert [(hook.runs, hook.enabled) for hook in hooks] == [
        ("managed", True),
        ("trusted", True),
        ("untrusted", False),
        ("modified", False),
        ("trusted", False),
        ("older Codex", True),
    ]


async def test_a_hooks_file_that_codex_cannot_read_is_not_an_empty_list(tmp_path: Path, fake_codex: Path) -> None:
    """Errors with no hook fail the list. Errors beside valid hooks keep those hooks.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    project = tmp_path / "project"
    project.mkdir()
    errors = json.dumps([{"path": "/project/.codex/hooks.json", "message": "invalid JSON"}])
    env = {**_config(tmp_path, "text").env, "FAKE_CODEX_HOOK_ERRORS": errors}
    with pytest.raises(codex.CodexRpcError):
        await codex.CodexChatSession(str(fake_codex)).list_hooks(project, {**env, "FAKE_CODEX_HOOKS": "[]"})
    valid = json.dumps([{"eventName": "stop", "handlerType": "command", "command": "ok", "enabled": True}])
    hooks = await codex.CodexChatSession(str(fake_codex)).list_hooks(project, {**env, "FAKE_CODEX_HOOKS": valid})
    assert hooks == [CliHook("stop", "", "ok", "", True)]


async def test_the_hooks_list_starts_codex_outside_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI can run what its own folder holds, so the project's path goes as data only.

    Args:
        tmp_path: The test's temporary folder, used as the project.
        monkeypatch: Replaces the start of the process.
    """
    started: list[Path] = []

    async def start(_self: codex.CodexChatSession, cwd: Path, _env: dict[str, str]) -> None:
        """Record the working folder.

        Args:
            _self: The session.
            cwd: The working folder.
            _env: Unused.
        """
        started.append(cwd)

    async def request(_self: codex.CodexChatSession, _method: str, _params: dict[str, Any]) -> dict[str, Any]:
        """Answer with no hook.

        Args:
            _self: The session.
            _method: Unused.
            _params: Unused.

        Returns:
            An empty list.
        """
        return {"data": []}

    monkeypatch.setattr(codex.CodexChatSession, "_start", start)
    monkeypatch.setattr(codex.CodexChatSession, "_request", request)
    assert await codex.CodexChatSession("fake").list_hooks(tmp_path, {}) == []
    assert len(started) == 1
    assert not started[0].is_relative_to(tmp_path)


@pytest.mark.parametrize(
    ("typed", "text", "name"),
    [
        ("/deploy to staging", "$deploy to staging", "deploy"),
        ("/$review main", "$review main", "review"),
    ],
)
async def test_a_typed_skill_goes_as_a_skill(
    tmp_path: Path, fake_codex: Path, typed: str, text: str, name: str
) -> None:
    """Codex reads a skill from ``$name`` and knows no ``/name`` in a prompt; the skill can be new since the start.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        typed: The user's message.
        text: The text that Codex gets.
        name: The skill.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _skills_config(tmp_path, "deploy review", resume_id="thr_1"), prompt=typed)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    assert _sent(tmp_path, "turn/start")["input"] == [
        {"type": "text", "text": text, "text_elements": []},
        {"type": "skill", "name": name, "path": f"/skills/{name}/SKILL.md"},
    ]


@pytest.mark.parametrize("prompt", ["/vim now", "/usr/bin/env is missing"])
async def test_a_command_codex_does_not_have_is_text(tmp_path: Path, fake_codex: Path, prompt: str) -> None:
    """An unknown command and a path reach Codex as an ordinary message.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        prompt: The user's message.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _skills_config(tmp_path, "deploy"), prompt=prompt)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    assert _sent(tmp_path, "turn/start")["input"][0]["text"] == prompt


@pytest.mark.parametrize(
    ("typed", "target"),
    [
        ("/review", {"type": "uncommittedChanges"}),
        ("/review only the tests", {"type": "custom", "instructions": "only the tests"}),
    ],
)
async def test_review_runs_codex_own_review(
    tmp_path: Path, fake_codex: Path, typed: str, target: dict[str, Any]
) -> None:
    """``/review`` starts ``review/start`` with the chat's permissions, and its text shows once.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        typed: The user's message.
        target: What Codex reviews.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text"), prompt=typed)
    finally:
        await session.close()
    assert events == [TextDelta("Two bugs.", "final"), TurnCompleted("thr_1")]
    assert _sent(tmp_path, "review/start") == {"threadId": "thr_1", "target": target, "delivery": "inline"}
    permissions = codex.load_permissions(ChatMode.SUPERVISED)
    assert permissions.items() <= _sent(tmp_path, "thread/start").items()


@pytest.mark.parametrize("resume_id", [None, "thr_1"])
async def test_a_review_in_plan_mode_cannot_change_files(
    tmp_path: Path, fake_codex: Path, resume_id: str | None
) -> None:
    """``review/start`` takes no plan mode, so the thread of a planning chat loads read-only, also in full access.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        resume_id: The thread that the turn continues, if any.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS, interaction_mode="plan", resume_id=resume_id)
    try:
        await _run(session, config, prompt="/review fix it")
    finally:
        await session.close()
    loaded = _sent(tmp_path, "thread/resume" if resume_id else "thread/start")
    assert codex.load_permissions(ChatMode.SUPERVISED).items() <= loaded.items()
    # Full access answers Codex's own questions, so a command that asks to leave the sandbox must reach the user.
    assert session._mode is ChatMode.SUPERVISED


@pytest.mark.parametrize("mode", list(ChatMode))
async def test_a_plan_turn_asks_the_user_and_the_next_turn_has_the_chats_mode(
    tmp_path: Path, fake_codex: Path, mode: ChatMode
) -> None:
    """Full access answers Codex's questions itself, but not in a plan turn; the thread then gets its own mode back.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        mode: The chat's mode.
    """
    asked = []
    for interaction_mode, resume_id in (("plan", None), ("default", "thr_1")):
        session = codex.CodexChatSession(str(fake_codex))
        config = _config(tmp_path, "approval", mode, interaction_mode=interaction_mode, resume_id=resume_id)
        try:
            events = await _run(session, config, ApprovalDecision.DECLINE)
        finally:
            await session.close()
        asked.append(len([event for event in events if isinstance(event, ApprovalRequested)]))
    assert asked[0] == 2
    assert asked[1] == (0 if mode is ChatMode.FULL_ACCESS else 2)
    plan, normal = [m["params"] for m in _log(tmp_path) if m.get("method") == "turn/start"]
    assert codex.turn_permissions(ChatMode.SUPERVISED, {}).items() <= plan.items()
    assert codex.turn_permissions(mode, {}).items() <= normal.items()
    assert [turn["collaborationMode"]["mode"] for turn in (plan, normal)] == ["plan", "default"]
    assert codex.load_permissions(mode).items() <= _sent(tmp_path, "thread/resume").items()


@pytest.mark.parametrize("typed", ["/init", "/goal Ship it", "/deploy", "$deploy", "Look at this"])
async def test_a_message_in_plan_mode_cannot_change_files(tmp_path: Path, fake_codex: Path, typed: str) -> None:
    """Codex plans by instruction only, so each plan turn runs read-only, also in a chat with full access.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        typed: The user's message.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS, interaction_mode="plan")
    config.env["FAKE_CODEX_SKILLS"] = "deploy"
    try:
        await _run(session, config, prompt=typed)
    finally:
        await session.close()
    turn = _sent(tmp_path, "turn/start")
    assert turn["collaborationMode"]["mode"] == "plan"
    assert codex.turn_permissions(ChatMode.SUPERVISED, {}).items() <= turn.items()
    assert session._mode is ChatMode.SUPERVISED


async def test_init_sends_the_task_of_the_terminal_command(tmp_path: Path, fake_codex: Path) -> None:
    """``/init`` has no request in the protocol, so its task goes as a prompt with the user's words.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _config(tmp_path, "text"), prompt="/init name the test command")
    finally:
        await session.close()
    text = _sent(tmp_path, "turn/start")["input"][0]["text"]
    assert text.startswith("Generate a file named AGENTS.md")
    assert "If it does, do not overwrite or modify it." in text
    assert text.endswith("name the test command")


async def test_a_goal_with_a_file_gives_codex_the_file(tmp_path: Path, fake_codex: Path) -> None:
    """A file with ``/goal`` once turned the command into plain text for the model.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    note = tmp_path / "note.txt"
    note.write_text("x")
    session = codex.CodexChatSession(str(fake_codex))
    try:
        config = _config(tmp_path, "text", attachments=(Attachment(note, "note.txt", "text/plain"),))
        await _run(session, config, prompt="/goal Ship it")
    finally:
        await session.close()
    assert _sent(tmp_path, "thread/goal/set")["objective"] == "Ship it"
    assert str(note) in json.dumps(_sent(tmp_path, "turn/start")["input"])


@pytest.mark.parametrize(("resume_id", "method"), [("", "thread/start"), ("thr_1", "thread/resume")])
async def test_a_review_reads_the_command_note_in_the_thread(
    tmp_path: Path, fake_codex: Path, resume_id: str, method: str
) -> None:
    """``review/start`` has no field for the note, and its reviewer reads the thread's developer instructions.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        resume_id: The thread of the chat.
        method: The request that loads the thread.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "text", system_prompt="rules\n\nask GPT", command_note="ask GPT", resume_id=resume_id)
    try:
        await _run(session, config, prompt="/review with GPT")
    finally:
        await session.close()
    assert "ask GPT" in _sent(tmp_path, method)["developerInstructions"]
    assert _sent(tmp_path, "review/start")["target"] == {"type": "custom", "instructions": "with GPT"}


async def test_a_goal_turn_carries_the_command_note(tmp_path: Path, fake_codex: Path) -> None:
    """The model starts to work on a new goal, so it must know the tagged models."""
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _config(tmp_path, "text", command_note="ask GPT"), prompt="/goal Ship it with GPT")
    finally:
        await session.close()
    texts = [item["text"] for item in _sent(tmp_path, "turn/start")["input"]]
    assert "Ship it with GPT" in texts[0]
    assert texts[-1] == "ask GPT"


async def test_fork_and_rollback(tmp_path: Path, fake_codex: Path) -> None:
    """A fork copies the thread without turns, then rolls the fork back through paged history.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    config = _config(tmp_path, "text", resume_id="thr_old", fork=True, rollback_turns=3)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, config)
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_fork")
    fork = _sent(tmp_path, "thread/fork")
    assert (fork["threadId"], fork["excludeTurns"], fork["sandbox"]) == ("thr_old", True, "read-only")
    pages = [m["params"] for m in _log(tmp_path) if m.get("method") == "thread/turns/list"]
    assert [(page["cursor"], page["limit"]) for page in pages] == [(None, 3), ("c2", 1)]
    assert pages[0]["sortDirection"] == "desc"
    assert _sent(tmp_path, "thread/revert") == {"threadId": "thr_fork", "beforeTurnId": "t1"}
    assert _sent(tmp_path, "turn/start")["threadId"] == "thr_fork"


async def test_rollback_stops_on_repeated_cursor(tmp_path: Path, fake_codex: Path) -> None:
    """A history that repeats a cursor ends the turn with T3's error.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "loop", resume_id="thr_old", rollback_turns=1))
    finally:
        await session.close()
    assert events[-1].stop_reason == "error"
    assert "repeated a cursor" in (events[-1].error or "")
    assert (events[-1].resume_failed, events[-1].resume_id) == (True, None)


async def test_rollback_past_history_is_a_failed_resume(tmp_path: Path, fake_codex: Path) -> None:
    """Rolling back more turns than the thread has fails the resume and sends no prompt.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text", resume_id="thr_old", fork=True, rollback_turns=5))
    finally:
        await session.close()
    assert (events[-1].stop_reason, events[-1].resume_failed, events[-1].resume_id) == ("error", True, None)
    assert "fewer than 5 turns" in (events[-1].error or "")
    assert not [m for m in _log(tmp_path) if m.get("method") in ("thread/revert", "turn/start")]


@pytest.mark.parametrize(
    ("params", "identity"),
    [
        (
            {"serverName": "skynet", "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_name": "list_jobs"}},
            ("skynet", "list_jobs"),
        ),
        ({"serverName": "skynet", "_meta": {"tool_name": "list_jobs"}}, ("", "")),
        ({"serverName": "skynet", "message": "list_jobs", "tool_name": "list_jobs"}, ("", "")),
    ],
    ids=["tool-approval", "other-elicitation", "no-metadata"],
)
def test_a_codex_elicitation_names_the_mcp_tool_only_from_codex_metadata(
    params: dict[str, Any], identity: tuple[str, str]
) -> None:
    """Only Codex's own tool-call approval metadata names the MCP server and tool.

    Args:
        params: The elicitation params.
        identity: The expected server and tool.
    """
    assert codex._elicitation_tool(params) == identity


@pytest.mark.parametrize("effort", [*REASONING_EFFORTS, "ultra", "persistent"])
async def test_codex_gets_each_effort_that_its_list_can_offer(tmp_path: Path, fake_codex: Path, effort: str) -> None:
    """Each level of the request schema and each newer level of Codex reaches the turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        effort: The picked effort.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _config(tmp_path, "text", options=TurnOptions(effort=effort)))
    finally:
        await session.close()
    turn = _sent(tmp_path, "turn/start")
    assert turn["effort"] == effort
    assert turn["collaborationMode"]["settings"]["reasoning_effort"] == effort


async def test_an_effort_codex_does_not_take_is_left_out(tmp_path: Path, fake_codex: Path) -> None:
    """Claude Code's retired ``ultracode``, which an old chat can hold, is not sent.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _config(tmp_path, "text", options=TurnOptions(effort="ultracode")))
    finally:
        await session.close()
    turn = _sent(tmp_path, "turn/start")
    assert "effort" not in turn


@pytest.mark.parametrize("resume_id", [None, "thr_old"])
async def test_the_code_mode_switch_sets_one_key_of_the_thread(
    tmp_path: Path, fake_codex: Path, resume_id: str | None
) -> None:
    """The switch adds one key to a new and a resumed thread, and off sends the config of today.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        resume_id: The thread to resume, if any.
    """
    threads = []
    for code_mode in (False, True, False):
        session = codex.CodexChatSession(str(fake_codex))
        try:
            await _run(session, _config(tmp_path, "text", resume_id=resume_id, code_mode=code_mode))
        finally:
            await session.close()
        assert _log(tmp_path)[-1] is not None
        method = "thread/resume" if resume_id else "thread/start"
        threads.append([row for row in _log(tmp_path) if row.get("method") == method][-1]["params"])
    off, on, off_again = threads
    assert not [key for key in off["config"] if "code_mode" in key]
    assert on == {**off, "config": {**off["config"], "features.code_mode": True}}
    assert off_again == off
    starts = [row["argv"] for row in _log(tmp_path) if "argv" in row]
    assert starts == [starts[0]] * 3


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    ("scenario", "rows"),
    [
        (
            "text",
            [
                ToolStarted("c1", "commandExecution", "ls", {"command": "ls", "cwd": "/w"}, "command"),
                ToolFinished("c1", "a.txt", exit_code=0),
                ToolStarted(
                    "t1",
                    "list_runs",
                    "skynet: list_runs",
                    {"limit": 1},
                    "mcp_tool",
                    mcp_server="skynet",
                    mcp_tool="list_runs",
                ),
                ToolFinished("t1", "no runs"),
            ],
        ),
        (
            "approval",
            [
                ApprovalRequested(
                    "100",
                    "command",
                    "",
                    "rm x\ncwd /w",
                    {
                        "threadId": "thr_1",
                        "turnId": "turn_1",
                        "startedAtMs": 0,
                        "itemId": "c1",
                        "command": "rm x",
                        "cwd": "/w",
                        "reason": "clean up",
                    },
                    reason="clean up",
                ),
                ApprovalRequested(
                    "101",
                    "command",
                    "",
                    "rm x\ncwd /w",
                    {
                        "threadId": "thr_1",
                        "turnId": "turn_1",
                        "startedAtMs": 0,
                        "itemId": "c1",
                        "command": "rm x",
                        "cwd": "/w",
                        "reason": "clean up",
                    },
                    reason="clean up",
                ),
            ],
        ),
    ],
)
async def test_with_the_switch_off_a_codex_chat_is_the_same_as_before_the_switch(
    tmp_path: Path, fake_codex: Path, own: bool, scenario: str, rows: list[Any]
) -> None:
    """The expected values are those of the adapter before Skynet had the switch.

    Args:
        tmp_path: The test's temporary folder.
        fake_codex: The fake ``codex`` executable.
        own: Whether the user turned code mode on in Codex's own config.
        scenario: The fake's scenario.
        rows: The expected rows and approvals.
    """
    home = tmp_path / "codex-home"
    home.mkdir()
    settings = "[features]\ncode_mode = true\n" if own else ""
    (home / "config.toml").write_text(settings)
    config = _config(tmp_path, scenario)
    config.env["CODEX_HOME"] = str(home)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, config, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    [start] = [row for row in _log(tmp_path) if "argv" in row]
    assert start["argv"] == ["app-server", "-c", "thread_unload_delay_secs=0"]
    assert not [name for name in start["names"] if "CODE_MODE" in name]
    assert _sent(tmp_path, "thread/start") == {
        "cwd": str(tmp_path),
        "model": "gpt-a",
        "config": {
            "tools.update_plan.enabled": True,
            "mcp_optional_startup_grace_ms": 10000,
            "features.concurrent_reasoning_summaries": True,
            "mcp_servers.skynet": {
                "url": "http://127.0.0.1:9/mcp",
                "bearer_token_env_var": "SKYNET_MCP_TOKEN",
                "tool_timeout_sec": 3900,
            },
        },
        "threadSource": "user",
    }
    assert (home / "config.toml").read_text() == settings
    assert [event for event in events if isinstance(event, (ToolStarted, ToolFinished, ApprovalRequested))] == rows


def test_only_the_clis_with_a_known_code_mode_read_the_switch() -> None:
    """Every other CLI's module never reads the switch, so its start cannot depend on it."""
    folder = Path(codex.__file__).parent
    readers = {path.stem for path in folder.glob("*.py") if "config.code_mode" in path.read_text(encoding="utf-8")}
    assert readers == {"claude", "codex", "opencode", "pi"}


@pytest.fixture
async def ends() -> AsyncIterator[list[BackgroundEnded]]:
    """Collect the ends that a kept Codex reports, and leave no kept CLI behind.

    Yields:
        The ends, in order.
    """
    yield []
    kept_clis.kill_all()
    kept_clis.sign_outs.clear()
    await asyncio.gather(*kept_clis.closing, return_exceptions=True)


async def _keep(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], scenario: str = "background", **extra: Any
) -> list[Any]:
    """Run one turn of a chat that may keep its CLI, and close it as the turn runner does.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: Gets the ends that come after the turn.
        scenario: The fake's scenario.
        **extra: Other ``SessionConfig`` fields.

    Returns:
        The turn's events.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, scenario, keep_alive=True, on_background_end=ends.extend, **extra)
    try:
        return await _run(session, config)
    finally:
        await session.close()
        await session.close()


async def _until(check: Callable[[], bool]) -> None:
    """Wait until a check passes.

    Args:
        check: The check.
    """
    deadline = time.monotonic() + 10
    while not check():
        assert time.monotonic() < deadline, "the wait took too long"
        await asyncio.sleep(0.02)


def _next(tmp_path: Path, word: str) -> None:
    """Tell the fake what happens after the reply.

    Args:
        tmp_path: The test's folder.
        word: The exit code of the command, or ``die``, ``turn`` or ``ask``.
    """
    ready = tmp_path / "next"
    ready.write_text(word)
    ready.rename(tmp_path / "log.jsonl.next")


def _alive(pid: int) -> bool:
    """Tell whether a process runs.

    Args:
        pid: The process.

    Returns:
        Whether it runs.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize(("code", "outcome"), [(0, "completed"), (3, "failed")])
async def test_open_command_goes_on_after_the_reply(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], code: int, outcome: Any
) -> None:
    """A command that is open at the end of the reply runs on, and its real end reaches the chat.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        code: The command's exit code.
        outcome: The expected outcome.
    """
    events = await _keep(tmp_path, fake_codex, ends)
    assert events[-2:] == [ToolFinished("c1", "one\n", False, background=True), TurnCompleted("thr_1")]
    assert kept_clis.running_background_calls("thr_1") == {"c1"}
    entry = kept_clis.kept["thr_1"]
    assert entry.proc.returncode is None
    assert not ends

    _next(tmp_path, str(code))
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("c1", outcome, exit_code=code, output="one\ntwo\n", title="npm run dev")]
    # Nothing is left to wait for, so the process ends too.
    await _until(lambda: entry.proc.returncode is not None)
    assert not kept_clis.kept
    child = next(m["child"] for m in _log(tmp_path) if "child" in m)
    await _until(lambda: not _alive(child))


@pytest.mark.parametrize("dies", [False, True])
async def test_a_command_that_ends_right_behind_the_reply_is_not_lost(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], dies: bool
) -> None:
    """The last open command ends before the turn reads the reply's end, so the turn itself streams the real end.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        dies: Whether Codex stops right after that.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "background", keep_alive=True, on_background_end=ends.extend)
    events = []
    try:
        async for event in session.run_turn(config, "hi"):
            events.append(event)
            if isinstance(event, ToolStarted):
                _next(tmp_path, "0")
                await _until(lambda: not session._commands)
                if dies:
                    session._events.put_nowait(codex._EOF)
    finally:
        await session.close()
    assert events[-2:] == [ToolFinished("c1", "one\ntwo\n", False, exit_code=0), TurnCompleted("thr_1")]
    assert not ends
    assert not kept_clis.kept


async def test_a_command_that_ends_before_the_watcher_starts_is_reported(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """The command ends between the reply and the close that keeps Codex; the watcher still reads that end.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "background", keep_alive=True, on_background_end=ends.extend)
    events = await _run(session, config)
    assert ToolFinished("c1", "one\n", False, background=True) in events
    _next(tmp_path, "0")
    await _until(lambda: not session._commands)
    await session.close()
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("c1", "completed", exit_code=0, output="one\ntwo\n", title="npm run dev")]
    await _until(lambda: not kept_clis.kept)


async def test_open_subagent_goes_on_after_the_reply(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """A subagent that is open at the end of the reply runs on, and its report reaches the chat.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    events = await _keep(tmp_path, fake_codex, ends, "background_agent")
    assert events[-2] == ToolFinished("s1", "", False, background=True)
    _next(tmp_path, "0")
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("s1", "completed", report="all green", title="check tests")]
    await _until(lambda: not kept_clis.kept)


_CHILD_ROW = ToolStarted("cc", "commandExecution", "pytest", {"command": "pytest", "cwd": "/w"}, "command", "s1")


@pytest.mark.parametrize("scenario", ["background_agent_late", "background_agent_early"])
async def test_a_subagents_command_at_the_edge_of_what_codex_tells_has_a_row_and_a_stop(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], scenario: str
) -> None:
    """A subagent's command gets a row right behind the reply, and before Codex names the subagent's thread.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        scenario: When the command starts.
    """
    events = await _keep(tmp_path, fake_codex, ends, scenario)
    assert events.count(_CHILD_ROW) == 1
    handed = ToolFinished("cc", "", False, background=True)
    assert events.index(_CHILD_ROW) < events.index(handed)
    assert kept_clis.running_background_calls("thr_1") == {"s1", "cc"}
    _next(tmp_path, "0")
    await _until(lambda: bool(ends))
    # The subagent is over, and its command goes on until its own end.
    assert kept_clis.running_background_calls("thr_1") == {"cc"}
    assert await kept_clis.stop_background_call("thr_1", "cc") == "cancelled"
    await _until(lambda: not kept_clis.kept)
    assert [(end.call_id, end.outcome) for end in ends] == [("s1", "completed"), ("cc", "cancelled")]


async def test_a_subagents_command_that_starts_and_ends_right_behind_the_reply(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """The turn streams both the row and its real end.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    events = await _keep(tmp_path, fake_codex, ends, "background_agent_late_end")
    assert events[-4:] == [
        _CHILD_ROW,
        ToolFinished("cc", "ok", False, exit_code=0),
        ToolFinished("s1", "", False, background=True),
        TurnCompleted("thr_1"),
    ]
    assert kept_clis.running_background_calls("thr_1") == {"s1"}


async def test_a_main_command_that_starts_right_behind_the_reply_has_a_row(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """The main thread's late command goes on as one with a row, also with no other open work.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    events = await _keep(tmp_path, fake_codex, ends, "background_late")
    assert [event.call_id for event in events if isinstance(event, ToolStarted)] == ["c1"]
    assert events[-2:] == [ToolFinished("c1", "", False, background=True), TurnCompleted("thr_1")]
    assert await kept_clis.stop_background_call("thr_1", "c1") == "cancelled"


async def test_a_command_that_a_kept_subagent_leaves_is_told_as_lost(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """A command from after the reply has no row, so Codex does not stay up for it, and the chat hears that.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends, "background_agent")
    _next(tmp_path, "command")
    await _until(lambda: len(ends) == 2)
    assert ends == [
        BackgroundEnded("s1", "completed", report="server is up", title="check tests"),
        BackgroundEnded("cc", "lost", "cli_closed", title="pytest"),
    ]
    assert not kept_clis.kept


async def test_a_command_that_a_kept_subagent_waits_for_is_not_told(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """The working subagent hears the end itself, so only its report reaches the chat.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends, "background_agent")
    _next(tmp_path, "short command")
    await _until(lambda: not kept_clis.kept)
    assert ends == [BackgroundEnded("s1", "completed", report="all green", title="check tests")]


@pytest.mark.parametrize(
    ("scenario", "rows"),
    [
        ("background_agent_resumed", [("s1", "check tests"), ("ct2", "now fix it")]),
        ("background_agent_resumed_old_state", [("s1", "check tests"), ("ct2", "now fix it")]),
        ("background_known_agent", [("ct2", "now fix it")]),
    ],
)
@pytest.mark.parametrize("stops", [False, True])
async def test_a_subagent_that_got_more_input_goes_on_after_the_reply(
    tmp_path: Path,
    fake_codex: Path,
    ends: list[BackgroundEnded],
    scenario: str,
    rows: list[tuple[str, str]],
    stops: bool,
) -> None:
    """New input to an ended subagent, also one of an earlier process, opens a row that has its own end and Stop.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        scenario: Whether this turn spawned the subagent.
        rows: The call and the task of each subagent row, in order.
        stops: Whether the user stops it.
    """
    events = await _keep(tmp_path, fake_codex, ends, scenario)
    started = [event for event in events if isinstance(event, ToolStarted)]
    assert [(event.call_id, event.title) for event in started] == rows
    assert [event.input["prompt"] for event in started] == [task for _, task in rows]
    assert events[-2] == ToolFinished("ct2", "", False, background=True)
    assert kept_clis.running_background_calls("thr_1") == {"ct2"}
    if stops:
        assert await kept_clis.stop_background_call("thr_1", "ct2") == "cancelled"
        assert _sent(tmp_path, "turn/interrupt") == {"threadId": "thr_child", "turnId": "ct2"}
    else:
        _next(tmp_path, "0")
    await _until(lambda: bool(ends))
    outcome, report = ("cancelled", "") if stops else ("completed", "all green")
    assert ends == [BackgroundEnded("ct2", outcome, report=report, title="now fix it")]


async def test_a_closed_subagent_ends_its_newest_task(tmp_path: Path, fake_codex: Path) -> None:
    """A closed thread runs no turn, so that state ends the row although no turn end came.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
    """
    events = await _run(codex.CodexChatSession(str(fake_codex)), _config(tmp_path, "background_agent_resumed_closed"))
    ended = [event for event in events if isinstance(event, ToolFinished) and event.call_id == "ct2"]
    assert ended == [ToolFinished("ct2", "", False)]


async def test_a_command_with_no_process_id_shows_no_stop(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """Codex cannot stop such a command alone, so its row says so, and it is lost with the last work that has a Stop.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    events = await _keep(tmp_path, fake_codex, ends, "background_agent_no_process")
    handed = {event.call_id: event.stoppable for event in events if isinstance(event, ToolFinished)}
    assert handed == {"cc": False, "s1": True}
    _next(tmp_path, "0")
    await _until(lambda: len(ends) == 2)
    assert [(end.call_id, end.outcome) for end in ends] == [("s1", "completed"), ("cc", "lost")]


@pytest.mark.parametrize(("scenario", "call"), [("background", "c1"), ("background_agent", "s1")])
async def test_stop_after_the_reply(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], scenario: str, call: str
) -> None:
    """Stop ends one open command or subagent of a kept Codex, and only a real end counts as stopped.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        scenario: The fake's scenario.
        call: The open call.
    """
    await _keep(tmp_path, fake_codex, ends, scenario)
    assert await kept_clis.stop_background_call("thr_1", "other") is None
    assert await kept_clis.stop_background_call("thr_1", call) == "cancelled"
    await _until(lambda: bool(ends))
    assert [(end.call_id, end.outcome) for end in ends] == [(call, "cancelled")]


async def test_refused_stop_leaves_the_command_running(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """A Stop that Codex refuses is not a stop, and a later failure is not called one.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends, "background_refuses")
    assert await kept_clis.stop_background_call("thr_1", "c1") is None
    assert kept_clis.running_background_calls("thr_1") == {"c1"}
    _next(tmp_path, "3")
    await _until(lambda: bool(ends))
    assert ends[0].outcome == "failed"


async def test_stop_subagent_in_the_turn(tmp_path: Path, fake_codex: Path) -> None:
    """A subagent stops alone while the main turn goes on.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
    """
    session = codex.CodexChatSession(str(fake_codex))
    outcomes = []
    try:
        async for event in session.run_turn(_config(tmp_path, "background_agent"), "hi"):
            if isinstance(event, ToolStarted):
                await _until(lambda: "thr_child" in session._children)
                outcomes = [await session.stop_subagent("x"), await session.stop_subagent("s1")]
    finally:
        await session.close()
    assert outcomes == [None, "cancelled"]
    assert _sent(tmp_path, "turn/interrupt") == {"threadId": "thr_child", "turnId": "ct"}


@pytest.mark.parametrize("word", ["die", "turn"])
async def test_kept_codex_that_ends_loses_its_work(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], word: str
) -> None:
    """A dead Codex, or one that starts a turn by itself, leaves its open work as lost.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        word: What the fake does after the reply.
    """
    await _keep(tmp_path, fake_codex, ends)
    entry = kept_clis.kept["thr_1"]
    _next(tmp_path, word)
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("c1", "lost", "cli_closed", title="npm run dev")]
    assert not kept_clis.kept
    await _until(lambda: entry.proc.returncode is not None)
    child = next(m["child"] for m in _log(tmp_path) if "child" in m)
    await _until(lambda: not _alive(child))


async def test_kept_codex_gets_no_approval(tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]) -> None:
    """Nobody can answer a kept Codex, so an approval that it asks for is declined.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends)
    _next(tmp_path, "ask")
    await _until(lambda: 400 in _answers(tmp_path))
    assert _answers(tmp_path)[400] == {"decision": "decline"}
    assert kept_clis.running_background_calls("thr_1") == {"c1"}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [({}, "next_message"), ({"mode": ChatMode.FULL_ACCESS}, "next_message"), ({"rollback_turns": 1}, "chat_rewound")],
)
async def test_next_turn_ends_the_kept_codex_first(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], changes: dict[str, Any], reason: str
) -> None:
    """A thread has one writer, so the kept process is gone before the next turn opens the thread.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        changes: What the next turn changes.
        reason: Why the work is lost.
    """
    await _keep(tmp_path, fake_codex, ends)
    entry = kept_clis.kept["thr_1"]
    session = codex.CodexChatSession(str(fake_codex))
    try:
        events = await _run(session, _config(tmp_path, "text", resume_id="thr_1", **changes))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1")
    assert ends == [BackgroundEnded("c1", "lost", reason, title="npm run dev")]
    assert entry.proc.returncode is not None
    methods = [m.get("method") for m in _log(tmp_path)]
    assert methods.index("thread/backgroundTerminals/clean") < methods.index("thread/resume")


async def test_fork_leaves_the_kept_codex_of_the_source_chat(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """A fork copies the thread, so the source chat's work goes on.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends)
    session = codex.CodexChatSession(str(fake_codex))
    try:
        await _run(session, _config(tmp_path, "text", resume_id="thr_1", fork=True))
    finally:
        await session.close()
    assert kept_clis.running_background_calls("thr_1") == {"c1"}
    assert not ends


async def test_the_time_limit_of_a_kept_codex_is_the_one_of_open_work(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kept Codex always has open work, so it gets the long limit and not the one of an idle CLI.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        monkeypatch: Sets the limits.
    """
    monkeypatch.setattr(kept_clis, "IDLE_SECONDS", 0.0)
    await _keep(tmp_path, fake_codex, ends)
    entry = kept_clis.kept["thr_1"]
    assert entry.limit == kept_clis.TASK_SECONDS
    await asyncio.sleep(0.05)
    assert kept_clis.kept["thr_1"] is entry
    monkeypatch.setattr(kept_clis, "TASK_SECONDS", 0.1)
    kept_clis.set_limit("thr_1", entry)
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("c1", "lost", "time_limit", title="npm run dev")]
    await _until(lambda: entry.proc.returncode is not None)


async def test_the_cap_ends_a_working_codex_last(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle CLI goes first though a Codex with open work is older; with no idle CLI the oldest goes.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        monkeypatch: Sets the cap.
    """
    monkeypatch.setattr(kept_clis, "LIMIT", 2)
    await _keep(tmp_path, fake_codex, ends)
    await _keep(tmp_path, fake_codex, ends, resume_id="thr_2")
    # Codex ends an idle process by itself, so this one stands for an idle CLI of another provider.
    idle = kept_clis.kept["thr_2"]
    assert idle.watcher is not None
    idle.watcher.cancel()
    idle.open_tasks.clear()
    await _keep(tmp_path, fake_codex, ends, resume_id="thr_3")
    assert list(kept_clis.kept) == ["thr_1", "thr_3"]
    assert not ends
    await _keep(tmp_path, fake_codex, ends, resume_id="thr_4")
    assert list(kept_clis.kept) == ["thr_3", "thr_4"]
    await _until(lambda: bool(ends))
    assert ends == [BackgroundEnded("c1", "lost", "too_many", title="npm run dev")]


async def test_an_update_leaves_a_working_codex_until_its_work_ends(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """The chat gets the real end of the work, and then the old binary is gone.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends)
    entry = kept_clis.kept["thr_1"]
    await kept_clis.retire_provider("codex-cli")
    assert kept_clis.kept["thr_1"] is entry
    _next(tmp_path, "0")
    await _until(lambda: bool(ends))
    assert [(end.call_id, end.outcome) for end in ends] == [("c1", "completed")]
    await _until(lambda: not kept_clis.kept and entry.proc.returncode is not None)


async def test_a_deleted_chat_stops_its_kept_codex(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """Nobody hears of the end, because the chat is gone.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    await _keep(tmp_path, fake_codex, ends)
    entry = kept_clis.kept["thr_1"]
    kept_clis.end_session("thr_1")
    assert not kept_clis.kept
    await _until(lambda: entry.proc.returncode is not None)
    child = next(m["child"] for m in _log(tmp_path) if "child" in m)
    await _until(lambda: not _alive(child))
    assert not ends


@pytest.mark.parametrize("scenario", ["text", "background_in_turn", "background_goal"])
async def test_codex_with_nothing_to_wait_for_is_not_kept(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded], scenario: str
) -> None:
    """Codex closes with its turn when no work is open, or when an active goal could start a paid turn.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        scenario: The fake's scenario.
    """
    events = await _keep(tmp_path, fake_codex, ends, scenario)
    assert not kept_clis.kept
    assert not any(isinstance(event, ToolFinished) and event.background for event in events)


async def test_interrupted_codex_is_not_kept(tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]) -> None:
    """Stop all ends the turn's CLI with its open work.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "background_open", keep_alive=True, on_background_end=ends.extend)
    events = []
    try:
        async for event in session.run_turn(config, "hi"):
            events.append(event)
            if isinstance(event, ToolOutputDelta):
                await session.interrupt()
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("thr_1", "interrupted")
    assert not kept_clis.kept


async def test_sign_out_during_the_turn_keeps_no_codex(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded]
) -> None:
    """A Codex that started before a sign-out may hold the old login, so it closes with its turn.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
    """
    session = codex.CodexChatSession(str(fake_codex))
    config = _config(tmp_path, "background", keep_alive=True, on_background_end=ends.extend)
    async for _ in session.run_turn(config, "hi"):
        pass
    await kept_clis.stop_provider("codex-cli")
    await session.close()
    assert not kept_clis.kept
    assert ends == [BackgroundEnded("c1", "lost", "signed_out", title="npm run dev")]


async def test_the_model_list_of_a_paused_account_stays_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat keeps a paused account, so its model list does not become the default's."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work, team = (cli_accounts.add("codex-cli").id for _ in range(2))
    cli_accounts.reorder("codex-cli", [team, cli_accounts.FIRST, work])
    pause("codex-cli", work)
    assert Path(cli_accounts.listing_env("codex-cli", work)["CODEX_HOME"]).name == work


@pytest.mark.parametrize("added", [True, False])
async def test_a_sign_out_ends_only_the_codex_of_its_account(
    tmp_path: Path, fake_codex: Path, ends: list[BackgroundEnded | Notice], added: bool
) -> None:
    """The Codex of another account goes on with its background work.

    Args:
        tmp_path: The test's folder.
        fake_codex: The fake ``codex`` executable.
        ends: The ends after the turn.
        added: Whether the chat's own account signs out, or the first one.
    """
    home = tmp_path / "added"
    home.mkdir()
    config = _config(tmp_path, "background", keep_alive=True, on_background_end=ends.extend)
    config.env["CODEX_HOME"] = str(home)
    session = codex.CodexChatSession(str(fake_codex))
    async for _ in session.run_turn(config, "hi"):
        pass
    await session.close()
    [entry] = kept_clis.kept.values()
    assert entry.account == str(home)
    await kept_clis.stop_provider("codex-cli", str(home) if added else "")
    assert list(kept_clis.kept.values()) == ([] if added else [entry])
    lost = [BackgroundEnded("c1", "lost", "signed_out", title="npm run dev")]
    if added:
        await _until(lambda: bool(ends))
    assert ends == (lost if added else [])


async def test_a_cancel_that_comes_with_the_answer_ends_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel in the same loop step as the answer still cancels the request.

    Args:
        monkeypatch: Replaces the write to the CLI.
    """
    session = codex.CodexChatSession()
    monkeypatch.setattr(session, "_send", AsyncMock())
    request = asyncio.create_task(session._request("initialize", {}))
    await asyncio.sleep(0)
    (waiter,) = session._waiters.values()
    waiter.set_result({})
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


@pytest.mark.parametrize("steps", range(4))
async def test_a_cancel_that_comes_with_an_event_ends_the_watcher(steps: int) -> None:
    """A cancel ends the watcher of a kept CLI, also while the watcher takes an event.

    Args:
        steps: The loop steps between the event and the cancel.
    """
    provider = codex.CodexChatSession()
    provider._handed = {"c1": True}
    entry: Any = SimpleNamespace(open_tasks={"c1"}, proc=SimpleNamespace(returncode=None))
    watcher = asyncio.create_task(provider._watch("t1", entry))
    await asyncio.sleep(0.01)
    provider._events.put_nowait(object())
    for _ in range(steps):
        await asyncio.sleep(0)
    watcher.cancel()
    await asyncio.wait({watcher}, timeout=0.2)
    ended = watcher.cancelled()
    watcher.cancel()
    assert ended


def test_service_tiers_are_one_option_of_the_model() -> None:
    """The standard tier is first, and an old Codex that names only ids gets the same picker."""
    tiers = [{"id": "fast", "name": "Fast", "description": "1.5x"}, {"id": "ultrafast", "name": "Ultrafast"}]
    (option,) = codex._tier_options({"serviceTiers": tiers, "defaultServiceTier": "fast"})
    assert option.row() == {
        "id": "service_tier",
        "label": "Speed",
        "description": "",
        "type": "select",
        "choices": [
            {"id": "default", "label": "Standard", "description": ""},
            {"id": "fast", "label": "Fast", "description": "1.5x"},
            {"id": "ultrafast", "label": "Ultrafast", "description": "Even faster, more expensive"},
        ],
        "default": "fast",
    }
    (old,) = codex._tier_options({"additionalSpeedTiers": ["fast"]})
    assert [choice.id for choice in old.choices] == ["default", "fast"]
    assert old.default == "default"
    assert codex._tier_options({}) == ()


def test_a_picked_tier_wins_over_fast_mode() -> None:
    """Without a pick, the fast switch works as before."""
    assert codex._service_tier(TurnOptions(fast_mode=True, model_options=(("service_tier", "default"),))) == "default"
    assert codex._service_tier(TurnOptions(fast_mode=True)) == "fast"
    assert codex._service_tier(TurnOptions()) is None


async def test_the_thread_gets_the_title_of_the_chat_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A thread that has the name already, an ephemeral thread and a chat with no title send no rename.

    Args:
        tmp_path: The turn's folder.
        monkeypatch: Replaces the request to the app-server.
    """
    session = codex.CodexChatSession()
    session._thread_id = "thr_1"
    sent: list[tuple[str, Any]] = []

    async def request(method: str, params: Any, _wait: float = 0) -> None:
        """Note a request.

        Args:
            method: The method.
            params: The params.
        """
        sent.append((method, params))

    monkeypatch.setattr(session, "_request", request)
    config = replace(_config(tmp_path, "text"), title="Fix the build")
    await session._name_thread(replace(config, title=""))
    await session._name_thread(replace(config, launcher=tmp_path))
    assert sent == []
    await session._name_thread(config)
    await session._name_thread(config)
    assert sent == [("thread/name/set", {"threadId": "thr_1", "name": "Fix the build"})]


async def test_an_mcp_server_that_needs_a_sign_in_names_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a plain server name reaches the command, because the user runs it in a shell.

    Args:
        monkeypatch: Replaces the event sink.
    """
    session = codex.CodexChatSession()
    notices: list[Any] = []
    monkeypatch.setattr(session, "_emit", notices.append)
    session._thread_id = "thr_1"
    for name in ("linear", "a; rm -rf x"):
        params = {"threadId": "thr_1", "name": name, "status": "failed", "failureReason": "reauthenticationRequired"}
        session._on_notification("mcpServer/startupStatus/updated", params)
    assert [notice.message for notice in notices] == [
        "MCP server linear failed to start. Run `codex mcp login linear`.",
        "MCP server a; rm -rf x failed to start.",
    ]
