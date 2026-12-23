"""Tests for code mode: a script of the model that calls the turn's tools.

The first group drives :class:`CodeMode` with the requests that the Pi
extension sends. The second group runs scripts in the pinned Pi, and needs
``PI_BINARY``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import dspy
import pytest

from ..agents import code_mode as code_mode_module
from ..agents import generalist as generalist_module
from ..agents.agent_program import AgentProgram
from ..agents.approval_choices import post_approval_choice
from ..agents.code_mode import (
    MAX_CALLS,
    MAX_CONCURRENT_CALLS,
    MAX_OUTPUT_CHARS,
    RUN_CODE_TOOL,
    CodeMode,
    observe_calls,
)
from ..agents.generalist import (
    _NO_SCRIPT_TOOLS,
    ApprovalRegistry,
    _needs_approval,
    _wrap_tool_with_approval,
    approval_key,
)
from ..agents.pi_react import run_react_turn_on_pi
from ..agents.read_only_tools import READ_ONLY_TOOLS
from .test_generalist_agent import _FakeSession, _make_fake_tool
from .test_pi_react import _handlers, _ScriptedLM

_REPLY = "assistant_message"
_REAL_PI = os.environ.get("PI_BINARY") or shutil.which("pi")
_needs_pi = pytest.mark.skipif(not _REAL_PI, reason="needs the pinned pi binary (set PI_BINARY)")
_READ = "read_repo_file"
_WRITE = "write_workspace_file"


class _Log:
    """Records when each tool ran."""

    def __init__(self, seconds: float = 0.05) -> None:
        """Start empty.

        Args:
            seconds: How long each call takes.
        """
        self.seconds = seconds
        self.lock = threading.Lock()
        self.now = 0
        self.most = 0
        self.steps: list[str] = []

    def run(self, name: str) -> None:
        """Take part in the overlap count for a while.

        Args:
            name: The call's name in the log.
        """
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.steps.append(f"+{name}")
        time.sleep(self.seconds)
        with self.lock:
            self.now -= 1
            self.steps.append(f"-{name}")


def _tools(log: _Log) -> list[dspy.Tool]:
    """Build one read tool and one write tool.

    Args:
        log: Records the calls.

    Returns:
        The tools.
    """

    def read(path: str) -> dict[str, str]:
        """Read a file.

        Args:
            path: The file.

        Returns:
            Its text.
        """
        log.run(path)
        return {"path": path, "text": f"text of {path}"}

    def write(path: str) -> str:
        """Write a file.

        Args:
            path: The file.

        Returns:
            A short note.
        """
        log.run(path)
        return f"wrote {path}"

    return [dspy.Tool(read, name=_READ), dspy.Tool(write, name=_WRITE)]


def _program(tools: list[dspy.Tool]) -> AgentProgram:
    """Build a chat program around the tools.

    Args:
        tools: The tools.

    Returns:
        The program.
    """
    return AgentProgram(cast(Any, dspy.Signature)(f"user_message: str -> {_REPLY}: str", "Be helpful."), tools=tools)


class _Driver:
    """Sends a script's requests as the Pi extension does."""

    def __init__(self, tools: list[dspy.Tool], events: list[dict[str, Any]] | None = None) -> None:
        """Bind code mode to a turn with the tools.

        Args:
            tools: The turn's tools.
            events: Receives the stream events.
        """
        self.events = events if events is not None else []
        self.code_mode = CodeMode(self.events.append, _NO_SCRIPT_TOOLS)
        self.handlers, _ = _handlers(_ScriptedLM([]), program=_program(tools))
        self.handlers.code_mode = self.code_mode
        names = {spec["name"]: spec for spec in self.handlers.tool_specs()}
        specs = [names[tool.name] for tool in tools]
        self.code_mode.bind(specs, self.handlers._run_nested, self.handlers._offer_code)

    async def start(self, run: str = "code-1") -> None:
        """Report a working machine and start a script.

        Args:
            run: The script's id.
        """
        offered = (await self.handlers.code_step({"step": "tools"}))["tools"]
        tools = [{"name": spec["name"], "js": spec["name"], "text": f"{spec['name']}(): x;"} for spec in offered]
        assert (await self.handlers.code_step({"step": "ready", "tools": tools}))["ok"]
        await self.handlers.code_step({"step": "start", "run": run, "title": "Read", "code": "return 1"})

    async def call(self, seq: int, name: str, path: str) -> dict[str, Any]:
        """Send one nested call.

        Args:
            seq: Its place in the script.
            name: The tool.
            path: The tool's argument.

        Returns:
            The reply.
        """
        body = {"step": "call", "run": "code-1", "seq": seq, "name": name, "args": {"path": path}}
        return await self.handlers.code_step(body)

    async def end(self, **outcome: Any) -> dict[str, Any]:
        """End the script.

        Args:
            **outcome: What the machine reports.

        Returns:
            The reply.
        """
        return await self.handlers.code_step({"step": "end", "run": "code-1", **outcome})


