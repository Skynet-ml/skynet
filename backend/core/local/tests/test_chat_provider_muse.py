"""Tests for the ``muse serve`` chat provider, against a fake Muse host that speaks MSP over stdio."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
import time
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.local.chat_providers import muse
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
    PlanStep,
    PlanUpdated,
    ReasoningDelta,
    SessionConfig,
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

# The fake replays Muse Code 1.5.0's MSP lines (msp.d.ts and a live `muse serve` handshake).
_FAKE = textwrap.dedent(
    """
    import json, os, subprocess, sys

    log = open(os.environ["FAKE_MUSE_LOG"], "a")
    scenario = os.environ.get("FAKE_MUSE_SCENARIO", "text")
    log.write(json.dumps({"argv": sys.argv[1:], "update": os.environ.get("MUSE_NO_AUTO_UPDATE"),
                          "secret": os.environ.get("OPENAI_API_KEY")}) + "\\n")
    log.flush()
    state = {"session": None, "turn": None, "decides": 0}

    def send(message):
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\\n")
        sys.stdout.flush()

    def note(method, **params):
        send({"method": method, "params": {"sessionId": state["session"], **params}})

    def read():
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        message = json.loads(line)
        log.write(json.dumps(message) + "\\n")
        log.flush()
        return message

    def item(method, item_id, kind, status="inProgress", **fields):
        note(method, item={"itemId": item_id, "kind": kind, "status": status, "revision": 1,
                           "turnId": state["turn"], **fields})

    def done(terminal="completed", **extra):
        note("turn/completed", turnId=state["turn"], terminal=terminal, **extra)

    CHOICES = [
        {"choiceId": "c-once", "label": "Yes", "decision": "approved", "scope": "once"},
        {"choiceId": "c-amend", "label": "Always here", "decision": "approvedPolicyAmendment", "scope": "session"},
        {"choiceId": "c-session", "label": "Yes for session", "decision": "approvedForSession", "scope": "session"},
        {"choiceId": "c-deny", "label": "No", "decision": "denied", "scope": "once"},
        {"choiceId": "c-abort", "label": "Stop", "decision": "abort", "scope": "once"},
    ]

    def run_turn():
        if scenario == "text":
            note("turn/started", turnId=state["turn"])
            note("item/delta", itemId="other", delta="ignored")
            item("item/started", "r1", "reasoning")
            note("item/delta", itemId="r1", field="summary.0", delta="think")
            item("item/completed", "r1", "reasoning", "completed", summary=["think"])
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="Hel")
            note("item/delta", itemId="m1", delta="lo")
            item("item/completed", "m1", "agentMessage", "completed", text="Hello!")
            item("item/started", "t1", "toolCall", tool="shell", args='{"command": "ls"}')
            note("item/delta", itemId="t1", field="output", delta="a.txt")
            item("item/completed", "t1", "toolCall", "completed", tool="shell", args='{"command": "ls"}')
            item("item/started", "t2", "toolCall", tool="mcp__skynet__list_runs", args="not json")
            item("item/completed", "t2", "toolCall", "failed", tool="mcp__skynet__list_runs",
                 failureReason="denied")
            note("item/started", item={"itemId": "x", "kind": "agentMessage", "status": "inProgress",
                                       "revision": 1, "turnId": "another-turn", "text": "no"})
            done()
        elif scenario == "cut":
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="ok \\ud83d")
            item("item/completed", "m1", "agentMessage", "completed", text="ok \\U0001f600 the rest")
            done()
        elif scenario == "approval":
            send({"id": "srv-1", "method": "approval/request", "params": {}})
            note("approval/requested", approvalId="a1", turnId=state["turn"], itemId="t1", toolName="shell",
                 rawArgs='{"command": "rm x"}', currentRequirementId="req-1", availableChoices=CHOICES,
                 subject={"kind": "shell", "command": "rm x"})
        elif scenario == "narrow":
            note("approval/requested", approvalId="a1", turnId=state["turn"], toolName="shell", rawArgs="{}",
                 currentRequirementId="req-1", availableChoices=[CHOICES[0], CHOICES[3]],
                 subject={"kind": "shell", "command": "rm x"})
        elif scenario in ("child", "child-fail"):
            note("approval/requested", approvalId="a1", turnId="child-run", toolName="shell", rawArgs="{}",
                 currentRequirementId="req-1", availableChoices=CHOICES, subagentOrigin={"runId": "child-run"},
                 subject={"kind": "shell", "command": "rm x"})
        elif scenario == "resumefail":
            done()
        elif scenario == "contextfirst":
            note("session/contextUsage", usedTokens=120, windowTokens=1000)
            done()
        elif scenario == "kinds":
            for approval_id, subject in (("r", {"kind": "fileAccess", "access": "read", "path": "a"}),
                                         ("w", {"kind": "fileAccess", "access": "write", "path": "b"}),
                                         ("n", {"kind": "network", "host": "x"})):
                note("approval/requested", approvalId=approval_id, turnId=state["turn"], toolName="tool",
                     rawArgs="{}", currentRequirementId="q", availableChoices=CHOICES[:1], subject=subject)
            done()
        elif scenario == "question":
            note("userInput/requested", userInputId="u1", turnId=state["turn"], questions=[
                {"id": "q1", "header": "Pick", "question": "Which?",
                 "options": [{"label": "A", "description": "first"}, {"label": "B"}],
                 "selection": {"mode": "single"}},
                {"id": "q2", "question": "Tags?", "options": [{"label": "x"}, {"label": "y"}],
                 "selection": {"mode": "multiple"}}])
        elif scenario == "steer":
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="working")
        elif scenario == "joined":
            note("turn/started", turnId="held")
            note("item/started", item={"itemId": "h1", "kind": "agentMessage", "status": "inProgress",
                                       "revision": 1, "turnId": "held"})
            note("item/delta", turnId="held", itemId="h1", delta="early ")
            note("turn/completed", turnId="held", terminal="completed")
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="late")
        elif scenario == "features":
            turn = state["turn"]
            note("session/tokenUsage", turnId=turn, promptTokens=5, usage={
                "inputTokens": 10, "outputTokens": 3, "cachedTokens": 2, "reasoningTokens": 1,
                "cacheReadTokens": 4})
            note("session/contextUsage", usedTokens=100, windowTokens=1000)
            note("session/todoListChanged", turnId=turn, items=[
                {"text": "a", "status": "completed"}, {"text": "b", "status": "inProgress"},
                {"text": "c", "status": "pending"}, {"text": "d", "status": "cancelled"},
                {"text": " ", "status": "pending"}])
            note("turn/retryScheduled", turnId=turn, attempt=1, maxAttempts=3, httpStatus=429,
                 retryDelayMs=1500)
            item("item/started", "k1", "compaction")
            item("item/completed", "k1", "compaction", "completed", outcome="compacted", text="Summary")
            item("item/completed", "k2", "compaction", "completed", outcome="skipped", reason="too small")
            item("item/started", "s1", "subagent", objective="Find bugs")
            item("item/updated", "s1", "subagent", objective="Find bugs", controlStatus="resultReady",
                 result={"text": "found"})
            item("item/started", "w1", "workflow", entryId="review", children=[
                {"childId": "c1", "label": "Checker"}])
            item("item/completed", "w1", "workflow", "completed", entryId="review", children=[
                {"childId": "c1", "terminal": "completed"},
                {"childId": "c2", "terminal": "completed", "failureKind": "timeout"}])
            item("item/started", "x1", "toolCall", tool="bash", args='{"command": "ls"}')
            note("item/delta", itemId="x1", field="output", delta="out")
            item("item/completed", "x1", "toolCall", "failed", tool="bash", args='{"command": "ls"}', exitCode=2)
            item("item/started", "f1", "toolCall", tool="edit_file", args={"path": "a.py", "diff": "@@"})
            item("item/completed", "f1", "toolCall", "completed", tool="edit_file",
                 args={"path": "a.py", "diff": "@@"})
            item("item/completed", "g1", "toolCall", "completed", tool="web_fetch", visibleOutput="page")
            item("item/completed", "h1", "toolCall", "completed", tool="write_todos")
            item("item/completed", "u1", "userMessage", "completed", text="hi")
            done()
        elif scenario in ("open", "open-code"):
            code = {"exitCode": 3} if scenario == "open-code" else {}
            item("item/started", "t1", "toolCall", tool="shell", args='{"command": "sleep 9"}', **code)
            note("item/delta", itemId="t1", field="output", delta="partial")
            item("item/started", "s1", "subagent", objective="Look around")
            item("item/started", "s2", "subagent", objective="Other")
            done()
        elif scenario == "interrupt":
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="working")
        elif scenario == "error":
            done("failed", reason="provider_error", error={"message": "model does not exist",
                 **json.loads(os.environ.get("FAKE_MUSE_ERROR", "{}"))})
        elif scenario == "crash":
            sys.stderr.write("boom: sign-in expired\\n")
            sys.stderr.flush()
            sys.exit(3)
        elif scenario == "hang":
            child = subprocess.Popen(["sleep", "60"])
            log.write(json.dumps({"child": child.pid}) + "\\n")
            log.flush()
            item("item/started", "m1", "agentMessage")
            note("item/delta", itemId="m1", delta="started")

    def ok(message, result):
        send({"id": message["id"], "result": result})

    while True:
        message = read()
        method, params = message.get("method"), message.get("params") or {}
        if "id" not in message or method is None:
            continue
        if method == "initialize":
            granted = [] if scenario == "old" else params["capabilities"]["requestedCapabilities"]
            ok(message, {"grantedCapabilities": granted, "schema": {"version": 1}})
        elif method == "session/resume" and scenario == "resumefail":
            send({"id": message["id"], "error": {"code": -32002, "message": "session not found"}})
        elif method in ("session/start", "session/resume"):
            state["session"] = params["sessionId"]
            ok(message, {"session": {"sessionId": params["sessionId"]}})
        elif method in ("session/setApprovalMode", "session/setModel", "userInput/cancel", "userInput/answer"):
            ok(message, {})
            if method.startswith("userInput/"):
                note("userInput/settled", userInputId=params["userInputId"], turnId=state["turn"])
                done()
        elif method == "turn/steer":
            ok(message, {"turnId": params["expectedTurnId"]})
            item("item/started", "m2", "agentMessage")
            note("item/delta", itemId="m2", delta="steered")
            done()
        elif method == "turn/start":
            state["turn"] = params["commandId"]
            ok(message, {"turnId": params["commandId"], "status": "started"})
            run_turn()
        elif method == "session/compact":
            state["turn"] = params["commandId"]
            if scenario == "compact-noop":
                ok(message, {"status": "noop", "reason": "no_compactable_history"})
                continue
            ok(message, {"status": "accepted"})
            note("item/started", item={"itemId": "k1", "kind": "compaction", "status": "inProgress",
                                       "revision": 1, "turnId": "older"})
            if scenario == "compact":
                note("turn/completed", turnId=state["turn"], terminal="completed")
                note("item/completed", item={"itemId": "k1", "kind": "compaction", "status": "completed",
                                             "revision": 2, "turnId": "older", "trigger": "manual",
                                             "outcome": "compacted", "text": "Sum"})
        elif method == "approval/decide" and scenario == "child-fail" and not state["decides"]:
            state["decides"] = 1
            send({"id": message["id"], "error": {"code": -32000, "message": "busy"}})
        elif method == "approval/decide":
            ok(message, {})
            if params["choiceId"] != "c-abort":
                done()
        elif method == "turn/interrupt":
            ok(message, {})
            if params["turnId"] == state["turn"]:
                done("cancelled")
        elif method == "skill/list":
            names = os.environ.get("FAKE_MUSE_SKILLS", "").split()
            ok(message, {"skills": [{"selector": name, "description": "Does it", "argumentHint": "[x]"}
                                    for name in names]})
        elif method == "model/list":
            ok(message, {"providerId": "meta", "models": [
                {"modelId": "muse-spark-1", "displayLabel": "muse-spark-1", "providerId": "meta"},
                {"modelId": "big", "displayLabel": "Big Model", "providerId": "meta", "isDefault": True},
                {"modelId": "big", "displayLabel": "Big Model", "providerId": "meta"},
                {"modelId": "gpt", "displayLabel": "GPT", "providerId": "openai"}]})
        else:
            send({"id": message["id"], "error": {"code": -32601, "message": "unknown"}})
    """
)


@pytest.fixture
def fake_muse(tmp_path: Path) -> Path:
    """Write the fake ``muse`` executable.

    Args:
        tmp_path: The test's folder.

    Returns:
        The executable's path.
    """
    path = tmp_path / "muse"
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
        env={"FAKE_MUSE_LOG": str(tmp_path / "log.jsonl"), "FAKE_MUSE_SCENARIO": scenario},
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


@pytest.fixture(autouse=True)
def _no_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the sessions of other tests, because the fake sessions share their ids.

    Args:
        monkeypatch: Replaces the records.
    """
    monkeypatch.setattr(muse, "_NOTES", type(muse._NOTES)())


