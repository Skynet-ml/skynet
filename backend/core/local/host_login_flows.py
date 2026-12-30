"""A small JSON-RPC client on the pipes of a CLI that Skynet starts for one short task, such as a sign-out.

Ported from T3 Code (``CodexCliAuth.ts``, ``CopilotAuth.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from typing import Any

from core.local.claude_code import cli_argv
from core.platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs

_STREAM_LIMIT = 16 * 1024 * 1024
_STOP_SECONDS = 3.0
_REQUEST_SECONDS = 30.0


class FlowError(Exception):
    """A sign-in that ended badly; ``reason`` is a stable code for the wizard."""

    def __init__(self, reason: str) -> None:
        """Keep the reason.

        Args:
            reason: The code. It holds no text of the CLI, which can name an account.
        """
        super().__init__(reason)
        self.reason = reason


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """End a CLI and all that it started: ask first, then force.

    Args:
        proc: A process that started with ``new_group_kwargs``.
    """
    if proc.returncode is None and not IS_WINDOWS:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), _STOP_SECONDS)
    # The CLI can end before a process that it started.
    await asyncio.to_thread(kill_tree, proc)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), _STOP_SECONDS)


async def _spawn(argv: list[str], env: dict[str, str], folder: str) -> asyncio.subprocess.Process:
    """Start a CLI on pipes.

    Args:
        argv: The program and its arguments.
        env: The environment.
        folder: The start folder.

    Returns:
        The process.

    Raises:
        FlowError: ``start_failed`` when the program cannot start.
    """
    try:
        return await asyncio.create_subprocess_exec(
            *cli_argv(argv[0]),
            *argv[1:],
            cwd=folder,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=_STREAM_LIMIT,
            **new_group_kwargs(),
        )
    except OSError as exc:
        raise FlowError("start_failed") from exc


class _RpcError(Exception):
    """A refused request, or a CLI that ended. The text stays in this module."""


class _Rpc:
    """A small JSON-RPC client on a CLI's stdin and stdout."""

    def __init__(self, proc: asyncio.subprocess.Process, framed: bool) -> None:
        """Read the CLI's answers from now on.

        Args:
            proc: The CLI.
            framed: Whether a ``Content-Length`` header is before each message; else each message is one line.
        """
        self._proc = proc
        self._framed = framed
        self._next = 0
        self._waiting: dict[Any, asyncio.Future[Any]] = {}
        # ``None`` means that the CLI ended.
        self.notices: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._ended = False
        self._reader = asyncio.create_task(self._read())

    async def _message(self) -> bytes:
        """Read the bytes of one message.

        Returns:
            The JSON text; empty at the end of the stream.
        """
        assert self._proc.stdout is not None
        if not self._framed:
            return await self._proc.stdout.readline()
        length = 0
        while True:
            line = await self._proc.stdout.readline()
            if not line:
                return b""
            name, _, value = line.decode("ascii", "replace").partition(":")
            if name.strip().lower() == "content-length":
                length = int(value)
            elif not line.strip():
                if not 0 < length <= _STREAM_LIMIT:
                    raise ValueError("bad frame")
                return await self._proc.stdout.readexactly(length)

    async def _read(self) -> None:
        """Give each answer to its request until the CLI ends."""
        try:
            while data := await self._message():
                try:
                    message = json.loads(data)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await self._take(message)
        except (ValueError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._ended = True
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(_RpcError("the CLI ended"))
            self.notices.put_nowait(None)

    async def _take(self, message: dict[str, Any]) -> None:
        """Handle one message of the CLI.

        Args:
            message: The answer, notice or request.
        """
        if "method" in message:
            if "id" in message:
                # A sign-in needs none of the things that a CLI can ask of its app.
                refusal = {"code": -32601, "message": "Not supported"}
                with contextlib.suppress(_RpcError):
                    await self._send({"id": message["id"], "error": refusal})
            else:
                self.notices.put_nowait(message)
            return
        future = self._waiting.get(message.get("id"))
        if future is None or future.done():
            return
        if message.get("error"):
            error = message["error"]
            future.set_exception(_RpcError(str(error.get("message") if isinstance(error, dict) else error)))
        else:
            future.set_result(message.get("result"))

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one message.

        Args:
            message: The message without the protocol version.

        Raises:
            _RpcError: When the CLI ended.
        """
        data = json.dumps({"jsonrpc": "2.0", **message}).encode()
        frame = b"Content-Length: %d\r\n\r\n%s" % (len(data), data) if self._framed else data + b"\n"
        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(frame)
            await self._proc.stdin.drain()
        except (OSError, RuntimeError) as exc:
            raise _RpcError("the CLI ended") from exc

    async def notify(self, method: str) -> None:
        """Send a notice.

        Args:
            method: Its name.
        """
        await self._send({"method": method})

    async def request(self, method: str, params: dict[str, Any], seconds: float | None = _REQUEST_SECONDS) -> Any:
        """Send a request and wait for its answer.

        Args:
            method: Its name.
            params: Its parameters.
            seconds: How long to wait, or ``None`` for a request that waits for the user.

        Returns:
            The result.

        Raises:
            _RpcError: When the CLI refuses, ends, or does not answer in time.
        """
        if self._ended:
            raise _RpcError("the CLI ended")
        self._next += 1
        number = self._next
        future = self._waiting[number] = asyncio.get_running_loop().create_future()
        try:
            await self._send({"id": number, "method": method, "params": params})
            return await asyncio.wait_for(future, seconds)
        except TimeoutError as exc:
            raise _RpcError("no answer in time") from exc
        finally:
            del self._waiting[number]
            # The reader can end this future after the send failed, and nobody reads it then.
            if future.done() and not future.cancelled():
                future.exception()

    async def close(self) -> None:
        """Stop the reader."""
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)