def _wire_tools(handlers: Any) -> set[str]:
    """List the tools that the model sees.

    Args:
        handlers: The turn's handlers.

    Returns:
        The tool names.
    """
    return {tool["function"]["name"] for tool in handlers._lm_kwargs["tools"]}


def test_a_read_only_tool_never_asks() -> None:
    """A tool that may overlap others has no approval in the strictest mode."""
    assert [name for name in sorted(READ_ONLY_TOOLS) if _needs_approval(name, "supervised")] == []


def test_a_turn_without_code_mode_keeps_its_tool_list() -> None:
    """With the setting off, the model sees exactly its normal tools."""
    handlers, _ = _handlers(_ScriptedLM([]), program=_program(_tools(_Log())))
    assert _wire_tools(handlers) == {_READ, _WRITE, "submit"}


async def test_code_step_is_refused_when_code_mode_is_off() -> None:
    """The bridge route does nothing for a turn without code mode."""
    handlers, _ = _handlers(_ScriptedLM([]), program=_program(_tools(_Log())))
    assert (await handlers.code_step({"step": "tools"}))["ok"] is False


async def test_the_tools_change_only_after_the_machine_works() -> None:
    """Until the extension reports a working machine, the model keeps its normal tools."""
    driver = _Driver(_tools(_Log()))
    assert _wire_tools(driver.handlers) == {_READ, _WRITE, "submit"}
    await driver.start()
    assert _wire_tools(driver.handlers) == {RUN_CODE_TOOL, "submit"}


