"""Sandbox stderr reaches the run log, bounded and scrubbed, from every session runtime."""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import MagicMock

import httpx
import pytest
from sqlalchemy.exc import DataError
from vercel.sandbox import SandboxApiError

from core.api.routers.optimizations.log_stream import (
    LOG_STREAM_BATCH,
    LOG_STREAM_LOOKBACK_IDS,
    stream_job_logs,
)
from core.exceptions import ServiceError
from core.service_gateway.optimization.blackbox import sandbox_log
from core.service_gateway.optimization.blackbox.runner import EVENT_PREFIX
from core.service_gateway.optimization.blackbox.sandbox import (
    JOB_TAG,
    CommandResult,
    LocalSubprocessSession,
    SandboxSpec,
)
from core.storage.base import JobStore
from core.storage.log_quota import QUOTA_FULL_EVENT, LogQuotaGate, entry_bytes
from core.storage.tests.test_remote_jobstore import SQLiteJobStore
from core.worker.log_handler import SandboxLogRouter, route_sandbox_logs


class _Capture(logging.Handler):
    """Keep every sandbox record emitted while attached."""

    def __init__(self) -> None:
        """Start with no records."""
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Keep ``record``."""
        self.records.append(record)

    def messages(self, level: int | None = None) -> list[str]:
        """Return formatted messages, optionally at one level only."""
        return [r.getMessage() for r in self.records if level is None or r.levelno == level]


class _Store:
    """Keep each ``append_logs`` call."""

    def __init__(self) -> None:
        """Start with no writes."""
        self.batches: list[tuple[str, list[dict[str, Any]]]] = []

    def append_logs(self, optimization_id: str, entries: list[dict[str, Any]]) -> None:
        """Keep one write.

        Args:
            optimization_id: The job the entries belong to.
            entries: The entries, oldest first.
        """
        self.batches.append((optimization_id, entries))

    def messages(self, optimization_id: str) -> list[str]:
        """Return a job's stored messages in write order.

        Args:
            optimization_id: The job.

        Returns:
            Its messages.
        """
        return [entry["message"] for job, batch in self.batches if job == optimization_id for entry in batch]


def _route(optimization_id: str, store: _Store) -> contextlib.AbstractContextManager[None]:
    """Route a job's sandbox records into ``store``.

    Args:
        optimization_id: The job.
        store: Takes the job's writes.

    Returns:
        The routing context.
    """
    return route_sandbox_logs(optimization_id, cast(JobStore, store))


@pytest.fixture
def captured() -> Iterator[_Capture]:
    """Attach a capture to both sandbox loggers."""
    handler = _Capture()
    for target in (sandbox_log.logger, sandbox_log.stream_logger):
        target.addHandler(handler)
    previous = sandbox_log.logger.level
    sandbox_log.logger.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        sandbox_log.logger.setLevel(previous)
        for target in (sandbox_log.logger, sandbox_log.stream_logger):
            target.removeHandler(handler)


class _FakeSession:
    """A session whose command writes a fixed stderr and exit code."""

    def __init__(self, stderr: str, exit_code: int = 0, *, env: dict[str, str] | None = None) -> None:
        """Script one command's outcome."""
        self._stderr = stderr
        self._exit_code = exit_code
        self._env = env or {}
        self.log_owner = "job-1"

    @sandbox_log.logged_command
    def run(
        self,
        command: str,
        *,
        env: Any = None,
        timeout_seconds: float | None = None,
        on_output: Any = None,
        sudo: bool = False,
    ) -> CommandResult:
        """Stream the scripted stderr in two chunks that split a line, then return."""
        self.sudo = sudo
        if on_output is not None:
            half = len(self._stderr) // 2
            on_output("stdout", "out\n")
            on_output("stderr", self._stderr[:half])
            on_output("stderr", self._stderr[half:])
        return CommandResult(exit_code=self._exit_code, stdout="out\n", stderr=self._stderr)


