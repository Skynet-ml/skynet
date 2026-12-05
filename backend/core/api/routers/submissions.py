"""Routes for submitting optimization jobs. [PUBLIC DEV API]

``POST /optimize`` — refuses new DSPy program runs with a 410: runs optimize
repositories (SKY-316).
``POST /blackbox/run`` — one optimization of a GitHub repository.
``GET /optimizers`` — the optimizers that fit a setup, with availability.
``GET /blackbox/engines`` — the engine catalog with per-deployment availability.

Migration f3a9c2d81b56 deletes the stored grid-search and DSPy runs (SKY-656).
Stored black-box repository runs stay readable.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, NoReturn, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Header
from sqlalchemy import exists, update
from sqlalchemy.orm import Session

from ...billing import (
    ProviderKeyVault,
    StripeBillingService,
    byok_provider_for_litellm,
    cost_ceiling_budget,
)
from ...billing.budget_amounts import CENT_SCALE, MAX_CENTS
from ...billing.budgets import BudgetError, BudgetService
from ...billing.byok_bridge import byok_upstream_routable
from ...billing.byok_upstreams import UPSTREAMS, byok_model_prefix, resolve_upstream, validate_byok_novelty
from ...billing.byok_vault import ProviderKeyView, account_byok_only, safe_connection_params
from ...billing.host_agent import priced_host_slug
from ...billing.model_gateway import SHINKA_EMBEDDING_MODEL
from ...billing.openrouter_prices import TokenPrices
from ...billing.operation_pricing import UnpricedOperationError
from ...billing.pricing import list_token_prices, save_run_prices
from ...billing.protected_credentials import ProtectedCredentialVault, protect_execution_credentials
from ...config import settings
from ...constants import (
    COMPOSITION_SINGLE,
    OPTIMIZATION_TYPE_BLACKBOX,
    PAYLOAD_OVERVIEW_COMPOSITION,
    PAYLOAD_OVERVIEW_DATASET_ROWS,
    PAYLOAD_OVERVIEW_DESCRIPTION,
    PAYLOAD_OVERVIEW_ESTIMATED_HIGH,
    PAYLOAD_OVERVIEW_ESTIMATED_LOW,
    PAYLOAD_OVERVIEW_IS_PRIVATE,
    PAYLOAD_OVERVIEW_MAX_COST_CENTS,
    PAYLOAD_OVERVIEW_MODEL_NAME,
    PAYLOAD_OVERVIEW_MODEL_SETTINGS,
    PAYLOAD_OVERVIEW_MODULE_NAME,
    PAYLOAD_OVERVIEW_NAME,
    PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE,
    PAYLOAD_OVERVIEW_OPTIMIZER_NAME,
    PAYLOAD_OVERVIEW_REFLECTION_MODEL,
    PAYLOAD_OVERVIEW_SEED,
    PAYLOAD_OVERVIEW_SOURCE_DATASET_ID,
    PAYLOAD_OVERVIEW_TOKEN_SOURCE,
    PAYLOAD_OVERVIEW_TOKEN_SOURCES_BY_MODEL,
    PAYLOAD_OVERVIEW_USERNAME,
    TOKEN_SOURCE_BYOK,
    TOKEN_SOURCE_MANAGED,
    TOKEN_SOURCE_SUBSCRIPTION,
)
from ...exceptions import ServiceError
from ...i18n_keys import I18nKey
from ...local.cli_catalog import current_cli_slug, parse_subscription_model_id
from ...local.picked_folders import is_picked
from ...models import (
    FEEDBACK_OPTIMIZERS,
    BlackboxEngineCatalogResponse,
    BlackboxRunRequest,
    DataMode,
    OptimizationStatus,
    OptimizationSubmissionResponse,
    OptimizerCatalogResponse,
    OptimizerChoice,
    OptimizerOption,
    optimizer_family,
    optimizers_for,
)
from ...models.blackbox import (
    BLACKBOX_ITERATION_LIMIT_ENGINES,
    BLACKBOX_MODULE_NAME,
    BLACKBOX_STRATEGY_AUTO,
    BLACKBOX_TARGET_REPO,
    LOCAL_REPO_PROVIDER,
)
from ...models.common import ModelConfig, OptimizationType
from ...models.unified import METRIC_SIGNATURE, RUN_ENTRY
from ...sandbox.bridge import default_provider
from ...service_gateway.agents.folder_workspace import close_workspace
from ...service_gateway.optimization.blackbox.loop_tools import HARNESS_STEP_ENGINES
from ...service_gateway.optimization.blackbox.service import engine_catalog, validate_blackbox_payload
from ...service_gateway.optimization.blackbox.upstream import AUTO_ENGINES
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import AgentConversationModel, JobModel
from ...storage.preflights import PreflightStore, setup_seed
from ...storage.usage import json_byte_size
from ...worker.engine import get_worker
from ..agent_engine import fill_proposer_host_cli
from ..auth import AuthenticatedUser, get_authenticated_user
from ..dataset_access import require_role
from ..errors import DomainError
from ..model_billing import enforce_local_mode_sources, normalize_model_token_sources
from ..preflight_execution import BALANCE_FIELD, BUDGET_CHECK_KEY, WizardPreflightRequest, run_preflight
from ..rate_limit import enforce_submission_rate
from ..sharing_access import ShareRole
from ..submission_idempotency import resolve_submission_replay_keys
from ._helpers import (
    enforce_job_quota,
    enforce_storage_quota,
    stable_seed,
    strip_api_key,
)
from .execution_budgets import budget_http_error, require_funded_lease, require_one_lease
from .setup_billing import bills_setup_from_wallet

logger = logging.getLogger(__name__)

# Repository runs keep the legacy black-box family, which the preflight and
# worker still read.
_BLACKBOX_WORKFLOW = "anything"


class SubmissionInProgressError(DomainError):
    """Report that another attempt is still running this submission's setup check.

    The code stays ``budget.pending`` so a continuous cycle keeps replaying the
    same key.
    """

    def __init__(self) -> None:
        """Build the in-progress refusal."""
        super().__init__("budget.pending", status=409)


def _snapshot_run_prices(payload, job_store, model_configs: list[ModelConfig]) -> dict[str, TokenPrices]:
    """Read the list prices of a local run's subscription models at submit.

    The run's meter reads this snapshot, so it needs no network during the
    run and the prices do not move under a running budget (SKY-1144).

    Args:
        payload: The repository request. With an attached budget, that
            budget sets the limit; otherwise ``max_cost_cents`` ``None``
            means no limit.
        job_store: Storage whose engine owns the attached budget.
        model_configs: Executable configs with normalized per-model sources.

    Returns:
        The list prices of each priced subscription model, and of the model
        that host proposer turns bill, keyed by the slug its CLI runs. Empty
        outside local mode.

    Raises:
        DomainError: 422 ``budget.model_price_unknown`` naming the model, when
            a capped run uses a subscription model, or a host proposer model,
            with no known price. An uncapped run is never refused.
    """
    if not settings.local_mode:
        return {}
    slugs: list[str] = []
    for config in model_configs:
        if config.token_source != TOKEN_SOURCE_SUBSCRIPTION or config.cli_provider is None:
            continue
        # The same CLI and slug that the run's subscription route reads.
        name = config.name.strip("/").removeprefix("openrouter/")
        cli, slug = parse_subscription_model_id(name) or (config.cli_provider, name)
        slug = current_cli_slug(cli, slug) or slug
        if slug not in slugs:
            slugs.append(slug)
    host_cli = getattr(getattr(payload, "proposer", None), "host_cli", None)
    if host_cli is not None:
        # Host turns bill this slug, which can be the CLI's default when the CLI does not know the reflection model.
        slug = priced_host_slug(host_cli, payload.reflection_model_settings.normalized_identifier())
        if slug not in slugs:
            slugs.append(slug)
    if not slugs:
        return {}
    capped = _run_is_capped(payload, job_store)
    prices = list_token_prices(slugs, retry=capped)
    missing = next((slug for slug in slugs if slug not in prices), None)
    if capped and missing is not None:
        raise DomainError(I18nKey.BUDGET_MODEL_PRICE_UNKNOWN, status=422, model=missing)
    return prices


def run_budget_uncapped(max_cost_cents: int | None) -> bool:
    """Tell whether a new run budget has no limit.

    Only a local run may go without a limit, and only when it asks for none
    (SKY-1144). Every path that creates a run budget uses this rule, so a
    budget that a preflight made and a submit reuses has the same flag.

    Args:
        max_cost_cents: The request's limit, or ``None`` for no limit.

    Returns:
        True for a local run with no ``max_cost_cents``.
    """
    return settings.local_mode and max_cost_cents is None


def takes_no_lease(reflection_source: str | None, run_source: str | None) -> bool:
    """Tell whether a run's loop takes no lease, so the limit needs no room for one.

    The loop resolves the reflection model's source the same way: its own source, else the run's
    (``loop_host``). A local subscription run settles each call on its budget at list price, with no
    lease and no wallet money, so a limit under one lease is valid for it (SKY-1144).

    Args:
        reflection_source: The reflection model config's own ``token_source``, or ``None``.
        run_source: The run's ``token_source``.

    Returns:
        True for a local-mode run whose reflection model is a subscription model.
    """
    return settings.local_mode and (reflection_source or run_source) == TOKEN_SOURCE_SUBSCRIPTION


def _run_is_capped(payload, job_store) -> bool:
    """Tell whether a run has a spending limit.

    An attached budget's own flag decides, because the wizard's "no limit"
    budget can arrive with a ``max_cost_cents`` from the form.

    Args:
        payload: The repository request.
        job_store: Storage whose engine owns the attached budget.

    Returns:
        False for an uncapped budget, or for no budget and no ``max_cost_cents``.
    """
    if payload.execution_budget_id is None:
        return payload.max_cost_cents is not None
    try:
        budget = BudgetService(engine=job_store.engine).get(payload.execution_budget_id, payload.username)
    except BudgetError as error:
        raise budget_http_error(error) from error
    return not budget.uncapped


def _ensure_api_budget(
    payload,
    job_store,
    workflow: str,
    budget_creation_key: str | None,
    user: AuthenticatedUser,
    *,
    from_balance: bool = False,
    setup_in_total: bool = False,
) -> None:
    """Give older API requests the same durable setup and run authority as the wizard.

    Args:
        payload: Materialized typed request, optionally lacking modern budget fields.
        job_store: Authoritative wallet and job database.
        workflow: Request family used for setup evidence.
        budget_creation_key: Stable account-scoped identity for budget creation.
        user: Authenticated submitter.
        from_balance: Whether the account balance, not the user's own limit,
            set the request's limit.
        setup_in_total: Whether a new budget counts setup against its limit,
            as a continuous-plan cycle needs (SKY-925). When False, the
            owner's setup billing setting decides.
    """
    if payload.execution_budget_id is not None:
        return
    engine = getattr(job_store, "engine", None)
    if engine is None or budget_creation_key is None:
        raise DomainError("budget.invalid", status=503)
    service = BudgetService(engine=engine)
    try:
        # A retry reuses the original approved total: the balance it would be
        # recomputed from moves once the first attempt's check reserves spend.
        budget = service.find_by_creation_key(user.username, budget_creation_key)
        # The account's choice applies only to a new budget; a replay keeps its stored flag.
        counts_setup = budget is None and (setup_in_total or not bills_setup_from_wallet(engine, user.username))
        if budget is None and settings.local_mode:
            # Local mode charges no wallet, so it needs no balance check. The
            # limit counts the run's calls at API list price and stops the run
            # there; no limit means an uncapped budget (SKY-1144).
            total = payload.max_cost_cents or max(1, min(settings.local_grant_cents, MAX_CENTS))
            budget = service.create(
                user.username,
                total,
                idempotency_key=budget_creation_key,
                uncapped=run_budget_uncapped(payload.max_cost_cents),
                setup_in_total=counts_setup,
            )
        elif budget is None:
            spendable = _enforce_balance(job_store, user.username, payload.token_source)
            total = payload.max_cost_cents
            if total is None:
                total = cost_ceiling_budget(spendable or 0, payload.token_source)
            require_funded_lease(total, spendable, from_balance=from_balance)
            budget = service.create(
                user.username, total, idempotency_key=budget_creation_key, setup_in_total=counts_setup
            )
    except BudgetError as error:
        raise budget_http_error(error) from error
    payload.execution_budget_id = budget.id
    payload.execution_budget_revision = budget.revision
    payload.max_cost_cents = budget.total_cents
    if payload.seed is None:
        payload.seed = setup_seed(budget.id)
    checked = run_preflight(
        WizardPreflightRequest(
            scope="execution",
            workflow=workflow,
            payload=payload.model_dump(mode="json", by_alias=True),
            execution_budget_id=budget.id,
            execution_budget_revision=budget.revision,
        ),
        user,
        job_store,
    )
    if checked.pending_reason is not None and checked.pending_reason.category == "setup_incomplete":
        # Only an attempt that still holds the claim reads as incomplete:
        # a same-key retry reached a check another request is running.
        raise SubmissionInProgressError()
    budget_stops = (
        [check for check in checked.checks if check.key == BUDGET_CHECK_KEY and check.status == "failed"]
        if checked.status == "failed"
        else []
    )
    if budget_stops:
        # Setup bills the account balance only (SKY-925), so a budget stop in setup names the
        # balance rather than the optimizer, the columns or a limit that a higher value could not
        # fix. The limit of a setup_in_total budget (continuous-plan cycles, or accounts that turn
        # off wallet setup billing) still bounds setup, so its stop names the limit, unless the
        # balance set that limit (SKY-923).
        if budget.setup_in_total and not from_balance and any(check.field != BALANCE_FIELD for check in budget_stops):
            raise DomainError("budget.below_minimum", status=409)
        raise DomainError("budget.insufficient", status=402)
    if checked.status == "pending":
        raise DomainError("budget.pending", status=409)
    if checked.status != "succeeded":
        # The client words each code in its own locale. An uncoded failure keeps
        # its English text under a generic code, so the list never hides the
        # cause; the same caller already reads that text from /wizard/preflight
        # (SKY-646).
        failures = [
            {"key": check.message_code, "params": check.message_params or {}}
            if check.message_code
            else {"key": "workflow.validation_failed", "params": {"error": check.message or check.key}}
            for check in checked.checks
            if check.status == "failed"
        ]
        raise DomainError("submission.validation_failed", status=409, failures=failures)
    payload.preflight_id = checked.id
    payload.preflight_fingerprint = checked.fingerprint


def _protected_submission(payload, job_store, workflow: str, *, from_balance: bool = False) -> dict | None:
    """Require current complete setup evidence before accepting a protected submission.

    Args:
        payload: Typed public run request.
        job_store: Authoritative storage for budget and evidence ownership.
        workflow: Request family used for setup evidence.
        from_balance: Whether the account balance, not the user's own limit,
            set the run's limit.

    Returns:
        Canonical verified inputs for the atomic attachment transaction, or None for a legacy request.
    """
    if payload.execution_budget_id is None:
        return None
    if payload.seed is None:
        payload.seed = setup_seed(payload.execution_budget_id)
    try:
        budget = BudgetService(engine=job_store.engine).get(payload.execution_budget_id, payload.username)
        if budget.revision != payload.execution_budget_revision:
            raise DomainError("budget.conflict", status=409)
        # The same gate as the wizard check: the first lease draws on a balance that can fall after
        # the check, and the setup check billed that balance (SKY-923, SKY-925). The check of a
        # setup_in_total budget (continuous-plan cycles, or accounts that turn off wallet setup
        # billing) also spent from the limit, so its lease needs the room the check left.
        spendable = (
            None
            if settings.local_mode
            else StripeBillingService(engine=job_store.engine).spendable_cents(payload.username)
        )
        if not budget.uncapped and not takes_no_lease(
            payload.reflection_model_settings.token_source, payload.token_source
        ):
            spent = int(budget.limit_spent_cents * CENT_SCALE)
            require_funded_lease(budget.total_cents, spendable, spent_units=spent, from_balance=from_balance)
        elif spendable is not None:
            require_one_lease(spendable, from_balance=True)
        canonical = _persistable_payload(payload, job_store)
        PreflightStore(job_store.engine).require_current(
            username=payload.username,
            budget_id=budget.id,
            identity=payload.preflight_id,
            fingerprint=payload.preflight_fingerprint,
            workflow=workflow,
            payload=canonical,
        )
    except BudgetError as error:
        raise budget_http_error(error) from error
    return canonical


def _persistable_payload(payload, job_store) -> dict:
    """Serialize a request with protected MCP credentials replaced by an opaque reference.

    Args:
        payload: Typed submission request.
        job_store: Store whose engine owns the execution credential vault.

    Returns:
        Canonical payload safe for preflight fingerprinting and job persistence.
    """
    canonical = payload.model_dump(mode="json", by_alias=True)
    if payload.execution_budget_id is None:
        return canonical
    return protect_execution_credentials(
        canonical,
        username=payload.username,
        binding_id=payload.execution_budget_id,
        vault=ProtectedCredentialVault(engine=job_store.engine),
    )


def _create_submission_job(job_store, optimization_id: str, payload, key: str | None, verified: dict | None) -> None:
    """Atomically attach verified setup spend to the single accepted root job.

    Args:
        job_store: Database-backed job store.
        optimization_id: New root identity.
        payload: Typed request whose runtime budget generation is stamped after attachment.
        key: Account-scoped submission replay identity.
        verified: Exact inputs validated by the preflight authority.
    """
    if verified is None:
        job_store.create_job(optimization_id, username=payload.username, idempotency_key=key)
        return
    try:
        job = job_store.create_job(
            optimization_id,
            username=payload.username,
            idempotency_key=key,
            budget_service=BudgetService(engine=job_store.engine),
            preflight_store=PreflightStore(job_store.engine),
            execution_budget_id=payload.execution_budget_id,
            execution_budget_revision=payload.execution_budget_revision,
            preflight_id=payload.preflight_id,
            preflight_fingerprint=payload.preflight_fingerprint,
            preflight_payload=verified,
            preflight_workflow=_BLACKBOX_WORKFLOW,
        )
        payload.execution_budget_generation = job["execution_budget_generation"]
    except BudgetError as error:
        raise budget_http_error(error) from error


def _execution_overview(payload) -> dict:
    """Expose the attached budget and runtime identity on a protected job overview."""
    if payload.execution_budget_id is None:
        return {}
    return {
        "execution_budget_id": payload.execution_budget_id,
        "execution_budget_generation": payload.execution_budget_generation,
        "execution_runtime": getattr(payload, "execution_runtime", None),
    }


AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description=(
            "Optional client-supplied dedup key. When the same key is reused "
            "for the same authenticated submitter, the original submission "
            "response is returned and no new job is enqueued. A budgetless "
            "legacy request with no key receives a content-addressed replay "
            "identity; submit an explicit new key or change the request to "
            "intentionally start the same work again."
        ),
        max_length=128,
    ),
]


def _persist_and_signal_job(
    job_store,
    optimization_id: str,
    payload_dump: dict,
) -> None:
    """Persist a pending payload and optionally wake the in-process worker.

    Args:
        job_store: Shared database-backed job store.
        optimization_id: Identifier of the pending job row.
        payload_dump: JSON-compatible request payload to persist.
    """
    job_store.update_job(
        optimization_id,
        payload=payload_dump,
        code_version=settings.code_version,
    )
    if settings.worker_enabled:
        get_worker(job_store).enqueue_job(optimization_id)


def _existing_submission_response(job_store, optimization_id: str) -> OptimizationSubmissionResponse | None:
    """Rehydrate a previous submission's response from the persisted overview.

    Used when an ``Idempotency-Key`` header matches a prior submission so the
    retry returns the same shape it did the first time without re-enqueuing.

    Args:
        job_store: Source of the persisted job + payload overview.
        optimization_id: Identifier matched via :meth:`find_job_by_idempotency_key`.

    Returns:
        The rebuilt response, or ``None`` if the job vanished between the
        lookup and the rehydration (treated as no-dedup-hit by callers).
    """
    try:
        job = job_store.get_job(optimization_id)
    except KeyError:
        return None
    overview = job.get("payload_overview") or {}
    optimization_type = overview.get(PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE) or OPTIMIZATION_TYPE_BLACKBOX
    status_value = job.get("status") or OptimizationStatus.pending.value
    try:
        status_enum = OptimizationStatus(status_value)
    except ValueError:
        status_enum = OptimizationStatus.pending
    return OptimizationSubmissionResponse(
        optimization_id=optimization_id,
        optimization_type=cast(OptimizationType, optimization_type),
        status=status_enum,
        created_at=job.get("created_at") or datetime.now(UTC),
        name=overview.get(PAYLOAD_OVERVIEW_NAME, ""),
        username=overview.get(PAYLOAD_OVERVIEW_USERNAME, ""),
        module_name=overview.get(PAYLOAD_OVERVIEW_MODULE_NAME, ""),
        optimizer_name=overview.get(PAYLOAD_OVERVIEW_OPTIMIZER_NAME, ""),
    )


# Statuses whose runs hold a live claim on the balance: queued/leased work,
# plus paused runs — resume re-enqueues those without a fresh balance gate.
_COMMITTED_JOB_STATUSES = ("pending", "validating", "running", "paused")


def _enforce_balance(job_store, username: str, token_source: str) -> int | None:
    """Block a depleted account from starting a run, and report its spendable balance.

    Reads the spendable balance after StripeBillingService has subtracted both
    authoritative operation holds and database-backed legacy job commitments.
    Subtracting the legacy ceilings again would reject funded submissions.
    Concurrent dispatch is serialized by the shared ledger. There is no starting
    balance — a brand-new account is gated until it tops up. Both run
    modes are gated: a managed run spends its full per-token cost, and a BYOK
    run may spend on sandbox usage even though its model calls carry no fee. The returned balance
    feeds the per-run cost ceiling (see :func:`_cap_cost_ceiling_to_balance`) so
    a run can never spend past what the account holds.

    Args:
        job_store: Job-store instance whose ORM engine backs the billing tables.
        username: Account attempting the submission.
        token_source: ``"managed"`` or ``"byok"`` — carried to the cost-ceiling cap.

    Returns:
        The account's uncommitted spendable cents, or ``None`` for a store
        with no SQL engine (legacy/in-memory).

    Raises:
        DomainError: 402 when the account has no spendable balance, or every
            remaining cent is already committed to active runs.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None or not username:
        return None
    service = StripeBillingService(engine=engine)
    spendable = service.spendable_cents(username)
    if spendable <= 0:
        raise DomainError("billing.insufficient_funds", status=402)
    return spendable


