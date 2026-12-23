"""The rules of chat schedules: claims, slots, limits and the end, with a fake clock.

The claim tests also run against a real PostgreSQL when ``SKYNET_SCHEDULE_TEST_DB_URL``
names an empty database; each run uses its own schema there.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from collections.abc import Iterator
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
from sqlalchemy import create_engine, delete, inspect, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...storage.models import AgentConversationModel, Base, ChatScheduleModel, ChatShareGrantModel, UserModel
from ..chat_schedules import (
    LEASE,
    MAX_ACTIVE_PER_CHAT,
    ClaimedRun,
    NewSchedule,
    RunResult,
    ScheduleRefusedError,
    claim_run,
    create_schedule,
    due_schedules,
    keep_run,
    note_user_turn,
    pause_schedule,
    pause_shared_schedules,
    resume_schedule,
    set_limits,
    set_next_run,
    settle_run,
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


def _claim(engine: Engine, schedule_id: str, now: datetime, *, busy: bool = False) -> ClaimedRun | None:
    """Claim a run and commit.

    Args:
        engine: The database.
        schedule_id: The schedule.
        now: The current time.
        busy: Whether the chat has a turn.

    Returns:
        The run.
    """
    with Session(engine) as session:
        run = claim_run(session, schedule_id, now, lambda _chat: busy)
        session.commit()
        return run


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
    assert _claim(engine, schedule_id, now + timedelta(minutes=10)) is not None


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
