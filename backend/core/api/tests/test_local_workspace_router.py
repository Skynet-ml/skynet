"""Tests for the local clone route (SKY-873)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ...config import settings
from ...connectors.github_repo import RepoFetchError
from ...local import workspace
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.local_workspace import create_local_workspace_router


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a client over the router with a temp state folder; local mode stays off until a test turns it on.

    Args:
        tmp_path: Temp folder.
        monkeypatch: Pytest fixture.

    Returns:
        The client.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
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
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    app.include_router(create_local_workspace_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    return TestClient(app)


def test_the_route_is_404_outside_local_mode(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments do not have the route, and it clones nothing."""
    called: list[str] = []
    monkeypatch.setattr(workspace, "ensure_clone", lambda *args: called.append("clone"))

    response = client.post("/local/workspace/clone", json={"repository": "acme/app"})

    assert (response.status_code, response.json()["code"]) == (404, "local.not_available")
    assert called == []


def test_the_route_returns_the_folder_and_whether_it_cloned(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The route passes the repository and branch to the clone and returns its folder."""
    monkeypatch.setattr(settings, "local_mode", True)
    seen: list[tuple[str, str, str | None]] = []

    def _clone(state_dir: str, repository: str, branch: str | None) -> tuple[Path, bool]:
        """Record the call and answer like a first clone.

        Args:
            state_dir: The state folder.
            repository: ``owner/name``.
            branch: The branch.

        Returns:
            The folder and ``True``.
        """
        seen.append((state_dir, repository, branch))
        return tmp_path / "clones" / "acme" / "app", True

    monkeypatch.setattr(workspace, "ensure_clone", _clone)

    response = client.post("/local/workspace/clone", json={"repository": "acme/app", "branch": "dev"})

    assert response.status_code == 200
    assert response.json() == {"path": str(tmp_path / "clones" / "acme" / "app"), "created": True}
    assert seen == [(str(tmp_path), "acme/app", "dev")]


@pytest.mark.parametrize(
    ("error", "status"),
    [(workspace.WorkspaceError("not a clone"), 409), (RepoFetchError("git clone failed"), 502)],
)
def test_the_route_reports_a_blocked_or_failed_clone(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    """A folder in the way answers 409, and a git failure answers 502 with git's reason."""
    monkeypatch.setattr(settings, "local_mode", True)

    def _clone(*args: object) -> tuple[Path, bool]:
        """Fail as the clone does.

        Args:
            *args: The clone arguments (unused).

        Raises:
            Exception: The test's error.
        """
        raise error

    monkeypatch.setattr(workspace, "ensure_clone", _clone)

    response = client.post("/local/workspace/clone", json={"repository": "acme/app"})

    assert response.status_code == status
    assert response.json()["detail"] == str(error)


def test_the_route_refuses_a_bad_repository_name(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that is not ``owner/name`` never reaches the clone."""
    monkeypatch.setattr(settings, "local_mode", True)

    assert client.post("/local/workspace/clone", json={"repository": "acme"}).status_code == 422
    assert client.post("/local/workspace/clone", json={"repository": "acme/app", "branch": ""}).status_code == 422


def test_the_route_needs_a_state_folder(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the Mac app's state folder, there is no place for the clone."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", "")

    assert client.post("/local/workspace/clone", json={"repository": "acme/app"}).status_code == 404
