"""Store what the scripts of a chat leave behind.

A chat's script machine ends with each turn, and the next turn can run on
another server, so its memory lives in the database. The full text of a
result that was too long for the model lives here too. All of it belongs to
one chat and its owner, has a size limit, and ends with the chat, with a change
of the owner, or after some days.
"""

from __future__ import annotations

import logging
import zlib
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import CursorResult, Table, bindparam, delete, func, select, tuple_, update
from sqlalchemy.orm import Session

from ..service_gateway.agents.code_mode import (
    CODE_ROW_KIND,
    MAX_STATE_BYTES,
    RUN_CODE_TOOL,
    STATE_DAYS,
    LoadedMachine,
    SavedMachine,
)
from ..service_gateway.agents.code_mode_text import REPORTED_CALLS, counted, json_line
from .artifacts import make_storable
from .models import AgentCodeCallModel, AgentCodeStateModel, AgentConversationModel, AgentMessageModel

logger = logging.getLogger(__name__)

OUTPUTS_MAX = 10
# The state of a recorded call until its end is known.
STARTED = "started"
# The rows that a chat shows of a script whose turn was lost.
LOST_ROWS = 100
# The row of the machine; every other row is a mark (``unsaved``) or the text of one result.
_MACHINE = ""
_STATE_TEXT = {"unsure": "may have taken effect", "skipped": "did not run", "ok": "done", "error": "failed"}
_CUT = "\n[The rest was not kept: the text is too long.]"


