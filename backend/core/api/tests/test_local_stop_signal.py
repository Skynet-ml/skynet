"""The Mac app's stop signal ends every shell, tested with a real uvicorn process.

Uvicorn waits for open requests before the lifespan ends, so only a real server shows that a
request that waits on a shell does not hold the stop back.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest

_BACKEND = Path(__file__).parents[3]
# The Mac app waits 15 s. A shell needs at most 2 s of grace, so a much lower limit must hold.
_LIMIT_SECONDS = 8.0
_PROMPT = "ready> "

_SERVER = """
import sys
from unittest.mock import patch
import uvicorn
from core.api.app import create_app
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import local_terminal
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.config import settings
from core.registry import ServiceRegistry

settings.local_mode = True
local_terminal.owns_chat = lambda *args: True
with (
    patch("core.api.app.get_job_store", return_value=_make_mock_job_store()),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
):
    app = create_app(registry=ServiceRegistry())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""

# The real app, response, save and signals. Only the turn's events are fake: a helper and a CLI's command work on.
_TURN_SERVER = """
import asyncio, sys
from unittest.mock import patch
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from core.api.app import create_app
from core.api.routers import generalist_agent as agent
from core.api.routers._helpers import sse_from_events
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.api.tests.test_generalist_persistence import _StubStore, _helper_start
from core.config import settings
from core.local.chat_providers import kept_clis
from core.registry import ServiceRegistry
from core.storage.models import AgentConversationModel, AgentMessageModel, Base

settings.local_mode = sys.argv[2] == "local"
engine = create_engine("sqlite:///" + sys.argv[3])
Base.metadata.create_all(engine)
agent.queue_conversation_embed = lambda *args, **kwargs: None
with Session(engine) as session:
    session.add(AgentConversationModel(id="c", username="u", title="hi"))
    session.add(AgentMessageModel(id=1, conversation_id="c", role="user", content="ask"))
    session.commit()

async def turn():
    yield _helper_start("a" * 12)
    if sys.argv[4] == "reply":
        yield {"event": "message_patch", "data": {"chunk": "The reply"}}
    yield {"event": "tool_start", "data": {"id": "b", "tool": "Bash", "arguments": {}, "kind": "command"}}
    yield {"event": "tool_start", "data": {"id": "t", "tool": "lookup", "arguments": {}}}
    await asyncio.sleep(3600)

async def closed():
    pass

async def stream():
    events = agent._wrap_with_persistence(
        turn(), job_store=_StubStore(engine), conversation_id="c", title="hi", user_message_id=1
    )
    return agent._TurnStreamingResponse(sse_from_events(events), "c", (events,), closed, media_type="text/event-stream")

async def keep():
    call = {"id": "w", "tool": "Bash", "status": "done", "payload": {"background": True}}
    with Session(engine) as session:
        session.add(AgentMessageModel(id=2, conversation_id="c", role="assistant", content="ok", tool_calls=[call]))
        session.commit()
    ends = agent._TurnEnds(engine, "c")
    ends.release()
    proc = await asyncio.create_subprocess_exec("sleep", "300", start_new_session=True)
    kept_clis.kept["s"] = kept_clis.KeptCli(
        provider_id="fake", proc=proc, loop=asyncio.get_running_loop(), open_tasks={"t"}, task_calls={"t": "w"},
        on_background_end=ends.record,
    )
    return {"pid": proc.pid}

with (
    patch("core.api.app.get_job_store", return_value=_make_mock_job_store()),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
):
    app = create_app(registry=ServiceRegistry())
    app.add_api_route("/test-turn", stream)
    app.add_api_route("/test-keep", keep)
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning", timeout_graceful_shutdown=1)
"""


class _Server:
    """One backend process and the calls the tests make to it."""

    def __init__(self, process: subprocess.Popen[bytes], port: int) -> None:
        """Keep the process and its address.

        Args:
            process: The backend.
            port: Its port.
        """
        self.process = process
        self.base = f"http://127.0.0.1:{port}"

    def call(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request.

        Args:
            path: The path and query.
            body: The JSON body; ``None`` sends a GET.

        Returns:
            The JSON reply.
        """
        request = urllib.request.Request(
            self.base + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"content-type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=90) as reply:
            return json.loads(reply.read())

    def stop(self, sig: signal.Signals) -> float:
        """Send a stop signal and wait for the exit.

        Args:
            sig: The signal.

        Returns:
            The seconds until the exit.
        """
        start = time.monotonic()
        self.process.send_signal(sig)
        self.process.wait(timeout=30)
        return time.monotonic() - start


@contextlib.contextmanager
def _running(tmp_path: Path, script: str, *args: str) -> Generator[_Server]:
    """Start a backend on a free port with an empty home folder.

    Args:
        tmp_path: The test's folder.
        script: The backend's code.
        *args: The code's arguments after the port.

    Yields:
        The running server.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (tmp_path / ".bash_profile").write_text(f"PS1='{_PROMPT}'\n")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "SHELL": "/bin/bash",
        "PYTHONPATH": str(_BACKEND),
    }
    process = subprocess.Popen([sys.executable, "-c", script, str(port), *args], cwd=_BACKEND, env=env)
    found = _Server(process, port)
    try:
        deadline = time.monotonic() + 90
        while True:
            assert process.poll() is None
            assert time.monotonic() < deadline
            try:
                found.call("/health")
                break
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.1)
        yield found
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[_Server]:
    """Start the local-mode backend.

    Args:
        tmp_path: The test's folder.

    Yields:
        The running server.
    """
    with _running(tmp_path, _SERVER) as found:
        yield found


