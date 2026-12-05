"""Let the Mac app run and schedule the pre-run plan calibration. [INTERNAL]

All routes exist only in local mode. Hosted deployments answer 404 and leave
them out of the OpenAPI schema.

- ``GET /local/plan-calibration`` shows the status, the saved rates, the
  schedule and a live preview of what quiet mode would stop.
- ``POST /local/plan-calibration/start`` needs ``{"confirm": true}``, because
  quiet mode cancels the active runs and stops the user's CLI sessions.
- ``POST /local/plan-calibration/cancel`` stops the calibration and opens the gate.
- ``PUT /local/plan-calibration/schedule`` stores the repeat rule, the same rule
  that scheduled optimization reruns use. Setting
  it is the user's consent to the scheduled calibrations.
- ``GET /local/plan-calibration/sessions/{pid}/chat`` reads the chat of one
  CLI process that a start would stop. It takes only the pid, never a path.
- ``POST /local/plan-calibration/sessions/{pid}/open`` opens the chat of one
  Claude process that a start would stop in the Claude app.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator

from ...config import settings
from ...constants import PAYLOAD_OVERVIEW_NAME
from ...local.calibration_state import IN_PROGRESS_KEY
from ...local.cli_sessions import CliSessions
from ...local.plan_calibration import (
    CalibrationBusyError,
    CalibrationDeps,
    PlanCalibrator,
)
from ...worker.continuous_schedule import ScheduleRule
from ..auth import AuthenticatedUser, get_authenticated_user
from ..converters import parse_overview
from ..errors import DomainError
from .local_runtime import require_local_mode
from .optimizations.lifecycle import cancel_optimization

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

_ACTIVE_RUN_STATUSES = ("pending", "validating", "running")


# The body of ``POST /local/plan-calibration/start``; ``confirm`` must be true.
class StartCalibrationRequest(BaseModel):
    confirm: Literal[True]


# The body of ``PUT /local/plan-calibration/schedule``; ``null`` stops the schedule.
class CalibrationScheduleRequest(BaseModel):
    schedule: ScheduleRule | None

    @field_validator("schedule")
    @classmethod
    def _at_most_daily(cls, rule: ScheduleRule | None) -> ScheduleRule | None:
        """Refuse an hourly rule.

        A Codex pair can take three hours, so an hourly rule would start quiet
        mode again and again and spend the plan on calibration.

        Args:
            rule: The requested rule, or ``None``.

        Returns:
            The rule unchanged.

        Raises:
            ValueError: The rule repeats every hour.
        """
        if rule is not None and rule.frequency == "hourly":
            raise ValueError("A calibration repeats at most once a day.")
        return rule


class JobStoreRuns:
    """List and cancel the active runs through the job store and the normal cancel service."""

    def __init__(self, job_store: Any, get_worker_ref: Callable[[], Any]) -> None:
        """Bind the run control.

        Args:
            job_store: The active job store.
            get_worker_ref: Returns the in-process worker, or ``None``.
        """
        self._job_store = job_store
        self._get_worker_ref = get_worker_ref
        self._owners: dict[str, str] = {}

    def list_active(self) -> list[dict[str, Any]]:
        """Return the pending, validating and running runs.

        Returns:
            ``{id, label}`` for each run; the label is the run's name or id.
        """
        found = []
        for status in _ACTIVE_RUN_STATUSES:
            for row in self._job_store.list_jobs(status=status, username=None, limit=100):
                run_id = str(row["optimization_id"])
                self._owners[run_id] = str(row.get("username") or "")
                found.append({"id": run_id, "label": parse_overview(row).get(PAYLOAD_OVERVIEW_NAME) or run_id})
        return found

    def cancel(self, run_id: str) -> None:
        """Cancel one run as its owner, so the share-role check passes.

        Args:
            run_id: The run listed by :meth:`list_active`.
        """
        owner = AuthenticatedUser(username=self._owners.get(run_id, ""), role="user", groups=())
        cancel_optimization(self._job_store, run_id, owner, self._get_worker_ref())


def build_plan_calibrator(*, job_store: Any, get_worker_ref: Callable[[], Any]) -> PlanCalibrator:
    """Build the app's one calibrator with the real seams.

    Args:
        job_store: The active job store.
        get_worker_ref: Returns the in-process worker, or ``None``.

    Returns:
        The calibrator; it does nothing until a start.
    """
    return PlanCalibrator(
        settings, CalibrationDeps(runs=JobStoreRuns(job_store, get_worker_ref), sessions=CliSessions())
    )


def open_url(url: str) -> None:
    """Open a URL with the macOS ``open`` command, which hands app links to their app.

    Args:
        url: The URL, for example a ``claude://`` link.
    """
    subprocess.run(["open", url], check=True, timeout=10)


def create_local_plan_calibration_router(*, calibrator: PlanCalibrator) -> APIRouter:
    """Build the plan calibration router.

    Args:
        calibrator: The app's calibrator.

    Returns:
        A FastAPI ``APIRouter`` with the six ``/local/plan-calibration`` routes.
    """
    router = APIRouter(dependencies=[Depends(require_local_mode)])

    @router.get("/local/plan-calibration", include_in_schema=False)
    def calibration_status(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Show the calibration status, rates, schedule and quiet-mode preview.

        Args:
            user: The signed-in local user.

        Returns:
            The status document from :meth:`PlanCalibrator.status`.
        """
        del user
        return calibrator.status()

    @router.post("/local/plan-calibration/start", include_in_schema=False, status_code=202)
    def start_calibration(body: StartCalibrationRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start a calibration after the user confirmed what quiet mode stops.

        Args:
            body: ``{"confirm": true}``.
            user: The signed-in local user.

        Returns:
            The status document, now ``running``.

        Raises:
            DomainError: 409 ``calibration.in_progress`` when one already runs.
        """
        del body, user
        try:
            calibrator.start()
        except CalibrationBusyError as error:
            raise DomainError(IN_PROGRESS_KEY, status=409) from error
        return calibrator.status()

    @router.post("/local/plan-calibration/cancel", include_in_schema=False)
    def cancel_calibration(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Stop the calibration and release quiet mode.

        Args:
            user: The signed-in local user.

        Returns:
            The status document.
        """
        del user
        calibrator.cancel()
        return calibrator.status()

    @router.put("/local/plan-calibration/schedule", include_in_schema=False)
    def set_calibration_schedule(body: CalibrationScheduleRequest, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Store when a calibration repeats.

        Args:
            body: ``{"schedule": <the optimization rerun rule> | null}``.
            user: The signed-in local user.

        Returns:
            The status document with the new ``next_run_at``.
        """
        del user
        calibrator.set_schedule(body.schedule)
        return calibrator.status()

    @router.get("/local/plan-calibration/sessions/{pid}/chat", include_in_schema=False)
    def cli_session_chat(pid: int, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Read the full chat of one CLI process that a start would stop.

        Args:
            pid: A CLI process id from the ``would_stop`` preview.
            user: The signed-in local user.

        Returns:
            The chat from :meth:`PlanCalibrator.session_chat`.

        Raises:
            HTTPException: 404 when the pid is not a stop or has no chat file.
        """
        del user
        chat = calibrator.session_chat(pid)
        if chat is None:
            raise HTTPException(status_code=404)
        return chat

    @router.post("/local/plan-calibration/sessions/{pid}/open", include_in_schema=False, status_code=204)
    def open_cli_session(pid: int, user: AuthenticatedUserDep) -> None:
        """Open the chat of one Claude process that a start would stop in the Claude app.

        Args:
            pid: A Claude process id from the ``would_stop`` preview.
            user: The signed-in local user.

        Raises:
            HTTPException: 404 when the pid is not a Claude stop or has no
                session; 502 when no app opens the link.
        """
        del user
        session_id = calibrator.claude_session_id(pid)
        if session_id is None:
            raise HTTPException(status_code=404)
        try:
            # The Claude app's resume link imports a CLI session by its id.
            open_url(f"claude://resume?session={session_id}")
        except (subprocess.SubprocessError, OSError) as exc:
            raise HTTPException(status_code=502) from exc

    return router