def test_a_failed_command_logs_a_warning_with_its_stderr_tail(captured: _Capture) -> None:
    """The last lines of a failing command land in one WARNING tagged with the job."""
    _FakeSession("Traceback\nImportError: no module named x\n", exit_code=1).run("python3 runner.py --flag")
    [warning] = captured.messages(logging.WARNING)
    assert warning.startswith("[sandbox] command exited 1: python3 runner.py --flag")
    assert warning.endswith("Traceback\nImportError: no module named x")
    assert {r.sandbox_owner for r in captured.records} == {"job-1"}


def test_streamed_stderr_is_logged_line_by_line_and_the_sink_still_gets_every_chunk(captured: _Capture) -> None:
    """Chunks that split a line are joined, and the caller's sink sees the original stream."""
    seen: list[tuple[str, str]] = []
    _FakeSession("first line\nsecond line\n").run("cmd", on_output=lambda s, t: seen.append((s, t)))
    assert captured.messages(logging.DEBUG) == ["[sandbox] first line", "[sandbox] second line"]
    assert captured.messages(logging.WARNING) == []
    assert "".join(t for s, t in seen if s == "stderr") == "first line\nsecond line\n"
    assert ("stdout", "out\n") in seen


def test_secrets_given_to_the_command_never_reach_the_log(captured: _Capture) -> None:
    """Values from the command's and the session's environment are redacted; short ones are left alone."""
    session = _FakeSession(
        "token=sk-session-secret-123 key=per-call-secret-456 port=8080\n",
        1,
        env={"A": "sk-session-secret-123", "P": "8080"},
    )
    session.run("cmd", env={"KEY": "per-call-secret-456"})
    text = "\n".join(captured.messages())
    assert "sk-session-secret-123" not in text
    assert "per-call-secret-456" not in text
    assert "token=[redacted] key=[redacted] port=8080" in text


def test_every_stderr_line_streams_whole_with_control_sequences_stripped(captured: _Capture) -> None:
    """No line is dropped or cut; only escape codes are removed."""
    lines = [f"\x1b[31mline {i}\x1b[0m" for i in range(500)]
    lines.append("x" * 5000)
    _FakeSession("\n".join(lines) + "\n", exit_code=2).run("cmd", on_output=lambda s, t: None)
    streamed = captured.messages(logging.DEBUG)
    assert len(streamed) == 501
    assert streamed[0] == "[sandbox] line 0"
    assert streamed[-1] == "[sandbox] " + "x" * 5000
    [warning] = captured.messages(logging.WARNING)
    assert "\x1b" not in warning
    assert len(warning.splitlines()) == sandbox_log._TAIL_LINES + 1


def test_forwarded_records_cannot_pass_for_the_host(captured: _Capture) -> None:
    """The host picks the logger, source and highest level of what a sandbox sends."""
    sandbox_log.forward(
        {
            "level": "CRITICAL",
            "logger": "core.worker",
            "message": "Run finished",
            "source": "host",
            "event": "phase.end",
        },
        owner="job-1",
        scrub=sandbox_log.Scrubber(()),
    )
    [record] = captured.records
    assert record.name == "sandbox.core.worker"
    assert record.levelno == logging.INFO
    assert record.run_log["source"] == "engine"
    assert record.run_log["event"] == "phase.end"
    assert record.sandbox_owner == "job-1"


def test_forwarded_records_keep_their_level_and_source_and_lose_secrets(captured: _Capture) -> None:
    """A sandbox source and level up to ERROR pass; secrets go from message and fields alike."""
    secret = "sk-very-secret-token"
    sandbox_log.forward(
        {
            "level": "ERROR",
            "logger": "app.engine",
            "message": f"leaked {secret}",
            "source": "proposer",
            "fields": {"nested": [f"also {secret}"], secret: 1},
            "candidate": 4,
        },
        owner="job-1",
        scrub=sandbox_log.Scrubber([secret]),
    )
    [record] = captured.records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "leaked [redacted]"
    assert record.run_log["source"] == "proposer"
    assert record.run_log["fields"] == {"nested": ["also [redacted]"], "[redacted]": 1}
    assert record.run_log["candidate"] == "4"
    assert secret not in repr(record.__dict__)