def _enforce_global_daily_spend_ceiling(job_store) -> None:
    """Refuse a submission once platform-wide 24h spend hits the configured ceiling.

    A cost backstop that sits above the per-user balance gate: it caps the whole
    platform's trailing-24h run spend, so a spike in traffic (or an abusive
    fleet of funded accounts) cannot run the shared provider float dry. No-op
    when the ceiling is unset (``0``) or the store has no SQL engine. Tripping
    it logs at ERROR, which the alert log handler forwards to operators, so the
    refusal is never silent. Local mode has no shared provider float, so the
    check is off there.

    Args:
        job_store: Job-store instance whose ORM engine backs the billing tables.

    Raises:
        DomainError: 503 ``submission.capacity_reached`` when the trailing-window
            spend is at or above the ceiling. The message is deliberately generic
            so internal budget figures are not leaked to callers.
    """
    ceiling = settings.global_daily_spend_ceiling_cents
    if ceiling <= 0 or settings.local_mode:
        return
    engine = getattr(job_store, "engine", None)
    if engine is None:
        return
    service = StripeBillingService(engine=engine)
    spent = service.cents_spent_since(datetime.now(UTC) - timedelta(hours=24))
    if spent >= ceiling:
        # ERROR (not WARNING) so AlertLogHandler pages an operator: every new
        # submission is refused until spend ages out or the ceiling is raised.
        logger.error(
            "Global daily spend ceiling reached: %d cents spent in 24h (ceiling %d); refusing new submissions",
            spent,
            ceiling,
        )
        raise DomainError("submission.capacity_reached", status=503)


