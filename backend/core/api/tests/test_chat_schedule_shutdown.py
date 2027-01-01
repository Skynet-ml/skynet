"""A deploy lets running scheduled chats finish, tested with a real uvicorn process and SIGTERM.

Uvicorn closes its address and then the lifespan as soon as its own signal handler ran. Only a
real server shows how long a running turn really gets, and whether it still reaches its tools.
"""

from __future__ import annotations

import http.client
import multiprocessing
import os
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    Base,
    BillingCustomerModel,
    ChatScheduleModel,
    UserModel,
    WalletLedgerModel,
)
from ...worker.chat_schedules import NewSchedule, create_schedule

_BACKEND = Path(__file__).parents[3]
_USER = "alice@example.com"
_MARKS = frozenset({"turn", "stuck", "claim", "cut", "replying", "told", "sweeper", "ended"})

_SERVER = """
import asyncio
import contextlib
import sys
import time
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import patch
import httpx
import uvicorn
from fastapi.responses import StreamingResponse
from sqlalchemy import create_engine
from core.api import app as app_mod
from core.api import remote_mcp_repo
from core.api.app import create_app
from core.api.routers import _helpers as helpers_mod
from core.api.routers import generalist_agent as agent_mod
from core.api.routers._helpers import sse_from_events, stream_with_llm_metering
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.billing import openrouter_prices
from core.config import settings
from core.registry import ServiceRegistry
from core.service_gateway.agents.chat_stop import TurnEnd
from core.worker import chat_schedule_runner as runner_mod

port, database, mode, grace, need = int(sys.argv[1]), sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5])
case, app_mod._STOP_SECONDS = sys.argv[6], float(sys.argv[7])
settings.local_mode = mode == "local"
# The tests' own switch does not reach this process, and a slow price request takes the time of the stop.
openrouter_prices.fetch_enabled = False
runner_mod.SWEEP_SECONDS = 0.1
runner_mod.turn_may_run = lambda _chat: False
store = SimpleNamespace(engine=create_engine(database, connect_args={"timeout": 30}))
chats = SimpleNamespace(engine=create_engine(sys.argv[8], connect_args={"timeout": 30}))
close = runner_mod.ChatScheduleRunner.close
meter = helpers_mod.meter_llm_run


def mark(name):
    print(name, time.monotonic(), flush=True)


class Runner(runner_mod.ChatScheduleRunner):
    def __init__(self, _store):
        super().__init__(store)
        Runner.made = self

    def close(self, *args, **kwargs):
        # Only the hosted server leaves the grace to the runner.
        if not args:
            kwargs.setdefault("grace", grace)
        close(self, *args, **kwargs)

    def _claim(self, *args):
        mark("claim")
        return super()._claim(*args)


class Turn:
    def __init__(self, on_event):
        self.on_event = on_event
        self.body_iterator = self.stream()
        self.conversation_id = None
        self.turn_end = TurnEnd()

    async def stream(self):
        mark("turn")
        if case == "compaction":
            try:
                async for _event in compact():
                    pass
            finally:
                self.on_event({"event": "turn_stats", "data": {"stats": {"cents": 5}}})
        try:
            await asyncio.sleep(need)
            # The agent reaches its tools through this same server.
            async with httpx.AsyncClient() as client:
                await client.get(f"http://127.0.0.1:{port}/health")
        except asyncio.CancelledError:
            mark("cut")
            if case == "cleanup":
                await asyncio.sleep(600)
            self.on_event({"event": "turn_stats", "data": {"stats": {"cents": 5}}})
            raise
        self.on_event({"event": "done", "data": {"stats": {"cents": 7}}})
        yield b""

    async def close(self):
        pass


def slow_meter(*args, **kwargs):
    # Longer than the request and the rest of the stop take.
    time.sleep(1)
    return meter(*args, **kwargs)


def slow_summary(*_args, **_kwargs):
    # A model call in a thread: no cancel ends it.
    time.sleep(10)
    return "summary"


def compact():
    return agent_mod._compaction_events(
        model_config=None, usage_sink=[], turns=[], previous_summary=None, instructions=None, window=1000,
        compact_window=1000, tokens_before=1, kept_history=[], user_message="", reason="threshold", result={},
    )


async def start_turn(_run, on_event):
    return Turn(on_event)


async def endless():
    async def ticks():
        while True:
            yield b"x"
            await asyncio.sleep(0.05)

    return StreamingResponse(ticks())


async def chat():
    # An ordinary chat, with the real steps that store its reply and debit its cost.
    usage = {"prompt_tokens": 100_000, "completion_tokens": 40_000}

    async def reply():
        yield {"event": "message_patch", "data": {"chunk": "Half a reply"}}
        try:
            mark("replying")
            await asyncio.sleep(600)
        finally:
            mark("told")

    metered = stream_with_llm_metering(
        reply(), job_store=chats, username="alice@example.com", description="Agent chat",
        usage_sink=[SimpleNamespace(history=[{"usage": usage}], model="openrouter/test/unpriced")],
    )
    saved = agent_mod._wrap_with_persistence(metered, job_store=chats, conversation_id="ordinary", title="t")
    return StreamingResponse(sse_from_events(saved))


class SlowSweeper:
    def stop(self):
        mark("sweeper")
        time.sleep(2)


async def stuck():
    mark("stuck")
    await asyncio.sleep(600)


with (
    patch("core.api.app.get_job_store", return_value=_make_mock_job_store()),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
    patch("core.api.app.start_tree_compactor"),
    patch("core.api.app.ChatScheduleRunner", Runner),
    patch.object(agent_mod, "queue_conversation_embed", lambda *_args, **_kwargs: None),
    patch.object(helpers_mod, "meter_llm_run", slow_meter),
    patch.object(agent_mod.compaction, "summarize", slow_summary),
    patch.object(agent_mod, "build_turn_lm", lambda _config: SimpleNamespace(history=[])),
    patch.object(agent_mod, "metering_token_source", lambda _config: None),
    contextlib.ExitStack() as patches,
):
    if case == "sweepers":
        for name in ("orphan_recovery", "stale_conversation", "staged_dataset", "notification_hold", "continuous"):
            patches.enter_context(patch(f"core.api.app.start_{name}_sweeper", lambda *_args: SlowSweeper()))
    if case == "judge":
        remote_mcp_repo._DRAIN_SECONDS = 4
        remote_mcp_repo._IN_FLIGHT.add(Future())
    app = create_app(registry=ServiceRegistry())
    app.add_api_route("/endless", endless)
    app.add_api_route("/stuck", stuck)
    app.add_api_route("/chat", chat)
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(served):
        async with inner(served) as state:
            yield state
        mark("ended")

    app.router.lifespan_context = lifespan
    Runner.made.start_turn = start_turn
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
"""


