"""The Mac app's project actions: named commands that the user runs in the Terminal tab. [INTERNAL]

The routes list, save, delete and reset actions, and record that the user trusts a command from the
repository's file. They run nothing: the page types the line into the chat's terminal when the user
clicks. No route has the ``agent`` tag, so an agent gets no tool that trusts a command. Every route
exists only in local mode.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from ...config import settings
from ...local import project_actions
from ...local.picked_folders import engine_path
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
    preview: str = Field(default="", max_length=2048)
    open_preview: bool = False
    stop_on_settle: bool = False
    everywhere: bool = False


# The body of ``POST /local/project-actions/delete``.
class DeleteActionRequest(ProjectFolders):
    id: str = Field(max_length=64)
    everywhere: bool = False


# The body of ``POST /local/project-actions/trust``: the full text that the user saw, and the address that it opens.
class TrustCommandRequest(ProjectFolders):
    command: str = Field(min_length=1, max_length=4096)
    opens: str | None = Field(default=None, max_length=2048)


def _listing(folders: ProjectFolders) -> dict[str, Any]:
    """List the actions, the answer of every route.

    Args:
        folders: The project and the chat's folder.

    Returns:
        ``{actions: [...], own}``, see :func:`core.local.project_actions.list_actions`. ``own`` is
        true when the project's list replaces the list for all projects.
    """
    return {
        "actions": project_actions.list_actions(folders.project, folders.folder, settings.local_state_dir),
        "own": project_actions.has_own_list(folders.project, settings.local_state_dir),
    }


async def _check(folders: ProjectFolders) -> None:
    """Refuse a folder that the user did not pick in the app, where the chat engine runs.

    Args:
        folders: The project and the chat's folder. With the engine in WSL they get the real paths that the check
            approved, because the actions then run there.

    Raises:
        DomainError: 403 ``local.folder_not_picked``.
    """
    real: dict[str, str] = {}
    for folder in {folders.project, folders.folder}:
        path = await asyncio.to_thread(engine_path, folder, settings.local_state_dir)
        if path is None:
            raise DomainError("local.folder_not_picked", status=403)
        real[folder] = path
    folders.project, folders.folder = real[folders.project], real[folders.folder]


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
            ``{actions: [...], own}``.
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
            ``{actions: [...], own, saved}``; ``saved`` is false for an unknown id and for a full list.

        Raises:
            HTTPException: 422 when the preview address is not a web address.
        """
        await _check(req)
        preview = project_actions.preview_address(req.preview)
        if req.preview.strip() and preview is None:
            raise HTTPException(status_code=422, detail="invalid_preview")
        saved = await asyncio.to_thread(
            project_actions.save_action,
            req.project,
            settings.local_state_dir,
            name=req.name,
            command=req.command,
            action_id=req.id,
            preview=preview,
            open_preview=req.open_preview,
            stop_on_settle=req.stop_on_settle,
            everywhere=req.everywhere,
        )
        return {**await asyncio.to_thread(_listing, req), "saved": saved}

    @router.post("/delete")
    async def delete_action(req: DeleteActionRequest) -> dict[str, Any]:
        """Remove a saved action.

        Args:
            req: The action.

        Returns:
            ``{actions: [...], own}``.
        """
        await _check(req)
        await asyncio.to_thread(
            project_actions.delete_action, req.project, settings.local_state_dir, req.id, everywhere=req.everywhere
        )
        return await asyncio.to_thread(_listing, req)

    @router.post("/reset")
    async def reset_actions(req: ProjectFolders) -> dict[str, Any]:
        """Remove the project's own list, so that the project follows the list for all projects.

        Args:
            req: The project and the chat's folder.

        Returns:
            ``{actions: [...], own}``; ``own`` is false.
        """
        await _check(req)
        await asyncio.to_thread(project_actions.reset_actions, req.project, settings.local_state_dir)
        return await asyncio.to_thread(_listing, req)

    @router.post("/trust")
    async def trust_command(req: TrustCommandRequest) -> dict[str, Any]:
        """Record that the user read a command of the repository and trusts its exact text.

        Args:
            req: The command.

        Returns:
            ``{actions: [...], own}``, where the command now has its line.
        """
        await _check(req)
        await asyncio.to_thread(
            project_actions.trust_command, req.project, settings.local_state_dir, req.command, req.opens
        )
        return await asyncio.to_thread(_listing, req)

    return router
