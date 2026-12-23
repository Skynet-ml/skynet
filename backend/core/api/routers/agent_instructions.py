"""The caller's own instructions for the agent, sent with every chat turn. [INTERNAL]"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from ...storage.models import UserModel
from ..auth import AuthenticatedUser, get_authenticated_user

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The text joins the prompt of every turn, so its length is a cost on each one.
AGENT_INSTRUCTIONS_MAX = 4000


# One body for the read and the write.
class AgentInstructions(BaseModel):
    instructions: str = Field(
        max_length=AGENT_INSTRUCTIONS_MAX,
        description="What the agent should know or do in every chat; an empty text means none.",
    )

    @field_validator("instructions", mode="before")
    @classmethod
    def _trim(cls, value: Any) -> Any:
        """Drop the outer whitespace before the length check.

        Args:
            value: The raw field from the request.

        Returns:
            The trimmed text, or the value unchanged when it is not text.
        """
        return value.strip() if isinstance(value, str) else value


def load_agent_instructions(engine: Any, username: str) -> str:
    """Read the instructions a user wrote for the agent.

    Args:
        engine: SQLAlchemy engine of the account store.
        username: Account to read.

    Returns:
        The stored text, or ``""`` when the account has none.
    """
    with Session(engine) as session:
        row = session.get(UserModel, username)
        return (row.agent_instructions if row is not None else None) or ""


def create_agent_instructions_router(*, job_store) -> APIRouter:
    """Build the caller-scoped agent-instructions router.

    Args:
        job_store: Job-store instance whose ORM engine persists accounts.

    Returns:
        A router exposing get and put operations for the authenticated caller.
    """
    router = APIRouter()

    @router.get(
        "/account/agent-instructions",
        response_model=AgentInstructions,
        summary="Read the caller's instructions for the agent",
    )
    def get_agent_instructions(user: AuthenticatedUserDep) -> AgentInstructions:
        """Return the caller's instructions.

        Args:
            user: Authenticated caller.

        Returns:
            The stored instructions, empty for an account that has none.
        """
        return AgentInstructions(instructions=load_agent_instructions(job_store.engine, user.username))

    @router.put(
        "/account/agent-instructions",
        response_model=AgentInstructions,
        summary="Replace the caller's instructions for the agent",
    )
    def put_agent_instructions(body: AgentInstructions, user: AuthenticatedUserDep) -> AgentInstructions:
        """Store the caller's instructions; an empty text clears them.

        Args:
            body: The new instructions.
            user: Authenticated caller.

        Returns:
            The instructions after the update.
        """
        with Session(job_store.engine) as session:
            row = session.get(UserModel, user.username)
            if row is None:
                # Identities that never went through sign-in (API tokens, dev
                # auth) have no row yet; an empty hash never verifies.
                row = UserModel(email=user.username, name=user.username, password_hash="", email_verified=True)
                session.add(row)
            row.agent_instructions = body.instructions or None
            session.commit()
        return body

    return router
