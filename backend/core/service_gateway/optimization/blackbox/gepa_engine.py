"""GEPA engine: runs ``gepa.optimize_anything`` against the eval server.

Overlays only what Skynet owns — the scorer budget, the per-lane workspace,
the job-log logger and the stop-at-score stopper — on GEPA's defaults; the
eval server is the single scoring path, exactly like upstream ``gepa.oa``.

A run on the worker engine loop (SKY-720) runs GEPA in the worker, and every
candidate write is one harness step through ``ctx.propose`` (SKY-1093). A
repository version is a tree id, and the harness edits the parent tree. A text
version goes into a file of a new tree, the harness edits that file, and the
engine reads the file back as the new text. Each harness step is committed, so
a resumed run replays GEPA to the same population.
"""

from __future__ import annotations

import logging
import math
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from gepa.core.result import GEPAResult
from gepa.core.state import GEPAState
from gepa.gepa_launcher import EngineConfig, GEPAConfig, ReflectionConfig, TrackingConfig, optimize_anything

from ....billing.usage_tags import usage_scope
from ....constants import OPTIMIZER_NAME_GEPA, PROGRESS_CANDIDATE
from ....exceptions import ServiceError
from ..budget_stop import BudgetReached
from ..trajectory import capture_proposal_prompts, current_proposal_iteration, trajectory_watch
from .feedback import STR_CANDIDATE_KEY, emit_scorer_feedback, gepa_side_info
from .harness_bridge import hashed_kind
from .native_engines import ScoredThresholdStopper, record_text
from .protocol import (
    UNSCORED,
    BudgetExhaustedError,
    Candidate,
    EngineContext,
    EvalServer,
    RepoSeed,
    Result,
    Task,
    engine_score,
    score_batch,
    step_entry_refusal,
)
from .repo_tree import EXPLOITS_DIR, inside, patch_paths, with_git_headers
from .repo_workspace import GIT
from .upstream import GEPA_SOURCE

logger = logging.getLogger(__name__)
_FEEDBACK_RECORDS = 5
# The file that holds a text version while the harness edits it.
_TEXT_FILE = "candidate.txt"
# The seed patch goes into the seed tree under this name for one step, and the step removes it.
_SEED_PATCH = ".skynet-gepa-seed.patch"
_Found = TypeVar("_Found")


class _JobLogger:
    """GEPA ``LoggerProtocol`` adapter that writes into the job log."""

    def log(self, message: str, *args: Any, **kwargs: Any) -> None:
        """Forward one GEPA log line to the job logger.

        Args:
            message: The line GEPA wants logged.
            *args: Ignored; kept for protocol tolerance.
            **kwargs: Ignored; kept for protocol tolerance.
        """
        logger.info("%s", message)


def _version(candidate: Any, str_mode: bool) -> Any:
    """Return the version the server keyed for a GEPA program candidate.

    Args:
        candidate: A GEPA program candidate.
        str_mode: Whether the task optimizes one text.

    Returns:
        The text in text mode, else the components mapping.
    """
    return candidate[STR_CANDIDATE_KEY] if str_mode and isinstance(candidate, dict) else candidate


def _scored_progress(
    callback: Callable[[str, dict[str, Any]], None] | None, server: EvalServer, str_mode: bool
) -> Callable[[str, dict[str, Any]], None] | None:
    """Wrap a progress callback so a crashed version's live event shows no score.

    GEPA ranks by filled means, so its state holds a filled mean for a
    version that crashed on a case. Final selection drops that version
    (SKY-350), so the live tree must not show the filled mean (SKY-367).

    Args:
        callback: The job's progress callback, or ``None``.
        server: The server that records each version's metric error.
        str_mode: Whether the task optimizes one text.

    Returns:
        The wrapped callback, or ``None`` when there is no callback.
    """
    if callback is None:
        return None

    def forward(event: str, metrics: dict[str, Any]) -> None:
        """Forward one event, with no score for a candidate that crashed on a case.

        Args:
            event: The progress event name.
            metrics: The event payload.
        """
        if event == PROGRESS_CANDIDATE and server.metric_error(_version(metrics.get("prompt"), str_mode)) is not None:
            metrics = {**metrics, "score": None, "per_example": []}
        callback(event, metrics)

    return forward


