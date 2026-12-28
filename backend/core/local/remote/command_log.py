"""Keep the local log of phone commands, which also makes each command run one time (SKY-1739).

:class:`StoredCommandLog` writes the command id before the work starts, and the
result after it. The database allows one row for an account, a phone and a
command id, so of two calls at one time only one does the work. When the backend
stopped in between, nobody knows the result, and the command does not run again.

A command that a limit refuses is in the log too. So the same id gives the same
refusal later, also when the person raised the limit in between.

The log never holds the text of a message, an answer, terminal input or a file.
So a repeat of a read command gets its code and ids, not the content again. The
hash that finds a changed repeat is keyed: someone who reads the database could
else guess a short body, such as one typed key of a password, from its hash.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, TypeGuard
from uuid import uuid4

from sqlalchemy import ColumnElement, Engine, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...api.errors import DomainError
from ...config import settings
from ...remote_control.pairing import RemoteControlError
from ...remote_control.protocol import ID, RESULT_IDS, WORD, Code, Command, CommandLog, LogEntry, Result
from ...storage.models import RemoteControlCommandModel, RemoteControlPhoneModel

KEEP = timedelta(days=90)
# For each paired phone, and for all phones that are gone together. The relay takes 600 messages a minute of a
# phone at most, so a phone that sends without a stop still finds the last two hours here.
ROWS_MAX = 100_000
DETAIL_MAX = 1024
MESSAGE_MAX = 300
# A look at the number of rows costs more than one command, so only some commands do it.
_TRIM_EVERY = 1000
_RUN_ID = uuid4().hex
_STARTED = time.monotonic()
# From 0, so the first command after each start looks too.
_begun = itertools.count()


def _utc(value: datetime) -> datetime:
    """Give a stored time its zone. SQLite in the tests returns it without one.

    Args:
        value: The stored time.

    Returns:
        The time in UTC.
    """
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _keyed_hash(command_id: str, content_hash: str) -> str:
    """Make what the database keeps of the content of a command.

    Args:
        command_id: The id of the command.
        content_hash: The hash of its content.

    Returns:
        An HMAC with the vault key, which is not in the database. It covers the command id too, so two commands with
        the same content do not look the same.

    Raises:
        DomainError: 503 when there is no vault key.
    """
    if settings.byok_vault_key is None:
        raise DomainError("connectors.vault_not_configured", status=503)
    key = settings.byok_vault_key.get_secret_value().encode()
    text = f"skynet-remote/command-log\0{command_id}\0{content_hash}"
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


def _state(row: RemoteControlCommandModel) -> str:
    """Tell how far a stored command came.

    Args:
        row: The row.

    Returns:
        ``done``, ``running``, or ``unknown`` when the backend stopped before the result.
    """
    if row.finished_at is not None:
        return "done"
    return "running" if row.run_id == _RUN_ID else "unknown"


def _is_id(name: str, value: object) -> TypeGuard[str]:
    """Tell whether a field of a result is an id, and so no text of a chat or a file.

    Args:
        name: The name of the field.
        value: Its value.

    Returns:
        True for a value with the form of an id under a name of :data:`~core.remote_control.protocol.RESULT_IDS`.
    """
    return name in RESULT_IDS and isinstance(value, str) and re.fullmatch(ID["pattern"], value) is not None


class StoredCommandLog(CommandLog):
    """The :class:`~core.remote_control.protocol.CommandLog` of one account, in the local database.

    Give it to :func:`~core.remote_control.protocol.earlier_result` before the limits. Then call :meth:`finish`
    for each command that got ``None`` there, also when a limit refuses it or its work raises: without a result, a
    repeat gets ``in_progress`` until the backend restarts.
    """

    def __init__(self, engine: Engine, username: str) -> None:
        """Keep the account.

        Args:
            engine: The local database.
            username: The local user. Another user never sees these entries.
        """
        self._engine = engine
        self._username = username

    def begin(self, phone_id: str, command: Command) -> bool:
        """Store a command before its work starts. The unique key of the table makes this one step.

        Args:
            phone_id: The phone.
            command: The command, whose signature and time are good.

        Returns:
            ``False`` when the phone used this id before.

        Raises:
            RemoteControlError: ``removed`` when the phone is not paired any more.
            DomainError: 503 when there is no vault key.
        """
        clean_up(self._engine)
        if next(_begun) % _TRIM_EVERY == 0:
            _trim(self._engine)
        try:
            with Session(self._engine) as session, session.begin():
                phone = session.get(RemoteControlPhoneModel, (self._username, phone_id))
                if phone is None:
                    raise RemoteControlError(Code.REMOVED)
                session.add(
                    RemoteControlCommandModel(
                        username=self._username,
                        phone_id=phone_id,
                        command_id=command.command_id,
                        content_hash=_keyed_hash(command.command_id, command.content_hash),
                        phone_name=phone.name,
                        command=command.type,
                        conversation_id=command.chat_id or None,
                        run_id=_RUN_ID,
                        received_at=datetime.now(UTC),
                        expires_at=datetime.fromtimestamp(command.expires_at / 1000, UTC),
                    )
                )
        except IntegrityError:
            return False
        return True

    def finish(
        self,
        phone_id: str,
        command_id: str,
        result: Result,
        detail: Mapping[str, str] | None = None,
        *,
        message_is_fixed: bool = False,
    ) -> None:
        """Store the code, the reason and the ids of a result, also of a refusal. The first result stays.

        The rest of the body is not stored, because it can hold text of a chat or a file.

        Args:
            phone_id: The phone.
            command_id: The id of the command.
            result: The result.
            detail: What only the person at this computer reads in the log, such as ``folder``, ``path``,
                ``branch`` and ``commit``. Never text of a message, an answer, terminal input or a file.
            message_is_fixed: The message of the result is a sentence of the app with no value in it, so the log can
                keep it. Without this, a repeat gets the code and the reason only.
        """
        with Session(self._engine) as session, session.begin():
            session.execute(
                update(RemoteControlCommandModel)
                .where(
                    RemoteControlCommandModel.username == self._username,
                    RemoteControlCommandModel.phone_id == phone_id,
                    RemoteControlCommandModel.command_id == command_id,
                    RemoteControlCommandModel.finished_at.is_(None),
                )
                .values(
                    finished_at=datetime.now(UTC),
                    result=result.code,
                    # A handler gives a short word here. Anything else could be text.
                    reason=result.reason if re.fullmatch(WORD["pattern"], result.reason) else None,
                    message=result.message[:MESSAGE_MAX] or None if message_is_fixed else None,
                    ids={name: value for name, value in result.body.items() if _is_id(name, value)},
                    detail={name: value[:DETAIL_MAX] for name, value in detail.items()} if detail else None,
                )
            )

    def lookup(self, phone_id: str, command_id: str, content_hash: str = "") -> LogEntry | None:
        """Return what the log knows about an id. It writes nothing.

        Args:
            phone_id: The phone that asks. It never gets the entry of another phone.
            command_id: The id of the command.
            content_hash: The hash of the command that has the id now. It is empty when the phone only asks for the
                state.

        Returns:
            The entry, or ``None`` when this phone never used the id. The body of its result has only ids.

        Raises:
            DomainError: 503 when there is a hash to compare and no vault key.
        """
        with Session(self._engine) as session:
            row = session.get(RemoteControlCommandModel, (self._username, phone_id, command_id))
            if row is None:
                return None
            result = (
                Result(Code(row.result), dict(row.ids), row.reason or "", row.message or "") if row.result else None
            )
            same = bool(content_hash) and hmac.compare_digest(row.content_hash, _keyed_hash(command_id, content_hash))
            return LogEntry(same, _state(row), result)


def entries(engine: Engine, username: str, limit: int = 200) -> list[dict[str, Any]]:
    """List the newest commands for the person.

    Args:
        engine: The local database.
        username: The local user.
        limit: The highest count.

    Returns:
        The command id, type, phone, chat, time, state, result and detail of each command, newest first.
    """
    clean_up(engine)
    _trim(engine)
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


def _trim(engine: Engine) -> None:
    """Delete the oldest commands above :data:`ROWS_MAX`, so that no phone can fill the disk.

    A command that is still valid or still runs stays, or its id would work a second time. A clock that jumps does not
    change that: the relay lets some 600 commands a minute through, so the newest :data:`ROWS_MAX` rows hold each
    command of the last hours.

    Args:
        engine: The local database.
    """
    log, phones = RemoteControlCommandModel, RemoteControlPhoneModel
    paired = select(phones.phone_id).where(phones.username == log.username, phones.phone_id == log.phone_id).exists()
    with Session(engine) as session, session.begin():
        each = select(log.username, log.phone_id).where(paired).group_by(log.username, log.phone_id)
        gone = select(log.username).where(~paired).group_by(log.username)
        parts: list[tuple[ColumnElement[bool], ...]] = [
            (log.username == username, log.phone_id == phone_id)
            for username, phone_id in session.execute(each.having(func.count() > ROWS_MAX))
        ]
        parts += [
            (log.username == username, ~paired) for username in session.scalars(gone.having(func.count() > ROWS_MAX))
        ]
        for part in parts:
            times = select(log.received_at).where(*part).order_by(log.received_at.desc())
            newest_old = session.scalar(times.offset(ROWS_MAX).limit(1))
            session.execute(
                delete(log).where(
                    *part,
                    log.received_at <= newest_old,
                    log.expires_at < datetime.now(UTC),
                    or_(log.finished_at.is_not(None), log.run_id != _RUN_ID),
                ),
                execution_options={"synchronize_session": False},
            )
