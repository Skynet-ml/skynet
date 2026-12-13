"""Tests for the generic ``POST /local/cli-usage/{cli}/reset`` route."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...config import settings
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_cli_usage as local_cli_usage_router
from ..routers.local_cli_usage import create_local_cli_usage_router


def _client(*, signed_in: bool = True) -> TestClient:
    """Build a client over the usage router only.

    Args:
        signed_in: Whether the client is signed in as the local user.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    if signed_in:
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username="local@skynet.local", role="user", groups=()
        )
    return TestClient(app)


def test_reset_route_is_404_and_hidden_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments answer 404, keep the route out of the schema and use no reset.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *_a: pytest.fail("reset ran"))
    client = _client()
    assert client.post("/local/cli-usage/claude/reset").status_code == 404
    assert isinstance(client.app, FastAPI)
    assert "/local/cli-usage/{cli}/reset" not in client.app.openapi()["paths"]


@pytest.mark.parametrize("cli", ["claude", "antigravity"])
def test_reset_route_uses_the_named_cli_reset(monkeypatch: pytest.MonkeyPatch, cli: str) -> None:
    """In local mode the route passes only the CLI id and returns its outcome.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
        cli: The CLI under test.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *args: calls.append(args) or "reset")
    response = _client().post(f"/local/cli-usage/{cli}/reset", json={"grant_id": "other"})
    assert response.status_code == 200
    assert response.json() == {"outcome": "reset"}
    assert calls == [(cli, settings)]


def test_codex_reset_goes_through_the_generic_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Codex reset runs ``use_cli_reset``, which also ends the saved cap.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *args: calls.append(args) or "reset")
    assert _client().post("/local/cli-usage/codex/reset").json() == {"outcome": "reset"}
    assert calls == [("codex", settings)]


def test_reset_route_refuses_an_unknown_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI id outside the catalog is refused before any reset runs.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *_a: pytest.fail("reset ran"))
    assert _client().post("/local/cli-usage/gemini/reset").status_code == 422


def test_reset_route_needs_a_signed_in_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request with no sign-in is refused and uses no reset.

    Args:
        monkeypatch: Pytest fixture that patches the code under test.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *_a: pytest.fail("reset ran"))
    assert _client(signed_in=False).post("/local/cli-usage/claude/reset").status_code == 401
