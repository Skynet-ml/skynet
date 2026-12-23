"""Early Skynet reads for host CLIs: the CLIs that stream a call's arguments, and those that do not."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import dspy
import httpx
import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from core.api.routers.generalist_agent import _card_end
from core.local.chat_providers.base import (
    ChatMode,
    ProviderEvent,
    SessionConfig,
    TextDelta,
    ToolFinished,
    ToolInputDelta,
    ToolStarted,
    TurnCompleted,
)
from core.local.chat_providers.claude import ClaudeCodeSession
from core.local.chat_providers.pi import PiChatSession
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.cli_early_calls import CLI_SCOPE, HostCallWatcher
from core.service_gateway.agents.speculative_calls import EarlyCalls, guessing

from .test_cli_turn import _FakeProvider, _install, _never, _program

_READ = "read_repo_file"
_WRITE = "write_workspace_file"
_CLI_NAME = f"mcp__skynet__{_READ}"
_PIECES = ('{"pa', 'th": "a.py"', "}")


def _claude_events() -> list[ProviderEvent]:
    """Translate the partial messages that Claude Code prints for one call.

    Returns:
        The provider's events.
    """
    session = ClaudeCodeSession()
    block = {"type": "tool_use", "id": "c1", "name": _CLI_NAME, "input": {}}
    raw = [
        {"type": "message_start", "message": {}},
        {"type": "content_block_start", "index": 1, "content_block": block},
        *(
            {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": piece}}
            for piece in _PIECES
        ),
        {"type": "content_block_stop", "index": 1},
    ]
    return [event for item in raw for event in session._stream_event({"event": item})]


def _pi_events() -> list[ProviderEvent]:
    """Translate the message updates that Pi's RPC mode prints for one call.

    Returns:
        The provider's events.
    """
    session = PiChatSession()
    raw = [
        {"type": "toolcall_start", "contentIndex": 0, "id": "c1", "toolName": _CLI_NAME},
        *({"type": "toolcall_delta", "contentIndex": 0, "delta": piece} for piece in _PIECES),
        {"type": "toolcall_end", "contentIndex": 0},
    ]
    for item in raw:
        session._on_stream(str(item["type"]), item)
    return [session._events.get_nowait() for _ in range(session._events.qsize())]


def _silent_events() -> list[ProviderEvent]:
    """Give what a CLI reports that streams no arguments, such as Codex.

    Returns:
        No events: its first sign is the finished call.
    """
    return []


async def _cli_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, partial: list[ProviderEvent], *, speculative_calls: bool
) -> tuple[list[bool], str, list[dict[str, Any]], float]:
    """Run a CLI turn that streams one Skynet read and then really makes it.

    Args:
        monkeypatch: Installs the fake CLI.
        tmp_path: The chat's folder.
        partial: The events before the finished call.
        speculative_calls: The setting.

    Returns:
        For each run of the tool whether it was a guess, the text that the CLI
        read, the chat events, and the seconds that the CLI waited for the call.
    """
    runs: list[bool] = []
    seen: dict[str, Any] = {}

    def read(path: str) -> str:
        """Read a file slowly.

        Args:
            path: The file.

        Returns:
            Its text.
        """
        runs.append(guessing())
        time.sleep(0.3)
        return f"text of {path}"

    async def script(config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[ProviderEvent]:
        """Stream the call, then make it over MCP.

        Args:
            config: Holds the MCP endpoint.
            _provider: Unused.

        Yields:
            The events of the turn.
        """
        assert config.mcp is not None
        async with (
            httpx.AsyncClient(headers={"Authorization": f"Bearer {config.mcp.token}"}, timeout=60) as client,
            streamable_http_client(config.mcp.url, http_client=client) as (reader, writer, _),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            for event in partial:
                yield event
            # The rest of the model's reply.
            yield TextDelta("Reading.")
            await asyncio.sleep(0.4)
            yield ToolStarted("c1", _CLI_NAME, "read", {"path": "a.py"}, mcp_server="skynet", mcp_tool=_READ)
            began = time.monotonic()
            content = (await session.call_tool(_READ, {"path": "a.py"})).content[0]
            seen["waited"] = time.monotonic() - began
            assert isinstance(content, types.TextContent)
            seen["text"] = content.text
        yield ToolFinished("c1", seen["text"], False)
        yield TurnCompleted(resume_id=None, stop_reason="end_turn")

    _install(monkeypatch, script)
    events: list[dict[str, Any]] = []
    await cli_turn.run_host_cli_turn(
        _program(dspy.Tool(read, name=_READ)),
        model="fake/m1",
        cwd=tmp_path,
        mode=ChatMode.SUPERVISED,
        system_prompt="Be brief.",
        history=[],
        fields={"wizard_state": "{}", "user_message": "hi"},
        state_file=None,
        emit=events.append,
        approve=_never,
        turn_settings=cli_turn.CliTurnSettings(speculative_calls=speculative_calls),
    )
    return runs, seen["text"], events, seen["waited"]


@pytest.mark.parametrize(
    ("host_events", "streams"),
    [(_claude_events, True), (_pi_events, True), (_silent_events, False)],
    ids=["claude", "pi", "no-signal"],
)
async def test_a_cli_call_starts_early_only_when_the_cli_streams_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host_events: Any, streams: bool
) -> None:
    """The tool runs once in each case, and the CLI reads the same text.

    Args:
        monkeypatch: Installs the fake CLI.
        tmp_path: The chat's folder.
        host_events: Gives the CLI's partial events.
        streams: Whether the CLI reports partial arguments.
    """
    off = await _cli_turn(monkeypatch, tmp_path, host_events(), speculative_calls=False)
    on = await _cli_turn(monkeypatch, tmp_path, host_events(), speculative_calls=True)
    assert off[0] == [False]
    assert on[0] == [streams]
    assert on[1] == off[1] == "text of a.py"
    assert [event["event"] for event in on[2]] == [event["event"] for event in off[2]]
    assert off[3] >= 0.3
    assert (on[3] < 0.2) is streams


def _watcher() -> tuple[EarlyCalls, HostCallWatcher, list[str]]:
    """Build a watcher over tools that only record their name.

    Returns:
        The early calls, the watcher and the names that ran.
    """
    ran: list[str] = []

    async def run(name: str, args: dict[str, Any]) -> str:
        """Record a run.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            A text.
        """
        ran.append(name)
        return "text"

    calls = EarlyCalls(run, [_READ, _WRITE])
    return calls, HostCallWatcher(calls, "skynet", {_READ, _WRITE, "call_tool"}), ran


def _delta(call_id: str, tool: str, text: str, server: str = "skynet") -> ToolInputDelta:
    """Build one complete argument piece.

    Args:
        call_id: The call.
        tool: The tool.
        text: The JSON.
        server: The MCP server.

    Returns:
        The event.
    """
    return ToolInputDelta(call_id, text, "other", server, tool, True)


async def test_the_clis_own_write_makes_a_guess_old() -> None:
    """A native edit or command ends the held reads, and none starts while it runs."""
    calls, watcher, _ = _watcher()
    watcher.see(_delta("c1", _READ, "{}"))
    assert calls.started == 1
    watcher.see(ToolStarted("n1", "Bash", "make", {}, kind="command"))
    assert calls.wasted == 1
    watcher.see(_delta("c2", _READ, "{}"))
    assert calls.started == 1
    watcher.see(ToolFinished("n1", "", False))
    watcher.see(_delta("c3", _READ, "{}"))
    assert calls.started == 2
    watcher.close()
    assert calls.wasted == 2
    await calls.close()


async def test_a_command_in_the_background_keeps_the_reads_closed() -> None:
    """The command still runs after its call returned, so no read starts early while the session lives."""
    calls, watcher, _ = _watcher()
    watcher.see(ToolStarted("n1", "Bash", "make", {}, kind="command"))
    watcher.see(ToolFinished("n1", "", False, background=True))
    watcher.see(_delta("c1", _READ, "{}"))
    assert calls.started == 0


async def test_the_end_of_a_session_ends_its_open_calls() -> None:
    """A CLI that stops in the middle of a command does not block the reads of the session after it."""
    calls, watcher, _ = _watcher()
    watcher.see(ToolStarted("n1", "Bash", "make", {}, kind="command"))
    watcher.close()
    HostCallWatcher(calls, "skynet", {_READ}).see(_delta("c1", _READ, "{}"))
    assert calls.started == 1
    await calls.close()


def _claude_command(detail: dict[str, Any], **asked: bool) -> list[ProviderEvent]:
    """Translate one shell command of Claude Code and its result.

    Args:
        detail: What Claude Code adds to the result.
        **asked: More arguments of the command.

    Returns:
        The provider's events.
    """
    session = ClaudeCodeSession()
    use = {"type": "tool_use", "id": "n1", "name": "Bash", "input": {"command": "make", **asked}}
    block = {"type": "tool_result", "tool_use_id": "n1", "content": "ok"}
    result = {"stdout": "", "stderr": "", "interrupted": False, **detail}
    return [
        *session._assistant({"message": {"content": [use]}}, None),
        *session._user({"message": {"content": [block]}, "tool_use_result": result}),
    ]


@pytest.mark.parametrize("speculative_calls", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("asked", [True, False], ids=["asked", "timed-out"])
async def test_a_command_that_still_runs_gets_no_new_mark_in_the_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, asked: bool, speculative_calls: bool
) -> None:
    """The event and the stored call stay as they are without early calls, which alone know that it still runs.

    Args:
        monkeypatch: Installs the fake CLI.
        tmp_path: The chat's folder.
        asked: Whether the model asked for the background; else the command ran too long.
        speculative_calls: The setting.
    """
    more = {"run_in_background": True} if asked else {}
    detail = {"backgroundTaskId": "b1"} | ({} if asked else {"timedOutAfterMs": 120_000})
    _, _, events, _ = await _cli_turn(
        monkeypatch, tmp_path, _claude_command(detail, **more), speculative_calls=speculative_calls
    )
    start, end = (event["data"] for event in events if event["data"].get("id") == "n1")
    assert end == {"id": "n1", "tool": "Bash", "status": "ok", "result": ""}
    stored = _card_end(end)
    assert stored == {}
    # The chat reads the background from the arguments that the model wrote, so only the asked one counts.
    call = {"status": "done", "payload": {"arguments": start["arguments"], **stored}}
    assert cli_turn.runs_in_background(call) is asked


@pytest.mark.parametrize("more", [{}, {"timedOutAfterMs": 120_000}], ids=["asked", "timed-out"])
@pytest.mark.parametrize("task", [None, "b1"], ids=["finished", "background"])
async def test_a_claude_shell_command_in_the_background_is_still_open(task: str | None, more: dict[str, int]) -> None:
    """Claude Code returns such a call at once, with the id of the work that goes on.

    Args:
        task: The id of the background work, or ``None`` for a command that ended.
        more: What Claude Code adds when the command ran too long.
    """
    calls, watcher, _ = _watcher()
    for event in _claude_command(more | ({"backgroundTaskId": task} if task else {})):
        watcher.see(event)
    watcher.see(_delta("c1", _READ, "{}"))
    assert calls.started == (0 if task else 1)
    await calls.close()


@pytest.mark.parametrize(("tool", "server"), [(_WRITE, "skynet"), (_READ, "other"), ("Bash", "")])
async def test_a_read_after_an_announced_write_waits(tool: str, server: str) -> None:
    """A call that can write stands first in the reply, so the read must see its change.

    Args:
        tool: The first call's tool.
        server: Its MCP server.
    """
    calls, watcher, _ = _watcher()
    watcher.see(_delta("c1", tool, "{}", server))
    watcher.see(_delta("c2", _READ, "{}"))
    assert calls.started == 0


async def test_a_deferred_tool_call_is_checked_by_its_real_name() -> None:
    """``call_tool`` starts the read that it names, and never a write."""
    calls, watcher, ran = _watcher()
    watcher.see(_delta("c1", "call_tool", f'{{"name": "{_READ}", "arguments": {{"path": "a"}}}}'))
    assert await calls.run(CLI_SCOPE, _READ, {"path": "a"}, _unused) == "text"
    watcher.see(_delta("c2", "call_tool", f'{{"name": "{_WRITE}", "arguments": {{}}}}'))
    assert ran == [_READ]


async def _unused() -> None:
    """Fail when the real call runs although a guess fits.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("the guess must be used")
