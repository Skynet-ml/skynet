"""The rules of chat schedules: claims, slots, limits and the history, with a fake clock.

The claim tests also run against a real PostgreSQL when ``SKYNET_SCHEDULE_TEST_DB_URL``
names an empty database; each run uses its own schema there.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, delete, event, inspect, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...api.routers.agent_history import purge_stale_conversations
from ...config import settings
from ...service_gateway.agents.schedule_tools import schedule_view
from ...storage.models import (
    AgentConversationModel,
    Base,
    ChatScheduleModel,
    ChatShareGrantModel,
    ScheduleRunModel,
    UserModel,
)
from ..chat_schedules import (
    LEASE,
    LOOP_LIFE,
    MAX_LOOPS_PER_CHAT,
    ClaimedRun,
    NewSchedule,
    RunResult,
    ScheduleRefusedError,
    change_timing,
    claim_run,
    create_schedule,
    due_schedules,
    end_own_schedule,
    keep_run,
    list_schedules,
    note_user_turn,
    pause_schedule,
    pause_shared_schedules,
    recent_runs,
    recent_runs_by_schedule,
    release_run,
    resume_schedule,
    run_now,
    schedule_marks,
    set_next_run,
    settle_run,
    start_run,
    stop_schedule,
    wider_mode,
)
from ..continuous_schedule import ScheduleRule
from ..schedule_core import MISSED_LIFE

_USER = "alice@example.com"
_START = datetime(2027, 3, 1, 8, 0, tzinfo=UTC)
_PG = os.environ.get("SKYNET_SCHEDULE_TEST_DB_URL")


def _seed(engine: Engine) -> Engine:
    """Create the tables, the user and the chat.

    Args:
        engine: An empty database.

    Returns:
        The same engine.
    """
    names = (
        "users",
        "agent_conversations",
        "chat_share_grants",
        "chat_schedules",
        "schedule_runs",
        "chat_pull_requests",
    )
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[name] for name in names])
    with Session(engine) as session:
        session.add(UserModel(email=_USER, name=_USER, password_hash="x"))
        session.flush()
        session.add(AgentConversationModel(id="chat", username=_USER, title="Chat"))
        session.commit()
    return engine


@pytest.fixture(params=["sqlite", "postgres"])
def engine(request: pytest.FixtureRequest, tmp_path: Any) -> Iterator[Engine]:
    """Give a database with one chat; two connections see the same data.

    Args:
        request: Names the database.
        tmp_path: Holds the SQLite file.

    Yields:
        The engine.
    """
    if request.param == "sqlite":
        built = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}", connect_args={"timeout": 30})
        yield _seed(built)
        built.dispose()
        return
    if not _PG:
        pytest.skip("SKYNET_SCHEDULE_TEST_DB_URL is not set")
    schema = f"sched_{uuid4().hex[:12]}"
    admin = create_engine(_PG)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    built = create_engine(_PG, connect_args={"options": f"-csearch_path={schema}"})
    try:
        yield _seed(built)
    finally:
        built.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def _migration(name: str) -> ModuleType:
    """Load a migration file.

    Args:
        name: The file's name without its ending.

    Returns:
        The module.
    """
    path = Path(__file__).parents[3] / "alembic" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _add(engine: Engine, now: datetime = _START, **fields: Any) -> str:
    """Store a schedule; every ten minutes when no field says otherwise.

    Args:
        engine: The database.
        now: The current time.
        **fields: ``NewSchedule`` fields.

    Returns:
        Its id.
    """
    base: dict[str, Any] = {
        "title": "Build",
        "prompt": "Check.",
        "kind": "interval",
        "trust_mode": "auto",
        "interval": timedelta(minutes=10),
    }
    with Session(engine) as session:
        row = create_schedule(session, _USER, "chat", NewSchedule(**{**base, **fields}), now)
        session.commit()
        return row.id


def _claim(
    engine: Engine, schedule_id: str, now: datetime, *, busy: bool = False, start: bool = True
) -> ClaimedRun | None:
    """Claim a run, start it and commit each step.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.
        busy: Whether the chat has a turn.
        start: Whether the turn begins; without it the worker holds only the claim.

    Returns:
        The run.
    """
    with Session(engine) as session:
        run = claim_run(session, schedule_id, now, lambda _chat: busy)
        session.commit()
    if run is not None and start:
        assert _start(engine, run, now)
    return run


def _start(engine: Engine, run: ClaimedRun, now: datetime) -> bool:
    """Start a claimed run and commit.

    Args:
        engine: The database.
        run: The claim.
        now: The current time.

    Returns:
        Whether its turn may begin.
    """
    with Session(engine) as session:
        started = start_run(session, run.schedule_id, run.token, now)
        session.commit()
    return started


def _view(engine: Engine, schedule_id: str, now: datetime) -> dict[str, Any]:
    """Read what the card gets.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.

    Returns:
        The schedule's view.
    """
    return schedule_view(_row(engine, schedule_id), now)


def _settle(engine: Engine, run: ClaimedRun, now: datetime, **result: Any) -> bool:
    """Store a result and commit.

    Args:
        engine: The database.
        run: The run.
        now: The current time.
        **result: ``RunResult`` fields; a good run when empty.

    Returns:
        Whether the run still held the schedule.
    """
    fields: dict[str, Any] = {"outcome": "ok", **result}
    with Session(engine) as session:
        held = settle_run(session, run.schedule_id, run.token, RunResult(**fields), now)
        session.commit()
        return held


def _row(engine: Engine, schedule_id: str) -> ChatScheduleModel:
    """Read a schedule.

    Args:
        engine: The database.
        schedule_id: The schedule.

    Returns:
        A detached row.
    """
    with Session(engine, expire_on_commit=False) as session:
        row = session.get(ChatScheduleModel, schedule_id)
        assert row is not None
        session.expunge(row)
        return row


def _history(engine: Engine, schedule_id: str) -> list[tuple[str, str | None]]:
    """Read what started each run and how it ended, the oldest first.

    Args:
        engine: The database.
        schedule_id: The schedule.

    Returns:
        The triggers and outcomes.
    """
    query = select(ScheduleRunModel).where(ScheduleRunModel.schedule_id == schedule_id).order_by(ScheduleRunModel.id)
    with Session(engine) as session:
        return [(run.trigger, run.outcome) for run in session.scalars(query)]


def _next(engine: Engine, schedule_id: str) -> datetime:
    """Read the next run in UTC.

    Args:
        engine: The database.
        schedule_id: The schedule.

    Returns:
        The time.
    """
    moment = _row(engine, schedule_id).next_at
    assert moment is not None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def test_two_workers_claim_one_slot_once(engine: Engine) -> None:
    """Workers that read the same due row at the same time start one run."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    workers = 6
    gate = threading.Barrier(workers)

    def work(_index: int) -> ClaimedRun | None:
        """Claim together with the others.

        Args:
            _index: Unused.

        Returns:
            The run.
        """
        gate.wait()
        return _claim(engine, schedule_id, now)

    with ThreadPoolExecutor(workers) as pool:
        runs = [run for run in pool.map(work, range(workers)) if run is not None]
    assert len(runs) == 1
    assert _row(engine, schedule_id).run_count == 1


def test_a_run_lost_in_a_restart_is_a_failure_and_never_repeats(engine: Engine) -> None:
    """After a crash the slot stays used; the old process can store nothing; the next slot runs."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    with Session(engine) as session:
        assert due_schedules(session, now + timedelta(minutes=1), 5) == []
    later = now + LEASE + timedelta(seconds=1)
    assert _claim(engine, schedule_id, later) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.run_count, row.last_error) == ("active", 1, "interrupted")
    with Session(engine) as session:
        assert keep_run(session, schedule_id, lost.token, later) is False
    assert _settle(engine, lost, later) is False
    assert _row(engine, schedule_id).next_at is not None
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


def test_a_stopped_loop_whose_worker_died_stays_stopped(engine: Engine) -> None:
    """The user's stop stays the reason (SCH-d-3)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    _change(engine, schedule_id, lambda session, row: stop_schedule(session, row, now))
    later = now + LEASE + timedelta(seconds=1)
    with Session(engine) as session:
        assert len(due_schedules(session, later, 5)) == 1
    assert _claim(engine, schedule_id, later) is None
    view = _view(engine, schedule_id, later)
    assert (view["status"], view["reason"], view["last_error"]) == ("ended", "stopped", "interrupted")
    assert _claim(engine, schedule_id, later + timedelta(days=1)) is None


def test_a_claim_that_never_started_costs_nothing(engine: Engine) -> None:
    """The next worker takes the slot at once; it is no failure (SCH-d-4)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now, start=False) is not None
    assert _claim(engine, schedule_id, now) is None
    again = _claim(engine, schedule_id, now + LEASE + timedelta(seconds=1))
    assert again is not None
    row = _row(engine, schedule_id)
    assert (again.run_number, row.run_count, row.last_error) == (1, 1, None)
    assert _history(engine, schedule_id) == [("loop", None)]


@pytest.mark.parametrize("started", [False, True])
def test_a_released_claim_is_free_at_once(engine: Engine, started: bool) -> None:
    """A stop between the claim and the turn gives the slot back, also when the start was already stored (SCH-d-4)."""
    now = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=now)
    run = _claim(engine, schedule_id, now, start=started)
    assert run is not None
    with Session(engine) as session:
        release_run(session, schedule_id, run.token, now)
        session.commit()
    row = _row(engine, schedule_id)
    assert (row.status, row.run_count, row.lease_token, row.started_at) == ("active", 0, None, None)
    assert _claim(engine, schedule_id, now) is not None


@pytest.mark.parametrize("how", ["stop", "pause", "later", "lost"])
def test_a_claim_does_not_start_after_a_change(engine: Engine, how: str) -> None:
    """What the user does between the claim and the start wins, and so does another worker (SCH-d-4)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    run = _claim(engine, schedule_id, now, start=False)
    assert run is not None
    if how == "stop":
        _change(engine, schedule_id, lambda session, row: stop_schedule(session, row, now))
    elif how == "pause":
        _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    elif how == "later":
        _change(engine, schedule_id, lambda _session, row: setattr(row, "next_at", now + timedelta(hours=1)))
    else:
        now += LEASE + timedelta(seconds=1)
        assert _claim(engine, schedule_id, now, start=False) is not None
    assert _start(engine, run, now) is False
    assert _row(engine, schedule_id).run_count == 0


