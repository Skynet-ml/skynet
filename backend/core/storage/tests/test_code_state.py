"""Tests for the script state of a chat (code mode, SKY-1390)."""

from __future__ import annotations

import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, delete, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from .. import code_state as code_state_module
from ..code_state import OUTPUTS_MAX, CodeState, LoadedMachine, SavedMachine, fold_calls, restore_lost_calls
from ..models import (
    AgentCodeCallModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentMessageModel,
    Base,
)


@pytest.fixture
def engine() -> Engine:
    """Build an in-memory database with two chats of one user.

    Returns:
        The engine.
    """
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(AgentConversationModel(id=chat, username="alice", title="t") for chat in ("a", "b"))
        session.commit()
    return engine


def _change(seq: int) -> AgentCodeCallModel:
    """Build the journal entry of one change of the script ``r``.

    Args:
        seq: The number of the change.

    Returns:
        The entry.
    """
    return AgentCodeCallModel(
        conversation_id="a",
        run_id="r",
        seq=seq,
        title="t",
        tool="write_workspace_file",
        arguments={"path": str(seq)},
        status="ok",
        created_at=datetime.now(UTC),
    )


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


def _save(state: CodeState, machine: SavedMachine) -> None:
    """Run a turn that leaves a machine.

    Args:
        state: The chat's store.
        machine: The machine.
    """
    state.begin("turn")
    assert state.mark_unsaved("turn")
    state.save("turn", machine)


def _load(state: CodeState) -> SavedMachine | None:
    """Read the machine as the next turn does.

    Args:
        state: The chat's store.

    Returns:
        The machine.
    """
    loaded = state.begin("next", ran_before=True)
    assert not loaded.unsaved
    return loaded.machine


def test_the_machine_belongs_to_one_chat(engine: Engine) -> None:
    """A chat reads its own last machine, and never the machine of another chat.

    Args:
        engine: The database.
    """
    _save(CodeState(engine, "a", "alice"), SavedMachine("k1", b"one"))
    _save(CodeState(engine, "a", "alice"), SavedMachine("k2", b"two"))
    assert _load(CodeState(engine, "a", "alice")) == SavedMachine("k2", b"two")
    assert _load(CodeState(engine, "b", "alice")) is None


def test_a_machine_past_the_size_limit_is_not_stored(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next turn learns that the variables are gone.

    Args:
        engine: The database.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_state_module, "MAX_STATE_BYTES", 3)
    _save(CodeState(engine, "a", "alice"), SavedMachine("k", b"one"))
    _save(CodeState(engine, "a", "alice"), SavedMachine("k", b"four"))
    assert _load(CodeState(engine, "a", "alice")) == SavedMachine("k", None)


def test_old_state_ends(engine: Engine) -> None:
    """An old machine does not come back, and the next save of any chat deletes old rows.

    Args:
        engine: The database.
    """
    _save(CodeState(engine, "a", "alice"), SavedMachine("k", b"one"))
    CodeState(engine, "a", "alice").write_output("code-output/1.txt", "text")
    _make_old(engine, "a")
    assert _load(CodeState(engine, "a", "alice")) == SavedMachine("k", None)
    _save(CodeState(engine, "b", "alice"), SavedMachine("k", b"two"))
    with Session(engine) as session:
        assert session.scalars(select(AgentCodeStateModel.conversation_id)).all() == ["a", "b"]
        # The turn that read the machine still runs, so its row stays.
        assert session.scalars(select(AgentCodeStateModel.name)).all() == ["", ""]
    _make_old(engine, "a")
    _save(CodeState(engine, "b", "alice"), SavedMachine("k", b"two"))
    with Session(engine) as session:
        assert session.scalars(select(AgentCodeStateModel.conversation_id)).all() == ["b"]


