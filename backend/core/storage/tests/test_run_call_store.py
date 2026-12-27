"""Tests for the run record store: secret strip, body cut, call order, cursor and candidate totals.

The tests at the end need row locks, which SQLite lacks. They run only when
``APP_TEST_DB_URL`` names a disposable PostgreSQL database, and each one works
in its own schema that it drops after.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from core.billing.usage_tags import usage_scope
from core.config import app_env
from core.constants import PROGRESS_CANDIDATE, PROGRESS_REJECTED
from core.service_gateway.optimization.blackbox.feedback import emit_candidate
from core.storage.base import JobStore
from core.storage.models import (
    AgentConversationModel,
    Base,
    JobModel,
    ProgressEventModel,
    RunCallModel,
    RunCandidateModel,
)
from core.storage.remote import RemoteDBJobStore
from core.storage.run_call_store import (
    BODY_CAP_BYTES,
    FAILURE_REASON_CAP_BYTES,
    PROGRAM_EVENT_KEY,
    SECRET_MASK,
    PostgresRunCallStore,
    cut_body,
    reopen_run_candidates,
    strip_secrets,
)
from core.worker.engine import BackgroundWorker
from core.worker.scoped_relay import CallRecorder
from core.worker.subprocess_runner import _emit_progress_event

SECRET = 'sk-test-"abc\\def'
TEST_DB_URL = app_env("APP_TEST_DB_URL")
needs_postgres = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_TEST_DB_URL to a disposable PostgreSQL database.",
)


@pytest.fixture
def store() -> PostgresRunCallStore:
    """Return a store over a fresh in-memory SQLite schema."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return PostgresRunCallStore(engine)


def _call(**overrides: object) -> dict[str, object]:
    """Build one relay call as the relay sends it.

    Args:
        **overrides: Field overrides.

    Returns:
        The call.
    """
    call: dict[str, object] = {
        "candidate_id": "cand-1",
        "role": "solver",
        "kind": "model",
        "target": "openai/gpt-5",
        "started_at": "2026-11-01T10:00:00+00:00",
        "duration_ms": 120,
        "status": "ok",
        "failure_reason": None,
        "cost_usd": 0.25,
        "request": '{"prompt": "hi"}',
        "response": '{"text": "hello"}',
    }
    call.update(overrides)
    return call


def test_strip_secrets_masks_the_raw_and_the_json_escaped_form() -> None:
    """A secret is masked both as written and as a JSON encoder escapes it."""
    escaped = json.dumps(SECRET)[1:-1]
    text = f"raw={SECRET} echoed={escaped}"

    cleaned = strip_secrets(text, [SECRET, ""])

    assert SECRET not in cleaned
    assert escaped not in cleaned
    assert cleaned == f"raw={SECRET_MASK} echoed={SECRET_MASK}"


def test_strip_secrets_masks_a_longer_secret_whole() -> None:
    """A secret that contains a shorter secret leaves no remainder behind."""
    assert strip_secrets("key=abcdef", ["abc", "abcdef"]) == f"key={SECRET_MASK}"


def test_cut_body_keeps_small_bodies_and_reports_the_full_size_of_large_ones() -> None:
    """Small bodies pass whole; large bodies are cut to the cap and keep their full size."""
    assert cut_body("hello", cap=10) == ("hello", 5, False)

    text, size, truncated = cut_body("é" * 10, cap=5)

    assert truncated is True
    assert size == 20
    assert text == "éé"


def test_record_call_cuts_a_large_body_and_keeps_its_full_size(store: PostgresRunCallStore) -> None:
    """A response past the cap is stored cut, with the full byte count and the cut flag."""
    big = "x" * (BODY_CAP_BYTES + 100)
    store.record_call("job-1", _call(response=big), [])

    [record] = store.list_calls("job-1", "cand-1")

    assert len(record["response"].encode()) == BODY_CAP_BYTES
    assert record["response_bytes"] == BODY_CAP_BYTES + 100
    assert record["response_truncated"] is True
    assert record["request_truncated"] is False


