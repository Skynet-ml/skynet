"""Tests for the T3-style features of a host CLI chat turn.

A fake provider declares a chosen set of capabilities and plays a script of
provider events. The tests cover the stream event of every provider event,
text coalescing, the user's answers to CLI questions, steering, stop, attached
files and the per-turn settings that reach the session config.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import dspy
import pytest

from core.api.tests.turn_ends import quiet_background
from core.exceptions import ServiceError
from core.local import cli_busy
from core.local.chat_providers import codex, kept_clis, opencode, pi, registry
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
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
    ProviderModel,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SessionTitled,
    TextDelta,
    ToolFinished,
    ToolOutputDelta,
    ToolStarted,
    TurnCompleted,
    UsageUpdated,
    UserInputRequested,
)
from core.models import ModelConfig
from core.service_gateway.agents import cli_turn, generalist
from core.service_gateway.agents.agent_program import SUBMIT_TOOL
from core.service_gateway.agents.compaction import history_with_summary
from core.service_gateway.agents.model_text import split_model_text
from core.service_gateway.agents.steering import STEER_APPLIED_EVENT, SteerInbox, SteerStore
from core.service_gateway.agents.subagent_runs import cut_utf16

Script = Callable[[SessionConfig, "_Provider"], AsyncIterator[ProviderEvent]]


class _Provider:
    """A provider session that plays one script and records every call."""

    provider_id = "fake"

    def __init__(self, script: Script, steer_result: bool) -> None:
        """Bind the session to its script.

        Args:
            script: The turn's events.
            steer_result: What ``steer`` returns.
        """
        self.script = script
        self.steer_result = steer_result
        self.configs: list[SessionConfig] = []
        self.prompts: list[str] = []
        self.calls: list[str] = []
        self.inputs: dict[str, dict[str, list[str]]] = {}
        self.steers: list[str] = []
        self.steered = asyncio.Event()
        self.interrupted = asyncio.Event()
        self.answered = asyncio.Event()

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Record the turn and play the script.

        Args:
            config: The session config.
            prompt: The user message.

        Yields:
            The script's events.
        """
        self.configs.append(config)
        self.prompts.append(prompt)
        async for event in self.script(config, self):
            yield event

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Fail like an approval that must not happen.

        Args:
            request_id: Unused.
            decision: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("no approval expected")

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Record the user's answers.

        Args:
            request_id: The CLI's request.
            answers: The answers by question id.

        Returns:
            ``True``.
        """
        self.inputs[request_id] = answers
        self.answered.set()
        return True

    async def steer(self, text: str) -> bool:
        """Record a mid-turn message.

        Args:
            text: The message.

        Returns:
            The configured result.
        """
        self.steers.append(text)
        self.steered.set()
        return self.steer_result

    async def interrupt(self) -> None:
        """Record the interrupt and let the script end the turn."""
        self.calls.append("interrupt")
        self.interrupted.set()

    async def close(self) -> None:
        """Record the close."""
        self.calls.append("close")


class _Factory:
    """A provider factory with a chosen set of capabilities."""

    provider_id = "fake"
    label = "Fake CLI"
    binary = "fake"

    def __init__(self, script: Script, capabilities: frozenset[str], steer_result: bool) -> None:
        """Bind the factory to its script and capabilities.

        Args:
            script: The turn's events.
            capabilities: The declared optional features.
            steer_result: What each session's ``steer`` returns.
        """
        self.script = script
        self.capabilities = capabilities
        self.steer_result = steer_result
        self.sessions: list[_Provider] = []

    def available(self) -> bool:
        """Report the fake as installed.

        Returns:
            True.
        """
        return True

    async def list_models(self) -> list[ProviderModel]:
        """List one model.

        Returns:
            The model.
        """
        return [ProviderModel(id="m1", label="Model One")]

    def create(self) -> _Provider:
        """Start a session.

        Returns:
            The session.
        """
        self.sessions.append(_Provider(self.script, self.steer_result))
        return self.sessions[-1]


def _install(
    monkeypatch: pytest.MonkeyPatch,
    script: Script,
    capabilities: frozenset[str] = frozenset(),
    steer_result: bool = True,
) -> _Factory:
    """Register a fake provider as the only host CLI provider.

    Args:
        monkeypatch: Replaces the registry's providers.
        script: The turn's events.
        capabilities: The declared optional features.
        steer_result: What ``steer`` returns.

    Returns:
        The factory.
    """
    factory = _Factory(script, capabilities, steer_result)
    monkeypatch.setattr(registry, "PROVIDERS", {factory.provider_id: factory})
    return factory


def _events(*events: ProviderEvent) -> Script:
    """Build a script that yields fixed events.

    Args:
        *events: The events.

    Returns:
        The script.
    """

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Yield the fixed events.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The events.
        """
        for event in events:
            yield event

    return script


def _program() -> Any:
    """Build a program double with only the ``submit`` tool.

    Returns:
        An object with a ``tools`` mapping, which is all the runner reads.
    """
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
    return SimpleNamespace(tools={SUBMIT_TOOL: submit}, owed=None)


async def _turn(
    tmp_path: Path,
    events: list[dict[str, Any]],
    *,
    ask_input: cli_turn.AskInput | None = None,
    steer_inbox: SteerInbox | None = None,
    settings: cli_turn.CliTurnSettings | None = None,
    history: list[dict] | None = None,
    helper: bool = False,
    model: str = "fake/m1",
    message: str = "hi",
    mode: ChatMode = ChatMode.AUTO,
) -> str:
    """Run one turn of the chat ``c-1`` on the fake provider.

    Args:
        tmp_path: Holds the chat's session file.
        events: Receives the emitted events.
        ask_input: Answers the CLI's questions.
        steer_inbox: The turn's steer inbox.
        settings: The composer's options and files.
        history: The chat's earlier turns.
        helper: Run a helper agent of the chat, which has no session file.
        model: The composer's pick.
        message: The user's message.
        mode: The runtime mode.

    Returns:
        The reply.
    """

    async def no_approval(_pending: dict[str, Any]) -> tuple[bool, str]:
        """Fail like an approval that must not happen.

        Args:
            _pending: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("no approval expected")

    return await cli_turn.run_host_cli_turn(
        _program(),
        model=model,
        cwd=tmp_path,
        mode=mode,
        system_prompt="Be brief.",
        history=history or [],
        fields={"user_message": message},
        state_file=None if helper else tmp_path / "cli-session.json",
        conversation_id="c-1",
        emit=events.append,
        approve=no_approval,
        ask_input=ask_input,
        steer_inbox=steer_inbox,
        turn_settings=settings,
    )


async def test_every_provider_event_maps_to_its_chat_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each provider event gets its stream event, text of one phase merges into one patch, and usage comes once at the end.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    _install(
        monkeypatch,
        _events(
            TextDelta("Look", phase="commentary"),
            TextDelta("ing.", phase="commentary"),
            ToolStarted("c1", "Bash", "ls", {"command": "ls"}, kind="command"),
            ToolOutputDelta("c1", "a.txt\n"),
            ToolFinished("c1", "a.txt", False, exit_code=0),
            UsageUpdated(50, context_window=1000, input_tokens=30, output_tokens=20),
            ToolStarted("c2", "Task", "sub", {}, kind="subagent"),
            TextDelta("inner", parent_call_id="c2"),
            ToolStarted("c3", "Edit", "a.py", {"path": "a.py"}, kind="file_change", parent_call_id="c2"),
            ToolFinished(
                "c3",
                "ok",
                False,
                changes=(FileChange("a.py", "modify", "-a\n+b"), FileChange("c.py", "move", "", "b.py")),
            ),
            ToolFinished("c2", "done", False),
            PlanUpdated((PlanStep("read", "completed"), PlanStep("edit", "in_progress")), "Two steps."),
            PlanUpdated((PlanStep("read", "completed"),), status="superseded"),
            UsageUpdated(100, context_window=1000, input_tokens=60, output_tokens=40),
            ContextCompacting(),
            ContextCompacted("manual", "short"),
            ContextCompacting(active=False),
            Notice("warning", "slow down", kind="rate_limit", retry_in_s=2.0),
            PromptSuggestions(("next?",)),
            GoalUpdated("ship it", "active"),
            BackgroundEnded("c0", "completed"),
            TextDelta("Do", phase="final"),
            TextDelta("ne.", phase="final"),
            TurnCompleted(resume_id="s-1"),
        ),
    )
    events: list[dict[str, Any]] = []
    reply = await _turn(tmp_path, events)
    assert reply == "Done."
    assert [e for e in events if e["event"] != "cli_session"] == [
        {"event": "message_patch", "data": {"chunk": "Looking.", "phase": "commentary"}},
        {
            "event": "tool_start",
            "data": {
                "id": "c1",
                "tool": "Bash",
                "arguments": {"command": "ls"},
                "reason": "ls",
                "native": True,
                "kind": "command",
            },
        },
        {"event": "tool_output", "data": {"id": "c1", "chunk": "a.txt\n"}},
        {"event": "tool_end", "data": {"id": "c1", "tool": "Bash", "status": "ok", "result": "a.txt", "exit_code": 0}},
        {
            "event": "tool_start",
            "data": {
                "id": "c2",
                "tool": "Task",
                "arguments": {},
                "reason": "sub",
                "native": True,
                "kind": "subagent",
                "stoppable": False,
            },
        },
        {"event": "message_patch", "data": {"chunk": "inner", "parent_id": "c2"}},
        {
            "event": "tool_start",
            "data": {
                "id": "c3",
                "tool": "Edit",
                "arguments": {"path": "a.py"},
                "reason": "a.py",
                "native": True,
                "kind": "file_change",
                "parent_id": "c2",
            },
        },
        {
            "event": "tool_end",
            "data": {
                "id": "c3",
                "tool": "Edit",
                "status": "ok",
                "result": "ok",
                "changes": [
                    {"path": "a.py", "change": "modify", "diff": "-a\n+b"},
                    {"path": "c.py", "change": "move", "diff": "", "old_path": "b.py"},
                ],
            },
        },
        {"event": "tool_end", "data": {"id": "c2", "tool": "Task", "status": "ok", "result": "done"}},
        {
            "event": "todo_update",
            "data": {
                "explanation": "Two steps.",
                "steps": [{"step": "read", "status": "completed"}, {"step": "edit", "status": "in_progress"}],
                "status": "active",
            },
        },
        {
            "event": "todo_update",
            "data": {"explanation": "", "steps": [{"step": "read", "status": "completed"}], "status": "superseded"},
        },
        {"event": "compaction_start", "data": {"source": "cli", "reason": "threshold"}},
        {"event": "compaction", "data": {"source": "cli", "trigger": "manual", "summary": "short"}},
        {"event": "compaction_error", "data": {"source": "cli", "reason": "threshold"}},
        {
            "event": "provider_notice",
            "data": {"level": "warning", "kind": "rate_limit", "message": "slow down", "retry_in_s": 2.0},
        },
        {"event": "prompt_suggestions", "data": {"suggestions": ["next?"]}},
        {"event": "goal_update", "data": {"objective": "ship it", "status": "active"}},
        {"event": "background_end", "data": {"id": "c0", "outcome": "completed"}},
        {"event": "message_patch", "data": {"chunk": "Done.", "phase": "final"}},
        {
            "event": "context_usage",
            "data": {
                "used_tokens": 100,
                "context_window": 1000,
                "auto_compact_threshold": None,
                "buffer_tokens": None,
                "rows": [],
                "input_tokens": 60,
                "cached_input_tokens": None,
                "output_tokens": 40,
                "reasoning_tokens": None,
                "cost_usd": None,
                # The two model calls of the turn: 30 + 60 and 20 + 40.
                "turn_tokens": {
                    "input_tokens": 90,
                    "cached_input_tokens": None,
                    "output_tokens": 60,
                    "reasoning_tokens": None,
                },
            },
        },
    ]


async def test_a_plan_mode_turn_returns_the_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A proposed plan streams as a ``plan`` event, and it is the reply when the CLI writes no other text.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(
        monkeypatch, _events(ProposedPlan("1. Edit a.py"), TurnCompleted(resume_id=None)), frozenset({"plan_mode"})
    )
    events: list[dict[str, Any]] = []
    reply = await _turn(tmp_path, events, settings=cli_turn.CliTurnSettings(interaction_mode="plan"))
    assert reply == "1. Edit a.py"
    assert [e for e in events if e["event"] != "cli_session"] == [{"event": "plan", "data": {"text": "1. Edit a.py"}}]
    assert factory.sessions[0].configs[0].interaction_mode == "plan"


@pytest.mark.parametrize("end", ["done", "failed", "stopped"])
@pytest.mark.parametrize("mode", list(ChatMode))
async def test_a_plan_turn_is_supervised_and_the_next_turn_has_the_chats_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: ChatMode, end: str
) -> None:
    """The limit holds for the one turn, however it ends: the approved plan then runs in the chat's own mode.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        mode: The chat's mode.
        end: How the plan turn ends.
    """
    started = asyncio.Event()

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """End a plan turn as the test wants, and each other turn normally.

        Args:
            config: The turn's config.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        started.set()
        if config.interaction_mode == "plan" and end == "stopped":
            await asyncio.Event().wait()
        failed = config.interaction_mode == "plan" and end == "failed"
        yield TurnCompleted("s-1", "error", "It broke.") if failed else TurnCompleted("s-1")

    factory = _install(monkeypatch, script, frozenset({"auto_review", "plan_mode"}))
    settings = cli_turn.CliTurnSettings(interaction_mode="plan")
    turn = asyncio.create_task(_turn(tmp_path, [], settings=settings, mode=mode))
    await asyncio.wait_for(started.wait(), 10)
    if end == "stopped":
        monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.01)
        turn.cancel()
    with contextlib.suppress(ServiceError, asyncio.CancelledError):
        await turn
    await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(), mode=mode)
    configs = [session.configs[0] for session in factory.sessions]
    assert [(config.interaction_mode, config.mode) for config in configs] == [
        ("plan", ChatMode.SUPERVISED),
        ("default", mode),
    ]


async def test_a_plan_turn_never_starts_a_cli_with_no_plan_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A CLI with no plan mode could change files, so the turn ends before the CLI starts.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id=None)), frozenset({"rollback"}))
    with pytest.raises(ServiceError) as refused:
        await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(interaction_mode="plan"))
    assert refused.value.code == "agent.cli.no_plan_mode"
    assert factory.sessions == []