async def test_a_long_tool_list_shows_only_the_core_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other tools cost only their name until a script searches for them."""
    monkeypatch.setattr(code_mode_module, "_DECLARATION_CHARS", 10)
    driver = _Driver(_tools(_Log()))
    await driver.start()
    spec = next(tool for tool in driver.handlers._lm_kwargs["tools"] if tool["function"]["name"] == RUN_CODE_TOOL)
    description = spec["function"]["description"]
    assert f"{_READ}(): x;" in description
    assert f"{_WRITE}(): x;" not in description
    assert description.endswith(_WRITE)
    found = await driver.handlers.code_step({"step": "search", "run": "code-1", "query": _WRITE})
    assert found["value"].startswith(f"{_WRITE}(): x;")


async def test_tools_that_ask_the_user_stay_direct() -> None:
    """A script cannot reach a tool that asks the user, and the model keeps it in its list."""
    ask = _make_fake_tool("ask_user")
    driver = _Driver([*_tools(_Log()), ask])
    await driver.start()
    assert _wire_tools(driver.handlers) == {RUN_CODE_TOOL, "ask_user", "submit"}
    reply = await driver.call(0, "ask_user", "x")
    assert reply == {"ok": False, "error": "ask_user cannot run in a script."}


@pytest.mark.parametrize(
    "name",
    [
        "create_artifact",
        "rewrite_artifact",
        "update_artifact",
        "job_start",
        "start_optimization",
        "submit_unified_run_optimize_post",
    ],
)
async def test_tools_with_a_card_of_their_own_stay_direct(name: str) -> None:
    """A nested call draws no card, so a script cannot reach a tool whose card the user needs.

    Args:
        name: The tool.
    """
    driver = _Driver([*_tools(_Log()), _make_fake_tool(name)])
    await driver.start()
    assert name in _wire_tools(driver.handlers)
    assert (await driver.call(0, name, "x"))["error"] == f"{name} cannot run in a script."


async def test_nested_reads_overlap_up_to_the_limit() -> None:
    """Many reads run at the same time, but never more than the limit."""
    log = _Log()
    driver = _Driver(_tools(log))
    await driver.start()
    replies = await asyncio.gather(*(driver.call(seq, _READ, f"f{seq}") for seq in range(20)))
    assert all(reply["ok"] for reply in replies)
    assert replies[3]["value"] == {"path": "f3", "text": "text of f3"}
    assert 1 < log.most <= MAX_CONCURRENT_CALLS


async def test_nested_writes_run_alone_and_in_order() -> None:
    """A write waits for each earlier call, also when the requests arrive in the wrong order."""
    log = _Log()
    driver = _Driver(_tools(log))
    await driver.start()
    calls = [(3, _READ, "r3"), (2, _WRITE, "w2"), (1, _WRITE, "w1"), (0, _READ, "r0")]
    await asyncio.gather(*(driver.call(*call) for call in calls))
    assert log.steps == ["+r0", "-r0", "+w1", "-w1", "+w2", "-w2", "+r3", "-r3"]


async def test_the_model_gets_only_the_output() -> None:
    """The nested results stay out of the reply; the chat row gets the same text."""
    driver = _Driver(_tools(_Log()))
    await driver.start()
    await driver.call(0, _READ, "a")
    assert await driver.end(ok=True, value={"n": 1}, output=["seen"]) == {"ok": True, "text": 'seen\n{"n": 1}'}
    start, end = (event["data"] for event in driver.events if event["event"].startswith("tool_"))
    assert (start["kind"], start["reason"], start["arguments"]["code"]) == ("code", "Read", "return 1")
    assert (end["id"], end["status"], end["result"]) == (start["id"], "ok", 'seen\n{"n": 1}')


async def test_a_long_output_is_cut_in_the_middle() -> None:
    """The model gets the start, the end and a note, not the whole text."""
    driver = _Driver(_tools(_Log()))
    await driver.start()
    text = (await driver.end(ok=True, value="a" * MAX_OUTPUT_CHARS + "z" * MAX_OUTPUT_CHARS, output=[]))["text"]
    assert len(text) < MAX_OUTPUT_CHARS + 300
    assert text.startswith("aaa")
    assert text.endswith("zzz")
    assert "characters cut here" in text


async def test_a_failed_script_names_the_calls_that_ran() -> None:
    """The model must know which changes took effect before the error."""
    driver = _Driver(_tools(_Log()))
    await driver.start()
    await driver.call(0, _WRITE, "a")
    reply = await driver.end(ok=False, error="boom", output=["half"])
    assert reply["ok"] is False
    assert "boom" in reply["error"]
    assert "half" in reply["error"]
    assert f"{_WRITE} ok" in reply["error"]


async def test_the_number_of_calls_has_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loop of calls stops with an error that the script sees.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_mode_module, "MAX_CALLS", 2)
    driver = _Driver(_tools(_Log()))
    await driver.start()
    replies = [await driver.call(seq, _READ, "a") for seq in range(3)]
    assert [reply["ok"] for reply in replies] == [True, True, False]
    assert "limit of 2 calls" in replies[2]["error"]


@pytest.mark.parametrize("limit", ["SCRIPT_SECONDS", "COMPUTE_SECONDS"])
async def test_the_clock_stops_a_script(monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    """The watch request answers with a reason when the time is up.

    Args:
        monkeypatch: Lowers the limit.
        limit: The limit under test.
    """
    monkeypatch.setattr(code_mode_module, limit, 0.05)
    monkeypatch.setattr(code_mode_module, "_TICK_SECONDS", 0.01)
    driver = _Driver(_tools(_Log()))
    await driver.start()
    reply = await asyncio.wait_for(driver.handlers.code_step({"step": "watch", "run": "code-1"}), 2)
    assert "seconds" in reply["reason"]
    assert (await driver.end(ok=False, error="aborted", output=[]))["error"].startswith(reply["reason"])


@pytest.mark.parametrize("ending", ["good", "error", "limit"])
async def test_the_end_reports_what_became_of_each_open_call(monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    """A write that finishes during the end is ok, and one that waited for its turn did not run.

    Args:
        monkeypatch: Lowers the limit.
        ending: How the script ends while the calls are open.
    """
    monkeypatch.setattr(code_mode_module, "_TICK_SECONDS", 0.01)
    log = _Log(seconds=0.3)
    driver = _Driver(_tools(log))
    await driver.start()
    calls = [asyncio.create_task(driver.call(seq, _WRITE, f"w{seq}")) for seq in range(2)]
    await asyncio.sleep(0.05)
    if ending == "limit":
        monkeypatch.setattr(code_mode_module, "SCRIPT_SECONDS", 0.01)
        await driver.handlers.code_step({"step": "watch", "run": "code-1"})
    reply = await driver.end(ok=ending == "good", value="x", error="boom", output=[], unsent=[_READ])
    await asyncio.gather(*calls)
    assert f"{_WRITE} ok, {_WRITE} did not run, {_READ} did not run." in reply["text" if reply["ok"] else "error"]
    assert log.steps == ["+w0", "-w0"]


async def test_an_interrupted_write_may_have_taken_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model must check a write whose end nobody saw.

    Args:
        monkeypatch: Shortens the wait for open calls.
    """
    monkeypatch.setattr(code_mode_module, "_CANCEL_WAIT_SECONDS", 0.02)
    driver = _Driver(_tools(_Log(seconds=0.4)))
    await driver.start()
    write = asyncio.create_task(driver.call(0, _WRITE, "w"))
    await asyncio.sleep(0.05)
    text = (await driver.end(ok=True, value="x", output=[]))["text"]
    assert f"{_WRITE} may have taken effect" in text
    assert not (await write)["ok"]