def _enforce_submission_admission(job_store, username: str) -> None:
    """Gate a submission on the global kill-switches and the per-user concurrency cap.

    Runs before any dataset materialization or payload validation so an
    over-cap or globally-paused submission is rejected cheaply, and after the
    idempotency short-circuit so a retry of an already-accepted run is never
    blocked. Four controls, in order: a per-user request-rate cap (the
    cross-replica limiter that stops a runaway script), a manual global pause
    (an operator emergency brake), the automatic platform-wide daily spend
    ceiling (:func:`_enforce_global_daily_spend_ceiling`), and a per-user cap on
    concurrently active runs. Each is a no-op when its setting is unset/zero.

    Args:
        job_store: Job-store instance whose ORM engine backs jobs and billing.
        username: Account attempting the submission.

    Raises:
        DomainError: 429 ``rate_limit.exceeded`` when the user exceeds the
            per-minute submission rate; 503 ``submission.capacity_reached`` when
            submissions are paused or the daily spend ceiling is reached; 429
            ``quota.concurrent_reached`` when the user is at their active-run cap.
    """
    enforce_submission_rate(username)
    if settings.submissions_paused:
        raise DomainError("submission.capacity_reached", status=503)
    _enforce_global_daily_spend_ceiling(job_store)
    limit = settings.max_concurrent_jobs_per_user
    if limit <= 0:
        return
    counter = getattr(job_store, "count_jobs_by_status", None)
    if not callable(counter):
        return
    counts = counter(username=username)
    active = sum(int(counts.get(status, 0)) for status in _COMMITTED_JOB_STATUSES)
    if active >= limit:
        raise DomainError("quota.concurrent_reached", status=429, limit=limit)


