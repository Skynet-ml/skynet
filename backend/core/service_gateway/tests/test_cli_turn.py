"""Tests for a chat turn on a host CLI provider.

A fake provider stands in for the CLI adapters in ``chat_providers``. It
records the session config and plays a scripted list of provider events, so
the tests cover the mapping to chat events, the approvals, the resume file and
the turn's MCP server without a real CLI.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import httpx
import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from core.exceptions import ServiceError
from core.local.chat_providers import claude, copilot, kiro, registry
from core.local.chat_providers.base import (
    COMMAND_WITHOUT_HISTORY,
    ApprovalDecision,
    ApprovalRequested,
    ChatMode,
    ContextItem,
    McpEndpoint,
    Notice,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    SessionConfig,
    TextDelta,
    ToolFinished,
    ToolStarted,
    TurnCompleted,
    UsageUpdated,
)
from core.local.chat_providers.context_split import row_items
from core.models import ModelConfig
from core.service_gateway.agents import cli_turn, deferred_tools, generalist
from core.service_gateway.agents.agent_program import SUBMIT_TOOL, AgentProgram
from core.service_gateway.agents.approval_choices import ApprovalChoice
from core.service_gateway.agents.generalist import (
    SUBAGENT_EXCLUDED_TOOLS,
    ApprovalRegistry,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    approval_key,
)
from core.service_gateway.agents.subagents import subagent_mcp_url, tag_parent

# A script gets the session config and the provider, and yields the turn's events.
Script = Callable[[SessionConfig, "_FakeProvider"], AsyncIterator[ProviderEvent]]


class _FakeProvider:
    """A provider session that plays one script."""

    provider_id = "fake"

    def __init__(self, script: Script) -> None:
        """Bind the session to its script.

        Args:
            script: The turn's events.
        """
        self.script = script
        self.configs: list[SessionConfig] = []
        self.prompts: list[str] = []
        self.answers: dict[str, ApprovalDecision] = {}
        self.answered = asyncio.Event()
        self.closed = False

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
        """Record an approval answer.

        Args:
            request_id: The request.
            decision: The answer.
        """
        self.answers[request_id] = decision
        self.answered.set()

    async def interrupt(self) -> None:
        """Do nothing; the tests stop a turn by cancelling it."""

    async def close(self) -> None:
        """Record the close."""
        self.closed = True


class _FakeFactory:
    """A provider factory that hands out one fake session per turn."""

    provider_id = "fake"
    label = "Fake CLI"
    binary = "fake"
    capabilities: frozenset[str] = frozenset({"auto_review"})

    def __init__(self, script: Script) -> None:
        """Bind the factory to the script every session plays.

        Args:
            script: The turn's events.
        """
        self.script = script
        self.sessions: list[_FakeProvider] = []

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
        return [ProviderModel(id="m1", label="Model One", efforts=("low", "high"))]

    def create(self) -> _FakeProvider:
        """Start a session.

        Returns:
            The session.
        """
        self.sessions.append(_FakeProvider(self.script))
        return self.sessions[-1]


def _install(monkeypatch: pytest.MonkeyPatch, script: Script) -> _FakeFactory:
    """Register a fake provider as the only host CLI provider.

    Args:
        monkeypatch: Replaces the registry's providers.
        script: The turn's events.

    Returns:
        The factory.
    """
    factory = _FakeFactory(script)
    monkeypatch.setattr(registry, "PROVIDERS", {factory.provider_id: factory})
    return factory


def _events(*events: ProviderEvent) -> Script:
    """Build a script that yields fixed events.

    Args:
        *events: The events.

    Returns:
        The script.
    """

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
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


def _program(*tools: dspy.Tool, owed: Callable[[bool], str | None] | None = None) -> Any:
    """Build a program double with the given tools and a ``submit`` tool.

    Args:
        *tools: The program's tools.
        owed: Returns the work that the turn must still do.

    Returns:
        An object with the ``tools`` mapping and the ``owed`` check, which is all the runner reads.
    """
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
    return SimpleNamespace(tools={tool.name: tool for tool in (*tools, submit)}, owed=owed)


def _tool(name: str) -> dspy.Tool:
    """Build a tool that returns its name.

    Args:
        name: The tool name.

    Returns:
        The tool.
    """
    return dspy.Tool(func=lambda: name, name=name, desc="d", args={}, arg_types={}, arg_desc={})


async def _never(_pending: dict[str, Any]) -> tuple[bool, str]:
    """Fail like a user question that must not happen.

    Args:
        _pending: Unused.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("the turn must not ask the user")


async def _turn(
    react: Any,
    tmp_path: Path,
    events: list[dict[str, Any]],
    *,
    approve: cli_turn.Approve = _never,
    cwd: Path | None = None,
    history: list[dict] | None = None,
    mode: ChatMode = ChatMode.SUPERVISED,
    message: str = "hi",
) -> str:
    """Run one turn on the fake provider.

    Args:
        react: The program double.
        tmp_path: Holds the chat's session file.
        events: Receives the emitted events.
        approve: Answers native approvals.
        cwd: The turn's folder; ``tmp_path`` by default.
        history: The earlier turns.
        mode: The chat mode.
        message: The user's message.

    Returns:
        The reply.
    """
    return await cli_turn.run_host_cli_turn(
        react,
        model="fake/m1",
        cwd=cwd or tmp_path,
        mode=mode,
        system_prompt="Be brief.",
        history=history or [],
        fields={"wizard_state": "{}", "user_message": message},
        state_file=tmp_path / "cli-session.json",
        emit=events.append,
        approve=approve,
    )


async def test_a_slash_command_reaches_the_cli_as_typed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A slash command goes to the CLI alone, and the next message brings the history that the session lacks.

    The chat stores no turn count after a command, as the command may start no CLI turn.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
    history = [{"role": "user", "content": "earlier"}]
    turns: list[list[dict[str, Any]]] = []
    for message in ("/goal ship it", "/compact", "go on", "/compact", "more"):
        turns.append([])
        await _turn(_program(), tmp_path, turns[-1], history=history, message=message)
    prompts = [session.prompts[0] for session in factory.sessions]
    assert prompts[:2] == ["/goal ship it", "/compact"]
    assert "earlier" in prompts[2]
    assert "<user_message>\ngo on\n</user_message>" in prompts[2]
    # The session holds the history now.
    assert prompts[3] == "/compact"
    assert "earlier" not in prompts[4]
    names = [[event["event"] for event in events] for events in turns]
    # Only the first command opened a session that lacks the chat, so only it tells the user.
    assert [turn.count("provider_notice") for turn in names] == [1, 0, 0, 0, 0]
    assert not any("cli_session" in turn for turn in (names[0], names[1], names[3]))


async def test_a_cli_context_split_reaches_the_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The turn's ``context_usage`` holds the CLI's parts and count method; a total alone adds neither (SKY-1456).

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    rows = (("system_prompt", 100), ("connector_tools", 90), ("memory_files", 600))
    parts = {
        "connector_tools": [ContextItem("search", 90, "docs")],
        "memory_files": [ContextItem(f"notes/{index}.md", 10) for index in range(60)],
    }
    split = UsageUpdated(790, rows=rows, row_items=row_items(rows, parts), count_method="cli")
    sent = []
    for usage in (split, UsageUpdated(790)):
        _install(monkeypatch, _events(usage, TurnCompleted(resume_id="s", stop_reason="end_turn")))
        events: list[dict[str, Any]] = []
        await _turn(_program(), tmp_path, events)
        sent.append([event["data"] for event in events if event["event"] == "context_usage"][-1])
    system, connector, memory = sent[0]["rows"]
    assert system == {"id": "system_prompt", "tokens": 100}
    assert connector == {
        "id": "connector_tools",
        "tokens": 90,
        "items": [{"name": "search", "tokens": 90, "source": "docs"}],
    }
    # At most 50 items: the last one has no name and holds the other 11 files.
    assert len(memory["items"]) == 50
    assert memory["items"][0] == {"name": "notes/0.md", "tokens": 10}
    assert memory["items"][-1] == {"name": "", "tokens": 110}
    assert sent[0]["count_method"] == "cli"
    assert sent[1]["rows"] == []
    assert "count_method" not in sent[1]


