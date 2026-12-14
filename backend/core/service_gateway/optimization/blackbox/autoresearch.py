"""Run Skynet's AutoResearch loop in the worker engine loop (SKY-725).

The round loop of :class:`native_engines.AutoResearchEngine` runs here unchanged:
the directives, the leaderboard, the Pareto front and the failure dossier come
from the same code. Only each round's agent session changes: the ``claude`` CLI
in a long-lived box becomes one harness step, ``ctx.propose_in_lab`` (SKY-1091). The
step runs the run's coding agent (Pi by default, or the contract file's
``[proposer] entry``) once in a box and is committed, so a resume replays it.

A version is a repository tree (SKY-825). Each round's step works on the
leader's tree, or the seed's in the first round, with the lab under
``.autoresearch/``. The tree that the step leaves, without the lab, is the
round's version, and the engine gives it a full evaluation. After a round, only
the agent's ``notebook.md`` comes back from the tree. The engine runs only on
the worker engine loop (SKY-728).

Each step's committed model spend is the round's proposer cost, so the native
loop stops at ``max_token_cost`` after the round that reaches it. The run's
gateway budget limits the spend inside one step.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast

from gepa.oa.budget import BudgetExhausted
from gepa.oa.config import OptimizeAnythingConfig
from gepa.oa.eval_server import EvalServer as UpstreamEvalServer
from gepa.oa.task import Task as UpstreamTask

from .... import run_log
from ....exceptions import ServiceError
from ....models.blackbox import BlackboxProposer
from . import loop_tools, native_engines, sandbox_log
from .feedback import emit_candidate, emit_case_scored, emit_scorer_feedback
from .native_runtime import assert_metric_absent, native_task_payload, sanitize_side_info
from .protocol import (
    BudgetExhaustedError,
    EngineContext,
    EvalServer,
    FileTooLargeError,
    Result,
    Task,
    candidate_key,
)
from .runner import side_info_json_default
from .upstream import AUTORESEARCH_SOURCE

# The lab folder of a repository run, relative to the repository root.
_REPO_LAB = ".autoresearch"
# The lab files that a repository run's session gets: the archive and the frontier hold tree ids, not code.
_REPO_LAB_FILES = ("TASK.md", "BRIEF.md", "STATE.md", "notebook.md")
# An oversize notebook up to this many times the limit loads once more to be cut, so a huge one cannot fill the
# worker's memory; a larger one keeps only the marker.
_NOTEBOOK_READ_CEILING_FACTOR = 4

logger = logging.getLogger(__name__)


class _UpstreamServer:
    """Answer the gepa.oa server calls that AutoResearch makes with the host eval server.

    It names cases by position and versions by the order of their first full
    sweep or checkpoint, as the native runtime does. It sends the same
    ``case_scored``, ``candidate`` and feedback events, and it fills a null case
    with its sweep's mean. It scores one case at a time in the caller's thread,
    so each step has a fixed place in the agent's log. It keeps no clock values.
    """

    url = ""

    def __init__(self, server: EvalServer, task: Task, ctx: EngineContext) -> None:
        """Bind the adapter to the host eval server.

        Args:
            server: The host eval server.
            task: The task; its cases go to the scorer, never to the proposer.
            ctx: The engine context, for its progress sink.
        """
        self._server = server
        self._cases = {str(index): case for index, case in enumerate(task.cases)}
        self._progress = ctx.progress_callback
        self._sweeps: dict[str, list[tuple[str, float]]] = {}
        self._progress_log: list[dict[str, Any]] = []
        self._best_val_score = float("-inf")
        self.task = SimpleNamespace(has_dataset=bool(self._cases))
        self.budget = loop_tools.Budget(server)
        self.eval_log: list[dict[str, Any]] = []
        self._candidate_registry: dict[str, int] = {}
        # The versions with a NaN or infinite case score: a crash, as a metric error is (SKY-751).
        self._non_finite: set[str] = set()
        # ``None`` until a finite score, so a run that scored nothing has no incumbent and fails loudly.
        self.best_score: float | None = None
        self.best_candidate: Any = None

    @property
    def progress_log(self) -> list[dict[str, Any]]:
        """Return the logged checkpoints."""
        return list(self._progress_log)

    def iter_split(self, split: str) -> Iterator[tuple[str, Any]]:
        """Yield the cases of a split: all cases are the train split.

        Args:
            split: ``train`` or ``val``.

        Returns:
            ``(case id, case)`` pairs.
        """
        return iter(self._cases.items() if split == "train" else ())

    def evaluate(self, candidate: str, example: Any = None, **kwargs: Any) -> tuple[float, dict[str, Any]]:
        """Score a candidate on one case, or as a whole when the task has no cases.

        Args:
            candidate: The candidate text.
            example: The case id, or ``None`` for the whole candidate.
            **kwargs: Not used.

        Returns:
            The score, negative infinity after a metric error, and the side information a proposer may see.

        Raises:
            BudgetExhausted: When no scorer call is left.
        """
        del kwargs
        candidate_id = self._candidate_registry.get(candidate_key(candidate))
        case = None if example is None else self._cases[example]
        try:
            # The scorer's events and model calls carry the version and the case, as in the native runtime.
            with sandbox_log.event_scope(candidate=None if candidate_id is None else str(candidate_id), case=example):
                score, info = self._server.evaluate(candidate, case)
        except BudgetExhaustedError as error:
            raise BudgetExhausted(str(error)) from error
        if score is not None and not math.isfinite(score):
            self._non_finite.add(candidate_key(candidate))
        if score is not None and math.isfinite(score) and isinstance(info, dict) and candidate_id is not None:
            emit_scorer_feedback(
                self._progress,
                example_id="?" if example is None else example,
                score=float(score),
                side_info=info,
                candidate_id=str(candidate_id),
            )
        # A non-finite score would lead the native ranking and its stop check, so it records as a crash (SKY-725).
        value = float(score) if score is not None and math.isfinite(score) else float("-inf")
        self.eval_log.append({"eval": self._server.used, "score": value, "candidate_len": len(candidate)})
        if math.isfinite(value) and (self.best_score is None or value > self.best_score):
            self.best_score = value
            self.best_candidate = candidate
        # The native child gets the side information as JSON, so the proposer sees the same values here.
        shown = json.loads(json.dumps(sanitize_side_info(info), default=side_info_json_default))
        return value, shown if isinstance(shown, dict) else {"info": shown}

    def evaluate_examples(
        self, candidate: str, example_ids: list[str] | None = None, split: str | None = None
    ) -> tuple[float, dict[str, Any]]:
        """Score a candidate on cases, and fill each null case with the sweep's scored mean (SKY-367).

        Only a sweep of every case streams its scores, as in the native runtime: a probe would leave a version
        half scored in the run view.

        Args:
            candidate: The candidate text.
            example_ids: The case ids, or ``None`` for every case.
            split: Not used; AutoResearch names its cases.

        Returns:
            The mean and the per-case ``scores`` and ``infos``, with the null cases under ``UNSCORED_CASES_KEY``.

        Raises:
            BudgetExhausted: When the budget cannot score every case.
        """
        del split
        # A repeated case is scored once, so the mean is over distinct cases, as the ranking and the log read it.
        ids = (
            list(self._cases)
            if example_ids is None
            else list(dict.fromkeys(e for e in example_ids if e in self._cases))
        )
        if self.budget.remaining < len(ids):
            raise BudgetExhausted(f"Not enough budget to evaluate all examples: {self.budget.remaining} remaining")
        full = set(ids) == set(self._cases)
        trial = self._register(candidate) if full else None
        if trial is not None:
            native_engines.log_event(
                "candidate.eval.start",
                f"Evaluating candidate {trial} on {len(ids)} cases",
                candidate=trial,
                cases=len(ids),
            )
        raw: list[float] = []
        infos: dict[str, Any] = {}
        for eid in ids:
            score, info = self.evaluate(candidate, eid)
            raw.append(score)
            infos[eid] = info
            if trial is not None and math.isfinite(score):
                # The run log gets the same events as from the native runner.
                logger.info(
                    "Candidate %s scored %.4f on case %s",
                    trial,
                    score,
                    eid,
                    extra=run_log.event_extra(
                        source="engine",
                        event="case.scored",
                        fields={"score": score, "total": len(ids)},
                        candidate=trial,
                        case=eid,
                    ),
                )
                emit_case_scored(self._progress, trial=trial, example_id=eid, score=score, total=len(ids))
        if trial is not None:
            self._sweeps[candidate_key(candidate)] = [
                (eid, score) for eid, score in zip(ids, raw, strict=True) if math.isfinite(score)
            ]
        filled = native_engines.fill_unscored([""] * len(raw), raw)
        if not all(math.isfinite(score) for score in filled):
            # A sweep that scored no case keeps its mean and lists every case, so no engine ranks it.
            filled, unscored = raw, list(ids)
        else:
            unscored = [eid for eid, score in zip(ids, raw, strict=True) if not math.isfinite(score)]
        return sum(filled) / len(filled), {
            "scores": dict(zip(ids, filled, strict=True)),
            "infos": infos,
            "num_evaluated": len(ids),
            native_engines.UNSCORED_CASES_KEY: unscored,
        }

    def log_progress(
        self, val_score: float, candidate: str | None = None, reflection_cost: float = 0.0
    ) -> dict[str, Any]:
        """Log a checkpoint and send the version to the climb view, as the native runtime does.

        Args:
            val_score: The candidate's mean.
            candidate: The candidate text.
            reflection_cost: Not used.

        Returns:
            The score and the best score, as the gepa.oa server returns them.
        """
        del reflection_cost
        self._best_val_score = max(self._best_val_score, val_score)
        entry: dict[str, Any] = {
            "val_score": val_score,
            "best_val_score": self._best_val_score,
            "total_evals": self._server.used,
        }
        if candidate is not None:
            entry["candidate_id"] = self._register(candidate)
        self._progress_log.append(entry)
        # A version with a metric error on every case has no finite mean, but it still shows, with no score.
        if isinstance(candidate, str) and (math.isfinite(val_score) or self.crashed(candidate)):
            sweep = self._sweeps.pop(candidate_key(candidate), [])
            # A version with a crashed case shows no score (SKY-350, SKY-367).
            shown = None if self.crashed(candidate) else val_score
            logger.info(
                "Candidate %s scored %s after %s evaluations",
                entry["candidate_id"],
                "no score (a case crashed)" if shown is None else f"{shown:.4f}",
                self._server.used,
                extra=run_log.event_extra(
                    source="engine",
                    event="candidate.scored",
                    fields={"score": shown, "total_evals": self._server.used},
                    candidate=entry["candidate_id"],
                ),
            )
            emit_candidate(
                self._progress,
                candidate_id=str(entry["candidate_id"]),
                parent_id=None,
                generation=0,
                score=shown,
                per_example=[] if shown is None else sweep,
                candidate=candidate,
                discovered_at_evals=self._server.used,
                iteration=None,
            )
        return {"val_score": val_score, "best_val_score": self._best_val_score}

    def crashed(self, candidate: str) -> bool:
        """Tell whether a version crashed on a case: a metric error, or a NaN or infinite score.

        Args:
            candidate: The version.

        Returns:
            ``True`` when the version must get no score.
        """
        return self._server.metric_error(candidate) is not None or candidate_key(candidate) in self._non_finite

    def _register(self, candidate: str) -> int:
        """Give a candidate its id: its place in the order of first registrations.

        Args:
            candidate: The candidate.

        Returns:
            The id.
        """
        return self._candidate_registry.setdefault(candidate_key(candidate), len(self._candidate_registry))


class _WorkerAutoResearch(native_engines.AutoResearchEngine):
    """The native AutoResearch loop, with each round's session as one harness step on the engine context."""

    scorer = "the engine's sweep of each version"

    def __init__(self, config: OptimizeAnythingConfig, ctx: EngineContext) -> None:
        """Build the native engine and bind the context.

        Args:
            config: The native engine's config.
            ctx: The engine loop's context, with its harness proposer, command and tree calls.
        """
        super().__init__(config)
        self._ctx = ctx
        # The native ``repo`` mode needs a git checkout and ``eval.sh``, so a repository run keeps it off and works
        # on trees. Its versions are tree ids: the seed's, then the tree that each session leaves.
        assert ctx.repo_seed is not None
        self._repo = ctx.repo_seed
        self._swept: set[str] = set()
        self._round_failed = False

    def _layout(self, task: UpstreamTask, server: Any) -> None:
        """Create the native lab, without ``eval.sh``: the engine scores each version.

        Args:
            task: The upstream task.
            server: The upstream server adapter.
        """
        super()._layout(task, server)
        rules = native_engines.repo_rules(
            {"editable_paths": self._repo.editable_paths or (".",), "readonly_paths": self._repo.readonly_paths}
        )
        with (self.work_dir / "TASK.md").open("a", encoding="utf-8") as brief:
            brief.write(rules)

    def _brief(self) -> str:
        """Write the standing research method of a repository run, where the engine scores each round's version.

        Returns:
            The ``BRIEF.md`` text.
        """
        full = (
            "one unit per visible example (see `TASK.md`)"
            if self.example_ids
            else "one unit, since the evaluator scores the repository as a whole"
        )
        return (
            "# Research brief\n\n"
            "You are running one round of a multi-round research effort to improve a code repository against a "
            "fixed evaluator. `TASK.md` says what the change is for, how it is judged and which paths you may "
            "edit. Higher scores are better.\n\n"
            "## Files\n\n"
            "- The working directory is the repository at the version this round starts from: the leader of the "
            "leaderboard, or the starting version in the first round. Edit its files in place.\n"
            f"- `{_REPO_LAB}/` is the lab. `TASK.md`, `BRIEF.md` and `STATE.md` there are maintained by the engine. "
            "Read them; never edit them.\n"
            "- `STATE.md` is rewritten before every round: the leaderboard, the failure dossier, this round's "
            "**directive** and the evaluations left.\n"
            f"- `{_REPO_LAB}/notebook.md` is yours and is the only memory that survives between rounds. Later "
            "rounds, possibly a different session of you, depend on it. It holds at most "
            f"{native_engines.MAX_CANDIDATE_BYTES:,} bytes; the engine cuts a longer notebook at that limit.\n\n"
            "## Evaluating\n\n"
            f"- You cannot run the evaluator. When the session ends, the engine removes `{_REPO_LAB}/` and gives "
            f"the repository files you leave a full evaluation, which costs {full}. They are this round's "
            "version.\n"
            "- A round that leaves the repository as it started gets no evaluation, and the run stops.\n"
            "- The evaluator runs the repository's setup and then the scorer in another sandbox. This sandbox is "
            "offline, so local builds and tests may lack dependencies.\n"
            "- Change only the editable paths in `TASK.md`.\n\n"
            "## Method for a round\n\n"
            "1. **Orient.** Read `STATE.md`, then `notebook.md`. Do not rerun a hypothesis the notebook already "
            "refuted unless you have a new reason, and say what the reason is.\n"
            "2. **Diagnose.** Study the failure dossier and the evaluator feedback, and read the code it points "
            "to. Name concrete failure modes, each tied to the examples that show it.\n"
            "3. **Hypothesize.** Under a `## Round N` heading in `notebook.md`, write two to four falsifiable "
            "hypotheses. For each: the change, why it should help, and which examples it should move.\n"
            "4. **Change.** Make the change of the most promising hypothesis in the repository, and check it as "
            "far as this sandbox allows.\n"
            "5. **Record.** Write in `notebook.md` what you changed and what you expect it to move. The next "
            "round's `STATE.md` has the result.\n\n"
            "## Standards\n\n"
            "- Follow the round's directive in `STATE.md`; it is chosen from the evidence of earlier rounds.\n"
            "- Keep the repository working. The final result is measured afresh, so a change that only helps "
            "because it special-cases an example, or weakens the checks that judge it, is not an improvement.\n"
            "- Between two versions with the same score, the smaller diff is better. A change that deletes code "
            "and keeps the score is a win.\n"
            "- There is no human to ask. End the session when the change is ready; the engine starts the next "
            "round with fresh evidence.\n"
        )

    def _partner(self) -> tuple[str, list[str]] | None:
        """Give no partner: a session sees only the leader's tree, so it cannot graft another version into it.

        Returns:
            ``None``, so a run never gets the ``combine`` directive.
        """
        return None

    def _directive_text(self, directive: str, table: dict[str, dict[str, float]], front: list[str]) -> str:
        """Spell out what this round should do, for a session that changes the leader's tree once.

        Args:
            directive: The chosen directive.
            table: Per-example scores of fully evaluated versions.
            front: Current frontier, leader first.

        Returns:
            Markdown for the directive section.
        """
        del table
        leader = f"`{self._ids[front[0]]}`" if front else "the starting version"
        if directive == "survey":
            return (
                "**Survey.** The engine gave the starting version a full evaluation as the baseline. Map the failure "
                "modes across examples and make the most promising change."
            )
        if directive == "exploit":
            return (
                f"**Exploit.** The last round raised the leader to {leader}, which this round starts from. Push "
                "further along the direction that worked."
            )
        if directive == "pivot":
            return (
                f"**Pivot.** The last rounds did not beat {leader}: small edits have stalled. Take a different "
                "approach in the code. Keep what the notebook confirmed and drop what it refuted."
            )
        return (
            f"**Explore.** The last round did not beat {leader}, which this round starts from again. Aim a new "
            "hypothesis at the hard examples in the failure dossier, which no version handles well yet."
        )

    def _write_state(self, server: Any, directive: str) -> None:
        """Refresh ``STATE.md`` and ``frontier/``, with the budget line of a repository run where the engine scores.

        A repository session cannot run the evaluator, so a round quota of evaluation units would mislead it.

        Args:
            server: Evaluation server with the budget state.
            directive: This round's directive.
        """
        super()._write_state(server, directive)
        remaining = server.budget.remaining
        if remaining is None:
            return
        state = self.work_dir / "STATE.md"
        line = f"- The engine gives this round's version one full evaluation, of the {remaining} evaluation units left."
        lines = [
            line if text.startswith("- This round may spend ") else text
            for text in state.read_text(encoding="utf-8").split("\n")
        ]
        state.write_text("\n".join(lines), encoding="utf-8")

    def _round_prompt(self, directive: str) -> str:
        """Write the prompt that starts one round's session, with the lab paths of a repository run.

        Args:
            directive: This round's directive.

        Returns:
            The prompt text.
        """
        return (
            f"This is round {self.round} ({directive}). The working directory is the repository. Read "
            f"`{_REPO_LAB}/BRIEF.md`, then `{_REPO_LAB}/STATE.md`, then `{_REPO_LAB}/notebook.md`, and carry out "
            f"the round as the brief describes. Record everything in `{_REPO_LAB}/notebook.md`."
        )

    def _session(self, server: Any, directive: str, *, max_budget_usd: float | None) -> native_engines.ProposerOutcome:
        """Run one round as one harness step: the coding agent edits the leader's tree with the lab over it.

        The step starts on the parent's setup base, so the ``[proposer] setup`` output is there in every round. The
        engine scores the version that the step leaves, without the lab, as the round's version. A round with no
        version logs an error and counts as a failed round; the run goes on (SKY-1170). The round's cost is the
        step's committed model spend.

        Args:
            server: The upstream server adapter, with the engine's recording wrappers.
            directive: This round's directive.
            max_budget_usd: Proposer spend still allowed, or ``None``. Not used: a step takes no spend cap, so the
                native loop stops after the round that reaches ``max_token_cost``.

        Returns:
            The session's outcome.
        """
        del max_budget_usd
        ctx = self._ctx
        name = f"round{self.round}"
        # Each round's label is unique in the run, also next to the other lanes of an Auto run.
        session = f"autoresearch-{name}"
        parent = self._repo_parent(server)
        if parent is None:
            return native_engines.ProposerOutcome(
                session_id=name, cost_usd=0.0, is_error=False, text="", budget_exhausted=True, killed=False
            )
        files = {
            path: (self.work_dir / path).read_bytes() for path in _REPO_LAB_FILES if (self.work_dir / path).is_file()
        }
        task = loop_tools.task_text(self._round_prompt(directive), _REPO_LAB, files, _REPO_LAB_FILES)
        version, last = ctx.propose_in_lab(
            task.decode("utf-8", errors="replace"), parent, _REPO_LAB, files, session=session
        )
        self._round_failed = last is None
        if last is None:
            # ``propose_in_lab`` gives ``(parent, None)`` for a failed step and for a refused or lost version alike.
            # One failed candidate must not stop the run (Gilad, SKY-1170), so the outcome is not an error.
            message = (
                f"AutoResearch {name} left no version: the harness step failed, or the engine refused or lost its "
                "version. The run goes on with the next round."
            )
            native_engines.log_event("round.failed", message, level=logging.ERROR, round=self.round)
            return native_engines.ProposerOutcome(
                session_id=name,
                cost_usd=ctx.propose_cost_usd(session),
                is_error=False,
                text=message,
                budget_exhausted=False,
                killed=False,
            )
        self._pull_notebook(last)
        # A version that was scored before gets no second sweep, so the round spends nothing and the run stops.
        exhausted = version not in self._swept and not self._sweep(server, version)
        return native_engines.ProposerOutcome(
            session_id=name,
            cost_usd=ctx.propose_cost_usd(session),
            is_error=False,
            text="",
            budget_exhausted=exhausted,
            killed=False,
        )

    def _done(self, server: Any, outcome: native_engines.ProposerOutcome, evals_before: int, stale: int) -> bool:
        """Decide whether another round is worth starting, and let a failed round go on to the next one.

        A failed round spends no evaluation, so the native rule would read it as a wedged agent and end the run.
        The stale count still ends a run whose rounds keep failing.

        Args:
            server: The upstream server adapter with the budget state.
            outcome: The round that just ended.
            evals_before: Evaluations used before that round started.
            stale: Consecutive rounds without a better leader.

        Returns:
            ``True`` when the native rules end the run.
        """
        if self._round_failed:
            # ``server.budget.used`` is never negative, so the native "no evaluation" stop cannot fire.
            evals_before = -1
        return super()._done(server, outcome, evals_before, stale)

    def _record(self, server: Any) -> Callable[[], None]:
        """Wrap the scoring entry points as the native engine does, then sweep the seed of a repository run.

        The seed's score must be in the evidence before round one reads the leader's score: else a round one whose
        version fails would count as a raise of the leader, and round two would get the ``exploit`` directive.

        Args:
            server: The upstream server adapter.

        Returns:
            A function that removes the wrappers.
        """
        restore = super()._record(server)
        # A seed sweep that the budget refused leaves less budget than a sweep, so ``_repo_parent`` stops round one.
        self._sweep(server, self._repo.tree_id)
        return restore

    def _repo_parent(self, server: Any) -> str | None:
        """Pick the tree that a repository round starts from: the best frontier version, or the seed.

        Args:
            server: The upstream server adapter, with the engine's recording wrappers.

        Returns:
            The parent's tree id, or ``None`` when the budget cannot score the round's version.
        """
        # A session that the budget cannot score would pay for a version that never counts.
        if server.budget.remaining < max(1, len(self.example_ids)):
            return None
        front = native_engines.pareto_front(self._table(), self._ranking())
        return front[0] if front else self._repo.tree_id

    def _sweep(self, server: Any, tree: str) -> bool:
        """Give a version a full evaluation.

        A version is swept once, also when its sweep fails, so a round that leaves it again spends nothing.

        Args:
            server: The upstream server adapter, with the engine's recording wrappers.
            tree: The version's tree id.

        Returns:
            ``False`` when the budget could not score the version.
        """
        self._swept.add(tree)
        try:
            if not server.task.has_dataset:
                # The engine's wrapper logs a checkpoint only for a finite score, so a metric-error version still
                # shows here, with no score.
                score, _ = server.evaluate(tree)
                if not math.isfinite(score):
                    server.log_progress(score, candidate=tree)
            else:
                average, _ = server.evaluate_examples(tree, example_ids=list(self.example_ids))
                server.log_progress(average, candidate=tree)
        except BudgetExhausted:
            return False
        return True

    def _pull_notebook(self, tree: str) -> None:
        """Copy the agent's notebook of a repository session into the local lab.

        Args:
            tree: The tree after the session.
        """
        assert self._ctx.read_file is not None
        path = f"{_REPO_LAB}/notebook.md"
        limit = native_engines.MAX_CANDIDATE_BYTES
        try:
            content = self._ctx.read_file(tree, path, limit)
        except FileTooLargeError:
            content = _cut_notebook(self._ctx.read_file, tree, path, limit)
        notebook = self.work_dir / "notebook.md"
        if content is None:
            # A deleted notebook must not come back from an earlier round.
            notebook.unlink(missing_ok=True)
        else:
            notebook.write_bytes(content)


