"""The rules of chat schedules: claims, slots, limits and the end, with a fake clock.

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
from sqlalchemy import create_engine, delete, func, inspect, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...api.routers.agent_history import purge_stale_conversations
from ...service_gateway.agents.schedule_tools import schedule_view
from ...storage.models import AgentConversationModel, Base, ChatScheduleModel, ChatShareGrantModel, UserModel
from ..chat_schedules import (
    LEASE,
    MAX_ACTIVE_PER_CHAT,
    MAX_ACTIVE_PER_USER,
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
    release_run,
    resume_schedule,
    schedule_marks,
    set_limits,
    set_next_run,
    settle_run,
    start_run,
    stop_schedule,
    wider_mode,
)
from ..continuous_schedule import ScheduleRule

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
    names = ("users", "agent_conversations", "chat_share_grants", "chat_schedules")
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


def _migration() -> ModuleType:
    """Load the migration file that adds the table.

    Returns:
        The module.
    """
    path = Path(__file__).parents[3] / "alembic" / "versions" / "b7d2e9f4c1a6_add_chat_schedules.py"
    spec = importlib.util.spec_from_file_location("add_chat_schedules", path)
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


def _limit(engine: Engine, cents: int | None) -> None:
    """Set the stored daily limit of every schedule, with no user action.

    Args:
        engine: The database.
        cents: The limit.
    """
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(daily_limit_cents=cents))
        session.commit()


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
    assert (row.failure_streak, row.run_count, row.last_error) == (1, 1, "interrupted")
    with Session(engine) as session:
        assert keep_run(session, schedule_id, lost.token, later) is False
    assert _settle(engine, lost, later) is False
    assert _row(engine, schedule_id).next_at is not None
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


@pytest.mark.parametrize(
    ("limit", "found", "reason"),
    [
        (500, timedelta(minutes=5), "cost_unknown"),
        (500, timedelta(days=1), None),
        (None, timedelta(minutes=5), None),
    ],
)
def test_an_unknown_cost_holds_only_its_own_day_and_is_no_amount(
    engine: Engine, limit: int | None, found: timedelta, reason: str | None
) -> None:
    """A lost run holds a limited loop until the next day; its cost is a state, not a number (SCH-d-1, SCH-d-3)."""
    schedule_id = _add(engine)
    _limit(engine, limit)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    assert _claim(engine, schedule_id, now + found) is None
    view = _view(engine, schedule_id, now + found)
    assert (view["last_error"], view["spent_today_cents"], view["total_cents"]) == ("interrupted", 0, 0)
    assert (view["cost_unknown"], view["reason"]) == (True, reason)
    held = _next(engine, schedule_id).date() > now.date()
    assert held is (reason is not None or found >= timedelta(days=1))


def test_a_stopped_loop_whose_worker_died_stays_stopped_and_shows_the_unknown_cost(engine: Engine) -> None:
    """The user's stop stays the reason, and the card still tells that a cost is missing (SCH-d-3)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    _change(engine, schedule_id, lambda _session, row: stop_schedule(row, now))
    later = now + LEASE + timedelta(seconds=1)
    with Session(engine) as session:
        assert len(due_schedules(session, later, 5)) == 1
    assert _claim(engine, schedule_id, later) is None
    view = _view(engine, schedule_id, later)
    assert (view["status"], view["reason"], view["cost_unknown"]) == ("ended", "stopped", True)
    assert _claim(engine, schedule_id, later + timedelta(days=1)) is None


def test_a_late_cost_takes_the_place_of_the_unknown_one(engine: Engine) -> None:
    """The real cost counts once on the same day, and the loop goes on under its limit (SCH-d-1)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    later = now + timedelta(minutes=5)
    assert _claim(engine, schedule_id, later) is None
    assert _settle(engine, lost, later, cents=70) is False
    view = _view(engine, schedule_id, later)
    assert (view["spent_today_cents"], view["total_cents"], view["cost_unknown"], view["reason"]) == (
        70,
        70,
        False,
        None,
    )
    assert _next(engine, schedule_id) <= later + timedelta(minutes=10)
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


def test_a_late_cost_over_the_limit_keeps_the_loop_waiting(engine: Engine) -> None:
    """Once the cost is known, the normal daily limit decides (SCH-d-1)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    lost = _claim(engine, schedule_id, now)
    assert lost is not None
    later = now + timedelta(minutes=5)
    assert _claim(engine, schedule_id, later) is None
    _settle(engine, lost, later, cents=500)
    row = _row(engine, schedule_id)
    assert (row.reason, row.spent_cents) == ("daily_limit", 500)
    assert _next(engine, schedule_id).date() > now.date()


