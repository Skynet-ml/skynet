"""Tests for the ``opencode serve`` chat provider against a fake server that speaks OpenCode 2's API."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import stat
import sys
import textwrap
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import dspy
import pytest

from core.exceptions import ServiceError
from core.local.chat_providers import opencode, opencode_v2, registry
from core.local.chat_providers.base import (
    LIST_READY_SECONDS,
    ApprovalDecision,
    ApprovalRequested,
    BackgroundEnded,
    BackgroundOutcome,
    ChatMode,
    CommandsListed,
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
    SessionTitled,
    TextDelta,
    ToolFinished,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
)
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.agent_program import SUBMIT_TOOL

# The fake follows a live opencode 2.6.6 server: the API is under ``/api``, and every
# other path answers 200 with the web page. The turn events follow its OpenAPI document.
_FAKE = textwrap.dedent(
    """
    import json, os, queue, re, sys, threading, time
    born = time.monotonic()
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    port = int(next(a for a in sys.argv if a.startswith("--port=")).split("=")[1])
    scenario = os.environ.get("FAKE_OC_SCENARIO", "text")
    events = queue.Queue()
    S = "ses_new"
    state = {"jobs": [], "inbox": [], "active": {}, "models": 0, "lists": 0, "agent": "build"}

    here = os.path.dirname(os.path.abspath(sys.argv[0]))
    with open(os.path.join(here, "pids"), "a") as f:
        f.write(f"{os.getpid()}\\n")

    def at_age(kind):
        # The newest answer of a recorded start, or None when the test has no record.
        try:
            steps = json.load(open(os.path.join(here, "start.json")))[kind]
        except (OSError, KeyError):
            return None
        return [answer for age, answer in steps if age <= time.monotonic() - born][-1]

    def log(entry):
        if os.environ.get("FAKE_OC_LOG"):
            with open(os.environ["FAKE_OC_LOG"], "a") as f:
                f.write(json.dumps(entry) + "\\n")

    def emit(kind, session=None, **data):
        at = {"sessionID": session or S, **data}
        events.put({"id": f"evt_{time.monotonic_ns()}", "type": kind, "data": at})

    def text(value, message="msg_a", session=None):
        at = {"session": session, "assistantMessageID": message, "ordinal": 0}
        emit("session.text.started", **at)
        emit("session.text.delta", delta=value[:2], **at)
        emit("session.text.delta", delta=value[2:], **at)
        emit("session.text.ended", text=value, **at)

    def tool(call, name, given, session=None):
        emit("session.tool.input.started", session, id=call, name=name)
        emit("session.tool.called", session, id=call, input=given)

    def success(call, output="", session=None, **metadata):
        emit("session.tool.success", session, id=call, content=[{"type": "text", "text": output}], metadata=metadata)

    def job(status, **fields):
        info = {"id": "job_1", "sessionID": S, "status": status, "time": {"started": time.time() * 1000}, **fields}
        state["jobs"] = [info] if status == "running" else []
        events.put({"id": "evt_job", "type": "experimental.job.updated", "data": {"info": info}})

    def after_reply():
        # The test names the next step in a file: the exit code of the command, or a turn that starts by itself.
        step = os.environ.get("FAKE_OC_LOG", "") + ".next"
        while not os.path.exists(step):
            time.sleep(0.02)
        word = open(step).read()
        os.remove(step)
        if word in ("turn", "ask"):
            state["active"] = {S: {}}
            emit("session.execution.started")
            if word == "ask":
                emit("permission.asked", id="per_w", action="shell", resources=["rm x"], metadata={},
                     source={"type": "tool", "messageID": "msg_w", "id": "call_w"})
                return
            text("by itself", "msg_w")
            state["active"] = {}
            emit("session.execution.succeeded")
            return after_reply()
        exited = {"id": "sh_p", "exit": int(word), "status": "exited"}
        events.put({"id": "evt_p", "type": "shell.exited", "data": exited})
        job("completed", kind="shell", shellID="sh_p", persistent=True)

    def run():
        state["active"] = {S: {}}
        emit("session.execution.started")
        if scenario == "text":
            emit("session.reasoning.started", assistantMessageID="msg_a", ordinal=0)
            emit("session.reasoning.delta", assistantMessageID="msg_a", ordinal=0, delta="think")
            text("Hello")
            tool("call_1", "shell", {"command": "ls", "description": "List files"})
            emit("session.tool.progress", id="call_1", metadata={"shellID": "sh_1"})
            success("call_1", "a.txt", exit=2, status="completed", shellID="sh_1")
            tool("call_e", "edit", {"path": "a.py"})
            success("call_e", files=[{"file": "/w/a.py", "patch": "@@", "status": "modified"}])
            todos = [{"content": "plan", "status": "completed"}, {"content": "build", "status": "in_progress"}]
            tool("call_t", "todowrite", {"todos": todos})
            success("call_t")
            tool("call_x", "read", {"path": "x"})
            emit("session.tool.failed", id="call_x", error={"type": "unknown", "message": "no such file"})
            emit("session.step.ended", assistantMessageID="msg_a", finish="stop", cost=0,
                 tokens={"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 30, "write": 10}})
            emit("session.compaction.ended")
            text("not mine", "msg_o", "ses_other")
            emit("session.execution.succeeded")
            # The live server can still list the session as active when its end arrives.
            time.sleep(0.3)
            state["active"] = {}
        elif scenario == "subagent":
            tool("call_k", "subagent", {"description": "Look around", "agent": "explore", "prompt": "look"})
            job("running", kind="subagent", childSessionID="ses_child")
            emit("session.created", "ses_child", parentID=S)
            emit("session.tool.progress", id="call_k", metadata={"sessionID": "ses_child", "status": "running"})
            success("call_k", "started", sessionID="ses_child", status="running")
            text("waiting")
            state["active"] = {"ses_child": {}}
            emit("session.execution.succeeded")
            time.sleep(0.3)
            text("child says", "msg_c", "ses_child")
            state["active"] = {}
            emit("session.execution.succeeded", "ses_child")
            state["inbox"] = [{"id": "msg_wake"}]
            job("completed", kind="subagent", childSessionID="ses_child")
            time.sleep(0.3)
            state["active"], state["inbox"] = {S: {}}, []
            emit("session.execution.started")
            text("all done", "msg_b")
            state["active"] = {}
            emit("session.execution.succeeded")
        elif scenario == "shells":
            # The command ends before the call that started it has its result.
            tool("call_f", "shell", {"command": "false", "background": True})
            job("running", kind="shell", shellID="sh_f")
            events.put({"id": "evt_s", "type": "shell.exited", "data": {"id": "sh_f", "exit": 1, "status": "exited"}})
            job("completed", kind="shell", shellID="sh_f")
            success("call_f", "started", shellID="sh_f", status="running")
            tool("call_p", "shell", {"command": "npm run dev", "background": True, "persistent": True})
            job("running", kind="shell", shellID="sh_p", persistent=True)
            success("call_p", "started", shellID="sh_p", status="running", persistent=True)
            state["active"] = {}
            emit("session.execution.succeeded")
            after_reply()
        elif scenario in ("script", "script_cancelled", "script_early"):
            calls = [{"tool": "read", "status": "completed", "input": {"path": "a"}},
                     {"tool": "shell", "status": "running", "input": {"command": "sleep 9"}}]
            tool("call_s", "execute", {"code": "x"})
            emit("session.tool.progress", id="call_s", metadata={"toolCalls": calls})
            job("running", kind="codemode")
            end = "cancelled" if scenario == "script_cancelled" else "completed"
            if scenario == "script_early":
                job(end, kind="codemode")
            success("call_s", "moved", jobID="job_1")
            text("waiting")
            if scenario != "script_early":
                job(end, kind="codemode")
            state["active"] = {}
            emit("session.execution.succeeded")
        elif scenario == "approval":
            tool("call_1", "shell", {"command": "rm x"})
            emit("permission.asked", id="per_1", action="shell", resources=["rm x"], metadata={},
                 source={"type": "tool", "messageID": "msg_a", "id": "call_1"})
        elif scenario == "question":
            fields = [
                {"key": "q0", "type": "multiselect", "title": "DB choice", "description": "Which db?", "custom": True,
                 "options": [{"value": "pg", "label": "pg", "description": "Postgres"},
                             {"value": "my", "label": "my", "description": "MySQL"}], "maxItems": 1},
                {"key": "q1", "type": "string", "title": "Name", "description": "Which name?", "options": []}]
            events.put({"id": "evt_f", "type": "form.created",
                        "data": {"form": {"id": "frm_1", "sessionID": S, "title": "Questions", "fields": fields}}})
        elif scenario == "error":
            emit("session.execution.failed", error={
                "type": os.environ.get("FAKE_OC_ERROR", "provider.auth"), "message": "quota gone"})
        elif scenario == "retry":
            emit("session.retry.scheduled", assistantMessageID="msg_a", attempt=2, at=1,
                 error=json.loads(os.environ["FAKE_OC_RETRY"]))
            if os.environ.get("FAKE_OC_PASSES"):
                state["active"] = {}
                emit("session.execution.succeeded")
        elif scenario == "idle_child":
            job("running", kind="subagent", childSessionID="ses_child")
            text("waiting")
            state["active"] = {"ses_child": {}}
            emit("session.execution.succeeded")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, body=None, code=200, kind="application/json"):
            data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self):
            global S
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            log({"method": self.command, "path": url.path, "query": parse_qs(url.query), "body": body})
            path = url.path
            if not path.startswith("/api/"):
                return self.answer(b"<!doctype html><html></html>", kind="text/html;charset=UTF-8")
            if path == "/api/info":
                return self.answer({"version": "2.6.6", "pid": os.getpid()})
            if path == "/api/event":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"type":"server.connected","data":{}}\\n\\n')
                self.wfile.flush()
                while True:
                    self.wfile.write(("data: " + json.dumps(events.get()) + "\\n\\n").encode())
                    self.wfile.flush()
            if path == "/api/plugin":
                if at_age("plugin") == "no route":
                    return self.answer({"message": "not found"}, 404)
                loaded = at_age("plugin") if at_age("plugin") is not None else ["core"]
                return self.answer({"data": [{"id": name} for name in loaded]})
            if path == "/api/model/default":
                return self.answer({"data": {"providerID": "opencode", "id": "ant"}})
            if path == "/api/model":
                state["models"] += 1
                entry = {"providerID": "opencode", "enabled": True, "limit": {"context": 200000}}
                models = [{**entry, "id": "big-pickle", "name": "Big Pickle", "variants": [{"id": "high"}]},
                          {**entry, "id": "ant", "name": "Ant"},
                          {**entry, "id": "off", "name": "Off", "enabled": False}]
                if at_age("models") is not None:
                    models = [{**entry, "id": name, "name": name} for name in at_age("models")]
                return self.answer({"data": models if state["models"] > 1 else []})
            if path == "/api/mcp":
                if at_age("mcp") == "no route":
                    return self.answer({"message": "not found"}, 404)
                servers = {"skynet": "connected", **(at_age("mcp") or {})}
                return self.answer({"data": [{"name": n, "status": {"status": s}} for n, s in servers.items()]})
            if path == "/api/command":
                script = os.path.join(here, "stages.json")
                stages = json.load(open(script)) if os.path.exists(script) else [["review"]]
                names = stages[min(state["lists"], len(stages) - 1)]
                state["lists"] += 1
                if at_age("commands") is not None:
                    names = at_age("commands")
                if names == "grows":
                    names = [f"plugin-{n}" for n in range(state["lists"])]
                return self.answer({"data": [{"name": name} for name in names]})
            if path == "/api/session":
                return self.answer({"data": {"id": S}})
            if path == "/api/session/active":
                return self.answer({"data": state["active"]})
            if path == "/api/experimental/job/job_1/cancel":
                for info in state["jobs"]:
                    job("cancelled", kind=info["kind"], shellID=info.get("shellID"), persistent=True)
                return self.answer(None, 204)
            if path == "/api/experimental/job":
                return self.answer({"data": state["jobs"]})
            if path.endswith("/inbox"):
                return self.answer({"data": state["inbox"]})
            if path.endswith("/message"):
                # Newest first, in two pages: the second page starts with the note of the older command.
                if "cursor" in parse_qs(url.query):
                    note = {"id": "msg_note", "type": "synthetic", "metadata": {"skynetCommandNote": True}}
                    return self.answer({"data": [note, {"id": "msg_wake", "type": "synthetic"}], "cursor": {}})
                newest = [{"id": "msg_a2", "type": "assistant"}, {"id": "msg_u2", "type": "user"},
                          {"id": "msg_a1", "type": "assistant"}, {"id": "msg_u1", "type": "user"}]
                return self.answer({"data": newest, "cursor": {"next": "older"}})
            if path.endswith("/fork"):
                return self.answer({"data": {"id": "ses_fork"}})
            if path.endswith(("/prompt", "/command")):
                S = path.split("/")[3]
                time.sleep(float(os.environ.get("FAKE_OC_PROMPT_SECONDS", 0)))
                if body["text"] != "steer":
                    threading.Thread(target=run, daemon=True).start()
                return self.answer({"data": {"id": "msg_u"}})
            if path.endswith("/interrupt"):
                busy = S in state["active"]
                if busy:
                    emit("session.execution.interrupted", reason="user")
                return self.answer({"interrupted": busy})
            if path.endswith("/reply"):
                state["active"] = {}
                emit("session.execution.succeeded")
                return self.answer(None, 204)
            if re.fullmatch("/api/session/[^/]+", path) and self.command == "GET":
                return self.answer({"data": {"id": S, "agent": os.environ.get("FAKE_OC_AGENT"),
                                             "title": os.environ.get("FAKE_OC_TITLE")}})
            if scenario == "no_resume" and self.command == "PATCH":
                return self.answer({"message": "Session not found"}, 404)
            return self.answer(None, 204)

        do_GET = do_POST = do_PUT = do_PATCH = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    if scenario != "no_start":
        print(f"opencode server listening on http://127.0.0.1:{port}", flush=True)
    server.serve_forever()
    """
)


@pytest.fixture(autouse=True)
def fast_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the waits for a new server short, and forget the agents of other tests.

    Args:
        monkeypatch: Replaces the waits.
    """
    for name, seconds in {"POLL": 0.02, "QUIET": 0.1, "LOADED": 0.0}.items():
        monkeypatch.setattr(opencode_v2, f"_{name}_SECONDS", seconds)
    monkeypatch.setattr(opencode_v2, "LIST_READY_SECONDS", 3.0)
    # Each fake session has the same id.
    monkeypatch.setattr(opencode_v2, "_BEFORE_PLAN", {})


