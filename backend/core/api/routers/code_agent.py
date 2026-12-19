"""Resume and cancel endpoints for resumable agent turns. [INTERNAL]

All endpoints are hidden from the public Scalar reference (none are in
``_SCALAR_PUBLIC_PATHS``). Not part of the dev integration surface.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel
from starlette.responses import StreamingResponse

from ..agent_turns import AgentTurnRegistry
from ..auth import AuthenticatedUser, get_authenticated_user
from ._helpers import sse_from_events

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


class CancelAgentTurnResponse(BaseModel):
    """Envelope for ``POST /optimizations/agent-turns/{turn_id}/cancel``."""

    cancelled: bool


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _parse_last_event_id(value: str | None) -> int:
    """Read a resumable stream's ``Last-Event-ID`` header as a sequence number.

    Args:
        value: Raw header value, if the client sent one.

    Returns:
        The sequence number, or 0 when absent or not a non-negative integer.
    """
    if value is None or not value.strip().isdigit():
        return 0
    return int(value.strip())


def create_code_agent_router(*, job_store=None) -> APIRouter:
    """Mount the agent-turn resume and cancel endpoints.

    Args:
        job_store: Optional job-store whose engine backs the shared turn
            store, so any replica can resume or cancel a turn.

    Returns:
        A configured :class:`APIRouter` with the agent-turn endpoints attached.
    """
    router = APIRouter()
    turns = AgentTurnRegistry()
    engine = getattr(job_store, "engine", None) if job_store is not None else None
    if engine is not None:
        turns.bind_engine(engine)

    @router.get(
        "/optimizations/agent-turns/{turn_id}/stream",
        summary="Resume a wizard agent turn's event stream",
    )
    async def resume_agent_turn(
        turn_id: str,
        current_user: AuthenticatedUserDep,
        after: Annotated[int | None, Query(ge=0, description="Last event id already received.")] = None,
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    ) -> StreamingResponse:
        """Replay a turn's events after the client's last one, then tail it.

        The hosting edge cuts any request at 15 minutes, so each response
        ends after a window and the client reconnects here until it receives
        ``turn_end``. Works from any replica: events of a turn owned by
        another replica are read from the shared store.

        Args:
            turn_id: Turn returned by the ``turn_started`` event.
            current_user: The authenticated caller; must own the turn.
            after: Last event id the client holds; wins over the header.
            last_event_id: Standard SSE resume header, used when ``after`` is absent.

        Returns:
            A :class:`StreamingResponse` of Server-Sent Events.

        Raises:
            DomainError: 404 when the turn is unknown, expired or not the caller's.
        """
        await turns.authorize(turn_id, current_user.username)
        after_seq = after if after is not None else _parse_last_event_id(last_event_id)
        return StreamingResponse(
            sse_from_events(turns.stream(turn_id, after_seq=after_seq)),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    @router.post(
        "/optimizations/agent-turns/{turn_id}/cancel",
        response_model=CancelAgentTurnResponse,
        summary="Stop a running wizard agent turn",
    )
    async def cancel_agent_turn(turn_id: str, current_user: AuthenticatedUserDep) -> CancelAgentTurnResponse:
        """Stop a turn the caller started (the wizard's explicit Stop).

        Idempotent: stopping a finished, unknown or foreign turn is a no-op
        reported as ``cancelled: false``.

        Args:
            turn_id: Turn to stop.
            current_user: The authenticated caller; must own the turn.

        Returns:
            A :class:`CancelAgentTurnResponse`; ``cancelled`` is true when a
            running turn was stopped or flagged for its owning replica.
        """
        return CancelAgentTurnResponse(cancelled=await turns.cancel(turn_id, current_user.username))

    return router
