"""Tests for the switch that keeps the computer awake: its file, its route and what the engine gets."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers import local_upkeep
from core.config import settings
from core.local.t3 import keep_awake
from core.local.t3.client import T3DisconnectedError, T3EngineError

URL = "/local/upkeep/keep-awake"


class _Engine:
    """An engine that notes the calls, or fails them."""

    def __init__(self) -> None:
        """Start without calls."""
        self.calls: list[tuple[Any, ...]] = []
        self.error: T3EngineError | None = None

    def client(self) -> _Engine:
        """Return the client, which is this object.

        Returns:
            This object.
        """
        return self

    async def call(self, *call: Any) -> None:
        """Note one call.

        Args:
            *call: The group, the method and its arguments.

        Raises:
            T3EngineError: The error of the test.
        """
        self.calls.append(call)
        if self.error:
            raise self.error


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Engine:
    """Put the file in the test's folder and a fake engine behind the route.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The fake engine.
    """
    fake = _Engine()
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(local_upkeep, "get_engine", lambda: fake)
    return fake


@pytest.fixture
def http(engine: _Engine) -> TestClient:
    """Serve the router to a signed-in user.

    Args:
        engine: The fake engine.

    Returns:
        The client.
    """
    app = FastAPI()
    app.include_router(local_upkeep.create_local_upkeep_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("a", "user", ())
    return TestClient(app)


def test_it_is_on_at_first_and_the_engine_follows(engine: _Engine, http: TestClient) -> None:
    """A change is stored and reaches the running engine."""
    assert http.get(URL).json() == {"enabled": True}
    assert http.put(URL, json={"enabled": False}).json() == {"enabled": False}
    assert http.get(URL).json() == {"enabled": False}
    assert engine.calls == [("keepAwake", "set", False)]


def test_without_an_engine_the_choice_waits_in_the_file(engine: _Engine, http: TestClient) -> None:
    """An engine that is off is not a failure: it gets the switch at its next start."""
    engine.error = T3DisconnectedError("disconnected", "off")
    assert http.put(URL, json={"enabled": False}).status_code == 200
    assert keep_awake.is_enabled() is False


def test_a_refusal_keeps_the_old_choice(engine: _Engine, http: TestClient) -> None:
    """The app and the engine never hold two different choices after a failed save."""
    engine.error = T3EngineError("refused", "no")
    assert http.put(URL, json={"enabled": False}).status_code == 502
    assert http.get(URL).json() == {"enabled": True}


def test_only_the_desktop_app_has_the_switch(
    engine: _Engine, http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the local mode nothing is stored."""
    monkeypatch.setattr(settings, "local_mode", False)
    assert http.put(URL, json={"enabled": False}).status_code == 404
    assert keep_awake.is_enabled() is True
    assert engine.calls == []


async def test_a_new_engine_gets_the_stored_choice(engine: _Engine) -> None:
    """The start of an engine sends the switch of the file."""
    keep_awake.set_enabled(False)
    await keep_awake.sync(engine)  # ty: ignore[invalid-argument-type]
    assert engine.calls == [("keepAwake", "set", False)]
