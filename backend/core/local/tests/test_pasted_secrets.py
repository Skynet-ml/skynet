"""A pasted key goes to a private file for a day, and to nowhere else."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...api.auth import AuthenticatedUser, get_authenticated_user
from ...api.routers.local_pasted_secrets import create_local_pasted_secrets_router
from ...config import settings
from .. import pasted_secrets


@pytest.fixture
def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Serve the route with its files in a temporary folder.

    Args:
        tmp_path: The state folder.
        monkeypatch: Points the settings to it.

    Returns:
        The client.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    app = FastAPI()
    app.include_router(create_local_pasted_secrets_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser("a", "user", ())
    return TestClient(app)


def test_a_key_goes_to_a_private_file(http: TestClient, tmp_path: Path) -> None:
    """The answer names the file and does not repeat the key."""
    answer = http.post("/local/pasted-secrets", json={"value": "not-a-real-key"})
    file = Path(answer.json()["file"])
    assert file.parent == tmp_path / "secrets" / "files"
    assert file.read_text() == "not-a-real-key"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700
    assert "not-a-real-key" not in answer.text


def test_a_long_secret_fits_but_not_a_file(http: TestClient) -> None:
    """The route takes what the ``/secret`` dialog takes: 4096 characters."""
    assert http.post("/local/pasted-secrets", json={"value": "a" * 4096}).status_code == 200
    assert http.post("/local/pasted-secrets", json={"value": "a" * 4097}).status_code == 422


def test_the_route_is_for_the_desktop_app(http: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted server stores no key."""
    monkeypatch.setattr(settings, "local_mode", False)
    assert http.post("/local/pasted-secrets", json={"value": "not-a-real-key"}).status_code >= 400
    assert not (tmp_path / "secrets").exists()


def test_only_an_old_key_file_goes(http: TestClient) -> None:
    """The sweep leaves a new key and a file that it did not make."""
    old, new = pasted_secrets.store("old"), pasted_secrets.store("new")
    other = old.parent / "notes.txt"
    other.write_text("mine")
    past = time.time() - pasted_secrets.LIFETIME_SECONDS - 1
    for path in (old, other):
        os.utime(path, (past, past))
    pasted_secrets.sweep()
    assert not old.exists()
    assert new.exists()
    assert other.exists()
