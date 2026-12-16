"""Tests for the Mac app's local MCP server routes (SKY-1237)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ...config import settings
from ...local import keychain, local_mcp
from ...local.tests.test_keychain import FakeSecurity
from ...local.tests.test_local_mcp import FAKE_SERVER
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.local_mcp import create_local_mcp_router

_PATHS = (
    ("get", "/local/mcp/servers"),
    ("post", "/local/mcp/servers"),
    ("patch", "/local/mcp/servers/fake"),
    ("delete", "/local/mcp/servers/fake"),
    ("post", "/local/mcp/servers/fake/connect"),
    ("post", "/local/mcp/servers/fake/logout"),
)


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[local_mcp.LocalMcpManager]:
    """Return the manager the routes use, on a temp folder with a fake Keychain.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Yields:
        The manager.
    """
    manager = local_mcp.LocalMcpManager(
        tmp_path, secrets=keychain.SecretStore(tmp_path, runner=FakeSecurity()), environ={}
    )
    monkeypatch.setattr(local_mcp, "get_manager", lambda: manager)
    yield manager
    manager.close()


@pytest.fixture
def client(manager: local_mcp.LocalMcpManager) -> TestClient:
    """Build a client over the router; local mode stays off until a test turns it on.

    Args:
        manager: The manager the routes use.

    Returns:
        The client.
    """
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: object, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``.

        Args:
            _request: The request (unused).
            exc: The raised error.

        Returns:
            The JSON error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "params": exc.params})

    app.include_router(create_local_mcp_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    return TestClient(app)


@pytest.mark.parametrize(("method", "path"), _PATHS)
def test_routes_are_404_when_local_mode_is_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    """Hosted deployments do not have the routes."""
    monkeypatch.setattr(settings, "local_mode", False)

    assert client.request(method, path, json={}).status_code == 404


def test_add_edit_connect_disable_and_remove_a_stdio_server(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The routes add, reconnect, turn off and on, sign out and remove a server, with its state."""
    monkeypatch.setattr(settings, "local_mode", True)
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)

    added = client.post(
        "/local/mcp/servers", json={"name": "fake", "type": "stdio", "command": sys.executable, "args": [str(script)]}
    )
    assert added.status_code == 201
    assert added.json()["status"] is None
    assert client.post("/local/mcp/servers", json={"name": "fake", "type": "stdio", "command": "x"}).status_code == 409

    connected = client.post("/local/mcp/servers/fake/connect").json()
    assert connected["status"] == local_mcp.STATUS_CONNECTED
    assert connected["tools"] == ["echo", "pid", "secret_env"]
    listed = client.get("/local/mcp/servers").json()
    assert [server["name"] for server in listed["servers"]] == ["fake"]

    disabled = client.patch("/local/mcp/servers/fake", json={"enabled": False}).json()
    assert disabled["status"] == local_mcp.STATUS_DISABLED
    assert client.post("/local/mcp/servers/fake/connect").status_code == 409
    assert client.patch("/local/mcp/servers/fake", json={"enabled": True}).json()["enabled"] is True
    assert client.post("/local/mcp/servers/fake/logout").status_code == 200

    assert client.delete("/local/mcp/servers/fake").status_code == 204
    assert client.get("/local/mcp/servers").json()["servers"] == []
    assert client.delete("/local/mcp/servers/fake").status_code == 404


def test_an_invalid_body_gets_the_localized_code(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad name answers 422 with the ``mcp_connection`` code."""
    monkeypatch.setattr(settings, "local_mode", True)

    answer = client.post("/local/mcp/servers", json={"name": "bad name!", "type": "stdio", "command": "x"})

    assert answer.status_code == 422
    assert answer.json()["code"] == "mcp_connection.invalid_name"