def test_an_unstarted_claim_of_a_paused_schedule_only_goes_away(engine: Engine) -> None:
    """A dead worker's claim starts no run that the user paused since (SCH-d-4)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now, start=False) is not None
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    assert _claim(engine, schedule_id, now + LEASE * 2) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.lease_token, row.last_error) == ("paused", None, None)


def test_a_late_result_of_a_lost_run_still_counts_its_cost(engine: Engine) -> None:
    """A run that ends after another worker took the schedule adds its cost and changes nothing else (SCH-c-1)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    later = now + timedelta(days=1)
    assert _claim(engine, schedule_id, later) is None
    held = _claim(engine, schedule_id, _next(engine, schedule_id))
    assert held is not None
    before = _row(engine, schedule_id)
    assert _settle(engine, lost, later + timedelta(minutes=10), cents=70) is False
    row = _row(engine, schedule_id)
    assert row.total_cents == 70
    assert (row.lease_token, row.last_error) == (before.lease_token, before.last_error)


def test_a_late_reply_of_a_lost_single_run_is_done(engine: Engine) -> None:
    """A single run that finished after its lease was taken cannot be resumed and paid again (SCH-c-2)."""
    now = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=now)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    later = now + LEASE * 2
    assert _claim(engine, schedule_id, later) is None
    assert _row(engine, schedule_id).reason == "failed"
    assert _settle(engine, lost, later, cents=30) is False
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.last_error, row.total_cents) == ("ended", "done", None, 30)
    with Session(engine) as session, pytest.raises(ScheduleRefusedError):
        resume_schedule(session, session.get_one(ChatScheduleModel, schedule_id), later)


@pytest.mark.parametrize(
    ("outcome", "reason", "error"),
    [
        ("ok", "done", None),
        ("failed", "failed", "interrupted"),
        ("interrupted", "failed", "interrupted"),
        ("stopped", "failed", "interrupted"),
        ("usage_limit", "failed", "interrupted"),
        ("balance", "failed", "interrupted"),
        ("busy", "failed", "interrupted"),
    ],
)
def test_only_a_finished_late_single_run_cannot_be_resumed(
    engine: Engine, outcome: str, reason: str, error: str | None
) -> None:
    """A late result always counts its cost, but only a reply that finished takes the resume away (SCH-l-1).

    Args:
        engine: The database.
        outcome: How the lost run ended.
        reason: The stored reason of the end.
        error: The stored error.
    """
    now = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=now)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    later = now + LEASE * 2
    assert _claim(engine, schedule_id, later) is None
    assert _settle(engine, lost, later, outcome=outcome, cents=30, error="late") is False
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.last_error, row.next_at) == ("ended", reason, error, None)
    assert (row.run_count, row.total_cents) == (1, 30)
    assert _history(engine, schedule_id) == [("schedule", outcome)]
    assert _claim(engine, schedule_id, later + timedelta(days=1)) is None
    if outcome == "ok":
        with pytest.raises(ScheduleRefusedError):
            _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, later))
        return
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, later))
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


def test_a_lost_single_run_does_not_start_again(engine: Engine) -> None:
    """A run set for once stays ended after a crash."""
    schedule_id = _add(engine, kind="once", interval=None, first_at=_START + timedelta(minutes=5))
    now = _START + timedelta(minutes=5)
    assert _claim(engine, schedule_id, now) is not None
    assert _claim(engine, schedule_id, now + LEASE * 2) is None
    assert _row(engine, schedule_id).status == "ended"
    with Session(engine) as session:
        assert due_schedules(session, now + timedelta(days=1), 5) == []


def test_missed_slots_make_one_catch_up_run(engine: Engine) -> None:
    """After eight hours of sleep one run starts, and the next one waits for its slot."""
    schedule_id = _add(engine)
    now = _START + timedelta(hours=8, minutes=3)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    assert _settle(engine, run, now)
    assert _claim(engine, schedule_id, now) is None
    assert _next(engine, schedule_id) == _START + timedelta(hours=8, minutes=10)


@pytest.mark.parametrize(
    ("start", "before", "after"),
    [
        (datetime(2027, 3, 27, 9, tzinfo=UTC), 8, 7),
        (datetime(2027, 10, 30, 9, tzinfo=UTC), 7, 8),
    ],
    ids=["spring", "autumn"],
)
def test_a_daily_run_keeps_its_local_hour_over_a_clock_change(
    engine: Engine, start: datetime, before: int, after: int
) -> None:
    """09:00 in Berlin stays 09:00 when the clocks change.

    Args:
        engine: The database.
        start: A time after that day's run, on the day before the change.
        before: The UTC hour before the change.
        after: The UTC hour after it.
    """
    rule = ScheduleRule(frequency="daily", time="09:00", timezone="Europe/Berlin")
    earlier = start - timedelta(days=1, hours=5)
    schedule_id = _add(engine, earlier, kind="calendar", interval=None, rule=rule, timezone="Europe/Berlin")
    assert _next(engine, schedule_id).hour == before
    assert _claim(engine, schedule_id, start) is not None
    assert _next(engine, schedule_id) == (start + timedelta(days=1)).replace(hour=after)


@pytest.mark.parametrize("cents", [0, 40])
@pytest.mark.parametrize("outcome", ["usage_limit", "balance", "busy"])
@pytest.mark.parametrize("kind", ["once", "interval"])
def test_a_limit_after_paid_work_never_pays_twice(engine: Engine, kind: str, outcome: str, cents: int) -> None:
    """A run that met a limit counts and is not repeated; only a turn that never began waits (SCH-l-1).

    Args:
        engine: The database.
        kind: A single run or a loop.
        outcome: Why the run stopped.
        cents: What the run cost before that.
    """
    now = _START + timedelta(minutes=10)
    timing: dict[str, Any] = {"interval": None, "first_at": now} if kind == "once" else {}
    schedule_id = _add(engine, kind=kind, **timing)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    assert _settle(engine, run, now, outcome=outcome, cents=cents, error="limit")
    row = _row(engine, schedule_id)
    assert (row.total_cents, row.lease_token) == (cents, None)
    if outcome == "busy" and not cents:
        assert (row.status, row.reason, row.run_count, row.last_error) == ("active", "busy", 0, None)
        assert _next(engine, schedule_id) == now + timedelta(minutes=1)
        return
    assert (row.run_count, row.last_error) == (1, "limit")
    if kind == "once":
        assert (row.status, row.reason) == ("ended", "failed" if outcome == "busy" else outcome)
        assert row.next_at is None
        assert _claim(engine, schedule_id, now + timedelta(days=1)) is None
        return
    assert (row.status, row.reason) == ("active", None if outcome == "busy" else outcome)
    again = _next(engine, schedule_id)
    assert again >= now + (timedelta(minutes=10) if outcome == "busy" else timedelta(hours=1))
    assert _claim(engine, schedule_id, again - timedelta(seconds=1)) is None
    second = _claim(engine, schedule_id, again)
    assert second is not None
    assert second.run_number == 2


@pytest.mark.parametrize(
    ("kind", "during", "outcome", "cents", "state"),
    [
        ("once", "pause", "usage_limit", 40, ("paused", "user", 1)),
        ("once", "pause_and_resume", "usage_limit", 40, ("ended", "usage_limit", 1)),
        ("once", "nothing", "interrupted", 40, ("ended", "failed", 1)),
        ("interval", "pause", "usage_limit", 40, ("paused", "user", 1)),
        ("interval", "pause", "usage_limit", 0, ("paused", "user", 1)),
        ("interval", "stop", "stopped", 40, ("ended", "stopped", 1)),
        ("interval", "nothing", "stopped", 40, ("ended", "stopped", 1)),
        ("interval", "last_run", "usage_limit", 40, ("ended", "expired", 1)),
    ],
)
def test_no_run_starts_after_a_result_that_ends_or_finds_a_halt(
    engine: Engine, kind: str, during: str, outcome: str, cents: int, state: tuple[str, str, int]
) -> None:
    """A result neither starts a halted schedule again nor leaves an ended one due (SCH-l-1).

    Args:
        engine: The database.
        kind: A single run or a loop.
        during: What the user does while the run goes on; ``last_run`` starts when the loop's 30 days are over.
        outcome: How the run ends.
        cents: What it cost.
        state: The stored status, reason and number of runs.
    """
    now = _START + timedelta(minutes=10)
    fields: dict[str, Any] = {"interval": None, "first_at": now} if kind == "once" else {}
    if during == "last_run":
        now = _START + LOOP_LIFE
    schedule_id = _add(engine, kind=kind, **fields)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    if during in ("pause", "pause_and_resume"):
        _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    if during == "pause_and_resume":
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))
    if during == "stop":
        _change(engine, schedule_id, lambda session, row: stop_schedule(session, row, now))
    assert _settle(engine, run, now, outcome=outcome, cents=cents)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == state
    assert (row.next_at, row.lease_token, row.started_at, row.stop_requested) == (None, None, None, False)
    assert row.total_cents == cents
    assert _claim(engine, schedule_id, now + timedelta(days=1)) is None


