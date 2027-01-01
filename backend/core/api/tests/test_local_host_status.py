"""Tests for the routes of the automatic CLI updates and the host warnings."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...config import settings
from ...local import host_warnings
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.local_host_status import create_local_host_status_router


def _client() -> TestClient:
    """Build a client over this router only, signed in as the local user.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_local_host_status_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    return TestClient(app)


def test_the_routes_exist_only_in_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted deployment answers 404 and measures nothing."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(host_warnings, "read_warnings", lambda: pytest.fail("measured"))
    client = _client()
    assert client.get("/local/host-warnings").status_code == 404
    assert client.get("/local/cli-auto-update").status_code == 404
    assert client.put("/local/cli-auto-update", json={"enabled": True}).status_code == 404
    assert client.get("/local/data-receiver").status_code == 404
    assert client.put("/local/data-receiver", json={"level": "full"}).status_code == 404


def test_the_setting_and_the_warnings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The setting stays after a change, and the warnings pass through."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    client = _client()
    assert client.get("/local/cli-auto-update").json() == {"enabled": False}
    assert client.put("/local/cli-auto-update", json={"enabled": True}).json() == {"enabled": True}
    assert client.get("/local/cli-auto-update").json() == {"enabled": True}
    warning = {"kind": "disk", "since": 1.0, "bytes": 5}
    monkeypatch.setattr(host_warnings, "read_warnings", lambda: [warning])
    assert client.get("/local/host-warnings").json() == {"warnings": [warning]}
    monkeypatch.setattr(settings, "local_state_dir", "")
    assert client.put("/local/cli-auto-update", json={"enabled": True}).status_code == 500


def test_the_level_of_the_usage_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Without a receiver the level is off, whatever was asked. With one, the choice stays."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(settings, "data_receiver_url", "")
    client = _client()
    assert client.get("/local/data-receiver").json() == {"receiver": None, "level": "off"}
    monkeypatch.setattr(settings, "data_receiver_url", "https://data.example.test")
    assert client.get("/local/data-receiver").json() == {"receiver": "data.example.test", "level": "off"}
    assert client.put("/local/data-receiver", json={"level": "full"}).json()["level"] == "full"
    assert client.get("/local/data-receiver").json()["level"] == "full"
    assert client.put("/local/data-receiver", json={"level": "all"}).status_code == 422
    monkeypatch.setattr(settings, "local_state_dir", "")
    assert client.put("/local/data-receiver", json={"level": "minimal"}).status_code == 500
