"""Reports of people about bad AI answers in their chats. [INTERNAL]

A person reports one stored answer with a reason and an optional note
(SKY-1740). The row keeps both. The notice to support holds only ids and the
reason: the note is the person's own text and can quote the chat.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...storage.artifacts import make_storable
from ...storage.models import AgentMessageModel, ContentReportModel
from ..alerts import send_alert
from ..auth import AuthenticatedUser, get_authenticated_user
from ..chat_access import resolve_effective_role
from ..errors import DomainError
from ..rate_limit import RateLimiter, shared_redis_client

REPORTS_PER_HOUR = 20

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


class ContentReportRequest(BaseModel):
    message_id: int = Field(ge=1, le=2**31 - 1, description="Id of the stored AI answer.")
    reason: Literal["harmful", "offensive", "inaccurate", "other"] = Field(description="What is wrong with the answer.")
    note: str | None = Field(default=None, max_length=1000, description="The person's own words, if any.")


def create_content_reports_router(*, job_store: Any) -> APIRouter:
    """Build the route that takes a person's report about an AI answer.

    Args:
        job_store: Job-store instance whose ORM engine holds the chats and the reports.

    Returns:
        The router.
    """
    router = APIRouter()

    # Not below /agent: every route there is open to a Mac link token.
    @router.post("/content-reports", status_code=204, summary="Report a bad AI answer")
    def report_content(body: ContentReportRequest, user: AuthenticatedUserDep) -> None:
        """Store the caller's report and tell support about it.

        A second report of the same person about the same answer changes
        nothing and sends no notice, so a retry is safe.

        Args:
            body: The answer, the reason and the note.
            user: Authenticated caller.

        Raises:
            DomainError: 404 ``content_reports.message_not_found`` when the caller cannot read the message or
                it is no AI answer; 429 ``rate_limit.exceeded`` past :data:`REPORTS_PER_HOUR`.
        """
        RateLimiter(shared_redis_client()).enforce(
            f"content-report:{user.username}", limit=REPORTS_PER_HOUR, window_seconds=3600
        )
        note = make_storable((body.note or "").strip()) or None
        with Session(job_store.engine) as session:
            message = session.get(AgentMessageModel, body.message_id)
            if (
                message is None
                or message.role != "assistant"
                or resolve_effective_role(session, message.conversation_id, user) is None
            ):
                raise DomainError("content_reports.message_not_found", status=404)
            conversation_id = message.conversation_id
            report = ContentReportModel(
                username=user.username,
                conversation_id=conversation_id,
                message_id=body.message_id,
                reason=body.reason,
                note=note,
            )
            session.add(report)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                known = session.query(ContentReportModel.id).filter_by(
                    username=user.username, message_id=body.message_id
                )
                if known.first() is None:
                    # The chat was deleted meanwhile.
                    raise DomainError("content_reports.message_not_found", status=404) from error
                return
            report_id = report.id
        send_alert(
            f"A person reported an AI answer: {body.reason}",
            body=f"report={report_id}\nconversation={conversation_id}\nmessage={body.message_id}",
            level="INFO",
        )

    return router