def test_two_results_at_once_both_count_their_cost(engine: Engine) -> None:
    """A lost run and the current one store their results together (SCH-l-1)."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks")
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    assert _claim(engine, schedule_id, now + timedelta(days=1)) is None
    now = _next(engine, schedule_id)
    held = _claim(engine, schedule_id, now)
    assert held is not None
    with ThreadPoolExecutor(1) as pool, Session(engine) as session:
        assert settle_run(session, schedule_id, lost.token, RunResult(outcome="failed", cents=40), now) is False
        session.flush()
        second = pool.submit(_settle, engine, held, now, cents=30)
        with pytest.raises(TimeoutError):
            second.result(timeout=0.5)
        session.commit()
        assert second.result(timeout=30) is True
    row = _row(engine, schedule_id)
    assert row.total_cents == 70


def test_only_the_running_self_paced_loop_sets_its_time(engine: Engine) -> None:
    """A fixed interval and an old lease cannot change the next run."""
    fixed = _add(engine)
    paced = _add(engine, kind="self_paced", interval=None)
    now = _START + timedelta(minutes=10)
    fixed_run, paced_run = _claim(engine, fixed, now), _claim(engine, paced, now)
    assert fixed_run is not None
    assert paced_run is not None
    with Session(engine) as session:
        for schedule_id, token in ((fixed, fixed_run.token), (paced, "old"), (fixed, paced_run.token)):
            with pytest.raises(ScheduleRefusedError):
                set_next_run(session, token, schedule_id, timedelta(minutes=2), now)
        assert set_next_run(session, paced_run.token, paced, timedelta(minutes=2), now) == now + timedelta(minutes=2)


def test_a_user_turn_only_narrows_the_permission_mode(engine: Engine) -> None:
    """A schedule follows the chat to a narrower mode and never to a wider one."""
    schedule_id = _add(engine)
    for mode, kept in (("full_access", "auto"), ("supervised", "supervised"), ("auto", "supervised")):
        with Session(engine) as session:
            note_user_turn(session, _USER, "chat", mode)
            session.commit()
        assert _row(engine, schedule_id).trust_mode == kept


def _grant(engine: Engine, role: str) -> None:
    """Give another person access to the chat, past the sharing routes.

    Args:
        engine: The database.
        role: ``viewer`` or ``editor``.
    """
    with Session(engine) as session:
        session.add(
            ChatShareGrantModel(conversation_id="chat", grantee_username="b@example.com", role=role, created_by=_USER)
        )
        session.commit()


@pytest.mark.parametrize("target", ["chat", "new_chat"])
def test_no_run_starts_in_a_chat_with_an_editor(engine: Engine, target: str) -> None:
    """The claim itself looks for an editor, for both targets; a viewer changes nothing."""
    schedule_id = _add(engine, target=target, interval=timedelta(hours=1))
    _grant(engine, "viewer")
    run = _claim(engine, schedule_id, _START + timedelta(hours=1))
    assert run is not None
    assert _settle(engine, run, _START + timedelta(hours=1))
    with Session(engine) as session:
        session.execute(update(ChatShareGrantModel).values(role="editor"))
        session.commit()
    assert _claim(engine, schedule_id, _START + timedelta(hours=2)) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == ("paused", "shared", 1)


def test_a_chat_with_an_editor_takes_no_new_or_resumed_schedule(engine: Engine) -> None:
    """Create and resume refuse while another person may write."""
    schedule_id = _add(engine)
    _grant(engine, "editor")
    with Session(engine) as session:
        pause_shared_schedules(session, "chat", _START)
        session.commit()
    assert _row(engine, schedule_id).reason == "shared"
    with pytest.raises(ScheduleRefusedError) as created:
        _add(engine)
    with Session(engine) as session, pytest.raises(ScheduleRefusedError) as resumed:
        resume_schedule(session, session.get_one(ChatScheduleModel, schedule_id), _START)
    assert (created.value.code, resumed.value.code) == ("shared", "shared")


def test_no_run_starts_for_a_deleted_user(engine: Engine) -> None:
    """A schedule whose account is gone pauses at its next claim."""
    schedule_id = _add(engine)
    with Session(engine) as session:
        if engine.dialect.name == "postgresql":
            session.execute(text("SET LOCAL session_replication_role = replica"))
        session.execute(delete(UserModel))
        session.commit()
    assert _claim(engine, schedule_id, _START + timedelta(minutes=10)) is None
    assert _row(engine, schedule_id).reason == "no_access"


def test_an_unknown_permission_mode_counts_as_the_widest() -> None:
    """The order runs from supervised to full access."""
    modes = ("supervised", "auto_accept_edits", "auto", "full_access")
    assert all(wider_mode(wide, strict) for strict, wide in pairwise(modes))
    assert not any(wider_mode(strict, wide) for strict, wide in pairwise(modes))
    assert wider_mode("other", "full_access")
    assert wider_mode("supervised", "other")
    assert not wider_mode("auto", "auto")


@pytest.mark.parametrize(
    "fields",
    [
        {"interval": timedelta(seconds=30)},
        {"prompt": "  "},
        {"kind": "once", "interval": None, "first_at": _START - timedelta(days=1)},
    ],
)
def test_a_wrong_schedule_is_refused(engine: Engine, fields: dict[str, Any]) -> None:
    """Too short, empty or past values store nothing.

    Args:
        engine: The database.
        fields: The wrong field.
    """
    with pytest.raises(ScheduleRefusedError):
        _add(engine, **fields)


def test_the_migrations_build_the_tables_of_the_models(engine: Engine) -> None:
    """The migrations' columns, null rules and indexes match the models, and their downgrades remove them."""
    if engine.dialect.name != "postgresql":
        pytest.skip("The migrations are written for PostgreSQL")
    first, second = _migration("b7d2e9f4c1a6_add_chat_schedules"), _migration("c4a8e1d6f3b9_add_check_lease_tokens")
    names = ("chat_schedules", "schedule_runs")
    plans = [Base.metadata.tables[name] for name in ("jobs", "continuous_plans", "continuous_cycles")]
    Base.metadata.create_all(engine, tables=plans)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE chat_schedules, schedule_runs"))
        with Operations.context(MigrationContext.configure(connection)):
            first.upgrade()
            released = {column["name"] for column in inspect(connection).get_columns("chat_schedules")}
            second.upgrade()
            seen = inspect(connection)
            for name in names:
                table = Base.metadata.tables[name]
                assert {column["name"]: column["nullable"] for column in seen.get_columns(name)} == {
                    column.name: column.nullable for column in table.columns
                }
                assert {index["name"] for index in seen.get_indexes(name)} == {index.name for index in table.indexes}
            second.downgrade()
            seen = inspect(connection)
            assert not seen.has_table("schedule_runs")
            assert {column["name"] for column in seen.get_columns("chat_schedules")} == released
            first.downgrade()
        assert not inspect(connection).has_table("chat_schedules")


def _change(engine: Engine, schedule_id: str, work: Callable[[Session, ChatScheduleModel], Any]) -> None:
    """Change one row the way a request does, in its own transaction.

    Args:
        engine: The database.
        schedule_id: The schedule.
        work: What to do with the open session and the row.
    """
    with Session(engine) as session:
        row = session.get(ChatScheduleModel, schedule_id)
        assert row is not None
        work(session, row)
        session.commit()


@pytest.mark.parametrize("how", ["pause", "stop", "share"])
def test_a_resumed_single_run_keeps_its_time(engine: Engine, how: str) -> None:
    """A single run set for a later day does not start when the user resumes it."""
    at = _START + timedelta(days=3)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    halt: dict[str, Callable[[Session, ChatScheduleModel], None]] = {
        "pause": lambda session, row: pause_schedule(session, row, _START),
        "stop": lambda session, row: stop_schedule(session, row, _START),
        "share": lambda session, _row: pause_shared_schedules(session, "chat", _START),
    }
    _change(engine, schedule_id, halt[how])
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, _START + timedelta(minutes=5)))
    assert _next(engine, schedule_id) == at


def test_a_resumed_single_run_keeps_its_changed_time(engine: Engine) -> None:
    """The time that the user set last counts, not the first one."""
    at = _START + timedelta(days=3)
    schedule_id = _add(engine, kind="once", interval=None, first_at=_START + timedelta(hours=1))
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, run_at=at))
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, _START))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, _START + timedelta(minutes=5)))
    assert _next(engine, schedule_id) == at


def test_a_single_run_resumed_after_its_time_starts_soon(engine: Engine) -> None:
    """A single run whose time passed while it was paused starts once, a minute later."""
    schedule_id = _add(engine, kind="once", interval=None, first_at=_START + timedelta(hours=1))
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, _START))
    late = _START + timedelta(hours=2)
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, late))
    assert _next(engine, schedule_id) == late + timedelta(minutes=1)


