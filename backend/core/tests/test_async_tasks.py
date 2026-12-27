"""Tests for the stop of the task that runs a stream's next step."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from core import async_tasks
from core.api.routers._helpers import sse_from_events
from core.api.routers.generalist_agent import _ChatStreamingResponse
from core.api.tests.turn_ends import quiet_background
from core.service_gateway.agents import generalist
from core.service_gateway.agents.chat_title import with_title_event

_Wrap = Callable[[AsyncIterator[dict[str, Any]]], Any]


def _titled(source: AsyncIterator[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
    """Wrap ``source`` as the first turn of a chat does.

    Args:
        source: The events.

    Returns:
        The events and the title.
    """
    title: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    title.set_result("A title")
    return with_title_event(source, title, "c1", "cut")


# Each of the two runs every step of its source in a task of its own.
_wrappers = pytest.mark.parametrize("wrap", [sse_from_events, _titled])


class _Source:
    """A stream whose second step waits, and whose cleanup takes a moment."""

    def __init__(self) -> None:
        """Start with nothing done."""
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.ended = False

    async def events(self, *, stubborn: bool = False, error: bool = False) -> AsyncGenerator[dict[str, Any]]:
        """Yield one event, then wait.

        Args:
            stubborn: Whether the cleanup waits for ``release``.
            error: Whether the cleanup fails.

        Yields:
            One event.

        Raises:
            RuntimeError: When ``error`` is set.
        """
        try:
            yield {"event": "one", "data": {}}
            self.waiting.set()
            await asyncio.Event().wait()
        finally:
            with anyio.CancelScope(shield=True):
                await (self.release.wait() if stubborn else asyncio.sleep(0.05))
            self.ended = True
            if error:
                raise RuntimeError("the save failed")


async def _read(stream: AsyncIterator[Any]) -> None:
    """Read a stream to its end.

    Args:
        stream: The stream.
    """
    async for _ in stream:
        pass


async def _cancelled(source: _Source, stream: AsyncIterator[Any]) -> asyncio.Task[None]:
    """Cancel the reader of a stream while its source waits.

    Args:
        source: The stream's source.
        stream: The stream.

    Returns:
        The ended reader.
    """
    reader = asyncio.create_task(_read(stream))
    await asyncio.wait_for(source.waiting.wait(), 5)
    reader.cancel()
    await asyncio.wait({reader}, timeout=5)
    return reader


@_wrappers
async def test_a_cancelled_stream_ends_after_its_source(wrap: _Wrap) -> None:
    """The source's cleanup is done when the stream ends, and the reader still ends as cancelled.

    Args:
        wrap: The wrapper.
    """
    source = _Source()
    reader = await _cancelled(source, wrap(source.events()))
    assert reader.cancelled()
    assert source.ended


@_wrappers
async def test_a_client_that_leaves_waits_for_the_source(wrap: _Wrap) -> None:
    """An anyio scope cancels again at every await, and the wait still holds.

    Args:
        wrap: The wrapper.
    """
    source = _Source()
    stream = wrap(source.events())
    async with anyio.create_task_group() as group:
        group.start_soon(_read, stream)
        await source.waiting.wait()
        group.cancel_scope.cancel()
    assert source.ended


@_wrappers
async def test_a_source_that_ignores_its_cancel_does_not_hold_the_stream(
    wrap: _Wrap, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The wait ends, one warning tells it, and closing the response's stages adds no false error.

    Args:
        wrap: The wrapper.
        monkeypatch: Makes the wait short.
        caplog: Records the logs.
    """
    monkeypatch.setattr(async_tasks, "CANCEL_WAIT_SECONDS", 0.05)
    source = _Source()
    events = source.events(stubborn=True)
    stream = wrap(events)
    reader = await _cancelled(source, stream)
    assert reader.cancelled()
    assert not source.ended
    await _ChatStreamingResponse(stream, "c1", (events,)).close()
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    source.release.set()
    await asyncio.sleep(0.05)
    assert source.ended


@_wrappers
async def test_an_error_in_the_cleanup_is_logged(wrap: _Wrap, caplog: pytest.LogCaptureFixture) -> None:
    """Nobody reads the cancelled step any more, so its real error goes to the log.

    Args:
        wrap: The wrapper.
        caplog: Records the logs.
    """
    source = _Source()
    reader = await _cancelled(source, wrap(source.events(error=True)))
    await asyncio.sleep(0)
    assert reader.cancelled()
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert [str(record.exc_info[1]) for record in errors if record.exc_info] == ["the save failed"]