async def _run(
    session: muse.MuseChatSession,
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


def test_muse_declares_no_rollback() -> None:
    """T3's Muse declares ``canRollbackThread: false``, so an edit of a Muse chat is refused."""
    assert not muse.PROVIDER.capabilities & {"rollback", "replay_rollback"}


def test_command_ids_are_uuid7() -> None:
    """MSP command ids are UUIDv7 and sort by time."""
    first = uuid.UUID(muse.command_id())
    time.sleep(0.002)
    second = uuid.UUID(muse.command_id())
    assert (first.version, first.variant) == (7, uuid.RFC_4122)
    assert str(first) < str(second)


async def test_a_run_leaves_the_permissions_to_the_launch_flags(tmp_path: Path, fake_muse: Path) -> None:
    """A run's host has no session log, and Muse refuses a permission profile there.

    Args:
        tmp_path: The test's folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "text", ChatMode.FULL_ACCESS, launcher=fake_muse))
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert "--disable-sandbox" in _log(tmp_path)[0]["argv"]
    assert "permissionProfile" not in _calls(tmp_path, "session/start")[0]


@pytest.mark.parametrize(
    ("mode", "args", "approval", "profile"),
    [
        (ChatMode.SUPERVISED, ["serve", "--trust-workspace"], "promptUnmatched", ":ask-me"),
        (ChatMode.AUTO_ACCEPT_EDITS, ["serve", "--trust-workspace"], "promptUnmatched", ":ask-me"),
        (ChatMode.AUTO, ["serve", "--trust-workspace"], "promptUnmatched", ":auto-review"),
        (ChatMode.FULL_ACCESS, ["serve", "--trust-workspace", "--disable-sandbox"], "allowAll", ":unrestricted"),
    ],
)
async def test_launch_per_mode(
    tmp_path: Path, fake_muse: Path, mode: ChatMode, args: list[str], approval: str, profile: str
) -> None:
    """Each mode maps to T3's serve flags, approval mode and permission profile; MCP rides in session config.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        mode: The chat mode of the turn.
        args: The expected ``muse`` arguments.
        approval: The expected approval mode.
        profile: The expected permission profile.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "text", mode, system_prompt="Be brief."))
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    start = _log(tmp_path)[0]
    assert start == {"argv": args, "update": "1", "secret": None}
    init = _calls(tmp_path, "initialize")[0]
    assert init["capabilities"] == {"requestedCapabilities": ["sessionMcp"]}
    assert [m.get("method") for m in _log(tmp_path)[1:4]] == ["initialize", "initialized", "session/start"]
    started = _calls(tmp_path, "session/start")[0]
    assert started["sessionId"] == events[-1].resume_id
    assert uuid.UUID(started["commandId"]).version == 7
    assert started["config"] == {
        "mcpServers": {
            "skynet": {
                "transport": "streamableHttp",
                "mode": "optional",
                "url": "http://127.0.0.1:9/mcp",
                "headers": {"Authorization": "Bearer tok-123"},
            }
        }
    }
    assert "modelId" not in started
    assert (started["workspaceRoot"], started["providerId"]) == (str(tmp_path), "meta")
    assert (started["approvalMode"], started["permissionProfile"]) == (approval, profile)
    turn = _calls(tmp_path, "turn/start")[0]
    assert turn["input"] == [{"type": "text", "text": "Be brief."}, {"type": "text", "text": "hi"}]
    assert (turn["displayText"], turn["workspaceRoots"], turn["ifBusy"]) == ("hi", [str(tmp_path)], "queue")
    assert "tok-123" not in json.dumps(start)


