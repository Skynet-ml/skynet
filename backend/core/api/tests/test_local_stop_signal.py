"""The Mac app's stop signal ends every shell, tested with a real uvicorn process.

Uvicorn waits for open requests before the lifespan ends, so only a real server shows that a
request that waits on a shell does not hold the stop back.
"""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Generator, Iterator
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ...service_gateway.agents.subagents import SUBAGENT_TOOL
from ...storage.models import AgentConversationModel
from ..routers.agent_history import conversation_detail
from .turn_ends import fork_chat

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
    patch("core.api.app.start_tree_compactor"),
):
    app = create_app(registry=ServiceRegistry())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""

# The real app, response, stop route, save and signals. Only the turn's events are fake: a helper and a command
# that work on. Chat c has a user's turn, and chat w has a turn that a background end started.
_TURN_SERVER = """
import asyncio, os, sys, time
from unittest.mock import patch
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from core.api.app import create_app
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import generalist_agent as agent
from core.api.routers._helpers import sse_from_events
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.api.tests.test_generalist_persistence import _StubStore, _helper_start
from core.api.tests.test_late_reply_order import honor_row_locks
from core.config import settings
from core.local.chat_providers import kept_clis
from core.registry import ServiceRegistry
from core.service_gateway.agents.chat_stop import TurnEnd
from core.storage.models import AgentConversationModel, AgentMessageModel, Base

settings.local_mode = sys.argv[2] == "local"
engine = create_engine("sqlite:///" + sys.argv[3])
honor_row_locks(engine)
Base.metadata.create_all(engine)
agent.queue_conversation_embed = lambda *args, **kwargs: None
with Session(engine) as session:
    # A second process on the same database is another API task.
    for row, chat in enumerate("" if session.get(AgentConversationModel, "c") else "cw", 1):
        session.add(AgentConversationModel(id=chat, username="u", title="hi"))
        session.add(AgentMessageModel(id=row, conversation_id=chat, role="user", content="ask"))
    session.commit()

_, _, mode, _, written, write, failure = sys.argv
store_reply = agent._persist_assistant_turn

def persist(*args, **kwargs):
    try:
        if write == "fails":
            raise RuntimeError("no database")
        if write == "slow":
            time.sleep(0.5)
        return store_reply(*args, **kwargs)
    finally:
        with open(sys.argv[3] + ".ended", "a") as ended:
            ended.write("x")

agent._persist_assistant_turn = persist

async def turn():
    try:
        yield _helper_start("a" * 12)
        if written == "reply":
            yield {"event": "message_patch", "data": {"chunk": "The reply"}}
        command = {"id": "s", "tool": "shell", "kind": "command", "arguments": {"command": "sleep 9"}}
        yield {"event": "tool_start", "data": command}
        yield {"event": "tool_start", "data": {"id": "t", "tool": "lookup", "arguments": {}}}
        if failure == "fails":
            await asyncio.sleep(0.2)
            yield {"event": "error", "data": {"error": "limit reached"}}
        else:
            await asyncio.sleep(3600)
    finally:
        # Blocking, because a cancelled scope ends each wait at once. Signal handlers still run.
        time.sleep(0.6)
        while os.path.exists(sys.argv[3] + ".hold"):
            time.sleep(0.01)

async def closed():
    pass

async def stream(chat: str = "c"):
    end = TurnEnd(owner="u", steer_key="key-" + chat)
    events = agent._wrap_with_persistence(
        turn(),
        job_store=_StubStore(engine),
        conversation_id=chat,
        title="hi",
        user_message_id=1 + "cw".index(chat),
        wake=chat == "w",
        turn_end=end,
    )
    return agent._TurnStreamingResponse(
        sse_from_events(events), chat, (events,), closed, turn_end=end, media_type="text/event-stream"
    )

async def keep():
    call = {"id": "w", "tool": "Bash", "status": "done", "payload": {"background": True}}
    with Session(engine) as session:
        session.add(AgentMessageModel(conversation_id="c", role="assistant", content="ok", tool_calls=[call]))
        session.commit()
    ends = agent._TurnEnds(engine, "c")
    ends.release()
    proc = await asyncio.create_subprocess_exec("sleep", "300", start_new_session=True)
    kept_clis.kept["s"] = kept_clis.KeptCli(
        provider_id="fake", proc=proc, loop=asyncio.get_running_loop(), open_tasks={"t"}, task_calls={"t": "w"},
        on_background_end=ends.record,
    )
    return {"pid": proc.pid}

# The store steps of a send and of an edit, in the order and under the lock of the chat route.
def send(edit: bool = False):
    with Session(engine) as session:
        session.get(AgentConversationModel, "c", with_for_update={"key_share": True})
        if edit:
            agent._discard_from_user_turn(None, "c", "ask", 0, session=session)
        agent._persist_user_turn(None, "c", "new", session=session)
        session.commit()
    return {}

job_store = _make_mock_job_store()
# The hosted app reads a stop of another API task from its database.
job_store.engine = engine
with (
    patch("core.api.app.get_job_store", return_value=job_store),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
    patch("core.api.app.start_tree_compactor"),
):
    app = create_app(registry=ServiceRegistry())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    app.add_api_route("/test-turn", stream)
    app.add_api_route("/test-keep", keep)
    app.add_api_route("/test-send", send)
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning", timeout_graceful_shutdown=5)
"""