async def test_a_write_that_waited_for_the_user_did_not_run() -> None:
    """A script that ends before the user answers did not change anything."""
    log = _Log()
    events: list[dict[str, Any]] = []
    driver = _Driver(_gated(log, ApprovalRegistry(), observe_calls(events.append)), events)
    await driver.start()
    write = asyncio.create_task(driver.call(0, _WRITE, "a"))
    await _until_pending(events)
    text = (await driver.end(ok=True, value="x", output=[]))["text"]
    await write
    assert f"{_WRITE} did not run" in text
    assert log.steps == []


async def test_refused_calls_do_not_fill_the_error() -> None:
    """The error stays inside the output limit, however often the script tries again."""
    driver = _Driver(_tools(_Log(seconds=0)))
    await driver.start()
    await asyncio.gather(*(driver.call(seq, _READ, "a") for seq in range(400)))
    error = (await driver.end(ok=False, error="boom", output=["x" * MAX_OUTPUT_CHARS]))["error"]
    assert error.startswith("boom")
    assert error.count(f"{_READ} ok") == MAX_CALLS
    assert len(error) < MAX_OUTPUT_CHARS + 300


async def test_searches_have_the_same_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backend refuses searches past the limit, also when the extension does not.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_mode_module, "MAX_CALLS", 2)
    driver = _Driver(_tools(_Log()))
    await driver.start()
    body = {"step": "search", "run": "code-1", "query": _READ}
    assert [(await driver.handlers.code_step(body))["ok"] for _ in range(3)] == [True, True, False]


async def test_the_row_gets_a_state_and_the_parts_of_the_output() -> None:
    """The chat words the end itself, so the row's data has no text that is meant for the model."""
    driver = _Driver(_tools(_Log()))
    await driver.start()
    await driver.end(ok=True, value={"n": 1}, output=["seen"])
    assert driver.events[-1]["data"]["outcome"] == {"state": "ok", "output": ["seen", {"n": 1}]}
    await driver.start()
    await driver.end(ok=False, error="boom", output=["a", "b" * MAX_OUTPUT_CHARS])
    outcome = driver.events[-1]["data"]["outcome"]
    assert (outcome["state"], outcome["error"], outcome["cut"]) == ("error", "boom", True)
    assert sum(len(part) for part in outcome["output"]) == MAX_OUTPUT_CHARS
    await driver.start()
    await driver.end(ok=True, value=["c" * MAX_OUTPUT_CHARS], output=[])
    assert driver.events[-1]["data"]["outcome"] == {"state": "ok", "cut": True}


async def test_close_ends_the_row_of_a_stopped_turn() -> None:
    """Stop leaves no running row and no waiting call."""
    log = _Log()
    driver = _Driver(_tools(log))
    await driver.start()
    calls = [asyncio.create_task(driver.call(seq, _WRITE, f"w{seq}")) for seq in range(2)]
    await asyncio.sleep(0.02)
    driver.code_mode.close()
    replies = await asyncio.gather(*calls)
    assert not any(reply["ok"] for reply in replies)
    assert "+w1" not in log.steps
    assert driver.events[-1]["data"]["status"] == "stopped"


def _gated(log: _Log, registry: ApprovalRegistry, emit: Callable[[dict[str, Any]], None]) -> list[dspy.Tool]:
    """Wrap the tools with the chat's real approval gate.

    Args:
        log: Records the calls.
        registry: The approvals.
        emit: The turn's emitter.

    Returns:
        The gated tools.
    """

    def as_async(tool: dspy.Tool) -> dspy.Tool:
        """Make the tool awaitable, as the tools of an MCP session are.

        Args:
            tool: The tool.

        Returns:
            The same tool with an async function.
        """

        async def run(path: str) -> Any:
            """Run the tool's function in a thread.

            Args:
                path: The file.

            Returns:
                The function's result.
            """
            return await asyncio.to_thread(tool.func, path)

        return dspy.Tool(run, name=tool.name)

    return [
        _wrap_tool_with_approval(
            as_async(tool),
            trust_mode="supervised",
            registry=registry,
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            needs_approval=lambda name, _mode: name == _WRITE,
            approval_owner="user",
        )
        for tool in _tools(log)
    ]


