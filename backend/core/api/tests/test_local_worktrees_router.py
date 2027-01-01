"""Worktree chats of the desktop app: the ``/local/worktrees`` routes, the first turn, rewind and deletion."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...config import settings
from ...local import app_terminal, chat_worktrees, worktrees, wsl_engine
from ...local.picked_folders import PICKED_FOLDERS_FILE, is_picked
from ...local.t3 import worktree_folder
from ...local.t3.client import T3EngineError
from ...local.tests.fake_wsl import turn_on
from ...platform_compat import IS_WINDOWS
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, ChatWorktreeModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers import local_worktrees as local_worktrees_mod
from ..routers.agent_history import create_agent_history_router
from ..routers.chat_rewind import create_chat_rewind_router
from ..routers.connectors import create_connectors_router
from ..routers.local_terminal import create_local_terminal_router
from ..routers.local_worktrees import create_local_worktrees_router

_PICK = "claude-code/claude-haiku-5-5"


def _git(folder: Path | str, *arguments: str) -> str:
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


def _runs(pid: int) -> bool:
    """Tell whether a process still runs.

    Args:
        pid: The process.

    Returns:
        False when it is gone.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class _App:
    """The routes over one database, with a caller that a test can change."""

    def __init__(self, engine: Engine, project: Path) -> None:
        """Mount the routers.

        Args:
            engine: The chat database.
            project: The picked project folder.
        """
        self.engine, self.project, self.user = engine, project, "alice"
        self.folders: list[str | None] = []
        self.writes: dict[str, str] = {}
        app = FastAPI()
        store = SimpleNamespace(engine=engine)
        app.include_router(agent_mod.create_generalist_agent_router(job_store=store))
        app.include_router(create_agent_history_router(job_store=store))
        app.include_router(create_chat_rewind_router(job_store=store))
        app.include_router(create_connectors_router(job_store=store))
        app.include_router(create_local_worktrees_router(job_store=store))
        app.include_router(create_local_terminal_router(job_store=store))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username=self.user, role="user", groups=()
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

        self.http = TestClient(app)

    async def run_turn(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Stand in for the CLI: note the folder, and write the files that the test asked for.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The reply.
        """
        folder = kwargs["wizard_state"].get("repo_path")
        self.folders.append(folder)
        for name, text in self.writes.items():
            (Path(str(folder)) / name).write_text(text)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    def workspace(self, **fields: Any) -> dict[str, Any]:
        """Build a worktree binding of the project.

        Args:
            **fields: The fields to change.

        Returns:
            The binding.
        """
        return {"repo_provider": "local", "repo_path": str(self.project), "env_mode": "worktree", **fields}

    def turn(self, chat: str | None = None, text: str = "Fix the login page", **workspace: Any) -> list[dict[str, Any]]:
        """Send one message.

        Args:
            chat: The chat; ``None`` starts a new one in a worktree.
            text: The message.
            **workspace: Fields of the new chat's binding.

        Returns:
            The events, each with its name and its data.
        """
        body: dict[str, Any] = {"user_message": text, "chat_history": [], "wizard_state": {}, "model": _PICK}
        body |= {"conversation_id": chat} if chat else {"workspace": self.workspace(**workspace)}
        response = self.http.post("/optimizations/generalist-agent", json=body)
        assert response.status_code == 200, response.text
        events = []
        for block in response.text.replace("\r\n", "\n").split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
            if "event" in fields:
                events.append({"event": fields["event"], "data": json.loads(fields.get("data", "null"))})
        return events

    def start(self, **workspace: Any) -> tuple[str, Path]:
        """Start a worktree chat.

        Args:
            **workspace: Fields of the binding.

        Returns:
            The chat and its worktree.
        """
        self.turn(**workspace)
        with Session(self.engine) as session:
            row = session.query(ChatWorktreeModel).order_by(ChatWorktreeModel.created_at.desc()).first()
            assert row is not None
            assert row.worktree_path
            return row.conversation_id, Path(row.worktree_path)

    def chats(self) -> list[str]:
        """List the stored chats.

        Returns:
            Their ids.
        """
        with Session(self.engine) as session:
            return [row.id for row in session.query(AgentConversationModel)]

    def delete(self, chat: str, force: bool = False) -> tuple[int, str | None]:
        """Ask for a worktree's deletion.

        Args:
            chat: The chat.
            force: Whether the user agreed to lose work.

        Returns:
            The status and the error's code.
        """
        response = self.http.request("DELETE", f"/local/worktrees/conversations/{chat}", json={"force": force})
        return response.status_code, response.json()["code"] if response.status_code != 204 else None


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_App]:
    """Serve the desktop routes for one picked Git project, with a fake CLI.

    Args:
        tmp_path: Holds the home folder, the app data and the project.
        monkeypatch: Points every setting into it.

    Yields:
        The app.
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
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda *_a, **_k: None)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_a, **_k: None)
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(project)]))
    _git(project, "init", "-q", "-b", "main")
    (project / "a.txt").write_text("one\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "first")
    engine = create_engine(f"sqlite:///{root / 'chat.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(engine)
    built = _App(engine, project)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", built.run_turn)
    with built.http:
        yield built
    engine.dispose()


def test_the_first_message_makes_the_worktree_and_names_its_branch(app: _App) -> None:
    """The CLI works in a new worktree; the project folder keeps its branch and has no new file."""
    app.writes = {"new.txt": "x"}
    events = app.turn()

    assert [e["data"]["message"] for e in events if e["event"] == "provider_notice"] == [chat_worktrees.CREATING]
    [chat] = app.chats()
    folder = Path(str(app.folders[0]))
    assert folder.is_relative_to(Path.home() / ".skynet" / "worktrees" / "project")
    assert (folder / "new.txt").exists()
    assert not (app.project / "new.txt").exists()
    assert _git(folder, "branch", "--show-current") == "fix-the-login-page"
    workspace = app.http.get(f"/agent/conversations/{chat}").json()["workspace"]
    assert workspace["repo_path"] == str(app.project)
    assert (workspace["env_mode"], workspace["worktree_path"]) == ("worktree", str(folder))
    assert workspace["worktree_branch"] == "fix-the-login-page"

    app.turn(chat, "again")
    assert app.folders[1] == str(folder)


def test_options_list_the_branches_and_the_worktrees(app: _App) -> None:
    """The composer sees the branches with their worktrees; a folder that is not picked stays closed."""
    _, folder = app.start()
    answer = app.http.get("/local/worktrees/options", params={"path": str(app.project)}).json()
    assert (answer["git"], answer["current_branch"], answer["default_base"]) == (True, "main", None)
    paths = {branch["name"]: branch["worktree_path"] for branch in answer["branches"]}
    assert paths["fix-the-login-page"] == str(folder)
    foreign = app.http.get("/local/worktrees/options", params={"path": str(app.project.parent)})
    assert foreign.status_code == 400


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_project_in_wsl_gets_its_branches_from_the_engine(app: _App, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git does not run on Windows for a Linux folder, and its settings have a name of their own."""
    linux = app.project.parent / "linux"
    linux.mkdir()
    project = turn_on(monkeypatch, linux) / "app"
    project.mkdir()
    state = Path(settings.local_state_dir)
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(app.project), wsl_engine.windows_name(str(project))]))
    keys = ("name", "isRemote", "current", "isDefault", "worktreePath")
    refs = [
        ("old", False, False, False, "/trees/old"),
        ("main", False, False, True, None),
        ("now", False, True, False, str(project)),
        ("origin/main", True, False, True, None),
        ("origin/far", True, False, False, None),
    ]
    calls: list[tuple[str, ...]] = []
    failure: list[T3EngineError] = []

    async def call(*args: str) -> list[dict[str, Any]]:
        """Answer as the engine.

        Args:
            *args: The method and its arguments.

        Returns:
            The branches.
        """
        calls.append(args)
        if failure:
            raise failure[0]
        return [dict(zip(keys, ref, strict=True)) for ref in refs]

    client = SimpleNamespace(call=call)
    monkeypatch.setattr(local_worktrees_mod, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    monkeypatch.setattr(worktrees, "options", None)
    query = {"path": str(project)}
    answer = app.http.get("/local/worktrees/options", params=query).json()
    assert calls == [("worktrees", "listRefs", str(project))]
    assert (answer["git"], answer["current_branch"], answer["default_base"]) == (True, "now", "main")
    rows = [(row["name"], row["remote"], row["worktree_path"]) for row in answer["branches"]]
    assert rows == [
        ("now", False, None),
        ("main", False, None),
        ("old", False, "/trees/old"),
        ("origin/far", True, None),
    ]

    own = {"default_env_mode": "worktree", "setup_command": "make"}
    assert app.http.put("/local/worktrees/project", params=query, json=own).json() == own
    assert app.http.get("/local/worktrees/project", params=query).json() == own
    assert list(json.loads((state / "worktrees.json").read_text())["projects"]) == [
        wsl_engine.windows_name(str(project))
    ]

    for route in ("options", "project"):
        for closed in (project.parent, app.project):
            refused = app.http.get(f"/local/worktrees/{route}", params={"path": str(closed)})
            assert (refused.status_code, refused.json()["code"]) == (400, "local.folder_not_picked")
    failure.append(T3EngineError("internal", "no"))
    assert app.http.get("/local/worktrees/options", params=query).status_code == 502


def test_settings_are_stored(app: _App) -> None:
    """The settings default to the project folder and keep what the user chose."""
    url = "/local/worktrees/settings"
    assert app.http.get(url).json() == {
        "default_env_mode": "local",
        "start_from_origin": False,
        "worktrees_directory": "",
    }
    wanted = {"default_env_mode": "worktree", "start_from_origin": True, "worktrees_directory": ""}
    assert app.http.put(url, json=wanted).json() == wanted
    assert app.http.get(url).json() == wanted
    assert app.http.put(url, json={**wanted, "worktrees_directory": "relative"}).status_code == 422
    project, params = "/local/worktrees/project", {"path": str(app.project)}
    assert app.http.get(project, params=params).json() == {"default_env_mode": None, "setup_command": None}
    own = {"default_env_mode": "local", "setup_command": "npm ci"}
    assert app.http.put(project, params=params, json=own).json() == own


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_the_folder_for_worktrees_is_one_of_the_engines_system(app: _App, monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux and this computer keep a folder each, and a path of the other system is refused."""
    url = "/local/worktrees/settings"
    wanted = {"default_env_mode": "worktree", "start_from_origin": False}
    here = str(app.project.parent / "trees")
    assert app.http.put(url, json={**wanted, "worktrees_directory": here}).status_code == 200
    linux = app.project.parent / "linux"
    linux.mkdir()
    with monkeypatch.context() as patch:
        home = str(turn_on(patch, linux))
        assert app.http.get(url).json() == {**wanted, "worktrees_directory": ""}
        for folder in ("~/trees", "/srv/it's $(x)", ""):
            answer = app.http.put(url, json={**wanted, "worktrees_directory": folder})
            assert (answer.status_code, app.http.get(url).json()["worktrees_directory"]) == (200, folder)
        refused = (
            "C:\\trees",
            "\\\\wsl.localhost\\Ubuntu\\trees",
            "trees",
            "/",
            home,
            str(Path(home).parent),
            "/srv/../etc",
        )
        for folder in (*refused, "~", "/srv/a\nb"):
            assert app.http.put(url, json={**wanted, "worktrees_directory": folder}).status_code == 422, folder
    assert app.http.get(url).json()["worktrees_directory"] == here


@pytest.mark.skipif(IS_WINDOWS, reason="Windows finds the others only through a parent that still runs")
def test_a_stop_reaches_what_an_ended_setup_command_left(app: _App) -> None:
    """A server that the command put in the background would hold the folder that goes away."""
    app.http.put(
        "/local/worktrees/project",
        params={"path": str(app.project)},
        json={"default_env_mode": None, "setup_command": "sleep 60 & echo $! > left.tmp; mv left.tmp left"},
    )
    setup = worktrees.start_setup(str(app.project), str(app.project))
    assert setup is not None
    for _ in range(100):
        if (app.project / "left").exists():
            break
        time.sleep(0.05)
    # The command ends now. ``wait`` would free its process id, which the app never does.
    time.sleep(0.5)
    left = int((app.project / "left").read_text())
    try:
        worktrees.stop_setup(str(app.project))
        for _ in range(100):
            if not _runs(left):
                break
            time.sleep(0.05)
        assert not _runs(left)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(left, signal.SIGKILL)


def test_the_setup_command_runs_in_the_worktree_and_its_failure_changes_nothing(app: _App) -> None:
    """The command gets the two folders, and the turn goes on although it fails."""
    command = 'printf "%s\\n%s" "$SKYNET_PROJECT_ROOT" "$SKYNET_WORKTREE_PATH" > made.tmp; mv made.tmp made; exit 3'
    app.http.put(
        "/local/worktrees/project",
        params={"path": str(app.project)},
        json={"default_env_mode": None, "setup_command": command},
    )
    events = app.turn()
    notes = [e["data"]["message"] for e in events if e["event"] == "provider_notice"]
    assert notes == [chat_worktrees.CREATING, chat_worktrees.RUNNING_SETUP]
    assert "done" in [event["event"] for event in events]
    folder = Path(str(app.folders[0]))
    for _ in range(100):
        if (folder / "made").exists():
            break
        time.sleep(0.05)
    assert (folder / "made").read_text().splitlines() == [str(app.project), str(folder)]


@pytest.mark.parametrize("kind", ["foreign", "main", "other-repository", "removed", "relative"])
def test_a_first_message_refuses_a_path_that_is_no_worktree(app: _App, kind: str) -> None:
    """Only an entry of Git's own list is a worktree, and no chat starts for another path."""
    other = app.project.parent / "other"
    other.mkdir()
    gone = app.project.parent / "gone"
    if kind == "other-repository":
        _git(other, "init", "-q")
    if kind == "removed":
        _git(app.project, "worktree", "add", "-q", "-b", "gone", str(gone))
        gone.rename(app.project.parent / "moved")
    paths = {"main": app.project, "removed": gone, "relative": Path("project")}
    body = {
        "user_message": "hi",
        "chat_history": [],
        "wizard_state": {},
        "model": _PICK,
        "workspace": app.workspace(worktree_path=str(paths.get(kind, other))),
    }
    response = app.http.post("/optimizations/generalist-agent", json=body)
    assert (response.status_code, response.json()["code"]) == (422, "agent.worktree.invalid")
    assert app.chats() == []
    assert app.folders == []


def test_a_symlink_leads_to_the_real_worktree_only(app: _App) -> None:
    """A link to a worktree binds the real folder; a link to another folder is refused."""
    real = app.project.parent / "tree"
    _git(app.project, "worktree", "add", "-q", "-b", "topic", str(real))
    link, bad = app.project.parent / "link", app.project.parent / "bad"
    link.symlink_to(real)
    bad.symlink_to(app.project.parent / "home")
    assert worktrees.find_reusable(app.project, str(bad)) is None
    _, folder = app.start(worktree_path=str(link))
    assert folder == real
    assert app.folders == [str(real)]
    assert _git(real, "branch", "--show-current") == "topic"


def test_the_agent_writes_a_fake_list_entry_and_opens_nothing(app: _App) -> None:
    """A folder that Git's list names but that is not this repository's worktree stays closed."""
    real, victim = app.project.parent / "tree", app.project.parent / "victim"
    _git(app.project, "worktree", "add", "-q", "-b", "topic", str(real))
    victim.mkdir()
    (app.project / ".git" / "worktrees" / "tree" / "gitdir").write_text(f"{victim}/.git\n")
    assert worktrees.find_reusable(app.project, str(victim)) is None


def test_the_place_is_locked_after_the_first_message(app: _App) -> None:
    """A PATCH can send the same binding again, but it cannot move the chat."""
    chat, folder = app.start()
    url = f"/agent/conversations/{chat}"
    same = app.http.patch(url, json={"workspace": app.workspace(worktree_path=str(folder))})
    assert same.status_code == 200, same.text
    for changed in (app.workspace(env_mode="local"), app.workspace(worktree_base="dev"), None):
        refused = app.http.patch(url, json={"workspace": changed})
        assert (refused.status_code, refused.json()["code"]) == (409, "agent.workspace.locked")


def test_a_failed_first_turn_leaves_no_chat_and_no_worktree(app: _App) -> None:
    """The message goes back to the composer, so the server keeps nothing of the attempt."""
    _git(app.project, "update-ref", "-d", "refs/heads/main")
    events = app.turn()
    [error] = [e["data"] for e in events if e["event"] == "error"]
    assert error["code"] == "agent.worktree.create_failed"
    assert error["error"]
    assert app.chats() == []
    assert app.folders == []
    with Session(app.engine) as session:
        assert session.query(ChatWorktreeModel).count() == 0
        assert session.query(AgentMessageModel).count() == 0
    assert len(_git(app.project, "worktree", "list").splitlines()) == 1
    assert _git(app.project, "branch", "--format=%(refname:short)") == ""


def test_a_half_made_worktree_is_undone(app: _App, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the save fails after Git made the worktree, both the folder and the branch go."""

    def broken(*_args: Any) -> None:
        """Fail to save.

        Args:
            *_args: Unused.

        Raises:
            OSError: Always.
        """
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(worktrees, "record_worktree", broken)
    with pytest.raises(worktrees.WorktreeError, match="No space left") as caught:
        worktrees.create(str(app.project), None, False)
    assert caught.value.code == "agent.worktree.create_failed"
    assert len(_git(app.project, "worktree", "list").splitlines()) == 1
    assert _git(app.project, "branch", "--format=%(refname:short)") == "main"
    assert list((Path.home() / ".skynet" / "worktrees" / "project").iterdir()) == []


def test_a_missing_foreign_worktree_keeps_the_chat_and_its_history(app: _App) -> None:
    """The next turn gives an error, never the project folder; only the new message goes back."""
    real = app.project.parent / "tree"
    _git(app.project, "worktree", "add", "-q", "-b", "topic", str(real))
    chat, _ = app.start(worktree_path=str(real))
    real.rename(app.project.parent / "moved")
    [error] = [e["data"] for e in app.turn(chat, "second") if e["event"] == "error"]
    assert error["code"] == "agent.worktree.missing"
    assert app.folders == [str(real)]
    with Session(app.engine) as session:
        texts = [row.content for row in session.query(AgentMessageModel).order_by(AgentMessageModel.id)]
    assert texts == ["Fix the login page", "ok"]


def test_a_removed_worktree_of_skynet_is_made_again(app: _App) -> None:
    """The next turn gets the folder back on the same branch."""
    chat, folder = app.start()
    assert app.delete(chat) == (204, None)
    assert not folder.exists()
    assert app.http.get(f"/local/worktrees/conversations/{chat}").json() is None
    events = app.turn(chat, "second")
    assert "done" in [event["event"] for event in events]
    assert app.folders == [str(folder)] * 2
    assert _git(folder, "branch", "--show-current") == "fix-the-login-page"


def test_the_worktree_can_go_after_its_chat_and_the_branch_stays(app: _App) -> None:
    """The record outlives the chat until the worktree is deleted; nobody else can use it."""
    chat, folder = app.start()
    assert app.http.get(f"/local/worktrees/conversations/{chat}").json() == {
        "worktree_path": str(folder),
        "branch": "fix-the-login-page",
        "only_chat": True,
        "dirty": False,
    }
    assert app.http.delete(f"/agent/conversations/{chat}").is_success
    assert folder.exists()
    app.user = "mallory"
    assert app.delete(chat, force=True) == (404, "agent.conversation.not_found")
    assert app.http.get(f"/local/worktrees/conversations/{chat}").status_code == 404
    app.user = "alice"
    assert app.delete(chat) == (204, None)
    assert not folder.exists()
    assert "fix-the-login-page" in _git(app.project, "branch")
    assert app.delete(chat) == (404, "agent.conversation.not_found")
    assert app.delete("unknown") == (404, "agent.conversation.not_found")


def test_uncommitted_work_needs_force(app: _App) -> None:
    """An untracked file stops the deletion until the user agrees."""
    app.writes = {"new.txt": "x"}
    chat, folder = app.start()
    assert app.delete(chat) == (409, "agent.worktree.dirty")
    assert folder.exists()
    assert app.delete(chat, force=True) == (204, None)
    assert not folder.exists()


def test_a_fork_shares_the_worktree(app: _App) -> None:
    """While two chats share it, nobody deletes it, also with force, and no chat restores files there."""
    app.writes = {"a.txt": "two\n"}
    chat, folder = app.start()
    rewind = f"/agent/conversations/{chat}/rewind"
    assert app.http.get(rewind, params={"user_turns": 0}).json()["files"] is True
    answer = app.http.post(f"/agent/conversations/{chat}/fork", json={"user_turns": 1})
    assert answer.is_success, answer.text
    fork = answer.json()["id"]
    assert app.http.get(f"/agent/conversations/{fork}").json()["workspace"]["worktree_path"] == str(folder)
    for one in (chat, fork):
        assert app.delete(one, force=True) == (409, "agent.worktree.in_use")
        options = app.http.get(f"/agent/conversations/{one}/rewind", params={"user_turns": 0}).json()
        assert options["files"] is False
        assert app.http.get(f"/local/worktrees/conversations/{one}").json()["only_chat"] is False
    assert folder.exists()
    app.http.delete(f"/agent/conversations/{fork}")
    assert app.delete(chat, force=True) == (204, None)


def test_a_worktree_that_skynet_did_not_make_stays(app: _App) -> None:
    """A chat can use the user's own worktree, but Skynet never deletes it."""
    real = app.project.parent / "tree"
    _git(app.project, "worktree", "add", "-q", "-b", "topic", str(real))
    chat, _ = app.start(worktree_path=str(real))
    assert app.http.get(f"/local/worktrees/conversations/{chat}").json() is None
    assert app.delete(chat, force=True) == (409, "agent.worktree.not_managed")
    assert real.exists()


def test_a_rewind_restores_the_files_of_its_own_worktree(app: _App) -> None:
    """Without the user's yes no file changes; with it the files go back to before the removed turn."""
    app.writes = {"a.txt": "two\n"}
    chat, folder = app.start()
    app.writes = {"a.txt": "three\n", "new.txt": "x"}
    app.turn(chat, "second")
    url = f"/agent/conversations/{chat}/rewind"
    assert app.http.get(url, params={"user_turns": 1}).json()["files"] is True

    kept = app.http.post(url, json={"user_turns": 1, "restore_files": False})
    assert kept.json() == {"files_restored": False}
    assert (folder / "a.txt").read_text() == "three\n"

    back = app.http.post(url, json={"user_turns": 0, "restore_files": True})
    assert back.json() == {"files_restored": True}, back.text
    assert (folder / "a.txt").read_text() == "one\n"
    assert (app.project / "a.txt").read_text() == "one\n"
    refs = _git(app.project, "for-each-ref", "--format=%(refname)", "refs/skynet/checkpoints")
    assert [ref.rsplit("/", 1)[1] for ref in refs.splitlines()] == ["0"]
    app.http.delete(f"/agent/conversations/{chat}")
    assert _git(app.project, "for-each-ref", "refs/skynet/checkpoints") == ""


@pytest.mark.parametrize("known", ["same", "unknown"])
def test_a_rewind_leaves_the_files_of_a_chat_of_the_engine(
    app: _App, monkeypatch: pytest.MonkeyPatch, known: str
) -> None:
    """A restore would take the work of another chat in the folder, and without the engine nobody knows."""
    app.writes = {"a.txt": "two\n"}
    chat, folder = app.start()
    folders = {"same": {chat: str(folder), "other": str(folder)}, "unknown": None}[known]
    monkeypatch.setattr(worktree_folder, "chat_folders", lambda: folders)
    url = f"/agent/conversations/{chat}/rewind"
    assert app.http.get(url, params={"user_turns": 0}).json()["files"] is False
    app.http.post(url, json={"user_turns": 0, "restore_files": True})
    assert (folder / "a.txt").read_text() == "two\n"


def test_the_composer_reads_only_a_chats_own_worktree(app: _App) -> None:
    """The file tree opens for the worktree of a chat, and closes when the project leaves the picked list."""
    _, folder = app.start()
    stray = app.project.parent / "stray"
    _git(app.project, "worktree", "add", "-q", "-b", "stray", str(stray))

    def tree(path: Path) -> int:
        """Read a folder's file tree.

        Args:
            path: The folder.

        Returns:
            The status.
        """
        return app.http.get("/connectors/local/tree", params={"path": str(path)}).status_code

    assert tree(folder) == 200
    for closed in (stray, folder.parent, Path.home()):
        assert tree(closed) == 400
    (Path(str(settings.local_state_dir)) / PICKED_FOLDERS_FILE).write_text("[]")
    assert not is_picked(folder, str(settings.local_state_dir))
    assert tree(folder) == 400


def test_the_terminal_opens_in_the_chats_worktree(app: _App, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user's shell starts where the chat works, and only for the chat's owner."""
    folders: list[Path | None] = []

    def start(*_args: Any, cwd: Path | None = None, **_kwargs: Any) -> SimpleNamespace:
        """Note the folder instead of starting a shell.

        Args:
            *_args: Unused.
            cwd: The shell's folder.
            **_kwargs: Unused.

        Returns:
            A shell that already ended.
        """
        folders.append(cwd)
        return SimpleNamespace(id="t", status="exited", exit_code=0)

    chat, folder = app.start()
    monkeypatch.setattr(app_terminal, "ensure", start)
    monkeypatch.setattr(app_terminal, "state", lambda _terminal: {})
    assert folders == []
    assert app.http.post(f"/local/terminal/{chat}").is_success
    assert folders == [folder]
    app.user = "mallory"
    assert app.http.post(f"/local/terminal/{chat}").status_code in {403, 404}
    assert folders == [folder]


def test_the_terminal_opens_in_the_worktree_that_the_engine_made(app: _App, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git's own list decides: another folder that the engine names opens nothing."""
    folders: list[Path | None] = []

    def start(*_args: Any, cwd: Path | None = None, **_kwargs: Any) -> SimpleNamespace:
        """Note the folder instead of starting a shell.

        Args:
            *_args: Unused.
            cwd: The shell's folder.
            **_kwargs: Unused.

        Returns:
            A shell that already ended.
        """
        folders.append(cwd)
        return SimpleNamespace(id="t", status="exited", exit_code=0)

    tree = app.project.parent / "engine-tree"
    _git(app.project, "worktree", "add", "-q", "-b", "topic", str(tree))
    other = app.project.parent / "other"
    other.mkdir()
    with Session(app.engine) as session:
        session.add(
            AgentConversationModel(id="c1", username=app.user, repo_provider="local", repo_path=str(app.project))
        )
        session.commit()
    row = {"id": "c1", "folder": str(app.project), "worktreePath": str(tree)}

    async def call(*_args: Any) -> list[dict[str, Any]]:
        """Answer the engine's chat list.

        Args:
            *_args: Unused.

        Returns:
            One chat.
        """
        return [row]

    monkeypatch.setattr(app_terminal, "ensure", start)
    monkeypatch.setattr(app_terminal, "state", lambda _terminal: {})
    assert app.http.post("/local/terminal/c1").is_success
    engine = SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    monkeypatch.setattr(worktree_folder, "get_engine", lambda: engine)
    for path in (str(tree), None, str(other)):
        row["worktreePath"] = path
        assert app.http.post("/local/terminal/c1").is_success
    assert folders == [app.project, tree, app.project, None]
    assert is_picked(tree, settings.local_state_dir)
    assert not is_picked(other, settings.local_state_dir)


def test_a_project_that_is_not_a_repository_runs_in_its_folder(app: _App, tmp_path: Path) -> None:
    """T3 Code also works in the folder itself when it cannot have a worktree."""
    plain = Path(os.path.realpath(tmp_path)) / "plain"
    plain.mkdir()
    (Path(str(settings.local_state_dir)) / PICKED_FOLDERS_FILE).write_text(json.dumps([str(plain)]))
    events = app.turn(repo_path=str(plain))
    assert "done" in [event["event"] for event in events]
    assert app.folders == [str(plain)]


def test_chats_work_before_the_migration(app: _App) -> None:
    """Without the table, a chat runs in its project folder and only a worktree is refused."""
    ChatWorktreeModel.metadata.tables[ChatWorktreeModel.__tablename__].drop(app.engine)
    chat_worktrees._migrated.discard(app.engine)
    app.turn(env_mode="local")
    [chat] = app.chats()
    assert app.folders == [str(app.project)]
    assert app.http.get(f"/agent/conversations/{chat}").json()["workspace"]["env_mode"] is None
    assert app.http.get("/agent/conversations").status_code == 200
    body = {"workspace": app.workspace()}
    app.http.post(f"/agent/conversations/{chat}/rewind", json={"user_turns": 0})
    assert app.http.patch(f"/agent/conversations/{chat}", json=body).status_code == 422
    assert app.http.delete(f"/agent/conversations/{chat}").is_success


def test_a_stopped_first_turn_removes_the_worktree_that_it_was_making(
    app: _App, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop while Git works leaves no folder and no branch behind."""
    started, go_on, undone = threading.Event(), threading.Event(), threading.Event()
    record, discard = worktrees.record_worktree, worktrees.discard

    def slow_record(*args: Any) -> None:
        """Hold the attempt until the turn stops.

        Args:
            *args: The real arguments.
        """
        started.set()
        go_on.wait(10)
        record(*args)

    def noted_discard(created: worktrees.Created) -> None:
        """Undo the attempt and tell the test.

        Args:
            created: The attempt.
        """
        discard(created)
        undone.set()

    monkeypatch.setattr(worktrees, "record_worktree", slow_record)
    monkeypatch.setattr(worktrees, "discard", noted_discard)
    with Session(app.engine) as session:
        session.add(AgentConversationModel(id="c", username="alice", repo_provider="local", repo_path=str(app.project)))
        session.flush()
        chat_worktrees.bind(session, "c", "alice", str(app.project))
        session.commit()

    async def stop() -> None:
        """Cancel the turn just after it starts to make the worktree."""

        async def drain() -> None:
            """Read every step."""
            async for _ in chat_worktrees.prepare(app.engine, "c", "hi"):
                pass

        task = asyncio.create_task(drain())
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        go_on.set()
        assert await asyncio.to_thread(undone.wait, 10)

    def _record() -> str | None:
        """Read the saved path.

        Returns:
            The path.
        """
        with Session(app.engine) as session:
            row = chat_worktrees.get(session, "c")
            return row.worktree_path if row else None

    asyncio.run(stop())
    assert _record() is None
    assert len(_git(app.project, "worktree", "list").splitlines()) == 1
    assert _git(app.project, "branch", "--format=%(refname:short)") == "main"


@pytest.mark.parametrize("way", ["turn", "restore"])
def test_a_stop_while_the_worktree_is_made_again_keeps_its_setup(
    app: _App, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """The setup command still has to run, so the record says so before Git makes the folder."""
    chat, _folder = app.start()
    assert app.delete(chat) == (204, None)

    def recreate(*_args: Any) -> None:
        """Stop in the middle.

        Args:
            *_args: Unused.

        Raises:
            WorktreeError: Always.
        """
        raise worktrees.WorktreeError("agent.worktree.create_failed", "stopped")

    monkeypatch.setattr(chat_worktrees.worktrees, "recreate", recreate)
    if way == "turn":
        app.turn(chat, "second")
    else:
        with pytest.raises(worktrees.WorktreeError):
            chat_worktrees.restore_missing(app.engine, chat)
    with Session(app.engine) as session:
        assert session.get_one(ChatWorktreeModel, chat).setup_pending


@pytest.mark.parametrize(
    ("folders", "answer"),
    [("same", (409, "agent.worktree.in_use")), ("unknown", (502, "agent.worktree.remove_failed"))],
)
def test_a_worktree_with_a_chat_of_the_engine_stays(
    app: _App, monkeypatch: pytest.MonkeyPatch, folders: str, answer: tuple[int, str]
) -> None:
    """The engine can put another chat into the folder, and without its answer nobody knows."""
    chat, folder = app.start()
    known = {"same": {chat: str(folder), "other": str(folder / "sub")}, "unknown": None}[folders]
    monkeypatch.setattr(worktree_folder, "chat_folders", lambda: known)
    assert app.http.get(f"/local/worktrees/conversations/{chat}").json()["only_chat"] is False
    assert app.delete(chat) == answer
    assert folder.exists()
    monkeypatch.setattr(worktree_folder, "chat_folders", lambda: {chat: str(folder)})
    assert app.delete(chat) == (204, None)
