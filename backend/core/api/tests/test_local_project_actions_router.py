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
from ...local import project_actions, wsl_engine
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...local.tests.fake_wsl import turn_on
from ...platform_compat import IS_WINDOWS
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
        assert client.post(f"{ROUTE}/reset", json=query).status_code == 403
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
        "preview": None,
        "open_preview": False,
        "stop_on_settle": False,
        "everywhere": False,
    }
    [action] = _post(client, "trust", project, command="npm run dev")["actions"]
    assert (action["trusted"], action["line"]) == (True, f"cd '{project}' && npm run dev")

    _write(project, {"name": "Dev", "command": "npm run dev "}, {"name": "Bad", "command": "npm run dev -- --x"})
    assert [(a["name"], a["trusted"], a["line"] is None) for a in _list(client, project)] == [
        ("Dev", True, False),
        ("Bad", False, True),
    ]


def test_trust_covers_the_address_that_a_command_opens(client: TestClient, project: Path) -> None:
    """A changed address asks again, and trust in the text alone opens no address."""

    def script(address: str, opens: bool = True) -> dict[str, object]:
        """Describe an action with an address.

        Args:
            address: The address.
            opens: Whether the action opens it.

        Returns:
            The action as the file has it.
        """
        return {"name": "Dev", "command": "npm run dev", "previewUrl": address, "autoOpenPreview": opens}

    one, other = "http://localhost:3000", "https://other.invalid"
    _write(project, script(one, opens=False))
    assert _post(client, "trust", project, command="npm run dev")["actions"][0]["trusted"] is True

    _write(project, script(one))
    assert _list(client, project)[0]["trusted"] is False
    [action] = _post(client, "trust", project, command="npm run dev", opens=one)["actions"]
    assert (action["trusted"], action["line"]) == (True, f"cd '{project}' && npm run dev")

    _write(project, script(other))
    [action] = _list(client, project)
    assert (action["trusted"], action["line"]) == (False, None)

    _write(project, script(other, opens=False))
    assert _list(client, project)[0]["trusted"] is True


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


@pytest.fixture
def other(project: Path) -> Path:
    """Make a second picked project folder.

    Args:
        project: The first project folder.

    Returns:
        The second project folder.
    """
    folder = project.parent / "other"
    folder.mkdir()
    picked = project.parent / "state" / PICKED_FOLDERS_FILE
    picked.write_text(json.dumps([str(project), str(folder)]), encoding="utf-8")
    return folder