async def _until_pending(events: list[dict[str, Any]]) -> str:
    """Wait for an approval card.

    Args:
        events: The stream events.

    Returns:
        The card's id.
    """
    for _ in range(400):
        for event in events:
            if event["event"] == "pending_approval":
                return event["data"]["id"]
        await asyncio.sleep(0.01)
    raise AssertionError("no approval card")


@pytest.mark.parametrize(("approved", "note"), [(True, None), (False, None), (False, "use b")])
async def test_an_approval_holds_a_nested_write(approved: bool, note: str | None) -> None:
    """A nested write shows the normal card and obeys the answer.

    A decline without a note stops the script. A decline with a note fails
    only that call.

    Args:
        approved: The user's answer.
        note: The user's note.
    """
    log = _Log()
    registry = ApprovalRegistry()
    events: list[dict[str, Any]] = []
    driver = _Driver(_gated(log, registry, observe_calls(events.append)), events)
    await driver.start()
    watch = asyncio.create_task(driver.handlers.code_step({"step": "watch", "run": "code-1"}))
    write = asyncio.create_task(driver.call(0, _WRITE, "a"))
    card = await _until_pending(events)
    await asyncio.sleep(0.05)
    assert log.steps == []
    if note:
        post_approval_choice("user", card, "once", note)
    registry.resolve(approval_key(card, "user"), approved)
    reply = await write
    rows = [event["data"] for event in events if event["event"] == "tool_start"]
    assert [row.get("parent_id") for row in rows] == [None, "code-1"]
    assert reply["ok"] is approved
    assert bool(log.steps) is approved
    if approved or note:
        assert (await driver.call(1, _READ, "b"))["ok"]
        assert (await driver.end(ok=True, value=1, output=[]))["ok"]
        assert (await watch)["reason"] == ""
    else:
        assert "declined" in (await watch)["reason"]
        assert not (await driver.call(1, _READ, "b"))["ok"]
        await driver.end(ok=False, error="aborted", output=[])
        assert events[-1]["data"]["status"] == "stopped"
        assert events[-1]["data"]["outcome"] == {"state": "declined"}


async def test_a_wait_for_the_user_stops_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow answer does not use up the script's time.

    Args:
        monkeypatch: Lowers the limits.
    """
    monkeypatch.setattr(code_mode_module, "SCRIPT_SECONDS", 0.3)
    monkeypatch.setattr(code_mode_module, "_TICK_SECONDS", 0.01)
    registry = ApprovalRegistry()
    events: list[dict[str, Any]] = []
    driver = _Driver(_gated(_Log(), registry, observe_calls(events.append)), events)
    await driver.start()
    watch = asyncio.create_task(driver.handlers.code_step({"step": "watch", "run": "code-1"}))
    write = asyncio.create_task(driver.call(0, _WRITE, "a"))
    card = await _until_pending(events)
    await asyncio.sleep(0.6)
    assert not watch.done()
    registry.resolve(approval_key(card, "user"), True)
    assert (await write)["ok"]
    await driver.end(ok=True, value=1, output=[])
    await watch


async def _drive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    """Run one chat turn up to the harness and record what the harness gets.

    Args:
        monkeypatch: Replaces the MCP session and both harnesses.
        tmp_path: A CLI turn's folder.
        **kwargs: More arguments of the turn.

    Returns:
        The program's tools, its prompt and the harness options.
    """
    seen: dict[str, Any] = {}

    @asynccontextmanager
    async def fake_session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_FakeSession]:
        """Yield the fake session in place of a Streamable-HTTP client.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _FakeSession(["list_models_for_agent"])

    async def turn(react: Any, *_args: Any, **options: Any) -> str:
        """Record the harness's arguments.

        Args:
            react: The turn's program.
            *_args: Ignored.
            **options: The harness options.

        Returns:
            The reply.
        """
        seen["tools"] = {name: tool.args for name, tool in react.tools.items()}
        seen["prompt"] = react.signature.instructions
        seen["options"] = options
        return "Done."

    monkeypatch.setattr(generalist_module, "_mcp_session", fake_session)
    monkeypatch.setattr(dspy.Tool, "from_mcp_tool", staticmethod(lambda session, spec: _make_fake_tool(spec.name)))
    monkeypatch.setattr(generalist_module, "_cli_folder", lambda state, target: (tmp_path, None))
    monkeypatch.setattr(generalist_module, "run_host_cli_turn", turn)
    monkeypatch.setattr(generalist_module, "run_react_turn_on_pi", turn)
    await generalist_module._drive_generalist_agent(
        mcp_url="http://unused/mcp/",
        chat_history=[],
        user_message="hi",
        trust_mode="supervised",
        registry=ApprovalRegistry(),
        emit=lambda _event: None,
        reply_language="English",
        **cast(Any, {"wizard_state": {}, "lm": None, **kwargs}),
    )
    return seen