async def test_the_rest_of_a_text_follows_a_cut_character(tmp_path: Path, fake_muse: Path) -> None:
    """A delta that ends inside an emoji is still the start of the final text, so the rest is sent (SM-j-3).

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "cut"))
    finally:
        await session.close()
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert ascii(texts) == ascii(["ok \ud83d", "\ude00 the rest"])


async def test_text_reasoning_and_tool_events(tmp_path: Path, fake_muse: Path) -> None:
    """Deltas, item revisions and tool items become chat events; other turns' items are dropped.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "text"))
    finally:
        await session.close()
    resume = events[-1].resume_id
    assert events == [
        ReasoningDelta("think"),
        TextDelta("Hel"),
        TextDelta("lo"),
        TextDelta("!"),
        ToolStarted("t1", "shell", "shell", {"command": "ls"}, "command"),
        ToolOutputDelta("t1", "a.txt"),
        ToolFinished("t1", "a.txt"),
        ToolStarted(
            "t2",
            "mcp__skynet__list_runs",
            "mcp__skynet__list_runs",
            {},
            "mcp_tool",
            mcp_server="skynet",
            mcp_tool="list_runs",
        ),
        ToolFinished("t2", "denied", True),
        TurnCompleted(resume),
    ]


@pytest.mark.parametrize(
    ("decision", "choice", "stop"),
    [
        (ApprovalDecision.ACCEPT, "c-once", "end_turn"),
        (ApprovalDecision.ACCEPT_FOR_SESSION, "c-session", "end_turn"),
        (ApprovalDecision.DECLINE, "c-deny", "end_turn"),
        (ApprovalDecision.CANCEL, "c-abort", "interrupted"),
    ],
)
async def test_approval_round_trip(
    tmp_path: Path, fake_muse: Path, decision: ApprovalDecision, choice: str, stop: str
) -> None:
    """Each decision picks T3's choice; the server request gets ``{}``; cancel also interrupts.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        decision: The user's decision.
        choice: The expected choice id that Muse gets.
        stop: The expected stop reason of the turn.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "approval"), decision)
    finally:
        await session.close()
    offered = tuple(option for option in ApprovalDecision if option is not ApprovalDecision.ACCEPT_ALWAYS)
    assert events[0] == ApprovalRequested(
        "a1", "command", "rm x", '{"command": "rm x"}', {"command": "rm x"}, options=offered
    )
    decided = _calls(tmp_path, "approval/decide")
    assert [(d["approvalId"], d["requirementId"], d["choiceId"]) for d in decided] == [("a1", "req-1", choice)]
    assert {"jsonrpc": "2.0", "id": "srv-1", "result": {}} in _log(tmp_path)
    assert events[-1].stop_reason == stop
    assert bool(_calls(tmp_path, "turn/interrupt")) is (decision is ApprovalDecision.CANCEL)


async def test_unoffered_decision_raises_and_keeps_request(tmp_path: Path, fake_muse: Path) -> None:
    """T3 ``decideApproval`` refuses a decision Muse did not offer and keeps the request open.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "narrow"), "hi"):
            events.append(event)
            if isinstance(event, ApprovalRequested):
                with pytest.raises(muse.MuseRpcError, match="did not offer"):
                    await session.respond(event.request_id, ApprovalDecision.ACCEPT_FOR_SESSION)
                await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert isinstance(events[0], ApprovalRequested)
    assert events[0].session_scope is False
    assert events[0].options == (ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE)
    assert [d["choiceId"] for d in _calls(tmp_path, "approval/decide")] == ["c-once"]
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == "end_turn"


