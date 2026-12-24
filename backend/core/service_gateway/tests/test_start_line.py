"""The line of new subagents while the hosted server has too little free memory. The memory reader is fake."""

from __future__ import annotations

import asyncio
import contextlib
import io
import threading
import urllib.request
from collections.abc import Generator
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from core.models import ModelConfig
from core.service_gateway.agents import start_line
from core.service_gateway.agents.start_line import RESERVE_BYTES, START_BYTES, StartLine
from core.service_gateway.agents.subagent_runs import SUBAGENT_BEGAN_EVENT, SUBAGENT_WAITING_EVENT, run_state
from core.service_gateway.agents.subagents import SubagentPickError, _HeldHeadroom, get_subagent_stops
from core.service_gateway.tests.test_model_tags import _WIDE, _Helpers, _until_true
from core.worker import memory_guard

_LIMIT = 100 * START_BYTES


class _Server:
    """A server whose memory the test sets, with its line."""

    def __init__(self) -> None:
        """Start with no free memory."""
        self.free: int | None = 0
        self.line = StartLine(self._read)
        self.started: list[str] = []
        self.waited: list[str] = []

    def _read(self) -> tuple[int, int] | None:
        """Give the used memory and the limit."""
        return None if self.free is None else (_LIMIT - self.free, _LIMIT)

    def room(self, starts: int) -> None:
        """Free the memory of some starts, over the reserve.

        Args:
            starts: How many.
        """
        self.free = RESERVE_BYTES + starts * START_BYTES

    def start(self, user: str, name: str, end: asyncio.Event) -> asyncio.Task[None]:
        """Put one start in the line.

        Args:
            user: Whose start it is.
            name: Its name.
            end: Ends it.

        Returns:
            Its task.
        """

        async def on_wait() -> None:
            """Note the wait."""
            self.waited.append(name)

        async def run() -> None:
            """Wait in the line, then run until the test ends it."""
            async with self.line.place(user, on_wait):
                self.started.append(name)
                await end.wait()

        return asyncio.create_task(run())


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the memory often."""
    monkeypatch.setattr(start_line, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(start_line, "_NEXT_SECONDS", 0.001)


@pytest.fixture
def server() -> _Server:
    """Give a server with no free memory."""
    return _Server()


async def _still(server: _Server, count: int) -> None:
    """Check that no more starts go than the memory allows.

    Args:
        server: The server.
        count: How many go.
    """
    await _until_true(lambda: len(server.started) == count)
    await asyncio.sleep(0.15)
    assert len(server.started) == count


async def test_a_burst_starts_only_what_fits(server: _Server) -> None:
    """The starts that already go count in full, because their processes are still small."""
    end = asyncio.Event()
    server.room(3)
    tasks = [server.start("ada", str(index), end) for index in range(10)]
    await _still(server, 3)
    assert server.started == ["0", "1", "2"]
    assert sorted(server.waited) == [str(index) for index in range(3, 10)]
    server.room(5)
    await _still(server, 5)
    end.set()
    await asyncio.gather(*tasks)
    assert server.started == [str(index) for index in range(10)]
    assert not server.line._waiting
    assert not server.line._running


async def test_a_grown_process_counts_only_in_the_memory(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the warm time the reader sees the process, so it does not count twice."""
    end = asyncio.Event()
    server.room(1)
    tasks = [server.start("ada", str(index), end) for index in range(2)]
    await _still(server, 1)
    monkeypatch.setattr(start_line, "WARM_SECONDS", 0.0)
    await _still(server, 2)
    end.set()
    await asyncio.gather(*tasks)


