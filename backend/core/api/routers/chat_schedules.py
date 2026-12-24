"""The user's own controls of loops and scheduled chats. [INTERNAL]

The agent creates schedules with its chat tools. These routes list them and let
the user change the times, run one now, pause, resume, stop and delete. Only here can
a run start by hand, or a single run that is over get a new time. No route carries
the ``agent`` tag, so the MCP mount never offers them to an agent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ...service_gateway.agents.background_calls import as_utc
from ...service_gateway.agents.schedule_tools import schedule_view
from ...storage.models import ChatScheduleModel
from ...worker.chat_schedules import (
    ENDED,
    KIND_ONCE,
    KIND_SELF_PACED,
    ScheduleRefusedError,
    change_timing,
    list_schedules,
    owned_schedule,
    pause_schedule,
    recent_runs,
    resume_schedule,
    run_again,
    run_now,
    stop_schedule,
)
from ...worker.continuous_schedule import ScheduleRule, drop_past_slots, next_runs, runs_too_close
from ...worker.schedule_core import MIN_GAP, TRIGGER_MANUAL
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_STATUS = {
    "not_found": 404,
    "too_many": 409,
    "finished": 409,
    "shared": 409,
    "running": 409,
    "hour_limit": 429,
    "invalid": 422,
}
_SHOWN_RUNS = 5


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


def _item(session: Session, row: ChatScheduleModel, now: datetime) -> dict[str, Any]:
    """Describe a schedule with its last runs.

    Args:
        session: The open session.
        row: The schedule.
        now: The current time.

    Returns:
        A JSON-ready dict.
    """
    runs = [
        {
            "at": as_utc(run.created_at).isoformat(),
            "by_hand": run.trigger == TRIGGER_MANUAL,
            "outcome": run.outcome,
            "error": run.error,
            "conversation_id": run.conversation_id,
        }
        for run in recent_runs(session, row.id, _SHOWN_RUNS)
    ]
    return {**schedule_view(row, now), "runs": runs}


def _set_rule(session: Session, row: ChatScheduleModel, rule: ScheduleRule, now: datetime) -> None:
    """Give a schedule new times; a single run that is over runs again.

    Args:
        session: The open session.
        row: The schedule.
        rule: The new rule.
        now: The current time.

    Raises:
        ScheduleRefusedError: When the schedule ended, sets its own times, runs too often, or would never run again.
    """
    rule = drop_past_slots(rule, now)
    if row.kind == KIND_ONCE and rule.frequency == "once":
        run_at = next(iter(next_runs(rule, now)), None)
        if run_at is None:
            raise ScheduleRefusedError("invalid", "The run needs a time after now.")
        row.timezone = rule.timezone
        if row.status == ENDED:
            run_again(session, row, run_at, now)
        else:
            change_timing(session, row, now, run_at=run_at)
        return
    if row.status == ENDED:
        raise ScheduleRefusedError("finished", "The schedule ended.")
    if row.kind == KIND_SELF_PACED:
        raise ScheduleRefusedError("invalid", "This loop sets its own times.")
    if runs_too_close(rule, now, MIN_GAP):
        raise ScheduleRefusedError("invalid", "Two runs must be at least 1 hour apart.")
    change_timing(session, row, now, rule=rule)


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
                view = _item(session, row, now)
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
            return [_item(session, row, now) for row in list_schedules(session, user.username, conversation_id)]

    @router.put("/chat-schedules/{schedule_id}/schedule", summary="Change when a schedule runs")
    def change_schedule(schedule_id: str, req: ScheduleRule, user: SessionUserDep) -> dict[str, Any]:
        """Replace the times; the next run is the first one after now.

        Args:
            schedule_id: The schedule.
            req: The new rule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, lambda session, row, now: _set_rule(session, row, req, now))

    @router.post("/chat-schedules/{schedule_id}/run", summary="Run a schedule now")
    def run(schedule_id: str, user: SessionUserDep) -> dict[str, Any]:
        """Start one run by hand; the schedule's state and times stay.

        Args:
            schedule_id: The schedule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, run_now)

    @router.post("/chat-schedules/{schedule_id}/pause", summary="Pause a schedule")
    def pause(schedule_id: str, user: SessionUserDep) -> dict[str, Any]:
        """Start no run until the user resumes the schedule.

        Args:
            schedule_id: The schedule.
            user: The caller.

        Returns:
            The schedule.
        """
        return _change(user, schedule_id, pause_schedule)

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
        return _change(user, schedule_id, stop_schedule)

    @router.delete("/chat-schedules/{schedule_id}", status_code=204, summary="Delete a schedule")
    def delete(schedule_id: str, user: SessionUserDep) -> None:
        """Delete the schedule; a running turn loses its lease and stops.

        Args:
            schedule_id: The schedule.
            user: The caller.
        """
        _change(user, schedule_id, lambda session, row, _now: session.delete(row))

    return router
