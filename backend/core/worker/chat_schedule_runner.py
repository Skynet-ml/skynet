"""Run the due schedules of agent chats on the API's event loop.

Every API process sweeps; the conditional write of
:func:`core.worker.chat_schedules.claim_run` decides which one starts a run.
The turn itself is the chat router's own: the router puts its start in
:attr:`ChatScheduleRunner.start_turn`, so a scheduled turn takes the same path
as a message the user sends.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterable, Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

import anyio
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..api.routers.agent_history import turn_may_run
from ..local.chat_providers.base import USER_AWAY
from ..service_gateway.agents.chat_stop import TurnCause, TurnEnd, stoppable_turn
from .chat_schedules import (
    LEASE,
    ClaimedRun,
    Outcome,
    RunResult,
    claim_run,
    due_schedules,
    keep_run,
    release_run,
    settle_run,
    start_run,
)

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 5.0
# Stop reaches a turn on another worker through the row, so this is also Stop's longest delay.
BEAT_SECONDS = 2.0
MAX_RUN_SECONDS = 60 * 60
MAX_RUNS_AT_ONCE = 10
# Counted from the stop signal. The server's own stop follows, and it has to end before the cloud's kill
# (``core.api.app._STOP_SECONDS``).
CLOSE_SECONDS = 60.0
BUSY_CODE = "agent.schedule.busy"
_BALANCE_CODE = "billing.insufficient_funds"
# The local engine reports the limit of a CLI account as "usage_limit".
_LIMIT_CODES = frozenset({"provider_quota", "capacity", "usage_limit"})


class TurnResponse(Protocol):
    """The part of the chat router's response that a run reads."""

    @property
    def body_iterator(self) -> AsyncIterable[Any]:
        """The turn's stream."""

    @property
    def conversation_id(self) -> str | None:
        """The chat of the turn."""

    @property
    def turn_end(self) -> TurnEnd:
        """Why the turn ended."""

    async def close(self) -> None:
        """Free what the turn holds."""


OnEvent = Callable[[dict[str, Any]], None]
StartTurn = Callable[[ClaimedRun, OnEvent], Awaitable[TurnResponse]]


def _utc_now() -> datetime:
    """Return the current time.

    Returns:
        An aware UTC time.
    """
    return datetime.now(UTC)


def observe(result: RunResult, event: dict[str, Any]) -> None:
    """Read a run's result from one of its turn's events.

    Args:
        result: The result to fill.
        event: The event.
    """
    name, data = event.get("event"), event.get("data")
    if not isinstance(data, dict):
        return
    if name == "conversation_meta" and isinstance(data.get("conversation_id"), str):
        result.conversation_id = data["conversation_id"]
    elif name == "tool_end" and data.get("result") == USER_AWAY:
        result.needs_user = True
    elif name == "error":
        outcome: Outcome = "usage_limit" if data.get("code") in _LIMIT_CODES else "failed"
        result.end(outcome, str(data.get("error") or data.get("code") or ""))
    elif name in ("done", "turn_stats"):
        stats = data.get("stats")
        if isinstance(stats, dict) and isinstance(stats.get("cents"), int | float):
            result.cents = max(result.cents, float(stats["cents"]))
        if name == "done" and result.error is None:
            result.outcome = "ok"


async def _end_turn(
    turn: asyncio.Task[None], deletes: list[tuple[anyio.CancelScope, TurnEnd]], cause: TurnCause
) -> None:
    """Cancel a turn once, and wait until its stream reported the last cost.

    A delete of the chat may have cancelled the turn already. Then this only waits.

    A shutdown may cancel the wait. The wait then goes on: a second cancel of the
    turn would cut short the cleanup that reads the cost. The run ends right after.

    Args:
        turn: The turn.
        deletes: The scope with which a delete of the chat cancels the turn, and the turn's end, once the turn
            streams.
        cause: Why the turn ends. The turn stores its open calls by it.
    """
    for _, end in deletes:
        end.record(cause)
    if not any(scope.cancel_called for scope, _ in deletes):
        turn.cancel()
    while not turn.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({turn})


async def _to_end(work: Callable[..., Any], *args: Any) -> Any:
    """Do a database write in a thread, and wait for its end also when the caller is cancelled.

    Args:
        work: The blocking call.
        *args: Its arguments.

    Returns:
        What it returns.
    """
    write = asyncio.ensure_future(asyncio.to_thread(work, *args))
    try:
        return await asyncio.shield(write)
    except asyncio.CancelledError:
        await asyncio.wait({write})
        raise


