"""What a web chat changed in its repository copy, for the owner's changes view (SKY-1409). [INTERNAL]"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...config import settings
from ...connectors.github import PROVIDER
from ...connectors.github_publish import RepoPublishError
from ...connectors.github_repo import RepoFetchError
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
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import _owns, row_extra_repositories, row_workspace

logger = logging.getLogger(__name__)

# Change it with the answer's fields or the comparison: a server with no ``APP_GIT_SHA`` has no other code version.
_ANSWER_VERSION = 1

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
        request: Request,
        response: Response,
        against: Annotated[str, Query(max_length=255, description="Another branch to compare with.")] = "",
        repository: Annotated[str, Query(max_length=140, description="An added repository of the chat.")] = "",
    ) -> ChatChanges | Response:
        """Return the changed files and lines of the last saved state.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat, because the files come through the owner's GitHub connection.
            request: Holds the ``If-None-Match`` of the browser's last answer.
            response: Gets the cache headers.
            against: Another branch, or empty for the chat's own one.
            repository: ``owner/name`` of an added repository, or empty for the selected one.

        Returns:
            The changes. They are empty for a chat with no saved repository copy. A 304 when the browser holds them.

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
        # The other branch can move at any time, so an answer against it has no tag.
        held = request.headers.get("if-none-match") if not against.strip() else None
        if held and (saved := load_saved(job_store.engine, owner, conversation_id, name, branch or "")):
            headers = _cache_headers(owner, saved, name, branch, folder)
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
            )
        except RepoPublishError as error:
            raise DomainError("agent.changes.branch", status=409, branch=against.strip()) from error
        except (RepoFetchError, RepoCheckoutError) as error:
            raise DomainError("agent.changes.github", status=409, repository=name) from error
        except ChangeRefusedError as error:
            raise DomainError("agent.changes.failed", status=409) from error
        compared = changes.pop("saved")
        if compared is not None and not against.strip():
            response.headers.update(_cache_headers(owner, compared, name, branch, folder))
        return ChatChanges.model_validate({**changes, "repository": name, "branch": branch, "folder": folder})

    return router
