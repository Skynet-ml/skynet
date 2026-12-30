"""Tell the desktop app whether an agent works now. [INTERNAL]

The Mac stays awake while one does. The route exists only in local mode:
hosted deployments answer 404 and leave it out of the OpenAPI schema.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ...local.chat_providers import kept_clis
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from .agent_history import ACTIVITY_STALE_SECONDS, ACTIVITY_WORKING
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def _background_work() -> bool:
    """Tell whether a CLI still has background work between two turns.

    Returns:
        Whether one of the kept CLIs has.
    """
    return any(kept_clis.works(provider) for provider in {entry.provider_id for entry in list(kept_clis.kept.values())})


def create_local_activity_router(*, job_store) -> APIRouter:
    """Build the local activity router.

    Args:
        job_store: Job store with the database engine.

    Returns:
        A FastAPI ``APIRouter`` with the one route.
    """
    router = APIRouter(dependencies=[Depends(require_local_mode)], include_in_schema=False)

    @router.get("/local/agent-activity")
    def agent_activity(user: AuthenticatedUserDep) -> dict[str, bool]:
        """Tell whether an agent works now.

        A turn that waits for the user's approval or answer is not work: nothing happens until the
        user comes back.

        Args:
            user: The local user.

        Returns:
            ``{"working": bool}``.
        """
        if _background_work():
            return {"working": True}
        with Session(job_store.engine) as session:
            row = (
                session.query(AgentConversationModel.id)
                .filter(
                    AgentConversationModel.username == user.username,
                    AgentConversationModel.activity == ACTIVITY_WORKING,
                    AgentConversationModel.activity_at > datetime.now(UTC) - timedelta(seconds=ACTIVITY_STALE_SECONDS),
                )
                .first()
            )
        return {"working": row is not None}

    return router