def test_only_the_newest_turn_writes(engine: Engine) -> None:
    """Each write names its turn, so an older turn on another worker never changes the machine.

    What it lost stays marked until a turn told the model.

    Args:
        engine: The database.
    """
    old, new = CodeState(engine, "a", "alice"), CodeState(engine, "a", "alice")
    _save(old, SavedMachine("k", b"one"))
    old.begin("old")
    assert old.mark_unsaved("old")
    loaded = new.begin("new")
    assert (loaded.machine, len(loaded.unsaved)) == (SavedMachine("k", b"one"), 1)
    old.save("old", SavedMachine("k", b"two"))
    assert not old.mark_unsaved("old")
    assert new.mark_unsaved("new")
    new.save("new", SavedMachine("k", b"three"), told=loaded.unsaved)
    old.save("old", SavedMachine("k", b"two"))
    old.save("old", None, unsaved=True)
    loaded = new.begin("last")
    # The second mark came after the load of the newer turn, so that turn told nothing of it.
    assert (loaded.machine, len(loaded.unsaved)) == (SavedMachine("k", b"three"), 1)
    new.save("last", None, told=loaded.unsaved)
    assert _load(new) == SavedMachine("k", b"three")


def test_a_mark_stays_until_the_model_knows_it(engine: Engine) -> None:
    """Texts, time and the clean-up of another chat delete no mark, and nobody reads a mark as a text.

    Args:
        engine: The database.
    """
    state = CodeState(engine, "a", "alice")
    state.begin("lost")
    state.mark_unsaved("lost")
    _make_old(engine, "a")
    _save(CodeState(engine, "b", "alice"), SavedMachine("k", b"x"))
    for number in range(OUTPUTS_MAX + 2):
        state.write_output(f"code-output/{number}.txt", "text")
    [mark] = state.begin("next").unsaved
    assert state.read_output(mark) is None
    state.save("next", None)
    assert state.begin("told").unsaved == (mark,)
    state.save("told", None, told=(mark,))
    assert state.begin("clean").unsaved == ()


def test_a_first_script_that_was_never_saved_leaves_only_the_note(engine: Engine) -> None:
    """There is no machine, and that is not a machine that was too old or too large.

    Args:
        engine: The database.
    """
    state = CodeState(engine, "a", "alice")
    empty = SavedMachine("", b"")
    assert state.begin("one") == LoadedMachine(empty)
    assert state.mark_unsaved("one")
    loaded = state.begin("two")
    assert (loaded.machine, len(loaded.unsaved)) == (empty, 1)
    state.save("two", None, told=loaded.unsaved)
    assert state.begin("three") == LoadedMachine(empty)


def test_the_store_keeps_apart_no_variables_and_lost_ones(engine: Engine) -> None:
    """Time never turns "there were none" into "they are gone", also after the clean-up by another chat.

    Args:
        engine: The database.
    """
    none, unknown = CodeState(engine, "a", "alice"), CodeState(engine, "b", "alice")
    none.begin("one")
    assert unknown.begin("one", ran_before=True) == LoadedMachine()
    _make_old(engine, "a")
    _save(unknown, SavedMachine("k", b"two"))
    assert none.begin("two", ran_before=True) == LoadedMachine(SavedMachine("", b""))


def test_a_chat_keeps_its_last_outputs(engine: Engine) -> None:
    """The text comes back whole, only in its chat, and the oldest texts leave.

    Args:
        engine: The database.
    """
    state = CodeState(engine, "a", "alice")
    _save(state, SavedMachine("k", b"one"))
    for number in range(OUTPUTS_MAX + 2):
        state.write_output(f"code-output/{number}.txt", f"שלום {number}")
    assert state.read_output("code-output/0.txt") is None
    assert state.read_output("code-output/2.txt") == "שלום 2"
    assert state.read_output(f"code-output/{OUTPUTS_MAX + 1}.txt") == f"שלום {OUTPUTS_MAX + 1}"
    assert CodeState(engine, "b", "alice").read_output("code-output/2.txt") is None
    assert state.read_output("") is None
    assert _load(state) == SavedMachine("k", b"one")


