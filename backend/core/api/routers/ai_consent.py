"""The account's consent to send its content to outside AI providers. [INTERNAL]

The phone app shows one consent text before the first prompt (SKY-1740). The
account's row keeps the version of the text that the person accepted. A newer
``AI_CONSENT_TEXT_VERSION`` makes the old consent count no more, so the app
asks again. Taking the consent back deletes the row. Work that runs already
continues, because only the start of a request reads the consent.

:mod:`core.api.phone_auth` holds the version and the check. The web app and the
Mac app ask for no consent.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ...storage.models import AiConsentModel
from .. import phone_auth
from ..auth import AuthenticatedUser, get_authenticated_user, require_session_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
SessionUserDep = Annotated[AuthenticatedUser, Depends(require_session_user)]


# The caller's consent and the text version that the app must show.
class AiConsentStatus(BaseModel):
    text_version: int = Field(description="Version of the consent text that the app must show now.")
    accepted: bool = Field(description="Whether the caller accepted this version and did not take it back.")
    accepted_version: int | None = Field(default=None, description="Version that the caller accepted last, if any.")
    accepted_at: datetime | None = Field(default=None, description="When the caller accepted that version.")


class AiConsentRequest(BaseModel):
    text_version: int = Field(description="Version of the consent text that the person saw and accepted.")


def _status(engine: Any, username: str) -> AiConsentStatus:
    """Read an account's consent.

    Args:
        engine: The engine of the main database.
        username: The account.

    Returns:
        The consent; not accepted when the account has none, or one for another text version.
    """
    with Session(engine) as session:
        row = session.get(AiConsentModel, username)
        if row is None:
            return AiConsentStatus(text_version=phone_auth.AI_CONSENT_TEXT_VERSION, accepted=False)
        return AiConsentStatus(
            text_version=phone_auth.AI_CONSENT_TEXT_VERSION,
            accepted=row.text_version == phone_auth.AI_CONSENT_TEXT_VERSION,
            accepted_version=row.text_version,
            accepted_at=row.accepted_at,
        )


def create_ai_consent_router(*, job_store: Any) -> APIRouter:
    """Build the routes that read, give and take back the caller's consent.

    Args:
        job_store: Job-store instance whose ORM engine holds the consents.

    Returns:
        The router.
    """
    router = APIRouter()

    # Not below /account: every route there is open to a Mac link token, and only a person at the app may consent.
    @router.get("/ai-consent", response_model=AiConsentStatus, summary="Read the caller's consent to outside AI")
    def get_ai_consent(user: AuthenticatedUserDep) -> AiConsentStatus:
        """Return the caller's consent and the text version to show.

        Args:
            user: Authenticated caller.

        Returns:
            The consent.
        """
        return _status(job_store.engine, user.username)

    @router.put("/ai-consent", response_model=AiConsentStatus, summary="Accept the present consent text")
    def put_ai_consent(body: AiConsentRequest, user: SessionUserDep) -> AiConsentStatus:
        """Store the caller's consent to the present text.

        A repeat keeps the time of the first acceptance.

        Args:
            body: The text version that the person saw.
            user: Authenticated caller; an API token cannot consent for the person.

        Returns:
            The consent.

        Raises:
            DomainError: 409 ``ai_consent.text_outdated`` when the person saw another version than the present one.
        """
        if body.text_version != phone_auth.AI_CONSENT_TEXT_VERSION:
            raise DomainError("ai_consent.text_outdated", status=409)
        insert = postgresql_insert if job_store.engine.dialect.name == "postgresql" else sqlite_insert
        values = {"text_version": phone_auth.AI_CONSENT_TEXT_VERSION, "accepted_at": datetime.now(UTC)}
        with Session(job_store.engine) as session:
            session.execute(
                insert(AiConsentModel)
                .values(username=user.username, **values)
                .on_conflict_do_update(
                    index_elements=[AiConsentModel.username],
                    set_=values,
                    where=AiConsentModel.text_version != phone_auth.AI_CONSENT_TEXT_VERSION,
                )
            )
            session.commit()
        return _status(job_store.engine, user.username)

    @router.delete("/ai-consent", response_model=AiConsentStatus, summary="Take the caller's consent back")
    def delete_ai_consent(user: AuthenticatedUserDep) -> AiConsentStatus:
        """Delete the caller's consent; a repeat does nothing.

        Args:
            user: Authenticated caller.

        Returns:
            The consent, not accepted any more.
        """
        with Session(job_store.engine) as session:
            session.execute(delete(AiConsentModel).where(AiConsentModel.username == user.username))
            session.commit()
        return _status(job_store.engine, user.username)

    return router