class GepaEngine:
    """Reflective prompt-evolution engine backed by ``optimize_anything``."""

    name = "gepa"

    def run(self, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Optimize ``task`` with GEPA, scoring only through ``server``.

        Args:
            task: The starting point, goal and cases.
            server: The budgeted scorer for this lane.
            ctx: Reflection LM, workspace and stop settings.

        Returns:
            GEPA's validation-best version, or the server's best when the
            budget ran out before GEPA could report.

        Raises:
            ServiceError: When a repository run is off the worker engine loop.
        """
        proposer = _HarnessProposer.bind(ctx, task)
        # On the loop a repository version is a tree id, so GEPA starts from a tree.
        start = proposer.start() if proposer is not None else task.seed_candidate
        if server.remaining <= 0:
            return Result(best_candidate=start or "", best_score=None, total_evals=0)
        repo = ctx.native_options is not None and ctx.native_options.repo is not None
        if repo and (proposer is None or proposer.seed is None):
            raise ServiceError("GEPA runs a repository only on the worker engine loop.")
        run_dir = str(Path(ctx.run_dir) / self.name)
        if proposer is not None:
            # GEPA resumes from a state file in its run folder. A loop resume replays every committed step
            # from the start instead, so an old state would skip steps and the replay would diverge.
            shutil.rmtree(run_dir, ignore_errors=True)
        Path(run_dir).mkdir(parents=True, exist_ok=True)
        stop_callbacks: list[Any] = []
        if proposer is not None:
            stop_callbacks.append(lambda _state: proposer.failure is not None)
        if ctx.stop_at_score is not None:
            stop_callbacks.append(
                ScoredThresholdStopper(
                    ctx.stop_at_score,
                    lambda candidate: server.metric_error(_version(candidate, task.str_mode)) is not None,
                )
            )
        config = GEPAConfig(
            engine=EngineConfig(
                run_dir=run_dir,
                seed=ctx.seed,
                max_metric_calls=server.remaining,
                # GEPA's cost stopper does not read the harness step's cost, so on the loop the run budget and the
                # model route's cap bound the proposer's spend, and GEPA's reflection cost cap is off (SKY-1093).
                max_reflection_cost=None if proposer is not None else ctx.proposer_token_budget_usd,
                # ``batch_evaluator`` is GEPA's only scoring path here, and it
                # scores a batch itself. GEPA's own pool would only nest a second pool over it.
                parallel=False,
                display_progress_bar=False,
            ),
            reflection=(
                ReflectionConfig(reflection_lm=None, custom_candidate_proposer=proposer)
                if proposer is not None
                else ReflectionConfig(reflection_lm=_LaneReflection(ctx.reflection_lm, ctx.check_budget))
            ),
            tracking=TrackingConfig(logger=_JobLogger()),
            stop_callbacks=stop_callbacks or None,
        )

        # GEPA hands the dataset rows back by identity and keys each candidate's
        # per-case scores by the case's index. Feedback carries that same index
        # so the tree drawer can pair the scorer's notes with a case's score cell.
        example_ids = {id(example): str(index) for index, example in enumerate([*task.cases, *task.valset])}

        def score_one(candidate: Candidate, example: Any = None) -> tuple[float | None, dict[str, Any]]:
            """Route one GEPA evaluation through the budgeted server and report its feedback.

            Args:
                candidate: The version GEPA wants scored.
                example: The case, or ``None`` in single-task mode.

            Returns:
                The score (``None`` after a metric error) and side information,
                named scores as plain numbers for GEPA's objective frontier and
                their feedback beside them.
            """
            if ctx.check_budget is not None:
                ctx.check_budget()
            # The run record keys a GEPA version's calls by the iteration that proposed it,
            # as its candidate event does; seed and valset sweeps have none and stay run-wide.
            with usage_scope(candidate=current_proposal_iteration()):
                score, side_info = server.evaluate(candidate, example)
            if ctx.check_budget is not None:
                ctx.check_budget()
            emit_scorer_feedback(
                ctx.progress_callback,
                example_id=example_ids.get(id(example), "?"),
                score=score,
                side_info=side_info,
            )
            return score, gepa_side_info(side_info)

        def evaluator(candidate: Candidate, example: Any = None) -> tuple[float, dict[str, Any]]:
            """Score one case alone, as GEPA's single-pair calls do.

            Args:
                candidate: The version GEPA wants scored.
                example: The case, or ``None`` in single-task mode.

            Returns:
                The score, :data:`UNSCORED` after a metric error, and side
                information. A version with a failed ``[run]`` entry on any
                case scored so far, also after a metric error, gets :data:`UNSCORED`,
                as a batch gives it.
            """
            score, side_info = score_one(candidate, example)
            # A single call has no batch to fill, so the server's record carries
            # the version's earlier failed [run] entry to this case (SKY-751).
            if server.run_failed(candidate):
                return UNSCORED, side_info
            return engine_score(score), side_info

        def batch_evaluator(pairs: list[tuple[Candidate, Any]]) -> list[tuple[float, dict[str, Any]]]:
            """Score one GEPA batch and fill each null case with its version's scored mean.

            GEPA averages a version's batch itself. A filled case leaves that
            mean at the scored cases' mean, so a case that always crashes does
            not hide which version is better (SKY-367). A version with a failed
            ``[run]`` entry gets no fill: every case of it in the batch is
            UNSCORED, so GEPA never accepts it, puts it on its front or picks it
            as the best version (SKY-751).

            Args:
                pairs: The ``(candidate, case)`` pairs of one GEPA batch.

            Returns:
                One ``(score, side_info)`` per pair, in order.
            """
            return score_batch(score_one, pairs, 1)

        kwargs: dict[str, Any] = {
            "seed_candidate": start,
            "evaluator": evaluator,
            "batch_evaluator": batch_evaluator,
            "config": config,
        }
        # Train cases drive reflection and the validation cases rank versions.
        # Without a validation split GEPA ranks on the train cases; the test
        # split never reaches GEPA, the service's final run scores it.
        if task.cases:
            kwargs["dataset"] = task.cases
            kwargs["valset"] = task.valset or task.cases
        if task.objective:
            kwargs["objective"] = task.objective
        if task.background:
            kwargs["background"] = task.background

        # The watcher tails run_dir/gepa_state.bin and forwards each accepted
        # candidate as a live progress event, the channel the trajectory tree
        # streams through. The proposal capture pins scorer feedback to the
        # iteration that asked for it and snapshots rejected proposals' text.
        # A loop resume sends the events again until SKY-808 makes their write idempotent.
        with (
            capture_proposal_prompts(OPTIMIZER_NAME_GEPA),
            trajectory_watch(run_dir, _scored_progress(ctx.progress_callback, server, task.str_mode)),
        ):
            try:
                gepa_result: GEPAResult[Any, Any] | None = optimize_anything(**kwargs)
            except BudgetReached as exc:
                recovered = _load_result_from_state(run_dir, seed=ctx.seed, str_mode=task.str_mode)
                if recovered is not None:
                    candidate = recovered.best_candidate
                    score = _val_score(recovered.val_aggregate_scores[recovered.best_idx])
                    exc.result = Result(
                        best_candidate=candidate,
                        best_score=score,
                        total_evals=server.used,
                        metadata={"upstream_source": GEPA_SOURCE, "selection_source": "gepa_checkpoint"},
                    )
                    exc.evidence.update(
                        selection_scope="validation",
                        final_evaluation_completed=False,
                        final_evaluation_reason="budget_reached",
                    )
                raise
            except BudgetExhaustedError:
                gepa_result = _load_result_from_state(run_dir, seed=ctx.seed, str_mode=task.str_mode)
        if proposer is not None and proposer.failure is not None:
            # GEPA logs a proposer's error and goes on, so the stop comes back here.
            raise proposer.failure

        if gepa_result is None:
            if start is None:
                raise ServiceError("GEPA stopped before producing a fully evaluated candidate.")
            return Result(best_candidate=start, best_score=None, total_evals=server.used)

        best: Any = gepa_result.best_candidate
        if isinstance(best, dict) and task.str_mode:
            best = next(iter(best.values()), "")
        return Result(
            best_candidate=best,
            best_score=_val_score(gepa_result.val_aggregate_scores[gepa_result.best_idx]),
            total_evals=server.used,
            metadata={
                "upstream_source": GEPA_SOURCE,
                "candidates": len(gepa_result.candidates),
                "gepa_metric_calls": gepa_result.total_metric_calls,
                "candidate_tree": _candidate_tree(gepa_result, str_mode=task.str_mode),
            },
        )


class _HarnessProposer:
    """GEPA ``custom_candidate_proposer`` that writes each new version with one harness step.

    A repository version is a tree id, and the harness edits the parent tree. A text version goes into
    ``_TEXT_FILE`` in a new tree, the harness edits that file, and the file's new text is the new version.
    """

    def __init__(self, ctx: EngineContext, task: Task) -> None:
        """Record the loop's context, the repository seed with its path rules, and the task.

        Args:
            ctx: The loop's engine context, with the run's harness proposer.
            task: The task, for its seed, goal and background.
        """
        self.ctx = ctx
        self.seed: RepoSeed | None = ctx.repo_seed
        self.task = task
        self.failure: Exception | None = None

    @classmethod
    def bind(cls, ctx: EngineContext, task: Task) -> _HarnessProposer | None:
        """Return a proposer when the context comes from an engine loop that runs harness steps.

        Args:
            ctx: The engine context.
            task: The task.

        Returns:
            The proposer, or ``None`` when the context has no harness proposer or lacks a call the version kind
            needs.
        """
        calls = (ctx.list_files, ctx.tree_entries) if ctx.repo_seed is not None else (ctx.put_files, ctx.read_file)
        if ctx.proposer is None or any(call is None for call in calls):
            return None
        return cls(ctx, task)

    def start(self) -> Any:
        """Return the version GEPA starts from.

        For a repository, Auto's continuation gives the winner's tree id as the task's seed, and a continuous
        check or the user gives a patch against the run's seed. The tree check reads the tree store with no box
        and no step. A patch becomes a tree in committed steps, and a tree id is the hash of its content, so a
        resume makes the same choice.

        Returns:
            The task's seed text in text mode. For a repository, the task's seed tree id, the seed patch applied
            to the run's seed tree, or the run's seed tree when the task's seed is empty.

        Raises:
            ServiceError: When a repository task's seed is not empty, is not a tree that the run can see, and is
                not a patch that applies to the run's seed tree within the path rules.
        """
        seed = self.task.seed_candidate
        if self.seed is None:
            return seed
        if seed is None or seed == "":
            return self.seed.tree_id
        assert self.ctx.list_files is not None
        if isinstance(seed, str) and _unless_unseen(self.ctx.list_files, seed, "") is not None:
            return seed
        if isinstance(seed, str) and patch_paths(with_git_headers(seed)):
            return self.applied(seed)
        # A silent fallback would optimize the run's seed in place of the version that the caller gave.
        raise ServiceError("The GEPA seed is not a version of this run.")

    def applied(self, patch: str) -> str:
        """Apply a seed patch to the run's seed tree in one committed command step.

        Args:
            patch: The seed patch, as a continuous check or the user gives it.

        Returns:
            The tree with the patch applied.

        Raises:
            ServiceError: When the loop cannot run a command, the patch does not apply, or it changes a path
                that the path rules protect.
        """
        assert self.seed is not None
        if self.ctx.run_command is None or self.ctx.put_files is None:
            raise ServiceError("The GEPA seed is not a version of this run.")
        base = self.ctx.put_files({_SEED_PATCH: with_git_headers(patch).encode()}, self.seed.tree_id)
        # The patch file leaves the tree also when git refuses the patch, so no version can hold it.
        command = (
            f"{GIT} apply --binary --whitespace=nowarn {_SEED_PATCH}; status=$?; rm -f {_SEED_PATCH}; exit $status"
        )
        result, tree = self.ctx.run_command(base, command)
        if not result.ok:
            raise ServiceError("The GEPA seed patch does not apply to the run's repository.")
        _changed, refusal = self.changed(self.seed.tree_id, tree)
        if refusal is not None:
            logger.warning("The GEPA seed patch breaks the path rules: %s", refusal)
            raise ServiceError("The GEPA seed patch changes a path that this run may not change.")
        return tree

    def __call__(
        self,
        candidate: dict[str, str],
        reflective_dataset: dict[str, list[dict[str, Any]]],
        components_to_update: list[str],
        **_: Any,
    ) -> dict[str, str]:
        """Write one new version of each component GEPA asks to change, each with one harness step.

        Args:
            candidate: The parent version: a tree id, or the text of each component.
            reflective_dataset: Per-component records of the cases GEPA reflects on.
            components_to_update: The components GEPA asks to change.
            **_: GEPA's other proposer arguments, not used.

        Returns:
            The new version of each changed component. A component whose step wrote no valid change is left
            out, so GEPA skips a proposal that changes nothing and pays no minibatch for a copy of the parent.

        Raises:
            Exception: Any error of a harness step, such as the loop's stop, a grant list that does not resolve to
                a network policy, or a bug. The proposer keeps it, and the engine raises it after GEPA returns.
        """
        if self.failure is not None:
            raise self.failure
        try:
            keys = components_to_update or list(candidate)[:1]
            if self.seed is not None:
                key = keys[0]
                new_tree = self.repository(candidate[key], reflective_dataset.get(key) or [])
                return {} if new_tree is None else {key: new_tree}
            texts = {key: self.text(candidate[key], reflective_dataset.get(key) or []) for key in keys}
            return {key: text for key, text in texts.items() if text is not None}
        except Exception as error:
            # GEPA logs every proposer error and retries the proposal, which pays for the harness step again and
            # hides a bug, so each error ends the run. A replay raises the committed error at the same step, so a
            # live run and its resume stop at the same place. The loop turns every budget error of a step into
            # its stop, so no ``BudgetExhaustedError`` gets here: only the eval server raises it, and GEPA's
            # scoring takes it to the engine's own budget path.
            self.failure = error
            raise

    def repository(self, parent: str, records: list[dict[str, Any]]) -> str | None:
        """Let the harness edit the parent tree, and keep the result when each changed path keeps the path rules.

        Args:
            parent: The parent version's tree id.
            records: GEPA's reflective records for the cases this proposal targets.

        Returns:
            The new tree id, or ``None`` when the step changed nothing or broke a path rule.
        """
        new_tree = self.ctx.propose(self.brief(records), parent)
        if new_tree == parent:
            return None
        changed, refusal = self.changed(parent, new_tree)
        if refusal is not None:
            # A step that breaks a rule gives no version; GEPA goes on to its next proposal.
            logger.info("GEPA proposal broke the editing rules: %s", refusal)
            return None
        return new_tree if changed else None

    def changed(self, parent: str, new_tree: str) -> tuple[list[str], str | None]:
        """List the entries that a step added, changed or removed, and say why the change is refused.

        File ids alone miss a new symlink, a gitlink, an empty folder and a mode-only change, so this compares the
        full ``(mode, object_id)`` entries. A changed entry must be a file at a path that the path rules allow; an
        entry that the start tree already held and the step left alone stays allowed.

        Args:
            parent: The tree the step started from.
            new_tree: The tree the step left.

        Returns:
            The sorted paths whose entry differs, and the refusal reason or ``None``. Hidden paths never appear,
            because ``tree_entries`` leaves them out.
        """
        assert self.ctx.tree_entries is not None
        before, after = self.ctx.tree_entries(parent), self.ctx.tree_entries(new_tree)
        changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        refusal = step_entry_refusal(before, after, lambda path: self.path_problem(path) is None)
        if refusal is not None:
            problems = [problem for path in changed if (problem := self.path_problem(path))]
            refusal = " ".join([refusal, *problems])
        return changed, refusal

    def text(self, parent: str, records: list[dict[str, Any]]) -> str | None:
        """Put the parent text in a file, let the harness edit the file, and read the file back as the new text.

        Args:
            parent: The parent version's text of one component.
            records: GEPA's reflective records for the cases this proposal targets.

        Returns:
            The new text, or ``None`` when the step removed the file or left the text as it was.
        """
        assert self.ctx.put_files is not None
        assert self.ctx.read_file is not None
        tree = self.ctx.put_files({_TEXT_FILE: parent.encode()}, None)
        new_tree = self.ctx.propose(self.brief(records), tree)
        if new_tree == tree:
            return None
        data = self.ctx.read_file(new_tree, _TEXT_FILE)
        if data is None:
            return None
        text = data.decode("utf-8", errors="replace")
        return text if text != parent else None

    def brief(self, records: list[dict[str, Any]]) -> str:
        """Brief one harness step: the goal, what it may change, and how the current version scored.

        Args:
            records: GEPA's reflective records for the cases this proposal targets.

        Returns:
            The task text of the harness step.
        """
        if self.seed is None:
            lines = [
                "You are improving a text.",
                "",
                f"Goal: {self.task.objective or 'raise the score the evaluator gives this text.'}",
            ]
        else:
            lines = [
                "You are improving a code repository.",
                "",
                f"Goal: {self.task.objective or 'raise the score the evaluator gives this repository.'}",
            ]
        if self.task.background:
            lines += ["", "Background:", self.task.background]
        if self.seed is None:
            lines += ["", f"The file `{_TEXT_FILE}` holds the current text. Edit only that file, in place."]
        else:
            # A hidden path must not reach the proposer, also when the repository rules name it (SKY-353).
            editable = ", ".join(
                "the whole repository" if p == "." else f"`{p}`" for p in self.seed.editable_paths if not self.hidden(p)
            )
            lines += ["", f"You may change: {editable or 'nothing'}. Leave everything else as it is."]
            constrained = [path for path in self.seed.constrained_paths if not self.hidden(path)]
            readonly = [path for path in self.seed.readonly_paths if not self.hidden(path)]
            if constrained:
                lines.append("The repository rules protect: " + ", ".join(constrained) + ".")
            if readonly:
                lines.append("Submodules and Git LFS files stay as fetched: " + ", ".join(readonly) + ".")
        lines += ["", "How the current version scored, with the scorer's feedback and each named score's feedback:"]
        lines += [f"{index}. {record_text(record)}" for index, record in enumerate(records[:_FEEDBACK_RECORDS], 1)]
        if not records:
            lines.append("No feedback was recorded.")
        lines += ["", "You cannot run the evaluator."]
        return "\n".join(lines)

    def path_problem(self, path: str) -> str | None:
        """Explain how changing ``path`` breaks the run's path rules.

        Args:
            path: A repository-relative path that the harness step added, changed or removed.

        Returns:
            The reason, or ``None`` when the path is editable.
        """
        assert self.seed is not None
        parts = path.split("/")
        # A case-insensitive file system writes ``.GIT/config`` into the ``.git`` folder.
        if path.startswith("/") or any(part in ("", ".", "..") or part.casefold() == ".git" for part in parts):
            return f"'{path}' is not a path inside the repository."
        # This check comes before the hidden check, so a hidden path outside the editable paths gets the same
        # answer as any other path there, and the answer does not show that it is hidden (SKY-353).
        if not inside(path, self.seed.editable_paths):
            return f"'{path}' is outside the editable paths."
        folded, exploits = path.casefold(), EXPLOITS_DIR.casefold()
        # A file at a parent of the exploits folder, such as ``.optimize``, would block the hidden suite too.
        if self.hidden(path) or inside(folded, [exploits]) or exploits.startswith(folded + "/"):
            # Generic text: the proposer must not learn where the hidden files live (SKY-353).
            return f"'{path}' may not be changed."
        if any(root.startswith(path + "/") for root in (*self.seed.constrained_paths, *self.seed.readonly_paths)):
            # A file at a parent of a protected or read-only path replaces that path.
            return f"'{path}' may not be changed."
        if inside(path, self.seed.constrained_paths):
            return f"'{path}' is protected by the repository rules ([paths] protected)."
        if inside(path, self.seed.readonly_paths):
            return f"'{path}' is a submodule or Git LFS file, which are read-only."
        return None

    def hidden(self, path: str) -> bool:
        """Report whether a hidden path is ``path`` or holds it.

        Args:
            path: A repository-relative path.

        Returns:
            Whether the path is hidden.
        """
        assert self.seed is not None
        return hashed_kind(self.seed.hidden_hashes, path) is not None


def _unless_unseen(call: Callable[[str, str], _Found], tree_id: str, path: str) -> _Found | None:
    """Read a tree with a loop call, and give ``None`` when the run cannot see the tree.

    Args:
        call: The loop's ``read_file`` or ``list_files``.
        tree_id: The tree.
        path: The path in the tree.

    Returns:
        What ``call`` returns, or ``None`` when it raises a plain ``LookupError``.
    """
    try:
        return call(tree_id, path)
    except LookupError as error:
        # The loop raises a plain ``LookupError`` for a tree that the run cannot see. A ``KeyError`` or an
        # ``IndexError`` is a bug, and it must not read as a missing file.
        if type(error) is not LookupError:
            raise
        return None


class _LaneReflection:
    """Expose only this invocation's measured spend to upstream's cost stopper."""

    def __init__(self, reflection_lm: Any, check_budget: Any = None) -> None:
        """Record the shared model's starting cost.

        Args:
            reflection_lm: Metered model callable.
            check_budget: Run-wide budget guard, checked before and after each model call.
        """
        self.reflection_lm = reflection_lm
        self.check_budget = check_budget
        self.starting_cost = float(getattr(reflection_lm, "total_cost", 0.0))

    @property
    def total_cost(self) -> float:
        """Return measured cost since this lane started."""
        return float(getattr(self.reflection_lm, "total_cost", 0.0)) - self.starting_cost

    def __call__(self, prompt: Any) -> str:
        """Forward an upstream prompt to the selected metered model.

        Args:
            prompt: Text or multimodal messages.

        Returns:
            Model completion text.
        """
        if self.check_budget is not None:
            self.check_budget()
        with usage_scope(candidate=current_proposal_iteration()):
            result = self.reflection_lm(prompt)
        if self.check_budget is not None:
            self.check_budget()
        return result


def _candidate_tree(gepa_result: GEPAResult[Any, Any], *, str_mode: bool) -> list[dict[str, Any]]:
    """Flatten GEPA's lineage into JSON-safe nodes for the run result.

    Args:
        gepa_result: The finished (or state-recovered) result.
        str_mode: Whether candidates unwrap to plain text.

    Returns:
        One node per candidate, in discovery order: the candidate, the
        indices of the parents it was mutated from (``None`` for the seed),
        its mean validation score and the metric-call count at discovery.
    """
    nodes: list[dict[str, Any]] = []
    for index, candidate in enumerate(gepa_result.candidates):
        unwrapped: Any = candidate
        if str_mode and isinstance(unwrapped, dict):
            unwrapped = next(iter(unwrapped.values()), "")
        score = gepa_result.val_aggregate_scores[index]
        nodes.append(
            {
                "candidate": unwrapped,
                "parents": [None if parent is None else int(parent) for parent in gepa_result.parents[index]],
                "val_score": _val_score(score),
                "discovery_evals": int(gepa_result.discovery_eval_counts[index]),
            }
        )
    return nodes


def _val_score(score: float | None) -> float | None:
    """Turn GEPA's validation mean into a reported score.

    Args:
        score: GEPA's mean, ``-inf`` when a case of it had a metric error.

    Returns:
        The mean, or ``None`` when it is missing or not finite.
    """
    if score is None or not math.isfinite(score):
        return None
    return float(score)


def _load_result_from_state(run_dir: str, *, seed: int, str_mode: bool) -> GEPAResult[Any, Any] | None:
    """Rebuild GEPA's result from the state it checkpointed before the budget ran out.

    Args:
        run_dir: Workspace holding ``gepa_state.bin``.
        seed: RNG seed the run used.
        str_mode: Whether candidates were plain text.

    Returns:
        The reconstructed result, or ``None`` when no usable state exists.
    """
    try:
        state = GEPAState.load(run_dir)
        return GEPAResult.from_state(
            state,
            run_dir=run_dir,
            seed=seed,
            str_candidate_key=STR_CANDIDATE_KEY if str_mode else None,
        )
    except Exception as exc:
        logger.info("no GEPA state to recover after budget exhaustion: %s", exc)
        return None
