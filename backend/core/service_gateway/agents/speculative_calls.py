"""Start safe reads while the model still writes the call (early tool calls).

A turn holds one :class:`EarlyCalls`. A source that sees a call before it is
finished asks for a guess: the streamed arguments of a normal call, the partial
script of code mode, or the partial arguments that a host CLI reports. The real
call then takes the held result when its name and arguments are the same. When
no guess fits, the call runs as it does without this module.

* **Allowed tools.** Only :data:`EARLY_TOOLS`. A tool that nobody checked is
  not in it.
* **Same checks.** A guess runs the turn's own tool object, so every check of a
  real call runs. A call that would ask the user or the auto-review stops there
  (:func:`guessing`), and the real call asks as usual.
* **No old results.** Every real call that is not a plain read ends all held
  guesses, and no guess starts or is used while such a call runs.
* **Shown once.** The events of a guess wait in the guess
  (:func:`early_events`). The real call sends them. An unused guess sends nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Generator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .pi_bridge import joined_turn_stop, turn_stopped
from .read_only_tools import READ_ONLY_TOOLS

logger = logging.getLogger(__name__)

# Free reads of data that changes only through the turn's own tools, or not at all. Left out of
# READ_ONLY_TOOLS on purpose: GitHub searches (small quota of the user's token), the public search
# (paid embedding), the terminal, wallet, job, run and analytics reads (they change outside the
# turn), artifacts (background work can write them), secrets (private), settings and mods (they can
# reach other services), and GitHub reads (a branch, tag or release can move with no sign here).
EARLY_TOOLS = READ_ONLY_TOOLS & {
    "blackbox_engines_blackbox_engines_get",
    "get_registry_snapshot_registry_get",
    "list_models_for_agent",
    "list_repo_folder",
    "list_sample_datasets_datasets_samples_get",
    "list_scratch_files",
    "list_settings",
    "optimizer_catalog_optimizers_get",
    "read_repo_file",
    "read_scratch_file",
    "search_docs",
}
MAX_RUNNING = 8
MAX_PER_TURN = 64
# A last limit: a read of a file on disk also checks that the file did not change (repo_browser.py).
MAX_AGE_SECONDS = 30.0
_CLOSE_WAIT_SECONDS = 1.0
_STOP_POLL_SECONDS = 0.25


@dataclass(eq=False)
class Guess:
    """One early call and what it holds back until a real call takes it."""

    name: str
    args: dict[str, Any]
    epoch: int
    stop: threading.Event = field(default_factory=threading.Event)
    events: list[tuple[Callable[[dict[str, Any]], None], dict[str, Any]]] = field(default_factory=list)
    commits: list[Callable[[], bool]] = field(default_factory=list)
    # Set when the tool starts; a guess can wait for a free place first.
    started: float | None = None
    taken: bool = False
    task: asyncio.Task[Any] = field(init=False)

    def failed(self) -> bool:
        """Report whether the call failed, so that the real call must run and show its own error.

        Returns:
            True for a call that was cancelled, raised, or ended with an error.
        """
        if self.task.cancelled() or self.task.exception() is not None:
            return True
        value = self.task.result()
        return (isinstance(value, dict) and bool(value.get("error"))) or any(
            event.get("event") == "tool_end" and event["data"].get("status") == "error" for _, event in self.events
        )

    def cancel(self) -> None:
        """Stop the call; its thread sees the stop as it sees a turn stop."""
        self.stop.set()
        self.task.cancel()


_GUESS: ContextVar[Guess | None] = ContextVar("early_call_guess", default=None)


def guessing() -> bool:
    """Report whether the current tool call is a guess.

    Returns:
        True inside a guess, so the tool must not ask the user anything.
    """
    return _GUESS.get() is not None


def on_use(commit: Callable[[], bool]) -> bool:
    """Hold back a side effect of a guess until a real call takes it.

    Args:
        commit: Applies the effect in the real call's context. It returns
            ``False`` when the real call must run by itself.

    Returns:
        ``False`` when the current call is not a guess, so the caller applies
        the effect now.
    """
    guess = _GUESS.get()
    if guess is None:
        return False
    guess.commits.append(commit)
    return True


def early_events(emit: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """Wrap a turn's emitter so that the events of a guess wait for the real call.

    Args:
        emit: The turn's emitter.

    Returns:
        The wrapped emitter.
    """

    def held(event: dict[str, Any]) -> None:
        """Send one event, or keep it with the guess that made it.

        Args:
            event: The stream event.
        """
        guess = _GUESS.get()
        if guess is None:
            emit(event)
        else:
            guess.events.append((emit, event))

    return held


class EarlyCalls:
    """The guesses of one turn."""

    def __init__(self, run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]], tools: Collection[str]) -> None:
        """Bind the store to a turn's tools.

        Args:
            run_tool: Runs one of the turn's tools off the event loop, in the caller's context.
            tools: The names of the turn's tools.
        """
        self.names = EARLY_TOOLS & set(tools)
        self._run_tool = run_tool
        self._guesses: dict[str, dict[str, list[Guess]]] = {}
        self._slots = asyncio.Semaphore(MAX_RUNNING)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._epoch = 0
        self._writers = 0
        self._closed = False
        self.started = 0
        self.hits = 0
        self.wasted = 0

    def guess(self, scope: str, name: str, args: dict[str, Any], nth: int | None = None) -> Guess | None:
        """Start a call early, unless a rule or a limit is against it.

        Args:
            scope: The source of the call. Only a real call of the same source takes the guess.
            name: The tool.
            args: Its complete arguments.
            nth: The call's place among equal calls, for a source that can
                see the same call again. That call gets its first guess back.

        Returns:
            The guess, or ``None``.
        """
        held = self._guesses.setdefault(scope, {}).setdefault(_key(name, args), [])
        if nth is not None and nth < len(held):
            return held[nth]
        if self._closed or self._writers or name not in self.names or self.started >= MAX_PER_TURN:
            return None
        guess = Guess(name=name, args=args, epoch=self._epoch)
        guess.task = asyncio.ensure_future(self._work(guess))
        self._tasks.add(guess.task)
        guess.task.add_done_callback(self._ended)
        held.append(guess)
        self.started += 1
        return guess

    def _ended(self, task: asyncio.Task[Any]) -> None:
        """Forget a finished task and read its error, which a real call shows if it happens again.

        Args:
            task: The task of a guess.
        """
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def _work(self, guess: Guess) -> Any:
        """Run the tool of a guess.

        Args:
            guess: The guess.

        Returns:
            The tool's value.
        """
        async with self._slots:
            guess.started = time.monotonic()
            _GUESS.set(guess)
            with joined_turn_stop(guess.stop):
                return await self._run_tool(guess.name, guess.args)

    async def value(self, guess: Guess) -> Any:
        """Wait for a guess without taking it, for a trial run of a script.

        Args:
            guess: The guess.

        Returns:
            Its value.

        Raises:
            LookupError: When the call failed or a write made it old.
        """
        await asyncio.wait({guess.task})
        if not self._fits(guess):
            raise LookupError("The early call has no result.")
        return guess.task.result()

    async def run(self, scope: str, name: str, args: dict[str, Any], call: Callable[[], Awaitable[Any]]) -> Any:
        """Run a real call, or give it the result of the guess that fits.

        Args:
            scope: The source of the call.
            name: The tool.
            args: Its arguments.
            call: Runs the call normally.

        Returns:
            The tool's value.

        Raises:
            RuntimeError: When the turn or the script stops while the call waits for its guess.
        """
        if name not in READ_ONLY_TOOLS:
            with self.write():
                return await call()
        guess = self._take(scope, name, args)
        if guess is not None:
            try:
                while not (await asyncio.wait({guess.task}, timeout=_STOP_POLL_SECONDS))[0]:
                    # The guess began before the call, so it does not see the stop of the call's script.
                    if turn_stopped():
                        raise RuntimeError(f"The agent turn stopped before {name} finished")
            except (asyncio.CancelledError, RuntimeError):
                guess.cancel()
                self.wasted += 1
                raise
            if self._fits(guess) and all(commit() for commit in guess.commits):
                self.hits += 1
                for emit, event in guess.events:
                    emit(event)
                return guess.task.result()
            self.wasted += 1
        return await call()

    @contextlib.contextmanager
    def write(self) -> Generator[None]:
        """Mark a call that can change something, from its start to its end.

        Yields:
            Nothing. A call that fails can also have changed something.
        """
        self.begin_write()
        try:
            yield
        finally:
            self.end_write()

    def begin_write(self) -> None:
        """End all held guesses and allow no new one until :meth:`end_write`."""
        self._writers += 1
        self._epoch += 1
        self.clear()

    def end_write(self) -> None:
        """Allow guesses again; they read what the write left."""
        self._writers -= 1
        self._epoch += 1

    def clear(self, scope: str | None = None) -> None:
        """Cancel the guesses that no real call took.

        Args:
            scope: Only the guesses of this source, or ``None`` for all.
        """
        for source in [scope] if scope is not None else list(self._guesses):
            for held in self._guesses.pop(source, {}).values():
                for guess in held:
                    if not guess.taken:
                        guess.cancel()
                        self.wasted += 1

    async def close(self) -> None:
        """Cancel every unused guess at the end of the turn and wait a short time for it."""
        self._closed = True
        self.clear()
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=_CLOSE_WAIT_SECONDS)
        if self.started:
            logger.info("Early calls: %d started, %d used, %d wasted", self.started, self.hits, self.wasted)

    def _take(self, scope: str, name: str, args: dict[str, Any]) -> Guess | None:
        """Take the first free guess for a call.

        Args:
            scope: The source of the call.
            name: The tool.
            args: Its arguments.

        Returns:
            The guess, or ``None``. A guess that still waits for a place is
            cancelled, because the real call is faster.
        """
        if self._writers:
            return None
        held = self._guesses.get(scope, {}).get(_key(name, args), [])
        guess = next((guess for guess in held if not guess.taken), None)
        if guess is None:
            return None
        guess.taken = True
        if guess.started is None and self._slots.locked():
            guess.cancel()
        return guess

    def _fits(self, guess: Guess) -> bool:
        """Report whether a finished guess is still true for a call that is used now.

        Args:
            guess: The finished guess.

        Returns:
            True when it succeeded, is young, and no write began since its start.
        """
        return (
            not guess.failed()
            and not self._writers
            and guess.epoch == self._epoch
            and guess.started is not None
            and time.monotonic() - guess.started <= MAX_AGE_SECONDS
        )


class StreamedCalls:
    """Watches the tool calls of one streamed reply and starts the safe ones early."""

    def __init__(self, calls: EarlyCalls, scope: str) -> None:
        """Bind the watcher to a store.

        Args:
            calls: The turn's store.
            scope: The source name of the guesses.
        """
        self._calls = calls
        self._scope = scope
        self._names: dict[int, str] = {}
        self._texts: dict[int, str] = {}
        self._done: set[int] = set()

    def feed(self, index: int, name: str | None, text: str | None) -> None:
        """Take one piece of a tool call.

        Args:
            index: The call's place in the reply.
            name: The tool, when the piece names it.
            text: The next piece of the arguments' JSON.
        """
        if name and index not in self._names:
            self._names[index] = name
        self._texts[index] = self._texts.get(index, "") + (text or "")
        tool = self._names.get(index)
        if index in self._done or tool not in self._calls.names:
            return
        # The calls run in this order, so a read after a call that can write must see that write.
        if any(place < index and other not in READ_ONLY_TOOLS for place, other in self._names.items()):
            return
        args = complete_arguments(self._texts[index])
        if args is not None:
            self._done.add(index)
            self._calls.guess(self._scope, tool, args)


def complete_arguments(text: str) -> dict[str, Any] | None:
    """Read a call's arguments once their JSON is complete.

    Args:
        text: The JSON so far.

    Returns:
        The arguments, or ``None`` while the object is still open.
    """
    if not text.rstrip().endswith("}"):
        return None
    try:
        args = json.loads(text)
    except ValueError:
        return None
    return args if isinstance(args, dict) else None


def _key(name: str, args: dict[str, Any]) -> str:
    """Return the text that two equal calls share.

    Args:
        name: The tool.
        args: Its arguments.

    Returns:
        The name and the arguments in one fixed order.
    """
    return f"{name} {json.dumps(args, sort_keys=True, default=str)}"
