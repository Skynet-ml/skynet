"""A deploy lets running scheduled chats finish, tested with a real uvicorn process and SIGTERM.

Uvicorn closes its address and then the lifespan as soon as its own signal handler ran. Only a
real server shows how long a running turn really gets, and whether it still reaches its tools.
"""

from __future__ import annotations

import http.client
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...storage.models import AgentConversationModel, Base, ChatScheduleModel, UserModel
from ...worker.chat_schedules import NewSchedule, create_schedule

_BACKEND = Path(__file__).parents[3]
_USER = "alice@example.com"

_SERVER = """
import asyncio
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch
import httpx
import uvicorn
from fastapi.responses import StreamingResponse
from sqlalchemy import create_engine
from core.api.app import create_app
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.config import settings
from core.registry import ServiceRegistry
from core.worker import chat_schedule_runner as runner_mod

port, database, mode, grace, need = int(sys.argv[1]), sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5])
settings.local_mode = mode == "local"
runner_mod.SWEEP_SECONDS = 0.1
runner_mod.turn_may_run = lambda _chat: False
store = SimpleNamespace(engine=create_engine(database, connect_args={"timeout": 30}))
close = runner_mod.ChatScheduleRunner.close


class Runner(runner_mod.ChatScheduleRunner):
    def __init__(self, _store):
        super().__init__(store)
        Runner.made = self

    def close(self, *args, **kwargs):
        # Only the hosted server leaves the grace to the runner.
        if not args:
            kwargs.setdefault("grace", grace)
        close(self, *args, **kwargs)


class Turn:
    def __init__(self, on_event):
        self.on_event = on_event
        self.body_iterator = self.stream()

    async def stream(self):
        print("turn", flush=True)
        try:
            await asyncio.sleep(need)
            # The agent reaches its tools through this same server.
            async with httpx.AsyncClient() as client:
                await client.get(f"http://127.0.0.1:{port}/health")
        except asyncio.CancelledError:
            self.on_event({"event": "turn_stats", "data": {"stats": {"cents": 5}}})
            raise
        self.on_event({"event": "done", "data": {"stats": {"cents": 7}}})
        yield b""

    async def close(self):
        pass


async def start_turn(_run, on_event):
    return Turn(on_event)


async def endless():
    async def ticks():
        while True:
            yield b"x"
            await asyncio.sleep(0.05)

    return StreamingResponse(ticks())


async def stuck():
    print("stuck", flush=True)
    await asyncio.sleep(600)


with (
    patch("core.api.app.get_job_store", return_value=_make_mock_job_store()),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
    patch("core.api.app.ChatScheduleRunner", Runner),
):
    app = create_app(registry=ServiceRegistry())
    app.add_api_route("/endless", endless)
    app.add_api_route("/stuck", stuck)
    Runner.made.start_turn = start_turn
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
"""


class _Deploy:
    """One backend process with a running scheduled turn, and its database."""

    def __init__(self, folder: Path) -> None:
        """Create the database with two loops, of which the first is due.

        Args:
            folder: The test's folder.
        """
        self.url = f"sqlite:///{folder / 'schedules.db'}"
        self.engine: Engine = create_engine(self.url, connect_args={"timeout": 30})
        self.process: subprocess.Popen[str] | None = None
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        Base.metadata.create_all(self.engine)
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

    def start(self, folder: Path, mode: str, grace: float, need: float) -> None:
        """Start the server and wait until its scheduled turn runs.

        Args:
            folder: The empty home folder.
            mode: ``cloud`` or ``local``.
            grace: Seconds that the hosted server gives a turn.
            need: Seconds that the turn needs.
        """
        arguments = [str(self.port), self.url, mode, str(grace), str(need)]
        env = {**os.environ, "HOME": str(folder), "TMPDIR": str(folder), "PYTHONPATH": str(_BACKEND)}
        self.process = subprocess.Popen(
            [sys.executable, "-c", _SERVER, *arguments], cwd=_BACKEND, env=env, stdout=subprocess.PIPE, text=True
        )
        assert self.process.stdout is not None
        assert any(line == "turn\n" for line in self.process.stdout)

    def stop(self) -> float:
        """Send SIGTERM, make the second loop due, and wait for the exit.

        Returns:
            The seconds until the exit.
        """
        assert self.process is not None
        begin = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        # A server that still claims runs would take this one within its next sweep.
        time.sleep(0.3)
        with Session(self.engine) as session:
            due = datetime.now(UTC) - timedelta(minutes=1)
            session.execute(
                update(ChatScheduleModel).where(ChatScheduleModel.conversation_id == "second").values(next_at=due)
            )
            session.commit()
        self.process.wait(timeout=60)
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
def deploy(tmp_path: Path) -> Iterator[Callable[[str, float, float], _Deploy]]:
    """Give a way to start one server, and end it after the test.

    Args:
        tmp_path: The test's folder.

    Yields:
        A function of the mode, the grace and the turn's length.
    """
    built = _Deploy(tmp_path)

    def start(mode: str, grace: float, need: float) -> _Deploy:
        """Start the server.

        Args:
            mode: ``cloud`` or ``local``.
            grace: Seconds that the hosted server gives a turn.
            need: Seconds that the turn needs.

        Returns:
            The running server.
        """
        built.start(tmp_path, mode, grace, need)
        return built

    yield start
    if built.process is not None:
        if built.process.poll() is None:
            built.process.kill()
        built.process.communicate()
    built.engine.dispose()


def _read_endless(port: int, reading: threading.Event) -> None:
    """Hold one response stream open until the server ends it.

    Args:
        port: The server's port.
        reading: Set after the first bytes.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    connection.request("GET", "/endless")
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
    assert row.unknown_day is None
    assert server.row("second").run_count == 0
    assert 2.0 <= took < 20


def test_the_mac_app_does_not_wait_for_a_running_turn(deploy: Callable[..., _Deploy]) -> None:
    """The app kills its backend after 15 s, so the turn is cut at once, also while a request keeps the server open."""
    server = deploy("local", 60.0, 600.0)
    assert server.process is not None
    assert server.process.stdout is not None
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=60)
    connection.request("GET", "/stuck")
    assert any(line == "stuck\n" for line in server.process.stdout)
    server.process.send_signal(signal.SIGTERM)
    end = time.monotonic() + 10
    while server.row("first").lease_token is not None and time.monotonic() < end:
        time.sleep(0.1)
    row = server.row("first")
    assert (row.last_error, row.total_cents, row.lease_token) == ("interrupted", 5, None)
    connection.close()
