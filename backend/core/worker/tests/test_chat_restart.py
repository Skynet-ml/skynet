"""Which cut chat turns continue after a restart of the app, and which stay cut."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...api.routers import generalist_agent
from ...config import settings
from ...local.t3 import turns as engine_turns
from ...local.t3.engine import get_engine
from ...local.t3.tests.fake_turns import DONE, FakeTurns, failed
from ...service_gateway.agents.chat_stop import TurnEnd
from ...storage.models import AgentConversationModel, AgentMessageModel, Base
from .. import chat_restart
from ..chat_restart import CONTINUE_PROMPT, RestartContinuer, RunningTurn, TurnResponse

_PICK = "claude-code/claude-haiku-5-5"
_OPTIONS = {"model": _PICK, "trust_mode": "ask", "user_message": "my words", "attachments": ["x"]}


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Build a database with one local chat whose CLI session can resume.

    Args:
        tmp_path: Holds the app's state.
        monkeypatch: Points the settings into it.

    Yields:
        The engine.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(chat_restart, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(chat_restart, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr(chat_restart, "ENGINE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(chat_restart, "read_cli_file", lambda _path: {"resume_id": "s1", "provider": "claude-code"})
    built = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(built)
    with Session(built) as session:
        session.add(AgentConversationModel(id="c1", username="alice", title="t"))
        session.flush()
        session.add(AgentMessageModel(id=1, conversation_id="c1", role="user", content="my words"))
        session.commit()
    yield built
    built.dispose()


def _restart(engine: Engine) -> list[tuple[RunningTurn, str]]:
    """Start the app's continuer once and wait for its turns.

    Args:
        engine: The chat database.

    Returns:
        Each started turn with its message.
    """
    started: list[tuple[RunningTurn, str]] = []

    async def run() -> None:
        """Run one start of the app."""
        continuer = RestartContinuer(engine)

        async def body() -> AsyncIterator[str]:
            """Stream one event.

            Yields:
                The event.
            """
            yield "done"

        async def close() -> None:
            """Free nothing."""

        async def start_turn(turn: RunningTurn, message: str) -> TurnResponse:
            """Note the turn, and journal it as the router does.

            Args:
                turn: The cut turn.
                message: The app's message.

            Returns:
                The response.
            """
            started.append((turn, message))
            continuer.note_start(turn.conversation_id, turn.username, turn.message_id, turn.options)
            response = SimpleNamespace(
                body_iterator=body(), conversation_id=turn.conversation_id, turn_end=TurnEnd(), close=close
            )
            return cast(TurnResponse, response)

        continuer.start_turn = start_turn
        continuer.start()
        if continuer._task is not None:
            await continuer._task

    asyncio.run(run())
    return started


def test_a_cut_turn_continues_with_its_own_options(engine: Engine) -> None:
    """The journal keeps the mode and the model, and never the user's text or files."""
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    [file] = chat_restart._journal().glob("*.json")
    assert "my words" not in file.read_text()
    assert file.stat().st_mode & 0o077 == 0

    [(turn, message)] = _restart(engine)
    assert message == CONTINUE_PROMPT
    assert turn.options == {"model": _PICK, "trust_mode": "ask"}


@pytest.mark.parametrize(
    ("cause", "waiting", "continued"),
    [(None, False, 0), ("stopped", False, 0), ("app_closed", True, 0), ("app_closed", False, 1)],
)
def test_only_a_turn_that_the_app_cut_continues(engine: Engine, cause: Any, waiting: bool, continued: int) -> None:
    """A complete turn, a stopped turn and a turn that waits for the user stay as they are."""
    continuer = RestartContinuer(engine)
    continuer.note_start("c1", "alice", 1, _OPTIONS)
    continuer.note_end("c1", cause, waiting=waiting)
    assert len(_restart(engine)) == continued


def test_the_switch_is_on_at_first_and_turns_it_off(engine: Engine) -> None:
    """With the switch off, the cut turn is forgotten."""
    assert chat_restart.is_enabled()
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    chat_restart.set_enabled(False)
    assert _restart(engine) == []
    chat_restart.set_enabled(True)
    assert _restart(engine) == []


@pytest.mark.parametrize("change", ["archived", "other-owner", "question", "new-message", "deleted", "busy"])
def test_a_changed_chat_stays_cut(engine: Engine, change: str) -> None:
    """The app never writes into a chat that moved on, waits for the user or belongs to another user."""
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, "c1")
        assert chat is not None
        if change == "archived":
            chat.archived_at = datetime.now(UTC)
        elif change == "other-owner":
            chat.username = "bob"
        elif change == "question":
            chat.activity = "question"
        elif change == "busy":
            chat.activity, chat.activity_at = "working", datetime.now(UTC)
        elif change == "new-message":
            session.add(AgentMessageModel(id=2, conversation_id="c1", role="user", content="next"))
        else:
            session.query(AgentMessageModel).delete()
            session.delete(chat)
        session.commit()
    assert _restart(engine) == []