def _cap_cost_ceiling_to_balance(payload: BlackboxRunRequest, spendable: int | None, token_source: str) -> bool:
    """Pin a run's cost ceiling to what the account's spendable balance can back.

    With model-tier gating gone, any model is runnable and the balance is the only
    thing between a user and an expensive one — so a run must not be allowed to
    spend more than the account holds. This clamps ``max_cost_cents`` to
    the balance-backed budget: a user-set cap still wins when it is tighter, but an
    absent or larger cap is lowered to the budget. For a managed run the budget is
    the spendable balance; for a BYOK run it is effectively uncapped, since model calls
    carry no Skynet fee (see :func:`cost_ceiling_budget`). The run's
    ``CostCeilingCallback`` then hard-stops it once usage crosses that budget, so an
    over-ambitious run fails mid-flight (and is never billed) instead of driving the
    balance negative. A no-op for engine-less stores, where ``spendable`` is ``None``.

    Args:
        payload: The submission whose ``max_cost_cents`` is clamped in place.
        spendable: The account's spendable cents from
            :func:`_enforce_balance`, or ``None`` to leave the cap as-is.
        token_source: ``"managed"`` or ``"byok"`` — sets the balance→budget conversion.

    Returns:
        Whether the balance, not the user's own cap, set ``max_cost_cents``.
    """
    if spendable is None:
        return False
    budget = cost_ceiling_budget(spendable, token_source)
    current = payload.max_cost_cents
    payload.max_cost_cents = budget if current is None else min(current, budget)
    return current is None or budget < current


