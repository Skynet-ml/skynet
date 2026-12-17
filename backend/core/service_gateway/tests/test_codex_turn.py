"""Tests for a chat turn on the host ``codex`` CLI (SKY-1286).

A fake ``codex`` script stands in for the CLI. Like the real one, it reads
the MCP server from the ``-c`` overrides, the bearer token from the variable
they name, and the prompt from stdin. It calls the turn's MCP server with the
MCP client and prints ``exec --json`` events. The prompt picks its behavior.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import pytest

from core.exceptions import ServiceError
from core.local import codex_cli, host_cli
from core.local.codex_cli import TOKEN_ENV, CodexStream, codex_argv, is_codex_cli_model
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.agent_program import SUBMIT_TOOL

_FAKE_CLI = """\
import asyncio, json, os, sys

argv = sys.argv[1:]
if argv[:2] == ["login", "status"]:
    signed_out = os.path.exists(sys.argv[0] + ".signed-out")
    print("Not logged in" if signed_out else "Logged in using ChatGPT")
    sys.exit(1 if signed_out else 0)
if argv[:2] == ["debug", "models"]:
    print(json.dumps({"models": [
        {"slug": "gpt-x", "display_name": "GPT X", "visibility": "list",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "ultra"}, {"effort": "high"}]},
        {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide"},
    ]}))
    sys.exit(0)

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

overrides = dict(argv[i + 1].split("=", 1) for i, arg in enumerate(argv) if arg == "-c")
url = json.loads(overrides["mcp_servers.skynet.url"])
token = os.environ[json.loads(overrides["mcp_servers.skynet.bearer_token_env_var"])]
prompt = sys.stdin.read()


def out(event):
    print(json.dumps(event), flush=True)


def message(text):
    out({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}})


async def call(tool):
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = [t.name for t in (await session.list_tools()).tools]
                result = await session.call_tool(tool, {})
                return {"names": names, "text": result.content[0].text}


out({"type": "thread.started", "thread_id": "t"})
out({"type": "turn.started"})
if "MODE:tool" in prompt:
    message("Let me check.")
    out({"type": "item.started", "item": {"id": "c", "type": "mcp_tool_call", "server": "skynet", "tool": "ping"}})
    seen = asyncio.run(call("ping"))
    seen["leaked"] = "OPENROUTER_API_KEY" in os.environ
    seen["cwd"] = os.getcwd()
    seen["token_in_argv"] = token in " ".join(argv)
    message(json.dumps(seen))
    out({"type": "turn.completed", "usage": {}})
elif "MODE:fail" in prompt:
    out({"type": "error", "message": "usage limit reached"})
    out({"type": "turn.failed", "error": {"message": "usage limit reached"}})
    sys.exit(1)
else:
    out({"type": "item.completed", "item": {"id": "r", "type": "reasoning", "text": "hm"}})
    message("Hi")
    out({"type": "turn.completed", "usage": {}})
