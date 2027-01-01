"""The engine's own shell in the Terminal tab of an engine's chat.

The tab and the agent's terminal tools use one table of shells (:mod:`core.local.app_terminal`). For a chat of the
engine an entry of that table is a view of the engine's terminal: the engine starts the shell, in the chat's folder and
with its own environment, and keeps the output. So the shell outlives the view, and a new view shows the old output.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from concurrent.futures import Future, wait
from typing import Any, Literal

from ...config import settings
from .. import app_terminal
from .client import T3Client, T3EngineError
from .engine import get_engine
from .tools import get_chat_tools
from .turns import ChatBusyError, chat_summary, engine_started

_CLOSE_SECONDS = 5.0
_OPEN_SECONDS = 20.0
# The engine looks for a running command once a second, so a line counts as running until it looked.
_ACTIVITY_SECONDS = 1.5


class EngineOffError(OSError):
    """The chat is the engine's, and the engine does not run. Skynet starts no shell of its own for it."""


class EngineTerminal(app_terminal.AppTerminal):
    """A view of one terminal of the engine."""

    engine = True

    def __init__(
        self,
        shell_key: str,
        loop: asyncio.AbstractEventLoop,
        opened_by: Literal["agent", "user"] = "user",
        *,
        stop_on_settle: bool = False,
    ) -> None:
        """Set up the view and open the engine's terminal.

        Args:
            shell_key: The shell's key (:func:`app_terminal.key`).
            loop: The event loop that runs the engine's client.
            opened_by: Who started the shell.
            stop_on_settle: Let the engine close this shell when the chat becomes done.
        """
        super().__init__(opened_by)
        chat_id, _, tab = shell_key.partition("#")
        self._target = {"chatId": chat_id, "terminalId": f"term-{int(tab or 0) + 1}"}
        # Only a true value goes out: a new view of the shell must not turn the setting off.
        self._options = {**self._target, **({"stopOnSettle": True} if stop_on_settle else {})}
        self._loop = loop
        self._calls: asyncio.Queue[tuple[Any, ...]] = asyncio.Queue()
        self._busy = False
        self._program: str | None = None
        # A command can run already. The engine tells it a moment after the view opens.
        self._entered = time.monotonic()
        self._opened = asyncio.Event()
        self._closed = False
        # The loop keeps only a weak reference to a task, so the view holds it.
        self._task: Future[None] = asyncio.run_coroutine_threadsafe(self._follow(), self._loop)

    async def opened(self) -> None:
        """Wait until the engine's terminal is open.

        Raises:
            OSError: The engine did not open it.
        """
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._opened.wait(), _OPEN_SECONDS)
        if not self._opened.is_set() or self.status != "running":
            raise OSError("The engine did not open the terminal.")

    async def _follow(self) -> None:
        """Copy the engine's output until the shell ends or the engine stops."""
        code, ended = 1, False
        try:
            client = get_engine().client()
            size = {"columns": self.columns, "rows": self.rows}
            async with client.open_session("terminal", "open", {**self._options, **size}) as lines:
                first = await anext(lines)
                sender = asyncio.create_task(self._send(client, first["id"]))
                self._opened.set()
                try:
                    async for line in lines:
                        value = line["value"]
                        if value["type"] == "data":
                            self.feed(value["data"].encode(errors="replace"))
                        elif value["type"] == "activity":
                            self._busy = value["running"]
                            self._program = value.get("command")
                        else:
                            code, ended = value["code"] or 0, True
                            return
                finally:
                    sender.cancel()
        except (T3EngineError, StopAsyncIteration):
            # The next open makes a new view.
            pass
        finally:
            self.lost = not (ended or self._closed)
            self._record_exit(code)
            self._opened.set()

    async def _send(self, client: T3Client, session_id: str) -> None:
        """Send the keys, the sizes and the close in their order.

        Args:
            client: The engine's client.
            session_id: The open terminal.
        """
        while True:
            method, *args = await self._calls.get()
            # The end of the output tells that the terminal is gone.
            with contextlib.suppress(T3EngineError):
                await client.call_session(session_id, method, *args)

    def _call(self, method: str, *args: Any) -> None:
        """Queue a call for the engine, from any thread.

        Args:
            method: The method of the open terminal.
            *args: Its arguments.
        """
        if self.status == "running" and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._calls.put_nowait, (method, *args))

    def write(self, data: str) -> None:
        """Send keys to the shell while it runs.

        Args:
            data: The keys.
        """
        if not data:
            return
        if "\r" in data:
            self._entered = time.monotonic()
        self._call("write", data)

    def resize(self, columns: int, rows: int) -> None:
        """Give the shell a new size.

        Args:
            columns: The width in cells.
            rows: The height in cells.
        """
        self.columns, self.rows = columns, rows
        self._call("resize", columns, rows)

    def clear(self) -> None:
        """Drop the kept output here and in the engine. The shell runs on."""
        super().clear()
        self._call("clear")

    def foreground_busy(self) -> bool:
        """Tell whether a command runs in the shell.

        Returns:
            What the engine saw last.
        """
        return self.status == "running" and (self._busy or time.monotonic() - self._entered < _ACTIVITY_SECONDS)

    def running_program(self) -> tuple[bool, str | None]:
        """Tell whether a program runs in the shell, for the question before the user closes it.

        Returns:
            What the engine saw last. A view that just opened does not count as busy here.
        """
        running = self.status == "running" and self._busy
        return running, self._program if running else None

    def kill(self) -> None:
        """End the engine's shell and delete its output."""
        self._closed = True
        self._call("close")
        with contextlib.suppress(RuntimeError):
            if asyncio.get_running_loop() is self._loop:
                # The loop itself must send the close, so nothing can wait here.
                return
        if not self._loop.is_closed():
            wait([self._task], _CLOSE_SECONDS)

    def leave(self) -> None:
        """End only the view. The engine ends its own shells."""
        if not self._loop.is_closed():
            self._task.cancel()


async def is_engine_chat(chat_id: str) -> bool:
    """Tell whether the Terminal tab of a chat shows the engine's shell.

    Args:
        chat_id: The chat.

    Returns:
        The answer. A chat that only the engine knows, for example an imported one, counts while the engine runs.

    Raises:
        EngineOffError: The chat is the engine's, and the engine does not run.
    """
    if not settings.local_state_dir:
        return False
    if not get_chat_tools().knows(chat_id):
        return await chat_summary(chat_id) is not None
    with contextlib.suppress(ChatBusyError):
        await engine_started()
    if get_engine().status()["state"] != "ready":
        raise EngineOffError("The chat engine does not run.")
    return True
