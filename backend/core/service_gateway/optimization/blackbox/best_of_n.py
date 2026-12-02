"""Run Best-of-N: the pinned upstream engine for a run with no repository, and a local loop for a repository run.

A run with no repository runs the upstream Best-of-N engine through Skynet's model transport. A repository run uses
a small local copy of the upstream loop, in which each sample is one harness step (SKY-1094).
"""

from __future__ import annotations

import math
import posixpath
from typing import Any

from gepa.oa.budget import BudgetExhausted
from gepa.oa.config import OptimizeAnythingConfig
from gepa.oa.engine import Result as UpstreamResult
from gepa.oa.engines.best_of_n import BestOfNEngine as UpstreamBestOfN
from gepa.oa.eval_server import EvalServer as UpstreamEvalServer
from gepa.oa.task import seed_as_text

from ....exceptions import ServiceError
from ....models.blackbox import UNCAPPED_PLAN_RUNS
from ....sandbox.trees import BoxFailureError, TreeRejectedError
from ....storage.step_log_store import OBJECT_ID
from ..budget_stop import BudgetReached
from .feedback import emit_candidate
from .harness_bridge import hashed_kind
from .protocol import EngineContext, EvalServer, RepoSeed, Result, Task
from .repo_tree import patch_paths, with_git_headers
from .upstream import local_result, reflection_endpoint, upstream_server

# Top train samples re-scored on the validation split; each costs one scorer
# run per validation case, so the cap keeps sampling the bulk of the budget.
_MAX_FINALISTS = 3
# A path rule can name thousands of paths (for example every LFS file as
# read-only), so the task text lists a few of each rule's paths and counts the rest.
_MAX_PATHS = 50
# Paths have no length bound, so each rule's list also stops at a byte budget.
_MAX_PATH_BYTES = 8_000
# The seed patch's file while a box applies it; the box command removes it again.
_SEED_PATCH = ".skynet-best-of-n-seed.patch"


class _SampleStream:
    """Announce each fully scored sample as a root of the run's candidate tree.

    Both sample loops score the samples one after another, one scorer run per case,
    so consecutive runs group into samples by count alone; a sample cut short
    by the budget never completes its group and stays out of the tree, and a
    sample with a metric error on any case stays out too.
    """

    def __init__(self, task: Task, server: EvalServer, ctx: EngineContext) -> None:
        """Bind the stream to the cases that each sample is scored on.

        Args:
            task: Optimization inputs; each sample is scored on every case.
            server: Run accounting, for the scorer runs spent per sample.
            ctx: The job's progress sink.
        """
        cases = task.cases
        self._case_ids = {id(example): str(index) for index, example in enumerate(cases)}
        self._per_sample = max(1, len(cases))
        self._server = server
        self._sink = ctx.progress_callback
        self._samples = 0
        self._seen = 0
        self._scores: list[tuple[str, float]] = []
        self._metric_error = False

    def __call__(self, candidate: Any, example: Any, score: float | None) -> None:
        """Record one scored case, announcing the sample once its last case is in.

        Args:
            candidate: The sample being scored.
            example: The case scored, ``None`` in single-task mode.
            score: The case's score, ``None`` after a metric error.
        """
        self._seen += 1
        if score is None:
            self._metric_error = True
        else:
            self._scores.append((self._case_ids.get(id(example), "?"), float(score)))
        if self._seen < self._per_sample:
            return
        scores, self._scores, self._seen = self._scores, [], 0
        metric_error, self._metric_error = self._metric_error, False
        sample, self._samples = self._samples, self._samples + 1
        # A sample with a metric error on any case has no score (SKY-350), the
        # same as the run's final selection treats it, and the candidate event
        # carries a number, so the sample stays out of the tree.
        if metric_error:
            return
        emit_candidate(
            self._sink,
            candidate_id=str(sample),
            parent_id=None,
            generation=0,
            score=sum(value for _, value in scores) / len(scores),
            per_example=[] if example is None else scores,
            candidate=candidate,
            discovered_at_evals=self._server.used,
            iteration=sample,
        )