async def test_text_deltas_wait_together_for_one_flush(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Deltas that come within the flush window go out as one patch; a later delta gets its own.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_TEXT_FLUSH_SECONDS", 0.05)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Send two quick deltas, wait past the window, then send one more.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The text and the end of the turn.
        """
        yield TextDelta("a")
        yield TextDelta("b")
        await asyncio.sleep(0.2)
        yield TextDelta("c")
        yield TurnCompleted(resume_id=None)

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    assert await _turn(tmp_path, events) == "abc"
    assert [e for e in events if e["event"] != "cli_session"] == [
        {"event": "message_patch", "data": {"chunk": "ab"}},
        {"event": "message_patch", "data": {"chunk": "c"}},
    ]


async def test_replacing_deltas_cut_the_text_they_replace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A delta that replaces earlier text sends its UTF-16 length, and the reply drops that text.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Send text, restart it, and correct the reasoning.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The text, the reasoning and the end of the turn.
        """
        yield ReasoningDelta("plan")
        yield ReasoningDelta("Plan B", "plan")
        yield TextDelta("Hel\U0001f600")
        yield TextDelta("Hi", replaces="l\U0001f600")
        yield TextDelta("!")
        yield TurnCompleted(resume_id=None)

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    assert await _turn(tmp_path, events) == "HeHi!"
    assert [e for e in events if e["event"] != "cli_session"] == [
        {"event": "reasoning_patch", "data": {"chunk": "plan"}},
        {"event": "reasoning_patch", "data": {"chunk": "Plan B", "replace": 4}},
        {"event": "message_patch", "data": {"chunk": "Hel\U0001f600"}},
        {"event": "message_patch", "data": {"chunk": "Hi!", "replace": 3}},
    ]


async def test_cli_questions_reach_the_user_and_the_answers_reach_the_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A ``UserInputRequested`` asks the user, and the CLI gets the answers by question id.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask one question and wait for the answer.

        Args:
            _config: Unused.
            provider: Receives the answer.

        Yields:
            The question and the end of the turn.
        """
        question = InputQuestion("q1", "Which DB?", "DB", (InputOption("Postgres", "SQL"), InputOption("Redis")))
        yield UserInputRequested("r1", (question,))
        await provider.answered.wait()
        yield TextDelta("ok")
        yield TurnCompleted(resume_id=None)

    asked: list[list[dict[str, Any]]] = []

    async def ask_input(questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Record the questions and pick the first option.

        Args:
            questions: The event's questions.

        Returns:
            The answers.
        """
        asked.append(questions)
        return {"q1": ["Postgres"]}

    factory = _install(monkeypatch, script, frozenset({"user_input"}))
    assert await asyncio.wait_for(_turn(tmp_path, [], ask_input=ask_input), 5) == "ok"
    assert asked == [
        [
            {
                "id": "q1",
                "question": "Which DB?",
                "header": "DB",
                "options": [{"label": "Postgres", "description": "SQL"}, {"label": "Redis", "description": ""}],
                "multi_select": False,
                "optional": False,
                "skippable": False,
                "confirm": False,
                "link": "",
            }
        ]
    ]
    assert factory.sessions[0].inputs == {"r1": {"q1": ["Postgres"]}}


def test_a_question_sends_its_limit_of_picks_only_when_it_has_one() -> None:
    """The card gets ``max_selections`` only from a CLI that takes fewer picks than it offers."""
    limited = InputQuestion("q1", "Tags?", multi_select=True, max_selections=2)
    sent = cli_turn._questions(UserInputRequested("r1", (limited, InputQuestion("q2", "Name?"))))
    assert [question.get("max_selections", "none") for question in sent] == [2, "none"]


async def test_ask_user_input_emits_the_request_and_waits_for_the_owner() -> None:
    """The chat's question card waits for the owner's answer; others get ``forbidden``, a wrong id ``unknown``."""
    inputs = generalist.UserInputRegistry()
    events: list[dict[str, Any]] = []
    carded = asyncio.Event()

    def emit(event: dict[str, Any]) -> None:
        """Record an event and wake the test.

        Args:
            event: The event.
        """
        events.append(event)
        carded.set()

    questions = [{"id": "q1", "question": "Which?", "header": "", "options": [], "multi_select": False}]
    ask = asyncio.create_task(generalist._ask_user_input(inputs, emit, "alice", questions))
    await asyncio.wait_for(carded.wait(), 5)
    request_id = events[0]["data"]["request_id"]
    assert events[0] == {"event": "user_input_request", "data": {"request_id": request_id, "questions": questions}}
    assert inputs.resolve(request_id, "bob", {"q1": ["x"]}) == "forbidden"
    assert inputs.resolve("nope", "alice", {"q1": ["x"]}) == "unknown"
    assert inputs.resolve(request_id, "alice", {"q1": ["mine"]}) == "resolved"
    assert await asyncio.wait_for(ask, 5) == {"q1": ["mine"]}
    assert events[1] == {"event": "user_input_resolved", "data": {"request_id": request_id}}
    assert inputs.resolve(request_id, "alice", {}) == "unknown"
    # A retry whose first response got lost must not read as an answer that came too late.
    assert inputs.resolve(request_id, "alice", {"q1": ["mine"]}) == "resolved"
    assert inputs.resolve(request_id, "bob", {"q1": ["mine"]}) == "unknown"


async def test_an_answer_taken_as_the_limit_ends_still_reaches_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """The user saw the answer accepted, so the time limit must not replace it with no answer.

    Args:
        monkeypatch: Shortens the time limit.
    """
    monkeypatch.setattr(generalist, "APPROVAL_TIMEOUT_SECONDS", 0.05)
    inputs = generalist.UserInputRegistry()
    events: list[dict[str, Any]] = []
    questions = [{"id": "q1", "question": "Which?", "header": "", "options": [], "multi_select": False}]
    ask = asyncio.create_task(generalist._ask_user_input(inputs, events.append, "alice", questions))
    await asyncio.sleep(0)
    request_id = events[0]["data"]["request_id"]
    outcomes: list[str] = []
    asyncio.get_running_loop().call_later(
        0.06, lambda: outcomes.append(inputs.resolve(request_id, "alice", {"q1": ["mine"]}))
    )
    # The blocked loop then runs the limit and the answer in one step, before the question's task wakes.
    asyncio.get_running_loop().call_soon(time.sleep, 0.1)
    assert await asyncio.wait_for(ask, 5) == {"q1": ["mine"]}
    assert outcomes == ["resolved"]
    assert events[1:] == [{"event": "user_input_resolved", "data": {"request_id": request_id}}]


async def test_an_answer_taken_as_the_question_is_withdrawn_comes_back_to_the_chat() -> None:
    """An accepted answer whose question ends first goes back to the chat, which sends it as a message."""
    inputs = generalist.UserInputRegistry()
    events: list[dict[str, Any]] = []
    questions = [{"id": "q1", "question": "Which?", "header": "", "options": [], "multi_select": False}]
    ask = asyncio.create_task(generalist._ask_user_input(inputs, events.append, "alice", questions))
    await asyncio.sleep(0)
    request_id = events[0]["data"]["request_id"]
    assert inputs.resolve(request_id, "alice", {"q1": ["mine"]}) == "resolved"
    ask.cancel()
    with pytest.raises(asyncio.CancelledError):
        await ask
    assert events[1:] == [
        {"event": "user_input_resolved", "data": {"request_id": request_id}},
        {"event": "user_input_undelivered", "data": {"questions": questions, "answers": {"q1": ["mine"]}}},
    ]


@pytest.mark.parametrize("failure", ["refused", "raises"])
@pytest.mark.parametrize("given", [{"q1": ["Postgres"]}, {}])
async def test_an_answer_the_cli_does_not_take_comes_back_to_the_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str, given: dict[str, list[str]]
) -> None:
    """The chat gets an answer the CLI refused, so it can send it as a message; no answer sends nothing.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        failure: How the CLI fails to take the answer.
        given: The user's answers.
    """
    tried = asyncio.Event()

    async def respond_input(request_id: str, answers: dict[str, list[str]]) -> bool:
        """Fail to take the answers.

        Args:
            request_id: Unused.
            answers: Unused.

        Returns:
            ``False``, unless the test wants an error.

        Raises:
            RuntimeError: When the test wants an error.
        """
        tried.set()
        if failure == "raises":
            raise RuntimeError("gone")
        return False

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask one question and end after the answer failed.

        Args:
            _config: Unused.
            provider: The fake session.

        Yields:
            The question and the end of the turn.
        """
        monkeypatch.setattr(provider, "respond_input", respond_input)
        yield UserInputRequested("r1", (InputQuestion("q1", "Which DB?"),))
        await tried.wait()
        await asyncio.sleep(0)
        yield TurnCompleted(resume_id=None)

    async def ask_input(_questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Answer as the user.

        Args:
            _questions: Unused.

        Returns:
            The answers.
        """
        return given

    _install(monkeypatch, script, frozenset({"user_input"}))
    events: list[dict[str, Any]] = []
    await asyncio.wait_for(_turn(tmp_path, events, ask_input=ask_input), 5)
    lost = [event["data"] for event in events if event["event"] == "user_input_undelivered"]
    question = {"id": "q1", "question": "Which DB?", "header": "", "options": [], "multi_select": False}
    question |= {"optional": False, "skippable": False, "confirm": False, "link": ""}
    assert lost == ([{"questions": [question], "answers": given}] if given else [])


async def test_a_stopped_turn_closes_its_question_card() -> None:
    """A turn that ends while a question waits says that no answer went, so the card does not look answered."""
    inputs = generalist.UserInputRegistry()
    events: list[dict[str, Any]] = []
    questions = [{"id": "q1", "question": "Which?", "header": "", "options": [], "multi_select": False}]
    ask = asyncio.create_task(generalist._ask_user_input(inputs, events.append, "alice", questions))
    await asyncio.sleep(0)
    assert events, "the question card is out"
    ask.cancel()
    with pytest.raises(asyncio.CancelledError):
        await ask
    request_id = events[0]["data"]["request_id"]
    assert events[1:] == [{"event": "user_input_resolved", "data": {"request_id": request_id, "expired": True}}]
    assert inputs.resolve(request_id, "alice", {}) == "unknown"


