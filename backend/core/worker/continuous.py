"""Continuous optimization: scheduled checks that try a better model when one comes out.

A plan is enabled from one successful repository run. On each scheduled
check the plan looks for a better reflection model, starting from the current
version's own model. A better model is rated higher and costs no more for
input or output. When there is none, the check is recorded as skipped and
nothing is spent. When there is one, the check starts exactly one run through
the same admission, preflight and protected budget path as ``/blackbox/run``:
the current version's best patch on the same pinned commit, with its cases,
scorer and split seed, so it holds out the same test cases and its test score
compares with the current version's saved test score. A candidate that beats
the current version waits for the customer's approval; nothing is ever
deployed automatically.

Each check spends from the existing wallet only and never buys credit. A plan
saved with a monthly limit keeps it. A check that fails or finds no money
records that, and the plan's next check runs as usual.

The lease of a check, the rule that one check never starts a run twice, and
the hourly limits come from :mod:`core.worker.schedule_core`, which chat
schedules use too.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..api.auth import AuthenticatedUser
from ..api.errors import DomainError
from ..api.model_billing import routes_through_openrouter
from ..api.model_catalog import CatalogModel, _reasoning_match_key, get_catalog_cached
from ..api.model_fast_mode import openrouter_endpoints
from ..api.observability import advisory_lock
from ..api.routers.billing import byok_catalog_for_user
from ..api.routers.submissions import _BLACKBOX_WORKFLOW, submit_repo_payload
from ..api.submission_idempotency import resolve_submission_replay_keys
from ..billing import ProviderKeyVault, byok_provider_for_litellm, provider_slug_for_model
from ..billing.budget_amounts import budget_wallet_hold
from ..billing.budgets import BudgetError, BudgetService
from ..billing.operation_pricing import json_fingerprint
from ..billing.protected_credentials import scrub_execution_credentials
from ..billing.provider_routing import provider_body
from ..billing.service import StripeBillingService
from ..constants import PAYLOAD_OVERVIEW_NAME
from ..models import BlackboxRunRequest
from ..models.blackbox import STORED_PAYLOAD_CONTEXT
from ..models.common import ModelConfig, OptimizationStatus, ProviderRouting
from ..service_gateway.agents.background_calls import as_utc
from ..service_gateway.optimization.blackbox.repo_constraints import MINIMIZE
from ..service_gateway.optimization.blackbox.service import legacy_case_splits
from ..storage.models import (
    ENDED_WHILE_INTERRUPTED,
    ContinuousCycleModel,
    ContinuousPlanModel,
    ExecutionBudgetModel,
    JobModel,
    ProgressEventModel,
    ScheduleRunModel,
)
from .continuous_schedule import ScheduleRule, legacy_rule, next_runs
from .repo_staging import is_repo_payload
from .schedule_core import (
    ACTIVE,
    ENDED,
    PAUSED,
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULE,
    came_during,
    count_manual,
    free_lease,
    lock_account,
    missed_too_long,
    new_lease,
    next_room,
    record_run,
    run_record,
    start_lease,
    take_lease,
    waiting_run,
    write_if,
)

logger = logging.getLogger(__name__)

CYCLE_LEASE = timedelta(minutes=30)
# A minute keeps a check within a minute of the time the owner picked.
SWEEP_INTERVAL_SECONDS = 60.0
# Distinct from every other sweeper's advisory lock key in core.api.observability.
CONTINUOUS_SWEEP_LOCK_KEY = 7_412_093_551

PLAN_ACTIVE = ACTIVE
PLAN_PAUSED = PAUSED
# A plan set up in the submit wizard waits for its first run, and starts once that run succeeds.
PLAN_WAITING = "waiting"
PAUSE_USER = "user"
PAUSE_ALLOWANCE = "allowance"
PAUSE_FUNDS = "funds"
# No check sets this now. A plan that an earlier version paused for its failures waits for the customer's Resume.
PAUSE_FAILING = "failing"
# An ended plan whose first run kept no test cases apart, so no check could ever replace it.
END_NO_TEST_SPLIT = "no_test_split"
# A one-time plan whose check is done; the customer can set a new time.
END_COMPLETED = "completed"
# Its one-time check failed, or its run was lost.
END_FAILED = "check_failed"
# Its one-time check is too old to catch up.
END_MISSED = "missed"
# Why a one-time plan is over without a result; a resume starts it again.
RESUMABLE_ENDS = frozenset({END_MISSED, END_FAILED, PAUSE_ALLOWANCE, PAUSE_FUNDS})
# Every end of a one-time plan; a new time starts it again.
ONE_TIME_ENDS = RESUMABLE_ENDS | {END_COMPLETED}
# No check sets these now either. A plan paused so by an earlier version turns active at its next check.
SYSTEM_PAUSES = frozenset({PAUSE_ALLOWANCE, PAUSE_FUNDS})
# A waiting plan whose first run did not succeed, kept so the owner sees why it never started, or a completed one.
PLAN_ENDED = ENDED
# A check that lost its worker this many times before it started a run is closed as failed.
MAX_CHECK_ATTEMPTS = 3
# A candidate must beat the incumbent by this much on a 0..1 score, so scoring noise cannot win.
WIN_MARGIN = 0.01

# A check with such an outcome never looked at anything.
_NOT_CHECKED = frozenset(
    {"continuous.skip_missed", "continuous.skip_busy", "continuous.skip_review_pending", "continuous.skip_paused"}
)
CYCLE_CHECKING = "checking"
CYCLE_SKIPPED = "skipped"
CYCLE_FAILED = "failed"
CYCLE_PAUSED = "paused"
CYCLE_OPTIMIZING = "optimizing"
CYCLE_AWAITING_REVIEW = "awaiting_review"
CYCLE_REGRESSED = "regressed"
CYCLE_APPROVED = "approved"
CYCLE_REJECTED = "rejected"

_TERMINAL_JOB = {
    OptimizationStatus.success.value,
    OptimizationStatus.failed.value,
    OptimizationStatus.cancelled.value,
    OptimizationStatus.stopped.value,
}


def month_key(moment: datetime) -> str:
    """Name the monthly allowance a moment falls in.

    Args:
        moment: Any timestamp.

    Returns:
        ``YYYY-MM`` in UTC.
    """
    return moment.astimezone(UTC).strftime("%Y-%m")


def next_month_start(moment: datetime) -> datetime:
    """Return when the allowance after ``moment``'s month begins.

    Args:
        moment: Any timestamp.

    Returns:
        Midnight UTC on the first day of the next month.
    """
    moment = moment.astimezone(UTC)
    year, month = (moment.year + 1, 1) if moment.month == 12 else (moment.year, moment.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


def _comparable(model: CatalogModel) -> bool:
    """Say whether a catalog model has the rating and both prices a comparison needs.

    Args:
        model: A catalog model.

    Returns:
        ``True`` when it is rated and priced for input and output.
    """
    return (
        model.intelligence_index is not None
        and model.input_cost_per_token is not None
        and model.output_cost_per_token is not None
    )


def better_model(
    job_store: Any, username: str, current: dict[str, Any], skip: frozenset[str] = frozenset()
) -> dict[str, Any] | None:
    """Find the model a plan should try next for one role: rated higher and priced no higher.

    A higher rating at an equal or lower price for both input and output has
    no downside, so a plan may try it on its own. Only models the run can pay
    for the way it pays now are considered: the hosted catalog for a managed
    run, the owner's verified connections for a BYOK run. A model on a saved
    custom endpoint is never switched, and never chosen as a replacement. A
    BYOK replacement must be a model that a verified run key serves.

    Args:
        job_store: Store whose engine holds the provider connections.
        username: Plan owner.
        current: The model block the run uses now for this role.
        skip: Model names the plan already tried for this role, so the next best gets its turn.

    Returns:
        ``{"name", "byok_provider"}`` for the highest-rated such model, or ``None``.
    """
    if current.get("token_source") == "byok":
        vault = ProviderKeyVault(engine=job_store.engine)

        # Submission clears a model's own base_url, so the saved connection is the only record of a custom endpoint.
        # Only the key the run uses counts; a disabled or later key's endpoint does not (SKY-958).
        def on_custom_endpoint(name: str, provider: str | None) -> bool:
            """Return whether the provider's run key has a saved custom endpoint.

            Args:
                name: Model id.
                provider: Vault provider slug of the model.

            Returns:
                True when the provider's run key has an ``api_base``.
            """
            return any(view.provider == provider and view.api_base for view in vault.run_keys(username, model=name))

        name = str(current.get("name") or "")
        prefix = provider_slug_for_model(name)
        # Submission reads an unnamed provider from the model prefix, so this check does too.
        provider = current.get("byok_provider") or (byok_provider_for_litellm(prefix) if prefix else None)
        if on_custom_endpoint(name, provider):
            return None
        # The BYOK registry carries no ratings, so each model borrows the
        # rating of its hosted twin (same id, or the same model under another
        # provider's spelling).
        ratings: dict[str, float] = {}
        for hosted in get_catalog_cached().models:
            if hosted.intelligence_index is not None:
                ratings.setdefault(hosted.value, hosted.intelligence_index)
                ratings.setdefault(_reasoning_match_key(hosted.value), hosted.intelligence_index)
        models = [
            model
            if model.intelligence_index is not None
            else model.model_copy(
                update={"intelligence_index": ratings.get(model.value, ratings.get(_reasoning_match_key(model.value)))}
            )
            for model in byok_catalog_for_user(vault, username).models
        ]
    else:
        models = [model for model in get_catalog_cached().models if model.available]
    now = next((model for model in models if model.value == current.get("name")), None)
    if now is None or not _comparable(now):
        # Without a rating and both prices there is nothing to compare, so nothing counts as better.
        return None
    better = [
        model
        for model in models
        if _comparable(model)
        and model.value not in skip
        and (model.intelligence_index or 0.0) > (now.intelligence_index or 0.0)
        and (model.input_cost_per_token or 0.0) <= (now.input_cost_per_token or 0.0)
        and (model.output_cost_per_token or 0.0) <= (now.output_cost_per_token or 0.0)
    ]
    if current.get("token_source") == "byok":
        # A pick with no verified run key of its provider would fail every retry.
        better = [
            model
            for model in better
            if not on_custom_endpoint(model.value, model.byok_provider)
            and any(
                view.provider == model.byok_provider
                for view in vault.run_keys(username, verified_only=True, model=model.value)
            )
        ]
    if not better:
        return None
    best = max(better, key=lambda model: (model.intelligence_index or 0.0, -(model.input_cost_per_token or 0.0)))
    return {"name": best.value, "byok_provider": best.byok_provider}


ModelPicker = Callable[[Any, str, dict[str, Any], frozenset[str]], dict[str, Any] | None]

MODEL_SWITCHES = ("task_model", "reflection_model")
# The switches plans stored before SKY-100; ``models`` covered both roles.
_OLD_SWITCHES = frozenset({"data", "models", "optimizers"})


def upgrade_switches(permitted: dict[str, Any]) -> dict[str, Any]:
    """Read a plan's stored switches, mapping the old single ``models`` switch to both roles.

    Args:
        permitted: The stored ``permitted`` mapping.

    Returns:
        The same mapping when it already names a role, else both roles set to the old ``models`` switch.
    """
    if any(role in permitted for role in MODEL_SWITCHES) or not _OLD_SWITCHES & permitted.keys():
        return permitted
    allowed = bool(permitted.get("models"))
    return dict.fromkeys(MODEL_SWITCHES, allowed)


def tried_models(plan: ContinuousPlanModel) -> list[str]:
    """List the ``role:model`` pairs the plan already compared against its current version.

    The list belongs to one version: once another version is approved, its
    models are the new starting point, so every model gets a fresh turn.

    Args:
        plan: The plan.

    Returns:
        The tried pairs, oldest first.
    """
    seen = plan.baseline_snapshot or {}
    if seen.get("incumbent") != plan.incumbent_optimization_id:
        return []
    return list(seen.get("tried_models") or [])


def find_better_models(
    job_store: Any,
    plan: ContinuousPlanModel,
    models: dict[str, Any],
    pick_model: ModelPicker,
    blocked: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Find a better, untried model for every role the plan's switches turn on.

    Args:
        job_store: Job store handed to the model finder.
        plan: The plan.
        models: The current version's ``models`` block.
        pick_model: Finds a better model for one role.
        blocked: Collects the better models that the owner's provider routing leaves no host for.

    Returns:
        ``{role: {"name", "byok_provider"}}`` for each role that has one.
    """
    permitted = upgrade_switches(plan.permitted or {})
    tried = tried_models(plan)
    found = {}
    swapped = dict(models)
    for role in MODEL_SWITCHES:
        current = models.get(role)
        if not permitted.get(role) or not current:
            continue
        skip = frozenset(item.split(":", 1)[1] for item in tried if item.startswith(f"{role}:"))
        while (better := pick_model(job_store, plan.username, current, skip)) is not None:
            if _routing_blocked(current, better):
                # The owner's ``ignore`` list stays on the new model (SKY-1078), so a model it
                # cannot reach is never picked; the next best gets its turn.
                if blocked is not None and better["name"] not in blocked:
                    blocked.append(better["name"])
                skip |= {better["name"]}
                continue
            candidate = {**swapped, role: {**current, "name": better["name"]}}
            if not _mixed_billing(candidate):
                found[role] = better
                swapped = candidate
                break
            # Submission refuses one model id under two billing sources, so the next best gets its turn.
            skip |= {better["name"]}
    return found


