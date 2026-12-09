"""Report what the single-user Mac app needs on this machine. [INTERNAL]

``GET /local/status`` and ``GET /local/skills`` exist only in local mode. Hosted deployments answer 404
and leave it out of the OpenAPI schema, so the public API contract is the same
with or without local mode.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ...config import settings
from ...local.cli_probe import docker_status, probe_clis
from ...local.picked_folders import is_picked
from ...service_gateway.agents.skills import discover_skills
from ...service_gateway.optimization.blackbox.container_sandbox import container_status
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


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
        A FastAPI ``APIRouter`` exposing ``GET /local/status`` and ``GET /local/skills``.
    """
    router = APIRouter()

    @router.get("/local/status", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def local_status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report the sandbox runtime, the sandbox image, and each coding CLI.

        Args:
            user: The signed-in local user.

        Returns:
            ``{local_mode, version, sandbox_provider, docker | container:
            {available, error}, sandbox_image, clis: [CliStatus, ...]}``.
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
            "clis": [asdict(status) for status in probe_clis(settings)],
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

    return router
