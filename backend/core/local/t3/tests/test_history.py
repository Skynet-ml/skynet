"""Tests for the step that moves an old chat of a local CLI to the engine."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ....config import settings
from ....service_gateway.agents.attachment_sandbox import local_workspace
from ....service_gateway.agents.cli_turn import CLI_SESSION_FILE, cli_session_key
from ....storage.models import AgentConversationModel, AgentMessageModel, Base, ChatWorktreeModel
from ...chat_providers.claude import project_folder_name
from ...cli_accounts import FIRST
from .. import history
from ..client import T3Client, T3NotFoundError, T3UnsupportedError

_CHAT = "11111111-1111-4111-8111-111111111111"
_AT = datetime(2026, 1, 2, tzinfo=UTC)
_INPUT = {"id": _CHAT, "folder": "/p", "title": "Old", "permissionMode": "approval-required"}


class _Client:
    """An engine client that gives the prepared errors, one for each ``create`` with ``resume``."""

    def __init__(self, *errors: Exception) -> None:
        """Store the errors.

        Args:
            errors: The errors, in order.
        """
        self.errors = list(errors)
        self.calls: list[tuple[Any, ...]] = []

    async def call(self, *call: Any) -> None:
        """Record a call.

        Args:
            call: The group, the method and the arguments.
        """
        self.calls.append(call)
        if call[1] == "create" and "resume" in call[2] and self.errors:
            raise self.errors.pop(0)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up empty CLI homes and a project folder.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The project folder.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    homes = {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude"), "CODEX_HOME": str(tmp_path / "codex")}
    monkeypatch.setattr(history, "_environ", lambda _provider: homes)
    path = tmp_path / "my.project"
    path.mkdir()
    return path


@pytest.fixture
def db(folder: Path) -> Iterator[Session]:
    """Open a database with one old chat of the project folder.

    Args:
        folder: The project folder.

    Yields:
        The session.
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            AgentConversationModel(
                id=_CHAT,
                username="alice",
                title="Old",
                pinned=True,
                repo_provider="local",
                repo_path=str(folder),
                created_at=_AT,
                updated_at=_AT,
            )
        )
        session.flush()
        for role, content in (("user", "Fix it"), ("assistant", "Fixed")):
            session.add(AgentMessageModel(conversation_id=_CHAT, role=role, content=content, created_at=_AT))
            session.flush()
        yield session


def _stored(folder: Path, provider: str = "claude-code", **more: Any) -> None:
    """Write the chat's session file.

    Args:
        folder: The folder of the session.
        provider: The CLI.
        more: More fields.
    """
    path = local_workspace(_CHAT) / CLI_SESSION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**cli_session_key(provider, folder, FIRST), "resume_id": "abc", **more}))


def _claude_file(tmp_path: Path, folder: Path) -> None:
    """Make the session's empty Claude Code file.

    Args:
        tmp_path: The folder of the CLI homes.
        folder: The folder of the session.
    """
    path = tmp_path / "claude" / "projects" / project_folder_name(folder) / "abc.jsonl"
    path.parent.mkdir(parents=True)
    path.touch()


def _read(db: Session, provider: str = "claude-code") -> history.OldChat:
    """Read the old chat.

    Args:
        db: The database session.
        provider: The CLI of the new message.

    Returns:
        The chat.
    """
    old = history.old_chat(db, "alice", _CHAT, provider)
    assert old is not None
    return old


def test_a_claude_session_continues_only_while_its_file_exists(tmp_path: Path, folder: Path, db: Session) -> None:
    """The path of the file decides, and another CLI never gets the session."""
    _stored(folder)
    assert _read(db).session_id is None

    _claude_file(tmp_path, folder)

    old = _read(db)
    assert (old.session_id, old.title, old.pinned, old.folder) == ("abc", "Old", True, str(folder))
    assert _read(db, "codex-cli").session_id is None
    assert history.old_chat(db, "bob", _CHAT, "claude-code") is None


@pytest.mark.parametrize(
    ("place", "found"),
    [
        ("sessions/2026/01/02/rollout-x-abc.jsonl", True),
        ("sessions/2026/01/02/rollout-x-abc.jsonl.zst", True),
        ("archived_sessions/rollout-x-abc.jsonl", False),
        ("sessions/2026/01/02/rollout-x-other.jsonl", False),
    ],
)
def test_a_codex_session_is_found_by_its_name(
    tmp_path: Path, folder: Path, db: Session, place: str, found: bool
) -> None:
    """Codex can keep a session compressed, and cannot resume an archived one."""
    _stored(folder, "codex-cli")
    path = tmp_path / "codex" / place
    path.parent.mkdir(parents=True)
    path.touch()

    assert (_read(db, "codex-cli").session_id == "abc") is found