@pytest.mark.parametrize("cli_model", ["claude-code/sonnet", "codex-cli/gpt-5", "cursor-cli/auto", "opencode/x"])
async def test_a_host_cli_turn_ignores_the_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cli_model: str
) -> None:
    """A CLI gets the same tools, prompts and options with the setting on and off.

    Args:
        monkeypatch: Replaces the harnesses.
        tmp_path: The CLI turn's folder.
        cli_model: The chat's model.
    """
    off = await _drive(monkeypatch, tmp_path, cli_model=cli_model)
    on = await _drive(monkeypatch, tmp_path, cli_model=cli_model, code_mode=True)
    assert on["tools"] == off["tools"]
    assert on["prompt"] == off["prompt"]
    assert on["options"].keys() == off["options"].keys()
    # The callbacks are new closures in each turn; all other options are plain data.
    plain = {key for key, value in off["options"].items() if not callable(value)}
    assert {key: on["options"][key] for key in plain} == {key: off["options"][key] for key in plain}


async def test_only_a_chat_turn_gets_code_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The setting reaches the harness on a chat turn, and not on a setup screen.

    Args:
        monkeypatch: Replaces the harnesses.
        tmp_path: Unused CLI folder.
    """
    lm = _ScriptedLM([])
    assert (await _drive(monkeypatch, tmp_path, lm=lm))["options"]["code_mode"] is None
    assert (await _drive(monkeypatch, tmp_path, lm=lm, code_mode=True))["options"]["code_mode"] is not None
    screen = {"wizard_screen": "goal"}
    seen = await _drive(monkeypatch, tmp_path, lm=lm, code_mode=True, wizard_state=screen)
    assert seen["options"]["code_mode"] is None


async def test_early_calls_do_not_depend_on_code_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The setting reaches the harness with code mode off and on, and it is off by default.

    Args:
        monkeypatch: Replaces the harnesses.
        tmp_path: Unused CLI folder.
    """
    lm = _ScriptedLM([])
    assert (await _drive(monkeypatch, tmp_path, lm=lm))["options"]["speculative_calls"] is False
    for code_mode in (False, True):
        seen = await _drive(monkeypatch, tmp_path, lm=lm, code_mode=code_mode, speculative_calls=True)
        assert seen["options"]["speculative_calls"] is True
        assert (seen["options"]["code_mode"] is not None) is code_mode


async def _pi_turn(
    code: str, tools: list[dspy.Tool], *, events: list[dict[str, Any]] | None = None
) -> tuple[str, _ScriptedLM]:
    """Run one script in the real Pi.

    Args:
        code: The script.
        tools: The turn's tools.
        events: Receives the stream events.

    Returns:
        What the model read as the script's result, and the model.
    """
    events = events if events is not None else []
    lm = _ScriptedLM([(RUN_CODE_TOOL, {"title": "t", "code": code}), ("submit", {_REPLY: "done"})])
    reply = await run_react_turn_on_pi(
        _program(tools),
        {"user_message": "go"},
        cast(Any, lm),
        emit=events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
        code_mode=CodeMode(events.append, _NO_SCRIPT_TOOLS),
    )
    assert reply == "done"
    assert _WRITE not in {tool["function"]["name"] for tool in lm.requests[0]["tools"]}
    results = [message for message in lm.requests[1]["messages"] if message["role"] == "tool"]
    return results[-1]["content"], lm


@_needs_pi
async def test_real_pi_runs_a_script_with_parallel_reads() -> None:
    """The reads of one ``Promise.all`` overlap, and only the output reaches the model."""
    log = _Log()
    code = f"""
const files = await Promise.all(["a", "b", "c", "d"].map((path) => tools.{_READ}({{ path }})));
await tools.{_WRITE}({{ path: "w" }});
return files.map((file) => file.path).join("+");
"""
    text, _ = await _pi_turn(code, _tools(log))
    assert text == "a+b+c+d"
    assert log.most > 1
    assert log.steps[-2:] == ["+w", "-w"]