def _cut_notebook(read_file: Callable[..., bytes | None], tree: str, path: str, limit: int) -> bytes:
    """Return the start of an oversize notebook, cut to ``limit`` bytes with a marker that states the limit.

    Args:
        read_file: The engine context's capped tree read.
        tree: The tree after the session.
        path: The notebook's path in the tree.
        limit: The notebook size limit in bytes.

    Returns:
        The cut notebook. Only the marker when the notebook is too large to load.
    """
    marker = f"\n\n[The engine cut this notebook at its limit of {limit:,} bytes. Keep it shorter.]\n".encode()
    try:
        content = read_file(tree, path, _NOTEBOOK_READ_CEILING_FACTOR * limit) or b""
    except FileTooLargeError:
        content = b""
    head = content[: limit - len(marker)].decode("utf-8", errors="ignore").encode("utf-8")
    return head + marker


class AutoResearchEngine:
    """Run the round-based AutoResearch loop in the worker engine loop."""

    name = "autoresearch"

    def run(self, task: Task, server: EvalServer, ctx: EngineContext) -> Result:
        """Run the unchanged loop, with each round's session as one harness step on the engine context.

        Args:
            task: Optimization inputs.
            server: Skynet scorer and budget.
            ctx: The engine loop's context, with the run's harness proposer and repository seed.

        Returns:
            The best server-verified candidate and the loop's evidence.

        Raises:
            ServiceError: When the context is not a repository run on the worker engine loop; when the run names a
                proposer setting that the harness step does not run, such as ``[proposer] services``; when the task
                would expose the metric source; or when a repository has a file at the lab path.
            BudgetExhaustedError: When no scorer call is left.
            RuntimeError: When the run cannot score its seed.
        """
        loop_calls = (ctx.run_command, ctx.put_files, ctx.read_file, ctx.list_files)
        if ctx.repo_seed is None or ctx.proposer is None or None in loop_calls:
            raise ServiceError("AutoResearch runs only on a repository in the worker engine loop.")
        options = ctx.native_options
        if options is not None:
            # Staging refuses the same settings; this check covers a stored run.
            loop_tools.refuse_unsupported_proposer(options, "AutoResearch", file_proposer=True)
        # A candidate is a tree id, so the seed is the visible seed tree.
        seed_tree = loop_tools.repo_seed_tree(ctx, _REPO_LAB, "AutoResearch")
        payload = native_task_payload(self.name, task)
        # The native runtime checks the same document before it writes it into the box.
        assert_metric_absent(json.dumps(payload, default=side_info_json_default), task)
        payload["seed_candidate"] = seed_tree
        if server.remaining <= 0:
            raise BudgetExhaustedError("The native optimizer evaluation budget is exhausted.")
        # A session cannot score, so a seed that the budget cannot sweep leaves no score. Not
        # BudgetExhaustedError: an Auto lane has its own small allowance, and that error fails the whole Auto run.
        sweep = max(1, len(task.cases))
        if server.remaining < sweep:
            raise RuntimeError(
                f"A repository run needs {sweep} evaluation units to score the seed, "
                f"but only {server.remaining} are left."
            )
        proposer = options.proposer if options is not None else BlackboxProposer()
        engine_config: dict[str, Any] = {
            "model": options.model if options else "",
            "ralph": proposer.ralph,
        }
        config = OptimizeAnythingConfig(
            engine=self.name,
            max_token_cost=options.max_token_cost if options else None,
            max_evals=server.remaining,
            max_concurrency=1,
            run_dir=ctx.run_dir,
            stop_at_score=ctx.stop_at_score,
            sandbox=False,
            engine_config=engine_config,
        )
        adapter = _UpstreamServer(server, task, ctx)
        # The adapter answers only the server calls that AutoResearch makes, so it is not an EvalServer subclass.
        upstream = _WorkerAutoResearch(config, ctx).run(UpstreamTask(**payload), cast(UpstreamEvalServer, adapter))
        # The incumbent always has a finite mean: the adapter keeps no non-finite best, and the ranking skips one.
        # A best version with a crashed case still has no score (SKY-350, SKY-367).
        crashed = adapter.crashed(upstream.best_candidate)
        return Result(
            best_candidate=upstream.best_candidate,
            best_score=None if crashed else upstream.best_score,
            total_evals=server.used,
            metadata={
                **upstream.metadata,
                "upstream_source": AUTORESEARCH_SOURCE,
                "upstream_revision": native_engines.AUTORESEARCH_VERSION,
            },
        )
