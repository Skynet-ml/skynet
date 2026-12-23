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

This module does not know what a schedule runs. Each kind passes the conditions
under which its own run may start, and applies the result to its own row.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, TypeVar, cast
from uuid import uuid4

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from ..storage.models import LeaseMixin

_Row = TypeVar("_Row", bound=LeaseMixin)

ACTIVE = "active"
PAUSED = "paused"
ENDED = "ended"

MAX_FAILURES = 3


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
    token = str(uuid4())
    free, ran_out = model.lease_token.is_(None), (model.lease_token == seen_token, model.lease_until <= now)
    seen = (free,) if seen_token is None else ran_out
    values = {"lease_token": token, "lease_until": now + length, "started_at": None}
    return token if write_if(session, model, row_id, *seen, *conditions, **values) else None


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