# BYOK vault slug -> OpenRouter host slug, only where the two differ
# (https://openrouter.ai/api/v1/providers). A Gemini API key is Google AI Studio.
_OPENROUTER_HOSTS = {
    "google": "google-ai-studio",
    "moonshot": "moonshotai",
    "zai": "z-ai",
    "gmi": "gmicloud",
    "friendliai": "friendli",
}


def _routing_blocked(block: dict[str, Any], better: dict[str, Any]) -> bool:
    """Say whether the owner's ``ignore`` list leaves a better model no host to call.

    Args:
        block: The role's current model block.
        better: ``{"name", "byok_provider"}`` of the better model.

    Returns:
        ``True`` when every host that serves the better model on its new route is ignored.
    """
    ignored = {host.lower() for host in (block.get("provider_routing") or {}).get("ignore") or []}
    if not ignored:
        return False
    config = ModelConfig.model_validate({**_swapped(block, better), "provider_routing": None})
    if routes_through_openrouter(config):
        # Every listed endpoint counts, also one that is down now: the check asks what
        # ``ignore`` excludes, not what is healthy. A failed lookup lists none, so the
        # swap goes ahead and OpenRouter applies ``ignore`` itself, as on every call.
        model = "openrouter/" + config.name.removeprefix("openrouter/")
        hosts = tuple(endpoint["tag"] for endpoint in openrouter_endpoints(model))
    else:
        # A direct key calls only its own provider. ``ignore`` names OpenRouter hosts.
        vault = config.byok_provider or byok_provider_for_litellm(provider_slug_for_model(config.name) or "")
        hosts = (_OPENROUTER_HOSTS.get(vault, vault),)
    # A tag such as ``deepinfra/fp8`` is one of the ``deepinfra`` host's endpoints.
    return bool(hosts) and all(host.lower() in ignored or host.split("/")[0].lower() in ignored for host in hosts)


def _mixed_billing(models: dict[str, Any]) -> bool:
    """Say whether one model id appears in two roles under different billing sources.

    Args:
        models: A run's ``models`` block.

    Returns:
        ``True`` when submission would refuse the block.
    """
    blocks = [
        models.get("task_model"),
        models.get("reflection_model"),
        *(models.get("extra_reflection_models") or []),
        models.get("metric_model"),
    ]
    sources: dict[str, Any] = {}
    for block in blocks:
        if not block:
            continue
        name = str(block.get("name") or "").strip("/")
        if sources.setdefault(name, block.get("token_source")) != block.get("token_source"):
            return True
    return False


# A repository request names its models at the top level; these map them onto the plan's roles.
_REPO_MODEL_FIELDS = {"reflection_model": "reflection_model_config"}


