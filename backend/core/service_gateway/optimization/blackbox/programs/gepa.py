"""GEPA as an optimizer program: the pinned upstream ``optimize_anything`` over the SDK steps (SKY-1295).

Skynet does not reimplement GEPA. The program runs the pinned upstream loop (its Pareto front, minibatches and
merges) unchanged, and gives it two adapters:

- its candidate proposer is one ``edit`` item with GEPA's reflective records as context, so the Proposer does the
  reflection (the run's model for a text run, the run's coding agent for a repository run);
- its evaluator is one ``run`` call and one ``eval`` call for each GEPA batch.

A GEPA version is a candidate id. GEPA never reads the version's value, so the same program runs a text run and a
repository run.

GEPA resumes from a state file in its run folder. A resume of the worker engine loop replays every committed step
from the start instead, so the program removes an old state first; an old state would skip steps and the replay
would diverge.
"""

from __future__ import annotations

import logging
import math
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gepa.core.result import GEPAResult
from gepa.core.state import GEPAState
from gepa.gepa_launcher import EngineConfig, GEPAConfig, ReflectionConfig, TrackingConfig, optimize_anything

from ...budget_stop import BudgetReached
from ..feedback import FEEDBACK_KEY, SCORES_KEY, STR_CANDIDATE_KEY, gepa_side_info
from ..native_engines import record_text
from ..protocol import RUN_FAILED_STATUS, STATUS_KEY, UNSCORED, BudgetExhaustedError, engine_score, fill_unscored
from ..sdk_runner import OptimizerSdk
from ..upstream import GEPA_SOURCE

logger = logging.getLogger(__name__)
# GEPA's reflective records for one proposal; the brief shows the first few.
FEEDBACK_RECORDS = 5
INSTRUCTION = "Improve the current version. Use how it scored and the scorer's feedback."


class _JobLogger:
    """Write GEPA's log lines into the job log."""

    def log(self, message: str, *args: Any, **kwargs: Any) -> None:
        """Forward one GEPA log line to the job logger.

        Args:
            message: The line GEPA wants logged.
            *args: Ignored; kept for protocol tolerance.
            **kwargs: Ignored; kept for protocol tolerance.
        """
        logger.info("%s", message)


class _Scores:
    """Score GEPA batches through the SDK, and remember which versions had a failed case."""

    def __init__(self, sdk: OptimizerSdk) -> None:
        """Bind the scorer to the program's SDK.

        Args:
            sdk: The optimizer SDK.
        """
        self.sdk = sdk
        self.sign = -1.0 if sdk.input["direction"] == "minimize" else 1.0
        self.failed: set[str] = set()
        self.run_failed: set[str] = set()

    def pairs(self, pairs: list[tuple[str, Any]]) -> list[tuple[float | None, dict[str, Any]]]:
        """Run and score each ``(candidate, case)`` pair with one ``run`` call and one ``eval`` call.

        Args:
            pairs: GEPA's pairs; a case is ``{"split", "case"}`` or ``None``.

        Returns:
            One engine-scale score (``None`` after a failure) and side information for each pair.
        """
        items = [{"candidate": candidate, **(case or {})} for candidate, case in pairs]
        runs = self.sdk.run(items)
        done = [index for index, run in enumerate(runs) if "run" in run]
        scores = self.sdk.eval([{"run": runs[index]["run"]} for index in done])
        results: list[tuple[float | None, dict[str, Any]]] = [
            (None, {"error": str(run.get("error", "")), FEEDBACK_KEY: str(run.get("error", ""))}) for run in runs
        ]
        for index, answer in zip(done, scores, strict=True):
            if "score" in answer:
                info: dict[str, Any] = {FEEDBACK_KEY: answer.get("feedback", "")}
                if isinstance(answer.get(SCORES_KEY), dict):
                    info[SCORES_KEY] = answer[SCORES_KEY]
                results[index] = (self.sign * float(answer["score"]), info)
            else:
                text = str(answer.get("error", ""))
                results[index] = (None, {"error": text, FEEDBACK_KEY: text, STATUS_KEY: answer.get("status")})
        for (candidate, _), (score, info) in zip(pairs, results, strict=True):
            if score is None:
                self.failed.add(candidate)
                if info.get(STATUS_KEY) == RUN_FAILED_STATUS:
                    self.run_failed.add(candidate)
        return results

    def batch(self, pairs: list[tuple[str, Any]]) -> list[tuple[float, dict[str, Any]]]:
        """Score one GEPA batch and fill each failed case with its version's scored mean (SKY-367).

        Args:
            pairs: The ``(candidate, case)`` pairs of one GEPA batch.

        Returns:
            One ``(score, side_info)`` per pair, in order.
        """
        results = self.pairs(pairs)
        filled = fill_unscored(
            [candidate for candidate, _ in pairs], [score for score, _ in results], [info for _, info in results]
        )
        return [(score, gepa_side_info(info)) for score, (_, info) in zip(filled, results, strict=True)]

    def one(self, candidate: str, case: Any = None) -> tuple[float, dict[str, Any]]:
        """Score one case alone, as GEPA's single-pair calls do.

        Args:
            candidate: The version.
            case: The case, or ``None``.

        Returns:
            The score, :data:`UNSCORED` after a failure, and side information. A version with a failed ``[run]``
            entry on any case scored so far also gets :data:`UNSCORED`, as a batch gives it (SKY-751).
        """
        ((score, info),) = self.pairs([(candidate, case)])
        if candidate in self.run_failed:
            return UNSCORED, gepa_side_info(info)
        return engine_score(score), gepa_side_info(info)