# Each case needs its own process, and the import of the app takes most of a start. A fork server imports it once.
# A fork is not safe on a Mac, so each process there imports the app itself.
_PROCESSES = multiprocessing.get_context("forkserver" if sys.platform == "linux" else "spawn")
if sys.platform == "linux":
    _PROCESSES.set_forkserver_preload(["core.api.app", "core.api.tests.test_app_integration", __name__])


def _run_script(script: str, args: list[str], home: str, output: Connection) -> None:
    """Run a backend's code in this new process, as ``python -c`` does.

    Args:
        script: The backend's code.
        args: The code's arguments.
        home: The empty home and temporary folder.
        output: The pipe that becomes the standard output.
    """
    os.dup2(output.fileno(), 1)
    # The test sees the end of the output only when no copy of the pipe stays open.
    output.close()
    os.environ.update(HOME=home, TMPDIR=home, PYTHONPATH=str(_BACKEND))
    # The import of the app may read the temporary folder of the fork server.
    tempfile.tempdir = None
    os.chdir(_BACKEND)
    sys.argv = ["-c", *args]
    exec(compile(script, "<backend>", "exec"), {"__name__": "__main__"})


class _Deploy:
    """One backend process with a running scheduled turn, and its database."""

    def __init__(self, folder: Path) -> None:
        """Create the database with two loops, of which the first is due.

        Args:
            folder: The test's folder.
        """
        self.url = f"sqlite:///{folder / 'schedules.db'}"
        # The ordinary chat has its own file, because a SQLite lock on the schedules would lock it too.
        self.chat_url = f"sqlite:///{folder / 'chat.db'}"
        self.marks: dict[str, list[float]] = {}
        self._reader: threading.Thread | None = None
        self.engine: Engine = create_engine(self.url, connect_args={"timeout": 30})
        self.process: BaseProcess | None = None
        self.output: Connection | None = None
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        Base.metadata.create_all(self.engine)
        self.chat_engine: Engine = create_engine(self.chat_url, connect_args={"timeout": 30})
        Base.metadata.create_all(self.chat_engine)
        with Session(self.chat_engine) as session:
            session.add(AgentConversationModel(id="ordinary", username=_USER, title="t"))
            session.add(BillingCustomerModel(username=_USER, stripe_customer_id="cus_a", balance_cents=100_000))
            session.commit()
        now = datetime.now(UTC)
        loop = NewSchedule(title="t", prompt="p", kind="interval", interval=timedelta(minutes=10), trust_mode="auto")
        with Session(self.engine) as session:
            session.add(UserModel(email=_USER, name="a", password_hash="x"))
            for chat in ("first", "second"):
                session.add(AgentConversationModel(id=chat, username=_USER, title=chat))
            session.flush()
            create_schedule(session, _USER, "first", loop, now - timedelta(minutes=11))
            create_schedule(session, _USER, "second", loop, now)
            session.commit()

    def start(
        self,
        folder: Path,
        mode: str,
        grace: float,
        need: float,
        *,
        case: str = "",
        limit: float = 105.0,
        until: str = "turn",
    ) -> None:
        """Start the server and wait until it reached a point.

        Args:
            folder: The empty home folder.
            mode: ``cloud`` or ``local``.
            grace: Seconds that the hosted server gives a turn.
            need: Seconds that the turn needs.
            case: What goes wrong at the stop.
            limit: Seconds from the signal to the end of the lifespan.
            until: The mark to wait for.
        """
        arguments = [str(self.port), self.url, mode, str(grace), str(need), case, str(limit), self.chat_url]
        self.output, output = _PROCESSES.Pipe(duplex=False)
        self.process = _PROCESSES.Process(target=_run_script, args=(_SERVER, arguments, str(folder), output))
        self.process.start()
        output.close()
        self._reader = threading.Thread(target=self._read_marks, daemon=True)
        self._reader.start()
        self.wait_for(until)

    def _read_marks(self) -> None:
        """Collect the times that the server prints; both processes read the same monotonic clock."""
        assert self.output is not None
        with open(self.output.fileno(), closefd=False) as lines:
            for line in lines:
                name, _, at = line.strip().partition(" ")
                if name in _MARKS:
                    self.marks.setdefault(name, []).append(float(at))

    def wait_for(self, name: str) -> float:
        """Wait for a mark of the server.

        Args:
            name: The mark.

        Returns:
            Its first time.
        """
        assert self._reader is not None
        # A server that ends closes its output, so this limit is only for a hang. On a loaded computer the start alone
        # took more than 180 s (SKY-1437).
        end = time.monotonic() + 600
        while name not in self.marks and self._reader.is_alive():
            assert time.monotonic() < end, name
            time.sleep(0.02)
        assert name in self.marks, f"the server ended before {name}"
        return self.marks[name][0]

    def open_chat(self) -> None:
        """Start an ordinary chat turn and leave its stream open."""
        reading = threading.Event()
        threading.Thread(target=_read_endless, args=(self.port, reading, "/chat"), daemon=True).start()
        assert reading.wait(10)
        # The chat's first event goes out before its reply starts, and a stop between the two has nothing to store.
        self.wait_for("replying")

    def signal(self) -> float:
        """Send SIGTERM.

        Returns:
            Its time.
        """
        assert self.process is not None
        assert self.process.pid is not None
        begin = time.monotonic()
        os.kill(self.process.pid, signal.SIGTERM)
        return begin

    def wait(self, timeout: float) -> None:
        """Wait for the exit.

        Args:
            timeout: Seconds after which a server that still runs fails the test.
        """
        assert self.process is not None
        self.process.join(timeout)
        assert self.process.exitcode is not None, "the backend did not stop"

    def stored_chat(self) -> tuple[list[str], list[bool]]:
        """Read what the ordinary chat stored.

        Returns:
            Its replies, and for each debit whether it took money.
        """
        with Session(self.chat_engine) as session:
            replies = session.scalars(select(AgentMessageModel.content).where(AgentMessageModel.role == "assistant"))
            return list(replies), [cents < 0 for cents in session.scalars(select(WalletLedgerModel.delta_cents))]

    def stop(self) -> float:
        """Send SIGTERM, make the second loop due, and wait for the exit.

        Returns:
            The seconds until the exit.
        """
        begin = self.signal()
        # A server that still claims runs would take this one within its next sweep.
        time.sleep(0.3)
        with Session(self.engine) as session:
            due = datetime.now(UTC) - timedelta(minutes=1)
            session.execute(
                update(ChatScheduleModel).where(ChatScheduleModel.conversation_id == "second").values(next_at=due)
            )
            session.commit()
        self.wait(timeout=60)
        return time.monotonic() - begin

    def row(self, chat: str) -> ChatScheduleModel:
        """Read a chat's loop.

        Args:
            chat: The chat.

        Returns:
            A detached row.
        """
        with Session(self.engine, expire_on_commit=False) as session:
            return session.scalars(select(ChatScheduleModel).where(ChatScheduleModel.conversation_id == chat)).one()