@pytest.mark.parametrize("state", [{"session": "s", "turns": 3, "rewound": 1}, {"owes_history": True}])
def test_a_session_that_does_not_match_the_messages_does_not_continue(
    tmp_path: Path, folder: Path, db: Session, state: dict[str, Any]
) -> None:
    """A plain resume would show removed turns, or would not know the shown ones."""
    _claude_file(tmp_path, folder)
    _stored(folder, **state)

    assert _read(db).session_id is None


def test_the_worktree_goes_along(tmp_path: Path, folder: Path, db: Session) -> None:
    """The chat stays in its worktree; a worktree that is gone is made again from its branch."""
    tree = tmp_path / "tree"
    tree.mkdir()
    db.add(
        ChatWorktreeModel(
            conversation_id=_CHAT, username="alice", project_path=str(folder), worktree_path=str(tree), branch="b"
        )
    )
    db.flush()
    _stored(tree)
    _claude_file(tmp_path, tree)

    old = _read(db)
    assert old.workspace == {"type": "existing-worktree", "path": str(tree), "branch": "b"}
    assert (old.session_id, old.folder) == ("abc", str(folder))

    tree.rmdir()
    old = _read(db)
    assert (old.workspace, old.session_id) == ({"type": "new-worktree", "baseRef": "b"}, None)


def _create(client: _Client, old: history.OldChat | None) -> bool:
    """Run :func:`history.create_chat` with a fake client.

    Args:
        client: The client.
        old: The stored chat.

    Returns:
        Its answer.
    """
    return asyncio.run(history.create_chat(cast(T3Client, client), _CHAT, _INPUT, old))


def test_the_session_continues(tmp_path: Path, folder: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine gets the session once it knows the agent, and then the pin."""
    monkeypatch.setattr(history, "_RETRY_SECONDS", (0,))
    _stored(folder)
    _claude_file(tmp_path, folder)
    client = _Client(T3UnsupportedError("unsupported", "not checked yet"))
    resume = ("threads", "create", {**_INPUT, "resume": {"sessionId": "abc"}})

    assert _create(client, _read(db)) is True
    assert client.calls == [resume, resume, ("threads", "setPinned", _CHAT, True)]
    assert history.was_resumed(_CHAT) is True


def test_a_lost_session_starts_a_new_one_with_the_old_messages(tmp_path: Path, folder: Path, db: Session) -> None:
    """The chat remembers the loss, and the first message carries the newest old messages."""
    _stored(folder)
    _claude_file(tmp_path, folder)
    old = _read(db)
    client = _Client(T3NotFoundError("not_found", "no session"))

    assert _create(client, old) is False
    assert client.calls[1] == ("threads", "create", _INPUT)
    assert history.was_resumed(_CHAT) is False
    text = history.first_message(old, "Go on")
    assert "User: Fix it\n\nAssistant: Fixed" in text
    assert text.endswith("\n\nGo on")


def test_a_new_chat_has_no_history(folder: Path) -> None:
    """A chat that Skynet does not know is only created."""
    client = _Client()

    assert _create(client, None) is True
    assert client.calls == [("threads", "create", _INPUT)]
    assert history.was_resumed(_CHAT) is None


def test_each_engine_chat_gets_one_row(folder: Path, db: Session) -> None:
    """A second call adds nothing, an old chat keeps its row, and a new row is read."""
    chat = {
        "id": "22222222-2222-4222-8222-222222222222",
        "title": "New",
        "folder": str(folder),
        "pinned": False,
        "createdAt": "2026-01-03T00:00:00.000Z",
        "updatedAt": "2026-01-04T00:00:00.000Z",
    }
    side = {**chat, "id": "33333333-3333-4333-8333-333333333333", "sideChat": True}
    chats = [chat, {**chat, "id": _CHAT}, {**chat, "id": f"import:{'x' * 40}"}, side]

    assert [history.link_chats(db, "alice", chats) for _ in range(2)] == [1, 0]
    row = db.get(AgentConversationModel, chat["id"])
    assert row is not None
    assert (row.username, row.title, row.last_seen_at == row.updated_at) == ("alice", "New", True)
    old = db.get(AgentConversationModel, _CHAT)
    assert old is not None
    assert old.title == "Old"