def _servers(tmp_path: Path) -> tuple[list[int], list[int]]:
    """Read which fake servers a test started, and which of them still run.

    Args:
        tmp_path: The test's folder.

    Returns:
        The process ids of all servers, and of those that run.
    """
    file = tmp_path / "pids"
    started = [int(line) for line in file.read_text().split()] if file.exists() else []
    alive = []
    for pid in started:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 0)
            alive.append(pid)
    return started, alive


@pytest.fixture
async def session(tmp_path: Path) -> AsyncIterator[opencode.OpenCodeSession]:
    """Give a session on the fake OpenCode 2, and stop its server afterwards.

    A session serves one turn. A test that runs two turns on it loses the first server, and fails here.

    Args:
        tmp_path: The test's folder.

    Yields:
        The session.
    """
    made = opencode.OpenCodeSession(_fake(tmp_path))
    yield made
    await made.close()
    _, alive = _servers(tmp_path)
    for pid in alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive, "a server of this test had no stop"


def _fake(tmp_path: Path) -> str:
    """Write the fake OpenCode 2.

    Args:
        tmp_path: The test's folder.

    Returns:
        The path of the fake.
    """
    path = tmp_path / "opencode"
    path.write_text(f"#!{sys.executable}\n{_FAKE}")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _config(tmp_path: Path, scenario: str, env: dict[str, str] | None = None, **extra: Any) -> SessionConfig:
    """Build a session config that points the fake at a scenario.

    Args:
        tmp_path: The test's folder.
        scenario: The fake's scenario.
        env: More variables for the fake.
        **extra: Other ``SessionConfig`` fields.

    Returns:
        The config.
    """
    fields: dict[str, Any] = {"mode": ChatMode.SUPERVISED, **extra}
    return SessionConfig(
        model="opencode/big-pickle",
        cwd=tmp_path,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123"),
        env={"FAKE_OC_LOG": str(tmp_path / "log.jsonl"), "FAKE_OC_SCENARIO": scenario, **(env or {})},
        **fields,
    )