def run_models(payload: dict[str, Any]) -> dict[str, Any]:
    """Read a stored repository request's models as one ``models`` block.

    A repository run has no task model: the code under optimization picks its
    own models, so only the reflection model can be switched.

    Args:
        payload: A stored repository request.

    Returns:
        The model blocks by role, with the other models kept for the billing check.
    """
    models: dict[str, Any] = {role: payload.get(field) for role, field in _REPO_MODEL_FIELDS.items()}
    models["extra_reflection_models"] = payload.get("extra_reflection_model_configs") or []
    models["metric_model"] = (payload.get("scorer") or {}).get("model")
    return models


def _request_copy(stored: dict[str, Any]) -> dict[str, Any]:
    """Drop the fields of a stored request that belong to that run alone: its funding and deadline.

    Args:
        stored: A stored unified request, with credentials scrubbed.

    Returns:
        The fields a new run may reuse.
    """
    return {
        key: value
        for key, value in stored.items()
        if not key.startswith("_budget")
        and not key.startswith("execution_budget_")
        and key
        not in {
            "preflight_id",
            "preflight_fingerprint",
            "estimated_cents_low",
            "estimated_cents_high",
        }
    }


def held_out_fingerprint(payload: dict[str, Any] | None) -> str | None:
    """Fingerprint the exact test cases a stored run held out, split the way the run engine splits.

    Two test scores compare only when this matches: equal counts are not
    enough, the cases must be the very same.

    A repository request also needs the same pinned commit and scorer code,
    since either one changes what a test score measures.

    Args:
        payload: A stored request.

    Returns:
        The fingerprint, or ``None`` for a request that is not a repository
        request, or that has no pinned commit, inline cases or test cases.
    """
    if payload and is_repo_payload(payload):
        return _repo_held_out_fingerprint(payload)
    return None


def _repo_held_out_fingerprint(payload: dict[str, Any]) -> str | None:
    """Fingerprint a repository request's commit, scorer code and held-out test cases.

    Args:
        payload: A stored repository request.

    Returns:
        The fingerprint, or ``None`` without a pinned commit, inline cases or test cases.
    """
    repo = payload["target"]["repo"]
    cases = payload.get("cases")
    if not repo.get("commit") or not cases:
        return None
    test = legacy_case_splits(list(cases), payload.get("seed"), payload.get("split")).test
    if not test:
        return None
    scorer = payload.get("scorer") or {}
    return json_fingerprint(
        {
            "repository": repo.get("repository"),
            "commit": repo["commit"],
            "scorer": {key: scorer.get(key) for key in ("kind", "metric_code", "install_command", "dependency_lock")},
            "test": sorted(json_fingerprint(case) for case in test),
        }
    )


def has_held_out(job: dict[str, Any]) -> bool:
    """Say whether a run scores its versions on test cases that no optimizer saw.

    A plan can replace its current version only on such a run, so a run without
    them would spend money on checks that can never win. A finished run answers
    from the split it recorded; a run still in flight from its request.

    Args:
        job: A run with its payload and, once finished, its result.

    Returns:
        ``True`` when the run has held-out test cases.
    """
    split = (job.get("result") or {}).get("split_counts")
    if isinstance(split, dict):
        return bool(split.get("test")) and split.get("held_out") is True
    payload = job.get("payload") or {}
    if not is_repo_payload(payload):
        return False
    cases = payload.get("cases")
    return bool(cases) and bool(legacy_case_splits(list(cases), payload.get("seed"), payload.get("split")).test)


def _incumbent(job_store: Any, optimization_id: str) -> dict[str, Any]:
    """Load the incumbent run with its payload and result.

    Args:
        job_store: Job store.
        optimization_id: The incumbent run.

    Returns:
        The job record.
    """
    return job_store.get_job(optimization_id, include_payload=True)


def month_committed(session: Session, plan: ContinuousPlanModel, month: str) -> int:
    """Sum what a plan's cycles spent or hold in one monthly allowance.

    A cycle still optimizing counts at its full budget total, because its
    reservation can still be drawn on. A finished cycle counts what its budget
    billed plus any hold it still keeps for usage awaiting reconciliation.

    Args:
        session: Open database session.
        plan: The plan.
        month: ``YYYY-MM`` allowance.

    Returns:
        Committed cents.
    """
    cycles = session.scalars(
        select(ContinuousCycleModel).where(ContinuousCycleModel.plan_id == plan.id, ContinuousCycleModel.month == month)
    ).all()
    budget_ids = [cycle.execution_budget_id for cycle in cycles if cycle.execution_budget_id]
    budgets = {
        budget.id: budget
        for budget in session.scalars(select(ExecutionBudgetModel).where(ExecutionBudgetModel.id.in_(budget_ids)))
    }
    total = 0
    for cycle in cycles:
        budget = budgets.get(cycle.execution_budget_id)
        if cycle.status == CYCLE_OPTIMIZING:
            total += plan.cycle_budget_cents
        elif budget is not None:
            # ``spent_cents`` is sampled once when the run ends; reconciliation can bill more later.
            total += budget.billed_cents + budget_wallet_hold(budget)
        elif cycle.spent_cents:
            total += cycle.spent_cents
    return total


def _billed_cents(job_store: Any, budget_id: str | None, username: str) -> int | None:
    """Read what a cycle's protected budget billed the wallet.

    Args:
        job_store: Store whose engine holds the budgets.
        budget_id: The cycle's budget, if one was created.
        username: Budget owner.

    Returns:
        Billed cents, or ``None`` without a budget.
    """
    if budget_id is None:
        return None
    try:
        return BudgetService(engine=job_store.engine).get(budget_id, username).billed_cents
    except BudgetError:
        return None


def _cycle_payload(
    plan: ContinuousPlanModel,
    incumbent: dict[str, Any],
    new_models: dict[str, dict[str, Any]],
    sequence: int,
) -> BlackboxRunRequest:
    """Copy the incumbent's repository request with the better models swapped in.

    Args:
        plan: The plan.
        incumbent: The incumbent repository run record.
        new_models: ``{role: {"name", "byok_provider"}}`` to swap in.
        sequence: Cycle number shown in the run name.

    Returns:
        A new, unfunded repository request.
    """
    copy = _request_copy(scrub_execution_credentials(incumbent["payload"]))
    return _repo_cycle_payload(plan, incumbent, copy, new_models, sequence)


def _repo_cycle_payload(
    plan: ContinuousPlanModel,
    incumbent: dict[str, Any],
    copy: dict[str, Any],
    new_models: dict[str, dict[str, Any]],
    sequence: int,
) -> BlackboxRunRequest:
    """Build a repository check's request: the incumbent's run, started from its best patch.

    The pinned commit, cases, scorer and split seed stay the incumbent's own,
    so the new run holds out the same test cases on the same tree. Its seed
    patch is the incumbent's best version, so the check improves on the
    current version instead of starting again from the bare commit.

    Args:
        plan: The plan.
        incumbent: The incumbent run record.
        copy: The incumbent's request, scrubbed and stripped of its funding.
        new_models: ``{role: {"name", "byok_provider"}}`` to swap in.
        sequence: Cycle number shown in the run name.

    Returns:
        A new, unfunded repository request.
    """
    # The cases travel inline, so a staged upload that later expires cannot change them.
    copy["staged_dataset_id"] = None
    best = (incumbent.get("result") or {}).get("best_candidate")
    if isinstance(best, str):
        copy["seed_candidate"] = best
    for role, better in new_models.items():
        field = _REPO_MODEL_FIELDS[role]
        copy[field] = _swapped(copy[field], better)
    repo = (copy.get("target") or {}).get("repo")
    if isinstance(repo, dict):
        # A check must not move ``skynet/best`` before the owner approves it,
        # and a check with no gain would reset it to the bare commit. Checks
        # publish a draft pull request instead, as on any other repository.
        repo["created_by_skynet"] = False
    _name_and_fund(copy, plan, incumbent, sequence)
    return BlackboxRunRequest.model_validate(copy, context=STORED_PAYLOAD_CONTEXT)