class BestOfNEngine:
    """Adapt the upstream independent-sampling baseline; a repository run draws each sample as one harness step."""

    name = "best_of_n"

    def run(self, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Run upstream sampling with the configured metered optimization model, or one harness step per sample.

        Args:
            task: Starting point and optimization examples.
            server: Skynet scorer and budget.
            ctx: Configured model, artifact directory and, on the worker engine loop, the harness step call.

        Returns:
            The fully evaluated winner, or an unscored seed if no candidate completes.

        Raises:
            ServiceError: If given named components, a repository run is off the worker engine loop, a repository
                seed is neither a tree of the run nor a patch that applies, or a seedless run has no completed
                candidate.
        """
        if not task.str_mode:
            raise ServiceError("Best-of-N supports text starting points only.")
        on_loop = ctx.repo_seed is not None and ctx.list_files is not None and ctx.proposer is not None
        if ctx.native_options is not None and ctx.native_options.repo is not None and not on_loop:
            raise ServiceError("Best-of-N runs a repository only on the worker engine loop.")
        # With no scorer-run cap the samples and their validation share a planned size, so the spending
        # budget does not end the run before the validation phase (SKY-1032).
        planned = min(server.remaining, UNCAPPED_PLAN_RUNS) if server.uncapped else server.remaining
        finalists = _validation_finalists(task, planned)
        sampling = server.lane(planned - finalists * len(task.valset))
        upstream = upstream_server(task, sampling, ctx, on_eval=_SampleStream(task, sampling, ctx))
        result = None
        budget_stop = None
        config = OptimizeAnythingConfig(
            engine=self.name,
            max_evals=sampling.remaining,
            stop_at_score=ctx.stop_at_score,
            engine_config={"model": "openai/app-reflection"},
        )
        engine = UpstreamBestOfN(config)
        try:
            if on_loop:
                assert ctx.repo_seed is not None
                # SKY-1094: each sample is one harness step. The step runs in this process, not behind the
                # loopback model endpoint, because a step can run longer than any model client's timeout.
                task_text = _repository_task(task, ctx.repo_seed)
                result, budget_stop = _harness_samples(upstream, ctx, task_text, _start_tree(task, ctx))
            else:
                with reflection_endpoint(ctx) as connection:
                    config.engine_config["lm_kwargs"] = connection
                    engine = UpstreamBestOfN(config)
                    result = engine.run(upstream.task, upstream)
        except BudgetReached as exc:
            budget_stop = exc
        if budget_stop is None:
            budget_stop = next(iter(getattr(upstream, "platform_budget_stops", [])), None)
        if result is None:
            if budget_stop is not None:
                raise budget_stop
            raise ServiceError("Best-of-N did not produce a result.")
        engine.process_result(result, upstream.output_dir)
        adapted = local_result(result, server)
        # A sample with no scored case has no finite score in the log; it is not evaluated.
        evaluated = any(math.isfinite(row.get("score", -math.inf)) for row in result.metadata.get("bon_cost_log", []))
        if budget_stop is not None:
            if evaluated:
                budget_stop.result = adapted
                budget_stop.evidence.update(
                    selection_scope="training",
                    final_evaluation_completed=False,
                    final_evaluation_reason="budget_reached",
                )
            raise budget_stop
        if not evaluated:
            if task.seed_candidate is None:
                raise ServiceError("Best-of-N stopped before producing a fully evaluated candidate.")
            adapted.best_score = None
            return adapted
        if finalists:
            return _select_on_validation(task, server, sampling, adapted, finalists)
        return adapted


def _repository_task(task: Task, seed: RepoSeed) -> str:
    """Write the task text of every sample's harness step: the goal, the background and the path rules.

    The harness edits the tree itself, so the text shows no file content and asks for no diff. The engine never
    learns a hidden name (E61), so the path rules leave out each hidden path and each path inside a hidden folder.

    Args:
        task: The optimization goal and background.
        seed: The run's repository seed and path rules.

    Returns:
        The task text.
    """
    editable_paths = [path for path in map(posixpath.normpath, seed.editable_paths) if _visible(seed, path)]
    fixed = [path for path in map(posixpath.normpath, seed.readonly_paths) if _visible(seed, path)]
    # A constrained path may change, but only within the rules of the repository's constraints file.
    constrained = sorted({path for path in map(posixpath.normpath, seed.constrained_paths) if _visible(seed, path)})
    editable = _path_list(["the whole repository" if path == "." else f"`{path}`" for path in editable_paths])
    lines = [
        "Write one candidate solution: change the files of this repository in place. "
        "Each candidate is independent, so do not look for earlier attempts.",
    ]
    if task.objective:
        lines.append(f"## Objective\n{task.objective}")
    if task.background:
        lines.append(f"## Background\n{task.background}")
    lines.append(f"You may change: {editable or 'nothing'}.")
    if fixed:
        lines.append("Do not change: " + _path_list([f"`{path}`" for path in fixed]) + ".")
    if constrained:
        lines.append(
            "You may change these paths only within the rules of the constraints file: "
            + _path_list([f"`{path}`" for path in constrained])
            + "."
        )
    return "\n\n".join(lines)


def _harness_samples(
    upstream: UpstreamEvalServer, ctx: EngineContext, task_text: str, start: str
) -> tuple[UpstreamResult, BudgetReached | None]:
    """Draw and score samples as upstream's Best-of-N loop does, with one harness step for each sample.

    Each sample starts from the same tree, and its candidate is the tree that the step leaves. The loop's scorer
    turns a tree id into its patch. A step that fails or changes nothing gives the start tree back. Then the loop
    stops and does not score that tree, as GEPA stops on a failed proposer step, so a harness that always fails
    cannot spend the budget on the start tree.

    Args:
        upstream: Upstream's scoring server, with its budget and its train and validation cases.
        ctx: The engine context, with the run's harness proposer and the stop score.
        task_text: The task text of every sample.
        start: The tree that every sample starts from.

    Returns:
        The result in upstream's form (the best scored sample, or the task's seed when no sample has a score), and
        the platform budget stop of a step that could not reserve its spend, if any.
    """
    budget = upstream.budget
    examples = upstream.task.train_set or upstream.task.val_set or []
    per_sample = max(1, len(examples))
    best_score = -math.inf
    best_candidate = seed_as_text(upstream.task.seed_candidate)
    log: list[dict[str, Any]] = []
    budget_stop = None
    # A harness step is a full paid agent session, so it starts only when the budget can score all its cases.
    while budget.remaining is None or budget.remaining >= per_sample:
        try:
            tree = ctx.propose(task_text, start)
        except BudgetReached as stop:
            # The step could not reserve its spend. ``run`` raises this stop with the samples that already scored.
            budget_stop = stop
            break
        if tree == start:
            log.append({"sample": len(log) + 1, "unchanged": True})
            break
        try:
            scores = [upstream.evaluate(tree, example)[0] for example in examples] or [upstream.evaluate(tree)[0]]
        except BudgetExhausted:
            break
        score = sum(scores) / len(scores)
        if score > best_score:
            best_score, best_candidate = score, tree
        log.append({"sample": len(log) + 1, "score": score, "best_score": best_score})
        if ctx.stop_at_score is not None and best_score >= ctx.stop_at_score:
            break
    result = UpstreamResult(
        best_candidate=best_candidate,
        best_score=best_score if math.isfinite(best_score) else 0.0,
        total_evals=len(log),
        eval_log=log,
        metadata={"n_samples": len(log), "bon_cost_log": list(log)},
    )
    return result, budget_stop


def _start_tree(task: Task, ctx: EngineContext) -> str:
    """Return the tree that every sample starts from: the task's seed, else the run's seed tree.

    The seed is a tree of the run, or a patch against the run's seed tree. A continuous run gives the last run's
    best candidate, and a user can give a patch.

    Args:
        task: The task, with its seed.
        ctx: The engine context, with the run's seed tree and its tree calls.

    Returns:
        The start tree id.

    Raises:
        ServiceError: When the task's seed is not empty and is neither a tree that the run can see nor a patch that
            applies to the run's seed tree.
    """
    assert ctx.repo_seed is not None
    assert ctx.list_files is not None
    seed = task.seed_candidate
    if seed is None or seed == "":
        return ctx.repo_seed.tree_id
    # A silent fallback would sample from the run's seed in place of the version that the caller gave.
    if not isinstance(seed, str):
        raise ServiceError("The Best-of-N seed is not a version of this run.")
    # Only a tree id goes to the tree calls; any other text is a patch.
    if not OBJECT_ID.fullmatch(seed):
        return _patched_seed(ctx, ctx.repo_seed.tree_id, seed)
    try:
        if ctx.list_files(seed, "") is not None:
            return seed
    except LookupError:
        pass
    raise ServiceError("The Best-of-N seed is not a version of this run.")


def _patched_seed(ctx: EngineContext, base: str, seed: str) -> str:
    """Apply a seed patch to the run's seed tree in one box command, and return the tree it gives.

    A tree write cannot delete or rename a file, so ``git apply`` runs in a box over the tree.

    Args:
        ctx: The engine context, with its tree write and its command call.
        base: The run's seed tree.
        seed: The task's seed.

    Returns:
        The seed tree with the patch applied.

    Raises:
        ServiceError: When the seed is not a patch, the loop has no box calls, or the patch does not apply.
    """
    patch = with_git_headers(seed)
    try:
        paths = patch_paths(patch)
    except ValueError:
        paths = []
    if not paths or ctx.put_files is None or ctx.run_command is None:
        raise ServiceError("The Best-of-N seed is not a version of this run.")
    tree = ctx.put_files({_SEED_PATCH: patch.encode("utf-8")}, base)
    command = f"git apply --binary --whitespace=nowarn {_SEED_PATCH}; status=$?; rm -f {_SEED_PATCH}; exit $status"
    try:
        result, applied = ctx.run_command(tree, command, ())
    except (TreeRejectedError, BoxFailureError) as error:
        raise ServiceError(f"The Best-of-N seed patch could not be applied: {error}") from error
    if result.timed_out or result.exit_code != 0:
        raise ServiceError("The Best-of-N seed patch does not apply to the repository.")
    return applied


def _path_list(labels: list[str]) -> str:
    """Join the first path labels of a rule, and count the rest.

    Args:
        labels: The rule's path labels, in order.

    Returns:
        At most :data:`_MAX_PATHS` labels within :data:`_MAX_PATH_BYTES`, then ``and N more``.
    """
    shown: list[str] = []
    size = 0
    for label in labels[:_MAX_PATHS]:
        size += len(label.encode()) + 2
        if size > _MAX_PATH_BYTES:
            break
        shown.append(label)
    rest = len(labels) - len(shown)
    return ", ".join([*shown, f"and {rest} more"] if rest else shown)


def _visible(seed: RepoSeed, path: str) -> bool:
    """Return whether a normalized path is neither hidden nor inside a hidden folder.

    Args:
        seed: The run's repository seed, with its hidden-path hashes.
        path: The normalized repository-relative path.

    Returns:
        ``True`` when the task text may name the path.
    """
    return hashed_kind(seed.hidden_hashes, path) is None


def _validation_finalists(task: Task, remaining: int) -> int:
    """Return how many top samples to re-score on the validation cases.

    Args:
        task: Train cases and the validation split.
        remaining: The scorer runs the samples and their validation share.

    Returns:
        The number of finalists whose validation scoring the budget can
        reserve while leaving room for at least two full train samples, or 0
        when the task has no validation split.
    """
    if not task.valset:
        return 0
    per_sample = max(1, len(task.cases))
    spare = remaining - 2 * per_sample
    return max(0, min(_MAX_FINALISTS, spare // len(task.valset)))


def _select_on_validation(
    task: Task, server: EvalServer, sampling: EvalServer, adapted: Result, finalists: int
) -> Result:
    """Pick the winner among the best train samples by their validation mean.

    Args:
        task: Train cases and the validation split.
        server: Run accounting that still holds the reserved validation runs.
        sampling: The lane that the samples ran in; its records are train-only.
        adapted: The train-selected incumbent of the sample loop.
        finalists: How many top train samples to validate.

    Returns:
        The incumbent with the highest validation mean, scored as that mean.
        A sample with a metric error on any case has no mean, so it is never
        a finalist and never the winner.
    """
    per_sample = max(1, len(task.cases))
    complete = [record for record in sampling.history if record.count >= per_sample and record.mean_score is not None]
    ranked = sorted(complete, key=lambda record: record.mean_score, reverse=True)[:finalists]
    best: tuple[float, Any] | None = None
    for record in ranked:
        scores = [server.evaluate(record.candidate, case)[0] for case in task.valset]
        if any(score is None for score in scores):
            continue
        mean = sum(scores) / len(scores)
        if best is None or mean > best[0]:
            best = (mean, record.candidate)
    if best is None:
        return adapted
    adapted.best_candidate, adapted.best_score = best[1], best[0]
    adapted.total_evals = server.used
    adapted.metadata["selection_scope"] = "validation"
    return adapted
