"""Tests for the artifact job worker (SKY-1053).

The worker runs on a SQLite file with a fake box, so the tests show the job
states, the progress lines, the stop through the heartbeat, the cap and the
agent loop without a sandbox or a model.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

from ...api.routers import artifact_jobs as artifact_jobs_router
from ...billing.budgets import AccountFundsError, BudgetInsufficientError
from ...billing.operation_pricing import UnpricedOperationError
from ...billing.runtime import BudgetRuntime, ProviderFailedError, UsagePendingError
from ...billing.signals import TRAFFIC_UNMEASURED, TRAFFIC_USED, BudgetReached
from ...billing.vercel_usage import PACKAGE_REGISTRY_HOSTS
from ...config import HOSTED_TARGET_URLS, Settings
from ...exceptions import ServiceError
from ...service_gateway.optimization.blackbox.sandbox_contract import CommandResult
from ...storage.artifacts import JOB_HEARTBEAT_TIMEOUT_SECONDS, ArtifactJobRecord, ArtifactJobStore, ArtifactStore
from ...storage.models import AgentConversationModel, ArtifactJobModel, Base, ExecutionOperationModel
from .. import artifact_job
from .. import engine as engine_module
from ..artifact_job import (
    JobBox,
    job_api_url,
    job_hosts,
    parse_progress,
    run_next_artifact_job,
    stop_artifact_jobs,
    sweep_lost_artifact_jobs,
    tool_line,
)

_OWNER = "owner@example.test"
_SCRIPT = {"kind": "script", "title": "t", "network": False, "max_seconds": 60, "command": "run.sh", "files": {}}
_AGENT = {
    "kind": "agent",
    "title": "t",
    "network": False,
    "max_seconds": 60,
    "prompt": "do it",
    "tools": ["run_command", "write_file"],
    "model": "m",
}
_SETTINGS = Settings()


class FakeSession:
    """A sandbox that plays a scripted command and records what it got."""

    def __init__(self, run: Callable[..., CommandResult] | None = None) -> None:
        """Keep the command behavior.

        Args:
            run: Plays one command; a clean exit when None.
        """
        self._run = run or (lambda *_args, **_kwargs: CommandResult(exit_code=0))
        self.files: dict[str, str] = {}
        self.commands: list[str] = []
        self.closed = threading.Event()

    def write_files(self, files: dict[str, str]) -> None:
        """Keep written files.

        Args:
            files: Path to text.
        """
        self.files.update(files)

    def read_file(self, path: str) -> str | None:
        """Read a written file.

        Args:
            path: The path.

        Returns:
            The text, or None.
        """
        return self.files.get(path)

    def run(self, command: str, **kwargs: Any) -> CommandResult:
        """Play one command.

        Args:
            command: The command.
            **kwargs: The run options, with ``on_output``.

        Returns:
            The scripted result.
        """
        self.commands.append(command)
        return self._run(self, command, **kwargs)

    def close(self) -> None:
        """Mark the box closed."""
        self.closed.set()


def make_box(session: FakeSession, chat: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> JobBox:
    """Wrap a fake session in a job box with a fixed cost of 4 cents.

    Args:
        session: The fake sandbox.
        chat: The fake model call.

    Returns:
        The box.
    """
    return JobBox(session=session, spent_cents=lambda: 4, close=session.close, chat=chat)  # type: ignore[arg-type]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Yield a SQLite file engine with the schema and one chat.

    Args:
        tmp_path: The test's own folder, for the database file.

    Yields:
        The engine.
    """
    # SKY-1285: the monitor thread and the test thread must each have their own
    # connection, like on PostgreSQL. On one shared in-memory connection, the
    # heartbeat's session end rolled back a stop that the test had not yet
    # committed, so the job ended "failed". BEGIN IMMEDIATE serializes the
    # writers, so two read-then-write transactions cannot deadlock.
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")

    @event.listens_for(engine, "connect")
    def _no_auto_begin(dbapi_connection: Any, _record: Any) -> None:
        """Let the ``begin`` listener open each transaction."""
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin_immediate(connection: Any) -> None:
        """Take the write lock when the transaction starts."""
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(AgentConversationModel(id="chat-owner", username=_OWNER, title="t"))
        session.commit()
    yield engine
    engine.dispose()


def _job(engine: Engine, request: dict[str, Any]) -> tuple[ArtifactJobStore, str]:
    """Create an artifact and one queued job on it.

    Args:
        engine: The engine.
        request: The job request.

    Returns:
        The job store and the job id.
    """
    artifact = ArtifactStore(engine).create(_OWNER, conversation_id="chat-owner", kind="app", title="t", content="x")
    jobs = ArtifactJobStore(engine)
    return jobs, jobs.create(_OWNER, artifact.id, request).id


def _run(engine: Engine, box: JobBox | BaseException, seen: list[tuple[ArtifactJobRecord, str]] | None = None) -> bool:
    """Run the next job with a fixed box, or a box that fails to open.

    Args:
        engine: The engine.
        box: The box, or the error that the opener raises.
        seen: Collects the job and token that the opener gets.

    Returns:
        Whether a job ran.
    """

    def opener(record: ArtifactJobRecord, token: str) -> JobBox:
        """Give the fixed box."""
        if seen is not None:
            seen.append((record, token))
        if isinstance(box, BaseException):
            raise box
        return box

    return run_next_artifact_job(engine, _SETTINGS, open_box=opener, heartbeat_seconds=0.02)


def test_parse_progress_reads_text_and_optional_counts() -> None:
    """A progress line gives its text and counts; any other line is output."""
    assert parse_progress('SKYNET_PROGRESS {"text": "rows", "done": 2, "total": 5}') == ("rows", 2, 5)
    assert parse_progress('SKYNET_PROGRESS {"text": "rows"}') == ("rows", None, None)
    assert parse_progress('SKYNET_PROGRESS {"text": "x", "done": true}') == ("x", None, None)
    assert parse_progress("SKYNET_PROGRESS nope") is None
    assert parse_progress('SKYNET_PROGRESS {"done": 1}') is None
    assert parse_progress("hello") is None


def test_a_script_completes_with_progress_output_and_cost(engine: Engine) -> None:
    """A script job writes its files, splits progress from output and ends completed with its cost."""

    def play(session: FakeSession, _command: str, *, on_output: Any, timeout_seconds: float, **_: Any) -> CommandResult:
        """Stream progress and output in uneven pieces."""
        assert timeout_seconds == 60
        on_output("stdout", 'line one\nSKYNET_PROGRESS {"text": "half", "do')
        on_output("stdout", 'ne": 1, "total": 2}\nlast')
        return CommandResult(exit_code=0)

    jobs, job_id = _job(engine, {**_SCRIPT, "files": {"run.sh": "echo"}})
    session = FakeSession(play)
    assert _run(engine, make_box(session)) is True
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason, job.cost_cents) == ("completed", None, 4)
    assert job.progress == {"text": "half", "done": 1, "total": 2}
    assert job.summary == "line one\nlast\n"
    assert jobs.output(_OWNER, job_id, 0, 1000)[0] == "line one\nlast\n"
    assert session.files == {"run.sh": "echo"}
    assert session.closed.is_set()
    assert _run(engine, make_box(FakeSession())) is False


