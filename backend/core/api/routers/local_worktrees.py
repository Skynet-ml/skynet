"""The Git worktrees of local chats: choices for a new chat, settings, and the deletion of one.

* ``GET     /local/worktrees/options?path=`` — the branches and worktrees of a project.
* ``GET|PUT /local/worktrees/settings`` — the settings for all projects.
* ``GET|PUT /local/worktrees/project?path=`` — one project's settings.
* ``GET|DELETE /local/worktrees/conversations/{id}`` — a chat's worktree, also after the chat's deletion.

Only the desktop app has these routes. A folder must be one that the user opened in the app, and
the path to delete comes from Skynet's own record, never from the client.
"""

from __future__ import annotations

import asyncio
from pathlib import PurePath
from typing import Annotated, Any, Literal

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StringConstraints
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...local import chat_worktrees, worktrees, wsl_engine
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...local.worktrees import WorktreeError
from ...storage.models import AgentConversationModel, ChatWorktreeModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import turn_may_run, worktree_error
from .connectors import engine_folder
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_Folder = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
EnvMode = Literal["local", "worktree"]


# The settings for all projects. An empty ``worktrees_directory`` is the default folder.
class WorktreeSettings(BaseModel):
    default_env_mode: EnvMode
    start_from_origin: bool
    worktrees_directory: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4096)]


# One project's settings. A null mode is the setting for all projects.
class ProjectWorktreeSettings(BaseModel):
    default_env_mode: EnvMode | None
    setup_command: Annotated[str, StringConstraints(max_length=20_000)] | None


class WorktreeDeleteRequest(BaseModel):
    force: bool = False


# A chat's worktree, for the question at the chat's deletion.
class ConversationWorktree(BaseModel):
    worktree_path: str
    branch: str | None
    only_chat: bool
    dirty: bool


def _owned(session: Session, conversation_id: str, username: str) -> ChatWorktreeModel | None:
    """Load the worktree record of a caller's chat, also of a deleted one.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.
        username: The caller.

    Returns:
        The record, or ``None`` when the chat has no worktree.

    Raises:
        DomainError: 404 for an unknown chat, or another person's.
    """
    record = chat_worktrees.get(session, conversation_id)
    chat = session.get(AgentConversationModel, conversation_id)
    owners = {row.username for row in (record, chat) if row is not None}
    if owners != {username}:
        raise DomainError("agent.conversation.not_found", status=404)
    return record


def _describe(engine: Engine, conversation_id: str, username: str) -> ConversationWorktree | None:
    """Describe a chat's worktree.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        username: The caller.

    Returns:
        The worktree, or ``None`` when there is none that Skynet may delete.
    """
    with Session(engine) as session:
        record = _owned(session, conversation_id, username)
        if record is None or not record.worktree_path or not worktrees.is_managed(record.worktree_path):
            return None
        path, branch = record.worktree_path, record.branch
        if worktrees.is_removed(path):
            return None
        try:
            only_chat = not chat_worktrees.in_use(session, conversation_id, path)
        except WorktreeError:
            # Nobody knows, so the user gets no offer to delete it.
            only_chat = False
    return ConversationWorktree(worktree_path=path, branch=branch, only_chat=only_chat, dirty=worktrees.is_dirty(path))


def _delete(engine: Engine, conversation_id: str, username: str, force: bool) -> None:
    """Delete a chat's worktree. Its branch stays.

    Args:
        engine: The chat database.
        conversation_id: The chat.
        username: The caller.
        force: Whether the user agreed to lose uncommitted work.

    Raises:
        DomainError: 404 for an unknown chat or one with no worktree, 409 when the worktree must
            stay, 502 when git refuses.
    """
    with Session(engine) as session:
        record = _owned(session, conversation_id, username)
        if record is None or not record.worktree_path:
            raise DomainError("agent.conversation.not_found", status=404)
        project, path = record.project_path, record.worktree_path
        with worktrees.lock(project), worktrees.lock(path):
            chat = session.get(AgentConversationModel, conversation_id)
            if chat is not None and turn_may_run(chat):
                raise worktree_error(WorktreeError("agent.worktree.in_use", f"This chat still works in {path}."))
            try:
                if chat_worktrees.in_use(session, conversation_id, path):
                    raise WorktreeError("agent.worktree.in_use", f"Another chat works in {path}.")
                worktrees.remove(project, path, force=force)
            except WorktreeError as error:
                raise worktree_error(error) from error
            # A chat that still exists keeps its record: its next turn makes the worktree again.
            if chat is None:
                session.delete(record)
                session.commit()


