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
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..service_gateway.agents.code_mode import MAX_STATE_BYTES, STATE_DAYS, SavedMachine
from .models import AgentCodeStateModel, AgentConversationModel

logger = logging.getLogger(__name__)

OUTPUTS_MAX = 10
# The row of the machine; every other row is the text of one result.
_MACHINE = ""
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

    def load(self) -> SavedMachine | None:
        """Read the machine of the chat's last script.

        Returns:
            The machine, without its data when it is too old, or ``None`` when the chat has none.
        """
        with Session(self.engine) as session:
            row = self._get(session, _MACHINE)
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
            if not self._lock_chat(session):
                return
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
        # The limit counts the text itself: compressed, a huge text of one repeated letter is tiny.
        raw = text.encode()
        if len(raw) > MAX_STATE_BYTES:
            raw = raw[: MAX_STATE_BYTES - len(_CUT)].decode(errors="ignore").encode() + _CUT.encode()
        data = zlib.compress(raw, 6)
        with Session(self.engine) as session:
            if not self._lock_chat(session):
                return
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
            row = self._get(session, name)
            if row is None or row.data is None:
                return None
            data = row.data
        try:
            # Bounded, also for a row that an older version or a fault wrote.
            return zlib.decompressobj().decompress(data, MAX_STATE_BYTES).decode(errors="ignore")
        except zlib.error:
            logger.warning("A stored script output of chat %s cannot be read", self.conversation_id)
            return None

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
            key: The build of the machine that wrote the data.
            data: The data.
        """
        session.merge(
            AgentCodeStateModel(
                conversation_id=self.conversation_id, name=name, key=key, data=data, updated_at=datetime.now(UTC)
            )
        )


__all__ = ["OUTPUTS_MAX", "CodeState"]