@pytest.mark.parametrize("message", ["/tmp/notes is the folder", "/tmp/a.txt"])
async def test_a_path_brings_the_history_to_a_new_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str
) -> None:
    """A message that starts with a path is no command, so a new session gets the history with it.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        message: The message.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
    await _turn(_program(), tmp_path, [], history=[{"role": "user", "content": "earlier"}], message=message)
    assert "earlier" in factory.sessions[0].prompts[0]


async def test_a_command_after_a_lost_session_runs_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A command whose session is gone runs alone in a new session, and the history follows.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Lose session "s", and answer in a new one.

        Args:
            config: The session config.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        if config.resume_id == "s":
            yield TurnCompleted(resume_id=None, stop_reason="error", error="gone", resume_failed=True)
        else:
            yield TurnCompleted(resume_id=config.resume_id or "new", stop_reason="end_turn")

    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
    await _turn(_program(), tmp_path, [], message="first")
    factory.script = script
    history = [{"role": "user", "content": "first"}]
    events: list[dict[str, Any]] = []
    await _turn(_program(), tmp_path, events, history=history, message="/review now")
    await _turn(_program(), tmp_path, [], history=history, message="go on")
    prompts = [prompt for session in factory.sessions[1:] for prompt in session.prompts]
    assert prompts[:2] == ["/review now", "/review now"]
    assert "<conversation>\nuser: first" in prompts[2]
    notices = [event["data"]["message"] for event in events if event["event"] == "provider_notice"]
    assert notices == [COMMAND_WITHOUT_HISTORY.message]


async def test_the_chat_says_that_a_lost_session_restarted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A message that gets a new session with the history as text has one notice. The next message has none.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Lose session "s", and answer in a new one.

        Args:
            config: The session config.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        if config.resume_id == "s":
            yield TurnCompleted(resume_id=None, stop_reason="error", error="gone", resume_failed=True)
        else:
            yield TurnCompleted(resume_id=config.resume_id or "new", stop_reason="end_turn")

    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
    history = [{"role": "user", "content": "first"}]
    turns: list[list[dict[str, Any]]] = [[], [], []]
    await _turn(_program(), tmp_path, turns[0], message="first")
    factory.script = script
    await _turn(_program(), tmp_path, turns[1], history=history, message="go on")
    await _turn(_program(), tmp_path, turns[2], history=history, message="more")
    kinds = [[e["data"]["kind"] for e in events if e["event"] == "provider_notice"] for events in turns]
    assert kinds == [[], ["session_restarted"], []]
    assert "<conversation>\nuser: first" in factory.sessions[2].prompts[0]


async def test_an_unknown_command_ends_with_a_clear_error_and_keeps_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A command that the CLI does not have fails by name, and the next message resumes the same session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
    await _turn(_program(), tmp_path, [], message="first")
    factory.script = _events(TurnCompleted(resume_id="s", stop_reason="error", unknown_command="gone"))
    with pytest.raises(ServiceError) as raised:
        await _turn(_program(), tmp_path, [], message="/gone x")
    assert raised.value.code == "agent.cli.unknown_command"
    assert raised.value.params == {"command": "\u2066/gone\u2069", "cli": "Fake CLI"}
    factory.script = _events(TurnCompleted(resume_id="s", stop_reason="end_turn"))
    await _turn(_program(), tmp_path, [], message="go on")
    assert factory.sessions[-1].configs[0].resume_id == "s"


async def test_the_history_holds_no_command_for_a_cli_that_runs_one_anywhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A CLI that runs a command inside a message gets the earlier commands with marks.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    history = [
        {"role": "user", "content": "/goal old one"},
        {"role": "assistant", "content": "Try /plan next."},
    ]
    for anywhere in (True, False):
        factory = _install(monkeypatch, _events(TurnCompleted(resume_id="s", stop_reason="end_turn")))
        monkeypatch.setattr(factory, "commands_anywhere", anywhere, raising=False)
        await _turn(_program(), tmp_path / str(anywhere), [], history=history, message="go on")
        prompt = factory.sessions[0].prompts[0]
        assert ("/goal" in prompt) is not anywhere
        assert ("\\u002fgoal old one" in prompt) is anywhere
        if anywhere:
            assert "/plan" not in prompt


async def test_a_turn_maps_the_provider_events_to_chat_events(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Text, reasoning and native tools stream as chat events; Skynet's own tools do not.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(
        monkeypatch,
        _events(
            ReasoningDelta("hm"),
            TextDelta("Let me look."),
            ToolStarted("c1", "Bash", "ls -la", {"command": "ls -la"}),
            ToolFinished("c1", "a.txt", False),
            ToolStarted(
                "c2", "mcp__skynet__list_jobs", "skynet: list_jobs", {}, mcp_server="skynet", mcp_tool="list_jobs"
            ),
            ToolFinished("c2", "[]", False),
            ToolStarted("c3", "Read", "x.py", {"path": "x.py"}),
            ToolFinished("c3", "missing", True),
            TextDelta("Done."),
            TurnCompleted(resume_id="s-1", stop_reason="end_turn"),
            TextDelta("after the end"),
        ),
    )
    events: list[dict[str, Any]] = []
    reply = await _turn(_program(_tool("list_jobs")), tmp_path, events, mode=ChatMode.AUTO)
    assert reply == "Done."
    assert [e for e in events if e["event"] != "cli_session"] == [
        {"event": "tool_names", "data": {"names": ["list_jobs"]}},
        {"event": "reasoning_patch", "data": {"chunk": "hm"}},
        {"event": "message_patch", "data": {"chunk": "Let me look."}},
        {"event": "message_reset", "data": {}},
        {"event": "message_patch", "data": {"chunk": "Let me look.", "phase": "commentary"}},
        {
            "event": "tool_start",
            "data": {
                "id": "c1",
                "tool": "Bash",
                "arguments": {"command": "ls -la"},
                "reason": "ls -la",
                "native": True,
                "kind": "other",
            },
        },
        {"event": "tool_end", "data": {"id": "c1", "tool": "Bash", "status": "ok", "result": "a.txt"}},
        {
            "event": "tool_start",
            "data": {
                "id": "c3",
                "tool": "Read",
                "arguments": {"path": "x.py"},
                "reason": "x.py",
                "native": True,
                "kind": "other",
            },
        },
        {"event": "tool_end", "data": {"id": "c3", "tool": "Read", "status": "error", "result": "missing"}},
        {"event": "message_patch", "data": {"chunk": "Done."}},
    ]
    session = factory.sessions[0]
    config = session.configs[0]
    assert (config.model, config.cwd, config.mode, config.system_prompt, config.resume_id) == (
        "m1",
        tmp_path,
        ChatMode.AUTO,
        "Be brief.",
        None,
    )
    assert config.mcp is not None
    assert config.mcp.name == "skynet"
    assert config.mcp.url.startswith("http://127.0.0.1:")
    assert session.closed
    stored = json.loads((tmp_path / "cli-session.json").read_text())
    assert stored == {
        "provider": "fake",
        "account": "default",
        "cwd": str(tmp_path),
        "resume_id": "s-1",
        "session": stored["session"],
        "turns": 1,
    }
    assert {"event": "cli_session", "data": {"session": stored["session"], "turns": 1}} in events


async def test_the_next_turn_resumes_the_session_in_the_same_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stored session id resumes without the history; another folder starts a new session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    factory = _install(monkeypatch, _events(TextDelta("ok"), TurnCompleted(resume_id="s-1", stop_reason="end_turn")))
    history = [{"role": "user", "content": "earlier"}]
    await _turn(_program(), tmp_path, [], history=history)
    await _turn(_program(), tmp_path, [], history=history)
    other = tmp_path / "other"
    await _turn(_program(), tmp_path, [], history=history, cwd=other)
    first, second, third = factory.sessions
    assert (first.configs[0].resume_id, second.configs[0].resume_id, third.configs[0].resume_id) == (None, "s-1", None)
    assert "earlier" in first.prompts[0]
    assert "earlier" not in second.prompts[0]
    assert "earlier" in third.prompts[0]


async def test_a_failed_turn_raises_and_forgets_the_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A turn that ends with an error raises, and the next turn starts a new session.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    (tmp_path / "cli-session.json").write_text(json.dumps({"provider": "fake", "cwd": str(tmp_path), "resume_id": "s"}))
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id=None, stop_reason="error", error="not signed in")))
    with pytest.raises(ServiceError, match="Fake CLI could not answer: not signed in"):
        await _turn(_program(), tmp_path, [])
    assert not (tmp_path / "cli-session.json").exists()
    assert factory.sessions[0].closed


async def test_a_turn_with_no_end_event_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A provider that stops with no ``TurnCompleted`` is a failed turn.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    _install(monkeypatch, _events(TextDelta("partial")))
    with pytest.raises(ServiceError, match="ended with no answer"):
        await _turn(_program(), tmp_path, [])


async def test_a_model_with_no_provider_raises(tmp_path: Path) -> None:
    """A pick that no registered provider runs raises before any CLI starts.

    Args:
        tmp_path: The chat's folder.
    """
    with pytest.raises(ServiceError, match="No CLI"):
        await cli_turn.run_host_cli_turn(
            _program(),
            model="nobody/m",
            cwd=tmp_path,
            mode=ChatMode.SUPERVISED,
            system_prompt="",
            history=[],
            fields={},
            state_file=None,
            emit=lambda _event: None,
            approve=_never,
        )


async def test_a_session_allowance_covers_the_same_action_in_later_turns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An action allowed for the session is not asked again in the chat's next turn; another action is.

    Each turn starts a new CLI, so the chat keeps the allowance that T3's long-lived CLI keeps.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[str] = []

    async def script(config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask one approval for the same edit, and in the last turn one for another file.

        Args:
            config: Unused.
            provider: Receives the answers.

        Yields:
            The approval requests, then the end of the turn.
        """
        yield ApprovalRequested("r1", "file_change", "edit a.py", "", {"path": "a.py"})
        yield ApprovalRequested("r2", "file_change", f"edit {len(asked)}.py", "", {})
        while len(provider.answers) < 2:
            provider.answered.clear()
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Allow every action for the session.

        Args:
            pending: The approval card.

        Returns:
            The answer.
        """
        asked.append(pending["title"])
        return True, "conversation"

    factory = _install(monkeypatch, script)
    await asyncio.wait_for(_turn(_program(), tmp_path, [], approve=approve), 10)
    await asyncio.wait_for(_turn(_program(), tmp_path, [], approve=approve), 10)
    assert asked == ["edit a.py", "edit 0.py", "edit 2.py"]
    assert factory.sessions[1].answers["r1"] == ApprovalDecision.ACCEPT_FOR_SESSION


async def test_a_session_allowance_holds_only_in_its_folder_and_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An allowance does not carry to another folder or another chat mode (T3 keys it by thread and mode).

    The chat says so when the CLI asks again.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[str] = []

    async def script(config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask for the same command each turn.

        Args:
            config: Unused.
            provider: Receives the answer.

        Yields:
            The approval request, then the end of the turn.
        """
        yield ApprovalRequested("r1", "command", "", "rm -rf build", {"command": "rm -rf build"})
        while not provider.answers:
            provider.answered.clear()
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Allow the command for the session.

        Args:
            pending: The approval card.

        Returns:
            The answer.
        """
        asked.append(pending["detail"])
        return True, "conversation"

    _install(monkeypatch, script)
    other = tmp_path / "repo"
    other.mkdir()
    told: list[int] = []
    turns: list[dict[str, Any]] = [{}, {"cwd": other}, {"mode": ChatMode.AUTO}, {}]
    for turn in turns:
        events: list[dict[str, Any]] = []
        await asyncio.wait_for(_turn(_program(), tmp_path, events, approve=approve, **turn), 10)
        told.append(sum(event["data"].get("kind") == "approval_ended" for event in events))
    assert asked == ["rm -rf build"] * 3
    assert told == [0, 1, 1, 0]


@pytest.mark.parametrize("reviews", [True, False])
async def test_auto_without_an_own_review_runs_as_supervised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reviews: bool
) -> None:
    """An old chat stored with Auto asks the user when its CLI has no review of its own.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        reviews: Whether the CLI has its own review.
    """
    modes: list[ChatMode] = []

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Record the mode that the CLI starts in.

        Args:
            config: The session's settings.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        modes.append(config.mode)
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    factory = _install(monkeypatch, script)
    monkeypatch.setattr(factory, "capabilities", frozenset({"auto_review"} if reviews else ()))
    await asyncio.wait_for(_turn(_program(), tmp_path, [], mode=ChatMode.AUTO), 10)
    assert modes == [ChatMode.AUTO if reviews else ChatMode.SUPERVISED]


def test_each_cli_keeps_auto_only_with_its_own_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Auto stays for the CLIs that review calls themselves, and is Supervised for all others.

    Args:
        monkeypatch: Points Claude at an empty config folder.
        tmp_path: The empty folder.
    """
    monkeypatch.setattr(claude, "claude_env", lambda: {"CLAUDE_CONFIG_DIR": str(tmp_path)})
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", tmp_path)
    own = {"antigravity", "claude-code", "codex-cli", "fx", "muse"}
    assert own | {"copilot", "kiro", "opencode", "pi"} <= set(registry.PROVIDERS)
    for provider in registry.PROVIDERS:
        expected = ChatMode.AUTO if provider in own else ChatMode.SUPERVISED
        assert cli_turn.cli_chat_mode(f"{provider}/m", ChatMode.AUTO, {}) is expected, provider
        assert cli_turn.cli_chat_mode(f"{provider}/m", ChatMode.FULL_ACCESS, {}) is ChatMode.FULL_ACCESS