@pytest.mark.parametrize(
    ("scenario", "mode", "asked"),
    [
        ("child", ChatMode.FULL_ACCESS, False),
        ("child", ChatMode.AUTO, True),
        ("child-fail", ChatMode.FULL_ACCESS, True),
    ],
)
async def test_full_access_accepts_child_approvals(
    tmp_path: Path, fake_muse: Path, scenario: str, mode: ChatMode, asked: bool
) -> None:
    """Full access accepts a workflow child's approval; a failed accept shows it (T3 ``publishRequest``).

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        scenario: The fake Muse scenario.
        mode: The chat mode of the turn.
        asked: Whether the user must see an approval.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, scenario, mode), ApprovalDecision.ACCEPT)
    finally:
        await session.close()
    assert any(isinstance(e, ApprovalRequested) for e in events) is asked
    assert [d["choiceId"] for d in _calls(tmp_path, "approval/decide")] == ["c-once"] * (1 + (scenario == "child-fail"))
    assert events[-1] == TurnCompleted(events[-1].resume_id)


async def test_resume_failure_marks_resume_failed(tmp_path: Path, fake_muse: Path) -> None:
    """A failed ``session/resume`` ends the turn with ``resume_failed``; the retry starts a new session.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "resumefail", resume_id="old-id"))
        retry = await _run(session, _config(tmp_path, "resumefail"))
    finally:
        await session.close()
    assert len(events) == 1
    assert (events[0].resume_id, events[0].stop_reason, events[0].resume_failed) == (None, "error", True)
    assert len(_calls(tmp_path, "session/start")) == 1
    assert retry == [TurnCompleted(_calls(tmp_path, "session/start")[0]["sessionId"])]