def _swapped(block: dict[str, Any], better: dict[str, Any]) -> dict[str, Any]:
    """Swap a better model into one role's model block.

    Args:
        block: The role's current model block.
        better: ``{"name", "byok_provider"}`` of the better model.

    Returns:
        The new block, billed the same way, with the owner's routing rules but not the old model's hosts.
    """
    swapped = {**block, "name": better["name"]}
    if swapped.get("token_source") == "byok":
        swapped["byok_provider"] = better.get("byok_provider")
    if swapped["name"] != block.get("name"):
        # ``order`` and ``only`` name hosts of the old model. ``ignore``, ``allow_fallbacks``
        # and ``sort`` are the owner's rules for any model, so they stay (SKY-1078).
        kept = {
            key: value for key, value in (block.get("provider_routing") or {}).items() if key not in {"order", "only"}
        }
        swapped.pop("provider_routing", None)
        # Only OpenRouter reads routing, and submission refuses it on any other route
        # (``submission.byok_route_unsupported``); ``_routing_blocked`` checks ``ignore`` there.
        if provider_body(ProviderRouting.model_validate(kept)) and routes_through_openrouter(
            ModelConfig.model_validate(swapped)
        ):
            swapped["provider_routing"] = kept
    return swapped


def _name_and_fund(copy: dict[str, Any], plan: ContinuousPlanModel, incumbent: dict[str, Any], sequence: int) -> None:
    """Name a check's run after the incumbent and cap it at the plan's cycle budget.

    Args:
        copy: The new request, mutated in place.
        plan: The plan.
        incumbent: The incumbent run record.
        sequence: Cycle number shown in the run name.
    """
    base_name = (incumbent.get("payload_overview") or {}).get(PAYLOAD_OVERVIEW_NAME) or copy.get("name") or ""
    copy["name"] = f"{base_name} · #{sequence}".strip(" ·")
    copy["max_cost_cents"] = plan.cycle_budget_cents


def _by_hand(cycle: ContinuousCycleModel) -> bool:
    """Say whether the customer started a check with Run now.

    Args:
        cycle: The cycle.

    Returns:
        ``True`` for a check started by hand.
    """
    return bool((cycle.detail_params or {}).get("by_hand"))


def _finish_cycle(session: Session, cycle: ContinuousCycleModel, status: str, code: str | None, **params: Any) -> None:
    """Record a cycle's outcome and release its lease.

    Args:
        session: Open session that owns ``cycle``.
        cycle: The cycle.
        status: New cycle status.
        code: I18n key explaining the outcome.
        **params: Substitution params for ``code``.
    """
    cycle.status = status
    cycle.detail_code = code
    cycle.detail_params = {**params, "by_hand": True} if _by_hand(cycle) else params
    free_lease(cycle)
    cycle.updated_at = datetime.now(UTC)
    if status != CYCLE_OPTIMIZING:
        _end_single(session, cycle, code)


def serves_plan(plan: ContinuousPlanModel, cycle: ContinuousCycleModel) -> bool:
    """Say whether a check is the one check of a one-time plan.

    Args:
        plan: The plan.
        cycle: One of its checks.

    Returns:
        ``False`` for a repeating plan, a check by hand, or a check of a time that the customer replaced since.
    """
    if _by_hand(cycle) or plan_rule(plan).frequency != "once":
        return False
    anchor = plan_anchor(plan)
    return anchor is None or datetime.fromisoformat(cycle.slot) >= anchor


def _end_single(session: Session, cycle: ContinuousCycleModel, code: str | None) -> None:
    """End a one-time plan with its check; one that brought no result can be resumed.

    A plan that the customer paused meanwhile stays paused, unless its check is done.

    Args:
        session: Open session with the plan locked.
        cycle: The check, with its outcome.
        code: Why the check ended so.
    """
    plan = session.get(ContinuousPlanModel, cycle.plan_id)
    if plan is None or not serves_plan(plan, cycle):
        return
    if cycle.status == CYCLE_FAILED:
        reason = END_FAILED
    elif cycle.status == CYCLE_PAUSED:
        reason = PAUSE_ALLOWANCE if code == f"continuous.paused_{PAUSE_ALLOWANCE}" else PAUSE_FUNDS
    elif code in _NOT_CHECKED:
        reason = END_MISSED
    else:
        reason = END_COMPLETED
    if reason == END_COMPLETED or plan.status == PLAN_ACTIVE:
        plan.status, plan.pause_reason, plan.next_check_at = PLAN_ENDED, reason, None


def works_on(session: Session, plan: ContinuousPlanModel) -> bool:
    """Say whether the one check of a one-time plan goes on.

    Args:
        session: Open session with the plan locked.
        plan: The plan.

    Returns:
        ``True`` until that check has an outcome.
    """
    going = select(ContinuousCycleModel).where(
        ContinuousCycleModel.plan_id == plan.id,
        ContinuousCycleModel.status.in_((CYCLE_CHECKING, CYCLE_OPTIMIZING)),
    )
    return any(serves_plan(plan, cycle) for cycle in session.scalars(going))


def _run_key(cycle_id: str) -> str:
    """Return the idempotency key of a check's run.

    Args:
        cycle_id: The check.

    Returns:
        The key.
    """
    return f"continuous:{cycle_id}"


def _locked_check(session: Session, cycle_id: str) -> tuple[ContinuousPlanModel | None, ContinuousCycleModel | None]:
    """Lock a check's plan, then load the check as it is now.

    The plan is locked first everywhere, so a customer's pause, edit or delete
    waits for a check's outcome, and the two never wait for each other.

    Read the wallet before this lock, never while you hold it. An account
    delete holds the wallet and waits for the plan, and PostgreSQL does not see
    the deadlock when the wallet waits on a second connection.

    Args:
        session: Open session.
        cycle_id: The check.

    Returns:
        The plan and the check; each is ``None`` when it is gone.
    """
    plan_id = session.scalar(select(ContinuousCycleModel.plan_id).where(ContinuousCycleModel.id == cycle_id))
    plan = session.get(ContinuousPlanModel, plan_id, with_for_update=True) if plan_id is not None else None
    return plan, session.get(ContinuousCycleModel, cycle_id, with_for_update=True)


def _record_started(session: Session, cycle: ContinuousCycleModel, optimization_id: str, budget_id: str | None) -> None:
    """Mark a check as optimizing on the run it started.

    Args:
        session: Open session that owns ``cycle``.
        cycle: The cycle.
        optimization_id: The started run.
        budget_id: The run's protected budget.
    """
    cycle.optimization_id = optimization_id
    cycle.execution_budget_id = budget_id
    _finish_cycle(session, cycle, CYCLE_OPTIMIZING, "continuous.run_started", changes=",".join(cycle.changes or []))


def _link_accepted(job_store: Any, session: Session, username: str, cycle: ContinuousCycleModel) -> bool:
    """Link the run a check already submitted before its worker died.

    The run is already paid for and uses the models recorded then, so it is
    linked as it is instead of searching models or checking funds again. When
    no run was accepted, a preflight may still have charged the check's
    budget, so the check keeps that budget and the monthly allowance counts it.

    Args:
        job_store: Job store.
        session: Open session that owns ``cycle``; a second connection would wait on its write lock.
        username: Plan owner.
        cycle: The cycle.

    Returns:
        ``True`` when the check had a run and is now optimizing.
    """
    accepted = job_store.find_job_by_idempotency_key(username, _run_key(cycle.id))
    if accepted is None:
        budget_key = (cycle.snapshot or {}).get("budget_key")
        if budget_key and cycle.execution_budget_id is None:
            cycle.execution_budget_id = session.scalar(
                select(ExecutionBudgetModel.id).where(
                    ExecutionBudgetModel.username == username, ExecutionBudgetModel.creation_key == budget_key
                )
            )
        return False
    job = job_store.get_job(accepted, include_payload=False)
    _record_started(session, cycle, accepted, job.get("execution_budget_id"))
    return True


def _start_record(session: Session, cycle: ContinuousCycleModel) -> ScheduleRunModel | None:
    """Load the record that counts a check as a start.

    Args:
        session: Open session that owns ``cycle``.
        cycle: The check, still open.

    Returns:
        The record of its lease, or of the click that no worker took yet, or ``None``.
    """
    if cycle.lease_token is None:
        return waiting_run(session, cycle.plan_id)
    return run_record(session, cycle.lease_token)


def _forget_start(session: Session, cycle: ContinuousCycleModel) -> None:
    """Count a check that never ran as no start, before its lease is released.

    Args:
        session: Open session that owns ``cycle``.
        cycle: The check.
    """
    record = _start_record(session, cycle)
    if record is not None:
        session.delete(record)