async def test_a_session_allowance_asks_again_when_the_cli_offers_no_session_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stored allowance does not answer a request whose options leave out the session answer.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[str] = []
    narrow = (ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE)

    async def script(config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask for the same edit; the second turn offers no session answer.

        Args:
            config: Unused.
            provider: Receives the answer.

        Yields:
            The approval request, then the end of the turn.
        """
        options = narrow if asked else ()
        yield ApprovalRequested("r1", "file_change", "edit a.py", "", {"path": "a.py"}, options=options)
        while not provider.answers:
            provider.answered.clear()
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Allow the action for the session.

        Args:
            pending: The approval card.

        Returns:
            The answer.
        """
        asked.append(pending["title"])
        return True, "conversation" if len(asked) == 1 else "once"

    factory = _install(monkeypatch, script)
    await asyncio.wait_for(_turn(_program(), tmp_path, [], approve=approve), 10)
    await asyncio.wait_for(_turn(_program(), tmp_path, [], approve=approve), 10)
    assert asked == ["edit a.py", "edit a.py"]
    assert factory.sessions[1].answers["r1"] == ApprovalDecision.ACCEPT


async def test_native_approvals_wait_together_and_map_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Several native approvals wait at once, and each answer maps to its decision.

    A Skynet MCP tool approval is accepted with no question, because Skynet's own
    wrapper gates that call.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[dict[str, Any]] = []
    gate = asyncio.Event()

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask four approvals, then wait for all the answers.

        Args:
            _config: Unused.
            provider: Receives the answers.

        Yields:
            The approval requests, then the end of the turn.
        """
        yield ApprovalRequested("r1", "command", "rm -rf build", "in the chat folder", {"command": "rm -rf build"})
        yield ApprovalRequested(
            "r2", "file_change", "edit a.py", "", {"path": "a.py"}, options=(ApprovalDecision.ACCEPT_FOR_SESSION,)
        )
        yield ApprovalRequested("r3", "file_read", "read .env", "", {})
        yield ApprovalRequested(
            "r4", "mcp_tool", "skynet: list_jobs", "", {}, mcp_server="skynet", mcp_tool="list_jobs"
        )
        while len(provider.answers) < 4:
            provider.answered.clear()
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Hold every question until all three wait, then answer by title.

        Args:
            pending: The approval card.

        Returns:
            The answer.
        """
        asked.append(pending)
        if len(asked) == 3:
            gate.set()
        await gate.wait()
        return {"rm -rf build": (True, "once"), "edit a.py": (True, "conversation")}.get(
            pending["title"], (False, "once")
        )

    factory = _install(monkeypatch, script)
    await asyncio.wait_for(_turn(_program(_tool("list_jobs")), tmp_path, [], approve=approve), 10)
    assert factory.sessions[0].answers == {
        "r1": ApprovalDecision.ACCEPT,
        "r2": ApprovalDecision.ACCEPT_FOR_SESSION,
        "r3": ApprovalDecision.DECLINE,
        "r4": ApprovalDecision.ACCEPT,
    }
    assert len({pending["id"] for pending in asked}) == len(asked)
    assert asked[0] == {
        "id": asked[0]["id"],
        "tool": "command",
        "kind": "command",
        "title": "rm -rf build",
        "detail": "in the chat folder",
        "arguments": {"command": "rm -rf build"},
        "reason": "",
        "session_scope": True,
        "options": ["accept", "accept_for_session", "decline", "cancel"],
        "session_warning": "",
    }
    assert asked[1]["options"] == ["accept_for_session"]
    assert len(asked) == 3


@pytest.mark.parametrize(
    "request_",
    [
        ApprovalRequested("r", "mcp_tool", "other: list_jobs", "", {}, mcp_server="other", mcp_tool="list_jobs"),
        ApprovalRequested("r", "mcp_tool", "list_jobs", "", {}),
        ApprovalRequested(
            "r", "mcp_tool", "other: x", "", {"tool_name": "mcp__skynet__list_jobs"}, mcp_server="other", mcp_tool="x"
        ),
        ApprovalRequested("r", "mcp_tool", "mcp__skynet__list_jobs", "", {"name": "list_jobs"}),
    ],
    ids=["foreign-server", "bare-name", "spoofed-argument", "name-without-server"],
)
async def test_an_mcp_approval_that_is_not_surely_skynets_asks_the_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request_: ApprovalRequested
) -> None:
    """Only the server and tool that the CLI protocol names skip the card; names and arguments never do.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        request_: An MCP approval whose server is not surely Skynet's.
    """
    asked: list[dict[str, Any]] = []

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Record the card and decline it.

        Args:
            pending: The approval card.

        Returns:
            A decline.
        """
        asked.append(pending)
        return False, "once"

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask the approval and wait for its answer, then run a tool with a bare name.

        Args:
            _config: Unused.
            provider: Receives the answer.

        Yields:
            The approval, the tool row and the end of the turn.
        """
        yield request_
        while not provider.answers:
            provider.answered.clear()
            await provider.answered.wait()
        yield ToolStarted("c", "list_jobs", "list_jobs", {})
        yield TurnCompleted(resume_id="s")

    factory = _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    await asyncio.wait_for(_turn(_program(_tool("list_jobs")), tmp_path, events, approve=approve), 10)
    assert len(asked) == 1
    assert factory.sessions[0].answers == {"r": ApprovalDecision.DECLINE}
    # A tool row with no Skynet server is a native row, not hidden as Skynet's own call.
    assert [e["data"]["id"] for e in events if e["event"] == "tool_start"] == ["c"]


