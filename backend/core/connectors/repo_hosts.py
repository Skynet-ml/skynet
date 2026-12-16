"""Pick the GitHub, GitLab or Bitbucket module for a repository run.

Callers that read, clone or publish a repository hold a provider slug next
to the ``owner/name`` path. This module maps the slug to the host's module
and gives the three calls whose names differ between hosts: the token
lookup, the commit pin, the opening of the pull or merge request and the
creation of a new repository.
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

from ..api.errors import DomainError
from ..config import settings
from . import bitbucket, github, gitlab
from .github_create_repo import CreatedRepository, checked_paths, push_initial_commit
from .github_create_repo import create_repository as github_create_repository
from .github_publish import HardeningSummary, PublishedChange, open_pull_request
from .github_repo import RepoFetchError, mac_git_advice
from .github_repo import resolve_commit as github_resolve_commit
from .oauth import current_oauth_token
from .transport import label
from .vault import ConnectorVault

HOSTS: dict[str, ModuleType] = {github.PROVIDER: github, gitlab.PROVIDER: gitlab, bitbucket.PROVIDER: bitbucket}
DEFAULT_PROVIDER = github.PROVIDER


def host(provider: str | None) -> ModuleType:
    """Return the connector module of a repository host.

    Args:
        provider: ``github``, ``gitlab`` or ``bitbucket``; ``None`` means GitHub,
            for runs saved before other hosts existed.

    Returns:
        The module.

    Raises:
        RepoFetchError: For any other slug.
    """
    module = HOSTS.get(provider or DEFAULT_PROVIDER)
    if module is None:
        raise RepoFetchError(f"'{provider}' is not a supported repository host.")
    return module


def provider_of(repo: dict[str, Any]) -> str:
    """Return the host slug of a stored ``target.repo`` block.

    Args:
        repo: The run's repository block.

    Returns:
        Its ``provider``, or ``github`` for blocks saved before other hosts existed.

    Raises:
        RepoFetchError: For a slug that is not a repository host.
    """
    return host(repo.get("provider")).PROVIDER


def git_kwargs(provider: str) -> dict[str, str]:
    """Return the keyword that points the git clone and push helpers at a host.

    GitHub calls get no keyword, so they keep the exact call they had before
    other hosts existed.

    Args:
        provider: The repository host.

    Returns:
        ``{}`` for GitHub, else ``{"provider": provider}``.
    """
    return {} if provider == DEFAULT_PROVIDER else {"provider": provider}


def mac_advice(provider: str | None) -> str:
    """Tell a Mac user what the Mac app can do with a repository host.

    Only GitHub has a git path on the Mac (SKY-1249). GitLab and Bitbucket
    have none, so the Mac reads only their public repositories, with no
    credentials, and never pushes to them.

    Args:
        provider: The repository host.

    Returns:
        The advice sentence, with the host's name.
    """
    module = host(provider)
    if module.PROVIDER == DEFAULT_PROVIDER:
        return mac_git_advice()
    name = label(module.PROVIDER)
    return (
        f"The Mac app reads only public {name} repositories and cannot push to {name}."
        " Use a public repository, run a local folder, or run this repository on the web."
    )


def host_token(engine: Any, username: str, provider: str | None) -> str:
    """Return a usable token from the user's connection to a repository host.

    Args:
        engine: SQLAlchemy engine holding the connector vault.
        username: Owner of the connection.
        provider: The repository host.

    Returns:
        The bearer token, refreshed when an OAuth token went stale.

    Raises:
        RepoFetchError: When the host is not connected or the link expired, and
            always on the Mac (``local_mode``), which holds no host token.
    """
    module = host(provider)
    if settings.local_mode:
        # The Mac uses its own git credentials, like Claude Code and Codex, and never a hosted token (SKY-1239).
        raise RepoFetchError(mac_advice(provider))
    try:
        return current_oauth_token(module.oauth_app(), ConnectorVault(engine), username)
    except DomainError as error:
        raise RepoFetchError(
            f"Connect {label(module.PROVIDER)} again: the connection is missing or has expired."
        ) from error


def resolve_commit(provider: str | None, token: str | None, repository: str, branch: str | None) -> str:
    """Pin a branch, or the default branch, to its current commit on a host.

    Args:
        provider: The repository host.
        token: Host token with read access to the repository; ``None`` calls
            anonymously, which reaches public repositories only.
        repository: The repository path.
        branch: Branch to pin; ``None`` picks the default branch.

    Returns:
        The 40-character commit id.

    Raises:
        RepoFetchError: When the host refuses the lookup.
    """
    module = host(provider)
    if module is github:
        return github_resolve_commit(token, repository, branch)
    return module.resolve_commit(token, repository, branch)


def open_change(
    provider: str | None,
    token: str,
    repository: str,
    *,
    head: str,
    base_branch: str | None,
    title: str,
    body: str,
    hardening: HardeningSummary | None = None,
) -> PublishedChange:
    """Open a draft pull request (GitHub, Bitbucket) or merge request (GitLab).

    Args:
        provider: The repository host.
        token: Host token with write access.
        repository: The repository path.
        head: The pushed branch.
        base_branch: Branch to merge into; ``None`` picks the default branch.
        title: Title of the change.
        body: Description of the change.
        hardening: The run's finished hardening job, if any.

    Returns:
        The opened change.

    Raises:
        RepoPublishError: When the host refuses the request.
    """
    module = host(provider)
    if module is github:
        return open_pull_request(
            token, repository, head=head, base_branch=base_branch, title=title, body=body, hardening=hardening
        )
    return module.open_change(
        token, repository, head=head, base_branch=base_branch, title=title, body=body, hardening=hardening
    )


def create_repository_with_files(
    provider: str,
    token: str,
    name: str,
    files: dict[str, str],
    *,
    private: bool,
    description: str | None = None,
    message: str = "Initial commit",
) -> CreatedRepository:
    """Create a repository on a host and push ``files`` as its first commit.

    Args:
        provider: ``github``, ``gitlab`` or ``bitbucket``.
        token: Host token that may create repositories and push.
        name: Repository name.
        files: Repository-relative path to text content.
        private: Whether only the user can see the repository.
        description: Optional one-line description.
        message: First commit message.

    Returns:
        The repository, its default branch and the pinned first commit.

    Raises:
        RepoCreateError: When creation or the first push fails.
        RepoFetchError: For a slug that is not a repository host.
    """
    module = host(provider)
    checked_paths(files)
    create = github_create_repository if module is github else module.create_repository
    full_name, branch = create(token, name, private=private, description=description)
    commit = push_initial_commit(full_name, branch, files, message, token, provider=module.PROVIDER)
    return CreatedRepository(full_name=full_name, default_branch=branch, commit=commit)
