"""Take the secrets that a user types for a CLI chat on this Mac. [INTERNAL]

``POST /local/chat-secrets/answer`` keeps the values of an open ``request_secret``
card until the card's approval arrives. It exists only in local mode and stays out
of the OpenAPI schema. Its answer never holds a value.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, SecretStr

from ...local.chat_secrets import ChatSecretError, get_chat_secrets
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_STATUS = {"not_found": 404, "already_answered": 409, "store_failed": 500}


# What the user typed in a card, by field; a card with one value uses the field ``value``.
class SecretAnswer(BaseModel):
    call_id: str = Field(max_length=200)
    values: dict[str, SecretStr] = Field(min_length=1, max_length=8)


def _refused(error: ChatSecretError) -> HTTPException:
    """Map a refused step to its HTTP answer.

    Args:
        error: The refusal.

    Returns:
        The answer; ``detail`` is the reason code.
    """
    return HTTPException(status_code=_STATUS.get(error.reason, 422), detail=error.reason)


def create_local_chat_secrets_router() -> APIRouter:
    """Build the router.

    Returns:
        The router, for local mode only.
    """
    router = APIRouter(
        prefix="/local/chat-secrets", dependencies=[Depends(require_local_mode)], include_in_schema=False
    )

    @router.post("/answer", status_code=204)
    def answer(body: SecretAnswer, user: AuthenticatedUserDep) -> Response:
        """Keep a card's values. Only the user whose chat asked can answer.

        Args:
            body: The card's call and the values.
            user: The signed-in user.

        Returns:
            An empty answer.

        Raises:
            HTTPException: When the card is not open, or the values do not fit it.
        """
        values = {name: value.get_secret_value() for name, value in body.values.items()}
        try:
            get_chat_secrets().answer(user.username, body.call_id, values)
        except ChatSecretError as error:
            raise _refused(error) from error
        return Response(status_code=204)

    return router
