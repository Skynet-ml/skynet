"""Route tests for the GitLab repository picker, against stubbed host APIs."""

from __future__ import annotations

import base64
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from urllib.parse import unquote

import httpx
import pytest

from ...config import settings
from ...connectors.vault import ConnectorVault
from .test_connectors_router import (
    _make_client,
    _response,
    vault_key,  # noqa: F401 - fixture re-export
)

SHA = "c" * 40


def _gitlab_api(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Answer the gitlab.com calls the picker routes make.

    Args:
        method: HTTP method.
        url: Full request URL.
        **kwargs: The request's keyword arguments.

    Returns:
        A canned response.

    Raises:
        AssertionError: For a call the test does not expect.
    """
    path = unquote(url.removeprefix("https://gitlab.com/api/v4"))
    if path == "/user":
        return _response(200, {"username": "alice"})
    if path == "/projects":
        project = {"path_with_namespace": "team/sub/bot", "visibility": "private", "default_branch": "main"}
        return _response(200, [project])
    if path == "/projects/team/sub/bot":
        return _response(200, {"default_branch": "main"})
    if path == "/projects/team/sub/bot/repository/branches":
        return _response(200, [{"name": "main"}, {"name": "dev"}] if kwargs["params"]["page"] == 1 else [])
    if path == "/projects/team/sub/bot/repository/commits":
        return _response(200, [{"id": SHA, "message": "First\nrest", "committed_date": "2026-11-01T00:00:00Z"}])
    if path == "/projects/team/sub/bot/repository/tree":
        return _response(200, [{"path": "app.py", "type": "blob"}])
    if path == "/projects/team/sub/bot/repository/files/app.py":
        encoded = base64.b64encode(b"print(1)\n").decode()
        return _response(200, {"content": encoded, "encoding": "base64", "size": 9})
    raise AssertionError(f"unexpected call {method} {url}")


@pytest.mark.usefixtures("vault_key")
def test_gitlab_picker_routes_list_and_read() -> None:
    """A linked GitLab account lists projects, branches, the tree and one file."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_gitlab_api):
        linked = client.put("/connectors/gitlab/credentials", json={"fields": {"token": "glpat-x"}})
        repos = client.get("/connectors/gitlab/repos")
        branches = client.get("/connectors/gitlab/branches", params={"repo": "team/sub/bot"})
        tree = client.get("/connectors/gitlab/tree", params={"repo": "team/sub/bot"})
        commits = client.get("/connectors/gitlab/commits", params={"repo": "team/sub/bot", "branch": "dev"})
        file = client.get("/connectors/gitlab/file", params={"repo": "team/sub/bot", "path": "app.py", "ref": SHA})
        raw = client.get("/connectors/gitlab/raw", params={"repo": "team/sub/bot", "path": "app.py", "ref": SHA})
    assert raw.content == b"print(1)\n"
    assert linked.status_code == 200, linked.text
    assert repos.json()["repositories"][0]["full_name"] == "team/sub/bot"
    assert branches.json() == {"default_branch": "main", "branches": ["main", "dev"]}
    assert tree.json()["entries"] == [{"path": "app.py", "type": "file"}]
    assert file.json()["text"] == "print(1)\n"
    assert commits.json() == {"commits": [{"sha": SHA, "title": "First", "date": "2026-11-01T00:00:00Z"}]}


@pytest.mark.usefixtures("vault_key")
def test_host_picker_needs_a_linked_account() -> None:
    """Every GitLab picker route answers 409 before GitLab is linked."""
    client, _ = _make_client()
    for route, params in (
        ("repos", {}),
        ("branches", {"repo": "team/bot"}),
        ("tree", {"repo": "team/bot"}),
        ("commits", {"repo": "team/bot"}),
        ("file", {"repo": "team/bot", "path": "README.md"}),
    ):
        response = client.get(f"/connectors/gitlab/{route}", params=params)
        assert response.status_code == 409, (route, response.text)
        assert response.json()["code"] == "connectors.not_connected"


@pytest.mark.usefixtures("vault_key")
@pytest.mark.parametrize("provider", ["notion", "bitbucket"])
def test_host_picker_refuses_other_providers(provider: str) -> None:
    """Only GitLab reaches the shared host routes; a retired host such as Bitbucket gets 422."""
    client, _ = _make_client()
    response = client.get(f"/connectors/{provider}/repos")
    assert response.status_code == 422


def _link(
    store: Any, provider: str, expires_in: timedelta, refresh_token: str | None = "rt", access_token: str = "old"
) -> ConnectorVault:
    """Store an OAuth grant for alice on ``provider``.

    Args:
        store: The test store from ``_make_client``.
        provider: Connector name.
        expires_in: Time until the access token expires; negative for a stale token.
        refresh_token: The stored refresh token, or ``None``.
        access_token: The stored access token.

    Returns:
        The vault that holds the grant.
    """
    vault = ConnectorVault(store.engine)
    vault.save(
        "alice",
        provider,
        access_token=access_token,
        auth_method="oauth",
        account_label="alice",
        refresh_token=refresh_token,
        expires_at=datetime.now(UTC) + expires_in,
    )
    return vault


@pytest.mark.usefixtures("vault_key")
@pytest.mark.parametrize(("provider", "name"), [("github", "GitHub"), ("gitlab", "GitLab")])
def test_revoked_token_gives_the_github_error_shape(provider: str, name: str) -> None:
    """A revoked GitLab token answers exactly like a revoked GitHub token: 409 ``connectors.rejected``."""
    client, store = _make_client()
    _link(store, provider, timedelta(hours=1))
    with patch("core.connectors.transport.CLIENT.request", return_value=_response(401, {"message": "revoked"})):
        response = client.get(f"/connectors/{provider}/repos")
    assert response.status_code == 409, response.text
    body = response.json()
    assert (body["code"], body["params"]) == ("connectors.rejected", {"provider": name})


@pytest.mark.usefixtures("vault_key")
@pytest.mark.parametrize("provider", ["github", "gitlab"])
@pytest.mark.parametrize("refresh_token", ["rt", None])
def test_expired_grant_gives_the_github_error_shape(
    monkeypatch: pytest.MonkeyPatch, provider: str, refresh_token: str | None
) -> None:
    """An expired GitLab grant whose refresh fails, or with no refresh token, answers like GitHub's."""
    monkeypatch.setattr(settings, f"{provider}_oauth_client_id", "client")
    client, store = _make_client()
    vault = _link(store, provider, -timedelta(minutes=1), refresh_token)
    with (
        patch("core.connectors.oauth.httpx.post", return_value=_response(400, {"error": "invalid_grant"})),
        patch("core.connectors.transport.CLIENT.request") as never,
    ):
        response = client.get(f"/connectors/{provider}/repos")
    never.assert_not_called()
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "connectors.expired"
    assert vault.get("alice", provider).status == "invalid"


@pytest.mark.usefixtures("vault_key")
def test_failed_refresh_logs_no_token(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A revoked grant whose refresh fails leaves no token text in the logs or the answer."""
    monkeypatch.setattr(settings, "gitlab_oauth_client_id", "client")
    client, store = _make_client()
    _link(store, "gitlab", -timedelta(minutes=1), "refresh-6f1d2c", "access-9b7e4a")
    refused = _response(400, {"error": "invalid_grant", "error_description": "Token was revoked"})
    with (
        caplog.at_level(logging.DEBUG),
        patch("core.connectors.oauth.httpx.post", return_value=refused),
        patch("core.connectors.transport.CLIENT.request") as never,
    ):
        response = client.get("/connectors/gitlab/branches", params={"repo": "team/bot"})
    never.assert_not_called()
    assert response.status_code == 409, response.text
    for secret in ("refresh-6f1d2c", "access-9b7e4a"):
        assert secret not in caplog.text
        assert secret not in response.text


@pytest.mark.usefixtures("vault_key")
def test_self_managed_gitlab_url_is_refused_on_the_route() -> None:
    """A self-managed GitLab URL answers 400 with a message that names the host and gitlab.com."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_gitlab_api):
        client.put("/connectors/gitlab/credentials", json={"fields": {"token": "glpat-x"}})
        response = client.get("/connectors/gitlab/branches", params={"repo": "https://gitlab.example.com/team/bot"})
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["code"] == "connectors.other_repo_host"
    assert body["params"] == {"provider": "GitLab", "host": "gitlab.example.com", "expected": "gitlab.com"}


@pytest.mark.usefixtures("vault_key")
@pytest.mark.parametrize("search", ["https://[::1/team/bot", "https://"])
def test_broken_url_search_is_a_400_not_a_500(search: str) -> None:
    """A broken URL in the picker search answers 400 ``invalid_ref``."""
    client, _ = _make_client()
    with patch("core.connectors.transport.CLIENT.request", side_effect=_gitlab_api):
        client.put("/connectors/gitlab/credentials", json={"fields": {"token": "glpat-x"}})
        response = client.get("/connectors/gitlab/repos", params={"search": search})
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "connectors.invalid_ref"


def _rejected_on_page_two(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Answer the first GitLab branch page and reject the token on the second.

    Args:
        method: HTTP method.
        url: Full request URL.
        **kwargs: The request's keyword arguments.

    Returns:
        A canned response.
    """
    if not url.endswith("/repository/branches"):
        return _response(200, {"default_branch": "main"})
    if kwargs["params"]["page"] == 1:
        return _response(200, [{"name": f"b{i}"} for i in range(100)])
    return _response(401, {"message": "401 Unauthorized"})


@pytest.mark.usefixtures("vault_key")
def test_token_rejected_on_a_later_page_gives_no_partial_list() -> None:
    """A 401 on the second branch page answers 409 ``connectors.rejected``, not the first page alone."""
    client, store = _make_client()
    _link(store, "gitlab", timedelta(hours=1))
    with patch("core.connectors.transport.CLIENT.request", side_effect=_rejected_on_page_two) as calls:
        response = client.get("/connectors/gitlab/branches", params={"repo": "team/bot"})
    assert any("page=2" in str(c) or "'page': 2" in str(c) for c in calls.call_args_list)
    assert response.status_code == 409, response.text
    body = response.json()
    assert (body["code"], body["params"]) == ("connectors.rejected", {"provider": "GitLab"})
    assert "branches" not in body


def _empty_repository(method: str, url: str, **kwargs: Any) -> httpx.Response:
    """Answer the GitLab calls for a project with no commits and no default branch.

    Args:
        method: HTTP method.
        url: Full request URL.
        **kwargs: The request's keyword arguments.

    Returns:
        A canned response.
    """
    path = unquote(url).removeprefix("https://gitlab.com/api/v4")
    if path == "/projects/team/empty":
        return _response(200, {"full_name": "team/empty", "default_branch": None})
    if path == "/projects/team/empty/repository/branches":
        return _response(200, [])
    return _response(404, {"message": "404 Tree Not Found"})


# GitLab asks the host for the commits of a project with no default branch, and the host answers 404.
@pytest.mark.usefixtures("vault_key")
def test_repository_with_no_default_branch_is_not_a_500() -> None:
    """An empty repository lists no branches and a null default; its tree and commits answer not found."""
    client, store = _make_client()
    _link(store, "gitlab", timedelta(hours=1))
    with patch("core.connectors.transport.CLIENT.request", side_effect=_empty_repository):
        branches = client.get("/connectors/gitlab/branches", params={"repo": "team/empty"})
        tree = client.get("/connectors/gitlab/tree", params={"repo": "team/empty"})
        commits = client.get("/connectors/gitlab/commits", params={"repo": "team/empty"})
    assert branches.status_code == 200, branches.text
    assert branches.json() == {"default_branch": None, "branches": []}
    not_found = {"provider": "GitLab"}
    assert tree.status_code == 404, tree.text
    assert (tree.json()["code"], tree.json()["params"]) == ("connectors.not_found", not_found)
    assert commits.status_code == 404, commits.text
    assert (commits.json()["code"], commits.json()["params"]) == ("connectors.not_found", not_found)
