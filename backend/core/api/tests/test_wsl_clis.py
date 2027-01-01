"""The CLI lists of the screens while the chat engine runs in WSL. A shell script stands in for wsl.exe."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import local_runtime
from core.local import cli_sign_out, wsl_engine
from core.local.chat_providers import registry
from core.local.picked_folders import PICKED_FOLDERS_FILE
from core.local.t3 import cli_lists, commands
from core.local.t3.client import T3DisconnectedError
from core.local.tests.fake_wsl import turn_on
from core.platform_compat import IS_WINDOWS

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")

_ENTRY = {"label": None, "enabled": True}
# What the PATH of Windows says: the opposite of the Linux system.
_WINDOWS = [
    {**_ENTRY, "id": "claude-code", "name": "Claude Code", "installed": False},
    {**_ENTRY, "id": "codex-cli", "name": "Codex", "installed": True},
    {**_ENTRY, "id": "pi", "name": "Pi", "installed": False, "enabled": False},
]
_ENGINE: dict[tuple[str, str], Any] = {
    ("models", "listClis"): [
        {"account": "claudeAgent", "installed": True, "models": [{"id": "sonnet", "name": "Sonnet"}]},
        {"account": "codex", "installed": False, "models": [{"id": "gpt", "name": "GPT"}]},
        {"account": "pi", "installed": True, "models": [{"id": "x", "name": "X"}]},
    ],
    ("providers", "list"): [{"account": "claudeAgent", "signIn": "signed_out"}],
    ("skills", "list"): [{"name": "deploy", "description": "Ship it"}],
    ("slashCommands", "list"): {"commands": [{"name": "review", "description": "Look"}], "more": False},
}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Start the local routes with a fake engine in a stand-in Linux system.

    Args:
        tmp_path: Holds the state folder and the Linux home.
        monkeypatch: Replaces the engine and the lists of Windows.

    Returns:
        ``http``, the picked ``project``, another folder ``other``, the engine ``calls`` and ``down``, which makes
        the engine fail while it is not empty.
    """
    project = turn_on(monkeypatch, tmp_path) / "app"
    project.mkdir()
    other = project.parent / "other"
    other.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([wsl_engine.windows_name(str(project))]))
    calls: list[tuple[str, ...]] = []
    down: list[bool] = []

    async def call(*args: str) -> Any:
        """Answer as the engine.

        Args:
            *args: The group, the method and its arguments.

        Returns:
            The answer of the method.

        Raises:
            T3DisconnectedError: While the engine is down.
        """
        calls.append(args)
        if down:
            raise T3DisconnectedError("disconnected", "The engine is off.")
        return _ENGINE[args[0], args[1]]

    async def windows() -> list[dict[str, Any]]:
        """List the CLIs of Windows.

        Returns:
            The entries.
        """
        return [dict(entry) for entry in _WINDOWS]

    engine = SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    monkeypatch.setattr(cli_lists, "get_engine", lambda: engine)
    monkeypatch.setattr(commands, "get_engine", lambda: engine)
    monkeypatch.setattr(registry, "provider_list", windows)
    # None of these may look at Windows.
    monkeypatch.setattr(registry, "host_cli_listing", None)
    monkeypatch.setattr(local_runtime, "listing", None)
    monkeypatch.setattr(local_runtime, "discover_skills", None)
    monkeypatch.setattr(local_runtime.login_env, "refresh", lambda: None)
    monkeypatch.setattr(local_runtime.settings, "local_mode", True)
    monkeypatch.setattr(local_runtime.settings, "local_state_dir", str(state))
    app = FastAPI()
    app.include_router(local_runtime.create_local_runtime_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="me", role="user", groups=())
    return SimpleNamespace(http=TestClient(app), project=str(project), other=str(other), calls=calls, down=down)


def test_the_install_state_comes_from_linux(world: SimpleNamespace) -> None:
    """A CLI of Windows does not count, and a dead engine is an error and not "nothing is installed".

    Args:
        world: The routes and the fake engine.
    """
    path = "/local/host-cli/providers"
    state = {row["id"]: row["installed"] for row in world.http.get(path).json()["providers"]}
    assert state == {"claude-code": True, "codex-cli": False, "pi": True}
    world.down.append(True)
    assert world.http.get(path).status_code == 503


def test_the_models_come_from_linux(world: SimpleNamespace) -> None:
    """Only an installed CLI that the user did not turn off has rows, and no CLI of Windows starts.

    Args:
        world: The routes and the fake engine.
    """
    path = "/local/host-cli/models"
    answer = world.http.get(path).json()
    assert [(row["value"], row["label"]) for row in answer["models"]] == [("claude-code/sonnet", "Sonnet")]
    assert answer["signed_out"] == [{"provider": "claude-code", "provider_label": "Claude Code"}]
    assert answer["failed"] is False
    assert world.http.get(path, params={"provider": "codex-cli"}).json()["models"] == []
    world.down.append(True)
    assert world.http.get(path).json() == {"models": [], "signed_out": [], "failed": True}


def test_the_skills_and_commands_of_a_linux_folder(world: SimpleNamespace) -> None:
    """The engine reads only a picked folder, and the lists of Windows never take its place.

    Args:
        world: The routes and the fake engine.
    """
    query = {"provider": "claude-code", "folder": world.project}
    skills = world.http.get("/local/skills", params=query).json()["skills"]
    assert skills == [{"name": "deploy", "description": "Ship it"}]
    found = world.http.get("/local/host-cli/commands", params=query).json()["commands"]
    assert [row["name"] for row in found] == ["review"]
    assert world.calls == [
        ("skills", "list", "claudeAgent", world.project),
        ("slashCommands", "list", "claudeAgent", world.project),
    ]
    world.calls.clear()
    for path in ("/local/skills", "/local/host-cli/commands", "/local/host-cli/models"):
        assert world.http.get(path, params={**query, "folder": world.other}).status_code == 403
    assert world.calls == []
    world.down.append(True)
    assert world.http.get("/local/skills", params=query).json() == {"skills": []}
    assert world.http.get("/local/host-cli/commands", params=query).json()["commands"] == []


def test_the_settings_name_no_program_or_folder_of_windows(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The program and the config folder that this computer finds are not those of the CLI in Linux.

    Args:
        world: The routes and the fake engine.
        monkeypatch: Puts a program on the search path of Windows.
    """
    monkeypatch.setattr(local_runtime.shutil, "which", lambda *_args, **_kwargs: "C:\\claude.exe")
    answer = world.http.get("/local/host-cli/providers/claude-code/settings").json()
    assert answer["found_program"] is None
    assert next(row["default"] for row in answer["fields"] if row["key"] == "configFolder") is None


async def test_a_sign_out_without_an_engine_says_that_it_did_not_work(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine can stop between two requests, and the answer must not be a server error.

    Args:
        world: The engine in the stand-in Linux system.
        monkeypatch: Replaces the engine.
    """

    def client() -> None:
        """Answer as an engine that is off.

        Raises:
            T3DisconnectedError: Always.
        """
        raise T3DisconnectedError("disconnected", "The engine is off.")

    monkeypatch.setattr(cli_sign_out, "get_engine", lambda: SimpleNamespace(client=client))
    with pytest.raises(cli_sign_out.SignOutError, match="did not work"):
        await cli_sign_out.sign_out("codex-cli")
