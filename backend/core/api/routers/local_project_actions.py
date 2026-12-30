"""The Mac app's project actions: named commands that the user runs in the Terminal tab. [INTERNAL]

The routes list, save and delete actions, and record that the user trusts a command from the
repository's file. They run nothing: the page types the line into the chat's terminal when the user
clicks. No route has the ``agent`` tag, so an agent gets no tool that trusts a command. Every route
exists only in local mode.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints

from ...config import settings
from ...local import project_actions
from ...local.picked_folders import is_picked
from ..auth import get_authenticated_user
from ..errors import DomainError
from .local_runtime import require_local_mode

_Folder = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
_Command = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


# The project, and the folder where the chat works: the project folder or a worktree of it.
class ProjectFolders(BaseModel):
    project: _Folder
    folder: _Folder


# The body of ``POST /local/project-actions/save``. No ``id`` adds a new action.
class SaveActionRequest(ProjectFolders):
    id: str | None = Field(default=None, max_length=64)
    name: _Name
    command: _Command


# The body of ``POST /local/project-actions/delete``.
class DeleteActionRequest(ProjectFolders):
    id: str = Field(max_length=64)


# The body of ``POST /local/project-actions/trust``: the full text that the user saw.
class TrustCommandRequest(ProjectFolders):
    command: str = Field(min_length=1, max_length=4096)


def _listing(folders: ProjectFolders) -> dict[str, Any]:
    """List the actions, the answer of every route.

    Args:
        folders: The project and the chat's folder.

    Returns:
        ``{actions: [...]}``, see :func:`core.local.project_actions.list_actions`.
    """
    return {"actions": project_actions.list_actions(folders.project, folders.folder, settings.local_state_dir)}


async def _check(folders: ProjectFolders) -> None:
    """Refuse a folder that the user did not pick in the app.

    Args:
        folders: The project and the chat's folder.

    Raises:
        DomainError: 403 ``local.folder_not_picked``.
    """
    for folder in {folders.project, folders.folder}:
        if not await asyncio.to_thread(is_picked, folder, settings.local_state_dir):
            raise DomainError("local.folder_not_picked", status=403)


def create_local_project_actions_router() -> APIRouter:
    """Build the project actions router.

    Returns:
        The router.
    """
    router = APIRouter(
        prefix="/local/project-actions",
        dependencies=[Depends(require_local_mode), Depends(get_authenticated_user)],
        include_in_schema=False,
    )

    @router.get("")
    async def list_actions(project: _Folder, folder: _Folder) -> dict[str, Any]:
        """List a project's actions.

        Args:
            project: The project folder.
            folder: The folder where the chat works.

        Returns:
            ``{actions: [...]}``.
        """
        folders = ProjectFolders(project=project, folder=folder)
        await _check(folders)
        return await asyncio.to_thread(_listing, folders)

    @router.post("/save")
    async def save_action(req: SaveActionRequest) -> dict[str, Any]:
        """Add an action that the user wrote, or change one.

        Args:
            req: The action.

        Returns:
            ``{actions: [...], saved}``; ``saved`` is false for an unknown id and for a full list.
        """
        await _check(req)
        saved = await asyncio.to_thread(
            project_actions.save_action,
            req.project,
            settings.local_state_dir,
            name=req.name,
            command=req.command,
            action_id=req.id,
        )
        return {**await asyncio.to_thread(_listing, req), "saved": saved}

    @router.post("/delete")
    async def delete_action(req: DeleteActionRequest) -> dict[str, Any]:
        """Remove a saved action.

        Args:
            req: The action.

        Returns:
            ``{actions: [...]}``.
        """
        await _check(req)
        await asyncio.to_thread(project_actions.delete_action, req.project, settings.local_state_dir, req.id)
        return await asyncio.to_thread(_listing, req)

    @router.post("/trust")
    async def trust_command(req: TrustCommandRequest) -> dict[str, Any]:
        """Record that the user read a command of the repository and trusts its exact text.

        Args:
            req: The command.

        Returns:
            ``{actions: [...]}``, where the command now has its line.
        """
        await _check(req)
        await asyncio.to_thread(project_actions.trust_command, req.project, settings.local_state_dir, req.command)
        return await asyncio.to_thread(_listing, req)

    return router
