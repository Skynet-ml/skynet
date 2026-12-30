"""Tests for the project actions of the Mac app."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ...config import settings
from ...local import project_actions
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.local_project_actions import create_local_project_actions_router

ROUTE = "/local/project-actions"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a picked project folder.

    Args:
        tmp_path: Temp folder.

    Returns:
        The project folder.
    """
    folder = tmp_path / "my app"
    folder.mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / PICKED_FOLDERS_FILE).write_text(json.dumps([str(folder)]), encoding="utf-8")
    return folder


@pytest.fixture
def client(project: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a client over the router in local mode.

    Args:
        project: The project folder.
        monkeypatch: Pytest fixture.

    Returns:
        The client.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(project.parent / "state"))
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: object, exc: DomainError) -> JSONResponse:
        """Answer as the app does.

        Args:
            _request: The request (unused).
            exc: The raised error.

        Returns:
            The JSON error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    app.include_router(create_local_project_actions_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    return TestClient(app)


def _write(folder: Path, *scripts: object) -> None:
    """Write the repository's file.

    Args:
        folder: The folder.
        *scripts: Its ``scripts``.
    """
    (folder / "t3.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")


def _list(client: TestClient, project: Path, folder: Path | None = None) -> list[dict[str, Any]]:
    """List the actions.

    Args:
        client: The client.
        project: The project folder.
        folder: The chat's folder; the project folder by default.

    Returns:
        The actions.
    """
    reply = client.get(ROUTE, params={"project": str(project), "folder": str(folder or project)})
    assert reply.status_code == 200
    return reply.json()["actions"]


def _post(client: TestClient, route: str, project: Path, **body: object) -> dict[str, Any]:
    """Call a route that changes something.

    Args:
        client: The client.
        route: The route's last part.
        project: The project folder.
        **body: The rest of the body.

    Returns:
        The answer.
    """
    reply = client.post(f"{ROUTE}/{route}", json={"project": str(project), "folder": str(project), **body})
    assert reply.status_code == 200
    return reply.json()


def test_the_routes_need_local_mode_and_a_picked_folder(
    client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hosted deployment has no route, and the app reads only a folder that the user picked."""
    other = project.parent / "other"
    other.mkdir()
    for pair in ((other, project), (project, other)):
        query = {"project": str(pair[0]), "folder": str(pair[1])}
        assert client.get(ROUTE, params=query).status_code == 403
        assert client.post(f"{ROUTE}/trust", json={**query, "command": "ls"}).status_code == 403
        assert client.post(f"{ROUTE}/save", json={**query, "name": "a", "command": "ls"}).status_code == 403
        assert client.post(f"{ROUTE}/delete", json={**query, "id": "a"}).status_code == 403
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get(ROUTE, params={"project": str(project), "folder": str(project)}).status_code == 404


def test_a_repository_command_has_no_line_until_its_exact_text_is_trusted(client: TestClient, project: Path) -> None:
    """The user trusts one text. A changed text asks again, and the old text keeps its trust."""
    _write(project, {"name": "Dev", "command": "npm run dev", "icon": "build", "runOnWorktreeCreate": True})
    [action] = _list(client, project)
    assert action == {
        "id": None,
        "source": "repo",
        "name": "Dev",
        "command": "npm run dev",
        "icon": "build",
        "trusted": False,
        "runnable": True,
        "line": None,
    }
    [action] = _post(client, "trust", project, command="npm run dev")["actions"]
    assert (action["trusted"], action["line"]) == (True, f"cd '{project}' && npm run dev")

    _write(project, {"name": "Dev", "command": "npm run dev "}, {"name": "Bad", "command": "npm run dev -- --x"})
    assert [(a["name"], a["trusted"], a["line"] is None) for a in _list(client, project)] == [
        ("Dev", True, False),
        ("Bad", False, True),
    ]


def test_a_worktree_uses_the_projects_actions_and_trust(client: TestClient, project: Path) -> None:
    """The commands come from the worktree's file and run there; the trust belongs to the project."""
    worktree = project / "tree"
    worktree.mkdir()
    _write(worktree, {"name": "Test", "command": "make test"})
    _post(client, "trust", project, command="make test")
    _post(client, "save", project, name="Mine", command="ls")
    assert [a["line"] for a in _list(client, project, worktree)] == [
        f"cd '{worktree}' && ls",
        f"cd '{worktree}' && make test",
    ]


def test_the_user_saves_changes_and_deletes_an_action(client: TestClient, project: Path) -> None:
    """A saved action needs no trust, and hides the repository's one with its name or command."""
    _write(
        project, {"name": "DEV", "command": "x"}, {"name": "Y", "command": "npm start"}, {"name": "Z", "command": "z"}
    )
    reply = _post(client, "save", project, name=" Dev ", command=" npm start ")
    assert reply["saved"] is True
    saved, other = reply["actions"]
    assert (saved["source"], saved["name"], saved["command"]) == ("saved", "Dev", "npm start")
    assert saved["trusted"] is True
    assert other["name"] == "Z"
    changed = _post(client, "save", project, id=saved["id"], name="Go", command="make")
    first = changed["actions"][0]
    assert (first["id"], first["name"]) == (saved["id"], "Go")
    assert _post(client, "save", project, id="none", name="Go", command="make")["saved"] is False
    left = _post(client, "delete", project, id=saved["id"])["actions"]
    assert {a["source"] for a in left} == {"repo"}


def test_a_bad_repository_file_gives_no_actions(client: TestClient, project: Path) -> None:
    """The file is not trusted: wrong types, a link and a huge file are safe."""
    file = project / "t3.json"
    for text in ("", "{", "[]", '{"scripts": 3}', "[" * 100_000, " " * 600_000 + "{}"):
        file.write_text(text, encoding="utf-8")
        assert _list(client, project) == []
    _write(
        project,
        1,
        {"name": "a"},
        {"name": 1, "command": "x"},
        {"name": " ", "command": "x"},
        {"name": "ok", "command": "x", "icon": []},
    )
    assert [(a["name"], a["icon"]) for a in _list(client, project)] == [("ok", "play")]
    outside = project.parent / "outside.json"
    file.rename(outside)
    file.symlink_to(outside)
    assert _list(client, project) == []


def test_text_that_the_terminal_does_not_take_is_not_runnable(client: TestClient, project: Path) -> None:
    """A line break or a hidden character cannot reach the shell, also after trust."""
    for command in ("ls\nrm x", "ls \u202e x", "ls &"):
        _write(project, {"name": "a", "command": command})
        [action] = _post(client, "trust", project, command=command)["actions"]
        assert (action["runnable"], action["line"]) == (False, None)


def test_no_part_of_a_command_runs_when_the_folder_is_missing(tmp_path: Path) -> None:
    """``a; b`` must not run ``b`` in the wrong folder, and it works in the right one."""
    shell = shutil.which("sh")
    assert shell
    folder = tmp_path / "it's here"
    for command in ("false; pwd", "false || pwd", "sleep 0 & pwd", "pwd # it's"):
        line = project_actions.shell_line(str(folder), command)
        assert line
        shutil.rmtree(folder, ignore_errors=True)
        assert subprocess.run([shell, "-c", line], capture_output=True, text=True, check=False).stdout == ""
        folder.mkdir()
        out = subprocess.run([shell, "-c", line], capture_output=True, text=True, check=False).stdout
        assert Path(out.strip()).name == "it's here"
