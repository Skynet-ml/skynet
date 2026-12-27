"""Job entry points for black-box optimization.

``run_blackbox_optimization`` is what the worker subprocess calls for a
``blackbox`` job: run the strategy through a budgeted eval server that scores
every train case (or once, without cases), pick the winner from those
scores, then score the starting point and the winner afresh in a separate
final run: on the validation cases to apply the regression guard, and on the
held-out test cases for the reported scores. Every run optimizes a
repository (SKY-834). ``validate_blackbox_payload`` backs the
submissions router. The unified (wizard v2) entry point reuses the same
plumbing through :class:`JobSpec` and :func:`run_job`.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

import dspy

from ....billing.budgets import BudgetError
from ....billing.byok_upstreams import validate_byok_novelty
from ....billing.model_gateway import EMBEDDING_ROUTE_KEY, ROUTE_KEY, SHINKA_EMBEDDING_MODEL
from ....billing.operation_pricing import UnpricedOperationError
from ....billing.pricing import (
    CENT_USD_VALUE,
    ModelUsage,
    cents_for_usage,
    combine_usages,
    raw_cost_usd,
    usage_markup,
)
from ....billing.protected_execution import runtime_cost_profile
from ....billing.runtime import UsagePendingError
from ....billing.usage_tags import CALLER_REFLECTION, usage_scope
from ....config import settings
from ....constants import (
    DETAIL_BASELINE,
    DETAIL_OPTIMIZED,
    PROGRESS_BASELINE,
    PROGRESS_CANDIDATE,
    PROGRESS_EVALUATION_STARTED,
    PROGRESS_OPTIMIZED,
    PROGRESS_OPTIMIZER,
    TQDM_DESC_KEY,
    TQDM_N_KEY,
    TQDM_PERCENT_KEY,
    TQDM_TOTAL_KEY,
)
from ....exceptions import InfrastructureInterruptionError, ServiceError
from ....models.blackbox import (
    BLACKBOX_ENGINE_BEST_OF_N,
    BLACKBOX_REPO_ENGINES,
    BLACKBOX_STRATEGY_AUTO,
    BLACKBOX_TARGET_REPO,
    MAX_SCORER_RUNS,
    SHINKA_NEEDS_API_MODEL,
    TARGET_RETIRED,
    BlackboxBudget,
    BlackboxCandidateNode,
    BlackboxCaseResult,
    BlackboxEngineCatalogResponse,
    BlackboxEngineInfo,
    BlackboxLaneResult,
    BlackboxNamedScore,
    BlackboxProposer,
    BlackboxProposerRuntimeInfo,
    BlackboxRunRequest,
    BlackboxRunResponse,
    BlackboxShinkaSettings,
    BlackboxStrategy,
    BlackboxTarget,
    BlackboxVersion,
)
from ....models.common import ModelConfig, cli_model_name
from ....models.results import LMActivity, LMStageStats, ModelTokenUsage
from ....sandbox.timeouts import Phase
from ...language_models import (
    build_language_model,
    canonical_model_id,
    model_usages_from_history,
    total_tokens_from_history,
)
from ...safe_exec import validate_scorer_code
from ..budget_stop import BudgetReached
from ..cost_ceiling import CostCeilingCallback
from ..timing import STAGE_BASELINE, STAGE_EVALUATION, STAGE_TRAINING
from ..trajectory import MINIBATCH_FEEDBACK_CHAR_CAP
from ..unified.split import CaseSplits, legacy_case_splits, report_cases, selection_cases
from .agent_eval import agent_target_unavailable_reason, gateway_from_settings
from .agent_runs import PHASE_BASELINE, PHASE_FINAL
from .auto import LaneOutcome, run_strategy
from .feedback import FEEDBACK_KEY, named_scores, without_images
from .harness import GatewayConfig
from .harnesses import REGISTRY
from .loop_tools import HarnessProposer
from .native_runtime import NativeOptions, native_runtime_unavailable_reason
from .protocol import (
    METRIC_ERROR,
    RUN_FAILED_STATUS,
    STATUS_KEY,
    Candidate,
    EngineContext,
    EvalServer,
    Result,
    ScorerFn,
    Task,
    candidate_key,
    is_metric_error,
    is_run_failed,
    warn_once_without_feedback,
)
from .registry import ENGINES, EngineCapabilities, get_engine
from .repo_constraints import CONSTRAINTS_FILE, MAXIMIZE, MINIMIZE, ConstraintsError, parse_constraints
from .repo_scorer import REPO_SCORER_URL, RUN_FAILED, SETUP_ALLOWANCE_SECONDS
from .runner import side_info_json_default
from .sandbox import current_sandbox_runtime, localized_sandbox_reason
from .scorer import JobScorer, RemoteScorer
from .upstream import AUTO_ENGINES, GEPA_REVISION, auto_engines, finite_json
from .workspace_scorer import run_on_pool

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, dict[str, Any]], None]

CLI_RUN_NEEDS_LOOP = "A run on your own CLI needs the worker's engine loop."
_REPO_ENGINE_REASON = "This engine does not optimize a repository."

# The ``details`` key of the case positions in each part of the run's split (SKY-694).
CASE_SPLIT_KEY = "case_split"

# Progress events per run are capped near this many so a 100k-run budget
# does not flood the job log.
_PROGRESS_EVENTS = 100
# With no scorer-run cap there is no total to divide, so an event goes out
# after the first run and then every this many runs.
_UNCAPPED_PROGRESS_STEP = 10

# No choice, or one of the catalog's ``ReasoningEffort`` levels (core/api/model_catalog.py). Pi and Prime Agent put
# the effort into a shell command line, so a free-form value must never reach them. An empty string is no choice:
# the proposer launch turns it into ``None``, the harness default.
_NATIVE_EFFORTS = (None, "", "none", "minimal", "low", "medium", "high", "xhigh", "max")


def _proposer_runtime() -> Literal["vercel", "docker"]:
    """Name the sandbox runtime this deployment runs proposers in.

    Returns:
        ``"docker"`` in local mode, otherwise ``"vercel"``.
    """
    return "docker" if settings.local_mode else "vercel"


def engine_capabilities() -> EngineCapabilities:
    """Describe what this deployment offers the engines.

    Returns:
        Capabilities for the registry: sandboxes and the proposer runtime per the settings.
    """
    reason = None if current_sandbox_runtime() is not None else agent_target_unavailable_reason(settings)
    proposer_reason = native_runtime_unavailable_reason(_proposer_runtime(), settings)
    return EngineCapabilities(
        sandbox=reason is None,
        sandbox_reason=reason,
        proposer_available=proposer_reason is None,
        proposer_reason=proposer_reason,
    )


def engine_catalog(locale: str | None = None) -> BlackboxEngineCatalogResponse:
    """List every engine with its availability for a repository run.

    Args:
        locale: The caller's locale for the known Docker reasons; ``None`` keeps their stored text.

    Returns:
        The catalog in registry order, each entry carrying the user-facing
        reason it cannot run here, when it cannot.
    """
    reason = agent_target_unavailable_reason(settings)
    caps = engine_capabilities()
    if locale is not None:
        reason = localized_sandbox_reason(reason, locale)
        caps = replace(
            caps,
            sandbox_reason=localized_sandbox_reason(caps.sandbox_reason, locale),
            proposer_reason=localized_sandbox_reason(caps.proposer_reason, locale),
        )
    # A local run of any engine opens a local box, also when the engine needs no proposer.
    local_reason = caps.sandbox_reason if settings.local_mode else None
    auto_reason = next(
        (ENGINES[name].unavailable_reason_for(caps) for name in AUTO_ENGINES if not ENGINES[name].available_for(caps)),
        None,
    )
    runtime = _proposer_runtime()
    unavailable = caps.proposer_reason
    runtimes = [
        BlackboxProposerRuntimeInfo(
            id=runtime,
            available=unavailable is None,
            unavailable_reason=unavailable,
            cost=runtime_cost_profile(settings, runtime),
            checkpoint_restore_supported=unavailable is None,
            checkpoint_restore_reason=unavailable,
        )
    ]
    return BlackboxEngineCatalogResponse(
        target_kind=BLACKBOX_TARGET_REPO,
        sandbox_available=caps.sandbox,
        sandbox_reason=reason,
        engines=[
            BlackboxEngineInfo(
                id=spec.id,
                label=spec.label,
                description=spec.description,
                available=local_reason is None and spec.available_for(caps) and spec.id in BLACKBOX_REPO_ENGINES,
                unavailable_reason=(
                    spec.unavailable_reason_for(caps)
                    or local_reason
                    or (_REPO_ENGINE_REASON if spec.id not in BLACKBOX_REPO_ENGINES else None)
                ),
                checkpoint_recovery_supported=spec.checkpoint_recovery_supported,
                checkpoint_recovery_reason=(
                    None
                    if spec.checkpoint_recovery_supported
                    else "This pinned engine does not expose a compatible checkpoint restore contract."
                ),
            )
            for spec in ENGINES.values()
        ],
        auto_engines=list(AUTO_ENGINES),
        auto_available=auto_reason is None,
        auto_unavailable_reason=auto_reason,
        auto_checkpoint_recovery_supported=False,
        auto_checkpoint_recovery_reason="The Auto recipe cannot restore its multi-engine search from one checkpoint.",
        proposer_runtimes=runtimes,
        upstream_revision=GEPA_REVISION,
    )


@dataclass
class JobSpec:
    """What the shared run plumbing needs from a job, whichever payload it came from.

    The legacy black-box request and the unified (wizard v2) request both map
    onto this, so usage metering, progress, native proposer options, the cost
    ceiling, budget stops and the final runs live in one place.
    """

    objective: str | None
    background: str | None
    seed_candidate: Candidate | None
    seed: int | None
    budget: BlackboxBudget
    strategy: BlackboxStrategy
    # ``None`` when the user's own CLI answers the optimizer's calls.
    reflection_model_settings: ModelConfig | None
    target: BlackboxTarget = field(default_factory=BlackboxTarget)
    proposer: BlackboxProposer = field(default_factory=BlackboxProposer)
    proposer_runtime: str = "vercel"
    shinka: BlackboxShinkaSettings | None = None
    extra_reflection_model_settings: list[ModelConfig] = field(default_factory=list)
    max_cost_cents: int | None = None
    execution_budget_id: str | None = None
    optimizer_name: str = ""
    # Private run context for in-process adapters; never serialized to a proposer.
    context: dict[str, Any] = field(default_factory=dict)
    scorer_token_source: str | None = None


def job_spec_from_payload(payload: BlackboxRunRequest) -> JobSpec:
    """Map a legacy black-box request onto the shared job spec.

    Args:
        payload: The submitted or stored legacy job.

    Returns:
        The equivalent job spec.
    """
    return JobSpec(
        objective=payload.objective,
        background=payload.background,
        seed_candidate=payload.seed_candidate,
        seed=payload.seed,
        budget=payload.budget,
        strategy=payload.strategy,
        reflection_model_settings=payload.reflection_model_settings,
        scorer_token_source=payload.scorer.model.token_source if payload.scorer.model else None,
        target=payload.target,
        proposer=payload.proposer,
        proposer_runtime=payload.proposer_runtime,
        shinka=payload.shinka,
        extra_reflection_model_settings=list(payload.extra_reflection_model_settings),
        max_cost_cents=payload.max_cost_cents,
        execution_budget_id=payload.execution_budget_id,
        optimizer_name=payload.strategy.engine or payload.strategy.mode,
    )


def case_split_positions(cases: list[Any], splits: CaseSplits, seed: int | None) -> dict[str, Any]:
    """Describe the split a run made by case positions, with no case content (SKY-694).

    The splits hold the same case objects as ``cases``, so each one maps back
    to its position by identity; nothing splits the cases a second time.

    Args:
        cases: The run's cases, in the order the run received them.
        splits: The split :func:`legacy_case_splits` made of ``cases``.
        seed: The job's seed; 0 when unset, as in the split.

    Returns:
        ``rule`` (``pairs`` or ``single``), ``seed``, and the positions of the
        ``search`` (train), ``validation`` and ``held_out`` (test) cases.
    """
    position = {id(case): index for index, case in reversed(list(enumerate(cases)))}
    return {
        "rule": "pairs" if len(cases) > 1 else "single",
        "seed": seed or 0,
        "search": [position[id(case)] for case in splits.train],
        "validation": [position[id(case)] for case in splits.val],
        "held_out": [position[id(case)] for case in splits.test],
    }


# The ``(engine, target kind)`` pairs that run on the worker's engine loop (SKY-829). Every run optimizes a
# repository (SKY-834), and since the cutover (SKY-728) every engine has its row, so every run, Auto included,
# runs on the loop.
LOOP_ROUTES: frozenset[tuple[str, str]] = frozenset((engine, BLACKBOX_TARGET_REPO) for engine in BLACKBOX_REPO_ENGINES)


def loop_route(engine: str | None, mode: str) -> bool:
    """Report whether a repository run of this engine and mode runs on the worker's engine loop.

    It reads :data:`LOOP_ROUTES` at each call, so a test that patches the table takes effect.

    Args:
        engine: The strategy's engine, or ``None`` when the run names none.
        mode: The strategy's mode.

    Returns:
        True when the engine, or every Auto engine in auto mode, has a ``repo`` row in :data:`LOOP_ROUTES`.
    """
    engines = AUTO_ENGINES if mode == BLACKBOX_STRATEGY_AUTO else (str(engine),)
    return all((name, BLACKBOX_TARGET_REPO) in LOOP_ROUTES for name in engines)


def has_loop_route(payload: BlackboxRunRequest | JobSpec) -> bool:
    """Report whether a job runs on the worker's engine loop.

    Args:
        payload: The submitted or stored job.

    Returns:
        :func:`loop_route` for the job's strategy.
    """
    return loop_route(payload.strategy.engine, payload.strategy.mode)


class LoopBinding(Protocol):
    """The worker's engine loop, as a job sees it: steps for the scorer and the engine, and the replay check."""

    def scorer(self, base: ScorerFn) -> ScorerFn:
        """Return a scorer whose each call is one committed loop step.

        Args:
            base: The job's scorer.

        Returns:
            The scorer that the eval server and the final runs use.
        """
        ...

    def context(self, **fields: Any) -> EngineContext:
        """Return the engine context of the loop.

        Args:
            **fields: The job's own :class:`EngineContext` fields.

        Returns:
            The context, with the loop's model, box and file calls.
        """
        ...

    def finish(self) -> None:
        """Check that the run replayed every committed step of the loop."""
        ...