def test_record_call_strips_secrets_from_bodies_target_and_failure(store: PostgresRunCallStore) -> None:
    """A secret sent in the request and echoed back escaped in the response is stored nowhere."""
    escaped = json.dumps(SECRET)[1:-1]
    store.record_call(
        "job-1",
        _call(
            target=f"https://api.example.test/?key={SECRET}",
            request=f'{{"authorization": "Bearer {SECRET}"}}',
            response=f'{{"echo": "{escaped}"}}',
            status="error",
            failure_reason=f"bad key {SECRET}",
        ),
        [SECRET],
    )

    [record] = store.list_calls("job-1", "cand-1")

    for field in ("target", "request", "response", "failure_reason"):
        assert SECRET not in record[field]
        assert escaped not in record[field]
        assert SECRET_MASK in record[field]


def test_record_call_strips_a_secret_that_spans_the_cut(store: PostgresRunCallStore) -> None:
    """A secret across the cap boundary is masked before the cut, so no part of it is kept."""
    secret = "s3cr3t-value-0123456789"
    body = "x" * (BODY_CAP_BYTES - 5) + secret + "tail"
    store.record_call("job-1", _call(request=body), [secret])

    [record] = store.list_calls("job-1", "cand-1")

    assert secret[:5] not in record["request"][-10:]
    assert record["request_bytes"] == len(body) - len(secret) + len(SECRET_MASK)


def test_record_call_cuts_a_long_failure_reason_after_masking(store: PostgresRunCallStore) -> None:
    """A huge failure reason is stored cut to its cap, and a secret across the cut leaves no part of itself."""
    secret = "s3cr3t-value-0123456789"
    reason = "x" * (FAILURE_REASON_CAP_BYTES - 5) + secret + "y" * 20_000_000
    store.record_call("job-1", _call(status="failed", failure_reason=reason), [secret])

    [record] = store.list_calls("job-1", "cand-1")

    assert record["failure_reason"] == "x" * (FAILURE_REASON_CAP_BYTES - 5) + SECRET_MASK[:5]


def test_record_call_rejects_an_unknown_kind(store: PostgresRunCallStore) -> None:
    """Only the known call kinds are stored."""
    with pytest.raises(ValueError):
        store.record_call("job-1", _call(kind="shell"), [])


def test_record_call_stores_an_egress_call(store: PostgresRunCallStore) -> None:
    """A sandbox egress proxy request is a known call kind (SKY-634)."""
    store.record_call("job-1", _call(kind="egress", target="pypi.org"), [])
    assert [c["kind"] for c in store.list_calls("job-1", "cand-1")] == ["egress"]


def test_list_calls_returns_calls_in_write_order_after_the_cursor(store: PostgresRunCallStore) -> None:
    """Calls come back oldest first; ``since`` skips held calls and ``limit`` caps the page."""
    seqs = [store.record_call("job-1", _call(target=f"t{i}"), []) for i in range(5)]
    other = store.record_call("job-1", _call(candidate_id="cand-2"), [])
    store.record_call("job-2", _call(), [])

    assert seqs == [1, 2, 3, 4, 5]
    assert other == 1
    assert [c["target"] for c in store.list_calls("job-1", "cand-1")] == [f"t{i}" for i in range(5)]
    assert [c["seq"] for c in store.list_calls("job-1", "cand-1", since=seqs[1])] == seqs[2:]
    assert [c["seq"] for c in store.list_calls("job-1", "cand-1", since=seqs[0], limit=2)] == seqs[1:3]
    assert store.list_calls("job-1", "cand-1", since=seqs[-1]) == []


def test_a_long_candidate_id_reads_back_by_the_same_cut(store: PostgresRunCallStore) -> None:
    """Writes keep 64 characters of a candidate id, and reads apply the same cut."""
    long_id = "c" * 80
    store.record_call("job-1", _call(candidate_id=long_id), [])

    assert [c["candidate_id"] for c in store.list_calls("job-1", long_id)] == ["c" * 64]
    assert store.get_candidate("job-1", long_id)["call_count"] == 1


