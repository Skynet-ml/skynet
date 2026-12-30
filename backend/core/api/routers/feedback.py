"""Feedback from a signed-in user to the Skynet team. [INTERNAL]

The Mac app sends the user's words here, together with the items that the user
chose to attach. The text goes to the operator inbox (``ALERT_EMAIL``) by
email. Nothing is stored, so a failed email is a failed request: the caller
keeps the text and the user can try again.
"""

from __future__ import annotations

import logging
import secrets
import smtplib
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints

from ...config import settings
from ...i18n_keys import I18nKey
from ..auth import AuthenticatedUser, get_authenticated_user
from ..email_sender import email_configured, send_email
from ..errors import DomainError
from ..rate_limit import RateLimiter, shared_redis_client

logger = logging.getLogger(__name__)

_MESSAGE_MAX_LENGTH = 8_000
_ATTACHMENT_MAX_LENGTH = 60_000
_MAX_ATTACHMENTS = 4
_LIMIT_PER_HOUR = 10
_HOUR_SECONDS = 3600


# One item that the user read and chose to send, for example the end of the app log.
class FeedbackAttachment(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    content: str = Field(max_length=_ATTACHMENT_MAX_LENGTH)


# The user's words and the chosen items.
class FeedbackRequest(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=_MESSAGE_MAX_LENGTH)]
    attachments: list[FeedbackAttachment] = Field(default_factory=list, max_length=_MAX_ATTACHMENTS)


# The code that the user can quote later. The email carries the same code.
class FeedbackReceipt(BaseModel):
    reference: str


def _email_body(reference: str, username: str, feedback: FeedbackRequest) -> str:
    """Build the plain text of the feedback email.

    Args:
        reference: The code of this feedback.
        username: The signed-in account that sent it.
        feedback: The user's words and the chosen items.

    Returns:
        The message, then each item below its own title.
    """
    parts = [f"Reference: {reference}\nFrom: {username}", feedback.message]
    parts.extend(f"--- {item.label} ---\n{item.content}" for item in feedback.attachments)
    return "\n\n".join(parts)


def create_feedback_router() -> APIRouter:
    """Build the router that takes feedback.

    Returns:
        The router with ``POST /feedback``.
    """
    router = APIRouter()

    @router.post("/feedback", status_code=201, summary="Send feedback to the Skynet team")
    def send_feedback(
        payload: FeedbackRequest,
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> FeedbackReceipt:
        """Email the feedback to the team and return its reference.

        Args:
            payload: The user's words and the chosen items.
            user: The signed-in account.

        Returns:
            The reference of the email that went out.

        Raises:
            DomainError: 429 over the hourly limit, 503 when no team inbox is
                configured, 502 when the email could not be sent.
        """
        RateLimiter(shared_redis_client()).enforce(
            f"feedback:{user.username}", limit=_LIMIT_PER_HOUR, window_seconds=_HOUR_SECONDS
        )
        inbox = settings.alert_email.strip()
        if not inbox or not email_configured():
            raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=503)
        reference = secrets.token_hex(4).upper()
        try:
            send_email(inbox, f"Skynet feedback {reference}", _email_body(reference, user.username, payload))
        except (OSError, smtplib.SMTPException) as exc:
            # Only the type: an SMTP error can repeat parts of the message.
            logger.warning("feedback email %s failed: %s", reference, type(exc).__name__)
            # `accounts.email_send_failed` names a verification email, so it does not fit here.
            raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=502) from exc
        return FeedbackReceipt(reference=reference)

    return router