@pytest.mark.parametrize(("limit", "waits"), [(5000, True), (None, False)])
def test_a_higher_limit_does_not_end_the_wait_for_an_unknown_cost(
    engine: Engine, limit: int | None, waits: bool
) -> None:
    """Only the next day, the real cost or no limit at all lets the loop run again (SCH-d-1)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    later = now + timedelta(minutes=5)
    assert _claim(engine, schedule_id, later) is None
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": limit}, later))
    assert _row(engine, schedule_id).reason == ("cost_unknown" if waits else None)
    assert (_next(engine, schedule_id).date() > now.date()) is waits


def test_pause_and_resume_do_not_end_the_wait_for_an_unknown_cost(engine: Engine) -> None:
    """The card says at once that a resumed loop waits for the next day (SCH-d-1)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    later = now + timedelta(minutes=5)
    assert _claim(engine, schedule_id, later) is None
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, later))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, later))
    assert _row(engine, schedule_id).reason == "cost_unknown"
    assert _next(engine, schedule_id).date() > now.date()


def test_an_unknown_cost_does_not_block_the_day_after_the_run(engine: Engine) -> None:
    """The last sign of life sets the day, not the end of the lease after midnight (SCH-d-2)."""
    now = datetime(2027, 3, 1, 23, 59, tzinfo=UTC)
    schedule_id = _add(engine, now - timedelta(minutes=10))
    assert _claim(engine, schedule_id, now) is not None
    found = now + LEASE + timedelta(seconds=5)
    assert found.date() > now.date()
    assert _claim(engine, schedule_id, found) is None
    row = _row(engine, schedule_id)
    assert (row.unknown_day, row.reason) == ("2027-03-01", None)
    assert _next(engine, schedule_id) <= found + timedelta(minutes=10)
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


def test_a_renewed_lease_moves_the_day_of_an_unknown_cost(engine: Engine) -> None:
    """A run that lived past midnight can have spent the new day's money (SCH-d-2)."""
    now = datetime(2027, 3, 1, 23, 59, tzinfo=UTC)
    schedule_id = _add(engine, now - timedelta(minutes=10))
    run = _claim(engine, schedule_id, now)
    assert run is not None
    beat = now + timedelta(seconds=90)
    with Session(engine) as session:
        assert keep_run(session, schedule_id, run.token, beat)
        session.commit()
    assert _claim(engine, schedule_id, beat + LEASE + timedelta(seconds=1)) is None
    row = _row(engine, schedule_id)
    assert (row.unknown_day, row.reason) == ("2027-03-02", "cost_unknown")