class CodeState:
    """The scripts' state of one chat, for the user who owns it."""

    def __init__(self, engine: Any, conversation_id: str, username: str) -> None:
        """Bind the store to one chat and the user whose turn runs.

        Args:
            engine: The SQLAlchemy engine that holds the chat.
            conversation_id: The chat's id.
            username: The user whose turn runs. When the chat gets another owner, the store reads and writes nothing.
        """
        self.engine = engine
        self.conversation_id = conversation_id
        self.username = username

    def begin(self, turn: str, *, ran_before: bool = False) -> LoadedMachine:
        """Make a turn the only one that may write the machine, and read the machine of the turns before it.

        Args:
            turn: The id of the turn that starts.
            ran_before: Whether the chat's history has a script. A chat with no row then lost its machine,
                for example with a new owner; else it has no variables yet.

        Returns:
            What the earlier turns left. A machine that is too old comes without its data.
        """
        now = datetime.now(UTC)
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return LoadedMachine()
            # The write comes first: SQLite has no row lock, and its write lock keeps other turns out until the commit.
            if not self._write_machine(session, turn=turn):
                data = None if ran_before else b""
                session.add(
                    AgentCodeStateModel(
                        conversation_id=self.conversation_id, name=_MACHINE, data=data, turn=turn, updated_at=now
                    )
                )
                session.flush()
            row = session.get_one(AgentCodeStateModel, (self.conversation_id, _MACHINE))
            # SQLite returns the time without its zone.
            saved = row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=UTC)
            if now - saved >= timedelta(days=STATE_DAYS):
                # A new time, so that the clean-up of another chat does not delete the row under this turn.
                row.updated_at = now
                if row.data:
                    row.data = None
            machine = None if row.key is None and row.data is None else SavedMachine(key=row.key or "", data=row.data)
            marks = session.scalars(
                select(AgentCodeStateModel.name)
                .where(AgentCodeStateModel.conversation_id == self.conversation_id)
                .where(AgentCodeStateModel.unsaved)
            )
            loaded = LoadedMachine(machine, unsaved=tuple(marks))
            session.commit()
            return loaded

    def mark_unsaved(self, turn: str) -> bool:
        """Mark that a script of the turn is about to change the variables, also when a newer turn started.

        Whoever loads the mark never needs to know whether its turn still runs: that load took the machine
        from the turn, so the turn cannot save its change any more.

        Args:
            turn: The turn's id.

        Returns:
            ``False`` when a newer turn started, so that this one cannot save. A chat that left the user
            keeps nothing for any turn, and its next script says so.
        """
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return True
            now = datetime.now(UTC)
            can_save = self._write_machine(session, turn, updated_at=now)
            session.add(_new_mark(self.conversation_id, turn))
            session.commit()
            return can_save

    def save(
        self, turn: str, machine: SavedMachine | None, *, unsaved: bool = False, told: Collection[str] = ()
    ) -> None:
        """End a turn: keep its machine, unless a newer turn started, and delete what is too old in any chat.

        Args:
            turn: The turn's id. The caller writes no mark of the turn after this.
            machine: The machine, or ``None`` when the turn has no change that the model still counts on. Data
                past the size limit is dropped, and the next turn says so.
            unsaved: Whether the next turn must tell the model that variables can be missing or old.
            told: The marks of earlier scripts and history cuts that the model knows of now.
        """
        values: dict[str, Any] = {"turn": None}
        if machine is not None:
            data = machine.data if machine.data is not None and len(machine.data) <= MAX_STATE_BYTES else None
            values |= {"key": machine.key, "data": data, "updated_at": datetime.now(UTC)}
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return
            saved = self._write_machine(session, turn, **values)
            done = AgentCodeStateModel.name.in_(told)
            if not unsaved and (saved or machine is None):
                done |= AgentCodeStateModel.turn == turn
            session.execute(
                delete(AgentCodeStateModel)
                .where(AgentCodeStateModel.conversation_id == self.conversation_id)
                .where(AgentCodeStateModel.unsaved)
                .where(done)
            )
            session.commit()
            # Apart from the write above, and only rows that no other save holds, so two saves cannot block each other.
            # A row with empty data stays: without it, the next turn says that variables are gone.
            old = (
                select(AgentCodeStateModel.conversation_id, AgentCodeStateModel.name)
                .where(AgentCodeStateModel.updated_at < datetime.now(UTC) - timedelta(days=STATE_DAYS))
                .where(AgentCodeStateModel.data.is_distinct_from(b""))
                .with_for_update(skip_locked=True)
            )
            session.execute(
                delete(AgentCodeStateModel).where(
                    tuple_(AgentCodeStateModel.conversation_id, AgentCodeStateModel.name).in_(old)
                )
            )
            session.commit()

    def _write_machine(self, session: Session, owner: str | None = None, /, **values: Any) -> bool:
        """Change the machine's row in one statement, so that no other turn can come between the check and the write.

        Args:
            session: The open session.
            owner: The turn that must still be the newest one, or ``None`` for any.
            **values: The new values of the row's columns.

        Returns:
            Whether the row was there, and was the owner's.
        """
        write = (
            update(AgentCodeStateModel)
            .where(AgentCodeStateModel.conversation_id == self.conversation_id)
            .where(AgentCodeStateModel.name == _MACHINE)
        )
        if owner is not None:
            write = write.where(AgentCodeStateModel.turn == owner)
        return cast(CursorResult[Any], session.execute(write.values(**values))).rowcount == 1

    def write_output(self, name: str, text: str) -> bool:
        """Keep the full text of a result, and drop the oldest ones.

        Args:
            name: Its path, as the model reads it.
            text: The text. A text past the size limit keeps its first part.

        Returns:
            Whether the text was stored. A chat that left the user stores nothing.
        """
        # The limit counts the text itself: compressed, a huge text of one repeated letter is tiny.
        raw = text.encode(errors="replace")
        if len(raw) > MAX_STATE_BYTES:
            raw = raw[: MAX_STATE_BYTES - len(_CUT)].decode(errors="ignore").encode() + _CUT.encode()
        data = zlib.compress(raw, 6)
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return False
            self._put(session, name, "", data)
            session.flush()
            old = session.scalars(
                select(AgentCodeStateModel.name)
                .where(AgentCodeStateModel.conversation_id == self.conversation_id)
                .where(AgentCodeStateModel.name != _MACHINE)
                .where(~AgentCodeStateModel.unsaved)
                .order_by(AgentCodeStateModel.updated_at.desc())
                .offset(OUTPUTS_MAX)
            ).all()
            if old:
                session.execute(
                    delete(AgentCodeStateModel)
                    .where(AgentCodeStateModel.conversation_id == self.conversation_id)
                    .where(AgentCodeStateModel.name.in_(old))
                )
            session.commit()
            return True

    def read_output(self, name: str) -> str | None:
        """Read the full text of a result.

        Args:
            name: Its path.

        Returns:
            The text, or ``None`` when the chat does not have it.
        """
        if name == _MACHINE:
            return None
        with Session(self.engine) as session:
            row = self._get(session, name)
            if row is None or row.data is None or row.unsaved:
                return None
            data = row.data
        try:
            # Bounded, also for a row that an older version or a fault wrote.
            return zlib.decompressobj().decompress(data, MAX_STATE_BYTES).decode(errors="ignore")
        except zlib.error:
            logger.warning("A stored script output of chat %s cannot be read", self.conversation_id)
            return None

    def record(self, run: str, title: str, started: tuple[int, str, dict[str, Any]], ended: dict[int, str]) -> None:
        """Store a call that can change something before it runs, and the ends since the last record.

        Args:
            run: The script's id.
            title: What the script does.
            started: The call's place in the script, its tool and its short arguments.
            ended: The end state of earlier calls, by their place.
        """
        seq, tool, arguments = started
        # The turn's row copies these to JSONB, which refuses a NUL and a lone surrogate.
        title, tool, arguments = make_storable([title, tool, arguments])
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return
            session.add(
                AgentCodeCallModel(
                    conversation_id=self.conversation_id,
                    run_id=run,
                    seq=seq,
                    title=title[:200],
                    tool=tool[:200],
                    arguments=arguments,
                    status=STARTED,
                    created_at=datetime.now(UTC),
                )
            )
            self._put_ends(session, run, ended)
            session.commit()

    def record_ends(self, run: str, ended: dict[int, str]) -> None:
        """Store how calls ended.

        Args:
            run: The script's id.
            ended: The end state of the calls, by their place.
        """
        with Session(self.engine) as session:
            self._put_ends(session, run, ended)
            session.commit()

    def _put_ends(self, session: Session, run: str, ended: dict[int, str]) -> None:
        """Write the ends of calls that the journal still has.

        Args:
            session: The open session.
            run: The script's id.
            ended: The end state of the calls, by their place.
        """
        if ended:
            calls = cast(Table, AgentCodeCallModel.__table__)
            session.connection().execute(
                update(calls)
                .where(calls.c.conversation_id == self.conversation_id)
                .where(calls.c.run_id == run)
                .where(calls.c.seq == bindparam("place"))
                .values(status=bindparam("state")),
                [{"place": place, "state": state} for place, state in ended.items()],
            )

    def _get(self, session: Session, name: str) -> AgentCodeStateModel | None:
        """Read one row while the user still owns the chat.

        Args:
            session: The open session.
            name: The row's name.

        Returns:
            The row, or ``None`` when it is not there or the chat has another owner.
        """
        return session.scalar(
            select(AgentCodeStateModel)
            .join(AgentConversationModel, AgentConversationModel.id == AgentCodeStateModel.conversation_id)
            .where(AgentCodeStateModel.conversation_id == self.conversation_id)
            .where(AgentCodeStateModel.name == name)
            .where(AgentConversationModel.username == self.username)
        )

    def _lock_chat(self, session: Session) -> bool:
        """Hold the chat's row until the commit, as a transfer does, so that its owner cannot change before the write.

        Args:
            session: The open session.

        Returns:
            Whether the chat is there and still belongs to the user. If not, nothing may be written.
        """
        owner = session.scalar(
            select(AgentConversationModel.username)
            .where(AgentConversationModel.id == self.conversation_id)
            .with_for_update(key_share=True)
        )
        return owner == self.username

    def _put(self, session: Session, name: str, key: str, data: bytes | None) -> None:
        """Write one row.

        Args:
            session: The open session.
            name: The row's name.
            key: The row's key; a text has an empty one.
            data: The data.
        """
        # Locked first, so that the clean-up of another save cannot delete the row under this write.
        session.get(AgentCodeStateModel, (self.conversation_id, name), with_for_update=True)
        session.merge(
            AgentCodeStateModel(
                conversation_id=self.conversation_id, name=name, key=key, data=data, updated_at=datetime.now(UTC)
            )
        )