def _optimization_models(payload: BlackboxRunRequest | JobSpec) -> list[ModelConfig]:
    """List the job's API optimization models, the reflection model first.

    Args:
        payload: The submitted job.

    Returns:
        The models; empty when the user's own CLI answers the optimizer's calls.
    """
    models = [payload.reflection_model_settings, *payload.extra_reflection_model_settings]
    return [model for model in models if model is not None]


def _shinka_models(payload: BlackboxRunRequest | JobSpec, gateway: GatewayConfig) -> tuple[dict[str, str], ...]:
    """Name the gateway route of every ShinkaEvolve optimization model, the reflection model first.

    Args:
        payload: The submitted job.
        gateway: The run's model gateway, used for a model without its own scoped route.

    Returns:
        One ``{"model", "url", "token"}`` route per optimization model.
    """
    routes = []
    for config in _optimization_models(payload):
        route = config.extra.get(ROUTE_KEY)
        if route:
            routes.append({"model": route["model"], "url": route["url"], "token": route["token"]})
        else:
            routes.append({"model": config.name, "url": gateway.url, "token": gateway.api_key})
    return tuple(routes)


def _shinka_embedding(payload: BlackboxRunRequest | JobSpec, gateway: GatewayConfig) -> dict[str, str] | None:
    """Name the embeddings route ShinkaEvolve's duplicate rejection uses, when it is on.

    Args:
        payload: The submitted job.
        gateway: The run's model gateway, used when the job has no scoped embeddings route.

    Returns:
        One ``{"model", "url", "token"}`` route, or ``None`` when duplicate rejection is off.
    """
    if payload.reflection_model_settings is None or payload.shinka is None or not payload.shinka.novelty:
        return None
    route = (payload.reflection_model_settings.extra.get(ROUTE_KEY) or {}).get(EMBEDDING_ROUTE_KEY)
    if route:
        return {"model": route["model"], "url": route["url"], "token": route["token"]}
    return {"model": SHINKA_EMBEDDING_MODEL, "url": gateway.url, "token": gateway.api_key}


def validate_blackbox_payload(
    payload: BlackboxRunRequest, *, verify_scorer: bool = True, api_bases: dict[str, str | None] | None = None
) -> None:
    """Reject a job before it is queued when it can never run.

    Args:
        payload: The submitted job.
        verify_scorer: Run legacy scorer loading; protected callers verify
            executable code inside the managed runtime.
        api_bases: Available saved provider endpoints.

    Raises:
        ServiceError: When the chosen engine is unknown/unavailable, or the
            python scorer code does not load.
    """
    validate_job(payload, api_bases=api_bases)
    if verify_scorer and payload.scorer.kind == "python" and not payload.scorer.command_metric:
        entry = _draft_metric_entry(payload)
        # A command entry does not run the metric code, so the run's setup checks the command (SKY-738).
        if not isinstance(entry, tuple):
            function = entry.rsplit(":", 1)[1] if entry else None
            # Without a draft ascent.toml, the repository's own file can name another function.
            entry_known = entry is not None or payload.target.repo is None
            validate_scorer_code(str(payload.scorer.metric_code), entrypoint=function, entry_known=entry_known)


