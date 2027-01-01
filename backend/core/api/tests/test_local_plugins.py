"""Tests for the ``/local/skills/installed`` and ``/local/plugins`` routes: who may call them and what they answer."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from ...config import settings
from ...local import installed_plugins, installed_skills, local_mcp, plugin_directory, plugin_logos
from ...local.tests.plugin_home import SKILL, PluginHome, make_linux_home, make_plugin_home, write
from ..routers import local_runtime
from .conftest import bypass_auth

SECRET = "fake-secret-value"
PATHS = ("/local/skills/installed", "/local/plugins")


def _routes() -> list[tuple[str, str]]:
    """List the routes under test from the router itself, so that a new one is also tested.

    Returns:
        The method and path of each route, with an id in place of each parameter.
    """
    return [
        (method, route.path.replace("{skill_id}", "x").replace("{plugin_id}", "x"))
        for route in local_runtime.create_local_runtime_router().routes
        if isinstance(route, APIRoute) and route.path.startswith(PATHS)
        for method in route.methods
    ]


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FastAPI:
    """Build an app with only the local routes, in local mode and with a signed-in user.

    Args:
        monkeypatch: Pytest fixture.
        tmp_path: Temp folder, which also holds the app's state.

    Returns:
        The app.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    app = FastAPI()
    app.include_router(local_runtime.create_local_runtime_router())
    bypass_auth(app)
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Give a client of the app.

    Args:
        app: The app.

    Returns:
        The client.
    """
    return TestClient(app)


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PluginHome:
    """Give a fake home folder.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The fake home.
    """
    return make_plugin_home(tmp_path / "home", monkeypatch)


@pytest.mark.parametrize(("method", "path"), _routes())
def test_a_route_is_only_there_in_local_mode(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    """The hosted server must never read or change its own files for a user."""
    monkeypatch.setattr(settings, "local_mode", False)
    query = {"value": "true", "path": "SKILL.md"}
    body = {"offers": ["x"], "source": "acme/tools", "slug": "codex"} if method == "POST" else None

    refused = client.request(method, path, params=query, json=body)

    assert (refused.status_code, "local.not_available" in refused.text) == (404, True)


def test_no_route_is_in_the_public_schema(client: TestClient) -> None:
    """The desktop routes are not part of the API contract."""
    assert len(_routes()) == 14
    assert not [path for path in client.get("/openapi.json").json()["paths"] if path.startswith(PATHS)]


def test_the_lists_hold_no_secret(client: TestClient, fake: PluginHome) -> None:
    """A plugin's server shows its host, not its header, path or query."""
    fake.add_claude(servers={"notes": {"url": f"https://notes.test/{SECRET}?k={SECRET}", "headers": {"K": SECRET}}})
    fake.add_marketplace([{"name": "other", "source": "./other"}])

    listed = client.get("/local/plugins")
    directory = client.get("/local/plugins/directory")

    assert [plugin["name"] for plugin in listed.json()["plugins"]] == ["acme"]
    assert "notes.test" in listed.text
    assert [plugin["name"] for plugin in directory.json()["plugins"]] == ["other"]
    assert SECRET not in listed.text + directory.text