@pytest.mark.parametrize("how", ["pause", "stop", "share", "pause_and_resume"])
def test_a_finished_single_run_never_runs_again(engine: Engine, how: str) -> None:
    """Whatever the user does during a single run, a run that finished is not paid twice."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    during: dict[str, Callable[[Session, ChatScheduleModel], None]] = {
        "pause": lambda session, row: pause_schedule(session, row, at),
        "stop": lambda session, row: stop_schedule(session, row, at),
        "share": lambda session, _row: pause_shared_schedules(session, "chat", at),
        "pause_and_resume": lambda session, row: pause_schedule(session, row, at),
    }
    _change(engine, schedule_id, during[how])
    if how == "pause_and_resume":
        soon = at + timedelta(minutes=1)
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, soon))
    _settle(engine, run, at + timedelta(minutes=2), cents=40)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason) == ("ended", "done")
    with pytest.raises(ScheduleRefusedError):
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, at + timedelta(minutes=5)))


def test_a_goal_reached_while_paused_ends_the_loop(engine: Engine) -> None:
    """The running turn can end its loop also after the user paused it."""
    schedule_id = _add(engine, kind="self_paced", interval=None)
    at = _START + timedelta(minutes=1)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, at))
    _change(engine, schedule_id, lambda session, _row: end_own_schedule(session, run.token, schedule_id, at))
    _settle(engine, run, at + timedelta(minutes=1))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason) == ("ended", "done")


def _race(engine: Engine, count: int, work: Callable[[Session, int], Any]) -> list[str]:
    """Do one piece of work in parallel transactions that start together.

    Args:
        engine: The database.
        count: How many transactions.
        work: Gets the session and its number.

    Returns:
        "ok" or the name of the error, one per transaction.
    """
    barrier = threading.Barrier(count)

    def go(number: int) -> str:
        """Run one transaction.

        Args:
            number: Its number.

        Returns:
            Its outcome.
        """
        with Session(engine) as session:
            session.connection()
            barrier.wait()
            try:
                work(session, number)
                session.commit()
            except Exception as error:
                return type(error).__name__
            return "ok"

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(go, range(count)))


def test_a_new_owner_sees_no_mark_of_the_old_owners_schedule(engine: Engine) -> None:
    """After a chat changes hands, its mark counts only the new owner's schedules."""
    _add(engine)
    with Session(engine) as session:
        assert schedule_marks(session, ["chat"]) == {"chat": "active"}
        session.add(UserModel(email="bob@example.com", name="Bob", password_hash="x"))
        session.flush()
        session.execute(update(AgentConversationModel).values(username="bob@example.com"))
        pause_shared_schedules(session, "chat", _START)
        session.commit()
        assert list_schedules(session, "bob@example.com") == []
        assert schedule_marks(session, ["chat"]) == {}


@pytest.mark.parametrize(
    ("status", "age_days", "kept"),
    [("active", 31, True), ("paused", 31, True), ("ended", 1, True), ("ended", 31, False)],
)
def test_the_purge_keeps_a_chat_with_a_schedule(engine: Engine, status: str, age_days: int, kept: bool) -> None:
    """The cleanup of old chats takes no chat whose schedule waits or ended lately."""
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["jobs"]])
    now = datetime.now(UTC)
    old = now - timedelta(days=31)
    schedule_id = _add(engine, old, kind="once", interval=None, first_at=now + timedelta(days=9), target="new_chat")
    with Session(engine) as session:
        session.execute(update(AgentConversationModel).values(updated_at=old, pinned=False))
        session.execute(update(ChatScheduleModel).values(status=status, updated_at=now - timedelta(days=age_days)))
        session.commit()
    purge_stale_conversations(engine, threshold_days=30)
    with Session(engine) as session:
        assert (session.get(AgentConversationModel, "chat") is not None) is kept
        # Only PostgreSQL enforces the foreign key that removes the row with its chat.
        if kept or engine.dialect.name == "postgresql":
            assert (session.get(ChatScheduleModel, schedule_id) is not None) is kept


@pytest.fixture
def on_the_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as the server inside the Mac app.

    Args:
        monkeypatch: Changes the setting.
    """
    monkeypatch.setattr(settings, "local_mode", True)


def _hourly(**fields: Any) -> dict[str, Any]:
    """Return the fields of a schedule that starts a new chat each hour.

    Args:
        **fields: What differs.

    Returns:
        ``NewSchedule`` fields.
    """
    return {"target": "new_chat", "interval": timedelta(hours=1), **fields}


def _fill_hour(engine: Engine, trigger: str, first: datetime, count: int, schedule_id: str = "other") -> None:
    """Store starts of another schedule, one second apart.

    Args:
        engine: The database.
        trigger: What started them.
        first: The time of the first one.
        count: How many.
        schedule_id: Their schedule.
    """
    with Session(engine) as session:
        for number in range(count):
            at = first + timedelta(seconds=number)
            session.add(ScheduleRunModel(username=_USER, schedule_id=schedule_id, trigger=trigger, created_at=at))
        session.commit()


def _run_now(engine: Engine, schedule_id: str, now: datetime) -> None:
    """Ask for a run by hand.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.
    """
    _change(engine, schedule_id, lambda session, row: run_now(session, row, now))


@pytest.mark.parametrize("kind", ["interval", "calendar", "once"])
def test_the_101st_scheduled_run_of_an_hour_waits_for_the_reset(engine: Engine, kind: str) -> None:
    """The account's hour is full: the run is not lost, it starts when the oldest start is an hour old."""
    now = _START + timedelta(hours=1)
    timing: dict[str, dict[str, Any]] = {
        "interval": _hourly(),
        "calendar": {"interval": None, "rule": ScheduleRule(frequency="hourly", timezone="UTC")},
        "once": {"interval": None, "first_at": now},
    }
    schedule_id = _add(engine, kind=kind, **timing[kind])
    oldest = now - timedelta(minutes=20)
    _fill_hour(engine, "schedule", oldest, 100)
    assert _claim(engine, schedule_id, now) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == ("active", "hour_limit", 0)
    reset = oldest + timedelta(hours=1)
    assert _next(engine, schedule_id) == reset
    assert _claim(engine, schedule_id, reset - timedelta(seconds=1)) is None
    assert _claim(engine, schedule_id, reset) is not None
    assert _row(engine, schedule_id).reason is None


def test_the_100th_scheduled_run_of_an_hour_starts(engine: Engine) -> None:
    """Runs by hand, runs of loops and older runs take no room."""
    now = _START + timedelta(hours=1)
    schedule_id = _add(engine, **_hourly())
    _fill_hour(engine, "schedule", now - timedelta(minutes=20), 99)
    _fill_hour(engine, "schedule", now - timedelta(minutes=62), 100)
    _fill_hour(engine, "manual", now - timedelta(minutes=20), 100)
    _fill_hour(engine, "loop", now - timedelta(minutes=20), 100)
    assert _claim(engine, schedule_id, now) is not None


def test_a_loop_in_its_chat_ignores_the_full_hour(engine: Engine) -> None:
    """The hourly count belongs to schedules; a loop has its own limits."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    _fill_hour(engine, "schedule", now - timedelta(minutes=20), 100)
    assert _claim(engine, schedule_id, now) is not None


@pytest.mark.usefixtures("on_the_mac")
def test_the_mac_app_has_no_hourly_count(engine: Engine) -> None:
    """The user's own machine does the work."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(hours=1)
    _fill_hour(engine, "schedule", now - timedelta(minutes=20), 100)
    assert _claim(engine, schedule_id, now) is not None


def test_two_workers_do_not_share_the_last_run_of_the_hour(engine: Engine) -> None:
    """Two schedules that start together count each other; the later one waits."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks.")
    now = _START + timedelta(hours=1)
    ids = [_add(engine, **_hourly()) for _ in range(4)]
    _fill_hour(engine, "schedule", now - timedelta(minutes=20), 99)
    runs = [_claim(engine, schedule_id, now, start=False) for schedule_id in ids]
    started: list[bool] = []

    def work(session: Session, number: int) -> None:
        """Start one claimed run.

        Args:
            session: The open session.
            number: Which one.
        """
        run = runs[number]
        assert run is not None
        started.append(start_run(session, run.schedule_id, run.token, now))

    assert _race(engine, len(ids), work) == ["ok"] * len(ids)
    assert sorted(started) == [False] * (len(ids) - 1) + [True]
    rows = [_row(engine, schedule_id) for schedule_id in ids]
    assert sorted((row.run_count, row.reason or "", row.lease_token is None) for row in rows) == [
        *[(0, "hour_limit", True)] * (len(ids) - 1),
        (1, "", False),
    ]


def test_failures_never_pause_a_schedule(engine: Engine) -> None:
    """Each failure stays in the history with its error, and the next time runs as normal."""
    schedule_id = _add(engine, **_hourly())
    for number in range(1, 7):
        now = _START + timedelta(hours=number)
        run = _claim(engine, schedule_id, now)
        assert run is not None
        _settle(engine, run, now + timedelta(minutes=1), outcome="failed", error="boom")
        row = _row(engine, schedule_id)
        assert (row.status, row.reason, row.last_error) == ("active", None, "boom")
        assert _next(engine, schedule_id) == now + timedelta(hours=1)
        assert _claim(engine, schedule_id, now + timedelta(minutes=2)) is None
    assert _history(engine, schedule_id) == [("schedule", "failed")] * 6


def test_an_empty_wallet_skips_the_run_and_the_next_time_tries_again(engine: Engine) -> None:
    """A schedule keeps its times and says why nothing ran."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(hours=1)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now, outcome="balance", error="empty")
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.last_error) == ("active", "balance", "empty")
    assert _next(engine, schedule_id) == now + timedelta(hours=1)
    assert _claim(engine, schedule_id, now + timedelta(hours=1)) is not None
    assert _row(engine, schedule_id).reason is None


@pytest.mark.parametrize("kind", ["interval", "self_paced", "calendar", "once"])
def test_a_due_run_waits_for_the_turn_that_goes_on(engine: Engine, kind: str) -> None:
    """However long the chat is busy, one run follows."""
    timing: dict[str, dict[str, Any]] = {
        "interval": {},
        "self_paced": {"interval": None},
        "calendar": {"interval": None, "rule": ScheduleRule(frequency="hourly", timezone="UTC")},
        "once": {"interval": None, "first_at": _START + timedelta(minutes=5)},
    }
    schedule_id = _add(engine, kind=kind, **timing[kind])
    now = _next(engine, schedule_id)
    for _ in range(25):
        assert _claim(engine, schedule_id, now, busy=True) is None
        row = _row(engine, schedule_id)
        assert (row.status, row.reason, row.run_count, row.lease_token) == ("active", "busy", 0, None)
        now += timedelta(minutes=1)
        assert _next(engine, schedule_id) == now
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now)
    assert _claim(engine, schedule_id, now) is None


