"""Route for the per-run usage and cost breakdown behind the run page's Usage tab."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from ....billing.run_usage import (
    aggregate,
    billed_cents,
    from_result,
    load_records,
    own_key_loop_row,
    serialize,
    with_rounding,
)
from ....constants import (
    OPTIMIZATION_TYPE_BLACKBOX,
    PAYLOAD_OVERVIEW_MODEL_NAME,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_REFLECTION_MODEL,
    PAYLOAD_OVERVIEW_TASK_MODEL,
    PAYLOAD_OVERVIEW_TOKEN_SOURCE,
    PAYLOAD_OVERVIEW_TOKEN_SOURCES_BY_MODEL,
    TOKEN_SOURCE_BYOK,
)
from ....storage.models import AgentStepModel
from ....worker.actors import RUN_AGENT_ID
from ...auth import AuthenticatedUser, get_authenticated_user
from ...converters import job_owner, parse_overview
from .._helpers import load_job_for_user
from ..constants import TERMINAL_STATUSES

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def _loop_model_calls(job_store: Any, run_id: str) -> int:
    """Count the calls the run's engine loop committed to its model.

    Only ``EngineLoop.call_model`` commits a ``model`` step on an agent; the run agent's
    ``model`` steps are generation checkpoints, not calls.

    Args:
        job_store: Job store whose ``step_log_shards`` route the run's step log.
        run_id: The job id.

    Returns:
        How many ``model`` steps agents other than the run agent committed.
    """
    shards = getattr(job_store, "step_log_shards", None)
    if shards is None:
        return 0
    with shards.for_run(run_id) as session:
        return session.scalar(
            select(func.count())
            .select_from(AgentStepModel)
            .where(
                AgentStepModel.run_id == run_id,
                AgentStepModel.kind == "model",
                AgentStepModel.agent_id != RUN_AGENT_ID,
            )
        )


def run_usage(job_store: Any, job_data: dict[str, Any]) -> dict[str, Any]:
    """Build the usage breakdown of one run.

    Args:
        job_store: Job store whose ``engine`` holds the billing tables.
        job_data: The run's job row.

    Returns:
        ``{"rows", "settling", "proposer", "own_key"}``; a run without a budget is read from its
        own result. An own-key row holds no Skynet charge, only its provider's reported cost.
        ``own_key`` is whether the run made a call on the owner's key.
    """
    overview = parse_overview(job_data)
    blackbox = overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE) == OPTIMIZATION_TYPE_BLACKBOX
    budget_id = job_data.get("execution_budget_id")
    engine = getattr(job_store, "engine", None)
    records = load_records(engine, budget_id) if budget_id and engine is not None else []
    raw_result = job_data.get("result")
    result: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
    rows = aggregate(records, proposer=blackbox)
    byok = overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCE) == TOKEN_SOURCE_BYOK
    raw_sources = overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCES_BY_MODEL)
    sources: dict[str, Any] = raw_sources if isinstance(raw_sources, dict) else {}
    if budget_id:
        # Every local run's settings name a BYOK reflection model, also when a subscription CLI
        # does all the work, so a budgeted run reads what it actually called. A gateway call on
        # the owner's key leaves a byok_model operation. An engine loop call on it leaves no
        # operation, only a model step; the loop calls the reflection model (worker/loop_host.py).
        loop_model = str(overview.get(PAYLOAD_OVERVIEW_REFLECTION_MODEL) or "")
        reflection_source = sources.get(loop_model)
        loop_byok = (reflection_source or overview.get(PAYLOAD_OVERVIEW_TOKEN_SOURCE)) == TOKEN_SOURCE_BYOK
        loop_calls = _loop_model_calls(job_store, str(job_data.get("optimization_id") or "")) if loop_byok else 0
        if loop_calls:
            rows.append(own_key_loop_row(loop_model or None, loop_calls, proposer=blackbox))
        own_key = loop_calls > 0 or any(record.policy.get("kind") == "byok_model" for record in records)
    else:
        # The run-level source is byok only when every model is, so a mixed run needs the per-model map.
        own_key = byok or TOKEN_SOURCE_BYOK in sources.values()
    if not budget_id:
        rows = [
            *from_result(
                result,
                task_model=overview.get(PAYLOAD_OVERVIEW_TASK_MODEL) or overview.get(PAYLOAD_OVERVIEW_MODEL_NAME),
                reflection_model=overview.get(PAYLOAD_OVERVIEW_REFLECTION_MODEL),
                proposer=blackbox,
                own_key=byok,
            ),
            *rows,
        ]
    finished = job_data.get("status") in TERMINAL_STATUSES
    settling = finished and any(row.pending_calls for row in rows)
    if finished and not settling and records:
        rows = with_rounding(rows, billed_cents(engine, budget_id))
    return {
        "rows": serialize(rows),
        "settling": settling,
        "proposer": blackbox,
        "own_key": own_key,
    }


def register_usage_routes(router: APIRouter, *, job_store) -> None:
    """Register ``GET /optimizations/{id}/usage``.

    Args:
        router: The router to attach the route to.
        job_store: Job store the run and its billing records are read from.
    """

    @router.get(
        "/optimizations/{optimization_id}/usage",
        summary="Usage and cost breakdown of one optimization",
        tags=["agent"],
    )
    async def get_usage(
        optimization_id: str,
        current_user: AuthenticatedUserDep,
    ) -> dict:
        """Return a run's charges and model activity, pre-aggregated per role, model, stage and candidate.

        The rows add up to what the run charged. Open to anyone the run is shared with. Only the
        run's owner gets ``own_key_cost_cents``, what their own provider billed them.

        Args:
            optimization_id: Optimization id.
            current_user: Authenticated caller resolved from the bearer token.

        Returns:
            ``{"rows": [...], "settling": bool, "proposer": bool, "own_key": bool}``.

        Raises:
            DomainError: 404 when the run is unknown or not shared with the caller.
        """
        loop = asyncio.get_running_loop()
        job_data = await loop.run_in_executor(None, load_job_for_user, job_store, optimization_id, current_user)
        usage = await loop.run_in_executor(None, run_usage, job_store, job_data)
        # An admin loads every run with the owner role, so the name decides.
        if job_owner(job_data) != current_user.username.strip().lower():
            for row in usage["rows"]:
                del row["own_key_cost_cents"]
        return usage