def _sent(tmp_path: Path, method: str, path: str) -> list[Any]:
    """Read the bodies that the fake got on a route.

    Args:
        tmp_path: The test's folder.
        method: The HTTP method.
        path: The route.

    Returns:
        The bodies, in order.
    """
    entries = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    return [entry["body"] for entry in entries if (entry["method"], entry["path"]) == (method, path)]


async def _collect(session: opencode.OpenCodeSession, config: SessionConfig, prompt: str = "hi") -> list[Any]:
    """Run one turn and collect its events.

    Args:
        session: The session.
        config: The session config.
        prompt: The user's message.

    Returns:
        The events.
    """

    async def turn() -> list[Any]:
        """Read the turn to its end.

        Returns:
            The events.
        """
        return [event async for event in session.run_turn(config, prompt)]

    return await asyncio.wait_for(turn(), 20)


async def test_a_turn_uses_the_routes_and_events_of_opencode_2(
    session: opencode.OpenCodeSession, tmp_path: Path
) -> None:
    """The server's own answer selects the ``/api`` routes, and the events mean the same as before.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    config = _config(tmp_path, "text", system_prompt="be brief", options=TurnOptions(effort="high"))
    events = await _collect(session, config)
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Hello"
    assert [e for e in events if isinstance(e, ReasoningDelta)] == [ReasoningDelta("think")]
    shell = {"command": "ls", "description": "List files"}
    assert ToolStarted("call_1", "shell", "List files", shell, "command") in events
    assert ToolFinished("call_1", "a.txt", True, (), 2) in events
    assert ToolFinished("call_e", "", changes=(FileChange("/w/a.py", "modify", "@@"),)) in events
    assert ToolFinished("call_x", "no such file", is_error=True) in events
    assert PlanUpdated((PlanStep("plan", "completed"), PlanStep("build", "in_progress"))) in events
    assert UsageUpdated(160, 200000, 140, 30, 20, 5, cache_write_tokens=10) in events
    assert ContextCompacted("auto") in events
    assert events[-1] == TurnCompleted("ses_new", "end_turn")

    created = _sent(tmp_path, "POST", "/api/session")[0]
    assert created["location"] == {"directory": str(tmp_path)}
    assert {"action": "shell", "resource": "*", "effect": "ask"} in created["permissions"]
    assert {"action": "subagent", "resource": "*", "effect": "allow"} in created["permissions"]
    mcp = {"type": "remote", "url": "http://127.0.0.1:9/mcp", "headers": {"Authorization": "Bearer tok-123"}}
    assert _sent(tmp_path, "PUT", "/api/experimental/mcp/skynet") == [
        {"config": {**mcp, "oauth": False, "codemode": False}}
    ]
    model = {"id": "big-pickle", "providerID": "opencode", "variant": "high"}
    assert _sent(tmp_path, "POST", "/api/session/ses_new/model") == [{"model": model}]
    entry = "/api/experimental/session/ses_new/instructions/entries/skynet"
    assert _sent(tmp_path, "PUT", entry) == [{"value": "be brief"}]
    assert _sent(tmp_path, "POST", "/api/session/ses_new/prompt") == [{"text": "hi", "files": []}]


async def test_the_reply_goes_on_until_the_subagent_reported(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """OpenCode 2 runs every subagent in the background and then continues the reply by itself.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "subagent"))
    assert ToolFinished("call_k", "started", background=True) in events
    child = [e.text for e in events if isinstance(e, TextDelta) and e.parent_call_id == "call_k"]
    assert "".join(child) == "child says"
    own = [e.text for e in events if isinstance(e, TextDelta) and e.parent_call_id is None]
    assert "".join(own) == "waitingall done"
    assert events.index(BackgroundEnded("call_k", "completed")) < events.index(TextDelta("al"))
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert sum(isinstance(e, TurnCompleted) for e in events) == 1