def _rows(actions: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """Reduce the actions to what tells the lists apart.

    Args:
        actions: The actions.

    Returns:
        The command of each action, and whether it is from the list for all projects.
    """
    return [(action["command"], action["everywhere"]) for action in actions]


def test_the_list_of_a_project_replaces_the_general_list(client: TestClient, project: Path, other: Path) -> None:
    """A project follows the general list until its first own change, which starts from a copy of that list."""
    general = _post(client, "save", project, name="Test", command="make test", everywhere=True)
    assert general["own"] is False
    [shared] = general["actions"]
    [seen] = _list(client, other)
    assert (seen["id"], seen["trusted"], seen["everywhere"]) == (shared["id"], True, True)
    assert str(other) in seen["line"]

    own = _post(client, "save", other, name="Dev", command="npm run dev")
    assert own["own"] is True
    assert _rows(own["actions"]) == [("make test", False), ("npm run dev", False)]
    assert _rows(_list(client, project)) == [("make test", True)]

    changed = _post(client, "save", project, id=shared["id"], name="Test", command="make all", everywhere=True)
    assert _rows(changed["actions"]) == [("make all", True)]
    assert _rows(_list(client, other)) == [("make test", False), ("npm run dev", False)]


def test_a_change_of_a_general_action_can_stay_in_the_project(client: TestClient, project: Path, other: Path) -> None:
    """Without the setting for all projects, a change and a delete touch only the copy of this project."""
    [shared] = _post(client, "save", project, name="Test", command="make test", everywhere=True)["actions"]
    changed = _post(client, "save", project, id=shared["id"], name="Test", command="npm test")
    assert _rows(changed["actions"]) == [("npm test", False)]
    assert _rows(_list(client, other)) == [("make test", True)]
    deleted = _post(client, "delete", other, id=shared["id"])
    assert (deleted["actions"], deleted["own"]) == ([], True)
    assert _post(client, "reset", project)["actions"][0]["command"] == "make test"
    gone = _post(client, "delete", project, id=shared["id"], everywhere=True)
    assert (gone["actions"], gone["own"]) == ([], False)


def test_an_empty_own_list_hides_the_general_list_until_the_reset(
    client: TestClient, project: Path, other: Path
) -> None:
    """The repository's actions stay, and the reset brings the general list back."""
    _write(other, {"name": "Test", "command": "x"}, {"name": "Y", "command": "y"})
    [shared] = _post(client, "save", project, name="Test", command="make test", everywhere=True)["actions"]
    assert _rows(_list(client, other)) == [("make test", True), ("y", False)]
    assert _rows(_post(client, "delete", other, id=shared["id"])["actions"]) == [("x", False), ("y", False)]
    _post(client, "trust", other, command="y")
    reset = _post(client, "reset", other)
    assert reset["own"] is False
    assert [(a["command"], a["trusted"]) for a in reset["actions"]] == [("make test", True), ("y", True)]


def test_a_list_from_before_this_rule_counts_when_it_has_actions(
    client: TestClient, project: Path, other: Path
) -> None:
    """The file of an older version has no mark for an own list."""
    action = {"id": "a", "name": "Old", "command": "old"}
    state = {
        "*": {"saved": [{"id": "b", "name": "All", "command": "all"}], "trusted": []},
        str(project.resolve()): {"saved": [action], "trusted": []},
        str(other.resolve()): {"saved": [], "trusted": []},
    }
    file = project.parent / "state" / project_actions.ACTIONS_FILE
    file.write_text(json.dumps(state), encoding="utf-8")
    assert _rows(_list(client, project)) == [("old", False)]
    assert _rows(_list(client, other)) == [("all", True)]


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


def test_an_action_keeps_its_address_and_its_stop_setting(client: TestClient, project: Path) -> None:
    """The saved action and the repository's action both carry the address to open and the stop on done."""
    _write(
        project,
        {"name": "web", "command": "a", "previewUrl": "localhost:3000", "autoOpenPreview": True, "stopOnSettle": True},
        {"name": "bad", "command": "b", "previewUrl": "javascript:alert(1)", "autoOpenPreview": True},
    )
    saved = _post(
        client, "save", project, name="S", command="c", preview="app.test/x", open_preview=True, stop_on_settle=True
    )
    rows = {a["name"]: (a["preview"], a["open_preview"], a["stop_on_settle"]) for a in saved["actions"]}
    assert rows == {
        "S": ("https://app.test/x", True, True),
        "web": ("http://localhost:3000", True, True),
        "bad": (None, False, False),
    }
    action_id = saved["actions"][0]["id"]
    cleared = _post(client, "save", project, id=action_id, name="S", command="c", open_preview=True)
    assert (cleared["actions"][0]["preview"], cleared["actions"][0]["open_preview"]) == (None, False)


@pytest.mark.parametrize(
    "preview", ["file:///etc/passwd", "javascript:alert(1)", "http://", "a b", "http://u:p@x.test"]
)
def test_only_a_web_address_can_be_saved(client: TestClient, project: Path, preview: str) -> None:
    """The app opens the address by itself, so nothing else goes in the file."""
    body = {"project": str(project), "folder": str(project), "name": "S", "command": "c", "preview": preview}
    assert client.post(f"{ROUTE}/save", json=body).status_code == 422
    assert _list(client, project) == []


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_project_in_wsl_has_its_own_actions_and_the_ones_of_its_file(
    client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line goes to the real Linux folder. A linked or a large file gives nothing, as on this disk."""
    linux = project.parent.resolve() / "linux"
    linux.mkdir()
    home = turn_on(monkeypatch, linux)
    app, link, other = home / "my app", home / "link", home / "other"
    app.mkdir()
    other.mkdir()
    link.symlink_to(app)
    state = project.parent / "state"
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(project), wsl_engine.windows_name(str(app))]))
    _write(app, {"name": "Test", "command": "npm test"})
    _post(client, "save", link, name="Run", command="npm start")
    _post(client, "trust", link, command="npm test")
    lines = [action["line"] for action in _list(client, link)]
    assert lines == [f"cd '{app}' && npm start", f"cd '{app}' && npm test"]
    stored = json.loads((state / project_actions.ACTIONS_FILE).read_text())
    assert set(stored) - {"*"} == {wsl_engine.windows_name(str(app))}

    for closed in (other, project):
        query = {"project": str(app), "folder": str(closed)}
        assert client.get(ROUTE, params=query).status_code == 403
    monkeypatch.setattr(project_actions, "_MAX_FILE_BYTES", 20)
    assert [action["name"] for action in _list(client, app)] == ["Run"]
    monkeypatch.setattr(project_actions, "_MAX_FILE_BYTES", 2000)
    _write(other, {"name": "Test", "command": "npm test"})
    (app / "t3.json").unlink()
    (app / "t3.json").symlink_to(other / "t3.json")
    assert [action["name"] for action in _list(client, app)] == ["Run"]