def test_a_non_zero_exit_fails_the_job(engine: Engine) -> None:
    """A script that exits with an error fails with exit_code."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, make_box(FakeSession(lambda *_a, **_k: CommandResult(exit_code=3))))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "exit_code")
    assert job.summary is not None
    assert job.summary.startswith("Exit code 3.")


def test_a_timeout_fails_the_job_with_time_limit(engine: Engine) -> None:
    """A script that meets its time limit fails with time_limit."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, make_box(FakeSession(lambda *_a, **_k: CommandResult(exit_code=124, timed_out=True))))
    assert jobs.get(_OWNER, job_id).reason == "time_limit"


def test_a_user_stop_closes_the_box_and_keeps_stopped(engine: Engine) -> None:
    """A stop during the run closes the box through the heartbeat, and the end keeps the stop."""
    jobs, job_id = _job(engine, _SCRIPT)

    def play(session: FakeSession, *_args: Any, **_kwargs: Any) -> CommandResult:
        """Stop the job, then wait for the monitor to close the box."""
        jobs.stop(_OWNER, job_id)
        assert session.closed.wait(5)
        return CommandResult(exit_code=-1)

    _run(engine, make_box(FakeSession(play)))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("stopped", "stopped_by_user")


def test_a_deleted_artifact_closes_the_box_and_ends_quietly(engine: Engine) -> None:
    """A delete during the run closes the box, and the worker writes nothing back."""
    jobs, _job_id = _job(engine, _SCRIPT)
    artifact_id = jobs.list_jobs(_OWNER)[0].artifact_id

    def play(session: FakeSession, *_args: Any, **_kwargs: Any) -> CommandResult:
        """Delete the artifact, then wait for the monitor to close the box."""
        ArtifactStore(engine).delete(_OWNER, artifact_id)
        assert session.closed.wait(5)
        raise RuntimeError("box closed")

    assert _run(engine, make_box(FakeSession(play))) is True
    assert jobs.list_jobs(_OWNER) == []


def test_a_failing_cost_read_still_lets_the_heartbeat_close_a_stopped_box(engine: Engine) -> None:
    """A beat whose cost read fails still marks the job alive and still sees a stop."""
    jobs, job_id = _job(engine, _SCRIPT)
    closed: list[bool] = []

    def play(session: FakeSession, *_args: Any, **_kwargs: Any) -> CommandResult:
        """Stop the job, then check that the monitor closes the box."""
        jobs.stop(_OWNER, job_id)
        closed.append(session.closed.wait(2))
        return CommandResult(exit_code=-1)

    def broken() -> int:
        """Fail like a locked budget row."""
        raise RuntimeError("budget row locked")

    session = FakeSession(play)
    _run(engine, JobBox(session=session, spent_cents=broken, close=session.close, chat=None))  # type: ignore[arg-type]
    assert closed == [True]


def test_the_heartbeat_runs_while_the_box_opens_and_a_stop_then_closes_the_box(engine: Engine) -> None:
    """A slow box open keeps the job alive, and a stop during the open closes the box when it opens."""
    jobs, job_id = _job(engine, _SCRIPT)
    ran_closed: list[bool] = []
    session = FakeSession(lambda s, *_a, **_k: ran_closed.append(s.closed.is_set()) or CommandResult(exit_code=0))
    alive: list[bool] = []

    def opener(record: ArtifactJobRecord, _token: str) -> JobBox:
        """Open slowly, and get a stop while the box opens."""
        before = jobs.get(_OWNER, record.id).updated_at
        beat = threading.Event()
        for _ in range(200):
            if jobs.get(_OWNER, record.id).updated_at != before:
                beat.set()
                break
            beat.wait(0.01)
        alive.append(beat.is_set())
        jobs.stop(_OWNER, job_id)
        beat.clear()
        beat.wait(0.1)
        return make_box(session)

    run_next_artifact_job(engine, _SETTINGS, open_box=opener, heartbeat_seconds=0.02)
    assert alive == [True]
    assert ran_closed in ([], [True])
    assert jobs.get(_OWNER, job_id).status == "stopped"


@pytest.mark.parametrize(
    "error",
    [
        BudgetReached(),
        BudgetInsufficientError("no room"),
    ],
)
def test_the_cap_at_open_stops_the_job_with_cap_reached(engine: Engine, error: BaseException) -> None:
    """A box that does not fit in the artifact's cap stops the job with cap_reached."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, error)
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("stopped", "cap_reached")


@pytest.mark.parametrize("cause", [TRAFFIC_USED, TRAFFIC_UNMEASURED])
def test_a_job_that_its_traffic_stops_does_not_blame_the_cap(engine: Engine, cause: str) -> None:
    """A box that its network traffic stopped gives that cause, because a higher cap does not help."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, BudgetReached("The sandbox stopped.", cause))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("stopped", cause)


@pytest.mark.parametrize(
    ("error", "ended"),
    [
        (AccountFundsError("empty wallet"), ("stopped", "no_funds")),
        (UnpricedOperationError("no price"), ("failed", "unavailable")),
        (ServiceError("sandbox refused"), ("failed", "unavailable")),
        (ProviderFailedError("provider failed"), ("failed", "model_failed")),
        # Other work holds the cap's headroom past the budget wait.
        (UsagePendingError("usage pending"), ("failed", "unavailable")),
    ],
)
def test_an_expected_failure_ends_the_job_with_its_own_reason(
    engine: Engine, error: BaseException, ended: tuple[str, str]
) -> None:
    """An empty wallet, a missing price, a sandbox refusal, a failed provider or a busy budget is not an internal error."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, error)
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ended


def test_the_cap_in_an_agent_step_stops_the_job(engine: Engine) -> None:
    """A model step that does not fit in the cap stops the job with cap_reached and keeps the cost."""
    jobs, job_id = _job(engine, _AGENT)

    def chat(_body: dict[str, Any]) -> dict[str, Any]:
        """Refuse the step."""
        raise BudgetReached()

    _run(engine, make_box(FakeSession(), chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason, job.cost_cents) == ("stopped", "cap_reached", 4)


def test_a_box_error_fails_the_job_with_internal_error(engine: Engine) -> None:
    """An unknown error fails the job and the worker thread goes on."""
    jobs, job_id = _job(engine, _SCRIPT)
    _run(engine, RuntimeError("broker down"))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "internal_error")


def test_the_sweep_fails_a_lost_job_stops_its_box_and_nothing_runs_it_again(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep fails a job with no heartbeat as worker_lost, stops its box, and the next pass does not run it."""
    stops: list[tuple[str, bool, str]] = []

    def stop_boxes(owner: str, *, local_mode: bool, docker_bin: str) -> int:
        """Record the box stop by the job's owner tag."""
        stops.append((owner, local_mode, docker_bin))
        return 1

    monkeypatch.setattr(artifact_job, "stop_job_sandboxes", stop_boxes)
    jobs, job_id = _job(engine, _SCRIPT)
    jobs.claim()
    late = datetime.now(UTC) + timedelta(seconds=JOB_HEARTBEAT_TIMEOUT_SECONDS + 30)
    real_sweep = ArtifactJobStore.sweep_stale

    def sweep(self: ArtifactJobStore, now: datetime | None = None) -> list[str]:
        """Sweep as if five minutes passed."""
        return real_sweep(self, late)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ArtifactJobStore, "sweep_stale", sweep)
        assert sweep_lost_artifact_jobs(engine, _SETTINGS) == [job_id]
    assert stops == [(f"artifact-job:{job_id}", _SETTINGS.local_mode, _SETTINGS.docker_bin)]
    assert _run(engine, make_box(FakeSession())) is False
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "worker_lost")