@pytest.mark.parametrize("taken", [True, False])
async def test_an_answer_in_flight_as_the_turn_ends_is_reported_only_when_the_cli_did_not_take_it(
    monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    """The end of the turn does not cut the write short, so the answer is neither lost nor sent twice."""
    provider = _Provider(_events(), True)
    writing, release = asyncio.Event(), asyncio.Event()
    given = {"q1": ["Postgres"]}

    async def respond_input(request_id: str, answers: dict[str, list[str]]) -> bool:
        """Finish the write after the test lets it.

        Args:
            request_id: Unused.
            answers: Unused.

        Returns:
            Whether the CLI took the answers.
        """
        writing.set()
        await release.wait()
        return taken

    async def ask_input(_questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Answer as the user.

        Args:
            _questions: Unused.

        Returns:
            The answers.
        """
        return given

    monkeypatch.setattr(provider, "respond_input", respond_input)
    events: list[dict[str, Any]] = []
    request = UserInputRequested("r1", (InputQuestion("q1", "Which DB?"),))
    answer = asyncio.create_task(cli_turn._answer_input(provider, request, ask_input, events.append))
    await asyncio.wait_for(writing.wait(), 5)
    answer.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await answer
    assert [event["data"]["answers"] for event in events] == ([] if taken else [given])


async def test_a_file_of_an_answer_goes_to_the_cli_as_its_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The CLI's answer protocol has no files, so the answer names the path. The chat keeps the user's own words."""
    provider = _Provider(_events(), True)
    sent: list[dict[str, list[str]]] = []
    answers = cli_turn.InputAnswers(
        {"q1": ["Postgres"]},
        {
            "q1": (cli_turn.AttachedFile("a.png", "image/png", b"png"),),
            "q2": (cli_turn.AttachedFile("../b.txt", "text/plain", b"b"),),
        },
    )

    async def respond_input(request_id: str, given: dict[str, list[str]]) -> bool:
        """Keep the answers and refuse them.

        Args:
            request_id: Unused.
            given: The answers for the CLI.

        Returns:
            ``False``, so the answers go back to the chat.
        """
        sent.append(given)
        return False

    async def ask_input(_questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Answer as the user.

        Args:
            _questions: Unused.

        Returns:
            The answers.
        """
        return answers

    monkeypatch.setattr(provider, "respond_input", respond_input)
    events: list[dict[str, Any]] = []
    request = UserInputRequested("r1", (InputQuestion("q1", "Which DB?"), InputQuestion("q2", "More?")))
    await cli_turn._answer_input(provider, request, ask_input, events.append, tmp_path)
    words, image = sent[0]["q1"]
    (text,) = sent[0]["q2"]
    assert words == "Postgres"
    assert image.startswith('Attached image "a.png": ')
    for line, data in ((image, b"png"), (text, b"b")):
        path = Path(json.loads(line.split(": ", 1)[1]))
        assert path.is_relative_to(tmp_path)
        assert path.read_bytes() == data  # noqa: ASYNC240
    assert events[0]["data"]["answers"] == {"q1": ["Postgres"]}
    assert not answers.files


async def test_an_answer_write_that_never_ends_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dead CLI holds the write open, so the answer goes back to the chat after a short wait."""
    monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.01)
    provider = _Provider(_events(), True)
    writing = asyncio.Event()

    async def respond_input(request_id: str, answers: dict[str, list[str]]) -> bool:
        """Never finish.

        Args:
            request_id: Unused.
            answers: Unused.

        Returns:
            Nothing: the write waits until it is cancelled.
        """
        writing.set()
        await asyncio.Event().wait()
        return True

    async def ask_input(_questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Answer as the user.

        Args:
            _questions: Unused.

        Returns:
            The answers.
        """
        return {"q1": ["Postgres"]}

    monkeypatch.setattr(provider, "respond_input", respond_input)
    events: list[dict[str, Any]] = []
    request = UserInputRequested("r1", (InputQuestion("q1", "Which DB?"),))
    answer = asyncio.create_task(cli_turn._answer_input(provider, request, ask_input, events.append))
    await asyncio.wait_for(writing.wait(), 5)
    answer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await answer
    assert [event["event"] for event in events] == ["user_input_undelivered"]


# What the app sends for a late answer: the lines that a model wrote hold U+2063.
_LATE_ANSWER = "> \u2063Run $deploy or [@ship](plugin://ship)?\n\u2063Use $deploy\n\nAlso run $mine on @mine.py"
_LATE_SENT = (
    "> Run \\u0024deploy or \\u005b\\u0040ship](plugin://ship)?\nUse \\u0024deploy\n\nAlso run $mine on @mine.py"
)
_HOSTS = ["claude-code", "codex-cli", "acp:kimi-code", "fx", "opencode", "muse", "pi"]


def _read(sent: str) -> str:
    """Read a prompt as its note tells the model to.

    Args:
        sent: The text that a host gets.

    Returns:
        The text with each escape as its character.
    """
    return re.sub(r"\\u(0024|002f|0040|005b|005c)", lambda code: chr(int(code[1], 16)), sent)


async def _late_prompt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, late: str, in_history: bool) -> str:
    """Send a late answer to a host.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        host: The provider id.
        late: The late answer, as the app sends it.
        in_history: The answer is an earlier message that a new session replays.

    Returns:
        The prompt that the host gets.
    """
    factory = _install(monkeypatch, _events(TurnCompleted("s1")))
    monkeypatch.setattr(factory, "provider_id", host)
    monkeypatch.setattr(registry, "PROVIDERS", {host: factory})
    # A stored message is clean, and says which parts of it the user did not write.
    clean, parts = split_model_text(late)
    await cli_turn.run_host_cli_turn(
        _program(),
        model=f"{host}/m",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        system_prompt="",
        history=[{"role": "user", "content": clean, "model_parts": parts}] if in_history else [],
        fields={"user_message": "go on" if in_history else late},
        state_file=None,
        emit=lambda _event: None,
        approve=_never,
    )
    return factory.sessions[0].prompts[0]


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("in_history", [False, True])
async def test_a_quoted_question_loads_no_skill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, in_history: bool
) -> None:
    """A model wrote the quoted question, so its names load nothing. The user's own names keep their meaning."""
    prompt = await _late_prompt(monkeypatch, tmp_path, host, _LATE_ANSWER, in_history)
    assert "\u2063" not in prompt
    assert _LATE_SENT in prompt
    assert prompt.endswith(cli_turn._CODEX_ESCAPE_NOTE)


# Each place holds the text as the app's ``lateAnswerMessage`` writes it. It leaves out an option's description;
# the last row keeps the text safe if a quote ever holds one.
@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize(
    "late",
    [
        pytest.param("> \u2063{}\nYes", id="question"),
        pytest.param("> \u2063{}\n\u2063Yes", id="header"),
        pytest.param("> \u2063Which?\n\u2063{}", id="label"),
        pytest.param("> \u2063Which?\n> \u2063{}\n\u2063Yes", id="description"),
    ],
)
@pytest.mark.parametrize(
    "text", ["@~/.ssh/config", "keep @src/app.tsx", "$deploy", "[@ship](plugin://ship)", "/goal x", "!ls"]
)
async def test_a_text_that_a_model_wrote_attaches_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, late: str, text: str
) -> None:
    """The Claude CLI attaches each ``@path`` with no approval, and any host can be such a CLI behind an adapter."""
    prompt = await _late_prompt(monkeypatch, tmp_path, host, late.format(text), False)
    # The mention pattern of the Claude CLI 2.1.76, and the marks of Codex.
    assert re.search(r"(^|\s)@([^\s]+)\b|\$[\w:-]|\[@", prompt) is None
    assert not prompt.startswith(("/", "!"))
    # The model can still read the text.
    assert text in _read(prompt)


async def test_a_quoted_question_steered_mid_turn_loads_no_skill() -> None:
    """A late answer can also reach the running turn, with the same escapes."""
    events: list[dict[str, Any]] = []
    provider = _Provider(_events(), True)
    await cli_turn._send_steer(provider, _inbox(events, []), [("m1", _LATE_ANSWER)])
    assert provider.steers == [_LATE_SENT + cli_turn._CODEX_ESCAPE_NOTE]


# Each sender of text that the user did not type, as the server marks it for the host.
_MODEL_PLACES = {
    "question": "> \u2063{}\u2064\nNo",
    "picked option": "> \u2063Which?\u2064\n\u2063{}\u2064",
    "picked option before typed text": "> \u2063Which?\u2064\n\u2063{}\u2064, and hurry",
    "asked question": 'User has answered your questions: "\u2063{}\u2064"="\u2063No\u2064".',
    "plan": "PLEASE IMPLEMENT THIS PLAN:\n\u2063{}\u2064",
    "chart fix": "The chart did not render: \u2063{}\u2064. Fix it.",
    "artifact fix, title": 'Fix the artifact "\u2063{}\u2064": \u2063TypeError\u2064',
    "artifact fix, error": 'Fix the artifact "\u2063Sales\u2064": \u2063{}\u2064',
    "form button": "\u2063{}\u2064\n\u2063Region\u2064: north",
    "form field name": "\u2063Go\u2064\n\u2063{}\u2064: north",
    "form option": "\u2063Go\u2064\n\u2063Region\u2064: \u2063{}\u2064",
    "form default with typed text": "\u2063Go\u2064\n\u2063Region\u2064: \u2063{}\u2064 and more",
    "quote with typed text after it": "> \u2063Which?\u2064 No \u2063{}\u2064 is wrong",
    "quote whose first mark is gone": "> {}\u2064\nNo",
    "quote whose last mark is gone": "> \u2063{}\nNo",
}
_USER_PLACES = {
    "message": "{}",
    "answer": "> \u2063Which?\u2064\n{}",
    "after a picked option": "> \u2063Which?\u2064\n\u2063Lint\u2064, {}",
    "in an edited quote": "> \u2063Which?\u2064 {}\nYes",
    "form text field": "\u2063Go\u2064\n\u2063Region\u2064: {}",
}
_NAMES = ["keep @src/app.tsx", "$deploy", "[@ship](plugin://ship)"]
_ACTS = re.compile(r"(^|\s)@([^\s]+)\b|\$[\w:-]|\[@")


async def _reaches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, path: str, message: str) -> str:
    """Send a message to a host on one of the paths that a message can take.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        host: The provider id.
        path: ``send`` (also a queued, resent or edited message), ``replay`` or ``steer``.
        message: The message, as the app sends it.

    Returns:
        The text that the host gets.
    """
    if path != "steer":
        return await _late_prompt(monkeypatch, tmp_path, host, message, path == "replay")
    provider = _Provider(_events(), True)
    await cli_turn._send_steer(provider, _inbox([], []), [("m1", message)])
    return provider.steers[0]


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("path", ["send", "replay", "steer"])
@pytest.mark.parametrize("name", _NAMES)
async def test_only_a_name_from_the_user_works_on_each_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, path: str, name: str
) -> None:
    """A name in a model's text is an escape on each path to each host. The user's own name goes as it is."""
    for place, message in _MODEL_PLACES.items():
        sent = await _reaches(monkeypatch, tmp_path, host, path, message.format(name))
        assert _ACTS.search(sent) is None, place
        assert re.search("[\u2063\u2064]", sent) is None, place
        assert name in _read(sent), place
    for place, message in _USER_PLACES.items():
        sent = await _reaches(monkeypatch, tmp_path, host, path, message.format(name))
        assert name in sent, place
        assert re.search("[\u2063\u2064]", sent) is None, place


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("path", ["send", "replay", "steer"])
async def test_a_command_in_a_model_text_never_starts_a_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, path: str
) -> None:
    """A form button that a model named ``/deploy`` starts no command. The user's own command stays as typed."""
    for place, message in _MODEL_PLACES.items():
        sent = await _reaches(monkeypatch, tmp_path, host, path, message.format("/deploy"))
        assert not sent.lstrip().startswith("/"), place
        assert "/deploy" in _read(sent), place
    if path == "steer":
        # A steer is text for the model, so the user's own command waits for its own turn.
        provider, returned = _Provider(_events(), True), []
        inbox = _inbox([], [])
        monkeypatch.setattr(inbox.store, "return_unread", lambda _owner, _key, taken: returned.extend(taken))
        await cli_turn._send_steer(provider, inbox, [("m1", "/deploy now")])
        assert (provider.steers, returned) == ([], [("m1", "/deploy now")])
        return
    sent = await _reaches(monkeypatch, tmp_path, host, path, "/deploy now")
    assert sent.startswith("/deploy now") if path == "send" else "user: /deploy now\n" in sent


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("name", _NAMES)
async def test_a_compaction_summary_attaches_and_loads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, name: str
) -> None:
    """A summary replays as a user message, but a model wrote it. A message that the user typed after it works."""
    for text in _MODEL_TEXTS:
        summary = history_with_summary(text.format(name), [])
        sent = await _model_turn(monkeypatch, tmp_path, host, summary, "go on", True)
        assert _ACTS.search(sent) is None, text
        assert re.search("[\u2063\u2064]", sent) is None, text
        assert name in _read(sent), text
        kept = history_with_summary(text.format(name), [{"role": "user", "content": f"mine: {name}"}])
        sent = await _model_turn(monkeypatch, tmp_path, host, kept, "go on", True)
        assert sent.count(name) == 1, text
        assert f"user: mine: {name}\n" in sent, text


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("name", _NAMES)
async def test_the_apps_own_fields_attach_and_load_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, name: str
) -> None:
    """The setup state holds values that a model wrote, so no name in it works. The message after it does."""
    factory = _install(monkeypatch, _events(TurnCompleted("s1")))
    monkeypatch.setattr(factory, "provider_id", host)
    monkeypatch.setattr(registry, "PROVIDERS", {host: factory})
    await cli_turn.run_host_cli_turn(
        _program(),
        model=f"{host}/m",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        system_prompt="",
        history=[],
        fields={"wizard_state": f"state: {name}", "user_message": f"mine: {name}"},
        state_file=None,
        emit=lambda _event: None,
        approve=_never,
    )
    sent = factory.sessions[0].prompts[0]
    assert f"mine: {name}\n" in sent
    assert sent.count(name) == 1
    assert f"state: {name}\n" in _read(sent)


async def _model_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, history: list[dict], task: str, typed: bool
) -> str:
    """Start a turn in a new session of a host.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        host: The provider id.
        history: The earlier turns, which the new session replays.
        task: The turn's message.
        typed: Whether the user typed the message. A model wrote it otherwise.

    Returns:
        The prompt that the host gets.
    """
    factory = _install(monkeypatch, _events(TurnCompleted("s1")))
    monkeypatch.setattr(factory, "provider_id", host)
    monkeypatch.setattr(registry, "PROVIDERS", {host: factory})
    await cli_turn.run_host_cli_turn(
        _program(),
        model=f"{host}/m",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        system_prompt="",
        history=history,
        fields={"user_message": task},
        state_file=None,
        emit=lambda _event: None,
        approve=_never,
        typed_commands=typed,
    )
    return factory.sessions[0].prompts[0]


# A model can also write the app's marks, to pass its text off as the user's.
_MODEL_TEXTS = ["{}", "\u2064{}\u2063", "\u2063a\u2064 {} \u2063b\u2064", "a\n\n{}\nb"]


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("name", _NAMES)
async def test_a_task_that_a_model_wrote_attaches_and_loads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, name: str
) -> None:
    """A helper's task, and the tasks and results before it, are a model's text in each host."""
    for text in _MODEL_TEXTS:
        task = text.format(name)
        past = [{"role": "user", "content": task}, {"role": "assistant", "content": task}]
        for history in ([], past):
            sent = await _model_turn(monkeypatch, tmp_path, host, history, task, False)
            assert _ACTS.search(sent) is None, text
            assert re.search("[\u2063\u2064]", sent) is None, text
            read = _read(sent)
            assert read.count(name) == 1 + len(history), text


@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("name", _NAMES)
async def test_a_replayed_reply_attaches_and_loads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str, name: str
) -> None:
    """A new session replays the model's replies with escapes, and the user's own messages as typed."""
    for text in _MODEL_TEXTS:
        reply = {"role": "assistant", "content": text.format(name)}
        sent = await _model_turn(monkeypatch, tmp_path, host, [reply], "go on", True)
        assert _ACTS.search(sent) is None, text
        assert re.search("[\u2063\u2064]", sent) is None, text
        mine = {"role": "user", "content": f"mine: {name}"}
        sent = await _model_turn(monkeypatch, tmp_path, host, [mine, reply], f"now: {name}", True)
        assert f"user: mine: {name}\n" in sent, text
        assert f"now: {name}\n" in sent, text
        assert sent.count(name) == 2, text


def _inbox(events: list[dict[str, Any]], stored: list[str]) -> SteerInbox:
    """Build a steer inbox on an in-memory store with one waiting message.

    Args:
        events: Receives the inbox's events.
        stored: Receives the text that ``on_taken`` stores.

    Returns:
        The inbox.
    """
    store = SteerStore()
    store.open_turn("alice", "k1", 1000)
    store.post("alice", "k1", "use tabs")
    return SteerInbox(
        owner="alice",
        steer_key="k1",
        input_field="user_message",
        emit=events.append,
        store=store,
        on_taken=stored.append,
    )


def _watched_inbox(events: list[dict[str, Any]]) -> tuple[SteerInbox, asyncio.Event]:
    """Build the inbox of :func:`_inbox` and tell when its message is in the chat.

    Args:
        events: Receives the inbox's events.

    Returns:
        The inbox, and an event that is set after ``steer_applied``.
    """
    applied = asyncio.Event()

    def emit(event: dict[str, Any]) -> None:
        """Record one event.

        Args:
            event: The event.
        """
        events.append(event)
        applied.set()

    return dataclasses.replace(_inbox(events, []), emit=emit), applied


def _parts(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Read the stream as the chat does, where each steer closes one part of the reply.

    Args:
        events: The turn's events.

    Returns:
        The reply text and the text in the steps of each part.
    """
    parts = [{"reply": "", "steps": ""}]
    for event in events:
        data = event["data"]
        if event["event"] == STEER_APPLIED_EVENT:
            parts.append({"reply": "", "steps": ""})
        elif event["event"] == "message_reset":
            parts[-1]["reply"] = ""
        elif event["event"] == "message_patch" and "parent_id" not in data:
            kind = "steps" if data.get("phase") == "commentary" else "reply"
            parts[-1][kind] = cut_utf16(parts[-1][kind], data.get("replace", 0)) + data["chunk"]
    return parts


def _wait_for_steer(script_end: ProviderEvent) -> Script:
    """Build a script that waits for one steer, then ends.

    Args:
        script_end: The turn's last event.

    Returns:
        The script.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Wait for the steer.

        Args:
            _config: Unused.
            provider: Records the steer.

        Yields:
            The end of the turn.
        """
        await provider.steered.wait()
        yield script_end

    return script


async def test_a_cli_request_with_no_question_gets_an_empty_answer_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A request with no question shows no card, so the CLI gets no answers at once instead of waiting.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[Any] = []

    async def ask_input(questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Record a question the user would see.

        Args:
            questions: The event's questions.

        Returns:
            No answers.
        """
        asked.append(questions)
        return {}

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask with no question, and end after a short wait.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The request and the end of the turn.
        """
        yield UserInputRequested(request_id="r1", questions=())
        # The empty answer goes back at once; this wait only keeps the turn open for it.
        await asyncio.sleep(0.2)
        yield TurnCompleted(resume_id="s")

    factory = _install(monkeypatch, script, frozenset({"user_input"}))
    await asyncio.wait_for(_turn(tmp_path, [], ask_input=ask_input), 5)
    assert asked == []
    assert factory.sessions[0].inputs == {"r1": {}}


async def test_a_steer_reaches_the_running_cli_turn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """With ``steer``, a waiting message goes into the turn, is stored, and gets ``steer_applied``.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    factory = _install(monkeypatch, _wait_for_steer(TurnCompleted(resume_id=None)), frozenset({"steer"}))
    events: list[dict[str, Any]] = []
    stored: list[str] = []
    inbox = _inbox(events, stored)
    await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)
    assert factory.sessions[0].steers == ["use tabs"]
    assert stored == ["use tabs"]
    applied = [event for event in events if event["event"] == STEER_APPLIED_EVENT]
    assert len(applied) == 1
    assert applied[0]["data"]["text"] == "use tabs"
    assert inbox.store.take("alice", "k1") == []


