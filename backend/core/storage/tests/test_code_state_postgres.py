"""Tests for the script state of a chat against the row locks and JSONB of a real, disposable PostgreSQL."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, func, select, text, update
from sqlalchemy.orm import Session

from ...api.routers import generalist_agent as agent_mod
from ...config import app_env
from ..code_state import CodeState, SavedMachine, mark_rewound
from ..models import (
    AgentCodeCallModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentMessageModel,
    Base,
    ChatScheduleModel,
)

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Build a schema of its own with two chats of one user.

    Args:
        monkeypatch: Stops the embedding of a stored turn.

    Yields:
        The engine.
    """
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_args, **_kwargs: None)
    schema = f"code_state_test_{uuid4().hex}"
    admin = create_engine(str(TEST_DB_URL))
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(str(TEST_DB_URL), connect_args={"options": f"-csearch_path={schema}"})
    models = (AgentConversationModel, AgentMessageModel, AgentCodeStateModel, AgentCodeCallModel, ChatScheduleModel)
    try:
        Base.metadata.create_all(engine, tables=[Base.metadata.tables[model.__tablename__] for model in models])
        with Session(engine) as session:
            session.add_all(AgentConversationModel(id=chat, username="alice", title="t") for chat in ("a", "b"))
            session.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _save(state: CodeState, machine: SavedMachine) -> None:
    """Run a turn that leaves a machine.

    Args:
        state: The chat's store.
        machine: The machine.
    """
    turn = uuid4().hex
    state.begin(turn)
    state.save(turn, machine)


def _save_old_machines(engine: Engine) -> None:
    """Give both chats a machine that is past the time limit.

    Args:
        engine: The database.
    """
    for chat in ("a", "b"):
        _save(CodeState(engine, chat, "alice"), SavedMachine("k", b"x"))
    with Session(engine) as session:
        session.execute(update(AgentCodeStateModel).values(updated_at=datetime.now(UTC) - timedelta(days=9)))
        session.commit()


@pytest.mark.parametrize("bad", ["a\ud83d", "a\x00b"])
def test_the_journal_never_blocks_the_next_turn(database: Engine, bad: str) -> None:
    """The next turn moves the journal to JSONB, also when a script used text that JSONB refuses.

    Args:
        database: The database.
        bad: The text.
    """
    CodeState(database, "a", "alice").record("r", bad, (0, "w", {"p": bad, bad: "x"}), {})
    agent_mod._turn_owner(SimpleNamespace(engine=database), "a", "alice", False)
    with Session(database) as session:
        assert session.scalar(select(func.count()).select_from(AgentMessageModel)) == 1
        assert session.scalar(select(func.count()).select_from(AgentCodeCallModel)) == 0


def test_a_save_does_not_wait_for_another_chat(database: Engine) -> None:
    """The clean-up of old rows leaves a row that another chat's save holds.

    Args:
        database: The database.
    """
    _save_old_machines(database)
    save = threading.Thread(target=_save, args=(CodeState(database, "a", "alice"), SavedMachine("k", b"y")))
    with Session(database) as other:
        other.execute(update(AgentCodeStateModel).where(AgentCodeStateModel.conversation_id == "b").values(key="z"))
        save.start()
        save.join(3)
        waited = save.is_alive()
        other.rollback()
    save.join()
    assert not waited


def test_two_saves_at_once_both_end(database: Engine) -> None:
    """Two chats whose old rows end at the same time do not block each other, and both keep their machine.

    Args:
        database: The database.
    """
    errors: list[Exception] = []

    def save(chat: str, together: threading.Barrier) -> None:
        """Save one chat's machine at the same time as the other.

        Args:
            chat: The chat.
            together: Starts both saves.
        """
        together.wait()
        try:
            _save(CodeState(database, chat, "alice"), SavedMachine("k", b"x" * 100_000))
        except Exception as error:
            errors.append(error)

    for _ in range(25):
        _save_old_machines(database)
        together = threading.Barrier(2)
        threads = [threading.Thread(target=save, args=(chat, together)) for chat in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        with Session(database) as session:
            assert session.scalar(select(func.count()).select_from(AgentCodeStateModel)) == 2


def test_a_save_waits_for_a_transfer_and_then_writes_nothing(database: Engine) -> None:
    """The chat gets another owner while a script ends: its variables do not go to the new owner.

    Args:
        database: The database.
    """
    save = threading.Thread(target=_save, args=(CodeState(database, "a", "alice"), SavedMachine("k", b"x")))
    with Session(database) as transfer:
        transfer.execute(update(AgentConversationModel).where(AgentConversationModel.id == "a").values(username="bob"))
        save.start()
        save.join(1)
        waited = save.is_alive()
        transfer.commit()
    save.join()
    assert waited
    with Session(database) as session:
        assert session.scalar(select(func.count()).select_from(AgentCodeStateModel)) == 0


def test_a_save_that_waits_for_a_newer_turn_writes_nothing(database: Engine) -> None:
    """The check and the write are one statement, so it reads the row again after the wait.

    Args:
        database: The database.
    """
    state = CodeState(database, "a", "alice")
    state.begin("old")
    save = threading.Thread(target=state.save, args=("old", SavedMachine("k", b"old")))
    with Session(database) as newer:
        newer.execute(update(AgentCodeStateModel).values(turn="new"))
        save.start()
        save.join(1)
        waited = save.is_alive()
        newer.commit()
    save.join()
    assert waited
    state.save("new", SavedMachine("k", b"new"))
    assert state.begin("last").machine == SavedMachine("k", b"new")


def test_a_mark_that_waits_for_a_newer_turn_is_still_written(database: Engine) -> None:
    """The newer turn did not see the mark, so the turn after it tells the model, and only once.

    Args:
        database: The database.
    """
    state, answers = CodeState(database, "a", "alice"), []
    state.begin("old")
    mark = threading.Thread(target=lambda: answers.append(state.mark_unsaved("old")))
    with Session(database) as newer:
        newer.execute(update(AgentCodeStateModel).values(turn="new"))
        mark.start()
        mark.join(1)
        waited = mark.is_alive()
        newer.commit()
    mark.join()
    assert (waited, answers) == (True, [False])
    state.save("new", SavedMachine("k", b"new"))
    loaded = state.begin("told")
    assert (loaded.machine, len(loaded.unsaved)) == (SavedMachine("k", b"new"), 1)
    state.save("told", None, told=loaded.unsaved)
    assert not state.begin("last").unsaved


def test_a_cut_marks_only_a_chat_with_a_machine(database: Engine) -> None:
    """The mark stays after the save of a turn that did not read it, and goes when the model knows of it.

    Args:
        database: The database.
    """
    state = CodeState(database, "a", "alice")
    state.begin("old")
    with Session(database) as session:
        for chat in ("a", "b"):
            mark_rewound(session, chat)
        session.commit()
        marked = select(AgentCodeStateModel.conversation_id).where(AgentCodeStateModel.unsaved)
        assert session.scalars(marked).all() == ["a"]
    state.save("old", SavedMachine("k", b"x"))
    loaded = state.begin("told")
    assert (loaded.machine, len(loaded.unsaved)) == (SavedMachine("k", b"x"), 1)
    state.save("told", None, told=loaded.unsaved)
    assert not state.begin("last").unsaved