def _draft_metric_entry(payload: BlackboxRunRequest) -> str | tuple[str, ...] | None:
    """Read the ``[metric] entry`` of the request's draft ``ascent.toml`` (SKY-738).

    Args:
        payload: The submitted job.

    Returns:
        The entry, or ``None`` when the request has no draft ``ascent.toml``
        or the draft does not parse. The run's staging then checks the
        repository's entry.
    """
    repo = payload.target.repo
    text = repo.draft_files.get(CONSTRAINTS_FILE) if repo is not None else None
    if text is None:
        return None
    try:
        return parse_constraints(text.encode("utf-8")).metric.entry
    except ConstraintsError:
        return None


def validate_job(payload: BlackboxRunRequest | JobSpec, *, api_bases: dict[str, str | None] | None = None) -> None:
    """Check that a job's engines can run here and its native proposer settings are usable.

    Args:
        payload: A legacy request or a unified run's job spec.
        api_bases: Available saved provider endpoints.

    Raises:
        ServiceError: When the engine is unknown or unavailable, ShinkaEvolve
            has no API model, a native proposer gets custom model settings or
            no spending budget, or Auto has too few scorer runs.
    """
    main = payload.reflection_model_settings
    if main is not None:
        reflection = main.model_dump()
        reflection["token_source"] = reflection.get("token_source") or getattr(payload, "token_source", None)
        validate_byok_novelty(
            reflection,
            bool(payload.shinka and payload.shinka.novelty),
            api_bases=api_bases,
        )
    lanes = auto_engines(api_models=main is not None)
    caps = engine_capabilities()
    if payload.strategy.mode == "single":
        get_engine(str(payload.strategy.engine), caps)
        if main is None and payload.strategy.engine not in lanes and payload.strategy.engine in AUTO_ENGINES:
            raise ServiceError(SHINKA_NEEDS_API_MODEL)
    else:
        for name in lanes:
            get_engine(name, caps)
    # A loop-routed run calls the same proposer models with the same budget, so every run gets the same checks.
    models = _optimization_models(payload)
    # The proposer CLI applies the main model's effort; the extra models feed
    # ShinkaEvolve's own calls, which have no effort setting.
    allowed = [{ROUTE_KEY, "reasoning_effort"} if model is main else {ROUTE_KEY} for model in models]
    if any(
        model.temperature is not None
        or model.max_tokens is not None
        or model.base_url
        or any(key not in keys for key in model.extra)
        or model.extra.get("reasoning_effort") not in _NATIVE_EFFORTS
        for model, keys in zip(models, allowed, strict=True)
    ):
        raise ServiceError(
            "Native proposers accept a model selection; custom sampling and routing settings are unsupported."
        )
    if main is not None:
        _check_proposer_effort(payload.proposer, main.extra.get("reasoning_effort"))
    # A run backed by an execution budget keeps its allowance in the ledger
    # and is metered by the gateway route; the parent hands its guest the
    # ceiling the proposer plans against, so only a budget-less run must
    # state one here. A run with no API model spends no model money.
    if main is not None and payload.max_cost_cents is None and payload.execution_budget_id is None:
        raise ServiceError("Set a total spending budget before starting an upstream agent proposer.")
    runs = payload.budget.max_scorer_runs
    if payload.strategy.mode == "auto" and runs is not None and runs < len(lanes) + 1:
        raise ServiceError(f"Auto needs at least {len(lanes) + 1} scorer runs.")


def _check_proposer_effort(proposer: BlackboxProposer, effort: str | None) -> None:
    """Refuse an effort level the proposer harness does not support.

    A custom command has no registry entry, so it accepts every level.

    Args:
        proposer: The job's proposer.
        effort: The chosen effort level; ``None`` or an empty string keeps the harness default.

    Raises:
        ServiceError: When the harness declares its levels and ``effort`` is not one of them.
    """
    spec = REGISTRY.get(proposer.harness)
    if not effort or spec is None or spec.supported_efforts is None:
        return
    if effort not in spec.supported_efforts:
        supported = (
            f"Supported levels: {', '.join(spec.supported_efforts)}."
            if spec.supported_efforts
            else "It takes no effort level."
        )
        raise ServiceError(f"The {proposer.harness} proposer does not support the '{effort}' effort level. {supported}")


@dataclass
class FinalRun:
    """One version's fresh scores from the final run, outside the optimization budget."""

    # ``None`` when the metric crashed on any case (a metric error) or the
    # version's ``[run]`` entry failed on one: a crash is not a measurement, so
    # the version has no score at all (SKY-350, SKY-751).
    score: float | None
    feedback: str | None
    named: dict[str, BlackboxNamedScore]
    # Per case ``(score, feedback)``; empty when the run has no cases. A case
    # with no score has its error text, or its "Run failed" text, as feedback.
    cases: list[tuple[float | None, str]] = field(default_factory=list)
    runs: int = 0
    # Per case, the trusted observation of the run stage (time, model calls,
    # service cost); ``None`` where the scorer does not measure one.
    observations: list[dict[str, Any] | None] = field(default_factory=list)
    # Error text of each run that failed: a metric error, or, on a repository
    # run, the traceback of the version's own failed run (SKY-221). The
    # traceback is stored without its "Run failed: " prefix.
    failures: list[str] = field(default_factory=list)
    # How many cases returned each named score. ``named`` holds a name's mean
    # but cannot show that some cases left the name out (SKY-692).
    named_cases: dict[str, int] = field(default_factory=dict)
    # Whether the version's ``[run]`` entry failed on any case, not only the
    # metric: only that makes the starting code lose to a scored version (SKY-751).
    run_failed: bool = False


def _raise_if_every_run_failed(final: FinalRun | None, label: str) -> None:
    """Fail the run when a version failed on every case of its final run (SKY-221).

    The run checks the reported version after the search. A version that
    failed everywhere has no real score, so the run must not end as a success.
    A valid 0.0 score is not a failure, and some failed cases keep the run and
    its score; the response reports their count.

    Args:
        final: The version's final run, if it had one.
        label: What the version is, for the error message.

    Raises:
        ServiceError: When every run of ``final`` failed; names the most common cause.
    """
    if final is None or not final.runs:
        return
    if len(final.failures) < final.runs:
        if final.failures:
            logger.warning("%s failed on %d of %d run(s)", label, len(final.failures), final.runs)
        return
    lines = [failure.strip().splitlines() or [""] for failure in final.failures]
    cause, count = Counter(text[-1].strip()[:500] for text in lines).most_common(1)[0]
    raise ServiceError(
        f"The {label} failed on every case ({final.runs} of {final.runs}), so the run has no valid score. "
        f"Most common cause ({count} of {final.runs}): {cause or METRIC_ERROR}"
    )


def _mean_named_scores(side_infos: list[dict[str, Any]]) -> dict[str, BlackboxNamedScore]:
    """Average each named score over the cases, keeping what each case said about it.

    Args:
        side_infos: The scorer's side info on each case, in case order.

    Returns:
        Each name's mean score; its feedback verbatim with one case, else one
        ``Case n: ...`` line per case that has feedback, capped like any
        feedback text. A case that failed (its side info is an ``error``)
        counts as 0 on every name, as it does in the total, so a failure never
        vanishes from the parts.
    """
    collected: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for position, side_info in enumerate(side_infos, start=1):
        for name, entry in named_scores(side_info).items():
            collected.setdefault(name, []).append((position, entry))
    failed = [i for i, side_info in enumerate(side_infos) if side_info.get("error") and not named_scores(side_info)]
    merged: dict[str, BlackboxNamedScore] = {}
    for name, entries in collected.items():
        if len(side_infos) == 1:
            feedback = entries[0][1]["feedback"]
        else:
            feedback = "\n".join(
                f"Case {position}: {entry['feedback']}" for position, entry in entries if entry["feedback"]
            )
        merged[name] = BlackboxNamedScore(
            score=sum(entry["score"] for _, entry in entries) / (len(entries) + len(failed)),
            feedback=feedback[:MINIBATCH_FEEDBACK_CHAR_CAP],
        )
    return merged


