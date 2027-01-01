"""``/agent/conversations/{id}/rewind``: remove a message and everything after it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ...config import settings
from ...local import cli_accounts
from ...local.chat_providers.file_rewind import FileRestoreError, RewindPoint
from ...service_gateway.agents import cli_turn
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_rewind
from ..routers.chat_rewind import create_chat_rewind_router
from .test_agent_history_router import _MemStore

_URL = "/agent/conversations/c-1/rewind"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _MemStore:
    """Save a Mac app chat of three turns that ran in one Claude Code session.

    Args:
        monkeypatch: Turns on the Mac app mode.
        tmp_path: Holds the chat's workspace.

    Returns:
        The store with the chat ``c-1``.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(cli_accounts, "recorded", lambda *_args: None)
    monkeypatch.setattr(cli_accounts, "folder_env", lambda *_args: {})
    store = _MemStore()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with store._session_factory() as session:
        session.add(AgentConversationModel(id="c-1", username="alice", title="Chat"))
        for n in range(6):
            index = {"cli_session": {"session": "k", "turns": n // 2 + 1}}
            session.add(
                AgentMessageModel(
                    conversation_id="c-1",
                    role="assistant" if n % 2 else "user",
                    content=f"m{n}",
                    model="claude-code/opus",
                    created_at=start + timedelta(minutes=n),
                    router_metadata=None if n % 2 else index,
                )
            )
        session.commit()
    _save_session("claude-code", tmp_path)
    return store


def _state_file() -> Path:
    """Return the chat's session file.

    Returns:
        The path.
    """
    return local_workspace("c-1") / cli_turn.CLI_SESSION_FILE


def _save_session(provider: str, cwd: Path) -> None:
    """Store the chat's CLI session of three turns.

    Args:
        provider: The CLI.
        cwd: The CLI's folder.
    """
    file = _state_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    state = {"provider": provider, "cwd": str(cwd), "resume_id": "s-1", "session": "k", "turns": 3}
    file.write_text(json.dumps(state), encoding="utf-8")


def _client(store: _MemStore, username: str = "alice") -> TestClient:
    """Mount the router.

    Args:
        store: The store.
        username: The caller.

    Returns:
        The client.
    """
    app = FastAPI()
    app.include_router(create_chat_rewind_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=username, role="user", groups=()
    )

    @app.exception_handler(DomainError)
    async def _error(_request: Any, exc: DomainError) -> JSONResponse:
        """Return the error's code.

        Args:
            _request: Unused.
            exc: The error.

        Returns:
            The response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    return TestClient(app)


def _texts(store: _MemStore) -> list[str]:
    """Read the chat's messages.

    Args:
        store: The store.

    Returns:
        Their texts, in order.
    """
    with store._session_factory() as session:
        return [m.content for m in session.query(AgentMessageModel).order_by(AgentMessageModel.created_at)]


def _refused(response: Any) -> tuple[int, str]:
    """Return a refusal's status and code.

    Args:
        response: The response.

    Returns:
        The status and the code.
    """
    return response.status_code, response.json()["code"]


def test_a_rewind_removes_the_message_and_all_after_it_at_once(store: _MemStore) -> None:
    """The stored chat and the session note change before any next message; a second rewind goes further back.

    Args:
        store: The chat.
    """
    client = _client(store)
    response = client.post(_URL, json={"user_turns": 2})
    assert (response.status_code, response.json()) == (200, {"files_restored": False})
    assert _texts(store) == ["m0", "m1", "m2", "m3"]
    state = json.loads(_state_file().read_text())
    assert (state["turns"], state["rewound"]) == (3, 2)

    assert client.post(_URL, json={"user_turns": 1}).status_code == 200
    assert _texts(store) == ["m0", "m1"]
    assert json.loads(_state_file().read_text())["rewound"] == 1


def test_a_rewind_to_before_the_first_message_empties_the_chat(store: _MemStore) -> None:
    """The chat stays, with no messages and no CLI session.

    Args:
        store: The chat.
    """
    assert _client(store).post(_URL, json={"user_turns": 0}).status_code == 200
    assert _texts(store) == []
    assert not _state_file().exists()
    with store._session_factory() as session:
        assert session.get(AgentConversationModel, "c-1") is not None


def test_a_rewind_that_removes_nothing_changes_nothing(store: _MemStore) -> None:
    """A count past the last message leaves the chat and the session.

    Args:
        store: The chat.
    """
    before = _state_file().read_text()
    assert _client(store).post(_URL, json={"user_turns": 3}).status_code == 200
    assert len(_texts(store)) == 6
    assert _state_file().read_text() == before


@pytest.mark.parametrize("mark", ["stored", "process"])
def test_a_running_turn_refuses_the_rewind(monkeypatch: pytest.MonkeyPatch, store: _MemStore, mark: str) -> None:
    """The refusal comes from the stored mark or from this process.

    Args:
        monkeypatch: Marks the turn.
        store: The chat.
        mark: Where the running turn shows.
    """
    if mark == "stored":
        monkeypatch.setattr(chat_rewind.chat_turns, "may_run", lambda _row: True)
    else:
        monkeypatch.setattr(chat_rewind, "cli_turn_running", lambda _file: True)
    assert _refused(_client(store).post(_URL, json={"user_turns": 1})) == (409, "agent.rewind.running")
    assert len(_texts(store)) == 6


@pytest.mark.parametrize("local", [True, False], ids=["mac-app", "cloud"])
def test_another_persons_chat_is_not_found(monkeypatch: pytest.MonkeyPatch, store: _MemStore, local: bool) -> None:
    """Both routes answer as for a chat that does not exist.

    Args:
        monkeypatch: Sets the mode.
        store: Alice's chat.
        local: Whether the backend runs in the Mac app.
    """
    monkeypatch.setattr(settings, "local_mode", local)
    client = _client(store, "bob")
    assert _refused(client.get(_URL, params={"user_turns": 1})) == (404, "agent.conversation.not_found")
    assert _refused(client.post(_URL, json={"user_turns": 1})) == (404, "agent.conversation.not_found")
    assert len(_texts(store)) == 6


def test_a_cli_that_cannot_roll_back_refuses(store: _MemStore, tmp_path: Path) -> None:
    """Muse cannot take back turns, so the chat keeps them.

    Args:
        store: The chat.
        tmp_path: The CLI's folder.
    """
    _save_session("muse", tmp_path)
    client = _client(store)
    assert client.get(_URL, params={"user_turns": 1}).json() == {"conversation": False, "files": False}
    assert _refused(client.post(_URL, json={"user_turns": 1})) == (409, "agent.rewind.unsupported")
    assert len(_texts(store)) == 6


def test_the_file_restore_gets_the_first_removed_turn(monkeypatch: pytest.MonkeyPatch, store: _MemStore) -> None:
    """The CLI's restore runs for the right place, before the messages go, and only on request.

    Args:
        monkeypatch: Replaces the CLI's restore.
        store: The chat.
    """
    seen: list[tuple[RewindPoint, int]] = []

    async def restore(point: RewindPoint) -> None:
        """Record the restore.

        Args:
            point: The rewind.
        """
        seen.append((point, len(_texts(store))))

    monkeypatch.setattr(chat_rewind, "can_restore_files", lambda _point: True)
    monkeypatch.setattr(chat_rewind, "restore_files", restore)
    client = _client(store)
    assert client.get(_URL, params={"user_turns": 1}).json() == {"conversation": True, "files": True}
    assert client.post(_URL, json={"user_turns": 2}).json() == {"files_restored": False}
    assert seen == []
    # The session still holds all three turns, so the count goes from its end, not from the chat's.
    assert client.post(_URL, json={"user_turns": 1, "restore_files": True}).json() == {"files_restored": True}
    assert [(p.provider_id, p.session_id, p.dropped, rows) for p, rows in seen] == [("claude-code", "s-1", 2, 4)]
    assert _texts(store) == ["m0", "m1"]


@pytest.mark.parametrize("has_files", [True, False], ids=["fails", "no-files"])
def test_a_failed_file_restore_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, store: _MemStore, has_files: bool
) -> None:
    """The chat and its session stay when the files cannot go back.

    Args:
        monkeypatch: Replaces the CLI's restore.
        store: The chat.
        has_files: Whether the CLI has files to restore.
    """

    async def fail(_point: RewindPoint) -> None:
        """Fail as a CLI does.

        Args:
            _point: Unused.

        Raises:
            FileRestoreError: Always.
        """
        raise FileRestoreError("no")

    monkeypatch.setattr(chat_rewind, "can_restore_files", lambda _point: has_files)
    monkeypatch.setattr(chat_rewind, "restore_files", fail)
    before = _state_file().read_text()
    refused = _refused(_client(store).post(_URL, json={"user_turns": 1, "restore_files": True}))
    assert refused == ((502, "agent.rewind.files_failed") if has_files else (409, "agent.rewind.files_unavailable"))
    assert len(_texts(store)) == 6
    assert _state_file().read_text() == before


def test_a_failed_commit_keeps_the_messages_and_forgets_the_session(
    monkeypatch: pytest.MonkeyPatch, store: _MemStore
) -> None:
    """The note is already in the session file, so the next turn replays the whole chat in a new session.

    Args:
        monkeypatch: Breaks the commit.
        store: The chat.
    """

    def broken(_session: Session) -> None:
        """Fail as a lost database does.

        Args:
            _session: Unused.

        Raises:
            OperationalError: Always.
        """
        raise OperationalError("commit", {}, Exception("lost"))

    client = _client(store)
    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", broken)
        assert _refused(client.post(_URL, json={"user_turns": 1})) == (502, "agent.rewind.failed")
    assert len(_texts(store)) == 6
    assert not _state_file().exists()


def test_a_cloud_chat_rewinds_without_files(monkeypatch: pytest.MonkeyPatch, store: _MemStore) -> None:
    """The cloud runs no host CLI, so only the conversation goes back.

    Args:
        monkeypatch: Sets the cloud mode.
        store: The chat.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    client = _client(store)
    assert client.get(_URL, params={"user_turns": 1}).json() == {"conversation": True, "files": False}
    refused = _refused(client.post(_URL, json={"user_turns": 1, "restore_files": True}))
    assert refused == (409, "agent.rewind.files_unavailable")
    assert client.post(_URL, json={"user_turns": 1}).status_code == 200
    assert _texts(store) == ["m0", "m1"]
