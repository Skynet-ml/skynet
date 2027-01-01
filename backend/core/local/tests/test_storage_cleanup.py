"""The storage cleanup removes only what deleted chats left, and only when nothing can be lost."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...api.auth import AuthenticatedUser, get_authenticated_user
from ...api.routers.local_upkeep import create_local_upkeep_router
from ...config import settings
from ...storage.models import AgentConversationModel, Base, ChatWorktreeModel
from .. import chat_checkpoints, storage_cleanup
from ..picked_folders import PICKED_FOLDERS_FILE
from ..t3 import worktree_folder


def _git(folder: Path, *arguments: str) -> str:
    """Run git in a test repository.

    Args:
        folder: The folder.
        *arguments: The command.

    Returns:
        The output.
    """
    identity = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    done = subprocess.run(["git", *identity, *arguments], cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class _World:
    """One project, its chats and its worktrees, all in a temporary folder."""

    def __init__(self, engine: Engine, project: Path) -> None:
        """Keep the parts.

        Args:
            engine: The chat database.
            project: The project folder.
        """
        self.engine, self.project = engine, project
        self.managed = Path.home() / ".skynet" / "worktrees" / "project"

    def add_chat(self, name: str) -> None:
        """Store a chat of the project.

        Args:
            name: Its id.
        """
        with Session(self.engine) as session:
            chat = AgentConversationModel(id=name, username="a", title=name, repo_provider="local")
            chat.repo_path = str(self.project)
            session.add(chat)
            session.commit()

    def delete_chat(self, name: str) -> None:
        """Delete a chat's row only, as a deletion that kept the worktree does.

        Args:
            name: Its id.
        """
        with Session(self.engine) as session:
            session.delete(session.get_one(AgentConversationModel, name))
            session.commit()

    def add_worktree(self, chat: str, folder: Path | None = None, hours: int = 2) -> Path:
        """Make a worktree on its own branch, and its record.

        Args:
            chat: The record's chat, which need not exist.
            folder: Another place than Skynet's folder.
            hours: The age of the record.

        Returns:
            The worktree.
        """
        folder = folder or self.managed / chat
        folder.parent.mkdir(parents=True, exist_ok=True)
        _git(self.project, "worktree", "add", "-q", "-b", chat, str(folder))
        with Session(self.engine) as session:
            session.add(
                ChatWorktreeModel(
                    conversation_id=chat,
                    username="a",
                    project_path=str(self.project),
                    worktree_path=str(folder),
                    branch=chat,
                    created_at=datetime.now(UTC) - timedelta(hours=hours),
                )
            )
            session.commit()
        return folder

    def refs(self) -> str:
        """List the checkpoint refs.

        Returns:
            Their names.
        """
        return _git(self.project, "for-each-ref", "--format=%(refname)", "refs/skynet/checkpoints")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    """Build a picked Git project with its own home and state folder.

    Args:
        tmp_path: Holds everything.
        monkeypatch: Points every setting into it.

    Yields:
        The world.
    """
    root = Path(os.path.realpath(tmp_path))
    home, state, project = root / "home", root / "state", root / "project"
    for folder in (home, state, project):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(state))
    monkeypatch.setattr(worktree_folder, "chat_folders", dict)
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(project)]))
    _git(project, "init", "-q", "-b", "main")
    (project / "a.txt").write_text("one\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "first")
    engine = create_engine(f"sqlite:///{root / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    yield _World(engine, project)
    engine.dispose()


def test_a_clean_worktree_of_a_deleted_chat_goes_and_its_branch_stays(world: _World) -> None:
    """Git forgets the worktree, and the branch with its commits is still there."""
    folder = world.add_worktree("gone")
    (folder / "b.txt").write_text("two\n")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "-m", "work")

    assert storage_cleanup.run(world.engine) == {"worktrees": [str(folder)], "kept": []}
    assert not folder.exists()
    assert _git(world.project, "log", "-1", "--format=%s", "gone") == "work"
    assert storage_cleanup.run(world.engine) == {"worktrees": [], "kept": []}


def test_a_worktree_with_something_to_lose_stays(world: _World) -> None:
    """Changed files, new files, a detached commit, another chat and a foreign folder each keep it."""
    changed, new, detached = (world.add_worktree(name) for name in ("changed", "new", "detached"))
    (changed / "a.txt").write_text("edited\n")
    (new / "note.txt").write_text("mine\n")
    _git(detached, "checkout", "-q", "--detach")
    foreign = world.add_worktree("foreign", world.project.parent / "elsewhere")
    shared = world.add_worktree("shared")
    world.add_chat("user")
    with Session(world.engine) as session:
        chat = session.get_one(AgentConversationModel, "user")
        chat.repo_path = str(shared)
        session.commit()

    report = storage_cleanup.run(world.engine)
    assert report["worktrees"] == []
    assert {kept["path"]: kept["reason"] for kept in report["kept"]} == {
        str(changed): "dirty",
        str(new): "dirty",
        str(detached): "no_branch",
        str(foreign): "not_managed",
        str(shared): "in_use",
    }
    assert (changed / "a.txt").read_text() == "edited\n"
    assert all(folder.is_dir() for folder in (new, detached, foreign, shared))


def test_a_live_chat_and_a_new_worktree_are_not_looked_at(world: _World) -> None:
    """A worktree can be older than its chat's row, so a new one waits."""
    world.add_chat("live")
    live, fresh = world.add_worktree("live"), world.add_worktree("fresh", hours=0)
    assert storage_cleanup.run(world.engine) == {"worktrees": [], "kept": []}
    assert live.is_dir()
    assert fresh.is_dir()