def process_cycle(
    job_store: Any,
    cycle_id: str,
    token: str,
    *,
    now: datetime | None = None,
    pick_model: ModelPicker = better_model,
) -> None:
    """Run one claimed check to its outcome: skip, refuse, fail or start a run.

    The plan stays locked from the first look at its state until the check is
    marked as started, so a run never starts after a customer's pause or
    delete. The run is submitted under an idempotency key derived from the
    cycle, so one check has at most one run and one budget.

    The wallet is read before the plan is locked (see ``_locked_check``). The
    funds gate only saves a useless submit: the submit reserves the money.

    Args:
        job_store: Job store.
        cycle_id: The claimed cycle.
        token: The claim's lease.
        now: Clock override for tests.
        pick_model: Finds a better model for one role.
    """
    now = now or datetime.now(UTC)
    engine = job_store.engine
    with Session(engine) as session:
        found = session.execute(
            select(ContinuousPlanModel.username, ContinuousCycleModel.execution_budget_id)
            .join(ContinuousPlanModel, ContinuousPlanModel.id == ContinuousCycleModel.plan_id)
            .where(ContinuousCycleModel.id == cycle_id)
        ).first()
    if found is None:
        return
    # A cycle that has its budget keeps it, so its gate below needs no funds.
    funds = StripeBillingService(engine=engine).spendable_cents(found[0]) if found[1] is None else 0
    with Session(engine) as session, session.begin():
        plan, cycle = _locked_check(session, cycle_id)
        if plan is None or cycle is None or cycle.status != CYCLE_CHECKING or cycle.lease_token != token:
            return
        if _link_accepted(job_store, session, plan.username, cycle):
            return
        if plan.status == PLAN_PAUSED and plan.pause_reason in (PAUSE_USER, PAUSE_FAILING) and not _by_hand(cycle):
            # The check never started, so a resume starts it for the first time.
            _forget_start(session, cycle)
            _finish_cycle(session, cycle, CYCLE_SKIPPED, "continuous.skip_paused")
            return
        busy = session.scalar(
            select(ContinuousCycleModel.status).where(
                ContinuousCycleModel.plan_id == plan.id,
                ContinuousCycleModel.id != cycle.id,
                ContinuousCycleModel.status.in_((CYCLE_OPTIMIZING, CYCLE_AWAITING_REVIEW))
                | ((ContinuousCycleModel.status == CYCLE_CHECKING) & (ContinuousCycleModel.slot < cycle.slot)),
            )
        )
        if busy is not None:
            code = "continuous.skip_review_pending" if busy == CYCLE_AWAITING_REVIEW else "continuous.skip_busy"
            _forget_start(session, cycle)
            _finish_cycle(session, cycle, CYCLE_SKIPPED, code)
            return
        try:
            incumbent = _incumbent(job_store, plan.incumbent_optimization_id)
        except KeyError:
            # Uncaught, the cycle would stay ``checking`` and hold back every later check.
            _finish_cycle(
                session, cycle, CYCLE_FAILED, "continuous.run_rejected", reason="the incumbent run was deleted"
            )
            return
        previous = cycle.snapshot or {}
        current_models = run_models(incumbent["payload"])
        blocked: list[str] = []
        if "new_models" in previous:
            # The try after ``budget.pending`` replays the first one, so its idempotency key meets the same request.
            new_models = previous["new_models"]
        else:
            new_models = find_better_models(job_store, plan, current_models, pick_model, blocked)
        if missing := sorted(role for role in new_models if not (current_models.get(role) or {}).get("name")):
            # Only a retry can name a role the incumbent lacks; uncaught, it would stay ``checking``.
            _finish_cycle(
                session,
                cycle,
                CYCLE_FAILED,
                "continuous.run_rejected",
                reason=f"the incumbent has no {', '.join(missing)}",
            )
            return
        old_models = previous.get("old_models") or {role: current_models[role]["name"] for role in new_models}
        cycle.changes = sorted(new_models)
        gate = None
        # A retry after ``budget.pending`` already holds this cycle's budget; gating it again
        # would demand a second full cycle budget of headroom and refuse a check that is covered.
        if cycle.execution_budget_id is None:
            if (
                plan.monthly_limit_cents is not None
                and plan.monthly_limit_cents - month_committed(session, plan, cycle.month) < plan.cycle_budget_cents
            ):
                gate = PAUSE_ALLOWANCE
            elif funds < plan.cycle_budget_cents:
                gate = PAUSE_FUNDS
        if plan.status == PLAN_PAUSED and plan.pause_reason in SYSTEM_PAUSES:
            plan.status, plan.pause_reason = PLAN_ACTIVE, None
        if not new_models and blocked:
            reason = f"the provider routing ignore list leaves no host for {', '.join(blocked)}"
            _finish_cycle(session, cycle, CYCLE_SKIPPED, "continuous.run_rejected", reason=reason)
            return
        if not new_models:
            _finish_cycle(session, cycle, CYCLE_SKIPPED, "continuous.skip_unchanged")
            return
        if held_out_fingerprint(incumbent["payload"]) is None:
            # Without the incumbent's own test cases the new run's score could never be compared,
            # so it would be paid for and never judged.
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.no_test_split")
            return
        if gate is not None:
            _finish_cycle(session, cycle, CYCLE_PAUSED, f"continuous.paused_{gate}")
            return
        started = session.scalars(
            select(ContinuousCycleModel.id).where(
                ContinuousCycleModel.plan_id == plan.id, ContinuousCycleModel.optimization_id.is_not(None)
            )
        ).all()
        try:
            payload = _cycle_payload(plan, incumbent, new_models, len(started) + 1)
        except ValidationError as error:
            # A model the run contract rejects fails this cycle instead of wedging the plan.
            reason = "; ".join(str(item.get("msg")) for item in error.errors())
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.run_rejected", reason=reason)
            return
        plan_username = plan.username
        cycle.snapshot = {
            "compared_against": plan.incumbent_optimization_id,
            "new_models": new_models,
            "old_models": old_models,
            # Kept before submitting, so a crash recovery finds a budget the preflight already charged.
            "budget_key": resolve_submission_replay_keys(
                payload, username=plan_username, workflow=_workflow(payload), supplied_key=_run_key(cycle_id)
            ).budget,
        }
        session.flush()
        if not start_lease(session, ContinuousCycleModel, cycle_id, token, CYCLE_LEASE, now):
            # Another try of this same claim already started; nothing may be submitted twice.
            return
    _submit_run(job_store, cycle_id, token, plan_username, payload)


def _workflow(payload: BlackboxRunRequest) -> str:
    """Name the submission workflow a check's request goes through.

    Args:
        payload: The check's request.

    Returns:
        The workflow its replay and budget keys are derived under.
    """
    return _BLACKBOX_WORKFLOW


def _submit_run(job_store: Any, cycle_id: str, token: str, username: str, payload: BlackboxRunRequest) -> None:
    """Submit a started check's run, then record what came of it.

    A run refused for a pending budget gives the start back and leaves the
    check claimed, so a later sweep replays the same key and budget. When the
    lease ran out meanwhile, another worker already closed the check as lost;
    the late result then only adds the run, or what the refusal cost.

    Args:
        job_store: Job store.
        cycle_id: The check.
        token: The lease under which the check started.
        username: Plan owner.
        payload: The run's request.
    """
    engine = job_store.engine
    refused: DomainError | None = None
    try:
        response = submit_repo_payload(
            payload,
            job_store=job_store,
            current_user=AuthenticatedUser(username, "user", ()),
            idempotency_key=_run_key(cycle_id),
            # Gilad kept the pre-SKY-925 rule for plan cycles: the cycle's
            # total caps its setup check as well as its run.
            setup_in_total=True,
        )
    except DomainError as error:
        refused = error
    if refused is None:
        optimization_id = response.optimization_id
        budget_id = job_store.get_job(optimization_id, include_payload=False).get("execution_budget_id")
    else:
        with Session(engine) as session:
            cycle = session.get(ContinuousCycleModel, cycle_id)
            budget_key = (cycle.snapshot or {}).get("budget_key") if cycle else None
        budget = BudgetService(engine=engine).find_by_creation_key(username, budget_key) if budget_key else None
        budget_id = budget.id if budget else None
        spent = _billed_cents(job_store, budget_id, username)
    with Session(engine) as session, session.begin():
        plan, cycle = _locked_check(session, cycle_id)
        if plan is None or cycle is None:
            # The owner deleted the plan; an accepted run stays as an ordinary run.
            return
        if refused is None:
            if cycle.optimization_id is None:
                _record_started(session, cycle, optimization_id, budget_id)
                logger.info("Continuous cycle %s started run %s", cycle_id, optimization_id)
            return
        # A refused preflight can bill the budget, and the monthly allowance must count it.
        cycle.execution_budget_id = budget_id
        cycle.spent_cents = spent
        if cycle.lease_token != token:
            return
        if refused.code == "budget.pending":
            # Setup usage is still being confirmed. The cycle keeps its lease, so a
            # later sweep replays this same key and budget instead of a new check
            # paying for setup again. This wait is not a crash, so it does
            # not count toward MAX_CHECK_ATTEMPTS.
            cycle.started_at = None
            cycle.detail_params = {**(cycle.detail_params or {}), "attempts": 0}
            return
        if refused.code in {"billing.insufficient_funds", "budget.insufficient"}:
            _finish_cycle(session, cycle, CYCLE_PAUSED, "continuous.paused_funds")
        else:
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.run_rejected", reason=str(refused.detail))


