"""Run one chat turn on a host coding CLI, with the program's tools over MCP (SKY-1286).

The Mac app can run a turn on the user's own ``claude`` or ``codex`` CLI. The CLI owns
the model and the loop, and pays for them through its own sign-in. Skynet
makes no model call for the turn, so nothing is metered.

* **Tools.** A per-turn loopback MCP server (Streamable HTTP, a random
  bearer token) serves the program's tools, ``submit`` left out. Each call
  runs the program's own tool object, so approvals, ``tool_start`` /
  ``tool_end`` events and wizard writes are unchanged. The global ``/mcp``
  mount is not used: it has no approval wrappers.
* **Process.** The CLI runs in an empty temporary folder, with an
  allow-listed environment, in its own process group. A stop or a dropped
  stream kills the group.
* **Reply.** The CLI's final reply text is the reply. Steering is not
  supported: a steer waits for the next turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import signal
import socket
import tempfile
import threading
from collections import deque
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import uvicorn
from dspy.adapters.base import _tool_result_content
from dspy.utils.exceptions import format_error_for_lm
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.types import Receive, Scope, Send

from ...config import settings
from ...exceptions import ServiceError
from ...local.claude_code import ClaudeStream, claude_argv, claude_env, find_claude, mcp_config, stdin_message
from ...local.cli_login_folders import claude_login_token
from ...local.codex_cli import CodexStream, codex_argv, codex_env, find_codex, is_codex_cli_model
from .agent_program import SUBMIT_TOOL, AgentProgram
from .pi_bridge import _TURN_STOP, _LoopbackServer
from .pi_react import _in_thread

logger = logging.getLogger(__name__)

_STDOUT_LIMIT = 64 * 1024 * 1024
_STOP_GRACE_SECONDS = 3.0
_STDERR_TAIL_LINES = 20


class _ToolServer:
    """The per-turn MCP server over a program's tools."""

    def __init__(self, react: AgentProgram, token: str) -> None:
        """Bind the server to one turn.

        Args:
            react: The turn's program.
            token: The bearer token the CLI must send.
        """
        self._token = token
        self._tools = {name: tool for name, tool in react.tools.items() if name != SUBMIT_TOOL}
        self._lock = asyncio.Lock()
        self.stop = threading.Event()
        self._stops = (*_TURN_STOP.get(), self.stop)
        server: Server = Server("skynet")
        server.list_tools()(self._list_tools)
        server.call_tool(validate_input=False)(self._call_tool)
        self.manager = StreamableHTTPSessionManager(server, stateless=True)

    async def _list_tools(self) -> list[types.Tool]:
        """List the program's tools as the model sees them.

        Returns:
            One MCP tool per program tool.
        """
        specs = [tool.format_as_litellm_function_call()["function"] for tool in self._tools.values()]
        return [
            types.Tool(
                name=spec["name"],
                description=spec.get("description") or "",
                inputSchema=spec.get("parameters") or {"type": "object", "properties": {}},
            )
            for spec in specs
        ]

    async def _call_tool(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        """Run one tool call with the program's own tool object.

        Calls run one at a time, as on the Pi loop: the approval wrappers
        expect one pending call per turn.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The result text, marked as an error when the call failed.
        """
        _TURN_STOP.set(self._stops)
        async with self._lock:
            tool = self._tools.get(name)
            if tool is None:
                # A bare "Unknown tool" left the agent claiming the action happened anyway (SKY-745).
                return _result(f"Unknown tool: {name}. You can call: {', '.join(self._tools)}.", is_error=True)
            try:
                # Gated tools block on the event loop for approvals, so they run off it.
                value = await _in_thread(tool, args)
            except Exception as error:
                return _result(
                    f"Execution error in {name}: {format_error_for_lm(error, traceback_frames=5)}", is_error=True
                )
            return _result(_tool_result_content(value))

    async def asgi(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the bearer token, then hand the request to the MCP transport.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http":
            return
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        if not secrets.compare_digest(header, f"Bearer {self._token}"):
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await self.manager.handle_request(scope, receive, send)


def _result(text: str, *, is_error: bool = False) -> types.CallToolResult:
    """Wrap a tool's text as an MCP result.

    Args:
        text: The result text.
        is_error: Whether the call failed.

    Returns:
        The result.
    """
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], isError=is_error)