def test_the_worker_sweeps_lost_jobs_on_its_own_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweep runs on a thread of its own, so it runs while every job slot is busy."""
    stop = threading.Event()
    passes: list[int] = []

    def sweep(_engine: Any, _settings: Any) -> list[str]:
        """Fail once, sweep once, then stop the loop."""
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("db down")
        stop.set()
        return ["j1"]

    monkeypatch.setattr(engine_module, "sweep_lost_artifact_jobs", sweep)
    fake = type("FakeWorker", (), {"_job_store": type("Store", (), {"engine": object()})(), "_poll_interval": 0.01})()
    engine_module.BackgroundWorker._artifact_job_sweep_loop(fake, stop)  # type: ignore[arg-type]
    assert len(passes) == 2


def test_an_idle_sweep_is_one_statement(engine: Engine) -> None:
    """With only final and queued jobs, the sweep reads once and writes nothing."""
    jobs, job_id = _job(engine, _SCRIPT)
    jobs.claim()
    jobs.finish(job_id, "completed")
    _job(engine, _SCRIPT)
    assert jobs.get(_OWNER, job_id).cost_final is True
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))

    assert sweep_lost_artifact_jobs(engine, _SETTINGS) == []

    assert len([statement for statement in statements if not statement.startswith("BEGIN")]) == 1


@pytest.mark.parametrize("state", ["running", "stopped", "unsettled"])
def test_each_open_job_still_reaches_both_sweeps(engine: Engine, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """A running job, a stopped job with no worker end, and an ended job with an open cost are sweep work."""
    jobs, job_id = _job(engine, _SCRIPT)
    jobs.claim()
    if state == "stopped":
        jobs.stop(_OWNER, job_id)
    if state == "unsettled":
        jobs.finish(job_id, "completed")
        with Session(engine) as session:
            row = session.get_one(ArtifactJobModel, job_id)
            row.result = {**(row.result or {}), "cost_final": False}
            session.commit()
    passes: list[str] = []
    for name in ("sweep_stale", "settle_costs"):
        monkeypatch.setattr(ArtifactJobStore, name, lambda _self, name=name: passes.append(name) or [])

    assert sweep_lost_artifact_jobs(engine, _SETTINGS) == []
    assert passes == ["sweep_stale", "settle_costs"]


def test_a_claim_is_reported_before_the_job_runs(engine: Engine) -> None:
    """The worker hears of a claim before the box opens, and hears nothing with no job."""
    seen: list[str] = []

    def opener(_record: ArtifactJobRecord, _token: str) -> JobBox:
        """Give a box and note that it opened."""
        seen.append("box")
        return make_box(FakeSession())

    def run_next() -> bool:
        """Run one pass."""
        return run_next_artifact_job(engine, _SETTINGS, open_box=opener, on_claim=lambda: seen.append("claim"))

    assert run_next() is False
    assert seen == []
    _job(engine, _SCRIPT)
    assert run_next() is True
    assert seen == ["claim", "box"]


def test_a_failed_box_stop_does_not_skip_the_other_lost_jobs(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """One box that fails to stop leaves the other lost boxes to stop."""
    stops: list[str] = []

    def stop_boxes(owner: str, **_kwargs: Any) -> int:
        """Fail the first stop."""
        stops.append(owner)
        if len(stops) == 1:
            raise RuntimeError("provider down")
        return 1

    monkeypatch.setattr(artifact_job, "stop_job_sandboxes", stop_boxes)
    monkeypatch.setattr(ArtifactJobStore, "sweep_stale", lambda _self: ["a", "b"])
    jobs, _job_id = _job(engine, _SCRIPT)
    jobs.claim()
    assert sweep_lost_artifact_jobs(engine, _SETTINGS) == ["a", "b"]
    assert stops == ["artifact-job:a", "artifact-job:b"]


def test_a_worker_shutdown_fails_its_running_job_and_closes_the_box(engine: Engine) -> None:
    """A shutdown ends the job as worker_lost and closes its box, so the box does not bill after the exit."""
    jobs, job_id = _job(engine, _SCRIPT)
    started = threading.Event()

    def play(session: FakeSession, *_args: Any, **_kwargs: Any) -> CommandResult:
        """Run until the box closes."""
        started.set()
        assert session.closed.wait(5)
        return CommandResult(exit_code=-1)

    session = FakeSession(play)
    # A long heartbeat, so only the shutdown can close the box in time.
    thread = threading.Thread(
        target=run_next_artifact_job,
        args=(engine, _SETTINGS),
        kwargs={"open_box": lambda *_a: make_box(session), "heartbeat_seconds": 30},
    )
    thread.start()
    assert started.wait(5)
    assert stop_artifact_jobs(engine) == [job_id]
    assert session.closed.is_set()
    thread.join(5)
    assert not thread.is_alive()
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "worker_lost")
    assert stop_artifact_jobs(engine) == []


def test_the_worker_stop_ends_the_artifact_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker's stop ends the artifact jobs of this process before it joins its threads."""
    ended: list[Any] = []
    db = object()
    monkeypatch.setattr(engine_module, "stop_artifact_jobs", ended.append)
    fake = type(
        "FakeWorker",
        (),
        {
            "_running": True,
            "_sweep_stop": threading.Event(),
            "_run_gate": engine_module._PollGate(1.0),
            "_artifact_gate": engine_module._PollGate(1.0),
            "_queue_lock": threading.Lock(),
            "_pending_jobs": [],
            "_cancel_events": {},
            "_threads": [],
            "_job_store": type("Store", (), {"engine": db})(),
        },
    )()
    engine_module.BackgroundWorker.stop(fake)  # type: ignore[arg-type]
    assert ended == [db]