def test_list_candidates_pages_with_limit_and_offset(store: PostgresRunCallStore) -> None:
    """Candidates come in start order, one page at a time, each with only its own totals."""
    for index in range(5):
        store.record_call("job-1", _call(candidate_id=f"cand-{index}", cost_usd=float(index)), [])

    first = store.list_candidates("job-1", limit=2)
    rest = store.list_candidates("job-1", limit=10, offset=2)

    assert [c["candidate_id"] for c in first] == ["cand-0", "cand-1"]
    assert [c["candidate_id"] for c in rest] == ["cand-2", "cand-3", "cand-4"]
    assert [c["cost_usd"] for c in first + rest] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert store.list_candidates("job-1", offset=5) == []


def test_list_candidates_reports_role_state_count_and_cost(store: PostgresRunCallStore) -> None:
    """Each candidate shows its role, state, call count and summed cost; a new one starts running."""
    store.record_call("job-1", _call(cost_usd=0.25), [])
    store.record_call("job-1", _call(cost_usd=0.5), [])
    store.record_call("job-1", _call(cost_usd=None), [])
    store.record_call("job-1", _call(candidate_id="cand-2", role="judge", kind="evaluator", cost_usd=None), [])
    assert store.finish_candidate("job-1", "cand-1", "done")

    candidates = {c["candidate_id"]: c for c in store.list_candidates("job-1")}

    assert candidates["cand-1"]["state"] == "done"
    assert candidates["cand-1"]["call_count"] == 3
    assert candidates["cand-1"]["cost_usd"] == pytest.approx(0.75)
    assert candidates["cand-2"] == {
        **candidates["cand-2"],
        "role": "judge",
        "state": "running",
        "call_count": 1,
        "cost_usd": 0.0,
    }
    assert store.get_candidate("job-1", "cand-2")["role"] == "judge"
    assert store.get_candidate("job-1", "missing") is None
    assert store.list_candidates("job-2") == []


def test_a_new_call_keeps_a_done_candidate_done_and_a_failed_one_failed(store: PostgresRunCallStore) -> None:
    """A re-evaluation call is recorded, but a finished candidate keeps its state."""
    store.record_call("job-1", _call(candidate_id="cand-1"), [])
    store.record_call("job-1", _call(candidate_id="cand-2"), [])
    assert store.finish_candidate("job-1", "cand-1", "done")
    assert store.finish_candidate("job-1", "cand-2", "failed")

    store.record_call("job-1", _call(candidate_id="cand-1"), [])
    store.record_call("job-1", _call(candidate_id="cand-2"), [])

    assert store.get_candidate("job-1", "cand-1")["state"] == "done"
    assert store.get_candidate("job-1", "cand-2")["state"] == "failed"
    assert len(store.list_calls("job-1", "cand-1")) == 2


def test_finish_candidate_changes_only_a_recorded_candidate(store: PostgresRunCallStore) -> None:
    """A version with no recorded calls adds no row; a running state is not a finished state."""
    assert not store.finish_candidate("job-1", "cand-9", "done")
    assert store.get_candidate("job-1", "cand-9") is None
    with pytest.raises(ValueError):
        store.finish_candidate("job-1", "cand-9", "running")


def _emit_scored_versions(events: Any) -> None:
    """Report two scored versions from a child process, as the native engine's mailbox does.

    Args:
        events: The queue the worker drains.
    """

    def progress(message: str, metrics: dict[str, Any]) -> None:
        """Send one progress event to the worker.

        Args:
            message: Event name.
            metrics: Event payload.
        """
        _emit_progress_event(events, message, metrics)

    for candidate_id, score in (("1", 0.5), ("2", None), ("3", 0.9)):
        emit_candidate(
            progress,
            candidate_id=candidate_id,
            parent_id=None,
            generation=0,
            score=score,
            per_example=[],
            candidate={"prompt": "p"},
            discovered_at_evals=1,
            iteration=None,
        )


def _job_store(store: PostgresRunCallStore) -> RemoteDBJobStore:
    """Build the worker's job store over the run-call store's engine.

    The full constructor opens its own PostgreSQL engine from a URL, so the
    tests set only the two fields that progress writes read.

    Args:
        store: The run-call store whose engine also holds the job rows.

    Returns:
        A job store that writes progress and candidate states to that engine.
    """
    jobs = object.__new__(RemoteDBJobStore)
    jobs._session_factory = sessionmaker(bind=store._engine)
    jobs._run_calls = store
    return jobs