def _final_run(
    scorer: ScorerFn,
    candidate: Candidate,
    cases: list[Any],
    *,
    label: str,
    phase: str,
    case_offset: int = 0,
) -> FinalRun:
    """Score ``candidate`` afresh on every case, or once without cases, outside the budget.

    The optimization run picks the winner; this separate run measures the
    starting point and the winner the same way so their scores compare
    like for like, just as GEPA reports its final candidate.

    Args:
        scorer: The run's scorer.
        candidate: The version to score.
        cases: The run's cases; empty to score the version on its own.
        label: What the candidate is, for logs and the error message.
        phase: Which pass this is: ``PHASE_BASELINE`` or ``PHASE_FINAL``.
        case_offset: Added to each case's index in the usage records, so the
            held-out pass does not overwrite the selection pass's records.

    Returns:
        The mean score, the feedback and named scores, and each case's result.
        The score is ``None``, and the named scores empty, when any case has
        no score. ``failures`` holds the error text of each such case: metric
        errors, and on a repository run the failed runs.

    Raises:
        ServiceError: When the scorer fails on the candidate.
    """
    targets: list[Any] = cases or [None]
    observed = getattr(scorer, "score_observed", None)

    def score_case(numbered: tuple[int, Any]) -> tuple[float | None, dict[str, Any], dict[str, Any] | None]:
        """Score ``candidate`` on one case and log the result.

        Args:
            numbered: The case's 1-based position and the case itself.

        Returns:
            The score (``None`` when the case has no score), side information
            and trusted observation for that case.
        """
        position, case = numbered
        stage = STAGE_BASELINE if phase == PHASE_BASELINE else STAGE_EVALUATION
        index = str(case_offset + position - 1)
        observation: dict[str, Any] | None = None
        with usage_scope(stage=stage, case=index if cases else None):
            if callable(observed):
                score, side_info, observation = observed(candidate, case)
            else:
                score, side_info = scorer(candidate, case)
        # Per-case heartbeats at DEBUG surface only in the Logs tab's verbose view.
        if score is None or is_metric_error(side_info):
            error = side_info.get("error")
            status = side_info.get(STATUS_KEY) or METRIC_ERROR
            logger.debug("%s final run %d/%d %s: %s", label, position, len(targets), status, error)
            return None, side_info, observation
        logger.debug("%s final run %d/%d score=%.3f", label, position, len(targets), score)
        return score, side_info, observation

    started = time.perf_counter()
    try:
        logger.info("final run: scoring the %s on %d case(s)", label, len(cases))
        scored = run_on_pool(
            Phase.RUN,
            [functools.partial(score_case, numbered) for numbered in enumerate(targets, start=1)],
            1,
        )
    # An interruption, such as an engine loop's scorer outage, must reach the worker as one, so the run requeues.
    except (BudgetError, UsagePendingError, UnpricedOperationError, InfrastructureInterruptionError):
        raise
    except ServiceError as exc:
        raise ServiceError(f"scorer failed on the {label}: {exc}") from exc
    except Exception as exc:
        raise ServiceError(f"scorer failed on the {label}: {type(exc).__name__}: {exc}") from exc
    side_infos = [side_info for _, side_info, _ in scored]
    feedbacks = [
        str(side_info.get(FEEDBACK_KEY) or (side_info.get("error") if score is None else "") or "")
        for score, side_info, _ in scored
    ]
    errors = [
        # Pending rule-judge notes can come before the failure text.
        feedback.rpartition(RUN_FAILED)[2]
        if side_info.get(STATUS_KEY) == RUN_FAILED_STATUS
        else str(side_info.get("error") or METRIC_ERROR)
        for (score, side_info, _), feedback in zip(scored, feedbacks, strict=True)
        if score is None
    ]
    elapsed = time.perf_counter() - started
    mean: float | None = None
    if errors:
        kind = next(str(side_info.get(STATUS_KEY) or METRIC_ERROR) for score, side_info, _ in scored if score is None)
        logger.warning("%s has no score: %s on %d of %d run(s): %s", label, kind, len(errors), len(scored), errors[0])
    else:
        mean = sum(score for score, _, _ in scored if score is not None) / len(scored)
        logger.info("%s scored %.3f over %d run(s) in %.0fs", label, mean, len(scored), elapsed)
    return FinalRun(
        score=mean,
        feedback=None if cases else feedbacks[0],
        named={} if errors else _mean_named_scores(side_infos),
        named_cases={} if errors else Counter(name for side_info in side_infos for name in named_scores(side_info)),
        cases=[(score, feedback) for (score, _, _), feedback in zip(scored, feedbacks, strict=True)] if cases else [],
        runs=len(scored),
        observations=[observation for _, _, observation in scored] if cases else [],
        failures=errors,
        run_failed=any(score is None and is_run_failed(side_info) for score, side_info, _ in scored),
    )


def _case_results(baseline: FinalRun | None, best: FinalRun | None) -> list[BlackboxCaseResult]:
    """Pair the final run's per-case scores of the starting point and the winner.

    Args:
        baseline: The starting point's final run, if it had one.
        best: The winner's final run, if it had one.

    Returns:
        One row per case; empty when the run has no cases.
    """
    count = max(len(baseline.cases) if baseline else 0, len(best.cases) if best else 0)
    rows = []
    for index in range(count):
        before = baseline.cases[index] if baseline and index < len(baseline.cases) else None
        after = best.cases[index] if best and index < len(best.cases) else None
        before_observed = baseline.observations[index] if baseline and index < len(baseline.observations) else None
        after_observed = best.observations[index] if best and index < len(best.observations) else None
        rows.append(
            BlackboxCaseResult(
                index=index,
                baseline_score=before[0] if before else None,
                best_score=after[0] if after else None,
                baseline_feedback=before[1] if before else None,
                best_feedback=after[1] if after else None,
                baseline_observation=before_observed,
                best_observation=after_observed,
            )
        )
    return rows


def _reaches(value: float, bound: float) -> bool:
    """Tell whether ``value`` is equal to or above ``bound``.

    Args:
        value: The measured score; finite.
        bound: The target or limit from ``ascent.toml``.

    Returns:
        True when ``value`` is above ``bound`` or equal to it within float rounding.
    """
    # A mean of equal case scores can land one rounding step below the number in the file.
    return value >= bound or math.isclose(value, bound, rel_tol=1e-9, abs_tol=1e-12)


def _improvement(baseline: float, optimized: float, direction: str) -> float:
    """Return how much ``optimized`` beat ``baseline``: positive when the run got better.

    Args:
        baseline: The starting point's score.
        optimized: The reported version's score.
        direction: ``"maximize"`` or ``"minimize"`` (SKY-750).

    Returns:
        ``optimized - baseline`` for a maximize run, ``baseline - optimized`` for a minimize run.
    """
    return baseline - optimized if direction == MINIMIZE else optimized - baseline


def _outcome_verdict(outcome: dict[str, Any], best: FinalRun | None) -> dict[str, Any]:
    """Judge the ``[outcome]`` target and limits of ``ascent.toml`` on the reported final run.

    The engine may stop on its search-time score; this verdict uses the final
    run of the reported version, so the search can stop and the target still
    fail. The verdict only reports: it never changes what the run publishes.

    Args:
        outcome: The snapshot's ``{"target": float | None, "require": {name: limit}, "direction": str}``,
            with ``"scores": {name: direction}`` when ``[metric.scores]`` names directions.
        best: The reported version's final run, if it had one.

    Returns:
        ``target`` and ``target_reached`` when the file sets a target (for a
        minimize run, a score equal to or below it reaches it), and
        ``requirements_passed`` and ``failed_requirements`` when it sets limits.
        A limit is a minimum for a maximize named score and a maximum for a
        minimize one; a name with no direction maximizes (SKY-775).
        A version with no final score reaches no target and passes no limit.
        A score that is not a finite number reaches nothing and is stored as
        ``None``, because this dict is stored without ``finite_json``.
    """
    score = best.score if best else None
    verdict: dict[str, Any] = {}
    if outcome.get("target") is not None:
        target = float(outcome["target"])
        # Only the total score follows ``[metric] direction`` (SKY-750); named scores follow [metric.scores].
        sign = -1.0 if outcome.get("direction") == MINIMIZE else 1.0
        reached = score is not None and math.isfinite(score) and _reaches(sign * score, sign * target)
        verdict.update(target=target, target_reached=reached)
    limits = outcome.get("require") or {}
    if limits:
        directions = outcome.get("scores") or {}
        failed = []
        for name, limit in limits.items():
            direction = MINIMIZE if directions.get(name) == MINIMIZE else MAXIMIZE
            sign = -1.0 if direction == MINIMIZE else 1.0
            entry = best.named.get(name) if best and score is not None else None
            if score is None:
                reason = f"The final run has no score, so {name!r} has no value."
            elif best is None or entry is None:
                reason = f"The metric returned no score named {name!r}."
            elif (returned := best.named_cases.get(name, 0)) < best.runs:
                reason = f"The metric returned {name!r} on only {returned} of {best.runs} cases."
            elif not math.isfinite(entry.score):
                reason = f"The metric returned a value for {name!r} that is not a finite number."
            elif not _reaches(sign * entry.score, sign * float(limit)):
                # Twelve digits always show the gap: ``_reaches`` passes anything closer than that.
                side = "above its maximum" if direction == MINIMIZE else "below its minimum"
                reason = f"{name!r} scored {entry.score:.12g}, {side} {float(limit):.12g}."
            else:
                continue
            value = entry.score if entry and math.isfinite(entry.score) else None
            failed.append(
                {"name": name, "direction": direction, "limit": float(limit), "value": value, "reason": reason}
            )
        verdict.update(requirements_passed=not failed, failed_requirements=failed)
    return verdict


