"""Tests for the end of commands that outlive their tool call, with real child processes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.config import settings
from core.local.chat_providers.base import BackgroundEnded
from core.sandbox.environment import ExecResult
from core.sandbox.errors import KillUnconfirmedError
from core.service_gateway.agents import (
    attachment_sandbox,
    background_calls,
    cli_turn,
    command_groups,
    host_shell,
    subagents,
)
from core.service_gateway.agents import local_command_runner as runner_module
from core.service_gateway.agents.attachment_sandbox import SandboxCommandRunner, _LocalFilesRunner, command_tools
from core.service_gateway.agents.cli_turn import _user_text
from core.service_gateway.agents.host_shell import HostCommandRunner, host_shell_tools
from core.service_gateway.agents.local_command_runner import (
    LOST_APP_CLOSED,
    STOPPED_BY_AGENT,
    STOPPED_BY_USER,
    SessionTable,
    allow_commands,
    quit_commands,
)
from core.service_gateway.agents.model_text import model_text
from core.service_gateway.agents.stop_command import stop_command_tool
from core.service_gateway.agents.tool_output import ToolOutputStream, tool_stream
from core.storage.models import AgentApprovalModel, AgentConversationModel, AgentMessageModel, Base

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the local shells run in the Mac app only")

SHELLS = ("/bin/zsh", "/bin/bash")


class Box:
    """A web box whose command waits for its gate."""

    def __init__(self, result: ExecResult | None = None) -> None:
        """Keep the result of the slow command.

        Args:
            result: The result; None waits until a cancel.
        """
        self.result = result
        self.cancelled = False

    async def prepare(self) -> None:
        """Prepare nothing."""

    async def start(self) -> None:
        """Start nothing."""

    async def stop(self) -> None:
        """Stop nothing."""

    async def exec(self, command: str, *, on_output: Any = None, **_: Any) -> ExecResult:
        """Run a command.

        Args:
            command: The shell command.
            on_output: Takes the streamed output.

        Returns:
            The result.
        """
        on_output("stdout", "listening\n")
        try:
            await asyncio.sleep(0.3 if self.result is not None else 300)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        assert self.result is not None
        return self.result


@pytest.fixture(autouse=True)
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give the test its own home, state folder and record of commands.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Yields:
        Nothing.
    """
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(command_groups, "_own_folder", None)
    monkeypatch.setattr(host_shell, "_RUNNERS", {})
    yield
    quit_commands()
    allow_commands()


def web_runner(box: Box) -> SandboxCommandRunner:
    """Build a web runner around a box.

    Args:
        box: The box.

    Returns:
        The runner.
    """
    return SandboxCommandRunner("chat", lambda _held: (set(), []), environment_factory=lambda _name: cast(Any, box))


def wait(check: Callable[[], bool], seconds: float = 10.0) -> None:
    """Wait until a check passes.

    Args:
        check: The check.
        seconds: The longest wait.
    """
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "the wait ran out"
        time.sleep(0.05)


def lives(pid: int) -> bool:
    """Tell whether a process runs.

    Args:
        pid: The pid.

    Returns:
        True when it runs and is not a zombie.
    """
    state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return bool(state.stdout.strip()) and not state.stdout.strip().startswith("Z")


def started_pid(path: Path) -> int:
    """Wait for the pid that a command wrote.

    Args:
        path: The file.

    Returns:
        The pid.
    """
    wait(lambda: path.exists() and path.read_text().strip() != "")
    return int(path.read_text())


def called(runner: SessionTable, call_id: str, work: Callable[[], str]) -> str:
    """Run a command as one tool call of a chat.

    Args:
        runner: The chat's runner.
        call_id: The call's id.
        work: Runs the command.

    Returns:
        The result text.
    """
    token = tool_stream.set(ToolOutputStream(call_id, lambda _event: None))
    try:
        return work()
    finally:
        tool_stream.reset(token)


def saved_ends(runner: SessionTable) -> dict[str, dict[str, Any]]:
    """Keep the ends that a runner stores.

    Args:
        runner: The runner.

    Returns:
        The ends by call id, which fills later.
    """
    ends: dict[str, dict[str, Any]] = {}
    runner.save_end = lambda call_id, end: ends.update({call_id: end}) or True
    return ends


@pytest.mark.parametrize(
    ("command", "outcome", "code"),
    [("sleep 0.4; echo ok", "completed", 0), ("sleep 0.4; echo no; exit 3", "failed", 3)],
)
@pytest.mark.parametrize("kind", ["folder", "attachments"])
def test_a_command_that_ends_after_its_call_stores_its_end(
    tmp_path: Path, kind: str, command: str, outcome: str, code: int
) -> None:
    """A Mac command that outlives its call stores its outcome, exit code and last output."""
    (tmp_path / "work").mkdir()
    runner = (
        HostCommandRunner(tmp_path / "work")
        if kind == "folder"
        else _LocalFilesRunner(tmp_path / "work", lambda _held: (set(), []))
    )
    ends = saved_ends(runner)
    options: Any = {} if kind == "folder" else {"variables": True}
    text = called(runner, "call-1", lambda: runner.exec_command(command, yield_time_ms=10, **options))
    assert "Process running with session ID 1" in text
    wait(lambda: "call-1" in ends)
    end = ends["call-1"]
    assert (end["backgroundEnd"], end["backgroundExitCode"]) == (outcome, code)
    assert end["backgroundOutput"].strip().splitlines()[-1] in ("ok", "no")
    assert end["backgroundEndedAt"] > 0
    assert "backgroundReason" not in end


def test_a_command_that_ends_in_its_call_stores_no_end(tmp_path: Path) -> None:
    """The result of a short command already tells its end."""
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command("true", yield_time_ms=20_000))
    time.sleep(0.2)
    assert ends == {}


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (ExecResult(exit_code=0, stdout="", stderr=""), {"backgroundEnd": "completed", "backgroundExitCode": 0}),
        (ExecResult(exit_code=2, stdout="", stderr=""), {"backgroundEnd": "failed", "backgroundExitCode": 2}),
        (
            ExecResult(exit_code=124, stdout="", stderr="", timed_out=True),
            {"backgroundEnd": "lost", "backgroundReason": "time_limit"},
        ),
    ],
)
def test_a_web_command_stores_its_end(result: ExecResult, expected: dict[str, Any]) -> None:
    """A web command that outlives its call stores its end, and its time limit is a loss with a reason."""
    runner = web_runner(Box(result))
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command("serve", yield_time_ms=10, variables=True))
    wait(lambda: "call-1" in ends)
    assert expected.items() <= ends["call-1"].items()
    assert "listening" in ends["call-1"]["backgroundOutput"]


