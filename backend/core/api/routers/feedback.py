"""Feedback from a signed-in user to the Skynet team. [INTERNAL]

The Mac app sends the user's words here, together with the items that the user
chose to attach. The text goes to the operator inbox (``ALERT_EMAIL``) by
email. The text is not stored, so a failed email is a failed request: the caller
keeps the text and the user can try again.

A caller that cannot know if an earlier send worked gives an ``Idempotency-Key``.
Redis then remembers that id for each account, so a repeat to any replica gets
the first reference and sends no second email.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import smtplib
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field, StringConstraints
from redis import Redis
from redis.exceptions import RedisError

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
_SENDING = "sending"
_SENT = "sent"
# Longer than a slow SMTP send. A replica that stops during a send frees the id after this time.
_SENDING_SECONDS = 600
_SENT_SECONDS = 30 * 24 * _HOUR_SECONDS

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=512)]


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


def _first_send(redis: Redis, key: str) -> bool:
    """Claim the send of one feedback id.

    Args:
        redis: The store that all replicas share.
        key: The id of the feedback, scoped to its account.

    Returns:
        True when this request must send the email, False when it went out before.

    Raises:
        DomainError: 425 while another request sends it, 502 when the store
            does not answer, because a second email could go out.
    """
    try:
        if redis.set(key, _SENDING, nx=True, ex=_SENDING_SECONDS):
            return True
        if redis.get(key) == _SENT:
            return False
    except RedisError as exc:
        logger.warning("feedback id not checked: %s", type(exc).__name__)
        raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=502) from exc
    raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=425)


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
        idempotency_key: IdempotencyKey = None,
    ) -> FeedbackReceipt:
        """Email the feedback to the team and return its reference.

        Args:
            payload: The user's words and the chosen items.
            user: The signed-in account.
            idempotency_key: The caller's id of this feedback. A repeat sends no second email.

        Returns:
            The reference of the email that went out.

        Raises:
            DomainError: 429 over the hourly limit, 503 when no team inbox is
                configured, 502 when the email could not be sent, 425 while
                another request sends the same feedback.
        """
        redis = shared_redis_client()
        RateLimiter(redis).enforce(f"feedback:{user.username}", limit=_LIMIT_PER_HOUR, window_seconds=_HOUR_SECONDS)
        inbox = settings.alert_email.strip()
        if not inbox or not email_configured():
            raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=503)
        reference = secrets.token_hex(4).upper()
        claim = None
        if idempotency_key is not None:
            digest = hashlib.sha256(f"{user.username}\0{idempotency_key}".encode()).hexdigest()
            reference = digest[:8].upper()
            if redis is not None:
                claim = f"skynet:feedback:{digest}"
                if not _first_send(redis, claim):
                    return FeedbackReceipt(reference=reference)
        try:
            send_email(inbox, f"Skynet feedback {reference}", _email_body(reference, user.username, payload))
        except (OSError, smtplib.SMTPException) as exc:
            # Only the type: an SMTP error can repeat parts of the message.
            logger.warning("feedback email %s failed: %s", reference, type(exc).__name__)
            if redis is not None and claim:
                with contextlib.suppress(RedisError):
                    redis.delete(claim)
            # `accounts.email_send_failed` names a verification email, so it does not fit here.
            raise DomainError(I18nKey.ACCOUNTS_EMAIL_DELIVERY_UNAVAILABLE, status=502) from exc
        if redis is not None and claim:
            try:
                redis.set(claim, _SENT, ex=_SENT_SECONDS)
            except RedisError as exc:
                logger.warning("feedback email %s went out, its id is not kept: %s", reference, type(exc).__name__)
        return FeedbackReceipt(reference=reference)

    return router