def test_a_claim_that_never_started_costs_nothing(engine: Engine) -> None:
    """The next worker takes the slot at once; it is no failure and no unknown cost (SCH-d-4)."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now, start=False) is not None
    assert _claim(engine, schedule_id, now) is None
    again = _claim(engine, schedule_id, now + LEASE + timedelta(seconds=1))
    assert again is not None
    row = _row(engine, schedule_id)
    assert (again.run_number, row.run_count, row.failure_streak, row.last_error, row.unknown_day) == (
        1,
        1,
        0,
        None,
        None,
    )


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
        _change(engine, schedule_id, lambda _session, row: stop_schedule(row, now))
    elif how == "pause":
        _change(engine, schedule_id, lambda _session, row: pause_schedule(row, now))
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
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, now))
    assert _claim(engine, schedule_id, now + LEASE * 2) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.lease_token, row.failure_streak, row.unknown_day) == ("paused", None, 0, None)


def test_a_resumed_lost_single_run_does_not_wait_for_the_next_day(engine: Engine) -> None:
    """The user decided to run it again, so its unknown cost does not hold it (SCH-d-8)."""
    now = _START + timedelta(minutes=5)
    schedule_id = _add(engine, kind="once", interval=None, first_at=now)
    assert _claim(engine, schedule_id, now) is not None
    later = now + LEASE * 2
    assert _claim(engine, schedule_id, later) is None
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.unknown_day) == ("ended", "failed", now.date().isoformat())
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, later))
    assert _next(engine, schedule_id) <= later + timedelta(minutes=5)
    assert _row(engine, schedule_id).reason is None
    assert _claim(engine, schedule_id, _next(engine, schedule_id)) is not None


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
    assert (row.spent_cents, row.total_cents) == (70, 70)
    assert (row.lease_token, row.failure_streak, row.last_error) == (
        before.lease_token,
        before.failure_streak,
        before.last_error,
    )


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
    assert (row.run_count, row.spent_cents, row.total_cents, row.unknown_day) == (1, 30, 30, None)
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


def test_a_busy_chat_skips_the_slot(engine: Engine) -> None:
    """A slot that finds a turn running passes with no run."""
    schedule_id = _add(engine)
    now = _START + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now, busy=True) is None
    row = _row(engine, schedule_id)
    assert (row.run_count, row.reason, row.lease_token) == (0, "busy", None)
    assert _next(engine, schedule_id) == _START + timedelta(minutes=20)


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


def test_limits_wait_and_the_end_date_ends(engine: Engine) -> None:
    """A usage limit is no failure, and no slot runs after the end."""
    schedule_id = _add(engine, ends_at=_START + timedelta(hours=2))
    now = _START + timedelta(minutes=10)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now, outcome="usage_limit", error="limit")
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.failure_streak, row.run_count) == ("active", "usage_limit", 0, 0)
    assert _next(engine, schedule_id) >= now + timedelta(hours=1)
    late = _START + timedelta(hours=3)
    assert _claim(engine, schedule_id, late) is None
    assert _row(engine, schedule_id).status == "ended"


@pytest.mark.parametrize("outcome", ["usage_limit", "balance", "busy"])
@pytest.mark.parametrize(
    ("kind", "cents", "state"),
    [
        ("once", 40, ("ended", "failed", 1, "limit")),
        ("once", 0, ("active", None, 0, None)),
        ("interval", 40, ("active", None, 1, None)),
        ("interval", 0, ("active", None, 0, None)),
    ],
    ids=["once-paid", "once-free", "loop-paid", "loop-free"],
)
def test_a_limit_after_paid_work_never_pays_twice(
    engine: Engine, kind: str, cents: int, state: tuple[str, str | None, int, str | None], outcome: str
) -> None:
    """A run that cost money counts, and a single one ends; a run that cost nothing waits and tries again (SCH-l-1).

    Args:
        engine: The database.
        kind: A single run or a loop.
        cents: What the run cost before it had to wait.
        state: The stored status, reason, number of runs and error; no reason means the outcome.
        outcome: Why the run had to wait.
    """
    now = _START + timedelta(minutes=10)
    timing: dict[str, Any] = {"interval": None, "first_at": now} if kind == "once" else {}
    schedule_id = _add(engine, kind=kind, **timing)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    assert _settle(engine, run, now, outcome=outcome, cents=cents, error="limit")
    row = _row(engine, schedule_id)
    status, reason, count, error = state
    assert (row.status, row.reason, row.run_count, row.last_error) == (status, reason or outcome, count, error)
    assert (row.spent_cents, row.total_cents, row.lease_token) == (cents, cents, None)
    if status == "ended":
        assert row.next_at is None
        assert _claim(engine, schedule_id, now + timedelta(days=1)) is None
        return
    again = _next(engine, schedule_id)
    assert again >= now + (timedelta(minutes=1) if outcome == "busy" else timedelta(hours=1))
    assert _claim(engine, schedule_id, again - timedelta(seconds=1)) is None
    second = _claim(engine, schedule_id, again)
    assert second is not None
    assert second.run_number == count + 1


@pytest.mark.parametrize(
    ("kind", "during", "outcome", "cents", "state"),
    [
        ("once", "pause", "usage_limit", 40, ("paused", "user", 1)),
        ("once", "pause_and_resume", "usage_limit", 40, ("ended", "failed", 1)),
        ("once", "nothing", "interrupted", 40, ("ended", "failed", 1)),
        ("interval", "pause", "usage_limit", 40, ("paused", "user", 1)),
        ("interval", "pause", "usage_limit", 0, ("paused", "user", 0)),
        ("interval", "stop", "stopped", 40, ("ended", "stopped", 1)),
        ("interval", "nothing", "stopped", 40, ("ended", "stopped", 1)),
        ("interval", "last_run", "usage_limit", 40, ("ended", "max_runs", 1)),
    ],
)
def test_no_run_starts_after_a_result_that_ends_or_finds_a_halt(
    engine: Engine, kind: str, during: str, outcome: str, cents: int, state: tuple[str, str, int]
) -> None:
    """A result neither starts a halted schedule again nor leaves an ended one due (SCH-l-1).

    Args:
        engine: The database.
        kind: A single run or a loop.
        during: What the user does while the run goes on; ``last_run`` allows only this run.
        outcome: How the run ends.
        cents: What it cost.
        state: The stored status, reason and number of runs.
    """
    now = _START + timedelta(minutes=10)
    fields: dict[str, Any] = {"interval": None, "first_at": now} if kind == "once" else {}
    if during == "last_run":
        fields["max_runs"] = 1
    schedule_id = _add(engine, kind=kind, **fields)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    if during in ("pause", "pause_and_resume"):
        _change(engine, schedule_id, lambda _session, row: pause_schedule(row, now))
    if during == "pause_and_resume":
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))
    if during == "stop":
        _change(engine, schedule_id, lambda _session, row: stop_schedule(row, now))
    assert _settle(engine, run, now, outcome=outcome, cents=cents)
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == state
    assert (row.next_at, row.lease_token, row.started_at, row.stop_requested) == (None, None, None, False)
    assert row.total_cents == cents
    assert _claim(engine, schedule_id, now + timedelta(days=1)) is None


def test_two_results_at_once_both_count_their_cost(engine: Engine) -> None:
    """A lost run and the current one store their results together, and the daily limit sees both (SCH-l-1)."""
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
    assert (row.spent_cents, row.total_cents) == (70, 70)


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
    schedule_id = _add(engine, target=target)
    _grant(engine, "viewer")
    run = _claim(engine, schedule_id, _START + timedelta(minutes=10))
    assert run is not None
    assert _settle(engine, run, _START + timedelta(minutes=11))
    with Session(engine) as session:
        session.execute(update(ChatShareGrantModel).values(role="editor"))
        session.commit()
    assert _claim(engine, schedule_id, _START + timedelta(minutes=20)) is None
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


def test_caps_pause_and_resume(engine: Engine) -> None:
    """A chat has a cap; a paused schedule does not run; resume starts at the next slot."""
    ids = [_add(engine) for _ in range(MAX_ACTIVE_PER_CHAT)]
    with pytest.raises(ScheduleRefusedError) as refused:
        _add(engine)
    assert refused.value.code == "too_many"
    now = _START + timedelta(minutes=35)
    with Session(engine) as session:
        row = session.get(ChatScheduleModel, ids[0])
        assert row is not None
        pause_schedule(row, now)
        session.commit()
        assert ids[0] not in due_schedules(session, now, 50)
        resume_schedule(session, row, now)
        session.commit()
    assert _next(engine, ids[0]) == _START + timedelta(minutes=40)


@pytest.mark.parametrize(
    "fields",
    [
        {"interval": timedelta(seconds=30)},
        {"prompt": "  "},
        {"ends_at": _START - timedelta(minutes=1)},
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


def test_a_reached_end_cannot_be_set(engine: Engine) -> None:
    """The user cannot set an end in the past."""
    schedule_id = _add(engine)
    with Session(engine) as session, pytest.raises(ScheduleRefusedError):
        row = session.get(ChatScheduleModel, schedule_id)
        assert row is not None
        set_limits(row, {"ends_at": _START}, _START + timedelta(hours=1))


def test_the_migration_builds_the_table_of_the_model(engine: Engine) -> None:
    """The migration's columns, null rules and indexes match the model, and its downgrade removes them."""
    if engine.dialect.name != "postgresql":
        pytest.skip("The migrations are written for PostgreSQL")
    migration = _migration()
    table = Base.metadata.tables["chat_schedules"]
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE chat_schedules"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            seen = inspect(connection)
            assert {column["name"]: column["nullable"] for column in seen.get_columns("chat_schedules")} == {
                column.name: column.nullable for column in table.columns
            }
            assert {index["name"] for index in seen.get_indexes("chat_schedules")} == {
                index.name for index in table.indexes
            }
            migration.downgrade()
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
        "pause": lambda _session, row: pause_schedule(row, _START),
        "stop": lambda _session, row: stop_schedule(row, _START),
        "share": lambda session, _row: pause_shared_schedules(session, "chat", _START),
    }
    _change(engine, schedule_id, halt[how])
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, _START + timedelta(minutes=5)))
    assert _next(engine, schedule_id) == at