def _drain_child_versions(store: PostgresRunCallStore) -> None:
    """Score versions in a spawned child process and drain its events in this worker process.

    Args:
        store: The run-call store; job ``job-1`` must exist with execution generation 1.
    """
    store.record_call("job-1", _call(candidate_id="1"), [])
    store.record_call("job-1", _call(candidate_id="2"), [])
    jobs = _job_store(store)
    context = mp.get_context("spawn")
    events = context.Queue()
    child = context.Process(target=_emit_scored_versions, args=(events,))
    child.start()
    child.join(60)
    assert child.exitcode == 0
    worker = BackgroundWorker(job_store=cast(JobStore, jobs), num_workers=1, poll_interval=1.0)

    worker._drain_subprocess_events("job-1", events, generation=1)

    assert store.get_candidate("job-1", "1")["state"] == "done"
    assert store.get_candidate("job-1", "2")["state"] == "failed"
    assert store.get_candidate("job-1", "3") is None


def test_the_worker_marks_versions_a_child_process_scored(store: PostgresRunCallStore) -> None:
    """Candidate events from the engine's process set done or failed in the worker, where the store is."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running", execution_generation=1))
        session.commit()
    _drain_child_versions(store)


def test_candidate_ids_that_differ_from_the_call_tags_change_no_row(store: PostgresRunCallStore) -> None:
    """An engine whose versions do not match the call tags marks no recorded candidate, and adds no row."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    store.record_call("job-1", _call(candidate_id="1"), [])
    store.record_call("job-1", _call(candidate_id="2"), [])
    store.record_call("job-2", _call(candidate_id="a"), [])
    jobs = _job_store(store)

    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "a", "score": 0.5})
    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "b", "score": None})
    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "", "score": 0.5})
    jobs.record_progress("job-1", PROGRESS_REJECTED, {"candidate_id": "1", "score": 0.5})

    assert store.get_candidate("job-1", "1")["state"] == "running"
    assert store.get_candidate("job-1", "2")["state"] == "running"
    assert store.get_candidate("job-1", "a") is None
    assert store.get_candidate("job-1", "b") is None
    assert store.get_candidate("job-2", "a")["state"] == "running"


def test_two_auto_lanes_with_the_same_candidate_id_stay_apart(store: PostgresRunCallStore) -> None:
    """Calls and events carry the Auto lane, so one lane's candidate "3" never marks another lane's."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    recorder = CallRecorder(store, "job-1", "", "")
    for lane in ("explore-gepa", "explore-best_of_n"):
        with usage_scope(candidate="3", lane=lane):
            recorder.record(recorder.start(), kind="model", target="m", status="ok")
    jobs = _job_store(store)

    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "3", "score": 0.5, "lane": "explore-gepa"})

    assert store.get_candidate("job-1", "explore-gepa:3")["state"] == "done"
    assert store.get_candidate("job-1", "explore-best_of_n:3")["state"] == "running"
    assert store.get_candidate("job-1", "3") is None


def test_dspy_seed_zero_does_not_mark_iteration_zero(store: PostgresRunCallStore) -> None:
    """A DSPy program event keys on its accepting iteration, so the seed program "0" leaves iteration 0 alone."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    store.record_call("job-1", _call(candidate_id="0"), [])
    store.record_call("job-1", _call(candidate_id="1"), [])
    jobs = _job_store(store)

    seed = {"candidate_id": "0", "iteration": None, "score": 0.4, PROGRAM_EVENT_KEY: True}
    jobs.record_progress("job-1", PROGRESS_CANDIDATE, seed)
    assert store.get_candidate("job-1", "0")["state"] == "running"

    accepted = {"candidate_id": "1", "iteration": 0, "score": 0.6, PROGRAM_EVENT_KEY: True}
    jobs.record_progress("job-1", PROGRESS_CANDIDATE, accepted)
    assert store.get_candidate("job-1", "0")["state"] == "done"
    assert store.get_candidate("job-1", "1")["state"] == "running"

    rejected = {"iteration": 1, "score": 0.2, PROGRAM_EVENT_KEY: True}
    jobs.record_progress("job-1", PROGRESS_REJECTED, rejected)
    assert store.get_candidate("job-1", "1")["state"] == "done"