class _Proposer:
    """Write each new GEPA version with one ``edit`` item."""

    def __init__(self, sdk: OptimizerSdk, session: str) -> None:
        """Bind the proposer to the program's SDK.

        Args:
            sdk: The optimizer SDK.
            session: The label of the Proposer's steps.
        """
        self.sdk = sdk
        self.session = session
        self.failure: Exception | None = None
        self.cost_usd = 0.0

    @property
    def total_cost(self) -> float:
        """Return the USD cost of this proposer's steps, which GEPA's reflection cost stopper reads.

        Returns:
            The spend of the session that the last edit reported; a text run reports none.
        """
        return self.cost_usd

    def __call__(
        self,
        candidate: dict[str, str],
        reflective_dataset: Mapping[str, Sequence[Mapping[str, Any]]],
        components_to_update: list[str],
        **_: Any,
    ) -> dict[str, str]:
        """Write one new version of the first component GEPA asks to change.

        Args:
            candidate: The parent version's id, under its component name.
            reflective_dataset: Per-component records of the cases GEPA reflects on.
            components_to_update: The components GEPA asks to change.
            **_: GEPA's other proposer arguments, not used.

        Returns:
            The component's new id, or an empty mapping when the edit gave an error or changed nothing, so GEPA skips
            the proposal and pays no minibatch for a copy of the parent.

        Raises:
            Exception: An error that leaves the step call, such as the loop's stop or a spending budget stop. The
                proposer keeps it, and the program raises it after GEPA returns.
        """
        if self.failure is not None:
            raise self.failure
        key = (components_to_update or list(candidate)[:1])[0]
        records = list(reflective_dataset.get(key) or [])[:FEEDBACK_RECORDS]
        notes = [record_text(record) for record in records] or ["No feedback was recorded."]
        try:
            (made,) = self.sdk.edit(
                [{"parents": [candidate[key]], "instruction": INSTRUCTION, "context": notes, "session": self.session}]
            )
        except Exception as error:
            # GEPA logs every proposer error and retries the proposal, which pays for the Proposer step again and
            # hides a bug, so each error ends the run. A replay raises the committed error at the same step.
            self.failure = error
            raise
        if isinstance(made.get("session_cost_usd"), int | float):
            self.cost_usd = float(made["session_cost_usd"])
        if "candidate" not in made or made.get("unchanged"):
            return {}
        return {key: made["candidate"]}


def optimize(sdk: OptimizerSdk) -> dict[str, Any]:
    """Run the pinned GEPA loop on the SDK, and name GEPA's validation-best version.

    Args:
        sdk: The optimizer SDK. ``sdk.input`` holds ``baseline``, ``cases``, ``val_cases``, ``budget.evals``,
            ``direction``, ``stop_at_score``, ``seed``, ``run_dir`` (GEPA's state folder) and
            ``proposer_budget_usd`` (the Proposer spend at which GEPA stops, or ``None``).

    Returns:
        GEPA's best version, as :func:`_output` names it.

    Raises:
        BudgetReached: When the spending budget stops the run; its result holds GEPA's best version so far.
    """
    params = sdk.input
    if params["budget"]["evals"] <= 0:
        return {"best": None}
    run_dir = Path(params["run_dir"]) / "gepa"
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    scores = _Scores(sdk)
    proposer = _Proposer(sdk, f"gepa:{Path(params['run_dir']).name}")
    stop_callbacks: list[Any] = [lambda _state: proposer.failure is not None]
    stop_at = params.get("stop_at_score")
    if stop_at is not None:
        # GEPA ranks a version by the mean with each failed case filled; such a version must not stop the run.
        stop_callbacks.append(
            lambda state: any(
                score >= stop_at
                for candidate, score in zip(state.program_candidates, state.program_full_scores_val_set, strict=False)
                if _version(candidate) not in scores.failed
            )
        )
    config = GEPAConfig(
        engine=EngineConfig(
            run_dir=str(run_dir),
            seed=params.get("seed", 0),
            max_metric_calls=params["budget"]["evals"],
            # GEPA's cost stopper reads the proposer's ``total_cost``, so an Auto lane stops at its share of the
            # Proposer budget (SKY-1093).
            max_reflection_cost=params.get("proposer_budget_usd"),
            # The batch evaluator is GEPA's only scoring path, and it scores a batch in one call.
            parallel=False,
            display_progress_bar=False,
        ),
        reflection=ReflectionConfig(reflection_lm=None, custom_candidate_proposer=proposer),
        tracking=TrackingConfig(logger=_JobLogger()),
        stop_callbacks=stop_callbacks,
    )
    kwargs: dict[str, Any] = {
        "seed_candidate": params["baseline"],
        "evaluator": scores.one,
        "batch_evaluator": scores.batch,
        "config": config,
    }
    # Train cases drive reflection and the validation cases rank versions. Without a validation split GEPA ranks on
    # the train cases.
    if params["cases"]:
        train = [{"split": "train", "case": index} for index in range(params["cases"])]
        kwargs["dataset"] = train
        kwargs["valset"] = [{"split": "val", "case": index} for index in range(params["val_cases"])] or train
    try:
        result: GEPAResult[Any, Any] | None = optimize_anything(**kwargs)
    except BudgetExhaustedError:
        # GEPA checks its call limit between batches, so its last batch can hit the scorer budget first.
        result = _from_state(run_dir, seed=params.get("seed", 0))
    except BudgetReached as stop:
        # The spending budget stops the run in a step; GEPA's state still names its validation-best version, and the
        # engine publishes it as the best version so far.
        if stop.result is None:
            stop.result = _output(_from_state(run_dir, seed=params.get("seed", 0)), scores.sign, params["val_cases"])
        raise
    if proposer.failure is not None:
        # GEPA logs a proposer's error and goes on, so the stop comes back here.
        raise proposer.failure
    return _output(result, scores.sign, params["val_cases"])