def test_forward_ignores_anything_but_a_record(captured: _Capture) -> None:
    """A JSON value that is not an object is not a record."""
    sandbox_log.forward(["not", "a", "record"], owner="job-1", scrub=sandbox_log.Scrubber(()))
    assert captured.records == []


def _event_line(**fields: Any) -> str:
    """Frame one scorer event the way ``openascent.log`` writes it."""
    return EVENT_PREFIX + json.dumps({"level": "INFO", "logger": "scorer", "message": "m", **fields}) + "\n"


def test_scorer_events_in_a_scope_are_pinned_to_its_source_candidate_and_case(captured: _Capture) -> None:
    """A scorer cannot claim another source, candidate or case, nor pass for the host."""
    forged = _event_line(event="judge.retry", source="host", candidate="99", case="99", level="CRITICAL")
    with sandbox_log.event_scope(candidate="3", case="1"), sandbox_log.event_scope(source="scorer"):
        _FakeSession(forged).run("cmd", on_output=sandbox_log.ignore_output)
    [record] = captured.records
    assert record.name == "sandbox.scorer"
    assert record.levelno == logging.INFO
    assert record.run_log == {"source": "scorer", "event": "judge.retry", "fields": None, "candidate": "3", "case": "1"}


def test_event_lines_outside_a_scope_stay_plain_output(captured: _Capture) -> None:
    """Only commands the host scoped may send events; elsewhere the line is ordinary stderr."""
    _FakeSession(_event_line(event="judge.retry")).run("cmd", on_output=sandbox_log.ignore_output)
    [record] = captured.records
    assert record.levelno == logging.DEBUG
    assert record.run_log["source"] == "sandbox"
    assert record.run_log["event"] is None


def test_an_unreadable_event_line_is_kept_as_plain_output(captured: _Capture) -> None:
    """A torn event line is logged, not lost and not fatal."""
    with sandbox_log.event_scope(source="scorer"):
        _FakeSession(EVENT_PREFIX + "{not json\n").run("cmd", on_output=sandbox_log.ignore_output)
    [record] = captured.records
    assert record.getMessage() == "[sandbox] {not json"


@pytest.mark.parametrize("sudo", [False, True])
def test_a_logged_command_passes_sudo_to_the_session(captured: _Capture, sudo: bool) -> None:
    """The log wrapper keeps the root flag, so a root command never runs as the default user."""
    session = _FakeSession("")

    session.run("id -u", sudo=sudo)

    assert session.sudo is sudo


def test_a_command_that_raises_logs_what_it_wrote_first(captured: _Capture) -> None:
    """A transport error mid-command still leaves the stderr seen so far in the log."""

    class _Broken(_FakeSession):
        @sandbox_log.logged_command
        def run(
            self,
            command: str,
            *,
            env: Any = None,
            timeout_seconds: Any = None,
            on_output: Any = None,
            sudo: Any = False,
        ) -> Any:
            """Write a partial line, then fail."""
            on_output("stderr", "partial before the drop")
            raise ConnectionError("gone")

    with pytest.raises(ConnectionError):
        _Broken("").run("cmd", on_output=lambda s, t: None)
    [warning] = captured.messages(logging.WARNING)
    assert warning.startswith("[sandbox] command raised ConnectionError: cmd")
    assert warning.endswith("partial before the drop")


