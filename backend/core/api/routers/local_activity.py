"""Tell the desktop app whether an agent works now, and stream the cards of Skynet's own tools. [INTERNAL]

The Mac stays awake while one does. The routes exist only in local mode:
hosted deployments answer 404 and leave it out of the OpenAPI schema.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import settings
from ...local.chat_providers import kept_clis
from ...local.t3.tools import get_chat_tools
from ...local.t3.turns import any_working, chat_summary
from ...storage.models import AgentConversationModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import ACTIVITY_STALE_SECONDS, ACTIVITY_WORKING
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def _background_work() -> bool:
    """Tell whether a CLI still has background work between two turns.

    Returns:
        Whether one of the kept CLIs has.
    """
    return any(kept_clis.works(provider) for provider in {entry.provider_id for entry in list(kept_clis.kept.values())})


def _stored_work(db, username: str) -> bool:
    """Tell whether a turn that Skynet itself runs works now.

    Args:
        db: The database engine.
        username: The local user.

    Returns:
        The answer.
    """
    if _background_work():
        return True
    with Session(db) as session:
        row = (
            session.query(AgentConversationModel.id)
            .filter(
                AgentConversationModel.username == username,
                AgentConversationModel.activity == ACTIVITY_WORKING,
                AgentConversationModel.activity_at > datetime.now(UTC) - timedelta(seconds=ACTIVITY_STALE_SECONDS),
            )
            .first()
        )
    return row is not None


@asynccontextmanager
async def _tool_servers(_app: FastAPI) -> AsyncGenerator[None]:
    """Listen for the tool calls of the engine's chats while the app runs.

    Args:
        _app: The application.

    Yields:
        Once, while the app runs.
    """
    if settings.local_mode and settings.local_state_dir:
        await get_chat_tools().resume()
    try:
        yield
    finally:
        if settings.local_mode and settings.local_state_dir:
            await get_chat_tools().stop()


# One tool call as the engine's card names it.
class ToolCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


async def _require_chat(chat_id: str, user: AuthenticatedUser) -> None:
    """Refuse a chat that is not the local user's.

    Args:
        chat_id: The chat.
        user: The user who asks.

    Raises:
        DomainError: 404 when the user has no such chat in the engine.
    """
    # The engine's chats belong to the account of this desktop app.
    if user.username != settings.local_user_email.strip().lower() or await chat_summary(chat_id) is None:
        raise DomainError("agent.conversation.not_found", status=404)


async def _event_text(chat_id: str, after: int | None) -> AsyncGenerator[str]:
    """Write the events of a chat's Skynet tools as an event stream.

    Args:
        chat_id: The chat.
        after: Give also the calls that ended after this time.

    Yields:
        One event.
    """
    tools = get_chat_tools()
    async with tools.events(chat_id, after=after) as events:
        # The first bytes tell the client that the stream is open. A client that comes back closes its other cards.
        yield f": open\n\nevent: open_cards\ndata: {json.dumps({'ids': tools.open_cards(chat_id)})}\n\n"
        async for event in events:
            data = {**event["data"], "at": event["at"]} if "at" in event else event["data"]
            yield f"event: {event['event']}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_local_activity_router(*, job_store) -> APIRouter:
    """Build the local activity router.

    Args:
        job_store: Job store with the database engine.

    Returns:
        A FastAPI ``APIRouter`` with the two routes.
    """
    router = APIRouter(dependencies=[Depends(require_local_mode)], include_in_schema=False, lifespan=_tool_servers)

    @router.get("/local/agent-activity")
    async def agent_activity(user: AuthenticatedUserDep) -> dict[str, bool]:
        """Tell whether an agent works now.

        A turn that waits for the user's approval or answer is not work: nothing happens until the
        user comes back.

        Args:
            user: The local user.

        Returns:
            ``{"working": bool}``.
        """
        working = await asyncio.to_thread(_stored_work, job_store.engine, user.username) or await any_working()
        return {"working": working}

    @router.get("/local/engine/chats/{chat_id}/tool-events")
    async def tool_events(
        chat_id: str, user: AuthenticatedUserDep, after: int | None = None
    ) -> StreamingResponse:
        """Stream the cards and results of Skynet's own tools in an engine chat, open cards first.

        The events have the form of the chat stream. The routes ``/optimizations/generalist-agent/confirm``
        and ``/input`` answer the cards.

        Args:
            chat_id: The chat.
            user: The local user.
            after: Give also the calls that ended after this time, in microseconds since 1970. A client that
                comes back sends the ``at`` of the last ``tool_end`` that it read.

        Returns:
            The event stream. It has no end of its own.

        Raises:
            DomainError: 404 when the user has no such chat in the engine.
        """
        await _require_chat(chat_id, user)
        return StreamingResponse(_event_text(chat_id, after), media_type="text/event-stream")

    @router.post("/local/engine/chats/{chat_id}/tool-gate")
    async def tool_gate(chat_id: str, call: ToolCall, user: AuthenticatedUserDep) -> dict[str, bool]:
        """Tell whether Skynet's own gate decides about a tool call that the engine asks the user about.

        Args:
            chat_id: The chat.
            call: The call.
            user: The local user.

        Returns:
            ``decides``: true when the user gets, or already answered, Skynet's own card for the call.

        Raises:
            DomainError: 404 when the user has no such chat in the engine.
        """
        await _require_chat(chat_id, user)
        return {"decides": await get_chat_tools().decides(chat_id, call.tool, call.arguments)}

    return router