@pytest.mark.parametrize(
    ("reason", "outcome"), [(STOPPED_BY_USER, "cancelled"), (STOPPED_BY_AGENT, "cancelled"), (LOST_APP_CLOSED, "lost")]
)
def test_a_stop_stores_who_ended_the_command(tmp_path: Path, reason: str, outcome: str) -> None:
    """A stop by the user or the agent is stopped; every other early end is lost."""
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command("sleep 300", yield_time_ms=10))
    session = runner.find_call("call-1")
    assert session is not None
    runner.stop(session, reason)
    wait(lambda: "call-1" in ends)
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == (outcome, reason)
    assert runner.find_call("call-1") is None


def _share_stops(runner: SessionTable, worker: subagents.SubagentStops) -> None:
    """Let a runner see and take the stops that reach another web worker.

    Args:
        runner: The runner.
        worker: The stops of the runner's own worker.
    """
    runner.stop_asked = partial(worker.see_stored_stop, owner="u")
    runner.stop_taken = partial(worker.take_stored_stop, owner="u")


class SlowBox(Box):
    """A web box whose kill needs time, and may stay unconfirmed."""

    def __init__(self, *, confirms: bool = True, stops: bool = True) -> None:
        """Keep how the box answers.

        Args:
            confirms: Whether the kill of a command is confirmed.
            stops: Whether the box itself can stop.
        """
        super().__init__()
        self.confirms = confirms
        self.stops = stops
        self.release = threading.Event()
        self.killed = threading.Event()
        self.stopped = False

    async def stop(self) -> None:
        """Stop the box, or fail."""
        if not self.stops:
            raise RuntimeError("the provider did not answer")
        self.stopped = True

    async def exec(self, command: str, *, on_output: Any = None, **_: Any) -> ExecResult:
        """Run a command until a cancel, and end only after the release.

        Args:
            command: The shell command.
            on_output: Takes the streamed output.

        Returns:
            Never.
        """
        on_output("stdout", "listening\n")
        try:
            await asyncio.sleep(300)
        except asyncio.CancelledError as cancelled:
            await asyncio.to_thread(self.release.wait, 20)
            self.killed.set()
            if not self.confirms:
                raise cancelled from KillUnconfirmedError("no answer")
            raise
        raise AssertionError("the command ran out")


class LostBox(Box):
    """A web box that disappears under its command."""

    async def exec(self, command: str, *, on_output: Any = None, **_: Any) -> ExecResult:
        """Fail a running command.

        Args:
            command: The shell command.
            on_output: Takes the streamed output.

        Raises:
            RuntimeError: Always.
        """
        await asyncio.sleep(0.3)
        raise RuntimeError("session stopped")


def _left_running(runner: SandboxCommandRunner) -> runner_module.CommandSession:
    """Start a web command that outlives its call.

    Args:
        runner: The runner.

    Returns:
        The command's session.
    """
    called(runner, "call-1", lambda: runner.exec_command("serve", yield_time_ms=50, variables=True))
    session = runner.find_call("call-1")
    assert session is not None
    return session


def test_a_web_stop_says_stopped_only_after_the_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    """A web command keeps running until its kill is over, and only then its row says stopped."""
    monkeypatch.setattr(runner_module, "_STOP_WAIT_SECONDS", 0.3)
    box = SlowBox()
    runner = web_runner(box)
    ends = saved_ends(runner)
    session = _left_running(runner)
    text = asyncio.run(cast(Any, stop_command_tool(runner).func)(session_id=session.id))
    assert "not confirmed yet" in text
    assert not runner.stop_and_wait(session, STOPPED_BY_USER)
    assert (ends, session.done) == ({}, False)
    box.release.set()
    wait(lambda: "call-1" in ends)
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == ("cancelled", STOPPED_BY_AGENT)


@pytest.mark.parametrize(("stops", "outcome"), [(True, "cancelled"), (False, "lost")])
def test_an_unconfirmed_web_stop_keeps_the_row_running_until_the_box_stops(
    monkeypatch: pytest.MonkeyPatch, stops: bool, outcome: str
) -> None:
    """A kill without an answer leaves the row running with a message; the next stop closes the box."""
    monkeypatch.setattr(runner_module, "_STOP_WAIT_SECONDS", 0.5)
    box = SlowBox(confirms=False, stops=stops)
    box.release.set()
    runner = web_runner(box)
    ends = saved_ends(runner)
    session = _left_running(runner)
    assert not runner.stop_and_wait(session, STOPPED_BY_USER)
    assert box.killed.is_set()
    assert (ends, session.done, box.stopped) == ({}, False, False)
    assert "may still run" in session.last_output()
    assert runner.stop_and_wait(session, STOPPED_BY_USER)
    wait(lambda: "call-1" in ends)
    assert ends["call-1"]["backgroundEnd"] == outcome
    assert box.stopped is stops