async def test_a_stage_that_fails_to_close_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Only a stage that still runs is left out, so a real close error stays an error.

    Args:
        caplog: Records the logs.
    """
    stage = _Source().events(error=True)
    await anext(stage)
    await _ChatStreamingResponse(sse_from_events(stage), "c1", (stage,)).close()
    assert [record.levelno for record in caplog.records] == [logging.ERROR]


async def _broken() -> AsyncIterator[dict[str, Any]]:
    """Yield one event, then fail.

    Yields:
        One event.

    Raises:
        RuntimeError: Always.
    """
    yield {"event": "one", "data": {}}
    raise RuntimeError("the turn failed")


@pytest.mark.parametrize("wrap", [sse_from_events, _titled, lambda source: sse_from_events(_titled(source))])
async def test_a_source_that_fails_by_itself_is_not_logged_too(wrap: _Wrap, caplog: pytest.LogCaptureFixture) -> None:
    """The reader gets the error and reports it, so a log here would report one failure twice.

    Args:
        wrap: The wrapper, or both as in a chat's first turn.
        caplog: Records the logs.
    """
    async with quiet_background(caplog):
        with pytest.raises(RuntimeError, match="the turn failed"):
            await _read(wrap(_broken()))


@_wrappers
async def test_a_source_that_ends_at_its_cancel_is_not_logged(wrap: _Wrap, caplog: pytest.LogCaptureFixture) -> None:
    """A source may catch its cancel and return: the stopped step then holds only the end of the stream.

    Args:
        wrap: The wrapper.
        caplog: Records the logs.
    """
    waiting = asyncio.Event()

    async def events() -> AsyncGenerator[dict[str, Any]]:
        """Wait, and end without an error at the cancel.

        Yields:
            One event.
        """
        yield {"event": "one", "data": {}}
        waiting.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()

    async with quiet_background(caplog):
        reader = asyncio.create_task(_read(wrap(events())))
        await waiting.wait()
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader


async def test_a_title_that_fails_after_the_stream_is_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    """A stopped stream leaves the title task, so its later failure still needs a reader.

    Args:
        caplog: Records the logs.
    """
    source = _Source()
    fail = asyncio.Event()

    async def title() -> str:
        """Fail when the test says so.

        Raises:
            RuntimeError: Always.
        """
        await fail.wait()
        raise RuntimeError("no title")

    async with quiet_background(caplog):
        task = asyncio.create_task(title())
        await _cancelled(source, with_title_event(source.events(), task, "c1", "cut"))
        fail.set()
        await asyncio.wait({task})
        del task
    assert [record.levelno for record in caplog.records] == [logging.WARNING]


@pytest.mark.parametrize("error", [False, True])
async def test_a_stopped_agent_stream_leaves_no_lost_task(
    error: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The stream stops while it waits for an event, and the loop sends no more events.

    Args:
        error: Whether the loop's own stop fails.
        monkeypatch: Replaces the agent loop.
        caplog: Records the logs.
    """

    async def drive(*, emit: Callable[[dict[str, Any]], None], **_kwargs: Any) -> str:
        """Send one event, then wait for the stop.

        Args:
            emit: The SSE emitter.
            **_kwargs: Unused.

        Returns:
            Never.

        Raises:
            RuntimeError: At the stop, when ``error`` is set.
        """
        emit({"event": "one", "data": {}})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if error:
                raise RuntimeError("the stop failed") from None
            raise
        return ""

    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    monkeypatch.setattr(generalist, "build_turn_lm", lambda _config: SimpleNamespace(token_source="managed"))
    async with quiet_background(caplog) as errors:
        stream = generalist.run_generalist_agent(
            wizard_state={}, chat_history=[], user_message="hi", command_variables=True
        )
        reader = asyncio.create_task(_read(stream))
        await asyncio.sleep(0.05)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        del reader, stream
        errors.extend(["A task that nobody waits for any more failed"] * error)


async def test_the_apps_stop_can_wait_for_a_step_that_outlives_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The step and the task that cancelled it stay owned until each one ends.

    Args:
        monkeypatch: Shortens the wait.
    """
    monkeypatch.setattr(async_tasks, "CANCEL_WAIT_SECONDS", 0.05)
    source = _Source()
    step = asyncio.create_task(_read(source.events(stubborn=True)))
    await asyncio.wait_for(source.waiting.wait(), 5)
    closer = asyncio.create_task(async_tasks.cancel_and_wait(step))
    await asyncio.sleep(0.01)
    assert {step, closer} <= async_tasks.closing_tasks
    await asyncio.wait_for(closer, 5)
    await asyncio.sleep(0)
    assert step in async_tasks.closing_tasks
    assert closer not in async_tasks.closing_tasks
    source.release.set()
    await asyncio.wait({step}, timeout=5)
    await asyncio.sleep(0)
    assert source.ended
    assert step not in async_tasks.closing_tasks