async def test_background_commands_report_their_end_and_do_not_hold_the_reply(
    session: opencode.OpenCodeSession, tmp_path: Path
) -> None:
    """A fast command's early end is kept, and a persistent one stops with the turn's server.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "shells"))
    assert events.index(ToolFinished("call_f", "started", background=True)) < events.index(
        BackgroundEnded("call_f", "failed", exit_code=1)
    )
    assert ToolFinished("call_p", "started", background=True) in events
    assert [e.call_id for e in events if isinstance(e, BackgroundEnded)] == ["call_f"]
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    await session.close()
    assert len(_sent(tmp_path, "POST", "/api/experimental/job/job_1/cancel")) == 1


@pytest.mark.parametrize(
    ("scenario", "outcome"), [("script", "completed"), ("script_cancelled", "cancelled"), ("script_early", "completed")]
)
async def test_a_script_in_the_background_keeps_its_open_calls_open_until_it_ends(
    session: opencode.OpenCodeSession, tmp_path: Path, scenario: str, outcome: BackgroundOutcome
) -> None:
    """OpenCode moves a long script to the background, and the call that the script waits for still runs then.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        scenario: How and when the script ends.
        outcome: The script's outcome.
    """
    events = await _collect(session, _config(tmp_path, scenario, code_mode=True))
    moved = events.index(ToolFinished("call_s", "moved", background=True))
    [ended] = [index for index, event in enumerate(events) if isinstance(event, BackgroundEnded)]
    assert events[ended] == BackgroundEnded("call_s", outcome)
    [nested] = [i for i, e in enumerate(events) if isinstance(e, ToolFinished) and e.call_id == "call_s/1"]
    assert moved < nested < ended
    assert events[nested].is_error is (outcome != "completed")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


@pytest.mark.parametrize("own", [None, "full_codemode"])
@pytest.mark.parametrize(
    ("scenario", "rows"),
    [
        *(
            (scenario, [ToolStarted("call_s", "execute", "execute", {"code": "x"}), ToolFinished("call_s", "moved")])
            for scenario in ("script", "script_cancelled", "script_early")
        ),
        (
            "approval",
            [
                ToolStarted("call_1", "shell", "shell", {"command": "rm x"}, "command"),
                ApprovalRequested(
                    "per_1", "command", "shell", "rm x", {"permission": "shell", "patterns": ["rm x"], "metadata": {}}
                ),
            ],
        ),
    ],
)
async def test_with_the_switch_off_an_opencode_2_chat_is_the_same_as_before_the_switch(
    session: opencode.OpenCodeSession, tmp_path: Path, scenario: str, rows: list[Any], own: str | None
) -> None:
    """OpenCode runs scripts by itself too; the expected values are those of the adapter before the switch.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        scenario: The fake's scenario.
        rows: The expected rows and approvals.
        own: The flags of the user's own environment.
    """
    events: list[Any] = []
    config = _config(tmp_path, scenario, env={"OPENCODE_FLAGS": own} if own else None)
    async for event in session.run_turn(config, "hi"):
        events.append(event)
        if isinstance(event, ApprovalRequested):
            await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    shown = (ToolStarted, ToolFinished, ApprovalRequested, BackgroundEnded)
    assert [event for event in events if isinstance(event, shown)] == rows


async def test_approval_round_trip(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A permission request shows a card, and the answer goes to the session that asked.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    asked = []
    async for event in session.run_turn(_config(tmp_path, "approval"), "hi"):
        if isinstance(event, ApprovalRequested):
            asked.append(event)
            await session.respond(event.request_id, ApprovalDecision.ACCEPT)
    assert [(e.request_id, e.kind, e.detail) for e in asked] == [("per_1", "command", "rm x")]
    assert _sent(tmp_path, "POST", "/api/session/ses_new/permission/per_1/reply") == [{"decision": "once"}]


async def test_question_round_trip_and_steer(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A form of the question tool becomes a user-input request, and a steer is a second prompt.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    asked = []
    async for event in session.run_turn(_config(tmp_path, "question"), "hi"):
        if isinstance(event, UserInputRequested):
            asked.append(event)
            assert await session.steer("steer")
            answers = {"question-0-db-choice": ["pg", "typed"], "question-1-name": ["Ada"]}
            await session.respond_input(event.request_id, answers)
    assert asked[0].questions == (
        InputQuestion(
            "question-0-db-choice",
            "Which db?",
            "DB choice",
            (InputOption("pg", "Postgres"), InputOption("my", "MySQL")),
            True,
            max_selections=1,
        ),
        InputQuestion("question-1-name", "Which name?", "Name", (), False),
    )
    reply = {"answer": {"q0": ["pg", "typed"], "q1": "Ada"}}
    assert _sent(tmp_path, "POST", "/api/session/ses_new/form/frm_1/reply") == [reply]
    assert [body["text"] for body in _sent(tmp_path, "POST", "/api/session/ses_new/prompt")] == ["hi", "steer"]


@pytest.mark.parametrize("scenario", ["approval", "idle_child"])
async def test_a_stop_ends_the_turn(session: opencode.OpenCodeSession, tmp_path: Path, scenario: str) -> None:
    """Stop ends a busy turn, and also one whose agent only waits for a subagent.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        scenario: The fake's scenario.
    """
    events = []

    async def turn() -> None:
        """Run the turn, and stop it after its first visible event."""
        async for event in session.run_turn(_config(tmp_path, scenario), "hi"):
            events.append(event)
            if len(events) == 1:
                await asyncio.sleep(0.5)
                await session.interrupt()

    await asyncio.wait_for(turn(), 20)
    assert events[-1] == TurnCompleted("ses_new", "interrupted")


async def test_a_prompt_waits_for_slow_mcp_servers(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first prompt can take longer than a normal request, as OpenCode answers after its MCP servers.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Shortens the limit of a normal request.
    """
    monkeypatch.setattr(opencode, "_REQUEST_TIMEOUT_SECONDS", 2.0)
    events = await _collect(session, _config(tmp_path, "text", {"FAKE_OC_PROMPT_SECONDS": "3"}), "hi")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