# Side info persisted with the version history is capped so a run whose scorer
# returns renders for every version cannot bloat the job row; images are shed
# from the weakest versions first and the best version always keeps its own.
VERSION_SIDE_INFO_BYTE_CAP = 3_000_000


# SKY-750: engine events and engine metadata carry engine-scale scores under
# these keys; a minimize run must show the metric's own scores. Side info
# (``scores``, ``infos``) and named scores hold the scorer's own numbers, so
# they are left alone.
_ENGINE_SCORE_KEYS = frozenset(
    {
        "score",
        "best_score",
        "val_score",
        "best_val_score",
        "parent_score",
        "proposal_score",
        "average_score",
        "development_score",
    }
)
_SCORER_OWNED_KEYS = frozenset({"scores", "infos", "side_info", "scorer_feedback", "named_scores"})


def _raw_engine_scores(value: Any, server: EvalServer) -> Any:
    """Copy an engine payload with each engine-scale score turned back into the metric's own score.

    Args:
        value: A progress payload, engine metadata, or a part of one.
        server: The run's root eval server, which knows the run's direction.

    Returns:
        The same shape; a number under a key of :data:`_ENGINE_SCORE_KEYS` is
        unchanged for a maximize run and negated for a minimize run.
    """
    if not server.minimizes:
        return value
    if isinstance(value, dict):
        return {
            key: (
                server.raw_score(item)
                if key in _ENGINE_SCORE_KEYS and isinstance(item, int | float) and not isinstance(item, bool)
                else item
                if key in _SCORER_OWNED_KEYS
                else _raw_engine_scores(item, server)
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_raw_engine_scores(item, server) for item in value]
    return value


def _validation_scores(lanes: list[LaneOutcome]) -> dict[str, float]:
    """Collect each candidate's validation-set score from the lanes that recorded lineage.

    A candidate seen by more than one lane (the continue lane re-scores the
    winner's best as its seed) takes the later lane's score, matching the
    lane the Overview tree shows.

    Args:
        lanes: Every lane the strategy ran, in execution order.

    Returns:
        Validation score per :func:`candidate_key`; empty when no lane kept lineage.
    """
    scores: dict[str, float] = {}
    for lane in lanes:
        for node in lane.metadata.get("candidate_tree", []):
            if node.get("val_score") is not None:
                scores[candidate_key(node["candidate"])] = float(node["val_score"])
    return scores


def _version_history(server: EvalServer, val_scores: dict[str, float] | None = None) -> list[BlackboxVersion]:
    """Turn the eval server's records into the persisted version history, with the metric's own scores.

    Args:
        server: The run's root eval server.
        val_scores: Raw validation-set score per :func:`candidate_key` from the
            engines that recorded lineage; a version with one shows it as its
            ``score`` instead of the running mean.

    Returns:
        One entry per distinct version in first-seen order, side info made
        JSON-safe and trimmed to :data:`VERSION_SIDE_INFO_BYTE_CAP` in total.
        A version with a case that has no score has no score, and its side
        info carries the error text and ``status: metric_error``, or
        ``status: run_failed`` when its ``[run]`` entry failed (SKY-751).
    """
    val_scores = val_scores or {}
    versions = [
        BlackboxVersion(
            candidate=record.candidate,
            score=None
            if record.metric_error is not None
            else val_scores.get(candidate_key(record.candidate), server.raw_score(record.mean_score)),
            mean_score=server.raw_score(record.mean_score),
            evals=record.count,
            first_run=record.first_eval,
            side_info=json.loads(
                json.dumps(
                    record.side_info
                    if record.metric_error is None
                    else {
                        **record.side_info,
                        "error": record.metric_error,
                        "status": RUN_FAILED_STATUS if record.run_failed else METRIC_ERROR,
                    },
                    default=side_info_json_default,
                )
            ),
        )
        for record in server.history
    ]
    sizes = [len(json.dumps(version.side_info)) for version in versions]
    total = sum(sizes)
    # An unscored version ranks below every scored one, whatever the sign of
    # the scores; the engine scale puts the best version last in both directions.
    weakest_first = sorted(
        range(len(versions)),
        key=lambda i: (
            float("-inf") if versions[i].score is None else server.raw_score(versions[i].score),
            versions[i].first_run,
        ),
    )
    for i in weakest_first[:-1]:
        if total <= VERSION_SIDE_INFO_BYTE_CAP:
            break
        versions[i].side_info = without_images(versions[i].side_info)
        total -= sizes[i] - len(json.dumps(versions[i].side_info))
    return versions


def _progress_listener(
    progress_callback: ProgressCallback | None, capped: bool
) -> Callable[[EvalServer, float | None], None]:
    """Build the eval-server listener that reports scorer-run progress.

    Args:
        progress_callback: The job's progress sink, if any.
        capped: Whether the run has a scorer-run cap. Without one the events
            carry the count only, every few runs, and no total or percent.

    Returns:
        A listener for ``EvalServer(on_eval=...)``.
    """

    def on_eval(server: EvalServer, score: float | None) -> None:
        """Emit a throttled ``optimizer_progress`` event.

        Args:
            server: The run's root eval server.
            score: The score just recorded, or ``None`` after a metric error.
        """
        if progress_callback is None:
            return
        if capped:
            step = max(1, server.max_evals // _PROGRESS_EVENTS)
            if server.used % step and server.used != server.max_evals:
                return
            total, percent = server.max_evals, round(100.0 * server.used / server.max_evals, 1)
        else:
            # The server's MAX_SCORER_RUNS is no real total, so no event shows it (SKY-1032).
            if server.used != 1 and server.used % _UNCAPPED_PROGRESS_STEP:
                return
            total, percent = None, None
        progress_callback(
            PROGRESS_OPTIMIZER,
            {
                TQDM_DESC_KEY: "scorer runs",
                TQDM_TOTAL_KEY: total,
                TQDM_N_KEY: server.used,
                TQDM_PERCENT_KEY: percent,
                "last_score": score,
                "best_score": server.raw_score(server.best_score),
            },
        )

    return on_eval


def _without_unscored(
    progress_callback: ProgressCallback | None, server: EvalServer | None = None
) -> ProgressCallback | None:
    """Wrap the job's progress sink so engine events never show an unscored value.

    SKY-367: the pinned upstream engines get ``-inf`` for a metric error case
    and report it, or a mean it made ``-inf``, as a score (the GEPA state
    watcher and the native runtime's candidate events too); users must see
    no score instead.

    Args:
        progress_callback: The job's progress sink, if any.
        server: The run's root eval server; with one, a minimize run's
            engine-scale scores go out as the metric's own scores (SKY-750),
            and its candidate events say ``direction`` so the worker's
            readers (notifications, recovery) pick the lowest score.

    Returns:
        A sink that nulls every non-finite number in the payload, or ``None``
        without a sink.
    """
    if progress_callback is None:
        return None

    def sink(event: str, metrics: dict[str, Any]) -> None:
        """Forward ``event`` with the non-finite numbers replaced.

        Args:
            event: The progress event name.
            metrics: Its payload.
        """
        if server is not None and server.minimizes:
            metrics = _raw_engine_scores(metrics, server)
            if event == PROGRESS_CANDIDATE:
                metrics = {**metrics, "direction": MINIMIZE}
        progress_callback(event, finite_json(metrics))

    return sink


def _reflection_caller(lm: dspy.LM) -> tuple[Callable[[str | list[dict[str, Any]]], str], list[float]]:
    """Wrap the reflection model in the callable the engines drive.

    GEPA hands over chat messages instead of text when the scorer's side
    information carries rendered images (``Image``), so a vision-capable
    reflection model sees what it is improving. Every call is timed here —
    the one choke point all engines go through — rather than via DSPy
    callbacks, which would not fire for non-``dspy.LM`` doubles and depend
    on context propagation into lane workers.

    Args:
        lm: The reflection model.

    Returns:
        A callable returning the model's first completion as text, and the
        list its per-call wall-clock durations (ms) accumulate into.
    """
    durations_ms: list[float] = []

    class ReflectionCaller:
        """Expose measured proposer spend to upstream's native cost stopper."""

        @property
        def lm(self) -> dspy.LM:
            """Return the metered model itself."""
            return lm

        @property
        def total_cost(self) -> float:
            """Return the provider cost represented by the model's usage history."""
            return raw_cost_usd(model_usages_from_history(lm) or [])

        def __call__(self, prompt: str | list[dict[str, Any]]) -> str:
            """Call the selected optimization model and record its duration.

            Args:
                prompt: Text or multimodal messages generated by upstream.

            Returns:
                The first completion text.
            """
            started = time.monotonic()
            try:
                # Best-of-N calls from its own server threads, so the tags are set here, not inherited.
                with usage_scope(stage=STAGE_TRAINING, caller=CALLER_REFLECTION):
                    completions = lm(messages=prompt) if isinstance(prompt, list) else lm(prompt)
            finally:
                durations_ms.append((time.monotonic() - started) * 1000.0)
            first = completions[0]
            # DSPy returns a dict, not text, when the model also sends its reasoning (SKY-774).
            return str((first.get("text") or "") if isinstance(first, dict) else first)

    return ReflectionCaller(), durations_ms


def _reflection_activity(durations_ms: list[float]) -> LMActivity | None:
    """Fold reflection-call timings into the shared ``LMActivity`` shape.

    Black-box engines only drive the reflection model inside the
    optimization loop, so every call lands in the ``training`` stage and the
    ``generation`` matrix stays empty.

    Args:
        durations_ms: Wall-clock duration of each reflection call.

    Returns:
        A one-stage activity matrix, or ``None`` when the engine never
        called the reflection model.
    """
    if not durations_ms:
        return None
    avg_ms = round(sum(durations_ms) / len(durations_ms), 1)
    return LMActivity(reflection={STAGE_TRAINING: LMStageStats(calls=len(durations_ms), avg_response_time_ms=avg_ms)})


def run_blackbox_optimization(
    payload: BlackboxRunRequest,
    *,
    artifact_id: str,
    progress_callback: ProgressCallback | None = None,
    gepa_log_dir_path: str | None = None,
    evaluator_route: dict[str, str] | None = None,
    repo_snapshot: dict[str, Any] | None = None,
    loop: LoopBinding | None = None,
) -> BlackboxRunResponse:
    """Run one legacy black-box job end to end.

    Args:
        payload: The submitted job.
        artifact_id: Job id, used to name the workspace.
        progress_callback: The job's progress sink, if any.
        gepa_log_dir_path: Workspace for engine state; a temp dir when unset.
        evaluator_route: Opaque parent route for the selected external evaluator.
        repo_snapshot: A repository run's packed tree, as uploaded into this box.
        loop: The worker's engine loop, for a run that :func:`has_loop_route` sends there.

    Returns:
        The best version with the final run's baseline and optimized scores.

    Raises:
        ServiceError: When the target is not a repository, the parent sent no
            scorer route or repository, the scorer fails on the starting point,
            or the reported version failed on every final case.
    """
    started = time.perf_counter()
    # A stored text or agent run loads for its history, but it never runs again (SKY-834).
    if payload.target.kind != BLACKBOX_TARGET_REPO:
        raise ServiceError(TARGET_RETIRED)
    validate_blackbox_payload(
        payload,
        verify_scorer=payload.execution_budget_id is None
        and not any(ROUTE_KEY in model.extra for model in _optimization_models(payload)[:1]),
    )
    if not evaluator_route:
        raise ServiceError("A repository run is scored only by its trusted parent.")
    # The engine loop reads the worker's archive; only a guest box gets the tree in chunks.
    if not repo_snapshot or not repo_snapshot.get("archive" if loop is not None else "chunks"):
        raise ServiceError("A repository run needs the repository its parent fetched.")
    base_scorer: JobScorer = RemoteScorer(
        REPO_SCORER_URL,
        secret=None,
        timeout_seconds=payload.scorer.timeout_seconds + SETUP_ALLOWANCE_SECONDS,
        protected_route=evaluator_route,
        label="repository scorer",
        trusted_reply=True,
    )
    cases = list(payload.cases or [])
    splits = legacy_case_splits(cases, payload.seed, payload.split)
    # The parent's run record (SKY-694) reads these positions; a run with no cases has no split.
    case_split = {CASE_SPLIT_KEY: case_split_positions(cases, splits, payload.seed)} if cases else {}
    try:
        response = run_job(
            job_spec_from_payload(payload),
            base_scorer,
            splits,
            artifact_id=artifact_id,
            started=started,
            progress_callback=progress_callback,
            gepa_log_dir_path=gepa_log_dir_path,
            repo_snapshot=repo_snapshot,
            loop=loop,
        )
    except BudgetReached as exc:
        if isinstance(exc.result, BlackboxRunResponse):
            exc.result.details.update(case_split)
        raise
    response.details.update(case_split)
    return response


def run_job(
    job: JobSpec,
    base_scorer: Any,
    splits: CaseSplits,
    *,
    artifact_id: str,
    started: float,
    progress_callback: ProgressCallback | None,
    gepa_log_dir_path: str | None,
    repo_snapshot: dict[str, Any] | None = None,
    loop: LoopBinding | None = None,
) -> BlackboxRunResponse:
    """Run a job over an already-built scorer and close the scorer afterwards.

    Args:
        job: The job's plumbing settings.
        base_scorer: The job's scorer (``close()`` is called here).
        splits: The job's train, validation and held-out test cases.
        artifact_id: Job id, used to name the workspace.
        started: When the run began, for the elapsed time.
        progress_callback: The job's progress sink, if any.
        gepa_log_dir_path: Workspace for engine state; a temp dir when unset.
        repo_snapshot: A repository run's packed tree, as uploaded into this box.
        loop: The worker's engine loop, if the run uses it.

    Returns:
        The best version with the final run's baseline and optimized scores.

    Raises:
        BudgetReached: When the run's budget stopped it; ``result`` carries
            the partial response.
        ServiceError: When the reported version failed on every final case.
    """
    try:
        return _run_job(
            job,
            base_scorer,
            splits,
            artifact_id=artifact_id,
            started=started,
            progress_callback=progress_callback,
            gepa_log_dir_path=gepa_log_dir_path,
            repo_snapshot=repo_snapshot,
            loop=loop,
        )
    except BudgetReached as exc:
        exc.evidence.setdefault("candidate_origin", None)
        exc.evidence.setdefault("final_evaluation_completed", False)
        exc.evidence.setdefault("final_evaluation_reason", "budget_reached")
        raise
    finally:
        try:
            base_scorer.close()
        except UsagePendingError:
            # The parent ledger retains this hold and publishes pending billing.
            # Do not replace an evaluated result or its original control signal.
            logger.info("Scorer sandbox final usage is pending reconciliation")


def _combined_usage(
    lms: list[Any], native: NativeOptions | None, *, excluded_native_models: frozenset[str] = frozenset()
) -> list[ModelUsage]:
    """Preserve each native model's identity when combining token accounting.

    Args:
        lms: Metered models and scorer ledgers.
        native: Shared native usage collector, if the recipe uses one.
        excluded_native_models: Native model IDs whose usage does not count toward this total.

    Returns:
        One usage row per model across both transports, with any reported cost
        the metered models recorded.
    """
    usages = list(model_usages_from_history(*lms) or [])
    if native is not None:
        with native.usage_lock:
            snapshot = {model: dict(counts) for model, counts in native.usage_by_model.items()}
        usages.extend(
            ModelUsage(
                model=model,
                input_tokens=counts.get("prompt_tokens", 0),
                output_tokens=counts.get("completion_tokens", 0),
            )
            for model, counts in snapshot.items()
            if model not in excluded_native_models
        )
    return combine_usages(usages)


def _run_job(
    job: JobSpec,
    base_scorer: Any,
    splits: CaseSplits,
    *,
    artifact_id: str,
    started: float,
    progress_callback: ProgressCallback | None,
    gepa_log_dir_path: str | None,
    repo_snapshot: dict[str, Any] | None = None,
    loop: LoopBinding | None = None,
) -> BlackboxRunResponse:
    """Run the job over an already-built scorer; see :func:`run_job`.

    Engines search on the train cases and may select on the validation
    cases; the final run picks between the starting point and the winner on
    the validation cases (train when there are none) and reports both on the
    held-out test cases.

    Args:
        job: The job's plumbing settings.
        base_scorer: The job's scorer, closed by the caller.
        splits: The job's train, validation and held-out test cases.
        artifact_id: Job id, used to name the workspace.
        started: When the run began, for the elapsed time.
        progress_callback: The job's progress sink, if any.
        gepa_log_dir_path: Workspace for engine state; a temp dir when unset.
        repo_snapshot: A repository run's packed tree, as uploaded into this box.
        loop: The worker's engine loop, if the run uses it. Each scorer call, the final runs too, is then one
            loop step, so a resume replays the run's evaluations; the run's end checks the replay.

    Returns:
        The best version with the final run's baseline and optimized scores.

    Raises:
        ServiceError: When the reported version failed on every final case.
    """
    scorer: ScorerFn = base_scorer
    target = job.target
    caps = engine_capabilities()
    if loop is not None:
        scorer = loop.scorer(scorer)
    counts = splits.counts
    logger.info(
        "cases: %d train, %d validation, %d held out; selecting on %s, reporting on %s",
        counts.train,
        counts.val,
        counts.test,
        counts.selection_split,
        counts.report_split,
    )
    # One Best-of-N attempt scores every train case. A smaller limit starts no attempt, and the run then ends
    # as a success that changed nothing.
    run_cap = job.budget.max_scorer_runs
    best_of_n = job.strategy.mode == "single" and job.strategy.engine == BLACKBOX_ENGINE_BEST_OF_N
    if best_of_n and run_cap is not None and run_cap < counts.train:
        raise ServiceError(
            f"Best-of-N needs at least {counts.train} scorer runs for one attempt, and the limit is {run_cap}. "
            "Raise the scorer run limit, then start the run again."
        )
    # A run stored before SKY-750 has no direction in its snapshot, so it maximizes.
    outcome_rules = (repo_snapshot or {}).get("outcome") or {}
    direction = outcome_rules.get("direction") or MAXIMIZE
    server = EvalServer(
        warn_once_without_feedback(scorer),
        max_evals=job.budget.max_scorer_runs or MAX_SCORER_RUNS,
        on_eval=_progress_listener(progress_callback, capped=job.budget.max_scorer_runs is not None),
        direction=direction,
        score_directions=outcome_rules.get("scores") or {},
        uncapped=job.budget.max_scorer_runs is None,
    )
    engine_progress = _without_unscored(progress_callback, server)
    seed_candidate = job.seed_candidate

    main_model = job.reflection_model_settings
    byok_reflection = main_model is not None and main_model.token_source == "byok"
    lm: dspy.LM | None = None
    reflection_lm: Callable[[str | list[dict[str, Any]]], str] | None = None
    reflection_durations_ms: list[float] = []
    token_budget = None
    budget_route = None
    if main_model is None:
        # The loop's own model client asks the user's CLI, so this run has no gateway and no model money.
        if loop is None:
            raise ServiceError(CLI_RUN_NEEDS_LOOP)
        gateway: GatewayConfig | None = GatewayConfig(url="", api_key="")
        model_name = cli_model_name(str(job.proposer.subscription_cli), job.proposer.subscription_model)
        effort: Any = job.proposer.subscription_effort
    else:
        lm = build_language_model(main_model, disable_cache=True)
        reflection_lm, reflection_durations_ms = _reflection_caller(lm)
        if job.max_cost_cents is not None and not byok_reflection:
            token_budget = job.max_cost_cents * CENT_USD_VALUE / usage_markup()
        # The harness step and the refusals read these options: the gateway, the harness and its settings (SKY-1090).
        budget_route = main_model.extra.get(ROUTE_KEY)
        gateway = (
            GatewayConfig(url=budget_route["url"], api_key=budget_route["token"])
            if budget_route
            else gateway_from_settings(settings)
        )
        model_name = budget_route["model"] if budget_route else main_model.name
        effort = main_model.extra.get("reasoning_effort")
    if gateway is None or (main_model is not None and token_budget is None and not byok_reflection):
        raise ServiceError("The upstream proposer needs a gateway and a total spending budget.")
    active_runtime = current_sandbox_runtime()
    native_options = NativeOptions(
        shinka=(job.shinka or BlackboxShinkaSettings()).model_dump(),
        shinka_models=_shinka_models(job, gateway),
        shinka_embedding=_shinka_embedding(job, gateway),
        runtime=job.proposer_runtime,
        sandbox_runtime=active_runtime,
        model=model_name,
        gateway=gateway,
        budget_route=budget_route,
        max_token_cost=token_budget,
        proposer=job.proposer,
        reasoning_effort=effort if isinstance(effort, str) and effort else None,
        api_models=main_model is not None,
        repo=(
            {
                # The engine loop reads the worker's archive, so its snapshot has no chunks.
                "chunks": [str(Path(chunk).resolve()) for chunk in repo_snapshot.get("chunks") or ()],
                "editable_paths": list(target.repo.editable_paths),
                "readonly_paths": list(repo_snapshot.get("readonly_paths") or ()),
                "constrained": bool(repo_snapshot.get("constrained")),
                "proposer_hosts": list(repo_snapshot.get("proposer_hosts") or ()),
                "hidden_hashes": dict(repo_snapshot.get("hidden_hashes") or {}),
                "file_proposer": bool(repo_snapshot.get("file_proposer")),
                "proposer_setup": list(repo_snapshot.get("proposer_setup") or ()),
                "proposer_mcp": [dict(server) for server in repo_snapshot.get("proposer_mcp") or ()],
            }
            if target.repo is not None and repo_snapshot is not None
            else None
        ),
    )

    task = Task(
        seed_candidate=seed_candidate,
        objective=job.objective,
        background=job.background,
        cases=list(splits.train),
        valset=list(splits.val),
        context=job.context,
    )
    # A run stored before SKY-691 has no ``[outcome]`` in its snapshot; its
    # retired ``budget.stop_at_score`` stays its stop score.
    outcome_target = outcome_rules.get("target")
    fields: dict[str, Any] = {
        "native_options": native_options,
        "proposer_token_budget_usd": token_budget,
        "seed": job.seed or 0,
        # The engines stop on their own scale, so a minimize run stops at the negated target.
        "stop_at_score": server.raw_score(outcome_target)
        if outcome_target is not None
        else job.budget._legacy_stop_at_score,
        "max_iterations": job.budget.max_iterations,
        "progress_callback": engine_progress,
    }
    if native_options.repo is not None:
        fields["proposer"] = HarnessProposer()
    # The loop gives its own model and run directory, so that each step has one place in its log.
    if loop is not None:
        ctx = loop.context(**fields)
    elif reflection_lm is not None:
        ctx = EngineContext(
            reflection_lm=reflection_lm,
            run_dir=gepa_log_dir_path or tempfile.mkdtemp(prefix=f"app-blackbox-{artifact_id}-"),
            **fields,
        )
    else:
        raise ServiceError(CLI_RUN_NEEDS_LOOP)
    # The scorer's own model calls are part of the run: they count toward
    # the cost ceiling and the usage the worker bills.
    scorer_usage = getattr(base_scorer, "usage", None)
    lms = ([] if lm is None else [lm]) + ([] if scorer_usage is None else [scorer_usage])
    billable_lms = ([] if lm is None or byok_reflection else [lm]) + (
        [] if scorer_usage is None or job.scorer_token_source == "byok" else [scorer_usage]
    )
    native_sources: dict[str, set[str]] = {}
    for config in _optimization_models(job):
        route = config.extra.get(ROUTE_KEY) or {}
        model = route.get("model", config.name)
        native_sources.setdefault(model, set()).add(config.token_source)
    excluded_native_models = frozenset(model for model, sources in native_sources.items() if sources == {"byok"})
    callbacks = (
        [CostCeilingCallback(job.max_cost_cents, *billable_lms)]
        if job.max_cost_cents is not None and job.execution_budget_id is None
        else []
    )
    if callbacks:

        def check_budget() -> None:
            """Stop engine boundaries even when DSPy has caught a callback exception."""
            if (
                cents_for_usage(
                    _combined_usage(billable_lms, native_options, excluded_native_models=excluded_native_models)
                )
                >= job.max_cost_cents
            ):
                raise BudgetReached("The run's total spending budget has been reached.")

        ctx.check_budget = check_budget

        def remaining_cost_usd() -> float:
            """Return the run allowance after measured model usage across every lane."""
            spent = raw_cost_usd(
                _combined_usage(billable_lms, native_options, excluded_native_models=excluded_native_models)
            )
            return max(0.0, job.max_cost_cents * CENT_USD_VALUE / usage_markup() - spent)

        ctx.remaining_cost_usd = remaining_cost_usd
    iterations = f", up to {job.budget.max_iterations} iteration(s)" if job.budget.max_iterations else ""
    logger.info(
        "optimizing: mode=%s engine=%s, budget %d scorer run(s)%s",
        job.strategy.mode,
        job.strategy.engine or BLACKBOX_STRATEGY_AUTO,
        server.max_evals,
        iterations,
    )
    selection_scope = "validation" if splits.val else "training"
    stop: BudgetReached | None = None
    try:
        with dspy.context(callbacks=callbacks):
            result, lanes = run_strategy(job.strategy, task, server, ctx, engine_progress, caps=caps)
    except BudgetReached as exc:
        stop = exc
        result = exc.result
        lanes = exc.evidence.pop("_lanes", [])
        if result is None and seed_candidate is not None:
            # The Result stays on the engine scale, like an engine's own; the evidence is raw.
            seed_score = server.mean_score(seed_candidate)
            result = Result(
                best_candidate=seed_candidate,
                best_score=seed_score,
                total_evals=server.used,
                metadata={"selection_source": "seed"},
            )
            exc.evidence.update(
                selection_scope=selection_scope, selection_score=server.raw_score(seed_score), candidate_origin="seed"
            )
        elif result is None:
            raise

    best_candidate = result.best_candidate
    engine_pick_error = server.metric_error(best_candidate)
    if engine_pick_error is not None:
        # SKY-367: an engine can still return a version with a crashed case,
        # because it ranks by the filled scores; final selection never keeps it.
        logger.warning(
            "the engine picked a version with a %s (%s); using the best scored version", METRIC_ERROR, engine_pick_error
        )
        best_candidate = server.best_candidate or seed_candidate or best_candidate
    logger.info(
        "optimization finished after %d scorer run(s): best score %s",
        server.used,
        server.raw_score(server.best_score),
    )
    if progress_callback is not None:
        progress_callback(PROGRESS_EVALUATION_STARTED, {})
    select_on = selection_cases(splits)
    report_on = report_cases(splits)
    reuse_selection = report_on == select_on
    baseline_val: FinalRun | None = None
    best_val: FinalRun | None = None
    baseline_run: FinalRun | None = None
    best_run: FinalRun | None = None
    regression_guard_applied = False
    if stop is None:
        try:
            if seed_candidate is not None:
                baseline_val = _final_run(
                    scorer,
                    seed_candidate,
                    select_on,
                    label="starting point",
                    phase=PHASE_BASELINE,
                )
            best_val = (
                baseline_val
                if baseline_val is not None and best_candidate == seed_candidate
                else _final_run(
                    scorer,
                    best_candidate,
                    select_on,
                    label="optimized version",
                    phase=PHASE_FINAL,
                )
            )
            if baseline_val is not None and best_val.score is None:
                if baseline_val.score is None:
                    logger.warning(
                        "No version has a score: each one failed on at least one case. "
                        "The run keeps the starting version."
                    )
                else:
                    logger.info("the optimized version has no score; keeping the starting point")
                best_candidate, best_val, regression_guard_applied = seed_candidate, baseline_val, True
            elif (
                baseline_val is not None
                and best_val.score is not None
                and baseline_val.score is not None
                and _improvement(baseline_val.score, best_val.score, direction) < 0
            ):
                logger.info("the optimized version scored below the starting point on %s; keeping it", selection_scope)
                best_candidate, best_val, regression_guard_applied = seed_candidate, baseline_val, True
            if reuse_selection:
                baseline_run, best_run = baseline_val, best_val
            else:
                if seed_candidate is not None:
                    baseline_run = _final_run(
                        scorer,
                        seed_candidate,
                        report_on,
                        label="starting point on held-out cases",
                        phase=PHASE_BASELINE,
                        case_offset=len(select_on),
                    )
                best_run = (
                    baseline_run
                    if baseline_run is not None and best_candidate == seed_candidate
                    else _final_run(
                        scorer,
                        best_candidate,
                        report_on,
                        label="optimized version on held-out cases",
                        phase=PHASE_FINAL,
                        case_offset=len(select_on),
                    )
                )
        except BudgetReached as exc:
            stop = exc
        else:
            _raise_if_every_run_failed(
                best_run, "optimized version" if best_candidate != seed_candidate else "starting point"
            )
            if loop is not None:
                # After the final runs, which are loop steps too: a resume must give back every committed step.
                loop.finish()
    distinct_runs = {id(run): run for run in (baseline_val, best_val, baseline_run, best_run) if run is not None}
    final_scorer_runs = sum(run.runs for run in distinct_runs.values())
    baseline = baseline_run.score if baseline_run else None
    optimized = best_run.score if best_run else None
    if progress_callback is not None:
        if baseline is not None:
            progress_callback(PROGRESS_BASELINE, {DETAIL_BASELINE: baseline})
        progress_callback(PROGRESS_OPTIMIZED, {DETAIL_OPTIMIZED: optimized})

    # The reflection LM reports the gateway transport id (``litellm_proxy/…``)
    # while the scorer ledger keys by catalog id; fold them so one model is one row.
    usage = combine_usages(
        replace(row, model=canonical_model_id(row.model)) for row in _combined_usage(lms, native_options)
    )
    engine_used = str(result.metadata.get("engine") or job.strategy.engine or BLACKBOX_STRATEGY_AUTO)
    metadata = _raw_engine_scores(result.metadata, server)
    candidate_tree = [
        BlackboxCandidateNode(**{**node, "val_score": None} if server.metric_error(node["candidate"]) else node)
        for node in metadata.pop("candidate_tree", [])
    ]
    optimizer_best_score = None if engine_pick_error is not None else server.raw_score(result.best_score)
    verdict = _outcome_verdict((repo_snapshot or {}).get("outcome") or {}, best_run)
    # The engine metadata comes from the guest's result file; with no rule set, a guest
    # ``outcome`` would otherwise survive the spread below and pass for Skynet's verdict.
    metadata.pop("outcome", None)
    response = BlackboxRunResponse(
        optimizer_name=job.optimizer_name,
        strategy_mode=job.strategy.mode,
        engine_used=engine_used,
        baseline_score=baseline,
        best_score=optimized,
        metric_improvement=None
        if baseline is None or optimized is None
        else _improvement(baseline, optimized, direction),
        baseline_feedback=baseline_run.feedback if baseline_run else None,
        best_feedback=best_run.feedback if best_run else None,
        baseline_named_scores=baseline_run.named if baseline_run else {},
        best_named_scores=best_run.named if best_run else {},
        case_results=_case_results(baseline_run, best_run),
        case_count=len(report_on),
        final_scorer_runs=final_scorer_runs,
        seed_candidate=seed_candidate,
        best_candidate=best_candidate,
        regression_guard_applied=regression_guard_applied,
        lanes=[
            BlackboxLaneResult(
                engine=lane.engine,
                phase=lane.phase,
                status=lane.status,
                best_score=None
                if lane.best_candidate is not None and server.metric_error(lane.best_candidate)
                else server.raw_score(lane.best_score),
                scorer_runs=lane.scorer_runs,
                error=lane.error,
            )
            for lane in lanes
        ],
        versions=_version_history(
            server,
            _validation_scores([replace(lane, metadata=_raw_engine_scores(lane.metadata, server)) for lane in lanes]),
        ),
        candidate_tree=candidate_tree,
        total_scorer_runs=server.used,
        runtime_seconds=time.perf_counter() - started,
        lm_activity=_reflection_activity(reflection_durations_ms),
        total_tokens=sum(row.input_tokens + row.output_tokens for row in usage) or total_tokens_from_history(*lms),
        usage_by_model=[ModelTokenUsage(**asdict(row)) for row in usage],
        optimization_metadata={
            "strategy": job.strategy.model_dump(),
            "budget": job.budget.model_dump(),
            # The guest sees the drafts without ascent.toml, so its validator
            # resets the source to "repository"; the stored payload keeps the true one.
            "target": target.model_dump(exclude={"repo": {"contract_source"}}),
            "proposer_runtime": job.proposer_runtime,
            "upstream_revision": GEPA_REVISION,
        },
        details={
            "optimizer_best_score": optimizer_best_score,
            "selection_scope": selection_scope,
            **finite_json(metadata),
            # SKY-221: how many of the reported version's final cases failed.
            "failed_cases": len(best_run.failures) if best_run else None,
            # SKY-751: whether the starting code's final run had a failed [run]
            # case; the pull request decision reads it with ``baseline_score``.
            # It stays None unless both final runs finished, so a budget stop
            # in the winner's held-out run never passes for a finished final run.
            "baseline_run_failed": baseline_run.run_failed if baseline_run and best_run else None,
            # SKY-692: the [outcome] verdict, absent when ascent.toml sets no target and no limit.
            **({"outcome": verdict} if verdict else {}),
        },
        split_counts=counts,
        direction=direction,
        baseline_val_score=baseline_val.score if baseline_val else None,
        best_val_score=best_val.score if best_val else None,
    )
    if stop is not None:
        stop.result = response
        stop.evidence.update(
            candidate_origin="seed" if best_candidate == seed_candidate else "optimized",
            final_evaluation_completed=False,
            final_evaluation_reason="budget_reached",
            selection_score=optimizer_best_score,
        )
        raise stop
    return response