def _mark_tried(plan: ContinuousPlanModel, incumbent_id: str | None, new_models: dict[str, Any]) -> None:
    """Record that a check compared its models against the current version.

    Args:
        plan: The plan.
        incumbent_id: The version the check compared against.
        new_models: The models the check's run used, by role.
    """
    tried = tried_models(plan) if incumbent_id == plan.incumbent_optimization_id else []
    for role, model in new_models.items():
        if f"{role}:{model['name']}" not in tried:
            tried.append(f"{role}:{model['name']}")
    plan.baseline_snapshot = {"incumbent": incumbent_id, "tried_models": tried}


def review_cycle(job_store: Any, cycle_id: str) -> None:
    """Judge a finished cycle run against the incumbent's saved test score.

    The scores compare only when both runs held out the very same test cases.
    A candidate is kept for review when its run succeeded on held-out test
    cases and scored at least ``WIN_MARGIN`` better: higher, or lower for a
    ``[metric] direction = "minimize"`` run (SKY-750). Anything else leaves the
    incumbent in place. Only a real comparison marks the run's models as
    tried, so a run that failed (a provider outage) or could not be compared
    tries the same models again on the next check.

    The run and its cost are read before the plan is locked (see
    ``_locked_check``). Both are final: a cycle keeps its run and budget, and
    only an ended run is judged.

    Args:
        job_store: Job store.
        cycle_id: A cycle in ``optimizing``.
    """
    with Session(job_store.engine) as session:
        found = session.execute(
            select(
                ContinuousPlanModel.username,
                ContinuousCycleModel.optimization_id,
                ContinuousCycleModel.execution_budget_id,
            )
            .join(ContinuousPlanModel, ContinuousPlanModel.id == ContinuousCycleModel.plan_id)
            .where(ContinuousCycleModel.id == cycle_id, ContinuousCycleModel.status == CYCLE_OPTIMIZING)
        ).first()
    if found is None or found[1] is None:
        return
    username, optimization_id, budget_id = found
    try:
        job = job_store.get_job(optimization_id, include_payload=True)
    except KeyError:
        job = None
    if job is not None and job["status"] not in _TERMINAL_JOB:
        return
    spent = _billed_cents(job_store, budget_id, username) if job is not None else None
    with Session(job_store.engine) as session, session.begin():
        plan, cycle = _locked_check(session, cycle_id)
        if plan is None or cycle is None or cycle.status != CYCLE_OPTIMIZING:
            return
        if job is None:
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.run_failed", reason="missing")
            return
        cycle.spent_cents = spent
        plan.updated_at = datetime.now(UTC)
        if job["status"] != OptimizationStatus.success.value:
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.run_failed", reason=job["status"])
            return
        snapshot = cycle.snapshot or {}
        incumbent_id = snapshot.get("compared_against") or plan.incumbent_optimization_id
        try:
            incumbent = job_store.get_job(incumbent_id, include_payload=True)
        except KeyError:
            incumbent = None
        result = job.get("result") or {}
        best = result.get("best_score")
        current = (incumbent.get("result") or {}).get("best_score") if incumbent else None
        cycle.incumbent_score, cycle.candidate_score = current, best
        fingerprint = held_out_fingerprint(job.get("payload"))
        if (
            best is None
            or current is None
            or fingerprint is None
            or fingerprint != held_out_fingerprint(incumbent.get("payload"))
        ):
            _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.review_unscored")
            return
        _mark_tried(plan, incumbent_id, snapshot.get("new_models") or {})
        split = result.get("split_counts") or {}
        if not (split.get("test") and split.get("held_out")):
            # Without separate test cases the split that picked the candidate would also judge it.
            _finish_cycle(session, cycle, CYCLE_REGRESSED, "continuous.review_not_held_out")
        elif (gain := current - best if result.get("direction") == MINIMIZE else best - current) <= 0:
            _finish_cycle(session, cycle, CYCLE_REGRESSED, "continuous.review_regressed")
        # Rounded, so a gain of exactly the margin (0.56 to 0.57) is not lost to float error.
        elif round(gain, 9) < WIN_MARGIN:
            _finish_cycle(session, cycle, CYCLE_REGRESSED, "continuous.review_within_margin")
        else:
            _finish_cycle(session, cycle, CYCLE_AWAITING_REVIEW, "continuous.review_ready")


def plan_rule(plan: ContinuousPlanModel) -> ScheduleRule:
    """Read a plan's schedule rule, including plans saved as ``daily``/``weekly``.

    Args:
        plan: The plan.

    Returns:
        The plan's rule.
    """
    return ScheduleRule.model_validate(plan.schedule_rule) if plan.schedule_rule else legacy_rule(plan.schedule)


def plan_anchor(plan: ContinuousPlanModel) -> datetime | None:
    """Return when the plan's intervals start counting: its last schedule change, else its creation.

    Args:
        plan: The plan.

    Returns:
        The anchor time, or ``None`` for an unsaved plan with neither.
    """
    stored = (plan.schedule_rule or {}).get("anchor")
    if isinstance(stored, str):
        return as_utc(datetime.fromisoformat(stored))
    return as_utc(plan.created_at) if plan.created_at else None


def next_check_after(plan: ContinuousPlanModel, after: datetime) -> datetime | None:
    """Return the plan's first scheduled check strictly after ``after``.

    Args:
        plan: The plan.
        after: Reference time.

    Returns:
        The next check time in UTC, or ``None`` when the rule has no later one.
    """
    found = next_runs(plan_rule(plan), after, anchor=plan_anchor(plan) or after)
    return found[0] if found else None


def run_check_now(session: Session, plan: ContinuousPlanModel, now: datetime) -> None:
    """Queue one check at the customer's request; the plan's state and times stay as they are.

    The next sweep takes the check over like any check that waits for a worker.

    Args:
        session: Open session with the plan locked.
        plan: The plan.
        now: Current time.

    Raises:
        DomainError: 409 when the plan never started or something of it is still open; 429 at the hourly limit.
    """
    if plan.status == PLAN_ENDED and plan.pause_reason not in ONE_TIME_ENDS:
        raise DomainError("continuous.not_eligible", status=409)
    still_open = select(ContinuousCycleModel.id).where(
        ContinuousCycleModel.plan_id == plan.id,
        ContinuousCycleModel.status.in_((CYCLE_CHECKING, CYCLE_OPTIMIZING, CYCLE_AWAITING_REVIEW)),
    )
    if plan.status == PLAN_WAITING or session.scalar(still_open.limit(1)) is not None:
        raise DomainError("continuous.run_busy", status=409)
    if not count_manual(session, plan.username, plan.id, TRIGGER_MANUAL, now):
        raise DomainError("continuous.hour_limit", status=429)
    session.add(
        ContinuousCycleModel(
            plan_id=plan.id,
            slot=now.isoformat(),
            month=month_key(now),
            status=CYCLE_CHECKING,
            detail_params={"by_hand": True, "attempts": 0},
            lease_until=now,
        )
    )


