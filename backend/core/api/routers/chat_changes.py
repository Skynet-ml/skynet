"""What a web chat changed in its repository copy, for the owner's changes view (SKY-1409). [INTERNAL]"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...connectors.github import PROVIDER
from ...connectors.github_publish import RepoPublishError
from ...connectors.github_repo import RepoFetchError
from ...service_gateway.agents.chat_repo_changes import MAX_FILE_LINES, MAX_SHOWN_FILES, read_changes
from ...service_gateway.agents.chat_repo_publish import ChangeRefusedError
from ...service_gateway.agents.chat_workspace import REPO_FOLDER
from ...service_gateway.agents.chat_workspace_group import extra_folder
from ...service_gateway.agents.repo_browser import RepoCheckoutError
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import _owns, row_extra_repositories, row_workspace

logger = logging.getLogger(__name__)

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
    note: Literal["too_large", "binary", "link", "mode"] | None
    cut: bool
    hunks: list[ChangedHunk]


# ``folder`` holds the repository in the sandbox. ``file_count`` counts all changed files, and ``files`` holds the first ones. ``uncounted`` files are in no total.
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
    files: list[ChangedFile] = []


def create_chat_changes_router(*, job_store: Any) -> APIRouter:
    """Build the owner-only router of a chat's changes.

    Args:
        job_store: Job-store instance whose engine holds the chats.

    Returns:
        A router with one route.
    """
    router = APIRouter()

    @router.get(
        "/agent/conversations/{conversation_id}/changes",
        response_model=ChatChanges,
        summary="Compare the chat's repository copy with the point where it left its branch",
    )
    def get_changes(
        conversation_id: str,
        user: AuthenticatedUserDep,
        against: Annotated[str, Query(max_length=255, description="Another branch to compare with.")] = "",
        repository: Annotated[str, Query(max_length=140, description="An added repository of the chat.")] = "",
    ) -> ChatChanges:
        """Return the changed files and lines of the last saved state.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat, because the files come through the owner's GitHub connection.
            against: Another branch, or empty for the chat's own one.
            repository: ``owner/name`` of an added repository, or empty for the selected one.

        Returns:
            The changes. They are empty for a chat with no saved repository copy.

        Raises:
            DomainError: 404 when the caller owns no such chat or it has no such repository, 409 when GitHub or git could not compare.
        """
        with Session(job_store.engine) as session:
            row = session.get(AgentConversationModel, conversation_id)
            if row is None or not _owns(row, user.username):
                raise DomainError("agent.conversation.not_found", status=404)
            workspace, owner = row_workspace(row), row.username
            extras = row_extra_repositories(row)
        if workspace is None or workspace.repo_provider != PROVIDER or not workspace.repository:
            return ChatChanges()
        name, branch, folder = workspace.repository, workspace.repo_branch, REPO_FOLDER
        if repository and repository.lower() != name.lower():
            extra = next((extra for extra in extras if extra.repository.lower() == repository.lower()), None)
            if extra is None:
                raise DomainError("agent.conversation.not_found", status=404)
            name, branch = extra.repository, extra.repo_branch
            folder = f"{extra_folder(name)}/{REPO_FOLDER}"
        try:
            changes = read_changes(
                job_store.engine,
                owner,
                conversation_id,
                name,
                branch or "",
                against.strip(),
            )
        except RepoPublishError as error:
            raise DomainError("agent.changes.branch", status=409, branch=against.strip()) from error
        except (RepoFetchError, RepoCheckoutError) as error:
            raise DomainError("agent.changes.github", status=409, repository=name) from error
        except ChangeRefusedError as error:
            raise DomainError("agent.changes.failed", status=409) from error
        return ChatChanges.model_validate({**changes, "repository": name, "branch": branch, "folder": folder})

    return router