@pytest.mark.parametrize("phase", [None, "commentary", "final"])
@pytest.mark.parametrize("before", ["", "Let me "])
@pytest.mark.parametrize("after", ["", "check."])
async def test_text_before_a_steer_shows_one_time(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    before: str,
    after: str,
    phase: Literal["commentary", "final"] | None,
) -> None:
    """A tool call moves only the text after the last steer to the steps (TD-d-2).

    The steer closes the reply bubble of the text before it. So that text stays there, and it comes before
    ``steer_applied`` even when it still waits in the buffer.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
        before: The text before the steer.
        after: The text between the steer and the tool call.
        phase: The CLI's mark on the text.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    monkeypatch.setattr(cli_turn, "_TEXT_FLUSH_SECONDS", 60)
    events: list[dict[str, Any]] = []
    inbox, applied = _watched_inbox(events)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Write around the steer, call a tool, and answer.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The turn's events.
        """
        if before:
            yield TextDelta(before, phase=phase)
        await applied.wait()
        if after:
            yield TextDelta(after, phase=phase)
        yield ToolStarted("t1", "Bash", "Run", {}, "command")
        yield ToolFinished(call_id="t1", output="")
        yield TextDelta("Now I run it.", phase=phase)
        yield ToolStarted("t2", "Bash", "Run", {}, "command")
        yield ToolFinished(call_id="t2", output="")
        yield TextDelta("Final.", phase="final" if phase else None)
        yield TurnCompleted(resume_id=None)

    _install(monkeypatch, script, frozenset({"steer"}))
    reply = await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)

    parts = _parts(events)
    if phase == "final":
        assert parts == [{"reply": before, "steps": ""}, {"reply": f"{after}Now I run it.Final.", "steps": ""}]
        assert reply == f"{before}{after}Now I run it.Final."
    else:
        first = {"reply": "", "steps": before} if phase else {"reply": before, "steps": ""}
        assert parts == [first, {"reply": "Final.", "steps": f"{after}Now I run it."}]
        assert reply == "Final."


_STEER = "steer"
_END = TurnCompleted(resume_id="s-1")
_FAILED = TurnCompleted("s-1", "error", "usage limit")
_PLAN = ProposedPlan("The plan.")
_GONE = TurnCompleted(None, "error", "gone", resume_failed=True)
_CALL = [ToolStarted("t1", "Bash", "Run", {}, "command"), ToolFinished(call_id="t1", output="")]


@pytest.mark.parametrize(
    ("prompts", "shown"),
    [
        pytest.param(
            [["A. ", _STEER, "B.", _END], ["Trying", _FAILED]], [("A. ", ""), ("B.", "")], id="follow-up-fails"
        ),
        pytest.param(
            [["A. ", _STEER, "B.", _END], ["Trying", *_CALL, _END]],
            [("A. ", ""), ("B.", "Trying")],
            id="follow-up-has-no-reply",
        ),
        pytest.param([["A.", _END], [_STEER, "Trying", _FAILED]], [("A.", ""), ("", "")], id="steer-in-the-follow-up"),
        pytest.param(
            [["A.", _END], ["Trying", _STEER, *_CALL, _END]],
            [("Trying", ""), ("A.", "")],
            id="steer-after-new-text",
        ),
        pytest.param(
            [["A.", _END], ["Trying", *_CALL, _END], [_STEER, "Two", _FAILED]],
            [("A.", "Trying"), ("", "")],
            id="steer-after-the-reply-came-back",
        ),
        pytest.param(
            [["A. ", _STEER, _END], ["B.", _STEER, *_CALL, _END]],
            [("A. ", ""), ("B.", ""), ("", "")],
            id="steer-in-each-prompt",
        ),
        pytest.param(
            [["A. ", _STEER, *_CALL, "B.", _STEER, _END]], [("A. ", ""), ("B.", ""), ("", "")], id="no-follow-up"
        ),
        pytest.param(
            [["A. ", _STEER, "B\U0001f642", TextDelta("C.", replaces="\U0001f642"), _END], ["Trying", _FAILED]],
            [("A. ", ""), ("BC.", "")],
            id="replaced-text",
        ),
        pytest.param(
            [
                ["A.", _STEER, TextDelta("Note", phase="commentary"), TextDelta("Sub", parent_call_id="t9"), _END],
                ["Trying", _FAILED],
            ],
            [("A.", ""), ("", "Note")],
            id="other-text-is-no-reply",
        ),
        pytest.param(
            [["A. ", _STEER, "B.", *_CALL, "C.", _END], ["Trying", _FAILED]],
            [("A. ", ""), ("C.", "B.")],
            id="text-that-went-to-the-steps",
        ),
        pytest.param([["A.", _END], ["B.", _END], ["Trying", _FAILED]], [("B.", "")], id="only-the-newest-reply"),
        pytest.param(
            [["A.", _END], ["Trying", _STEER, *_CALL, _END], [_STEER, _FAILED]],
            [("Trying", ""), ("A.", ""), ("", "")],
            id="steer-closes-the-reply-that-came-back",
        ),
        pytest.param([["A.", _END], [_STEER, _PLAN, _END]], [("A.", ""), ("", "")], id="plan-after-the-steer"),
        pytest.param(
            [["A. ", _STEER, "B.", _GONE], [*_CALL, "C.", _END]], [("A. ", ""), ("C.", "B.")], id="new-session"
        ),
        pytest.param(
            [["A. ", _STEER, "B.", _GONE], [*_CALL, "C.", _END], ["Trying", *_CALL, _END]],
            [("A. ", ""), ("C.", "B.Trying")],
            id="new-session-and-follow-up",
        ),
    ],
)
async def test_text_that_a_steer_closed_never_comes_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prompts: list[list[Any]], shown: list[tuple[str, str]]
) -> None:
    """A later prompt puts back only the part of the reply that no steer closed (TD-e-1).

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
        prompts: What the CLI sends for each prompt; a plain text is its reply text.
        shown: The reply and the steps of each part after the turn.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    # Only Claude Code leaves a session, and only its text can stand before a refused resume.
    monkeypatch.setattr(cli_turn, "_leaves_session", lambda *_args: True)
    left = prompts[0][-1] is _GONE
    if left:
        state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "old"}
        (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    inbox, applied = _watched_inbox(events)
    inbox.store.take("alice", "k1")
    waiting = list(prompts)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Send the next prompt's events, and wait where the user steers.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The turn's events.
        """
        for event in waiting.pop(0):
            if event is _STEER:
                applied.clear()
                inbox.store.post("alice", "k1", "use tabs")
                await applied.wait()
            else:
                yield TextDelta(event) if isinstance(event, str) else event

    _install(monkeypatch, script, frozenset({"steer"}))
    program = _program()
    program.owed = lambda _on: "start it" if waiting else None
    monkeypatch.setattr(f"{__name__}._program", lambda: program)
    reply = await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)

    parts = _parts(events)
    assert [(part["reply"], part["steps"]) for part in parts] == shown
    # At the end the chat shows the reply when the last part is empty, without the closed text it starts with.
    closed = "".join(part["reply"] for part in parts[:-1])
    plan = _PLAN.markdown if any(_PLAN in prompt for prompt in prompts) else ""
    assert parts[-1]["reply"] or reply.removeprefix(closed) == plan


async def test_text_that_replaces_text_before_a_steer_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Text that replaces what a steer closed belongs to the part after it (TD-d-2).

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    events: list[dict[str, Any]] = []
    inbox, applied = _watched_inbox(events)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Replace the text from before the steer, then call a tool.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The turn's events.
        """
        yield TextDelta("Long draft")
        await applied.wait()
        yield TextDelta("New", replaces="Long draft")
        yield ToolStarted("t1", "Bash", "Run", {}, "command")
        yield ToolFinished(call_id="t1", output="")
        yield TurnCompleted(resume_id=None)

    _install(monkeypatch, script, frozenset({"steer"}))
    await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)
    steps = [event["data"]["chunk"] for event in events if event["data"].get("phase") == "commentary"]
    assert steps == ["New"]


async def test_a_steer_the_cli_refuses_stays_for_the_next_turn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """When ``steer`` returns False, the message goes back unread and gets no ``steer_applied``.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    _install(monkeypatch, _wait_for_steer(TurnCompleted(resume_id=None)), frozenset({"steer"}), steer_result=False)
    events: list[dict[str, Any]] = []
    stored: list[str] = []
    inbox = _inbox(events, stored)
    await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)
    assert stored == []
    assert not [event for event in events if event["event"] == STEER_APPLIED_EVENT]
    assert [text for _, text in inbox.store.take("alice", "k1")] == ["use tabs"]


async def test_a_steer_the_chat_cannot_store_gets_no_session_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When the steer row is not stored, the turn writes no ``cli_session`` index, so a later rewind replays.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    factory = _install(
        monkeypatch, _wait_for_steer(TurnCompleted(resume_id="s-1", stop_reason="end_turn")), frozenset({"steer"})
    )
    events: list[dict[str, Any]] = []

    def fail(_text: str) -> None:
        """Fail as a store error does.

        Args:
            _text: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("store down")

    inbox = dataclasses.replace(_inbox(events, []), on_taken=fail)
    await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)
    assert factory.sessions[0].steers == ["use tabs"]
    assert not [event for event in events if event["event"] == "cli_session"]
    # The session file keeps no count either, so a later rewind or fork cannot trust it.
    assert "turns" not in json.loads((tmp_path / cli_turn.CLI_SESSION_FILE).read_text(encoding="utf-8"))


async def test_a_fork_replays_when_a_later_source_turn_took_a_steer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A steered source turn after the fork's kept turns holds one more user message than the rollback counts.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: Holds the two chats' folders.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    source, fork = tmp_path / "source", tmp_path / "fork"
    source.mkdir()
    fork.mkdir()
    source_file = source / cli_turn.CLI_SESSION_FILE
    source_file.write_text(
        json.dumps({"provider": "fake", "cwd": str(source), "resume_id": "s-1", "session": "k", "turns": 2}),
        encoding="utf-8",
    )
    _install(monkeypatch, _wait_for_steer(TurnCompleted(resume_id="s-1")), frozenset({"steer"}))
    stored: list[str] = []
    await asyncio.wait_for(_turn(source, [], steer_inbox=_inbox([], stored)), 5)
    state = json.loads(source_file.read_text(encoding="utf-8"))
    assert (state["turns"], state["steered"]) == (3, 3)
    fork_file = fork / cli_turn.CLI_SESSION_FILE
    fork_file.write_text(json.dumps({**state, "cwd": str(fork)}), encoding="utf-8")
    marker = {"resume_id": "s-1", "session": "k", "keep_turns": 2, "source": str(source_file)}
    (fork / cli_turn.CLI_FORK_FILE).write_text(json.dumps(marker), encoding="utf-8")
    assert cli_turn.read_session_start(fork_file, "fake", fork).resume_id is None
    (fork / cli_turn.CLI_FORK_FILE).write_text(json.dumps({**marker, "keep_turns": 3}), encoding="utf-8")
    assert cli_turn.read_session_start(fork_file, "fake", fork).resume_id == "s-1"


async def test_a_steer_the_cli_took_is_not_given_back_when_the_store_cannot_mark_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The CLI already holds the steer, so a failed delivery mark does not send it again next turn.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    _install(monkeypatch, _wait_for_steer(TurnCompleted(resume_id=None)), frozenset({"steer"}))
    events: list[dict[str, Any]] = []
    stored: list[str] = []
    inbox = _inbox(events, stored)

    def fail(*_args: Any) -> None:
        """Fail as a store error does.

        Args:
            *_args: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("store down")

    monkeypatch.setattr(inbox.store, "mark_delivered", fail)
    await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox), 5)
    assert stored == ["use tabs"]
    assert inbox.store.take("alice", "k1") == []


async def test_a_steer_read_that_a_stopped_turn_cuts_off_goes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store read still runs when the turn ends; the messages it took go back for the next turn.

    Args:
        monkeypatch: Sets a short poll and a slow store read.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    inbox = _inbox([], [])
    reading = threading.Event()
    release = threading.Event()
    take = inbox.store.take

    def slow_take(*args: Any, **kwargs: Any) -> list[tuple[str, str]]:
        """Take the messages after the test lets the read finish.

        Args:
            *args: Passed to the store.
            **kwargs: Passed to the store.

        Returns:
            The taken messages.
        """
        taken = take(*args, **kwargs)
        reading.set()
        release.wait(5)
        return taken

    monkeypatch.setattr(inbox.store, "take", slow_take)
    loop = asyncio.create_task(
        cli_turn._deliver_steers(_Provider(_wait_for_steer(TurnCompleted(resume_id=None)), True), inbox)
    )
    await asyncio.to_thread(reading.wait, 5)
    loop.cancel()
    await asyncio.sleep(0.05)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(loop, 5)
    assert [text for _, text in take("alice", "k1")] == ["use tabs"]