# Each case needs its own process, and the import of the app takes most of a start. A fork server imports it once.
# A fork is not safe on a Mac, so each process there imports the app itself.
_PROCESSES = multiprocessing.get_context("forkserver" if sys.platform == "linux" else "spawn")
if sys.platform == "linux":
    _PROCESSES.set_forkserver_preload(["core.api.app", "core.api.tests.test_generalist_persistence", __name__])


def _run_script(script: str, args: list[str], home: str) -> None:
    """Run a backend's code in this new process, as ``python -c`` does.

    Args:
        script: The backend's code.
        args: The code's arguments.
        home: The empty home and temporary folder.
    """
    os.environ.update(HOME=home, TMPDIR=home, SHELL="/bin/bash", PYTHONPATH=str(_BACKEND))
    # The import of the app may read the temporary folder of the fork server.
    tempfile.tempdir = None
    os.chdir(_BACKEND)
    sys.argv = ["-c", *args]
    exec(compile(script, "<backend>", "exec"), {"__name__": "__main__"})


class _Server:
    """One backend process and the calls the tests make to it."""

    def __init__(self, process: BaseProcess, port: int) -> None:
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

    def send_signal(self, sig: signal.Signals) -> None:
        """Send a stop signal.

        Args:
            sig: The signal.
        """
        assert self.process.pid is not None
        os.kill(self.process.pid, sig)

    def wait(self) -> None:
        """Wait for the exit."""
        self.process.join(timeout=30)
        assert self.process.exitcode is not None, "the backend did not stop"

    def stop(self, sig: signal.Signals) -> float:
        """Send a stop signal and wait for the exit.

        Args:
            sig: The signal.

        Returns:
            The seconds until the exit.
        """
        start = time.monotonic()
        self.send_signal(sig)
        self.wait()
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
    process = _PROCESSES.Process(target=_run_script, args=(script, [str(port), *args], str(tmp_path)))
    process.start()
    found = _Server(process, port)
    try:
        deadline = time.monotonic() + 90
        while True:
            assert process.exitcode is None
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
        if process.exitcode is None:
            process.kill()
            process.join()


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
        _running(tmp_path, _TURN_SERVER, mode, str(database), written, "works", "none") as server,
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
    with _running(tmp_path, _TURN_SERVER, "local", str(database), "", "works", "none") as server:
        cli = server.call("/test-keep")["pid"]
        assert server.stop(signal.SIGTERM) < _LIMIT_SECONDS
        with pytest.raises(ProcessLookupError):
            os.kill(cli, 0)
    with contextlib.closing(sqlite3.connect(database)) as rows:
        ((stored,),) = rows.execute("SELECT tool_calls FROM agent_messages WHERE role = 'assistant'").fetchall()
    [call] = json.loads(stored)
    assert (call["payload"].get("backgroundEnd"), call["payload"].get("backgroundReason")) == ("lost", "app_closed")