def test_approval_choice_fallbacks() -> None:
    """Shell approvals without ``denied`` decline with ``abort``; amendments lose to plain choices."""
    choices = [
        {"choiceId": "amend", "decision": "approvedPolicyAmendment", "scope": "session"},
        {"choiceId": "once", "decision": "approved", "scope": "once"},
        {"choiceId": "stop", "decision": "abort", "scope": "once"},
        {"choiceId": "keep", "decision": "approvedPolicyAmendment", "scope": "localPersistent"},
    ]
    assert muse.approval_choices(choices) == {
        ApprovalDecision.ACCEPT_FOR_SESSION: "amend",
        ApprovalDecision.ACCEPT: "once",
        ApprovalDecision.CANCEL: "stop",
        ApprovalDecision.DECLINE: "stop",
    }


async def test_approval_kinds(tmp_path: Path, fake_muse: Path) -> None:
    """File reads, file changes and other subjects map to their kinds.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "kinds"))
    finally:
        await session.close()
    approvals = [e for e in events if isinstance(e, ApprovalRequested)]
    assert [(a.kind, a.title) for a in approvals] == [("file_read", "a"), ("file_change", "b"), ("other", "tool")]


def test_a_question_carries_the_limit_of_its_picks() -> None:
    """Muse rejects an answer above ``maxSelections``, so the card gets a limit that the options can pass."""
    options = [{"label": "x"}, {"label": "y"}]
    limits = [{"mode": "multiple", "maxSelections": 1}, {"mode": "multiple", "maxSelections": 2}, {"mode": "single"}]
    raw = [{"id": str(row), "options": options, "selection": limit} for row, limit in enumerate(limits)]
    asked = muse.question({"userInputId": "u1", "questions": raw})
    assert [question.max_selections for question in asked.questions] == [1, None, None]


@pytest.mark.parametrize(
    ("answers", "method", "sent"),
    [
        (
            {"q1": ["A", "why not"], "q2": ["x", "y"]},
            "userInput/answer",
            [
                {"questionId": "q1", "selectedLabel": "A", "note": "why not"},
                {"questionId": "q2", "selectedLabels": ["x", "y"]},
            ],
        ),
        (
            {"q1": ["my own"], "q2": ["z"]},
            "userInput/answer",
            [
                {"questionId": "q1", "freeText": "my own"},
                {"questionId": "q2", "freeText": "z"},
            ],
        ),
        ({"q1": ["A", "B"], "q2": ["x"]}, "userInput/cancel", None),
        ({"q1": ["A"]}, "userInput/cancel", None),
    ],
)
async def test_question_round_trip(
    tmp_path: Path, fake_muse: Path, answers: dict[str, list[str]], method: str, sent: list[Any] | None
) -> None:
    """A question becomes a question event; labels are selections, other text is free text or a note.

    An answer Muse would reject (two picks for one choice, a blank question) cancels the question.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        answers: The user's answers by question id.
        method: The method that must answer or cancel the question.
        sent: The expected answers that Muse gets, or ``None`` for a cancel.
    """
    session = muse.MuseChatSession(str(fake_muse))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "question"), "hi"):
            events.append(event)
            if isinstance(event, UserInputRequested):
                assert not await session.respond_input("unknown", {})
                assert await session.respond_input(event.request_id, answers) == (sent is not None)
    finally:
        await session.close()
    assert events[0] == UserInputRequested(
        "u1",
        (
            InputQuestion("q1", "Which?", "Pick", (InputOption("A", "first"), InputOption("B", "B"))),
            InputQuestion("q2", "Tags?", "", (InputOption("x", "x"), InputOption("y", "y")), True),
        ),
    )
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == "end_turn"
    call = _calls(tmp_path, method)
    assert [c["userInputId"] for c in call] == ["u1"]
    if sent is not None:
        assert call[0]["answers"] == sent


async def test_a_context_fill_before_the_turns_token_report_sends_no_old_counts(
    tmp_path: Path, fake_muse: Path
) -> None:
    """The last turn's token counts do not come back as this turn's first model call (SKY-1353).

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        session._context = (100, 1000)
        session._tokens = (10, 4, 3, 1)
        events = await _run(session, _config(tmp_path, "contextfirst"))
    finally:
        await session.close()
    assert events[0] == UsageUpdated(120, 1000)