def test_a_resumed_single_run_keeps_its_changed_time(engine: Engine) -> None:
    """The time that the user set last counts, not the first one."""
    at = _START + timedelta(days=3)
    schedule_id = _add(engine, kind="once", interval=None, first_at=_START + timedelta(hours=1))
    _change(engine, schedule_id, lambda _session, row: change_timing(row, _START, run_at=at))
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, _START))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, _START + timedelta(minutes=5)))
    assert _next(engine, schedule_id) == at


def test_a_single_run_resumed_after_its_time_starts_soon(engine: Engine) -> None:
    """A single run whose time passed while it was paused starts once, a minute later."""
    schedule_id = _add(engine, kind="once", interval=None, first_at=_START + timedelta(hours=1))
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, _START))
    late = _START + timedelta(hours=2)
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, late))
    assert _next(engine, schedule_id) == late + timedelta(minutes=1)


@pytest.mark.parametrize("how", ["pause", "stop", "share", "limits", "pause_and_resume"])
def test_a_finished_single_run_never_runs_again(engine: Engine, how: str) -> None:
    """Whatever the user does during a single run, a run that finished is not paid twice."""
    at = _START + timedelta(hours=1)
    schedule_id = _add(engine, kind="once", interval=None, first_at=at)
    run = _claim(engine, schedule_id, at)
    assert run is not None
    during: dict[str, Callable[[Session, ChatScheduleModel], None]] = {
        "pause": lambda _session, row: pause_schedule(row, at),
        "stop": lambda _session, row: stop_schedule(row, at),
        "share": lambda session, _row: pause_shared_schedules(session, "chat", at),
        "limits": lambda _session, row: set_limits(row, {}, at),
        "pause_and_resume": lambda _session, row: pause_schedule(row, at),
    }
    _change(engine, schedule_id, during[how])
    if how == "pause_and_resume":
        soon = at + timedelta(minutes=1)
        _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, soon))
        with pytest.raises(ScheduleRefusedError):
            _change(
                engine,
                schedule_id,
                lambda _session, row: change_timing(row, soon, run_at=at + timedelta(days=1)),
            )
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
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, at))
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


def _active(engine: Engine) -> int:
    """Count the active schedules.

    Args:
        engine: The database.

    Returns:
        The count.
    """
    with Session(engine) as session:
        return session.scalar(select(func.count()).where(ChatScheduleModel.status == "active")) or 0