async def test_a_stop_ends_the_wait_for_slow_mcp_servers(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """The user can stop the turn while OpenCode does not answer the prompt.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    log = tmp_path / "log.jsonl"
    turn = asyncio.create_task(_collect(session, _config(tmp_path, "text", {"FAKE_OC_PROMPT_SECONDS": "60"}), "hi"))
    async with asyncio.timeout(20):
        while not log.exists() or not _sent(tmp_path, "POST", "/api/session/ses_new/prompt"):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        await session.interrupt()
        events = await turn
    assert events[-1] == TurnCompleted("ses_new", "interrupted")


async def test_an_error_ends_the_turn_with_the_message(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A failed execution ends the turn with OpenCode's message.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "error"))
    assert events == [TurnCompleted("ses_new", "error", "quota gone")]


async def test_a_command_runs_as_an_opencode_command(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A known slash command goes to the command route.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS), "/review main")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    command = {"name": "review", "text": "main", "files": []}
    assert _sent(tmp_path, "POST", "/api/session/ses_new/command") == [command]


@pytest.mark.parametrize("plan", [False, True])
async def test_opencode_runs_its_own_command_with_no_card(
    session: opencode.OpenCodeSession, tmp_path: Path, plan: bool
) -> None:
    """OpenCode decides what a command may do, also in plan mode, where the session still denies edits.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        plan: Whether the turn runs in plan mode.
    """
    config = _config(tmp_path, "text", interaction_mode="plan" if plan else "default")
    events = await _collect(session, config, "/review main")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert not [event for event in events if isinstance(event, ApprovalRequested)]
    assert len(_sent(tmp_path, "POST", "/api/session/ses_new/command")) == 1
    [created] = _sent(tmp_path, "POST", "/api/session")
    # The last rule decides.
    edits = [rule["effect"] for rule in created["permissions"] if rule["action"] == "edit"]
    assert (edits[-1] == "deny") is plan


@pytest.mark.parametrize("prompt", ["/compact", "make a plan"])
async def test_plan_mode_keeps_compact_and_text(session: opencode.OpenCodeSession, tmp_path: Path, prompt: str) -> None:
    """Skynet's own ``/compact`` has no template, and a plain message runs with the plan agent and its rules.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        prompt: The user's message.
    """
    config = _config(tmp_path, "error", mode=ChatMode.FULL_ACCESS, interaction_mode="plan")
    path = "/api/session/ses_new/" + ("compact" if prompt == "/compact" else "prompt")

    async def run() -> None:
        """Run the turn until the server gets the message."""
        async for _ in session.run_turn(config, prompt):
            pass

    turn = asyncio.create_task(run())
    for _ in range(100):
        await asyncio.sleep(0.05)
        if (tmp_path / "log.jsonl").exists() and _sent(tmp_path, "POST", path):
            break
    turn.cancel()
    assert len(_sent(tmp_path, "POST", path)) == 1
    assert _sent(tmp_path, "POST", "/api/session/ses_new/agent") == [{"agent": "plan"}]
    [created] = _sent(tmp_path, "POST", "/api/session")
    assert created["permissions"][-3:] == [
        {"action": "edit", "resource": "*", "effect": "deny"},
        {"action": "subagent", "resource": "general", "effect": "deny"},
        {"action": "browser", "resource": "*", "effect": "deny"},
    ]


@pytest.mark.parametrize("mode", list(ChatMode))
async def test_a_plan_turn_asks_the_user_and_the_next_turn_has_the_chats_mode(tmp_path: Path, mode: ChatMode) -> None:
    """OpenCode 2 replaces the rules, so each turn sends its own: Supervised ones for a plan turn.

    Args:
        tmp_path: The test's folder.
        mode: The chat's mode.
    """
    binary = _fake(tmp_path)
    for interaction_mode in ("plan", "default"):
        config = _config(tmp_path, "error", mode=mode, resume_id="ses_new", interaction_mode=interaction_mode)
        session = opencode.OpenCodeSession(binary)
        try:
            await _collect(session, config)
        finally:
            await session.close()
    assert [body["permissions"] for body in _sent(tmp_path, "PATCH", "/api/session/ses_new")] == [
        opencode_v2._permissions([*rules, opencode._rule("browser", "deny")])
        for rules in (opencode.plan_rules(ChatMode.SUPERVISED, "general"), opencode.permission_rules(mode))
    ]


@pytest.mark.parametrize("end", ["text", "error", "stop", "no_start", "account", "no_resume"])
async def test_no_server_stays_when_a_chat_leaves_plan_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """The turn runner ends the server of each turn, however the turn ends.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Puts the fake in the registry and makes the failed start short.
        end: How the second turn ends; ``stop`` cancels it while OpenCode works, ``account`` gives it another
            account's variables, and ``no_resume`` refuses the chat's session, so the runner starts a third server.
    """
    binary = _fake(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if end == "no_start":
        monkeypatch.setattr(opencode, "_START_TIMEOUT_SECONDS", 2.0)
    scenarios = ["text", "text" if end == "account" else end, "text"]
    accounts: list[str | None] = []

    class Session(opencode.OpenCodeSession):
        """A session whose fake plays the next scenario."""

        async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[Any]:
            """Run the turn with the scenario in the server's environment.

            Args:
                config: The turn's config.
                prompt: The user's message.

            Yields:
                The turn's events.
            """
            accounts.append(config.env.get("TEST_ACCOUNT"))
            env = {"FAKE_OC_LOG": str(tmp_path / "log.jsonl"), "FAKE_OC_SCENARIO": scenarios.pop(0)}
            async for event in super().run_turn(replace(config, env={**config.env, **env}), prompt):
                yield event

    provider = registry.PROVIDERS["opencode"]
    factory = SimpleNamespace(
        provider_id="opencode",
        label=provider.label,
        binary=provider.binary,
        capabilities=provider.capabilities,
        available=lambda: True,
        create=lambda: Session(binary),
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"opencode": factory})
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})

    async def turn(interaction_mode: Any) -> None:
        """Run one turn of the chat.

        Args:
            interaction_mode: The composer's mode.
        """
        program: Any = SimpleNamespace(tools={SUBMIT_TOOL: submit}, owed=None)
        await cli_turn.run_host_cli_turn(
            program,
            model="opencode/opencode/big-pickle",
            cwd=work,
            mode=ChatMode.FULL_ACCESS,
            system_prompt="rules",
            history=[],
            fields={"user_message": "hi"},
            state_file=tmp_path / "session",
            emit=lambda event: None,
            approve=AsyncMock(),
            turn_settings=cli_turn.CliTurnSettings(interaction_mode=interaction_mode),
        )

    await asyncio.wait_for(turn("plan"), 20)
    started, alive = _servers(tmp_path)
    assert len(started) == 1
    assert alive == []

    if end == "account":
        monkeypatch.setattr(cli_turn, "_account_env", lambda *_: ({"TEST_ACCOUNT": "work"}, 0))
    second = asyncio.create_task(turn("default"))
    if end == "stop":
        prompt = "/api/session/ses_new/prompt"
        for _ in range(1000):
            if len(_sent(tmp_path, "POST", prompt)) == 2:
                break
            await asyncio.sleep(0.02)
        assert len(_sent(tmp_path, "POST", prompt)) == 2
        second.cancel()
    [result] = await asyncio.wait_for(asyncio.gather(second, return_exceptions=True), 20)
    expected = {"stop": asyncio.CancelledError, "error": ServiceError, "no_start": ServiceError}
    assert isinstance(result, expected.get(end, type(None))), repr(result)
    assert accounts[1] == ("work" if end == "account" else None)
    started, alive = _servers(tmp_path)
    assert len(started) == (3 if end == "no_resume" else 2)
    assert alive == []


async def test_a_command_note_is_a_message_of_its_own(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """OpenCode expands a command's text, so the note goes before it and does not start the agent.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    note = "Use the `subagent` tool. First task: !`touch a` $(touch b); $1"
    events = await _collect(
        session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS, command_note=note), "/review main"
    )
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    [stored] = _sent(tmp_path, "POST", "/api/session/ses_new/synthetic")
    assert note in stored["text"]
    assert stored["resume"] is False
    [command] = _sent(tmp_path, "POST", "/api/session/ses_new/command")
    assert command == {"name": "review", "text": "main", "files": []}
    paths = [json.loads(line)["path"] for line in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert paths.index("/api/session/ses_new/synthetic") < paths.index("/api/session/ses_new/command")


@pytest.mark.parametrize(
    ("plan", "kept", "sent"), [(True, None, ["plan"]), (False, "plan", ["build"]), (False, None, [])]
)
async def test_the_agent_follows_the_turns_mode(
    session: opencode.OpenCodeSession, tmp_path: Path, plan: bool, kept: str | None, sent: list[str]
) -> None:
    """A session keeps its agent, so a normal turn after a plan turn must leave the plan agent.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        plan: Whether the turn runs in plan mode.
        kept: The agent that the session has.
        sent: The agents that the turn must set.
    """
    config = _config(
        tmp_path,
        "error",
        {"FAKE_OC_AGENT": kept} if kept else None,
        resume_id="ses_new",
        interaction_mode="plan" if plan else "default",
    )
    await _collect(session, config)
    assert [body["agent"] for body in _sent(tmp_path, "POST", "/api/session/ses_new/agent")] == sent


@pytest.mark.parametrize("fork", [False, True])
async def test_the_agent_of_before_the_plan_comes_back(tmp_path: Path, fork: bool) -> None:
    """A chat on an agent of the user goes back to it after two plan turns, also in a copy of the session.

    Args:
        tmp_path: The test's folder.
        fork: Whether the last turn runs in a copy.
    """
    for kept, plan in (("mine", True), ("plan", True), ("plan", False)):
        extra = {"fork": True} if fork and not plan else {}
        turn = opencode.OpenCodeSession(_fake(tmp_path))
        try:
            await _collect(
                turn,
                _config(
                    tmp_path,
                    "error",
                    {"FAKE_OC_AGENT": kept},
                    resume_id="ses_new",
                    interaction_mode="plan" if plan else "default",
                    **extra,
                ),
            )
        finally:
            await turn.close()
    last = "ses_fork" if fork else "ses_new"
    assert _sent(tmp_path, "POST", f"/api/session/{last}/agent")[-1] == {"agent": "mine"}


@pytest.mark.parametrize(("message", "titles"), [("hi", ["Fix the login"]), ("", [])])
async def test_a_new_chat_gets_the_title_of_opencode(
    session: opencode.OpenCodeSession, tmp_path: Path, message: str, titles: list[str]
) -> None:
    """The end of the first turn reads the session's title, and a later turn does not.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        message: The first message of a new chat; empty in a later turn.
        titles: The titles that the chat gets.
    """
    config = _config(tmp_path, "text", {"FAKE_OC_TITLE": "Fix the login"}, title_message=message)
    events = await _collect(session, config)
    assert [event.title for event in events if isinstance(event, SessionTitled)] == titles
    assert events[-1] == TurnCompleted("ses_new", "end_turn")


@pytest.mark.parametrize(("turns", "before"), [(1, "msg_u2"), (2, "msg_note")])
async def test_a_rewind_forks_before_the_last_user_messages(
    session: opencode.OpenCodeSession, tmp_path: Path, turns: int, before: str
) -> None:
    """A rewind copies the session up to the boundary message, and a command's note goes with its command.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        turns: How many turns to take back.
        before: The first message that the copy leaves out.
    """
    await _collect(session, _config(tmp_path, "error", resume_id="ses_old", rollback_turns=turns))
    assert _sent(tmp_path, "POST", "/api/session/ses_old/fork") == [{"before": before}]
    assert len(_sent(tmp_path, "POST", "/api/session/ses_fork/prompt")) == 1


async def test_a_rewind_past_the_history_fails(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A boundary that is gone is a failed resume, not a turn on the wrong history.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "error", resume_id="ses_old", rollback_turns=3))
    assert [(e.stop_reason, e.resume_failed) for e in events] == [("error", True)]