async def test_a_steer_read_that_fails_after_the_turn_is_not_lost(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A stopped turn waits a short time for its store read; a read that fails later still has a reader.

    Args:
        monkeypatch: Sets a short wait.
        caplog: Records the logs.
    """
    monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.01)
    async with quiet_background(caplog):
        take: asyncio.Future[list[tuple[str, str]]] = asyncio.get_running_loop().create_future()
        await cli_turn._return_taken(_inbox([], []), take)
        take.set_exception(RuntimeError("store down"))
        del take
    # A late thread of an earlier test can log here too.
    records = [record for record in caplog.records if record.name == "core.async_tasks"]
    assert [record.levelname for record in records] == ["WARNING"]


async def test_a_provider_without_steer_gets_no_steer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Without ``steer``, the turn never sends the message, so it waits for the next turn.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
    """
    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Run long enough for several polls.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        await asyncio.sleep(0.1)
        yield TurnCompleted(resume_id=None)

    factory = _install(monkeypatch, script)
    inbox = _inbox([], [])
    await asyncio.wait_for(_turn(tmp_path, [], steer_inbox=inbox), 5)
    assert factory.sessions[0].steers == []
    assert [text for _, text in inbox.store.take("alice", "k1")] == ["use tabs"]


async def test_a_stop_interrupts_the_cli_then_closes_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A cancelled turn interrupts the CLI, reads the turn's end, and closes the session last.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Stream text, then end only after the interrupt.

        Args:
            _config: Unused.
            provider: Records the interrupt.

        Yields:
            The text and the interrupted end.
        """
        yield TextDelta("working")
        await provider.interrupted.wait()
        provider.calls.append("ended")
        yield TurnCompleted(resume_id=None, stop_reason="interrupted")

    factory = _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    turn = asyncio.create_task(_turn(tmp_path, events))
    for _ in range(500):
        if events:
            break
        await asyncio.sleep(0.01)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert factory.sessions[0].calls == ["interrupt", "ended", "close"]


@pytest.mark.parametrize("capable", [True, False], ids=["attachments", "no_attachments"])
async def test_attached_files_reach_the_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capable: bool) -> None:
    """With ``attachments`` the config holds the files; without it the prompt names their paths.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        capable: Whether the provider declares ``attachments``.
    """
    seen: dict[str, bytes] = {}

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Read the attached files while the turn runs.

        Args:
            config: Holds the attachments.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        for item in config.attachments:
            seen[item.name] = item.path.read_bytes()
        yield TurnCompleted(resume_id=None)

    factory = _install(monkeypatch, script, frozenset({"attachments"}) if capable else frozenset())
    files = (cli_turn.AttachedFile("../notes.txt", "text/plain", b"hello"),)
    await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(files=files))
    config, prompt = factory.sessions[0].configs[0], factory.sessions[0].prompts[0]
    if capable:
        assert seen == {"notes.txt": b"hello"}
        assert config.attachments[0].mime_type == "text/plain"
        assert "<attached_files>" not in prompt
    else:
        assert config.attachments == ()
        assert "<attached_files>\nThe user attached these files. Read them from disk.\n- " in prompt
        assert "notes.txt (text/plain)\n</attached_files>" in prompt
        assert ".." not in prompt.split("<attached_files>")[1]


@pytest.mark.parametrize("capable", [True, False], ids=["declared", "undeclared"])
async def test_turn_settings_reach_the_session_config_only_when_declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capable: bool
) -> None:
    """Effort, fast mode, plan mode and rollback reach the config only for a provider that declares them.

    A provider without plan mode refuses a plan turn; test_a_plan_turn_never_starts_a_cli_with_no_plan_mode
    covers it.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        capable: Whether the provider declares every feature.
    """
    caps = frozenset({"effort", "fast_mode", "plan_mode", "fork", "rollback"}) if capable else frozenset()
    factory = _install(monkeypatch, _events(TextDelta("ok"), TurnCompleted(resume_id="s-1")), caps)
    for _ in range(3):
        await _turn(tmp_path, [])
    key = json.loads((tmp_path / "cli-session.json").read_text())["session"]
    # A provider without any rollback refuses a rollback; test_a_cli_that_cannot_roll_back covers it.
    settings = cli_turn.CliTurnSettings(
        effort="high",
        fast_mode=True,
        interaction_mode="plan" if capable else "default",
        rewind=capable,
        keep=(key, 1),
    )
    await _turn(tmp_path, [], settings=settings)
    first, resumed = factory.sessions[0].configs[0], factory.sessions[3].configs[0]
    assert (first.fork, first.rollback_turns) == (False, 0)
    assert resumed.resume_id == "s-1"
    if capable:
        assert (resumed.options.effort, resumed.options.fast_mode) == ("high", True)
        assert (resumed.interaction_mode, resumed.fork, resumed.rollback_turns) == ("plan", False, 2)
    else:
        assert (resumed.options.effort, resumed.options.fast_mode) == (None, False)
        assert (resumed.interaction_mode, resumed.fork, resumed.rollback_turns) == ("default", False, 0)


@pytest.mark.parametrize("rollback_turns", [0, 2], ids=["plain", "rollback"])
async def test_a_rollback_without_cli_rollback_replays_the_kept_history_in_a_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rollback_turns: int
) -> None:
    """A CLI with ``replay_rollback`` gets a new session with the kept turns, as T3's ACP rollback does.

    T3 (`provider-acp/src/server/capabilities.ts`) declares `canRollbackThread`
    with no provider truncation, so the next turn replays the kept history.
    A plain turn still resumes the session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        rollback_turns: The turns the edit takes back.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-2")), frozenset({"fork", "replay_rollback"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 4}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    settings = cli_turn.CliTurnSettings(rewind=bool(rollback_turns))
    await _turn(tmp_path, events, settings=settings, history=_HISTORY)
    config, prompt = factory.sessions[0].configs[0], factory.sessions[0].prompts[0]
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    if rollback_turns:
        assert (config.resume_id, config.fork, config.rollback_turns) == (None, False, 0)
        assert "earlier question" in prompt
        assert stored["resume_id"] == "s-2"
        assert stored["session"] != "k"
        assert stored["turns"] == 1
    else:
        assert (config.resume_id, config.rollback_turns) == ("s-1", 0)
        assert "earlier question" not in prompt
        assert (stored["session"], stored["turns"]) == ("k", 5)


async def test_a_cli_that_cannot_roll_back_refuses_the_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A CLI with neither rollback refuses the turn and starts no session, as T3's ``ensureRollback`` does.

    T3's Muse declares ``canRollbackThread: false``, and its command policy
    rejects a rollback before the provider runs.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-2")), frozenset({"fork"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 4}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ServiceError) as caught:
        await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(rewind=True), history=_HISTORY)
    assert caught.value.code == "agent.cli.rollback_unavailable"
    assert factory.sessions == []
    assert json.loads((tmp_path / "cli-session.json").read_text()) == state


async def test_run_generalist_agent_passes_the_cli_settings_to_the_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route's CLI settings reach the turn driver unchanged.

    Args:
        monkeypatch: Replaces the turn driver.
    """
    driven: list[Any] = []

    async def drive(**kwargs: Any) -> str:
        """Record the CLI settings.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The reply.
        """
        driven.append(kwargs["cli_settings"])
        return "ok"

    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    _install(monkeypatch, _events())
    settings = cli_turn.CliTurnSettings(interaction_mode="plan")
    async for _event in generalist.run_generalist_agent(
        wizard_state={},
        chat_history=[],
        user_message="hi",
        model_config=ModelConfig(name="fake/m1"),
        cli_settings=settings,
        command_variables=True,
    ):
        pass
    assert driven == [settings]


_HISTORY = [{"role": "user", "content": "earlier question"}, {"role": "assistant", "content": "earlier answer"}]


def _fork_chat(tmp_path: Path, keep_turns: Any, *, source_turns: int = 5, resume_id: str = "parent") -> Path:
    """Give the chat a copied session file and a fork marker, like the fork route does.

    Args:
        tmp_path: The chat's folder; it holds both files and the source chat's folder.
        keep_turns: The marker's count of the source session's turns that the fork keeps.
        source_turns: The source session's turn count now.
        resume_id: The id that the marker names.

    Returns:
        The source chat's session file.
    """
    source = tmp_path / "source" / "cli-session.json"
    source.parent.mkdir(exist_ok=True)
    source_state = {"provider": "fake", "cwd": "/src", "resume_id": "parent", "session": "k", "turns": source_turns}
    source.write_text(json.dumps(source_state), encoding="utf-8")
    # The copy holds the source's count at the fork; only the source's file is current.
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "parent", "session": "k", "turns": 2}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    marker = {"resume_id": resume_id, "session": "k", "keep_turns": keep_turns, "source": str(source)}
    (tmp_path / cli_turn.CLI_FORK_FILE).write_text(json.dumps(marker), encoding="utf-8")
    return source


async def test_a_forks_first_turn_forks_and_rolls_back_the_source_sessions_later_turns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The rollback counts the source session's turns now, adds the edit's rollback, and has no cap.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="child")), frozenset({"fork", "rollback"}))
    _fork_chat(tmp_path, 3, source_turns=63)
    events: list[dict[str, Any]] = []
    settings = cli_turn.CliTurnSettings(rewind=True, keep=("k", 1))
    await _turn(tmp_path, events, settings=settings, history=_HISTORY)
    first = factory.sessions[0].configs[0]
    assert (first.resume_id, first.fork, first.rollback_turns) == ("parent", True, 62)
    assert "earlier question" not in factory.sessions[0].prompts[0]
    assert not (tmp_path / cli_turn.CLI_FORK_FILE).exists()
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    assert (stored["resume_id"], stored["session"], stored["turns"]) == ("child", "k", 2)
    assert {"event": "cli_session", "data": {"session": "k", "turns": 2}} in events

    await _turn(tmp_path, [])
    second = factory.sessions[1].configs[0]
    assert (second.resume_id, second.fork, second.rollback_turns) == ("child", False, 0)
    assert json.loads((tmp_path / "cli-session.json").read_text())["turns"] == 3


@pytest.mark.parametrize(
    ("capabilities", "turns"),
    [(frozenset({"rollback"}), 0), (frozenset({"fork"}), 1)],
    ids=["no-fork", "no-rollback"],
)
async def test_a_fork_that_the_cli_cannot_make_starts_a_new_session_with_the_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capabilities: frozenset[str], turns: int
) -> None:
    """A provider that cannot fork, or roll back, never resumes the source chat's session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        capabilities: The provider's declared features.
        turns: How many of the source session's turns the fork drops.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="child")), capabilities)
    _fork_chat(tmp_path, 5 - turns)
    await _turn(tmp_path, [], history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.fork, config.rollback_turns) == (None, False, 0)
    assert "earlier question" in factory.sessions[0].prompts[0]
    assert not (tmp_path / cli_turn.CLI_FORK_FILE).exists()


@pytest.mark.parametrize(
    ("marker", "resumed"),
    [('{"resume_id": "older", "keep_turns": 3}', "parent"), ("{not json", None), ('{"resume_id": "parent"}', None)],
    ids=["stale", "unreadable", "no-count"],
)
async def test_a_stale_marker_is_ignored_and_a_broken_one_starts_a_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: str, resumed: str | None
) -> None:
    """A marker for another id is left from a crash; a marker that cannot be read must not resume the source.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        marker: The marker file's text.
        resumed: The id the turn must resume, or ``None`` for a new session.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="child")), frozenset({"fork", "rollback"}))
    _fork_chat(tmp_path, 0)
    (tmp_path / cli_turn.CLI_FORK_FILE).write_text(marker, encoding="utf-8")
    await _turn(tmp_path, [])
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.fork, config.rollback_turns) == (resumed, False, 0)


async def test_a_deleted_chat_interrupts_its_running_turn_and_its_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A delete from another thread stops the turn's CLI and each helper's, also with no stored session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    started = asyncio.Semaphore(0)

    async def script(config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Run until the interrupt.

        Args:
            config: Unused.
            provider: The session.

        Yields:
            The turn's end.
        """
        started.release()
        await provider.interrupted.wait()
        yield TurnCompleted(resume_id="s-1", stop_reason="interrupted")

    factory = _install(monkeypatch, script)
    turns = [asyncio.create_task(_turn(tmp_path, [], helper=helper)) for helper in (False, True, True)]
    for _ in turns:
        await asyncio.wait_for(started.acquire(), 5)
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: tmp_path)
    await asyncio.to_thread(cli_turn.end_chat_cli, "c-1")
    for turn in turns:
        with pytest.raises(cli_turn.TurnInterruptedError):
            await asyncio.wait_for(turn, 5)
    assert ["interrupt" in session.calls for session in factory.sessions] == [True, True, True]
    assert not cli_turn._RUNNING_PROVIDERS


async def test_a_failed_interrupt_of_a_deleted_chats_cli_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the interrupt that a delete sends to a running CLI.

    Args:
        monkeypatch: Lists a CLI that runs for the chat.
        tmp_path: The chat's folder.
        caplog: Records the logs.
    """

    async def interrupt() -> None:
        """Fail as a CLI whose pipe broke.

        Raises:
            BrokenPipeError: Always.
        """
        raise BrokenPipeError

    provider: Any = SimpleNamespace(interrupt=interrupt)
    running = cli_turn._RunningCli(asyncio.get_running_loop(), provider, background_work=False)
    monkeypatch.setattr(cli_turn, "_RUNNING_PROVIDERS", {"c-1": [running]})
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: tmp_path)
    async with quiet_background(caplog) as errors:
        await asyncio.to_thread(cli_turn.end_chat_cli, "c-1")
        errors.append("A task that nobody waits for any more failed")


@pytest.mark.parametrize("owner", [0, 1], ids=["helper", "turn"])
@pytest.mark.parametrize(("provider_id", "outcome"), [("claude-code", "cancelled"), ("pi", None)])
async def test_a_row_stop_reaches_the_cli_that_runs_the_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider_id: str, outcome: str | None, owner: int
) -> None:
    """A Stop finds the work of the chat's CLI and of a helper's; a CLI with no such work gives no end.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        provider_id: The CLI.
        outcome: The expected end.
        owner: The session that runs the work.
    """
    started, stopped = asyncio.Semaphore(0), asyncio.Event()

    async def script(config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Run until the test ends the turn.

        Args:
            config: Unused.
            provider: Unused.

        Yields:
            The turn's end.
        """
        started.release()
        await stopped.wait()
        yield TurnCompleted(resume_id="s-1")

    async def stop_subagent(session: _Provider, call_id: str) -> str | None:
        """Confirm the stop of the call, which only one CLI knows.

        Args:
            session: The asked session.
            call_id: The call.

        Returns:
            The end, or ``None`` for a call that the session does not know.
        """
        return "cancelled" if (session, call_id) == (factory.sessions[owner], "call-old") else None

    monkeypatch.setattr(_Provider, "provider_id", provider_id)
    monkeypatch.setattr(_Provider, "stop_subagent", stop_subagent, raising=False)
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: tmp_path)
    factory = _install(monkeypatch, script, frozenset({"background_work"}) if outcome else frozenset())
    helper = asyncio.create_task(_turn(tmp_path, [], helper=True))
    await asyncio.wait_for(started.acquire(), 5)
    turn = asyncio.create_task(_turn(tmp_path, []))
    await asyncio.wait_for(started.acquire(), 5)
    try:
        assert await cli_turn.stop_cli_background_call("c-1", "call-old") == outcome
    finally:
        stopped.set()
    await asyncio.wait_for(asyncio.gather(turn, helper), 5)


