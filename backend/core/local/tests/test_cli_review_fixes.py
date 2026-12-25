"""Tests for the refused CLI settings, the MCP form answers and the Antigravity sign-in gate."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers.local_runtime import create_local_runtime_router
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.local import cli_settings
from core.local.chat_providers import opencode, registry
from core.local.chat_providers.base import ChatMode, McpEndpoint, SessionConfig, TurnCompleted

_ROUTE = "/local/host-cli/providers"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Serve the Mac app's provider routes on an empty state folder.

    Args:
        tmp_path: Holds the state folder.
        monkeypatch: Sets local mode and leaves the registry agents out.

    Returns:
        A signed-in client.
    """

    async def no_agents() -> list[Any]:
        """List no registry agent."""
        return []

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(registry.acp_registry, "refresh_providers", no_agents)
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    return TestClient(app)


@pytest.mark.parametrize(
    "url",
    ["http://[::1", "http://127.0.0.1:99999", "http://127.0.0.1:port", "http://1.2.3.999", "ftp://127.0.0.1"],
)
def test_a_bad_server_url_is_refused_and_an_old_one_is_left_out(client: TestClient, url: str) -> None:
    """A URL that no client can open gives 422, and one that is already in the file reaches no CLI.

    Args:
        client: The routes.
        url: The bad URL.
    """
    answer = client.put(f"{_ROUTE}/opencode/settings", json={"values": {"serverUrl": url}})
    assert (answer.status_code, answer.json()["detail"]) == (422, {"code": "url", "name": "serverUrl"})
    cli_settings._save({"opencode": {"values": {"serverUrl": url}}})
    assert cli_settings.value_for("opencode", "serverUrl") is None


@pytest.fixture
def text_server() -> Iterator[str]:
    """Run a server that answers each request with text that is not JSON.

    Yields:
        Its URL.
    """

    class Handler(BaseHTTPRequestHandler):
        """Answers ``pong``."""

        def do_GET(self) -> None:
            """Send the text."""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"pong")

        def do_POST(self) -> None:
            """Send the text."""
            self.do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            """Print nothing.

            Args:
                format: The log format.
                *args: Its values.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


async def test_a_server_that_sends_no_json_is_an_opencode_error(
    client: TestClient, tmp_path: Path, text_server: str
) -> None:
    """The model list is empty, and the turn ends with an error that names the request.

    Args:
        client: Sets the state folder.
        tmp_path: The chat's folder.
        text_server: The server's URL.
    """
    cli_settings.save_settings("opencode", {"values": {"serverUrl": text_server}})
    assert await opencode.OpenCodeSession().list_models() == []
    session = opencode.OpenCodeSession()
    mcp = McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t")
    config = SessionConfig(model="opencode/big-pickle", cwd=tmp_path, mode=ChatMode.SUPERVISED, mcp=mcp)
    try:
        events = [event async for event in session.run_turn(config, "hi")]
    finally:
        await session.close()
    end = events[-1]
    assert isinstance(end, TurnCompleted)
    assert end.stop_reason == "error"
    assert "is not JSON" in str(end.error)
