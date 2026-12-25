"""Race the saves of chat workspaces with every path that deletes them, on real PostgreSQL row locks (SKY-1403).

Every path takes its locks in one order: the chats, their workspaces, then the
packs, each in key order. Runs only against an explicitly disposable database
named by ``APP_BUDGET_TEST_DB_URL``; each test works in its own schema.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, select, text
from sqlalchemy.orm import Session

from ...config import app_env
from ...service_gateway.agents.chat_workspace import RepoChoice, SavedWorkspace, SupersededError, WorkspaceStore
from ...storage.models import (
    AgentConversationModel,
    Base,
    ChatShareGrantModel,
    ChatWorkspaceModel,
    StoragePackModel,
    TreeObjectModel,
    chat_owner,
)
from ...storage.object_store import LocalObjectStore
from ..account_data_service import delete_account
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import agent_history, chat_share

TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

# How long a path keeps its first lock for the other path to take one too.
_HOLD_SECONDS = 1.0


class _Race:
    """Run two paths, and let each keep its first workspace or pack lock until the other has one too."""

    def __init__(self, engine: Engine, deleter: str) -> None:
        """Watch the locks of the two paths.

        Args:
            engine: The test engine.
            deleter: Which path deletes, ``first`` or ``second``; a route runs its statements in a thread of the server.
        """
        self.deleter = deleter
        self.held = {"first": threading.Event(), "second": threading.Event()}
        self.errors: dict[str, BaseException | None] = {}
        event.listen(engine, "after_cursor_execute", self._executed)

    def _executed(self, _conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Hold the thread at its first lock on a workspace or a pack.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The statement that ran.
            _rest: The other event arguments.
        """
        if "FOR UPDATE" in statement and ("FROM chat_workspaces" in statement or "FROM storage_packs" in statement):
            self.hold()

    def hold(self) -> None:
        """Say that this path has its first lock, and wait a moment for the other one."""
        name = threading.current_thread().name
        name = name if name in self.held else self.deleter
        if self.held[name].is_set():
            return
        self.held[name].set()
        self.held["second" if name == "first" else "first"].wait(_HOLD_SECONDS)

    def _run(self, path: Callable[[], object]) -> None:
        """Run one path and keep its error.

        Args:
            path: The path.
        """
        name = threading.current_thread().name
        try:
            path()
            self.errors[name] = None
        except BaseException as error:
            self.errors[name] = error

    def run(self, first: Callable[[], object], second: Callable[[], object]) -> dict[str, BaseException | None]:
        """Start the second path when the first one has its first lock.

        Args:
            first: The path that takes its first lock first.
            second: The other path.

        Returns:
            The error of each path, or None.
        """
        one = threading.Thread(target=self._run, args=(first,), name="first", daemon=True)
        two = threading.Thread(target=self._run, args=(second,), name="second", daemon=True)
        one.start()
        assert self.held["first"].wait(10)
        two.start()
        for thread in (one, two):
            thread.join(20)
            assert not thread.is_alive()
        return self.errors


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Give each race its own schema with alice's chats ``c-1`` to ``c-3``; bob is an editor of ``c-1``.

    Yields:
        An engine whose search path is the new schema.
    """
    schema = f"chat_workspace_test_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    eng = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        # The database can have the same tables in public, which the search path also shows.
        Base.metadata.create_all(eng, checkfirst=False)
        now = datetime.now(UTC)
        with Session(eng) as session:
            for chat in ("c-1", "c-2", "c-3"):
                session.add(AgentConversationModel(id=chat, username="alice", title="", created_at=now, updated_at=now))
            session.flush()
            for user, role in (("bob", "editor"),):
                session.add(
                    ChatShareGrantModel(
                        conversation_id="c-1", grantee_username=user, role=role, created_by="alice", created_at=now
                    )
                )
            session.commit()
        yield eng
    finally:
        eng.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def client(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Mount the chat routes for alice, with no sandbox to stop.

    Args:
        engine: The database.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The client.
    """
    monkeypatch.setattr(agent_history, "stop_deleted_chat", lambda *_args: None)
    monkeypatch.setattr(chat_share, "stop_chat_runner", lambda *_args: None)
    app = FastAPI()
    store: Any = SimpleNamespace(engine=engine)
    app.include_router(chat_share.create_chat_share_router(job_store=store))
    app.include_router(agent_history.create_agent_history_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return TestClient(app)


def _choice() -> RepoChoice:
    """Return the selected repository.

    Returns:
        The choice.
    """
    return RepoChoice("acme/shop", "dev", "ok", commit="c" * 40)


def _open(engine: Engine, folder: Path, chat: str, packs: str) -> tuple[WorkspaceStore, SavedWorkspace]:
    """Open a workspace that has one old object in each named pack.

    Args:
        engine: The database.
        folder: The pack store's folder.
        chat: The chat.
        packs: One letter for each pack.

    Returns:
        The store and the saved state.
    """
    store = WorkspaceStore(engine, LocalObjectStore(folder), "alice", chat)
    saved = store.claim(_choice(), "box")
    _point(engine, chat_owner(saved.id), packs)
    return store, saved


def _point(engine: Engine, owner: str, packs: str) -> None:
    """Give an owner one object in each named pack, as a compactor merge leaves them.

    Args:
        engine: The database.
        owner: The owner of the objects.
        packs: One letter for each pack.
    """
    with Session(engine) as session:
        for pack in packs:
            if session.get(StoragePackModel, pack) is None:
                session.add(StoragePackModel(pack_key=pack, worker_id="w", byte_size=10))
                session.flush()
            session.add(
                TreeObjectModel(
                    object_id=pack * 64, username=owner, pack_key=pack, pack_offset=0, pack_length=1, byte_size=1
                )
            )
        session.commit()


def _save(race: _Race, opened: tuple[WorkspaceStore, SavedWorkspace]) -> None:
    """Save a state that uses none of the old objects.

    Args:
        race: The race; the save holds at its workspace lock.
        opened: The workspace.
    """
    store, saved = opened

    def commands() -> list[dict[str, str]]:
        """Hold the save when it has the workspace's lock.

        Returns:
            No command.
        """
        race.hold()
        return []

    store.save(saved, "box", lambda _trees: (saved, set()), commands)


def _delete_account(engine: Engine) -> None:
    """Delete alice's account in one transaction.

    Args:
        engine: The database.
    """
    with Session(engine) as session:
        delete_account(session, "alice")
        session.commit()


def _left(engine: Engine) -> set[str]:
    """Return the chats that still have a workspace or saved objects.

    Args:
        engine: The database.

    Returns:
        The workspaces' chats, and the owner of each object with no workspace.
    """
    with Session(engine) as session:
        chats = {row.id: row.conversation_id for row in session.scalars(select(ChatWorkspaceModel))}
        owners = session.scalars(select(TreeObjectModel.username).distinct()).all()
    names = {chat_owner(workspace): chat for workspace, chat in chats.items()}
    return {*chats.values(), *(names.get(owner, owner) for owner in owners)}


@pytest.mark.parametrize("save_first", [True, False])
@pytest.mark.parametrize("path", ["account", "chat", "bulk", "transfer"])
def test_a_save_and_a_delete_never_deadlock(
    engine: Engine, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, save_first: bool
) -> None:
    """A save and each path that deletes the workspace both end, also when they share a pack with the account.

    Args:
        engine: The database.
        client: The chat routes.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch fixture.
        path: What deletes the workspace.
        save_first: The save takes its first lock first.
    """
    monkeypatch.setattr("core.storage.tree_purge.bucket_deleter", lambda: lambda _keys: None)
    opened = _open(engine, tmp_path, "c-1", "ab")
    _open(engine, tmp_path, "c-2", "ab")
    _point(engine, "alice", "ab")
    race = _Race(engine, "second" if save_first else "first")
    chat = "/agent/conversations"
    deletes: dict[str, Callable[[], object]] = {
        "account": lambda: _delete_account(engine),
        "chat": lambda: client.delete(f"{chat}/c-1").raise_for_status(),
        "bulk": lambda: client.post(f"{chat}/bulk-delete", json={"ids": ["c-2", "c-1"]}).raise_for_status(),
        "transfer": lambda: client.post(f"{chat}/c-1/sharing/transfer", json={"username": "bob"}).raise_for_status(),
    }

    def save() -> None:
        """Save the workspace."""
        _save(race, opened)

    errors = race.run(*((save, deletes[path]) if save_first else (deletes[path], save)))

    saved, deleted = (errors["first"], errors["second"]) if save_first else (errors["second"], errors["first"])
    assert deleted is None
    # A save that comes after the delete finds no workspace.
    assert saved is None if save_first else isinstance(saved, SupersededError)
    assert _left(engine) == {"account": set(), "bulk": {"alice"}}.get(path, {"alice", "c-2"})


@pytest.mark.parametrize("save_first", [True, False])
def test_a_bulk_delete_locks_the_shared_packs_in_key_order(
    engine: Engine, client: TestClient, tmp_path: Path, save_first: bool
) -> None:
    """Two chats that use the packs b and a, in this order, never deadlock with a save that uses both.

    Args:
        engine: The database.
        client: The chat routes.
        tmp_path: Pytest's temporary folder.
        save_first: The save takes its first lock first.
    """
    opened = [_open(engine, tmp_path, chat, "") for chat in ("c-1", "c-2")]
    for (_, saved), pack in zip(sorted(opened, key=lambda item: item[1].id), "ba", strict=True):
        _point(engine, chat_owner(saved.id), pack)
    other = _open(engine, tmp_path, "c-3", "ab")
    race = _Race(engine, "second" if save_first else "first")

    def pause(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Give the other path time after each pack lock.

        Args:
            _conn: The connection.
            _cursor: The cursor.
            statement: The statement that ran.
            _rest: The other event arguments.
        """
        if "FOR UPDATE" in statement and "FROM storage_packs" in statement:
            time.sleep(0.4)

    event.listen(engine, "after_cursor_execute", pause)

    def delete() -> None:
        """Delete both chats."""
        client.post("/agent/conversations/bulk-delete", json={"ids": ["c-1", "c-2"]}).raise_for_status()

    def save() -> None:
        """Save the third chat."""
        _save(race, other)

    errors = race.run(*((save, delete) if save_first else (delete, save)))

    assert errors == {"first": None, "second": None}
    assert _left(engine) == {"c-3"}


def test_a_sandbox_that_opens_during_a_transfer_gets_no_workspace(
    engine: Engine, client: TestClient, tmp_path: Path
) -> None:
    """The old owner's sandbox waits for the transfer and then makes no workspace in the new owner's chat.

    Args:
        engine: The database.
        client: The chat routes.
        tmp_path: Pytest's temporary folder.
    """
    store = WorkspaceStore(engine, LocalObjectStore(tmp_path), "alice", "c-1")
    race = _Race(engine, "first")

    def transfer() -> None:
        """Give the chat to bob."""
        client.post("/agent/conversations/c-1/sharing/transfer", json={"username": "bob"}).raise_for_status()

    errors = race.run(transfer, lambda: store.claim(_choice(), "box"))

    assert errors["first"] is None
    assert isinstance(errors["second"], SupersededError)
    assert _left(engine) == set()
