"""Start safe reads of a script while the model still writes it (early tool calls).

A turn holds one :class:`EarlyCalls`. The trial run of a partial script
(``pi_extensions/early-calls.mjs``) asks for a guess. The real script's call
then takes the held result when its name and arguments are the same. When no
guess fits, or this module fails, the call runs as it does without it.

* **Allowed tools.** Only :data:`EARLY_TOOLS`. A tool that nobody checked is
  not in it.
* **Same checks.** A guess runs the turn's own tool object, so every check of a
  real call runs. A call that would ask the user or the auto-review stops there
  (:func:`guessing`), and the real call asks as usual.
* **No old results.** Every real call that is not a plain read ends all held
  guesses, and no guess starts or is used while such a call runs. The same is
  true while another agent works at the same time (``others_work``), because no
  call of this agent shows when that agent writes.
* **Shown as a normal call.** The events of a guess wait in the guess
  (:func:`early_events`). Its row starts when the real call takes it, and later
  events pass as they come. Only an end waits until the result is good: a call
  that must run again goes on in the same row (:func:`shown_row`). An unused
  guess sends nothing.
* **Stopped as a normal call.** From then on the tool of the guess sees the
  stops of the real call (:class:`_GuessStop`), and a guess that fails after a
  stop fails for the call too.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Generator
from contextvars import Context, ContextVar, copy_context
from dataclasses import dataclass, field
from typing import Any

from .pi_bridge import _TURN_STOP, joined_turn_stop, turn_stopped
from .read_only_tools import READ_ONLY_TOOLS

logger = logging.getLogger(__name__)

# Free reads of data that changes only through the turn's own tools, or not at all. Left out of
# READ_ONLY_TOOLS on purpose: GitHub searches (small quota of the user's token), the public search
# (paid embedding), the terminal, wallet, job, run and analytics reads (they change outside the
# turn), artifacts (background work can write them), the chat's scratch files (another turn or another
# editor of the chat can write them with no sign here), secrets (private), settings and mods (they can
# reach other services), and GitHub reads (a branch, tag or release can move with no sign here).
EARLY_TOOLS = READ_ONLY_TOOLS & {
    "blackbox_engines_blackbox_engines_get",
    "get_registry_snapshot_registry_get",
    "list_models_for_agent",
    "list_repo_folder",
    "list_sample_datasets_datasets_samples_get",
    "list_settings",
    "optimizer_catalog_optimizers_get",
    "read_repo_file",
    "search_docs",
}
MAX_RUNNING = 8
MAX_PER_TURN = 64
# A last limit: a read of a file on disk also checks that the file did not change (repo_browser.py).
MAX_AGE_SECONDS = 30.0
_CLOSE_WAIT_SECONDS = 1.0


class _GuessStop(threading.Event):
    """The stop signal of a guess, and of the real call that took it."""

    # The guess began before the call, so its context does not have the stop of the call's script.
    of_call: tuple[threading.Event, ...] = ()

    def is_set(self) -> bool:
        """Report whether the guess or its real call stopped.

        Returns:
            True after either stop.
        """
        return super().is_set() or any(stop.is_set() for stop in self.of_call)


@dataclass(eq=False)
class Guess:
    """One early call and what it holds back until a real call takes it."""

    name: str
    args: dict[str, Any]
    epoch: int
    stop: _GuessStop = field(default_factory=_GuessStop)
    # Whether a stop was there when the tool ended, so that its error is the one of a stopped call.
    stopped: bool = False
    # Whether the tool failed only because the call is a guess. No real call may show that error.
    only_early: bool = False
    events: list[tuple[Callable[[dict[str, Any]], None], dict[str, Any]]] = field(default_factory=list)
    checks: list[Callable[[], bool]] = field(default_factory=list)
    # Set when the tool starts; a guess can wait for a free place first.
    started: float | None = None
    taken: bool = False
    # The real call's context, so that code mode counts the events as that call's.
    context: Context | None = None
    # Whether the chat also gets the end of the call.
    ends: bool = False
    sent: int = 0
    # The id of the chat row that the real call started with this guess.
    row: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)
    task: asyncio.Task[Any] = field(init=False)

    def add(self, emit: Callable[[dict[str, Any]], None], event: dict[str, Any]) -> None:
        """Keep an event of the call, and send it when a real call shows them.

        Args:
            emit: The turn's emitter.
            event: The stream event.
        """
        with self.lock:
            self.events.append((emit, event))
            self._send()

    def show(self, *, end: bool) -> None:
        """Send the events up to now, and let the later ones pass, as events of the current call.

        Args:
            end: Whether the call's end goes out too. It waits while the call may have to run again.
        """
        with self.lock:
            self.context = self.context or copy_context()
            self.ends = end
            self._send()

    def _send(self) -> None:
        """Send the events that the chat may have now. The caller holds the lock, which keeps their order."""
        while self.context is not None and self.sent < len(self.events):
            emit, event = self.events[self.sent]
            if event.get("event") == "tool_end" and (not self.ends or self.only_early):
                return
            self.sent += 1
            self.context.run(emit, event)
            if event.get("event") == "tool_start":
                self.row = str(event["data"].get("id") or "")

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
_ROW: ContextVar[str] = ContextVar("early_call_row", default="")


def guessing() -> bool:
    """Report whether the current tool call is a guess.

    Returns:
        True inside a guess, so the tool must not ask the user anything.
    """
    return _GUESS.get() is not None


def shown_row() -> str:
    """Return the chat row that the current call already has from its guess.

    Returns:
        The row's id, or an empty text. A call with an id must use it, so that it has one row.
    """
    return _ROW.get()


def check_on_use(check: Callable[[], bool]) -> None:
    """Add a check to the current guess. A normal call ignores it.

    Args:
        check: Runs when a real call wants the result. It returns ``False``
            when the real call must run by itself.
    """
    guess = _GUESS.get()
    if guess is not None:
        guess.checks.append(check)


def fails_only_early() -> None:
    """Mark the current guess: its tool fails now only because the call is a guess."""
    guess = _GUESS.get()
    if guess is not None:
        guess.only_early = True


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
        if guess is not None:
            guess.add(emit, event)
        elif not (event.get("event") == "tool_start" and _ROW.get() and event["data"].get("id") == _ROW.get()):
            emit(event)

    return held


class EarlyCalls:
    """The guesses of one turn."""

    def __init__(
        self,
        run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        tools: Collection[str],
        others_work: Callable[[], bool] = lambda: False,
    ) -> None:
        """Bind the store to a turn's tools.

        Args:
            run_tool: Runs one of the turn's tools off the event loop, in the caller's context.
            tools: The names of the turn's tools.
            others_work: Whether another agent that can change the same data works now.
        """
        self.names = EARLY_TOOLS & set(tools)
        self._run_tool = run_tool
        self._others_work = others_work
        self._guesses: dict[str, list[Guess]] = {}
        self._slots = asyncio.Semaphore(MAX_RUNNING)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._epoch = 0
        self._writers = 0
        self._closed = False
        self.started = 0
        self.hits = 0
        self.wasted = 0

    def guess(self, name: str, args: dict[str, Any], nth: int = 0) -> Guess | None:
        """Start a call early, unless a rule or a limit is against it.

        Args:
            name: The tool.
            args: Its complete arguments.
            nth: The call's place among equal calls. Each longer part of the
                script runs again, and its calls get their first guesses back.

        Returns:
            The guess, or ``None``.
        """
        held = self._guesses.setdefault(_key(name, args), [])
        if nth < len(held):
            return held[nth]
        if self._closed or name not in self.names or self.started >= MAX_PER_TURN or self._can_change():
            return None
        guess = Guess(name=name, args=args, epoch=self._epoch)
        guess.task = asyncio.ensure_future(self._work(guess))
        self._tasks.add(guess.task)
        guess.task.add_done_callback(self._ended)
        held.append(guess)
        self.started += 1
        return guess

    def _can_change(self) -> bool:
        """Report whether the data of a guess can change now.

        Returns:
            True while a call that is not a plain read runs, or while another agent works.
        """
        return self._writers > 0 or self._others_work()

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
                try:
                    return await self._run_tool(guess.name, guess.args)
                finally:
                    guess.stopped = turn_stopped()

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

    async def run(self, name: str, args: dict[str, Any], call: Callable[[], Awaitable[Any]]) -> Any:
        """Run a script's call, or give it the result of the guess that fits.

        Args:
            name: The tool.
            args: Its arguments.
            call: Runs the call normally.

        Returns:
            The tool's value.
        """
        guess, used = None, False
        try:
            guess = self._take(name, args)
            used = guess is not None and await self._ready(guess)
        except Exception:
            # The user cannot turn early calls off, so an error in them must not reach the script.
            logger.warning("The early call of %s failed; the normal call runs", name, exc_info=True)
        if guess is not None and used:
            return guess.task.result()
        row = _ROW.set(guess.row if guess is not None else "")
        try:
            with self.write(name):
                return await call()
        finally:
            _ROW.reset(row)

    async def _ready(self, guess: Guess) -> bool:
        """Wait for the guess of a real call, which shows and stops as a normal call does.

        Args:
            guess: The guess that the call took.

        Returns:
            Whether the call ends as the guess did. If not, it must run normally.
        """
        used = False
        guess.stop.of_call = _TURN_STOP.get()
        try:
            if not guess.task.done():
                guess.show(end=False)
            await asyncio.wait({guess.task})
            # A call that runs again after a stop would lose the error that it got before it saw the stop.
            ended = self._fits(guess) or (guess.stopped and guess.failed())
            used = ended and not guess.only_early and all(check() for check in guess.checks)
            if used:
                guess.show(end=True)
            return used
        except asyncio.CancelledError:
            guess.show(end=True)
            guess.cancel()
            # Its thread ends by itself, and a normal call waits for that too.
            await asyncio.wait({guess.task})
            raise
        finally:
            if used:
                self.hits += 1
            else:
                self.wasted += 1

    @contextlib.contextmanager
    def write(self, name: str) -> Generator[None]:
        """Mark a real call from its start to its end. One that can change something makes all guesses old.

        Args:
            name: The tool.

        Yields:
            Nothing. A call that fails can also have changed something.
        """
        if name in READ_ONLY_TOOLS:
            yield
            return
        self._writers += 1
        self._epoch += 1
        self.clear()
        try:
            yield
        finally:
            self._writers -= 1
            self._epoch += 1

    def clear(self) -> None:
        """Cancel the guesses that no real call took."""
        for guess in itertools.chain.from_iterable(self._guesses.values()):
            if not guess.taken:
                guess.cancel()
                self.wasted += 1
        self._guesses.clear()

    async def close(self) -> None:
        """Cancel every unused guess at the end of the turn and wait a short time for it."""
        self._closed = True
        self.clear()
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=_CLOSE_WAIT_SECONDS)
        if self.started:
            logger.info("Early calls: %d started, %d used, %d wasted", self.started, self.hits, self.wasted)

    def _take(self, name: str, args: dict[str, Any]) -> Guess | None:
        """Take the first free guess for a call.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            The guess, or ``None``. A guess that still waits for a place is
            cancelled, because the real call is faster.
        """
        if self._can_change():
            return None
        held = self._guesses.get(_key(name, args), [])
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
            True when it succeeded, is young, no write began since its start, and no other agent works.
        """
        return (
            not guess.failed()
            and not self._can_change()
            and guess.epoch == self._epoch
            and guess.started is not None
            and time.monotonic() - guess.started <= MAX_AGE_SECONDS
        )


def _key(name: str, args: dict[str, Any]) -> str:
    """Return the text that two equal calls share.

    Args:
        name: The tool.
        args: Its arguments.

    Returns:
        The name and the arguments in one fixed order.
    """
    return f"{name} {json.dumps(args, sort_keys=True, default=str)}"