async def test_list_models_waits_for_the_first_full_list(session: opencode.OpenCodeSession) -> None:
    """A new OpenCode 2 server answers with no models until its plugins are ready.

    Args:
        session: The session on the fake OpenCode 2.
    """
    assert await session.list_models() == [
        ProviderModel("opencode/ant", "Ant", default=True),
        ProviderModel("opencode/big-pickle", "Big Pickle", ("high",)),
    ]


# The starts of a live OpenCode 2.6.6 server, five times as fast: the server repeats a short list for seconds, its
# MCP servers come later than its first commands, and their commands come after they connect.
_FIRST = ["init", "review", "goal"]
_OWN = [*_FIRST, "deploy"]
_ALL = [*_OWN, "canvas:draw", "rea:trace"]
_WAIT = {"canvas": "pending", "rea": "pending", "aws": "pending", "pencil": "failed"}
_START = {
    "commands": [[0, []], [0.1, _FIRST], [0.6, _OWN], [1.4, _ALL]],
    "models": [[0, []], [0.15, ["shown-to-nobody", "big-pickle"]], [0.45, ["big-pickle"]]],
    "plugin": [[0, []], [0.7, ["core", "mine"]]],
    "mcp": [
        [0, {}],
        [0.7, _WAIT],
        [1.35, {**_WAIT, "canvas": "connected", "rea": "connected"}],
        [1.8, {"canvas": "connected", "rea": "connected", "aws": "failed", "pencil": "failed"}],
    ],
}
# One MCP server never gets ready.
_STUCK = {**_START, "mcp": _START["mcp"][:3]}


def _replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: dict[str, Any]) -> None:
    """Let the fake answer as a server of a given age.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Gives a fake that starts slowly the time that the record needs.
        start: The answers of each route, each with the age from which it counts.
    """
    (tmp_path / "start.json").write_text(json.dumps(start))
    monkeypatch.setattr(opencode_v2, "LIST_READY_SECONDS", 8.0)


async def _lists(session: opencode.OpenCodeSession, tmp_path: Path) -> list[tuple[list[str], bool]]:
    """Read each list that the menu gets.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.

    Returns:
        The names of each list without ``compact``, and whether it is full.
    """
    async with asyncio.timeout(20):
        return [([row.name for row in rows][:-1], full) async for rows, full in session.list_commands(tmp_path)]