@pytest.mark.parametrize(("stops", "outcome"), [(True, "cancelled"), (False, "lost")])
def test_an_unconfirmed_web_stop_ends_its_row_with_the_box(
    monkeypatch: pytest.MonkeyPatch, stops: bool, outcome: str
) -> None:
    """A row whose stop was not confirmed ends when the box's lifetime ends, with no second Stop."""
    monkeypatch.setattr(runner_module, "_STOP_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(attachment_sandbox, "sandbox_lifetime_seconds", lambda: 1.5)
    box = SlowBox(confirms=False, stops=stops)
    box.release.set()
    runner = web_runner(box)
    ends = saved_ends(runner)
    session = _left_running(runner)
    assert not runner.stop_and_wait(session, STOPPED_BY_USER)
    assert (ends, session.done, box.stopped) == ({}, False, False)
    wait(lambda: "call-1" in ends, 5)
    assert ends["call-1"]["backgroundEnd"] == outcome
    assert (runner._env, runner._calls) == (None, {})


def test_the_end_of_an_old_box_spares_the_new_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The timer of a box that a second Stop closed does not stop the box that replaced it."""
    monkeypatch.setattr(runner_module, "_STOP_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(attachment_sandbox, "sandbox_lifetime_seconds", lambda: 1.5)
    boxes = [SlowBox(confirms=False), SlowBox()]
    for box in boxes:
        box.release.set()
    unused = iter(boxes)
    runner = SandboxCommandRunner(
        "chat", lambda _held: (set(), []), environment_factory=lambda _name: cast(Any, next(unused))
    )
    saved_ends(runner)
    session = _left_running(runner)
    assert not runner.stop_and_wait(session, STOPPED_BY_USER)
    timers = [thread for thread in threading.enumerate() if isinstance(thread, threading.Timer)]
    assert timers
    assert runner.stop_and_wait(session, STOPPED_BY_USER)
    monkeypatch.setattr(attachment_sandbox, "sandbox_lifetime_seconds", lambda: 300)
    called(runner, "call-2", lambda: runner.exec_command("serve", yield_time_ms=50, variables=True))
    for timer in timers:
        timer.join(5)
    assert [box.stopped for box in boxes] == [True, False]
    assert runner.find_call("call-2") is not None
    runner.close()


def test_a_web_command_that_loses_its_box_is_lost() -> None:
    """A command whose box failed has no exit code, so its row says why the result is not known."""
    runner = web_runner(LostBox())
    ends = saved_ends(runner)
    _left_running(runner)
    wait(lambda: "call-1" in ends)
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == ("lost", "workspace_closed")
    assert "backgroundExitCode" not in ends["call-1"]
    assert "session stopped" in ends["call-1"]["backgroundOutput"]


async def test_another_worker_says_stopped_only_after_the_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A Stop through another worker waits for a slow kill, and never says stopped for an unconfirmed one."""
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(runner_module, "_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_CONFIRM_SECONDS", 1.0)
    this_worker, other_worker = subagents.SubagentStops(), subagents.SubagentStops()
    this_worker.bind_engine(engine)
    other_worker.bind_engine(engine)
    box = SlowBox()
    runner = web_runner(box)
    _share_stops(runner, this_worker)
    ends = saved_ends(runner)
    await asyncio.to_thread(_left_running, runner)

    with pytest.raises(subagents.StopUnconfirmedError):
        await other_worker.stop_elsewhere("call-1", "u")
    assert ends == {}
    second = asyncio.create_task(other_worker.stop_elsewhere("call-1", "u"))
    await asyncio.sleep(0.6)
    assert not second.done()
    box.release.set()
    assert await second is True
    await asyncio.to_thread(wait, lambda: "call-1" in ends)
    assert ends["call-1"]["backgroundEnd"] == "cancelled"
    with Session(engine) as session:
        # The taken stop stays for a while, so every requester that waits reads the same result.
        assert [row.approved for row in session.query(AgentApprovalModel)] == [False]


def _stops_on(engine: Engine) -> subagents.SubagentStops:
    """Build the stops of one more web worker.

    Args:
        engine: The shared database.

    Returns:
        The worker's stops.
    """
    stops = subagents.SubagentStops()
    stops.bind_engine(engine)
    return stops


async def _asked(engine: Engine, delay: float) -> bool | str:
    """Ask a new web worker for a Stop of ``call-1``, as one click does.

    Args:
        engine: The shared database.
        delay: The seconds before the click.

    Returns:
        The answer, or ``unconfirmed`` for a 409.
    """
    await asyncio.sleep(delay)
    try:
        return await _stops_on(engine).stop_elsewhere("call-1", "u")
    except subagents.StopUnconfirmedError:
        return "unconfirmed"


@pytest.fixture
def shared_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Engine, SlowBox, dict[str, dict[str, Any]]]:
    """Leave a web command running whose worker polls a shared database for stops.

    Args:
        tmp_path: Holds the shared database.
        monkeypatch: Shortens the waits.

    Returns:
        The database, the command's box, and the ends that the worker stored.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(runner_module, "_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.2)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 1.0)
    box = SlowBox()
    runner = web_runner(box)
    _share_stops(runner, _stops_on(engine))
    ends = saved_ends(runner)
    _left_running(runner)
    return engine, box, ends


@pytest.mark.parametrize("requesters", [2, 3])
async def test_every_requester_of_one_stop_hears_that_it_ended(
    shared_stop: tuple[Engine, SlowBox, dict[str, dict[str, Any]]], requesters: int
) -> None:
    """Stops of one command through several workers all answer stopped after the kill."""
    engine, box, _ends = shared_stop
    asked = [asyncio.create_task(_asked(engine, 0.03 * number)) for number in range(requesters)]
    await asyncio.sleep(0.8)
    assert not any(task.done() for task in asked)
    box.release.set()
    assert await asyncio.gather(*asked) == [True] * requesters


async def test_no_requester_hears_stopped_for_an_unconfirmed_stop(
    shared_stop: tuple[Engine, SlowBox, dict[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A requester that still waits when another one gives up answers unconfirmed too, never that nothing runs."""
    engine, box, ends = shared_stop
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 5.0)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_CONFIRM_SECONDS", 1.0)
    first = asyncio.create_task(_asked(engine, 0))
    late = _stops_on(engine)
    read = late._stop_state

    def read_after_first(key: str) -> str:
        """Read a stop only after the first requester gave up.

        Args:
            key: The stop's key.

        Returns:
            The stop's state.
        """
        wait(first.done)
        return read(key)

    await asyncio.sleep(0.5)
    monkeypatch.setattr(late, "_stop_state", read_after_first)
    with pytest.raises(subagents.StopUnconfirmedError):
        await late.stop_elsewhere("call-1", "u")
    assert await first == "unconfirmed"
    assert ends == {}
    box.release.set()