async def test_rich_items_usage_todos_and_notices(tmp_path: Path, fake_muse: Path) -> None:
    """Usage, to-dos, retries, compaction, subagents, workflows and tool kinds map as T3 maps them.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "features"))
    finally:
        await session.close()
    assert events[:-1] == [
        UsageUpdated(100, 1000, 10, 4, 3, 1),
        PlanUpdated((PlanStep("a", "completed"), PlanStep("b", "in_progress"), PlanStep("c", "pending"))),
        Notice("warning", "Model request failed (HTTP 429)", "retry", 1.5),
        ContextCompacted("auto", "Summary"),
        Notice("error", "too small"),
        ToolStarted("s1", "subagent", "Find bugs", {"prompt": "Find bugs"}, "subagent"),
        ToolFinished("s1", "found"),
        ToolStarted("w1", "workflow", "review", {}, "other"),
        ToolStarted("w1:agent:c1", "agent", "Checker", {}, "subagent", "w1"),
        ToolFinished("w1:agent:c1", ""),
        ToolStarted("w1:agent:c2", "agent", "Agent 2", {}, "subagent", "w1"),
        ToolFinished("w1:agent:c2", "timeout", True),
        ToolFinished("w1", ""),
        ToolStarted("x1", "bash", "bash", {"command": "ls"}, "command"),
        ToolOutputDelta("x1", "out"),
        ToolFinished("x1", "Muse reported failed.\nout", True, (), 2),
        ToolStarted("f1", "edit_file", "edit_file", {"path": "a.py", "diff": "@@"}, "file_change"),
        ToolFinished("f1", "", changes=(FileChange("a.py", "modify", "@@"),)),
        ToolStarted("g1", "web_fetch", "web_fetch", {}, "web_search"),
        ToolFinished("g1", "page"),
    ]
    assert events[-1].stop_reason == "end_turn"


async def test_steer_joins_the_running_turn(tmp_path: Path, fake_muse: Path) -> None:
    """``steer`` sends ``turn/steer`` with the running turn id; with no turn it returns ``False``.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    events = []
    steered = []
    try:
        assert await session.steer("early") is False
        async for event in session.run_turn(_config(tmp_path, "steer"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                steered.append(await session.steer("also this"))
    finally:
        await session.close()
    assert steered == [True]
    assert isinstance(events[-1], TurnCompleted)
    assert events == [TextDelta("working"), TextDelta("steered"), TurnCompleted(events[-1].resume_id)]
    turn_id = _calls(tmp_path, "turn/start")[0]["commandId"]
    steer = _calls(tmp_path, "turn/steer")
    assert [(c["expectedTurnId"], c["input"]) for c in steer] == [(turn_id, [{"type": "text", "text": "also this"}])]


async def test_joined_turn_is_part_of_this_turn(tmp_path: Path, fake_muse: Path) -> None:
    """A turn Muse runs first joins this turn: its items show, its end does not end the turn, and Stop stops it.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "joined"), "hi"):
            events.append(event)
            if event == TextDelta("late"):
                await session.interrupt()
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events == [TextDelta("early "), TextDelta("late"), TurnCompleted(events[-1].resume_id, "interrupted")]
    turn_id = _calls(tmp_path, "turn/start")[0]["commandId"]
    assert [c["turnId"] for c in _calls(tmp_path, "turn/interrupt")] == ["held", turn_id]


async def test_effort_and_attachments(tmp_path: Path, fake_muse: Path) -> None:
    """A known effort tier goes as ``reasoningEffort``; images go as base64 parts and every path goes in the text.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    note = tmp_path / "n.txt"
    note.write_text("x")
    attachments = (Attachment(image, "a.png", "image/png"), Attachment(note, "n.txt", "text/plain"))
    session = muse.MuseChatSession(str(fake_muse))
    try:
        await _run(session, _config(tmp_path, "text", options=TurnOptions(effort="xhigh"), attachments=attachments))
        await _run(session, _config(tmp_path, "text", options=TurnOptions(effort="bogus")))
    finally:
        await session.close()
    first, second = _calls(tmp_path, "turn/start")
    assert first["reasoningEffort"] == "xhigh"
    assert "reasoningEffort" not in second
    assert first["input"] == [
        {
            "type": "text",
            "text": f'hi\n\n[Attached image "a.png" is saved at: {image}]\n\n'
            f'[Attached file "n.txt" is saved at: {note}]',
        },
        {"type": "image", "base64Data": "cG5n", "mediaType": "image/png"},
    ]


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"interaction_mode": "plan"}, "Plan mode"),
        ({"fork": True, "resume_id": "old"}, "rollback or forks"),
        ({"rollback_turns": 1, "resume_id": "old"}, "rollback or forks"),
    ],
)
async def test_unsupported_requests_are_errors(
    tmp_path: Path, fake_muse: Path, extra: dict[str, Any], error: str
) -> None:
    """Plan mode, fork and rollback end the turn with T3's error and start no Muse.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        extra: The extra turn options that Muse does not support.
        error: Text that the error must contain.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "text", **extra))
    finally:
        await session.close()
    assert [e.stop_reason for e in events] == ["error"]
    assert error in (events[0].error or "")
    assert not (tmp_path / "log.jsonl").exists()


def test_capabilities() -> None:
    """The factory declares what this provider implements, all of them known capabilities."""
    assert muse.PROVIDER.capabilities == {
        "todo_list",
        "attachments",
        "auto_review",
        "effort",
        "interrupt",
        "steer",
        "user_input",
    }
    assert muse.PROVIDER.capabilities <= PROVIDER_CAPABILITIES


async def test_interrupt(tmp_path: Path, fake_muse: Path) -> None:
    """``interrupt`` sends ``turn/interrupt`` for the turn id, and the cancelled turn ends interrupted.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    events = []
    try:
        async for event in session.run_turn(_config(tmp_path, "interrupt"), "hi"):
            events.append(event)
            if event == TextDelta("working"):
                await session.interrupt()
    finally:
        await session.close()
    assert isinstance(events[-1], TurnCompleted)
    assert events == [TextDelta("working"), TurnCompleted(events[-1].resume_id, "interrupted")]
    turn_id = _calls(tmp_path, "turn/start")[0]["commandId"]
    assert _calls(tmp_path, "turn/interrupt")[0]["turnId"] == turn_id