def _enforce_byok_connections(job_store, username: str, model_configs: list[ModelConfig]) -> dict[str, str | None]:
    """Refuse BYOK models without a verified saved provider connection.

    In BYOK mode every model authenticates with the user's own provider key,
    resolved from the encrypt-at-rest vault at run time. If the account saved no
    connection for a model's provider, the run would have nothing to authenticate
    with, so reject it at submit with a clear, translated error rather than
    letting the job fail mid-run. Managed runs are exempt (they spend the
    account balance), unless the account turned on BYOK only (SKY-960).
    Models without a resolvable provider are rejected. Connection checks are
    skipped when the store exposes no SQL engine.

    Args:
        job_store: Job-store instance whose ORM engine backs the billing tables.
        username: Account attempting the submission.
        model_configs: Executable configs with normalized per-model sources.

    Returns:
        Saved provider endpoints for the verified connections.

    Raises:
        DomainError: 400 ``billing.byok_missing_connection`` listing the providers
            the account has no saved connection for, or
            ``billing.byok_model_not_served`` when a model's prefix names a
            provider its chosen connection cannot route to, or
            ``billing.byok_model_not_allowed`` when no verified key of the
            provider serves the model, or ``billing.byok_only_managed_model``
            when the account turned on BYOK only and a model is managed.
    """
    # A model id carries a LiteLLM prefix (``gemini``, ``together_ai``) but the
    # key is saved under the vault slug (``google``, ``together``); bridge the two
    # exactly as the run path does so the gate sees the same connections it will.
    providers: set[str] = set()
    routes: list[tuple[ModelConfig, str, str | None, str]] = []
    for config in model_configs:
        if config.token_source != TOKEN_SOURCE_BYOK:
            continue
        name = config.normalized_identifier()
        provider = (config.byok_provider or "").strip()
        prefix = byok_model_prefix(name, provider)
        if not provider and prefix is not None:
            provider = byok_provider_for_litellm(prefix)
        if not provider or (not config.byok_provider and provider not in UPSTREAMS):
            raise DomainError("submission.byok_provider_unsupported", status=400)
        providers.add(provider)
        routes.append((config, name, prefix, provider))
    engine = getattr(job_store, "engine", None)
    if engine is None or not username:
        return {}
    managed = [
        config.normalized_identifier() for config in model_configs if config.token_source == TOKEN_SOURCE_MANAGED
    ]
    if managed and account_byok_only(engine, username):
        raise DomainError("billing.byok_only_managed_model", status=400, model=", ".join(managed))
    vault = ProviderKeyVault(engine=engine)
    missing = sorted(provider for provider in providers if not vault.has_verified_connection(username, provider))
    if missing:
        raise DomainError("billing.byok_missing_connection", status=400, provider=", ".join(missing))
    # Upstream resolution must see the endpoint of the key the run uses, not of
    # another (later or disabled) key of the same provider (SKY-958). A key may
    # serve only some models (SKY-960), so each model reads its own key.
    api_bases: dict[str, str | None] = {}
    for config, name, prefix, provider in routes:
        model_bases = {
            view.provider: view.api_base for view in vault.run_keys(username, verified_only=True, model=name)
        }
        if provider not in model_bases:
            # An unverified key that serves the model needs a verify step, not another key.
            if any(view.provider == provider for view in vault.run_keys(username, model=name)):
                raise DomainError("billing.byok_missing_connection", status=400, provider=provider)
            raise DomainError("billing.byok_model_not_allowed", status=400, model=name, provider=provider)
        try:
            upstream = resolve_upstream(
                {
                    **config.model_dump(),
                    "name": name,
                    "byok_provider": provider,
                    "base_url": model_bases[provider],
                    "extra": safe_connection_params(config.extra),
                }
            )
        except UnpricedOperationError as error:
            raise DomainError("submission.byok_provider_unsupported", status=400) from error
        prefix = byok_model_prefix(name, config.byok_provider, custom=upstream.slug == "custom")
        if not byok_upstream_routable(prefix, provider, upstream):
            raise DomainError("billing.byok_model_not_served", status=400, model=name, provider=provider)
        api_bases.setdefault(provider, model_bases[provider])
    return api_bases


def _novelty_key(job_store: Any, username: str, reflection: ModelConfig, novelty: bool) -> ProviderKeyView | None:
    """Return the key that carries a BYOK reflection model, when novelty needs it.

    Args:
        job_store: Store holding verified connections.
        username: Connection owner.
        reflection: The reflection model configuration.
        novelty: Whether novelty checking is enabled.

    Returns:
        The provider's run key for the reflection model, or None when novelty
        is off, the model is not BYOK, or no key or store is available.
    """
    engine = getattr(job_store, "engine", None)
    if not novelty or reflection.token_source != TOKEN_SOURCE_BYOK or engine is None or not username:
        return None
    name = reflection.normalized_identifier()
    prefix = byok_model_prefix(name, reflection.byok_provider)
    provider = reflection.byok_provider or (byok_provider_for_litellm(prefix) if prefix else "")
    views = ProviderKeyVault(engine=engine).run_keys(username, verified_only=True, model=name)
    return next((view for view in views if view.provider == provider), None)


def _admit_byok_models(
    job_store: Any, username: str, configs: list[ModelConfig], reflection: ModelConfig | None, novelty: bool
) -> dict[str, str | None]:
    """Admit model connections and novelty before setup or submission.

    Args:
        job_store: Store holding verified connections.
        username: Connection owner.
        configs: Normalized executable model configurations.
        reflection: Reflection model when the request has one.
        novelty: Whether novelty checking is enabled.

    Returns:
        Verified provider endpoint bases.

    Raises:
        DomainError: When a connection or novelty route is unsupported, or
            400 ``billing.byok_novelty_model_not_allowed`` when the reflection
            key's allowed models exclude the novelty embedding model.
    """
    bases = _enforce_byok_connections(job_store, username, configs)
    if reflection is not None:
        key = _novelty_key(job_store, username, reflection, novelty)
        # The novelty check needs the endpoint of the reflection model's own key.
        novelty_bases = {key.provider: key.api_base} if key is not None else {}
        validate_byok_novelty(reflection.model_dump(), novelty, api_bases=novelty_bases)
        # The gateway sends novelty embeddings on the reflection model's key, so
        # that key must also serve the embedding model. Ids keep the reflection's
        # ``openrouter/`` prefix, as allowed models store them.
        name = reflection.normalized_identifier()
        embedding = f"openrouter/{SHINKA_EMBEDDING_MODEL}" if name.startswith("openrouter/") else SHINKA_EMBEDDING_MODEL
        if key is not None and key.allowed_models is not None and embedding not in key.allowed_models:
            raise DomainError(
                "billing.byok_novelty_model_not_allowed", status=400, model=embedding, provider=key.provider
            )
    return bases


