"""Actions of one row of the chat list: archive a chat, and write its title again.

An archived chat keeps its messages, files and pin. ``updated_at`` does not
move, so the client can tell a message that came after the archive time: such a
chat shows in the list again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...constants import WAKE_MARK
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .generalist_agent import _ai_title, _typed_words

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The title model reads at most ``chat_title.MESSAGE_CHARS`` of its text.
_TITLE_TEXT_CHARS = 1400
_TITLE_MESSAGE_CHARS = 400
_TITLE_MESSAGES = 12


# No class docstring: Pydantic puts one into the OpenAPI contract.
class ConversationArchiveResponse(BaseModel):
    archived_at: datetime | None = None


class ConversationTitleResponse(BaseModel):
    title: str


def _owned(session: Session, conversation_id: str, username: str) -> AgentConversationModel:
    """Read a chat that the caller owns.

    Args:
        session: Active SQLAlchemy session.
        conversation_id: The chat.
        username: The caller.

    Returns:
        The chat's row.

    Raises:
        DomainError: 404 when unknown, 403 when the caller does not own it.
    """
    row = session.get(AgentConversationModel, conversation_id)
    if row is None:
        raise DomainError("agent.conversation.not_found", status=404)
    if row.username != username:
        raise DomainError("agent.conversation.forbidden", status=403)
    return row


def _latest_talk(messages: list[tuple[str, str]]) -> str:
    """Join the newest messages that fit in the title model's text, oldest first.

    Args:
        messages: ``(role, content)`` pairs, newest first.

    Returns:
        The text, or ``""`` when no message holds words.
    """
    parts: list[str] = []
    room = _TITLE_TEXT_CHARS
    for role, content in messages:
        if role == "user" and content.startswith(WAKE_MARK):
            continue
        words = (_typed_words(content) if role == "user" else " ".join(content.split()))[:_TITLE_MESSAGE_CHARS]
        if not words:
            continue
        part = f"{role}: {words}"
        if len(part) > room:
            break
        room -= len(part) + 1
        parts.append(part)
    return " ".join(reversed(parts))


def create_chat_row_actions_router(*, job_store: Any) -> APIRouter:
    """Build the routes that archive a chat and write its title again.

    Args:
        job_store: Job store whose engine holds the chats.

    Returns:
        The router.
    """
    router = APIRouter()

    def _set_archived(conversation_id: str, username: str, moment: datetime | None) -> ConversationArchiveResponse:
        """Save a chat's archive time.

        Args:
            conversation_id: The chat.
            username: The caller, who must own it.
            moment: The archive time, or ``None`` to take the chat back.

        Returns:
            The saved archive time.
        """
        with Session(job_store.engine) as session:
            row = _owned(session, conversation_id, username)
            row.archived_at = cast(Any, moment)
            session.commit()
        return ConversationArchiveResponse(archived_at=moment)

    @router.put(
        "/agent/conversations/{conversation_id}/archive",
        response_model=ConversationArchiveResponse,
        summary="Archive a conversation",
    )
    def archive_conversation(conversation_id: str, user: AuthenticatedUserDep) -> ConversationArchiveResponse:
        """Archive an owned chat.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the row.

        Returns:
            The archive time.
        """
        return _set_archived(conversation_id, user.username, datetime.now(UTC))

    @router.delete(
        "/agent/conversations/{conversation_id}/archive",
        response_model=ConversationArchiveResponse,
        summary="Take a conversation out of the archive",
    )
    def unarchive_conversation(conversation_id: str, user: AuthenticatedUserDep) -> ConversationArchiveResponse:
        """Take an owned chat out of the archive.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the row.

        Returns:
            An empty archive time.
        """
        return _set_archived(conversation_id, user.username, None)

    @router.post(
        "/agent/conversations/{conversation_id}/title",
        response_model=ConversationTitleResponse,
        summary="Write a conversation's title again from its latest messages",
    )
    def regenerate_title(conversation_id: str, user: AuthenticatedUserDep) -> ConversationTitleResponse:
        """Write and save a new title for an owned chat, on the same small model as its first title.

        Args:
            conversation_id: The chat.
            user: Authenticated caller; must own the row, and pays for the call.

        Returns:
            The new title, or ``""`` when no model wrote one or the user renamed the chat meanwhile.
        """
        with Session(job_store.engine) as session:
            title = _owned(session, conversation_id, user.username).title
            rows = session.execute(
                select(AgentMessageModel.role, AgentMessageModel.content, AgentMessageModel.model)
                .where(
                    AgentMessageModel.conversation_id == conversation_id,
                    AgentMessageModel.role.in_(("user", "assistant")),
                )
                .order_by(AgentMessageModel.id.desc())
                .limit(_TITLE_MESSAGES)
            ).all()
        model = next((row.model for row in rows if row.model), None)
        text = _latest_talk([(row.role, row.content) for row in rows])
        return ConversationTitleResponse(
            title=_ai_title(job_store, user.username, model, conversation_id, text, title) if text else ""
        )

    return router