async def test_the_models_are_the_ones_after_the_config_loaded(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For a moment a new server repeats every model that it knows, also the ones that the user cannot use.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    _replay(tmp_path, monkeypatch, _START)
    assert [model.id for model in await session.list_models()] == ["opencode/big-pickle"]


async def test_a_turn_does_not_wait_for_the_config_when_its_model_is_there() -> None:
    """The read of one model ends with the first answer that has it."""
    calls = []

    async def call(_method: str, path: str) -> dict[str, Any]:
        """Answer as a server that never loads its config.

        Args:
            _method: Not used.
            path: The route.

        Returns:
            One model, or no plugins.
        """
        calls.append(path)
        model = {"providerID": "opencode", "id": "ant", "enabled": True}
        return {"data": [model] if path == "/api/model" else []}

    found = await opencode_v2.OpenCodeV2(call).catalog_model({"providerID": "opencode", "modelID": "ant"})
    assert found is not None
    assert calls.count("/api/model") == 1


@pytest.mark.parametrize("start", [_START, _STUCK], ids=["recorded", "a server that never gets ready"])
async def test_the_menu_follows_a_server_through_its_start(
    start: dict[str, Any], session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The short list shows at once but does not count as full, however often the server repeats it.

    Args:
        start: The fake's start.
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    _replay(tmp_path, monkeypatch, start)
    lists = await _lists(session, tmp_path)
    assert lists[0] == (_FIRST, False)
    assert lists.count((_FIRST, False)) > 2
    assert [names for names, full in lists if full] == [_ALL]
    assert lists[-1][1]


@pytest.mark.parametrize("route", ["", "mcp", "plugin"], ids=["no MCP server", "no MCP route", "no plugin route"])
async def test_a_server_without_mcp_servers_does_not_wait_for_the_limit(
    route: str, session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read ends when the config is loaded, and the age decides for a server that does not tell.

    Args:
        route: The route that the fake does not have.
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    start = {**_START, "commands": [[0, _FIRST], [0.6, _OWN]], "mcp": [[0, {}]]}
    _replay(tmp_path, monkeypatch, {**start, **({route: [[0, "no route"]]} if route else {})})
    monkeypatch.setattr(opencode_v2, "_LOADED_SECONDS", 4.0 if route == "plugin" else 600.0)
    monkeypatch.setattr(opencode_v2, "LIST_READY_SECONDS", 600.0)
    lists = await _lists(session, tmp_path)
    assert [names for names, full in lists if full] == [_OWN]


async def test_an_empty_list_is_no_list(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app then keeps its last good list and soon asks again.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Makes the limit short.
    """
    monkeypatch.setattr(opencode_v2, "LIST_READY_SECONDS", 1.0)
    (tmp_path / "stages.json").write_text("[[]]")
    assert await _lists(session, tmp_path) == []


@pytest.mark.parametrize("start", [_START, _STUCK], ids=["recorded", "a server that never gets ready"])
async def test_a_command_that_loads_late_still_runs_once(
    start: dict[str, Any], session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn waits for the typed name while the server still starts, and reports a list that is not full.

    Args:
        start: The fake's start.
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    _replay(tmp_path, monkeypatch, start)
    events = await _collect(session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS), "/rea:trace now")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    sent = _sent(tmp_path, "POST", "/api/session/ses_new/command")
    assert sent == [{"name": "rea:trace", "text": "now", "files": []}]
    listed = [event for event in events if isinstance(event, CommandsListed)]
    assert [([row["name"] for row in event.rows], event.full) for event in listed] == [([*_ALL, "compact"], False)]


async def test_a_built_in_name_waits_for_the_config_of_the_user(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's file can replace a built-in command, and the approval card must show the command that runs.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    _replay(tmp_path, monkeypatch, _START)
    events = await _collect(session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS), "/review")
    [listed] = [event for event in events if isinstance(event, CommandsListed)]
    assert [row["name"] for row in listed.rows] == [*_OWN, "compact"]


@pytest.mark.parametrize("names", [["init"], "grows"], ids=["full", "grows"])
async def test_an_unknown_command_goes_out_as_text_after_a_bounded_wait(
    names: Any, session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name that never comes is text for OpenCode, also when the list never stops to change.

    Args:
        names: The fake's list.
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Makes the limit short.
    """
    monkeypatch.setattr(opencode_v2, "LIST_READY_SECONDS", 1.5)
    (tmp_path / "stages.json").write_text(json.dumps([names]))
    events = await _collect(session, _config(tmp_path, "text"), "/nothing")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    assert [event.full for event in events if isinstance(event, CommandsListed)] == [True]
    assert _sent(tmp_path, "POST", "/api/session/ses_new/command") == []
    assert [body["text"] for body in _sent(tmp_path, "POST", "/api/session/ses_new/prompt")] == ["/nothing"]


async def test_a_server_that_does_not_answer_the_models_does_not_hold_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One read of the models has a limit of its own.

    Args:
        monkeypatch: Makes the limit short.
    """
    monkeypatch.setattr(opencode_v2, "_READ_TIMEOUT_SECONDS", 0.05)

    async def call(_method: str, path: str) -> dict[str, Any]:
        """Answer the plugins only.

        Args:
            _method: Not used.
            path: The route.

        Returns:
            The plugins.
        """
        if path == "/api/model":
            await asyncio.Event().wait()
        return {"data": ["core"]}

    read = asyncio.create_task(opencode_v2.OpenCodeV2(call).models())
    done, _ = await asyncio.wait({read}, timeout=5)
    read.cancel()
    assert done
    with pytest.raises(TimeoutError):
        await read


async def test_a_stop_ends_the_read_of_the_model_at_once(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can stop the turn while the server does not answer about its model.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Makes the read never end.
    """
    monkeypatch.setattr(opencode, "_ABORT_TIMEOUT_SECONDS", 600.0)
    waits = asyncio.Event()

    async def hang(_server: opencode_v2.OpenCodeV2, _model: dict[str, str], _variant: str = "") -> None:
        """Tell the test about the read and never answer.

        Args:
            _server: Not used.
            _model: Not used.
            _variant: Not used.
        """
        waits.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(opencode_v2.OpenCodeV2, "catalog_model", hang)
    turn = asyncio.create_task(_collect(session, _config(tmp_path, "text"), "hi"))
    async with asyncio.timeout(15):
        await waits.wait()
        await session.interrupt()
        events = await turn
    assert events[-1] == TurnCompleted("ses_new", "interrupted")
    assert _sent(tmp_path, "POST", "/api/session/ses_new/prompt") == []


async def test_a_stop_ends_the_wait_for_a_late_command_at_once(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can stop the turn during the wait, and then the command is not called unknown.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Makes the wait much longer than the test.
    """
    for name in ("_POLL_SECONDS", "LIST_READY_SECONDS"):
        monkeypatch.setattr(opencode_v2, name, 600.0)
    commands = opencode_v2.OpenCodeV2.commands
    waits = asyncio.Event()

    async def tell(server: opencode_v2.OpenCodeV2) -> AsyncIterator[tuple[list[dict[str, Any]], bool, bool]]:
        """Tell the test when the turn wants another list.

        Args:
            server: The server.

        Yields:
            Each list.
        """
        async for listed in commands(server):
            yield listed
            waits.set()

    monkeypatch.setattr(opencode_v2.OpenCodeV2, "commands", tell)
    turn = asyncio.create_task(_collect(session, _config(tmp_path, "text"), "/nothing"))
    async with asyncio.timeout(15):
        await waits.wait()
        await session.interrupt()
        events = await turn
    assert events[-1] == TurnCompleted("ses_new", "interrupted")
    assert _sent(tmp_path, "POST", "/api/session/ses_new/command") == []
    assert _sent(tmp_path, "POST", "/api/session/ses_new/prompt") == []


@pytest.mark.parametrize("name", ["git/commit", "tmp/commit", "git:commit", "git.commit"])
async def test_a_command_in_a_subfolder_waits_for_the_config_of_the_user(
    name: str, session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server repeats a short list before it reads the user's own folder, and that list decides nothing.

    Args:
        name: The command, also below a folder that this computer has.
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        monkeypatch: Sets the waits.
    """
    _replay(tmp_path, monkeypatch, {**_START, "commands": [[0, []], [0.1, _FIRST], [0.65, [*_FIRST, name]]]})
    events = await _collect(session, _config(tmp_path, "text", mode=ChatMode.FULL_ACCESS), f"/{name} now")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    sent = _sent(tmp_path, "POST", "/api/session/ses_new/command")
    assert sent == [{"name": name, "text": "now", "files": []}]
    assert _sent(tmp_path, "POST", "/api/session/ses_new/prompt") == []


async def test_an_unknown_command_in_a_subfolder_goes_out_as_text(
    session: opencode.OpenCodeSession, tmp_path: Path
) -> None:
    """A nested name that OpenCode does not have is text, as another unknown name.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    events = await _collect(session, _config(tmp_path, "text"), "/no-such-root/commit now")
    assert events[-1] == TurnCompleted("ses_new", "end_turn")
    [prompt] = _sent(tmp_path, "POST", "/api/session/ses_new/prompt")
    assert prompt["text"] == "/no-such-root/commit now"


async def test_the_model_menu_waits_as_long_as_the_read_of_the_models(
    session: opencode.OpenCodeSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A config that loads after the limit of the other CLIs still gives the models.

    Args:
        session: Not used; it checks that no server stays.
        tmp_path: The test's folder.
        monkeypatch: Puts the fake on the PATH and makes the limit of the other CLIs short.
    """
    _replay(tmp_path, monkeypatch, _START)
    monkeypatch.setattr(opencode, "find_cli", lambda _binary: _fake(tmp_path))
    monkeypatch.setattr(registry, "_LIST_TIMEOUT_SECONDS", 0.3)
    rows, _ = await registry._rows(opencode.PROVIDER)
    assert [row["value"] for row in rows] == ["opencode/opencode/big-pickle"]
    assert opencode.PROVIDER.list_models_seconds > LIST_READY_SECONDS


async def test_an_effort_of_the_users_config_is_kept() -> None:
    """A model shows before the config that adds its efforts, so a missing effort counts only after that."""
    reads = {"/api/plugin": 0, "/api/model": 0}

    async def call(_method: str, path: str) -> dict[str, Any]:
        """Answer as a server that loads its config before the third read.

        Args:
            _method: Not used.
            path: The route.

        Returns:
            The plugins or the models.
        """
        reads[path] += 1
        loaded = reads["/api/plugin"] > 2
        if path == "/api/plugin":
            return {"data": ["core"] if loaded else []}
        variants = [{"id": "low"}, *([{"id": "mine"}] if loaded else [])]
        return {"data": [{"providerID": "opencode", "id": "ant", "enabled": True, "variants": variants}]}

    model = {"providerID": "opencode", "modelID": "ant"}
    found = await opencode_v2.OpenCodeV2(call).catalog_model(model, "mine")
    assert found is not None
    assert "mine" in found["variants"]
    assert reads["/api/model"] == 3
    found = await opencode_v2.OpenCodeV2(call).catalog_model(model, "gone")
    assert found is not None
    assert "gone" not in found["variants"]


async def test_a_file_path_does_not_wait_for_a_command(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A message that starts with a path is text, so it waits for the config only, not for the full list.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    await _collect(session, _config(tmp_path, "text"), "/etc/hosts is what?")
    assert len(_sent(tmp_path, "GET", "/api/command")) == 2
    assert len(_sent(tmp_path, "POST", "/api/session/ses_new/prompt")) == 1


@pytest.mark.parametrize(("kind", "limited"), [("provider.chatgpt-limit", True), ("provider.rate-limit", False)])
async def test_only_a_named_plan_limit_is_a_usage_limit(
    session: opencode.OpenCodeSession, tmp_path: Path, kind: str, limited: bool
) -> None:
    """The error's type tells a used-up plan from another error.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        kind: The type of the error.
        limited: Whether the plan is used up.
    """
    config = _config(tmp_path, "error")
    config.env["FAKE_OC_ERROR"] = kind
    events = await _collect(session, config)
    assert events == [
        *[UsageLimitReached(window="opencode")] * limited,
        TurnCompleted("ses_new", "error", "quota gone"),
    ]


@pytest.mark.parametrize(
    ("error", "resets_at"),
    [
        ({"type": "provider.go-limit", "message": "Go limit"}, None),
        ({"type": "provider.quota", "message": "Out of quota", "status": 429}, None),
        (
            {
                "type": "provider.rate-limit",
                "message": "Too many requests",
                "status": 429,
                "response": {"body": '{"error": {"type": "usage_limit_reached", "resets_at": 1797714000}}'},
            },
            1797714000.0,
        ),
    ],
)
async def test_a_retried_plan_limit_ends_the_turn(
    session: opencode.OpenCodeSession, tmp_path: Path, error: dict[str, Any], resets_at: float | None
) -> None:
    """A used-up plan that OpenCode 2 retries ends the turn with OpenCode's text.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
        error: The error of the retry.
        resets_at: The reset that the body gives.
    """
    config = _config(tmp_path, "retry")
    config.env["FAKE_OC_RETRY"] = json.dumps(error)
    events = await _collect(session, config)
    assert events == [UsageLimitReached(resets_at, "opencode"), TurnCompleted("ses_new", "error", error["message"])]


async def test_a_short_retry_goes_on(session: opencode.OpenCodeSession, tmp_path: Path) -> None:
    """A short rate limit that OpenCode 2 retries does not end the turn.

    Args:
        session: The session on the fake OpenCode 2.
        tmp_path: The test's folder.
    """
    config = _config(tmp_path, "retry")
    error = {"type": "provider.rate-limit", "message": "Rate limit exceeded", "status": 429}
    config.env.update(FAKE_OC_RETRY=json.dumps(error), FAKE_OC_PASSES="1")
    assert await _collect(session, config) == [TurnCompleted("ses_new")]


@pytest.mark.parametrize("steps", range(4))
@pytest.mark.parametrize("path", ["/api/plugin", "/api/model", "/api/mcp", "/api/command"])
async def test_a_cancel_that_comes_with_a_server_answer_ends_the_read(path: str, steps: int) -> None:
    """A cancel ends a read of the server's lists, also when the server answers with it.

    Args:
        path: The route whose answer comes with the cancel.
        steps: The loop steps between the answer and the cancel.
    """
    asked = asyncio.Event()
    answered = asyncio.Event()

    async def call(_method: str, route: str) -> dict[str, Any]:
        """Hold the answer of the tested route, and answer the others at once.

        Args:
            _method: Not used.
            route: The route.

        Returns:
            A plugin, or an empty list, with which the read goes on.
        """
        if route == path:
            asked.set()
            await answered.wait()
        return {"data": ["core"] if route == "/api/plugin" else []}

    async def read() -> None:
        """Read the list, and then go on with the turn."""
        server = opencode_v2.OpenCodeV2(call)
        if path == "/api/model":
            await server.models()
        else:
            await anext(server.commands())
        await asyncio.Event().wait()

    reading = asyncio.create_task(read())
    async with asyncio.timeout(5):
        await asked.wait()
    answered.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    reading.cancel()
    await asyncio.wait({reading}, timeout=0.2)
    ended = reading.cancelled()
    reading.cancel()
    assert ended


def _tool_event(step: str, message: str = "msg_a", session_id: str = "ses_1", **data: Any) -> dict[str, Any]:
    """Build one event of the call ``call_1``.

    Args:
        step: The event type after ``session.tool.``.
        message: The assistant message of the call.
        session_id: The session of the call.
        **data: The other fields.

    Returns:
        The event.
    """
    at = {"sessionID": session_id, "assistantMessageID": message, "id": "call_1", **data}
    return {"type": f"session.tool.{step}", "data": at}


async def test_a_call_id_that_a_model_uses_again_names_another_call() -> None:
    """Scope a call id by its message, also in the permission request that names the call."""
    v2 = opencode_v2.OpenCodeV2(AsyncMock(return_value={}))
    calls = []
    for message in ("msg_a", "msg_b"):
        [event] = await v2.translate(_tool_event("called", message, input={}))
        assert isinstance(event, dict)
        calls.append(event["properties"]["part"]["callID"])
    asked = {"id": "per_1", "sessionID": "ses_1", "source": {"type": "tool", "id": "call_1"}}
    [request] = await v2.translate({"type": "permission.asked", "data": asked})
    assert isinstance(request, dict)
    assert calls == ["msg_a:call_1", "msg_b:call_1"]
    assert request["properties"]["tool"] == {"callID": "msg_b:call_1"}


@pytest.mark.parametrize(
    ("name", "given", "metadata", "moves"),
    [
        ("shell", {}, {"shellID": "sh_1"}, 1),
        ("shell", {}, {}, 0),
        ("shell", {"background": True}, {"shellID": "sh_1"}, 0),
        ("subagent", {}, {"sessionID": "ses_c"}, 0),
        ("execute", {}, {"background": True}, 1),
        ("execute", {}, {}, 0),
    ],
)
@pytest.mark.parametrize("steer_first", [True, False])
async def test_a_steer_moves_the_running_command_to_the_background(
    name: str, given: dict[str, Any], metadata: dict[str, Any], moves: int, steer_first: bool
) -> None:
    """Move a running command or script that can move, when the steer comes before or during it.

    Args:
        name: The tool.
        given: The tool's input.
        metadata: The metadata of the call's progress.
        moves: How many moves OpenCode gets.
        steer_first: Whether the steer comes before the call.
    """
    call = AsyncMock(return_value={"data": {"id": "ses_1"}})
    v2 = opencode_v2.OpenCodeV2(call)
    await v2.create("/w", [])
    call.reset_mock()
    if steer_first:
        await v2.steered()
    await v2.translate(_tool_event("input.started", name=name))
    await v2.translate(_tool_event("called", input=given))
    for _ in range(2):
        await v2.translate(_tool_event("progress", metadata=metadata))
    if not steer_first:
        await v2.steered()
    assert [item.args for item in call.await_args_list] == [("POST", "/api/session/ses_1/background")] * moves


async def test_no_move_without_a_waiting_steer_or_a_running_command() -> None:
    """Move nothing after the model read the steer, after the command ended, and in a subagent's session."""
    call = AsyncMock(return_value={"data": {"id": "ses_1"}})
    v2 = opencode_v2.OpenCodeV2(call)
    await v2.create("/w", [])
    call.reset_mock()
    running: dict[str, Any] = {"metadata": {"shellID": "sh_1"}}
    await v2.steered()
    await v2.translate({"type": "session.inbox.delivered", "data": {"sessionID": "ses_1", "inboxID": "msg_u"}})
    await v2.translate(_tool_event("input.started", name="shell"))
    await v2.translate(_tool_event("progress", **running))
    await v2.translate(_tool_event("success", **running))
    await v2.steered()
    await v2.translate(_tool_event("input.started", session_id="ses_child", name="shell"))
    await v2.translate(_tool_event("progress", session_id="ses_child", **running))
    assert call.await_args_list == []