def test_only_checkpoints_of_a_chat_that_this_database_held_go(world: _World) -> None:
    """The refs of a live chat and of another installation's chat stay."""
    for chat in ("deleted", "live", "unknown"):
        asyncio.run(chat_checkpoints.capture(world.project, chat, 0))
    world.add_chat("deleted")
    world.add_chat("live")
    storage_cleanup.run(world.engine)
    before = world.refs().splitlines()
    assert len(before) == 3

    world.delete_chat("deleted")
    storage_cleanup.run(world.engine)
    after = world.refs().splitlines()
    assert len(after) == 2
    assert set(after) < set(before)
    asyncio.run(chat_checkpoints.delete(world.project, "live"))
    asyncio.run(chat_checkpoints.delete(world.project, "unknown"))
    assert world.refs() == ""


def test_the_timer_does_nothing_until_the_user_turns_it_on(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch is off at first."""
    monkeypatch.setattr(storage_cleanup, "START_SECONDS", 0.01)
    monkeypatch.setattr(storage_cleanup, "INTERVAL_SECONDS", 0.01)
    folder = world.add_worktree("gone")
    timer = storage_cleanup.StorageCleanupTimer(world.engine)
    timer.start()
    try:
        time.sleep(0.2)
        assert folder.is_dir()
        assert not (Path(settings.local_state_dir) / storage_cleanup.KNOWN_FILE).exists()
        storage_cleanup.set_enabled(True)
        for _ in range(200):
            if not folder.exists():
                break
            time.sleep(0.02)
        assert not folder.exists()
    finally:
        timer.stop()


def test_the_routes(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switches start as T3's, except the cleanup, and a run by hand needs no switch."""
    app = FastAPI()
    app.include_router(create_local_upkeep_router(job_store=SimpleNamespace(engine=world.engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("a", "user", ())
    http = TestClient(app)
    assert http.get("/local/upkeep/storage-cleanup").json() == {"enabled": False}
    assert http.get("/local/upkeep/chat-restart").json() == {"enabled": True}
    folder = world.add_worktree("gone")
    assert http.post("/local/upkeep/storage-cleanup/run").json() == {"worktrees": [str(folder)], "kept": []}
    for name, wanted in (("storage-cleanup", True), ("chat-restart", False)):
        url = f"/local/upkeep/{name}"
        assert http.put(url, json={"enabled": wanted}).json() == {"enabled": wanted}
        assert http.get(url).json() == {"enabled": wanted}


@pytest.mark.parametrize("reason", ["in_use", "failed"])
def test_a_worktree_with_a_chat_of_the_engine_stays(
    world: _World, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """The engine's chats are not in this database, and without its answer nobody knows."""
    folder = world.add_worktree("gone")
    known = {"in_use": {"other": str(folder)}, "failed": None}[reason]
    monkeypatch.setattr(worktree_folder, "chat_folders", lambda: known)
    assert storage_cleanup.run(world.engine) == {"worktrees": [], "kept": [{"path": str(folder), "reason": reason}]}
    assert folder.is_dir()
