"""Report what the single-user Mac app needs on this machine. [INTERNAL]

``GET /local/status``, ``GET /local/skills``, ``GET /local/host-cli/models``, the
``/local/host-cli/providers`` routes (list, registry search, ``PUT`` and ``DELETE`` one),
``GET``/``PUT /local/git-access`` and the git-access repository and branch lists exist only in local mode. Hosted deployments answer 404 and leave them out of
the OpenAPI schema, so the public API contract is the same with or without
local mode.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ...config import settings
from ...connectors.github import REPO_NAME
from ...connectors.github_repo import RepoFetchError
from ...local import git_access
from ...local.chat_providers import registry
from ...local.cli_probe import docker_status
from ...local.picked_folders import is_picked
from ...service_gateway.agents.skills import discover_skills
from ...service_gateway.optimization.blackbox.container_sandbox import container_status
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# The git access method the user picks for this Mac; null clears the choice (SKY-1249).
class GitAccessChoice(BaseModel):
    method: git_access.GitMethod | None


# One provider's choice in the Mac app; a blank label means the provider's own name.
class HostCliProviderChoice(BaseModel):
    enabled: bool = True
    label: str | None = None


def require_local_mode() -> None:
    """Hide a local-only route outside local mode.

    Raises:
        DomainError: 404 ``local.not_available`` when local mode is off.
    """
    if not settings.local_mode:
        raise DomainError("local.not_available", status=404)


def create_local_runtime_router() -> APIRouter:
    """Build the local-mode status router.

    Returns:
        A FastAPI ``APIRouter`` exposing ``GET /local/status``, ``GET /local/skills``,
        ``GET /local/host-cli/models``, the ``/local/host-cli/providers`` routes,
        ``GET``/``PUT /local/git-access``, ``GET /local/git-access/repos`` and
        ``GET /local/git-access/branches``.
    """
    router = APIRouter()

    @router.get("/local/status", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def local_status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report the sandbox runtime and the sandbox image.

        Args:
            user: The signed-in local user.

        Returns:
            ``{local_mode, version, sandbox_provider, docker | container:
            {available, error}, sandbox_image}``.
            The runtime key is ``container`` for the Apple container provider
            and ``docker`` otherwise.
        """
        provider = settings.local_sandbox_provider
        if provider == "apple_container":
            runtime_key, (available, error) = "container", container_status(settings)
        else:
            runtime_key, (available, error) = "docker", docker_status(settings)
        return {
            "local_mode": True,
            "version": settings.code_version,
            "sandbox_provider": provider,
            runtime_key: {"available": available, "error": error},
            "sandbox_image": settings.local_sandbox_image or None,
        }

    @router.get("/local/skills", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_skills(user: AuthenticatedUserDep, folder: str | None = None) -> dict[str, Any]:
        """List the installed skills for the composer's @ menu.

        Args:
            user: The signed-in local user.
            folder: The chat's folder, whose project skills join the list.

        Returns:
            ``{skills: [{name, description}, ...]}`` in Claude Code's order.

        Raises:
            DomainError: 403 ``local.folder_not_picked`` when the user did not pick the folder in the app.
        """
        if folder and not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
            raise DomainError("local.folder_not_picked", status=403)
        skills = await asyncio.to_thread(discover_skills, folder or None)
        return {"skills": [{"name": skill.name, "description": skill.description} for skill in skills]}

    @router.get("/local/host-cli/models", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_models(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the models of every host CLI chat provider installed on this Mac.

        Args:
            user: The signed-in local user.

        Returns:
            ``{models: [{value, label, provider, provider_label, reasoning_efforts, capabilities}, ...]}``,
            grouped by provider; a CLI that is not installed or fails adds no rows. ``capabilities``
            is the sorted list of the provider's optional features (``steer``, ``user_input`` and so on).
        """
        return {"models": await registry.host_cli_models()}

    @router.get("/local/host-cli/providers", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def host_cli_providers(user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the providers for Add provider and the setup tour, with install status only.

        Args:
            user: The signed-in local user.

        Returns:
            ``{providers: [{id, name, label, kind, binary, installed, enabled, added, login_command,
            install_url, description}, ...]}``.
        """
        return {"providers": await registry.provider_list()}

    @router.get(
        "/local/host-cli/providers/registry", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def host_cli_registry(user: AuthenticatedUserDep, query: str = Query("", max_length=200)) -> dict[str, Any]:
        """Search the ACP registry agents that run on this Mac; nothing is installed.

        Args:
            user: The signed-in local user.
            query: The search text.

        Returns:
            ``{agents: [{id, name, description, install_url, installed, added}, ...]}``.
        """
        return {"agents": await registry.registry_agents(query)}

    @router.put(
        "/local/host-cli/providers/{provider_id}", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def save_host_cli_provider(
        provider_id: str, choice: HostCliProviderChoice, user: AuthenticatedUserDep
    ) -> dict[str, Any]:
        """Add a provider, or change whether the composer shows it and its label.

        Args:
            provider_id: The provider, such as ``codex-cli`` or ``acp:goose``.
            choice: Whether it shows, and the user's name for it.
            user: The signed-in local user.

        Returns:
            ``{providers: [...]}``, the list after the change.

        Raises:
            HTTPException: 404 for an unknown provider, or when the Mac app gave no state folder;
                422 for a label that is too long.
        """
        try:
            await registry.save_provider(provider_id, enabled=choice.enabled, label=choice.label)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"providers": await registry.provider_list()}

    @router.delete(
        "/local/host-cli/providers/{provider_id}", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def remove_host_cli_provider(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Remove an added provider, or put a built-in CLI back to its default.

        Args:
            provider_id: The provider.
            user: The signed-in local user.

        Returns:
            ``{providers: [...]}``, the list after the change.

        Raises:
            HTTPException: 404 for an unknown provider, or when the Mac app gave no state folder.
        """
        try:
            await registry.remove_provider(provider_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown provider.") from error
        return {"providers": await registry.provider_list()}

    @router.get("/local/git-access", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_git_access(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report which git access methods work on this Mac and which one is picked (SKY-1249).

        Args:
            user: The signed-in local user.

        Returns:
            ``{methods: {gh, credential_helper, ssh: bool}, selected}``.
        """
        methods = await asyncio.to_thread(git_access.available_methods)
        return {"methods": methods, "selected": git_access.saved_method(settings.local_state_dir)}

    @router.put("/local/git-access", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def save_local_git_access(choice: GitAccessChoice, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Save the git access method that local GitHub runs use (SKY-1249).

        Args:
            choice: The picked method, or ``null`` to go back to the hosted connection.
            user: The signed-in local user.

        Returns:
            ``{selected}``.

        Raises:
            DomainError: 404 ``local.not_available`` when the Mac app gave no state folder.
        """
        if not settings.local_state_dir:
            raise DomainError("local.not_available", status=404)
        await asyncio.to_thread(git_access.save_method, settings.local_state_dir, choice.method)
        return {"selected": choice.method}

    @router.get("/local/git-access/repos", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_git_repositories(
        user: AuthenticatedUserDep, search: Annotated[str, Query(max_length=200)] = ""
    ) -> dict[str, Any]:
        """List the repositories the picker offers, with the Mac's own git (SKY-1249).

        Args:
            user: The signed-in local user.
            search: Search words, or ``owner/name``.

        Returns:
            ``{repositories: [...]}`` in the shape of ``GET /connectors/github/repos``;
            empty when no method is saved.

        Raises:
            HTTPException: 502 when the Mac's git or ``gh`` fails.
        """
        method = git_access.saved_method(settings.local_state_dir)
        if method is None:
            return {"repositories": []}
        try:
            repositories = await asyncio.to_thread(git_access.list_repositories, method, search)
        except RepoFetchError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"repositories": repositories}

    @router.get("/local/git-access/branches", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def local_git_branches(
        user: AuthenticatedUserDep, repo: Annotated[str, Query(pattern=REPO_NAME.pattern)]
    ) -> dict[str, Any]:
        """List a repository's branches with the Mac's own git (SKY-1249).

        Args:
            user: The signed-in local user.
            repo: The repository as ``owner/name``.

        Returns:
            ``{default_branch, branches}`` in the shape of ``GET /connectors/github/branches``;
            empty when no method is saved.

        Raises:
            HTTPException: 502 when the Mac's git cannot read the repository.
        """
        method = git_access.saved_method(settings.local_state_dir)
        if method is None:
            return {"default_branch": None, "branches": []}
        try:
            return await asyncio.to_thread(git_access.list_branches, method, repo)
        except RepoFetchError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    return router