@pytest.mark.parametrize("helper", [False, True], ids=["turn", "helper"])
async def test_a_chat_deleted_during_its_turns_setup_runs_no_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, helper: bool
) -> None:
    """A delete before the CLI of a turn or a helper exists has nothing to interrupt, so no CLI must start.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The test's folder.
        helper: Whether a helper agent starts.
    """
    chat = tmp_path / "deleted-in-setup"
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: chat)
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")))
    create = factory.create

    def create_after_the_delete() -> Any:
        """Delete the chat, then return the provider.

        Returns:
            The fake provider.
        """
        cli_turn.end_chat_cli("c-1")
        return create()

    monkeypatch.setattr(factory, "create", create_after_the_delete)
    with pytest.raises(cli_turn.TurnInterruptedError):
        await _turn(chat, [], helper=helper)
    assert factory.sessions[0].prompts == []
    assert not (chat / "cli-session.json").exists()
    assert not cli_turn._RUNNING_PROVIDERS


async def test_a_chat_deleted_as_its_first_turn_ends_keeps_no_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The delete finds no session file yet, so the turn ends the CLI that it kept and writes no file.

    Args:
        monkeypatch: Installs the fake provider and records the ended sessions.
        tmp_path: The test's folder.
    """
    chat = tmp_path / "deleted-at-the-end"
    ended: list[str] = []
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: chat)
    monkeypatch.setattr(cli_turn, "end_session", ended.append)

    async def script(config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """End well, with the delete just before the end.

        Args:
            config: Unused.
            provider: Unused.

        Yields:
            The turn's end.
        """
        cli_turn.end_chat_cli("c-1")
        yield TurnCompleted(resume_id="s-1")

    _install(monkeypatch, script)
    await _turn(chat, [])
    assert set(ended) == {"s-1"}
    assert not (chat / "cli-session.json").exists()


async def test_a_turn_that_the_delete_cancels_during_its_close_keeps_no_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The delete cancels the turn while its CLI goes to the kept state, and that CLI still ends.

    Args:
        monkeypatch: Installs the fake provider and records the ended sessions.
        tmp_path: The test's folder.
    """
    chat = tmp_path / "cancelled-at-the-end"
    ended: list[str] = []
    closing, closed = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: chat)
    monkeypatch.setattr(cli_turn, "end_session", ended.append)

    async def close(_session: _Provider) -> None:
        """Take until the test lets the close end.

        Args:
            _session: Unused.
        """
        closing.set()
        await closed.wait()

    monkeypatch.setattr(_Provider, "close", close)
    _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")))
    turn = asyncio.create_task(_turn(chat, []))
    await asyncio.wait_for(closing.wait(), 5)
    cli_turn.end_chat_cli("c-1")
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, 5)
    ended.clear()
    closed.set()
    await asyncio.sleep(0.05)
    assert ended == ["s-1"]
    assert not (chat / "cli-session.json").exists()


@pytest.mark.parametrize("how", ["forget", "delete"])
@pytest.mark.parametrize(
    ("marker", "ended"),
    [(None, ["parent"]), ('{"resume_id": "parent"}', []), ('{"resume_id": "older"}', ["parent"]), ("{not json", [])],
    ids=["own", "pending-fork", "stale-marker", "unreadable-marker"],
)
async def test_a_forget_and_a_delete_end_only_the_chats_own_kept_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str, marker: str | None, ended: list[str]
) -> None:
    """The file is the last thing that names the kept CLI; a pending fork's file still names the source chat's CLI.

    Args:
        monkeypatch: Records the ended sessions.
        tmp_path: The test's folder.
        how: What removes the session.
        marker: The fork marker's text, or ``None`` for no marker.
        ended: The sessions that must end.
    """
    chat = tmp_path / "own-cli"
    chat.mkdir()
    state_file = chat / "cli-session.json"
    state_file.write_text(json.dumps({"resume_id": "parent"}), encoding="utf-8")
    if marker is not None:
        (chat / cli_turn.CLI_FORK_FILE).write_text(marker, encoding="utf-8")
    calls: list[str] = []

    def end_session(session_id: str, reason: str | None = None) -> None:
        """Record the end, which must come before the file goes.

        Args:
            session_id: The CLI's session.
            reason: The reason for the chat's record, which only an account switch gives.
        """
        assert reason is None
        assert state_file.exists()
        calls.append(session_id)

    monkeypatch.setattr(cli_turn, "local_workspace", lambda _chat: chat)
    monkeypatch.setattr(cli_turn, "end_session", end_session)
    if how == "forget":
        await cli_turn.forget_cli_session(state_file)
        assert not state_file.exists()
    else:
        cli_turn.end_chat_cli("c-1")
    assert calls == ended


@pytest.mark.parametrize(
    "change",
    ["running", "new-session", "new-id", "fewer-turns", "no-count", "deleted"],
)
async def test_a_fork_whose_source_count_cannot_be_trusted_starts_a_new_session_with_the_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    """A wrong rollback could drop the whole session, so an unknown count gives a new session, as T3's busy fork does.

    Args:
        monkeypatch: Installs the fake provider and marks the source's turn as running.
        tmp_path: The chat's folder.
        change: What happened to the source chat after the fork.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="child")), frozenset({"fork", "rollback"}))
    source = _fork_chat(tmp_path, 3)
    state = json.loads(source.read_text())
    if change == "running":
        monkeypatch.setattr(cli_turn, "_RUNNING_TURNS", {str(source)})
    elif change == "deleted":
        source.unlink()
    else:
        key, value = {
            "new-session": ("session", "k2"),
            "new-id": ("resume_id", "other"),
            "fewer-turns": ("turns", 2),
            "no-count": ("turns", None),
        }[change]
        source.write_text(json.dumps({**state, key: value}), encoding="utf-8")
    events: list[dict[str, Any]] = []
    await _turn(tmp_path, events, history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.fork, config.rollback_turns) == (None, False, 0)
    assert "earlier question" in factory.sessions[0].prompts[0]
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    assert stored["turns"] == 1
    assert stored["session"] != "k"


async def test_each_turn_stores_and_reports_its_session_turn_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A resume adds one turn; a new session or a rollback of the session's own turns starts a new count key.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")), frozenset({"rollback"}))
    reports: list[dict[str, Any]] = []
    for edit in (False, False, True):
        events: list[dict[str, Any]] = []
        keep = (reports[0]["session"], 1) if reports else None
        await _turn(tmp_path, events, settings=cli_turn.CliTurnSettings(rewind=True, keep=keep) if edit else None)
        reports += [e["data"] for e in events if e["event"] == "cli_session"]
    assert [r["turns"] for r in reports] == [1, 2, 2]
    assert reports[0]["session"] == reports[1]["session"] != reports[2]["session"]
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    assert (stored["session"], stored["turns"]) == (reports[2]["session"], 2)


@pytest.mark.parametrize(("wake", "joined"), [(False, True), (True, False)], ids=["joined-user-turn", "wake-turn"])
async def test_a_turn_the_cli_began_leaves_no_count_so_an_edit_and_a_fork_replay_the_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wake: bool, joined: bool
) -> None:
    """The CLI's own turn holds one prompt for each background task that ended, so no count is right.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: Holds the chat's folder and its fork's folder.
        wake: Whether the turn only streams the CLI's own turn.
        joined: Whether the CLI's own turn ran inside a user turn.
    """
    chat = tmp_path / "chat"
    chat.mkdir()
    end = TurnCompleted(resume_id="s-1", joined=joined)
    factory = _install(monkeypatch, _events(TextDelta("ok"), end), frozenset({"fork", "rollback"}))
    state_file = chat / "cli-session.json"
    state = {"provider": "fake", "cwd": str(chat), "resume_id": "s-1", "session": "k", "turns": 2}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    await _turn(chat, events, history=_HISTORY, settings=cli_turn.CliTurnSettings(wake=wake))
    assert factory.sessions[0].configs[0].resume_id == "s-1"
    assert "cli_session" not in [event["event"] for event in events]
    assert json.loads(state_file.read_text()) == {
        "provider": "fake",
        "account": "default",
        "cwd": str(chat),
        "resume_id": "s-1",
    }

    fork = tmp_path / "fork"
    fork.mkdir()
    (fork / "cli-session.json").write_text(json.dumps(state | {"cwd": str(fork)}), encoding="utf-8")
    marker = {"resume_id": "s-1", "session": "k", "keep_turns": 1, "source": str(state_file)}
    (fork / cli_turn.CLI_FORK_FILE).write_text(json.dumps(marker), encoding="utf-8")
    await _turn(fork, [], history=_HISTORY)
    await _turn(chat, [], history=_HISTORY, settings=cli_turn.CliTurnSettings(rewind=True, keep=("k", 1)))
    for later in factory.sessions[1:]:
        config = later.configs[0]
        assert (config.resume_id, config.fork, config.rollback_turns) == (None, False, 0)
        assert "earlier question" in later.prompts[0]


@pytest.mark.parametrize(
    "keep", [None, ("other", 1), ("k", 3)], ids=["no-kept-index", "other-session", "more-than-the-session"]
)
async def test_a_rewind_whose_kept_turns_are_not_in_the_session_replays_the_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keep: tuple[str, int] | None
) -> None:
    """A session that began mid-chat holds the earlier chat only in its first prompt, so it is not rolled back.

    The edit of that first turn finds no kept index in the session; dropping every turn would leave
    the CLI with no history. The turn starts a new session with the kept history instead.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        keep: The kept turns' session index.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-2")), frozenset({"rollback"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 2}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    settings = cli_turn.CliTurnSettings(rewind=True, keep=keep)
    await _turn(tmp_path, [], settings=settings, history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.rollback_turns) == (None, 0)
    assert "earlier question" in factory.sessions[0].prompts[0]


async def test_a_rewind_drops_the_session_turns_after_the_kept_index_not_one_per_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The client's count is only a signal: a steer ran inside its turn, so the kept index decides.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")), frozenset({"rollback"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 2}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(rewind=True, keep=("k", 1)), history=_HISTORY)
    config = factory.sessions[0].configs[0]
    assert (config.resume_id, config.rollback_turns) == ("s-1", 1)