@pytest.mark.parametrize("mark", ["before the row goes", "after the requester left"])
async def test_a_late_seen_mark_does_not_reach_the_next_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mark: str
) -> None:
    """A worker that sees a stop while its requester gives up leaves no mark for a later Stop of an ended command."""
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_CONFIRM_SECONDS", 0.3)
    worker, requester = _stops_on(engine), _stops_on(engine)
    if mark == "before the row goes":
        delete_stop = requester._delete_stop

        def see_then_delete(key: str, *, waiting_only: bool = False) -> int:
            """Let the worker see the stop just before the requester deletes its row.

            Args:
                key: The row's key.
                waiting_only: Delete only a stop that nobody took.

            Returns:
                The number of rows deleted.
            """
            if waiting_only:
                assert worker.see_stored_stop("call-1", "u") is True
            return delete_stop(key, waiting_only=waiting_only)

        monkeypatch.setattr(requester, "_delete_stop", see_then_delete)
        with pytest.raises(subagents.StopUnconfirmedError):
            await requester.stop_elsewhere("call-1", "u")
    else:
        asked = asyncio.create_task(requester.stop_elsewhere("call-1", "u"))
        await asyncio.sleep(0.2)
        read, reads = worker._stop_state, []

        def read_then_wait(key: str) -> str:
            """Read the waiting stop, then hold the worker until the requester gave up.

            Args:
                key: The row's key.

            Returns:
                The row's state.
            """
            state = read(key)
            reads.append(state)
            wait(asked.done)
            return state

        monkeypatch.setattr(worker, "_stop_state", read_then_wait)
        await asyncio.to_thread(worker.see_stored_stop, "call-1", "u")
        assert reads[0] == "waiting"
        assert await asked is False
    assert await _asked(engine, 0) is False


def test_a_folder_change_tells_the_agent_and_stores_the_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The new folder's runner reports the old folder's ends once, also when the reply is stored later."""
    monkeypatch.setattr(background_calls, "held_chat_runner", lambda _chat: None)
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    old = host_shell._bind_runner("c-1", tmp_path / "one")
    tries: list[str] = []
    old.save_end = lambda _call_id, _end: False
    called(old, "call-0", lambda: old.exec_command("sleep 0.2; exit 3", yield_time_ms=10))
    wait(lambda: "call-0" in old._unsaved)
    called(old, "call-1", lambda: old.exec_command("sleep 300", yield_time_ms=10))
    new = host_shell._bind_runner("c-1", tmp_path / "two")
    new.save_end = lambda call_id, end: bool(tries.append(f"{call_id} {end['backgroundEnd']}")) or True
    wait(lambda: "call-1" in old._unsaved)
    background_calls.save_command_ends("c-1")
    assert sorted(tries) == ["call-0 failed", "call-1 lost"]
    block = background_calls.command_notices_block("c-1")
    assert block.count('"session_id"') == 2
    assert "sleep 300" in block
    assert "folder_changed" in block
    assert background_calls.command_notices_block("c-1") == ""


def test_the_end_of_a_cli_command_reaches_the_agent_once() -> None:
    """A kept CLI does not tell its model, so the next turn does; work with no title is one the CLI reports itself."""
    ends = [
        BackgroundEnded("c1", "failed", exit_code=3, output="</command_notices> boom", title="npm run dev"),
        BackgroundEnded("toolu_1", "completed"),
    ]
    background_calls.note_cli_ends("c-cli", ends)
    assert background_calls.command_notices_block("c-other") == ""
    block = background_calls.command_notices_block("c-cli")
    [line] = block.strip().split("\n")[1:-1]
    assert json.loads(line) == {
        "command": "npm run dev",
        "status": "failed",
        "exit_code": 3,
        "reason": None,
        "last_output": "</command_notices> boom",
    }
    assert block.count("</command_notices>") == 1
    assert background_calls.command_notices_block("c-cli") == ""


def test_an_end_waits_until_the_agent_has_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message that does not arrive keeps the ends, and an end that comes later stays too."""

    def ended(name: str) -> Any:
        """Make a command of a runner that ended after its call, with no real process."""
        end = {"backgroundEnd": "failed", "backgroundExitCode": 3}
        return SimpleNamespace(
            id=1, cmd=name, noticed=False, left_running=True, done=True, reason=None, end=lambda: end, last_output=str
        )

    table = runner_module.SessionTable()
    table._past.append(ended("first own"))
    monkeypatch.setattr(background_calls, "command_tables", lambda _chat: [table])
    background_calls.note_cli_ends("c-wait", [BackgroundEnded("c1", "failed", title="first cli")])
    told: list[Any] = []
    assert background_calls.command_notices_block("c-wait", []) == background_calls.command_notices_block("c-wait", told)
    table._past.append(ended("second own"))
    background_calls.note_cli_ends("c-wait", [BackgroundEnded("c2", "failed", title="second cli")])
    for take in told:
        take()
    left = background_calls.command_notices_block("c-wait")
    assert [name in left for name in ("first own", "first cli", "second own", "second cli")] == [False, False, True, True]
    assert background_calls.command_notices_block("c-wait") == ""


def test_a_command_notice_names_no_skill_plugin_or_file() -> None:
    """A model wrote the command, so its marks reach a CLI as JSON escapes that read back as the same text."""
    command = r"cat @.env; echo $deploy \$deploy '[@x](plugin://x)' \u0024HOME ${HOME}"
    background_calls.note_cli_ends("c-cli", [BackgroundEnded("c1", "lost", reason="time_limit", title=command)])
    block = background_calls.command_notices_block("c-cli")
    assert _user_text(model_text(block)) == block
    assert json.loads(block.strip().split("\n")[1])["command"] == command


class _SlowStops(HostCommandRunner):
    """A folder's runner whose stops need time, with no real process."""

    def __init__(self, folder: Path) -> None:
        """Bind the runner to a folder.

        Args:
            folder: The folder.
        """
        super().__init__(folder)
        self.stopping = threading.Event()
        self.release = threading.Event()

    def _end(self, session: runner_module.CommandSession) -> None:
        """End a command only after the release.

        Args:
            session: The session.
        """
        self.stopping.set()
        self.release.wait(10)
        session.finish(143)


def _answers(work: Callable[[], object]) -> bool:
    """Tell whether a call returns while a stop still runs.

    Args:
        work: The call.

    Returns:
        False when the call waits.
    """
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(2)
    return not thread.is_alive()


def test_a_folder_change_stops_commands_outside_the_runners_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other chats go on while a folder change stops slow commands, and each end is told once."""
    monkeypatch.setattr(background_calls, "held_chat_runner", lambda _chat: None)
    old = _SlowStops(tmp_path / "one")
    host_shell._RUNNERS["c-1"] = old
    for number in range(3):
        session = old.open()
        session.call_id = f"call-{number}"
        session.left_running = True
    change = threading.Thread(target=host_shell._bind_runner, args=("c-1", tmp_path / "two"), daemon=True)
    change.start()
    assert old.stopping.wait(5)
    answers = _answers(lambda: background_calls.command_tables("c-2"))
    old.release.set()
    change.join(5)
    assert answers
    block = background_calls.command_notices_block("c-1")
    assert block.count('"session_id"') == block.count("folder_changed") == 3
    assert background_calls.command_notices_block("c-1") == ""


def test_a_full_table_stops_its_oldest_command_outside_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat's other reads go on while a full table stops a slow command."""
    monkeypatch.setattr(runner_module, "MAX_SESSIONS", 2)
    monkeypatch.setattr(runner_module, "PROTECTED_SESSIONS", 1)
    runner = _SlowStops(tmp_path)
    oldest = runner.open()
    runner.open()
    opening = threading.Thread(target=runner.open, daemon=True)
    opening.start()
    assert runner.stopping.wait(5)
    answers = _answers(runner.held)
    runner.release.set()
    opening.join(5)
    assert answers
    assert (oldest.done, oldest.reason) == (True, "too_many")