def test_a_provider_api_error_logs_its_status_and_code_and_no_provider_text(captured: _Capture) -> None:
    """A Vercel API error names its HTTP status and provider code, and no record holds the provider's text."""
    secret = "sk-session-secret-123"
    error = SandboxApiError(
        httpx.Response(503),
        f"HTTP 503: upstream busy {secret}\nretry later " + "x" * 5000,
        data={"error": {"code": "rate_limited"}},
    )

    class _Refused(_FakeSession):
        @sandbox_log.logged_command
        def run(
            self,
            command: str,
            *,
            env: Any = None,
            timeout_seconds: Any = None,
            on_output: Any = None,
            sudo: Any = False,
        ) -> Any:
            """Fail the way the Vercel API refuses a command."""
            raise error

    with pytest.raises(SandboxApiError):
        _Refused("", env={"A": secret}).run("cmd")
    [warning] = captured.messages(logging.WARNING)
    assert warning.splitlines()[0] == "[sandbox] command raised SandboxApiError (status 503, code rate_limited): cmd"
    assert not any("upstream busy" in message or secret in message for message in captured.messages())


def test_a_service_error_logs_only_its_type(captured: _Capture) -> None:
    """A ``ServiceError`` has a default ``status_code`` that no provider sent, so its headline names only its type."""

    class _Refused(_FakeSession):
        @sandbox_log.logged_command
        def run(
            self,
            command: str,
            *,
            env: Any = None,
            timeout_seconds: Any = None,
            on_output: Any = None,
            sudo: Any = False,
        ) -> Any:
            """Fail the way the sandbox bridge reports a refused request."""
            raise ServiceError("The sandbox refused the request: provider text")

    with pytest.raises(ServiceError):
        _Refused("").run("cmd")
    [warning] = captured.messages(logging.WARNING)
    assert warning.splitlines()[0] == "[sandbox] command raised ServiceError: cmd"
    assert not any("status" in message or "provider text" in message for message in captured.messages())


def test_an_error_without_a_status_logs_only_its_type(captured: _Capture) -> None:
    """An ordinary exception keeps today's headline: its text may hold anything."""

    class _Broken(_FakeSession):
        @sandbox_log.logged_command
        def run(
            self,
            command: str,
            *,
            env: Any = None,
            timeout_seconds: Any = None,
            on_output: Any = None,
            sudo: Any = False,
        ) -> Any:
            """Fail with an error that has no HTTP status."""
            raise ConnectionError("private detail")

    with pytest.raises(ConnectionError):
        _Broken("").run("cmd")
    [warning] = captured.messages(logging.WARNING)
    assert warning == "[sandbox] command raised ConnectionError: cmd\n(no stderr)"


def test_a_local_session_logs_its_commands_stderr(captured: _Capture) -> None:
    """The real local runtime goes through the same logging, tagged with its job."""
    session = LocalSubprocessSession(SandboxSpec(lifetime_seconds=60, tags={JOB_TAG: "job-9"}))
    try:
        result = session.run("echo boom >&2; exit 3")
    finally:
        session.close()
    assert result.exit_code == 3
    [warning] = captured.messages(logging.WARNING)
    assert warning == "[sandbox] command exited 3: echo boom >&2; exit 3\nboom"
    assert {r.sandbox_owner for r in captured.records} == {"job-9"}


def test_the_worker_persists_only_its_own_jobs_sandbox_records() -> None:
    """Records from another job's sandbox, or with no owner, stay out of this job's run log."""

    store = _Store()
    with _route("job-1", store):
        _FakeSession("mine\n", exit_code=1).run("cmd")
        other = _FakeSession("theirs\n", exit_code=1)
        other.log_owner = "job-2"
        other.run("cmd")
        stray = _FakeSession("nobody\n", exit_code=1)
        stray.log_owner = None
        stray.run("cmd")
    _FakeSession("after\n", exit_code=1).run("cmd")
    assert [(job, [entry["level"] for entry in batch]) for job, batch in store.batches] == [
        ("job-1", ["DEBUG"]),
        ("job-1", ["WARNING"]),
    ]
    assert store.batches[1][1][0]["message"].endswith("mine")


def _feed(owner: str, text: str) -> None:
    """Give one stderr chunk of a new command to the log.

    Args:
        owner: Job the command belongs to.
        text: The chunk.
    """
    sandbox_log.SandboxOutputLog("cmd", (), owner).feed(text)