def drop_run_now(session: Session, plan: ContinuousPlanModel) -> None:
    """Close a check that the customer queued and then paused before it started.

    Args:
        session: Open session with the plan locked.
        plan: The plan.
    """
    waiting = select(ContinuousCycleModel).where(
        ContinuousCycleModel.plan_id == plan.id,
        ContinuousCycleModel.status == CYCLE_CHECKING,
        ContinuousCycleModel.started_at.is_(None),
    )
    for cycle in session.scalars(waiting.with_for_update()).all():
        if _by_hand(cycle):
            _forget_start(session, cycle)
            _finish_cycle(session, cycle, CYCLE_SKIPPED, "continuous.skip_paused")


def settle_waiting(plan: ContinuousPlanModel, job_status: str | None, now: datetime, *, held_out: bool = True) -> None:
    """Start a waiting plan once its first run succeeded, or end it once that run ended otherwise.

    An ended plan is kept, with the run's outcome as its reason, so the owner
    sees why the schedule never started; they delete it from the run page.

    Args:
        plan: A plan, in any state.
        job_status: Status of the plan's source run, or ``None`` when the run is gone.
        now: Current time.
        held_out: Whether the source run kept test cases apart; without them the plan ends.
    """
    if plan.status != PLAN_WAITING:
        return
    if job_status == OptimizationStatus.success.value and not held_out:
        plan.status = PLAN_ENDED
        plan.pause_reason = END_NO_TEST_SPLIT
        plan.next_check_at = None
        plan.updated_at = now
    elif job_status == OptimizationStatus.success.value:
        plan.status = PLAN_ACTIVE
        # A one-time plan whose time passed during its first run gets that check now.
        plan.next_check_at = next_check_after(plan, now) or now
        plan.updated_at = now
    elif job_status is None or job_status in _TERMINAL_JOB:
        plan.status = PLAN_ENDED
        plan.pause_reason = job_status or "missing"
        plan.next_check_at = None
        plan.updated_at = now


def _settle_waiting_plans(job_store: Any, now: datetime) -> None:
    """Start or end every waiting plan whose first run finished.

    Args:
        job_store: Job store.
        now: Current time.
    """
    with Session(job_store.engine) as session:
        waiting = select(ContinuousPlanModel).where(ContinuousPlanModel.status == PLAN_WAITING)
        for plan in session.scalars(waiting.order_by(ContinuousPlanModel.id).with_for_update()):
            try:
                job = job_store.get_job(plan.source_optimization_id, include_payload=True)
            except KeyError:
                settle_waiting(plan, None, now)
                continue
            settle_waiting(plan, job["status"], now, held_out=has_held_out(job))
        session.commit()


def _is_queued(cycle: ContinuousCycleModel) -> bool:
    """Tell whether the customer queued a check that no worker took yet; a due check serves both.

    Args:
        cycle: An open check.

    Returns:
        ``False`` once a worker has it.
    """
    return _by_hand(cycle) and cycle.status == CYCLE_CHECKING and cycle.lease_token is None


def _is_given_up(cycle: ContinuousCycleModel) -> bool:
    """Tell whether a check that lost its worker is closed or linked to its run, not tried again.

    Args:
        cycle: A check that no worker holds any more.

    Returns:
        ``True`` when it may be paid already, or was tried too often.
    """
    attempts = int((cycle.detail_params or {}).get("attempts", 1))
    return cycle.started_at is not None or attempts >= MAX_CHECK_ATTEMPTS


def _busy_code(others: list[ContinuousCycleModel], now: datetime) -> str | None:
    """Tell why a due check starts nothing because of the other open checks of its plan.

    Args:
        others: Those checks, without a queued one.
        now: Current time.

    Returns:
        I18n key of the reason, or ``None`` when no check goes on. A check that lost its worker goes on only
        when this sweep tries it again.
    """
    if any(cycle.status == CYCLE_AWAITING_REVIEW for cycle in others):
        return "continuous.skip_review_pending"
    for cycle in others:
        held = cycle.lease_until is not None and as_utc(cycle.lease_until) > now
        if cycle.status == CYCLE_OPTIMIZING or held or not _is_given_up(cycle):
            return "continuous.skip_busy"
    return None


def _run_undecided(session: Session, others: list[ContinuousCycleModel], now: datetime) -> bool:
    """Tell whether an open check has a run that lost its worker and whose recovery is not settled yet.

    Recovery resumes such a run or ends it, at the latest after ``ORPHANED_USAGE_WAIT`` without progress.
    Until then nobody knows whether a time that came was skipped or missed.

    Args:
        session: Open session with the plan locked.
        others: The plan's open checks, without a queued one.
        now: Current time.

    Returns:
        ``True`` when a later sweep must decide about the time.
    """
    ids = [cycle.optimization_id for cycle in others if cycle.status == CYCLE_OPTIMIZING]
    lost = and_(
        JobModel.status.in_((OptimizationStatus.running.value, OptimizationStatus.validating.value)),
        or_(JobModel.lease_expires_at.is_(None), JobModel.lease_expires_at <= now),
    )
    # A run can also end after this sweep reviewed the open checks; the next sweep closes its check.
    undecided = select(JobModel.optimization_id).where(
        JobModel.optimization_id.in_(ids), or_(lost, JobModel.status.in_(_TERMINAL_JOB))
    )
    return session.scalar(undecided.limit(1)) is not None


def _passed_during(session: Session, plan: ContinuousPlanModel, due: datetime) -> tuple[str, datetime] | None:
    """Find the earlier check, closed by now, that still went on at a due time, so that the time is skipped.

    Args:
        session: Open session with the plan locked.
        plan: The due plan.
        due: The time that came.

    Returns:
        I18n key of the reason and the end of that check, or ``None`` when the time counts. A one-time plan
        has no later time, so its time always counts.
    """
    if plan_rule(plan).frequency == "once":
        return None
    seen = (
        select(func.max(ProgressEventModel.timestamp))
        .where(ProgressEventModel.optimization_id == JobModel.optimization_id)
        .scalar_subquery()
    )
    closed = (
        select(
            ContinuousCycleModel,
            JobModel.completed_at,
            JobModel.stop_reason,
            JobModel.terminal_evidence,
            JobModel.started_at,
            seen,
        )
        .outerjoin(JobModel, JobModel.optimization_id == ContinuousCycleModel.optimization_id)
        .where(
            ContinuousCycleModel.plan_id == plan.id,
            ContinuousCycleModel.status.not_in((CYCLE_CHECKING, CYCLE_OPTIMIZING, CYCLE_AWAITING_REVIEW)),
            ContinuousCycleModel.updated_at >= due,
        )
    )
    ends = []
    for cycle, completed_at, stop_reason, evidence, started_at, seen_at in session.execute(closed):
        if cycle.detail_code in _NOT_CHECKED:
            continue
        # A live run that used its whole budget has the same stop reason, but not the mark.
        unfunded = stop_reason == "budget_reached" and (evidence or {}).get(ENDED_WHILE_INTERRUPTED)
        if stop_reason == "interrupted" or unfunded:
            # The service went away during the run, and ended it when it came back.
            completed_at = seen_at or started_at or completed_at
        reviewed = cycle.status in (CYCLE_APPROVED, CYCLE_REJECTED)
        # A sweep closes a check up to a minute after its run ended.
        ended = cycle.updated_at if reviewed or completed_at is None else completed_at
        if came_during(due, ended):
            ends.append((as_utc(ended), "continuous.skip_review_pending" if reviewed else "continuous.skip_busy"))
    if not ends:
        return None
    last, code = max(ends)
    return code, last