def test_parallel_creations_in_different_chats_keep_the_account_limit(engine: Engine) -> None:
    """Chats do not share a row lock, so the account's limit needs its own."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks.")
    racers = 6
    with Session(engine) as session:
        for number in range(racers + MAX_ACTIVE_PER_USER // MAX_ACTIVE_PER_CHAT):
            session.add(AgentConversationModel(id=f"c{number}", username=_USER, title="Chat"))
        session.commit()
    new = NewSchedule(title="Loop", prompt="Check.", kind="interval", trust_mode="auto", interval=timedelta(minutes=10))
    with Session(engine) as session:
        for number in range(MAX_ACTIVE_PER_USER - 1):
            create_schedule(session, _USER, f"c{racers + number // MAX_ACTIVE_PER_CHAT}", new, _START)
        session.commit()
    outcomes = _race(engine, racers, lambda session, number: create_schedule(session, _USER, f"c{number}", new, _START))
    assert sorted(outcomes) == ["ScheduleRefusedError"] * (racers - 1) + ["ok"]
    assert _active(engine) == MAX_ACTIVE_PER_USER


def test_parallel_resumes_in_one_chat_keep_the_chat_limit(engine: Engine) -> None:
    """A resume locks only its own schedule, so two of them must still count each other."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has no row locks.")
    paused = []
    for _ in range(4):
        paused.append(_add(engine))
        _change(engine, paused[-1], lambda _session, row: pause_schedule(row, _START))
    for _ in range(MAX_ACTIVE_PER_CHAT - 1):
        _add(engine)

    def resume(session: Session, number: int) -> None:
        """Resume one of the paused schedules.

        Args:
            session: The open session.
            number: Which one.
        """
        row = session.get(ChatScheduleModel, paused[number], with_for_update=True)
        assert row is not None
        resume_schedule(session, row, _START)

    outcomes = _race(engine, len(paused), resume)
    assert sorted(outcomes) == ["ScheduleRefusedError"] * (len(paused) - 1) + ["ok"]
    assert _active(engine) == MAX_ACTIVE_PER_CHAT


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


def test_a_new_time_zone_does_not_forget_what_today_cost(engine: Engine) -> None:
    """A change of the zone moves the day, not the money that the day used."""
    schedule_id = _add(engine, kind="calendar", interval=None, rule=ScheduleRule(frequency="hourly", timezone="UTC"))
    at = datetime(2027, 3, 1, 20, 0, tzinfo=UTC)
    _change(engine, schedule_id, lambda _session, row: setattr(row, "next_at", at))
    run = _claim(engine, schedule_id, at)
    assert run is not None
    _settle(engine, run, at + timedelta(minutes=1), cents=600)
    tokyo = ScheduleRule(frequency="hourly", timezone="Asia/Tokyo")
    _change(engine, schedule_id, lambda _session, row: change_timing(row, at + timedelta(minutes=2), rule=tokyo))
    following = _next(engine, schedule_id)
    assert following is not None
    # The next slot is after midnight in Tokyo, and the card says why.
    assert following == datetime(2027, 3, 2, 15, 0, tzinfo=UTC)
    assert _row(engine, schedule_id).reason == "daily_limit"


def test_a_new_time_zone_keeps_the_wait_for_an_unknown_cost(engine: Engine) -> None:
    """A change of the zone is no way around the unknown cost of today (SCH-d-1)."""
    schedule_id = _add(engine, kind="calendar", interval=None, rule=ScheduleRule(frequency="hourly", timezone="UTC"))
    at = datetime(2027, 3, 1, 20, 0, tzinfo=UTC)
    _change(engine, schedule_id, lambda _session, row: setattr(row, "next_at", at))
    assert _claim(engine, schedule_id, at) is not None
    later = at + timedelta(minutes=5)
    assert _claim(engine, schedule_id, later) is None
    tokyo = ScheduleRule(frequency="hourly", timezone="Asia/Tokyo")
    _change(engine, schedule_id, lambda _session, row: change_timing(row, later, rule=tokyo))
    assert _row(engine, schedule_id).reason == "cost_unknown"
    assert _next(engine, schedule_id) == datetime(2027, 3, 2, 15, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("created", "rule", "first"),
    [
        ("2027-01-01T10:00", {"frequency": "monthly", "month_day": 1}, "2027-02-01T09:00"),
        ("2027-12-01T10:00", {"frequency": "monthly", "month_day": 1}, "2028-01-01T09:00"),
        ("2027-12-31T10:00", {"frequency": "monthly", "month_day": 31}, "2028-01-31T09:00"),
        ("2027-01-29T10:00", {"frequency": "monthly", "month_day": 29}, "2027-02-28T09:00"),
        ("2027-01-31T10:00", {"frequency": "monthly", "month_day": 30}, "2027-02-28T09:00"),
        ("2027-02-28T10:00", {"frequency": "monthly", "month_day": 31}, "2027-03-31T09:00"),
        ("2027-11-30T10:00", {"frequency": "monthly", "month_day": 30, "every": 2}, "2028-01-30T09:00"),
        ("2027-05-01T10:00", {"frequency": "monthly", "month_day": 1, "every": 12}, "2028-05-01T09:00"),
        ("2027-12-15T10:00", {"frequency": "daily", "every": 30}, "2028-01-14T09:00"),
    ],
)
def test_a_sparse_calendar_rule_starts_once_and_then_ends(
    engine: Engine, created: str, rule: dict[str, Any], first: str
) -> None:
    """A rule whose first day is more than 30 days ahead is accepted, runs then, and ends by itself."""
    now = datetime.fromisoformat(created).replace(tzinfo=UTC)
    schedule_id = _add(
        engine, now, kind="calendar", interval=None, rule=ScheduleRule(time="09:00", timezone="UTC", **rule)
    )
    slot = datetime.fromisoformat(first).replace(tzinfo=UTC)
    assert _next(engine, schedule_id) == slot
    # An hour late, as after a restart: the end leaves room for the catch-up run.
    run = _claim(engine, schedule_id, slot + timedelta(hours=1))
    assert run is not None
    _settle(engine, run, slot + timedelta(hours=1, minutes=1))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == ("ended", "end_date", 1)