def rows_to_cases(rows: list[dict], *, input_fields: list[str], expected_field: str | None) -> list[dict]:
    """Map table rows onto run cases with the run's agreed case schema.

    Args:
        rows: Table rows keyed by column name.
        input_fields: Columns that form each case's input; empty means every column.
        expected_field: Column holding the expected answer, if any.

    Returns:
        One ``{"input", "expected"}`` case per row.
    """
    cases = []
    # Same shape as the wizard's inline ``rowsToCases`` (inputs-mode.ts):
    # ``expected`` keyed by the field name, which DSPy metrics read as
    # ``gold.<field>``, so a by-reference submit and its inline twin match.
    for row in rows:
        fields = input_fields or list(row)
        cases.append(
            {
                "input": {field: row.get(field) for field in fields if field != expected_field},
                "expected": {expected_field: row.get(expected_field)} if expected_field else None,
            }
        )
    return cases


def _materialize_repo_cases(payload: BlackboxRunRequest, *, job_store, user: AuthenticatedUser) -> str | None:
    """Inline a repository run's staged or library dataset into ``payload.cases``.

    Rows map to cases through ``input_fields`` and ``expected_field``.
    Inline cases win over a staged id; the request model refuses a library id
    sent with either. Both ids are always cleared so the stored payload never
    holds them.

    Args:
        payload: The repository run request, mutated in place.
        job_store: Backend exposing ``get_staged_dataset`` and ``engine``.
        user: Authenticated submitter; staging rows are scoped to one owner,
            and a library dataset needs at least viewer access.

    Returns:
        The library dataset id the cases came from, or ``None``.

    Raises:
        DomainError: 400 ``submission.staged_dataset_not_found`` when the
            staged id is unknown or owned by another user; 404
            ``dataset.library.not_found`` when the user cannot read the
            library dataset; 422 ``dataset.profile.empty`` when it has no rows.
    """
    staged_id = payload.staged_dataset_id
    source_id = payload.source_dataset_id
    payload.staged_dataset_id = None
    payload.source_dataset_id = None
    if payload.cases:
        return None
    if staged_id:
        payload.cases = staged_repo_cases(
            staged_id,
            input_fields=payload.input_fields,
            expected_field=payload.expected_field,
            job_store=job_store,
            username=user.username,
        )
        return None
    if not source_id:
        return None
    payload.cases = library_repo_cases(
        source_id,
        input_fields=payload.input_fields,
        expected_field=payload.expected_field,
        job_store=job_store,
        user=user,
    )
    return source_id


def library_repo_cases(
    source_id: str, *, input_fields: list[str], expected_field: str | None, job_store, user: AuthenticatedUser
) -> list[dict]:
    """Read a library dataset the user can view as repository run cases.

    Args:
        source_id: The library dataset id the caller sent.
        input_fields: Columns that form each case's input; empty means every column.
        expected_field: Column holding the expected answer, if any.
        job_store: Backend exposing ``engine`` for the dataset tables.
        user: Authenticated submitter; needs at least viewer access.

    Returns:
        The dataset's rows mapped onto cases.

    Raises:
        DomainError: 404 ``dataset.library.not_found`` when the user cannot
            read the dataset or its rows are missing; 422
            ``dataset.profile.empty`` when the dataset has no rows.
    """
    with Session(job_store.engine) as session:
        require_role(session, source_id, user, ShareRole.viewer)
    rows = DatasetLibraryStore(job_store.engine, PostgresDatasetBlobStore(job_store.engine)).get_rows(source_id)
    if rows is None:
        raise DomainError(I18nKey.DATASET_LIBRARY_NOT_FOUND, status=404)
    if not rows:
        raise DomainError(I18nKey.DATASET_PROFILE_EMPTY, status=422)
    return rows_to_cases(rows, input_fields=input_fields, expected_field=expected_field)


def staged_repo_cases(
    staged_id: str, *, input_fields: list[str], expected_field: str | None, job_store, username: str
) -> list[dict]:
    """Read one owner's staged dataset as repository run cases.

    Args:
        staged_id: The staged dataset id the caller sent.
        input_fields: Columns that form each case's input; empty means every column.
        expected_field: Column holding the expected answer, if any.
        job_store: Backend exposing ``get_staged_dataset``.
        username: Authenticated submitter; staging rows are scoped to one owner.

    Returns:
        The staged rows mapped onto cases.

    Raises:
        DomainError: 400 ``submission.staged_dataset_not_found`` when the id
            is unknown or owned by another user.
    """
    rows = job_store.get_staged_dataset(staged_id, username)
    if not rows:
        raise DomainError(
            I18nKey.SUBMISSION_STAGED_DATASET_NOT_FOUND,
            status=400,
            staged_dataset_id=staged_id,
        )
    return rows_to_cases(rows, input_fields=input_fields, expected_field=expected_field)


def _optimizer_option(
    resolved: OptimizerChoice,
    catalog: BlackboxEngineCatalogResponse,
) -> OptimizerOption:
    """Describe one optimizer choice with its availability on this deployment.

    Args:
        resolved: The optimizer choice being described.
        catalog: The black-box engine catalog for the run's target.

    Returns:
        The catalog option.
    """
    family = optimizer_family(resolved)
    available = True
    reason: str | None = None
    native_proposer = False
    # The flag tells the wizard that the run takes a proposer, harness and commands. GEPA and Best-of-N take them
    # since they run harness steps (SKY-1090), though their registry entry does not require a proposer (SKY-1119).
    if family == "auto":
        available = catalog.auto_available
        reason = catalog.auto_unavailable_reason
        native_proposer = HARNESS_STEP_ENGINES.issuperset(AUTO_ENGINES)
    elif family == "blackbox":
        engine = next((entry for entry in catalog.engines if entry.id == resolved), None)
        available = engine is not None and engine.available
        reason = engine.unavailable_reason if engine is not None else None
        native_proposer = resolved in HARNESS_STEP_ENGINES
    return OptimizerOption(
        id=resolved,
        family=family,
        available=available,
        unavailable_reason=None if available else reason,
        needs_reflection_model=True,
        uses_feedback=resolved in FEEDBACK_OPTIMIZERS,
        supports_iteration_limit=resolved in BLACKBOX_ITERATION_LIMIT_ENGINES,
        native_proposer=native_proposer,
    )