@pytest.mark.parametrize(
    ("settings", "kept"),
    [
        (cli_turn.CliTurnSettings(), {"provider": "fake", "account": "default", "resume_id": "s-1"}),
        (cli_turn.CliTurnSettings(rewind=True, keep=("k", 1)), None),
    ],
    ids=["plain-resume", "rollback"],
)
async def test_a_stopped_turn_leaves_no_session_count_that_a_later_turn_trusts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    settings: cli_turn.CliTurnSettings,
    kept: dict[str, Any] | None,
) -> None:
    """A stop keeps a plain resume's id with no count, and forgets a session that a rollback rewrote.

    The stopped turn may or may not be in the CLI's session, so its old count is wrong.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        settings: The stopped turn's options.
        kept: The session file's fields after the stop, or ``None`` for no file.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Stream text, then end only after the interrupt.

        Args:
            _config: Unused.
            provider: Waits for the interrupt.

        Yields:
            The text and the interrupted end.
        """
        yield TextDelta("working")
        await provider.interrupted.wait()
        yield TurnCompleted(resume_id=None, stop_reason="interrupted")

    _install(monkeypatch, script, frozenset({"rollback"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 2}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    turn = asyncio.create_task(_turn(tmp_path, events, settings=settings, history=_HISTORY))
    for _ in range(500):
        if events:
            break
        await asyncio.sleep(0.01)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    path = tmp_path / "cli-session.json"
    stored = json.loads(path.read_text()) if path.exists() else None
    assert stored == (kept and {**kept, "cwd": str(tmp_path)})


async def test_a_session_with_no_count_reports_no_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A session file from before the count resumes, but its turns get no index that a fork could trust.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1"}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    await _turn(tmp_path, events)
    assert factory.sessions[0].configs[0].resume_id == "s-1"
    assert [e for e in events if e["event"] == "cli_session"] == []
    assert json.loads((tmp_path / "cli-session.json").read_text()) == {**state, "account": "default"}


async def test_a_failed_resume_runs_the_turn_again_in_a_new_session_with_the_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A provider that cannot resume or roll back gets the whole history in a new session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Fail the resume, then answer in the new session.

        Args:
            config: The session config.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        if config.resume_id:
            yield TurnCompleted(resume_id=None, stop_reason="error", error="gone", resume_failed=True)
        else:
            yield TextDelta("fresh")
            yield TurnCompleted(resume_id="new")

    factory = _install(monkeypatch, script, frozenset({"fork", "rollback"}))
    _fork_chat(tmp_path, 1)
    reply = await _turn(tmp_path, [], history=_HISTORY)
    assert reply == "fresh"
    retry = factory.sessions[1].configs[0]
    assert (retry.resume_id, retry.fork, retry.rollback_turns) == (None, False, 0)
    assert "earlier question" not in factory.sessions[0].prompts[0]
    assert "earlier question" in factory.sessions[1].prompts[0]
    assert [s.calls for s in factory.sessions] == [["close"], ["close"]]
    assert json.loads((tmp_path / "cli-session.json").read_text())["resume_id"] == "new"
    assert not (tmp_path / cli_turn.CLI_FORK_FILE).exists()


@pytest.mark.parametrize("stores", [True, False])
async def test_a_failed_resume_gives_the_taken_steers_to_the_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stores: bool
) -> None:
    """A message that the refused session took reaches the new session once, after the message of the turn.

    Args:
        monkeypatch: Installs the fake provider and a short poll.
        tmp_path: The chat's folder.
        stores: Whether the chat can store the steers.
    """

    async def script(config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Take two steers and refuse the resume, then answer in the new session.

        Args:
            config: The session config.
            provider: Records the steers.

        Yields:
            The end of the turn.
        """
        if config.resume_id:
            await provider.steered.wait()
            provider.steered.clear()
            inbox.store.post("alice", "k1", "and no semicolons")
            await provider.steered.wait()
            yield TurnCompleted(resume_id=None, stop_reason="error", error="No.", resume_failed=True)
        else:
            yield TextDelta("ok")
            yield TurnCompleted(resume_id="new")

    monkeypatch.setattr(cli_turn, "_STEER_POLL_SECONDS", 0.01)
    factory = _install(monkeypatch, script, frozenset({"steer"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "old"}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    events: list[dict[str, Any]] = []
    stored: list[str] = []
    inbox = _inbox(events, stored)
    if not stores:

        def fail(_text: str) -> None:
            """Fail like a chat store that is gone.

            Args:
                _text: Unused.

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("no store")

        inbox.on_taken = fail
    reply = await asyncio.wait_for(_turn(tmp_path, events, steer_inbox=inbox, history=_HISTORY), 10)
    assert reply == "ok"
    refused, fresh = factory.sessions
    assert refused.steers == ["use tabs", "and no semicolons"]
    assert fresh.steers == []
    [prompt] = fresh.prompts
    parts = ["earlier question", "earlier answer", "hi", "use tabs", "and no semicolons"]
    places = [prompt.rindex(part) for part in parts]
    assert places == sorted(places)
    assert [prompt.count(part) for part in parts[3:]] == [1, 1]
    assert stored == (parts[3:] if stores else [])
    assert [e["data"]["text"] for e in events if e["event"] == STEER_APPLIED_EVENT] == parts[3:]
    assert inbox.store.take("alice", "k1") == []
    session = json.loads((tmp_path / "cli-session.json").read_text())
    assert session["resume_id"] == "new"
    assert "steered" not in session


async def test_a_wake_turn_whose_cli_is_gone_starts_no_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A wake turn with nothing to stream ends, and the chat keeps its session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    gone = TurnCompleted(resume_id=None, stop_reason="error", error="gone", resume_failed=True)
    factory = _install(monkeypatch, _events(gone), frozenset({"fork", "rollback"}))
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 2}
    (tmp_path / "cli-session.json").write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(cli_turn.TurnInterruptedError):
        await _turn(tmp_path, [], history=_HISTORY, settings=cli_turn.CliTurnSettings(wake=True))
    assert len(factory.sessions) == 1
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    # The CLI may have written its own turn before it ended, so the old count is gone.
    assert stored == {"provider": "fake", "account": "default", "cwd": str(tmp_path), "resume_id": "s-1"}


async def test_a_failed_resume_sends_no_context_usage_and_the_retry_sends_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only the attempt that runs the turn reports its context, so the turn sends one ``context_usage``.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Report the old session's usage and fail the resume, then answer in the new session.

        Args:
            config: The session config.
            _provider: Unused.

        Yields:
            The usage and the end of the turn.
        """
        if config.resume_id:
            yield UsageUpdated(900, context_window=1000)
            yield TurnCompleted(resume_id=None, stop_reason="error", error="gone", resume_failed=True)
        else:
            yield UsageUpdated(40, context_window=1000)
            yield TextDelta("fresh")
            yield TurnCompleted(resume_id="new")

    _install(monkeypatch, script, frozenset({"fork", "rollback"}))
    _fork_chat(tmp_path, 1)
    events: list[dict[str, Any]] = []
    await _turn(tmp_path, events, history=_HISTORY)
    assert [e["data"]["used_tokens"] for e in events if e["event"] == "context_usage"] == [40]


def _config(tmp_path: Path) -> SessionConfig:
    """Build a session config for a direct ``_stream_turn`` call.

    Args:
        tmp_path: The working folder.

    Returns:
        The config.
    """
    return SessionConfig(
        model="m1",
        cwd=tmp_path,
        mode=ChatMode.AUTO,
        mcp=McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t"),
    )


async def _never(_pending: dict[str, Any]) -> tuple[bool, str]:
    """Wait for an answer the user never gives.

    Args:
        _pending: Unused.

    Returns:
        Never returns.
    """
    await asyncio.Event().wait()
    return False, "once"


@pytest.mark.parametrize(
    "end",
    [TurnCompleted(resume_id=None, stop_reason="end_turn"), TurnCompleted(resume_id=None, stop_reason="error"), None],
)
async def test_an_open_approval_expires_when_the_turn_ends(tmp_path: Path, end: TurnCompleted | None) -> None:
    """A card that still waits when the provider's turn ends gets ``approval_expired``.

    Args:
        tmp_path: The working folder.
        end: The turn's last event, or ``None`` when the CLI stops with no end.
    """
    cards: list[dict[str, Any]] = []

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Record the card, then wait forever.

        Args:
            pending: The card.

        Returns:
            Never returns.
        """
        cards.append(pending)
        return await _never(pending)

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask for an approval, then end before the answer.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The request and the end.
        """
        yield ApprovalRequested(request_id="r1", kind="command", title="rm", detail="", input={})
        for _ in range(500):
            if cards:
                break
            await asyncio.sleep(0.01)
        if end is not None:
            yield end

    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, approve)
    assert events[-1] == {"event": "approval_expired", "data": {"id": cards[0]["id"]}}


async def test_a_stopped_turn_expires_its_open_approval(tmp_path: Path) -> None:
    """A user stop with a card still open expires the card.

    Args:
        tmp_path: The working folder.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask for an approval, then end only after the interrupt.

        Args:
            _config: Unused.
            provider: Records the interrupt.

        Yields:
            The request and the interrupted end.
        """
        yield ApprovalRequested(request_id="r1", kind="command", title="rm", detail="", input={})
        await provider.interrupted.wait()
        yield TurnCompleted(resume_id=None, stop_reason="interrupted")

    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    turn = asyncio.create_task(cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never))
    await asyncio.sleep(0.2)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert len([e for e in events if e["event"] == "approval_expired"]) == 1


async def test_a_withdrawn_request_closes_its_card_and_the_turn_goes_on(tmp_path: Path) -> None:
    """A request the CLI withdraws, as a stopped subagent's, closes its card at once; the turn goes on.

    Args:
        tmp_path: The working folder.
    """
    cards: list[dict[str, Any]] = []
    asked: list[str] = []
    question_closed = asyncio.Event()

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Record the card, then wait forever.

        Args:
            pending: The card.

        Returns:
            Never returns.
        """
        cards.append(pending)
        return await _never(pending)

    async def ask_input(questions: list[dict[str, Any]]) -> dict[str, list[str]]:
        """Record the question, then wait until the turn closes it.

        Args:
            questions: The event's questions.

        Returns:
            Never returns.
        """
        asked.append(questions[0]["id"])
        try:
            await asyncio.Event().wait()
        finally:
            question_closed.set()
        return {}

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask for an approval and a question, withdraw both, then go on.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The requests, their withdrawals, more text and the end.
        """
        yield ApprovalRequested(request_id="s1/r1", kind="command", title="rm", detail="", input={})
        yield UserInputRequested("s1/r2", (InputQuestion("q1", "Which?"),))
        for _ in range(500):
            if cards and asked:
                break
            await asyncio.sleep(0.01)
        yield RequestWithdrawn("s1/r1")
        yield RequestWithdrawn("s1/r2")
        # The question closes before the turn ends, which would close it too.
        await asyncio.wait_for(question_closed.wait(), 2)
        yield TextDelta("after")
        yield TurnCompleted(resume_id=None)

    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    reply, _ = await asyncio.wait_for(
        cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, approve, ask_input), 5
    )

    assert reply == "after"
    expired = [e for e in events if e["event"] == "approval_expired"]
    assert expired == [{"event": "approval_expired", "data": {"id": cards[0]["id"]}}]
    assert events.index(expired[0]) < next(i for i, e in enumerate(events) if e["event"] == "message_patch")


class _StoppableProvider(_Provider):
    """A provider session that also stops subagents."""

    async def stop_subagent(self, call_id: str) -> str:
        """Record the stop and report the subagent as cancelled.

        Args:
            call_id: The subagent call.

        Returns:
            ``cancelled``.
        """
        self.calls.append(f"stop:{call_id}")
        self.interrupted.set()
        return "cancelled"


@pytest.mark.parametrize("owner", ["alice", None])
async def test_only_the_turns_owner_stops_a_running_subagent(tmp_path: Path, owner: str | None) -> None:
    """A running subagent is stoppable by its owner until it ends, and only when the provider can stop it.

    Args:
        tmp_path: The working folder.
        owner: The turn's stop owner; ``None`` for a provider without ``stop_subagent``.
    """

    async def script(_config: SessionConfig, provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Start a subagent, and end it after the stop or a short wait.

        Args:
            _config: Unused.
            provider: Records the stop.

        Yields:
            The subagent's start and end, and the turn's end.
        """
        yield ToolStarted(call_id="a1", name="Agent", title="Agent", input={}, kind="subagent")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(provider.interrupted.wait(), 1)
        yield ToolFinished(call_id="a1", output="stopped", is_error=True)
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    stops = cli_turn.get_subagent_stops()
    provider: Any = _StoppableProvider(script, True)
    events: list[dict[str, Any]] = []
    turn = asyncio.create_task(
        cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never, stop_owner=owner)
    )
    for _ in range(500):
        if events:
            break
        await asyncio.sleep(0.01)
    assert await asyncio.to_thread(stops.stop, "nope", "alice") == ("unknown", None)
    if owner is None:
        assert await asyncio.to_thread(stops.stop, "a1", "alice") == ("unknown", None)
    else:
        assert await asyncio.to_thread(stops.stop, "a1", "bob") == ("forbidden", None)
        assert await asyncio.to_thread(stops.stop, "a1", "alice") == ("stopped", "cancelled")
        assert provider.calls == ["stop:a1"]
    await turn
    assert await asyncio.to_thread(stops.stop, "a1", "alice") == ("unknown", None)


async def test_only_a_stoppable_subagent_offers_stop_and_its_thinking_nests(tmp_path: Path) -> None:
    """A subagent row that no stop can reach offers no Stop; a subagent's thinking names its row.

    Args:
        tmp_path: The working folder.
    """

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Start a stoppable subagent with thinking, and a nested subagent that no stop reaches.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The subagents' rows, the thinking and the turn's end.
        """
        yield ToolStarted(call_id="a1", name="Agent", title="Agent", input={}, kind="subagent")
        yield ReasoningDelta("hm", parent_call_id="a1")
        yield ToolStarted(
            call_id="a1:0", name="scout", title="scout", input={}, kind="subagent", parent_call_id="a1", stoppable=False
        )
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    provider: Any = _StoppableProvider(script, True)
    events: list[dict[str, Any]] = []
    await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never, stop_owner="alice")

    starts = {e["data"]["id"]: e["data"].get("stoppable") for e in events if e["event"] == "tool_start"}
    assert starts == {"a1": True, "a1:0": False}
    assert {"event": "reasoning_patch", "data": {"chunk": "hm", "parent_id": "a1"}} in events


async def test_a_second_turn_of_the_chat_waits_until_the_first_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An edit sent while the stopped turn still ends reads the session that turn left, never a stale one.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    release = asyncio.Event()
    resumes: list[str | None] = []

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Hold the first turn open until the test lets it end.

        Args:
            config: The turn's session settings.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        resumes.append(config.resume_id)
        if len(resumes) == 1:
            await release.wait()
        yield TurnCompleted(resume_id=f"s-{len(resumes)}")

    _install(monkeypatch, script)
    first = asyncio.create_task(_turn(tmp_path, []))
    await asyncio.sleep(0.2)
    second = asyncio.create_task(_turn(tmp_path, []))
    await asyncio.sleep(0.2)
    assert resumes == [None]
    assert cli_turn.cli_turn_running(tmp_path / "cli-session.json")
    release.set()
    await asyncio.gather(first, second)
    assert resumes == [None, "s-1"]
    assert not cli_turn.cli_turn_running(tmp_path / "cli-session.json")


async def test_a_turn_the_user_cancelled_keeps_the_chats_cli_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Cancel on an approval interrupts the CLI with no error; the next turn still resumes the chat's session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    ends = iter([TurnCompleted(resume_id="s-1"), TurnCompleted(resume_id="s-1", stop_reason="interrupted")])

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """End the first turn well and the second as interrupted.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The turn's end.
        """
        yield next(ends)

    _install(monkeypatch, script)
    await _turn(tmp_path, [])
    # As T3 marks the turn interrupted, the turn ends with its own signal, not a ServiceError.
    with pytest.raises(cli_turn.TurnInterruptedError):
        await _turn(tmp_path, [])
    stored = json.loads((tmp_path / "cli-session.json").read_text(encoding="utf-8"))
    assert stored["resume_id"] == "s-1"
    assert "turns" not in stored or stored["turns"] is None


async def test_a_cli_that_cannot_roll_back_retries_in_a_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no session to take turns back from (a failed turn deletes it), the retry replays the kept turns.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TextDelta("ok"), TurnCompleted(resume_id="s-2")), frozenset({"fork"}))
    reply = await _turn(tmp_path, [], settings=cli_turn.CliTurnSettings(rewind=True), history=_HISTORY)
    assert reply == "ok"
    assert factory.sessions[0].configs[0].resume_id is None


async def test_a_fork_holds_its_source_chat_only_until_the_cli_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No source turn starts between the fork's count and the CLI's fork, nor waits for the fork's whole turn.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: Holds the two chats' folders.
    """
    source, fork = tmp_path / "source", tmp_path / "fork"
    source.mkdir()
    fork.mkdir()
    (fork / cli_turn.CLI_FORK_FILE).write_text(
        json.dumps({"source": str(source / "cli-session.json")}), encoding="utf-8"
    )
    cli_started, release = asyncio.Event(), asyncio.Event()
    started: list[Path] = []

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Hold the fork's CLI before its first event, then again after it.

        Args:
            config: The turn's session settings.
            _provider: Unused.

        Yields:
            A reply, then the end of the turn.
        """
        started.append(config.cwd)
        if config.cwd == fork:
            await cli_started.wait()
            yield TextDelta("forked")
            await release.wait()
        yield TurnCompleted(resume_id="s-1")

    _install(monkeypatch, script)
    fork_turn = asyncio.create_task(_turn(fork, []))
    await asyncio.sleep(0.2)
    source_turn = asyncio.create_task(_turn(source, []))
    await asyncio.sleep(0.2)
    assert started == [fork]
    cli_started.set()
    await asyncio.wait_for(source_turn, 2)
    assert started == [fork, source]
    release.set()
    await fork_turn


async def test_a_fork_frees_its_source_chat_when_its_first_cli_event_asks_the_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A question as the CLI's first event, which sends no event of its own, frees the source chat.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: Holds the two chats' folders.
    """
    source, fork = tmp_path / "source", tmp_path / "fork"
    source.mkdir()
    fork.mkdir()
    (fork / cli_turn.CLI_FORK_FILE).write_text(
        json.dumps({"source": str(source / "cli-session.json")}), encoding="utf-8"
    )
    answered = asyncio.Event()

    async def script(config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Ask the fork's question first, and end once the user answers.

        Args:
            config: The turn's session settings.
            _provider: Unused.

        Yields:
            The question, then the end of the turn.
        """
        if config.cwd == fork:
            yield UserInputRequested("q1", (InputQuestion(id="a", question="Pick?"),))
            await answered.wait()
        yield TurnCompleted(resume_id="s-1")

    async def ask(_questions: Any) -> dict[str, list[str]]:
        """Wait for the user's answer.

        Args:
            _questions: Unused.

        Returns:
            No answers.
        """
        await answered.wait()
        return {}

    _install(monkeypatch, script, frozenset({"user_input"}))
    fork_turn = asyncio.create_task(_turn(fork, [], ask_input=ask))
    await asyncio.sleep(0.2)
    await asyncio.wait_for(_turn(source, []), 2)
    answered.set()
    await fork_turn


async def test_a_fork_waits_while_its_source_chat_stores_an_edit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A source chat lock with no running turn (an edit being stored) makes the fork wait for it.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: Holds the two chats' folders.
    """
    source, fork = tmp_path / "source", tmp_path / "fork"
    source.mkdir()
    fork.mkdir()
    (fork / cli_turn.CLI_FORK_FILE).write_text(
        json.dumps({"source": str(source / "cli-session.json")}), encoding="utf-8"
    )
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s-1")))
    source_lock = cli_turn.chat_lock(source / "cli-session.json")
    async with source_lock:
        fork_turn = asyncio.create_task(_turn(fork, []))
        await asyncio.sleep(0.2)
        assert not factory.sessions
    await asyncio.wait_for(fork_turn, 2)
    assert len(factory.sessions) == 1


def test_a_rewind_is_refused_only_when_the_no_rollback_session_would_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pending fork, a session in another folder or one with no count starts a new session, so no refusal.

    Args:
        monkeypatch: Installs the fake provider with no rollback.
        tmp_path: The chat's folder.
    """
    _install(monkeypatch, _events(), frozenset())
    state_file = tmp_path / cli_turn.CLI_SESSION_FILE
    state = {"provider": "fake", "cwd": str(tmp_path), "resume_id": "s-1", "session": "k", "turns": 4}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 3)) is True
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 4)) is False
    # The CLI turn knows its folder: a session of another folder does not resume.
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 3), tmp_path / "other") is False
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 3), tmp_path) is True
    # A stopped turn leaves no trusted count, so the next turn does not resume through a rewind.
    cli_turn._write_resume_id(state_file, "fake", tmp_path, "s-1")
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 3)) is False
    state_file.write_text(json.dumps(state), encoding="utf-8")
    marker = {"resume_id": "s-1", "session": "k", "keep_turns": 3, "source": str(tmp_path / "source.json")}
    state_file.with_name(cli_turn.CLI_FORK_FILE).write_text(json.dumps(marker), encoding="utf-8")
    assert cli_turn.rollback_refused("fake/m1", state_file, ("k", 2)) is False


async def test_the_cli_title_goes_to_on_title_and_not_to_the_chat(tmp_path: Path) -> None:
    """A ``SessionTitled`` event reaches the turn's title callback and emits no chat event.

    Args:
        tmp_path: The working folder.
    """

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Name the session, then end.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The title and the end.
        """
        yield SessionTitled(title="Fix the CSV upload")
        yield TurnCompleted(resume_id="s1", stop_reason="end_turn")

    titles: list[str] = []

    async def on_title(title: str) -> None:
        """Record the title.

        Args:
            title: The CLI's title.
        """
        titles.append(title)

    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never, on_title=on_title)
    assert titles == ["Fix the CSV upload"]
    assert all(event["event"] != "session_titled" for event in events)


