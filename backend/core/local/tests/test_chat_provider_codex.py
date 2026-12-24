"""Tests for the ``codex app-server`` chat provider, against a fake app-server that speaks Codex's wire format."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local import cli_accounts
from core.local.chat_providers import codex
from core.local.chat_providers.base import (
    PROVIDER_CAPABILITIES,
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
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

# The fake replays the app-server's JSON lines as T3's generated schema and a live
# codex-cli 0.177.4 session show them: no "jsonrpc" field, integer ids.
_FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time

    log = open(os.environ["FAKE_CODEX_LOG"], "a")
    scenario = os.environ.get("FAKE_CODEX_SCENARIO", "text")
    log.write(json.dumps({"argv": sys.argv[1:], "token": os.environ.get("SKYNET_MCP_TOKEN"),
                          "secret": os.environ.get("OPENAI_API_KEY")}) + "\\n")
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
                "totalTokens": 10, "inputTokens": 6, "cachedInputTokens": 2, "outputTokens": 4,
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

    def handle(message):
        global T, GOAL
        method, rpc_id = message.get("method"), message.get("id")
        if method == "initialize":
            send({"id": rpc_id, "result": {"userAgent": "fake/0.177.4", "platformOs": "macos"}})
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
        elif method == "turn/steer":
            if scenario == "steer":
                send({"id": rpc_id, "result": {"turnId": U}})
                done()
            else:
                send({"id": rpc_id, "error": {"code": -32600, "message": "no active turn"}})
        elif method in ("thread/start", "thread/resume"):
            T = message["params"].get("threadId", T)
            send({"id": rpc_id, "result": {"thread": {"id": T}, "model": "gpt-a"}})
        elif method == "turn/start":
            send({"id": rpc_id, "result": {"turn": {"id": U, "status": "inProgress", "items": []}}})
            run_scenario()
        elif method == "turn/interrupt":
            send({"id": rpc_id, "result": {}})
            done("interrupted")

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
    assert turn["summary"] == "auto"
    assert turn["collaborationMode"] == {"mode": "default", "settings": {"model": "gpt-a"}}
    assert "effort" not in turn
    assert "serviceTier" not in turn
    thread = _sent(tmp_path, "thread/start")
    assert thread["config"]["mcp_servers.skynet"] == {
        "url": "http://127.0.0.1:9/mcp",
        "bearer_token_env_var": "SKYNET_MCP_TOKEN",
        "tool_timeout_sec": 3900,
    }
    assert thread["developerInstructions"] == "Be brief."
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

    async def stop_after_thread(config: SessionConfig) -> None:
        """Take the user's Stop while the setup runs.

        Args:
            config: The session config.
        """
        await ensure_thread(config)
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


@pytest.mark.parametrize(
    ("decision", "wire", "asked"),
    [
        (ApprovalDecision.ACCEPT, ["accept", "accept"], 2),
        (ApprovalDecision.ACCEPT_FOR_SESSION, ["acceptForSession", "acceptForSession"], 1),
        (ApprovalDecision.DECLINE, ["decline", "decline"], 2),
        (ApprovalDecision.CANCEL, ["cancel"], 1),
    ],
)
async def test_command_approval_round_trip(
    tmp_path: Path, fake_codex: Path, decision: ApprovalDecision, wire: list[str], asked: int
) -> None:
    """Each decision reaches Codex as T3 sends it; accept-for-session answers the next ask; cancel interrupts.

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
    work, team = (cli_accounts.add("codex-cli", name).id for name in ("Work", "Team"))
    cli_accounts.update("codex-cli", team, default=True)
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


def test_capabilities() -> None:
    """The factory declares every optional feature this module implements, and only known ones."""
    assert codex.PROVIDER.capabilities == {
        "attachments",
        "effort",
        "fast_mode",
        "fork",
        "interrupt",
        "plan_mode",
        "rollback",
        "steer",
        "tool_search",
        "user_input",
    }
    assert codex.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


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
                await session.respond_input("nope", {"q1": ["A"]})
                await session.respond_input(event.request_id, {"q1": ["A"], "question-2": ["Bo"], "zz": ["x"]})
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
    assert codex.goal_command("/goal x", (Attachment(tmp_path, "a", "text/plain"),)) is None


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


async def test_an_effort_codex_does_not_take_is_left_out(tmp_path: Path, fake_codex: Path) -> None:
    """A saved effort that Codex does not name, such as ``ultracode``, is not sent.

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


async def test_the_model_list_of_a_paused_account_stays_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat keeps a paused account, so its model list does not become the default's."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    work, team = (cli_accounts.add("codex-cli", name).id for name in ("Work", "Team"))
    cli_accounts.update("codex-cli", team, default=True)
    cli_accounts.update("codex-cli", work, paused=True)
    assert Path(cli_accounts.listing_env("codex-cli", work)["CODEX_HOME"]).name == work