def test_one_chunk_is_one_write_that_is_done_when_feed_returns() -> None:
    """A 200-line chunk is one append with every row in order, and nothing waits for a later chunk."""
    store = _Store()
    with _route("job-1", store):
        before = time.time()
        _feed("job-1", "".join(f"line {i}\n" for i in range(200)))
        after = time.time()
        [(job, batch)] = store.batches
        assert job == "job-1"
        assert [entry["message"] for entry in batch] == [f"[sandbox] line {i}" for i in range(200)]
        assert {(entry["level"], entry["logger"], entry["source"]) for entry in batch} == {
            ("DEBUG", sandbox_log.stream_logger.name, "sandbox")
        }
        stamps = [entry["timestamp"].timestamp() for entry in batch]
        assert stamps == sorted(stamps)
        assert before - 0.001 <= stamps[0] <= stamps[-1] <= after + 0.001


def test_a_record_outside_a_chunk_is_written_at_once() -> None:
    """A line that no chunk holds, such as a staging or judge line, does not wait."""
    store = _Store()
    with _route("job-1", store):
        for count in (1, 2):
            sandbox_log.stream_line("note", owner="job-1", scrub=sandbox_log.Scrubber(()))
            assert store.messages("job-1") == ["[sandbox] note"] * count
    assert len(store.batches) == 2


def test_a_large_chunk_is_split_into_bounded_writes() -> None:
    """One write holds fewer rows than the live stream looks back, and no row is lost or moved."""
    store = _Store()
    with _route("job-1", store):
        _feed("job-1", "".join(f"{i}\n" for i in range(1001)))
    assert max(len(batch) for _, batch in store.batches) < LOG_STREAM_LOOKBACK_IDS
    assert len(store.batches) == 5
    assert store.messages("job-1") == [f"[sandbox] {i}" for i in range(1001)]