def _engine_options(folder: PurePath) -> dict[str, Any]:
    """Describe the branches of a project in WSL, as :func:`core.local.worktrees.options` does for one on this disk.

    Args:
        folder: The real project folder.

    Returns:
        ``{git, current_branch, default_base, branches}``.

    Raises:
        HTTPException: 502 when the engine does not answer.
    """

    async def ask() -> Any:
        """Call the engine on the event loop that owns its client.

        Returns:
            The branches.
        """
        return await get_engine().client().call("worktrees", "listRefs", str(folder))

    try:
        refs = from_thread.run(ask)
    except T3EngineError as error:
        raise HTTPException(status_code=502, detail="The chat engine could not list the branches.") from error
    local = {ref["name"] for ref in refs if not ref["isRemote"]}
    rows = []
    for ref in refs:
        name, remote, tree = ref["name"], ref["isRemote"], ref["worktreePath"]
        # A local branch stands for its remote copy too.
        if remote and name.partition("/")[2] in {"HEAD", *local}:
            continue
        # The folder itself is not a worktree to choose.
        reusable = tree if tree and not remote and not folder.is_relative_to(tree) else None
        rows.append(
            {
                "name": name,
                "remote": remote,
                "current": not remote and ref["current"],
                "default": ref["isDefault"],
                "worktree_path": reusable,
            }
        )
    rows.sort(key=lambda row: (not row["current"], not row["default"]))
    return {
        "git": bool(rows),
        "current_branch": next((row["name"] for row in rows if row["current"]), None),
        "default_base": next((row["name"] for row in rows if row["default"]), None),
        "branches": rows,
    }


def create_local_worktrees_router(*, job_store: Any) -> APIRouter:
    """Build the router of the local chats' worktrees.

    Args:
        job_store: Job-store instance whose engine holds the chats.

    Returns:
        The router.
    """
    router = APIRouter(
        prefix="/local/worktrees",
        dependencies=[Depends(require_local_mode), Depends(get_authenticated_user)],
        include_in_schema=False,
    )

    @router.get("/options")
    def worktree_options(path: Annotated[_Folder, Query()]) -> dict[str, Any]:
        """List a project's branches and the worktrees that a chat can use again.

        Args:
            path: The project folder.

        Returns:
            ``{git, current_branch, default_base, branches}``.
        """
        folder = engine_folder(path)
        try:
            return _engine_options(folder) if wsl_engine.is_on() else worktrees.options(str(folder))
        except WorktreeError as error:
            raise worktree_error(error) from error

    @router.get("/settings")
    def get_settings() -> WorktreeSettings:
        """Read the settings for all projects.

        Returns:
            The settings.
        """
        return WorktreeSettings.model_validate(worktrees.read_settings())

    @router.put("/settings")
    def put_settings(req: WorktreeSettings) -> WorktreeSettings:
        """Store the settings for all projects.

        Args:
            req: The settings.

        Returns:
            The stored settings.
        """
        try:
            stored = worktrees.write_settings(req.default_env_mode, req.start_from_origin, req.worktrees_directory)
        except WorktreeError as error:
            raise worktree_error(error) from error
        return WorktreeSettings.model_validate(stored)

    @router.get("/project")
    def get_project(path: Annotated[_Folder, Query()]) -> ProjectWorktreeSettings:
        """Read one project's settings.

        Args:
            path: The project folder.

        Returns:
            The settings.
        """
        return ProjectWorktreeSettings.model_validate(worktrees.read_project(engine_folder(path)))

    @router.put("/project")
    def put_project(path: Annotated[_Folder, Query()], req: ProjectWorktreeSettings) -> ProjectWorktreeSettings:
        """Store one project's settings.

        Args:
            path: The project folder.
            req: The settings.

        Returns:
            The stored settings.
        """
        stored = worktrees.write_project(engine_folder(path), req.default_env_mode, req.setup_command)
        return ProjectWorktreeSettings.model_validate(stored)

    @router.get("/conversations/{conversation_id}")
    def get_conversation_worktree(conversation_id: str, user: AuthenticatedUserDep) -> ConversationWorktree | None:
        """Describe a chat's worktree.

        Args:
            conversation_id: The chat, which can be deleted already.
            user: The chat's owner.

        Returns:
            The worktree, or ``None`` when there is none that Skynet may delete.
        """
        return _describe(job_store.engine, conversation_id, user.username)

    @router.delete("/conversations/{conversation_id}", status_code=204)
    async def delete_conversation_worktree(
        conversation_id: str, user: AuthenticatedUserDep, req: WorktreeDeleteRequest | None = None
    ) -> None:
        """Delete a chat's worktree.

        Args:
            conversation_id: The chat, which can be deleted already.
            user: The chat's owner.
            req: Whether the user agreed to lose uncommitted work.
        """
        force = req is not None and req.force
        await asyncio.to_thread(_delete, job_store.engine, conversation_id, user.username, force)

    return router