@pytest.mark.parametrize("stored", [{}, {"resume_id": "s1", "provider": "codex"}])
def test_a_chat_without_its_cli_session_stays_cut(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, stored: dict[str, str]
) -> None:
    """A new session would not know the work, so nothing starts."""
    monkeypatch.setattr(chat_restart, "read_cli_file", lambda _path: stored)
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    assert _restart(engine) == []


def test_a_turn_that_crashes_the_app_does_not_loop(engine: Engine) -> None:
    """The fourth cut of the same work within five minutes is not continued."""
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    # The fake turn leaves its journal file, as a crash does.
    assert [len(_restart(engine)) for _ in range(5)] == [1, 1, 1, 0, 0]


def test_a_damaged_journal_file_is_ignored(engine: Engine) -> None:
    """A file from another version starts nothing and stops nothing."""
    folder = chat_restart._journal()
    folder.mkdir()
    (folder / "bad.json").write_text("{")
    (folder / "old.json").write_text(json.dumps({"conversation_id": "c1", "since": time.time()}))
    assert _restart(engine) == []


def test_stop_ends_the_turn_as_closed_by_the_app(engine: Engine) -> None:
    """A second quit records its reason, so the turn can continue again."""
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)

    async def run() -> TurnEnd:
        """Quit while the turn streams.

        Returns:
            The turn's end.
        """
        end, streaming = TurnEnd(), asyncio.Event()

        async def body() -> AsyncIterator[str]:
            """Stream until cancelled.

            Yields:
                One event.
            """
            streaming.set()
            yield "text"
            await asyncio.sleep(30)

        async def close() -> None:
            """Free nothing."""

        async def start_turn(_turn: RunningTurn, _message: str) -> TurnResponse:
            """Start the endless turn.

            Args:
                _turn: The cut turn.
                _message: The app's message.

            Returns:
                The response.
            """
            return cast(
                TurnResponse,
                SimpleNamespace(body_iterator=body(), conversation_id="c1", turn_end=end, close=close),
            )

        continuer = RestartContinuer(engine)
        continuer.start_turn = start_turn
        continuer.start()
        await asyncio.wait_for(streaming.wait(), 5)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(continuer.stop(), 5)
        return end

    assert asyncio.run(run()).cause == "app_closed"


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize(
    ("events", "busy"), [(DONE, False), (failed("provider_error"), False), (failed("usage_limit"), False), ([], True)]
)
def test_a_cut_turn_goes_to_the_engine_only(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]], busy: bool, known: bool
) -> None:
    """The engine continues its own chats itself. Another chat goes to it once, and the old agent does not start."""
    turns, old = FakeTurns(events, busy=busy), MagicMock()
    monkeypatch.setattr(generalist_agent, "engine_started", AsyncMock())
    monkeypatch.setattr(generalist_agent, "chat_summary", AsyncMock(return_value={"id": "c1"} if known else None))
    monkeypatch.setattr(generalist_agent, "open_backend_turn", turns)
    monkeypatch.setattr(generalist_agent, "run_generalist_agent", old)
    picks = {"contextWindow": "200k"}
    bundle = {"cli_account": "second", "fast_mode": True, "interaction_mode": "plan"}
    RestartContinuer(engine).note_start("c1", "alice", 1, {**_OPTIONS, "model_options": picks, **bundle})

    async def run() -> RestartContinuer:
        """Run one start of the app.

        Returns:
            Its continuer.
        """
        continuer = RestartContinuer(engine)
        generalist_agent.create_generalist_agent_router(
            job_store=SimpleNamespace(engine=engine), restart_continuer=continuer
        )
        continuer.start()
        if continuer._task is not None:
            await continuer._task
        return continuer

    for _ in range(2):
        continuer = asyncio.run(run())
        assert (continuer._ends, continuer._chains) == (set(), {})
    expected: dict[str, Any] = {"username": "alice", "text": CONTINUE_PROMPT, "chat_id": "c1", "pick": _PICK}
    expected |= {"effort": None, "trust_mode": "ask", "options": picks}
    expected |= {"account_id": "second", "fast": True, "interaction_mode": "plan"}
    assert turns.calls == ([] if known else [expected])
    assert [closed.await_count for closed in turns.closed] == ([] if known or busy else [1])
    assert list(chat_restart._journal().glob("*.json")) == []
    old.assert_not_called()


def _app_start(engine: Engine, while_running: Callable[[RestartContinuer], Awaitable[None]] | None = None) -> None:
    """Run one start of the app with the real router, and wait for its cut turns.

    Args:
        engine: The chat database.
        while_running: Runs next to the cut turns.
    """

    async def run() -> None:
        """Run the start."""
        continuer = RestartContinuer(engine)
        generalist_agent.create_generalist_agent_router(
            job_store=SimpleNamespace(engine=engine), restart_continuer=continuer
        )
        continuer.start()
        if while_running is not None:
            await while_running(continuer)
        if continuer._task is not None:
            await asyncio.wait({continuer._task})

    asyncio.run(run())