async def test_failed_turn_ends_with_error(tmp_path: Path, fake_muse: Path) -> None:
    """A failed turn ends with its error message.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "error"))
    finally:
        await session.close()
    assert [(e.stop_reason, e.error) for e in events] == [("error", "model does not exist")]


async def test_old_muse_without_session_mcp_is_an_error(tmp_path: Path, fake_muse: Path) -> None:
    """A Muse that does not grant ``sessionMcp`` cannot take the Skynet MCP server.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "old"))
    finally:
        await session.close()
    assert events[-1].stop_reason == "error"
    assert "session MCP" in (events[-1].error or "")


async def test_crash_ends_turn_with_error(tmp_path: Path, fake_muse: Path) -> None:
    """A CLI that dies mid-turn ends the turn with an error and its stderr.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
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
    session = muse.MuseChatSession(str(tmp_path / "nope"))
    events = await _run(session, _config(tmp_path, "text"))
    await session.close()
    assert [event.stop_reason for event in events] == ["error"]


async def test_close_kills_process_group(tmp_path: Path, fake_muse: Path) -> None:
    """``close`` stops Muse and its children, and is safe twice.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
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


async def test_resume_and_model(tmp_path: Path, fake_muse: Path) -> None:
    """A resume id resumes that session and sets its approval mode; a model id goes to ``session/setModel``.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, "text", ChatMode.FULL_ACCESS, resume_id="old-id", model="big"))
    finally:
        await session.close()
    assert events[-1] == TurnCompleted("old-id")
    resumed = _calls(tmp_path, "session/resume")[0]
    assert (resumed["sessionId"], resumed["excludeItems"], resumed["permissionProfile"]) == (
        "old-id",
        True,
        ":unrestricted",
    )
    assert resumed["config"]["mcpServers"]["skynet"]["url"] == "http://127.0.0.1:9/mcp"
    assert _calls(tmp_path, "session/setApprovalMode")[0]["mode"] == "allowAll"
    assert _calls(tmp_path, "session/setModel")[0]["model"] == {"modelId": "big", "providerId": "meta"}
    assert not _calls(tmp_path, "session/start")


async def test_a_later_turn_resumes_the_session_in_a_new_host(tmp_path: Path, fake_muse: Path) -> None:
    """Each turn starts its own host; a later turn resumes the session with its own mode.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    first_session = muse.MuseChatSession(str(fake_muse))
    try:
        first = await _run(first_session, _config(tmp_path, "text"))
    finally:
        await first_session.close()
    last_session = muse.MuseChatSession(str(fake_muse))
    try:
        last = await _run(last_session, _config(tmp_path, "text", ChatMode.FULL_ACCESS, resume_id=first[-1].resume_id))
    finally:
        await last_session.close()
    assert last[-1].resume_id == first[-1].resume_id
    assert len([m for m in _log(tmp_path) if "argv" in m]) == 2
    assert _calls(tmp_path, "session/resume")[0]["sessionId"] == first[-1].resume_id
    assert len(_calls(tmp_path, "turn/start")) == 2


