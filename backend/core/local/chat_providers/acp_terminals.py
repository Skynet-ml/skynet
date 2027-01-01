"""The commands that an ACP agent runs through its client, the protocol's ``terminal/*`` requests.

A port of T3's ``clientTerminals.ts``. Only Devin uses it: it sends shell source in ``command``.
"""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.platform_compat import kill_tree, new_group_kwargs

_MAX_LIVE = 16
_MAX_UNRELEASED = 64
_MAX_RETAINED = 32
_MAX_RETAINED_BYTES = 16 * 1024 * 1024
_DEFAULT_OUTPUT_BYTES = 4 * 1024 * 1024
_MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_DRAIN_SECONDS = 1.0
_STOP_SECONDS = 5.0
_READ_BYTES = 65536


class TerminalError(Exception):
    """A ``terminal/*`` request that failed."""


@dataclass
class _Terminal:
    """One command and what it printed."""

    session_id: str
    proc: asyncio.subprocess.Process
    # The read end of the command's output pipe.
    source: int
    limit: int
    output: bytearray = field(default_factory=bytearray)
    truncated: bool = False
    released: bool = False
    status: dict[str, Any] | None = None
    ended: asyncio.Event = field(default_factory=asyncio.Event)

    def trim(self, count: int) -> int:
        """Drop the oldest output.

        Args:
            count: The most bytes to drop.

        Returns:
            The bytes that it dropped.
        """
        dropped = min(count, len(self.output))
        if dropped > 0:
            del self.output[:dropped]
            self.truncated = True
        return dropped

    def text(self) -> str:
        """Return the kept output.

        Returns:
            The text. A cut output starts at a whole character.
        """
        start = 0
        if self.truncated:
            while start < len(self.output) and self.output[start] & 0b1100_0000 == 0b1000_0000:
                start += 1
        return self.output[start:].decode(errors="replace")