def _new_mark(conversation_id: str, turn: str | None) -> AgentCodeStateModel:
    """Make the row that says that the variables can be missing or old.

    Args:
        conversation_id: The chat's id.
        turn: The turn whose script changes them, or ``None`` when no save can make them right.

    Returns:
        The row.
    """
    # Empty data, so that the clean-up of old rows leaves the mark.
    return AgentCodeStateModel(
        conversation_id=conversation_id, name=f"unsaved/{uuid4().hex}", data=b"", turn=turn, unsaved=True
    )


def mark_rewound(session: Session, conversation_id: str) -> None:
    """Mark that the chat's history was cut, while the variables stay as the deleted turns left them.

    A deleted turn can also be the one that read an earlier note. The mark is stored with the cut, so it
    stays until a script's result tells the model, also when the turn that cuts stops first.

    Args:
        session: The open session, which holds the chat's row. The caller commits.
        conversation_id: The chat's id.
    """
    # Only the name: the machine's data can be large.
    machine = (
        select(AgentCodeStateModel.name)
        .where(AgentCodeStateModel.conversation_id == conversation_id)
        .where(AgentCodeStateModel.name == _MACHINE)
    )
    if session.scalar(machine) is not None:
        session.add(_new_mark(conversation_id, None))


def _take_calls(
    session: Session, conversation_id: str, runs_wanted: list[str] | None = None
) -> dict[str, list[AgentCodeCallModel]]:
    """Read and delete the recorded calls of a chat.

    Args:
        session: The open session. Its commit also stores what the caller makes of the calls.
        conversation_id: The chat's id.
        runs_wanted: The scripts to take, or ``None`` for all of them.

    Returns:
        The calls of each script, in their order.
    """
    runs: dict[str, list[AgentCodeCallModel]] = {}
    chosen = AgentCodeCallModel.conversation_id == conversation_id
    if runs_wanted is not None:
        chosen &= AgentCodeCallModel.run_id.in_(runs_wanted)
    for call in session.scalars(
        select(AgentCodeCallModel)
        .where(chosen)
        .order_by(AgentCodeCallModel.created_at, AgentCodeCallModel.seq)
        .with_for_update()
    ).all():
        runs.setdefault(call.run_id, []).append(call)
        session.expunge(call)
    if runs:
        session.execute(delete(AgentCodeCallModel).where(chosen))
    return runs


