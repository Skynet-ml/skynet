"""Tests for the script state of a chat (code mode, SKY-1390)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, create_engine, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from .. import code_state as code_state_module
from ..code_state import OUTPUTS_MAX, CodeState, SavedMachine
from ..models import AgentCodeStateModel, Base


@pytest.fixture
def engine() -> Engine:
    """Build an in-memory database.

    Returns:
        The engine.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return engine


def _make_old(engine: Engine, chat: str) -> None:
    """Move a chat's rows past the time limit.

    Args:
        engine: The database.
        chat: The chat.
    """
    old = datetime.now(UTC) - timedelta(days=code_state_module.STATE_DAYS, minutes=1)
    with Session(engine) as session:
        session.execute(
            update(AgentCodeStateModel).where(AgentCodeStateModel.conversation_id == chat).values(updated_at=old)
        )
        session.commit()


def test_the_machine_belongs_to_one_chat(engine: Engine) -> None:
    """A chat reads its own last machine, and never the machine of another chat.

    Args:
        engine: The database.
    """
    CodeState(engine, "a").save(SavedMachine("k1", b"one"))
    CodeState(engine, "a").save(SavedMachine("k2", b"two"))
    assert CodeState(engine, "a").load() == SavedMachine("k2", b"two")
    assert CodeState(engine, "b").load() is None


def test_a_machine_past_the_size_limit_is_not_stored(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next turn learns that the variables are gone.

    Args:
        engine: The database.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_state_module, "MAX_STATE_BYTES", 3)
    CodeState(engine, "a").save(SavedMachine("k", b"one"))
    CodeState(engine, "a").save(SavedMachine("k", b"four"))
    assert CodeState(engine, "a").load() == SavedMachine("k", None)


def test_old_state_ends(engine: Engine) -> None:
    """An old machine does not come back, and the next save of any chat deletes old rows.

    Args:
        engine: The database.
    """
    CodeState(engine, "a").save(SavedMachine("k", b"one"))
    CodeState(engine, "a").write_output("code-output/1.txt", "text")
    _make_old(engine, "a")
    assert CodeState(engine, "a").load() == SavedMachine("k", None)
    CodeState(engine, "b").save(SavedMachine("k", b"two"))
    with Session(engine) as session:
        assert session.scalars(select(AgentCodeStateModel.conversation_id)).all() == ["b"]


def test_a_chat_keeps_its_last_outputs(engine: Engine) -> None:
    """The text comes back whole, only in its chat, and the oldest texts leave.

    Args:
        engine: The database.
    """
    state = CodeState(engine, "a")
    state.save(SavedMachine("k", b"one"))
    for number in range(OUTPUTS_MAX + 2):
        state.write_output(f"code-output/{number}.txt", f"שלום {number}")
    assert state.read_output("code-output/0.txt") is None
    assert state.read_output("code-output/2.txt") == "שלום 2"
    assert state.read_output(f"code-output/{OUTPUTS_MAX + 1}.txt") == f"שלום {OUTPUTS_MAX + 1}"
    assert CodeState(engine, "b").read_output("code-output/2.txt") is None
    assert state.read_output("") is None
    assert state.load() == SavedMachine("k", b"one")