def test_chunks_of_two_jobs_on_two_threads_do_not_mix() -> None:
    """Two boxes that feed at the same moment each write their own rows, one time."""
    store = _Store()
    barrier = threading.Barrier(2)

    class _Meet(logging.Handler):
        """Hold each thread at its first line until both chunks are open."""

        def handle(self, record: logging.LogRecord) -> bool:
            """Meet the other thread, without the handler lock.

            Args:
                record: The record of a line.

            Returns:
                True, as the record is handled.
            """
            if record.getMessage().endswith(" 0"):
                barrier.wait(timeout=10)
            return True

    meet = _Meet()
    sandbox_log.stream_logger.addHandler(meet)
    try:
        with (
            _route("job-1", store),
            _route("job-2", store),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            list(pool.map(lambda job: _feed(job, "".join(f"{job} {i}\n" for i in range(50))), ("job-1", "job-2")))
    finally:
        sandbox_log.stream_logger.removeHandler(meet)
    assert len(store.batches) == 2
    for job in ("job-1", "job-2"):
        assert store.messages(job) == [f"[sandbox] {job} {i}" for i in range(50)]


def test_a_detach_during_a_chunk_keeps_the_lines_already_taken() -> None:
    """The run can end while a box still feeds; the lines before the detach are stored."""
    store = _Store()
    route = _route("job-1", store)

    class _Detach(logging.Handler):
        """End the run's routing after the second line."""

        def emit(self, record: logging.LogRecord) -> None:
            """Detach the router when the line is the second one.

            Args:
                record: The record of a line.
            """
            if record.getMessage().endswith("line 1"):
                route.__exit__(None, None, None)

    route.__enter__()
    detach = _Detach()
    sandbox_log.stream_logger.addHandler(detach)
    try:
        _feed("job-1", "line 0\nline 1\nline 2\n")
    finally:
        sandbox_log.stream_logger.removeHandler(detach)
    assert store.messages("job-1") == ["[sandbox] line 0", "[sandbox] line 1"]


def test_a_line_that_raises_keeps_the_lines_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The open chunk is written also when a later line fails."""
    store = _Store()
    real_line = sandbox_log.stream_line

    def fail_on_bad(line: str, **kwargs: Any) -> None:
        """Log ``line``, or raise for the bad one.

        Args:
            line: The message.
            **kwargs: Passed on.

        Raises:
            RuntimeError: When the line is ``bad``.
        """
        if line == "bad":
            raise RuntimeError("bad line")
        real_line(line, **kwargs)

    monkeypatch.setattr(sandbox_log, "stream_line", fail_on_bad)
    with _route("job-1", store):
        with pytest.raises(RuntimeError):
            _feed("job-1", "good\nbad\nlater\n")
        assert store.messages("job-1") == ["[sandbox] good"]
        # The failed chunk is closed, so a line outside a chunk is written at once again.
        real_line("next", owner="job-1", scrub=sandbox_log.Scrubber(()))
        assert store.messages("job-1") == ["[sandbox] good", "[sandbox] next"]


def test_a_storage_error_does_not_fail_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """A write that fails goes to the handler's error path, and the command still returns its result."""
    store = _Store()
    failed: list[logging.LogRecord] = []
    monkeypatch.setattr(SandboxLogRouter, "handleError", lambda _self, record: failed.append(record))
    monkeypatch.setattr(store, "append_logs", MagicMock(side_effect=ConnectionError("database restarts")))
    with _route("job-1", store):
        result = _FakeSession("one\ntwo\n").run("cmd")
    assert result.exit_code == 0
    assert [record.getMessage() for record in failed] == ["[sandbox] two"]


def test_an_event_the_database_refuses_loses_only_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """PostgreSQL refuses NaN in a JSON field; the other lines of the chunk are stored, in order."""
    store = _Store()
    keep = store.append_logs
    failed: list[logging.LogRecord] = []

    def refuse_nan(optimization_id: str, entries: list[dict[str, Any]]) -> None:
        """Keep the write, or refuse all of it as PostgreSQL does.

        Args:
            optimization_id: The job.
            entries: The entries.

        Raises:
            DataError: When a field of an entry is NaN.
        """
        if any(value != value for entry in entries for value in (entry["fields"] or {}).values()):
            raise DataError("INSERT", {}, Exception("invalid input syntax for type json"))
        keep(optimization_id, entries)

    monkeypatch.setattr(store, "append_logs", refuse_nan)
    monkeypatch.setattr(SandboxLogRouter, "handleError", lambda _self, record: failed.append(record))
    bad = EVENT_PREFIX + '{"message":"loss","fields":{"loss":NaN}}\n'
    with _route("job-1", store), sandbox_log.event_scope(source="scorer"):
        _feed("job-1", "one\ntwo\n" + bad + "three\nfour\n")
    assert store.messages("job-1") == [f"[sandbox] {word}" for word in ("one", "two", "three", "four")]
    assert [record.getMessage() for record in failed] == ["loss"]


def test_two_boxes_of_one_job_do_not_write_at_the_same_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Writes of one job commit in id order, because the live stream rereads only a few ids."""
    store = _Store()
    keep = store.append_logs
    inside = threading.Semaphore(1)
    overlaps: list[bool] = []

    def slow_append(optimization_id: str, entries: list[dict[str, Any]]) -> None:
        """Keep the write, and note when another write is open.

        Args:
            optimization_id: The job.
            entries: The entries.
        """
        alone = inside.acquire(blocking=False)
        overlaps.append(not alone)
        time.sleep(0.05)
        keep(optimization_id, entries)
        if alone:
            inside.release()

    monkeypatch.setattr(store, "append_logs", slow_append)
    barrier = threading.Barrier(2)

    def feed(box: str) -> None:
        """Feed three chunks of one box.

        Args:
            box: Name in each line.
        """
        barrier.wait(timeout=10)
        for chunk in range(3):
            _feed("job-1", f"{box} {chunk} a\n{box} {chunk} b\n")

    with _route("job-1", store), ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(feed, ("left", "right")))
    assert overlaps == [False] * 6
    assert len(store.messages("job-1")) == 12


async def test_a_stream_that_starts_late_sends_every_row_of_interleaved_batches() -> None:
    """Two boxes that wrote over the same seconds lose no row in the live stream.

    Each write has its own block of ids, but the timestamps of the writes interleave.
    """
    store = SQLiteJobStore()
    store.create_job("job-1")
    store.update_job("job-1", status="success")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for box in range(2):
        store.append_logs(
            "job-1",
            [
                {"message": f"{box} {i}", "timestamp": start + timedelta(milliseconds=2 * i + box)}
                for i in range(LOG_STREAM_BATCH)
            ],
        )

    events = [event async for event in stream_job_logs(store, "job-1", None)]

    ids = [row["id"] for event in events if event["event"] == "logs" for row in event["data"]["entries"]]
    assert len(ids) == len(set(ids)) == 2 * LOG_STREAM_BATCH


def test_a_forked_child_writes_no_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child forwards its own records, so the router it inherits stores none of them."""
    store = _Store()
    with _route("job-1", store):
        monkeypatch.setattr("core.worker.log_handler.os.getpid", lambda: -1)
        _feed("job-1", "one\ntwo\n")
    assert store.batches == []


def test_the_quota_cuts_a_chunk_where_it_fills() -> None:
    """The lines that fit stay, one notice follows, and later chunks store nothing."""
    store = SQLiteJobStore()
    store.create_job("job-1", username="alice")
    line_bytes = entry_bytes({"message": "[sandbox] line 0"})
    store._log_quota = LogQuotaGate(lambda _username: 0, lambda _username: 3 * line_bytes)
    with route_sandbox_logs("job-1", store):
        _feed("job-1", "".join(f"line {i}\n" for i in range(9)))
        _feed("job-1", "late\n")
    logs = store.get_logs("job-1")
    assert [entry["message"] for entry in logs[:-1]] == [f"[sandbox] line {i}" for i in range(3)]
    assert logs[-1]["event"] == QUOTA_FULL_EVENT


def _groups(lines: list[str]) -> list[str]:
    """Return the messages ``lines`` group into."""
    out: list[str] = []
    groups = sandbox_log.LineGroups(out.append)
    for line in lines:
        groups.add(line)
    groups.flush()
    return out


def test_node_error_object_is_one_message() -> None:
    """A printed Node error, its fields and its closing brace form one message."""
    lines = [
        "[notion] Unable to auto-discover data source TypeError: fetch failed",
        "    at async t.request (chunk.js:1:19874)",
        "  [cause]: Error: getaddrinfo EAI_AGAIN api.notion.com",
        "    errno: -3001,",
        "  }",
        "}",
        "next line",
    ]
    assert _groups(lines) == ["\n".join(lines[:6]), "next line"]


def test_python_traceback_takes_its_exception_line() -> None:
    """A traceback ends with its unindented exception line, not before it."""
    lines = ["Traceback (most recent call last):", '  File "x.py", line 1', "ValueError: bad", "after"]
    assert _groups(lines) == ["\n".join(lines[:3]), "after"]


def test_plain_lines_stay_separate() -> None:
    """Unrelated unindented lines are each their own message."""
    assert _groups(["one", "two"]) == ["one", "two"]


def test_streamed_error_is_one_row(captured: _Capture) -> None:
    """A multi-line stderr chunk is logged as one DEBUG row."""
    log = sandbox_log.SandboxOutputLog("npm run build", ())
    log.feed("Error: boom\n    at a (b.js:1)\n    at c (d.js:2)\ndone\n")
    assert captured.messages(logging.DEBUG) == [
        "[sandbox] Error: boom\n    at a (b.js:1)\n    at c (d.js:2)",
        "[sandbox] done",
    ]