def _output(result: GEPAResult[Any, Any] | None, sign: float, val_cases: int) -> dict[str, Any]:
    """Name GEPA's best version, its score and its lineage as the program's output.

    Args:
        result: GEPA's result, or ``None`` when GEPA stopped before it scored a version.
        sign: ``-1`` for a minimize run, else ``1``.
        val_cases: The validation case count; with none, GEPA ranks versions on the train cases.

    Returns:
        ``{"best", "score", "selection_scope", "metadata"}``; ``{"best": None}`` with no result.
    """
    if result is None:
        return {"best": None}
    best = _version(result.best_candidate)
    metadata = {
        "upstream_source": GEPA_SOURCE,
        "candidates": len(result.candidates),
        "gepa_metric_calls": result.total_metric_calls,
        "candidate_tree": _candidate_tree(result, sign),
    }
    value = _metric(result.val_aggregate_scores[result.best_idx], sign)
    if value is None:
        return {"best": best, "metadata": metadata}
    scope = "validation" if val_cases else "training"
    return {"best": best, "score": value, "selection_scope": scope, "metadata": metadata}


def _metric(value: float | None, sign: float) -> float | None:
    """Turn GEPA's validation mean into the metric's own score.

    Args:
        value: GEPA's engine-scale mean; ``-inf`` or :data:`UNSCORED` when a case of the version failed.
        sign: ``-1`` for a minimize run, else ``1``.

    Returns:
        The score, or ``None`` when it is missing or not finite.
    """
    if value is None or not math.isfinite(value) or value == UNSCORED:
        return None
    return sign * float(value)


def _candidate_tree(result: GEPAResult[Any, Any], sign: float) -> list[dict[str, Any]]:
    """Flatten GEPA's lineage into nodes for the run result.

    Args:
        result: The finished or state-recovered result.
        sign: ``-1`` for a minimize run, else ``1``.

    Returns:
        One node for each version, in discovery order: its id, the indices of the versions it came from (``None``
        for the baseline), its validation mean in the metric's scale and the scorer-call count at discovery.
    """
    return [
        {
            "candidate": _version(candidate),
            "parents": [None if parent is None else int(parent) for parent in result.parents[index]],
            "val_score": _metric(result.val_aggregate_scores[index], sign),
            "discovery_evals": int(result.discovery_eval_counts[index]),
        }
        for index, candidate in enumerate(result.candidates)
    ]


def _from_state(run_dir: Path, *, seed: int) -> GEPAResult[Any, Any] | None:
    """Rebuild GEPA's result from the state it saved before the budget ran out.

    Args:
        run_dir: The folder that holds ``gepa_state.bin``.
        seed: The seed the run used.

    Returns:
        The result, or ``None`` when no usable state exists.
    """
    try:
        state = GEPAState.load(str(run_dir))
        return GEPAResult.from_state(state, run_dir=str(run_dir), seed=seed, str_candidate_key=STR_CANDIDATE_KEY)
    except Exception as error:
        logger.info("No GEPA state to recover after the budget ran out: %s", error)
        return None


def _version(candidate: Any) -> str:
    """Return the id of a GEPA version: GEPA wraps a text seed in a one-part mapping.

    Args:
        candidate: GEPA's version.

    Returns:
        The candidate id.
    """
    if isinstance(candidate, dict):
        return str(next(iter(candidate.values()), ""))
    return str(candidate)