def _replies(engine: Engine) -> list[tuple[str, list[dict[str, Any]]]]:
    """Read the chat's stored replies.

    Args:
        engine: The chat database.

    Returns:
        The text and the notices of each reply.
    """
    with Session(engine) as session:
        rows = session.query(AgentMessageModel).filter_by(conversation_id="c1", role="assistant").all()
        return [(row.content, (row.router_metadata or {})["notices"]) for row in rows]


@pytest.mark.parametrize(
    ("state", "key"),
    [
        ("off", chat_restart.ENGINE_OFF),
        ("failed", chat_restart.ENGINE_OFF),
        ("starting", chat_restart.ENGINE_OFF),
        ("ready", chat_restart.ACCOUNT_REMOVED),
    ],
)
def test_a_turn_that_cannot_continue_says_so_once(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, state: str, key: str
) -> None:
    """The chat shows one error notice, and no later start of the app adds another one or runs the turn."""
    client = SimpleNamespace(call=AsyncMock(return_value=[]))
    monkeypatch.setattr(get_engine(), "_state", state)
    monkeypatch.setattr(get_engine(), "_client", client if state == "ready" else None)
    monkeypatch.setattr(chat_restart, "t_locale", lambda locale, name: f"{locale}:{name}")
    # The account is on no list, as after its removal.
    RestartContinuer(engine).note_start("c1", "alice", 1, {**_OPTIONS, "locale": "he", "cli_account": "gone"})
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, "c1")
        assert chat is not None
        before = chat.updated_at

    _app_start(engine)
    [(content, [notice])] = _replies(engine)
    assert content == ""
    assert notice.pop("at") > 0
    assert notice == {"level": "error", "kind": "error", "message": f"he:{key}"}
    with Session(engine) as session:
        chat = session.get(AgentConversationModel, "c1")
        assert chat is not None
        assert chat.updated_at > before

    turns = FakeTurns(DONE)
    monkeypatch.setattr(get_engine(), "_state", "ready")
    monkeypatch.setattr(generalist_agent, "open_backend_turn", turns)
    for _ in range(3):
        _app_start(engine)
    assert len(_replies(engine)) == 1
    assert turns.calls == []


def test_a_late_engine_continues_the_turn_without_a_message(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn starts when the engine is ready, and not before."""
    monkeypatch.setattr(chat_restart, "ENGINE_WAIT_SECONDS", 5)
    monkeypatch.setattr(get_engine(), "_state", "starting")
    turns = FakeTurns(DONE)
    monkeypatch.setattr(generalist_agent, "open_backend_turn", turns)
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)

    async def become_ready(_continuer: RestartContinuer) -> None:
        """Finish the engine's start after some checks.

        Args:
            _continuer: The app's continuer.
        """
        await asyncio.sleep(0.1)
        assert turns.calls == []
        monkeypatch.setattr(get_engine(), "_state", "ready")

    _app_start(engine, become_ready)
    assert len(turns.calls) == 1
    assert _replies(engine) == []


@pytest.mark.parametrize("change", ["new-message", "quit"])
def test_a_wait_for_the_engine_can_end_without_a_message(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A chat that moved on stays as it is, and a quit keeps the turn for the next start."""
    monkeypatch.setattr(chat_restart, "ENGINE_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(get_engine(), "_state", "starting")
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)

    async def act(continuer: RestartContinuer) -> None:
        """Change the chat or quit during the wait.

        Args:
            continuer: The app's continuer.
        """
        await asyncio.sleep(0.1)
        if change == "quit":
            await continuer.stop()
            return
        with Session(engine) as session:
            session.add(AgentMessageModel(id=2, conversation_id="c1", role="user", content="next"))
            session.commit()

    _app_start(engine, act)
    assert _replies(engine) == []
    assert len(list(chat_restart._journal().glob("*.json"))) == (1 if change == "quit" else 0)


@pytest.mark.parametrize("state", ["ready", "starting"])
def test_a_busy_answer_is_a_failure_only_while_the_engine_restarts(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Another turn of the chat needs no message. An engine that crashes just before the turn does."""
    monkeypatch.setattr(get_engine(), "_state", "ready")
    asked: list[str] = []
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)

    async def busy(*_args: Any, **_options: Any) -> None:
        """Refuse the turn.

        Args:
            *_args: The owner and the message.
            **_options: The other arguments.

        Raises:
            ChatBusyError: Always.
        """
        asked.append("c1")
        monkeypatch.setattr(get_engine(), "_state", state)
        raise engine_turns.ChatBusyError("busy")

    monkeypatch.setattr(generalist_agent, "open_backend_turn", busy)
    _app_start(engine)
    assert asked == ["c1"]
    assert len(_replies(engine)) == (1 if state == "starting" else 0)


def test_an_unknown_failure_does_not_show_its_text(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The error's own text can hold a path or the user's words."""
    monkeypatch.setattr(get_engine(), "_state", "ready")
    monkeypatch.setattr(generalist_agent, "open_backend_turn", AsyncMock(side_effect=RuntimeError("secret words")))
    RestartContinuer(engine).note_start("c1", "alice", 1, _OPTIONS)
    _app_start(engine)
    [(_, [notice])] = _replies(engine)
    assert "secret" not in notice["message"]
