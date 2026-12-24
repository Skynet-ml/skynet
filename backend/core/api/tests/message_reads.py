"""Records how a block of code reads chat messages, because SQLite drops ``FOR UPDATE`` from its SQL."""

from __future__ import annotations

import contextlib
from collections.abc import Generator

from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session

from ...storage.models import AgentMessageModel


@contextlib.contextmanager
def message_reads() -> Generator[list[tuple[bool, bool]]]:
    """Record each read of chat messages.

    Yields:
        One pair for each read: whether it locks the rows, and whether it replaces loaded values.
    """
    reads: list[tuple[bool, bool]] = []

    def record(state: ORMExecuteState) -> None:
        """Add one read of chat messages.

        Args:
            state: The statement that the session is about to run.
        """
        mapper = state.bind_mapper
        if state.is_select and not state.is_column_load and mapper and mapper.class_ is AgentMessageModel:
            locks = getattr(state.statement, "_for_update_arg", None) is not None
            reads.append((locks, bool(getattr(state.load_options, "_populate_existing", False))))

    event.listen(Session, "do_orm_execute", record)
    try:
        yield reads
    finally:
        event.remove(Session, "do_orm_execute", record)