def _bind_setup_chat(job_store, optimization_id: str, username: str, conversation_id: str) -> None:
    """Bind a new run to its setup chat when ``username`` owns that chat.

    Only the chat's own user reads the bound chat unmasked, admins read it
    masked, and anyone else, also a new owner after a transfer, gets 404. A
    chat of another user, or an unknown id, leaves the run unbound.

    Args:
        job_store: Job store whose engine holds the jobs and chats.
        optimization_id: The new run.
        username: The run's owner.
        conversation_id: The chat id that the request names.
    """
    engine = getattr(job_store, "engine", None)
    if engine is None:
        return
    owned = exists().where(AgentConversationModel.id == conversation_id, AgentConversationModel.username == username)
    with Session(engine) as session:
        session.execute(
            update(JobModel)
            .where(JobModel.optimization_id == optimization_id, owned)
            .values(conversation_id=conversation_id)
        )
        session.commit()


def submit_repo_payload(
    payload: BlackboxRunRequest,
    *,
    job_store,
    current_user: AuthenticatedUser,
    idempotency_key: str | None,
    setup_in_total: bool = False,
) -> OptimizationSubmissionResponse:
    """Admit, fund, verify and enqueue one repository run for an authenticated owner.

    The ``/blackbox/run`` route and a continuous-optimization cycle share this
    one path, so a scheduled run gets the same preflight, protected budget and
    replay protection as a wizard submission.

    Args:
        payload: The repository request, mutated in place.
        job_store: Job store that persists the submission.
        current_user: Owner of the new run.
        idempotency_key: Dedup key; a repeat returns the original.
        setup_in_total: Whether a new budget counts setup spend against its
            limit, as before SKY-925. Continuous-plan cycles set it; when
            False, the owner's setup billing setting decides.

    Returns:
        An ``OptimizationSubmissionResponse`` for the new or replayed run.

    Raises:
        DomainError: 400 (not a repository target, a local folder the user
            did not pick in the app, or the scorer does not load), 402 (no
            balance), 404 (a library dataset the user cannot read), 409
            (quota or a failed setup check).
    """
    if payload.target.kind != BLACKBOX_TARGET_REPO or payload.target.repo is None:
        raise DomainError("submission.validation_failed", status=400)
    repo = payload.target.repo
    # The request check accepts any existing folder; a run reads only one the user picked (SKY-1007).
    if repo.provider == LOCAL_REPO_PROVIDER and not is_picked(repo.path or "", settings.local_state_dir):
        raise DomainError(I18nKey.LOCAL_FOLDER_NOT_PICKED, status=400)
    payload.username = current_user.username
    # The job column holds the chat only after the ownership check, so the
    # stored payload and the replay keys never carry an unchecked id.
    conversation_id, payload.conversation_id = payload.conversation_id, None
    source_dataset_id = _materialize_repo_cases(payload, job_store=job_store, user=current_user)

    replay_keys = resolve_submission_replay_keys(
        payload,
        username=payload.username,
        workflow=_BLACKBOX_WORKFLOW,
        supplied_key=idempotency_key,
    )
    normalized_key = replay_keys.job
    if normalized_key:
        existing_id = job_store.find_job_by_idempotency_key(payload.username, normalized_key)
        if existing_id:
            cached = _existing_submission_response(job_store, existing_id)
            if cached is not None:
                logger.info(
                    "Idempotent repo retry hit: returning existing %s for user=%s",
                    existing_id,
                    payload.username,
                )
                return cached

    _enforce_submission_admission(job_store, payload.username)

    _requested_source = payload.token_source
    _model_configs, _token_sources_by_model = normalize_model_token_sources(payload)
    fill_proposer_host_cli(job_store, payload.username, payload)
    enforce_local_mode_sources(payload, _requested_source, _model_configs)
    run_prices = _snapshot_run_prices(payload, job_store, _model_configs)
    # The BYOK gate runs before the balance gate, so a BYOK-only account that
    # picks a managed model gets the BYOK refusal, not an insufficient-funds one (SKY-960).
    _admit_byok_models(
        job_store,
        payload.username,
        _model_configs,
        payload.reflection_model_settings,
        bool(payload.shinka and payload.shinka.novelty),
    )
    from_balance = False
    if not settings.local_mode:
        _spendable = _enforce_balance(job_store, payload.username, payload.token_source)
        if payload.execution_budget_id is None:
            from_balance = _cap_cost_ceiling_to_balance(payload, _spendable, payload.token_source)

    _ensure_api_budget(
        payload,
        job_store,
        _BLACKBOX_WORKFLOW,
        replay_keys.budget,
        current_user,
        from_balance=from_balance,
        setup_in_total=setup_in_total,
    )
    verified = _protected_submission(payload, job_store, _BLACKBOX_WORKFLOW, from_balance=from_balance)
    try:
        if verified is None:
            validate_blackbox_payload(payload)
    except ServiceError as exc:
        # Log the detail server-side only; don't leak it to the client.
        logger.warning("Repo run validation failed: %s", exc)
        raise DomainError("submission.validation_failed", status=400) from exc

    optimization_id = str(uuid4())
    if payload.seed is None:
        payload.seed = stable_seed(optimization_id)
    # Set after the setup evidence check, which fingerprints the request as sent,
    # so the stored run names the provider it runs on (SKY-606).
    payload.sandbox_provider = payload.sandbox_provider or default_provider(settings)
    optimizer_name = payload.strategy.engine or BLACKBOX_STRATEGY_AUTO
    reflection_model = payload.reflection_model_settings.normalized_identifier()

    payload_dump = _persistable_payload(payload, job_store)
    enforce_job_quota(job_store, payload.username)
    enforce_storage_quota(job_store, payload.username, incoming_bytes=json_byte_size(payload_dump))

    # The run's meter reads the snapshot from its first call, so it is saved before the job can start.
    if run_prices:
        save_run_prices(settings.local_state_dir, str(payload.execution_budget_id), run_prices)
    _create_submission_job(job_store, optimization_id, payload, normalized_key, verified)
    if conversation_id is not None:
        _bind_setup_chat(job_store, optimization_id, payload.username, conversation_id)
        # The run has its own copy of the files now, so the setup chat's folder copy (SKY-997) goes.
        close_workspace(conversation_id)
    payload_dump["execution_budget_generation"] = payload.execution_budget_generation
    job_store.set_payload_overview(
        optimization_id,
        {
            PAYLOAD_OVERVIEW_OPTIMIZATION_TYPE: OPTIMIZATION_TYPE_BLACKBOX,
            **_execution_overview(payload),
            PAYLOAD_OVERVIEW_COMPOSITION: COMPOSITION_SINGLE,
            PAYLOAD_OVERVIEW_NAME: payload.name,
            PAYLOAD_OVERVIEW_DESCRIPTION: payload.description,
            PAYLOAD_OVERVIEW_USERNAME: payload.username,
            PAYLOAD_OVERVIEW_MODULE_NAME: BLACKBOX_MODULE_NAME,
            PAYLOAD_OVERVIEW_OPTIMIZER_NAME: optimizer_name,
            # The reflection model is the only model a black-box run
            # bills, so it doubles as the overview's primary model.
            PAYLOAD_OVERVIEW_MODEL_NAME: reflection_model,
            PAYLOAD_OVERVIEW_MODEL_SETTINGS: strip_api_key(payload.reflection_model_settings.model_dump()),
            PAYLOAD_OVERVIEW_REFLECTION_MODEL: reflection_model,
            PAYLOAD_OVERVIEW_DATASET_ROWS: len(payload.cases or []),
            PAYLOAD_OVERVIEW_SEED: payload.seed,
            PAYLOAD_OVERVIEW_TOKEN_SOURCE: payload.token_source,
            PAYLOAD_OVERVIEW_TOKEN_SOURCES_BY_MODEL: _token_sources_by_model,
            PAYLOAD_OVERVIEW_MAX_COST_CENTS: payload.max_cost_cents,
            PAYLOAD_OVERVIEW_ESTIMATED_LOW: payload.estimated_cents_low,
            PAYLOAD_OVERVIEW_ESTIMATED_HIGH: payload.estimated_cents_high,
            PAYLOAD_OVERVIEW_IS_PRIVATE: payload.is_private,
            **({PAYLOAD_OVERVIEW_SOURCE_DATASET_ID: source_dataset_id} if source_dataset_id else {}),
        },
    )

    _persist_and_signal_job(job_store, optimization_id, payload_dump)

    logger.info(
        "Enqueued repo run %s: repository=%s optimizer=%s",
        optimization_id,
        payload.target.repo.repository,
        optimizer_name,
    )

    return OptimizationSubmissionResponse(
        optimization_id=optimization_id,
        optimization_type=cast(OptimizationType, OPTIMIZATION_TYPE_BLACKBOX),
        status=OptimizationStatus.pending,
        created_at=datetime.now(UTC),
        name=payload.name,
        username=payload.username,
        module_name=BLACKBOX_MODULE_NAME,
        optimizer_name=optimizer_name,
    )


