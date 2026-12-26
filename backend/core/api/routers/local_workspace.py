"""Clone a repository into a local folder for the Mac app's local mode (SKY-873). [INTERNAL]

``POST /local/workspace/clone`` exists only in local mode. Hosted deployments
answer 404 and leave it out of the OpenAPI schema.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...config import settings
from ...connectors.github import REPO_NAME
from ...connectors.github_repo import RepoFetchError
from ...local import workspace
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# The repository to clone, and the branch for a first clone; null picks the default branch.
class CloneRequest(BaseModel):
    repository: str = Field(pattern=REPO_NAME.pattern)
    branch: str | None = Field(default=None, min_length=1, max_length=255)


def create_local_workspace_router() -> APIRouter:
    """Build the local clone router.

    Returns:
        A FastAPI ``APIRouter`` exposing ``POST /local/workspace/clone``.
    """
    router = APIRouter()

    @router.post("/local/workspace/clone", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def clone_repository(request: CloneRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Clone a repository into its local folder once, and return the folder.

        Args:
            request: The repository and the branch for a first clone.
            user: The signed-in local user.

        Returns:
            ``{path, created}``. A second call returns the same path with
            ``created`` false, and does not change the folder.

        Raises:
            DomainError: 404 ``local.not_available`` when the desktop app gave no state folder.
            HTTPException: 409 when a folder that is not a clone is in the way or a name is
                not valid, 502 when the computer's git cannot clone the repository.
        """
        if not settings.local_state_dir:
            raise DomainError("local.not_available", status=404)
        try:
            folder, created = await asyncio.to_thread(
                workspace.ensure_clone, settings.local_state_dir, request.repository, request.branch
            )
        except workspace.WorkspaceError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepoFetchError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"path": str(folder), "created": created}

    return router