def test_a_full_table_keeps_the_ends_that_nobody_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that leaves a full table still tells the agent how it ended, once."""
    monkeypatch.setattr(runner_module, "MAX_SESSIONS", 2)
    monkeypatch.setattr(runner_module, "PROTECTED_SESSIONS", 1)
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command("sleep 0.2; exit 3", yield_time_ms=10))
    wait(lambda: "call-1" in ends)
    for call_id in ("call-2", "call-3", "call-4"):
        called(runner, call_id, lambda: runner.exec_command("sleep 300", yield_time_ms=10))
    wait(lambda: "call-2" in ends)
    assert [(end.call_id, end.end()["backgroundEnd"]) for end in runner.take_ended()] == [
        ("call-1", "failed"),
        ("call-2", "lost"),
    ]
    assert runner.take_ended() == []


async def test_a_stop_through_another_web_worker_ends_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Stop that reaches another worker ends a web command, and only its owner can send it."""
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(runner_module, "_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 1.0)
    this_worker, other_worker = subagents.SubagentStops(), subagents.SubagentStops()
    this_worker.bind_engine(engine)
    other_worker.bind_engine(engine)
    box = Box()
    runner = web_runner(box)
    _share_stops(runner, this_worker)
    ends = saved_ends(runner)
    await asyncio.to_thread(
        called, runner, "call-1", lambda: runner.exec_command("serve", yield_time_ms=10, variables=True)
    )

    assert await other_worker.stop_elsewhere("call-1", "someone-else") is False
    assert "call-1" not in ends
    assert await other_worker.stop_elsewhere("call-1", "u") is True
    await asyncio.to_thread(wait, lambda: "call-1" in ends)
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == ("cancelled", STOPPED_BY_USER)
    assert box.cancelled
    # The command did stop, so a second click just after it hears the same.
    assert await other_worker.stop_elsewhere("call-1", "u") is True


def test_an_end_waits_until_its_reply_is_stored(tmp_path: Path) -> None:
    """An end that comes before the reply is stored stays, and the next save stores it once."""
    runner = HostCommandRunner(tmp_path)
    tries: list[str] = []
    runner.save_end = lambda call_id, _end: bool(tries.append(call_id)) or len(tries) > 1
    called(runner, "call-1", lambda: runner.exec_command("sleep 0.3", yield_time_ms=10))
    wait(lambda: len(tries) == 1)
    runner.save_ends()
    runner.save_ends()
    assert tries == ["call-1", "call-1"]


@pytest.mark.parametrize("shell", SHELLS)
def test_a_redirected_child_keeps_its_session_until_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """A server left with ``&`` and redirected output stays a running session, and a stop ends it (B-9)."""
    monkeypatch.setenv("SHELL", shell)
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    started = time.monotonic()
    text = called(
        runner,
        "call-1",
        lambda: runner.exec_command("sleep 300 >/dev/null 2>&1 & echo $! > pid", yield_time_ms=20_000),
    )
    child = started_pid(tmp_path / "pid")
    assert time.monotonic() - started < 15, "the result must not wait for the child"
    assert "Process running with session ID 1" in text
    assert "The shell exited with code 0" in text
    assert "still runs" in runner.write_stdin(1, yield_time_ms=10)
    session = runner.find_call("call-1")
    assert session is not None
    runner.stop(session, STOPPED_BY_USER)
    wait(lambda: not lives(child))
    wait(lambda: "call-1" in ends)
    assert ends["call-1"]["backgroundEnd"] == "cancelled"


def test_a_redirected_child_that_ends_ends_the_session(tmp_path: Path) -> None:
    """The session of a detached child ends with the shell's code when the child ends."""
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command("sleep 2 >/dev/null 2>&1 &", yield_time_ms=20_000))
    assert runner.find_call("call-1") is not None
    wait(lambda: "call-1" in ends)
    assert ends["call-1"]["backgroundEnd"] == "completed"


def test_a_stop_ends_the_row_of_a_child_that_left_the_session(tmp_path: Path) -> None:
    """A child with its own session holds the output, but the stopped command still ends."""
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    child_code = "import os,time; os.setsid(); open('pid','w').write(str(os.getpid())); time.sleep(300)"
    called(
        runner,
        "call-1",
        lambda: runner.exec_command(f'{sys.executable} -c "{child_code}" & sleep 300', yield_time_ms=10),
    )
    child = started_pid(tmp_path / "pid")
    try:
        session = runner.find_call("call-1")
        assert session is not None
        runner.stop(session, STOPPED_BY_USER)
        wait(lambda: "call-1" in ends)
    finally:
        os.kill(child, signal.SIGKILL)


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("command", ["echo $$ > pid; sleep 300", "sleep 300 >/dev/null 2>&1 & echo $! > pid"])
def test_quit_ends_every_command_and_keeps_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shell: str, command: str
) -> None:
    """The app's quit ends the commands of both Mac shells, keeps the files, and refuses new commands (B-1)."""
    monkeypatch.setenv("SHELL", shell)
    host_folder, files_folder = tmp_path / "host", tmp_path / "files"
    host_folder.mkdir()
    host, files = HostCommandRunner(host_folder), _LocalFilesRunner(files_folder, lambda _held: (set(), []))
    ends = saved_ends(host)
    called(host, "call-1", lambda: host.exec_command(command, yield_time_ms=10))
    files.exec_command(command, yield_time_ms=10, variables=True)
    pids = [started_pid(host_folder / "pid"), started_pid(files_folder / "pid")]
    assert all(lives(pid) for pid in pids)
    quit_commands()
    wait(lambda: not any(lives(pid) for pid in pids))
    assert (files_folder / "pid").exists()
    wait(lambda: "call-1" in ends)
    assert (ends["call-1"]["backgroundEnd"], ends["call-1"]["backgroundReason"]) == ("lost", "app_closed")

    (host_folder / "pid").unlink()
    host.exec_command("sleep 300", yield_time_ms=10)
    wait(lambda: all(session.done for session in host.held()))
    allow_commands()
    assert "code 0" in host.exec_command("true", yield_time_ms=20_000)