def test_a_dense_calendar_rule_still_ends_after_thirty_days(engine: Engine) -> None:
    """The room for a sparse rule does not make a daily rule longer."""
    schedule_id = _add(
        engine,
        kind="calendar",
        interval=None,
        rule=ScheduleRule(frequency="daily", timezone="UTC"),
        ends_at=_START + timedelta(days=90),
    )
    ends_at = _row(engine, schedule_id).ends_at
    assert ends_at is not None
    ends_at = ends_at.astimezone(UTC) if ends_at.tzinfo else ends_at.replace(tzinfo=UTC)
    assert ends_at == _START + timedelta(days=30)


def test_a_sparse_weekend_rule_starts_once_across_the_clock_change(engine: Engine) -> None:
    """Saturday and Sunday are 23 hours apart in spring; a rule past the 30 days still starts once (SCH-c-3)."""
    now = datetime(2027, 2, 14, 20, tzinfo=UTC)
    rule = ScheduleRule(frequency="weekly", every=6, weekdays=[5, 6], time="09:00", timezone="Europe/Berlin")
    schedule_id = _add(engine, now, kind="calendar", interval=None, rule=rule)
    slot = _next(engine, schedule_id)
    assert slot == datetime(2027, 3, 27, 8, tzinfo=UTC)
    run = _claim(engine, schedule_id, slot)
    assert run is not None
    _settle(engine, run, slot + timedelta(minutes=1))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.run_count) == ("ended", "end_date", 1)


_NOON = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
_TOMORROW = datetime(2027, 3, 2, tzinfo=UTC)
# What today cost, in cents, and the day of a run with an unknown cost. The first limit is 100.
_MONEY: dict[str, tuple[float, str | None]] = {
    "none": (10, None),
    "limit": (200, None),
    "unknown": (10, "2027-03-01"),
    "old": (10, "2027-02-28"),
    "both": (200, "2027-03-01"),
}
# Each edit with the states that wait for the next day after it: for a repeating or self-paced loop, and for a
# single run, which an unknown cost never holds.
_HELD_AFTER: dict[str, tuple[set[str], set[str]]] = {
    "raise": ({"unknown", "both"}, set()),
    "lower": (set(_MONEY), set(_MONEY)),
    "remove": (set(), set()),
    "add": ({"limit", "unknown", "both"}, {"limit", "both"}),
    "time": ({"limit", "unknown", "both"}, {"limit", "both"}),
    "resume": ({"limit", "unknown", "both"}, {"limit", "both"}),
}
_NEW_LIMIT: dict[str, int | None] = {"raise": 500, "lower": 5, "remove": None, "add": 100}
# Each kind's next run when it is free and when it waits, first with its own time and then with a new one.
_TIMES: dict[str, tuple[tuple[datetime, datetime], tuple[datetime, datetime] | None]] = {
    "interval": (
        (_NOON + timedelta(minutes=10), _TOMORROW),
        (_NOON + timedelta(minutes=20), _TOMORROW),
    ),
    "calendar": (
        (_NOON.replace(hour=18), _TOMORROW.replace(hour=18)),
        (_NOON.replace(hour=19), _TOMORROW.replace(hour=19)),
    ),
    "self_paced": ((_NOON + timedelta(minutes=1), _TOMORROW), None),
    "once": ((_NOON.replace(hour=18), _TOMORROW), (_NOON.replace(hour=19), _TOMORROW)),
}


def _daily(at: str) -> ScheduleRule:
    """Build a daily rule in UTC.

    Args:
        at: The time of day.

    Returns:
        The rule.
    """
    return ScheduleRule(frequency="daily", time=at, timezone="UTC")