"""


@pytest.fixture
def fake_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake ``codex`` script as the host CLI.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Points the binary search at the script.

    Returns:
        The script path.
    """
    script = tmp_path / "codex"
    script.write_text(f"#!{sys.executable}\n{_FAKE_CLI}", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(cli_turn, "find_codex", lambda: str(script))
    monkeypatch.setattr(codex_cli, "find_codex", lambda: str(script))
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
    """Run one turn on the fake CLI through the dispatcher.

    Args:
        react: The program double.
        prompt: The turn's prompt; it picks the fake's behavior.
        events: Receives the emitted events.

    Returns:
        The reply.
    """
    return await cli_turn.run_host_cli_turn(
        react, model="codex-cli/gpt-x", effort="high", system_prompt="Be brief.", prompt=prompt, emit=events.append
    )


def test_the_argv_keeps_the_cli_to_the_skynet_tools(tmp_path: Path) -> None:
    """The argv turns off the CLI's own tools, the user's config and web search, and names only Skynet's server.

    Args:
        tmp_path: The turn's work folder.
    """
    argv = codex_argv("codex", "codex-cli/gpt-x", "high", tmp_path, "http://127.0.0.1:1/mcp", 'say "hi"\x7f')
    assert argv[:3] == ["codex", "exec", "--json"]
    assert argv[-1] == "-"
    assert {"--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"} <= set(argv)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--cd") + 1] == str(tmp_path)
    assert argv[argv.index("--model") + 1] == "gpt-x"
    disabled = {argv[i + 1] for i, arg in enumerate(argv) if arg == "--disable"}
    assert {"shell_tool", "unified_exec", "multi_agent", "browser_use", "computer_use", "plugins"} <= disabled
    assert "code_mode_host" not in disabled
    overrides = dict(argv[i + 1].split("=", 1) for i, arg in enumerate(argv) if arg == "-c")
    assert overrides["approval_policy"] == '"never"'
    assert overrides["web_search"] == '"disabled"'
    assert overrides["mcp_servers.skynet.bearer_token_env_var"] == f'"{TOKEN_ENV}"'
    assert overrides["model_reasoning_effort"] == '"high"'
    assert overrides["developer_instructions"] == '"say \\"hi\\"\\u007f"'
    assert "model_reasoning_effort" not in str(codex_argv("c", "codex-cli/m", "ultra", tmp_path, "u", "i"))
    assert is_codex_cli_model(" codex-cli/x")
    assert not is_codex_cli_model("openrouter/openai/gpt-5")
    assert host_cli.is_host_cli_model("codex-cli/x")
    assert host_cli.is_host_cli_model("claude-code/x")
    assert not host_cli.is_host_cli_model("agy/x")


def test_the_stream_parser_shows_the_last_message() -> None:
    """Each message replaces the one before it, a tool call clears it, and the last one is the reply."""
    events: list[dict[str, Any]] = []
    stream = CodexStream(events.append)
    for line in (
        b"not json",
        b'{"type":"thread.started"}',
        b'{"type":"item.completed","item":{"type":"reasoning","text":"t"}}',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"plan"}}',
        b'{"type":"item.started","item":{"type":"mcp_tool_call"}}',
        b'{"type":"item.completed","item":{"type":"mcp_tool_call"}}',
        b'{"type":"item.completed","item":{"type":"agent_message","text":"done"}}',
        b'{"type":"turn.completed","usage":{}}',
    ):
        stream.feed(line)
    assert events == [
        {"event": "reasoning_patch", "data": {"chunk": "t"}},
        {"event": "message_patch", "data": {"chunk": "plan"}},
        {"event": "message_reset", "data": {}},
        {"event": "message_patch", "data": {"chunk": "done"}},
    ]
    assert (stream.reply, stream.error) == ("done", None)
    failed = CodexStream(lambda _event: None)
    failed.feed(b'{"type":"turn.failed","error":{"message":"quota"}}')
    assert (failed.reply, failed.error) == (None, "quota")


def test_the_model_rows_need_a_signed_in_cli(fake_codex: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No CLI or no sign-in gives no rows; a signed-in CLI lists its picker models.

    Args:
        fake_codex: The fake CLI.
        monkeypatch: Removes the binary.
    """
    marker = fake_codex.with_name("codex.signed-out")
    marker.touch()
    assert codex_cli.codex_cli_models() == []
    marker.unlink()
    assert codex_cli.codex_cli_models() == [
        {"value": "codex-cli/gpt-x", "label": "GPT X", "provider": "openai", "reasoning_efforts": ["low", "high"]}
    ]
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    assert codex_cli.codex_cli_models() == []


def test_the_models_fall_back_to_the_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """When ``codex debug models`` fails, the catalog's Codex rows stand in.

    Args:
        monkeypatch: Replaces the probes.
    """
    monkeypatch.setattr(codex_cli, "find_codex", lambda: "/bin/codex")
    monkeypatch.setattr(codex_cli, "codex_signed_in", lambda binary: True)
    monkeypatch.setattr(codex_cli, "_run", lambda binary, *args: subprocess.CompletedProcess(args, 1, "", "boom"))
    rows = codex_cli.codex_cli_models()
    assert rows
    assert all(row["value"].startswith("codex-cli/") and row["reasoning_efforts"] for row in rows)


async def test_a_plain_turn_streams_and_returns_the_reply(fake_codex: Path) -> None:
    """The fake's reasoning and message stream as events, and its last message is the reply."""
    events: list[dict[str, Any]] = []
    assert await _turn(_program(), "hello", events) == "Hi"
    assert events == [
        {"event": "reasoning_patch", "data": {"chunk": "hm"}},
        {"event": "message_patch", "data": {"chunk": "Hi"}},
    ]


async def test_a_failed_turn_raises_the_cli_error(fake_codex: Path) -> None:
    """A failed turn raises with the CLI's own error message."""
    with pytest.raises(ServiceError, match="Codex could not answer: usage limit reached"):
        await _turn(_program(), "MODE:fail", [])


async def test_a_tool_call_runs_the_program_tool_over_mcp(fake_codex: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI calls the program's tool with the env token, in an empty folder, with no provider key.

    Args:
        fake_codex: The fake CLI.
        monkeypatch: Puts a provider key in Skynet's environment.
    """
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    ping = dspy.Tool(func=lambda: "pong", name="ping", desc="p", args={}, arg_types={}, arg_desc={})
    events: list[dict[str, Any]] = []
    seen = json.loads(await _turn(_program(ping), "MODE:tool", events))
    assert (seen["names"], seen["text"]) == (["ping"], "pong")
    assert seen["leaked"] is False
    assert seen["token_in_argv"] is False
    assert Path(seen["cwd"]).name.startswith("skynet-cli-")
    assert {"event": "message_reset", "data": {}} in events