def test_a_loop_whose_run_took_longer_than_its_time_catches_up_once(engine: Engine) -> None:
    """The missed times of a loop make one run when the chat is idle again."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    late = now + timedelta(minutes=35)
    _settle(engine, run, late)
    second = _claim(engine, schedule_id, late)
    assert second is not None
    _settle(engine, second, late)
    assert _next(engine, schedule_id) == _START + timedelta(minutes=50)


def test_a_schedule_whose_run_took_longer_than_its_time_skips(engine: Engine) -> None:
    """A schedule waits for its next time."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(hours=1)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now + timedelta(hours=2, minutes=30))
    assert _next(engine, schedule_id) == _START + timedelta(hours=4)


@pytest.mark.parametrize(("days", "runs"), [(6, True), (8, False)])
def test_a_catch_up_run_is_for_a_time_of_the_last_seven_days(engine: Engine, days: int, runs: bool) -> None:
    """An older time stays in the history as skipped, and the next time runs.

    Args:
        engine: The database.
        days: How long the server slept after the time.
        runs: Whether the missed time runs.
    """
    rule = ScheduleRule(frequency="monthly", month_day=5, time="09:00", timezone="UTC")
    schedule_id = _add(engine, kind="calendar", interval=None, rule=rule, target="new_chat")
    slot = _next(engine, schedule_id)
    awake = slot + timedelta(days=days)
    assert (_claim(engine, schedule_id, awake) is not None) is runs
    assert _next(engine, schedule_id) == slot.replace(month=4)
    assert _history(engine, schedule_id) == [("schedule", None if runs else "skipped")]


def test_a_daily_schedule_catches_up_after_a_long_sleep(engine: Engine) -> None:
    """The oldest missed time is too old, but the latest one is not; one run stands for all."""
    schedule_id = _add(engine, **_hourly(interval=timedelta(days=1)))
    awake = _START + MISSED_LIFE * 3 + timedelta(hours=1)
    run = _claim(engine, schedule_id, awake)
    assert run is not None
    _settle(engine, run, awake)
    assert _history(engine, schedule_id) == [("schedule", "ok")]
    assert _next(engine, schedule_id) == awake + timedelta(hours=23)


def test_a_single_run_missed_for_too_long_ends(engine: Engine) -> None:
    """Nobody wants last month's reminder."""
    at = _START + timedelta(days=1)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at, target="new_chat")
    assert _claim(engine, schedule_id, at + MISSED_LIFE + timedelta(minutes=1)) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.next_at) == ("ended", "missed", None)


@pytest.mark.parametrize("kind", ["interval", "self_paced"])
def test_a_loop_ends_after_thirty_days_with_one_last_run(engine: Engine, kind: str) -> None:
    """The first run after the 30 days is the last one, and its turn cannot set another time."""
    timing: dict[str, Any] = {} if kind == "interval" else {"interval": None}
    schedule_id = _add(engine, kind=kind, **timing)
    before = _START + LOOP_LIFE - timedelta(seconds=1)
    run = _claim(engine, schedule_id, before)
    assert run is not None
    _settle(engine, run, before)
    assert _row(engine, schedule_id).status == "active"
    last_at = _next(engine, schedule_id)
    last = _claim(engine, schedule_id, last_at)
    assert last is not None
    if kind == "self_paced":
        with Session(engine) as session, pytest.raises(ScheduleRefusedError):
            set_next_run(session, last.token, schedule_id, timedelta(minutes=5), last_at)
    _settle(engine, last, last_at)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.next_at, row.run_count) == ("ended", "expired", None, 2)
    with pytest.raises(ScheduleRefusedError):
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, last_at))


def test_a_schedule_has_no_end(engine: Engine) -> None:
    """A run in a new chat each day still runs a year later."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(days=365)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now)
    assert _next(engine, schedule_id) == now + timedelta(hours=1)
    assert _view(engine, schedule_id, now)["ends_at"] is None


def test_a_chat_has_at_most_fifty_active_loops(engine: Engine) -> None:
    """Only active loops of the chat count: no schedules and no paused loops."""
    for _ in range(3):
        _add(engine, **_hourly())
    ids = [_add(engine) for _ in range(MAX_LOOPS_PER_CHAT)]
    with pytest.raises(ScheduleRefusedError) as refused:
        _add(engine)
    assert refused.value.code == "too_many"
    _add(engine, **_hourly())
    _change(engine, ids[0], lambda session, row: pause_schedule(session, row, _START))
    _add(engine)
    with pytest.raises(ScheduleRefusedError):
        _change(engine, ids[0], lambda session, row: resume_schedule(session, row, _START))


def test_parallel_resumes_in_one_chat_keep_the_loop_limit(engine: Engine) -> None:
    """A resume locks only its own schedule, so two of them must still count each other."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks.")
    paused = []
    for _ in range(4):
        paused.append(_add(engine))
        _change(engine, paused[-1], lambda session, row: pause_schedule(session, row, _START))
    for _ in range(MAX_LOOPS_PER_CHAT - 1):
        _add(engine)

    def resume(session: Session, number: int) -> None:
        """Resume one of the paused loops.

        Args:
            session: The open session.
            number: Which one.
        """
        row = session.get(ChatScheduleModel, paused[number], with_for_update=True)
        assert row is not None
        resume_schedule(session, row, _START)

    outcomes = _race(engine, len(paused), resume)
    assert sorted(outcomes) == ["ScheduleRefusedError"] * (len(paused) - 1) + ["ok"]


def test_a_schedule_runs_at_most_once_an_hour(engine: Engine) -> None:
    """New chats at most each hour, also after an edit; a loop in its chat may run each minute."""
    with pytest.raises(ScheduleRefusedError):
        _add(engine, **_hourly(interval=timedelta(minutes=59)))
    with pytest.raises(ScheduleRefusedError):
        _add(engine, kind="self_paced", interval=None, target="new_chat")
    schedule_id = _add(engine, **_hourly())
    minute = timedelta(minutes=1)
    with pytest.raises(ScheduleRefusedError):
        _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, interval=minute))
    assert _next(engine, schedule_id) == _START + timedelta(hours=1)
    assert _claim(engine, _add(engine, interval=minute), _START + minute) is not None


@pytest.mark.usefixtures("on_the_mac")
def test_the_agent_may_set_a_minute_on_the_mac(engine: Engine) -> None:
    """The hour is a rule of the web and of the forms."""
    schedule_id = _add(engine, **_hourly(interval=timedelta(minutes=1)))
    assert _next(engine, schedule_id) == _START + timedelta(minutes=1)


def test_run_now_starts_one_run_and_leaves_the_times(engine: Engine) -> None:
    """The run counts and stays in the history; a second click while it waits or goes on is refused."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(minutes=5)
    _run_now(engine, schedule_id, now)
    assert _view(engine, schedule_id, now)["run_waits"] is True
    with pytest.raises(ScheduleRefusedError) as waiting:
        _run_now(engine, schedule_id, now)
    with Session(engine) as session:
        assert due_schedules(session, now, 5) == [schedule_id]
    run = _claim(engine, schedule_id, now)
    assert run is not None
    with pytest.raises(ScheduleRefusedError) as running:
        _run_now(engine, schedule_id, now)
    assert (waiting.value.code, running.value.code) == ("running", "running")
    _settle(engine, run, now + timedelta(minutes=1), outcome="failed", error="boom", cents=3)
    row = _row(engine, schedule_id)
    assert (row.status, row.run_count, row.last_error, row.total_cents) == ("active", 1, "boom", 3)
    assert _next(engine, schedule_id) == _START + timedelta(hours=1)
    assert _history(engine, schedule_id) == [("manual", "failed")]
    assert _claim(engine, schedule_id, now + timedelta(minutes=2)) is None


@pytest.mark.parametrize("state", ["paused", "ended", "done"])
def test_run_now_works_on_a_schedule_that_is_off(engine: Engine, state: str) -> None:
    """The run does not switch the schedule on, and a single run that is done can run again by hand."""
    at = _START + timedelta(minutes=5)
    timing = {"kind": "once", "interval": None, "first_at": at} if state == "done" else _hourly()
    schedule_id = _add(engine, **timing)
    if state == "done":
        first = _claim(engine, schedule_id, at)
        assert first is not None
        _settle(engine, first, at)
    elif state == "paused":
        _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, _START))
    else:
        _change(engine, schedule_id, lambda session, row: stop_schedule(session, row, _START))
    before = _row(engine, schedule_id)
    now = _START + timedelta(minutes=30)
    _run_now(engine, schedule_id, now)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.next_at) == (before.status, before.reason, before.next_at)
    assert row.run_count == before.run_count + 1
    assert _claim(engine, schedule_id, now + timedelta(days=1)) is None


def test_run_now_waits_for_the_turn_and_shares_a_run_with_the_slot(engine: Engine) -> None:
    """A click and the slot that comes while the chat is busy make one run."""
    schedule_id = _add(engine)
    clicked = _START + timedelta(minutes=9)
    _run_now(engine, schedule_id, clicked)
    assert _claim(engine, schedule_id, clicked, busy=True) is None
    now = _START + timedelta(minutes=10)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now)
    assert _row(engine, schedule_id).run_count == 1
    assert _next(engine, schedule_id) == _START + timedelta(minutes=20)
    assert _claim(engine, schedule_id, now) is None


def test_a_lost_run_now_does_not_repeat(engine: Engine) -> None:
    """A crash after the start loses the run; the schedule goes on at its own times."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(minutes=5)
    _run_now(engine, schedule_id, now)
    assert _claim(engine, schedule_id, now) is not None
    later = now + LEASE * 2
    assert _claim(engine, schedule_id, later) is None
    assert _claim(engine, schedule_id, later) is None
    assert _history(engine, schedule_id) == [("manual", "failed")]
    assert _next(engine, schedule_id) == _START + timedelta(hours=1)