def _pause_and_resume(engine: Engine, schedule_id: str, now: datetime) -> None:
    """Pause a schedule and resume it.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.
    """
    _change(engine, schedule_id, lambda _session, row: pause_schedule(row, now))
    _change(engine, schedule_id, lambda session, row: resume_schedule(session, row, now))


def _check_next(engine: Engine, schedule_id: str, now: datetime, expected: datetime, held: bool) -> None:
    """Check that the card shows the expected time and that a claim runs then, and not before.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.
        expected: The next run.
        held: Whether the card names a hold.
    """
    assert _next(engine, schedule_id) == expected
    assert (_view(engine, schedule_id, now)["reason"] in ("daily_limit", "cost_unknown")) is held
    assert _claim(engine, schedule_id, expected - timedelta(seconds=1)) is None
    assert _next(engine, schedule_id) == expected
    assert _claim(engine, schedule_id, expected) is not None


@pytest.mark.parametrize("state", _MONEY)
@pytest.mark.parametrize(
    ("kind", "edit"),
    [(kind, edit) for kind in _TIMES for edit in _HELD_AFTER if edit != "time" or _TIMES[kind][1] is not None],
)
def test_every_edit_against_every_hold(engine: Engine, kind: str, edit: str, state: str) -> None:
    """The card shows the time at which the next claim really runs (SCH-e-2, SCH-e-3)."""
    timing: dict[str, dict[str, Any]] = {
        "interval": {},
        "calendar": {"interval": None, "rule": _daily("18:00")},
        "self_paced": {"interval": None},
        "once": {"interval": None, "first_at": _NOON.replace(hour=18)},
    }
    schedule_id = _add(engine, _NOON, kind=kind, **timing[kind])
    spent, unknown_day = _MONEY[state]
    values = {
        "daily_limit_cents": None if edit == "add" else 100,
        "spent_cents": spent,
        "spent_day": "2027-03-01",
        "unknown_day": unknown_day,
        "unknown_token": "lost" if unknown_day else None,
    }
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(**values))
        session.commit()
    _pause_and_resume(engine, schedule_id, _NOON)
    if edit in _NEW_LIMIT:
        limits = {"daily_limit_cents": _NEW_LIMIT[edit]}
        _change(engine, schedule_id, lambda _session, row: set_limits(row, limits, _NOON))
    elif edit == "time":
        new: dict[str, dict[str, Any]] = {
            "interval": {"interval": timedelta(minutes=20)},
            "calendar": {"rule": _daily("19:00")},
            "once": {"run_at": _NOON.replace(hour=19)},
        }
        _change(engine, schedule_id, lambda _session, row: change_timing(row, _NOON, **new[kind]))
    else:
        _pause_and_resume(engine, schedule_id, _NOON)
    held = state in _HELD_AFTER[edit][kind == "once"]
    times = _TIMES[kind][edit == "time"]
    assert times is not None
    _check_next(engine, schedule_id, _NOON, times[held], held)


@pytest.mark.parametrize("state", _MONEY)
@pytest.mark.parametrize(
    ("before", "after", "today", "yesterday", "midnight"),
    [
        ("Asia/Tokyo", "UTC", "2027-03-02", "2027-03-01", datetime(2027, 3, 2, tzinfo=UTC)),
        ("UTC", "Asia/Tokyo", "2027-03-01", "2027-02-28", datetime(2027, 3, 2, 15, tzinfo=UTC)),
    ],
    ids=["west", "east"],
)
def test_a_new_zone_keeps_todays_hold_and_starts_no_old_one(
    engine: Engine, before: str, after: str, today: str, yesterday: str, midnight: datetime, state: str
) -> None:
    """The same moment is another day in the new zone; only what belongs to today moves along (SCH-e-5)."""
    now = datetime(2027, 3, 1, 20, 0, tzinfo=UTC)
    old_rule, new_rule = (ScheduleRule(frequency="hourly", timezone=zone) for zone in (before, after))
    schedule_id = _add(engine, now, kind="calendar", interval=None, rule=old_rule, timezone=before)
    spent, mark = _MONEY[state]
    unknown_day = None if mark is None else yesterday if state == "old" else today
    values = {"daily_limit_cents": 100, "spent_cents": spent, "spent_day": today, "unknown_day": unknown_day}
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(**values))
        session.commit()
    _pause_and_resume(engine, schedule_id, now)
    _change(engine, schedule_id, lambda _session, row: change_timing(row, now, rule=new_rule))
    held = state in ("limit", "unknown", "both")
    # The card still says that a run's cost is unknown.
    assert _view(engine, schedule_id, now)["cost_unknown"] is (mark is not None)
    _check_next(engine, schedule_id, now, midnight if held else now + timedelta(hours=1), held)


def test_a_run_over_the_limit_shows_the_next_day_at_once(engine: Engine) -> None:
    """The card does not show a slot of today that the next claim would move (SCH-e-3)."""
    schedule_id = _add(engine, _NOON)
    now = _NOON + timedelta(minutes=10)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _settle(engine, run, now, cents=600)
    _check_next(engine, schedule_id, now, _TOMORROW, True)