def test_a_candidate_id_with_a_colon_reads_back_as_one_key(store: PostgresRunCallStore) -> None:
    """Treat ``<lane>:<candidate>`` as one opaque key, so a ``":"`` inside the candidate id is safe."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    recorder = CallRecorder(store, "job-1", "", "")
    with usage_scope(candidate="a:b", lane="explore-gepa"):
        recorder.record(recorder.start(), kind="model", target="m", status="ok")
    jobs = _job_store(store)

    assert [c["candidate_id"] for c in store.list_calls("job-1", "explore-gepa:a:b")] == ["explore-gepa:a:b"]
    assert store.list_calls("job-1", "a:b") == []

    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "a:b", "score": 0.5, "lane": "explore-gepa"})

    assert store.get_candidate("job-1", "explore-gepa:a:b")["state"] == "done"


def test_an_untagged_candidate_and_a_lane_candidate_with_the_same_id_stay_apart(store: PostgresRunCallStore) -> None:
    """An untagged candidate "3" and a lane's candidate "3" get separate keys, and each event marks only its own."""
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    recorder = CallRecorder(store, "job-1", "", "")
    with usage_scope(candidate="3"):
        recorder.record(recorder.start(), kind="model", target="m", status="ok")
    with usage_scope(candidate="3", lane="explore-gepa"):
        recorder.record(recorder.start(), kind="model", target="m", status="ok")
    jobs = _job_store(store)

    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "3", "score": 0.5})
    assert store.get_candidate("job-1", "3")["state"] == "done"
    assert store.get_candidate("job-1", "explore-gepa:3")["state"] == "running"

    jobs.record_progress("job-1", PROGRESS_CANDIDATE, {"candidate_id": "3", "score": 0.1, "lane": "explore-gepa"})
    assert store.get_candidate("job-1", "explore-gepa:3")["state"] == "done"


@pytest.mark.parametrize("write", ["update_job", "update_job_if_status"])
@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("success", "done"),
        ("stopped", "done"),
        ("failed", "failed"),
        ("cancelled", "failed"),
        ("paused", "running"),
    ],
)
def test_the_end_of_a_run_gives_each_open_candidate_a_final_state(
    store: PostgresRunCallStore, write: str, status: str, state: str
) -> None:
    """A candidate without its own end mark ends with its run; a marked one and another run's do not change.

    Args:
        store: The run-call store.
        write: The job store method that ends the run.
        status: The status that the run ends with.
        state: The state of the open candidate after that.
    """
    jobs = _job_store(store)
    with Session(store._engine) as session:
        session.add_all([JobModel(optimization_id="job-1", status="running"), JobModel(optimization_id="job-2")])
        session.commit()
    for candidate in ("done", "failed", "open"):
        store.record_call("job-1", _call(candidate_id=candidate), [])
    store.record_call("job-2", _call(candidate_id="other"), [])
    store.finish_candidate("job-1", "done", "done")
    store.finish_candidate("job-1", "failed", "failed")

    if write == "update_job":
        jobs.update_job("job-1", status=status)
    else:
        assert not jobs.update_job_if_status("job-1", ("pending",), status=status)
        assert {row["candidate_id"]: row["state"] for row in store.list_candidates("job-1")}["open"] == "running"
        assert jobs.update_job_if_status("job-1", ("running",), status=status)
    # A box can report its last calls after the run ended.
    store.record_call("job-1", _call(candidate_id="late"), [])

    states = {row["candidate_id"]: row["state"] for row in store.list_candidates("job-1")}
    assert states == {"done": "done", "failed": "failed", "open": state, "late": state}
    assert [row["state"] for row in store.list_candidates("job-2")] == ["running"]


