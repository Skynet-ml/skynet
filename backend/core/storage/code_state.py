"""Store what the scripts of a chat leave behind.

A chat's script machine ends with each turn, and the next turn can run on
another server, so its memory lives in the database. The full text of a
result that was too long for the model lives here too. All of it belongs to
one chat, has a size limit, and ends with the chat or after some days.
"""

from __future__ import annotations

import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..service_gateway.agents.code_mode import MAX_STATE_BYTES, STATE_DAYS, SavedMachine
from .models import AgentCodeStateModel

OUTPUTS_MAX = 10
# The row of the machine; every other row is the text of one result.
_MACHINE = ""


class CodeState:
    """The scripts' state of one chat."""

    def __init__(self, engine: Any, conversation_id: str) -> None:
        """Bind the store to one chat.

        Args:
            engine: The SQLAlchemy engine that holds the chat.
            conversation_id: The chat's id.
        """
        self.engine = engine
        self.conversation_id = conversation_id

    def load(self) -> SavedMachine | None:
        """Read the machine of the chat's last script.

        Returns:
            The machine, without its data when it is too old, or ``None`` when the chat has none.
        """
        with Session(self.engine) as session:
            row = session.get(AgentCodeStateModel, (self.conversation_id, _MACHINE))
            if row is None:
                return None
            saved = row.updated_at
            # SQLite returns the time without its zone.
            saved = saved if saved.tzinfo else saved.replace(tzinfo=UTC)
            fresh = datetime.now(UTC) - saved < timedelta(days=STATE_DAYS)
            return SavedMachine(key=str(row.key), data=row.data if fresh else None)

    def save(self, machine: SavedMachine) -> None:
        """Keep a machine for the chat's next turn, and delete what is too old in any chat.

        Args:
            machine: The machine. Data past the size limit is dropped, and the next turn says so.
        """
        data = machine.data if machine.data is not None and len(machine.data) <= MAX_STATE_BYTES else None
        with Session(self.engine) as session:
            self._put(session, _MACHINE, machine.key, data)
            session.execute(
                delete(AgentCodeStateModel).where(
                    AgentCodeStateModel.updated_at < datetime.now(UTC) - timedelta(days=STATE_DAYS)
                )
            )
            session.commit()

    def write_output(self, name: str, text: str) -> None:
        """Keep the full text of a result, and drop the oldest ones.

        Args:
            name: Its path, as the model reads it.
            text: The text. A text past the size limit keeps its first part.
        """
        data = zlib.compress(text.encode(), 6)
        if len(data) > MAX_STATE_BYTES:
            data = zlib.compress(text.encode()[:MAX_STATE_BYTES].decode(errors="ignore").encode(), 6)
        with Session(self.engine) as session:
            self._put(session, name, "", data)
            session.flush()
            old = session.scalars(
                select(AgentCodeStateModel.name)
                .where(AgentCodeStateModel.conversation_id == self.conversation_id)
                .where(AgentCodeStateModel.name != _MACHINE)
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
            row = session.get(AgentCodeStateModel, (self.conversation_id, name))
            if row is None or row.data is None:
                return None
            return zlib.decompress(row.data).decode()

    def _put(self, session: Session, name: str, key: str, data: bytes | None) -> None:
        """Write one row.

        Args:
            session: The open session.
            name: The row's name.
            key: The build of the machine that wrote the data.
            data: The data.
        """
        session.merge(
            AgentCodeStateModel(
                conversation_id=self.conversation_id, name=name, key=key, data=data, updated_at=datetime.now(UTC)
            )
        )


__all__ = ["OUTPUTS_MAX", "CodeState"]