def create_submissions_router(*, job_store) -> APIRouter:
    """Build the submissions router.

    Args:
        job_store: Job-store instance used to persist new submissions.

    Returns:
        A FastAPI ``APIRouter`` exposing ``/optimize``, ``/blackbox/run``,
        ``/optimizers`` and ``/blackbox/engines``.
    """
    router = APIRouter()

    @router.post(
        "/optimize",
        response_model=OptimizationSubmissionResponse,
        status_code=201,
        summary="Submit an optimization run",
        tags=["agent"],
    )
    def submit_unified_run(current_user: AuthenticatedUserDep) -> NoReturn:
        """Refuse a new DSPy program run: runs optimize repositories (SKY-316).

        The route and its operation id stay because the in-app agents still
        list this tool; a caller gets a clear 410 instead of a 404. The route
        takes no body, so any body gets the same 410.

        Args:
            current_user: Authenticated caller resolved from the bearer token.

        Raises:
            DomainError: 410 ``optimization.dspy_run_retired`` for every call.
        """
        del current_user
        raise DomainError(I18nKey.OPTIMIZATION_DSPY_RUN_RETIRED, status=410)

    @router.post(
        "/blackbox/run",
        response_model=OptimizationSubmissionResponse,
        status_code=201,
        summary="Submit a repository optimization",
    )
    def submit_repo_run(
        payload: BlackboxRunRequest,
        current_user: AuthenticatedUserDep,
        idempotency_key: IdempotencyKeyHeader = None,
    ) -> OptimizationSubmissionResponse:
        """Queue a black-box optimization of a GitHub repository against a scorer.

        Only repository targets come through here; ``/optimize`` refuses DSPy
        programs. Without an execution budget the
        server creates one and runs the setup check itself, which stages the
        repository and infers a setup command when none is given. The
        persisted owner is the authenticated caller.

        Args:
            payload: The black-box request body validated by FastAPI.
            current_user: Authenticated submitter resolved from the bearer token.
            idempotency_key: Optional dedup key; a repeat returns the original.

        Returns:
            An ``OptimizationSubmissionResponse`` carrying the assigned id
            and ``pending`` status.

        Raises:
            DomainError: 400 (not a repository target, or the scorer does not
                load), 402 (no balance), 409 (quota or a failed setup check).
        """
        repo = payload.target.repo
        # Only the MCP draft flow builds an ``mcp`` contract (SKY-693). A client
        # that sends its own draft here wrote it as the setup screen does.
        if repo is not None and repo.contract_source == "mcp":
            repo.contract_source = "setup_screen"
        return submit_repo_payload(
            payload,
            job_store=job_store,
            current_user=current_user,
            idempotency_key=idempotency_key,
        )

    @router.get(
        "/optimizers",
        response_model=OptimizerCatalogResponse,
        summary="List the optimizers that fit a setup and their availability",
        tags=["agent"],
    )
    def optimizer_catalog(
        current_user: AuthenticatedUserDep,
        data_mode: DataMode,
    ) -> OptimizerCatalogResponse:
        """Describe the optimizers the wizard may offer for a repository run.

        A repository run offers Auto first, then the black-box engines, each
        with this deployment's availability.

        Args:
            current_user: Authenticated caller resolved from the bearer token.
            data_mode: Whether the run has one input or input/output pairs.

        Returns:
            The relevant options, with what Auto resolves to.
        """
        del current_user
        catalog = engine_catalog()
        options = [_optimizer_option(option, catalog) for option in optimizers_for(data_mode)]
        auto_resolves_to = ["auto"] if any(option.id == "auto" for option in options) else []
        return OptimizerCatalogResponse(
            data_mode=data_mode,
            run_entry=RUN_ENTRY,
            metric_signature=METRIC_SIGNATURE,
            options=options,
            auto_resolves_to=auto_resolves_to,
            sandbox_available=catalog.sandbox_available,
            sandbox_reason=catalog.sandbox_reason,
        )

    @router.get(
        "/blackbox/engines",
        response_model=BlackboxEngineCatalogResponse,
        summary="List black-box engines and their availability",
        tags=["agent"],
    )
    def blackbox_engines(
        current_user: AuthenticatedUserDep,
        target: Literal["repo"] = "repo",
    ) -> BlackboxEngineCatalogResponse:
        """Describe every engine so the wizard can show why one cannot run here.

        Every run optimizes a repository (SKY-834), so ``target`` accepts only
        ``repo``; an old client that names text or agent gets a 422.

        Args:
            current_user: Authenticated caller resolved from the bearer token.
            target: The target kind the job will use.

        Returns:
            The catalog in registry order.
        """
        del current_user, target
        return engine_catalog()

    return router