async def test_list_models(fake_muse: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``model/list`` gives the ``meta`` models once each, with T3's label for bare ``muse-`` ids.

    Args:
        fake_muse: The fake ``muse`` executable.
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces ``muse._env`` so that the fake writes its log in ``tmp_path``.
    """
    monkeypatch.setattr(muse, "_env", lambda: {"FAKE_MUSE_LOG": str(tmp_path / "log.jsonl")})
    models = await muse.MuseChatSession(str(fake_muse)).list_models()
    assert [(model.id, model.label) for model in models] == [("muse-spark-1", "Muse Spark 1"), ("big", "Big Model")]
    assert {model.modes for model in models} == {(ChatMode.SUPERVISED, ChatMode.AUTO, ChatMode.FULL_ACCESS)}
    assert _log(tmp_path)[0]["argv"] == ["serve", "--disable-shell", "--disable-write", "--no-session-log"]
    assert _calls(tmp_path, "initialize")[0]["capabilities"] == {"requestedCapabilities": []}
    assert muse.PROVIDER.provider_id == "muse"


@pytest.mark.parametrize(
    ("scenario", "closed"), [("open", []), ("open-code", [ToolFinished("t1", "partial", False, (), 3)])]
)
async def test_turn_end_closes_only_commands_that_ended(
    tmp_path: Path, fake_muse: Path, scenario: str, closed: list[ToolFinished]
) -> None:
    """A normal turn end proves no command's end, but an exit code does; a subagent outlives the turn.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        scenario: The fake Muse scenario.
        closed: The expected ends of the open command.
    """
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, _config(tmp_path, scenario))
    finally:
        await session.close()
    assert [event for event in events if isinstance(event, ToolFinished)] == closed
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].stop_reason == "end_turn"


async def _compact(session: muse.MuseChatSession, config: SessionConfig, stop: bool = False) -> list[Any]:
    """Run one ``/compact`` turn, and press Stop once Muse has the command.

    Args:
        session: The provider session.
        config: The session config.
        stop: Whether to press Stop.

    Returns:
        The turn's events.
    """

    async def collect() -> list[Any]:
        """Collect the turn's events.

        Returns:
            The events.
        """
        return [event async for event in session.run_turn(config, " /Compact ")]

    def sent() -> int:
        """Count the commands in the log, which the sessions of one test share.

        Returns:
            The count.
        """
        return len(_calls(config.cwd, "session/compact")) if (config.cwd / "log.jsonl").exists() else 0

    before = sent()
    task = asyncio.create_task(collect())
    if stop:
        for _ in range(500):
            if sent() > before:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        await session.interrupt()
    return await asyncio.wait_for(task, 10)


async def test_manual_compact(tmp_path: Path, fake_muse: Path) -> None:
    """``/compact`` sends ``session/compact``; the compaction item ends the turn (T3 ``compactThread``).

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    sessions = [muse.MuseChatSession(str(fake_muse)) for _ in range(3)]
    try:
        done = await _compact(sessions[0], _config(tmp_path, "compact"))
        noop = await _compact(sessions[1], _config(tmp_path, "compact-noop"))
        stopped = await _compact(sessions[2], _config(tmp_path, "compact-hang"), True)
    finally:
        for session in sessions:
            await session.close()
    resume = done[-1].resume_id
    assert done == [ContextCompacted("manual", "Sum"), TurnCompleted(resume)]
    assert [(e.stop_reason, e.error) for e in noop] == [("error", "no_compactable_history")]
    assert [e.stop_reason for e in stopped] == ["interrupted"]
    calls = _calls(tmp_path, "session/compact")
    assert len(calls) == 3
    assert calls[0] == {"sessionId": resume, "commandId": calls[0]["commandId"]}
    assert not _calls(tmp_path, "turn/start")


async def test_a_skill_goes_out_as_its_own_input_part(tmp_path: Path, fake_muse: Path) -> None:
    """Muse runs a skill only from a ``skill`` part; Muse itself decides what an unlisted name means."""
    session = muse.MuseChatSession(str(fake_muse))
    config = _config(tmp_path, "contextfirst")
    config.env["FAKE_MUSE_SKILLS"] = "deploy team:lint"
    events: dict[str, list[Any]] = {}
    try:
        for prompt in ("/deploy prod now", "/team:lint", "/gone x", "/usr/bin is a path"):
            events[prompt] = [event async for event in session.run_turn(config, prompt)]
    finally:
        await session.close()
    listed = next(event for event in events["/deploy prod now"] if isinstance(event, CommandsListed))
    assert [row["name"] for row in listed.rows] == ["compact", "deploy", "team:lint"]
    parts = [call["input"][-1] for call in _calls(tmp_path, "turn/start")]
    assert parts[:2] == [
        {"type": "skill", "selector": "deploy", "arguments": "prod now"},
        {"type": "skill", "selector": "team:lint"},
    ]
    assert [part["text"] for part in parts[2:]] == ["/gone x", "/usr/bin is a path"]


@pytest.mark.parametrize(
    ("error", "limits"),
    [
        ({"quota": {"limitKind": "weekly", "resetsAtMs": 1_800_000_000_000}}, [UsageLimitReached(1_800_000_000.0)]),
        ({"quota": {"limitKind": "weekly"}}, [UsageLimitReached()]),
        ({"kind": "rate_limit", "retryable": True, "quota": None}, []),
    ],
)
async def test_only_a_quota_is_a_usage_limit(
    tmp_path: Path, fake_muse: Path, error: dict[str, Any], limits: list[UsageLimitReached]
) -> None:
    """A failed turn with a quota is a used-up plan; one without it is a normal error.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        error: More fields of the turn's error.
        limits: The limit events before the end.
    """
    config = _config(tmp_path, "error")
    config.env["FAKE_MUSE_ERROR"] = json.dumps(error)
    session = muse.MuseChatSession(str(fake_muse))
    try:
        events = await _run(session, config)
    finally:
        await session.close()
    assert events[:-1] == limits
    assert events[-1].stop_reason == "error"


async def test_a_cancel_that_comes_with_the_answer_ends_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel in the same loop step as the answer still cancels the request.

    Args:
        monkeypatch: Replaces the write to the CLI.
    """
    session = muse.MuseChatSession()
    monkeypatch.setattr(session, "_send", AsyncMock())
    request = asyncio.create_task(session._request("initialize", {}))
    await asyncio.sleep(0)
    (waiter,) = session._waiters.values()
    waiter.set_result({})
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


async def test_a_session_gets_skynets_note_once(tmp_path: Path, fake_muse: Path) -> None:
    """The first message brings the note; the next process of the session does not repeat it.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
    """
    resume_id = None
    # "features" compacts the session, which can drop the note.
    for scenario, prompt in (("compact", "/compact"), *[(name, "hi") for name in ("text", "features", "text", "text")]):
        session = muse.MuseChatSession(str(fake_muse))
        try:
            events = await _run(
                session, _config(tmp_path, scenario, system_prompt="Be brief.", resume_id=resume_id), prompt=prompt
            )
        finally:
            await session.close()
        resume_id = events[-1].resume_id
    noted = [call["input"][0]["text"] == "Be brief." for call in _calls(tmp_path, "turn/start")]
    assert noted == [True, False, True, False]


async def test_a_refused_message_does_not_count_as_the_note(
    tmp_path: Path, fake_muse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Muse did not take the message, so the next one brings the note again.

    Args:
        tmp_path: The test's temporary folder.
        fake_muse: The fake ``muse`` executable.
        monkeypatch: Makes one ``turn/start`` fail.
    """
    session = muse.MuseChatSession(str(fake_muse))
    config = _config(tmp_path, "text", system_prompt="Be brief.")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_command", AsyncMock(side_effect=muse.MuseRpcError("busy")))
            patch.setattr(session, "_ensure_session", AsyncMock())
            patch.setattr(session, "_select_model", AsyncMock())
            session._session_id = "m1"
            assert (await _run(session, config))[-1].stop_reason == "error"
        assert "m1" not in muse._NOTES
    finally:
        await session.close()
