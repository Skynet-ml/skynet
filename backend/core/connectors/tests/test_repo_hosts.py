"""Tests for the provider-to-host dispatch of repository runs."""

from __future__ import annotations

from typing import Any

import pytest

from ...api.errors import DomainError
from .. import bitbucket, github, github_repo, gitlab, repo_hosts
from ..github_create_repo import RepoCreateError
from ..github_publish import PublishedChange
from ..github_repo import RepoFetchError


def test_host_maps_each_slug_and_defaults_to_github() -> None:
    """Each slug returns its module; a missing slug is GitHub."""
    assert repo_hosts.host("github") is github
    assert repo_hosts.host("gitlab") is gitlab
    assert repo_hosts.host("bitbucket") is bitbucket
    assert repo_hosts.host(None) is github
    with pytest.raises(RepoFetchError, match="not a supported repository host"):
        repo_hosts.host("azure")


def test_provider_of_reads_old_and_new_repo_blocks() -> None:
    """A block saved before other hosts existed is GitHub."""
    assert repo_hosts.provider_of({"full_name": "a/b"}) == "github"
    assert repo_hosts.provider_of({"full_name": "a/b", "provider": "gitlab"}) == "gitlab"


def test_git_kwargs_leave_github_calls_unchanged() -> None:
    """GitHub gets no keyword; other hosts name themselves."""
    assert repo_hosts.git_kwargs("github") == {}
    assert repo_hosts.git_kwargs("bitbucket") == {"provider": "bitbucket"}


def test_host_token_uses_the_host_oauth_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The token comes from the host's OAuth app and the user's vault entry."""
    calls: list[tuple[str, str]] = []

    def fake_token(app: Any, _vault: Any, username: str) -> str:
        """Record the app and user, and return a token."""
        calls.append((app.provider, username))
        return "tok"

    monkeypatch.setattr(repo_hosts, "current_oauth_token", fake_token)
    assert repo_hosts.host_token(object(), "alice", "gitlab") == "tok"
    assert calls == [("gitlab", "alice")]


def test_host_token_missing_connection_is_a_fetch_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing or expired connection asks the user to connect the host again."""

    def refuse(*_args: Any) -> str:
        """Fail as the vault does for a missing connection."""
        raise DomainError("connectors.not_connected", status=404)

    monkeypatch.setattr(repo_hosts, "current_oauth_token", refuse)
    with pytest.raises(RepoFetchError, match="Connect Bitbucket again"):
        repo_hosts.host_token(object(), "alice", "bitbucket")


def test_resolve_commit_dispatches_by_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub keeps its own resolver; the other hosts use their module."""
    monkeypatch.setattr(repo_hosts, "github_resolve_commit", lambda *a: f"gh:{a}")
    monkeypatch.setattr(gitlab, "resolve_commit", lambda *a: f"gl:{a}")
    assert repo_hosts.resolve_commit(None, "t", "a/b", "main") == "gh:('t', 'a/b', 'main')"
    assert repo_hosts.resolve_commit("gitlab", "t", "a/b", None) == "gl:('t', 'a/b', None)"


def test_open_change_dispatches_by_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub opens a pull request through its publisher; Bitbucket through its module."""
    opened: list[str] = []

    def fake(name: str) -> Any:
        """Build a stub opener that records ``name``."""

        def open_it(_token: str, _repo: str, **kwargs: Any) -> PublishedChange:
            """Record the call and return a change."""
            opened.append(name)
            return PublishedChange(branch=kwargs["head"], url="u", number=1, draft=True)

        return open_it

    monkeypatch.setattr(repo_hosts, "open_pull_request", fake("github"))
    monkeypatch.setattr(bitbucket, "open_change", fake("bitbucket"))
    for provider in ("github", "bitbucket"):
        change = repo_hosts.open_change(provider, "t", "a/b", head="h", base_branch=None, title="T", body="B")
        assert change.branch == "h"
    assert opened == ["github", "bitbucket"]


@pytest.mark.parametrize(
    ("provider", "module", "origin"),
    [
        ("github", None, "https://github.com"),
        ("gitlab", gitlab, "https://gitlab.com"),
        ("bitbucket", bitbucket, "https://bitbucket.org"),
    ],
)
def test_create_repository_with_files_uses_the_host_and_its_git_origin(
    monkeypatch: pytest.MonkeyPatch, provider: str, module: Any, origin: str
) -> None:
    """Each host creates the repository, then the first commit goes to that host's git origin."""
    created: list[tuple[str, bool, str | None]] = []

    def create(token: str, name: str, *, private: bool, description: str | None = None) -> tuple[str, str]:
        """Record the create call.

        Args:
            token: Host token.
            name: Repository name.
            private: Visibility.
            description: Optional description.

        Returns:
            The full name and branch.
        """
        created.append((name, private, description))
        return f"alice/{name}", "trunk"

    pushes: list[dict[str, Any]] = []

    def push(repository: str, branch: str, files: dict[str, str], message: str, token: str, **kwargs: Any) -> str:
        """Record the push and resolve the remote the real push would use.

        Args:
            repository: Full name.
            branch: Branch to push.
            files: First-commit files.
            message: Commit message.
            token: Host token.
            **kwargs: The ``provider`` keyword.

        Returns:
            A fake commit.
        """
        pushes.append({"repository": repository, "branch": branch, "token": token, **kwargs})
        return "f" * 40

    if module is None:
        monkeypatch.setattr(repo_hosts, "github_create_repository", create)
    else:
        monkeypatch.setattr(module, "create_repository", create)
    monkeypatch.setattr(repo_hosts, "push_initial_commit", push)
    result = repo_hosts.create_repository_with_files(provider, "tok", "app", {"README.md": "# app\n"}, private=True)
    assert (result.full_name, result.default_branch, result.commit) == ("alice/app", "trunk", "f" * 40)
    assert created == [("app", True, None)]
    assert pushes == [{"repository": "alice/app", "branch": "trunk", "token": "tok", "provider": provider}]
    assert github_repo.git_host(pushes[0]["provider"])[0] == origin


def test_create_repository_with_files_checks_paths_before_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad file path fails before any repository is created."""
    monkeypatch.setattr(gitlab, "create_repository", lambda *_a, **_k: pytest.fail("host called"))
    with pytest.raises(RepoCreateError):
        repo_hosts.create_repository_with_files("gitlab", "tok", "app", {"../x": "y"}, private=True)


@pytest.mark.parametrize(("provider", "name"), [("gitlab", "GitLab"), ("bitbucket", "Bitbucket")])
def test_the_mac_never_reads_a_host_token_from_the_vault(
    monkeypatch: pytest.MonkeyPatch, provider: str, name: str
) -> None:
    """On the Mac, ``host_token`` reads no vault and says that only public repositories work (SKY-1265).

    Args:
        monkeypatch: Pytest fixture used to set local mode and watch the vault.
        provider: The repository host.
        name: The host name the message names.
    """

    def read(*_: Any) -> str:
        """Fail the test when the vault is read.

        Args:
            *_: Ignored arguments.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("The Mac must not read a git token from the vault.")

    monkeypatch.setattr(repo_hosts.settings, "local_mode", True)
    monkeypatch.setattr(repo_hosts, "current_oauth_token", read)

    with pytest.raises(RepoFetchError) as raised:
        repo_hosts.host_token(None, "alice", provider)

    message = str(raised.value)
    assert f"The Mac app reads only public {name} repositories and cannot push to {name}." in message
    assert "gh auth login" not in message
    assert "git credentials" not in message