def _tools(kind: str, folder: Path, box: Box) -> tuple[SessionTable, list[Any]]:
    """Build one route's command tools.

    Args:
        kind: The route.
        folder: The command folder of a Mac route.
        box: The box of the web route.

    Returns:
        The runner and its tools.
    """
    if kind == "folder":
        runner = HostCommandRunner(folder)
        return runner, host_shell_tools(runner)
    files = _LocalFilesRunner(folder, lambda _held: (set(), [])) if kind == "attachments" else web_runner(box)
    return files, command_tools(files, variables=True)


@pytest.mark.parametrize("kind", ["folder", "attachments", "web"])
def test_a_stopped_turn_ends_the_command_it_waits_for(tmp_path: Path, kind: str) -> None:
    """A turn that stops while exec_command waits ends that command, not one that returned before (B-2)."""
    box = Box()
    runner, tools = _tools(kind, tmp_path, box)

    async def turn() -> None:
        """Leave one command running, then cancel the next call while it waits."""
        await tools[0].func("sleep 300", yield_time_ms=10)
        call = asyncio.create_task(tools[0].func("echo $$ > pid; sleep 300", yield_time_ms=30_000))
        while len(runner.held()) < 2 or not (kind == "web" or (tmp_path / "pid").exists()):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        call.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await call

    asyncio.run(turn())
    wait(lambda: sum(session.done for session in runner.held()) == 1 or len(runner.held()) == 1)
    assert runner.held()[0].id == 1
    assert not runner.held()[0].done
    if kind == "web":
        assert box.cancelled
    else:
        wait(lambda: not lives(started_pid(tmp_path / "pid")))
    runner.stop_all(STOPPED_BY_USER)


def test_a_command_that_starts_after_the_turn_stopped_ends_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A call that was still preparing at the stop starts its command afterwards, and it ends at once."""
    runner = HostCommandRunner(tmp_path)

    def slow_start() -> str:
        """Hold the start, as a file copy does.

        Returns:
            No note.
        """
        time.sleep(0.5)
        return ""

    tools = host_shell_tools(runner, slow_start)

    async def turn() -> None:
        """Cancel the call before its command starts."""
        call = asyncio.create_task(tools[0].func("sleep 300", yield_time_ms=30_000))
        await asyncio.sleep(0.1)
        call.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await call

    asyncio.run(turn())
    wait(lambda: all(session.done for session in runner.held()))


_CRASH = """
import json, os, sys, time
from core.config import settings
settings.local_mode, settings.local_state_dir = True, sys.argv[1]
from pathlib import Path
from core.service_gateway.agents.host_shell import HostCommandRunner
from core.service_gateway.agents.tool_output import ToolOutputStream, tool_stream
runner = HostCommandRunner(Path(sys.argv[2]))
tool_stream.set(ToolOutputStream("ended", lambda _event: None))
runner.exec_command("true", yield_time_ms=5000)
tool_stream.set(ToolOutputStream("open", lambda _event: None))
runner.exec_command("echo $$ > leader; sleep 300", yield_time_ms=10)
runner.exec_command("sleep 300 >/dev/null 2>&1 & echo $! > child", yield_time_ms=10)
print("ready", flush=True)
time.sleep(300)
"""


@pytest.mark.parametrize("shell", SHELLS)
def test_the_next_start_ends_the_commands_of_a_crashed_app_only(tmp_path: Path, shell: str) -> None:
    """A sweep leaves a live backend's commands alone, and ends them after that backend was killed (B-1).

    The record then proves that the app closed under the work that was open, and says nothing of ended work.
    """
    work = tmp_path / "work"
    work.mkdir()
    backend = subprocess.Popen(
        [sys.executable, "-W", "ignore", "-c", _CRASH, str(tmp_path / "state"), str(work)],
        env={**os.environ, "SHELL": shell},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert backend.stdout is not None
        while backend.stdout.readline() != "ready\n":
            assert backend.poll() is None
        pids = [started_pid(work / "leader"), started_pid(work / "child")]
        command_groups.sweep_crashed()
        assert all(lives(pid) for pid in pids)
        assert command_groups.crashed_calls() == set()
        backend.kill()
        backend.wait()
        assert all(lives(pid) for pid in pids), "the crash leaves the commands"
        command_groups.sweep_crashed()
        wait(lambda: not any(lives(pid) for pid in pids))
        assert [path.name for path in (tmp_path / "state" / "command-groups").iterdir()] == ["crashed-calls"]
        command_groups.sweep_crashed()
        assert command_groups.crashed_calls() == {"open"}
    finally:
        backend.kill()


@pytest.mark.parametrize("age", [-3600, 3600])
def test_the_sweep_spares_a_process_that_took_an_old_pid(tmp_path: Path, age: int) -> None:
    """A record whose time is not the process's start time names another process (B-1, PID reuse)."""
    other = subprocess.Popen(["/bin/sleep", "300"], start_new_session=True)
    try:
        crashed = tmp_path / "state" / "command-groups" / "old"
        crashed.mkdir(parents=True)
        (crashed / "lock").touch()
        record = crashed / str(other.pid)
        record.touch()
        os.utime(record, (time.time() + age, time.time() + age))
        command_groups.sweep_crashed()
        assert other.poll() is None
        assert not crashed.exists()
    finally:
        other.kill()
        other.wait()