@pytest.fixture
def deploy(tmp_path: Path) -> Iterator[Callable[..., _Deploy]]:
    """Give a way to start one server, and end it after the test.

    Args:
        tmp_path: The test's folder.

    Yields:
        A function of the mode, the grace, the turn's length and the options of :meth:`_Deploy.start`.
    """
    built = _Deploy(tmp_path)

    def start(mode: str, grace: float, need: float, **options: Any) -> _Deploy:
        """Start the server.

        Args:
            mode: ``cloud`` or ``local``.
            grace: Seconds that the hosted server gives a turn.
            need: Seconds that the turn needs.
            **options: Passed on.

        Returns:
            The running server.
        """
        built.start(tmp_path, mode, grace, need, **options)
        return built

    yield start
    if built.process is not None:
        if built.process.exitcode is None:
            built.process.kill()
        built.process.join()
        if built._reader is not None:
            built._reader.join(10)
        if built.output is not None:
            built.output.close()
    built.engine.dispose()
    built.chat_engine.dispose()


def _read_endless(port: int, reading: threading.Event, path: str = "/endless") -> None:
    """Hold one response stream open until the server ends it.

    Args:
        port: The server's port.
        reading: Set after the first bytes.
        path: The stream.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    connection.request("GET", path)
    reply = connection.getresponse()
    try:
        while reply.read(1):
            reading.set()
    except (http.client.HTTPException, OSError):
        pass
    finally:
        connection.close()


@pytest.mark.parametrize("stream", [False, True], ids=["idle", "open-stream"])
def test_a_deploy_lets_a_running_turn_finish(deploy: Callable[..., _Deploy], stream: bool) -> None:
    """The turn ends with its last tool call and its reply, nothing new starts, and the exit follows at once."""
    server = deploy("cloud", 60.0, 2.5)
    if stream:
        reading = threading.Event()
        threading.Thread(target=_read_endless, args=(server.port, reading), daemon=True).start()
        assert reading.wait(10)
    took = server.stop()
    row = server.row("first")
    assert (row.last_error, row.total_cents, row.lease_token, row.run_count) == (None, 7, None, 1)
    assert server.row("second").run_count == 0
    assert took < 20


def test_a_deploy_cuts_a_long_turn_at_the_end_of_the_grace(deploy: Callable[..., _Deploy]) -> None:
    """The turn gets the whole grace, and the cut still stores its cost."""
    server = deploy("cloud", 2.0, 600.0)
    took = server.stop()
    row = server.row("first")
    assert (row.last_error, row.total_cents, row.lease_token) == ("interrupted", 5, None)
    assert server.row("second").run_count == 0
    assert 2.0 <= took < 20


def test_the_mac_app_does_not_wait_for_a_running_turn(deploy: Callable[..., _Deploy]) -> None:
    """The app kills its backend after 15 s, so the turn is cut at once, also while a request keeps the server open."""
    server = deploy("local", 60.0, 600.0)
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=60)
    connection.request("GET", "/stuck")
    server.wait_for("stuck")
    server.signal()
    end = time.monotonic() + 10
    while server.row("first").lease_token is not None and time.monotonic() < end:
        time.sleep(0.1)
    row = server.row("first")
    assert (row.last_error, row.total_cents, row.lease_token) == ("interrupted", 5, None)
    connection.close()


def test_an_ordinary_chat_stops_at_once_without_a_scheduled_turn(
    deploy: Callable[..., _Deploy], tmp_path: Path
) -> None:
    """The scheduler adds no delay when it runs nothing, and the exit waits for the chat's debit (SCH-f-1)."""
    with Session(create_engine(f"sqlite:///{tmp_path / 'schedules.db'}")) as session:
        session.execute(update(ChatScheduleModel).values(next_at=datetime.now(UTC) + timedelta(hours=1)))
        session.commit()
    server = deploy("cloud", 60.0, 1.0, until="claim")
    server.open_chat()
    begin = server.signal()
    assert server.wait_for("told") - begin < 1.0
    assert server.wait_for("ended") - begin < 5.0
    assert server.stored_chat() == (["Half a reply"], [True])