@pytest.mark.parametrize("how", ["pause", "stop", "share"])
def test_a_waiting_run_now_goes_away_with_a_pause(engine: Engine, how: str) -> None:
    """Nothing starts after the user said no, or after another person got the chat."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=5)
    _run_now(engine, schedule_id, now)
    halt: dict[str, Callable[[Session, ChatScheduleModel], None]] = {
        "pause": lambda session, row: pause_schedule(session, row, now),
        "stop": lambda session, row: stop_schedule(session, row, now),
        "share": lambda session, _row: pause_shared_schedules(session, "chat", now),
    }
    _change(engine, schedule_id, halt[how])
    assert _claim(engine, schedule_id, now) is None
    assert _history(engine, schedule_id) == [("manual", "failed" if how == "share" else "stopped")]


@pytest.mark.parametrize(
    ("of_this", "of_others", "allowed"), [(29, 70, True), (30, 0, False), (0, 100, False), (0, 99, True)]
)
def test_run_now_has_its_own_hourly_limits(engine: Engine, of_this: int, of_others: int, allowed: bool) -> None:
    """30 for each schedule and 100 for the account; a refused click is no run.

    Args:
        engine: The database.
        of_this: Runs by hand of this schedule in the last hour.
        of_others: Runs by hand of other schedules.
        allowed: Whether one more may start.
    """
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=5)
    _fill_hour(engine, "manual", now - timedelta(minutes=30), of_this, schedule_id)
    _fill_hour(engine, "rerun", now - timedelta(minutes=30), of_others)
    if allowed:
        _run_now(engine, schedule_id, now)
    else:
        with pytest.raises(ScheduleRefusedError) as refused:
            _run_now(engine, schedule_id, now)
        assert refused.value.code == "hour_limit"
    assert (_row(engine, schedule_id).run_now_at is not None) is allowed
    if not allowed:
        _run_now(engine, schedule_id, now + timedelta(minutes=31, seconds=100))


def test_a_single_run_gets_a_new_time(engine: Engine) -> None:
    """The user may run a finished single run again at a time they set; it is paid because they asked."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    again = at + timedelta(days=2)
    _settle(engine, run, at)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, at, run_at=again, by_user=True))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, _next(engine, schedule_id)) == ("active", None, again)
    second = _claim(engine, schedule_id, again)
    assert second is not None
    _settle(engine, second, again)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == ("ended", "done", 2)
    with Session(engine) as session:
        shown = recent_runs(session, schedule_id, 10)
        assert [(record.trigger, record.outcome) for record in shown] == [("schedule", "ok")] * 2


def test_one_read_gives_the_last_runs_of_each_schedule(engine: Engine) -> None:
    """The batch read shows what the single read shows, also for equal times, new times and no runs."""
    # Schedule a: 8 runs in 4 pairs of equal times. Schedule b: the newest row is a new time, not a run.
    a, b, empty, other = (_add(engine) for _ in range(4))
    runs = [(a, "loop", minute // 2) for minute in range(8)]
    runs += [(b, "manual", 1), (b, "schedule", 2), (b, "rerun", 3), (other, "loop", 4)]
    with Session(engine) as session:
        for schedule_id, trigger, minute in runs:
            at = _START + timedelta(minutes=minute)
            session.add(ScheduleRunModel(username=_USER, schedule_id=schedule_id, trigger=trigger, created_at=at))
        session.commit()
        single = {name: [run.id for run in recent_runs(session, name, 5)] for name in (a, b, empty)}
        statements: list[str] = []
        event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        batch = recent_runs_by_schedule(session, [a, b, empty], 5)
        assert len(statements) == 1
        assert recent_runs_by_schedule(session, [], 5) == {}
        assert len(statements) == 1
    assert {name: [run.id for run in found] for name, found in batch.items()} == single
    assert [len(found) for found in batch.values()] == [5, 2, 0]


def test_a_shared_chat_restarts_no_single_run(engine: Engine) -> None:
    """A new time starts an ended single run again, so it needs a chat in which nobody else may write."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _settle(engine, run, at)
    _grant(engine, "editor")
    again = at + timedelta(days=2)
    with pytest.raises(ScheduleRefusedError) as refused:
        _change(engine, schedule_id, lambda session, row: change_timing(session, row, at, run_at=again, by_user=True))
    assert refused.value.code == "shared"
    assert _row(engine, schedule_id).status == "ended"


def test_a_new_time_stays_when_the_turn_never_began(engine: Engine) -> None:
    """A busy chat gives the claim back, but the time that the user set meanwhile is the one that counts."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    later, again = at + timedelta(seconds=5), at + timedelta(days=2)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, later, run_at=again, by_user=True))
    assert _settle(engine, run, later, outcome="busy")
    assert (_row(engine, schedule_id).status, _next(engine, schedule_id)) == ("active", again)


def test_a_stopping_run_takes_no_new_time(engine: Engine) -> None:
    """Stop ends the schedule, so a time set before the run is over would be lost."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    assert _claim(engine, schedule_id, at) is not None
    _change(engine, schedule_id, lambda session, row: stop_schedule(session, row, at))
    again = at + timedelta(days=2)
    with pytest.raises(ScheduleRefusedError) as refused:
        _change(engine, schedule_id, lambda session, row: change_timing(session, row, at, run_at=again, by_user=True))
    assert refused.value.code == "running"


def test_the_agent_switches_a_schedule_but_never_restarts_one(engine: Engine) -> None:
    """Without the user, a schedule keeps its hour and stays over once it ended."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at), first_at=at)
    single = _START + timedelta(hours=3)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, run_at=single))
    row = _row(engine, schedule_id)
    assert (row.kind, row.status, _next(engine, schedule_id)) == ("once", "active", single)
    daily = _daily(_START + timedelta(hours=4))
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, rule=daily))
    row = _row(engine, schedule_id)
    assert (row.kind, row.status) == ("calendar", "active")
    assert _next(engine, schedule_id) == _START + timedelta(hours=4)

    _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, run_at=single))
    run = _claim(engine, schedule_id, single)
    assert run is not None
    _settle(engine, run, single)
    timings: list[dict[str, Any]] = [{"rule": daily}, {"run_at": single + timedelta(days=1)}]
    for timing in timings:
        with pytest.raises(ScheduleRefusedError) as refused:
            _change(engine, schedule_id, lambda session, row, new=timing: change_timing(session, row, single, **new))
        assert refused.value.code == "finished"
    assert _by_hand(engine, schedule_id) == 0


def test_a_slot_that_serves_a_click_counts_from_its_start(engine: Engine) -> None:
    """The run that took a waiting click over is one scheduled run, at the time it started."""
    slot = _START + timedelta(minutes=50)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(slot), first_at=slot)
    _run_now(engine, schedule_id, _START)
    run = _claim(engine, schedule_id, slot)
    assert run is not None
    _settle(engine, run, slot)
    soon = _daily(slot + timedelta(minutes=10))
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, slot, rule=soon, by_user=True))
    assert _next(engine, schedule_id) == slot + timedelta(days=1, minutes=10)
    _run_now(engine, schedule_id, slot + timedelta(minutes=1))
    clicked = _claim(engine, schedule_id, slot + timedelta(minutes=1))
    assert clicked is not None
    _settle(engine, clicked, slot + timedelta(minutes=1))
    assert _history(engine, schedule_id) == [("schedule", "ok"), ("manual", "ok")]


def test_a_new_time_counts_as_a_run_by_hand(engine: Engine) -> None:
    """The way around Run now has the same limit."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _settle(engine, run, at)
    _fill_hour(engine, "manual", _START - timedelta(minutes=30), 30, schedule_id)
    new = at + timedelta(minutes=5)
    with pytest.raises(ScheduleRefusedError) as refused:
        _change(engine, schedule_id, lambda session, row: change_timing(session, row, at, run_at=new, by_user=True))
    assert refused.value.code == "hour_limit"


@pytest.mark.parametrize(
    ("kind", "target", "way"),
    [
        ("once", "chat", "The user can set a new time on its card."),
        ("calendar", "chat", "Create a new one."),
        ("interval", "chat", "Create a new one."),
        ("interval", "new_chat", "Create a new one."),
        ("self_paced", "chat", "Create a new one."),
    ],
)
def test_a_done_schedule_does_not_resume(engine: Engine, kind: str, target: str, way: str) -> None:
    """A normal end is final for every kind; only a single run takes a new time."""
    rule = _daily(_START + timedelta(hours=2)) if kind == "calendar" else None
    interval = timedelta(hours=2) if kind == "interval" else None
    first = _START + timedelta(minutes=30) if kind == "self_paced" else _START + timedelta(hours=2)
    schedule_id = _add(engine, kind=kind, target=target, interval=interval, rule=rule, first_at=first)

    def end(_session: Session, row: ChatScheduleModel) -> None:
        """End the schedule as its own chat does."""
        row.status, row.reason, row.next_at = "ended", "done", None

    _change(engine, schedule_id, end)
    with pytest.raises(ScheduleRefusedError) as refused:
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, _START))
    assert (refused.value.code, str(refused.value)) == ("finished", f"The schedule is done. {way}")
    assert _row(engine, schedule_id).status == "ended"

    new = _START + timedelta(hours=3)
    if kind == "once":
        _change(engine, schedule_id, lambda session, row: change_timing(session, row, _START, run_at=new, by_user=True))
        assert _next(engine, schedule_id) == new
    else:
        with pytest.raises(ScheduleRefusedError):
            _change(
                engine, schedule_id, lambda session, row: change_timing(session, row, _START, run_at=new, by_user=True)
            )


def _by_hand(engine: Engine, schedule_id: str) -> int:
    """Count the starts by hand of a schedule.

    Args:
        engine: The database.
        schedule_id: The schedule.

    Returns:
        How many count for the hourly limit.
    """
    with Session(engine) as session:
        records = session.scalars(select(ScheduleRunModel).where(ScheduleRunModel.schedule_id == schedule_id))
        return sum(record.trigger in ("manual", "rerun") for record in records)


@pytest.mark.parametrize("end", ["failed", "balance", "stopped", "lost", "paused"])
def test_a_resume_after_a_single_run_counts_as_a_run_by_hand(engine: Engine, end: str) -> None:
    """A run that did not finish never starts again by itself, and each start again counts once."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    if end == "lost":
        at += LEASE + timedelta(minutes=1)
        assert _claim(engine, schedule_id, at) is None
    else:
        if end == "paused":
            _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, at))
        _settle(engine, run, at, outcome="failed" if end == "paused" else end)
    with Session(engine) as session:
        assert due_schedules(session, at + timedelta(days=1), 10) == []
    assert _by_hand(engine, schedule_id) == 0

    def resume(now: datetime) -> None:
        """Resume the run.

        Args:
            now: The current time.
        """
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))

    now = at + timedelta(minutes=2)
    resume(now)
    assert _next(engine, schedule_id) == now + timedelta(minutes=1)
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    resume(now)
    assert _by_hand(engine, schedule_id) == 1

    now += timedelta(minutes=1)
    second = _claim(engine, schedule_id, now)
    assert second is not None
    _settle(engine, second, now, outcome="failed")
    _fill_hour(engine, "manual", now, 29, schedule_id)
    with pytest.raises(ScheduleRefusedError) as refused:
        resume(now + timedelta(minutes=1))
    assert refused.value.code == "hour_limit"
    assert (_row(engine, schedule_id).status, _by_hand(engine, schedule_id)) == ("ended", 30)


