"""The user's own controls of loops and scheduled chats. [INTERNAL]

The agent creates schedules with its chat tools. These routes list them and let
the user change the repeat times, a limit or an end, pause, resume, stop and delete. Only here can
a limit rise: the agent's tools can only lower one. No route carries the
``agent`` tag, so the MCP mount never offers them to an agent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.orm import Session

from ...service_gateway.agents.schedule_tools import schedule_view
from ...storage.models import ChatScheduleModel
from ...worker.chat_schedules import (
    ENDED,
    KIND_SELF_PACED,
    ScheduleRefusedError,
    change_timing,
    list_schedules,
    owned_schedule,
    pause_schedule,
    resume_schedule,
    set_limits,
    stop_schedule,
)
from ...worker.continuous_schedule import ScheduleRule, drop_past_slots
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_STATUS = {"not_found": 404, "too_many": 409, "finished": 409, "shared": 409, "invalid": 422}


# A field left out stays as it is; ``null`` removes the limit.
class ScheduleLimitsRequest(BaseModel):
    max_runs: int | None = Field(default=None, ge=1, le=10_000)
    ends_at: AwareDatetime | None = None
    daily_limit_cents: int | None = Field(default=None, ge=1, le=1_000_000)


def _require_session(request: Request, user: AuthenticatedUserDep) -> AuthenticatedUser:
    """Refuse a personal access token: a schedule would outlive it and run with the account's full rights.

    Args:
        request: The request, after authentication.
        user: The caller.

    Returns:
        The caller, signed in on the web or in the Mac app.

    Raises:
        DomainError: 403 for an API token.
    """
    if getattr(request.state, "auth_channel", None) == "api_token":
        raise DomainError("agent.schedule.session_required", status=403)
    return user


SessionUserDep = Annotated[AuthenticatedUser, Depends(_require_session)]


def _set_rule(row: ChatScheduleModel, rule: ScheduleRule, now: datetime) -> None:
    """Give a repeating schedule new times.

    A single run and a loop that paces itself have no rule to replace.

    Args:
        row: The schedule.
        rule: The new rule.
        now: The current time.

    Raises:
        ScheduleRefusedError: When the schedule ended, has no repeat rule, or would never run again.
    """
    if row.status == ENDED:
        raise ScheduleRefusedError("finished", "The schedule ended.")
    if row.kind == KIND_SELF_PACED:
        raise ScheduleRefusedError("invalid", "This loop sets its own times.")
    change_timing(row, now, rule=drop_past_slots(rule, now))


def create_chat_schedules_router(*, job_store: Any) -> APIRouter:
    """Build the routes.

    Args:
        job_store: The job store with the database engine.

    Returns:
        The router.
    """
    router = APIRouter()

    def _change(
        user: AuthenticatedUser, schedule_id: str, act: Callable[[Session, ChatScheduleModel, datetime], None]
    ) -> dict[str, Any]:
        """Change one owned schedule in its own transaction.

        Args:
            user: The caller.
            schedule_id: The schedule.
            act: The change.

        Returns:
            The schedule after the change.

        Raises:
            DomainError: When it is not the caller's, or a rule refuses the change.
        """
        now = datetime.now(UTC)
        try:
            with Session(job_store.engine) as session:
                row = owned_schedule(session, user.username, schedule_id)
                act(session, row, now)
                view = schedule_view(row, now)
                session.commit()
                return view
        except ScheduleRefusedError as error:
            raise DomainError(f"agent.schedule.{error.code}", status=_STATUS[error.code]) from error

    @router.get("/chat-schedules", summary="List the caller's loops and scheduled chats")
    def list_all(
        user: AuthenticatedUserDep, conversation_id: Annotated[str | None, Query(max_length=64)] = None
    ) -> list[dict[str, Any]]:
        """List the caller's schedules, of one chat or of all.

        Args:
            user: The caller.
            conversation_id: Keep only this chat's schedules.

        Returns:
            The schedules.
        """
        now = datetime.now(UTC)
        with Session(job_store.engine) as session:
            return [schedule_view(row, now) for row in list_schedules(session, user.username, conversation_id)]

    @router.patch("/chat-schedules/{schedule_id}", summary="Change a schedule's end and limits")
    def change_limits(schedule_id: str, req: ScheduleLimitsRequest, user: SessionUserDep) -> dict[str, Any]:
        """Set, raise or remove the end and the limits.

        Args:
            schedule_id: The schedule.
            req: The new values.
            user: The caller.

        Returns:
            The schedule.
        """
        changes = {key: getattr(req, key) for key in req.model_fields_set}
        return _change(user, schedule_id, lambda _session, row, now: set_limits(row, changes, now))

    @router.put("/chat-schedules/{schedule_id}/schedule", summary="Change when a schedule runs")
    def change_schedule(schedule_id: str, req: ScheduleRule, user: SessionUserDep) -> dict[str, Any]:
        """Replace the repeat rule; the next run is the first time after now.

        Args:
            schedule_id: The schedule.
            req: The new rule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, lambda _session, row, now: _set_rule(row, req, now))

    @router.post("/chat-schedules/{schedule_id}/pause", summary="Pause a schedule")
    def pause(schedule_id: str, user: SessionUserDep) -> dict[str, Any]:
        """Start no run until the user resumes the schedule.

        Args:
            schedule_id: The schedule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, lambda _session, row, now: pause_schedule(row, now))

    @router.post("/chat-schedules/{schedule_id}/resume", summary="Resume a schedule")
    def resume(schedule_id: str, user: SessionUserDep) -> dict[str, Any]:
        """Run the schedule again from its next time.

        Args:
            schedule_id: The schedule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, resume_schedule)

    @router.post("/chat-schedules/{schedule_id}/stop", summary="Stop the running turn and end the schedule")
    def stop(schedule_id: str, user: SessionUserDep) -> dict[str, Any]:
        """End the schedule and stop its running turn.

        Args:
            schedule_id: The schedule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, lambda _session, row, now: stop_schedule(row, now))

    @router.delete("/chat-schedules/{schedule_id}", status_code=204, summary="Delete a schedule")
    def delete(schedule_id: str, user: SessionUserDep) -> None:
        """Delete the schedule; a running turn loses its lease and stops.

        Args:
            schedule_id: The schedule.
            user: The caller.
        """
        _change(user, schedule_id, lambda session, row, _now: session.delete(row))

    return router