def _record(calls: list[AgentCodeCallModel]) -> list[list[Any]]:
    """Make the stored record of a script's changes.

    Args:
        calls: The calls.

    Returns:
        ``[tool, arguments, state]`` for each call. ``unsure`` means that the call may have taken effect.
    """
    return [[call.tool, call.arguments, "unsure" if call.status == STARTED else call.status] for call in calls]


def _lost_text(record: list[list[Any]], *, of_subagent: bool = False) -> str:
    """Tell the model what a script changed that gave no output.

    The words do not say what cut the script off, because no caller knows it:
    a stop, a lost connection or the end of the app.

    Args:
        record: The script's changes, as :func:`_record` makes them.
        of_subagent: Whether the script is known to belong to a subagent.

    Returns:
        The text, with the last changes.
    """
    lines = [
        f"{tool} {_STATE_TEXT.get(state, state)}: {json_line(arguments)}"
        for tool, arguments, state in record[-REPORTED_CALLS:]
    ]
    return (
        f"This script{' of a subagent' if of_subagent else ''} was cut off before it ended. "
        f"{'Check this change before you repeat it.' if len(record) == 1 else 'Check these changes before you repeat one.'} "
        f"The script made {counted(len(record), 'call', 'calls')} that can change something"
        f"{f'. The last {len(lines)}' if len(record) > len(lines) else ''}:\n" + "\n".join(lines)
    )