@pytest.mark.parametrize("how", ["pause", "stop", "missed"])
def test_a_resume_of_a_single_run_that_never_started_is_free(engine: Engine, how: str) -> None:
    """The user did not get that run yet, so a full hour of runs by hand does not refuse it."""
    at = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    now = at + timedelta(minutes=1)
    if how == "missed":
        now = at + MISSED_LIFE + timedelta(days=1)
        assert _claim(engine, schedule_id, now) is None
        assert _row(engine, schedule_id).reason == "missed"
    else:
        halt = pause_schedule if how == "pause" else stop_schedule
        _change(engine, schedule_id, lambda session, row: halt(session, row, _START))
    _fill_hour(engine, "manual", now, 30, schedule_id)
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))
    assert _next(engine, schedule_id) == now + timedelta(minutes=1)
    assert _by_hand(engine, schedule_id) == 30


def test_the_history_forgets_after_thirty_days(engine: Engine) -> None:
    """A start removes the account's old records, so the table does not grow for ever."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    _fill_hour(engine, "loop", now - timedelta(days=30, minutes=1), 3)
    _fill_hour(engine, "loop", now - timedelta(days=29), 2)
    assert _claim(engine, schedule_id, now) is not None
    assert len(_history(engine, "other")) == 2


def _daily(at: datetime) -> ScheduleRule:
    """Return a daily rule.

    Args:
        at: Its time of the day, in UTC.

    Returns:
        The rule.
    """
    return ScheduleRule(frequency="daily", time=at.strftime("%H:%M"), timezone="UTC")


def test_a_calendar_schedule_changed_to_a_loop_counts_as_one(engine: Engine) -> None:
    """The limit of loops in a chat holds for a change as for a new loop; a loop may still change itself."""
    calendar_id = _add(engine, kind="calendar", interval=None, rule=_daily(_START + timedelta(hours=1)))
    loops = [_add(engine) for _ in range(MAX_LOOPS_PER_CHAT)]
    minute = timedelta(minutes=1)
    with pytest.raises(ScheduleRefusedError):
        _change(engine, calendar_id, lambda session, row: change_timing(session, row, _START, interval=minute))
    assert _row(engine, calendar_id).kind == "calendar"
    # A paused one does not count until it goes on.
    _change(engine, calendar_id, lambda session, row: pause_schedule(session, row, _START))
    _change(engine, calendar_id, lambda session, row: change_timing(session, row, _START, interval=minute))
    with pytest.raises(ScheduleRefusedError):
        _change(engine, calendar_id, lambda session, row: resume_schedule(session, row, _START))
    _change(engine, loops[0], lambda session, row: change_timing(session, row, _START, interval=minute))
    _change(engine, loops[0], lambda session, row: pause_schedule(session, row, _START))
    _change(engine, calendar_id, lambda session, row: resume_schedule(session, row, _START))
    assert _next(engine, calendar_id) == _START + minute


def test_an_old_calendar_schedule_changed_to_a_loop_lives_30_days_more(engine: Engine) -> None:
    """The life of the loop starts at the change; a later change of the loop does not make it longer."""
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(_START + timedelta(hours=1)))
    changed = _START + timedelta(days=31)
    minute = timedelta(minutes=1)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, changed, interval=minute))
    run = _claim(engine, schedule_id, changed + minute)
    assert run is not None
    _settle(engine, run, changed + minute)
    assert _row(engine, schedule_id).status == "active"

    late = changed + LOOP_LIFE - minute
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, late, interval=2 * minute))
    run = _claim(engine, schedule_id, late + 2 * minute)
    assert run is not None
    _settle(engine, run, late + 2 * minute)
    assert _row(engine, schedule_id).status != "active"


def test_run_now_at_the_due_time_does_not_break_the_hourly_limit(engine: Engine) -> None:
    """The click runs and counts as a run by hand; the due time waits until the hour has room."""
    due = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="once", interval=None, first_at=due)
    oldest = due - timedelta(minutes=20)
    _fill_hour(engine, "schedule", oldest, 100)
    _run_now(engine, schedule_id, due - timedelta(seconds=5))
    run = _claim(engine, schedule_id, due)
    assert run is not None
    assert [trigger for trigger, _ in _history(engine, schedule_id)] == ["manual"]
    _settle(engine, run, due + timedelta(minutes=1))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason) == ("active", "hour_limit")
    assert _next(engine, schedule_id) == oldest + timedelta(hours=1)


def test_edits_after_each_run_never_give_two_in_an_hour(engine: Engine) -> None:
    """A new time inside the hour after the last run is passed over, also after pause and resume."""
    ran = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(ran))
    run = _claim(engine, schedule_id, ran)
    assert run is not None
    _settle(engine, run, ran)
    now, soon = ran + timedelta(minutes=1), ran + timedelta(minutes=5)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, now, rule=_daily(soon)))
    assert _next(engine, schedule_id) == soon + timedelta(days=1)
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))
    assert _next(engine, schedule_id) == soon + timedelta(days=1)
    minute = timedelta(minutes=1)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, now, interval=minute))
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, now, rule=_daily(soon)))
    assert _next(engine, schedule_id) == soon + timedelta(days=1), "a loop in between does not help"


@pytest.mark.usefixtures("on_the_mac")
def test_an_edit_on_the_mac_may_run_soon_again(engine: Engine) -> None:
    """The hour between runs is a rule of the web."""
    ran = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(ran))
    run = _claim(engine, schedule_id, ran)
    assert run is not None
    _settle(engine, run, ran)
    soon = ran + timedelta(minutes=5)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, ran, rule=_daily(soon)))
    assert _next(engine, schedule_id) == soon


def test_the_runs_of_a_loop_do_not_hold_back_its_new_times(engine: Engine) -> None:
    """A loop may run every minute, so the hour between runs starts with the first run at a set time."""
    schedule_id = _add(engine)
    ran = _next(engine, schedule_id)
    run = _claim(engine, schedule_id, ran)
    assert run is not None
    _settle(engine, run, ran)
    soon = ran + timedelta(minutes=5)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, ran, rule=_daily(soon)))
    assert _next(engine, schedule_id) == soon


@pytest.mark.parametrize("delay", [timedelta(seconds=55), timedelta(minutes=30)])
def test_a_saved_edit_keeps_the_next_hourly_run(engine: Engine, delay: timedelta) -> None:
    """The run started late; saving the same hourly rule does not drop the next one."""
    hourly = ScheduleRule(frequency="hourly", timezone="UTC")
    schedule_id = _add(engine, kind="calendar", interval=None, rule=hourly)
    slot = _next(engine, schedule_id)
    late = slot + delay
    run = _claim(engine, schedule_id, late)
    assert run is not None
    _settle(engine, run, late)
    _change(engine, schedule_id, lambda session, row: change_timing(session, row, late, rule=hourly))
    assert _next(engine, schedule_id) == slot + timedelta(hours=1)


@pytest.mark.parametrize("halt", [pause_schedule, stop_schedule])
def test_a_halted_single_run_still_shows_its_time(engine: Engine, halt: Callable[..., Any]) -> None:
    """The clients show and edit the time that Resume uses, although no run is due."""
    at = _START + timedelta(days=3)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    _change(engine, schedule_id, lambda session, row: halt(session, row, _START))
    shown = _view(engine, schedule_id, _START)
    assert (shown["next_at"], datetime.fromisoformat(shown["run_at"])) == (None, at)
    assert _view(engine, _add(engine), _START)["run_at"] is None


def test_a_skipped_time_does_not_leave_the_wait_for_room_on_the_card(engine: Engine) -> None:
    """The click takes the last place, its run passes the moved time, and nothing waits for room any more."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    _fill_hour(engine, "schedule", at - timedelta(minutes=50), 100)
    _run_now(engine, schedule_id, at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    assert (_row(engine, schedule_id).reason, _next(engine, schedule_id)) == ("hour_limit", at + timedelta(minutes=10))
    _settle(engine, run, at + timedelta(minutes=30))
    assert _next(engine, schedule_id) == at + timedelta(days=1)
    assert _row(engine, schedule_id).reason is None


def test_a_time_that_still_waits_for_room_keeps_its_reason(engine: Engine) -> None:
    """The run by hand ends before the moved time, so the card still tells why the time moved."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    _fill_hour(engine, "schedule", at - timedelta(minutes=50), 100)
    _run_now(engine, schedule_id, at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _settle(engine, run, at + timedelta(minutes=5))
    assert (_row(engine, schedule_id).reason, _next(engine, schedule_id)) == ("hour_limit", at + timedelta(minutes=10))


def test_a_skipped_time_keeps_the_reason_of_the_run(engine: Engine) -> None:
    """Only the wait for room is over; an empty wallet is not."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _settle(engine, run, at + timedelta(hours=25), outcome="balance")
    assert (_row(engine, schedule_id).reason, _next(engine, schedule_id)) == ("balance", at + timedelta(days=2))


def test_a_refused_click_changes_nothing(engine: Engine) -> None:
    """The click gets the answer; the schedule keeps its state, its reason and its history."""
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(_START + timedelta(hours=1)))
    _fill_hour(engine, "manual", _START, 100)

    def stored() -> dict[str, Any]:
        """Read every column.

        Returns:
            Values by column name.
        """
        row = _row(engine, schedule_id)
        return {column.key: getattr(row, column.key) for column in ChatScheduleModel.__table__.columns}

    before = stored()
    with pytest.raises(ScheduleRefusedError) as refused:
        _run_now(engine, schedule_id, _START + timedelta(minutes=5))
    assert refused.value.code == "hour_limit"
    assert (stored(), _history(engine, schedule_id)) == (before, [])