@pytest.mark.parametrize(("error", "status"), [(LookupError("gone"), 404), (OSError("busy"), 409)])
def test_a_failed_change_gives_its_status_and_no_detail(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    """The text of an error can hold a path or a CLI's output, so it does not go out."""

    def fail(*args: Any, **options: Any) -> None:
        """Fail in place of a change.

        Args:
            *args: Not used.
            **options: Not used.

        Raises:
            Exception: The error of this test.
        """
        raise error

    monkeypatch.setattr(installed_plugins, "set_enabled", fail)
    monkeypatch.setattr(installed_plugins, "uninstall", fail)
    monkeypatch.setattr(plugin_directory, "install", fail)
    answers = [
        client.put("/local/plugins/x/enabled", params={"value": True}),
        client.delete("/local/plugins/x"),
        client.post("/local/plugins/directory/x/install", json={"offers": ["y"]}),
    ]

    assert [answer.status_code for answer in answers] == [status] * 3
    assert not any(str(error) in answer.text for answer in answers)


@pytest.mark.skipif(os.name == "nt", reason="The fake wsl.exe is a shell script")
def test_a_linux_system_that_does_not_answer_gives_503_and_no_windows_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page must not take the files of Windows, or an empty list, for those of the engine."""
    linux = make_linux_home(tmp_path, monkeypatch)
    write(linux.claude / "skills" / "tidy" / "SKILL.md", SKILL.format(name="tidy"))
    (skill,) = client.get("/local/skills/installed").json()["skills"]
    assert skill["name"] == "tidy"

    broken = Path(settings.engine_wsl_exe).parent / "broken"
    broken.touch()
    for method, path in _routes():
        body = {"offers": ["x"], "source": "acme/tools", "slug": "codex"} if method == "POST" else None
        answer = client.request(method, path, params={"value": "true", "path": "SKILL.md"}, json=body)
        # A change can answer as any change that failed.
        assert answer.status_code in ({503} if method == "GET" else {409, 503}), (method, path, answer.text)
        assert "tidy" not in answer.text


@pytest.mark.parametrize("left", [False, True])
def test_an_uninstall_forgets_only_a_plugin_that_is_gone(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    """While one CLI still has the plugin, a new command of it must still wait for the user."""
    manager = Mock()
    monkeypatch.setattr(installed_plugins, "uninstall", lambda *_args, **_options: Mock() if left else None)
    monkeypatch.setattr(installed_plugins, "summary", lambda _plugin: {})
    monkeypatch.setattr(local_mcp, "get_manager", lambda: manager)

    assert client.delete("/local/plugins/acme").status_code == 200

    assert [call.args for call in manager.forget_plugin.call_args_list] == ([] if left else [("acme",)])


def test_a_marketplace_with_an_option_as_its_source_is_refused(client: TestClient, fake: PluginHome) -> None:
    """No CLI starts for a source that is not a repository or an HTTPS address."""
    body = {"source": "--help", "slug": "claude-code"}

    assert client.post("/local/plugins/marketplaces", json=body).status_code == 409
    assert fake.commands == []


@pytest.mark.parametrize("path", ["/local/plugins/x/logo", "/local/plugins/directory/x/logo"])
def test_a_logo_cannot_run_a_script(client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """An SVG of a plugin opens as a picture with no script and no other type."""
    logo = (b"<svg><script>alert(1)</script></svg>", "image/svg+xml")
    monkeypatch.setattr(plugin_logos, "plugin_logo", lambda *_args, **_options: logo)

    answer = client.get(path)

    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def test_a_skill_opens_moves_and_goes(client: TestClient, fake: PluginHome, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skill routes find a skill by its id, and an unknown id is a 404."""
    file = fake.claude / "skills" / "tidy" / "SKILL.md"
    file.parent.mkdir(parents=True)
    file.write_text("---\nname: tidy\ndescription: Tidy up.\n---\nBody.\n", encoding="utf-8")
    (fake.claude / "settings.json").write_text("{}", encoding="utf-8")
    moved: list[Path] = []
    monkeypatch.setattr(installed_skills, "move_to_trash", moved.extend)
    skill = client.get("/local/skills/installed").json()["skills"][0]
    url = f"/local/skills/installed/{skill['id']}"

    assert skill["name"] == "tidy"
    assert client.get(url).json() == {"files": ["SKILL.md"]}
    assert client.get(f"{url}/file", params={"path": "SKILL.md"}).json() == {"text": "Body.\n"}
    assert client.get(f"{url}/file", params={"path": "../../settings.json"}).json() == {"text": None}
    assert client.delete(url).json() == {"deleted": True}
    assert moved == [file.parent]
    assert client.get("/local/skills/installed/unknown").status_code == 404