@_needs_pi
async def test_real_pi_script_reaches_nothing_but_the_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """The code sees no process, environment, files, network or modules.

    Args:
        monkeypatch: Puts a secret in the backend's environment.
    """
    monkeypatch.setenv("SKYNET_TEST_SECRET", "hidden-value")
    code = """
const found = ["process", "require", "fetch", "Deno", "Bun", "XMLHttpRequest", "WebSocket", "setTimeout"]
  .filter((name) => typeof globalThis[name] !== "undefined");
let module = "refused";
try { await import("node:fs"); module = "loaded"; } catch {}
const outer = (() => {}).constructor("return typeof process")();
return JSON.stringify({ found, module, outer });
"""
    text, lm = await _pi_turn(code, _tools(_Log()))
    assert json.loads(text) == {"found": [], "module": "refused", "outer": "undefined"}
    assert "hidden-value" not in json.dumps(lm.requests, default=str)


@_needs_pi
async def test_real_pi_script_catches_a_failed_call_and_keeps_data() -> None:
    """A tool error is a normal exception, and ``store`` keeps JSON data."""

    def broken(path: str) -> str:
        """Fail.

        Args:
            path: Ignored.

        Raises:
            ValueError: Always.
        """
        raise ValueError(f"no {path}")

    code = f"""
store("n", 7);
try {{ await tools.{_READ}({{ path: "a" }}); }} catch (error) {{ return `${{error.message}} ${{load("n")}}`; }}
"""
    text, _ = await _pi_turn(code, [dspy.Tool(broken, name=_READ)])
    assert "no a" in text
    assert text.endswith("7")


@_needs_pi
async def test_real_pi_stops_an_endless_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock ends a loop that never calls a tool, and the turn goes on.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_mode_module, "COMPUTE_SECONDS", 0.5)
    text, _ = await _pi_turn("while (true) {}", _tools(_Log()))
    assert "computed for" in text


@_needs_pi
async def test_real_pi_stop_ends_the_script_and_its_calls() -> None:
    """A cancelled turn ends the calls and the row, and starts nothing after."""
    log = _Log()
    events: list[dict[str, Any]] = []
    code = f'for (let i = 0; i < 50; i++) await tools.{_WRITE}({{ path: "w" + i }});'
    turn = asyncio.create_task(_pi_turn(code, _tools(log), events=events))
    for _ in range(2000):
        if log.steps:
            break
        await asyncio.sleep(0.01)
    seen = len(log.steps)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    ran = len(log.steps)
    await asyncio.sleep(0.3)
    # A write logs its start and its end; only the one that ran at the stop may finish.
    assert len(log.steps) == ran <= seen + 3
    ends = [event["data"] for event in events if event["event"] == "tool_end"]
    assert ends[-1]["status"] == "stopped"


@_needs_pi
async def test_real_pi_without_the_machine_keeps_the_normal_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """When no tool can run in a script, the turn works as if code mode were off.

    Args:
        monkeypatch: Makes the switch fail.
    """
    monkeypatch.setattr(CodeMode, "_ready", lambda self, tools: {"ok": False, "error": "no"})
    lm = _ScriptedLM([(_READ, {"path": "a"}), ("submit", {_REPLY: "done"})])
    reply = await run_react_turn_on_pi(
        _program(_tools(_Log())),
        {"user_message": "go"},
        cast(Any, lm),
        emit=lambda _event: None,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
        code_mode=CodeMode(lambda _event: None, _NO_SCRIPT_TOOLS),
    )
    assert reply == "done"
    assert {tool["function"]["name"] for tool in lm.requests[0]["tools"]} == {_READ, _WRITE, "submit"}


@_needs_pi
@pytest.mark.parametrize(("second", "overlaps"), [(_READ, True), (_WRITE, False)])
async def test_real_pi_direct_reads_of_one_reply_overlap(second: str, overlaps: bool) -> None:
    """Without code mode, reads of one reply overlap, and a reply with a write keeps its order.

    Args:
        second: The tool of the reply's second call.
        overlaps: Whether the two calls run at the same time.
    """
    log = _Log()
    lm = _ScriptedLM([[(_READ, {"path": "a"}), (second, {"path": "b"})], ("submit", {_REPLY: "done"})])
    reply = await run_react_turn_on_pi(
        _program(_tools(log)),
        {"user_message": "go"},
        cast(Any, lm),
        emit=lambda _event: None,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
    )
    assert reply == "done"
    assert (log.most > 1) is overlaps
    if not overlaps:
        assert log.steps == ["+a", "-a", "+b", "-b"]