def _claim_due(engine: Any, now: datetime) -> list[tuple[str, str]]:
    """Claim every due check exactly once.

    The plan is written with a compare on ``next_check_at`` and the cycle is
    inserted under the unique ``(plan_id, slot)`` pair in the same
    transaction, so a second worker or an overlapping sweep claims nothing.
    The next check is the rule's first time after now, so checks missed while
    the service was down collapse into this one; when all of them are older
    than seven days, none runs. A time that came during an earlier check is
    skipped, also when that check ended before this sweep. While the run of
    that check waits for its recovery, the plan stays due. Outside local mode
    a check over the account's hourly limit waits until the hour has room.

    Args:
        engine: Database engine.
        now: Current time.

    Returns:
        Id and lease of each cycle this call claimed.
    """
    query = select(ContinuousPlanModel.id, ContinuousPlanModel.next_check_at).where(
        ContinuousPlanModel.next_check_at.is_not(None),
        ContinuousPlanModel.next_check_at <= now,
    )
    with Session(engine) as session:
        due = session.execute(query.order_by(ContinuousPlanModel.next_check_at, ContinuousPlanModel.id)).all()
    claimed = []
    for plan_id, slot_at in due:
        try:
            with Session(engine) as session, session.begin():
                same_slot = ContinuousPlanModel.next_check_at == slot_at
                # Locks the plan before the account; a second worker waits here and then finds another time.
                if not write_if(session, ContinuousPlanModel, plan_id, same_slot, updated_at=now):
                    continue
                plan = session.get_one(ContinuousPlanModel, plan_id)
                if missed_too_long(slot_at, partial(next_check_after, plan), now):
                    skipped = "continuous.skip_missed", now
                else:
                    skipped = _passed_during(session, plan, slot_at)
                open_checks = select(ContinuousCycleModel).where(
                    ContinuousCycleModel.plan_id == plan_id,
                    ContinuousCycleModel.status.in_((CYCLE_CHECKING, CYCLE_OPTIMIZING, CYCLE_AWAITING_REVIEW)),
                )
                queued, others = [], []
                for cycle in session.scalars(open_checks.with_for_update()):
                    (queued if _is_queued(cycle) else others).append(cycle)
                if not skipped and others:
                    works = any(cycle.status != CYCLE_AWAITING_REVIEW for cycle in others)
                    if works and plan_rule(plan).frequency == "once":
                        # It has no later time, so it waits for the end of the other check.
                        continue
                    if _run_undecided(session, others, now):
                        continue
                    # Skipped here, before the hour is counted: it takes no place that another plan can use.
                    code = _busy_code(others, now)
                    skipped = (code, now) if code else None
                lock_account(session, plan.username)
                room = None if skipped else next_room(session, plan.username, now)
                if room is not None:
                    plan.next_check_at = room
                    continue
                if not skipped:
                    for cycle in queued:
                        session.delete(cycle)
                    # The due check may take the same slot, and new rows are written before old ones go.
                    session.flush()
                # A one-time plan has no later time; the outcome of its check ends it.
                plan.next_check_at = next_check_after(plan, skipped[1] if skipped else now)
                cycle = ContinuousCycleModel(
                    plan_id=plan_id,
                    slot=as_utc(slot_at).isoformat(),
                    month=month_key(now),
                    status=CYCLE_CHECKING,
                )
                session.add(cycle)
                if skipped:
                    _finish_cycle(session, cycle, CYCLE_SKIPPED, skipped[0])
                    continue
                lease = new_lease(CYCLE_LEASE, now)
                cycle.lease_token, cycle.lease_until = lease["lease_token"], lease["lease_until"]
                record = waiting_run(session, plan_id)
                if record is None:
                    record = record_run(session, plan.username, plan_id, TRIGGER_SCHEDULE, now)
                # One check serves the customer's click and the time that came; the hour counts from its start.
                record.trigger, record.created_at, record.token = TRIGGER_SCHEDULE, now, lease["lease_token"]
                session.flush()
                claimed.append((cycle.id, lease["lease_token"]))
        except IntegrityError:
            continue
    return claimed


def _reclaim_stale(job_store: Any, now: datetime) -> list[tuple[str, str]]:
    """Take over checks whose worker died before recording an outcome.

    A check that never started a run costs nothing, so it is tried again. A
    started one may be paid already: it is linked to the run it submitted, or
    closed as failed, and never submitted again. A check that lost its worker
    ``MAX_CHECK_ATTEMPTS`` times is closed the same way, so one check that
    always crashes cannot hold back the plan's later checks forever. A closed
    check keeps any budget a preflight charged, so the allowance counts it.

    Args:
        job_store: Job store.
        now: Current time.

    Returns:
        Id and lease of each cycle this call took over to try again.
    """
    engine = job_store.engine
    with Session(engine) as session:
        stale = session.scalars(
            select(ContinuousCycleModel.id).where(
                ContinuousCycleModel.status == CYCLE_CHECKING,
                ContinuousCycleModel.lease_until <= now,
            )
        ).all()
    taken = []
    for cycle_id in stale:
        with Session(engine) as session, session.begin():
            plan, cycle = _locked_check(session, cycle_id)
            if cycle is None:
                continue
            given_up, first_try = _is_given_up(cycle), _is_queued(cycle)
            record = _start_record(session, cycle)
            token = take_lease(
                session,
                ContinuousCycleModel,
                cycle_id,
                cycle.lease_token,
                CYCLE_LEASE,
                now,
                ContinuousCycleModel.status == CYCLE_CHECKING,
                # A check claimed before leases had tokens is told apart by its time only.
                ContinuousCycleModel.lease_until <= now,
            )
            if token is None:
                continue
            if record is not None:
                record.token = token
            session.refresh(cycle)
            attempts = int((cycle.detail_params or {}).get("attempts", 1)) + 1
            if plan is None:
                _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.check_stuck", attempts=attempts - 1)
            elif given_up:
                if not _link_accepted(job_store, session, plan.username, cycle):
                    _finish_cycle(session, cycle, CYCLE_FAILED, "continuous.check_stuck", attempts=attempts - 1)
            else:
                cycle.detail_params = {**(cycle.detail_params or {}), "attempts": attempts}
                if record is not None and not first_try:
                    # Its run starts now, so the hourly limit counts it in this hour. A click that waited keeps its time.
                    record.created_at = now
                taken.append((cycle_id, token))
    return taken


def run_due_checks(
    job_store: Any,
    *,
    now: datetime | None = None,
    pick_model: ModelPicker = better_model,
) -> list[str]:
    """Review finished cycle runs, then run every due or abandoned check once.

    Args:
        job_store: Job store.
        now: Clock override for tests.
        pick_model: Finds a better model for one role.

    Returns:
        Ids of the cycles this pass checked.
    """
    now = now or datetime.now(UTC)
    engine = job_store.engine
    with Session(engine) as session:
        optimizing = session.scalars(
            select(ContinuousCycleModel.id).where(ContinuousCycleModel.status == CYCLE_OPTIMIZING)
        ).all()
    for cycle_id in optimizing:
        review_cycle(job_store, cycle_id)
    _settle_waiting_plans(job_store, now)
    # Due checks first: each one also serves a check that the customer queued.
    checked = _claim_due(engine, now) + _reclaim_stale(job_store, now)
    for cycle_id, token in checked:
        try:
            process_cycle(job_store, cycle_id, token, now=now, pick_model=pick_model)
        except Exception:
            # The lease runs out and a later sweep tries again, or closes the check when its run may have started.
            logger.exception("Continuous cycle %s failed", cycle_id)
    return [cycle_id for cycle_id, _ in checked]


class ContinuousSweeper:
    """Run :func:`run_due_checks` on a timer on one replica at a time."""

    def __init__(self, job_store: Any, interval_seconds: float = SWEEP_INTERVAL_SECONDS) -> None:
        """Bind the sweeper to its store.

        Args:
            job_store: Job store.
            interval_seconds: Seconds between sweeps.
        """
        self._job_store = job_store
        self._interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background sweep loop."""
        self._thread = threading.Thread(target=self._run, name="continuous-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweep loop."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def sweep_once(self) -> None:
        """Run one pass when this replica holds the sweep lock."""
        try:
            with advisory_lock(self._job_store.engine, CONTINUOUS_SWEEP_LOCK_KEY) as leader:
                if leader:
                    run_due_checks(self._job_store)
        except Exception:
            logger.warning("Continuous sweep failed", exc_info=True)

    def _run(self) -> None:
        """Sweep until stopped."""
        while not self._stop_event.wait(self._interval_seconds):
            self.sweep_once()


def start_continuous_sweeper(job_store: Any) -> ContinuousSweeper | None:
    """Start the continuous-optimization sweeper when the store has a database.

    Args:
        job_store: Job store.

    Returns:
        The started sweeper, or ``None`` for a store without an engine.
    """
    if getattr(job_store, "engine", None) is None:
        return None
    sweeper = ContinuousSweeper(job_store)
    sweeper.start()
    return sweeper