@contextlib.asynccontextmanager
async def _serve(tools: _ToolServer) -> AsyncGenerator[str]:
    """Serve the turn's MCP server on an ephemeral loopback port for the block's duration.

    Args:
        tools: The turn's server.

    Yields:
        The MCP endpoint URL.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    # A bound method reads as an ASGI2 app to uvicorn's guess, so the interface is set.
    config = uvicorn.Config(
        tools.asgi, interface="asgi3", lifespan="off", log_config=None, access_log=False, log_level="warning"
    )
    server = _LoopbackServer(config)
    try:
        async with tools.manager.run():
            task = asyncio.ensure_future(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        task.result()
                        raise ServiceError("The tool server for the CLI turn stopped before it started.")
                    await asyncio.sleep(0.01)
                yield f"http://127.0.0.1:{port}/mcp"
            finally:
                # A tool thread does not stop on a cancel; it sees this through ``turn_stopped``.
                tools.stop.set()
                server.should_exit = True
                server.force_exit = True
                with contextlib.suppress(Exception):
                    await task
    finally:
        sock.close()


async def _kill_group(proc: asyncio.subprocess.Process) -> None:
    """End the CLI and every process it started.

    Args:
        proc: The CLI process; it leads its own process group.
    """
    if proc.returncode is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), _STOP_GRACE_SECONDS)
            return
        except TimeoutError:
            continue


async def _write_prompt(stdin: asyncio.StreamWriter | None, data: bytes) -> None:
    """Send the prompt on stdin and close it, so the CLI runs one turn.

    Args:
        stdin: The CLI's stdin.
        data: The turn's user message, in the CLI's input format.
    """
    if stdin is None:
        return
    # A CLI that exits before it reads the prompt closes the pipe; its own error is the useful one.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stdin.write(data)
        await stdin.drain()
    stdin.close()


async def _read_tail(source: asyncio.StreamReader | None, tail: deque[str]) -> None:
    """Keep the last lines of a stream for the error message.

    Args:
        source: The CLI's stderr.
        tail: The bounded line buffer.
    """
    if source is None:
        return
    async for line in source:
        tail.append(line.decode(errors="replace").rstrip())


def turn_prompt(history: list[dict], fields: dict[str, Any]) -> str:
    """Write the turn's user message: the earlier turns, then the turn's input fields.

    The CLI keeps no session, so each turn carries the conversation so far.

    Args:
        history: Earlier ``{role, content}`` turns, oldest first.
        fields: The turn's inputs by name, the user's message last.

    Returns:
        The prompt text.
    """
    parts = []
    if turns := "\n\n".join(f"{turn['role']}: {turn.get('content') or ''}" for turn in history):
        parts.append(f"<conversation>\n{turns}\n</conversation>")
    parts += [f"<{name}>\n{value}\n</{name}>" for name, value in fields.items()]
    return "\n\n".join(parts)


async def _run_cli(
    argv: list[str], env: dict[str, str], workdir: Path, data: bytes, stream: ClaudeStream | CodexStream
) -> tuple[int | None, str]:
    """Run the CLI process for one turn and feed its stdout to the parser.

    Args:
        argv: The CLI's argv.
        env: The CLI's environment.
        workdir: The turn's empty work folder.
        data: The prompt for stdin.
        stream: The CLI's stdout parser.

    Returns:
        The exit code and the last lines of stderr.
    """
    stderr: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=workdir,
        env=env,
        start_new_session=True,
        limit=_STDOUT_LIMIT,
    )
    stderr_task = asyncio.create_task(_read_tail(proc.stderr, stderr))
    try:
        await _write_prompt(proc.stdin, data)
        if proc.stdout is not None:
            async for line in proc.stdout:
                stream.feed(line)
        await proc.wait()
        # The last stderr lines can arrive after the exit; a child that keeps stderr open must not hold the turn.
        await asyncio.wait({stderr_task}, timeout=_STOP_GRACE_SECONDS)
    finally:
        await _kill_group(proc)
        stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stderr_task
    return proc.returncode, "\n".join(stderr)


def _reply(name: str, stream: ClaudeStream | CodexStream, returncode: int | None, stderr: str) -> str:
    """Return the turn's reply, or raise the CLI's error.

    Args:
        name: The CLI's product name, for the message.
        stream: The CLI's stdout parser after the run.
        returncode: The CLI's exit code.
        stderr: The last lines of stderr.

    Returns:
        The reply.

    Raises:
        ServiceError: When the CLI ended with no reply.
    """
    if stream.reply is not None:
        return stream.reply
    detail = stream.error or stderr or f"exit code {returncode}"
    logger.warning("%s turn failed: %s", name, detail)
    raise ServiceError(f"{name} could not answer: {detail}")


async def run_claude_code_turn(
    react: AgentProgram,
    *,
    model: str,
    effort: str | None,
    system_prompt: str,
    prompt: str,
    emit: Callable[[dict], None],
) -> str:
    """Run one turn on the host ``claude`` CLI with the program's tools.

    Args:
        react: The turn's program; its tools are served, ``submit`` left out.
        model: The composer pick, ``claude-code/<model>``.
        effort: The composer's effort, or ``None`` for the CLI's default.
        system_prompt: The program's instructions.
        prompt: The turn's user message, from :func:`turn_prompt`.
        emit: The SSE emitter.

    Returns:
        The CLI's final reply.

    Raises:
        ServiceError: When the CLI is missing, fails, or ends with no reply.
    """
    binary = await asyncio.to_thread(find_claude)
    if binary is None:
        raise ServiceError("Claude Code is not installed on this Mac.")
    token = secrets.token_urlsafe(32)
    tools = _ToolServer(react, token)
    stream = ClaudeStream(emit)
    with tempfile.TemporaryDirectory(prefix="skynet-cli-") as folder:
        root = Path(folder)
        workdir = root / "work"
        workdir.mkdir()
        config_file = root / "mcp.json"
        prompt_file = root / "system.md"
        prompt_file.write_text(system_prompt, encoding="utf-8")
        async with _serve(tools) as url:
            # The config holds the turn's token; the temporary folder is readable by this user only.
            config_file.write_text(json.dumps(mcp_config(url, token)), encoding="utf-8")
            argv = claude_argv(binary, model, effort, config_file, prompt_file)
            env = claude_env()
            # The plan-use read uses the account signed in to Skynet; the chat must use the same one.
            if login_token := await asyncio.to_thread(claude_login_token, settings):
                env["CLAUDE_CODE_OAUTH_TOKEN"] = login_token
            returncode, stderr = await _run_cli(argv, env, workdir, stdin_message(prompt), stream)
    return _reply("Claude Code", stream, returncode, stderr)


async def run_codex_turn(
    react: AgentProgram,
    *,
    model: str,
    effort: str | None,
    system_prompt: str,
    prompt: str,
    emit: Callable[[dict], None],
) -> str:
    """Run one turn on the host ``codex`` CLI with the program's tools.

    Args:
        react: The turn's program; its tools are served, ``submit`` left out.
        model: The composer pick, ``codex-cli/<model>``.
        effort: The composer's effort, or ``None`` for the CLI's default.
        system_prompt: The program's instructions.
        prompt: The turn's user message, from :func:`turn_prompt`.
        emit: The SSE emitter.

    Returns:
        The CLI's final reply.

    Raises:
        ServiceError: When the CLI is missing, fails, or ends with no reply.
    """
    binary = await asyncio.to_thread(find_codex)
    if binary is None:
        raise ServiceError("Codex is not installed on this Mac.")
    token = secrets.token_urlsafe(32)
    tools = _ToolServer(react, token)
    stream = CodexStream(emit)
    with tempfile.TemporaryDirectory(prefix="skynet-cli-") as folder:
        workdir = Path(folder)
        async with _serve(tools) as url:
            argv = codex_argv(binary, model, effort, workdir, url, system_prompt)
            returncode, stderr = await _run_cli(argv, codex_env(token), workdir, prompt.encode(), stream)
    return _reply("Codex", stream, returncode, stderr)


async def run_host_cli_turn(
    react: AgentProgram,
    *,
    model: str,
    effort: str | None,
    system_prompt: str,
    prompt: str,
    emit: Callable[[dict], None],
) -> str:
    """Run one turn on the host CLI that the composer pick names.

    Args:
        react: The turn's program.
        model: The composer pick, ``claude-code/<model>`` or ``codex-cli/<model>``.
        effort: The composer's effort, or ``None`` for the CLI's default.
        system_prompt: The program's instructions.
        prompt: The turn's user message, from :func:`turn_prompt`.
        emit: The SSE emitter.

    Returns:
        The CLI's final reply.
    """
    run = run_codex_turn if is_codex_cli_model(model) else run_claude_code_turn
    return await run(react, model=model, effort=effort, system_prompt=system_prompt, prompt=prompt, emit=emit)