def test_a_claim_that_the_database_blocks_does_not_hold_ordinary_chats(
    deploy: Callable[..., _Deploy], tmp_path: Path
) -> None:
    """The chat is told to stop at once, and the lifespan leaves the claim at its deadline (SCH-f-1)."""
    lock = sqlite3.connect(tmp_path / "schedules.db", isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        server = deploy("cloud", 60.0, 1.0, limit=3.0, until="claim")
        server.open_chat()
        begin = server.signal()
        assert server.wait_for("told") - begin < 1.0
        assert 2.5 <= server.wait_for("ended") - begin < 5.0
        assert server.stored_chat() == (["Half a reply"], [True])
        # The process does not wait for the blocked thread, and nothing of its claim is stored.
        server.wait(timeout=5)
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    assert "turn" not in server.marks
    row = server.row("first")
    assert (row.lease_token, row.run_count) == (None, 0)


@pytest.mark.parametrize("limit", [30.0, 5.0], ids=["ends-in-time", "too-long"])
def test_a_turn_in_a_compaction_call_does_not_hold_ordinary_chats(deploy: Callable[..., _Deploy], limit: float) -> None:
    """No cancel ends the model call of 10 s, so only the cut turn waits for it, until the deadline (SCH-f-1)."""
    server = deploy("cloud", 1.5, 600.0, case="compaction", limit=limit)
    server.open_chat()
    begin = server.signal()
    assert 1.4 <= server.wait_for("told") - begin < 2.5
    assert server.wait_for("ended") - begin < (13.0 if limit > 10 else 7.0)
    assert server.stored_chat() == (["Half a reply"], [True])
    server.wait(timeout=5)
    row = server.row("first")
    if limit > 10:
        assert (row.last_error, row.total_cents, row.lease_token) == ("interrupted", 5, None)
    else:
        # The lease runs out, and the next worker counts the run as lost with an unknown cost.
        assert row.lease_token is not None


def test_a_cleanup_that_hangs_does_not_hold_ordinary_chats(deploy: Callable[..., _Deploy]) -> None:
    """The lifespan leaves the cut turn at its deadline, and its lease shows the next worker a lost run (SCH-f-1)."""
    server = deploy("cloud", 1.5, 600.0, case="cleanup", limit=5.0)
    server.open_chat()
    begin = server.signal()
    assert 1.4 <= server.wait_for("told") - begin < 2.5
    assert 4.5 <= server.wait_for("ended") - begin < 7.0
    assert server.stored_chat() == (["Half a reply"], [True])
    server.wait(timeout=5)
    row = server.row("first")
    assert row.lease_token is not None
    assert row.total_cents == 0


def test_the_judge_wait_counts_from_the_signal(deploy: Callable[..., _Deploy]) -> None:
    """A score that hangs gets 4 s from the signal, not 4 s after the turn's grace of 3 s (SCH-f-2)."""
    server = deploy("cloud", 3.0, 600.0, case="judge")
    begin = server.signal()
    assert 3.5 <= server.wait_for("ended") - begin < 5.5


def test_slow_sweepers_stop_only_until_the_deadline(deploy: Callable[..., _Deploy]) -> None:
    """Five sweepers need 2 s each; the deadline of 3 s lets two of them start their stop (SCH-f-1)."""
    server = deploy("cloud", 0.0, 600.0, case="sweepers", limit=3.0)
    begin = server.signal()
    assert server.wait_for("ended") - begin < 5.5
    assert len(server.marks["sweeper"]) == 2