@pytest.mark.parametrize(("session_scope", "cards"), [(True, 1), (False, 2)])
async def test_an_answer_for_the_chat_covers_only_a_request_that_allows_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session_scope: bool, cards: int
) -> None:
    """An OpenCode command's file can change between two runs, so its card comes each time.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        session_scope: Whether the request takes an answer for the session.
        cards: How many cards the user sees for two equal requests.
    """
    asked: list[dict[str, Any]] = []

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Allow the action for the chat.

        Args:
            pending: The approval card.

        Returns:
            An approval for the chat.
        """
        asked.append(pending)
        return True, "conversation"

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask for the same command twice.

        Args:
            _config: Unused.
            provider: Receives the answers.

        Yields:
            The approvals and the end of the turn.
        """
        for request_id in ("r1", "r2"):
            yield ApprovalRequested(
                request_id, "command", "bash", "/deploy", {"template": request_id}, session_scope=session_scope
            )
            while request_id not in provider.answers:
                provider.answered.clear()
                await provider.answered.wait()
        yield TurnCompleted(resume_id="s")

    _install(monkeypatch, script)
    await asyncio.wait_for(_turn(_program(_tool("list_jobs")), tmp_path, [], approve=approve), 10)
    assert len(asked) == cards


async def test_an_answer_for_the_chat_in_auto_mode_does_not_cover_a_plan_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A plan turn asks as Supervised does, also for what the user allowed in the chat's own mode.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    asked: list[dict[str, Any]] = []

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Allow the action for the chat.

        Args:
            pending: The approval card.

        Returns:
            An approval for the chat.
        """
        asked.append(pending)
        return True, "conversation"

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask for one command.

        Args:
            _config: Unused.
            provider: Receives the answer.

        Yields:
            The approval and the end of the turn.
        """
        yield ApprovalRequested("r1", "command", "bash", "ls", {"command": "ls"})
        while "r1" not in provider.answers:
            provider.answered.clear()
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s")

    factory = _install(monkeypatch, script)
    monkeypatch.setattr(factory, "capabilities", frozenset({"auto_review", "plan_mode"}))
    cards = []
    for interaction_mode in ("default", "default", "plan"):
        await asyncio.wait_for(
            cli_turn.run_host_cli_turn(
                _program(_tool("list_jobs")),
                model="fake/m1",
                cwd=tmp_path,
                mode=ChatMode.AUTO,
                system_prompt="",
                history=[],
                fields={"wizard_state": "{}", "user_message": "hi"},
                state_file=tmp_path / "cli-session.json",
                emit=lambda _event: None,
                approve=approve,
                turn_settings=cli_turn.CliTurnSettings(interaction_mode=interaction_mode),
            ),
            10,
        )
        cards.append(len(asked))
    assert cards == [1, 1, 2]


@pytest.mark.parametrize("token", ["setup-token", None], ids=["skynet_sign_in", "mac_sign_in"])
async def test_a_claude_turn_uses_the_claude_account_signed_in_to_skynet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, token: str | None
) -> None:
    """The Claude CLI runs on Skynet's Claude Code token when there is one, like the plan-use read.

    Args:
        monkeypatch: Installs the fake provider and the login token.
        tmp_path: The chat's folder.
        token: The stored login token.
    """
    factory = _install(monkeypatch, _events(TurnCompleted(resume_id=None, stop_reason="end_turn")))
    monkeypatch.setattr(factory, "binary", "claude")
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: token)
    await _turn(_program(), tmp_path, [])
    assert factory.sessions[0].configs[0].env.get("CLAUDE_CODE_OAUTH_TOKEN") == token