class ChatScheduleRunner:
    """Sweep for due schedules and run their turns."""

    def __init__(
        self,
        job_store: Any,
        *,
        now: Callable[[], datetime] = _utc_now,
        beat_seconds: float = BEAT_SECONDS,
    ) -> None:
        """Bind the runner to its store.

        Args:
            job_store: The store whose engine holds the schedules.
            now: The clock.
            beat_seconds: Seconds between two lease renewals of a run.
        """
        self.start_turn: StartTurn | None = None
        self._engine = getattr(job_store, "engine", None)
        self._now = now
        self._beat_seconds = beat_seconds
        self._loop_task: asyncio.Task[None] | None = None
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._closing = asyncio.Event()
        self._close_task: asyncio.Task[None] | None = None
        self._closed_at: float | None = None

    @property
    def seconds_closed(self) -> float:
        """Return how long ago the stop signal closed the runner; 0 when none did."""
        return 0.0 if self._closed_at is None else time.monotonic() - self._closed_at

    def start(self) -> None:
        """Start the sweep on the running event loop, when there is a database."""
        if self._engine is not None:
            self._loop_task = asyncio.get_running_loop().create_task(self._sweep_forever())

    def close(
        self,
        grace: float = CLOSE_SECONDS,
        then: Callable[[], None] | None = None,
        since: float | None = None,
    ) -> None:
        """Start no new run from now on, and stop the running ones after a while.

        The first stop signal calls this on the event loop.

        Args:
            grace: Seconds after the signal that the running turns get to finish.
            then: Called when no run is left, at the latest when the grace ends. The hosted server begins
                its own stop there: a turn calls its tools through this same server, so it can finish only
                while the server still answers.
            since: The ``time.monotonic`` of the signal; now when not given.
        """
        self._closing.set()
        if self._close_task is None:
            self._closed_at = time.monotonic() if since is None else since
            self._close_task = asyncio.get_running_loop().create_task(self._stop_after(grace, then))

    async def _stop_after(self, grace: float, then: Callable[[], None] | None) -> None:
        """Stop the runner once the running turns finished or had their time.

        Args:
            grace: The seconds.
            then: Called before the stop: all ordinary chats of this server wait for it, and a cut turn
                or a claim that hangs on the database can take long to end.
        """
        left = grace - self.seconds_closed
        if self._runs and left > 0:
            await asyncio.wait(set(self._runs.values()), timeout=left)
        if then is not None:
            then()
        await self.stop()

    async def stop(self) -> None:
        """Stop the sweep and the running turns; each stores what it has. This has no time limit of its own."""
        self._closing.set()
        runs = list(self._runs.values())
        # A task that is cancelled before its first step never runs, so it could not give its claim back.
        await asyncio.sleep(0)
        for task in runs:
            # A second cancel would cut the write of the first one's result.
            if not task.cancelling():
                task.cancel()
        if self._loop_task is not None:
            # A cancel would lose the claims that the sweep's thread commits right now.
            await asyncio.wait({self._loop_task})
        # The sweep's last claims are here too. They saw that the runner closes, so they give themselves back.
        await asyncio.gather(*runs, *self._runs.values(), return_exceptions=True)

    async def _sweep_forever(self) -> None:
        """Sweep until the runner closes."""
        while not self._closing.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._closing.wait(), SWEEP_SECONDS)
                return
            try:
                await self.sweep()
            except Exception:
                logger.warning("The chat schedule sweep failed", exc_info=True)

    async def sweep(self) -> list[asyncio.Task[None]]:
        """Claim what is due now and start it.

        Returns:
            The tasks of the started runs.
        """
        room = MAX_RUNS_AT_ONCE - len(self._runs)
        if room <= 0 or self.start_turn is None or self._closing.is_set():
            return []
        started = []
        # This process may have slept with its runs, so it never takes its own lease for a lost one.
        for run in await asyncio.to_thread(self._claim, room, frozenset(self._runs)):
            task = asyncio.get_running_loop().create_task(self._run(run))
            self._runs[run.schedule_id] = task
            task.add_done_callback(partial(self._forget, run.schedule_id))
            started.append(task)
        return started

    def _forget(self, schedule_id: str, task: asyncio.Task[None]) -> None:
        """Drop a finished run.

        Args:
            schedule_id: The run's schedule.
            task: The finished task.
        """
        self._runs.pop(schedule_id, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A scheduled chat run failed", exc_info=task.exception())

    def _claim(self, room: int, own: frozenset[str]) -> list[ClaimedRun]:
        """Claim due runs, each in its own transaction.

        Args:
            room: The most runs to claim.
            own: The schedules that run in this process.

        Returns:
            The claimed runs.
        """
        now = self._now()
        with Session(self._engine) as session:
            due = due_schedules(session, now, room + len(own))
        runs = []
        for schedule_id in due:
            if schedule_id in own or len(runs) >= room:
                continue
            try:
                with Session(self._engine) as session:
                    run = claim_run(session, schedule_id, now, turn_may_run)
                    session.commit()
            except Exception:
                # One bad row must not hold back the others.
                logger.exception("Could not claim chat schedule %s", schedule_id)
                continue
            if run is not None:
                runs.append(run)
        return runs

    def _start(self, run: ClaimedRun) -> bool:
        """Mark the run as started.

        Args:
            run: The run.

        Returns:
            Whether its turn may start.
        """
        with Session(self._engine) as session:
            started = start_run(session, run.schedule_id, run.token, self._now())
            session.commit()
        return started

    def _release(self, run: ClaimedRun) -> None:
        """Give back the claim of a run whose turn never began.

        Args:
            run: The run.
        """
        with Session(self._engine) as session:
            release_run(session, run.schedule_id, run.token, self._now())
            session.commit()

    def _keep(self, run: ClaimedRun) -> bool:
        """Renew the run's lease.

        Args:
            run: The run.

        Returns:
            Whether the run may go on.
        """
        with Session(self._engine) as session:
            kept = keep_run(session, run.schedule_id, run.token, self._now())
            session.commit()
        return kept

    def _settle(self, run: ClaimedRun, result: RunResult) -> None:
        """Store the run's result.

        Args:
            run: The run.
            result: Its result.
        """
        with Session(self._engine) as session:
            settle_run(session, run.schedule_id, run.token, result, self._now())
            session.commit()

    async def _run(self, run: ClaimedRun) -> None:
        """Run one turn under its lease and store its result.

        Args:
            run: The claimed run.
        """
        started = False
        try:
            started = not self._closing.is_set() and await _to_end(self._start, run)
        finally:
            # Also after a cancel or an error: no turn began, so the claim must not count as a lost run.
            if not started:
                await _to_end(self._release, run)
        if not started:
            return
        result = RunResult()
        deletes: list[tuple[anyio.CancelScope, TurnEnd]] = []
        turn = asyncio.create_task(self._drain(run, result, deletes))
        try:
            await self._watch(run, turn, result, deletes)
        except asyncio.CancelledError:
            await _end_turn(turn, deletes, "app_closed")
            result.end("interrupted")
            await _to_end(self._settle, run, result)
            raise
        await _to_end(self._settle, run, result)

    async def _watch(
        self,
        run: ClaimedRun,
        turn: asyncio.Task[None],
        result: RunResult,
        deletes: list[tuple[anyio.CancelScope, TurnEnd]],
    ) -> None:
        """Renew the lease until the turn ends, and stop the turn when the run may not go on.

        Args:
            run: The run.
            turn: Its turn.
            result: Its result.
            deletes: As in :func:`_end_turn`.
        """
        started = kept_at = time.monotonic()
        lost = False
        while not turn.done():
            await asyncio.wait({turn}, timeout=self._beat_seconds)
            if turn.done():
                break
            try:
                go_on = await asyncio.to_thread(self._keep, run)
                lost = False
                kept_at = time.monotonic()
            except Exception:
                logger.warning("Could not renew the lease of a scheduled run", exc_info=True)
                # Past the lease another worker may count this run as lost.
                go_on = time.monotonic() - kept_at < LEASE.total_seconds() / 2
                lost = True
            timed_out = time.monotonic() - started > MAX_RUN_SECONDS
            if go_on and not timed_out:
                continue
            await _end_turn(turn, deletes, "failed" if timed_out else "connection_lost" if lost else "stopped")
            if timed_out:
                result.end("failed", "timeout")
            else:
                result.end("interrupted" if lost else "stopped")

    async def _drain(
        self, run: ClaimedRun, result: RunResult, deletes: list[tuple[anyio.CancelScope, TurnEnd]]
    ) -> None:
        """Start the turn and read it to its end.

        Args:
            run: The run.
            result: The result to fill.
            deletes: Gets the scope with which a delete of the chat cancels the turn, and the turn's end.
        """
        assert self.start_turn is not None
        try:
            response = await self.start_turn(run, partial(observe, result))
            try:
                with stoppable_turn(response.conversation_id, response.turn_end) as delete:
                    deletes.append((delete, response.turn_end))
                    async for _ in response.body_iterator:
                        pass
            finally:
                await response.close()
            if delete.cancelled_caught:
                # The user deleted this run's chat. A loop that opens a new chat for each run goes on.
                result.end("interrupted")
            elif result.outcome == "failed" and result.error is None:
                # The local engine ends a turn that the user stopped in the chat with no answer and no error.
                result.end("interrupted")
        except DomainError as error:
            code = str(error.code)
            result.end(
                "busy" if code == BUSY_CODE else "balance" if code == _BALANCE_CODE else "failed", str(error.detail)
            )
        except Exception as error:
            logger.exception("Scheduled chat run %s failed", run.schedule_id)
            result.end("failed", str(error))
