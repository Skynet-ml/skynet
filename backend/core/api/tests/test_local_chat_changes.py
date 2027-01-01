"""The changes view and the branch picker of a local chat, over temporary repositories."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...local import chat_checkpoints
from ...local.t3.client import T3EngineError
from ...service_gateway.tests.chat_repo_rig import git
from ...storage.models import AgentConversationModel, Base, ChatWorktreeModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import chat_changes


class Rig:
    """A local chat in a temporary repository, and the routes of its owner."""

    def __init__(self, tmp_path: Path) -> None:
        """Make the repository, the chat and the server.

        Args:
            tmp_path: The test's folder.
        """
        self.folder = tmp_path / "shop"
        self.folder.mkdir()
        git(self.folder, "init", "-q", "-b", "main")
        self.write("a.txt", "one\ntwo\nthree\n")
        self.write(".gitignore", "build/\n")
        self.commit()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.chat("chat-1", self.folder)
        server = FastAPI()

        @server.exception_handler(DomainError)
        async def fail(_request: Any, error: DomainError) -> Any:
            """Answer an error as the app does.

            Returns:
                The response.
            """
            return JSONResponse({"code": error.code, "params": error.params}, status_code=error.status_code)

        router = chat_changes.create_chat_changes_router(job_store=SimpleNamespace(engine=self.engine))
        server.include_router(router)
        server.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username="alice", role="user", groups=()
        )
        self.client = TestClient(server)

    def write(self, name: str, text: str | bytes, folder: Path | None = None) -> None:
        """Write a file of the repository.

        Args:
            name: The path.
            text: The content.
            folder: Another folder.
        """
        (folder or self.folder).joinpath(name).write_bytes(text if isinstance(text, bytes) else text.encode())

    def commit(self) -> None:
        """Commit all files."""
        git(self.folder, "add", "-A")
        git(self.folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "work")

    def chat(self, name: str, folder: Path, activity: str | None = None, owner: str = "alice") -> None:
        """Add a local chat.

        Args:
            name: The id and the title.
            folder: Its project folder.
            activity: What its agent does.
            owner: Its owner.
        """
        with Session(self.engine) as session:
            session.add(
                AgentConversationModel(
                    id=name,
                    username=owner,
                    title=name,
                    repo_provider="local",
                    repo_path=str(folder),
                    activity=activity,
                    activity_at=datetime.now(UTC) if activity else None,
                )
            )
            session.commit()

    def changes(self, **params: Any) -> dict[str, Any]:
        """Read the changes.

        Args:
            **params: The query.

        Returns:
            The answer, with ``files`` by path.
        """
        response = self.client.get("/agent/conversations/chat-1/changes", params=params)
        assert response.status_code == 200, response.text
        return {**response.json(), "files": {file["path"]: file for file in response.json()["files"]}}

    def switch(self, branch: str, create: bool = False) -> Any:
        """Ask for another branch.

        Args:
            branch: The branch.
            create: Make it.

        Returns:
            The response.
        """
        return self.client.post("/agent/conversations/chat-1/branch", json={"branch": branch, "create": create})


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    """Give a local chat whose folder the user picked.

    Returns:
        The rig.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(
        chat_changes, "is_picked", lambda path, _state: Path(path).resolve().is_relative_to(tmp_path.resolve())
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    return Rig(tmp_path)


def test_uncommitted_files_show_and_the_index_stays(rig: Rig) -> None:
    """Check edited, new, deleted and ignored files, and that the read changes nothing in the repository."""
    rig.write("gone.txt", "bye\n")
    rig.commit()
    (rig.folder / "gone.txt").unlink()
    rig.write("a.txt", "one\nTWO\nthree\n")
    rig.write("new.txt", "hello\n")
    (rig.folder / "build").mkdir()
    rig.write("build/out.txt", "x\n")
    before = git(rig.folder, "status", "--porcelain")
    shown = rig.changes()
    assert {path: file["change"] for path, file in shown["files"].items()} == {
        "a.txt": "edited",
        "gone.txt": "removed",
        "new.txt": "added",
    }
    assert shown["files"]["a.txt"]["hunks"][0]["lines"] == [" one", "-two", "+TWO", " three"]
    assert (shown["repository"], shown["branch"], shown["folder"], shown["added"], shown["removed"]) == (
        "shop",
        "main",
        "",
        2,
        2,
    )
    assert git(rig.folder, "status", "--porcelain") == before


def test_against_a_branch_counts_commits_and_edits(rig: Rig) -> None:
    """Check that the base is the point where the folder left the branch, and that a bad name is refused."""
    git(rig.folder, "switch", "-qc", "work")
    rig.write("done.txt", "committed\n")
    rig.commit()
    rig.write("a.txt", "one\n")
    assert set(rig.changes()["files"]) == {"a.txt"}
    assert set(rig.changes(against="main")["files"]) == {"a.txt", "done.txt"}
    for name in ("nothing", "--output=x", "@{-1}", "main^"):
        response = rig.client.get("/agent/conversations/chat-1/changes", params={"against": name})
        assert (response.status_code, response.json()["code"]) == (409, "agent.changes.branch")


def test_one_turn_shows_only_its_own_files(rig: Rig) -> None:
    """Check that a turn is compared with the checkpoint before it, and a turn without one is refused."""
    assert asyncio.run(chat_checkpoints.capture(rig.folder, "chat-1", 0)) is not False
    rig.write("first.txt", "1\n")
    asyncio.run(chat_checkpoints.capture(rig.folder, "chat-1", 1))
    rig.write("second.txt", "2\n")
    asyncio.run(chat_checkpoints.capture(rig.folder, "chat-1", 2))
    rig.write("later.txt", "3\n")
    assert rig.changes()["turns"] == [1, 2]
    assert set(rig.changes(turn=1)["files"]) == {"first.txt"}
    assert set(rig.changes(turn=2)["files"]) == {"second.txt"}
    response = rig.client.get("/agent/conversations/chat-1/changes", params={"turn": 3})
    assert response.status_code == 409


def test_white_space_utf16_and_env_files(rig: Rig) -> None:
    """Check that white space can be left out, UTF-16 has lines, and a ``.env`` file never shows its lines."""
    rig.write("wide.txt", "old\n".encode("utf-16"))
    rig.commit()
    rig.write("a.txt", "one\n  two\nthree\n")
    rig.write("wide.txt", "new\n".encode("utf-16"))
    rig.write(".env", "KEY=secret\n")
    shown = rig.changes()
    assert shown["files"]["wide.txt"]["hunks"][0]["lines"] == ["-old", "+new"]
    assert (shown["files"][".env"]["note"], shown["files"][".env"]["hunks"]) == ("private", [])
    assert set(shown["files"]) == {"a.txt", "wide.txt", ".env"}
    assert set(rig.changes(ignore_space="true")["files"]) == {"wide.txt", ".env"}


def test_a_worktree_chat_reads_its_worktree(rig: Rig, tmp_path: Path) -> None:
    """Check that the main checkout's edits stay out, and a worktree that is not made yet shows nothing."""
    with Session(rig.engine) as session:
        session.add(ChatWorktreeModel(conversation_id="chat-1", username="alice", project_path=str(rig.folder)))
        session.commit()
    rig.write("main.txt", "x\n")
    assert rig.changes()["files"] == {}
    tree = tmp_path / "tree"
    git(rig.folder, "worktree", "add", "-q", "-b", "side", str(tree))
    with Session(rig.engine) as session:
        row = session.get(ChatWorktreeModel, "chat-1")
        assert row is not None
        row.worktree_path, row.base = str(tree), "main"
        session.commit()
    rig.write("side.txt", "y\n", tree)
    shown = rig.changes()
    assert (shown["branch"], set(shown["files"])) == ("side", {"side.txt"})
    assert rig.client.get("/agent/conversations/chat-1/branches").json()["base"] == "main"


def test_the_migration_can_be_missing(rig: Rig) -> None:
    """Check that a chat works in its project folder while the worktree table does not exist."""
    Base.metadata.tables[ChatWorktreeModel.__tablename__].drop(rig.engine)
    rig.write("new.txt", "x\n")
    assert set(rig.changes()["files"]) == {"new.txt"}


def test_no_repository_no_owner_and_no_pick(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the empty answer outside git, and the refusals."""
    plain = tmp_path / "plain"
    plain.mkdir()
    rig.chat("chat-2", plain)
    rig.chat("chat-3", rig.folder, owner="bob")
    assert rig.client.get("/agent/conversations/chat-2/changes").json()["file_count"] == 0
    assert rig.client.get("/agent/conversations/chat-2/branches").json()["git"] is False
    assert rig.client.get("/agent/conversations/chat-3/changes").status_code == 404
    assert rig.client.get("/agent/conversations/chat-3/branches").status_code == 404
    monkeypatch.setattr(chat_changes, "is_picked", lambda *_: False)
    assert rig.client.get("/agent/conversations/chat-1/changes").status_code == 400
    assert rig.switch("other", create=True).status_code == 400
    monkeypatch.setattr(settings, "local_mode", False)
    assert rig.client.get("/agent/conversations/chat-1/changes").json()["repository"] is None
    assert rig.switch("other", create=True).status_code == 404


def test_switch_and_create_run_no_hook(rig: Rig) -> None:
    """Check a new branch and the way back, with a hook in place that must not run."""
    hook = rig.folder / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\ntouch hooked\n")
    hook.chmod(0o755)
    assert rig.switch("feat/new", create=True).json()["current"] == "feat/new"
    assert rig.switch("main").json()["current"] == "main"
    assert not (rig.folder / "hooked").exists()
    for name, create in (("main", True), ("nothing", False), ("-f", False), ("-f", True), ("a..b", True)):
        response = rig.switch(name, create=create)
        assert (response.status_code, response.json()["code"]) == (409, "agent.branch.failed"), name


def test_git_refuses_a_switch_that_loses_an_edit(rig: Rig) -> None:
    """Check that the edit stays and the branch does not change."""
    git(rig.folder, "switch", "-qc", "other")
    rig.write("a.txt", "other\n")
    rig.commit()
    git(rig.folder, "switch", "-q", "main")
    rig.write("a.txt", "mine\n")
    assert rig.switch("other").status_code == 409
    assert (rig.folder / "a.txt").read_text() == "mine\n"
    assert git(rig.folder, "branch", "--show-current").strip() == "main"


def test_another_chat_at_work_in_the_checkout_stops_the_switch(rig: Rig, tmp_path: Path) -> None:
    """Check the guard for a chat in a subfolder, and that a chat in another worktree does not count."""
    tree = tmp_path / "tree"
    git(rig.folder, "worktree", "add", "-q", "-b", "side", str(tree))
    rig.chat("elsewhere", tree, activity="working")
    assert rig.switch("fine", create=True).status_code == 200
    (rig.folder / "sub").mkdir()
    rig.chat("neighbor", rig.folder / "sub", activity="working")
    response = rig.switch("main")
    assert (response.status_code, response.json()) == (
        409,
        {"code": "agent.branch.busy", "params": {"chat": "neighbor"}},
    )
    assert rig.client.get("/agent/conversations/chat-1/branches").json()["busy_chats"] == ["neighbor"]


class FakeEngine:
    """The chat list of the engine."""

    def __init__(self) -> None:
        """Start with no chat."""
        self.chats: list[dict[str, Any]] = []
        self.off = False

    def client(self) -> FakeEngine:
        """Return the client."""
        return self

    async def call(self, group: str, method: str) -> list[dict[str, Any]]:
        """List the chats.

        Args:
            group: The group.
            method: The method.

        Returns:
            The chats.

        Raises:
            T3EngineError: When the engine is off.
        """
        assert (group, method) == ("threads", "list")
        if self.off:
            raise T3EngineError("engine_off", "The engine is off.")
        return self.chats


def test_an_engine_chat_at_work_in_the_checkout_stops_the_switch(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat that only the engine has counts too, but not an idle one, one of another worktree, or a stopped engine."""
    engine = FakeEngine()
    monkeypatch.setattr(chat_changes, "get_engine", lambda: engine)
    tree = tmp_path / "tree"
    git(rig.folder, "worktree", "add", "-q", "-b", "side", str(tree))
    (rig.folder / "sub").mkdir()
    folder = str(rig.folder / "sub")
    neighbor = {"id": "e1", "title": "Engine chat", "folder": folder, "worktreePath": None, "status": "idle"}
    other = {"id": "e2", "title": "Other", "folder": folder, "worktreePath": str(tree), "status": "running"}
    engine.chats = [neighbor, other]
    assert rig.switch("fine", create=True).status_code == 200
    for status in ("running", "waiting"):
        neighbor["status"] = status
        response = rig.switch("main")
        assert (response.status_code, response.json()) == (
            409,
            {"code": "agent.branch.busy", "params": {"chat": "Engine chat"}},
        )
    assert rig.client.get("/agent/conversations/chat-1/branches").json()["busy_chats"] == ["Engine chat"]
    engine.off = True
    assert rig.switch("main").status_code == 200