async def test_a_burst_with_free_memory_shows_no_wait(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """A start behind another one's check is not a wait for memory, and it loses no whole poll."""
    monkeypatch.setattr(start_line, "_POLL_SECONDS", 60)
    end = asyncio.Event()
    server.room(20)
    tasks = [server.start("ada", str(index), end) for index in range(20)]
    await _until_true(lambda: len(server.started) == 20)
    assert server.waited == []
    end.set()
    await asyncio.gather(*tasks)


async def test_two_users_take_turns(server: _Server) -> None:
    """One user's long queue does not hold back another user, and each queue keeps its order."""
    end = asyncio.Event()
    tasks = [server.start("ada", f"a{index}", end) for index in range(5)]
    await _until_true(lambda: len(server.waited) == 5)
    tasks += [server.start("bob", f"b{index}", end) for index in range(2)]
    await _until_true(lambda: len(server.waited) == 7)
    server.room(7)
    await _still(server, 7)
    assert server.started == ["a0", "b0", "a1", "b1", "a2", "a3", "a4"]
    end.set()
    await asyncio.gather(*tasks)


async def test_unreadable_memory_blocks_nothing(server: _Server) -> None:
    """Without a limit there is nothing to compare with."""
    server.free = None
    end = asyncio.Event()
    tasks = [server.start("ada", str(index), end) for index in range(10)]
    await _until_true(lambda: len(server.started) == 10)
    assert server.waited == []
    end.set()
    await asyncio.gather(*tasks)


async def test_a_silent_ecs_address_holds_no_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The starts of all users go at once while one read waits for the task's limit."""
    answer = threading.Event()
    calls: list[str] = []

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        """Hold the caller, then fail."""
        calls.append(url)
        answer.wait(10)
        raise OSError("no answer")

    usage, limit = tmp_path / "current", tmp_path / "max"
    usage.write_text("100")
    limit.write_text("max")
    monkeypatch.setattr(memory_guard, "_TASK_LIMIT", memory_guard._TaskLimit())
    monkeypatch.setenv("ECS_CONTAINER_METADATA_URI_V4", "http://169.254.170.2/v4/x")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    server = _Server()
    server.line = StartLine(partial(memory_guard.container_memory, current_path=usage, max_path=limit))
    end = asyncio.Event()
    tasks = [server.start(f"user {index}", str(index), end) for index in range(8)]
    try:
        await _until_true(lambda: len(server.started) == 8)
        assert not answer.is_set()
        assert len(calls) == 1
        assert not server.waited
    finally:
        answer.set()
        end.set()
        await asyncio.gather(*tasks)
        await _until_true(lambda: not memory_guard._TASK_LIMIT._reading)


async def test_a_cancelled_wait_leaves_the_line(server: _Server) -> None:
    """The next start does not wait behind one that is gone."""
    end = asyncio.Event()
    first, second = server.start("ada", "first", end), server.start("bob", "second", end)
    await _until_true(lambda: len(server.waited) == 2)
    first.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await first
    server.room(1)
    await _until_true(lambda: server.started == ["second"])
    end.set()
    await second
    assert not server.line._waiting


async def test_one_subagent_may_use_the_reserve_when_none_runs(server: _Server) -> None:
    """No running subagent can free memory then, so a wait for the reserve could last for ever."""
    end = asyncio.Event()
    server.free = START_BYTES * 2
    tasks = [server.start("ada", str(index), end) for index in range(2)]
    await _still(server, 1)
    end.set()
    await asyncio.gather(*tasks)


class _Wallet:
    """Headroom that the test counts and can refuse."""

    def __init__(self) -> None:
        """Start with nothing held."""
        self.held = 0
        self.poor = False
        self.lock = threading.Lock()

    @contextlib.contextmanager
    def hold(self, _config: ModelConfig) -> Generator[None]:
        """Hold the headroom of one subagent."""
        if self.poor:
            raise SubagentPickError("The balance is too low.")
        with self.lock:
            self.held += 1
        try:
            yield
        finally:
            with self.lock:
                self.held -= 1


def _waits(helpers: _Helpers) -> list[bool]:
    """List the wait events of a turn.

    Args:
        helpers: The turn's tool.

    Returns:
        Whether each event starts a wait.
    """
    return [mark["data"]["waiting"] for mark in helpers.marks if mark["event"] == SUBAGENT_WAITING_EVENT]


async def test_a_waiting_tagged_model_counts_as_started_and_holds_no_money(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    """The forcing rule sees it, no model runs, and it starts by itself when memory is free."""
    wallet = _Wallet()
    helpers = _Helpers(monkeypatch, tags=(_WIDE,), hold=wallet.hold, line=server.line)
    helpers.release.clear()
    assert helpers.tagged.refuse() is not None
    call = asyncio.create_task(helpers.run("look", model=_WIDE["value"]))
    await _until_true(lambda: _waits(helpers) == [True])
    assert helpers.tagged.refuse() is None
    assert (wallet.held, helpers.running) == (0, 0)
    (run,) = helpers.runs.all()
    assert "free memory" in run_state(run)["waits_for"]
    server.room(1)
    await _until_true(lambda: helpers.running == 1)
    assert wallet.held == 1
    assert "waits_for" not in run_state(run)
    names = [mark["event"] for mark in helpers.marks]
    assert _waits(helpers) == [True, False]
    assert names.index(SUBAGENT_BEGAN_EVENT) == 2
    helpers.release.set()
    assert "did look" in await call
    assert wallet.held == 0
    assert not server.line._running


async def test_a_stop_removes_a_waiting_subagent(monkeypatch: pytest.MonkeyPatch, server: _Server) -> None:
    """The user's Stop ends the wait at once, and no process and no headroom stay."""
    wallet = _Wallet()
    helpers = _Helpers(monkeypatch, hold=wallet.hold, line=server.line)
    call = asyncio.create_task(helpers.run("look"))
    await _until_true(lambda: _waits(helpers) == [True])
    (run,) = helpers.runs.all()
    get_subagent_stops().stop(run.call_id, "ada")
    assert "did look" not in await call
    await _until_true(lambda: not server.line._waiting)
    server.room(5)
    await asyncio.sleep(0.1)
    assert (run.state, wallet.held, helpers.inputs) == ("stopped", 0, [])


async def test_an_empty_wallet_after_the_wait_starts_nothing(monkeypatch: pytest.MonkeyPatch, server: _Server) -> None:
    """The balance can go down during the wait, so the start checks it again."""
    wallet = _Wallet()
    helpers = _Helpers(monkeypatch, hold=wallet.hold, line=server.line)
    call = asyncio.create_task(helpers.run("look"))
    await _until_true(lambda: _waits(helpers) == [True])
    wallet.poor = True
    server.room(1)
    with pytest.raises(RuntimeError, match="balance is too low"):
        await call
    assert (helpers.inputs, wallet.held) == ([], 0)
    assert not server.line._running


@pytest.mark.parametrize("model", ["codex-cli/gpt", "openrouter/b/wide"])
async def test_a_mac_never_waits(monkeypatch: pytest.MonkeyPatch, server: _Server, model: str) -> None:
    """The Mac gives no line, and a CLI's process does not run on the server."""
    helpers = _Helpers(monkeypatch, line=server.line if model.startswith("codex") else None)
    assert "look" in await helpers.run("look", model=model)
    assert _waits(helpers) == []


async def test_a_helpers_next_task_waits_for_its_own_first_task_only(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    """A running subagent always ends, and its next task then gets a place too."""
    server.room(1)
    helpers = _Helpers(monkeypatch, line=server.line)
    helpers.release.clear()
    first = asyncio.create_task(helpers.run("one"))
    await _until_true(lambda: helpers.running == 1)
    (run,) = helpers.runs.all()
    second: asyncio.Task[Any] = asyncio.create_task(helpers.run("two", helper=run.helper))
    other: asyncio.Task[Any] = asyncio.create_task(helpers.run("three"))
    await _until_true(lambda: True in _waits(helpers))
    helpers.release.set()
    async with asyncio.timeout(10):
        reports = await asyncio.gather(first, second, other)
    assert [f"did {task}" in report for task, report in zip(("one", "two", "three"), reports, strict=True)] == [
        True
    ] * 3


def test_an_ended_subagent_holds_no_wallet_headroom() -> None:
    """The end gives the hold back, also when a thread still checks the wallet for a start that a Stop ended."""
    held: list[int] = []

    @contextlib.contextmanager
    def hold() -> Generator[None]:
        """Hold one amount until the block ends."""
        held.append(1)
        try:
            yield
        finally:
            held.pop()

    headroom = _HeldHeadroom(hold)
    assert held
    headroom.close()
    assert not held
    headroom.take()
    assert not held
