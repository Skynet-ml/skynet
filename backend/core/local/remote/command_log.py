"""Keep the local log of phone commands, which also makes each command run one time (SKY-1739).

:func:`begin` writes the command id before the work starts, and :func:`finish`
writes the result after it. The database allows one row for a phone and a
command id, so of two calls at one time only one gets a new entry. A later call
gets the first result. When the backend stopped in between, nobody knows the
result, and the command does not run again.

The log never holds the text of a message, an answer, terminal input or a file.
So a repeat of a read command gets its result code, not the content again.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from sqlalchemy import Engine, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...storage.models import RemoteControlCommandModel, RemoteControlPhoneModel

KEEP = timedelta(days=90)
DETAIL_MAX = 1024
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_RUN_ID = uuid4().hex
_STARTED = time.monotonic()

State = Literal["new", "running", "done", "unknown"]


@dataclass(frozen=True)
class Entry:
    """What the log knows of one command.

    ``state`` is ``new`` for the one caller that must do the work, ``running`` while that caller works, ``done``
    with the first result, and ``unknown`` when the backend stopped before the result.
    """

    state: State
    command: str
    result: str | None = None
    ids: dict[str, str] = field(default_factory=dict)


def _utc(value: datetime) -> datetime:
    """Give a stored time its zone. SQLite in the tests returns it without one.

    Args:
        value: The stored time.

    Returns:
        The time in UTC.
    """
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _state(row: RemoteControlCommandModel) -> State:
    """Tell how far a stored command came.

    Args:
        row: The row.

    Returns:
        ``done``, ``running`` or ``unknown``.
    """
    if row.finished_at is not None:
        return "done"
    return "running" if row.run_id == _RUN_ID else "unknown"


def begin(
    engine: Engine,
    username: str,
    *,
    phone_id: str,
    command_id: str,
    command: str,
    conversation_id: str | None,
    expires_at: datetime,
) -> Entry:
    """Write a command before its work starts, also one that the policy then refuses.

    Args:
        engine: The local database.
        username: The local user.
        phone_id: The phone whose signature the caller checked.
        command_id: The id that the phone made for this command.
        command: The name of the command.
        conversation_id: The chat, or ``None``.
        expires_at: The end of the time in which the computer accepts this command. The row stays at least so long.

    Returns:
        The entry. Do the work only when its ``state`` is ``new``.

    Raises:
        ValueError: The command id has another form, or ``expires_at`` has no time zone.
        LookupError: The phone is not paired.
    """
    if not _ID.fullmatch(command_id) or expires_at.tzinfo is None:
        raise ValueError("The command id or its expiry is not valid.")
    clean_up(engine)
    try:
        with Session(engine) as session, session.begin():
            phone = session.get(RemoteControlPhoneModel, (username, phone_id))
            if phone is None:
                raise LookupError("The phone is not paired.")
            session.add(
                RemoteControlCommandModel(
                    phone_id=phone_id,
                    command_id=command_id,
                    username=username,
                    phone_name=phone.name,
                    command=command,
                    conversation_id=conversation_id,
                    run_id=_RUN_ID,
                    received_at=datetime.now(UTC),
                    expires_at=expires_at,
                )
            )
    except IntegrityError:
        with Session(engine) as session:
            row = session.get(RemoteControlCommandModel, (phone_id, command_id))
            if row is None:
                raise
            return Entry(state=_state(row), command=row.command, result=row.result, ids=dict(row.ids))
    return Entry(state="new", command=command)


def finish(
    engine: Engine,
    *,
    phone_id: str,
    command_id: str,
    result: str,
    ids: dict[str, str] | None = None,
    detail: str | None = None,
) -> None:
    """Write the result of a command. The first result stays.

    Args:
        engine: The local database.
        phone_id: The phone.
        command_id: The id of the command.
        result: A short code, such as ``ok`` or ``not_allowed``.
        ids: Ids that a repeat must get again, such as the id of the new chat. Never text.
        detail: What the person reads in the log: a folder, a path, a branch or a commit. Never text of a message,
            an answer, terminal input or a file.

    Raises:
        ValueError: The result or an id is not a short code, for example because it is text.
    """
    kept = ids or {}
    if not all(_ID.fullmatch(value) for value in (result, *kept, *kept.values())):
        raise ValueError("The log keeps only codes and ids.")
    with Session(engine) as session, session.begin():
        session.execute(
            update(RemoteControlCommandModel)
            .where(
                RemoteControlCommandModel.phone_id == phone_id,
                RemoteControlCommandModel.command_id == command_id,
                RemoteControlCommandModel.finished_at.is_(None),
            )
            .values(
                finished_at=datetime.now(UTC),
                result=result,
                ids=kept,
                detail=detail[:DETAIL_MAX] if detail else None,
            )
        )


def entries(engine: Engine, username: str, limit: int = 200) -> list[dict[str, str | None]]:
    """List the newest commands for the person.

    Args:
        engine: The local database.
        username: The local user.
        limit: The highest count.

    Returns:
        The command id, type, phone, chat, time, state, result and detail of each command, newest first.
    """
    clean_up(engine)
    query = (
        select(RemoteControlCommandModel)
        .where(RemoteControlCommandModel.username == username)
        .order_by(RemoteControlCommandModel.received_at.desc())
        .limit(limit)
    )
    with Session(engine) as session:
        return [
            {
                "command_id": row.command_id,
                "command": row.command,
                "phone_id": row.phone_id,
                "phone_name": row.phone_name,
                "conversation_id": row.conversation_id,
                "received_at": _utc(row.received_at).isoformat(),
                "state": _state(row),
                "result": row.result,
                "detail": row.detail,
            }
            for row in session.scalars(query)
        ]


def clean_up(engine: Engine) -> None:
    """Delete the commands that are older than :data:`KEEP`.

    A wrong clock could make a new command look old, and its id would then work a second time after the clock is
    right again. So a row stays while its command is valid, and a row of this process stays until the process
    itself is that old.

    Args:
        engine: The local database.
    """
    now = datetime.now(UTC)
    old = delete(RemoteControlCommandModel).where(
        RemoteControlCommandModel.received_at < now - KEEP, RemoteControlCommandModel.expires_at < now
    )
    if time.monotonic() - _STARTED < KEEP.total_seconds():
        old = old.where(RemoteControlCommandModel.run_id != _RUN_ID)
    with Session(engine) as session, session.begin():
        session.execute(old)