@pytest.mark.parametrize("how", ["scheduled", "by_hand", "no_run", "closed"])
def test_an_app_that_opens_days_later_catches_up_once(engine: Engine, on_the_mac: None, how: str) -> None:
    """A run that died with the app does not work on, so the times after its last sign of life were missed.

    Args:
        engine: The database.
        on_the_mac: Turns local mode on.
        how: What went on when the app went away; ``closed`` ends the run first.
    """
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    began = at - timedelta(minutes=30) if how == "by_hand" else at
    if how == "by_hand":
        _run_now(engine, schedule_id, began)
    run = None if how == "no_run" else _claim(engine, schedule_id, began)
    if how == "closed":
        assert run is not None
        assert _settle(engine, run, began + timedelta(minutes=1), outcome="interrupted")
    before = len(_history(engine, schedule_id))
    opened = at + timedelta(days=3, hours=1)
    started = []
    for minute in range(5):
        now = opened + timedelta(minutes=minute)
        again = _claim(engine, schedule_id, now)
        if again is not None:
            started.append(now)
            _settle(engine, again, now)
    assert len(started) == 1
    assert [trigger for trigger, _outcome in _history(engine, schedule_id)[before:]] == ["schedule"]
    assert _next(engine, schedule_id) == at + timedelta(days=4)


@pytest.mark.parametrize(("lost_after", "opened_after", "runs"), [(23.99, 26, 1), (25, 26, 0), (25, 50, 1)])
def test_only_times_after_the_last_sign_of_life_were_missed(
    engine: Engine, lost_after: float, opened_after: int, runs: int
) -> None:
    """A renewed lease shows that the run still worked, so a time before it stays skipped.

    Args:
        engine: The database.
        lost_after: Hours until the run renewed its lease for the last time; the lease itself ends minutes later.
        opened_after: Hours until another worker finds the loss.
        runs: How many runs catch up.
    """
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    run = _claim(engine, schedule_id, at)
    assert run is not None
    with Session(engine) as session:
        assert keep_run(session, schedule_id, run.token, at + timedelta(hours=lost_after))
        session.commit()
    opened = at + timedelta(hours=opened_after)
    assert _claim(engine, schedule_id, opened) is None
    assert (_claim(engine, schedule_id, opened) is not None) == bool(runs)
    assert len(_history(engine, schedule_id)) == 1 + runs
    assert _next(engine, schedule_id) == at + timedelta(days=opened_after // 24 + 1)


def test_a_restart_on_the_same_day_never_pays_a_time_twice(engine: Engine) -> None:
    """The time of the lost run is used, and no other time came."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    assert _claim(engine, schedule_id, at) is not None
    for minute in (3, 4, 60):
        assert _claim(engine, schedule_id, at + timedelta(minutes=minute)) is None
    assert _history(engine, schedule_id) == [("schedule", "failed")]
    assert _next(engine, schedule_id) == at + timedelta(days=1)


def test_a_time_missed_long_ago_after_a_lost_run_is_not_caught_up(engine: Engine, on_the_mac: None) -> None:
    """The seven days count also after a run that died with the app.

    Args:
        engine: The database.
        on_the_mac: Turns local mode on.
    """
    rule = ScheduleRule(frequency="monthly", month_day=5, time="09:00", timezone="UTC")
    schedule_id = _add(engine, kind="calendar", interval=None, rule=rule)
    at = _next(engine, schedule_id)
    assert _claim(engine, schedule_id, at) is not None
    missed = _next(engine, schedule_id)
    opened = missed + MISSED_LIFE + timedelta(hours=1)
    for minute in range(3):
        assert _claim(engine, schedule_id, opened + timedelta(minutes=minute)) is None
    assert _next(engine, schedule_id) > opened


def test_a_dropped_click_keeps_its_record_when_a_later_click_runs(engine: Engine) -> None:
    """The run belongs to the newest click, not to the one that Pause dropped."""
    schedule_id = _add(engine, **_hourly())
    now = _START + timedelta(minutes=5)
    _run_now(engine, schedule_id, now)
    _change(engine, schedule_id, lambda session, row: pause_schedule(session, row, now))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))
    _run_now(engine, schedule_id, now + timedelta(minutes=1))
    run = _claim(engine, schedule_id, now + timedelta(minutes=1))
    assert run is not None
    assert _settle(engine, run, now + timedelta(minutes=2))
    assert _history(engine, schedule_id) == [("manual", "stopped"), ("manual", "ok")]


@pytest.mark.parametrize("due_time", ["before the end", "in the outage", "after the return"])
@pytest.mark.parametrize("how", ["ok", "failed", "stopped", "interrupted", "dies", "dies before a renewal"])
def test_each_end_of_a_run_gives_the_next_time_its_one_answer(engine: Engine, how: str, due_time: str) -> None:
    """A time during the work is skipped; any other time gives one run, also when the app was away.

    A chat run is never resumed, so it has no budget stop by recovery and no wait for usage.

    Args:
        engine: The database.
        how: How the run of the first day ends; one that dies stores nothing.
        due_time: When the time of the second day comes.
    """
    if how == "dies before a renewal" and due_time == "before the end":
        pytest.skip("Nothing shows that this run still worked.")
    at = _START + timedelta(hours=1)
    second = at + timedelta(days=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    run = _claim(engine, schedule_id, at)
    assert run is not None
    ended = second + timedelta(seconds=30) if due_time == "before the end" else at + timedelta(minutes=2)
    if how == "dies":
        with Session(engine) as session:
            assert keep_run(session, schedule_id, run.token, ended)
            session.commit()
    elif how != "dies before a renewal":
        assert _settle(engine, run, ended, outcome=how)
    back = second + (-timedelta(hours=1) if due_time == "after the return" else timedelta(hours=1))
    minutes = {back + timedelta(minutes=minute) for minute in range(5)}
    minutes |= {second + timedelta(minutes=minute) for minute in (*range(-2, 5), 23 * 60)}
    started = []
    for now in sorted(minute for minute in minutes if minute >= back):
        again = _claim(engine, schedule_id, now)
        if again is not None:
            started.append(now)
            _settle(engine, again, now)
    runs = 0 if due_time == "before the end" else 1
    assert len(started) == runs
    assert [trigger for trigger, _outcome in _history(engine, schedule_id)] == ["schedule"] * (1 + runs)
    assert _next(engine, schedule_id) == at + timedelta(days=2)


def test_a_time_that_waited_for_room_when_the_run_died_is_caught_up(engine: Engine) -> None:
    """The moved time came after the last sign of life, although a sweep finds the loss much later."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="calendar", interval=None, rule=_daily(at))
    _fill_hour(engine, "schedule", at - timedelta(minutes=50), 100)
    _run_now(engine, schedule_id, at)
    assert _claim(engine, schedule_id, at) is not None
    assert _next(engine, schedule_id) == at + timedelta(minutes=10)
    started = [
        now
        for now in (at + timedelta(hours=2, minutes=minute) for minute in range(3))
        if _claim(engine, schedule_id, now) is not None
    ]
    assert len(started) == 1
    assert _next(engine, schedule_id) == at + timedelta(days=1)


@pytest.mark.parametrize(
    ("reason", "shown"), [("hour_limit", None), ("busy", None), ("balance", "balance"), ("usage_limit", "usage_limit")]
)
def test_a_time_missed_long_ago_ends_only_its_own_wait(engine: Engine, reason: str, shown: str | None) -> None:
    """The time no longer waits for room or for the chat; an empty wallet stays on the card.

    Args:
        engine: The database.
        reason: What the card showed.
        shown: What it shows after the skip.
    """
    rule = ScheduleRule(frequency="monthly", month_day=5, time="09:00", timezone="UTC")
    schedule_id = _add(engine, kind="calendar", interval=None, rule=rule)
    _change(engine, schedule_id, lambda _session, row: setattr(row, "reason", reason))
    opened = _next(engine, schedule_id) + timedelta(days=9)
    assert _claim(engine, schedule_id, opened) is None
    assert _history(engine, schedule_id) == [("schedule", "skipped")]
    assert _next(engine, schedule_id) > opened
    assert _row(engine, schedule_id).reason == shown