def test_a_repeated_text_cannot_grow_past_the_limit(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit counts the text, not its compressed size, and an older large row is cut when it is read.

    Args:
        engine: The database.
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_state_module, "MAX_STATE_BYTES", 1000)
    state = CodeState(engine, "a", "alice")
    state.write_output("1", "a" * 100_000)
    text = state.read_output("1")
    assert text is not None
    assert len(text) <= 1000
    assert text.endswith("too long.]")
    with Session(engine) as session:
        for name, data in (("2", zlib.compress(b"b" * 100_000)), ("3", b"not compressed")):
            session.add(AgentCodeStateModel(conversation_id="a", name=name, key="", data=data))
        session.commit()
    assert state.read_output("2") == "b" * 1000
    assert state.read_output("3") is None


@pytest.mark.parametrize("change", ["transfer", "delete"])
def test_a_script_that_ends_after_its_chat_left_the_user_writes_nothing(engine: Engine, change: str) -> None:
    """The next owner never gets the variables or the output of the old one, and a deleted chat gets no rows.

    Args:
        engine: The database.
        change: What happened to the chat while the script ran.
    """
    state = CodeState(engine, "a", "alice")
    _save(state, SavedMachine("k", b"one"))
    state.write_output("1", "secret")
    with Session(engine) as session:
        if change == "transfer":
            session.execute(
                update(AgentConversationModel).where(AgentConversationModel.id == "a").values(username="bob")
            )
        else:
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == "a"))
        session.commit()
    assert _load(state) is None
    assert state.read_output("1") is None
    with Session(engine) as session:
        session.execute(delete(AgentCodeStateModel))
        session.commit()
    _save(state, SavedMachine("k", b"two"))
    assert not state.write_output("2", "secret")
    with Session(engine) as session:
        assert session.scalars(select(AgentCodeStateModel.name)).all() == []
    assert _load(CodeState(engine, "a", "bob")) is None


def test_half_a_character_is_kept_as_a_question_mark(engine: Engine) -> None:
    """A script can cut an emoji in two, and UTF-8 cannot hold half of it.

    Args:
        engine: The database.
    """
    state = CodeState(engine, "a", "alice")
    state.write_output("o", "שלום x\ud83d")
    assert state.read_output("o") == "שלום x?"


def test_the_journal_holds_no_text_that_postgresql_refuses(engine: Engine) -> None:
    """The turn copies the journal to JSONB, which refuses a NUL and half a character.

    Args:
        engine: The database.
    """
    CodeState(engine, "a", "alice").record("r", "t\x00", (0, "w", {"p\x00": "a\ud83d", "q": "שלום 😀"}), {})
    with Session(engine) as session:
        [call] = session.scalars(select(AgentCodeCallModel))
        assert (call.title, call.arguments) == ("t", {"p": "a?", "q": "שלום 😀"})


@pytest.mark.parametrize(
    ("shown", "reads", "more", "parent"),
    [
        (100, 0, {"changes": 50}, None),
        (100, 0, {"changes": 50}, "sub"),
        (100, 3, {"changes": 50}, None),
        (150, 2, None, None),
        (150, 100, None, None),
        # A refused change has a row and is not in the journal.
        (153, 0, None, None),
    ],
)
def test_a_cut_script_stores_its_hidden_changes_and_no_count(
    engine: Engine, shown: int, reads: int, more: dict[str, int] | None, parent: str | None
) -> None:
    """A stop leaves no outcome. The journal knows each change, but nothing knows the reads that have no row.

    Args:
        engine: The database.
        shown: How many of the 150 changes have a row.
        reads: How many reads have a row.
        more: The count of the hidden calls.
        parent: The subagent that ran the script, if any.
    """
    script = {"kind": "code", "stopped": True} | ({"parentId": parent} if parent else {})
    rows: list[dict[str, Any]] = [
        {"id": "r", "tool": "run_code", "status": "done", "payload": script},
        *({"id": f"w{i}", "tool": "write_workspace_file", "payload": {"parentId": "r"}} for i in range(shown)),
        *({"id": f"q{i}", "tool": "read_repo_file", "payload": {"parentId": "r"}} for i in range(reads)),
        # The chat made these changes with no script.
        *({"id": f"d{i}", "tool": "write_workspace_file", "payload": {}} for i in range(5)),
    ]
    with Session(engine) as session:
        session.add_all(_change(seq) for seq in range(150))
        session.flush()
        payload = fold_calls(session, "a", rows)[0]["payload"]
    outcome = payload["outcome"]
    assert len(outcome["record"]) == 150
    assert outcome.get("more") == more
    assert "calls" not in outcome
    assert ("150 calls" in payload.get("result", "")) is (more is not None)
    assert ("of a subagent" in payload.get("result", "")) is (parent is not None)