async def test_a_claude_turn_and_prewarm_read_the_sign_out_count_before_the_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The config carries the sign-out count from before the token read, not one a sign-out raised after it.

    Args:
        monkeypatch: Installs the fake provider and a token read that a sign-out follows.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s1", stop_reason="end_turn")))
    monkeypatch.setattr(factory, "binary", "claude", raising=False)
    prewarmed: list[SessionConfig] = []

    async def prewarm(config: SessionConfig) -> bool:
        """Record the prewarm's config.

        Args:
            config: The draft's config.

        Returns:
            True.
        """
        prewarmed.append(config)
        return True

    monkeypatch.setattr(factory, "prewarm", prewarm, raising=False)
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())

    def token_then_sign_out(_settings: Any) -> str:
        """Return the old token, then raise the count as a sign-out right after the read does.

        Args:
            _settings: Unused.

        Returns:
            The old token.
        """
        kept_clis.sign_outs[factory.provider_id, ""] += 1
        return "old-token"

    monkeypatch.setattr(cli_turn, "claude_login_token", token_then_sign_out)
    before = kept_clis.login_count(factory.provider_id)
    assert await cli_turn.prewarm_host_cli("fake/m1", ChatMode.AUTO, cli_turn.CliTurnSettings())
    [draft] = prewarmed
    assert (draft.login_generation, draft.env) == (before, {"CLAUDE_CODE_OAUTH_TOKEN": "old-token"})
    before = kept_clis.login_count(factory.provider_id)
    await _turn(tmp_path, [])
    [config] = factory.sessions[0].configs
    assert (config.login_generation, config.env) == (before, {"CLAUDE_CODE_OAUTH_TOKEN": "old-token"})


@pytest.mark.parametrize(
    ("kind", "name", "is_error_end"),
    [
        ("command", "commandExecution", False),  # Codex
        ("command", "execute", False),  # ACP: Copilot, Kiro and the other registry CLIs
        ("command", "bash", False),  # OpenCode, Pi, fx
        ("command", "shell", True),  # Muse, with a turn that ends in an error
        ("subagent", "task", False),
    ],
)
async def test_work_that_a_cli_leaves_without_an_end_is_lost(
    tmp_path: Path, kind: Any, name: str, is_error_end: bool
) -> None:
    """A CLI that closes after its turn never reports this end, so the row says lost and never done (B-4).

    Args:
        tmp_path: The working folder.
        kind: The kind of the call.
        name: The CLI's name of its tool.
        is_error_end: Whether the turn ends with an error.
    """
    end = TurnCompleted(resume_id="s", stop_reason="error" if is_error_end else "end_turn")
    script = _events(
        ToolStarted(call_id="ended", name=name, title=name, input={}, kind=kind),
        ToolFinished(call_id="ended", output="ok", is_error=False),
        ToolStarted(call_id="open", name=name, title=name, input={}, kind=kind),
        ToolOutputDelta(call_id="open", text="x" * 5_000),
        ToolOutputDelta(call_id="open", text="last line"),
        end,
    )
    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    with contextlib.suppress(Exception):
        await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never)
    lost = [event["data"] for event in events if event["event"] == "background_end"]
    kept = ("x" * 5_000 + "last line")[-2_000:]
    assert lost == [{"id": "open", "outcome": "lost", "backgroundReason": "cli_closed", "backgroundOutput": kept}]
    ends = {event["data"]["id"]: event["data"] for event in events if event["event"] == "tool_end"}
    assert (ends["open"]["background"], ends["open"]["result"]) == (True, "")
    assert "background" not in ends["ended"]


@pytest.mark.parametrize(
    ("capabilities", "reasons"),
    [
        (frozenset(), {"open": "ends_with_reply", "moved": "ends_with_reply"}),
        (frozenset({"background_work"}), {"open": "cli_closed"}),
    ],
)
async def test_the_row_says_that_this_cli_ends_its_work_with_its_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capabilities: frozenset[str], reasons: dict[str, str]
) -> None:
    """A CLI that never stays up for its work gives its own reason, also for work it moved to the background.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The working folder.
        capabilities: The provider's capabilities.
        reasons: The reason of each lost call; a kept CLI reports the end of "moved" later.
    """
    script = _events(
        ToolStarted(call_id="open", name="bash", title="npm run dev", input={}, kind="command"),
        ToolStarted(call_id="moved", name="bash", title="npm run dev", input={}, kind="command"),
        ToolFinished(call_id="moved", output="started", is_error=False, background=True),
        ToolStarted(call_id="ended", name="bash", title="ls", input={}, kind="command"),
        ToolFinished(call_id="ended", output="started", is_error=False, background=True),
        BackgroundEnded(call_id="ended", outcome="completed"),
        TurnCompleted(resume_id="s", stop_reason="end_turn"),
    )
    _install(monkeypatch, script, capabilities)
    events: list[dict[str, Any]] = []
    await _turn(tmp_path, events)
    ends = [event["data"] for event in events if event["event"] == "background_end"]
    assert {end["id"]: end["backgroundReason"] for end in ends if end["outcome"] == "lost"} == reasons
    assert [end["id"] for end in ends].count("ended") == 1


async def test_background_work_that_its_cli_cannot_stop_alone_shows_no_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A kept CLI can say that one call has no Stop, and only that row hides it.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The working folder.
    """
    script = _events(
        ToolStarted(call_id="c1", name="bash", title="ls", input={}, kind="command"),
        ToolStarted(call_id="c2", name="bash", title="ls", input={}, kind="command"),
        ToolFinished(call_id="c1", output="", is_error=False, background=True, stoppable=False),
        ToolFinished(call_id="c2", output="", is_error=False, background=True),
        TurnCompleted(resume_id="s", stop_reason="end_turn"),
    )
    _install(monkeypatch, script, frozenset({"background_work"}))
    events: list[dict[str, Any]] = []
    await _turn(tmp_path, events)
    handed = {event["data"]["id"]: event["data"].get("stoppable") for event in events if event["event"] == "tool_end"}
    assert handed == {"c1": False, "c2": None}


async def test_work_with_an_end_leaves_no_open_call(tmp_path: Path) -> None:
    """A CLI that reports each end, as OpenCode and Pi do for their subagents, gets no lost row.

    Args:
        tmp_path: The working folder.
    """
    script = _events(
        ToolStarted(call_id="a1", name="task", title="task", input={}, kind="subagent"),
        ToolStarted(call_id="c1", name="bash", title="ls", input={}, kind="command", parent_call_id="a1"),
        ToolFinished(call_id="c1", output="ok", is_error=False),
        ToolFinished(call_id="a1", output="done", is_error=False),
        TurnCompleted(resume_id="s", stop_reason="end_turn"),
    )
    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never)
    assert not [event for event in events if event["event"] == "background_end"]


async def test_a_long_turn_reports_its_context_while_it_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A snapshot after the wait goes out at once with no cost; the turn's last report stays complete (B-13).

    Args:
        tmp_path: The working folder.
        monkeypatch: Removes the wait between two reports.
    """
    monkeypatch.setattr(cli_turn, "_LIVE_USAGE_SECONDS", 0.0)
    script = _events(
        UsageUpdated(100, context_window=1000),
        UsageUpdated(200, context_window=1000),
        TurnCompleted(resume_id="s", stop_reason="end_turn"),
    )
    events: list[dict[str, Any]] = []
    provider: Any = _Provider(script, True)
    await cli_turn._stream_turn(provider, _config(tmp_path), "hi", set(), events.append, _never)
    usage = [event["data"] for event in events if event["event"] == "context_usage"]
    assert [(data["used_tokens"], data.get("live")) for data in usage] == [(100, True), (200, True), (200, None)]


async def test_a_turn_and_an_update_of_one_cli_never_overlap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An update refuses the turn before the CLI starts, and a running turn refuses the update.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    claims: list[bool] = []

    async def script(_config: SessionConfig, _provider: _Provider) -> AsyncIterator[ProviderEvent]:
        """Try to start an update in the middle of the turn.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        claims.append(cli_busy.begin_update("fake"))
        yield TurnCompleted(resume_id="s-1")

    factory = _install(monkeypatch, script)
    assert cli_busy.begin_update("fake")
    try:
        with pytest.raises(ServiceError, match="is updating now") as caught:
            await _turn(tmp_path, [])
        assert (caught.value.code, caught.value.params) == ("agent.cli.updating", {"cli": factory.label})
        assert not await cli_turn.prewarm_host_cli("fake/m1", ChatMode.AUTO, cli_turn.CliTurnSettings())
    finally:
        cli_busy.end_update("fake")
    assert factory.sessions == []
    await _turn(tmp_path, [])
    assert claims == [False]
    assert cli_busy.begin_update("fake")
    cli_busy.end_update("fake")


async def test_the_code_mode_switch_of_each_message_reaches_the_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The prewarm and each turn get the switch as it is at that moment.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s1", stop_reason="end_turn")))
    prewarmed: list[SessionConfig] = []

    async def prewarm(config: SessionConfig) -> bool:
        """Record the prewarm's config.

        Args:
            config: The draft's config.

        Returns:
            True.
        """
        prewarmed.append(config)
        return True

    monkeypatch.setattr(factory, "prewarm", prewarm, raising=False)
    for code_mode in (False, True, False):
        settings = cli_turn.CliTurnSettings(code_mode=code_mode)
        assert await cli_turn.prewarm_host_cli("fake/m1", ChatMode.AUTO, settings)
        await _turn(tmp_path, [], settings=settings)
    assert [config.code_mode for config in prewarmed] == [False, True, False]
    assert [config.code_mode for session in factory.sessions for config in session.configs] == [False, True, False]


@pytest.mark.parametrize("provider", [codex.PROVIDER, opencode.PROVIDER, pi.PROVIDER], ids=lambda one: one.binary)
@pytest.mark.parametrize("mode", [ChatMode.SUPERVISED, ChatMode.AUTO])
@pytest.mark.parametrize("started", [False, True], ids=["started-off", "started-on"])
@pytest.mark.parametrize("now", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("message", ["hello", "/compact", "/Users/me/notes.txt"], ids=["text", "command", "path"])
async def test_a_cli_that_resumes_each_session_never_gets_the_code_mode_mark(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: Any,
    mode: ChatMode,
    started: bool,
    now: bool,
    message: str,
) -> None:
    """Codex, OpenCode and Pi go on in the same session after each change, and only the switch reaches them.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        provider: The real CLI whose name and features the fake has.
        mode: The runtime mode.
        started: The switch at the session's start.
        now: The switch now.
        message: The user's message, which is sent twice.
    """
    end = TurnCompleted(resume_id="s1", stop_reason="end_turn")
    factory = _install(monkeypatch, _events(end), provider.capabilities)
    monkeypatch.setattr(factory, "binary", provider.binary, raising=False)
    monkeypatch.setattr(factory, "provider_id", provider.provider_id, raising=False)
    monkeypatch.setattr(registry, "PROVIDERS", {provider.provider_id: factory})
    turn = partial(_turn, tmp_path, [], model=f"{provider.provider_id}/m1", mode=mode)
    await turn(message="one", settings=cli_turn.CliTurnSettings(code_mode=started))
    history = [{"role": "user", "content": "one"}, {"role": "assistant", "content": "earlier answer"}]
    for _ in range(2):
        await turn(message=message, history=history, settings=cli_turn.CliTurnSettings(code_mode=now))
        state = json.loads(await asyncio.to_thread((tmp_path / "cli-session.json").read_text))
        assert state["resume_id"] == "s1"
        assert "code_mode" not in state
    [first, *later] = [config for session in factory.sessions for config in session.configs]
    assert (first.resume_id, first.code_mode) == (None, started)
    assert [(config.resume_id, config.code_mode) for config in later] == [("s1", now)] * 2
    assert all("earlier answer" not in prompt for session in factory.sessions for prompt in session.prompts)