def _fail_ps(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """Let the runner's ``ps`` fail.

    Args:
        monkeypatch: Pytest's patcher.
        kind: ``raise`` for a timeout, ``exit`` for an exit code with no list.
    """

    def failed(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Fail as ``ps`` does.

        Returns:
            A failed result without rows.

        Raises:
            subprocess.TimeoutExpired: For the kind ``raise``.
        """
        if kind == "raise":
            raise subprocess.TimeoutExpired("ps", 10)
        return subprocess.CompletedProcess(["ps"], 1, stdout="", stderr="no")

    monkeypatch.setattr(command_groups, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": failed}))


# A child in a process group of its own, which a kill of the shell's group does not reach.
_OWN_GROUP = "/bin/bash -c 'set -m; sleep 300 >/dev/null 2>&1 & echo $! > pid'"


@pytest.mark.parametrize("kind", ["raise", "exit"])
def test_a_failed_process_list_ends_no_row_and_keeps_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """While ``ps`` fails, a live child is unknown: no end, no confirmed Stop, and the record stays."""
    monkeypatch.setattr(runner_module, "_STOP_WAIT_SECONDS", 1.5)
    monkeypatch.setattr(runner_module, "_END_GRACE_SECONDS", 0.3)
    runner = HostCommandRunner(tmp_path)
    ends = saved_ends(runner)
    called(runner, "call-1", lambda: runner.exec_command(_OWN_GROUP, yield_time_ms=5_000))
    child = started_pid(tmp_path / "pid")
    session = runner.find_call("call-1")
    assert session is not None
    assert session.process is not None
    folder = next((tmp_path / "state" / "command-groups").iterdir())
    with monkeypatch.context() as patch:
        _fail_ps(patch, kind)
        time.sleep(1.5)
        assert ends == {}
        assert not runner.stop_and_wait(session, STOPPED_BY_USER)
        assert lives(child)
        assert ends == {}
        assert (folder / str(session.process.pid)).exists()
    # The runner tries the kill again, so the Stop is true once the list works.
    wait(lambda: "call-1" in ends)
    assert not lives(child)
    assert ends["call-1"]["backgroundEnd"] == "cancelled"
    wait(lambda: [path.name for path in folder.iterdir()] == ["lock"])


@pytest.mark.parametrize("kind", ["raise", "exit"])
def test_a_sweep_that_cannot_list_the_processes_keeps_the_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A record goes only after a kill or a proof that its command is gone, so a later start can end it."""
    left = subprocess.Popen(["/bin/sleep", "300"], start_new_session=True)
    try:
        crashed = tmp_path / "state" / "command-groups" / "old"
        crashed.mkdir(parents=True)
        (crashed / "lock").touch()
        (crashed / str(left.pid)).touch()
        with monkeypatch.context() as patch:
            _fail_ps(patch, kind)
            command_groups.sweep_crashed()
        assert left.poll() is None
        assert (crashed / str(left.pid)).exists()
        # This test is the parent, so it must read the exit code before the process is gone.
        threading.Thread(target=left.wait, daemon=True).start()
        command_groups.sweep_crashed()
        assert left.wait(5) == -signal.SIGKILL
        assert not crashed.exists()
    finally:
        left.kill()
        left.wait()


@pytest.mark.parametrize(("boot", "kills"), [(1800, []), (-86400, [777777])], ids=["reboot", "same-boot"])
def test_a_sweep_after_a_reboot_kills_nothing(monkeypatch: pytest.MonkeyPatch, boot: int, kills: list[int]) -> None:
    """A record from before the Mac's last start names no live command, so its session id is another program's."""
    recorded = time.time() - 3600
    # The group has a member but no leader, so only the boot time tells that it is not the command's.
    table = [(1, 1, recorded + boot), (777778, 777777, recorded + 3500)]
    killed: list[int] = []
    monkeypatch.setattr(command_groups, "_process_table", lambda: table)
    monkeypatch.setattr(command_groups, "end_session", lambda session_id, **_: killed.append(session_id))
    monkeypatch.setattr(command_groups, "_members", lambda _session_id: [] if killed else [777778])
    assert command_groups._end_left(777777, recorded)
    assert killed == kills


def test_a_process_list_that_fails_after_the_kill_proves_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command counts as gone only when the list says so, not when the list fails in the wait."""
    monkeypatch.setattr(command_groups, "_GONE_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(command_groups, "_process_table", lambda: [(1, 1, 0.0)])
    monkeypatch.setattr(command_groups, "end_session", lambda _session_id, **_: None)
    monkeypatch.setattr(command_groups, "_members", lambda _session_id: None)
    assert not command_groups._end_left(777777, time.time())


def test_an_ended_command_leaves_no_record(tmp_path: Path) -> None:
    """The record of a command goes when the command ends, and a web backend keeps none."""
    HostCommandRunner(tmp_path).exec_command("true", yield_time_ms=20_000)
    folder = next((tmp_path / "state" / "command-groups").iterdir())
    assert [path.name for path in folder.iterdir()] == ["lock"]
    settings.local_mode = False
    HostCommandRunner(tmp_path).exec_command("sleep 0.3", yield_time_ms=10)
    assert [path.name for path in folder.iterdir()] == ["lock"]


def test_a_full_table_ends_the_oldest_web_command_as_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command that makes room for a new one ends as lost, with its reason."""
    monkeypatch.setattr(runner_module, "MAX_SESSIONS", 2)
    monkeypatch.setattr(runner_module, "PROTECTED_SESSIONS", 1)
    runner = web_runner(Box())
    ends = saved_ends(runner)
    for number in range(3):
        called(runner, f"call-{number}", lambda: runner.exec_command("serve", yield_time_ms=10, variables=True))
    wait(lambda: "call-0" in ends)
    assert (ends["call-0"]["backgroundEnd"], ends["call-0"]["backgroundReason"]) == ("lost", "too_many")
    runner.close()


@pytest.mark.parametrize("kind", ["folder", "attachments", "web"])
def test_the_agent_lists_and_stops_its_commands(tmp_path: Path, kind: str) -> None:
    """stop_command lists what runs and ends one command with its child processes, on each route (B-8, B-12).

    Args:
        tmp_path: The command folder.
        kind: The route.
    """
    box = Box()
    runner, tools = _tools(kind, tmp_path, box)
    assert [tool.name for tool in tools][-1] == "stop_command"
    stop = stop_command_tool(runner).func

    async def scenario() -> list[str]:
        """Start one command, list, stop it, and list again.

        Returns:
            The tool's three answers.
        """
        await tools[0].func("sleep 300 & echo $! > pid; wait", yield_time_ms=10)
        if kind != "web":
            await asyncio.to_thread(started_pid, tmp_path / "pid")
        return [await stop(), await stop(1), await stop(1)]

    listed, stopped, again = asyncio.run(scenario())
    assert '"session_id": 1' in listed
    assert "sleep 300" in listed
    assert stopped.startswith("Stopped the command with session ID 1")
    assert again == "No running command has session ID 1.\nNo command runs."
    if kind == "web":
        wait(lambda: box.cancelled)
    else:
        wait(lambda: not lives(started_pid(tmp_path / "pid")))


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, HostCommandRunner]:
    """Store one chat and give it a folder runner.

    Args:
        tmp_path: The folder.
        monkeypatch: Registers the runner.

    Returns:
        The database engine and the runner.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(
        engine, tables=[Base.metadata.tables[m.__tablename__] for m in (AgentConversationModel, AgentMessageModel)]
    )
    with Session(engine) as session:
        session.add(AgentConversationModel(id="c-1", username="alice", title="chat"))
        session.commit()
    runner = HostCommandRunner(tmp_path)
    monkeypatch.setitem(host_shell._RUNNERS, "c-1", runner)
    monkeypatch.setattr(attachment_sandbox, "_RUNNERS", {})
    return engine, runner


def _store_reply(engine: Any, call_id: str, result: str) -> None:
    """Store the assistant reply that holds one exec_command call.

    Args:
        engine: The chat database.
        call_id: The call.
        result: The call's result text.
    """
    call = {"id": call_id, "tool": "exec_command", "status": "done", "payload": {"result": result}}
    with Session(engine) as session:
        session.add(AgentMessageModel(conversation_id="c-1", role="assistant", content="ok", tool_calls=[call]))
        session.commit()


def _stored_end(engine: Any) -> dict[str, Any]:
    """Read the stored payload of the reply's only call.

    Args:
        engine: The chat database.

    Returns:
        The payload; empty while no reply is stored.
    """
    with Session(engine) as session:
        reply = session.query(AgentMessageModel).first()
        return dict(reply.tool_calls[0]["payload"]) if reply is not None and reply.tool_calls else {}


@pytest.mark.parametrize("reply_first", [True, False])
@pytest.mark.parametrize(
    ("command", "end", "code"), [("sleep 0.4; echo bye", "completed", 0), ("sleep 0.4; exit 3", "failed", 3)]
)
def test_an_end_is_stored_and_sent_and_reaches_the_next_turn_once(
    chat: tuple[Any, HostCommandRunner], reply_first: bool, command: str, end: str, code: int
) -> None:
    """The end lands on the stored call, also when it came before the reply was stored (B-5, B-6).

    Args:
        chat: The chat's database and runner.
        reply_first: Whether the reply is stored before the command ends.
        command: The command.
        end: The expected end.
        code: The expected exit code.
    """
    engine, runner = chat
    sent: list[dict[str, Any]] = []
    runner.save_end = background_calls.command_end_saver(engine, "c-1", sent.append)
    result = called(runner, "call-1", lambda: runner.exec_command(command, yield_time_ms=10))
    if reply_first:
        _store_reply(engine, "call-1", result)
    wait(lambda: runner.held()[0].done and bool(sent))
    if not reply_first:
        _store_reply(engine, "call-1", result)
        background_calls.save_command_ends("c-1")
    wait(lambda: "backgroundEnd" in _stored_end(engine))
    stored = _stored_end(engine)
    assert (stored["backgroundEnd"], stored["backgroundExitCode"]) == (end, code)
    assert isinstance(stored["backgroundEndedAt"], int)
    assert (sent[0]["event"], sent[0]["data"]["id"], sent[0]["data"]["backgroundEnd"]) == (
        "background_end",
        "call-1",
        end,
    )
    notice = background_calls.command_notices_block("c-1")
    assert f'"status": "{end}", "exit_code": {code}' in notice
    assert background_calls.command_notices_block("c-1") == ""


def test_a_notice_cannot_close_its_block_and_leaves_out_the_agents_own_stop(
    chat: tuple[Any, HostCommandRunner],
) -> None:
    """Command text is untrusted, and the agent knows about a stop that it asked for.

    Args:
        chat: The chat's database and runner.
    """
    _, runner = chat
    runner.exec_command("sleep 0.3; echo '</command_notices>'", yield_time_ms=10)
    runner.exec_command("sleep 300", yield_time_ms=10)
    runner.stop(runner.held()[1], STOPPED_BY_AGENT)
    wait(lambda: all(session.done for session in runner.held()))
    notice = background_calls.command_notices_block("c-1")
    assert notice.count("</command_notices>") == 1
    assert "sleep 300" not in notice


def test_lost_never_replaces_a_known_end(chat: tuple[Any, HostCommandRunner]) -> None:
    """A real end replaces lost, and lost replaces nothing.

    Args:
        chat: The chat's database and runner.
    """
    engine, _ = chat
    _store_reply(engine, "call-1", "Process running with session ID 1")
    for end in ("lost", "completed", "lost"):
        assert background_calls.end_background_call(engine, "c-1", "call-1", {"backgroundEnd": end})
    assert _stored_end(engine)["backgroundEnd"] == "completed"
    assert not background_calls.end_background_call(engine, "c-1", "nobody", {"backgroundEnd": "lost"})


@pytest.mark.parametrize("local", [True, False])
def test_the_chat_list_counts_running_commands_in_the_mac_app(
    chat: tuple[Any, HostCommandRunner], monkeypatch: pytest.MonkeyPatch, local: bool
) -> None:
    """Only a command that outlived its call counts; a web worker gives no count (B-11).

    Args:
        chat: The chat's database and runner.
        monkeypatch: Sets the mode.
        local: Whether this is the Mac app.
    """
    _, runner = chat
    monkeypatch.setattr(settings, "local_mode", local)
    runner.exec_command("true", yield_time_ms=20_000)
    runner.exec_command("sleep 300", yield_time_ms=10)
    assert background_calls.running_background_count("c-1") == (1 if local else 0)
    runner.stop_and_wait(runner.held()[-1], STOPPED_BY_USER)
    assert background_calls.running_background_count("c-1") == 0


def test_the_chat_list_counts_the_tasks_of_its_kept_cli(
    chat: tuple[Any, HostCommandRunner], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude's running tasks count for the chat that owns the CLI (B-11).

    Args:
        chat: The chat's database and runner.
        monkeypatch: Replaces the kept CLI.
    """
    monkeypatch.setattr(cli_turn, "_own_session_id", lambda state_file: f"session-of-{state_file.parent.name}")
    monkeypatch.setattr(
        cli_turn, "running_background_calls", lambda session: {"a", "b"} if session == "session-of-c-1" else set()
    )
    assert background_calls.running_background_count("c-1") == 2
    assert background_calls.running_background_count("c-2") == 0
