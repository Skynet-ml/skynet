"""Best-of-N as an optimizer program: independent samples from the baseline, keep the best (SKY-1295).

Each sample is one ``edit`` from the baseline, then one ``run`` and one ``eval`` item for each train case. A sample
starts only when the budget can score all its cases. An edit that fails or gives the baseline back stops the loop:
it spends no scorer budget, so a loop that went on would repeat paid Proposer calls with no end.

With a validation split, the best train samples are re-scored on the validation cases, and the best validation mean
wins. The finalists' validation runs are planned before the sampling starts.
"""

from __future__ import annotations

from typing import Any

from ..sdk_runner import OptimizerSdk

# Top train samples re-scored on the validation split; each costs one scorer run per validation case, so the cap
# keeps sampling the bulk of the budget.
MAX_FINALISTS = 3
INSTRUCTION = "Write one candidate solution. Each candidate is independent, so do not look for earlier attempts."


def validation_finalists(cases: int, val_cases: int, planned: int) -> int:
    """Return how many top samples to re-score on the validation cases.

    Args:
        cases: The train case count.
        val_cases: The validation case count.
        planned: The scorer runs that the samples and their validation share.

    Returns:
        The finalists whose validation the budget can reserve while leaving room for two full train samples, or 0
        when the run has no validation split.
    """
    if not val_cases:
        return 0
    spare = planned - 2 * max(1, cases)
    return max(0, min(MAX_FINALISTS, spare // val_cases))


def mean_score(sdk: OptimizerSdk, candidate: str, cases: int, split: str = "train") -> float | None:
    """Run and score one candidate on every case of a split, and return its mean metric score.

    Args:
        sdk: The optimizer SDK.
        candidate: The candidate id.
        cases: How many cases the split has; 0 scores the candidate on its own.
        split: ``train`` or ``val``.

    Returns:
        The mean, or ``None`` when a run or a score failed on any case.
    """
    items: list[dict[str, Any]] = [{"candidate": candidate, "case": case, "split": split} for case in range(cases)]
    runs = sdk.run(items or [{"candidate": candidate}])
    if any("run" not in run for run in runs):
        return None
    scores = sdk.eval([{"run": run["run"]} for run in runs])
    if any("score" not in score for score in scores):
        return None
    return sum(float(score["score"]) for score in scores) / len(scores)


def optimize(sdk: OptimizerSdk) -> dict[str, Any]:
    """Draw independent samples from the baseline, and name the best one.

    Args:
        sdk: The optimizer SDK. ``sdk.input`` holds ``baseline``, ``cases``, ``val_cases``, ``budget.planned``,
            ``direction`` and ``stop_at_score``.

    Returns:
        ``{"best": <id>, "score": <mean>}``, with ``selection_scope`` ``validation`` when the finalists ran on the
        validation split; ``{"best": None}`` when no sample has a score.
    """
    params = sdk.input
    baseline, cases, val_cases = params["baseline"], params["cases"], params["val_cases"]
    sign = -1.0 if params["direction"] == "minimize" else 1.0
    stop_at = params.get("stop_at_score")
    per_sample = max(1, cases)
    planned = params["budget"]["planned"]
    finalists = validation_finalists(cases, val_cases, planned)
    left = planned - finalists * val_cases
    samples: list[tuple[str, float]] = []
    while left >= per_sample:
        (made,) = sdk.edit([{"parents": [baseline], "instruction": INSTRUCTION, "session": "best_of_n"}])
        if "candidate" not in made or made.get("unchanged"):
            break
        left -= per_sample
        score = mean_score(sdk, made["candidate"], cases)
        if score is None:
            continue
        samples.append((made["candidate"], score))
        # The stop score is on the engine scale: higher is better also for a minimize run.
        if stop_at is not None and sign * score >= stop_at:
            break
    sdk.log([{"event": "best-of-n", "fields": {"samples": len(samples)}}])
    if not samples:
        return {"best": None}
    ranked = sorted(samples, key=lambda sample: sign * sample[1], reverse=True)
    best, best_score = ranked[0]
    chosen: tuple[str, float] | None = None
    for candidate, _ in ranked[:finalists]:
        score = mean_score(sdk, candidate, val_cases, "val")
        if score is not None and (chosen is None or sign * score > sign * chosen[1]):
            chosen = (candidate, score)
    if chosen is None:
        return {"best": best, "score": best_score}
    return {"best": chosen[0], "score": chosen[1], "selection_scope": "validation"}