def test_the_job_runtime_keeps_each_usage_record_on_the_job(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each reservation of the job's runtime goes on the job, so the job's cost counts only its own work."""
    jobs, job_id = _job(engine, _SCRIPT)
    other, other_id = _job(engine, _SCRIPT)
    now = datetime.now(UTC)
    with Session(engine) as session:
        for operation_id, cents in (("op-a", 2), ("op-b", 7)):
            session.add(
                ExecutionOperationModel(
                    id=operation_id,
                    budget_id="budget-1",
                    operation_key=operation_id,
                    attempt=0,
                    generation=0,
                    phase="setup",
                    cost_kind="sandbox",
                    request_fingerprint="f",
                    admission_fingerprint="f",
                    price_snapshot={},
                    state="settled",
                    max_units=10 * 10**9,
                    max_wallet_units=10 * 10**9,
                    actual_units=cents * 10**9,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()
    ids = iter(["op-a", "op-b"])
    monkeypatch.setattr(BudgetRuntime, "reserve", lambda *_a, **_k: type("Op", (), {"id": next(ids)})())
    mine = artifact_job.JobRuntime(
        object(), jobs=jobs, job_id=job_id, username=_OWNER, budget_id="budget-1", generation=0, phase="setup"
    )  # type: ignore[arg-type]
    theirs = artifact_job.JobRuntime(
        object(), jobs=other, job_id=other_id, username=_OWNER, budget_id="budget-1", generation=0, phase="setup"
    )  # type: ignore[arg-type]
    assert mine.reserve(object(), operation_key="k", cost_kind="sandbox").id == "op-a"  # type: ignore[arg-type]
    theirs.reserve(object(), operation_key="k", cost_kind="sandbox")  # type: ignore[arg-type]
    assert (jobs.cost(job_id), jobs.cost(other_id)) == (2, 7)


def test_a_stop_right_after_the_claim_opens_no_box(engine: Engine) -> None:
    """A job stopped before its box opens ends stopped, and no box opens or bills."""
    jobs, job_id = _job(engine, _SCRIPT)
    real_claim = ArtifactJobStore.claim

    def claim(self: ArtifactJobStore) -> tuple[ArtifactJobRecord, str] | None:
        """Claim, then get the user's stop at once."""
        claimed = real_claim(self)
        jobs.stop(_OWNER, job_id)
        return claimed

    seen: list[tuple[ArtifactJobRecord, str]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ArtifactJobStore, "claim", claim)
        assert _run(engine, make_box(FakeSession()), seen) is True
    assert seen == []
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("stopped", "stopped_by_user")


def test_output_with_no_line_end_reaches_the_job_while_the_command_runs(engine: Engine) -> None:
    """A progress bar that redraws with a carriage return shows output before the command ends."""
    jobs, job_id = _job(engine, _SCRIPT)
    jobs.claim()
    sink = artifact_job.OutputSink(jobs, job_id)
    for percent in range(100):
        sink("stderr", f"{percent:3d}% |{'#' * 60}|\r")
    assert jobs.output(_OWNER, job_id, 0, 100_000)[0]
    assert sink.tail


def test_an_agent_uses_its_tools_reads_messages_and_finishes(engine: Engine) -> None:
    """An agent job runs its tools in the box, reads a queued message and ends with finish."""
    jobs, job_id = _job(engine, _AGENT)
    jobs.queue_message(_OWNER, job_id, "also count rows")
    bodies: list[dict[str, Any]] = []
    replies = iter(
        [
            {
                "role": "assistant",
                "content": "working",
                "tool_calls": [
                    {"id": "a", "function": {"name": "write_file", "arguments": '{"path": "x.py", "content": "1"}'}},
                    {"id": "b", "function": {"name": "run_command", "arguments": '{"command": "python x.py"}'}},
                    {"id": "c", "function": {"name": "report_progress", "arguments": '{"text": "ran", "done": 1}'}},
                    {"id": "d", "function": {"name": "read_file", "arguments": '{"path": "x.py"}'}},
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "e", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    session = FakeSession(lambda *_a, **_k: CommandResult(exit_code=0, stdout="ok"))
    _run(engine, make_box(session, chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary, job.cost_cents) == ("completed", "done", 4)
    assert job.progress == {"text": "ran", "done": 1, "total": None}
    assert session.files == {"x.py": "1"}
    assert session.commands == ["python x.py"]
    tool_names = [tool["function"]["name"] for tool in bodies[0]["tools"]]
    assert tool_names == ["run_command", "write_file", "report_progress", "report_problem", "finish"]
    assert {"role": "user", "content": "also count rows"} in bodies[0]["messages"]
    results = _tool_results(bodies[1])
    assert results["b"].startswith("exit 0")
    assert results["d"] == "The tool read_file is not available."


def test_a_refused_tool_call_goes_back_to_the_agent_and_the_job_goes_on(engine: Engine) -> None:
    """The broker refuses a bad path; the agent gets the error as the tool result, not a failed job."""
    jobs, job_id = _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    replies = iter(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "a", "function": {"name": "write_file", "arguments": '{"path": "/tmp/x", "content": "1"}'}}
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "b", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    class RefusingSession(FakeSession):
        """A sandbox whose broker refuses absolute paths."""

        def write_files(self, files: dict[str, str]) -> None:
            """Refuse the write like the broker.

            Args:
                files: Path to text.

            Raises:
                ServiceError: Always.
            """
            raise ServiceError("Sandbox paths must be relative.")

    _run(engine, make_box(RefusingSession(), chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary) == ("completed", "done")
    results = _tool_results(bodies[1])
    assert results["a"] == "The tool failed: Sandbox paths must be relative."


def test_half_a_character_in_a_tool_call_goes_back_to_the_agent(engine: Engine) -> None:
    """The sandbox client cannot send half a character; the agent gets the error, not a failed job."""
    jobs, job_id = _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    write = {"name": "write_file", "arguments": '{"path": "x", "content": "\\ud83d"}'}
    finish = {"name": "finish", "arguments": '{"summary": "done"}'}
    replies = iter(
        {"role": "assistant", "tool_calls": [{"id": name, "function": call}]}
        for name, call in (("a", write), ("b", finish))
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    class EncodingSession(FakeSession):
        """A sandbox client that encodes each request to UTF-8, as httpx does."""

        def write_files(self, files: dict[str, str]) -> None:
            """Encode the files before the write.

            Args:
                files: Path to text.
            """
            json.dumps(files, ensure_ascii=False).encode("utf-8")
            super().write_files(files)

    _run(engine, make_box(EncodingSession(), chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary) == ("completed", "done")
    assert _tool_results(bodies[1])["a"].startswith("The tool failed:")


def test_tool_arguments_that_come_as_an_object_still_reach_the_tool(engine: Engine) -> None:
    """A provider that sends the arguments already parsed does not end the job as an internal error."""
    jobs, job_id = _job(engine, _AGENT)
    reply = {
        "role": "assistant",
        "tool_calls": [{"id": "a", "function": {"name": "finish", "arguments": {"summary": "done"}}}],
    }
    _run(engine, make_box(FakeSession(), lambda _body: reply))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason, job.summary) == ("completed", None, "done")


def test_a_short_box_limits_the_run_so_the_job_ends_with_time_limit(engine: Engine) -> None:
    """When the broker gives a box shorter than the job's limit, the run stops before the box dies."""
    _job(engine, _SCRIPT)
    timeouts: list[float] = []

    def run(*_args: Any, **kwargs: Any) -> CommandResult:
        """Keep the timeout and time out."""
        timeouts.append(kwargs["timeout_seconds"])
        return CommandResult(exit_code=124, timed_out=True)

    session = FakeSession(run)
    box = JobBox(session=session, spent_cents=lambda: 0, close=session.close, max_seconds=30.0)  # type: ignore[arg-type]
    _run(engine, box)
    assert timeouts == [30.0]


def test_an_agent_with_no_tool_call_completes_with_its_answer(engine: Engine) -> None:
    """An answer with no tool call ends the job with that answer."""
    jobs, job_id = _job(engine, _AGENT)
    _run(engine, make_box(FakeSession(), lambda _body: {"role": "assistant", "content": "all done"}))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary) == ("completed", "all done")


def test_an_agent_fails_after_the_step_limit(engine: Engine) -> None:
    """An agent that never finishes fails with step_limit."""
    jobs, job_id = _job(engine, _AGENT)
    call = {
        "role": "assistant",
        "tool_calls": [{"id": "a", "function": {"name": "report_progress", "arguments": '{"text": "x"}'}}],
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(artifact_job, "AGENT_MAX_STEPS", 3)
        _run(engine, make_box(FakeSession(), lambda _body: call))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "step_limit")


def test_a_model_error_fails_the_agent_job(engine: Engine) -> None:
    """A provider error fails the agent job with model_failed."""
    jobs, job_id = _job(engine, _AGENT)

    def chat(_body: dict[str, Any]) -> dict[str, Any]:
        """Fail the step."""
        raise artifact_job.ModelCallError("500")

    _run(engine, make_box(FakeSession(), chat))
    assert jobs.get(_OWNER, job_id).reason == "model_failed"


def _tool_results(body: dict[str, Any]) -> dict[str, str]:
    """Return the tool results of a request by call id, without the step status line on the last one.

    Args:
        body: The chat request body.

    Returns:
        The content of each tool message, keyed by its ``tool_call_id``.
    """
    return {
        item["tool_call_id"]: re.sub(r"\n\nStep \d+ of \d+\. About \d+ seconds left\.$", "", item["content"])
        for item in body["messages"]
        if item["role"] == "tool"
    }


def _chat_with_answer(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]) -> Callable[[dict[str, Any]], Any]:
    """Make the job's model call on a dispatcher that gives one fixed answer.

    Args:
        monkeypatch: Replaces the dispatcher.
        answer: The provider's response body.

    Returns:
        The job's model call.
    """
    result = type("Result", (), {"status": 200, "body": json.dumps(answer).encode()})()
    dispatcher = type("Dispatcher", (), {"dispatch": lambda *_a: result})()
    monkeypatch.setattr(artifact_job, "OpenRouterDispatcher", lambda *_a, **_k: dispatcher)
    route = type("Route", (), {"api_key": "k", "policy": None, "data_policy": None})()
    return artifact_job._job_chat(None, route, "m", None, "job-1")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("finish_reason", "cause"), [("length", "output limit of 4000 tokens"), ("content_filter", "content filter")]
)
def test_a_cut_reply_with_no_tool_call_fails_the_model_call_and_names_the_cause(
    monkeypatch: pytest.MonkeyPatch, finish_reason: str, cause: str
) -> None:
    """A reply cut at the output limit or by the filter is not a finished answer (SKY-1168)."""
    chat = _chat_with_answer(
        monkeypatch,
        {"choices": [{"finish_reason": finish_reason, "message": {"role": "assistant", "content": "half an"}}]},
    )
    with pytest.raises(artifact_job.ModelCallError, match=cause):
        chat({})


def test_a_stopped_reply_and_a_cut_reply_with_a_tool_call_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A normal stop returns the message as before; a cut tool call goes back to the loop (SKY-1168)."""
    message = {"role": "assistant", "content": "all done"}
    assert _chat_with_answer(monkeypatch, {"choices": [{"finish_reason": "stop", "message": message}]})({}) == message
    call = {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "finish", "arguments": '{"su'}}]}
    assert _chat_with_answer(monkeypatch, {"choices": [{"finish_reason": "length", "message": call}]})({}) == call


def test_each_reply_cut_at_the_output_limit_writes_a_log_line_with_its_count(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The log counts the replies that stop at max_tokens, so the limit can be measured (SKY-1168)."""
    call = {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "finish", "arguments": "{}"}}]}
    chat = _chat_with_answer(monkeypatch, {"choices": [{"finish_reason": "length", "message": call}]})
    with caplog.at_level("WARNING", logger=artifact_job.logger.name):
        chat({})
        chat({})
    lines = [record.getMessage() for record in caplog.records]
    assert lines == [
        "Artifact job job-1 model reply stopped at max_tokens=4000 (1 this job)",
        "Artifact job job-1 model reply stopped at max_tokens=4000 (2 this job)",
    ]


def test_each_model_call_carries_the_step_the_step_limit_and_the_time_left(engine: Engine) -> None:
    """The agent sees "Step K of N" and the seconds left on each call; the history does not keep it (SKY-1168)."""
    _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    call = {
        "role": "assistant",
        "tool_calls": [{"id": "a", "function": {"name": "report_progress", "arguments": '{"text": "x"}'}}],
    }

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and ask for one more step."""
        bodies.append(json.loads(json.dumps(body)))
        return call

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(artifact_job, "AGENT_MAX_STEPS", 3)
        _run(engine, make_box(FakeSession(), chat))
    last = [body["messages"][-1] for body in bodies]
    # The first call ends with the prompt: the status is a new user message. Later calls end with a tool
    # result: the status goes at the end of that result, because some providers reject a user message there.
    assert [item["role"] for item in last] == ["user", "tool", "tool"]
    lines = [item["content"].split("\n\n")[-1] for item in last]
    assert [line.split(".")[0] for line in lines] == ["Step 1 of 3", "Step 2 of 3", "Step 3 of 3"]
    assert all(re.fullmatch(r"Step \d of 3\. About \d+ seconds left\.", line) for line in lines)
    assert all(item["content"].startswith("ok\n\nStep ") for item in last[1:])
    earlier = [item for body in bodies for item in body["messages"][:-1]]
    assert not any(re.search(r"Step \d of", str(item.get("content"))) for item in earlier)
    assert [item["role"] for item in bodies[2]["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]


def test_the_tool_descriptions_state_their_limits_from_the_constants() -> None:
    """The model knows the command timeout and how much output comes back (SKY-1168)."""
    run = artifact_job._TOOL_SCHEMAS["run_command"]["description"]
    read = artifact_job._TOOL_SCHEMAS["read_file"]["description"]
    assert f"{artifact_job.AGENT_COMMAND_SECONDS:,.0f} seconds" in run
    assert f"last {artifact_job.TOOL_RESULT_CHARS:,} characters" in run
    assert f"first {artifact_job.TOOL_RESULT_CHARS:,} characters" in read
    assert "600 seconds" in run
    assert "8,000 characters" in read


@pytest.mark.parametrize("arguments", ['{"command": "python x', "[1, 2]", "[]", "0", "false", '""', "", [], 0, False])
def test_bad_tool_arguments_go_back_to_the_agent_and_the_job_goes_on(engine: Engine, arguments: Any) -> None:
    """Arguments that are not a JSON object give the model an error result and run no tool (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    replies = iter(
        [
            {
                "role": "assistant",
                "tool_calls": [{"id": "a", "function": {"name": "run_command", "arguments": arguments}}],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "b", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    session = FakeSession()
    _run(engine, make_box(session, chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary) == ("completed", "done")
    assert session.commands == []
    assert jobs.output(_OWNER, job_id, 0, 10_000)[0] == "> run_command (invalid arguments)\n> finish\n"
    results = _tool_results(bodies[1])
    assert results["a"].startswith("The tool arguments are not a valid JSON object.")
    sent = [call for item in bodies[1]["messages"] for call in item.get("tool_calls") or () if call["id"] == "a"]
    assert [call["function"]["arguments"] for call in sent] == ["{}"]


@pytest.mark.parametrize("arguments", ["null", None])
def test_null_tool_arguments_count_as_no_arguments(engine: Engine, arguments: str | None) -> None:
    """A provider that sends ``null`` or no arguments for a call with no arguments still reaches the tool (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    reply = {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "finish", "arguments": arguments}}]}
    _run(engine, make_box(FakeSession(), lambda _body: reply))
    assert jobs.get(_OWNER, job_id).status == "completed"


def test_a_cut_reply_that_calls_finish_with_empty_arguments_does_not_complete_the_job(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finish call cut to empty arguments goes back to the model as an error, not a completed job (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    call = {"id": "a", "function": {"name": "finish", "arguments": ""}}
    answer = {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "tool_calls": [call]}}]}
    monkeypatch.setattr(artifact_job, "AGENT_MAX_STEPS", 2)
    _run(engine, make_box(FakeSession(), _chat_with_answer(monkeypatch, answer)))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "step_limit")
    assert jobs.output(_OWNER, job_id, 0, 10_000)[0] == "> finish (invalid arguments)\n" * 2


def test_a_cut_reply_ends_the_job_as_model_failed_with_the_cause(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job of a cut reply ends as model_failed, not completed, and its summary names the cause (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    answer = {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "half an"}}]}
    _run(engine, make_box(FakeSession(), _chat_with_answer(monkeypatch, answer)))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "model_failed")
    assert job.summary == "The model reply reached the output limit of 4000 tokens before a tool call."


def test_the_opener_gets_the_running_job_and_its_token(engine: Engine) -> None:
    """The box opens with the claimed job and a scoped token that opens that job only."""
    jobs, job_id = _job(engine, _SCRIPT)
    seen: list[tuple[ArtifactJobRecord, str]] = []
    tokens: list[ArtifactJobRecord | None] = []

    def play(*_args: Any, **_kwargs: Any) -> CommandResult:
        """Check the token while the job runs."""
        tokens.append(jobs.for_token(seen[0][1]))
        return CommandResult(exit_code=0)

    _run(engine, make_box(FakeSession(play)), seen)
    record, token = seen[0]
    assert (record.id, record.status) == (job_id, "running")
    assert token.startswith("skyj_")
    assert tokens[0] is not None
    assert tokens[0].id == job_id
    assert jobs.for_token(token) is None


def test_network_is_off_by_default_and_on_adds_the_package_registries() -> None:
    """A job reaches only the API host, and network on adds the package registries."""
    assert job_hosts("https://api-staging.skynetml.com", False) == ("api-staging.skynetml.com",)
    on = job_hosts("https://api-staging.skynetml.com", True)
    assert set(on) == {"api-staging.skynetml.com", *PACKAGE_REGISTRY_HOSTS}


def test_the_box_calls_the_api_of_its_own_deployment() -> None:
    """Staging and production boxes call their own API; other deployments get no API, never production."""
    assert job_api_url(Settings(app_environment="staging")) == HOSTED_TARGET_URLS["staging"][1]
    assert job_api_url(Settings(app_environment="production")) == HOSTED_TARGET_URLS["production"][1]
    for environment in ("", "dev", "staging-pr-12"):
        settings = Settings(app_environment=environment, hosted_api_url=HOSTED_TARGET_URLS["production"][1])
        assert job_api_url(settings) is None


def test_open_job_box_refuses_without_a_known_api(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment with no known public API refuses the job before any box or budget work starts."""
    jobs, _job_id = _job(engine, _SCRIPT)
    record, token = jobs.claim() or (None, "")
    assert record is not None
    gateways: list[Any] = []
    monkeypatch.setattr(artifact_job, "ModelGateway", gateways.append)
    with pytest.raises(ServiceError, match="known public API"):
        artifact_job.open_job_box(engine, Settings(app_environment="dev"), record, token)
    assert gateways == []


def test_a_job_with_no_known_api_fails_as_unavailable(engine: Engine) -> None:
    """The worker ends a job that this deployment cannot run, so the row does not wait for the sweep."""
    jobs, job_id = _job(engine, _SCRIPT)
    assert run_next_artifact_job(engine, Settings(app_environment="dev"), heartbeat_seconds=0.02) is True
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "unavailable")


class _FakeGateway:
    """A model gateway that records the guest hosts and its close."""

    def __init__(self, runtime: Any) -> None:
        """Keep the runtime.

        Args:
            runtime: The budget runtime.
        """
        self.runtime = runtime
        self.hosts: tuple[str, ...] = ()
        self.closed = False
        self.lifetime_seconds = 99999

    def allow_guest_hosts(self, hosts: tuple[str, ...]) -> None:
        """Keep the guest hosts.

        Args:
            hosts: The hosts.
        """
        self.hosts = tuple(hosts)

    def protect_payload(self, _payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        """Give a fixed broker descriptor.

        Returns:
            The payload with the descriptor.
        """
        return {
            "_budget_gateway_descriptor": {
                "url": "http://127.0.0.1:1",
                "control_token": "c",
                "lifetime_seconds": self.lifetime_seconds,
            }
        }

    def close(self) -> None:
        """Mark the gateway closed."""
        self.closed = True


def test_open_job_box_opens_a_guest_box_with_the_token_and_only_the_api_host(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The box gets the job token in its env, reaches only the API host, and lives the job's limit plus slack."""
    jobs, _job_id = _job(engine, _SCRIPT)
    artifact_id = jobs.list_jobs(_OWNER)[0].artifact_id
    ArtifactStore(engine).set_budget(_OWNER, artifact_id, "budget-1", 500)
    record, token = jobs.claim() or (None, "")
    assert record is not None
    gateways: list[_FakeGateway] = []
    specs: list[Any] = []

    class FakeService:
        """A budget service that the box never reads for its cost."""

        def __init__(self, **_kwargs: Any) -> None:
            """Take the engine."""

    class FakeRemote:
        """A broker client that records the box spec."""

        def __init__(self, url: str, control_token: str) -> None:
            """Take the broker address."""

        def open(self, spec: Any) -> FakeSession:
            """Keep the spec and give a fake box."""
            specs.append(spec)
            return FakeSession()

    def gateway(runtime: Any) -> _FakeGateway:
        """Make and keep a fake gateway."""
        gateways.append(_FakeGateway(runtime))
        return gateways[-1]

    monkeypatch.setattr(artifact_job, "BudgetService", FakeService)
    monkeypatch.setattr(artifact_job, "ModelGateway", gateway)
    monkeypatch.setattr(artifact_job, "bind_protected_sandbox", lambda *_a, **_k: None)
    monkeypatch.setattr(artifact_job, "RemoteSandboxRuntime", FakeRemote)
    settings = Settings(app_environment="staging")
    box = artifact_job.open_job_box(engine, settings, record, token)
    api = HOSTED_TARGET_URLS["staging"][1]
    assert specs[0].env == {"SKYNET_API_URL": api, "SKYNET_JOB_TOKEN": token, "SKYNET_ARTIFACT_ID": artifact_id}
    assert tuple(specs[0].allowed_hosts) == gateways[0].hosts == ("api-staging.skynetml.com",)
    assert specs[0].lifetime_seconds == 60 + artifact_job.BOX_SLACK_SECONDS
    assert box.max_seconds == 60
    assert box.chat is None
    # A stop must not wait the runtime's default ten minutes for budget headroom.
    assert gateways[0].runtime.wait_timeout == artifact_job.BUDGET_WAIT_SECONDS
    # The cost is the job's own usage, not the budget's spend.
    assert box.spent_cents() == 0
    assert isinstance(gateways[0].runtime, artifact_job.JobRuntime)
    box.close()
    assert gateways[0].closed


def test_open_job_box_gives_an_agent_job_its_model_call(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent job gets a chat on the caller's own route and the stored model slug."""
    jobs, _job_id = _job(engine, _AGENT)
    ArtifactStore(engine).set_budget(_OWNER, jobs.list_jobs(_OWNER)[0].artifact_id, "budget-1", 500)
    record, token = jobs.claim() or (None, "")
    assert record is not None
    gateways: list[_FakeGateway] = []
    dispatchers: list[dict[str, Any]] = []

    class FakeService:
        """A budget service for the runtime."""

        def __init__(self, **_kwargs: Any) -> None:
            """Take the engine."""

    class FakeRemote:
        """A broker client that gives a fake box."""

        def __init__(self, _url: str, _control_token: str) -> None:
            """Take the broker address."""

        def open(self, _spec: Any) -> FakeSession:
            """Give a fake box."""
            return FakeSession()

    def gateway(runtime: Any) -> _FakeGateway:
        """Make and keep a fake gateway whose broker gives a box shorter than the job asks."""
        gateways.append(_FakeGateway(runtime))
        gateways[-1].lifetime_seconds = 150
        return gateways[-1]

    def dispatcher(_runtime: Any, **kwargs: Any) -> Any:
        """Record the dispatcher's route."""
        dispatchers.append(kwargs)
        return object()

    monkeypatch.setattr(artifact_job, "BudgetService", FakeService)
    monkeypatch.setattr(artifact_job, "ModelGateway", gateway)
    monkeypatch.setattr(artifact_job, "bind_protected_sandbox", lambda *_a, **_k: None)
    monkeypatch.setattr(artifact_job, "RemoteSandboxRuntime", FakeRemote)
    monkeypatch.setattr(artifact_job, "OpenRouterDispatcher", dispatcher)
    monkeypatch.setattr(artifact_jobs_router, "require_known_model", lambda _model: None)
    monkeypatch.setattr(artifact_jobs_router, "own_openrouter_key", lambda _engine, _username, _model: "own-key")
    box = artifact_job.open_job_box(engine, Settings(app_environment="staging"), record, token)
    assert box.chat is not None
    assert dispatchers[0]["model"] == "m"
    assert dispatchers[0]["api_key"] == "own-key"
    assert dispatchers[0]["policy"].kind == "byok_model"
    assert box.max_seconds == 150 - artifact_job.BOX_SLACK_SECONDS
    box.close()
    assert gateways[0].closed


def test_open_job_box_closes_the_gateway_when_the_model_call_cannot_start(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after the box opens still closes the gateway, so no box or reservation leaks."""
    jobs, _job_id = _job(engine, _AGENT)
    ArtifactStore(engine).set_budget(_OWNER, jobs.list_jobs(_OWNER)[0].artifact_id, "budget-1", 500)
    record, token = jobs.claim() or (None, "")
    assert record is not None
    gateways: list[_FakeGateway] = []

    def gateway(runtime: Any) -> _FakeGateway:
        """Make and keep a fake gateway."""
        gateways.append(_FakeGateway(runtime))
        return gateways[-1]

    def broken(_runtime: Any, **_kwargs: Any) -> Any:
        """Fail like a bad route."""
        raise RuntimeError("no dispatcher")

    snapshot = type("Snapshot", (), {"limit_spent_cents": 0})()
    monkeypatch.setattr(artifact_job, "BudgetService", lambda **_k: type("S", (), {"get": lambda *_a: snapshot})())
    monkeypatch.setattr(artifact_job, "ModelGateway", gateway)
    monkeypatch.setattr(artifact_job, "bind_protected_sandbox", lambda *_a, **_k: None)
    monkeypatch.setattr(
        artifact_job, "RemoteSandboxRuntime", lambda *_a: type("R", (), {"open": lambda *_b: FakeSession()})()
    )
    monkeypatch.setattr(artifact_job, "OpenRouterDispatcher", broken)
    monkeypatch.setattr(artifact_jobs_router, "require_known_model", lambda _model: None)
    monkeypatch.setattr(artifact_jobs_router, "own_openrouter_key", lambda _engine, _username, _model: "own-key")
    with pytest.raises(RuntimeError):
        artifact_job.open_job_box(engine, Settings(app_environment="staging"), record, token)
    assert gateways[0].closed


def test_the_worker_loop_runs_jobs_until_the_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker's job thread runs passes, survives a failed pass, and ends on the stop."""
    stop = threading.Event()
    passes: list[int] = []

    def run_next(_engine: Any, _settings: Any, *, on_claim: Callable[[], None]) -> bool:
        """Fail once, run once, then stop the loop."""
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("db down")
        if len(passes) == 3:
            stop.set()
        return len(passes) == 2

    monkeypatch.setattr(engine_module, "run_next_artifact_job", run_next)
    gate = engine_module._PollGate(0.01)
    fake = type("FakeWorker", (), {"_job_store": type("Store", (), {"engine": object()})(), "_artifact_gate": gate})()
    engine_module.BackgroundWorker._artifact_job_loop(fake, stop)  # type: ignore[arg-type]
    assert len(passes) == 3


def test_a_job_on_an_artifact_with_no_budget_fails_with_budget_needed(engine: Engine) -> None:
    """The real opener refuses an artifact with no budget before it opens a box."""
    jobs, job_id = _job(engine, _SCRIPT)
    assert run_next_artifact_job(engine, Settings(app_environment="staging"), heartbeat_seconds=0.02) is True
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.reason) == ("failed", "budget_needed")


def test_a_box_that_fails_to_close_still_ends_the_job(engine: Engine) -> None:
    """A close error other than pending usage must not leave the job running until the sweep."""
    jobs, job_id = _job(engine, _SCRIPT)

    class FailingClose(FakeSession):
        """A sandbox whose stop call fails."""

        def close(self) -> None:
            """Fail like a lost sandbox API.

            Raises:
                RuntimeError: Always.
            """
            raise RuntimeError("stop failed")

    session = FailingClose()
    _run(engine, make_box(session))
    assert jobs.get(_OWNER, job_id).status == "completed"


def test_report_progress_ignores_a_bool_count(engine: Engine) -> None:
    """A bool is an int in Python; a progress count of true is not a count."""
    jobs, job_id = _job(engine, _AGENT)
    replies = iter(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "a",
                        "function": {"name": "report_progress", "arguments": '{"text": "t", "done": true, "total": 3}'},
                    }
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "b", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )
    _run(engine, make_box(FakeSession(), lambda _body: next(replies)))
    assert jobs.get(_OWNER, job_id).progress == {"text": "t", "done": None, "total": 3}


def test_an_agent_job_writes_one_output_line_for_each_tool_call(engine: Engine) -> None:
    """Each tool call adds one line with the tool name and a short argument summary (SKY-1069)."""
    jobs, job_id = _job(engine, _AGENT)
    replies = iter(
        [
            {
                "role": "assistant",
                "content": "plan",
                "tool_calls": [
                    {
                        "id": "a",
                        "function": {"name": "write_file", "arguments": '{"path": "x.py", "content": "SECRET"}'},
                    },
                    {"id": "b", "function": {"name": "run_command", "arguments": '{"command": "python x.py"}'}},
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "c", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )
    _run(engine, make_box(FakeSession(), lambda _body: next(replies)))
    text, *_ = jobs.output(_OWNER, job_id, 0, 10_000)
    assert text == "plan\n> write_file x.py\n> run_command python x.py\n> finish\n"
    assert "SECRET" not in text


@pytest.mark.parametrize(
    ("args", "line"),
    [
        (
            {"command": "curl -H 'Authorization: Bearer abc123' $U"},
            "> run_command curl -H 'Authorization: [hidden] $U\n",
        ),
        ({"command": "echo skyj_job.secret done"}, "> run_command echo [hidden] done\n"),
        ({"command": "a\n  b"}, "> run_command a b\n"),
    ],
)
def test_a_tool_line_hides_tokens_and_keeps_one_line(args: dict[str, Any], line: str) -> None:
    """A tool line masks job tokens and bearer values and folds new lines (SKY-1069)."""
    assert tool_line("run_command", args) == line


def test_a_long_tool_line_is_cut() -> None:
    """A long argument is cut so the line stays short."""
    line = tool_line("run_command", {"command": "x" * 1000})
    assert len(line) == artifact_job.TOOL_LINE_CHARS + 1
    assert line.endswith("…\n")


def test_report_problem_writes_one_cut_masked_line_and_the_job_goes_on(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """A problem report is one line of data in the owner's job output only; the log has no text (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    problem = "no python3 on PATH\nuse skyj_job.secret " + "x" * 1000
    replies = iter(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "a", "function": {"name": "report_problem", "arguments": json.dumps({"text": problem})}}
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "b", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    with caplog.at_level("WARNING", logger=artifact_job.logger.name):
        _run(engine, make_box(FakeSession(), chat))
    job = jobs.get(_OWNER, job_id)
    assert (job.status, job.summary) == ("completed", "done")
    text, *_ = jobs.output(_OWNER, job_id, 0, 10_000)
    line, finish = text.splitlines()
    assert finish == "> finish"
    reported = line.removeprefix("> report_problem ")
    assert reported.startswith("no python3 on PATH use [hidden] xxx")
    assert len(reported) == artifact_job.PROBLEM_CHARS
    assert "skyj_job" not in text
    results = _tool_results(bodies[1])
    assert results["a"] == "The problem is recorded. Go on with the task."
    logged = [record.getMessage() for record in caplog.records if "problem report" in record.getMessage()]
    assert len(logged) == 1
    assert re.fullmatch(rf"Artifact job {job_id} problem report \(\d+ in this worker\)", logged[0])
    assert "python3" not in logged[0]
    assert all(not record.args or "python3" not in str(record.args) for record in caplog.records)


@pytest.mark.parametrize("arguments", ["{}", '{"text": "  "}'])
def test_an_empty_problem_report_is_an_error_and_is_not_recorded(
    engine: Engine, caplog: pytest.LogCaptureFixture, arguments: str
) -> None:
    """A problem report with no text gets an error result, no output line and no count (SKY-1168)."""
    jobs, job_id = _job(engine, _AGENT)
    bodies: list[dict[str, Any]] = []
    replies = iter(
        [
            {
                "role": "assistant",
                "tool_calls": [{"id": "a", "function": {"name": "report_problem", "arguments": arguments}}],
            },
            {
                "role": "assistant",
                "tool_calls": [{"id": "b", "function": {"name": "finish", "arguments": '{"summary": "done"}'}}],
            },
        ]
    )

    def chat(body: dict[str, Any]) -> dict[str, Any]:
        """Keep the request and play the next reply."""
        bodies.append(json.loads(json.dumps(body)))
        return next(replies)

    with caplog.at_level("WARNING", logger=artifact_job.logger.name):
        _run(engine, make_box(FakeSession(), chat))
    assert jobs.get(_OWNER, job_id).status == "completed"
    assert jobs.output(_OWNER, job_id, 0, 10_000)[0] == "> finish\n"
    results = _tool_results(bodies[1])
    assert results["a"] == "The problem text is empty."
    assert not [record for record in caplog.records if "problem report" in record.getMessage()]


def test_report_problem_states_when_to_use_it_and_its_length_limit() -> None:
    """The description says when to call the tool and how long the text can be (SKY-1168)."""
    description = artifact_job._TOOL_SCHEMAS["report_problem"]["description"]
    assert "missing tool" in description
    assert f"at most {artifact_job.PROBLEM_CHARS} characters" in description
