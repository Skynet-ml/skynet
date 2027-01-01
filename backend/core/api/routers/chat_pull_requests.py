"""The pull requests that a web chat opened, and their follow-up switch (SKY-1409). [INTERNAL]"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...config import settings
from ...local.cli_catalog import RetiredEffort
from ...service_gateway.agents.chat_pull_requests import others_could_write, turn_on
from ...storage.models import AgentConversationModel, ChatPullRequestModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import ReasoningEffort
from .agent_history import _owns

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# ``stopped`` tells why Skynet turned follow-up off, and is None when the user did.
# While follow-up is on, it is None or ``comments``: comments start no turn in this chat.
class ChatPullRequest(BaseModel):
    id: str
    repository: str
    number: int
    url: str
    branch: str
    follow_up: bool
    stopped: str | None


class ChatPullRequests(BaseModel):
    items: list[ChatPullRequest]


# The model, the effort and the language of the turns are the ones that the user sees when they turn follow-up on,
# and so is a local chat's permission mode. A web turn has no mode to pick, so there it has no effect.
class FollowUpRequest(BaseModel):
    follow_up: bool
    model: str | None = Field(default=None, max_length=255)
    reasoning_effort: ReasoningEffort | RetiredEffort | Literal["persistent"] | None = None
    locale: str | None = Field(default=None, max_length=16)
    trust_mode: Literal["supervised", "auto_accept_edits", "auto", "full_access"] | None = None


def _view(row: ChatPullRequestModel) -> ChatPullRequest:
    """Build the answer for one pull request.

    Args:
        row: The stored pull request.

    Returns:
        What the app shows.
    """
    return ChatPullRequest(
        id=row.id,
        repository=row.repository,
        number=row.number,
        url=row.url,
        branch=row.branch,
        follow_up=row.follow_up,
        stopped=row.stopped,
    )


def create_chat_pull_requests_router(*, job_store: Any) -> APIRouter:
    """Build the owner-only router of the pull requests that a chat opened.

    Args:
        job_store: Job-store instance whose engine holds the chats.

    Returns:
        A router with two routes.
    """
    router = APIRouter()

    @router.get(
        "/agent/conversations/{conversation_id}/pull-requests",
        response_model=ChatPullRequests,
        summary="List the pull requests that the chat opened",
    )
    def list_pull_requests(conversation_id: str, user: AuthenticatedUserDep) -> ChatPullRequests:
        """Return the chat's pull requests, the newest first.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the chat.

        Returns:
            The pull requests.

        Raises:
            DomainError: 404 when the caller owns no such chat.
        """
        with Session(job_store.engine) as session:
            chat = session.get(AgentConversationModel, conversation_id)
            if chat is None or not _owns(chat, user.username):
                raise DomainError("agent.conversation.not_found", status=404)
            rows = session.scalars(
                select(ChatPullRequestModel)
                .where(ChatPullRequestModel.conversation_id == conversation_id)
                .order_by(ChatPullRequestModel.created_at.desc(), ChatPullRequestModel.id)
            )
            return ChatPullRequests(items=[_view(row) for row in rows])

    # Outside /agent/conversations, so the desktop token exclusion can name it: this approves pushes without a card.
    @router.put(
        "/agent/pull-requests/{pull_request_id}/follow-up",
        response_model=ChatPullRequest,
        summary="Turn the follow-up of a pull request on or off",
    )
    def set_follow_up(
        pull_request_id: str, body: FollowUpRequest, request: Request, user: AuthenticatedUserDep
    ) -> ChatPullRequest:
        """Turn follow-up on, which approves later pushes to this pull request's branch, or off.

        Args:
            pull_request_id: The pull request, as the list names it.
            body: The switch, and the model, effort and language of the turns.
            request: The request; an API token may not approve pushes.
            user: Authenticated caller; must own the chat.

        Returns:
            The pull request.

        Raises:
            DomainError: 403 for an API token, 404 when the caller owns no such pull request, 409 when
                another person can write in the chat.
        """
        if getattr(request.state, "auth_channel", None) == "api_token":
            raise DomainError("accounts.session_required", status=403)
        with Session(job_store.engine) as session:
            row = session.get(ChatPullRequestModel, pull_request_id)
            # The chat's lock comes first, as in its delete, so two switches of one chat run one after the other.
            chat = session.get(AgentConversationModel, row.conversation_id, with_for_update=True) if row else None
            row = session.get(ChatPullRequestModel, pull_request_id, populate_existing=True, with_for_update=True)
            if row is None or chat is None or not _owns(chat, user.username):
                raise DomainError("agent.conversation.not_found", status=404)
            if not body.follow_up:
                row.follow_up, row.stopped = False, None
            elif others_could_write(session, chat.id):
                raise DomainError("agent.follow_up.shared", status=409)
            else:
                options = body.model_dump(exclude={"follow_up", "trust_mode"}, exclude_none=True)
                if settings.local_mode:
                    # With no mode in the request the watch keeps its own; a new one asks the user first.
                    options["trust_mode"] = body.trust_mode or row.options.get("trust_mode") or "supervised"
                turn_on(session, row, options)
            session.commit()
            return _view(row)

    return router
