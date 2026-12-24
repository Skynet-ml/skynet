"""The parts that every schedule shares, whatever it runs.

A scheduled run spends the user's money while nobody watches, so one run time is
paid at most once. Each kind of schedule keeps its lease in the row that one
worker works on: the schedule of a chat, or one check of an optimization plan.

Repeat times come from :mod:`core.worker.continuous_schedule`. The lease works so:

1. :func:`take_lease` reserves the row for one worker. It costs nothing, so a
   worker that dies here loses nothing and another one takes the row.
2. :func:`start_lease` is one conditional write right before the first paid step.
   It refuses after a pause, a stop, a delete or a lost lease.
3. A started run is never started again. Its lease can only end in a result, or
   run out; then the run counts as lost.

Lock order: first the row that owns the leased rows (the chat, or the plan; several
in id order), then the leased row. The lease writes themselves lock only that row.

It also holds the limits of every schedule. The hourly ones count rows of
``schedule_runs`` under the lock of the account row, which comes last in the lock order.

This module does not know what a schedule runs. Each kind passes the conditions
under which its own run may start, and applies the result to its own row.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, TypeVar, cast
from uuid import uuid4

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from ..config import settings
from ..service_gateway.agents.background_calls import as_utc
from ..storage.models import LeaseMixin, ScheduleRunModel, UserModel

_Row = TypeVar("_Row", bound=LeaseMixin)

ACTIVE = "active"
PAUSED = "paused"
ENDED = "ended"

TRIGGER_SCHEDULE = "schedule"
TRIGGER_LOOP = "loop"
TRIGGER_MANUAL = "manual"
TRIGGER_RERUN = "rerun"

# Repeats of a schedule that no open chat drives are at least this far apart.
MIN_GAP = timedelta(hours=1)
# The shortest wait before a run that the schedule starts by itself.
MIN_WAIT = timedelta(minutes=1)
RUNS_PER_HOUR = 100
RUN_NOW_PER_SCHEDULE = 30
RUN_NOW_PER_ACCOUNT = 100
_HOUR = timedelta(hours=1)
# A run may start this long after its time; the next hourly time still counts as an hour later.
_START_DELAY = timedelta(minutes=2)
_HISTORY_LIFE = timedelta(days=30)
# A time missed longer ago than this is not caught up.
MISSED_LIFE = timedelta(days=7)


def lock_account(session: Session, username: str) -> None:
    """Make the counts of two workers see each other: they may share no other row.

    Args:
        session: The open session, which locks no owner or schedule row after this.
        username: The account.
    """
    session.execute(select(UserModel.email).where(UserModel.email == username).with_for_update(key_share=True))


def next_room(session: Session, username: str, now: datetime) -> datetime | None:
    """Tell when the account may start its next scheduled run.

    Args:
        session: The open session.
        username: The account.
        now: The current time.

    Returns:
        ``None`` when it may start one now, or the time at which the hourly limit has room again.
    """
    # The Mac app spends the user's own machine, not a shared service.
    if settings.local_mode:
        return None
    starts = session.scalars(
        select(ScheduleRunModel.created_at)
        .where(
            ScheduleRunModel.username == username,
            ScheduleRunModel.trigger == TRIGGER_SCHEDULE,
            ScheduleRunModel.created_at > now - _HOUR,
        )
        .order_by(ScheduleRunModel.created_at.desc())
        .limit(RUNS_PER_HOUR)
    ).all()
    return as_utc(starts[-1]) + _HOUR if len(starts) >= RUNS_PER_HOUR else None


def earliest_next(
    session: Session, schedule_id: str, now: datetime, pending: datetime | None = None, *, single: bool = False
) -> datetime:
    """Return the moment after which an edited or resumed schedule may run by itself again.

    Without it, an edit after each run would start a run every few minutes.

    Args:
        session: The open session.
        schedule_id: The schedule.
        now: The current time.
        pending: The next time that the schedule had before; it may keep it.
        single: Whether the new time is for one run. A run that the user started again already
            counts as a start by hand, so its time moves freely until it starts.

    Returns:
        An hour after its last run, or ``now`` when that is over or the schedule runs on a Mac.
    """
    last = _last_start(session, schedule_id)
    if last is None or settings.local_mode:
        return now
    if single and _started_again(session, schedule_id, last):
        return now
    earliest = as_utc(last) + MIN_GAP - _START_DELAY
    if pending is not None:
        earliest = min(earliest, as_utc(pending) - timedelta(microseconds=1))
    return max(now, earliest)


def _last_start(session: Session, schedule_id: str) -> datetime | None:
    """Return when the schedule last started a run by itself.

    Args:
        session: The open session.
        schedule_id: The schedule.

    Returns:
        The time, or ``None``. A time that was missed started nothing.
    """
    return session.scalar(
        select(func.max(ScheduleRunModel.created_at)).where(
            ScheduleRunModel.schedule_id == schedule_id,
            # The runs of a loop may come every minute, so they hold nothing back.
            ScheduleRunModel.trigger == TRIGGER_SCHEDULE,
            func.coalesce(ScheduleRunModel.outcome, "") != "skipped",
        )
    )


def _started_again(session: Session, schedule_id: str, last: datetime) -> bool:
    """Tell whether the user started a single run again after its last run.

    Args:
        session: The open session.
        schedule_id: The schedule.
        last: When that run started.

    Returns:
        Whether a start by hand is counted for the next run already.
    """
    again = select(ScheduleRunModel.id).where(
        ScheduleRunModel.schedule_id == schedule_id,
        ScheduleRunModel.trigger == TRIGGER_RERUN,
        ScheduleRunModel.created_at > last,
    )
    return session.scalar(again.limit(1)) is not None


def resume_counts(session: Session, schedule_id: str, anchor: datetime) -> bool:
    """Tell whether Resume or a new time starts a single run once more, which counts as a start by hand.

    Args:
        session: The open session.
        schedule_id: The schedule.
        anchor: When its time was set, or the time itself; a run before that belongs to an older time.

    Returns:
        False when the run never started, or when its next start is counted already.
    """
    last = _last_start(session, schedule_id)
    return last is not None and as_utc(last) >= as_utc(anchor) and not _started_again(session, schedule_id, last)


def single_resume(session: Session, schedule_id: str, now: datetime) -> datetime:
    """Return the first moment at which a resumed single run may start.

    A run whose time passed starts then. The wait lets the user take a wrong Resume back before the
    run costs money.

    Args:
        session: The open session.
        schedule_id: The schedule.
        now: The current time.

    Returns:
        A minute from now, or later inside the hour of a repeating rule's last run.
    """
    return earliest_next(session, schedule_id, now, single=True) + MIN_WAIT


def may_run_now(session: Session, username: str, schedule_id: str, now: datetime) -> bool:
    """Tell whether the user may start one more run by hand in this hour.

    Args:
        session: The open session, with the account locked.
        username: The account.
        schedule_id: The schedule.
        now: The current time.

    Returns:
        False at the limit of the schedule or of the account.
    """
    in_account = select(func.count()).where(
        ScheduleRunModel.username == username,
        ScheduleRunModel.trigger.in_((TRIGGER_MANUAL, TRIGGER_RERUN)),
        ScheduleRunModel.created_at > now - _HOUR,
        # A click that was dropped before its run got a lease started nothing.
        or_(ScheduleRunModel.token.is_not(None), ScheduleRunModel.outcome.is_(None)),
    )
    of_schedule = in_account.where(ScheduleRunModel.schedule_id == schedule_id)
    return (session.scalar(in_account) or 0) < RUN_NOW_PER_ACCOUNT and (
        session.scalar(of_schedule) or 0
    ) < RUN_NOW_PER_SCHEDULE


def record_run(
    session: Session, username: str, schedule_id: str, trigger: str, now: datetime, token: str | None = None
) -> ScheduleRunModel:
    """Write down one start, and forget the account's old ones.

    Args:
        session: The open session, with the account locked.
        username: The account.
        schedule_id: The schedule.
        trigger: What started the run.
        now: The current time.
        token: The run's lease, when it has one already.

    Returns:
        The new row.
    """
    session.execute(
        delete(ScheduleRunModel)
        .where(ScheduleRunModel.username == username, ScheduleRunModel.created_at < now - _HISTORY_LIFE)
        .execution_options(synchronize_session=False)
    )
    row = ScheduleRunModel(username=username, schedule_id=schedule_id, trigger=trigger, token=token, created_at=now)
    session.add(row)
    return row


def waiting_run(session: Session, schedule_id: str) -> ScheduleRunModel | None:
    """Load the record of the run that the user started by hand and that has no lease yet.

    Args:
        session: The open session.
        schedule_id: The schedule.

    Returns:
        The record, or ``None``.
    """
    return session.scalars(
        select(ScheduleRunModel)
        .where(
            ScheduleRunModel.schedule_id == schedule_id,
            ScheduleRunModel.trigger == TRIGGER_MANUAL,
            ScheduleRunModel.token.is_(None),
        )
        .order_by(ScheduleRunModel.id.desc())
    ).first()


def run_record(session: Session, token: str) -> ScheduleRunModel | None:
    """Load the history record of a started run.

    Args:
        session: The open session.
        token: The run's lease.

    Returns:
        The record, or ``None``.
    """
    return session.scalars(select(ScheduleRunModel).where(ScheduleRunModel.token == token)).first()


def count_manual(session: Session, username: str, schedule_id: str, trigger: str, now: datetime) -> bool:
    """Count one start by hand, unless the hour has no room for it.

    Args:
        session: The open session, which locks no owner or schedule row after this.
        username: The account.
        schedule_id: The schedule.
        trigger: ``manual`` or ``rerun``.
        now: The current time.

    Returns:
        False at the hourly limit of the schedule or of the account; nothing is counted then.
    """
    lock_account(session, username)
    if not may_run_now(session, username, schedule_id, now):
        return False
    record_run(session, username, schedule_id, trigger, now)
    return True


def missed_too_long(due: datetime, next_slot: Callable[[datetime], datetime | None], now: datetime) -> bool:
    """Tell whether even the latest missed time of a schedule is too old to catch up.

    Args:
        due: The time that waits.
        next_slot: Returns the schedule's first time after a moment, or ``None``.
        now: The current time.

    Returns:
        True when no time of the last seven days waits.
    """
    oldest = now - MISSED_LIFE
    if as_utc(due) >= oldest:
        return False
    later = next_slot(oldest)
    return later is None or later > now


def came_during(due: datetime, ended: datetime) -> bool:
    """Tell whether a time of a schedule came while its previous run still worked, so that it is skipped.

    The end of the run decides, not the later moment when a sweep sees that end.

    Args:
        due: The time that waits.
        ended: When the previous run ended.

    Returns:
        False for a time after the end of the run.
    """
    return as_utc(due) <= as_utc(ended)


def last_sign(lease_until: datetime, length: timedelta) -> datetime:
    """Return when a worker that went away was last seen; its run ended then, not when another worker finds it.

    Args:
        lease_until: The end of the lost lease.
        length: How long the lease lasts after each start and renewal.

    Returns:
        The time of the last start or renewal.
    """
    return as_utc(lease_until) - length


def write_if(session: Session, model: type[Any], row_id: str, *conditions: ColumnElement[bool], **values: Any) -> bool:
    """Write a row only while the conditions hold; of two workers that saw the same row, one succeeds.

    Args:
        session: The open session; the caller commits.
        model: The table.
        row_id: The row.
        *conditions: What the stored row must still be.
        **values: The new column values.

    Returns:
        Whether the row changed.
    """
    change = (
        update(model)
        .where(model.id == row_id, *conditions)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], session.execute(change)).rowcount == 1


def new_lease(length: timedelta, now: datetime) -> dict[str, Any]:
    """Return the column values of a lease that did not start its run yet.

    Args:
        length: How long the lease lasts.
        now: The current time.

    Returns:
        The values, with a new token.
    """
    return {"lease_token": str(uuid4()), "lease_until": now + length, "started_at": None}


def take_lease(
    session: Session,
    model: type[LeaseMixin],
    row_id: str,
    seen_token: str | None,
    length: timedelta,
    now: datetime,
    *conditions: ColumnElement[bool],
) -> str | None:
    """Reserve a row for this worker, or take it over from a worker whose lease ran out.

    Args:
        session: The open session; the caller commits.
        model: The table.
        row_id: The row.
        seen_token: The lease the row had when this worker read it.
        length: How long the new lease lasts.
        now: The current time.
        *conditions: What else must still be as this worker read it.

    Returns:
        The new lease, or ``None`` when another worker was first.
    """
    free, ran_out = model.lease_token.is_(None), (model.lease_token == seen_token, model.lease_until <= now)
    seen = (free,) if seen_token is None else ran_out
    lease = new_lease(length, now)
    return lease["lease_token"] if write_if(session, model, row_id, *seen, *conditions, **lease) else None


def start_lease(
    session: Session,
    model: type[LeaseMixin],
    row_id: str,
    token: str,
    length: timedelta,
    now: datetime,
    *conditions: ColumnElement[bool],
) -> bool:
    """Mark a reserved run as started, right before it can cost money.

    Args:
        session: The open session; the caller commits before the run costs money.
        model: The table.
        row_id: The row.
        token: This worker's lease.
        length: How long the renewed lease lasts.
        now: The current time.
        *conditions: What the kind asks for before its run may start.

    Returns:
        False when the run must not start.
    """
    held = (model.lease_token == token, model.started_at.is_(None))
    return write_if(session, model, row_id, *held, *conditions, started_at=now, lease_until=now + length)


def renew_lease(
    session: Session,
    model: type[LeaseMixin],
    row_id: str,
    token: str,
    length: timedelta,
    now: datetime,
    *conditions: ColumnElement[bool],
) -> bool:
    """Keep the lease of a run that goes on.

    Args:
        session: The open session; the caller commits.
        model: The table.
        row_id: The row.
        token: This worker's lease.
        length: How long the renewed lease lasts.
        now: The current time.
        *conditions: What the kind asks for while its run goes on.

    Returns:
        False when the run must stop.
    """
    return write_if(session, model, row_id, model.lease_token == token, *conditions, lease_until=now + length)


def leased_row(session: Session, model: type[_Row], row_id: str, token: str) -> _Row | None:
    """Load and lock a row while this worker still holds it.

    Args:
        session: The open session.
        model: The table.
        row_id: The row.
        token: This worker's lease.

    Returns:
        The row, or ``None`` when the lease or the row is gone.
    """
    return session.scalars(
        select(model).where(model.id == row_id, model.lease_token == token).with_for_update()
    ).first()


def free_lease(row: LeaseMixin) -> None:
    """Take the lease off a row.

    Args:
        row: The row.
    """
    row.lease_token = None
    row.lease_until = None
    row.started_at = None
