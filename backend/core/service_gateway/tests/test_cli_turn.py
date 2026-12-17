"""Tests for a chat turn on the host ``claude`` CLI (SKY-1286).

A fake ``claude`` script stands in for the CLI. It reads the argv and the
stdin prompt like the real one, calls the turn's MCP server with the MCP
client, and prints stream-json records. The prompt picks its behavior.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import pytest

from core.exceptions import ServiceError
from core.local import claude_code
from core.local.claude_code import ClaudeStream, claude_argv, is_claude_code_model
from core.models import ModelConfig
from core.service_gateway.agents import cli_turn, generalist
from core.service_gateway.agents.agent_program import SUBMIT_TOOL
from core.service_gateway.agents.generalist import (
    ApprovalRegistry,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    approval_key,
)

_FAKE_CLI = """\
import asyncio, json, os, subprocess, sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

argv = sys.argv
server = json.load(open(argv[argv.index("--mcp-config") + 1]))["mcpServers"]["skynet"]
prompt = json.loads(sys.stdin.readline())["message"]["content"]


def out(record):
    print(json.dumps(record), flush=True)


def text(chunk):
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": chunk}}})


async def call(tool):
    async with httpx.AsyncClient(headers=server["headers"], timeout=60) as client:
        refused = (await httpx.AsyncClient().post(server["url"], json={}, headers={"Authorization": "Bearer x"})).status_code
        async with streamable_http_client(server["url"], http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = [t.name for t in (await session.list_tools()).tools]
                result = await session.call_tool(tool, {})
                return {"refused": refused, "names": names, "text": result.content[0].text, "error": result.isError}


if "MODE:tool" in prompt:
    text("Let me check.")
    out({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use"}}})
    seen = asyncio.run(call(prompt.split("TOOL:")[1].split()[0]))
    seen["argv"] = argv[1:]
    seen["leaked"] = "OPENROUTER_API_KEY" in os.environ
    out({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(seen)})
elif "MODE:hang" in prompt:
    child = subprocess.Popen(["sleep", "600"])
    open(prompt.split("PIDFILE:")[1].split()[0], "w").write(f"{os.getpid()} {child.pid}")
    text("working")
    child.wait()
elif "MODE:fail" in prompt:
    print("not signed in", file=sys.stderr)
    sys.exit(1)
else:
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hm"}}})
    text("Hi")
    out({"type": "result", "subtype": "success", "is_error": False, "result": "Hi"})
"""


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``claude`` script as the host CLI.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Points the binary search at the script.

    Returns:
        The script path.
    """
    script = tmp_path / "claude"
    script.write_text(f"#!{sys.executable}\n{_FAKE_CLI}", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(cli_turn, "find_claude", lambda: str(script))
    return script


def _program(*tools: dspy.Tool) -> Any:
    """Build a program double with the given tools and a ``submit`` tool.

    Args:
        *tools: The program's tools.

    Returns:
        An object with a ``tools`` mapping, which is all the runner reads.
    """
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
    return SimpleNamespace(tools={tool.name: tool for tool in (*tools, submit)})


async def _turn(react: Any, prompt: str, events: list[dict[str, Any]]) -> str:
    """Run one turn on the fake CLI.

    Args:
        react: The program double.
        prompt: The turn's prompt; it picks the fake's behavior.
        events: Receives the emitted events.

    Returns:
        The reply.
    """
    return await cli_turn.run_claude_code_turn(
        react,
        model="claude-code/claude-haiku-5-5",
        effort=None,
        system_prompt="Be brief.",
        prompt=prompt,
        emit=events.append,
    )


def test_the_stream_parser_maps_records_to_chat_events() -> None:
    """Text streams as patches, a tool call resets the plan text, and the result is the reply."""
    events: list[dict[str, Any]] = []
    stream = ClaudeStream(events.append)
    for record in (
        b"not json",
        b'{"type":"system","subtype":"init"}',
        b'{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"t"}}}',
        b'{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"plan"}}}',
        b'{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"tool_use"}}}',
        b'{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"tool_use"}}}',
        b'{"type":"result","subtype":"success","is_error":false,"result":"done"}',
    ):
        stream.feed(record)
    assert events == [
        {"event": "reasoning_patch", "data": {"chunk": "t"}},
        {"event": "message_patch", "data": {"chunk": "plan"}},
        {"event": "message_reset", "data": {}},
    ]
    assert (stream.reply, stream.error) == ("done", None)


def test_an_error_result_is_an_error_not_a_reply() -> None:
    """A failed result and an assistant error both end with no reply."""
    stream = ClaudeStream(lambda _event: None)
    stream.feed(b'{"type":"assistant","error":"rate_limit"}')
    stream.feed(b'{"type":"result","subtype":"error_during_execution","is_error":true}')
    assert (stream.reply, stream.error) == (None, "rate_limit")


def test_the_argv_gives_the_cli_only_the_skynet_tools() -> None:
    """The CLI gets no built-in tools, no settings, and only Skynet's MCP server."""
    argv = claude_argv("/bin/claude", "claude-code/claude-haiku-5-5", "high", Path("/t/mcp.json"), Path("/t/system.md"))
    assert argv[argv.index("--model") + 1] == "claude-haiku-5-5"
    assert argv[argv.index("--effort") + 1] == "high"
    assert "--effort" not in claude_argv("c", "claude-code/m", "ultracode", Path("m"), Path("s"))
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1] == "mcp__skynet"
    assert {"--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"} <= set(argv)
    assert is_claude_code_model(" claude-code/x")
    assert not is_claude_code_model("openrouter/anthropic/claude")


def test_the_model_rows_need_a_signed_in_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """No CLI or no sign-in gives no rows; a signed-in CLI gives ``claude-code/`` rows."""
    monkeypatch.setattr(claude_code, "find_claude", lambda: None)
    assert claude_code.claude_code_models() == []
    monkeypatch.setattr(claude_code, "find_claude", lambda: "/bin/claude")
    monkeypatch.setattr(claude_code, "claude_signed_in", lambda binary: False)
    assert claude_code.claude_code_models() == []
    monkeypatch.setattr(claude_code, "claude_signed_in", lambda binary: True)
    rows = claude_code.claude_code_models()
    assert rows
    assert all(row["value"].startswith("claude-code/") and row["label"] for row in rows)
    assert all(row["reasoning_efforts"] for row in rows)


async def test_a_plain_turn_streams_and_returns_the_reply(fake_cli: Path) -> None:
    """The fake's text and thinking stream as events, and its result is the reply."""
    events: list[dict[str, Any]] = []
    assert await _turn(_program(), "hello", events) == "Hi"
    assert events == [
        {"event": "reasoning_patch", "data": {"chunk": "hm"}},
        {"event": "message_patch", "data": {"chunk": "Hi"}},
    ]


@pytest.mark.parametrize("token", ["setup-token", None], ids=["skynet_sign_in", "mac_sign_in"])
async def test_the_turn_uses_the_claude_account_signed_in_to_skynet(
    fake_cli: Path, monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    """The turn runs on Skynet's Claude Code token when there is one, like the plan-use read."""
    seen: dict[str, str] = {}

    async def run_cli(argv: list[str], env: dict[str, str], *_args: Any) -> tuple[int, str]:
        seen.update(env)
        return 1, "stop"

    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: token)
    monkeypatch.setattr(cli_turn, "_run_cli", run_cli)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    with pytest.raises(ServiceError):
        await _turn(_program(), "hello", [])
    assert seen.get("CLAUDE_CODE_OAUTH_TOKEN") == token


async def test_a_failed_cli_raises_with_its_stderr(fake_cli: Path) -> None:
    """A CLI that exits with no result raises with the tail of its stderr."""
    with pytest.raises(ServiceError, match="not signed in"):
        await _turn(_program(), "MODE:fail", [])


async def test_a_tool_call_waits_for_approval_over_mcp(fake_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A gated tool asks the user, runs after the approval, and its result goes back to the CLI.

    The MCP server refuses a wrong token, does not list ``submit``, and the
    CLI gets no provider key from Skynet's environment.

    Args:
        fake_cli: The fake CLI.
        monkeypatch: Puts a provider key in Skynet's environment.
    """
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    calls: list[dict[str, Any]] = []

    async def delete_job_optimizations(**kwargs: Any) -> str:
        """Record the call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            ``"deleted"``.
        """
        calls.append(kwargs)
        return "deleted"

    events: list[dict[str, Any]] = []
    registry = ApprovalRegistry()
    tool = _wrap_tool_with_approval(
        dspy.Tool(func=delete_job_optimizations, name="delete_job_optimizations", desc="d", args={}, arg_types={}),
        trust_mode="ask",
        registry=registry,
        emit=events.append,
        outer_loop=asyncio.get_running_loop(),
        authoring_flag=_TurnAuthoringFlag(),
        approval_owner="alice",
    )
    turn = asyncio.create_task(_turn(_program(tool), "MODE:tool TOOL:delete_job_optimizations", events))
    for _ in range(1000):
        pending = [e["data"] for e in events if e["event"] == "pending_approval"]
        if pending:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("no pending_approval event")
    assert calls == []
    registry.resolve(approval_key(pending[0]["id"], "alice"), True)
    seen = json.loads(await asyncio.wait_for(turn, 60))
    assert calls == [{}]
    assert (seen["text"], seen["error"], seen["refused"]) == ("deleted", False, 401)
    assert seen["names"] == ["delete_job_optimizations"]
    assert seen["leaked"] is False
    assert {"event": "message_reset", "data": {}} in events


async def test_an_unknown_tool_is_an_error_result(fake_cli: Path) -> None:
    """A call to a tool the program does not have returns an error, not a crash."""
    seen = json.loads(await _turn(_program(), "MODE:tool TOOL:submit", []))
    assert seen["error"] is True
    assert seen["text"].startswith("Unknown tool: submit.")


async def test_a_stop_kills_the_cli_process_group(fake_cli: Path, tmp_path: Path) -> None:
    """Cancelling the turn ends the CLI and the process it started."""
    pidfile = tmp_path / "pids"
    turn = asyncio.create_task(_turn(_program(), f"MODE:hang PIDFILE:{pidfile}", []))
    for _ in range(1000):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("the fake CLI did not start")
    pids = [int(pid) for pid in pidfile.read_text().split()]
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_the_turn_prompt_carries_the_history_and_fields() -> None:
    """The prompt holds the earlier turns, then each field, the user message last."""
    prompt = cli_turn.turn_prompt(
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
        {"reply_language": "English", "user_message": "c"},
    )
    assert prompt == (
        "<conversation>\nuser: a\n\nassistant: b\n</conversation>\n\n"
        "<reply_language>\nEnglish\n</reply_language>\n\n<user_message>\nc\n</user_message>"
    )
    assert cli_turn.turn_prompt([], {"user_message": "c"}) == "<user_message>\nc\n</user_message>"


async def test_a_claude_code_turn_builds_no_lm_and_meters_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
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
        raise AssertionError("a Claude Code turn must not build a Skynet LM")

    driven: list[dict[str, Any]] = []

    async def drive(**kwargs: Any) -> str:
        """Record the driver's arguments.

        Args:
            **kwargs: The driver's arguments.

        Returns:
            The reply.
        """
        driven.append({"lm": kwargs["lm"], "cli_model": kwargs["cli_model"], "cli_effort": kwargs["cli_effort"]})
        return "ok"

    monkeypatch.setattr(generalist, "build_turn_lm", no_lm)
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    sink: list[Any] = []
    events = [
        event
        async for event in generalist.run_generalist_agent(
            wizard_state={},
            chat_history=[],
            user_message="hi",
            model_config=ModelConfig(name="claude-code/claude-haiku-5-5", extra={"reasoning_effort": "low"}),
            usage_sink=sink,
        )
    ]
    assert sink == []
    assert driven == [{"lm": None, "cli_model": "claude-code/claude-haiku-5-5", "cli_effort": "low"}]
    assert events[-1]["event"] == "done"


def test_an_early_exit_keeps_the_clis_own_error(tmp_path: Path) -> None:
    """A CLI that exits before it reads a large prompt still reports its stderr and exit code.

    Args:
        tmp_path: The CLI's work folder.
    """

    returncode, stderr = asyncio.run(
        cli_turn._run_cli(
            ["/bin/sh", "-c", "echo bad flag >&2; exit 2"], {}, tmp_path, b"x" * (2 * 1024 * 1024), ClaudeStream(lambda _: None)
        )
    )
    assert (returncode, stderr) == (2, "bad flag")