def _shown_calls(database: Path, chat: str) -> dict[str, tuple[Any, ...]]:
    """Read a chat's calls as a reload shows them after the restart.

    Args:
        database: The database file.
        chat: The chat.

    Returns:
        By tool: the status, whether the user stopped it, and its background end and reason.
    """
    engine = create_engine(f"sqlite:///{database}")
    with Session(engine) as session:
        conversation = session.get_one(AgentConversationModel, chat)
        conversation.activity = conversation.activity_at = None
        messages = conversation_detail(session, conversation, reader=None).messages
        calls = [message for message in messages if message.role == "assistant"][-1].tool_calls or []
        session.rollback()
    engine.dispose()
    keys = ("stopped", "backgroundEnd", "backgroundReason")
    return {call["tool"]: (call["status"], *((call["payload"] or {}).get(key) for key in keys)) for call in calls}


# By cause and tool: the status, whether the user stopped it, and its background end and reason. The web app's
# test of the live rows reads the same file, so the live view and a reload cannot differ.
_SHOWN = {
    cause: {tool: tuple(end) for tool, end in rows.items()}
    for cause, rows in json.loads(Path(__file__).with_name("turn_end_rows.json").read_text()).items()
}


@pytest.mark.parametrize("write", ["works", "slow", "fails"])
@pytest.mark.parametrize(
    ("mode", "acts", "cause"),
    [
        ("local", ["quit"], "app_closed"),
        ("hosted", ["quit"], "app_closed"),
        ("local", ["leave", 0, "quit"], "app_closed"),
        ("local", ["leave", 0.005, "quit"], "app_closed"),
        ("hosted", ["leave", 0.005, "quit"], "app_closed"),
        ("local", ["leave", 0.2, "quit"], "app_closed"),
        ("local", ["leave", "end", "quit"], "connection_lost"),
        ("local", ["stop", 0.1, "quit"], "stopped"),
        ("hosted", ["stop", 0.1, "quit"], "stopped"),
        ("local", ["stop", 0, "leave", "end", "quit"], "stopped"),
        ("local", ["error", 0.1, "quit"], "failed"),
        ("local", ["error", 0, "leave", 0.1, "quit"], "failed"),
    ],
    ids=lambda value: "-".join(map(str, value)) if isinstance(value, list) else None,
)
def test_the_first_cause_of_a_turns_end_decides_every_open_row(
    tmp_path: Path, mode: str, acts: list[str | float], cause: str, write: str
) -> None:
    """A second cause during the clean-up changes nothing, also when the save is slow or fails.

    Only a stop signal makes a lost connection exact, and only while the turn still ends.

    Args:
        tmp_path: The test's folder.
        mode: The backend's mode.
        acts: What happens to both turns, with the seconds between. ``end`` waits until both turns ended.
        cause: The cause that the rows must show.
        write: How the database takes the reply.
    """
    database = tmp_path / "chat.db"
    failure = "fails" if "error" in acts else "none"
    ended = Path(f"{database}.ended")
    hold = Path(f"{database}.hold")
    if cause == "app_closed":
        # The turns that the clients left still end when the signal comes, also when this process is slow.
        hold.touch()
    with _running(tmp_path, _TURN_SERVER, mode, str(database), "reply", write, failure) as server:
        port = int(server.base.rsplit(":", 1)[1])
        clients = [socket.create_connection(("127.0.0.1", port), timeout=30) for _ in "cw"]
        for chat, client in zip("cw", clients, strict=True):
            client.sendall(f"GET /test-turn?chat={chat} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        for client in clients:
            shown = b""
            while (b"limit reached" if "error" in acts else b"lookup") not in shown:
                part = client.recv(65536)
                assert part, shown
                shown += part
        for act in acts:
            if isinstance(act, int | float):
                time.sleep(act)
            elif act == "leave":
                for client in clients:
                    client.close()
            elif act == "stop":
                for chat in "cw":
                    body = json.dumps({"steer_key": f"key-{chat}"}).encode()
                    url = f"{server.base}/optimizations/generalist-agent/stop"
                    request = urllib.request.Request(url, body, {"content-type": "application/json"})
                    with urllib.request.urlopen(request, timeout=30) as reply:
                        assert reply.status == 204
            elif act == "end":
                deadline = time.monotonic() + 60
                while not ended.exists() or ended.read_text() != "xx":
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
        server.send_signal(signal.SIGTERM)
        hold.unlink(missing_ok=True)
        server.wait()
        for client in clients:
            client.close()
    # A reply that was not saved leaves only the helpers, on the user's row.
    expected = {tool: end for tool, end in _SHOWN[cause].items() if write != "fails" or tool == SUBAGENT_TOOL}
    assert [_shown_calls(database, chat) for chat in "cw"] == [expected, expected]
    if write != "fails":
        engine = create_engine(f"sqlite:///{database}")
        forks = [fork_chat(engine, chat) for chat in "cw"]
        engine.dispose()
        assert [_shown_calls(database, fork) for fork in forks] == [expected, expected]


@pytest.mark.parametrize("edit", [False, True], ids=["send", "edit"])
@pytest.mark.parametrize("task", ["same", "other"])
@pytest.mark.parametrize("cause", ["stopped", "failed", "app_closed", "connection_lost"])
def test_a_message_after_a_turns_end_keeps_the_order_and_the_rows(
    tmp_path: Path, cause: str, task: str, edit: bool
) -> None:
    """The old reply stands before a new message with its true rows, and an edit keeps it out.

    The turn needs 0.6 s to end, so a new message that goes to another API task is stored first.

    Args:
        tmp_path: The test's folder.
        cause: Why the turn ends.
        task: Whether the API task that streams the turn gets the stop and the message, or another one.
        edit: Whether the message replaces the turn's own message.
    """
    if cause == "app_closed" and task == "same":
        pytest.skip("A task that quits takes no message.")
    database = tmp_path / "chat.db"
    ended = Path(f"{database}.ended")
    args = ("hosted", str(database), "reply", "works", "fails" if cause == "failed" else "none")
    with _running(tmp_path, _TURN_SERVER, *args) as first, contextlib.ExitStack() as stack:
        server = first if task == "same" else stack.enter_context(_running(tmp_path, _TURN_SERVER, *args))
        client = urllib.request.urlopen(first.base + "/test-turn", timeout=90)
        assert any((b"limit reached" if cause == "failed" else b"lookup") in line for line in client)
        if cause == "stopped":
            url = f"{server.base}/optimizations/generalist-agent/stop"
            body = json.dumps({"steer_key": "key-c"}).encode()
            request = urllib.request.Request(url, body, {"content-type": "application/json"})
            with urllib.request.urlopen(request, timeout=90) as reply:
                assert reply.status == 204
        elif cause == "app_closed":
            first.send_signal(signal.SIGTERM)
        if cause != "app_closed":
            client.close()
        server.call(f"/test-send?edit={edit}")
        deadline = time.monotonic() + 60
        while not ended.exists():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        client.close()
    engine = create_engine(f"sqlite:///{database}")
    with Session(engine) as session:
        messages = conversation_detail(session, session.get_one(AgentConversationModel, "c"), reader=None).messages
        shown = [(message.role, message.content) for message in messages]
        session.rollback()
    engine.dispose()
    if edit:
        assert shown == [("user", "new")]
        return
    assert shown == [("user", "ask"), ("assistant", "The reply"), ("user", "new")]
    assert _shown_calls(database, "c") == _SHOWN[cause]