def _prompt_offset(server: _Server) -> int:
    """Wait for the shell's prompt, the last output of a shell that waits.

    Args:
        server: The backend.

    Returns:
        The output offset after the prompt.
    """
    deadline = time.monotonic() + 60
    shown = ""
    offset = 0
    while not shown.endswith(_PROMPT):
        assert time.monotonic() < deadline, shown
        reply = server.call(f"/local/terminal/c/output?since={offset}")
        shown += reply["data"]
        offset = reply["offset"]
    return offset


def _pid(path: Path) -> int:
    """Wait for a job to write its pid.

    Args:
        path: The file the job writes.

    Returns:
        The pid.
    """
    deadline = time.monotonic() + 20
    while not path.exists() or not path.read_text().strip():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return int(path.read_text())


def _alive(pid: int) -> bool:
    """Tell whether a process runs.

    Args:
        pid: The process.

    Returns:
        ``True`` while it runs.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_idle_shell_and_open_tab_do_not_delay_the_stop(server: _Server, tmp_path: Path) -> None:
    """A tab that waits for output wakes when the stop signal arrives, and no hook files stay."""
    server.call("/local/terminal/c", {})
    offset = _prompt_offset(server)
    assert list(tmp_path.glob("skynet-shell-*"))
    replies: list[dict[str, Any]] = []
    poll = threading.Thread(target=lambda: replies.append(server.call(f"/local/terminal/c/output?since={offset}")))
    poll.start()
    time.sleep(0.5)
    assert server.stop(signal.SIGTERM) < _LIMIT_SECONDS
    poll.join(timeout=5)
    assert replies
    assert replies[0]["status"] != "running"
    assert not list(tmp_path.glob("skynet-shell-*"))


@pytest.mark.parametrize(
    ("sig", "trap"),
    [(signal.SIGTERM, ""), (signal.SIGTERM, 'trap "" HUP; '), (signal.SIGINT, 'trap "" HUP; ')],
)
def test_agent_wait_does_not_keep_a_job_alive(server: _Server, tmp_path: Path, sig: signal.Signals, trap: str) -> None:
    """The agent's 60 s wait wakes, and its job ends, also a job that ignores the hangup."""
    pid_file = tmp_path / "pid"
    command = f"/bin/sh -c '{trap}echo $$ > {pid_file}; exec sleep 300'"
    replies: list[dict[str, Any]] = []
    body = {"conversation_id": "c", "command": command, "wait_seconds": 60}
    run = threading.Thread(target=lambda: replies.append(server.call("/agent/terminal/run", body)))
    run.start()
    job = _pid(pid_file)
    try:
        assert server.stop(sig) < _LIMIT_SECONDS
        run.join(timeout=5)
        assert replies
        assert not _alive(job)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(job, signal.SIGKILL)


@pytest.mark.parametrize("mode", ["local", "hosted"])
@pytest.mark.parametrize("written", ["nothing", "reply"])
def test_a_quit_stores_running_work_as_lost(tmp_path: Path, mode: str, written: str) -> None:
    """The stop signal cuts the open turn off: its helper and command are lost, and its other call failed."""
    database = tmp_path / "chat.db"
    with (
        _running(tmp_path, _TURN_SERVER, mode, str(database), written) as server,
        urllib.request.urlopen(server.base + "/test-turn", timeout=90) as reply,
    ):
        assert any(b"lookup" in line for line in reply)
        server.stop(signal.SIGTERM)
    with contextlib.closing(sqlite3.connect(database)) as rows:
        ((content, stored),) = rows.execute(
            "SELECT content, tool_calls FROM agent_messages WHERE role = 'assistant'"
        ).fetchall()
    helper, command, lookup = json.loads(stored)
    assert content == ("The reply" if written == "reply" else "")
    assert (helper["status"], helper["payload"]["backgroundEnd"], helper["payload"]["backgroundReason"]) == (
        "error",
        "lost",
        "app_closed",
    )
    assert (command["status"], command["payload"]["backgroundEnd"], command["payload"]["backgroundReason"]) == (
        "done",
        "lost",
        "app_closed",
    )
    assert lookup["status"] == "error"
    assert "backgroundEnd" not in (lookup["payload"] or {})


def test_a_quit_between_turns_stores_that_the_app_closed(tmp_path: Path) -> None:
    """The stop signal kills a kept CLI, and its chat stores the cause before the backend exits."""
    database = tmp_path / "chat.db"
    with _running(tmp_path, _TURN_SERVER, "local", str(database), "") as server:
        cli = server.call("/test-keep")["pid"]
        assert server.stop(signal.SIGTERM) < _LIMIT_SECONDS
        with pytest.raises(ProcessLookupError):
            os.kill(cli, 0)
    with contextlib.closing(sqlite3.connect(database)) as rows:
        ((stored,),) = rows.execute("SELECT tool_calls FROM agent_messages WHERE role = 'assistant'").fetchall()
    [call] = json.loads(stored)
    assert (call["payload"].get("backgroundEnd"), call["payload"].get("backgroundReason")) == ("lost", "app_closed")