@_needs_pi
@pytest.mark.parametrize("kind", ["read", "search", "mixed"])
async def test_real_pi_sends_only_a_few_requests_at_a_time(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """A burst of calls waits inside the machine, because the backend's connections serve all users.

    Args:
        monkeypatch: Counts the open requests.
        kind: What the script starts at the same time.
    """
    now = most = total = 0
    real_step = CodeMode.step

    async def step(self: CodeMode, body: dict[str, Any]) -> dict[str, Any]:
        """Count one open request.

        Args:
            self: The turn's code mode.
            body: The request.

        Returns:
            The real answer.
        """
        nonlocal now, most, total
        if body["step"] not in ("call", "search"):
            return await real_step(self, body)
        now, total = now + 1, total + 1
        most = max(most, now)
        try:
            await asyncio.sleep(0.005)
            return await real_step(self, body)
        finally:
            now -= 1

    monkeypatch.setattr(CodeMode, "step", step)
    read, write = f'tools.{_READ}({{ path: "r" + i }})', f'tools.{_WRITE}({{ path: "w" + i }})'
    search = f'tools.search_tools({{ query: "{_READ}" }})'
    one = {"read": read, "search": search, "mixed": f"i % 3 ? {read} : {write}"}[kind]
    log = _Log(seconds=0.001)
    code = f"""
const all = await Promise.allSettled(Array.from({{ length: 600 }}, (_, i) => {one}));
return all.filter((one) => one.status === "fulfilled").length + " " + all.at(-1).reason.message;
"""
    text, _ = await _pi_turn(code, _tools(log))
    assert text.startswith(f"{MAX_CALLS} The script reached its limit of {MAX_CALLS} calls")
    assert total == MAX_CALLS
    assert 1 < most <= MAX_CONCURRENT_CALLS
    if kind == "mixed":
        writes = [at for at, name in enumerate(log.steps) if name.startswith("+w")]
        order = [int(log.steps[at][2:]) for at in writes]
        assert order == sorted(order)
        assert [log.steps[at + 1] for at in writes] == [f"-w{seq}" for seq in order]


@_needs_pi
async def test_real_pi_reports_calls_that_never_became_a_request() -> None:
    """The model learns that the calls in the queue did not run."""
    log = _Log(seconds=0.1)
    code = f'for (let i = 0; i < 20; i++) tools.{_WRITE}({{ path: "w" + i }}); return "x";'
    text, _ = await _pi_turn(code, _tools(log))
    assert text.count(f"{_WRITE} did not run") + text.count(f"{_WRITE} ok") == 20
    assert log.steps.count("+w0") == 1
    assert "+w19" not in log.steps


@_needs_pi
async def test_real_pi_gives_each_script_its_own_row() -> None:
    """A provider that repeats a call id does not merge two scripts into one row."""

    class RepeatedId(_ScriptedLM):
        """A model whose provider gives every call the same id."""

        def forward(self, prompt: Any = None, messages: Any = None, **kwargs: Any) -> Any:
            """Answer the next step of the script.

            Args:
                prompt: Unused.
                messages: The chat messages.
                **kwargs: Provider options.

            Returns:
                The reply, with the repeated id.
            """
            response = super().forward(prompt, messages, **kwargs)
            for call in response.choices[0].message.tool_calls or []:
                call.id = "call_0"
            return response

    events: list[dict[str, Any]] = []
    lm = RepeatedId(
        [
            (RUN_CODE_TOOL, {"title": "one", "code": "return 1"}),
            (RUN_CODE_TOOL, {"title": "two", "code": "return 2"}),
            ("submit", {_REPLY: "done"}),
        ]
    )
    await run_react_turn_on_pi(
        _program(_tools(_Log())),
        {"user_message": "go"},
        cast(Any, lm),
        emit=events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
        code_mode=CodeMode(events.append, _NO_SCRIPT_TOOLS),
    )
    sent = [call["id"] for message in lm.requests[-1]["messages"] for call in message.get("tool_calls") or []]
    assert sent == ["call_0", "call_0"]
    assert len({event["data"]["id"] for event in events if event["event"] == "tool_start"}) == 2