@pytest.mark.parametrize(
    ("payload", "recorded", "result"),
    [
        # The script named the changes that have no row.
        ({"outcome": {"state": "ok", "calls": 2, "more": {"changes": 1}}, "result": "r"}, True, "r"),
        # Each change has its row, so the rows are the record.
        ({"outcome": {"state": "ok", "calls": 1}, "result": "r"}, False, "r"),
        ({"outcome": {"state": "ok", "calls": 2, "more": {"reads": 1}}, "result": "r"}, False, "r"),
        # A script with no report keeps the text that it has.
        ({"stopped": True, "result": "r"}, True, "r"),
    ],
)
def test_a_script_gets_the_record_only_for_changes_with_no_row(
    engine: Engine, payload: dict[str, Any], recorded: bool, result: str
) -> None:
    """The record is for the changes that the chat cannot show, and it replaces nothing that the script reported.

    Args:
        engine: The database.
        payload: The script's stored payload.
        recorded: Whether the outcome gets the record.
        result: The text of the stored row.
    """
    with Session(engine) as session:
        session.add(_change(0))
        session.flush()
        [row] = fold_calls(session, "a", [{"id": "r", "tool": "run_code", "payload": payload}])
    stored = row["payload"]
    assert ("record" in stored.get("outcome", {})) is recorded
    assert {k: v for k, v in stored["outcome"].items() if k != "record"} == payload.get(
        "outcome", {"state": "stopped", "more": {"changes": 1}}
    )
    assert stored["result"] == result


@pytest.mark.parametrize(
    ("made", "expected"),
    [
        (1, "Check this change before you repeat it. The script made 1 call that can change something:\n"),
        (30, "before you repeat one. The script made 30 calls that can change something:\n"),
        (31, "before you repeat one. The script made 31 calls that can change something. The last 30:\n"),
    ],
)
def test_the_model_reads_how_many_changes_a_lost_script_made(engine: Engine, made: int, expected: str) -> None:
    """The text says when it does not name each change.

    Args:
        engine: The database.
        made: How many changes the script made.
        expected: What the model reads before the list.
    """
    with Session(engine) as session:
        session.add_all(_change(seq) for seq in range(made))
        session.flush()
        assert restore_lost_calls(session, "a")
        session.flush()
        [message] = session.scalars(select(AgentMessageModel))
        text = (message.tool_calls or [])[0]["payload"]["result"]
    assert expected in text
    assert text.count("write_workspace_file") == min(made, 30)
    assert f'"{made - 1}"' in text


@pytest.mark.parametrize(("made", "hidden"), [(3, None), (4, {"changes": 1})])
def test_a_lost_script_shows_its_last_changes(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, made: int, hidden: dict[str, int] | None
) -> None:
    """The chat has rows for the last changes, and the script names the number of the others.

    Args:
        engine: The database.
        monkeypatch: Lowers the limit.
        made: How many changes the script made.
        hidden: The count of the changes with no row.
    """
    monkeypatch.setattr(code_state_module, "LOST_ROWS", 3)
    with Session(engine) as session:
        session.add_all(_change(seq) for seq in range(made))
        session.flush()
        assert restore_lost_calls(session, "a")
        session.flush()
        [message] = session.scalars(select(AgentMessageModel))
        script, *rows = message.tool_calls or []
    last = [str(seq) for seq in range(made)][-3:]
    assert [row["payload"]["arguments"]["path"] for row in rows] == last
    assert [row["id"] for row in rows] == [f"r:lost:{seq}" for seq in last]
    outcome = script["payload"]["outcome"]
    assert outcome.get("more") == hidden
    assert len(outcome.get("record", [])) == (made if hidden else 0)