def test_a_resume_reopens_a_candidate_whose_first_call_came_after_the_cancel(store: PostgresRunCallStore) -> None:
    """A model call in flight at the cancel is recorded later, and its candidate runs again after a resume."""
    jobs = _job_store(store)
    with Session(store._engine) as session:
        session.add(JobModel(optimization_id="job-1", status="running"))
        session.commit()
    store.record_call("job-1", _call(candidate_id="open"), [])
    jobs.update_job("job-1", status="cancelled", completed_at=datetime.now(UTC).isoformat())
    store.record_call("job-1", _call(candidate_id="late"), [])
    with Session(store._engine) as session:
        reopen_run_candidates(session, "job-1", session.get_one(JobModel, "job-1").completed_at)
        session.commit()
    states = {row["candidate_id"]: row["state"] for row in store.list_candidates("job-1")}
    assert states == {"open": "running", "late": "running"}


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Return an engine on a fresh schema of the test database, with one job row."""
    schema = f"run_calls_test_{uuid.uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"}, pool_size=20)
    try:
        Base.metadata.create_all(
            engine,
            tables=[
                AgentConversationModel.__table__,
                JobModel.__table__,
                ProgressEventModel.__table__,
                RunCallModel.__table__,
                RunCandidateModel.__table__,
            ],
        )
        with Session(engine) as session:
            session.add(JobModel(optimization_id="job-1"))
            session.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@needs_postgres
def test_a_write_waits_while_another_write_of_the_candidate_holds_its_row(postgres: Engine) -> None:
    """A second call of a candidate cannot commit before the first: it waits on the candidate row lock."""
    store = PostgresRunCallStore(postgres)
    store.record_call("job-1", _call(), [])
    with ThreadPoolExecutor(max_workers=1) as pool, Session(postgres) as holder:
        holder.execute(
            text("SELECT 1 FROM run_candidates WHERE optimization_id = 'job-1' AND candidate_id = 'cand-1' FOR UPDATE")
        )
        waiting = pool.submit(store.record_call, "job-1", _call(target="late"), [])

        time.sleep(0.5)
        assert not waiting.done()
        assert [c["seq"] for c in store.list_calls("job-1", "cand-1")] == [1]
        holder.commit()

        assert waiting.result(timeout=10) == 2
    assert [c["target"] for c in store.list_calls("job-1", "cand-1", since=1)] == ["late"]


@needs_postgres
def test_a_poll_during_parallel_writes_never_skips_a_call(postgres: Engine) -> None:
    """A monitor that polls with ``next_since`` while calls commit in parallel sees every call once."""
    store = PostgresRunCallStore(postgres)
    writes = 40
    seen: list[int] = []
    finished = threading.Event()

    def poll() -> None:
        """Poll the candidate the way the live route does, until the writers end and nothing is new."""
        since = 0
        while True:
            done = finished.is_set()
            page = store.list_calls("job-1", "cand-1", since=since, limit=500)
            seen.extend(call["seq"] for call in page)
            since = page[-1]["seq"] if page else since
            if done and not page:
                return

    poller = threading.Thread(target=poll)
    poller.start()
    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(lambda index: store.record_call("job-1", _call(target=f"t{index}"), []), range(writes)))
    finished.set()
    poller.join(timeout=30)

    assert sorted(seqs) == list(range(1, writes + 1))
    assert seen == list(range(1, writes + 1))
    assert store.get_candidate("job-1", "cand-1")["call_count"] == writes


@needs_postgres
def test_the_worker_marks_child_versions_on_postgresql(postgres: Engine) -> None:
    """Run the cross-process drain on PostgreSQL, the production database."""
    with Session(postgres) as session:
        job = session.get(JobModel, "job-1")
        assert job is not None
        job.status = "running"
        job.execution_generation = 1
        session.commit()
    _drain_child_versions(PostgresRunCallStore(postgres))


@needs_postgres
def test_a_call_with_text_that_postgres_refuses_is_recorded(postgres: Engine) -> None:
    """A binary answer leaves its record, and a NUL inside a secret does not save the secret from the mask."""
    store = PostgresRunCallStore(postgres)
    store.record_call(
        "job-1",
        _call(request="key=abc\x00def", response="שלום 😀\x00", failure_reason="bad\x00", target="t\x00"),
        ["abcdef"],
    )

    [record] = store.list_calls("job-1", "cand-1")
    assert record["request"] == f"key={SECRET_MASK}"
    assert record["response"] == "שלום 😀"
    assert (record["failure_reason"], record["target"]) == ("bad", "t")
