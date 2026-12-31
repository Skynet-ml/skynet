"""What a chat changed, for the owner's changes view (SKY-1409), and the branch of a local chat. [INTERNAL]

A web chat shows its saved repository copy. A local chat shows the folder where it works, read with
git on this computer, and only in local mode. The branch guard comes from T3 Code
(``sharedCheckoutGuard.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ...config import settings
from ...connectors.github import PROVIDER
from ...connectors.github_publish import RepoPublishError
from ...connectors.github_repo import RepoFetchError
from ...local import worktrees
from ...local.chat_changes import BranchError, checkout_root, read_local_changes, switch_branch
from ...local.chat_checkpoints import CheckpointError
from ...local.picked_folders import is_picked
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...local.t3.tools import WORKING
from ...service_gateway.agents.chat_repo_changes import (
    MAX_FILE_LINES,
    MAX_SHOWN_FILES,
    load_saved,
    may_still_read,
    read_changes,
)
from ...service_gateway.agents.chat_repo_publish import ChangeRefusedError
from ...service_gateway.agents.chat_workspace import REPO_FOLDER, SavedWorkspace
from ...service_gateway.agents.chat_workspace_group import extra_folder
from ...service_gateway.agents.repo_browser import RepoCheckoutError
from ...storage.models import AgentConversationModel, ChatWorktreeModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import LOCAL_PROVIDER, _owns, row_extra_repositories, row_workspace, turn_may_run

logger = logging.getLogger(__name__)

# Change it with the answer's fields or the comparison: a server with no ``APP_GIT_SHA`` has no other code version.
_ANSWER_VERSION = 2

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# Neighboring lines of one file. The first character of a line is " ", "+" or "-", as in git's patch.
class ChangedHunk(BaseModel):
    old_start: int
    new_start: int
    lines: list[str]


# ``added`` and ``removed`` are None when the file is too large to compare. ``note`` tells why there are no lines.
class ChangedFile(BaseModel):
    path: str
    old_path: str | None
    change: Literal["added", "edited", "removed", "renamed"]
    added: int | None
    removed: int | None
    note: Literal["too_large", "binary", "link", "mode", "private"] | None
    cut: bool
    hunks: list[ChangedHunk]


# ``folder`` holds the repository in the sandbox. ``file_count`` counts all changed files, and ``files`` holds the first ones. ``uncounted`` files are in no total. ``turns`` names the turns of a local chat that have their own diff.
class ChatChanges(BaseModel):
    repository: str | None = None
    folder: str = REPO_FOLDER
    branch: str | None = None
    commit: str | None = None
    file_count: int = 0
    added: int = 0
    removed: int = 0
    uncounted: int = 0
    max_files: int = MAX_SHOWN_FILES
    max_lines: int = MAX_FILE_LINES
    turns: list[int] = []
    files: list[ChangedFile] = []


# One branch of a local chat's repository. ``worktree_path`` names another folder that has it open.
class ChatBranch(BaseModel):
    name: str
    remote: bool
    current: bool
    default: bool
    worktree_path: str | None


# ``base`` is the branch that the chat's worktree started from, or else the repository's default one. ``busy_chats`` holds the titles of the chats that work in this checkout now.
class ChatBranches(BaseModel):
    git: bool = False
    current: str | None = None
    base: str | None = None
    branches: list[ChatBranch] = []
    busy_chats: list[str] = []


# The body of ``POST .../branch``. ``create`` makes the branch at the current commit.
class SwitchBranchRequest(BaseModel):
    branch: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    create: bool = False


def _cache_headers(owner: str, saved: SavedWorkspace, *shown: str | None) -> dict[str, str]:
    """Name an answer by all that it comes from, so the browser can ask for it again without a download.

    Args:
        owner: The chat's owner.
        saved: The state that the answer compares with its own commit.
        *shown: The repository, branch and folder that the answer names.

    Returns:
        The headers. The browser must ask the server before each use.
    """
    parts = [_ANSWER_VERSION, settings.app_git_sha, owner, saved.id, saved.state(), *shown]
    digest = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    return {"ETag": f'"{digest}"', "Cache-Control": "private, no-cache", "Vary": "Authorization"}


def _worktree(engine: Any, conversation_id: str) -> ChatWorktreeModel | None:
    """Read the worktree of a chat.

    Args:
        engine: The SQLAlchemy engine.
        conversation_id: The chat.

    Returns:
        The row, or ``None``, also while the table's migration did not run yet.
    """
    if not inspect(engine).has_table(ChatWorktreeModel.__tablename__):
        return None
    with Session(engine) as session:
        return session.get(ChatWorktreeModel, conversation_id)


def _work_folder(engine: Any, row: AgentConversationModel) -> tuple[Path, str | None] | None:
    """Find the folder where a local chat works.

    Args:
        engine: The SQLAlchemy engine.
        row: The chat.

    Returns:
        Its worktree or its project folder, and the worktree's base branch. ``None`` when the chat has no folder yet.

    Raises:
        DomainError: 400 ``local.folder_not_picked`` when the user did not open the folder to the app.
    """
    workspace = row_workspace(row)
    if workspace is None or workspace.repo_provider != LOCAL_PROVIDER or not workspace.repo_path:
        return None
    worktree = _worktree(engine, row.id)
    path = workspace.repo_path
    if worktree is not None and worktree.username == row.username:
        # The first message makes the worktree; the project folder is not where this chat works.
        if not worktree.worktree_path:
            return None
        path = worktree.worktree_path
    if not Path(path).is_dir():
        return None
    if not is_picked(path, settings.local_state_dir):
        raise DomainError("local.folder_not_picked", status=400)
    return Path(path), worktree.base if worktree is not None else None


async def _working_engine_chats() -> list[dict[str, Any]]:
    """List the chats of the local chat engine whose agent works now.

    Returns:
        Their summaries. Empty when the engine does not answer, as T3 Code's guard also allows the switch then.
    """
    if not settings.local_mode:
        return []
    try:
        chats = await get_engine().client().call("threads", "list")
    except T3EngineError as error:
        logger.warning("Could not ask the chat engine which chats work: %s", error.code)
        return []
    return [chat for chat in chats if chat["status"] in WORKING]


WorkingEngineChatsDep = Annotated[list[dict[str, Any]], Depends(_working_engine_chats)]


def _busy_chats(engine: Any, folder: Path, working: list[dict[str, Any]]) -> list[str]:
    """Name the chats whose agent works now in the checkout of a folder.

    Args:
        engine: The SQLAlchemy engine.
        folder: The folder.
        working: The engine chats of :func:`_working_engine_chats`.

    Returns:
        The titles, with the asking chat's own one when it works.
    """
    root = checkout_root(folder)
    with Session(engine) as session:
        rows = session.scalars(
            select(AgentConversationModel).where(
                AgentConversationModel.repo_provider == LOCAL_PROVIDER, AgentConversationModel.activity_at.is_not(None)
            )
        ).all()
    busy = []
    named = set()
    for row in rows:
        if not turn_may_run(row):
            continue
        worktree = _worktree(engine, row.id)
        path = (worktree.worktree_path if worktree else None) or row.repo_path
        if path and Path(path).is_dir() and checkout_root(Path(path)) == root:
            busy.append(row.title or "")
            named.add(row.id)
    for chat in working:
        path = chat["worktreePath"] or chat["folder"]
        if chat["id"] not in named and path and Path(path).is_dir() and checkout_root(Path(path)) == root:
            busy.append(chat["title"] or "")
    return busy


def create_chat_changes_router(*, job_store: Any) -> APIRouter:
    """Build the owner-only router of a chat's changes.

    Args:
        job_store: Job-store instance whose engine holds the chats.

    Returns:
        A router with the changes route and the branch routes of a local chat.
    """
    router = APIRouter()

    def _local_changes(row: AgentConversationModel, against: str, turn: int | None, ignore_space: bool) -> ChatChanges:
        """Compare the folder of a local chat.

        Args:
            row: The chat.
            against: A branch, or empty for the last commit.
            turn: One turn, or ``None`` for the files as they are now.
            ignore_space: Leave out changes that only touch white space.

        Returns:
            The changes. They are empty when the chat has no Git folder.

        Raises:
            DomainError: 409 when git could not compare, 400 for a folder that the user did not pick.
        """
        found = _work_folder(job_store.engine, row)
        if found is None:
            return ChatChanges()
        try:
            changes = read_local_changes(found[0], row.id, against, turn, ignore_space)
        except BranchError as error:
            raise DomainError("agent.changes.branch", status=409, branch=against) from error
        except (CheckpointError, ChangeRefusedError, OSError) as error:
            logger.warning("Could not compare the folder of chat %s: %s", row.id, error)
            raise DomainError("agent.changes.failed", status=409) from error
        if changes is None:
            return ChatChanges()
        # The agent works in the folder itself, so its paths need no prefix.
        return ChatChanges.model_validate({**changes, "repository": found[0].name, "folder": ""})

    def _local_chat(conversation_id: str, username: str) -> tuple[Path, str | None]:
        """Find the folder of the caller's local chat.

        Args:
            conversation_id: The chat.
            username: The caller.

        Returns:
            The folder, and the base branch of its worktree.

        Raises:
            DomainError: 404 outside local mode, and when the caller owns no such chat or it has no folder.
        """
        if not settings.local_mode:
            raise DomainError("local.not_available", status=404)
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None or not _owns(row, username):
                raise DomainError("agent.conversation.not_found", status=404)
            session.expunge(row)
        found = _work_folder(job_store.engine, row)
        if found is None:
            raise DomainError("agent.conversation.not_found", status=404)
        return found

    @router.get(
        "/agent/conversations/{conversation_id}/branches",
        response_model=ChatBranches,
        summary="List the branches of a local chat's folder",
    )
    def get_branches(conversation_id: str, user: AuthenticatedUserDep, working: WorkingEngineChatsDep) -> ChatBranches:
        """List the branches of the folder where a local chat works.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat.
            working: The engine chats that work now.

        Returns:
            The branches; ``git`` is false for a folder in no repository.

        Raises:
            DomainError: 404 outside local mode or for another user's chat, 409 when git did not run.
        """
        folder, base = _local_chat(conversation_id, user.username)
        try:
            found = worktrees.options(folder)
            if not found["git"]:
                return ChatBranches()
            busy = _busy_chats(job_store.engine, folder, working)
        except (worktrees.WorktreeError, CheckpointError) as error:
            raise DomainError("agent.changes.failed", status=409) from error
        return ChatBranches(
            git=True,
            current=found["current_branch"],
            base=base or found["default_base"],
            branches=[ChatBranch.model_validate(branch) for branch in found["branches"]],
            busy_chats=busy,
        )

    @router.post(
        "/agent/conversations/{conversation_id}/branch",
        response_model=ChatBranches,
        summary="Switch a local chat's folder to another branch",
    )
    def post_branch(
        conversation_id: str, body: SwitchBranchRequest, user: AuthenticatedUserDep, working: WorkingEngineChatsDep
    ) -> ChatBranches:
        """Switch to a local branch, or make one, while no agent works in the checkout.

        Args:
            conversation_id: The chat.
            body: The branch.
            user: Authenticated caller; must own the chat.
            working: The engine chats that work now.

        Returns:
            The branches after the switch.

        Raises:
            DomainError: 404 as :meth:`get_branches`, 409 while a chat works in this checkout or when git refuses.
        """
        folder, _ = _local_chat(conversation_id, user.username)
        try:
            with worktrees.lock(folder):
                if busy := _busy_chats(job_store.engine, folder, working):
                    raise DomainError("agent.branch.busy", status=409, chat=busy[0])
                switch_branch(folder, body.branch, body.create)
        except (BranchError, CheckpointError) as error:
            raise DomainError("agent.branch.failed", status=409, reason=str(error)) from error
        return get_branches(conversation_id, user, working)

    @router.get(
        "/agent/conversations/{conversation_id}/changes",
        response_model=ChatChanges,
        summary="Compare the chat's repository copy with the point where it left its branch",
    )
    def get_changes(
        conversation_id: str,
        user: AuthenticatedUserDep,
        request: Request,
        response: Response,
        against: Annotated[str, Query(max_length=255, description="Another branch to compare with.")] = "",
        repository: Annotated[str, Query(max_length=140, description="An added repository of the chat.")] = "",
        turn: Annotated[int | None, Query(ge=1, description="One turn of a local chat.")] = None,
        ignore_space: Annotated[bool, Query(description="Leave out changes of white space only.")] = False,
    ) -> ChatChanges | Response:
        """Return the changed files and lines of the last saved state.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat, because the files come through the owner's GitHub connection.
            request: Holds the ``If-None-Match`` of the browser's last answer.
            response: Gets the cache headers.
            against: Another branch, or empty for the chat's own one.
            repository: ``owner/name`` of an added repository, or empty for the selected one.
            turn: One turn of a local chat, in place of all changes.
            ignore_space: Leave out changes that only touch white space.

        Returns:
            The changes. They are empty for a chat with no saved repository copy and no Git folder. A 304 when the browser holds them.

        Raises:
            DomainError: 404 when the caller owns no such chat or it has no such repository, 409 when GitHub or git could not compare.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None or not _owns(row, user.username):
                raise DomainError("agent.conversation.not_found", status=404)
            workspace, owner = row_workspace(row), row.username
            extras = row_extra_repositories(row)
            session.expunge(row)
        if workspace is not None and workspace.repo_provider == LOCAL_PROVIDER and settings.local_mode:
            return _local_changes(row, against.strip(), turn, ignore_space)
        if workspace is None or workspace.repo_provider != PROVIDER or not workspace.repository:
            return ChatChanges()
        name, branch, folder = workspace.repository, workspace.repo_branch, REPO_FOLDER
        if repository and repository.lower() != name.lower():
            extra = next((extra for extra in extras if extra.repository.lower() == repository.lower()), None)
            if extra is None:
                raise DomainError("agent.conversation.not_found", status=404)
            name, branch = extra.repository, extra.repo_branch
            folder = f"{extra_folder(name)}/{REPO_FOLDER}"
        spaces = ("ignore_space",) if ignore_space else ()
        # The other branch can move at any time, so an answer against it has no tag.
        held = request.headers.get("if-none-match") if not against.strip() else None
        if held and (saved := load_saved(job_store.engine, owner, conversation_id, name, branch or "")):
            headers = _cache_headers(owner, saved, name, branch, folder, *spaces)
            same = headers["ETag"] in [tag.strip().removeprefix("W/") for tag in held.split(",")]
            # The owner can lose the repository after the last answer. Then the full read gives the error.
            if same and may_still_read(job_store.engine, owner, saved):
                return Response(status_code=304, headers=headers)
        try:
            changes = read_changes(
                job_store.engine,
                owner,
                conversation_id,
                name,
                branch or "",
                against.strip(),
                ignore_space,
            )
        except RepoPublishError as error:
            raise DomainError("agent.changes.branch", status=409, branch=against.strip()) from error
        except (RepoFetchError, RepoCheckoutError) as error:
            raise DomainError("agent.changes.github", status=409, repository=name) from error
        except ChangeRefusedError as error:
            raise DomainError("agent.changes.failed", status=409) from error
        compared = changes.pop("saved")
        if compared is not None and not against.strip():
            response.headers.update(_cache_headers(owner, compared, name, branch, folder, *spaces))
        return ChatChanges.model_validate({**changes, "repository": name, "branch": branch, "folder": folder})

    return router