def test_a_late_cost_without_a_mark_also_reaches_the_limit(engine: Engine) -> None:
    """The money of a run that lost its lease counts, so the card shows the wait at once (SCH-e-3)."""
    schedule_id = _add(engine, _NOON)
    run = _claim(engine, schedule_id, _NOON + timedelta(minutes=10))
    assert run is not None
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(lease_token=None, lease_until=None, started_at=None))
        session.commit()
    now = _NOON + timedelta(minutes=11)
    _settle(engine, run, now, cents=600)
    _check_next(engine, schedule_id, now, _TOMORROW, True)


def test_a_lower_limit_during_a_run_plans_no_second_single_run(engine: Engine) -> None:
    """A single run that goes on has no next time, whatever the user changes."""
    schedule_id = _add(engine, _NOON, kind="once", interval=None, first_at=_NOON + timedelta(minutes=10))
    now = _NOON + timedelta(minutes=10)
    assert _claim(engine, schedule_id, now) is not None
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": 0}, now))
    row = _row(engine, schedule_id)
    assert (row.status, row.reason, row.next_at) == ("active", None, None)


def test_a_lower_limit_during_a_run_also_holds_the_time_its_turn_sets(engine: Engine) -> None:
    """The loop's own turn cannot show a time that the limit forbids (SCH-e-3)."""
    schedule_id = _add(engine, _NOON, kind="self_paced", interval=None)
    now = _next(engine, schedule_id)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": 0}, now))
    with Session(engine) as session:
        assert set_next_run(session, run.token, schedule_id, timedelta(minutes=5), now) == _TOMORROW
        session.commit()
    assert _row(engine, schedule_id).reason == "daily_limit"


def test_a_new_time_that_needs_no_hold_drops_the_old_reason(engine: Engine) -> None:
    """The card does not blame the limit for a time that the loop's turn set itself (SCH-f-2)."""
    schedule_id = _add(engine, _NOON, kind="self_paced", interval=None)
    now = _next(engine, schedule_id)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": 0}, now))
    late = _TOMORROW - timedelta(minutes=10)
    with Session(engine) as session:
        assert set_next_run(session, run.token, schedule_id, timedelta(minutes=5), now) == _TOMORROW
        assert set_next_run(session, run.token, schedule_id, timedelta(minutes=30), late) == late + timedelta(
            minutes=30
        )
        session.commit()
    assert _row(engine, schedule_id).reason is None


def test_a_started_claim_that_is_given_back_shows_when_the_limit_lets_it_run(engine: Engine) -> None:
    """The slot is due again, but the limit that the user lowered meanwhile holds it (SCH-f-2)."""
    schedule_id = _add(engine, _NOON, kind="self_paced", interval=None)
    now = _next(engine, schedule_id)
    run = _claim(engine, schedule_id, now)
    assert run is not None
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": 0}, now))
    with Session(engine) as session:
        release_run(session, schedule_id, run.token, now)
        session.commit()
    row = _row(engine, schedule_id)
    assert (_next(engine, schedule_id), row.reason, row.run_count) == (_TOMORROW, "daily_limit", 0)


def test_an_edit_does_not_skip_a_held_run_that_is_due(engine: Engine) -> None:
    """The new day came, but no worker claimed yet: a new limit must not move the run (SCH-e-2)."""
    schedule_id = _add(engine, _NOON, kind="calendar", interval=None, rule=_daily("18:00"))
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(spent_cents=600, spent_day="2027-03-01"))
        session.commit()
    _pause_and_resume(engine, schedule_id, _NOON)
    due = _TOMORROW.replace(hour=18)
    later = due + timedelta(seconds=5)
    _change(engine, schedule_id, lambda _session, row: set_limits(row, {"daily_limit_cents": 900}, later))
    assert _claim(engine, schedule_id, later) is not None


def test_a_late_cost_of_another_run_leaves_the_unknown_one(engine: Engine) -> None:
    """Only the lost run's own cost ends the wait that its unknown cost began (SCH-e-6)."""
    schedule_id = _add(engine, _NOON)
    first = _claim(engine, schedule_id, _NOON + timedelta(minutes=10))
    assert first is not None
    with Session(engine) as session:
        session.execute(update(ChatScheduleModel).values(lease_token=None, lease_until=None, started_at=None))
        session.commit()
    second = _claim(engine, schedule_id, _NOON + timedelta(minutes=20))
    assert second is not None
    now = _NOON + timedelta(minutes=25)
    assert _claim(engine, schedule_id, now) is None
    _settle(engine, first, now, cents=1)
    view = _view(engine, schedule_id, now)
    assert (view["reason"], view["cost_unknown"], view["total_cents"]) == ("cost_unknown", True, 1)
    assert _next(engine, schedule_id) == _TOMORROW
    _settle(engine, second, now, cents=1)
    view = _view(engine, schedule_id, now)
    assert (view["reason"], view["cost_unknown"], view["total_cents"]) == (None, False, 2)