async def test_a_skynet_tool_call_over_mcp_waits_for_approval(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A gated Skynet tool asks the user, runs after the approval, and its result goes back to the CLI.

    The turn's MCP server refuses a wrong token and does not list ``submit``.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    calls: list[dict[str, Any]] = []
    seen: dict[str, Any] = {}

    async def delete_job_optimizations(**kwargs: Any) -> str:
        """Record the call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            ``"deleted"``.
        """
        calls.append(kwargs)
        return "deleted"

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Call the tool over the turn's MCP server like a CLI would.

        Args:
            config: Holds the MCP endpoint.
            _provider: Unused.

        Yields:
            The tool call's events and the end of the turn.
        """
        assert config.mcp is not None
        yield ToolStarted(
            "c1",
            "mcp__skynet__delete_job_optimizations",
            "skynet: delete",
            {},
            mcp_server="skynet",
            mcp_tool="delete_job_optimizations",
        )
        async with httpx.AsyncClient() as anonymous:
            seen["refused"] = (
                await anonymous.post(config.mcp.url, json={}, headers={"Authorization": "Bearer x"})
            ).status_code
        headers = {"Authorization": f"Bearer {config.mcp.token}"}
        async with (
            httpx.AsyncClient(headers=headers, timeout=60) as client,
            streamable_http_client(config.mcp.url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            seen["names"] = [tool.name for tool in (await session.list_tools()).tools]
            result = await session.call_tool("delete_job_optimizations", {})
            content = result.content[0]
            assert isinstance(content, types.TextContent)
            seen["text"], seen["error"] = content.text, result.isError
        yield ToolFinished("c1", seen["text"], False)
        yield TextDelta("Deleted.")
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    approvals = ApprovalRegistry()
    tool = _wrap_tool_with_approval(
        dspy.Tool(func=delete_job_optimizations, name="delete_job_optimizations", desc="d", args={}, arg_types={}),
        trust_mode="supervised",
        registry=approvals,
        emit=events.append,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=_TurnAuthoringFlag(),
        approval_owner="alice",
    )
    turn = asyncio.create_task(_turn(_program(tool), tmp_path, events))
    for _ in range(1000):
        pending = [e["data"] for e in events if e["event"] == "pending_approval"]
        if pending:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("no pending_approval event")
    assert calls == []
    approvals.resolve(approval_key(pending[0]["id"], "alice"), True)
    assert await asyncio.wait_for(turn, 60) == "Deleted."
    assert calls == [{}]
    assert seen == {"refused": 401, "names": ["delete_job_optimizations"], "text": "deleted", "error": False}
    assert not [e for e in events if e["event"] in ("tool_start", "tool_end") and e["data"]["id"] == "c1"]


async def test_a_subagent_over_its_mcp_path_gets_no_parent_only_tool_and_nests_its_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Mac app Pi subagent gets the remote subagent's tools and instructions, and its tool rows name it.

    The subagent's Pi calls the turn's server under its own path. The parent keeps every tool.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    seen: dict[str, Any] = {}

    async def call(url: str, token: str, name: str) -> tuple[list[str], str, bool | None]:
        """List the tools and call one, as a CLI does.

        Args:
            url: The MCP endpoint.
            token: The bearer token.
            name: The tool to call.

        Returns:
            The listed names, the result text and the error flag.
        """
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx.AsyncClient(headers=headers, timeout=60) as client,
            streamable_http_client(url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            names = [tool.name for tool in (await session.list_tools()).tools]
            result = await session.call_tool(name, {})
            content = result.content[0]
            assert isinstance(content, types.TextContent)
            return names, content.text, result.isError

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Call the tools from the parent's and the subagent's endpoints.

        Args:
            config: Holds the MCP endpoint.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        assert config.mcp is not None
        seen["prompts"] = (config.system_prompt, config.subagent_prompt)
        child = subagent_mcp_url(config.mcp.url, "call|sub/1")
        seen["parent"] = await call(config.mcp.url, config.mcp.token, "list_jobs")
        seen["child_refused"] = await call(child, config.mcp.token, "use_folder")
        seen["child"] = await call(child, config.mcp.token, "list_jobs")
        yield TextDelta("Done.")
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    def async_tool(name: str) -> dspy.Tool:
        """Build an async tool that returns its name, as the approval wrapper expects.

        Args:
            name: The tool name.

        Returns:
            The tool.
        """

        async def run() -> str:
            """Return the tool name.

            Returns:
                The name.
            """
            return name

        return dspy.Tool(func=run, name=name, desc="d", args={}, arg_types={}, arg_desc={})

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    emit = tag_parent(events.append)
    wrapped = [
        _wrap_tool_with_approval(
            async_tool(name),
            trust_mode="full_access",
            registry=ApprovalRegistry(),
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            authoring_flag=_TurnAuthoringFlag(),
            approval_owner="alice",
        )
        for name in ("use_folder", "list_jobs")
    ]
    reply = await cli_turn.run_host_cli_turn(
        _program(*wrapped),
        model="fake/m1",
        cwd=tmp_path,
        mode=ChatMode.FULL_ACCESS,
        system_prompt="Be brief.",
        history=[],
        fields={"user_message": "hi"},
        state_file=tmp_path / "cli-session.json",
        emit=emit,
        approve=_never,
        subagent_excluded=SUBAGENT_EXCLUDED_TOOLS,
        subagent_prompt="Do the task. Report back.",
    )
    assert reply == "Done."
    assert seen["prompts"] == ("Be brief.", "Do the task. Report back.")
    assert seen["parent"] == (["use_folder", "list_jobs"], "list_jobs", False)
    names, text, error = seen["child_refused"]
    assert names == ["list_jobs"]
    assert error is True
    assert text == "Unknown tool: use_folder. You can call: list_jobs."
    assert seen["child"] == (["list_jobs"], "list_jobs", False)
    starts = [(e["data"]["tool"], e["data"].get("parent_id")) for e in events if e["event"] == "tool_start"]
    assert starts == [("list_jobs", None), ("list_jobs", "call|sub/1")]


async def test_a_native_approval_card_resolves_through_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat's native approval emits a card, waits for the confirm route, and reports the scope.

    Args:
        monkeypatch: Replaces the stored approval choice.
    """
    monkeypatch.setattr(
        generalist, "take_approval_choice", lambda _owner, _call_id: ApprovalChoice(scope="conversation")
    )
    approvals = ApprovalRegistry()
    events: list[dict[str, Any]] = []
    carded = asyncio.Event()

    def emit(event: dict[str, Any]) -> None:
        """Record an event and wake the test.

        Args:
            event: The event.
        """
        events.append(event)
        carded.set()

    pending = {"id": "card1", "tool": "command", "kind": "command", "title": "ls", "detail": "", "arguments": {}}
    ask = asyncio.create_task(generalist._ask_native_approval(approvals, emit, "alice", pending))
    await asyncio.wait_for(carded.wait(), 5)
    card = events[0]
    assert card["event"] == "pending_approval"
    assert card["data"] == {**pending, "chat_rule": True, "native": True}
    approvals.resolve(approval_key("card1", "alice"), True)
    assert await asyncio.wait_for(ask, 5) == (True, "conversation")
    assert events[1] == {
        "event": "approval_resolved",
        "data": {"id": "card1", "tool": "command", "approved": True, "scope": "conversation"},
    }


async def test_a_native_approval_cancel_reaches_the_cli_as_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """A decline with T3's ``cancel`` scope maps to the provider's ``cancel`` decision.

    Args:
        monkeypatch: Replaces the stored approval choice.
    """
    monkeypatch.setattr(generalist, "take_approval_choice", lambda _owner, _call_id: ApprovalChoice(scope="cancel"))
    approvals = ApprovalRegistry()
    events: list[dict[str, Any]] = []
    pending = {"id": "card2", "tool": "command", "kind": "command", "title": "rm", "detail": "", "arguments": {}}
    ask = asyncio.create_task(generalist._ask_native_approval(approvals, events.append, "alice", pending))
    for _ in range(500):
        if events:
            break
        await asyncio.sleep(0.01)
    approvals.resolve(approval_key("card2", "alice"), False)
    answer = await asyncio.wait_for(ask, 5)
    assert answer == (False, "cancel")
    assert events[1]["data"]["scope"] == "cancel"
    assert cli_turn._decision(*answer) is ApprovalDecision.CANCEL
    assert cli_turn._decision(False, "once") is ApprovalDecision.DECLINE
    assert cli_turn._decision(True, "always") is ApprovalDecision.ACCEPT_ALWAYS


@pytest.mark.parametrize("offered", [True, False])
async def test_an_always_answer_needs_the_clis_own_offer(
    offered: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The permission outlives the chat only when the CLI offered that answer.

    Args:
        offered: Whether the CLI's request names the answer.
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    options = (ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_ALWAYS) if offered else ()

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Ask once and wait for the answer.

        Args:
            _config: Unused.
            provider: Receives the answer.

        Yields:
            The request, then the end of the turn.
        """
        yield ApprovalRequested("r1", "mcp_tool", "Allow docs", "", {}, options=options)
        while not provider.answers:
            await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    async def approve(pending: dict[str, Any]) -> tuple[bool, str]:
        """Pick the lasting answer.

        Args:
            pending: The approval card.

        Returns:
            The answer.
        """
        assert ("accept_always" in pending["options"]) is offered
        return True, "always"

    factory = _install(monkeypatch, script)
    await asyncio.wait_for(_turn(_program(), tmp_path, [], approve=approve), 10)
    expected = ApprovalDecision.ACCEPT_ALWAYS if offered else ApprovalDecision.ACCEPT
    assert factory.sessions[0].answers == {"r1": expected}


def test_the_turn_prompt_carries_the_history_and_fields() -> None:
    """The prompt holds the earlier turns, then each field, the user message last."""
    prompt = cli_turn.turn_prompt(
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
        {"reply_language": "English", "user_message": "c"},
    )
    assert prompt == (
        "<conversation>\nuser: a\n\nassistant: \u2063b\u2064\n</conversation>\n\n"
        "<reply_language>\n\u2063English\u2064\n</reply_language>\n\n<user_message>\nc\n</user_message>"
    )
    # A command's result goes before the reply that came after it, with the marks of a model's text.
    ran = [{"role": "assistant", "content": "b", "commands": ["Command: ls\nExit code: 0\na"]}]
    clean, _written = cli_turn.read_marks(cli_turn.turn_prompt(ran, {"m": "c"}))
    assert "assistant: Command: ls\nExit code: 0\na\n\nb\n" in clean
    # A stopped reply that holds only other tool calls adds nothing to a CLI's prompt.
    stopped = [{"role": "user", "content": "a"}, {"role": "assistant", "content": ""}]
    assert "assistant:" not in cli_turn.turn_prompt(stopped, {"user_message": "c"})
    assert cli_turn.turn_prompt([], {"user_message": "c"}) == "<user_message>\nc\n</user_message>"


async def test_a_host_cli_turn_builds_no_lm_and_meters_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn builds no Skynet model, so its usage sink stays empty.

    Args:
        monkeypatch: Replaces the model builder and the turn driver.
    """

    def no_lm(config: Any) -> Any:
        """Fail like a model build that must not happen.

        Args:
            config: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("a host CLI turn must not build a Skynet LM")

    driven: list[dict[str, Any]] = []

    async def drive(**kwargs: Any) -> str:
        """Record the driver's arguments.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The reply.
        """
        driven.append({"lm": kwargs["lm"], "cli_model": kwargs["cli_model"], "trust_mode": kwargs["trust_mode"]})
        return "ok"

    monkeypatch.setattr(generalist, "build_turn_lm", no_lm)
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    _install(monkeypatch, _events())
    sink: list[Any] = []
    events = [
        event
        async for event in generalist.run_generalist_agent(
            wizard_state={},
            chat_history=[],
            user_message="hi",
            model_config=ModelConfig(name="fake/m1"),
            usage_sink=sink,
            trust_mode="yolo",
            command_variables=True,
        )
    ]
    assert sink == []
    assert driven == [{"lm": None, "cli_model": "fake/m1", "trust_mode": "full_access"}]
    assert events[-1]["event"] == "done"


async def test_the_registry_lists_installed_providers_with_their_label(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model menu lists each installed provider's models under ``<provider_id>/``.

    Args:
        monkeypatch: Installs the fake provider.
    """
    _install(monkeypatch, _events())
    assert await registry.host_cli_models() == [
        {
            "value": "fake/m1",
            "label": "Model One",
            "provider": "fake",
            "provider_label": "Fake CLI",
            "reasoning_efforts": ["low", "high"],
            "capabilities": ["auto_review"],
            "modes": ["supervised", "auto_accept_edits", "auto", "full_access"],
            "options": [],
        }
    ]
    assert registry.is_host_cli_model("fake/m1")
    assert not registry.is_host_cli_model("fake/")
    assert not registry.is_host_cli_model("openrouter/openai/gpt-5")


@pytest.mark.parametrize(
    ("mode", "rename", "exec_command", "delete", "protected"),
    [
        ("supervised", True, True, True, True),
        ("auto_accept_edits", False, True, True, True),
        ("auto", False, False, True, True),
        ("full_access", False, False, False, True),
    ],
)
def test_one_chat_mode_gates_skynet_tools(
    mode: str, rename: bool, exec_command: bool, delete: bool, protected: bool
) -> None:
    """Each chat mode asks for the expected Skynet tools.

    Args:
        mode: The chat mode.
        rename: Whether a safe mutation asks.
        exec_command: Whether a Mac command asks.
        delete: Whether a destructive tool asks.
        protected: Whether an always-confirm tool asks.
    """
    asks = [
        generalist._needs_approval(tool, mode)
        for tool in ("rename_job_optimizations", "exec_command", "delete_job_optimizations", "change_protected_setting")
    ]
    assert asks == [rename, exec_command, delete, protected]


async def test_a_cli_question_with_no_answer_expires_like_an_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing answer must not hold the turn forever: the question ends, and its card learns that it expired.

    Args:
        monkeypatch: Shortens the approval timeout.
    """
    monkeypatch.setattr(generalist, "APPROVAL_TIMEOUT_SECONDS", 0.05)
    inputs = generalist.UserInputRegistry()
    events: list[dict[str, Any]] = []
    questions = [{"id": "q1", "question": "Which?", "header": "", "options": [], "multi_select": False}]
    answers = await asyncio.wait_for(generalist._ask_user_input(inputs, events.append, "alice", questions), 5)
    assert answers == {}
    request_id = events[0]["data"]["request_id"]
    # The card stays for a late answer, which then goes as the next message.
    assert events[1] == {"event": "user_input_resolved", "data": {"request_id": request_id, "expired": True}}
    assert inputs.resolve(request_id, "alice", {"q1": ["late"]}) == "unknown"


@pytest.mark.parametrize(
    "middle",
    [
        [TextDelta("Subagent report.", parent_call_id="t1"), TextDelta("Main answer.")],
        [
            TextDelta("Main answer."),
            ToolStarted(call_id="c1", name="Read", title="Read", input={}, parent_call_id="t1"),
            ToolFinished(call_id="c1", output="ok"),
        ],
    ],
    ids=["subagent-text", "subagent-tool-after-the-answer"],
)
async def test_a_subagent_neither_adds_to_nor_resets_the_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, middle: list[ProviderEvent]
) -> None:
    """A subagent's text and calls show inside its row, so the reply is only the main agent's text.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        middle: The events while the subagent runs.
    """
    _install(
        monkeypatch,
        _events(
            ToolStarted(call_id="t1", name="Task", title="Task", input={}, kind="subagent"),
            *middle,
            ToolFinished(call_id="t1", output="ok"),
            TurnCompleted(resume_id="r1"),
        ),
    )
    events: list[dict[str, Any]] = []
    assert await _turn(_program(), tmp_path, events) == "Main answer."
    assert "message_reset" not in [e["event"] for e in events]


async def test_a_forget_waits_for_a_stopping_turn_of_the_chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Forget the session while a CLI turn stops; the stopped turn cannot write it back after the forget.

    Args:
        monkeypatch: Replaces the registry's providers.
        tmp_path: The test's temporary folder.
    """
    state = tmp_path / "cli-session.json"
    calls = {"n": 0}
    block = asyncio.Event()
    forgets: list[asyncio.Task[None]] = []

    async def script(_config: Any, _provider: Any) -> AsyncIterator[Any]:
        """Finish the first turn with a session, and hold the second turn open.

        Args:
            _config: The turn's config.
            _provider: The fake provider.

        Yields:
            The turn's events.
        """
        calls["n"] += 1
        if calls["n"] == 1:
            yield TextDelta("ok")
            yield TurnCompleted(resume_id="s-1", stop_reason="end_turn")
            return
        yield TextDelta("working")
        await block.wait()

    factory = _install(monkeypatch, script)
    await _turn(_program(), tmp_path, [])
    create = factory.create

    def create_with_forget() -> Any:
        """Return a provider whose stop starts a non-CLI turn's forget.

        Returns:
            The fake provider.
        """
        provider = create()

        async def interrupt() -> None:
            """Start the forget while the stopped turn has not written its session yet."""
            forgets.append(asyncio.create_task(cli_turn.forget_cli_session(state)))
            await asyncio.sleep(0)

        provider.interrupt = interrupt
        return provider

    factory.create = create_with_forget
    task = asyncio.create_task(_turn(_program(), tmp_path, []))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.gather(*forgets)
    assert forgets
    assert not state.exists()


async def test_a_turn_that_crashes_forgets_the_chats_cli_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A turn that ends with an unexpected error leaves no session, so the next turn replays the chat.

    Args:
        monkeypatch: Replaces the registry's providers and ``_stream_turn``.
        tmp_path: The test's temporary folder.
    """
    state = tmp_path / "cli-session.json"

    async def script(_config: Any, _provider: Any) -> AsyncIterator[Any]:
        """Finish the turn with a session.

        Args:
            _config: The turn's config.
            _provider: The fake provider.

        Yields:
            The turn's events.
        """
        yield TextDelta("ok")
        yield TurnCompleted(resume_id="s-1", stop_reason="end_turn")

    _install(monkeypatch, script)
    await _turn(_program(), tmp_path, [])
    assert json.loads(state.read_text())["resume_id"] == "s-1"

    async def crash(*_args: Any, **_kwargs: Any) -> Any:
        """Fail as an unexpected error in the turn's stream does.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("the stream broke")

    monkeypatch.setattr(cli_turn, "_stream_turn", crash)
    with pytest.raises(BaseException, match=r"stream broke|unhandled errors"):
        await _turn(_program(), tmp_path, [])
    assert not state.exists() or json.loads(state.read_text()).get("resume_id") is None


async def _serve_large_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capabilities: frozenset[str], use: Callable[..., Awaitable[None]]
) -> None:
    """Run a turn whose tool list is over the limit, and use its MCP server as a CLI does.

    Args:
        monkeypatch: Installs the fake provider and lowers the size limit.
        tmp_path: The chat's folder.
        capabilities: The fake CLI's capabilities.
        use: Gets a client session of the parent and one of a subagent.
    """

    @asynccontextmanager
    async def connect(url: str, token: str) -> AsyncGenerator[ClientSession]:
        """Open an MCP session.

        Args:
            url: The MCP endpoint.
            token: The bearer token.

        Yields:
            The session.
        """
        async with (
            httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client,
            streamable_http_client(url, http_client=client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Use both endpoints, then end the turn.

        Args:
            config: Holds the MCP endpoint.
            _provider: Unused.

        Yields:
            The end of the turn.
        """
        assert config.mcp is not None
        child_url = subagent_mcp_url(config.mcp.url, "call|sub/1")
        async with connect(config.mcp.url, config.mcp.token) as parent, connect(child_url, config.mcp.token) as child:
            await use(parent, child)
        yield TextDelta("Done.")
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    def async_tool(name: str) -> dspy.Tool:
        """Build an async tool that returns its name, as the approval wrapper expects.

        Args:
            name: The tool name.

        Returns:
            The tool.
        """

        async def run() -> str:
            """Return the tool name.

            Returns:
                The name.
            """
            return name

        return dspy.Tool(func=run, name=name, desc="d", args={}, arg_types={}, arg_desc={})

    monkeypatch.setattr(deferred_tools, "_LIMIT_CHARS", 0)
    factory = _install(monkeypatch, script)
    monkeypatch.setattr(factory, "capabilities", capabilities)
    emit = tag_parent(lambda _event: None)
    wrapped = [
        _wrap_tool_with_approval(
            async_tool(name),
            trust_mode="full_access",
            registry=ApprovalRegistry(),
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            authoring_flag=_TurnAuthoringFlag(),
            approval_owner="alice",
        )
        for name in ("ask_user", "request_secret", "list_jobs")
    ]
    reply = await cli_turn.run_host_cli_turn(
        _program(*wrapped),
        model="fake/m1",
        cwd=tmp_path,
        mode=ChatMode.FULL_ACCESS,
        system_prompt="Be brief.",
        history=[],
        fields={"user_message": "hi"},
        state_file=tmp_path / "cli-session.json",
        emit=emit,
        approve=_never,
        subagent_excluded=SUBAGENT_EXCLUDED_TOOLS,
        subagent_prompt="Help.",
    )
    assert reply == "Done."


async def test_a_cli_with_its_own_search_gets_marked_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A CLI that defers tools itself lists all tools, and the mark tells it which ones can wait.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    marks: dict[str, Any] = {}

    async def use(parent: ClientSession, _child: ClientSession) -> None:
        """Read the marks.

        Args:
            parent: The parent's session.
            _child: Unused.
        """
        marks.update({tool.name: tool.meta for tool in (await parent.list_tools()).tools})

    await _serve_large_list(monkeypatch, tmp_path, frozenset({"tool_search"}), use)

    waits = {"anthropic/alwaysLoad": False}
    assert marks == {"ask_user": None, "request_secret": waits, "list_jobs": waits}


async def test_a_cli_without_a_search_finds_and_calls_tools_by_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Such a CLI lists the core tools and two proxies; a subagent cannot reach an excluded tool through them.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    seen: dict[str, Any] = {}

    async def text(session: ClientSession, name: str, args: dict[str, Any]) -> str:
        """Call a tool and read its text.

        Args:
            session: The MCP session.
            name: The tool.
            args: Its arguments.

        Returns:
            The result text.
        """
        content = (await session.call_tool(name, args)).content[0]
        assert isinstance(content, types.TextContent)
        return content.text

    async def use(parent: ClientSession, child: ClientSession) -> None:
        """Search and call from both sessions.

        Args:
            parent: The parent's session.
            child: The subagent's session.
        """
        seen["parent"] = {tool.name for tool in (await parent.list_tools()).tools}
        listed = {tool.name: tool.description or "" for tool in (await child.list_tools()).tools}
        seen["child"] = set(listed)
        seen["child_search"] = listed["tool_search"]
        seen["found"] = await text(parent, "tool_search", {"query": "jobs"})
        seen["called"] = await text(parent, "call_tool", {"name": "list_jobs", "arguments": {}})
        seen["child_found"] = await text(child, "tool_search", {"query": "select:request_secret"})
        seen["child_refused"] = await text(child, "call_tool", {"name": "request_secret", "arguments": {}})
        seen["child_called"] = await text(child, "call_tool", {"name": "list_jobs", "arguments": {}})

    await _serve_large_list(monkeypatch, tmp_path, frozenset(), use)

    assert seen["parent"] == {"ask_user", "tool_search", "call_tool"}
    assert seen["child"] == {"tool_search", "call_tool"}
    assert "request_secret" not in seen["child_search"]
    assert '"name": "list_jobs"' in seen["found"]
    assert seen["called"] == "list_jobs"
    assert seen["child_found"].startswith("No tool matches.")
    assert seen["child_refused"].startswith("Unknown tool: request_secret.")
    assert seen["child_called"] == "list_jobs"


@pytest.mark.parametrize("pause", [False, True], ids=["one-patch", "two-patches"])
@pytest.mark.parametrize("kind", [TextDelta, ReasoningDelta], ids=["text", "reasoning"])
async def test_a_character_that_a_cli_cuts_in_two_arrives_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: Any, pause: bool
) -> None:
    """A CLI can cut an emoji between two deltas, and the browser gets no half of it (SM-i-1).

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
        kind: The delta's type.
        pause: Whether the text buffer goes out between the two deltas.
    """

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Send an emoji in two deltas, with a subagent's delta between them, then half an emoji."""
        yield kind("ok \ud83d")
        yield kind("sub \ud83d", parent_call_id="p")
        if pause:
            await asyncio.sleep(cli_turn._TEXT_FLUSH_SECONDS * 3)
        yield kind("\ude00 end \ud83d")
        yield kind(" x")
        yield kind("\ude01", parent_call_id="p")
        if kind is ReasoningDelta:
            yield TextDelta("Done.")
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    reply = await _turn(_program(), tmp_path, events)
    name = "message_patch" if kind is TextDelta else "reasoning_patch"
    data = [event["data"] for event in events if event["event"] == name]
    texts = {
        parent: "".join(part["chunk"] for part in data if part.get("parent_id") == parent) for parent in (None, "p")
    }
    assert texts["p"] == "sub 😁"
    assert texts[None].removesuffix("Done.") == "ok 😀 end ? x"
    assert reply == ("ok 😀 end ? x" if kind is TextDelta else "Done.")


async def test_a_correction_of_a_cut_character_takes_back_only_the_text_that_was_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The browser never got the half that waits, so a correction must not count it.

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    _install(
        monkeypatch,
        _events(
            TextDelta("keep ab\ud83d"),
            TextDelta("cd", replaces="ab\ud83d"),
            TurnCompleted(resume_id="s", stop_reason="end_turn"),
        ),
    )
    events: list[dict[str, Any]] = []
    assert await _turn(_program(), tmp_path, events) == "keep cd"
    patches = [event["data"] for event in events if event["event"] == "message_patch"]
    assert patches == [{"chunk": "keep ab"}, {"chunk": "cd", "replace": 2}]


async def test_a_tool_call_drops_the_half_character_before_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Text before a tool call that ends on half a character puts no ``?`` before the text after it (SM-j-1).

    Args:
        monkeypatch: Installs the fake provider.
        tmp_path: The chat's folder.
    """
    _install(
        monkeypatch,
        _events(
            TextDelta("ok \ud83d"),
            ToolStarted("t1", "Bash", "ls", {"command": "ls"}, "command"),
            ToolFinished("t1", "a.txt"),
            TextDelta("next"),
            TurnCompleted(resume_id="s", stop_reason="end_turn"),
        ),
    )
    assert await _turn(_program(), tmp_path, []) == "next"


async def test_a_cli_tool_call_holds_no_half_character(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI sends half a character as an ASCII escape, and an answer with a half cannot go back to it.

    Args:
        monkeypatch: Makes the call the main agent's.
    """
    got: list[str] = []

    def echo(q: str) -> str:
        """Keep the text and answer with half a character.

        Args:
            q: The text.

        Returns:
            The answer.
        """
        got.append(q)
        return "found \ud83d"

    tool = dspy.Tool(echo, name="echo")
    server = cli_turn._ToolServer(AgentProgram("user_message -> assistant_message", tools=[tool]), "token")
    monkeypatch.setattr(server, "_subagent", lambda: None)
    result = await server._run_tool("echo", {"q": "a \ud83d\ude00 \ud83d"})
    assert got == ["a 😀 ?"]
    assert "found ?" in result.model_dump_json()


async def test_kiro_gets_every_connector_tool_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiro defers MCP tools itself and shows only their names, so a tool behind Skynet's search is lost to it.

    Args:
        monkeypatch: Makes the call the main agent's, and every tool list a long one.
    """

    def search(query: str) -> str:
        """Search the user's files by meaning.

        Args:
            query: The words.

        Returns:
            The answer.
        """
        return query

    monkeypatch.setattr(deferred_tools, "_LIMIT_CHARS", 0)
    react = AgentProgram("user_message -> assistant_message", tools=[dspy.Tool(search, name="digup__search")])
    listed: dict[str, set[str]] = {}
    for factory in (kiro.PROVIDER, copilot.PROVIDER):
        server = cli_turn._ToolServer(react, "token", tool_search="tool_search" in factory.capabilities)
        monkeypatch.setattr(server, "_subagent", lambda: None)
        listed[factory.provider_id] = {tool.name for tool in await server._list_tools()}
    assert listed["kiro"] == {"digup__search"}
    assert listed["copilot"] == {deferred_tools.SEARCH_TOOL, deferred_tools.CALL_TOOL}


@pytest.mark.parametrize("goes_on", [True, False])
async def test_a_cli_that_announces_a_retry_and_stays_silent_ends_with_its_own_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, goes_on: bool
) -> None:
    """Only silence after a retry notice ends the turn; a CLI that goes on may take its time.

    Args:
        tmp_path: The working folder.
        monkeypatch: Shortens the wait.
        goes_on: Whether the CLI sends an event after its notice.
    """

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Announce a retry, then stay silent for longer than the wait.

        Args:
            _config: Unused.
            _provider: Unused.

        Yields:
            The notice, and the reply of a CLI that goes on.
        """
        yield Notice("warning", "Overloaded", "retry", 0.05)
        if goes_on:
            yield TextDelta("back")
        await asyncio.sleep(0.4)
        yield TurnCompleted(resume_id="s1")

    async def approve(_pending: dict[str, Any]) -> tuple[bool, str]:
        """Refuse; no card is expected.

        Args:
            _pending: Unused.

        Returns:
            A refusal.
        """
        return False, ""

    monkeypatch.setattr(cli_turn, "_RETRY_STALL_SECONDS", 0.05)
    monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.01)
    provider: Any = _FakeProvider(script)
    config = SessionConfig(
        model="m", cwd=tmp_path, mode=ChatMode.SUPERVISED, mcp=McpEndpoint("skynet", "http://127.0.0.1:1", "t")
    )
    reply, completed = await cli_turn._stream_turn(provider, config, "hi", set(), [].append, approve)
    assert completed is not None
    if goes_on:
        assert (reply, completed.stop_reason) == ("back", "end_turn")
    else:
        assert (completed.stop_reason, completed.error) == ("error", "Overloaded")