def fold_calls(session: Session, conversation_id: str, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Move the recorded calls of a turn into the turn's stored rows.

    A script whose changes all have a row needs no record. The others get
    ``outcome.record`` with every change, also those that have a row.

    Only the script itself knows how many calls it made, because a read
    without a row leaves no trace. So a script that gave no outcome gets no
    ``outcome.calls``, here and in :func:`_lost_rows`.

    Args:
        session: The session that stores the turn.
        conversation_id: The chat's id.
        tool_calls: The turn's rows.

    Returns:
        The rows to store.
    """
    # Another turn of the chat can still run, so only the scripts of this one are taken.
    scripts = [str(row.get("id")) for row in tool_calls if row.get("tool") == RUN_CODE_TOOL]
    runs = _take_calls(session, conversation_id, scripts) if scripts else {}
    if not runs:
        return tool_calls
    rows: list[dict[str, Any]] = []
    for row in tool_calls:
        calls = runs.pop(str(row.get("id")), None)
        payload = row.get("payload") or {}
        outcome = payload.get("outcome") or {}
        # A script that the turn's end cut off gave no outcome, so it always gets the record.
        if calls and (not outcome or (outcome.get("more") or {}).get("changes")):
            if not outcome:
                # The record holds only changes, so its tool names tell the change rows from the read rows.
                changes = {call.tool for call in calls}
                shown = sum(
                    r.get("tool") in changes and (r.get("payload") or {}).get("parentId") == row.get("id")
                    for r in tool_calls
                )
                hidden = max(0, len(calls) - shown)
                outcome = {"more": {"changes": hidden}} if hidden else {}
                if hidden and payload.get("result") is None:
                    text = _lost_text(_record(calls), of_subagent=bool(payload.get("parentId")))
                    payload = {**payload, "result": text}
            outcome = {"state": "stopped", **outcome, "record": _record(calls)}
            row = {**row, "payload": {**payload, "outcome": outcome}}
        rows.append(row)
    return rows


def _lost_rows(run: str, calls: list[AgentCodeCallModel]) -> list[dict[str, Any]]:
    """Make the rows of a script that ended with the app or the worker.

    Args:
        run: The script's id.
        calls: Its recorded calls.

    Returns:
        The script's row and the rows of its last calls.
    """
    parent = f"{run}:lost"
    record = _record(calls)
    shown = calls[-LOST_ROWS:]
    times = [
        int((c.created_at if c.created_at.tzinfo else c.created_at.replace(tzinfo=UTC)).timestamp() * 1000)
        for c in shown
    ]
    outcome: dict[str, Any] = {"state": "stopped"}
    if len(calls) > len(shown):
        outcome |= {"more": {"changes": len(calls) - len(shown)}, "record": record}
    rows = [
        {
            "id": parent,
            "tool": RUN_CODE_TOOL,
            "reason": calls[0].title,
            "status": "done",
            "startedAt": times[0],
            "endedAt": times[-1],
            "payload": {
                "arguments": {"description": calls[0].title},
                "kind": CODE_ROW_KIND,
                "stopped": True,
                "result": _lost_text(record),
                "outcome": outcome,
            },
        }
    ]
    for call, (tool, arguments, state), at in zip(shown, record[-LOST_ROWS:], times, strict=True):
        rows.append(
            {
                "id": f"{parent}:{call.seq}",
                "tool": tool,
                "reason": "",
                "status": "done" if state in ("ok", "unsure") else "error",
                "startedAt": at,
                "endedAt": at,
                "payload": {
                    "arguments": arguments,
                    "parentId": parent,
                    **({"stopped": True} if state == "unsure" else {}),
                },
            }
        )
    return rows


def restore_lost_calls(
    session: Session, conversation_id: str, work_runs: Callable[[], bool] = lambda: False
) -> bool:
    """Put the changes of a turn that was never stored into the chat's history.

    An app or a worker can stop in the middle of a turn. The caller holds the
    chat's row or checked that no turn of the chat runs.

    Args:
        session: The open session. The caller commits.
        conversation_id: The chat's id.
        work_runs: Tells whether a subagent of an earlier turn still works. Its scripts are not lost, and
            a later call restores the others.

    Returns:
        Whether there was something to restore.
    """
    last = session.scalar(
        select(func.max(AgentCodeCallModel.created_at)).where(AgentCodeCallModel.conversation_id == conversation_id)
    )
    if last is None or work_runs():
        return False
    rows = [row for run, calls in _take_calls(session, conversation_id).items() for row in _lost_rows(run, calls)]
    # Another reader can restore them first.
    if rows:
        session.add(
            AgentMessageModel(
                conversation_id=conversation_id, role="assistant", content="", tool_calls=rows, created_at=last
            )
        )
    return bool(rows)


__all__ = ["OUTPUTS_MAX", "CodeState", "fold_calls", "mark_rewound", "restore_lost_calls"]