class AcpTerminals:
    """The terminals of one agent process."""

    def __init__(self, cwd: Path, env: Mapping[str, str]) -> None:
        """Bind the terminals to the chat.

        Args:
            cwd: The folder of a command that names none.
            env: The agent's own environment.
        """
        self._cwd = cwd
        self._env = dict(env)
        self._terminals: dict[str, _Terminal] = {}
        self._count = 0
        self._closed = False
        self._tasks: set[asyncio.Task[None]] = set()
        # Two requests at the same time must not both pass the limits.
        self._creating = asyncio.Lock()

    async def handle(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Answer one ``terminal/*`` request.

        Args:
            method: The request method.
            params: Its params.

        Returns:
            The result.

        Raises:
            TerminalError: When the method or the terminal is unknown, a limit is reached or the command cannot start.
        """
        if method == "terminal/create":
            return await self._create(params)
        terminal_id = str(params.get("terminalId"))
        terminal = self._terminals.get(terminal_id)
        if terminal is None or terminal.released or terminal.session_id != str(params.get("sessionId")):
            raise TerminalError(f"ACP {method} received an unknown terminal ID '{terminal_id}'.")
        if method == "terminal/output":
            result: dict[str, Any] = {"output": terminal.text(), "truncated": terminal.truncated}
            return result if terminal.status is None else {**result, "exitStatus": terminal.status}
        if method == "terminal/wait_for_exit":
            await terminal.ended.wait()
            return terminal.status or {}
        if method == "terminal/kill":
            await stop_cli(terminal.proc, _STOP_SECONDS)
            return {}
        if method == "terminal/release":
            terminal.released = True
            await stop_cli(terminal.proc, _STOP_SECONDS)
            await terminal.ended.wait()
            self._prune()
            return {}
        raise TerminalError(f"{method} is not supported")

    def snapshot(self, terminal_id: str) -> str | None:
        """Return what a terminal printed, also after its release.

        Args:
            terminal_id: The terminal.

        Returns:
            The output, or ``None`` for an unknown terminal.
        """
        terminal = self._terminals.get(terminal_id)
        return terminal.text() if terminal is not None else None

    async def close(self) -> None:
        """Stop every command and what it left in the background."""
        # A command that starts now would outlive the chat.
        self._closed = True
        async with self._creating:
            terminals = list(self._terminals.values())
            await asyncio.gather(*(stop_cli(terminal.proc, _STOP_SECONDS) for terminal in terminals))
            for terminal in terminals:
                terminal.released = True
                kill_tree(terminal.proc)
        if self._tasks:
            # A process that left the group can hold a pipe open after the kill.
            _done, late = await asyncio.wait(self._tasks, timeout=_DRAIN_SECONDS)
            for task in late:
                task.cancel()

    async def _create(self, params: dict[str, Any]) -> dict[str, Any]:
        """Start a command.

        Args:
            params: The ``terminal/create`` params.

        Returns:
            The terminal's id.

        Raises:
            TerminalError: When a limit is reached or the command cannot start.
        """
        async with self._creating:
            if self._closed:
                raise TerminalError("The chat ended.")
            unreleased = [terminal for terminal in self._terminals.values() if not terminal.released]
            if len(unreleased) >= _MAX_UNRELEASED:
                raise TerminalError(
                    f"ACP terminal/create exceeded the limit of {_MAX_UNRELEASED} unreleased terminals."
                )
            if sum(terminal.status is None for terminal in unreleased) >= _MAX_LIVE:
                raise TerminalError(f"ACP terminal/create exceeded the limit of {_MAX_LIVE} concurrent terminals.")
            command = str(params.get("command") or "")
            args = [str(arg) for arg in params.get("args") or []]
            variables = {str(item["name"]): str(item["value"]) for item in params.get("env") or []}
            limit = params.get("outputByteLimit")
            # ``Process.wait`` waits for the process's own pipes too, and a background child can hold them open.
            source, sink = os.pipe()
            try:
                proc = await asyncio.create_subprocess_exec(
                    *([command, *args] if args else ["/bin/sh", "-c", command]),
                    cwd=str(params.get("cwd") or self._cwd),
                    env={**self._env, **variables},
                    # The protocol cannot write to a command, so a pipe would leave a reader waiting for ever.
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=sink,
                    stderr=sink,
                    **new_group_kwargs(),
                )
            except BaseException as exc:
                os.close(source)
                if not isinstance(exc, (OSError, ValueError)):
                    raise
                raise TerminalError(f"Could not start terminal command '{command}'.") from exc
            finally:
                os.close(sink)
            record_cli(proc)
            self._count += 1
            terminal_id = f"skynet-term-{self._count}"
            terminal = _Terminal(
                str(params.get("sessionId")),
                proc,
                source,
                min(limit, _MAX_OUTPUT_BYTES) if isinstance(limit, int) and limit >= 0 else _DEFAULT_OUTPUT_BYTES,
            )
            self._terminals[terminal_id] = terminal
        task = asyncio.create_task(self._watch(terminal))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"terminalId": terminal_id}

    async def _watch(self, terminal: _Terminal) -> None:
        """Keep the output of a command and record its exit.

        Args:
            terminal: The terminal.
        """
        reader = asyncio.create_task(self._read(terminal))
        try:
            code = await terminal.proc.wait()
            # A background child can hold the pipe open for as long as it runs.
            await asyncio.wait({reader}, timeout=_DRAIN_SECONDS)
            terminal.status = (
                {"exitCode": code, "signal": None}
                if code >= 0
                else {"exitCode": None, "signal": signal.Signals(-code).name}
            )
            terminal.ended.set()
            await reader
        finally:
            reader.cancel()

    async def _read(self, terminal: _Terminal) -> None:
        """Append what a command prints, inside its own limit and the limit of all terminals.

        Args:
            terminal: The terminal.
        """
        reader = asyncio.StreamReader()
        transport, _protocol = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(terminal.source, "rb", 0)
        )
        try:
            await self._keep(terminal, reader)
        finally:
            transport.close()

    async def _keep(self, terminal: _Terminal, reader: asyncio.StreamReader) -> None:
        """Read the output until the pipe closes.

        Args:
            terminal: The terminal.
            reader: Its output.
        """
        while chunk := await reader.read(_READ_BYTES):
            terminal.output += chunk
            terminal.trim(len(terminal.output) - terminal.limit)
            excess = sum(len(other.output) for other in self._terminals.values()) - _MAX_RETAINED_BYTES
            # Only an unreleased terminal can still answer ``terminal/output``, so the released ones go first.
            for other in sorted(self._terminals.values(), key=lambda item: not item.released):
                if excess <= 0:
                    break
                excess -= other.trim(excess)

    def _prune(self) -> None:
        """Forget the oldest released terminals."""
        released = [terminal_id for terminal_id, terminal in self._terminals.items() if terminal.released]
        for terminal_id in released[:-_MAX_RETAINED]:
            del self._terminals[terminal_id]
